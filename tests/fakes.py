"""A scripted LLM so the real agent, tools and API can be tested end to end
without any provider keys. Each chat() call returns the next scripted step."""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

from livekit.agents import llm
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS


class ScriptedLLM(llm.LLM):
    def __init__(self, steps: list[dict[str, Any]], model: str = "scripted") -> None:
        super().__init__()
        self._model = model
        self.steps = list(steps)
        self.seen_contexts: list[llm.ChatContext] = []

    @property
    def model(self) -> str:
        return self._model

    @property
    def provider(self) -> str:
        return "test"

    def chat(self, *, chat_ctx, tools=None, conn_options=DEFAULT_API_CONNECT_OPTIONS, **kwargs):
        self.seen_contexts.append(chat_ctx.copy())
        step = self.steps.pop(0) if self.steps else {"text": "Okay."}
        return _Stream(self, chat_ctx=chat_ctx, tools=tools or [], conn_options=conn_options, step=step)


class _Stream(llm.LLMStream):
    def __init__(self, llm_, *, chat_ctx, tools, conn_options, step):
        super().__init__(llm_, chat_ctx=chat_ctx, tools=tools, conn_options=conn_options)
        self._step = step

    async def _run(self) -> None:
        rid = str(uuid.uuid4())
        if self._step.get("delay"):  # simulate a slow model, e.g. to interrupt it mid-reply
            await asyncio.sleep(self._step["delay"])
        if self._step.get("rate_limited"):  # Groq's 429, with its "try again in" hint
            from livekit.agents._exceptions import APIStatusError

            raise APIStatusError(f"Rate limit reached. Please try again in {self._step['rate_limited']}s.",
                                 status_code=429)
        if "tool" in self._step:
            call = llm.FunctionToolCall(
                name=self._step["tool"], arguments=json.dumps(self._step.get("args", {})), call_id="call_" + rid[:8]
            )
            self._event_ch.send_nowait(llm.ChatChunk(id=rid, delta=llm.ChoiceDelta(role="assistant", tool_calls=[call])))
        else:
            self._event_ch.send_nowait(llm.ChatChunk(id=rid, delta=llm.ChoiceDelta(role="assistant", content=self._step["text"])))
        self._event_ch.send_nowait(
            llm.ChatChunk(id=rid, usage=llm.CompletionUsage(completion_tokens=10, prompt_tokens=100, total_tokens=110))
        )
