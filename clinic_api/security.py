"""Request authentication and rate limiting."""

from __future__ import annotations

import hmac
import threading
import time
from collections import defaultdict, deque

from fastapi import Header, HTTPException, Request, status

from shared.config import get_settings


def require_agent_key(x_agent_key: str = Header(default="", alias="X-Agent-Key")) -> None:
    """Endpoints that change bookings are only callable by the voice agent (or an
    integration that holds the same key)."""
    expected = get_settings().agent_api_key
    if not x_agent_key or not hmac.compare_digest(x_agent_key, expected):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing or invalid X-Agent-Key")


def require_dashboard_token(request: Request) -> None:
    """Dashboard reads are open on localhost unless DASHBOARD_TOKEN is set."""
    expected = get_settings().dashboard_token
    if not expected:
        return
    auth = request.headers.get("authorization", "")
    token = auth.removeprefix("Bearer ").strip() or request.query_params.get("token", "")
    if not token or not hmac.compare_digest(token, expected):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "dashboard token required")


class RateLimiter:
    """Sliding-window limiter per client IP (in memory, good for a single instance)."""

    def __init__(self, per_minute: int) -> None:
        self.per_minute = per_minute
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            q = self._hits[key]
            while q and now - q[0] > 60:
                q.popleft()
            if len(q) >= self.per_minute:
                raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too many call attempts, try again in a minute")
            q.append(now)
