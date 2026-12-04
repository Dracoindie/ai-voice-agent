"""Builds the speech-to-text, LLM and text-to-speech stack from .env, with
automatic fallbacks so one provider hiccup doesn't drop the call."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from livekit.agents import llm as lk_llm
from livekit.agents import stt as lk_stt
from livekit.agents import tts as lk_tts

from shared.config import Settings

log = logging.getLogger("voice_agent.providers")

# Keyterms boost recognition of words Deepgram might otherwise mishear. Callers
# usually say only the surname ("Doctor Mehta"), so surnames are listed on their
# own too, plus the Devanagari spelling for Hindi callers. scripts/stt_check.py
# measures the effect (with vs. without).
_DOCTORS = [
    ("Ananya Rao", "राव"), ("Vikram Mehta", "मेहता"), ("Priya Nair", "नायर"),
    ("Arjun Singh", "सिंह"), ("Kavita Iyer", "अय्यर"), ("Rohan Kapoor", "कपूर"),
    ("Sana Qureshi", "क़ुरैशी"),
]
CLINIC_KEYTERMS = [
    "Sunrise Clinic", "appointment", "reschedule", "cancel", "callback",
    "cardiologist", "dermatologist", "pediatrician", "gynecologist", "orthopedic", "ENT",
    "general physician",
    *[name for full, _ in _DOCTORS for name in (full, full.split()[-1])],
    *[hi for _, hi in _DOCTORS],
]


@dataclass
class VoiceTTS:
    """One TTS engine plus how to switch it between English and Hindi."""

    provider: str
    engine: lk_tts.TTS
    voices: dict[str, str] = field(default_factory=dict)  # language -> voice id
    supports_hindi: bool = True

    def set_language(self, language: str) -> None:
        voice = self.voices.get(language)
        try:
            if self.provider == "cartesia":
                kwargs: dict[str, Any] = {"language": language}
                if voice:
                    kwargs["voice"] = voice
                self.engine.update_options(**kwargs)  # type: ignore[attr-defined]
            elif self.provider == "elevenlabs":
                kwargs = {"language": language}
                if voice:
                    kwargs["voice_id"] = voice
                self.engine.update_options(**kwargs)  # type: ignore[attr-defined]
        except Exception:  # never let a voice switch break the call
            log.exception("could not switch %s TTS to %s", self.provider, language)


@dataclass
class VoiceStack:
    stt: lk_stt.STT
    llm: lk_llm.LLM
    tts: lk_tts.TTS
    tts_engines: list[VoiceTTS]
    models: dict[str, str]

    def set_language(self, language: str) -> None:
        for t in self.tts_engines:
            t.set_language(language)


def build_stt(s: Settings) -> lk_stt.STT:
    from livekit.plugins import deepgram

    return deepgram.STT(
        model=s.stt_model,
        language=s.stt_language,  # "multi" = English + Hindi code-switching
        api_key=s.deepgram_api_key,
        interim_results=True,
        smart_format=True,
        punctuate=True,
        filler_words=s.stt_language.startswith("en"),  # "uh/um" detection is English-only
        endpointing_ms=25,
        # Nova-3 accepts keyterms with language="multi" too (checked with
        # scripts/stt_check.py: doctor names 4/10 -> 8/10 heard correctly).
        **({"keyterm": CLINIC_KEYTERMS} if s.stt_model.startswith("nova-3") else {}),
    )


_LEDGER = None


def shared_ledger(s: Settings):
    """One token ledger per worker process: Groq's limits are per account and model."""
    global _LEDGER
    from .ratelimit import TokenLedger

    if _LEDGER is None:
        _LEDGER = TokenLedger(tpm_limit=s.groq_tpm_limit)
    return _LEDGER


def model_chain(first: str, s: Settings) -> list[str]:
    """first, then every other configured model, without duplicates."""
    out: list[str] = []
    for m in [first, s.groq_model, s.groq_fallback_model, s.groq_fast_model, *s.groq_extra_models]:
        if m and m not in out:
            out.append(m)
    return out


def build_llm(s: Settings, choose: Callable[[Any], str] | None = None) -> lk_llm.LLM:
    """A pool of Groq models for the strong route (GPT-OSS 120B first) and, when
    LLM_ROUTING=auto and a route chooser is given, a second pool for the fast route
    (GPT-OSS 20B first), behind the fast/strong router. Each pool moves to the next
    model when one is near its per-minute token limit or rate limited."""
    from livekit.plugins import groq

    from .ratelimit import ModelPool
    from .receptionist import estimate_request_tokens

    def make(model: str) -> lk_llm.LLM:
        if model.startswith("openai/gpt-oss"):
            # Reasoning models: low reasoning effort keeps latency down; the completion
            # budget covers the short reasoning plus a one or two sentence reply.
            return groq.LLM(model=model, api_key=s.groq_api_key, temperature=0.3,
                            reasoning_effort="low", max_completion_tokens=512)
        return groq.LLM(model=model, api_key=s.groq_api_key, temperature=0.3,
                        parallel_tool_calls=False, max_completion_tokens=300)

    ledger = shared_ledger(s)

    def pool(first: str) -> ModelPool:
        return ModelPool([make(m) for m in model_chain(first, s)], ledger,
                         estimate=estimate_request_tokens, max_wait_s=s.llm_max_wait_s)

    strong = pool(s.groq_model)
    if choose is not None and s.llm_routing == "auto" and s.groq_fast_model and s.groq_fast_model != s.groq_model:
        from .routing import RouterLLM

        return RouterLLM(pool(s.groq_fast_model), strong, choose)
    return strong


FILLERS = {"en": "One moment, please.", "hi": "एक पल दीजिए।"}


def attach_rate_limit_filler(llm: lk_llm.LLM, state: Any) -> None:
    """When every model is rate limited, the reply starts with a short filler in the
    caller's language (spoken at once) while the pool waits, and the call records it."""

    def on_wait(seconds: float) -> None:
        if getattr(state, "recorder", None) is not None:
            state.recorder.rate_limit_waits += 1

    for p in pools(llm):
        p.filler = lambda: FILLERS.get(getattr(state, "language", "en"), FILLERS["en"])
        p.on_wait = on_wait


def pools(llm: lk_llm.LLM) -> list[Any]:
    """The ModelPools inside an LLM built by build_llm (to attach the filler callback)."""
    from .ratelimit import ModelPool

    if isinstance(llm, ModelPool):
        return [llm]
    return [x for x in (getattr(llm, "fast", None), getattr(llm, "strong", None)) if isinstance(x, ModelPool)]


def _cartesia(s: Settings, language: str) -> VoiceTTS:
    from livekit.plugins import cartesia

    kwargs: dict[str, Any] = dict(api_key=s.cartesia_api_key, model=s.cartesia_model, language=language)
    voice_for_lang = s.cartesia_voice_hi if language == "hi" and s.cartesia_voice_hi else s.cartesia_voice
    if voice_for_lang:
        kwargs["voice"] = voice_for_lang
    engine = cartesia.TTS(**kwargs)
    voices = {}
    if s.cartesia_voice:
        voices["en"] = s.cartesia_voice
    if s.cartesia_voice_hi:
        voices["hi"] = s.cartesia_voice_hi
    return VoiceTTS("cartesia", engine, voices)


def _elevenlabs(s: Settings, language: str) -> VoiceTTS:
    from livekit.plugins import elevenlabs

    kwargs: dict[str, Any] = dict(api_key=s.elevenlabs_api_key, model=s.elevenlabs_model, language=language)
    if s.elevenlabs_voice:
        kwargs["voice_id"] = s.elevenlabs_voice
    return VoiceTTS("elevenlabs", elevenlabs.TTS(**kwargs))


def _deepgram_tts(s: Settings) -> VoiceTTS:
    from livekit.plugins import deepgram

    return VoiceTTS("deepgram", deepgram.TTS(model="aura-2-thalia-en", api_key=s.deepgram_api_key), supports_hindi=False)


def build_tts(s: Settings, language: str = "en") -> tuple[lk_tts.TTS, list[VoiceTTS]]:
    builders = {
        "cartesia": (bool(s.cartesia_api_key), lambda: _cartesia(s, language)),
        "elevenlabs": (bool(s.elevenlabs_api_key), lambda: _elevenlabs(s, language)),
    }
    order = [s.tts_provider] + [p for p in ("cartesia", "elevenlabs") if p != s.tts_provider]
    engines: list[VoiceTTS] = []
    for name in order:
        available, make = builders.get(name, (False, None))
        if available and make:
            engines.append(make())
    if s.deepgram_api_key:
        engines.append(_deepgram_tts(s))  # last resort, English only, same key as STT
    if not engines:
        raise RuntimeError("No TTS key found: set CARTESIA_API_KEY or ELEVEN_API_KEY in .env")
    if len(engines) == 1:
        return engines[0].engine, engines
    return lk_tts.FallbackAdapter([e.engine for e in engines], max_retry_per_tts=1), engines


def build_stack(s: Settings, language: str = "en", choose: Callable[[Any], str] | None = None) -> VoiceStack:
    tts, engines = build_tts(s, language)
    llm = build_llm(s, choose)
    return VoiceStack(
        stt=build_stt(s),
        llm=llm,
        tts=tts,
        tts_engines=engines,
        models={
            "stt": f"deepgram/{s.stt_model}:{s.stt_language}",
            "llm": f"groq/{s.groq_model}",
            "llm_fallback": f"groq/{s.groq_fallback_model}",
            "llm_chain": " > ".join(model_chain(s.groq_model, s)),
            **({"llm_fast": f"groq/{s.groq_fast_model}"} if type(llm).__name__ == "RouterLLM" else {}),
            "tts": " > ".join(f"{e.provider}" for e in engines),
        },
    )
