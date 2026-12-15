"""Scan continuously and log every scan and near-miss to data/parity.db.

Run: uv run python scripts/watch.py            (every 120 s)
     uv run python scripts/watch.py 60         (every 60 s)
Stop with Ctrl+C. Read-only: never places bets.
"""

import asyncio
import sys
from datetime import datetime

from scan import build_scanner, describe

from parity.config import Settings
from parity.store import Store

DEFAULT_INTERVAL = 120


async def main(interval: int) -> None:
    scanner = build_scanner(Settings())
    store = Store()
    print(f"watching every {interval}s; logging to data/parity.db (Ctrl+C to stop)")
    while True:
        started = datetime.now()
        try:
            for venue in scanner.venues:
                keep_alive = getattr(venue, "keep_alive", None)
                if keep_alive is not None:
                    await keep_alive()
            result = await scanner.run_once()
            store.record(result)
            best = result.best
            best_txt = f"best {best.profit_pct:+.2f}%" if best else "no prices"
            print(
                f"{started:%H:%M:%S}  {result.paired_games} games, "
                f"{result.paired_markets} markets, {best_txt}, {len(result.arbs)} arbs"
            )
            if scanner.ai_error:
                print(f"  AI name matching skipped: {scanner.ai_error}")
            elif result.ai is not None and result.ai.matched:
                print(f"  AI matched {result.ai.matched} new games")
            for o in result.arbs:
                print(f"  ARB {describe(o)}")
        except Exception as exc:  # keep watching through network blips
            print(f"{started:%H:%M:%S}  scan failed: {type(exc).__name__}: {exc}")
        elapsed = (datetime.now() - started).total_seconds()
        await asyncio.sleep(max(5.0, interval - elapsed))


if __name__ == "__main__":
    seconds = int(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_INTERVAL
    try:
        asyncio.run(main(seconds))
    except KeyboardInterrupt:
        print("stopped")
