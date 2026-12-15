"""Manual check: prints a few live Smarkets prices (no login needed, UK machine only).

Run: uv run python scripts/smarkets_smoke.py
"""

import asyncio

from parity.venues.smarkets import SmarketsAdapter


async def main() -> None:
    adapter = SmarketsAdapter.create()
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
