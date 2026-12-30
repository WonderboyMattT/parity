"""Matchbook's data charge.

Matchbook support (Dec 2026): "Anything under 1 million is not charged", and
https://developers.matchbook.com/docs/pricing says each set of 1 million GET requests in a
calendar month costs £100. Our reading, not confirmed by Matchbook: £100 for each *full*
million, so 1.5 million in a month costs £100 and 2 million costs £200.
"""

import calendar
from datetime import datetime

PER_MILLION = 100.0  # GBP
FREE_BELOW = 1_000_000
WARN_AT = 0.8  # warn when a month is heading past 80% of the free allowance


def monthly_cost(gets: float) -> float:
    return PER_MILLION * int(gets // FREE_BELOW)


def projected_month(so_far: int, now: datetime) -> float:
    """This month's GETs at the rate so far."""
    days = calendar.monthrange(now.year, now.month)[1]
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    elapsed = (now - start).total_seconds()
    if elapsed < 86400:
        return float(so_far)  # too early in the month to project fairly
    return so_far * days * 86400 / elapsed
