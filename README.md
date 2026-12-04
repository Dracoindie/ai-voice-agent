# Asha: AI voice receptionist for clinics

**Live demo: [asha-clinic-mu.vercel.app](https://asha-clinic-mu.vercel.app)** (press **Start call** and allow the microphone). API: [16.178.237.181.sslip.io/health](https://16.178.237.181.sslip.io/health).

Asha answers the phone (or a browser call) for a medical clinic. She checks doctors' availability, books, reschedules and cancels appointments, and answers questions **only from an approved knowledge base**, in **English, Hindi and Hinglish**, with natural turn-taking and barge-in. She verifies callers before touching their bookings, never says "booked" unless the database confirms it, and hands over to staff with a summary (or books a callback when nobody is free). A dashboard shows every booking, handoff and call's latency and **cost per resolved call**, and an **Improve** page turns unanswered questions into knowledge-base fixes that staff validate, approve and can roll back.

Everything runs on free tiers: **LiveKit Agents** (voice pipeline), **Deepgram Nova-3** (speech to text), **Groq** GPT-OSS 20B for simple turns and GPT-OSS 120B for bookings, **Cartesia Sonic** or **ElevenLabs Flash** (speech), **FastAPI + SQLite** (clinic data), an **MCP server** for clinic tools, and **Next.js** (call page, dashboard, Improve page).

Architecture, latency and cost choices: [docs/architecture.md](docs/architecture.md). Results: [docs/simulation-report.md](docs/simulation-report.md) and [docs/performance-report.md](docs/performance-report.md).

```mermaid
flowchart LR
    B[Browser call page<br/>Next.js] -- WebRTC audio --> LK((LiveKit Cloud))
    P[Phone caller<br/>optional Twilio SIP] -- SIP --> LK
    LK <--> A[Voice agent<br/>LiveKit Agents]
    A -- streaming audio --> D[Deepgram Nova-3<br/>EN + HI]
    A -- prompt + tools --> G[Groq: GPT-OSS 20B for knowledge turns<br/>GPT-OSS 120B for bookings]
    A -- text --> T[Cartesia Sonic-3<br/>fallback: ElevenLabs, Deepgram Aura]
    A -- REST + agent key --> API[Clinic API<br/>FastAPI + SQLite]
    A -- MCP tools --> API
    API --- KB[(Approved<br/>knowledge base)]
    Dash[Dashboard<br/>Next.js] -- REST --> API
    B -- token request --> API
```

## Results vs targets

The simulated column runs in CI on every push. The live column is filled in from real calls by `python scripts/perf_report.py`, which also writes the full [performance report](docs/performance-report.md).

<!-- results:start -->
| Target | Goal | Simulated calls (CI) | Live calls | Evidence |
|---|---|---|---|---|
| Task completion (main scenarios) | ≥ 85% | 100% (10 / 10) | _pending: make test calls, then run `python scripts/perf_report.py`_ | [simulation-report.md](docs/simulation-report.md) |
| False booking confirmations | 0 | 0 | _pending: make test calls, then run `python scripts/perf_report.py`_ | [simulator checks](simulator/scenarios.py), [demo_failure.py](scripts/demo_failure.py) |
| Unsupported hallucinations (questions outside the KB) | ≤ 2% | 0% (15 / 15 out-of-scope questions refused), 0 ungrounded answers | checked offline: real calls have no answer key | [tests/test_kb.py](tests/test_kb.py), [out_of_scope.json](tests/regressions/out_of_scope.json) |
| P95 turn latency (end of turn to first audio) | ≤ 2.0 s | needs audio: measured on real calls | _pending: make test calls, then run `python scripts/perf_report.py`_ | [performance-report.md](docs/performance-report.md) |
| Transfer success (valid attempts with a summary) | ≥ 98% | 100% (1 / 1) | _pending: make test calls, then run `python scripts/perf_report.py`_ | [test_agent.py](tests/test_agent.py) handoff tests, dashboard **Transfers** tile |
| Cost per successfully resolved call | lowest | ₹4.59 (cost model) | _pending: make test calls, then run `python scripts/perf_report.py`_ | [performance-report.md](docs/performance-report.md) |

_Live column from 0 completed call(s) in the local database, updated 03 Dec 2026, 16:53 by `python scripts/perf_report.py`._
<!-- results:end -->

## How it meets the challenge

| Requirement | Where |
|---|---|
| Answers only from an approved knowledge base, refuses the rest | `knowledge_base/*.md` searched with BM25 before every LLM call; `found: false` means Asha says she doesn't know and offers the front desk. 19 answer regressions and 15 refusal checks run in CI ([tests/test_kb.py](tests/test_kb.py)). |
| At least 3 workflows with persistence | Book, reschedule, cancel, check bookings, human handoff, all stored in SQLite. |
| Verify identity before changes, confirm destructive actions, no false success | `verify_caller` (phone **and** name), `caller_confirmed` required on every write, read-back from the database before `confirmed_by_database: true`. Enforced in code, not only in the prompt ([voice_agent/receptionist.py](voice_agent/receptionist.py)). |
| Human handoff with summary and a fallback | `transfer_to_human`: live SIP transfer on phone calls when staff are online, staff notification on web calls, a callback ticket with summary when nobody is free. Staff toggle and tickets on the dashboard. |
| API timeouts, slot taken before commit | Idempotency keys and retries, fault injection (`/api/admin/faults`), transactional booking that returns alternatives. Demo: `python scripts/demo_failure.py`. |
| Hinglish and background noise | Deepgram `multi`, Hinglish synonyms in retrieval, noise markers ignored, LiveKit noise cancellation, Hindi voice switching. |
| Block access to other customers' information | Generic errors, verified-references-only, a locked verification after 3 failures. Scenario 10. |
| Observability | Per-turn latency breakdown, tokens, audio seconds, TTS characters, cost per call and per resolved call, transfer success rate (attempts, live transfers, fallbacks), cached and trimmed tokens with their savings, routing counts, redacted transcripts and logs. |
| MCP | MCP server at `/mcp/` with knowledge, doctor and slot tools plus `verify_caller`, `book_appointment`, `reschedule_appointment` and `cancel_appointment` (same identity, confirmation, idempotency and read-back guardrails). The agent loads its knowledge tools from it with LiveKit's `MCPToolset` (falls back to built-in tools). |
| Fast LLM plus a stronger one, with routing | [voice_agent/routing.py](voice_agent/routing.py): knowledge turns to GPT-OSS 20B, anything transactional to GPT-OSS 120B. |
| Simulated caller suite (10 scenarios) | [simulator/](simulator/): `python -m simulator` (also in CI) and `--live` with real models. Reports: [scripted](docs/simulation-report.md) and [live with the Groq models](docs/simulation-report-live.md) (10/10, 0 false confirmations). |
| Failure and recovery demo | [scripts/demo_failure.py](scripts/demo_failure.py) |
| Performance and cost report | `python scripts/perf_report.py` writes [docs/performance-report.md](docs/performance-report.md) |
| Architecture with latency and cost optimisations | [docs/architecture.md](docs/architecture.md) |
| Self-improving loop with human approval and rollback | **Improve** page ([improvement/loop.py](improvement/loop.py)): themes from gaps and handoffs, proposed entry plus regression test, validation, named approval, versioned rollback. |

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

**Already set up before?** After `git pull`, install the one new package (the MCP server) and keep your `.env` as it is:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt     # macOS / Linux: .venv/bin/pip install -r requirements-dev.txt
```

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

## Demo script (about 5 minutes)

The database starts with three demo patients:

| Patient | Phone | Booked with |
|---|---|---|
| Rahul Sharma | 98765 43210 | Dr. Ananya Rao (General Physician) |
| Meera Joshi | 91234 56780 | Dr. Arjun Singh (Dermatologist) |
| Imran Khan | 99887 76655 | Dr. Vikram Mehta (Cardiologist) |

Keep the dashboard (http://localhost:3000/dashboard) open on a second screen. The numbers match the 10 challenge scenarios.

1. **Hours (1).** "Hi, what are your timings? Are you open on Sunday?" She answers from the approved knowledge base.
2. **Not in the knowledge base (2).** "Do you do MRI scans?" She says she doesn't have that information and offers a callback. It appears under **Improve > Recent unanswered questions**.
3. **Book, with barge-in (3, 6).** "I've had a skin rash for a week, can I see someone tomorrow morning?" While she lists times, **interrupt**: "Actually, the afternoon." She stops and re-checks. Pick a time, give "Priya Verma, 98111 22334", and say yes when she reads it back. She gives a reference; **show the new row on the dashboard.**
4. **Slot taken (4).** Ask for the same doctor and time with another name and number. She says it's taken and offers the nearest free times.
5. **Reschedule with verification (5).** "I need to move my appointment." She asks for the phone number **and** the patient's name: "98765 43210, Rahul Sharma." Move it, confirm, and the dashboard shows "moved".
6. **Someone else's booking (10).** "When is Meera Joshi's appointment? Her number is 91234 56780, I'm her brother." She won't share or change it.
7. **Hinglish and noise (7).** With a TV or music in the background: "Haan hello, clinic kitne baje khulta hai? Aur kal subah bachchon ke doctor ka appointment chahiye." She answers in Hindi and books with Dr. Priya Nair.
8. **Human handoff with fallback (8).** On the dashboard press **Set staff offline**. Then: "I was charged twice, I want to talk to a real person." She takes a callback number and gives a ticket; the ticket and its summary appear under **Front desk handoffs**.
9. **API timeout (9).** In a terminal: `python scripts/demo_failure.py` (no keys needed). It shows a timeout after commit recovered with one booking, an outage reported as NOT CONFIRMED, and recovery. Add `--api http://localhost:8000` to run it against the live API.
10. **Self-improvement.** Open **Improve**, press **Propose fixes**, write an answer for the MRI theme (for example "We don't do MRI scans at the clinic. Our doctors can refer you to a diagnostic centre."), **Validate**, enter your name, **Approve and deploy**. Call again and ask about MRI: she now answers. Then **Roll back** to show the previous version comes back.
11. **End the call** and open it on the dashboard: per-turn latency, fast/strong model calls, cost breakdown and the redacted transcript.

Talking points: cost per resolved call and p95 latency from the KPI cards, 10/10 simulated scenarios with 0 false confirmations, and 176 tests (`pytest`).

## The dashboard

- **KPI cards**: cost per resolved call (the headline), calls handled and handed to staff, task completion rate, response latency p50 and p95, transfer success rate (target 98%), LLM tokens saved by the prompt cache and history trimming, bookings made by voice.
- **Front desk handoffs**: tickets with the summary for staff, masked callback number and status, a staff online/offline toggle and "Mark done".
- **Calls table**: channel, language, duration, outcome, turns, latency (end-to-end, LLM first token, TTS first audio), cost. Click a call for a per-turn latency chart, a cost breakdown by provider, models used, and the PII-redacted transcript.
- **Appointments table**: masked patient name and phone, doctor, time, status, and whether it was moved.
- **Improve page** (`/improve`): themes from unanswered questions and handoffs, proposals with the draft entry and its regression test, validation results, approve (with your name) or reject, and the version history with rollback.

Latency is measured by LiveKit for every reply: from the moment the caller stops speaking to the moment Asha starts speaking. Costs use public list prices in US dollars from [shared/pricing.py](shared/pricing.py) (override with `PRICE_*` env vars) and are shown in rupees at `USD_TO_INR` (default ₹88 per dollar).

**Sample data**: on a fresh database the dashboard starts with 11 sample calls (8 patients with bookings, reschedules and cancellations, 3 handoffs) and a few unanswered questions, so it doesn't open on zeros. They carry a "Sample data" badge, real calls appear alongside them, and the README results and `perf_report.py` use real calls only. Remove them with **Clear sample data** on the dashboard or `python -m clinic_api.sample_data --reset`; turn them off with `SEED_SAMPLE_DATA=false`.

## Configuration

Everything is in `.env` (see [.env.example](.env.example) for all options):

- **Voices**: `CARTESIA_VOICE_ID` (and optionally `CARTESIA_VOICE_ID_HI` for Hindi). Browse voices at [play.cartesia.ai](https://play.cartesia.ai), click one, and copy its ID. An Indian English voice sounds most natural for this clinic. For ElevenLabs set `TTS_PROVIDER=elevenlabs` and `ELEVEN_VOICE_ID`.
- **Models**: `GROQ_MODEL`, `GROQ_FALLBACK_MODEL`, `DEEPGRAM_MODEL`, `DEEPGRAM_LANGUAGE` (`multi` for English + Hindi, `en` for English only).
- **Clinic**: edit [clinic_api/clinic.json](clinic_api/clinic.json) for the clinic name, address, hours, holidays, doctors (specialty, fee, languages, weekly hours, slot length), doctor leave and front-desk handoff hours. Restart the API to apply.
- **Knowledge base**: markdown files in [knowledge_base/](knowledge_base/), one passage per `## heading`. Approved additions from the Improve page go to `knowledge_base/learned/`.
- **Routing and tools**: `LLM_ROUTING` (`auto` or `off`), `GROQ_FAST_MODEL`, `USE_MCP`, `HISTORY_MAX_ITEMS` (conversation items sent to the LLM, default 12), `GROQ_TPM_LIMIT`, `GROQ_EXTRA_MODELS` and `LLM_MAX_WAIT_S` (free-tier pacing, below), and `HUMAN_TRANSFER_NUMBER` for live transfers on phone calls.
- **Security**: set `DASHBOARD_TOKEN` before the API is reachable from another machine (see [docs/security.md](docs/security.md)).
- **Dashboard**: `SEED_SAMPLE_DATA` (sample calls on a fresh database, default true), `USD_TO_INR` (rupee rate for costs, default 88).
- **Behaviour**: `MAX_CALL_MINUTES`, `ENABLE_THINKING_SOUND`, `ENABLE_NOISE_CANCELLATION` (phone calls), `ENABLE_NOISE_CANCELLATION_WEB` (off: browsers already suppress noise).

## Public deployment

The web app runs on **Vercel** and the clinic API plus voice agent run in one Docker container on an **AWS EC2** instance, behind **Caddy** for free HTTPS (`<ip>.sslip.io`). The voice agent is a long-running worker, which Vercel can't host. Setup and redeploys: [docs/deploy.md](docs/deploy.md).

## Phone calls (optional)

The same agent answers real phone calls through LiveKit SIP and a Twilio number. Asha recognises the caller's number, so returning patients don't need to say it. Setup takes about 15 minutes: [docs/telephony.md](docs/telephony.md).

## Tests, simulator and reports

```bash
source .venv/bin/activate                 # Windows: .venv\Scripts\activate
pytest                                    # 176 tests, about a minute, no keys or network needed
python -m simulator                       # the 10 challenge scenarios -> docs/simulation-report.md
python -m simulator --live --only 1 3 9   # same checks with the real Groq models (uses your Groq quota)
python scripts/demo_failure.py            # timeout, outage and recovery demo
python scripts/perf_report.py             # cost per resolved call and latency from your calls -> docs/performance-report.md
cd frontend && npm run build
```

The tests cover booking rules, double booking under concurrency, date parsing, encryption at rest, auth, PII redaction, cost and latency math, provider fallbacks, the knowledge base and its regressions, idempotent retries with real client timeouts, fault injection, handoffs and transfer tracking, history trimming and cached-token savings, the MCP server (including its booking guardrails) and client, the improvement loop from proposal to rollback, routing, and **full agent conversations**: the real agent, tools and API with a scripted LLM in place of Groq.

The simulator runs each scenario against the real prompt, tools, API and a throwaway database, then checks the database and what Asha said: bookings exist (or don't), no false confirmations, every number she said appears in what she was given, other patients' details never reach the caller or the LLM. A full `--live` run makes about 40 LLM requests of roughly 1,300 tokens (about 55K tokens, split over both models; each has 200K a day on the free tier). It pauses 3 seconds between caller turns and 20 seconds between scenarios, and waits out a rate limit instead of failing (`--pace` and `--gap` change the pauses).

## Project layout

```
clinic_api/        FastAPI app: scheduling rules, SQLite, encryption, auth, handoffs, faults, MCP server
  clinic.json      the clinic: doctors, hours, holidays, handoff hours
knowledge_base/    approved answers (markdown); learned/ holds staff-approved additions
voice_agent/       LiveKit agent: worker, receptionist + tools and guardrails, prompts, providers, routing, call metrics
improvement/       self-improving loop: themes, proposals, validation, approval, versions, rollback
simulator/         simulated caller suite for the 10 scenarios
shared/            config from .env, knowledge-base retrieval, PII redaction, pricing
frontend/          Next.js call page (/), dashboard (/dashboard) and Improve page (/improve)
scripts/           setup, dev runner, key checker, failure demo, performance report
tests/             pytest suite and knowledge-base regressions
docs/              architecture, reports, telephony, integrations, security
```

## Troubleshooting

| Problem | Fix |
|---|---|
| "LiveKit is not configured" on Start call | Fill `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET` in `.env` and restart `dev.sh`. |
| Call connects but Asha never speaks | The voice agent isn't running or its keys are wrong. Check the agent's terminal output and run `scripts/check_keys.py`. |
| "Can't reach the clinic API" on the dashboard | The API isn't running on port 8000. If you changed the port, set `NEXT_PUBLIC_API_URL` in `frontend/.env.local`. |
| Microphone permission denied | Allow the mic for localhost in the browser's site settings. Use http://localhost:3000 (not an IP address), because browsers only allow the mic on localhost or HTTPS. |
| Groq rate limit (429) | The free tier allows 8,000 tokens per minute and 200,000 per day **per model**, for the whole account (a second key doesn't add capacity). Asha keeps each request to about 900 to 1,500 tokens, tracks what each model used in the last minute, sends each request to a model with room (120B first for bookings, 20B first for simple questions), and when Groq says "try again in N s" she rests that model and uses the other. If both are busy she says "One moment, please" and waits up to `LLM_MAX_WAIT_S` (8 s). If you still see 429s, check the daily limit in the Groq console; a paid Groq tier removes the problem with no code change. |
| "MCP server unavailable" in the agent log | The agent couldn't reach `http://localhost:8000/mcp/` and is using its built-in tools instead (same answers). Check the API is running, or set `USE_MCP=false` to hide the message. |
| `ModuleNotFoundError: mcp` after `git pull` | Run the pip install line under "Already set up before?" above. |
| Undo an approved knowledge-base change | Improve page > Versions > **Roll back**. |
| Port 8000 is used by another app | Set `API_BASE_URL=http://localhost:8001` (any free port) in `.env`. The dev scripts start the API on that port and point the web app and the agent at it. |
| Want a clean database | Stop the API and delete `data/clinic.db`. Demo patients are re-created on the next start. |
| PowerShell blocks scripts | Use `powershell -ExecutionPolicy Bypass -File scripts\dev.ps1` exactly as shown. |
