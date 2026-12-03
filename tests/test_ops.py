"""Identity checks, idempotent retries under injected faults, human handoff,
knowledge-base gaps, the MCP server and the self-improving loop."""

import json
import shutil

import pytest

from tests.conftest import AGENT_HEADERS, ROOT

BOOK = {"doctor_id": "dr-ananya-rao", "date": "2026-12-03", "time": "10:00",
        "patient_name": "Rahul Sharma", "phone": "9876543210"}


@pytest.fixture
def fast_faults(app):
    app.state.faults.delay_s = 0.01
    return app.state.faults


def test_identity_needs_phone_and_name(client):
    ref = client.post("/api/appointments", headers=AGENT_HEADERS, json=BOOK).json()["ref"]
    ok = client.post("/api/identity/verify", headers=AGENT_HEADERS, json={"phone": "98765 43210", "patient_name": "Rahul"})
    assert ok.status_code == 200 and ok.json()["appointments"][0]["ref"] == ref
    for body in ({"phone": "9876543210", "patient_name": "Meera Joshi"},
                 {"phone": "9123456780", "patient_name": "Rahul Sharma"}):
        r = client.post("/api/identity/verify", headers=AGENT_HEADERS, json=body)
        assert r.status_code == 403 and r.json()["error"] == "identity_not_verified"
    # the same generic error whether the ref is wrong or belongs to someone else
    other = client.post(f"/api/appointments/{ref}/cancel", headers=AGENT_HEADERS,
                        json={"phone": "9123456780", "patient_name": "Meera Joshi"})
    missing = client.post("/api/appointments/ZZZZZZ/cancel", headers=AGENT_HEADERS,
                          json={"phone": "9123456780", "patient_name": "Meera Joshi"})
    assert other.status_code == missing.status_code == 404 and other.json()["message"] == missing.json()["message"]
    wrong_name = client.post(f"/api/appointments/{ref}/cancel", headers=AGENT_HEADERS,
                             json={"phone": "9876543210", "patient_name": "Someone Else"})
    assert wrong_name.status_code == 404
    status = client.get(f"/api/appointments/{ref}/status", headers=AGENT_HEADERS, params={"phone": "9876543210"})
    assert status.json()["status"] == "booked"


def test_timeout_after_commit_is_retried_safely(client, fast_faults):
    client.post("/api/admin/faults", headers=AGENT_HEADERS,
                json={"target": "book", "mode": "timeout_after_commit"})
    body = BOOK | {"idempotency_key": "call-1:book:1"}
    first = client.post("/api/appointments", headers=AGENT_HEADERS, json=body)
    retry = client.post("/api/appointments", headers=AGENT_HEADERS, json=body)
    assert first.status_code == retry.status_code == 200
    assert retry.headers.get("idempotent-replay") == "true"
    assert first.json()["ref"] == retry.json()["ref"]
    assert client.get("/api/dashboard/stats").json()["appointments"] == {"booked": 1}


def test_outage_books_nothing(client, fast_faults):
    client.post("/api/admin/faults", headers=AGENT_HEADERS, json={"target": "book", "mode": "error", "count": 2})
    assert client.post("/api/appointments", headers=AGENT_HEADERS, json=BOOK).status_code == 503
    assert client.post("/api/appointments", headers=AGENT_HEADERS, json=BOOK).status_code == 503
    client.post("/api/admin/faults", headers=AGENT_HEADERS, json={"target": "book", "mode": "timeout"})
    assert client.post("/api/appointments", headers=AGENT_HEADERS, json=BOOK).status_code == 504
    assert client.get("/api/dashboard/stats").json()["appointments"] == {}
    assert client.post("/api/admin/faults", headers=AGENT_HEADERS,
                       json={"target": "nope", "mode": "error"}).status_code == 400
    assert client.post("/api/admin/faults", json={"target": "book", "mode": "error"}).status_code == 401


def test_handoff_and_staff_toggle(client, clock):
    staff = client.get("/api/staff", headers=AGENT_HEADERS).json()
    assert staff["available"] is True  # Wednesday 9:00 AM, toggle on
    assert client.post("/api/dashboard/staff", json={"online": False}).json()["available"] is False
    h = client.post("/api/handoffs", headers=AGENT_HEADERS, json={
        "call_id": "room-1", "reason": "billing dispute", "status": "callback_requested", "phone": "9876543210",
        "summary": "Caller Rahul (9876543210) disputes a fee charged last week and wants a refund."}).json()
    assert h["ticket"].startswith("H") and h["phone"] == "******3210"
    assert "9876543210" not in h["summary"]
    listed = client.get("/api/dashboard/handoffs").json()
    assert listed["handoffs"][0]["ticket"] == h["ticket"] and listed["staff"]["online_toggle"] is False
    assert client.post(f"/api/dashboard/handoffs/{h['ticket']}/resolve").json()["status"] == "resolved"
    assert client.get("/api/dashboard/stats").json()["handoffs"]["success_rate"] == 1.0
    # out of front-desk hours
    clock.now = clock.now.replace(hour=22)
    client.post("/api/dashboard/staff", json={"online": True})
    assert client.get("/api/staff", headers=AGENT_HEADERS).json()["available"] is False


def test_kb_gaps_are_logged_redacted(client):
    client.post("/api/kb/gaps", headers=AGENT_HEADERS,
                json={"query": "do you do covid tests? call me on 9876543210", "best_score": 1.2, "call_id": "r1"})
    gaps = client.get("/api/improve").json()["gaps"]
    assert gaps[0]["query"].startswith("do you do covid tests") and "9876543210" not in gaps[0]["query"]


def _rpc(client, method, params=None, id_=1):
    r = client.post("/mcp/", headers=AGENT_HEADERS | {"Accept": "application/json, text/event-stream"},
                    json={"jsonrpc": "2.0", "id": id_, "method": method, "params": params or {}})
    assert r.status_code == 200, r.text
    return r.json()


def test_mcp_server(client):
    assert client.post("/mcp/", json={}).status_code == 401
    init = _rpc(client, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                       "clientInfo": {"name": "test", "version": "1"}})
    assert init["result"]["serverInfo"]["name"] == "clinic"
    tools = {t["name"] for t in _rpc(client, "tools/list")["result"]["tools"]}
    assert tools == {"search_knowledge_base", "get_doctor", "get_free_slots",
                     "verify_caller", "book_appointment", "reschedule_appointment", "cancel_appointment"}
    res = _rpc(client, "tools/call", {"name": "search_knowledge_base", "arguments": {"query": "clinic timings"}})
    payload = res["result"].get("structuredContent") or json.loads(res["result"]["content"][0]["text"])
    assert payload["found"] is True
    res = _rpc(client, "tools/call", {"name": "get_doctor", "arguments": {"name_or_specialty": "skin rash"}})
    payload = res["result"].get("structuredContent") or json.loads(res["result"]["content"][0]["text"])
    assert payload["doctors"][0]["id"] == "dr-arjun-singh"


def _tool(client, name, **args):
    res = _rpc(client, "tools/call", {"name": name, "arguments": args})
    return res["result"].get("structuredContent") or json.loads(res["result"]["content"][0]["text"])


def test_mcp_write_tools_have_the_same_guardrails(client, app):
    book = dict(doctor_id="dr-arjun-singh", date="2026-12-03", time="11:00", patient_name="Rahul Sharma",
                phone="9876543210", idempotency_key="mcp-test-1")
    # no confirmation: nothing is written
    out = _tool(client, "book_appointment", caller_confirmed=False, **book)
    assert out["status"] == "not_confirmed" and app.state.service.stats()["appointments"] == {}
    out = _tool(client, "book_appointment", caller_confirmed=True, **book)
    assert out["status"] == "booked" and out["confirmed_by_database"] is True
    ref = out["reference"]
    # a retry with the same key replays the first result: still one booking
    again = _tool(client, "book_appointment", caller_confirmed=True, **book)
    assert again["reference"] == ref and again.get("idempotent_replay") is True
    assert app.state.service.stats()["appointments"] == {"booked": 1}
    # the right phone with the wrong name can neither see nor change the booking
    assert _tool(client, "verify_caller", phone="9876543210", patient_name="Meera Joshi")["error"] == "identity_not_verified"
    out = _tool(client, "cancel_appointment", reference=ref, phone="9876543210", patient_name="Meera Joshi",
                caller_confirmed=True, idempotency_key="mcp-test-2")
    assert out["error"] == "identity_not_verified" and "doctor" not in out
    # phone and name match
    v = _tool(client, "verify_caller", phone="98765 43210", patient_name="rahul sharma")
    assert v["verified"] is True and v["appointments"][0]["ref"] == ref
    out = _tool(client, "reschedule_appointment", reference=ref, phone="9876543210", patient_name="Rahul Sharma",
                new_date="2026-12-03", new_time="12:00", caller_confirmed=False, idempotency_key="mcp-test-3")
    assert out["status"] == "not_confirmed"
    out = _tool(client, "reschedule_appointment", reference=ref, phone="9876543210", patient_name="Rahul Sharma",
                new_date="2026-12-03", new_time="12:00", caller_confirmed=True, idempotency_key="mcp-test-3")
    assert out["status"] == "rescheduled" and out["confirmed_by_database"] is True
    out = _tool(client, "cancel_appointment", reference=out["reference"], phone="9876543210",
                patient_name="Rahul Sharma", caller_confirmed=True, idempotency_key="mcp-test-4")
    assert out["status"] == "cancelled" and out["confirmed_by_database"] is True


def test_mcp_verification_locks_after_three_failures(client, app):
    _tool(client, "book_appointment", doctor_id="dr-arjun-singh", date="2026-12-03", time="11:00",
          patient_name="Rahul Sharma", phone="9876543210", caller_confirmed=True, idempotency_key="mcp-lock")
    for _ in range(3):
        assert _tool(client, "verify_caller", phone="9876543210", patient_name="Someone Else")["error"] == "identity_not_verified"
    # locked now, even with the right name
    assert _tool(client, "verify_caller", phone="9876543210", patient_name="Rahul Sharma")["error"] == "verification_locked"


@pytest.fixture
def loop_env(tmp_path, app):
    """A throwaway copy of the knowledge base, regressions and versions."""
    from improvement.loop import ImprovementLoop

    kb = tmp_path / "kb"
    shutil.copytree(ROOT / "knowledge_base", kb, ignore=shutil.ignore_patterns("learned"))
    reg = tmp_path / "kb_regressions.json"
    shutil.copy2(ROOT / "tests" / "regressions" / "kb_regressions.json", reg)
    oos = tmp_path / "out_of_scope.json"
    shutil.copy2(ROOT / "tests" / "regressions" / "out_of_scope.json", oos)
    app.state.loop = ImprovementLoop(app.state.service, kb, tmp_path / "versions", reg, oos)
    return app.state.loop, kb, reg


def test_improvement_loop_needs_validation_and_approval(client, loop_env):
    loop, kb, reg = loop_env
    for q in ["do you have home sample collection", "can someone collect a blood sample from home",
              "home sample collection for blood test"]:
        client.post("/api/kb/gaps", headers=AGENT_HEADERS, json={"query": q})
    overview = client.get("/api/improve").json()
    assert overview["themes"][0]["count"] == 3 and "home" in overview["themes"][0]["keywords"]
    imp = client.post("/api/improve/propose").json()[0]
    assert imp["status"] == "proposed"

    # the placeholder answer fails validation, and nothing can be approved yet
    v = client.post(f"/api/improve/{imp['id']}/validate").json()
    assert v["status"] == "failed_validation"
    assert client.post(f"/api/improve/{imp['id']}/approve", json={"approver": "Dr Rao"}).status_code == 400
    assert not list((kb / "learned").glob("*.md"))

    client.post(f"/api/improve/{imp['id']}/draft", json={
        "title": "Home sample collection",
        "answer": "Yes. Our lab collects blood samples from home within 5 km, from 7 AM to 10 AM. The visit fee is 150 rupees."})
    v = client.post(f"/api/improve/{imp['id']}/validate").json()
    assert v["status"] == "validated", v["validation"]
    # editing after validation forces a new validation
    client.post(f"/api/improve/{imp['id']}/draft", json={
        "answer": "Yes. Our lab collects blood samples from home within 5 km, from 7 AM to 11 AM. The visit fee is 150 rupees."})
    assert client.post(f"/api/improve/{imp['id']}/approve", json={"approver": "Dr Rao"}).status_code == 400
    client.post(f"/api/improve/{imp['id']}/validate")
    done = client.post(f"/api/improve/{imp['id']}/approve", json={"approver": "Dr Rao"}).json()
    assert done["status"] == "approved" and done["decided_by"] == "Dr Rao" and done["kb_version"] == 2
    assert len(list((kb / "learned").glob("*.md"))) == 1
    assert any(r["added_by"] == f"improvement #{imp['id']}" for r in json.loads(reg.read_text(encoding="utf-8")))

    from shared.kb import KnowledgeBase

    assert KnowledgeBase(kb).answer("do you collect blood samples at home")["found"]

    # one-click rollback to the baseline
    rb = client.post("/api/improve/rollback/1", json={"approver": "Dr Rao"}).json()
    assert rb == {"rolled_back_to": 1, "new_version": 3}
    assert not list((kb / "learned").glob("*.md"))
    assert not KnowledgeBase(kb).answer("do you collect blood samples at home")["found"]
    assert client.get("/api/improve").json()["improvements"][0]["status"] == "rolled_back"


def test_draft_that_answers_out_of_scope_questions_is_blocked(client, loop_env):
    loop, kb, _ = loop_env
    for q in ["do you give the covid vaccine", "covid vaccine available?"]:
        client.post("/api/kb/gaps", headers=AGENT_HEADERS, json={"query": q})
    imp = client.post("/api/improve/propose").json()[0]
    # a vague COVID answer would also start "answering" the unrelated covid-test question
    client.post(f"/api/improve/{imp['id']}/draft", json={
        "answer": "Yes. The COVID vaccine is given at the clinic on weekdays from 10 AM to 1 PM. Bring a photo ID."})
    v = client.post(f"/api/improve/{imp['id']}/validate").json()
    failed = [c["check"] for c in v["validation"]["checks"] if not c["passed"]]
    assert v["status"] == "failed_validation" and failed == ["out-of-scope questions still refused"]
    assert client.post(f"/api/improve/{imp['id']}/approve", json={"approver": "Dr Rao"}).status_code == 400
    assert client.post(f"/api/improve/{imp['id']}/reject", json={"approver": "Dr Rao"}).json()["status"] == "rejected"
    assert not list((kb / "learned").glob("*.md"))


async def test_client_timeout_after_commit_books_exactly_once(live_api, app):
    """A real client timeout: the API commits the booking but answers after the
    client gave up. The retry carries the same idempotency key and gets the stored
    result, so there is one booking and the caller hears the real reference."""
    from voice_agent.clinic_client import ClinicClient

    app.state.faults.delay_s = 1.5
    app.state.faults.set("book", "timeout_after_commit")
    client = ClinicClient(live_api, "test-agent-key", timeout=0.7, retries=2)
    try:
        res = await client.book(**BOOK, idempotency_key="room-x:book:0:abc")
        assert (await client.status(res["ref"], BOOK["phone"]))["status"] == "booked"
    finally:
        await client.aclose()
    assert app.state.service.stats()["appointments"] == {"booked": 1}


async def test_agent_loads_tools_over_mcp(live_api, app):
    from livekit.agents.llm.mcp import MCPServerHTTP, MCPToolset

    toolset = MCPToolset(id="clinic_mcp", mcp_server=MCPServerHTTP(
        url=f"{live_api}/mcp/", transport_type="streamable_http",
        allowed_tools=["search_knowledge_base", "get_doctor"], headers={"X-Agent-Key": "test-agent-key"}))
    try:
        await toolset.setup()
        names = sorted(t.info.name for t in toolset.tools)
        assert names == ["get_doctor", "search_knowledge_base"]
        kb = next(t for t in toolset.tools if t.info.name == "search_knowledge_base")
        out = await kb({"query": "do you do MRI scans"})
        assert "false" in str(out).lower()
    finally:
        await toolset.aclose()
    # the MCP server logged the unanswered question for the improvement loop
    assert app.state.gaps.list()[0]["query"] == "do you do MRI scans"


def test_demo_mri_answer_moves_out_of_the_refusal_list(client, loop_env):
    """The README demo: approve an answer for MRI, then roll it back."""
    loop, kb, reg = loop_env
    oos = loop.out_of_scope_path
    client.post("/api/kb/gaps", headers=AGENT_HEADERS, json={"query": "do you do MRI scans"})
    imp = client.post("/api/improve/propose").json()[0]
    client.post(f"/api/improve/{imp['id']}/draft", json={
        "title": "MRI scans",
        "answer": "We don't do MRI scans at the clinic. Our doctors can refer you to a diagnostic centre."})
    v = client.post(f"/api/improve/{imp['id']}/validate").json()
    assert v["status"] == "validated", v["validation"]
    client.post(f"/api/improve/{imp['id']}/approve", json={"approver": "Naman"})
    from shared.kb import KnowledgeBase

    assert KnowledgeBase(kb).answer("do you do MRI scans")["found"]
    assert "do you do MRI scans" not in oos.read_text(encoding="utf-8")
    client.post("/api/improve/rollback/1", json={"approver": "Naman"})
    assert "do you do MRI scans" in oos.read_text(encoding="utf-8")
    assert not KnowledgeBase(kb).answer("do you do MRI scans")["found"]
