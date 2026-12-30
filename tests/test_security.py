import re
import sys
import types

import pytest

import backend.db as db
import backend.app as app_module
from backend.app import (
    LOGIN_RATE_LIMIT,
    PROFILE_OPEN_RATE_LIMIT,
    SEARCH_RATE_LIMIT,
    create_app,
)

STEAM_ID = "76561198012345678"
AUTHOR_ID = "76561198087654321"
PROFILE_LINK = f"https://steamcommunity.com/profiles/{STEAM_ID}"
API_KEY = "test-ratings-api-key"


def register_profile(db_path, steam_id, name="Player"):
    with db.session(db_path) as conn:
        db.upsert_profile(conn, steam_id, name, 53, None)


def login_as(client, steam_id):
    with client.session_transaction() as sess:
        sess["steam_id"] = steam_id


def csrf_from(html):
    match = re.search(r'name="_csrf" value="([^"]+)"', html)
    assert match, "CSRF token not found in page"
    return match.group(1)


class TestRatingsApiKey:
    """Task 1: PUT ratings must require the server-side secret key."""

    def test_rejects_request_without_key(self, client, db_path, monkeypatch):
        monkeypatch.setenv("DOTA_RATINGS_API_KEY", API_KEY)
        register_profile(db_path, STEAM_ID)

        resp = client.put(
            f"/api/profiles/{STEAM_ID}/ratings",
            json={"politeness_rating": 7, "dota_rating": 3465},
        )

        assert resp.status_code == 401
        assert resp.get_json()["code"] == "RATINGS_KEY_INVALID"
        profile = client.get(f"/api/profiles/{STEAM_ID}").get_json()
        assert profile["politeness_rating"] == 0
        assert profile["dota_rating"] == 0

    def test_rejects_request_with_wrong_key(self, client, db_path, monkeypatch):
        monkeypatch.setenv("DOTA_RATINGS_API_KEY", API_KEY)
        register_profile(db_path, STEAM_ID)

        resp = client.put(
            f"/api/profiles/{STEAM_ID}/ratings",
            json={"dota_rating": 3465},
            headers={"X-API-Key": "wrong-key"},
        )

        assert resp.status_code == 401
        assert client.get(f"/api/profiles/{STEAM_ID}").get_json()["dota_rating"] == 0

    def test_rejects_request_when_server_key_is_not_configured(
        self, client, db_path, monkeypatch
    ):
        monkeypatch.delenv("DOTA_RATINGS_API_KEY", raising=False)
        register_profile(db_path, STEAM_ID)

        resp = client.put(
            f"/api/profiles/{STEAM_ID}/ratings",
            json={"dota_rating": 3465},
            headers={"X-API-Key": ""},
        )

        assert resp.status_code == 401
        assert resp.get_json()["code"] == "RATINGS_KEY_INVALID"
        assert client.get(f"/api/profiles/{STEAM_ID}").get_json()["dota_rating"] == 0

    def test_accepts_x_api_key(self, client, db_path, monkeypatch):
        monkeypatch.setenv("DOTA_RATINGS_API_KEY", API_KEY)
        register_profile(db_path, STEAM_ID)

        resp = client.put(
            f"/api/profiles/{STEAM_ID}/ratings",
            json={"politeness_rating": 7, "dota_rating": 3465},
            headers={"X-API-Key": API_KEY},
        )

        assert resp.status_code == 200
        assert resp.get_json()["politeness_rating"] == 7
        assert resp.get_json()["dota_rating"] == 3465

    def test_accepts_authorization_bearer(self, client, db_path, monkeypatch):
        monkeypatch.setenv("DOTA_RATINGS_API_KEY", API_KEY)
        register_profile(db_path, STEAM_ID)

        resp = client.put(
            f"/api/profiles/{STEAM_ID}/ratings",
            json={"dota_rating": 100},
            headers={"Authorization": f"Bearer {API_KEY}"},
        )

        assert resp.status_code == 200
        assert resp.get_json()["dota_rating"] == 100


class TestLoginCodeBinding:
    """Task 2: a login code only confirms in the browser that requested it."""

    def test_other_browser_cannot_confirm_foreign_code(self, app, db_path, fake_steam):
        fake_steam.add_profile(STEAM_ID, nickname="Miracle-")
        victim = app.test_client()
        attacker = app.test_client()

        victim_html = victim.get("/login").get_data(as_text=True)
        started = victim.post(
            "/login",
            data={"link": PROFILE_LINK, "_csrf": csrf_from(victim_html)},
        )
        assert started.status_code == 200
        confirm_html = started.get_data(as_text=True)
        code = re.search(r'name="code" value="([^"]+)"', confirm_html).group(1)

        # The victim was tricked into pasting the attacker's requested code.
        fake_steam.set_summary(STEAM_ID, f"About: {code}")

        attacker_html = attacker.get("/login").get_data(as_text=True)
        attack = attacker.post(
            "/login/confirm",
            data={"code": code, "_csrf": csrf_from(attacker_html)},
        )

        assert attack.status_code == 400
        assert "Код не совпадает с кодом, выданным в этом браузере" in attack.get_data(
            as_text=True
        )
        with attacker.session_transaction() as sess:
            assert "steam_id" not in sess
        assert attacker.get("/api/me").status_code == 401

        # The browser that requested the code can still confirm it.
        confirmed = victim.post(
            "/login/confirm",
            data={"code": code, "_csrf": csrf_from(confirm_html)},
        )
        assert confirmed.status_code == 302
        with victim.session_transaction() as sess:
            assert sess["steam_id"] == STEAM_ID

    def test_confirm_without_pending_login_is_rejected(self, client, db_path, fake_steam):
        fake_steam.add_profile(STEAM_ID, nickname="Miracle-")
        register_profile(db_path, STEAM_ID, "Miracle-")
        fake_steam.set_summary(STEAM_ID, "DOTA2-ABCDEF")

        page = client.get("/login").get_data(as_text=True)
        resp = client.post(
            "/login/confirm",
            data={"code": "DOTA2-ABCDEF", "_csrf": csrf_from(page)},
        )

        assert resp.status_code == 400
        with client.session_transaction() as sess:
            assert "steam_id" not in sess

    def test_confirm_page_warns_about_foreign_codes(self, client, fake_steam):
        fake_steam.add_profile(STEAM_ID, nickname="Miracle-")
        page = client.get("/login").get_data(as_text=True)
        started = client.post(
            "/login",
            data={"link": PROFILE_LINK, "_csrf": csrf_from(page)},
        )
        html = started.get_data(as_text=True)
        lowered = html.lower()
        assert "чужие коды" in lowered
        assert "не вставляйте" in lowered


class TestRemoveRatingClamping:
    """Task 3: removing a rating never causes HTTP 500 at the scale bound."""

    def test_remove_at_upper_bound_returns_200_and_clamps(self, client, db_path):
        register_profile(db_path, STEAM_ID, "Target")
        register_profile(db_path, AUTHOR_ID, "Author")
        with db.session(db_path) as conn:
            profile = db.get_profile_by_steam_id(conn, STEAM_ID)
            db.add_profile_rating(
                conn, profile["id"], AUTHOR_ID, -1, -10, 10, ["toxic"]
            )
            conn.execute(
                "UPDATE profiles SET politeness_rating = 10 WHERE id = ?",
                (profile["id"],),
            )

        login_as(client, AUTHOR_ID)
        resp = client.delete(f"/api/profiles/{STEAM_ID}/rating")

        assert resp.status_code == 200
        assert resp.get_json()["author_rating"] is None
        assert resp.get_json()["profile"]["politeness_rating"] == 10


class TestDotaRatingMaximum:
    """Task 4: too large dota_rating returns 400 instead of HTTP 500."""

    def test_value_above_maximum_is_rejected(self, client, db_path, monkeypatch):
        monkeypatch.setenv("DOTA_RATINGS_API_KEY", API_KEY)
        register_profile(db_path, STEAM_ID)

        too_big = client.put(
            f"/api/profiles/{STEAM_ID}/ratings",
            json={"dota_rating": 100001},
            headers={"X-API-Key": API_KEY},
        )
        assert too_big.status_code == 400
        assert too_big.get_json()["code"] == "INVALID_DOTA_RATING"

        maximum = client.put(
            f"/api/profiles/{STEAM_ID}/ratings",
            json={"dota_rating": 100000},
            headers={"X-API-Key": API_KEY},
        )
        assert maximum.status_code == 200
        assert maximum.get_json()["dota_rating"] == 100000


class TestVerifyConfirmBehavior:
    """Task 5: API verify/confirm behaviour matches the documentation."""

    def test_docs_do_not_promise_session_cookie(self, client):
        html = client.get("/docs").get_data(as_text=True)
        assert "сохраняет сессионную cookie" not in html
        assert "Сессия и cookie не создаются" in html

    def test_verify_confirm_returns_profile_without_creating_session(
        self, client, fake_steam
    ):
        fake_steam.add_profile(STEAM_ID, nickname="Miracle-")
        started = client.post("/api/verify/start", json={"link": PROFILE_LINK})
        code = started.get_json()["code"]
        fake_steam.set_summary(STEAM_ID, f"code: {code}")

        confirmed = client.post("/api/verify/confirm", json={"code": code})

        assert confirmed.status_code == 200
        assert confirmed.get_json()["steam_id"] == STEAM_ID
        assert client.get("/api/me").status_code == 401


class TestDiscordRedirectAllowlist:
    """Task 6: Discord redirect_uri allowlist is default-deny."""

    def test_unset_allowlist_rejects_every_redirect(
        self, client, db_path, monkeypatch
    ):
        monkeypatch.delenv("DOTA_DISCORD_ALLOWED_REDIRECTS", raising=False)
        register_profile(db_path, STEAM_ID)
        login_as(client, STEAM_ID)

        resp = client.get(
            "/discord/authorize",
            query_string={"redirect_uri": "https://bot.example/callback"},
        )

        assert resp.status_code == 400

    def test_empty_allowlist_rejects_every_redirect(self, client, db_path, monkeypatch):
        monkeypatch.setenv("DOTA_DISCORD_ALLOWED_REDIRECTS", "")
        register_profile(db_path, STEAM_ID)
        login_as(client, STEAM_ID)

        resp = client.get(
            "/discord/authorize",
            query_string={"redirect_uri": "https://bot.example/callback"},
        )

        assert resp.status_code == 400

    def test_listed_redirect_is_allowed(self, client, db_path, monkeypatch):
        monkeypatch.setenv(
            "DOTA_DISCORD_ALLOWED_REDIRECTS", "https://bot.example/callback"
        )
        register_profile(db_path, STEAM_ID)
        login_as(client, STEAM_ID)

        resp = client.get(
            "/discord/authorize",
            query_string={"redirect_uri": "https://bot.example/callback"},
        )

        assert resp.status_code == 200

    def test_unlisted_redirect_is_rejected_when_allowlist_set(
        self, client, db_path, monkeypatch
    ):
        monkeypatch.setenv(
            "DOTA_DISCORD_ALLOWED_REDIRECTS", "https://bot.example/callback"
        )
        register_profile(db_path, STEAM_ID)
        login_as(client, STEAM_ID)

        resp = client.get(
            "/discord/authorize",
            query_string={"redirect_uri": "https://evil.example/callback"},
        )

        assert resp.status_code == 400


class TestRateLimits:
    """Task 7: login, search and opening new profiles are rate limited."""

    def test_login_requests_get_429(self, client):
        for _ in range(LOGIN_RATE_LIMIT):
            assert client.post("/login", data={}).status_code == 400

        limited = client.post("/login", data={})
        assert limited.status_code == 429
        assert "Слишком много запросов" in limited.get_data(as_text=True)

    def test_page_search_gets_429(self, client):
        for _ in range(SEARCH_RATE_LIMIT):
            assert client.get("/?q=abc").status_code == 200

        assert client.get("/?q=abc").status_code == 429

    def test_api_search_gets_429_json(self, client):
        for _ in range(SEARCH_RATE_LIMIT):
            assert client.get("/api/profiles?q=abc").status_code == 200

        limited = client.get("/api/profiles?q=abc")
        assert limited.status_code == 429
        assert limited.get_json()["code"] == "RATE_LIMITED"

    def test_opening_new_profiles_gets_429(self, client):
        for _ in range(PROFILE_OPEN_RATE_LIMIT):
            assert client.get("/profiles/76561198099999999").status_code == 404

        assert client.get("/profiles/76561198099999999").status_code == 429


class TestSecureCookies:
    """Task 8: SESSION_COOKIE_SECURE is enabled on the production server."""

    def test_secure_cookie_is_enabled_by_default(self, db_path, fake_steam, monkeypatch):
        monkeypatch.delenv("DOTA_COOKIE_SECURE", raising=False)
        application = create_app(db_path=db_path, steam_client=fake_steam)
        assert application.config["SESSION_COOKIE_SECURE"] is True

    def test_local_http_can_disable_secure_cookie(self, db_path, fake_steam, monkeypatch):
        monkeypatch.setenv("DOTA_COOKIE_SECURE", "0")
        application = create_app(db_path=db_path, steam_client=fake_steam)
        assert application.config["SESSION_COOKIE_SECURE"] is False


class TestServerLaunch:
    """Task 9: waitress without reload, default host 127.0.0.1."""

    def test_main_uses_waitress_on_localhost(self, monkeypatch):
        calls = {}

        def fake_serve(app, host, port):
            calls.update(app=app, host=host, port=port)

        monkeypatch.setitem(
            sys.modules, "waitress", types.SimpleNamespace(serve=fake_serve)
        )
        monkeypatch.delenv("DOTA_HOST", raising=False)
        monkeypatch.delenv("DOTA_PORT", raising=False)
        monkeypatch.setattr(app_module, "create_app", lambda: "fake-app")

        app_module.main()

        assert calls == {"app": "fake-app", "host": "127.0.0.1", "port": 8000}


class TestRatingTags:
    def test_tags_are_required_for_api_rating(self, client, db_path):
        register_profile(db_path, STEAM_ID, "Target")
        register_profile(db_path, AUTHOR_ID, "Author")
        login_as(client, AUTHOR_ID)

        resp = client.post(
            f"/api/profiles/{STEAM_ID}/rating", json={"value": 1}
        )

        assert resp.status_code == 400
        assert resp.get_json()["code"] == "TAGS_REQUIRED"
        assert client.get(f"/api/profiles/{STEAM_ID}").get_json()["politeness_rating"] == 0

    @pytest.mark.parametrize(
        "value,tags",
        [
            (1, ["toxic"]),
            (-1, ["friendly"]),
            (1, ["unknown"]),
            (1, "friendly,toxic"),
        ],
    )
    def test_wrong_tags_are_rejected(self, client, db_path, value, tags):
        register_profile(db_path, STEAM_ID, "Target")
        register_profile(db_path, AUTHOR_ID, "Author")
        login_as(client, AUTHOR_ID)

        resp = client.post(
            f"/api/profiles/{STEAM_ID}/rating",
            json={"value": value, "tags": tags},
        )

        assert resp.status_code == 400
        assert resp.get_json()["code"] == "INVALID_TAGS"

    def test_tags_are_saved_shown_and_removed_with_rating(self, client, db_path):
        register_profile(db_path, STEAM_ID, "Target")
        register_profile(db_path, AUTHOR_ID, "Author")
        login_as(client, AUTHOR_ID)

        created = client.post(
            f"/api/profiles/{STEAM_ID}/rating",
            json={"value": 1, "tags": ["friendly", "supportive"]},
        )
        assert created.status_code == 201
        body = created.get_json()
        assert body["author_rating"] == 1
        assert sorted(body["author_tags"]) == ["friendly", "supportive"]

        page = client.get(f"/profiles/{STEAM_ID}").get_data(as_text=True)
        assert "tag-chip-positive" in page
        assert "Дружелюбный" in page
        assert "Поддерживающий" in page
        assert "×1" in page

        removed = client.delete(f"/api/profiles/{STEAM_ID}/rating")
        assert removed.status_code == 200
        with db.session(db_path) as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM profile_rating_tags"
            ).fetchone()[0]
        assert count == 0
