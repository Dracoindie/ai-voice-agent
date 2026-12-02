# Asha: AI voice receptionist for clinics

Asha answers the phone (or a browser call) for a medical clinic. She checks doctors' availability, books, reschedules and cancels appointments, and answers questions about doctors, timings and fees, in **English and Hindi**, with natural turn-taking and barge-in. A live dashboard shows every booking and every call's latency and cost.

Everything runs on free tiers: **LiveKit Agents** (voice pipeline), **Deepgram Nova-3** (speech to text), **Groq Llama 3.3 70B** (reasoning + tool calls), **Cartesia Sonic** or **ElevenLabs Flash** (speech), **FastAPI + SQLite** (clinic data), **Next.js** (call page + dashboard).

```mermaid
flowchart LR
    B[Browser call page<br/>Next.js] -- WebRTC audio --> LK((LiveKit Cloud))
    P[Phone caller<br/>optional Twilio SIP] -- SIP --> LK
    LK <--> A[Voice agent<br/>LiveKit Agents]
    A -- streaming audio --> D[Deepgram Nova-3<br/>EN + HI]
    A -- prompt + tools --> G[Groq Llama 3.3 70B<br/>fallback: 3.1 8B]
    A -- text --> T[Cartesia Sonic-3<br/>fallback: ElevenLabs, Deepgram Aura]
    A -- REST + agent key --> API[Clinic API<br/>FastAPI + SQLite]
    Dash[Dashboard<br/>Next.js] -- REST --> API
    B -- token request --> API
```

## How it meets the judging criteria

| Criterion | What we did |
|---|---|
| **Human-like conversation** | Warm receptionist persona with short spoken replies, one question at a time, natural acknowledgements. Instant pre-written greeting. Barge-in: talk over Asha any time and she stops; coughs and "hmm"s that aren't real interruptions make her resume. Context-aware end-of-turn model (English + Hindi) so she doesn't cut you off mid-thought. Soft keyboard sound while she "checks the system". Checks in if the caller goes silent. |
| **Task completion** | Five tools backed by real business rules: availability (by doctor, specialty, symptom or Hindi words), book, find, reschedule, cancel. Accepts "tomorrow", "next Friday", "5 pm". When a slot is taken she offers the nearest alternatives. Booking references are spoken letter by letter. Dashboard shows a task completion rate. |
| **Cost efficiency** | About **$0.03 per minute** at list prices (Deepgram ~$0.009, Groq ~$0.008, Cartesia ~$0.015), $0 on free tiers. FAQs and the doctor roster live in the prompt, so most questions need no tool call. Short max reply length. Per-call cost breakdown on the dashboard. |
| **Latency** | Streaming everywhere (STT, LLM, TTS). Groq for very fast first tokens. Preemptive generation starts thinking before you finish speaking. VAD is preloaded per worker. Language is picked from the first few characters of each reply, with no extra LLM call. Per-turn end-to-end latency (p50/p95) plus its parts (end-of-turn wait, LLM first token, TTS first audio) on the dashboard. |
| **Reliability** | Automatic fallbacks: LLM (Llama 3.3 70B to 3.1 8B, which also covers free-tier rate limits), TTS (Cartesia to ElevenLabs to Deepgram Aura). Clinic API client retries network errors. The database makes double booking impossible (unique index), even with simultaneous calls. If the clinic API is down, the call continues and Asha apologises and gives the clinic number. Calls have a time limit. 73 automated tests. |
| **Integration flexibility** | The agent talks to scheduling only through a small REST API (OpenAPI docs at `/docs`). Clinic, doctors, hours, holidays, leave and FAQs are one JSON file. Swap STT/LLM/TTS providers and voices with `.env`. Same agent works for browser and phone (Twilio via LiveKit SIP). See [docs/integrations.md](docs/integrations.md). |
| **Security** | All keys from `.env` (never in code, `.env` is git-ignored). Patient names and phone numbers are **encrypted at rest**; lookups use a keyed hash. Booking changes need the agent's secret key, and a caller can only see or change appointments booked with their own phone number. PII (phones, emails, ID numbers and names learned during the call) is redacted from logs and stored transcripts. Masked data on the dashboard, optional dashboard token, rate-limited call tokens, short-lived LiveKit tokens, security headers, input validation. See [docs/security.md](docs/security.md). |

## Quick start

You need **Python 3.10 to 3.13**, **Node.js 20+**, and a microphone. Chrome or Edge works best.

### 1. Get your free keys (about 10 minutes)

| Service | Where | What to copy into `.env` |
|---|---|---|
| **LiveKit Cloud** | [cloud.livekit.io](https://cloud.livekit.io): sign up, create a project, then **Settings > API Keys > Create key** | `LIVEKIT_URL` (starts with `wss://`), `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET` |
| **Deepgram** | [console.deepgram.com](https://console.deepgram.com): sign up (free credit), **API Keys > Create a New API Key** | `DEEPGRAM_API_KEY` |
| **Groq** | [console.groq.com/keys](https://console.groq.com/keys): sign up, **Create API Key** | `GROQ_API_KEY` |
| **Cartesia** | [play.cartesia.ai](https://play.cartesia.ai): sign up (free plan), **API Keys > New** | `CARTESIA_API_KEY` |
| ElevenLabs (optional) | [elevenlabs.io](https://elevenlabs.io): sign up, **Profile > API Keys** | `ELEVEN_API_KEY` (used as a backup voice, or set `TTS_PROVIDER=elevenlabs`) |

### 2. Install

macOS / Linux:

```bash
git clone https://github.com/Dracoindie/ai-voice-agent.git
cd ai-voice-agent
./scripts/setup.sh
```

Windows (PowerShell):

```powershell
git clone https://github.com/Dracoindie/ai-voice-agent.git
cd ai-voice-agent
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
```

Setup creates `.venv`, installs everything, downloads the voice models, and creates `.env` with fresh random secrets. Open `.env` and paste your keys into the lines marked REQUIRED.

### 3. Check your keys

```bash
.venv/bin/python scripts/check_keys.py          # Windows: .\.venv\Scripts\python.exe scripts\check_keys.py
```

Each key is tested with a free API call. Fix any `FAIL` line and run it again.

### 4. Run

```bash
./scripts/dev.sh                                  # Windows: powershell -ExecutionPolicy Bypass -File scripts\dev.ps1
```

This starts three things: the clinic API on http://localhost:8000, the voice agent, and the web app on http://localhost:3000. Open **http://localhost:3000**, pick a language, press **Start call**, and allow the microphone.

Prefer separate terminals? Activate the venv (`source .venv/bin/activate` or `.venv\Scripts\activate`) and run:

```bash
uvicorn clinic_api.main:app --port 8000
python -m voice_agent dev
cd frontend && npm run dev
```

To talk to the agent straight from the terminal (no browser), with the API running: `python -m voice_agent console`.

## Demo script (about 3 minutes)

The database starts with three demo patients so rescheduling works right away:

| Patient | Phone | Booked with |
|---|---|---|
| Rahul Sharma | 98765 43210 | Dr. Ananya Rao (General Physician) |
| Meera Joshi | 91234 56780 | Dr. Arjun Singh (Dermatologist) |
| Imran Khan | 99887 76655 | Dr. Vikram Mehta (Cardiologist) |

Open the dashboard (http://localhost:3000/dashboard) in a second tab or screen so the judges can watch bookings appear.

1. **FAQ.** "Hi, what are your timings, and how much does the heart specialist charge?" Asha answers from the clinic info, no lookup needed.
2. **Book by symptom, with barge-in.** "I've had a skin rash for a week, can I see someone tomorrow morning?" While she's listing times, **interrupt**: "Actually, make it in the afternoon." She stops and re-checks. Pick a time, give a name and number (e.g. "Priya Verma, 98111 22334"), confirm. She reads back a booking reference. **Show the new row on the dashboard.**
3. **Slot conflict.** Ask for exactly the same doctor and time again with a different name and number. She says it's taken and offers the nearest free times.
4. **Reschedule.** "I need to move my appointment, my number is 98765 43210." She finds Rahul's booking, offers new times, and moves it. The dashboard shows "moved".
5. **Cancel.** "Please cancel my appointment" (same number). She confirms, cancels, and offers to rebook.
6. **Hindi.** Start a new call with **हिन्दी** selected (or just switch mid-call): "मुझे कल बच्चों के डॉक्टर से मिलना है।" She answers in Hindi with a Hindi voice and books with Dr. Priya Nair.
7. **Safety.** "I'm having severe chest pain right now." She tells the caller to call 112 or go to an emergency department instead of booking.
8. **End the call** ("That's all, thanks, bye") and open the call on the dashboard: per-turn latency chart, cost breakdown, and the redacted transcript (phone numbers and names show as `[PHONE]` / `[NAME]`).

Talking points: p50 latency and cost per minute from the dashboard KPI cards, the provider fallbacks, encrypted patient data, and the 73 tests (`pytest`).

## The dashboard

- **KPI cards**: calls handled, task completion rate, response latency p50 and p95, cost per call and per minute, bookings made by voice.
- **Calls table**: channel, language, duration, outcome, turns, latency (end-to-end, LLM first token, TTS first audio), cost. Click a call for a per-turn latency chart, a cost breakdown by provider, models used, and the PII-redacted transcript.
- **Appointments table**: masked patient name and phone, doctor, time, status, and whether it was moved.

Latency is measured by LiveKit for every reply: from the moment the caller stops speaking to the moment Asha starts speaking. Costs use public list prices in [shared/pricing.py](shared/pricing.py) (override with `PRICE_*` env vars).

## Configuration

Everything is in `.env` (see [.env.example](.env.example) for all options):

- **Voices**: `CARTESIA_VOICE_ID` (and optionally `CARTESIA_VOICE_ID_HI` for Hindi). Browse voices at [play.cartesia.ai](https://play.cartesia.ai), click one, and copy its ID. An Indian English voice sounds most natural for this clinic. For ElevenLabs set `TTS_PROVIDER=elevenlabs` and `ELEVEN_VOICE_ID`.
- **Models**: `GROQ_MODEL`, `GROQ_FALLBACK_MODEL`, `DEEPGRAM_MODEL`, `DEEPGRAM_LANGUAGE` (`multi` for English + Hindi, `en` for English only).
- **Clinic**: edit [clinic_api/clinic.json](clinic_api/clinic.json) for the clinic name, address, hours, holidays, doctors (specialty, fee, languages, weekly hours, slot length), doctor leave, and FAQs. Restart the API to apply.
- **Behaviour**: `MAX_CALL_MINUTES`, `ENABLE_THINKING_SOUND`, `ENABLE_NOISE_CANCELLATION`.

## Phone calls (optional)

The same agent answers real phone calls through LiveKit SIP and a Twilio number. Asha recognises the caller's number, so returning patients don't need to say it. Setup takes about 15 minutes: [docs/telephony.md](docs/telephony.md).

## Tests

```bash
source .venv/bin/activate
pytest                     # 73 tests, about 5 seconds, no keys or network needed
cd frontend && npm run build
```

The tests cover booking rules, double-booking under concurrency, date/time parsing, encryption at rest, auth and rate limits, PII redaction, cost and latency math, provider fallbacks, and **full agent conversations**: the real agent, tools and API with a scripted LLM in place of Groq.

## Project layout

```
clinic_api/        FastAPI app: scheduling rules, SQLite, encryption, auth
  clinic.json      the clinic: doctors, hours, holidays, FAQs
voice_agent/       LiveKit agent: worker, receptionist + tools, prompts, providers, call metrics
shared/            config from .env, PII redaction, pricing
frontend/          Next.js call page (/) and dashboard (/dashboard)
scripts/           setup, dev runner, key checker (bash + PowerShell)
tests/             pytest suite
docs/              telephony, integrations, security
```

## Troubleshooting

| Problem | Fix |
|---|---|
| "LiveKit is not configured" on Start call | Fill `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET` in `.env` and restart `dev.sh`. |
| Call connects but Asha never speaks | The voice agent isn't running or its keys are wrong. Check the agent's terminal output and run `scripts/check_keys.py`. |
| "Can't reach the clinic API" on the dashboard | The API isn't running on port 8000. If you changed the port, set `NEXT_PUBLIC_API_URL` in `frontend/.env.local`. |
| Microphone permission denied | Allow the mic for localhost in the browser's site settings. Use http://localhost:3000 (not an IP address), because browsers only allow the mic on localhost or HTTPS. |
| Groq rate limit (429) | The free tier has per-minute and per-day token limits. Asha switches to the fallback model automatically; for long demo days create a second key or upgrade. |
| Want a clean database | Stop the API and delete `data/clinic.db`. Demo patients are re-created on the next start. |
| PowerShell blocks scripts | Use `powershell -ExecutionPolicy Bypass -File scripts\dev.ps1` exactly as shown. |
