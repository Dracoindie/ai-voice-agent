"""Performance and cost report: cost per successfully resolved call, turn latency,
where the money and the milliseconds go, and the simulator results.

    python scripts/perf_report.py            # writes docs/performance-report.md
                                             # and the "Results vs targets" table in README.md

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

README_START = "<!-- results:start -->"
README_END = "<!-- results:end -->"
PENDING = "_pending: make test calls, then run `python scripts/perf_report.py`_"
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


def fmt_usd(v, digits: int = 2) -> str:
    """Costs are computed in US dollars (provider list prices) and shown in rupees (USD_TO_INR)."""
    if not isinstance(v, (int, float)):
        return "n/a"
    inr = v * get_settings().usd_to_inr
    if 0 < abs(inr) < 0.01:
        digits = max(digits, 3)
    return f"₹{inr:,.{digits}f}"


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
        if s.get("sample") or str(r["call_id"]).startswith("sample-"):
            continue  # sample data for the dashboard, never a measured result
        s["call_id"], s["outcome"] = r["call_id"], r["outcome"]
        calls.append(s)
    conn.close()
    return calls


def false_confirmations(call: dict) -> bool:
    writes = [a for a in call.get("actions", []) if a.get("action") in {"booked", "rescheduled", "cancelled"}]
    claims = [t for t in call.get("transcript", []) if t.get("role") == "assistant"
              and _CLAIM.search(t.get("text", "")) and not _NEG.search(t.get("text", ""))]
    return bool(claims) and not writes


def kb_refusals() -> tuple[int, int]:
    """Out-of-scope questions the approved knowledge base correctly has no answer for."""
    from shared.kb import get_kb

    cases = json.loads((ROOT / "tests" / "regressions" / "out_of_scope.json").read_text(encoding="utf-8"))
    kb = get_kb()
    return sum(1 for c in cases if not kb.answer(c["query"])["found"]), len(cases)


def transfer_totals(calls: list[dict]) -> dict[str, int]:
    t: dict[str, int] = {}
    for c in calls:
        for k, v in (c.get("transfer") or {}).items():
            if isinstance(v, int) and not isinstance(v, bool):
                t[k] = t.get(k, 0) + v
    return t


def rate(n: int, d: int) -> str:
    return f"{n / d:.0%} ({n} / {d})" if d else "n/a"


def load_sim(mode: str) -> dict | None:
    f = ROOT / "data" / f"simulation-{mode}.json"
    return json.loads(f.read_text(encoding="utf-8"))["summary"] if f.exists() else None


def results_table(calls: list[dict], sim: dict | None, model_cost: float) -> list[str]:
    """The README's "Results vs targets" table. Live columns come from real calls in the
    database; until there are some they say what to do."""
    resolved = [c for c in calls if c.get("outcome") in RESOLVED]
    e2e = [v for c in calls for v in c.get("latency", {}).get("e2e_ms_all", []) if v]
    t = transfer_totals(calls)
    refused, oos = kb_refusals()
    total_cost = sum(c.get("cost", {}).get("total_usd", 0) or 0 for c in calls)
    live = bool(calls)

    def sim_val(fn) -> str:
        try:
            return fn(sim) if sim else "run `python -m simulator`"
        except (KeyError, TypeError, ZeroDivisionError):
            return "n/a"

    p95 = pct(e2e, 95)
    rows = [
        ("Task completion (main scenarios)", "≥ 85%",
         sim_val(lambda s: rate(s["passed"], s["scenarios"])),
         rate(len(resolved), len(calls)) if live else PENDING,
         "[simulation-report.md](docs/simulation-report.md)"),
        ("False booking confirmations", "0",
         sim_val(lambda s: str(s["false_confirmations"])),
         str(sum(1 for c in calls if false_confirmations(c))) if live else PENDING,
         "[simulator checks](simulator/scenarios.py), [demo_failure.py](scripts/demo_failure.py)"),
        ("Unsupported hallucinations (questions outside the KB)", "≤ 2%",
         (f"{100 - 100 * refused / oos:.0f}% ({refused} / {oos} out-of-scope questions refused)" if oos else "n/a")
         + sim_val(lambda s: f", {len(s['ungrounded_numbers'])} ungrounded answers"),
         "checked offline: real calls have no answer key",
         "[tests/test_kb.py](tests/test_kb.py), [out_of_scope.json](tests/regressions/out_of_scope.json)"),
        ("P95 turn latency (end of turn to first audio)", "≤ 2.0 s",
         "needs audio: measured on real calls",
         (f"{p95 / 1000:.2f} s over {len(e2e)} turns" if p95 is not None else "no turns measured") if live else PENDING,
         "[performance-report.md](docs/performance-report.md)"),
        ("Transfer success (valid attempts with a summary)", "≥ 98%",
         sim_val(lambda s: rate(s["transfers"]["delivered"], s["transfers"]["requested"])),
         (rate(t.get("delivered", 0), t.get("requested", 0)) if t.get("requested") else "no handoffs yet") if live else PENDING,
         "[test_agent.py](tests/test_agent.py) handoff tests, dashboard **Transfers** tile"),
        ("Cost per successfully resolved call", "lowest",
         f"{fmt_usd(model_cost)} (cost model)",
         (fmt_usd(total_cost / len(resolved)) if resolved else "no resolved calls yet") if live else PENDING,
         "[performance-report.md](docs/performance-report.md)"),
    ]
    stamp = datetime.now().strftime("%d %b %Y, %H:%M")
    return [
        README_START,
        "| Target | Goal | Simulated calls (CI) | Live calls | Evidence |",
        "|---|---|---|---|---|",
        *[f"| {a} | {b} | {c} | {d} | {e} |" for a, b, c, d, e in rows],
        "",
        f"_Live column from {len(calls)} completed call(s) in the local database, updated {stamp} by "
        "`python scripts/perf_report.py`._",
        README_END,
    ]


def update_readme(table: list[str]) -> bool:
    path = ROOT / "README.md"
    text = path.read_text(encoding="utf-8")
    start, end = text.find(README_START), text.find(README_END)
    if start < 0 or end < start:
        return False
    new = text[:start] + "\n".join(table) + text[end + len(README_END):]
    path.write_text(new, encoding="utf-8", newline="\n")
    return True


def _cost_model() -> tuple[list[str], float]:
    """Expected cost of a typical 2 minute booking call, from the price table."""
    minutes, llm_calls, tokens_in, tokens_out, tts_chars = 2.0, 8, 3200, 60, 700
    fast_share = 3 / 8  # small talk and knowledge-base answers go to the 20B model
    stt = minutes * pricing.price("deepgram_stt_multi_per_min")
    strong_in, strong_out = pricing.price("groq_openai/gpt-oss-120b_in"), pricing.price("groq_openai/gpt-oss-120b_out")
    fast_in, fast_out = pricing.price("groq_openai/gpt-oss-20b_in"), pricing.price("groq_openai/gpt-oss-20b_out")
    llm_strong_only = llm_calls * (tokens_in * strong_in + tokens_out * strong_out) / 1e6
    llm_routed = llm_calls * ((1 - fast_share) * (tokens_in * strong_in + tokens_out * strong_out)
                              + fast_share * (tokens_in * fast_in + tokens_out * fast_out)) / 1e6
    tts = tts_chars / 1000 * pricing.price("cartesia_tts_per_1k_chars")
    transport = minutes * pricing.price("livekit_per_min")
    total = stt + llm_routed + tts + transport
    rows = [
        ("Speech to text (Deepgram Nova-3, multilingual, 2 min)", stt),
        (f"LLM, routed ({llm_calls} calls x ~{tokens_in} input tokens, {fast_share:.0%} on the 20B model)", llm_routed),
        (f"Text to speech (Cartesia Sonic, ~{tts_chars} characters)", tts),
        ("LiveKit transport (free tier)", transport),
    ]
    lines = [
        "| Component | Cost | Share |",
        "|---|---|---|",
        *[f"| {name} | {fmt_usd(v)} | {v / total:.0%} |" for name, v in rows],
        f"| **Total per resolved booking call** | **{fmt_usd(total)}** | |",
        "",
        f"Without routing (every call on the 120B model) the LLM line would be {fmt_usd(llm_strong_only)}, "
        f"so routing saves {fmt_usd(llm_strong_only - llm_routed)} per call "
        f"({(llm_strong_only - llm_routed) / (total + llm_strong_only - llm_routed):.0%} of the call). "
        "Text to speech is the biggest line, which is why replies are kept to one or two sentences. "
        "Groq bills cached prompt tokens at half price; the system prompt is the same on every turn and history "
        "is trimmed in blocks, so most of each prompt can be served from the cache (not counted above).",
    ]
    return lines, total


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
    t = transfer_totals(calls)
    usage_tot: dict[str, float] = {}
    savings: dict[str, float] = {}
    for c in calls:
        for k, v in (c.get("usage") or {}).items():
            if isinstance(v, (int, float)) and k != "llm_cached_ratio":
                usage_tot[k] = usage_tot.get(k, 0) + v
        for k, v in ((c.get("cost") or {}).get("savings") or {}).items():
            savings[k] = savings.get(k, 0.0) + (v or 0)
    tokens_in = usage_tot.get("llm_input_tokens", 0)
    cached = usage_tot.get("llm_cached_tokens", 0)
    cached_share = f" ({cached / tokens_in:.0%} of input)" if tokens_in else ""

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
            f"| Transfer success (handoffs delivered with a summary) | "
            f"{rate(t.get('delivered', 0), t.get('requested', 0))} | ≥ 98% |",
            f"| Live SIP transfers connected / fell back to callback | "
            f"{t.get('live_ok', 0)} / {t.get('live_fallbacks', 0)} of {t.get('live_attempts', 0)} | |",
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
            "LLM token savings (all calls):",
            "",
            "| Lever | Tokens | Saved |",
            "|---|---|---|",
            f"| Groq prompt cache (cached input tokens, billed at half price) | {int(cached)}{cached_share} | "
            f"{fmt_usd(savings.get('llm_cache_usd', 0.0), 3)} |",
            f"| History trimming (older turns not resent, estimate) | {int(usage_tot.get('llm_history_trimmed_tokens', 0))} | "
            f"{fmt_usd(savings.get('history_trim_usd', 0.0), 3)} |",
            "",
        ]
    else:
        out += ["No completed calls in the database yet. Make a few calls from the web page, then run this again. "
                "Meanwhile, the cost model below shows the expected numbers.", ""]

    model_lines, model_total = _cost_model()
    out += ["## Cost model (typical 2 minute booking call)", "", *model_lines, ""]

    for mode in ("live", "scripted"):
        sim = load_sim(mode)
        if sim:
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
        "`shared/pricing.py` (override any price with a `PRICE_*` variable). Free tiers make the real bill ₹0; these "
        f"are list prices in US dollars, shown in rupees at ₹{get_settings().usd_to_inr:g} per dollar "
        "(set `USD_TO_INR`).",
        "- Sample calls seeded for the dashboard (`SEED_SAMPLE_DATA`) are left out of every number here.",
        "- A call is resolved when it ends with a confirmed booking, reschedule or cancellation, or the caller's "
        "questions were answered. Handoffs to staff are counted separately.",
        "- A false confirmation is an agent line claiming a booking change in a call with no confirmed write.",
    ]
    out += [
        "- Transfer success counts every handoff request: it succeeds when the caller reached staff or got a "
        "callback ticket with the call summary (a live transfer that fails and falls back to a callback still "
        "counts as delivered; the live transfer rate is shown separately).",
    ]
    path = ROOT / "docs" / "performance-report.md"
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"wrote {path.relative_to(ROOT)} ({len(calls)} calls)")
    if update_readme(results_table(calls, load_sim("scripted") or load_sim("live"), model_total)):
        print("updated the Results vs targets table in README.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
