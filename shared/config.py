"""Settings shared by the API and the agent. Everything comes from the environment
(``.env`` at the repo root is loaded automatically). No secret is ever hard coded:
the only defaults are for local development and are flagged in the logs."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env", override=False)

log = logging.getLogger("config")

_DEV_AGENT_KEY = "dev-agent-key-change-me"
_DEV_SECRET = "dev-data-secret-change-me"


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _bool(name: str, default: bool) -> bool:
    v = os.getenv(name)
    if v is None or v.strip() == "":
        return default
    return v.strip().lower() in {"1", "true", "yes", "on"}


def _list(name: str, default: str) -> list[str]:
    return [x.strip() for x in _env(name, default).split(",") if x.strip()]


@dataclass(frozen=True)
class Settings:
    # LiveKit (voice transport)
    livekit_url: str = field(default_factory=lambda: _env("LIVEKIT_URL"))
    livekit_api_key: str = field(default_factory=lambda: _env("LIVEKIT_API_KEY"))
    livekit_api_secret: str = field(default_factory=lambda: _env("LIVEKIT_API_SECRET"))
    agent_name: str = field(default_factory=lambda: _env("AGENT_NAME", "clinic-receptionist"))

    # Model providers
    deepgram_api_key: str = field(default_factory=lambda: _env("DEEPGRAM_API_KEY"))
    groq_api_key: str = field(default_factory=lambda: _env("GROQ_API_KEY"))
    cartesia_api_key: str = field(default_factory=lambda: _env("CARTESIA_API_KEY"))
    elevenlabs_api_key: str = field(
        default_factory=lambda: _env("ELEVEN_API_KEY") or _env("ELEVENLABS_API_KEY")
    )

    # Groq retired the Llama 3.x models for free and developer accounts in August 2026;
    # the GPT-OSS models are its named replacements and support tool calling.
    groq_model: str = field(default_factory=lambda: _env("GROQ_MODEL", "openai/gpt-oss-120b"))
    groq_fallback_model: str = field(
        default_factory=lambda: _env("GROQ_FALLBACK_MODEL", "openai/gpt-oss-20b")
    )
    # Routing: "auto" sends simple knowledge-base turns to the fast model and anything
    # that may change a booking to the strong one; "off" always uses GROQ_MODEL.
    llm_routing: str = field(default_factory=lambda: _env("LLM_ROUTING", "auto").lower())
    groq_fast_model: str = field(default_factory=lambda: _env("GROQ_FAST_MODEL", "openai/gpt-oss-20b"))
    stt_language: str = field(default_factory=lambda: _env("DEEPGRAM_LANGUAGE", "multi"))
    stt_model: str = field(default_factory=lambda: _env("DEEPGRAM_MODEL", "nova-3"))
    tts_provider: str = field(default_factory=lambda: _env("TTS_PROVIDER", "cartesia").lower())
    cartesia_model: str = field(default_factory=lambda: _env("CARTESIA_MODEL", "sonic-3"))
    cartesia_voice: str = field(default_factory=lambda: _env("CARTESIA_VOICE_ID"))
    cartesia_voice_hi: str = field(default_factory=lambda: _env("CARTESIA_VOICE_ID_HI"))
    elevenlabs_model: str = field(default_factory=lambda: _env("ELEVEN_MODEL", "eleven_flash_v2_5"))
    elevenlabs_voice: str = field(default_factory=lambda: _env("ELEVEN_VOICE_ID"))

    noise_cancellation: bool = field(default_factory=lambda: _bool("ENABLE_NOISE_CANCELLATION", True))
    # Browsers already suppress noise on the mic track; BVC on top costs agent CPU
    # (a lot on a small server) for little gain, so web calls skip it by default.
    noise_cancellation_web: bool = field(default_factory=lambda: _bool("ENABLE_NOISE_CANCELLATION_WEB", False))
    thinking_sound: bool = field(default_factory=lambda: _bool("ENABLE_THINKING_SOUND", True))
    max_call_minutes: int = field(default_factory=lambda: int(_env("MAX_CALL_MINUTES", "10")))
    # Knowledge-base and read-only tools come from the clinic MCP server (/mcp);
    # the agent falls back to built-in tools if it can't connect.
    use_mcp: bool = field(default_factory=lambda: _bool("USE_MCP", True))
    # Groq free tier: limits are per model, so calls are spread over these models.
    groq_extra_models: list[str] = field(default_factory=lambda: _list("GROQ_EXTRA_MODELS", ""))
    groq_tpm_limit: int = field(default_factory=lambda: int(_env("GROQ_TPM_LIMIT", "8000") or 8000))
    # How long a turn may wait for a rate-limited model before giving up (the caller hears a filler).
    llm_max_wait_s: float = field(default_factory=lambda: float(_env("LLM_MAX_WAIT_S", "8") or 8))
    # Conversation items sent to the LLM besides the system prompt (0 = send everything).
    history_max_items: int = field(default_factory=lambda: int(_env("HISTORY_MAX_ITEMS", "12") or 12))
    # Phone calls: transfer here when staff are available (E.164, e.g. +918040001234).
    human_transfer_number: str = field(default_factory=lambda: _env("HUMAN_TRANSFER_NUMBER"))

    # Clinic API
    api_base_url: str = field(default_factory=lambda: _env("API_BASE_URL", "http://localhost:8000").rstrip("/"))
    agent_api_key: str = field(default_factory=lambda: _env("AGENT_API_KEY", _DEV_AGENT_KEY))
    data_secret: str = field(default_factory=lambda: _env("DATA_ENCRYPTION_SECRET", _DEV_SECRET))
    dashboard_token: str = field(default_factory=lambda: _env("DASHBOARD_TOKEN"))
    database_path: str = field(
        default_factory=lambda: _env("DATABASE_PATH", str(ROOT / "data" / "clinic.db"))
    )
    clinic_config_path: str = field(
        default_factory=lambda: _env("CLINIC_CONFIG", str(ROOT / "clinic_api" / "clinic.json"))
    )
    timezone: str = field(default_factory=lambda: _env("CLINIC_TIMEZONE", "Asia/Kolkata"))
    seed_demo_data: bool = field(default_factory=lambda: _bool("SEED_DEMO_DATA", True))
    # Sample calls, bookings and tickets for a fresh dashboard (marked "Sample data"; never in reports)
    seed_sample_data: bool = field(default_factory=lambda: _bool("SEED_SAMPLE_DATA", True))
    # Costs are computed in US dollars (provider list prices) and shown in rupees at this rate
    usd_to_inr: float = field(default_factory=lambda: float(_env("USD_TO_INR", "88") or 88))
    cors_origins: list[str] = field(
        default_factory=lambda: _list("FRONTEND_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000")
    )
    # e.g. https://[a-z0-9-]+\.vercel\.app for a web app on Vercel (production and preview URLs)
    cors_origin_regex: str = field(default_factory=lambda: _env("FRONTEND_ORIGIN_REGEX"))
    session_rate_limit_per_min: int = field(
        default_factory=lambda: int(_env("SESSION_RATE_LIMIT_PER_MIN", "10"))
    )

    def warn_insecure_defaults(self) -> None:
        if self.agent_api_key == _DEV_AGENT_KEY:
            log.warning("AGENT_API_KEY is using the development default; set it in .env before deploying")
        if self.data_secret == _DEV_SECRET:
            log.warning("DATA_ENCRYPTION_SECRET is using the development default; set it in .env before deploying")
        if not self.dashboard_token:
            log.warning("DASHBOARD_TOKEN is empty, so the dashboard API is open to anyone who can reach this port; "
                        "set it in .env before exposing the API beyond localhost")

    def missing_voice_keys(self) -> list[str]:
        missing = []
        for name, val in [
            ("LIVEKIT_URL", self.livekit_url),
            ("LIVEKIT_API_KEY", self.livekit_api_key),
            ("LIVEKIT_API_SECRET", self.livekit_api_secret),
            ("DEEPGRAM_API_KEY", self.deepgram_api_key),
            ("GROQ_API_KEY", self.groq_api_key),
        ]:
            if not val:
                missing.append(name)
        if not (self.cartesia_api_key or self.elevenlabs_api_key or self.deepgram_api_key):
            missing.append("CARTESIA_API_KEY (or ELEVEN_API_KEY)")
        return missing


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
