"""Spread LLM calls across Groq models and live within the free tier.

Groq's free tier limits each model separately (8,000 tokens per minute for the
GPT-OSS models), and the limits belong to the account, not the key. ModelPool:

- keeps a 60 second ledger of the tokens each model used (cached prompt tokens
  don't count towards Groq's limits) and sends a request to the first model in
  its preference order that has room for it, so most 429s never happen
- on a 429 reads how long Groq asked to wait ("try again in 7.5s" / retry-after),
  rests that model for that long and moves on to the next model straight away
- when every model is resting, starts the reply with a short filler ("One moment,
  please", spoken straight away because replies stream to TTS) and waits up to
  max_wait_s for the first model to come back, instead of failing the turn

Unlike LiveKit's FallbackAdapter it never sends background "recovery" requests,
which would spend the same scarce tokens.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import re
import time
from collections import deque
from collections.abc import Callable
from typing import Any, ClassVar

from livekit.agents import llm as lk_llm
from livekit.agents._exceptions import APIConnectionError, APIError, APIStatusError, APITimeoutError
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS, NOT_GIVEN

log = logging.getLogger("voice_agent.ratelimit")

WINDOW_S = 60.0
_RETRY_IN = re.compile(r"try again in\s+(?:(\d+)m)?\s*([\d.]+)\s*(ms|s)?", re.IGNORECASE)


def retry_after_s(err: Exception, default: float = 10.0) -> float:
    """Seconds Groq asked us to wait, from the error message or body."""
    texts = [str(err), str(getattr(err, "message", "")), str(getattr(err, "body", ""))]
    for text in texts:
        m = _RETRY_IN.search(text)
        if m:
            minutes = int(m.group(1) or 0)
            value = float(m.group(2))
            if (m.group(3) or "s").lower() == "ms":
                value /= 1000
            return min(120.0, minutes * 60 + value)
        m = re.search(r"retry[-_ ]after['\"]?\s*[:=]\s*['\"]?([\d.]+)", text, re.IGNORECASE)
        if m:
            return min(120.0, float(m.group(1)))
    return default


class TokenLedger:
    """Tokens used per model over the last minute, plus rests after a 429.
    Shared by every pool in a worker process, because Groq's limits are per account."""

    def __init__(self, tpm_limit: int = 8000, clock: Callable[[], float] = time.monotonic) -> None:
        self.tpm_limit = tpm_limit
        self.clock = clock
        self._used: dict[str, deque[tuple[float, int]]] = {}
        self._rest_until: dict[str, float] = {}

    def _prune(self, model: str) -> deque[tuple[float, int]]:
        q = self._used.setdefault(model, deque())
        now = self.clock()
        while q and now - q[0][0] > WINDOW_S:
            q.popleft()
        return q

    def used(self, model: str) -> int:
        return sum(n for _, n in self._prune(model))

    def record(self, model: str, tokens: int) -> None:
        if tokens > 0:
            self._prune(model).append((self.clock(), int(tokens)))

    def rest(self, model: str, seconds: float) -> None:
        self._rest_until[model] = max(self._rest_until.get(model, 0.0), self.clock() + max(0.5, seconds))

    def resting_for(self, model: str) -> float:
        return max(0.0, self._rest_until.get(model, 0.0) - self.clock())

    def has_room(self, model: str, tokens: int) -> bool:
        return self.resting_for(model) == 0 and self.used(model) + tokens <= self.tpm_limit

    def wait_for_room(self, model: str, tokens: int) -> float:
        """Seconds until this model can take a request of this size."""
        wait = self.resting_for(model)
        q = self._prune(model)
        used = sum(n for _, n in q)
        now = self.clock()
        for ts, n in q:
            if used + tokens <= self.tpm_limit:
                break
            used -= n
            wait = max(wait, ts + WINDOW_S - now)
        return wait


class ModelPool(lk_llm.LLM):
    """One LLM interface over several models, tried in order of preference."""

    def __init__(
        self,
        instances: list[lk_llm.LLM],
        ledger: TokenLedger,
        estimate: Callable[[lk_llm.ChatContext, list[Any]], int] | None = None,
        max_wait_s: float = 6.0,
        attempt_timeout: float = 8.0,
    ) -> None:
        super().__init__()
        if not instances:
            raise ValueError("ModelPool needs at least one model")
        self.instances = instances
        self.ledger = ledger
        self.estimate = estimate or (lambda ctx, tools: 1000)
        self.max_wait_s = max_wait_s
        self.attempt_timeout = attempt_timeout
        self.on_wait: Callable[[float], Any] | None = None  # called once per request that has to wait
        self.filler: Callable[[], str] | None = None  # text spoken while waiting, e.g. "One moment, please."
        self.served: dict[str, int] = {}
        self.rate_limited = 0
        self._last = instances[0]
        for inst in instances:
            inst.on("metrics_collected", self._forward_metrics)

    def _forward_metrics(self, *args: Any, **kwargs: Any) -> None:
        self.emit("metrics_collected", *args, **kwargs)

    @property
    def model(self) -> str:
        return self._last.model

    @property
    def provider(self) -> str:
        return self._last.provider

    def chat(
        self,
        *,
        chat_ctx: lk_llm.ChatContext,
        tools: list[Any] | None = None,
        conn_options=DEFAULT_API_CONNECT_OPTIONS,
        parallel_tool_calls=NOT_GIVEN,
        tool_choice=NOT_GIVEN,
        extra_kwargs=NOT_GIVEN,
    ) -> lk_llm.LLMStream:
        return PoolStream(self, chat_ctx=chat_ctx, tools=tools or [], conn_options=conn_options,
                          parallel_tool_calls=parallel_tool_calls, tool_choice=tool_choice, extra_kwargs=extra_kwargs)

    def prewarm(self, *, loop=None) -> None:
        for inst in self.instances:
            try:
                inst.prewarm(loop=loop)
            except Exception:  # pragma: no cover
                pass

    async def aclose(self) -> None:
        for inst in self.instances:
            inst.off("metrics_collected", self._forward_metrics)
            await inst.aclose()


class PoolStream(lk_llm.LLMStream):
    _llm_request_span_name: ClassVar[str] = "llm_model_pool"
    _llm_attempt_span_name: ClassVar[str | None] = None
    _genai_operation_name: ClassVar[str | None] = None

    def __init__(self, pool: ModelPool, *, chat_ctx, tools, conn_options, parallel_tool_calls, tool_choice,
                 extra_kwargs) -> None:
        # the pool handles retries itself (other models first), so the base class must not
        super().__init__(pool, chat_ctx=chat_ctx, tools=tools,
                         conn_options=dataclasses.replace(conn_options, max_retry=0))
        self._pool = pool
        self._kwargs = dict(parallel_tool_calls=parallel_tool_calls, tool_choice=tool_choice,
                            extra_kwargs=extra_kwargs)
        self._inner_conn = dataclasses.replace(conn_options, max_retry=0, timeout=pool.attempt_timeout)

    async def _run(self) -> None:
        pool, ledger = self._pool, self._pool.ledger
        need = min(pool.estimate(self._chat_ctx, self._tools), ledger.tpm_limit)
        deadline = time.monotonic() + pool.max_wait_s
        told_caller = False
        optimistic = False
        last_error: Exception | None = None
        while True:
            # a model with room in its per-minute budget, in order of preference; once waiting
            # longer isn't possible, any model Groq hasn't told us to rest (the ledger is an estimate)
            candidates = [m for m in pool.instances
                          if (ledger.resting_for(m.model) == 0 if optimistic else ledger.has_room(m.model, need))]
            for inst in candidates:
                sent = False
                try:
                    async with inst.chat(chat_ctx=self._chat_ctx, tools=self._tools, conn_options=self._inner_conn,
                                         **self._kwargs) as stream:
                        async for chunk in stream:
                            if chunk.usage is not None:
                                u = chunk.usage
                                ledger.record(inst.model, (u.prompt_tokens - (u.prompt_cached_tokens or 0))
                                              + u.completion_tokens)
                            if chunk.delta is not None:
                                sent = True
                            self._event_ch.send_nowait(chunk)
                    pool._last = inst
                    pool.served[inst.model] = pool.served.get(inst.model, 0) + 1
                    return
                except APIStatusError as e:
                    last_error = e
                    if sent:
                        raise
                    if e.status_code == 429:
                        wait = retry_after_s(e)
                        pool.rate_limited += 1
                        ledger.rest(inst.model, wait)
                        log.warning("%s rate limited, resting it %.1f s", inst.model, wait)
                    elif e.status_code >= 500 or e.status_code in (408, 499):
                        ledger.rest(inst.model, 3.0)
                        log.warning("%s returned %s, trying the next model", inst.model, e.status_code)
                    else:
                        raise
                except (APIConnectionError, APITimeoutError) as e:
                    last_error = e
                    if sent:
                        raise
                    ledger.rest(inst.model, 3.0)
                    log.warning("%s unavailable (%s), trying the next model", inst.model, type(e).__name__)

            if optimistic:
                waits = [ledger.resting_for(m.model) for m in pool.instances]
            else:
                waits = [ledger.wait_for_room(m.model, need) for m in pool.instances]
            wait = max(0.25, min(waits))
            if time.monotonic() + wait > deadline:
                if not optimistic and any(ledger.resting_for(m.model) == 0 for m in pool.instances):
                    optimistic = True
                    continue
                raise APIStatusError(
                    f"all models are rate limited for another {wait:.0f} s", status_code=429,
                    body={"retry_after": wait}, retryable=False,
                ) from last_error
            if not told_caller:
                told_caller = True
                try:
                    if pool.on_wait is not None:
                        pool.on_wait(wait)
                    text = pool.filler() if pool.filler is not None else ""
                    if text:
                        self._event_ch.send_nowait(lk_llm.ChatChunk(
                            id=f"filler-{id(self)}", delta=lk_llm.ChoiceDelta(role="assistant", content=text + " ")))
                except Exception:  # pragma: no cover - a filler must never break the turn
                    log.exception("rate-limit filler failed")
            log.info("all models busy; waiting %.1f s", wait)
            await asyncio.sleep(wait)

    async def _metrics_monitor_task(self, event_aiter) -> None:
        # the model that served the request reports its own metrics (forwarded by the pool)
        async for _ in event_aiter:
            pass


__all__ = ["ModelPool", "TokenLedger", "retry_after_s", "APIError"]
