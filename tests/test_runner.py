import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path

from parity.core.models import Event, Quote, VenueMarket
from parity.core.names import NameBook
from parity.runner import Scanner, ScanSettings
from parity.store import Store

T = (datetime.now(UTC) + timedelta(days=5)).replace(microsecond=0)


def market(
    venue: str, mid: str, competition: str | None = None, starts_at: datetime = T
) -> VenueMarket:
    return VenueMarket(
        venue=venue,
        venue_market_id=mid,
        market_type="OVER_UNDER",
        line=D("2.5"),
        commission=D("0"),
        event=Event(
            sport="football",
            competition=competition,
            home="Arsenal",
            away="Chelsea",
            starts_at=starts_at,
        ),
    )


class FakeVenue:
    def __init__(
        self,
        name: str,
        mid: str,
        over: str,
        under: str,
        competition: str | None = None,
        matched: str | None = None,
    ) -> None:
        self.name = name
        self.mid = mid
        self.prices = (over, under)
        self.competition = competition
        self.starts_at = T
        self.list_calls = 0
        self.quote_calls = 0
        if matched is not None:
            self.matched = {mid: D(matched)}

    async def list_markets(self) -> list[VenueMarket]:
        self.list_calls += 1
        return [market(self.name, self.mid, self.competition, self.starts_at)]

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


EPL = frozenset({"English Premier League"})


def scoped(venues: list[FakeVenue], **kwargs: object) -> Scanner:
    settings = ScanSettings(**kwargs)  # type: ignore[arg-type]
    return Scanner(venues, NameBook.memory(), matcher=None, settings=settings)  # type: ignore[arg-type]


async def test_games_outside_allowed_competitions_are_dropped() -> None:
    a = FakeVenue("betfair", "b1", "2.05", "1.7", competition="Bulgarian Parva Liga")
    b = FakeVenue("smarkets", "s1", "1.8", "2.05")
    result = await scoped([a, b], competitions=EPL).run_once()
    assert result.paired_games == 0
    assert result.opportunities == []
    assert (a.quote_calls, b.quote_calls) == (0, 0)


async def test_games_in_allowed_competitions_are_kept() -> None:
    a = FakeVenue("betfair", "b1", "2.05", "1.7", competition="English Premier League")
    b = FakeVenue("smarkets", "s1", "1.8", "2.05")
    result = await scoped([a, b], competitions=EPL).run_once()
    assert result.paired_games == 1 and result.arbs


async def test_pair_without_betfair_needs_betfair_to_list_the_game() -> None:
    b = FakeVenue("smarkets", "s1", "2.05", "1.7")
    c = FakeVenue("matchbook", "m1", "1.8", "2.05")
    assert (await scoped([b, c], competitions=EPL).run_once()).paired_games == 1  # no anchor
    a = FakeVenue("betfair", "b1", "1.9", "1.9", competition="Bulgarian Parva Liga")
    assert (await scoped([a, b, c], competitions=EPL).run_once()).paired_games == 0
    a.competition = "English Premier League"
    result = await scoped([a, b, c], competitions=EPL).run_once()
    assert result.paired_games == 1 and result.arbs


async def test_thinly_traded_markets_are_dropped_near_kickoff() -> None:
    soon = datetime.now(UTC) + timedelta(minutes=45)
    a = FakeVenue("betfair", "b1", "2.05", "1.7", matched="1200")
    b = FakeVenue("smarkets", "s1", "1.8", "2.05")
    c = FakeVenue("matchbook", "m1", "1.8", "2.05")
    for v in (a, b, c):
        v.starts_at = soon
    result = await scoped([a, b, c], min_matched=D("5000")).run_once()
    assert result.opportunities == []
    assert b.quote_calls == 0 and c.quote_calls == 0  # no wasted price requests
    a.matched = {"b1": D("8000")}
    result = await scoped([a, b, c], min_matched=D("5000")).run_once()
    assert result.arbs


async def test_liquidity_floor_ignored_days_before_kickoff() -> None:
    a = FakeVenue("betfair", "b1", "2.05", "1.7", matched="1200")  # kicks off in 5 days
    b = FakeVenue("smarkets", "s1", "1.8", "2.05")
    result = await scoped([a, b], min_matched=D("5000")).run_once()
    assert result.arbs


async def test_venues_are_priced_at_the_same_time() -> None:
    started = asyncio.Event()

    class Waits(FakeVenue):
        async def get_quotes(self, ids: list[str]) -> list[Quote]:
            await asyncio.wait_for(started.wait(), timeout=1)  # hangs if called one by one
            return await super().get_quotes(ids)

    class Signals(FakeVenue):
        async def get_quotes(self, ids: list[str]) -> list[Quote]:
            started.set()
            return await super().get_quotes(ids)

    a = Waits("betfair", "b1", "2.05", "1.7")
    b = Signals("smarkets", "s1", "1.8", "2.05")
    result = await scanner([a, b]).run_once()
    assert result.arbs


async def test_store_keeps_depth_and_upgrades_old_databases(tmp_path: Path) -> None:
    import sqlite3

    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript(
        "CREATE TABLE opportunities (id INTEGER PRIMARY KEY, scan_id INTEGER, ts TEXT,"
        " home TEXT, away TEXT, starts_at TEXT, line TEXT, kind TEXT, profit_pct TEXT,"
        " legs TEXT);"
    )
    old.close()
    a = FakeVenue("betfair", "b1", over="2.05", under="1.7")
    b = FakeVenue("smarkets", "s1", over="1.8", under="2.05")
    result = await scanner([a, b]).run_once()
    store = Store(path)
    rows = store.opportunities(store.record(result))
    assert rows[0]["depth_outlay"] is not None and float(rows[0]["depth_profit"]) > 0


async def test_hot_only_scans_just_games_near_kick_off() -> None:
    a = FakeVenue("betfair", "b1", over="2.05", under="1.7")
    b = FakeVenue("smarkets", "s1", over="1.8", under="2.05")
    s = scanner([a, b])
    await s.run_once()  # loads markets; the game is 5 days away
    quotes_before = a.quote_calls
    far = await s.run_once(hot_only=True)
    assert far.hot_only and far.paired_markets == 0
    assert a.quote_calls == quotes_before  # nothing near kick-off: no price requests

    soon = datetime.now(UTC) + timedelta(minutes=45)
    for v in (a, b):
        v.starts_at = soon
    s.markets_fetched_at = datetime.min.replace(tzinfo=UTC)
    await s.run_once()
    near = await s.run_once(hot_only=True)
    assert near.paired_markets == 1 and near.arbs


async def test_recheck_prices_the_same_bets_again(tmp_path: Path) -> None:
    a = FakeVenue("betfair", "b1", over="2.05", under="1.7")
    b = FakeVenue("smarkets", "s1", over="1.8", under="2.05")
    s = scanner([a, b])
    arb = (await s.run_once()).arbs[0]

    same = await s.recheck(arb)
    assert same is not None and same.profit_pct == arb.profit_pct

    a.prices = ("1.8", "1.9")  # the gap closes
    b.prices = ("1.8", "1.9")
    closed = await s.recheck(arb)
    assert closed is not None and closed.profit_pct < 0

    store = Store(tmp_path / "p.db")
    store.record_paper(arb, T, closed)
    row = store._db.execute("SELECT venues, pct_after FROM paper").fetchone()
    assert row[0] == ",".join(leg.venue for leg in arb.legs) and float(row[1]) < 0
