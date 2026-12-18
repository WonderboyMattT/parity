"""Summarise what the watcher has logged in data/parity.db.

Run: uv run python scripts/report.py              (summary)
     uv run python scripts/report.py Levski       (every sighting for games matching a name)
"""

import json
import sqlite3
import sys

from parity.core.labels import market_label, selection_label
from parity.core.sizing import max_stake, outlay
from parity.runner import MAX_PLAUSIBLE_PCT
from parity.store import DEFAULT_PATH, Store

TOP = 15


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


def value_summary(db: sqlite3.Connection) -> None:
    """What the plausible arbs were worth: each game/line/kind counted once, at its best £."""
    rows = db.execute(
        """
        SELECT substr(ts, 1, 10), home, away, starts_at, line, kind,
               CAST(profit_pct AS REAL), legs, depth_outlay, depth_profit,
               COALESCE(market_type, '')
        FROM opportunities
        WHERE CAST(profit_pct AS REAL) > 0 AND CAST(profit_pct AS REAL) <= ?
        """,
        (float(MAX_PLAUSIBLE_PCT),),
    ).fetchall()
    # key -> (day, £ profit, money tied up)
    best: dict[tuple[str, ...], tuple[str, float, float]] = {}
    for day, home, away, starts_at, line, kind, pct, legs, d_outlay, d_profit, mtype in rows:
        if d_outlay is not None and d_profit is not None:
            # walked down the order books at scan time
            tied_up, pounds = float(d_outlay), float(d_profit)
        else:  # older rows: top-of-book estimate
            parsed = json.loads(legs)
            tied_up = float(outlay(kind, parsed, max_stake(kind, parsed)))
            pounds = tied_up * pct / 100
        key = (home, away, starts_at, mtype, str(line), kind)
        if key not in best or pounds > best[key][1]:
            best[key] = (day, pounds, tied_up)
    print("\nplausible arbs (0-5%), each game/line/type once at its best size:")
    if not best:
        print("  none yet")
        return
    days: dict[str, list[tuple[float, float]]] = {}
    for day, pounds, tied_up in best.values():
        days.setdefault(day, []).append((pounds, tied_up))
    for day in sorted(days):
        found = days[day]
        total = sum(p for p, _ in found)
        staked = sum(t for _, t in found)
        biggest = max(t for _, t in found)
        ret = total / staked * 100 if staked else 0.0
        print(
            f"  {day}: {len(found)} arbs, about £{total:.2f} profit on £{staked:.0f} staked"
            f" ({ret:.2f}% return; biggest single arb needed £{biggest:.0f})"
        )


def main() -> None:
    Store(DEFAULT_PATH)  # creates or upgrades the database (adds newer columns)
    db = sqlite3.connect(DEFAULT_PATH)
    if len(sys.argv) > 1:
        detail(db, " ".join(sys.argv[1:]))
        return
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
    value_summary(db)


if __name__ == "__main__":
    main()
