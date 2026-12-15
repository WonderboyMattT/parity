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


def _ev(home: str, away: str, minutes: int = 0) -> Event:
    t = datetime(2026, 12, 20, 19, 45, tzinfo=UTC) + timedelta(minutes=minutes)
    return Event(sport="football", home=home, away=away, starts_at=t)


def test_utd_and_united_match() -> None:
    assert same_event(_ev("Doncaster", "Oxford Utd"), _ev("Doncaster Rovers", "Oxford United FC"))


def test_short_name_matches_longer_name_same_kickoff() -> None:
    assert same_event(_ev("Man City", "Bradford"), _ev("Manchester City", "Bradford City"))


def test_youth_and_women_teams_never_match_seniors() -> None:
    assert not same_event(
        _ev("Fleetwood", "Sheffield Utd"), _ev("Fleetwood U21", "Sheffield United U21")
    )
    assert not same_event(_ev("Arsenal", "Chelsea"), _ev("Arsenal Women", "Chelsea Women"))


def test_different_teams_do_not_match() -> None:
    assert not same_event(_ev("Bologna", "Palermo"), _ev("Bologna", "Parma"))
    assert not same_event(_ev("Manchester City", "Bradford"), _ev("Manchester United", "Bradford"))


def test_women_marker_variants_match() -> None:
    assert same_event(
        _ev("Inter Milan (W)", "Arsenal (W)"), _ev("Inter Milan Women", "Arsenal (W)")
    )
    assert same_event(_ev("Lyon (W)", "BK Hacken (W)"), _ev("Lyon (W)", "BK Häcken Women"))
    assert not same_event(_ev("Lyon (W)", "Arsenal (W)"), _ev("Lyon", "Arsenal"))


def test_bare_age_number_means_youth_team() -> None:
    assert same_event(
        _ev("Aston Villa U21", "Borussia Dortmund U21"),
        _ev("Aston Villa U21", "Borussia Dortmund 21"),
    )
