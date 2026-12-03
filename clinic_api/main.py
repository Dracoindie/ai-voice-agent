"""FastAPI app: clinic data, booking endpoints for the agent, call tokens for the
browser, and read-only dashboard endpoints.

Run:  uvicorn clinic_api.main:app --reload --port 8000
Docs: http://localhost:8000/docs
"""

from __future__ import annotations

import json
import logging
import secrets
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from mcp.server.transport_security import TransportSecuritySettings

from improvement.loop import ImprovementError, ImprovementLoop
from shared.config import ROOT, get_settings
from shared.kb import get_kb
from shared.pii import install_log_redaction

from .crypto import Vault
from .db import Database, load_clinic_config, seed_from_config
from .mcp_server import build_mcp
from .ops import Faults, Handoffs, Idempotency, KBGaps, Settings
from .schemas import (
    BookRequest,
    CallFinish,
    CallStart,
    CancelRequest,
    Decision,
    DraftUpdate,
    FaultRequest,
    GapRequest,
    HandoffRequest,
    HandoffUpdate,
    LookupRequest,
    RescheduleRequest,
    SessionRequest,
    SessionResponse,
    StaffRequest,
    VerifyRequest,
)
from . import sample_data
from .security import RateLimiter, require_agent_key, require_dashboard_token
from .service import ClinicError, ClinicService

log = logging.getLogger("clinic_api")

DEMO_PATIENTS = [
    # (name, phone, doctor, reason). Used by the demo script in the README.
    ("Rahul Sharma", "9876543210", "dr-ananya-rao", "fever and cough"),
    ("Meera Joshi", "9123456780", "dr-arjun-singh", "skin rash"),
    ("Imran Khan", "9988776655", "dr-vikram-mehta", "routine heart check-up"),
]


def build_service(database_path: str | None = None, now_fn=None) -> ClinicService:
    settings = get_settings()
    db = Database(database_path or settings.database_path)
    db.init_schema()
    config = load_clinic_config(settings.clinic_config_path)
    seed_from_config(db, config)
    return ClinicService(db, Vault(settings.data_secret), config, settings.timezone, now_fn=now_fn)


def seed_demo_appointments(service: ClinicService) -> None:
    conn = service.db.connect()
    if conn.execute("SELECT COUNT(*) FROM appointments").fetchone()[0] > 0:
        return
    for name, phone, doctor, reason in DEMO_PATIENTS:
        avail = service.availability(doctor, (service.today() + timedelta(days=1)).isoformat(), days=10)
        if not avail["results"]:
            continue
        first = avail["results"][0]
        slot = first["slots"][len(first["slots"]) // 2]
        service.book(doctor, first["date"], slot, name, phone, reason, channel="api")
    log.info("seeded %d demo appointments", len(DEMO_PATIENTS))


def _init_state(app: FastAPI) -> None:
    service = app.state.service
    settings = get_settings()
    app.state.idem = Idempotency(service)
    app.state.settings = Settings(service)
    app.state.handoffs = Handoffs(service, app.state.settings)
    app.state.gaps = KBGaps(service)
    kb_dir = getattr(app.state, "kb_dir", None) or get_kb().directory
    app.state.loop = ImprovementLoop(
        service,
        kb_dir,
        getattr(app.state, "versions_dir", None) or Path(settings.database_path).parent / "kb_versions",
        getattr(app.state, "regressions_path", None) or ROOT / "tests" / "regressions" / "kb_regressions.json",
    )


def create_app(service: ClinicService | None = None) -> FastAPI:
    settings = get_settings()
    install_log_redaction(configure_basic=True)

    mcp = build_mcp(lambda: app.state.service, on_gap=lambda q, score: app.state.gaps.log(q, score, None),
                    get_idem=lambda: app.state.idem)
    # DNS-rebinding protection is off because every /mcp request must carry the agent key.
    mcp_app = mcp.streamable_http_app(
        stateless_http=True, json_response=True, streamable_http_path="/",
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        settings.warn_insecure_defaults()
        fresh = app.state.service is None
        if fresh:
            app.state.service = build_service()
            if settings.seed_demo_data:
                seed_demo_appointments(app.state.service)
        _init_state(app)
        if fresh and settings.seed_demo_data and settings.seed_sample_data:
            n = sample_data.seed(app.state.service, app.state.handoffs, app.state.gaps)
            if n:
                log.info("added %d sample calls (marked as sample data; clear them from the dashboard)", n)
        async with mcp.session_manager.run():
            yield

    app = FastAPI(
        title="Clinic Voice Agent API",
        version="1.0.0",
        description="Doctors, slots and bookings for the clinic voice receptionist.",
        lifespan=lifespan,
    )
    app.state.service = service
    app.state.faults = Faults()
    limiter = RateLimiter(settings.session_rate_limit_per_min)
    if service is not None:
        _init_state(app)

    @app.middleware("http")
    async def mcp_auth(request: Request, call_next):
        # The MCP endpoint is for the agent and trusted tools: same key as the agent.
        if request.url.path.startswith("/mcp"):
            import hmac

            key = request.headers.get("x-agent-key", "")
            if not key or not hmac.compare_digest(key, get_settings().agent_api_key):
                return JSONResponse({"detail": "missing or invalid X-Agent-Key"}, status_code=401)
        return await call_next(request)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_origin_regex=settings.cors_origin_regex or None,
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Content-Type", "Authorization"],
    )

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(ClinicError)
    async def clinic_error_handler(_: Request, exc: ClinicError) -> JSONResponse:
        return JSONResponse(status_code=exc.status, content=exc.to_dict())

    def svc(request: Request) -> ClinicService:
        return request.app.state.service

    # ------------------------------------------------------------ public
    @app.get("/health")
    def health(request: Request) -> dict[str, Any]:
        s = svc(request)
        s.db.connect().execute("SELECT 1")
        return {
            "status": "ok",
            "clinic": s.clinic.get("name"),
            "clinic_time": s.now().isoformat(timespec="minutes"),
            "voice_keys_missing": settings.missing_voice_keys(),
        }

    @app.get("/api/clinic")
    def clinic(request: Request) -> dict[str, Any]:
        info = svc(request).clinic_info()
        kb = get_kb()
        info["knowledge_base"] = sorted({p.source for p in kb.passages})
        return info

    @app.get("/api/kb/search")
    def kb_search(q: str = Query(min_length=2, max_length=300)) -> dict[str, Any]:
        return get_kb().answer(q)

    @app.get("/api/doctors")
    def doctors(request: Request, q: str | None = Query(default=None, max_length=60)) -> list[dict[str, Any]]:
        s = svc(request)
        return s.match_doctors(q) if q else s.list_doctors()

    @app.get("/api/availability")
    def availability(
        request: Request,
        doctor: str | None = Query(default=None, max_length=60),
        date: str | None = Query(default=None, max_length=40),
        time_of_day: str | None = Query(default=None, max_length=20),
        days: int = Query(default=7, ge=1, le=14),
    ) -> dict[str, Any]:
        return svc(request).availability(doctor, date, time_of_day, days)

    @app.post("/api/session", response_model=SessionResponse)
    def create_session(request: Request, body: SessionRequest | None = None) -> SessionResponse:
        """Mint a short-lived LiveKit token for a browser call and dispatch the agent."""
        limiter.check(request.client.host if request.client else "unknown")
        if not (settings.livekit_url and settings.livekit_api_key and settings.livekit_api_secret):
            raise HTTPException(503, "LiveKit is not configured: set LIVEKIT_URL, LIVEKIT_API_KEY and LIVEKIT_API_SECRET in .env")
        from livekit import api

        body = body or SessionRequest()
        room = f"clinic-{secrets.token_hex(6)}"
        identity = f"caller-{secrets.token_hex(4)}"
        token = (
            api.AccessToken(settings.livekit_api_key, settings.livekit_api_secret)
            .with_identity(identity)
            .with_name("Caller")
            .with_ttl(timedelta(minutes=15))
            .with_attributes({"preferred_language": body.language})
            .with_metadata(json.dumps({"preferred_language": body.language}))
            .with_grants(
                api.VideoGrants(
                    room_join=True, room=room, can_publish=True, can_subscribe=True, can_publish_data=True
                )
            )
            .with_room_config(
                api.RoomConfiguration(
                    agents=[api.RoomAgentDispatch(agent_name=settings.agent_name, metadata=json.dumps({"preferred_language": body.language}))],
                    empty_timeout=60,
                    max_participants=4,
                )
            )
            .to_jwt()
        )
        return SessionResponse(
            server_url=settings.livekit_url, participant_token=token, room_name=room, participant_identity=identity
        )

    # ------------------------------------------------- agent (authenticated)
    agent_only = [Depends(require_agent_key)]

    async def guarded(request: Request, target: str, key: str | None, endpoint: str, fn) -> JSONResponse:
        """Run a write with idempotency (a retry with the same key gets the stored
        result) and the fault injection used for failure/recovery demos."""
        st = request.app.state
        cached = st.idem.get(key)
        if cached:
            return JSONResponse(cached[1], status_code=cached[0], headers={"Idempotent-Replay": "true"})
        mode = st.faults.take(target)
        if mode == "error":
            raise HTTPException(503, "simulated outage (fault injection)")
        if mode == "timeout":
            await st.faults.sleep()
            raise HTTPException(504, "simulated timeout (fault injection)")
        try:
            result, status = await run_in_threadpool(fn), 200
        except ClinicError as e:
            result, status = e.to_dict(), e.status
        st.idem.put(key, endpoint, status, result)
        if mode == "timeout_after_commit":
            await st.faults.sleep()  # committed, but the caller's client has already timed out
        return JSONResponse(result, status_code=status)

    @app.post("/api/appointments", dependencies=agent_only)
    async def book(request: Request, body: BookRequest) -> JSONResponse:
        s = svc(request)
        return await guarded(request, "book", body.idempotency_key, "book", lambda: s.book(
            body.doctor_id, body.date, body.time, body.patient_name, body.phone, body.reason, body.channel, body.call_id
        ))

    @app.post("/api/appointments/lookup", dependencies=agent_only)
    def lookup(request: Request, body: LookupRequest) -> dict[str, Any]:
        # Phone AND name must match: a phone number alone never reveals bookings.
        found = svc(request).verify_identity(body.phone, body.patient_name)
        return {"appointments": found, "count": len(found)}

    @app.post("/api/identity/verify", dependencies=agent_only)
    async def verify_identity(request: Request, body: VerifyRequest) -> dict[str, Any]:
        mode = request.app.state.faults.take("verify")
        if mode == "error":
            raise HTTPException(503, "simulated outage (fault injection)")
        if mode in {"timeout", "timeout_after_commit"}:
            await request.app.state.faults.sleep()
        found = svc(request).verify_identity(body.phone, body.patient_name)
        return {"verified": True, "appointments": found}

    @app.get("/api/appointments/{ref}/status", dependencies=agent_only)
    def appointment_status(request: Request, ref: str, phone: str = Query(min_length=7, max_length=25)) -> dict[str, Any]:
        return svc(request).appointment_status(ref, phone)

    @app.post("/api/appointments/{ref}/reschedule", dependencies=agent_only)
    async def reschedule(request: Request, ref: str, body: RescheduleRequest) -> JSONResponse:
        s = svc(request)
        return await guarded(request, "reschedule", body.idempotency_key, "reschedule", lambda: s.reschedule(
            ref, body.phone, body.new_date, body.new_time, body.new_doctor_id, body.call_id, body.patient_name
        ))

    @app.post("/api/appointments/{ref}/cancel", dependencies=agent_only)
    async def cancel(request: Request, ref: str, body: CancelRequest) -> JSONResponse:
        s = svc(request)
        return await guarded(request, "cancel", body.idempotency_key, "cancel", lambda: s.cancel(
            ref, body.phone, body.reason, body.call_id, body.patient_name
        ))

    # ---- human handoff
    @app.get("/api/staff", dependencies=agent_only)
    def staff_status(request: Request) -> dict[str, Any]:
        return request.app.state.handoffs.staff_status()

    @app.post("/api/handoffs", dependencies=agent_only)
    def create_handoff(request: Request, body: HandoffRequest) -> dict[str, Any]:
        return request.app.state.handoffs.create(body.call_id, body.reason, body.summary, body.phone, body.status)

    @app.post("/api/handoffs/{ticket}", dependencies=agent_only)
    def update_handoff(request: Request, ticket: str, body: HandoffUpdate) -> dict[str, Any]:
        return request.app.state.handoffs.update_status(ticket, body.status)

    # ---- knowledge-base gaps (questions the KB couldn't answer)
    @app.post("/api/kb/gaps", dependencies=agent_only)
    def log_gap(request: Request, body: GapRequest) -> dict[str, str]:
        request.app.state.gaps.log(body.query, body.best_score, body.call_id)
        return {"status": "ok"}

    # ---- fault injection (demo / tests)
    @app.post("/api/admin/faults", dependencies=agent_only)
    def set_fault(request: Request, body: FaultRequest) -> dict[str, Any]:
        try:
            if body.delay_s is not None:
                request.app.state.faults.delay_s = body.delay_s
            return request.app.state.faults.set(body.target, body.mode, body.count)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    @app.delete("/api/admin/faults", dependencies=agent_only)
    def clear_faults(request: Request) -> dict[str, Any]:
        request.app.state.faults.clear()
        return {}

    @app.post("/api/calls/{call_id}/start", dependencies=agent_only)
    def call_start(request: Request, call_id: str, body: CallStart) -> dict[str, str]:
        svc(request).start_call(call_id[:80], body.channel, body.language)
        return {"status": "ok"}

    @app.post("/api/calls/{call_id}/finish", dependencies=agent_only)
    def call_finish(request: Request, call_id: str, body: CallFinish) -> dict[str, str]:
        svc(request).finish_call(call_id[:80], body.model_dump())
        return {"status": "ok"}

    # --------------------------------------------------------- dashboard
    dash = [Depends(require_dashboard_token)]

    @app.delete("/api/dashboard/sample-data", dependencies=dash)
    def clear_sample_data(request: Request) -> dict[str, Any]:
        return {"removed": sample_data.reset(svc(request))}

    @app.get("/api/dashboard/stats", dependencies=dash)
    def stats(request: Request) -> dict[str, Any]:
        return svc(request).stats()

    @app.get("/api/dashboard/appointments", dependencies=dash)
    def appointments(
        request: Request,
        status: str | None = Query(default=None, pattern="^(booked|cancelled)$"),
        upcoming: bool = False,
    ) -> list[dict[str, Any]]:
        return svc(request).list_appointments(status, upcoming)

    @app.get("/api/dashboard/calls", dependencies=dash)
    def calls(request: Request, limit: int = Query(default=50, ge=1, le=200)) -> list[dict[str, Any]]:
        return svc(request).list_calls(limit)

    @app.get("/api/dashboard/calls/{call_id}", dependencies=dash)
    def call_detail(request: Request, call_id: str) -> dict[str, Any]:
        return svc(request).get_call(call_id)

    @app.get("/api/dashboard/handoffs", dependencies=dash)
    def handoffs(request: Request) -> dict[str, Any]:
        st = request.app.state
        return {"staff": st.handoffs.staff_status(), "handoffs": st.handoffs.list()}

    @app.post("/api/dashboard/staff", dependencies=dash)
    def set_staff(request: Request, body: StaffRequest) -> dict[str, Any]:
        st = request.app.state
        st.settings.set("staff_online", "true" if body.online else "false")
        return st.handoffs.staff_status()

    @app.post("/api/dashboard/handoffs/{ticket}/resolve", dependencies=dash)
    def resolve_handoff(request: Request, ticket: str) -> dict[str, Any]:
        return request.app.state.handoffs.update_status(ticket, "resolved")

    # ---- self-improving loop (every change needs a named human approval)
    def loop_call(fn, *args):
        try:
            return fn(*args)
        except ImprovementError as e:
            raise HTTPException(400, str(e)) from e

    @app.get("/api/improve", dependencies=dash)
    def improve_overview(request: Request) -> dict[str, Any]:
        loop: ImprovementLoop = request.app.state.loop
        return {
            "themes": loop.analyze(),
            "improvements": loop.list(),
            "versions": loop.versions(),
            "current_version": loop.current_version(),
            "gaps": request.app.state.gaps.list(50),
        }

    @app.post("/api/improve/propose", dependencies=dash)
    def improve_propose(request: Request) -> list[dict[str, Any]]:
        return request.app.state.loop.propose_all()

    @app.post("/api/improve/{imp_id}/draft", dependencies=dash)
    def improve_draft(request: Request, imp_id: int, body: DraftUpdate) -> dict[str, Any]:
        return loop_call(request.app.state.loop.update_draft, imp_id, body.answer, body.title)

    @app.post("/api/improve/{imp_id}/validate", dependencies=dash)
    def improve_validate(request: Request, imp_id: int) -> dict[str, Any]:
        return loop_call(request.app.state.loop.validate, imp_id)

    @app.post("/api/improve/{imp_id}/approve", dependencies=dash)
    def improve_approve(request: Request, imp_id: int, body: Decision) -> dict[str, Any]:
        return loop_call(request.app.state.loop.approve, imp_id, body.approver)

    @app.post("/api/improve/{imp_id}/reject", dependencies=dash)
    def improve_reject(request: Request, imp_id: int, body: Decision) -> dict[str, Any]:
        return loop_call(request.app.state.loop.reject, imp_id, body.approver)

    @app.post("/api/improve/rollback/{version}", dependencies=dash)
    def improve_rollback(request: Request, version: int, body: Decision) -> dict[str, Any]:
        return loop_call(request.app.state.loop.rollback, version, body.approver)

    app.mount("/mcp", mcp_app)

    return app


app = create_app()
