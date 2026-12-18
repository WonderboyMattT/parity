"""Save real football handicap, corners and cards markets from all three venues as fixtures.

Run on your machine (Smarkets blocks cloud servers): uv run python scripts/capture_football.py
Writes tests/fixtures/<venue>/football/*.json. Read-only; tokens are never saved.
Picks the next few Premier League / Championship games so every venue has the same ones.
"""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from parity.config import Settings
from parity.venues.betfair import BetfairAdapter

ROOT = Path(__file__).resolve().parent.parent / "tests" / "fixtures"
N_EVENTS = 4
# Betfair market type codes worth a look (anything with these words is kept)
WORDS = ("HANDICAP", "CORNER", "CARD", "BOOKING")


def save(venue: str, name: str, data: Any) -> None:
    out = ROOT / venue / "football"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{name}.json").write_text(json.dumps(data, indent=2, sort_keys=True, default=str))
    print(f"  saved {venue}/football/{name}.json")


def wanted(name: str) -> bool:
    return any(w in name.upper() for w in WORDS)


def betfair(settings: Settings) -> None:
    client = BetfairAdapter.from_settings(settings)._client
    now = datetime.now(UTC)
    comps = client.betting.list_competitions(filter={"eventTypeIds": ["1"]})
    names = {"English Premier League", "English Sky Bet Championship"}
    market_filter = {
        "eventTypeIds": ["1"],
        "competitionIds": [
            c["competition"]["id"] for c in comps if c["competition"]["name"] in names
        ],
        "marketStartTime": {
            "from": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "to": (now + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
    }
    types = client.betting.list_market_types(filter=market_filter)
    save("betfair", "market_types", types)
    codes = [t["marketType"] for t in types if wanted(t["marketType"])]
    events = client.betting.list_events(filter=market_filter)
    events = sorted(events, key=lambda e: e["event"].get("openDate", ""))[:N_EVENTS]
    ids = [e["event"]["id"] for e in events]
    catalogue = client.betting.list_market_catalogue(
        filter={"eventIds": ids, "marketTypeCodes": codes},
        market_projection=[
            "COMPETITION",
            "EVENT",
            "MARKET_START_TIME",
            "RUNNER_DESCRIPTION",
            "MARKET_DESCRIPTION",
        ],
        max_results=200,
    )
    save("betfair", "catalogue", catalogue)
    market_ids = [m["marketId"] for m in catalogue]
    books = []
    for i in range(0, len(market_ids), 40):
        books += client.betting.list_market_book(
            market_ids=market_ids[i : i + 40], price_projection={"priceData": ["EX_BEST_OFFERS"]}
        )
    save("betfair", "books", books)


def smarkets() -> None:
    base = "https://api.smarkets.com/v3/"
    with httpx.Client(timeout=20, headers={"User-Agent": "parity-dev/0.1"}) as c:

        def get(path: str, **params: Any) -> Any:
            r = c.get(base + path, params=params)
            r.raise_for_status()
            return r.json()

        events = get(
            "events/", type="football_match", state="upcoming", sort="start_datetime,id", limit=200
        )
        pl = [
            e
            for e in events["events"]
            if "premier-league" in e.get("full_slug", "")
            or "championship" in e.get("full_slug", "")
        ][:N_EVENTS]
        events["events"] = pl
        events["pagination"] = {}
        save("smarkets", "events", events)
        ids = [e["id"] for e in pl]
        if not ids:
            print("  smarkets: no Premier League / Championship games found")
            return
        markets = get(f"events/{','.join(ids)}/markets/")
        save("smarkets", "markets", markets)
        keep = [m["id"] for m in markets["markets"] if wanted(m["market_type"]["name"])]
        contracts: list[Any] = []
        quotes: dict[str, Any] = {}
        for i in range(0, len(keep), 20):
            chunk = ",".join(keep[i : i + 20])
            contracts += get(f"markets/{chunk}/contracts/")["contracts"]
            quotes.update(get(f"markets/{chunk}/quotes/"))
        save("smarkets", "contracts", {"contracts": contracts})
        save("smarkets", "quotes", quotes)


def matchbook(settings: Settings) -> None:
    with httpx.Client(timeout=30, headers={"User-Agent": "parity-dev/0.1"}) as c:
        r = c.post(
            "https://api.matchbook.com/bpapi/rest/security/session",
            json={"username": settings.matchbook_username, "password": settings.matchbook_password},
        )
        r.raise_for_status()
        c.headers["session-token"] = r.json()["session-token"]
        r = c.get(
            "https://api.matchbook.com/edge/rest/events",
            params={
                "sport-ids": 15,
                "states": "open",
                "per-page": 100,
                "include-prices": "true",
                "price-depth": 1,
                "odds-type": "DECIMAL",
                "exchange-type": "back-lay",
                "currency": "GBP",
            },
        )
        r.raise_for_status()
        body = r.json()
        names = ("premier league", "championship")
        body["events"] = [
            e
            for e in body.get("events", [])
            if any(n in str(e.get("meta-tags", "")).lower() for n in names)
        ][:N_EVENTS] or body.get("events", [])[:N_EVENTS]
        body["total"] = len(body["events"])
        save("matchbook", "events", body)


def main() -> None:
    settings = Settings()
    for name, run in (
        ("betfair", lambda: betfair(settings)),
        ("smarkets", smarkets),
        ("matchbook", lambda: matchbook(settings)),
    ):
        print(name)
        try:
            run()
        except Exception as exc:
            print(f"  {name} failed: {type(exc).__name__}: {exc}")
    print("\ndone. Now: git add tests/fixtures && git commit -m 'Football fixtures' && git push")


if __name__ == "__main__":
    main()
