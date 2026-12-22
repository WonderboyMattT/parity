"""Send a plan's orders and report what matched, including any leg left unhedged.

Strategies (TRADING_STRATEGY):
- together: every leg at once, each fill-or-kill. Fastest; no venue waits for another. Risk:
  one leg fills and the other misses.
- sequential: the leg most likely to miss (least size on offer relative to its stake) first;
  the second leg only if the first filled, sized to what actually matched. Safer, but the
  second leg's price can move while the first is in flight.
Unhedged positions are reported, never chased automatically (yet).
"""

import asyncio
import time
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal

from parity.trading.orders import Fill, OrderRequest, OrderVenue
from parity.trading.plan import Plan, outcome_pnl, outlay_of

STRATEGIES = ("together", "sequential")
CENT = Decimal("0.01")
# legs matched within 2% of the same fraction of the plan count as hedged (penny rounding)
HEDGE_TOLERANCE = Decimal("0.02")
ORDER_TIMEOUT = 10.0  # seconds; past this an order's state is unknown


@dataclass(frozen=True)
class Execution:
    plan: Plan
    strategy: str
    fills: tuple[Fill, ...]
    pnl: dict[str, Decimal]  # per outcome, from what actually matched
    seconds: float

    @property
    def matched_outlay(self) -> Decimal:
        return outlay_of([f.matched_request for f in self.fills])

    @property
    def hedged(self) -> bool:
        """Every leg matched in proportion to the plan (so the profit is locked in)."""
        if any(f.status == "unknown" for f in self.fills):
            return False
        ratios = [f.matched / o.stake for f, o in zip(self.fills, self.plan.orders, strict=True)]
        return max(ratios) - min(ratios) <= HEDGE_TOLERANCE

    @property
    def worst_case(self) -> Decimal:
        return min(self.pnl.values()) if self.pnl else Decimal(0)

    @property
    def status(self) -> str:
        if any(f.status == "unknown" for f in self.fills):
            return "unknown"
        if all(f.matched == 0 for f in self.fills):
            return "missed"
        return "hedged" if self.hedged else "exposed"


async def _place(venue: OrderVenue, order: OrderRequest, timeout: float) -> Fill:
    start = time.perf_counter()
    try:
        return await asyncio.wait_for(venue.place(order, kill=True), timeout)
    except Exception as exc:  # timeout or crash mid-request: it may have reached the venue
        ms = (time.perf_counter() - start) * 1000
        return Fill(order, "unknown", latency_ms=ms, error=f"{type(exc).__name__}: {exc}"[:200])


def _thinnest_first(plan: Plan) -> list[int]:
    """Leg order for sequential: least size on offer per £ of stake goes first."""
    legs = plan.opportunity.legs

    def cover(i: int) -> Decimal:
        size = legs[i].size
        return Decimal("Infinity") if size is None else size / plan.orders[i].stake

    return sorted(range(len(plan.orders)), key=cover)


async def execute(
    plan: Plan,
    venues: Mapping[str, OrderVenue],
    strategy: str = "together",
    commission: Mapping[str, Decimal] | None = None,
    timeout: float = ORDER_TIMEOUT,
) -> Execution:
    commission = commission or {}
    start = time.perf_counter()
    fills: list[Fill | None] = [None] * len(plan.orders)
    if strategy == "together":
        done = await asyncio.gather(*(_place(venues[o.venue], o, timeout) for o in plan.orders))
        fills = list(done)
    elif strategy == "sequential":
        first, *rest = _thinnest_first(plan)
        f = await _place(venues[plan.orders[first].venue], plan.orders[first], timeout)
        fills[first] = f
        ratio = f.matched / plan.orders[first].stake if f.status != "unknown" else Decimal(0)
        for i in rest:
            order = plan.orders[i]
            stake = (order.stake * ratio).quantize(CENT, rounding=ROUND_DOWN)
            if stake <= 0:
                fills[i] = Fill(order, "unmatched", error="not sent: first leg did not fill")
                continue
            fills[i] = await _place(venues[order.venue], order.scaled(stake), timeout)
    else:
        raise ValueError(f"unknown strategy {strategy!r}; use one of {STRATEGIES}")
    final = tuple(f for f in fills if f is not None)
    pnl = outcome_pnl([f.matched_request for f in final if f.matched > 0], commission)
    return Execution(plan, strategy, final, pnl, time.perf_counter() - start)
