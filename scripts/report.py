"""Summarise what the watcher has logged in data/parity.db.

Run: uv run python scripts/report.py              (summary)
     uv run python scripts/report.py Levski       (every sighting for games matching a name)
"""

import json
import sqlite3
import sys
from datetime import UTC, datetime
from decimal import Decimal

from parity.bankroll import Arb, Taken, simulate
from parity.commission import BEFORE, NEW_RATE
from parity.config import Settings
from parity.core.arb import back_back_margin, back_lay_margin
from parity.core.labels import market_label, selection_label
from parity.core.sizing import max_stake, outlay
from parity.costs import monthly_cost, projected_month
from parity.runner import MAX_PLAUSIBLE_PCT
from parity.store import DEFAULT_PATH, Store
from parity.venues.smarkets import SmarketsAdapter

TOP = 15
TARGET_PER_MONTH = 300.0  # Matt's minimum for this to be worthwhile

SCORE_DELAY = 5.0  # a gap counts only if still profitable this many seconds later


WHAT_IF_BETFAIR = NEW_RATE  # Matt's Basic plan from 1 Jan 2027


def rates_at(betfair: Decimal, settings: Settings) -> dict[str, Decimal]:
    return {
        "betfair": betfair,
        "smarkets": SmarketsAdapter.commission,
        "matchbook": settings.matchbook_commission,
    }


def margin_of(kind: str, legs: list[dict[str, str]], rates: dict[str, Decimal]) -> Decimal:
    """Profit % of two logged legs (back leg first) at these commission rates."""
    odds = [(Decimal(x["odds"]), rates[x["venue"]]) for x in legs]
    if kind == "back_back":
        return back_back_margin(odds)
    (bo, bc), (lo, lc) = odds
    return back_lay_margin(bo, bc, lo, lc)


def scorecard_new_rate(
    db: sqlite3.Connection, settings: Settings, days: int, data_cost: float
) -> None:
    """The Betfair line of the scorecard, redone at the 2% rate, same recheck rules.

    Rechecks logged since this change carry their odds and are redone exactly. Older ones
    only have the odds when found, so the commission change is worked out from those and
    added to the rechecked profit (an estimate: fine while odds hold, as they did if the
    gap survived). Lines never rechecked because they weren't arbs at 6% aren't counted.
    """
    old, new = rates_at(BEFORE, settings), rates_at(NEW_RATE, settings)
    rows = db.execute(
        "SELECT p.found_at, p.home, p.away, p.starts_at, p.market_type, p.line, p.kind,"
        " CAST(p.pct_found AS REAL), CAST(p.pct_after AS REAL),"
        " CAST(p.profit_found AS REAL), CAST(p.profit_after AS REAL),"
        " p.legs_found, p.legs_after,"
        " (SELECT o.legs FROM opportunities o WHERE o.home = p.home AND o.away = p.away"
        "   AND o.starts_at = p.starts_at AND o.kind = p.kind"
        "   AND COALESCE(o.line, '') = COALESCE(p.line, '') AND o.ts <= p.found_at"
        "   AND COALESCE(o.market_type, '') = p.market_type ORDER BY o.ts DESC LIMIT 1)"
        " FROM paper p WHERE p.delay = ? AND p.venues LIKE '%betfair%'"
        " AND COALESCE(p.stale, '') = '' AND p.pct_after IS NOT NULL",
        (SCORE_DELAY,),
    ).fetchall()
    best: dict[tuple[str, ...], tuple[float, float]] = {}
    estimated = 0
    for (
        _f,
        home,
        away,
        starts,
        mtype,
        line,
        kind,
        pct_f,
        pct_a,
        prof_f,
        prof_a,
        legs_f,
        legs_a,
        opp_legs,
    ) in rows:
        try:
            if legs_f and legs_a:
                found = margin_of(kind, json.loads(legs_f), new)
                after = margin_of(kind, json.loads(legs_a), new)
                pct = float(min(found, after))
            elif opp_legs:
                legs = json.loads(opp_legs)
                shift = float(margin_of(kind, legs, new) - margin_of(kind, legs, old))
                pct = min(pct_f, pct_a) + shift
                estimated += 1
            else:
                continue
        except (KeyError, ArithmeticError, ValueError, TypeError):
            continue
        if not 0 < pct <= float(MAX_PLAUSIBLE_PCT):
            continue
        # money staked, from the 6% figures (it barely moves with commission)
        base_pct, base_profit = (pct_f, prof_f) if prof_f else (pct_a, prof_a)
        if not base_pct or base_profit is None:
            continue
        staked = base_profit / (base_pct / 100)
        profit = staked * pct / 100
        key = (home, away, starts, mtype, str(line))
        if key not in best or profit > best[key][0]:
            best[key] = (profit, staked)
    total = sum(p for p, _ in best.values())
    staked = sum(s for _, s in best.values())
    per_day = total / days if days else 0.0
    monthly = per_day * 30 - data_cost
    print(
        f"  with a Betfair leg, at the {NEW_RATE:.0%} Basic rate from 1 Jan: {len(best)} gaps,"
        f" £{total:.2f} (£{per_day:.2f}/day), monthly pace"
        f" {'-' if monthly < 0 else '+'}£{abs(monthly):.0f}"
        + (f"; returns {total / staked:.2%}" if staked else "")
    )
    note = f"{estimated} of the rechecks estimated from odds when found; " if estimated else ""
    print(
        f"    ({note}lines that only become arbs at {NEW_RATE:.0%} were never rechecked and"
        " aren't counted; Betfair prices still delayed)"
    )


def commission_what_if(db: sqlite3.Connection, settings: Settings) -> None:
    """Betfair arbs recomputed at a lower Betfair commission, from the logged odds.

    Near misses down to -3% are logged, so lines that only become arbs at the lower
    rate are counted too. Prices are still from the delayed key.
    """
    now = BEFORE  # the rate when these lines were logged
    rates = rates_at(WHAT_IF_BETFAIR, settings)
    # The same line is logged on every scan, usually at the same odds: collapse those
    # repeats in SQL rather than parsing every row in Python (which was slow).
    rows = db.execute(
        "SELECT home, away, starts_at, COALESCE(market_type, ''), line, kind,"
        " MAX(CAST(profit_pct AS REAL)),"
        " json_extract(legs, '$[0].venue'), json_extract(legs, '$[0].odds'),"
        " json_extract(legs, '$[1].venue'), json_extract(legs, '$[1].odds')"
        " FROM opportunities"
        " WHERE legs LIKE '%\"betfair\"%' AND COALESCE(stale, '') = ''"
        " GROUP BY 1, 2, 3, 4, 5, 6, 8, 9, 10, 11"
    ).fetchall()
    before: dict[tuple[str, ...], float] = {}
    after: dict[tuple[str, ...], float] = {}
    for home, away, starts, mtype, line, kind, pct, v1, o1, v2, o2 in rows:
        try:
            odds = [(Decimal(o1), rates[v1]), (Decimal(o2), rates[v2])]
        except (KeyError, ArithmeticError, TypeError):
            continue
        if kind == "back_back":
            new = back_back_margin(odds)
        else:
            (bo, bc), (lo, lc) = odds
            new = back_lay_margin(bo, bc, lo, lc)
        key = (home, away, starts, mtype, str(line))
        before[key] = max(before.get(key, -99.0), pct)
        after[key] = max(after.get(key, -99.0), float(new))
    ok = float(MAX_PLAUSIBLE_PCT)
    arbs_now = [k for k, v in before.items() if 0 < v <= ok]
    arbs_then = [k for k, v in after.items() if 0 < v <= ok]
    print(
        f"\nwhat if Betfair commission were {WHAT_IF_BETFAIR:.0%} instead of {now:.0%}"
        " (same logged odds; Betfair prices still delayed):"
    )
    if not before:
        print("  no Betfair lines logged yet")
        return
    gain = [after[k] - before[k] for k in arbs_then]
    avg = sum(gain) / len(gain) if gain else 0.0
    print(
        f"  {len(arbs_now)} lines were arbs at {now:.0%}; {len(arbs_then)} would be at"
        f" {WHAT_IF_BETFAIR:.0%}, about {avg:.2f} points better each"
    )


def betfair_checks(db: sqlite3.Connection) -> None:
    """Gaps with a Betfair leg, judged later from the delayed key (see parity.delaycheck)."""
    rows = db.execute(
        "SELECT home, away, starts_at, market_type, line, verdict, CAST(pct_real AS REAL),"
        " CAST(outlay_found AS REAL), COALESCE(stale, '') FROM betfair_checks"
    ).fetchall()
    print("\nBetfair gaps checked against later delayed prices (live.py, no extra requests):")
    if not rows:
        print("  nothing yet: live.py checks each Betfair gap for 7 minutes after it appears")
        return
    lines: dict[tuple[str, ...], tuple[str, float, float, str]] = {}
    rank = {"real": 2, "not seen": 1, "unclear": 0}
    for home, away, starts, mtype, line, verdict, pct, staked, stale in rows:
        key = (home, away, starts, mtype, str(line))
        new = (verdict, pct or 0.0, staked or 0.0, stale)
        old = lines.get(key)
        if old is None or (rank[verdict], new[1]) > (rank[old[0]], old[1]):
            lines[key] = new
    for label, keep in (("not flagged", False), ("flagged likely stale", True)):
        group = [v for v in lines.values() if bool(v[3]) == keep]
        if not group:
            continue
        real = [v for v in group if v[0] == "real"]
        worth = sum(v[1] / 100 * v[2] for v in real)
        counts = {k: sum(1 for v in group if v[0] == k) for k in ("real", "not seen", "unclear")}
        print(
            f"  {label}: {len(group)} lines - {counts['real']} real, {counts['not seen']}"
            f" not seen, {counts['unclear']} unclear; real ones worth about £{worth:.2f}"
        )
    print(
        "  real = Betfair's own later prices show the gap was there at some moment after"
        " the alert; not seen = never confirmed, though it may have flashed briefly"
    )


def scorecard(db: sqlite3.Connection) -> None:
    """Progress against the monthly target, from gaps that survived the recheck.

    Each game/market/line counts once. A gap is valued at the lower of its profit when
    found and when rechecked: a gap that *grows* on recheck usually means one price froze
    (Betfair's delayed key) while the other venue moved, not a bigger opportunity. Rechecks
    above the 5% plausibility cap are left out for the same reason. Arbs with a Betfair
    leg are shown apart: Betfair prices are delayed until the live key.
    """
    rows = db.execute(
        "SELECT found_at, home, away, starts_at, COALESCE(market_type, ''), line, venues,"
        " MIN(CAST(pct_after AS REAL), CAST(pct_found AS REAL)),"
        " MIN(CAST(profit_after AS REAL), COALESCE(CAST(profit_found AS REAL), 1e9)),"
        " COALESCE(stale, '')"
        " FROM paper WHERE delay = ? AND CAST(pct_after AS REAL) > 0"
        " AND CAST(pct_after AS REAL) <= ? AND profit_after IS NOT NULL",
        (SCORE_DELAY, float(MAX_PLAUSIBLE_PCT)),
    ).fetchall()
    # only days since rechecks began: gaps can't have been counted before then
    first = db.execute("SELECT MIN(found_at) FROM paper WHERE delay = ?", (SCORE_DELAY,))
    since = first.fetchone()[0]
    days = (
        {r[0][:10] for r in db.execute("SELECT ts FROM scans WHERE ts >= ?", (since,))}
        if since
        else set()
    )
    now = datetime.now(UTC)
    gets = Store(DEFAULT_PATH).requests_this_month("matchbook", now)
    month_gets = projected_month(gets, now)
    data_cost = monthly_cost(month_gets)
    need = TARGET_PER_MONTH + data_cost
    print(
        f"scorecard: target £{TARGET_PER_MONTH:.0f}/month after Matchbook data, from gaps"
        f" still there after {SCORE_DELAY:.0f}s"
    )
    print(
        f"  Matchbook data: {gets:,} GETs logged by live.py this month, heading for"
        f" {month_gets / 1e6:.2f}M = £{data_cost:.0f} (free under 1M; £100 per full million"
        " above that is our reading of Matchbook's pricing)"
    )
    print(f"  based on {len(days)} days of scanning with rechecks (since {(since or '-')[:10]})")
    groups: dict[str, dict[tuple[str, ...], tuple[float, float]]] = {
        "Smarkets v Matchbook": {},
        "with a Betfair leg (delayed prices)": {},
    }
    for _found, home, away, starts, mtype, line, venues, pct, profit, stale in rows:
        if stale:
            continue
        label = (
            "with a Betfair leg (delayed prices)"
            if "betfair" in venues
            else ("Smarkets v Matchbook")
        )
        key = (home, away, starts, mtype, str(line))
        staked = profit / (pct / 100) if pct else 0.0
        best = groups[label].get(key)
        if best is None or profit > best[0]:
            groups[label][key] = (profit, staked)
    for label, gaps in groups.items():
        profit = sum(p for p, _ in gaps.values())
        staked = sum(s for _, s in gaps.values())
        per_day = profit / len(days) if days else 0.0
        monthly = per_day * 30 - data_cost
        line_ = (
            f"  {label}: {len(gaps)} gaps, £{profit:.2f} (£{per_day:.2f}/day),"
            f" monthly pace {'-' if monthly < 0 else '+'}£{abs(monthly):.0f}"
        )
        if staked and profit:
            ret = profit / staked
            stake_day = need / 30 / ret
            line_ += f"; returns {ret:.2%}, so £{stake_day:,.0f} staked a day to hit target"
        print(line_)
    scorecard_new_rate(db, Settings(), len(days), data_cost)


def detail(db: sqlite3.Connection, name: str, limit: int = 40) -> None:
    """Every logged sighting (best first) for games whose home or away team contains name."""
    rows = db.execute(
        """
        SELECT ts, home, away, starts_at, line, kind, CAST(profit_pct AS REAL), legs,
               COALESCE(market_type, '')
        FROM opportunities WHERE home LIKE ? OR away LIKE ?
        ORDER BY CAST(profit_pct AS REAL) DESC, ts LIMIT ?
        """,
        (f"%{name}%", f"%{name}%", limit),
    ).fetchall()
    if not rows:
        print(f"nothing logged for a team matching {name!r}")
    for ts, home, away, starts_at, line, kind, profit, legs, mtype in rows:
        print(
            f"{profit:+.2f}%  seen {ts[11:19]}  {home} v {away}"
            f" (ko {starts_at[11:16]}) {market_label(mtype, line)} {kind}"
        )
        for leg in json.loads(legs):
            pick = selection_label(leg["selection"], mtype, line, home, away)
            print(
                f"    {leg['side']} {pick} @ {leg['odds']} on {leg['venue']}"
                f" (£{leg['size']} avail, market {leg['market']})"
            )


def value_summary(db: sqlite3.Connection, bankroll: float = 0) -> None:
    """What the plausible arbs were worth: each game/market/line counted once, at its best £.

    back_back and back_lay on the same line share a leg's liquidity, so only the better
    of the two counts.
    """
    rows = db.execute(
        """
        SELECT ts, home, away, starts_at, line, kind,
               CAST(profit_pct AS REAL), legs, depth_outlay, depth_profit,
               COALESCE(market_type, '')
        FROM opportunities
        WHERE CAST(profit_pct AS REAL) > 0 AND CAST(profit_pct AS REAL) <= ?
          AND COALESCE(stale, '') = ''
        """,
        (float(MAX_PLAUSIBLE_PCT),),
    ).fetchall()
    flagged = db.execute(
        "SELECT COUNT(DISTINCT home || away || starts_at || COALESCE(market_type, '') || line)"
        " FROM opportunities WHERE CAST(profit_pct AS REAL) > 0 AND COALESCE(stale, '') != ''"
    ).fetchone()[0]
    best: dict[tuple[str, ...], Arb] = {}
    betfair_leg: dict[tuple[str, ...], bool] = {}
    for ts, home, away, starts_at, line, kind, pct, legs, d_outlay, d_profit, mtype in rows:
        if d_outlay is not None and d_profit is not None:
            # walked down the order books at scan time
            tied_up, pounds = float(d_outlay), float(d_profit)
        else:  # older rows: top-of-book estimate
            parsed = json.loads(legs)
            tied_up = float(outlay(kind, parsed, max_stake(kind, parsed)))
            pounds = tied_up * pct / 100
        key = (home, away, starts_at, mtype, str(line))
        arb = Arb(_time(ts), _time(starts_at), pounds, tied_up)
        if key not in best or pounds > best[key].pounds:
            best[key] = arb
            betfair_leg[key] = any(leg["venue"] == "betfair" for leg in json.loads(legs))
    cap = f", with a £{bankroll:.0f} bankroll" if bankroll else ""
    print(f"\nplausible arbs (0-5%), each game/market/line once at its best size{cap}:")
    if flagged:
        print(f"  ({flagged} lines left out: Betfair out of line with Smarkets and Matchbook)")
    if not best:
        print("  none yet")
        return
    taken, peak = simulate(list(best.values()), bankroll)
    delayed = {id(best[k]) for k, bf in betfair_leg.items() if bf}
    days: dict[str, list[Taken]] = {}
    for t in taken:
        days.setdefault(f"{t.arb.seen:%Y-%m-%d}", []).append(t)
    for day in sorted(days):
        found = days[day]
        total = sum(t.pounds for t in found)
        staked = sum(t.staked for t in found)
        biggest = max(t.staked for t in found)
        ret = total / staked * 100 if staked else 0.0
        clean = sum(t.pounds for t in found if id(t.arb) not in delayed)
        print(
            f"  {day}: {len(found)} arbs, about £{total:.2f} profit on £{staked:.0f} staked"
            f" ({ret:.2f}% return; biggest single arb needed £{biggest:.0f})"
            f"\n      £{clean:.2f} of it with no Betfair leg (Betfair prices are delayed)"
        )
    print(f"  most money tied up at once (until games settled): £{peak:.0f}")
    if bankroll:
        missed = sum(t.arb.pounds - t.pounds for t in taken)
        print(f"  profit missed because the bankroll was busy or too small: £{missed:.2f}")


def paper_summary(db: sqlite3.Connection) -> None:
    """How many arbs were still there when the same bets were priced again seconds later."""
    rows = db.execute(
        "SELECT venues, CAST(pct_found AS REAL), CAST(pct_after AS REAL),"
        " COALESCE(delay, 5), COALESCE(stale, '') FROM paper"
    ).fetchall()
    print("\npaper trading (each arb priced again a few seconds after it was found):")
    if not rows:
        print("  nothing yet")
        return
    for label, keep in (
        ("no Betfair leg", lambda v, s: "betfair" not in v),
        ("Betfair leg, not flagged", lambda v, s: "betfair" in v and not s),
        ("Betfair leg, flagged likely stale", lambda v, s: "betfair" in v and bool(s)),
    ):
        for delay in sorted({r[3] for r in rows}):
            group = [(f, a) for venues, f, a, d, s in rows if keep(venues, s) and d == delay]
            if not group:
                continue
            alive = [a for _, a in group if a is not None and a > 0]
            gone = sum(1 for _, a in group if a is None)
            print(
                f"  {label}, after {delay:.0f}s: {len(group)} arbs, {len(alive)} still"
                f" profitable ({len(alive) / len(group):.0%}), {gone} with a price gone"
            )


def _time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def main() -> None:
    Store(DEFAULT_PATH)  # creates or upgrades the database (adds newer columns)
    db = sqlite3.connect(DEFAULT_PATH, timeout=30)
    if len(sys.argv) > 1:
        detail(db, " ".join(sys.argv[1:]))
        return
    scorecard(db)
    print()
    scans, first, last, arbs = db.execute(
        "SELECT COUNT(*), MIN(ts), MAX(ts), COALESCE(SUM(arbs), 0) FROM scans"
    ).fetchone()
    print(f"{scans} scans from {first} to {last}; {arbs} arb sightings")
    print(f"\nbest {TOP} opportunities seen (each game/line/kind once):")
    rows = db.execute(
        """
        SELECT home, away, starts_at, COALESCE(market_type, '') AS mtype, line, kind,
               MAX(CAST(profit_pct AS REAL)) AS best,
               COUNT(DISTINCT CASE WHEN CAST(profit_pct AS REAL) > 0 THEN scan_id END)
                   AS times_seen
        FROM opportunities GROUP BY home, away, starts_at, mtype, line, kind
        ORDER BY best DESC LIMIT ?
        """,
        (TOP,),
    ).fetchall()
    for home, away, starts_at, mtype, line, kind, best, seen in rows:
        flag = "  SUSPECT: likely stale price" if best > float(MAX_PLAUSIBLE_PCT) else ""
        print(
            f"{best:+.2f}%  {starts_at[:16]} {home} v {away} {market_label(mtype, line)} {kind}"
            f" (an arb in {seen} scans){flag}"
        )
    value_summary(db, float(Settings().bankroll))
    paper_summary(db)
    betfair_checks(db)
    commission_what_if(db, Settings())


if __name__ == "__main__":
    main()
