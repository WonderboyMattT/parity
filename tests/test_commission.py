from datetime import UTC, datetime
from decimal import Decimal as D

from parity.commission import betfair_rate
from parity.venues.betfair import BetfairAdapter


def test_switches_to_two_percent_at_uk_midnight() -> None:
    assert betfair_rate(datetime(2026, 12, 31, 23, 59, tzinfo=UTC)) == D("0.06")
    assert betfair_rate(datetime(2027, 1, 1, 0, 0, tzinfo=UTC)) == D("0.02")  # GMT = UTC


def test_adapter_follows_schedule_unless_overridden() -> None:
    adapter = BetfairAdapter.__new__(BetfairAdapter)
    adapter.commission = None
    assert adapter.commission == betfair_rate()
    adapter.commission = D("0.05")
    assert adapter.commission == D("0.05")
