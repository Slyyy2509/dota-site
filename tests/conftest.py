import pytest

import backend.db as db
from backend.app import create_app
from tests.fakes import FakeSteamClient


@pytest.fixture(autouse=True)
def _test_environment(monkeypatch):
    # Tests talk to the app over plain HTTP and use a fixed Discord callback.
    monkeypatch.setenv("DOTA_COOKIE_SECURE", "0")
    monkeypatch.setenv(
        "DOTA_DISCORD_ALLOWED_REDIRECTS",
        "https://bot.example/callback,https://bot.example/callback?from=bot",
    )


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "test.db"
    db.init_db(path)
    return path


@pytest.fixture
def fake_steam():
    return FakeSteamClient()


@pytest.fixture
def app(db_path, fake_steam):
    application = create_app(db_path=db_path, steam_client=fake_steam)
    application.config["TESTING"] = True
    return application


@pytest.fixture
def client(app):
    return app.test_client()
