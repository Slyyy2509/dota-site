import html as html_module
import re
import secrets
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from urllib.parse import quote_plus, unquote, urlencode, urlsplit

import requests

STEAM_ID64_BASE = 76561197960265728
STEAM_ID64_RE = re.compile(r"^7656119\d{10}$")
VANITY_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
ALLOWED_HOSTS = {"steamcommunity.com", "www.steamcommunity.com"}

PROFILE_XML_URL = "https://steamcommunity.com/profiles/{steam_id}/?xml=1"
VANITY_XML_URL = "https://steamcommunity.com/id/{vanity}/?xml=1"
OPENDOTA_PLAYER_URL = "https://api.opendota.com/api/players/{account_id}"
OPENDOTA_PLAYER_HEROES_URL = "https://api.opendota.com/api/players/{account_id}/heroes"
OPENDOTA_HERO_CONSTANTS_URL = "https://api.opendota.com/api/constants/heroes"
HERO_IMAGE_BASE_URL = "https://cdn.cloudflare.steamstatic.com"
HERO_CACHE_TTL_SECONDS = 6 * 3600
HERO_CONSTANTS_TTL_SECONDS = 24 * 3600
USER_SEARCH_PAGE_URL = "https://steamcommunity.com/search/users/?q={query}&l=english"
USER_SEARCH_AJAX_URL = "https://steamcommunity.com/search/SearchCommunityAjax"
SESSION_ID_RE = re.compile(r'g_sessionID\s*=\s*"([0-9a-fA-F]+)"')
SEARCH_SESSION_TTL_SECONDS = 1800
SEARCH_RESULT_NAME_RE = re.compile(
    r'<a class="searchPersonaName" href="([^"]+)">(.*?)</a>', re.S
)
SEARCH_RESULT_AVATAR_RE = re.compile(
    r'<div class="avatarMedium"><a[^>]*>\s*<img src="([^"]+)"'
)
SEARCH_RESULT_CUSTOM_URL_RE = re.compile(
    r"Custom URL:\s*steamcommunity\.com/id/<span[^>]*>([^<]+)</span>"
)


class SteamError(Exception):
    """Steam or Dota API is unavailable or returned unexpected data."""


class SteamLinkError(SteamError):
    """The supplied Steam profile link is not a supported Steam community URL."""


class SteamNotFoundError(SteamError):
    """The Steam profile does not exist or cannot be read."""


@dataclass(frozen=True)
class SteamProfile:
    steam_id: str
    nickname: str
    avatar_url: str
    summary: str
    is_private: bool = False


def parse_user_search_html(html, limit=10):
    results = []
    blocks = html.split('<div class="search_row"')[1:]
    for block in blocks:
        name_match = SEARCH_RESULT_NAME_RE.search(block)
        if name_match is None:
            continue
        href = html_module.unescape(name_match.group(1))
        name = html_module.unescape(re.sub(r"<[^>]+>", "", name_match.group(2))).strip()
        if not name:
            continue
        avatar_match = SEARCH_RESULT_AVATAR_RE.search(block)
        avatar_url = (
            html_module.unescape(avatar_match.group(1)) if avatar_match else None
        )
        steam_id_match = re.search(r"/profiles/(7656119\d{10})", href)
        steam_id = steam_id_match.group(1) if steam_id_match else None
        custom_url_match = SEARCH_RESULT_CUSTOM_URL_RE.search(block)
        custom_url = (
            html_module.unescape(custom_url_match.group(1)).strip()
            if custom_url_match
            else None
        )
        results.append(
            {
                "name": name,
                "steam_id": steam_id,
                "custom_url": custom_url,
                "avatar_url": avatar_url,
                "profile_url": href,
            }
        )
        if len(results) >= limit:
            break
    return results


def parse_profile_link(link):
    """Return ("profiles", steam_id64) or ("id", vanity_name)."""
    if not isinstance(link, str):
        raise SteamLinkError("Steam profile link must be a string")
    value = link.strip()
    if not value:
        raise SteamLinkError("Steam profile link is empty")
    if "://" not in value:
        value = "https://" + value
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https"):
        raise SteamLinkError("Steam profile link must be an http(s) URL")
    if (parts.hostname or "").lower() not in ALLOWED_HOSTS:
        raise SteamLinkError("Only steamcommunity.com profile links are supported")
    segments = [unquote(s) for s in parts.path.split("/") if s]
    if len(segments) >= 2 and segments[0] == "profiles" and STEAM_ID64_RE.match(segments[1]):
        return ("profiles", segments[1])
    if len(segments) >= 2 and segments[0] == "id" and VANITY_RE.match(segments[1]):
        return ("id", segments[1])
    raise SteamLinkError(
        "Link must look like https://steamcommunity.com/profiles/<steam_id> "
        "or https://steamcommunity.com/id/<nickname>"
    )


class SteamClient:
    def __init__(self, session=None, timeout=10):
        self._session = session or requests.Session()
        self._timeout = timeout
        self._search_session_id = None
        self._search_session_fetched_at = 0.0
        self._search_lock = threading.Lock()
        self._hero_cache = {}
        self._hero_constants = None
        self._hero_constants_at = 0.0
        self._hero_lock = threading.Lock()

    def _get_xml(self, url):
        # Steam caches ?xml=1 responses for an hour (max-age=3600), so a fresh
        # privacy state or summary would not be visible without a cache buster.
        url = f"{url}&cb={secrets.token_hex(4)}"
        try:
            resp = self._session.get(url, timeout=self._timeout)
        except requests.RequestException as exc:
            raise SteamError("Steam request failed") from exc
        if resp.status_code == 404:
            raise SteamNotFoundError("Steam profile not found")
        if resp.status_code != 200:
            raise SteamError(f"Steam returned HTTP {resp.status_code}")
        try:
            root = ET.fromstring(resp.content)
        except ET.ParseError as exc:
            raise SteamError("Steam returned invalid XML") from exc
        error = root.find("error")
        if error is not None:
            message = (error.text or "").strip() or "Steam profile not found"
            raise SteamNotFoundError(message)
        return root

    def resolve_steam_id(self, link):
        kind, value = parse_profile_link(link)
        if kind == "profiles":
            return value
        root = self._get_xml(VANITY_XML_URL.format(vanity=value))
        steam_id = (root.findtext("steamID64") or "").strip()
        if not STEAM_ID64_RE.match(steam_id):
            raise SteamError("Could not resolve SteamID64 for this profile link")
        return steam_id

    def fetch_profile(self, steam_id):
        if not isinstance(steam_id, str) or not STEAM_ID64_RE.match(steam_id):
            raise SteamLinkError("Invalid SteamID64")
        root = self._get_xml(PROFILE_XML_URL.format(steam_id=steam_id))
        nickname = (root.findtext("steamID") or "").strip()
        if not nickname:
            raise SteamError("Steam profile has no nickname")
        avatar_url = (root.findtext("avatarFull") or "").strip()
        summary = root.findtext("summary") or ""
        privacy_state = (root.findtext("privacyState") or "").strip().lower()
        return SteamProfile(
            steam_id=steam_id,
            nickname=nickname,
            avatar_url=avatar_url,
            summary=summary,
            is_private=privacy_state == "private",
        )

    def fetch_dota_rank(self, steam_id):
        """Best-effort official medal from OpenDota; returns (rank_tier, leaderboard_rank)."""
        account_id = int(steam_id) - STEAM_ID64_BASE
        url = OPENDOTA_PLAYER_URL.format(account_id=account_id)
        try:
            resp = self._session.get(url, timeout=self._timeout)
        except requests.RequestException:
            return None, None
        if resp.status_code != 200:
            return None, None
        try:
            data = resp.json()
        except ValueError:
            return None, None
        if not isinstance(data, dict):
            return None, None
        rank_tier = data.get("rank_tier")
        if isinstance(rank_tier, bool) or not isinstance(rank_tier, int) or rank_tier < 11:
            rank_tier = None
        leaderboard_rank = data.get("leaderboard_rank")
        if (
            isinstance(leaderboard_rank, bool)
            or not isinstance(leaderboard_rank, int)
            or leaderboard_rank <= 0
        ):
            leaderboard_rank = None
        return rank_tier, leaderboard_rank

    def _get_json(self, url):
        try:
            resp = self._session.get(url, timeout=self._timeout)
        except requests.RequestException:
            return None
        if resp.status_code != 200:
            return None
        try:
            return resp.json()
        except ValueError:
            return None

    def _hero_constants_map(self):
        now = time.monotonic()
        with self._hero_lock:
            if (
                self._hero_constants is not None
                and now - self._hero_constants_at < HERO_CONSTANTS_TTL_SECONDS
            ):
                return self._hero_constants
        data = self._get_json(OPENDOTA_HERO_CONSTANTS_URL)
        if not isinstance(data, dict):
            return self._hero_constants or {}
        with self._hero_lock:
            self._hero_constants = data
            self._hero_constants_at = time.monotonic()
        return data

    def fetch_top_heroes(self, steam_id, limit=3):
        """Most played heroes with winrate from OpenDota, cached per steam_id."""
        if not isinstance(steam_id, str) or not STEAM_ID64_RE.match(steam_id):
            return []
        now = time.monotonic()
        with self._hero_lock:
            cached = self._hero_cache.get(steam_id)
            if cached is not None and now - cached[0] < HERO_CACHE_TTL_SECONDS:
                return cached[1]
        account_id = int(steam_id) - STEAM_ID64_BASE
        rows = self._get_json(
            OPENDOTA_PLAYER_HEROES_URL.format(account_id=account_id)
        )
        if not isinstance(rows, list):
            return []
        played = [
            row
            for row in rows
            if isinstance(row, dict)
            and isinstance(row.get("hero_id"), int)
            and not isinstance(row.get("hero_id"), bool)
            and isinstance(row.get("games"), int)
            and not isinstance(row.get("games"), bool)
            and row["games"] > 0
        ]
        played.sort(key=lambda row: row["games"], reverse=True)
        constants = self._hero_constants_map()
        heroes = []
        for row in played[:limit]:
            hero_id = row["hero_id"]
            meta = constants.get(hero_id) or constants.get(str(hero_id)) or {}
            wins = row.get("win")
            if isinstance(wins, bool) or not isinstance(wins, int):
                wins = 0
            games = row["games"]
            heroes.append(
                {
                    "hero_id": hero_id,
                    "name": meta.get("localized_name") or f"Hero {hero_id}",
                    "icon_url": self._hero_icon_url(meta, hero_id),
                    "games": games,
                    "winrate": round(wins * 100 / games),
                }
            )
        with self._hero_lock:
            self._hero_cache[steam_id] = (time.monotonic(), heroes)
        return heroes

    @staticmethod
    def _hero_icon_url(meta, hero_id):
        internal = meta.get("name")
        if isinstance(internal, str) and internal.startswith("npc_dota_hero_"):
            short = internal[len("npc_dota_hero_"):]
            return (
                f"{HERO_IMAGE_BASE_URL}/apps/dota2/images/dota_react/heroes/{short}.png"
            )
        img = meta.get("img")
        if isinstance(img, str) and img:
            if img.startswith("http"):
                return img.rstrip("?")
            if img.startswith("/"):
                return HERO_IMAGE_BASE_URL + img.rstrip("?")
        return None

    def _get_search_session_id(self, query, force=False):
        with self._search_lock:
            now = time.monotonic()
            if (
                not force
                and self._search_session_id
                and now - self._search_session_fetched_at < SEARCH_SESSION_TTL_SECONDS
            ):
                return self._search_session_id
            url = USER_SEARCH_PAGE_URL.format(query=quote_plus(query))
            try:
                resp = self._session.get(url, timeout=self._timeout)
            except requests.RequestException as exc:
                raise SteamError("Steam search request failed") from exc
            if resp.status_code != 200:
                raise SteamError(f"Steam search returned HTTP {resp.status_code}")
            text = resp.content.decode("utf-8", errors="replace")
            match = SESSION_ID_RE.search(text)
            if match is None:
                raise SteamError("Steam search session could not be initialized")
            self._search_session_id = match.group(1)
            self._search_session_fetched_at = now
            return self._search_session_id

    def _fetch_search_ajax(self, query, session_id):
        params = {
            "text": query,
            "filter": "users",
            "sessionid": session_id,
            "steamid_user": "false",
            "page": 1,
        }
        url = USER_SEARCH_AJAX_URL + "?" + urlencode(params)
        try:
            resp = self._session.get(url, timeout=self._timeout)
        except requests.RequestException as exc:
            raise SteamError("Steam search request failed") from exc
        return resp

    def search_users(self, query, limit=10):
        if not isinstance(query, str) or not query.strip():
            return []
        query = query.strip()

        link_candidate = query if "://" in query else "https://" + query
        if "steamcommunity.com" in query.lower():
            try:
                kind, value = parse_profile_link(query)
            except SteamLinkError:
                return []
            try:
                steam_id = (
                    value if kind == "profiles" else self.resolve_steam_id(link_candidate)
                )
                profile = self.fetch_profile(steam_id)
            except SteamNotFoundError:
                return []
            return [self._search_result_from_profile(profile)]

        if STEAM_ID64_RE.match(query):
            try:
                profile = self.fetch_profile(query)
            except SteamNotFoundError:
                return []
            return [self._search_result_from_profile(profile)]

        session_id = self._get_search_session_id(query)
        resp = self._fetch_search_ajax(query, session_id)
        if resp.status_code == 401:
            session_id = self._get_search_session_id(query, force=True)
            resp = self._fetch_search_ajax(query, session_id)
        if resp.status_code != 200:
            raise SteamError(f"Steam search returned HTTP {resp.status_code}")
        try:
            data = resp.json()
        except ValueError as exc:
            raise SteamError("Steam search returned invalid JSON") from exc
        if not isinstance(data, dict) or not data.get("success"):
            return []
        return parse_user_search_html(data.get("html", ""), limit=limit)

    @staticmethod
    def _search_result_from_profile(profile):
        return {
            "name": profile.nickname,
            "steam_id": profile.steam_id,
            "custom_url": None,
            "avatar_url": profile.avatar_url or None,
            "profile_url": f"https://steamcommunity.com/profiles/{profile.steam_id}",
        }
