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
        self.book_kwargs = kwargs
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


async def test_list_markets_over_under(adapter: BetfairAdapter, client: FakeClient) -> None:
    markets = await adapter.list_markets()

    assert [m.venue_market_id for m in markets] == ["1.230000101", "1.230000102", "1.230000201"]
    m = markets[0]
    assert m.venue == "betfair"
    assert m.market_type == "OVER_UNDER"
    assert m.line == D("2.5")
    assert markets[1].line == D("1.5")
    assert m.event.sport == "football"
    assert m.event.competition == "English Premier League"
    assert m.event.home == "Arsenal"
    assert m.event.away == "Chelsea"
    assert m.event.starts_at == datetime(2026, 12, 20, 15, tzinfo=UTC)
    f = client.betting.catalogue_calls[0]["filter"]
    assert f["eventTypeIds"] == ["1"]
    assert "OVER_UNDER_25" in f["marketTypeCodes"]
    assert set(f["marketTypeCodes"]) - {"ASIAN_HANDICAP", "MATCH_ODDS"} == {
        code for code in f["marketTypeCodes"] if code.startswith("OVER_UNDER_")
    }


async def test_get_quotes_best_prices_as_decimal(adapter: BetfairAdapter) -> None:
    await adapter.list_markets()  # learns selection names
    quotes = await adapter.get_quotes(["1.230000101"])

    by_sel = {q.selection: q for q in quotes}
    assert set(by_sel) == {"over", "under"}
    under = by_sel["under"]
    assert under.venue == "betfair"
    assert under.venue_market_id == "1.230000101"
    assert under.back_price == D("2.1")
    assert under.back_size == D("1500.25")
    assert under.lay_price == D("2.12")
    assert under.lay_size == D("900.0")
    assert isinstance(under.back_price, D)


async def test_get_quotes_handles_empty_side(adapter: BetfairAdapter) -> None:
    await adapter.list_markets()
    quotes = await adapter.get_quotes(["1.230000101"])
    over = next(q for q in quotes if q.selection == "over")
    assert over.back_price is None
    assert over.back_size is None
    assert over.lay_price == D("1.92")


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


async def test_list_markets_splits_window_when_capped(
    client: FakeClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import parity.venues.betfair as bf

    monkeypatch.setattr(bf, "CATALOGUE_MAX_RESULTS", 3)  # fixture returns 3 = "capped"
    markets = await BetfairAdapter(client).list_markets()
    assert len(client.betting.catalogue_calls) > 1
    assert sorted(m.venue_market_id for m in markets) == [
        "1.230000101",
        "1.230000102",
        "1.230000201",
    ]


async def test_retries_transient_api_errors(
    client: FakeClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from betfairlightweight.exceptions import APIError

    import parity.venues.betfair as bf

    async def no_sleep(seconds: float) -> None:
        return None

    monkeypatch.setattr(bf.asyncio, "sleep", no_sleep)
    real = client.betting.list_market_book
    fails = {"n": 2}

    def flaky(market_ids: list[str], **kwargs: Any) -> Any:
        if fails["n"]:
            fails["n"] -= 1
            raise APIError(None, "listMarketBook", {}, "Connection timed out")
        return real(market_ids, **kwargs)

    client.betting.list_market_book = flaky  # type: ignore[method-assign]
    adapter = BetfairAdapter(client)
    await adapter.list_markets()
    quotes = await adapter.get_quotes(["1.230000101"])
    assert len(quotes) == 2


async def test_gives_up_after_repeated_api_errors(
    client: FakeClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from betfairlightweight.exceptions import APIError

    import parity.venues.betfair as bf

    async def no_sleep(seconds: float) -> None:
        return None

    monkeypatch.setattr(bf.asyncio, "sleep", no_sleep)

    def always(market_ids: list[str], **kwargs: Any) -> Any:
        raise APIError(None, "listMarketBook", {}, "down")

    client.betting.list_market_book = always  # type: ignore[method-assign]
    with pytest.raises(APIError):
        await BetfairAdapter(client).get_quotes(["1.230000101"])


@pytest.mark.parametrize("change", [{"inplay": True}, {"status": "SUSPENDED"}])
async def test_get_quotes_skips_in_play_or_suspended_markets(
    adapter: BetfairAdapter, client: FakeClient, change: dict[str, Any]
) -> None:
    await adapter.list_markets()
    real = client.betting.list_market_book

    def changed(market_ids: list[str], **kwargs: Any) -> Any:
        return [{**b, **change} for b in real(market_ids, **kwargs)]

    client.betting.list_market_book = changed  # type: ignore[method-assign]
    assert await adapter.get_quotes(["1.230000101"]) == []


async def test_get_quotes_records_total_matched(
    adapter: BetfairAdapter, client: FakeClient
) -> None:
    await adapter.list_markets()
    real = client.betting.list_market_book

    def with_matched(market_ids: list[str], **kwargs: Any) -> Any:
        return [{**b, "totalMatched": 12345.67} for b in real(market_ids, **kwargs)]

    client.betting.list_market_book = with_matched  # type: ignore[method-assign]
    await adapter.get_quotes(["1.230000101"])
    assert adapter.matched["1.230000101"] == D("12345.67")


async def test_get_quotes_includes_order_book_depth(adapter: BetfairAdapter) -> None:
    await adapter.list_markets()
    under = next(q for q in await adapter.get_quotes(["1.230000101"]) if q.selection == "under")
    assert under.back_depth == [(D("2.1"), D("1500.25")), (D("2.08"), D("300.0"))]
    assert under.lay_depth == [(D("2.12"), D("900.0"))]


async def test_prices_include_virtual_bets() -> None:
    """The website shows cross-matched (virtual) prices; the API only does if asked."""
    client = FakeClient()
    adapter = BetfairAdapter(client)
    markets = await adapter.list_markets()
    await adapter.get_quotes([m.venue_market_id for m in markets])
    projection = client.betting.book_kwargs["price_projection"]
    assert projection["virtualise"] is True
