"""Save real NBA / NHL / NFL / tennis data from Betfair, Smarkets and Matchbook as fixtures.

Run on your machine (Smarkets blocks cloud servers): uv run python scripts/capture_sports.py
Writes tests/fixtures/<venue>/sports/<sport>_*.json. Read-only; tokens are never saved.
A venue or sport that fails is reported and skipped; the rest still save.
"""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from parity.config import Settings
from parity.venues.betfair import BetfairAdapter

ROOT = Path(__file__).resolve().parent.parent / "tests" / "fixtures"
# sport -> (Betfair event type id, Smarkets event type, Matchbook sport id)
SPORTS = {
    "basketball": ("7522", "basketball_match", 4),
    "ice_hockey": ("7524", "ice_hockey_match", 6),
    "american_football": ("6423", "american_football_match", 1),
    "tennis": ("2", "tennis_match", 9),
}
N_EVENTS = 3


def save(venue: str, name: str, data: Any) -> None:
    out = ROOT / venue / "sports"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{name}.json").write_text(json.dumps(data, indent=2, sort_keys=True, default=str))
    print(f"  saved {venue}/sports/{name}.json")


def betfair(settings: Settings) -> None:
    client = BetfairAdapter.from_settings(settings)._client
    now = datetime.now(UTC)
    window = {
        "from": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "to": (now + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    for sport, (type_id, _, _) in SPORTS.items():
        try:
            market_filter = {"eventTypeIds": [type_id], "marketStartTime": window}
            types = client.betting.list_market_types(filter=market_filter)
            save("betfair", f"{sport}_market_types", types)
            events = client.betting.list_events(filter=market_filter)
            events = sorted(events, key=lambda e: e["event"].get("openDate", ""))[:N_EVENTS]
            ids = [e["event"]["id"] for e in events]
            if not ids:
                print(f"  betfair {sport}: no events in the next 2 days")
                continue
            catalogue = client.betting.list_market_catalogue(
                filter={"eventIds": ids},
                market_projection=[
                    "COMPETITION",
                    "EVENT",
                    "MARKET_START_TIME",
                    "RUNNER_DESCRIPTION",
                    "MARKET_DESCRIPTION",
                ],
                max_results=100,
            )
            save("betfair", f"{sport}_catalogue", catalogue)
            market_ids = [m["marketId"] for m in catalogue][:40]
            books = client.betting.list_market_book(
                market_ids=market_ids, price_projection={"priceData": ["EX_BEST_OFFERS"]}
            )
            save("betfair", f"{sport}_books", books)
        except Exception as exc:  # keep going with the other sports
            print(f"  betfair {sport} failed: {type(exc).__name__}: {exc}")


def smarkets() -> None:
    base = "https://api.smarkets.com/v3/"
    with httpx.Client(timeout=20, headers={"User-Agent": "parity-dev/0.1"}) as c:

        def get(path: str, **params: Any) -> Any:
            r = c.get(base + path, params=params)
            r.raise_for_status()
            return r.json()

        for sport, (_, event_type, _) in SPORTS.items():
            try:
                events = get(
                    "events/",
                    type=event_type,
                    state="upcoming",
                    sort="start_datetime,id",
                    limit=N_EVENTS,
                )
                save("smarkets", f"{sport}_events", events)
                ids = [e["id"] for e in events["events"]]
                if not ids:
                    print(f"  smarkets {sport}: no upcoming events")
                    continue
                markets = get(f"events/{','.join(ids)}/markets/")
                save("smarkets", f"{sport}_markets", markets)
                market_ids = [m["id"] for m in markets["markets"]][:40]
                save(
                    "smarkets",
                    f"{sport}_contracts",
                    get(f"markets/{','.join(market_ids)}/contracts/"),
                )
                save("smarkets", f"{sport}_quotes", get(f"markets/{','.join(market_ids)}/quotes/"))
            except Exception as exc:
                print(f"  smarkets {sport} failed: {type(exc).__name__}: {exc}")


def matchbook(settings: Settings) -> None:
    with httpx.Client(timeout=30, headers={"User-Agent": "parity-dev/0.1"}) as c:
        r = c.post(
            "https://api.matchbook.com/bpapi/rest/security/session",
            json={"username": settings.matchbook_username, "password": settings.matchbook_password},
        )
        r.raise_for_status()
        c.headers["session-token"] = r.json()["session-token"]
        for sport, (_, _, sport_id) in SPORTS.items():
            try:
                r = c.get(
                    "https://api.matchbook.com/edge/rest/events",
                    params={
                        "sport-ids": sport_id,
                        "states": "open",
                        "per-page": N_EVENTS,
                        "include-prices": "true",
                        "price-depth": 1,
                        "odds-type": "DECIMAL",
                        "exchange-type": "back-lay",
                        "currency": "GBP",
                    },
                )
                r.raise_for_status()
                save("matchbook", f"{sport}_events", r.json())
            except Exception as exc:
                print(f"  matchbook {sport} failed: {type(exc).__name__}: {exc}")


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
    print("\ndone. Now: git add tests/fixtures && git commit -m 'Sports fixtures' && git push")


if __name__ == "__main__":
    main()
