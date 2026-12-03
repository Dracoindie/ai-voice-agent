"""Performance and cost report: cost per successfully resolved call, turn latency,
where the money and the milliseconds go, and the simulator results.

    python scripts/perf_report.py            # writes docs/performance-report.md

It reads the calls stored by the agent (data/clinic.db), so make a few test calls
first. With no calls yet, the report still shows the cost model and the
simulator results.
"""

from __future__ import annotations

import json
import re
import sqlite3
import statistics
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from shared import pricing  # noqa: E402
from shared.config import get_settings  # noqa: E402

RESOLVED = {"booked", "rescheduled", "cancelled", "answered"}
_CLAIM = re.compile(r"\b(booked|is confirmed|rescheduled|cancelled|reference (is|number))\b|बुक हो", re.IGNORECASE)
_NEG = re.compile(r"\b(not|couldn't|could not|can't|unable|shall I|should I|would you like|to confirm)\b|नहीं", re.IGNORECASE)


def pct(values: list[float], p: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    return s[min(len(s) - 1, max(0, round(p / 100 * (len(s) - 1))))]


def fmt_ms(v) -> str:
    return f"{v:.0f} ms" if isinstance(v, (int, float)) else "n/a"


def fmt_usd(v, digits: int = 4) -> str:
    return f"${v:.{digits}f}" if isinstance(v, (int, float)) else "n/a"


def load_calls(db_path: str) -> list[dict]:
    if not Path(db_path).exists():
        return []
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute("SELECT call_id, outcome, summary FROM calls WHERE status = 'completed'").fetchall()
    except sqlite3.OperationalError:
        conn.close()
        return []
    calls = []
    for r in rows:
        s = json.loads(r["summary"] or "{}")
        s["call_id"], s["outcome"] = r["call_id"], r["outcome"]
        calls.append(s)
    conn.close()
    return calls


def false_confirmations(call: dict) -> bool:
    writes = [a for a in call.get("actions", []) if a.get("action") in {"booked", "rescheduled", "cancelled"}]
    claims = [t for t in call.get("transcript", []) if t.get("role") == "assistant"
              and _CLAIM.search(t.get("text", "")) and not _NEG.search(t.get("text", ""))]
    return bool(claims) and not writes


def cost_model() -> list[str]:
    """Expected cost of a typical 2 minute booking call, from the price table."""
    minutes, llm_calls, tokens_in, tokens_out, tts_chars = 2.0, 8, 3200, 60, 700
    fast_share = 3 / 8  # small talk and knowledge-base answers go to the 8B model
    stt = minutes * pricing.price("deepgram_stt_multi_per_min")
    strong_in, strong_out = pricing.price("groq_llama-3.3-70b-versatile_in"), pricing.price("groq_llama-3.3-70b-versatile_out")
    fast_in, fast_out = pricing.price("groq_llama-3.1-8b-instant_in"), pricing.price("groq_llama-3.1-8b-instant_out")
    llm_strong_only = llm_calls * (tokens_in * strong_in + tokens_out * strong_out) / 1e6
    llm_routed = llm_calls * ((1 - fast_share) * (tokens_in * strong_in + tokens_out * strong_out)
                              + fast_share * (tokens_in * fast_in + tokens_out * fast_out)) / 1e6
    tts = tts_chars / 1000 * pricing.price("cartesia_tts_per_1k_chars")
    transport = minutes * pricing.price("livekit_per_min")
    total = stt + llm_routed + tts + transport
    rows = [
        ("Speech to text (Deepgram Nova-3, multilingual, 2 min)", stt),
        (f"LLM, routed ({llm_calls} calls x ~{tokens_in} input tokens, {fast_share:.0%} on the 8B model)", llm_routed),
        (f"Text to speech (Cartesia Sonic, ~{tts_chars} characters)", tts),
        ("LiveKit transport (free tier)", transport),
    ]
    lines = [
        "| Component | Cost | Share |",
        "|---|---|---|",
        *[f"| {name} | {fmt_usd(v)} | {v / total:.0%} |" for name, v in rows],
        f"| **Total per resolved booking call** | **{fmt_usd(total)}** | |",
        "",
        f"Without routing (every call on the 70B model) the LLM line would be {fmt_usd(llm_strong_only)}, "
        f"so routing saves {fmt_usd(llm_strong_only - llm_routed)} per call "
        f"({(llm_strong_only - llm_routed) / (total + llm_strong_only - llm_routed):.0%} of the call). "
        "Text to speech is the biggest line, which is why replies are kept to one or two sentences and "
        "the token limit per reply is 300.",
    ]
    return lines


def main() -> int:
    s = get_settings()
    calls = load_calls(s.database_path)
    resolved = [c for c in calls if c.get("outcome") in RESOLVED]
    escalated = [c for c in calls if c.get("outcome") == "handoff"]
    e2e = [v for c in calls for v in c.get("latency", {}).get("e2e_ms_all", []) if v]
    total_cost = sum(c.get("cost", {}).get("total_usd", 0) or 0 for c in calls)

    def avg_component(key: str) -> float | None:
        vals = [t.get(key) for c in calls for t in c.get("turn_metrics", []) if t.get(key) is not None]
        return statistics.mean(vals) if vals else None

    def cost_component(key: str) -> float:
        return sum(c.get("cost", {}).get(key, 0) or 0 for c in calls)

    routing: dict[str, int] = {}
    for c in calls:
        for k, v in (c.get("routing") or {}).items():
            routing[k] = routing.get(k, 0) + (v or 0)
    false_conf = [c["call_id"] for c in calls if false_confirmations(c)]

    out = [
        "# Performance and cost report",
        "",
        f"Generated {datetime.now().strftime('%d %b %Y, %H:%M')} by `python scripts/perf_report.py`.",
        "",
        "## Headline: cost per successfully resolved call",
        "",
    ]
    if calls:
        p95 = pct(e2e, 95)
        out += [
            "| Metric | Result | Target |",
            "|---|---|---|",
            f"| Calls | {len(calls)} ({len(resolved)} resolved, {len(escalated)} handed to staff) | |",
            f"| **Cost per resolved call** | **{fmt_usd(total_cost / len(resolved)) if resolved else 'n/a'}** | lowest |",
            f"| Task completion | {len(resolved) / len(calls):.0%} | ≥ 85% |",
            f"| Turn latency p50 / p95 | {fmt_ms(pct(e2e, 50))} / {fmt_ms(p95)} | p95 ≤ 2000 ms |",
            f"| False booking confirmations | {len(false_conf)} | 0 |",
            f"| LLM calls fast / strong | {routing.get('fast', 0)} / {routing.get('strong', 0)} | |",
            "",
            "Where the time goes (average per turn, caller stops speaking to agent starts speaking):",
            "",
            "| Stage | Average |",
            "|---|---|",
            f"| End of turn detection | {fmt_ms(avg_component('eou_ms'))} |",
            f"| Speech to text finalisation | {fmt_ms(avg_component('stt_ms'))} |",
            f"| LLM time to first token | {fmt_ms(avg_component('llm_ttft_ms'))} |",
            f"| TTS time to first audio | {fmt_ms(avg_component('tts_ttfb_ms'))} |",
            f"| **End to end** | **{fmt_ms(statistics.mean(e2e) if e2e else None)}** |",
            "",
            "Where the money goes (all calls):",
            "",
            "| Component | Total |",
            "|---|---|",
            f"| Speech to text | {fmt_usd(cost_component('stt_usd'))} |",
            f"| LLM | {fmt_usd(cost_component('llm_usd'))} |",
            f"| Text to speech | {fmt_usd(cost_component('tts_usd'))} |",
            f"| Transport | {fmt_usd(cost_component('transport_usd'))} |",
            f"| **Total** | **{fmt_usd(total_cost)}** |",
            "",
        ]
    else:
        out += ["No completed calls in the database yet. Make a few calls from the web page, then run this again. "
                "Meanwhile, the cost model below shows the expected numbers.", ""]

    out += ["## Cost model (typical 2 minute booking call)", "", *cost_model(), ""]

    for mode in ("live", "scripted"):
        f = ROOT / "data" / f"simulation-{mode}.json"
        if f.exists():
            sim = json.loads(f.read_text(encoding="utf-8"))["summary"]
            out += [
                f"## Simulated caller suite ({mode})",
                "",
                f"{sim['passed']} / {sim['scenarios']} scenarios passed, task completion "
                f"{sim['task_completion_rate']:.0%}, {sim['false_confirmations']} false confirmations, "
                f"{len(sim['ungrounded_numbers'])} answers with ungrounded numbers. "
                f"Details: [simulation-report{'-live' if mode == 'live' else ''}.md](simulation-report{'-live' if mode == 'live' else ''}.md).",
                "",
            ]
    out += [
        "## How the numbers are measured",
        "",
        "- Latency comes from LiveKit's per-message metrics on every turn (end-of-turn delay, transcription delay, "
        "LLM time to first token, TTS time to first byte, end-to-end).",
        "- Usage (audio seconds, tokens, characters) comes from the session usage collector and is priced with "
        "`shared/pricing.py` (override any price with a `PRICE_*` variable). Free tiers make the real bill $0; these "
        "are list prices.",
        "- A call is resolved when it ends with a confirmed booking, reschedule or cancellation, or the caller's "
        "questions were answered. Handoffs to staff are counted separately.",
        "- A false confirmation is an agent line claiming a booking change in a call with no confirmed write.",
    ]
    path = ROOT / "docs" / "performance-report.md"
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"wrote {path.relative_to(ROOT)} ({len(calls)} calls)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
