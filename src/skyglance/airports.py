"""Airport lookup, and what is moving around one right now.

There is no free "departure board" — no ADS-B feed knows a schedule, a gate, or which
airport a flight left. What the data *does* support is direct observation: query the
circle around an airport and classify each aircraft by how it is moving.

    on the ground     alt_baro == "ground"
    departing         low, close, climbing hard
    arriving          low, close, descending
    nearby_level      low, close, neither: could be either, so not guessed
    overflying        high above the field, or away from it

"Low" is measured from the field, not from sea level: final approach into La Paz is above
13,000 ft. And each aircraft belongs to one airport only (see home_field), or LaGuardia's
arrivals get reported as Newark's.

That is genuinely useful and genuinely different from a departure board, and the
distinction is stated in the output so nobody mistakes one for the other.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Optional, Union

import httpx

from .airport_data import BY_ICAO, MAJOR_AIRPORTS, Airport
from .enrich import Unavailable, is_well_formed
from .feeds import USER_AGENT, Aircraft, get_adsb_lol
from .geometry import bearing_deg, haversine_km

log = logging.getLogger("skyglance.airports")

AIRPORT_ENDPOINT = "https://api.adsb.lol/api/0/airport/{icao}"
AIRLINE_ENDPOINT = "https://api.adsbdb.com/v0/airline/{code}"
REQUEST_TIMEOUT_S = 10.0

#: Within this range of the field, a climbing or descending aircraft is plausibly using
#: it. Beyond it, low traffic is more likely transiting to a neighbouring airport.
NEAR_FIELD_KM = 30.0

#: An aircraft on the ground further out than this is at some other airport. Wide enough
#: for the far runways of Denver, the most spread-out field there is.
ON_FIELD_KM = 8.0

#: Below this height, an aircraft pointed straight at a field is on final to it, and one
#: pointed straight away from it has just left. That beats being nearer to a neighbour.
RUNWAY_ALIGNED_FT = 4000.0
RUNWAY_ALIGNED_DEG = 12.0

#: Height above the field beyond which an aircraft is passing over rather than using it.
PATTERN_CEILING_FT = 10000.0

#: Climb and descent rates that distinguish a departure or approach from level flight.
CLIMB_FPM = 400.0
DESCENT_FPM = -400.0


def is_valid_icao(code: str) -> bool:
    """ICAO airport codes are four alphanumerics: KEWR, EGLL, VABB."""
    return len(code) == 4 and is_well_formed(code)


@dataclass(frozen=True)
class AirportRef:
    icao: str
    iata: Optional[str]
    name: Optional[str]
    location: Optional[str]
    country: Optional[str]
    lat: float
    lon: float
    elevation_ft: Optional[float]


#: Both carry icao, lat, lon and elevation_ft, which is all the reasoning below needs.
Field = Union[Airport, AirportRef]


async def lookup(icao: str, client: Optional[httpx.AsyncClient] = None
                 ) -> Optional[AirportRef]:
    """Resolve an ICAO code to a position. Airports don't move, so callers cache forever.

    Major airports come from the embedded list and need no request. Returns None for an
    airport nobody knows, and raises Unavailable when adsb.lol could not be asked.
    """
    if not is_valid_icao(icao):
        return None
    major = BY_ICAO.get(icao.upper())
    if major:
        return AirportRef(major.icao, major.iata, major.name, None, major.country,
                          major.lat, major.lon, major.elevation_ft)
    owns = client is None
    client = client or httpx.AsyncClient(
        timeout=REQUEST_TIMEOUT_S, headers={"User-Agent": USER_AGENT},
        follow_redirects=False)
    try:
        response = await get_adsb_lol(client, AIRPORT_ENDPOINT.format(icao=icao.upper()))
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise Unavailable(f"adsb.lol airport lookup failed: HTTP {response.status_code}")
        d = response.json()
        if not isinstance(d, dict) or d.get("lat") is None:
            return None
        return AirportRef(
            icao=d.get("icao") or icao.upper(),
            iata=d.get("iata"),
            name=d.get("name"),
            location=d.get("location"),
            country=d.get("countryiso2"),
            lat=float(d["lat"]),
            lon=float(d["lon"]),
            elevation_ft=d.get("alt_feet"),
        )
    except Unavailable:
        raise
    except Exception as exc:  # noqa: BLE001
        log.debug("airport lookup failed for %s: %s", icao, exc)
        raise Unavailable(f"adsb.lol airport lookup failed: {type(exc).__name__}") from exc
    finally:
        if owns:
            await client.aclose()


async def airline(code: str, client: Optional[httpx.AsyncClient] = None
                  ) -> Optional[dict[str, Any]]:
    """ICAO airline code (JBU, BAW, UAE) to name, IATA code and radio callsign.

    None means adsbdb has no such airline; raises Unavailable if it could not be asked.
    """
    if not is_well_formed(code):
        return None
    owns = client is None
    client = client or httpx.AsyncClient(
        timeout=REQUEST_TIMEOUT_S, headers={"User-Agent": USER_AGENT},
        follow_redirects=False)
    try:
        response = await client.get(AIRLINE_ENDPOINT.format(code=code.upper()))
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise Unavailable(f"adsbdb airline lookup failed: HTTP {response.status_code}")
        payload = (response.json() or {}).get("response")
        if isinstance(payload, list) and payload:
            return payload[0]
        return payload if isinstance(payload, dict) else None
    except Unavailable:
        raise
    except Exception as exc:  # noqa: BLE001
        log.debug("airline lookup failed for %s: %s", code, exc)
        raise Unavailable(f"adsbdb airline lookup failed: {type(exc).__name__}") from exc
    finally:
        if owns:
            await client.aclose()


def callsign_prefix(aircraft: Aircraft) -> Optional[str]:
    """The ICAO airline code at the front of a callsign: BAW117 -> BAW.

    Airline callsigns are three letters followed by a flight identifier. General
    aviation uses the registration as the callsign (N520JB), which has no such prefix,
    so anything that doesn't match the shape returns None rather than a bad guess.
    """
    cs = (aircraft.callsign or "").strip().upper()
    if len(cs) < 4:
        return None
    head = cs[:3]
    if not head.isalpha():
        return None
    # The remainder of an airline callsign always begins with a digit.
    return head if cs[3].isdigit() else None


#: One-degree cells, so finding an aircraft's neighbours isn't 1,150 comparisons.
_CELLS: dict[tuple[int, int], list[Airport]] = {}
for _airport in MAJOR_AIRPORTS:
    _CELLS.setdefault((round(_airport.lat), round(_airport.lon)), []).append(_airport)


def _majors_near(lat: float, lon: float) -> list[Airport]:
    row, column = round(lat), round(lon)
    return [a for d_lat in (-1, 0, 1) for d_lon in (-1, 0, 1)
            for a in _CELLS.get((row + d_lat, (column + d_lon + 180) % 360 - 180), ())]


def _off_by_deg(a: float, b: float) -> float:
    return abs((a - b + 180) % 360 - 180)


def home_field(aircraft: Aircraft, extra: Optional[AirportRef] = None) -> Optional[Field]:
    """The one airport this aircraft is most likely using, or None if it is near none.

    The nearest major airport, unless the aircraft is low and lined up with another.
    `extra` puts an airport outside the major list in the running.
    """
    if aircraft.lat is None or aircraft.lon is None:
        return None
    fields: list[Field] = list(_majors_near(aircraft.lat, aircraft.lon))
    if extra is not None:
        fields = [f for f in fields if f.icao != extra.icao] + [extra]
    reach = ON_FIELD_KM if aircraft.on_ground else NEAR_FIELD_KM
    near = sorted(((haversine_km(f.lat, f.lon, aircraft.lat, aircraft.lon), f)
                   for f in fields), key=lambda pair: pair[0])
    near = [(km, f) for km, f in near if km <= reach]
    if not near:
        return None

    rate, track, altitude = (aircraft.vertical_rate_fpm, aircraft.track_deg,
                             aircraft.altitude_ft)
    if (not aircraft.on_ground and altitude is not None and track is not None
            and rate is not None and (rate >= CLIMB_FPM or rate <= DESCENT_FPM)):
        for _, f in near:
            if altitude - (f.elevation_ft or 0) > RUNWAY_ALIGNED_FT:
                continue
            here, there = (aircraft.lat, aircraft.lon), (f.lat, f.lon)
            along = (bearing_deg(*here, *there) if rate < 0 else bearing_deg(*there, *here))
            if _off_by_deg(track, along) <= RUNWAY_ALIGNED_DEG:
                return f
    return near[0][1]


def classify(aircraft: Aircraft, field: Field) -> tuple[str, float]:
    """Bucket one aircraft relative to the field. Returns (bucket, distance_km)."""
    if aircraft.lat is None or aircraft.lon is None:
        return "unknown", float("inf")
    distance = haversine_km(field.lat, field.lon, aircraft.lat, aircraft.lon)

    if aircraft.on_ground:
        return "on_ground", distance

    rate = aircraft.vertical_rate_fpm
    height = (None if aircraft.altitude_ft is None
              else aircraft.altitude_ft - (field.elevation_ft or 0))

    if distance > NEAR_FIELD_KM or (height is not None and height > PATTERN_CEILING_FT):
        return "overflying", distance
    if rate is None or height is None:
        return "nearby_level", distance
    if rate >= CLIMB_FPM:
        return "departing", distance
    if rate <= DESCENT_FPM:
        return "arriving", distance
    return "nearby_level", distance


def describe_activity(aircraft_list: list[Aircraft], field: AirportRef,
                      limit: int = 15) -> dict[str, Any]:
    buckets: dict[str, list[dict]] = {
        "departing": [], "arriving": [], "on_ground": [],
        "nearby_level": [], "overflying": [],
    }

    neighbours: dict[str, int] = {}

    for a in aircraft_list:
        bucket, distance = classify(a, field)
        if bucket == "unknown":
            continue
        if bucket != "overflying":
            using = home_field(a, field)
            if using is None:
                continue  # on the ground, but not at any airport we know
            if using.icao != field.icao:
                neighbours[using.icao] = neighbours.get(using.icao, 0) + 1
                continue
        buckets[bucket].append({
            "callsign": a.callsign,
            "registration": a.registration,
            "type": a.type_code,
            "operator": a.operator,
            "hex": a.hex,
            "altitude_ft": round(a.altitude_ft) if a.altitude_ft is not None else None,
            "vertical_rate_fpm": a.vertical_rate_fpm,
            "ground_speed_kt": a.ground_speed_kt,
            "distance_km": round(distance, 1),
        })

    for rows in buckets.values():
        rows.sort(key=lambda r: r["distance_km"])

    return {
        "airport": {
            "icao": field.icao, "iata": field.iata, "name": field.name,
            "location": field.location, "country": field.country,
            "lat": field.lat, "lon": field.lon,
            "elevation_ft": field.elevation_ft,
        },
        "counts": {k: len(v) for k, v in buckets.items()},
        "departing": buckets["departing"][:limit],
        "arriving": buckets["arriving"][:limit],
        "on_ground": buckets["on_ground"][:limit],
        "nearby_level": buckets["nearby_level"][:limit],
        "overflying": buckets["overflying"][:limit],
        "using_neighbouring_airports": neighbours,
        "how_this_is_derived": (
            "Observed movement, NOT a departure board. Aircraft are bucketed by where "
            "they are and how they are climbing or descending — nothing here knows a "
            "schedule, a gate, or which airport a flight is actually bound for. "
            f"'Departing' means climbing above {CLIMB_FPM:.0f} fpm within "
            f"{NEAR_FIELD_KM:.0f} km and less than {PATTERN_CEILING_FT:.0f} ft above the "
            "field. Each aircraft is given to its nearest major airport, or the one it is "
            "lined up with, and the rest are counted in using_neighbouring_airports; "
            "one can still be misattributed in a busy metro area."),
        "attribution": ["adsb.lol (ODbL 1.0)"],
    }
