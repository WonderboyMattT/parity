from decimal import Decimal as D

from parity.core.sizing import max_stake, outlay


def test_back_back_limited_by_smaller_share() -> None:
    legs = [
        {"side": "back", "odds": "2.0", "size": "100"},
        {"side": "back", "odds": "2.0", "size": "30"},
    ]
    # equal odds: stakes split 50/50, so the £30 leg caps the total at £60
    assert max_stake("back_back", legs) == D("60.00")


def test_back_lay_limited_by_lay_liquidity() -> None:
    legs = [
        {"side": "back", "odds": "2.0", "size": "100"},
        {"side": "lay", "odds": "1.9", "size": "50"},
    ]
    # lay stake is about back stake x 2.0 / 1.9, so £50 of lay covers about £47.50 of back
    assert max_stake("back_lay", legs) == D("47.50")


def test_back_lay_limited_by_back_size() -> None:
    legs = [
        {"side": "back", "odds": "2.0", "size": "20"},
        {"side": "lay", "odds": "1.9", "size": "500"},
    ]
    assert max_stake("back_lay", legs) == D("20.00")


def test_missing_size_means_zero() -> None:
    legs = [
        {"side": "back", "odds": "2.0", "size": "None"},
        {"side": "back", "odds": "2.1", "size": "9"},
    ]
    assert max_stake("back_back", legs) == D("0.00")


def test_outlay_back_back_is_total_stake() -> None:
    legs = [
        {"side": "back", "odds": "2.0", "size": "100"},
        {"side": "back", "odds": "2.0", "size": "30"},
    ]
    assert outlay("back_back", legs, D("60")) == D("60.00")


def test_outlay_back_lay_adds_lay_liability() -> None:
    legs = [
        {"side": "back", "odds": "3.25", "size": "444"},
        {"side": "lay", "odds": "3.15", "size": "24"},
    ]
    # back £23.44; lay stake about 23.44 x 3.25 / 3.15 = £24.18, liability x 2.15 = £51.99
    assert outlay("back_lay", legs, D("23.44")) == D("75.44")
