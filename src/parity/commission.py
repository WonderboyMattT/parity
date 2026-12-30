"""Betfair commission over time, so nothing needs editing at midnight.

Matt's Market Base Rate is 6% until his move to the 2% Basic plan on 1 January 2027 (UK
time). BETFAIR_COMMISSION in .env, if set, overrides this schedule (live.py says so).
"""

from datetime import UTC, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

UK = ZoneInfo("Europe/London")
BEFORE = Decimal("0.06")
SCHEDULE = ((datetime(2027, 1, 1, tzinfo=UK), Decimal("0.02")),)  # (from, rate)
NEW_RATE = SCHEDULE[-1][1]


def betfair_rate(now: datetime | None = None) -> Decimal:
    now = now or datetime.now(UTC)
    rate = BEFORE
    for start, value in SCHEDULE:
        if now >= start:
            rate = value
    return rate
