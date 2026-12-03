from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class BookRequest(BaseModel):
    doctor_id: str = Field(min_length=2, max_length=60)
    date: str = Field(min_length=3, max_length=40)
    time: str = Field(min_length=1, max_length=20)
    patient_name: str = Field(min_length=2, max_length=80)
    phone: str = Field(min_length=7, max_length=25)
    reason: str = Field(default="", max_length=200)
    channel: Literal["web", "phone", "api", "console", "sim"] = "api"
    call_id: str | None = Field(default=None, max_length=80)
    idempotency_key: str | None = Field(default=None, max_length=120)


class LookupRequest(BaseModel):
    phone: str = Field(min_length=7, max_length=25)
    patient_name: str = Field(min_length=2, max_length=80)


class VerifyRequest(BaseModel):
    phone: str = Field(min_length=7, max_length=25)
    patient_name: str = Field(min_length=2, max_length=80)


class RescheduleRequest(BaseModel):
    phone: str = Field(min_length=7, max_length=25)
    patient_name: str = Field(min_length=2, max_length=80)
    idempotency_key: str | None = Field(default=None, max_length=120)
    new_date: str = Field(min_length=3, max_length=40)
    new_time: str = Field(min_length=1, max_length=20)
    new_doctor_id: str | None = Field(default=None, max_length=60)
    call_id: str | None = Field(default=None, max_length=80)


class CancelRequest(BaseModel):
    phone: str = Field(min_length=7, max_length=25)
    patient_name: str = Field(min_length=2, max_length=80)
    idempotency_key: str | None = Field(default=None, max_length=120)
    reason: str = Field(default="", max_length=200)
    call_id: str | None = Field(default=None, max_length=80)


class CallStart(BaseModel):
    channel: Literal["web", "phone", "console", "sim"] = "web"
    language: str | None = Field(default=None, max_length=10)


class CallFinish(BaseModel):
    model_config = {"extra": "allow"}

    channel: str = "web"
    started_at: str | None = None
    ended_at: str | None = None
    duration_s: float | None = None
    language: str | None = None
    outcome: str | None = None
    transcript: list[dict[str, Any]] = Field(default_factory=list)


class SessionRequest(BaseModel):
    language: Literal["auto", "en", "hi"] = "auto"


class SessionResponse(BaseModel):
    server_url: str
    participant_token: str
    room_name: str
    participant_identity: str


class HandoffRequest(BaseModel):
    call_id: str | None = Field(default=None, max_length=80)
    reason: str = Field(min_length=2, max_length=200)
    summary: str = Field(min_length=10, max_length=1000)
    phone: str | None = Field(default=None, max_length=25)
    status: Literal["transferred", "staff_notified", "transfer_failed", "callback_requested"]


class HandoffUpdate(BaseModel):
    status: Literal["transferred", "staff_notified", "transfer_failed", "callback_requested", "resolved"]


class GapRequest(BaseModel):
    query: str = Field(min_length=2, max_length=300)
    best_score: float = 0.0
    call_id: str | None = Field(default=None, max_length=80)


class FaultRequest(BaseModel):
    target: str = Field(max_length=20)
    mode: str = Field(max_length=30)
    count: int = Field(default=1, ge=1, le=20)
    delay_s: float | None = Field(default=None, ge=0.05, le=30)


class StaffRequest(BaseModel):
    online: bool


class DraftUpdate(BaseModel):
    title: str | None = Field(default=None, max_length=120)
    answer: str = Field(min_length=10, max_length=1500)


class Decision(BaseModel):
    approver: str = Field(min_length=2, max_length=60)
    note: str = Field(default="", max_length=300)
