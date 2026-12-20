"""Every execution and order, in data/parity.db next to the scanner's paper table."""

import sqlite3
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from parity.trading.executor import Execution

DEFAULT_PATH = Path("data/parity.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS executions (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    mode TEXT NOT NULL,             -- paper / live
    strategy TEXT NOT NULL,         -- together / sequential
    home TEXT NOT NULL,
    away TEXT NOT NULL,
    starts_at TEXT NOT NULL,
    market_type TEXT NOT NULL,
    line TEXT,
    kind TEXT NOT NULL,
    pct_found TEXT NOT NULL,        -- as the scanner found it
    planned_outlay TEXT NOT NULL,
    planned_profit TEXT NOT NULL,
    matched_outlay TEXT NOT NULL,
    worst_case TEXT NOT NULL,       -- from what actually matched; negative = exposed
    status TEXT NOT NULL,           -- hedged / exposed / missed / unknown
    seconds REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY,
    execution_id INTEGER NOT NULL REFERENCES executions(id),
    sent_at TEXT NOT NULL,
    venue TEXT NOT NULL,
    market_id TEXT NOT NULL,
    selection TEXT NOT NULL,
    side TEXT NOT NULL,
    odds TEXT NOT NULL,
    stake TEXT NOT NULL,
    status TEXT NOT NULL,
    matched TEXT NOT NULL,
    matched_odds TEXT,
    order_id TEXT,
    latency_ms REAL NOT NULL,
    error TEXT
);
CREATE TABLE IF NOT EXISTS skips (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    mode TEXT NOT NULL,
    home TEXT NOT NULL,
    away TEXT NOT NULL,
    line TEXT,
    kind TEXT NOT NULL,
    reason TEXT NOT NULL
);
"""


class TradeLog:
    def __init__(self, path: Path = DEFAULT_PATH) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path)
        self._db.executescript(SCHEMA)

    def spent_today(self, mode: str, now: datetime | None = None) -> Decimal:
        """Outlay planned today (UTC) in this mode, counting every attempt, matched or not."""
        day = (now or datetime.now(UTC)).date().isoformat()
        rows = self._db.execute(
            "SELECT planned_outlay FROM executions WHERE mode = ? AND substr(ts, 1, 10) = ?",
            (mode, day),
        )
        return sum((Decimal(r[0]) for r in rows), Decimal(0))

    def record(self, mode: str, ex: Execution) -> int:
        o = ex.plan.opportunity
        with self._db:
            cur = self._db.execute(
                "INSERT INTO executions (ts, mode, strategy, home, away, starts_at, market_type,"
                " line, kind, pct_found, planned_outlay, planned_profit, matched_outlay,"
                " worst_case, status, seconds) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    datetime.now(UTC).isoformat(),
                    mode,
                    ex.strategy,
                    o.event.home,
                    o.event.away,
                    o.event.starts_at.isoformat(),
                    o.market_type,
                    None if o.line is None else str(o.line),
                    o.kind,
                    f"{o.profit_pct:.4f}",
                    str(ex.plan.outlay),
                    str(ex.plan.profit),
                    str(ex.matched_outlay),
                    str(ex.worst_case),
                    ex.status,
                    ex.seconds,
                ),
            )
            execution_id = cur.lastrowid
            assert execution_id is not None
            self._db.executemany(
                "INSERT INTO orders (execution_id, sent_at, venue, market_id, selection, side,"
                " odds, stake, status, matched, matched_odds, order_id, latency_ms, error)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [
                    (
                        execution_id,
                        f.sent_at.isoformat(),
                        f.request.venue,
                        f.request.market_id,
                        f.request.selection,
                        f.request.side,
                        str(f.request.odds),
                        str(f.request.stake),
                        f.status,
                        str(f.matched),
                        None if f.odds is None else str(f.odds),
                        f.order_id,
                        f.latency_ms,
                        f.error,
                    )
                    for f in ex.fills
                ],
            )
        return execution_id

    def skip(self, mode: str, home: str, away: str, line: str | None, kind: str, why: str) -> None:
        with self._db:
            self._db.execute(
                "INSERT INTO skips (ts, mode, home, away, line, kind, reason)"
                " VALUES (?,?,?,?,?,?,?)",
                (datetime.now(UTC).isoformat(), mode, home, away, line, kind, why),
            )

    def latency(self, mode: str | None = None) -> list[tuple[str, int, float, float]]:
        """(venue, orders, median ms, worst ms) per venue: data for choosing a strategy."""
        query = "SELECT venue, latency_ms FROM orders"
        args: tuple[str, ...] = ()
        if mode:
            query += " JOIN executions ON executions.id = orders.execution_id WHERE mode = ?"
            args = (mode,)
        by_venue: dict[str, list[float]] = {}
        for venue, ms in self._db.execute(query, args):
            by_venue.setdefault(venue, []).append(ms)
        out = []
        for venue, values in sorted(by_venue.items()):
            values.sort()
            out.append((venue, len(values), values[len(values) // 2], values[-1]))
        return out
