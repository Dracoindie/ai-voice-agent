from __future__ import annotations

import os
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Tests never touch real providers or a real .env.
for key in ["LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET", "DEEPGRAM_API_KEY", "GROQ_API_KEY",
            "CARTESIA_API_KEY", "ELEVEN_API_KEY", "DASHBOARD_TOKEN"]:
    os.environ[key] = ""
os.environ["AGENT_API_KEY"] = "test-agent-key"
os.environ["DATA_ENCRYPTION_SECRET"] = "test-secret"
os.environ["SEED_DEMO_DATA"] = "false"

IST = ZoneInfo("Asia/Kolkata")
# Wednesday 2 December 2026, 9:00 AM clinic time
FIXED_NOW = datetime(2026, 12, 2, 9, 0, tzinfo=IST)
AGENT_HEADERS = {"X-Agent-Key": "test-agent-key"}


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock(FIXED_NOW)


@pytest.fixture
def service(tmp_path, clock):
    from shared.config import get_settings

    get_settings.cache_clear()
    from clinic_api.main import build_service

    return build_service(str(tmp_path / "clinic.db"), now_fn=clock)


@pytest.fixture
def app(service):
    from clinic_api.main import create_app

    return create_app(service)


@pytest.fixture
def client(app):
    from fastapi.testclient import TestClient

    with TestClient(app) as c:
        yield c


@pytest.fixture
async def clinic_client(app):
    """The agent's real ClinicClient, wired to the FastAPI app in-process (no network)."""
    import httpx

    from voice_agent.clinic_client import ClinicClient

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://clinic") as http:
        yield ClinicClient("http://clinic", "test-agent-key", client=http)


@pytest.fixture
def live_api(app):
    """The API on a real local port (for real client timeouts and the MCP client)."""
    import socket
    import threading
    import time

    import uvicorn

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=5)
