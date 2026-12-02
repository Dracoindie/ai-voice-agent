"""The receptionist agent and the tools the LLM can call."""

from __future__ import annotations

import logging
import re
from collections.abc import AsyncIterable
from dataclasses import dataclass, field
from typing import Any

from livekit.agents import Agent, ModelSettings, RunContext, ToolError, function_tool

from shared.pii import Redactor

from .call_metrics import CallRecorder
from .clinic_client import ClinicAPIError, ClinicClient, ClinicUnavailable

log = logging.getLogger("voice_agent.receptionist")

_DEVANAGARI = re.compile(r"[ऀ-ॿ]")
_LATIN = re.compile(r"[A-Za-z]")


@dataclass
class CallState:
    call_id: str
    channel: str = "web"
    language: str = "en"
    caller_phone: str | None = None  # known for phone calls (SIP caller id)
    clinic_phone: str = ""
    redactor: Redactor = field(default_factory=Redactor)
    recorder: CallRecorder | None = None
    set_tts_language: Any = None  # callable(language) provided by the worker


def detect_language(text: str) -> str | None:
    """'hi' if the text is mostly Devanagari, 'en' if Latin, None if unclear."""
    deva = len(_DEVANAGARI.findall(text))
    latin = len(_LATIN.findall(text))
    if deva == 0 and latin == 0:
        return None
    return "hi" if deva >= latin else "en"


class Receptionist(Agent):
    def __init__(self, instructions: str, clinic: ClinicClient, tools: list | None = None) -> None:
        super().__init__(instructions=instructions, tools=tools or [])
        self.clinic = clinic

    # --------------------------------------------------------- language
    def _switch_language(self, state: CallState, language: str) -> None:
        if language == state.language:
            return
        log.info("switching voice language %s -> %s", state.language, language)
        state.language = language
        if state.recorder:
            state.recorder.languages.add(language)
        if state.set_tts_language:
            state.set_tts_language(language)

    async def tts_node(self, text: AsyncIterable[str], model_settings: ModelSettings):
        """Pick the TTS language from the reply's script before synthesis starts, so
        Hindi replies are spoken with a Hindi voice and English with an English one,
        without needing an extra LLM tool call."""
        state: CallState = self.session.userdata
        buffered: list[str] = []
        iterator = text.__aiter__()
        decided = False
        # Look at the first ~15 characters (a few ms of LLM output) to pick the
        # language; short prefixes like "Dr." alone are not enough to decide.
        async for chunk in iterator:
            buffered.append(chunk)
            if sum(len(b) for b in buffered) >= 15:
                decided = True
                break
        lang = detect_language("".join(buffered))
        if lang:
            self._switch_language(state, lang)

        async def replay() -> AsyncIterable[str]:
            for b in buffered:
                yield b
            if decided:
                async for rest in iterator:
                    yield rest

        async for frame in Agent.default.tts_node(self, replay(), model_settings):
            yield frame

    # ------------------------------------------------------------ helpers
    def _phone(self, state: CallState, phone: str | None) -> str:
        phone = (phone or "").strip()
        if not phone or phone.lower() in {"caller", "same", "this number", "calling number"}:
            if state.caller_phone:
                return state.caller_phone
            raise ToolError("Phone number missing. Ask the caller for their 10 digit mobile number.")
        state.redactor.add(phone)
        return phone

    async def _call(self, state: CallState, coro):
        try:
            return await coro
        except ClinicAPIError as e:
            raise ToolError(e.for_llm()) from e
        except ClinicUnavailable as e:
            log.error("clinic API unavailable: %s", e)
            raise ToolError(
                "The booking system is not responding. Apologise, and ask the caller to try again in a few minutes "
                f"or call the clinic directly at {state.clinic_phone}."
            ) from e

    # -------------------------------------------------------------- tools
    @function_tool()
    async def check_availability(
        self,
        context: RunContext[CallState],
        doctor_or_specialty: str | None = None,
        date: str | None = None,
        time_of_day: str | None = None,
    ) -> dict[str, Any]:
        """Find free appointment slots. Always call this before offering any time to the caller.

        Args:
            doctor_or_specialty: Doctor id from the doctor list (e.g. dr-ananya-rao), a doctor's name, or a specialty such as dermatologist. Leave empty to search all doctors.
            date: Day to search from, as YYYY-MM-DD. Leave empty for today. If that day is full, later days are returned.
            time_of_day: One of morning, afternoon or evening. Leave empty for any time.
        """
        state = context.userdata
        res = await self._call(state, self.clinic.availability(doctor_or_specialty, date, time_of_day))
        results = [
            {
                "doctor_id": r["doctor_id"],
                "doctor": r["doctor_name"],
                "specialty": r["specialty"],
                "fee_inr": r["fee_inr"],
                "date": r["date"],
                "day": r["day"],
                "times": [f"{sp} ({hm})" for sp, hm in zip(r["slots_spoken"], r["slots"])],
            }
            for r in res.get("results", [])[:4]
        ]
        return {"results": results, "note": res.get("note", "")}

    @function_tool()
    async def book_appointment(
        self,
        context: RunContext[CallState],
        doctor_id: str,
        date: str,
        time: str,
        patient_name: str,
        phone: str | None = None,
        reason: str | None = None,
    ) -> dict[str, Any]:
        """Book an appointment. Only call after the caller has confirmed the doctor, day, time and their name.

        Args:
            doctor_id: Doctor id, e.g. dr-ananya-rao.
            date: Appointment date as YYYY-MM-DD (from check_availability).
            time: Appointment time as HH:MM in 24 hour format (from check_availability).
            patient_name: Patient's full name.
            phone: Patient's 10 digit mobile number. Leave empty only if the caller agreed to use the number they are calling from.
            reason: Short reason for the visit, if the caller mentioned one.
        """
        state = context.userdata
        state.redactor.add(patient_name)
        res = await self._call(
            state,
            self.clinic.book(
                doctor_id=doctor_id, date=date, time=time, patient_name=patient_name,
                phone=self._phone(state, phone), reason=reason or "",
                channel="phone" if state.channel == "phone" else "web", call_id=state.call_id,
            ),
        )
        if state.recorder:
            state.recorder.record_action("booked", ref=res["ref"], doctor=res["doctor_id"], date=res["date"], time=res["time"])
        return {
            "status": "booked",
            "reference": res["ref"],
            "reference_spelled": " ".join(res["ref"]),
            "doctor": res["doctor_name"],
            "when": res["when"],
            "fee_inr": res["fee_inr"],
        }

    @function_tool()
    async def find_appointments(self, context: RunContext[CallState], phone: str | None = None) -> dict[str, Any]:
        """Look up the caller's upcoming appointments by the phone number used when booking.

        Args:
            phone: The 10 digit mobile number the appointment was booked with. Leave empty only if the caller agreed to use the number they are calling from.
        """
        state = context.userdata
        res = await self._call(state, self.clinic.find(self._phone(state, phone)))
        appts = [
            {
                "reference": a["ref"],
                "doctor": a["doctor_name"],
                "doctor_id": a["doctor_id"],
                "when": a["when"],
                "date": a["date"],
                "time": a["time"],
                "patient_first_name": a["patient_first_name"],
            }
            for a in res.get("appointments", [])
        ]
        for a in appts:
            state.redactor.add(a["patient_first_name"])
        if not appts:
            return {"appointments": [], "note": "No upcoming appointments for this number. Check the number with the caller."}
        return {"appointments": appts}

    @function_tool()
    async def reschedule_appointment(
        self,
        context: RunContext[CallState],
        reference: str,
        new_date: str,
        new_time: str,
        phone: str | None = None,
        new_doctor_id: str | None = None,
    ) -> dict[str, Any]:
        """Move an existing appointment to a new free slot. Call only after the caller confirmed the new time.

        Args:
            reference: Booking reference from find_appointments.
            new_date: New date as YYYY-MM-DD.
            new_time: New time as HH:MM in 24 hour format.
            phone: The phone number the appointment was booked with.
            new_doctor_id: Only if the caller wants a different doctor.
        """
        state = context.userdata
        res = await self._call(
            state,
            self.clinic.reschedule(
                reference, phone=self._phone(state, phone), new_date=new_date, new_time=new_time,
                new_doctor_id=new_doctor_id, call_id=state.call_id,
            ),
        )
        if state.recorder:
            state.recorder.record_action("rescheduled", ref=res["ref"], date=res["date"], time=res["time"])
        return {"status": "rescheduled", "reference": res["ref"], "doctor": res["doctor_name"], "when": res["when"]}

    @function_tool()
    async def cancel_appointment(
        self,
        context: RunContext[CallState],
        reference: str,
        phone: str | None = None,
        reason: str | None = None,
    ) -> dict[str, Any]:
        """Cancel an appointment. Call only after the caller clearly confirmed the cancellation.

        Args:
            reference: Booking reference from find_appointments.
            phone: The phone number the appointment was booked with.
            reason: Reason for cancelling, if given.
        """
        state = context.userdata
        res = await self._call(
            state,
            self.clinic.cancel(reference, phone=self._phone(state, phone), reason=reason or "", call_id=state.call_id),
        )
        if state.recorder:
            state.recorder.record_action("cancelled", ref=res["ref"])
        return {"status": "cancelled", "doctor": res["doctor_name"], "when": res["when"]}
