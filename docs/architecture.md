# Architecture

Asha is a voice receptionist for a clinic. A caller talks to her in the browser or on the phone; she answers clinic questions from an approved knowledge base and books, reschedules and cancels appointments through the clinic API. Staff watch calls, handoffs and costs on a dashboard and approve every change to what she knows.

```mermaid
flowchart LR
    subgraph Caller
      B[Browser call page]
      P[Phone, via Twilio SIP]
    end
    B & P --> LK((LiveKit))
    LK <--> A[Voice agent<br/>LiveKit Agents 1.9]
    A -->|audio| STT[Deepgram Nova-3<br/>EN + HI]
    A -->|text| TTS[Cartesia Sonic-3<br/>then ElevenLabs, Deepgram Aura]
    A --> R{Router}
    R -->|knowledge turns| F[Groq GPT-OSS 20B]
    R -->|booking turns| S[Groq GPT-OSS 120B<br/>then 20B when rate limited]
    A -->|REST + agent key| API[Clinic API<br/>FastAPI + SQLite]
    A -->|MCP| MCP[/mcp: knowledge base, doctors,<br/>free slots, guarded bookings/]
    MCP --- API
    API --- KB[(Approved knowledge base<br/>markdown + BM25)]
    API --- DB[(SQLite: appointments,<br/>calls, handoffs, gaps)]
    D[Dashboard and Improve pages] --> API
    L[Improvement loop] --> KB
```

## One turn, step by step

1. **Listening.** Audio streams to Deepgram (Nova-3 `multi`, so English, Hindi and Hinglish work in one call). LiveKit noise cancellation (BVC, or BVC Telephony on phone calls) removes background voices first.
2. **End of turn.** Silero VAD plus LiveKit's multilingual turn detector decide the caller has finished. Barge-in is on: if the caller talks over Asha she stops; a cough or "hmm" that isn't speech resumes her.
3. **Knowledge prefetch.** Before the LLM runs, the agent searches the approved knowledge base for the caller's words (BM25, under a millisecond). If an approved passage matches, it goes into the context, marked `[Approved knowledge base]`.
4. **Routing.** If the turn is a knowledge question with passages attached and nothing booking-related is going on, the 20B model answers. Anything that might need a tool, a booking, verification or a handoff goes to the 120B model. When unsure, the router picks the 120B.
5. **Tools.** The LLM calls tools on the clinic API. Every write is guarded in code (below), not only in the prompt.
6. **Speaking.** The reply streams to TTS sentence by sentence. The voice language (English or Hindi) is chosen from the first 15 characters of the reply, without an extra LLM call.
7. **Metrics.** LiveKit reports end-of-turn delay, transcription delay, LLM time to first token, TTS time to first byte and end-to-end latency for every turn. Tokens, audio seconds and characters are priced per call and stored with a redacted transcript.

## Guardrails that don't depend on the LLM

| Risk | Guardrail |
|---|---|
| Hallucinated answers | Clinic facts come only from approved passages or `search_knowledge_base`. When the knowledge base has no answer (score and coverage thresholds), the tool says so, the agent declines and offers the front desk, and the question is logged as a gap. |
| Changing someone else's booking | `verify_caller` needs the phone number **and** the patient name to match an upcoming booking. Reschedule and cancel refuse until the caller is verified, and only for references verification returned. The API repeats the check and gives one generic error for every mismatch, so it can't be used to probe. Three failed attempts lock verification for the call. |
| Changing something the caller didn't agree to | Every write tool needs `caller_confirmed=true`. Without it, nothing changes and the tool tells the LLM to read back the details and ask. |
| Claiming success that didn't happen | After every write the agent reads the booking back from the database. Only then does the tool return `confirmed_by_database: true`. Any timeout or outage returns `NOT CONFIRMED`, and the prompt forbids saying "booked" without the flag. |
| Duplicate bookings on retries | Each write carries an idempotency key (call, action, attempt, arguments). A retry after a timeout gets the stored result of the first attempt. A unique index makes double booking a slot impossible even across simultaneous calls. |
| Slot taken between offer and booking | The booking runs in one transaction; a lost race returns `slot_taken` with the nearest free alternatives, which the agent offers. |
| Nobody to hand over to | `transfer_to_human` checks staff availability (dashboard toggle and front-desk hours). Phone calls transfer live over SIP when staff are free; web calls notify staff; otherwise a callback ticket with a summary is created and the caller gets the ticket number. A failed transfer falls back to a callback. Every request, live transfer, success and fallback is counted per call, and the dashboard shows the transfer success rate against the 98% target. |
| Personal data | Names and phone numbers are encrypted at rest; lookups use a keyed hash. Logs, transcripts, gap logs and handoff summaries are redacted. |

## Self-improving loop (with a human in charge)

```mermaid
flowchart LR
    G[Unanswered questions<br/>and handoff reasons] --> T[Group into themes]
    T --> P[Proposal: draft KB entry<br/>+ regression test]
    P --> W[Staff write the approved answer]
    W --> V{Validate}
    V -->|fails| W
    V -->|passes| H[Named approval]
    H --> D[Deploy: snapshot, write entry,<br/>add regression tests]
    D --> RB[One-click rollback<br/>to any version]
```

- **Analyse and group.** Gaps (from the native tool and the MCP server) and escalation reasons are clustered by word overlap into themes with counts and examples.
- **Propose.** Each theme gets a draft knowledge-base entry and a regression test (its example questions must be answered by that entry). The draft answer starts as a placeholder: the system never writes clinic facts itself.
- **Validate** in a sandbox copy of the knowledge base: the answer is written by staff and has no personal data, the theme's questions now hit the new entry, every existing regression still passes, and every out-of-scope question is still refused. Editing a draft clears its validation.
- **Approve.** Only a validated, unchanged draft can be approved, and only with an approver's name. The first approval takes a baseline snapshot; each approval writes `knowledge_base/learned/<slug>.md`, appends its tests to `tests/regressions/kb_regressions.json` and takes a new versioned snapshot. The running agent picks up the change on its next lookup.
- **Roll back** to any version in one click; later approvals are marked rolled back. Nothing is overwritten silently.

The same rules apply in CI: `tests/test_kb.py` runs every regression and out-of-scope question on each push.

## MCP

The clinic API serves an MCP server at `/mcp` (streamable HTTP, protected by the agent key). Read tools: `search_knowledge_base`, `get_doctor` and `get_free_slots`. Write tools: `verify_caller`, `book_appointment`, `reschedule_appointment` and `cancel_appointment`, with the same guardrails as the agent: `caller_confirmed` on every write, phone **and** name for existing bookings (3 failures lock the number for 15 minutes), idempotency keys, and a database read-back before `confirmed_by_database: true`. The voice agent loads its knowledge tools from it with LiveKit's `MCPToolset`, so any MCP client (Claude Desktop, an IDE, another agent) sees the same approved answers and feeds the same gap log. If MCP can't be reached the agent uses identical built-in tools.

## Latency optimisations

| Optimisation | Effect |
|---|---|
| Groq LPU inference, streaming everywhere (STT, LLM, TTS) | First LLM tokens in a few hundred milliseconds; speech starts before the reply is complete. |
| Knowledge prefetch into the context | Clinic questions are answered in one LLM pass instead of tool call, result, second pass (saves one LLM round trip, typically 300 to 600 ms). |
| Fast model for knowledge turns | The 20B model runs about twice as fast as the 120B on Groq. Both use low reasoning effort to keep the first token quick. |
| Preemptive generation | The LLM starts while the turn detector is still confirming the end of speech; prefetch runs inside `llm_node`, so preemptive replies include the passages and stay valid. |
| Tuned endpointing (0.4 to 2.5 s) and the multilingual turn detector | Short replies ("yes") end quickly without cutting people off mid-sentence. |
| Fixed greeting with `session.say` | The first words need no LLM call. |
| Language picked from the reply's first characters | No extra tool call to switch the Hindi voice. |
| VAD and turn detector loaded once per worker | No model loading at call start. |
| Short replies (1 to 2 sentences) | Less TTS time and less audio to wait for. |
| Small requests | A compact system prompt (about 550 tokens), only the tools that can matter this turn, one approved passage and a short history keep each request around 900 to 1,500 tokens, so time to first token stays low and the call doesn't stall on rate limits. |
| Local SQLite and in-process BM25 | Tool calls and retrieval take milliseconds. |

Target: p95 turn latency at or under 2 seconds. Measured per turn on the dashboard and in `docs/performance-report.md`.

## Cost optimisations

The headline metric is **cost per successfully resolved call**: total cost of all calls divided by the calls that ended with a confirmed booking change or answered questions. A typical two minute booking call costs about **₹4.6** (US$0.052) at list prices (see the cost model in [performance-report.md](performance-report.md)); on free tiers the bill is ₹0. Costs are shown in rupees at `USD_TO_INR` (default 88).

| Optimisation | Effect |
|---|---|
| Routing knowledge turns to GPT-OSS 20B | The 20B model costs about half as much per token as the 120B. |
| Knowledge prefetch | One LLM call per clinic question instead of two. |
| Short spoken replies | Text to speech is the largest cost line, so fewer characters save the most. |
| History trimming | Once a call passes 12 conversation items, the oldest are dropped in blocks of 4 (`HISTORY_MAX_ITEMS`), and tool results older than the last few items are cut to a short summary. A short `[Call state]` note keeps what matters (verified, references, ticket); the guardrails live in code, so nothing unsafe depends on old turns. Trimmed tokens and their price are reported per call. |
| Per-turn tool sets | The LLM sees only the tools that can matter: knowledge tools on a simple question, verify until the caller is verified, reschedule and cancel only after, book only once slots were offered. Every tool stays executable and guarded; this only shrinks what is resent on each call (tool schemas were a third of every request). |
| Prompt caching | Groq bills cached prompt tokens at half price on GPT-OSS. The system prompt comes first and never changes during a call, and trimming in blocks keeps the start of the prompt stable for several turns, so it stays cached. Cached tokens and the money saved are reported per call, on the dashboard and in the performance report. |
| Retrieval with BM25, not an embedding API | No per-query embedding cost, deterministic and testable. |
| Deepgram `multi` only once | One STT stream handles English and Hindi; no second recogniser. |
| Fallbacks only on failure | Backup providers cost nothing until they're used. |
| Calls time out and silent callers are hung up politely | No paying for dead air. |
| Free tiers | LiveKit Cloud, Groq, Deepgram credit and Cartesia's free plan cover a hackathon. |

## Testing

- `pytest`: 176 tests, no keys or network. They cover scheduling rules, concurrency, encryption, auth, PII redaction, the knowledge base and its regressions, idempotent retries with real client timeouts, fault injection, handoffs, the MCP server (including its booking guardrails) and client, transfer tracking, history trimming, the improvement loop end to end, routing, and full agent conversations with a scripted LLM.
- `python -m simulator`: the 10 challenge scenarios with database and transcript checks; `--live` runs them with the real Groq models.
- `python scripts/demo_failure.py`: timeout after commit, outage and recovery, with no false confirmation and no duplicate booking.

## Living within Groq's free tier

Groq's free tier allows 8,000 tokens per minute and 200,000 per day for each model, per account. Before this was tuned, each request was about 3,600 tokens, so a booking (6 to 8 LLM calls) hit 429 errors within a minute. Now:

1. **Smaller requests.** About 1,300 tokens on average, measured on every request (`llm_requests` in each call summary, the simulator report, and a budget test in `tests/test_ratelimit.py`).
2. **A model pool with a token ledger** ([voice_agent/ratelimit.py](../voice_agent/ratelimit.py)). Each route has an ordered list of models (bookings: 120B then 20B; simple questions: 20B then 120B, plus any `GROQ_EXTRA_MODELS`). The pool records the tokens each model used in the last 60 seconds (cached prompt tokens don't count towards Groq's limits) and sends each request to the first model with room, so most 429s never happen.
3. **Honouring "try again in".** On a 429 the pool reads the wait Groq asked for, rests that model for exactly that long and moves on to the next model at once. It never sends background "recovery" probes, which would spend the same scarce tokens.
4. **A filler instead of a stall.** If every model is resting, the reply starts with "One moment, please" (or the Hindi equivalent), which is spoken at once, and the pool waits up to `LLM_MAX_WAIT_S` for the first model to come back. Each wait is counted per call (`rate_limit_waits`).
5. **Paced live simulator runs.** `python -m simulator --live` pauses between turns and scenarios and lets the pool wait up to 65 seconds, so a full run completes on the free tier.
