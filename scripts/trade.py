"""Scan and place orders on arbs between TRADING_VENUES (default Smarkets and Matchbook).

Run: uv run python scripts/trade.py              (scan every 30 s)
     uv run python scripts/trade.py 20 sequential (every 20 s, sequential legs)

TRADING_MODE in .env decides what happens (default off: the script refuses to start):
  paper  fills against live order books and places nothing. Needs no extra logins.
  live   REAL MONEY. Asks y/N for every arb, then re-prices before sending.
         Needs SMARKETS_USERNAME/PASSWORD (API trading enabled) and Matchbook login.
Caps: MAX_ARB_GBP per arb, MAX_DAY_GBP per day. Everything lands in data/parity.db
(executions, orders, skips). Stop with Ctrl+C.
"""

import asyncio
import sys
from datetime import datetime

import httpx
from scan import build_scanner, describe

from parity.config import Settings
from parity.runner import Scanner
from parity.trading.executor import STRATEGIES, Execution
from parity.trading.live import MatchbookOrders, SmarketsOrders
from parity.trading.log import TradeLog
from parity.trading.orders import OrderVenue
from parity.trading.paper import PaperVenue
from parity.trading.plan import Plan
from parity.trading.rails import Rails
from parity.trading.trader import Trader
from parity.venues.matchbook import BASE_URL as MATCHBOOK_URL
from parity.venues.smarkets import BASE_URL as SMARKETS_URL

DEFAULT_INTERVAL = 30


def order_venues(settings: Settings, scanner: Scanner, mode: str) -> dict[str, OrderVenue]:
    books = {v.name: v for v in scanner.venues}
    out: dict[str, OrderVenue] = {}
    for name in settings.trading_venue_set():
        book = books.get(name)
        if book is None:  # with_trading_venues() adds them, so only if VENUES was bypassed
            raise SystemExit(f"{name} is in TRADING_VENUES but not being scanned")
        if mode == "paper":
            out[name] = PaperVenue(book)
        elif name == "smarkets":
            if not settings.smarkets_username or not settings.smarkets_password:
                raise SystemExit("SMARKETS_USERNAME / SMARKETS_PASSWORD missing from .env")
            http = httpx.AsyncClient(base_url=SMARKETS_URL, timeout=10)
            out[name] = SmarketsOrders(
                http,
                book,
                settings.smarkets_username,
                settings.smarkets_password,  # type: ignore[arg-type]
            )
        elif name == "matchbook":
            http = httpx.AsyncClient(base_url=MATCHBOOK_URL, timeout=10)
            out[name] = MatchbookOrders(
                http,
                book,
                settings.matchbook_username,
                settings.matchbook_password,  # type: ignore[arg-type]
            )
        else:
            raise SystemExit(f"no live order placement for {name} yet")
    return out


def with_trading_venues(settings: Settings) -> list[str]:
    """Add any TRADING_VENUES missing from VENUES so they get scanned; returns those added."""
    scanned = [v.strip().lower() for v in settings.venues.split(",") if v.strip()]
    added = sorted(settings.trading_venue_set() - set(scanned))
    settings.venues = ",".join(scanned + added)
    return added


def show_plan(plan: Plan) -> str:
    legs = "\n".join(
        f"    {o.side} {o.selection} £{o.stake} @ {o.odds} on {o.venue}" for o in plan.orders
    )
    return (
        f"  {describe(plan.opportunity)}\n{legs}\n"
        f"    outlay £{plan.outlay}, profit £{plan.profit} ({plan.profit_pct:.2f}%)"
    )


async def ask(plan: Plan) -> bool:
    print("\nLIVE ORDER\n" + show_plan(plan))
    answer = await asyncio.to_thread(input, "  place it? [y/N] ")
    return answer.strip().lower() == "y"


def show_execution(ex: Execution) -> str:
    lines = [f"  {ex.status.upper()} in {ex.seconds * 1000:.0f} ms ({ex.strategy})"]
    for f in ex.fills:
        r = f.request
        lines.append(
            f"    {r.venue}: {r.side} £{r.stake} @ {r.odds} -> {f.status} £{f.matched}"
            f" ({f.latency_ms:.0f} ms){'  ' + f.error if f.error else ''}"
        )
    pnl = ", ".join(f"{k} £{v}" for k, v in ex.pnl.items())
    lines.append(f"    result if: {pnl or 'nothing matched'}")
    if ex.status in ("exposed", "unknown"):
        lines.append("    !! check open positions on the venues: this one is not hedged")
    return "\n".join(lines)


async def main(interval: int, strategy: str | None) -> None:
    settings = Settings()
    mode = settings.trading_mode.strip().lower()
    if mode not in ("paper", "live"):
        raise SystemExit("TRADING_MODE is off: set it to paper (or live) in .env")
    strategy = strategy or settings.trading_strategy
    if strategy not in STRATEGIES:
        raise SystemExit(f"strategy must be one of {STRATEGIES}")
    added = with_trading_venues(settings)
    if added:
        print(f"also scanning {', '.join(added)} (in TRADING_VENUES, not in VENUES)")
    scanner = build_scanner(settings)
    rails = Rails(
        mode=mode,
        max_arb=settings.max_arb_gbp,
        max_day=settings.max_day_gbp,
        venues=settings.trading_venue_set(),
        min_profit_pct=settings.trade_min_profit_pct,
    )
    log = TradeLog()
    trader = Trader(
        scanner,
        rails,
        order_venues(settings, scanner, mode),
        log,
        strategy,
        confirm=ask if mode == "live" else None,
        min_stake=settings.min_stake_gbp,
    )
    print(
        f"{mode.upper()} trading, {strategy}, every {interval}s on {sorted(rails.venues)}:"
        f" £{rails.max_arb}/arb, £{rails.max_day}/day"
        f" (£{log.spent_today(mode)} used today)"
    )
    while True:
        started = datetime.now()
        try:
            for venue in scanner.venues:
                keep_alive = getattr(venue, "keep_alive", None)
                if keep_alive is not None:
                    await keep_alive()
            result = await scanner.run_once()
            arbs = [o for o in result.arbs if trader.wants(o)]
            print(f"{started:%H:%M:%S}  {result.paired_markets} markets, {len(arbs)} arbs")
            for o in arbs:
                ex = await trader.handle(o)
                if ex is not None:
                    print(show_plan(ex.plan) + "\n" + show_execution(ex))
                elif trader.last_skip:
                    print(f"  skipped ({trader.last_skip}): {describe(o)}")
        except Exception as exc:
            print(f"{started:%H:%M:%S}  cycle failed: {type(exc).__name__}: {exc}"[:300])
        elapsed = (datetime.now() - started).total_seconds()
        await asyncio.sleep(max(5.0, interval - elapsed))


if __name__ == "__main__":
    seconds = int(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_INTERVAL
    chosen = sys.argv[2] if len(sys.argv) > 2 else None
    try:
        asyncio.run(main(seconds, chosen))
    except KeyboardInterrupt:
        print("stopped")
