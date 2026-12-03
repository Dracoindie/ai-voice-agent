"""Sample data so a fresh dashboard doesn't show zeros: a few patients, bookings
made by voice, sample calls with plausible latency and cost, handoff tickets and
unanswered questions for the Improve page.

Everything here is marked as sample: call ids start with "sample-", call summaries
carry "sample": true, and the dashboard shows a "Sample data" badge. The README
results and scripts/perf_report.py ignore it; they only use measured calls.

    python -m clinic_api.sample_data           # add sample data (if there are no calls yet)
    python -m clinic_api.sample_data --reset   # remove all sample data
The dashboard also has a "Clear sample data" button.
"""

from __future__ import annotations

import json
import random
import sys
from datetime import datetime, timedelta, timezone
from typing import Any

from .service import ClinicError, ClinicService

PREFIX = "sample-"

# (name, phone, doctor, reason, language, channel)
PATIENTS = [
    ("Priya Nair", "9845012345", "dr-ananya-rao", "fever for two days", "en", "web"),
    ("Arjun Patel", "9820098765", "dr-arjun-singh", "skin allergy", "en", "phone"),
    ("Sneha Kulkarni", "9890011223", "dr-kavita-iyer", "follow-up visit", "hi", "web"),
    ("Vikram Reddy", "9848022334", "dr-vikram-mehta", "chest discomfort check-up", "en", "phone"),
    ("Fatima Sheikh", "9819033445", "dr-ananya-rao", "cough and cold", "hi", "phone"),
    ("Rohan Gupta", "9811044556", "dr-arjun-singh", "acne", "en", "web"),
    ("Kavya Menon", "9895055667", "dr-kavita-iyer", "knee pain", "en", "web"),
    ("Deepak Verma", "9830066778", "dr-vikram-mehta", "blood pressure review", "hi", "phone"),
]

GAPS = ["do you do MRI scans", "is there parking near the clinic", "can I get a covid test",
        "do you have a pharmacy inside", "is there parking for two wheelers"]

HANDOFFS = [
    ("billing dispute", "Caller says she was charged twice for a consultation last week and wants a refund.",
     "callback_requested"),
    ("asked for a human", "Caller wants to speak to the front desk about a home visit for an elderly parent.",
     "transferred"),
    ("medical question", "Caller asked whether to stop a blood pressure medicine before a test. Needs a doctor.",
     "resolved"),
]


def has_calls(service: ClinicService) -> bool:
    return service.db.connect().execute("SELECT COUNT(*) FROM calls").fetchone()[0] > 0


def _turns(rng: random.Random, n: int) -> list[dict[str, Any]]:
    turns = []
    for i in range(n):
        eou = rng.randint(260, 520)
        stt = rng.randint(90, 220)
        ttft = rng.randint(240, 620)
        ttfb = rng.randint(150, 330)
        turns.append({"turn": i + 1, "e2e_ms": eou + ttft + ttfb + rng.randint(40, 160), "stt_ms": stt,
                      "eou_ms": eou, "llm_ttft_ms": ttft, "tts_ttfb_ms": ttfb, "interrupted": False,
                      "llm_model": rng.choice(["openai/gpt-oss-120b", "openai/gpt-oss-20b"])})
    return turns


def _summary(rng: random.Random, i: int, outcome: str, language: str, channel: str, started: datetime,
             transcript: list[dict[str, Any]], transfer: dict[str, int] | None = None) -> dict[str, Any]:
    n = rng.randint(4, 9)
    turns = _turns(rng, n)
    e2e = [t["e2e_ms"] for t in turns]
    duration = round(n * rng.uniform(11, 17), 1)
    tokens_in = n * rng.randint(1150, 1450)
    cached = int(tokens_in * rng.uniform(0.35, 0.6))
    tokens_out = n * rng.randint(45, 80)
    chars = n * rng.randint(70, 120)
    stt = duration / 60 * 0.0092
    llm = (tokens_in - cached * 0.5) / 1e6 * 0.30 + tokens_out / 1e6 * 0.65
    tts = chars / 1000 * 0.038
    total = stt + llm + tts
    s = sorted(e2e)
    return {
        "sample": True,
        "channel": channel,
        "started_at": started.isoformat(timespec="seconds"),
        "ended_at": (started + timedelta(seconds=duration)).isoformat(timespec="seconds"),
        "duration_s": duration,
        "language": language,
        "outcome": outcome,
        "turn_count": n,
        "tool_calls": rng.randint(1, 4) if outcome not in {"answered"} else rng.randint(0, 1),
        "errors": 0,
        "interruptions": rng.randint(0, 2),
        "latency": {
            "e2e_ms_avg": round(sum(e2e) / n), "e2e_ms_p50": s[n // 2], "e2e_ms_p95": s[-1], "e2e_ms_all": e2e,
            "llm_ttft_ms_avg": round(sum(t["llm_ttft_ms"] for t in turns) / n),
            "tts_ttfb_ms_avg": round(sum(t["tts_ttfb_ms"] for t in turns) / n),
            "eou_ms_avg": round(sum(t["eou_ms"] for t in turns) / n),
            "stt_ms_avg": round(sum(t["stt_ms"] for t in turns) / n),
        },
        "usage": {"stt_audio_s": duration, "llm_input_tokens": tokens_in, "llm_cached_tokens": cached,
                  "llm_output_tokens": tokens_out, "tts_characters": chars, "tts_audio_s": round(chars / 14, 1),
                  "llm_history_trimmed_tokens": rng.choice([0, 0, 180, 420]),
                  "llm_cached_ratio": round(cached / tokens_in, 3)},
        "cost": {"stt_usd": round(stt, 6), "llm_usd": round(llm, 6), "tts_usd": round(tts, 6), "transport_usd": 0.0,
                 "total_usd": round(total, 6), "per_minute_usd": round(total / (duration / 60), 6),
                 "savings": {"llm_cache_usd": round(cached / 1e6 * 0.30 * 0.5, 6), "history_trim_usd": 0.0}},
        "models": {"stt": "deepgram/nova-3:multi", "llm": "groq/openai/gpt-oss-120b",
                   "llm_fast": "groq/openai/gpt-oss-20b", "tts": "cartesia"},
        "routing": {"fast": rng.randint(1, 3), "strong": n - 1},
        "kb_prefetch_hits": rng.randint(0, 2),
        "transfer": transfer or {"requested": 0, "delivered": 0, "failed": 0, "live_attempts": 0, "live_ok": 0,
                                 "live_fallbacks": 0},
        "llm_requests": {"count": n + 1, "est_tokens_avg": tokens_in // n, "est_tokens_max": tokens_in // n + 260,
                         "rate_limit_waits": 0},
        "actions": [],
        "turn_metrics": turns,
        "transcript": transcript,
    }


def _transcript(name_lang: str, outcome: str, doctor: str, reason: str) -> list[dict[str, Any]]:
    if name_lang == "hi":
        opening = "नमस्ते, मुझे डॉक्टर से मिलना है।"
        reply = "ज़रूर। किस दिन आना चाहेंगे?"
    else:
        opening = f"Hi, I'd like to see a doctor about {reason}."
        reply = f"Sure. {doctor} has openings tomorrow morning. Would 10:30 AM work?"
    lines = [("assistant", "Hi, thanks for calling Sunrise Clinic. This is Asha. How can I help you today?"),
             ("user", opening), ("assistant", reply), ("user", "Yes, that works. My name is [NAME], number [PHONE].")]
    end = {
        "booked": "Thanks. You're booked. I'll spell your reference now.",
        "rescheduled": "Done, your appointment is moved and confirmed.",
        "cancelled": "Your appointment is cancelled. Would you like to book another time?",
        "answered": "We're open Monday to Saturday, 9 AM to 8 PM.",
        "handoff": "I've passed this to the front desk with a summary; they'll call you back soon.",
    }[outcome]
    lines.append(("assistant", end))
    return [{"role": r, "text": t, "t": i * 6.0} for i, (r, t) in enumerate(lines)]


def seed(service: ClinicService, handoffs: Any = None, gaps: Any = None, seed_value: int = 7) -> int:
    """Add sample data unless calls already exist. Returns the number of sample calls."""
    if has_calls(service):
        return 0
    rng = random.Random(seed_value)
    now = datetime.now(timezone.utc)
    doctors = {d["id"]: d["name"] for d in service.list_doctors()}
    outcomes = ["booked", "booked", "answered", "rescheduled", "booked", "cancelled", "answered", "booked"]
    n_calls = 0
    for i, (name, phone, doctor, reason, lang, channel) in enumerate(PATIENTS):
        call_id = f"{PREFIX}{i + 1:02d}"
        outcome = outcomes[i % len(outcomes)]
        started = now - timedelta(hours=6 + i * 7, minutes=rng.randint(0, 50))
        try:
            if outcome in {"booked", "rescheduled", "cancelled"}:
                avail = service.availability(doctor, (service.today() + timedelta(days=1 + i % 4)).isoformat(), days=10)
                if avail["results"]:
                    first = avail["results"][0]
                    appt = service.book(doctor, first["date"], first["slots"][i % len(first["slots"])], name, phone,
                                        reason, channel="phone" if channel == "phone" else "web", call_id=call_id)
                    if outcome == "rescheduled":
                        later = service.availability(doctor, (service.today() + timedelta(days=5)).isoformat(), days=10)
                        if later["results"]:
                            r = later["results"][0]
                            service.reschedule(appt["ref"], phone, r["date"], r["slots"][0], call_id=call_id,
                                               patient_name=name)
                    elif outcome == "cancelled":
                        service.cancel(appt["ref"], phone, "plans changed", call_id=call_id, patient_name=name)
        except ClinicError:
            pass
        summary = _summary(rng, i, outcome, lang, channel, started, _transcript(lang, outcome, doctors.get(doctor, ""), reason))
        service.start_call(call_id, channel, lang)
        service.finish_call(call_id, summary)
        n_calls += 1

    # calls handed to staff: one live transfer, one fallback to a callback, one callback
    transfers = [
        {"requested": 1, "delivered": 1, "failed": 0, "live_attempts": 0, "live_ok": 0, "live_fallbacks": 0},
        {"requested": 1, "delivered": 1, "failed": 0, "live_attempts": 1, "live_ok": 1, "live_fallbacks": 0},
        {"requested": 1, "delivered": 1, "failed": 0, "live_attempts": 1, "live_ok": 0, "live_fallbacks": 1},
    ]
    for j, ((reason, text, status), transfer) in enumerate(zip(HANDOFFS, transfers)):
        call_id = f"{PREFIX}h{j + 1}"
        started = now - timedelta(hours=3 + j * 9)
        summary = _summary(rng, 20 + j, "handoff", "en", "phone" if j else "web", started,
                           _transcript("en", "handoff", "", reason), transfer)
        service.start_call(call_id, summary["channel"], "en")
        service.finish_call(call_id, summary)
        n_calls += 1
        if handoffs is not None:
            t = handoffs.create(call_id, reason, text, PATIENTS[j][1], "callback_requested" if status == "resolved" else status)
            if status == "resolved":
                handoffs.update_status(t["ticket"], "resolved")
    if gaps is not None:
        for k, q in enumerate(GAPS):
            gaps.log(q, 1.0, f"{PREFIX}g{k}")
    return n_calls


def reset(service: ClinicService) -> dict[str, int]:
    """Remove every sample row (calls, their bookings and events, tickets, gaps)."""
    like = PREFIX + "%"
    conn = service.db.connect()
    out: dict[str, int] = {}
    with service.db.write_lock:
        ids = [r[0] for r in conn.execute("SELECT id FROM appointments WHERE call_id LIKE ?", (like,)).fetchall()]
        if ids:
            marks = ",".join("?" * len(ids))
            conn.execute(f"DELETE FROM appointment_events WHERE appointment_id IN ({marks})", ids)
            conn.execute(f"DELETE FROM appointments WHERE id IN ({marks})", ids)
        out["appointments"] = len(ids)
        for table in ("calls", "handoffs", "kb_gaps"):
            col = "id" if table == "calls" else "call_id"
            out[table] = conn.execute(f"DELETE FROM {table} WHERE {col} LIKE ?", (like,)).rowcount
        conn.execute("DELETE FROM appointment_events WHERE call_id LIKE ?", (like,))
    return out


def is_sample(call: dict[str, Any]) -> bool:
    return bool(call.get("sample")) or str(call.get("id") or call.get("call_id") or "").startswith(PREFIX)


def main() -> int:
    from clinic_api.main import build_service
    from clinic_api.ops import Handoffs, KBGaps, Settings

    service = build_service()
    if "--reset" in sys.argv:
        print("removed:", json.dumps(reset(service)))
        return 0
    n = seed(service, Handoffs(service, Settings(service)), KBGaps(service))
    print(f"added {n} sample calls" if n else "calls already exist; nothing added (use --reset first)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
