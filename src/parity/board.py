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
class Tier:
    """Markets kicking off within `within` are repriced every `every` seconds.

    cap: at most this many markets (soonest first) get this rate; the rest drop to the
    next tier, so a busy evening can't push a venue over its request limits.
    """

    within: timedelta
    every: float
    cap: int


@dataclass(frozen=True)
class Pace:
    """Fast tiers for games about to start; everything else in slices, one full pass at
    most every full_every seconds (0 = continuously)."""

    tiers: tuple[Tier, ...]
    full_every: float
    slice_size: int = 200  # markets per request round in the slow pass


# Football line-ups come out about an hour before kick-off and prices jump then, so the
# fast band starts at 75 minutes out.
FAST, H2 = timedelta(minutes=75), timedelta(hours=2)
# Quiet through the day, busy near kick-off. Smarkets rate-limits (5 s near kick-off
# alongside nonstop full passes drew ~18 "slow down" replies every 5 minutes) and
# Matchbook bills requests, so far-off games get one pass every 5 minutes there.
PACES = {
    "betfair": Pace((Tier(FAST, 3, 120), Tier(H2, 10, 400)), full_every=60),
    "smarkets": Pace((Tier(FAST, 5, 100), Tier(H2, 20, 300)), full_every=300, slice_size=100),
    "matchbook": Pace((Tier(FAST, 6, 150), Tier(H2, 30, 600)), full_every=300),
}
DEFAULT_PACE = Pace((Tier(FAST, 10, 100), Tier(H2, 30, 400)), full_every=120)


@dataclass
class Plan:
    """What to price: refreshed every so often from Scanner.prepare."""

    prep: Prepared | None = None
    ids: dict[str, list[str]] = field(default_factory=dict)  # venue -> all ids
    tiers: dict[str, list[list[str]]] = field(default_factory=dict)  # venue -> ids per tier

    @property
    def hot(self) -> dict[str, list[str]]:
        """The fastest tier's markets, per venue."""
        return {v: t[0] if t else [] for v, t in self.tiers.items()}

    def set(self, scanner: Scanner, prep: Prepared, paces: dict[str, Pace] | None = None) -> None:
        paces = PACES if paces is None else paces
        starts = {(m.venue, m.venue_market_id): m.event.starts_at for p in prep.pairs for m in p}
        self.prep = prep
        for v in scanner.venues:
            ids = scanner.ids_for(v.name, prep.pairs)  # soonest kick-off first
            self.ids[v.name] = ids
            pace = paces.get(v.name, DEFAULT_PACE)
            rest = list(ids)
            tiers = []
            for tier in pace.tiers:
                soon = [i for i in rest if starts[(v.name, i)] <= prep.now + tier.within]
                taken = soon[: tier.cap]
                tiers.append(taken)
                chosen = set(taken)
                rest = [i for i in rest if i not in chosen]
            self.tiers[v.name] = tiers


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
    """Price one venue forever: each tier at its own rate, nearest kick-offs first, and
    everything else in slices, one full pass at most every full_every seconds."""
    last = [float("-inf")] * len(pace.tiers)
    last_full = float("-inf")
    cursor = 0
    pass_started = time.monotonic()
    while True:
        tiers = plan.tiers.get(venue.name, [])
        fast = {i for t in tiers for i in t}
        rest = [i for i in plan.ids.get(venue.name, []) if i not in fast]
        try:
            for n, tier in enumerate(pace.tiers):
                ids = tiers[n] if n < len(tiers) else []
                if not ids or time.monotonic() - last[n] < tier.every:
                    continue
                board.update(venue.name, ids, await venue.get_quotes(ids))
                done = time.monotonic()
                if n == 0 and last[n] != float("-inf"):
                    stats.worst_hot_gap = max(stats.worst_hot_gap, done - last[n])
                last[n] = done
                break  # back to the top: the fastest tier comes first again
            else:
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
