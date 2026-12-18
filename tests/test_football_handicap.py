"""Football Asian handicaps from captured Betfair, Smarkets and Matchbook data."""

import json
from datetime import timedelta
from decimal import Decimal as D
from pathlib import Path
from typing import Any

import httpx

from parity.core.scanner import pair_markets
from parity.venues.betfair import BetfairAdapter
from parity.venues.matchbook import MatchbookAdapter
from parity.venues.smarkets import SmarketsAdapter

FIXTURES = Path(__file__).parent / "fixtures"
FOREVER = timedelta(days=3650)


def load(venue: str, name: str) -> Any:
    return json.loads((FIXTURES / venue / "football" / name).read_text())


class FakeBetting:
    def __init__(self) -> None:
        self.served = False

    def list_market_catalogue(self, **kwargs: Any) -> Any:
        if self.served:
            return []
        self.served = True
        codes = kwargs["filter"]["marketTypeCodes"]
        return [
            c for c in load("betfair", "catalogue.json") if c["description"]["marketType"] in codes
        ]

    def list_market_book(self, market_ids: list[str], **kwargs: Any) -> Any:
        return [b for b in load("betfair", "books.json") if b["marketId"] in market_ids]


class FakeClient:
    def __init__(self) -> None:
        self.betting = FakeBetting()


def betfair() -> BetfairAdapter:
    return BetfairAdapter(FakeClient(), lookahead=timedelta(hours=1))


def smarkets() -> SmarketsAdapter:
    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v3/events/":
            return httpx.Response(200, json=load("smarkets", "events.json"))
        for kind in ("markets", "contracts", "quotes"):
            if path.endswith(f"/{kind}/"):
                return httpx.Response(200, json=load("smarkets", f"{kind}.json"))
        return httpx.Response(404)

    http = httpx.AsyncClient(
        base_url="https://api.smarkets.com/v3/", transport=httpx.MockTransport(handle)
    )
    return SmarketsAdapter(http, lookahead=FOREVER, pause=0)


def matchbook() -> MatchbookAdapter:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/bpapi/rest/security/session":
            return httpx.Response(200, json={"session-token": "tok"})
        page = load("matchbook", "events.json")
        first = int(request.url.params.get("offset", 0)) == 0
        return httpx.Response(
            200, json={"events": page["events"] if first else [], "total": len(page["events"])}
        )

    http = httpx.AsyncClient(
        base_url="https://api.matchbook.com/", transport=httpx.MockTransport(handle)
    )
    return MatchbookAdapter(http, "u", "p", lookahead=FOREVER, pause=0)


async def test_betfair_asian_handicap_lines() -> None:
    a = betfair()
    markets = await a.list_markets()
    mill = {m.line: m for m in markets if m.event.home == "Millwall" and m.market_type == "SPREAD"}
    assert D("-0.25") in mill and D("-0.5") in mill  # quarter and half lines
    assert mill[D("-0.5")].venue_market_id == "1.266804664~-0.5"
    quotes = await a.get_quotes(["1.266804664~-0.5"])
    home = next(q for q in quotes if q.selection == "home")  # Millwall -0.5
    away = next(q for q in quotes if q.selection == "away")  # Charlton +0.5
    assert home.back_price == D("1.86") and home.lay_price == D("1.88")
    assert away.back_price == D("2.13")


async def test_smarkets_asian_handicap_lines() -> None:
    markets = await smarkets().list_markets()
    brent = {
        m.line: m for m in markets if m.event.home == "Brentford" and m.market_type == "SPREAD"
    }
    assert brent[D("-2.5")].venue_market_id == "183689353"  # Brentford -2.5 / Newcastle +2.5
    assert brent[D("0.5")].venue_market_id == "183689368"  # Brentford +0.5
    # no 3-way handicaps, first-half or corners handicaps
    assert "183689387" not in {m.venue_market_id for m in markets}
    assert "183689360" not in {m.venue_market_id for m in markets}
    assert "183689401" not in {m.venue_market_id for m in markets}


async def test_matchbook_football_handicap() -> None:
    a = matchbook()
    markets = await a.list_markets()
    burnley = {
        m.line: m for m in markets if m.event.home == "Burnley U21" and m.market_type == "SPREAD"
    }
    assert burnley[D("0.5")].venue_market_id == "35154063431100002"
    assert burnley[D("-4.5")].venue_market_id == "35162033557701002"
    assert not [m for m in markets if m.market_type == "MONEYLINE"]  # 3-way football odds


async def test_betfair_and_smarkets_handicaps_pair_on_same_line() -> None:
    bf = await betfair().list_markets()
    sm = await smarkets().list_markets()
    pairs = pair_markets([m for m in bf + sm if m.market_type == "SPREAD"])
    lines = {a.line for a, _ in pairs if a.event.home == "Millwall"}
    assert D("-0.5") in lines
    assert all(a.line == b.line for a, b in pairs)
