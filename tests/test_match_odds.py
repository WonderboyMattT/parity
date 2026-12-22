"""Football match odds (home / draw / away): back and lay the same outcome only."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from typing import Any

from parity.core.labels import market_label, selection_label
from parity.core.models import Event, Quote, VenueMarket
from parity.core.scanner import scan
from parity.venues.betfair import BetfairAdapter, market_kind

T = datetime.now(UTC) + timedelta(days=1)
EV = Event(sport="football", competition=None, home="Arsenal", away="Chelsea", starts_at=T)


def mo(venue: str) -> VenueMarket:
    return VenueMarket(
        venue=venue,
        venue_market_id=f"{venue}-mo",
        market_type="MATCH_ODDS",
        line=None,
        commission=D("0"),
        event=EV,
    )


def q(venue: str, sel: str, back: str, lay: str) -> Quote:
    return Quote(
        venue=venue,
        venue_market_id=f"{venue}-mo",
        selection=sel,
        back_price=D(back),
        back_size=D("100"),
        lay_price=D(lay),
        lay_size=D("100"),
        ts=T,
    )


def test_draw_back_lay_arb_found_and_no_back_back() -> None:
    quotes = [
        q("smarkets", "home", "2.00", "2.04"),
        q("smarkets", "draw", "3.60", "3.70"),
        q("smarkets", "away", "4.00", "4.10"),
        q("matchbook", "home", "1.98", "2.02"),
        q("matchbook", "draw", "3.30", "3.40"),  # lay the draw here, back it on Smarkets
        q("matchbook", "away", "3.95", "4.05"),
    ]
    found = scan([mo("smarkets"), mo("matchbook")], quotes)
    assert {o.kind for o in found} == {"back_lay"}
    best = max(found, key=lambda o: o.profit_pct)
    assert best.profit_pct > 0
    assert [(leg.venue, leg.selection, leg.side) for leg in best.legs] == [
        ("smarkets", "draw", "back"),
        ("matchbook", "draw", "lay"),
    ]


def test_labels() -> None:
    assert market_label("MATCH_ODDS", None) == "Match odds"
    assert selection_label("draw", "MATCH_ODDS", None, "Arsenal", "Chelsea") == "the draw"
    assert selection_label("home", "MATCH_ODDS", None, "Arsenal", "Chelsea") == "Arsenal"


def test_betfair_match_odds_market() -> None:
    assert market_kind("football", "Match Odds") == "MATCH_ODDS"
    assert market_kind("basketball", "Match Odds") == "MONEYLINE"
    item: dict[str, Any] = {
        "marketId": "1.5",
        "marketName": "Match Odds",
        "marketStartTime": "2026-12-26T15:00:00.000Z",
        "event": {"name": "Arsenal v Chelsea"},
        "competition": {"name": "English Premier League"},
        "runners": [
            {"selectionId": 1, "runnerName": "Arsenal", "handicap": 0},
            {"selectionId": 2, "runnerName": "Chelsea", "handicap": 0},
            {"selectionId": 3, "runnerName": "The Draw", "handicap": 0},
        ],
    }
    adapter = BetfairAdapter.__new__(BetfairAdapter)
    adapter.name, adapter.commission, adapter._selections = "betfair", D("0.06"), {}
    (m,) = adapter._to_markets(item, "football")
    assert (m.venue_market_id, m.market_type, m.line) == ("1.5", "MATCH_ODDS", None)
    assert set(adapter._selections["1.5"].values()) == {
        ("1.5", "home"),
        ("1.5", "away"),
        ("1.5", "draw"),
    }
