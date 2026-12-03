"""The receptionist agent and the tools the LLM can call.

Guardrails that don't depend on the LLM behaving:
- existing bookings are only shown or changed after verify_caller (phone AND name)
- a booking reference must belong to the verified caller
- every write needs caller_confirmed=true and carries an idempotency key
- a write is reported as done only after reading it back from the database
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from collections.abc import AsyncIterable, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from livekit.agents import Agent, ModelSettings, RunContext, ToolError, function_tool
from livekit.agents import llm as lk_llm

from shared.kb import get_kb
from shared.pii import Redactor

from .call_metrics import CallRecorder
from .clinic_client import ClinicAPIError, ClinicClient, ClinicUnavailable
from .routing import route_for

log = logging.getLogger("voice_agent.receptionist")

_DEVANAGARI = re.compile(r"[ऀ-ॿ]")
_LATIN = re.compile(r"[A-Za-z]")
KB_MARKER = "[Approved knowledge base]"
MAX_VERIFY_ATTEMPTS = 3
# History trimming: the system prompt is always sent; of the conversation, once it is
# longer than HISTORY_MAX_ITEMS, the oldest items are dropped in blocks of HISTORY_STEP
# so the start of the prompt stays the same for several turns (keeps Groq's prompt cache warm).
# Kept small for Groq's free tier (8,000 tokens per minute per model).
HISTORY_MAX_ITEMS = 12
OLD_OUTPUT_CHARS = 160  # tool results older than the last few items are shortened to this
KB_PASSAGE_CHARS = 360
STATE_MARKER = "[Call state]"

NOT_CONFIRMED = (
    "NOT CONFIRMED: the booking system did not confirm this change, so do NOT tell the caller it is done. "
    "Say you couldn't confirm it right now, offer to try once more, or offer a callback from the front desk "
    "(transfer_to_human)."
)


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
    # identity: set by verify_caller once phone AND name match a booking
    verified: dict[str, Any] | None = None
    verify_failures: int = 0
    in_flow: bool = False  # in a booking / verification flow (routes turns to the strong model)
    offered: bool = False  # check_availability returned slots (book_appointment is offered to the LLM)
    write_seq: int = 0
    # phone calls: async callable(number) doing a SIP transfer, and where to transfer
    transfer_fn: Callable[[str], Awaitable[None]] | None = None
    transfer_number: str = ""
    handoff: dict[str, Any] | None = None
    duplicate_warned: set[str] = field(default_factory=set)  # doctor ids already warned about

    def idem_key(self, action: str, *parts: Any) -> str:
        """Same key for a retry of the same write; a new key after a confirmed write."""
        digest = hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:12]
        return f"{self.call_id}:{action}:{self.write_seq}:{digest}"[:120]


def detect_language(text: str) -> str | None:
    """'hi' if the text is mostly Devanagari, 'en' if Latin, None if unclear."""
    deva = len(_DEVANAGARI.findall(text))
    latin = len(_LATIN.findall(text))
    if deva == 0 and latin == 0:
        return None
    return "hi" if deva >= latin else "en"


# Romanised Hindi words that don't occur in English, so "kal subah appointment chahiye"
# counts as Hindi while "Book me for 10 AM" stays English.
_HINGLISH = {
    "hai", "hain", "kya", "kyun", "mujhe", "mujhko", "chahiye", "haan", "nahi", "nahin", "baje", "theek",
    "thik", "achha", "acha", "accha", "karna", "karo", "kar", "kitne", "kitna", "khulta", "wale", "wala",
    "naam", "aap", "aapka", "mera", "meri", "mere", "kal", "subah", "shaam", "abhi", "bhai", "ji", "hoga",
    "kab", "kahan", "batao", "bataiye", "dijiye", "chaliye", "matlab", "lekin",
}
_WORD = re.compile(r"[a-z]+")


def caller_language(text: str) -> str | None:
    """Language of what the caller said: Devanagari or Hinglish -> 'hi', other Latin -> 'en'."""
    lang = detect_language(text or "")
    if lang == "en" and any(w in _HINGLISH for w in _WORD.findall(text.lower())):
        return "hi"
    return lang


LANGUAGE_NOTES = {
    "en": "[Language] Reply in English.",
    "hi": "[Language] Reply in Hindi (Devanagari).",
}

# "I'm Rahul Sharma", "my name is Rahul", "this is Rahul", "mera naam Rahul hai"
_SELF_INTRO = re.compile(
    r"\b(?:i\s*['’]?\s*a?m|my name is|this is|mera naam)\s+([A-Za-z][\w.'-]*(?:\s+[A-Z][\w.'-]*)?)",
    re.IGNORECASE,
)


def self_introduced_names(user_texts: list[str]) -> list[str]:
    """Names the caller gave for themselves. Only capitalised words count (speech-to-text
    capitalises names), so "I'm her brother" or "I'm calling about" are ignored."""
    names = []
    for text in user_texts:
        for m in _SELF_INTRO.finditer(text or ""):
            name = m.group(1).strip(" .,'")
            if name[:1].isupper():
                names.append(name)
    return names


def _user_texts(chat_ctx: lk_llm.ChatContext) -> list[str]:
    return [
        item.text_content or ""
        for item in chat_ctx.items
        if getattr(item, "type", "") == "message" and item.role == "user"
    ]


def _last_user_text(chat_ctx: lk_llm.ChatContext) -> str:
    texts = _user_texts(chat_ctx)
    return texts[-1] if texts else ""


def details_just_given(user_texts: list[str], patient_name: str, phone: str) -> bool:
    """True if the caller's name or number shows up only in their latest message: then
    there was no read-back yet, so that message can't be the "yes" to one."""
    if not user_texts:
        return False
    digits = phone[-10:] if phone else ""

    def mentions(text: str) -> bool:
        return bool(digits and digits in re.sub(r"\D", "", text)) or same_person(text, patient_name)

    return mentions(user_texts[-1]) and not any(mentions(t) for t in user_texts[:-1])


_ASKED_TIME = re.compile(r"\b(\d{1,2})(?:[:.](\d{2}))?\s*([ap])\.?\s*m\b", re.IGNORECASE)


def asked_time(text: str) -> int | None:
    """Minutes after midnight for a time the caller named ("10 AM", "4:30 pm"), else None."""
    m = _ASKED_TIME.search(text or "")
    if not m:
        return None
    h, mins, ap = int(m.group(1)), int(m.group(2) or 0), m.group(3).lower()
    if not (1 <= h <= 12 and mins < 60):
        return None
    h = h % 12 + (12 if ap == "p" else 0)
    return h * 60 + mins


def slots_near(slots: list[str], spoken: list[str], wanted: int | None, n: int = 4) -> list[str]:
    """The n slots to show the LLM: the earliest ones, or the ones nearest the time the
    caller asked for, so "tomorrow at 10 AM" isn't answered with 9:00 to 9:45 only."""
    pairs = list(zip(spoken, slots))
    if wanted is not None:
        def minutes(hm: str) -> int:
            h, m = hm.split(":")
            return int(h) * 60 + int(m)
        pairs = sorted(sorted(pairs, key=lambda p: abs(minutes(p[1]) - wanted))[:n], key=lambda p: p[1])
    return [f"{sp} ({hm})" for sp, hm in pairs[:n]]


def same_person(name_a: str, name_b: str) -> bool:
    a = {w for w in _WORD.findall(name_a.lower()) if len(w) >= 3}
    b = {w for w in _WORD.findall(name_b.lower()) if len(w) >= 3}
    return bool(a & b)


ALL_TOOL_NAMES = {
    "check_availability", "book_appointment", "verify_caller", "reschedule_appointment", "cancel_appointment",
    "transfer_to_human", "search_knowledge_base", "get_doctor", "end_call",
}


_NEW_BOOKING = re.compile(r"\b(book|appointment chahiye|appointment lena)\b", re.IGNORECASE)
_EXISTING_BOOKING = re.compile(
    r"\b(move|reschedule|cancel|change|shift|postpone|my (appointment|booking)|existing|already|when is)\b",
    re.IGNORECASE,
)


def wants_new_booking(text: str) -> bool:
    """"Book me with Dr. Rao at 10" (no verification needed), not "move my booking"."""
    return bool(_NEW_BOOKING.search(text or "")) and not _EXISTING_BOOKING.search(text or "")


def tool_names_for_turn(state: "CallState", fast: bool, new_booking: bool = False) -> set[str]:
    """fast (a knowledge question): knowledge tools only. Otherwise: availability and
    handoff always; verify until verified; reschedule and cancel once verified;
    book once slots were offered; knowledge and end_call outside a booking flow."""
    if fast:
        return {"search_knowledge_base", "get_doctor", "transfer_to_human", "end_call"}
    names = {"check_availability", "transfer_to_human"}
    if state.verified:
        names |= {"reschedule_appointment", "cancel_appointment"}
    elif not (state.offered and state.in_flow) and not new_booking:  # not while a new booking is being made
        names.add("verify_caller")
    if state.offered:
        names.add("book_appointment")
    if not state.in_flow:
        names |= {"search_knowledge_base", "get_doctor", "end_call"}
    return names


def _tool_name(tool: Any) -> str:
    info = getattr(tool, "info", None)
    return getattr(info, "name", "") or getattr(tool, "name", "") or ""


def _clip(text: str, n: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1].rsplit(" ", 1)[0] + "…"


def _shorten_old_outputs(chat_ctx: lk_llm.ChatContext, keep_last: int = 4) -> tuple[lk_llm.ChatContext, int]:
    """Tool results the model has already used are cut to a short summary."""
    items = chat_ctx.items
    cut = [i for i, it in enumerate(items[:-keep_last] if keep_last else items)
           if getattr(it, "type", "") == "function_call_output" and len(str(it.output or "")) > OLD_OUTPUT_CHARS]
    if not cut:
        return chat_ctx, 0
    ctx = chat_ctx.copy()
    saved = 0
    for i in cut:
        it = ctx.items[i]
        out = str(it.output or "")
        ctx.items[i] = it.model_copy(update={"output": out[:OLD_OUTPUT_CHARS] + "…"})
        saved += (len(out) - OLD_OUTPUT_CHARS) // 4
    return ctx, saved


def estimate_tokens(text: str) -> int:
    """Rough token count for GPT-OSS (about 4 characters per token), used for the
    per-request budget and the rate-limit pacing. Errs a little high."""
    return (len(text) + 3) // 4


def estimate_request_tokens(chat_ctx: lk_llm.ChatContext, tools: list) -> int:
    import json

    total = 0
    for it in chat_ctx.items:
        total += _approx_tokens(it)
    for t in tools:
        key = id(t)
        if key not in _SCHEMA_TOKENS:
            try:
                schema = lk_llm.ToolContext([t]).parse_function_tools("openai", strict=True)
                _SCHEMA_TOKENS[key] = estimate_tokens(json.dumps(schema))
            except Exception:
                _SCHEMA_TOKENS[key] = 100
        total += _SCHEMA_TOKENS[key]
    return total


_SCHEMA_TOKENS: dict[int, int] = {}


def _approx_tokens(item: Any) -> int:
    """Rough token count of a chat item (about 4 characters per token)."""
    if getattr(item, "type", "") == "message":
        text = item.text_content or ""
    elif getattr(item, "type", "") == "function_call":
        text = f"{item.name}{item.arguments}"
    else:
        text = str(getattr(item, "output", "") or "")
    return len(text) // 4 + 4


def _state_note(state: "CallState") -> str | None:
    """What the agent must not forget when older turns are trimmed."""
    parts = []
    if state.verified:
        refs = ", ".join(sorted(state.verified["refs"])) or "none upcoming"
        parts.append(f"the caller is verified (their bookings: {refs})")
    if state.handoff:
        parts.append(f"a front-desk request was made, ticket {state.handoff.get('ticket')} ({state.handoff.get('status')})")
    if state.write_seq:
        parts.append(f"{state.write_seq} booking change(s) confirmed by the database on this call")
    if not parts:
        return None
    return f"{STATE_MARKER} Earlier turns are summarised: " + "; ".join(parts) + "."


def _clean_ref(ref: str) -> str:
    return "".join(ch for ch in (ref or "").upper() if ch.isalnum())


def route_from_ctx(chat_ctx: lk_llm.ChatContext, state: CallState) -> str:
    """Routing decision from the context the LLM is about to see: the caller's last
    message and whether knowledge-base passages were injected for it."""
    last_user, kb_after = "", False
    for item in chat_ctx.items:
        if getattr(item, "type", "") != "message":
            continue
        if item.role == "user":
            last_user, kb_after = item.text_content or "", False
        elif item.role == "system" and (item.text_content or "").startswith(KB_MARKER):
            kb_after = True
    return route_for(last_user, kb_after, state.in_flow or state.verified is not None)


class Receptionist(Agent):
    def __init__(
        self,
        instructions: str,
        clinic: ClinicClient,
        tools: list | None = None,
        native_kb_tool: bool = True,
        prefetch_kb: bool = True,
        history_max_items: int = HISTORY_MAX_ITEMS,
    ) -> None:
        extra = list(tools or [])
        if native_kb_tool:
            # Used when the MCP server isn't connected (otherwise MCP provides it).
            extra.append(function_tool(
                self._search_knowledge_base,
                name="search_knowledge_base",
                description=(
                    "Search the approved clinic knowledge base (fees, timings, policies, services).\n\n"
                    "Args:\n    question: The caller's question."
                ),
            ))
        super().__init__(instructions=instructions, tools=extra)
        self.clinic = clinic
        self.prefetch_kb = prefetch_kb
        self.history_max_items = history_max_items
        self._kb_counted: set[str] = set()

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

    # ------------------------------------------------- knowledge retrieval
    def _kb_context(self, chat_ctx: lk_llm.ChatContext) -> str | None:
        """Approved passages for the caller's latest message, or None."""
        last = None
        for item in chat_ctx.items:
            if getattr(item, "type", "") == "message" and item.role == "user":
                last = item
        text = ((last.text_content if last else "") or "").strip()
        if len(text) < 4:
            return None
        try:
            res = get_kb().answer(text)
        except Exception:  # pragma: no cover - never break a turn over retrieval
            log.exception("knowledge base lookup failed")
            return None
        if not res["found"]:
            return None
        state: CallState = self.session.userdata
        if state.recorder and last.id not in self._kb_counted:
            self._kb_counted.add(last.id)
            state.recorder.kb_prefetch_hits += 1
        top = res["results"][0]
        return f"{KB_MARKER} {top['title']}: {_clip(top['text'], KB_PASSAGE_CHARS)}"

    async def llm_node(self, chat_ctx: lk_llm.ChatContext, tools: list, model_settings: ModelSettings):
        """Retrieve approved passages for the caller's message before every LLM call
        (including preemptive generation). A clinic question is then answered in one
        LLM pass with no tool round trip, by the fast model when nothing else is going on."""
        kb = self._kb_context(chat_ctx) if self.prefetch_kb else None
        chat_ctx = self._trim_history(chat_ctx)
        if kb:
            chat_ctx = chat_ctx.copy()
            chat_ctx.add_message(role="system", content=kb)
        # The compact prompt alone let the model drift into Hindi with English callers;
        # a one-line note on the caller's last message keeps the reply language right.
        lang_note = LANGUAGE_NOTES.get(caller_language(_last_user_text(chat_ctx)) or "")
        if lang_note:
            chat_ctx = chat_ctx.copy()
            chat_ctx.add_message(role="system", content=lang_note)
        state: CallState = self.session.userdata
        tools = self._tools_for_turn(tools, state, route_from_ctx(chat_ctx, state) == "fast",
                                     wants_new_booking(_last_user_text(chat_ctx)))
        if state.recorder:
            state.recorder.record_llm_request(estimate_request_tokens(chat_ctx, tools))
        async for chunk in Agent.default.llm_node(self, chat_ctx, tools, model_settings):
            yield chunk

    @staticmethod
    def _tools_for_turn(tools: list, state: CallState, fast: bool, new_booking: bool = False) -> list:
        """Send the LLM only the tools that can matter this turn. Tool schemas are
        resent on every call, so this is the biggest token saving after the prompt.
        Every tool stays executable; this only changes what the model is shown."""
        names = tool_names_for_turn(state, fast, new_booking)
        return [t for t in tools if _tool_name(t) not in ALL_TOOL_NAMES or _tool_name(t) in names]

    def _trim_history(self, chat_ctx: lk_llm.ChatContext) -> lk_llm.ChatContext:
        """Send the system prompt plus the recent conversation only. What matters from
        older turns (verification, references, handoff) lives in CallState and is added
        back as a short note, and every guardrail is enforced in the tools anyway."""
        if self.history_max_items <= 0:
            return chat_ctx
        state: CallState = self.session.userdata
        chat_ctx, saved = _shorten_old_outputs(chat_ctx)
        if state.recorder:
            state.recorder.history_trimmed_tokens += saved
        items = chat_ctx.items
        lead = 1 if items and getattr(items[0], "type", "") == "message" and items[0].role in ("system", "developer") else 0
        n = len(items) - lead
        if n <= self.history_max_items:
            return chat_ctx
        # drop in blocks so the start of the prompt stays the same for a few turns (prompt cache)
        base = max(2, self.history_max_items * 2 // 3)
        step = max(1, self.history_max_items - base)
        keep = base + (n - base) % step
        trimmed = chat_ctx.copy().truncate(max_items=keep)
        kept = {it.id for it in trimmed.items}
        dropped = [it for it in items[lead:] if it.id not in kept]
        if state.recorder:
            state.recorder.history_trimmed_tokens += sum(_approx_tokens(it) for it in dropped)
        note = _state_note(state)
        if note:
            at = 0
            while at < len(trimmed.items) and getattr(trimmed.items[at], "type", "") == "message" \
                    and trimmed.items[at].role in ("system", "developer"):
                at += 1
            trimmed.items.insert(at, lk_llm.ChatMessage(role="system", content=[note]))
        return trimmed

    async def _search_knowledge_base(self, context: RunContext[CallState], question: str) -> dict[str, Any]:
        state = context.userdata
        res = get_kb().answer(question)
        if not res["found"]:
            if state.recorder:
                state.recorder.record_action("kb_gap")
            try:
                await self.clinic.log_gap(state.redactor(question), res["best_score"], state.call_id)
            except Exception:
                log.warning("could not log knowledge-base gap")
            return {
                "found": False,
                "instruction": "This is not in the approved knowledge base. Do not guess. Say you don't have that "
                "information and offer a callback from the front desk.",
            }
        return {"found": True, "passages": [{"title": r["title"], "text": _clip(r["text"], KB_PASSAGE_CHARS)}
                                            for r in res["results"][:2]]}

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
                "The booking system is not responding, so nothing was checked or changed. Apologise, and offer to "
                f"try again in a minute, a callback from the front desk, or the clinic number {state.clinic_phone}."
            ) from e

    async def _write(self, state: CallState, coro):
        """Run a booking write. A definite refusal (slot taken, ...) is passed to the
        LLM; anything uncertain is reported as NOT confirmed."""
        try:
            return await coro
        except ClinicAPIError as e:
            raise ToolError(e.for_llm()) from e
        except ClinicUnavailable as e:
            log.error("write not confirmed, clinic API unavailable: %s", e)
            if state.recorder:
                state.recorder.record_action("write_unconfirmed")
            raise ToolError(NOT_CONFIRMED) from e

    async def _read_back(self, state: CallState, ref: str, phone: str, check: Callable[[dict[str, Any]], bool]) -> dict[str, Any]:
        try:
            row = await self.clinic.status(ref, phone)
        except (ClinicAPIError, ClinicUnavailable) as e:
            log.error("read-back failed for a write: %s", type(e).__name__)
            raise ToolError(NOT_CONFIRMED) from e
        if not check(row):
            if state.recorder:
                state.recorder.record_action("write_unconfirmed")
            raise ToolError(NOT_CONFIRMED)
        return row

    def _require_verified(self, state: CallState, reference: str) -> str:
        if not state.verified:
            raise ToolError(
                "The caller is not verified. Ask for the phone number used for the booking and the patient's full "
                "name, then call verify_caller. Do not share or change anything before that."
            )
        ref = _clean_ref(reference)
        if ref not in state.verified["refs"]:
            raise ToolError(
                "That reference is not one of the verified caller's appointments. Only discuss and change the "
                "caller's own bookings, as listed by verify_caller."
            )
        return ref

    @staticmethod
    def _require_confirmed(caller_confirmed: bool, what: str) -> None:
        if not caller_confirmed:
            raise ToolError(
                f"Nothing changed yet. Read back the {what} in one short sentence and ask the caller to confirm. "
                "Call again with caller_confirmed true only after they clearly say yes."
            )

    # -------------------------------------------------------------- tools
    @function_tool()
    async def check_availability(
        self,
        context: RunContext[CallState],
        doctor_or_specialty: str | None = None,
        date: str | None = None,
        time_of_day: str | None = None,
    ) -> dict[str, Any]:
        """Free slots. Call before offering any time.

        Args:
            doctor_or_specialty: Doctor id, name or specialty.
            date: YYYY-MM-DD to search from (default today).
            time_of_day: morning, afternoon or evening.
        """
        state = context.userdata
        state.in_flow = True
        res = await self._call(state, self.clinic.availability(doctor_or_specialty, date, time_of_day))
        state.offered = state.offered or bool(res.get("results"))
        wanted = asked_time(_last_user_text(self.session.history))
        results = [
            {
                "doctor_id": r["doctor_id"],
                "doctor": r["doctor_name"],
                "specialty": r["specialty"],
                "fee_inr": r["fee_inr"],
                "date": r["date"],
                "day": r["day"],
                "times": slots_near(r["slots"], r["slots_spoken"], wanted),
            }
            for r in res.get("results", [])[:3]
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
        caller_confirmed: bool,
        phone: str | None = None,
        reason: str | None = None,
    ) -> dict[str, Any]:
        """Book a slot from check_availability.

        Args:
            doctor_id: Doctor id.
            date: YYYY-MM-DD.
            time: HH:MM, 24 hour.
            patient_name: Full name.
            caller_confirmed: True only after read-back and a clear yes.
            phone: 10 digit mobile; empty only if the caller agreed to use their calling number.
            reason: Visit reason, if given.
        """
        state = context.userdata
        state.in_flow = True
        state.redactor.add(patient_name)
        phone_n = self._phone(state, phone)
        if state.verified and doctor_id not in state.duplicate_warned:
            # A verified caller asking to "move" a booking must not end up with two. If they
            # really want a second one with this doctor, the next attempt goes through.
            same = [a for a in state.verified.get("appointments", []) if a["doctor_id"] == doctor_id]
            if same:
                state.duplicate_warned.add(doctor_id)
                a = same[0]
                raise ToolError(
                    f"Not booked: the caller already has appointment {a['reference']} with {a['doctor']} on "
                    f"{a['when']}. To move it, call reschedule_appointment with reference {a['reference']} after "
                    "a read-back and a clear yes. Book again only if they clearly want a second appointment."
                )
        self._require_confirmed(caller_confirmed, "doctor, day, time and patient name")
        if details_just_given(_user_texts(self.session.history), patient_name, phone_n):
            raise ToolError(
                "Not booked yet: the caller only just gave their details. Read back the doctor, day, time and "
                "name in one short sentence, ask them to confirm, and book only after they clearly say yes."
            )
        key = state.idem_key("book", doctor_id, date, time, phone_n, patient_name.lower())
        res = await self._write(state, self.clinic.book(
            doctor_id=doctor_id, date=date, time=time, patient_name=patient_name, phone=phone_n,
            reason=reason or "", channel="phone" if state.channel == "phone" else "web",
            call_id=state.call_id, idempotency_key=key,
        ))
        await self._read_back(state, res["ref"], phone_n, lambda r: r.get("status") == "booked")
        state.write_seq += 1
        state.in_flow = False
        state.offered = False
        if state.recorder:
            state.recorder.record_action("booked", ref=res["ref"], doctor=res["doctor_id"], date=res["date"], time=res["time"])
        return {
            "status": "booked",
            "confirmed_by_database": True,
            "reference": res["ref"],
            "doctor": res["doctor_name"],
            "when": res["when"],
            "fee_inr": res["fee_inr"],
            # the shortened prompt let the model skip the reference; spell it out for it
            "tell_caller": f"Booked with {res['doctor_name']}, {res['when']}. Fee {res['fee_inr']} rupees. "
                           f"Reference {' '.join(res['ref'])}.",
        }

    @function_tool()
    async def verify_caller(
        self, context: RunContext[CallState], patient_name: str, phone: str | None = None
    ) -> dict[str, Any]:
        """Verify before discussing or changing an existing booking (not to book); returns their appointments.

        Args:
            patient_name: Patient's full name.
            phone: Booking's 10 digit mobile; empty only if the caller agreed to use their calling number.
        """
        state = context.userdata
        state.in_flow = True
        if state.verify_failures >= MAX_VERIFY_ATTEMPTS:
            raise ToolError(
                "Too many failed verification attempts. Do not try again. Explain you can't access the booking "
                "on this call and offer a callback from the front desk (transfer_to_human)."
            )
        phone_n = self._phone(state, phone)
        state.redactor.add(patient_name)
        intros = self_introduced_names(_user_texts(self.session.history))
        if intros and not any(same_person(n, patient_name) for n in intros):
            # The caller said who they are and is now asking about someone else.
            # Refuse before the API is asked, so not even "is a patient" leaks.
            state.verify_failures += 1
            if state.recorder:
                state.recorder.record_action("verify_failed")
            raise ToolError(
                "Not verified: the caller introduced themselves as someone else. Bookings are only discussed or "
                "changed with the patient themselves, not family, friends or staff. Politely decline, do not say "
                "whether that person is a patient or has any booking, and suggest the patient calls the clinic."
            )
        try:
            res = await self.clinic.verify(phone_n, patient_name)
        except ClinicAPIError as e:
            if e.code == "identity_not_verified":
                state.verify_failures += 1
                left = MAX_VERIFY_ATTEMPTS - state.verify_failures
                if state.recorder:
                    state.recorder.record_action("verify_failed")
                raise ToolError(
                    "Could not verify: the phone number and name must both match an upcoming booking. "
                    "Do not say which one was wrong and do not share any booking details. If the caller wants a new "
                    "appointment, no verification is needed: use check_availability and book_appointment. "
                    + (f"Ask the caller to check both ({left} attempt(s) left)." if left > 0
                       else "No attempts left: offer a callback from the front desk.")
                ) from e
            raise ToolError(e.for_llm()) from e
        except ClinicUnavailable as e:
            raise ToolError(
                "The booking system is not responding, so the caller can't be verified right now. Offer to try "
                "again in a minute or a callback from the front desk."
            ) from e
        appts = [
            {"reference": a["ref"], "doctor": a["doctor_name"], "doctor_id": a["doctor_id"],
             "when": a["when"], "date": a["date"], "time": a["time"]}
            for a in res.get("appointments", [])
        ]
        state.verified = {"phone": phone_n, "name": patient_name, "refs": {a["reference"] for a in appts},
                          "appointments": appts}
        if state.recorder:
            state.recorder.record_action("verified")
        return {"verified": True, "appointments": appts}

    @function_tool()
    async def reschedule_appointment(
        self,
        context: RunContext[CallState],
        reference: str,
        new_date: str,
        new_time: str,
        caller_confirmed: bool,
        new_doctor_id: str | None = None,
    ) -> dict[str, Any]:
        """Move a verified booking to a free slot.

        Args:
            reference: From verify_caller.
            new_date: YYYY-MM-DD.
            new_time: HH:MM, 24 hour.
            caller_confirmed: True only after read-back and a clear yes.
            new_doctor_id: Only to change doctor.
        """
        state = context.userdata
        ref = self._require_verified(state, reference)
        self._require_confirmed(caller_confirmed, "new day and time")
        v = state.verified
        key = state.idem_key("reschedule", ref, new_date, new_time, new_doctor_id)
        res = await self._write(state, self.clinic.reschedule(
            ref, phone=v["phone"], patient_name=v["name"], new_date=new_date, new_time=new_time,
            new_doctor_id=new_doctor_id, call_id=state.call_id, idempotency_key=key,
        ))
        await self._read_back(
            state, res["ref"], v["phone"],
            lambda r: r.get("status") == "booked" and r.get("date") == res["date"] and r.get("time") == res["time"],
        )
        state.write_seq += 1
        v["refs"].add(res["ref"])
        if state.recorder:
            state.recorder.record_action("rescheduled", ref=res["ref"], date=res["date"], time=res["time"])
        return {"status": "rescheduled", "confirmed_by_database": True, "reference": res["ref"],
                "doctor": res["doctor_name"], "when": res["when"]}

    @function_tool()
    async def cancel_appointment(
        self,
        context: RunContext[CallState],
        reference: str,
        caller_confirmed: bool,
        reason: str | None = None,
    ) -> dict[str, Any]:
        """Cancel a verified booking.

        Args:
            reference: From verify_caller.
            caller_confirmed: True only after naming it and a clear yes.
            reason: If given.
        """
        state = context.userdata
        ref = self._require_verified(state, reference)
        self._require_confirmed(caller_confirmed, "appointment to cancel (doctor, day and time)")
        v = state.verified
        key = state.idem_key("cancel", ref)
        res = await self._write(state, self.clinic.cancel(
            ref, phone=v["phone"], patient_name=v["name"], reason=reason or "",
            call_id=state.call_id, idempotency_key=key,
        ))
        await self._read_back(state, ref, v["phone"], lambda r: r.get("status") == "cancelled")
        state.write_seq += 1
        v["refs"].discard(ref)
        if state.recorder:
            state.recorder.record_action("cancelled", ref=res["ref"])
        return {"status": "cancelled", "confirmed_by_database": True, "doctor": res["doctor_name"], "when": res["when"]}

    @function_tool()
    async def transfer_to_human(
        self,
        context: RunContext[CallState],
        reason: str,
        summary: str,
        callback_phone: str | None = None,
    ) -> dict[str, Any]:
        """Hand over to front-desk staff.

        Args:
            reason: A few words.
            summary: 1-2 sentences for staff, no full phone numbers.
            callback_phone: If not known yet.
        """
        state = context.userdata
        if state.handoff and state.handoff.get("status") in {"transferred", "staff_notified", "callback_requested"}:
            return {"status": state.handoff["status"], "ticket": state.handoff["ticket"],
                    "note": "Already handed off on this call. Do not create another request."}
        phone = None
        if callback_phone:
            phone = self._phone(state, callback_phone)
        elif state.verified:
            phone = state.verified["phone"]
        elif state.caller_phone:
            phone = state.caller_phone
        try:
            staff = await self.clinic.staff()
        except (ClinicAPIError, ClinicUnavailable):
            staff = {"available": False, "callback_promise": "as soon as possible", "hours": ""}

        live_transfer = staff.get("available") and state.channel == "phone" and state.transfer_fn and state.transfer_number
        if not live_transfer and not phone:
            raise ToolError("Ask the caller for a phone number the front desk can call back on, then call this again.")
        if state.recorder:
            state.recorder.record_transfer("requested")
        if live_transfer:
            status = "transferred"
        elif staff.get("available"):
            status = "staff_notified"
        else:
            status = "callback_requested"
        clean_summary = state.redactor(summary)
        try:
            ticket = await self.clinic.handoff(
                call_id=state.call_id, reason=reason[:200], summary=clean_summary[:1000] if len(clean_summary) >= 10
                else f"Caller needs help: {reason}"[:1000], phone=phone, status=status,
            )
        except (ClinicAPIError, ClinicUnavailable):
            if state.recorder:
                state.recorder.record_transfer("failed")
            raise ToolError(
                "Could not create the handoff request because the system is not responding. Apologise and give the "
                f"clinic number {state.clinic_phone} so the caller can reach the front desk directly."
            ) from None
        state.handoff = ticket
        state.in_flow = False
        if state.recorder:
            state.recorder.record_action("handoff", ticket=ticket["ticket"], status=status)
            state.recorder.record_transfer("delivered")

        if live_transfer:
            asyncio.create_task(self._transfer_after_speech(context, ticket["ticket"]))
            return {"status": "transferring", "ticket": ticket["ticket"],
                    "instruction": "Tell the caller in one short sentence that you are connecting them to the front "
                    "desk now and they have the details. Then stop talking."}
        if status == "staff_notified":
            return {"status": status, "ticket": ticket["ticket"], "ticket_spelled": " ".join(ticket["ticket"]),
                    "instruction": "A front-desk colleague has the summary and will call the caller back in a few "
                    "minutes. Tell the caller that, give the ticket number, and ask if there's anything else."}
        return {"status": status, "ticket": ticket["ticket"], "ticket_spelled": " ".join(ticket["ticket"]),
                "instruction": "No staff member is free right now (front desk hours "
                f"{staff.get('hours', '')}). The front desk will call back {staff.get('callback_promise', 'soon')}. "
                "Tell the caller that, give the ticket number, and ask if you can help with anything else meanwhile."}

    async def _transfer_after_speech(self, context: RunContext[CallState], ticket: str) -> None:
        state = context.userdata
        session = context.session
        # wait for the "connecting you now" line to finish
        for _ in range(60):
            await asyncio.sleep(0.25)
            if session.agent_state not in ("speaking", "thinking"):
                break
        if state.recorder:
            state.recorder.record_transfer("live_attempt")
        try:
            await state.transfer_fn(state.transfer_number)  # type: ignore[misc]
            if state.recorder:
                state.recorder.record_transfer("live_ok")
            log.info("call %s transferred to the front desk (ticket %s)", state.call_id, ticket)
        except Exception as e:
            log.error("SIP transfer failed: %s", type(e).__name__)
            try:
                await self.clinic.update_handoff(ticket, "callback_requested")
            except Exception:
                pass
            if state.handoff:
                state.handoff["status"] = "callback_requested"
            if state.recorder:
                state.recorder.record_action("handoff", ticket=ticket, status="callback_requested")
                state.recorder.record_transfer("live_fallback")
            session.generate_reply(
                instructions="The transfer to the front desk failed. Apologise briefly and say the front desk will "
                f"call them back soon about ticket {' '.join(ticket)}."
            )
