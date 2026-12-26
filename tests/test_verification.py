import re

import pytest

import backend.db as db
from backend.service import VerificationError, VerificationService
from backend.steam import SteamError

STEAM_ID = "76561198012345678"
PROFILE_LINK = f"https://steamcommunity.com/profiles/{STEAM_ID}"
CODE_RE = re.compile(r"^DOTA2-[A-Z0-9]{6}$")


@pytest.fixture
def service(db_path, fake_steam):
    return VerificationService(db_path=db_path, steam_client=fake_steam, ttl_seconds=900)


def error_code(exc_info):
    return exc_info.value.code


class TestStart:
    def test_start_returns_code_and_stores_pending(self, service, db_path, fake_steam):
        fake_steam.add_profile(STEAM_ID)

        result = service.start(PROFILE_LINK)

        assert result["steam_id"] == STEAM_ID
        assert CODE_RE.match(result["code"])
        assert result["expires_at"].endswith("Z")
        with db.session(db_path) as conn:
            row = db.get_verification_by_code(conn, result["code"])
        assert row["steam_id"] == STEAM_ID
        assert row["status"] == "pending"

    def test_start_resolves_vanity_link(self, service, fake_steam):
        fake_steam.add_profile(STEAM_ID)
        fake_steam.vanities["notorious"] = STEAM_ID

        result = service.start("https://steamcommunity.com/id/notorious/")

        assert result["steam_id"] == STEAM_ID

    def test_start_rejects_invalid_link(self, service):
        with pytest.raises(VerificationError) as exc_info:
            service.start("https://example.com/not-steam")
        assert error_code(exc_info) == "INVALID_LINK"
        assert exc_info.value.http_status == 400

    def test_start_rejects_missing_link(self, service):
        with pytest.raises(VerificationError) as exc_info:
            service.start(None)
        assert error_code(exc_info) == "INVALID_LINK"
        assert exc_info.value.http_status == 400

    def test_start_unknown_vanity_returns_not_found(self, service):
        with pytest.raises(VerificationError) as exc_info:
            service.start("https://steamcommunity.com/id/doesnotexist/")
        assert error_code(exc_info) == "PROFILE_NOT_FOUND"
        assert exc_info.value.http_status == 404

    def test_start_maps_steam_outage_to_502(self, service, fake_steam):
        fake_steam.vanities["notorious"] = STEAM_ID

        def boom(link):
            raise SteamError("Steam request failed")

        fake_steam.resolve_steam_id = boom
        with pytest.raises(VerificationError) as exc_info:
            service.start("https://steamcommunity.com/id/notorious/")
        assert error_code(exc_info) == "STEAM_UNAVAILABLE"
        assert exc_info.value.http_status == 502

    def test_new_code_invalidates_previous_pending(self, service, fake_steam):
        fake_steam.add_profile(STEAM_ID)
        first = service.start(PROFILE_LINK)
        second = service.start(PROFILE_LINK)
        assert first["code"] != second["code"]

        fake_steam.set_summary(STEAM_ID, f"code: {first['code']}")
        with pytest.raises(VerificationError) as exc_info:
            service.confirm(first["code"])
        assert error_code(exc_info) == "CODE_NOT_FOUND"

        fake_steam.set_summary(STEAM_ID, f"code: {second['code']}")
        profile = service.confirm(second["code"])
        assert profile["steam_id"] == STEAM_ID


class TestConfirm:
    def test_full_verification_flow(self, service, db_path, fake_steam):
        fake_steam.add_profile(
            STEAM_ID,
            nickname="Miracle-",
            avatar_url="https://avatars.example/miracle_full.jpg",
            rank_tier=53,
        )
        started = service.start(PROFILE_LINK)

        with pytest.raises(VerificationError) as exc_info:
            service.confirm(started["code"])
        assert error_code(exc_info) == "CODE_NOT_IN_PROFILE"
        assert exc_info.value.http_status == 409

        fake_steam.set_summary(STEAM_ID, f"My profile. Verify: {started['code']}")
        profile = service.confirm(started["code"])

        assert profile["name"] == "Miracle-"
        assert profile["steam_id"] == STEAM_ID
        assert profile["rank_tier"] == 53
        assert profile["rank_label"] == "Legend 3"
        assert profile["dota_rating"] == 0
        assert profile["politeness_rating"] == 0.0
        assert profile["avatar_url"] == "https://avatars.example/miracle_full.jpg"

        with db.session(db_path) as conn:
            row = db.get_verification_by_code(conn, started["code"])
            stored = db.get_profile_by_steam_id(conn, STEAM_ID)
        assert row["status"] == "confirmed"
        assert row["confirmed_at"] is not None
        assert stored["name"] == "Miracle-"

    def test_private_profile_reports_private_error(self, service, fake_steam):
        fake_steam.add_profile(STEAM_ID, is_private=True)
        started = service.start(PROFILE_LINK)

        with pytest.raises(VerificationError) as exc_info:
            service.confirm(started["code"])
        assert error_code(exc_info) == "PROFILE_PRIVATE"
        assert exc_info.value.http_status == 409

        fake_steam.set_private(STEAM_ID, False)
        fake_steam.set_summary(STEAM_ID, started["code"])
        profile = service.confirm(started["code"])
        assert profile["steam_id"] == STEAM_ID

    def test_code_match_is_case_insensitive_and_trimmed(self, service, fake_steam):
        fake_steam.add_profile(STEAM_ID)
        started = service.start(PROFILE_LINK)
        fake_steam.set_summary(STEAM_ID, started["code"].lower())

        profile = service.confirm(f"  {started['code'].lower()}  ")

        assert profile["steam_id"] == STEAM_ID

    def test_code_is_single_use(self, service, fake_steam):
        fake_steam.add_profile(STEAM_ID)
        started = service.start(PROFILE_LINK)
        fake_steam.set_summary(STEAM_ID, started["code"])
        service.confirm(started["code"])

        with pytest.raises(VerificationError) as exc_info:
            service.confirm(started["code"])
        assert error_code(exc_info) == "CODE_ALREADY_USED"
        assert exc_info.value.http_status == 409

    def test_unknown_code(self, service):
        with pytest.raises(VerificationError) as exc_info:
            service.confirm("DOTA2-ZZZZZZ")
        assert error_code(exc_info) == "CODE_NOT_FOUND"
        assert exc_info.value.http_status == 404

    @pytest.mark.parametrize("code", ["", "   ", None, 123])
    def test_missing_code(self, service, code):
        with pytest.raises(VerificationError) as exc_info:
            service.confirm(code)
        assert error_code(exc_info) == "CODE_REQUIRED"
        assert exc_info.value.http_status == 400

    def test_expired_code(self, db_path, fake_steam):
        fake_steam.add_profile(STEAM_ID)
        expired_service = VerificationService(
            db_path=db_path, steam_client=fake_steam, ttl_seconds=-60
        )
        started = expired_service.start(PROFILE_LINK)
        fake_steam.set_summary(STEAM_ID, started["code"])

        with pytest.raises(VerificationError) as exc_info:
            expired_service.confirm(started["code"])
        assert error_code(exc_info) == "CODE_EXPIRED"
        assert exc_info.value.http_status == 410

    def test_steam_outage_during_confirm(self, service, fake_steam):
        fake_steam.add_profile(STEAM_ID)
        started = service.start(PROFILE_LINK)
        fake_steam.errors["fetch_profile"] = SteamError("Steam request failed")

        with pytest.raises(VerificationError) as exc_info:
            service.confirm(started["code"])
        assert error_code(exc_info) == "STEAM_UNAVAILABLE"
        assert exc_info.value.http_status == 502

    def test_reverification_updates_profile_and_keeps_politeness(self, service, db_path, fake_steam):
        fake_steam.add_profile(STEAM_ID, nickname="OldNick", avatar_url="https://a/old.jpg", rank_tier=12)
        first = service.start(PROFILE_LINK)
        fake_steam.set_summary(STEAM_ID, first["code"])
        service.confirm(first["code"])

        with db.session(db_path) as conn:
            conn.execute(
                "UPDATE profiles SET politeness_rating = 4.5 WHERE steam_id = ?", (STEAM_ID,)
            )

        fake_steam.add_profile(
            STEAM_ID,
            nickname="NewNick",
            avatar_url="https://a/new.jpg",
            rank_tier=61,
            leaderboard_rank=None,
        )
        second = service.start(PROFILE_LINK)
        fake_steam.set_summary(STEAM_ID, second["code"])
        profile = service.confirm(second["code"])

        assert profile["name"] == "NewNick"
        assert profile["rank_tier"] == 61
        assert profile["rank_label"] == "Ancient 1"
        assert profile["avatar_url"] == "https://a/new.jpg"
        assert profile["politeness_rating"] == 4.5
        with db.session(db_path) as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM profiles WHERE steam_id = ?", (STEAM_ID,)
            ).fetchone()[0]
        assert count == 1


class TestGetProfile:
    def test_returns_saved_profile(self, service, fake_steam):
        fake_steam.add_profile(STEAM_ID, nickname="Miracle-", rank_tier=53)
        started = service.start(PROFILE_LINK)
        fake_steam.set_summary(STEAM_ID, started["code"])
        service.confirm(started["code"])

        profile = service.get_profile(STEAM_ID)
        assert profile["name"] == "Miracle-"
        assert profile["rank_tier"] == 53
        assert profile["rank_label"] == "Legend 3"

    def test_unknown_profile(self, service):
        with pytest.raises(VerificationError) as exc_info:
            service.get_profile(STEAM_ID)
        assert error_code(exc_info) == "PROFILE_NOT_FOUND"
        assert exc_info.value.http_status == 404
