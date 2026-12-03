# Performance and cost report

Generated 03 Dec 2026, 21:36 by `python scripts/perf_report.py`.

## Headline: cost per successfully resolved call

No completed calls in the database yet. Make a few calls from the web page, then run this again. Meanwhile, the cost model below shows the expected numbers.

## Cost model (typical 2 minute booking call)

| Component | Cost | Share |
|---|---|---|
| Speech to text (Deepgram Nova-3, multilingual, 2 min) | $0.0184 | 35% |
| LLM, routed (8 calls x ~3200 input tokens, 38% on the 20B model) | $0.0072 | 14% |
| Text to speech (Cartesia Sonic, ~700 characters) | $0.0266 | 51% |
| LiveKit transport (free tier) | $0.0000 | 0% |
| **Total per resolved booking call** | **$0.0522** | |

Without routing (every call on the 120B model) the LLM line would be $0.0088, so routing saves $0.0016 per call (3% of the call). Text to speech is the biggest line, which is why replies are kept to one or two sentences. Groq bills cached prompt tokens at half price; the system prompt is the same on every turn and history is trimmed in blocks, so most of each prompt can be served from the cache (not counted above).

## Simulated caller suite (live)

10 / 10 scenarios passed, task completion 100%, 0 false confirmations, 1 answers with ungrounded numbers. Details: [simulation-report-live.md](simulation-report-live.md).

## Simulated caller suite (scripted)

10 / 10 scenarios passed, task completion 100%, 0 false confirmations, 0 answers with ungrounded numbers. Details: [simulation-report.md](simulation-report.md).

## How the numbers are measured

- Latency comes from LiveKit's per-message metrics on every turn (end-of-turn delay, transcription delay, LLM time to first token, TTS time to first byte, end-to-end).
- Usage (audio seconds, tokens, characters) comes from the session usage collector and is priced with `shared/pricing.py` (override any price with a `PRICE_*` variable). Free tiers make the real bill $0; these are list prices.
- A call is resolved when it ends with a confirmed booking, reschedule or cancellation, or the caller's questions were answered. Handoffs to staff are counted separately.
- A false confirmation is an agent line claiming a booking change in a call with no confirmed write.
- Transfer success counts every handoff request: it succeeds when the caller reached staff or got a callback ticket with the call summary (a live transfer that fails and falls back to a callback still counts as delivered; the live transfer rate is shown separately).
