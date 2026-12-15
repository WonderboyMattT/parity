"""Summarise what the watcher has logged in data/parity.db.

Run: uv run python scripts/report.py
"""

import sqlite3

from parity.store import DEFAULT_PATH

TOP = 15


def main() -> None:
    db = sqlite3.connect(DEFAULT_PATH)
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
        print(f"{best:+.2f}%  {starts_at[:16]} {home} v {away} O/U {line} {kind} (in {seen} scans)")


if __name__ == "__main__":
    main()
