"""Save real Matchbook responses as test fixtures (needs MATCHBOOK_* in .env).

Run: uv run python scripts/matchbook_capture.py
Writes tests/fixtures/matchbook/{sports,events}.json. The session token is never saved.
"""

import json
from pathlib import Path

import httpx

from parity.config import Settings

LOGIN = "https://api.matchbook.com/bpapi/rest/security/session"
EDGE = "https://api.matchbook.com/edge/rest/"
OUT = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "matchbook"


def save(name: str, data: object) -> None:
    (OUT / f"{name}.json").write_text(json.dumps(data, indent=2, sort_keys=True))
    print(f"saved {name}.json")


def main() -> None:
    s = Settings()
    OUT.mkdir(parents=True, exist_ok=True)
    with httpx.Client(timeout=30, headers={"User-Agent": "parity-dev/0.1"}) as c:
        r = c.post(LOGIN, json={"username": s.matchbook_username, "password": s.matchbook_password})
        r.raise_for_status()
        body = r.json()
        token = body.get("session-token") or body.get("sessionToken")
        if not token:
            raise SystemExit(f"login ok but no token field; keys were: {sorted(body)}")
        c.headers["session-token"] = token

        sports = c.get(EDGE + "lookups/sports", params={"per-page": 100})
        sports.raise_for_status()
        save("sports", sports.json())
        football = next(
            x["id"] for x in sports.json()["sports"] if x["name"].lower() in ("soccer", "football")
        )

        events = c.get(
            EDGE + "events",
            params={
                "sport-ids": football,
                "states": "open",
                "per-page": 5,
                "include-prices": "true",
                "price-depth": 1,
                "odds-type": "DECIMAL",
                "exchange-type": "back-lay",
                "currency": "GBP",
            },
        )
        events.raise_for_status()
        save("events", events.json())


if __name__ == "__main__":
    main()
