"""Summarise what the watcher has logged in data/parity.db.

Run: uv run python scripts/report.py              (summary)
     uv run python scripts/report.py Levski       (every sighting for games matching a name)
"""

import json
import sqlite3
import sys

from parity.core.sizing import max_stake
from parity.runner import MAX_PLAUSIBLE_PCT
from parity.store import DEFAULT_PATH

TOP = 15


def detail(db: sqlite3.Connection, name: str, limit: int = 40) -> None:
    """Every logged sighting (best first) for games whose home or away team contains name."""
    rows = db.execute(
        """
        SELECT ts, home, away, starts_at, line, kind, CAST(profit_pct AS REAL), legs
        FROM opportunities WHERE home LIKE ? OR away LIKE ?
        ORDER BY CAST(profit_pct AS REAL) DESC, ts LIMIT ?
        """,
        (f"%{name}%", f"%{name}%", limit),
    ).fetchall()
    if not rows:
        print(f"nothing logged for a team matching {name!r}")
    for ts, home, away, starts_at, line, kind, profit, legs in rows:
        print(
            f"{profit:+.2f}%  seen {ts[11:19]}  {home} v {away}"
            f" (ko {starts_at[11:16]}) O/U {line} {kind}"
        )
        for leg in json.loads(legs):
            print(
                f"    {leg['side']} {leg['selection']} @ {leg['odds']} on {leg['venue']}"
                f" (£{leg['size']} avail, market {leg['market']})"
            )


def value_summary(db: sqlite3.Connection) -> None:
    """What the plausible arbs were worth: each game/line/kind counted once, at its best £."""
    rows = db.execute(
        """
        SELECT substr(ts, 1, 10), home, away, starts_at, line, kind,
               CAST(profit_pct AS REAL), legs
        FROM opportunities
        WHERE CAST(profit_pct AS REAL) > 0 AND CAST(profit_pct AS REAL) <= ?
        """,
        (float(MAX_PLAUSIBLE_PCT),),
    ).fetchall()
    best: dict[tuple[str, ...], tuple[str, float, float]] = {}  # key -> (day, £ profit, stake)
    for day, home, away, starts_at, line, kind, pct, legs in rows:
        stake = float(max_stake(kind, json.loads(legs)))
        pounds = stake * pct / 100
        key = (home, away, starts_at, str(line), kind)
        if key not in best or pounds > best[key][1]:
            best[key] = (day, pounds, stake)
    print("\nplausible arbs (0-5%), each game/line/type once at its best size:")
    if not best:
        print("  none yet")
        return
    days: dict[str, list[tuple[float, float]]] = {}
    for day, pounds, stake in best.values():
        days.setdefault(day, []).append((pounds, stake))
    for day in sorted(days):
        found = days[day]
        total = sum(p for p, _ in found)
        avg_stake = sum(s for _, s in found) / len(found)
        print(
            f"  {day}: {len(found)} arbs, about £{total:.2f} if every one was caught at full size"
            f" (average stake £{avg_stake:.0f})"
        )


def main() -> None:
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
        SELECT home, away, starts_at, line, kind, MAX(CAST(profit_pct AS REAL)) AS best,
               COUNT(DISTINCT scan_id) AS times_seen
        FROM opportunities GROUP BY home, away, starts_at, line, kind
        ORDER BY best DESC LIMIT ?
        """,
        (TOP,),
    ).fetchall()
    for home, away, starts_at, line, kind, best, seen in rows:
        flag = "  SUSPECT: likely stale price" if best > float(MAX_PLAUSIBLE_PCT) else ""
        print(
            f"{best:+.2f}%  {starts_at[:16]} {home} v {away} O/U {line} {kind}"
            f" (in {seen} scans){flag}"
        )
    value_summary(db)


if __name__ == "__main__":
    main()
