from decimal import Decimal as D

from parity.core.arb import BackLeg, back_back, back_lay, effective_back_odds


def test_effective_odds_with_commission():
    assert effective_back_odds(D("3.0"), D("0.02")) == D("2.96")


def test_back_back_finds_arb():
    legs = [
        BackLeg("betfair", "home", D("2.2"), D("0")),
        BackLeg("smarkets", "draw", D("4.0"), D("0")),
        BackLeg("matchbook", "away", D("4.5"), D("0")),
    ]
    arb = back_back(legs)
    assert arb is not None
    assert arb.profit_pct > 0
    assert abs(sum(arb.stakes) - 1) < D("1e-20")


def test_back_back_rejects_overround():
    legs = [
        BackLeg("a", "home", D("1.9"), D("0")),
        BackLeg("b", "away", D("1.9"), D("0")),
    ]
    assert back_back(legs) is None


def test_commission_can_kill_arb():
    legs = [
        BackLeg("a", "home", D("2.02"), D("0")),
        BackLeg("b", "away", D("2.02"), D("0")),
    ]
    assert back_back(legs) is not None
    legs_comm = [BackLeg(x.venue, x.selection, x.odds, D("0.05")) for x in legs]
    assert back_back(legs_comm) is None


def test_back_lay_profit_equal_both_ways():
    back_odds, lay_odds, cb, cl = D("3.2"), D("3.0"), D("0.02"), D("0.02")
    arb = back_lay(back_odds, cb, lay_odds, cl, back_stake=D("100"))
    assert arb is not None
    win = D("100") * (back_odds - 1) * (1 - cb) - arb.lay_stake * (lay_odds - 1)
    lose = arb.lay_stake * (1 - cl) - D("100")
    assert abs(win - lose) < D("1e-20")
    assert abs(win - arb.profit) < D("1e-20")


def test_back_lay_none_when_lay_higher():
    assert back_lay(D("3.0"), D("0.02"), D("3.1"), D("0.02")) is None
