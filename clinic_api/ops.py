"""Operational features: idempotent writes, fault injection, human handoff,
staff availability and knowledge-base gap logging."""

from __future__ import annotations

import asyncio
import json
import secrets
import threading
from datetime import datetime, time, timezone
from typing import Any

from shared.pii import redact

from .crypto import PhoneError, normalize_phone
from .service import ClinicService, _utcnow_iso

_TICKET_ALPHABET = "ACDEFGHJKMNPQRTUVWXY34679"


class Idempotency:
    """Stores the response of each write by its idempotency key."""

    def __init__(self, service: ClinicService) -> None:
        self.db = service.db

    def get(self, key: str | None) -> tuple[int, dict[str, Any]] | None:
        if not key:
            return None
        row = self.db.connect().execute("SELECT status, response FROM idempotency WHERE key = ?", (key,)).fetchone()
        return (row["status"], json.loads(row["response"])) if row else None

    def put(self, key: str | None, endpoint: str, status: int, response: dict[str, Any]) -> None:
        if not key:
            return
        with self.db.write_lock:
            self.db.connect().execute(
                "INSERT OR IGNORE INTO idempotency (key, endpoint, status, response, created_at) VALUES (?, ?, ?, ?, ?)",
                (key, endpoint, status, json.dumps(response), _utcnow_iso()),
            )


class Faults:
    """Fault injection for demos and tests: make the next N calls to an endpoint
    time out or fail, to show that the agent recovers without false claims.

    modes:
      timeout_after_commit  - the write succeeds, but the response comes too late
                              (the client times out and must retry safely)
      timeout               - the request hangs and is NOT processed
      error                 - HTTP 503, nothing processed
    """

    TARGETS = {"book", "reschedule", "cancel", "availability", "verify"}
    MODES = {"timeout_after_commit", "timeout", "error"}

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._faults: dict[str, dict[str, Any]] = {}
        self.delay_s = 8.0  # longer than the agent's client timeout (6 s)

    def set(self, target: str, mode: str, count: int = 1) -> dict[str, Any]:
        if target not in self.TARGETS or mode not in self.MODES:
            raise ValueError(f"target must be one of {sorted(self.TARGETS)}, mode one of {sorted(self.MODES)}")
        with self._lock:
            self._faults[target] = {"mode": mode, "remaining": max(1, count)}
            return self.list()

    def clear(self) -> None:
        with self._lock:
            self._faults.clear()

    def list(self) -> dict[str, Any]:
        return {k: dict(v) for k, v in self._faults.items()}

    def take(self, target: str) -> str | None:
        with self._lock:
            f = self._faults.get(target)
            if not f:
                return None
            f["remaining"] -= 1
            if f["remaining"] <= 0:
                del self._faults[target]
            return f["mode"]

    async def sleep(self) -> None:
        await asyncio.sleep(self.delay_s)


class Settings:
    def __init__(self, service: ClinicService) -> None:
        self.db = service.db

    def get(self, key: str, default: str = "") -> str:
        row = self.db.connect().execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default

    def set(self, key: str, value: str) -> None:
        with self.db.write_lock:
            self.db.connect().execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )


class Handoffs:
    def __init__(self, service: ClinicService, settings: Settings) -> None:
        self.service = service
        self.settings = settings

    def staff_status(self) -> dict[str, Any]:
        """Front-desk staff are available when the operator toggle is on AND it is
        within front-desk hours (from clinic.json)."""
        cfg = self.service.config.get("handoff", {})
        online = self.settings.get("staff_online", "true" if cfg.get("staff_online_default", True) else "false") == "true"
        now = self.service.now()
        hours = cfg.get("hours", "09:00-20:00")
        start, end = (time.fromisoformat(x) for x in hours.split("-"))
        working_day = now.weekday() in cfg.get("weekdays", [0, 1, 2, 3, 4, 5])
        in_hours = working_day and start <= now.time() < end
        return {
            "online_toggle": online,
            "in_hours": in_hours,
            "available": online and in_hours,
            "hours": hours,
            "callback_promise": cfg.get("callback_promise", "within 2 working hours"),
        }

    def _ticket(self) -> str:
        conn = self.service.db.connect()
        for _ in range(20):
            t = "H" + "".join(secrets.choice(_TICKET_ALPHABET) for _ in range(4))
            if not conn.execute("SELECT 1 FROM handoffs WHERE ticket = ?", (t,)).fetchone():
                return t
        raise RuntimeError("could not allocate a ticket")

    def create(
        self,
        call_id: str | None,
        reason: str,
        summary: str,
        phone: str | None,
        status: str,
    ) -> dict[str, Any]:
        phone_n = None
        if phone:
            try:
                phone_n = normalize_phone(phone)
            except PhoneError:
                phone_n = None
        now = _utcnow_iso()
        ticket = self._ticket()
        with self.service.db.write_lock:
            self.service.db.connect().execute(
                """INSERT INTO handoffs (ticket, call_id, reason, summary, phone_enc, phone_last4, status, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    ticket, call_id, redact(reason)[:200], redact(summary)[:1000],
                    self.service.vault.encrypt(phone_n) if phone_n else None, phone_n[-4:] if phone_n else None,
                    status, now, now,
                ),
            )
        return self.get(ticket)

    def update_status(self, ticket: str, status: str) -> dict[str, Any]:
        with self.service.db.write_lock:
            self.service.db.connect().execute(
                "UPDATE handoffs SET status = ?, updated_at = ? WHERE ticket = ?", (status, _utcnow_iso(), ticket)
            )
        return self.get(ticket)

    def get(self, ticket: str) -> dict[str, Any]:
        row = self.service.db.connect().execute("SELECT * FROM handoffs WHERE ticket = ?", (ticket,)).fetchone()
        return self._view(row) if row else {}

    def _view(self, row) -> dict[str, Any]:
        return {
            "ticket": row["ticket"],
            "call_id": row["call_id"],
            "reason": row["reason"],
            "summary": row["summary"],
            "phone": ("******" + row["phone_last4"]) if row["phone_last4"] else "",
            "status": row["status"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def list(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = self.service.db.connect().execute(
            "SELECT * FROM handoffs ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [self._view(r) for r in rows]


class KBGaps:
    def __init__(self, service: ClinicService) -> None:
        self.db = service.db

    def log(self, query: str, best_score: float, call_id: str | None) -> None:
        q = redact(query or "").strip()[:300]
        if not q:
            return
        with self.db.write_lock:
            self.db.connect().execute(
                "INSERT INTO kb_gaps (call_id, query, best_score, at) VALUES (?, ?, ?, ?)",
                (call_id, q, float(best_score or 0), _utcnow_iso()),
            )

    def list(self, limit: int = 500) -> list[dict[str, Any]]:
        rows = self.db.connect().execute("SELECT * FROM kb_gaps ORDER BY at DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]


def utc_now() -> datetime:
    return datetime.now(timezone.utc)
