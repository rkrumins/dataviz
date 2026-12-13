"""How many model calls this replica makes at once.

A gateway, a quota or the service's own memory has a ceiling. Past it, a model
call waits its turn here (``AI_MAX_INFLIGHT_MODEL_CALLS``), and the person is
told how many are ahead (:data:`on_queued`, set by the turn). A call that
waits longer than ``AI_MODEL_QUEUE_TIMEOUT_SECONDS`` fails as ``busy``.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import AsyncIterator, Callable, Optional

from backend.app.jobs import metrics

from .types import LlmError

#: Told how many calls are ahead when one has to wait, then 0 when it goes.
on_queued: ContextVar[Optional[Callable[[int], None]]] = ContextVar("ai_model_on_queued", default=None)


class ModelGate:
    def __init__(self, limit: int, timeout_seconds: float) -> None:
        self.limit = max(1, limit)
        self.timeout_seconds = timeout_seconds
        self._free = asyncio.Semaphore(self.limit)
        self.waiting = 0

    @asynccontextmanager
    async def slot(self) -> AsyncIterator[None]:
        if self._free.locked() or self.waiting:
            ahead = self.waiting
            self.waiting += 1
            metrics.gauge_set("ai_model_queue_waiting", self.waiting)
            tell = on_queued.get()
            if tell is not None:
                tell(ahead + 1)
            waited = asyncio.get_running_loop().time()
            try:
                await asyncio.wait_for(self._free.acquire(), self.timeout_seconds)
            except TimeoutError:
                raise LlmError("busy", "Too many questions are being answered right now.") from None
            finally:
                self.waiting -= 1
                metrics.gauge_set("ai_model_queue_waiting", self.waiting)
                metrics.observe("ai_model_queue_wait_seconds", asyncio.get_running_loop().time() - waited)
            if tell is not None:
                tell(0)
        else:
            await self._free.acquire()
        try:
            yield
        finally:
            self._free.release()


_gate: Optional[ModelGate] = None


def gate() -> ModelGate:
    global _gate
    if _gate is None:
        from ..config import get_config

        config = get_config()
        _gate = ModelGate(config.max_inflight_model_calls, config.model_queue_timeout_seconds)
    return _gate


def reset_for_tests(limit: Optional[int] = None, timeout_seconds: float = 20.0) -> None:
    global _gate
    _gate = ModelGate(limit, timeout_seconds) if limit else None
