import sqlite3

import pytest

import backend.db as db
from backend.steam import SteamError

STEAM_ID = "76561198012345678"
AUTHOR_ID = "76561198087654321"
OTHER_ID = "76561198011111111"
PROFILE_LINK = f"https://steamcommunity.com/profiles/{STEAM_ID}"


def register_profile(db_path, steam_id, name="Player"):
    with db.session(db_path) as conn:
        db.upsert_profile(conn, steam_id, name, 53, None)


def login_as(client, steam_id):
    with client.session_transaction() as sess:
        sess["steam_id"] = steam_id


def test_health(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.get_json() == {"status": "ok"}


def test_verify_start_returns_code(client, fake_steam):
    fake_steam.add_profile(STEAM_ID)

    resp = client.post("/api/verify/start", json={"link": PROFILE_LINK})

    assert resp.status_code == 201
    data = resp.get_json()
    assert data["steam_id"] == STEAM_ID
    assert data["code"].startswith("DOTA2-")
    assert data["expires_at"].endswith("Z")


def test_verify_start_invalid_link(client):
    resp = client.post("/api/verify/start", json={"link": "https://example.com/x"})
    assert resp.status_code == 400
    data = resp.get_json()
    assert data["code"] == "INVALID_LINK"
    assert data["error"]


def test_verify_start_without_json_body(client):
    resp = client.post("/api/verify/start")
    assert resp.status_code == 400
    assert resp.get_json()["code"] == "INVALID_LINK"


def test_verify_start_steam_error_returns_502(client, fake_steam):
    fake_steam.vanities["notorious"] = STEAM_ID

    def boom(link):
        raise SteamError("Steam request failed")

    fake_steam.resolve_steam_id = boom
    resp = client.post("/api/verify/start", json={"link": "https://steamcommunity.com/id/notorious/"})
    assert resp.status_code == 502
    assert resp.get_json()["code"] == "STEAM_UNAVAILABLE"


def test_full_flow_over_http(client, fake_steam):
    fake_steam.add_profile(
        STEAM_ID,
        nickname="Miracle-",
        avatar_url="https://avatars.example/miracle_full.jpg",
        rank_tier=53,
    )
    start = client.post("/api/verify/start", json={"link": PROFILE_LINK})
    code = start.get_json()["code"]

    failed = client.post("/api/verify/confirm", json={"code": code})
    assert failed.status_code == 409
    assert failed.get_json()["code"] == "CODE_NOT_IN_PROFILE"

    fake_steam.set_summary(STEAM_ID, f"Verification code: {code}")
    confirmed = client.post("/api/verify/confirm", json={"code": code})

    assert confirmed.status_code == 200
    profile = confirmed.get_json()
    assert profile["name"] == "Miracle-"
    assert profile["steam_id"] == STEAM_ID
    assert profile["rank_tier"] == 53
    assert profile["leaderboard_rank"] is None
    assert profile["rank_label"] == "Legend 3"
    assert profile["rank_icon_url"].endswith("rank_icon_5.png")
    assert profile["dota_rating"] == 0
    assert profile["politeness_rating"] == 0.0
    assert profile["avatar_url"] == "https://avatars.example/miracle_full.jpg"

    fetched = client.get(f"/api/profiles/{STEAM_ID}")
    assert fetched.status_code == 200
    assert fetched.get_json()["name"] == "Miracle-"


def test_private_profile_returns_409(client, fake_steam):
    fake_steam.add_profile(STEAM_ID, is_private=True)
    code = client.post("/api/verify/start", json={"link": PROFILE_LINK}).get_json()["code"]

    resp = client.post("/api/verify/confirm", json={"code": code})

    assert resp.status_code == 409
    assert resp.get_json()["code"] == "PROFILE_PRIVATE"


def test_verify_confirm_unknown_code(client):
    resp = client.post("/api/verify/confirm", json={"code": "DOTA2-NOPE00"})
    assert resp.status_code == 404
    assert resp.get_json()["code"] == "CODE_NOT_FOUND"


def test_verify_confirm_missing_code(client):
    resp = client.post("/api/verify/confirm", json={})
    assert resp.status_code == 400
    assert resp.get_json()["code"] == "CODE_REQUIRED"


def test_verify_confirm_without_json_body(client):
    resp = client.post("/api/verify/confirm")
    assert resp.status_code == 400
    assert resp.get_json()["code"] == "CODE_REQUIRED"


def test_get_unknown_profile(client):
    resp = client.get(f"/api/profiles/{STEAM_ID}")
    assert resp.status_code == 404
    assert resp.get_json()["code"] == "PROFILE_NOT_FOUND"


def test_search_profiles_by_nickname_and_steam_id(client, db_path):
    register_profile(db_path, STEAM_ID, "Miracle-")
    register_profile(db_path, AUTHOR_ID, "Дружелюбный игрок")

    all_profiles = client.get("/api/profiles").get_json()["profiles"]
    assert len(all_profiles) == 2

    by_nick = client.get("/api/profiles?q=miracle").get_json()["profiles"]
    assert [p["steam_id"] for p in by_nick] == [STEAM_ID]

    by_cyrillic = client.get("/api/profiles?q=ДРУЖЕЛЮБНЫЙ").get_json()["profiles"]
    assert [p["steam_id"] for p in by_cyrillic] == [AUTHOR_ID]

    by_id = client.get(f"/api/profiles?q={AUTHOR_ID[-6:]}").get_json()["profiles"]
    assert [p["steam_id"] for p in by_id] == [AUTHOR_ID]

    empty = client.get("/api/profiles?q=no-such-player").get_json()["profiles"]
    assert empty == []


def test_search_profiles_merges_steam_results(client, db_path, fake_steam):
    register_profile(db_path, STEAM_ID, "Miracle-")
    fake_steam.user_search["flusk"] = [
        {
            "name": "Flusk",
            "steam_id": None,
            "custom_url": "VallfiK",
            "avatar_url": "https://avatars.example/flusk.jpg",
            "profile_url": "https://steamcommunity.com/id/VallfiK",
        }
    ]

    data = client.get("/api/profiles?q=Flusk").get_json()
    assert data["profiles"] == []
    assert data["steam_results"][0]["name"] == "Flusk"
    assert data["steam_results"][0]["profile_url"] == "https://steamcommunity.com/id/VallfiK"

    fake_steam.errors["search_users"] = SteamError("Steam is down")
    data = client.get("/api/profiles?q=Flusk").get_json()
    assert data["steam_results"] == []


def test_search_profiles_promotes_verified_steam_result(client, db_path, fake_steam):
    register_profile(db_path, STEAM_ID, "Miracle-")
    fake_steam.user_search["miracle"] = [
        {
            "name": "Miracle-",
            "steam_id": STEAM_ID,
            "custom_url": None,
            "avatar_url": None,
            "profile_url": f"https://steamcommunity.com/profiles/{STEAM_ID}",
        }
    ]

    data = client.get("/api/profiles?q=miracle").get_json()
    assert [p["steam_id"] for p in data["profiles"]] == [STEAM_ID]
    assert data["steam_results"] == []


class TestProfileRating:
    def test_default_rating_is_zero(self, client, db_path):
        register_profile(db_path, STEAM_ID)
        profile = client.get(f"/api/profiles/{STEAM_ID}").get_json()
        assert profile["politeness_rating"] == 0

    def test_rating_adds_and_subtracts_by_one(self, client, db_path):
        register_profile(db_path, STEAM_ID)
        register_profile(db_path, AUTHOR_ID)
        register_profile(db_path, OTHER_ID)

        login_as(client, AUTHOR_ID)
        up = client.post(
            f"/api/profiles/{STEAM_ID}/rating",
            json={"value": 1, "tags": ["friendly"]},
        )
        assert up.status_code == 201
        assert up.get_json()["profile"]["politeness_rating"] == 1
        assert up.get_json()["author_rating"] == 1

        login_as(client, OTHER_ID)
        down = client.post(
            f"/api/profiles/{STEAM_ID}/rating",
            json={"value": -1, "tags": ["toxic"]},
        )
        assert down.status_code == 201
        assert down.get_json()["profile"]["politeness_rating"] == 0
        assert down.get_json()["author_rating"] == -1

    def test_negative_rating_allowed(self, client, db_path):
        register_profile(db_path, STEAM_ID)
        register_profile(db_path, AUTHOR_ID)
        login_as(client, AUTHOR_ID)
        resp = client.post(
            f"/api/profiles/{STEAM_ID}/rating",
            json={"value": -1, "tags": ["toxic"]},
        )
        assert resp.status_code == 201
        assert resp.get_json()["profile"]["politeness_rating"] == -1

    def test_cannot_rate_own_profile(self, client, db_path):
        register_profile(db_path, STEAM_ID)
        login_as(client, STEAM_ID)
        resp = client.post(
            f"/api/profiles/{STEAM_ID}/rating",
            json={"value": 1, "tags": ["friendly"]},
        )
        assert resp.status_code == 400
        assert resp.get_json()["code"] == "SELF_RATING"
        profile = client.get(f"/api/profiles/{STEAM_ID}").get_json()
        assert profile["politeness_rating"] == 0

    def test_only_one_rating_per_author(self, client, db_path):
        register_profile(db_path, STEAM_ID)
        register_profile(db_path, AUTHOR_ID)
        login_as(client, AUTHOR_ID)
        client.post(
            f"/api/profiles/{STEAM_ID}/rating",
            json={"value": 1, "tags": ["friendly"]},
        )

        second = client.post(
            f"/api/profiles/{STEAM_ID}/rating",
            json={"value": 1, "tags": ["friendly"]},
        )
        assert second.status_code == 409
        assert second.get_json()["code"] == "RATING_ALREADY_EXISTS"
        profile = client.get(f"/api/profiles/{STEAM_ID}").get_json()
        assert profile["politeness_rating"] == 1

    def test_remove_old_rating_then_rate_again(self, client, db_path):
        register_profile(db_path, STEAM_ID)
        register_profile(db_path, AUTHOR_ID)
        login_as(client, AUTHOR_ID)
        client.post(
            f"/api/profiles/{STEAM_ID}/rating",
            json={"value": 1, "tags": ["friendly"]},
        )

        removed = client.delete(f"/api/profiles/{STEAM_ID}/rating")
        assert removed.status_code == 200
        assert removed.get_json()["profile"]["politeness_rating"] == 0
        assert removed.get_json()["author_rating"] is None

        changed = client.post(
            f"/api/profiles/{STEAM_ID}/rating",
            json={"value": -1, "tags": ["toxic"]},
        )
        assert changed.status_code == 201
        assert changed.get_json()["profile"]["politeness_rating"] == -1

    def test_rating_endpoints_require_login(self, client, db_path):
        register_profile(db_path, STEAM_ID)
        rate = client.post(
            f"/api/profiles/{STEAM_ID}/rating",
            json={"value": 1, "author_steam_id": AUTHOR_ID},
        )
        assert rate.status_code == 401
        assert rate.get_json()["code"] == "AUTH_REQUIRED"

        remove = client.delete(f"/api/profiles/{STEAM_ID}/rating")
        assert remove.status_code == 401
        assert remove.get_json()["code"] == "AUTH_REQUIRED"

        me = client.get("/api/me")
        assert me.status_code == 401
        assert me.get_json()["code"] == "AUTH_REQUIRED"

    def test_api_me_returns_logged_in_profile(self, client, db_path):
        register_profile(db_path, AUTHOR_ID, "Author")
        login_as(client, AUTHOR_ID)
        resp = client.get("/api/me")
        assert resp.status_code == 200
        assert resp.get_json()["steam_id"] == AUTHOR_ID
        assert resp.get_json()["name"] == "Author"

    def test_remove_unknown_rating_returns_404(self, client, db_path):
        register_profile(db_path, STEAM_ID)
        register_profile(db_path, AUTHOR_ID)
        login_as(client, AUTHOR_ID)
        resp = client.delete(f"/api/profiles/{STEAM_ID}/rating")
        assert resp.status_code == 404
        assert resp.get_json()["code"] == "RATING_NOT_FOUND"

    def test_rating_bounds_are_enforced(self, client, db_path):
        register_profile(db_path, STEAM_ID)
        register_profile(db_path, AUTHOR_ID)
        login_as(client, AUTHOR_ID)
        with db.session(db_path) as conn:
            conn.execute(
                "UPDATE profiles SET politeness_rating = -10 WHERE steam_id = ?",
                (STEAM_ID,),
            )

        too_low = client.post(
            f"/api/profiles/{STEAM_ID}/rating",
            json={"value": -1, "tags": ["toxic"]},
        )
        assert too_low.status_code == 409
        assert too_low.get_json()["code"] == "RATING_LIMIT_REACHED"
        assert client.get(f"/api/profiles/{STEAM_ID}").get_json()["politeness_rating"] == -10

        with db.session(db_path) as conn:
            conn.execute(
                "UPDATE profiles SET politeness_rating = 10 WHERE steam_id = ?",
                (STEAM_ID,),
            )
        too_high = client.post(
            f"/api/profiles/{STEAM_ID}/rating",
            json={"value": 1, "tags": ["friendly"]},
        )
        assert too_high.status_code == 409
        assert too_high.get_json()["code"] == "RATING_LIMIT_REACHED"
        assert client.get(f"/api/profiles/{STEAM_ID}").get_json()["politeness_rating"] == 10

    def test_invalid_rating_value(self, client, db_path):
        register_profile(db_path, STEAM_ID)
        register_profile(db_path, AUTHOR_ID)
        login_as(client, AUTHOR_ID)
        for value in (0, 2, -2, "1", True, None):
            resp = client.post(
                f"/api/profiles/{STEAM_ID}/rating",
                json={"value": value},
            )
            assert resp.status_code == 400
            assert resp.get_json()["code"] == "INVALID_RATING"

    def test_rating_unknown_session_author(self, client, db_path):
        register_profile(db_path, STEAM_ID)
        login_as(client, AUTHOR_ID)
        resp = client.post(
            f"/api/profiles/{STEAM_ID}/rating",
            json={"value": 1, "tags": ["friendly"]},
        )
        assert resp.status_code == 401
        assert resp.get_json()["code"] == "AUTH_REQUIRED"

    def test_rating_unknown_profile(self, client, db_path):
        register_profile(db_path, AUTHOR_ID)
        login_as(client, AUTHOR_ID)
        resp = client.post(
            f"/api/profiles/{STEAM_ID}/rating",
            json={"value": 1, "tags": ["friendly"]},
        )
        assert resp.status_code == 404
        assert resp.get_json()["code"] == "PROFILE_NOT_FOUND"


class TestProfileComments:
    def test_add_and_list_comments(self, client, db_path):
        register_profile(db_path, STEAM_ID, "Target")
        register_profile(db_path, AUTHOR_ID, "Author")
        register_profile(db_path, OTHER_ID, "Other")

        login_as(client, AUTHOR_ID)
        first = client.post(
            f"/api/profiles/{STEAM_ID}/comments",
            json={"text": "  Good teammate  "},
        )
        assert first.status_code == 201
        body = first.get_json()
        assert body["text"] == "Good teammate"
        assert body["author_steam_id"] == AUTHOR_ID
        assert body["author_name"] == "Author"
        assert body["created_at"].endswith("Z")

        login_as(client, OTHER_ID)
        client.post(
            f"/api/profiles/{STEAM_ID}/comments",
            json={"text": "Second comment"},
        )
        listed = client.get(f"/api/profiles/{STEAM_ID}/comments")
        assert listed.status_code == 200
        comments = listed.get_json()["comments"]
        assert [c["text"] for c in comments] == ["Second comment", "Good teammate"]
        assert comments[0]["author_name"] == "Other"

    def test_cannot_comment_own_profile(self, client, db_path):
        register_profile(db_path, STEAM_ID)
        login_as(client, STEAM_ID)
        resp = client.post(
            f"/api/profiles/{STEAM_ID}/comments",
            json={"text": "hello"},
        )
        assert resp.status_code == 400
        assert resp.get_json()["code"] == "SELF_COMMENT"
        comments = client.get(f"/api/profiles/{STEAM_ID}/comments").get_json()["comments"]
        assert comments == []

    def test_comment_validation(self, client, db_path):
        register_profile(db_path, STEAM_ID)
        register_profile(db_path, AUTHOR_ID)
        login_as(client, AUTHOR_ID)
        for text in (None, "", "   ", 123):
            resp = client.post(
                f"/api/profiles/{STEAM_ID}/comments",
                json={"text": text},
            )
            assert resp.status_code == 400
            assert resp.get_json()["code"] == "COMMENT_REQUIRED"

        too_long = client.post(
            f"/api/profiles/{STEAM_ID}/comments",
            json={"text": "x" * 1001},
        )
        assert too_long.status_code == 400
        assert too_long.get_json()["code"] == "COMMENT_TOO_LONG"

    def test_comment_requires_login_and_known_author(self, client, db_path):
        register_profile(db_path, STEAM_ID)
        missing = client.post(
            f"/api/profiles/{STEAM_ID}/comments",
            json={"text": "hello"},
        )
        assert missing.status_code == 401
        assert missing.get_json()["code"] == "AUTH_REQUIRED"

        login_as(client, AUTHOR_ID)
        unknown = client.post(
            f"/api/profiles/{STEAM_ID}/comments",
            json={"text": "hello"},
        )
        assert unknown.status_code == 401
        assert unknown.get_json()["code"] == "AUTH_REQUIRED"

    def test_comments_unknown_profile(self, client, db_path):
        register_profile(db_path, AUTHOR_ID)
        listed = client.get(f"/api/profiles/{STEAM_ID}/comments")
        assert listed.status_code == 404
        login_as(client, AUTHOR_ID)
        added = client.post(
            f"/api/profiles/{STEAM_ID}/comments",
            json={"text": "hello"},
        )
        assert added.status_code == 404
        assert added.get_json()["code"] == "PROFILE_NOT_FOUND"


class TestIntegrationRatings:
    API_KEY = "test-ratings-key"

    @pytest.fixture(autouse=True)
    def _ratings_api_key(self, monkeypatch):
        monkeypatch.setenv("DOTA_RATINGS_API_KEY", self.API_KEY)

    def put_ratings(self, client, payload):
        return client.put(
            f"/api/profiles/{STEAM_ID}/ratings",
            json=payload,
            headers={"X-API-Key": self.API_KEY},
        )

    def test_update_both_ratings_with_key(self, client, db_path):
        register_profile(db_path, STEAM_ID)
        resp = self.put_ratings(client, {"politeness_rating": 7, "dota_rating": 3465})
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["politeness_rating"] == 7
        assert data["dota_rating"] == 3465

        fetched = client.get(f"/api/profiles/{STEAM_ID}").get_json()
        assert fetched["politeness_rating"] == 7
        assert fetched["dota_rating"] == 3465

    def test_partial_update_keeps_other_rating(self, client, db_path):
        register_profile(db_path, STEAM_ID)
        self.put_ratings(client, {"politeness_rating": 7, "dota_rating": 3465})

        only_politeness = self.put_ratings(client, {"politeness_rating": -3})
        assert only_politeness.status_code == 200
        assert only_politeness.get_json()["politeness_rating"] == -3
        assert only_politeness.get_json()["dota_rating"] == 3465

        only_dota = self.put_ratings(client, {"dota_rating": 4200})
        assert only_dota.status_code == 200
        assert only_dota.get_json()["politeness_rating"] == -3
        assert only_dota.get_json()["dota_rating"] == 4200

    def test_validation_errors(self, client, db_path):
        register_profile(db_path, STEAM_ID)

        for value in (-11, 11, "5", 1.5, True, None):
            resp = self.put_ratings(client, {"politeness_rating": value})
            assert resp.status_code == 400
            assert resp.get_json()["code"] == "INVALID_RATING"

        for value in (-1, "high", 1.5, True, None):
            resp = self.put_ratings(client, {"dota_rating": value})
            assert resp.status_code == 400
            assert resp.get_json()["code"] == "INVALID_DOTA_RATING"

        empty = self.put_ratings(client, {})
        assert empty.status_code == 400
        assert empty.get_json()["code"] == "RATINGS_REQUIRED"

    def test_no_body(self, client, db_path):
        register_profile(db_path, STEAM_ID)
        no_body = client.put(
            f"/api/profiles/{STEAM_ID}/ratings",
            headers={"X-API-Key": self.API_KEY},
        )
        assert no_body.status_code == 400
        assert no_body.get_json()["code"] == "RATINGS_REQUIRED"

    def test_unknown_profile(self, client):
        resp = self.put_ratings(client, {"dota_rating": 100})
        assert resp.status_code == 404
        assert resp.get_json()["code"] == "PROFILE_NOT_FOUND"


class TestSteamProfileGeneration:
    def test_profile_page_creates_unverified_profile_from_steam(self, client, db_path, fake_steam):
        fake_steam.add_profile(
            STEAM_ID,
            nickname="Miracle-",
            avatar_url="https://avatars.example/miracle.jpg",
            rank_tier=61,
        )

        page = client.get(f"/profiles/{STEAM_ID}")
        assert page.status_code == 200
        assert "Miracle-" in page.get_data(as_text=True)

        profile = client.get(f"/api/profiles/{STEAM_ID}").get_json()
        assert profile["name"] == "Miracle-"
        assert profile["rank_tier"] == 61
        assert profile["rank_label"] == "Ancient 1"
        assert profile["dota_rating"] == 0
        assert profile["politeness_rating"] == 0
        assert profile["avatar_url"] == "https://avatars.example/miracle.jpg"
        assert profile["verified"] is False

        fake_steam.profiles.pop(STEAM_ID)
        again = client.get(f"/profiles/{STEAM_ID}")
        assert again.status_code == 200

    def test_generated_profile_can_be_rated_and_commented(self, client, db_path, fake_steam):
        fake_steam.add_profile(STEAM_ID, nickname="Miracle-")
        register_profile(db_path, AUTHOR_ID, "Author")
        client.get(f"/profiles/{STEAM_ID}")
        login_as(client, AUTHOR_ID)

        rated = client.post(f"/api/profiles/{STEAM_ID}/rating", json={"value": 1, "tags": ["friendly"]})
        assert rated.status_code == 201
        assert rated.get_json()["profile"]["politeness_rating"] == 1

        commented = client.post(
            f"/api/profiles/{STEAM_ID}/comments", json={"text": "GG"}
        )
        assert commented.status_code == 201
        listed = client.get(f"/api/profiles/{STEAM_ID}/comments").get_json()["comments"]
        assert [c["text"] for c in listed] == ["GG"]

    def test_steam_search_result_opens_local_generated_profile(self, client, fake_steam):
        fake_steam.add_profile(STEAM_ID, nickname="Flusk", rank_tier=73)
        fake_steam.user_search["flusk"] = [
            {
                "name": "Flusk",
                "steam_id": STEAM_ID,
                "custom_url": None,
                "avatar_url": None,
                "profile_url": f"https://steamcommunity.com/profiles/{STEAM_ID}",
            }
        ]

        results = client.get("/api/profiles?q=Flusk").get_json()["steam_results"]
        assert results[0]["steam_id"] == STEAM_ID

        page = client.get(f"/profiles/{STEAM_ID}")
        assert page.status_code == 200
        assert "Flusk" in page.get_data(as_text=True)
        assert client.get(f"/api/profiles/{STEAM_ID}").get_json()["verified"] is False

    def test_vanity_route_resolves_and_creates_profile(self, client, fake_steam):
        fake_steam.add_profile(STEAM_ID, nickname="Flusk", rank_tier=73)
        fake_steam.vanities["VallfiK"] = STEAM_ID

        resp = client.get("/steam/VallfiK")
        assert resp.status_code == 302
        assert resp.headers["Location"].endswith(f"/profiles/{STEAM_ID}")
        profile = client.get(f"/api/profiles/{STEAM_ID}").get_json()
        assert profile["name"] == "Flusk"
        assert profile["verified"] is False

    def test_generated_profile_errors(self, client, fake_steam):
        unknown = client.get("/profiles/76561198099999999")
        assert unknown.status_code == 404

        fake_steam.add_profile(STEAM_ID, nickname="Miracle-")
        fake_steam.errors["fetch_profile"] = SteamError("down")
        down = client.get(f"/profiles/{STEAM_ID}")
        assert down.status_code == 502

        bad_vanity = client.get("/steam/bad$name")
        assert bad_vanity.status_code == 400

    def test_verification_claims_generated_profile(self, client, db_path, fake_steam):
        fake_steam.add_profile(STEAM_ID, nickname="Miracle-", rank_tier=61)
        register_profile(db_path, AUTHOR_ID, "Author")
        client.get(f"/profiles/{STEAM_ID}")
        before = client.get(f"/api/profiles/{STEAM_ID}").get_json()
        login_as(client, AUTHOR_ID)
        client.post(f"/api/profiles/{STEAM_ID}/rating", json={"value": 1, "tags": ["friendly"]})
        client.post(f"/api/profiles/{STEAM_ID}/comments", json={"text": "GG"})
        with client.session_transaction() as sess:
            sess.pop("steam_id", None)

        code = client.post(
            "/api/verify/start", json={"link": PROFILE_LINK}
        ).get_json()["code"]
        fake_steam.set_summary(STEAM_ID, f"Verification code: {code}")
        confirmed = client.post("/api/verify/confirm", json={"code": code})

        assert confirmed.status_code == 200
        profile = confirmed.get_json()
        assert profile["id"] == before["id"]
        assert profile["verified"] is True
        assert profile["politeness_rating"] == 1
        comments = client.get(f"/api/profiles/{STEAM_ID}/comments").get_json()["comments"]
        assert [c["text"] for c in comments] == ["GG"]


def test_init_db_migrates_missing_verified_column(tmp_path):
    path = tmp_path / "pre_verified.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE profiles (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            name              TEXT NOT NULL,
            steam_id          TEXT NOT NULL UNIQUE,
            dota_rating       INTEGER NOT NULL DEFAULT 0,
            politeness_rating INTEGER NOT NULL DEFAULT 0
                              CHECK (politeness_rating BETWEEN -10 AND 10),
            avatar_url        TEXT,
            created_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            updated_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
        );
        INSERT INTO profiles (name, steam_id) VALUES ('Old Player', '76561198012345678');
        """
    )
    conn.commit()
    conn.close()

    db.init_db(path)

    with db.session(path) as conn:
        row = db.get_profile_by_steam_id(conn, STEAM_ID)
        assert row["verified"] == 1
        assert row["rank_tier"] is None
        assert row["leaderboard_rank"] is None


def test_init_db_migrates_missing_dota_rating_column(tmp_path):
    path = tmp_path / "pre_dota_rating.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE profiles (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            name              TEXT NOT NULL,
            steam_id          TEXT NOT NULL UNIQUE,
            politeness_rating INTEGER NOT NULL DEFAULT 0
                              CHECK (politeness_rating BETWEEN -10 AND 10),
            avatar_url        TEXT,
            created_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            updated_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
        );
        INSERT INTO profiles (name, steam_id) VALUES ('Old Player', '76561198012345678');
        """
    )
    conn.commit()
    conn.close()

    db.init_db(path)

    with db.session(path) as conn:
        row = db.get_profile_by_steam_id(conn, STEAM_ID)
        assert row["dota_rating"] == 0


def test_init_db_migrates_old_politeness_scale(tmp_path):
    path = tmp_path / "legacy.db"

    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE profiles (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            name              TEXT NOT NULL,
            steam_id          TEXT NOT NULL UNIQUE,
            dota_rating       INTEGER NOT NULL DEFAULT 0,
            politeness_rating REAL NOT NULL DEFAULT 0
                              CHECK (politeness_rating BETWEEN 0 AND 5),
            avatar_url        TEXT,
            created_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            updated_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
        );
        INSERT INTO profiles (name, steam_id, dota_rating, politeness_rating)
        VALUES ('Old Player', '76561198012345678', 1000, 4.6);
        """
    )
    conn.commit()
    conn.close()

    db.init_db(path)

    with db.session(path) as conn:
        row = db.get_profile_by_steam_id(conn, STEAM_ID)
        assert row["name"] == "Old Player"
        assert row["politeness_rating"] == 5
        conn.execute("UPDATE profiles SET politeness_rating = -10 WHERE id = ?", (row["id"],))
        count = conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' AND name = 'profiles_legacy'"
        ).fetchone()[0]
        assert count == 0
