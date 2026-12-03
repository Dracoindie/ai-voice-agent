"""Fast/strong model routing.

Every turn goes to one of two models:
- fast (Llama 3.1 8B): small talk and questions the approved knowledge base
  already answered for this turn (the passages are injected before the LLM runs)
- strong (Llama 3.3 70B with the 8B as failover): anything that may need a tool
  or touches a booking, identity or a handoff

The receptionist sets the route for each user turn in on_user_turn_completed;
tool follow-ups in the same turn keep that route. When unsure, it picks strong.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from typing import Any

from livekit.agents import llm as lk_llm
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS, NOT_GIVEN

log = logging.getLogger("voice_agent.routing")

# Words that mean the caller may want to act on a booking or needs a person.
_TRANSACTIONAL = re.compile(
    r"\b(book|booking|appointment|appoint|slot|available|availability|free|reschedul\w*|move|shift|change|"
    r"cancel\w*|postpone|prepone|tomorrow|today|monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
    r"morning|afternoon|evening|am|pm|o'?clock|\d{1,2}[:.]\d{2}|\d{3,}|my name|name is|number|human|person|"
    r"staff|manager|someone|transfer|complaint|refund|reference|ref|verify|doctor|dr|kal|parso|aaj|subah|shaam|"
    r"dopahar|baje|samay|time|naam|mobile|phone|insaan|aadmi)\b|"
    r"(बुक|अपॉइंटमेंट|अपॉइंटमेंट|कैंसल|रद्द|बदल|कल|परसों|आज|सुबह|शाम|दोपहर|बजे|डॉक्टर|नाम|नंबर|स्टाफ|इंसान|समय)",
    re.IGNORECASE,
)


def route_for(text: str, kb_found: bool, in_flow: bool) -> str:
    """'fast' only for a knowledge-base question outside any booking flow."""
    if in_flow or not kb_found:
        return "strong"
    return "strong" if _TRANSACTIONAL.search(text or "") else "fast"


class RouterLLM(lk_llm.LLM):
    def __init__(self, fast: lk_llm.LLM, strong: lk_llm.LLM, choose: Callable[[Any], str]) -> None:
        super().__init__()
        self.fast = fast
        self.strong = strong
        self._choose = choose
        self.counts = {"fast": 0, "strong": 0}
        for inst in (fast, strong):
            inst.on("metrics_collected", self._forward_metrics)

    def _forward_metrics(self, *args: Any, **kwargs: Any) -> None:
        self.emit("metrics_collected", *args, **kwargs)

    @property
    def model(self) -> str:
        return self.strong.model

    @property
    def provider(self) -> str:
        return self.strong.provider

    def pick(self, chat_ctx: lk_llm.ChatContext) -> lk_llm.LLM:
        try:
            route = self._choose(chat_ctx)
        except Exception:  # pragma: no cover - routing must never break a turn
            log.exception("routing failed; using the strong model")
            route = "strong"
        route = route if route in self.counts else "strong"
        self.counts[route] += 1
        return self.fast if route == "fast" else self.strong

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
        return self.pick(chat_ctx).chat(
            chat_ctx=chat_ctx, tools=tools, conn_options=conn_options,
            parallel_tool_calls=parallel_tool_calls, tool_choice=tool_choice, extra_kwargs=extra_kwargs,
        )

    def prewarm(self, *, loop=None) -> None:
        for inst in (self.fast, self.strong):
            try:
                inst.prewarm(loop=loop)
            except Exception:  # pragma: no cover
                pass

    async def aclose(self) -> None:
        for inst in (self.fast, self.strong):
            inst.off("metrics_collected", self._forward_metrics)
            await inst.aclose()
