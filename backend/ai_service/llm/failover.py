"""A model call that survives one endpoint going down.

What a turn, a query draft or a summary calls the model through
(:class:`Answering`):

* **The gate.** Each call waits for a slot on this replica (``llm/gate.py``).
* **A breaker per connection.** Three failures in a row open it for 30
  seconds; while open, the connection is skipped for the fallback.
* **Failover.** When the primary fails before producing anything, the call
  goes to the administrator's fallback connection. That covers an endpoint
  that can't be reached, times out, is rate limited, or sends an answer this
  adapter can't read. A refused sign-in or a rejected request never fails
  over: the fallback would be refused the same way, or the request is at
  fault.
* **What served it.** ``served_by`` names the connection that answered the
  last call, and ``usage`` adds up every call's tokens.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import AsyncIterator, Callable, Optional

from backend.app.jobs import metrics
from backend.common.adapters.circuit import _AsyncCircuitBreaker, _BreakerOpenError

from .gate import gate
from .types import (
    CompletionRequest, CompletionResult, LlmError, StreamEvent, TextDelta, ToolCallsReady, Usage,
    UsageReport,
)

logger = logging.getLogger(__name__)

#: Failures that say the endpoint, not the request, is the problem.
FAILOVER_CODES = frozenset({"timeout", "unavailable", "rate_limited", "protocol"})
BREAKER_FAILURES = 3
BREAKER_RESET_SECONDS = 30

_breakers: dict[str, _AsyncCircuitBreaker] = {}


def breaker(connection_id: str) -> _AsyncCircuitBreaker:
    found = _breakers.get(connection_id)
    if found is None:
        found = _breakers[connection_id] = _AsyncCircuitBreaker(
            name=f"ai-model:{connection_id}", fail_max=BREAKER_FAILURES, reset_timeout=BREAKER_RESET_SECONDS)
    return found


def reset_breakers() -> None:
    _breakers.clear()


@dataclass(frozen=True)
class Route:
    connection_id: str
    name: str
    provider: object  # a CompletionProvider


class Answering:
    """The model, as one caller sees it for one turn, draft or summary."""

    def __init__(self, primary: Route, fallback: Optional[Route] = None, *,
                 on_failover: Optional[Callable[[str, str], None]] = None) -> None:
        self.primary, self.fallback = primary, fallback
        self.on_failover = on_failover
        self.name = primary.name
        self.served_by = primary.name
        self.failed_over = False
        self.usage = Usage()

    def model_for(self, role: str) -> str:
        return self.primary.provider.model_for(role)

    def _routes(self) -> list[Route]:
        return [r for r in (self.primary, self.fallback) if r is not None]

    async def _admit(self, route: Route, routes: list[Route]) -> bool:
        """Whether ``route``'s breaker lets a call through; an open last route is an error."""
        try:
            await breaker(route.connection_id)._acquire_call_slot()
            return True
        except _BreakerOpenError:
            metrics.gauge_set("ai_breaker_open", 1, connection=route.name)
            if route is routes[-1]:
                raise LlmError("unavailable", f"{route.name} is failing; it is tried again shortly.") from None
            self._fell_over(route, routes[routes.index(route) + 1], "breaker_open")
            return False

    async def _failed(self, route: Route, exc: LlmError, started: float) -> None:
        self._count(route, exc.code, started)
        if exc.code in FAILOVER_CODES:
            state, _ = await breaker(route.connection_id)._record_failure()
            metrics.gauge_set("ai_breaker_open", 1 if state == "open" else 0, connection=route.name)

    async def _succeeded(self, route: Route, started: float, usage: Usage) -> None:
        await breaker(route.connection_id)._record_success()
        metrics.gauge_set("ai_breaker_open", 0, connection=route.name)
        self._count(route, "ok", started)
        self.served_by = route.name
        self.usage = self.usage + usage
        for kind, value in (("input", usage.input_tokens), ("output", usage.output_tokens),
                            ("cached_input", usage.cached_input_tokens)):
            if value:
                metrics.increment("ai_tokens_total", value, connection=route.name, kind=kind)

    @staticmethod
    def _count(route: Route, outcome: str, started: float) -> None:
        metrics.increment("ai_model_calls_total", connection=route.name, outcome=outcome)
        metrics.observe("ai_model_call_seconds", time.monotonic() - started, connection=route.name)

    def _fell_over(self, frm: Route, to: Route, why: str) -> None:
        logger.warning("AI model %r did not answer (%s); asking %r", frm.name, why, to.name)
        metrics.increment("ai_failovers_total", **{"from": frm.name, "to": to.name})
        if not self.failed_over and self.on_failover is not None:
            self.on_failover(frm.name, to.name)
        self.failed_over = True

    async def stream(self, request: CompletionRequest) -> AsyncIterator[StreamEvent]:
        async with gate().slot():
            routes = self._routes()
            for i, route in enumerate(routes):
                if not await self._admit(route, routes):
                    continue
                started, produced, usage = time.monotonic(), False, Usage()
                try:
                    async for event in route.provider.stream(request):
                        if isinstance(event, (TextDelta, ToolCallsReady)):
                            produced = True
                        elif isinstance(event, UsageReport):
                            usage = event.usage
                        yield event
                except LlmError as exc:
                    await self._failed(route, exc, started)
                    if produced or i == len(routes) - 1 or exc.code not in FAILOVER_CODES:
                        raise
                    self._fell_over(route, routes[i + 1], exc.code)
                    continue
                await self._succeeded(route, started, usage)
                return

    async def complete(self, request: CompletionRequest) -> CompletionResult:
        async with gate().slot():
            routes = self._routes()
            for i, route in enumerate(routes):
                if not await self._admit(route, routes):
                    continue
                started = time.monotonic()
                try:
                    result = await route.provider.complete(request)
                except LlmError as exc:
                    await self._failed(route, exc, started)
                    if i == len(routes) - 1 or exc.code not in FAILOVER_CODES:
                        raise
                    self._fell_over(route, routes[i + 1], exc.code)
                    continue
                await self._succeeded(route, started, result.usage)
                return result
        raise LlmError("not_configured", "No AI model is connected yet.")  # no routes: never reached
