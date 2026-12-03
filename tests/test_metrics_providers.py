from types import SimpleNamespace

from livekit.agents.metrics.usage import AgentSessionUsage, LLMModelUsage, STTModelUsage, TTSModelUsage

from shared.config import Settings
from shared.pii import Redactor
from voice_agent.call_metrics import CallRecorder
from voice_agent.prompts import build_instructions, greeting


def msg(role, text, metrics=None, interrupted=False):
    return SimpleNamespace(item=SimpleNamespace(role=role, text_content=text, metrics=metrics or {}, interrupted=interrupted))


def test_recorder_latency_cost_outcome():
    r = CallRecorder("c1", "web", Redactor(), {"llm": "groq"}, multilingual_stt=True)
    r.on_item(msg("assistant", "Hi, this is Asha."))  # greeting: no latency sample
    r.on_item(msg("user", "Book a skin doctor", {"transcription_delay": 0.12, "end_of_turn_delay": 0.30}))
    r.on_item(msg("assistant", "Sure.", {"e2e_latency": 0.80, "llm_node_ttft": 0.25, "tts_node_ttfb": 0.15}))
    r.on_item(msg("user", "Tomorrow", {"transcription_delay": 0.10, "end_of_turn_delay": 0.40}))
    r.on_item(msg("assistant", "Dr. Singh has 11 AM", {"e2e_latency": 1.20, "llm_node_ttft": 0.35, "tts_node_ttfb": 0.20}, interrupted=True))
    r.record_action("booked", ref="ABCDE")
    usage = AgentSessionUsage(model_usage=[
        STTModelUsage(provider="deepgram", model="nova-3", audio_duration=60.0),
        LLMModelUsage(provider="groq", model="llama-3.3-70b-versatile", input_tokens=10_000, output_tokens=500),
        TTSModelUsage(provider="cartesia", model="sonic-3", characters_count=1000, audio_duration=40.0),
    ])
    s = r.summary(usage)
    assert s["turn_count"] == 2 and s["interruptions"] == 1
    assert s["latency"]["e2e_ms_all"] == [800, 1200]
    assert s["latency"]["e2e_ms_avg"] == 1000 and s["latency"]["llm_ttft_ms_avg"] == 300
    assert s["latency"]["eou_ms_avg"] == 350
    assert s["outcome"] == "booked"
    c = s["cost"]
    assert abs(c["stt_usd"] - 0.0092) < 1e-6
    assert abs(c["llm_usd"] - (0.01 * 0.59 + 0.0005 * 0.79)) < 1e-6
    assert abs(c["tts_usd"] - 0.038) < 1e-6
    assert abs(c["total_usd"] - (c["stt_usd"] + c["llm_usd"] + c["tts_usd"] + c["transport_usd"])) < 1e-5


def test_cached_tokens_are_discounted_and_reported():
    from shared import pricing

    r = CallRecorder("c2", "web", Redactor(), {"llm": "groq/openai/gpt-oss-120b"}, multilingual_stt=True)
    r.history_trimmed_tokens = 2000
    usage = AgentSessionUsage(model_usage=[
        LLMModelUsage(provider="groq", model="openai/gpt-oss-120b", input_tokens=10_000, input_cached_tokens=6_000,
                      output_tokens=0),
    ])
    s = r.summary(usage)
    full = 10_000 / 1e6 * 0.33
    assert abs(s["cost"]["llm_usd"] - (full - 6_000 / 1e6 * 0.33 * 0.5)) < 1e-6
    assert abs(s["cost"]["savings"]["llm_cache_usd"] - 6_000 / 1e6 * 0.33 * 0.5) < 1e-6
    assert abs(s["cost"]["savings"]["history_trim_usd"] - 2_000 / 1e6 * 0.33) < 1e-6
    assert s["usage"]["llm_cached_ratio"] == 0.6 and s["usage"]["llm_history_trimmed_tokens"] == 2000
    assert pricing.llm_cost("groq", "openai/gpt-oss-20b", 1_000_000, 0) == 0.17


def test_transfer_summary():
    r = CallRecorder("c3", "phone", Redactor(), {}, False)
    assert r.summary()["transfer"]["success_rate"] is None
    for ev in ("requested", "delivered", "live_attempt", "live_fallback"):
        r.record_transfer(ev)
    t = r.summary()["transfer"]
    assert t["success_rate"] == 1.0 and t["live_success_rate"] == 0.0 and t["live_fallbacks"] == 1


def test_outcomes():
    r = CallRecorder("c", "web", Redactor(), {}, False)
    assert r.outcome() == "no_speech"
    r.on_item(msg("user", "hello"))
    assert r.outcome() == "abandoned"
    r.record_action("handoff", ticket="HAAAA", status="callback_requested")
    assert r.outcome() == "handoff"
    r.record_action("booked", ref="X")
    assert r.outcome() == "booked"


def test_prompt_and_greeting(service):
    info = service.clinic_info()
    p = build_instructions(info["clinic"], service.list_doctors(), service.now(),
                           caller_phone_last4="3210", preferred_language="hi")
    assert "Wednesday 02 December 2026" in p and "Thu 03=2026-12-03" in p
    assert "dr-kavita-iyer" in p and "ends in 3210" in p and "chose Hindi" in p
    assert "112" in p  # emergency guidance
    assert "verify_caller" in p and "caller_confirmed" in p and "transfer_to_human" in p
    assert greeting(info["clinic"], "hi").startswith("नमस्ते")
    assert "Sunrise Clinic" in greeting(info["clinic"], "en")


def _settings(**over):
    s = Settings()
    for k, v in over.items():
        object.__setattr__(s, k, v)
    return s


def test_provider_stack_builds_with_fallbacks():
    from livekit.agents import llm, tts

    from voice_agent.providers import build_stack

    s = _settings(deepgram_api_key="dg", groq_api_key="gq", cartesia_api_key="ca", elevenlabs_api_key="el")
    from voice_agent.ratelimit import ModelPool

    stack = build_stack(s, "en")
    assert isinstance(stack.llm, ModelPool)
    assert [i.model for i in stack.llm.instances] == ["openai/gpt-oss-120b", "openai/gpt-oss-20b"]
    assert isinstance(stack.tts, tts.FallbackAdapter)
    assert [e.provider for e in stack.tts_engines] == ["cartesia", "elevenlabs", "deepgram"]
    stack.set_language("hi")  # must not raise
    assert stack.tts_engines[0].engine._opts.language == "hi"

    from voice_agent.routing import RouterLLM

    routed = build_stack(s, "en", choose=lambda ctx: "fast")
    assert isinstance(routed.llm, RouterLLM) and routed.models["llm_fast"] == "groq/openai/gpt-oss-20b"
    # each route prefers its own model and falls over to the other (Groq limits are per model)
    assert [i.model for i in routed.llm.fast.instances] == ["openai/gpt-oss-20b", "openai/gpt-oss-120b"]
    assert [i.model for i in routed.llm.strong.instances] == ["openai/gpt-oss-120b", "openai/gpt-oss-20b"]
    assert isinstance(build_stack(_settings(deepgram_api_key="dg", groq_api_key="gq", cartesia_api_key="ca",
                                            llm_routing="off"), "en", choose=lambda ctx: "fast").llm, ModelPool)


def test_single_tts_and_single_llm():
    from voice_agent.providers import build_llm, build_tts

    s = _settings(deepgram_api_key="", cartesia_api_key="ca", elevenlabs_api_key="", groq_api_key="gq",
                  groq_fallback_model="", groq_fast_model="")
    engine, engines = build_tts(s, "hi")
    assert engine is engines[0].engine and engines[0].engine._opts.language == "hi"
    assert [i.model for i in build_llm(s).instances] == ["openai/gpt-oss-120b"]


def test_elevenlabs_preferred_when_selected():
    from voice_agent.providers import build_tts

    s = _settings(deepgram_api_key="", cartesia_api_key="ca", elevenlabs_api_key="el", tts_provider="elevenlabs")
    _, engines = build_tts(s)
    assert [e.provider for e in engines] == ["elevenlabs", "cartesia"]
