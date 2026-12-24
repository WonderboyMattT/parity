from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

from parity.delaycheck import Sample, judge

T = datetime(2026, 12, 24, 12, tzinfo=UTC)


def at(s: int) -> datetime:
    return T + timedelta(seconds=s)


def samples(bf: list[str | None], other: list[str | None], step: int = 10) -> list[Sample]:
    return [
        Sample(at(i * step), None if b is None else D(b), at(i * step), None if o is None else D(o))
        for i, (b, o) in enumerate(zip(bf, other, strict=True))
    ]


# back over on Betfair at 2.20, back under elsewhere at 1.95: an arb at 6% / 2%
ARGS = ("back_back", True, D("0.06"), D("0.02"))


def test_gap_still_there_after_the_max_delay_is_real() -> None:
    v = judge(T, samples(["2.20"] * 40, ["1.95"] * 40), *ARGS)
    assert v.verdict == "real" and v.pct is not None and v.pct > 0
    assert v.decidable > 0


def test_betfair_price_catches_up_means_not_seen() -> None:
    bf = ["2.20"] * 18 + ["1.90"] * 22  # delayed price corrects itself
    v = judge(T, samples(bf, ["1.95"] * 40), *ARGS)
    assert v.verdict == "not seen" and v.pct is None


def test_prices_before_the_max_delay_never_count() -> None:
    # only 17 samples (170 s): nothing fetched 180 s after the alert, so no verdict
    v = judge(T, samples(["2.20"] * 17, ["1.95"] * 17), *ARGS)
    assert v.verdict == "unclear" and v.decidable == 0


def test_other_venue_moving_makes_it_unclear() -> None:
    other = ["1.95", "1.90"] * 20
    v = judge(T, samples(["2.20"] * 40, other), *ARGS)
    assert v.verdict == "unclear"


def test_back_lay_with_betfair_as_the_lay() -> None:
    # back over at 2.30 elsewhere, lay over on Betfair at 2.10
    v = judge(T, samples(["2.10"] * 40, ["2.30"] * 40), "back_lay", False, D("0.06"), D("0.02"))
    assert v.verdict == "real"
