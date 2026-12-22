import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

from parity.core.models import Event, Quote
from parity.core.scanner import Leg, Opportunity
from parity.trading.executor import execute
from parity.trading.orders import Fill, OrderRequest, status_for
from parity.trading.paper import PaperVenue, simulate
from parity.trading.plan import plan_orders
from parity.trading.rails import Rails

EVENT = Event(
    sport="football", home="A", away="B", starts_at=datetime.now(UTC) + timedelta(hours=2)
)
ZERO = {"smarkets": D(0), "matchbook": D(0)}


def opp(size_s: str = "500", size_m: str = "500") -> Opportunity:
    return Opportunity(
        EVENT,
        D("2.5"),
        "back_back",
        (
            Leg("smarkets", "s1", "over", "back", D("2.1"), D(size_s)),
            Leg("matchbook", "m1", "under", "back", D("2.1"), D(size_m)),
        ),
        D("5"),
    )


class Scripted:
    """Fills a set fraction of every order, after a delay; records call order."""

    def __init__(self, name: str, fraction: str = "1", delay: float = 0.0) -> None:
        self.name, self.fraction, self.delay = name, D(fraction), delay
        self.calls: list[OrderRequest] = []
        self.log: list[str] | None = None

    async def place(self, order: OrderRequest, kill: bool = True) -> Fill:
        self.calls.append(order)
        if self.log is not None:
            self.log.append(self.name)
        await asyncio.sleep(self.delay)
        matched = (order.stake * self.fraction).quantize(D("0.01"))
        return Fill(order, status_for(order.stake, matched), matched)


def venues(*vs: Scripted) -> dict[str, Scripted]:
    log: list[str] = []
    for v in vs:
        v.log = log
    return {v.name: v for v in vs}


def plan(o: Opportunity | None = None):  # type: ignore[no-untyped-def]
    p = plan_orders(o or opp(), D("10"), ZERO)
    assert p is not None
    return p


async def test_together_both_fill_is_hedged() -> None:
    ex = await execute(plan(), venues(Scripted("smarkets"), Scripted("matchbook")), "together")
    assert ex.status == "hedged"
    assert ex.worst_case == D("0.50")


async def test_together_runs_legs_at_the_same_time() -> None:
    vs = venues(Scripted("smarkets", delay=0.2), Scripted("matchbook", delay=0.2))
    ex = await execute(plan(), vs, "together")
    assert ex.seconds < 0.35  # not 0.4: neither venue waited for the other


async def test_together_one_leg_misses_is_exposed() -> None:
    vs = venues(Scripted("smarkets"), Scripted("matchbook", fraction="0"))
    ex = await execute(plan(), vs, "together")
    assert ex.status == "exposed"
    assert ex.pnl == {"over wins": D("5.50"), "over loses": D("-5.00")}


async def test_sequential_skips_second_leg_when_first_misses() -> None:
    sm, mb = Scripted("smarkets", fraction="0"), Scripted("matchbook")
    # smarkets has less size on offer, so it goes first
    ex = await execute(plan(opp(size_s="6")), venues(sm, mb), "sequential")
    assert sm.log == ["smarkets"]
    assert mb.calls == []
    assert ex.status == "missed"


async def test_sequential_sizes_second_leg_to_first_fill() -> None:
    sm, mb = Scripted("smarkets"), Scripted("matchbook", fraction="0.5")
    # matchbook thinner: it goes first and half fills, so smarkets gets half its stake
    ex = await execute(plan(opp(size_m="6")), venues(sm, mb), "sequential")
    assert sm.log == ["matchbook", "smarkets"]
    assert sm.calls[0].stake == D("2.50")
    assert ex.status == "hedged"


async def test_timeout_is_unknown_not_unmatched() -> None:
    vs = venues(Scripted("smarkets", delay=1), Scripted("matchbook"))
    ex = await execute(plan(), vs, "together", timeout=0.05)
    assert ex.fills[0].status == "unknown"
    assert ex.status == "unknown"


def quote(back: list[tuple[str, str]], lay: list[tuple[str, str]]) -> Quote:
    return Quote(
        venue="smarkets",
        venue_market_id="s1",
        selection="over",
        ts=datetime.now(UTC),
        back_depth=[(D(o), D(s)) for o, s in back],
        lay_depth=[(D(o), D(s)) for o, s in lay],
    )


def test_paper_back_walks_levels_down_to_limit() -> None:
    q = quote([("2.2", "3"), ("2.1", "4"), ("2.0", "50")], [])
    order = OrderRequest("smarkets", "s1", "over", "back", D("2.1"), D("10"))
    matched, odds = simulate(order, q)
    assert matched == D("7")  # 2.0 is worse than the 2.1 limit
    assert odds == D("2.14")


def test_paper_lay_needs_odds_at_or_below_limit() -> None:
    q = quote([], [("2.0", "5"), ("2.1", "5")])
    order = OrderRequest("smarkets", "s1", "over", "lay", D("2.0"), D("8"))
    assert simulate(order, q) == (D("5"), D("2.00"))


async def test_paper_venue_uses_live_quotes() -> None:
    class Book:
        name = "smarkets"

        async def list_markets(self):  # type: ignore[no-untyped-def]
            return []

        async def get_quotes(self, ids: list[str]) -> list[Quote]:
            return [quote([("2.1", "100")], [])]

    order = OrderRequest("smarkets", "s1", "over", "back", D("2.1"), D("5"))
    fill = await PaperVenue(Book()).place(order)
    assert (fill.status, fill.matched) == ("matched", D("5"))


def test_rails_block_off_mode_and_caps() -> None:
    p = plan()
    assert Rails(mode="paper", max_arb=D("10")).check(p, D(0)) == []
    problems = Rails(mode="off", max_arb=D("5"), max_day=D("12")).check(p, D("5"))
    assert any("TRADING_MODE" in x for x in problems)
    assert any("MAX_ARB_GBP" in x for x in problems)
    assert any("MAX_DAY_GBP" in x for x in problems)


def test_rails_venue_allowlist() -> None:
    rails = Rails(mode="live", max_arb=D("10"), venues=frozenset({"smarkets"}))
    assert any("matchbook" in x for x in rails.check(plan(), D(0)))


def test_rails_budget_never_negative() -> None:
    assert Rails(max_arb=D("5"), max_day=D("20")).budget(D("18")) == D("2")
    assert Rails(max_arb=D("5"), max_day=D("20")).budget(D("25")) == D("0")


async def test_trader_paper_end_to_end(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from parity.trading.log import TradeLog
    from parity.trading.trader import Trader

    o = opp()

    class FakeScanner:
        markets: list[object] = []

        async def recheck(self, found: Opportunity) -> Opportunity:
            return found

    log = TradeLog(tmp_path / "t.db")
    vs = venues(Scripted("smarkets"), Scripted("matchbook"))
    rails = Rails(mode="paper", max_arb=D("10"), max_day=D("15"))
    trader = Trader(FakeScanner(), rails, vs, log)  # type: ignore[arg-type]
    ex = await trader.handle(o)
    assert ex is not None and ex.status == "hedged"
    # Smarkets leg planned at its worst tick (2.0999...), so penny rounding lands on 9.99
    assert log.spent_today("paper") == ex.plan.outlay == D("9.99")
    assert await trader.handle(o) is None  # cooldown: same arb not hit twice
    assert [v for v, n, _, _ in log.latency()] == ["matchbook", "smarkets"]


async def test_trader_declined_sends_nothing(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from parity.trading.log import TradeLog
    from parity.trading.trader import Trader

    class FakeScanner:
        markets: list[object] = []

        async def recheck(self, found: Opportunity) -> Opportunity:
            return found

    async def no(_: object) -> bool:
        return False

    sm, mb = Scripted("smarkets"), Scripted("matchbook")
    rails = Rails(mode="live", max_arb=D("10"))
    trader = Trader(FakeScanner(), rails, venues(sm, mb), TradeLog(tmp_path / "t.db"), confirm=no)  # type: ignore[arg-type]
    assert await trader.handle(opp()) is None
    assert sm.calls == [] and mb.calls == []
    assert trader.last_skip == "declined"
