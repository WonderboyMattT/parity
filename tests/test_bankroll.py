from datetime import UTC, datetime, timedelta

from parity.bankroll import Arb, simulate

T = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)


def arb(seen_min: int, ko_min: int, pounds: float, tied_up: float) -> Arb:
    return Arb(T + timedelta(minutes=seen_min), T + timedelta(minutes=ko_min), pounds, tied_up)


def test_unlimited_peak_counts_overlapping_arbs() -> None:
    taken, peak = simulate([arb(0, 60, 2, 1000), arb(30, 90, 1, 500)])
    assert [t.staked for t in taken] == [1000, 500]
    assert peak == 1500


def test_money_frees_up_after_settlement() -> None:
    # first game settles 3 hours after a 60-minute kick-off, before the second arb is seen
    taken, peak = simulate([arb(0, 60, 2, 1000), arb(300, 360, 1, 1000)], bankroll=1000)
    assert [t.staked for t in taken] == [1000, 1000]
    assert peak == 1000


def test_bankroll_limits_and_scales_profit() -> None:
    taken, peak = simulate([arb(0, 60, 2, 800), arb(10, 60, 4, 1000)], bankroll=1000)
    assert taken[1].staked == 200 and taken[1].pounds == 0.8
    assert peak == 1000
