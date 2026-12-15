"""One-off cross-venue scan of over/under goals markets (Betfair + Smarkets).

Run: uv run python scripts/scan.py
Needs BETFAIR_* in .env. Read-only: prints opportunities, never places bets.
"""

import asyncio

from parity.config import Settings
from parity.core.scanner import Opportunity, pair_markets, scan
from parity.venues.betfair import BetfairAdapter
from parity.venues.smarkets import SmarketsAdapter

SHOW_NEAR_MISSES = 10


def describe(o: Opportunity) -> str:
    legs = " + ".join(
        f"{leg.side} {leg.selection} @ {leg.odds} on {leg.venue} (£{leg.size or 0:.0f} avail)"
        for leg in o.legs
    )
    when = f"{o.event.starts_at:%a %H:%M}"
    game = f"{o.event.home} v {o.event.away} O/U {o.line}"
    return f"{o.profit_pct:+.2f}%  {when} {game}: {legs}"


async def main() -> None:
    venues = [BetfairAdapter.from_settings(Settings()), SmarketsAdapter.create()]
    markets = []
    for venue in venues:
        found = await venue.list_markets()
        print(f"{venue.name}: {len(found)} over/under markets")
        markets.extend(found)

    pairs = pair_markets(markets)
    games = {(a.event.home, a.event.away) for a, _ in pairs}
    print(f"paired {len(pairs)} markets across {len(games)} games")

    quotes = []
    for venue in venues:
        ids = [m.venue_market_id for m in markets if m.venue == venue.name]
        paired_ids = {m.venue_market_id for p in pairs for m in p if m.venue == venue.name}
        quotes.extend(await venue.get_quotes([i for i in ids if i in paired_ids]))

    results = scan(markets, quotes)
    arbs = [o for o in results if o.profit_pct > 0]
    print(f"\n{len(arbs)} arbs after commission")
    for o in arbs:
        print(describe(o))
    print(f"\nclosest {SHOW_NEAR_MISSES} non-arbs")
    for o in [o for o in results if o.profit_pct <= 0][:SHOW_NEAR_MISSES]:
        print(describe(o))


if __name__ == "__main__":
    asyncio.run(main())
