"""Human-readable names for markets and selections (used by scan, watch, alerts, report)."""

from decimal import Decimal

TOTALS = {"OVER_UNDER", "TOTAL", "TOTAL_REG"}
SPREADS = {"SPREAD", "SPREAD_REG"}


def first_selection(market_type: str) -> str:
    return "over" if market_type in TOTALS or not market_type else "home"


def market_label(market_type: str, line: Decimal | str | None) -> str:
    """ "O/U 2.5", "O/U 5.5 (60 min)", "Moneyline", "Spread -3.5" (line = home handicap)."""
    reg = " (60 min)" if market_type.endswith("_REG") else ""
    if market_type in TOTALS or not market_type:  # old log rows have no market type
        return f"O/U {line}{reg}"
    if market_type == "MONEYLINE":
        return "Moneyline"
    if market_type == "MATCH_ODDS":
        return "Match odds"
    if market_type in SPREADS:
        return f"Spread {_signed(line)}{reg}"
    return f"{market_type} {line}"


def selection_label(
    selection: str, market_type: str, line: Decimal | str | None, home: str, away: str
) -> str:
    """ "over", "Chargers", "Chargers +5.5"."""
    if selection == "draw":
        return "the draw"
    if selection not in ("home", "away"):
        return selection
    team = home if selection == "home" else away
    if market_type in SPREADS and line is not None:
        h = Decimal(str(line))
        return f"{team} {_signed(h if selection == 'home' else -h)}"
    return team


def _signed(line: Decimal | str | None) -> str:
    if line is None:
        return ""
    d = Decimal(str(line))
    return f"{d:+}" if d else "0"
