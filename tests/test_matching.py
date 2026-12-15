from datetime import UTC, datetime, timedelta

from parity.core.matching import normalise_team, same_event
from parity.core.models import Event


def test_normalise_team():
    assert normalise_team("Brighton & Hove Albion FC") == "brighton and hove albion"
    assert normalise_team("AFC Bournemouth") == "bournemouth"


def test_same_event_within_tolerance():
    t = datetime(2026, 12, 20, 15, tzinfo=UTC)
    a = Event(sport="football", home="Arsenal FC", away="Chelsea", starts_at=t)
    b = Event(
        sport="football", home="Arsenal", away="Chelsea FC", starts_at=t + timedelta(minutes=5)
    )
    assert same_event(a, b)
