import sqlite3
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import requests

from backend.steam import (
    SteamLinkError,
    SteamNotFoundError,
    SteamProfile,
    parse_profile_link,
)


class FakeSteamClient:
    def __init__(self):
        self.profiles = {}
        self.ranks = {}
        self.vanities = {}
        self.errors = {}
        self.user_search = {}
        self.heroes = {}

    def add_profile(
        self,
        steam_id,
        nickname="Test Player",
        avatar_url="https://avatars.example/full.jpg",
        summary="",
        rank_tier=None,
        leaderboard_rank=None,
        is_private=False,
    ):
        self.profiles[steam_id] = SteamProfile(
            steam_id=steam_id,
            nickname=nickname,
            avatar_url=avatar_url,
            summary=summary,
            is_private=is_private,
        )
        self.ranks[steam_id] = (rank_tier, leaderboard_rank)

    def set_summary(self, steam_id, summary):
        profile = self.profiles[steam_id]
        self.profiles[steam_id] = SteamProfile(
            profile.steam_id, profile.nickname, profile.avatar_url, summary, profile.is_private
        )

    def set_private(self, steam_id, is_private):
        profile = self.profiles[steam_id]
        self.profiles[steam_id] = SteamProfile(
            profile.steam_id, profile.nickname, profile.avatar_url, profile.summary, is_private
        )

    def resolve_steam_id(self, link):
        kind, value = parse_profile_link(link)
        if kind == "profiles":
            if value not in self.profiles:
                raise SteamNotFoundError("The specified profile could not be found.")
            return value
        if value not in self.vanities:
            raise SteamNotFoundError("The specified profile could not be found.")
        return self.vanities[value]

    def fetch_profile(self, steam_id):
        if "fetch_profile" in self.errors:
            raise self.errors["fetch_profile"]
        if steam_id not in self.profiles:
            raise SteamNotFoundError("The specified profile could not be found.")
        return self.profiles[steam_id]

    def fetch_dota_rank(self, steam_id):
        return self.ranks.get(steam_id, (None, None))

    def set_heroes(self, steam_id, heroes):
        self.heroes[steam_id] = list(heroes)

    def fetch_top_heroes(self, steam_id, limit=3):
        return list(self.heroes.get(steam_id, []))[:limit]

    def search_users(self, query, limit=10):
        if "search_users" in self.errors:
            raise self.errors["search_users"]
        results = self.user_search.get(query.strip().casefold(), [])
        return list(results)[:limit]


class AutoPasteSteamClient(FakeSteamClient):
    """Simulates a user who pastes the pending code into the profile summary."""

    def __init__(self, db_path):
        super().__init__()
        self.db_path = db_path
        self.auto_paste = True

    def fetch_profile(self, steam_id):
        if not self.auto_paste:
            return super().fetch_profile(steam_id)
        with sqlite3.connect(self.db_path) as conn:
            row = conn.execute(
                "SELECT code FROM steam_verifications WHERE steam_id = ? AND status = 'pending'",
                (steam_id,),
            ).fetchone()
        if row is not None:
            existing = super().fetch_profile(steam_id).summary
            self.set_summary(steam_id, f"{existing} {row[0]}".strip())
        return super().fetch_profile(steam_id)


class FakeResponse:
    def __init__(self, status_code=200, content=b"", payload=None):
        self.status_code = status_code
        self.content = content
        self._payload = payload

    def json(self):
        if self._payload is None:
            raise ValueError("response has no json")
        return self._payload


def _strip_cache_buster(url):
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query) if k != "cb"]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


class FakeSession:
    def __init__(self, routes):
        self.routes = routes
        self.requested = []

    def get(self, url, timeout=None):
        self.requested.append(url)
        result = self.routes.get(url)
        if result is None:
            result = self.routes.get(_strip_cache_buster(url))
        if result is None:
            raise requests.ConnectionError(f"no route for {url}")
        if isinstance(result, Exception):
            raise result
        return result
