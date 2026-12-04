"""Speech-to-text check: does Deepgram hear clinic words, doctor names and phone numbers?

The simulator works on text, so it can't catch mishearing. This script makes real audio
for clinic phrases with Cartesia (the agent's own voice, English and Hindi), sends it to
Deepgram with the agent's STT settings, and checks the key words came back. Costs a
fraction of a cent. Keys come from .env and are never printed.

    python scripts/stt_check.py              # the agent's settings
    python scripts/stt_check.py --compare    # also without keyterms, to see what they add
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402

from shared.config import get_settings  # noqa: E402
from voice_agent.providers import CLINIC_KEYTERMS  # noqa: E402

DEFAULT_VOICE = "f786b574-daa5-4673-aa0c-cbe3e8534c02"  # Cartesia plugin default

# (language of the voice, what the caller says, words that must be heard)
PHRASES = [
    ("en", "Hello, I'd like to book an appointment with Doctor Mehta tomorrow morning.", ["mehta", "appointment"]),
    ("en", "Mehta.", ["mehta"]),
    ("en", "My number is 98765 43210.", ["9876543210"]),
    ("en", "Can I see the dermatologist, Doctor Ananya Rao, on Friday?", ["dermatologist", "ananya", "rao"]),
    ("en", "Please reschedule my appointment with Doctor Kavita Iyer.", ["reschedule", "kavita", "iyer"]),
    ("en", "What are Doctor Rohan Kapoor's fees?", ["rohan", "kapoor"]),
    ("en", "I need a pediatrician for my son.", ["pediatrician"]),
    ("hi", "मुझे डॉक्टर मेहता से appointment चाहिए।", ["मेहता|mehta"]),
    ("hi", "मेरा नंबर 98765 43210 है।", ["9876543210"]),
    ("hi", "क्या डॉक्टर सना क़ुरैशी कल उपलब्ध हैं?", ["सना|sana", "क़ुरैशी|कुरैशी|qureshi"]),
]


def synth(c: httpx.Client, s, lang: str, text: str) -> bytes:
    voice = (s.cartesia_voice_hi if lang == "hi" and s.cartesia_voice_hi else s.cartesia_voice) or DEFAULT_VOICE
    r = c.post(
        "https://api.cartesia.ai/tts/bytes",
        headers={"X-API-Key": s.cartesia_api_key, "Cartesia-Version": "2025-04-16"},
        json={
            "model_id": s.cartesia_model, "transcript": text, "language": lang,
            "voice": {"mode": "id", "id": voice},
            "output_format": {"container": "wav", "encoding": "pcm_s16le", "sample_rate": 16000},
        },
    )
    r.raise_for_status()
    return r.content


def transcribe(c: httpx.Client, s, audio: bytes, keyterms: bool) -> str:
    params: list[tuple[str, str]] = [
        ("model", s.stt_model), ("language", s.stt_language), ("smart_format", "true"), ("punctuate", "true"),
    ]
    if keyterms:
        params += [("keyterm", k) for k in CLINIC_KEYTERMS]
    r = c.post(
        "https://api.deepgram.com/v1/listen", params=params, content=audio,
        headers={"Authorization": f"Token {s.deepgram_api_key}", "Content-Type": "audio/wav"},
    )
    if r.status_code >= 400:
        return f"<HTTP {r.status_code}: {r.text[:120]}>"
    return r.json()["results"]["channels"][0]["alternatives"][0]["transcript"]


def heard(transcript: str, words: list[str]) -> bool:
    t = transcript.lower()
    digits = re.sub(r"\D", "", t)
    return all(any(alt in t or (alt.isdigit() and alt in digits) for alt in w.split("|")) for w in words)


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--compare", action="store_true", help="also run without keyterms")
    args = ap.parse_args()
    s = get_settings()
    if not (s.cartesia_api_key and s.deepgram_api_key):
        print("Needs CARTESIA_API_KEY and DEEPGRAM_API_KEY in .env")
        return 2
    runs = [("keyterms", True)] + ([("no keyterms", False)] if args.compare else [])
    print(f"Deepgram {s.stt_model}, language={s.stt_language}, {len(CLINIC_KEYTERMS)} keyterms\n")
    score = {name: 0 for name, _ in runs}
    with httpx.Client(timeout=60) as c:
        for lang, text, words in PHRASES:
            audio = synth(c, s, lang, text)
            print(f"[{lang}] said:  {text}")
            for name, kt in runs:
                got = transcribe(c, s, audio, kt)
                ok = heard(got, words)
                score[name] += ok
                print(f"     {'OK  ' if ok else 'MISS'} {name:>11}: {got}")
            print()
    for name, n in score.items():
        print(f"{name}: {n}/{len(PHRASES)} phrases heard correctly")
    return 0 if score[runs[0][0]] == len(PHRASES) else 1


if __name__ == "__main__":
    sys.exit(main())
