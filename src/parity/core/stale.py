"""Flag arbs whose Betfair leg is probably a stale (delayed-key) price.

When Smarkets and Matchbook agree with each other on a selection and Betfair is well
out of line with both, the gap is more likely Betfair's price lagging than a real arb.
With only one other venue there is no way to tell, so nothing is flagged.
"""

from dataclasses import replace
from decimal import Decimal

from parity.core.models import Quote, VenueMarket
from parity.core.scanner import Leg, Opportunity

STALE_VENUE = "betfair"
AGREE = Decimal("0.03")  # the other venues within 3% of each other
OUT_OF_LINE = Decimal("0.03")  # Betfair more than 3% better than both of them

QuoteKey = tuple[str, str, str]  # venue, market id, selection


def _partners(pairs: list[tuple[VenueMarket, VenueMarket]]) -> dict[str, set[tuple[str, str]]]:
    """Betfair market id -> (venue, market id) of the same market on other venues."""
    out: dict[str, set[tuple[str, str]]] = {}
    for a, b in pairs:
        for x, y in ((a, b), (b, a)):
            if x.venue == STALE_VENUE and y.venue != STALE_VENUE:
                out.setdefault(x.venue_market_id, set()).add((y.venue, y.venue_market_id))
    return out


def _price(q: Quote, side: str) -> Decimal | None:
    return q.back_price if side == "back" else q.lay_price


def _why(leg: Leg, partners: set[tuple[str, str]], quotes: dict[QuoteKey, Quote]) -> str:
    others: dict[str, Decimal] = {}
    for venue, mid in partners:
        q = quotes.get((venue, mid, leg.selection))
        p = None if q is None else _price(q, leg.side)
        if p is not None and p > 1:
            others[venue] = p
    if len(others) < 2:
        return ""
    low, high = min(others.values()), max(others.values())
    if high / low - 1 > AGREE:
        return ""  # the others disagree too: no consensus to judge Betfair by
    # a back leg is "too good" when its odds are higher, a lay leg when they are lower
    if leg.side == "back":
        stale = leg.odds > high * (1 + OUT_OF_LINE)
    else:
        stale = leg.odds * (1 + OUT_OF_LINE) < low
    if not stale:
        return ""
    rest = ", ".join(f"{v} {p}" for v, p in sorted(others.items()))
    return f"Betfair {leg.side} {leg.odds} vs {rest}"


def flag_stale(
    opportunities: list[Opportunity],
    pairs: list[tuple[VenueMarket, VenueMarket]],
    quotes: list[Quote],
) -> list[Opportunity]:
    partners = _partners(pairs)
    by_key = {(q.venue, q.venue_market_id, q.selection): q for q in quotes}
    out = []
    for o in opportunities:
        reason = ""
        for leg in o.legs:
            if leg.venue == STALE_VENUE and leg.venue_market_id in partners:
                reason = _why(leg, partners[leg.venue_market_id], by_key)
                if reason:
                    break
        out.append(replace(o, stale=reason) if reason else o)
    return out
