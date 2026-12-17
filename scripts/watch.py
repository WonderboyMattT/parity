"""Scan continuously and log every scan and near-miss to data/parity.db.

Run: uv run python scripts/watch.py            (every 120 s)
     uv run python scripts/watch.py 60         (every 60 s)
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
from parity.store import Store

DEFAULT_INTERVAL = 120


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


async def main(interval: int) -> None:
    settings = Settings()
    scanner = build_scanner(settings)
    store = Store()
    alerter = Alerter(settings.alert_webhook_url, Decimal(str(settings.min_profit_pct)))
    http = httpx.AsyncClient(timeout=10)
    print(f"watching every {interval}s; logging to data/parity.db (Ctrl+C to stop)")
    if alerter.url:
        print(f"phone alerts on for arbs >= {alerter.min_profit_pct}%")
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
            for o in result.suspect:
                print(f"  SUSPECT (likely stale price) {describe(o)}")
            to_alert = alerter.select(result.arbs, datetime.now(UTC))
            if to_alert and await alerter.send(to_alert, http):
                print("  warning: could not send phone alert")
        except Exception as exc:  # keep watching through network blips
            print(f"{started:%H:%M:%S}  scan failed: {short_error(exc)}")
        elapsed = (datetime.now() - started).total_seconds()
        await asyncio.sleep(max(5.0, interval - elapsed))


if __name__ == "__main__":
    seconds = int(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_INTERVAL
    try:
        asyncio.run(main(seconds))
    except KeyboardInterrupt:
        print("stopped")
