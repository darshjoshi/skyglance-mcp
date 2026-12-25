"""Airport classification. The risk is over-claiming: this observes movement, it does
not read a departure board, and the bucketing must not pretend otherwise."""

import httpx
import pytest

from skyglance import airports
from skyglance.airport_data import BY_ICAO
from skyglance.airports import (AirportRef, callsign_prefix, classify, describe_activity, home_field,
                                is_valid_icao)
from skyglance.enrich import Unavailable
from skyglance.feeds import Aircraft

EWR = AirportRef(icao="KEWR", iata="EWR", name="Newark Liberty International Airport",
                 location="Newark", country="US", lat=40.6925, lon=-74.1687,
                 elevation_ft=18.0)


def ac(hex_id="abc123", *, lat=40.6925, lon=-74.1687, alt=3000.0, rate=None,
       ground=False, **kw):
    return Aircraft(hex=hex_id, lat=lat, lon=lon, altitude_ft=alt, on_ground=ground,
                    vertical_rate_fpm=rate, **kw)


class TestIcaoValidation:
    @pytest.mark.parametrize("code", ["KEWR", "EGLL", "VABB", "RKSI"])
    def test_valid(self, code):
        assert is_valid_icao(code)

    @pytest.mark.parametrize("code", ["EWR", "TOOLONG", "", "KE-R", "../x", "KEW?"])
    def test_invalid(self, code):
        assert is_valid_icao(code) is False


class TestClassification:
    def test_on_ground(self):
        assert classify(ac(ground=True, alt=0), EWR)[0] == "on_ground"

    def test_climbing_near_field_is_departing(self):
        assert classify(ac(alt=2000, rate=1500), EWR)[0] == "departing"

    def test_descending_near_field_is_arriving(self):
        assert classify(ac(alt=2000, rate=-900), EWR)[0] == "arriving"

    def test_level_near_field_is_not_guessed(self):
        """Level flight near a field says nothing about intent, so don't invent it."""
        assert classify(ac(alt=2000, rate=50), EWR)[0] == "nearby_level"

    def test_missing_vertical_rate_is_not_guessed(self):
        assert classify(ac(alt=2000, rate=None), EWR)[0] == "nearby_level"

    def test_high_altitude_is_overflying_even_if_climbing(self):
        assert classify(ac(alt=33000, rate=1500), EWR)[0] == "overflying"

    def test_far_away_is_overflying_even_if_low(self):
        far = ac(lat=41.6, alt=2000, rate=1500)   # ~100 km north
        assert classify(far, EWR)[0] == "overflying"

    def test_positionless_aircraft_is_unknown(self):
        assert classify(ac(lat=None, lon=None), EWR)[0] == "unknown"

    def test_distance_is_reported(self):
        bucket, km = classify(ac(alt=2000, rate=-900), EWR)
        assert km < 1


class TestActivityReport:
    def test_buckets_and_counts(self):
        result = describe_activity([
            ac("a1", alt=1800, rate=2000),
            ac("a2", alt=2500, rate=-1200),
            ac("a3", ground=True, alt=0),
            ac("a4", alt=35000, rate=0),
        ], EWR)
        assert result["counts"]["departing"] == 1
        assert result["counts"]["arriving"] == 1
        assert result["counts"]["on_ground"] == 1
        assert result["counts"]["overflying"] == 1

    def test_sorted_by_distance(self):
        result = describe_activity([
            ac("far", lat=40.85, alt=2000, rate=1000),
            ac("near", lat=40.70, alt=2000, rate=1000),
        ], EWR)
        assert [r["hex"] for r in result["departing"]] == ["near", "far"]

    def test_airport_metadata_included(self):
        result = describe_activity([], EWR)
        assert result["airport"]["iata"] == "EWR"
        assert result["airport"]["name"].startswith("Newark")

    def test_disclaims_being_a_departure_board(self):
        """The single most important field: this is inference, not a schedule."""
        note = describe_activity([], EWR)["how_this_is_derived"]
        assert "NOT a departure board" in note
        assert "schedule" in note
        assert "misattributed" in note

    def test_attribution_present(self):
        assert any("ODbL" in a for a in describe_activity([], EWR)["attribution"])

    def test_limit_is_respected(self):
        many = [ac(f"a{i}", lat=40.70 + i * 0.001, alt=2000, rate=1000)
                for i in range(40)]
        assert len(describe_activity(many, EWR, limit=5)["departing"]) == 5


class TestLookups:
    async def test_major_airports_need_no_request(self):
        """adsb.lol's airport endpoint was down for a day; Newark hadn't gone anywhere."""
        def explode(request):
            raise AssertionError("embedded airports must not be requested")
        client = httpx.AsyncClient(transport=httpx.MockTransport(explode))
        field = await airports.lookup("kewr", client)
        assert field.iata == "EWR" and field.elevation_ft == 18
        await client.aclose()

    async def test_airport_lookup_parses_the_real_shape(self):
        payload = {"alt_feet": 9.0, "countryiso2": "US", "iata": "TEB", "icao": "KTEB",
                   "lat": 40.850101, "location": "Teterboro", "lon": -74.060799,
                   "name": "Teterboro Airport"}
        client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda r: httpx.Response(200, json=payload)))
        field = await airports.lookup("KTEB", client)
        assert field.iata == "TEB" and field.lat == pytest.approx(40.8501, abs=1e-3)
        await client.aclose()

    async def test_bad_icao_never_reaches_the_network(self):
        def explode(request):
            raise AssertionError("malformed code must not be requested")
        client = httpx.AsyncClient(transport=httpx.MockTransport(explode))
        assert await airports.lookup("../../etc", client) is None
        await client.aclose()

    async def test_airline_lookup_unwraps_the_list(self):
        payload = {"response": [{"name": "JetBlue Airways", "icao": "JBU",
                                 "iata": "B6", "callsign": "JETBLUE"}]}
        client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda r: httpx.Response(200, json=payload)))
        result = await airports.airline("JBU", client)
        assert result["name"] == "JetBlue Airways"
        assert result["callsign"] == "JETBLUE"
        await client.aclose()

    async def test_missing_airport_returns_none_not_an_exception(self):
        client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda r: httpx.Response(404)))
        assert await airports.lookup("KXXX", client) is None
        await client.aclose()

    @pytest.mark.parametrize("look_up", [
        lambda c: airports.lookup("KTEB", c), lambda c: airports.airline("JBU", c)])
    async def test_an_outage_is_not_an_unknown_code(self, look_up):
        client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda r: httpx.Response(503)))
        with pytest.raises(Unavailable):
            await look_up(client)
        await client.aclose()


class TestHeightIsAboveTheField:
    """Regression: "low" was measured from sea level, so high airports had no arrivals."""

    @pytest.mark.parametrize("icao,altitude", [("SLLP", 14500), ("KDEN", 10400)])
    def test_approach_to_a_high_airport_is_arriving(self, icao, altitude):
        field = BY_ICAO[icao]
        a = ac(lat=field.lat + 0.1, lon=field.lon, alt=altitude, rate=-800)
        assert classify(a, field)[0] == "arriving"

    def test_unknown_altitude_is_not_guessed(self):
        assert classify(ac(alt=None, rate=-900), EWR)[0] == "nearby_level"


class TestNeighbouringAirports:
    LGA = BY_ICAO["KLGA"]

    def test_neighbours_traffic_is_not_claimed(self):
        """Regression: LaGuardia's arrivals and parked aircraft were counted as Newark's."""
        result = describe_activity([
            ac("mine", lat=40.70, alt=1500, rate=-800),
            ac("theirs", lat=self.LGA.lat + 0.02, lon=self.LGA.lon, alt=900, rate=-800),
            ac("parked", lat=self.LGA.lat, lon=self.LGA.lon, ground=True, alt=0),
        ], EWR)
        assert [r["hex"] for r in result["arriving"]] == ["mine"]
        assert result["counts"]["on_ground"] == 0
        assert result["using_neighbouring_airports"] == {"KLGA": 2}

    def test_lined_up_beats_nearer(self):
        """On final to Newark from the north-east, passing closer to LaGuardia."""
        a = ac(lat=40.80, lon=-74.02, alt=2500, rate=-700, track_deg=226)
        assert home_field(a).icao == "KEWR"
        assert home_field(ac(lat=40.80, lon=-73.98, alt=2500, rate=-700)).icao == "KLGA"

    def test_ground_traffic_far_from_any_field_belongs_to_none(self):
        assert home_field(ac(lat=40.85, lon=-74.06, ground=True, alt=0)) is None

    def test_small_airport_competes_when_it_is_the_one_asked_about(self):
        teb = AirportRef("KTEB", "TEB", "Teterboro", None, "US", 40.8501, -74.0608, 9.0)
        parked = ac(lat=40.85, lon=-74.06, ground=True, alt=0)
        assert describe_activity([parked], teb)["counts"]["on_ground"] == 1

    def test_level_traffic_is_listed_not_only_counted(self):
        result = describe_activity([ac("level", alt=2000, rate=0)], EWR)
        assert [r["hex"] for r in result["nearby_level"]] == ["level"]

    def test_airports_across_the_antimeridian_are_found(self):
        assert home_field(ac(lat=-16.69, lon=179.6)) is None
        assert airports._majors_near(-17.755, -179.6) == airports._majors_near(-17.755, 180.4)


class TestCallsignPrefix:
    @pytest.mark.parametrize("callsign,expected", [
        ("BAW117", "BAW"),
        ("UAE2VL", "UAE"),
        ("JBU87", "JBU"),
        ("DLH4RL", "DLH"),
    ])
    def test_airline_callsigns(self, callsign, expected):
        assert callsign_prefix(Aircraft(hex="x", callsign=callsign)) == expected

    @pytest.mark.parametrize("callsign", [
        "N520JB",    # general aviation uses the registration
        "G-EUPT",
        "BAW",       # too short
        "",
        None,
        "12345",
    ])
    def test_non_airline_callsigns_return_none(self, callsign):
        assert callsign_prefix(Aircraft(hex="x", callsign=callsign)) is None

    def test_lowercase_and_padding_handled(self):
        assert callsign_prefix(Aircraft(hex="x", callsign="baw117  ")) == "BAW"
