import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

from test_runner import FakeVenue, scanner

from parity.board import Pace, Plan, PriceBoard, Tier, WorkerStats, venue_worker
from parity.core.models import Quote


def quote(venue: str, mid: str, sel: str, ts: datetime) -> Quote:
    return Quote(venue=venue, venue_market_id=mid, selection=sel, back_price=D("2"), ts=ts)


def test_board_keeps_latest_and_drops_markets_that_come_back_empty() -> None:
    now = datetime.now(UTC)
    board = PriceBoard()
    board.update(
        "smarkets",
        ["m1", "m2"],
        [quote("smarkets", "m1", "over", now), quote("smarkets", "m2", "over", now)],
    )
    board.update("smarkets", ["m2"], [])  # suspended: its old price must not linger
    assert board.get(("smarkets", "m1", "over")) is not None
    assert board.get(("smarkets", "m2", "over")) is None


def test_fresh_leaves_out_old_prices() -> None:
    now = datetime.now(UTC)
    board = PriceBoard()
    board.update(
        "a",
        ["m1", "m2"],
        [quote("a", "m1", "over", now - timedelta(minutes=5)), quote("a", "m2", "over", now)],
    )
    assert [q.venue_market_id for q in board.fresh(timedelta(seconds=90), now)] == ["m2"]


async def test_workers_fill_board_and_checker_finds_arb() -> None:
    a = FakeVenue("betfair", "b1", over="2.05", under="1.7")
    b = FakeVenue("smarkets", "s1", over="1.8", under="2.05")
    s = scanner([a, b])
    plan, board = Plan(), PriceBoard()
    plan.set(s, await s.prepare())
    assert plan.ids == {"betfair": ["b1"], "smarkets": ["s1"]}
    pace = Pace((Tier(timedelta(minutes=30), 0, 100),), full_every=0)
    tasks = [
        asyncio.create_task(venue_worker(v, plan, board, WorkerStats(), pace, idle=0.01))
        for v in (a, b)
    ]
    await asyncio.sleep(0.05)
    for t in tasks:
        t.cancel()
    result = s.finish(plan.prep, board.fresh(timedelta(days=30), datetime.now(UTC)))  # type: ignore[arg-type]
    assert result.arbs and result.arbs[0].profit_pct > 0
    assert a.quote_calls > 1  # keeps going round


async def test_slow_venue_does_not_hold_up_fast_one() -> None:
    a = FakeVenue("betfair", "b1", over="1.9", under="1.9")
    b = FakeVenue("smarkets", "s1", over="1.9", under="1.9")
    slow = b.get_quotes

    async def stuck(ids: list[str]) -> list[Quote]:
        await asyncio.sleep(10)
        return await slow(ids)

    b.get_quotes = stuck  # type: ignore[method-assign]
    s = scanner([a, b])
    plan, board = Plan(), PriceBoard()
    plan.set(s, await s.prepare())
    pace = Pace((Tier(timedelta(minutes=30), 0, 100),), full_every=0)
    tasks = [
        asyncio.create_task(venue_worker(v, plan, board, WorkerStats(), pace, idle=0.01))
        for v in (a, b)
    ]
    await asyncio.sleep(0.05)
    for t in tasks:
        t.cancel()
    assert a.quote_calls > 1
    assert board.get(("betfair", "b1", "over")) is not None
    assert board.get(("smarkets", "s1", "over")) is None


async def test_worker_survives_errors() -> None:
    a = FakeVenue("betfair", "b1", over="1.9", under="1.9")
    s = scanner([a, FakeVenue("smarkets", "s1", over="1.9", under="1.9")])

    async def broken(ids: list[str]) -> list[Quote]:
        raise RuntimeError("network blip")

    a.get_quotes = broken  # type: ignore[method-assign]
    plan, board, stats = Plan(), PriceBoard(), WorkerStats()
    plan.set(s, await s.prepare())
    task = asyncio.create_task(
        venue_worker(
            a,
            plan,
            board,
            stats,
            Pace((Tier(timedelta(minutes=30), 0, 100),), full_every=0),
            idle=0.01,
        )
    )
    await asyncio.sleep(0.05)
    task.cancel()
    assert stats.errors == 1 and "network blip" in stats.last_error


async def test_tiers_put_soonest_games_first_and_respect_caps() -> None:
    from parity.core.models import VenueMarket

    a = FakeVenue("betfair", "b1", over="1.9", under="1.9")
    b = FakeVenue("smarkets", "s1", over="1.9", under="1.9")
    s = scanner([a, b])
    prep = await s.prepare()
    soon = datetime.now(UTC) + timedelta(minutes=10)
    prep.pairs = [
        tuple(
            VenueMarket(
                **{**m.model_dump(), "event": m.event.model_copy(update={"starts_at": soon})}
            )
            for m in p
        )  # type: ignore[misc]
        for p in prep.pairs
    ]
    plan = Plan()
    near = Pace((Tier(timedelta(minutes=30), 1, 100), Tier(timedelta(hours=2), 5, 100)), 60)
    plan.set(s, prep, {"betfair": near, "smarkets": near})
    assert plan.tiers["betfair"] == [["b1"], []]
    capped = Pace((Tier(timedelta(minutes=30), 1, 0), Tier(timedelta(hours=2), 5, 100)), 60)
    plan.set(s, prep, {"betfair": capped, "smarkets": capped})
    assert plan.tiers["betfair"] == [[], ["b1"]]  # over the cap: drops to the next tier
