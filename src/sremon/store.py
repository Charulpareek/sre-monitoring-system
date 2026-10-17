"""SQLite persistence.

SQLite fits a single-node monitor: no extra service to run, WAL mode allows
concurrent readers, and the queries we need (aggregates over a time window
for one target) are served by a single (target, ts) index.

The methods here are synchronous. The async parts of the service call them
through ``asyncio.to_thread`` so disk I/O never blocks the event loop that
runs the probes.

Schema changes are applied as numbered migrations tracked with SQLite's
``PRAGMA user_version``.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .probes import ProbeResult

MIGRATIONS: list[str] = [
    # 1: initial schema
    """
    CREATE TABLE checks (
        id         INTEGER PRIMARY KEY,
        target     TEXT    NOT NULL,
        ts         REAL    NOT NULL,
        ok         INTEGER NOT NULL,
        latency_ms REAL    NOT NULL,
        status     INTEGER,
        error      TEXT,
        attempts   INTEGER NOT NULL,
        weight_s   REAL    NOT NULL   -- seconds of service time this check represents
    );
    CREATE INDEX checks_target_ts ON checks (target, ts);

    CREATE TABLE incidents (
        id          INTEGER PRIMARY KEY,
        target      TEXT NOT NULL,
        severity    TEXT NOT NULL,
        title       TEXT NOT NULL,
        state       TEXT NOT NULL CHECK (state IN ('open', 'acknowledged', 'resolved')),
        opened_at   REAL NOT NULL,
        acked_at    REAL,
        acked_by    TEXT,
        resolved_at REAL,
        timeline    TEXT NOT NULL
    );
    CREATE INDEX incidents_target_state ON incidents (target, state);

    CREATE TABLE alerts (
        id        INTEGER PRIMARY KEY,
        ts        REAL NOT NULL,
        dedup_key TEXT NOT NULL,
        severity  TEXT NOT NULL,
        target    TEXT,
        message   TEXT NOT NULL,
        delivered TEXT NOT NULL
    );
    CREATE INDEX alerts_key_ts ON alerts (dedup_key, ts);
    """,
]


@dataclass(frozen=True)
class WindowStats:
    observed_s: float
    bad_s: float
    checks: int


@dataclass(frozen=True)
class IncidentStats:
    total: int
    open: int
    mttr_s: float | None
    mtta_s: float | None


class Store:
    def __init__(self, path: str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            if path != ":memory:":
                self._db.execute("PRAGMA journal_mode=WAL")
                self._db.execute("PRAGMA synchronous=NORMAL")
            self._migrate()

    def _migrate(self) -> None:
        current = self._db.execute("PRAGMA user_version").fetchone()[0]
        for version, script in enumerate(MIGRATIONS[current:], start=current + 1):
            self._db.executescript(f"BEGIN; {script}; PRAGMA user_version = {version}; COMMIT;")

    @property
    def schema_version(self) -> int:
        return int(self._query("PRAGMA user_version")[0]["user_version"])

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def ping(self) -> bool:
        try:
            self._query("SELECT 1")
            return True
        except sqlite3.Error:
            return False

    def _exec(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._db.execute(sql, params)

    def _query(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._db.execute(sql, params).fetchall()]

    # ------------------------------------------------------------------ checks
    def insert_check(self, r: ProbeResult, weight_s: float) -> None:
        self._exec(
            "INSERT INTO checks (target, ts, ok, latency_ms, status, error, attempts, weight_s) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (r.target, r.timestamp, int(r.ok), r.latency_ms, r.status, r.error, r.attempts, weight_s),
        )

    def window_stats(self, target: str, since: float) -> WindowStats:
        row = self._query(
            "SELECT COUNT(*) AS n, COALESCE(SUM(weight_s), 0) AS observed, "
            "COALESCE(SUM(CASE WHEN ok = 0 THEN weight_s ELSE 0 END), 0) AS bad "
            "FROM checks WHERE target = ? AND ts >= ?",
            (target, since),
        )[0]
        return WindowStats(float(row["observed"]), float(row["bad"]), int(row["n"]))

    def latency_percentiles(
        self, target: str, since: float, quantiles: Sequence[int] = (50, 95, 99)
    ) -> dict[str, float | None]:
        """Nearest-rank percentiles of successful checks, computed in SQL."""
        where = "FROM checks WHERE target = ? AND ts >= ? AND ok = 1"
        n = int(self._query(f"SELECT COUNT(*) AS n {where}", (target, since))[0]["n"])
        out: dict[str, float | None] = {}
        for q in quantiles:
            if n == 0:
                out[f"p{q}"] = None
                continue
            offset = max(0, -(-q * n // 100) - 1)  # ceil(q/100 * n) - 1
            row = self._query(
                f"SELECT latency_ms {where} ORDER BY latency_ms LIMIT 1 OFFSET ?", (target, since, offset)
            )
            out[f"p{q}"] = round(row[0]["latency_ms"], 1)
        return out

    def recent_checks(self, target: str, limit: int = 100) -> list[dict[str, Any]]:
        rows = self._query(
            "SELECT ts, ok, latency_ms, status, error, attempts FROM checks WHERE target = ? ORDER BY ts DESC LIMIT ?",
            (target, limit),
        )
        return rows[::-1]

    def availability_buckets(self, target: str, since: float, bucket_s: float, n: int) -> list[float | None]:
        rows = self._query(
            "SELECT CAST((ts - ?) / ? AS INTEGER) AS b, "
            "100.0 * SUM(CASE WHEN ok = 1 THEN weight_s ELSE 0 END) / SUM(weight_s) AS pct "
            "FROM checks WHERE target = ? AND ts >= ? GROUP BY b",
            (since, bucket_s, target, since),
        )
        buckets: list[float | None] = [None] * n
        for r in rows:
            if 0 <= r["b"] < n:
                buckets[r["b"]] = round(r["pct"], 2)
        return buckets

    def prune(self, before: float) -> int:
        cur = self._exec("DELETE FROM checks WHERE ts < ?", (before,))
        self._exec("DELETE FROM alerts WHERE ts < ?", (before,))
        return cur.rowcount

    # --------------------------------------------------------------- incidents
    def create_incident(self, target: str, severity: str, title: str, opened_at: float, note: str) -> int:
        timeline = json.dumps([{"ts": opened_at, "event": "opened", "note": note}])
        cur = self._exec(
            "INSERT INTO incidents (target, severity, title, state, opened_at, timeline) "
            "VALUES (?, ?, ?, 'open', ?, ?)",
            (target, severity, title, opened_at, timeline),
        )
        assert cur.lastrowid is not None
        return cur.lastrowid

    def _append_timeline(self, incident_id: int, event: str, note: str, ts: float) -> None:
        with self._lock:
            row = self._db.execute("SELECT timeline FROM incidents WHERE id = ?", (incident_id,)).fetchone()
            timeline = json.loads(row["timeline"])
            timeline.append({"ts": ts, "event": event, "note": note})
            self._db.execute("UPDATE incidents SET timeline = ? WHERE id = ?", (json.dumps(timeline), incident_id))

    def acknowledge_incident(self, incident_id: int, by: str, ts: float | None = None) -> bool:
        ts = ts or time.time()
        cur = self._exec(
            "UPDATE incidents SET state = 'acknowledged', acked_at = ?, acked_by = ? WHERE id = ? AND state = 'open'",
            (ts, by, incident_id),
        )
        if cur.rowcount:
            self._append_timeline(incident_id, "acknowledged", f"acknowledged by {by}", ts)
        return cur.rowcount > 0

    def resolve_incident(self, incident_id: int, note: str, ts: float | None = None) -> None:
        ts = ts or time.time()
        self._exec(
            "UPDATE incidents SET state = 'resolved', resolved_at = ? WHERE id = ? AND state != 'resolved'",
            (ts, incident_id),
        )
        self._append_timeline(incident_id, "resolved", note, ts)

    def active_incident(self, target: str) -> dict[str, Any] | None:
        rows = self._query(
            "SELECT * FROM incidents WHERE target = ? AND state != 'resolved' ORDER BY opened_at DESC LIMIT 1",
            (target,),
        )
        return _decode_incident(rows[0]) if rows else None

    def get_incident(self, incident_id: int) -> dict[str, Any] | None:
        rows = self._query("SELECT * FROM incidents WHERE id = ?", (incident_id,))
        return _decode_incident(rows[0]) if rows else None

    def list_incidents(self, state: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        params: tuple[str, ...] = ()
        if state == "active":
            sql = "WHERE state != 'resolved'"
        elif state:
            sql, params = "WHERE state = ?", (state,)
        else:
            sql = ""
        rows = self._query(f"SELECT * FROM incidents {sql} ORDER BY opened_at DESC LIMIT ?", (*params, limit))
        return [_decode_incident(r) for r in rows]

    def incident_stats(self) -> IncidentStats:
        row = self._query(
            "SELECT COUNT(*) AS total, "
            "SUM(CASE WHEN state != 'resolved' THEN 1 ELSE 0 END) AS open, "
            "AVG(CASE WHEN state = 'resolved' THEN resolved_at - opened_at END) AS mttr, "
            "AVG(acked_at - opened_at) AS mtta FROM incidents"
        )[0]
        return IncidentStats(
            int(row["total"]),
            int(row["open"] or 0),
            round(row["mttr"], 1) if row["mttr"] is not None else None,
            round(row["mtta"], 1) if row["mtta"] is not None else None,
        )

    # ------------------------------------------------------------------ alerts
    def record_alert(
        self, key: str, severity: str, target: str | None, message: str, delivered: list[str], ts: float
    ) -> None:
        self._exec(
            "INSERT INTO alerts (ts, dedup_key, severity, target, message, delivered) VALUES (?, ?, ?, ?, ?, ?)",
            (ts, key, severity, target, message, ",".join(delivered)),
        )

    def last_alert_times(self, since: float) -> dict[str, float]:
        rows = self._query("SELECT dedup_key, MAX(ts) AS ts FROM alerts WHERE ts >= ? GROUP BY dedup_key", (since,))
        return {r["dedup_key"]: r["ts"] for r in rows}

    def recent_alerts(self, limit: int = 50) -> list[dict[str, Any]]:
        return self._query("SELECT * FROM alerts ORDER BY ts DESC LIMIT ?", (limit,))


def _decode_incident(row: dict[str, Any]) -> dict[str, Any]:
    row = dict(row)
    row["timeline"] = json.loads(row["timeline"])
    end = row["resolved_at"] or time.time()
    row["duration_s"] = round(end - row["opened_at"], 1)
    return row
