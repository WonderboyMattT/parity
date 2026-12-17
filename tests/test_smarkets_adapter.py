import json
from datetime import UTC, datetime
from decimal import Decimal as D
from pathlib import Path

import httpx
import pytest

from parity.venues.smarkets import SmarketsAdapter, price_to_odds

FIXTURES = Path(__file__).parent / "fixtures" / "smarkets"


def load(name: str) -> object:
    return json.loads((FIXTURES / name).read_text())


def handler(requests: list[httpx.Request]):  # type: ignore[no-untyped-def]
    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        path = request.url.path
        if path == "/v3/events/":
            return httpx.Response(200, json=load("events.json"))
        if path.endswith("/markets/"):
            return httpx.Response(200, json=load("markets.json"))
        if path.endswith("/contracts/"):
            return httpx.Response(200, json=load("contracts.json"))
        if path.endswith("/quotes/"):
            return httpx.Response(200, json=load("quotes.json"))
        return httpx.Response(404)

    return handle


@pytest.fixture
def requests() -> list[httpx.Request]:
    return []


@pytest.fixture
def adapter(requests: list[httpx.Request]) -> SmarketsAdapter:
    http = httpx.AsyncClient(
        base_url="https://api.smarkets.com/v3/", transport=httpx.MockTransport(handler(requests))
    )
    return SmarketsAdapter(http, pause=0)


def test_price_to_odds() -> None:
    assert price_to_odds(5000) == D("2")
    assert price_to_odds(2857) == D("3.50")
    assert price_to_odds(3175) == D("3.15")


async def test_list_markets_only_over_under(adapter: SmarketsAdapter) -> None:
    markets = await adapter.list_markets()
    assert len(markets) == 20  # 7 + 7 + 6 lines across 3 games, no 1X2 market
    assert all(m.market_type == "OVER_UNDER" for m in markets)
    assert "185668241" not in {m.venue_market_id for m in markets}


async def test_list_markets_maps_event_and_line(adapter: SmarketsAdapter) -> None:
    markets = {m.venue_market_id: m for m in await adapter.list_markets()}
    m = markets["185669668"]
    assert m.venue == "smarkets"
    assert m.line == D("2.5")
    assert markets["185669666"].line == D("0.5")
    assert m.event.sport == "football"
    assert m.event.home == "Fleetwood Town U21"
    assert m.event.away == "Sheffield United U21"
    assert m.event.starts_at == datetime(2026, 12, 15, 13, tzinfo=UTC)
    assert m.commission == D("0.02")


async def test_list_markets_filters_upcoming_football(
    adapter: SmarketsAdapter, requests: list[httpx.Request]
) -> None:
    await adapter.list_markets()
    params = requests[0].url.params
    assert params["type"] == "football_match"
    assert params["state"] == "upcoming"
    assert "start_datetime_max" in params


async def test_get_quotes_converts_prices(adapter: SmarketsAdapter) -> None:
    await adapter.list_markets()
    quotes = await adapter.get_quotes(["185669668"])
    by_sel = {q.selection: q for q in quotes}
    assert set(by_sel) == {"over", "under"}
    under = by_sel["under"]
    assert under.venue_market_id == "185669668"
    # back = take the best (lowest) offer; lay = hit the best (highest) bid
    assert under.back_price == D("2.80")
    assert under.lay_price == D("3.05")
    # sizes are backer's stake in GBP: quantity/10000 payout x probability
    assert under.back_size == D("47.36")
    assert under.lay_size == D("7.00")


async def test_get_quotes_empty_book(adapter: SmarketsAdapter) -> None:
    await adapter.list_markets()
    quotes = await adapter.get_quotes(["185668278"])
    assert len(quotes) == 2
    assert all(q.back_price is None and q.lay_price is None for q in quotes)


async def test_get_quotes_only_requested_markets(adapter: SmarketsAdapter) -> None:
    await adapter.list_markets()
    quotes = await adapter.get_quotes(["185669668"])
    assert {q.venue_market_id for q in quotes} == {"185669668"}


async def test_get_quotes_empty_input(
    adapter: SmarketsAdapter, requests: list[httpx.Request]
) -> None:
    assert await adapter.get_quotes([]) == []
    assert requests == []


def test_adapter_has_no_order_methods() -> None:
    for name in ("place_order", "place_orders", "cancel_order", "cancel_orders"):
        assert not hasattr(SmarketsAdapter, name)


async def test_retries_after_rate_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    import parity.venues.smarkets as sm

    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr(sm.asyncio, "sleep", fake_sleep)
    calls = {"n": 0}

    def handle(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] <= 2:
            return httpx.Response(429, headers={"Retry-After": "3"})
        return httpx.Response(200, json=load("quotes.json"))

    http = httpx.AsyncClient(base_url=sm.BASE_URL, transport=httpx.MockTransport(handle))
    adapter = SmarketsAdapter(http, pause=0)
    await adapter.get_quotes(["185669668"])
    assert calls["n"] == 3
    assert 3.0 in sleeps


async def test_skips_batch_after_repeated_rate_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    import parity.venues.smarkets as sm

    async def fake_sleep(seconds: float) -> None:
        return None

    monkeypatch.setattr(sm.asyncio, "sleep", fake_sleep)
    http = httpx.AsyncClient(
        base_url=sm.BASE_URL, transport=httpx.MockTransport(lambda r: httpx.Response(429))
    )
    adapter = SmarketsAdapter(http, pause=0)
    assert await adapter.get_quotes(["185669668"]) == []
    assert adapter.skipped_batches == 1


async def test_retries_connection_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    import parity.venues.smarkets as sm

    async def no_sleep(seconds: float) -> None:
        return None

    monkeypatch.setattr(sm.asyncio, "sleep", no_sleep)
    calls = {"n": 0}

    def handle(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("boom", request=request)
        return httpx.Response(200, json=load("quotes.json"))

    http = httpx.AsyncClient(base_url=sm.BASE_URL, transport=httpx.MockTransport(handle))
    await SmarketsAdapter(http, pause=0).get_quotes(["185669668"])
    assert calls["n"] == 2


def test_levels_sorted_best_first() -> None:
    from parity.venues.smarkets import _levels

    offers = sorted(
        [{"price": 5000, "quantity": 200000}, {"price": 4000, "quantity": 100000}],
        key=lambda o: o["price"],
    )
    levels = _levels(offers)
    assert levels[0][0] == D("2.50")  # 40% = 2.50, the better price to back
    assert levels[0][1] == D("4.00")  # payout £10 x 0.40 = £4 stake
