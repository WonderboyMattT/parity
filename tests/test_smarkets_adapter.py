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
    return SmarketsAdapter(http)


def test_price_to_odds() -> None:
    assert price_to_odds(5000) == D("2")
    assert price_to_odds(2857) == D("3.50")
    assert price_to_odds(3175) == D("3.15")


async def test_list_markets_only_full_time_result(adapter: SmarketsAdapter) -> None:
    markets = await adapter.list_markets()
    ids = {m.venue_market_id for m in markets}
    assert ids == {"185668241", "185669631", "185678496"}  # no half-time, 2nd-half or BTTS


async def test_list_markets_maps_event(adapter: SmarketsAdapter) -> None:
    markets = {m.venue_market_id: m for m in await adapter.list_markets()}
    m = markets["185669631"]
    assert m.venue == "smarkets"
    assert m.market_type == "MATCH_ODDS"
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
    quotes = await adapter.get_quotes(["185669631"])
    by_sel = {q.selection: q for q in quotes}
    assert set(by_sel) == {"home", "draw", "away"}
    home = by_sel["home"]
    assert home.venue == "smarkets"
    assert home.venue_market_id == "185669631"
    # back = take the best (lowest) offer; lay = hit the best (highest) bid
    assert home.back_price == D("3.15")
    assert home.lay_price == D("3.50")
    # sizes are backer's stake in GBP: quantity/10000 payout x probability
    assert home.back_size == D("280.37")
    assert home.lay_size == D("10.08")


async def test_get_quotes_empty_book(adapter: SmarketsAdapter) -> None:
    await adapter.list_markets()
    quotes = await adapter.get_quotes(["185668241"])
    assert len(quotes) == 3
    assert all(q.back_price is None and q.lay_price is None for q in quotes)


async def test_get_quotes_only_requested_markets(adapter: SmarketsAdapter) -> None:
    await adapter.list_markets()
    quotes = await adapter.get_quotes(["185669631"])
    assert {q.venue_market_id for q in quotes} == {"185669631"}


async def test_get_quotes_empty_input(
    adapter: SmarketsAdapter, requests: list[httpx.Request]
) -> None:
    assert await adapter.get_quotes([]) == []
    assert requests == []


def test_adapter_has_no_order_methods() -> None:
    for name in ("place_order", "place_orders", "cancel_order", "cancel_orders"):
        assert not hasattr(SmarketsAdapter, name)
