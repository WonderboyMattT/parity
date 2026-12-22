from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

from parity.core.depth import Depth
from parity.core.models import Event
from parity.core.scanner import Leg, Opportunity
from parity.trading.orders import OrderRequest
from parity.trading.plan import outcome_pnl, plan_orders

EVENT = Event(
    sport="football",
    home="Arsenal",
    away="Chelsea",
    starts_at=datetime.now(UTC) + timedelta(hours=2),
)
NO_COMMISSION = {"smarkets": D(0), "matchbook": D(0)}


def back_back(over: str, under: str, size: str = "500") -> Opportunity:
    return Opportunity(
        EVENT,
        D("2.5"),
        "back_back",
        (
            Leg("smarkets", "s1", "over", "back", D(over), D(size)),
            Leg("matchbook", "m1", "under", "back", D(under), D(size)),
        ),
        D("1"),
    )


def back_lay(back: str, lay: str, size: str = "500") -> Opportunity:
    return Opportunity(
        EVENT,
        D("2.5"),
        "back_lay",
        (
            Leg("smarkets", "s1", "over", "back", D(back), D(size)),
            Leg("matchbook", "m1", "over", "lay", D(lay), D(size)),
        ),
        D("1"),
    )


def test_back_back_splits_budget_to_equalise_payout() -> None:
    plan = plan_orders(back_back("2.1", "2.1"), D("10"), NO_COMMISSION)
    assert plan is not None
    assert [o.stake for o in plan.orders] == [D("5.00"), D("5.00")]
    assert plan.outlay == D("10.00")
    # either side wins: 5 x 2.1 - 10 = 0.50
    assert plan.profit == D("0.50")


def test_back_back_unequal_odds() -> None:
    plan = plan_orders(back_back("2.2", "2.0"), D("21"), NO_COMMISSION)
    assert plan is not None
    over, under = plan.orders
    # stakes proportional to 1/odds: 21 x (1/2.2) / (1/2.2 + 1/2.0) = 10.00
    assert (over.stake, under.stake) == (D("10.00"), D("11.00"))
    assert plan.profit == D("1.00")  # 10 x 2.2 - 21 = 1, 11 x 2.0 - 21 = 1


def test_commission_comes_off_winnings() -> None:
    commission = {"smarkets": D("0.02"), "matchbook": D("0.02")}
    plan = plan_orders(back_back("2.1", "2.1"), D("10"), commission)
    assert plan is not None
    # 5 x (1 + 1.1 x 0.98) - 10 = 0.39
    assert plan.profit == D("0.39")


def test_no_plan_when_rounded_stakes_lose() -> None:
    assert plan_orders(back_back("2.0", "2.0"), D("10"), NO_COMMISSION) is None


def test_budget_capped_by_available_size() -> None:
    plan = plan_orders(back_back("2.1", "2.1", size="3"), D("100"), NO_COMMISSION)
    assert plan is not None
    assert [o.stake for o in plan.orders] == [D("3.00"), D("3.00")]


def test_budget_capped_by_depth_outlay() -> None:
    o = back_back("2.1", "2.1")
    o = Opportunity(o.event, o.line, o.kind, o.legs, o.profit_pct, Depth(D("8"), D("0.4")))
    plan = plan_orders(o, D("100"), NO_COMMISSION)
    assert plan is not None
    assert plan.outlay == D("8.00")


def test_below_min_stake_gives_no_plan() -> None:
    assert plan_orders(back_back("2.1", "2.1"), D("1"), NO_COMMISSION, min_stake=D("1")) is None


def test_back_lay_sizes_lay_to_equalise() -> None:
    # back 2.2, lay 2.0, no commission: lay = back x 2.2 / 2.0; outlay = back + lay x 1.0
    plan = plan_orders(back_lay("2.2", "2.0"), D("21"), NO_COMMISSION)
    assert plan is not None
    back, lay = plan.orders
    assert (back.side, lay.side) == ("back", "lay")
    assert back.stake == D("10.00")
    assert lay.stake == D("11.00")
    assert plan.outlay == D("21.00")  # 10 + 11 x (2.0 - 1)
    # over wins: +12 back, -11 liability = 1; over loses: -10 back, +11 lay = 1
    assert plan.profit == D("1.00")


def test_back_lay_commission_on_lay_winnings() -> None:
    commission = {"smarkets": D("0"), "matchbook": D("0.02")}
    plan = plan_orders(back_lay("2.2", "2.0"), D("21"), commission)
    assert plan is not None
    back, lay = plan.orders
    pnl = outcome_pnl(list(plan.orders), commission)
    # lay winnings (the backer's stake) lose 2%
    expected_lose = lay.stake * D("0.98") - back.stake
    assert pnl["over loses"] == expected_lose.quantize(D("0.01"))
    assert plan.profit == min(pnl.values())


def test_outcome_pnl_one_leg_only_shows_exposure() -> None:
    orders = [OrderRequest("smarkets", "s1", "over", "back", D("2.0"), D("5"))]
    pnl = outcome_pnl(orders, NO_COMMISSION)
    assert pnl == {"over wins": D("5.00"), "over loses": D("-5.00")}


def test_limit_odds_feed_the_profit() -> None:
    def worse(venue: str, odds: D, side: str) -> D:
        return odds - D("0.05") if side == "back" else odds + D("0.05")

    plan = plan_orders(back_back("2.1", "2.1"), D("10"), NO_COMMISSION, limit=worse)
    assert plan is not None
    assert [o.odds for o in plan.orders] == [D("2.05"), D("2.05")]
    assert plan.profit == D("0.25")  # 5 x 2.05 - 10, not the 0.50 the quotes showed
