"""Paper venue: fills against the venue's live order book, places nothing.

Latency is the real time taken to fetch the book, a fair stand-in for an order round trip.
"""

import time
from decimal import Decimal

from parity.core.models import Quote
from parity.runner import Venue
from parity.trading.orders import Fill, OrderRequest, status_for

ZERO = Decimal(0)


def _levels(q: Quote, side: str) -> list[tuple[Decimal, Decimal]]:
    """The levels our order would take, best first (Quote.back_* is what we can back at)."""
    if side == "back":
        if q.back_depth:
            return q.back_depth
        return [(q.back_price, q.back_size)] if q.back_price and q.back_size else []
    if q.lay_depth:
        return q.lay_depth
    return [(q.lay_price, q.lay_size)] if q.lay_price and q.lay_size else []


def simulate(order: OrderRequest, quote: Quote | None) -> tuple[Decimal, Decimal | None]:
    """(matched stake, average odds) if the order had hit this book."""
    if quote is None:
        return ZERO, None
    left, matched, weighted = order.stake, ZERO, ZERO
    for odds, size in _levels(quote, order.side):
        good = odds >= order.odds if order.side == "back" else odds <= order.odds
        if not good or left <= 0:
            break
        take = min(left, size)
        matched += take
        weighted += take * odds
        left -= take
    return matched, (weighted / matched).quantize(Decimal("0.01")) if matched else None


class PaperVenue:
    def __init__(self, venue: Venue) -> None:
        self.name = venue.name
        self._venue = venue

    async def place(self, order: OrderRequest, kill: bool = True) -> Fill:
        start = time.perf_counter()
        try:
            quotes = await self._venue.get_quotes([order.market_id])
        except Exception as exc:
            ms = (time.perf_counter() - start) * 1000
            return Fill(order, "rejected", latency_ms=ms, error=f"paper: {exc}"[:200])
        ms = (time.perf_counter() - start) * 1000
        quote = next(
            (
                q
                for q in quotes
                if q.venue_market_id == order.market_id and q.selection == order.selection
            ),
            None,
        )
        matched, odds = simulate(order, quote)
        return Fill(order, status_for(order.stake, matched), matched, odds, latency_ms=ms)
