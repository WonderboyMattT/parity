"""One scan cycle across venues, reusable by scripts/scan.py and scripts/watch.py.

Market lists change slowly, so they are refreshed every few minutes; prices are
fetched on every run. Read-only: nothing here places bets.
"""

import asyncio
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Protocol

from parity.core.ai_match import Matcher, ResolveStats, resolve_unpaired
from parity.core.matching import KICKOFF_TOLERANCE
from parity.core.models import Quote, VenueMarket
from parity.core.names import NameBook
from parity.core.scanner import Opportunity, pair_markets, scan
from parity.core.stale import flag_stale


class Venue(Protocol):
    name: str

    async def list_markets(self) -> list[VenueMarket]: ...
    async def get_quotes(self, venue_market_ids: list[str]) -> list[Quote]: ...


@dataclass(frozen=True)
class ScanSettings:
    min_size: Decimal = Decimal("20")  # GBP available on every leg
    min_odds: Decimal = Decimal("1.2")
    max_odds: Decimal = Decimal("10")
    refresh_markets_every: timedelta = timedelta(minutes=10)
    # Scope: the anchor venue (Betfair) decides which games count. Other venues' games are
    # kept only when they pair with an anchor game that passes both checks below.
    anchor: str = "betfair"
    competitions: frozenset[str] = frozenset()  # anchor competition names; empty = all
    min_matched: Decimal = Decimal(0)  # GBP already traded on the anchor market
    # Most money arrives in the last hour or so, so the floor only applies this close to
    # kick-off; earlier, games in listed competitions are kept regardless of volume.
    liquidity_window: timedelta = timedelta(hours=2)
    # Gaps mostly open in the last hour or so; watch.py rescans these games more often.
    hot_window: timedelta = timedelta(minutes=90)


# Exchange arbs are small. Anything above this is almost always a stale, suspended or
# in-play price on one venue, so it is reported as suspect and never alerted.
MAX_PLAUSIBLE_PCT = Decimal("5")


@dataclass
class ScanResult:
    ts: datetime
    market_counts: dict[str, int]
    paired_markets: int
    paired_games: int
    learned_games: int
    opportunities: list[Opportunity]
    ai: ResolveStats | None = None
    skipped_batches: dict[str, int] = field(default_factory=dict)
    hot_only: bool = False  # a quick rescan of games near kick-off only
    seconds: dict[str, float] = field(default_factory=dict)  # time spent pricing, per venue

    @property
    def arbs(self) -> list[Opportunity]:
        return [o for o in self.opportunities if 0 < o.profit_pct <= MAX_PLAUSIBLE_PCT]

    @property
    def suspect(self) -> list[Opportunity]:
        return [o for o in self.opportunities if o.profit_pct > MAX_PLAUSIBLE_PCT]

    @property
    def best(self) -> Opportunity | None:
        """Best plausible opportunity (suspect ones are left out)."""
        plausible = [o for o in self.opportunities if o.profit_pct <= MAX_PLAUSIBLE_PCT]
        return plausible[0] if plausible else None


@dataclass
class Prepared:
    now: datetime
    markets: list[VenueMarket]
    pairs: list[tuple[VenueMarket, VenueMarket]]
    counts: dict[str, int]
    refreshed: bool


class Scanner:
    def __init__(
        self,
        venues: list[Venue],
        book: NameBook,
        matcher: Matcher | None,
        settings: ScanSettings = ScanSettings(),
    ) -> None:
        self.venues = venues
        self.book = book
        self.matcher = matcher
        self.settings = settings
        self.markets: list[VenueMarket] = []
        self.markets_fetched_at = datetime.min.replace(tzinfo=UTC)
        self._ai: ResolveStats | None = None
        self.ai_error: str | None = None

    @property
    def _anchored(self) -> bool:
        s = self.settings
        has_anchor = any(v.name == s.anchor for v in self.venues)
        return has_anchor and (bool(s.competitions) or s.min_matched > 0)

    def _in_scope(self, markets: list[VenueMarket]) -> list[VenueMarket]:
        """Anchor markets in allowed competitions, plus other venues' markets near their kick-offs.

        The kick-off check is a cheap pre-filter (it keeps AI name matching focused);
        pairing with an anchor market is enforced later, in run_once.
        """
        s = self.settings
        if not self._anchored or not s.competitions:
            return markets
        allowed = [
            m for m in markets if m.venue == s.anchor and m.event.competition in s.competitions
        ]
        kickoffs = sorted({m.event.starts_at for m in allowed})

        def near(t: datetime) -> bool:
            return any(abs(t - k) <= KICKOFF_TOLERANCE for k in kickoffs)

        others = [m for m in markets if m.venue != s.anchor and near(m.event.starts_at)]
        return allowed + others

    async def refresh_markets(self) -> None:
        markets: list[VenueMarket] = []
        for venue in self.venues:
            markets.extend(await venue.list_markets())
        markets = self._in_scope(markets)
        self.markets = markets
        self.markets_fetched_at = datetime.now(UTC)
        self._ai, self.ai_error = None, None
        if self.matcher is not None:
            try:
                self._ai = resolve_unpaired(markets, self.book, self.matcher)
            except Exception as exc:  # no key / network: carry on with rules only
                self.ai_error = f"{type(exc).__name__}: {exc}"

    def _anchor_pairs(
        self, pairs: list[tuple[VenueMarket, VenueMarket]], matched: dict[str, Decimal]
    ) -> list[tuple[VenueMarket, VenueMarket]]:
        """Keep pairs tied to an anchor market that is in scope and traded enough."""
        s = self.settings
        now = datetime.now(UTC)

        def anchor_ok(m: VenueMarket) -> bool:
            if s.competitions and m.event.competition not in s.competitions:
                return False
            if s.min_matched <= 0 or m.event.starts_at - now > s.liquidity_window:
                return True
            traded = matched.get(m.venue_market_id)
            # unknown volume (the venue did not report it): keep rather than hide everything
            return traded is None or traded >= s.min_matched

        linked: set[str] = set()  # non-anchor markets paired with a good anchor market
        kept = []
        for a, b in pairs:
            if a.venue == s.anchor or b.venue == s.anchor:
                anchor_market, other = (a, b) if a.venue == s.anchor else (b, a)
                if anchor_ok(anchor_market):
                    kept.append((a, b))
                    linked.add(f"{other.venue}:{other.venue_market_id}")
        for a, b in pairs:
            both_linked = {f"{a.venue}:{a.venue_market_id}", f"{b.venue}:{b.venue_market_id}"}
            if a.venue != s.anchor and b.venue != s.anchor and both_linked <= linked:
                kept.append((a, b))
        return kept

    async def recheck(self, o: Opportunity) -> Opportunity | None:
        """Fresh prices for one opportunity's markets: the same bets, priced again now.

        Paper trading: if this is still positive a few seconds after the scan, both legs
        could probably have been placed. None if a market or price has gone.
        """
        wanted = {(leg.venue, leg.venue_market_id) for leg in o.legs}
        markets = [m for m in self.markets if (m.venue, m.venue_market_id) in wanted]
        if len(markets) != len(wanted):
            return None

        async def prices(venue: Venue) -> list[Quote]:
            ids = sorted({mid for v, mid in wanted if v == venue.name})
            return await venue.get_quotes(ids) if ids else []

        results = await asyncio.gather(*(prices(v) for v in self.venues))
        quotes = [q for batch in results for q in batch]
        signature = {(x.venue, x.venue_market_id, x.selection, x.side) for x in o.legs}
        for found in scan(markets, quotes, known=self.book):
            legs = {(x.venue, x.venue_market_id, x.selection, x.side) for x in found.legs}
            if found.kind == o.kind and legs == signature:
                return found
        return None

    async def prepare(self, hot_only: bool = False) -> Prepared:
        """Markets and pairs to price now (refreshing the market list when it is due)."""
        now = datetime.now(UTC)
        due = now - self.markets_fetched_at >= self.settings.refresh_markets_every
        refreshed = due and (not hot_only or not self.markets)
        if refreshed:
            await self.refresh_markets()
        markets = [m for m in self.markets if m.event.starts_at > now]
        counts: dict[str, int] = {}
        for m in markets:
            counts[m.venue] = counts.get(m.venue, 0) + 1
        pairs = pair_markets(markets, self.book)
        if self._anchor is not None:
            # volumes from the previous scan; they change slowly, so all venues can be priced
            # at once instead of waiting for the anchor first
            pairs = self._anchor_pairs(pairs, getattr(self._anchor, "matched", {}))
        if hot_only:
            soon = now + self.settings.hot_window
            pairs = [(a, b) for a, b in pairs if a.event.starts_at <= soon]
        return Prepared(now, markets, pairs, counts, refreshed)

    @property
    def _anchor(self) -> Venue | None:
        if not self._anchored:
            return None
        return next((v for v in self.venues if v.name == self.settings.anchor), None)

    def ids_for(self, venue: str, pairs: list[tuple[VenueMarket, VenueMarket]]) -> list[str]:
        """Market ids to price on one venue, games kicking off soonest first."""
        markets = {m.venue_market_id: m for p in pairs for m in p if m.venue == venue}
        return sorted(markets, key=lambda i: (markets[i].event.starts_at, i))

    def finish(
        self,
        prep: Prepared,
        quotes: list[Quote],
        hot_only: bool = False,
        seconds: dict[str, float] | None = None,
        ts: datetime | None = None,
    ) -> ScanResult:
        """Find opportunities in prep's pairs with these quotes."""
        pairs, markets = prep.pairs, prep.markets
        skipped: dict[str, int] = {}
        for venue in self.venues:
            if getattr(venue, "skipped_batches", 0):
                skipped[venue.name] = venue.skipped_batches  # type: ignore[attr-defined]
        if self._anchor is not None:
            pairs = self._anchor_pairs(pairs, getattr(self._anchor, "matched", {}))  # fresh
            markets = list({id(m): m for p in pairs for m in p}.values())
        games = {(a.event.home, a.event.away, a.event.starts_at) for a, _ in pairs}
        by_rules = {
            (a.event.home, a.event.away, a.event.starts_at) for a, _ in pair_markets(markets)
        }
        s = self.settings
        found = scan(
            markets,
            quotes,
            min_size=s.min_size,
            min_odds=s.min_odds,
            max_odds=s.max_odds,
            known=self.book,
        )
        found = flag_stale(found, pairs, quotes)
        return ScanResult(
            ts=ts or prep.now,
            market_counts=prep.counts,
            paired_markets=len(pairs),
            paired_games=len(games),
            learned_games=len(games - by_rules),
            opportunities=found,
            ai=self._ai if prep.refreshed else None,
            skipped_batches=skipped,
            hot_only=hot_only,
            seconds=seconds or {},
        )

    async def run_once(self, hot_only: bool = False) -> ScanResult:
        """One scan. hot_only: just the games kicking off within settings.hot_window."""
        prep = await self.prepare(hot_only)
        seconds: dict[str, float] = {}

        async def prices(venue: Venue) -> list[Quote]:
            ids = self.ids_for(venue.name, prep.pairs)
            started = time.monotonic()
            quotes = await venue.get_quotes(ids) if ids else []
            seconds[venue.name] = time.monotonic() - started
            return quotes

        # all venues at the same time: faster, and the legs' prices are closer in time
        results = await asyncio.gather(*(prices(v) for v in self.venues))
        quotes = [q for batch in results for q in batch]
        return self.finish(prep, quotes, hot_only, seconds)
