"""Price board: each venue's worker keeps its latest quotes here, at its own pace.

A slow venue only slows itself. The checker reads whatever is fresh and pairs it up.
Read-only: nothing here places bets.
"""

import asyncio
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from parity.core.models import Quote
from parity.runner import Prepared, Scanner, Venue

Key = tuple[str, str, str]  # venue, market id, selection


class PriceBoard:
    def __init__(self) -> None:
        self._quotes: dict[Key, Quote] = {}

    def update(self, venue: str, requested: list[str], quotes: list[Quote]) -> None:
        """Replace the quotes for the requested markets.

        A market that was asked for but came back without prices (suspended, in play,
        closed) loses its old quotes rather than keeping a stale price on the board.
        """
        asked = set(requested)
        for key in [k for k in self._quotes if k[0] == venue and k[1] in asked]:
            del self._quotes[key]
        for q in quotes:
            self._quotes[(q.venue, q.venue_market_id, q.selection)] = q

    def get(self, key: Key) -> Quote | None:
        return self._quotes.get(key)

    def fresh(self, max_age: timedelta, now: datetime | None = None) -> list[Quote]:
        cutoff = (now or datetime.now(UTC)) - max_age
        return [q for q in self._quotes.values() if q.ts >= cutoff]


@dataclass(frozen=True)
class Pace:
    """How often a venue's worker prices games near kick-off, and everything else.

    full_every 0 means go round the full list continuously.
    """

    hot_every: float
    full_every: float
    slice_size: int = 200  # markets per request round before near-kick-off games again


# Matchbook bills every request, so it goes slower. Smarkets rate-limits: going round
# nonstop got "slow down" replies ~18 times every 5 minutes, which stalled near-kick-off
# refreshes for 45-65s, so it now rests between full passes.
PACES = {
    "betfair": Pace(hot_every=5, full_every=30),
    "smarkets": Pace(hot_every=10, full_every=90, slice_size=100),
    "matchbook": Pace(hot_every=15, full_every=120),
}
DEFAULT_PACE = Pace(hot_every=10, full_every=60)


@dataclass
class Plan:
    """What to price: refreshed every so often from Scanner.prepare."""

    prep: Prepared | None = None
    ids: dict[str, list[str]] = field(default_factory=dict)  # venue -> all ids
    hot: dict[str, list[str]] = field(default_factory=dict)  # venue -> near kick-off ids

    def set(self, scanner: Scanner, prep: Prepared) -> None:
        soon = prep.now + scanner.settings.hot_window
        hot_pairs = [(a, b) for a, b in prep.pairs if a.event.starts_at <= soon]
        self.prep = prep
        for v in scanner.venues:
            self.ids[v.name] = scanner.ids_for(v.name, prep.pairs)
            self.hot[v.name] = scanner.ids_for(v.name, hot_pairs)


@dataclass
class WorkerStats:
    rounds: int = 0
    seconds: float = 0.0  # time spent in the last full pass
    errors: int = 0
    last_error: str = ""
    worst_hot_gap: float = 0.0  # longest wait between near-kick-off refreshes (reset by caller)


async def venue_worker(
    venue: Venue,
    plan: Plan,
    board: PriceBoard,
    stats: WorkerStats,
    pace: Pace,
    idle: float = 0.5,
) -> None:
    """Price one venue forever: near-kick-off games every hot_every seconds, the rest in
    slices, going round the full list at most every full_every seconds."""
    last_hot = last_full = float("-inf")
    cursor = 0
    pass_started = time.monotonic()
    while True:
        now = time.monotonic()
        hot = plan.hot.get(venue.name, [])
        hot_set = set(hot)
        rest = [i for i in plan.ids.get(venue.name, []) if i not in hot_set]
        try:
            if hot and now - last_hot >= pace.hot_every:
                board.update(venue.name, hot, await venue.get_quotes(hot))
                done = time.monotonic()
                if last_hot != float("-inf"):
                    stats.worst_hot_gap = max(stats.worst_hot_gap, done - last_hot)
                last_hot = done
            if rest and time.monotonic() - last_full >= pace.full_every:
                if cursor >= len(rest):
                    cursor = 0
                chunk = rest[cursor : cursor + pace.slice_size]
                board.update(venue.name, chunk, await venue.get_quotes(chunk))
                cursor += len(chunk)
                if cursor >= len(rest):  # finished a pass over everything
                    stats.rounds += 1
                    stats.seconds = time.monotonic() - pass_started
                    pass_started = time.monotonic()
                    last_full = time.monotonic()
                    cursor = 0
        except Exception as exc:  # keep going through network blips
            stats.errors += 1
            stats.last_error = f"{type(exc).__name__}: {str(exc)[:120]}"
            await asyncio.sleep(5)
        await asyncio.sleep(idle)
