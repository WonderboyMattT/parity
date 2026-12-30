"""Price board version of watch.py: each venue prices nonstop at its own pace.

Run: uv run python scripts/live.py

Betfair and Smarkets reprice games near kick-off every few seconds and work through
everything else in between; Matchbook goes slower because it bills requests. Every
2 seconds the checker pairs up the freshest prices, so a slow venue only slows itself.
Same database, alerts and paper trading as watch.py. Stop with Ctrl+C.
Read-only: never places bets.
"""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
from scan import build_scanner, describe
from watch import paper_trade, short_error

from parity.alerts import Alerter
from parity.board import DEFAULT_PACE, PACES, Plan, PriceBoard, WorkerStats, venue_worker
from parity.commission import betfair_rate
from parity.config import Settings
from parity.core.scanner import Opportunity
from parity.costs import FREE_BELOW, WARN_AT, monthly_cost, projected_month
from parity.delaycheck import SAMPLE_EVERY, TRACK_FOR, Sample, judge
from parity.runner import ScanResult
from parity.store import Store

CHECK_EVERY = 2.0  # seconds between comparisons of the board
PLAN_EVERY = 60.0  # seconds between rebuilding the list of games to price
RECORD_EVERY = 30.0  # seconds between scan rows in the database (new arbs go in at once)
STATUS_EVERY = 300.0  # seconds between status lines
MAX_AGE = timedelta(seconds=90)  # older prices are left out of comparisons
# an arb with a leg older than this is priced again before it counts: an old price on
# one venue against a fresh one on another is the usual false arb
CONFIRM_OLDER_THAN = 10.0
# the same arb flickering on and off is reported again only after this long, or if its
# profit has moved by more than REPORT_MOVE points
REPORT_AGAIN_AFTER = 1800.0
REPORT_MOVE = Decimal("0.25")


def arb_key(o: Opportunity) -> tuple[object, ...]:
    venues = tuple(sorted(f"{leg.venue}:{leg.selection}:{leg.side}" for leg in o.legs))
    return (o.event.home, o.event.away, o.event.starts_at, o.market_type, o.line, venues)


def ages(o: Opportunity, board: PriceBoard, now: datetime) -> dict[str, float]:
    out = {}
    for leg in o.legs:
        q = board.get((leg.venue, leg.venue_market_id, leg.selection))
        if q is not None:
            out[leg.venue] = (now - q.ts).total_seconds()
    return out


def leg_ages(o: Opportunity, board: PriceBoard, now: datetime) -> str:
    return ", ".join(f"{v} {s:.0f}s" for v, s in ages(o, board, now).items())


async def keep_plan(scanner, plan: Plan) -> None:  # type: ignore[no-untyped-def]
    while True:
        try:
            for venue in scanner.venues:
                keep_alive = getattr(venue, "keep_alive", None)
                if keep_alive is not None:
                    await keep_alive()
            plan.set(scanner, await scanner.prepare())
            if scanner.ai_error:
                print(f"  AI name matching skipped: {scanner.ai_error}")
        except Exception as exc:
            print(f"{datetime.now():%H:%M:%S}  game list refresh failed: {short_error(exc)}")
        await asyncio.sleep(PLAN_EVERY)


def only_copy() -> object:
    """Exit with a clear message if another live.py is already running."""
    import fcntl
    import sys
    from pathlib import Path

    path = Path("data/live.lock")
    path.parent.mkdir(exist_ok=True)
    handle = path.open("w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("another live.py is already running (in another window?): stop it first")
        sys.exit(1)
    return handle  # keep it open: the lock lasts as long as this program


async def main() -> None:
    lock = only_copy()  # noqa: F841
    settings = Settings()
    scanner = build_scanner(settings)
    store = Store()
    alerter = Alerter(settings.alert_webhook_url, Decimal(str(settings.min_profit_pct)))
    http = httpx.AsyncClient(timeout=10)
    board, plan = PriceBoard(), Plan()
    stats = {v.name: WorkerStats() for v in scanner.venues}
    print("live price board; logging to data/parity.db (Ctrl+C to stop)")
    if settings.betfair_commission is not None:
        print(
            f"note: BETFAIR_COMMISSION={settings.betfair_commission} in .env overrides the"
            " built-in Betfair rate (6% to 31 Dec, 2% from 1 Jan). Delete that line to use it."
        )
    else:
        print(f"Betfair commission today: {betfair_rate():.0%} (2% from 1 Jan, automatically)")
    if alerter.url:
        print(f"phone alerts on for arbs >= {alerter.min_profit_pct}%")

    tasks = [asyncio.create_task(keep_plan(scanner, plan))]
    for v in scanner.venues:
        pace = PACES.get(v.name, DEFAULT_PACE)
        tasks.append(asyncio.create_task(venue_worker(v, plan, board, stats[v.name], pace)))

    pending: set[asyncio.Task[None]] = set()
    live: set[tuple[object, ...]] = set()  # arbs on the board at the last check
    dropped = 0  # arbs from an old price that were gone when priced again
    reported: dict[tuple[object, ...], tuple[float, Decimal]] = {}  # key -> (when, pct)

    async def report(o: Opportunity, found_at: datetime, note: str) -> None:
        print(f"{datetime.now():%H:%M:%S}  ARB {describe(o)}  [{note}]")
        task = asyncio.create_task(paper_trade(scanner, store, o, found_at))
        pending.add(task)
        task.add_done_callback(pending.discard)
        to_alert = alerter.select([o], datetime.now(UTC))
        if to_alert and await alerter.send(to_alert, http):
            print("  warning: could not send phone alert")

    tracking: set[tuple[object, ...]] = set()
    by_id = {(m.venue, m.venue_market_id): m for m in scanner.markets}

    async def check_betfair(o: Opportunity, found_at: datetime) -> None:
        """Watch the board for 7 minutes, then judge the gap from later delayed prices."""
        bf = next(leg for leg in o.legs if leg.venue == "betfair")
        other = next(leg for leg in o.legs if leg.venue != "betfair")
        samples: list[Sample] = []
        end = loop.time() + TRACK_FOR.total_seconds()
        while loop.time() < end:
            qb = board.get((bf.venue, bf.venue_market_id, bf.selection))
            qo = board.get((other.venue, other.venue_market_id, other.selection))
            samples.append(
                Sample(
                    None if qb is None else qb.ts,
                    None if qb is None else (qb.back_price if bf.side == "back" else qb.lay_price),
                    None if qo is None else qo.ts,
                    None
                    if qo is None
                    else (qo.back_price if other.side == "back" else qo.lay_price),
                )
            )
            await asyncio.sleep(SAMPLE_EVERY)
        markets = {(m.venue, m.venue_market_id): m for m in scanner.markets} or by_id
        mb = markets.get((bf.venue, bf.venue_market_id))
        mo = markets.get((other.venue, other.venue_market_id))
        if mb is None or mo is None:
            return
        v = judge(found_at, samples, o.kind, o.legs[0] is bf, mb.commission, mo.commission)
        store.record_betfair_check(o, found_at, v.verdict, v.pct, v.decidable)
        extra = f" at {v.pct:+.2f}%" if v.pct is not None else ""
        print(f"  Betfair check: {v.verdict}{extra}  {describe(o)}")

    async def confirm(o: Opportunity, note: str) -> None:
        nonlocal dropped
        try:
            fresh = await scanner.recheck(o)
        except Exception as exc:
            print(f"  confirm check failed: {short_error(exc)}")
            return
        if fresh is None or fresh.profit_pct <= 0:
            dropped += 1
            return
        await report(fresh, datetime.now(UTC), f"{note}; confirmed with fresh prices")

    last_record = last_status = 0.0
    loop = asyncio.get_running_loop()
    while True:
        await asyncio.sleep(CHECK_EVERY)
        if plan.prep is None:
            continue
        now = datetime.now(UTC)
        try:
            result: ScanResult = scanner.finish(plan.prep, board.fresh(MAX_AGE, now), ts=now)
        except Exception as exc:
            print(f"{datetime.now():%H:%M:%S}  check failed: {short_error(exc)}")
            continue
        keys = {arb_key(o): o for o in result.arbs}
        t = loop.time()
        new = []
        for k, o in keys.items():
            if k in live:
                continue
            last = reported.get(k)
            if (
                last
                and t - last[0] < REPORT_AGAIN_AFTER
                and abs(o.profit_pct - last[1]) <= REPORT_MOVE
            ):
                continue  # the same arb back after a flicker: already reported
            reported[k] = (t, o.profit_pct)
            new.append(o)
        live = set(keys)
        if new or t - last_record >= RECORD_EVERY:
            store.record(result)
            last_record = t
        for o in new:
            k = arb_key(o)
            two_venues = len(o.legs) == 2 and len({leg.venue for leg in o.legs}) == 2
            if two_venues and "betfair" in {leg.venue for leg in o.legs} and k not in tracking:
                tracking.add(k)
                checker = asyncio.create_task(check_betfair(o, now))
                pending.add(checker)
                checker.add_done_callback(pending.discard)
                checker.add_done_callback(lambda _t, k=k: tracking.discard(k))
            note = leg_ages(o, board, now)
            if max(ages(o, board, now).values(), default=0) > CONFIRM_OLDER_THAN:
                task = asyncio.create_task(confirm(o, note))
            else:
                task = asyncio.create_task(report(o, now, note))
            pending.add(task)
            task.add_done_callback(pending.discard)
        if t - last_status >= STATUS_EVERY:
            last_status = t
            parts = []
            for name, st in stats.items():
                hot = len(plan.hot.get(name, []))
                tiers = plan.tiers.get(name, [])
                pace = PACES.get(name, DEFAULT_PACE)
                fast = ", ".join(
                    f"{len(ids)} within {tier.within.total_seconds() / 60:.0f} min"
                    f" every {tier.every:.0f}s"
                    for tier, ids in zip(pace.tiers, tiers, strict=False)
                )
                lap = f"rest every {st.seconds:.0f}s" if st.rounds else "first pass running"
                err = f", {st.errors} errors (last: {st.last_error})" if st.errors else ""
                gap = f", slowest near kick-off refresh {st.worst_hot_gap:.0f}s" if hot else ""
                st.worst_hot_gap = 0.0
                st.errors, st.last_error = 0, ""  # each status line covers its own 5 minutes
                venue = next(v for v in scanner.venues if v.name == name)
                waits = getattr(venue, "rate_limited", 0)
                if waits:
                    gap += f", told to slow down {waits} times"
                    venue.rate_limited = 0  # type: ignore[attr-defined]
                requests = getattr(venue, "requests", None)
                if requests is not None:
                    store.record_requests(name, requests)
                    venue.requests = 0  # type: ignore[attr-defined]
                    so_far = store.requests_this_month(name)
                    month = projected_month(so_far, datetime.now(UTC))
                    cost = monthly_cost(month)
                    gap += (
                        f", {requests} requests; {so_far:,} this month, heading for"
                        f" {month / 1e6:.2f}M (£{cost:.0f}; free under 1M)"
                    )
                    if month >= FREE_BELOW * WARN_AT:
                        gap += "  WARNING: heading for Matchbook's 1M free limit"
                parts.append(f"{name}: {fast}; {lap}{gap}{err}")
            best = result.best
            best_txt = f"best {best.profit_pct:+.2f}%" if best else "no prices yet"
            old = f", {dropped} from old prices gone when rechecked" if dropped else ""
            print(
                f"{datetime.now():%H:%M:%S}  {result.paired_games} games, {best_txt}, "
                f"{len(result.arbs)} arbs{old} | " + "; ".join(parts)
            )
        for task in tasks:
            if task.done() and task.exception():
                raise task.exception()  # type: ignore[misc]


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("stopped")
