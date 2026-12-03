"""Per-call latency, usage and cost tracking.

Latency comes from the per-message metrics LiveKit attaches to each chat item:
- user messages: transcription delay and end-of-turn delay
- assistant messages: LLM time to first token, TTS time to first byte and the
  end-to-end latency (caller stops speaking -> agent starts speaking)

Usage (audio seconds, tokens, characters) comes from the session's usage
collector and is priced with shared/pricing.py.
"""

from __future__ import annotations

import logging
import statistics
import time
from datetime import datetime, timezone
from typing import Any

from shared import pricing
from shared.pii import Redactor

log = logging.getLogger("voice_agent.metrics")


def _ms(v: float | None) -> float | None:
    return round(v * 1000) if isinstance(v, (int, float)) and v >= 0 else None


def _pct(values: list[float], p: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    k = min(len(s) - 1, max(0, round(p / 100 * (len(s) - 1))))
    return s[k]


class CallRecorder:
    def __init__(self, call_id: str, channel: str, redactor: Redactor, models: dict[str, str], multilingual_stt: bool) -> None:
        self.call_id = call_id
        self.channel = channel
        self.redactor = redactor
        self.models = models
        self.multilingual_stt = multilingual_stt
        self.started_at = datetime.now(timezone.utc)
        self._t0 = time.monotonic()
        self.transcript: list[dict[str, Any]] = []
        self.turns: list[dict[str, Any]] = []
        self.actions: list[dict[str, Any]] = []
        self.tool_calls = 0
        self.errors = 0
        self.languages: set[str] = set()
        self.interruptions = 0
        self._pending_user: dict[str, Any] | None = None
        self._usage: Any = None
        self.kb_prefetch_hits = 0
        self.router: Any = None  # RouterLLM, when fast/strong routing is on
        # handoffs to staff: every request, how it was delivered, and live SIP transfers
        self.transfer = {"requested": 0, "delivered": 0, "failed": 0,
                         "live_attempts": 0, "live_ok": 0, "live_fallbacks": 0}
        # conversation history left out of LLM calls to save input tokens (estimate, ~4 chars/token)
        self.history_trimmed_tokens = 0
        self.llm_request_tokens: list[int] = []  # estimated prompt size of each LLM request
        self.rate_limit_waits = 0  # times every model was rate limited and the caller heard a filler

    # ------------------------------------------------------------- events
    def attach(self, session: Any) -> None:
        session.on("conversation_item_added", self.on_item)
        session.on("session_usage_updated", self.on_usage)
        session.on("function_tools_executed", self.on_tools)
        session.on("error", self.on_error)

    def on_item(self, ev: Any) -> None:
        item = getattr(ev, "item", None)
        role = getattr(item, "role", None)
        if role not in ("user", "assistant"):
            return
        text = getattr(item, "text_content", None) or ""
        m = dict(getattr(item, "metrics", None) or {})
        interrupted = bool(getattr(item, "interrupted", False))
        self.transcript.append(
            {
                "role": role,
                # raw text stays in memory only; it is redacted in summary(), once every
                # name and number learned later in the call is known to the redactor
                "text": text,
                "t": round(time.monotonic() - self._t0, 2),
                **({"interrupted": True} if interrupted else {}),
            }
        )
        if role == "user":
            self._pending_user = m
            return
        if interrupted:
            self.interruptions += 1
        user = self._pending_user or {}
        self._pending_user = None
        e2e = _ms(m.get("e2e_latency"))
        if e2e is None and not user:
            return  # greeting or a message not answering the caller
        self.turns.append(
            {
                "turn": len(self.turns) + 1,
                "e2e_ms": e2e,
                "stt_ms": _ms(user.get("transcription_delay")),
                "eou_ms": _ms(user.get("end_of_turn_delay")),
                "llm_ttft_ms": _ms(m.get("llm_node_ttft")),
                "tts_ttfb_ms": _ms(m.get("tts_node_ttfb")),
                "interrupted": interrupted,
                "llm_model": (m.get("llm_metadata") or {}).get("model_name"),
            }
        )

    def on_usage(self, ev: Any) -> None:
        self._usage = getattr(ev, "usage", None)

    def on_tools(self, ev: Any) -> None:
        calls = getattr(ev, "function_calls", []) or []
        outputs = getattr(ev, "function_call_outputs", []) or []
        self.tool_calls += len(calls)
        self.errors += sum(1 for o in outputs if getattr(o, "is_error", False))

    def on_error(self, ev: Any) -> None:
        self.errors += 1
        err = getattr(ev, "error", ev)
        log.warning("session error: %s", self.redactor(str(err))[:300])

    def record_action(self, action: str, **details: Any) -> None:
        self.actions.append({"action": action, "t": round(time.monotonic() - self._t0, 2), **details})

    def record_llm_request(self, tokens: int) -> None:
        self.llm_request_tokens.append(int(tokens))

    def record_transfer(self, event: str) -> None:
        """event: requested | delivered (ticket with summary created) | failed (no ticket) |
        live_attempt | live_ok | live_fallback (SIP transfer failed, callback ticket instead)."""
        key = {"live_attempt": "live_attempts", "live_fallback": "live_fallbacks"}.get(event, event)
        self.transfer[key] = self.transfer.get(key, 0) + 1

    def transfer_summary(self) -> dict[str, Any]:
        t = dict(self.transfer)
        # a handoff succeeds when the caller reached staff or got a callback ticket with the
        # summary; a live transfer that fell back to a callback still counts as delivered
        t["success_rate"] = round(t["delivered"] / t["requested"], 3) if t["requested"] else None
        t["live_success_rate"] = round(t["live_ok"] / t["live_attempts"], 3) if t["live_attempts"] else None
        return t

    # ------------------------------------------------------------ summary
    def usage_and_cost(self, usage: Any = None) -> tuple[dict[str, Any], dict[str, Any]]:
        usage = usage or self._usage
        u = {"stt_audio_s": 0.0, "llm_input_tokens": 0, "llm_cached_tokens": 0, "llm_output_tokens": 0, "tts_characters": 0, "tts_audio_s": 0.0}
        cost = {"stt_usd": 0.0, "llm_usd": 0.0, "tts_usd": 0.0}
        savings = {"llm_cache_usd": 0.0, "history_trim_usd": 0.0}
        strong_model = (self.models or {}).get("llm", "")
        for mu in getattr(usage, "model_usage", None) or []:
            kind = getattr(mu, "type", "")
            provider = getattr(mu, "provider", "") or ""
            model = getattr(mu, "model", "") or ""
            if kind == "stt_usage":
                u["stt_audio_s"] += mu.audio_duration
                cost["stt_usd"] += pricing.stt_cost(provider, model, mu.audio_duration, self.multilingual_stt)
            elif kind == "llm_usage":
                u["llm_input_tokens"] += mu.input_tokens
                u["llm_cached_tokens"] += mu.input_cached_tokens
                u["llm_output_tokens"] += mu.output_tokens
                cost["llm_usd"] += pricing.llm_cost(provider, model, mu.input_tokens, mu.output_tokens, mu.input_cached_tokens)
                savings["llm_cache_usd"] += pricing.llm_cache_savings(model, mu.input_cached_tokens)
            elif kind == "tts_usage":
                u["tts_characters"] += mu.characters_count
                u["tts_audio_s"] += mu.audio_duration
                cost["tts_usd"] += pricing.tts_cost(provider or model, mu.characters_count)
        duration_min = (time.monotonic() - self._t0) / 60
        cost["transport_usd"] = duration_min * pricing.price("livekit_per_min")
        cost = {k: round(v, 6) for k, v in cost.items()}
        cost["total_usd"] = round(sum(cost.values()), 6)
        cost["per_minute_usd"] = round(cost["total_usd"] / duration_min, 6) if duration_min > 0 else None
        u = {k: round(v, 2) if isinstance(v, float) else v for k, v in u.items()}
        u["llm_history_trimmed_tokens"] = self.history_trimmed_tokens
        u["llm_cached_ratio"] = round(u["llm_cached_tokens"] / u["llm_input_tokens"], 3) if u["llm_input_tokens"] else None
        savings["history_trim_usd"] = self.history_trimmed_tokens / 1e6 * pricing.llm_input_price(strong_model)
        cost["savings"] = {k: round(v, 6) for k, v in savings.items()}
        return u, cost

    def outcome(self) -> str:
        """booked / rescheduled / cancelled / answered count as resolved; handoff is
        an escalation (with a summary for staff); abandoned and no_speech are neither."""
        done = [a["action"] for a in self.actions if a["action"] in {"booked", "rescheduled", "cancelled"}]
        if done:
            return done[-1]
        if any(a["action"] == "handoff" for a in self.actions):
            return "handoff"
        if any(t["role"] == "user" for t in self.transcript):
            return "answered" if self.turns else "abandoned"
        return "no_speech"

    def summary(self, usage: Any = None, language: str | None = None) -> dict[str, Any]:
        e2e = [t["e2e_ms"] for t in self.turns if t.get("e2e_ms")]

        def avg(key: str) -> float | None:
            vals = [t[key] for t in self.turns if t.get(key) is not None]
            return round(statistics.mean(vals)) if vals else None

        usage_d, cost = self.usage_and_cost(usage)
        ended = datetime.now(timezone.utc)
        return {
            "channel": self.channel,
            "started_at": self.started_at.isoformat(timespec="seconds"),
            "ended_at": ended.isoformat(timespec="seconds"),
            "duration_s": round((ended - self.started_at).total_seconds(), 1),
            "language": language or ",".join(sorted(self.languages)) or None,
            "outcome": self.outcome(),
            "turn_count": len(self.turns),
            "tool_calls": self.tool_calls,
            "errors": self.errors,
            "interruptions": self.interruptions,
            "latency": {
                "e2e_ms_avg": round(statistics.mean(e2e)) if e2e else None,
                "e2e_ms_p50": _pct(e2e, 50),
                "e2e_ms_p95": _pct(e2e, 95),
                "e2e_ms_all": e2e,
                "llm_ttft_ms_avg": avg("llm_ttft_ms"),
                "tts_ttfb_ms_avg": avg("tts_ttfb_ms"),
                "eou_ms_avg": avg("eou_ms"),
                "stt_ms_avg": avg("stt_ms"),
            },
            "usage": usage_d,
            "cost": cost,
            "models": self.models,
            "routing": dict(self.router.counts) if self.router is not None else {},
            "kb_prefetch_hits": self.kb_prefetch_hits,
            "transfer": self.transfer_summary(),
            "llm_requests": {
                "count": len(self.llm_request_tokens),
                "est_tokens_avg": round(statistics.mean(self.llm_request_tokens)) if self.llm_request_tokens else None,
                "est_tokens_max": max(self.llm_request_tokens) if self.llm_request_tokens else None,
                "rate_limit_waits": self.rate_limit_waits,
            },
            "actions": self.actions,
            "turn_metrics": self.turns,
            "transcript": [{**t, "text": self.redactor(t["text"])} for t in self.transcript],
        }
