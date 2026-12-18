"""How a fixed bankroll would have coped with the arbs we logged.

Money on an arb is tied up from when we would have placed it until the game settles.
Arbs are taken in time order; each gets at most what is free at that moment.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

SETTLES_AFTER = timedelta(hours=3)  # kick-off to settlement, roughly, for any sport


@dataclass(frozen=True)
class Arb:
    seen: datetime
    starts_at: datetime
    pounds: float  # profit at full size
    tied_up: float  # money needed at full size


@dataclass(frozen=True)
class Taken:
    arb: Arb
    staked: float
    pounds: float  # profit at the size actually taken


def simulate(arbs: list[Arb], bankroll: float = 0) -> tuple[list[Taken], float]:
    """(each arb at the size the bankroll allowed, peak money tied up at once).

    bankroll 0 means unlimited.
    """
    open_: list[tuple[datetime, float]] = []  # (settles at, staked)
    taken: list[Taken] = []
    peak = 0.0
    for arb in sorted(arbs, key=lambda a: a.seen):
        open_ = [(end, s) for end, s in open_ if end > arb.seen]
        in_use = sum(s for _, s in open_)
        size = arb.tied_up
        if bankroll > 0:
            size = max(0.0, min(size, bankroll - in_use))
        share = size / arb.tied_up if arb.tied_up else 0.0
        taken.append(Taken(arb, size, arb.pounds * share))
        if size > 0:
            open_.append((arb.starts_at + SETTLES_AFTER, size))
            peak = max(peak, in_use + size)
    return taken, peak
