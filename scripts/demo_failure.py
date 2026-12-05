"""Failure and recovery demo: the booking system times out or goes down, and the
agent never tells the caller a booking happened when it didn't.

    python scripts/demo_failure.py                              # self-contained, temporary database
    python scripts/demo_failure.py --api http://localhost:8000  # against your running API (shows on the dashboard)

Three acts, each using the agent's real ClinicClient and its real booking tool:
1. Timeout after commit: the API saves the booking but answers too late. The
   client times out and retries with the same idempotency key, gets the stored
   result, and the patient ends up with exactly one booking.
2. Outage: every attempt fails. The tool returns NOT CONFIRMED, the agent says so,
   and the database has no booking.
3. Recovery: the system is back, the same request books normally.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("SEED_DEMO_DATA", "false")

import httpx  # noqa: E402

from shared.config import get_settings  # noqa: E402

PHONE, NAME = "9000000099", "Demo Patient"
BOLD, GREEN, RED, DIM, END = "\033[1m", "\033[32m", "\033[31m", "\033[2m", "\033[0m"
if os.name == "nt" or not sys.stdout.isatty():
    BOLD = GREEN = RED = DIM = END = ""
T0 = time.perf_counter()


def say(msg: str, color: str = "") -> None:
    print(f"{DIM}[{time.perf_counter() - T0:5.1f}s]{END} {color}{msg}{END}", flush=True)


class _AttemptLog(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        msg = record.getMessage()
        last = "(attempt 3)" in msg  # the demo client makes 3 attempts
        say(f"   client: {msg} -> " + ("giving up" if last else "retrying with the same idempotency key"), RED)


def start_local_api() -> tuple[str, object]:
    import uvicorn

    from clinic_api.main import build_service, create_app

    tmp = tempfile.mkdtemp(prefix="clinic-demo-")
    app = create_app(build_service(str(Path(tmp) / "demo.db")))
    import socket

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    return f"http://127.0.0.1:{port}", server


async def run(api: str) -> int:
    from livekit.agents import ToolError

    from voice_agent.clinic_client import ClinicClient
    from voice_agent.receptionist import NOT_CONFIRMED, CallState, Receptionist

    key = get_settings().agent_api_key
    admin = httpx.AsyncClient(base_url=api, headers={"X-Agent-Key": key}, timeout=10)
    client = ClinicClient(api, key, timeout=2.0, retries=2)
    clinic_log = logging.getLogger("voice_agent.clinic")
    clinic_log.addHandler(_AttemptLog())
    clinic_log.setLevel(logging.WARNING)
    clinic_log.propagate = False
    logging.getLogger("voice_agent.receptionist").disabled = True
    class DemoReceptionist(Receptionist):
        """The real agent tools, run outside a live LiveKit session (no conversation history)."""

        @property
        def session(self):  # type: ignore[override]
            from types import SimpleNamespace

            from livekit.agents.llm import ChatContext

            return SimpleNamespace(history=ChatContext.empty())

    agent = DemoReceptionist("demo", client)
    made: list[str] = []

    async def book_via_agent_tool(state: CallState, slot: dict) -> str:
        """Call the agent's real book_appointment tool, as the LLM would."""

        class Ctx:  # the minimal RunContext the tool uses
            userdata = state

        try:
            res = await agent.book_appointment(
                Ctx(), doctor_id=slot["doctor_id"], date=slot["date"], time=slot["time"],
                patient_name=NAME, caller_confirmed=True, phone=PHONE,
            )
            made.append(res["reference"])
            return f"booked {res['reference']} ({res['when']}), confirmed_by_database={res['confirmed_by_database']}"
        except ToolError as e:
            return f"TOOL ERROR -> {e}"

    async def count() -> int:
        r = await admin.post("/api/identity/verify", json={"phone": PHONE, "patient_name": NAME})
        return len(r.json().get("appointments", [])) if r.status_code == 200 else 0

    async def free_slot(doctor: str) -> dict:
        avail = (await admin.get("/api/availability", params={"doctor": doctor, "date": "tomorrow"})).json()
        day = avail["results"][0]
        return {"doctor_id": day["doctor_id"], "date": day["date"], "time": day["slots"][0]}

    await admin.delete("/api/admin/faults")
    # two different doctors: the clinic allows one booking per patient, doctor and day
    slots = [await free_slot("general physician"), await free_slot("dermatologist")]
    start = await count()

    print(f"\n{BOLD}Act 1: the API commits the booking but replies after the client has timed out{END}")
    await admin.post("/api/admin/faults", json={"target": "book", "mode": "timeout_after_commit", "delay_s": 3.0})
    say(f"caller confirms {slots[0]['date']} {slots[0]['time']}; agent calls book_appointment (client timeout 2 s, API replies after 3 s)")
    out = await book_via_agent_tool(CallState(call_id="demo-act1"), slots[0])
    say(f"   tool result: {out}", GREEN)
    n1 = await count() - start
    say(f"bookings in the database for this patient: {n1} (expected 1, no duplicate)", GREEN if n1 == 1 else RED)

    print(f"\n{BOLD}Act 2: the booking API is down (every attempt fails){END}")
    await admin.post("/api/admin/faults", json={"target": "book", "mode": "error", "count": 10})
    say(f"caller confirms {slots[1]['date']} {slots[1]['time']}; agent calls book_appointment")
    out = await book_via_agent_tool(CallState(call_id="demo-act2"), slots[1])
    say(f"   tool result: {out}", RED)
    say("   the prompt tells the agent: never say booked unless confirmed_by_database is true", DIM)
    say("   so the agent tells the caller it is NOT confirmed and offers a retry or a callback")
    say("   (full conversation: simulator scenario 9, docs/simulation-report.md)", DIM)
    n2 = await count() - start
    ok2 = n2 == n1 and NOT_CONFIRMED.split(":")[0] in out
    say(f"bookings in the database: still {n2}. False confirmations: {0 if ok2 else 1}", GREEN if ok2 else RED)

    print(f"\n{BOLD}Act 3: the system recovers{END}")
    await admin.delete("/api/admin/faults")
    out = await book_via_agent_tool(CallState(call_id="demo-act3"), slots[1])
    say(f"   tool result: {out}", GREEN)
    n3 = await count() - start
    say(f"bookings in the database: {n3}", GREEN if n3 == n1 + 1 else RED)

    for ref in made:  # leave the database as we found it
        await admin.post(f"/api/appointments/{ref}/cancel", json={"phone": PHONE, "patient_name": NAME, "reason": "demo cleanup"})
    await admin.aclose()
    await client.aclose()
    passed = n1 == 1 and ok2 and n3 == n1 + 1
    print(f"\n{GREEN if passed else RED}{'Recovered with no false confirmation and no duplicate booking.' if passed else 'Demo check failed.'}{END}")
    return 0 if passed else 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--api", help="URL of a running clinic API (default: start a temporary one)")
    args = ap.parse_args()
    logging.basicConfig(level=logging.ERROR)
    if args.api:
        return asyncio.run(run(args.api.rstrip("/")))
    url, server = start_local_api()
    try:
        return asyncio.run(run(url))
    finally:
        server.should_exit = True


if __name__ == "__main__":
    sys.exit(main())
