import json
from datetime import UTC, datetime
from decimal import Decimal as D
from pathlib import Path
from typing import Any

import pytest

from parity.venues.betfair import BetfairAdapter

FIXTURES = Path(__file__).parent / "fixtures" / "betfair"


def load(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text())


class FakeBetting:
    def __init__(self) -> None:
        self.catalogue_calls: list[dict[str, Any]] = []
        self.book_calls: list[list[str]] = []

    def list_market_catalogue(self, **kwargs: Any) -> Any:
        self.catalogue_calls.append(kwargs)
        return load("list_market_catalogue.json")

    def list_market_book(self, market_ids: list[str], **kwargs: Any) -> Any:
        self.book_calls.append(market_ids)
        books = load("list_market_book.json")
        return [b for b in books if b["marketId"] in market_ids]


class FakeClient:
    def __init__(self) -> None:
        self.betting = FakeBetting()


@pytest.fixture
def client() -> FakeClient:
    return FakeClient()


@pytest.fixture
def adapter(client: FakeClient) -> BetfairAdapter:
    return BetfairAdapter(client)


async def test_list_markets_maps_events(adapter: BetfairAdapter, client: FakeClient) -> None:
    markets = await adapter.list_markets()

    assert [m.venue_market_id for m in markets] == ["1.230000001", "1.230000002"]
    m = markets[0]
    assert m.venue == "betfair"
    assert m.market_type == "MATCH_ODDS"
    assert m.event.sport == "football"
    assert m.event.competition == "English Premier League"
    assert m.event.home == "Arsenal"
    assert m.event.away == "Chelsea"
    assert m.event.starts_at == datetime(2026, 12, 20, 15, tzinfo=UTC)
    # asks Betfair only for football match odds
    f = client.betting.catalogue_calls[0]["filter"]
    assert f["eventTypeIds"] == ["1"]
    assert f["marketTypeCodes"] == ["MATCH_ODDS"]


async def test_get_quotes_best_prices_as_decimal(adapter: BetfairAdapter) -> None:
    await adapter.list_markets()  # learns selection names
    quotes = await adapter.get_quotes(["1.230000001"])

    by_sel = {q.selection: q for q in quotes}
    assert set(by_sel) == {"home", "away", "draw"}
    home = by_sel["home"]
    assert home.venue == "betfair"
    assert home.venue_market_id == "1.230000001"
    assert home.back_price == D("2.1")
    assert home.back_size == D("1500.25")
    assert home.lay_price == D("2.12")
    assert home.lay_size == D("900.0")
    assert isinstance(home.back_price, D)


async def test_get_quotes_handles_empty_side(adapter: BetfairAdapter) -> None:
    await adapter.list_markets()
    quotes = await adapter.get_quotes(["1.230000001"])
    draw = next(q for q in quotes if q.selection == "draw")
    assert draw.back_price is None
    assert draw.back_size is None
    assert draw.lay_price == D("3.9")


async def test_get_quotes_batches_requests(adapter: BetfairAdapter, client: FakeClient) -> None:
    ids = [f"1.{i}" for i in range(95)]
    await adapter.get_quotes(ids)
    assert [len(c) for c in client.betting.book_calls] == [40, 40, 15]


async def test_get_quotes_empty_input(adapter: BetfairAdapter, client: FakeClient) -> None:
    assert await adapter.get_quotes([]) == []
    assert client.betting.book_calls == []


def test_adapter_has_no_order_methods() -> None:
    for name in ("place_orders", "place_order", "cancel_orders", "replace_orders"):
        assert not hasattr(BetfairAdapter, name)
