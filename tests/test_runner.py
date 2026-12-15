from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path

from parity.core.models import Event, Quote, VenueMarket
from parity.core.names import NameBook
from parity.runner import Scanner, ScanSettings
from parity.store import Store

T = (datetime.now(UTC) + timedelta(days=5)).replace(microsecond=0)


def market(venue: str, mid: str) -> VenueMarket:
    return VenueMarket(
        venue=venue,
        venue_market_id=mid,
        market_type="OVER_UNDER",
        line=D("2.5"),
        commission=D("0"),
        event=Event(sport="football", home="Arsenal", away="Chelsea", starts_at=T),
    )


class FakeVenue:
    def __init__(self, name: str, mid: str, over: str, under: str) -> None:
        self.name = name
        self.mid = mid
        self.prices = (over, under)
        self.list_calls = 0
        self.quote_calls = 0

    async def list_markets(self) -> list[VenueMarket]:
        self.list_calls += 1
        return [market(self.name, self.mid)]

    async def get_quotes(self, ids: list[str]) -> list[Quote]:
        self.quote_calls += 1
        over, under = self.prices
        return [
            Quote(
                venue=self.name,
                venue_market_id=self.mid,
                selection=sel,
                back_price=D(p),
                back_size=D("100"),
                lay_price=D(p) + D("0.02"),
                lay_size=D("100"),
                ts=T,
            )
            for sel, p in (("over", over), ("under", under))
        ]


def scanner(venues: list[FakeVenue]) -> Scanner:
    return Scanner(venues, NameBook.memory(), matcher=None, settings=ScanSettings())  # type: ignore[arg-type]


async def test_run_once_finds_arb_and_counts() -> None:
    a = FakeVenue("betfair", "b1", over="2.05", under="1.7")
    b = FakeVenue("smarkets", "s1", over="1.8", under="2.05")
    result = await scanner([a, b]).run_once()
    assert result.market_counts == {"betfair": 1, "smarkets": 1}
    assert result.paired_games == 1
    assert result.arbs and result.arbs[0].profit_pct > 0
    assert result.best is not None


async def test_market_list_is_cached_between_runs() -> None:
    a = FakeVenue("betfair", "b1", over="1.9", under="1.9")
    b = FakeVenue("smarkets", "s1", over="1.9", under="1.9")
    s = scanner([a, b])
    await s.run_once()
    await s.run_once()
    assert (a.list_calls, a.quote_calls) == (1, 2)
    s.markets_fetched_at -= timedelta(hours=1)
    await s.run_once()
    assert a.list_calls == 2


async def test_store_records_scan_and_near_misses(tmp_path: Path) -> None:
    a = FakeVenue("betfair", "b1", over="2.2", under="1.7")
    b = FakeVenue("smarkets", "s1", over="1.8", under="2.1")
    result = await scanner([a, b]).run_once()
    store = Store(tmp_path / "parity.db")
    scan_id = store.record(result, min_profit_pct=D("-5"))
    store.record(result, min_profit_pct=D("-5"))
    rows = store.opportunities(scan_id)
    assert rows
    assert rows[0]["home"] == "Arsenal"
    assert rows[0]["line"] == "2.5"
    assert float(rows[0]["profit_pct"]) > 0
    assert store.scan_count() == 2


async def test_implausible_gaps_are_suspect_not_arbs() -> None:
    # a 20%+ gap between exchanges is a stale or in-play price, not a real arb
    a = FakeVenue("betfair", "b1", over="3.5", under="1.7")
    b = FakeVenue("smarkets", "s1", over="1.5", under="3.0")
    result = await scanner([a, b]).run_once()
    assert result.arbs == []
    assert result.suspect and result.suspect[0].profit_pct > 5
    assert result.best is None or result.best.profit_pct <= 5
