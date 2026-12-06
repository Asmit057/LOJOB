"""LLM provider abstraction. The app works without any provider (rule-based fallback)."""

import asyncio
import threading
import time
from typing import Any, Protocol

from app.core.config import get_settings


class LLMError(Exception):
    """Any provider failure (network, quota, invalid output). Callers fall back gracefully."""


class LLMProvider(Protocol):
    name: str

    async def complete_json(self, *, system: str, user: str) -> dict[str, Any]:
        """Return the model's reply parsed as a JSON object."""
        ...


class RateLimiter:
    """Spaces requests evenly (free AI plans allow only a few per minute).

    Thread-safe and not tied to an event loop: the API, Celery tasks and the browser thread each run their own loop.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._next = 0.0

    def reserve(self, per_minute: int) -> float:
        """Book the next free slot and return how long to wait for it (0 when unlimited)."""
        if per_minute <= 0:
            return 0.0
        gap = 60.0 / per_minute
        with self._lock:
            now = time.monotonic()
            slot = max(now, self._next)
            self._next = slot + gap
            return slot - now

    async def wait(self, per_minute: int) -> None:
        delay = self.reserve(per_minute)
        if delay > 0:
            await asyncio.sleep(delay)


rate_limiter = RateLimiter()


def ai_enabled() -> bool:
    return get_settings().ai() is not None


def get_llm_provider() -> LLMProvider | None:
    cfg = get_settings().ai()
    if cfg is None or not cfg.model:
        return None
    from app.ai_engine.openai_provider import OpenAIProvider

    return OpenAIProvider(cfg)
