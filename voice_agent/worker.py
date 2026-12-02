"""LiveKit worker: one AgentSession per call (browser or phone)."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from livekit import rtc
from livekit.agents import (
    AgentServer,
    AgentSession,
    AudioConfig,
    BackgroundAudioPlayer,
    BuiltinAudioClip,
    JobContext,
    JobProcess,
    room_io,
)
from livekit.agents.beta.tools import EndCallTool
from livekit.plugins import silero

from shared.config import get_settings
from shared.pii import Redactor, install_log_redaction, mask_phone

from .call_metrics import CallRecorder
from .clinic_client import ClinicClient
from .prompts import build_instructions, greeting
from .providers import build_stack
from .receptionist import CallState, Receptionist

log = logging.getLogger("voice_agent")


def prewarm(proc: JobProcess) -> None:
    # Loaded once per worker process so calls start without model-loading delay.
    proc.userdata["vad"] = silero.VAD.load(min_silence_duration=0.35)


server = AgentServer(setup_fnc=prewarm)


def _turn_detector() -> Any:
    """Context-aware end-of-turn model (supports English and Hindi). Falls back
    to plain VAD + endpointing if it can't be loaded."""
    try:
        from livekit.agents.inference import TurnDetector

        return TurnDetector()
    except Exception as e:  # pragma: no cover - depends on local model files
        log.warning("turn detector unavailable (%s); using VAD endpointing", e)
        return None


def _noise_cancellation(enabled: bool):
    if not enabled:
        return None
    try:
        from livekit.plugins import noise_cancellation
    except ImportError:  # pragma: no cover
        return None

    def select(params: room_io.NoiseCancellationParams):
        kind = getattr(params.participant, "kind", None)
        if kind == rtc.ParticipantKind.PARTICIPANT_KIND_SIP:
            return noise_cancellation.BVCTelephony()
        return noise_cancellation.BVC()

    return select


def _preferred_language(ctx: JobContext, participant: rtc.RemoteParticipant) -> str:
    lang = (participant.attributes or {}).get("preferred_language")
    if not lang:
        try:
            lang = json.loads(ctx.job.metadata or "{}").get("preferred_language")
        except (ValueError, AttributeError):
            lang = None
    return lang if lang in {"en", "hi", "auto"} else "auto"


def _local_clinic_config(path: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    doctors = [
        {**d, "schedule": "; ".join(f"{day} {', '.join(r)}" for day, r in d.get("hours", {}).items())}
        for d in cfg.get("doctors", [])
    ]
    return {"clinic": cfg.get("clinic", {}), "faqs": cfg.get("faqs", [])}, doctors


@server.rtc_session(agent_name=get_settings().agent_name)
async def entrypoint(ctx: JobContext) -> None:
    install_log_redaction()
    s = get_settings()
    missing = s.missing_voice_keys()
    if missing:
        log.error("missing keys in .env: %s", ", ".join(missing))

    console = ctx.is_fake_job()  # `python -m voice_agent console`: local mic, no room participant
    if console:
        channel, preferred, caller_phone, is_phone = "console", "auto", None, False
        call_id = f"console-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    else:
        await ctx.connect()
        participant = await ctx.wait_for_participant()
        is_phone = participant.kind == rtc.ParticipantKind.PARTICIPANT_KIND_SIP
        channel = "phone" if is_phone else "web"
        preferred = _preferred_language(ctx, participant)
        caller_phone = (participant.attributes or {}).get("sip.phoneNumber") if is_phone else None
        call_id = ctx.room.name
    start_language = "hi" if preferred == "hi" else "en"

    redactor = Redactor()
    if caller_phone:
        redactor.add(caller_phone)

    clinic = ClinicClient(s.api_base_url, s.agent_api_key)
    try:
        info = await clinic.clinic_info()
        doctors = await clinic.doctors()
        await clinic.call_started(call_id, channel, preferred)
    except Exception as e:
        # Keep the call alive: answer FAQs from the local config; booking tools will
        # tell the caller the system is down instead of the call going silent.
        log.error("clinic API unreachable at %s (%s); using local clinic config", s.api_base_url, type(e).__name__)
        info, doctors = _local_clinic_config(s.clinic_config_path)
    clinic_cfg = info.get("clinic", {})

    stack = build_stack(s, start_language)
    recorder = CallRecorder(call_id, channel, redactor, stack.models, multilingual_stt=s.stt_language == "multi")
    recorder.languages.add(start_language)
    state = CallState(
        call_id=call_id,
        channel=channel,
        language=start_language,
        caller_phone=caller_phone,
        clinic_phone=clinic_cfg.get("phone", ""),
        redactor=redactor,
        recorder=recorder,
        set_tts_language=stack.set_language,
    )

    instructions = build_instructions(
        clinic_cfg,
        info.get("faqs", []),
        doctors,
        datetime.now(ZoneInfo(s.timezone)),
        caller_phone_last4=mask_phone(caller_phone)[-4:] if caller_phone else None,
        preferred_language=preferred,
    )

    session: AgentSession[CallState] = AgentSession(
        userdata=state,
        stt=stack.stt,
        llm=stack.llm,
        tts=stack.tts,
        vad=ctx.proc.userdata["vad"],
        turn_handling={
            "turn_detection": _turn_detector(),
            "endpointing": {"min_delay": 0.4, "max_delay": 2.5},
            # Barge-in: the caller can talk over the agent at any time. Short noises
            # ("hmm", a cough) that turn out not to be speech resume the agent.
            "interruption": {
                "enabled": True,
                "min_duration": 0.4,
                "resume_false_interruption": True,
                "false_interruption_timeout": 1.0,
            },
            # Start thinking before the caller has fully finished their turn.
            "preemptive_generation": {"enabled": True},
        },
        max_tool_steps=4,
        user_away_timeout=20.0,
    )
    recorder.attach(session)

    @session.on("user_input_transcribed")
    def _on_transcript(ev) -> None:
        if ev.is_final and getattr(ev, "language", None):
            code = str(ev.language).split("-")[0].lower()
            if code in {"hi", "en"}:
                recorder.languages.add(code)

    away_count = 0

    @session.on("user_state_changed")
    def _on_user_state(ev) -> None:
        # The caller went quiet: check in, and hang up politely after a second silence.
        nonlocal away_count
        if ev.new_state != "away":
            return
        away_count += 1
        if away_count == 1:
            session.generate_reply(
                instructions="The caller has been silent. Briefly ask if they are still there, in the language of the call."
            )
        elif away_count == 2:
            async def _goodbye() -> None:
                await session.generate_reply(
                    instructions="The caller is still silent. Say a short goodbye and that they can call back anytime.",
                    allow_interruptions=False,
                )
                session.shutdown()

            asyncio.create_task(_goodbye())

    async def _report() -> None:
        try:
            summary = recorder.summary(session.usage, ",".join(sorted(recorder.languages)))
            await clinic.call_finished(call_id, summary)
            log.info(
                "call %s finished: outcome=%s turns=%d p50=%sms cost=$%s",
                call_id, summary["outcome"], summary["turn_count"],
                summary["latency"]["e2e_ms_p50"], summary["cost"]["total_usd"],
            )
        except Exception:
            log.exception("could not store call summary")
        finally:
            await clinic.aclose()

    ctx.add_shutdown_callback(_report)

    agent = Receptionist(
        instructions=instructions,
        clinic=clinic,
        tools=[EndCallTool(ignore_on_enter=True, end_instructions="Say a short, warm goodbye.")],
    )

    await session.start(
        agent=agent,
        room=ctx.room,
        room_options=room_io.RoomOptions(
            audio_input=room_io.AudioInputOptions(noise_cancellation=_noise_cancellation(s.noise_cancellation)),
            close_on_disconnect=True,
            delete_room_on_close=True,
        ),
    )

    if s.thinking_sound and not console:
        # Soft keyboard typing while a tool call (availability lookup, booking) runs,
        # like a receptionist checking the system.
        background = BackgroundAudioPlayer(
            thinking_sound=[
                AudioConfig(BuiltinAudioClip.KEYBOARD_TYPING, volume=0.35),
                AudioConfig(BuiltinAudioClip.KEYBOARD_TYPING2, volume=0.3),
            ]
        )
        await background.start(room=ctx.room, agent_session=session)

    # A fixed greeting is spoken straight away, no LLM round trip needed.
    session.say(greeting(clinic_cfg, start_language), allow_interruptions=True)

    async def _max_duration() -> None:
        await asyncio.sleep(s.max_call_minutes * 60)
        log.info("call %s reached the %d minute limit", call_id, s.max_call_minutes)
        handle = session.say(
            "I'm sorry, we've reached the time limit for this call. Please call again if you need anything else. Goodbye!"
            if state.language == "en"
            else "माफ़ कीजिए, इस कॉल का समय पूरा हो गया है। ज़रूरत हो तो दोबारा कॉल करें। धन्यवाद!",
            allow_interruptions=False,
        )
        await handle
        session.shutdown()

    limit_task = asyncio.create_task(_max_duration())

    async def _cancel_limit() -> None:
        limit_task.cancel()

    ctx.add_shutdown_callback(_cancel_limit)
