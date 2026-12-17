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
    sf = [m for m in markets if m.event.home == "Los Angeles Chargers"]
    assert sf and all(m.event.away == "San Francisco 49ers" for m in sf)
    assert {m.market_type for m in sf} == {"TOTAL"}
    assert {m.event.sport for m in sf} == {"american_football"}
    assert D("45.5") in {m.line for m in sf} and D("46.0") in {m.line for m in sf}
    # no player props, quarters or "Enhanced Specials" events
    assert all("Special" not in m.event.away for m in markets)
    assert len(sf) == 21


async def test_smarkets_hockey_regulation_time() -> None:
    markets = await smarkets("ice_hockey").list_markets()
    assert markets and {m.market_type for m in markets} == {"TOTAL_REG"}
    ilves = next(m for m in markets if m.event.home == "Ilves Tampere")
    assert ilves.line == D("5.5")


async def test_smarkets_basketball_quotes() -> None:
    a = smarkets("basketball")
    markets = await a.list_markets()
    assert {m.market_type for m in markets} == {"TOTAL"}
    quotes = await a.get_quotes([m.venue_market_id for m in markets])
    assert {q.selection for q in quotes} <= {"over", "under"}
    assert quotes


async def test_matchbook_nhl_totals() -> None:
    a = matchbook("ice_hockey")
    markets = await a.list_markets()
    caps = [m for m in markets if m.event.home == "Washington Capitals"]
    assert caps and all(m.event.away == "Detroit Red Wings" for m in caps)
    assert {m.market_type for m in caps} == {"TOTAL"}
    assert {m.event.sport for m in caps} == {"ice_hockey"}
    assert D("5.5") in {m.line for m in caps}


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
