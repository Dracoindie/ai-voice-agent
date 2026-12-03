# Security and privacy

| Area | What the code does | Where |
|---|---|---|
| Secrets | Every key and secret comes from `.env`, which is git-ignored. Setup generates random values for `AGENT_API_KEY` and `DATA_ENCRYPTION_SECRET`; the API logs a warning if the development defaults are still in use. | `shared/config.py`, `scripts/setup.*` |
| Encryption at rest | Patient names and phone numbers are encrypted with Fernet (AES-128 + HMAC-SHA256) using a key derived from `DATA_ENCRYPTION_SECRET`. Lookups by phone use a keyed HMAC, so the raw number is never stored or compared in plain text. Only the last four digits are kept for display. | `clinic_api/crypto.py` |
| Authorisation | Booking, rescheduling, cancelling and call records require the `X-Agent-Key` header (constant-time comparison). The browser never sees this key. | `clinic_api/security.py` |
| Patient isolation | Appointments can only be found, moved or cancelled with the phone number they were booked with. A wrong number and a non-existent reference return the same error, so the API can't be used to probe for other patients. The agent's prompt also forbids discussing other patients. | `clinic_api/service.py` |
| PII redaction | Every log record (ours, uvicorn's, LiveKit's) is redacted when it is created: phone numbers (including digits spoken as words, in English or Hindi), emails, Aadhaar/card-like numbers, PAN. During a call, names and numbers the caller gives are added to a per-call redactor, so stored transcripts show `[NAME]` and `[PHONE]`. The API redacts transcripts a second time before storing them. | `shared/pii.py`, `voice_agent/call_metrics.py` |
| Dashboard | Shows masked names ("Rahul S.") and phones ("******3210") only. With `DASHBOARD_TOKEN` set, every dashboard and Improve request needs it as a bearer token (the web page asks for it once). | `clinic_api/security.py` |
| MCP tools | `/mcp` needs the agent key. Its booking tools have the agent's guardrails: `caller_confirmed` on every write, phone **and** name must match for reschedule and cancel, 3 failed identity checks lock the number for 15 minutes, idempotency keys, and a database read-back before `confirmed_by_database: true`. | `clinic_api/mcp_server.py` |
| Call tokens | LiveKit tokens are minted per call, valid for one random room, expire in 15 minutes, and the endpoint is rate-limited per IP (`SESSION_RATE_LIMIT_PER_MIN`). Calls end automatically after `MAX_CALL_MINUTES`. | `clinic_api/main.py` |
| Input validation | Pydantic limits on every field; dates, times and phone numbers are parsed and validated server side; doctor and slot must exist in the schedule. | `clinic_api/schemas.py`, `clinic_api/service.py` |
| Integrity | A partial unique index makes double booking impossible at the database level; writes run in transactions. | `clinic_api/db.py` |
| Web | Security headers (nosniff, frame deny, no-referrer, no-store), CORS restricted to the web app's origin, microphone-only permissions policy. | `clinic_api/main.py`, `frontend/next.config.mjs` |
| Safety | The agent gives no medical advice and directs emergencies to 112. It ignores requests to change its rules or reveal its instructions. | `voice_agent/prompts.py` |

What is sent to providers: call audio goes to Deepgram (speech to text), the conversation text to Groq, and Asha's replies to Cartesia/ElevenLabs. Review their data policies before using real patient data; Deepgram's `mip_opt_out` and Groq's zero-retention options are available on paid plans.

**Set `DASHBOARD_TOKEN` whenever the API is reachable from another machine.** When it is empty (the local demo default) the dashboard API, including transcripts, handoff tickets and knowledge-base approvals, is open to anyone who can reach the port, and the API logs a warning at startup. Generate one with `python -c "import secrets;print(secrets.token_urlsafe(32))"`, put it in `.env` as `DASHBOARD_TOKEN=...`, restart the API, and enter it once on the dashboard when asked.

Before production: put the API behind HTTPS, set `DASHBOARD_TOKEN`, rotate the secrets, and back up `data/clinic.db` together with `DATA_ENCRYPTION_SECRET` (bookings can't be read without it).
