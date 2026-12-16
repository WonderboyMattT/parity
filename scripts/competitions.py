"""List Betfair football competitions with games in the next 3 days, marking which we scan.

Run: uv run python scripts/competitions.py
Copy any name you want into config/competitions.txt exactly as printed.
"""

from datetime import UTC, datetime, timedelta
from pathlib import Path

from parity.config import Settings
from parity.scope import load_competitions
from parity.venues.betfair import SOCCER_EVENT_TYPE_ID, BetfairAdapter


def main() -> None:
    settings = Settings()
    allowed = load_competitions(Path(settings.competitions_file))
    adapter = BetfairAdapter.from_settings(settings)
    now = datetime.now(UTC)
    rows = adapter._client.betting.list_competitions(  # type: ignore[attr-defined]
        filter={
            "eventTypeIds": [SOCCER_EVENT_TYPE_ID],
            "marketStartTime": {
                "from": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "to": (now + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            },
        }
    )
    found = sorted(
        (
            (r["competition"]["name"], r.get("marketCount", 0), r.get("competitionRegion", ""))
            for r in rows
        ),
        key=lambda r: -r[1],
    )
    names = {name for name, _, _ in found}
    print("scanned  markets  region  competition")
    for name, count, region in found:
        mark = "  yes  " if name in allowed else "       "
        print(f"{mark} {count:>8}  {region:<6}  {name}")
    missing = sorted(allowed - names)
    if missing:
        print("\nin config/competitions.txt but no Betfair games in the next 3 days")
        print("(check the spelling, or the league may be on a break):")
        for name in missing:
            print(f"  {name}")


if __name__ == "__main__":
    main()
