import secrets
from datetime import datetime, timedelta, timezone

import backend.db as db
from backend.steam import (
    VANITY_RE,
    SteamClient,
    SteamError,
    SteamLinkError,
    SteamNotFoundError,
)

CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CODE_PREFIX = "DOTA2-"
CODE_LENGTH = 6
DEFAULT_TTL_SECONDS = 900
DISCORD_CODE_TTL_SECONDS = 300
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
MIN_POLITENESS_RATING = -10
MAX_POLITENESS_RATING = 10
MIN_DOTA_RATING = 0
MAX_DOTA_RATING = 100000
MAX_COMMENT_LENGTH = 1000
_UNSET = object()

# Tags a user must attach to a politeness rating. Rating +1 accepts only
# positive tags, rating -1 accepts only negative tags.
POSITIVE_RATING_TAGS = (
    ("friendly", "Дружелюбный"),
    ("supportive", "Поддерживающий"),
    ("team_player", "Командный"),
)
NEGATIVE_RATING_TAGS = (
    ("toxic", "Токсичный"),
    ("rude", "Грубый"),
    ("provocative", "Провокатор"),
)
POSITIVE_TAG_KEYS = frozenset(key for key, _ in POSITIVE_RATING_TAGS)
NEGATIVE_TAG_KEYS = frozenset(key for key, _ in NEGATIVE_RATING_TAGS)
RATING_TAG_LABELS = dict(POSITIVE_RATING_TAGS + NEGATIVE_RATING_TAGS)


class VerificationError(Exception):
    def __init__(self, code, message, http_status):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status


def _utc_now():
    return datetime.now(timezone.utc)


def _format_time(moment):
    return moment.strftime(TIME_FORMAT)


def _parse_time(value):
    return datetime.strptime(value, TIME_FORMAT).replace(tzinfo=timezone.utc)


def _tag_sign(tag):
    if tag in POSITIVE_TAG_KEYS:
        return "positive"
    if tag in NEGATIVE_TAG_KEYS:
        return "negative"
    return "negative"


def normalize_rating_tags(value, tags):
    """Validate and deduplicate mandatory rating tags for the rating sign."""
    allowed = POSITIVE_TAG_KEYS if value == 1 else NEGATIVE_TAG_KEYS
    if tags is None:
        tags = []
    elif isinstance(tags, str):
        tags = [tags]
    if not isinstance(tags, (list, tuple)):
        raise VerificationError(
            "INVALID_TAGS", "Rating tags must be a list", 400
        )
    cleaned = []
    for tag in tags:
        if not isinstance(tag, str):
            raise VerificationError(
                "INVALID_TAGS", "Rating tags must be strings", 400
            )
        tag = tag.strip()
        if not tag:
            continue
        if tag not in allowed:
            raise VerificationError(
                "INVALID_TAGS",
                "Unknown or inappropriate rating tag",
                400,
            )
        if tag not in cleaned:
            cleaned.append(tag)
    if not cleaned:
        raise VerificationError(
            "TAGS_REQUIRED", "At least one rating tag is required", 400
        )
    return cleaned


class VerificationService:
    def __init__(
        self,
        db_path=db.DEFAULT_DB_PATH,
        steam_client=None,
        ttl_seconds=DEFAULT_TTL_SECONDS,
        discord_code_ttl_seconds=DISCORD_CODE_TTL_SECONDS,
    ):
        self.db_path = db_path
        self.steam = steam_client or SteamClient()
        self.ttl_seconds = ttl_seconds
        self.discord_code_ttl_seconds = discord_code_ttl_seconds

    def start(self, link):
        try:
            steam_id = self.steam.resolve_steam_id(link)
        except SteamLinkError as exc:
            raise VerificationError("INVALID_LINK", str(exc), 400) from exc
        except SteamNotFoundError as exc:
            raise VerificationError("PROFILE_NOT_FOUND", str(exc), 404) from exc
        except SteamError as exc:
            raise VerificationError("STEAM_UNAVAILABLE", str(exc), 502) from exc

        code = CODE_PREFIX + "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
        expires_at = _format_time(_utc_now() + timedelta(seconds=self.ttl_seconds))
        with db.session(self.db_path) as conn:
            db.replace_pending_verification(conn, steam_id, code, expires_at)
        return {"steam_id": steam_id, "code": code, "expires_at": expires_at}

    def confirm(self, code):
        if not isinstance(code, str) or not code.strip():
            raise VerificationError("CODE_REQUIRED", "Confirmation code is required", 400)
        normalized = code.strip().upper()

        with db.session(self.db_path) as conn:
            row = db.get_verification_by_code(conn, normalized)
        if row is None:
            raise VerificationError("CODE_NOT_FOUND", "Unknown confirmation code", 404)
        if row["status"] != "pending":
            raise VerificationError(
                "CODE_ALREADY_USED", "This confirmation code has already been used", 409
            )
        if _utc_now() > _parse_time(row["expires_at"]):
            raise VerificationError(
                "CODE_EXPIRED", "Confirmation code has expired, request a new one", 410
            )

        steam_id = row["steam_id"]
        try:
            profile = self.steam.fetch_profile(steam_id)
        except SteamNotFoundError as exc:
            raise VerificationError("PROFILE_NOT_FOUND", str(exc), 404) from exc
        except SteamError as exc:
            raise VerificationError("STEAM_UNAVAILABLE", str(exc), 502) from exc

        if profile.is_private:
            raise VerificationError(
                "PROFILE_PRIVATE",
                "Steam profile is private, its description cannot be read. "
                "Set Steam privacy setting 'My profile' to Public and try again",
                409,
            )
        if normalized.lower() not in profile.summary.lower():
            raise VerificationError(
                "CODE_NOT_IN_PROFILE",
                "Code was not found in the Steam profile description",
                409,
            )

        rank_tier, leaderboard_rank = self.steam.fetch_dota_rank(steam_id)
        name = profile.nickname.strip()[:64]
        with db.session(self.db_path) as conn:
            if not db.mark_verification_confirmed(conn, row["id"]):
                raise VerificationError(
                    "CODE_ALREADY_USED", "This confirmation code has already been used", 409
                )
            saved = db.upsert_profile(
                conn,
                steam_id,
                name,
                rank_tier,
                profile.avatar_url or None,
                leaderboard_rank,
            )
        return db.profile_to_dict(saved)

    def get_profile(self, steam_id):
        with db.session(self.db_path) as conn:
            row = db.get_profile_by_steam_id(conn, steam_id)
        if row is None:
            raise VerificationError("PROFILE_NOT_FOUND", "Profile not found", 404)
        return db.profile_to_dict(row)

    def ensure_profile_from_steam(self, steam_id):
        with db.session(self.db_path) as conn:
            row = db.get_profile_by_steam_id(conn, steam_id)
        if row is not None:
            return db.profile_to_dict(row)
        try:
            steam_profile = self.steam.fetch_profile(steam_id)
        except (SteamLinkError, SteamNotFoundError) as exc:
            raise VerificationError("PROFILE_NOT_FOUND", str(exc), 404) from exc
        except SteamError as exc:
            raise VerificationError("STEAM_UNAVAILABLE", str(exc), 502) from exc
        rank_tier, leaderboard_rank = self.steam.fetch_dota_rank(steam_id)
        name = (steam_profile.nickname or "").strip()[:64] or steam_id
        with db.session(self.db_path) as conn:
            saved = db.create_unverified_profile(
                conn,
                steam_id,
                name,
                rank_tier,
                steam_profile.avatar_url or None,
                leaderboard_rank,
            )
        return db.profile_to_dict(saved)

    def top_heroes(self, steam_id, limit=3):
        try:
            return self.steam.fetch_top_heroes(steam_id, limit=limit)
        except SteamError:
            return []

    def open_vanity(self, vanity):
        if not isinstance(vanity, str) or not VANITY_RE.match(vanity):
            raise VerificationError("INVALID_LINK", "Invalid Steam vanity URL", 400)
        try:
            steam_id = self.steam.resolve_steam_id(
                f"https://steamcommunity.com/id/{vanity}"
            )
        except SteamLinkError as exc:
            raise VerificationError("INVALID_LINK", str(exc), 400) from exc
        except SteamNotFoundError as exc:
            raise VerificationError("PROFILE_NOT_FOUND", str(exc), 404) from exc
        except SteamError as exc:
            raise VerificationError("STEAM_UNAVAILABLE", str(exc), 502) from exc
        return self.ensure_profile_from_steam(steam_id)

    def _require_author(self, author_steam_id):
        if not isinstance(author_steam_id, str) or not author_steam_id.strip():
            raise VerificationError("AUTHOR_REQUIRED", "Author steam_id is required", 400)
        return author_steam_id.strip()

    def _get_profile_row(self, conn, steam_id):
        row = db.get_profile_by_steam_id(conn, steam_id)
        if row is None:
            raise VerificationError("PROFILE_NOT_FOUND", "Profile not found", 404)
        return row

    def rate_profile(self, steam_id, author_steam_id, value, tags=None):
        author = self._require_author(author_steam_id)
        if isinstance(value, bool) or not isinstance(value, int) or value not in (-1, 1):
            raise VerificationError("INVALID_RATING", "Rating value must be 1 or -1", 400)
        cleaned_tags = normalize_rating_tags(value, tags)
        with db.session(self.db_path) as conn:
            profile = self._get_profile_row(conn, steam_id)
            if profile["steam_id"] == author:
                raise VerificationError("SELF_RATING", "You cannot rate your own profile", 400)
            if db.get_profile_by_steam_id(conn, author) is None:
                raise VerificationError("AUTHOR_NOT_FOUND", "Author profile not found", 404)
            try:
                db.add_profile_rating(
                    conn,
                    profile["id"],
                    author,
                    value,
                    MIN_POLITENESS_RATING,
                    MAX_POLITENESS_RATING,
                    cleaned_tags,
                )
            except db.RatingAlreadyExistsError as exc:
                raise VerificationError(
                    "RATING_ALREADY_EXISTS",
                    "You already rated this profile. Remove the old rating to change it",
                    409,
                ) from exc
            except db.RatingLimitError as exc:
                raise VerificationError(
                    "RATING_LIMIT_REACHED",
                    f"Rating must stay between {MIN_POLITENESS_RATING} "
                    f"and {MAX_POLITENESS_RATING}",
                    409,
                ) from exc
            updated = self._get_profile_row(conn, steam_id)
        return {
            "profile": db.profile_to_dict(updated),
            "author_rating": value,
            "author_tags": cleaned_tags,
        }

    def remove_rating(self, steam_id, author_steam_id):
        author = self._require_author(author_steam_id)
        with db.session(self.db_path) as conn:
            profile = self._get_profile_row(conn, steam_id)
            removed = db.remove_profile_rating(
                conn,
                profile["id"],
                author,
                MIN_POLITENESS_RATING,
                MAX_POLITENESS_RATING,
            )
            if removed is None:
                raise VerificationError("RATING_NOT_FOUND", "Rating not found", 404)
            updated = self._get_profile_row(conn, steam_id)
        return {"profile": db.profile_to_dict(updated), "author_rating": None}

    def set_profile_ratings(
        self, steam_id, politeness_rating=_UNSET, dota_rating=_UNSET
    ):
        has_politeness = politeness_rating is not _UNSET
        has_dota = dota_rating is not _UNSET
        if not has_politeness and not has_dota:
            raise VerificationError(
                "RATINGS_REQUIRED",
                "Provide politeness_rating or dota_rating",
                400,
            )
        if has_politeness and (
            isinstance(politeness_rating, bool)
            or not isinstance(politeness_rating, int)
            or not MIN_POLITENESS_RATING <= politeness_rating <= MAX_POLITENESS_RATING
        ):
            raise VerificationError(
                "INVALID_RATING",
                f"Politeness rating must be an integer between "
                f"{MIN_POLITENESS_RATING} and {MAX_POLITENESS_RATING}",
                400,
            )
        if has_dota and (
            isinstance(dota_rating, bool)
            or not isinstance(dota_rating, int)
            or not MIN_DOTA_RATING <= dota_rating <= MAX_DOTA_RATING
        ):
            raise VerificationError(
                "INVALID_DOTA_RATING",
                f"Dota rating must be an integer between "
                f"{MIN_DOTA_RATING} and {MAX_DOTA_RATING}",
                400,
            )
        with db.session(self.db_path) as conn:
            profile = self._get_profile_row(conn, steam_id)
            updated = db.set_profile_ratings(
                conn,
                profile["id"],
                politeness_rating if has_politeness else None,
                dota_rating if has_dota else None,
            )
        return db.profile_to_dict(updated)

    def create_discord_code(self, steam_id, redirect_uri, state=None):
        with db.session(self.db_path) as conn:
            profile = self._get_profile_row(conn, steam_id)
            code = secrets.token_urlsafe(32)
            expires_at = _format_time(
                _utc_now() + timedelta(seconds=self.discord_code_ttl_seconds)
            )
            db.create_discord_auth_code(
                conn,
                code,
                profile["steam_id"],
                redirect_uri,
                state,
                expires_at,
            )
        return code

    def exchange_discord_code(self, code, redirect_uri):
        if not isinstance(code, str) or not code.strip():
            raise VerificationError("CODE_REQUIRED", "Authorization code is required", 400)
        normalized = code.strip()
        with db.session(self.db_path) as conn:
            row = db.get_discord_auth_code(conn, normalized)
            if row is None:
                raise VerificationError(
                    "CODE_NOT_FOUND", "Unknown authorization code", 404
                )
            if row["status"] != "pending":
                raise VerificationError(
                    "CODE_ALREADY_USED",
                    "This authorization code has already been used",
                    409,
                )
            if _utc_now() > _parse_time(row["expires_at"]):
                raise VerificationError(
                    "CODE_EXPIRED", "Authorization code has expired", 410
                )
            if not isinstance(redirect_uri, str) or redirect_uri != row["redirect_uri"]:
                raise VerificationError(
                    "REDIRECT_URI_MISMATCH",
                    "redirect_uri does not match the authorization request",
                    400,
                )
            if not db.mark_discord_code_used(conn, row["id"]):
                raise VerificationError(
                    "CODE_ALREADY_USED",
                    "This authorization code has already been used",
                    409,
                )
            profile = db.get_profile_by_steam_id(conn, row["steam_id"])
            if profile is None:
                raise VerificationError("PROFILE_NOT_FOUND", "Profile not found", 404)
        return db.profile_to_dict(profile)

    def add_comment(self, steam_id, author_steam_id, text):
        author = self._require_author(author_steam_id)
        if not isinstance(text, str) or not text.strip():
            raise VerificationError("COMMENT_REQUIRED", "Comment text is required", 400)
        cleaned = text.strip()
        if len(cleaned) > MAX_COMMENT_LENGTH:
            raise VerificationError(
                "COMMENT_TOO_LONG",
                f"Comment must be at most {MAX_COMMENT_LENGTH} characters",
                400,
            )
        with db.session(self.db_path) as conn:
            profile = self._get_profile_row(conn, steam_id)
            if profile["steam_id"] == author:
                raise VerificationError("SELF_COMMENT", "You cannot comment on your own profile", 400)
            if db.get_profile_by_steam_id(conn, author) is None:
                raise VerificationError("AUTHOR_NOT_FOUND", "Author profile not found", 404)
            comment = db.create_profile_comment(conn, profile["id"], author, cleaned)
        return db.comment_to_dict(comment)

    def list_comments(self, steam_id):
        with db.session(self.db_path) as conn:
            profile = self._get_profile_row(conn, steam_id)
            rows = db.list_profile_comments(conn, profile["id"])
        return [db.comment_to_dict(row) for row in rows]

    def list_profiles(self):
        with db.session(self.db_path) as conn:
            rows = db.list_profiles(conn)
        return [db.profile_to_dict(row) for row in rows]

    def leaderboard(self, category="kind"):
        profiles = self.list_profiles()
        if category == "toxic":
            players = [p for p in profiles if p["politeness_rating"] < 0]
            players.sort(key=lambda p: (p["politeness_rating"], p["name"].casefold()))
        else:
            players = [p for p in profiles if p["politeness_rating"] > 0]
            players.sort(key=lambda p: (-p["politeness_rating"], p["name"].casefold()))
        return players

    def search_profiles(self, query):
        profiles = self.list_profiles()
        if not isinstance(query, str) or not query.strip():
            return profiles
        needle = query.strip().casefold()
        return [
            profile
            for profile in profiles
            if needle in profile["name"].casefold() or needle in profile["steam_id"]
        ]

    def search_steam(self, query):
        if not isinstance(query, str) or not query.strip():
            return []
        try:
            return self.steam.search_users(query.strip())
        except SteamError:
            return []

    def search_players(self, query):
        local = self.search_profiles(query)
        if not isinstance(query, str) or not query.strip():
            return {"profiles": local, "steam_results": []}
        steam_results = self.search_steam(query)
        known_ids = {r.get("steam_id") for r in steam_results if r.get("steam_id")}
        verified = (
            {p["steam_id"]: p for p in self.list_profiles() if p["steam_id"] in known_ids}
            if known_ids
            else {}
        )
        seen = {p["steam_id"] for p in local}
        remaining = []
        for result in steam_results:
            steam_id = result.get("steam_id")
            if steam_id and steam_id in verified:
                if steam_id not in seen:
                    local.append(verified[steam_id])
                    seen.add(steam_id)
                continue
            remaining.append(result)
        return {"profiles": local, "steam_results": remaining}

    def get_author_rating(self, steam_id, author_steam_id):
        with db.session(self.db_path) as conn:
            profile = self._get_profile_row(conn, steam_id)
            return db.get_author_rating(conn, profile["id"], author_steam_id)

    def get_profile_tags(self, steam_id):
        with db.session(self.db_path) as conn:
            profile = self._get_profile_row(conn, steam_id)
            rows = db.get_profile_tag_counts(conn, profile["id"])
        return [
            {
                "tag": row["tag"],
                "label": RATING_TAG_LABELS.get(row["tag"], row["tag"]),
                "count": row["count"],
                "sign": _tag_sign(row["tag"]),
            }
            for row in rows
        ]

    def get_author_tags(self, steam_id, author_steam_id):
        with db.session(self.db_path) as conn:
            profile = self._get_profile_row(conn, steam_id)
            tags = db.get_author_rating_tags(
                conn, profile["id"], author_steam_id
            )
        return [
            {
                "tag": tag,
                "label": RATING_TAG_LABELS.get(tag, tag),
                "sign": _tag_sign(tag),
            }
            for tag in tags
        ]
