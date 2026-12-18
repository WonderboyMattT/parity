import json
from datetime import timedelta
from decimal import Decimal as D
from pathlib import Path
from typing import Any

from parity.venues.betfair import BetfairAdapter, total_market_type

FIXTURES = Path(__file__).parent / "fixtures" / "betfair" / "sports"


def load(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text())


class FakeBetting:
    """Serves the captured catalogue, filtered the way Betfair would filter it."""

    def __init__(self, sport: str) -> None:
        self.sport = sport
        self.served = False

    def list_market_catalogue(self, **kwargs: Any) -> Any:
        if self.served:  # one window is enough for the fixture
            return []
        self.served = True
        codes = kwargs["filter"]["marketTypeCodes"]
        return [
            c
            for c in load(f"{self.sport}_catalogue.json")
            if c["description"]["marketType"] in codes
        ]

    def list_market_book(self, market_ids: list[str], **kwargs: Any) -> Any:
        return [b for b in load(f"{self.sport}_books.json") if b["marketId"] in market_ids]


class FakeClient:
    def __init__(self, sport: str) -> None:
        self.betting = FakeBetting(sport)


def adapter(sport: str) -> BetfairAdapter:
    return BetfairAdapter(FakeClient(sport), lookahead=timedelta(hours=1), sports=(sport,))


async def test_nhl_total_goals_splits_into_one_market_per_line() -> None:
    a = adapter("ice_hockey")
    markets = await a.list_markets()

    nhl = [m for m in markets if m.venue_market_id.startswith("1.266993218~")]
    assert {m.market_type for m in nhl} == {"TOTAL"}
    assert len(nhl) == 16  # 32 runners: over and under for 16 lines
    m = next(x for x in nhl if x.line == D("3.5"))
    assert m.venue_market_id == "1.266993218~3.5"
    assert m.market_type == "TOTAL"
    assert m.event.sport == "ice_hockey"
    assert m.event.home == "Washington Capitals"
    assert m.event.away == "Detroit Red Wings"


async def test_sixty_minute_market_is_regulation_time() -> None:
    markets = await adapter("ice_hockey").list_markets()
    finnish = [m for m in markets if m.event.home == "Ilves Tampere" and "TOTAL" in m.market_type]
    assert finnish and {m.market_type for m in finnish} == {"TOTAL_REG"}


async def test_quotes_per_line() -> None:
    a = adapter("ice_hockey")
    await a.list_markets()
    quotes = await a.get_quotes(["1.266993218~3.5"])

    assert {q.venue_market_id for q in quotes} == {"1.266993218~3.5"}
    under = next(q for q in quotes if q.selection == "under")
    over = next(q for q in quotes if q.selection == "over")
    assert under.back_price == D("7.0") and under.lay_price == D("9.8")
    assert over.back_price == D("1.11") and over.back_size == D("1428.65")
    assert over.lay_depth == [(D("1.17"), D("85.02")), (D("1.18"), D("1015.6"))]
    assert a.matched["1.266993218~3.5"] == D("218.78")


async def test_nfl_total_points() -> None:
    markets = await adapter("american_football").list_markets()
    nfl = [m for m in markets if m.venue_market_id.startswith("1.266890198~")]
    assert nfl
    assert nfl[0].event.home == "Los Angeles Chargers"
    assert nfl[0].event.away == "San Francisco 49ers"
    assert nfl[0].event.competition == "NFL"
    assert {m.market_type for m in nfl} == {"TOTAL"}


async def test_player_props_are_never_totals() -> None:
    a = adapter("american_football")
    item = next(
        c for c in load("american_football_catalogue.json") if "Rushing Yds" in c["marketName"]
    )
    # Even if one slipped through the filter, it must not pair with a game total.
    assert a._to_markets(item, "american_football") == []


def test_total_market_type() -> None:
    assert total_market_type("football", "Over/Under 2.5 Goals") == "OVER_UNDER"
    assert total_market_type("ice_hockey", "60 Minute Total Goals") == "TOTAL_REG"
    assert total_market_type("basketball", "Total Points") == "TOTAL"


def test_nan_prices_are_dropped() -> None:
    from parity.venues.betfair import _best, _levels

    ladder = [{"price": float("nan"), "size": 5.0}, {"price": 2.0, "size": 10.0}]
    assert _levels(ladder) == [(D("2.0"), D("10.0"))]
    assert _best(ladder) == (D("2.0"), D("10.0"))


def test_finite() -> None:
    from parity.core.num import finite

    assert finite("NaN") is None and finite(float("inf")) is None and finite("x") is None
    assert finite(2.5) == D("2.5") and finite(None) is None


async def test_nhl_moneyline() -> None:
    a = adapter("ice_hockey")
    markets = await a.list_markets()
    ml = [
        m for m in markets if m.market_type == "MONEYLINE" and m.event.home == "Washington Capitals"
    ]
    assert [m.venue_market_id for m in ml] == ["1.266993236"]
    assert ml[0].line is None
    quotes = await a.get_quotes(["1.266993236"])
    assert {q.selection for q in quotes} <= {"home", "away"}


async def test_nfl_spread_line_is_home_handicap() -> None:
    a = adapter("american_football")
    markets = await a.list_markets()
    spreads = {m.line: m for m in markets if m.venue_market_id.startswith("1.266890096~")}
    assert {m.market_type for m in spreads.values()} == {"SPREAD"}
    m = spreads[D("5.5")]  # Chargers (home) +5.5 against 49ers -5.5
    assert m.venue_market_id == "1.266890096~5.5"
    sel = a._selections["1.266890096"]
    assert sel[(12481798, D("5.5"))] == ("1.266890096~5.5", "home")  # Chargers +5.5
    assert sel[(43010249, D("-5.5"))] == ("1.266890096~5.5", "away")  # 49ers -5.5
    # player props, quarter and team markets are skipped
    names = {m.market_type for m in markets}
    assert names <= {"TOTAL", "MONEYLINE", "SPREAD"}
