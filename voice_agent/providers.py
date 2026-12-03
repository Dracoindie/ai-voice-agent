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

# Keyterms boost recognition of words Deepgram might otherwise mishear.
CLINIC_KEYTERMS = [
    "appointment", "reschedule", "cardiologist", "dermatologist", "pediatrician",
    "gynecologist", "orthopedic", "ENT", "Ananya Rao", "Vikram Mehta", "Priya Nair",
    "Arjun Singh", "Kavita Iyer", "Rohan Kapoor", "Sana Qureshi",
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
        # keyterm prompting is only used for English-only models, where it is supported everywhere
        **({"keyterm": CLINIC_KEYTERMS} if s.stt_model.startswith("nova-3") and s.stt_language.startswith("en") else {}),
    )


def build_llm(s: Settings, choose: Callable[[Any], str] | None = None) -> lk_llm.LLM:
    """The strong model (with failover), wrapped in a fast/strong router when
    LLM_ROUTING=auto and a route chooser is given."""
    from livekit.plugins import groq

    def make(model: str) -> lk_llm.LLM:
        if model.startswith("openai/gpt-oss"):
            # Reasoning models: low reasoning effort keeps latency down, and the
            # completion budget must cover the (short) reasoning plus the reply.
            return groq.LLM(model=model, api_key=s.groq_api_key, temperature=0.3,
                            reasoning_effort="low", max_completion_tokens=1024)
        return groq.LLM(model=model, api_key=s.groq_api_key, temperature=0.3,
                        parallel_tool_calls=False, max_completion_tokens=300)

    primary = make(s.groq_model)
    strong: lk_llm.LLM = primary
    if s.groq_fallback_model and s.groq_fallback_model != s.groq_model:
        backup = make(s.groq_fallback_model)
        strong = lk_llm.FallbackAdapter([primary, backup], attempt_timeout=6.0, retry_interval=0.2)
    if choose is not None and s.llm_routing == "auto" and s.groq_fast_model and s.groq_fast_model != s.groq_model:
        from .routing import RouterLLM

        return RouterLLM(make(s.groq_fast_model), strong, choose)
    return strong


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
            **({"llm_fast": f"groq/{s.groq_fast_model}"} if type(llm).__name__ == "RouterLLM" else {}),
            "tts": " > ".join(f"{e.provider}" for e in engines),
        },
    )
