import pytest

from tests.conftest import AGENT_HEADERS
from tests.jwt_helper import decode_unverified


def test_health_and_public_reads(client):
    h = client.get("/health").json()
    assert h["status"] == "ok" and "GROQ_API_KEY" in h["voice_keys_missing"]
    assert len(client.get("/api/doctors").json()) == 7
    assert client.get("/api/doctors", params={"q": "heart"}).json()[0]["id"] == "dr-vikram-mehta"
    info = client.get("/api/clinic").json()
    assert info["clinic"]["assistant_name"] == "Asha" and "clinic-basics.md" in info["knowledge_base"]
    kb = client.get("/api/kb/search", params={"q": "is there parking"}).json()
    assert kb["found"] and kb["results"][0]["source"].endswith(".md")
    assert client.get("/api/kb/search", params={"q": "who won the cricket match"}).json()["found"] is False
    avail = client.get("/api/availability", params={"doctor": "ENT", "date": "tomorrow"}).json()
    assert avail["results"][0]["doctor_id"] == "dr-sana-qureshi"


def test_security_headers(client):
    r = client.get("/health")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("headers", [{}, {"X-Agent-Key": "wrong"}])
def test_writes_need_agent_key(client, headers):
    r = client.post("/api/appointments", json={
        "doctor_id": "dr-ananya-rao", "date": "2026-12-03", "time": "10:00",
        "patient_name": "Rahul Sharma", "phone": "9876543210"}, headers=headers)
    assert r.status_code == 401
    assert client.post("/api/appointments/lookup", json={"phone": "9876543210", "patient_name": "Rahul Sharma"}, headers=headers).status_code == 401


def test_booking_flow_over_http(client):
    r = client.post("/api/appointments", headers=AGENT_HEADERS, json={
        "doctor_id": "dr-ananya-rao", "date": "2026-12-03", "time": "10:00",
        "patient_name": "Rahul Sharma", "phone": "9876543210", "reason": "fever"})
    assert r.status_code == 200, r.text
    ref = r.json()["ref"]
    clash = client.post("/api/appointments", headers=AGENT_HEADERS, json={
        "doctor_id": "dr-ananya-rao", "date": "2026-12-03", "time": "10:00",
        "patient_name": "Meera Joshi", "phone": "9123456780"})
    assert clash.status_code == 409 and clash.json()["error"] == "slot_taken"
    assert clash.json()["alternatives"]

    found = client.post("/api/appointments/lookup", headers=AGENT_HEADERS,
                        json={"phone": "9876543210", "patient_name": "rahul sharma"}).json()
    assert found["count"] == 1
    # a phone number alone (or with the wrong name) reveals nothing
    assert client.post("/api/appointments/lookup", headers=AGENT_HEADERS,
                       json={"phone": "9876543210", "patient_name": "Meera Joshi"}).status_code == 403
    r = client.post(f"/api/appointments/{ref}/reschedule", headers=AGENT_HEADERS,
                    json={"phone": "9876543210", "patient_name": "Rahul Sharma", "new_date": "2026-12-04", "new_time": "09:15"})
    assert r.status_code == 200 and r.json()["time"] == "09:15"
    r = client.post(f"/api/appointments/{ref.lower()}/cancel", headers=AGENT_HEADERS,
                    json={"phone": "9876543210", "patient_name": "Rahul Sharma"})
    assert r.status_code == 200 and r.json()["status"] == "cancelled"

    appts = client.get("/api/dashboard/appointments").json()
    assert appts[0]["patient"] == "Rahul S." and appts[0]["phone"] == "******3210"


def test_input_validation(client):
    r = client.post("/api/appointments", headers=AGENT_HEADERS, json={
        "doctor_id": "dr-ananya-rao", "date": "2026-12-03", "time": "10:00", "patient_name": "R" * 200, "phone": "9876543210"})
    assert r.status_code == 422


def test_session_needs_livekit_config(client):
    assert client.post("/api/session", json={"language": "en"}).status_code == 503


def test_session_token_dispatches_agent(client, monkeypatch):
    from shared.config import Settings

    import clinic_api.main as main

    fake = Settings()
    object.__setattr__(fake, "livekit_url", "wss://example.livekit.cloud")
    object.__setattr__(fake, "livekit_api_key", "APIkey")
    object.__setattr__(fake, "livekit_api_secret", "s" * 40)
    monkeypatch.setattr(main, "get_settings", lambda: fake)
    app = main.create_app(client.app.state.service)
    from fastapi.testclient import TestClient

    with TestClient(app) as c:
        r = c.post("/api/session", json={"language": "hi"})
        assert r.status_code == 200, r.text
        body = r.json()
        claims = decode_unverified(body["participant_token"])
        assert claims["video"]["room"] == body["room_name"]
        assert claims["roomConfig"]["agents"][0]["agentName"] == "clinic-receptionist"
        assert claims["attributes"]["preferred_language"] == "hi"
        # rate limit
        codes = [c.post("/api/session", json={}).status_code for _ in range(12)]
        assert 429 in codes


def test_dashboard_token(client, monkeypatch):
    from shared.config import Settings

    import clinic_api.security as sec

    fake = Settings()
    object.__setattr__(fake, "dashboard_token", "letmein")
    monkeypatch.setattr(sec, "get_settings", lambda: fake)
    assert client.get("/api/dashboard/stats").status_code == 401
    assert client.get("/api/dashboard/stats", headers={"Authorization": "Bearer letmein"}).status_code == 200


def test_call_records(client):
    assert client.post("/api/calls/room-9/start", headers=AGENT_HEADERS, json={"channel": "web"}).status_code == 200
    calls = client.get("/api/dashboard/calls").json()
    assert calls[0]["status"] == "active"
    r = client.post("/api/calls/room-9/finish", headers=AGENT_HEADERS, json={
        "outcome": "answered", "duration_s": 30, "latency": {"e2e_ms_all": [800]},
        "transcript": [{"role": "user", "text": "email me at x@y.com"}]})
    assert r.status_code == 200
    detail = client.get("/api/dashboard/calls/room-9").json()
    assert detail["status"] == "completed" and detail["transcript"][0]["text"] == "email me at [EMAIL]"
    assert client.get("/api/dashboard/calls/nope").status_code == 404
