"""Smarkets and Matchbook totals for basketball, ice hockey and American football."""

import json
from datetime import timedelta
from decimal import Decimal as D
from pathlib import Path
from typing import Any

import httpx

from parity.core.models import VenueMarket
from parity.core.scanner import pair_markets
from parity.venues.matchbook import MatchbookAdapter
from parity.venues.smarkets import SmarketsAdapter

FIXTURES = Path(__file__).parent / "fixtures"
FOREVER = timedelta(days=3650)  # fixtures are dated; don't let them age out


def load(venue: str, name: str) -> Any:
    return json.loads((FIXTURES / venue / "sports" / name).read_text())


def smarkets(sport: str) -> SmarketsAdapter:
    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v3/events/":
            assert request.url.params["type"] == f"{sport}_match"
            page = load("smarkets", f"{sport}_events.json")
            page["pagination"] = {}  # one page only
            return httpx.Response(200, json=page)
        for kind in ("markets", "contracts", "quotes"):
            if path.endswith(f"/{kind}/"):
                return httpx.Response(200, json=load("smarkets", f"{sport}_{kind}.json"))
        return httpx.Response(404)

    http = httpx.AsyncClient(
        base_url="https://api.smarkets.com/v3/", transport=httpx.MockTransport(handle)
    )
    return SmarketsAdapter(http, lookahead=FOREVER, pause=0, sports=(sport,))


def matchbook(sport: str) -> MatchbookAdapter:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/bpapi/rest/security/session":
            return httpx.Response(200, json={"session-token": "tok"})
        if request.url.path == "/edge/rest/events":
            page = load("matchbook", f"{sport}_events.json")
            first = int(request.url.params.get("offset", 0)) == 0
            events = page["events"] if first else []
            return httpx.Response(200, json={"events": events, "total": len(page["events"])})
        return httpx.Response(404)

    http = httpx.AsyncClient(
        base_url="https://api.matchbook.com/", transport=httpx.MockTransport(handle)
    )
    return MatchbookAdapter(http, "u", "p", lookahead=FOREVER, pause=0, sports=(sport,))


async def test_smarkets_nfl_totals_away_at_home() -> None:
    markets = await smarkets("american_football").list_markets()
    sf = [m for m in markets if m.event.home == "Los Angeles Chargers" and m.market_type == "TOTAL"]
    assert sf and all(m.event.away == "San Francisco 49ers" for m in sf)
    assert {m.market_type for m in sf} == {"TOTAL"}
    assert {m.event.sport for m in sf} == {"american_football"}
    assert D("45.5") in {m.line for m in sf} and D("46.0") in {m.line for m in sf}
    # no player props, quarters or "Enhanced Specials" events
    assert all("Special" not in m.event.away for m in markets)
    assert len(sf) == 21


async def test_smarkets_hockey_regulation_time() -> None:
    markets = await smarkets("ice_hockey").list_markets()
    assert markets and "TOTAL" not in {m.market_type for m in markets}
    ilves = next(
        m for m in markets if m.event.home == "Ilves Tampere" and m.market_type == "TOTAL_REG"
    )
    assert ilves.line == D("5.5")


async def test_smarkets_basketball_quotes() -> None:
    a = smarkets("basketball")
    markets = await a.list_markets()
    assert {m.market_type for m in markets} == {"TOTAL", "MONEYLINE", "SPREAD"}
    quotes = await a.get_quotes([m.venue_market_id for m in markets])
    assert {q.selection for q in quotes} <= {"over", "under", "home", "away"}
    assert quotes


async def test_matchbook_nhl_totals() -> None:
    a = matchbook("ice_hockey")
    markets = await a.list_markets()
    caps = [m for m in markets if m.event.home == "Washington Capitals"]
    assert caps and all(m.event.away == "Detroit Red Wings" for m in caps)
    assert {m.market_type for m in caps} == {"TOTAL", "MONEYLINE", "SPREAD"}
    assert {m.event.sport for m in caps} == {"ice_hockey"}
    assert D("5.5") in {m.line for m in caps if m.market_type == "TOTAL"}


async def test_matchbook_nfl_whole_number_line() -> None:
    markets = await matchbook("american_football").list_markets()
    lines = {m.line for m in markets if m.event.home == "Los Angeles Chargers"}
    assert D("48") in lines and D("47.5") in lines


def _market(venue: str, market_type: str, line: str, sport: str = "ice_hockey") -> VenueMarket:
    from datetime import UTC, datetime

    from parity.core.models import Event

    event = Event(
        sport=sport,
        competition=None,
        home="Washington Capitals",
        away="Detroit Red Wings",
        starts_at=datetime(2026, 12, 18, 0, 0, tzinfo=UTC),
    )
    return VenueMarket(
        venue=venue,
        venue_market_id=f"{venue}-{market_type}-{line}",
        market_type=market_type,
        line=D(line),
        event=event,
        commission=D("0.02"),
    )


def test_regulation_and_overtime_totals_never_pair() -> None:
    pairs = pair_markets(
        [
            _market("betfair", "TOTAL", "5.5"),
            _market("smarkets", "TOTAL_REG", "5.5"),
            _market("matchbook", "TOTAL", "5.5"),
            _market("matchbook", "TOTAL", "6.5"),
        ]
    )
    venues = [{a.venue, b.venue} for a, b in pairs]
    assert venues == [{"betfair", "matchbook"}]


async def test_smarkets_nfl_moneyline_and_spread() -> None:
    a = smarkets("american_football")
    markets = await a.list_markets()
    sf = [m for m in markets if m.event.home == "Los Angeles Chargers"]
    ml = [m for m in sf if m.market_type == "MONEYLINE"]
    assert len(ml) == 1 and ml[0].line is None
    assert a._contracts["507517670"] == ("184376215", "away")  # 49ers


async def test_smarkets_basketball_spread_line_is_home_handicap() -> None:
    markets = await smarkets("basketball").list_markets()
    spreads = {m.line: m for m in markets if m.market_type == "SPREAD"}
    # "Hapoel Tel-Aviv -2.5 / BC Zalgiris Kaunas +2.5", Hapoel at home
    assert spreads[D("-2.5")].event.home == "Hapoel Tel-Aviv"


async def test_smarkets_hockey_spread_is_regulation_time() -> None:
    markets = await smarkets("ice_hockey").list_markets()
    ilves = [m for m in markets if m.event.home == "Ilves Tampere"]
    assert {m.market_type for m in ilves} == {"TOTAL_REG", "MONEYLINE", "SPREAD_REG"}
    assert D("-1.5") in {m.line for m in ilves if m.market_type == "SPREAD_REG"}


async def test_matchbook_nfl_moneyline_and_spread() -> None:
    a = matchbook("american_football")
    markets = await a.list_markets()
    sf = [m for m in markets if m.event.home == "Los Angeles Chargers"]
    ml = [m for m in sf if m.market_type == "MONEYLINE"]
    assert [m.venue_market_id for m in ml] == ["33828672487700023"]  # not 1st-half moneyline
    spreads = {m.line: m for m in sf if m.market_type == "SPREAD"}
    # "49ers -1.0 / Chargers +1.0": home handicap +1
    assert spreads[D("1")].venue_market_id == "33828672548100023"
    assert a._sides["33828672548100023"] == {
        "33828672550500023": "away",
        "33828672550201023": "home",
    }
    assert "35129831806900002" not in {m.venue_market_id for m in markets}  # 1st half


async def test_matchbook_hockey_moneyline() -> None:
    markets = await matchbook("ice_hockey").list_markets()
    ml = [m for m in markets if m.market_type == "MONEYLINE" and m.event.away == "Calgary Flames"]
    assert len(ml) == 1


def test_moneyline_arb_backs_both_teams() -> None:
    from datetime import UTC, datetime

    from parity.core.models import Quote
    from parity.core.scanner import scan

    a = _market("betfair", "MONEYLINE", "0")
    b = _market("matchbook", "MONEYLINE", "0")
    ts = datetime.now(UTC)
    quotes = [
        Quote(
            venue="betfair",
            venue_market_id=a.venue_market_id,
            selection="home",
            back_price=D("2.2"),
            back_size=D("100"),
            ts=ts,
        ),
        Quote(
            venue="matchbook",
            venue_market_id=b.venue_market_id,
            selection="away",
            back_price=D("2.2"),
            back_size=D("100"),
            ts=ts,
        ),
    ]
    best = scan([a, b], quotes)[0]
    assert best.profit_pct > 0 and best.market_type == "MONEYLINE"
    assert [leg.selection for leg in best.legs] == ["home", "away"]


def test_labels() -> None:
    from parity.core.labels import market_label, selection_label

    assert market_label("TOTAL_REG", D("5.5")) == "O/U 5.5 (60 min)"
    assert market_label("", "2.5") == "O/U 2.5"
    assert market_label("SPREAD", D("5.5")) == "Spread +5.5"
    assert selection_label("away", "SPREAD", D("5.5"), "Chargers", "49ers") == "49ers -5.5"
    assert selection_label("home", "MONEYLINE", None, "Chargers", "49ers") == "Chargers"
    assert selection_label("over", "TOTAL", D("48.5"), "Chargers", "49ers") == "over"


async def test_smarkets_contracts_fetched_once_per_market() -> None:
    calls: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        calls.append(path)
        if path == "/v3/events/":
            page = load("smarkets", "basketball_events.json")
            page["pagination"] = {}
            return httpx.Response(200, json=page)
        for kind in ("markets", "contracts", "quotes"):
            if path.endswith(f"/{kind}/"):
                return httpx.Response(200, json=load("smarkets", f"basketball_{kind}.json"))
        return httpx.Response(404)

    http = httpx.AsyncClient(
        base_url="https://api.smarkets.com/v3/", transport=httpx.MockTransport(handle)
    )
    a = SmarketsAdapter(http, lookahead=FOREVER, pause=0, sports=("basketball",))
    first = await a.list_markets()
    contract_calls = sum(p.endswith("/contracts/") for p in calls)
    second = await a.list_markets()
    assert sum(p.endswith("/contracts/") for p in calls) == contract_calls
    assert {m.venue_market_id for m in first} == {m.venue_market_id for m in second}
