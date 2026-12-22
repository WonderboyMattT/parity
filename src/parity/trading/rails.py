"""Safety rails checked before any order is sent. Every problem is returned, not just the first."""

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from parity.trading.plan import Plan

MODES = ("off", "paper", "live")


@dataclass(frozen=True)
class Rails:
    mode: str = "off"
    max_arb: Decimal = Decimal("5")  # GBP outlay per arb
    max_day: Decimal = Decimal("20")  # GBP outlay per UTC day, per mode
    venues: frozenset[str] = frozenset({"smarkets", "matchbook"})
    min_profit_pct: Decimal = Decimal("0.5")

    def budget(self, spent_today: Decimal) -> Decimal:
        """Most outlay the next arb may use."""
        return max(Decimal(0), min(self.max_arb, self.max_day - spent_today))

    def check(self, plan: Plan, spent_today: Decimal, now: datetime | None = None) -> list[str]:
        now = now or datetime.now(UTC)
        problems = []
        if self.mode not in ("paper", "live"):
            problems.append(f"TRADING_MODE is {self.mode!r}")
        for order in plan.orders:
            if order.venue not in self.venues:
                problems.append(f"{order.venue} is not in TRADING_VENUES")
        if plan.outlay > self.max_arb:
            problems.append(f"outlay £{plan.outlay} is over MAX_ARB_GBP £{self.max_arb}")
        if spent_today + plan.outlay > self.max_day:
            problems.append(
                f"£{spent_today} spent today + £{plan.outlay} is over MAX_DAY_GBP £{self.max_day}"
            )
        if plan.profit_pct < self.min_profit_pct:
            problems.append(f"profit {plan.profit_pct:.2f}% is under {self.min_profit_pct}%")
        if plan.opportunity.event.starts_at <= now:
            problems.append("already kicked off")
        return problems
