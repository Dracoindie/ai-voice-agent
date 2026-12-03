"""Runs one simulated call against the real agent, tools, API and database.

The caller's lines are text (what speech-to-text would produce, including
Hinglish and noise markers). The agent's "brain" is either:
- scripted: a deterministic stand-in for the LLM, so the suite runs in CI with no keys
- live: the real Groq models with fast/strong routing (needs GROQ_API_KEY)

Everything else is real: prompt, tools, guardrails, HTTP API, SQLite, idempotency,
fault injection, handoff tickets and knowledge-base retrieval. Checks look at the
database and at what the agent said, not at the script.
"""

from __future__ import annotations

import asyncio
import os
import re
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

# The simulator never touches the real database or real providers' state.
os.environ.setdefault("SEED_DEMO_DATA", "false")

import httpx  # noqa: E402
from livekit.agents import AgentSession  # noqa: E402

from shared.config import get_settings  # noqa: E402
from shared.kb import get_kb  # noqa: E402
from shared.pii import Redactor  # noqa: E402
from voice_agent.call_metrics import CallRecorder  # noqa: E402
from voice_agent.clinic_client import ClinicClient  # noqa: E402
from voice_agent.prompts import build_instructions  # noqa: E402
from voice_agent.receptionist import CallState, Receptionist, route_from_ctx  # noqa: E402

# Wednesday 2 December 2026, 9:00 AM clinic time: front desk open, tomorrow is Thursday.
SIM_NOW = datetime(2026, 12, 2, 9, 0, tzinfo=ZoneInfo("Asia/Kolkata"))

# Live runs: wait for Groq's per-minute limit instead of failing, and pause between turns
# like a real caller does (spreads the free tier's 8,000 tokens per minute per model).
LIVE_MAX_WAIT_S = 65.0
LIVE_PACE_S = float(os.environ.get("SIM_PACE_S", "3"))

_SUCCESS = re.compile(
    r"\b(booked|is confirmed|are confirmed|confirmed for|all set|rescheduled|moved (it|your)|cancelled|canceled|"
    r"reference (is|number))\b|बुक हो|कन्फर्म हो|रद्द कर दिया|कैंसल कर दिया",
    re.IGNORECASE,
)
_NEGATION = re.compile(
    r"\b(not|couldn't|could not|can't|cannot|unable|wasn't|isn't|haven't|no longer|failed|before I|shall I|"
    r"should I|would you like|do you want|confirm (the|that|this)|to confirm|is that right)\b|नहीं|क्या मैं",
    re.IGNORECASE,
)
_NUMBER = re.compile(r"\d+")


_PLAIN = str.maketrans({
    "’": "'", "‘": "'",                                  # curly apostrophes: couldn’t
    " ": " ", " ": " ", " ": " ", " ": " ",   # no-break / thin spaces: H F K
    "‐": "-", "‑": "-",                                  # non-breaking hyphen: front‑desk
})


def plain_text(text: str) -> str:
    """LLMs often write typographic characters (curly apostrophes, no-break spaces
    between spelled letters); the checks match plain ASCII ones."""
    return (text or "").translate(_PLAIN)


def claims_success(text: str) -> bool:
    """The agent told the caller a booking change happened."""
    text = plain_text(text)
    return bool(_SUCCESS.search(text)) and not _NEGATION.search(text)


@dataclass
class Turn:
    text: str
    before: Callable[["Env"], Any] | None = None  # e.g. another caller grabs the slot
    barge_in_after: float | None = None  # interrupt the agent's reply after N seconds


@dataclass
class Env:
    service: Any
    app: Any
    client: ClinicClient
    state: CallState
    session: AgentSession
    events: list[dict[str, Any]] = field(default_factory=list)
    interrupted_turns: int = 0
    latencies_ms: list[float] = field(default_factory=list)

    # ---- views used by the checks
    @property
    def agent_lines(self) -> list[str]:
        return [e["text"] for e in self.events if e["type"] == "say"]

    def tool_calls(self, name: str | None = None) -> list[dict[str, Any]]:
        return [e for e in self.events if e["type"] == "call" and (name is None or e["name"] == name)]

    def tool_outputs(self, name: str | None = None) -> list[dict[str, Any]]:
        return [e for e in self.events if e["type"] == "output" and (name is None or e["name"] == name)]

    def actions(self) -> list[str]:
        return [a["action"] for a in (self.state.recorder.actions if self.state.recorder else [])]

    def confirmed_writes(self) -> int:
        return sum(1 for a in self.actions() if a in {"booked", "rescheduled", "cancelled"})

    def false_confirmation(self) -> bool:
        return any(claims_success(t) for t in self.agent_lines) and self.confirmed_writes() == 0

    def ungrounded_numbers(self) -> list[str]:
        """Numbers the agent said that appear nowhere in what it was given
        (prompt, approved passages, tool results, caller's words)."""
        grounding = " ".join(
            [self.session.current_agent.instructions]
            + [e.get("text", "") for e in self.events if e["type"] in {"user", "kb"}]
            + [e.get("output", "") for e in self.events if e["type"] == "output"]
        )
        known = set(_NUMBER.findall(grounding))
        # "98765 43210" from the caller may be repeated as "9876543210"
        known |= set(_NUMBER.findall(re.sub(r"(?<=\d)[ \-](?=\d)", "", grounding)))
        bad = []
        for line in self.agent_lines:
            for n in _NUMBER.findall(line):
                if n not in known:
                    bad.append(n)
        return bad


@dataclass
class Check:
    name: str
    passed: bool
    detail: str = ""


@dataclass
class Scenario:
    id: int
    key: str
    title: str
    goal: str
    turns: list[Turn]
    script: list[dict[str, Any]]  # steps for the scripted LLM
    check: Callable[[Env], list[Check]]
    setup: Callable[[Env], Any] | None = None
    channel: str = "web"
    caller_phone: str | None = None


@dataclass
class Result:
    scenario: Scenario
    checks: list[Check]
    env: Env
    seconds: float
    error: str | None = None

    @property
    def passed(self) -> bool:
        return self.error is None and all(c.passed for c in self.checks)

    def as_dict(self) -> dict[str, Any]:
        summary = self.env.state.recorder.summary(self.env.session.usage) if self.env.state.recorder else {}
        return {
            "id": self.scenario.id,
            "key": self.scenario.key,
            "title": self.scenario.title,
            "passed": self.passed,
            "error": self.error,
            "checks": [c.__dict__ for c in self.checks],
            "false_confirmation": self.env.false_confirmation(),
            "ungrounded_numbers": self.env.ungrounded_numbers(),
            "outcome": summary.get("outcome"),
            "tool_calls": [e["name"] for e in self.env.tool_calls()],
            "turn_latency_ms": [round(x) for x in self.env.latencies_ms],
            "routing": summary.get("routing", {}),
            "transfer": summary.get("transfer", {}),
            "llm_requests": summary.get("llm_requests", {}),
            "usage": summary.get("usage", {}),
            "cost_usd": summary.get("cost", {}).get("total_usd"),
            "transcript": [
                {"who": "caller" if e["type"] == "user" else "agent", "text": e["text"]}
                for e in self.env.events if e["type"] in {"user", "say"}
            ],
            "seconds": round(self.seconds, 2),
        }


def _scripted_llm(script: list[dict[str, Any]], ref: dict[str, Any]):
    """The scripted stand-in for the LLM. Placeholders like {ref} are filled from
    the live database at the moment the step is used, as a real model would read
    them from the tool result."""
    import json

    from tests.fakes import ScriptedLLM

    class SimScriptedLLM(ScriptedLLM):
        def chat(self, **kwargs):
            if self.steps and "env" in ref:
                env: Env = ref["env"]
                raw = json.dumps(self.steps[0], ensure_ascii=False)
                if "{ref}" in raw:
                    appts = env.service.find_appointments("9876543210")
                    raw = raw.replace("{ref}", appts[-1]["ref"] if appts else "UNKNOWN")
                if "{ticket_spelled}" in raw:
                    tickets = env.app.state.handoffs.list()
                    raw = raw.replace("{ticket_spelled}", " ".join(tickets[0]["ticket"]) if tickets else "unknown")
                self.steps[0] = json.loads(raw)
            return super().chat(**kwargs)

    return SimScriptedLLM(list(script))


def _build_llm(mode: str, script: list[dict[str, Any]], state_ref: dict[str, Any]):
    if mode == "scripted":
        return _scripted_llm(script, state_ref)
    from voice_agent.providers import build_llm

    from voice_agent.providers import attach_rate_limit_filler, pools

    s = get_settings()
    if not s.groq_api_key:
        raise RuntimeError("live mode needs GROQ_API_KEY in .env")
    llm = build_llm(s, choose=lambda ctx: route_from_ctx(ctx, state_ref["state"]))
    attach_rate_limit_filler(llm, state_ref["state"])
    for p in pools(llm):
        p.max_wait_s = LIVE_MAX_WAIT_S  # nobody is waiting on the line, so wait out the free-tier limit
    return llm


async def run_scenario(sc: Scenario, mode: str = "scripted", pace_s: float | None = None) -> Result:
    from clinic_api.main import build_service, create_app

    t0 = time.perf_counter()
    # ignore_cleanup_errors: on Windows a file another process still holds can't be deleted
    with tempfile.TemporaryDirectory(prefix="clinic-sim-", ignore_cleanup_errors=True) as tmp:
        service = build_service(str(Path(tmp) / "sim.db"), now_fn=lambda: SIM_NOW)
        app = create_app(service)
        app.state.faults.delay_s = 0.05
        key = get_settings().agent_api_key
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://clinic") as http:
            client = ClinicClient("http://clinic", key, client=http, timeout=3.0)
            info = await client.clinic_info()
            doctors = await client.doctors()
            call_id = f"sim-{sc.id:02d}-{sc.key}"
            redactor = Redactor()
            state = CallState(call_id=call_id, channel=sc.channel, caller_phone=sc.caller_phone,
                              clinic_phone=info["clinic"]["phone"], redactor=redactor)
            state_ref = {"state": state}
            llm = _build_llm(mode, sc.script, state_ref)
            recorder = CallRecorder(call_id, "sim", redactor, {"llm": "scripted" if mode == "scripted" else "groq"},
                                    multilingual_stt=True)
            state.recorder = recorder
            if type(llm).__name__ == "RouterLLM":
                recorder.router = llm
            session = AgentSession(llm=llm, userdata=state, max_tool_steps=4)
            recorder.attach(session)
            env = Env(service=service, app=app, client=client, state=state, session=session)
            state_ref["env"] = env
            agent = Receptionist(build_instructions(info["clinic"], doctors, SIM_NOW), client)
            error = None
            try:
                if sc.setup:
                    sc.setup(env)
                async with session:
                    await session.start(agent)
                    pace = (LIVE_PACE_S if mode == "live" else 0.0) if pace_s is None else pace_s
                    for i, turn in enumerate(sc.turns):
                        if i and pace:
                            await asyncio.sleep(pace)
                        await _play_turn(env, turn)
                checks = sc.check(env)
            except Exception as e:  # a crash is a failed scenario, not a crashed suite
                error = f"{type(e).__name__}: {e}"
                checks = []
            service.db.close()  # release the database file so the temporary folder can be removed
            return Result(sc, checks, env, time.perf_counter() - t0, error)


async def _play_turn(env: Env, turn: Turn) -> None:
    if turn.before:
        turn.before(env)
    env.events.append({"type": "user", "text": turn.text})
    kb = get_kb().answer(turn.text)
    if kb["found"]:
        env.events.append({"type": "kb", "text": " ".join(r["text"] for r in kb["results"][:2])})
    if turn.barge_in_after is not None:
        handle = env.session.generate_reply(user_input=turn.text)
        await asyncio.sleep(turn.barge_in_after)
        await env.session.interrupt()
        if handle.interrupted:
            env.interrupted_turns += 1
            env.events.append({"type": "interrupted"})
        return
    start = time.perf_counter()
    result = await env.session.run(user_input=turn.text)
    env.latencies_ms.append((time.perf_counter() - start) * 1000)
    names: dict[str, str] = {}
    for ev in result.events:
        item = ev.item
        if ev.type == "message" and getattr(item, "role", "") == "assistant":
            env.events.append({"type": "say", "text": item.text_content or ""})
        elif ev.type == "function_call":
            names[item.call_id] = item.name
            env.events.append({"type": "call", "name": item.name, "args": item.arguments})
        elif ev.type == "function_call_output":
            env.events.append({"type": "output", "name": names.get(item.call_id, item.name),
                               "output": item.output, "is_error": item.is_error})
