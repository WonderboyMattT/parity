from decimal import Decimal as D

from parity.core.depth import back_back_depth, back_lay_depth

Z = D(0)


def test_back_back_single_level_matches_simple_sizing() -> None:
    # equal odds 2.1 / 2.1, no commission: stakes split 50/50, the £30 leg caps total at £60
    d = back_back_depth([(D("2.1"), D("100"))], Z, [(D("2.1"), D("30"))], Z)
    assert d.outlay.quantize(D("0.01")) == D("60.00")
    assert d.profit.quantize(D("0.01")) == D("3.00")  # 60 x (2.1/2 - 1)


def test_back_back_uses_deeper_levels_while_still_profitable() -> None:
    a = [(D("2.1"), D("100")), (D("2.06"), D("100")), (D("1.9"), D("500"))]
    b = [(D("2.1"), D("30")), (D("2.05"), D("40"))]
    top = back_back_depth(a[:1], Z, b[:1], Z)
    deep = back_back_depth(a, Z, b, Z)
    assert deep.outlay > top.outlay
    assert deep.profit > top.profit
    # 1.9 against anything here is not an arb, so it is never used
    assert deep.outlay < D("300")


def test_back_back_no_arb_is_zero() -> None:
    d = back_back_depth([(D("1.9"), D("100"))], Z, [(D("1.9"), D("100"))], Z)
    assert (d.outlay, d.profit) == (Z, Z)


def test_back_lay_single_level() -> None:
    # back 3.25 / lay 3.15 at 2% each, lay side has £24: the Bologna example
    d = back_lay_depth([(D("3.25"), D("444"))], D("0.02"), [(D("3.15"), D("24"))], D("0.02"))
    assert D("74") < d.outlay < D("76")
    assert D("0.07") < d.profit < D("0.10")


def test_back_lay_deeper_lay_levels_add_size() -> None:
    back = [(D("3.25"), D("444"))]
    # lay ladder: lowest odds first; 3.15 is still profitable against 3.25, 3.4 is not
    lay = [(D("3.1"), D("24")), (D("3.15"), D("50")), (D("3.4"), D("500"))]
    top = back_lay_depth(back, D("0.02"), lay[:1], D("0.02"))
    deep = back_lay_depth(back, D("0.02"), lay, D("0.02"))
    assert deep.profit > top.profit
    assert deep.outlay > top.outlay
    assert deep.outlay < D("300")  # the unprofitable 3.4 level is never used


def test_empty_ladder_is_zero() -> None:
    assert back_lay_depth([], Z, [(D("2"), D("10"))], Z).outlay == Z
