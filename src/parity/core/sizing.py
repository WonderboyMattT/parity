"""Rough upper bound on how much money an opportunity could take, from the sizes on offer.

Ignores commission (a small effect on stake split); good enough for "what was it worth" reports.
"""

from decimal import ROUND_DOWN, Decimal, InvalidOperation
from typing import Any

CENT = Decimal("0.01")


def _num(value: Any) -> Decimal:
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return Decimal(0)


def max_stake(kind: str, legs: list[dict[str, Any]]) -> Decimal:
    """Most money that fits: total stake for back_back, back stake for back_lay."""
    odds = [_num(leg["odds"]) for leg in legs]
    sizes = [_num(leg["size"]) for leg in legs]
    if any(o <= 0 for o in odds) or any(s <= 0 for s in sizes):
        return Decimal(0).quantize(CENT)
    if kind == "back_lay":
        back = next(i for i, leg in enumerate(legs) if leg["side"] == "back")
        lay = next(i for i, leg in enumerate(legs) if leg["side"] == "lay")
        cap = min(sizes[back], sizes[lay] * odds[lay] / odds[back])
    else:
        book = sum(1 / o for o in odds)
        cap = min(s / ((1 / o) / book) for o, s in zip(odds, sizes, strict=True))
    return cap.quantize(CENT, rounding=ROUND_DOWN)


def outlay(kind: str, legs: list[dict[str, Any]], stake: Decimal) -> Decimal:
    """Money tied up: total stake for back_back; back stake plus lay liability for back_lay."""
    if kind != "back_lay":
        return stake.quantize(CENT)
    back = next(_num(leg["odds"]) for leg in legs if leg["side"] == "back")
    lay = next(_num(leg["odds"]) for leg in legs if leg["side"] == "lay")
    lay_stake = stake * back / lay
    return (stake + lay_stake * (lay - 1)).quantize(CENT)
