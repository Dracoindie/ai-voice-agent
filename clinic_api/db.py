"""SQLite storage: schema, connection handling and seeding from clinic.json."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from pathlib import Path
from typing import Any

log = logging.getLogger("clinic_api.db")

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS doctors (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    specialty TEXT NOT NULL,
    aliases TEXT NOT NULL DEFAULT '[]',
    qualifications TEXT NOT NULL DEFAULT '',
    languages TEXT NOT NULL DEFAULT '[]',
    fee_inr INTEGER NOT NULL,
    slot_minutes INTEGER NOT NULL DEFAULT 15,
    active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS doctor_hours (
    doctor_id TEXT NOT NULL REFERENCES doctors(id) ON DELETE CASCADE,
    weekday INTEGER NOT NULL,          -- 0 = Monday
    start_time TEXT NOT NULL,          -- HH:MM
    end_time TEXT NOT NULL,            -- HH:MM
    PRIMARY KEY (doctor_id, weekday, start_time)
);

CREATE TABLE IF NOT EXISTS doctor_leave (
    doctor_id TEXT NOT NULL REFERENCES doctors(id) ON DELETE CASCADE,
    date TEXT NOT NULL,
    PRIMARY KEY (doctor_id, date)
);

CREATE TABLE IF NOT EXISTS appointments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ref TEXT NOT NULL UNIQUE,
    doctor_id TEXT NOT NULL REFERENCES doctors(id),
    date TEXT NOT NULL,                -- YYYY-MM-DD (clinic local time)
    time TEXT NOT NULL,                -- HH:MM
    status TEXT NOT NULL DEFAULT 'booked',   -- booked | cancelled
    patient_name_enc TEXT NOT NULL,    -- encrypted at rest
    phone_enc TEXT NOT NULL,           -- encrypted at rest
    phone_hash TEXT NOT NULL,          -- keyed hash, used for lookups
    phone_last4 TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    channel TEXT NOT NULL DEFAULT 'web',
    call_id TEXT,
    reschedule_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- The database itself guarantees that a slot can never be double booked,
-- even if two calls try to grab it at the same moment.
CREATE UNIQUE INDEX IF NOT EXISTS uq_active_slot
    ON appointments(doctor_id, date, time) WHERE status = 'booked';
CREATE INDEX IF NOT EXISTS ix_appt_phone ON appointments(phone_hash, status);
CREATE INDEX IF NOT EXISTS ix_appt_date ON appointments(date, status);

CREATE TABLE IF NOT EXISTS appointment_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    appointment_id INTEGER NOT NULL REFERENCES appointments(id),
    event TEXT NOT NULL,               -- booked | rescheduled | cancelled
    detail TEXT NOT NULL DEFAULT '',
    call_id TEXT,
    at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS calls (
    id TEXT PRIMARY KEY,
    channel TEXT NOT NULL DEFAULT 'web',
    status TEXT NOT NULL DEFAULT 'active',  -- active | completed
    started_at TEXT NOT NULL,
    ended_at TEXT,
    duration_s REAL,
    language TEXT,
    outcome TEXT,
    summary TEXT NOT NULL DEFAULT '{}'      -- JSON: metrics, usage, cost, redacted transcript
);
CREATE INDEX IF NOT EXISTS ix_calls_started ON calls(started_at);

-- A retried request (e.g. after a timeout) with the same key returns the stored
-- result instead of booking twice or reporting a false failure.
CREATE TABLE IF NOT EXISTS idempotency (
    key TEXT PRIMARY KEY,
    endpoint TEXT NOT NULL,
    status INTEGER NOT NULL,
    response TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS handoffs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket TEXT NOT NULL UNIQUE,
    call_id TEXT,
    reason TEXT NOT NULL,
    summary TEXT NOT NULL,             -- redacted
    phone_enc TEXT,                    -- encrypted, for the call back
    phone_last4 TEXT,
    status TEXT NOT NULL,              -- transferred | transfer_failed | callback_requested | resolved
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- Questions the knowledge base could not answer (input to the improvement loop).
CREATE TABLE IF NOT EXISTS kb_gaps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    call_id TEXT,
    query TEXT NOT NULL,               -- redacted
    best_score REAL NOT NULL DEFAULT 0,
    at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS improvements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    theme TEXT NOT NULL,
    status TEXT NOT NULL,              -- proposed | validated | approved | rejected | rolled_back
    proposal TEXT NOT NULL,            -- JSON: examples, draft KB entry, regression test
    validation TEXT NOT NULL DEFAULT '{}',
    kb_version INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    decided_by TEXT
);
"""

WEEKDAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}


class Database:
    """Thin wrapper around one SQLite file. One connection per thread, WAL mode."""

    def __init__(self, path: str) -> None:
        self.path = path
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._memory_conn: sqlite3.Connection | None = None
        self.write_lock = threading.Lock()
        self._all: list[sqlite3.Connection] = []  # every connection opened, so close() can release the file
        self._all_lock = threading.Lock()

    def connect(self) -> sqlite3.Connection:
        if self.path == ":memory:":
            if self._memory_conn is None:
                self._memory_conn = self._open()
            return self._memory_conn
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._open()
            self._local.conn = conn
        return conn

    def _open(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, check_same_thread=False, timeout=10, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        if self.path != ":memory:":
            conn.execute("PRAGMA journal_mode = WAL")
        with self._all_lock:
            self._all.append(conn)
        return conn

    def close(self) -> None:
        """Close every connection (all threads). Windows can't delete an open database file."""
        with self._all_lock:
            conns, self._all = self._all, []
        for conn in conns:
            try:
                conn.close()
            except sqlite3.Error:
                pass
        self._memory_conn = None
        self._local = threading.local()

    def init_schema(self) -> None:
        self.connect().executescript(SCHEMA)


def load_clinic_config(path: str) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def seed_from_config(db: Database, config: dict[str, Any]) -> None:
    """Upsert doctors, hours and leave from the clinic config (safe to run on every start)."""
    conn = db.connect()
    with db.write_lock:
        conn.execute("BEGIN")
        try:
            ids = []
            for d in config.get("doctors", []):
                ids.append(d["id"])
                conn.execute(
                    """INSERT INTO doctors (id, name, specialty, aliases, qualifications, languages, fee_inr, slot_minutes, active)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)
                       ON CONFLICT(id) DO UPDATE SET name=excluded.name, specialty=excluded.specialty,
                         aliases=excluded.aliases, qualifications=excluded.qualifications,
                         languages=excluded.languages, fee_inr=excluded.fee_inr,
                         slot_minutes=excluded.slot_minutes, active=1""",
                    (
                        d["id"], d["name"], d["specialty"], json.dumps(d.get("aliases", []), ensure_ascii=False),
                        d.get("qualifications", ""), json.dumps(d.get("languages", [])),
                        int(d["fee_inr"]), int(d.get("slot_minutes", 15)),
                    ),
                )
                conn.execute("DELETE FROM doctor_hours WHERE doctor_id = ?", (d["id"],))
                for day, ranges in d.get("hours", {}).items():
                    for r in ranges:
                        start, end = r.split("-")
                        conn.execute(
                            "INSERT INTO doctor_hours (doctor_id, weekday, start_time, end_time) VALUES (?, ?, ?, ?)",
                            (d["id"], WEEKDAYS[day.lower()[:3]], start.strip(), end.strip()),
                        )
            if ids:
                placeholders = ",".join("?" * len(ids))
                conn.execute(f"UPDATE doctors SET active = 0 WHERE id NOT IN ({placeholders})", ids)
            conn.execute("DELETE FROM doctor_leave")
            for leave in config.get("doctor_leave", []):
                conn.execute(
                    "INSERT OR IGNORE INTO doctor_leave (doctor_id, date) VALUES (?, ?)",
                    (leave["doctor_id"], leave["date"]),
                )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    log.info("clinic config loaded: %d doctors", len(config.get("doctors", [])))
