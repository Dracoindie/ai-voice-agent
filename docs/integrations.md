# Integrating with other systems

## Use your own clinic data

Edit [`clinic_api/clinic.json`](../clinic_api/clinic.json):

- `clinic`: name, assistant name, address, phone, hours text, `holidays` (closed dates), `min_booking_lead_minutes`, `booking_window_days`.
- `doctors`: `id`, `name`, `specialty`, `aliases` (symptoms or words callers use, any language), `languages`, `fee_inr`, `slot_minutes`, and weekly `hours` such as `"mon": ["09:00-13:00", "17:00-20:00"]`.
- `doctor_leave`: dates a doctor is away.

Clinic facts (timings, fees, payment, policies, services) live in the approved knowledge base: markdown files in [`knowledge_base/`](../knowledge_base/), one passage per `## heading`. Asha answers only from these. New entries normally arrive through the Improve page, where staff approve them; you can also edit the files directly (the agent reloads them automatically) and add a test question to `tests/regressions/kb_regressions.json`.

Restart the API after changing `clinic.json`. Doctors are upserted on every start, and existing bookings are kept. Point `CLINIC_CONFIG` at another file to keep several clinics side by side.

## Use the REST API from anything

The API is documented at http://localhost:8000/docs (OpenAPI). Read endpoints are public; endpoints that change bookings need the `X-Agent-Key` header (the `AGENT_API_KEY` from `.env`).

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/clinic` | Clinic info and knowledge-base sources |
| GET | `/api/kb/search?q=` | Search the approved knowledge base (`found` is false when it has no answer) |
| GET | `/api/doctors?q=` | Doctors, optionally matched by name, specialty or symptom |
| GET | `/api/availability?doctor=&date=&time_of_day=&days=` | Free slots |
| POST | `/api/appointments` | Book |
| POST | `/api/identity/verify` | Upcoming bookings, only if phone **and** patient name match |
| GET | `/api/appointments/{ref}/status?phone=` | Read back a booking after a write |
| POST | `/api/appointments/{ref}/reschedule` | Move a booking (phone and name must match; `idempotency_key` optional) |
| POST | `/api/appointments/{ref}/cancel` | Cancel (phone and name must match; `idempotency_key` optional) |
| GET / POST | `/api/staff`, `/api/handoffs` | Staff availability and handoff tickets |
| POST | `/api/kb/gaps` | Log a question the knowledge base couldn't answer |
| POST / DELETE | `/api/admin/faults` | Fault injection for demos and tests |
| POST | `/mcp/` | MCP server (streamable HTTP): `search_knowledge_base`, `get_doctor`, `get_free_slots`, `verify_caller`, `book_appointment`, `reschedule_appointment`, `cancel_appointment` |
| POST | `/api/session` | LiveKit token for a browser call |
| GET | `/api/dashboard/*` | Stats, appointments, calls, handoffs (masked PII) |
| GET / POST | `/api/improve/*` | Improvement loop: themes, proposals, validate, approve, reject, rollback |

Writes accept an `idempotency_key`: a retry with the same key returns the stored result instead of running twice.

## Use the clinic from any MCP client

`/mcp/` exposes the clinic to any MCP client over streamable HTTP. Send the agent key as the `X-Agent-Key` header. For example, with an MCP client that supports remote servers, point it at `http://localhost:8000/mcp/` with that header.

| Tool | What it does | Guardrails |
|---|---|---|
| `search_knowledge_base` | Approved passages for a question | `found: false` when nothing is approved; the question is logged for the Improve page |
| `get_doctor`, `get_free_slots` | Doctor profiles, free slots | read-only |
| `verify_caller` | Upcoming bookings for a phone number **and** patient name | one generic error for every mismatch; 3 failures lock the number for 15 minutes |
| `book_appointment` | Book a free slot | `caller_confirmed` must be true; `idempotency_key` makes retries safe; read back before `confirmed_by_database: true` |
| `reschedule_appointment`, `cancel_appointment` | Change an existing booking | phone **and** name must match the booking, plus everything above |

The voice agent itself loads only the knowledge and doctor tools over MCP; its own write tools add call-level checks (verification once per call, verified references only).

A WhatsApp bot, a web booking form, or a staff tool can use the same endpoints, and the same booking rules apply everywhere.

## Connect a real practice-management system (EHR / HMS)

The agent never touches the database. It only calls the methods of [`voice_agent/clinic_client.py`](../voice_agent/clinic_client.py): `clinic_info`, `doctors`, `availability`, `book`, `verify`, `status`, `reschedule`, `cancel`, `staff`, `handoff`, `log_gap`, `call_started`, `call_finished`. Two options:

1. **Adapter service (recommended):** keep the agent as is and implement the endpoints above in front of your system (or replace the bodies of `ClinicService` in [`clinic_api/service.py`](../clinic_api/service.py) with calls to it).
2. **Direct client:** write a class with the same methods that calls your system's API and pass it to `Receptionist` in [`voice_agent/worker.py`](../voice_agent/worker.py).

Errors should come back as a short, speakable message (and, for a taken slot, a list of alternatives). Asha relays them to the caller.

## Swap the AI providers

All in `.env`, no code changes:

- `TTS_PROVIDER=elevenlabs` with `ELEVEN_API_KEY` (Flash v2.5) instead of Cartesia; any key you add is used as a fallback.
- `GROQ_MODEL` / `GROQ_FALLBACK_MODEL` for any Groq chat model with tool calling.
- `DEEPGRAM_LANGUAGE=en` for English only (slightly cheaper), `multi` for English and Hindi.

Adding another provider (for example a different LLM) is a few lines in [`voice_agent/providers.py`](../voice_agent/providers.py), since LiveKit Agents has plugins for most of them.
