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
from voice_agent.receptionist import CallState, Receptionist, detect_language


async def make_session(clinic_client, steps, service, caller_phone=None):
    info = await clinic_client.clinic_info()
    doctors = await clinic_client.doctors()
    redactor = Redactor()
    recorder = CallRecorder("room-test", "web", redactor, {"llm": "scripted"}, multilingual_stt=True)
    state = CallState(call_id="room-test", caller_phone=caller_phone, redactor=redactor, recorder=recorder,
                      clinic_phone=info["clinic"]["phone"])
    fake = ScriptedLLM(steps)
    session = AgentSession(llm=fake, userdata=state)
    recorder.attach(session)
    agent = Receptionist(build_instructions(info["clinic"], info["faqs"], doctors, service.now()), clinic_client)
    return session, agent, fake, state


async def test_booking_conversation(clinic_client, service):
    steps = [
        {"tool": "check_availability", "args": {"doctor_or_specialty": "dermatologist", "date": "2026-12-03"}},
        {"text": "Dr. Arjun Singh has 11 AM or 11:20 AM tomorrow. Which works?"},
        {"tool": "book_appointment", "args": {"doctor_id": "dr-arjun-singh", "date": "2026-12-03", "time": "11:00",
                                              "patient_name": "Rahul Sharma", "phone": "98765 43210", "reason": "rash"}},
        {"text": "You're booked. Your reference is ..."},
    ]
    session, agent, fake, state = await make_session(clinic_client, steps, service)
    async with session:
        await session.start(agent)
        r1 = await session.run(user_input="I need a skin doctor tomorrow")
        r1.expect.next_event().is_function_call(name="check_availability")
        out = r1.expect.next_event().is_function_call_output()
        assert "11 AM (11:00)" in out.event().item.output
        r1.expect.next_event().is_message(role="assistant")

        r2 = await session.run(user_input="11 is fine, Rahul Sharma, 98765 43210, yes book it")
        r2.expect.next_event().is_function_call(name="book_appointment")
        out = r2.expect.next_event().is_function_call_output()
        assert '"status": "booked"' in out.event().item.output or "booked" in out.event().item.output

    appts = service.find_appointments("9876543210")
    assert len(appts) == 1 and appts[0]["doctor_id"] == "dr-arjun-singh" and appts[0]["time"] == "11:00"
    assert state.recorder.outcome() == "booked"
    # PII learned during the call is scrubbed from the stored transcript
    joined = " ".join(t["text"] for t in state.recorder.summary()["transcript"])
    assert "98765 43210" not in joined and "Rahul" not in joined
    # the system prompt carries the date calendar and doctor ids
    system = fake.seen_contexts[0].items[0].text_content
    assert "2026-12-03 (tomorrow)" in system and "dr-arjun-singh" in system


async def test_slot_taken_error_reaches_llm_with_alternatives(clinic_client, service):
    service.book("dr-ananya-rao", "2026-12-03", "10:00", "Someone Else", "9000000001")
    steps = [
        {"tool": "book_appointment", "args": {"doctor_id": "dr-ananya-rao", "date": "2026-12-03", "time": "10:00",
                                              "patient_name": "Meera Joshi", "phone": "9123456780"}},
        {"text": "Sorry, that time was just taken. I can do 9:45 or 10:15."},
    ]
    session, agent, _, _ = await make_session(clinic_client, steps, service)
    async with session:
        await session.start(agent)
        r = await session.run(user_input="book 10 am tomorrow with Dr Rao, Meera Joshi 9123456780")
        r.expect.next_event().is_function_call(name="book_appointment")
        out = r.expect.next_event().is_function_call_output(is_error=True)
        assert "no longer available" in out.event().item.output
        assert "Alternatives you can offer" in out.event().item.output


async def test_reschedule_and_cancel_conversation(clinic_client, service):
    ref = service.book("dr-ananya-rao", "2026-12-03", "10:00", "Rahul Sharma", "9876543210")["ref"]
    steps = [
        {"tool": "find_appointments", "args": {"phone": "9876543210"}},
        {"text": "I see your appointment with Dr. Ananya Rao tomorrow at 10 AM."},
        {"tool": "reschedule_appointment", "args": {"reference": ref, "phone": "9876543210",
                                                    "new_date": "2026-12-04", "new_time": "09:30"}},
        {"text": "Done, moved to Friday 9:30 AM."},
        {"tool": "cancel_appointment", "args": {"reference": ref, "phone": "9876543210"}},
        {"text": "It's cancelled."},
    ]
    session, agent, _, state = await make_session(clinic_client, steps, service)
    async with session:
        await session.start(agent)
        r = await session.run(user_input="I want to move my appointment, my number is 9876543210")
        r.expect.next_event().is_function_call(name="find_appointments")
        assert ref in r.expect.next_event().is_function_call_output().event().item.output
        r = await session.run(user_input="Friday 9:30 please")
        r.expect.next_event().is_function_call(name="reschedule_appointment")
        r.expect.next_event().is_function_call_output(is_error=False)
        r = await session.run(user_input="Actually cancel it")
        r.expect.next_event().is_function_call(name="cancel_appointment")
        r.expect.next_event().is_function_call_output(is_error=False)
    assert service.find_appointments("9876543210") == []
    assert [a["action"] for a in state.recorder.actions] == ["rescheduled", "cancelled"]


async def test_phone_call_uses_caller_id(clinic_client, service):
    steps = [
        {"tool": "find_appointments", "args": {}},
        {"text": "You have no upcoming appointments."},
    ]
    session, agent, _, _ = await make_session(clinic_client, steps, service, caller_phone="+919876543210")
    async with session:
        await session.start(agent)
        r = await session.run(user_input="Do I have any appointments? Use this number.")
        r.expect.next_event().is_function_call(name="find_appointments")
        assert "No upcoming appointments" in r.expect.next_event().is_function_call_output().event().item.output


async def test_missing_phone_asks_caller(clinic_client, service):
    steps = [{"tool": "find_appointments", "args": {}}, {"text": "Could you tell me your mobile number?"}]
    session, agent, _, _ = await make_session(clinic_client, steps, service)
    async with session:
        await session.start(agent)
        r = await session.run(user_input="find my booking")
        r.expect.next_event().is_function_call(name="find_appointments")
        out = r.expect.next_event().is_function_call_output(is_error=True)
        assert "Ask the caller" in out.event().item.output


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
            out = r.expect.next_event().is_function_call_output(is_error=True)
            assert "080 4000 1234" in out.event().item.output


@pytest.mark.parametrize(
    "text,lang",
    [("Sure, let me check.", "en"), ("जी हाँ, मैं देखती हूँ", "hi"), ("Dr. Rao के साथ कल सुबह", "hi"), ("123", None)],
)
def test_detect_language(text, lang):
    assert detect_language(text) == lang
