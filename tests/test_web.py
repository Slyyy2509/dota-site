import re

import pytest

import backend.db as db
from backend.app import create_app
from tests.fakes import AutoPasteSteamClient

STEAM_ID = "76561198012345678"
AUTHOR_ID = "76561198087654321"
PROFILE_LINK = f"https://steamcommunity.com/profiles/{STEAM_ID}"


@pytest.fixture
def steam(db_path):
    client = AutoPasteSteamClient(db_path)
    client.add_profile(
        STEAM_ID,
        nickname="Miracle-",
        avatar_url="https://avatars.example/miracle.jpg",
        rank_tier=53,
    )
    client.add_profile(AUTHOR_ID, nickname="Author", rank_tier=22)
    return client


@pytest.fixture
def web_app(db_path, steam):
    app = create_app(db_path=db_path, steam_client=steam)
    app.config["TESTING"] = True
    return app


@pytest.fixture
def web_client(web_app):
    return web_app.test_client()


def csrf_from(html):
    match = re.search(r'name="_csrf" value="([^"]+)"', html)
    assert match, "CSRF token not found in page"
    return match.group(1)


def login_as(web_client, steam_id):
    with web_client.session_transaction() as sess:
        sess["steam_id"] = steam_id


def register_profile(db_path, steam_id, name):
    with db.session(db_path) as conn:
        db.upsert_profile(conn, steam_id, name, 53, None)


def complete_login(web_client, next_url=""):
    page = web_client.get("/login")
    csrf = csrf_from(page.get_data(as_text=True))
    started = web_client.post(
        "/login",
        data={"link": PROFILE_LINK, "next": next_url, "_csrf": csrf},
    )
    assert started.status_code == 200
    html = started.get_data(as_text=True)
    code = re.search(r'name="code" value="([^"]+)"', html).group(1)
    return web_client.post(
        "/login/confirm",
        data={"code": code, "next": next_url, "_csrf": csrf_from(html)},
    )


def test_index_and_public_profile_viewable_without_login(web_client, db_path):
    register_profile(db_path, STEAM_ID, "Miracle-")

    home = web_client.get("/")
    assert home.status_code == 200
    home_html = home.get_data(as_text=True)
    assert "Miracle-" in home_html
    assert "Legend 3" in home_html

    profile = web_client.get(f"/profiles/{STEAM_ID}")
    assert profile.status_code == 200
    html = profile.get_data(as_text=True)
    assert "Miracle-" in html
    assert "Legend 3" in html
    assert "rank_icon_5.png" in html
    assert "Войдите" in html
    assert 'action="/profiles/' not in html


def test_profile_shows_immortal_leaderboard_rank(web_client, db_path):
    with db.session(db_path) as conn:
        db.upsert_profile(conn, STEAM_ID, "Miracle-", 80, None, 321)

    html = web_client.get(f"/profiles/{STEAM_ID}").get_data(as_text=True)
    assert "Immortal #321" in html
    assert "rank_icon_8.png" in html


def test_profile_shows_uncalibrated_without_icon(web_client, db_path):
    register_profile(db_path, STEAM_ID, "Miracle-")
    with db.session(db_path) as conn:
        conn.execute(
            "UPDATE profiles SET rank_tier = NULL, leaderboard_rank = NULL WHERE steam_id = ?",
            (STEAM_ID,),
        )

    html = web_client.get(f"/profiles/{STEAM_ID}").get_data(as_text=True)
    assert "Не откалиброван" in html
    assert "rank_icon_" not in html


def test_search_players_without_login(web_client, db_path):
    register_profile(db_path, STEAM_ID, "Miracle-")
    register_profile(db_path, AUTHOR_ID, "Дружелюбный игрок")

    page = web_client.get("/")
    html = page.get_data(as_text=True)
    assert 'name="q"' in html

    by_nick = web_client.get("/?q=дружелюбный").get_data(as_text=True)
    assert "Дружелюбный игрок" in by_nick
    assert "Miracle-" not in by_nick

    by_id = web_client.get(f"/?q={STEAM_ID}").get_data(as_text=True)
    assert "Miracle-" in by_id
    assert "Дружелюбный игрок" not in by_id

    missing = web_client.get("/?q=nobody").get_data(as_text=True)
    assert "ничего не найдено" in missing


def test_search_shows_steam_results(web_client, steam):
    steam.user_search["flusk"] = [
        {
            "name": "Flusk",
            "steam_id": None,
            "custom_url": "VallfiK",
            "avatar_url": "https://avatars.example/flusk.jpg",
            "profile_url": "https://steamcommunity.com/id/VallfiK",
        }
    ]

    html = web_client.get("/?q=Flusk").get_data(as_text=True)
    assert "Найдено в Steam" in html
    assert "Flusk" in html
    assert 'href="/steam/VallfiK"' in html
    assert "https://steamcommunity.com/id/VallfiK" not in html


def test_search_promotes_verified_steam_result(web_client, db_path, steam):
    register_profile(db_path, STEAM_ID, "Miracle-")
    steam.user_search["flusk"] = [
        {
            "name": "Flusk",
            "steam_id": STEAM_ID,
            "custom_url": None,
            "avatar_url": None,
            "profile_url": f"https://steamcommunity.com/profiles/{STEAM_ID}",
        }
    ]

    html = web_client.get("/?q=Flusk").get_data(as_text=True)
    assert "Профили на сайте" in html
    assert f"/profiles/{STEAM_ID}" in html
    assert "Найдено в Steam" not in html


def test_search_steam_result_links_to_local_profile(web_client, steam):
    steam.user_search["flusk"] = [
        {
            "name": "Flusk",
            "steam_id": STEAM_ID,
            "custom_url": None,
            "avatar_url": None,
            "profile_url": f"https://steamcommunity.com/profiles/{STEAM_ID}",
        },
        {
            "name": "Vanity Player",
            "steam_id": None,
            "custom_url": "VallfiK",
            "avatar_url": None,
            "profile_url": "https://steamcommunity.com/id/VallfiK",
        },
    ]

    html = web_client.get("/?q=Flusk").get_data(as_text=True)
    assert f'href="/profiles/{STEAM_ID}"' in html
    assert 'href="/steam/VallfiK"' in html

    opened = web_client.get(f"/profiles/{STEAM_ID}")
    assert opened.status_code == 200
    page = opened.get_data(as_text=True)
    assert "Miracle-" in page
    assert "войдите через Steam" in page
    profile = web_client.get(f"/api/profiles/{STEAM_ID}").get_json()
    assert profile["verified"] is False


def test_unknown_profile_returns_html_404(web_client):
    resp = web_client.get("/profiles/76561198099999999")
    assert resp.status_code == 404
    assert "Страница не найдена" in resp.get_data(as_text=True)


def test_cabinet_requires_login(web_client, db_path):
    register_profile(db_path, STEAM_ID, "Miracle-")
    resp = web_client.get("/cabinet")
    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]
    assert "next=%2Fcabinet" in resp.headers["Location"] or "next=/cabinet" in resp.headers["Location"]

    login_as(web_client, STEAM_ID)
    cabinet = web_client.get("/cabinet")
    assert cabinet.status_code == 200
    assert "Личный кабинет" in cabinet.get_data(as_text=True)
    assert "Miracle-" in cabinet.get_data(as_text=True)


def test_login_flow_opens_cabinet(web_client, db_path):
    resp = complete_login(web_client)
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/cabinet")

    with web_client.session_transaction() as sess:
        assert sess["steam_id"] == STEAM_ID

    cabinet = web_client.get("/cabinet")
    assert cabinet.status_code == 200
    assert "Miracle-" in cabinet.get_data(as_text=True)


def test_login_flow_ignores_external_next(web_client):
    resp = complete_login(web_client, next_url="//evil.example/phish")
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/cabinet")


def test_login_confirm_rejects_code_started_in_another_session(web_app):
    owner = web_app.test_client()
    attacker = web_app.test_client()

    owner_login = owner.get("/login")
    started = owner.post(
        "/login",
        data={"link": PROFILE_LINK, "_csrf": csrf_from(owner_login.get_data(as_text=True))},
    )
    started_html = started.get_data(as_text=True)
    code = re.search(r'name="code" value="([^"]+)"', started_html).group(1)

    attacker_login = attacker.get("/login")
    hijack = attacker.post(
        "/login/confirm",
        data={
            "code": code,
            "_csrf": csrf_from(attacker_login.get_data(as_text=True)),
        },
    )
    assert hijack.status_code == 302
    with attacker.session_transaction() as sess:
        assert "steam_id" not in sess

    owner_confirm = owner.post(
        "/login/confirm",
        data={"code": code, "_csrf": csrf_from(started_html)},
    )
    assert owner_confirm.status_code == 302
    assert owner_confirm.headers["Location"].endswith("/cabinet")
    with owner.session_transaction() as sess:
        assert sess["steam_id"] == STEAM_ID


def test_login_from_profile_page_shows_code_without_link_form(web_client, db_path):
    register_profile(db_path, STEAM_ID, "Miracle-")
    page = web_client.get(f"/login?next=/profiles/{STEAM_ID}")
    html = page.get_data(as_text=True)

    assert page.status_code == 200
    assert "Подтверждение профиля" in html
    assert 'name="link"' not in html
    code = re.search(r'name="code" value="([^"]+)"', html).group(1)
    with web_client.session_transaction() as sess:
        assert sess["pending"]["steam_id"] == STEAM_ID
        assert sess["pending"]["code"] == code

    confirmed = web_client.post(
        "/login/confirm",
        data={"code": code, "next": f"/profiles/{STEAM_ID}", "_csrf": csrf_from(html)},
    )
    assert confirmed.status_code == 302
    assert confirmed.headers["Location"].endswith(f"/profiles/{STEAM_ID}")
    with web_client.session_transaction() as sess:
        assert sess["steam_id"] == STEAM_ID


def test_login_invalid_link_shows_error(web_client):
    page = web_client.get("/login")
    csrf = csrf_from(page.get_data(as_text=True))
    resp = web_client.post(
        "/login",
        data={"link": "https://example.com/nope", "_csrf": csrf},
    )
    assert resp.status_code == 400
    assert "Ссылка на профиль Steam некорректна" in resp.get_data(as_text=True)


def test_login_confirm_retries_after_code_not_in_profile(web_client, steam):
    steam.auto_paste = False
    page = web_client.get("/login")
    csrf = csrf_from(page.get_data(as_text=True))
    started = web_client.post(
        "/login", data={"link": PROFILE_LINK, "_csrf": csrf}
    )
    html = started.get_data(as_text=True)
    code = re.search(r'name="code" value="([^"]+)"', html).group(1)

    failed = web_client.post(
        "/login/confirm", data={"code": code, "_csrf": csrf_from(html)}
    )
    assert failed.status_code != 302
    assert "Код не найден в описании профиля Steam" in failed.get_data(as_text=True)

    steam.set_summary(STEAM_ID, code)
    retry_html = failed.get_data(as_text=True)
    success = web_client.post(
        "/login/confirm",
        data={"code": code, "_csrf": csrf_from(retry_html)},
    )
    assert success.status_code == 302
    assert success.headers["Location"].endswith("/cabinet")


def test_rating_form_requires_login(web_client, db_path):
    register_profile(db_path, STEAM_ID, "Miracle-")
    page = web_client.get("/login")
    csrf = csrf_from(page.get_data(as_text=True))

    resp = web_client.post(
        f"/profiles/{STEAM_ID}/rating",
        data={"action": "up", "_csrf": csrf},
    )
    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]
    profile = web_client.get(f"/api/profiles/{STEAM_ID}").get_json()
    assert profile["politeness_rating"] == 0


def test_comment_form_requires_login(web_client, db_path):
    register_profile(db_path, STEAM_ID, "Miracle-")
    page = web_client.get("/login")
    csrf = csrf_from(page.get_data(as_text=True))

    resp = web_client.post(
        f"/profiles/{STEAM_ID}/comments",
        data={"text": "hello", "_csrf": csrf},
    )
    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]
    comments = web_client.get(f"/api/profiles/{STEAM_ID}/comments").get_json()["comments"]
    assert comments == []


def test_csrf_token_is_required(web_client, db_path):
    register_profile(db_path, STEAM_ID, "Miracle-")
    login_as(web_client, AUTHOR_ID)
    resp = web_client.post(
        f"/profiles/{STEAM_ID}/rating",
        data={"action": "up"},
    )
    assert resp.status_code == 400


def test_own_profile_rating_form_is_hidden_and_blocked(web_client, db_path):
    register_profile(db_path, STEAM_ID, "Miracle-")
    login_as(web_client, STEAM_ID)
    page = web_client.get(f"/profiles/{STEAM_ID}")
    html = page.get_data(as_text=True)
    assert "Нельзя оценивать свой профиль" in html
    assert f'action="/profiles/{STEAM_ID}/rating"' not in html
    resp = web_client.post(
        f"/profiles/{STEAM_ID}/rating",
        data={"action": "up", "_csrf": csrf_from(html)},
        follow_redirects=True,
    )
    assert "Нельзя оценивать свой профиль" in resp.get_data(as_text=True)
    assert web_client.get(f"/api/profiles/{STEAM_ID}").get_json()["politeness_rating"] == 0


def test_logged_in_user_rates_comments_and_removes_rating(web_client, db_path):
    register_profile(db_path, STEAM_ID, "Miracle-")
    register_profile(db_path, AUTHOR_ID, "Author")
    login_as(web_client, AUTHOR_ID)

    page = web_client.get(f"/profiles/{STEAM_ID}")
    html = page.get_data(as_text=True)
    csrf = csrf_from(html)
    assert "Оценка профиля" in html
    assert "Комментарий" in html

    rated = web_client.post(
        f"/profiles/{STEAM_ID}/rating",
        data={"action": "up", "_csrf": csrf},
        follow_redirects=True,
    )
    assert rated.status_code == 200
    rated_html = rated.get_data(as_text=True)
    assert "Оценка обновлена" in rated_html
    assert "+1" in rated_html
    assert "Снять оценку" in rated_html
    profile = web_client.get(f"/api/profiles/{STEAM_ID}").get_json()
    assert profile["politeness_rating"] == 1

    duplicate = web_client.post(
        f"/profiles/{STEAM_ID}/rating",
        data={"action": "up", "_csrf": csrf_from(rated_html)},
        follow_redirects=True,
    )
    assert "Сначала снимите старую оценку" in duplicate.get_data(as_text=True)
    assert web_client.get(f"/api/profiles/{STEAM_ID}").get_json()["politeness_rating"] == 1

    removed = web_client.post(
        f"/profiles/{STEAM_ID}/rating",
        data={"action": "remove", "_csrf": csrf_from(duplicate.get_data(as_text=True))},
        follow_redirects=True,
    )
    removed_html = removed.get_data(as_text=True)
    assert "Оценка обновлена" in removed_html
    assert web_client.get(f"/api/profiles/{STEAM_ID}").get_json()["politeness_rating"] == 0

    down = web_client.post(
        f"/profiles/{STEAM_ID}/rating",
        data={"action": "down", "_csrf": csrf_from(removed_html)},
        follow_redirects=True,
    )
    assert web_client.get(f"/api/profiles/{STEAM_ID}").get_json()["politeness_rating"] == -1

    commented = web_client.post(
        f"/profiles/{STEAM_ID}/comments",
        data={"text": "Отличный тиммейт", "_csrf": csrf_from(down.get_data(as_text=True))},
        follow_redirects=True,
    )
    comment_html = commented.get_data(as_text=True)
    assert commented.status_code == 200
    assert "Комментарий добавлен" in comment_html
    assert "Отличный тиммейт" in comment_html
    assert "Author" in comment_html


def test_logout_clears_session(web_client, db_path):
    register_profile(db_path, STEAM_ID, "Miracle-")
    login_as(web_client, STEAM_ID)
    home = web_client.get("/")
    csrf = csrf_from(home.get_data(as_text=True))
    resp = web_client.post("/logout", data={"_csrf": csrf})
    assert resp.status_code == 302
    with web_client.session_transaction() as sess:
        assert "steam_id" not in sess
    assert web_client.get("/cabinet").status_code == 302


def test_login_sets_persistent_cookie(web_client):
    resp = complete_login(web_client)
    cookies = resp.headers.getlist("Set-Cookie")
    session_cookie = next(c for c in cookies if c.startswith("session="))
    assert "Expires=" in session_cookie or "Max-Age=" in session_cookie


def test_session_survives_app_restart(db_path, steam):
    first_app = create_app(db_path=db_path, steam_client=steam)
    first_app.config["TESTING"] = True
    first_client = first_app.test_client()
    complete_login(first_client)
    cookie = first_client.get_cookie("session")
    assert cookie is not None

    second_app = create_app(db_path=db_path, steam_client=steam)
    second_app.config["TESTING"] = True
    second_client = second_app.test_client()
    second_client.set_cookie("session", cookie.value)
    cabinet = second_client.get("/cabinet")
    assert cabinet.status_code == 200
    assert "Miracle-" in cabinet.get_data(as_text=True)


def test_secret_key_persists_and_env_overrides(db_path, steam, monkeypatch):
    monkeypatch.delenv("DOTA_SECRET_KEY", raising=False)
    first = create_app(db_path=db_path, steam_client=steam)
    second = create_app(db_path=db_path, steam_client=steam)
    assert first.config["SECRET_KEY"] == second.config["SECRET_KEY"]
    assert (db_path.parent / ".secret_key").exists()

    monkeypatch.setenv("DOTA_SECRET_KEY", "fixed-test-key")
    third = create_app(db_path=db_path, steam_client=steam)
    assert third.config["SECRET_KEY"] == "fixed-test-key"
