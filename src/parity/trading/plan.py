"""Turn an opportunity into stakes for each leg, within a budget, rounded to pennies.

Profit is recomputed from the rounded stakes, outcome by outcome, after commission.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal

from parity.core.arb import effective_back_odds
from parity.core.scanner import Leg, Opportunity
from parity.trading.orders import OrderRequest

CENT = Decimal("0.01")
ONE = Decimal(1)
# (venue, quoted odds, side) -> the worst odds the order may fill at
Limit = Callable[[str, Decimal, str], Decimal]
BASE = {"over": "over", "under": "over", "home": "home", "away": "home"}


@dataclass(frozen=True)
class Plan:
    opportunity: Opportunity
    orders: tuple[OrderRequest, ...]
    outlay: Decimal  # money tied up: stakes plus lay liability
    profit: Decimal  # worst case across outcomes, after commission

    @property
    def profit_pct(self) -> Decimal:
        return self.profit / self.outlay * 100 if self.outlay else Decimal(0)


def _down(x: Decimal) -> Decimal:
    return x.quantize(CENT, rounding=ROUND_DOWN)


def outlay_of(orders: list[OrderRequest]) -> Decimal:
    return sum(
        (o.stake if o.side == "back" else o.stake * (o.odds - ONE) for o in orders), Decimal(0)
    ).quantize(CENT)


def outcome_pnl(
    orders: list[OrderRequest], commission: Mapping[str, Decimal]
) -> dict[str, Decimal]:
    """Profit or loss for each outcome of a two-way market, e.g. {"over wins", "over loses"}."""
    if not orders:
        return {}
    base = BASE[orders[0].selection]
    totals = {f"{base} wins": Decimal(0), f"{base} loses": Decimal(0)}
    for o in orders:
        keep = ONE - commission.get(o.venue, Decimal(0))
        wins = f"{base} wins" if o.selection == base else f"{base} loses"
        loses = f"{base} loses" if wins == f"{base} wins" else f"{base} wins"
        if o.side == "back":
            totals[wins] += o.stake * (o.odds - ONE) * keep
            totals[loses] -= o.stake
        else:  # lay: pay out when the selection wins, keep the backer's stake when it loses
            totals[wins] -= o.stake * (o.odds - ONE)
            totals[loses] += o.stake * keep
    return {k: v.quantize(CENT) for k, v in totals.items()}


def _at_limit(leg: Leg, limit: Limit | None) -> Leg:
    if limit is None:
        return leg
    odds = limit(leg.venue, leg.odds, leg.side)
    return Leg(leg.venue, leg.venue_market_id, leg.selection, leg.side, odds, leg.size)


def _order(leg: Leg, stake: Decimal) -> OrderRequest:
    return OrderRequest(leg.venue, leg.venue_market_id, leg.selection, leg.side, leg.odds, stake)


def plan_orders(
    o: Opportunity,
    budget: Decimal,
    commission: Mapping[str, Decimal],
    min_stake: Decimal = Decimal("0.01"),
    limit: Limit | None = None,
) -> Plan | None:
    """Stakes for each leg using at most `budget` of outlay; None if not worth placing.

    Also capped by the top-of-book size on each leg and by the depth walk, if known.
    `limit` turns quoted odds into the worst each order may fill at; stakes and profit use those.
    """
    if o.depth is not None and o.depth.outlay > 0:
        budget = min(budget, o.depth.outlay)
    a, b = (_at_limit(leg, limit) for leg in o.legs)
    ca, cb = commission.get(a.venue, Decimal(0)), commission.get(b.venue, Decimal(0))
    if o.kind == "back_back":
        ea, eb = effective_back_odds(a.odds, ca), effective_back_odds(b.odds, cb)
        book = ONE / ea + ONE / eb
        share_a, share_b = (ONE / ea) / book, (ONE / eb) / book
        total = budget
        if a.size is not None:
            total = min(total, a.size / share_a)
        if b.size is not None:
            total = min(total, b.size / share_b)
        orders = [_order(a, _down(total * share_a)), _order(b, _down(total * share_b))]
    else:
        back, lay = (a, b) if a.side == "back" else (b, a)
        cback, clay = (ca, cb) if a.side == "back" else (cb, ca)
        lay_per_back = effective_back_odds(back.odds, cback) / (lay.odds - clay)
        stake = budget / (ONE + lay_per_back * (lay.odds - ONE))
        if back.size is not None:
            stake = min(stake, back.size)
        if lay.size is not None:
            stake = min(stake, lay.size / lay_per_back)
        orders = [_order(back, _down(stake)), _order(lay, _down(stake * lay_per_back))]
    if any(x.stake < min_stake or x.stake <= 0 for x in orders):
        return None
    profit = min(outcome_pnl(orders, commission).values())
    if profit <= 0:
        return None
    return Plan(o, tuple(orders), outlay_of(orders), profit)
