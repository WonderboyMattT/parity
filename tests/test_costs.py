from datetime import UTC, datetime
from pathlib import Path

from parity.costs import monthly_cost, projected_month
from parity.store import Store


def test_free_under_a_million_then_per_full_million() -> None:
    assert monthly_cost(37_516) == 0
    assert monthly_cost(999_999) == 0
    assert monthly_cost(1_000_000) == 100
    assert monthly_cost(1_500_000) == 100
    assert monthly_cost(2_000_000) == 200


def test_projection_scales_to_the_whole_month() -> None:
    now = datetime(2026, 12, 16, tzinfo=UTC)  # 15 of 31 days gone
    assert round(projected_month(15_000, now)) == 31_000


def test_requests_this_month(tmp_path: Path) -> None:
    s = Store(tmp_path / "p.db")
    s.record_requests("matchbook", 10, datetime(2026, 11, 30, tzinfo=UTC))
    s.record_requests("matchbook", 5, datetime(2026, 12, 2, tzinfo=UTC))
    s.record_requests("matchbook", 7, datetime(2026, 12, 3, tzinfo=UTC))
    assert s.requests_this_month("matchbook", datetime(2026, 12, 4, tzinfo=UTC)) == 12
