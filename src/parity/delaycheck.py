"""Was a gap with a Betfair leg real? Checked later from the delayed key itself.

The delayed Betfair key serves prices that are 1 to 180 seconds old, and the lag varies.
So a Betfair price fetched at time s shows the live Betfair book at some moment in
[s - 180, s] - we don't know exactly when. If the other venue's live price did not move
at all during that window, then at that moment both prices really were what we see, and
we can tell whether the gap was there.

Taking only Betfair prices fetched at least 180 seconds after the alert, that moment is
always after the alert. So:
  real      - at some moment after the alert the gap was really there, at this size
  not seen  - every decidable moment shows no gap (it may still have flashed briefly)
  unclear   - the other venue moved too much to tell, or the market closed
Uses prices the price board already has: no extra requests.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from parity.core.arb import back_back_margin, back_lay_margin

MAX_DELAY = timedelta(seconds=180)  # Betfair: delayed key prices are 1-180 s old
TRACK_FOR = timedelta(seconds=420)  # long enough for several decidable Betfair prices
SAMPLE_EVERY = 10.0  # seconds
COVER_SLACK = timedelta(seconds=15)  # other-venue samples must start this close to the window


@dataclass(frozen=True)
class Sample:
    betfair_ts: datetime | None  # when the Betfair price was fetched
    betfair_odds: Decimal | None
    other_ts: datetime | None
    other_odds: Decimal | None


@dataclass(frozen=True)
class Verdict:
    verdict: str  # "real" / "not seen" / "unclear"
    pct: Decimal | None  # best real profit %, if real
    decidable: int  # how many Betfair prices could be judged


def margin(
    kind: str,
    betfair_first: bool,
    bf: tuple[Decimal, Decimal],
    other: tuple[Decimal, Decimal],
) -> Decimal:
    """Profit % for the two legs; legs are (odds, commission), back leg first."""
    first, second = (bf, other) if betfair_first else (other, bf)
    if kind == "back_back":
        return back_back_margin([first, second])
    return back_lay_margin(first[0], first[1], second[0], second[1])


def judge(
    found_at: datetime,
    samples: list[Sample],
    kind: str,
    betfair_first: bool,
    bf_commission: Decimal,
    other_commission: Decimal,
) -> Verdict:
    best: Decimal | None = None
    decidable = 0
    seen: set[datetime] = set()
    for s in samples:
        if s.betfair_ts is None or s.betfair_odds is None or s.betfair_ts in seen:
            continue
        seen.add(s.betfair_ts)
        if s.betfair_ts - found_at < MAX_DELAY:
            continue  # the live moment it shows might be before the alert
        start = s.betfair_ts - MAX_DELAY
        window = [
            x for x in samples if x.other_ts is not None and start <= x.other_ts <= s.betfair_ts
        ]
        others = {x.other_odds for x in window}
        if not window or None in others or len(others) != 1:
            continue  # the other venue moved or went away: can't tell
        if min(x.other_ts for x in window if x.other_ts) > start + COVER_SLACK:
            continue  # not watched for the whole window
        other = others.pop()
        assert other is not None
        decidable += 1
        pct = margin(
            kind, betfair_first, (s.betfair_odds, bf_commission), (other, other_commission)
        )
        if pct > 0 and (best is None or pct > best):
            best = pct
    if best is not None:
        return Verdict("real", best, decidable)
    return Verdict("not seen" if decidable else "unclear", None, decidable)
