"""Scan continuously and log every scan and near-miss to data/parity.db.

Run: uv run python scripts/watch.py            (all games every 120 s, near kick-off every 30 s)
     uv run python scripts/watch.py 60         (all games every 60 s)
     uv run python scripts/watch.py 120 20     (near kick-off every 20 s)

"Near kick-off" means starting within 90 minutes, when most gaps have appeared.
Stop with Ctrl+C. Read-only: never places bets.
"""

import asyncio
import sys
from datetime import UTC, datetime
from decimal import Decimal

import httpx
from scan import build_scanner, describe

from parity.alerts import Alerter
from parity.config import Settings
from parity.core.scanner import Opportunity
from parity.runner import Scanner
from parity.store import Store

DEFAULT_INTERVAL = 120
DEFAULT_HOT_INTERVAL = 30
# seconds after a scan to price each arb again: how long do gaps last?
PAPER_DELAYS = (2.0, 5.0, 15.0)


async def paper_trade(scanner: Scanner, store: Store, o: Opportunity, found_at: datetime) -> None:
    """Price the same bets again at each delay and log whether the arb survived."""
    waited = 0.0
    for delay in PAPER_DELAYS:
        await asyncio.sleep(delay - waited)
        waited = delay
        try:
            after = await scanner.recheck(o)
        except Exception as exc:
            print(f"  paper trade check failed: {short_error(exc)}")
            return
        store.record_paper(o, found_at, after, delay)
        verdict = "gone" if after is None else f"{after.profit_pct:+.2f}%"
        print(f"  paper: {o.profit_pct:+.2f}% -> {verdict} after {delay:.0f}s  {describe(o)}")


def short_error(exc: Exception) -> str:
    """One line: error type, the host involved if known, and the start of the message."""
    host = ""
    request = getattr(exc, "request", None)
    try:
        if request is not None:
            host = f" ({request.url.host})"
    except RuntimeError:
        pass
    text = str(exc).splitlines()[-1] if str(exc) else ""
    errors = getattr(exc, "errors", None)
    if callable(errors):  # pydantic: say which field and what value, not the docs link
        try:
            first = errors()[0]
            where = ".".join(str(x) for x in first.get("loc", ()))
            text = f"{first.get('msg')} at {where} (got {first.get('input')!r})"
        except Exception:
            pass
    if "api.betfair.com" in str(exc):
        host = " (api.betfair.com)"
    return f"{type(exc).__name__}{host}: {text[:200]}"


async def main(interval: int, hot_interval: int = DEFAULT_HOT_INTERVAL) -> None:
    settings = Settings()
    scanner = build_scanner(settings)
    store = Store()
    alerter = Alerter(settings.alert_webhook_url, Decimal(str(settings.min_profit_pct)))
    http = httpx.AsyncClient(timeout=10)
    hot_interval = min(hot_interval, interval)
    print(
        f"watching every {interval}s, games near kick-off every {hot_interval}s;"
        " logging to data/parity.db (Ctrl+C to stop)"
    )
    last_full = datetime.min
    pending: set[asyncio.Task[None]] = set()  # paper-trade checks in flight
    if alerter.url:
        print(f"phone alerts on for arbs >= {alerter.min_profit_pct}%")
    while True:
        started = datetime.now()
        hot_only = (started - last_full).total_seconds() < interval - 1
        try:
            for venue in scanner.venues:
                keep_alive = getattr(venue, "keep_alive", None)
                if keep_alive is not None:
                    await keep_alive()
            result = await scanner.run_once(hot_only=hot_only)
            if not hot_only:
                last_full = datetime.now()  # from when it finished: full scans can be slow
            if hot_only and not result.paired_markets:
                await asyncio.sleep(hot_interval)  # nothing kicking off soon
                continue
            store.record(result)
            best = result.best
            best_txt = f"best {best.profit_pct:+.2f}%" if best else "no prices"
            label = "near kick-off: " if hot_only else ""
            print(
                f"{started:%H:%M:%S}  {label}{result.paired_games} games, "
                f"{result.paired_markets} markets, {best_txt}, {len(result.arbs)} arbs"
            )
            took = (datetime.now() - started).total_seconds()
            if took > interval and result.seconds:
                parts = ", ".join(f"{v} {s:.0f}s" for v, s in sorted(result.seconds.items()))
                print(f"  slow scan ({took:.0f}s); pricing took {parts}")
            if scanner.ai_error:
                print(f"  AI name matching skipped: {scanner.ai_error}")
            elif result.ai is not None and result.ai.matched:
                print(f"  AI matched {result.ai.matched} new games")
            for o in result.arbs:
                print(f"  ARB {describe(o)}")
                task = asyncio.create_task(paper_trade(scanner, store, o, result.ts))
                pending.add(task)
                task.add_done_callback(pending.discard)
            for o in result.suspect:
                print(f"  SUSPECT (likely stale price) {describe(o)}")
            to_alert = alerter.select(result.arbs, datetime.now(UTC))
            if to_alert and await alerter.send(to_alert, http):
                print("  warning: could not send phone alert")
        except Exception as exc:  # keep watching through network blips
            print(f"{started:%H:%M:%S}  scan failed: {short_error(exc)}")
        elapsed = (datetime.now() - started).total_seconds()
        await asyncio.sleep(max(5.0, hot_interval - elapsed))


if __name__ == "__main__":
    seconds = int(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_INTERVAL
    hot = int(sys.argv[2]) if len(sys.argv) > 2 else DEFAULT_HOT_INTERVAL
    try:
        asyncio.run(main(seconds, hot))
    except KeyboardInterrupt:
        print("stopped")
