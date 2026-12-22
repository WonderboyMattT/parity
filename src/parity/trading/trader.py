"""From an arb the scanner found to orders sent: re-price, size, check rails, confirm, execute.

Paper and live go through exactly the same steps; only the venues differ.
"""

from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from parity.core.scanner import Opportunity
from parity.runner import Scanner
from parity.trading.executor import Execution, execute
from parity.trading.live import worst_odds
from parity.trading.log import TradeLog
from parity.trading.orders import OrderVenue
from parity.trading.plan import Plan, plan_orders
from parity.trading.rails import Rails

Confirm = Callable[[Plan], Awaitable[bool]]
COOLDOWN = timedelta(minutes=10)  # don't hit the same arb again straight after


def signature(o: Opportunity) -> tuple[object, ...]:
    return (o.kind, tuple((x.venue, x.venue_market_id, x.selection, x.side) for x in o.legs))


class Trader:
    def __init__(
        self,
        scanner: Scanner,
        rails: Rails,
        venues: Mapping[str, OrderVenue],
        log: TradeLog,
        strategy: str = "together",
        confirm: Confirm | None = None,
        min_stake: Decimal = Decimal("1"),
    ) -> None:
        self.scanner, self.rails, self.venues, self.log = scanner, rails, venues, log
        self.strategy, self.confirm, self.min_stake = strategy, confirm, min_stake
        self._last: dict[tuple[object, ...], datetime] = {}
        self.last_skip: str | None = None

    def wants(self, o: Opportunity) -> bool:
        """Every leg on a venue we can place orders on."""
        return all(leg.venue in self.venues and leg.venue in self.rails.venues for leg in o.legs)

    def commission(self) -> dict[str, Decimal]:
        return {m.venue: m.commission for m in self.scanner.markets}

    def _skip(self, o: Opportunity, why: str) -> None:
        self.last_skip = why
        line = None if o.line is None else str(o.line)
        self.log.skip(self.rails.mode, o.event.home, o.event.away, line, o.kind, why)

    async def _plan(self, o: Opportunity) -> Plan | None:
        """Fresh prices, sized and checked; None (and a logged reason) if not placeable."""
        fresh = await self.scanner.recheck(o)
        if fresh is None or fresh.profit_pct <= 0:
            self._skip(o, "gone when re-priced")
            return None
        spent = self.log.spent_today(self.rails.mode)
        budget = self.rails.budget(spent)
        plan = plan_orders(fresh, budget, self.commission(), self.min_stake, worst_odds)
        if plan is None:
            self._skip(o, f"no profitable stakes within £{budget} budget")
            return None
        problems = self.rails.check(plan, spent)
        if problems:
            self._skip(o, "; ".join(problems))
            return None
        return plan

    async def handle(self, o: Opportunity) -> Execution | None:
        self.last_skip = None
        if not self.wants(o):
            return None
        key, now = signature(o), datetime.now(UTC)
        if now - self._last.get(key, datetime.min.replace(tzinfo=UTC)) < COOLDOWN:
            return None
        self._last[key] = now
        plan = await self._plan(o)
        if plan is None:
            return None
        if self.confirm is not None:
            if not await self.confirm(plan):
                self._skip(o, "declined")
                return None
            plan = await self._plan(o)  # prices moved while we waited for a yes
            if plan is None:
                return None
        ex = await execute(plan, self.venues, self.strategy, self.commission())
        self.log.record(self.rails.mode, ex)
        return ex
