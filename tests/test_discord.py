import html
import re
from urllib.parse import parse_qs, urlsplit

import backend.db as db
from backend.app import create_app
from tests.fakes import AutoPasteSteamClient

STEAM_ID = "76561198012345678"
REDIRECT_URI = "https://bot.example/callback"


def register_profile(db_path, steam_id=STEAM_ID, name="Miracle-"):
    with db.session(db_path) as conn:
        db.upsert_profile(conn, steam_id, name, 53, None)


def login_as(client, steam_id=STEAM_ID):
    with client.session_transaction() as sess:
        sess["steam_id"] = steam_id


def set_ratings(db_path, politeness_rating=0, dota_rating=0):
    with db.session(db_path) as conn:
        row = db.get_profile_by_steam_id(conn, STEAM_ID)
        db.set_profile_ratings(
            conn,
            row["id"],
            politeness_rating=politeness_rating,
            dota_rating=dota_rating,
        )


def csrf_from(page_html):
    match = re.search(r'name="_csrf" value="([^"]+)"', page_html)
    assert match, "CSRF token not found in page"
    return match.group(1)


def authorize_url(redirect_uri=REDIRECT_URI, state="discord-123"):
    return {
        "redirect_uri": redirect_uri,
        "state": state,
    }


def approve(client, redirect_uri=REDIRECT_URI, state="discord-123"):
    page = client.get("/discord/authorize", query_string=authorize_url(redirect_uri, state))
    assert page.status_code == 200
    csrf = csrf_from(page.get_data(as_text=True))
    return client.post(
        "/discord/authorize",
        data={
            "_csrf": csrf,
            "redirect_uri": redirect_uri,
            "state": state,
            "decision": "approve",
        },
    )


def redirect_params(response):
    location = response.headers["Location"]
    parts = urlsplit(location)
    return parts, parse_qs(parts.query)


def test_authorize_redirects_to_login_then_shows_consent_page(client, db_path):
    register_profile(db_path)
    set_ratings(db_path, politeness_rating=7, dota_rating=3465)

    resp = client.get("/discord/authorize", query_string=authorize_url())
    assert resp.status_code == 302
    location = resp.headers["Location"]
    assert location.startswith("/login?next=")
    login_page = client.get(location)
    assert login_page.status_code == 200
    match = re.search(r'name="next" value="([^"]*)"', login_page.get_data(as_text=True))
    next_url = html.unescape(match.group(1))
    assert next_url.startswith("/discord/authorize?")
    assert "redirect_uri=https://bot.example/callback" in next_url
    assert "state=discord-123" in next_url

    login_as(client)
    page = client.get("/discord/authorize", query_string=authorize_url())
    assert page.status_code == 200
    page_html = page.get_data(as_text=True)
    assert "Подтверждение для Discord-бота" in page_html
    assert "Miracle-" in page_html
    assert "Согласиться" in page_html
    assert "Отклонить" in page_html
    assert REDIRECT_URI in page_html


def test_approve_redirects_with_code_and_token_returns_profile(client, db_path):
    register_profile(db_path)
    set_ratings(db_path, politeness_rating=7, dota_rating=3465)
    login_as(client)

    resp = approve(client, redirect_uri=REDIRECT_URI + "?from=bot")
    assert resp.status_code == 302
    parts, query = redirect_params(resp)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == REDIRECT_URI
    assert query["state"] == ["discord-123"]
    assert query["from"] == ["bot"]
    assert "error" not in query
    code = query["code"][0]

    token = client.post(
        "/api/discord/token",
        json={"code": code, "redirect_uri": REDIRECT_URI + "?from=bot"},
    )
    assert token.status_code == 200
    profile = token.get_json()
    assert profile["steam_id"] == STEAM_ID
    assert profile["name"] == "Miracle-"
    assert profile["politeness_rating"] == 7
    assert profile["dota_rating"] == 3465
    assert profile["rank_label"] == "Legend 3"

    reused = client.post(
        "/api/discord/token",
        json={"code": code, "redirect_uri": REDIRECT_URI + "?from=bot"},
    )
    assert reused.status_code == 409
    assert reused.get_json()["code"] == "CODE_ALREADY_USED"


def test_deny_redirects_with_access_denied(client, db_path):
    register_profile(db_path)
    login_as(client)
    page = client.get("/discord/authorize", query_string=authorize_url())
    csrf = csrf_from(page.get_data(as_text=True))
    resp = client.post(
        "/discord/authorize",
        data={
            "_csrf": csrf,
            "redirect_uri": REDIRECT_URI,
            "state": "discord-123",
            "decision": "deny",
        },
    )
    assert resp.status_code == 302
    parts, query = redirect_params(resp)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == REDIRECT_URI
    assert query["error"] == ["access_denied"]
    assert query["state"] == ["discord-123"]
    assert "code" not in query


def test_authorize_requires_csrf_for_consent(client, db_path):
    register_profile(db_path)
    login_as(client)
    resp = client.post(
        "/discord/authorize",
        data={
            "redirect_uri": REDIRECT_URI,
            "state": "discord-123",
            "decision": "approve",
        },
    )
    assert resp.status_code == 400


def test_redirect_uri_validation(client, db_path):
    register_profile(db_path)
    login_as(client)

    missing = client.get("/discord/authorize")
    assert missing.status_code == 400

    for bad in (
        "ftp://bot.example/callback",
        "javascript:alert(1)",
        "https://user:pass@bot.example/callback",
        "https://bot.example/" + "a" * 2000,
    ):
        resp = client.get("/discord/authorize", query_string={"redirect_uri": bad})
        assert resp.status_code == 400, bad


def test_redirect_uri_allowlist(db_path, fake_steam, monkeypatch):
    register_profile(db_path)
    monkeypatch.setenv("DOTA_DISCORD_ALLOWED_REDIRECTS", REDIRECT_URI)
    app = create_app(db_path=db_path, steam_client=fake_steam)
    app.config["TESTING"] = True
    test_client = app.test_client()
    login_as(test_client)

    allowed = test_client.get("/discord/authorize", query_string=authorize_url())
    assert allowed.status_code == 200

    denied = test_client.get(
        "/discord/authorize",
        query_string={"redirect_uri": "https://evil.example/callback"},
    )
    assert denied.status_code == 400
    assert "Некорректный запрос." in denied.get_data(as_text=True)


def test_token_errors_and_redirect_uri_mismatch(client, db_path):
    register_profile(db_path)
    login_as(client)

    missing = client.post("/api/discord/token", json={})
    assert missing.status_code == 400
    assert missing.get_json()["code"] == "CODE_REQUIRED"

    unknown = client.post(
        "/api/discord/token",
        json={"code": "unknown-code", "redirect_uri": REDIRECT_URI},
    )
    assert unknown.status_code == 404
    assert unknown.get_json()["code"] == "CODE_NOT_FOUND"

    resp = approve(client)
    code = redirect_params(resp)[1]["code"][0]

    mismatch = client.post(
        "/api/discord/token",
        json={"code": code, "redirect_uri": "https://bot.example/other"},
    )
    assert mismatch.status_code == 400
    assert mismatch.get_json()["code"] == "REDIRECT_URI_MISMATCH"

    ok = client.post(
        "/api/discord/token",
        json={"code": code, "redirect_uri": REDIRECT_URI},
    )
    assert ok.status_code == 200


def test_expired_code_is_rejected(client, db_path):
    register_profile(db_path)
    login_as(client)

    resp = approve(client)
    code = redirect_params(resp)[1]["code"][0]
    with db.session(db_path) as conn:
        conn.execute(
            "UPDATE discord_auth_codes SET expires_at = '2000-01-01T00:00:00Z' "
            "WHERE code = ?",
            (code,),
        )

    expired = client.post(
        "/api/discord/token",
        json={"code": code, "redirect_uri": REDIRECT_URI},
    )
    assert expired.status_code == 410
    assert expired.get_json()["code"] == "CODE_EXPIRED"


def test_login_then_returns_to_discord_consent(db_path):
    steam = AutoPasteSteamClient(db_path)
    steam.add_profile(STEAM_ID, nickname="Miracle-", rank_tier=53)
    app = create_app(db_path=db_path, steam_client=steam)
    app.config["TESTING"] = True
    client = app.test_client()

    start = client.get("/discord/authorize", query_string=authorize_url())
    assert start.status_code == 302
    login_page = client.get(start.headers["Location"])
    login_html = login_page.get_data(as_text=True)
    csrf = csrf_from(login_html)
    match = re.search(r'name="next" value="([^"]*)"', login_html)
    next_url = html.unescape(match.group(1))

    started = client.post(
        "/login",
        data={
            "link": f"https://steamcommunity.com/profiles/{STEAM_ID}",
            "next": next_url,
            "_csrf": csrf,
        },
    )
    assert started.status_code == 200
    confirm_html = started.get_data(as_text=True)
    code = re.search(r'name="code" value="([^"]+)"', confirm_html).group(1)
    confirmed = client.post(
        "/login/confirm",
        data={"code": code, "next": next_url, "_csrf": csrf_from(confirm_html)},
    )
    assert confirmed.status_code == 302
    assert confirmed.headers["Location"].startswith("/discord/authorize?")

    consent = client.get(confirmed.headers["Location"])
    assert consent.status_code == 200
    consent_html = consent.get_data(as_text=True)
    assert "Подтверждение для Discord-бота" in consent_html
    assert "Miracle-" in consent_html
    assert REDIRECT_URI in consent_html
