"""Arbitrage maths. All odds are decimal; commission is a fraction of net winnings."""

from dataclasses import dataclass
from decimal import Decimal

ONE = Decimal(1)


def effective_back_odds(odds: Decimal, commission: Decimal) -> Decimal:
    """Decimal odds after commission is taken from the winnings."""
    return ONE + (odds - ONE) * (ONE - commission)


@dataclass(frozen=True)
class BackLeg:
    venue: str
    selection: str
    odds: Decimal
    commission: Decimal


@dataclass(frozen=True)
class BackBackArb:
    legs: tuple[BackLeg, ...]
    stakes: tuple[Decimal, ...]  # per unit of total outlay
    profit_pct: Decimal


def back_back(legs: list[BackLeg]) -> BackBackArb | None:
    """Back every outcome of a mutually exclusive, exhaustive market.

    Returns the arb if the implied book is under 100% after commission.
    """
    eff = [effective_back_odds(leg.odds, leg.commission) for leg in legs]
    book = sum((ONE / o for o in eff), Decimal(0))
    if book >= ONE:
        return None
    stakes = tuple((ONE / o) / book for o in eff)
    profit_pct = (ONE / book - ONE) * 100
    return BackBackArb(legs=tuple(legs), stakes=stakes, profit_pct=profit_pct)


@dataclass(frozen=True)
class BackLayArb:
    back_stake: Decimal
    lay_stake: Decimal
    liability: Decimal
    profit: Decimal
    profit_pct: Decimal


def back_lay(
    back_odds: Decimal,
    back_commission: Decimal,
    lay_odds: Decimal,
    lay_commission: Decimal,
    back_stake: Decimal = ONE,
) -> BackLayArb | None:
    """Back a selection on one venue and lay it on another, equalising profit.

    Profit is the same whether the selection wins or loses. Returns None if not positive.
    """
    b_eff = effective_back_odds(back_odds, back_commission)
    lay_stake = back_stake * b_eff / (lay_odds - lay_commission)
    profit = lay_stake * (ONE - lay_commission) - back_stake
    if profit <= 0:
        return None
    liability = lay_stake * (lay_odds - ONE)
    outlay = back_stake + liability
    return BackLayArb(
        back_stake=back_stake,
        lay_stake=lay_stake,
        liability=liability,
        profit=profit,
        profit_pct=profit / outlay * 100,
    )


def back_back_margin(legs: list[tuple[Decimal, Decimal]]) -> Decimal:
    """Profit % of backing every outcome, as (odds, commission) pairs. Negative = no arb."""
    book = sum((ONE / effective_back_odds(o, c) for o, c in legs), Decimal(0))
    return (ONE / book - ONE) * 100


def back_lay_margin(
    back_odds: Decimal, back_commission: Decimal, lay_odds: Decimal, lay_commission: Decimal
) -> Decimal:
    """Profit % of outlay for an equalised back/lay. Negative = no arb."""
    b_eff = effective_back_odds(back_odds, back_commission)
    lay_stake = b_eff / (lay_odds - lay_commission)
    profit = lay_stake * (ONE - lay_commission) - ONE
    outlay = ONE + lay_stake * (lay_odds - ONE)
    return profit / outlay * 100
