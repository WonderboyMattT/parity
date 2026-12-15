"""Save real Smarkets responses as test fixtures (public endpoints, no login needed).

Smarkets blocks cloud servers, so this runs on a UK home machine.
Run: uv run python scripts/smarkets_capture.py
Writes tests/fixtures/smarkets/{events,markets,contracts,quotes}.json
"""

import json
from pathlib import Path

import httpx

BASE = "https://api.smarkets.com/v3/"
OUT = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "smarkets"
N_EVENTS = 3


def get(client: httpx.Client, path: str, **params: object) -> object:
    r = client.get(BASE + path, params=params)
    r.raise_for_status()
    return r.json()


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    with httpx.Client(timeout=20, headers={"User-Agent": "parity-dev/0.1"}) as c:
        events = get(
            c,
            "events/",
            type="football_match",
            state="upcoming",
            sort="start_datetime,id",
            limit=N_EVENTS,
        )
        event_ids = ",".join(e["id"] for e in events["events"])  # type: ignore[index]
        markets = get(c, f"events/{event_ids}/markets/")
        market_ids = ",".join(m["id"] for m in markets["markets"])  # type: ignore[index]
        contracts = get(c, f"markets/{market_ids}/contracts/")
        quotes = get(c, f"markets/{market_ids}/quotes/")
    for name, data in [
        ("events", events),
        ("markets", markets),
        ("contracts", contracts),
        ("quotes", quotes),
    ]:
        (OUT / f"{name}.json").write_text(json.dumps(data, indent=2, sort_keys=True))
        print(f"saved {name}.json")


if __name__ == "__main__":
    main()
