"""One scan cycle across venues, reusable by scripts/scan.py and scripts/watch.py.

Market lists change slowly, so they are refreshed every few minutes; prices are
fetched on every run. Read-only: nothing here places bets.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Protocol

from parity.core.ai_match import Matcher, ResolveStats, resolve_unpaired
from parity.core.models import Quote, VenueMarket
from parity.core.names import NameBook
from parity.core.scanner import Opportunity, pair_markets, scan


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

    async def refresh_markets(self) -> None:
        markets: list[VenueMarket] = []
        for venue in self.venues:
            markets.extend(await venue.list_markets())
        self.markets = markets
        self.markets_fetched_at = datetime.now(UTC)
        self._ai, self.ai_error = None, None
        if self.matcher is not None:
            try:
                self._ai = resolve_unpaired(markets, self.book, self.matcher)
            except Exception as exc:  # no key / network: carry on with rules only
                self.ai_error = f"{type(exc).__name__}: {exc}"

    async def run_once(self) -> ScanResult:
        now = datetime.now(UTC)
        refreshed = now - self.markets_fetched_at >= self.settings.refresh_markets_every
        if refreshed:
            await self.refresh_markets()
        markets = [m for m in self.markets if m.event.starts_at > now]

        pairs = pair_markets(markets, self.book)
        games = {(a.event.home, a.event.away, a.event.starts_at) for a, _ in pairs}
        by_rules = {
            (a.event.home, a.event.away, a.event.starts_at) for a, _ in pair_markets(markets)
        }

        quotes: list[Quote] = []
        skipped: dict[str, int] = {}
        for venue in self.venues:
            ids = sorted({m.venue_market_id for p in pairs for m in p if m.venue == venue.name})
            if ids:
                quotes.extend(await venue.get_quotes(ids))
            if getattr(venue, "skipped_batches", 0):
                skipped[venue.name] = venue.skipped_batches  # type: ignore[attr-defined]

        s = self.settings
        found = scan(
            markets,
            quotes,
            min_size=s.min_size,
            min_odds=s.min_odds,
            max_odds=s.max_odds,
            known=self.book,
        )
        counts: dict[str, int] = {}
        for m in markets:
            counts[m.venue] = counts.get(m.venue, 0) + 1
        return ScanResult(
            ts=now,
            market_counts=counts,
            paired_markets=len(pairs),
            paired_games=len(games),
            learned_games=len(games - by_rules),
            opportunities=found,
            ai=self._ai if refreshed else None,
            skipped_batches=skipped,
        )
