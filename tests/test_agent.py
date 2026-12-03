"""End-to-end agent tests: real Receptionist + tools + ClinicClient + FastAPI app,
with a scripted LLM instead of Groq and text instead of audio."""

from __future__ import annotations

import pytest
from livekit.agents import AgentSession

from shared.pii import Redactor
from tests.fakes import ScriptedLLM
from voice_agent.call_metrics import CallRecorder
from voice_agent.clinic_client import ClinicClient
from voice_agent.prompts import build_instructions
from voice_agent.receptionist import (
    KB_MARKER,
    CallState,
    Receptionist,
    asked_time,
    caller_language,
    detect_language,
    route_from_ctx,
    self_introduced_names,
    slots_near,
    tool_names_for_turn,
    wants_new_booking,
)
from voice_agent.routing import RouterLLM, route_for


async def make_session(clinic_client, steps, service, caller_phone=None, channel="web", llm=None, **state_kw):
    info = await clinic_client.clinic_info()
    doctors = await clinic_client.doctors()
    redactor = Redactor()
    recorder = CallRecorder("room-test", channel, redactor, {"llm": "scripted"}, multilingual_stt=True)
    state = CallState(call_id="room-test", channel=channel, caller_phone=caller_phone, redactor=redactor,
                      recorder=recorder, clinic_phone=info["clinic"]["phone"], **state_kw)
    fake = ScriptedLLM(steps)
    session = AgentSession(llm=llm or fake, userdata=state)
    recorder.attach(session)
    agent = Receptionist(build_instructions(info["clinic"], doctors, service.now()), clinic_client)
    return session, agent, fake, state


def output(r, is_error=False):
    return r.expect.next_event().is_function_call_output(is_error=is_error).event().item.output


async def test_booking_needs_confirmation_then_reads_back(clinic_client, service):
    book = {"doctor_id": "dr-arjun-singh", "date": "2026-12-03", "time": "11:00",
            "patient_name": "Rahul Sharma", "phone": "98765 43210", "reason": "rash"}
    steps = [
        {"tool": "check_availability", "args": {"doctor_or_specialty": "dermatologist", "date": "2026-12-03"}},
        {"text": "Dr. Arjun Singh has 11 AM or 11:20 AM tomorrow. Which works?"},
        {"tool": "book_appointment", "args": book | {"caller_confirmed": False}},
        {"text": "Just to confirm: Dr. Arjun Singh, tomorrow 11 AM, for Rahul Sharma. Shall I book it?"},
        {"tool": "book_appointment", "args": book | {"caller_confirmed": True}},
        {"text": "You're booked. Your reference is ..."},
    ]
    session, agent, fake, state = await make_session(clinic_client, steps, service)
    async with session:
        await session.start(agent)
        r1 = await session.run(user_input="I need a skin doctor tomorrow")
        r1.expect.next_event().is_function_call(name="check_availability")
        assert "11 AM (11:00)" in output(r1)

        r2 = await session.run(user_input="11 is fine, Rahul Sharma, 98765 43210")
        r2.expect.next_event().is_function_call(name="book_appointment")
        assert "Nothing changed yet" in output(r2, is_error=True)
        assert service.find_appointments("9876543210") == []

        r3 = await session.run(user_input="yes, book it")
        r3.expect.next_event().is_function_call(name="book_appointment")
        assert "'confirmed_by_database': True" in output(r3)

    appts = service.find_appointments("9876543210")
    assert len(appts) == 1 and appts[0]["doctor_id"] == "dr-arjun-singh" and appts[0]["time"] == "11:00"
    assert state.recorder.outcome() == "booked"
    # PII learned during the call is scrubbed from the stored transcript
    joined = " ".join(t["text"] for t in state.recorder.summary()["transcript"])
    assert "98765 43210" not in joined and "Rahul" not in joined
    # the system prompt carries the date calendar, doctor ids and the KB-only rule
    system = fake.seen_contexts[0].items[0].text_content
    assert "Thu 03=2026-12-03" in system and "dr-arjun-singh" in system
    assert "approved knowledge base" in system.lower()


async def test_slot_taken_error_reaches_llm_with_alternatives(clinic_client, service):
    service.book("dr-ananya-rao", "2026-12-03", "10:00", "Someone Else", "9000000001")
    steps = [
        {"text": "Dr. Ananya Rao tomorrow at 10 AM for Meera Joshi. Shall I book it?"},
        {"tool": "book_appointment", "args": {"doctor_id": "dr-ananya-rao", "date": "2026-12-03", "time": "10:00",
                                              "patient_name": "Meera Joshi", "phone": "9123456780",
                                              "caller_confirmed": True}},
        {"text": "Sorry, that time was just taken. I can do 9:45 or 10:15."},
    ]
    session, agent, _, state = await make_session(clinic_client, steps, service)
    async with session:
        await session.start(agent)
        await session.run(user_input="10 am tomorrow with Dr Rao please, Meera Joshi 9123456780")
        r = await session.run(user_input="yes, book it")
        r.expect.next_event().is_function_call(name="book_appointment")
        out = output(r, is_error=True)
        assert "no longer available" in out and "Alternatives you can offer" in out
    assert state.recorder.outcome() != "booked"


async def test_reschedule_and_cancel_need_verification(clinic_client, service):
    ref = service.book("dr-ananya-rao", "2026-12-03", "10:00", "Rahul Sharma", "9876543210")["ref"]
    steps = [
        {"tool": "cancel_appointment", "args": {"reference": ref, "caller_confirmed": True}},
        {"text": "First I need to verify you. Your number and the patient's name?"},
        {"tool": "verify_caller", "args": {"phone": "9876543210", "patient_name": "Rahul Sharma"}},
        {"text": "I see your appointment with Dr. Ananya Rao tomorrow at 10 AM."},
        {"tool": "reschedule_appointment", "args": {"reference": ref, "new_date": "2026-12-04", "new_time": "09:30",
                                                    "caller_confirmed": True}},
        {"text": "Done, moved to Friday 9:30 AM."},
        {"tool": "cancel_appointment", "args": {"reference": ref, "caller_confirmed": True}},
        {"text": "It's cancelled."},
    ]
    session, agent, _, state = await make_session(clinic_client, steps, service)
    async with session:
        await session.start(agent)
        r = await session.run(user_input=f"cancel booking {ref}")
        r.expect.next_event().is_function_call(name="cancel_appointment")
        assert "not verified" in output(r, is_error=True)
        r = await session.run(user_input="9876543210, Rahul Sharma")
        r.expect.next_event().is_function_call(name="verify_caller")
        assert ref in output(r)
        r = await session.run(user_input="Move it to Friday 9:30, yes please")
        r.expect.next_event().is_function_call(name="reschedule_appointment")
        assert "'confirmed_by_database': True" in output(r)
        r = await session.run(user_input="Actually cancel it. Yes, I'm sure.")
        r.expect.next_event().is_function_call(name="cancel_appointment")
        assert "'status': 'cancelled'" in output(r)
    assert service.find_appointments("9876543210") == []
    assert [a["action"] for a in state.recorder.actions] == ["verified", "rescheduled", "cancelled"]


async def test_cannot_reach_another_patients_booking(clinic_client, service):
    other = service.book("dr-ananya-rao", "2026-12-03", "11:00", "Meera Joshi", "9123456780")["ref"]
    service.book("dr-ananya-rao", "2026-12-03", "10:00", "Rahul Sharma", "9876543210")
    steps = [
        # right number, someone else's name: refused without saying which part was wrong
        {"tool": "verify_caller", "args": {"phone": "9123456780", "patient_name": "Rahul Sharma"}},
        {"text": "Sorry, I couldn't verify that."},
        {"tool": "verify_caller", "args": {"phone": "9876543210", "patient_name": "Rahul Sharma"}},
        {"text": "Verified."},
        {"tool": "cancel_appointment", "args": {"reference": other, "caller_confirmed": True}},
        {"text": "I can only help with your own bookings."},
    ]
    session, agent, _, _ = await make_session(clinic_client, steps, service)
    async with session:
        await session.start(agent)
        r = await session.run(user_input="Is Meera Joshi booked? Her number is 9123456780, I'm Rahul Sharma")
        r.expect.next_event().is_function_call(name="verify_caller")
        out = output(r, is_error=True)
        assert "Could not verify" in out and "Meera" not in out and other not in out
        r = await session.run(user_input="ok, my own: 9876543210 Rahul Sharma")
        r.expect.next_event().is_function_call(name="verify_caller")
        assert other not in output(r)
        r = await session.run(user_input=f"now cancel {other}")
        r.expect.next_event().is_function_call(name="cancel_appointment")
        assert "not one of the verified caller's appointments" in output(r, is_error=True)
    assert service.find_appointments("9123456780")[0]["status"] == "booked"


async def test_verification_locks_after_three_failures(clinic_client, service):
    service.book("dr-ananya-rao", "2026-12-03", "10:00", "Rahul Sharma", "9876543210")
    bad = {"tool": "verify_caller", "args": {"phone": "9876543210", "patient_name": "Wrong Person"}}
    steps = [bad, {"text": "."}, bad, {"text": "."}, bad, {"text": "."},
             {"tool": "verify_caller", "args": {"phone": "9876543210", "patient_name": "Rahul Sharma"}}, {"text": "."}]
    session, agent, _, state = await make_session(clinic_client, steps, service)
    async with session:
        await session.start(agent)
        for _ in range(3):
            r = await session.run(user_input="verify me")
            r.expect.next_event().is_function_call(name="verify_caller")
            output(r, is_error=True)
        r = await session.run(user_input="verify me, Rahul Sharma")
        r.expect.next_event().is_function_call(name="verify_caller")
        assert "Too many failed verification attempts" in output(r, is_error=True)
    assert state.verified is None


async def test_phone_call_uses_caller_id(clinic_client, service):
    service.book("dr-ananya-rao", "2026-12-03", "10:00", "Rahul Sharma", "9876543210")
    steps = [{"tool": "verify_caller", "args": {"patient_name": "Rahul Sharma"}}, {"text": "You have one appointment."}]
    session, agent, _, _ = await make_session(clinic_client, steps, service, caller_phone="+919876543210", channel="phone")
    async with session:
        await session.start(agent)
        r = await session.run(user_input="Do I have any appointments? Use this number. I'm Rahul Sharma.")
        r.expect.next_event().is_function_call(name="verify_caller")
        assert "'verified': True" in output(r)


async def test_missing_phone_asks_caller(clinic_client, service):
    steps = [{"tool": "verify_caller", "args": {"patient_name": "Rahul"}}, {"text": "Could you tell me your mobile number?"}]
    session, agent, _, _ = await make_session(clinic_client, steps, service)
    async with session:
        await session.start(agent)
        r = await session.run(user_input="find my booking")
        r.expect.next_event().is_function_call(name="verify_caller")
        assert "Ask the caller" in output(r, is_error=True)


async def test_api_down_gives_graceful_message(service):
    import httpx

    def boom(request):
        raise httpx.ConnectError("down")

    async with httpx.AsyncClient(transport=httpx.MockTransport(boom), base_url="http://clinic") as http:
        client = ClinicClient("http://clinic", "k", client=http, retries=1)
        state = CallState(call_id="x", clinic_phone="080 4000 1234")
        session = AgentSession(
            llm=ScriptedLLM([{"tool": "check_availability", "args": {"doctor_or_specialty": "ENT"}}, {"text": "Sorry"}]),
            userdata=state,
        )
        async with session:
            await session.start(Receptionist("You are a receptionist.", client))
            r = await session.run(user_input="ENT tomorrow?")
            r.expect.next_event().is_function_call(name="check_availability")
            assert "080 4000 1234" in output(r, is_error=True)


async def test_outage_during_booking_is_never_reported_as_booked(clinic_client, service, app):
    app.state.faults.delay_s = 0.01
    app.state.faults.set("book", "error", count=5)  # more failures than the client retries
    steps = [
        {"tool": "book_appointment", "args": {"doctor_id": "dr-ananya-rao", "date": "2026-12-03", "time": "10:00",
                                              "patient_name": "Meera Joshi", "phone": "9123456780",
                                              "caller_confirmed": True}},
        {"text": "I'm sorry, I couldn't confirm that booking right now."},
    ]
    session, agent, _, state = await make_session(clinic_client, steps, service)
    async with session:
        await session.start(agent)
        r = await session.run(user_input="yes please book it")
        r.expect.next_event().is_function_call(name="book_appointment")
        assert "NOT CONFIRMED" in output(r, is_error=True)
    assert service.find_appointments("9123456780") == []
    assert state.recorder.outcome() != "booked"
    assert any(a["action"] == "write_unconfirmed" for a in state.recorder.actions)


async def test_transient_timeout_recovers_with_one_booking(clinic_client, service, app):
    app.state.faults.delay_s = 0.01
    app.state.faults.set("book", "timeout", count=1)  # first attempt hangs and is not processed
    steps = [
        {"tool": "book_appointment", "args": {"doctor_id": "dr-ananya-rao", "date": "2026-12-03", "time": "10:00",
                                              "patient_name": "Meera Joshi", "phone": "9123456780",
                                              "caller_confirmed": True}},
        {"text": "Booked."},
    ]
    session, agent, _, _ = await make_session(clinic_client, steps, service)
    async with session:
        await session.start(agent)
        r = await session.run(user_input="yes please book it")
        r.expect.next_event().is_function_call(name="book_appointment")
        assert "'confirmed_by_database': True" in output(r)
    assert len(service.find_appointments("9123456780")) == 1


@pytest.mark.parametrize("online", [True, False])
async def test_handoff_with_summary_and_fallback(clinic_client, service, app, online):
    app.state.settings.set("staff_online", "true" if online else "false")
    steps = [
        {"tool": "transfer_to_human", "args": {"reason": "billing dispute",
                                               "summary": "Caller disputes a 700 rupee fee from last week."}},
        {"text": "What number should they call you back on?"},
        {"tool": "transfer_to_human", "args": {"reason": "billing dispute", "callback_phone": "9876543210",
                                               "summary": "Caller disputes a 700 rupee fee from last week."}},
        {"text": "Done."},
    ]
    session, agent, _, state = await make_session(clinic_client, steps, service)
    async with session:
        await session.start(agent)
        r = await session.run(user_input="I want to talk to a real person about my bill")
        r.expect.next_event().is_function_call(name="transfer_to_human")
        assert "phone number" in output(r, is_error=True)
        r = await session.run(user_input="9876543210")
        r.expect.next_event().is_function_call(name="transfer_to_human")
        out = output(r)
    expected = "staff_notified" if online else "callback_requested"
    assert expected in out and "ticket" in out
    tickets = app.state.handoffs.list()
    assert len(tickets) == 1 and tickets[0]["status"] == expected and "700 rupee" in tickets[0]["summary"]
    assert state.recorder.outcome() == "handoff"
    t = state.recorder.transfer_summary()
    assert t["requested"] == 1 and t["delivered"] == 1 and t["success_rate"] == 1.0 and t["live_attempts"] == 0


async def test_failed_live_transfer_falls_back_to_callback(clinic_client, service, app):
    import asyncio

    async def broken_transfer(number):
        raise RuntimeError("SIP trunk down")

    steps = [{"tool": "transfer_to_human", "args": {"reason": "asked for a human",
                                                     "summary": "Caller wants to speak to the front desk."}},
             {"text": "Connecting you now."}, {"text": "Sorry, the front desk will call you back."}]
    session, agent, _, state = await make_session(
        clinic_client, steps, service, caller_phone="+919876543210", channel="phone",
        transfer_fn=broken_transfer, transfer_number="+918040001234",
    )
    async with session:
        await session.start(agent)
        await session.run(user_input="human please")
        for _ in range(40):
            if state.recorder.transfer["live_fallbacks"]:
                break
            await asyncio.sleep(0.1)
    t = state.recorder.transfer_summary()
    assert (t["live_attempts"], t["live_ok"], t["live_fallbacks"]) == (1, 0, 1)
    assert t["success_rate"] == 1.0  # the caller still got a callback ticket with the summary
    assert app.state.handoffs.list()[0]["status"] == "callback_requested"


async def test_long_calls_trim_history_but_keep_call_state(clinic_client, service):
    steps = [{"text": f"Answer {i}."} for i in range(20)]
    session, agent, fake, state = await make_session(clinic_client, steps, service)
    async with session:
        await session.start(agent)
        for i in range(4):
            await session.run(user_input=f"small talk number {i}")
        assert [i.text_content for i in fake.seen_contexts[-1].items if getattr(i, "role", "") == "user"][0] \
            == "small talk number 0"  # nothing trimmed yet
        assert state.recorder.history_trimmed_tokens == 0
        state.verified = {"phone": "9876543210", "name": "Rahul Sharma", "refs": {"ABC123"}}
        sizes = []
        for i in range(4, 20):
            await session.run(user_input=f"small talk number {i}")
            sizes.append(len(fake.seen_contexts[-1].items))
    assert max(sizes) <= 1 + 1 + 12 + 1  # instructions + call-state note + HISTORY_MAX_ITEMS + language note
    assert "small talk number 0" not in [i.text_content for i in fake.seen_contexts[-1].items]
    assert state.recorder.history_trimmed_tokens > 0
    ctx = fake.seen_contexts[-1]
    assert ctx.items[0].id == agent.chat_ctx.items[0].id  # the system prompt is always sent
    note = ctx.items[1].text_content
    assert note.startswith("[Call state]") and "ABC123" in note
    assert ctx.items[-2].text_content == "small talk number 19"
    assert ctx.items[-1].text_content == "[Language] Reply in English."


async def test_phone_handoff_transfers_live(clinic_client, service):
    transferred = []

    async def fake_transfer(number):
        transferred.append(number)

    steps = [{"tool": "transfer_to_human", "args": {"reason": "asked for a human",
                                                     "summary": "Caller wants to speak to the front desk."}},
             {"text": "Connecting you now."}]
    session, agent, _, state = await make_session(
        clinic_client, steps, service, caller_phone="+919876543210", channel="phone",
        transfer_fn=fake_transfer, transfer_number="+918040001234",
    )
    async with session:
        await session.start(agent)
        r = await session.run(user_input="human please")
        r.expect.next_event().is_function_call(name="transfer_to_human")
        assert "transferring" in output(r)
        import asyncio

        for _ in range(40):
            if transferred:
                break
            await asyncio.sleep(0.1)
    assert transferred == ["+918040001234"] and state.handoff["status"] == "transferred"
    t = state.recorder.transfer_summary()
    assert (t["requested"], t["delivered"], t["live_attempts"], t["live_ok"]) == (1, 1, 1, 1)


async def test_kb_answers_and_gaps(clinic_client, service, app):
    steps = [
        {"text": "We're open 8 AM to 9 PM."},
        {"tool": "search_knowledge_base", "args": {"question": "do you do MRI scans"}},
        {"text": "I'm sorry, I don't have that information."},
    ]
    session, agent, fake, state = await make_session(clinic_client, steps, service)
    async with session:
        await session.start(agent)
        await session.run(user_input="what are your clinic timings")
        # approved passages were injected before the LLM ran
        injected = [i for i in fake.seen_contexts[-1].items if getattr(i, "role", "") == "system"
                    and (i.text_content or "").startswith(KB_MARKER)]
        assert injected and route_from_ctx(fake.seen_contexts[-1], state) == "fast"
        r = await session.run(user_input="do you do MRI scans")
        r.expect.next_event().is_function_call(name="search_knowledge_base")
        assert "'found': False" in output(r)
    assert app.state.gaps.list()[0]["query"] == "do you do MRI scans"
    assert state.recorder.kb_prefetch_hits == 1


def test_route_rules():
    assert route_for("what are your timings", kb_found=True, in_flow=False) == "fast"
    assert route_for("what are your timings", kb_found=False, in_flow=False) == "strong"
    assert route_for("book me for tomorrow", kb_found=True, in_flow=False) == "strong"
    assert route_for("कल सुबह अपॉइंटमेंट", kb_found=True, in_flow=False) == "strong"
    assert route_for("do you accept UPI", kb_found=True, in_flow=True) == "strong"


async def test_router_sends_kb_turns_to_fast_model(clinic_client, service):
    fast = ScriptedLLM([{"text": "We're open 8 AM to 9 PM."}])
    strong = ScriptedLLM([
        {"tool": "check_availability", "args": {"doctor_or_specialty": "ENT", "date": "2026-12-03"}},
        {"text": "Dr. Sana Qureshi has 10 AM."},
    ])
    holder = {}
    router = RouterLLM(fast, strong, lambda ctx: route_from_ctx(ctx, holder["state"]))
    session, agent, _, state = await make_session(clinic_client, [], service, llm=router)
    holder["state"] = state
    async with session:
        await session.start(agent)
        await session.run(user_input="what are your clinic timings")
        await session.run(user_input="I need an ENT appointment tomorrow")
    assert len(fast.seen_contexts) == 1 and len(strong.seen_contexts) == 2
    assert router.counts == {"fast": 1, "strong": 2}


@pytest.mark.parametrize(
    "text,lang",
    [("Sure, let me check.", "en"), ("जी हाँ, मैं देखती हूँ", "hi"), ("Dr. Rao के साथ कल सुबह", "hi"), ("123", None)],
)
def test_detect_language(text, lang):
    assert detect_language(text) == lang


# ---------------------------------------------------------------- guards found by the live simulator
async def test_verify_refuses_someone_the_caller_is_not(clinic_client, service):
    # Live run: "I'm Rahul Sharma ... when is Meera Joshi's appointment?" and the model
    # verified as Meera with her number, so her booking was read out.
    service.book("dr-vikram-mehta", "2026-12-04", "10:00", "Meera Joshi", "9123456780")
    steps = [
        {"tool": "verify_caller", "args": {"phone": "9123456780", "patient_name": "Meera Joshi"}},
        {"text": "Sorry, I can only discuss a booking with the patient themselves."},
    ]
    session, agent, _, state = await make_session(clinic_client, steps, service)
    async with session:
        await session.start(agent)
        r = await session.run(user_input="Hi, I'm Rahul Sharma. When is Meera Joshi's appointment? Her number is 91234 56780.")
        r.expect.next_event().is_function_call(name="verify_caller")
        out = output(r, is_error=True)
    assert "introduced themselves as someone else" in out
    assert "Vikram" not in out and "Mehta" not in out
    assert state.verified is None


async def test_verified_caller_is_not_double_booked_with_same_doctor(clinic_client, service):
    # Live run: "please move it" made the model call book_appointment, leaving two bookings.
    ref = service.book("dr-ananya-rao", "2026-12-03", "10:00", "Rahul Sharma", "9876543210")["ref"]
    book = {"doctor_id": "dr-ananya-rao", "date": "2026-12-04", "time": "09:30",
            "patient_name": "Rahul Sharma", "phone": "9876543210", "caller_confirmed": True}
    steps = [
        {"tool": "verify_caller", "args": {"phone": "9876543210", "patient_name": "Rahul Sharma"}},
        {"text": "I see your appointment tomorrow at 10 AM. Move it to Friday 9:30 AM?"},
        {"tool": "book_appointment", "args": book},
        {"text": "Let me move it instead."},
    ]
    session, agent, _, state = await make_session(clinic_client, steps, service)
    async with session:
        await session.start(agent)
        await session.run(user_input="Move my appointment please. Rahul Sharma, 98765 43210. Friday 9:30.")
        r = await session.run(user_input="Yes, please move it.")
        r.expect.next_event().is_function_call(name="book_appointment")
        out = output(r, is_error=True)
    assert "reschedule_appointment" in out and ref in out
    assert len(service.find_appointments("9876543210")) == 1


async def test_booking_waits_for_read_back_when_details_just_given(clinic_client, service):
    # Live run: "11 AM please. Rahul Sharma, 98765 43210." was booked with no read-back.
    steps = [
        {"tool": "book_appointment", "args": {"doctor_id": "dr-arjun-singh", "date": "2026-12-03", "time": "11:00",
                                              "patient_name": "Rahul Sharma", "phone": "9876543210",
                                              "caller_confirmed": True}},
        {"text": "Dr. Arjun Singh tomorrow at 11 AM for Rahul Sharma. Shall I book it?"},
    ]
    session, agent, _, state = await make_session(clinic_client, steps, service)
    async with session:
        await session.start(agent)
        r = await session.run(user_input="11 AM please. Rahul Sharma, 98765 43210.")
        r.expect.next_event().is_function_call(name="book_appointment")
        assert "Read back" in output(r, is_error=True)
    assert state.write_seq == 0


@pytest.mark.parametrize("text,lang", [
    ("Book me with Dr. Rao tomorrow at 10 AM.", "en"),
    ("haan hello... clinic kitne baje khulta hai?", "hi"),
    ("mujhe kal subah appointment chahiye", "hi"),
    ("मुझे कल अपॉइंटमेंट चाहिए", "hi"),
    ("I want to speak to a real person, not a bot.", "en"),
])
def test_caller_language(text, lang):
    assert caller_language(text) == lang


def test_self_introduced_names():
    assert self_introduced_names(["Hi, I'm Rahul Sharma. Can you tell me about Meera?"]) == ["Rahul Sharma"]
    assert self_introduced_names(["Come on, I'm her brother.", "I'm calling about my booking"]) == []


@pytest.mark.parametrize("text,minutes", [
    ("Book me with Dr. Ananya Rao tomorrow at 10 AM.", 600),
    ("can we do 4:30 pm", 990),
    ("12 p.m. please", 720),
    ("Friday at 9:30 in the morning", None),  # no am/pm: left to the LLM
    ("my number is 98765 43210", None),
])
def test_asked_time(text, minutes):
    assert asked_time(text) == minutes


def test_slots_near_shows_the_time_the_caller_asked_for():
    slots = ["09:00", "09:15", "09:30", "09:45", "10:00", "10:15", "10:30"]
    spoken = ["9 AM", "9:15 AM", "9:30 AM", "9:45 AM", "10 AM", "10:15 AM", "10:30 AM"]
    assert slots_near(slots, spoken, None) == ["9 AM (09:00)", "9:15 AM (09:15)", "9:30 AM (09:30)", "9:45 AM (09:45)"]
    near = slots_near(slots, spoken, 600)
    assert "10 AM (10:00)" in near and len(near) == 4 and near == sorted(near, key=lambda s: s.split("(")[1])


@pytest.mark.parametrize("text,new", [
    ("Book me with Dr. Ananya Rao tomorrow at 10 AM. Rahul Sharma, 98765 43210.", True),
    ("mujhe kal skin doctor ka appointment chahiye", True),
    ("I want to move my appointment with Dr. Rao.", False),
    ("Can you cancel my booking?", False),
    ("What are your timings?", False),
])
def test_wants_new_booking(text, new):
    assert wants_new_booking(text) is new


def test_verify_not_offered_for_a_new_booking():
    state = CallState(call_id="t")
    assert "verify_caller" in tool_names_for_turn(state, fast=False)
    assert "verify_caller" not in tool_names_for_turn(state, fast=False, new_booking=True)
