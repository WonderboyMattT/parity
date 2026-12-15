"""Manual check once BETFAIR_* values are in .env: prints a few live (delayed) prices.

Run: uv run python scripts/betfair_smoke.py
"""

import asyncio

from parity.config import Settings
from parity.venues.betfair import BetfairAdapter


async def main() -> None:
    adapter = BetfairAdapter.from_settings(Settings())
    markets = await adapter.list_markets()
    print(f"{len(markets)} football over/under markets found")
    for m in markets[:5]:
        quotes = await adapter.get_quotes([m.venue_market_id])
        prices = ", ".join(f"{q.selection} {q.back_price}/{q.lay_price}" for q in quotes)
        print(
            f"{m.event.starts_at:%a %H:%M} {m.event.home} v {m.event.away} O/U {m.line}: {prices}"
        )


if __name__ == "__main__":
    asyncio.run(main())
