"""Model Context Protocol server for the clinic.

Mounted on the API at /mcp (streamable HTTP). The voice agent loads these tools
through LiveKit's MCPToolset, and any other MCP client (Claude Desktop, an IDE,
another agent) can use them too.

Read tools: search_knowledge_base, get_doctor, get_free_slots.
Write tools: verify_caller, book_appointment, reschedule_appointment and
cancel_appointment, with the same guardrails as the voice agent's own tools:
- nothing changes without caller_confirmed=true (the client must read back and ask)
- an existing booking is only shown or changed when phone number AND patient name
  match it, with one generic error for every mismatch; 3 failures lock that number
  for 15 minutes
- every write takes an idempotency key (a retry gets the stored result, never a
  second booking) and is read back from the database before it is reported as done
The voice agent itself uses only the read tools over MCP; its writes run through
its own tools, which also track verification across the call.
"""

from __future__ import annotations

import threading
import time
from typing import Any

from mcp.server.mcpserver import MCPServer

from shared.kb import get_kb

from .service import ClinicError, ClinicService


MAX_VERIFY_FAILURES = 3
LOCKOUT_S = 15 * 60

NOT_CONFIRMED_TEXT = "Nothing changed yet. Read back the details to the caller and call again with caller_confirmed=true only after they clearly say yes."


class _Lockout:
    """Failed identity checks per phone number (by keyed hash)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._fails: dict[str, list[float]] = {}

    def locked(self, key: str) -> bool:
        with self._lock:
            recent = [t for t in self._fails.get(key, []) if time.monotonic() - t < LOCKOUT_S]
            self._fails[key] = recent
            return len(recent) >= MAX_VERIFY_FAILURES

    def fail(self, key: str) -> None:
        with self._lock:
            self._fails.setdefault(key, []).append(time.monotonic())

    def clear(self, key: str) -> None:
        with self._lock:
            self._fails.pop(key, None)


def build_mcp(get_service, on_gap=None, get_idem=None) -> MCPServer:
    """on_gap(query, best_score) is called when the knowledge base has no answer, so
    MCP clients feed the self-improving loop too. get_idem() returns the idempotency
    store shared with the REST API."""
    mcp = MCPServer(
        "clinic",
        instructions=(
            "Tools for Sunrise Clinic: approved knowledge base, doctors, free slots, and booking changes. "
            "Answer clinic questions only from search_knowledge_base. Before any booking change, read the "
            "details back to the caller and pass caller_confirmed=true only after they say yes. Only report a "
            "change as done when the result has confirmed_by_database=true."
        ),
        version="1.1.0",
    )
    lockout = _Lockout()

    def phone_key(service: ClinicService, phone: str) -> str:
        return service.vault.phone_hash(service._normalize_phone(phone))

    def identity_failed(key: str) -> dict[str, Any]:
        lockout.fail(key)
        return {"error": "identity_not_verified",
                "message": "The phone number and patient name must both match a booking. Do not say which one "
                "was wrong. Ask the caller to check both, or offer a callback from the front desk."}

    def locked_error() -> dict[str, Any]:
        return {"error": "verification_locked",
                "message": "Too many failed identity checks for this number. Try again later or offer a callback "
                "from the front desk."}

    def idempotent(key: str, endpoint: str, fn) -> tuple[int, dict[str, Any]]:
        store = get_idem() if get_idem else None
        full_key = f"mcp:{key}"[:120] if key else None
        if store is not None and full_key:
            cached = store.get(full_key)
            if cached:
                return cached[0], cached[1] | {"idempotent_replay": True}
        try:
            result, status = fn(), 200
        except ClinicError as e:
            result, status = e.to_dict(), e.status
        if store is not None and full_key:
            store.put(full_key, endpoint, status, result)
        return status, result

    def read_back(service: ClinicService, ref: str, phone: str, check) -> bool:
        try:
            return bool(check(service.appointment_status(ref, phone)))
        except ClinicError:
            return False

    @mcp.tool()
    def search_knowledge_base(query: str) -> dict[str, Any]:
        """Search the clinic's approved knowledge base (hours, fees, policies, services, doctors).

        Returns matching passages. If found is false, the knowledge base does not cover the
        question: say you don't have that information and offer to connect the caller to staff.
        """
        res = get_kb().answer(query)
        if not res["found"] and on_gap is not None:
            try:
                on_gap(query, res["best_score"])
            except Exception:  # never fail the tool over logging
                pass
        return {
            "found": res["found"],
            "passages": [{"title": r["title"], "text": r["text"], "source": r["source"]} for r in res["results"]],
            "best_score": res["best_score"],
        }

    @mcp.tool()
    def get_doctor(name_or_specialty: str) -> dict[str, Any]:
        """Doctor profile(s) by name, specialty or symptom: specialty, fee, languages and weekly hours."""
        service: ClinicService = get_service()
        doctors = service.match_doctors(name_or_specialty)
        return {
            "doctors": [
                {k: d[k] for k in ("id", "name", "specialty", "qualifications", "languages", "fee_inr", "schedule")}
                for d in doctors[:5]
            ]
        }

    @mcp.tool()
    def get_free_slots(doctor_or_specialty: str = "", date: str = "", time_of_day: str = "") -> dict[str, Any]:
        """Free appointment slots for a doctor or specialty from a date (YYYY-MM-DD, default today)."""
        service: ClinicService = get_service()
        try:
            return service.availability(doctor_or_specialty or None, date or None, time_of_day or None)
        except ClinicError as e:
            return e.to_dict()

    @mcp.tool()
    def verify_caller(phone: str, patient_name: str) -> dict[str, Any]:
        """Verify a caller before discussing, rescheduling or cancelling an existing booking.

        Returns their upcoming appointments only when the phone number AND the patient's
        name match a booking. 3 failed attempts lock the number for 15 minutes.
        """
        service: ClinicService = get_service()
        try:
            key = phone_key(service, phone)
        except ClinicError as e:
            return e.to_dict()
        if lockout.locked(key):
            return locked_error()
        try:
            found = service.verify_identity(phone, patient_name)
        except ClinicError as e:
            if e.code == "identity_not_verified":
                return identity_failed(key)
            return e.to_dict()
        lockout.clear(key)
        return {"verified": True, "appointments": [
            {k: a[k] for k in ("ref", "doctor_id", "doctor_name", "date", "time", "when") if k in a} for a in found
        ]}

    @mcp.tool()
    def book_appointment(
        doctor_id: str, date: str, time: str, patient_name: str, phone: str, caller_confirmed: bool,
        idempotency_key: str, reason: str = "",
    ) -> dict[str, Any]:
        """Book a new appointment in a free slot (from get_free_slots).

        caller_confirmed must be true only after you read back doctor, day, time and name and the
        caller said yes. idempotency_key: any unique string for this booking; reuse it when retrying
        after a timeout so the booking is never made twice.
        """
        if not caller_confirmed:
            return {"status": "not_confirmed", "confirmed_by_database": False, "message": NOT_CONFIRMED_TEXT}
        service: ClinicService = get_service()
        status, res = idempotent(idempotency_key, "mcp_book", lambda: service.book(
            doctor_id, date, time, patient_name, phone, reason, "mcp", None))
        if status != 200:
            return res
        ok = read_back(service, res["ref"], phone, lambda r: r.get("status") == "booked")
        return {"status": "booked" if ok else "unknown", "confirmed_by_database": ok, "reference": res["ref"],
                "doctor": res.get("doctor_name"), "when": res.get("when"), "fee_inr": res.get("fee_inr"),
                **({"idempotent_replay": True} if res.get("idempotent_replay") else {})}

    def _owned_write(action: str, reference: str, phone: str, patient_name: str, caller_confirmed: bool,
                     idempotency_key: str, fn, check) -> dict[str, Any]:
        service: ClinicService = get_service()
        try:
            key = phone_key(service, phone)
        except ClinicError as e:
            return e.to_dict()
        if lockout.locked(key):
            return locked_error()
        if not (patient_name or "").strip():
            return {"error": "patient_name_required", "message": "Ask for the patient's full name and verify first."}
        if not caller_confirmed:
            return {"status": "not_confirmed", "confirmed_by_database": False, "message": NOT_CONFIRMED_TEXT}
        status, res = idempotent(idempotency_key, f"mcp_{action}", lambda: fn(service))
        if status == 404:
            return identity_failed(key)
        if status != 200:
            return res
        lockout.clear(key)
        ok = read_back(service, res["ref"], phone, lambda r: check(r, res))
        return {"status": action if ok else "unknown", "confirmed_by_database": ok, "reference": res["ref"],
                "doctor": res.get("doctor_name"), "when": res.get("when"),
                **({"idempotent_replay": True} if res.get("idempotent_replay") else {})}

    @mcp.tool()
    def reschedule_appointment(
        reference: str, phone: str, patient_name: str, new_date: str, new_time: str, caller_confirmed: bool,
        idempotency_key: str, new_doctor_id: str = "",
    ) -> dict[str, Any]:
        """Move an existing appointment to a new free slot.

        The phone number and patient name must match the booking (as for verify_caller).
        caller_confirmed must be true only after the caller agreed to the new day and time.
        Reuse idempotency_key when retrying.
        """
        return _owned_write(
            "rescheduled", reference, phone, patient_name, caller_confirmed, idempotency_key,
            lambda service: service.reschedule(reference, phone, new_date, new_time, new_doctor_id or None, None,
                                               patient_name),
            lambda r, res: r.get("status") == "booked" and r.get("date") == res["date"] and r.get("time") == res["time"],
        )

    @mcp.tool()
    def cancel_appointment(
        reference: str, phone: str, patient_name: str, caller_confirmed: bool, idempotency_key: str, reason: str = "",
    ) -> dict[str, Any]:
        """Cancel an existing appointment.

        The phone number and patient name must match the booking (as for verify_caller).
        caller_confirmed must be true only after the caller clearly confirmed the cancellation.
        Reuse idempotency_key when retrying.
        """
        return _owned_write(
            "cancelled", reference, phone, patient_name, caller_confirmed, idempotency_key,
            lambda service: service.cancel(reference, phone, reason, None, patient_name),
            lambda r, res: r.get("status") == "cancelled",
        )

    return mcp
