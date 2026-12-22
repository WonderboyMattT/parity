"""Time a real order round trip on each venue with orders that cannot match.

Run: uv run python scripts/order_speed.py         (5 orders per venue)
     uv run python scripts/order_speed.py 10

Each order backs at odds 1000 for MIN_STAKE_GBP, fill-or-kill, on the first upcoming market
both venues list: nobody lays at 1000, so it dies unmatched at once (Matchbook: submitted then
cancelled). This also checks the order request formats before any real arb. Needs
TRADING_MODE=live and the venue logins; asks once before starting.
"""

import asyncio
import statistics
import sys
from decimal import Decimal

from scan import build_scanner
from trade import order_venues, with_trading_venues

from parity.config import Settings
from parity.trading.orders import OrderRequest

UNMATCHABLE = Decimal("1000")


async def main(rounds: int) -> None:
    settings = Settings()
    if settings.trading_mode.strip().lower() != "live":
        raise SystemExit("set TRADING_MODE=live in .env first (these are real orders)")
    with_trading_venues(settings)
    scanner = build_scanner(settings)
    await scanner.refresh_markets()
    venues = order_venues(settings, scanner, "live")
    targets = {}
    for m in sorted(scanner.markets, key=lambda m: m.event.starts_at):
        if m.venue in venues and m.venue not in targets:
            targets[m.venue] = m
    stake = settings.min_stake_gbp
    for name, m in targets.items():
        print(f"{name}: {m.event.home} v {m.event.away} {m.line} ({m.venue_market_id})")
    answer = input(f"send {rounds} unmatchable £{stake} orders per venue? [y/N] ")
    if answer.strip().lower() != "y":
        return
    for name, m in targets.items():
        selection = "over" if m.market_type in ("OVER_UNDER", "TOTAL", "TOTAL_REG") else "home"
        order = OrderRequest(name, m.venue_market_id, selection, "back", UNMATCHABLE, stake)
        times = []
        for _ in range(rounds):
            fill = await venues[name].place(order, kill=True)
            print(f"  {name}: {fill.status} in {fill.latency_ms:.0f} ms {fill.error or ''}")
            if fill.status not in ("unmatched", "matched", "partial"):
                print("  stopping: check the venue's open orders")
                break
            times.append(fill.latency_ms)
            await asyncio.sleep(1)
        if times:
            print(
                f"{name}: median {statistics.median(times):.0f} ms,"
                f" worst {max(times):.0f} ms over {len(times)}"
            )


if __name__ == "__main__":
    asyncio.run(main(int(sys.argv[1]) if len(sys.argv) > 1 else 5))
