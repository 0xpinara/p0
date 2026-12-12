"""Persistent SQLite WAL store for Space Race 32-tick stream retention & action ledger."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any


SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS cursor_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS stream_packets (
    stream_epoch INTEGER NOT NULL,
    seq INTEGER NOT NULL,
    tick INTEGER NOT NULL,
    kind TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    received_at REAL NOT NULL,
    PRIMARY KEY (stream_epoch, seq)
);

CREATE INDEX IF NOT EXISTS idx_stream_packets_tick ON stream_packets(tick);
CREATE INDEX IF NOT EXISTS idx_stream_packets_kind ON stream_packets(kind);

CREATE TABLE IF NOT EXISTS eviction_gaps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    stream_epoch INTEGER NOT NULL,
    expected_after_seq INTEGER NOT NULL,
    evicted_before_seq INTEGER,
    evicted_before_tick INTEGER,
    logged_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS action_ledger (
    idempotency_key TEXT PRIMARY KEY,
    created_at REAL NOT NULL,
    tick_submitted INTEGER,
    actions_json TEXT NOT NULL,
    status TEXT NOT NULL,
    response_json TEXT,
    dry_run INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS telemetry_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tick INTEGER NOT NULL,
    compact INTEGER NOT NULL,
    fetched_at REAL NOT NULL,
    payload_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_telemetry_tick ON telemetry_snapshots(tick);

CREATE TABLE IF NOT EXISTS catalog_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tick INTEGER NOT NULL,
    fetched_at REAL NOT NULL,
    payload_json TEXT NOT NULL
);
"""


class GroundDB:
    """Thread-safe WAL SQLite ground-segment database."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        if str(self.path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA_SQL)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def get_cursor(self) -> tuple[int, int]:
        """Return (stream_epoch, last_seq)."""
        cur = self._conn.execute(
            "SELECT key, value FROM cursor_state WHERE key IN ('stream_epoch', 'last_seq')"
        )
        kv = {row["key"]: row["value"] for row in cur.fetchall()}
        return int(kv.get("stream_epoch", "0")), int(kv.get("last_seq", "0"))

    def set_cursor(self, stream_epoch: int, last_seq: int) -> None:
        now = time.time()
        with self._conn:
            self._conn.execute(
                "INSERT INTO cursor_state(key, value, updated_at) VALUES('stream_epoch', ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (str(stream_epoch), now),
            )
            self._conn.execute(
                "INSERT INTO cursor_state(key, value, updated_at) VALUES('last_seq', ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (str(last_seq), now),
            )

    def log_eviction_gap(
        self,
        stream_epoch: int,
        expected_after_seq: int,
        evicted_before_seq: int | None,
        evicted_before_tick: int | None,
    ) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO eviction_gaps(stream_epoch, expected_after_seq, evicted_before_seq, evicted_before_tick, logged_at) "
                "VALUES(?, ?, ?, ?, ?)",
                (stream_epoch, expected_after_seq, evicted_before_seq, evicted_before_tick, time.time()),
            )

    def upsert_packets(self, stream_epoch: int, packets: list[dict[str, Any]]) -> int:
        """Persist stream packets and advance cursor monotonically. Returns count inserted."""
        if not packets:
            return 0
        now = time.time()
        inserted = 0
        max_seq = self.get_cursor()[1]
        cur_epoch = self.get_cursor()[0]
        if stream_epoch != cur_epoch:
            max_seq = 0
        with self._conn:
            for pkt in packets:
                seq = int(pkt["seq"])
                tick = int(pkt.get("tick", 0))
                kind = str(pkt.get("kind", "unknown"))
                res = self._conn.execute(
                    "INSERT OR IGNORE INTO stream_packets(stream_epoch, seq, tick, kind, payload_json, received_at) "
                    "VALUES(?, ?, ?, ?, ?, ?)",
                    (stream_epoch, seq, tick, kind, json.dumps(pkt, separators=(",", ":")), now),
                )
                if res.rowcount > 0:
                    inserted += 1
                if seq > max_seq:
                    max_seq = seq
            self._conn.execute(
                "INSERT INTO cursor_state(key, value, updated_at) VALUES('stream_epoch', ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (str(stream_epoch), now),
            )
            self._conn.execute(
                "INSERT INTO cursor_state(key, value, updated_at) VALUES('last_seq', ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (str(max_seq), now),
            )
        return inserted

    def get_packets(
        self,
        *,
        kind: str | None = None,
        since_tick: int | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if kind is not None:
            clauses.append("kind = ?")
            params.append(kind)
        if since_tick is not None:
            clauses.append("tick >= ?")
            params.append(since_tick)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        cur = self._conn.execute(
            f"SELECT payload_json FROM stream_packets {where} ORDER BY stream_epoch DESC, seq DESC LIMIT ?",
            params,
        )
        return [json.loads(row["payload_json"]) for row in cur.fetchall()]

    def packet_count(self) -> int:
        row = self._conn.execute("SELECT COUNT(*) AS c FROM stream_packets").fetchone()
        return int(row["c"]) if row else 0

    def record_action_intent(
        self,
        idempotency_key: str,
        actions: list[dict[str, Any]],
        *,
        tick_submitted: int | None = None,
        dry_run: bool = True,
    ) -> bool:
        """Insert action intent if key not already present. Returns True if newly recorded."""
        with self._conn:
            res = self._conn.execute(
                "INSERT OR IGNORE INTO action_ledger(idempotency_key, created_at, tick_submitted, actions_json, status, dry_run) "
                "VALUES(?, ?, ?, ?, ?, ?)",
                (
                    idempotency_key,
                    time.time(),
                    tick_submitted,
                    json.dumps(actions, separators=(",", ":")),
                    "dry_run" if dry_run else "pending",
                    1 if dry_run else 0,
                ),
            )
            return res.rowcount > 0

    def update_action_result(self, idempotency_key: str, status: str, response: dict[str, Any]) -> None:
        with self._conn:
            self._conn.execute(
                "UPDATE action_ledger SET status = ?, response_json = ? WHERE idempotency_key = ?",
                (status, json.dumps(response, separators=(",", ":")), idempotency_key),
            )

    def has_action_key(self, idempotency_key: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM action_ledger WHERE idempotency_key = ?", (idempotency_key,)
        ).fetchone()
        return row is not None

    def save_telemetry(self, tick: int, compact: bool, payload: dict[str, Any]) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO telemetry_snapshots(tick, compact, fetched_at, payload_json) VALUES(?, ?, ?, ?)",
                (tick, 1 if compact else 0, time.time(), json.dumps(payload, separators=(",", ":"))),
            )

    def latest_telemetry(self, *, compact: bool | None = None) -> dict[str, Any] | None:
        if compact is None:
            row = self._conn.execute(
                "SELECT payload_json FROM telemetry_snapshots ORDER BY id DESC LIMIT 1"
            ).fetchone()
        else:
            row = self._conn.execute(
                "SELECT payload_json FROM telemetry_snapshots WHERE compact = ? ORDER BY id DESC LIMIT 1",
                (1 if compact else 0,),
            ).fetchone()
        return json.loads(row["payload_json"]) if row else None

    def save_catalog(self, tick: int, payload: dict[str, Any]) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO catalog_snapshots(tick, fetched_at, payload_json) VALUES(?, ?, ?)",
                (tick, time.time(), json.dumps(payload, separators=(",", ":"))),
            )

    def latest_catalog(self) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT payload_json FROM catalog_snapshots ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return json.loads(row["payload_json"]) if row else None
