# Integrating with other systems

## Use your own clinic data

Edit [`clinic_api/clinic.json`](../clinic_api/clinic.json):

- `clinic`: name, assistant name, address, phone, hours text, `holidays` (closed dates), `min_booking_lead_minutes`, `booking_window_days`.
- `doctors`: `id`, `name`, `specialty`, `aliases` (symptoms or words callers use, any language), `languages`, `fee_inr`, `slot_minutes`, and weekly `hours` such as `"mon": ["09:00-13:00", "17:00-20:00"]`.
- `doctor_leave`: dates a doctor is away.
- `faqs`: topic and answer pairs. Asha answers only from these.

Restart the API. Doctors are upserted on every start, and existing bookings are kept. Point `CLINIC_CONFIG` at another file to keep several clinics side by side.

## Use the REST API from anything

The API is documented at http://localhost:8000/docs (OpenAPI). Read endpoints are public; endpoints that change bookings need the `X-Agent-Key` header (the `AGENT_API_KEY` from `.env`).

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/clinic` | Clinic info and FAQs |
| GET | `/api/doctors?q=` | Doctors, optionally matched by name, specialty or symptom |
| GET | `/api/availability?doctor=&date=&time_of_day=&days=` | Free slots |
| POST | `/api/appointments` | Book |
| POST | `/api/appointments/lookup` | Find upcoming bookings by phone |
| POST | `/api/appointments/{ref}/reschedule` | Move a booking (phone must match) |
| POST | `/api/appointments/{ref}/cancel` | Cancel (phone must match) |
| POST | `/api/session` | LiveKit token for a browser call |
| GET | `/api/dashboard/*` | Stats, appointments, calls (masked PII) |

A WhatsApp bot, a web booking form, or a staff tool can use the same endpoints, and the same booking rules apply everywhere.

## Connect a real practice-management system (EHR / HMS)

The agent never touches the database. It only calls the methods of [`voice_agent/clinic_client.py`](../voice_agent/clinic_client.py): `clinic_info`, `doctors`, `availability`, `book`, `find`, `reschedule`, `cancel`, `call_started`, `call_finished`. Two options:

1. **Adapter service (recommended):** keep the agent as is and implement the endpoints above in front of your system (or replace the bodies of `ClinicService` in [`clinic_api/service.py`](../clinic_api/service.py) with calls to it).
2. **Direct client:** write a class with the same methods that calls your system's API and pass it to `Receptionist` in [`voice_agent/worker.py`](../voice_agent/worker.py).

Errors should come back as a short, speakable message (and, for a taken slot, a list of alternatives). Asha relays them to the caller.

## Swap the AI providers

All in `.env`, no code changes:

- `TTS_PROVIDER=elevenlabs` with `ELEVEN_API_KEY` (Flash v2.5) instead of Cartesia; any key you add is used as a fallback.
- `GROQ_MODEL` / `GROQ_FALLBACK_MODEL` for any Groq chat model with tool calling.
- `DEEPGRAM_LANGUAGE=en` for English only (slightly cheaper), `multi` for English and Hindi.

Adding another provider (for example a different LLM) is a few lines in [`voice_agent/providers.py`](../voice_agent/providers.py), since LiveKit Agents has plugins for most of them.
