from urllib.parse import urlencode

import pytest
import requests

from backend.steam import (
    SteamClient,
    SteamError,
    SteamLinkError,
    SteamNotFoundError,
    parse_profile_link,
    parse_user_search_html,
)
from tests.fakes import FakeResponse, FakeSession

STEAM_ID = "76561198012345678"
PROFILE_URL = f"https://steamcommunity.com/profiles/{STEAM_ID}/?xml=1"
VANITY_URL = "https://steamcommunity.com/id/notorious/?xml=1"
OPENDOTA_URL = "https://api.opendota.com/api/players/1"

PROFILE_XML = f"""<?xml version="1.0" encoding="UTF-8"?>
<profile>
  <steamID64>{STEAM_ID}</steamID64>
  <steamID><![CDATA[Miracle-]]></steamID>
  <privacyState>public</privacyState>
  <avatarFull><![CDATA[https://avatars.example/miracle_full.jpg]]></avatarFull>
  <summary><![CDATA[Hello, DOTA2-ABC123 is my code]]></summary>
</profile>""".encode("utf-8")

PRIVATE_PROFILE_XML = f"""<?xml version="1.0" encoding="UTF-8"?>
<profile>
  <steamID64>{STEAM_ID}</steamID64>
  <steamID><![CDATA[Miracle-]]></steamID>
  <privacyState>private</privacyState>
  <visibilityState>1</visibilityState>
  <avatarFull><![CDATA[https://avatars.example/miracle_full.jpg]]></avatarFull>
</profile>""".encode("utf-8")

PROFILE_XML_NO_SUMMARY = f"""<?xml version="1.0" encoding="UTF-8"?>
<profile>
  <steamID64>{STEAM_ID}</steamID64>
  <steamID><![CDATA[Rabscuttle]]></steamID>
  <avatarFull><![CDATA[https://avatars.example/rab_full.jpg]]></avatarFull>
</profile>""".encode("utf-8")

ERROR_XML = (
    b'<?xml version="1.0" encoding="UTF-8"?>'
    b"<response><error><![CDATA[The specified profile could not be found.]]></error></response>"
)

SEARCH_PAGE_URL = "https://steamcommunity.com/search/users/?q=Flusk&l=english"
SEARCH_AJAX_URL = (
    "https://steamcommunity.com/search/SearchCommunityAjax?"
    + urlencode(
        {
            "text": "Flusk",
            "filter": "users",
            "sessionid": "abc123",
            "steamid_user": "false",
            "page": 1,
        }
    )
)
SEARCH_PAGE_HTML = (
    '<html><script>g_sessionID = "abc123";</script></html>'
).encode("utf-8")
SEARCH_RESULTS_HTML = """
<div class="search_row" role="button">
  <div class="mediumHolder_default" data-miniprofile="1061867570">
    <div class="avatarMedium"><a href="https://steamcommunity.com/id/VallfiK">
      <img src="https://avatars.example/flusk.jpg"></a></div>
  </div>
  <div class="searchPersonaInfo">
    <a class="searchPersonaName" href="https://steamcommunity.com/id/VallfiK">Flusk</a>
  </div>
  <div class="search_match_info">
    <div>Custom URL: steamcommunity.com/id/<span style="color: whitesmoke">VallfiK</span></div>
  </div>
</div>
<div class="search_row" role="button">
  <div class="mediumHolder_default" data-miniprofile="1693656496">
    <div class="avatarMedium"><a href="https://steamcommunity.com/profiles/76561199653922224">
      <img src="https://avatars.example/flusk2.jpg"></a></div>
  </div>
  <div class="searchPersonaInfo">
    <a class="searchPersonaName" href="https://steamcommunity.com/profiles/76561199653922224">flusk</a>
  </div>
</div>
"""


class TestSteamUserSearch:
    def test_parse_user_search_html(self):
        results = parse_user_search_html(SEARCH_RESULTS_HTML)
        assert len(results) == 2
        first = results[0]
        assert first["name"] == "Flusk"
        assert first["custom_url"] == "VallfiK"
        assert first["steam_id"] is None
        assert first["profile_url"] == "https://steamcommunity.com/id/VallfiK"
        assert first["avatar_url"] == "https://avatars.example/flusk.jpg"
        second = results[1]
        assert second["name"] == "flusk"
        assert second["steam_id"] == "76561199653922224"

    def test_search_users_by_nickname(self):
        session = FakeSession(
            {
                SEARCH_PAGE_URL: FakeResponse(content=SEARCH_PAGE_HTML),
                SEARCH_AJAX_URL: FakeResponse(
                    payload={"success": 1, "html": SEARCH_RESULTS_HTML}
                ),
            }
        )
        client = SteamClient(session=session)
        results = client.search_users("Flusk")
        assert [r["name"] for r in results] == ["Flusk", "flusk"]
        assert len(session.requested) == 2

    def test_search_users_reuses_search_session(self):
        session = FakeSession(
            {
                SEARCH_PAGE_URL: FakeResponse(content=SEARCH_PAGE_HTML),
                SEARCH_AJAX_URL: FakeResponse(
                    payload={"success": 1, "html": SEARCH_RESULTS_HTML}
                ),
            }
        )
        client = SteamClient(session=session)
        client.search_users("Flusk")
        client.search_users("Flusk")
        page_requests = [u for u in session.requested if "/search/users/" in u]
        assert len(page_requests) == 1

    def test_search_users_by_steam_id_fetches_profile(self):
        session = FakeSession({PROFILE_URL: FakeResponse(content=PROFILE_XML)})
        client = SteamClient(session=session)
        results = client.search_users(STEAM_ID)
        assert len(results) == 1
        assert results[0]["steam_id"] == STEAM_ID
        assert results[0]["name"] == "Miracle-"
        assert results[0]["profile_url"] == f"https://steamcommunity.com/profiles/{STEAM_ID}"

    def test_search_users_by_profile_link(self):
        session = FakeSession({PROFILE_URL: FakeResponse(content=PROFILE_XML)})
        client = SteamClient(session=session)
        results = client.search_users(f"https://steamcommunity.com/profiles/{STEAM_ID}/")
        assert len(results) == 1
        assert results[0]["steam_id"] == STEAM_ID

    def test_search_users_by_vanity_link(self):
        session = FakeSession(
            {
                VANITY_URL: FakeResponse(content=PROFILE_XML),
                PROFILE_URL: FakeResponse(content=PROFILE_XML),
            }
        )
        client = SteamClient(session=session)
        results = client.search_users("https://steamcommunity.com/id/notorious/")
        assert len(results) == 1
        assert results[0]["steam_id"] == STEAM_ID

    def test_search_users_unknown_steam_id_returns_empty(self):
        session = FakeSession({PROFILE_URL: FakeResponse(content=ERROR_XML)})
        client = SteamClient(session=session)
        assert client.search_users(STEAM_ID) == []

    def test_search_users_steam_outage_raises(self):
        session = FakeSession({SEARCH_PAGE_URL: FakeResponse(status_code=503)})
        client = SteamClient(session=session)
        with pytest.raises(SteamError):
            client.search_users("Flusk")


class TestParseProfileLink:
    @pytest.mark.parametrize(
        "link, expected",
        [
            (f"https://steamcommunity.com/profiles/{STEAM_ID}", ("profiles", STEAM_ID)),
            (f"https://steamcommunity.com/profiles/{STEAM_ID}/", ("profiles", STEAM_ID)),
            (f"https://steamcommunity.com/profiles/{STEAM_ID}/stats/570", ("profiles", STEAM_ID)),
            (f"https://steamcommunity.com/profiles/{STEAM_ID}?l=english", ("profiles", STEAM_ID)),
            (f"steamcommunity.com/profiles/{STEAM_ID}", ("profiles", STEAM_ID)),
            (f"  https://www.steamcommunity.com/profiles/{STEAM_ID}/  ", ("profiles", STEAM_ID)),
            (f"HTTP://STEAMCOMMUNITY.COM/profiles/{STEAM_ID}", ("profiles", STEAM_ID)),
            ("https://steamcommunity.com/id/notorious/", ("id", "notorious")),
            ("https://steamcommunity.com/id/My_Name-01", ("id", "My_Name-01")),
        ],
    )
    def test_valid_links(self, link, expected):
        assert parse_profile_link(link) == expected

    @pytest.mark.parametrize(
        "link",
        [
            "",
            "   ",
            None,
            42,
            "https://example.com/profiles/76561198012345678",
            "https://steamcommunity.com.evil.example/profiles/76561198012345678",
            "https://steamcommunity.com/gid/103582791429521412",
            "https://steamcommunity.com/profiles/12345",
            "https://steamcommunity.com/profiles/7656119801234567",
            "https://steamcommunity.com/profiles/86561198012345678",
            "https://steamcommunity.com/id/",
            "https://steamcommunity.com/id/bad name!",
            "ftp://steamcommunity.com/profiles/76561198012345678",
        ],
    )
    def test_invalid_links(self, link):
        with pytest.raises(SteamLinkError):
            parse_profile_link(link)


class TestSteamClient:
    def test_resolve_profile_link_returns_steam_id(self):
        session = FakeSession({})
        client = SteamClient(session=session)
        assert client.resolve_steam_id(f"https://steamcommunity.com/profiles/{STEAM_ID}/") == STEAM_ID
        assert session.requested == []

    def test_resolve_vanity_link(self):
        session = FakeSession({VANITY_URL: FakeResponse(content=PROFILE_XML)})
        client = SteamClient(session=session)
        assert client.resolve_steam_id("https://steamcommunity.com/id/notorious/") == STEAM_ID
        assert len(session.requested) == 1
        assert session.requested[0].startswith(VANITY_URL + "&cb=")

    def test_profile_requests_bypass_steam_cache(self):
        session = FakeSession({PROFILE_URL: FakeResponse(content=PROFILE_XML)})
        client = SteamClient(session=session)
        client.fetch_profile(STEAM_ID)
        first = session.requested[0]
        client.fetch_profile(STEAM_ID)
        second = session.requested[1]
        assert "&cb=" in first
        assert first != second

    def test_resolve_vanity_not_found(self):
        session = FakeSession({VANITY_URL: FakeResponse(content=ERROR_XML)})
        client = SteamClient(session=session)
        with pytest.raises(SteamNotFoundError):
            client.resolve_steam_id("https://steamcommunity.com/id/notorious/")

    def test_fetch_profile_parses_xml(self):
        session = FakeSession({PROFILE_URL: FakeResponse(content=PROFILE_XML)})
        client = SteamClient(session=session)
        profile = client.fetch_profile(STEAM_ID)
        assert profile.steam_id == STEAM_ID
        assert profile.nickname == "Miracle-"
        assert profile.avatar_url == "https://avatars.example/miracle_full.jpg"
        assert "DOTA2-ABC123" in profile.summary
        assert profile.is_private is False

    def test_fetch_profile_without_summary(self):
        session = FakeSession({PROFILE_URL: FakeResponse(content=PROFILE_XML_NO_SUMMARY)})
        client = SteamClient(session=session)
        profile = client.fetch_profile(STEAM_ID)
        assert profile.nickname == "Rabscuttle"
        assert profile.summary == ""

    def test_fetch_profile_private_has_no_summary(self):
        session = FakeSession({PROFILE_URL: FakeResponse(content=PRIVATE_PROFILE_XML)})
        client = SteamClient(session=session)
        profile = client.fetch_profile(STEAM_ID)
        assert profile.is_private is True
        assert profile.summary == ""

    def test_fetch_profile_error_xml(self):
        session = FakeSession({PROFILE_URL: FakeResponse(content=ERROR_XML)})
        client = SteamClient(session=session)
        with pytest.raises(SteamNotFoundError):
            client.fetch_profile(STEAM_ID)

    def test_fetch_profile_http_404(self):
        session = FakeSession({PROFILE_URL: FakeResponse(status_code=404)})
        client = SteamClient(session=session)
        with pytest.raises(SteamNotFoundError):
            client.fetch_profile(STEAM_ID)

    def test_fetch_profile_http_error(self):
        session = FakeSession({PROFILE_URL: FakeResponse(status_code=500)})
        client = SteamClient(session=session)
        with pytest.raises(SteamError):
            client.fetch_profile(STEAM_ID)

    def test_fetch_profile_network_error(self):
        session = FakeSession({PROFILE_URL: requests.Timeout("timed out")})
        client = SteamClient(session=session)
        with pytest.raises(SteamError):
            client.fetch_profile(STEAM_ID)

    def test_fetch_profile_invalid_xml(self):
        session = FakeSession({PROFILE_URL: FakeResponse(content=b"<html>oops")})
        client = SteamClient(session=session)
        with pytest.raises(SteamError):
            client.fetch_profile(STEAM_ID)

    def test_fetch_profile_invalid_steam_id(self):
        client = SteamClient(session=FakeSession({}))
        with pytest.raises(SteamLinkError):
            client.fetch_profile("12345")

    def test_dota_rank_returns_medal_and_leaderboard_rank(self):
        session = FakeSession(
            {
                OPENDOTA_URL: FakeResponse(
                    payload={
                        "computed_mmr": 4403.1,
                        "mmr_estimate": {"estimate": 3210},
                        "rank_tier": 80,
                        "leaderboard_rank": 500,
                    }
                )
            }
        )
        client = SteamClient(session=session)
        assert client.fetch_dota_rank("76561197960265729") == (80, 500)
        assert session.requested == [OPENDOTA_URL]

    def test_dota_rank_returns_legend_without_leaderboard_rank(self):
        session = FakeSession(
            {OPENDOTA_URL: FakeResponse(payload={"rank_tier": 53, "computed_mmr": 4403.1})}
        )
        client = SteamClient(session=session)
        assert client.fetch_dota_rank("76561197960265729") == (53, None)

    @pytest.mark.parametrize(
        "payload",
        [
            {},
            {"computed_mmr": 4403.1},
            {"rank_tier": None},
            {"rank_tier": 0},
            {"rank_tier": 10},
            {"rank_tier": "53"},
            {"rank_tier": True},
            {"rank_tier": -1},
        ],
    )
    def test_dota_rank_missing_or_invalid_returns_none(self, payload):
        session = FakeSession({OPENDOTA_URL: FakeResponse(payload=payload)})
        client = SteamClient(session=session)
        assert client.fetch_dota_rank("76561197960265729") == (None, None)

    @pytest.mark.parametrize("leaderboard_rank", [0, -5, "500", True, None])
    def test_dota_rank_invalid_leaderboard_rank_is_none(self, leaderboard_rank):
        session = FakeSession(
            {
                OPENDOTA_URL: FakeResponse(
                    payload={"rank_tier": 80, "leaderboard_rank": leaderboard_rank}
                )
            }
        )
        client = SteamClient(session=session)
        assert client.fetch_dota_rank("76561197960265729") == (80, None)

    def test_dota_rank_http_error_returns_none(self):
        session = FakeSession({OPENDOTA_URL: FakeResponse(status_code=429)})
        client = SteamClient(session=session)
        assert client.fetch_dota_rank("76561197960265729") == (None, None)

    def test_dota_rank_network_error_returns_none(self):
        session = FakeSession({OPENDOTA_URL: requests.ConnectionError("down")})
        client = SteamClient(session=session)
        assert client.fetch_dota_rank("76561197960265729") == (None, None)


class TestFetchTopHeroes:
    HEROES_URL = "https://api.opendota.com/api/players/52079950/heroes"
    CONSTANTS_URL = "https://api.opendota.com/api/constants/heroes"

    def _session(self, rows=None, constants=None):
        return FakeSession(
            {
                self.HEROES_URL: FakeResponse(
                    payload=rows
                    if rows is not None
                    else [
                        {"hero_id": 2, "games": 10, "win": 7},
                        {"hero_id": 1, "games": 20, "win": 5},
                        {"hero_id": 3, "games": 5, "win": 0},
                        {"hero_id": 4, "games": 0, "win": 0},
                    ]
                ),
                self.CONSTANTS_URL: FakeResponse(
                    payload=constants
                    if constants is not None
                    else {
                        "1": {
                            "name": "npc_dota_hero_antimage",
                            "localized_name": "Anti-Mage",
                        },
                        "2": {"name": "npc_dota_hero_axe", "localized_name": "Axe"},
                        "3": {"name": "npc_dota_hero_bane", "localized_name": "Bane"},
                    }
                ),
            }
        )

    def test_returns_most_played_heroes_with_winrate(self):
        session = self._session()
        client = SteamClient(session=session)
        heroes = client.fetch_top_heroes(STEAM_ID)
        assert [hero["name"] for hero in heroes] == ["Anti-Mage", "Axe", "Bane"]
        assert heroes[0]["winrate"] == 25
        assert heroes[0]["games"] == 20
        assert heroes[0]["icon_url"] == (
            "https://cdn.cloudflare.steamstatic.com/apps/dota2/images/"
            "dota_react/heroes/antimage.png"
        )
        assert len(session.requested) == 2

    def test_caches_result_per_steam_id(self):
        session = self._session()
        client = SteamClient(session=session)
        first = client.fetch_top_heroes(STEAM_ID)
        second = client.fetch_top_heroes(STEAM_ID)
        assert second == first
        assert len(session.requested) == 2

    def test_heroes_http_error_returns_empty_list(self):
        session = FakeSession({self.HEROES_URL: FakeResponse(status_code=429)})
        client = SteamClient(session=session)
        assert client.fetch_top_heroes(STEAM_ID) == []

    def test_missing_constants_falls_back_to_hero_id(self):
        session = self._session(
            rows=[{"hero_id": 7, "games": 4, "win": 1}],
            constants={},
        )
        session.routes[self.CONSTANTS_URL] = FakeResponse(status_code=503)
        client = SteamClient(session=session)
        heroes = client.fetch_top_heroes(STEAM_ID)
        assert heroes == [
            {
                "hero_id": 7,
                "name": "Hero 7",
                "icon_url": None,
                "games": 4,
                "winrate": 25,
            }
        ]
