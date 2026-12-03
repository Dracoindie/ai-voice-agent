"""Async client for the clinic API.

The agent talks to scheduling only through this class. To plug the agent into a
different practice-management system, implement the same methods against that
system's API (see docs/integrations.md)."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

log = logging.getLogger("voice_agent.clinic")


class ClinicAPIError(Exception):
    """A business error from the API (slot taken, not found, ...) with a message
    the LLM can relay to the caller."""

    def __init__(self, code: str, message: str, data: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data or {}

    def for_llm(self) -> str:
        text = self.message
        alts = self.data.get("alternatives") or []
        if alts:
            text += " Alternatives you can offer: " + "; ".join(
                f"{a['spoken']} (date {a['date']}, time {a['time']})" for a in alts
            ) + "."
        existing = self.data.get("existing")
        if existing:
            text += f" Existing booking reference {existing.get('ref')}."
        if self.data.get("available_specialties"):
            text += " Specialties available: " + ", ".join(self.data["available_specialties"]) + "."
        return text


class ClinicUnavailable(Exception):
    """The API could not be reached after retries."""


class ClinicClient:
    def __init__(
        self,
        base_url: str,
        agent_key: str,
        client: httpx.AsyncClient | None = None,
        timeout: float = 6.0,
        retries: int = 2,
    ) -> None:
        self._client = client or httpx.AsyncClient(base_url=base_url, timeout=timeout)
        self._owns_client = client is None
        self._headers = {"X-Agent-Key": agent_key}
        self._retries = retries

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        last_exc: Exception | None = None
        for attempt in range(self._retries + 1):
            try:
                resp = await self._client.request(method, path, headers=self._headers, **kwargs)
            except (httpx.TransportError, httpx.TimeoutException) as e:
                # Network failures and timeouts are retried. Writes are safe to retry:
                # each carries an idempotency key, so a write that committed before the
                # timeout returns its stored result instead of running twice.
                last_exc = e
                log.warning("clinic API %s %s failed (attempt %d): %s", method, path, attempt + 1, type(e).__name__)
                await asyncio.sleep(0.3 * (attempt + 1))
                continue
            if resp.status_code >= 500:
                last_exc = RuntimeError(f"server error {resp.status_code}")
                log.warning("clinic API %s %s returned %d (attempt %d)", method, path, resp.status_code, attempt + 1)
                await asyncio.sleep(0.3 * (attempt + 1))
                continue
            data = resp.json() if resp.content else {}
            if resp.status_code >= 400:
                if isinstance(data, dict) and "error" in data:
                    raise ClinicAPIError(data["error"], data.get("message", "Request failed."), data)
                detail = data.get("detail") if isinstance(data, dict) else None
                raise ClinicAPIError("bad_request", str(detail or f"Request failed ({resp.status_code})."))
            return data
        raise ClinicUnavailable(str(last_exc))

    # ---- reads
    async def clinic_info(self) -> dict[str, Any]:
        return await self._request("GET", "/api/clinic")

    async def doctors(self) -> list[dict[str, Any]]:
        return await self._request("GET", "/api/doctors")

    async def availability(
        self, doctor: str | None, date: str | None, time_of_day: str | None, days: int = 7
    ) -> dict[str, Any]:
        params = {k: v for k, v in {"doctor": doctor, "date": date, "time_of_day": time_of_day}.items() if v}
        params["days"] = days
        return await self._request("GET", "/api/availability", params=params)

    # ---- writes (need the agent key)
    async def book(self, **payload: Any) -> dict[str, Any]:
        return await self._request("POST", "/api/appointments", json=payload)

    async def verify(self, phone: str, patient_name: str) -> dict[str, Any]:
        """Upcoming appointments, only if the phone number AND name match a booking."""
        return await self._request("POST", "/api/identity/verify", json={"phone": phone, "patient_name": patient_name})

    async def status(self, ref: str, phone: str) -> dict[str, Any]:
        """Read back a booking from the database to confirm a write really happened."""
        return await self._request("GET", f"/api/appointments/{_clean_ref(ref)}/status", params={"phone": phone})

    async def staff(self) -> dict[str, Any]:
        return await self._request("GET", "/api/staff")

    async def handoff(self, **payload: Any) -> dict[str, Any]:
        return await self._request("POST", "/api/handoffs", json=payload)

    async def update_handoff(self, ticket: str, status: str) -> dict[str, Any]:
        return await self._request("POST", f"/api/handoffs/{ticket}", json={"status": status})

    async def log_gap(self, query: str, best_score: float, call_id: str | None) -> None:
        await self._request("POST", "/api/kb/gaps", json={"query": query[:300], "best_score": best_score, "call_id": call_id})

    async def reschedule(self, ref: str, **payload: Any) -> dict[str, Any]:
        return await self._request("POST", f"/api/appointments/{_clean_ref(ref)}/reschedule", json=payload)

    async def cancel(self, ref: str, **payload: Any) -> dict[str, Any]:
        return await self._request("POST", f"/api/appointments/{_clean_ref(ref)}/cancel", json=payload)

    async def call_started(self, call_id: str, channel: str, language: str | None) -> None:
        await self._request("POST", f"/api/calls/{call_id}/start", json={"channel": channel, "language": language})

    async def call_finished(self, call_id: str, summary: dict[str, Any]) -> None:
        await self._request("POST", f"/api/calls/{call_id}/finish", json=summary)


def _clean_ref(ref: str) -> str:
    cleaned = "".join(ch for ch in (ref or "").upper() if ch.isalnum())
    return cleaned or "UNKNOWN"
