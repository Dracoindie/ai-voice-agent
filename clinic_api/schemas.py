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
    channel: Literal["web", "phone", "api"] = "api"
    call_id: str | None = Field(default=None, max_length=80)


class LookupRequest(BaseModel):
    phone: str = Field(min_length=7, max_length=25)


class RescheduleRequest(BaseModel):
    phone: str = Field(min_length=7, max_length=25)
    new_date: str = Field(min_length=3, max_length=40)
    new_time: str = Field(min_length=1, max_length=20)
    new_doctor_id: str | None = Field(default=None, max_length=60)
    call_id: str | None = Field(default=None, max_length=80)


class CancelRequest(BaseModel):
    phone: str = Field(min_length=7, max_length=25)
    reason: str = Field(default="", max_length=200)
    call_id: str | None = Field(default=None, max_length=80)


class CallStart(BaseModel):
    channel: Literal["web", "phone", "console"] = "web"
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
