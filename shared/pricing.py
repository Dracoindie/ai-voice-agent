"""Per-unit prices used to estimate the cost of each call (USD).

Public pay-as-you-go list prices, checked late 2025. They are estimates for the
dashboard, not an invoice: free tiers make a hackathon demo cost $0. Override any
value with an env var, e.g. PRICE_DEEPGRAM_STT_PER_MIN=0.0077.
"""

from __future__ import annotations

import os

_DEFAULTS: dict[str, float] = {
    # Deepgram Nova-3 streaming; multilingual ("multi") is billed a bit higher
    "deepgram_stt_per_min": 0.0077,
    "deepgram_stt_multi_per_min": 0.0092,
    # Groq, per 1M tokens
    "groq_openai/gpt-oss-120b_in": 0.33,
    "groq_openai/gpt-oss-120b_out": 0.71,
    "groq_openai/gpt-oss-20b_in": 0.17,
    "groq_openai/gpt-oss-20b_out": 0.36,
    "groq_llama-3.3-70b-versatile_in": 0.59,
    "groq_llama-3.3-70b-versatile_out": 0.79,
    "groq_llama-3.1-8b-instant_in": 0.05,
    "groq_llama-3.1-8b-instant_out": 0.08,
    "groq_default_in": 0.33,
    "groq_default_out": 0.71,
    # TTS, per 1K characters
    "cartesia_tts_per_1k_chars": 0.038,
    "elevenlabs_tts_per_1k_chars": 0.05,
    "deepgram_tts_per_1k_chars": 0.03,
    # LiveKit Cloud agent session minutes (free tier covers a hackathon)
    "livekit_per_min": 0.0,
}


def price(key: str) -> float:
    env = "PRICE_" + key.upper().replace("-", "_").replace(".", "_")
    try:
        return float(os.environ[env])
    except (KeyError, ValueError):
        return _DEFAULTS.get(key, 0.0)


def llm_cost(provider: str, model: str, input_tokens: int, output_tokens: int) -> float:
    m = model.split("/")[-1] if model.startswith("groq/") else model
    pin = price(f"groq_{m}_in") or price("groq_default_in")
    pout = price(f"groq_{m}_out") or price("groq_default_out")
    return input_tokens / 1e6 * pin + output_tokens / 1e6 * pout


def stt_cost(provider: str, model: str, audio_seconds: float, multilingual: bool) -> float:
    rate = price("deepgram_stt_multi_per_min" if multilingual else "deepgram_stt_per_min")
    return audio_seconds / 60 * rate


def tts_cost(provider: str, characters: int) -> float:
    p = (provider or "").lower()
    if "eleven" in p:
        rate = price("elevenlabs_tts_per_1k_chars")
    elif "deepgram" in p:
        rate = price("deepgram_tts_per_1k_chars")
    else:
        rate = price("cartesia_tts_per_1k_chars")
    return characters / 1000 * rate
