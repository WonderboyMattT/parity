"""Cross-venue scan of two-way markets (over/under, moneyline, spread) for arbitrage."""

from dataclasses import dataclass
from decimal import Decimal
from itertools import combinations

from parity.core.arb import back_back_margin, back_lay_margin
from parity.core.depth import Depth, Level, back_back_depth, back_lay_depth
from parity.core.labels import first_selection
from parity.core.matching import KnownNames, same_event
from parity.core.models import Event, Quote, VenueMarket

OTHER_SIDE = {"over": "under", "under": "over", "home": "away", "away": "home"}
# three-way markets: only back and lay of the same outcome (two bets), never back/back
THREE_WAY = {"MATCH_ODDS": ("home", "draw", "away")}


@dataclass(frozen=True)
class Leg:
    venue: str
    venue_market_id: str
    selection: str  # "over" / "under" / "home" / "away"
    side: str  # "back" / "lay"
    odds: Decimal
    size: Decimal | None


@dataclass(frozen=True)
class Opportunity:
    event: Event
    line: Decimal | None
    kind: str  # "back_back" / "back_lay"
    legs: tuple[Leg, ...]
    profit_pct: Decimal
    depth: Depth | None = None  # real size, walking down the order books (arbs only)
    market_type: str = "OVER_UNDER"
    stale: str = ""  # why the Betfair leg looks like a stale price; empty if it doesn't


def pair_markets(
    markets: list[VenueMarket], known: KnownNames | None = None
) -> list[tuple[VenueMarket, VenueMarket]]:
    """Same game, same line, different venues."""
    # bucket by market type and line first: with many lines per game, comparing every
    # market with every other gets slow
    buckets: dict[tuple[str, Decimal | None], list[VenueMarket]] = {}
    for m in markets:
        buckets.setdefault((m.market_type, m.line), []).append(m)
    pairs = []
    for bucket in buckets.values():
        for a, b in combinations(bucket, 2):
            if a.venue != b.venue and same_event(a.event, b.event, known):
                pairs.append((a, b))
    return pairs


def _quotes_by_key(quotes: list[Quote]) -> dict[tuple[str, str, str], Quote]:
    return {(q.venue, q.venue_market_id, q.selection): q for q in quotes}


@dataclass(frozen=True)
class Limits:
    min_size: Decimal | None = None
    min_odds: Decimal | None = None
    max_odds: Decimal | None = None

    def ok(self, leg: Leg) -> bool:
        if self.min_size is not None and (leg.size is None or leg.size < self.min_size):
            return False
        if self.min_odds is not None and leg.odds < self.min_odds:
            return False
        return self.max_odds is None or leg.odds <= self.max_odds


def _ladder(q: Quote, side: str) -> list[Level]:
    if side == "back":
        if q.back_depth:
            return q.back_depth
        return [(q.back_price, q.back_size)] if q.back_price and q.back_size else []
    if q.lay_depth:
        return q.lay_depth
    return [(q.lay_price, q.lay_size)] if q.lay_price and q.lay_size else []


def _evaluate(
    a: VenueMarket, b: VenueMarket, book: dict[tuple[str, str, str], Quote], limits: Limits
) -> list[Opportunity]:
    out: list[Opportunity] = []

    def q(m: VenueMarket, sel: str) -> Quote | None:
        return book.get((m.venue, m.venue_market_id, sel))

    first = first_selection(a.market_type)
    three_way = THREE_WAY.get(a.market_type)
    for sel in three_way or (first, OTHER_SIDE[first]):
        # back `sel` on one venue, back the other side on the other venue
        # (only from the first selection, or each combination would appear twice)
        for x, y in ((a, b), (b, a)) if sel == first and not three_way else ():
            qx, qy = q(x, sel), q(y, OTHER_SIDE[sel])
            if qx and qy and qx.back_price and qy.back_price:
                margin = back_back_margin(
                    [(qx.back_price, x.commission), (qy.back_price, y.commission)]
                )
                legs = (
                    Leg(x.venue, x.venue_market_id, sel, "back", qx.back_price, qx.back_size),
                    Leg(
                        y.venue,
                        y.venue_market_id,
                        OTHER_SIDE[sel],
                        "back",
                        qy.back_price,
                        qy.back_size,
                    ),
                )
                depth = None
                if margin > 0:
                    depth = back_back_depth(
                        _ladder(qx, "back"), x.commission, _ladder(qy, "back"), y.commission
                    )
                out.append(
                    Opportunity(a.event, a.line, "back_back", legs, margin, depth, a.market_type)
                )
        # back `sel` on one venue, lay the same selection on the other
        for x, y in ((a, b), (b, a)):
            qx, qy = q(x, sel), q(y, sel)
            if qx and qy and qx.back_price and qy.lay_price:
                margin = back_lay_margin(qx.back_price, x.commission, qy.lay_price, y.commission)
                legs = (
                    Leg(x.venue, x.venue_market_id, sel, "back", qx.back_price, qx.back_size),
                    Leg(y.venue, y.venue_market_id, sel, "lay", qy.lay_price, qy.lay_size),
                )
                depth = None
                if margin > 0:
                    depth = back_lay_depth(
                        _ladder(qx, "back"), x.commission, _ladder(qy, "lay"), y.commission
                    )
                out.append(
                    Opportunity(a.event, a.line, "back_lay", legs, margin, depth, a.market_type)
                )
    return out


def scan(
    markets: list[VenueMarket],
    quotes: list[Quote],
    min_size: Decimal | None = None,
    min_odds: Decimal | None = None,
    max_odds: Decimal | None = None,
    known: KnownNames | None = None,
) -> list[Opportunity]:
    """Every cross-venue combination, best first. profit_pct > 0 means an arb.

    Legs below min_size (GBP available) or outside [min_odds, max_odds] are dropped.
    """
    limits = Limits(min_size, min_odds, max_odds)
    book = _quotes_by_key(quotes)
    found: list[Opportunity] = []
    for a, b in pair_markets(markets, known):
        found.extend(o for o in _evaluate(a, b, book, limits) if all(map(limits.ok, o.legs)))
    return sorted(found, key=lambda o: o.profit_pct, reverse=True)
