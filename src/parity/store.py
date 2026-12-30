"""SQLite log of scans and opportunities (zero setup; file at data/parity.db).

Postgres/TimescaleDB (docker-compose.yml) is the target once we run this 24/7.
"""

import functools
import json
import sqlite3
import time
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from parity.core.scanner import Opportunity
from parity.runner import ScanResult

DEFAULT_PATH = Path("data/parity.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS scans (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    market_counts TEXT NOT NULL,
    paired_markets INTEGER NOT NULL,
    paired_games INTEGER NOT NULL,
    best_profit_pct TEXT,
    arbs INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS opportunities (
    id INTEGER PRIMARY KEY,
    scan_id INTEGER NOT NULL REFERENCES scans(id),
    ts TEXT NOT NULL,
    home TEXT NOT NULL,
    away TEXT NOT NULL,
    starts_at TEXT NOT NULL,
    line TEXT,
    kind TEXT NOT NULL,
    profit_pct TEXT NOT NULL,
    legs TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS opp_profit ON opportunities(profit_pct);
-- paper trading: each arb priced again a few seconds after it was found
CREATE TABLE IF NOT EXISTS paper (
    id INTEGER PRIMARY KEY,
    found_at TEXT NOT NULL,
    checked_at TEXT NOT NULL,
    home TEXT NOT NULL,
    away TEXT NOT NULL,
    starts_at TEXT NOT NULL,
    market_type TEXT NOT NULL,
    line TEXT,
    kind TEXT NOT NULL,
    venues TEXT NOT NULL,
    pct_found TEXT NOT NULL,
    pct_after TEXT,
    profit_found TEXT,
    profit_after TEXT
);
CREATE TABLE IF NOT EXISTS api_requests (
    ts TEXT NOT NULL,
    venue TEXT NOT NULL,
    count INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS betfair_checks (
    id INTEGER PRIMARY KEY,
    found_at TEXT NOT NULL,
    home TEXT NOT NULL,
    away TEXT NOT NULL,
    starts_at TEXT NOT NULL,
    market_type TEXT NOT NULL,
    line TEXT,
    kind TEXT NOT NULL,
    venues TEXT NOT NULL,
    pct_found TEXT NOT NULL,
    outlay_found TEXT,
    stale TEXT,
    verdict TEXT NOT NULL,
    pct_real TEXT,
    decidable INTEGER NOT NULL
);
"""


def _retry_locked[T](fn: Callable[..., T]) -> Callable[..., T]:
    """Retry a write for a few minutes if the database is busy, rather than crash."""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> T:
        for attempt in range(10):
            try:
                return fn(*args, **kwargs)
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc) and "busy" not in str(exc):
                    raise
                if attempt == 9:
                    raise
                time.sleep(min(30.0, 2.0 * 2**attempt))
        raise AssertionError("unreachable")

    return wrapper


def _legs_json(o: Opportunity) -> str:
    return json.dumps(
        [
            {"venue": x.venue, "side": x.side, "odds": str(x.odds), "selection": x.selection}
            for x in o.legs
        ]
    )


class Store:
    def __init__(self, path: Path = DEFAULT_PATH) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        # wait up to 30 s for another program's lock instead of failing after 5 s
        self._db = sqlite3.connect(path, timeout=30)
        # WAL: report.py reading (even a long query) no longer blocks live.py's writes.
        # A one-off, safe switch; the data is untouched.
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.row_factory = sqlite3.Row
        self._db.executescript(SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        """Add columns introduced after a database was first created."""
        cols = {r[1] for r in self._db.execute("PRAGMA table_info(opportunities)")}
        for name in ("depth_outlay", "depth_profit", "market_type", "stale"):
            if name not in cols:
                self._db.execute(f"ALTER TABLE opportunities ADD COLUMN {name} TEXT")
        paper_cols = {r[1] for r in self._db.execute("PRAGMA table_info(paper)")}
        if "delay" not in paper_cols:
            self._db.execute("ALTER TABLE paper ADD COLUMN delay REAL")
        if "stale" not in paper_cols:
            self._db.execute("ALTER TABLE paper ADD COLUMN stale TEXT")
        for name in ("legs_found", "legs_after"):  # odds, so commission can be redone later
            if name not in paper_cols:
                self._db.execute(f"ALTER TABLE paper ADD COLUMN {name} TEXT")
        # the report looks up each paper trade's logged odds by game: index it
        self._db.execute(
            "CREATE INDEX IF NOT EXISTS opportunities_game"
            " ON opportunities (home, away, starts_at, kind)"
        )
        self._db.commit()

    @_retry_locked
    def record_requests(self, venue: str, count: int, ts: datetime | None = None) -> None:
        with self._db:
            self._db.execute(
                "INSERT INTO api_requests (ts, venue, count) VALUES (?, ?, ?)",
                ((ts or datetime.now(UTC)).isoformat(), venue, count),
            )

    def requests_this_month(self, venue: str, now: datetime | None = None) -> int:
        """Requests logged by live.py since the 1st of this calendar month (UTC)."""
        start = (now or datetime.now(UTC)).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        row = self._db.execute(
            "SELECT COALESCE(SUM(count), 0) FROM api_requests WHERE venue = ? AND ts >= ?",
            (venue, start.isoformat()),
        ).fetchone()
        return int(row[0])

    @_retry_locked
    def record_betfair_check(
        self, found: Opportunity, found_at: datetime, verdict: str, pct: Any, decidable: int
    ) -> None:
        """Log what the delayed key later showed about a gap with a Betfair leg."""
        with self._db:
            self._db.execute(
                "INSERT INTO betfair_checks (found_at, home, away, starts_at, market_type,"
                " line, kind, venues, pct_found, outlay_found, stale, verdict, pct_real,"
                " decidable) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    found_at.isoformat(),
                    found.event.home,
                    found.event.away,
                    found.event.starts_at.isoformat(),
                    found.market_type,
                    None if found.line is None else str(found.line),
                    found.kind,
                    ",".join(leg.venue for leg in found.legs),
                    f"{found.profit_pct:.4f}",
                    None if found.depth is None else f"{found.depth.outlay:.2f}",
                    found.stale,
                    verdict,
                    None if pct is None else f"{pct:.4f}",
                    decidable,
                ),
            )

    @_retry_locked
    def record_paper(
        self,
        found: Opportunity,
        found_at: datetime,
        after: Opportunity | None,
        delay: float = 5.0,
    ) -> None:
        """Log one paper trade: the arb as found, and the same bets priced again."""
        with self._db:
            self._db.execute(
                "INSERT INTO paper (found_at, checked_at, home, away, starts_at, market_type,"
                " line, kind, venues, pct_found, pct_after, profit_found, profit_after, delay,"
                " stale, legs_found, legs_after)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    found_at.isoformat(),
                    datetime.now(UTC).isoformat(),
                    found.event.home,
                    found.event.away,
                    found.event.starts_at.isoformat(),
                    found.market_type,
                    None if found.line is None else str(found.line),
                    found.kind,
                    ",".join(leg.venue for leg in found.legs),
                    f"{found.profit_pct:.4f}",
                    None if after is None else f"{after.profit_pct:.4f}",
                    None if found.depth is None else f"{found.depth.profit:.4f}",
                    None if after is None or after.depth is None else f"{after.depth.profit:.4f}",
                    delay,
                    found.stale,
                    _legs_json(found),
                    None if after is None else _legs_json(after),
                ),
            )

    @_retry_locked
    def record(self, result: ScanResult, min_profit_pct: Decimal = Decimal("-3")) -> int:
        best = result.best
        with self._db:
            cur = self._db.execute(
                "INSERT INTO scans (ts, market_counts, paired_markets, paired_games,"
                " best_profit_pct, arbs) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    result.ts.isoformat(),
                    json.dumps(result.market_counts),
                    result.paired_markets,
                    result.paired_games,
                    None if best is None else f"{best.profit_pct:.4f}",
                    len(result.arbs),
                ),
            )
            scan_id = cur.lastrowid
            assert scan_id is not None
            rows = [
                (
                    scan_id,
                    result.ts.isoformat(),
                    o.event.home,
                    o.event.away,
                    o.event.starts_at.isoformat(),
                    None if o.line is None else str(o.line),
                    o.kind,
                    f"{o.profit_pct:.4f}",
                    json.dumps(
                        [
                            {
                                "venue": leg.venue,
                                "market": leg.venue_market_id,
                                "selection": leg.selection,
                                "side": leg.side,
                                "odds": str(leg.odds),
                                "size": str(leg.size),
                            }
                            for leg in o.legs
                        ]
                    ),
                    None if o.depth is None else f"{o.depth.outlay:.2f}",
                    None if o.depth is None else f"{o.depth.profit:.4f}",
                    o.market_type,
                    o.stale,
                )
                for o in result.opportunities
                if o.profit_pct >= min_profit_pct
            ]
            self._db.executemany(
                "INSERT INTO opportunities (scan_id, ts, home, away, starts_at, line, kind,"
                " profit_pct, legs, depth_outlay, depth_profit, market_type,"
                " stale) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
        return scan_id

    def opportunities(self, scan_id: int) -> list[dict[str, Any]]:
        cur = self._db.execute(
            "SELECT * FROM opportunities WHERE scan_id = ? ORDER BY CAST(profit_pct AS REAL) DESC",
            (scan_id,),
        )
        return [dict(r) for r in cur.fetchall()]

    def scan_count(self) -> int:
        return int(self._db.execute("SELECT COUNT(*) FROM scans").fetchone()[0])
