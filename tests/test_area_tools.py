"""The tools that count or rank traffic. They see one circle, never the world, and the
answer has to say so: a regional number presented as a global one is simply wrong."""

import httpx
import pytest

from skyglance import server
from skyglance.feeds import FeedClient

NEW_YORK = {"lat": 40.7, "lon": -74.0}


@pytest.fixture
def feed(monkeypatch):
    """Serve `aircraft` from every endpoint; returns the list of requested paths."""
    def install(aircraft, status=200):
        paths: list[str] = []

        def handler(request):
            paths.append(request.url.path)
            return httpx.Response(status, json={"ac": aircraft})

        monkeypatch.setattr(server, "_feeds", FeedClient(
            httpx.AsyncClient(transport=httpx.MockTransport(handler))))
        return paths

    async def no_airline(code):
        return None

    monkeypatch.setattr(server.airports, "airline", no_airline)
    return install


def plane(hex_id, **kw):
    return {"hex": hex_id, "lat": 40.7, "lon": -74.0, "alt_baro": 30000, **kw}


AREA_TOOLS = [
    lambda: server.fleet_view("BAW", **NEW_YORK),
    lambda: server.area_stats(**NEW_YORK),
    lambda: server.busiest_airports(**NEW_YORK),
    lambda: server.search_aircraft(airline="BAW", **NEW_YORK),
]


class TestArea:
    @pytest.mark.parametrize("tool", AREA_TOOLS)
    async def test_never_asks_for_more_than_the_feeds_allow(self, feed, tool):
        """Regression: a 12,000 nm request gets a 403, which broke all four tools."""
        paths = feed([])
        await tool()
        assert paths
        for path in paths:
            assert path.endswith("/250"), path

    @pytest.mark.parametrize("tool", AREA_TOOLS)
    async def test_outage_is_not_a_count_of_zero(self, feed, tool):
        feed([], status=503)
        result = await tool()
        assert result["available"] is False

    @pytest.mark.parametrize("tool", AREA_TOOLS[:3])
    async def test_result_names_its_area(self, feed, tool):
        feed([])
        assert (await tool())["area"] == {**NEW_YORK, "radius_nm": 250}

    async def test_fleet_view_counts_only_that_airline(self, feed):
        feed([plane("a1", flight="BAW117"), plane("a2", flight="UAL1")])
        assert (await server.fleet_view("baw", **NEW_YORK))["total_seen"] == 1

    async def test_unknown_altitude_is_not_counted_as_low(self, feed):
        feed([{"hex": "a1", "lat": 40.7, "lon": -74.0}])
        bands = (await server.area_stats(**NEW_YORK))["altitude_bands"]
        assert bands["unknown"] == 1 and bands["below_10k"] == 0


class TestSearchScope:
    async def test_a_type_is_searched_worldwide(self, feed):
        paths = feed([plane("a1", t="A388")])
        result = await server.search_aircraft(type_code="a388")
        assert paths == ["/v2/type/A388"]
        assert result["scope"] == "worldwide" and result["matched"] == 1

    async def test_a_type_nearby_uses_the_area(self, feed):
        paths = feed([plane("a1", t="A388")])
        await server.search_aircraft(type_code="A388", near_me=True, within_km=100, **NEW_YORK)
        assert all(p.endswith("/54") for p in paths)

    async def test_without_a_type_the_scope_is_disclosed(self, feed):
        feed([plane("a1")])
        assert "not worldwide" in (await server.search_aircraft(**NEW_YORK))["scope"]

    async def test_malformed_type_never_reaches_the_network(self, feed):
        paths = feed([])
        assert "error" in await server.search_aircraft(type_code="../../v0/me")
        assert paths == []


class TestBusiestAirports:
    async def test_neighbouring_airports_do_not_share_aircraft(self, feed):
        """Regression: counting an aircraft for every airport within range gave San
        Francisco and Oakland identical totals, because they are ~20 km apart. Each
        aircraft must count once."""
        feed([
            {"hex": "a1", "lat": 37.6190, "lon": -122.3752, "alt_baro": "ground"},
            {"hex": "a2", "lat": 37.6185, "lon": -122.3748, "alt_baro": "ground"},
            {"hex": "a3", "lat": 37.6192, "lon": -122.3755, "alt_baro": "ground"},
            {"hex": "a4", "lat": 37.7215, "lon": -122.2210, "alt_baro": "ground"},
        ])
        result = await server.busiest_airports(37.7, -122.3)
        assert {a["icao"]: a["total"] for a in result["airports"]} == {"KSFO": 3, "KOAK": 1}

    async def test_method_note_discloses_the_coverage_bias(self, feed):
        feed([])
        method = (await server.busiest_airports(**NEW_YORK))["method"]
        assert "counted once" in method and "receiver coverage" in method


class TestComingOverhead:
    async def test_pass_direction_is_where_it_will_be(self, feed):
        """Regression: it gave the direction to look now, not at the pass."""
        # West of the observer and a little north, flying due east: it passes north.
        feed([plane("a1", lat=40.72, lon=-74.12, gs=450, track=90)])
        entry = (await server.coming_overhead(**NEW_YORK))["overhead_within_90s"][0]
        assert entry["look_direction"] == "WNW"
        assert entry["pass_direction"] == "N"


class TestAirportActivity:
    async def test_outage_is_not_remembered_as_an_unknown_airport(self, monkeypatch, tmp_path):
        """Regression: one 503 made an airport "unknown" for good."""
        async def down(code):
            raise server.Unavailable("HTTP 503")
        monkeypatch.setattr(server, "_store", server.Store(tmp_path / "s.db"))
        monkeypatch.setattr(server.airports, "lookup", down)
        assert (await server.airport_activity("KTEB"))["available"] is False
        assert server.store().get_enrichment("airport", "KTEB") is None
