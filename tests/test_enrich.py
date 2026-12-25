"""Identity lookups. An outage and "no such aircraft" must stay different answers: caching
the first as the second hid aircraft permanently."""

import httpx
import pytest

from skyglance import store as store_mod
from skyglance.enrich import Enricher
from skyglance.store import Store

RECORD = {"response": {"aircraft": {"mode_s": "A689B8", "registration": "N520JB",
                                    "icao_type": "A320", "type": "A320 232",
                                    "manufacturer": "Airbus",
                                    "registered_owner": "JetBlue Airways"}}}

LOOKUPS = {
    "aircraft": lambda e: e.aircraft("a689b8"),
    "aircraft_by_registration": lambda e: e.aircraft_by_registration("N520JB"),
    "route": lambda e: e.route("JBU87"),
    "photo": lambda e: e.photo("N520JB"),
}


class Service:
    def __init__(self, tmp_path, status):
        self.status, self.requests = status, 0
        self.store = Store(tmp_path / "s.db")
        self.enricher = Enricher(self.store, httpx.AsyncClient(
            transport=httpx.MockTransport(self._handle)))

    def _handle(self, request):
        self.requests += 1
        return httpx.Response(self.status, json=RECORD if self.status == 200 else {})


@pytest.mark.parametrize("lookup", LOOKUPS.values(), ids=LOOKUPS)
class TestMisses:
    async def test_outage_is_asked_again(self, tmp_path, lookup):
        service = Service(tmp_path, 503)
        assert await lookup(service.enricher) is None
        before = service.requests
        await lookup(service.enricher)
        assert service.requests > before

    async def test_genuine_miss_is_remembered(self, tmp_path, lookup):
        service = Service(tmp_path, 404)
        assert await lookup(service.enricher) is None
        before = service.requests
        await lookup(service.enricher)
        assert service.requests == before

    async def test_genuine_miss_expires(self, tmp_path, lookup, monkeypatch):
        service = Service(tmp_path, 404)
        await lookup(service.enricher)
        before = service.requests
        monkeypatch.setattr(store_mod, "MISS_LIFETIME_S", -1)
        await lookup(service.enricher)
        assert service.requests > before


async def test_recovers_after_an_outage(tmp_path):
    service = Service(tmp_path, 503)
    assert await service.enricher.aircraft("a689b8") is None
    service.status = 200
    assert (await service.enricher.aircraft("a689b8")).registration == "N520JB"
