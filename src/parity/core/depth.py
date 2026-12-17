"""How much an arb is really worth, walking down each order book while it stays profitable.

A ladder is a list of (decimal odds, size) levels, best first. Sizes are in GBP stake: what
can be backed on a back ladder, and the backer's stake we can lay against on a lay ladder.
"""

from dataclasses import dataclass
from decimal import Decimal

from parity.core.arb import effective_back_odds

Level = tuple[Decimal, Decimal]
ZERO = Decimal(0)
ONE = Decimal(1)
DUST = Decimal("0.01")  # GBP; smaller leftovers count as used up


@dataclass(frozen=True)
class Depth:
    outlay: Decimal  # money tied up across all legs (stakes plus lay liability)
    profit: Decimal  # guaranteed profit after commission


def back_back_depth(a: list[Level], ca: Decimal, b: list[Level], cb: Decimal) -> Depth:
    """Back both sides of a two-way market, level by level, while the book is under 100%."""
    i = j = 0
    left_a = a[0][1] if a else ZERO
    left_b = b[0][1] if b else ZERO
    outlay = profit = ZERO
    while i < len(a) and j < len(b):
        ea, eb = effective_back_odds(a[i][0], ca), effective_back_odds(b[j][0], cb)
        book = ONE / ea + ONE / eb
        if book >= ONE:
            break
        share_a, share_b = (ONE / ea) / book, (ONE / eb) / book  # stake per £1 of total
        total = min(left_a / share_a, left_b / share_b)
        outlay += total
        profit += total * (ONE / book - ONE)
        left_a -= total * share_a
        left_b -= total * share_b
        if left_a < DUST:
            i += 1
            left_a = a[i][1] if i < len(a) else ZERO
        if left_b < DUST:
            j += 1
            left_b = b[j][1] if j < len(b) else ZERO
    return Depth(outlay, profit)


def back_lay_depth(back: list[Level], cb: Decimal, lay: list[Level], cl: Decimal) -> Depth:
    """Back on one venue and lay on another, level by level, while profit stays positive."""
    i = j = 0
    left_back = back[0][1] if back else ZERO
    left_lay = lay[0][1] if lay else ZERO
    outlay = profit = ZERO
    while i < len(back) and j < len(lay):
        b_eff = effective_back_odds(back[i][0], cb)
        lay_odds = lay[j][0]
        lay_per_back = b_eff / (lay_odds - cl)  # lay stake per £1 backed, equalising profit
        profit_per_back = lay_per_back * (ONE - cl) - ONE
        if profit_per_back <= 0:
            break
        stake = min(left_back, left_lay / lay_per_back)
        outlay += stake + stake * lay_per_back * (lay_odds - ONE)
        profit += stake * profit_per_back
        left_back -= stake
        left_lay -= stake * lay_per_back
        if left_back < DUST:
            i += 1
            left_back = back[i][1] if i < len(back) else ZERO
        if left_lay < DUST:
            j += 1
            left_lay = lay[j][1] if j < len(lay) else ZERO
    return Depth(outlay, profit)
