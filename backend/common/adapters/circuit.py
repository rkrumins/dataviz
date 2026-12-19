"""Per-instance circuit breaker for external-adapter bulkheading.

Wraps any object (typically a :class:`GraphDataProvider` implementation) in a
transparent async proxy whose method calls route through a minimal async
state machine (CLOSED → OPEN → HALF_OPEN → …). When the downstream fails
past the configured threshold, the breaker opens; subsequent calls then
fail fast with :class:`ProviderUnavailable` — no socket I/O, no coroutine
scheduling, no event-loop stall. Consumers (e.g. FastAPI exception
handlers) map the exception to an HTTP 503 with a ``Retry-After`` header.

Why we rolled our own state machine instead of using `pybreaker.call_async`:
`pybreaker` 1.x ships an async call helper that depends on ``tornado.gen``
— when Tornado is not installed the import silently binds ``gen`` to
``None`` and ``call_async`` raises ``NameError`` at first use. Rather than
pin a hidden Tornado dep, we keep the ~60 LOC state machine below and own
the invariants. The state transitions match pybreaker's semantics (and
mirror Release It!'s canonical description) so operators can reason about
it from existing literature.

Design notes
------------
* The breaker is **per target instance**, never global: one sick FalkorDB
  must not trip the breaker for a healthy Neo4j.
* Sync attributes, sync methods, dunder methods, and members listed in
  :data:`_UNWRAPPED_METHODS` pass through untouched. Only ``async def``
  methods are guarded.
* Only "network-class" errors count toward the failure budget. Logical
  errors (``ValueError``, ``KeyError``, ``ProviderConfigurationError``,
  etc.) are re-raised verbatim and do not affect breaker state — they
  indicate caller bugs, not downstream failure.
* Network errors are sanitized into :class:`ProviderUnavailable` at the
  proxy boundary so upstream code never has to reason about
  :mod:`redis.exceptions` vs builtin :class:`OSError` vs :mod:`httpx`
  exceptions.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import time
from enum import Enum
from typing import Any, Callable, Iterable

logger = logging.getLogger(__name__)


# Names that must NEVER be breaker-wrapped. ``close`` must run even when the
# breaker is open so pool resources can be freed during eviction; ``name`` is
# a property used for logging and must always be readable.
_UNWRAPPED_METHODS: frozenset[str] = frozenset({"close", "name"})


# Logical errors raised by adapter code — not downstream failures. Extended
# dynamically below with domain-specific logical exceptions when importable.
_DEFAULT_IGNORED_EXCEPTIONS: list[type[BaseException]] = [
    ValueError,
    KeyError,
    TypeError,
    AttributeError,
    NotImplementedError,
]

try:
    from backend.common.interfaces.provider import ProviderConfigurationError

    _DEFAULT_IGNORED_EXCEPTIONS.append(ProviderConfigurationError)
except Exception:  # pragma: no cover - import-time only
    pass

def register_logical_exception(exc_type: type[BaseException]) -> None:
    """Register a domain exception as a logical/control-flow signal.

    Exceptions registered here are re-raised untouched by guarded proxies —
    they are not counted as breaker failures and are not wrapped as
    :class:`ProviderUnavailable`. Use for cooperative-cancel signals and
    other control-flow exceptions that happen to inherit from ``Exception``.

    Idempotent. Must be called *before* the provider's
    :class:`CircuitBreakerProxy` is constructed; proxies snapshot the
    ignored set at ``__init__`` time. Calling from the defining module's
    top level (after the class is defined) is the supported pattern —
    that avoids the circular-import trap of having ``circuit.py`` reach
    sideways into application packages at its own import time.
    """
    if exc_type not in _DEFAULT_IGNORED_EXCEPTIONS:
        _DEFAULT_IGNORED_EXCEPTIONS.append(exc_type)


def _query_response_exceptions() -> tuple[type[BaseException], ...]:
    """Redis/FalkorDB *reply* errors: the server ANSWERED, with an error.

    A ``ResponseError`` — a Cypher syntax error, a query over the per-query
    memory ceiling, an unknown command, an ACL refusal — proves the downstream
    is reachable. Counting it toward the failure budget opened the breaker for
    every reader of a provider after three heavy queries, which the canvas then
    rendered as "graph service unavailable" while FalkorDB was serving fine.
    Excluded on purpose: ``ReadOnlyError`` (a write reaching a demoted master
    after a failover) is a topology problem the breaker SHOULD react to.

    Two kinds of reply are CAPACITY signals rather than rejected queries and
    are relabelled by ``breaker_guarded`` (see ``_capacity_reply``): a
    queue-full rejection (the server's queries, or one graph's writes)
    becomes ``ProviderBusy`` and its own query-timeout kill becomes
    ``ProviderTimeout``. Neither is counted.
    """
    try:
        from redis.exceptions import ReadOnlyError as _ReadOnlyError
        from redis.exceptions import ResponseError as _ResponseError
    except ImportError:  # pragma: no cover
        return ()
    _READ_ONLY_ERROR[0] = _ReadOnlyError
    return (_ResponseError,)


# Filled by _query_response_exceptions(); a one-slot list so the module-level
# predicate below can reference it without a second redis import.
_READ_ONLY_ERROR: list[type[BaseException] | None] = [None]


def _is_query_response_error(exc: BaseException) -> bool:
    """True for a server error REPLY that must not count as a breaker failure."""
    if not _QUERY_RESPONSE_EXCEPTIONS or not isinstance(exc, _QUERY_RESPONSE_EXCEPTIONS):
        return False
    read_only = _READ_ONLY_ERROR[0]
    return read_only is None or not isinstance(exc, read_only)


# FalkorDB answers two CAPACITY conditions as ordinary error replies, so they
# arrive as ``ResponseError`` exactly like a syntax error would — and used to
# surface as HTTP 500 GRAPH_QUERY_ERROR, which no client retries. Both mean
# "the server is up and busy": queue-full is ``MAX_QUEUED_QUERIES`` (the
# thread pool's queue is at capacity — the shape of a cold-cache stampede or
# of aggregation jobs and interactive reads sharing the instance), and the
# timeout is the server killing ONE query at the ``TIMEOUT`` the provider
# sent with it. Matched on the server's own message text
# (``EMSG_MAX_PENDING_QUERIES`` / ``EMSG_QUERY_TIMEOUT`` in FalkorDB's
# ``error_msgs.h``); case-insensitive so a prefix change upstream cannot
# silently demote either back to a 500.
_QUEUE_FULL_REPLY = "max pending queries exceeded"
_SERVER_TIMEOUT_REPLY = "query timed out"
# One graph's queue of writes is full: FalkorDB refuses a write past it ("Write queue is full:
# cannot accept additional write queries at this time. Please retry later."; 4.22.6 refused
# writes past about 1,024 queued on one graph). The same "up and busy", shed the same way.
_WRITE_QUEUE_FULL_REPLY = "write queue is full"


def _capacity_reply(exc: BaseException) -> str | None:
    """``"queue_full"`` / ``"server_timeout"`` for a capacity reply, else None."""
    text = str(exc).lower()
    if _QUEUE_FULL_REPLY in text or _WRITE_QUEUE_FULL_REPLY in text:
        return "queue_full"
    if _SERVER_TIMEOUT_REPLY in text:
        return "server_timeout"
    return None


def is_queue_full_reply(exc: BaseException) -> bool:
    """True for the store's ``MAX_QUEUED_QUERIES`` refusal.

    The proxy relabels this reply to ``ProviderBusy`` — but only for what
    reaches it. Code INSIDE a provider that catches broadly (a read ladder
    keeping the prefix it has, say) swallows the refusal first and answers
    200 with part of the rollup. A shed is flow control, not a short
    answer, so those call sites ask this and re-raise instead.
    """
    return _capacity_reply(exc) == "queue_full"


# Client-side pool exhaustion. redis-py raises ``MaxConnectionsError`` when a
# pool hands out its last socket, and it SUBCLASSES redis ``ConnectionError``
# — so it landed in ``_NETWORK_EXCEPTIONS`` below and a healthy store read as
# unreachable: three of them opened the breaker for every shard while the
# only thing wrong was that this process asked for more sockets than its own
# pool holds. It is the local mirror of the server's queue-full reply, and it
# is treated the same way: shed as busy, never counted, never a reconnect
# (rebuilding the client discards the pooled sockets that were the scarce
# resource in the first place).
def _pool_exhausted_exceptions() -> tuple[type[BaseException], ...]:
    try:
        from redis.exceptions import MaxConnectionsError as _MaxConnectionsError
    except ImportError:  # pragma: no cover
        return ()
    return (_MaxConnectionsError,)


# The caller's own deadline firing (``asyncio.wait_for`` around a Cypher
# query) is NOT evidence that the downstream is unreachable — it is evidence
# that ONE query was too slow for its budget. Keyed by class identity: redis's
# socket ``TimeoutError`` subclasses ``RedisError``, not the builtin, so a
# black-holed socket still lands in ``_NETWORK_EXCEPTIONS`` below. (On 3.11+
# ``asyncio.TimeoutError`` IS the builtin ``TimeoutError``, an ``OSError``
# subclass — which is why this clause must run BEFORE the network clause.)
_DEADLINE_EXCEPTIONS: tuple[type[BaseException], ...] = (asyncio.TimeoutError, TimeoutError)


def _default_network_exceptions() -> tuple[type[BaseException], ...]:
    """Build the tuple of exception classes treated as "downstream is sick"."""
    errors: list[type[BaseException]] = [
        ConnectionError,
        OSError,
    ]
    try:
        from redis.exceptions import ConnectionError as _RedisConnectionError
        from redis.exceptions import TimeoutError as _RedisTimeoutError

        errors.extend([_RedisConnectionError, _RedisTimeoutError])
    except ImportError:  # pragma: no cover
        pass
    # Redis Cluster / Sentinel topology errors. A *sustained* routing
    # failure (a single MOVED/ASK is retried transparently below the
    # proxy by the FalkorDB provider and never reaches here) means the
    # downstream is genuinely unreachable — trip the breaker. Each name
    # is added only if present, so this stays compatible across redis-py
    # versions that may not define every class.
    try:
        import redis.exceptions as _re

        for _name in (
            "ClusterError",
            "ClusterDownError",
            "MasterDownError",
            "MovedError",
            "AskError",
            "TryAgainError",
            "MasterNotFoundError",
            "SlaveNotFoundError",
        ):
            _cls = getattr(_re, _name, None)
            if isinstance(_cls, type) and issubclass(_cls, BaseException):
                errors.append(_cls)
    except ImportError:  # pragma: no cover
        pass
    try:
        import httpx

        errors.extend(
            [httpx.ConnectError, httpx.TimeoutException, httpx.NetworkError, httpx.ReadError]
        )
    except ImportError:  # pragma: no cover
        pass
    return tuple(errors)


_NETWORK_EXCEPTIONS = _default_network_exceptions()
_QUERY_RESPONSE_EXCEPTIONS = _query_response_exceptions()
_POOL_EXHAUSTED_EXCEPTIONS = _pool_exhausted_exceptions()


# Process-wide counters, monotonic since boot, surfaced on /health/deps so a
# release can be verified from a dashboard instead of a log grep: how often
# the proxy was asked to judge a slow query or a rejected query and correctly
# did NOT count it, versus how often it counted a real connection failure
# and how often a breaker actually opened. Plain ints mutated on the event
# loop — no lock needed.
_STATS: dict[str, int] = {
    "deadline_timeouts_not_counted": 0,
    "queue_full_not_counted": 0,
    "pool_exhaustion_not_counted": 0,
    "query_errors_not_counted": 0,
    "network_failures_counted": 0,
    "breaker_opens": 0,
    "breaker_pretrips": 0,
}


def breaker_stats() -> dict[str, int]:
    """Snapshot of the process-wide breaker counters (see ``_STATS``)."""
    return dict(_STATS)


# ── Capacity-signal listeners ──────────────────────────────────────────
# A capacity reply or a deadline miss is a fact about the DOWNSTREAM that
# other processes can act on — the aggregation writers yield their write
# duty cycle while interactive reads are being starved (see
# backend/app/services/aggregation/read_pressure.py). This module is
# generic and Redis-free, so it only publishes: the app registers a
# listener at startup. A listener is called synchronously with
# ``(kind, target)`` — kind is "queue_full", "server_timeout" or
# "deadline", target the wrapped provider — and must be cheap; an
# exception it raises is swallowed, never surfaced to the request.
_CAPACITY_LISTENERS: list[Callable[[str, Any], None]] = []


def register_capacity_listener(listener: Callable[[str, Any], None]) -> None:
    if listener not in _CAPACITY_LISTENERS:
        _CAPACITY_LISTENERS.append(listener)


def _notify_capacity(kind: str, target: Any) -> None:
    for listener in _CAPACITY_LISTENERS:
        try:
            listener(kind, target)
        except Exception as exc:  # noqa: BLE001 — a listener must never fail a request
            logger.debug("capacity listener %r failed on %s: %s", listener, kind, exc)


class BreakerState(str, Enum):
    """Classic circuit-breaker states. String values chosen to match
    :mod:`pybreaker` (``"closed"``, ``"open"``, ``"half-open"``) so any
    external tooling keyed on those strings keeps working."""

    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half-open"


class ProviderUnavailable(Exception):
    """Sanitized exception raised when a guarded adapter is unreachable.

    Carries a ``retry_after_seconds`` hint suitable for the HTTP
    ``Retry-After`` header. The low-level :mod:`redis` / :mod:`httpx` /
    :class:`OSError` cause is available via ``__cause__`` but never leaks
    beyond the proxy boundary in ``str(exc)``.
    """

    def __init__(
        self,
        provider_name: str,
        reason: str,
        retry_after_seconds: int = 30,
    ) -> None:
        self.provider_name = provider_name
        self.reason = reason
        self.retry_after_seconds = retry_after_seconds
        super().__init__(f"Provider '{provider_name}' unavailable: {reason}")


class ProviderBusy(ProviderUnavailable):
    """Phase 2 — flow-control signal, NOT a failure.

    Raised by a provider when its observed write-side latency has crept
    above the latency-quiesce threshold. Semantically distinct from
    ``ProviderUnavailable``:

    - ``ProviderUnavailable`` = the provider is broken (network down,
      breaker open, credentials wrong). Worker counts this against the
      retry budget; on exhaustion the job moves to ``failed``.
    - ``ProviderBusy`` = the provider is healthy but overloaded right
      now. Worker should **park the job** (preserve cursor / phase, do
      NOT increment retry_count, do NOT mark failed) and re-dispatch
      after the ``retry_after_seconds`` cooldown.

    The two share the same surface (``ProviderUnavailable`` ancestor)
    so existing HTTP handlers / metric emitters that filter on the
    parent type continue to work. New worker code can isinstance-check
    for ``ProviderBusy`` specifically to apply the park-and-resume
    treatment.
    """

    def __init__(
        self,
        provider_name: str,
        reason: str,
        retry_after_seconds: int = 30,
    ) -> None:
        super().__init__(provider_name, reason, retry_after_seconds)


class ProviderLoading(ProviderUnavailable):
    """Flow-control signal — the provider is starting up, NOT broken.

    Raised when a backing store reports it is loading its dataset into
    memory (e.g. FalkorDB / redis ``BusyLoadingError`` while replaying an
    RDB snapshot on restart). This is transient and self-resolving: the
    provider will answer normally once the load finishes.

    Subclasses ``ProviderUnavailable`` so existing HTTP handlers map it to
    503 + ``Retry-After`` unchanged, but it is registered as a *logical*
    (ignored) exception below so the circuit breaker does NOT count it
    toward ``fail_max`` — counting a warm-up as a failure would open the
    breaker for its reset window and turn a few-second reload into a
    30s+ outage. Per ``(provider_id, graph_name)`` like every other
    provider signal: one instance warming never affects another.
    """


class ProviderFailingOver(ProviderUnavailable):
    """Flow-control signal — the node holding this graph is restarting or
    failing over, NOT a store that is gone.

    In a Redis Cluster a node that stops answering is a routine, bounded
    event: the pod is rotated, the cluster notices after
    ``cluster-node-timeout``, a replica is promoted and the slots move. The
    right client behaviour is to come back in a few seconds, which is what
    ``retry_after_seconds`` (3) says.

    What used to happen instead: the refusal counted toward ``fail_max``,
    three of them opened the breaker for its whole reset window, and every
    user of that graph — not just the three who were unlucky — got
    "Circuit open; will probe downstream again in ~28s" for 30 s at a
    time, long after the promotion had finished. So this is registered as
    a *logical* exception like :class:`ProviderLoading`: the breaker never
    opens because a node is failing over, and it still opens for a store
    that is genuinely unreachable.

    Carries ``endpoint`` — the node that stopped answering — because the
    breaker's own text names none, and it is the first thing an operator
    needs.
    """

    def __init__(
        self,
        provider_name: str,
        reason: str,
        retry_after_seconds: int = 3,
        endpoint: str | None = None,
    ) -> None:
        super().__init__(provider_name, reason, retry_after_seconds)
        self.endpoint = endpoint


class ProviderTimeout(ProviderUnavailable, TimeoutError):
    """One operation exceeded its per-operation deadline — NOT an outage.

    Raised by the proxy when the wrapped call's own ``asyncio.wait_for``
    fires. Counting that toward ``fail_max`` opened the breaker after three
    slow queries (a heavy ``/nodes/query`` on a large graph, or a burst that
    queued behind the query semaphore) and then fast-failed EVERY read for
    the reset window, reported the provider ``unhealthy`` on the status
    endpoints and stamped ``X-Provider-Health: unreachable`` on responses —
    the canvas showed "graph service unavailable" while FalkorDB was up.

    Reachability is decided elsewhere: the manager's preflight PING and the
    connection-class errors below. A slow query is a capacity signal, so it is
    registered as a logical exception (the breaker ignores it) and mapped to
    HTTP 504 + ``Retry-After`` with a distinct ``PROVIDER_TIMEOUT`` code.

    Subclasses ``ProviderUnavailable`` so the stale-fallback cache and the
    worker retry budget keep treating it as "the provider could not answer
    right now", and ``TimeoutError`` so every existing
    ``except asyncio.TimeoutError`` around a provider call still classifies
    it as a timeout rather than a generic failure.
    """

    def __init__(
        self,
        provider_name: str,
        reason: str,
        retry_after_seconds: int = 2,
    ) -> None:
        super().__init__(provider_name, reason, retry_after_seconds)


# Register at import time (before any CircuitBreakerProxy is constructed) so
# the ``except proxy._ignored`` clause in breaker_guarded catches ProviderLoading
# ahead of the ``except ProviderUnavailable`` counting clause — a warming
# instance is re-raised untouched and its breaker stays closed. The same holds
# for every other signal that means "healthy, just not right now": a node
# rotating (ProviderFailingOver), one slow query (ProviderTimeout) and flow
# control (ProviderBusy) must all pass through a nested proxy uncounted.
#
# All four are load-bearing and were added by two different changes. Dropping
# any one of them re-opens an outage the other change removed, which is why
# backend/tests/test_logical_exceptions_registered.py pins the whole set.
register_logical_exception(ProviderLoading)
register_logical_exception(ProviderFailingOver)
register_logical_exception(ProviderTimeout)
register_logical_exception(ProviderBusy)


class _AsyncCircuitBreaker:
    """Minimal async-safe circuit-breaker state machine.

    Single instance owns state + a lock. Transitions are protected by the
    lock so concurrent callers cannot race into both OPEN and HALF_OPEN at
    once. The critical section is tiny — no I/O — so contention is
    negligible.
    """

    def __init__(
        self,
        *,
        name: str,
        fail_max: int,
        reset_timeout: int,
    ) -> None:
        self.name = name
        self.fail_max = fail_max
        self.reset_timeout = reset_timeout
        self._state = BreakerState.CLOSED
        self._fail_counter = 0
        self._opened_at: float | None = None
        # monotonic() of the last successful guarded call. Lets the manager's
        # request-path preflight skip its PING for a provider that real
        # traffic just proved reachable — zero added latency on the hot path
        # and no probe that could false-negative under load.
        self._last_success_at: float | None = None
        self._lock = asyncio.Lock()

    @property
    def current_state(self) -> str:
        """String form of the state (matches pybreaker's contract).

        Note: this property reads ``_state`` and ``_opened_at`` without the
        lock — it is intended for diagnostic / log-line use. Code that needs
        a consistent snapshot alongside a state mutation must obtain it from
        the value returned by ``_record_failure`` / ``_record_success``,
        which sample inside the critical section.
        """
        if self._state == BreakerState.OPEN:
            if (
                self._opened_at is not None
                and time.monotonic() - self._opened_at >= self.reset_timeout
            ):
                return BreakerState.HALF_OPEN.value
        return self._state.value

    @property
    def fail_counter(self) -> int:
        return self._fail_counter

    @property
    def last_success_at(self) -> float | None:
        """``time.monotonic()`` of the last successful guarded call, or None."""
        return self._last_success_at

    def open(self) -> None:
        """Manually trip the breaker (used by tests + diagnostics)."""
        self._state = BreakerState.OPEN
        self._opened_at = time.monotonic()
        if self._fail_counter < self.fail_max:
            self._fail_counter = self.fail_max
        _STATS["breaker_pretrips"] += 1

    async def _acquire_call_slot(self) -> None:
        """Raise if the breaker will not permit a call right now.

        In OPEN: raise if the reset_timeout hasn't elapsed; otherwise
        transition to HALF_OPEN and allow this single call through.
        """
        async with self._lock:
            if self._state == BreakerState.OPEN:
                assert self._opened_at is not None
                elapsed = time.monotonic() - self._opened_at
                if elapsed < self.reset_timeout:
                    raise _BreakerOpenError(retry_after_seconds=int(self.reset_timeout - elapsed))
                # Probe window has arrived — move to HALF_OPEN for exactly
                # one trial call.
                self._state = BreakerState.HALF_OPEN
                logger.info(
                    "Circuit breaker '%s' transition OPEN -> HALF_OPEN "
                    "(reset_timeout=%ds elapsed; probing downstream)",
                    self.name,
                    self.reset_timeout,
                )

    async def _record_success(self) -> tuple[str, int]:
        """Record a successful call. Returns (state_str, fail_counter) snapshot."""
        async with self._lock:
            self._fail_counter = 0
            self._state = BreakerState.CLOSED
            self._opened_at = None
            self._last_success_at = time.monotonic()
            return self._state.value, self._fail_counter

    async def _record_failure(self) -> tuple[str, int]:
        """Record a failed call. Returns (state_str, fail_counter) snapshot
        captured inside the critical section so callers can log a value
        consistent with the transition that just occurred."""
        async with self._lock:
            if self._state == BreakerState.HALF_OPEN:
                # Probe failed — re-open immediately.
                self._state = BreakerState.OPEN
                self._opened_at = time.monotonic()
                _STATS["breaker_opens"] += 1
                logger.info(
                    "Circuit breaker '%s' transition HALF_OPEN -> OPEN "
                    "(probe failed; reset_timeout=%ds)",
                    self.name,
                    self.reset_timeout,
                )
                return self._state.value, self._fail_counter
            self._fail_counter += 1
            if self._fail_counter >= self.fail_max:
                was_closed = self._state == BreakerState.CLOSED
                self._state = BreakerState.OPEN
                self._opened_at = time.monotonic()
                if was_closed:
                    _STATS["breaker_opens"] += 1
                    logger.info(
                        "Circuit breaker '%s' transition CLOSED -> OPEN "
                        "(fails=%d/%d; reset_timeout=%ds)",
                        self.name,
                        self._fail_counter,
                        self.fail_max,
                        self.reset_timeout,
                    )
            return self._state.value, self._fail_counter


class _BreakerOpenError(Exception):
    """Internal signal raised when the breaker refuses a call."""

    def __init__(self, retry_after_seconds: int) -> None:
        self.retry_after_seconds = retry_after_seconds
        super().__init__("circuit open")


class CircuitBreakerProxy:
    """Async proxy that routes every async-method call on ``target`` through a
    per-instance circuit breaker.

    Responsibility split: the proxy is a *state observer + fast-fail gate*.
    It classifies completed calls as healthy or sick, opens after the
    failure budget is exceeded, and short-circuits subsequent calls during
    the open window. It does **not** impose a deadline on the wrapped
    target. Per-operation deadlines are the wrapped target's responsibility
    because only the target knows the right granularity — a single query
    has a very different acceptable latency than a long-running batch
    method composed of many short, individually-deadlined operations. An
    outer proxy-level timeout would cancel healthy long-running orchestrations
    and falsely classify them as unhealthy, tripping the breaker on legitimate
    work.

    Parameters
    ----------
    target:
        The adapter instance to wrap (e.g. a :class:`GraphDataProvider`).
    name:
        Human-readable identifier used in breaker state and log lines.
    fail_max:
        Number of consecutive downstream failures before the breaker opens.
    reset_timeout:
        Seconds the breaker stays open before probing the downstream again
        (half-open state). Also surfaced as the ``Retry-After`` hint.
    extra_ignored_exceptions:
        Logical-error classes raised by *this* adapter that should not
        affect breaker state on top of the defaults.
    """

    def __init__(
        self,
        target: Any,
        name: str,
        *,
        fail_max: int = 5,
        reset_timeout: int = 30,
        extra_ignored_exceptions: Iterable[type[BaseException]] = (),
    ) -> None:
        self._target = target
        self._name = name
        self._ignored = tuple(_DEFAULT_IGNORED_EXCEPTIONS) + tuple(extra_ignored_exceptions)
        self._breaker = _AsyncCircuitBreaker(
            name=name,
            fail_max=fail_max,
            reset_timeout=reset_timeout,
        )

    # ── Introspection used by status endpoints + diagnostics ──────────

    @property
    def target(self) -> Any:
        """Access the wrapped adapter (bypasses the breaker)."""
        return self._target

    @property
    def breaker(self) -> _AsyncCircuitBreaker:
        return self._breaker

    @property
    def breaker_name(self) -> str:
        return self._name

    @property
    def breaker_state(self) -> str:
        return self._breaker.current_state

    def __repr__(self) -> str:
        return (
            f"CircuitBreakerProxy(name={self._name!r}, "
            f"state={self.breaker_state}, "
            f"fails={self._breaker.fail_counter}/{self._breaker.fail_max})"
        )

    # ── Call-forwarding machinery ─────────────────────────────────────

    def __getattr__(self, name: str) -> Any:
        # __getattr__ is only invoked when the attribute is not found on self,
        # so our own _target/_name/_breaker are safe from recursion.
        attr = getattr(self._target, name)

        # Pass-through for non-callables, private names, and members that must
        # never be breaker-guarded (close, name property).
        if not callable(attr) or name.startswith("_") or name in _UNWRAPPED_METHODS:
            return attr

        # Sync methods are not network-bound (they're local transforms,
        # configuration setters, etc.) — do not wrap.
        if not asyncio.iscoroutinefunction(attr):
            return attr

        proxy = self

        async def breaker_guarded(*args: Any, **kwargs: Any) -> Any:
            # Fast path: try to acquire a call slot. Raises _BreakerOpenError
            # immediately (no coroutine scheduling, no I/O) if the breaker is
            # open and has not yet elapsed its reset_timeout.
            try:
                await proxy._breaker._acquire_call_slot()
            except _BreakerOpenError as exc:
                raise ProviderUnavailable(
                    provider_name=proxy._name,
                    reason=(
                        f"Circuit open; will probe downstream again in "
                        f"~{exc.retry_after_seconds}s"
                    ),
                    retry_after_seconds=exc.retry_after_seconds,
                ) from None

            try:
                result = await attr(*args, **kwargs)
            except proxy._ignored:
                # Logical errors — re-raise untouched; breaker does not count these.
                raise
            except ProviderUnavailable as exc:
                # A nested adapter already sanitized this. Count it (downstream
                # is sick) and re-raise without double-wrapping.
                state_after, fails_after = await proxy._breaker._record_failure()
                logger.warning(
                    "Provider %s nested ProviderUnavailable on %s: %s (breaker=%s fails=%d/%d)",
                    proxy._name,
                    name,
                    exc,
                    state_after,
                    fails_after,
                    proxy._breaker.fail_max,
                )
                raise
            except _DEADLINE_EXCEPTIONS as exc:
                # The wrapped call's OWN per-operation deadline fired: one
                # query was too slow for its budget. Not a reachability
                # signal — never counted, the breaker stays closed. Surfaced
                # as ProviderTimeout (504 + Retry-After) so the client retries
                # the request instead of treating the provider as down.
                _STATS["deadline_timeouts_not_counted"] += 1
                logger.info(
                    "Provider %s deadline exceeded on %s: %s (breaker=%s, not counted)",
                    proxy._name,
                    name,
                    exc,
                    proxy._breaker.current_state,
                )
                _notify_capacity("deadline", proxy._target)
                raise ProviderTimeout(
                    provider_name=proxy._name,
                    reason=f"{name} exceeded its deadline: {exc}" if str(exc) else f"{name} exceeded its deadline",
                ) from exc
            except _POOL_EXHAUSTED_EXCEPTIONS as exc:
                # OUR pool ran out of sockets. That is a fact about this
                # process's sizing, not about the store, so it must not
                # count: the breaker is per provider and on a cluster a
                # provider is every shard, so counting local saturation
                # took a healthy fleet down. Shed as busy (429 +
                # Retry-After) — the same answer the store's own queue-full
                # gets — and leave the client alone.
                _STATS["pool_exhaustion_not_counted"] += 1
                logger.warning(
                    "Provider %s connection pool exhausted on %s: %s (breaker=%s, "
                    "not counted; shed as busy — raise FALKORDB_POOL_SIZE)",
                    proxy._name,
                    name,
                    exc,
                    proxy._breaker.current_state,
                )
                # Deliberately NOT a capacity signal: the capacity listener
                # makes the aggregation writers yield to relieve the STORE,
                # and this says nothing about the store.
                raise ProviderBusy(
                    provider_name=proxy._name,
                    reason=f"{name} deferred: this process's connection pool is full",
                    retry_after_seconds=1,
                ) from exc
            except _NETWORK_EXCEPTIONS as exc:
                _STATS["network_failures_counted"] += 1
                state_after, fails_after = await proxy._breaker._record_failure()
                logger.warning(
                    "Provider %s network error on %s: %s=%s (breaker=%s fails=%d/%d)",
                    proxy._name,
                    name,
                    type(exc).__name__,
                    exc,
                    state_after,
                    fails_after,
                    proxy._breaker.fail_max,
                )
                raise ProviderUnavailable(
                    provider_name=proxy._name,
                    reason=f"{type(exc).__name__}: {exc}",
                    retry_after_seconds=int(proxy._breaker.reset_timeout),
                ) from exc
            except Exception as exc:
                # A server error REPLY (bad Cypher, per-query memory cap,
                # ACL refusal) proves the downstream answered. Re-raise it
                # untouched: not counted, not relabelled as an outage.
                if _is_query_response_error(exc):
                    capacity = _capacity_reply(exc)
                    if capacity == "queue_full":
                        # MAX_QUEUED_QUERIES reached: shed this request as
                        # busy (429 + Retry-After) so the client retries in
                        # place, instead of a 500 it treats as a rejected
                        # query. The breaker stays closed — the server
                        # answered, it is merely full.
                        _STATS["queue_full_not_counted"] += 1
                        logger.warning(
                            "Provider %s query queue full on %s: %s (breaker=%s, "
                            "not counted; shed as busy)",
                            proxy._name,
                            name,
                            exc,
                            proxy._breaker.current_state,
                        )
                        _notify_capacity("queue_full", proxy._target)
                        raise ProviderBusy(
                            provider_name=proxy._name,
                            reason=f"{name} rejected: the graph server's query queue is full",
                            retry_after_seconds=1,
                        ) from exc
                    if capacity == "server_timeout":
                        # The server killed one query at the deadline the
                        # provider sent with it — the same slow-query case
                        # as the client's own wait_for, and the same 504.
                        _STATS["deadline_timeouts_not_counted"] += 1
                        logger.info(
                            "Provider %s server-side deadline exceeded on %s: %s "
                            "(breaker=%s, not counted)",
                            proxy._name,
                            name,
                            exc,
                            proxy._breaker.current_state,
                        )
                        _notify_capacity("server_timeout", proxy._target)
                        raise ProviderTimeout(
                            provider_name=proxy._name,
                            reason=f"{name} exceeded the server-side query deadline",
                        ) from exc
                    _STATS["query_errors_not_counted"] += 1
                    logger.info(
                        "Provider %s query rejected on %s: %s=%s (breaker=%s, not counted)",
                        proxy._name,
                        name,
                        type(exc).__name__,
                        exc,
                        proxy._breaker.current_state,
                    )
                    raise
                # Any other Exception subclass — count it (downstream is
                # misbehaving in a way we don't have a specific class for)
                # and re-raise as ProviderUnavailable. Note: Exception (not
                # BaseException) so CancelledError/KeyboardInterrupt pass
                # through untouched.
                state_after, fails_after = await proxy._breaker._record_failure()
                logger.warning(
                    "Provider %s unexpected error on %s: %s=%s (breaker=%s fails=%d/%d)",
                    proxy._name,
                    name,
                    type(exc).__name__,
                    exc,
                    state_after,
                    fails_after,
                    proxy._breaker.fail_max,
                )
                raise ProviderUnavailable(
                    provider_name=proxy._name,
                    reason=f"{type(exc).__name__}: {exc}",
                    retry_after_seconds=int(proxy._breaker.reset_timeout),
                ) from exc

            else:
                await proxy._breaker._record_success()
                return result

        # Signature transparency is not cosmetic. Callers introspect the
        # method they were handed to decide what to pass it — the drift probe
        # asks whether get_schema_stats accepts ``budget_s`` before handing
        # down its 5s deadline — and every provider reaches them through this
        # proxy. A bare ``(*args, **kwargs)`` closure answered "no" to every
        # such question, so the probe silently dropped its deadline and the
        # node kept scanning for 30s per query, three per source, every 60s:
        # precisely the abandoned-scan load the deadline exists to prevent.
        # ``wraps`` sets ``__wrapped__``, which ``inspect.signature`` follows.
        breaker_guarded = functools.wraps(attr)(breaker_guarded)
        # ...but keep the proxy visible in logs and tracebacks, which is what
        # the explicit name was for. Renaming after ``wraps`` is safe:
        # ``signature`` reads ``__wrapped__``, not ``__name__``.
        breaker_guarded.__name__ = f"breaker_guarded_{name}"
        breaker_guarded.__qualname__ = breaker_guarded.__name__
        return breaker_guarded
