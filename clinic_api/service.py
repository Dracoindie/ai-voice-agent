"""Scheduling logic: availability, booking, rescheduling, cancelling, call records.

Everything the voice agent can do goes through this class, so the same rules
apply whether a booking comes from a phone call, the browser or the REST API.
"""

from __future__ import annotations

import difflib
import json
import re
import secrets
import sqlite3
from collections.abc import Callable
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from shared.pii import mask_name, mask_phone, redact

from .crypto import PhoneError, Vault, normalize_phone
from .db import Database
from .timeparse import (
    ParseError,
    parse_date,
    parse_time,
    spoken_date,
    spoken_time,
    time_of_day_matches,
)

_REF_ALPHABET = "ACDEFGHJKMNPQRTUVWXY34679"  # no 0/O, 1/I/L, 2/Z, 5/S, 8/B look- or sound-alikes


def name_matches(given: str, stored: str) -> bool:
    """Tolerant name check for identity verification: speech recognition may
    misspell names ("Raahul Sharma"), so compare with a similarity ratio. The
    first name must match closely; a surname, if the caller gave one, too."""
    g = [w for w in re.sub(r"[^a-z\s]", " ", (given or "").lower()).split() if w not in {"mr", "mrs", "ms", "dr"}]
    st = re.sub(r"[^a-z\s]", " ", (stored or "").lower()).split()
    if not g or not st:
        return False
    if difflib.SequenceMatcher(None, " ".join(g), " ".join(st)).ratio() >= 0.85:
        return True
    if difflib.SequenceMatcher(None, g[0], st[0]).ratio() < 0.8:
        return False
    if len(g) > 1 and len(st) > 1:
        return difflib.SequenceMatcher(None, g[-1], st[-1]).ratio() >= 0.7
    return True


RESOLVED_OUTCOMES = {"booked", "rescheduled", "cancelled", "answered"}


class ClinicError(Exception):
    """A business-rule failure the caller can act on (slot taken, not found, ...)."""

    def __init__(self, code: str, message: str, status: int = 400, **data: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.data = data

    def to_dict(self) -> dict[str, Any]:
        return {"error": self.code, "message": self.message, **self.data}


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class ClinicService:
    def __init__(
        self,
        db: Database,
        vault: Vault,
        config: dict[str, Any],
        tz: str = "Asia/Kolkata",
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.db = db
        self.vault = vault
        self.config = config
        from shared.config import get_settings

        self.usd_to_inr = get_settings().usd_to_inr
        self.clinic = config.get("clinic", {})
        self.tz = ZoneInfo(tz)
        self._now_fn = now_fn

    # ------------------------------------------------------------------ time
    def now(self) -> datetime:
        if self._now_fn:
            n = self._now_fn()
            return n if n.tzinfo else n.replace(tzinfo=self.tz)
        return datetime.now(self.tz)

    def today(self) -> date:
        return self.now().date()

    def _parse_date(self, value: str) -> date:
        try:
            return parse_date(value, self.today())
        except ParseError as e:
            raise ClinicError("invalid_date", str(e)) from e

    def _parse_time(self, value: str) -> time:
        try:
            return parse_time(value)
        except ParseError as e:
            raise ClinicError("invalid_time", str(e)) from e

    # --------------------------------------------------------------- doctors
    def _doctor_rows(self) -> list[sqlite3.Row]:
        return self.db.connect().execute(
            "SELECT * FROM doctors WHERE active = 1 ORDER BY specialty, name"
        ).fetchall()

    def _doctor_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        hours = self.db.connect().execute(
            "SELECT weekday, start_time, end_time FROM doctor_hours WHERE doctor_id = ? ORDER BY weekday, start_time",
            (row["id"],),
        ).fetchall()
        days: dict[int, list[str]] = {}
        for h in hours:
            days.setdefault(h["weekday"], []).append(
                f"{spoken_time(h['start_time'])} to {spoken_time(h['end_time'])}"
            )
        names = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
        schedule = "; ".join(f"{names[d]} {', '.join(r)}" for d, r in sorted(days.items()))
        return {
            "id": row["id"],
            "name": row["name"],
            "specialty": row["specialty"],
            "qualifications": row["qualifications"],
            "languages": json.loads(row["languages"]),
            "fee_inr": row["fee_inr"],
            "slot_minutes": row["slot_minutes"],
            "schedule": schedule,
            "aliases": json.loads(row["aliases"]),
        }

    def list_doctors(self) -> list[dict[str, Any]]:
        return [self._doctor_dict(r) for r in self._doctor_rows()]

    def get_doctor(self, doctor_id: str) -> dict[str, Any]:
        row = self.db.connect().execute(
            "SELECT * FROM doctors WHERE id = ? AND active = 1", (doctor_id,)
        ).fetchone()
        if not row:
            matches = self.match_doctors(doctor_id)
            if len(matches) == 1:
                return matches[0]
            raise ClinicError(
                "doctor_not_found",
                f"No doctor matches '{doctor_id}'.",
                status=404,
                doctors=[{"id": d["id"], "name": d["name"], "specialty": d["specialty"]} for d in self.list_doctors()],
            )
        return self._doctor_dict(row)

    def match_doctors(self, query: str | None) -> list[dict[str, Any]]:
        """Match a doctor id, name, specialty or symptom keyword. Empty query = all doctors."""
        doctors = self.list_doctors()
        if not query or not query.strip():
            return doctors
        q = query.strip().lower().replace("dr.", "").replace("doctor", "").strip()
        if not q:
            return doctors
        exact = [d for d in doctors if d["id"] == q]
        if exact:
            return exact
        hits = []
        for d in doctors:
            name = d["name"].lower().replace("dr.", "").strip()
            hay = [name, *name.split(), d["specialty"].lower(), *(a.lower() for a in d["aliases"])]
            if any(q == h or (len(q) >= 3 and (q in h or h in q)) for h in hay):
                hits.append(d)
        if hits:
            return hits
        # fuzzy on names and specialties (STT may misspell "Mehta" as "Metha")
        for d in doctors:
            name = d["name"].lower().replace("dr.", "").strip()
            candidates = [name, *name.split(), d["specialty"].lower()]
            if any(difflib.SequenceMatcher(None, q, c).ratio() >= 0.75 for c in candidates):
                hits.append(d)
        return hits

    # ----------------------------------------------------------------- slots
    def _is_closed(self, d: date) -> bool:
        return d.isoformat() in set(self.clinic.get("holidays", [])) or d.weekday() == 6

    def _schedule_slots(self, doctor_id: str, slot_minutes: int, d: date) -> list[str]:
        conn = self.db.connect()
        if self._is_closed(d):
            return []
        if conn.execute(
            "SELECT 1 FROM doctor_leave WHERE doctor_id = ? AND date = ?", (doctor_id, d.isoformat())
        ).fetchone():
            return []
        rows = conn.execute(
            "SELECT start_time, end_time FROM doctor_hours WHERE doctor_id = ? AND weekday = ? ORDER BY start_time",
            (doctor_id, d.weekday()),
        ).fetchall()
        slots = []
        for r in rows:
            cur = datetime.combine(d, time.fromisoformat(r["start_time"]))
            end = datetime.combine(d, time.fromisoformat(r["end_time"]))
            while cur + timedelta(minutes=slot_minutes) <= end:
                slots.append(cur.strftime("%H:%M"))
                cur += timedelta(minutes=slot_minutes)
        return slots

    def free_slots(self, doctor_id: str, d: date, exclude_appointment_id: int | None = None) -> list[str]:
        doc = self.get_doctor(doctor_id)
        all_slots = self._schedule_slots(doc["id"], doc["slot_minutes"], d)
        if not all_slots:
            return []
        taken = {
            r["time"]
            for r in self.db.connect().execute(
                "SELECT id, time FROM appointments WHERE doctor_id = ? AND date = ? AND status = 'booked'",
                (doc["id"], d.isoformat()),
            ).fetchall()
            if r["id"] != exclude_appointment_id
        }
        earliest = self.now() + timedelta(minutes=int(self.clinic.get("min_booking_lead_minutes", 30)))
        out = []
        for s in all_slots:
            if s in taken:
                continue
            if datetime.combine(d, time.fromisoformat(s), tzinfo=self.tz) < earliest:
                continue
            out.append(s)
        return out

    def availability(
        self,
        doctor: str | None = None,
        date_str: str | None = None,
        time_of_day: str | None = None,
        days: int = 7,
        max_slots_per_doctor: int = 6,
    ) -> dict[str, Any]:
        """Free slots for the doctor(s) matching ``doctor`` (id, name or specialty).

        If ``date_str`` is given, that day is checked first; if it has nothing,
        the search continues forward so the agent can offer the next opening.
        """
        doctors = self.match_doctors(doctor)
        if not doctors:
            raise ClinicError(
                "doctor_not_found",
                f"No doctor or specialty matches '{doctor}'.",
                status=404,
                available_specialties=sorted({d["specialty"] for d in self.list_doctors()}),
            )
        start = self._parse_date(date_str) if date_str else self.today()
        if start < self.today():
            raise ClinicError("date_in_past", f"{spoken_date(start)} is in the past.")
        window = int(self.clinic.get("booking_window_days", 30))
        last_day = self.today() + timedelta(days=window)
        days = max(1, min(days, 14))
        results = []
        requested_day_free = False
        for doc in doctors:
            d = start
            found = None
            while d <= min(start + timedelta(days=days - 1), last_day):
                slots = [s for s in self.free_slots(doc["id"], d) if time_of_day_matches(s, time_of_day)]
                if slots:
                    found = (d, slots)
                    break
                d += timedelta(days=1)
            if found:
                d, slots = found
                if date_str and d == start:
                    requested_day_free = True
                results.append(
                    {
                        "doctor_id": doc["id"],
                        "doctor_name": doc["name"],
                        "specialty": doc["specialty"],
                        "fee_inr": doc["fee_inr"],
                        "date": d.isoformat(),
                        "day": spoken_date(d, self.today()),
                        "slots": slots[:max_slots_per_doctor],
                        "slots_spoken": [spoken_time(s) for s in slots[:max_slots_per_doctor]],
                        "more_slots_that_day": max(0, len(slots) - max_slots_per_doctor),
                    }
                )
        results.sort(key=lambda r: (r["date"], r["slots"][0]))
        if not results:
            note = f"No free slots found in the {days} days from {spoken_date(start, self.today())}."
        elif date_str and not requested_day_free:
            note = f"Nothing free on {spoken_date(start, self.today())}; these are the next openings."
        else:
            note = "Offer at most two or three of these times to the caller."
        return {"requested_date": start.isoformat(), "time_of_day": time_of_day or "any", "results": results, "note": note}

    def _alternatives(self, doctor_id: str, d: date, around: time | None = None, limit: int = 3) -> list[dict[str, str]]:
        out: list[dict[str, str]] = []
        day = d
        for _ in range(7):
            slots = self.free_slots(doctor_id, day)
            if around and day == d:
                slots.sort(key=lambda s: abs(
                    (datetime.combine(d, time.fromisoformat(s)) - datetime.combine(d, around)).total_seconds()
                ))
            for s in slots:
                out.append({"date": day.isoformat(), "time": s, "spoken": f"{spoken_date(day, self.today())} at {spoken_time(s)}"})
                if len(out) >= limit:
                    return out
            day += timedelta(days=1)
        return out

    def _validate_slot(self, doc: dict[str, Any], d: date, t: time, exclude_appointment_id: int | None = None) -> str:
        slot = t.strftime("%H:%M")
        if d < self.today():
            raise ClinicError("date_in_past", f"{spoken_date(d)} is in the past.")
        window = int(self.clinic.get("booking_window_days", 30))
        if d > self.today() + timedelta(days=window):
            raise ClinicError("too_far_ahead", f"Bookings open only {window} days in advance.")
        if self._is_closed(d):
            raise ClinicError(
                "clinic_closed", f"The clinic is closed on {spoken_date(d)}.",
                alternatives=self._alternatives(doc["id"], d + timedelta(days=1)),
            )
        schedule = self._schedule_slots(doc["id"], doc["slot_minutes"], d)
        if not schedule:
            raise ClinicError(
                "doctor_unavailable", f"{doc['name']} is not available on {spoken_date(d)}.",
                alternatives=self._alternatives(doc["id"], d),
            )
        if slot not in schedule:
            raise ClinicError(
                "not_a_slot", f"{spoken_time(slot)} is not a valid slot for {doc['name']} on {spoken_date(d)}.",
                alternatives=self._alternatives(doc["id"], d, t),
            )
        if slot not in self.free_slots(doc["id"], d, exclude_appointment_id):
            raise ClinicError(
                "slot_taken", f"{spoken_time(slot)} on {spoken_date(d)} with {doc['name']} is no longer available.",
                status=409, alternatives=self._alternatives(doc["id"], d, t),
            )
        return slot

    # ---------------------------------------------------------- appointments
    def _new_ref(self) -> str:
        conn = self.db.connect()
        for _ in range(20):
            ref = "".join(secrets.choice(_REF_ALPHABET) for _ in range(5))
            if not conn.execute("SELECT 1 FROM appointments WHERE ref = ?", (ref,)).fetchone():
                return ref
        raise RuntimeError("could not allocate an appointment reference")

    def _normalize_phone(self, phone: str) -> str:
        try:
            return normalize_phone(phone)
        except PhoneError as e:
            raise ClinicError("invalid_phone", "Please provide a valid 10 digit mobile number.") from e

    def _appointment_view(self, row: sqlite3.Row, reveal: bool = False) -> dict[str, Any]:
        doc = self.db.connect().execute("SELECT name, specialty, fee_inr FROM doctors WHERE id = ?", (row["doctor_id"],)).fetchone()
        name = self.vault.decrypt(row["patient_name_enc"])
        view = {
            "ref": row["ref"],
            "doctor_id": row["doctor_id"],
            "doctor_name": doc["name"] if doc else row["doctor_id"],
            "specialty": doc["specialty"] if doc else "",
            "fee_inr": doc["fee_inr"] if doc else None,
            "date": row["date"],
            "time": row["time"],
            "when": f"{spoken_date(row['date'], self.today())} at {spoken_time(row['time'])}",
            "status": row["status"],
            "patient_first_name": name.split()[0] if name else "",
            "patient": name if reveal else mask_name(name),
            "phone": mask_phone("000000" + row["phone_last4"]),
            "reason": row["reason"],
            "channel": row["channel"],
            "reschedule_count": row["reschedule_count"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
        return view

    def _event(self, appointment_id: int, event: str, detail: str = "", call_id: str | None = None) -> None:
        self.db.connect().execute(
            "INSERT INTO appointment_events (appointment_id, event, detail, call_id, at) VALUES (?, ?, ?, ?, ?)",
            (appointment_id, event, detail, call_id, _utcnow_iso()),
        )

    def book(
        self,
        doctor_id: str,
        date_str: str,
        time_str: str,
        patient_name: str,
        phone: str,
        reason: str = "",
        channel: str = "web",
        call_id: str | None = None,
    ) -> dict[str, Any]:
        patient_name = " ".join((patient_name or "").split())
        if len(patient_name) < 2 or len(patient_name) > 80:
            raise ClinicError("invalid_name", "Please provide the patient's full name.")
        phone_n = self._normalize_phone(phone)
        doc = self.get_doctor(doctor_id)
        d = self._parse_date(date_str)
        t = self._parse_time(time_str)
        conn = self.db.connect()
        phone_hash = self.vault.phone_hash(phone_n)
        with self.db.write_lock:
            slot = self._validate_slot(doc, d, t)
            dup = conn.execute(
                "SELECT * FROM appointments WHERE phone_hash = ? AND doctor_id = ? AND date = ? AND status = 'booked'",
                (phone_hash, doc["id"], d.isoformat()),
            ).fetchone()
            if dup:
                raise ClinicError(
                    "already_booked",
                    f"This number already has an appointment with {doc['name']} on {spoken_date(d)} at {spoken_time(dup['time'])}.",
                    status=409, existing=self._appointment_view(dup),
                )
            now = _utcnow_iso()
            ref = self._new_ref()
            conn.execute("BEGIN IMMEDIATE")
            try:
                cur = conn.execute(
                    """INSERT INTO appointments (ref, doctor_id, date, time, status, patient_name_enc, phone_enc,
                       phone_hash, phone_last4, reason, channel, call_id, created_at, updated_at)
                       VALUES (?, ?, ?, ?, 'booked', ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        ref, doc["id"], d.isoformat(), slot, self.vault.encrypt(patient_name),
                        self.vault.encrypt(phone_n), phone_hash, phone_n[-4:], (reason or "")[:200],
                        channel, call_id, now, now,
                    ),
                )
                self._event(cur.lastrowid, "booked", "", call_id)
                conn.execute("COMMIT")
            except sqlite3.IntegrityError as e:
                conn.execute("ROLLBACK")
                raise ClinicError(
                    "slot_taken", f"{spoken_time(slot)} was just taken.", status=409,
                    alternatives=self._alternatives(doc["id"], d, t),
                ) from e
            except Exception:
                conn.execute("ROLLBACK")
                raise
            row = conn.execute("SELECT * FROM appointments WHERE ref = ?", (ref,)).fetchone()
        result = self._appointment_view(row)
        result["confirmation"] = (
            f"Booked with {doc['name']} on {result['when']}. Reference {' '.join(ref)}. Fee {doc['fee_inr']} rupees."
        )
        return result

    def find_appointments(self, phone: str, include_past: bool = False) -> list[dict[str, Any]]:
        phone_n = self._normalize_phone(phone)
        rows = self.db.connect().execute(
            "SELECT * FROM appointments WHERE phone_hash = ? AND status = 'booked' ORDER BY date, time",
            (self.vault.phone_hash(phone_n),),
        ).fetchall()
        today = self.today().isoformat()
        return [self._appointment_view(r) for r in rows if include_past or r["date"] >= today]

    def verify_identity(self, phone: str, patient_name: str) -> list[dict[str, Any]]:
        """Return the caller's upcoming appointments only if the phone number AND the
        patient name match a booking. One generic error for every failure, so a
        caller can't learn whether a number or a name exists."""
        phone_n = self._normalize_phone(phone)
        rows = self.db.connect().execute(
            "SELECT * FROM appointments WHERE phone_hash = ? AND status = 'booked' AND date >= ? ORDER BY date, time",
            (self.vault.phone_hash(phone_n), self.today().isoformat()),
        ).fetchall()
        mine = [r for r in rows if name_matches(patient_name, self.vault.decrypt(r["patient_name_enc"]))]
        if not mine:
            raise ClinicError(
                "identity_not_verified",
                "Could not verify an upcoming booking for that phone number and name.",
                status=403,
            )
        return [self._appointment_view(r) for r in mine]

    def _owned_appointment(self, ref: str, phone: str, patient_name: str | None = None) -> sqlite3.Row:
        ref_n = "".join(ch for ch in (ref or "").upper() if ch.isalnum())
        phone_n = self._normalize_phone(phone)
        row = self.db.connect().execute("SELECT * FROM appointments WHERE ref = ?", (ref_n,)).fetchone()
        # Same error whether the ref doesn't exist, belongs to another number or the
        # name doesn't match, so the API can't be used to probe other patients' bookings.
        if (
            not row
            or row["phone_hash"] != self.vault.phone_hash(phone_n)
            or (patient_name is not None and not name_matches(patient_name, self.vault.decrypt(row["patient_name_enc"])))
        ):
            raise ClinicError(
                "appointment_not_found",
                "No appointment found for that reference, phone number and name.",
                status=404,
            )
        if row["status"] != "booked":
            raise ClinicError("already_cancelled", "That appointment was already cancelled.", status=409)
        return row

    def appointment_status(self, ref: str, phone: str) -> dict[str, Any]:
        """Read-back used by the agent to verify a write really landed."""
        ref_n = "".join(ch for ch in (ref or "").upper() if ch.isalnum())
        row = self.db.connect().execute("SELECT * FROM appointments WHERE ref = ?", (ref_n,)).fetchone()
        if not row or row["phone_hash"] != self.vault.phone_hash(self._normalize_phone(phone)):
            raise ClinicError("appointment_not_found", "No appointment found.", status=404)
        return self._appointment_view(row)

    def reschedule(
        self,
        ref: str,
        phone: str,
        new_date: str,
        new_time: str,
        new_doctor_id: str | None = None,
        call_id: str | None = None,
        patient_name: str | None = None,
    ) -> dict[str, Any]:
        conn = self.db.connect()
        with self.db.write_lock:
            row = self._owned_appointment(ref, phone, patient_name)
            doc = self.get_doctor(new_doctor_id or row["doctor_id"])
            d = self._parse_date(new_date)
            t = self._parse_time(new_time)
            slot = self._validate_slot(doc, d, t, exclude_appointment_id=row["id"])
            if doc["id"] == row["doctor_id"] and d.isoformat() == row["date"] and slot == row["time"]:
                raise ClinicError("same_slot", "That is the same time as the current appointment.")
            old = f"{row['doctor_id']} {row['date']} {row['time']}"
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    """UPDATE appointments SET doctor_id = ?, date = ?, time = ?, updated_at = ?,
                       reschedule_count = reschedule_count + 1 WHERE id = ?""",
                    (doc["id"], d.isoformat(), slot, _utcnow_iso(), row["id"]),
                )
                self._event(row["id"], "rescheduled", f"from {old}", call_id)
                conn.execute("COMMIT")
            except sqlite3.IntegrityError as e:
                conn.execute("ROLLBACK")
                raise ClinicError(
                    "slot_taken", f"{spoken_time(slot)} was just taken.", status=409,
                    alternatives=self._alternatives(doc["id"], d, t),
                ) from e
            except Exception:
                conn.execute("ROLLBACK")
                raise
            updated = conn.execute("SELECT * FROM appointments WHERE id = ?", (row["id"],)).fetchone()
        result = self._appointment_view(updated)
        result["confirmation"] = f"Moved to {result['when']} with {doc['name']}. Reference stays {' '.join(updated['ref'])}."
        return result

    def cancel(
        self, ref: str, phone: str, reason: str = "", call_id: str | None = None, patient_name: str | None = None
    ) -> dict[str, Any]:
        conn = self.db.connect()
        with self.db.write_lock:
            row = self._owned_appointment(ref, phone, patient_name)
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    "UPDATE appointments SET status = 'cancelled', updated_at = ? WHERE id = ?",
                    (_utcnow_iso(), row["id"]),
                )
                self._event(row["id"], "cancelled", (reason or "")[:200], call_id)
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            updated = conn.execute("SELECT * FROM appointments WHERE id = ?", (row["id"],)).fetchone()
        result = self._appointment_view(updated)
        result["confirmation"] = f"Cancelled the appointment with {result['doctor_name']} on {result['when']}."
        return result

    def list_appointments(self, status: str | None = None, upcoming_only: bool = False, limit: int = 200) -> list[dict[str, Any]]:
        sql = "SELECT * FROM appointments"
        clauses, args = [], []
        if status:
            clauses.append("status = ?")
            args.append(status)
        if upcoming_only:
            clauses.append("date >= ?")
            args.append(self.today().isoformat())
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY updated_at DESC LIMIT ?"
        args.append(limit)
        return [self._appointment_view(r) for r in self.db.connect().execute(sql, args).fetchall()]

    # ----------------------------------------------------------------- FAQs
    def clinic_info(self) -> dict[str, Any]:
        """Approved clinic basics. Detailed answers come from the knowledge base."""
        return {"clinic": self.clinic}

    # ----------------------------------------------------------------- calls
    def start_call(self, call_id: str, channel: str = "web", language: str | None = None) -> None:
        with self.db.write_lock:
            self.db.connect().execute(
                """INSERT INTO calls (id, channel, status, started_at, language) VALUES (?, ?, 'active', ?, ?)
                   ON CONFLICT(id) DO NOTHING""",
                (call_id, channel, _utcnow_iso(), language),
            )

    def finish_call(self, call_id: str, payload: dict[str, Any]) -> None:
        """Store the call summary. The transcript is redacted again here as a
        second line of defence, whatever the client already did."""
        summary = dict(payload)
        transcript = summary.get("transcript") or []
        summary["transcript"] = [
            {**turn, "text": redact(str(turn.get("text", "")))} for turn in transcript if isinstance(turn, dict)
        ]
        with self.db.write_lock:
            conn = self.db.connect()
            conn.execute(
                """INSERT INTO calls (id, channel, status, started_at, ended_at, duration_s, language, outcome, summary)
                   VALUES (?, ?, 'completed', ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET status='completed', ended_at=excluded.ended_at,
                     duration_s=excluded.duration_s, language=excluded.language,
                     outcome=excluded.outcome, summary=excluded.summary""",
                (
                    call_id, summary.get("channel", "web"), summary.get("started_at") or _utcnow_iso(),
                    summary.get("ended_at") or _utcnow_iso(), summary.get("duration_s"),
                    summary.get("language"), summary.get("outcome"), json.dumps(summary, ensure_ascii=False),
                ),
            )

    def _call_view(self, row: sqlite3.Row, full: bool = False) -> dict[str, Any]:
        summary = json.loads(row["summary"] or "{}")
        view = {
            "id": row["id"],
            "channel": row["channel"],
            "status": row["status"],
            "started_at": row["started_at"],
            "ended_at": row["ended_at"],
            "duration_s": row["duration_s"],
            "language": row["language"],
            "outcome": row["outcome"],
            "latency": summary.get("latency", {}),
            "usage": summary.get("usage", {}),
            "cost": summary.get("cost", {}),
            "turns": summary.get("turn_count", 0),
            "tool_calls": summary.get("tool_calls", 0),
            "errors": summary.get("errors", 0),
            "models": summary.get("models", {}),
            "routing": summary.get("routing", {}),
            "kb_prefetch_hits": summary.get("kb_prefetch_hits", 0),
            "transfer": summary.get("transfer", {}),
            "sample": bool(summary.get("sample")),
        }
        if full:
            view["transcript"] = summary.get("transcript", [])
            view["turn_metrics"] = summary.get("turn_metrics", [])
            view["actions"] = summary.get("actions", [])
        return view

    def list_calls(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self.db.connect().execute("SELECT * FROM calls ORDER BY started_at DESC LIMIT ?", (limit,)).fetchall()
        return [self._call_view(r) for r in rows]

    def get_call(self, call_id: str) -> dict[str, Any]:
        row = self.db.connect().execute("SELECT * FROM calls WHERE id = ?", (call_id,)).fetchone()
        if not row:
            raise ClinicError("call_not_found", "Call not found.", status=404)
        return self._call_view(row, full=True)

    def stats(self) -> dict[str, Any]:
        conn = self.db.connect()
        appts = conn.execute("SELECT status, COUNT(*) AS n FROM appointments GROUP BY status").fetchall()
        events = conn.execute(
            "SELECT event, COUNT(*) AS n FROM appointment_events WHERE call_id IS NOT NULL GROUP BY event"
        ).fetchall()
        calls = [
            json.loads(r["summary"] or "{}") | {"outcome": r["outcome"]}
            for r in conn.execute("SELECT summary, outcome FROM calls WHERE status = 'completed'").fetchall()
        ]
        e2e = sorted(v for c in calls for v in c.get("latency", {}).get("e2e_ms_all", []) if v)
        costs = [c.get("cost", {}).get("total_usd", 0) or 0 for c in calls]
        durations = [c.get("duration_s") or 0 for c in calls]
        resolved = [c for c in calls if c.get("outcome") in RESOLVED_OUTCOMES]
        usage_tot: dict[str, float] = {}
        for c in calls:
            for k, v in (c.get("usage") or {}).items():
                if isinstance(v, (int, float)) and k != "llm_cached_ratio":
                    usage_tot[k] = usage_tot.get(k, 0) + v
        handoffs = conn.execute("SELECT status, summary FROM handoffs").fetchall()
        transfer: dict[str, int] = {}
        savings: dict[str, float] = {}
        for c in calls:
            for k, v in (c.get("transfer") or {}).items():
                if isinstance(v, int) and not isinstance(v, bool):
                    transfer[k] = transfer.get(k, 0) + v
            for k, v in ((c.get("cost") or {}).get("savings") or {}).items():
                savings[k] = savings.get(k, 0.0) + (v or 0)
        requested, live = transfer.get("requested", 0), transfer.get("live_attempts", 0)
        handoff_ok = sum(
            1 for h in handoffs if h["status"] in {"transferred", "staff_notified", "callback_requested", "resolved"} and len(h["summary"]) >= 10
        )

        def pct(p: float) -> float | None:
            if not e2e:
                return None
            k = min(len(e2e) - 1, max(0, round(p / 100 * (len(e2e) - 1))))
            return round(e2e[k])

        total_cost = sum(costs)
        return {
            "appointments": {r["status"]: r["n"] for r in appts},
            "voice_actions": {r["event"]: r["n"] for r in events},
            "calls_completed": len(calls),
            "calls_active": conn.execute("SELECT COUNT(*) FROM calls WHERE status = 'active'").fetchone()[0],
            "calls_resolved": len(resolved),
            "calls_escalated": sum(1 for c in calls if c.get("outcome") == "handoff"),
            "task_completion_rate": round(len(resolved) / len(calls), 3) if calls else None,
            "latency_ms": {"p50": pct(50), "p90": pct(90), "p95": pct(95), "samples": len(e2e)},
            "avg_cost_usd": round(total_cost / len(costs), 5) if costs else None,
            "cost_per_resolved_call_usd": round(total_cost / len(resolved), 5) if resolved else None,
            "avg_cost_per_minute_usd": round(total_cost / (sum(durations) / 60), 5) if sum(durations) > 0 else None,
            "total_cost_usd": round(total_cost, 4),
            "usage_totals": {k: round(v, 1) for k, v in usage_tot.items()},
            "handoffs": {
                "total": len(handoffs),
                "with_context": handoff_ok,
                "success_rate": round(handoff_ok / len(handoffs), 3) if handoffs else None,
            },
            "transfers": {
                "requested": requested,
                "delivered": transfer.get("delivered", 0),
                "failed": transfer.get("failed", 0),
                "live_attempts": live,
                "live_ok": transfer.get("live_ok", 0),
                "live_fallbacks": transfer.get("live_fallbacks", 0),
                # caller reached staff or got a callback ticket with a summary (target 98%)
                "success_rate": round(transfer.get("delivered", 0) / requested, 3) if requested else None,
                "live_success_rate": round(transfer.get("live_ok", 0) / live, 3) if live else None,
            },
            "llm_savings": {
                "cached_tokens": int(usage_tot.get("llm_cached_tokens", 0)),
                "cached_ratio": round(usage_tot.get("llm_cached_tokens", 0) / usage_tot["llm_input_tokens"], 3)
                if usage_tot.get("llm_input_tokens") else None,
                "history_trimmed_tokens": int(usage_tot.get("llm_history_trimmed_tokens", 0)),
                "cache_usd": round(savings.get("llm_cache_usd", 0.0), 5),
                "history_trim_usd": round(savings.get("history_trim_usd", 0.0), 5),
            },
            "kb_gaps": conn.execute("SELECT COUNT(*) FROM kb_gaps").fetchone()[0],
            "sample_calls": sum(1 for c in calls if c.get("sample")),
            "usd_to_inr": self.usd_to_inr,
        }
