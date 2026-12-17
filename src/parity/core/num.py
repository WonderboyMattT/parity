"""Safe number parsing: venues occasionally send NaN or Infinity in place of a price."""

from decimal import Decimal, InvalidOperation
from typing import Any


def finite(value: Any) -> Decimal | None:
    """Decimal for a real number; None for missing, NaN, Infinity or junk."""
    if value is None:
        return None
    try:
        d = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() else None
