"""Venue-neutral order request and result."""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Protocol

ZERO = Decimal(0)


@dataclass(frozen=True)
class OrderRequest:
    venue: str
    market_id: str
    selection: str  # "over" / "under" / "home" / "away"
    side: str  # "back" / "lay"
    odds: Decimal  # limit: back at these odds or better (higher), lay at these or better (lower)
    stake: Decimal  # GBP backer's stake, for lays too (liability = stake x (odds - 1))

    def scaled(self, stake: Decimal) -> "OrderRequest":
        return OrderRequest(self.venue, self.market_id, self.selection, self.side, self.odds, stake)


# matched: all of it; partial: some; unmatched: none; rejected: the venue said no;
# unknown: no answer (timeout, dropped connection), so it MAY have matched: check the venue.
STATUSES = ("matched", "partial", "unmatched", "rejected", "unknown")


@dataclass(frozen=True)
class Fill:
    request: OrderRequest
    status: str
    matched: Decimal = ZERO  # GBP backer's stake matched
    odds: Decimal | None = None  # average matched odds, if known
    order_id: str | None = None
    latency_ms: float = 0.0  # send to answer, including any cancel of the unmatched part
    error: str | None = None
    sent_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    @property
    def matched_request(self) -> OrderRequest:
        """What actually matched, as an order (for P&L)."""
        return OrderRequest(
            self.request.venue,
            self.request.market_id,
            self.request.selection,
            self.request.side,
            self.odds or self.request.odds,
            self.matched,
        )


def status_for(stake: Decimal, matched: Decimal) -> str:
    if matched <= 0:
        return "unmatched"
    return "matched" if matched >= stake else "partial"


class OrderVenue(Protocol):
    """Places orders on one venue. kill=True: fill what you can now, cancel the rest."""

    name: str

    async def place(self, order: OrderRequest, kill: bool = True) -> Fill: ...
