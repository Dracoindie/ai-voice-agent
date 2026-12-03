"""Groq free tier: per-request token budget and the model pool that spreads calls
over models, honours "try again in" and waits with a filler instead of failing."""

from __future__ import annotations

import time

import pytest
from livekit.agents import llm
from livekit.agents._exceptions import APIStatusError

from tests.fakes import ScriptedLLM
from voice_agent.ratelimit import ModelPool, TokenLedger, retry_after_s


def ctx(text="hello"):
    c = llm.ChatContext()
    c.add_message(role="user", content=text)
    return c


async def collect(pool, c=None):
    out = ""
    async with pool.chat(chat_ctx=c or ctx()) as stream:
        async for chunk in stream:
            if chunk.delta and chunk.delta.content:
                out += chunk.delta.content
    return out


def test_retry_after_parsing():
    assert retry_after_s(Exception("Rate limit reached ... Please try again in 7.66s. Need more tokens?")) == 7.66
    assert retry_after_s(Exception("Please try again in 1m2.5s")) == 62.5
    assert retry_after_s(Exception("Please try again in 450ms")) == 0.45
    assert retry_after_s(Exception("no hint"), default=3) == 3


def test_ledger_window():
    now = [0.0]
    led = TokenLedger(tpm_limit=8000, clock=lambda: now[0])
    led.record("a", 5000)
    assert led.has_room("a", 3000) and not led.has_room("a", 3500)
    assert led.wait_for_room("a", 3500) == pytest.approx(60.0)
    now[0] = 61
    assert led.has_room("a", 3500)
    led.rest("a", 5)
    assert not led.has_room("a", 10) and led.resting_for("a") == pytest.approx(5)


async def test_rate_limited_model_is_rested_and_the_next_one_answers():
    a = ScriptedLLM([{"rate_limited": 5}], model="gpt-oss-120b")
    b = ScriptedLLM([{"text": "from b"}, {"text": "b again"}], model="gpt-oss-20b")
    pool = ModelPool([a, b], TokenLedger(), max_wait_s=1)
    assert await collect(pool) == "from b"
    assert pool.rate_limited == 1 and pool.ledger.resting_for("gpt-oss-120b") > 4
    # the resting model isn't asked again while it rests
    assert await collect(pool) == "b again" and len(a.seen_contexts) == 1
    assert pool.served == {"gpt-oss-20b": 2}
    assert pool.ledger.used("gpt-oss-20b") == 220  # prompt + completion tokens from the usage chunks


async def test_full_budget_skips_a_model_without_calling_it():
    led = TokenLedger(tpm_limit=8000)
    led.record("gpt-oss-120b", 7900)
    a = ScriptedLLM([{"text": "a"}], model="gpt-oss-120b")
    b = ScriptedLLM([{"text": "b"}], model="gpt-oss-20b")
    pool = ModelPool([a, b], led, estimate=lambda c, t: 1200)
    assert await collect(pool) == "b" and a.seen_contexts == []


async def test_all_models_busy_waits_with_a_filler_then_answers():
    a = ScriptedLLM([{"rate_limited": 0.4}, {"text": "after the wait"}], model="m1")
    b = ScriptedLLM([{"rate_limited": 0.6}], model="m2")
    pool = ModelPool([a, b], TokenLedger(), max_wait_s=3)
    waits = []
    pool.on_wait = waits.append
    pool.filler = lambda: "One moment, please."
    t0 = time.monotonic()
    assert await collect(pool) == "One moment, please. after the wait"
    assert len(waits) == 1 and 0.3 < waits[0] < 0.7 and time.monotonic() - t0 >= 0.4


async def test_gives_up_when_the_wait_is_too_long():
    a = ScriptedLLM([{"rate_limited": 30}], model="m1")
    b = ScriptedLLM([{"rate_limited": 40}], model="m2")
    pool = ModelPool([a, b], TokenLedger(), max_wait_s=1)
    with pytest.raises(APIStatusError) as err:
        await collect(pool)
    assert err.value.status_code == 429


async def test_request_token_budget(clinic_client, service):
    """Every request stays small enough for Groq's free tier (8,000 tokens per minute
    per model): under 1,000 tokens on a knowledge turn, under 1,400 mid-booking."""
    from tests.test_agent import make_session

    steps = [
        {"text": "We're open 9 AM to 8 PM."},
        {"tool": "check_availability", "args": {"doctor_or_specialty": "dermatologist", "date": "2026-12-03"}},
        {"text": "Dr. Singh has 11 AM tomorrow. Shall I book it?"},
        {"text": "May I have the patient's full name and mobile number?"},
        {"tool": "book_appointment", "args": {"doctor_id": "dr-arjun-singh", "date": "2026-12-03", "time": "11:00",
                                              "patient_name": "Rahul Sharma", "phone": "9876543210",
                                              "caller_confirmed": True}},
        {"text": "Booked."},
    ]
    session, agent, fake, state = await make_session(clinic_client, steps, service)
    async with session:
        await session.start(agent)
        await session.run(user_input="what are your clinic timings")
        await session.run(user_input="I need a skin doctor tomorrow")
        await session.run(user_input="yes please")
        await session.run(user_input="Rahul Sharma, 9876543210, yes book it")
    sizes = state.recorder.llm_request_tokens
    assert len(sizes) == len(fake.seen_contexts) == 6
    # before the free-tier work a request was about 3,600 tokens
    assert sizes[0] <= 1000, sizes  # knowledge question: prompt + knowledge tools + one passage
    assert max(sizes) <= 1400, sizes  # mid-booking, with tool results in the history
    summary = state.recorder.summary()["llm_requests"]
    assert summary["count"] == 6 and summary["est_tokens_max"] == max(sizes)
