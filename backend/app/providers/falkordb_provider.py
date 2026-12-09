"""
FalkorDB graph provider - persists graph data in FalkorDB and loads it via the application.
Implements GraphDataProvider interface using FalkorDB async client and Cypher queries.
"""

import asyncio
import base64
import hashlib
import json
import contextvars
import functools
import itertools
import logging
import math
import os
import re
import time
from collections import defaultdict, deque
from contextlib import nullcontext
from dataclasses import dataclass, field
from typing import (
    AsyncIterator, Awaitable, Callable, Dict, Any, Iterable, List, NamedTuple, Optional, Sequence, Set,
    Tuple,
)


class AggRunMeta(NamedTuple):
    """Aggregation-run metadata resolved by ``_aggregation_run_meta``.

    ``regime``: 'cube' (every ancestor combination stored) or 'boundary'
    (canonical depth-diagonal only). ``stamp_version``: 2 = every stored
    :AGGREGATED edge carries sourceDepth/targetDepth; 1 = legacy stamps
    (depth unknown); 0 = env-forced, no stored contract. ``max_depth``:
    deepest containment depth stamped by the last run (None when
    unknown). ``last_materialized_at``: ISO timestamp of the last
    completed run (None = never / unknown)."""

    regime: str
    stamp_version: int
    max_depth: Optional[int]
    last_materialized_at: Optional[str]

from ..models.graph import (
    GraphNode, GraphEdge, NodeQuery, EdgeQuery,
    GraphSchemaStats,
    PropertyFilter, TagFilter, TextFilter, FilterOperator,
    EntityTypeSummary, EdgeTypeSummary, TagSummary,
    OntologyMetadata, EdgeTypeMetadata, EntityTypeHierarchy,
    AggregatedEdgeResult, AggregatedEdgeInfo,
    ChildrenWithEdgesResult, TopLevelNodesResult, NodePage,
    TraceResult, TraceFocus,
)
# The closure-walk models are not carried by the app-level re-export above.
from backend.common.models.graph import (
    ChildrenBatchParent, TraceClosureResult, TraceFrontierNode, TypeCounts,
)
from .base import GraphDataProvider
from .falkordb_engine import keeps_index_zeros, version_name
from .index_policy import edge_index_ddl
from backend.common.interfaces.provider import ProviderConfigurationError, children_batch_by_query
from backend.common.derived_artifacts import (
    DERIVED_EDGE_TYPES, HELPER_META_ATTRIBUTE_NAMES, is_derived_edge_type, is_derived_label,
    not_derived_clause,
)
from backend.common.moments import from_cell
from backend.common.providers.identity import (
    DEFAULT_IDENTITY_PROPERTY, node_identity_expr, quote_property,
)
from backend.common.property_patch import apply_properties_patch
from backend.app.services.native_query.parse_cost import MAX_PARSE_COST, parse_cost

logger = logging.getLogger(__name__)

# Per-server (host, port) facts we only need to discover / report ONCE, so onboarding
# many graphs against the same FalkorDB doesn't re-probe and re-log the same thing on
# every graph. Whether a FalkorDB build supports a label-less property index, and whether
# we've already logged its index-health summary, are server-level — not per-graph.
_UNLABELED_URN_UNSUPPORTED: set = set()
_INDEX_HEALTH_LOGGED: set = set()


class AggregationBatchAbort(Exception):
    """Raised when sustained provider failure makes continuing pointless.

    The worker's outer try/except marks the job ``status=failed`` and
    preserves ``last_cursor`` so the job can be resumed once the
    provider recovers.
    """


async def _completed(value):
    """A completed awaitable — lets asyncio.gather mix cached values with
    live queries without special-casing."""
    return value


# Bulk-CREATE operator knobs — defaults shared with the class attributes.
_BULK_CREATE_BATCH_DEFAULT = 10000
_BULK_CREATE_TIMEOUT_DEFAULT = 60.0
# Parsed-knob memo keyed by the RAW env values, so the parse (and its
# operator-tuning log line) happens once per process per configuration —
# not once per provider construction, which at fleet scale (discovery
# transients, cache rebuilds) repeated the same line on every request.
_BULK_CREATE_KNOBS_CACHE: dict = {}


def _resolve_bulk_create_knobs() -> Tuple[int, float]:
    """(batch_size, timeout_s) for bulk-CREATE, env-tuned with clamps.

    Batch size: FalkorDB best practice is 10k-50k rows per UNWIND; the env
    dial lets operators shrink it where the default monopolizes the single
    Cypher thread under concurrent trace load. Timeout: bulk writes need more
    headroom than incremental MERGEs; ceiling stays below the server's
    TIMEOUT_MAX (180s in the shipped FALKORDB_ARGS) or FalkorDB rejects the
    per-query timeout and the write becomes unkillable server-side.
    """
    raw = (
        os.getenv("FALKORDB_BULK_CREATE_BATCH_SIZE"),
        os.getenv("FALKORDB_BULK_CREATE_TIMEOUT_S"),
    )
    if raw in _BULK_CREATE_KNOBS_CACHE:
        return _BULK_CREATE_KNOBS_CACHE[raw]

    size = _BULK_CREATE_BATCH_DEFAULT
    if raw[0] is not None:
        try:
            size = max(100, min(50000, int(raw[0])))
            if size != _BULK_CREATE_BATCH_DEFAULT:
                logger.info(
                    "FALKORDB_BULK_CREATE_BATCH_SIZE=%s (clamped to %d, "
                    "default %d): operator-tuned bulk-CREATE batch size.",
                    raw[0], size, _BULK_CREATE_BATCH_DEFAULT,
                )
        except ValueError:
            logger.warning(
                "FALKORDB_BULK_CREATE_BATCH_SIZE=%r is not an integer; "
                "falling back to default %d.", raw[0], _BULK_CREATE_BATCH_DEFAULT,
            )

    timeout_s = _BULK_CREATE_TIMEOUT_DEFAULT
    if raw[1] is not None:
        try:
            timeout_s = max(5.0, min(170.0, float(raw[1])))
            if timeout_s != _BULK_CREATE_TIMEOUT_DEFAULT:
                logger.info(
                    "FALKORDB_BULK_CREATE_TIMEOUT_S=%s (clamped to %.1fs, "
                    "default %.1fs): operator-tuned bulk-CREATE write timeout.",
                    raw[1], timeout_s, _BULK_CREATE_TIMEOUT_DEFAULT,
                )
        except ValueError:
            logger.warning(
                "FALKORDB_BULK_CREATE_TIMEOUT_S=%r is not a float; "
                "falling back to default %.1fs.", raw[1], _BULK_CREATE_TIMEOUT_DEFAULT,
            )

    _BULK_CREATE_KNOBS_CACHE[raw] = (size, timeout_s)
    return _BULK_CREATE_KNOBS_CACHE[raw]


def _sanitize_label(s: str) -> str:
    """Sanitize string for use as FalkorDB label/relationship type (alphanumeric + underscore)."""
    return "".join(c if c.isalnum() or c == "_" else "_" for c in str(s))


#: The most rows one board statement returns: a reply past the server's row cap is cut, silently.
#: The stock image's cap (``RESULTSET_SIZE``); a server's own, where lower, is read at connect
#: (``FalkorDBProvider._board_row_cap``).
_BOARD_ROW_CAP = 10_000

#: How often a reply at the server's row cap is logged per statement kind: each one is counted.
_ROW_CAP_LOG_EVERY_S = 600.0


def _batch_groups(asks: List[Dict[str, Any]], limit: int,
                  cap: int = _BOARD_ROW_CAP) -> List[Tuple[int, List[Dict[str, Any]]]]:
    """A label's parents in a children batch, as ``(window, parents)`` statements. Each parent pays
    for its own depth: grouped by the rows its page needs read in order (its offset, the page and
    the probe row) rounded up to a power of two — one window for the whole label made a parent at
    offset 0 order and collect 50,101 children because another was at 50,000. And each group is cut
    so that its pages (``limit + 1`` rows each) stay below one reply's rows (``cap``): a reply that
    reaches the cap is one the server cut (``FalkorDBProvider._note_reply_rows``)."""
    groups: Dict[int, List[Dict[str, Any]]] = {}
    for ask in asks:
        need = int(ask["skip"]) + limit + 1
        groups.setdefault(1 << (need - 1).bit_length(), []).append(ask)
    per = max(1, (cap - 1) // (limit + 1))
    return [(window, group[i:i + per]) for window, group in sorted(groups.items())
            for i in range(0, len(group), per)]


# ── Keyset pagination cursor ────────────────────────────────────────────────
#
# displayName is NOT unique. A real graph holds hundreds of children all called
# "Accounts (Analytics)". A keyset of `displayName > $cursor` therefore SKIPS
# every row that shares the boundary row's name: when a page ends in the middle
# of a run of duplicates, the next page starts *after* the whole run and those
# rows are lost — silently, forever. That is how a node with 200 children paged
# out as 197.
#
# A keyset is only correct on a UNIQUE sort key, so the cursor carries the urn
# (which is unique) as a tiebreaker and the queries order by (displayName, urn).
#
# Direction: the cursor also records the sort direction it was minted under
# ("d", absent = "asc" for cursors minted before direction support). A page
# request whose direction disagrees with its cursor's is a client bug —
# continuing would silently skip or repeat rows — so providers reject the
# mismatch (ValueError → 400 at the endpoint).
_CURSOR_PREFIX = "k1:"

# How many closure-frontier candidates get a real degree probe. Every boundary
# node the walk did not finish is a candidate, and they all share ONE
# `get_node_degrees` wave — so a hub-heavy closure could otherwise turn its
# "what did I miss?" epilogue into the most expensive part of the request.
# Past the cap the entries still ship, with totalCount None ("there is more,
# we don't know how much"), which is what an unprobed frontier honestly is.
CLOSURE_FRONTIER_PROBE_CAP = int(os.getenv("CLOSURE_FRONTIER_PROBE_CAP", "1000"))

# The degree-exact closure walk (``trace_closure`` / ``_walk_anchors``):
#   CLOSURE_WALK_SLICE — anchors whose degrees are read in one wave before the
#       budget decides how many of them fit; bounded so a huge ring never
#       turns the probe into the expensive part of the request.
#   CLOSURE_QUERY_CAP_SECS — the per-query ceiling. Every walk query is bounded
#       by the REQUEST deadline (minus a reserve for hydration), capped here;
#       the old flat 1.5 s clamp silently dropped rows on wide estates.
#   CLOSURE_WALK_RESERVE_FRACTION — the share of the request budget kept back
#       for hydration/containment after the walk stops.
CLOSURE_WALK_SLICE = int(os.getenv("CLOSURE_WALK_SLICE", "500"))
CLOSURE_QUERY_CAP_SECS = float(os.getenv("CLOSURE_QUERY_CAP_SECS", "10.0"))
CLOSURE_WALK_RESERVE_FRACTION = 0.2


class CursorMismatchError(ValueError):
    """A pagination cursor (or sort_direction) that cannot serve the request —
    minted under the other direction, unreadable, or malformed. Endpoints map
    this (and only this) to HTTP 400; any other ValueError stays a 500."""


def _validate_sort_direction(sort_direction: str) -> str:
    direction = (sort_direction or "asc").lower()
    if direction not in ("asc", "desc"):
        raise CursorMismatchError(f"invalid sort_direction {sort_direction!r} (expected 'asc' or 'desc')")
    return direction


def _encode_keyset_cursor(display_name: Optional[str], urn: str, sort_direction: str = "asc") -> str:
    payload: Dict[str, Any] = {"n": display_name or "", "u": urn}
    if sort_direction == "desc":
        payload["d"] = "desc"
    encoded = base64.urlsafe_b64encode(
        json.dumps(payload, separators=(",", ":")).encode()
    ).decode().rstrip("=")
    return _CURSOR_PREFIX + encoded


def _decode_keyset_cursor(cursor: str, sort_direction: str = "asc") -> Tuple[str, Optional[str]]:
    """(displayName, urn). A legacy displayName-only cursor yields urn=None, so a
    client that is mid-pagination across a deploy keeps working (with the old,
    lossy semantics) instead of erroring.

    Raises CursorMismatchError when the cursor was minted under a different
    sort direction than the one now requested (absent "d" = asc)."""
    if not cursor.startswith(_CURSOR_PREFIX):
        if sort_direction == "desc":
            raise CursorMismatchError("cursor direction mismatch: legacy asc cursor used with sort_direction=desc")
        return cursor, None
    raw = cursor[len(_CURSOR_PREFIX):]
    try:
        padded = raw + "=" * (-len(raw) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode()).decode())
    except Exception:  # pragma: no cover - corrupt cursor, fall back to prefix scan
        if sort_direction == "desc":
            raise CursorMismatchError("cursor direction mismatch: unreadable cursor used with sort_direction=desc")
        return cursor, None
    cursor_direction = data.get("d") or "asc"
    if cursor_direction != sort_direction:
        raise CursorMismatchError(
            f"cursor direction mismatch: cursor was minted for {cursor_direction!r}, "
            f"request asked for {sort_direction!r}"
        )
    return str(data.get("n", "")), data.get("u") or None


#: A type's pages in stored order (``FalkorDBProvider._stored_page``): the ids its first window
#: spans, and how many ids a page reads past before it goes back with what it has.
_STORED_FIRST_WINDOW = 4_096
_STORED_SPAN = 1 << 20
_STORED_CURSOR = re.compile(r"s1\.(-1|0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")


def _encode_stored_cursor(after: int, listed: int) -> str:
    """Where a type's next page in stored order starts: past internal id ``after``, with
    ``listed`` of its entities listed before it."""
    return f"s1.{after}.{listed}"


def _decode_stored_cursor(cursor: str) -> Tuple[int, int]:
    match = _STORED_CURSOR.fullmatch(cursor)
    if match is None:
        raise CursorMismatchError("a stored-order cursor that can't be read")
    return int(match.group(1)), int(match.group(2))


def _keyset_sort_key(node: Any) -> Tuple[bool, str, str]:
    """Sort rows the same way the ASC keyset does: (displayName, urn), nulls last."""
    name = getattr(node, "display_name", None)
    return (name is None, name or "", getattr(node, "urn", "") or "")


def _stored_count(var: str) -> str:
    """A node's child count as the board helpers store it: ``gxCc``, its children (each node a
    containment relationship reaches from it, once), kept in the same statement as each of those
    relationships (``board_helpers``). Read only where ``FalkorDBProvider._stored_counts`` lets a
    read take it."""
    return f"{var}.gxCc"


def _keyset_sort(nodes: List[Any], sort_direction: str) -> List[Any]:
    """Defensive re-sort matching the Cypher keyset order for the direction.

    DESC is a TRUE descending lexicographic sort of (displayName, urn) with
    null names kept last (parity with the ASC path). Implemented as a
    two-bucket `reverse=True` sort — NOT a per-character complement key: a
    negated-code-point tuple fails to invert Python's tuple-length rule, so
    prefix pairs mis-order ("Account" would sort before "Accounts" although
    true DESC is the opposite), and a cursor minted from that wrong page tail
    silently duplicates/skips rows at page boundaries."""
    if sort_direction != "desc":
        return sorted(nodes, key=_keyset_sort_key)
    named = [n for n in nodes if getattr(n, "display_name", None) is not None]
    unnamed = [n for n in nodes if getattr(n, "display_name", None) is None]
    named.sort(key=lambda n: (n.display_name, getattr(n, "urn", "") or ""), reverse=True)
    unnamed.sort(key=lambda n: getattr(n, "urn", "") or "", reverse=True)
    return named + unnamed


# Exception class names that indicate a Redis Cluster routing change (the
# slot moved to another node) or a transient connection drop where a
# single client rebuild + retry is the right response. Matched by name so
# we don't hard-import redis cluster exceptions at module load.
_CLUSTER_REDIRECT_EXC_NAMES = frozenset({
    "MovedError", "AskError", "ClusterDownError", "TryAgainError",
    "ConnectionError", "TimeoutError",
})


def _is_cluster_redirect(exc: BaseException) -> bool:
    """True when *exc* (or its cause) looks like a cluster redirect /
    transient connection error worth one transparent rebuild + retry."""
    seen = exc
    for _ in range(4):  # walk a short __cause__/__context__ chain
        if seen is None:
            break
        if type(seen).__name__ in _CLUSTER_REDIRECT_EXC_NAMES:
            return True
        seen = seen.__cause__ or seen.__context__
    return False


# Names that indicate a Redis Cluster *routing* change (the slot moved) —
# these require rebuilding the single-node client, not just a retry.
_CLUSTER_ROUTING_EXC_NAMES = frozenset({
    "MovedError", "AskError", "ClusterDownError", "TryAgainError",
})

#: Redis answers a write on a replica with ``-READONLY``. In sentinel and
#: standalone that IS what a failover looks like from the client's side: the
#: pool is still pointed at the node that was the master when it connected,
#: and that node has been demoted. Matched by NAME, like the cluster routing
#: errors, so the classifier needs no redis import.
_ROLE_CHANGED_EXC_NAMES = frozenset({"ReadOnlyError"})

#: The OTHER spelling of the same demotion, and the one a rebuild actually
#: meets. FalkorDB runs ``GRAPH.*`` on a module thread pool and BLOCKS the
#: client for the duration, so a long query is a blocked client in Redis's
#: own sense — and Redis force-unblocks a blocked client when the instance
#: changes role, with ``-UNBLOCKED force unblock from blocking operation,
#: instance state changed (master -> replica?)``. There is no redis-py class
#: for it: it arrives as a bare ``ResponseError``, so the name match above
#: cannot see it and the failover branch was skipped for exactly the case it
#: exists for. Matched on the verb, not on "instance state changed", so it
#: stays narrow; nothing in this repo issues ``CLIENT UNBLOCK``, so there is
#: no legitimate ``-UNBLOCKED`` this could swallow.
_ROLE_CHANGED_TEXT = ("unblocked force unblock",)

#: Sentinel could not tell us who the master IS. Distinct from a data node
#: that will not answer: that node is being replaced and a promotion is
#: under way, while this is the discovery tier itself being unreachable or
#: without quorum — nothing is being promoted and nothing will be. redis-py
#: raises these from ``discover_master`` on every (re)connect, and both
#: subclass ``ConnectionError``, so the transient ladder already retries
#: them; the name match is what keeps them OUT of the failover verdict.
_SENTINEL_GONE_EXC_NAMES = frozenset({"MasterNotFoundError", "SlaveNotFoundError"})


def _is_sentinel_discovery_error(exc: BaseException) -> bool:
    """The SENTINEL tier could not name a master, as opposed to the master
    itself not answering."""
    seen: Optional[BaseException] = exc
    depth = 0
    while seen is not None and depth < 6:
        depth += 1
        if type(seen).__name__ in _SENTINEL_GONE_EXC_NAMES:
            return True
        if "no master found for" in str(seen).lower():
            return True
        seen = seen.__cause__ or seen.__context__
    return False

# Short backoff schedule (seconds) for transparently retrying a transient
# connection drop. Three attempts keeps the total well inside a single op's
# budget while letting redis-py hand out a fresh pooled connection.
_TRANSIENT_RETRY_BACKOFFS: tuple = (0.25, 0.5, 1.0)

# A REFUSED connection in cluster mode is a different wait. The cluster
# cannot even begin a failover until ``cluster-node-timeout`` has passed
# (5 s in the shipped manifests, and the deployment guide raises it), and
# an election follows — so the old 1.75 s window closed before a promoted
# replica existed, every re-resolve returned the same dead address, and the
# breaker opened on a shard that recovered seconds later.
_REFUSED_RETRY_BACKOFFS: tuple = (0.5, 2.0, 5.0, 10.0)

# A user-facing READ waits for none of that. A person looking at a canvas is
# better served by "reconnecting, retrying in 3s" over the data they already
# have than by a request that holds a query slot for 17 s and then fails —
# especially with a hundred of them at once. One re-resolve (the promoted
# replica may already be there), then hand back ProviderFailingOver.
_READ_REFUSED_RETRIES = 1

#: Sentinel promotes on its OWN clock, not the cluster's. ``down-after-
#: milliseconds`` is when the daemons first agree the master is gone (5 s in
#: the shipped harness), and an election follows — so the wait has to outlast
#: that, and no longer. Reusing the cluster's 17.5 s window here would hold a
#: query-semaphore permit and a pool socket for seventeen seconds per write
#: against a topology that had already finished promoting, which at 300
#: concurrent users is its own outage.
_SENTINEL_DOWN_AFTER_MS = float(
    os.getenv("FALKORDB_SENTINEL_DOWN_AFTER_MS", "5000")
)


def _sentinel_retry_backoffs() -> tuple:
    """A schedule that just outlasts ``down-after`` plus an election, built
    from the one number an operator actually sets."""
    down_after_s = max(0.5, _SENTINEL_DOWN_AFTER_MS / 1000.0)
    # Half the window, then the rest, then an election's worth again.
    return (0.5, round(down_after_s / 2, 2), round(down_after_s, 2))


_SENTINEL_RETRY_BACKOFFS: tuple = _sentinel_retry_backoffs()

#: How far behind a replica may be and still answer a read (seconds).
_REPLICA_READ_MAX_LAG_BYTES = int(
    os.getenv("FALKORDB_REPLICA_READ_MAX_LAG_BYTES", str(8 * 1024 * 1024))
)
#: How long this process's own writes pin a graph's reads to its master.
#:
#: Read-your-own-writes, and it is a BACKSTOP rather than the primary guard.
#: The primary guard is ``_vouched_replicas``, which measures the bytes a
#: replica still owes the stream — a real freshness check, not a guess. What
#: the settle window has to cover is that check's own staleness: the verdict
#: is cached for ``_REPLICA_SAMPLE_S`` (5s), so a replica that was in step
#: when last sampled may not be in step for a write made since.
#:
#: So the floor is one sample period, and this is two: five seconds of
#: possible sample age plus five of slack, against a replication lag that is
#: milliseconds on this deployment (EFFECTS_THRESHOLD 0 and appendfsync
#: everysec).
#:
#: It was 30 — six sample periods, chosen before the in-step check existed to
#: back it up. That mattered because it is the gate that decides whether the
#: replicas do any work at all: every process that writes to a graph sends
#: ALL its reads of that graph to the master for the window's duration, so on
#: an edit-heavy workload a 30s window quietly erased most of the read
#: capacity the replicas exist to provide.
_REPLICA_READ_SETTLE_S = float(os.getenv("FALKORDB_REPLICA_READ_SETTLE_S", "10"))

#: How long before a provider that warmed (or tried to warm) its urn->label
#: cache will try again. Long enough that a graph whose URNs are genuinely
#: label-less does not re-scan on every read; short enough that a graph which
#: gained labels picks them up without a restart.
_LABEL_WARMUP_COOLDOWN_S = float(os.getenv("FALKORDB_LABEL_WARMUP_COOLDOWN_S", "900"))
#: Strong refs to in-flight warmups so the loop cannot collect them mid-run.
_LABEL_WARMUP_TASKS: set = set()
#: How often one shard's replication state is sampled for the router.
_REPLICA_SAMPLE_S = 5.0
#: How long one candidate may take to describe itself. Short: a node
#: that cannot answer this promptly is not one to hand a read to, and
#: the master is always there to fall back on.
_REPLICA_ASK_TIMEOUT_S = 1.0

#: What a node probe returns when the node TOOK the connection and simply did
#: not answer inside its deadline — as distinct from ``None``, which means it
#: refused, or is not there.
#:
#: For a REPLICA the distinction does not arise: either way it failed to
#: describe itself, so it is not a candidate. For the MASTER the two are
#: OPPOSITE verdicts. A master that is merely busy is still the node holding
#: this process's own writes, and calling it silent bypasses the settle
#: window and sends a read-back to a replica. A master that is absent makes
#: its replicas the only copies of the graph still standing, which is exactly
#: when the link-and-sync requirements have to relax.
_PROBE_TIMED_OUT = object()
#: How many per-replica clients one provider may hold. The list comes from a
#: node's own report, and a broken deployment must not be able to make this
#: unbounded.
_MAX_PINNED_REPLICAS = 8


class _NodeTarget:
    """One node addressed by its OWN client.

    Cluster nodes are addressed with ``target_nodes`` on the shared cluster
    client; sentinel and standalone have no such API, so their nodes carry a
    client each. Both shapes answer ``host``/``port`` and can be asked for
    an ``INFO``, which is all the vouching and the read routing need.
    """

    __slots__ = ("host", "port", "db", "pool")

    def __init__(self, host: str, port: int, db: Any = None, pool: Any = None):
        self.host, self.port, self.db, self.pool = host, port, db, pool

    async def execute_command(self, *args: Any, **kwargs: Any) -> Any:
        kwargs.pop("target_nodes", None)                  # one endpoint, by construction
        return await self.db.connection.execute_command(*args, **kwargs)

    async def aclose(self) -> None:
        """Release this node's client. Best-effort: a pool that will not
        close must not stop the others being closed."""
        for closeable in (self.db.connection if self.db is not None else None, self.pool):
            if closeable is None:
                continue
            try:
                await closeable.aclose()
            except Exception:                             # noqa: BLE001 — best effort
                pass

    def __repr__(self) -> str:
        return f"{self.host}:{self.port}"
#: How long a replica that failed a read is skipped.
_REPLICA_PENALTY_S = 30.0
#: endpoint -> monotonic deadline, PROCESS-wide. See _penalise_replica.
_REPLICA_PENALTY_BOX: Dict[str, float] = {}

#: The deadline on the one ``INFO replication`` the router samples per shard
#: per window. It was 1.0 s, which is not a p99 for this command against a
#: master that is taking the write stream with a 150-deep query queue behind
#: it: under the very load this router exists to relieve, missing it was
#: routine — and the miss was then read as the master being SILENT, with all
#: that follows (the settle window bypassed, the lag verdict frozen). Well
#: above the realistic p99, so a miss is evidence of something.
_REPLICA_SAMPLE_TIMEOUT_S = float(os.getenv("FALKORDB_REPLICA_SAMPLE_TIMEOUT_S", "3"))

#: How old the set of replicas a master last VOUCHED for may get before the
#: router stops trusting it and sends the reads back to the master.
#:
#: Without a ceiling the stale set had none: every failed sample re-stamped
#: it with ``now``, so one busy master froze its shard's lag verdict for as
#: long as it stayed busy — replicas admitted on evidence of unbounded age.
#: Three sample windows is long enough to ride out a slow master and about
#: the cluster's own failover window, after which a promoted replica IS the
#: master and the question has changed.
_REPLICA_VOUCH_MAX_AGE_S = 3 * _REPLICA_SAMPLE_S


def _vouch_is_current(vouched_at: Optional[float], now: float) -> bool:
    """Whether a set the master last vouched for is young enough to drop the
    link and sync requirements on.

    A stamp we NEVER HAD is not a stale one. A process that meets an absent
    master on its very first sample has no cached verdict to be old — only
    each replica's own first-hand reading, taken just now — and refusing
    then would take a shard's reads offline for the whole of a failover, in
    the one case the relaxation exists to cover. What the ceiling stops is a
    verdict being REUSED while the master it was measured against stays
    gone.
    """
    return vouched_at is None or (now - vouched_at) <= _REPLICA_VOUCH_MAX_AGE_S

#: The master's share of a shard's reads, in round-robin slots against one
#: slot per in-step replica. 0 keeps every read off the master.
#:
#: The master was never a candidate, so on this deployment's shape — one
#: replica per shard — 100% of reads landed on the single node that is also
#: applying the write stream, while the master's six query threads and 150
#: queue slots sat idle. One slot each is a straight doubling of read
#: capacity per source at no infrastructure cost, and it is the only
#: doubling available: a third replica cannot be scheduled on the six-node
#: pool the deployment mandates.
_MASTER_READ_SHARE = int(os.getenv("FALKORDB_MASTER_READ_SHARE", "1"))

#: Set to "master" for work that must see its own writes — the aggregation
#: pipeline sets it for the whole run, so RECONCILE never reads a replica
#: that has not applied the APPLY chunk before it. "replica" for Advanced
#: Search, whose reads stay off the masters (``search_reads_on_replicas``).
_read_consistency: contextvars.ContextVar[str] = contextvars.ContextVar(
    "falkordb_read_consistency", default="auto",
)


#: Fleet-wide read-your-own-writes.
#:
#: The settle window (``_note_local_write`` / ``_in_settle_window``) is a
#: per-PROCESS dict, and the fleet is a dozen worker processes: eleven times
#: in twelve the process serving a read-back is not the one that took the
#: write, so it carries no pin at all. That matters more than it sounds,
#: because every write endpoint bumps the response cache's generation — which
#: GUARANTEES the read-back is a miss and therefore a real store read — and
#: whatever that read returns is written back under the new generation with
#: an hour's TTL and served to every user on every pod.
#:
#: So the pin has to be fleet-wide, and the coordination bus that already
#: holds the generation counter is where it belongs. The provider does not
#: reach into that bus itself: the cache layer injects two small callables
#: here at startup. Unset — no bus, a test, a deployment without one — leaves
#: exactly today's behaviour, with the local pin as the fast path.
#:
#: ``note(graph_key)``   stamp "this graph was just written", TTL
#:                       ``_REPLICA_READ_SETTLE_S``.
#: ``recent(graph_key)`` True while such a stamp exists. Deliberately a
#:                       boolean and not a timestamp: pod clocks do not
#:                       agree, and a key with a TTL answers the question
#:                       without comparing any.
_fleet_write_note: Optional[Callable[[str], Awaitable[None]]] = None
_fleet_write_recent: Optional[Callable[[str], Awaitable[bool]]] = None
#: graph_key -> (sampled_at, answer). One round trip per graph per
#: ``_FLEET_WRITE_SAMPLE_S``, not one per query: a canvas open issues many.
_fleet_stamp_cache: Dict[str, Tuple[float, bool]] = {}
_FLEET_WRITE_SAMPLE_S = 0.25
#: Strong refs to in-flight stamps so the loop cannot collect them mid-write.
_FLEET_STAMP_TASKS: set = set()


def set_fleet_write_stamps(
    note: Optional[Callable[[str], Awaitable[None]]] = None,
    recent: Optional[Callable[[str], Awaitable[bool]]] = None,
) -> None:
    """Wire the fleet-wide settle pin to the coordination bus. See above."""
    global _fleet_write_note, _fleet_write_recent
    _fleet_write_note, _fleet_write_recent = note, recent
    _fleet_stamp_cache.clear()


def read_from_master_only():
    """Context manager: every read in this task goes to the master."""
    from contextlib import contextmanager

    @contextmanager
    def _pin():
        token = _read_consistency.set("master")
        try:
            yield
        finally:
            _read_consistency.reset(token)

    return _pin()


def search_reads_on_replicas():
    """Context manager: every read in this task goes to a replica, as
    Advanced Search's do — never the master's turn in the rotation, and never
    pinned to it after a write (a search asks for no read-your-own-writes; a
    replica is milliseconds behind). With no replica to answer, the master
    does, inside ``cluster_write_ceiling_s``. See ``_read_query``."""
    from contextlib import contextmanager

    @contextmanager
    def _pin():
        token = _read_consistency.set("replica")
        try:
            yield
        finally:
            _read_consistency.reset(token)

    return _pin()


def _search_reads(method):
    """A provider method whose reads are Advanced Search's: on replicas."""
    @functools.wraps(method)
    async def run(*args, **kwargs):
        with search_reads_on_replicas():
            return await method(*args, **kwargs)
    return run

#: What the DEPLOYED cluster's own failover costs, in seconds. Set it from
#: the store's ``cluster-node-timeout`` (the production overlay ships
#: 15000 ms): a cluster cannot even BEGIN an election until that has passed,
#: so it is the floor under any honest "come back in N seconds". Unset keeps
#: the historical 3 s rather than inventing a number for an unknown topology.
_CLUSTER_NODE_TIMEOUT_S = (
    float(os.getenv("FALKORDB_CLUSTER_NODE_TIMEOUT_MS", "0")) / 1000.0
)

#: What a client meeting a failover is told to wait — derived, not hard
#: coded. A flat 3 s against a 15 s cluster-node-timeout sends every
#: compliant client back while the cluster has not yet started to promote
#: anything, so the retry is spent before there is anything to answer it.
_FAILOVER_RETRY_AFTER_S = max(3, math.ceil(_CLUSTER_NODE_TIMEOUT_S))

#: What share of the cluster's failure-detector window ONE query may spend.
#:
#: A query budget sized against the SERVER's ``TIMEOUT_MAX`` is sized against
#: the wrong ceiling in cluster mode. The server's limit says how long it
#: will let a query run; the cluster's ``cluster-node-timeout`` says how long
#: the OTHER masters will wait for this one to answer before voting it out.
#: A query allowed to run as long as that window races the election and loses
#: about as often as it wins: the replica is promoted, this master is demoted
#: mid-query, and every blocked client comes back with "-UNBLOCKED force
#: unblock from blocking operation, instance state changed". No pod
#: restarted; the topology moved under the run.
#:
#: A READ races the election too. It holds the graph's read lock for as long
#: as it runs, and a write that arrives meanwhile waits for it on the node's
#: main thread — so the node stops answering everyone, the cluster bus
#: included, until the read ends. Measured on a 3 masters x 2 replicas
#: cluster (FalkorDB 4.18.11, a 15 s window): a 25 s read on a master with a
#: write 2 s in froze that master for 22.6 s; the cluster failed it over,
#: and the write it had acknowledged was lost. So a search read that has to
#: land on a master gets this same share (``_read_query``); search reads
#: otherwise run on replicas, under ``_CLUSTER_REPLICA_READ_SHARE``.
#:
#: So a query must END — abort, roll back, and let the node answer the
#: cluster bus again — with the window still open. Two fifths leaves the
#: rest of it for the rollback, the reply, and the pings that keep this node
#: a master. The point is not the exact fraction; it is that the budget is
#: DERIVED from the failure detector instead of set beside it.
_CLUSTER_WRITE_SHARE = 0.4

#: What share of the window one SEARCH read may spend on a REPLICA.
#:
#: A replica applies the master's writes the same way, so a long read
#: freezes the replica it runs on — but only that replica: the master goes
#: on taking writes, and the replica answers again when the read ends.
#: Inside two thirds of the window it is never flagged failed, with the last
#: third left to apply the write that waited and answer the pings behind it.
#: Measured on the same cluster: a 25 s read on a replica with a write 2 s
#: in left the master taking the write in 0.01 s, and flagged the replica
#: failed at 20 s until the read ended. 10 s on the shipped 15 s window; a
#: longer ``cluster-node-timeout`` allows longer statements, at the cost of
#: a slower failover when a master really dies.
_CLUSTER_REPLICA_READ_SHARE = 2 / 3


#: Redis ships ``cluster-node-timeout`` at 15000 ms and this deployment runs
#: it there. Assumed — with a warning — when we know we are clustered but
#: neither the node nor the env has told us the real number, because the
#: alternative was silence: an unset env used to mean NO clamp at all, so a
#: cluster whose ConfigMap predated the variable ran every query unbounded
#: and found out during a rebuild. A safety limit that disappears when a
#: variable is missing is not a safety limit.
_ASSUMED_CLUSTER_NODE_TIMEOUT_S = 15.0

#: The smallest ``cluster-node-timeout`` any connected node has REPORTED,
#: read off its own ``CONFIG GET`` (see ``note_cluster_node_timeout``). The
#: node is the authority: an env mirror can be stale, wrong, or absent, and
#: this one cannot. Smallest, not last, because the clamp has to hold for
#: every shard a process talks to.
_OBSERVED_NODE_TIMEOUT_S: Optional[float] = None

#: Latched so the "assuming a window" warning is said once per process
#: rather than once per query.
_ASSUMED_WINDOW_WARNED = False


def note_cluster_node_timeout(seconds: Optional[float]) -> None:
    """Record a ``cluster-node-timeout`` a node reported about itself."""
    global _OBSERVED_NODE_TIMEOUT_S
    if seconds is None or seconds <= 0:
        return
    if _OBSERVED_NODE_TIMEOUT_S is None or seconds < _OBSERVED_NODE_TIMEOUT_S:
        _OBSERVED_NODE_TIMEOUT_S = float(seconds)
        logger.info(
            "FalkorDB cluster-node-timeout observed as %.0fs — query budgets "
            "are clamped to %.1fs.", float(seconds),
            float(seconds) * _CLUSTER_WRITE_SHARE,
        )


def _in_cluster_mode() -> bool:
    """Whether this process is configured to talk to a Redis Cluster.

    The fleet-wide env, not a per-provider row: this decides whether an
    UNKNOWN window is treated as "no detector exists" or as "we have not
    been told yet", and the safe reading of that ambiguity is fleet-level."""
    return (os.getenv("FALKORDB_MODE") or "").strip().lower() == "cluster"


def _cluster_window_s() -> Optional[float]:
    """The cluster's failure-detector window (``cluster-node-timeout``) in
    seconds, or ``None`` when there is no cluster to outlive.

    Three sources, most authoritative first: what a node REPORTED about
    itself, the ``FALKORDB_CLUSTER_NODE_TIMEOUT_MS`` env mirror, and — when
    we know we are clustered but neither has answered — an assumed window,
    announced once. ``None`` is returned only for a standalone or sentinel
    deployment, where a budget genuinely has no cluster to outlive."""
    global _ASSUMED_WINDOW_WARNED
    window = _OBSERVED_NODE_TIMEOUT_S
    if window is None and _CLUSTER_NODE_TIMEOUT_S > 0:
        window = _CLUSTER_NODE_TIMEOUT_S
    if window is None:
        if not _in_cluster_mode():
            return None
        window = _ASSUMED_CLUSTER_NODE_TIMEOUT_S
        if not _ASSUMED_WINDOW_WARNED:
            _ASSUMED_WINDOW_WARNED = True
            logger.warning(
                "FALKORDB_MODE=cluster but no cluster-node-timeout is known "
                "(FALKORDB_CLUSTER_NODE_TIMEOUT_MS unset and no node has "
                "answered CONFIG GET yet) — assuming %.0fs: writes are clamped "
                "to %.1fs and search reads to %.1fs on a replica. Set the env "
                "to the shards' own --cluster-node-timeout so this is measured, "
                "not assumed.",
                window, window * _CLUSTER_WRITE_SHARE,
                window * _CLUSTER_REPLICA_READ_SHARE,
            )
    return window


def cluster_write_ceiling_s() -> Optional[float]:
    """The longest one statement may run on a MASTER of this deployment —
    every write, and a search read that has to land on one — or ``None``
    when there is no failure detector to lose a race against.

    A write holds the graph's write lock and blocks its client for the
    duration, so one that approaches the window races the election: the
    replica is promoted, this master is demoted part-way through the batch,
    and every blocked client gets ``-UNBLOCKED``. A long read on a master
    starts the same race the moment a write queues behind it
    (``_CLUSTER_WRITE_SHARE``), which is why search reads run on replicas
    and only fall back here. Other reads keep their own per-call budgets
    under the ASGI tier: cutting ``get_children`` from its deliberate 15 s to
    6 s turned wide-container canvas reads into errors."""
    window = _cluster_window_s()
    return None if window is None else max(2.0, window * _CLUSTER_WRITE_SHARE)


def search_replica_ceiling_s() -> Optional[float]:
    """The longest one Advanced Search read may run on a replica —
    ``_CLUSTER_REPLICA_READ_SHARE`` of the window, 10 s at 15 s — or
    ``None`` with no cluster window to stay inside (standalone, sentinel)."""
    window = _cluster_window_s()
    return None if window is None else max(2.0, window * _CLUSTER_REPLICA_READ_SHARE)


def clamp_write_budget(seconds: float) -> float:
    """``seconds``, never longer than the cluster lets a WRITE run.

    Never applied to a read — see ``cluster_write_ceiling_s``.
    """
    ceiling = cluster_write_ceiling_s()
    return min(seconds, ceiling) if ceiling is not None else seconds

#: What a client meeting ``-NOREPLICAS`` is told to wait.
#:
#: A master configured with ``min-replicas-to-write`` refuses EVERY write
#: while it has too few in-sync replicas, and answers reads normally
#: throughout. On a big node that is an RDB/AOF reload away from serving —
#: an hour on the shapes this deployment targets — so the honest wait is
#: minutes, not seconds: a client told to come back in 3 s spends its whole
#: budget long before a replica could possibly have loaded.
#:
#: Paired with ``AGGREGATION_MAX_QUIESCE_EVENTS`` (20): 20 parks x 180 s is
#: an hour, which is what a rebuild has to sit through to survive one. Raise
#: one and the pair no longer covers the reload it was sized for —
#: ``test_falkordb_no_replicas.py`` pins the product.
_NOREPLICAS_RETRY_AFTER_S = int(os.getenv("FALKORDB_NOREPLICAS_RETRY_AFTER_S", "180"))

# ...and for the next few seconds every other read of this graph gets the
# same answer without dialling the dead address at all. Without this, a
# hundred concurrent readers each open a socket to a node that is not there.
#
# STRICTLY longer than the Retry-After above, or the memo does nothing for
# exactly the clients that obey it: at a 2 s memo and a 3 s Retry-After the
# well-behaved client came back AFTER the memo had expired and dialled the
# dead node itself, so the memo's hit rate against it was precisely zero.
_FAILING_OVER_MEMO_S = _FAILOVER_RETRY_AFTER_S + 1.0

#: How many deadline misses in a row against ONE endpoint are read as "this
#: node is wedged" rather than "these queries are slow".
#:
#: The gap this closes: the graph pools' socket timeout is floored above the
#: longest query the app may send (615 s), so a black-holed but ESTABLISHED
#: socket never raises — every call against that node ends in the caller's
#: own deadline, and a deadline is deliberately never counted by the breaker.
#: Between the two, a node that only ever times out could not be declared
#: unwell by anything. A streak is the missing evidence: it routes reads to
#: the replica and hands the client a Retry-After instead of a full-budget
#: hang, per request, forever.
_DEADLINE_STREAK_LIMIT = int(os.getenv("FALKORDB_DEADLINE_STREAK_LIMIT", "3"))
#: Endpoint -> consecutive deadline misses. Process scope: the evidence is
#: about a NODE, and every provider instance in this process shares it.
_deadline_streaks: Dict[str, int] = {}

#: Whether a streak against a node the projector is writing is answered busy, not as a failover
#: (``_own_writes_verdict``).
_STREAK_IGNORE_PROJECTOR_WRITES = os.getenv(
    "FALKORDB_STREAK_IGNORE_PROJECTOR_WRITES", "1").strip().lower() not in ("0", "false", "no", "off")
#: What a reader held back by the projector's writes is told to wait.
_OWN_WRITES_RETRY_AFTER_S = 2
#: How long the answer to "is the projector writing this node" is reused, per process.
_PROJECTOR_WRITING_POLL_S = 2.0
_projector_writing_seen: Dict[str, Tuple[float, bool]] = {}


def projector_writing_key(endpoint: str) -> str:
    """The lease the projector holds while it writes through ``endpoint`` (``host:port``, as
    ``FalkorDBProvider._endpoint_label`` names it): its writes, not a wedged node, are what keeps
    reads there waiting (``projection._writing``)."""
    return f"gvproj:writing:{endpoint}"


async def _projector_writing(endpoint: str) -> bool:
    """Whether the projector holds its writing lease on ``endpoint``: asked at most every
    ``_PROJECTOR_WRITING_POLL_S`` per process, False when it can't be told."""
    now = time.monotonic()
    seen = _projector_writing_seen.get(endpoint)
    if seen is not None and now - seen[0] < _PROJECTOR_WRITING_POLL_S:
        return seen[1]
    try:
        from backend.app.services.aggregation.redis_client import get_redis

        writing = bool(await asyncio.wait_for(
            get_redis().exists(projector_writing_key(endpoint)), 0.2))
    except Exception:                                  # noqa: BLE001 — a streak as before
        writing = False
    _projector_writing_seen[endpoint] = (now, writing)
    return writing


def _retry_wall_clock(budget: float, *, read_only: bool):
    """ONE deadline for a call and every retry it may make.

    ``asyncio.wait_for`` lives INSIDE the retried callable, so each retry
    drew a fresh full budget: a nominal 5 s read could run 21.75 s and a 15 s
    write 77.5 s, holding a query-semaphore permit and a manager slot the
    whole time, long after the client that asked had gone. The bound is one
    attempt's budget plus the pauses the retry schedule may sleep — a retry
    gets the backoff, not a second full attempt — which still covers the
    failover window a write deliberately waits out (``_REFUSED_RETRY_BACKOFFS``;
    a read leaves after one re-resolve) while bounding the total.

    This is what the aggregated-edge ladder already does one level up with
    ``FALKORDB_AGGREGATED_READ_BUDGET_SECS``.
    """
    window = _TRANSIENT_RETRY_BACKOFFS if read_only else _REFUSED_RETRY_BACKOFFS
    return asyncio.timeout(budget + sum(window))


#: The share of a read's budget it may spend waiting for a query slot before
#: it is shed as busy (429 + Retry-After). The rest is the query's. Without
#: it a read queued without limit and then ran its whole budget, so the
#: request tier fired first and nothing structured was served.
_READ_QUEUE_SHARE = 0.5

#: The most urns an ancestor-chain walk anchors UNLABELED (a full node scan).
#: A residue larger than this means label resolution failed wholesale; those
#: urns are left unknown, to be asked again, rather than scanned for.
_ANCESTOR_UNLABELED_MAX = 100

#: The most hops an ancestor chain is walked. A chain as long as the chain
#: query's hop bound is walked on from its topmost ancestor; one still going
#: here is left unknown rather than walked forever.
_ANCESTOR_CHAIN_HOP_CAP = 1024


def _refused_endpoint(exc: BaseException) -> Optional[str]:
    """The ``host:port`` a refusal names, walking the cause chain.

    redis words it "Error 111 connecting to 10.0.0.3:6379. Connection
    refused." — the address is the one fact worth carrying up to the user
    and the operator, and the one the breaker's text drops."""
    seen: Optional[BaseException] = exc
    for _ in range(4):
        if seen is None:
            break
        match = re.search(r"connecting to ([^\s,]+:\d{2,5})", str(seen))
        if match:
            return match.group(1).rstrip(".")
        seen = seen.__cause__ or seen.__context__
    return None

# Redis transient exception classes matched by *identity* (not by name) so a
# redis socket ``TimeoutError`` is retried while the unrelated
# ``asyncio.TimeoutError`` (the per-op deadline) is NOT — both share the name
# "TimeoutError", so name-matching would wrongly multiply a real query timeout.
try:  # pragma: no cover - redis is always installed in practice
    from redis.exceptions import (
        ConnectionError as _RedisConnectionError,
        TimeoutError as _RedisTimeoutError,
    )
    _TRANSIENT_REDIS_EXC: tuple = (_RedisConnectionError, _RedisTimeoutError)
except Exception:  # pragma: no cover
    _TRANSIENT_REDIS_EXC = ()

# A probe that TIMED OUT, split from one that was REFUSED. Only the asyncio
# deadline and the redis SOCKET timeout count here: a redis ``ConnectionError``
# means the node is not there, which is the opposite verdict for a master and
# the one that lets its replicas answer in its place.
try:  # pragma: no cover - redis is always installed in practice
    from redis.exceptions import TimeoutError as _RedisProbeTimeoutError
    _PROBE_TIMEOUT_EXC: tuple = (
        asyncio.TimeoutError, TimeoutError, _RedisProbeTimeoutError,
    )
except Exception:  # pragma: no cover
    _PROBE_TIMEOUT_EXC = (asyncio.TimeoutError, TimeoutError)

# BusyLoadingError (subclass of redis ConnectionError) is raised while
# FalkorDB replays its RDB snapshot into memory on restart — a transient,
# self-resolving "warming up" state, NOT a real outage. Matched by identity
# so it can be split off from the generic transient-connection path (which
# would retry it for ~1.75s and then trip the breaker on a load that takes
# many seconds). See _is_loading_error below.
try:  # pragma: no cover - redis is always installed in practice
    from redis.exceptions import BusyLoadingError as _RedisBusyLoadingError
    _LOADING_REDIS_EXC: tuple = (_RedisBusyLoadingError,)
except Exception:  # pragma: no cover
    _LOADING_REDIS_EXC = ()

# redis-py raises MaxConnectionsError when OUR pool hands out its last socket.
# It SUBCLASSES redis ConnectionError, which is how client-side saturation
# against a perfectly healthy store read as "the downstream is sick": the
# breaker counted it (three opened it for every shard) and the transient-retry
# path rebuilt the client, discarding the pooled sockets that were the scarce
# resource. Matched by identity so it can be split off from the transient path.
try:  # pragma: no cover - redis is always installed in practice
    from redis.exceptions import MaxConnectionsError as _RedisMaxConnectionsError
    _POOL_EXHAUSTED_EXC: tuple = (_RedisMaxConnectionsError,)
except Exception:  # pragma: no cover
    _POOL_EXHAUSTED_EXC = ()


def _is_pool_exhausted_error(exc: BaseException) -> bool:
    """True when THIS PROCESS's connection pool ran out of sockets.

    A fact about our own sizing, never about the store: the right answer is
    the same shed the store's queue-full reply gets (429 + Retry-After), and
    the wrong ones are a breaker step and a client rebuild."""
    if not _POOL_EXHAUSTED_EXC:
        return False
    seen = exc
    for _ in range(4):  # walk a short __cause__/__context__ chain
        if seen is None:
            break
        if isinstance(seen, _POOL_EXHAUSTED_EXC):
            return True
        seen = seen.__cause__ or seen.__context__
    return False


def _is_cluster_routing_error(exc: BaseException) -> bool:
    """True when *exc* (or its cause) is a cluster slot-moved/ASK/down error
    that needs a single-node client rebuild before retrying."""
    seen = exc
    for _ in range(4):  # walk a short __cause__/__context__ chain
        if seen is None:
            break
        if type(seen).__name__ in _CLUSTER_ROUTING_EXC_NAMES:
            return True
        seen = seen.__cause__ or seen.__context__
    return False


def _is_role_changed_error(exc: BaseException) -> bool:
    """True when the node we are talking to says it is a REPLICA.

    A redirect, not a failure: re-resolve and retry, exactly as a cluster
    MOVED is handled. ``ReadOnlyError`` is a ``ResponseError`` rather than a
    ``ConnectionError``, so the transient ladder never caught it and a
    sentinel failover mid-write failed hard — at the one moment
    re-resolving would have fixed it, since redis-py re-runs
    ``discover_master`` on reconnect and the rebuild lands on the node that
    was just promoted. Cluster mode gets MOVED first and rarely reaches
    here, but a demoted node is a demoted node in every mode.

    ``-UNBLOCKED`` is the same event reaching a client that was mid-query
    rather than mid-write — see ``_ROLE_CHANGED_TEXT``. It has no exception
    class of its own, so it is matched by message like the ``-LOADING`` and
    ``-NOREPLICAS`` families.
    """
    seen = exc
    for _ in range(4):  # walk a short __cause__/__context__ chain
        if seen is None:
            break
        if type(seen).__name__ in _ROLE_CHANGED_EXC_NAMES:
            return True
        msg = str(seen).lower()
        if any(marker in msg for marker in _ROLE_CHANGED_TEXT):
            return True
        seen = seen.__cause__ or seen.__context__
    return False


def _is_transient_connection_error(exc: BaseException) -> bool:
    """True when *exc* (or its cause) is a transient redis connection drop
    (e.g. 'Connection reset by peer' under FalkorDB memory pressure) worth a
    short backoff + retry. Matched by isinstance against the redis exception
    classes so ``asyncio.TimeoutError`` (the per-op deadline, same class name)
    is excluded and never inflates a genuine slow-query timeout.

    AUTH failures are excluded even though redis-py's ``AuthenticationError``
    SUBCLASSES redis ``ConnectionError``: bad credentials are not a blip, so
    retrying them (and, in cluster mode, re-resolving the topology for them) just
    burns the budget and then trips the breaker — reporting a misconfiguration as an
    outage. They are surfaced as ProviderConfigurationError instead."""
    if not _TRANSIENT_REDIS_EXC:
        return False
    from backend.app.providers.falkordb_connection import is_auth_error

    if is_auth_error(exc):
        return False
    # Our own pool running dry is not a connection drop: redialing cannot
    # conjure a socket, and rebuilding the client throws away the ones we
    # have. It is shed as busy instead (see _is_load_shed).
    if _is_pool_exhausted_error(exc):
        return False
    seen = exc
    for _ in range(4):  # walk a short __cause__/__context__ chain
        if seen is None:
            break
        if isinstance(seen, _TRANSIENT_REDIS_EXC):
            return True
        seen = seen.__cause__ or seen.__context__
    return False


def _is_null_handle_error(exc: BaseException) -> bool:
    """True when *exc* is a ``NoneType`` attribute error from dereferencing a
    graph handle that was nulled mid-flight — e.g. the ProviderManager evicted
    and ``close()``-d this instance during a ``_run_guarded`` retry backoff.
    Treated as reconnect-and-retry rather than a hard failure."""
    return (
        isinstance(exc, AttributeError)
        and "NoneType" in str(exc)
        and ("query" in str(exc) or "ro_query" in str(exc) or "select_graph" in str(exc))
    )


def _is_missing_graph_error(exc: BaseException) -> bool:
    """True when *exc* indicates the FalkorDB graph KEY does not exist yet.

    ``GRAPH.RO_QUERY`` on a never-created (empty) graph returns
    ``ResponseError: Invalid graph operation on empty key``. That is a
    VALID "empty graph" state (0 nodes / 0 edges) — NOT a provider outage —
    so introspection reads (get_stats / get_schema_stats / ontology
    metadata) treat it as empty rather than failing the whole call and
    tripping a false "provider down". Matched by message because FalkorDB
    surfaces it as a generic ``ResponseError``, not a distinct class.
    """
    seen = exc
    for _ in range(4):  # walk a short __cause__/__context__ chain
        if seen is None:
            break
        msg = str(seen).lower()
        if "empty key" in msg and "graph" in msg:
            return True
        seen = seen.__cause__ or seen.__context__
    return False


def _is_loading_error(exc: BaseException) -> bool:
    """True when *exc* is FalkorDB reporting it is loading its dataset into
    memory (RDB replay on restart) — a transient, self-resolving "warming"
    state, NOT an outage. Matched by isinstance against redis
    ``BusyLoadingError`` AND by message (``LOADING Redis is loading the
    dataset in memory``) since the signal can arrive wrapped. Walks the
    ``__cause__``/``__context__`` chain like the siblings above.
    """
    seen = exc
    for _ in range(4):
        if seen is None:
            break
        if _LOADING_REDIS_EXC and isinstance(seen, _LOADING_REDIS_EXC):
            return True
        if "loading the dataset in memory" in str(seen).lower():
            return True
        seen = seen.__cause__ or seen.__context__
    return False


#: How Redis words a write refused for want of in-sync replicas. The error
#: code is stable; the prose after it is not, so both are matched.
_NOREPLICAS_TEXT = ("noreplicas", "not enough good replicas")


def _is_no_replicas_error(exc: BaseException) -> bool:
    """True when the node REFUSED a write because too few replicas are in
    sync — ``-NOREPLICAS Not enough good replicas to write``.

    Not an outage, and not this graph's fault. A master with
    ``min-replicas-to-write`` set (a common hardening, and the default on
    several managed FalkorDB offerings — the manifests in ``deploy/`` do NOT
    set it) stops accepting writes the moment a replica falls behind
    ``min-replicas-max-lag`` or goes away, while continuing to serve reads
    perfectly. A replica reloading an RDB is exactly that state, for as long
    as the reload takes.

    It is deterministic for as long as the condition holds, so retrying
    inside one operation's budget is wasted work: the only useful reaction
    is to come back later, which is why the caller raises the logical
    ``ProviderBusy`` (breaker-ignored, park-and-resume) rather than
    retrying in place.

    Matched by message like its siblings, walking the
    ``__cause__``/``__context__`` chain because the signal arrives wrapped.
    """
    seen = exc
    for _ in range(4):
        if seen is None:
            break
        text = str(seen).lower()
        if any(marker in text for marker in _NOREPLICAS_TEXT):
            return True
        seen = seen.__cause__ or seen.__context__
    return False


def _is_query_memory_error(exc: BaseException) -> bool:
    """True when *exc* is FalkorDB refusing a query that exceeded the
    server's per-query memory ceiling (``QUERY_MEM_CAPACITY``):
    ``Query's mem consumption exceeded capacity``.

    This is NOT an outage and NOT the instance-level ``maxmemory`` OOM. The
    engine tracks live module-heap bytes per query thread and aborts the
    single offending query; the server, the dataset and every other query
    are unaffected. It is also DETERMINISTIC for a given query and payload
    size — re-running it unchanged fails identically — so the only useful
    reaction is to re-issue the query over a SMALLER slice, which is what
    the aggregation pipeline's scan ladder does.

    Matched by message, like :func:`_is_missing_graph_error`, because
    FalkorDB surfaces it as a generic ``ResponseError`` rather than a
    distinct class; the ``__cause__``/``__context__`` chain is walked like
    the siblings above since the signal can arrive wrapped.
    """
    seen = exc
    for _ in range(4):
        if seen is None:
            break
        if "mem consumption exceeded" in str(seen).lower():
            return True
        seen = seen.__cause__ or seen.__context__
    return False


#: How FalkorDB words a query it aborted at its own ``TIMEOUT``. The same
#: substrings the versioning bootstrap worker treats as "oversized".
_QUERY_TIMEOUT_TEXT = ("query timed out", "query's execution time exceeded")


def _is_query_timeout_error(exc: BaseException) -> bool:
    """True when *exc* is FalkorDB reporting that it aborted a query at its
    server-side ``TIMEOUT`` (``Query timed out`` / ``Query's execution time
    exceeded``).

    This is the signal a slow scan ACTUALLY produces in production: every
    query goes out with ``TIMEOUT = client budget − 500 ms``
    (:meth:`FalkorDBProvider._db_timeout_ms`), so the server gives up
    first and answers with a generic ``ResponseError`` — the client-side
    ``asyncio.TimeoutError`` only fires when the socket itself stalls past
    the budget. A consumer that listens for the client error alone (the
    aggregation scan ladder did, until this helper existed) never sees a
    real timeout and lets it escape as an unclassified failure.

    Matched by message, like :func:`_is_query_memory_error`, walking the
    ``__cause__``/``__context__`` chain because the signal arrives wrapped.
    """
    seen = exc
    for _ in range(4):
        if seen is None:
            break
        text = str(seen).lower()
        if any(marker in text for marker in _QUERY_TIMEOUT_TEXT):
            return True
        seen = seen.__cause__ or seen.__context__
    return False


def _is_connection_refused_error(exc: BaseException) -> bool:
    """True when nothing was listening at the address at all.

    ``Error 111 connecting to host:port. Connection refused.`` is what a
    client sees when a graph store node has gone away — an OOM kill, a
    health-probe restart, a drained pod. It is worth telling apart from a
    reset connection: a refusal PROVES the address is dead, so re-resolving
    the topology at once is right, while a reset may just be one bad
    socket. Walks the cause chain like its siblings."""
    seen: Optional[BaseException] = exc
    for _ in range(4):
        if seen is None:
            break
        if isinstance(seen, (ConnectionRefusedError,)) or getattr(seen, "errno", None) == 111:
            return True
        text = str(seen).lower()
        if "connection refused" in text or "error 111" in text:
            return True
        seen = seen.__cause__ or seen.__context__
    return False


def _replica_at_fault(exc: BaseException) -> bool:
    """Whether a failed replica read failed BECAUSE it went to the replica.

    A refused connection, a reset, a ``MOVED``, a replica still loading its
    dataset, or a deadline it did not answer inside — all of those the
    replica earns, and it is benched for them. A query the store refused at
    its per-query memory ceiling, or one the SERVER aborted at its time
    limit, would fail identically on the master: re-running it there doubles
    the work, and benching a healthy replica for a query that is simply too
    big takes a node out of rotation for something it had no part in.
    ``ProviderFailingOver`` is a verdict about the MASTER, reached from the
    provider's own memo.

    Whether the master then re-runs the read is a separate question — see
    the caller: a benched replica does not mean there is budget left.
    """
    from backend.common.adapters import ProviderFailingOver

    if isinstance(exc, ProviderFailingOver):
        return False
    if _is_query_memory_error(exc) or _is_query_timeout_error(exc):
        return False
    # A deadline the replica did not answer inside IS about the replica,
    # even though the master must not then be given a second full budget.
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return True
    return bool(
        _is_connection_refused_error(exc)
        or _is_transient_connection_error(exc)
        or _is_cluster_routing_error(exc)
        or _is_loading_error(exc)
    )


def _index_ddl_deferred_reason(exc: BaseException) -> Optional[str]:
    """Why a failed ``CREATE INDEX`` says nothing about that index — and why
    every other statement in the set would fail the same way.

    ``ensure_indices`` issues one statement per (label, property) pair, which
    for a twenty-type ontology is over a hundred. When the refusal is about
    the NODE — no in-sync replica to accept a write, a dataset still loading,
    a socket that is not there, a shard mid-failover, a demoted master — it
    is true of all of them, so issuing the other hundred cannot succeed and
    cannot inform anyone. It just spends an interactive reader's request on
    a hundred doomed round trips.

    ``None`` means the failure was about the STATEMENT, and the rest of the
    set still runs because the rest of the set may well work. The line is
    the one :func:`_replica_at_fault` already draws, for the same reason and
    with more force here: a query the store refused at its per-query memory
    ceiling, or one the SERVER aborted at its time limit, is DETERMINISTIC
    for that statement (see ``_is_query_memory_error``). Deferring on one
    would abandon every statement after it, re-issue the same prefix on
    every attempt, and never lift — so the largest label's index would
    permanently cost every smaller label its own.

    The CLIENT deadline is different and does defer. ``_clamp_db_timeout_ms``
    puts the server's limit below it deliberately, so that the server
    cancels first: a statement that blows the client budget is one the node
    did not answer at all.
    """
    if _is_no_replicas_error(exc):
        return "it has too few in-sync replicas to accept writes"
    if _is_loading_error(exc):
        return "it is still loading its dataset"
    if _is_connection_refused_error(exc) or _is_transient_connection_error(exc):
        return "it is not answering"
    if _is_cluster_routing_error(exc):
        return "the shard moved"
    # The sentinel spelling of the same thing: this node was the master when
    # the pool connected and has been demoted since. A ``ResponseError``, so
    # the transient ladder above does not see it.
    if _is_role_changed_error(exc):
        return "it is a replica now, not the master"
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return "it did not answer inside the index budget"
    return None


def _pressure_kind(exc: BaseException) -> Optional[str]:
    """What KIND of pressure an exception is, or None.

    ``"memory"`` — the store refused a query at its per-query memory
    ceiling; ``"timeout"`` — it aborted one at its time limit (its own
    refusal or the client deadline); ``"connection"`` — the node itself is
    not answering: refused, reset, or a cluster that cannot route to it.

    The first two a query absorbs by asking for less at a time. The third
    is different in kind: asking for less does not help a node that is
    restarting, and the answer is to wait for it and carry on from the
    checkpoint. Both aggregation ladders and the aggregated-edge read
    ladder key on this one classifier, so it is the single place that
    decides which of those three a failure is."""
    if _is_query_memory_error(exc):
        return "memory"
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)) or _is_query_timeout_error(exc):
        return "timeout"
    if _is_connection_refused_error(exc) or _is_transient_connection_error(exc):
        return "connection"
    if _is_cluster_routing_error(exc):
        return "connection"
    # The provider's own verdict after it spent the failover window. It may
    # arrive without a cause (answered from the short memo), so it is matched
    # by type rather than by the text of what it wrapped.
    from backend.common.adapters import ProviderFailingOver, ProviderLoading
    if isinstance(exc, ProviderFailingOver):
        return "connection"
    # A node replaying its dataset is not answering YET, which is what the
    # outage hold is for. The RAW reply already classified here —
    # ``BusyLoadingError`` subclasses ``ConnectionError`` — but
    # ``_run_guarded`` converts it to ``ProviderLoading`` before the
    # pipeline ever sees it, and that shape fell through to None: a rebuild
    # that touched a rotating pod died on the spot instead of waiting out a
    # replay it knew was in progress.
    if isinstance(exc, ProviderLoading):
        return "connection"
    return None


def _is_load_shed(exc: BaseException) -> bool:
    """True when the honest answer is 429 + Retry-After, not a short one.

    Two refusals mean "ask again in a moment", not "here is what I could
    get": the store's ``MAX_QUEUED_QUERIES`` reply (a shard past its 150-deep
    queue) and our own pool running out of sockets. Both would otherwise be
    swallowed by a ladder that keeps the prefix it has — and a queue-full
    shard would answer 200 with a fraction of the rollup, which the response
    cache then pins for its full TTL and mirrors as last-known-good. The
    breaker proxy already relabels the store's reply to ``ProviderBusy``;
    this is the same judgement made BELOW it, where the ladders live."""
    from backend.common.adapters import ProviderBusy
    from backend.common.adapters.circuit import is_queue_full_reply

    seen: Optional[BaseException] = exc
    for _ in range(4):  # walk a short __cause__/__context__ chain
        if seen is None:
            break
        if isinstance(seen, ProviderBusy) or is_queue_full_reply(seen):
            return True
        seen = seen.__cause__ or seen.__context__
    return _is_pool_exhausted_error(exc)


def _lost_batch_kind(exc: BaseException) -> str:
    """What to record when a batch is GIVEN UP rather than narrowed.

    ``_pressure_kind`` answers "can asking for less help?", which is None for
    everything that is not a store limit — and None recorded nothing, so a
    lost batch left the result with no machine-readable reason at all. This
    always names one."""
    from backend.common.adapters.circuit import is_queue_full_reply

    if is_queue_full_reply(exc):
        return "queue_full"
    if _is_pool_exhausted_error(exc):
        return "pool_full"
    return _pressure_kind(exc) or "failed"


def _clamp_db_timeout_ms(seconds: float, cap_ms: int) -> int:
    """The server-side ``TIMEOUT`` for a query with a ``seconds`` client
    budget: 500 ms under the budget so the server cancels first, never below
    500 ms, and never above ``cap_ms`` — the store's ``TIMEOUT_MAX`` (0 = no
    cap), which FalkorDB REJECTS, never runs, a query exceeding."""
    ms = max(500, int(seconds * 1000) - 500)
    if cap_ms > 0:
        ms = min(ms, int(cap_ms))
    return ms


#: The largest per-query budget the app may send (the scan/write timeout
#: knobs' maximum, seconds). The graph pool's socket timeout is floored
#: above it: the server's TIMEOUT_MAX can be raised to it at runtime, and a
#: socket that times out under a legitimate query kills the query.
_MAX_QUERY_BUDGET_S = 600.0


#: The one short pause before the read ladder re-issues a floor-width page
#: that timed out. A canvas read is a web request, not a job: it cannot
#: back off the way the pipeline does, so it retries once, briefly.
_READ_FLOOR_RETRY_S = 1.0
#: How many times a TIMEOUT may narrow a page or split a batch before the
#: read gives that part up. A memory refusal is instant, so it narrows all
#: the way to the floor for free; every timed-out attempt costs up to the
#: full query budget, and a web request cannot afford many of those.
_READ_TIMEOUT_NARROWINGS = 2


def _read_spent(deadline: Optional[float]) -> bool:
    """True when a read's wall clock (a ``time.monotonic()`` deadline) has too
    little left to start another query: the read then answers what it has,
    marked short, instead of starting a query the tier above would cancel.
    A read with no clock is never spent."""
    from ..config.resilience import FALKORDB_AGGREGATED_READ_MIN_ATTEMPT_SECS

    return (
        deadline is not None
        and deadline - time.monotonic() < FALKORDB_AGGREGATED_READ_MIN_ATTEMPT_SECS
    )


#: How many times more sources than targets a pair read must name before it
#: seeks from its targets. Measured on FalkorDB 4.18.3 (index seek on the
#: anchored side, traverse, the other side filtered by list membership):
#: 500 sources x 50 targets 3.1 ms from the targets against 7.2 ms from the
#: sources, 5000 x 500 even (152 against 159 ms); at 5000 x 1250 the targets
#: lose (315 against 261 ms), because each cell they reach is checked
#: against the whole source list.
_TARGET_ANCHOR_RATIO = 10


def _anchor_on_targets(
    source_urns: Sequence[str], target_urns: Optional[Sequence[str]],
) -> bool:
    """Seek a pair read from its targets instead of its sources.

    Always when no sources are named: that asks for every cell INTO the
    targets, as naming no targets asks for every cell out of the sources.

    A ledger's in-leg names every covered row as a source and only the rows
    just added as targets; seeking from the sources expanded every covered
    row's cells on every page or expand. Only when the targets are far fewer
    and the source list fits one batch, since it is sent whole with each
    target batch.

    The stored-cell read and the raw mirror follow this. The boundary
    regime's on-demand synthesis stays source-anchored: it resolves each leaf
    source's raw far ends UP to the requested targets through their chains,
    and a seek from a container target cannot find those far ends without
    walking everything below it."""
    from ..config.resilience import AGGREGATED_SOURCE_URN_BATCH_SIZE

    if not target_urns:
        return False
    return not source_urns or (
        len(source_urns) <= AGGREGATED_SOURCE_URN_BATCH_SIZE
        and len(target_urns) * _TARGET_ANCHOR_RATIO <= len(source_urns)
    )


def _within(timeout: Optional[float], deadline: Optional[float]) -> Optional[float]:
    """``timeout`` capped by what is left of a read's wall clock."""
    if deadline is None:
        return timeout
    left = deadline - time.monotonic()
    return left if timeout is None else min(timeout, left)


class _ReadPressure:
    """What the read-side ladder did on one aggregated read — pages and URN
    batches narrowed, batches given up at the floor, which pressure it met
    — so the result can say WHY it is short and the canvas what to do."""

    __slots__ = ("narrowed_pages", "narrowed_batches", "degraded_batches",
                 "floor_retries", "kinds", "degraded_kinds")

    def __init__(self) -> None:
        self.narrowed_pages = 0
        self.narrowed_batches = 0
        self.degraded_batches = 0
        self.floor_retries = 0
        self.kinds: Set[str] = set()
        self.degraded_kinds: Set[str] = set()

    def note(self, kind: str) -> None:
        self.kinds.add(kind)

    def degrade(self, kind: str) -> None:
        self.degraded_batches += 1
        self.degraded_kinds.add(kind)

    @property
    def narrowed(self) -> bool:
        return bool(self.narrowed_pages or self.narrowed_batches)

    @property
    def stale_reason(self) -> Optional[str]:
        """The reason a loss under pressure gives the result — memory first
        (the one an administrator can act on), else timeout; None when
        nothing was lost under pressure: a read that completed after
        narrowing is a complete answer, and a batch lost to something that
        is not a store limit is ``degraded`` with no limit to name."""
        if "memory" in self.degraded_kinds:
            return "query_memory"
        if "timeout" in self.degraded_kinds:
            return "timeout"
        return None

    @property
    def truncation_reason(self) -> Optional[str]:
        """Why the answer is SHORT — for every lost batch, not only the ones
        a store limit lost.

        ``stale_reason`` speaks the result's stale vocabulary and is None for
        anything that is not the store's own ceiling, which left a lost batch
        with nothing machine-readable at all: the response cache's
        determinism test read no reason, kept the partial for its full TTL
        and mirrored it as last-known-good. A shed comes first — it is the
        one an operator can act on immediately and the one a client should
        simply retry."""
        if not self.degraded_batches:
            return None
        for shed in ("queue_full", "pool_full"):
            if shed in self.degraded_kinds:
                return shed
        return self.stale_reason or "failed"

    def as_detail(
        self, *, endpoint: Optional[str], query_mem_capacity: Optional[int],
    ) -> Optional[Dict[str, Any]]:
        """The canvas's way to the limits dialog: WHICH ceiling, on WHICH
        node, and how far the ladder narrowed before giving up. None when no
        ceiling was involved — there is nothing to point at, and the
        result's ``truncation_reason`` already says the answer is short."""
        kind = self.truncation_reason
        if kind is None or kind == "failed":
            return None
        return {
            "kind": kind,
            "narrowedPages": self.narrowed_pages,
            "narrowedBatches": self.narrowed_batches,
            "degradedBatches": self.degraded_batches,
            "floorRetries": self.floor_retries,
            "endpoint": endpoint,
            "queryMemCapacity": query_mem_capacity,
        }


class _EmptyResult:
    """Stand-in for a FalkorDB query result with no rows — returned by the
    tolerant read path when the graph key doesn't exist yet."""
    result_set: list = []


def _normalize_falkordb_host(host: Optional[str]) -> str:
    """Resolve a stored FalkorDB host to something actually reachable.

    1. **Docker→host rewrite** (opt-in): when the backend runs inside a
       container, a stored ``localhost`` / ``127.0.0.1`` points at the
       *container itself*, not the operator's FalkorDB, so the provider is
       falsely "down". Setting ``FALKORDB_DOCKER_LOCALHOST_REWRITE`` (e.g.
       ``host.docker.internal`` on Docker Desktop) redirects it to a
       reachable target. This is the Docker-direction sibling of
       ``LOCAL_DEV_FALKORDB_OVERRIDE`` (which rewrites the Docker hostname →
       localhost for host-run processes).
    2. **IPv4 pin**: otherwise pin the literal ``localhost`` to ``127.0.0.1``
       to dodge IPv6 ``::1`` dual-stack connect failures against IPv4-only
       Docker port publishing (opt out with ``FALKORDB_DISABLE_IPV4_NORMALIZE``).

    Other hostnames are left untouched.
    """
    h = host or "localhost"
    if h in ("localhost", "127.0.0.1"):
        rewrite = os.getenv("FALKORDB_DOCKER_LOCALHOST_REWRITE", "").strip()
        if rewrite:
            return rewrite
    if h == "localhost" and os.getenv(
        "FALKORDB_DISABLE_IPV4_NORMALIZE", ""
    ).strip().lower() not in ("1", "true", "yes"):
        return "127.0.0.1"
    return h


def resolve_falkordb_target(host: Optional[str], port: Optional[int]) -> Tuple[str, int]:
    """Single host/port resolution path for a FalkorDB provider.

    Composes ``apply_local_dev_falkordb_override`` (Docker hostname → host,
    opt-in for host-run dev processes) then ``_normalize_falkordb_host``
    (env Docker→host rewrite / IPv4 pin), in that exact order — the same
    composition every call site previously assembled inline (provider
    creation, projection registry resolve, registry key-list). Consolidating
    here is what guarantees a given ``(host, port)`` resolves to the SAME
    target in every process, so the read instance and the projection
    instance can no longer drift apart.
    """
    from .manager import apply_local_dev_falkordb_override
    host, port = apply_local_dev_falkordb_override(host, port)
    host = _normalize_falkordb_host(host)
    return host, port


def _text_properties(props: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The user properties free-text search reads: every one a node keeps —
    natively or, past the native budget, in ``propertiesRaw``. A value kept
    raw is still text a person searches for."""
    return {k: v for k, v in (props or {}).items() if k not in _RESERVED_NODE_KEYS}


def _compute_searchable_text(
    display_name: Optional[str],
    qualified_name: Optional[str],
    description: Optional[str],
    user_properties: Optional[Dict[str, Any]],
    tags: Optional[List[str]] = None,
) -> str:
    """Build a lowercased, space-joined searchable string for n.searchableText.

    Includes displayName, qualifiedName, description, tags, and every
    string-valued user property value. Capped at
    ``DeepSearchSettings.searchable_text_cap_bytes`` (env
    ``DEEP_SEARCH_SEARCHABLE_TEXT_CAP``, default 8192) so a node with
    very large string properties can't bloat the denormalised field.

    ``tags`` is normally a list of strings, but some call sites only
    have the node's JSON-encoded ``n.tags`` string on hand (that's how
    tags are stored on the FalkorDB node) — a str is parsed via
    ``json.loads`` and used if it decodes to a list; any other type is
    ignored.

    Truncated at a word boundary when the cap fires so the tail
    doesn't end mid-token (a partial token would defeat
    ``CONTAINS '<word>'`` substring search).
    """
    parts: List[str] = []
    if display_name:
        parts.append(display_name)
    if qualified_name:
        parts.append(qualified_name)
    if description:
        parts.append(description)
    if user_properties:
        for value in user_properties.values():
            if isinstance(value, str):
                parts.append(value)
    if isinstance(tags, str):
        try:
            parsed_tags = json.loads(tags)
        except (TypeError, ValueError):
            parsed_tags = None
        tags = parsed_tags if isinstance(parsed_tags, list) else None
    if isinstance(tags, list):
        parts.extend(t for t in tags if isinstance(t, str) and t)
    result = " ".join(parts).lower()
    # Lazy import to avoid pulling settings into module import time
    # (this helper is hot — called on every write).
    from backend.app.services.deep_search import get_deep_search_settings
    cap = get_deep_search_settings().searchable_text_cap_bytes
    if len(result) <= cap:
        return result
    # Trim at the last word boundary <= cap so we never end mid-word.
    truncated = result[:cap]
    last_space = truncated.rfind(" ")
    if last_space > 0:
        truncated = truncated[:last_space]
    return truncated


# Reserved node-key set — fields the provider writes directly onto a FalkorDB
# node. User-supplied `properties` keys that collide with these names are
# dropped at write time so provider state stays authoritative. Used by both
# the write-side split helper and the read-side reconstruction of the user
# `properties` dict (everything NOT in this set is a user property).
#
# `properties` is included because nodes upserted before the native-property
# refactor still carry the legacy JSON blob; the read path parses it as a
# transitional fallback, and the write path strips it on next write.
# `propertiesRaw` is the post-refactor escape hatch — a JSON-stringified
# dict of values that couldn't be written natively (nested objects, lists
# of dicts, etc.).
_RESERVED_NODE_KEYS: frozenset = frozenset({
    "urn", "entityType", "displayName", "qualifiedName", "description",
    "tags", "layerAssignment", "childCount", "sourceSystem", "lastSyncedAt",
    "level", "levelDigest",
    # Denormalised internal fields the write paths SET directly on the node
    # (provider save + FalkorDB projector). They are NOT user properties and
    # not GraphNode fields, so without reserving them the read-path treats them
    # as user `properties` — surfacing `entityId` (the raw urn) and
    # `searchableText` ("<displayName> <qualifiedName> …") in the Properties
    # panel. This leak hit every node a post-merge full re-seed rewrote.
    "entityId", "searchableText",
    "properties",      # legacy blob — read path no longer hydrates from it
    "propertiesRaw",   # native escape hatch for non-scalar property values
    # Provenance written by the conformance stamp: which SOURCE property each
    # canonical value was filled from. They are what lets a re-pointed mapping
    # rewrite its own previous work without ever touching a node that carried a
    # native urn / displayName. Provider-owned bookkeeping, not user data.
    "urnSource", "nameSource",
    # The versioning projector's content fingerprint, SET on every node it writes
    # (``n.gvHash``) so its in-place reconcile can tell what changed. Bookkeeping:
    # unreserved, it read back as a user property on every projected node — and a
    # canvas save wrote the browser's rounded copy of the 19-digit int64 back over it.
    "gvHash",
    # The board's stored helpers, which the projector keeps on the nodes of a key it owns
    # (``versioning/board_helpers.py``): child and parent counts, a parent's generation, and the
    # name's split words. Bookkeeping: reserved, the projector's keep-set never strips them.
    "gxCc", "gxPc", "gxGen", "gxAlt",
})


#: The platform-owned property names that live nowhere else. The rollup
#: edge's names, the ``_AggMeta`` stamp's and the projection node's are
#: ``falkordb_materialize._ROLLUP_ATTRIBUTE_NAMES`` /
#: ``_META_ATTRIBUTE_NAMES`` / ``_PROJECTION_NODE_ATTRIBUTE_NAMES`` and are
#: IMPORTED, not copied — one definition, per ``derived_artifacts``'s house
#: rule. These have no other home:
#:
#: * ``confidence`` — every edge writer SETs it (``save_custom_graph``'s edge
#:   batch, ``create_node``'s containment edge, ``create_edge``, and the
#:   versioning projector's ``_edge_merge_cypher``), and a read predicate
#:   filters on it.
#: * ``gvSeq`` / ``seq`` — the versioning projector's OWN rollup schema:
#:   ``r.gvSeq = item.seq`` on the AGGREGATED edge and
#:   ``MERGE (m:_GVRollupMeta {id:'meta'}) SET m.seq = $seq``
#:   (``projection.py``). Covered by no pre-flight anywhere — the
#:   materializer's capacity baseline checks its own nine names only.
#: * ``purgedAt`` — the ``_AggMeta`` purge stamp.
#: * ``gvHash`` / ``reconciling`` — the projector's in-place reconcile: the
#:   content fingerprint on every projected node and edge, and the
#:   ``_GVRollupMeta`` flag that marks a reconcile's rollup writes in flight.
#: * the board helpers' stamp (``derived_artifacts.HELPER_META_ATTRIBUTE_NAMES``,
#:   imported): what readers check before they trust the helpers.
_PROJECTOR_ATTRIBUTE_NAMES: frozenset = frozenset({
    "confidence", "gvSeq", "seq", "purgedAt", "gvHash", "reconciling",
}) | frozenset(HELPER_META_ATTRIBUTE_NAMES)


class AttributeNameLimitReached(RuntimeError):
    """The graph has no attribute ids left, found before a data write.

    Terminal and operator-facing: ids are never freed, so no retry, delete or
    lower budget changes the answer. The operator has to recreate the graph
    (drop and re-ingest) before loading into it."""


# A logical/control-flow signal, not a downstream failure: registered here so
# a CircuitBreakerProxy-wrapped provider re-raises it untouched instead of
# counting it and wrapping it as a transient ProviderUnavailable — three
# refused ingests would otherwise open the breaker and take READS off a graph
# that serves them perfectly. Registered at module top level, after the class,
# which is the supported pattern (see cancel.py) and runs long before any
# provider instance — and therefore any proxy — is constructed.
try:
    from backend.common.adapters.circuit import register_logical_exception

    register_logical_exception(AttributeNameLimitReached)
except Exception:  # pragma: no cover - import-time best-effort
    logger.exception("Failed to register AttributeNameLimitReached with circuit breaker")


_PLATFORM_PROPERTY_NAMES: Optional[frozenset] = None


def platform_property_names() -> frozenset:
    """Every property name the PLATFORM itself registers on a graph.

    Memoised, and it keeps the function-scope import: the materializer
    imports this module, so importing it at module scope would close a
    cycle (see the note in ``reserve_platform_property_names``).

    This is the cheap half of "what is eating my 65,534 attribute names?".
    The platform's own reserve is a compile-time constant, so a
    platform-vs-source split needs no query and no migration — subtract.
    Returns an empty frozenset if the materializer cannot be imported,
    which callers must read as "unknown", not "none".
    """
    global _PLATFORM_PROPERTY_NAMES
    if _PLATFORM_PROPERTY_NAMES is not None:
        return _PLATFORM_PROPERTY_NAMES
    try:
        from backend.app.providers.falkordb_materialize import (
            _META_ATTRIBUTE_NAMES,
            _PROJECTION_NODE_ATTRIBUTE_NAMES,
            _ROLLUP_ATTRIBUTE_NAMES,
        )
    except Exception:  # pragma: no cover - import-time only
        return frozenset()
    _PLATFORM_PROPERTY_NAMES = frozenset(
        _RESERVED_NODE_KEYS | _ROLLUP_ATTRIBUTE_NAMES | _META_ATTRIBUTE_NAMES
        | _PROJECTION_NODE_ATTRIBUTE_NAMES | _PROJECTOR_ATTRIBUTE_NAMES
    )
    return _PLATFORM_PROPERTY_NAMES


async def reserve_platform_property_names(
    run: Callable[..., Awaitable[Any]], graph_name: str, registered: Set[str],
) -> Set[str]:
    """Stake every property name the PLATFORM owns on the graph, BEFORE the
    first data write. Returns the names it staked, for the caller to fold
    into ``registered``; empty when there was nothing to do and empty when
    the reserve failed.

    These names are SCHEMA — fixed, known at compile time, and needed by
    every rollup the graph will ever hold. A source's property keys are
    DATA. Both draw on the same 65,534 attribute ids, first-come-first-served
    and never freed, so a source carrying tens of thousands of keys can spend
    the last id before the platform has written its first rollup. That is not
    hypothetical: a ~65,000-key source filled a production graph and its
    first aggregation run found room for none of the nine names a rollup
    write needs.

    Nothing else stakes a claim. ``ensure_indices`` would register five of
    the rollup names as a side effect of its edge-index DDL, but it is
    dispatched fire-and-forget so a bulk loader racing it wins, and its
    failures are collected and swallowed by contract. The names the platform
    needs then belong to whichever data key asked first, permanently.

    MECHANISM: a name is registered by being written and is never freed, so
    writing every platform name once and deleting the carrier reserves them
    all for the life of the graph — the property that causes the problem is
    the one that solves it. The carrier is a single ``:_PropReserve`` node
    (labels and relationship types have their own id spaces, so the label
    costs no attribute id) and no node persists. The attribute map is shared
    between node and edge properties, so one node reserves the rollup EDGE
    names too. The durability is the engine's, not an assumption: ids are
    minted in ``GraphContext_FindOrAddAttribute`` (src/graph/graphcontext.c),
    the only removal is the undo-log rollback of a failed query
    (src/undo_log/undo_log.c), and the RDB encoder serialises ALL attribute
    keys, so the reservation survives node deletion, restart and reload.

    NO LATCH: the caller passes what the graph has registered and this
    no-ops when that already covers the platform. Self-healing by
    construction — a graph a full seed DROPped, or one an operator recreated
    out of band, reads back without them and is reserved again, and a
    transient failure here is retried on the next write rather than latched
    away.

    Two statements, not one: ``CREATE … SET … DELETE`` in a single statement
    parses (FalkorDB's own flow suite has ``CREATE (n) SET n = {v:null}
    DELETE n RETURN n``), so the pair is a deliberate choice for an
    unambiguous shape on every build, not a workaround. A run that dies
    between them leaves a stray ``:_PropReserve`` node behind, which is why
    the label is in ``DERIVED_LABELS``.

    FAILURE POLICY: only the attribute limit itself is terminal — the graph
    is already full, so no rollup can be written or indexed on it ever
    again. Any other failure (an unimportable materializer, a transient
    store error) is logged at WARNING and the write proceeds: blocking every
    ingest would be worse than the problem being solved.
    """
    try:
        # Imported inside the call: the materializer imports THIS module, so
        # the provider must not import it at module scope. Inside the try,
        # so an ImportError takes the warn-and-proceed path like any other
        # failure rather than blocking every ingest.
        from backend.app.providers.falkordb_materialize import (
            _is_attribute_limit_error,
            _META_ATTRIBUTE_NAMES,
            _PROJECTION_NODE_ATTRIBUTE_NAMES,
            _ROLLUP_ATTRIBUTE_NAMES,
        )
    except Exception as exc:  # pragma: no cover - import-time only
        logger.warning(
            "reserving the platform's property names on %s failed (%s) — "
            "continuing: the names are registered by whatever writes them "
            "first, as before.", graph_name, exc,
        )
        return set()

    # The single definition, 80 lines above. Two copies of a five-way union
    # that nothing pins against each other is a divergence waiting to happen:
    # the capacity page's platform/source split and what this actually
    # reserves would drift apart silently. The accessor can only return the
    # empty "unknown" set when the materializer is unimportable — the same
    # condition the import above already caught and returned on — so the
    # subset check below can never see an empty set here.
    platform = set(platform_property_names())
    if platform <= registered:
        return set()

    # The value is a placeholder — registering the NAME is the whole point,
    # and the node carrying it is gone by the end of the pair.
    names = {name: True for name in sorted(platform)}
    try:
        await run("CREATE (r:_PropReserve) SET r += $names", {"names": names})
        await run("MATCH (r:_PropReserve) DELETE r", None)
    except Exception as exc:
        if _is_attribute_limit_error(exc):
            raise AttributeNameLimitReached(
                f"the graph {graph_name} has no FalkorDB attribute ids left, so "
                f"the platform's own property names cannot be registered: every "
                f"new key this ingest writes is stored as a value in "
                f"propertiesRaw instead of as a property — visible in the "
                f"Properties panel, unreachable by search, sort or predicates — "
                f"and the store refuses every rollup write and index on this "
                f"graph. Attribute ids are never freed — the graph's registered "
                f"names have spent them — so no retry and no delete changes "
                f"this: recreate the graph (drop and re-ingest the source) "
                f"before loading into it."
            ) from exc
        logger.warning(
            "reserving the platform's property names on %s failed (%s) — "
            "continuing: the write proceeds and the names are registered by "
            "whatever writes them first, as before.",
            graph_name, exc,
        )
        return set()
    return set(platform)


#: How many DISTINCT property names one graph may hold as native node
#: properties before a new name is stored as a value in ``propertiesRaw``
#: instead. FalkorDB numbers names with a 16-bit id per graph and never
#: frees one: a source whose nodes carry thousands of per-node metadata keys
#: spends the graph's 65,533 ids on keys that appear once, after which no
#: rollup can be written or indexed and the graph can only be recreated. The
#: budget keeps the names that carry the graph native (indexable, and
#: compared by Cypher) and puts the long tail in ``propertiesRaw``, where the
#: Properties panel shows it and search compares it from the JSON text —
#: exactly, but without an index (``falkordb_search.raw_properties``).
#: Counted against every name the graph has registered, platform names
#: included. Applies as a graph is written, and a name already registered
#: stays native — so raising it takes full effect only on a recreated graph.
#:
#: 50,000, not the 8,000 this shipped with, because
#: :func:`reserve_platform_property_names` now stakes the platform's own
#: names before the first data write: the budget no longer protects the
#: platform, and its only remaining job is to stop a graph reaching the
#: ceiling, where the store refuses every further new name — no rollup
#: write, no index — and the graph can only be recreated. What a demoted key
#: actually costs is search speed, not memory or the value itself: a
#: registered name that appears on few nodes costs almost nothing, because a
#: FalkorDB entity's attribute set is sized by the attributes PRESENT on it,
#: not by the names the graph has registered — so a generous default is
#: strictly safer than a tight one.
_NATIVE_PROPERTY_BUDGET_DEFAULT = 50_000


def _clamp_native_property_budget(raw: Any) -> int:
    """``raw`` as a budget, clamped to 100-60,000 — the ceiling less the room
    the platform's own names and a margin need. Anything unreadable falls
    back to the shipped default rather than to an accidental floor."""
    try:
        return max(100, min(60_000, int(raw)))
    except (TypeError, ValueError):
        return _NATIVE_PROPERTY_BUDGET_DEFAULT


def _native_property_budget() -> int:
    """The fleet-wide budget: ``FALKORDB_NATIVE_PROPERTY_BUDGET``, clamped."""
    return _clamp_native_property_budget(
        os.getenv("FALKORDB_NATIVE_PROPERTY_BUDGET", _NATIVE_PROPERTY_BUDGET_DEFAULT)
    )


def _is_native_value(v: Any) -> bool:
    """A value FalkorDB stores as a node property: a scalar, or a flat list
    of scalars. Everything else goes to the ``propertiesRaw`` blob."""
    if isinstance(v, bool) or isinstance(v, (str, int, float)):
        return True
    return isinstance(v, list) and all(
        isinstance(x, (str, int, float, bool)) for x in v
    )


def _admit_native_keys(
    props_iter: Iterable[Optional[Dict[str, Any]]], *,
    registered: Set[str], budget: int, reserve: Iterable[str] = (),
) -> Tuple[Set[str], List[str]]:
    """Which user property keys one writer call writes natively.

    A name the graph has already registered stays native — its id is spent,
    and a key's storage form must never flip on a node once chosen: a native
    value left behind under a newer blob value is what a search predicate
    would then match. The reserve — the source's identity and name
    properties, and the name fallbacks the read path checks — is always
    native, because the read path reads those BEFORE it merges the blob
    back. Every other key is admitted by how many nodes in this call carry
    it, ties by name, until the budget is full: deterministic on re-ingest,
    and the long tail is what gets demoted.

    Returns ``(native_keys, demoted)`` — the admitted names, and the keys
    stored as values this call, most common first.
    """
    counts: Dict[str, int] = {}
    for props in props_iter:
        for k, v in (props or {}).items():
            if v is None or k in _RESERVED_NODE_KEYS or not _is_native_value(v):
                continue
            counts[k] = counts.get(k, 0) + 1
    native: Set[str] = set(registered)
    native.update(r for r in reserve if r)
    ranked = sorted(
        (k for k in counts if k not in native), key=lambda k: (-counts[k], k),
    )
    room = max(0, budget - len(native))
    native.update(ranked[:room])
    return native, ranked[room:]


# One-time warning latch (W1.3): logged once per provider boot when we
# encounter a pre-refactor node that still carries the ``n.properties``
# JSON blob. The read path no longer hydrates from the blob — operators
# run the backfill migration to surface those properties as native fields.
_logged_legacy_blob: bool = False


def _split_user_properties(
    props: Optional[Dict[str, Any]], native_keys: Optional[Set[str]] = None,
) -> Tuple[Dict[str, Any], str]:
    """Split a user-supplied `properties` dict into (native_scalar, residual_json).

    ``native_keys`` — when given, the names ``_admit_native_keys`` admitted
    for this write: a scalar under any other key is stored as a value in the
    residual instead of becoming a node property, which is how the graph's
    attribute ids are kept for the names that carry it.

    Returns
    -------
    native_scalar : dict
        Keys whose values are FalkorDB-native (scalars or flat lists of
        scalars). Suitable for `SET n += $native_scalar` — each key becomes
        a real node property and is therefore indexable and Cypher-queryable.
    residual_json : str
        JSON-stringified dict of values that couldn't be written natively
        (nested dicts, lists of dicts, anything heterogenous). Always a
        string — empty dict serialises to "{}" so the SET clause always
        has a value and we don't need a separate REMOVE round-trip when
        the residual becomes empty on an upsert.

    Keys that collide with `_RESERVED_NODE_KEYS` are dropped with a warning
    so user data can't shadow provider-owned fields like `urn` or `level`.
    `None` values are skipped (writing null would shadow an existing value).
    """
    native: Dict[str, Any] = {}
    residual: Dict[str, Any] = {}
    collided: List[str] = []
    for k, v in (props or {}).items():
        if v is None:
            continue
        if k in _RESERVED_NODE_KEYS:
            collided.append(k)
            continue
        if _is_native_value(v) and (native_keys is None or k in native_keys):
            native[k] = v
        else:
            residual[k] = v
    if collided:
        logger.warning(
            "user-property keys collided with reserved node keys, dropping: %s",
            collided,
        )
    return native, json.dumps(residual)


def _sanitize_node_properties(payload: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Drop reserved keys from a node payload's nested ``properties`` dict on the WRITE path.

    The read path mirrors denormalised top-level fields (``childCount``, ``tags``, …) INTO
    ``properties``, and the canvas round-trips ``properties`` verbatim on save — so without this the
    stored version-row ``properties`` accumulates reserved keys, which the projector then drops one by
    one via :func:`_split_user_properties`, logging ``user-property keys collided with reserved node
    keys`` for every node. Sanitising on write keeps stored payloads to exactly the keys the projector
    would keep, silencing that flood and closing the pollution channel (same class as the earlier
    ``{id, confidence}`` corruption). Only the nested ``properties`` is touched — legitimate top-level
    fields (``urn``/``displayName``/``childCount``/…) are untouched. Returns the original payload
    unchanged when nothing is reserved (so hashes for already-clean payloads are byte-identical)."""
    if not isinstance(payload, dict) or not isinstance(payload.get("properties"), dict):
        return payload
    props = payload["properties"]
    clean = {k: v for k, v in props.items() if k not in _RESERVED_NODE_KEYS}
    if len(clean) == len(props):
        return payload
    return {**payload, "properties": clean}


def _node_from_props(
    props: Dict[str, Any],
    entity_type_str: Optional[str] = None,
    identity_property: Optional[str] = None,
    name_property: Optional[str] = None,
) -> Optional[GraphNode]:
    """Build GraphNode from FalkorDB node properties.

    ``identity_property`` / ``name_property`` are the source's resolved
    node-identity mapping (see ``backend.app.services.node_identity``). They
    make this function the READ-TIME half of the mapping: an id-keyed graph
    hydrates correctly on the very next request, without waiting for an
    aggregation run to stamp ``urn`` onto its nodes — which is what a
    read-only source or a dedicated projection can never get.

    Reconstructs the user `properties` dict from two layers, in
    increasing priority (later wins):

      1. Non-reserved native keys on the node — written by the
         post-refactor ingest path. The source of truth.
      2. JSON-stringified residual in `props['propertiesRaw']` —
         non-scalar values that couldn't be written natively (nested
         dicts, lists of dicts). Layered on top of native because
         residual keys are disjoint from native keys by construction.

    The pre-refactor ``n.properties`` legacy JSON blob is no longer
    consulted (W1.3 / greenfield cleanup). Nodes that still carry
    that blob will lose those properties on read until the next
    write hydrates them as native fields — operators run
    ``backend/scripts/migrate_native_properties.py`` to backfill.
    A one-time WARNING surfaces if such a node is observed so the
    operator knows to run the migration.
    """
    if not props:
        return None
    # Identity: the canonical `urn` when the node has one, else the source's
    # URN-equivalent. Before this fallback existed, EVERY node on an id-keyed
    # graph was dropped here — silently, one `return None` at a time — so the
    # canvas showed an empty graph and the mapping looked like it did nothing.
    urn = props.get("urn")
    if not urn and identity_property and identity_property != "urn":
        urn = props.get(identity_property)
    if not urn:
        return None
    entity_type = entity_type_str or props.get("entityType", "unknown")

    if "properties" in props:
        # Pre-refactor node still carries the legacy blob. Flag it once
        # per provider boot so operators can run the backfill. The
        # warning is bounded by ``_logged_legacy_blob`` (module-level
        # set) so we don't spam the logs in production.
        global _logged_legacy_blob
        if not _logged_legacy_blob:
            logger.warning(
                "deep_search: node urn=%s still carries the pre-refactor "
                "n.properties JSON blob; run "
                "backend/scripts/migrate_native_properties.py to backfill. "
                "These properties are NOT visible to advanced search "
                "until migrated.",
                props.get("urn"),
            )
            _logged_legacy_blob = True

    user_props: Dict[str, Any] = {}
    for k, v in props.items():
        if k in _RESERVED_NODE_KEYS:
            continue
        user_props[k] = v

    residual_blob = props.get("propertiesRaw")
    if isinstance(residual_blob, str) and residual_blob:
        try:
            residual_dict = json.loads(residual_blob)
            if isinstance(residual_dict, dict):
                user_props.update(residual_dict)
        except (json.JSONDecodeError, TypeError):
            pass

    try:
        return GraphNode(
            urn=str(urn),
            entityType=str(entity_type),
            # Onboarded third-party graphs often store the human name under
            # `name`/`title`/`label` rather than the platform's `displayName`,
            # which would otherwise render a BLANK node label. The source's
            # CONFIGURED name property goes first — that is the operator
            # telling us where the name lives, and it is the only thing that
            # can find a name under a key this list could never guess. The
            # common keys stay as the fallback for unmapped sources.
            displayName=(
                props.get("displayName")
                or (props.get(name_property) if name_property else None)
                or props.get("name")
                or props.get("title")
                or props.get("label")
                or ""
            ),
            qualifiedName=props.get("qualifiedName"),
            description=props.get("description"),
            properties=user_props,
            tags=json.loads(props["tags"]) if isinstance(props.get("tags"), str) else (props.get("tags") or []),
            layerAssignment=props.get("layerAssignment"),
            # DETERMINISTIC childCount (2026-08-20 ruling): the stored
            # property is an ingest-time snapshot that drifts as the graph
            # changes — it is NEVER a truth source. childCount is set ONLY
            # by the read paths that count real containment edges live
            # (get_nodes, get_nodes_batch, get_node, children fetches);
            # a path that cannot compute reports unknown, not stale.
            childCount=None,
            sourceSystem=props.get("sourceSystem"),
            lastSyncedAt=props.get("lastSyncedAt"),
        )
    except Exception as e:
        logger.warning(f"Failed to build GraphNode from props: {e}")
        return None


# ── Node identity in Cypher ──────────────────────────────────────────────────
#
# ``_node_from_props`` reads a node's identity as its ``urn``, else the source's
# mapped identity property (``id``…). Every query that anchors on, or returns,
# an identity has to read it the same way, or a node the canvas shows (an
# unstamped one — see ``stamp_identity_urns``) is one the trace cannot find:
# its edges come back with a null end and its neighbours are never reached.
# Each helper below emits EXACTLY the historical ``urn`` text when the source
# conforms, so an unmapped graph runs byte-identical Cypher.
#
# A mapped anchor is ``(v.urn IN $p OR v.`id` IN $p)``, not a ``coalesce``:
# both properties are indexed per label (``ensure_indices``) and FalkorDB
# (v4.18) plans the OR as one ``Node By Index Scan``, where a function over the
# property would scan the label. A stamped node (``urn == id``) matches both
# branches and still comes back once.

def _identity_mapped(ident: Optional[str]) -> bool:
    return bool(ident) and ident != DEFAULT_IDENTITY_PROPERTY


def _ident_of(ident: Optional[str], var: str) -> str:
    """A node's identity as a RETURN/WITH expression."""
    if not _identity_mapped(ident):
        return f"{var}.urn"
    return node_identity_expr(ident, var)


def _ident_cmp(ident: Optional[str], var: str, op: str, operand: str) -> str:
    """An index-seekable comparison of a node's identity with ``operand`` (a
    parameter, or an ``UNWIND`` row's field such as ``q.urn``)."""
    if not _identity_mapped(ident):
        return f"{var}.urn {op} {operand}"
    return f"({var}.urn {op} {operand} OR {var}.{quote_property(ident)} {op} {operand})"


def _ident_match(ident: Optional[str], var: str, param: str, op: str = "IN") -> str:
    """An index-seekable anchor on a node's identity (``op`` is ``IN`` or ``=``)."""
    return _ident_cmp(ident, var, op, f"${param}")


def _ident_node(ident: Optional[str], var: str, label_clause: str, param: str) -> Tuple[str, str]:
    """A single-node anchor: ``(pattern, predicate)``. The predicate is ``""``
    when the source conforms (the identity sits in the pattern's map); a mapped
    source has to say it in the WHERE."""
    if not _identity_mapped(ident):
        return f"({var}{label_clause} {{urn: ${param}}})", ""
    return f"({var}{label_clause})", _ident_match(ident, var, param, "=")


def _identity_str(value: Any) -> Optional[str]:
    """An identity cell as the client holds it — the rule ``_node_from_props``
    applies: nothing is None, anything else is its string."""
    if not value:
        return None
    return value if isinstance(value, str) else str(value)


def _conformance_stamp(ident: str, name_prop: str, stamp_urn: bool, stamp_name: bool) -> Tuple[str, str]:
    """``(SET, WHERE)`` of the conformance stamp (``stamp_identity_urns``) on ``n``.

    Two cases per property:
      FILL     — the canonical value is missing, so take it from the source property;
      RE-POINT — we filled it before from a DIFFERENT property (the marker says so),
                 so the mapping changed under us and the old value is stale.
    A node with no marker and a value present is native data: excluded by both.

    The two properties are stamped in ONE pass (the full stamp scans; two passes would
    double the cost on a multi-million-node graph), which means the WHERE matches a node
    that qualifies for EITHER. Each SET is therefore guarded by its OWN condition — an
    unguarded pair would let a node that only needed a displayName fill also have its
    native urn overwritten."""
    sets, wheres = [], []
    if stamp_urn:
        urn_cond = (
            f"((n.`urn` IS NULL OR (n.`urnSource` IS NOT NULL AND n.`urnSource` <> $ident)) "
            f"AND n.`{ident}` IS NOT NULL)"
        )
        sets.append(
            f"n.`urn` = CASE WHEN {urn_cond} THEN n.`{ident}` ELSE n.`urn` END, "
            f"n.`urnSource` = CASE WHEN {urn_cond} THEN $ident ELSE n.`urnSource` END"
        )
        wheres.append(urn_cond)
    if stamp_name:
        name_cond = (
            f"((n.`displayName` IS NULL OR (n.`nameSource` IS NOT NULL "
            f"AND n.`nameSource` <> $nameProp)) AND n.`{name_prop}` IS NOT NULL)"
        )
        sets.append(
            f"n.`displayName` = CASE WHEN {name_cond} THEN n.`{name_prop}` "
            f"ELSE n.`displayName` END, "
            f"n.`nameSource` = CASE WHEN {name_cond} THEN $nameProp ELSE n.`nameSource` END"
        )
        wheres.append(name_cond)
    return ", ".join(sets), " OR ".join(wheres)


#: The identity property ONE trace request runs under, tagged with the
#: provider it belongs to. The provider instance is shared across requests and
#: ``set_node_identity`` re-points it for each, so a walk that read the
#: attribute at every query could change identity halfway through.
_identity_snapshot: contextvars.ContextVar[Optional[Tuple[int, str]]] = contextvars.ContextVar(
    "falkordb_identity_snapshot", default=None,
)


def _snapshots_identity(fn):
    """Pin ``_identity_property()`` for the whole call (and every task it
    gathers) to the value the provider held when it started."""
    @functools.wraps(fn)
    async def wrapper(self, *args, **kwargs):
        token = _identity_snapshot.set((id(self), self._identity_property()))
        try:
            return await fn(self, *args, **kwargs)
        finally:
            _identity_snapshot.reset(token)
    return wrapper


def _pinned_identity() -> str:
    """The identity property the running request pinned (``_snapshots_identity``):
    what the search modules, which hold no provider of their own, key nodes on.
    ``urn`` outside a pinned request — a source keyed by ``urn`` reads as ever."""
    snap = _identity_snapshot.get()
    return snap[1] if snap else DEFAULT_IDENTITY_PROPERTY


#: A relationship's envelope, never one of its properties: its id, its confidence, the
#: platform's JSON bag of properties (``r.properties``) and the projector's fingerprint.
_EDGE_ENVELOPE_KEYS = frozenset({"id", "confidence", "properties", "gvHash"})

#: Relationships ``relationships_at`` reads a statement: no more than a reply holds on the stock
#: image (``RESULTSET_SIZE``, 10,000), which cuts one there without saying so.
_EDGES_AT_PAGE = 10_000


def _json_object(value: Any) -> Optional[Dict[str, Any]]:
    """``value`` as the platform's bag of properties — a JSON object in a string, as every
    platform writer stores ``r.properties``, or a dict as given; None for anything else."""
    if isinstance(value, dict):
        return value
    if not isinstance(value, str):
        return None
    try:
        parsed = json.loads(value)
    except (ValueError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _is_number(value: Any) -> bool:
    """A real, finite number: what an edge's ``confidence`` holds (NaN is not one)."""
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


def _native_edge_properties(rel_type: str, props: Dict[str, Any]) -> Dict[str, Any]:
    """The properties a relationship holds ON itself (``r.weight = 3``): every key outside the
    envelope, a ``confidence`` that is not a number, and a ``properties`` that is not the
    platform's bag. The platform writes an edge's properties this way too — each one the graph's
    property-name budget admits natively, the rest in the bag (:func:`_split_edge_properties`) —
    as a graph another tool built keeps all of them. Writers remove a native key the edge no
    longer holds (the projector's ``gone``, ``update_edge``), so every one read is the edge's.

    None for a rollup (``AGGREGATED``), whose attributes are the platform's own."""
    if is_derived_edge_type(rel_type):
        return {}
    out = {k: v for k, v in props.items() if k not in _EDGE_ENVELOPE_KEYS}
    conf = props.get("confidence")
    if conf is not None and not _is_number(conf):
        out["confidence"] = conf
    bag = props.get("properties")
    if bag is not None and _json_object(bag) is None:
        out["properties"] = bag
    return out


def edge_user_properties(rel_type: str, props: Dict[str, Any]
                         ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """A relationship's properties as every reader takes them from ``properties(r)``, and the
    part of them its JSON bag held: its native ones (:func:`_native_edge_properties`) with the
    bag over them — the bag wins a name both hold."""
    bag = _json_object(props.get("properties")) or {}
    return {**_native_edge_properties(rel_type, props), **bag}, bag


def _split_edge_properties(
    props: Optional[Dict[str, Any]], native_keys: Optional[Set[str]] = None,
) -> Tuple[Dict[str, Any], str]:
    """An edge's user properties as the writers store them: ``(native, bag)`` — each value
    FalkorDB stores natively under a name the budget admits (``native_keys``; None admits every
    one) on the relationship itself, where every search operator reaches it; everything else in
    the JSON bag ``r.properties``, as an edge always kept them. As :func:`_split_user_properties`
    does for a node — but nothing is dropped: a name the envelope uses (``id``, ``confidence``,
    ``properties``, ``gvHash``) stays in the bag, which the reader takes over a native key. A
    ``None`` value stays in the bag too (a native one would be no value at all)."""
    native: Dict[str, Any] = {}
    bag: Dict[str, Any] = {}
    for k, v in (props or {}).items():
        if (v is not None and k not in _EDGE_ENVELOPE_KEYS and _is_native_value(v)
                and (native_keys is None or k in native_keys)):
            native[k] = v
        else:
            bag[k] = v
    return native, json.dumps(bag, default=from_cell)


def _countable_edge_properties(props: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """An edge's properties as :func:`_admit_native_keys` counts them: without the envelope,
    whose names stay in the bag (:func:`_split_edge_properties`)."""
    return {k: v for k, v in (props or {}).items() if k not in _EDGE_ENVELOPE_KEYS}


def _edge_from_cells(source: Any, target: Any, rel_type: str, props: Dict[str, Any]) -> Optional[GraphEdge]:
    """:func:`_edge_from_row` over two identity cells read from the graph — or None
    when either end has no identity (no ``urn`` and no mapped property). Such an
    end can never be drawn or looked up, and building the edge raised: one such
    neighbour failed the whole read with a 500."""
    src, tgt = _identity_str(source), _identity_str(target)
    if src is None or tgt is None:
        return None
    return _edge_from_row(src, tgt, rel_type, props)


def _edge_from_row(source_urn: str, target_urn: str, rel_type: str, props: Dict[str, Any]) -> GraphEdge:
    """Build GraphEdge from FalkorDB edge data (``properties(r)``).

    Its properties are the relationship's own native ones (:func:`_native_edge_properties`) with
    the platform's bag over them — the bag wins a name both hold. Only a number is the edge's
    ``confidence``; the id is text, whatever the source stored."""
    conf = props.get("confidence")
    properties, _bag = edge_user_properties(rel_type, props)
    return GraphEdge(
        id=str(props.get("id") or f"{source_urn}|{rel_type}|{target_urn}"),
        sourceUrn=source_urn,
        targetUrn=target_urn,
        edgeType=str(rel_type),
        confidence=float(conf) if _is_number(conf) else None,
        properties=properties,
    )


@dataclass
class _ClosureWalk:
    """Mutable state of one ``trace_closure`` request's degree-exact walk —
    what the old loop kept as a dozen locals, shared with the helpers that
    now do the walking. ``reasons`` collects every truncation cause in the
    order it happened; the response reports the most severe."""
    ltypes: List[str]
    max_nodes: int
    deadline: float
    walk_deadline: float
    excluded: Set[str]
    visited: Set[str]
    discovered: Set[str]
    edges_by_id: Dict[str, GraphEdge] = field(default_factory=dict)
    upstream_urns: Set[str] = field(default_factory=set)
    downstream_urns: Set[str] = field(default_factory=set)
    cut_up: Dict[str, None] = field(default_factory=dict)
    cut_down: Dict[str, None] = field(default_factory=dict)
    degrees: Dict[str, Tuple[int, int]] = field(default_factory=dict)     # urn -> (in, out)
    paged: Dict[Tuple[str, str], str] = field(default_factory=dict)       # (urn, "up"|"down") -> "e:<n>"
    reasons: List[str] = field(default_factory=list)
    labels: Dict[str, str] = field(default_factory=dict)
    ring_up: List[Tuple[str, str]] = field(default_factory=list)          # partners found this hop
    ring_down: List[Tuple[str, str]] = field(default_factory=list)
    progress: int = 0                                                     # anchors walked this request
    unaddressable: int = 0                                                # rows skipped: an end with no identity
    unaddressable_sample: List[str] = field(default_factory=list)

    def query_timeout(self) -> float:
        return max(0.6, min(CLOSURE_QUERY_CAP_SECS, self.walk_deadline - time.monotonic()))

    def addressable(self, rec: Dict[str, Any]) -> bool:
        """Whether both ends of a hop row resolve to an identity — normalising
        them, in place, to the strings the client holds. A node with none (no
        ``urn`` and no mapped property) can never be hydrated, drawn or walked
        from, so its row is skipped and counted, not shipped as an edge into
        nothing (which raised, and failed the whole page with a 500). The row
        still counted toward the query's LIMIT, which is what keeps a hub's
        paging and the degree drift check honest."""
        src = _identity_str(rec.get("sourceUrn"))
        tgt = _identity_str(rec.get("targetUrn"))
        if src is None or tgt is None:
            self.unaddressable += 1
            if len(self.unaddressable_sample) < 5:
                self.unaddressable_sample.append(
                    f"{rec.get('edgeId')}->{rec.get('otherLabel') or '?'}")
            return False
        rec["sourceUrn"], rec["targetUrn"] = src, tgt
        rec["otherUrn"] = _identity_str(rec.get("otherUrn"))
        return True

    def record_edge(self, rec: Dict[str, Any]) -> None:
        eid = rec["edgeId"]
        if eid not in self.edges_by_id:
            self.edges_by_id[eid] = GraphEdge(
                id=eid,
                sourceUrn=rec["sourceUrn"],
                targetUrn=rec["targetUrn"],
                edgeType=rec["edgeType"],
                properties={},
            )


#: The declared :AGGREGATED edge indexes, from the one module that owns them
#: together with the query shape each is entered by. Four single-column
#: indexes that used to live here are retired — see RETIRED_EDGE_INDEXES —
#: because no query in this codebase filters on one of those properties
#: alone, so no plan could ever enter through them. They cost a document per
#: aggregated edge in memory, on every write, and again on every load.
_AGGREGATED_EDGE_INDEXES: tuple = tuple(edge_index_ddl())

#: How long a "these indices are on this graph" marker stands. Nothing in this
#: codebase ever issues DROP INDEX, so the set only grows and the marker could
#: in principle be permanent — the TTL is the floor under a graph dropped and
#: rebuilt behind our back, where the indices are gone and nothing says so.
_IDENTITY_STAMP_PACING_RATIO = float(
    os.getenv("AGGREGATION_IDENTITY_STAMP_PACING_RATIO", "0.5")
)
"""Gap after each conformance-stamp chunk, as a share of the time that chunk
took. The identity stamp is a write pass over the whole node ID space for any
source not keyed by ``urn``, on every run, and it used to go out flat out —
the same shape as the write path that took a master down, in the one place
nothing was watching. 0.5 leaves the node two thirds of its own time. Set 0
to restore the old flat-out timing exactly."""
_IDENTITY_STAMP_PAUSE_MAX_S = 2.0
"""Ceiling on one such gap, so a single slow chunk cannot stall the pass."""

_INDEX_MARKER_TTL_S = int(os.getenv("FALKORDB_INDEX_MARKER_TTL_S", str(24 * 3600)))

#: How long ONE node-level refusal silences the whole index set — for every
#: reader, on every pod, because it is written where they all look.
#:
#: Short on purpose. The conditions it covers (too few in-sync replicas, a
#: dataset loading, a node not answering) are live and lift on their own, and
#: the cost of guessing the lift too early is a single statement, not a
#: hundred. The cost of guessing it too late is a graph that reads unindexed
#: for longer than it had to.
_INDEX_BACKOFF_TTL_S = int(os.getenv("FALKORDB_INDEX_BACKOFF_S", "120"))


def _refuse_slow_parse(cypher: str) -> None:
    """Refuse a statement FalkorDB would take too long just to parse
    (``native_query.parse_cost``): no timeout bounds that time, and the thread
    parsing serves no one else meanwhile. What the provider writes itself never
    comes near; a search nested past what its compiler keeps linear could."""
    if parse_cost(cypher) > MAX_PARSE_COST:
        from backend.app.services.deep_search import CompileError

        raise CompileError(
            "This search nests too deeply for the graph database to read it quickly. Take out "
            "a level of nesting — a group, a NOT or a relationship inside another — and try again.")


class FalkorDBProvider(GraphDataProvider):
    """
    Graph data provider backed by FalkorDB.
    Schema: nodes have label = entityType, properties include urn, displayName, etc.
    Edges use relationship type = edgeType (CONTAINS, PRODUCES, etc.).
    """

    def __init__(
        self,
        host: str = "localhost",
        port: int = 6379,
        graph_name: str = "nexus_lineage",
        seed_file: Optional[str] = None,
        projection_mode: str = "in_source",
        username: Optional[str] = None,
        password: Optional[str] = None,
        connection_config: Optional[dict] = None,
        cache_redis_url: Optional[str] = None,
        auth_enabled: bool = True,
        tls_enabled: bool = False,
        provider_id: Optional[str] = None,
        extra_config: Optional[dict] = None,
        credentials: Optional[dict] = None,
        auto_reconcile: bool = True,
    ):
        # IPv6 dual-stack guard: "localhost" resolves to BOTH ::1 and
        # 127.0.0.1, and Docker commonly publishes IPv4 only, so the redis
        # ConnectionPool's ::1 attempt fails ("Connect call failed
        # ('::1', 6379)") and surfaces as a false "provider down". Pin
        # localhost to IPv4 (opt-out via FALKORDB_DISABLE_IPV4_NORMALIZE).
        # Setting self._host here covers both the connection factory pool
        # and preflight(), which read self._host.
        self._host = _normalize_falkordb_host(host)
        self._port = port
        self._graph_name = graph_name
        # Notices when this graph was dropped and written again elsewhere (eviction,
        # purge) — see ``graph_generation`` and ``_refresh_if_graph_rebuilt``.
        from .graph_generation import GraphRebuildWatch
        self._rebuild_watch = GraphRebuildWatch()
        self._id_tables_checked_at = float("-inf")  # see _id_tables_drifted
        # Connect-time index/projection reconcile. A READ-ONLY caller must
        # turn this off: the reconcile issues CREATE INDEX, which is a WRITE,
        # and a write to a graph key that does not exist CREATES it (this
        # file says so itself at the _build_and_verify PING comment). The
        # insights discovery probe is pointed at a graph name it only wants
        # to ASK about — a deleted one, or the ``nexus_lineage`` placeholder
        # manager.py substitutes for None — so reconciling there resurrects
        # deleted graphs and mints phantom ones.
        self._auto_reconcile = auto_reconcile
        self._seed_file = seed_file
        self._projection_mode = projection_mode  # "in_source" or "dedicated"
        # Connection topology config (standalone / sentinel / cluster).
        # Rides the provider record's extra_config["falkordbConnection"].
        # None / absent / "standalone" → legacy single-host behavior.
        # Resolved lazily in _ensure_connected via the connection factory.
        self._connection_config = connection_config
        # Per-provider dedicated cache Redis URL (carries a possible password,
        # so it travels via the encrypted credentials blob, not extra_config).
        # Deprecated alias — folded into ``self._credentials["cache_redis_url"]``
        # below so ``build_cache_client`` resolves it the same way as a
        # provider row's own encrypted ``cache_redis_url`` credential.
        self._cache_redis_url = cache_redis_url
        # Identity + raw config for the CACHE role's central resolver
        # (``build_cache_client``): the provider's own
        # ``extra_config.cacheConnection`` (non-secret topology/TLS) and its
        # decrypted credentials (cache_username/cache_password/... plus the
        # legacy cache_redis_url alias). Never the FalkorDB graph credentials
        # — the cache resolves its own auth, never inherits the graph's.
        self._provider_id = provider_id
        self._extra_config = extra_config
        merged_credentials = dict(credentials or {})
        if cache_redis_url and "cache_redis_url" not in merged_credentials:
            merged_credentials["cache_redis_url"] = cache_redis_url
        self._credentials = merged_credentials
        self._conn_cfg = None  # populated by _ensure_connected (FalkorDBConnConfig)
        # Failover state: a monotonic generation bumped on each client
        # rebuild, plus a lock so concurrent MOVED/connection errors
        # coalesce into a single rebuild instead of a thundering herd.
        self._conn_generation = 0
        self._failover_lock = asyncio.Lock()
        #: One index sweep per pod at a time — see ``ensure_indices``.
        self._index_sweeping = False
        self._proj_db = None   # separate client for {graph}_proj on cluster
        self._proj_pool = None
        # P1.6 — credentials previously dropped silently in
        # ProviderManager._create_provider_instance, causing NOAUTH errors
        # to be mis-classified as network failures and triggering false
        # breaker storms. They're now plumbed end-to-end:
        #   __init__ → preflight (RESP AUTH before PING)
        #            → _ensure_connected (driver auth via from_url args)
        #
        # Per-provider auth gate (extra_config.falkordbConnection.authEnabled,
        # default true). When auth is DISABLED for this provider, null the
        # FalkorDB graph credentials at this single chokepoint so NOTHING
        # downstream sends AUTH — the graph pool kwargs, preflight's AUTH-
        # before-PING, and load_connection_config() all read these fields.
        # This prevents credential leakage / NOAUTH storms against an
        # unauthenticated FalkorDB. The cache Redis resolves its OWN auth via
        # ``self._credentials`` (never these fields) and is intentionally
        # NOT gated by this flag.
        # Auth is ON unless EXPLICITLY disabled. ``authEnabled`` rides
        # extra_config.falkordbConnection.authEnabled and callers pass through
        # whatever was stored (``.get("authEnabled", True)``), so a null / 0 /
        # wrong-typed value used to be falsy here and SILENTLY NULL a saved
        # password — the "auth_required despite a saved credential" footgun the
        # operator keeps hitting after configuring auth in the UI. Only a real,
        # explicit false (bool ``False`` or "false"/"0"/"no"/"off") disables
        # auth; anything else keeps the configured credential. A configured
        # password against a genuinely UNauthenticated instance is still safe —
        # preflight treats the "no password set" reply as reachable and the
        # connect path's auth-negotiation drops the stale credential and
        # reconnects.
        auth_off = auth_enabled is False or (
            isinstance(auth_enabled, str)
            and auth_enabled.strip().lower() in ("false", "0", "no", "off")
        )
        self._auth_enabled = not auth_off
        # Normalize BEFORE storing: ""/whitespace-only creds must mean "absent"
        # here exactly as they do in load_connection_config, or preflight (which
        # reads self._username/_password directly) and the connect path would
        # disagree about whether this provider authenticates.
        from backend.app.providers.falkordb_connection import normalize_credentials
        username, password = normalize_credentials(
            username, password,
            context=f"FalkorDB provider {provider_id or f'{self._host}:{port}'}",
        )
        self._username = username if self._auth_enabled else None
        self._password = password if self._auth_enabled else None
        # Footgun guard: auth EXPLICITLY disabled while a graph password is saved
        # — the password is nulled above, so the graph connects UNAUTHENTICATED
        # and an auth-required instance (e.g. a requirepass Redis Cluster)
        # reports "auth_required". Surface it loudly.
        if auth_off and (password or (credentials or {}).get("password")):
            logger.warning(
                "FalkorDB provider %s: authentication is EXPLICITLY DISABLED "
                "(falkordbConnection.authEnabled=false) but a graph password is "
                "saved — connecting UNAUTHENTICATED. An auth-required instance will "
                "report 'auth_required'. Enable authentication for this provider, "
                "or clear the saved password.",
                provider_id or f"{self._host}:{port}",
            )
        # Connection-level TLS toggle (the provider record's tls_enabled, plus
        # the finer falkordbConnection.tls object resolved in _ensure_connected).
        # Applies to the graph (all topologies), preflight, and the cache.
        self._tls_enabled = tls_enabled
        self._graph = None
        # Per-instance connect cooldown (WS0.1). A recent connect failure
        # short-circuits repeated connect attempts within (and across) a
        # request: an unreachable / blackhole host would otherwise be
        # re-probed for EVERY one of a request's ontology-introspection +
        # read queries, each paying the full socket_connect_timeout and
        # summing to tens of seconds before the request finally 503s.
        # monotonic() deadline; 0.0 = no cooldown. The first attempt after
        # it lapses is allowed through, so recovery self-heals.
        self._connect_cooldown_until: float = 0.0
        self._connect_cooldown_s: float = float(
            os.getenv("FALKORDB_CONNECT_COOLDOWN_S", "5")
        )
        # In-flight guarded-op count. The ProviderManager's recovery eviction
        # defers close() while this is > 0 so it cannot tear the pool out from
        # under a running aggregation job (the 'NoneType has no query' race).
        self._inflight = 0
        #: See ``last_op_at``.
        self._last_op_at: Optional[float] = None
        # The graph store's own limits per node (``host:port``), as the
        # capacity sweep and the write budget read them
        # (``note_server_limits``): the per-query time cap (``TIMEOUT_MAX``)
        # every timeout this provider sends is clamped to, the per-query
        # memory ceiling and the thread count. Until a node has been read,
        # the env mirror ``FALKORDB_SERVER_TIMEOUT_MAX_MS`` is the cap.
        self._server_limits: Dict[str, Dict[str, Optional[int]]] = {}
        self._server_limits_seeded = False
        # The graph module's version on the node reads and writes go to (the master), read with
        # its limits as the provider connects and again after a failover, and the event that says
        # that read is done: whether the top level may seek its roots in an index
        # (``_roots_by_index``). None until read.
        self._graph_module_version: Optional[int] = None
        self._graph_module_read: Optional[asyncio.Event] = None
        self._proj_graph = None  # Dedicated projection graph (when mode = "dedicated")
        self._pool = None       # Graph query pool (used by FalkorDB)
        self._redis_pool = None  # Separate pool for Redis data-structure ops (caching, SADD, etc.)
        self._db = None
        # P2.3 — graceful cache-disable mode. When the cache Redis is
        # unreachable but the FalkorDB graph is fine, set this to False
        # so cache reads return None silently and cache writes are
        # dropped. Provider works DEGRADED (slower reads, no
        # materialization tracking) but does NOT fail availability —
        # mirroring Neo4j's pattern at line 271-276 of neo4j_provider.py.
        self._redis_available: bool = True
        # Application-layer concurrency cap for Cypher queries. Pool size
        # is FALKORDB_GRAPH_POOL_SIZE (default 24); we cap query-issuing
        # tasks below that so a burst of slow traces cannot exhaust the
        # pool and surface as opaque socket timeouts. The remaining pool
        # headroom is reserved for non-trace work (writes, schema
        # introspection, health checks).
        self._query_semaphore = asyncio.Semaphore(
            int(os.getenv("FALKORDB_QUERY_CONCURRENCY", "20"))
        )
        # AIMD state for aggregation MERGE sub-batch sizing. Starts at the
        # ceiling and shrinks on observed latency creep; per-instance so
        # different graphs on the same provider keep independent state
        # (each ProviderManager cache key is (provider_id, graph_name)).
        self._aggregation_sub_batch_size: int = self._MERGE_SUB_BATCH_SIZE
        self._aggregation_sub_batch_under_target_run: int = 0

        # AGGREGATED edge level-stamping state. Must live on every
        # instance from construction — ``set_entity_type_levels`` (called
        # by ContextEngine ontology resolution) reads ``_level_digest``
        # before ``ensure_indices`` has necessarily run.
        #
        # The probe runs lazily — it needs the level map (and its digest)
        # before it can ask "are stamps fresh?". `set_entity_type_levels`
        # triggers the probe whenever the digest changes. Until then,
        # ``_levels_backfilled`` stays None and the trace fast path uses
        # the label-scan fallback (correct, slower).
        #
        # ``_level_digest`` is the SHA-256 of the entity_type→level map
        # currently injected onto this provider. AGGREGATED edges carry
        # ``r.levelDigest`` set to whatever digest was current when they
        # were stamped; a mismatch means the ontology drifted and stamps
        # need a re-run of backfill_aggregated_levels.py.
        #
        # ``_levels_warning_for_digest`` throttles the "edges not stamped"
        # warning to at most one log line per (provider lifetime, digest)
        # pair, so per-request probes don't spam.
        self._levels_backfilled: Optional[bool] = None
        self._level_digest: Optional[str] = None
        self._levels_warning_for_digest: Optional[str] = None

        # Phase 1.6/1.8 — operator dials for the bulk-CREATE UNWIND batch size
        # and write timeout. Parsed + logged ONCE per process per env value
        # (see _resolve_bulk_create_knobs): providers are constructed
        # continuously at fleet scale (discovery worker transients, cache
        # rebuilds), and re-logging the same operator tuning on every
        # construction read as a per-request warning storm.
        self._bulk_create_batch_size, self._bulk_create_timeout_s = (
            _resolve_bulk_create_knobs()
        )

        # Phase 2 — provider-internal hard cap and latency-quiesce circuit.
        #
        # The write semaphore puts a structural ceiling on in-flight
        # writes to FalkorDB per (provider_id, graph_name) instance.
        # No caller can exceed it; the worker, ingest hooks, future
        # callers are all gated through ``_proj_query``. Default 2
        # tolerates one bulk-rebuild batch + one incremental MERGE
        # without competing for the single FalkorDB Cypher thread.
        _write_conc_raw = os.getenv("FALKORDB_WRITE_CONCURRENCY", "2")
        try:
            _write_conc = max(1, min(32, int(_write_conc_raw)))
        except ValueError:
            _write_conc = 2
            logger.warning(
                "FALKORDB_WRITE_CONCURRENCY=%r not an int; default 2.",
                _write_conc_raw,
            )
        self._write_semaphore = asyncio.Semaphore(_write_conc)
        self._write_concurrency_cap: int = _write_conc

        # Distributed admission controller (aggregation writes). Injected
        # per-job by the aggregation worker via ``set_admission_controller``
        # so N workers × M pods share one write budget per FalkorDB
        # endpoint instead of each pod throttling only itself. None →
        # the per-process ``_write_semaphore`` above is the only gate.
        self._admission_controller: Optional[Any] = None

        # Latency-quiesce: rolling window of last 50 write latencies (in
        # seconds), computed as p95 lazily on each write attempt. When
        # p95 climbs above ``_quiesce_trigger_s``, the provider enters
        # a "busy" state — all subsequent writes raise ``ProviderBusy``
        # for ``_quiesce_cooldown_s`` seconds. The worker treats this
        # as park-and-resume (not retry/error). Distinct from the
        # circuit breaker which trips on hard errors; quiesce is flow
        # control on observed slowness.
        from collections import deque
        self._write_latency_window: deque[float] = deque(maxlen=50)
        self._quiesce_until_monotonic: float = 0.0  # 0 = not quiesced

        # Quiesce trigger: write p95 > ``_QUIESCE_MULTIPLE × WRITE_TIMEOUT_TARGET``.
        # The target represents the "this is healthy" upper bound; the
        # trigger is 3× that, on the theory that 3× slowdown means
        # overload, not jitter.
        _target_raw = os.getenv("FALKORDB_WRITE_TARGET_S", "2.0")
        try:
            _target = max(0.1, min(60.0, float(_target_raw)))
        except ValueError:
            _target = 2.0
        self._quiesce_target_s: float = _target
        self._quiesce_trigger_s: float = _target * 3.0

        _cooldown_raw = os.getenv("FALKORDB_QUIESCE_COOLDOWN_S", "30")
        try:
            self._quiesce_cooldown_s: float = max(1.0, min(600.0, float(_cooldown_raw)))
        except ValueError:
            self._quiesce_cooldown_s = 30.0

    @property
    def _proj(self):
        """Transparent access to the projection graph.

        When projection_mode is "in_source", AGGREGATED edges live in the
        same graph as source data. When "dedicated", they go to a separate
        graph key (e.g. nexus_lineage_proj) on the same Redis instance.
        """
        if self._projection_mode == "dedicated" and self._proj_graph is not None:
            return self._proj_graph
        return self._graph

    def inflight_ops(self) -> int:
        """Number of guarded graph ops currently executing. The manager uses
        this to avoid closing a provider mid-job during recovery eviction."""
        return self._inflight

    def last_op_at(self) -> Optional[float]:
        """When this provider last finished talking to the store
        (``time.monotonic``), or None if it never has.

        The idle reaper's real question. ``inflight_ops()`` answers "is it
        busy THIS INSTANT", which a rebuild is not for most of a run — the
        compute stage is minutes of Python with no graph I/O at all — and the
        manager's own ``_last_used`` is stamped at checkout, which for a job
        that checks out once is minute zero for ever."""
        return self._last_op_at

    async def preflight(self, *, deadline_s: float = 1.5):
        """Fast reachability probe — TCP connect + Redis PING within
        ``deadline_s``. Does NOT touch the production pool, does NOT run
        any DDL. Returns a ``PreflightResult``; never raises for network
        failure.

        The ``/test`` admin endpoint and the manager's preflight gate
        invoke this before any expensive driver work, so an unreachable
        host fails fast (≤1.5s) instead of triggering 30-45s of half-
        blocking init in ``_ensure_connected``.

        P1.6 — credential plumbing: when a username/password is configured,
        ``redis_ping_preflight`` runs ``AUTH`` before ``PING``. Without
        this, an auth-protected FalkorDB would fail preflight with
        NOAUTH and trigger the same false breaker storm we're trying to
        prevent for unreachable hosts. When TLS is enabled, the probe
        completes a real TLS handshake (else a TLS-only server is wrongly
        marked unreachable). For sentinel the probe hits the first configured
        sentinel node (failover is the sentinel pool's job). For CLUSTER the
        probe resolves and pings the node that OWNS this graph — probing only
        an entry node would report healthy while the owning node is dead —
        falling back to the first startup node when discovery fails;
        connect() remains the authoritative topology check.
        """
        from backend.common.interfaces.preflight import (
            redis_ping_preflight, is_auth_reachable_reason,
        )
        from backend.app.providers.falkordb_connection import load_connection_config
        from backend.common.adapters.redis_tls import build_ssl_context

        # Resolve TLS/topology so preflight matches what connect() will use.
        cfg = self._conn_cfg or load_connection_config(
            self._connection_config,
            host=self._host, port=self._port,
            username=self._username, password=self._password,
            tls_enabled=self._tls_enabled,
            credentials=self._credentials,
        )
        # Reachability + AUTH probe. It must be CHEAP and deadline-clean by
        # construction — a health probe must never build a heavyweight client.
        ssl_ctx = build_ssl_context(cfg.tls_settings())

        if cfg.mode == "cluster" and not cfg.cluster_nodes:
            # Cluster mode with no startup nodes is a CONFIG error connect()
            # will also raise. Falling through to a standalone ping of
            # self._host probed the wrong thing entirely — typically localhost
            # — and reported a verdict about a host nobody will dial.
            from backend.common.interfaces.preflight import PreflightResult
            return PreflightResult.failure("cluster_nodes_missing", 0)

        if cfg.mode == "cluster" and cfg.cluster_nodes:
            # Do NOT build a RedisCluster to resolve the owning node here.
            # RedisCluster.initialize() connects to EVERY startup node, verifies
            # full slot coverage and RETRIES, and its aclose() blocks our
            # deadline-cancel — one slow/down node adds ~2s (measured) and under
            # real network latency this overruns the warmup budget, surfacing as
            # 'warmup_wall_clock_exceeded'; on discovery-timeout the old code then
            # pinged cluster_nodes[0], which may itself be the down node
            # ('connect_timeout'). Owning-node discovery is the CONNECT path's
            # job (cached in TopologyGraphClients; a dead slot owner is
            # re-resolved + evicted there). The probe only needs "is the cluster
            # reachable and are the credentials good?" — a raw AUTH+PING to any
            # LIVE startup node answers that, deterministically (self._password,
            # no discovery / no learned-auth strip in the probe path). Try nodes
            # in order so one down node never fails the probe.
            # …but the seed list is a set of ENTRY points, and this loop
            # stops at the first node that answers: a wedged owner sitting
            # behind a healthy entry node reported "ok" for a graph nobody
            # could read. When this process already holds a cluster client,
            # its OWN slot map says which node owns the key — no round trip,
            # no RedisCluster built here — so that node is probed first and
            # the seeds remain the fallback (and the only list before the
            # first connect, which is all this probe ever had).
            nodes = list(cfg.cluster_nodes)
            owner = await self._owning_endpoint()
            if owner is not None:
                nodes = [owner] + [n for n in nodes if tuple(n) != tuple(owner)]
            per_node = max(0.5, deadline_s / len(nodes))
            result = None
            for node_host, node_port in nodes:
                result = await redis_ping_preflight(
                    node_host, node_port,
                    deadline_s=per_node,
                    username=self._username,
                    password=self._password,
                    ssl_context=ssl_ctx,
                )
                # ok → reachable. A definitive auth verdict (auth_required /
                # auth_failed) is the same on every node — the whole cluster
                # shares ONE credential — so stop rather than retry N nodes.
                if result.ok or is_auth_reachable_reason(result.reason):
                    break
                # else (connect_timeout / refused / dns) this node is down —
                # try the next one.
            return result

        # Standalone pings host:port directly. Sentinel resolves the CURRENT
        # master first (a Sentinel daemon answers PONG while its master is dead);
        # that discovery is a single lightweight query, deadline-bounded, with a
        # fallback to the first sentinel node.
        host, port = self._host, self._port
        discover = None
        probe_username, probe_password = self._username, self._password
        probe_ssl = ssl_ctx
        if cfg.mode == "sentinel" and cfg.sentinel_nodes:
            host, port = cfg.sentinel_nodes[0]
            from backend.app.providers.falkordb_connection import (
                _sentinel_auth_kwargs,
                resolve_sentinel_master,
            )
            # The FALLBACK target is a Sentinel DAEMON: its own auth and its own
            # TLS listener, not the data plane's. Probing it with the graph
            # password / graph TLS context reported auth_failed or a garbled
            # handshake against a perfectly healthy tier on any deployment where
            # the two differ (e.g. TLS data plane + plaintext sentinels).
            # Discovery socket budget: the 1.0s floor false-failed discovery on
            # a >1s-RTT sentinel tier, silently downgrading the probe to a
            # daemon PING (a dead master read green). A provider's
            # connectTimeout raises it, capped by the preflight deadline.
            discover_s = min(deadline_s, max(1.0, cfg.socket_connect_timeout or 1.0))
            sentinel_kw = _sentinel_auth_kwargs(cfg, discover_s)
            probe_username = sentinel_kw.get("username")
            probe_password = sentinel_kw.get("password")
            probe_ssl = build_ssl_context(cfg.sentinel_tls_settings())
            discover = resolve_sentinel_master(cfg, discover_s)

        if discover is not None:
            started = time.monotonic()
            try:
                host, port = await asyncio.wait_for(
                    discover, timeout=max(0.5, deadline_s * 0.6),
                )
                # Discovery succeeded → the probe target is the MASTER: back to
                # data-plane credentials and data-plane TLS.
                probe_username, probe_password = self._username, self._password
                probe_ssl = ssl_ctx
            except Exception:
                pass
            deadline_s = max(0.3, deadline_s - (time.monotonic() - started))
        return await redis_ping_preflight(
            host, port,
            deadline_s=deadline_s,
            username=probe_username,
            password=probe_password,
            ssl_context=probe_ssl,
            # Standalone mode against a cluster-enabled node silently sees only
            # one node's graphs — surface it as a config verdict here (the /test
            # wizard and discovery last_error both carry preflight reasons).
            # Sentinel targets are never cluster nodes; cluster mode never
            # reaches this call.
            detect_cluster=(cfg.mode == "standalone"),
        )

    async def _owning_endpoint(self) -> Optional[Tuple[str, int]]:
        """``(host, port)`` of the node holding this graph, off the client
        this process already has, or None when it cannot say — nothing
        connected yet, not a cluster, anything at all going wrong. Bounded
        and swallowing: a reachability probe must never raise or block."""
        try:
            async with asyncio.timeout(0.5):
                _conn, node = await self._owner_of(self._graph_name)
        except Exception:                             # noqa: BLE001 — by contract
            return None
        host, port = getattr(node, "host", None), getattr(node, "port", None)
        if not host or not port:
            return None
        return str(host), int(port)

    def _build_pool_kwargs(self, socket_timeout: float) -> dict:
        """Graph connection-pool kwargs (sizing + timeouts + auth). TLS is
        applied inside the connection factory (raw pools need
        ``connection_class=SSLConnection``). Shared by the initial connect and
        the failover rebuild so the two can never drift apart."""
        graph_pool_size = (
            (self._conn_cfg.graph_pool_size if self._conn_cfg else None)
            or int(os.getenv("FALKORDB_GRAPH_POOL_SIZE", "24"))
        )
        from backend.app.providers.falkordb_connection import resilient_pool_kwargs

        kw: dict = {
            "max_connections": graph_pool_size,
            "decode_responses": True,
            **resilient_pool_kwargs(
                socket_timeout=socket_timeout,
                connect_timeout=(
                    self._conn_cfg.socket_connect_timeout if self._conn_cfg else None
                ),
            ),
        }
        # P1.6 — auth so the pool issues AUTH transparently (else NOAUTH is
        # mis-classified as a network failure and trips a false breaker).
        if self._username:
            kw["username"] = self._username
        if self._password:
            kw["password"] = self._password
        return kw

    async def _build_and_verify(self, graph_pool_kwargs: dict, init_timeout: float) -> None:
        """Build the graph client (+ the dedicated projection client on cluster),
        select the graphs, and verify the pool with ONE bounded connection-level
        PING. Shared by the initial connect and both auth-renegotiation rebuilds
        in ``_ensure_connected`` so the three paths can never drift apart.

        The verify is a Redis PING, never a GRAPH query: a read-only graph query
        raises "empty key" on a never-created graph (false "provider down"), and
        a read-write one would lazily create an empty graph key per probe.
        """
        from redis.asyncio import Redis
        from backend.app.providers.falkordb_connection import (
            build_graph_client,
            verify_not_cluster_node,
        )

        self._db, self._pool = await build_graph_client(
            self._conn_cfg,
            graph_name=self._graph_name,
            pool_kwargs=graph_pool_kwargs,
        )
        self._graph = self._db.select_graph(self._graph_name)
        # Projection graph for dedicated mode. On a Redis Cluster,
        # {graph}_proj may hash to a DIFFERENT shard than {graph}, so route it
        # through its own owning-node client; else it shares the same client.
        if self._projection_mode == "dedicated":
            proj_name = f"{self._graph_name}_proj"
            if self._conn_cfg.mode == "cluster":
                self._proj_db, self._proj_pool = await build_graph_client(
                    self._conn_cfg,
                    graph_name=proj_name,
                    pool_kwargs=graph_pool_kwargs,
                )
                self._proj_graph = self._proj_db.select_graph(proj_name)
            else:
                self._proj_db = self._db
                self._proj_graph = self._db.select_graph(proj_name)
        await asyncio.wait_for(
            Redis(connection_pool=self._pool).ping(),
            timeout=init_timeout,
        )
        # Standalone config against a cluster-enabled node would silently see
        # only one node's graphs — fail loud at build time (no-op otherwise).
        await verify_not_cluster_node(self._conn_cfg, self._pool, init_timeout)

    async def _ensure_connected(self):
        """Lazy connection to FalkorDB.

        Schema reconciliation (``ensure_indices``, ``ensure_projections``)
        is intentionally NOT run here — it is dispatched as a fire-and-
        forget background task on first successful connect so a slow DDL
        sweep cannot extend the request-path budget. See
        ``_schedule_reconcile_once`` below.
        """
        if self._graph is not None:
            return
        # WS0.1 connect cooldown: if a very recent connect attempt already
        # failed, fast-fail (<1ms) instead of re-paying the full
        # socket_connect_timeout. Without this, a single request's ontology
        # introspection (4-5 queries) + read + retries each re-probe an
        # unreachable/blackhole host and the request takes tens of seconds to
        # 503. The first attempt after the window lapses is allowed through.
        _now = time.monotonic()
        if _now < self._connect_cooldown_until:
            from redis.exceptions import ConnectionError as _RedisConnErr
            raise _RedisConnErr(
                f"FalkorDB {self._graph_name}: unreachable "
                f"(connect cooldown {self._connect_cooldown_until - _now:.1f}s)"
            )
        try:
            # Non-blocking ConnectionPool: on exhaustion raises ConnectionError
            # immediately instead of blocking the caller (and, for asyncio
            # BlockingConnectionPool, stalling the event loop while waiting
            # on a semaphore inside the loop itself). The circuit-breaker
            # proxy around this provider translates the failure into
            # ProviderUnavailable before it reaches the web tier.
            from backend.app.providers.falkordb_connection import (
                load_connection_config,
                build_cache_client,
            )

            # Resolve the connection topology (standalone / sentinel /
            # cluster). Default mode is standalone → byte-for-byte the
            # legacy single-host path. Sentinel/Cluster route via the
            # connection factory's adapter (the FalkorDB client only
            # accepts ``connection_pool=``). A single FalkorDB graph key
            # lives on one node, so cluster mode routes to the owning node.
            # tls_enabled (+ falkordbConnection.tls) gives TLS/mTLS in every
            # mode; resolved into self._conn_cfg so preflight/cache reuse it.
            self._conn_cfg = load_connection_config(
                self._connection_config,
                host=self._host, port=self._port,
                username=self._username, password=self._password,
                tls_enabled=self._tls_enabled,
                credentials=self._credentials,
            )
            socket_timeout = self._graph_socket_timeout()
            # The graph-pool socket timeout bounds a single Cypher query
            # (floored above the server's TIMEOUT_MAX — see
            # _graph_socket_timeout). Auth + TLS are applied inside the
            # connection factory (TLS via connection_class=SSLConnection on
            # the raw pools); pool_kwargs carries only sizing/timeouts/auth/
            # decode. Built once here and reused verbatim on failover rebuild.
            _graph_pool_kwargs = self._build_pool_kwargs(socket_timeout)
            if self._conn_cfg.mode != "standalone":
                logger.info(
                    "FalkorDB provider connecting graph %r via %s",
                    self._graph_name, self._conn_cfg.describe(),
                )
            # Redis for non-graph ops (caching, materialization tracking,
            # ancestor chains, stats). Resolved centrally via the CACHE role
            # (``build_cache_client``): the provider's own
            # ``extra_config.cacheConnection`` + encrypted cache_* credentials
            # win, else the global ``REDIS_CACHE_*`` endpoint, else the legacy
            # ``CACHE_REDIS_URL`` env. ALWAYS a DEDICATED endpoint with its OWN
            # auth and its OWN TLS — never inherited from FalkorDB (that
            # inheritance used to silently produce "no TLS" or "system trust
            # store" depending on the cache URL's scheme). ``None`` means no
            # cache is configured anywhere → cache DISABLED; the cache is never
            # co-located on the FalkorDB instance (ADR-020).
            from backend.common.adapters import TimeoutRedis
            redis_op_timeout = float(os.getenv("FALKORDB_REDIS_OP_TIMEOUT", "3"))
            # P2.3 — cache Redis is a BEST-EFFORT dependency. Wrapped in
            # its own try/except so an unreachable cache Redis sets
            # ``self._redis_available=False`` and degrades gracefully
            # instead of taking the whole provider down. Graph queries
            # (the load-bearing path) still work; cache misses just go
            # to the source. Without this, a cache Redis outage kills
            # FalkorDB availability even when FalkorDB itself is healthy.
            self._redis_available = True
            try:
                _raw_redis = build_cache_client(
                    provider_id=self._provider_id or "env",
                    extra_config=self._extra_config,
                    credentials=self._credentials,
                )
                self._redis_pool = None
                # Wrap in TimeoutRedis — every async call and pipeline.execute()
                # automatically gets an asyncio.wait_for() deadline. No call-site
                # wrapping needed. See backend/common/adapters/timeout_redis.py.
                if _raw_redis is None:
                    # No cache endpoint configured anywhere → degrade.
                    logger.warning(
                        "FalkorDB provider %r: no cache Redis configured — "
                        "ancestor/URN caches disabled (DEGRADED, graph queries "
                        "unaffected). Configure REDIS_CACHE_* / "
                        "extra_config.cacheConnection to enable caching.",
                        self._graph_name,
                    )
                    self._redis = None
                    self._redis_available = False
                else:
                    self._redis = TimeoutRedis(_raw_redis, timeout=redis_op_timeout)
            except Exception as exc:
                # Cache Redis construction failed. Provider continues
                # without cache; queries are slower but available.
                logger.warning(
                    "FalkorDB cache Redis unavailable (%s) — provider running "
                    "in cache-disabled mode (DEGRADED).", exc,
                )
                self._redis = None
                self._redis_available = False
            # Build graph client(s) + verify with one bounded PING (see
            # _build_and_verify — if the verify fails, the connect failed and
            # the caller's circuit breaker records it).
            from backend.app.providers.falkordb_connection import connect_verify_budget

            _init_timeout = connect_verify_budget(
                self._conn_cfg, float(os.getenv("FALKORDB_INIT_TIMEOUT", "3")),
            )
            try:
                await self._build_and_verify(_graph_pool_kwargs, _init_timeout)
            except Exception as _auth_exc:
                from backend.app.providers.falkordb_connection import (
                    is_auth_not_configured_error,
                    is_auth_required_error,
                    mark_instance_unauthenticated,
                    normalize_credentials,
                    raise_auth_config_error,
                    strip_credentials,
                    unmark_instance_unauthenticated,
                )

                if is_auth_not_configured_error(_auth_exc) and (
                    self._username or self._password
                ):
                    # The instance has NO authentication configured but this provider
                    # carries credentials (a stale password on the row, or auth turned
                    # off on the server). Reconnect WITHOUT them rather than reporting
                    # a healthy graph as down; the lesson is remembered for every other
                    # connection to this instance.
                    logger.warning(
                        "FalkorDB at %s has NO authentication configured but this "
                        "provider carries credentials — reconnecting without them.",
                        self._conn_cfg.describe(),
                    )
                    mark_instance_unauthenticated(self._conn_cfg)
                    self._conn_cfg = strip_credentials(self._conn_cfg)
                    self._username = None
                    self._password = None
                    await self._build_and_verify(
                        self._build_pool_kwargs(socket_timeout), _init_timeout,
                    )
                elif (
                    is_auth_required_error(_auth_exc)
                    and self._auth_enabled
                    and not (self._username or self._password)
                    and (
                        self._credentials.get("username")
                        or self._credentials.get("password")
                    )
                ):
                    # The mirror case: NOAUTH on a connect we made WITHOUT
                    # credentials while the row HAS them — the self-heal above
                    # nulled them earlier (instance was unauthenticated then) and
                    # authentication has since been re-enabled on the server.
                    # Restore the row credentials, un-learn, rebuild once WITH
                    # them; a second auth failure is a clean config error, so
                    # this can never loop.
                    logger.warning(
                        "FalkorDB at %s now REQUIRES authentication (it was "
                        "previously observed unauthenticated) — reconnecting with "
                        "the provider's saved credentials.",
                        self._conn_cfg.describe(),
                    )
                    unmark_instance_unauthenticated(self._conn_cfg)
                    self._username, self._password = normalize_credentials(
                        self._credentials.get("username"),
                        self._credentials.get("password"),
                    )
                    self._conn_cfg = load_connection_config(
                        self._connection_config,
                        host=self._host, port=self._port,
                        username=self._username, password=self._password,
                        tls_enabled=self._tls_enabled,
                        credentials=self._credentials,
                    )
                    try:
                        await self._build_and_verify(
                            self._build_pool_kwargs(socket_timeout), _init_timeout,
                        )
                    except Exception as _auth_exc2:
                        raise_auth_config_error(self._conn_cfg, _auth_exc2)
                        raise
                else:
                    # NOAUTH (instance wants credentials we lack) or WRONGPASS
                    # (credentials rejected) → a CONFIGURATION error, not an outage:
                    # raising ProviderConfigurationError keeps the breaker closed and
                    # tells the operator what to fix. Anything else propagates as-is.
                    raise_auth_config_error(self._conn_cfg, _auth_exc)
                    raise

            # Schema reconciliation runs OFF the request path. Fire-and-
            # forget background task; failures are logged but do not affect
            # connect outcome. Subsequent connects are no-ops because of the
            # ``_graph is not None`` guard above, so reconcile fires once
            # per provider instance, not once per query.
            self._schedule_reconcile_once()
            # The node's own limits, read off the request path once per
            # instance, so the per-query clamp follows the server rather
            # than the env mirror (see ``_server_timeout_cap_ms``).
            self._seed_server_limits()

            # Optional lazy seed (cheap when graph is non-empty; bounded by
            # the same init_timeout for the count query).
            if self._seed_file:
                count_result = await asyncio.wait_for(
                    self._graph.ro_query("MATCH (n) RETURN count(n) AS c", params={}),
                    timeout=_init_timeout,
                )
                if count_result.result_set and count_result.result_set[0][0] == 0:
                    await self._seed_from_file()
        except Exception as e:
            logger.error(f"FalkorDB connection failed: {e}")
            # WS0.1: arm the connect cooldown so the rest of this request's
            # queries (and immediately-following requests) fast-fail instead of
            # each re-paying the connect timeout against an unreachable host.
            self._connect_cooldown_until = time.monotonic() + self._connect_cooldown_s
            # Roll back any half-initialised graph state so a FAILED connect
            # does not leave a zombie handle. self._graph is assigned (line
            # above) BEFORE the verifying PING, so without this the
            # ``_graph is not None`` guard at the top of this method would make
            # every later call believe it is connected, skip reconnect, and
            # hammer a dead handle through the transient-retry stack
            # (~8-12s/call) instead of failing clean (~2-3s) and letting the
            # circuit breaker open. Next call does a fresh connect attempt.
            self._graph = None
            self._db = None
            self._proj_graph = None
            self._proj_db = None
            raise

    def _schedule_reconcile_once(self) -> None:
        """Schedule ``ensure_indices`` + ``ensure_projections`` as a
        background task. Idempotent — guarded by ``_reconcile_started``.

        Failures are logged at WARNING and do NOT raise into the connect
        path. The next call requiring a missing index will surface a
        logical error from the query, which is the correct signal — not
        a 30-45s connect-time stall.
        """
        # ``getattr`` on both: the introspection paths build this class
        # without ``__init__`` (see _proj/_endpoint_label), so neither
        # attribute is guaranteed to exist.
        if not getattr(self, "_auto_reconcile", True):
            return
        if getattr(self, "_reconcile_started", False):
            return
        self._reconcile_started = True

        async def _run():
            try:
                await self.ensure_indices()
                await self.ensure_projections()
                logger.info("FalkorDB reconcile complete (host=%s port=%s)", self._host, self._port)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(
                    "FalkorDB reconcile failed (host=%s port=%s): %s — provider remains usable",
                    self._host, self._port, exc,
                )

        # Detach the task — we don't await it. Hold a reference to prevent
        # GC under Python's "task may be GC'd before completion" rule.
        self._reconcile_task = asyncio.create_task(
            _run(), name=f"falkordb-reconcile-{self._host}:{self._port}"
        )

    # ── Timeout-guarded query helpers ────────────────────────────────
    # Every Cypher query routed through these methods gets an
    # asyncio.wait_for() deadline. TimeoutError is a network-class
    # exception — the CircuitBreakerProxy counts it toward the failure
    # budget and opens the breaker after fail_max consecutive failures.
    # Sourced from app.config.resilience so a single env var
    # (FALKORDB_QUERY_TIMEOUT / FALKORDB_WRITE_TIMEOUT) tunes every
    # consumer rather than each module reading os.getenv directly.
    from ..config import resilience as _resilience
    # Set while a node this provider talks to is known to be away, so the
    # next reads are answered without dialling it. Class-level defaults: a
    # provider built without ``__init__`` (introspection paths do) must read
    # them too.
    _failing_over_until: float = 0.0
    _failing_over_endpoint: Optional[str] = None

    _READ_TIMEOUT = _resilience.FALKORDB_QUERY_TIMEOUT_SECS
    _WRITE_TIMEOUT = _resilience.FALKORDB_WRITE_TIMEOUT_SECS
    _EDGES_BETWEEN_TIMEOUT = _resilience.FALKORDB_EDGES_BETWEEN_TIMEOUT_SECS
    _NODES_QUERY_TIMEOUT = _resilience.FALKORDB_NODES_QUERY_TIMEOUT_SECS
    del _resilience

    # FalkorDB engine cancels the query 500ms before the asyncio deadline so
    # the DB-side cancel races first (frees the worker thread + the pool
    # connection); asyncio.wait_for is the safety net for socket-level hangs.
    #
    # Clamped to the server's TIMEOUT_MAX: FalkorDB REJECTS (never runs) a
    # query whose TIMEOUT parameter exceeds it, so an over-budget caller
    # (e.g. the insights materialization's 600s) must degrade to "run for
    # up to TIMEOUT_MAX" rather than fail instantly with "The query TIMEOUT
    # parameter value cannot exceed the TIMEOUT_MAX configuration parameter".
    # The cap is what the node itself reports once it has been read
    # (``note_server_limits``); the env mirror only stands in before that.
    def _db_timeout_ms(self, seconds: float) -> int:
        return _clamp_db_timeout_ms(seconds, self._server_timeout_cap_ms())

    def _known_server_limits(self) -> Dict[str, Dict[str, Optional[int]]]:
        """The per-node limits read so far. Tolerates a provider built
        without ``__init__`` (the bare fakes in tests): nothing read, so the
        env values apply, exactly as before the first node is read."""
        limits = getattr(self, "_server_limits", None)
        if limits is None:
            limits = self._server_limits = {}
        return limits

    def _server_timeout_cap_ms(self) -> int:
        """The per-query time cap in force, milliseconds; 0 = no cap.

        The LOWEST ``TIMEOUT_MAX`` read from any node this provider's
        graphs live on — a query is rejected outright by the node that
        receives it, and a dedicated projection may live on a different
        node from its source graph — else ``FALKORDB_SERVER_TIMEOUT_MAX_MS``
        until a node has been read. A node reporting no cap (0) counts as
        unknown here, so the env value still bounds it: the harmless
        direction."""
        known = [
            int(v["timeout_max_ms"]) for v in self._known_server_limits().values()
            if v.get("timeout_max_ms")
        ]
        if known:
            return min(known)
        from ..config import resilience
        return int(resilience.FALKORDB_SERVER_TIMEOUT_MAX_MS or 0)

    def server_query_mem_capacity(self) -> Optional[int]:
        """The lowest per-query memory ceiling (``QUERY_MEM_CAPACITY``) read
        from any node this provider's graphs live on; None until a node has
        been read, or when every node read is unlimited."""
        known = [
            int(v["query_mem_capacity"]) for v in self._known_server_limits().values()
            if v.get("query_mem_capacity")
        ]
        return min(known) if known else None

    def server_thread_count(self) -> Optional[int]:
        """The FEWEST query threads (``THREAD_COUNT``) read from any node this
        provider's graphs live on; None until a node has been read.

        The lowest, like the timeout and memory caps above: a fleet-wide
        admission number sized from a wide node would over-admit the narrow
        one, and a graph can move between them on a failover."""
        known = [
            int(v["thread_count"]) for v in self._known_server_limits().values()
            if v.get("thread_count")
        ]
        return min(known) if known else None

    def server_resultset_size(self) -> Optional[int]:
        """The FEWEST rows one reply holds (``RESULTSET_SIZE``) on any node
        read; None until a node has been read, or when every node read is
        uncapped. The server cuts a reply there and drops the rest with no
        error and no marker. Read when the provider connects
        (``_seed_server_limits``), from the node it connects to."""
        known = [
            int(v["resultset_size"]) for v in self._known_server_limits().values()
            if v.get("resultset_size")
        ]
        return min(known) if known else None

    def _board_row_cap(self) -> int:
        """The most rows one board statement may return: ``_BOARD_ROW_CAP``,
        or the server's own cap where it is lower."""
        cap = self.server_resultset_size()
        return min(_BOARD_ROW_CAP, cap) if cap else _BOARD_ROW_CAP

    def server_limits_for(self, endpoint: str) -> Dict[str, Optional[int]]:
        """What has been read for one node — ``{}`` when nothing has."""
        return dict(self._known_server_limits().get(endpoint, {}))

    def note_server_limits(
        self, endpoint: str, *,
        timeout_max_ms: Optional[int] = None,
        query_mem_capacity: Optional[int] = None,
        thread_count: Optional[int] = None,
        timeout_default_ms: Optional[int] = None,
        resultset_size: Optional[int] = None,
    ) -> None:
        """Record what a reading of ``endpoint`` (``host:port``) found. The
        write budget calls this before every rebuild and the capacity sweep
        on every view, so a limit raised at runtime reaches the clamp on
        the next read. None never overwrites a known value; an unknown
        endpoint is ignored. The reply cap (``resultset_size``) is read only
        when the provider connects."""
        if not endpoint or endpoint == "unknown":
            return
        slot = self._known_server_limits().setdefault(endpoint, {})
        for key, value in (
            ("timeout_max_ms", timeout_max_ms),
            ("query_mem_capacity", query_mem_capacity),
            ("thread_count", thread_count),
            ("timeout_default_ms", timeout_default_ms),
            ("resultset_size", resultset_size),
        ):
            if value is not None:
                slot[key] = int(value)

    # ── Replication: how far behind the replicas of a graph's node are ──
    #
    # A rollup rebuild writes thousands of small batches to ONE node, and
    # FalkorDB replicates a write query below EFFECTS_THRESHOLD by having
    # every replica RE-RUN it — on the replica's main thread, with no
    # timeout. Nothing in the write path used to look at that, so a rebuild
    # could outrun its replicas until buffers overflowed, resyncs looped,
    # and the health probe killed a node that was busy applying. These two
    # primitives are what let the pipeline pace itself against the replicas
    # instead of only against the master's latency.

    def _rollup_graph_key(self) -> str:
        """The graph the rollups land on — the projection graph in
        dedicated mode, which may live on a different node."""
        if getattr(self, "_projection_mode", None) == "dedicated":
            return f"{self._graph_name}_proj"
        return self._graph_name

    def _rollup_client(self):
        dedicated = getattr(self, "_projection_mode", None) == "dedicated"
        return (getattr(self, "_proj_db", None) if dedicated else None) or self._db

    async def _owner_of(self, graph_key: Optional[str] = None):
        """``(connection, node)`` for the node owning ``graph_key`` — the
        node itself in cluster mode, ``None`` (the only node) otherwise."""
        from .shard_capacity import _owner

        db = self._rollup_client()
        conn = getattr(db, "connection", None)
        if conn is None:
            return None, None
        key = graph_key or self._rollup_graph_key()
        mode = getattr(self._conn_cfg, "mode", None)
        _endpoint, node = await _owner(conn, mode, key, refresh=False)
        return conn, node

    async def replication_state(
        self, graph_key: Optional[str] = None, *, timeout_s: float = 3.0,
    ) -> Dict[str, Any]:
        """``INFO replication`` on the node the rollups are written to.

        Returns the parsed state (role, connected replicas, per-replica
        offsets and lag, link status) or ``{}`` when it cannot be read.
        Never raises: replication awareness is a governor on the write
        rate, and a governor that can fail a run is worse than none.
        """
        state, _exc = await self._replication_probe(graph_key, timeout_s=timeout_s)
        return state

    async def _replication_probe(
        self, graph_key: Optional[str] = None, *, timeout_s: float = 3.0,
    ):
        """``(state, failure)`` — :meth:`replication_state` plus WHY it is
        empty.

        The read router has to tell a master that REFUSED the probe from one
        that merely missed its deadline: the first means the node is gone
        and its replicas are the only copies left, the second means a busy
        master that is still the master. ``{}`` alone cannot say which, and
        treating both as the first is how a busy shard declared itself dead.
        """
        from backend.app.services.graph_store import info_parse

        try:
            conn, node = await self._owner_of(graph_key)
            if conn is None:
                return {}, None
            async with asyncio.timeout(timeout_s):
                if node is not None:
                    raw = await conn.execute_command(
                        "INFO", "replication", target_nodes=node)
                else:
                    raw = await conn.info("replication")
        except Exception as exc:                      # noqa: BLE001 — by contract
            logger.debug("FalkorDB %s: replication state unreadable: %s",
                         self._graph_name, exc)
            return {}, exc
        return info_parse.replication_stats(info_parse.parse_info_text(raw)), None

    async def wait_for_replicas(
        self, graph_key: Optional[str] = None, *,
        min_replicas: int = 1, timeout_ms: int = 5000,
    ) -> Optional[int]:
        """``WAIT`` on the node the rollups are written to: how many
        replicas have acknowledged everything written so far.

        ``None`` when the question could not be asked at all (no client, a
        refusal) — the caller then proceeds rather than holding on a
        reading it does not have. The count may be below ``min_replicas``;
        that is the signal to slow down, not an error.
        """
        try:
            conn, node = await self._owner_of(graph_key)
            if conn is None:
                return None
            budget = max(0.5, timeout_ms / 1000 + 1.0)
            async with asyncio.timeout(budget):
                if node is not None:
                    acked = await conn.execute_command(
                        "WAIT", int(min_replicas), int(timeout_ms), target_nodes=node)
                else:
                    acked = await conn.execute_command(
                        "WAIT", int(min_replicas), int(timeout_ms))
        except Exception as exc:                      # noqa: BLE001 — by contract
            logger.debug("FalkorDB %s: WAIT unavailable: %s", self._graph_name, exc)
            return None
        if isinstance(acked, (list, tuple)) and acked:
            acked = acked[0]
        try:
            return int(acked)
        except (TypeError, ValueError):
            return None

    async def reconnect_owner(self, graph_key: Optional[str] = None) -> bool:
        """Re-resolve the node a graph lives on and rebuild the client.

        Called by a run that is waiting out a node it could not reach: a
        restarted pod comes back at a new address, and a failover moves the
        graph to a promoted replica, so the way back is a fresh topology
        lookup rather than redialing what used to answer. True when the
        rebuild completed — not a promise that the node is up, which the
        next query settles.
        """
        try:
            await self._rebuild_graph_client_for_failover(self._conn_generation)
            return True
        except Exception as exc:                      # noqa: BLE001 — the caller waits again
            logger.info("FalkorDB %s: reconnect attempt failed: %s",
                        self._graph_name, exc)
            return False

    def _endpoint_label(self) -> str:
        """``host:port`` of the configured endpoint, for log lines."""
        cfg = self._conn_cfg
        host = getattr(cfg, "host", None) or self._host
        port = getattr(cfg, "port", None) or self._port
        return f"{host}:{port}"

    def _seed_server_limits(self) -> None:
        """Read the connected node's limits once, detached from the connect
        path — a slow or refused ``GRAPH.CONFIG`` must never delay a query.
        Idempotent per instance. Failures are logged at INFO; the env
        mirror stays in force until a later read (the write budget before
        every rebuild, the capacity sweep on every view) succeeds."""
        if self._server_limits_seeded or self._db is None:
            return
        self._server_limits_seeded = True
        generation, version_read = self._conn_generation, asyncio.Event()
        self._graph_module_read = version_read

        async def _run():
            try:
                from backend.app.providers.shard_capacity import read_shard_memory
                try:
                    reading = await read_shard_memory(
                        self._db, mode=getattr(self._conn_cfg, "mode", None),
                        graph_key=self._graph_name,
                        timeout=float(os.getenv("FALKORDB_INIT_TIMEOUT", "3")),
                    )
                    # Unless a failover replaced the node meanwhile: the rebuild reads it again.
                    if generation == self._conn_generation:
                        self._graph_module_version = reading.graph_module_version
                finally:
                    version_read.set()
                self.note_server_limits(
                    reading.endpoint,
                    timeout_max_ms=reading.timeout_max_ms,
                    query_mem_capacity=reading.query_mem_capacity,
                    thread_count=reading.thread_count,
                    timeout_default_ms=reading.timeout_default_ms,
                )
                # The most rows a reply holds: the server cuts one there and
                # says nothing, so a reply that long is counted
                # (``_note_reply_rows``) and the board's batches are cut to
                # fit (``_board_row_cap``).
                from backend.app.providers.shard_capacity import read_resultset_size
                cap = await read_resultset_size(
                    self._db, mode=getattr(self._conn_cfg, "mode", None),
                    graph_key=self._graph_name,
                    timeout=float(os.getenv("FALKORDB_INIT_TIMEOUT", "3")),
                )
                self.note_server_limits(reading.endpoint, resultset_size=cap)
                if cap:
                    logger.info(
                        "FalkorDB %s: a reply holds at most %d rows (RESULTSET_SIZE), "
                        "and the server drops the rest without saying so. Replies that "
                        "long are counted (falkordb_replies_at_row_cap_total).",
                        reading.endpoint, cap,
                    )
                # The node's own failure-detector window, from the node.
                # Every query budget is derived from this, so reading it
                # here is what stops the clamp depending on a ConfigMap
                # somebody has to remember. Best-effort, like the rest.
                try:
                    from backend.app.providers.shard_capacity import _config_get

                    # The REDIS SERVER config, not the graph module's, and
                    # the distinction is the whole probe. Handed the client
                    # facade, ``_config_get`` reaches FalkorDB's own
                    # ``config_get``, which sends ``GRAPH.CONFIG GET`` — a
                    # namespace that knows nothing of ``cluster-node-timeout``
                    # and answers "unknown configuration field", swallowed
                    # into the DEBUG log below. The window then never came
                    # from the node at all and the clamp ran on the env
                    # mirror alone, which is exactly the dependency this read
                    # exists to remove. Every other caller passes the
                    # underlying connection; so does this one now.
                    conn = getattr(self._db, "connection", None)
                    if conn is None:
                        raise RuntimeError("no redis connection to ask")
                    pairs = await _config_get(conn, None, "cluster-node-timeout")
                    raw = pairs.get("cluster-node-timeout")
                    if raw is not None:
                        note_cluster_node_timeout(float(raw) / 1000.0)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:              # noqa: BLE001 — advisory
                    logger.debug(
                        "cluster-node-timeout not readable from %s (%s) — the "
                        "env mirror or the assumed window stays in force.",
                        self._endpoint_label(), exc,
                    )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.info(
                    "FalkorDB server limits not read for %s (env cap stays in force): %s",
                    self._endpoint_label(), exc,
                )

        self._server_limits_task = asyncio.create_task(
            _run(), name=f"falkordb-server-limits-{self._host}:{self._port}"
        )

    def _graph_socket_timeout(self) -> float:
        """Socket recv/send timeout for the GRAPH query pools.

        Floored above the longest query the app may send: the redis client
        applies ``socket_timeout`` to each ``read_response``, and a
        long-running Cypher query sends no bytes until it completes — a
        socket timeout below the query budget kills legitimate queries
        mid-flight. The floor is the larger of the env cap and the per-query
        knob maximum (600 s), plus 15 s: the server's ``TIMEOUT_MAX`` can be
        raised to the knob maximum at runtime, after the pool is built. The
        hang-net role the low per-tier value played is preserved by the
        per-call ``asyncio.wait_for`` in ``_ro_query``/``_query``, which
        bounds every call at its own (much smaller) budget regardless of
        socket state.
        """
        from ..config import resilience
        configured = (
            (self._conn_cfg.socket_timeout if self._conn_cfg else None)
            or float(os.getenv("FALKORDB_SOCKET_TIMEOUT", "10"))
        )
        cap_s = max(
            int(resilience.FALKORDB_SERVER_TIMEOUT_MAX_MS or 0) / 1000.0,
            _MAX_QUERY_BUDGET_S,
        )
        return max(float(configured), cap_s + 15.0)

    async def _rebuild_graph_client_for_failover(self, seen_generation: int) -> None:
        """Re-resolve and rebuild the FalkorDB client(s) after a cluster
        MOVED / connection drop. Coalesced: if another task already
        rebuilt past ``seen_generation`` we no-op. In cluster mode this
        re-discovers the node owning the graph key; in sentinel/standalone
        it reconnects against the (possibly newly-promoted) master/host.
        """
        if self._conn_cfg is None:
            return
        async with self._failover_lock:
            if seen_generation != self._conn_generation:
                return  # someone else already rebuilt for this failure
            from backend.app.providers.falkordb_connection import (
                build_graph_client, aclose_graph_client,
            )

            socket_timeout = self._graph_socket_timeout()
            # Same kwargs as the initial connect (auth; TLS re-applied inside
            # the factory) so failover never drops credentials or TLS.
            pool_kwargs = self._build_pool_kwargs(socket_timeout)

            # A failover can change which nodes are replicas and what they
            # are called, so the clients pinned to the old ones go with the
            # old primary rather than lingering and being vouched again.
            await self._release_pinned_replicas()
            self._repl_sample = {}
            self._repl_vouched_at = {}

            old_pool, old_proj_pool = self._pool, self._proj_pool
            old_db, old_proj_db = self._db, self._proj_db
            self._db, self._pool = await build_graph_client(
                self._conn_cfg, graph_name=self._graph_name, pool_kwargs=pool_kwargs,
            )
            self._graph = self._db.select_graph(self._graph_name)
            if self._projection_mode == "dedicated":
                proj_name = f"{self._graph_name}_proj"
                if self._conn_cfg.mode == "cluster":
                    self._proj_db, self._proj_pool = await build_graph_client(
                        self._conn_cfg, graph_name=proj_name, pool_kwargs=pool_kwargs,
                    )
                    self._proj_graph = self._proj_db.select_graph(proj_name)
                else:
                    self._proj_db = self._db
                    self._proj_graph = self._db.select_graph(proj_name)
            self._conn_generation += 1
            logger.warning(
                "FalkorDB %s: rebuilt client after failover (generation %d, %s).",
                self._graph_name, self._conn_generation, self._conn_cfg.describe(),
            )
            # The new master may run another graph module, under its own limits: what the old one
            # said is forgotten, and both are read again (``_seed_server_limits``).
            self._graph_module_version = None
            self._server_limits_seeded = False
            self._seed_server_limits()
            # Best-effort close of superseded clients AND pools. Closing the pool
            # alone is not enough in cluster mode: the client is a RedisCluster
            # holding a pool PER node, which the pinned pool does not own. In-flight
            # ops on them either complete or fail and are retried by _run_guarded.
            for old_d, old_p in ((old_db, old_pool), (old_proj_db, old_proj_pool)):
                if old_d is self._db or old_d is self._proj_db:
                    old_d = None            # still in use — rebuilt to the same object
                if old_p is self._pool or old_p is self._proj_pool:
                    old_p = None
                await aclose_graph_client(old_d, old_p)

    def _failing_over(self, exc: BaseException) -> "Exception":
        """The signal a caller gets while a node is being replaced.

        Sets a short memo first: for the next couple of seconds every other
        read of this graph is answered from it without dialling, which is
        what keeps a restarting shard from costing one dead socket per
        concurrent user."""
        from backend.common.adapters import ProviderFailingOver

        endpoint = _refused_endpoint(exc) or self._endpoint_label()
        self._failing_over_endpoint = endpoint
        self._failing_over_until = time.monotonic() + _FAILING_OVER_MEMO_S
        logger.warning(
            "FalkorDB %s: node %s is not answering — reporting a failover "
            "(readers retry in %ds; the breaker stays closed).",
            self._graph_name, endpoint, _FAILOVER_RETRY_AFTER_S,
        )
        return ProviderFailingOver(
            provider_name=self._graph_name,
            reason=(
                f"the graph store node {endpoint} holding this graph is "
                f"restarting or failing over"
            ),
            retry_after_seconds=_FAILOVER_RETRY_AFTER_S,
            endpoint=endpoint,
        )

    # ── Reads from in-sync replicas ──────────────────────────────────────

    async def _build_pinned_replica(self, host: str, port: int) -> Any:
        """A client bound to ONE replica, for the modes with no
        ``target_nodes``.

        ``build_node_client`` applies the same auth and TLS as the primary,
        so a replica read can never reach an authenticated deployment
        unauthenticated. Returned as a ``_NodeTarget`` so the vouching and
        the read address it the same way a cluster node is addressed.
        """
        from backend.app.providers.falkordb_connection import build_node_client

        pool_kwargs = self._build_pool_kwargs(self._graph_socket_timeout())
        db, pool = build_node_client(self._conn_cfg, host, port, pool_kwargs)
        return _NodeTarget(host, port, db=db, pool=pool)

    async def _pinned_replica_for(self, host: str, port: int) -> Optional[Any]:
        """The cached client for one replica, built on first use.

        One per replica, reused across reads: a pool per read would leak
        connections at the rate of the read path. Bounded, because the list
        comes from a node's own report and a broken deployment must not be
        able to make this unbounded.
        """
        cache = getattr(self, "_pinned_replicas", None)
        if cache is None:
            cache = self._pinned_replicas = {}
        key = f"{host}:{port}"
        hit = cache.get(key)
        if hit is not None:
            return hit
        if len(cache) >= _MAX_PINNED_REPLICAS:
            return None
        try:
            target = await self._build_pinned_replica(host, port)
        except Exception as exc:                          # noqa: BLE001 — master serves
            logger.debug(
                "FalkorDB %s: could not build a client for replica %s: %s",
                self._graph_name, key, exc,
            )
            return None
        cache[key] = target
        return target

    async def _release_pinned_replicas(self) -> None:
        """Drop every per-replica client. Called on close and whenever the
        primary is rebuilt, since a failover may have changed who the
        replicas are."""
        cache = getattr(self, "_pinned_replicas", None) or {}
        self._pinned_replicas = {}
        for target in cache.values():
            closer = getattr(target, "aclose", None)
            if closer is None:
                continue
            try:
                await closer()
            except Exception:                             # noqa: BLE001 — best effort
                pass

    async def _replica_candidates(self, graph_key: str) -> Tuple[Any, List[Any]]:
        """``(master, replicas)`` for ``graph_key`` — however this mode
        names its nodes.

        CLUSTER reads them out of the client's own slot map. SENTINEL and
        STANDALONE have no slot map, and do not need one: the master's own
        ``INFO replication`` names its replicas at CONNECTABLE addresses
        (the peer address of each replication link, not an announced
        alias), so there is no second address space to reconcile and each
        one gets a client of its own. An address that is not reachable from
        here simply fails to vouch, and the master serves.
        """
        conn = getattr(self._db, "connection", None)
        if conn is None:
            return None, []
        if self._conn_cfg is not None and self._conn_cfg.mode == "cluster":
            try:
                slot = conn.keyslot(graph_key)
                nodes = list(conn.nodes_manager.slots_cache.get(slot) or [])
            except Exception:                             # noqa: BLE001 — master serves
                return None, []
            if not nodes:
                return None, []
            return nodes[0], nodes[1:]

        primary = _NodeTarget(*self._primary_endpoint(), db=self._db)
        answer = await self._ask_node_role(primary)
        if not isinstance(answer, dict):
            return primary, []
        out: List[Any] = []
        for entry in (answer.get("replicas") or [])[:_MAX_PINNED_REPLICAS]:
            host, port = entry.get("ip"), entry.get("port")
            if not host or port is None:
                continue
            target = await self._pinned_replica_for(str(host), int(port))
            if target is not None:
                out.append(target)
        return primary, out

    def _primary_endpoint(self) -> Tuple[str, int]:
        """Where the primary client is pointed, for labelling only."""
        try:
            kwargs = self._db.connection.connection_pool.connection_kwargs
            return str(kwargs.get("host") or "primary"), int(kwargs.get("port") or 0)
        except Exception:                                 # noqa: BLE001 — a label
            return "primary", 0

    #
    # A shard's master takes every write AND, until now, served every read.
    # On a cluster with two replicas per shard that left two thirds of the
    # hardware idle while the master's query threads were the bottleneck for
    # a hundred people opening canvases. A read-only Cypher can be answered
    # by a replica that is in step with its master, which is what makes
    # interactive load scale with the replica count instead of with the
    # master's threads — and it keeps working while a master restarts.
    #
    # Four gates, because a stale answer is worse than a slow one:
    #   1. the provider allows it (``readFromReplicas``, default auto);
    #   2. the replica is online and within the lag threshold, sampled at
    #      most every few seconds per shard;
    #   3. this process has not written to the graph recently (the settle
    #      window) — a run must always see its own writes;
    #   4. the replica has not just failed us (a short penalty box).
    # Any error from a replica re-issues the same read on the master once.

    _replica_reads: int = 0
    _master_reads: int = 0
    _replica_fallbacks: int = 0

    def _replica_reads_enabled(self) -> bool:
        """Whether this provider may route a read off the master.

        Every mode may: cluster nodes are aimed at with ``target_nodes``,
        and sentinel/standalone replicas carry a client each (see
        ``_replica_candidates``). A deployment with no replicas simply has
        no candidates. ``read_from_replicas="never"`` is the operator's
        choice to stay on the master.
        """
        cfg = self._conn_cfg
        if cfg is None:
            return False
        return getattr(cfg, "read_from_replicas", "auto") != "never"

    def _note_local_write(self, graph_key: Optional[str] = None) -> None:
        """This process just wrote to a graph: its reads stay on the master
        until the settle window passes, so a caller always sees its own
        writes however fast it reads them back.

        …and, when the fleet stamp is wired, so does every OTHER process's —
        the read-back rarely lands on the pod that took the write. Stamped
        without awaiting: a write must not pay a coordination round trip, and
        the local pin already covers this process from here."""
        key = graph_key or self._graph_name
        if not hasattr(self, "_wrote_at"):
            self._wrote_at = {}
        self._wrote_at[key] = time.monotonic()
        self._stamp_fleet_write(key)

    def _stamp_fleet_write(self, graph_key: str) -> None:
        note = _fleet_write_note
        if note is None:
            return
        # This process knows the answer already — don't read back what it
        # just wrote, and don't let a cached "no" outlive the write.
        _fleet_stamp_cache[graph_key] = (time.monotonic(), True)
        try:
            task = asyncio.get_running_loop().create_task(note(graph_key))
        except Exception:                             # noqa: BLE001 — never fail a write
            return
        _FLEET_STAMP_TASKS.add(task)
        task.add_done_callback(_FLEET_STAMP_TASKS.discard)

    async def _fleet_wrote_recently(self, graph_key: str) -> bool:
        """Whether ANY process wrote this graph inside the settle window.

        Fails open to False — no bus, an unreachable one, a deployment that
        never wired it — which is exactly the per-process behaviour this
        extends, never something stricter than it."""
        recent = _fleet_write_recent
        if recent is None:
            return False
        now = time.monotonic()
        cached = _fleet_stamp_cache.get(graph_key)
        if cached is not None and now - cached[0] < _FLEET_WRITE_SAMPLE_S:
            return cached[1]
        try:
            answer = bool(await recent(graph_key))
        except Exception:                             # noqa: BLE001 — never fail a read
            answer = False
        _fleet_stamp_cache[graph_key] = (now, answer)
        return answer

    def _note_master_silent(self, graph_key: str, silent: bool) -> None:
        """Whether the last reading of this shard found its master mute."""
        if not hasattr(self, "_master_silent"):
            self._master_silent = {}
        self._master_silent[graph_key] = silent

    def _master_is_silent(self, graph_key: str) -> bool:
        return bool(getattr(self, "_master_silent", {}).get(graph_key))

    def _in_settle_window(self, graph_key: str) -> bool:
        at = getattr(self, "_wrote_at", {}).get(graph_key)
        return at is not None and (time.monotonic() - at) < _REPLICA_READ_SETTLE_S

    async def _replica_for(self, graph_key: str, *, include_master: bool = False):
        """A node that may answer a read of ``graph_key``, or None for the
        master.

        ``include_master`` puts the master into the rotation alongside the
        in-step replicas, ``_MASTER_READ_SHARE`` slots to their one each —
        None then means "the master, by its turn" rather than "no replica
        qualified", and the caller treats both the same way. Callers asking
        only "is there a usable replica?" leave it off.

        Never raises, and never blocks longer than one sample deadline
        (``_REPLICA_SAMPLE_TIMEOUT_S``) on a store that is unwell:
        everything it needs is either in the client's own slot map or in a
        cached ``INFO replication`` reading a few seconds old, and taking
        that reading is bounded as a whole rather than per node. The bound
        matters because this runs in FRONT of the read's own budget, not
        inside it.
        """
        if not self._replica_reads_enabled():
            return None
        consistency = _read_consistency.get()
        if consistency == "master":
            return None
        master, candidates = await self._replica_candidates(graph_key)
        replicas = [n for n in candidates if self._replica_usable(n)]
        if not replicas:
            return None
        vouched = await self._vouched_replicas(graph_key, replicas, master=master)
        # Read-your-own-writes pins a graph this process just wrote to its
        # master — unless that master is the node that has stopped
        # answering. Then the choice is a slightly stale answer from a
        # replica or no answer at all, and the work that genuinely cannot
        # tolerate the first is already pinned by ``read_from_master_only``
        # for its whole run, above.
        # The local pin is the fast path; the fleet stamp catches the eleven
        # read-backs in twelve that land on a pod which did not take the write.
        # A search asks to read no write of its own, and pinning it would send
        # its reads to the master exactly while writes are landing there.
        if consistency != "replica" and not self._master_is_silent(graph_key) and (
            self._in_settle_window(graph_key)
            or await self._fleet_wrote_recently(graph_key)
        ):
            return None
        if not vouched:
            return None
        # Round-robin so one replica does not take every read of a shard —
        # and, when the caller allows it, so the master's idle query threads
        # take their share instead of only writes. On the shipped overlay
        # (one replica per shard) that is the only doubling of read capacity
        # available without more hardware: `replicas: 3` cannot schedule on
        # the six-node pool the overlay's own README mandates.
        rotation: List[Any] = list(vouched)
        if include_master and _MASTER_READ_SHARE > 0 and consistency != "replica":
            rotation.extend([None] * _MASTER_READ_SHARE)
        self._replica_turn = (getattr(self, "_replica_turn", -1) + 1) % len(rotation)
        return rotation[self._replica_turn]

    def _replica_usable(self, node) -> bool:
        until = _REPLICA_PENALTY_BOX.get(f"{node.host}:{node.port}", 0.0)
        return time.monotonic() >= until

    def _penalise_replica(self, node, exc: BaseException) -> None:
        """A replica that errored is skipped for a while. One bad node must
        not be re-tried by every request that arrives.

        The box is keyed by ENDPOINT and shared across the process, not held
        per provider instance. A provider is cached per (provider_id, graph),
        so with hundreds of data sources that was hundreds of independent
        boxes for the same three replica endpoints — each having to learn
        "this node is bad" separately, and each learning it by spending one
        real read on it. When the failure is a timeout there is no budget
        left to fall back to the master, so that read is a 504 a user sees;
        thirty seconds later the whole set expired and the fleet paid the
        tuition again. One node's failure now benches it for every provider
        in the process, which is what "one bad node must not be re-tried by
        every request" was always trying to say."""
        endpoint = f"{node.host}:{node.port}"
        _REPLICA_PENALTY_BOX[endpoint] = time.monotonic() + _REPLICA_PENALTY_S
        logger.info(
            "FalkorDB %s: replica %s failed a read (%s) — master-only for %.0fs.",
            self._graph_name, endpoint, type(exc).__name__, _REPLICA_PENALTY_S,
        )

    async def _ask_node_role(
        self, node: Any, *, timeout_s: Optional[float] = None,
    ) -> Any:
        """What ``node`` says about ITSELF.

        One ``INFO replication`` addressed at the node. Never raises, and
        answers in three ways rather than two: the parsed reading;
        ``_PROBE_TIMED_OUT`` when the node took the connection and did not
        answer in time; ``None`` when it refused, was unreachable, or said
        something unparseable. An unreachable candidate is simply not a
        candidate, but for the MASTER those last two are different facts —
        see ``_PROBE_TIMED_OUT``.

        ``timeout_s`` is deliberately longer for the master than for a
        replica candidate, because the two probes answer different
        questions. A replica has to prove it is FIT to serve, and one that
        cannot say so promptly is not one to hand a read to. The master only
        has to prove it is THERE, and misjudging that is what costs
        read-your-own-writes — so it gets the deadline a loaded master's p99
        actually needs (``_REPLICA_SAMPLE_TIMEOUT_S``) rather than the one
        sized for discarding a slow replica.
        """
        from backend.app.services.graph_store import info_parse

        # A node with a client of its own answers for itself (sentinel and
        # standalone); a cluster node is addressed on the shared client.
        sender = node if hasattr(node, "execute_command") else None
        conn = sender or getattr(self._db, "connection", None)
        if conn is None:
            return None
        try:
            # BOTH sections in one call, which Redis allows and which costs
            # exactly what asking for one did. ``persistence`` carries
            # ``loading``: a node replaying its dataset answers INFO quite
            # happily while refusing every data command with -LOADING, so
            # the replication section alone cannot tell a node that is ready
            # from one that will be busy for the next hour.
            raw = await asyncio.wait_for(
                conn.execute_command(
                    "INFO", "replication", "persistence",
                    **({} if sender is not None else {"target_nodes": node}),
                ),
                timeout=(
                    _REPLICA_ASK_TIMEOUT_S if timeout_s is None else timeout_s
                ),
            )
        except _PROBE_TIMEOUT_EXC:                        # busy, not gone
            return _PROBE_TIMED_OUT
        except Exception:                                 # noqa: BLE001 — not a candidate
            return None
        try:
            info = info_parse.parse_info_text(raw)
            out = info_parse.replication_stats(info)
            out["loading"] = bool(info_parse.as_int(info.get("loading")))
            out["loadingEtaS"] = info_parse.as_int(info.get("loading_eta_seconds"))
            out["loadingPct"] = info_parse.as_float(info.get("loading_loaded_perc"))
            return out
        except Exception:                                 # noqa: BLE001 — not a candidate
            return None

    def _log_loading(self, endpoint: str, answer: Dict[str, Any]) -> None:
        """Say that a node is replaying, and how far it has to go.

        An hour of -LOADING and an indefinite hang read identically in a
        log. The node reports an ETA and a percentage, so pass them on —
        once per node per replay, since the window is seconds and a replay
        is minutes to hours.
        """
        warned = getattr(self, "_loading_warned", None)
        if warned is None:
            warned = self._loading_warned = set()
        if endpoint in warned:
            return
        warned.add(endpoint)
        eta = answer.get("loadingEtaS")
        pct = answer.get("loadingPct")
        logger.info(
            "FalkorDB %s: node %s is loading its dataset (%s%s) — it cannot "
            "serve reads until that finishes; routing around it.",
            self._graph_name, endpoint,
            f"{pct:.0f}% in" if isinstance(pct, (int, float)) else "progress unknown",
            f", about {eta // 60} min left" if isinstance(eta, int) and eta >= 60
            else (f", about {eta}s left" if isinstance(eta, int) else ""),
        )

    def _clear_loading_note(self, endpoint: str) -> None:
        getattr(self, "_loading_warned", set()).discard(endpoint)

    async def _vouched_replicas(
        self, graph_key: str, candidates: Sequence[Any], master: Any = None,
    ) -> List[Any]:
        """Which of ``candidates`` will answer a read of ``graph_key``
        correctly right now.

        EVERY NODE IS ASKED ABOUT ITSELF, and nothing is inferred from an
        address. The router used to ask the master which of its replicas
        were in step and intersect that with the client's own node list —
        two subsystems, two address spaces, compared as strings. On a cluster
        that announces hostnames (``cluster-preferred-endpoint-type
        hostname``) while ``INFO replication`` reports the peer IP of each
        replication link, that intersection is empty on every read and the
        whole path goes quietly inert.

        It also meant ROLE was inferred — from the master's ``slave<n>``
        list, or from the client's cached slot map — and both go stale the
        moment a failover or a role swap happens, which is precisely when
        sending a read to the wrong node costs the most. A node's own
        ``INFO replication`` carries its CURRENT role, its link health,
        whether it is mid-resync, and a lag computed from one snapshot
        (``master_repl_offset - slave_repl_offset``), so there is no
        cross-node skew and nothing to match: candidates and answers live in
        the client's address space alone.

        When the master is gone its replicas are the only copies of the
        graph still standing, so a link that is down stops disqualifying
        them — a stale answer beats no answer, the rule the old code kept by
        holding the master's last vouched set. A node reporting ``master``
        is never swept in by that relaxation: it IS the new master, and the
        router pins the master separately for read-your-own-writes.
        """
        cache = getattr(self, "_repl_sample", None)
        if cache is None:
            cache = self._repl_sample = {}
        vouched_at = getattr(self, "_repl_vouched_at", None)
        if vouched_at is None:
            vouched_at = self._repl_vouched_at = {}
        now = time.monotonic()
        by_key = {f"{n.host}:{n.port}": n for n in candidates}
        cached = cache.get(graph_key)
        if cached is not None and now - cached[0] < _REPLICA_SAMPLE_S:
            return [by_key[k] for k in cached[1] if k in by_key]

        # The master is asked too, and only so we know whether it is THERE.
        # Inferring that from "no replica reports a live link" is too clever:
        # one replica mid-resync gives the same signal as a dead master, and
        # relaxing then hands reads to a node that is deliberately not
        # serving. One extra INFO per shard per window buys a fact.
        probes = [self._ask_node_role(n) for n in candidates]
        if master is not None:
            probes.append(
                self._ask_node_role(master, timeout_s=_REPLICA_SAMPLE_TIMEOUT_S)
            )
        # ONE deadline for the WHOLE sample, not merely one per probe inside
        # it. ``_replica_for`` runs in FRONT of the read's own budget rather
        # than inside it, so every millisecond spent here is added to the
        # read — and it is spent exactly when the store is unwell. The
        # master is allowed the longer per-probe deadline because a loaded
        # master's ``INFO`` is slower than a replica's and misreading it is
        # what costs read-your-own-writes; this window is what stops that
        # generosity turning into unbounded routing latency.
        try:
            results = await asyncio.wait_for(
                asyncio.gather(*probes, return_exceptions=True),
                timeout=_REPLICA_SAMPLE_TIMEOUT_S,
            )
        except (asyncio.TimeoutError, TimeoutError):
            # Nothing described itself in time. Every probe counts as TIMED
            # OUT rather than absent: the nodes took the connections, so
            # this is load, and a master under load keeps its own reads.
            results = [_PROBE_TIMED_OUT] * len(probes)
        answers = results[:len(candidates)]
        master_answer = results[len(candidates)] if master is not None else None
        # A master that is REPLAYING cannot serve either, and it is not
        # silent — it answers INFO, which is why nothing used to mark it
        # unavailable and every read stayed pinned to it for the whole
        # replay while a good replica sat idle. Unavailable is unavailable.
        master_loading = (
            isinstance(master_answer, dict) and bool(master_answer.get("loading"))
        )
        if master_loading:
            self._log_loading(f"{master.host}:{master.port}", master_answer)
        elif isinstance(master_answer, dict) and master is not None:
            self._clear_loading_note(f"{master.host}:{master.port}")
        # SILENT means "not there" — never "slow". A master that took the
        # connection and missed the deadline is BUSY, which is the routine
        # shape under load, and it is still the only node holding this
        # process's own writes: calling it silent bypasses the settle window
        # and hands the read-back to a replica. Only a refusal, or an answer
        # that says it is replaying, makes the replicas the copies standing.
        master_answered = isinstance(master_answer, dict)
        master_timed_out = master_answer is _PROBE_TIMED_OUT
        master_silent = master is not None and not master_timed_out and (
            not master_answered or master_loading
        )

        strict: List[str] = []
        alive_replicas: List[str] = []
        for (key, _node), answer in zip(by_key.items(), answers):
            if not isinstance(answer, dict):
                continue
            if answer.get("role") != "replica":
                # A master — promoted, or never a replica. Either way not
                # ours to read as one.
                continue
            if answer.get("loading"):
                # Replaying its dataset: every read it took would come back
                # -LOADING. Excluded from the relaxed path too, which exists
                # to serve the copies still STANDING.
                self._log_loading(key, answer)
                continue
            link_up = answer.get("masterLinkStatus") == "up"
            lag = answer.get("lagBytes")
            within_budget = (
                not isinstance(lag, int) or lag <= _REPLICA_READ_MAX_LAG_BYTES
            )
            # A replica that was already far behind when its master died is
            # still a bad answer, so the relaxation below drops the LINK and
            # SYNC requirements and keeps the lag one: a detached replica
            # still reports the offsets its last snapshot knew, so the
            # figure remains readable. Only an unknowable lag is waved
            # through, and only once the master is gone.
            # It answered and is not replaying, so a NEXT replay on this
            # node is news again — pods get rotated more than once.
            self._clear_loading_note(key)
            if within_budget:
                alive_replicas.append(key)
            if (
                link_up
                and not answer.get("masterSyncInProgress")
                and isinstance(lag, int)
                and lag <= _REPLICA_READ_MAX_LAG_BYTES
            ):
                strict.append(key)

        if strict:
            chosen = strict
        elif master_silent and alive_replicas and _vouch_is_current(
            vouched_at.get(graph_key), now
        ):
            # The master is not there. Its replicas are the only copies of
            # this graph still standing, so a stale answer beats no answer —
            # the rule the old master-side sampling kept by holding the last
            # set it vouched for.
            chosen = alive_replicas
        else:
            chosen = []
        cache[graph_key] = (now, chosen)
        # Only a reading the MASTER took part in renews the vouch. The sample
        # it MISSED is precisely the one that has to age: re-stamping on every
        # miss is what left the relaxed set with no maximum age at all, so one
        # master that stayed unreachable froze its shard's lag verdict for as
        # long as it stayed gone. That verdict decays in a way the figures do
        # not show — a detached replica goes on reporting the offsets from the
        # moment it detached, so ``lagBytes`` stays readable and stops being
        # true. The ceiling is the only thing that notices.
        if master_answered:
            vouched_at[graph_key] = now
        self._note_master_silent(graph_key, master_silent)
        return [by_key[k] for k in chosen]

    def _pinned_to(self, graph, node):
        """The same graph, with its commands addressed to ONE node.

        The FalkorDB graph object binds its client's ``execute_command`` at
        construction; a shallow copy with that one attribute rebound keeps the
        schema and the result parsing exactly as they are.
        """
        import copy

        # A node with a client of its own IS the pin: select the same graph
        # on it and every command goes there, no rebinding needed. This is
        # how sentinel and standalone reach a replica, having no
        # ``target_nodes`` to aim with.
        if getattr(node, "db", None) is not None:
            return node.db.select_graph(graph.name)

        pinned = copy.copy(graph)
        base = graph.client.execute_command

        def _send(*args, **kwargs):
            kwargs.setdefault("target_nodes", node)
            return base(*args, **kwargs)

        pinned.execute_command = _send
        return pinned

    def read_routing_counters(self) -> Dict[str, int]:
        """How this provider's reads were served, since it was built."""
        return {
            "replicaReads": self._replica_reads,
            "masterReads": self._master_reads,
            "replicaFallbacks": self._replica_fallbacks,
        }

    async def _run_guarded(
        self, call: Callable[[], Awaitable[Any]], *,
        read_only: bool = False, pinned: bool = False,
    ) -> Any:
        """Execute a graph call with transparent retries for transient
        failures so the circuit breaker stays closed on blips.

        Two failure classes are absorbed:

        * **Transient connection drops** (redis ``ConnectionError`` /
          ``TimeoutError``, e.g. 'Connection reset by peer' under FalkorDB
          memory pressure) — retried with a short backoff in ALL modes.
          redis-py hands out a fresh pooled connection on the next call, so
          the retried op succeeds once FalkorDB recovers. Reads are
          idempotent; a retried write/flush re-applies at most one chunk's
          weight via MERGE ON MATCH (bounded, self-healing). In CLUSTER
          mode the second and later retries escalate to a full topology
          re-resolve (see below): a silently-dead owning node (rotated pod,
          new address) never answers MOVED, so redialing the pinned address
          would otherwise fail forever.
        * **Cluster routing changes** (Moved/Ask/ClusterDown) — only in
          cluster mode: rebuild the single-node client (re-resolve the key
          owner) and retry.

        ``call`` must reference ``self._graph`` / ``self._proj`` lazily so a
        retry after a rebuild picks up the new client. A non-transient query
        error propagates immediately. Retries run inside the caller's per-op
        ``asyncio.wait_for`` budget and query semaphore, so they still count
        against the concurrency cap; only ``asyncio.TimeoutError`` (the
        per-op deadline) is never retried.
        """
        attempt = 0
        schedule = _TRANSIENT_RETRY_BACKOFFS
        max_retries = len(schedule)
        memo = getattr(self, "_failing_over_until", 0.0)
        # The memo is a verdict about the MASTER: it exists so master-bound
        # work fails fast instead of piling up behind a node that is being
        # replaced. A read already addressed to a replica the router chose
        # is the one path that still works while that is true — answering it
        # with the memo turns the fallback into the error it exists to
        # avoid, at exactly the moment the replicas are the only copies of
        # the graph still standing.
        if read_only and not pinned and memo and time.monotonic() < memo:
            # A read that arrives while the node is known to be away is
            # answered now, from what the caller already has.
            from backend.common.adapters import ProviderFailingOver
            raise ProviderFailingOver(
                provider_name=self._graph_name,
                reason=(
                    f"the graph store node {self._failing_over_endpoint} holding "
                    f"this graph is restarting or failing over"
                ),
                retry_after_seconds=_FAILOVER_RETRY_AFTER_S,
                endpoint=self._failing_over_endpoint,
            )
        # In-flight op count: the manager's recovery-eviction defers close()
        # while this is > 0 so it can't tear the pool out from under a job.
        self._inflight += 1
        try:
            while True:
                try:
                    result = await call()
                    if getattr(self, "_failing_over_until", 0.0):
                        # It answered: the failover is over for everyone.
                        self._failing_over_until = 0.0
                    return result
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    # FalkorDB is loading its RDB into memory on restart — a
                    # transient "warming up" state, not an outage. Fast-fail
                    # with ProviderLoading (a logical/ignored signal, so the
                    # breaker stays CLOSED and this instance recovers the moment
                    # its load finishes) instead of retrying for ~1.75s and then
                    # tripping the breaker on a load that takes many seconds.
                    # The caller (FE) polls per the Retry-After hint.
                    if _is_loading_error(exc):
                        from backend.common.adapters import ProviderLoading
                        raise ProviderLoading(
                            provider_name=self._graph_name,
                            reason="graph is starting up (loading dataset into memory)",
                            retry_after_seconds=5,
                        ) from exc
                    # The node is up and answering reads, and REFUSING writes
                    # until enough replicas are back in sync. Its sibling
                    # above is the replica saying "I am loading"; this is the
                    # master saying "one of mine is". Same shape — transient,
                    # self-resolving, nothing about this graph is wrong — so
                    # the same treatment: a LOGICAL signal the breaker
                    # ignores, and a wait long enough to be worth taking.
                    #
                    # Without this it is an unclassified ResponseError: the
                    # breaker counts it, three writes open it, and a node
                    # reload that only ever blocked WRITES starts refusing
                    # every read of that graph too. Operators saw the raw
                    # "NOREPLICAS: Not enough good replicas to write".
                    if _is_no_replicas_error(exc):
                        from backend.common.adapters import ProviderBusy
                        node = self._endpoint_label()
                        # getattr, like ``_known_server_limits``: the bare
                        # fakes in tests never run __init__.
                        if not getattr(self, "_no_replicas_write_logged", False):
                            self._no_replicas_write_logged = True
                            logger.warning(
                                "FalkorDB %s: %s is refusing writes until enough "
                                "replicas are back in sync (min-replicas-to-write). "
                                "Reads are unaffected; writes wait. This is the "
                                "store's own guard, not a fault in this graph — "
                                "check the replicas of that shard.",
                                self._graph_name, node,
                            )
                        raise ProviderBusy(
                            provider_name=self._graph_name,
                            reason=(
                                f"{node} has too few in-sync replicas to accept "
                                f"writes (min-replicas-to-write); reads are "
                                f"unaffected"
                            ),
                            retry_after_seconds=_NOREPLICAS_RETRY_AFTER_S,
                        ) from exc
                    cluster = (
                        self._conn_cfg is not None
                        and self._conn_cfg.mode == "cluster"
                    )
                    # A topology that REPLACES a node that has gone: a cluster
                    # promotes a replica on cluster-node-timeout, sentinel does
                    # the same on down-after-milliseconds. Every protection
                    # below used to be gated on `cluster` alone, so in sentinel
                    # — the topology whose entire purpose is automatic failover
                    # — a master rotation fell through to the bare raise, the
                    # breaker counted it, and three readers of the three
                    # hundred opened it within milliseconds of each other. A
                    # ~10 s promotion became up to 30 s of refusing every
                    # request for the provider, with each half-open probe that
                    # landed before the promotion re-opening it.
                    #
                    # The two are NOT interchangeable below. `cluster` still
                    # decides the two genuinely cluster-shaped things — MOVED
                    # routing, and whether one shard's failure must be kept
                    # away from a breaker that spans every other shard —
                    # while `promoting` decides "wait, something is being
                    # replaced", which is true of both.
                    sentinel = (
                        self._conn_cfg is not None
                        and self._conn_cfg.mode == "sentinel"
                    )
                    promoting = cluster or sentinel
                    # …but only while there IS a promotion. When SENTINEL
                    # ITSELF cannot name a master, nothing is being promoted
                    # and nothing will be: no quorum, or the daemons are gone.
                    # That is a dead provider in the one mode where the
                    # provider is a single logical master, and the breaker is
                    # exactly the right place for it — fast-fail beats every
                    # request sitting through the escalated schedule first.
                    tier_gone = sentinel and _is_sentinel_discovery_error(exc)
                    # Cluster slot moved → rebuild the single-node client, retry.
                    if cluster and _is_cluster_routing_error(exc):
                        if attempt >= max_retries:
                            raise
                        gen = self._conn_generation
                        attempt += 1
                        logger.warning(
                            "FalkorDB %s: cluster redirect (%s) — rebuilding "
                            "client and retrying (%d/%d).",
                            self._graph_name, type(exc).__name__,
                            attempt, max_retries,
                        )
                        await self._rebuild_graph_client_for_failover(gen)
                        continue
                    # The node says it is a replica now: our pool is pointed
                    # at a demoted master. Re-resolve and retry in ANY mode —
                    # this is the sentinel/standalone shape of what MOVED is
                    # for a cluster, and it is bounded by the same schedule so
                    # a node that is never coming back cannot hold the
                    # caller's whole budget.
                    if _is_role_changed_error(exc) and not pinned:
                        # A demotion is a node being REPLACED, so it gets the
                        # same schedule a refused connection does rather than
                        # the transient one. The transient ladder is 1.75s and
                        # spent it back to back with no wait at all — against
                        # a cluster that does not DECLARE a failover until
                        # ``cluster-node-timeout`` (15s on the shipped overlay)
                        # and then has to hold an election, all three retries
                        # landed on the same demoted node before the promotion
                        # any of them was waiting for had happened.
                        escalated_role = (
                            _REFUSED_RETRY_BACKOFFS if cluster
                            else _SENTINEL_RETRY_BACKOFFS
                        )
                        if not read_only and schedule is not escalated_role:
                            schedule = escalated_role
                            max_retries = len(schedule)
                        if read_only:
                            # A READ does not get the long wait, for the same
                            # reason it does not on a refusal — and here the
                            # wall clock settles it either way:
                            # ``_retry_wall_clock`` budgets a read for the
                            # TRANSIENT window only, so an escalated ladder
                            # would be cut short by the deadline and surface
                            # as ``asyncio.TimeoutError``, which nothing reads
                            # as a failover. One re-resolve, then say what it
                            # is and let the caller decide.
                            max_retries = min(max_retries, _READ_REFUSED_RETRIES)
                        if attempt >= max_retries:
                            # Not the raw error. A caller that gets that has no
                            # way to tell a promotion in progress from a query
                            # that is simply wrong, and for a rebuild the
                            # difference is everything: ``ProviderFailingOver``
                            # parks the job and keeps its checkpoint, while an
                            # unclassified error spends a retry — and a retry
                            # re-runs extract and compute from zero.
                            raise self._failing_over(exc) from exc
                        backoff = schedule[attempt]
                        gen = self._conn_generation
                        attempt += 1
                        logger.warning(
                            "FalkorDB %s: the node says it is a replica now "
                            "(%s) — re-resolving the master and retrying "
                            "(%d/%d after %.2fs).",
                            self._graph_name, type(exc).__name__,
                            attempt, max_retries, backoff,
                        )
                        await asyncio.sleep(backoff)
                        await self._rebuild_graph_client_for_failover(gen)
                        continue
                    # Transient connection drop (any mode) OR a graph handle that
                    # was nulled mid-flight (evicted/closed by the manager's
                    # recovery path during this retry) → rebuild the client and
                    # retry within budget. _ensure_connected is a no-op when the
                    # handle is still live (redis-py self-heals the pool) and a
                    # full rebuild when close() nulled it.
                    handle_lost = _is_null_handle_error(exc)
                    refused = (
                        promoting and not tier_gone
                        and _is_connection_refused_error(exc)
                    )
                    # A PINNED call is addressed to one node the READ ROUTER
                    # chose — today always a replica — and its caller holds a
                    # master to fall back on. None of the failover machinery
                    # below is about that node, and all of it is harmful here:
                    #
                    #  * ``_failing_over`` is a verdict about the MASTER.
                    #    ``_replica_at_fault`` says so and returns False for
                    #    it, so minting one from a replica's refusal made
                    #    ``_read_query`` re-raise instead of falling back —
                    #    the healthy master never tried, the bad replica never
                    #    benched (the raise happens before ``_penalise_replica``),
                    #    so the very next read picked it again. The memo it set
                    #    on the way out then failed the master-turn reads too.
                    #    With ``--repl-timeout 300`` on the shipped overlay a
                    #    replica whose node dies without a clean FIN stays
                    #    ``state:online`` in the master's INFO for five minutes,
                    #    and ``_replicas_in_step`` keeps admitting it for all of
                    #    them: ~100% of that shard's reads 503 while its master
                    #    sits idle.
                    #  * the refused schedule (17.5s) and the topology
                    #    re-resolve are for a node the provider has no
                    #    alternative to. Spending either on a replica makes the
                    #    caller wait out a failover window before reaching a
                    #    master that could have answered at once.
                    #
                    # So a pinned call keeps the fast transient schedule and
                    # raises the underlying error, which is what
                    # ``_replica_at_fault`` reads to bench the node and re-run
                    # on the master.
                    escalated = (
                        _REFUSED_RETRY_BACKOFFS if cluster
                        else _SENTINEL_RETRY_BACKOFFS
                    )
                    if refused and not pinned and schedule is not escalated:
                        # Nothing is listening: give the topology time to
                        # notice and promote, instead of spending the whole
                        # budget redialing a dead address. Each waits on its
                        # OWN clock — see _SENTINEL_RETRY_BACKOFFS.
                        schedule = escalated
                        max_retries = len(schedule)
                    if refused and read_only and not pinned and attempt >= _READ_REFUSED_RETRIES:
                        # One re-resolve was enough to know: the owner is not
                        # answering and someone is waiting on this read.
                        raise self._failing_over(exc) from exc
                    if (handle_lost or _is_transient_connection_error(exc)) and attempt < max_retries:
                        backoff = schedule[attempt]
                        attempt += 1
                        # Cluster: the pinned single-node pool redials the SAME
                        # address, so once a plain redial has also failed
                        # (attempt 2+) assume the owning node is gone — a
                        # rotated pod comes back at a NEW address and a dark
                        # node never answers MOVED — and re-resolve the
                        # topology (finds the promoted replica) instead of
                        # redialing a corpse. The first retry stays the cheap
                        # redial: it absorbs same-node blips (reset-by-peer)
                        # without pool churn.
                        # A refusal is proof the address is dead, so re-resolve
                        # from the FIRST retry; a reset may be one bad socket,
                        # which the cheap redial absorbs without pool churn.
                        # Sentinel re-resolves too: _rebuild_graph_client_for_failover
                        # goes back through build_graph_client, which re-runs
                        # discover_master — the promoted node, by name.
                        reresolve = (promoting and not pinned and not handle_lost
                                     and (refused or attempt >= 2))
                        logger.warning(
                            "FalkorDB %s: %s (%s) — %s + retry %d/%d after %.2fs.",
                            self._graph_name,
                            "lost graph handle" if handle_lost else "transient connection error",
                            type(exc).__name__,
                            "cluster topology re-resolve" if reresolve else "reconnect",
                            attempt, max_retries, backoff,
                        )
                        try:
                            if reresolve:
                                await self._rebuild_graph_client_for_failover(
                                    self._conn_generation
                                )
                            else:
                                await self._ensure_connected()
                        except Exception as reconnect_exc:
                            # If FalkorDB is loading (RDB replay) during the
                            # reconnect, surface the retryable warming signal
                            # rather than a hard failure that steps the breaker.
                            if _is_loading_error(reconnect_exc):
                                from backend.common.adapters import ProviderLoading
                                raise ProviderLoading(
                                    provider_name=self._graph_name,
                                    reason="graph is starting up (loading dataset into memory)",
                                    retry_after_seconds=5,
                                ) from reconnect_exc
                            # Reconnect failed → the host is unreachable, not a
                            # transient blip. Stop retrying and surface the
                            # failure now instead of burning the remaining
                            # retries (each a fresh ~2-3s connect attempt)
                            # against a dead host.
                            #
                            # WHAT it is surfaced AS decides how far the damage
                            # spreads. The breaker is per PROVIDER, and on a
                            # cluster a provider is every shard: raising the raw
                            # error here counted one dead shard against a breaker
                            # that, once open, refuses every graph on every OTHER
                            # shard too — the healthy two thirds of the fleet
                            # stopped answering because a third was being
                            # replaced. The two branches either side of this one
                            # already report a refused cluster node as a failover
                            # for exactly that reason; a reconnect that could not
                            # reach the node is the same fact, learned one step
                            # later.
                            #
                            # Only for a CONNECTIVITY failure, though. A
                            # reconnect that fails on credentials or config is a
                            # real provider fault, the breaker is the right place
                            # for it, and dressing it as a failover would have
                            # every caller politely retrying a password.
                            #
                            # Asked of the reconnect error ITSELF, never of its
                            # cause chain: this runs inside an `except` block, so
                            # whatever the reconnect raised carries the original
                            # refused connection as its `__context__` and the
                            # chain-walking classifiers say "transient" about
                            # every one of them — including the password.
                            from backend.app.providers.falkordb_connection import (
                                is_auth_error,
                            )

                            unreachable = isinstance(
                                reconnect_exc,
                                tuple(_TRANSIENT_REDIS_EXC or ())
                                + (ConnectionError, OSError, TimeoutError),
                            ) and not is_auth_error(reconnect_exc)
                            if (
                                promoting and unreachable and not pinned
                                and not _is_sentinel_discovery_error(reconnect_exc)
                            ):
                                logger.warning(
                                    "FalkorDB %s: reconnect during retry failed "
                                    "(%s) — the node holding this graph is not "
                                    "answering and a replacement is being "
                                    "promoted; reporting a failover rather than "
                                    "counting it against the breaker.",
                                    self._graph_name, reconnect_exc,
                                )
                                raise self._failing_over(reconnect_exc) from exc
                            logger.warning(
                                "FalkorDB %s: reconnect during retry failed (%s) — "
                                "treating as unreachable, not retrying.",
                                self._graph_name, reconnect_exc,
                            )
                            raise reconnect_exc from exc
                        await asyncio.sleep(backoff)
                        continue
                    if refused or (
                        promoting and not tier_gone
                        and _is_transient_connection_error(exc)
                    ):
                        # The full failover window is spent and the node is
                        # still not there. Not a broken store: a node being
                        # replaced, so the breaker must not open on it — the
                        # rebuild waits it out, the reader retries.
                        #
                        # A RESET that outlives the whole schedule is the same
                        # fact in cluster and sentinel mode. A pod taking
                        # SIGTERM sends an RST on every established connection
                        # at once, and one provider spans two graphs — the
                        # source and its projection — which hash to two
                        # different shards: three resets from the shard being
                        # replaced opened the breaker for a provider whose
                        # other graph was on a perfectly healthy one. In
                        # STANDALONE the provider IS the single node, a host
                        # that cannot be reached is a dead provider, and the
                        # breaker is exactly the right place for it — as it is
                        # in sentinel once the tier itself has stopped
                        # answering (``tier_gone`` above keeps that case out of
                        # this branch entirely).
                        #
                        # Never from a pinned call: see the note above. The
                        # underlying error is what the caller needs to bench
                        # this node and re-run the read on the master.
                        if not pinned:
                            raise self._failing_over(exc) from exc
                    raise
        finally:
            self._inflight -= 1
            # What the idle reaper measures. ``_last_used`` in the manager is
            # a CHECKOUT stamp, and a rebuild checks out once and then works
            # for an hour, so a long run read as untouched since minute zero.
            self._last_op_at = time.monotonic()

    async def _drop_structural_caches(self) -> None:
        try:
            await self._redis.unlink(self._urn_label_key())
            cursor = 0
            while True:
                cursor, keys = await self._redis.scan(
                    cursor, match=f"{self._cache_ns}:ancestors:*", count=500)
                if keys:
                    await self._redis.unlink(*keys)
                if cursor == 0:
                    break
        except Exception:                               # noqa: BLE001 — best effort
            logger.debug("structural cache drop on %s failed", self._graph_name, exc_info=True)

    async def _graph_has_no_indexes(self) -> bool:
        """True only when the graph DEFINITELY holds no index. The ensured-indexes
        marker lives in Redis, outside the graph, and a GRAPH.DELETE takes every
        index with it — after the 2026-09-22 heal the marker claimed a set the graph
        no longer had, and every read was a full scan. Unanswerable → False, so the
        marker keeps its old meaning."""
        try:
            # Read-only and bounded: a write-flagged query would create an empty key for an
            # evicted graph, and this sits on the connect / job path. A missing key raises
            # on RO_QUERY → "unknown" → the marker keeps its old meaning.
            call = getattr(self._graph, "ro_query", None) or self._graph.query
            res = await asyncio.wait_for(
                call("CALL db.indexes() YIELD label RETURN count(label)"), timeout=2.0)
            rows = getattr(res, "result_set", None)
            return bool(rows) and rows[0][0] == 0
        except Exception:                               # noqa: BLE001 — never decides alone
            return False

    def _forget_graph_state(self) -> None:
        """Forget everything learned from a graph since dropped and written again (or
        retyped / re-parented): the handles' id tables (falkordb-py would decode every
        node with the old names), the graph-derived memos, and — in the background — the
        shared urn→label / ancestor caches. Called on a moved generation, a drifted
        catalogue, or a read that decoded rows without their anchor label."""
        for handle in (getattr(self, "_graph", None), getattr(self, "_proj_graph", None)):
            schema = getattr(handle, "schema", None)
            if schema is not None:
                schema.clear()
        self._agg_meta_cached = None
        self._regime_probe_cached = None
        self._property_names_cache = None
        self._casing_maps_cache = None
        self._property_key_count_cache = None
        self._save_indices_ensured = False
        # The board helpers' stamp: read again, and a read of it under way not kept.
        self._helpers_stamp_memo = None
        self._helpers_stamp_era = getattr(self, "_helpers_stamp_era", 0) + 1
        self._rel_types_memo = None             # the key's relationship types: read again
        # The shared content caches keyed by what moved: urn → label (a stale label
        # anchors a lookup on the OLD label and finds nothing — the node reads as
        # missing) and ancestor chains (a moved container). Shared across processes;
        # deleting twice is harmless. In the BACKGROUND, not before the user's query,
        # and with UNLINK: a DEL of a multi-million-field hash blocks Redis for everyone.
        # The label warmup's cooldown is reset so the cache refills now, not in 15 min.
        self._label_warmup_until = 0.0
        if self._redis is not None:
            task = asyncio.get_running_loop().create_task(self._drop_structural_caches())
            _LABEL_WARMUP_TASKS.add(task)
            task.add_done_callback(_LABEL_WARMUP_TASKS.discard)
        logger.info("graph %s changed elsewhere (dropped, reloaded, retyped or "
                    "re-parented) — cleared this provider's id tables, graph memos "
                    "and content caches", self._graph_name)

    async def _id_tables_drifted(self) -> bool:
        """True when the handle's id tables are no longer a prefix of its graph's
        catalogue on the server. A catalogue only grows while its graph lives, so a
        table that is not a prefix of it was loaded from a graph since dropped and
        written again. The same three procedures falkordb-py loads its tables with,
        READ-ONLY (a missing key raises, it is never created), outside _guarded_timed
        (no slot, no recursion), at most once per CATALOGUE_CHECK_INTERVAL_S and within
        READ_TIMEOUT_S. Unanswerable → False."""
        from .graph_generation import CATALOGUE_CHECK_INTERVAL_S, READ_TIMEOUT_S

        now = time.monotonic()
        if now - getattr(self, "_id_tables_checked_at", float("-inf")) < CATALOGUE_CHECK_INTERVAL_S:
            return False
        self._id_tables_checked_at = now
        graph = getattr(self, "_graph", None)
        schema = getattr(graph, "schema", None)

        async def _probe() -> bool:
            for attr, proc in (("labels", "db.labels"), ("properties", "db.propertyKeys"),
                               ("relationships", "db.relationshipTypes")):
                cached = getattr(schema, attr, None)
                if not isinstance(cached, list) or not cached:
                    continue                            # nothing decoded yet (or a test double)
                res = await graph.ro_query(f"CALL {proc}()")
                server = [r[0].decode("utf-8") if isinstance(r[0], (bytes, bytearray)) else str(r[0])
                          for r in (res.result_set or []) if r]
                if server[:len(cached)] != cached:
                    return True
            return False

        try:
            return await asyncio.wait_for(_probe(), timeout=READ_TIMEOUT_S)
        except Exception:                               # noqa: BLE001 — no verdict, no change
            return False

    async def _refresh_if_graph_rebuilt(self) -> None:
        """Forget everything this provider learned from a graph that has since been
        dropped and written again, or retyped / re-parented by a publish: the handles' id tables (falkordb-py would otherwise
        decode every node with the old names — Domain as "Schema Field") and the
        graph-derived memos (rollup meta, regime, property names, casing maps, the
        ensured-indexes latch — the drop took the indexes). At most one Redis read per
        interval; never raises. Also when the graph's catalogue on the server no longer
        starts with the handle's id tables — a drop nobody bumped for (see
        _id_tables_drifted)."""
        try:
            names = {self._graph_name}
            try:
                names.add(self._projection_graph_key())
            except Exception:                           # noqa: BLE001 — half-built provider
                pass
            rebuilt = False
            for name in names:
                if name and await self._rebuild_watch.rebuilt(name):
                    rebuilt = True
            if not rebuilt and not await self._id_tables_drifted():
                return
            self._forget_graph_state()
        except Exception:                               # noqa: BLE001 — never fails a query
            logger.debug("rebuild check skipped for %s", getattr(self, "_graph_name", "?"),
                         exc_info=True)

    @staticmethod
    def _decoded_without(rows, labels) -> bool:
        """A label-anchored MATCH (n:X) guarantees X is among n's labels. A row decoded
        carrying NONE of the anchor labels was decoded through id tables loaded from a
        graph since dropped and written again (graph_generation). A multi-label node
        cannot trip this — it always carries the label it matched on."""
        wanted = set(labels)
        for row in rows or []:
            cell = row[0] if isinstance(row, (list, tuple)) and row else row
            got = getattr(cell, "labels", None)
            if got is not None and not wanted.intersection(got):
                return True
        return False

    async def _read_decoded_fresh(self, read, stale):
        """Run ``read``; when ``stale(result)`` says rows came back decoded without their
        anchor label, forget this graph's id tables and memos and run it once more — the
        re-read reloads the tables from the server. Still stale means the graph is being
        rewritten under the read: ProviderLoading (503 + Retry-After, never cached, not a
        breaker failure). The check is against the UNION of a read's anchors, so a stale
        table that maps one anchor label onto another passes; _id_tables_drifted catches
        that within its interval."""
        result = await read()
        if not stale(result):
            return result
        logger.warning("graph %s: a label-anchored read decoded rows without their label — "
                       "this process held the id tables of a graph since dropped and "
                       "rewritten; forgetting them and reading once more", self._graph_name)
        self._forget_graph_state()
        result = await read()
        if stale(result):
            from backend.common.adapters import ProviderLoading
            raise ProviderLoading(
                provider_name=self._graph_name,
                reason="the graph's catalogue changed during the read; it is being reloaded",
                retry_after_seconds=1,
            )
        return result

    async def _guarded_timed(
        self,
        runner: Callable[[], Awaitable[Any]],
        *,
        kind: str,
        cypher: str,
        op: Optional[str],
        budget: float,
        pinned: bool = False,
    ):
        """Semaphore + guard + slow-query telemetry for every Cypher.

        ``pinned`` marks a call already addressed to ONE node the caller
        chose — a replica the read router picked. See ``_run_guarded``.

        Emits one WARNING line when DB execution OR semaphore-queue wait
        exceeds ``FALKORDB_SLOW_QUERY_MS``. The two durations are reported
        separately on purpose: ``queue_ms`` is the saturation signal (work
        waiting for a slot), ``query_ms`` attributes cost to the query
        shape. Zero overhead below the threshold beyond three monotonic
        reads; never raises from the logging path. A read shed while queued
        writes the line too, with ``query_ms=0`` and ``err=ProviderBusy``.
        """
        from ..config.resilience import FALKORDB_SLOW_QUERY_MS

        def _log_if_slow(query_ms: int, queue_ms: int, rows: Optional[int], err: Optional[str]) -> None:
            try:
                if max(query_ms, queue_ms) >= FALKORDB_SLOW_QUERY_MS:
                    logger.warning(
                        "falkordb slow %s: graph=%s op=%s query_ms=%d queue_ms=%d "
                        "budget_s=%.1f rows=%s err=%s cypher=%.80s",
                        kind, self._graph_name, op or "-", query_ms, queue_ms,
                        budget, "-" if rows is None else rows, err or "-",
                        " ".join(cypher.split()),
                    )
            except Exception:  # pragma: no cover — telemetry must not mask results
                pass

        await self._refresh_if_graph_rebuilt()
        queued_at = time.monotonic()
        read_only = kind.endswith("ro")
        # A read waits for its slot inside its own budget, and is shed as
        # busy when its share of it runs out — see _READ_QUEUE_SHARE. Writes
        # keep waiting, so workers are not pushed into park loops.
        try:
            async with asyncio.timeout(budget * _READ_QUEUE_SHARE if read_only else None):
                await self._query_semaphore.acquire()
        except TimeoutError:
            from backend.common.adapters import ProviderBusy
            waited = time.monotonic() - queued_at
            _log_if_slow(0, int(waited * 1000), None, ProviderBusy.__name__)
            raise ProviderBusy(
                provider_name=self._graph_name,
                reason=(
                    f"{op or kind}: every query slot in this process stayed "
                    f"busy for {waited:.1f}s"
                ),
                retry_after_seconds=1,
            ) from None
        try:
            started = time.monotonic()
            waited = started - queued_at
            rows: Optional[int] = None
            err: Optional[str] = None
            try:
                # ONE wall clock over the call AND its retries — see
                # _retry_wall_clock. Without it each retry drew a fresh full
                # budget from inside the retried callable. A read's wait for
                # its slot is spent from that budget.
                async with _retry_wall_clock(
                    budget - waited if read_only else budget, read_only=read_only,
                ):
                    result = await self._run_guarded(
                        runner, read_only=read_only, pinned=pinned,
                    )
                rs = getattr(result, "result_set", None)
                rows = len(rs) if rs is not None else 0
                self._note_reply_rows(rows, op or kind)
                self._note_endpoint_answered()
                return result
            except Exception as exc:
                err = type(exc).__name__
                # A pinned call is aimed at a replica the router chose; the
                # replica has its own penalty box, and the streak below is
                # evidence about the node this provider otherwise reads. A
                # deadline the queue shortened is saturation, not evidence;
                # only a read's is shortened, so a write always counts.
                if (
                    not pinned
                    and (not read_only or waited * 1000 < FALKORDB_SLOW_QUERY_MS)
                    and isinstance(exc, (asyncio.TimeoutError, TimeoutError))
                ):
                    busy = await self._own_writes_verdict()
                    if busy is not None:
                        err = type(busy).__name__
                        raise busy from exc
                    failover = self._deadline_streak_verdict(exc)
                    if failover is not None:
                        err = type(failover).__name__
                        raise failover from exc
                raise
            finally:
                _log_if_slow(
                    int((time.monotonic() - started) * 1000),
                    int((started - queued_at) * 1000), rows, err,
                )
        finally:
            self._query_semaphore.release()

    def _deadline_streak_verdict(self, exc: BaseException) -> Optional[Exception]:
        """One more deadline miss against this provider's node — and the
        failover signal once enough of them in a row say the node is wedged
        rather than the queries slow. See ``_DEADLINE_STREAK_LIMIT``."""
        endpoint = self._streak_endpoint()
        if endpoint is None:
            return None
        streak = _deadline_streaks.get(endpoint, 0) + 1
        _deadline_streaks[endpoint] = streak
        if streak < _DEADLINE_STREAK_LIMIT:
            return None
        _deadline_streaks[endpoint] = 0
        logger.warning(
            "FalkorDB %s: %d queries in a row against %s ended in their own "
            "deadline and nothing else — the node is taking connections and "
            "answering none. Reporting a failover so readers get a replica "
            "and a Retry-After instead of a full-budget hang each.",
            self._graph_name, streak, endpoint,
        )
        return self._failing_over(exc)

    async def _own_writes_verdict(self) -> Optional[Exception]:
        """The deadline miss that would end a streak (``_deadline_streak_verdict``) against a node
        the projector is writing — it holds its lease there (``projector_writing_key``) — is its
        writes holding the reads, not a wedged node: answered busy, retryable, and the streak starts
        over, rather than with a failover memo that answers every read of the graph from it for
        seconds. None for any other miss, with the lease absent or unreadable, or with
        ``FALKORDB_STREAK_IGNORE_PROJECTOR_WRITES`` off."""
        if not _STREAK_IGNORE_PROJECTOR_WRITES:
            return None
        endpoint = self._streak_endpoint()
        if endpoint is None or _deadline_streaks.get(endpoint, 0) + 1 < _DEADLINE_STREAK_LIMIT:
            return None
        if not await _projector_writing(endpoint):
            return None
        _deadline_streaks[endpoint] = 0
        logger.info("FalkorDB %s: reads against %s keep missing their deadline while the "
                    "projector writes there; answering busy, not as a failover",
                    self._graph_name, endpoint)
        from backend.common.adapters import ProviderBusy

        return ProviderBusy(
            provider_name=self._graph_name,
            reason=f"the graph store node {endpoint} is busy with a projection's writes",
            retry_after_seconds=_OWN_WRITES_RETRY_AFTER_S)

    def _note_reply_rows(self, rows: int, what: str) -> None:
        """A reply exactly as long as the server's row cap (``RESULTSET_SIZE``,
        when positive) was likely cut there: FalkorDB drops the rest with no
        error and no marker. Counted each time
        (``falkordb_replies_at_row_cap_total``, by ``op``), and logged once per
        op every ``_ROW_CAP_LOG_EVERY_S``. A statement that asked for exactly
        that many rows lands here too. Never raises."""
        if not rows:
            return
        try:
            cap = self.server_resultset_size()
            if rows != cap:
                return
            from backend.app.jobs.metrics import increment
            increment("falkordb_replies_at_row_cap_total", op=what)
            logged = getattr(self, "_row_cap_logged", None)
            if logged is None:
                logged = self._row_cap_logged = {}
            now = time.monotonic()
            if what in logged and now - logged[what] < _ROW_CAP_LOG_EVERY_S:
                return
            logged[what] = now
            logger.warning(
                "falkordb reply at the row cap: graph=%s op=%s rows=%d — the server "
                "(RESULTSET_SIZE) drops any rows past it without saying so, so this "
                "answer may be short. Logged once per op every %d min; each is counted "
                "in falkordb_replies_at_row_cap_total.",
                self._graph_name, what, rows, int(_ROW_CAP_LOG_EVERY_S // 60),
            )
        except Exception:  # pragma: no cover — telemetry must not mask results
            pass

    def _note_endpoint_answered(self) -> None:
        """A node that answered is not wedged: the streak starts over."""
        endpoint = self._streak_endpoint()
        if endpoint is not None and _deadline_streaks.get(endpoint):
            _deadline_streaks[endpoint] = 0

    def _streak_endpoint(self) -> Optional[str]:
        try:
            return self._endpoint_label()
        except Exception:                             # noqa: BLE001 — bookkeeping only
            return None

    async def _ro_query(self, cypher: str, params: dict = None, *, timeout: float = None,
                        op: Optional[str] = None):
        """Timeout-guarded read-only query on the source graph, served by an
        in-sync replica when one may answer (see the read router above)."""
        t = timeout if timeout is not None else self._READ_TIMEOUT
        return await self._read_query(
            lambda: self._graph, self._graph_name, cypher, params, t, op, kind="ro",
        )

    async def _read_query(self, graph_of, graph_key: str, cypher: str, params, t: float,
                          op: Optional[str], *, kind: str):
        # A SEARCH read (``search_reads_on_replicas``) stays off the masters
        # and inside the window. A long read holds the graph's read lock, and
        # a write that queues behind it freezes the node for as long as the
        # read has left — a master long enough to be failed over
        # (``_CLUSTER_WRITE_SHARE``). On a replica a search read gets
        # ``search_replica_ceiling_s``; when no replica can answer, the
        # master does, under ``cluster_write_ceiling_s``.
        #
        # Other reads are bounded as before: by the per-call budget their
        # caller chose, under the ASGI tier above it, under the server's own
        # TIMEOUT_MAX. get_children at 15s (wide containers legitimately
        # exceed the generic 5s default), get_stats' two full scans at 30s
        # and each rung of the aggregated ladder under its own 0.8-of-tier
        # budget were chosen on purpose; clamping those to the window's share
        # turned working canvas reads into errors.
        """One read: on a replica when the router allows it, otherwise on the
        master — and on the master once more if the replica let us down."""
        _refuse_slow_parse(cypher)
        search = _read_consistency.get() == "replica"
        replica = None
        try:
            # The master is a candidate here, not only a fallback: on one
            # replica per shard it was answering none of the reads and all of
            # the writes, with six query threads idle.
            replica = await self._replica_for(graph_key, include_master=True)
        except Exception:                                 # noqa: BLE001 — routing never fails a read
            replica = None

        def _budget(node) -> float:
            """``t`` — for a search read, never past what the node it lands
            on may spend: a replica's share of the window, or a master's."""
            if not search:
                return t
            ceiling = search_replica_ceiling_s() if node is not None else cluster_write_ceiling_s()
            return t if ceiling is None else min(t, ceiling)

        async def _call_on(node):
            graph = graph_of()
            target = self._pinned_to(graph, node) if node is not None else graph
            budget = _budget(node)
            return await asyncio.wait_for(
                target.ro_query(cypher, params=params or {}, timeout=self._db_timeout_ms(budget)),
                timeout=budget,
            )

        if replica is not None:
            try:
                result = await self._guarded_timed(
                    lambda: _call_on(replica), kind=kind, cypher=cypher, op=op,
                    budget=_budget(replica), pinned=True,
                )
                self._replica_reads += 1
                return result
            except asyncio.CancelledError:
                raise
            except Exception as exc:                      # noqa: BLE001 — the master answers
                # Only a fault the REPLICA caused earns the master a second
                # run of the same query. A store that refused the query for
                # its size, or a deadline that expired, would fail the same
                # way on the master — running it twice would put MORE load on
                # the node this routing exists to relieve, and make the read's
                # own timeout no bound at all on how long a caller waits.
                if not _replica_at_fault(exc):
                    raise
                self._penalise_replica(replica, exc)
                # The replica spent the caller's whole budget. Starting a
                # second full-length run on the master would make the read's
                # own timeout no bound at all on how long they wait — the
                # replica is benched above, so the next read goes elsewhere.
                if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
                    raise
                self._replica_fallbacks += 1
        result = await self._guarded_timed(
            lambda: _call_on(None), kind=kind, cypher=cypher, op=op, budget=_budget(None),
        )
        self._master_reads += 1
        return result

    async def _empty_key_is_genuine(self) -> bool:
        """Whether an "Invalid graph operation on empty key" really means the
        graph is empty.

        Standalone/Sentinel: yes — one endpoint serves every key, so the error
        can only mean the graph key does not exist yet.

        Cluster: verify before believing it. The SAME error comes back when a
        read lands on a node that does not hold the graph key — a stale pinned
        handle after a slot migration, or a replica promoted without its
        shard's data — and masking that as "0 nodes / 0 edges" is how a graph
        silently reads as empty on one pod while another still shows data. A
        slot-routed EXISTS through the cluster client asks the CURRENT owner:
        0 → genuinely absent (mask as empty); 1 → the graph exists and the
        empty read was a misroute (fail loud); probe error → fail loud, never
        mask on an unhealthy cluster.
        """
        if self._conn_cfg is None or self._conn_cfg.mode != "cluster":
            return True
        try:
            exists = await asyncio.wait_for(
                self._db.execute_command("EXISTS", self._graph_name),
                timeout=float(os.getenv("FALKORDB_INIT_TIMEOUT", "3")),
            )
        except Exception as probe_exc:
            logger.warning(
                "empty-key verification: EXISTS probe for %r failed (%s) — "
                "treating the empty read as UNVERIFIED and failing loud.",
                self._graph_name, probe_exc,
            )
            return False
        if int(exists or 0) == 0:
            return True
        logger.warning(
            "empty-key verification: graph %r EXISTS on the cluster but a read "
            "reported 'empty key' — the read landed on a node that does not "
            "hold the graph (stale routing or an unsynced promotee). Failing "
            "loud and rebuilding the client.", self._graph_name,
        )
        # Heal, don't just detect: the client that produced the misroute stays
        # cached otherwise (the bare ResponseError is not classified as a
        # routing error, so _run_guarded never rebuilds for it) and every
        # subsequent read keeps failing until an unrelated MOVED or a restart.
        # The rebuild re-resolves the owning node; the CURRENT read still
        # raises (fail loud), the next one uses the fresh route.
        try:
            await self._rebuild_graph_client_for_failover(self._conn_generation)
        except Exception:                            # pragma: no cover - best effort
            logger.warning(
                "empty-key verification: client rebuild after stale-route "
                "detection failed for %r.", self._graph_name, exc_info=True,
            )
        return False

    async def _is_verified_missing_graph(self, exc: BaseException) -> bool:
        """The ONLY predicate that may mask an 'empty key' error as an empty
        graph: matches the error AND (in cluster mode) verifies via EXISTS that
        the graph is genuinely absent. Every masking site calls this — a bare
        ``_is_missing_graph_error`` check silently converts a cluster misroute
        into '0 rows'."""
        return _is_missing_graph_error(exc) and await self._empty_key_is_genuine()

    async def _ro_query_tolerant(self, cypher: str, params: dict = None, *, timeout: float = None,
                                 op: Optional[str] = None):
        """Like :meth:`_ro_query`, but a missing/empty graph yields an empty
        result set instead of raising. For introspection reads where an empty
        graph is a valid 0-result state (the graph key may not exist yet).
        On a cluster the empty-key signal is verified first — see
        :meth:`_empty_key_is_genuine`."""
        try:
            return await self._ro_query(cypher, params=params, timeout=timeout, op=op)
        except Exception as exc:
            if await self._is_verified_missing_graph(exc):
                return _EmptyResult()
            raise

    async def _query(self, cypher: str, params: dict = None, *, timeout: float = None,
                     op: Optional[str] = None):
        """Timeout-guarded write query on the source graph."""
        # Clamped at the boundary, not by each caller: EVERY write through
        # this provider — the pipeline's batches, the bulk loader's, an
        # operator's raised knob — is bounded by what the cluster lets a
        # master go silent for. See ``cluster_write_ceiling_s``.
        t = clamp_write_budget(timeout if timeout is not None else self._WRITE_TIMEOUT)

        async def _call():
            return await asyncio.wait_for(
                self._graph.query(cypher, params=params or {}, timeout=self._db_timeout_ms(t)),
                timeout=t,
            )

        result = await self._guarded_timed(_call, kind="write", cypher=cypher, op=op, budget=t)
        self._note_local_write(self._graph_name)
        return result

    async def _proj_ro_query(self, cypher: str, params: dict = None, *, timeout: float = None,
                             op: Optional[str] = None):
        """Timeout-guarded read-only query on the projection graph — the
        aggregated-edge reads the canvas lives on, and the ones a replica
        relieves the master of first."""
        t = timeout if timeout is not None else self._READ_TIMEOUT
        return await self._read_query(
            lambda: self._proj, self._projection_graph_key(), cypher, params, t, op,
            kind="proj-ro",
        )

    def _projection_graph_key(self) -> str:
        """The key the projection graph is stored under — its own name in
        dedicated mode, which hashes to its own shard."""
        proj = getattr(self._proj, "name", None)
        return str(proj or self._graph_name)

    def _quiesce_p95(self) -> float:
        """p95 of the rolling write-latency window (seconds). 0 if window empty."""
        if not self._write_latency_window:
            return 0.0
        sorted_lat = sorted(self._write_latency_window)
        idx = int(0.95 * (len(sorted_lat) - 1))
        return sorted_lat[idx]

    def _check_quiesce_gate(self) -> None:
        """Raise ``ProviderBusy`` if quiesce is active. Phase 2.

        Called at the entry of every write before doing any I/O. The
        check is monotonic-time based so a clock change doesn't
        accidentally unfreeze a quiesced provider.
        """
        if self._quiesce_until_monotonic <= 0.0:
            return
        now = time.monotonic()
        remaining = self._quiesce_until_monotonic - now
        if remaining <= 0:
            # Cooldown elapsed — clear the gate. Latency window stays;
            # if the underlying issue persists, it'll re-trip on the
            # next slow write.
            self._quiesce_until_monotonic = 0.0
            self._write_latency_window.clear()
            logger.info(
                "FalkorDB %s: quiesce cooldown elapsed, accepting writes again.",
                self._graph_name,
            )
            return
        from backend.common.adapters import ProviderBusy
        raise ProviderBusy(
            provider_name=self._graph_name,
            reason=(
                f"write p95 above {self._quiesce_trigger_s:.1f}s; "
                f"quiesce cooldown {remaining:.0f}s remaining"
            ),
            retry_after_seconds=max(1, int(remaining) + 1),
        )

    def _record_write_latency(self, elapsed_s: float) -> None:
        """Append a write-latency sample and trip quiesce if p95 crossed
        the trigger threshold. Phase 2.
        """
        self._write_latency_window.append(elapsed_s)
        # Only consider tripping once we have enough samples for p95 to
        # be meaningful (avoid one-off slow first call from quiescing
        # the provider). 10 samples is a reasonable floor.
        if len(self._write_latency_window) < 10:
            return
        if self._quiesce_until_monotonic > 0.0:
            return  # already quiesced
        p95 = self._quiesce_p95()
        if p95 > self._quiesce_trigger_s:
            self._quiesce_until_monotonic = (
                time.monotonic() + self._quiesce_cooldown_s
            )
            logger.warning(
                "FalkorDB %s: write p95=%.2fs > trigger %.1fs; entering "
                "quiesce for %.0fs. New writes will raise ProviderBusy "
                "until cooldown elapses.",
                self._graph_name, p95,
                self._quiesce_trigger_s, self._quiesce_cooldown_s,
            )

    async def _proj_query(self, cypher: str, params: dict = None, *, timeout: float = None):
        """Timeout-guarded write query on the projection graph.

        Phase 2: also gated by ``_write_semaphore`` (per-graph hard cap
        on concurrent writes) and the latency-quiesce circuit. Records
        observed latency for the p95 trip decision.
        """
        # Quiesce gate — raises ``ProviderBusy`` if the provider is
        # currently in cooldown after a sustained p95 spike. Worker
        # treats this as park-and-resume (not retry).
        self._check_quiesce_gate()

        # Bounded by the cluster's failure detector, as in ``_query``.
        t = clamp_write_budget(timeout if timeout is not None else self._WRITE_TIMEOUT)

        async def _call():
            t_start = time.monotonic()
            try:
                return await asyncio.wait_for(
                    self._proj.query(
                        cypher, params=params or {},
                        timeout=self._db_timeout_ms(t),
                    ),
                    timeout=t,
                )
            except Exception as exc:
                # A write that FAILED slowly is still a slow write — that is
                # the symptom to back off from. But a refused connection
                # returns in about a millisecond, and recording those
                # near-zero samples DILUTES the p95: a burst of instant
                # failures could un-arm a quiesce a genuinely slow node had
                # just earned. Connection faults are the outage path's
                # business, not the pacing circuit's.
                if not _is_transient_connection_error(exc):
                    self._record_write_latency(time.monotonic() - t_start)
                raise
            else:
                self._record_write_latency(time.monotonic() - t_start)

        async with self._write_semaphore:
            async with self._query_semaphore:
                async with _retry_wall_clock(t, read_only=False):
                    result = await self._run_guarded(_call)
                # This process wrote: pin THIS graph's reads to the master for
                # the settle window so a caller always sees its own writes. In
                # dedicated mode the projection graph is a different key on a
                # possibly different shard, so naming it is not a formality —
                # stamping the source key instead would pin the one graph the
                # write never touched and leave the rewritten one free to be
                # served from a replica that has not applied it.
                self._note_local_write(self._projection_graph_key())
                return result

    async def _seed_from_file(self):
        """Load graph from seed JSON file if graph is empty."""
        import os as _os
        path = self._seed_file
        if not path or not _os.path.exists(path):
            logger.warning(f"Seed file not found: {path}")
            return
        try:
            with open(path, "r") as f:
                data = json.load(f)
            nodes = [GraphNode(**n) for n in data.get("nodes", [])]
            edges = [GraphEdge(**e) for e in data.get("edges", [])]
            # Limit for large files
            if len(nodes) > 50000:
                nodes = nodes[:50000]
            if len(edges) > 100000:
                edges = edges[:100000]
            await self.save_custom_graph(nodes, edges)
            logger.info(f"Seeded {len(nodes)} nodes and {len(edges)} edges from {path}")
        except Exception as e:
            logger.error(f"Seed failed: {e}")

    async def stamp_identity_urns(
        self, *, on_batch: Optional[Any] = None, source_writable: bool = False,
    ) -> int:
        """Stamp per-source CONFORMANCE properties onto every node that lacks them, so the entire
        urn-keyed write / index / read / trace stack works for an onboarded graph that keys nodes
        by e.g. ``id`` and names them under e.g. ``name`` instead of the platform's ``urn`` /
        ``displayName``.

        This is THE definitive fix. The AGGREGATED write and every read filter on the ``urn``
        PROPERTY (a ``MERGE`` cannot key on a ``coalesce`` expression), and the read stack renders
        ``displayName`` verbatim — so resolving identity only in the aggregation directory left
        in-source aggregation attaching ZERO edges, and a non-``displayName`` name rendered blank.
        Stamping both up front makes all of it work unchanged.

        * ``urn`` ← ``identity_property``  (only when it's a non-default property)
        * ``displayName`` ← ``name_property``  (piggybacks on the urn pass, or runs standalone only
          for a CUSTOM name property — a fully conforming source stays a complete no-op)

        Each stamped value records WHICH property it came from, in ``urnSource`` / ``nameSource``.
        That provenance is what makes the mapping editable rather than write-once: a fill-only pass
        can never rewrite a node it already stamped, so re-pointing a source from ``id`` to ``uuid``
        used to leave every existing node on the OLD identity forever, with no error and no way to
        tell from the graph which nodes were wrong. A node whose marker disagrees with the current
        mapping is now re-stamped from the new property.

        Safe: in-source projection only (never mutates a possibly read-only source behind a
        dedicated projection), unless the caller writes to the source itself (``source_writable``:
        version control enabled in place); a node with NO marker carried its own native ``urn`` /
        ``displayName`` and is never touched, so this can only ever overwrite values it wrote
        itself; batched by internal ID range (no property index needed); best-effort per batch.
        Idempotent — a re-run with an unchanged mapping only touches nodes added since the last
        one. Returns properties stamped.

        PACED, and admitted like every other write this product sends. For a
        non-conforming source this is a write pass over the WHOLE node ID
        space, on every run — the single heaviest thing the rebuild does — and
        it used to go out flat out, holding no slot, consulting no governor,
        in a preamble that runs before the admission controller is even
        attached. That is the shape of the incident this pipeline was rebuilt
        to prevent, still live in the one place nothing was watching. Each
        chunk now takes the per-node write slot when the job has attached a
        controller, and the gap after it is a share of the time the chunk
        itself took (``AGGREGATION_IDENTITY_STAMP_PACING_RATIO``; 0 restores
        the old flat-out timing exactly).

        ``on_batch(done, total)`` is awaited after each chunk. Nothing
        heartbeats between a job flipping to ``running`` and the pipeline's
        first checkpoint, and the stuck-job reconciler reads no progress for
        300s as a dead worker — so a caller that paces this pass MUST pass a
        heartbeat, or it risks having a healthy job reaped out from under it.
        Optional, and ``None`` keeps the behaviour every existing caller has.
        """
        ident = str(getattr(self, "_node_identity_property", None) or "urn").replace("`", "")
        name_prop = str(getattr(self, "_name_property", None) or "name").replace("`", "")
        stamp_urn = bool(ident) and ident != "urn"
        # Name-stamp piggybacks on a urn stamp, or runs standalone only for a non-default name
        # property — so a conforming (urn/displayName) source never triggers a write pass.
        stamp_name = bool(name_prop) and name_prop != "displayName" and (stamp_urn or name_prop != "name")
        if not stamp_urn and not stamp_name:
            return 0
        if getattr(self, "_projection_mode", None) == "dedicated" and not source_writable:
            return 0  # projection is separate; don't write to the (maybe read-only) source
        await self._ensure_connected()
        try:
            res = await self._ro_query("MATCH (n) RETURN max(ID(n))", op="identity.max_id")
            rows = res.result_set or []
            max_id = int(rows[0][0]) if rows and rows[0] and rows[0][0] is not None else -1
        except Exception as exc:
            logger.warning(
                "FalkorDB %s: conformance stamp skipped — max-id probe failed: %s",
                self._graph_name, exc,
            )
            return 0
        if max_id < 0:
            return 0

        set_clause, where_clause = _conformance_stamp(ident, name_prop, stamp_urn, stamp_name)

        width = 50_000
        stamped = 0
        lo = 0
        # The per-node write slot, when this job attached a controller. Reached
        # through getattr so a bare provider — onboarding, a test, a caller
        # that never set one — behaves exactly as it always has.
        slot = getattr(getattr(self, "_admission_controller", None), "write_slot", None)
        while lo <= max_id:
            hi = lo + width
            started = time.monotonic()
            try:
                async with (slot(self) if slot is not None else nullcontext()):
                    r = await self._query(
                        f"MATCH (n) WHERE ID(n) >= $lo AND ID(n) < $hi AND ({where_clause}) "
                        f"SET {set_clause}",
                        params={
                            "lo": lo, "hi": hi, "ident": ident, "nameProp": name_prop,
                        },
                        op="identity.stamp",
                    )
                stamped += int(getattr(r, "properties_set", 0) or 0)
            except Exception as exc:
                logger.warning(
                    "FalkorDB %s: conformance stamp batch [%d,%d) failed (continuing): %s",
                    self._graph_name, lo, hi, exc,
                )
            lo = hi
            if on_batch is not None:
                # Never let the caller's bookkeeping fail the stamp: this pass
                # is best-effort per batch by design, and a heartbeat that
                # raises must not be the thing that ends it.
                try:
                    await on_batch(min(lo, max_id + 1), max_id + 1)
                except Exception as exc:      # noqa: BLE001 — by contract
                    logger.debug(
                        "FalkorDB %s: conformance stamp heartbeat failed: %s",
                        self._graph_name, exc,
                    )
            pause = (time.monotonic() - started) * _IDENTITY_STAMP_PACING_RATIO
            if pause > 0:
                await asyncio.sleep(min(pause, _IDENTITY_STAMP_PAUSE_MAX_S))
        if stamped:
            logger.info(
                "FalkorDB %s: conformance stamp set %d propert(y/ies) (urn←%s, displayName←%s).",
                self._graph_name, stamped, ident if stamp_urn else "—",
                name_prop if stamp_name else "—",
            )
        return stamped

    async def stamp_identity_for(self, urns: Iterable[str], *, source_writable: bool = False) -> int:
        """The conformance stamp (:meth:`stamp_identity_urns`) for just these nodes, named by
        their identity: run before a write keyed on ``urn`` addresses them.

        A node the full stamp has not reached (added since its last run, or written by another
        tool) carries only its mapped property. A write that MERGEd it by ``urn`` created a
        duplicate beside it, and one that MATCHed it by ``urn`` silently did nothing. Stamped
        first, both land on it. One label-qualified seek on the mapped property per label;
        identities no node carries are skipped, not scanned for. Sends nothing for a source
        keyed by ``urn``, or behind a dedicated projection unless the caller writes the source
        itself (``source_writable``). Best-effort: a failure is logged and the write proceeds.
        Returns properties stamped."""
        ident = str(self._identity_property()).replace("`", "")
        if not _identity_mapped(ident):
            return 0
        if getattr(self, "_projection_mode", None) == "dedicated" and not source_writable:
            return 0
        wanted = list(dict.fromkeys(u for u in urns if u))
        if not wanted:
            return 0
        name_prop = str(getattr(self, "_name_property", None) or "name").replace("`", "")
        stamp_name = bool(name_prop) and name_prop != "displayName"
        set_clause, where_clause = _conformance_stamp(ident, name_prop, True, stamp_name)
        stamped = 0
        try:
            for label, bucket in await self._label_buckets(wanted):
                if not label:
                    continue        # under no label: no node carries these identities
                r = await self._query(
                    f"MATCH (n:{label}) WHERE n.`{ident}` IN $ids AND ({where_clause}) "
                    f"SET {set_clause}",
                    params={"ids": bucket, "ident": ident, "nameProp": name_prop},
                    op="identity.stamp_for",
                )
                stamped += int(getattr(r, "properties_set", 0) or 0)
        except Exception as exc:
            if _is_load_shed(exc):
                raise
            logger.warning("FalkorDB %s: scoped identity stamp failed (the write proceeds): %s",
                           self._graph_name, exc)
        return stamped

    async def ensure_indices(
        self, entity_type_ids: Optional[List[str]] = None, *, force: bool = False,
    ):
        """Create indices for node labels and properties.

        Skipped outright when this exact statement set is already recorded as
        applied to this graph — see the digest below. ``force=True`` re-applies
        it regardless, for a caller that has reason to believe the graph was
        rebuilt underneath the marker.

        Only *entity_type_ids* (the resolved ontology's types, or the labels a
        save is about to write) get label indexes; there are no platform
        defaults (see ``index_policy.indexed_labels``).

        The label/property policy lives in ``index_policy`` — shared with the
        alignment-analysis endpoint so its performance predictions can never
        drift from what is actually indexed here.
        """
        # ONE sweep per pod at a time, and later arrivals SKIP rather than
        # queue. The provider instance is process-cached per (provider_id,
        # graph_name), so every concurrent reader of this graph shares it —
        # and nothing else serialises them: the ontology resolve lock is
        # per-REQUEST and the shared-ontology cache has no in-flight
        # registry, so a cold window admits as many sweeps as there are
        # readers admitted to the graph (sixteen, at the default ceiling).
        #
        # Skipping is the point. The work is idempotent and someone else is
        # already doing it, so a reader that QUEUED would trade a storm for a
        # stall — on a request a person is holding open — and gain nothing.
        # A plain flag, not a lock: there is no await between the check and
        # the set, so nothing can interleave, and a lock would bind itself
        # to the first event loop that touched it.
        if self._index_sweeping:
            logger.debug(
                "ensure_indices on %s: another sweep is already running here",
                getattr(self, "_graph_name", "?"),
            )
            return
        self._index_sweeping = True
        try:
            from backend.app.providers.index_policy import INDEXED_NODE_PROPS, indexed_labels

            labels = indexed_labels(entity_type_ids)
            # Remember the ontology vocabulary the indices were built for, so
            # label-union readers (get_nodes_by_layer) can anchor on the same
            # label set the label-scoped indexes actually cover.
            self._indexed_entity_type_ids = list(entity_type_ids or [])
            # Idempotent CREATE INDEX is fine if the index already exists.
            properties = list(INDEXED_NODE_PROPS)
            # Index the source's URN-equivalent too, so the identity-urn stamp's
            # NULL-urn lookup and any direct property access are index-backed rather
            # than full label scans. No-op when the source uses the default `urn`
            # (already in INDEXED_NODE_PROPS).
            _ident = getattr(self, "_node_identity_property", None)
            if _ident and _ident != "urn" and _ident not in properties:
                properties.append(_ident)

            _init_timeout = float(os.getenv("FALKORDB_INIT_TIMEOUT", "3"))
            # Failure accounting: "already indexed" is success (idempotent DDL);
            # everything else is collected and reported in ONE warning at the end
            # so a persistently failing CREATE INDEX (unsupported server version,
            # timeouts) is visible instead of silently swallowed. Still
            # best-effort — this method never raises; queries work unindexed.
            failures: list[str] = []
            #: Set when the NODE refused, not the statement — see
            #: ``_index_ddl_deferred_reason``. The set stops there.
            deferred: Optional[str] = None

            async def _create_index(cypher: str) -> bool:
                """False when there is no point issuing the rest of the set."""
                nonlocal deferred
                try:
                    # Server-side timeout too — an abandoned DDL statement
                    # must not keep burning FalkorDB CPU after the client
                    # deadline fires.
                    await asyncio.wait_for(
                        self._graph.query(
                            cypher, timeout=self._db_timeout_ms(_init_timeout),
                        ),
                        timeout=_init_timeout,
                    )
                except Exception as exc:
                    if "already indexed" in str(exc).lower():
                        return True
                    reason = _index_ddl_deferred_reason(exc)
                    if reason:
                        deferred = reason
                        return False
                    failures.append(f"{cypher}: {type(exc).__name__}: {exc}")
                return True

            statements = [
                f"CREATE INDEX FOR (n:{label}) ON (n.{prop})"
                for label in labels for prop in properties
            ] + list(_AGGREGATED_EDGE_INDEXES)
            total = len(statements)

            # Already applied to THIS graph, for THIS exact statement set? Then
            # nothing here has anything to do. The set is a pure function of the
            # ontology's entity types and the indexed property list, so a digest of
            # it is the whole cache key — a changed ontology yields a different
            # digest and re-runs on its own.
            #
            # This ran unconditionally on every aggregation job, every skip, every
            # ontology-cache miss and every provider connect: (5 + N_types) × 5 + 6
            # statements, serially, which for a twenty-type ontology is 131 round
            # trips of write-path DDL per job — issued before the write lease is
            # taken and before the admission controller is even attached, so none of
            # the pipeline's pacing applied to any of it. Nothing ever drops a graph
            # index, so re-issuing the set can only ever be a no-op that costs a
            # parse and a lock on a graph other people are reading.
            # Building the key can itself fail on a half-built provider — this
            # method runs during onboarding, before the graph name is settled —
            # and its contract is that it never raises. No key means no memo:
            # do the work, which is the safe side of the trade.
            digest = hashlib.sha256("\n".join(statements).encode()).hexdigest()[:16]
            try:
                marker_key = f"{self._cache_ns}:indices_ensured"
                backoff_key = f"{self._cache_ns}:indices_deferred"
            except Exception:                 # noqa: BLE001 — by contract
                marker_key = backoff_key = None
            if marker_key and not force:
                try:
                    if (await self._redis.get(marker_key) == digest
                            and not await self._graph_has_no_indexes()):
                        logger.debug(
                            "ensure_indices on %s: %d statements already applied "
                            "(digest %s) — skipping",
                            getattr(self, "_graph_name", "?"), total, digest,
                        )
                        return
                except Exception:
                    pass                      # no marker ⇒ do the work
            if backoff_key and not force:
                # A refusal that was about the NODE is still about the node a
                # moment later, and this key is where every pod looks — so the
                # next reader in the window pays NOTHING, not one statement each.
                # Without it the deferral below only shortens one storm; the herd
                # behind it starts the next one.
                try:
                    if await self._redis.get(backoff_key):
                        logger.debug(
                            "ensure_indices on %s: deferred — the node refused the "
                            "set recently; not re-issuing it yet",
                            getattr(self, "_graph_name", "?"),
                        )
                        return
                except Exception:
                    pass                      # no marker ⇒ do the work

            issued = 0
            for cypher in statements:
                issued += 1
                if not await _create_index(cypher):
                    break

            if deferred:
                # NOT a failure of these statements, so it is not collected with
                # them and it does not clear the success memo: the indices may
                # well be there already. It is the node saying "not now", and the
                # honest response is to stop asking for a while.
                logger.warning(
                    "ensure_indices on %s: stopped after %d/%d statements — the node "
                    "refused: %s.%s Reads work unindexed meanwhile; not re-issuing "
                    "the set for %ds.",
                    getattr(self, "_graph_name", "?"), issued, total, deferred,
                    f" {len(failures)} earlier statement(s) also failed." if failures else "",
                    _INDEX_BACKOFF_TTL_S,
                )
                if backoff_key:
                    try:
                        await self._redis.setex(backoff_key, _INDEX_BACKOFF_TTL_S, deferred)
                    except Exception:
                        pass
                return

            if failures:
                logger.warning(
                    "ensure_indices: %d/%d index statements failed (queries still "
                    "work, unindexed). First failures: %s",
                    len(failures), total, "; ".join(failures[:3]),
                )
            else:
                logger.debug("ensure_indices: %d index statements ensured", total)
                # Marked only on a clean sweep: a partial application must be
                # retried, not remembered. The TTL is a floor under a graph that
                # was dropped and rebuilt behind our back — the indices would be
                # gone and no code path anywhere issues DROP INDEX to tell us.
                if marker_key:
                    try:
                        await self._redis.setex(marker_key, _INDEX_MARKER_TTL_S, digest)
                    except Exception:
                        pass
                if backoff_key:
                    # The node took the whole set, so whatever it was refusing for
                    # is over. Leaving the key to expire would keep a ``force``
                    # run's success from unblocking everyone else.
                    try:
                        await self._redis.delete(backoff_key)
                    except Exception:
                        pass
        finally:
            self._index_sweeping = False

    @property
    def name(self) -> str:
        return "FalkorDBProvider"

    native_query_engine = "falkordb"

    async def run_readonly_cypher(
        self, query: str, *, row_cap: int, timeout_ms: int, max_reply_bytes: int,
    ):
        """A person's own read-only Cypher, on connections of its own — see
        ``falkordb_native``. Not through ``_ro_query``: that retries, re-runs a
        failed replica read on the master, and counts slow replies toward
        failover, none of which a person's query should do."""
        from backend.app.providers.falkordb_native import run_native
        from backend.app.services.native_query.settings import get_native_query_settings

        return await run_native(
            self, query, row_cap=row_cap, timeout_ms=timeout_ms,
            max_reply_bytes=max_reply_bytes, pool_size=get_native_query_settings().concurrency,
        )

    def set_containment_edge_types(self, types: List[str], from_ontology: bool = True) -> None:
        """Called by ContextEngine after ontology resolution to inject the
        authoritative containment edge types from the resolver.

        Parameters
        ----------
        types : list
            The containment edge types. Empty list means a flat graph, no
            hierarchy: the ontology defines no containment types, or none is
            assigned and introspection alone classifies none. Either way the
            set is configured, so a read that needs it reads flat instead of
            raising ProviderConfigurationError.
        from_ontology : bool
            True if these came from a real ontology definition (assigned or
            system). False for introspection alone: an empty list then
            configures a provider nothing has configured yet, and leaves a
            configured one as it is — one instance serves every data source
            reading this graph through this provider, and one with no ontology
            must not flatten the hierarchy another one's ontology set.

        Cache invalidation is implicit: the ancestors cache key
        (``_ancestors_cache_key``) hashes the resolved type set, so a
        change to ``types`` automatically routes reads/writes to a
        different Redis namespace. No manual flush is needed; old
        namespaces are simply unreachable and lazy-evicted by Redis.
        """
        if from_ontology or types or not getattr(self, "_resolved_containment_types_set", False):
            self._resolved_containment_types: Set[str] = {t.upper() for t in types}
            self._resolved_containment_types_set = True

    def set_entity_type_levels(self, mapping: Dict[str, int]) -> None:
        """Called by ContextEngine after ontology resolution to inject the
        entity-type → hierarchy.level mapping. Used both at write time
        (populates ``n.level`` on upsert for the level index) and at read
        time (resolves levels via ``labels(n)[0]`` so trace queries work
        even when ``n.level`` hasn't been backfilled on existing nodes).

        Also computes a ``levelDigest`` over the map. AGGREGATED edges
        stamp this digest at materialization time; the cold-start probe
        compares stamped digests to the current one to decide whether
        backfill is needed. When the digest changes (ontology edited),
        we re-trigger the probe so the staleness state refreshes without
        a process restart.
        """
        from backend.app.services.ontology_levels import compute_level_digest

        self._entity_type_levels: Dict[str, int] = dict(mapping)
        new_digest = compute_level_digest(self._entity_type_levels)

        if new_digest != self._level_digest:
            self._level_digest = new_digest
            # New digest → re-probe in the background. Don't block here;
            # the probe runs against the graph and we don't want
            # ontology resolution to wait for it.
            try:
                asyncio.create_task(self._check_levels_backfilled())
            except RuntimeError:
                # No running loop (rare — usually only in synchronous
                # test paths). The probe will run on first trace.
                pass

    def _get_node_level(self, entity_type: Any) -> Optional[int]:
        """Resolve a node's hierarchy level from the cached mapping. Returns
        None when ontology hasn't been resolved or the entity type is unknown
        — backfill or read-time fallback handles those cases.
        """
        mapping = getattr(self, "_entity_type_levels", None)
        if not mapping:
            return None
        return mapping.get(str(entity_type))

    # Per-frontier-node AGGREGATED out-degree cap. When a single node has
    # more aggregated peers than this, the BFS keeps the top-N by weight
    # and emits a MegaNodeInfo so the frontend can render a "+N more"
    # chip. Override via env. Default 5000 — high enough that legitimate
    # hub Domains (lots of underlying lineage) aren't truncated.
    TRACE_DEGREE_CAP: int = int(os.getenv("TRACE_DEGREE_CAP", "5000"))

    async def _check_levels_backfilled(self) -> None:
        """Probe: are :AGGREGATED edges stamped with the CURRENT level digest?

        Sets ``self._levels_backfilled`` to ``True | False``:
          - True  → all edges carry ``r.levelDigest == self._level_digest``
                    → the level-pair fast path can be trusted.
          - False → some edges are missing the digest or carry a stale one
                    (ontology drifted) → the trace path falls back to the
                    label-scan codepath for those edges (correct, slower).

        Logs at most once per (provider lifetime, digest) pair via
        ``_levels_warning_for_digest`` — re-runs with the same digest stay
        quiet. A new digest (ontology edit) re-arms the warning.

        Traces are never refused — the legacy label-scan codepath returns
        correct results during backfill windows. Refusing would break every
        trace whenever the ontology changes.

        Best-effort: if the level map hasn't been injected yet, or the
        probe itself fails (FalkorDB not ready), we leave the flag as None
        and a later call will re-probe.
        """
        digest = self._level_digest
        if not digest:
            # No level map yet — backfilled status is undefined.
            return

        try:
            result = await asyncio.wait_for(
                self._graph.query(
                    "MATCH ()-[r:AGGREGATED]->() "
                    "WHERE r.levelDigest IS NULL OR r.levelDigest <> $digest "
                    "RETURN count(r) AS stale LIMIT 1",
                    params={"digest": digest},
                ),
                timeout=3.0,
            )
            rows = getattr(result, "result_set", None) or []
            stale = int(rows[0][0]) if rows and rows[0] else 0
            self._levels_backfilled = (stale == 0)
            if stale > 0 and self._levels_warning_for_digest != digest:
                logger.warning(
                    "trace: %d AGGREGATED edges have stale or missing "
                    "levelDigest (current=%s) — run "
                    "backfill_aggregated_levels.py to refresh stamps",
                    stale, digest[:12],
                )
                self._levels_warning_for_digest = digest
        except Exception as exc:
            logger.warning("trace: levels_backfilled check failed: %s", exc)
            # Leave None — probed again on demand if needed

    async def _resolve_root_anchor(
        self, urn: str, ctypes: List[str],
    ) -> Tuple[str, int]:
        """Walk containment UP to the absolute Root (a node with no incoming
        containment edge). Returns ``(root_urn, root_level)``.

        Used by skeleton-first trace when ``level=0``: regardless of
        starting nesting depth, we end up at the topmost reachable
        ancestor. When no level-0 ancestor exists (orphan), we return
        the highest level actually reached — caller surfaces this as
        ``meta.fallbackLevel``.

        Cycle-safe: the variable-length walk uses a node-uniqueness
        predicate so a self-referencing typedef ``CONTAINS`` edge can't
        cause runaway expansion.
        """
        if not ctypes:
            # No containment configured — focus is its own root.
            return urn, -1

        max_depth = max(len(getattr(self, "_entity_type_levels", {}) or {}), 10)
        # Find topmost containment ancestor — the deepest reachable walk
        # via incoming containment edges. We use `*1..N` (not `*0..N`)
        # because FalkorDB's planner trips on zero-length paths in the
        # filtered form. Handle the "focus is already top" case with
        # COALESCE on the outer query (anc is null → return focus).
        # The focus anchor is label-qualified via the urn→label cache
        # (urn-index seek, not an All-Node-Scan), and the containment
        # types are a pattern ALTERNATION so the walk never expands
        # non-containment edges at all (the old ALL(rel IN c …) filter
        # expanded EVERY edge type then discarded mismatches).
        focus_label = await self._get_cached_label(urn)
        ident = self._identity_property()
        f_anchor, f_pred = _ident_node(
            ident, "focus", f":{_sanitize_label(focus_label)}" if focus_label else "", "urn")
        f_where = f" WHERE {f_pred}" if f_pred else ""
        c_alt = "|".join(_sanitize_label(t) for t in ctypes if t)
        cypher = (
            f"MATCH {f_anchor}{f_where} "
            f"OPTIONAL MATCH (focus)<-[c:{c_alt}*1..{max_depth}]-(anc) "
            # length(c), not size(c): FalkorDB (v4.18) types a variable-length
            # relationship as a Path there and rejects size() whenever an
            # ancestor exists, so every root anchoring fell back.
            "WITH focus, anc, length(c) AS depth "
            "ORDER BY depth DESC LIMIT 1 "
            f"RETURN COALESCE({_ident_of(ident, 'anc')}, {_ident_of(ident, 'focus')}) AS urn, "
            "       COALESCE(anc.level, focus.level, -1) AS level"
        )
        try:
            result = await self._ro_query(
                cypher, params={"urn": urn}, timeout=1.5, op="trace.root_anchor",
            )
            rows = result.result_set or []
            if rows and rows[0]:
                root_urn = _identity_str(rows[0][0]) or urn
                lvl = rows[0][1]
                level = int(lvl) if lvl is not None else -1
                return root_urn, level
        except Exception as exc:
            logger.warning("trace: root anchor resolution failed for %s: %s", urn, exc)
        return urn, -1

    def _types_at_level(self, level: int) -> List[str]:
        """Return entity-type IDs whose ontology hierarchy.level == ``level``.

        Used by trace/expand to filter via ``labels(n)[0] IN $typesAtLevel``
        instead of ``n.level = $level`` — the label-based filter works
        immediately on every existing graph (labels are written at upsert),
        whereas ``n.level`` only works after backfill_node_levels.py runs.
        """
        mapping = getattr(self, "_entity_type_levels", None) or {}
        return [t for t, lvl in mapping.items() if lvl == level]

    async def set_projection_mode(self, mode: str) -> None:
        """Dynamically switch the projection target for aggregation operations.

        Because provider instances are cached and shared across data sources,
        projection_mode cannot be baked into the constructor.  The aggregation
        worker calls this per-job to route AGGREGATED edges to the correct
        graph (source or dedicated ``{graph_name}_proj``).

        Must be called AFTER ``_ensure_connected()`` so ``self._db`` is ready.
        """
        await self._ensure_connected()
        old = self._projection_mode
        self._projection_mode = mode
        if mode == "dedicated":
            if self._proj_graph is None:
                proj_name = f"{self._graph_name}_proj"
                if self._conn_cfg is not None and self._conn_cfg.mode == "cluster":
                    # {graph}_proj may hash to a DIFFERENT shard than {graph}, so it
                    # needs its own owning-node client — reusing self._db would send
                    # the AGGREGATED writes to the wrong node (MOVED/CROSSSLOT).
                    # Same routing _ensure_connected does when the mode is known at
                    # connect time; this path is the per-job switch.
                    from backend.app.providers.falkordb_connection import (
                        build_graph_client,
                    )
                    socket_timeout = self._graph_socket_timeout()
                    self._proj_db, self._proj_pool = await build_graph_client(
                        self._conn_cfg,
                        graph_name=proj_name,
                        pool_kwargs=self._build_pool_kwargs(socket_timeout),
                    )
                    self._proj_graph = self._proj_db.select_graph(proj_name)
                else:
                    self._proj_graph = self._db.select_graph(proj_name)
        else:
            # Switching back to in_source — clear proj_graph so _proj returns _graph
            self._proj_graph = None
        logger.info(
            "Projection mode changed %s → %s for graph %s",
            old, mode, self._graph_name,
        )

    def set_admission_controller(self, controller: Optional[Any]) -> None:
        """Inject the distributed write-admission controller for aggregation
        writes (see ``backend.app.services.aggregation.admission``). Called
        per-job by the aggregation worker; pass None to detach."""
        self._admission_controller = controller

    def set_resolved_edge_metadata(
        self,
        edge_type_metadata: Dict[str, Any],
        lineage_edge_types: List[str],
    ) -> None:
        """Called by ContextEngine after ontology resolution to inject the
        authoritative edge classification from the resolver.
        When set, get_ontology_metadata() uses this instead of
        re-deriving from env vars and hardcoded type names.
        """
        self._resolved_edge_metadata = {k.upper(): v for k, v in edge_type_metadata.items()}
        self._resolved_lineage_types: Set[str] = {t.upper() for t in lineage_edge_types}
        self._resolved_edge_metadata_set = True

    def set_source_type_aliases(
        self,
        relationship_aliases: Dict[str, List[str]],
        entity_aliases: Optional[Dict[str, List[str]]] = None,
    ) -> None:
        """Per-source vocabulary alignment (Task E): ``UPPER(declared) → [observed
        spelling(s)]`` for types the graph spells differently than the ontology
        declares. Injected by ``ContextEngine._resolve_ontology`` from live
        introspection. FalkorDB matches relationship types / labels case-SENSITIVELY,
        so a ``[:HAS]`` pattern misses a ``has`` graph; :meth:`_alias_rel_types`
        translates declared → observed at the single point a type set becomes Cypher.

        Empty maps (governed/canonical graphs, where observed == declared) make the
        translation an identity. Always call this on resolution so a stale alias set
        from a prior ontology can't leak into the next query."""
        self._source_rel_aliases: Dict[str, List[str]] = {
            str(k).upper(): [str(s) for s in v] for k, v in (relationship_aliases or {}).items()}
        self._source_entity_aliases: Dict[str, List[str]] = {
            str(k).upper(): [str(s) for s in v] for k, v in (entity_aliases or {}).items()}

    def set_node_identity(
        self,
        identity_property: Optional[str] = None,
        name_property: Optional[str] = None,
    ) -> None:
        """Per-source node-identity mapping: which physical property plays the
        role of ``urn``, and which holds the human name.

        Resolved across all four scopes by
        ``backend.app.services.node_identity`` and injected here by the
        aggregation worker (before materialization) and by ``ContextEngine``
        (before any read). Same "ALWAYS RESET" contract as
        :meth:`set_source_type_aliases`, and for the same reason: provider
        instances are cached and shared per ``(provider_id, graph_name)``, so
        omitting the call would leak the previous source's mapping into the
        next query. Passing ``None`` restores the platform defaults — that is a
        meaningful instruction, not a no-op.
        """
        from backend.app.services.node_identity import (
            DEFAULT_IDENTITY_PROPERTY, DEFAULT_NAME_PROPERTY,
        )
        self._node_identity_property = (
            str(identity_property).strip() if identity_property else ""
        ) or DEFAULT_IDENTITY_PROPERTY
        self._name_property = (
            str(name_property).strip() if name_property else ""
        ) or DEFAULT_NAME_PROPERTY

    def _alias_types(self, types, alias_attr: str):
        """Translate each declared/canonical type to the source's observed spelling(s)
        via the injected alias map; identity when there's no alias (governed graphs,
        or a type the source spells the same). A declared type can expand to MULTIPLE
        observed spellings (same-source multi-variant), so all are matched at once."""
        if not types:
            return types
        aliases = getattr(self, alias_attr, None)
        if not aliases:
            return types
        out: List[str] = []
        for t in types:
            mapped = aliases.get(str(t).upper())
            if mapped:
                out.extend(mapped)
            else:
                out.append(t)
        seen = list(dict.fromkeys(out))          # dedupe, preserve order
        return set(seen) if isinstance(types, (set, frozenset)) else seen

    def _containment_hop_bound(self) -> int:
        """Upper bound for upward containment walks. Physical depth can
        exceed the LABEL count (recursive same-label nesting, e.g.
        Folder⊃Folder…), so the bound is 2× the level-map size with a
        floor of 16, overridable for pathologically deep hierarchies via
        AGGREGATION_MAX_CONTAINMENT_HOPS. Reader walks and ancestor-chain
        computation MUST share this bound or they disagree with the
        writer about which ancestors exist."""
        override = os.getenv("AGGREGATION_MAX_CONTAINMENT_HOPS")
        if override:
            try:
                return max(1, min(64, int(override)))
            except ValueError:
                pass
        levels = getattr(self, "_entity_type_levels", None) or {}
        return max(2 * len(levels), 16)

    def _floor_case_fold(self, types, observed):
        """Universal case-fold floor: union each resolved type with every
        observed spelling that shares its case-fold, so a declared ``TO``
        still resolves to a graph's ``To``/``to`` even when the injected
        alias map is empty (a governed-but-drifted source, or introspection
        that came back empty). Monotonic — only ADDS same-casefold spellings
        the graph actually has; it never drops a type, so a mismatched cache
        can't make a query miss. Mirrors the aggregation pipeline's
        ``_fold_expand`` at the read-path choke point every consumer flows
        through (trace / top-level / containment / lineage accessors)."""
        if not types or not observed:
            return types
        by_fold: Dict[str, List[str]] = {}
        for o in observed:
            by_fold.setdefault(str(o).casefold(), []).append(str(o))
        out: List[str] = list(types)
        have = set(out)
        for t in list(out):
            for variant in by_fold.get(str(t).casefold(), []):
                if variant not in have:
                    have.add(variant)
                    out.append(variant)
        return set(out) if isinstance(types, (set, frozenset)) else out

    def _alias_rel_types(self, types):
        # Alias translation first (declared → the source's mapped spelling),
        # then a case-fold floor from the reliably-probed observed vocabulary
        # (populated by get_ontology_metadata, which has an edge-scan fallback)
        # so an empty/partial alias map can never cause a silent case miss.
        aliased = self._alias_types(types, "_source_rel_aliases")
        return self._floor_case_fold(aliased, getattr(self, "_observed_rel_types", None))

    def _alias_entity_types(self, types):
        return self._alias_types(types, "_source_entity_aliases")

    def _get_containment_edge_types(self) -> Set[str]:
        """Return the authoritative containment edge type set.

        Single source of truth: the ontology-resolved types injected by
        ContextEngine / aggregation. Empty is a valid resolved state
        (flat graph with no containment hierarchy). Anything else
        raises ``ProviderConfigurationError`` — silently defaulting in
        a multi-tenant system masks ontology-coverage bugs the
        resolution gate is meant to surface.

        The legacy ``CONTAINMENT_EDGE_TYPES`` env-var fallback was
        removed: it was an operator escape hatch from the era before
        the resolution gate, and it lets aggregation paths bypass the
        per-data-source ontology assignment. Operators that need to
        configure containment now do so by editing the ontology.
        """
        if getattr(self, "_resolved_containment_types_set", False):
            # Translate the (uppercased) canonical set to the source's observed
            # spellings so the case-SENSITIVE Cypher patterns match a differently-
            # cased graph. Identity for governed/canonical graphs.
            return self._alias_rel_types(self._resolved_containment_types)
        raise ProviderConfigurationError(
            "Containment edge types are not configured for this provider. "
            "ContextEngine / aggregation must call set_containment_edge_types() "
            "with the resolved ontology before invoking provider methods that "
            "depend on containment classification."
        )

    #: How long a stamp is held, from when its read began, without a moved generation
    #: (``_refresh_if_graph_rebuilt``, which forgets it at once): ``board_helpers.STAMP_HELD_S``,
    #: after which readers are told a doubt again (a test holds them equal). One read of one node.
    _HELPERS_STAMP_TTL_S = 10.0

    async def _helpers_stamp(self):
        """The key's board-helpers stamp (``board_helpers.STAMP_READ``), or None: read once per
        graph generation and again ``_HELPERS_STAMP_TTL_S`` after its read began, one read at a
        time. A read that fails keeps what an earlier one read in this generation (a moved
        generation forgets it, so it never outlives a doubt that was heard), else None: the reads
        it decides count live."""
        from backend.app.services.versioning.board_helpers import STAMP_READ, Stamp

        memo = getattr(self, "_helpers_stamp_memo", None)
        now = time.monotonic()
        if memo is not None and now - memo[1] < self._HELPERS_STAMP_TTL_S:
            return memo[0]
        era = getattr(self, "_helpers_stamp_era", 0)
        flight = getattr(self, "_helpers_stamp_flight", None)
        if flight is None or flight[0] != era or flight[1].done():

            async def _read():
                began = time.monotonic()
                try:
                    res = await self._ro_query(STAMP_READ, op="helpers.stamp")
                except Exception as exc:                 # noqa: BLE001 — counted live instead
                    logger.debug("board helpers' stamp on %s not read: %s", self._graph_name, exc)
                    held = getattr(self, "_helpers_stamp_memo", None)
                    return held[0] if held is not None else None
                try:
                    stamp = Stamp.of_rows(getattr(res, "result_set", None))
                except (TypeError, ValueError) as exc:  # a stamp no keeper wrote: not trusted
                    logger.warning("board helpers' stamp on %s not understood; its counts are read "
                                   "live: %s", self._graph_name, exc)
                    stamp = None
                if getattr(self, "_helpers_stamp_era", 0) == era:   # not forgotten meanwhile
                    self._helpers_stamp_memo = (stamp, began)
                return stamp

            flight = self._helpers_stamp_flight = (era, asyncio.ensure_future(_read()))
        return await asyncio.shield(flight[1])

    async def _stored_counts(self, types) -> bool:
        """Whether a read that counts children by the relationship types ``types`` (the source's
        spellings, as it matches them) takes each count from the board helpers' ``gxCc``: the
        key's stamp trusts them for these types (``board_helpers.helpers_ready``). Otherwise it
        counts them, as before: the operator's switch is off, the key has no stamp (a customer's
        key, one written by a loader, or before the keeper), the stamp is doubted or of other
        types, or it could not be read."""
        from backend.app.services.versioning.board_helpers import helpers_ready, reads_on

        types = [t for t in (types or []) if t]
        if not types or not reads_on():
            return False
        await self._refresh_if_graph_rebuilt()
        return helpers_ready(await self._helpers_stamp(), types)

    async def _roots_by_index(self) -> bool:
        """Whether the top level may seek its roots (``n.gxPc = 0``) in the stored parent count's
        index: only where the master's graph module keeps an index's zero entries when it builds
        the index again from an RDB (``falkordb_engine``). Before 4.22.3 a restart, a failover, a
        replica's full sync or a GRAPH.COPY leaves that seek finding nothing, while the counts
        themselves stay whole; a version not read counts as one that loses them. The version is
        read as the provider connects (``_seed_server_limits``) and waited for here, bounded as
        that read is: otherwise a provider's first top level would walk every node."""
        read = getattr(self, "_graph_module_read", None)
        if read is not None and not read.is_set():
            try:
                await asyncio.wait_for(read.wait(), timeout=float(os.getenv("FALKORDB_INIT_TIMEOUT", "3")))
            except asyncio.TimeoutError:
                pass                    # not read in time: an unknown version loses them
        return keeps_index_zeros(getattr(self, "_graph_module_version", None))

    async def _name_words(self) -> bool:
        """Whether a search by words reads the words the board's helpers keep of each name
        (``gxAlt``): the key's stamp trusts its helpers (``_stored_counts``, for the source's
        containment types). Otherwise it matches each word anywhere in the name."""
        try:
            types = self._get_containment_edge_types() or []
        except Exception:  # noqa: BLE001 — not configured: no helpers to trust
            return False
        return await self._stored_counts(types)

    def _note_roots_read_live(self) -> None:
        """A top level read walking each entity's parents on a key whose helpers are trusted
        (``_roots_by_index``): counted each time (``falkordb_roots_read_live_total``, by
        ``reason``: the version ``unknown``, or ``unverified``) and logged once every
        ``_ROW_CAP_LOG_EVERY_S``. Never raises."""
        try:
            from backend.app.jobs.metrics import increment

            version = getattr(self, "_graph_module_version", None)
            increment("falkordb_roots_read_live_total", reason="unknown" if version is None else "unverified")
            now = time.monotonic()
            last = getattr(self, "_roots_live_logged_at", None)
            if last is not None and now - last < _ROW_CAP_LOG_EVERY_S:
                return
            self._roots_live_logged_at = now
            logger.warning(
                "graph %s: the top level is read walking each entity's parents, not sought in the "
                "stored parent count's index: %s. Before 4.22.3 a FalkorDB index loses its zero "
                "entries when it is built again from an RDB (a restart, a failover, a replica's full "
                "sync: FalkorDB #3512), so the index would miss roots. Upgrade FalkorDB to 4.22.6. "
                "Logged once every %d min; each read is counted in falkordb_roots_read_live_total.",
                self._graph_name,
                "the master's FalkorDB version could not be read" if version is None
                else f"the master runs FalkorDB {version_name(version)}, not a version verified to keep them",
                int(_ROW_CAP_LOG_EVERY_S // 60),
            )
        except Exception:  # pragma: no cover — telemetry must not mask results
            pass

    async def _root_labels(self) -> List[str]:
        """Every label the key holds but the platform's own (``DERIVED_LABELS``), quoted: where a
        top level found by the stored parent count looks when the read names no entity types. A
        key with helpers holds no node without a label (the projector writes ``Entity`` for an
        entity with no type), and every node it holds has the count."""
        res = await self._ro_query("CALL db.labels() YIELD label RETURN label", op="toplevel.labels")
        return sorted("`" + str(r[0]).replace("`", "``") + "`" for r in (res.result_set or [])
                      if r and r[0] and not is_derived_label(str(r[0])))

    #: How long the key's relationship types are held without a moved generation
    #: (``_forget_graph_state`` forgets them at once): a loader writing a customer's key can add a
    #: spelling that no generation announces.
    _REL_TYPES_TTL_S = 10.0

    async def _lineage_spellings(self, wanted_upper: List[str]) -> Optional[List[str]]:
        """The key's own spellings of the relationship types ``wanted_upper`` names, quoted: every
        type ``db.relationshipTypes()`` lists whose upper case (the server's ``toUpper``, as a
        lineage leg's type test took it) is one of them. A leg typed with them walks only those
        relationships of each node it starts from, where testing each one's type walked them all
        (a container on a page, all its children). Read once per graph generation and again
        ``_REL_TYPES_TTL_S`` after; None when it could not be read (the leg tests types, as before),
        and empty when the key holds none (no lineage to read)."""
        memo = getattr(self, "_rel_types_memo", None)
        now = time.monotonic()
        if memo is None or now - memo[1] >= self._REL_TYPES_TTL_S:
            try:
                res = await self._ro_query(
                    "CALL db.relationshipTypes() YIELD relationshipType "
                    "RETURN relationshipType, toUpper(relationshipType)", op="schema.relTypes")
            except Exception as exc:  # noqa: BLE001 — the leg tests each relationship's type
                logger.debug("relationship types of %s not read: %s", self._graph_name, exc)
                return None
            memo = self._rel_types_memo = (
                [(str(r[0]), str(r[1])) for r in (res.result_set or []) if r and r[0] is not None], now)
        wanted = set(wanted_upper)
        return sorted("`" + name.replace("`", "``") + "`" for name, upper in memo[0] if upper in wanted)

    def _get_lineage_edge_types(self) -> Set[str]:
        """Return the authoritative lineage edge type set.

        Mirrors ``_get_containment_edge_types``. The set is populated by
        ``set_resolved_edge_metadata`` (called from
        ``ContextEngine._resolve_ontology``) from the live ontology's
        ``is_lineage`` flags. Empty is a valid resolved state (graph has
        no lineage edges); a missing set raises ``ProviderConfigurationError``
        so silent misconfiguration is impossible — search predicates that
        depend on lineage (``isOrphan``, ``degree``, ``withinHops``) must
        fail loudly if the ontology was never injected.

        No hardcoded fallback: the whole point of the ontology resolution
        gate is that lineage classification is per-data-source.
        """
        if getattr(self, "_resolved_edge_metadata_set", False):
            # Translate to the source's observed spellings (parity with the containment
            # accessor) so accessor-driven lineage rendering (e.g. deep-search) matches a
            # differently-cased graph. Classification reads the raw uppercase set directly,
            # so it is unaffected.
            return self._alias_rel_types(self._resolved_lineage_types)
        raise ProviderConfigurationError(
            "Lineage edge types are not configured for this provider. "
            "ContextEngine / aggregation must call set_resolved_edge_metadata() "
            "with the resolved ontology before invoking provider methods that "
            "depend on lineage classification (e.g. degree / isOrphan / "
            "withinHops predicates)."
        )

    def _identity_property(self) -> str:
        """The node-identity property this read runs under: the request's
        snapshot (``_snapshots_identity``) when one is pinned for this
        provider, else the injected mapping, else ``urn``."""
        snap = _identity_snapshot.get()
        if snap is not None and snap[0] == id(self):
            return snap[1]
        return getattr(self, "_node_identity_property", None) or DEFAULT_IDENTITY_PROPERTY

    def _proj_identity_property(self) -> str:
        """The identity to read on the PROJECTION graph. In-source it is the
        source graph, so the source's. A dedicated projection's copies are keyed
        by ``urn`` (they are written by it), and only the source graph's labels
        are indexed on the mapped property — an OR on it there would scan."""
        if getattr(self, "_projection_mode", None) == "dedicated":
            return DEFAULT_IDENTITY_PROPERTY
        return self._identity_property()

    def _extract_node_from_result(self, row) -> Optional[GraphNode]:
        """Extract GraphNode from a FalkorDB result row (Node or dict of properties)."""
        if not row:
            return None
        cell = row[0] if isinstance(row, (list, tuple)) else row
        ident = self._identity_property()
        name_prop = getattr(self, "_name_property", None)
        if hasattr(cell, "properties"):
            props = cell.properties or {}
            labels = getattr(cell, "labels", None) or []
            entity_type = labels[0] if labels else props.get("entityType", "unknown")
            return _node_from_props(props, entity_type, ident, name_prop)
        if isinstance(cell, dict):
            return _node_from_props(cell, None, ident, name_prop)
        return None

    # ---- URN → label cache (Redis Hash) ----

    @property
    def _cache_ns(self) -> str:
        """Namespace for ALL provider-level Redis cache keys (urn→label,
        ancestor chains, ontology/stats/regime markers, agg-membership).

        Must identify the PHYSICAL graph — (FalkorDB endpoint, graph name)
        — NOT the graph name alone. ``graph_name`` defaults to the literal
        ``"nexus_lineage"`` when unset and the DB uniqueness constraint is
        (workspace, provider, graph_name), so the SAME graph_name can name
        DIFFERENT physical graphs on different FalkorDB instances. Keying
        caches by graph_name alone let a shared ``CACHE_REDIS_URL`` leak
        URN labels / ancestor chains / regime across two tenants' graphs
        that happen to share a name — wrong labels (dropped nodes), wrong
        ancestor trees (cross-tenant rollups). host:port:graph_name keeps
        distinct instances distinct; the same instance+graph legitimately
        shares (it is literally the same physical graph). NOTE this is a
        cache prefix only — the FalkorDB graph SELECTION still uses the
        bare ``self._graph_name``.
        """
        host = getattr(self, "_host", "") or ""
        port = getattr(self, "_port", "") or ""
        return f"{host}:{port}:{self._graph_name}"

    def physical_graph_id(self) -> str:
        """Public read-only accessor for this provider's physical-graph
        identity — the same (host, port, graph_name) triple ``_cache_ns``
        uses. Exposed so callers OUTSIDE this module (the response cache's
        ``CacheScope.graph_ns`` in graph_cache.py) can namespace their own
        cache keys by physical graph without duplicating the host/port/
        graph_name plumbing here."""
        return self._cache_ns

    def _urn_label_key(self) -> str:
        return f"{self._cache_ns}:urn_labels"

    def _agg_last_materialized_key(self) -> str:
        return f"{self._cache_ns}:agg:last_materialized_at"

    def _agg_regime_key(self) -> str:
        return f"{self._cache_ns}:agg:regime"

    def _agg_members_prefix(self) -> str:
        """Prefix for the per-pair agg-membership SETs (aggregation
        bookkeeping). A method so tests can stub it, and so the physical
        namespace stays in one place."""
        return f"{self._cache_ns}:agg_members"

    async def _aggregation_run_meta(self) -> "AggRunMeta":
        """Resolved aggregation-run metadata for the read paths.

        Precedence: the operator's fine-pairs env escape hatch → the
        in-graph ``_AggMeta`` singleton (written atomically by the batch
        pipeline at run end — survives Redis loss and topology splits) →
        the legacy Redis regime marker → a graph probe for non-conforming
        rows (NULL aggKey or NULL level stamps — legacy strategies and
        pre-canonical incremental writers). Cached ~5 minutes.

        ``regime``: 'cube' = every ancestor combination stored (readers
        serve purely from storage; mixed-level derivation MUST stay off
        or every mixed weight double-counts); 'boundary' = canonical
        depth-diagonal only (depth-keyed derivation fills the rest).
        ``stamp_version`` >= 2 means every edge carries
        sourceDepth/targetDepth. ``last_materialized_at`` feeds the
        result payload + the context-engine backfill trigger, so a graph
        that HAS materialized but lost its Redis key no longer
        re-triggers materialization on every empty read."""
        cached = getattr(self, "_agg_meta_cached", None)
        now = time.monotonic()
        if cached and now - cached[1] < 300.0:
            return cached[0]
        meta: Optional[AggRunMeta] = None
        try:
            res = await self._proj_ro_query(
                "MATCH (m:_AggMeta {id: 'singleton'}) "
                "RETURN m.regime, m.stampVersion, m.maxDepth, "
                "m.lastMaterializedAt LIMIT 1",
            )
            rows = res.result_set or []
            if rows and rows[0] and rows[0][0] in ("cube", "boundary"):
                row = rows[0]
                meta = AggRunMeta(
                    str(row[0]),
                    int(row[1]) if row[1] is not None else 1,
                    int(row[2]) if row[2] is not None else None,
                    str(row[3]) if row[3] is not None else None,
                )
        except Exception as e:
            logger.debug("Aggregation _AggMeta read failed: %s", e)
        if meta is None:
            meta = await self._legacy_regime_meta()
        if os.getenv(
            "AGGREGATION_MATERIALIZE_FINE_PAIRS", "false"
        ).strip().lower() in ("1", "true", "yes", "on"):
            # Operator escape hatch forces the cube CONTRACT (mixed-level
            # derivation off) without discarding the resolved timestamp
            # or stamp version.
            #
            # The default here stays "false" even though the pipeline's
            # ``_materialize_fine_pairs_mode`` now defaults to "true", and
            # the asymmetry is deliberate: this is a READ, and every run
            # stamps the regime it actually used onto ``_AggMeta``. An unset
            # env var means "believe the stamp", which is right whichever way
            # the write default points — a graph last built under "auto" that
            # fell back to the diagonal must keep deriving mixed levels. Only
            # an EXPLICIT setting overrides the stamp.
            meta = meta._replace(regime="cube")
        self._agg_meta_cached = (meta, now)
        return meta

    async def _legacy_regime_meta(self) -> "AggRunMeta":
        """Marker fallback for graphs that predate ``_AggMeta``. Stamp
        version 1: depth stamps unknown — depth-keyed readers must not
        trust them and fall back to stored rows only.

        READ PATHS NEVER PROBE: the old non-conforming-row probe scanned
        up to every :AGGREGATED relation (measured 2.0s over 1M cells on
        the 3M graph) once per 5 minutes ON THE READ PATH. Graphs with no
        marker now resolve to regime="unknown" — readers serve stored
        cells + the exact raw mirror with ``stale=true`` and let the
        auto-materialization trigger heal the graph. The probe survives
        only in :meth:`_aggregation_storage_regime` for WRITE-hook
        dispatch (rare, and a wrong guess there risks double-counted
        increments, which staleness signalling cannot excuse)."""
        regime: Optional[str] = None
        last_at: Optional[str] = None
        try:
            if self._redis is not None:
                raw = await self._redis.get(self._agg_regime_key())
                if raw:
                    val = raw.decode() if isinstance(raw, (bytes, bytearray)) else str(raw)
                    if val == "boundary":
                        regime = "boundary"
                    elif val == "fine":
                        regime = "cube"
                raw = await self._redis.get(self._agg_last_materialized_key())
                if raw is not None:
                    last_at = raw.decode() if isinstance(raw, (bytes, bytearray)) else str(raw)
        except Exception as e:
            logger.debug("Aggregation regime marker read failed: %s", e)
        return AggRunMeta(regime or "unknown", 1, None, last_at)

    async def _probe_nonconforming_cells(self) -> Optional[bool]:
        """One LIMIT-1 scan for rows missing aggKey/level stamps. None =
        probe failed. NOT for read paths — write-hook dispatch only."""
        try:
            res = await self._proj_ro_query(
                "MATCH ()-[r:AGGREGATED]->() "
                "WHERE r.aggKey IS NULL OR r.sourceLevel IS NULL "
                "RETURN 1 LIMIT 1",
                op="agg.regime_probe",
            )
            return bool(res.result_set)
        except Exception as e:
            logger.debug("Aggregation regime probe failed: %s", e)
            return None

    async def _aggregation_storage_regime(self) -> str:
        """Legacy two-value view of ``_aggregation_run_meta``:
        ``'boundary'`` when the stored set is the canonical selection,
        ``'fine'`` when it is (or may be) a full cube.

        WRITE-HOOK consumer: on ``unknown`` (no _AggMeta, no marker) it
        still probes for non-conforming rows — a wrong regime guess here
        double-counts incremental weights, and writes are rare enough
        that the probe is acceptable off the read path. The probe result
        rides the 5-minute meta cache."""
        meta = await self._aggregation_run_meta()
        if meta.regime == "boundary":
            return "boundary"
        if meta.regime == "cube":
            return "fine"
        # unknown → probe once (cached alongside the meta for 5 min).
        cached = getattr(self, "_regime_probe_cached", None)
        now = time.monotonic()
        if cached and now - cached[1] < 300.0:
            found = cached[0]
        else:
            found = await self._probe_nonconforming_cells()
            self._regime_probe_cached = (found, now)
        if found is False:
            return "boundary"
        return "fine"

    def _agg_in_flight_key(self, ds_id: str) -> str:
        return f"materialize:in-flight:{ds_id}"

    def _urn_label_ttl(self) -> int:
        return int(os.getenv("FALKORDB_URN_LABEL_CACHE_TTL_S", "604800"))  # 7d

    async def _cache_urn_label(self, urn: str, label: str) -> None:
        """Store a single urn→label mapping."""
        try:
            key = self._urn_label_key()
            await self._redis.hset(key, urn, label)
            # TTL on EVERY write path (not only warmup): a TTL-less hash is
            # unevictable under volatile-lru, so a fleet of warmed 2M-node
            # graphs would wedge Redis at maxmemory. Refresh-on-write keeps
            # active graphs warm and lets idle ones expire.
            await self._redis.expire(key, self._urn_label_ttl())
        except Exception:
            pass  # best-effort

    async def _cache_urn_labels_bulk(self, mapping: Dict[str, str]) -> None:
        """Bulk-store urn→label mappings via pipeline."""
        if not mapping:
            return
        try:
            pipe = self._redis.pipeline(transaction=False)
            key = self._urn_label_key()
            for urn, label in mapping.items():
                pipe.hset(key, urn, label)
            pipe.expire(key, self._urn_label_ttl())  # keep the hash evictable
            await pipe.execute()
        except Exception:
            pass  # best-effort

    async def _label_clause(self, urn: str) -> str:
        """``":Label"`` for a single-node anchor whose label the urn->label cache
        holds — an index seek — else ``""``: the bare anchor, which scans."""
        label = await self._get_cached_label(urn)
        return f":{_sanitize_label(label)}" if label else ""

    async def _get_cached_label(self, urn: str) -> Optional[str]:
        """Look up the label for a URN from Redis cache.

        A miss is expensive downstream, not here: every caller that fails to
        find a label falls back to a bare ``(p)`` anchor, which on a graph
        with no label-less URN index is an All-Node-Scan — the shape this
        module's own comments price at 5-11 seconds for a children read.

        So a miss schedules the label warmup in the background. THIS read
        still takes the slow path (waiting would make the first reader pay
        twice), but every read after it finds the hash populated. Without
        this the cache only ever filled from the write side, and on a store
        that is read far more than written it stayed empty.
        """
        try:
            label = await self._redis.hget(self._urn_label_key(), urn)
        except Exception:
            return None
        if label is None:
            self._schedule_label_warmup()
        return label

    def _schedule_label_warmup(self) -> None:
        """Run the urn->label warmup once per provider, off the request path.

        Bounded three ways: once per provider instance (the flag is set
        BEFORE the task is created, so a burst of misses schedules one warm),
        a cooldown so a graph whose URNs genuinely have no labels does not
        re-scan every time, and the warmup's own per-label caps and timeouts.
        Never raises into the read that triggered it.
        """
        now = time.monotonic()
        if now < getattr(self, "_label_warmup_until", 0.0):
            return
        self._label_warmup_until = now + _LABEL_WARMUP_COOLDOWN_S
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:                         # pragma: no cover
            return

        async def _run() -> None:
            try:
                await self._warmup_urn_label_cache_for_aggregation()
            except Exception as exc:                 # noqa: BLE001 — best effort
                logger.debug(
                    "urn->label warmup on %s failed (%s); reads keep the "
                    "unlabeled anchor until the next attempt",
                    self._graph_name, exc,
                )

        task = loop.create_task(_run())
        _LABEL_WARMUP_TASKS.add(task)
        task.add_done_callback(_LABEL_WARMUP_TASKS.discard)

    async def get_node(self, urn: str) -> Optional[GraphNode]:
        await self._ensure_connected()

        # DETERMINISTIC childCount: counted live from real containment
        # edges when types are configured — never the stored property.
        try:
            _ct_types = self._get_containment_edge_types() or []
        except Exception:
            # Unconfigured provider (probes, pre-ontology warmup): degrade
            # to the bare form — childCount reports unknown, never stale.
            _ct_types = []
        ct = "|".join(_sanitize_label(t) for t in _ct_types if t)
        if ct and await self._stored_counts(_ct_types):
            count_clause = f" RETURN n, {_stored_count('n')} as childCount"
        elif ct:
            count_clause = f" OPTIONAL MATCH (n)-[:{ct}]->(child) RETURN n, count(DISTINCT child) as childCount"
        else:
            count_clause = " RETURN n"

        def _from_row(row) -> Optional[GraphNode]:
            if ct and isinstance(row, (list, tuple)) and len(row) >= 2:
                node = self._extract_node_from_result([row[0]])
                if node is not None and row[1] is not None:
                    node.child_count = int(row[1])
                    if node.properties is not None:
                        node.properties['childCount'] = int(row[1])
                return node
            return self._extract_node_from_result(row)

        # Try label-aware lookup first (index-assisted, 10-50x faster)
        ident = self._identity_property()
        label = await self._get_cached_label(urn)
        if label:
            pattern, pred = _ident_node(ident, "n", f":{_sanitize_label(label)}", "urn")
            result = await self._ro_query(
                f"MATCH {pattern}{f' WHERE {pred}' if pred else ''}{count_clause}",
                params={"urn": urn},
                op="nodes.get",
            )
            if result.result_set and len(result.result_set) > 0:
                return _from_row(result.result_set[0])

        # Fallback: label-less scan (still works, just slower)
        result = await self._ro_query(
            f"MATCH (n) WHERE {_ident_match(ident, 'n', 'urn', '=')}{count_clause}",
            params={"urn": urn},
            op="nodes.get_unlabeled",
        )
        if result.result_set and len(result.result_set) > 0:
            node = _from_row(result.result_set[0])
            # Backfill the cache for next time
            if node:
                await self._cache_urn_label(urn, str(node.entity_type))
            return node
        return None

    async def get_nodes(self, query: NodeQuery) -> List[GraphNode]:
        await self._ensure_connected()

        params: Dict[str, Any] = {}
        conditions = []

        # Label-indexed matching: use per-label MATCH with UNION for O(1) index lookup
        # instead of MATCH (n) WHERE toLower(labels(n)[0]) IN $types which scans all nodes.
        use_label_union = bool(query.entity_types) and not query.urns
        if use_label_union:
            # Align declared entity types to the graph's observed label spelling (Task E):
            # the label-union MATCH (n:Label) is case-sensitive, so a `Table` filter must
            # become `TABLE` against a TABLE graph. The non-union path below already compares
            # case-insensitively (toLower). Identity for governed graphs.
            types = list(self._alias_entity_types([str(t) for t in query.entity_types]))
            # Build per-label conditions (shared across all UNION branches)
            shared_conditions = []
        else:
            shared_conditions = None  # not used

        if not use_label_union:
            if query.entity_types:
                # Fallback for combined entity_types + urns queries
                types_lower = [t.lower() for t in [str(t) for t in query.entity_types]]
                params["entityTypesLower"] = types_lower
                conditions.append("toLower(labels(n)[0]) IN $entityTypesLower")

        ident = self._identity_property()
        n_of = _ident_of(ident, "n")
        urn_conds: Tuple[str, ...] = ()
        if query.urns:
            if len(query.urns) == 1:
                urn_conds = (_ident_match(ident, "n", "urn0", "="),)
                params["urn0"] = query.urns[0]
            else:
                params["urnList"] = query.urns
                urn_conds = (_ident_match(ident, "n", "urnList"),)
            conditions.extend(urn_conds)

        if query.tags:
            # Tags stored as JSON array string - match quoted tag in JSON
            params["tagVal"] = json.dumps(query.tags[0])
            tag_cond = "(n.tags IS NOT NULL AND n.tags CONTAINS $tagVal)"
            conditions.append(tag_cond)
            if shared_conditions is not None:
                shared_conditions.append(tag_cond)

        if query.search_query:
            params["search"] = query.search_query.lower()
            search_cond = f"(toLower(toString(n.displayName)) CONTAINS $search OR toLower(toString({n_of})) CONTAINS $search)"
            conditions.append(search_cond)
            if shared_conditions is not None:
                shared_conditions.append(search_cond)

        offset = int(query.offset or 0)
        limit = query.limit or 100
        params["skip"] = offset
        params["limit"] = limit

        # Child count: only compute when needed (skip for bulk lineage fetches)
        include_child_count = query.include_child_count

        # ── URN-anchored fetch: label-index seeks, not an All-Node-Scan ──
        # ``MATCH (n) WHERE n.urn IN $list`` was a full node scan on this
        # FalkorDB build (no label-less URN index) — measured 1.6s for 100
        # urns on a 2M-node graph, and this is the /nodes/query hydration hot
        # path. Bucket the urns by label via the warmed urn->label cache and
        # seek each label's URN index; the unresolved-label residue keeps the
        # unlabeled pattern. Other filters (entity type, tags, search) ride
        # along as WHERE conditions. Pagination/order are applied in Python
        # over the merged, bounded result (the urn set IS the bound).
        if query.urns:
            extra_conditions = [c for c in conditions if c not in urn_conds]
            containment_rel_types = ""
            stored = False
            if include_child_count:
                containment = list(self._get_containment_edge_types())
                containment_rel_types = "|".join(
                    _sanitize_label(t) for t in containment)
                stored = bool(containment_rel_types) and await self._stored_counts(containment)

            def _urn_cypher(label: str) -> str:
                anchor = f"(n:{label})" if label else "(n)"
                where = " AND ".join([_ident_match(ident, "n", "urnList"), *extra_conditions])
                base = f"MATCH {anchor} WHERE {where}"
                if include_child_count and stored:
                    return f"{base} RETURN n, {_stored_count('n')} as childCount"
                if include_child_count and containment_rel_types:
                    return (f"{base} WITH n "
                            f"OPTIONAL MATCH (n)-[:{containment_rel_types}]->(child) "
                            f"RETURN n, count(DISTINCT child) as childCount")
                if include_child_count:
                    return f"{base} RETURN n, 0 as childCount"
                return f"{base} RETURN n"

            async def _fetch_bucket(label: str, bucket: List[str]) -> list:
                try:
                    res = await self._ro_query(
                        _urn_cypher(label),
                        params={**params, "urnList": bucket},
                        timeout=self._NODES_QUERY_TIMEOUT,
                        op="nodes.query",
                    )
                    return res.result_set or []
                except asyncio.TimeoutError:
                    # A deadline miss must surface (ProviderTimeout → 504 +
                    # Retry-After), never turn into "these entities don't
                    # exist": swallowing it here rendered a canvas with a
                    # silently missing bucket of assigned entities.
                    raise
                except Exception as e:
                    if _is_load_shed(e):
                        raise   # refused, not absent: never "these don't exist"
                    if await self._is_verified_missing_graph(e):
                        return []
                    logger.warning(f"get_nodes urn bucket failed: {e}")
                    return []

            buckets = await self._label_buckets(query.urns)
            # A labelled bucket's rows must decode with that label (_read_decoded_fresh);
            # the '' residue is unanchored and not checked.
            rows_per_bucket = await self._read_decoded_fresh(
                lambda: asyncio.gather(*[_fetch_bucket(lbl, b) for lbl, b in buckets]),
                lambda per: any(lbl and self._decoded_without(rows, [lbl])
                                for (lbl, _), rows in zip(buckets, per)),
            )
            merged: List[GraphNode] = []
            for rows in rows_per_bucket:
                for row in rows:
                    if include_child_count:
                        n = self._extract_node_from_result(row[0])
                        child_count = row[1]
                    else:
                        n = self._extract_node_from_result(row)
                        child_count = None
                    if not n:
                        continue
                    if query.property_filters and not self._match_property_filters(n, query.property_filters):
                        continue
                    if query.tag_filters and not self._match_tag_filters(n, query.tag_filters):
                        continue
                    if query.name_filter and not self._match_text_filter(n.display_name, query.name_filter):
                        continue
                    if child_count is not None:
                        n.child_count = int(child_count)
                        if n.properties:
                            n.properties['childCount'] = int(child_count)
                    merged.append(n)
            # Stable displayName order (matches the SKIP/LIMIT paths), then
            # apply the requested window over the bounded urn result.
            merged.sort(key=lambda n: (n.display_name is None, n.display_name or ""))
            return merged[offset:offset + limit]

        if use_label_union:
            # Build UNION query with per-label MATCH clauses (uses FalkorDB label indices)
            where_suffix = (" WHERE " + " AND ".join(shared_conditions)) if shared_conditions else ""
            union_branches = []
            for t in types:
                safe_label = _sanitize_label(t)
                union_branches.append(f"MATCH (n:{safe_label}){where_suffix} RETURN n")
            # Wrap in subquery pattern: UNION all branches, then paginate + child count.
            # (displayName, urn, id) is a TOTAL order — even two nodes sharing a name
            # AND a urn — so tied rows can't split differently between two page
            # queries, and no row is skipped or repeated at a boundary.
            inner = " UNION ".join(union_branches)
            if include_child_count:
                containment = list(self._get_containment_edge_types())
                containment_rel_types = "|".join([_sanitize_label(t) for t in containment])
                if containment_rel_types and await self._stored_counts(containment):
                    cypher = (
                        f"CALL {{ {inner} }} "
                        f"WITH n ORDER BY n.displayName, {n_of}, id(n) SKIP $skip LIMIT $limit "
                        f"RETURN n, {_stored_count('n')} as childCount"
                    )
                elif containment_rel_types:
                    # Each child once, however many containment relationships reach it. The
                    # count's aggregation reorders the page's rows, and a caller that trims a page
                    # (get_nodes_page probes one row past it) would drop an arbitrary row instead
                    # of the last one: so the page is put back in its order on a WITH after the
                    # count (FalkorDB drops an ORDER BY on an aggregating RETURN).
                    cypher = (
                        f"CALL {{ {inner} }} "
                        f"WITH n ORDER BY n.displayName, {n_of}, id(n) SKIP $skip LIMIT $limit "
                        f"OPTIONAL MATCH (n)-[:{containment_rel_types}]->(child) "
                        f"WITH n, count(DISTINCT child) AS childCount "
                        f"ORDER BY n.displayName, {n_of}, id(n) "
                        f"RETURN n, childCount"
                    )
                else:
                    cypher = (
                        f"CALL {{ {inner} }} "
                        f"WITH n ORDER BY n.displayName, {n_of}, id(n) SKIP $skip LIMIT $limit "
                        f"RETURN n, 0 as childCount"
                    )
            else:
                cypher = (
                    f"CALL {{ {inner} }} "
                    f"WITH n ORDER BY n.displayName, {n_of}, id(n) SKIP $skip LIMIT $limit "
                    f"RETURN n"
                )
        else:
            # Original non-UNION path (URN lookups, no entity_types, etc.)
            clauses = ["MATCH (n)"]
            if conditions:
                clauses.append("WHERE " + " AND ".join(conditions))

            if include_child_count:
                containment = list(self._get_containment_edge_types())
                containment_rel_types = "|".join([_sanitize_label(t) for t in containment])
                clauses.append("WITH n SKIP $skip LIMIT $limit")
                if containment_rel_types and await self._stored_counts(containment):
                    clauses.append(f"RETURN n, {_stored_count('n')} as childCount")
                elif containment_rel_types:
                    clauses.append(f"OPTIONAL MATCH (n)-[:{containment_rel_types}]->(child)")
                    clauses.append("RETURN n, count(DISTINCT child) as childCount")
                else:
                    clauses.append("RETURN n, 0 as childCount")
            else:
                clauses.append("RETURN n SKIP $skip LIMIT $limit")

            cypher = " ".join(clauses)

        async def _read():
            try:
                return await self._ro_query(
                    cypher, params=params, timeout=self._NODES_QUERY_TIMEOUT, op="nodes.query",
                )
            except Exception as e:
                if await self._is_verified_missing_graph(e):
                    return None
                logger.warning(f"get_nodes query failed: {e}")
                raise  # connection refused / transient = surface it (breaker -> 503)

        anchors = [_sanitize_label(t) for t in types] if use_label_union else []
        result = await self._read_decoded_fresh(
            _read, lambda r: bool(anchors) and self._decoded_without(getattr(r, "result_set", None), anchors))
        if result is None:
            return []  # never-created / empty key = legitimately no data

        nodes = []
        for row in (result.result_set or []):
            if include_child_count:
                n = self._extract_node_from_result(row[0])
                child_count = row[1]
            else:
                n = self._extract_node_from_result(row)
                child_count = None
            if n:
                if query.property_filters and not self._match_property_filters(n, query.property_filters):
                    continue
                if query.tag_filters and not self._match_tag_filters(n, query.tag_filters):
                    continue
                if query.name_filter and not self._match_text_filter(n.display_name, query.name_filter):
                    continue

                # Apply dynamic child count when available
                if child_count is not None:
                    n.child_count = int(child_count)
                    if n.properties:
                        n.properties['childCount'] = int(child_count)

                nodes.append(n)
                if len(nodes) >= limit:
                    break
        return nodes

    def _stored_order_label(self, query: NodeQuery) -> Optional[str]:
        """The one label a type's page in stored order reads (``_stored_page``), or None where
        that order can't serve the query, which is then read by name: not asked for, a type the
        key holds under more than one label, a lookup by urn, a filter of any kind, or a later
        page without the cursor the one before it gave."""
        if (query.order != "stored" or not query.entity_types or query.urns or query.tags
                or query.search_query or query.property_filters or query.tag_filters
                or query.name_filter or (query.offset and not query.cursor)):
            return None
        labels = {_sanitize_label(t) for t in self._alias_entity_types([str(t) for t in query.entity_types])}
        return labels.pop() if len(labels) == 1 else None

    async def _any_node_past(self, node_id: int) -> bool:
        """Whether the store holds a node of any type past internal id ``node_id``: a seek on
        ids, which costs the same however large the store."""
        res = await self._ro_query("MATCH (n) WHERE ID(n) > $id RETURN ID(n) LIMIT 1", {"id": node_id},
                                   timeout=self._NODES_QUERY_TIMEOUT, op="nodes.end")
        return bool(res.result_set)

    async def _stored_page(self, query: NodeQuery, label: str) -> NodePage:
        """A page of one type as the store keeps it: ascending internal id, from the cursor.

        It reads a window of ids at a time and leaves no range open: FalkorDB sorts everything a
        range holds before its LIMIT, so a window costs what it spans. A window that comes back
        short has been read to its end, and the next spans four times as many ids, so a sparse
        type costs a few statements. Past ``_STORED_SPAN`` ids the page goes back with what it
        has, never empty while the type has more. The type is done once as many have been listed
        as it holds (counted without a scan, as ``count_entity_types``), or once no node of any
        type lies past the last window.

        Under edits while paging, as with offset pages by name: an entity removed behind the
        cursor leaves one at the end unlisted, and one made behind it is missed, until the list
        starts again."""
        limit = query.limit or 100
        first = query.cursor is None
        after, listed = (-1, 0) if first else _decode_stored_cursor(query.cursor)
        try:
            res = await self._ro_query(f"MATCH (n:{label}) RETURN count(n)",
                                       timeout=self._NODES_QUERY_TIMEOUT, op="nodes.count")
        except Exception as e:
            if await self._is_verified_missing_graph(e):     # a key never made holds nothing
                return NodePage(nodes=[], hasMore=False, nextOffset=listed,
                                totalCount=0 if first else None, order="stored")
            raise
        held = int(res.result_set[0][0]) if res.result_set else 0

        # Child counts as get_nodes reads them, for the page's rows only (after its LIMIT): each
        # child once, the rows put back in id order after the count (its aggregation reorders
        # them, and the page goes on from its last row's id).
        tail, counted = "", ""
        if query.include_child_count:
            containment = list(self._get_containment_edge_types())
            rels = "|".join(_sanitize_label(t) for t in containment)
            if rels and await self._stored_counts(containment):
                counted = f", {_stored_count('n')}"
            elif rels:
                tail = (f" OPTIONAL MATCH (n)-[:{rels}]->(child)"
                        " WITH n, count(DISTINCT child) AS childCount ORDER BY ID(n)")
                counted = ", childCount"
            else:
                counted = ", 0"
        cypher = (f"MATCH (n:{label}) WHERE ID(n) > $after AND ID(n) <= $upto "
                  f"WITH n ORDER BY ID(n) LIMIT $need{tail} RETURN n, ID(n){counted}")

        nodes: List[GraphNode] = []
        read, spanned, width = 0, 0, _STORED_FIRST_WINDOW
        done = listed >= held
        while not done and read < limit:
            params = {"after": after, "upto": after + width, "need": limit - read}
            res = await self._read_decoded_fresh(
                lambda q=params: self._ro_query(cypher, q, timeout=self._NODES_QUERY_TIMEOUT, op="nodes.page"),
                lambda r: self._decoded_without(getattr(r, "result_set", None), [label]))
            rows = res.result_set or []
            for row in rows:
                node = self._extract_node_from_result(row[0])
                if node is None:
                    continue
                if len(row) > 2:
                    node.child_count = int(row[2])
                    if node.properties:
                        node.properties["childCount"] = int(row[2])
                nodes.append(node)
            read += len(rows)
            if len(rows) == params["need"]:          # the window holds more than the page took
                after = int(rows[-1][1])
                continue
            after = params["upto"]                   # the window is read to its end
            spanned += width
            done = listed + read >= held or not await self._any_node_past(after)
            if not done and read and spanned >= _STORED_SPAN:
                break
            width *= 4
        listed += read
        more = not done and listed < held
        return NodePage(nodes=nodes, hasMore=more, nextOffset=listed,
                        totalCount=held if first else None, order="stored",
                        nextCursor=_encode_stored_cursor(after, listed) if more else None)

    async def get_nodes_page(self, query: NodeQuery) -> NodePage:
        """The interface's page and, on a FIRST page of entity types, how many
        nodes the whole query matches: a layer column's total. Best-effort and
        display-only, like the top-level count: None when it misses its short
        budget or the store refuses it. Later pages carry none (the client keeps the first page's); a
        first page that holds everything is its own count.

        A type's page asked for in stored order is read as the store keeps it where that order
        can serve the query (``_stored_page``); otherwise by name, and the page says which."""
        if query.order == "stored":
            await self._ensure_connected()
            label = self._stored_order_label(query)
            if label is not None:
                return await self._stored_page(query, label)
        page = await super().get_nodes_page(query)
        if query.offset or not query.entity_types or query.urns:
            return page
        if not page.has_more:
            page.total_count = len(page.nodes)
            return page
        from ..config.resilience import FALKORDB_TOP_LEVEL_COUNT_TIMEOUT_SECS as ct

        # get_nodes' label-union read without SKIP/LIMIT: the same aliased labels
        # (case-sensitive MATCH) and the same WHERE (tag, search). Keep in step.
        params: Dict[str, Any] = {}
        conditions = []
        if query.tags:
            params["tagVal"] = json.dumps(query.tags[0])
            conditions.append("(n.tags IS NOT NULL AND n.tags CONTAINS $tagVal)")
        if query.search_query:
            params["search"] = query.search_query.lower()
            conditions.append(
                "(toLower(toString(n.displayName)) CONTAINS $search OR "
                f"toLower(toString({_ident_of(self._identity_property(), 'n')})) CONTAINS $search)")
        where = (" WHERE " + " AND ".join(conditions)) if conditions else ""
        types = self._alias_entity_types([str(t) for t in query.entity_types])
        inner = " UNION ".join(f"MATCH (n:{_sanitize_label(t)}){where} RETURN n" for t in types)
        try:
            res = await self._ro_query(
                f"CALL {{ {inner} }} RETURN count(n) as total",
                params=params, timeout=ct, op="nodes.count",
            )
        except Exception as exc:  # noqa: BLE001 — display-only; the page already succeeded
            # Not only the client's TimeoutError: the store's own "Query timed out"
            # reply, a shed (ProviderBusy) or a memory refusal must not fail a page
            # that was read fine.
            logger.warning(
                f"get_nodes_page count query degraded ({type(exc).__name__}: {exc}) "
                f"(graph={self._graph_name}); returning totalCount=null"
            )
            return page
        first = res.result_set[0] if res and res.result_set else [0]
        page.total_count = int(first[0] if isinstance(first, (list, tuple)) else first)
        return page

    def _match_property_filters(self, node: GraphNode, filters: List[PropertyFilter]) -> bool:
        for f in filters:
            val = node.properties.get(f.field)
            if hasattr(node, f.field):
                val = getattr(node, f.field)
            if not self._match_operator(val, f.operator, f.value):
                return False
        return True

    def _match_operator(self, actual: Any, op: FilterOperator, target: Any) -> bool:
        if op == FilterOperator.EXISTS:
            return actual is not None
        if op == FilterOperator.NOT_EXISTS:
            return actual is None
        if actual is None:
            return False
        if op == FilterOperator.EQUALS:
            return actual == target
        if op == FilterOperator.CONTAINS:
            return str(target).lower() in str(actual).lower()
        if op == FilterOperator.STARTS_WITH:
            return str(actual).lower().startswith(str(target).lower())
        if op == FilterOperator.ENDS_WITH:
            return str(actual).lower().endswith(str(target).lower())
        try:
            if op == FilterOperator.GT:
                return actual > target
            if op == FilterOperator.LT:
                return actual < target
        except Exception:
            return False
        if op == FilterOperator.IN:
            return isinstance(target, list) and actual in target
        if op == FilterOperator.NOT_IN:
            return isinstance(target, list) and actual not in target
        return True

    def _match_tag_filters(self, node: GraphNode, filter: TagFilter) -> bool:
        node_tags = set(node.tags or [])
        target_tags = set(filter.tags)
        if filter.mode == "any":
            return not node_tags.isdisjoint(target_tags)
        if filter.mode == "all":
            return target_tags.issubset(node_tags)
        if filter.mode == "none":
            return node_tags.isdisjoint(target_tags)
        return True

    def _match_text_filter(self, text: str, filter: TextFilter) -> bool:
        t = text if filter.case_sensitive else text.lower()
        q = filter.text if filter.case_sensitive else filter.text.lower()
        if filter.operator == "equals":
            return t == q
        if filter.operator == "contains":
            return q in t
        if filter.operator == "startsWith":
            return t.startswith(q)
        if filter.operator == "endsWith":
            return t.endswith(q)
        return True

    async def search_nodes(self, query: str, limit: int = 10, offset: int = 0) -> List[GraphNode]:
        q = NodeQuery(search_query=query, limit=limit, offset=offset)
        return await self.get_nodes(q)

    @_search_reads
    @_snapshots_identity
    async def deep_search(self, query, *, deadline_ms=None):
        """Advanced server-side search. See ``backend/common/models/search.py``.

        Implementation lives in ``falkordb_deep_search.execute_deep_search``
        to keep this provider module focused. Imported lazily to avoid a
        circular dependency at module load (the deep-search module
        imports from this one's read-path helpers indirectly via
        ``_extract_node_from_result`` and friends).
        """
        from .falkordb_deep_search import execute_deep_search
        await self._ensure_connected()
        return await execute_deep_search(self, query, deadline_ms=deadline_ms)

    #: Read by ``AdvancedSearchService.search``: this provider runs the
    #: uncapped engine (``deep_search_session``).
    supports_search_sessions = True
    #: Read by ``AdvancedSearchService._members``: a view's members too many to
    #: list as roots are searched where they are kept (``SearchRunContext.members``).
    supports_member_scope = True

    @_search_reads
    @_snapshots_identity
    async def deep_search_session(self, query, *, context):
        """The uncapped engine: run this request's share of a search
        session and return its page. See ``falkordb_search/engine.py``."""
        from .falkordb_search.engine import execute_session_search
        await self._ensure_connected()
        return await execute_session_search(self, query, context=context)

    @_search_reads
    @_snapshots_identity
    async def deep_search_count(self, query, *, context, advance=True):
        """A rule's exact total, in as many requests as the scan takes.
        See ``falkordb_search/engine.py``."""
        from .falkordb_search.engine import execute_count_session
        await self._ensure_connected()
        return await execute_count_session(self, query, context=context, advance=advance)

    @_search_reads
    @_snapshots_identity
    async def deep_search_membership(self, scope, items, urns, *, context):
        """Which of ``urns`` match which rule, inside ``scope``. See
        ``falkordb_search/membership.py``."""
        from .falkordb_search.membership import evaluate_membership
        await self._ensure_connected()
        admit = context.admit

        async def run(cypher, params):
            if admit is None:
                return await self._ro_query(cypher, params=params)
            async with admit():
                return await self._ro_query(cypher, params=params)

        return await evaluate_membership(self, scope, items, urns, run=run, timeout_s=5.0,
                                         data_version=context.data_version,
                                         members=context.members)

    @_search_reads
    @_snapshots_identity
    async def deep_search_edge_membership(self, scope, items, edges, *, context):
        """Which of ``edges`` (the relationships on screen) match which Connections rule,
        inside ``scope``. See ``falkordb_search/membership.py``."""
        from .falkordb_search.membership import evaluate_edge_membership
        await self._ensure_connected()
        admit = context.admit

        async def run(cypher, params):
            if admit is None:
                return await self._ro_query(cypher, params=params)
            async with admit():
                return await self._ro_query(cypher, params=params)

        return await evaluate_edge_membership(self, scope, items, edges, run=run, timeout_s=5.0)

    @_search_reads
    @_snapshots_identity
    async def deep_search_catalog(self, scope, *, context, wait_ms, session_id=None,
                                  refresh=False, values_for=None, subject="entities"):
        """Every property in ``scope`` — of its entities, or ``subject``
        ``relationships`` of the relationships between them — exactly, in as
        many requests as the scan takes, every value kept for ``values_for``.
        See ``falkordb_search/catalog.py``."""
        from .falkordb_search.catalog import execute_catalog_session
        await self._ensure_connected()
        return await execute_catalog_session(self, scope, context=context, wait_ms=wait_ms,
                                             session_id=session_id, refresh=refresh,
                                             values_for=values_for, subject=subject)

    @_search_reads
    @_snapshots_identity
    async def deep_search_export(self, query, *, context, fmt, columns, wait_ms,
                                 session_id=None, with_path=False):
        """Every match of ``query``, written to a file, in as many requests
        as the scan takes. See ``falkordb_search/export.py``."""
        from .falkordb_search.export import execute_export_session
        await self._ensure_connected()
        return await execute_export_session(self, query, context=context, fmt=fmt,
                                            columns=columns, wait_ms=wait_ms,
                                            session_id=session_id, with_path=with_path)

    @_snapshots_identity
    async def deep_search_export_open(self, session_id, *, context):
        """A complete export of ``context``'s scope, to stream — or None."""
        from .falkordb_search.export import open_export
        return await open_export(self, session_id, scope_hash=context.scope_hash)

    @_search_reads
    @_snapshots_identity
    async def deep_search_ancestor_counts(self, session_id, urns, *, context):
        """How many of a search's matches each container holds, from the
        session's tally. See ``falkordb_search/engine.py``."""
        from .falkordb_search.engine import read_ancestor_counts
        await self._ensure_connected()
        return await read_ancestor_counts(self, session_id, urns, scope_hash=context.scope_hash)

    @_search_reads
    @_snapshots_identity
    async def deep_search_resolve_refs(self, scope, refs, *, context, confined=False,
                                       with_paths=False):
        """Which entities each name reference names, in ``scope``. See
        ``falkordb_search/refs.py``."""
        from .falkordb_search.refs import resolve_refs
        await self._ensure_connected()
        admit = context.admit

        async def run(cypher, params):
            if admit is None:
                return await self._ro_query(cypher, params=params)
            async with admit():
                return await self._ro_query(cypher, params=params)

        return await resolve_refs(self, scope, refs, run=run, data_version=context.data_version,
                                  confined=confined, with_paths=with_paths,
                                  members=context.members)

    @_snapshots_identity
    async def deep_search_explain(self, query):
        """Compile-only path. Mirrors ``deep_search`` (lazy import to
        avoid the circular load order), a search by words as this key's
        searches answer it."""
        from .falkordb_deep_search import explain_deep_search
        from .falkordb_search.engine import words_by
        await self._ensure_connected()
        return explain_deep_search(self, query, words_by=await words_by(self))

    @_search_reads
    async def deep_search_discover(self, *, sample_per_label: int = 200):
        """Schema discovery. Mirrors ``deep_search`` (lazy import)."""
        from .falkordb_deep_search import discover_native_property_keys
        await self._ensure_connected()
        return await discover_native_property_keys(
            self, sample_per_label=sample_per_label,
        )

    @_search_reads
    async def deep_search_values(self, *, key, entity_types=None, q="", limit=25):
        """A property's most common values. Mirrors ``deep_search``."""
        from .falkordb_deep_search import suggest_property_values
        await self._ensure_connected()
        return await suggest_property_values(
            self, key=key, entity_types=entity_types, q=q, limit=limit,
        )

    async def get_edges(self, query: EdgeQuery) -> List[GraphEdge]:
        await self._ensure_connected()

        offset = query.offset or 0
        limit = query.limit or 100

        # Relationship types as a PATTERN alternation (alias-mapped to this
        # graph's observed spellings), not a post-hoc `type(r) IN` filter —
        # the traversal then never visits other edge types on hub nodes.
        types: Optional[List[str]] = None
        if query.edge_types:
            raw = [t.value if hasattr(t, "value") else str(t) for t in query.edge_types]
            types = [t for t in self._alias_rel_types(raw) if t]
        rel_pattern = (
            f"[r:{'|'.join(_sanitize_label(t) for t in types)}]" if types else "[r]"
        )

        extra_conditions: List[str] = []
        extra_params: Dict[str, Any] = {}
        if query.min_confidence is not None:
            extra_params["minConf"] = query.min_confidence
            extra_conditions.append("r.confidence >= $minConf")

        is_between = bool(query.source_urns and query.target_urns)
        op = "edges.between" if is_between else "edges.query"
        timeout = self._EDGES_BETWEEN_TIMEOUT if is_between else None

        # A few PAIRS (a drawer reading one relationship, a handful of known
        # endpoints): bind BOTH ends by their URN index and expand between
        # them. Anchoring on the source alone walks its whole out-degree and
        # filters targets afterwards — a hub source read every edge it has
        # to find one.
        if is_between and offset == 0 and not query.any_urns:
            n_src = len(set(filter(None, query.source_urns)))
            n_tgt = len(set(filter(None, query.target_urns)))
            if n_src * n_tgt <= self._PAIR_BIND_MAX_PAIRS:
                paired = await self._edges_between_pairs(
                    query.source_urns, query.target_urns, rel_pattern,
                    extra_conditions, extra_params, limit, timeout, op,
                )
                if paired is not None:
                    return paired

        # URN-anchored reads (the /edges/between hydration path) run one
        # urn-index-seeked sub-query per label bucket, gathered — an
        # unlabeled `a.urn IN $list` anchor is a FULL node scan on builds
        # without a label-less URN index (measured 310ms/2M nodes, before
        # even walking edges). Bucketing keeps result sets disjoint (a node
        # has one label), so a simple merge + truncate preserves semantics
        # at offset 0. offset>0 or anyUrns fall back to the legacy single
        # query below — those shapes have no index-friendly form.
        anchor_urns = query.source_urns or query.target_urns
        ident = self._identity_property()
        a_of, b_of = _ident_of(ident, "a"), _ident_of(ident, "b")
        if anchor_urns and offset == 0 and not query.any_urns:
            anchor_on_source = bool(query.source_urns)
            conditions = list(extra_conditions)
            params: Dict[str, Any] = {**extra_params, "limit": limit}
            if anchor_on_source and query.target_urns:
                params["targetUrns"] = query.target_urns
                conditions.append(f"{b_of} IN $targetUrns")

            async def _run_bucket(label: str, bucket: List[str]) -> list:
                var = "a" if anchor_on_source else "b"
                node = f"({var}:{label})" if label else f"({var})"
                pattern = (
                    f"MATCH {node}-{rel_pattern}->(b)" if anchor_on_source
                    else f"MATCH (a)-{rel_pattern}->{node}"
                )
                where = " AND ".join([_ident_match(ident, var, "anchorUrns")] + conditions)
                try:
                    res = await self._ro_query(
                        f"{pattern} WHERE {where} "
                        f"RETURN {a_of} AS src, {b_of} AS tgt, type(r) AS relType, "
                        "properties(r) AS rprops LIMIT $limit",
                        params={**params, "anchorUrns": bucket},
                        timeout=timeout, op=op,
                    )
                    return res.result_set or []
                except asyncio.TimeoutError:
                    # Surface the deadline miss (ProviderTimeout) rather than
                    # returning a silently incomplete edge set as if complete.
                    raise
                except Exception as exc:
                    if await self._is_verified_missing_graph(exc):
                        return []
                    # Any other failure fails the whole read. Answering with
                    # the other buckets was a 200 missing a label's edges,
                    # cached for the full TTL; raised, the breaker proxy
                    # relabels a full queue as 429 and nothing is cached.
                    raise

            rows_per_bucket = await asyncio.gather(*[
                _run_bucket(label, bucket)
                for label, bucket in await self._label_buckets(list(anchor_urns))
            ])
            edges: List[GraphEdge] = []
            for rows in rows_per_bucket:
                for row in rows:
                    edge = _edge_from_cells(row[0], row[1], row[2], row[3] or {})
                    if edge is not None:
                        edges.append(edge)
                    if len(edges) >= limit:
                        break
                if len(edges) >= limit:
                    break
            return edges

        cypher = f"MATCH (a)-{rel_pattern}->(b)"
        params = dict(extra_params)
        conditions = list(extra_conditions)
        if query.source_urns:
            params["sourceUrns"] = query.source_urns
            conditions.append(_ident_match(ident, "a", "sourceUrns"))
        if query.target_urns:
            params["targetUrns"] = query.target_urns
            conditions.append(f"{b_of} IN $targetUrns")
        if query.any_urns:
            params["anyUrns"] = query.any_urns
            conditions.append(f"({a_of} IN $anyUrns OR {b_of} IN $anyUrns)")
        if conditions:
            cypher += " WHERE " + " AND ".join(conditions)
        params["skip"] = offset
        params["limit"] = limit
        cypher += f" RETURN {a_of} AS src, {b_of} AS tgt, type(r) AS relType, properties(r) AS rprops SKIP $skip LIMIT $limit"

        result = await self._ro_query(cypher, params=params, timeout=timeout, op=op)
        edges = []
        for row in (result.result_set or []):
            edge = _edge_from_cells(row[0], row[1], row[2], row[3] or {})
            if edge is not None:
                edges.append(edge)
        return edges

    #: Source × target URN pairs up to which ``get_edges`` binds both ends by index.
    _PAIR_BIND_MAX_PAIRS = 64

    async def relationships_between(self, pairs: Sequence[Tuple[str, str]]
                                    ) -> Dict[Tuple[str, str], List[Tuple[str, Dict[str, Any]]]]:
        """Every relationship stored from each (source urn, target urn) of ``pairs`` — its type
        and ``properties(r)`` — both ends seeked by their label's URN index and expanded between
        (as :meth:`_edges_between_pairs`), never a scan of either end's edges or of every edge by
        its id. A pair whose end the graph doesn't hold has none."""
        await self._ensure_connected()
        pairs = list(dict.fromkeys((s, t) for s, t in pairs if s and t))
        out: Dict[Tuple[str, str], List[Tuple[str, Dict[str, Any]]]] = {}
        if not pairs:
            return out
        label_of: Dict[str, str] = {}
        for label, bucket in await self._label_buckets([u for p in pairs for u in p]):
            for urn in bucket:
                label_of[urn] = label
        groups: Dict[Tuple[str, str], List[List[str]]] = {}
        for s, t in pairs:
            if label_of.get(s) and label_of.get(t):         # an end not in the graph: none
                groups.setdefault((label_of[s], label_of[t]), []).append([s, t])
        # Pairs a statement reads: their relationships stay inside a reply (``REPLY_ROWS_MAX``)
        # unless a pair holds over fifty.
        step = 200

        ident = self._identity_property()

        async def read(src_label: str, tgt_label: str, part: List[List[str]]) -> list:
            res = await self._ro_query(
                f"UNWIND $_pairs AS _p MATCH (a:{src_label}) WHERE {_ident_cmp(ident, 'a', '=', '_p[0]')} "
                f"MATCH (b:{tgt_label}) WHERE {_ident_cmp(ident, 'b', '=', '_p[1]')} "
                f"WITH a, b MATCH (a)-[r]->(b) RETURN {_ident_of(ident, 'a')}, {_ident_of(ident, 'b')}, "
                "type(r), properties(r)",
                params={"_pairs": part}, op="edges.between")
            return res.result_set or []

        answers = await asyncio.gather(*(read(sl, tl, part[i:i + step])
                                         for (sl, tl), part in groups.items()
                                         for i in range(0, len(part), step)))
        for rows in answers:
            for s, t, rel_type, props in rows:
                s, t = _identity_str(s), _identity_str(t)
                if s is not None and t is not None:
                    out.setdefault((s, t), []).append((str(rel_type), dict(props or {})))
        return out

    async def relationships_at(self, urns: Sequence[str], *,
                               edge_types: Optional[Sequence[str]] = None,
                               except_types: Sequence[str] = (), limit: int
                               ) -> Optional[List[GraphEdge]]:
        """Every relationship stored from or to any of ``urns``, each once — or None when there are
        more than ``limit``: of ``edge_types`` (as named; None: every type but ``except_types``),
        never a roll-up. Each urn is seeked by its label's URN index, both directions, and an urn
        the graph doesn't hold has none (as :meth:`relationships_between`): never an unlabeled scan.

        What it costs is bounded by ``limit``, never by how many relationships an entity holds:
        each direction is counted first, by a statement that stops at ``limit + 1``. Past ``limit``
        in either, there are more than ``limit`` and none is read; within it, each is read a page
        at a time."""
        await self._ensure_connected()
        if limit < 0:
            return None
        types: List[str] = []
        if edge_types is not None:
            types = [t for t in self._alias_rel_types(list(edge_types))
                     if t and not is_derived_edge_type(t)]
            if not types:
                return []
        rel = f"[r:{'|'.join(_sanitize_label(t) for t in types)}]" if types else "[r]"
        skip = sorted({str(t).upper() for t in (*DERIVED_EDGE_TYPES, *except_types)})
        where = "" if types else " AND NOT toUpper(type(r)) IN $_skip"

        ident = self._identity_property()

        def pattern(label: str, outgoing: bool) -> str:
            return (f"MATCH (a:{label})-{rel}->(b) WHERE {_ident_match(ident, 'a', '_urns')}{where}"
                    if outgoing
                    else f"MATCH (a)-{rel}->(b:{label}) WHERE {_ident_match(ident, 'b', '_urns')}{where}")

        async def held(label: str, bucket: List[str], outgoing: bool) -> int:
            # ``LIMIT`` ends the traversal there: an entity past ``limit`` costs ``limit + 1``.
            res = await self._ro_query(
                f"{pattern(label, outgoing)} WITH r LIMIT $_n RETURN count(r)",
                params={"_urns": bucket, "_skip": skip, "_n": limit + 1}, op="edges.at.count")
            got = res.result_set or []
            return int(got[0][0]) if got else 0

        async def read(label: str, bucket: List[str], outgoing: bool) -> Optional[list]:
            # A page at a time in relationship-ID order: FalkorDB cuts a reply at its
            # ``RESULTSET_SIZE`` rows without saying so. Each page walks every relationship this
            # way, at most ``limit`` of them once counted.
            page = min(limit + 1, _EDGES_AT_PAGE)
            rows: list = []
            after = -1
            while True:
                res = await self._ro_query(
                    f"{pattern(label, outgoing)} AND ID(r) > $_after WITH a, b, r ORDER BY ID(r) "
                    f"LIMIT $_page RETURN ID(r), {_ident_of(ident, 'a')}, {_ident_of(ident, 'b')}, "
                    "type(r), properties(r)",
                    params={"_urns": bucket, "_skip": skip, "_after": after, "_page": page},
                    op="edges.at")
                got = res.result_set or []
                rows += [r[1:] for r in got]
                if len(rows) > limit:
                    return None                         # more came since they were counted
                if len(got) < page:
                    return rows
                after = got[-1][0]

        ways = [(label, bucket, outgoing)
                for label, bucket in await self._label_buckets(list(urns))
                if label                                # an urn not in the graph: none
                for outgoing in (True, False)]
        counts = await asyncio.gather(*(held(*way) for way in ways))
        # Each relationship is counted once a direction (by the bucket of its end there): past
        # ``limit`` either way, there are more than ``limit``.
        for outgoing in (True, False):
            if sum(n for (_, _, o), n in zip(ways, counts) if o is outgoing) > limit:
                return None
        answers = await asyncio.gather(*(read(*way) for way, n in zip(ways, counts) if n))
        if any(rows is None for rows in answers):
            return None
        # One between two of ``urns`` (or from one to itself) is read from both ends: once.
        out: Dict[Tuple[str, str, str, str], GraphEdge] = {}
        for rows in answers:
            for s, t, rel_type, props in rows:
                props = dict(props or {})
                edge = _edge_from_cells(s, t, str(rel_type), props)
                if edge is not None:
                    out.setdefault((edge.source_urn, edge.target_urn, str(rel_type), str(props.get("id"))), edge)
        return None if len(out) > limit else list(out.values())

    async def _edges_between_pairs(
        self,
        source_urns: List[str],
        target_urns: List[str],
        rel_pattern: str,
        conditions: List[str],
        params: Dict[str, Any],
        limit: int,
        timeout: Optional[float],
        op: str,
    ) -> Optional[List[GraphEdge]]:
        """Edges from ``source_urns`` to ``target_urns``, both ends seeked by
        their label's URN index, then expanded between (an Expand Into, not a
        scan of either end's edges). The ``WITH`` binds the ends first: without
        it FalkorDB plans the three MATCH clauses as one pattern and walks every
        relationship of ``a``, about 61 ms a call from a node with 200,000
        children against 0.27 ms with it (``test_hub_lookups_live.py``). One
        sub-query per (source label, target label) bucket pair; the buckets are
        disjoint, so the rows merge as-is.

        ``None`` when an end's label is unknown: an unlabeled ``urn IN`` anchor
        is a full scan, so the caller's one-sided path is the better plan."""
        src_buckets, tgt_buckets = await asyncio.gather(
            self._label_buckets(list(source_urns)), self._label_buckets(list(target_urns)),
        )
        if not src_buckets or not tgt_buckets:
            return []
        if any(not label for label, _ in src_buckets) or any(not label for label, _ in tgt_buckets):
            return None
        where = f" WHERE {' AND '.join(conditions)}" if conditions else ""
        ident = self._identity_property()

        async def _run_pair(src_label: str, srcs: List[str], tgt_label: str, tgts: List[str]) -> list:
            try:
                res = await self._ro_query(
                    f"MATCH (a:{src_label}) WHERE {_ident_match(ident, 'a', 'sourceUrns')} "
                    f"MATCH (b:{tgt_label}) WHERE {_ident_match(ident, 'b', 'targetUrns')} "
                    f"WITH a, b MATCH (a)-{rel_pattern}->(b){where} "
                    f"RETURN {_ident_of(ident, 'a')} AS src, {_ident_of(ident, 'b')} AS tgt, type(r) AS relType, "
                    "properties(r) AS rprops LIMIT $limit",
                    params={**params, "sourceUrns": srcs, "targetUrns": tgts, "limit": limit},
                    timeout=timeout, op=op,
                )
                return res.result_set or []
            except asyncio.TimeoutError:
                raise
            except Exception as exc:
                if await self._is_verified_missing_graph(exc):
                    return []
                # As a label bucket's above: a failed pair fails the read,
                # never a 200 missing that pair's edges.
                raise

        rows_per_pair = await asyncio.gather(*[
            _run_pair(sl, srcs, tl, tgts) for sl, srcs in src_buckets for tl, tgts in tgt_buckets
        ])
        edges: List[GraphEdge] = []
        for rows in rows_per_pair:
            for row in rows:
                edge = _edge_from_cells(row[0], row[1], row[2], row[3] or {})
                if edge is not None:
                    edges.append(edge)
                if len(edges) >= limit:
                    return edges
        return edges

    async def scan_nodes(self, page_size: int = 2000) -> AsyncIterator[List[GraphNode]]:
        """Every entity node, by windows of internal ids: each window is one index seek
        (NodeByIdSeek), where offset pages would scan ever deeper. The platform's own bookkeeping
        nodes are left out."""
        await self._ensure_connected()
        top = await self._scan_top()
        for lo in range(0, top + 1, page_size):
            res = await self._ro_query(
                "MATCH (n) WHERE ID(n) >= $lo AND ID(n) < $hi RETURN n",
                params={"lo": lo, "hi": lo + page_size}, op="export.nodes")
            page = [n for n in (self._extract_node_from_result(row) for row in (res.result_set or []))
                    if n is not None and not is_derived_label(n.entity_type)]
            if page:
                yield page

    async def scan_edges(self, page_size: int = 2000) -> AsyncIterator[List[GraphEdge]]:
        """Every edge, by windows of its source node's internal ids (a seek, then its out-edges),
        paged within a window so a hub node never comes back whole. Materialised edges
        (aggregation rollups) are left out: the platform derives them again."""
        await self._ensure_connected()
        ident = self._identity_property()
        top = await self._scan_top()
        for lo in range(0, top + 1, page_size):
            skip = 0
            while True:
                res = await self._ro_query(
                    "MATCH (a)-[r]->(b) WHERE ID(a) >= $lo AND ID(a) < $hi "
                    f"RETURN {_ident_of(ident, 'a')}, {_ident_of(ident, 'b')}, type(r), properties(r) "
                    "SKIP $skip LIMIT $limit",
                    params={"lo": lo, "hi": lo + page_size, "skip": skip, "limit": page_size},
                    op="export.edges")
                rows = res.result_set or []
                # An end with no identity has nothing an import could attach the
                # edge to (``scan_nodes`` leaves such a node out too).
                page = [e for e in (_edge_from_cells(r[0], r[1], r[2], r[3] or {}) for r in rows
                                    if not is_derived_edge_type(r[2])) if e is not None]
                if page:
                    yield page
                if len(rows) < page_size:
                    break
                skip += len(rows)

    async def _scan_top(self) -> int:
        """The highest internal node id (-1 for an empty or absent graph): where a scan stops."""
        try:
            res = await self._ro_query("MATCH (n) RETURN max(ID(n))", op="export.top")
        except Exception as exc:
            if await self._is_verified_missing_graph(exc):
                return -1
            raise
        rows = res.result_set or []
        return int(rows[0][0]) if rows and rows[0][0] is not None else -1

    async def get_children(
        self,
        parent_urn: str,
        entity_types: Optional[List[str]] = None,
        edge_types: Optional[List[str]] = None,
        search_query: Optional[str] = None,
        offset: int = 0,
        limit: int = 100,
        sort_property: Optional[str] = "displayName",
        cursor: Optional[str] = None,
        sort_direction: str = "asc",
    ) -> List[GraphNode]:
        await self._ensure_connected()
        sort_direction = _validate_sort_direction(sort_direction)
        # None = caller didn't specify, use ontology/fallback; [] = explicitly no containment
        target_edge_types = set(self._alias_rel_types(edge_types)) if edge_types is not None else set(self._get_containment_edge_types())
        rel_list = list(target_edge_types)
        if not rel_list:
            # No containment types defined — hierarchy is flat, no children exist
            return []

        search_where = ""
        params: Dict[str, Any] = {"parent": parent_urn, "lim": limit, "relTypes": rel_list}
        # The source's identity, everywhere a child or the parent is matched,
        # ordered or returned: an unstamped container listed no children, and
        # an unstamped sibling's lineage came back with a null end (a 500).
        ident = self._identity_property()
        c_of, p_of = _ident_of(ident, "c"), _ident_of(ident, "p")
        c_text = c_of if not _identity_mapped(ident) else f"toString({c_of})"

        if search_query:
            search_where = f"AND (toLower(c.displayName) CONTAINS toLower($searchQuery) OR toLower({c_text}) CONTAINS toLower($searchQuery)) "
            params["searchQuery"] = search_query

        # Keyset pagination (O(log N) with FalkorDB indices vs O(N) for SKIP).
        # COMPOSITE on (displayName, urn) — displayName is not unique, and a
        # non-unique keyset drops rows at page boundaries (_encode_keyset_cursor).
        cursor_where = ""
        cmp = "<" if sort_direction == "desc" else ">"
        if cursor:
            cursor_name, cursor_urn = _decode_keyset_cursor(cursor, sort_direction)
            params["cursorName"] = cursor_name
            if cursor_urn:
                cursor_where = (
                    f"AND (c.displayName {cmp} $cursorName "
                    f"OR (c.displayName = $cursorName AND {c_of} {cmp} $cursorUrn)) "
                )
                params["cursorUrn"] = cursor_urn
            else:
                cursor_where = f"AND c.displayName {cmp} $cursorName "  # legacy cursor
        else:
            # Fallback to offset when no cursor (first page or legacy callers)
            params["skip"] = offset

        # ORDER BY must match the keyset exactly, or paging skips/repeats rows.
        order_suffix = ""
        if sort_property:
            safe_prop = _sanitize_label(sort_property)
            dir_kw = " DESC" if sort_direction == "desc" else ""
            # id(c) last: a TOTAL order even when siblings share a name and a urn.
            order_suffix = f" ORDER BY c.{safe_prop}{dir_kw}, {c_of}{dir_kw}, id(c){dir_kw}"

        # Use SKIP only when no cursor is provided (first page)
        skip_clause = "" if cursor else " SKIP $skip"
        # Each child's count: stored, or counted. DISTINCT keeps a child matched twice (two
        # containment relationships to it) one row, as the count's grouping does.
        count_tail = (f"RETURN DISTINCT c, {_stored_count('c')} as childCount"
                      if await self._stored_counts(rel_list) else
                      "OPTIONAL MATCH (c)-[rc]->(gc) WHERE type(rc) IN $relTypes "
                      "RETURN c, count(DISTINCT gc) as childCount")

        if len(rel_list) == 1:
            rel = _sanitize_label(rel_list[0])
            cypher = (
                f"MATCH (p)-[r:{rel}]->(c) "
                f"WHERE {_ident_match(ident, 'p', 'parent', '=')} {search_where}{cursor_where}"
                f"WITH c{order_suffix}{skip_clause} LIMIT $lim "
                f"{count_tail}"
            )
        else:
            cypher = (
                f"MATCH (p)-[r]->(c) "
                f"WHERE {_ident_match(ident, 'p', 'parent', '=')} AND type(r) IN $relTypes {search_where}{cursor_where}"
                f"WITH c{order_suffix}{skip_clause} LIMIT $lim "
                f"{count_tail}"
            )

        from ..config.resilience import FALKORDB_CHILDREN_QUERY_TIMEOUT_SECS
        result = await self._ro_query(cypher, params=params, timeout=FALKORDB_CHILDREN_QUERY_TIMEOUT_SECS, op="children.page")
        # Align the entity-type post-filter to the graph's observed label spelling (Task E),
        # so a declared `Table` still matches a TABLE-graph node. Identity for governed graphs.
        entity_types = self._alias_entity_types(entity_types) if entity_types else entity_types
        nodes = []
        for row in (result.result_set or []):
            # Extract node and childCount
            n = self._extract_node_from_result(row[0])
            child_count = row[1]
            if n and (not entity_types or n.entity_type in entity_types):
                # Valid dynamic child count overrides static property if present, or fills gap
                if child_count is not None:
                    n.child_count = int(child_count)
                    # Also update properties so it serializes correctly if needed (though Pydantic model uses field)
                    if n.properties:
                        n.properties['childCount'] = int(child_count)
                nodes.append(n)
        return nodes

    async def get_children_with_edges(
        self,
        parent_urn: str,
        edge_types: Optional[List[str]] = None,
        lineage_edge_types: Optional[List[str]] = None,
        search_query: Optional[str] = None,
        offset: int = 0,
        limit: int = 100,
        include_lineage_edges: bool = True,
        sort_property: Optional[str] = "displayName",
        cursor: Optional[str] = None,
        sort_direction: str = "asc",
        lineage_scope: str = "page",
    ) -> ChildrenWithEdgesResult:
        """Optimized single-roundtrip: children + containment edges + cross-child lineage edges.

        Supports cursor-based pagination for O(log N) performance at any page depth.
        When `cursor` is provided, it takes precedence over `offset`.

        ``lineage_scope`` sets the far end of the lineage leg. ``"page"`` (default)
        returns lineage among {parent} ∪ this page. ``"siblings"`` returns lineage
        between this page and {parent} ∪ EVERY child of the parent, loaded or not —
        so a client paging a large container gets its cross-page sibling edges at
        a cost proportional to the page, instead of re-sending every loaded sibling.
        """
        await self._ensure_connected()
        sort_direction = _validate_sort_direction(sort_direction)
        siblings_scope = lineage_scope == "siblings"

        # --- Step 1: Fetch children with containment edges (returns edge r) ---
        target_edge_types = set(self._alias_rel_types(edge_types)) if edge_types is not None else set(self._get_containment_edge_types())
        lineage_edge_types = self._alias_rel_types(lineage_edge_types) if lineage_edge_types else lineage_edge_types
        rel_list = list(target_edge_types)
        if not rel_list:
            # No containment types — return empty result
            return ChildrenWithEdgesResult(
                children=[], containmentEdges=[], lineageEdges=[],
                totalChildren=0, hasMore=False, nextOffset=offset,
            )

        search_where = ""
        params: Dict[str, Any] = {"parent": parent_urn, "lim": limit, "relTypes": rel_list}
        # The source's identity, everywhere a child or the parent is matched,
        # ordered or returned: an unstamped container listed no children, and
        # an unstamped sibling's lineage came back with a null end (a 500).
        ident = self._identity_property()
        c_of, p_of = _ident_of(ident, "c"), _ident_of(ident, "p")
        c_text = c_of if not _identity_mapped(ident) else f"toString({c_of})"

        if search_query:
            search_where = f"AND (toLower(c.displayName) CONTAINS toLower($searchQuery) OR toLower({c_text}) CONTAINS toLower($searchQuery)) "
            params["searchQuery"] = search_query

        # Keyset pagination, O(log N) vs SKIP's O(N). The keyset is COMPOSITE
        # (displayName, urn): displayName alone is not unique, and a non-unique
        # keyset silently drops every row sharing the boundary row's name — see
        # _encode_keyset_cursor.
        cursor_where = ""
        cmp = "<" if sort_direction == "desc" else ">"
        if cursor:
            cursor_name, cursor_urn = _decode_keyset_cursor(cursor, sort_direction)
            params["cursorName"] = cursor_name
            if cursor_urn:
                cursor_where = (
                    f"AND (c.displayName {cmp} $cursorName "
                    f"OR (c.displayName = $cursorName AND {c_of} {cmp} $cursorUrn)) "
                )
                params["cursorUrn"] = cursor_urn
            else:
                # Legacy cursor minted before the tiebreaker existed.
                cursor_where = f"AND c.displayName {cmp} $cursorName "
        else:
            params["skip"] = offset

        # ORDER BY must match the keyset exactly, or paging skips/repeats rows.
        order_suffix = ""
        if sort_property:
            safe_prop = _sanitize_label(sort_property)
            dir_kw = " DESC" if sort_direction == "desc" else ""
            # id(c) last: a TOTAL order even when siblings share a name and a urn.
            order_suffix = f" ORDER BY c.{safe_prop}{dir_kw}, {c_of}{dir_kw}, id(c){dir_kw}"

        skip_clause = "" if cursor else " SKIP $skip"

        # Query returns child node, containment edge properties, and grandchild count.
        # Anchors + relationships are index-friendly (root cause of the 5-11s
        # children reads on multi-million-node graphs):
        #  * the parent match is label-qualified via the urn→label cache so it
        #    is a URN-index seek, not an All-Node-Scan (this build has no
        #    label-less URN index — unlabeled residue keeps the old pattern);
        #  * relationship types are pattern alternations ([r:HAS|PART_OF]),
        #    not post-hoc `type(r) IN` filters, so the traversal never visits
        #    edges of other types on hub nodes (both r and the grandchild rc).
        rel_alt = "|".join(_sanitize_label(t) for t in rel_list)
        parent_label = await self._get_cached_label(parent_urn)
        p_anchor = f"(p:{_sanitize_label(parent_label)})" if parent_label else "(p)"
        # Each child's count: stored, or counted. DISTINCT keeps rows the count's grouping would
        # merge (the same child by equal relationships) one row.
        count_head = (f"RETURN DISTINCT c, {_stored_count('c')} as childCount"
                      if await self._stored_counts(rel_list) else
                      f"OPTIONAL MATCH (c)-[rc:{rel_alt}]->(gc) RETURN c, count(DISTINCT gc) as childCount")
        cypher = (
            f"MATCH {p_anchor}-[r:{rel_alt}]->(c) "
            f"WHERE {_ident_match(ident, 'p', 'parent', '=')} {search_where}{cursor_where}"
            f"WITH p, r, c{order_suffix}{skip_clause} LIMIT $lim "
            f"{count_head}, {p_of} as parentUrn, type(r) as relType, properties(r) as rprops"
        )

        from ..config.resilience import FALKORDB_CHILDREN_QUERY_TIMEOUT_SECS
        # One row past the page: whether there IS more is then a fact, not a guess. "A full
        # page means more" invented a child whenever the count was a multiple of the page
        # size — a "Load 1 more" that loaded nothing.
        params["lim"] = limit + 1
        # A big container's page from its set on the cache, where one lists it as this read would
        # (falkordb_children_sets): the same rows, without sorting every child first.
        rows = None
        if (sort_property == "displayName" and sort_direction == "asc" and not search_query
                and not _identity_mapped(ident) and parent_label):
            rows = await self._children_from_set(
                parent_urn, parent_label, rel_list, rel_alt, offset=offset, limit=limit,
                cursor=(params["cursorName"], params.get("cursorUrn")) if cursor else None)
        if rows is None:
            result = await self._ro_query(cypher, params=params, timeout=FALKORDB_CHILDREN_QUERY_TIMEOUT_SECS, op="children.page")
            rows = result.result_set or []
        children, containment_edges, has_more, rows_read = self._children_page(
            rows, limit, sort_property, sort_direction)
        child_urns = [c.urn for c in children]
        total = offset + len(children) + (1 if has_more else 0)

        # --- Step 2: Fetch cross-child lineage edges ---
        # Page scope: the current page's child URNs + parent, NOT cumulative URNs —
        # O(pageSize²) instead of O(totalLoaded²). Siblings scope widens only the
        # FAR end (to every child of the parent); the near end stays this page, so
        # it is still bounded by the page and its degree. A one-child page matters
        # there: its edges to earlier siblings arrive with it.
        lineage_edges_list: List[GraphEdge] = []
        # A lineage query that fails leaves the page's children right and its
        # lineage short: say so (degraded_detail), so the response cache keeps
        # it for seconds instead of serving it to everyone for an hour.
        lineage_failures: List[str] = []
        if include_lineage_edges and len(child_urns) >= (1 if siblings_scope else 2):
            page_urns = [parent_urn] + child_urns
            exclude_types = list(target_edge_types) + ["AGGREGATED"]

            # Prefer a TYPED alternation: explicit lineage types from the
            # caller, else the resolved ontology's lineage set. The untyped
            # NOT-filter form survives only for graphs with no resolved
            # lineage vocabulary (pre-ontology) — there is nothing to type on.
            effective_lineage = lineage_edge_types or [
                t for t in self._get_lineage_edge_types() if t
            ]
            lineage_params: Dict[str, Any] = {"pageUrns": page_urns}
            spellings: Optional[List[str]] = None
            if effective_lineage:
                # Case-INSENSITIVE match. A rebuild reseeds edges with the type spelling stored in
                # the Postgres payload, and the reader's ontology→observed alias map can be stale
                # (a projection rebuild does NOT invalidate resolved_ontology_cache), so a
                # case-sensitive `[lr:Type]` alternation of the ontology's spellings silently
                # misses a differently-cased stored one → raw lineage edges vanish from the canvas.
                # The alternation is of every spelling the key itself holds whose upper case is a
                # lineage type (`_lineage_spellings`), so it matches what testing
                # `toUpper(type(lr))` on each relationship matched — without walking every
                # relationship of each node it starts from: a container on the page has its
                # children's too. Where the key's types can't be read, each type is tested, as before.
                upper = [_sanitize_label(t).upper() for t in effective_lineage]
                spellings = await self._lineage_spellings(upper)
                if spellings is None:
                    lr_pattern = "[lr]"
                    lineage_where = "AND toUpper(type(lr)) IN $lineageUpper "
                    lineage_params["lineageUpper"] = upper
                else:
                    lr_pattern, lineage_where = f"[lr:{'|'.join(spellings)}]", ""
            else:
                lr_pattern, lineage_where = "[lr]", "AND NOT type(lr) IN $excludeTypes "
                lineage_params["excludeTypes"] = exclude_types

            # Anchor `a` per label bucket (urn-index seeks); `b` stays an
            # IN-filter over the small page set after the typed traversal.
            async def _lineage_for(label: str, bucket: List[str]) -> list:
                a_anchor = f"(a:{label})" if label else "(a)"
                try:
                    res = await self._ro_query(
                        f"MATCH {a_anchor}-{lr_pattern}->(b) "
                        f"WHERE {_ident_match(ident, 'a', 'bucketUrns')} AND {_ident_of(ident, 'b')} IN $pageUrns {lineage_where}"
                        f"RETURN {_ident_of(ident, 'a')}, {_ident_of(ident, 'b')}, type(lr), properties(lr)",
                        params={**lineage_params, "bucketUrns": bucket},
                        timeout=FALKORDB_CHILDREN_QUERY_TIMEOUT_SECS,
                        op="children.lineage",
                    )
                    return res.result_set or []
                except Exception as exc:
                    logger.warning("children page-lineage query failed: %s", exc)
                    lineage_failures.append(type(exc).__name__)
                    return []

            # Siblings scope: the page is the near end in BOTH directions; the far
            # end must be the parent or share it (pattern predicate over the same
            # containment alternation step 1 used). `WITH p` binds the parent once:
            # without it FalkorDB plans the two MATCH clauses as a Cartesian Product
            # that seeks the parent again for every row of the second (R6.7).
            async def _sibling_lineage_for(label: str, bucket: List[str], outgoing: bool) -> list:
                a_anchor = f"(a:{label})" if label else "(a)"
                hop = f"{a_anchor}-{lr_pattern}->(b)" if outgoing else f"(b)-{lr_pattern}->{a_anchor}"
                a_id, b_id = _ident_of(ident, "a"), _ident_of(ident, "b")
                ret = f"{a_id}, {b_id}" if outgoing else f"{b_id}, {a_id}"
                try:
                    res = await self._ro_query(
                        f"MATCH {p_anchor} WHERE {_ident_match(ident, 'p', 'parent', '=')} WITH p "
                        f"MATCH {hop} "
                        f"WHERE {_ident_match(ident, 'a', 'bucketUrns')} {lineage_where}"
                        f"AND (b = p OR (p)-[:{rel_alt}]->(b)) "
                        f"RETURN {ret}, type(lr), properties(lr)",
                        params={**lineage_params, "bucketUrns": bucket, "parent": parent_urn},
                        timeout=FALKORDB_CHILDREN_QUERY_TIMEOUT_SECS,
                        op="children.lineage.siblings",
                    )
                    return res.result_set or []
                except Exception as exc:
                    logger.warning("children sibling-lineage query failed: %s", exc)
                    lineage_failures.append(type(exc).__name__)
                    return []

            if spellings == []:
                lineage_rows = []               # the key holds none of these types
            elif siblings_scope:
                buckets = await self._label_buckets(child_urns)
                lineage_rows = await asyncio.gather(*[
                    _sibling_lineage_for(label, bucket, outgoing)
                    for label, bucket in buckets
                    for outgoing in (True, False)
                ])
            else:
                lineage_rows = await asyncio.gather(*[
                    _lineage_for(label, bucket)
                    for label, bucket in await self._label_buckets(page_urns)
                ])
            # An edge between two children of this page matches both directional
            # sibling queries; keep one.
            seen_lineage: Set[Tuple[str, str, str, str]] = set()
            for rows in lineage_rows:
                for row in rows:
                    props = row[3] or {}
                    edge = _edge_from_cells(row[0], row[1], row[2], props)
                    if edge is None:
                        continue        # a sibling with no identity: nothing to draw it to
                    key = (edge.source_urn, edge.target_urn, str(row[2]).upper(), str(props.get("id", "")))
                    if key in seen_lineage:
                        continue
                    seen_lineage.add(key)
                    lineage_edges_list.append(edge)

        next_cursor = (
            _encode_keyset_cursor(children[-1].display_name, children[-1].urn, sort_direction)
            if children and has_more else None
        )

        return ChildrenWithEdgesResult(
            children=children,
            containmentEdges=containment_edges,
            lineageEdges=lineage_edges_list,
            totalChildren=total,
            hasMore=has_more,
            nextCursor=next_cursor,
            nextOffset=offset + rows_read,
            degradedDetail=(
                f"lineage incomplete: {len(lineage_failures)} lineage "
                f"quer{'y' if len(lineage_failures) == 1 else 'ies'} failed ({', '.join(sorted(set(lineage_failures)))})"
                if lineage_failures else None
            ),
        )

    async def get_children_batch(
        self,
        parents: List[ChildrenBatchParent],
        edge_types: Optional[List[str]] = None,
        lineage_edge_types: Optional[List[str]] = None,
        limit: int = 100,
        include_lineage_edges: bool = True,
        sort_direction: str = "asc",
        lineage_scope: str = "page",
    ) -> Dict[str, ChildrenWithEdgesResult]:
        """``get_children_with_edges`` for many parents: one ``UNWIND $parents``
        statement per parent label, each parent's page ordered and cut INSIDE it with
        the single read's order (displayName, urn, id) and its probe row, then the
        same post-processing (``_children_page``) — so a parent's page here is the
        page it reads alone, and pages on from the same ``nextOffset``/``nextCursor``.
        The pages' lineage is read once for the whole batch and dealt to each parent
        by the single read's rule. A parent whose label is not known (unlabeled
        residue, or not in the graph) is read on its own, as the single read anchors
        it: an unlabeled ``WHERE p.urn = q.urn`` per UNWIND row would be a full scan
        per parent."""
        await self._ensure_connected()
        sort_direction = _validate_sort_direction(sort_direction)
        siblings_scope = lineage_scope == "siblings"
        target_edge_types = set(self._alias_rel_types(edge_types)) if edge_types is not None else set(self._get_containment_edge_types())
        aliased_lineage = self._alias_rel_types(lineage_edge_types) if lineage_edge_types else lineage_edge_types
        rel_list = list(target_edge_types)
        # The first ask for a parent named twice.
        firsts: Dict[str, ChildrenBatchParent] = {}
        for p in parents:
            firsts.setdefault(p.urn, p)
        if not rel_list:
            return {urn: ChildrenWithEdgesResult(
                children=[], containmentEdges=[], lineageEdges=[],
                totalChildren=0, hasMore=False, nextOffset=p.offset,
            ) for urn, p in firsts.items()}
        rel_alt = "|".join(_sanitize_label(t) for t in rel_list)
        cmp = "<" if sort_direction == "desc" else ">"
        dir_kw = " DESC" if sort_direction == "desc" else ""

        # Where each parent's page starts: a cursor (it takes precedence, as on the
        # single read) as a keyset bound, else an offset as a slice of the ordered rows.
        asks: Dict[str, Dict[str, Any]] = {}
        for urn, p in firsts.items():
            name, last = _decode_keyset_cursor(p.cursor, sort_direction) if p.cursor else (None, None)
            asks[urn] = {"urn": urn, "skip": 0 if p.cursor else p.offset, "cn": name, "cu": last}

        from ..config.resilience import FALKORDB_CHILDREN_QUERY_TIMEOUT_SECS
        rows_of: Dict[str, list] = {urn: [] for urn in asks}
        alone: List[ChildrenBatchParent] = []
        count_head = (f"RETURN c, {_stored_count('c')} AS childCount"
                      if await self._stored_counts(rel_list) else
                      f"OPTIONAL MATCH (c)-[:{rel_alt}]->(gc) RETURN c, count(DISTINCT gc) AS childCount")
        # The source's identity, as the single read matches, orders and returns it.
        ident = self._identity_property()
        c_of = _ident_of(ident, "c")
        for label, urns in await self._label_buckets(list(asks)):
            if not label:
                alone.extend(firsts[u] for u in urns)
                continue
            for window, group in _batch_groups([asks[u] for u in urns], limit, self._board_row_cap()):
                result = await self._ro_query(
                    "UNWIND $parents AS q "
                    "CALL { WITH q "
                    f"MATCH (p:{label})-[r:{rel_alt}]->(c) WHERE {_ident_cmp(ident, 'p', '=', 'q.urn')} "
                    f"AND (q.cn IS NULL OR c.displayName {cmp} q.cn "
                    f"OR (q.cu IS NOT NULL AND c.displayName = q.cn AND {c_of} {cmp} q.cu)) "
                    f"WITH r, c ORDER BY c.displayName{dir_kw}, {c_of}{dir_kw}, id(c){dir_kw} LIMIT $window "
                    "RETURN collect([c, type(r), properties(r)]) AS page } "
                    "WITH q, page[q.skip..q.skip + $lim] AS page "
                    "UNWIND range(0, size(page) - 1) AS i "
                    "WITH q, i, page[i][0] AS c, page[i][1] AS relType, page[i][2] AS rprops "
                    f"{count_head}, q.urn AS parentUrn, relType, rprops, i",
                    params={"parents": group, "window": window, "lim": limit + 1},
                    timeout=FALKORDB_CHILDREN_QUERY_TIMEOUT_SECS,
                    op="children.batch",
                )
                for row in result.result_set or []:
                    rows_of[row[2]].append(row)

        out: Dict[str, ChildrenWithEdgesResult] = {}
        pages: Dict[str, Tuple[List[GraphNode], List[GraphEdge], bool, int]] = {}
        alone_urns = {p.urn for p in alone}
        for urn, rows in rows_of.items():
            if urn in alone_urns:
                continue
            # The count(gc) aggregation reorders rows: back to the order they were cut in.
            # (Stored counts aggregate nothing; the sort costs a page.)
            rows.sort(key=lambda row: row[5])
            pages[urn] = self._children_page(rows, limit, "displayName", sort_direction)

        # --- The pages' lineage, read once for all of them ---
        # The single read's leg per page, widened to every page of the batch and dealt
        # back: page scope keeps an edge both of whose ends are in one parent's
        # {parent} ∪ page; siblings scope one whose near end is on a parent's page and
        # whose far end is that parent or shares it.
        lineage_of: Dict[str, List[GraphEdge]] = {urn: [] for urn in pages}
        lineage_failures: List[str] = []
        wanted = {urn: [c.urn for c in page[0]] for urn, page in pages.items()
                  if len(page[0]) >= (1 if siblings_scope else 2)}
        if include_lineage_edges and wanted:
            effective_lineage = aliased_lineage or [t for t in self._get_lineage_edge_types() if t]
            lineage_params: Dict[str, Any] = {}
            spellings: Optional[List[str]] = None
            lr_pattern = "[lr]"
            if effective_lineage:
                # The key's own spellings, as on the single read (see get_children_with_edges).
                upper = [_sanitize_label(t).upper() for t in effective_lineage]
                spellings = await self._lineage_spellings(upper)
                if spellings is None:
                    lineage_where = "AND toUpper(type(lr)) IN $lineageUpper "
                    lineage_params["lineageUpper"] = upper
                else:
                    lr_pattern, lineage_where = f"[lr:{'|'.join(spellings)}]", ""
            else:
                lineage_where = "AND NOT type(lr) IN $excludeTypes "
                lineage_params["excludeTypes"] = list(target_edge_types) + ["AGGREGATED"]

            async def _read(cypher: str, params: Dict[str, Any], op: str) -> list:
                try:
                    res = await self._ro_query(
                        cypher, params={**lineage_params, **params},
                        timeout=FALKORDB_CHILDREN_QUERY_TIMEOUT_SECS, op=op,
                    )
                    return res.result_set or []
                except Exception as exc:
                    logger.warning("children batch lineage query failed: %s", exc)
                    lineage_failures.append(type(exc).__name__)
                    return []

            # (parent, source, target, type, props) per edge.
            dealt: List[Tuple[str, str, str, str, dict]] = []
            if spellings == []:
                pass                            # the key holds none of these types
            elif siblings_scope:
                kids = [u for urns in wanted.values() for u in urns]
                reads = []
                a_id, b_id, p_id = _ident_of(ident, "a"), _ident_of(ident, "b"), _ident_of(ident, "p")
                for label, bucket in await self._label_buckets(kids):
                    a_anchor = f"(a:{label})" if label else "(a)"
                    for outgoing in (True, False):
                        hop = f"{a_anchor}-{lr_pattern}->(b)" if outgoing else f"(b)-{lr_pattern}->{a_anchor}"
                        ret = f"{a_id} AS src, {b_id} AS tgt" if outgoing else f"{b_id} AS src, {a_id} AS tgt"
                        # The near end's parent among the batch's, read from the near
                        # end (a short hop), and the far end that parent or under it.
                        reads.append(_read(
                            f"MATCH {hop} WHERE {_ident_match(ident, 'a', 'bucketUrns')} {lineage_where}"
                            f"MATCH (p)-[:{rel_alt}]->(a) WHERE {p_id} IN $parentUrns "
                            f"WITH p, a, b, lr WHERE b = p OR (p)-[:{rel_alt}]->(b) "
                            f"RETURN {p_id} AS parent, {a_id} AS near, {ret}, type(lr), properties(lr)",
                            {"bucketUrns": bucket, "parentUrns": list(wanted)},
                            "children.batch.lineage.siblings",
                        ))
                on_page = {urn: set(urns) for urn, urns in wanted.items()}
                for rows in await asyncio.gather(*reads):
                    for parent_u, near, src, tgt, rel_type, props in rows:
                        parent_u, near = _identity_str(parent_u), _identity_str(near)
                        # A child under two of the batch's parents is on the page of one.
                        if parent_u in on_page and near in on_page[parent_u]:
                            dealt.append((parent_u, src, tgt, rel_type, props or {}))
            else:
                scope = {urn: {urn, *urns} for urn, urns in wanted.items()}
                page_urns = list(dict.fromkeys(u for urns in scope.values() for u in urns))
                rows = [row for part in await asyncio.gather(*[
                    _read(
                        f"MATCH {f'(a:{label})' if label else '(a)'}-{lr_pattern}->(b) "
                        f"WHERE {_ident_match(ident, 'a', 'bucketUrns')} AND {_ident_of(ident, 'b')} IN $pageUrns {lineage_where}"
                        f"RETURN {_ident_of(ident, 'a')}, {_ident_of(ident, 'b')}, type(lr), properties(lr)",
                        {"bucketUrns": bucket, "pageUrns": page_urns},
                        "children.batch.lineage",
                    )
                    for label, bucket in await self._label_buckets(page_urns)
                ]) for row in part]
                for urn, ends in scope.items():
                    for row in rows:
                        src, tgt = _identity_str(row[0]), _identity_str(row[1])
                        if src in ends and tgt in ends:
                            dealt.append((urn, src, tgt, row[2], row[3] or {}))
            # An edge read from both of its ends (two children of one page) is kept once.
            seen: Set[Tuple[str, str, str, str, str]] = set()
            for parent_u, src, tgt, rel_type, props in dealt:
                edge = _edge_from_cells(src, tgt, rel_type, props)
                if edge is None:
                    continue        # a sibling with no identity: nothing to draw it to
                key = (parent_u, edge.source_urn, edge.target_urn, str(rel_type).upper(), str(props.get("id", "")))
                if key in seen:
                    continue
                seen.add(key)
                lineage_of[parent_u].append(edge)

        degraded = (
            f"lineage incomplete: {len(lineage_failures)} lineage "
            f"quer{'y' if len(lineage_failures) == 1 else 'ies'} failed ({', '.join(sorted(set(lineage_failures)))})"
            if lineage_failures else None
        )
        for urn, (children, containment_edges, has_more, rows_read) in pages.items():
            offset = firsts[urn].offset
            out[urn] = ChildrenWithEdgesResult(
                children=children,
                containmentEdges=containment_edges,
                lineageEdges=lineage_of[urn],
                totalChildren=offset + len(children) + (1 if has_more else 0),
                hasMore=has_more,
                nextCursor=(
                    _encode_keyset_cursor(children[-1].display_name, children[-1].urn, sort_direction)
                    if children and has_more else None
                ),
                nextOffset=offset + rows_read,
                degradedDetail=degraded if urn in wanted else None,
            )
        if alone:
            scope_kw = {"lineage_scope": lineage_scope} if siblings_scope else {}
            out.update(await children_batch_by_query(
                self, alone, edge_types=edge_types, lineage_edge_types=lineage_edge_types,
                limit=limit, include_lineage_edges=include_lineage_edges,
                sort_direction=sort_direction, **scope_kw,
            ))
        return {p.urn: out[p.urn] for p in parents if p.urn in out}

    # --- A big container's children from the cache (R6.5; falkordb_children_sets) ---------- #

    def _children_sets(self):
        """The provider's sets of big containers' children on its cache Redis
        (``falkordb_children_sets.ChildrenSets``), or None without a cache Redis."""
        redis = getattr(self, "_redis", None)
        if redis is None:
            return None
        sets = getattr(self, "_children_sets_held", None)
        if sets is None or sets.redis is not redis:
            from .falkordb_children_sets import ChildrenSets
            sets = self._children_sets_held = ChildrenSets(redis)
        return sets

    @staticmethod
    def _note_children_set(outcome: str) -> None:
        """Counts what a read or a build of a container's set came to
        (``graph_children_sets_total``, by ``outcome``). Never raises."""
        try:
            from backend.app.jobs.metrics import increment
            increment("graph_children_sets_total", outcome=outcome)
        except Exception:  # pragma: no cover — telemetry must not mask results
            pass

    async def _container_generation(self, parent_urn: str, parent_label: str):
        """A container's generation and stored child count (``gxGen``, ``gxCc``), or None where
        its urn names no one node of its label."""
        res = await self._ro_query(
            f"MATCH (p:{_sanitize_label(parent_label)} {{urn: $parent}}) RETURN p.gxGen, p.gxCc",
            params={"parent": parent_urn}, op="children.set.gen")
        rows = getattr(res, "result_set", None) or []
        return (rows[0][0], rows[0][1]) if len(rows) == 1 else None

    async def _children_from_set(
        self, parent_urn: str, parent_label: str, rel_list: List[str], rel_alt: str, *,
        offset: int, limit: int, cursor: Optional[Tuple[str, Optional[str]]],
    ) -> Optional[list]:
        """A page of a big container's children from its set on the cache
        (``falkordb_children_sets``): the rows the store's page reads, ``limit + 1`` deep — or
        None, and the store reads them. None where: there is no cache Redis, or it failed lately;
        the helpers are not trusted for these relationship types; the container holds
        ``SET_MIN_CHILDREN`` children or fewer, or more than ``SET_MAX_CHILDREN``; it has no set,
        or one of another generation (a build starts, and the store answers meanwhile); its set
        marks it as one a set can't list; or a child the set lists is not held as it says (the
        graph moved on since). A cursor past a child without a name of its own is read by the
        store too: no set lists one."""
        from . import falkordb_children_sets as kids

        sets = self._children_sets()
        if sets is None or not sets.up() or (cursor is not None and not cursor[0]):
            return None
        if not await self._stored_counts(rel_list):
            return None
        epoch = getattr(await self._helpers_stamp(), "epoch", None)
        if not epoch:
            return None
        try:
            held = await self._container_generation(parent_urn, parent_label)
        except Exception as exc:                  # noqa: BLE001 — the store's read answers
            logger.debug("children's set for %s: the generation was not read: %s", parent_urn, exc)
            return None
        if held is None:
            return None
        gen, count = kids.gen_text(held[0]), held[1]
        if (gen is None or isinstance(count, bool) or not isinstance(count, int)
                or not kids.SET_MIN_CHILDREN < count <= kids.SET_MAX_CHILDREN):
            return None
        key = kids.set_key(self._cache_ns, epoch, parent_urn)
        got = await sets.page(key, start=offset, count=limit + 1,
                              bound=kids.after(*cursor) if cursor is not None else None)
        if got is None:
            self._note_children_set("error")
            return None
        header, members = got
        if header is None or header.gen != gen or header.parent != parent_urn:
            self._note_children_set("missing" if header is None else "stale")
            self._start_children_set_build(sets, key, parent_urn, parent_label, rel_alt)
            return None
        if not header.covered:
            self._note_children_set("not_listed")
            return None
        rows = await self._children_set_rows(parent_urn, parent_label, rel_alt, members)
        self._note_children_set("hit" if rows is not None else "moved_on")
        return rows

    async def _children_set_rows(
        self, parent_urn: str, parent_label: str, rel_alt: str, members: List[str],
    ) -> Optional[list]:
        """The store's rows ``[child, childCount, parentUrn, relType, rprops]`` for the children a
        set's page lists, in its order. Each child is read by its urn under the label the set
        holds, then its relationship from the container from the child's side (from the
        container's, FalkorDB would walk every child it holds for each). None where one is not held
        as the set says: gone, moved, renamed or held twice since."""
        from . import falkordb_children_sets as kids

        parts = [kids.member_parts(m) for m in members]
        if any(p is None for p in parts):
            return None
        by_label: Dict[str, List[str]] = {}
        for _, urn, label in parts:
            by_label.setdefault(label, []).append(urn)
        found: Dict[str, list] = {}
        names = {urn: name for name, urn, _ in parts}
        for label, urns in by_label.items():
            res = await self._ro_query(
                f"UNWIND $urns AS u MATCH (c:{_sanitize_label(label)} {{urn: u}}) WITH c "
                f"MATCH (c)<-[r:{rel_alt}]-(p:{_sanitize_label(parent_label)}) WHERE p.urn = $parent "
                f"RETURN c, {_stored_count('c')}, p.urn, type(r), properties(r), c.urn, c.displayName",
                params={"urns": urns, "parent": parent_urn}, op="children.set.page")
            for row in getattr(res, "result_set", None) or []:
                urn = row[5]
                if urn in found or names.get(urn) != row[6]:
                    return None
                found[urn] = row[:5]
        if len(found) != len(parts):
            return None
        return [found[urn] for _, urn, _ in parts]

    def _start_children_set_build(
        self, sets, key: str, parent_urn: str, parent_label: str, rel_alt: str,
    ) -> None:
        """Builds a container's set in the background (``ChildrenSets.start_build``): its children
        read once, between two reads of its generation, and written only if it did not move."""
        from uuid import uuid4

        from ..config.resilience import FALKORDB_CHILDREN_QUERY_TIMEOUT_SECS
        from . import falkordb_children_sets as kids

        async def _build() -> None:
            token = uuid4().hex
            if not await sets.lock(key, token):
                return
            release = True
            try:
                before = await self._container_generation(parent_urn, parent_label)
                res = await self._ro_query(
                    f"MATCH (p:{_sanitize_label(parent_label)} {{urn: $parent}})-[r:{rel_alt}]->(c) "
                    "WITH c, count(r) AS held RETURN collect([c.urn, c.displayName, labels(c), held])",
                    params={"parent": parent_urn}, timeout=FALKORDB_CHILDREN_QUERY_TIMEOUT_SECS,
                    op="children.set.build")
                after = await self._container_generation(parent_urn, parent_label)
                gen = kids.gen_text(before[0]) if before is not None else None
                if gen is None or after is None or kids.gen_text(after[0]) != gen:
                    # Written meanwhile: the store answers until the container is still a while.
                    self._note_children_set("build_abandoned")
                    release = not await sets.pause(key, token)
                    return
                found = getattr(res, "result_set", None) or []
                members = kids.members_of(found[0][0] if found and found[0] else [])
                await sets.write(key, kids.Header(gen=gen, covered=members is not None, parent=parent_urn),
                                 members or [], token)
                self._note_children_set("built" if members is not None else "built_not_listed")
            except asyncio.CancelledError:
                raise
            except Exception as exc:              # noqa: BLE001 — the store keeps answering
                self._note_children_set("build_failed")
                logger.debug("children's set for %s not built: %s", parent_urn, exc)
                release = not await sets.pause(key, token)
            finally:
                if release:
                    await sets.unlock(key, token)

        sets.start_build(key, _build)

    def _children_page(
        self, rows: list, limit: int, sort_property: Optional[str], sort_direction: str,
    ) -> Tuple[List[GraphNode], List[GraphEdge], bool, int]:
        """One parent's page from its rows ``[child, childCount, parentUrn, relType,
        rprops]``, read ``limit + 1`` deep — the single read's and the batch's, so the
        two pages cannot drift apart: (children, containment edges, has_more, rows
        read, which is where the next page starts)."""
        raw_rows = len(rows)
        children: List[GraphNode] = []
        containment_edges: List[GraphEdge] = []

        for row in rows:
            n = self._extract_node_from_result(row[0])
            child_count = row[1]
            parent_u = _identity_str(row[2])
            rel_type = row[3]
            rprops = row[4] or {}

            if n:
                if child_count is not None:
                    n.child_count = int(child_count)
                    if n.properties:
                        n.properties['childCount'] = int(child_count)
                children.append(n)

                # Build containment edge from the matched relationship
                containment_edges.append(_edge_from_row(parent_u, n.urn, rel_type, rprops))

        # Defensive re-sort before deriving the keyset cursor: FalkorDB may
        # discard ORDER BY around an aggregating RETURN (count(gc) here), and
        # the cursor MUST be the page's boundary sort key or keyset pagination
        # skips rows. LIMIT selection is unaffected (known engine behaviour).
        # Sorts on (displayName, urn) — the same composite key the cursor uses,
        # in the requested direction.
        if sort_property == "displayName" and children:
            # Derive the index permutation from _keyset_sort (the single
            # source of keyset order, incl. the DESC prefix semantics) so the
            # paired containment_edges list stays aligned with its child.
            ordered = _keyset_sort(list(children), sort_direction)
            index_of = {id(node): i for i, node in enumerate(children)}
            order = [index_of[id(node)] for node in ordered]
            children = [children[i] for i in order]
            containment_edges = [containment_edges[i] for i in order]
        # The probe row is the LAST in the page's order (LIMIT selects correctly even where
        # the engine reorders the aggregating RETURN, and the sort above restores the order):
        # it says there is more and is served by the next page, not this one.
        has_more = raw_rows > limit
        if len(children) > limit:
            children, containment_edges = children[:limit], containment_edges[:limit]
        # Rows the page consumed in the query's order — where the next page starts (every
        # row counts, an unreadable one included, or the position lags and repeats rows).
        rows_read = min(raw_rows, limit)
        return children, containment_edges, has_more, rows_read

    async def get_parent(self, child_urn: str) -> Optional[GraphNode]:
        await self._ensure_connected()
        containment = self._get_containment_edge_types()
        if not containment:
            # No containment types — flat graph, no parent
            return None
        # Match any containment-type edge where child is target — typed
        # alternation + label-seeked child anchor (index seek, no scan).
        c_alt = "|".join(_sanitize_label(t) for t in containment if t)
        child_label = await self._get_cached_label(child_urn)
        c_anchor, c_pred = _ident_node(
            self._identity_property(), "c",
            f":{_sanitize_label(child_label)}" if child_label else "", "child")
        c_where = f" WHERE {c_pred}" if c_pred else ""
        result = await self._ro_query(
            f"MATCH (p)-[r:{c_alt}]->{c_anchor}{c_where} RETURN p",
            params={"child": child_urn},
            op="nodes.parent",
        )
        if result.result_set and len(result.result_set) > 0:
            return self._extract_node_from_result(result.result_set[0])
        return None

    async def get_top_level_or_orphan_nodes(
        self,
        *,
        root_entity_types: Optional[List[str]] = None,
        entity_types: Optional[List[str]] = None,
        search_query: Optional[str] = None,
        limit: int = 100,
        cursor: Optional[str] = None,
        include_child_count: bool = True,
        query_timeout: Optional[float] = None,
        known_total_count: Optional[int] = None,
        sort_direction: str = "asc",
    ) -> TopLevelNodesResult:
        """Return structurally top-level nodes (no incoming containment edge).

        Mixes ontology root-type instances and orphan non-root instances so the
        wizard can show both in one list, with a root/orphan split in the
        badge text. Classification is done in Python on the returned rows.

        Pagination is cursor-based on displayName for stability under writes:
        callers pass cursor=None for the first page and the returned
        next_cursor for subsequent pages.

        query_timeout overrides the default per-query timeout for both the
        page and count queries. known_total_count, when given, skips the
        count query entirely and uses the value directly (e.g. a caller
        serving from a materialized cache that already knows the total).
        """
        await self._ensure_connected()
        sort_direction = _validate_sort_direction(sort_direction)

        from ..config.resilience import (
            FALKORDB_TOP_LEVEL_COUNT_TIMEOUT_SECS,
            FALKORDB_TOP_LEVEL_QUERY_TIMEOUT_SECS,
        )
        t = query_timeout if query_timeout is not None else FALKORDB_TOP_LEVEL_QUERY_TIMEOUT_SECS
        # Count is best-effort with a shorter budget (display-only); an
        # explicit query_timeout (e.g. the collector's materialization)
        # keeps its generous budget for both queries.
        ct = query_timeout if query_timeout is not None else FALKORDB_TOP_LEVEL_COUNT_TIMEOUT_SECS

        # Raises ProviderConfigurationError if no types resolvable — surfaced
        # as HTTP 400 by the endpoint. An empty set is a valid state meaning
        # "flat graph, every node is top-level".
        containment = self._get_containment_edge_types()
        containment_rel_types = "|".join([_sanitize_label(t) for t in sorted(containment)])
        # Where the board helpers are trusted for these containment types, the top level is every
        # node whose stored parent count is 0, label by label through that count's index, and each
        # count the stored one; anywhere else both are read live, as below.
        stored = bool(containment_rel_types) and await self._stored_counts(containment)
        # The roots are sought in that count's index only on an engine whose indexes keep their
        # zero entries through a reload (``_roots_by_index``), and then on the master; on any other,
        # each label's nodes with no parent are found walking their parents.
        indexed = stored and await self._roots_by_index()
        if stored and not indexed:
            self._note_roots_read_live()
        # Align entity-type labels/roots to the source's observed spellings (labels are
        # case-sensitive too), so root classification and the label-union filter match.
        root_entity_types = self._alias_entity_types(root_entity_types)
        entity_types = self._alias_entity_types(entity_types)
        root_types_set = {str(t) for t in (root_entity_types or [])}

        params: Dict[str, Any] = {"limit": int(limit)}

        # ── Build optional filters ────────────────────────────────────────
        # Each filter produces a WHERE fragment applied uniformly to both the
        # page query and the count query.
        filter_fragments: List[str] = []

        # The cursor and the Python re-sort key on what the client holds — the
        # mapped identity when the source maps one; the Cypher keys on it too.
        n_of = _ident_of(self._identity_property(), "n")
        if search_query:
            params["search"] = search_query.lower()
            filter_fragments.append(
                "(toLower(toString(n.displayName)) CONTAINS $search "
                f"OR toLower(toString({n_of})) CONTAINS $search)"
            )

        # Structural top-level predicate — the whole point of this method.
        # Empty containment set = flat graph, skip the predicate entirely.
        #
        # Direction-reversed from the original `NOT ()-[:T]->(n)` so n
        # (already bound by the outer MATCH) is the anchor of the pattern.
        # Same semantics — "no incoming :T edge to n" — but the planner
        # walks n's incoming adjacency list directly instead of scanning
        # all :T relationships. Avoids the O(N) full-graph scan that was
        # a top contributor to the FalkorDB CPU pin under load.
        #
        # IMPORTANT: keep the openCypher-1.0 pattern-negation form. Do NOT
        # rewrite to `NOT EXISTS { MATCH ... }` — that is Neo4j 4.x+ / ISO
        # GQL syntax and is NOT supported by FalkorDB. The subquery form
        # silently throws, gets caught below, and returns empty — which
        # was the original bug.
        if containment_rel_types:
            filter_fragments.append(
                "NOT (n)<-[:" + containment_rel_types + "]-()"
            )

        # ── Build MATCH clause: label UNION if entity_types specified ─────
        use_label_union = bool(entity_types)
        safe_types: List[str] = []
        if use_label_union:
            safe_types = [_sanitize_label(str(t)) for t in entity_types if str(t)]
            if not safe_types:
                use_label_union = False
        if not use_label_union:
            # Every node is a candidate, but never the platform's own bookkeeping (a stamp, a
            # projection's meta): it has no parent and no urn, so it took a place in the count
            # and, past the last named entity, in a page it could not be shown on.
            filter_fragments.append(not_derived_clause("n"))

        # Page-query cursor: keyset over (displayName, urn) for stability under
        # writes. The urn tiebreaker is what makes the key UNIQUE — without it a
        # run of same-named nodes straddling a page boundary is silently dropped
        # (_encode_keyset_cursor). It compares the name and identity taken as
        # values (``_build_match``), never the node's own property: a range on
        # that is answered from its range index where it has one — the name has
        # one on every indexed label (``index_policy``) — and FalkorDB 4.18
        # answers a string range there wrongly, repeating names before the
        # cursor and dropping names after it.
        cmp = "<" if sort_direction == "desc" else ">"
        alias_cursor: List[str] = []
        if cursor is not None:
            cursor_name, cursor_urn = _decode_keyset_cursor(str(cursor), sort_direction)
            params["cursorName"] = cursor_name
            if cursor_urn:
                params["cursorUrn"] = cursor_urn
                alias_cursor.append(f"(name {cmp} $cursorName OR (name = $cursorName AND u {cmp} $cursorUrn))")
            else:
                alias_cursor.append(f"name {cmp} $cursorName")  # legacy cursor

        def _build_match(filters: List[str], after: Sequence[str] = ()) -> str:
            where_clause = (" WHERE " + " AND ".join(filters)) if filters else ""
            if after:
                where_clause += f" WITH n, n.displayName AS name, {n_of} AS u WHERE " + " AND ".join(after)
            if use_label_union:
                branches = [
                    f"MATCH (n:{label}){where_clause} RETURN n"
                    for label in safe_types
                ]
                return "CALL { " + " UNION ".join(branches) + " }"
            return f"MATCH (n){where_clause}"

        # The stored top level: each label's nodes with no parent — sought in the parent count's
        # index, or found walking their parents where it can't be trusted — then the search and the
        # cursor on the name and identity taken as values: a range beside the index's equality
        # would be pushed into the index scan and walk it (R6.0).
        root_labels = (safe_types if use_label_union else await self._root_labels()) if stored else []
        alias_search = (["(toLower(toString(name)) CONTAINS $search OR toLower(toString(u)) CONTAINS $search)"]
                        if search_query else [])
        root_test = "n.gxPc = 0" if indexed else "NOT (n)<-[:" + containment_rel_types + "]-()"

        def _roots(filters: List[str]) -> str:
            where_clause = (" WHERE " + " AND ".join(filters)) if filters else ""
            return "CALL { " + " UNION ".join(
                f"MATCH (n:{label}) WHERE {root_test} WITH n, n.displayName AS name, {n_of} AS u"
                f"{where_clause} RETURN n" for label in root_labels) + " }"

        # ── Page query ────────────────────────────────────────────────────
        dir_kw = "DESC" if sort_direction == "desc" else "ASC"
        if stored:
            page_cypher = (
                _roots(alias_search + alias_cursor)
                + f" WITH n ORDER BY n.displayName {dir_kw}, {n_of} {dir_kw} LIMIT $limit"
                + f" RETURN n, {_stored_count('n') if include_child_count else '0'} as childCount"
            ) if root_labels else None
        elif include_child_count and containment_rel_types:
            page_cypher = (
                _build_match(filter_fragments, alias_cursor)
                + f" WITH n ORDER BY n.displayName {dir_kw}, {n_of} {dir_kw} LIMIT $limit"
                + f" OPTIONAL MATCH (n)-[:{containment_rel_types}]->(child)"
                # Re-project through a non-aggregating WITH before ORDER BY:
                # FalkorDB discards an ORDER BY that sits directly on an
                # aggregating RETURN (and also a trailing RETURN ... ORDER BY),
                # so the pre-aggregation window order is lost. Materializing the
                # count into a WITH first, then ordering that WITH, restores the
                # displayName-ordered output the keyset cursor depends on.
                + f" WITH n, count(DISTINCT child) as childCount ORDER BY n.displayName {dir_kw}, {n_of} {dir_kw}"
                + " RETURN n, childCount"
            )
        else:
            page_cypher = (
                _build_match(filter_fragments, alias_cursor)
                + f" WITH n ORDER BY n.displayName {dir_kw}, {n_of} {dir_kw} LIMIT $limit"
                + " RETURN n, 0 as childCount"
            )

        # One row past the page, so "more" is a fact (see get_children_with_edges).
        params["limit"] = int(limit) + 1

        async def _read_page():
            if page_cypher is None:
                return None                     # a key with no label holds no top level
            try:
                return await self._ro_query(page_cypher, params=params, timeout=t, op="toplevel.page")
            except asyncio.TimeoutError as e:
                # Same type (GraphCache stale-fallback and the 503 handler match
                # on it) but with a non-empty str() so the surfaced reason names
                # the budget that actually fired instead of a blank string.
                raise asyncio.TimeoutError(
                    f"top-level page query exceeded {t:.0f}s provider budget "
                    f"(graph={self._graph_name})"
                ) from e
            except Exception as e:
                if not await self._is_verified_missing_graph(e):
                    logger.warning(f"get_top_level_or_orphan_nodes page query failed: {e}")
                    raise  # connection refused / transient = surface it (breaker -> 503)
                return None  # never-created / empty key = legitimately no data

        # A replica may run an engine that lost the index's zeros: the index is read on the master.
        with (read_from_master_only() if indexed else nullcontext()):
            page_result = await self._read_decoded_fresh(
                _read_page,
                lambda r: use_label_union and self._decoded_without(getattr(r, "result_set", None), safe_types),
            )

        nodes: List[GraphNode] = []
        root_type_count = 0
        orphan_count = 0
        if page_result and page_result.result_set:
            for row in page_result.result_set:
                node = self._extract_node_from_result(row[0] if isinstance(row, (list, tuple)) else row)
                if not node:
                    continue
                try:
                    child_count = int(row[1]) if isinstance(row, (list, tuple)) and len(row) > 1 else None
                except (TypeError, ValueError):
                    child_count = None
                if child_count is not None:
                    node.child_count = child_count
                    if node.properties is not None:
                        node.properties["childCount"] = child_count
                # Classify: root-type instance vs orphan of non-root type
                if root_types_set and str(node.entity_type) in root_types_set:
                    root_type_count += 1
                else:
                    orphan_count += 1
                nodes.append(node)

        # Defense-in-depth: guarantee displayName-ordered output even if the
        # engine reorders across the aggregating RETURN, so next_cursor is
        # always the page boundary and keyset pagination never overlaps/skips.
        # Uses the same key (and direction) the cursor compares on.
        # Classification/childCount are already attached above and are
        # order-independent.
        nodes = _keyset_sort(nodes, sort_direction)

        has_more = len(nodes) > int(limit)
        if has_more:
            nodes = nodes[:int(limit)]
            root_type_count = sum(
                1 for n in nodes if root_types_set and str(n.entity_type) in root_types_set)
            orphan_count = len(nodes) - root_type_count
        next_cursor = (
            _encode_keyset_cursor(nodes[-1].display_name, nodes[-1].urn, sort_direction)
            if (has_more and nodes) else None
        )

        if known_total_count is not None:
            # Caller already knows the total (e.g. serving from a materialized
            # cache) — skip the full-scan count query entirely.
            total_count = int(known_total_count)
        else:
            # ── Total count query (no cursor filter) ──────────────────────────
            # We run this separately so the page result reflects the cursor, but
            # the total accurately shows how many top-level entities exist.
            count_params: Dict[str, Any] = {}
            if "search" in params:
                count_params["search"] = params["search"]

            if stored:
                count_cypher = (_roots(alias_search) + " RETURN count(n) as total") if root_labels else None
            elif use_label_union:
                where_clause = (" WHERE " + " AND ".join(filter_fragments)) if filter_fragments else ""
                count_branches = [
                    f"MATCH (n:{label}){where_clause} RETURN n"
                    for label in safe_types
                ]
                count_cypher = "CALL { " + " UNION ".join(count_branches) + " } RETURN count(n) as total"
            else:
                where_clause = (" WHERE " + " AND ".join(filter_fragments)) if filter_fragments else ""
                count_cypher = f"MATCH (n){where_clause} RETURN count(n) as total"

            total_count: Optional[int] = 0
            try:
                with (read_from_master_only() if indexed else nullcontext()):
                    count_result = (await self._ro_query(count_cypher, params=count_params, timeout=ct,
                                                         op="toplevel.count")
                                    if count_cypher is not None else None)
                if count_result and count_result.result_set:
                    first = count_result.result_set[0]
                    total_count = int(first[0] if isinstance(first, (list, tuple)) else first)
            except asyncio.TimeoutError:
                # Best-effort: the count is display-only, has_more is derived
                # from the page size, and on large graphs the full-scan count
                # is expected to miss its budget. Degrade instead of failing
                # the whole request.
                logger.warning(
                    "get_top_level_or_orphan_nodes count query degraded: "
                    f"exceeded {ct:.0f}s budget (graph={self._graph_name}); "
                    "returning totalCount=null"
                )
                total_count = None
            except Exception as e:
                if not await self._is_verified_missing_graph(e):
                    logger.warning(f"get_top_level_or_orphan_nodes count query failed: {e}")
                    raise  # connection refused / transient = surface it (breaker -> 503)
                total_count = len(nodes)  # never-created / empty key = 0 top-level nodes

        return TopLevelNodesResult(
            nodes=nodes,
            totalCount=total_count,
            hasMore=has_more,
            nextCursor=next_cursor,
            rootTypeCount=root_type_count,
            orphanCount=orphan_count,
        )


    # ------------------------------------------------------------------ #
    # Projection / Materialization Lifecycle Hooks                         #
    # ------------------------------------------------------------------ #

    async def ensure_projections(self) -> None:
        """Create indices on the projection target for fast AGGREGATED reads
        and (critically) for the unlabeled MERGE that runs on the write path.

        The aggregation worker issues ``MERGE (s {urn: item.s})`` without a
        label. Per-label URN indexes (created in ``_initialize_indices``)
        don't help here — FalkorDB's planner can't fan out across labeled
        indexes for an unlabeled MATCH. Without a property-only URN index,
        every MERGE in the aggregation hot path becomes a full node scan,
        which is the root cause of the 200% CPU spikes observed on million-
        node graphs (one outer batch fans out to ~100 sub-batches × 500
        MERGEs, each scanning all nodes).

        FalkorDB versions vary on whether ``CREATE INDEX FOR (n) ON (n.urn)``
        without a label predicate is supported; we attempt it best-effort
        and fall through silently on older releases (the existing per-label
        URN indexes remain in place for labeled queries).
        """

        try:
            await self._proj_query("CREATE INDEX FOR (n:_Projection) ON (n.urn)")
        except Exception:
            pass  # Index may already exist

        # Label-less URN index. FalkorDB's openCypher requires a label on an index, so
        # `CREATE INDEX FOR (n) ON (n.urn)` is unsupported on every build — AND it is no
        # longer needed: every write/read hot path (bulk load, incremental MERGE, and the
        # AGGREGATED upsert at projection.py) is label-qualified and served by the per-label
        # URN indexes. Discover support ONCE PER SERVER so onboarding many graphs doesn't
        # re-attempt and re-log the same fallback on each graph (the recurring "falling back
        # to per-label indexes" noise).
        server = (self._host, self._port)
        if server not in _UNLABELED_URN_UNSUPPORTED:
            try:
                await self._proj_query("CREATE INDEX FOR (n) ON (n.urn)")
            except Exception:
                _UNLABELED_URN_UNSUPPORTED.add(server)
                logger.info(
                    "FalkorDB %s:%s uses the labeled-index strategy (no label-less property "
                    "index on this build; every hot path is label-qualified and index-driven "
                    "via the per-label URN indexes). Expected — not a degradation.",
                    self._host, self._port,
                )

        # Index-health smoke probe: log the summary ONCE per server (not per onboarded
        # graph). Surfaces a genuinely missing index without spamming every reconcile.
        if server not in _INDEX_HEALTH_LOGGED:
            _INDEX_HEALTH_LOGGED.add(server)
            await self._log_aggregation_index_health()

    async def _log_aggregation_index_health(self) -> None:
        """Introspect the projection graph's index catalogue and log a
        one-line summary of AGGREGATED-relevant indexes.

        Runs ``CALL db.indexes()`` defensively (column order varies by
        FalkorDB version; row shape may differ on very old releases).
        Categorizes results into:

        - **labeled URN indexes**: ``(:Label) ON (n.urn)`` — drives every
          label-qualified MATCH in the bulk-rebuild path.
        - **unlabeled URN index**: ``() ON (n.urn)`` — drives the
          incremental MERGE path and the label-resolution fallback.
        - **AGGREGATED edge indexes**: ``()-[r:AGGREGATED]-() ON
          (r.sourceLevel ...)`` — drives the trace fast path.

        Never raises; never blocks startup. A missing index is reported
        at WARNING level so it surfaces in operator alerts.
        """
        try:
            res = await asyncio.wait_for(
                self._proj.ro_query("CALL db.indexes()", {}),
                timeout=2.0,
            )
        except Exception as exc:
            logger.info(
                "Index health probe on %s: CALL db.indexes() not "
                "available (%s) — skipping. Operator should verify "
                "indexes manually if aggregation perf is poor.",
                self._graph_name, exc,
            )
            return

        rows = res.result_set or []
        labeled_urn: List[str] = []
        unlabeled_urn = False
        aggregated_indexes: List[str] = []

        for row in rows:
            # FalkorDB row column order historically: label, properties,
            # types, language, stopwords, entitytype, info. We only need
            # the first three and read defensively.
            if not row:
                continue
            label = row[0] if len(row) > 0 else None
            props = row[1] if len(row) > 1 else None
            entity_type_col = row[5] if len(row) > 5 else None

            # Normalize: label may be None / "" for unlabeled indexes.
            # props is typically a list of strings.
            prop_list: List[str] = []
            if isinstance(props, (list, tuple)):
                prop_list = [str(p) for p in props]
            elif isinstance(props, str):
                prop_list = [props]

            is_edge_index = False
            if isinstance(entity_type_col, str):
                is_edge_index = entity_type_col.upper().startswith("RELAT")

            # Edge index on AGGREGATED?
            if (
                is_edge_index
                and isinstance(label, str)
                and label.upper() == "AGGREGATED"
            ):
                aggregated_indexes.append(
                    f"({label} ON {prop_list})"
                )
                continue

            # Node index on URN.
            if "urn" in prop_list:
                if label:
                    labeled_urn.append(str(label))
                else:
                    unlabeled_urn = True

        if labeled_urn or unlabeled_urn or aggregated_indexes:
            logger.info(
                "Index health on %s: labeled_urn=%d (%s), "
                "unlabeled_urn=%s, aggregated_edge_indexes=%d (%s)",
                self._graph_name,
                len(labeled_urn),
                ",".join(sorted(set(labeled_urn))[:8])
                + ("..." if len(set(labeled_urn)) > 8 else ""),
                "present" if unlabeled_urn else "MISSING",
                len(aggregated_indexes),
                "; ".join(aggregated_indexes) or "none",
            )
        else:
            logger.warning(
                "Index health on %s: NO URN or AGGREGATED indexes detected. "
                "Aggregation will scan every node on every MERGE/MATCH — "
                "this is the 200%% CPU configuration. Verify "
                "_initialize_indices ran and the FalkorDB version supports "
                "the CREATE INDEX syntax in use.",
                self._graph_name,
            )

        if not unlabeled_urn:
            # Labeled-only is a fully supported strategy: every hot path
            # (ancestor chains, node directory, apply MERGEs, the
            # incremental write hook, on-demand reads) anchors on the
            # per-label URN indexes. Health depends only on whether every
            # ontology label is covered — warn on GAPS, not on the
            # server lacking unlabeled-index support.
            entity_levels: Dict[str, int] = getattr(self, "_entity_type_levels", None) or {}
            expected: set = set()
            for lbl in entity_levels:
                expected.update(self._alias_entity_types([lbl]))
            have = set(labeled_urn)
            missing = sorted(l for l in expected if l not in have)
            if missing:
                logger.warning(
                    "Index health on %s: no unlabeled URN index (server "
                    "does not support it) and %d ontology label(s) lack a "
                    "URN index: %s. Queries anchored on those labels will "
                    "scan — run ensure_indices / retrigger aggregation to "
                    "create them.",
                    self._graph_name, len(missing), ", ".join(missing[:8]),
                )
            else:
                logger.info(
                    "Index health on %s: labeled-only strategy active "
                    "(server lacks unlabeled-index support; every ontology "
                    "label has a URN index — job hot paths are index-"
                    "driven; bounded visible-set reads may still issue "
                    "single-scan queries).",
                    self._graph_name,
                )

    def _ancestors_cache_key(self) -> str:
        """Return the Redis Hash key for ancestor chains in this graph,
        scoped by the resolved containment-types fingerprint.

        Different containment configurations resolve to different
        ancestor chains for the same URN, so they must live in
        different cache namespaces. Without this scoping, a prior job
        that ran with empty ``containment_edge_types`` would cache
        ``"[]"`` for every URN and every subsequent job (with proper
        types) would silently see cache hits and produce only
        leaf-to-leaf AGGREGATED edges instead of propagating up the
        containment tree.

        The fingerprint is a short SHA1 over the sorted, upper-cased
        type names. Empty / unset → a stable empty-set fingerprint
        that flat-graph aggregations reuse safely. Identical
        configurations (across jobs, across caller paths) reuse the
        same key — full intra- and cross-job caching preserved.

        ``v2``: entries written before it include ``"[]"`` for urns the walk
        failed on, and the hash's TTL is re-armed on every write, so they
        never expired. A new key abandons them; the ``:ancestors:*`` sweeps
        still match it.

        A MAPPED identity (``id`` …) gets its own namespace too: chains read
        under ``urn`` alone left out every unstamped ancestor, and they must
        not answer a read that can now see them. Unmapped keys are unchanged.
        """
        import hashlib

        types = getattr(self, "_resolved_containment_types", None) or set()
        if not isinstance(types, (set, frozenset, list, tuple)):
            types = set()
        normalised = ",".join(sorted(t.upper() for t in types))
        digest = hashlib.sha1(normalised.encode("utf-8")).hexdigest()[:12]
        ident = self._identity_property()
        suffix = f":id={ident}" if _identity_mapped(ident) else ""
        return f"{self._cache_ns}:ancestors:v2:{digest}{suffix}"

    async def _get_ancestor_chain(self, urn: str) -> List[str]:
        """Get pre-computed ancestor chain from Redis Hash, or compute + cache it.

        Returns list of URNs from immediate parent to root (ordered).
        The cache key includes a containment-types fingerprint so a
        change to the resolved containment configuration cannot return
        a stale chain from a prior config (see ``_ancestors_cache_key``).
        """
        cache_key = self._ancestors_cache_key()
        try:
            raw = await self._redis.execute_command("HGET", cache_key, urn)
            if raw:
                return json.loads(raw)
        except Exception:
            pass

        # Cache miss — compute from graph and store
        ancestors = await self._compute_ancestor_chain(urn)
        if ancestors is None:
            # The walk could not answer. Callers keep their list, but "[]"
            # cached here would read as "a root" for the hash's lifetime.
            return []
        try:
            await self._redis.execute_command(
                "HSET", cache_key, urn, json.dumps(ancestors)
            )
            # TTL so the ancestors hash stays evictable (see _cache_urn_label).
            await self._redis.expire(cache_key, self._ancestor_cache_ttl())
        except Exception as e:
            logger.debug(f"Failed to cache ancestor chain for {urn}: {e}")
        return ancestors

    async def _compute_ancestor_chain(self, urn: str) -> Optional[List[str]]:
        """Single Cypher query to walk containment edges upward (1 query instead of N).

        Variable-length depth bound is the number of entity-type levels
        in the resolved ontology (clamped to a 10 floor for safety on
        cold caches). This is tighter and more correct than the legacy
        hardcoded ``*1..10`` for shallow ontologies, and extends to
        deeper ones without code edits.

        ``None`` when the walk could not answer (never ``[]``, a root).
        """
        # Delegates to the label-driven bulk path — the previous
        # unlabeled ``WHERE child.urn = $urn`` was a full node scan per
        # call on servers without unlabeled-index support.
        chains = await self._compute_ancestor_chains_bulk_cypher([urn])
        return chains.get(urn)

    async def _compute_and_store_ancestors_bulk(
        self,
        urns: List[str],
        *,
        deadline: Optional[float] = None,
        pressure: Optional["_ReadPressure"] = None,
    ) -> Dict[str, List[str]]:
        """Compute and cache ancestor chains for multiple URNs at once.

        Uses Redis pipeline for batch HGET/HSET and a single bulk Cypher
        (``UNWIND $urns AS u``) to compute every missing chain in one
        round-trip per chunk, eliminating the per-URN compile + send +
        receive overhead that previously dominated this path on large
        outer batches. Cache namespace is scoped by containment-types
        fingerprint (see ``_ancestors_cache_key``) so a config change
        cannot leak stale chains from a prior configuration.

        On bulk-Cypher failure, falls back to the per-URN path with
        bounded concurrency so a single planner hiccup doesn't fail the
        whole outer batch.

        A URN the walk could not answer is ABSENT from the result and is
        not cached: every reader takes ``[]`` for a root. ``deadline`` and
        ``pressure`` put the walk on an aggregated read's clock (see
        ``_compute_ancestor_chains_bulk_cypher``).
        """
        cache_key = self._ancestors_cache_key()
        result: Dict[str, List[str]] = {}

        if not urns:
            return result

        # First, try to fetch all from cache in one pipeline
        result = await self._cached_ancestor_chains(urns)
        missing_urns = [u for u in urns if u not in result]

        if missing_urns:
            try:
                computed = await self._compute_ancestor_chains_bulk_cypher(
                    missing_urns, deadline=deadline, pressure=pressure,
                )
            except Exception as exc:
                # A shed means "ask again in a moment". Asking once per urn
                # instead would multiply one refusal by up to a thousand.
                if _is_load_shed(exc):
                    raise
                logger.warning(
                    "Bulk ancestor Cypher failed for %d urns (%s); "
                    "falling back to per-URN computation.",
                    len(missing_urns), exc,
                )
                _MAX_ANCESTOR_CONCURRENCY = 4
                sem = asyncio.Semaphore(_MAX_ANCESTOR_CONCURRENCY)

                async def _compute_with_sem(urn: str) -> tuple[str, Optional[list]]:
                    async with sem:
                        try:
                            return urn, await self._compute_ancestor_chain(urn)
                        except Exception as e:
                            logger.warning(
                                "Failed to compute ancestor chain for %s: %s", urn, e,
                            )
                            return urn, None

                pairs = await asyncio.gather(
                    *(_compute_with_sem(u) for u in missing_urns),
                )
                computed = {u: chain for u, chain in pairs if chain is not None}

            # Only what the walk ANSWERED is returned and cached.
            result.update(computed)

            # Batch-store all computed chains in one pipeline.
            #
            # The cache is an OPTIMIZATION, never a hard dependency. There is no
            # cache client when CACHE_REDIS_URL is unset OR when the dedicated
            # cache Redis is simply DOWN (``build_cache_client`` returns None by
            # construction — it never co-locates the cache on FalkorDB). Guard
            # the write: this line used to raise AttributeError on a None client
            # and, because the raise escaped the whole method, it THREW AWAY the
            # chains that had just been computed successfully above. Callers saw
            # `truncated: ancestors_failed` and a trace with NO containment tree
            # — i.e. a cache outage silently broke the graph read path, the exact
            # inverse of the decoupling's intent.
            if self._redis is not None and computed:
                store_pipe = self._redis.pipeline(transaction=False)
                for u, chain in computed.items():
                    store_pipe.execute_command(
                        "HSET", cache_key, u, json.dumps(chain),
                    )
                # TTL so the ancestors hash stays evictable (see _cache_urn_label).
                store_pipe.expire(cache_key, self._ancestor_cache_ttl())
                try:
                    await store_pipe.execute()
                except Exception as e:
                    logger.debug(f"Failed to batch-store ancestor chains: {e}")

        return result

    def _ancestor_cache_ttl(self) -> int:
        return int(os.getenv("FALKORDB_ANCESTOR_CACHE_TTL_S", "604800"))  # 7d

    async def _cached_ancestor_chains(self, urns: List[str]) -> Dict[str, List[str]]:
        """The chain hash's entries for ``urns``, in one pipelined read.
        Empty when the cache cannot be read; an entry that does not parse is
        a miss."""
        cache_key = self._ancestors_cache_key()
        try:
            pipe = self._redis.pipeline(transaction=False)
            for u in urns:
                pipe.execute_command("HGET", cache_key, u)
            cached = await pipe.execute()
        except Exception:
            return {}
        out: Dict[str, List[str]] = {}
        for u, raw in zip(urns, cached):
            if raw:
                try:
                    out[u] = json.loads(raw)
                except Exception:
                    pass
        return out

    async def _compute_ancestor_chains_bulk_cypher(
        self,
        urns: List[str],
        *,
        deadline: Optional[float] = None,
        pressure: Optional["_ReadPressure"] = None,
    ) -> Dict[str, List[str]]:
        """Compute ancestor chains for many URNs in a single Cypher.

        Preserves the longest-path semantics of
        ``_compute_ancestor_chain``: each URN's chain is the ordered
        ``[parent, grandparent, ...]`` along the longest containment
        path, matching what callers that depend on parent-before-
        grandparent ordering already expect.

        Internally chunked to bound the per-query parameter size; the
        planner sees one set of bound variables per chunk and only one
        round-trip is paid per chunk regardless of how many URNs miss
        the cache. This is the fix for the per-URN scan amplification
        documented in the aggregation hardening plan.

        Only urns the query returned a row for are in the result; an absent
        urn is UNKNOWN (its bucket failed, or no row came back), never a
        root. A root still comes back as a row, with chain ``[]``.

        The query climbs at most ``_containment_hop_bound()`` hops — 16 for
        folders nested in folders — and a chain cut there filed a deep row
        "outside the view" and lost its roll-ups. A chain that long is now
        walked on from its topmost ancestor until it ends, O(depth / bound)
        more queries, without changing the bound the materializer shares.

        ``deadline`` is an aggregated read's wall clock: each bucket query's
        budget is capped by what is left of it, and a bucket it no longer
        fits is not queried — its urns are unknown, and the loss is recorded
        on ``pressure`` as a ``timeout``. A bucket query that FAILED is
        recorded there too: the roll-ups its chains would resolve are lost.
        A urn that simply has no row, or sits in a residue left unscanned, is
        not a failure and marks nothing; marking it would pin every such
        answer to the negative TTL.

        Where the key's board helpers are trusted for these containment types
        (``_stored_counts``), only the upward paths that can be the longest are
        built and sorted, not every prefix of every path: those that end at the
        hop bound, at a root (``gxPc = 0``), or at an entity already on the path
        (a containment cycle: FalkorDB walks no further from an entity it comes
        back to). The longest path always ends one of those ways, so the chain
        is the same. Not on a read with a clock: the helpers' stamp is a query
        its clock does not bound.
        """
        out: Dict[str, List[str]] = {}
        if not urns:
            return out

        containment = list(self._get_containment_edge_types())
        if not containment:
            # Flat graph — no ancestors for any URN.
            return {u: [] for u in urns}

        containment_cypher = "|".join(_sanitize_label(t) for t in containment)
        max_depth = self._containment_hop_bound()
        maximal = deadline is None and await self._stored_counts(containment)

        # Keep parameter lists bounded so a single misconfigured outer
        # batch (e.g. 10k URNs) doesn't generate a single oversized
        # query plan that itself spikes provider CPU. The default is tuned
        # to cut per-page round-trips (each page resolves ~2×batch_size URNs);
        # override via FALKORDB_ANCESTOR_CHUNK_SIZE.
        chunk_size = int(os.getenv("FALKORDB_ANCESTOR_CHUNK_SIZE", "2000"))

        # LABEL-DRIVEN anchoring. An unlabeled ``MATCH (child) WHERE
        # child.urn IN $urns`` is a FULL node scan per chunk on FalkorDB
        # versions without unlabeled-index support (observed: 1776-urn
        # chunk timing out on a 1M-node graph, then degrading to 1776
        # per-URN full scans). Every ontology label has a URN index, so
        # each chunk is classified per label (indexed IN lookups) and
        # the path expansion anchors on ``(child:Label)`` — index seeks
        # end to end. URNs the query returns no row for are left out of
        # the result: unknown, never a root.
        ident = self._identity_property()

        def _chain_cypher(label_clause: str, maximal: bool = False) -> str:
            # ``maximal``: only the paths that end at the hop bound, at a root, or at an entity
            # already on the path (the walk goes no further from it) — and each urn's own
            # stored parent count, ``pc``, which tells a root from a urn none of whose paths did.
            keep = (f"WHERE length(path) = {max_depth} OR a.gxPc = 0 "
                    "OR a IN nodes(path)[0..length(path)] " if maximal else "")
            return (
                f"MATCH (child{label_clause}) WHERE {_ident_match(ident, 'child', 'urns')} "
                f"OPTIONAL MATCH path = (child)<-[:{containment_cypher}*1..{max_depth}]-(a) {keep}"
                f"WITH {_ident_of(ident, 'child')} AS u, {'child.gxPc AS pc, ' if maximal else ''}"
                f"     [n IN nodes(path)[1..] | {_ident_of(ident, 'n')}] AS chain_candidate, "
                "     coalesce(length(path), 0) AS plen "
                "ORDER BY u, plen DESC "
                f"WITH u, {'pc, ' if maximal else ''}collect(chain_candidate) AS candidates "
                f"RETURN u, coalesce(candidates[0], []) AS chain{', pc' if maximal else ''}"
            )

        async def _walk(batch: List[str]) -> Dict[str, List[str]]:
            walked: Dict[str, List[str]] = {}
            for i in range(0, len(batch), chunk_size):
                chunk = batch[i : i + chunk_size]
                # Bucket via the urn→label cache (per-label bootstrap on miss)
                # instead of the previous per-label MEMBERSHIP query + chain
                # query run SEQUENTIALLY per ontology label (2·L round trips
                # per chunk — the dominant sequential amplifier of trace
                # hydration). One chain query per non-empty bucket, GATHERED;
                # the unresolved-label residue keeps the unlabeled fallback.
                buckets = await self._label_buckets(chunk)

                async def _chain_for(label: str, bucket: List[str]) -> list:
                    if not label and len(bucket) > _ANCESTOR_UNLABELED_MAX:
                        logger.warning(
                            "ancestor chains: %d urns have no resolved label; "
                            "left unknown rather than scanned for",
                            len(bucket),
                        )
                        return []
                    if _read_spent(deadline):
                        if pressure is not None:
                            pressure.degrade("timeout")
                        return []
                    clause = f":{label}" if label else ""
                    try:
                        res = await self._ro_query(
                            _chain_cypher(clause, maximal), params={"urns": bucket},
                            timeout=_within(self._READ_TIMEOUT, deadline), op="trace.chains",
                        )
                        rows = list(res.result_set or [])
                        # A urn with parents whose paths none ended so: its stored count is wrong
                        # (drift the hourly check has yet to find). Asked again as before.
                        doubted = {_identity_str(r[0]) for r in rows if maximal and not r[1] and r[2] != 0}
                        if doubted:
                            again = await self._ro_query(
                                _chain_cypher(clause), params={"urns": [u for u in bucket if u in doubted]},
                                timeout=_within(self._READ_TIMEOUT, deadline), op="trace.chains",
                            )
                            rows = [r for r in rows if _identity_str(r[0]) not in doubted]
                            rows += again.result_set or []
                        return rows
                    except Exception as exc:
                        if _is_load_shed(exc):
                            raise   # "ask again in a moment", not "these are unknown"
                        logger.warning(
                            "ancestor chain bucket (%s, %d urns) failed: %s",
                            label or "<unlabeled>", len(bucket), exc,
                        )
                        if pressure is not None:
                            pressure.degrade(_lost_batch_kind(exc))
                        return []

                for rows in await asyncio.gather(*[
                    _chain_for(lbl, bucket) for lbl, bucket in buckets
                ]):
                    for row in rows:
                        # Drop None entries (node lacked an identity) so
                        # callers don't defend against them.
                        u = _identity_str(row[0])
                        if u is not None:
                            walked[u] = [
                                _identity_str(c) for c in (row[1] or []) if c
                            ]
            return walked

        out = await _walk(urns)
        # A chain as long as the hop bound may have been cut there: walk on
        # from its topmost ancestor, taking that ancestor's cached chain
        # whole when there is one, until a segment comes back shorter. Only
        # the materializer breaks containment cycles, so a repeated node
        # ends the walk (every ancestor is then in the chain), and a chain
        # still going at _ANCESTOR_CHAIN_HOP_CAP is unknown, never a root.
        cut = {u: c for u, c in out.items() if len(c) >= max_depth}
        while cut:
            tops = list(dict.fromkeys(c[-1] for c in cut.values()))
            whole = await self._cached_ancestor_chains(tops)
            above = {**await _walk([t for t in tops if t not in whole]), **whole}
            for u, chain in list(cut.items()):
                del cut[u]
                top = chain[-1]
                if top not in above:
                    del out[u]              # the walk above it failed: unknown
                    continue
                seen, ext = {u, *chain}, []
                for a in above[top]:
                    if a in seen:
                        break               # a containment cycle closes here
                    seen.add(a)
                    ext.append(a)
                out[u] = chain = chain + ext
                if top in whole or len(ext) < max_depth:
                    continue
                if len(chain) >= _ANCESTOR_CHAIN_HOP_CAP:
                    del out[u]
                    continue
                cut[u] = chain
        return out

    # ------------------------------------------------------------------ #
    # Batch-level materialization (used by materialize_aggregated_edges_batch)
    # ------------------------------------------------------------------ #

    # Max ancestor pairs per Cypher UNWIND+MERGE call.  Each input edge
    # fans out to ~4 ancestor pairs (s_chain × t_chain), so 5000 input
    # edges produce ~20K pairs.  A single MERGE with 20K items + REDUCE
    # exceeds FalkorDB's 3s socket_timeout.  500 pairs keeps each call
    # well under 1s while still being 500× fewer round-trips than the
    # old per-edge approach. This is the *ceiling*; the per-graph
    # adaptive sizer (``_aggregation_sub_batch_size``) shrinks toward
    # ``_MERGE_SUB_BATCH_MIN`` when MERGE latency creeps past
    # ``_MERGE_SUB_BATCH_TARGET_HIGH_S`` (AIMD), and grows back toward
    # the ceiling after a run of healthy sub-batches.
    _MERGE_SUB_BATCH_SIZE = 500
    _MERGE_SUB_BATCH_MIN = 50
    _MERGE_SUB_BATCH_TARGET_HIGH_S = 2.0
    _MERGE_SUB_BATCH_TARGET_LOW_S = 0.8
    _MERGE_SUB_BATCH_GROW_AFTER = 5
    _MERGE_SUB_BATCH_GROW_STEP = 100

    # UNWIND batch size for bulk-CREATE. FalkorDB's documented best
    # practice is 10k–50k rows per UNWIND: large batches amortize the
    # parser/planner overhead, and CREATE is O(1) per row so larger
    # batches don't widen the per-row variance. The layered-lineage
    # importer uses 2000 because its writes are MERGE-on-node (which is
    # more variance-prone); our path is CREATE-on-relationship, which
    # tolerates and benefits from the higher number.
    _BULK_CREATE_BATCH_SIZE = _BULK_CREATE_BATCH_DEFAULT
    _BULK_WIPE_BATCH_SIZE = 50000    # cursored DELETE chunk for AGGREGATED wipe

    async def _wipe_aggregated_edges(
        self,
        *,
        should_cancel: Optional[Callable[[], bool]] = None,
    ) -> int:
        """Drop all :AGGREGATED edges on the projection graph in cursored chunks.

        Returns the total number of edges deleted. Each chunk is bounded so
        a single statement can't exceed the write timeout on a graph with
        millions of AGGREGATED edges; the loop converges when a chunk
        deletes zero rows.

        Short-circuits with a single cheap existence probe before issuing
        any DELETE — on a fresh graph (first bulk rebuild ever), this
        saves the millisecond-scale empty-DELETE round-trip; more
        importantly, on a graph where AGGREGATED happens to already be
        empty, the probe returns instantly and we don't pay any wipe
        time at all.
        """
        probe = await self._proj_query(
            "MATCH ()-[r:AGGREGATED]->() RETURN r LIMIT 1"
        )
        if not (probe.result_set or []):
            logger.info(
                "Bulk wipe AGGREGATED on %s: graph has no AGGREGATED edges, "
                "skipping wipe phase.", self._graph_name,
            )
            return 0

        total_deleted = 0
        while True:
            if should_cancel is not None and should_cancel():
                from backend.app.services.aggregation.cancel import JobCancelled
                from datetime import datetime, timezone
                raise JobCancelled(
                    job_id="<bulk-wipe-cancel>",
                    observed_at=datetime.now(timezone.utc).isoformat(),
                )
            res = await self._proj_query(
                "MATCH ()-[r:AGGREGATED]->() "
                f"WITH r LIMIT {self._BULK_WIPE_BATCH_SIZE} "
                "DELETE r RETURN count(r) AS n"
            )
            n = 0
            if res.result_set:
                first = res.result_set[0]
                n = (first[0] if first else 0) or 0
            total_deleted += int(n)
            if n == 0:
                break
            logger.info(
                "Bulk wipe AGGREGATED on %s: chunk deleted %d (running total %d)",
                self._graph_name, n, total_deleted,
            )
        return total_deleted

    async def _purge_aggregated_idempotency_namespace(self) -> None:
        """Drop all Redis SADD members tracking AGGREGATED edge contributors.

        Required before a bulk rebuild — stale members from a prior attempt
        would inflate weights or carry stale contributor edge_ids forward
        into the rebuilt graph.
        """
        pattern = f"{self._agg_members_prefix()}:*"
        cursor: int = 0
        deleted = 0
        try:
            while True:
                reply = await self._redis.execute_command(
                    "SCAN", cursor, "MATCH", pattern, "COUNT", 1000,
                )
                # python-redis returns (cursor, [keys]); both may be bytes.
                next_cursor, keys = reply[0], reply[1]
                if isinstance(next_cursor, (bytes, bytearray)):
                    next_cursor = int(next_cursor)
                else:
                    next_cursor = int(next_cursor)
                if keys:
                    pipe = self._redis.pipeline(transaction=False)
                    for k in keys:
                        pipe.delete(k)
                    await pipe.execute()
                    deleted += len(keys)
                cursor = next_cursor
                if cursor == 0:
                    break
        except Exception as exc:
            logger.warning(
                "Idempotency namespace purge failed on %s (continuing — stale "
                "members may inflate the first incremental edge's weight): %s",
                self._graph_name, exc,
            )
            return
        if deleted:
            logger.info(
                "Purged %d Redis agg_members keys on %s before bulk rebuild.",
                deleted, self._graph_name,
            )

    async def _label_buckets(
        self, urns: List[str],
    ) -> List[Tuple[str, List[str]]]:
        """Group URNs by their sanitized node label so every anchor can
        be label-qualified into a per-label URN-index SEEK. This build
        has no label-less URN index, so an unlabeled ``WHERE n.urn IN
        $list`` anchor is a FULL node/relation scan with per-row IN-list
        membership — observed live at 4-9s per query on a 2M-node graph
        (and timing out the stored aggregated read entirely). The ``""``
        bucket collects URNs whose label could not be resolved; callers
        keep the unlabeled pattern for that (bounded) residue."""
        uniq = list(dict.fromkeys(u for u in urns if u))
        if not uniq:
            return []
        try:
            labels = await self._resolve_urn_labels_bulk(uniq)
        except Exception as exc:
            if _is_load_shed(exc):
                raise   # the unlabeled fallback is a full scan: more load
            logger.debug("label bucketing failed (%s) — unlabeled fallback", exc)
            return [("", uniq)]
        buckets: Dict[str, List[str]] = {}
        for u in uniq:
            buckets.setdefault(labels.get(u) or "", []).append(u)
        return sorted(buckets.items())

    async def _resolve_urn_labels_bulk(
        self, urns: List[str],
    ) -> Dict[str, Optional[str]]:
        """Resolve URN → sanitized-label for many URNs at once.

        First consults the Redis URN→label cache populated as a side
        effect of node upserts / get_node calls. For misses, falls back
        to a single bulk Cypher querying labels for the missing URNs
        (one round-trip regardless of miss count). Caches results back
        to Redis for subsequent calls.

        Returns dict with every input URN as a key; the value is
        ``None`` when the URN's label could not be resolved (caller
        routes through the unlabeled fallback CREATE path for these).
        """
        out: Dict[str, Optional[str]] = {}
        if not urns:
            return out

        label_key = self._urn_label_key()
        missing: List[str] = []

        try:
            pipe = self._redis.pipeline(transaction=False)
            for u in urns:
                pipe.hget(label_key, u)
            raws = await pipe.execute()
            for u, raw in zip(urns, raws):
                if raw is None:
                    missing.append(u)
                else:
                    lbl = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
                    out[u] = _sanitize_label(lbl)
        except Exception:
            missing = list(urns)

        if missing:
            try:
                # Cache-miss bootstrap via PER-LABEL index seeks. The
                # previous single unlabeled ``WHERE n.urn IN $urns`` scan
                # was itself the bottleneck it tried to avoid: on builds
                # without a label-less URN index it is a FULL node scan —
                # observed timing out on a 2M-node graph, which then
                # dumped every reader into the unlabeled slow path
                # (cold-cache chicken-and-egg: resolving labels needed a
                # label). Enumerating the graph's few observed labels and
                # seeking each label's URN index turns the bootstrap into
                # K index-driven queries; the startup warmup caps out at
                # 200k nodes per label, so big graphs ALWAYS hit this
                # path for most of their nodes.
                rows: list = []
                ident = self._identity_property()
                try:
                    lbl_res = await self._ro_query(
                        "CALL db.labels() YIELD label RETURN label",
                        timeout=5.0,
                    )
                    observed = [
                        str(r[0]) for r in (lbl_res.result_set or [])
                        if r and r[0] and not str(r[0]).startswith("_")
                    ]
                except Exception as exc:
                    if _is_load_shed(exc):
                        raise
                    observed = []
                if observed:
                    unresolved = list(missing)
                    for lbl in observed:
                        if not unresolved:
                            break
                        safe = _sanitize_label(lbl)
                        res = await self._ro_query(
                            f"MATCH (n:{safe}) WHERE {_ident_match(ident, 'n', 'urns')} "
                            f"RETURN {_ident_of(ident, 'n')} AS u",
                            params={"urns": unresolved},
                        )
                        hit = {
                            _identity_str(r[0]) for r in (res.result_set or []) if r and r[0]
                        }
                        rows.extend([u, lbl] for u in hit)
                        if hit:
                            unresolved = [u for u in unresolved if u not in hit]
                    res = type("R", (), {"result_set": rows})()
                else:
                    # Label enumeration unavailable — legacy single scan.
                    res = await self._ro_query(
                        f"MATCH (n) WHERE {_ident_match(ident, 'n', 'urns')} "
                        f"RETURN {_ident_of(ident, 'n')} AS u, labels(n)[0] AS label",
                        params={"urns": missing},
                    )
                # The cache is an OPTIMIZATION, never a hard dependency. Resolve
                # the result FIRST, then write the cache only if a client exists.
                # This pipeline used to be opened BEFORE the loop, so a None
                # client (unset CACHE_REDIS_URL, or the dedicated cache Redis
                # simply DOWN — build_cache_client returns None by construction)
                # raised before ``out`` was ever populated. That threw away labels
                # which had resolved perfectly well and pushed the caller into the
                # unlabeled-MATCH fallback — i.e. a FULL NODE SCAN, the
                # 4-9s-on-2M-nodes antipattern this very cache exists to avoid.
                # A cache outage must not knock every label lookup off its index.
                resolved_labels: List[Tuple[str, str]] = []
                for row in res.result_set or []:
                    urn, label = _identity_str(row[0]), row[1]
                    if urn is None:
                        continue
                    if label:
                        safe = _sanitize_label(label)
                        out[urn] = safe
                        resolved_labels.append((urn, safe))
                    else:
                        out[urn] = None
                if resolved_labels and self._redis is not None:
                    try:
                        store_pipe = self._redis.pipeline(transaction=False)
                        for urn, safe in resolved_labels:
                            store_pipe.hset(label_key, urn, safe)
                        await store_pipe.execute()
                    except Exception:
                        pass
            except Exception as exc:
                # A shed means "ask again in a moment". Falling back to the
                # unlabeled MATCH would answer it with a full node scan.
                if _is_load_shed(exc):
                    raise
                logger.warning(
                    "Bulk URN label resolution failed for %d URNs (will fall "
                    "back to unlabeled MATCH for these): %s",
                    len(missing), exc,
                )

        for u in urns:
            out.setdefault(u, None)
        return out

    async def _ensure_label_urn_indexes(self, labels: Set[str]) -> None:
        """Create per-label URN indexes for every label that will be
        matched during bulk-CREATE. Idempotent — best-effort on failure.

        Mirrors the pattern in the layered-lineage importer — indexes go in
        BEFORE any writes so every MATCH/CREATE row is an index seek.
        """
        if not labels:
            return
        _init_timeout = float(os.getenv("FALKORDB_INIT_TIMEOUT", "3"))
        for label in labels:
            try:
                # Through ``_proj_query``, not the raw client: that wrapper is
                # where the write semaphore, the quiesce gate and the
                # server-side timeout live. Going around it meant this DDL
                # kept firing at a node the rest of the pipeline had already
                # been told to back off from, and with no server-side deadline
                # at all — an abandoned statement burned FalkorDB CPU with
                # nothing left waiting on it.
                await self._proj_query(
                    f"CREATE INDEX FOR (n:{_sanitize_label(label)}) ON (n.urn)",
                    timeout=_init_timeout,
                )
            except Exception:
                pass  # already exists or unsupported

    async def _warmup_urn_label_cache_for_aggregation(self) -> None:
        """Pre-populate the Redis URN→label cache via one labeled scan
        per label in the graph.

        This is the Phase 1.8 fix for the write-side timeout fire on
        `sol_xlarge_test2`. Without warmup, `_resolve_urn_labels_bulk`
        falls back to a single unlabeled bulk Cypher
        (``MATCH (n) WHERE n.urn IN $urns ...``) on every cache miss.
        On a multi-million-node graph without an unlabeled URN index,
        that single Cypher can exceed the 5s read timeout and return
        no rows — leaving every URN in the missing list mapped to
        ``None``, which previously routed pairs to the (now-removed)
        unlabeled-fallback CREATE that scanned per row and busted the
        write timeout.

        With warmup, the cache is hot for every legitimately-labeled
        node BEFORE Phase C runs. Per-label scans use the per-label
        URN index (already created in ``_initialize_indices`` /
        ``_ensure_label_urn_indexes``), so each scan is index-assisted
        and fast. URNs still unresolved after warmup are genuinely
        label-less (legacy MERGE residue) or missing nodes; Phase 1.8
        drops those pairs with a count + sample warning rather than
        scanning forever.
        """
        try:
            res = await asyncio.wait_for(
                self._proj.ro_query("CALL db.labels() YIELD label RETURN label", {}),
                timeout=2.0,
            )
        except Exception as exc:
            logger.info(
                "URN→label warmup on %s: CALL db.labels() unavailable (%s); "
                "skipping warmup. _resolve_urn_labels_bulk will run its "
                "fallback Cypher on cache miss.",
                self._graph_name, exc,
            )
            return

        labels: List[str] = []
        for row in (res.result_set or []):
            if row and row[0]:
                lbl = row[0].decode("utf-8") if isinstance(row[0], (bytes, bytearray)) else str(row[0])
                if lbl.startswith("_"):
                    continue  # system-internal labels carry no URNs
                labels.append(lbl)
        if not labels:
            return

        label_key = self._urn_label_key()
        t_start = time.monotonic()
        total_cached = 0

        # Per-label hard cap to bound memory + cache size on huge labels.
        # ``layered_lineage_perf_xlarge`` style graphs sit well below this, and
        # any label with >200k nodes likely doesn't benefit from a full
        # cache pre-warm anyway (the per-label index seek at lookup time
        # is already fast).
        per_label_cap = int(os.getenv("FALKORDB_URN_LABEL_WARMUP_PER_LABEL_CAP", "200000"))
        per_label_timeout = float(os.getenv("FALKORDB_URN_LABEL_WARMUP_TIMEOUT_S", "30"))

        # CONTAINER-FIRST (BFS-priority) warm: the canvas opens at the
        # roots and expands container-by-container, so the nodes every
        # early request resolves are the CONTAINERS — and there are only
        # thousands of them even on a 2M-node graph. The stored
        # :AGGREGATED endpoints ARE that working set by construction
        # (every rollup endpoint is a container the canvas can show), and
        # the relation-anchored scan carries the labels along — no
        # dependence on denormalized properties (childCount proved
        # unpopulated on real import paths). The per-label fill passes
        # below top up to the cap; HSET idempotency dedupes the overlap.
        try:
            prio_pipe = self._redis.pipeline(transaction=False)
            prio_count = 0
            for prio_cypher in (
                f"MATCH (s)-[r:AGGREGATED]->() "
                f"RETURN DISTINCT s.urn, labels(s)[0] LIMIT {per_label_cap}",
                f"MATCH ()-[r:AGGREGATED]->(t) "
                f"RETURN DISTINCT t.urn, labels(t)[0] LIMIT {per_label_cap}",
            ):
                pr = await asyncio.wait_for(
                    self._proj.ro_query(prio_cypher, {}),
                    timeout=per_label_timeout,
                )
                for row in (pr.result_set or []):
                    if row and row[0] and row[1]:
                        urn = row[0]
                        if isinstance(urn, (bytes, bytearray)):
                            urn = urn.decode("utf-8")
                        prio_pipe.hset(
                            label_key, urn, _sanitize_label(str(row[1])),
                        )
                        prio_count += 1
            if prio_count:
                await prio_pipe.execute()
                total_cached += prio_count
                logger.info(
                    "URN→label warmup on %s: container-priority pass cached "
                    "%d rollup-endpoint entries.",
                    self._graph_name, prio_count,
                )
        except Exception as exc:
            logger.debug(
                "URN→label warmup on %s: container-priority pass failed "
                "(%s) — per-label fill only.", self._graph_name, exc,
            )

        for label in labels:
            safe = _sanitize_label(label)
            rows: list = []
            remaining = per_label_cap - len(rows)
            if remaining > 0:
                try:
                    lr = await asyncio.wait_for(
                        self._proj.ro_query(
                            # Under a mapped identity, the unstamped nodes too:
                            # a lookup that misses this cache is a whole-graph scan.
                            f"MATCH (n:{safe}) RETURN {_ident_of(self._identity_property(), 'n')} "
                            f"LIMIT {remaining}",
                            {},
                        ),
                        timeout=per_label_timeout,
                    )
                    rows.extend(lr.result_set or [])
                except Exception as exc:
                    logger.warning(
                        "URN→label warmup on %s: scan for label %r failed (%s); "
                        "skipping. Pairs with %s-labeled endpoints may still hit "
                        "the resolver fallback Cypher.",
                        self._graph_name, label, exc, label,
                    )
            if not rows:
                continue

            pipe = self._redis.pipeline(transaction=False)
            count = 0
            for row in rows:
                urn = row[0]
                if isinstance(urn, (bytes, bytearray)):
                    urn = urn.decode("utf-8")
                urn = _identity_str(urn)
                if not urn:
                    continue
                pipe.hset(label_key, urn, safe)
                count += 1
            try:
                await pipe.execute()
                total_cached += count
            except Exception as exc:
                logger.warning(
                    "URN→label warmup on %s: pipeline failed for label %r "
                    "(%d entries lost): %s",
                    self._graph_name, label, count, exc,
                )

        # TTL on the whole per-graph hash: the cache Redis runs
        # volatile-lru, which can ONLY evict keys that carry a TTL — a
        # TTL-less hash is unevictable and a fleet of warmed 2M-node
        # graphs would wedge the instance at maxmemory. Refreshed on
        # every warmup; idle graphs age out and the self-healing
        # bootstrap rebuilds them on first touch.
        try:
            ttl_s = int(os.getenv("FALKORDB_URN_LABEL_CACHE_TTL_S", "604800"))
            if ttl_s > 0:
                await self._redis.expire(label_key, ttl_s)
        except Exception:
            pass

        elapsed_ms = (time.monotonic() - t_start) * 1000
        logger.info(
            "URN→label warmup on %s: cached %d urn→label entries across "
            "%d labels in %.1fms",
            self._graph_name, total_cached, len(labels), elapsed_ms,
        )

    async def _estimate_lineage_edge_count(
        self, lineage_types: List[str],
    ) -> int:
        """Best-effort lineage-edge total WITHOUT a full-graph scan.

        Reads the graph stats the stats service already maintains
        (``{graph}:stats_cache``, written by ``get_stats``) and sums the
        counts for the resolved lineage types. Returns 0 when no cache is
        available — the caller treats 0 as "unknown" and drives progress
        off the processed-edge count instead of a percentage.
        """
        if not lineage_types or self._redis is None:
            return 0
        try:
            cached = await self._redis.get(f"{self._cache_ns}:stats_cache")
            if not cached:
                return 0
            data = json.loads(cached)
            counts = data.get("edgeTypeCounts") or {}
            wanted = {str(t).upper() for t in lineage_types}
            total = 0
            for t, c in counts.items():
                if str(t).upper() in wanted:
                    try:
                        total += int(c)
                    except (ValueError, TypeError):
                        continue
            return total
        except Exception:
            return 0

    async def _derive_lineage_types_from_cache(
        self, containment: List[str],
    ) -> List[str]:
        """Derive lineage edge types from cached graph stats (no scan).

        Only used when the caller supplied no explicit lineage whitelist —
        in practice the ontology always freezes lineage types onto the job,
        so this is a defensive fallback.
        """
        if self._redis is None:
            return []
        exclude = {str(c).upper() for c in (containment or [])} | {"AGGREGATED"}
        try:
            cached = await self._redis.get(f"{self._cache_ns}:stats_cache")
            if not cached:
                return []
            data = json.loads(cached)
            counts = data.get("edgeTypeCounts") or {}
            return [t for t in counts if str(t).upper() not in exclude]
        except Exception:
            return []


    async def _resolve_chain_levels(
        self,
        s_chain: List[str],
        t_chain: List[str],
        entity_levels: Dict[str, int],
        *,
        caller: str,
    ) -> Optional[Tuple[Dict[str, int], Dict[str, str]]]:
        """(urn → level, urn → label) for both ancestor chains via the
        urn→label cache — the level/label resolution SHARED by the write
        and delete hooks so their pair selection can never diverge.

        Returns ``None`` when the hook must DEFER to the batch pipeline: a
        partially-resolved chain silently yields non-canonical rep pairs
        (a missing middle label makes the "deepest rep" skip a level),
        polluting the boundary. No level map ⇒ empty maps (legacy mode)."""
        urn_levels: Dict[str, int] = {}
        urn_labels: Dict[str, str] = {}
        if not entity_levels:
            return urn_levels, urn_labels
        chain_urns = list(dict.fromkeys(s_chain + t_chain))
        # The urn→label cache records the graph's OBSERVED spellings;
        # the level map is keyed by DECLARED ontology ids. Re-key by
        # every observed spelling, or alias-variant sources resolve
        # zero levels and the hooks defer on every single write.
        levels_by_spelling: Dict[str, int] = {}
        for _lbl, _lv in entity_levels.items():
            for _sp in self._alias_entity_types([_lbl]):
                levels_by_spelling[str(_sp)] = _lv
            levels_by_spelling[_lbl] = _lv
        try:
            label_key = self._urn_label_key()
            label_pipe = self._redis.pipeline(transaction=False)
            for u in chain_urns:
                label_pipe.hget(label_key, u)
            rows = await label_pipe.execute()
            unresolved = 0
            for u, raw in zip(chain_urns, rows):
                if not raw:
                    unresolved += 1
                    continue
                lbl = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
                urn_labels[u] = lbl
                lvl = levels_by_spelling.get(lbl)
                if lvl is not None:
                    urn_levels[u] = lvl
            if unresolved:
                logger.debug(
                    "%s: %d chain member(s) not in the urn→label cache — "
                    "deferring to the batch pipeline.", caller, unresolved,
                )
                return None
        except Exception as exc:
            logger.warning("%s: level lookup failed: %s", caller, exc)
            return None
        return urn_levels, urn_labels

    async def _get_ancestor_dag_pair(
        self, source_urn: str, target_urn: str,
    ) -> Optional[Tuple[Dict[str, int], Dict[str, int], bool, bool]]:
        """Both endpoints' ancestor CLOSURES ({ancestor_or_self: depth})
        plus whether each endpoint is itself a container — the DAG input
        the shared pair rules run on. Multi-parent nodes keep every
        ancestry (the flat-chain walk collapsed them to one). Two bounded
        label-free queries: the endpoint profile (children count + depth,
        the WS3 shape) and the distinct-ancestor depth query. Returns
        None when containment types are unconfigured."""
        try:
            containment = list(self._get_containment_edge_types())
        except Exception:
            return None
        if not containment:
            return None
        c_pattern = "|".join(
            _sanitize_label(t) for t in self._alias_rel_types(containment)
        )
        hops = self._containment_hop_bound()
        urns = [source_urn, target_urn]
        prof = await self._ro_query(
            f"MATCH (n) WHERE n.urn IN $urns "
            f"OPTIONAL MATCH (n)-[:{c_pattern}]->(ch) "
            f"WITH n, count(ch) AS kids "
            f"OPTIONAL MATCH p = (a)-[:{c_pattern}*1..{hops}]->(n) "
            f"RETURN n.urn, kids, coalesce(max(length(p)), 0)",
            params={"urns": urns},
        )
        profile: Dict[str, Tuple[bool, int]] = {}
        for row in (prof.result_set or []):
            if row and row[0]:
                profile[str(row[0])] = (int(row[1] or 0) > 0, int(row[2] or 0))
        anc = await self._ro_query(
            f"MATCH (a)-[:{c_pattern}*1..{hops}]->(child) "
            f"WHERE child.urn IN $urns "
            f"WITH DISTINCT child.urn AS cu, a "
            f"OPTIONAL MATCH q = (r0)-[:{c_pattern}*1..{hops}]->(a) "
            f"RETURN cu, a.urn, coalesce(max(length(q)), 0)",
            params={"urns": urns},
        )
        closures: Dict[str, Dict[str, int]] = {u: {} for u in urns}
        for row in (anc.result_set or []):
            if row and row[0] and row[1]:
                closures[str(row[0])][str(row[1])] = int(row[2] or 0)
        s_prof = profile.get(source_urn, (False, 0))
        t_prof = profile.get(target_urn, (False, 0))
        s_cl = dict(closures.get(source_urn) or {})
        t_cl = dict(closures.get(target_urn) or {})
        s_cl[source_urn] = s_prof[1]
        t_cl[target_urn] = t_prof[1]
        return s_cl, t_cl, s_prof[0], t_prof[0]

    def _hook_pairs(
        self,
        regime: str,
        source_urn: str,
        target_urn: str,
        s_cl: Dict[str, int],
        t_cl: Dict[str, int],
        s_is_container: bool,
        t_is_container: bool,
    ) -> List[Tuple[str, str]]:
        """Pair selection for the incremental hooks — the shared
        ``pair_rules`` the batch pipeline stores, dispatched on the
        stored regime so the hook writes exactly what the batch would:
        boundary → canonical depth-bridged container pairs; cube → the
        full ancestor cross-product (raw mirror excluded, matching the
        batch default). Sorted for a deterministic Redis pipeline."""
        from backend.common.providers.pair_rules import boundary_pairs, cube_pairs

        if regime == "cube":
            pairs = set(cube_pairs(
                s_cl, t_cl, include_leaf_mirror=False,
                s=source_urn, t=target_urn,
            ))
        else:
            s_reps = {
                a: d for a, d in s_cl.items()
                if a != source_urn or s_is_container
            }
            t_reps = {
                a: d for a, d in t_cl.items()
                if a != target_urn or t_is_container
            }
            pairs = boundary_pairs(s_reps, t_reps)
        return sorted(pairs)

    async def on_lineage_edge_written(
        self,
        source_urn: str,
        target_urn: str,
        edge_id: str,
        edge_type: str,
    ) -> int:
        """Materialize AGGREGATED edges when a lineage edge is written.

        Used for real-time per-edge materialization on individual writes.
        For bulk aggregation, use ``materialize_aggregated_edges_batch`` instead.

        Uses pre-computed ancestor chains instead of Cypher variable-length
        paths, eliminating the Cartesian product explosion.

        Idempotency: Uses Redis Sets to track which leaf edges contribute
        to each AGGREGATED pair. SADD is naturally idempotent.

        Batching: Collects all new pairs, then issues a single UNWIND+MERGE
        instead of one Cypher call per ancestor pair.

        Returns the number of AGGREGATED pairs whose graph edge was
        newly created or had its weight/sourceEdgeTypes updated as a
        result of this call. Returns 0 if every pair was already
        recorded in the Redis idempotency set (nothing to do). Callers
        sum this across the batch to report *actual graph edges
        affected* rather than *input edges processed*.
        """
        await self._ensure_connected()

        # DAG closures (every ancestry of a multi-parent node — the flat
        # chain collapsed them to one and silently dropped the rest) +
        # the stored regime, so the hook writes exactly the pair set the
        # batch pipeline owns.
        dag = await self._get_ancestor_dag_pair(source_urn, target_urn)
        if dag is None:
            logger.debug(
                "on_lineage_edge_written: containment unresolved for "
                "%s -> %s — deferring to the batch pipeline",
                source_urn, target_urn,
            )
            return 0
        s_cl, t_cl, s_cont, t_cont = dag
        meta = await self._aggregation_run_meta()

        members_key_prefix = self._agg_members_prefix()

        # Resolve ontology levels for every closure member up front (one
        # urn→label cache pipeline) — labels anchor the MERGE on per-label
        # URN indexes; levels survive as display stamps.
        entity_levels: Dict[str, int] = getattr(self, "_entity_type_levels", None) or {}
        resolved = await self._resolve_chain_levels(
            list(s_cl), list(t_cl), entity_levels, caller="on_lineage_edge_written",
        )
        if resolved is None:
            return 0
        urn_levels, urn_labels = resolved

        if entity_levels and not urn_levels:
            # Level map exists but no chain member resolved (cold
            # urn→label cache). Level STAMPS would pollute the boundary;
            # skipping only delays visibility until the next batch run
            # reconciles.
            logger.debug(
                "on_lineage_edge_written: no chain levels resolved "
                "for %s -> %s — deferring to the batch pipeline",
                source_urn, target_urn,
            )
            return 0
        # Shared pair rule, regime-dispatched — mirrors the batch
        # pipeline on any graph shape (levels are stamps, never the
        # selector; depth stamps come from the closures).
        pairs_to_check = self._hook_pairs(
            meta.regime, source_urn, target_urn, s_cl, t_cl, s_cont, t_cont,
        )

        if not pairs_to_check:
            return 0
        depth_of = {**t_cl, **s_cl}

        # Pipeline: SADD for all pairs.
        # Do NOT silently fallback on Redis failure — the previous
        # ``except: sadd_results = [1] * len(...)`` treated every pair
        # as "newly added" and set weight=1, producing incorrect
        # AGGREGATED edges. Let the exception propagate so the caller
        # can count it as an error and, on sustained failure, abort the
        # job via AggregationBatchAbort.
        pipe = self._redis.pipeline(transaction=False)
        for s_urn, t_urn in pairs_to_check:
            member_key = f"{members_key_prefix}:{s_urn}:{t_urn}"
            pipe.execute_command("SADD", member_key, edge_id)
        sadd_results = await pipe.execute()

        # Phase 2: keep only pairs this raw edge hasn't contributed to
        # yet (SADD=1). Weight accounting is INCREMENT-BY-ONE on the
        # graph edge itself — never an overwrite from the Redis set's
        # SCARD, which is a separate accounting system from the batch
        # pipeline's raw-scan weights and would clobber a
        # pipeline-computed weight (observed class: 12,000 → 1).
        new_pairs = [(pairs_to_check[i], sadd_results[i]) for i in range(len(pairs_to_check)) if sadd_results[i] != 0]
        if not new_pairs:
            return 0

        # Phase 3: single UNWIND+MERGE for all new pairs, stamped with
        # the levels resolved up front. Coalesce in the Cypher SET
        # preserves backfilled level values when a fresh resolution
        # misses (same rationale as the batched materializer).
        # UNKNOWN_LEVEL sentinel for endpoints whose label has no declared
        # level. Stamping -1 (instead of leaving sourceLevel NULL) keeps
        # the backfill convergent: the digest WHERE filter sees the edge
        # as "stamped" and skips it on re-runs.
        from backend.app.services.ontology_levels import UNKNOWN_LEVEL

        merge_batch = []
        for (s_urn, t_urn), _ in new_pairs:
            merge_batch.append({
                "s": s_urn, "t": t_urn,
                # Shared edge identity with the batch pipeline: without
                # aggKey the two writers create PARALLEL edges for the
                # same pair, and reconcile (which deletes by aggKey) can
                # never remove the hook's copy.
                "k": f"{s_urn}|{t_urn}",
                "sl": urn_levels.get(s_urn, UNKNOWN_LEVEL),
                "tl": urn_levels.get(t_urn, UNKNOWN_LEVEL),
                # Structural depth stamps — the readers' filter dimension.
                "sd": depth_of.get(s_urn),
                "td": depth_of.get(t_urn),
            })

        # Stamp the current levelDigest so the cold-start probe doesn't
        # flag freshly-created edges as needing backfill. When the
        # ontology drifts later, these edges go stale alongside the
        # pre-existing ones and the next backfill run re-stamps them.
        digest = self._level_digest or ""

        # Do NOT catch exceptions here — the previous ``except: return 0``
        # silently swallowed MERGE failures (including the "Batched
        # AGGREGATED_MERGE failed: timeout" error). The caller in
        # materialize_aggregated_edges_batch has a per-edge try/except
        # that logs and increments the error counter; on sustained
        # failure, AggregationBatchAbort aborts the job and preserves
        # last_cursor for resume.

        _SET_CLAUSE = (
            "MERGE (s)-[r:AGGREGATED {aggKey: item.k}]->(t) "
            "SET r.weight = coalesce(r.weight, 0) + 1, "
            "r.sourceLevel = item.sl, "
            "r.targetLevel = item.tl, "
            "r.sourceDepth = item.sd, "
            "r.targetDepth = item.td, "
            "r.levelDigest = $digest, "
            "r.sourceEdgeTypes = CASE "
            "  WHEN r.sourceEdgeTypes IS NULL THEN [$edgeType] "
            "  WHEN NOT $edgeType IN r.sourceEdgeTypes "
            "    THEN r.sourceEdgeTypes + $edgeType "
            "  ELSE r.sourceEdgeTypes END, "
            "r.latestUpdate = timestamp()"
        )
        # Anchor node MERGEs on the per-label URN indexes (an unlabeled
        # ``MERGE (s {urn: ...})`` is a full node scan per item on
        # servers without unlabeled-index support). Canonical pairs are
        # containers whose labels resolved above; items with unknown
        # labels (legacy level-less graphs) keep the unlabeled pattern.
        by_label_pair: Dict[Tuple[str, str], list] = {}
        unlabeled_items: list = []
        for item in merge_batch:
            s_lbl = urn_labels.get(item["s"])
            t_lbl = urn_labels.get(item["t"])
            if s_lbl and t_lbl:
                by_label_pair.setdefault(
                    (_sanitize_label(s_lbl), _sanitize_label(t_lbl)), [],
                ).append(item)
            else:
                unlabeled_items.append(item)
        for (s_lbl, t_lbl), items in by_label_pair.items():
            await self._proj_query(
                "UNWIND $batch AS item "
                f"MERGE (s:{s_lbl} {{urn: item.s}}) "
                f"MERGE (t:{t_lbl} {{urn: item.t}}) "
                + _SET_CLAUSE,
                params={"batch": items, "edgeType": edge_type, "digest": digest},
            )
        if unlabeled_items:
            await self._proj_query(
                "UNWIND $batch AS item "
                "MERGE (s {urn: item.s}) "
                "MERGE (t {urn: item.t}) "
                + _SET_CLAUSE,
                params={"batch": unlabeled_items, "edgeType": edge_type, "digest": digest},
            )
        return len(merge_batch)

    async def on_lineage_edge_deleted(
        self,
        source_urn: str,
        target_urn: str,
        edge_id: str,
    ) -> None:
        """Decrement AGGREGATED edge weights when a lineage edge is removed.

        Mirror of ``on_lineage_edge_written`` (shared chain/level
        resolution + canonical pair selection), inverted:

        * SREM is the GATE — only a pair this edge verifiably contributed
          to via the hook (its id sat in the pair's ``agg_members`` set)
          is touched. The batch pipeline never populates those sets, so
          its cells are left alone for its own reconcile — the old SCARD
          path OVERWROTE pipeline-computed weights with set cardinality
          and DELETED any pair whose set was empty, i.e. every
          batch-written cell (the "12,000 → 1" data-loss class).
        * The graph write is a decrement-by-one via the
          ``AGGREGATED(aggKey)`` edge-index seek — no node lookups at
          all, so nothing to label-anchor; a cell reaching weight 0 is
          deleted in the same query.
        """
        await self._ensure_connected()

        dag = await self._get_ancestor_dag_pair(source_urn, target_urn)
        if dag is None:
            return  # defer to the batch pipeline, like the write hook
        s_cl, t_cl, s_cont, t_cont = dag
        meta = await self._aggregation_run_meta()

        members_key_prefix = self._agg_members_prefix()

        entity_levels: Dict[str, int] = getattr(self, "_entity_type_levels", None) or {}
        resolved = await self._resolve_chain_levels(
            list(s_cl), list(t_cl), entity_levels, caller="on_lineage_edge_deleted",
        )
        if resolved is None:
            return  # defer to the batch pipeline, like the write hook
        urn_levels, _urn_labels = resolved

        if entity_levels and not urn_levels:
            logger.debug(
                "on_lineage_edge_deleted: no chain levels resolved "
                "for %s -> %s — deferring to the batch pipeline",
                source_urn, target_urn,
            )
            return
        # Shared pair rule, regime-dispatched (write-hook parity) — the
        # SREM gate below still limits writes to hook-tracked pairs.
        pairs = self._hook_pairs(
            meta.regime, source_urn, target_urn, s_cl, t_cl, s_cont, t_cont,
        )
        if not pairs:
            return

        # SREM gate: 1 ⇒ this edge's contribution was tracked for the
        # pair — its stored weight (hook-incremented OR pipeline-computed
        # while the edge existed) includes it, so decrementing is exact.
        # 0 ⇒ untracked (pipeline-only cell, or a Redis flush): leave it
        # for the next batch reconcile rather than guess.
        try:
            pipe = self._redis.pipeline(transaction=False)
            for s_urn, t_urn in pairs:
                pipe.execute_command(
                    "SREM", f"{members_key_prefix}:{s_urn}:{t_urn}", edge_id,
                )
            srem_results = await pipe.execute()
        except Exception as exc:
            logger.warning(
                "on_lineage_edge_deleted: members-set SREM failed (%s) — "
                "leaving weights for the next batch reconcile", exc,
            )
            return

        keys = [
            f"{s_urn}|{t_urn}"
            for (s_urn, t_urn), removed in zip(pairs, srem_results)
            if removed
        ]
        if not keys:
            return

        try:
            await self._proj_query(
                "UNWIND $keys AS k "
                "MATCH ()-[r:AGGREGATED {aggKey: k}]->() "
                "SET r.weight = r.weight - 1, r.latestUpdate = timestamp() "
                "WITH r WHERE r.weight <= 0 DELETE r",
                params={"keys": keys},
            )
        except Exception as e:
            logger.error(f"Batched AGGREGATED decrement failed: {e}")

    async def on_containment_changed(self, urn: str) -> None:
        """Invalidate ancestor cache for a node and its descendants, then rebuild.

        When a node's parent changes, its entire subtree's ancestor chains
        are invalidated and lazily recomputed on next access. Targets the
        current containment-types namespace; older namespaces are
        unreachable so they don't need to be touched.
        """
        await self._ensure_connected()
        cache_key = self._ancestors_cache_key()

        # Invalidate this node's cached chain
        try:
            await self._redis.hdel(cache_key, urn)
        except Exception:
            pass

        # Invalidate descendants (BFS through containment)
        containment = list(self._get_containment_edge_types())
        queue = deque([urn])
        visited: Set[str] = {urn}

        while queue:
            current = queue.popleft()
            result = await self._ro_query(
                "MATCH (p)-[r]->(c) WHERE p.urn = $urn AND type(r) IN $ctypes RETURN c.urn",
                params={"urn": current, "ctypes": containment},
            )
            child_urns = [row[0] for row in (result.result_set or []) if row[0] and row[0] not in visited]
            if child_urns:
                try:
                    pipe = self._redis.pipeline(transaction=False)
                    for cu in child_urns:
                        pipe.execute_command("HDEL", cache_key, cu)
                        visited.add(cu)
                        queue.append(cu)
                    await pipe.execute()
                except Exception:
                    pass

        logger.info(f"Invalidated ancestor cache for {len(visited)} nodes under {urn}")

    async def clear_content_caches(self) -> None:
        """Bulk counterpart to :meth:`on_containment_changed`: clears every
        containment-digest ancestors namespace and the urn→label cache,
        and drops the in-process aggregation run-meta memo.

        Call only from the confirmed-source-change signal (e.g. after an
        external bulk load/re-parent) — per-node edits still go through
        ``on_containment_changed``. Without this, both the read path and
        the aggregation rebuild worker keep resolving ancestor chains
        from the old graph shape for up to the 7-day content-cache TTL.

        Best-effort and never-raising: a no-op if no cache Redis is
        configured; any failure is logged and swallowed. Also bumps the
        graph's generation so every process drops its id tables.
        """
        try:
            await self._ensure_connected()
            if self._redis is not None:
                pattern = f"{self._cache_ns}:ancestors:*"
                cursor = 0
                while True:
                    cursor, keys = await self._redis.scan(cursor, match=pattern, count=500)
                    if keys:
                        await self._redis.delete(*keys)
                    if cursor == 0:
                        break
                await self._redis.delete(self._urn_label_key())
        except Exception as e:
            logger.warning(f"clear_content_caches failed: {e}")
        finally:
            self._agg_meta_cached = None
        # The board's stored helpers no longer follow the graph's relationships: readers count
        # live until they are written whole again (``versioning/board_helpers.py``). A key with
        # no stamp is left as it is. Marked before the bump, so readers read the stamp again.
        try:
            from backend.app.services.versioning.board_helpers import MARK_DIRTY
            await self._query(MARK_DIRTY, op="helpers.dirty")
        except Exception as e:
            logger.warning(f"clear_content_caches: the board helpers' stamp not marked dirty: {e}")
        # A confirmed out-of-band change may have dropped and rewritten the graph: a new
        # id catalogue under the same name. Every process's handles must forget the old
        # one, not only this provider's (graph_generation). Never raises.
        from .graph_generation import bump_graph_generation
        await bump_graph_generation(self._graph_name, reason="source changed")

    async def count_aggregated_edges(self) -> int:
        """Cheap COUNT for purge progress reporting. Returns the current
        number of materialized AGGREGATED edges in the projection graph.
        """
        await self._ensure_connected()
        result = await self._proj_query(
            "MATCH ()-[r:AGGREGATED]->() RETURN count(r) AS total"
        )
        return int(result.result_set[0][0]) if result.result_set else 0

    async def purge_aggregated_edges(
        self,
        *,
        batch_size: int = 10_000,
        progress_callback: Optional[Callable[[int], Awaitable[None]]] = None,
        should_cancel: Optional[Callable[[], bool]] = None,
    ) -> int:
        """Remove ALL materialized AGGREGATED edges from the graph.

        Also deletes the Redis ``{graph_name}:agg_members:*`` tracking
        sets. These sets are the idempotency state used by
        :meth:`on_lineage_edge_written` (SADD returns 0 when an edge_id
        is already a member, short-circuiting the MERGE). If they are
        NOT purged together with the graph edges, the next materialize
        run silently no-ops — the source edges appear "already
        contributed" even though the AGGREGATED edges they produced are
        gone from the graph, and the caller sees
        ``aggregated_edges_affected`` numbers that match the input
        count but 0 edges actually written to the graph.

        The deletion runs in batches of ``batch_size`` so multi-million-
        edge purges (a) report progress to the caller via
        ``progress_callback`` and (b) cannot silently truncate at the
        single hard-coded LIMIT 100000 the previous one-shot DELETE used.
        Each iteration's actual deleted count is summed into the
        running total handed to the callback.

        The Redis key prefix was renamed from ``agg:sourceEdgeIds:`` to
        ``agg_members:`` in an earlier refactor of
        :meth:`on_lineage_edge_written`; this method's scan pattern was
        not updated and so cleaned nothing until this fix.
        """
        await self._ensure_connected()

        # Clamp to a safe, non-zero range. 0 / negative would loop
        # forever; very large values defeat the progress-reporting
        # purpose this method exists for.
        if batch_size <= 0:
            batch_size = 10_000
        batch_size = min(batch_size, 100_000)

        try:
            total_deleted = 0
            while True:
                # Cooperative cancel between DELETE batches. The previous
                # batch's DELETE already landed in FalkorDB, so raising
                # here cannot orphan a Cypher transaction. Without this
                # hook a multi-million-edge purge cannot be cancelled
                # without ``task.cancel()`` interrupting a mid-flight
                # DELETE — same pattern as the materialise path.
                if should_cancel is not None and should_cancel():
                    from backend.app.services.aggregation.cancel import JobCancelled
                    from datetime import datetime, timezone
                    raise JobCancelled(
                        job_id="<provider-cancel>",
                        observed_at=datetime.now(timezone.utc).isoformat(),
                    )

                result = await self._proj_query(
                    f"MATCH ()-[r:AGGREGATED]->() "
                    f"WITH r LIMIT {int(batch_size)} "
                    f"DELETE r "
                    f"RETURN count(r) AS deleted"
                )
                deleted_in_batch = (
                    int(result.result_set[0][0]) if result.result_set else 0
                )
                total_deleted += deleted_in_batch

                if progress_callback is not None:
                    try:
                        await progress_callback(total_deleted)
                    except Exception as cb_exc:
                        # Progress reporting must never abort the actual
                        # deletion — log and keep going.
                        logger.warning(
                            "purge_aggregated_edges progress_callback raised: %s",
                            cb_exc,
                        )

                # Anything less than a full batch means we've drained
                # the AGGREGATED relations.
                if deleted_in_batch < batch_size:
                    break

            # Clean up Redis tracking keys for this graph. Must match the
            # prefix used by on_lineage_edge_written exactly (see
            # docstring). Done after all graph DELETEs succeed so a
            # mid-purge crash can't leave the tracker keys cleared while
            # AGGREGATED edges still exist (which would silently no-op
            # the next materialize run).
            pattern = f"{self._agg_members_prefix()}:*"
            cursor = 0
            cleaned = 0
            while True:
                cursor, keys = await self._redis.scan(cursor, match=pattern, count=500)
                if keys:
                    await self._redis.delete(*keys)
                    cleaned += len(keys)
                if cursor == 0:
                    break

            # Bump the aggregation-state EPOCH — the in-graph _AggMeta
            # FIRST: it is the readers' authoritative source (outranks
            # the Redis marker), so a Redis-only bump is shadowed and the
            # purge stays invisible to meta-driven readers. The regime is
            # KEPT as 'cube': an empty store trivially satisfies the cube
            # contract, which keeps on-demand derivation OFF — re-probing
            # an empty store resolves 'boundary' and the structural
            # reader would then RE-DERIVE the purged cells from raw
            # lineage on the next canvas read (purge-then-resurrect).
            # ``edgeCount = 0`` + ``purgedAt`` make the state inspectable.
            from datetime import datetime, timezone
            now_iso = datetime.now(timezone.utc).isoformat()
            try:
                await self._proj_query(
                    "MATCH (m:_AggMeta {id: 'singleton'}) "
                    "SET m.edgeCount = 0, m.regime = 'cube', "
                    "m.lastMaterializedAt = $now, m.purgedAt = $now",
                    params={"now": now_iso},
                )
                # Readers cache the resolved meta ~5 min — drop this
                # instance's copy so it answers honestly immediately.
                self._agg_meta_cached = None
            except Exception as exc:
                logger.warning(
                    "purge_aggregated_edges: could not update the in-graph "
                    "_AggMeta epoch: %s", exc,
                )
            # Redis mirror second. ``lastMaterializedAt`` rides on every
            # aggregated-edge response and is the client caches'
            # invalidation signal — without this bump a purge was
            # invisible to every consumer. Best-effort — marker failures
            # must never fail a purge whose deletes already landed.
            try:
                if self._redis is not None:
                    await self._redis.set(
                        self._agg_last_materialized_key(), now_iso,
                    )
                    if hasattr(self, "_agg_regime_key"):
                        await self._redis.set(self._agg_regime_key(), "fine")
            except Exception as exc:
                logger.warning(
                    "purge_aggregated_edges: could not bump the "
                    "aggregation-state epoch marker: %s", exc,
                )

            logger.info(
                "Purged %d AGGREGATED edges and %d Redis tracking keys from %s",
                total_deleted, cleaned, self._graph_name,
            )
            return total_deleted
        except Exception as e:
            logger.error("Failed to purge AGGREGATED edges: %s", e)
            raise

    async def materialize_lineage_for_edge(
        self,
        source_urn: str,
        target_urn: str,
        lineage_edge_type: str,
    ) -> bool:
        """Legacy wrapper — delegates to on_lineage_edge_written."""
        try:
            edge_id = f"{source_urn}|{lineage_edge_type}|{target_urn}"
            await self.on_lineage_edge_written(source_urn, target_urn, edge_id, lineage_edge_type)
            return True
        except Exception as e:
            logger.error(f"Failed to materialize lineage: {e}")
            return False

    async def materialize_aggregated_edges_batch(
        self,
        batch_size: int = 1000,
        containment_edge_types: Optional[List[str]] = None,
        lineage_edge_types: Optional[List[str]] = None,
        last_cursor: Optional[str] = None,
        progress_callback: Optional[Any] = None,
        intra_batch_callback: Optional[Callable[[int], Awaitable[None]]] = None,
        should_cancel: Optional[Callable[[], bool]] = None,
        tuning: Optional[Dict[str, Any]] = None,
        job_id: Optional[str] = None,
        capacity_hints: Optional[Dict[str, Any]] = None,
        live_limits: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Materialize :AGGREGATED rollup edges (single resumable pipeline).

        Delegates to ``backend.app.providers.falkordb_materialize`` — see
        that module for the EXTRACT -> COMPUTE -> RECONCILE -> APPLY design,
        the ``v3:`` cursor contract, and the tuning env vars. The legacy
        wipe-first bulk rebuild, epoch-swept streaming rebuild, and
        cursor-paged MERGE loop (with their AGGREGATION_BULK_REBUILD_ENABLED
        / AGGREGATION_STREAMING_REBUILD_ENABLED flags) were removed — this
        is the only strategy. Rollback is a version rollback.
        """
        await self._ensure_connected()
        from backend.app.providers.falkordb_materialize import (
            materialize_aggregated_edges,
        )
        return await materialize_aggregated_edges(
            self,
            batch_size=batch_size,
            containment_edge_types=containment_edge_types,
            lineage_edge_types=lineage_edge_types,
            last_cursor=last_cursor,
            progress_callback=progress_callback,
            intra_batch_callback=intra_batch_callback,
            should_cancel=should_cancel,
            tuning=tuning,
            job_id=job_id,
            capacity_hints=capacity_hints,
            live_limits=live_limits,
        )

    async def get_aggregated_edges_between(
        self,
        source_urns: List[str],
        target_urns: Optional[List[str]],
        granularity: Any,
        containment_edges: List[str],
        lineage_edges: List[str],
        *,
        timeout: Optional[float] = None,
    ) -> AggregatedEdgeResult:
        """Read pre-materialized AGGREGATED edges from the projection graph.

        Pure index lookup — O(|sourceUrns|), sub-millisecond at any scale.
        No live fallback: if materialization hasn't run, returns empty result
        so the caller knows to trigger a backfill.
        """
        from fastapi import HTTPException
        from ..config.resilience import (
            AGGREGATED_EDGE_PAGE_FLOOR,
            AGGREGATED_EDGE_PAGE_SIZE,
            AGGREGATED_EDGE_RESULT_CAP,
            AGGREGATED_SOURCE_URN_BATCH_SIZE,
            FALKORDB_AGGREGATED_READ_BUDGET_SECS,
            FALKORDB_AGGREGATED_READ_MIN_ATTEMPT_SECS,
        )

        if len(source_urns) > 100_000:
            raise HTTPException(
                status_code=413,
                detail={
                    "code": "TOO_MANY_SOURCE_URNS",
                    "limit": 100000,
                    "received": len(source_urns),
                },
            )

        await self._ensure_connected()

        # The Cypher LIMIT is a PAGE size, not the answer size. It is still
        # needed — without it every batch materializes + weight-sorts its
        # FULL match set on the server in one go — but ``_run_batch`` below
        # pages until the match set is exhausted, so bounding per-query
        # server work no longer bounds the data returned. Previously this
        # LIMIT was the answer: anything past 100k rows was dropped, and
        # since an oversized payload is never cached (delete-on-oversize)
        # a >cap model rendered a DIFFERENT arbitrary subset on every open.
        #
        # Anchors are LABEL-QUALIFIED per source-label bucket: without a
        # label the planner has no URN index on this build and falls back
        # to scanning EVERY :AGGREGATED relation with per-row IN-list
        # membership — observed timing out (and returning an empty
        # canvas) at 595k stored cells × 600 visible urns. With the label
        # it is |batch| index seeks + local out-edge expansion. A read naming
        # far fewer targets than sources seeks from the targets instead
        # (``_anchor_on_targets``), batched and bucketed the same way.
        by_target = _anchor_on_targets(source_urns, target_urns)

        def _cypher_for(label: str, *, resume: bool, limit: int) -> str:
            lbl = f":{label}" if label else ""
            if by_target:
                pattern = f"(s)-[r:AGGREGATED]->(t{lbl})"
                where = ["t.urn IN $targetUrns"]
                if source_urns:
                    where.append("s.urn IN $sourceUrns")
            else:
                pattern = f"(s{lbl})-[r:AGGREGATED]->(t)"
                where = ["s.urn IN $sourceUrns"]
                if target_urns:
                    where.append("t.urn IN $targetUrns")
            where.append("s.urn <> t.urn")
            if resume:
                # Strictly after the previous page's last row in the total
                # order below. Written out longhand because Cypher has no
                # row-value comparison operator.
                where.append(
                    "(coalesce(r.weight, 0) < $lastWeight "
                    "OR (coalesce(r.weight, 0) = $lastWeight "
                    "AND (s.urn > $lastSourceUrn "
                    "OR (s.urn = $lastSourceUrn AND t.urn > $lastTargetUrn))))"
                )
            return (
                f"MATCH {pattern} "
                f"WHERE {' AND '.join(where)} "
                "RETURN s.urn AS sUrn, t.urn AS tUrn, "
                # coalesce, not a bare r.weight: a null weight compares as
                # null against every integer, so `weight < $lastWeight` would
                # be null for those rows and every page after the first would
                # skip them permanently. 0 is what the row->model conversion
                # already maps a missing weight to, so payloads are unchanged.
                "coalesce(r.weight, 0) AS weight, r.sourceEdgeTypes AS types "
                # Total order, and the keyset the resume predicate walks.
                # weight is a COUNT, so ties are pervasive and a page
                # boundary lands mid-tie-group; (s.urn, t.urn) is what makes
                # that boundary exact and repeatable across pages.
                "ORDER BY weight DESC, sUrn, tUrn "
                f"LIMIT {limit}"
            )

        pressure = _ReadPressure()
        floor = max(1, min(AGGREGATED_EDGE_PAGE_FLOOR, AGGREGATED_EDGE_PAGE_SIZE))
        # ONE wall clock for the whole read, batches included. Each rung of the
        # ladder below draws from this rather than re-arming a fresh per-query
        # budget, so the read cannot outlive the ASGI tier above it and the
        # degraded answer stays reachable. Batches run concurrently under
        # gather, so they share the deadline rather than dividing it.
        read_deadline = time.monotonic() + FALKORDB_AGGREGATED_READ_BUDGET_SECS
        # One page size for the whole read: the store's refusal of a page is
        # a fact about ITS size, so every batch of this read narrows with it.
        page_limit = AGGREGATED_EDGE_PAGE_SIZE

        async def _run_batch(label: str, batch: List[str]) -> list:
            """Read every matching cell for this batch, paging as needed.

            Stops only when the server returns a short page (match set
            exhausted), the read fails, or the runaway guard trips — never
            at a fixed row count that would silently drop the remainder.

            Under the store's per-query pressure — its memory ceiling or its
            time limit — the page is halved and re-issued at the SAME keyset
            position, down to the floor; a floor-width timeout gets one short
            retry; a floor-width refusal keeps the prefix and records why,
            so the result can say what was lost and the canvas what to do.
            """
            nonlocal page_limit
            rows: list = []
            last: Optional[list] = None
            floor_retried = False
            timeouts = 0
            while True:
                limit = max(floor, page_limit)
                if by_target:
                    params: Dict[str, Any] = {"targetUrns": batch}
                    if source_urns:
                        params["sourceUrns"] = source_urns
                else:
                    params = {"sourceUrns": batch}
                    if target_urns:
                        params["targetUrns"] = target_urns
                if last is not None:
                    params["lastWeight"] = int(last[2]) if last[2] else 0
                    params["lastSourceUrn"] = last[0]
                    params["lastTargetUrn"] = last[1]
                remaining = read_deadline - time.monotonic()
                if remaining < FALKORDB_AGGREGATED_READ_MIN_ATTEMPT_SECS:
                    # Out of wall clock. Returning the prefix already read is
                    # the whole point of the ladder; starting an attempt that
                    # the tier above will cancel just burns a query thread
                    # after the client has gone.
                    pressure.degrade("timeout")
                    logger.warning(
                        "AGGREGATED edge read on %s ran out of its %.1fs budget at %d rows "
                        "per page — returning the %d rows read so far as a partial answer.",
                        self._graph_name, FALKORDB_AGGREGATED_READ_BUDGET_SECS, limit, len(rows),
                    )
                    return rows
                attempt_timeout = (
                    min(timeout, remaining) if timeout is not None else remaining
                )
                try:
                    result = await self._proj_ro_query(
                        _cypher_for(label, resume=last is not None, limit=limit),
                        params=params, timeout=attempt_timeout, op="agg.cells",
                    )
                    page = result.result_set or []
                except Exception as e:
                    if _is_load_shed(e):
                        # A shed is FLOW CONTROL, not a short answer. The
                        # store's queue-full reply arrives here as a plain
                        # ResponseError — the breaker proxy would relabel it
                        # to ProviderBusy (429 + Retry-After), but only for
                        # what reaches it, and folding it into a partial
                        # answered 200 with a prefix of the rollup, missing
                        # lineage, which the cache then kept for an hour and
                        # mirrored for a day. ``get_or_compute`` already does
                        # the right thing with a shed: let it out.
                        raise
                    kind = _pressure_kind(e)
                    if kind == "connection":
                        # A smaller page does not help a node that is not
                        # answering. Out it goes, so the caller can serve the
                        # document it already has rather than half a canvas.
                        raise
                    if kind is None:
                        # Keep the pages already read — they are a correct
                        # prefix of the answer — and record the loss so the
                        # partial is flagged, not cached full-TTL as if it
                        # were complete. Recorded on ``pressure`` like every
                        # other lost batch: a bare local flag said THAT the
                        # read was short and never why, which is the one
                        # thing the cache and the canvas both need.
                        logger.warning(f"AGGREGATED edge read failed: {e}")
                        pressure.degrade(_lost_batch_kind(e))
                        return rows
                    pressure.note(kind)
                    what = (
                        "exceeded the per-query memory ceiling" if kind == "memory"
                        else "timed out"
                    )
                    if kind == "timeout":
                        timeouts += 1
                    if limit > floor and (kind == "memory" or timeouts <= _READ_TIMEOUT_NARROWINGS):
                        page_limit = max(floor, limit // 2)
                        pressure.narrowed_pages += 1
                        logger.info(
                            "AGGREGATED edge read on %s %s at %d rows per page — "
                            "narrowing to %d and re-reading from the same position.",
                            self._graph_name, what, limit, page_limit,
                        )
                        continue
                    if kind == "timeout" and not floor_retried:
                        # Only worth taking if what is left of the budget can
                        # hold the pause AND an attempt after it.
                        if (read_deadline - time.monotonic()) > (
                            _READ_FLOOR_RETRY_S + FALKORDB_AGGREGATED_READ_MIN_ATTEMPT_SECS
                        ):
                            floor_retried = True
                            pressure.floor_retries += 1
                            await asyncio.sleep(_READ_FLOOR_RETRY_S)
                            continue
                    pressure.degrade(kind)
                    logger.warning(
                        "AGGREGATED edge read on %s %s at %d rows per page, the narrowest "
                        "this read goes — returning the %d rows read so far as a partial answer.",
                        self._graph_name, what, limit, len(rows),
                    )
                    return rows
                rows.extend(page)
                if len(page) < limit:
                    return rows
                if len(rows) >= AGGREGATED_EDGE_RESULT_CAP:
                    # Not marked degraded: the data is fine, the request is
                    # pathological. Length alone drives truncated=true.
                    logger.warning(
                        "AGGREGATED edge read on %s hit the runaway guard at "
                        "%d rows (AGGREGATED_EDGE_RESULT_CAP) — returning a "
                        "truncated result. Narrow the request or raise the "
                        "guard if the instance has headroom.",
                        self._graph_name, len(rows),
                    )
                    return rows
                last = page[-1]

        batch_size = AGGREGATED_SOURCE_URN_BATCH_SIZE
        runs: List[Tuple[str, List[str]]] = []
        for label, bucket in await self._label_buckets(target_urns if by_target else source_urns):
            for i in range(0, len(bucket), batch_size):
                runs.append((label, bucket[i:i + batch_size]))
        batch_results = await asyncio.gather(*[
            _run_batch(lbl, b) for lbl, b in runs
        ])
        if len(runs) > 1:
            merged: Dict[Tuple[str, str], list] = {}
            for batch_rows in batch_results:
                for row in batch_rows:
                    key = (row[0], row[1])
                    existing = merged.get(key)
                    if existing is None:
                        merged[key] = list(row)
                    else:
                        existing[2] = (int(existing[2]) if existing[2] else 0) + (int(row[2]) if row[2] else 0)
                        ex_types = existing[3] if isinstance(existing[3], list) else ([existing[3]] if existing[3] else [])
                        new_types = row[3] if isinstance(row[3], list) else ([row[3]] if row[3] else [])
                        existing[3] = list(dict.fromkeys([*ex_types, *new_types]))
            rows = list(merged.values())
        else:
            rows = batch_results[0] if batch_results else []

        # Leaf-involving pairs (column→column, column→table, column→domain,
        # …) are no longer materialized — the full cube scales as
        # edges × hierarchy depth and OOMs the instance on large graphs.
        # They are completed here for the requested (bounded) URN sets
        # WITHOUT containment walks: exact typed raw mirrors + Redis
        # ancestor-chain resolution in Python (see
        # _synthesize_ondemand_lineage_pairs). Canonical container pairs
        # come from the materialized rows above with complete weights;
        # mixed-depth container pairs are derived from those cells via
        # the depth-stamp indexes.
        try:
            meta = await self._aggregation_run_meta()
        except Exception as e:
            logger.warning("Failed to resolve aggregation run meta: %s", e)
            meta = AggRunMeta("unknown", 1, None, None)
        raw_rows, mixed_rows, synth_degraded, stale_reason = (
            await self._synthesize_ondemand_lineage_pairs(
                source_urns, target_urns, containment_edges, lineage_edges,
                meta=meta, timeout=timeout, pressure=pressure, deadline=read_deadline,
            )
        )
        if raw_rows or mixed_rows:
            rows = [list(row) for row in rows]
            by_pair = {(row[0], row[1]): row for row in rows}
            # Leaf-involving rows are disjoint from materialized cells by
            # construction — a collision means a stale pre-boundary fine
            # cell still exists (graph not yet re-aggregated); the
            # materialized row wins until reconcile cleans it away.
            for row in raw_rows:
                pair = (row[0], row[1])
                if pair not in by_pair:
                    row = list(row)
                    by_pair[pair] = row
                    rows.append(row)
            # Mixed-level derived rows carry ONLY the strictly-below-the-
            # coarse-endpoint portion — ADD to a materialized canonical
            # row for the same pair (disjoint provenance), else append.
            for row in mixed_rows:
                existing = by_pair.get((row[0], row[1]))
                if existing is None:
                    row = list(row)
                    by_pair[(row[0], row[1])] = row
                    rows.append(row)
                    continue
                existing[2] = (
                    (int(existing[2]) if existing[2] else 0)
                    + (int(row[2]) if row[2] else 0)
                )
                ex_types = existing[3] if isinstance(existing[3], list) else (
                    [existing[3]] if existing[3] else []
                )
                new_types = row[3] if isinstance(row[3], list) else (
                    [row[3]] if row[3] else []
                )
                existing[3] = list(dict.fromkeys([*ex_types, *new_types]))

        # A failed materialized-edge batch is the same "answer is
        # incomplete for this graph state" condition as an on-demand
        # sub-query failure — fold it into the same degraded/stale_reason
        # computation rather than a parallel flag.
        # A loss under the store's per-query pressure names its kind
        # (``query_memory`` / ``timeout``) so the canvas can say what to do;
        # a structural reason (unmaterialized, legacy cells) still wins, and
        # the detail rides along either way. Narrowing that completed is a
        # complete answer and leaves no mark.
        degraded = synth_degraded or pressure.degraded_batches > 0
        if degraded and not stale_reason:
            stale_reason = pressure.stale_reason or "degraded"
        if pressure.narrowed and not pressure.degraded_batches:
            logger.info(
                "AGGREGATED edge read on %s completed after narrowing (%d page "
                "halvings, %d batch splits).",
                self._graph_name, pressure.narrowed_pages, pressure.narrowed_batches,
            )
        detail = pressure.as_detail(
            endpoint=self._limits_endpoint(),
            query_mem_capacity=self.server_query_mem_capacity(),
        )

        # The legacy single-query read returned rows weight-descending;
        # preserve that contract now that synthesized rows are appended.
        rows = sorted(rows, key=lambda r: -(int(r[2]) if r[2] else 0))
        return self._rows_to_aggregated_result(
            rows, last_materialized_at=meta.last_materialized_at,
            degraded=degraded,
            stale=bool(stale_reason),
            stale_reason=stale_reason,
            stamp_version=meta.stamp_version,
            regime=meta.regime,
            degraded_detail=detail,
            # Always a reason when rows were lost, whatever lost them —
            # ``degraded_detail`` is None unless a store LIMIT was involved,
            # and a reason is what the response cache reads to tell a cap
            # that recomputes identically from a read that gave up.
            truncation_reason=(
                (pressure.truncation_reason or "failed") if degraded else None
            ),
        )

    # ------------------------------------------------------------------
    # Helpers for get_aggregated_edges_between
    # ------------------------------------------------------------------

    async def _synthesize_ondemand_lineage_pairs(
        self,
        source_urns: List[str],
        target_urns: Optional[List[str]],
        containment_edges: Optional[List[str]],
        lineage_edges: Optional[List[str]],
        *,
        meta: Optional["AggRunMeta"] = None,
        timeout: Optional[float] = None,
        pressure: Optional["_ReadPressure"] = None,
        deadline: Optional[float] = None,
    ) -> Tuple[list, list, bool, Optional[str]]:
        """Complete the materialized cells for the requested (bounded) URN
        sets WITHOUT walking containment in Cypher. Returns
        ``(leaf_rows, mixed_rows, degraded, stale_reason)``; a loss under
        the store's per-query pressure is recorded on ``pressure`` (the
        read's shared record) as well as in ``degraded``.

        ``deadline`` is the read's wall clock (see
        ``get_aggregated_edges_between``). Every query here — leafness,
        depth stamps, Q1/Q2/Q3 and the chain read-through — draws from it,
        and one that no longer fits is not started: it is recorded as a
        ``timeout`` loss. These ran one after another at up to ``timeout``
        each with no shared clock, so one request could outlive the tier.

        The previous implementation ran, on EVERY read in boundary regime:
        a per-node inbound path enumeration (``*1..16`` — the depth
        profile), and ``*0..16`` upward-resolution walks for leaf and
        mixed pairs. Measured 10-26s per canvas request on a 7.7M-element
        graph WITH healthy stampVersion=2 cells. All replaced by:

        * leaf detection — single-hop child-count probe (no walk);
        * containment depth — max over the node's own stamped incident
          :AGGREGATED cells (``_frontier_depths_from_stamps``,
          depth-index-backed);
        * upward resolution (leaf far-endpoints and Q3 mixed pairs) —
          READ-THROUGH the Redis ancestor-chain cache (cache hit = free;
          miss computes the chain bounded to this call's far set and
          caches it), resolved in Python. The first browse of a container
          set pays a bounded, one-time ancestor walk; subsequent reads hit
          the cache. This decouples read-cache warming from
          materialization — a cold cache no longer drops pairs or reports
          a stale condition that would (pointlessly) re-trigger a job.

        Regime dispatch (no probes here — see ``_aggregation_run_meta``):
        ``cube``    → exact raw mirror only (cells are complete; anything
                      more double-counts). Not stale.
        ``unknown`` → exact raw mirror + stale "unmaterialized" (the
                      trigger heals the graph).
        ``boundary`` + stampVersion < 2 → exact raw mirror + stale
                      "legacy_cells" (depth-keyed derivation impossible
                      until re-materialization re-stamps).
        ``boundary`` + stampVersion >= 2 → the structural path below.

        Weight semantics preserved from the walk implementation: leaf
        rows are disjoint from materialized cells; mixed rows carry only
        the strictly-below portion and are ADDED to canonical rows.
        Multi-parent chains resolve to every requested ancestor exactly
        once per (pair) — same dedupe the DISTINCT walk applied.
        """
        ltypes = self._alias_rel_types(
            [t for t in (lineage_edges or []) if t and t != "AGGREGATED"]
        )
        if not ltypes or not (source_urns or target_urns):
            return [], [], False, None
        if meta is None:
            meta = await self._aggregation_run_meta()
        if pressure is None:
            pressure = _ReadPressure()

        if meta.regime != "boundary" or meta.stamp_version < 2:
            rows = await self._synthesize_raw_lineage_pairs(
                source_urns, target_urns, lineage_edges, timeout=timeout, pressure=pressure,
                deadline=deadline,
            )
            reason = None
            if meta.regime == "unknown":
                reason = "unmaterialized"
            elif meta.regime == "boundary" and meta.stamp_version < 2:
                reason = "legacy_cells"
            return rows, [], False, reason

        from ..config.resilience import (
            AGGREGATED_EDGE_RESULT_CAP,
            AGGREGATED_SOURCE_URN_BATCH_SIZE,
        )
        try:
            containment = list(self._alias_rel_types(
                [t for t in (containment_edges or []) if t]
            ) or self._get_containment_edge_types())
        except Exception:
            containment = []
        if not containment:
            rows = await self._synthesize_raw_lineage_pairs(
                source_urns, target_urns, lineage_edges, timeout=timeout, pressure=pressure,
                deadline=deadline,
            )
            return rows, [], pressure.degraded_batches > 0, None
        c_pattern = "|".join(_sanitize_label(t) for t in containment)
        # Raw lineage and containment, on the source: anchored and read by its
        # identity (the cells' own reads, on urn, are _mixed_depth_pairs').
        ident = self._identity_property()
        l_pattern = "|".join(_sanitize_label(t) for t in ltypes)
        cap = AGGREGATED_EDGE_RESULT_CAP
        batch = AGGREGATED_SOURCE_URN_BATCH_SIZE
        degraded = {"v": False}
        # Losses the helpers record on ``pressure`` alone (depth stamps,
        # chain walks) count towards ``degraded`` too.
        lost_before = pressure.degraded_batches
        batch_keys = ("urns", "xs", "ys", "sourceUrns")

        async def _ladder(runner, cypher: str, params: Dict[str, Any], *, op: str, what: str) -> list:
            """One on-demand query, split by URN batch under the store's
            per-query pressure (``_read_with_ladder``); any other failure
            is swallowed as before and flagged degraded."""
            key = next((k for k in batch_keys if isinstance(params.get(k), list)), None)

            async def issue(sub: Optional[List[str]]) -> list:
                if _read_spent(deadline):
                    pressure.degrade("timeout")
                    return []
                p = {**params, key: sub} if key is not None else params
                res = await runner(cypher, params=p, timeout=_within(timeout, deadline), op=op)
                return res.result_set or []

            before = pressure.degraded_batches
            try:
                if key is None:
                    return await issue(None)
                return await self._read_with_ladder(issue, params[key], pressure=pressure)
            except Exception as e:
                pressure.degrade(_lost_batch_kind(e))
                degraded["v"] = True
                logger.warning("%s failed: %s", what, e)
                return []
            finally:
                if pressure.degraded_batches > before:
                    degraded["v"] = True

        async def _run(cypher: str, params: Dict[str, Any]) -> list:
            return await _ladder(
                self._ro_query, cypher, params, op="agg.synth",
                what="On-demand lineage pair query",
            )

        async def _run_proj(cypher: str, params: Dict[str, Any]) -> list:
            return await _ladder(
                self._proj_ro_query, cypher, params, op="agg.synth_anchor",
                what="On-demand aggregated anchor query",
            )

        async def _profile(urns: List[str]) -> Dict[str, Tuple[bool, int]]:
            """urn → (is_container, containment depth), for containers;
            a urn absent is a leaf. Leaf detection asks whether a node has
            a child at all — a pattern predicate FalkorDB answers with a
            Semi Apply that stops at the first child, where the previous
            ``count(ch)`` walked every child of every target (an anchored
            column's whole contents) on every chunk. Depth comes from the
            node's own stamped incident cells (depth-index seek). A
            container with no stamped cell gets depth 0 — it cannot
            contribute mixed-depth derivation (no cells to derive from),
            which is exactly the correct degradation."""
            out: Dict[str, Tuple[bool, int]] = {}
            uniq = list(dict.fromkeys(u for u in urns if u))
            if not uniq:
                return out
            for label, bucket in await self._label_buckets(uniq):
                anchor = f"(n:{label})" if label else "(n)"
                for i in range(0, len(bucket), batch):
                    for row in await _run(
                        f"MATCH {anchor} WHERE {_ident_match(ident, 'n', 'urns')} "
                        f"AND (n)-[:{c_pattern}]->() RETURN {_ident_of(ident, 'n')}",
                        {"urns": bucket[i:i + batch]},
                    ):
                        u = _identity_str(row[0]) if row else None
                        if u:
                            out[u] = (True, 0)
            depths = await self._frontier_depths_from_stamps(
                list(out), deadline=deadline, pressure=pressure,
            )
            for u, d in depths.items():
                if u in out:
                    out[u] = (out[u][0], int(d))
            return out

        async def _chain_resolve(
            far_urns: List[str], requested: List[str],
        ) -> Dict[str, List[str]]:
            """far urn → requested urns strictly ABOVE it (self excluded —
            exact matches are handled by callers directly).

            READ-THROUGH the ancestor-chain cache: a cache hit is free; a
            miss computes the chain (bounded to this call's far set) and
            caches it. The previous cache-ONLY read dropped the pair and
            flagged ``chain_cache_miss`` on every miss — and NOTHING on the
            browse path warmed the cache (only trace did; the materializer
            does not), so a browse-only user got a PERPETUAL
            chain_cache_miss that re-triggered a no-op re-materialization
            every few minutes. Read-through warms progressively: the first
            browse of a container set pays a bounded, one-time ancestor
            walk; every subsequent read hits the cache. This is NOT the old
            full-graph synthesis (10-26s) — it is bounded to the visible
            far-endpoints and cached. The walk runs on the read's clock."""
            req = set(requested)
            chains = await self._compute_and_store_ancestors_bulk(
                far_urns, deadline=deadline, pressure=pressure,
            )
            out: Dict[str, List[str]] = {}
            for u, chain in chains.items():
                hits = [a for a in dict.fromkeys(chain or []) if a in req and a != u]
                if hits:
                    out[u] = hits
            return out

        rows: list = []
        mixed_rows: list = []

        if source_urns and target_urns:
            src_prof = await _profile(source_urns)
            tgt_prof = await _profile(target_urns)
            src_leaves = [
                u for u in source_urns if not src_prof.get(u, (False, 0))[0]
            ]
            tgt_leaves = [
                u for u in target_urns if not tgt_prof.get(u, (False, 0))[0]
            ]
            src_containers = {
                u: src_prof[u][1] for u in source_urns
                if src_prof.get(u, (False, 0))[0]
            }
            tgt_containers = {
                u: tgt_prof[u][1] for u in target_urns
                if tgt_prof.get(u, (False, 0))[0]
            }
            tgt_set = set(target_urns)

            def _merge_rows(acc: Dict[Tuple[str, str], list],
                            x: str, y: str, weight, types) -> None:
                w = int(weight) if weight else 1
                tl = types if isinstance(types, list) else ([types] if types else [])
                cell = acc.get((x, y))
                if cell is None:
                    acc[(x, y)] = [x, y, w, list(tl)]
                else:
                    cell[2] += w
                    cell[3].extend(t for t in tl if t not in cell[3])

            # Q1 — requested LEAF sources: exact typed raw fan-out; far
            # endpoints matched exactly against the target set and/or
            # resolved upward via cached chains. No containment Cypher.
            leaf_acc: Dict[Tuple[str, str], list] = {}
            q1_far: list = []
            for x_label, x_bucket in await self._label_buckets(src_leaves):
                x_anchor = f"(x:{x_label})" if x_label else "(x)"
                for i in range(0, len(x_bucket), batch):
                    q1_far.extend(await _run(
                        f"MATCH {x_anchor}-[r:{l_pattern}]->(t) "
                        f"WHERE {_ident_match(ident, 'x', 'xs')} "
                        f"RETURN {_ident_of(ident, 'x')}, {_ident_of(ident, 't')}, count(r), "
                        f"collect(DISTINCT type(r)) LIMIT {cap}",
                        {"xs": x_bucket[i:i + batch]},
                    ))
            far_up = await _chain_resolve(
                [row[1] for row in q1_far if row and row[1]], target_urns)
            for row in q1_far:
                if not row or not row[0] or not row[1]:
                    continue
                x, t = str(row[0]), str(row[1])
                if t in tgt_set and x != t:
                    _merge_rows(leaf_acc, x, t, row[2], row[3])
                for y in far_up.get(t, ()):
                    if x != y:
                        _merge_rows(leaf_acc, x, y, row[2], row[3])

            # Q2 — requested LEAF targets: exact typed raw fan-in; sources
            # resolved upward to requested CONTAINERS only (leaf sources
            # were fully covered by Q1 — the two stay disjoint).
            if src_containers and tgt_leaves:
                q2_far: list = []
                for y_label, y_bucket in await self._label_buckets(tgt_leaves):
                    y_anchor = f"(y:{y_label})" if y_label else "(y)"
                    for i in range(0, len(y_bucket), batch):
                        q2_far.extend(await _run(
                            f"MATCH (s)-[r:{l_pattern}]->{y_anchor} "
                            f"WHERE {_ident_match(ident, 'y', 'ys')} "
                            f"RETURN {_ident_of(ident, 'y')}, {_ident_of(ident, 's')}, count(r), "
                            f"collect(DISTINCT type(r)) LIMIT {cap}",
                            {"ys": y_bucket[i:i + batch]},
                        ))
                src_up = await _chain_resolve(
                    [row[1] for row in q2_far if row and row[1]],
                    list(src_containers))
                for row in q2_far:
                    if not row or not row[0] or not row[1]:
                        continue
                    y, s = str(row[0]), str(row[1])
                    for x in src_up.get(s, ()):
                        if x != y:
                            _merge_rows(leaf_acc, x, y, row[2], row[3])
            rows = list(leaf_acc.values())

            # Q3 — mixed-DEPTH container pairs derived from stored cells
            # (depth-index-anchored), far endpoints resolved via chains.
            if src_containers and tgt_containers:
                mixed_rows = await self._mixed_depth_pairs(
                    src_containers, tgt_containers,
                    cap=cap, batch=batch,
                    run_proj=_run_proj, chain_resolve=_chain_resolve,
                )
        elif not source_urns:
            # Target-only mode, the mirror image: exact typed raw fan-in of
            # requested leaf targets (no source set to resolve upward).
            tgt_prof = await _profile(target_urns)
            tgt_leaves = [
                u for u in target_urns if not tgt_prof.get(u, (False, 0))[0]
            ]
            for y_label, y_bucket in await self._label_buckets(tgt_leaves):
                y_anchor = f"(y:{y_label})" if y_label else "(y)"
                for i in range(0, len(y_bucket), batch):
                    rows.extend(await _run(
                        f"MATCH (s)-[r:{l_pattern}]->{y_anchor} "
                        f"WHERE {_ident_match(ident, 'y', 'ys')} AND {_ident_of(ident, 's')} <> {_ident_of(ident, 'y')} "
                        f"RETURN {_ident_of(ident, 's')} AS sUrn, {_ident_of(ident, 'y')} AS tUrn, "
                        f"count(r) AS weight, "
                        f"collect(DISTINCT type(r)) AS types LIMIT {cap}",
                        {"ys": y_bucket[i:i + batch]},
                    ))
        else:
            # Source-only mode: exact typed raw fan-out of requested leaf
            # sources (no target set to resolve upward against).
            src_prof = await _profile(source_urns)
            src_leaves = [
                u for u in source_urns if not src_prof.get(u, (False, 0))[0]
            ]
            for x_label, x_bucket in await self._label_buckets(src_leaves):
                x_anchor = f"(x:{x_label})" if x_label else "(x)"
                for i in range(0, len(x_bucket), batch):
                    rows.extend(await _run(
                        f"MATCH {x_anchor}-[r:{l_pattern}]->(t) "
                        f"WHERE {_ident_match(ident, 'x', 'xs')} AND {_ident_of(ident, 't')} <> {_ident_of(ident, 'x')} "
                        f"RETURN {_ident_of(ident, 'x')} AS sUrn, {_ident_of(ident, 't')} AS tUrn, "
                        f"count(r) AS weight, "
                        f"collect(DISTINCT type(r)) AS types LIMIT {cap}",
                        {"xs": x_bucket[i:i + batch]},
                    ))

        # Chain resolution is now read-THROUGH (computes + caches on miss),
        # so container roll-up pairs always resolve — there is no
        # chain_cache_miss staleness and nothing to self-heal here. A true
        # sub-query failure is surfaced via ``degraded`` instead.
        return rows, mixed_rows, degraded["v"] or pressure.degraded_batches > lost_before, None

    async def _mixed_depth_pairs(
        self,
        src_containers: Dict[str, int],
        tgt_containers: Dict[str, int],
        *,
        cap: int,
        batch: int,
        run_proj,
        chain_resolve,
    ) -> list:
        """Derive mixed-DEPTH container pairs (table→domain, domain→table)
        from the materialized canonical cells, keyed on the structural
        ``sourceDepth``/``targetDepth`` stamps — no ontology labels or
        type levels anywhere, so self-nesting ontologies derive
        correctly.

        For each direction: (1) anchor the FINER endpoint's stored
        :AGGREGATED cells at the anchor's own rank
        (``r.targetDepth <= r.sourceDepth`` for fan-out — depth-index-
        backed after WS2), (2) resolve the far endpoints STRICTLY upward
        via the Redis ancestor-chain cache in Python (the previous
        ``*1..hops`` Cypher walk is gone from the read path; a chain
        miss drops the pair and flags ``stale``), (3) join against the
        requested strictly-coarser far side and sum.

        The strictly-upward resolution keeps these sums DISJOINT from any
        directly-materialized canonical cell for the same pair — the
        caller must therefore ADD a derived row's weight to a
        materialized row, not drop it.

        Every query here goes through ``run_proj`` and ``chain_resolve``,
        which run on the read's clock: once it is spent, a depth group
        costs nothing and is recorded as a ``timeout`` loss.

        Known bound (multi-parent diamonds only): a raw edge whose far
        endpoint sits under TWO stored reps that both resolve up to the
        same requested coarser node is summed once per rep — mixed-depth
        weights can overcount on such shapes in boundary regime. Cube
        regime (the default within budget) stores these pairs exactly.
        """
        cells: Dict[Tuple[str, str], list] = {}

        def _merge(x: str, y: str, weight, types) -> None:
            w = int(weight) if weight else 1
            tl = types if isinstance(types, list) else ([types] if types else [])
            cell = cells.get((x, y))
            if cell is None:
                cells[(x, y)] = [w, list(tl)]
            else:
                cell[0] += w
                cell[1].extend(t for t in tl if t not in cell[1])

        # Fan-out: requested source containers anchored on their stored
        # at-rank cells; far side resolved up to STRICTLY SHALLOWER
        # requested targets. Anchors grouped by depth so each group joins
        # only its coarser counterparts.
        depths = sorted({d for d in src_containers.values()})
        for dx in depths:
            xs = [u for u, d in src_containers.items() if d == dx]
            ys = [u for u, d in tgt_containers.items() if d < dx]
            if not xs or not ys:
                continue
            fanout = []
            for x_label, x_bucket in await self._label_buckets(xs):
                x_anchor = f"(x:{x_label})" if x_label else "(x)"
                for i in range(0, len(x_bucket), batch):
                    fanout.extend(await run_proj(
                        f"MATCH {x_anchor}-[r:AGGREGATED]->(t2) "
                        f"WHERE x.urn IN $xs AND r.targetDepth <= r.sourceDepth "
                        f"RETURN x.urn, t2.urn, r.weight, r.sourceEdgeTypes "
                        f"LIMIT {cap}",
                        {"xs": x_bucket[i:i + batch]},
                    ))
            up = await chain_resolve(
                [row[1] for row in fanout if row and row[1]], ys)
            for row in fanout:
                for y in up.get(row[1], ()):
                    _merge(row[0], y, row[2], row[3])

        # Fan-in mirror: requested target containers anchored; far side
        # resolved up to strictly shallower requested sources.
        depths = sorted({d for d in tgt_containers.values()})
        for dy in depths:
            ys = [u for u, d in tgt_containers.items() if d == dy]
            xs = [u for u, d in src_containers.items() if d < dy]
            if not xs or not ys:
                continue
            fanin = []
            for y_label, y_bucket in await self._label_buckets(ys):
                y_anchor = f"(y:{y_label})" if y_label else "(y)"
                for i in range(0, len(y_bucket), batch):
                    fanin.extend(await run_proj(
                        f"MATCH (s2)-[r:AGGREGATED]->{y_anchor} "
                        f"WHERE y.urn IN $ys AND r.sourceDepth <= r.targetDepth "
                        f"RETURN y.urn, s2.urn, r.weight, r.sourceEdgeTypes "
                        f"LIMIT {cap}",
                        {"ys": y_bucket[i:i + batch]},
                    ))
            up = await chain_resolve(
                [row[1] for row in fanin if row and row[1]], xs)
            for row in fanin:
                for x in up.get(row[1], ()):
                    _merge(x, row[0], row[2], row[3])

        return [[x, y, w, tl] for (x, y), (w, tl) in cells.items()]

    async def _synthesize_raw_lineage_pairs(
        self,
        source_urns: List[str],
        target_urns: Optional[List[str]],
        lineage_edges: Optional[List[str]],
        *,
        timeout: Optional[float] = None,
        pressure: Optional["_ReadPressure"] = None,
        deadline: Optional[float] = None,
    ) -> list:
        """Aggregate raw lineage edges between the requested URN sets into
        the same row shape as the AGGREGATED read (sUrn, tUrn, weight,
        types) — one row per (s, t) pair, weight = parallel-edge count.
        Under the store's per-query pressure a batch is split by URN
        (``_read_with_ladder``) and a loss recorded on ``pressure``; a
        batch the read's clock (``deadline``) no longer fits is not started
        and is recorded as a ``timeout`` loss.

        This is the read-side replacement for the leaf↔leaf mirror pairs
        the pipeline stopped materializing. Runs on the SOURCE graph
        (raw lineage lives there even in dedicated projection mode) with
        a URN-index-driven MATCH, grouped server-side.
        """
        from ..config.resilience import AGGREGATED_SOURCE_URN_BATCH_SIZE

        ltypes = self._alias_rel_types(
            [t for t in (lineage_edges or []) if t and t != "AGGREGATED"]
        )
        if not ltypes:
            return []

        # Anchors label-qualified per source bucket — an unlabeled
        # ``s.urn IN $list`` is a full scan on builds without a
        # label-less URN index; the "" bucket keeps the unlabeled form.
        # Per target bucket instead when the targets are far fewer
        # (``_anchor_on_targets``), as the stored-cell read does.
        by_target = _anchor_on_targets(source_urns, target_urns)
        anchored = "targetUrns" if by_target else "sourceUrns"
        # The source graph, under the source's identity: before a source's
        # first aggregation run — when nothing is stamped yet — this is all
        # the canvas's container lines are made of. (`<>` drops an end with
        # no identity at all: it compares as null.)
        ident = self._identity_property()
        s_of, t_of = _ident_of(ident, "s"), _ident_of(ident, "t")
        ends = (f"AND type(r) IN $ltypes AND {s_of} <> {t_of} "
                f"RETURN {s_of} AS sUrn, {t_of} AS tUrn, "
                "count(r) AS weight, collect(DISTINCT type(r)) AS types")

        def _cypher_for(label: str) -> str:
            if by_target:
                return (
                    f"MATCH (s)-[r]->(t{':' + label if label else ''}) "
                    f"WHERE {_ident_match(ident, 't', 'targetUrns')} "
                    + (f"AND {s_of} IN $sourceUrns " if source_urns else "")
                    + ends
                )
            anchor = f"(s:{label})" if label else "(s)"
            if target_urns:
                return (
                    f"MATCH {anchor}-[r]->(t) "
                    f"WHERE {_ident_match(ident, 's', 'sourceUrns')} AND {t_of} IN $targetUrns "
                    + ends
                )
            return (
                f"MATCH {anchor}-[r]->(t) "
                f"WHERE {_ident_match(ident, 's', 'sourceUrns')} "
                + ends
            )

        record = pressure if pressure is not None else _ReadPressure()

        async def _run_batch(label: str, batch: List[str]) -> list:
            base: Dict[str, Any] = {"ltypes": list(ltypes)}
            if by_target:
                if source_urns:
                    base["sourceUrns"] = source_urns
            elif target_urns:
                base["targetUrns"] = target_urns

            async def issue(sub: List[str]) -> list:
                if _read_spent(deadline):
                    record.degrade("timeout")
                    return []
                result = await self._ro_query(
                    _cypher_for(label), params={**base, anchored: sub},
                    timeout=_within(timeout, deadline),
                )
                return result.result_set or []

            try:
                return await self._read_with_ladder(issue, batch, pressure=record)
            except Exception as e:
                # Recorded like every other lost batch, so the answer says
                # it is short instead of being cached as complete.
                logger.warning(f"Raw lineage pair synthesis failed: {e}")
                record.degrade(_lost_batch_kind(e))
                return []

        batch_size = AGGREGATED_SOURCE_URN_BATCH_SIZE
        runs: List[Tuple[str, List[str]]] = []
        for label, bucket in await self._label_buckets(target_urns if by_target else source_urns):
            for i in range(0, len(bucket), batch_size):
                runs.append((label, bucket[i:i + batch_size]))
        batch_results = await asyncio.gather(*[_run_batch(l, b) for l, b in runs])
        return [row for rows in batch_results for row in rows]

    async def _read_with_ladder(
        self,
        issue: Callable[[List[str]], Awaitable[list]],
        urns: List[str],
        *,
        pressure: "_ReadPressure",
        floor: int = 1,
        timeout_splits: int = 0,
    ) -> list:
        """Issue one URN-batched read; under the store's per-query pressure
        split the batch in halves and read each — down to ``floor`` URNs
        for a memory refusal, at most ``_READ_TIMEOUT_NARROWINGS`` deep for
        a timeout — where a batch still refused is given up: its rows lost,
        the loss recorded on ``pressure`` so the result says why it is
        short. ``issue`` runs the query for a batch and raises on failure; a
        failure that is not pressure propagates unchanged."""
        try:
            return await issue(urns)
        except Exception as exc:
            kind = _pressure_kind(exc)
            if kind is None or kind == "connection":
                # Splitting the batch cannot reach a node that is away.
                raise
            pressure.note(kind)
            what = "exceeded the per-query memory ceiling" if kind == "memory" else "timed out"
            exhausted = kind == "timeout" and timeout_splits >= _READ_TIMEOUT_NARROWINGS
            if len(urns) <= floor or exhausted:
                pressure.degrade(kind)
                logger.warning(
                    "Aggregated read on %s %s for a batch of %d URN%s — that part of "
                    "the answer is missing.",
                    self._graph_name, what, len(urns), "" if len(urns) == 1 else "s",
                )
                return []
            pressure.narrowed_batches += 1
            deeper = timeout_splits + (1 if kind == "timeout" else 0)
            mid = len(urns) // 2
            out = await self._read_with_ladder(
                issue, urns[:mid], pressure=pressure, floor=floor, timeout_splits=deeper,
            )
            out.extend(await self._read_with_ladder(
                issue, urns[mid:], pressure=pressure, floor=floor, timeout_splits=deeper,
            ))
            return out

    def _limits_endpoint(self) -> str:
        """The node whose limits a read is bounded by — for the canvas's way
        to the limits dialog: the node with the lowest known per-query
        ceiling, else the configured endpoint."""
        known = {
            ep: int(v["query_mem_capacity"]) for ep, v in self._known_server_limits().items()
            if v.get("query_mem_capacity")
        }
        if known:
            return min(known, key=known.__getitem__)
        return self._endpoint_label()

    def _rows_to_aggregated_result(
        self,
        rows: list,
        *,
        last_materialized_at: Optional[str] = None,
        degraded: bool = False,
        stale: bool = False,
        stale_reason: Optional[str] = None,
        stamp_version: Optional[int] = None,
        regime: Optional[str] = None,
        degraded_detail: Optional[Dict[str, Any]] = None,
        truncation_reason: Optional[str] = None,
    ) -> AggregatedEdgeResult:
        """Convert raw Cypher result rows into AggregatedEdgeResult."""
        from ..config.resilience import AGGREGATED_EDGE_RESULT_CAP
        aggregated = []
        total_edges = 0
        for row in rows:
            s_urn, t_urn, weight, types = _identity_str(row[0]), _identity_str(row[1]), row[2], row[3]
            if s_urn is None or t_urn is None:
                continue        # an end with no identity: nothing to draw the line to
            w = int(weight) if weight else 1
            edge_types = types if isinstance(types, list) else [str(types)] if types else []
            aggregated.append(AggregatedEdgeInfo(
                id=f"agg-{s_urn}-{t_urn}",
                sourceUrn=s_urn,
                targetUrn=t_urn,
                edgeCount=w,
                edgeTypes=edge_types,
                confidence=1.0,
                sourceEdgeIds=[],
            ))
            total_edges += w
        return AggregatedEdgeResult(
            aggregatedEdges=aggregated,
            totalSourceEdges=total_edges,
            truncated=degraded or len(aggregated) >= AGGREGATED_EDGE_RESULT_CAP,
            lastMaterializedAt=last_materialized_at,
            stale=stale or bool(stale_reason),
            staleReason=stale_reason,
            stampVersion=stamp_version,
            regime=regime,
            degradedDetail=degraded_detail,
            truncationReason=truncation_reason,
        )

    # ------------------------------------------------------------------ #
    # Trace v2 — Cypher-native, ontology-aware lineage                    #
    #                                                                     #
    # Filters AGGREGATED edges by node-level (s.level/t.level) at the    #
    # database layer. Per-hop set-based BFS orchestrated in Python — the  #
    # hot path is a single UNWIND $frontier MATCH per hop, capped by     #
    # LIMIT. Cost is proportional to result size, not graph size.        #
    #                                                                     #
    # Assumes ``in_source`` projection mode (the default): AGGREGATED    #
    # edges and source nodes live in the same graph, so the level filter #
    # can join on s.level/t.level. ``dedicated`` mode requires the       #
    # materializer to project node levels onto shadow nodes — out of     #
    # scope here.                                                         #
    # ------------------------------------------------------------------ #

    @_snapshots_identity
    async def trace_at_level(
        self,
        urn: str,
        level: int,
        upstream_depth: int,
        downstream_depth: int,
        lineage_edge_types: List[str],
        containment_edge_types: List[str],
        max_nodes: int,
        timeout_ms: int,
        include_containment_edges: bool = False,
        include_inherited_lineage: bool = True,
    ) -> TraceResult:
        await self._ensure_connected()
        deadline = time.monotonic() + (timeout_ms / 1000.0)

        # Normalize edge type lists to UPPERCASE — matches what type(r) returns
        # in FalkorDB and what set_containment_edge_types stores internally.
        ctypes = [t.upper() for t in (containment_edge_types or [])]
        ltypes = [t.upper() for t in (lineage_edge_types or [])] if lineage_edge_types else None
        # Per-source alignment (Task E): translate the uppercased declared types to THIS
        # graph's observed spellings so the case-sensitive :TYPE / type(r) IN patterns below
        # match a differently-cased graph. Identity for governed/canonical graphs.
        ctypes = self._alias_rel_types(ctypes)
        ltypes = self._alias_rel_types(ltypes) if ltypes else ltypes

        # Focus node — needed for the response shape regardless of trace
        # outcome. Wave 1: the root-anchor walk is independent of the focus
        # payload, so run it CONCURRENTLY (optimistic — discarded when the
        # focus's level turns out unknown). The anchor phase used to be 5-7
        # strictly sequential round-trips; against a remote FalkorDB each
        # paid full RTT.
        root_anchor_task = None
        if level == 0 and ctypes:
            root_anchor_task = asyncio.ensure_future(
                self._resolve_root_anchor(urn, ctypes))
        try:
            focus_node = await self.get_node(urn)
        except Exception:
            if root_anchor_task is not None:
                root_anchor_task.cancel()
            raise
        focus_level = self._get_node_level(focus_node.entity_type) if focus_node else level
        focus_entity_type = str(focus_node.entity_type) if focus_node else "unknown"

        # Cold-start / drift observability: the probe at
        # _check_levels_backfilled logs once per digest when stamps are
        # missing or stale. We do NOT re-log here per trace — the probe's
        # one-time log is enough and per-request logging spams when many
        # traces run against the same provider.
        #
        # The trace path itself stays correct in either state: stamped
        # edges take the level-pair fast path; unstamped (or -1-stamped)
        # edges fall back to the label-scan path inside
        # _expand_aggregated_set.

        # 1. Resolve anchor at the requested level (climb containment if needed).
        #
        #    Skeleton-first (level=0) branches:
        #      (a) focus_level known + ctypes present → try root anchor.
        #          If found at level 0, anchor there. If found at level>0
        #          (orphan), anchor there and report fallbackLevel. If
        #          resolution fails, fall through to legacy resolver.
        #      (b) focus_level unknown (ontology doesn't declare a level
        #          for the focus's entity type, e.g. a generator-declared
        #          "layer") →
        #          skip root-anchor entirely. Anchor at the focus itself
        #          and signal effective_level=-1 so _expand_aggregated_set
        #          uses the peer-label fallback (same-label neighbours
        #          only). This is what stops layer→layer trace from
        #          spilling into attributes.
        fallback_level: Optional[int] = None
        effective_level = level
        if root_anchor_task is not None and (focus_level is None):
            # Optimistic wave-1 walk not needed on this branch.
            root_anchor_task.cancel()
        if level == 0 and ctypes and focus_level is not None:
            root_urn, root_level = await root_anchor_task
            if root_level == 0:
                anchor_urn = root_urn
            elif root_level > 0:
                anchor_urn = root_urn
                effective_level = root_level
                fallback_level = root_level
            else:
                anchor_urn = await self._resolve_anchor_at_level(urn, level, ctypes)
                if anchor_urn == urn and focus_level != 0:
                    effective_level = focus_level
                    fallback_level = focus_level
        elif level == 0 and focus_level is None:
            # Ontology has no declared level for the focus's entity type.
            # Anchor at the focus and rely on peer-label rollup downstream.
            anchor_urn = urn
            effective_level = -1
            fallback_level = -1
        else:
            anchor_urn = await self._resolve_anchor_at_level(urn, level, ctypes)

        # 2. Inherited-lineage fallback. Wave 2: the has-lineage existence
        # probe and the anchor node fetch are independent — gather them.
        is_inherited = False
        inherited_from = None
        if include_inherited_lineage:
            has_lineage, anchor_node = await asyncio.gather(
                self._has_aggregated_at_level(anchor_urn, effective_level, ltypes),
                self.get_node(anchor_urn) if anchor_urn != urn
                else _completed(focus_node),
            )
            if not has_lineage:
                parent = await self._find_ancestor_with_lineage(
                    anchor_urn, effective_level, ctypes, ltypes)
                if parent and parent != anchor_urn:
                    inherited_from = anchor_urn
                    anchor_urn = parent
                    is_inherited = True
                    anchor_node = await self.get_node(anchor_urn)
        else:
            anchor_node = (
                focus_node if anchor_urn == urn
                else await self.get_node(anchor_urn)
            )

        # 3. Seed BFS state
        nodes_by_urn: Dict[str, GraphNode] = {}
        if anchor_node:
            nodes_by_urn[anchor_urn] = anchor_node
        edges_by_id: Dict[str, GraphEdge] = {}
        upstream_urns: Set[str] = set()
        downstream_urns: Set[str] = set()
        visited: Set[str] = {anchor_urn}
        up_frontier: Set[str] = {anchor_urn} if upstream_depth > 0 else set()
        down_frontier: Set[str] = {anchor_urn} if downstream_depth > 0 else set()
        truncation_reason: Optional[str] = None
        # Per-source-URN contribution counts. After BFS, any source that hit
        # TRACE_DEGREE_CAP is a mega-node candidate — emitted in meta.megaNodes
        # so the UI can render a "+N more" chip and offer targeted re-expand.
        per_source_count: Dict[str, int] = {}

        # 4. Per-hop set-based expansion
        max_depth = max(upstream_depth, downstream_depth)
        for hop in range(max_depth):
            remaining_secs = deadline - time.monotonic()
            if remaining_secs <= 0:
                truncation_reason = "timeout"
                break
            if len(nodes_by_urn) >= max_nodes:
                truncation_reason = "max_nodes"
                break
            budget = max_nodes - len(nodes_by_urn)

            # Build frontier→label maps from already-fetched nodes. New
            # frontier members were hydrated by the previous hop's
            # `rec.get("node")` payload, so their entity_type is known
            # without an extra round-trip.
            up_labels = {
                u: _sanitize_label(str(nodes_by_urn[u].entity_type))
                for u in up_frontier if u in nodes_by_urn
            }
            down_labels = {
                u: _sanitize_label(str(nodes_by_urn[u].entity_type))
                for u in down_frontier if u in nodes_by_urn
            }

            # Per-hop wall-clock budget. Up to two directions run in
            # parallel, each issuing 1-2 sub-queries — splitting the
            # remaining budget across them lets a slow hop fail fast
            # rather than starving subsequent hops.
            hop_timeout_secs = max(0.6, min(1.5, remaining_secs / 2))

            tasks = []
            if hop < upstream_depth and up_frontier:
                tasks.append(("up", self._expand_aggregated_set(
                    list(up_frontier), up_labels, "incoming",
                    effective_level, ltypes, budget, hop_timeout_secs,
                    default_peer_label=focus_entity_type,
                )))
            if hop < downstream_depth and down_frontier:
                tasks.append(("down", self._expand_aggregated_set(
                    list(down_frontier), down_labels, "outgoing",
                    effective_level, ltypes, budget, hop_timeout_secs,
                    default_peer_label=focus_entity_type,
                )))
            if not tasks:
                break

            results = await asyncio.gather(
                *(t[1] for t in tasks), return_exceptions=True
            )

            new_up: Set[str] = set()
            new_down: Set[str] = set()
            for (direction, _), recs in zip(tasks, results):
                if isinstance(recs, Exception):
                    logger.warning("trace_at_level expand (%s) failed: %s", direction, recs)
                    continue
                for rec in recs:
                    edge_id = rec["edgeId"]
                    if edge_id not in edges_by_id:
                        # Use the actual relationship type — AGGREGATED for
                        # rolled-up lineage, or the raw lineage type
                        # (TRANSFORMS, FLOWS_TO, …) when tracing at fine-
                        # grained levels where lineage is not pre-aggregated.
                        actual_type = rec.get("edgeType") or "AGGREGATED"
                        edges_by_id[edge_id] = GraphEdge(
                            id=edge_id,
                            sourceUrn=rec["sourceUrn"],
                            targetUrn=rec["targetUrn"],
                            edgeType=actual_type,
                            properties={
                                "sourceEdgeTypes": rec.get("edgeTypes") or [actual_type],
                                "weight": rec.get("weight") or 1,
                            },
                        )
                        # Track aggregated edges per anchor (the frontier-side
                        # URN). Direction-aware: for upstream BFS the anchor
                        # is the target; for downstream it's the source.
                        if actual_type == "AGGREGATED":
                            anchor_for_count = (
                                rec["targetUrn"] if direction == "up"
                                else rec["sourceUrn"]
                            )
                            per_source_count[anchor_for_count] = (
                                per_source_count.get(anchor_for_count, 0) + 1
                            )
                    new_node = rec.get("node")
                    if new_node and new_node.urn not in nodes_by_urn:
                        nodes_by_urn[new_node.urn] = new_node
                    other_urn = rec["sourceUrn"] if direction == "up" else rec["targetUrn"]
                    if other_urn not in visited:
                        visited.add(other_urn)
                        if direction == "up":
                            new_up.add(other_urn)
                            upstream_urns.add(other_urn)
                        else:
                            new_down.add(other_urn)
                            downstream_urns.add(other_urn)

            up_frontier = new_up
            down_frontier = new_down
            if not up_frontier and not down_frontier:
                break

        # SAFETY NET: if skeleton-first (level=0) yielded zero lineage edges,
        # retry at the focus's own level (legacy "auto" peer-rollup). Two
        # paths trigger this:
        #   (a) focus_level known → retry at that int level
        #   (b) focus_level None (ontology missing the focus's level) →
        #       retry with level=-1 (sentinel meaning "no level filter,
        #       use peer-label fallback in _expand_aggregated_set")
        # The frontend safety-net memo: never return empty when the wire
        # had lineage to give. One retry; no recursion.
        remaining_after_bfs = deadline - time.monotonic()
        needs_retry = (
            not edges_by_id
            and level == 0
            and effective_level == 0
            and not is_inherited  # don't retry if inherited-fallback already moved us
            and (
                (focus_level is not None and focus_level != 0)
                or focus_level is None
            )
        )
        if needs_retry and remaining_after_bfs < 0.4 * (timeout_ms / 1000.0):
            # The retry re-runs the WHOLE BFS — without a floor it could
            # consume the tail of the budget and starve hydration, turning
            # a truncated-but-usable answer into a 504. Skip and report.
            logger.info(
                "trace: skipping focus-level retry for %s — only %.1fs of "
                "%.1fs budget left (<40%%)", urn, remaining_after_bfs,
                timeout_ms / 1000.0,
            )
            truncation_reason = truncation_reason or "timeout"
            needs_retry = False
        if needs_retry:
            retry_level = focus_level if focus_level is not None else -1
            logger.info(
                "trace: level=0 yielded no lineage for %s (focus_level=%s) — "
                "retrying at level=%s (peer-rollup)", urn, focus_level, retry_level,
            )
            effective_level = retry_level
            fallback_level = retry_level
            # Re-anchor at focus URN itself for peer rollup at focus level
            anchor_urn = urn
            anchor_node = focus_node
            if anchor_node:
                nodes_by_urn = {anchor_urn: anchor_node}
            else:
                nodes_by_urn = {}
            edges_by_id = {}
            upstream_urns = set()
            downstream_urns = set()
            visited = {anchor_urn}
            up_frontier = {anchor_urn} if upstream_depth > 0 else set()
            down_frontier = {anchor_urn} if downstream_depth > 0 else set()
            per_source_count = {}

            # Single retry pass — same loop body, but bounded (depth
            # additionally capped: a fine-level retry over a deep graph
            # multiplies per-hop waves against the leftover budget).
            for hop in range(min(max_depth, 5)):
                remaining_secs = deadline - time.monotonic()
                if remaining_secs <= 0:
                    truncation_reason = "timeout"
                    break
                if len(nodes_by_urn) >= max_nodes:
                    truncation_reason = "max_nodes"
                    break
                budget = max_nodes - len(nodes_by_urn)
                up_labels = {
                    u: _sanitize_label(str(nodes_by_urn[u].entity_type))
                    for u in up_frontier if u in nodes_by_urn
                }
                down_labels = {
                    u: _sanitize_label(str(nodes_by_urn[u].entity_type))
                    for u in down_frontier if u in nodes_by_urn
                }
                hop_timeout_secs = max(0.6, min(1.5, remaining_secs / 2))
                tasks = []
                if hop < upstream_depth and up_frontier:
                    tasks.append(("up", self._expand_aggregated_set(
                        list(up_frontier), up_labels, "incoming",
                        effective_level, ltypes, budget, hop_timeout_secs,
                        default_peer_label=focus_entity_type,
                    )))
                if hop < downstream_depth and down_frontier:
                    tasks.append(("down", self._expand_aggregated_set(
                        list(down_frontier), down_labels, "outgoing",
                        effective_level, ltypes, budget, hop_timeout_secs,
                        default_peer_label=focus_entity_type,
                    )))
                if not tasks:
                    break
                results = await asyncio.gather(*(t[1] for t in tasks), return_exceptions=True)
                new_up: Set[str] = set()
                new_down: Set[str] = set()
                for (direction, _), recs in zip(tasks, results):
                    if isinstance(recs, Exception):
                        logger.warning("trace_at_level retry expand (%s) failed: %s", direction, recs)
                        continue
                    for rec in recs:
                        edge_id = rec["edgeId"]
                        if edge_id not in edges_by_id:
                            actual_type = rec.get("edgeType") or "AGGREGATED"
                            edges_by_id[edge_id] = GraphEdge(
                                id=edge_id,
                                sourceUrn=rec["sourceUrn"],
                                targetUrn=rec["targetUrn"],
                                edgeType=actual_type,
                                properties={
                                    "sourceEdgeTypes": rec.get("edgeTypes") or [actual_type],
                                    "weight": rec.get("weight") or 1,
                                },
                            )
                        new_node = rec.get("node")
                        if new_node and new_node.urn not in nodes_by_urn:
                            nodes_by_urn[new_node.urn] = new_node
                        other_urn = rec["sourceUrn"] if direction == "up" else rec["targetUrn"]
                        if other_urn not in visited:
                            visited.add(other_urn)
                            if direction == "up":
                                new_up.add(other_urn)
                                upstream_urns.add(other_urn)
                            else:
                                new_down.add(other_urn)
                                downstream_urns.add(other_urn)
                up_frontier = new_up
                down_frontier = new_down
                if not up_frontier and not down_frontier:
                    break

        # 5. ALWAYS hydrate the containment chain. A trace returns lineage URNs
        # at whatever level was requested (peer-level by default, finer levels
        # via expand). For the canvas to position those URNs in the layered
        # hierarchy it needs every containment ancestor (Dataset → Container →
        # Domain) AND the parent-child edges linking them. Without this the
        # frontend treats trace nodes as orphans, layer assignment can't place
        # them, and the user sees nothing — which is exactly the schemaField
        # trace bug. The `include_containment_edges` flag is intentionally
        # ignored here: hierarchy context is non-optional for trace responses.
        containment_edges_list: List[GraphEdge] = []
        if ctypes and nodes_by_urn and (deadline - time.monotonic()) < 2.0:
            # Not enough budget left to hydrate ancestors safely — return
            # the lineage skeleton as a truncated 200 (the FE tolerates a
            # missing chain via the ancestors_failed path) instead of
            # racing the middleware 504.
            truncation_reason = truncation_reason or "ancestors_failed"
        elif ctypes and nodes_by_urn:
            chains: Dict[str, List[str]] = {}
            try:
                chains = await self._compute_and_store_ancestors_bulk(
                    list(nodes_by_urn.keys()),
                )
            except Exception as exc:
                # A shed is "ask again in a moment" (429 + Retry-After), not
                # a trace with every chain dropped.
                if _is_load_shed(exc):
                    raise
                # Lineage was already collected; surface the partial result
                # via truncationReason so the frontend safety-net renders
                # the lineage without the (now-missing) ancestor chain.
                truncation_reason = truncation_reason or "ancestors_failed"
            seen_anc: Set[str] = set()
            ancestor_urns: List[str] = []
            for chain in chains.values():
                for ancestor in chain or []:
                    if ancestor and ancestor not in seen_anc:
                        seen_anc.add(ancestor)
                        ancestor_urns.append(ancestor)
            new_ancestors = [u for u in ancestor_urns if u not in nodes_by_urn]
            if new_ancestors:
                ancestor_nodes = await self.get_nodes_batch(new_ancestors)
                for n in ancestor_nodes:
                    if n:
                        nodes_by_urn[n.urn] = n
            # Containment edges between every returned node — both lineage
            # participants and their hydrated ancestors. The chains just
            # computed are passed through so the pair derivation doesn't
            # re-fetch them (one Redis wave saved per trace).
            if len(nodes_by_urn) > 1:
                containment_edges_list = await self._fetch_containment_edges(
                    list(nodes_by_urn.keys()), ctypes, chains=chains,
                    labels={u: str(n.entity_type) for u, n in nodes_by_urn.items() if n.entity_type},
                )

        # Mega-node detection: any anchor whose AGGREGATED contribution
        # exceeded the per-source degree cap is reported back to the
        # engine via a private attribute. Used by ContextEngine to fill
        # TraceMeta.megaNodes — the UI renders a "+N more" chip and
        # offers a targeted re-expand.
        mega_nodes_dicts: List[Dict[str, Any]] = []
        for source_urn, count in per_source_count.items():
            if count >= self.TRACE_DEGREE_CAP:
                direction_hint = (
                    "downstream" if source_urn in downstream_urns or source_urn == anchor_urn
                    else "upstream"
                )
                mega_nodes_dicts.append({
                    "urn": source_urn,
                    "shown": count,
                    "total": count,  # actual total unknown without extra round-trip
                    "direction": direction_hint,
                })
                if truncation_reason is None:
                    truncation_reason = "degree_cap"

        result = TraceResult(
            nodes=list(nodes_by_urn.values()),
            edges=list(edges_by_id.values()),
            containmentEdges=containment_edges_list,
            upstreamUrns=upstream_urns,
            downstreamUrns=downstream_urns,
            focus=TraceFocus(
                urn=urn,
                level=focus_level if focus_level is not None else level,
                entityType=focus_entity_type,
            ),
            effectiveLevel=effective_level,
            isInherited=is_inherited,
            inheritedFromUrn=inherited_from,
            truncated=(truncation_reason is not None),
            truncationReason=truncation_reason,
        )
        # Stash extras outside the pydantic schema for the engine to read.
        # `object.__setattr__` bypasses pydantic's __setattr__ guard so we
        # don't have to widen the public model just for transport.
        if mega_nodes_dicts:
            object.__setattr__(result, "_mega_nodes", mega_nodes_dicts)
        if fallback_level is not None:
            object.__setattr__(result, "_fallback_level", fallback_level)
        return result

    @_snapshots_identity
    async def trace_closure(
        self,
        urn: str,
        upstream_depth: int,
        downstream_depth: int,
        lineage_edge_types: List[str],
        containment_edge_types: List[str],
        max_nodes: int,
        timeout_ms: int,
        seed_urns: Optional[List[str]] = None,
        exclude_urns: Optional[List[str]] = None,
        after_cursor: Optional[str] = None,
        seed_cursor: Optional[str] = None,
    ) -> TraceClosureResult:
        """Focus-scoped, regime-independent lineage closure — ONE step of a walk.

        Walks RAW lineage edges outward from the focus (upstream + downstream)
        as a bounded per-hop frontier BFS (``_expand_raw_lineage_set``),
        gathering exactly the leaves that participate in THIS focus's lineage —
        not its container's. Depends on NO ``:AGGREGATED`` cells, so it is
        correct at the finest grain even in boundary regime where leaf rollups
        are never materialised (the "trace disappears at the attribute level"
        bug). Always hydrates the containment ancestor chain so the canvas can
        nest the participants — containment is used to PLACE nodes, never as a
        lineage hop.

        Bounded like ``trace_at_level``: the engine deadline (< the middleware
        tier) makes it truncate to a 200 with a ``truncationReason`` rather than
        race a 504; ``max_nodes`` caps the working set. Python is a frontier
        cursor + a visited set (cycle-safe on any cyclic graph); every
        set-shaped step is one label-qualified index-seeking Cypher.

        The walk is SERVER-DRIVEN one step at a time — the client keeps the
        graph it has accumulated and asks for the next step — so three
        parameters describe where it already is:

        ``seed_urns``    start the hops from these known lineage participants
                         instead of deriving a seed from the focus. A walk
                         CONTINUATION: the client is expanding a frontier node,
                         not re-anchoring on the focus.
        ``exclude_urns`` nodes the client already holds. They are never
                         re-shipped in ``nodes``, but an EDGE into one still
                         is — that seam edge is what stitches this step onto
                         the graph the client already has. It says nothing
                         about where the walk may START: a node named in
                         ``seed_urns`` is walked from (and hydrated with the
                         rest of the working set) whether or not it is also
                         excluded, which is the only shape a real client
                         ever sends.
        ``after_cursor`` page ONE node's adjacency in ONE direction instead of
                         walking: the fallback for a hub with more lineage than
                         a hop can carry. ``e:<edge id>`` names the NEXT id to
                         consider, so ``e:0`` is from the start.

        THE WALK IS DEGREE-EXACT (see ``_walk_anchors``). Anchors — the focus
        or its lineage-bearing descendants, in urn order — are walked in the
        longest prefix whose ``node + degree`` estimate fits the remaining
        budget, so every anchor a page ships is COMPLETE in each requested
        direction, ``len(discovered)`` never exceeds ``max_nodes``, and a page
        is a pure function of (graph, request). What did not fit:

        * a descendant the page could not afford is the next page's first
          anchor: ``seedCursor = "s:<urn>"`` (INCLUSIVE — the next anchor to
          consider), legal with ``seed_urns`` too;
        * an explicit seed or a hop>=2 ring member that did not fit is a
          CURSOR-LESS frontier entry with ``reason == "cut"`` — re-root it via
          ``seed_urns`` (batchable, hundreds per request);
        * a hub no page can hold is paged by edge id and carries a REAL
          ``e:<next id>`` cursor; ``e:0`` is never minted.

        ``frontierUp``/``frontierDown`` name the boundary nodes the walk did NOT
        finish, carrying the full-graph degree in that direction when it is
        known, so the canvas can offer "+N more" instead of presenting a
        bounded closure as the whole truth, and ``reason`` saying whether the
        BUDGET stopped there (``cut`` — a one-hop client completes it hands-
        free) or the requested DEPTH did (``depth`` — the next hop, a pill). A
        boundary node whose adjacency is already fully on screen is NOT
        frontier: it is an honest dead end. Nothing is lost silently: a failed
        query files its anchors as cut under ``truncationReason == "timeout"``,
        a failed enumeration is ``seed_failed``, missing hydration is
        ``nodes_failed`` (its dangling edges dropped), and any failure outranks
        ``max_nodes`` in the reported reason.
        """
        await self._ensure_connected()
        deadline = time.monotonic() + (timeout_ms / 1000.0)

        # Normalize + per-graph case-align the declared rel-type sets (the
        # case-sensitive [:TYPE] / type(r) patterns need the graph's spelling).
        ltypes = [t.upper() for t in (lineage_edge_types or [])]
        ctypes = [t.upper() for t in (containment_edge_types or [])]
        ltypes = self._alias_rel_types(ltypes) if ltypes else ltypes
        ctypes = self._alias_rel_types(ctypes) if ctypes else ctypes

        try:
            focus_node = await self.get_node(urn)
        except Exception:
            focus_node = None
        focus_level = self._get_node_level(focus_node.entity_type) if focus_node else None
        focus_entity_type = str(focus_node.entity_type) if focus_node else "unknown"
        focus_label = focus_entity_type if focus_node else ""

        excluded: Set[str] = set(exclude_urns or [])
        seed_truncated = False

        # ---- the walk state --------------------------------------------
        # Every walk query is bounded by the REQUEST deadline minus a reserve
        # for hydration/containment, capped per query — not clamped to a flat
        # 1.5 s, which on wide estates timed out silently and shipped pages
        # that claimed to be complete.
        walk_deadline = deadline - min(10.0, CLOSURE_WALK_RESERVE_FRACTION * (timeout_ms / 1000.0))
        st = _ClosureWalk(
            ltypes=ltypes, max_nodes=max_nodes, deadline=deadline, walk_deadline=walk_deadline,
            excluded=excluded, visited=set(excluded), discovered=set(),
        )
        # Depth boundary: rings still growing when the requested depth ended.
        depth_up: Dict[str, None] = {}
        depth_down: Dict[str, None] = {}
        next_seed_after: Optional[str] = None
        seed_after = (
            seed_cursor[2:]
            if seed_cursor and seed_cursor.startswith("s:") and len(seed_cursor) > 2
            else None
        )

        if after_cursor is not None:
            # ---- paging shape: one node, one direction, one page ----------
            # No seed walk and no BFS: the client is draining a single hub it
            # already has, so re-walking would re-ship everything around it.
            try:
                after_id = int(after_cursor[2:])
            except (TypeError, ValueError):
                # The endpoint guarantees ^e:\d+$; if something else arrives,
                # refuse rather than silently page from the start (which would
                # re-ship a page the client already holds).
                raise ValueError("invalid cursor")
            up = int(upstream_depth) > 0
            side = "up" if up else "down"
            anchor_label = await self._get_cached_label(urn) or focus_label
            st.discovered.add(urn)
            st.visited.add(urn)
            st.labels[urn] = anchor_label
            rows, last_edge_id = await self._page_raw_lineage_single(
                urn, anchor_label, "incoming" if up else "outgoing", ltypes,
                after_id, max_nodes, st.query_timeout(),
            )
            if rows is None:
                # The page could not be read: say so, and hand the SAME cursor
                # back so the client resumes exactly where it was.
                st.reasons.append("timeout")
                (st.cut_up if up else st.cut_down)[urn] = None
                st.paged[(urn, side)] = after_cursor
            else:
                # The anchor and the client's known set are "already visited":
                # their edges still ship (the seam), the nodes are not
                # re-shipped and not re-attributed to a direction the client
                # already filed them under.
                for rec in rows:
                    if not st.addressable(rec):
                        continue
                    st.record_edge(rec)
                    other = rec.get("otherUrn")
                    if not other or other in st.visited:
                        continue
                    st.visited.add(other)
                    st.discovered.add(other)
                    st.labels[other] = rec.get("otherLabel") or ""
                    (st.upstream_urns if up else st.downstream_urns).add(other)
                    # A partner arrives here UNWALKED — the page read the
                    # ANCHOR's adjacency, never this node's — so it is filed
                    # like a ring the last allowed hop discovered: a depth
                    # candidate, probed below and kept only if it has more
                    # than the client can see.
                    (depth_up if up else depth_down)[other] = None
                if len(rows) >= max_nodes:
                    # A FULL page means there is more of this node's adjacency;
                    # the cursor names the NEXT id to consider.
                    (st.cut_up if up else st.cut_down)[urn] = None
                    if last_edge_id is not None:
                        st.paged[(urn, side)] = f"e:{last_edge_id + 1}"
                    st.reasons.append("max_nodes")
        else:
            # ---- seed: enumerate the anchors, then walk hop 1 exactly ----
            # A SEED IS AN INSTRUCTION, NOT A CANDIDATE. ``exclude_urns``
            # says what must not be re-SHIPPED; it never says where the walk
            # may START (a client's seeds are by construction nodes it already
            # holds). And a seed that stands for finer things resolves to
            # them: lineage lives at the leaves, a table carries none of its
            # own, so ``seedUrns:[table]`` walks the table's columns — paged
            # by keyset exactly like a focus-anchored seed.
            up_active = int(upstream_depth) > 0
            down_active = int(downstream_depth) > 0
            roots: List[Tuple[str, str]] = []
            desc: List[Tuple[str, str]] = []
            enum_failed = False
            if seed_urns:
                wanted = sorted(dict.fromkeys(seed_urns))
                labels = await self._resolve_urn_labels_bulk(wanted) if wanted else {}
                roots = [(u, labels.get(u) or "") for u in wanted]
                desc, enum_failed = await self._descendant_lineage_seed(
                    wanted, labels, ltypes, ctypes, max_nodes + 1, st.query_timeout(),
                    after_urn=seed_after,
                )
                if seed_after:
                    # A continuation of a seed list's descendants: the named
                    # seeds were walked on page one. They stay pre-visited
                    # (a seam edge into one still ships) but are not
                    # re-walked and not re-shipped.
                    for u, lbl in roots:
                        st.visited.add(u)
                        st.labels.setdefault(u, lbl)
                    roots = []
            else:
                anchors, enum_failed = await self._collect_lineage_seed(
                    urn, focus_label, ltypes, ctypes, max_nodes + 1, st.query_timeout(),
                    after_urn=seed_after,
                )
                roots = [a for a in anchors if a[0] == urn]
                desc = [a for a in anchors if a[0] != urn]
            if enum_failed:
                st.reasons.append("seed_failed")

            # The request urn and the named seeds are always shipped (the
            # client holds them; a frontier entry on one must be stampable).
            st.discovered.add(urn)
            st.visited.add(urn)
            st.labels.setdefault(urn, focus_label)
            for u, lbl in roots:
                st.discovered.add(u)
                st.visited.add(u)
                st.labels.setdefault(u, lbl)

            def _room() -> int:
                return max_nodes - len(st.discovered)

            if roots and (up_active or down_active):
                i_roots = await self._walk_anchors(
                    roots, st, up=up_active, down=down_active, budget=_room(),
                    keyset=False, first_of_page=True,
                )
                self._file_cut(st, roots[i_roots:], up=up_active, down=down_active)
            j = len(desc)
            if desc and (up_active or down_active):
                j = await self._walk_anchors(
                    desc, st, up=up_active, down=down_active, budget=_room(),
                    keyset=True, first_of_page=(st.progress == 0),
                )
            if j < len(desc) and (st.progress > 0 or "timeout" not in st.reasons):
                # Inclusive-next: the first anchor this page did not walk.
                # A page that made NO progress because its first read failed
                # ships no cursor — a cursor there would loop the client.
                next_seed_after = desc[j][0]
                if "max_nodes" not in st.reasons:
                    st.reasons.append("max_nodes")
            seed_truncated = next_seed_after is not None

            # ---- deeper hops: rings, fair shares between directions -------
            max_hops = max(int(upstream_depth), int(downstream_depth))
            ring_up = sorted(st.ring_up)
            ring_down = sorted(st.ring_down)
            st.ring_up, st.ring_down = [], []
            hop = 1
            while (ring_up or ring_down) and hop < max_hops:
                hop += 1
                active_up = bool(ring_up) and hop <= int(upstream_depth)
                active_down = bool(ring_down) and hop <= int(downstream_depth)
                if ring_up and not active_up:
                    # Ran out of DEPTH, not of graph (asymmetric depths): this
                    # ring is the upstream boundary.
                    depth_up.update(dict.fromkeys(u for u, _ in ring_up))
                    ring_up = []
                if ring_down and not active_down:
                    depth_down.update(dict.fromkeys(u for u, _ in ring_down))
                    ring_down = []
                if not (active_up or active_down):
                    break
                room = _room()
                if room <= 0 or time.monotonic() >= st.walk_deadline:
                    if time.monotonic() >= st.walk_deadline:
                        st.reasons.append("timeout")
                    self._file_cut(st, ring_up, up=True, down=False)
                    self._file_cut(st, ring_down, up=False, down=True)
                    ring_up, ring_down = [], []
                    break
                if active_up and active_down:
                    # Up takes the ceiling of half the room, down takes its
                    # half plus whatever up left, then up gets the rest.
                    share_up = room - room // 2
                    i_up = await self._walk_anchors(
                        ring_up, st, up=True, down=False, budget=share_up,
                        keyset=False, first_of_page=False,
                    )
                    i_down = await self._walk_anchors(
                        ring_down, st, up=False, down=True, budget=_room(),
                        keyset=False, first_of_page=False,
                    )
                    if i_up < len(ring_up) and _room() > 0:
                        i_up += await self._walk_anchors(
                            ring_up[i_up:], st, up=True, down=False, budget=_room(),
                            keyset=False, first_of_page=False,
                        )
                elif active_up:
                    i_up = await self._walk_anchors(
                        ring_up, st, up=True, down=False, budget=room,
                        keyset=False, first_of_page=False,
                    )
                    i_down = 0
                else:
                    i_down = await self._walk_anchors(
                        ring_down, st, up=False, down=True, budget=room,
                        keyset=False, first_of_page=False,
                    )
                    i_up = 0
                self._file_cut(st, ring_up[i_up:], up=True, down=False)
                self._file_cut(st, ring_down[i_down:], up=False, down=True)
                ring_up = sorted(st.ring_up)
                ring_down = sorted(st.ring_down)
                st.ring_up, st.ring_down = [], []
            # Depth exhaustion: the rings still growing when the last allowed
            # hop finished. A ring that simply DRAINED is empty here — a dead
            # end, never a frontier.
            depth_up.update(dict.fromkeys(u for u, _ in ring_up))
            depth_down.update(dict.fromkeys(u for u, _ in ring_down))

        edges_by_id = st.edges_by_id
        upstream_urns = st.upstream_urns
        downstream_urns = st.downstream_urns
        discovered = st.discovered
        cut_up, cut_down = st.cut_up, st.cut_down

        # ---- frontier: what the walk did not finish, and how much is left --
        # Sorted by urn (deterministic), paged anchors first in the probe.
        candidates_up = sorted(dict.fromkeys([*depth_up, *cut_up]))
        candidates_down = sorted(dict.fromkeys([*depth_down, *cut_down]))
        frontier_up: List[TraceFrontierNode] = []
        frontier_down: List[TraceFrontierNode] = []
        if candidates_up or candidates_down:
            def _probe_slice(candidates: List[str], side: str) -> List[str]:
                # Anchors with a cursor the client is draining go first, so a
                # budget's worth of partners cannot push them past the cap.
                paged = [u for u in candidates if (u, side) in st.paged]
                rest = [u for u in candidates if (u, side) not in st.paged]
                # The walk already knows the degrees of what it probed; only
                # the rest needs the end-of-walk wave.
                return [*paged, *rest][:CLOSURE_FRONTIER_PROBE_CAP]

            probe_up = [u for u in _probe_slice(candidates_up, "up") if u not in st.degrees]
            probe_down = [u for u in _probe_slice(candidates_down, "down") if u not in st.degrees]
            degrees: Dict[str, Dict[str, int]] = {}
            if (probe_up or probe_down):
                if (deadline - time.monotonic()) < 1.5:
                    # Not enough budget for the probe wave. The frontier still
                    # ships — unknown counts, not invented ones.
                    probe_up, probe_down = [], []
                else:
                    try:
                        degrees = await self.get_node_degrees(
                            list(dict.fromkeys([*probe_up, *probe_down])), ltypes,
                        )
                    except Exception as exc:
                        logger.warning("trace_closure: frontier probe failed: %s", exc)

            shown_in: Dict[str, int] = defaultdict(int)
            shown_out: Dict[str, int] = defaultdict(int)
            for edge in edges_by_id.values():
                shown_out[edge.source_urn] += 1
                shown_in[edge.target_urn] += 1

            def _frontier(
                candidates: List[str], probed: Set[str], key: str, side: str,
                shown: Dict[str, int], cut: Dict[str, None],
            ) -> List[TraceFrontierNode]:
                out: List[TraceFrontierNode] = []
                for u in candidates:
                    if u in st.degrees:
                        total: Optional[int] = st.degrees[u][0 if key == "in" else 1]
                    elif u in probed:
                        total = (degrees.get(u) or {}).get(key)
                    else:
                        total = None
                    reason = "cut" if u in cut else "depth"
                    cursor = st.paged.get((u, side))
                    if cursor is not None:
                        # A paged hub always ships — the cursor, not the count,
                        # is the affordance.
                        out.append(TraceFrontierNode(
                            urn=u, totalCount=total, nextCursor=cursor, reason=reason,
                        ))
                        continue
                    if total is None:
                        # Unprobed, probe failed, or the degree bucket failed —
                        # absence is UNKNOWN, never zero.
                        out.append(TraceFrontierNode(urn=u, reason=reason))
                    elif total > shown.get(u, 0):
                        out.append(TraceFrontierNode(urn=u, totalCount=total, reason=reason))
                    # else: everything this node has is already on screen.
                return out

            frontier_up = _frontier(candidates_up, set(probe_up), "in", "up", shown_in, cut_up)
            frontier_down = _frontier(candidates_down, set(probe_down), "out", "down", shown_out, cut_down)

        # Hydrate participant nodes, then their containment ancestor chains, so
        # the canvas can nest the closure. Guarded: on failure surface a
        # truncated-200 with the reason rather than dropping the lineage.
        nodes_by_urn: Dict[str, GraphNode] = {}
        try:
            hydrated = await self.get_nodes_batch(list(discovered))
            nodes_by_urn = {n.urn: n for n in hydrated if n}
        except Exception:
            st.reasons.append("nodes_failed")
        missing = [u for u in discovered if u not in nodes_by_urn]
        if missing:
            # HYDRATION HONESTY: a node the walk discovered but the provider
            # did not return is a failed page, not a smaller one — and an
            # edge into it would draw into nothing, so the edge goes too.
            st.reasons.append("nodes_failed")
            keep = set(nodes_by_urn) | excluded | {urn}
            edges_by_id = {
                eid: e for eid, e in edges_by_id.items()
                if e.source_urn in keep and e.target_urn in keep
            }

        # CONTAINMENT ALWAYS SHIPS (2026-08-21): this step used to short-
        # circuit into `ancestors_failed` whenever the walk had spent the
        # request deadline down to its last 2s — a BUDGET verdict dressed up
        # as a provider failure. At scale the walk ALWAYS spends that budget,
        # so the closure shipped its participants with containmentEdges=[]:
        # the canvas received thousands of rootless entities, nested nothing
        # and drew no chevrons. The step now always runs — the pair-fetch is
        # chunked with its own per-chunk timeout and synthesizes edges from
        # the ancestor chains when a chunk fails, so the chain is never
        # silently empty. `ancestors_failed` now means what it says: the
        # provider actually failed.
        containment_edges_list: List[GraphEdge] = []
        if ctypes and nodes_by_urn:
            try:
                chains = await self._compute_and_store_ancestors_bulk(
                    list(nodes_by_urn.keys()),
                )
                seen_anc: Set[str] = set()
                ancestor_urns: List[str] = []
                for chain in chains.values():
                    for ancestor in chain or []:
                        if ancestor and ancestor not in seen_anc:
                            seen_anc.add(ancestor)
                            ancestor_urns.append(ancestor)
                new_ancestors = [u for u in ancestor_urns if u not in nodes_by_urn]
                if new_ancestors:
                    ancestor_nodes = await self.get_nodes_batch(new_ancestors)
                    for n in ancestor_nodes:
                        if n:
                            nodes_by_urn[n.urn] = n
                if len(nodes_by_urn) > 1:
                    containment_edges_list = await self._fetch_containment_edges(
                        list(nodes_by_urn.keys()), ctypes, chains=chains,
                        labels={u: str(n.entity_type) for u, n in nodes_by_urn.items() if n.entity_type},
                    )
            except Exception as exc:
                if _is_load_shed(exc):
                    raise   # 429 + Retry-After, not every chain dropped
                st.reasons.append("ancestors_failed")

        # The most severe reason wins: a FAILURE outranks a budget cut, so a
        # page that is both is never cached as a complete-by-contract page.
        truncation_reason: Optional[str] = None
        for candidate in ("timeout", "seed_failed", "nodes_failed", "ancestors_failed"):
            if candidate in st.reasons:
                truncation_reason = candidate
                break
        if truncation_reason is None and ("max_nodes" in st.reasons or seed_truncated):
            truncation_reason = "max_nodes"

        if st.unaddressable:
            # Not a truncation: no retry can show an entity with no identity,
            # and a reason here would pin a failure banner on the client for
            # good. Said once per request, where an operator can act on it.
            ident = self._identity_property()
            logger.warning(
                "trace_closure on %s from %s: skipped %d lineage edge(s) to entities with no "
                "identity (%s); they cannot be shown until they have one (re-run aggregation "
                "to stamp identities, or fix the source). Samples: %s",
                self._graph_name, urn, st.unaddressable,
                f"neither `urn` nor `{ident}`" if _identity_mapped(ident) else "no `urn`",
                ", ".join(st.unaddressable_sample),
            )

        return TraceClosureResult(
            nodes=list(nodes_by_urn.values()),
            edges=list(edges_by_id.values()),
            containmentEdges=containment_edges_list,
            upstreamUrns=upstream_urns,
            downstreamUrns=downstream_urns,
            focus=TraceFocus(
                urn=urn,
                level=focus_level if focus_level is not None else 0,
                entityType=focus_entity_type,
            ),
            effectiveLevel=focus_level if focus_level is not None else 0,
            isInherited=False,
            inheritedFromUrn=None,
            truncated=(truncation_reason is not None),
            truncationReason=truncation_reason,
            frontierUp=frontier_up,
            frontierDown=frontier_down,
            seedTruncated=seed_truncated,
            seedCursor=(f"s:{next_seed_after}" if next_seed_after else None),
        )

    @_snapshots_identity
    async def trace_closure_coarse(
        self,
        urn: str,
        direction: str,
        aggregated_edge_type: str,
        containment_edge_types: List[str],
        max_cells: int,
        timeout_ms: int,
    ) -> TraceClosureResult:
        """The COARSE first paint (Part G, 2026-08-21): every ``:AGGREGATED``
        rollup cell INCIDENT to the focus, both directions, one shot.

        A cell is "which container feeds / consumes this one, and how many
        flows" — the picture the browse canvas reads, answered from an
        index seek in milliseconds. The fine walk (``trace_closure``) takes
        seconds on a wide table because it enumerates and hydrates the
        table's own columns; this ships the partner containers first so
        the board has a picture while the raw pages land behind it.

        What it deliberately does NOT do: filter by depth or label (every
        incident cell ships — which endpoints are cards is the client's
        inner-first accounting, so a ``Node ⊃ Node ⊃ Node`` estate with
        partners at different depths needs no special case here), walk
        past hop 1 (rollup transitivity is not leaf transitivity), or
        claim to be the truth (cells are derived and can lag; raw evidence
        replaces them pair by pair on the client).

        Honesty is the fine walk's: a failed read is ``timeout`` (never an
        unflagged empty page), a partner that does not hydrate drops its
        cell and files ``nodes_failed``, the ancestor chain and containment
        always ship (the ``TraceResult`` invariant), and a page cut at
        ``max_cells`` says ``max_nodes`` with the heaviest cells kept.
        """
        await self._ensure_connected()
        deadline = time.monotonic() + max(0.6, timeout_ms / 1000.0)
        reasons: List[str] = []

        focus_node = await self.get_node(urn)
        focus_level = self._get_node_level(focus_node.entity_type) if focus_node else None
        focus_entity_type = str(focus_node.entity_type) if focus_node else "unknown"
        focus_label = (await self._get_cached_label(urn)) or (focus_entity_type if focus_node else "")
        anchor = f"(f:{_sanitize_label(focus_label)} {{urn: $urn}})" if focus_label else "(f {urn: $urn})"

        agg_types = self._alias_rel_types([aggregated_edge_type]) or [aggregated_edge_type]
        agg = _sanitize_label(agg_types[0])
        ctypes = self._alias_rel_types(list(containment_edge_types or []))
        cap = max(1, int(max_cells))

        # One query per direction, heaviest first, one row past the cap so a
        # cut is known rather than inferred. The arrow is in the pattern
        # text (``-[r:…]->`` / ``<-[r:…]-``) — the shape the tests fake.
        def _query(incoming: bool) -> str:
            pattern = f"{anchor}<-[r:{agg}]-(p)" if incoming else f"{anchor}-[r:{agg}]->(p)"
            return (
                f"MATCH {pattern} "
                "RETURN p.urn AS partner, labels(p)[0] AS label, coalesce(r.weight, 0) AS weight, "
                "r.sourceDepth AS sd, r.targetDepth AS td, r.latestUpdate AS lu, r.sourceEdgeTypes AS types "
                "ORDER BY weight DESC, partner LIMIT $cap"
            )

        edges_by_id: Dict[str, GraphEdge] = {}
        upstream_urns: Set[str] = set()
        downstream_urns: Set[str] = set()
        partners: Set[str] = set()
        unaddressable = 0
        for incoming in (True, False):
            if incoming and direction == "downstream":
                continue
            if not incoming and direction == "upstream":
                continue
            remaining = deadline - time.monotonic()
            try:
                # The cells live on the PROJECTION graph — the source graph in
                # in_source mode, its own graph in dedicated mode, where the
                # source holds none and this read used to come back empty.
                res = await self._proj_ro_query(
                    _query(incoming),
                    {"urn": urn, "cap": cap + 1},
                    timeout=max(0.6, min(CLOSURE_QUERY_CAP_SECS, remaining)),
                    op="trace.closure_coarse",
                )
                rows = list(res.result_set or [])
            except Exception:
                reasons.append("timeout")
                continue
            if len(rows) > cap:
                rows = rows[:cap]
                reasons.append("max_nodes")
            for row in rows:
                partner, _label, weight, sd, td, lu, types = (list(row) + [None] * 7)[:7]
                partner = _identity_str(partner)
                if partner is None:
                    unaddressable += 1
                    continue
                if partner == urn:
                    continue
                src, tgt = (partner, urn) if incoming else (urn, partner)
                eid = f"agg:{src}>{tgt}"
                edges_by_id[eid] = GraphEdge(
                    id=eid,
                    sourceUrn=src,
                    targetUrn=tgt,
                    edgeType=agg_types[0],
                    properties={
                        "weight": weight if isinstance(weight, (int, float)) else 0,
                        "sourceDepth": sd,
                        "targetDepth": td,
                        "latestUpdate": lu,
                        "sourceEdgeTypes": list(types) if isinstance(types, (list, tuple)) else [],
                    },
                )
                partners.add(partner)
                (upstream_urns if incoming else downstream_urns).add(partner)

        # ── the fine walk's own tail: hydrate, honesty, chains, containment ──
        discovered = {urn, *partners}
        nodes_by_urn: Dict[str, GraphNode] = {}
        try:
            hydrated = await self.get_nodes_batch(list(discovered))
            nodes_by_urn = {n.urn: n for n in hydrated if n}
        except Exception:
            reasons.append("nodes_failed")
        if focus_node and urn not in nodes_by_urn:
            nodes_by_urn[urn] = focus_node
        missing = [u for u in discovered if u not in nodes_by_urn]
        if missing:
            reasons.append("nodes_failed")
            keep = set(nodes_by_urn)
            edges_by_id = {
                eid: e for eid, e in edges_by_id.items()
                if e.source_urn in keep and e.target_urn in keep
            }
            upstream_urns &= keep
            downstream_urns &= keep

        containment_edges_list: List[GraphEdge] = []
        if ctypes and nodes_by_urn:
            try:
                chains = await self._compute_and_store_ancestors_bulk(list(nodes_by_urn.keys()))
                seen_anc: Set[str] = set()
                ancestor_urns: List[str] = []
                for chain in chains.values():
                    for ancestor in chain or []:
                        if ancestor and ancestor not in seen_anc:
                            seen_anc.add(ancestor)
                            ancestor_urns.append(ancestor)
                new_ancestors = [u for u in ancestor_urns if u not in nodes_by_urn]
                if new_ancestors:
                    for n in await self.get_nodes_batch(new_ancestors):
                        if n:
                            nodes_by_urn[n.urn] = n
                if len(nodes_by_urn) > 1:
                    containment_edges_list = await self._fetch_containment_edges(
                        list(nodes_by_urn.keys()), ctypes, chains=chains,
                        labels={u: str(n.entity_type) for u, n in nodes_by_urn.items() if n.entity_type},
                    )
            except Exception as exc:
                if _is_load_shed(exc):
                    raise   # 429 + Retry-After, not every chain dropped
                reasons.append("ancestors_failed")

        truncation_reason: Optional[str] = None
        for candidate in ("timeout", "nodes_failed", "ancestors_failed", "max_nodes"):
            if candidate in reasons:
                truncation_reason = candidate
                break

        if unaddressable:
            logger.warning(
                "trace_closure_coarse on %s from %s: skipped %d rollup cell(s) whose partner "
                "has no identity; they cannot be shown until it has one",
                self._graph_name, urn, unaddressable,
            )

        return TraceClosureResult(
            nodes=list(nodes_by_urn.values()),
            edges=list(edges_by_id.values()),
            containmentEdges=containment_edges_list,
            upstreamUrns=upstream_urns,
            downstreamUrns=downstream_urns,
            focus=TraceFocus(
                urn=urn,
                level=focus_level if focus_level is not None else 0,
                entityType=focus_entity_type,
            ),
            effectiveLevel=focus_level if focus_level is not None else 0,
            isInherited=False,
            inheritedFromUrn=None,
            truncated=(truncation_reason is not None),
            truncationReason=truncation_reason,
            frontierUp=[],
            frontierDown=[],
            seedTruncated=False,
            seedCursor=None,
        )

    @_snapshots_identity
    async def expand_aggregated(
        self,
        source_urn: str,
        target_urn: str,
        next_level: Optional[int],
        lineage_edge_types: List[str],
        containment_edge_types: List[str],
        max_nodes: int,
        timeout_ms: int,
        use_raw_edges: bool = False,
        include_containment_edges: bool = False,
        drill_anchor: Optional[str] = None,
    ) -> TraceResult:
        await self._ensure_connected()
        deadline = time.monotonic() + (timeout_ms / 1000.0)
        ctypes = [t.upper() for t in (containment_edge_types or [])]
        ltypes = [t.upper() for t in (lineage_edge_types or [])] if lineage_edge_types else None
        # Per-source alignment (Task E): translate the uppercased declared types to THIS
        # graph's observed spellings so the case-sensitive :TYPE / type(r) IN patterns below
        # match a differently-cased graph. Identity for governed/canonical graphs.
        ctypes = self._alias_rel_types(ctypes)
        ltypes = self._alias_rel_types(ltypes) if ltypes else ltypes

        # STRUCTURAL dispatch: when the expanded edge carries containment
        # depth stamps, the drill is one containment step below the pair —
        # each anchor's direct children, label-agnostic (self-nesting
        # ontologies drill at every depth; the caller's type-level
        # ``use_raw`` heuristic is ignored because it misclassifies on
        # degenerate level maps — the agg-first + empty→raw fallback in
        # _edges_between_sets already covers the finest grain). Edges
        # without stamps (pre-depth generations) keep the legacy
        # type-level descent.
        structural = False
        if ctypes:
            structural = (
                await self._edge_depth_stamps(source_urn, target_urn)
            ) is not None
        # No level to descend to is itself a request for the structural
        # drill. A caller that cannot name a level is not confused — a
        # type appearing at two containment depths (``Container`` inside
        # ``Container``) has no single ``hierarchy.level``, so there is
        # no number it could honestly send.
        if next_level is None:
            structural = True

        # Which anchor is being OPENED. Only that side descends; the
        # other contributes itself and everything beneath it.
        #
        # Stepping both sides in lockstep is why opening a Data Domain
        # against a Table five levels below returned nothing: the level
        # path filtered the Table side to types at the domain's next
        # level (it has none), and the structural path walked the Table
        # down to its columns. Either way the two sets could never meet,
        # and the caller was told "nothing here connects" about lineage
        # that plainly exists. The partner is the question, not another
        # thing to descend.
        if drill_anchor is not None and drill_anchor not in (source_urn, target_urn):
            drill_anchor = None

        # Single-query pair fetch: source + target descendants in one
        # UNION'd Cypher round-trip. Saves one planner pass and frees a
        # pool slot for the duration. Surfaces the (now-single) failure
        # mode via truncationReason rather than aborting the expand.
        truncation_reason: Optional[str] = None
        try:
            if structural:
                s_urns, t_urns = await self._collect_children_pair(
                    source_urn, target_urn, ctypes, max_nodes,
                    drill_anchor=drill_anchor,
                )
            else:
                s_urns, t_urns = await self._collect_descendants_pair_at_level(
                    source_urn, target_urn, next_level, ctypes, max_nodes,
                    drill_anchor=drill_anchor,
                )
        except Exception:
            s_urns, t_urns = [], []
            truncation_reason = "descendants_failed"

        if time.monotonic() > deadline:
            truncation_reason = truncation_reason or "timeout"

        # Step 3: edges between the two URN sets — set membership, not Cartesian
        edges: List[GraphEdge] = []
        node_urns_in_edges: Set[str] = set()
        if s_urns and t_urns and not truncation_reason:
            edges = await self._edges_between_sets(
                s_urns, t_urns, next_level, ltypes,
                use_raw=use_raw_edges and not structural, limit=max_nodes,
            )
            for e in edges:
                node_urns_in_edges.add(e.source_urn)
                node_urns_in_edges.add(e.target_urn)

        # Hydrate nodes for every URN that appears in the result
        all_urns = (set(s_urns) | set(t_urns)) & node_urns_in_edges if edges else (set(s_urns) | set(t_urns))
        # Cap to max_nodes — favour nodes that participate in edges
        if len(all_urns) > max_nodes:
            in_edges = list(node_urns_in_edges)[:max_nodes]
            all_urns = set(in_edges)
            truncation_reason = truncation_reason or "max_nodes"

        nodes = await self.get_nodes_batch(list(all_urns)) if all_urns else []
        nodes_by_urn = {n.urn: n for n in nodes if n}

        # Always hydrate containment ancestors + edges so the drilled-into
        # nodes can be positioned in the canvas hierarchy. See trace_at_level
        # for the rationale — the `include_containment_edges` flag is
        # intentionally ignored because hierarchy context is non-optional.
        containment_edges_list: List[GraphEdge] = []
        if ctypes and nodes_by_urn:
            try:
                ancestor_urns = await self._collect_ancestor_urns(
                    list(nodes_by_urn.keys()), ctypes,
                )
            except Exception as exc:
                if _is_load_shed(exc):
                    raise   # 429 + Retry-After, not every chain dropped
                ancestor_urns = []
                truncation_reason = truncation_reason or "ancestors_failed"
            new_ancestors = [u for u in ancestor_urns if u not in nodes_by_urn]
            if new_ancestors:
                ancestor_nodes = await self.get_nodes_batch(new_ancestors)
                for n in ancestor_nodes:
                    if n:
                        nodes_by_urn[n.urn] = n
            if len(nodes_by_urn) > 1:
                containment_edges_list = await self._fetch_containment_edges(
                    list(nodes_by_urn.keys()), ctypes,
                    labels={u: str(n.entity_type) for u, n in nodes_by_urn.items() if n.entity_type},
                )

        # Focus node for response — use the source anchor of the drill
        anchor_node = nodes_by_urn.get(source_urn)
        if anchor_node is None:
            anchor_node = await self.get_node(source_urn)
        focus_level_actual = (
            self._get_node_level(anchor_node.entity_type) if anchor_node else next_level
        )
        # The response model wants a concrete level. A structural drill
        # has none to report — the caller could not name one, which is
        # the whole reason it asked structurally — so fall back to the
        # anchor's own resolved level and finally to 0 rather than
        # failing validation on a `None` nobody asked to be meaningful.
        reported_level = focus_level_actual if focus_level_actual is not None else next_level
        if reported_level is None:
            reported_level = 0

        return TraceResult(
            nodes=list(nodes_by_urn.values()),
            edges=edges,
            containmentEdges=containment_edges_list,
            upstreamUrns=set(),
            downstreamUrns=set(),
            focus=TraceFocus(
                urn=source_urn,
                level=reported_level,
                entityType=str(anchor_node.entity_type) if anchor_node else "unknown",
            ),
            effectiveLevel=next_level if next_level is not None else reported_level,
            isInherited=False,
            inheritedFromUrn=None,
            truncated=(truncation_reason is not None),
            truncationReason=truncation_reason,
        )

    # ---- trace v2 helpers ---------------------------------------------------

    async def _resolve_anchor_at_level(
        self, urn: str, level: int, ctypes: List[str],
    ) -> str:
        """Walk UP containment from ``urn`` to find the nearest ancestor whose
        entity type sits at ``level``. Returns ``urn`` itself when it's already
        at the target level or no qualifying ancestor exists.

        Cache-first: reads the ancestor chain from the Redis cache populated
        by aggregation (:func:`_get_ancestor_chain`) and resolves each
        ancestor's level via the in-process entity-type → level map. The
        URN → label cache (:func:`_get_cached_label`) typically already
        holds labels for chain URNs as a side effect of materialization /
        prior :func:`get_node` calls; any gaps are filled with a single
        batch ``WHERE n.urn IN $urns RETURN n.urn, labels(n)[0]`` round-
        trip (no variable-length walk, no path sort).

        Falls back to the legacy variable-length Cypher only when the
        cache produces no chain AND the focus is not already at the
        requested level — preserves correctness on cold graphs while the
        common case becomes a Redis HGET + a small Python loop.
        """
        if not ctypes:
            return urn
        entity_levels: Dict[str, int] = getattr(self, "_entity_type_levels", None) or {}

        # Step 1: is the focus itself at the target level?
        focus_label = await self._get_cached_label(urn)
        if focus_label and entity_levels.get(focus_label) == level:
            return urn

        # Step 2: walk the cached ancestor chain.
        try:
            chain = await self._get_ancestor_chain(urn)
        except Exception:
            chain = []

        if chain and entity_levels:
            # Resolve labels for chain URNs (cache + one batch top-up).
            labels: Dict[str, Optional[str]] = {}
            missing: List[str] = []
            for u in chain:
                cached = await self._get_cached_label(u)
                labels[u] = cached
                if not cached:
                    missing.append(u)
            if missing:
                try:
                    # _resolve_urn_labels_bulk bootstraps cache misses via
                    # per-observed-label index seeks (never an unlabeled
                    # full scan) and writes the cache back itself.
                    resolved_labels = await self._resolve_urn_labels_bulk(missing)
                    for u, lbl in resolved_labels.items():
                        if lbl:
                            labels[u] = lbl
                except Exception as exc:
                    logger.warning(
                        "trace_at_level: anchor label batch fetch failed: %s", exc,
                    )

            for ancestor_urn in chain:
                lbl = labels.get(ancestor_urn)
                if lbl and entity_levels.get(lbl) == level:
                    return ancestor_urn
            # Chain authoritatively walked to root without a match.
            return urn

        # Step 3: cold-cache fallback. Bound the variable-length walk by
        # max-known hierarchy depth (or 10 when the level map is empty)
        # and cap the Cypher with a tight ``:timeout`` so a slow planner
        # cannot consume the trace deadline here.
        types = self._types_at_level(level)
        if not types:
            return urn
        max_depth = max(len(entity_levels), 10) if entity_levels else 10
        # NB: path-uniqueness predicate was attempted here but removed —
        # FalkorDB's planner doesn't always accept nested list-comprehension
        # `size(...)` inside path-bound ALL(), and the legacy form was
        # already cycle-safe via bounded max_depth + try/except. Cycle
        # protection for the new skeleton-first path lives in
        # _resolve_root_anchor (which itself falls back on failure).
        anchor_label = await self._get_cached_label(urn)
        ident = self._identity_property()
        f_anchor, f_pred = _ident_node(
            ident, "focus", f":{_sanitize_label(anchor_label)}" if anchor_label else "", "urn")
        f_where = f" WHERE {f_pred}" if f_pred else ""
        c_alt = "|".join(_sanitize_label(t) for t in ctypes if t)
        cypher = (
            f"MATCH {f_anchor}{f_where} "
            f"OPTIONAL MATCH path = (focus)<-[c:{c_alt}*0..{max_depth}]-(anc) "
            "WHERE labels(anc)[0] IN $types "
            f"RETURN coalesce({_ident_of(ident, 'anc')}, {_ident_of(ident, 'focus')}) AS anchorUrn "
            "ORDER BY length(path) ASC LIMIT 1"
        )
        try:
            result = await self._ro_query(
                cypher, params={"urn": urn, "types": types},
                timeout=1.5, op="trace.anchor_at_level",
            )
            rows = result.result_set or []
            if rows and rows[0]:
                return _identity_str(rows[0][0]) or urn
        except Exception as exc:
            logger.warning("trace_at_level: anchor resolution fallback failed for %s: %s", urn, exc)
        return urn

    async def _has_aggregated_at_level(
        self, anchor_urn: str, level: int, ltypes: Optional[List[str]] = None,
    ) -> bool:
        """True iff the anchor has AT LEAST ONE lineage edge to a peer at
        the given level. Counts both AGGREGATED rollups AND raw lineage edges
        of any type listed in ``ltypes`` — without this, fine-grained focuses
        whose lineage is expressed as TRANSFORMS / FLOWS_TO / etc. would be
        misclassified as "no lineage", triggering the inherited-lineage
        fallback to climb to a coarser ancestor.
        """
        types = self._types_at_level(level)
        if not types:
            # If we can't tell which entity types belong to this level, assume
            # the focus has direct lineage so the inherited-lineage fallback
            # doesn't fire — that fallback only makes sense with type info.
            return True

        # Relationship types as a pattern ALTERNATION (AGGREGATED plus any
        # raw lineage types) so the existence probe never expands other
        # edge classes on hub anchors; the anchor itself is label-qualified
        # via the urn→label cache (urn-index seek, not an All-Node-Scan).
        rel_parts: List[str] = ["AGGREGATED"]
        if ltypes:
            rel_parts.extend(_sanitize_label(t) for t in ltypes if t)
        rel_alt = "|".join(dict.fromkeys(rel_parts))
        a_label = await self._get_cached_label(anchor_urn)
        # The projection, read for rollups AND raw lineage: the anchor's
        # identity there is the projection's (see _proj_identity_property).
        a_anchor, a_pred = _ident_node(
            self._proj_identity_property(), "a",
            f":{_sanitize_label(a_label)}" if a_label else "", "anchor")
        a_where = f"{a_pred} AND " if a_pred else ""

        cypher = (
            f"MATCH {a_anchor}-[r:{rel_alt}]-(peer) "
            f"WHERE {a_where}labels(peer)[0] IN $types "
            "RETURN 1 LIMIT 1"
        )
        params: Dict[str, Any] = {"anchor": anchor_urn, "types": types}
        try:
            # Tight ``:timeout`` — this is an existence check on the
            # trace hot path; if FalkorDB can't decide in ~1s the
            # planner is doing something wrong and we'd rather
            # fail-open (skip the inherited-lineage fallback) than
            # block the whole trace.
            result = await self._proj_ro_query(cypher, params=params, timeout=1.0, op="trace.has_lineage")
            return bool(result.result_set)
        except Exception as exc:
            logger.warning("trace_at_level: has-lineage check failed for %s: %s", anchor_urn, exc)
            return True  # fail-open: skip the inherited-lineage fallback

    async def _find_ancestor_with_lineage(
        self, anchor_urn: str, level: int, ctypes: List[str],
        ltypes: Optional[List[str]] = None,
    ) -> Optional[str]:
        """Find the nearest ancestor of ``anchor_urn`` that (a) is at the
        target ``level`` and (b) has at least one lineage edge there.

        Folds the previous "fetch 5 candidates + 1-5 ``_has_aggregated_at_level``
        round-trips" pattern into a single Cypher: the inner pattern
        predicate ``(parent)-[:AGGREGATED|...]-()`` filters candidates by
        edge existence directly in the planner, returning only the
        nearest ancestor that qualifies.

        The pattern predicate doesn't constrain the peer's level — a node
        that has AGGREGATED edges is overwhelmingly to peers at the same
        level (the materialiser pairs ancestors level-for-level), and a
        false positive just means the subsequent BFS finds an empty set
        for that anchor, which is cheaper than 5 extra existence
        checks per trace.
        """
        if not ctypes:
            return None
        types = self._types_at_level(level)
        if not types:
            return None

        # Relationship-type alternation: AGGREGATED rollup plus any raw
        # lineage types the caller declared. Sanitized to keep the
        # dynamic pattern injection-safe.
        rel_parts: List[str] = ["AGGREGATED"]
        if ltypes:
            rel_parts.extend(_sanitize_label(t) for t in ltypes)
        rel_alt = "|".join(rel_parts)

        max_depth = max(len(getattr(self, "_entity_type_levels", {}) or {}), 10)

        # NB: path-uniqueness predicate removed — legacy form, bounded by
        # max_depth + try/except. See note in _resolve_anchor_at_level.
        # Anchor label-qualified (urn-index seek) and containment walk
        # expressed as a typed alternation so non-containment edges are
        # never expanded.
        c_alt = "|".join(_sanitize_label(t) for t in ctypes if t)
        a_label = await self._get_cached_label(anchor_urn)
        ident = self._identity_property()
        a_anchor, a_pred = _ident_node(
            ident, "a", f":{_sanitize_label(a_label)}" if a_label else "", "anchor")
        a_where = f"{a_pred} AND " if a_pred else ""
        cypher = (
            f"MATCH {a_anchor}"
            f"<-[c:{c_alt}*1..{max_depth}]-(parent) "
            f"WHERE {a_where}labels(parent)[0] IN $types "
            "WITH parent, length(c) AS depth "
            "ORDER BY depth ASC LIMIT 5 "
            f"WITH parent, depth WHERE (parent)-[:{rel_alt}]-() "
            f"RETURN {_ident_of(ident, 'parent')} AS urn "
            "ORDER BY depth ASC LIMIT 1"
        )
        params = {"anchor": anchor_urn, "types": types}
        try:
            result = await self._ro_query(cypher, params=params, timeout=1.5, op="trace.ancestor_with_lineage")
            rows = result.result_set or []
            if rows and rows[0] and rows[0][0]:
                return _identity_str(rows[0][0])
        except Exception as exc:
            logger.warning(
                "trace_at_level: find-ancestor-with-lineage failed for %s: %s",
                anchor_urn, exc,
            )
        return None

    async def _expand_aggregated_set(
        self,
        frontier: List[str],
        frontier_labels: Dict[str, str],
        direction: str,
        level: int,
        ltypes: Optional[List[str]],
        limit: int,
        timeout_secs: float,
        default_peer_label: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Per-hop expansion. Direction: 'incoming' (BFS upstream) or 'outgoing'
        (BFS downstream). Returns a list of dicts shaped for the BFS loop:
        {sourceUrn, targetUrn, edgeId, edgeType, edgeTypes, weight, node}.

        ``frontier_labels`` maps each URN to its entity-type label so each
        per-label sub-query can use the per-label ``(:Label).urn`` index for
        an index-seek instead of a full-graph property scan. URNs without a
        known label fall back to a label-less pattern (still correct, just
        slower).

        ``default_peer_label`` is the focus's sanitized entity-type label,
        used as the neighbour filter when no level-set and no per-bucket
        label can constrain the expansion. Without this, the query would
        walk to ANY neighbour and a Layer-focused trace would over-fetch
        into Attribute children (the original layered-lineage bug). Pass the
        focus's entity_type so peer-rollup always has a fallback.

        Sub-queries per label bucket per direction:

        * AGGREGATED rollup — rel-typed pattern ``[r:AGGREGATED]`` filtered
          by ``r.sourceLevel`` / ``r.targetLevel`` (the level-pair fast
          path stamped by the materialiser + backfilled by
          ``backfill_aggregated_levels.py``). When the level map is
          missing or the AGGREGATED edge-property index hasn't been
          created, falls back to ``labels(other)[0] IN $types`` — the
          legacy neighbour-label scan.
        * Raw lineage — rel-type alternation ``[r:LTYPE1|LTYPE2|...]`` when
          ``ltypes`` is set, so fine-grained traces (schemaField /
          column) still walk TRANSFORMS / FLOWS_TO etc. Raw edges are
          not level-stamped, so this branch keeps the label filter.

        Each sub-query carries a Cypher ``:timeout`` capped at
        ``timeout_secs`` so a single bad sub-query cannot consume the
        whole BFS budget — FalkorDB cancels it server-side and the BFS
        loop logs and moves on with what it already has.
        """
        if not frontier or limit <= 0:
            return []

        types = self._types_at_level(level)
        # When the entity-type level map is available, prefer the
        # level-pair filter on AGGREGATED edges. The materialiser stamps
        # ``r.sourceLevel``/``r.targetLevel`` on new edges; legacy edges
        # are covered by ``backfill_aggregated_levels.py``.
        entity_levels: Dict[str, int] = getattr(self, "_entity_type_levels", None) or {}
        use_level_filter = bool(entity_levels) and level >= 0

        # STRUCTURAL peer rollup: when the stored cells carry containment
        # depth stamps, each frontier node's peers are the cells at ITS
        # OWN depth — `r.sourceDepth = r.targetDepth = depth(f)`. The
        # type-level filter is degenerate on self-nesting ontologies
        # (every container shares one type level, so it mixes every
        # granularity into one wave); depth buckets are exact on any
        # shape. Frontier nodes without a resolvable depth (no stamped
        # incident cell — e.g. leaves in boundary regime) keep the legacy
        # type/label filters.
        depth_by_urn: Dict[str, int] = {}
        try:
            meta = await self._aggregation_run_meta()
            if meta.stamp_version >= 2:
                depth_by_urn = await self._frontier_depths_from_stamps(frontier)
        except Exception as exc:
            logger.debug("frontier depth resolution failed: %s", exc)

        # Group frontier URNs by (entity-type label, stamped depth) so
        # each sub-query uses the per-label ``urn`` index AND the exact
        # depth cell filter. URNs without a known label go into the ""
        # bucket and use a label-less fallback pattern.
        by_label: Dict[Tuple[str, Optional[int]], List[str]] = {}
        for urn in frontier:
            lbl = frontier_labels.get(urn) or ""
            by_label.setdefault((lbl, depth_by_urn.get(urn)), []).append(urn)

        # Direction shapes: ``f`` is the frontier-side variable, ``other`` is
        # the neighbour we're expanding into. Edge orientation in the returned
        # record is always (sourceUrn -> targetUrn).
        if direction == "incoming":
            arrow_template = "<-[r{rel}]-"
            source_var, target_var = "other", "f"
        else:
            arrow_template = "-[r{rel}]->"
            source_var, target_var = "f", "other"
        # These read the projection (see ``_proj_identity_property``).
        pident = self._proj_identity_property()

        def _build(rel_clause: str, *, where_parts: List[str], order_by_weight: bool) -> str:
            # WS1.5: Replace ``UNWIND $frontier AS u MATCH (f {urn:u})``
            # with ``MATCH (f) WHERE f.urn IN $frontier`` so the empty-
            # label bucket (URNs whose entity_type wasn't in
            # ``frontier_labels``) doesn't degenerate into N unlabeled
            # node scans. When F_LABEL substitutes to a real label, the
            # ``:Label(urn)`` index still drives the seek via the IN
            # predicate; when F_LABEL is empty, this still pays exactly
            # one scan rather than N.
            extended = [_ident_match(pident, "f", "frontier")] + where_parts
            where = "WHERE " + " AND ".join(extended) + " "
            # For AGGREGATED edges, ORDER BY r.weight DESC ensures the
            # per-source LIMIT keeps the highest-confidence edges first
            # (top-N by edge count). Without it, a super-hub Domain would
            # truncate arbitrarily. Raw lineage edges don't have weight,
            # so we skip the ORDER BY in that branch.
            order = "ORDER BY weight DESC " if order_by_weight else ""
            return (
                f"MATCH (f{{F_LABEL}}){arrow_template.format(rel=rel_clause)}(other) "
                + where
                + f"WITH {_ident_of(pident, source_var)} AS sourceUrn, {_ident_of(pident, target_var)} AS targetUrn, "
                "id(r) AS edgeId, type(r) AS edgeType, "
                "COALESCE(r.sourceEdgeTypes, [type(r)]) AS edgeTypes, "
                "COALESCE(r.weight, 1) AS weight, other AS otherNode "
                + order
                + "RETURN sourceUrn, targetUrn, edgeId, edgeType, edgeTypes, weight, otherNode "
                "LIMIT $limit"
            )

        # Per-query timeout. The wrapper subtracts 500ms for the DB-side
        # cancel; clamp the floor at 0.6s so a tight remaining-budget still
        # gives FalkorDB a useful slice (~100ms).
        per_query_timeout = max(0.6, min(1.5, timeout_secs))

        # Sanitize the focus's entity-type once — used as the fallback
        # neighbour filter when a frontier bucket has no per-URN label
        # (because get_node returned None, entity_type wasn't populated,
        # or labels(n)[0] didn't match the upsert convention).
        sanitized_default_peer = (
            _sanitize_label(default_peer_label) if default_peer_label else ""
        )

        queries: List[tuple[str, Dict[str, Any]]] = []
        for (f_label, f_depth), urns in by_label.items():
            sanitized_self_label = _sanitize_label(f_label) if f_label else ""
            label_clause = f":{sanitized_self_label}" if sanitized_self_label else ""

            # Peer-rollup neighbour filter. Order of preference:
            #   1. Per-bucket frontier label (sanitized_self_label)
            #   2. Caller-supplied default (focus entity_type)
            # If NEITHER is set (and no depth bucket constrains the
            # cells), refuse to emit an unconstrained query — the legacy
            # "no filter at all" path is the over-fetch bug that pulled
            # Attributes into a Layer trace.
            effective_peer_label = sanitized_self_label or sanitized_default_peer
            peer_filter_clause: Optional[str] = None
            if effective_peer_label:
                peer_filter_clause = f"labels(other)[0] = '{effective_peer_label}'"
            elif f_depth is None:
                logger.warning(
                    "trace expand: no peer label for bucket=%r and no default — "
                    "skipping sub-query to avoid unconstrained over-fetch",
                    f_label,
                )
                # Skip this bucket entirely. Better to return zero edges
                # than to return every neighbour in the graph.
                continue

            # AGGREGATED branch. The DEPTH-pair filter is the primary
            # when this bucket's frontier depth is stamped (exact on any
            # graph shape); else the type-level fast path; else label
            # scan or peer fallback.
            agg_where: List[str] = []
            if f_depth is not None:
                agg_where.append(
                    "r.sourceDepth = $fDepth AND r.targetDepth = $fDepth"
                )
            elif use_level_filter:
                agg_where.append("r.sourceLevel = $level AND r.targetLevel = $level")
            elif types:
                agg_where.append("labels(other)[0] IN $types")
            elif peer_filter_clause:
                agg_where.append(peer_filter_clause)
            if ltypes:
                agg_where.append(
                    "(r.sourceEdgeTypes IS NULL "
                    "OR any(et IN r.sourceEdgeTypes WHERE et IN $ltypes))"
                )
            agg_cypher = _build(
                ":AGGREGATED", where_parts=agg_where, order_by_weight=True,
            ).replace("{F_LABEL}", label_clause)
            agg_params: Dict[str, Any] = {"frontier": urns, "limit": limit}
            if f_depth is not None:
                agg_params["fDepth"] = f_depth
            elif use_level_filter:
                agg_params["level"] = level
            elif types:
                agg_params["types"] = types
            if ltypes:
                agg_params["ltypes"] = ltypes
            queries.append((agg_cypher, agg_params))

            # Raw-lineage branch (only when ltypes provided). Raw edges
            # don't carry level/depth props, so this branch uses the
            # type-set filter, or peer-label fallback when types is
            # empty; a depth-only bucket with neither constraint skips
            # raw rather than over-fetch.
            if ltypes and (types or peer_filter_clause):
                rel_alt = "|".join(_sanitize_label(t) for t in ltypes)
                raw_where: List[str] = []
                if types:
                    raw_where.append("labels(other)[0] IN $types")
                elif peer_filter_clause:
                    raw_where.append(peer_filter_clause)
                raw_cypher = _build(
                    f":{rel_alt}", where_parts=raw_where, order_by_weight=False,
                ).replace("{F_LABEL}", label_clause)
                raw_params: Dict[str, Any] = {"frontier": urns, "limit": limit}
                if types:
                    raw_params["types"] = types
                queries.append((raw_cypher, raw_params))

        if not queries:
            return []

        async def _run(c: str, p: Dict[str, Any]):
            try:
                return await self._proj_ro_query(
                    c, params=p, timeout=per_query_timeout, op="trace.expand",
                )
            except Exception as exc:
                logger.warning(
                    "trace_at_level: expand sub-query (%s) failed: %s",
                    direction, exc,
                )
                return None

        results = await asyncio.gather(*(_run(c, p) for c, p in queries))

        out: List[Dict[str, Any]] = []
        seen_edge_ids: Set[str] = set()
        for result in results:
            if result is None:
                continue
            for row in (result.result_set or []):
                try:
                    src, tgt = _identity_str(row[0]), _identity_str(row[1])
                    if src is None or tgt is None:
                        continue    # a neighbour with no identity: nothing to draw it to
                    edge_type = str(row[3]) if row[3] is not None else "AGGREGATED"
                    eid = str(row[2]) if row[2] is not None else (
                        f"{edge_type.lower()}-{src}-{tgt}"
                    )
                    # Dedupe across the AGGREGATED + raw-lineage sub-queries:
                    # a raw lineage edge might also appear in the AGGREGATED
                    # rollup (sourceEdgeTypes contains its type). Keep first.
                    if eid in seen_edge_ids:
                        continue
                    seen_edge_ids.add(eid)
                    rec = {
                        "sourceUrn": src,
                        "targetUrn": tgt,
                        "edgeId": eid,
                        "edgeType": edge_type,
                        "edgeTypes": row[4] if isinstance(row[4], list) else (
                            [row[4]] if row[4] else [edge_type]
                        ),
                        "weight": int(row[5]) if row[5] is not None else 1,
                        "node": self._extract_node_from_result([row[6]]) if row[6] is not None else None,
                    }
                    out.append(rec)
                    if len(out) >= limit:
                        return out
                except Exception:
                    continue
        return out

    # ── Degree-exact closure walk ──────────────────────────────────────────
    #
    # ``trace_closure`` used to expand each BFS ring under ONE row LIMIT shared
    # by both directions (``max_nodes - discovered`` per label bucket). On a
    # wide container that LIMIT was the whole story: a 2,935-column table got
    # 1,014 of its 17,567 hop-1 edges, one direction starved the other
    # (984 upstream partners, 15 downstream), every seed in the ring was
    # re-offered as an ``e:0`` cursor, and the client re-walked the same rows
    # page after page. The walk below never asks for a row it cannot ship:
    # it reads each anchor's degrees first, walks the longest prefix of
    # anchors whose (node + degree) estimate fits the remaining budget, and
    # asks the database for exactly those rows (``LIMIT sum(degree) + 1`` — the
    # extra row is a concurrent-write tripwire). An anchor that is walked is
    # COMPLETE in every requested direction; an anchor that does not fit is
    # either the next page's first anchor (keyset mode) or a cursor-less
    # frontier entry (ring mode), and a hub that cannot fit any page is paged
    # by edge id with a REAL cursor. ``e:0`` is never minted.

    async def _lineage_degrees(
        self,
        anchors: List[Tuple[str, str]],
        ltypes: List[str],
        *,
        up: bool,
        down: bool,
        timeout: float,
    ) -> Optional[Dict[str, Tuple[int, int]]]:
        """``urn -> (in, out)`` raw-lineage degree for the given anchors, one
        index-seeking query per label bucket per requested direction.
        Labels come with the anchors (the seed/expansion rows carry
        ``labels(x)[0]``), so no URN→label round trip is paid here. Returns
        None when ANY bucket failed — the caller treats that as "cannot
        estimate", never as zero. A direction that was not requested is
        reported as 0 (it is never walked)."""
        if not anchors:
            return {}
        rel_alt = "|".join(_sanitize_label(t) for t in ltypes)
        by_label: Dict[str, List[str]] = {}
        for urn, label in anchors:
            by_label.setdefault(label or "", []).append(urn)

        ident = self._identity_property()
        anchor = f"WHERE {_ident_match(ident, 'n', 'urns')} RETURN {_ident_of(ident, 'n')} AS urn"
        queries: List[Tuple[str, str, List[str]]] = []
        for label, urns in by_label.items():
            sl = _sanitize_label(label) if label else ""
            lbl = f":{sl}" if sl else ""
            if up:
                queries.append((
                    "in",
                    f"MATCH (n{lbl})<-[r:{rel_alt}]-() {anchor}, count(r) AS degree",
                    urns,
                ))
            if down:
                queries.append((
                    "out",
                    f"MATCH (n{lbl})-[r:{rel_alt}]->() {anchor}, count(r) AS degree",
                    urns,
                ))

        async def _run(cypher: str, urns: List[str]):
            return await self._ro_query(
                cypher, params={"urns": urns}, timeout=timeout, op="trace.closure_degrees",
            )

        try:
            results = await asyncio.gather(*(_run(c, u) for _, c, u in queries))
        except Exception as exc:
            logger.warning("trace_closure: degree read failed for %d anchors: %s", len(anchors), exc)
            return None

        out: Dict[str, List[int]] = {urn: [0, 0] for urn, _ in anchors}
        for (direction, _c, _u), result in zip(queries, results):
            for row in (result.result_set or []):
                urn = str(row[0])
                if urn in out:
                    out[urn][0 if direction == "in" else 1] = int(row[1] or 0)
        return {urn: (io[0], io[1]) for urn, io in out.items()}

    async def _walk_anchors(
        self,
        anchors: List[Tuple[str, str]],
        st: "_ClosureWalk",
        *,
        up: bool,
        down: bool,
        budget: int,
        keyset: bool,
        first_of_page: bool,
    ) -> int:
        """Walk ``anchors`` (urn-sorted ``(urn, label)`` pairs) one hop in the
        requested directions under ``budget`` new nodes. Returns the index of
        the first anchor NOT walked (``len(anchors)`` when all were).

        Every walked anchor is complete in each requested direction (I1).
        An anchor that does not fit: in ``keyset`` mode it ends the page and
        becomes the caller's cursor; otherwise it is filed as a cursor-less
        cut entry and skipped, so a hub never starves the rest of its ring.
        A non-fitting anchor at the very start of a page (``first_of_page``
        and nothing walked yet) is a hub that no page could hold: it is paged
        by edge id per direction and carries a REAL ``e:<n>`` cursor for any
        direction that filled its page.
        """
        n = len(anchors)
        if not st.ltypes:
            # No lineage vocabulary (a containment-only source): every anchor
            # is trivially complete. The queries below would otherwise build
            # ``[r:]`` patterns the engine rejects, file every anchor as cut,
            # and the client's hands-free driver would re-seed them forever.
            return n
        idx = 0
        while idx < n:
            if budget <= 0:
                if keyset:
                    return idx
                self._file_cut(st, anchors[idx:], up=up, down=down)
                return n
            if time.monotonic() >= st.walk_deadline:
                st.reasons.append("timeout")
                if keyset:
                    return idx
                self._file_cut(st, anchors[idx:], up=up, down=down)
                return n

            chunk = anchors[idx: idx + CLOSURE_WALK_SLICE]
            need = [a for a in chunk if a[0] not in st.degrees]
            if need:
                deg = await self._lineage_degrees(
                    need, st.ltypes, up=up, down=down, timeout=st.query_timeout(),
                )
                if deg is None:
                    st.reasons.append("timeout")
                    if keyset:
                        return idx
                    self._file_cut(st, chunk, up=up, down=down)
                    idx += len(chunk)
                    continue
                st.degrees.update(deg)

            pos = 0
            while pos < len(chunk):
                if budget <= 0 or time.monotonic() >= st.walk_deadline:
                    break
                # The longest prefix whose estimate fits.
                prefix: List[Tuple[str, str]] = []
                est_sum = 0
                j = pos
                while j < len(chunk):
                    e = self._walk_estimate(chunk[j][0], st, up=up, down=down)
                    if est_sum + e > budget:
                        break
                    prefix.append(chunk[j])
                    est_sum += e
                    j += 1
                if not prefix:
                    anchor = chunk[pos]
                    if first_of_page and st.progress == 0:
                        spent = await self._hub_page(anchor, st, up=up, down=down, budget=budget)
                        budget -= spent
                        pos += 1
                        continue
                    if keyset:
                        return idx + pos
                    self._file_cut(st, [anchor], up=up, down=down)
                    pos += 1
                    continue
                spent = await self._expand_prefix(prefix, st, up=up, down=down)
                budget -= spent
                pos = j
            if pos < len(chunk):
                # Budget or deadline ended the chunk mid-way.
                if keyset:
                    return idx + pos
                if time.monotonic() >= st.walk_deadline:
                    st.reasons.append("timeout")
                self._file_cut(st, chunk[pos:], up=up, down=down)
            idx += len(chunk)
        return n

    def _walk_estimate(self, urn: str, st: "_ClosureWalk", *, up: bool, down: bool) -> int:
        d_in, d_out = st.degrees.get(urn, (0, 0))
        return (0 if urn in st.discovered else 1) + (d_in if up else 0) + (d_out if down else 0)

    def _file_cut(
        self, st: "_ClosureWalk", anchors: List[Tuple[str, str]], *, up: bool, down: bool,
    ) -> None:
        """An anchor the walk could not afford (or could not read): a
        cursor-less frontier entry in each requested direction. It is still
        shipped when it was already discovered; a never-discovered anchor
        (an explicit seed) is added to ``discovered`` so the client can stamp
        the entry — the client holds it anyway."""
        for urn, label in anchors:
            if urn not in st.discovered:
                st.discovered.add(urn)
                st.visited.add(urn)
                st.labels.setdefault(urn, label)
            if up:
                st.cut_up[urn] = None
            if down:
                st.cut_down[urn] = None
        if anchors and "max_nodes" not in st.reasons and "timeout" not in st.reasons:
            st.reasons.append("max_nodes")

    async def _expand_prefix(
        self,
        prefix: List[Tuple[str, str]],
        st: "_ClosureWalk",
        *,
        up: bool,
        down: bool,
    ) -> int:
        """Expand a prefix of anchors whose degree estimate fits. Asks each
        direction for exactly ``sum(degree) + 1`` rows: more rows than the
        degrees promised means the graph changed under us, and that direction
        is re-offered as cut rather than committed half-read. A failed label
        bucket files its anchors as cut under ``timeout``; the other buckets
        commit. Returns the number of NEW nodes committed."""
        labels = {urn: (label or st.labels.get(urn) or "") for urn, label in prefix}
        spent = 0
        for urn, _ in prefix:
            if urn not in st.discovered:
                st.discovered.add(urn)
                st.visited.add(urn)
                spent += 1
            st.labels.setdefault(urn, labels[urn])
        st.progress += len(prefix)

        for direction, active, key in (("incoming", up, 0), ("outgoing", down, 1)):
            if not active:
                continue
            wanted = [(urn, lbl) for urn, lbl in labels.items() if st.degrees.get(urn, (0, 0))[key] > 0]
            if not wanted:
                continue
            expected = sum(st.degrees[urn][key] for urn, _ in wanted)
            rows, failed_labels = await self._expand_raw_lineage_set(
                [urn for urn, _ in wanted], dict(wanted), direction, st.ltypes,
                expected + 1, st.query_timeout(),
            )
            cut_dir = st.cut_up if direction == "incoming" else st.cut_down
            if failed_labels:
                st.reasons.append("timeout")
                for urn, lbl in wanted:
                    if lbl in failed_labels:
                        cut_dir[urn] = None
            if len(rows) > expected:
                # Drift: the graph has more than the degrees said. Nothing
                # from this direction is committed; every anchor is re-offered.
                for urn, _ in wanted:
                    cut_dir[urn] = None
                if "max_nodes" not in st.reasons:
                    st.reasons.append("max_nodes")
                continue
            spent += self._commit_rows(rows, st, direction)
        return spent

    def _commit_rows(self, rows: List[Dict[str, Any]], st: "_ClosureWalk", direction: str) -> int:
        """Record edges and newly discovered partners. Edge FIRST, visited
        second: an edge into a node the client already holds is the seam that
        stitches this step onto its graph. Returns the number of new nodes."""
        spent = 0
        for rec in rows:
            if not st.addressable(rec):
                continue
            other = rec.get("otherUrn")
            is_new = bool(other) and other not in st.visited
            if is_new and len(st.discovered) >= st.max_nodes:
                # Defensive: the estimate is an upper bound, so this is only
                # reachable under concurrent writes. Drop the edge WITH the
                # node and re-offer the near end.
                near = rec["targetUrn"] if direction == "incoming" else rec["sourceUrn"]
                (st.cut_up if direction == "incoming" else st.cut_down)[near] = None
                if "max_nodes" not in st.reasons:
                    st.reasons.append("max_nodes")
                continue
            st.record_edge(rec)
            if not is_new:
                continue
            st.visited.add(other)
            st.discovered.add(other)
            st.labels[other] = rec.get("otherLabel") or ""
            spent += 1
            if direction == "incoming":
                st.upstream_urns.add(other)
                st.ring_up.append((other, st.labels[other]))
            else:
                st.downstream_urns.add(other)
                st.ring_down.append((other, st.labels[other]))
        return spent

    async def _hub_page(
        self,
        anchor: Tuple[str, str],
        st: "_ClosureWalk",
        *,
        up: bool,
        down: bool,
        budget: int,
    ) -> int:
        """An anchor whose adjacency cannot fit the page: ship its first page
        per direction by edge id. Upstream gets half the budget, downstream
        the rest; a direction whose page came back FULL carries a real
        ``e:<last id + 1>`` cursor and a cut entry, a direction with fewer
        rows is complete. Returns the new nodes spent."""
        urn, label = anchor
        spent = 0
        if urn not in st.discovered:
            st.discovered.add(urn)
            st.visited.add(urn)
            spent += 1
            budget -= 1
        st.labels.setdefault(urn, label or "")
        st.progress += 1
        plan: List[Tuple[str, str, int]] = []
        if up and down:
            share_up = (budget + 1) // 2
            plan.append(("incoming", "up", share_up))
            plan.append(("outgoing", "down", -1))       # the rest, decided after up
        elif up:
            plan.append(("incoming", "up", budget))
        elif down:
            plan.append(("outgoing", "down", budget))
        for direction, side, limit in plan:
            if limit < 0:
                limit = budget
            if limit <= 0:
                (st.cut_up if side == "up" else st.cut_down)[urn] = None
                if "max_nodes" not in st.reasons:
                    st.reasons.append("max_nodes")
                continue
            rows, last_edge_id = await self._page_raw_lineage_single(
                urn, label or st.labels.get(urn) or "", direction, st.ltypes,
                0, limit, st.query_timeout(),
            )
            if rows is None:
                st.reasons.append("timeout")
                (st.cut_up if side == "up" else st.cut_down)[urn] = None
                continue
            new = self._commit_rows(rows, st, direction)
            spent += new
            budget -= new
            if len(rows) >= limit:
                (st.cut_up if side == "up" else st.cut_down)[urn] = None
                if last_edge_id is not None:
                    st.paged[(urn, side)] = f"e:{last_edge_id + 1}"
                if "max_nodes" not in st.reasons:
                    st.reasons.append("max_nodes")
        return spent

    async def _expand_raw_lineage_set(
        self,
        frontier: List[str],
        frontier_labels: Dict[str, str],
        direction: str,
        ltypes: List[str],
        limit: int,
        timeout_secs: float,
    ) -> Tuple[List[Dict[str, Any]], Set[str]]:
        """One BFS hop over RAW lineage edges — the regime-independent core of
        ``trace_closure``. Returns ``(rows, failed_labels)``: the label
        buckets whose query failed are named, never silently empty — the
        caller re-offers their anchors as cut entries under ``timeout``.

        Unlike ``_expand_aggregated_set`` this walks the DECLARED lineage
        rel-types directly (``[r:LTYPE1|LTYPE2|...]``) with NO neighbour
        label/level filter: focus scoping comes from starting at the focus and
        following its ACTUAL lineage, not from constraining peers. Reads the
        MAIN graph (raw edges live there, not the projection graph), so it is
        correct at the finest grain even in boundary regime where leaf rollups
        are never materialised.

        ``direction``: ``'incoming'`` walks upstream (``(f)<-[r]-(o)``),
        ``'outgoing'`` walks downstream (``(f)-[r]->(o)``). Each returned record
        is oriented source->target and carries ``otherUrn``/``otherLabel`` — the
        far (newly-discovered) endpoint and its entity-type label — so the
        caller seeds the next frontier ALREADY label-bucketed without a
        separate label round-trip.

        The frontier is bucketed by label so each sub-query uses the per-label
        ``(:Label).urn`` index (there is no label-less URN index; an unlabeled
        bucket pays one scan, still correct).

        There is deliberately NO exclude filter. The caller's already-known
        set is applied in Python AFTER the row is recorded, so an edge into a
        known node still ships while the node itself does not — see the note
        at the call site in ``trace_closure`` for the diamond this protects.
        """
        if not frontier or limit <= 0 or not ltypes:
            return [], set()

        by_label: Dict[str, List[str]] = {}
        for urn in frontier:
            by_label.setdefault(frontier_labels.get(urn) or "", []).append(urn)

        if direction == "incoming":
            arrow = "<-[r:{rel}]-"
            source_var, target_var = "o", "f"
        else:
            arrow = "-[r:{rel}]->"
            source_var, target_var = "f", "o"
        rel_alt = "|".join(_sanitize_label(t) for t in ltypes)
        per_query_timeout = max(0.6, min(CLOSURE_QUERY_CAP_SECS, timeout_secs))
        ident = self._identity_property()

        queries: List[Tuple[str, str, Dict[str, Any]]] = []
        for f_label, urns in by_label.items():
            sl = _sanitize_label(f_label) if f_label else ""
            label_clause = f":{sl}" if sl else ""
            where_clause = f"WHERE {_ident_match(ident, 'f', 'frontier')} "
            params: Dict[str, Any] = {"frontier": urns, "limit": limit}
            cypher = (
                f"MATCH (f{label_clause}){arrow.format(rel=rel_alt)}(o) "
                + where_clause
                + f"RETURN {_ident_of(ident, source_var)} AS sourceUrn, "
                f"{_ident_of(ident, target_var)} AS targetUrn, "
                "id(r) AS edgeId, type(r) AS edgeType, "
                f"{_ident_of(ident, 'o')} AS otherUrn, labels(o)[0] AS otherLabel "
                "LIMIT $limit"
            )
            queries.append((f_label, cypher, params))

        async def _run(c: str, p: Dict[str, Any]):
            try:
                return await self._ro_query(
                    c, params=p, timeout=per_query_timeout, op="trace.closure_expand",
                )
            except Exception as exc:
                logger.warning(
                    "trace_closure: raw lineage expand (%s) failed: %s",
                    direction, exc,
                )
                return None

        results = await asyncio.gather(*(_run(c, p) for _, c, p in queries))

        out: List[Dict[str, Any]] = []
        failed_labels: Set[str] = set()
        seen_edge_ids: Set[str] = set()
        for (f_label, _c, _p), result in zip(queries, results):
            if result is None:
                failed_labels.add(f_label)
                continue
            for row in (result.result_set or []):
                try:
                    eid = str(row[2]) if row[2] is not None else f"raw-{row[0]}-{row[1]}"
                    if eid in seen_edge_ids:
                        continue
                    seen_edge_ids.add(eid)
                    out.append({
                        "sourceUrn": row[0],
                        "targetUrn": row[1],
                        "edgeId": eid,
                        "edgeType": str(row[3]) if row[3] else ltypes[0],
                        "otherUrn": row[4],
                        "otherLabel": row[5],
                    })
                    if len(out) >= limit:
                        return out, failed_labels
                except Exception:
                    continue
        return out, failed_labels

    async def _collect_lineage_seed(
        self,
        focus_urn: str,
        focus_label: str,
        ltypes: List[str],
        ctypes: List[str],
        cap: int,
        timeout_secs: float,
        after_urn: Optional[str] = None,
    ) -> Tuple[List[Tuple[str, str]], bool]:
        """The anchors the closure walk STARTS from, in walk order.

        Lineage lives at the leaves, never on containers. A LEAF focus is its
        own seed. A CONTAINER focus (a Domain/Layer/Table with no lineage of
        its own) contributes nothing directly — so this is the ONE place
        containment flows DOWNWARD: walk containment down to find which
        descendants of the top-most node carry incident lineage, and seed from
        those. The closure BFS then shows only their LINEAGE hops; containment
        is never a hop. Bounded by ``cap`` (a container with more lineage
        leaves than that spills to the lazy/coarse path — handled by the
        caller's ``max_nodes`` truncation + cursor).

        Returns ``(anchors, failed)``: ``anchors`` is the focus's own row
        (page one only, when it carries lineage) followed by its
        lineage-bearing descendants ORDERED BY urn, as ``(urn, label)``
        pairs (label-bucketed for index-seeking sub-queries — no extra label
        lookup), at most ``cap`` descendants. The caller passes
        ``max_nodes + 1`` so a capped enumeration always leaves a KNOWN
        pending anchor for the cursor — the walk, not this query, decides
        where the page ends. ``after_urn`` is the INCLUSIVE keyset resume
        point (``d.urn >= $after``): it names the next anchor to consider,
        mirroring the ``e:<next id>`` convention. ``failed`` is True when a
        query errored; the caller reports ``seed_failed`` rather than
        shipping an empty page that claims to be complete.

        The caller's ``exclude_urns`` deliberately plays NO part here: it
        governs what is re-SHIPPED, never where the walk STARTS. Dropping a
        held node from the seed only means never re-deriving the hops it
        has not been asked about yet — see the ``wanted`` comment in
        ``trace_closure``, which is the same rule on the explicit-seed path.
        """
        if not ltypes:
            return [(focus_urn, focus_label)], False

        rel_alt = "|".join(_sanitize_label(t) for t in ltypes)
        per_query_timeout = max(0.6, min(CLOSURE_QUERY_CAP_SECS, timeout_secs))
        sl = _sanitize_label(focus_label) if focus_label else ""
        label_clause = f":{sl}" if sl else ""
        ident = self._identity_property()
        focus_pattern, focus_pred = _ident_node(ident, "f", label_clause, "urn")
        focus_where = f"{focus_pred} AND " if focus_pred else ""
        d_ident = _ident_of(ident, "d")

        # FalkorDB REJECTS the tempting single-round-trip form
        #     WITH [f] + collect(DISTINCT d) AS cands
        # (mixing a node alias with an aggregation) — it fails with
        #     "_AR_EXP_UpdateEntityIdx: Unable to locate a value with alias f"
        # VERIFIED against a live engine (a fake that string-matches Cypher
        # cannot catch this). So: two separately-valid queries, GATHERED, and
        # unioned in Python — a cursor role, not a filter:
        #   (1) does the focus itself carry lineage?         → LEAF focus
        #   (2) which containment descendants carry lineage? → CONTAINER focus
        # A seed-page CONTINUATION (after_urn) re-collects only descendants
        # past the keyset boundary; the focus-self seed belongs to page one.
        queries: List[Tuple[str, Dict[str, Any]]] = [] if after_urn else [(
            f"MATCH {focus_pattern} WHERE {focus_where}(f)-[:{rel_alt}]-() "
            f"RETURN {_ident_of(ident, 'f')} AS urn, labels(f)[0] AS label",
            {"urn": focus_urn},
        )]
        descendants_idx = len(queries)
        if ctypes:
            ct_alt = "|".join(_sanitize_label(t) for t in ctypes)
            hops = self._containment_hop_bound()
            # ORDER BY urn makes the page deterministic and the keyset
            # (`d.urn > $after`) a true resume point — SKIP-free, so a deep
            # page costs the same as the first.
            after_clause = f"AND {d_ident} >= $after " if after_urn else ""
            queries.append((
                f"MATCH {focus_pattern}-[c:{ct_alt}*1..{hops}]->(d) "
                f"WHERE {focus_where}(d)-[:{rel_alt}]-() {after_clause}"
                f"RETURN DISTINCT {d_ident} AS urn, labels(d)[0] AS label "
                "ORDER BY urn LIMIT $cap",
                {"urn": focus_urn, "cap": cap, **({"after": after_urn} if after_urn else {})},
            ))
        elif after_urn:
            # No containment types ⇒ no descendant pages exist to resume.
            return [], False

        async def _run_seed(c: str, prm: Dict[str, Any]):
            try:
                return await self._ro_query(
                    c, params=prm, timeout=per_query_timeout, op="trace.closure_seed",
                )
            except Exception as exc:
                logger.warning(
                    "trace_closure: seed query failed for %s: %s", focus_urn, exc,
                )
                return None

        results = await asyncio.gather(*(_run_seed(c, prm) for c, prm in queries))
        failed = any(r is None for r in results)

        # The focus's own row first (page one), then descendants in urn
        # order — the order the walk consumes them, and the order the keyset
        # cursor resumes.
        seed: List[Tuple[str, str]] = []
        seen: Set[str] = set()
        for result in results:
            if result is None:
                continue
            for row in (result.result_set or []):
                u = _identity_str(row[0])
                if not u or u in seen:
                    continue
                seen.add(u)
                seed.append((u, (row[1] if len(row) > 1 else None) or ""))
        return seed, failed

    async def _descendant_lineage_seed(
        self,
        urns: List[str],
        labels: Dict[str, str],
        ltypes: List[str],
        ctypes: List[str],
        cap: int,
        timeout_secs: float,
        after_urn: Optional[str] = None,
    ) -> Tuple[List[Tuple[str, str]], bool]:
        """Which lineage-bearing entities live BENEATH these seeds, in urn
        order, resumable by the same inclusive keyset cursor as
        ``_collect_lineage_seed`` (``d.urn >= $after``).

        ``_collect_lineage_seed``'s containment-descent, asked of a SET
        rather than of one anchor: a walk continuation names the cards the
        reader clicked, and a card that holds finer things carries no
        lineage of its own — its columns do. Seeds that ARE leaves simply
        contribute nothing here (a leaf has no containment children), so
        the caller can hand over its whole seed list without sorting them
        first.

        Bucketed by label for the per-label ``(:Label).urn`` index, the
        same way ``_expand_raw_lineage_set`` buckets its frontier (there is
        no label-less URN index; an unlabeled bucket pays one scan, still
        correct). Each bucket is ``ORDER BY urn LIMIT $cap``; with several
        buckets the union is trimmed to the SAFE BOUND ``B = min(last urn of
        every bucket that filled its cap)`` so the merged list has no gap a
        later page could fall into — every un-enumerated row of a capped
        bucket is ``> B``. Returns ``(anchors, failed)``; ``failed`` names a
        query error the caller must report (``seed_failed``) instead of
        walking the literal seeds as if nothing lived beneath them.
        """
        if not urns or not ltypes or not ctypes or cap <= 0:
            return [], False

        rel_alt = "|".join(_sanitize_label(t) for t in ltypes)
        ct_alt = "|".join(_sanitize_label(t) for t in ctypes)
        hops = self._containment_hop_bound()
        per_query_timeout = max(0.6, min(CLOSURE_QUERY_CAP_SECS, timeout_secs))
        ident = self._identity_property()
        d_ident = _ident_of(ident, "d")
        after_clause = f"AND {d_ident} >= $after " if after_urn else ""

        by_label: Dict[str, List[str]] = {}
        for u in urns:
            by_label.setdefault(labels.get(u) or "", []).append(u)

        async def _run(f_label: str, bucket: List[str]):
            sl = _sanitize_label(f_label) if f_label else ""
            label_clause = f":{sl}" if sl else ""
            cypher = (
                f"MATCH (f{label_clause})-[c:{ct_alt}*1..{hops}]->(d) "
                f"WHERE {_ident_match(ident, 'f', 'seeds')} AND (d)-[:{rel_alt}]-() {after_clause}"
                f"RETURN DISTINCT {d_ident} AS urn, labels(d)[0] AS label "
                "ORDER BY urn LIMIT $cap"
            )
            params: Dict[str, Any] = {"seeds": bucket, "cap": cap}
            if after_urn:
                params["after"] = after_urn
            try:
                return await self._ro_query(
                    cypher, params=params,
                    timeout=per_query_timeout, op="trace.closure_seed",
                )
            except Exception as exc:
                logger.warning(
                    "trace_closure: descendant seed query failed: %s", exc,
                )
                return None

        results = await asyncio.gather(
            *(_run(lbl, bucket) for lbl, bucket in by_label.items())
        )

        failed = any(r is None for r in results)
        merged: Dict[str, str] = {}
        bound: Optional[str] = None
        for result in results:
            if result is None:
                continue
            rows = result.result_set or []
            for row in rows:
                u = _identity_str(row[0])
                if not u or u in merged:
                    continue
                merged[u] = (row[1] if len(row) > 1 else None) or ""
            if len(rows) >= cap and rows[-1][0]:
                last = str(rows[-1][0])
                bound = last if bound is None else min(bound, last)
        anchors = sorted(merged.items())
        if bound is not None:
            anchors = [(u, lbl) for u, lbl in anchors if u <= bound]
        return anchors, failed

    async def _page_raw_lineage_single(
        self,
        urn: str,
        label: str,
        direction: str,
        ltypes: List[str],
        after_id: Optional[int],
        limit: int,
        timeout: float,
    ) -> Tuple[Optional[List[Dict[str, Any]]], Optional[int]]:
        """Cursor page over ONE node's raw-lineage adjacency in ONE
        direction — the lazy/coarse fallback for a single frontier node
        whose full hop would blow the BFS budget, paired with
        ``_expand_raw_lineage_set``'s batched hop.

        Stable-ordered by ``id(r)``. ``after_id`` is INCLUSIVE — "the next
        edge id to consider", not "the last one you saw" — so ``0`` means
        from the start and the caller's next cursor is ``last_edge_id + 1``.
        The exclusive form could not express "from the start" at all: the
        wire grammar is ``^e:\\d+$``, so the only available start was
        ``e:0``, which silently skipped the edge with ``id(r) == 0``. Row
        dicts use the SAME keys as ``_expand_raw_lineage_set`` rows so
        callers can share processing code between the batched and
        single-node paths.

        ``label`` falsy falls back to an unlabeled anchor match — a
        single-node scan, so the missing per-label index is an accepted
        cost here (unlike the frontier-wide bucketing in the sibling
        helpers, where an unlabeled bucket would pay that cost per URN).
        """
        if not ltypes or limit <= 0:
            return [], None

        after = 0 if after_id is None else after_id
        sl = _sanitize_label(label) if label else ""
        label_clause = f":{sl}" if sl else ""
        rel_alt = "|".join(_sanitize_label(t) for t in ltypes)
        ident = self._identity_property()
        f_ident, o_ident = _ident_of(ident, "f"), _ident_of(ident, "o")
        anchor, anchor_pred = _ident_node(ident, "f", label_clause, "urn")

        if direction == "incoming":
            arrow = f"<-[r:{rel_alt}]-"
            source_expr, target_expr = o_ident, f_ident
        else:
            arrow = f"-[r:{rel_alt}]->"
            source_expr, target_expr = f_ident, o_ident

        cypher = (
            f"MATCH {anchor}{arrow}(o) "
            f"WHERE {f'{anchor_pred} AND ' if anchor_pred else ''}id(r) >= $after "
            f"RETURN id(r) AS edgeId, {source_expr} AS sourceUrn, {target_expr} AS targetUrn, "
            f"type(r) AS edgeType, {o_ident} AS otherUrn, labels(o)[0] AS otherLabel "
            "ORDER BY id(r) "
            "LIMIT $limit"
        )
        # Per-query bound, same as the sibling walk helpers — deliberately
        # NOT the caller's whole remaining budget. Keeping every individual
        # page query small is what lets the closure's overall deadline
        # degrade to a truncated (200) response instead of one runaway
        # query eating the whole request; a single label-qualified anchor
        # page at LIMIT <= 2000 fits comfortably inside this bound.
        per_query_timeout = max(0.6, min(CLOSURE_QUERY_CAP_SECS, timeout))
        try:
            result = await self._ro_query(
                cypher, params={"urn": urn, "after": after, "limit": limit},
                timeout=per_query_timeout, op="trace.closure_page",
            )
        except Exception as exc:
            logger.warning(
                "trace_closure: page query failed for %s (%s): %s", urn, direction, exc,
            )
            # None, not []: the caller must tell "nothing there" from "could
            # not read" — the latter is a flagged, resumable page.
            return None, None

        rows: List[Dict[str, Any]] = []
        last_edge_id: Optional[int] = None
        for row in (result.result_set or []):
            try:
                raw_eid = row[0]
                eid_int = int(raw_eid) if raw_eid is not None else None
                rows.append({
                    "sourceUrn": row[1],
                    "targetUrn": row[2],
                    "edgeId": str(raw_eid) if raw_eid is not None else f"raw-{row[1]}-{row[2]}",
                    "edgeType": str(row[3]) if row[3] else ltypes[0],
                    "otherUrn": row[4],
                    "otherLabel": row[5],
                })
                if eid_int is not None:
                    last_edge_id = eid_int
            except Exception:
                continue
        return rows, last_edge_id

    async def _collect_ancestor_urns(
        self, urns: List[str], ctypes: List[str],
    ) -> List[str]:
        """Collect ALL containment ancestors of the given URNs.

        Foundational for trace responses: a trace returns lineage URNs at
        whatever level the user picked (e.g. column-level schemaFields), but
        the canvas needs the full ancestor chain (Dataset → Container →
        Domain) to position those URNs in the layered hierarchy. Without
        this, the trace nodes render as orphans or get filtered out by layer
        assignment.

        Reads from the Redis ancestor-chain cache populated by aggregation
        (:func:`_get_ancestor_chain` / :func:`_compute_and_store_ancestors_bulk`).
        On cache miss the bulk helper falls back to a per-URN typed Cypher
        with concurrency 4, then back-fills the cache for future trace
        requests. This replaces the previous single ``UNWIND $urns ...
        <-[c*1..10]-(ancestor)`` query that re-walked containment on every
        trace and was the second-biggest CPU consumer after the BFS itself.

        Raises on hard failure (Redis + Cypher both unavailable) so the
        caller can surface ``truncationReason="ancestors_failed"`` instead
        of silently dropping the containment chain (which produces canvas
        orphans).
        """
        if not urns or not ctypes:
            return []
        try:
            chains = await self._compute_and_store_ancestors_bulk(list(urns))
        except Exception as exc:
            logger.warning(
                "trace_at_level: ancestor collection failed for %d urns: %s",
                len(urns), exc,
            )
            raise

        # ``_compute_and_store_ancestors_bulk`` returns a {urn: chain} map.
        # Flatten + dedupe while preserving first-seen order so any caller
        # that depends on parent-before-grandparent ordering still gets it.
        seen: Set[str] = set()
        out: List[str] = []
        for chain in chains.values():
            for ancestor in chain or []:
                if ancestor and ancestor not in seen:
                    seen.add(ancestor)
                    out.append(ancestor)
        return out

    async def _edge_depth_stamps(
        self, source_urn: str, target_urn: str,
    ) -> Optional[Tuple[int, int]]:
        """The expanded :AGGREGATED edge's own containment-depth stamps
        (sourceDepth, targetDepth), or None when the edge is missing or
        pre-dates the depth-stamp generation — the structural-drill
        dispatch signal."""
        try:
            res = await self._proj_ro_query(
                "MATCH (s)-[r:AGGREGATED]->(t) "
                "WHERE s.urn = $s AND t.urn = $t "
                "AND r.sourceDepth IS NOT NULL AND r.targetDepth IS NOT NULL "
                "RETURN r.sourceDepth, r.targetDepth LIMIT 1",
                params={"s": source_urn, "t": target_urn},
            )
            rows = res.result_set or []
            if rows and rows[0] and rows[0][0] is not None and rows[0][1] is not None:
                return int(rows[0][0]), int(rows[0][1])
        except Exception as exc:
            logger.debug("edge depth-stamp read failed: %s", exc)
        return None

    async def _frontier_depths_from_stamps(
        self, urns: List[str], *,
        deadline: Optional[float] = None,
        pressure: Optional["_ReadPressure"] = None,
    ) -> Dict[str, int]:
        """urn → containment depth, read from any stamped incident
        :AGGREGATED cell (two bounded relation-anchored queries — no
        containment walk). Nodes with no stamped incident cell are
        absent; callers fall back to type/label filters for those.

        With ``pressure`` (an aggregated read's record), a probe that failed,
        or that the read's clock (``deadline``) no longer fits, is recorded
        as a loss: its urns read as depth 0, which drops their mixed-depth
        pairs, so the answer is short and must say so."""
        out: Dict[str, int] = {}

        async def _probe(cypher: str, bucket: List[str], key: str) -> list:
            if _read_spent(deadline):
                if pressure is not None:
                    pressure.degrade("timeout")
                return []
            try:
                res = await self._proj_ro_query(
                    cypher, params={"urns": bucket},
                    timeout=_within(self._READ_TIMEOUT, deadline), op="trace.frontier_depths",
                )
                return res.result_set or []
            except Exception as exc:
                logger.debug("frontier depth-stamp read (%s) failed: %s", key, exc)
                if pressure is not None:
                    pressure.degrade(_lost_batch_kind(exc))
                return []

        # Both directions × all label buckets GATHERED — these ran
        # strictly sequentially before (2 round-trips per bucket per hop,
        # each paying full RTT against a remote FalkorDB).
        tasks = []
        for f_label, bucket in await self._label_buckets(urns):
            f_anchor = f"(f:{f_label})" if f_label else "(f)"
            tasks.append(_probe(
                f"MATCH {f_anchor}-[r:AGGREGATED]->() "
                "WHERE f.urn IN $urns AND r.sourceDepth IS NOT NULL "
                "RETURN f.urn, max(r.sourceDepth)", bucket, "out"))
            tasks.append(_probe(
                f"MATCH ()-[r:AGGREGATED]->{f_anchor} "
                "WHERE f.urn IN $urns AND r.targetDepth IS NOT NULL "
                "RETURN f.urn, max(r.targetDepth)", bucket, "in"))
        for rows in await asyncio.gather(*tasks):
            for row in rows:
                if row and row[0] is not None and row[1] is not None:
                    u, d = str(row[0]), int(row[1])
                    if out.get(u, -1) < d:
                        out[u] = d
        return out

    async def _collect_children_pair(
        self,
        source_urn: str,
        target_urn: str,
        ctypes: List[str],
        limit: int,
        drill_anchor: Optional[str] = None,
    ) -> Tuple[List[str], List[str]]:
        """STRUCTURAL drill: DIRECT containment children — one step below
        the expanded pair. Label-agnostic, so self-nesting ontologies
        drill correctly at every depth; on aligned type-structured trees
        the children ARE the next type level, so behavior is unchanged.

        ``drill_anchor`` names the side being OPENED. Only it descends;
        the other contributes itself plus its whole subtree, so anchors
        at very different depths can still meet. Without it both sides
        advance from their own depth (ragged pairs included), which is
        the historical behaviour and correct only for a pair that was
        already aligned.

        Either way a childless side falls back to the anchor itself."""
        ident = self._identity_property()
        child_of = _ident_of(ident, "child")
        if drill_anchor is not None:
            partner = target_urn if drill_anchor == source_urn else source_urn
            depth = max(len(getattr(self, "_entity_type_levels", {}) or {}), 10)
            a_pat, a_pred = _ident_node(ident, "a", await self._label_clause(drill_anchor), "drill")
            b_pat, b_pred = _ident_node(ident, "b", await self._label_clause(partner), "partner")
            a_and = f"{a_pred} AND " if a_pred else ""
            b_where = f" WHERE {b_pred}" if b_pred else ""
            # Variable-length containment walks name their types in the pattern:
            # FalkorDB (v4.18) rejects ``ALL(rel IN c WHERE type(rel) IN $ctypes)``
            # over a ``[c*1..N]`` with "expected List or Null but was Edge" as soon
            # as the walk has rows, which failed every level drill.
            c_alt = "|".join(_sanitize_label(t) for t in ctypes if t)
            subtree = (
                # ...and everything beneath it, at any depth.
                f" UNION MATCH {b_pat}-[c:{c_alt}*1..{depth}]->(sub){b_where} "
                f"WITH DISTINCT {_ident_of(ident, 'sub')} AS urn "
                "LIMIT $limit "
                "RETURN 'p' AS side, collect(urn) AS urns"
            ) if c_alt else ""
            cypher = (
                # The opened side — one containment step down.
                f"MATCH {a_pat}-[c]->(child) "
                f"WHERE {a_and}type(c) IN $ctypes "
                f"WITH DISTINCT {child_of} AS urn "
                "LIMIT $limit "
                "RETURN 'd' AS side, collect(urn) AS urns "
                "UNION "
                # The partner — itself...
                f"MATCH {b_pat}{b_where} "
                f"RETURN 'p' AS side, [{_ident_of(ident, 'b')}] AS urns"
                f"{subtree}"
            )
            result = await self._ro_query(
                cypher,
                params={"drill": drill_anchor, "partner": partner,
                        "ctypes": ctypes, "limit": limit},
                op="trace.children_drill",
                timeout=2.0,
            )
            drilled: List[str] = []
            partner_side: List[str] = []
            for row in (result.result_set or []):
                if not row or len(row) < 2:
                    continue
                urns = [s for s in map(_identity_str, row[1] if isinstance(row[1], list) else []) if s]
                if row[0] == 'd':
                    drilled.extend(urns)
                elif row[0] == 'p':
                    partner_side.extend(urns)
            drilled = list(dict.fromkeys(drilled)) or [drill_anchor]
            partner_side = list(dict.fromkeys(partner_side)) or [partner]
            return (drilled, partner_side) if drill_anchor == source_urn else (partner_side, drilled)

        a_pat, a_pred = _ident_node(ident, "a", await self._label_clause(source_urn), "source")
        b_pat, b_pred = _ident_node(ident, "b", await self._label_clause(target_urn), "target")
        a_and = f"{a_pred} AND " if a_pred else ""
        b_and = f"{b_pred} AND " if b_pred else ""
        cypher = (
            f"MATCH {a_pat}-[c]->(child) "
            f"WHERE {a_and}type(c) IN $ctypes "
            f"WITH DISTINCT {child_of} AS urn "
            "LIMIT $limit "
            "RETURN 's' AS side, collect(urn) AS urns "
            "UNION "
            f"MATCH {b_pat}-[c]->(child) "
            f"WHERE {b_and}type(c) IN $ctypes "
            f"WITH DISTINCT {child_of} AS urn "
            "LIMIT $limit "
            "RETURN 't' AS side, collect(urn) AS urns"
        )
        result = await self._ro_query(
            cypher,
            params={"source": source_urn, "target": target_urn,
                    "ctypes": ctypes, "limit": limit},
            op="trace.children_pair",
            timeout=2.0,
        )
        s_urns: List[str] = []
        t_urns: List[str] = []
        for row in (result.result_set or []):
            if not row or len(row) < 2:
                continue
            urns = [s for s in map(_identity_str, row[1] if isinstance(row[1], list) else []) if s]
            if row[0] == 's':
                s_urns.extend(urns)
            elif row[0] == 't':
                t_urns.extend(urns)
        return (
            list(dict.fromkeys(s_urns)) or [source_urn],
            list(dict.fromkeys(t_urns)) or [target_urn],
        )

    async def _collect_descendants_pair_at_level(
        self,
        source_urn: str,
        target_urn: str,
        target_level: int,
        ctypes: List[str],
        limit: int,
        drill_anchor: Optional[str] = None,
    ) -> Tuple[List[str], List[str]]:
        """Collect descendants of both anchors in a SINGLE Cypher round-trip.

        LEGACY (type-level) path — used only when the expanded edge has
        no depth stamps (``expand_aggregated`` dispatches stamped edges
        to ``_collect_children_pair`` instead). Bounded depth-10
        containment descent; per-anchor row LIMIT applied before
        ``collect()`` so the slice form (which previously tripped
        FalkorDB's "expected List or Null but was Edge" planner error) is
        never used.

        Returns ``(source_urns, target_urns)``. Either side may be empty if
        the anchor's label does not match ``target_level``'s type set.
        """
        # ``drill_anchor`` names the side being OPENED. Only it is
        # level-filtered; the partner contributes itself and its whole
        # subtree. Level-filtering BOTH is what empties the partner side
        # whenever it sits finer than the level asked for — a Table has
        # no descendants at a Domain's next level, so ``t_urns`` came
        # back empty and the expand reported "nothing connects" about
        # lineage that exists.
        if drill_anchor is not None:
            return await self._collect_level_and_subtree(
                drill_anchor,
                target_urn if drill_anchor == source_urn else source_urn,
                target_level, ctypes, limit,
                drilled_is_source=drill_anchor == source_urn,
            )
        types = self._types_at_level(target_level)
        if not types:
            # Nothing declared at that level. Returning empty here made
            # the expand report "nothing connects" about a level the
            # ONTOLOGY could not describe — a statement about our type
            # map, dressed up as a statement about the data. Each anchor
            # stands for itself instead, so the edge query still runs.
            return [source_urn], [target_urn]

        ident = self._identity_property()
        a_pat, a_pred = _ident_node(ident, "a", await self._label_clause(source_urn), "source")
        b_pat, b_pred = _ident_node(ident, "b", await self._label_clause(target_urn), "target")
        a_and = f"{a_pred} AND " if a_pred else ""
        b_and = f"{b_pred} AND " if b_pred else ""
        a_of, b_of, child_of = (_ident_of(ident, v) for v in ("a", "b", "child"))
        # Variable-length containment walks name their types in the pattern:
        # FalkorDB (v4.18) rejects ``ALL(rel IN c WHERE type(rel) IN $ctypes)``
        # over a ``[c*1..N]`` with "expected List or Null but was Edge" as soon
        # as the walk has rows, which failed every level drill.
        c_alt = "|".join(_sanitize_label(t) for t in ctypes if t)
        if not c_alt:
            # Empty containment — descendants of each anchor reduce to
            # the anchor itself, but only if its label matches.
            cypher = (
                f"MATCH {a_pat} WHERE {a_and}labels(a)[0] IN $types "
                f"RETURN 's' AS side, [{a_of}] AS urns "
                "UNION "
                f"MATCH {b_pat} WHERE {b_and}labels(b)[0] IN $types "
                f"RETURN 't' AS side, [{b_of}] AS urns"
            )
            params: Dict[str, Any] = {
                "source": source_urn, "target": target_urn, "types": types,
            }
        else:
            # UNION over per-anchor branches — same `WITH DISTINCT … LIMIT`
            # streaming pattern as the single-anchor helper used to (A1) so
            # the per-side `$limit` applies before ``collect()`` and the
            # path-alias never enters a slice context. One round-trip
            # instead of the prior two.
            #
            # Variable-length bound = max ontology depth (floor 10) so
            # very deep ontologies aren't truncated and shallow ones
            # don't pay for unused depth.
            #
            # NB: anchor-itself + descendants are split into two UNION
            # branches per side because FalkorDB's planner intermittently
            # rejects `[c*0..N]` with "expected List or Null but was Edge"
            # — using `[c*1..N]` (minimum one hop) avoids the zero-length
            # edge case. The anchor itself is matched directly without
            # any traversal. This is the same fix shape used elsewhere
            # in this module (e.g. _find_ancestor_with_lineage at L5142).
            max_depth = max(len(getattr(self, "_entity_type_levels", {}) or {}), 10)
            cypher = (
                # Source — anchor itself
                f"MATCH {a_pat} "
                f"WHERE {a_and}labels(a)[0] IN $types "
                f"RETURN 's' AS side, [{a_of}] AS urns "
                "UNION "
                # Source — descendants via 1..N containment hops
                f"MATCH {a_pat}-[c:{c_alt}*1..{max_depth}]->(child) "
                f"WHERE {a_and}labels(child)[0] IN $types "
                f"WITH DISTINCT {child_of} AS urn "
                "LIMIT $limit "
                "RETURN 's' AS side, collect(urn) AS urns "
                "UNION "
                # Target — anchor itself
                f"MATCH {b_pat} "
                f"WHERE {b_and}labels(b)[0] IN $types "
                f"RETURN 't' AS side, [{b_of}] AS urns "
                "UNION "
                # Target — descendants via 1..N containment hops
                f"MATCH {b_pat}-[c:{c_alt}*1..{max_depth}]->(child) "
                f"WHERE {b_and}labels(child)[0] IN $types "
                f"WITH DISTINCT {child_of} AS urn "
                "LIMIT $limit "
                "RETURN 't' AS side, collect(urn) AS urns"
            )
            params = {
                "source": source_urn, "target": target_urn,
                "ctypes": ctypes, "types": types, "limit": limit,
            }
        try:
            result = await self._ro_query(cypher, params=params, timeout=2.0)
        except Exception as exc:
            logger.warning(
                "trace_at_level: descendant pair collection failed for (%s, %s): %s",
                source_urn, target_urn, exc,
            )
            raise

        # Accumulate per side — the UNION returns 2 rows per side (anchor +
        # descendants) so overwriting would lose half the URNs.
        s_set: Set[str] = set()
        t_set: Set[str] = set()
        for row in (result.result_set or []):
            if not row or len(row) < 2:
                continue
            side = row[0]
            urns = row[1] if isinstance(row[1], list) else []
            urn_list = [s for s in map(_identity_str, urns) if s]
            if side == 's':
                s_set.update(urn_list)
            elif side == 't':
                t_set.update(urn_list)
        # An anchor that matched nothing falls back to ITSELF, mirroring
        # ``_collect_children_pair``. Without this a side could come back
        # empty and short-circuit the whole expand to zero edges — the
        # asymmetry between these two helpers was itself a bug.
        return (list(s_set) or [source_urn], list(t_set) or [target_urn])

    async def _collect_level_and_subtree(
        self,
        drilled_urn: str,
        partner_urn: str,
        target_level: int,
        ctypes: List[str],
        limit: int,
        *,
        drilled_is_source: bool,
    ) -> Tuple[List[str], List[str]]:
        """One side descends to ``target_level``; the other contributes
        itself plus its whole subtree, unfiltered. See the dispatch in
        ``_collect_descendants_pair_at_level`` for why."""
        types = self._types_at_level(target_level)
        max_depth = max(len(getattr(self, "_entity_type_levels", {}) or {}), 10)
        ident = self._identity_property()
        a_pat, a_pred = _ident_node(ident, "a", await self._label_clause(drilled_urn), "drill")
        b_pat, b_pred = _ident_node(ident, "b", await self._label_clause(partner_urn), "partner")
        a_and = f"{a_pred} AND " if a_pred else ""
        a_where = f" WHERE {a_pred}" if a_pred else ""
        b_where = f" WHERE {b_pred}" if b_pred else ""
        a_of, b_of = _ident_of(ident, "a"), _ident_of(ident, "b")
        # Variable-length containment walks name their types in the pattern:
        # FalkorDB (v4.18) rejects ``ALL(rel IN c WHERE type(rel) IN $ctypes)``
        # over a ``[c*1..N]`` with "expected List or Null but was Edge" as soon
        # as the walk has rows, which failed every level drill.
        c_alt = "|".join(_sanitize_label(t) for t in ctypes if t)
        parts = [
            # The opened side — anchor itself when it already sits at the level
            f"MATCH {a_pat} WHERE {a_and}labels(a)[0] IN $types "
            f"RETURN 'd' AS side, [{a_of}] AS urns",
            # ...and its descendants at that level
            f"MATCH {a_pat}-[c:{c_alt}*1..{max_depth}]->(child) "
            f"WHERE {a_and}labels(child)[0] IN $types "
            f"WITH DISTINCT {_ident_of(ident, 'child')} AS urn LIMIT $limit "
            "RETURN 'd' AS side, collect(urn) AS urns",
            # The partner — itself
            f"MATCH {b_pat}{b_where} RETURN 'p' AS side, [{b_of}] AS urns",
            # ...and everything beneath it, at any depth, any label
            f"MATCH {b_pat}-[c:{c_alt}*1..{max_depth}]->(sub){b_where} "
            f"WITH DISTINCT {_ident_of(ident, 'sub')} AS urn LIMIT $limit "
            "RETURN 'p' AS side, collect(urn) AS urns",
        ]
        if not types:
            # Nothing declared at that level — the opened side still
            # contributes itself, so the expand degrades to "does this
            # container connect at all" rather than to silence.
            parts = [
                f"MATCH {a_pat}{a_where} RETURN 'd' AS side, [{a_of}] AS urns",
                *parts[2:],
            ]
        if not c_alt:
            parts = [p for p in parts if "*1.." not in p]
        result = await self._ro_query(
            " UNION ".join(parts),
            params={"drill": drilled_urn, "partner": partner_urn,
                    "ctypes": ctypes, "types": types, "limit": limit},
            op="trace.level_and_subtree",
            timeout=2.0,
        )
        d_set: Set[str] = set()
        p_set: Set[str] = set()
        for row in (result.result_set or []):
            if not row or len(row) < 2:
                continue
            urns = [s for s in map(_identity_str, row[1] if isinstance(row[1], list) else []) if s]
            (d_set if row[0] == 'd' else p_set).update(urns)
        drilled = list(d_set) or [drilled_urn]
        partner = list(p_set) or [partner_urn]
        return (drilled, partner) if drilled_is_source else (partner, drilled)

    async def _edges_between_sets(
        self, s_urns: List[str], t_urns: List[str], level: int,
        ltypes: Optional[List[str]], use_raw: bool, limit: int,
    ) -> List[GraphEdge]:
        """Fetch edges between two URN sets — set membership, not Cartesian.

        ``use_raw=True`` reads raw lineage edges (for finest level where
        AGGREGATED == raw). Otherwise reads AGGREGATED.
        """
        if not s_urns or not t_urns:
            return []

        edges = await self._edges_between_sets_once(
            s_urns, t_urns, ltypes, use_raw=use_raw, limit=limit,
        )
        if not edges and not use_raw and ltypes:
            # The AGGREGATED read found nothing between these sets. Under
            # the same-level materialization boundary, leaf-adjacent
            # levels have NO stored cells — and the ``use_raw`` decision
            # upstream compares against the ontology-wide finest level,
            # which misclassifies when the resolved ontology mixes
            # entity families of different depths. Raw lineage is the
            # ground truth at fine grain; falling back costs one indexed
            # query and only ever fires on an empty result.
            edges = await self._edges_between_sets_once(
                s_urns, t_urns, ltypes, use_raw=True, limit=limit,
            )
        return edges

    async def _edges_between_sets_once(
        self, s_urns: List[str], t_urns: List[str],
        ltypes: Optional[List[str]], use_raw: bool, limit: int,
    ) -> List[GraphEdge]:
        # Rewritten away from ``UNWIND $sUrns AS srcUrn MATCH (s {urn:
        # srcUrn})`` because the inner unlabeled MATCH does a node scan
        # PER UNWIND iteration when the unlabeled URN index is absent —
        # exactly the antipattern that took down aggregation. The
        # ``WHERE s.urn IN $sUrns AND t.urn IN $tUrns`` form is ONE
        # scan/seek total, regardless of |sUrns|. See plan Phase 1.5.
        if use_raw:
            # Raw lineage edges by type — caller passes ltypes (lineage types)
            ltypes_eff = ltypes or []
            if not ltypes_eff:
                return []
            ident = self._identity_property()
            cypher = (
                "MATCH (s)-[r]->(t) "
                f"WHERE {_ident_match(ident, 's', 'sUrns')} AND {_ident_of(ident, 't')} IN $tUrns "
                "  AND type(r) IN $ltypes "
                f"RETURN {_ident_of(ident, 's')} AS sUrn, {_ident_of(ident, 't')} AS tUrn, type(r) AS edgeType, "
                "id(r) AS edgeId, properties(r) AS props "
                "LIMIT $limit"
            )
            params = {"sUrns": s_urns, "tUrns": t_urns, "ltypes": ltypes_eff, "limit": limit}
            graph_query = self._ro_query
        else:
            pident = self._proj_identity_property()
            cypher = (
                "MATCH (s)-[r:AGGREGATED]->(t) "
                f"WHERE {_ident_match(pident, 's', 'sUrns')} AND {_ident_of(pident, 't')} IN $tUrns "
                + ("AND any(et IN r.sourceEdgeTypes WHERE et IN $ltypes) " if ltypes else "")
                + f"RETURN {_ident_of(pident, 's')} AS sUrn, {_ident_of(pident, 't')} AS tUrn, 'AGGREGATED' AS edgeType, "
                "id(r) AS edgeId, "
                "{sourceEdgeTypes: r.sourceEdgeTypes, weight: r.weight} AS props "
                "LIMIT $limit"
            )
            params = {"sUrns": s_urns, "tUrns": t_urns, "limit": limit}
            if ltypes:
                params["ltypes"] = ltypes
            graph_query = self._proj_ro_query

        try:
            result = await graph_query(cypher, params=params)
        except Exception as exc:
            logger.warning("expand_aggregated: edge fetch failed: %s", exc)
            return []

        out: List[GraphEdge] = []
        seen_ids: Set[str] = set()
        for row in (result.result_set or []):
            try:
                edge_id = str(row[3]) if row[3] is not None else f"{row[2]}-{row[0]}-{row[1]}"
                if edge_id in seen_ids:
                    continue
                seen_ids.add(edge_id)
                props = row[4] if isinstance(row[4], dict) else {}
                out.append(GraphEdge(
                    id=edge_id,
                    sourceUrn=_identity_str(row[0]),
                    targetUrn=_identity_str(row[1]),
                    edgeType=str(row[2]),
                    properties=props or {},
                ))
            except Exception:
                continue
        return out

    async def _fetch_containment_edges(
        self, urns: List[str], ctypes: List[str],
        chains: Optional[Dict[str, List[str]]] = None,
        labels: Optional[Dict[str, str]] = None,
    ) -> List[GraphEdge]:
        """Containment edges where both endpoints are in ``urns``.

        ``labels`` (urn → entity label), when the caller has them in hand
        (the closure hydrates every participant, so it always does), anchors
        each pair chunk on the PARENT's label: ``MATCH (s:Label)-[r]->(t)``
        is an index seek, while the unlabeled form scanned the whole graph
        once per chunk — measured ~520 ms per 400 pairs on a 520k-node
        estate, eight chunks per page.

        Pair-list driven: builds the parent→child pairs we expect to exist
        from the cached ancestor chains (already populated by aggregation
        + the earlier :func:`_collect_ancestor_urns` call in
        :func:`trace_at_level`). Then issues ONE rel-typed Cypher to
        resolve the real edge type + id per pair.

        Replaces the previous ``UNWIND $urns ... MATCH (s)-[r]->(t)
        WHERE t.urn IN $urns AND type(r) IN $ctypes`` which scanned every
        outgoing edge from every URN before filtering — quadratic on
        wide trace results and a major contributor to the 8s timeout on
        100k-node graphs.

        Cold-cache fallback uses the same rel-typed alternation pattern
        so it's still faster than the legacy form.
        """
        if not urns or not ctypes:
            return []

        rel_alt = "|".join(_sanitize_label(c) for c in ctypes)
        urn_set = set(urns)
        ident = self._identity_property()
        # Parent seeked on its (indexed) identity; the child is reached by the
        # hop, so it is tested as exactly the identity the caller holds.
        s_of, t_of = _ident_of(ident, "s"), _ident_of(ident, "t")

        # Build (parent, child) pair candidates from cached chains —
        # reusing the caller's just-computed map when provided.
        if chains is None:
            try:
                chains = await self._compute_and_store_ancestors_bulk(list(urns))
            except Exception as exc:
                if _is_load_shed(exc):
                    raise   # 429 + Retry-After, not every chain dropped
                chains = {}

        pairs: Set[tuple] = set()
        for child_urn, chain in (chains or {}).items():
            prev = child_urn
            for ancestor in chain or []:
                if ancestor in urn_set and prev in urn_set:
                    pairs.add((ancestor, prev))
                prev = ancestor

        # Rewritten away from the ``UNWIND … MATCH (s {urn: …})`` form
        # for the same reason as ``_edges_between_sets``: the inner
        # unlabeled MATCH scans per-iteration without an unlabeled URN
        # index. ``WHERE s.urn IN $sUrns AND t.urn IN $tUrns`` runs one
        # scan/seek for the whole batch. The pair-bounded branch
        # post-filters Cartesian results down to the requested pairs.
        if pairs:
            # CHUNKED + NEVER-EMPTY (2026-08-20): one set×set query over a
            # full-walk's ~2,000 pairs on a 1.2M-node graph blew the 2s
            # timeout and the exception path silently returned [] — the
            # trace shipped participants WITHOUT the containment that
            # placement/nesting need ("completely disjointed" on the big
            # estates, while the Lens's small per-click pair sets fit the
            # budget). Pairs now resolve in bounded chunks, and any chunk
            # that still fails SYNTHESIZES its edges straight from the
            # ancestor chains — the chains are the truth; the query only
            # decorates real ids/types onto them.
            out: List[GraphEdge] = []
            CHUNK_PAIRS = 400
            # Bucket by the parent's label when known: one index-anchored
            # query per (label, chunk) instead of one scan per chunk.
            by_label: Dict[str, List[Tuple[str, str]]] = {}
            for pair in sorted(pairs):
                by_label.setdefault((labels or {}).get(pair[0]) or "", []).append(pair)
            chunks: List[Tuple[str, List[Tuple[str, str]]]] = []
            for lbl, lbl_pairs in by_label.items():
                for i in range(0, len(lbl_pairs), CHUNK_PAIRS):
                    chunks.append((lbl, lbl_pairs[i:i + CHUNK_PAIRS]))
            for lbl, chunk in chunks:
                chunk_set: Set[Tuple[str, str]] = set(chunk)
                s_urns = sorted({s for s, _ in chunk})
                t_urns = sorted({t for _, t in chunk})
                sl = _sanitize_label(lbl) if lbl else ""
                s_clause = f":{sl}" if sl else ""
                cypher = (
                    f"MATCH (s{s_clause})-[r:{rel_alt}]->(t) "
                    f"WHERE {_ident_match(ident, 's', 'sUrns')} AND {t_of} IN $tUrns "
                    f"RETURN {s_of} AS sUrn, {t_of} AS tUrn, "
                    "type(r) AS edgeType, id(r) AS edgeId"
                )
                resolved: Set[Tuple[str, str]] = set()
                try:
                    result = await self._ro_query(
                        cypher,
                        params={"sUrns": s_urns, "tUrns": t_urns},
                        timeout=2.0,
                    )
                    for row in (result.result_set or []):
                        pair = (_identity_str(row[0]), _identity_str(row[1]))
                        if pair not in chunk_set:
                            continue
                        resolved.add(pair)
                        out.append(GraphEdge(
                            id=str(row[3]), sourceUrn=pair[0], targetUrn=pair[1],
                            edgeType=str(row[2]), properties={},
                        ))
                except Exception as exc:
                    logger.warning(
                        "trace: containment pair-fetch chunk failed "
                        "(%d pairs) — synthesizing from chains: %s",
                        len(chunk), exc,
                    )
                for (s, t) in chunk:
                    if (s, t) in resolved:
                        continue
                    out.append(GraphEdge(
                        id=f"containment:{s}>{t}", sourceUrn=s, targetUrn=t,
                        edgeType=ctypes[0], properties={},
                    ))
            return out
        else:
            allowed_pairs = None  # type: ignore[assignment]  # no post-filter
            # Cold-cache fallback. Still rel-typed (avoids the OR-on-type
            # full edge scan of the legacy query).
            cypher = (
                f"MATCH (s)-[r:{rel_alt}]->(t) "
                f"WHERE {_ident_match(ident, 's', 'urns')} AND {t_of} IN $urns "
                f"RETURN {s_of} AS sUrn, {t_of} AS tUrn, "
                "type(r) AS edgeType, id(r) AS edgeId"
            )
            try:
                result = await self._ro_query(
                    cypher, params={"urns": list(urns)}, timeout=2.0,
                )
            except Exception as exc:
                logger.warning(
                    "trace_at_level: containment edge fallback fetch failed: %s",
                    exc,
                )
                return []

        out: List[GraphEdge] = []
        for row in (result.result_set or []):
            # In the pair-bounded branch, the rewritten Cypher returns
            # the Cartesian of (sUrns × tUrns) that have a matching
            # edge — broader than the original ``UNWIND $pairs`` form.
            # Filter back down to the exact requested pairs so the
            # caller sees the same set it would have before the WS1.5
            # rewrite.
            if allowed_pairs is not None and (row[0], row[1]) not in allowed_pairs:
                continue
            try:
                out.append(GraphEdge(
                    id=str(row[3]),
                    sourceUrn=_identity_str(row[0]),
                    targetUrn=_identity_str(row[1]),
                    edgeType=str(row[2]),
                    properties={},
                ))
            except Exception:
                continue
        return out

    async def get_nodes_batch(self, urns: List[str]) -> List[GraphNode]:
        """Bulk node fetch by URN — used by trace v2 to hydrate nodes after
        BFS AND by advanced search's batched ancestor hydration (W1.1c).

        Uses the longer ``FALKORDB_CHILDREN_QUERY_TIMEOUT_SECS`` (15s
        default) rather than the generic 5s read timeout because a
        single batch may carry hundreds of URNs from a large search
        page; the IN-list scan on a million-node graph is the same
        cost class as the children-fetch this timeout was tuned for.
        """
        if not urns:
            return []
        from ..config.resilience import FALKORDB_CHILDREN_QUERY_TIMEOUT_SECS

        # Per-label urn-index seeks via the warmed urn→label cache; the
        # unlabeled IN-list form survives only for the unresolved-label
        # residue bucket (this build has no label-less URN index — the
        # unlabeled anchor is a full node scan).
        #
        # childCount is COMPUTED here when containment types are configured
        # (2026-08-20): trace-shipped nodes used to rely on the denormalised
        # `childCount` property alone, which import paths don't always stamp
        # — a self-nesting Node⊃Node⊃Node estate then rendered its trace-
        # merged children CHEVRON-LESS (no expand affordance, deeper levels
        # unreachable). Browse computes the count live; the batch hydration
        # every trace path uses must agree with it.
        try:
            _ct_for_count = self._get_containment_edge_types() or []
        except Exception:
            _ct_for_count = []
        ctypes_for_count = [_sanitize_label(t) for t in _ct_for_count if t]
        ct_alt_count = "|".join(ctypes_for_count)
        seek = _ident_match(self._identity_property(), "n", "urns")
        stored = bool(ct_alt_count) and await self._stored_counts(_ct_for_count)

        async def _fetch(label: str, bucket: List[str]) -> list:
            anchor = f"(n:{label})" if label else "(n)"
            if stored:
                cy = f"MATCH {anchor} WHERE {seek} RETURN n, {_stored_count('n')} as childCount"
            elif ct_alt_count:
                cy = (
                    f"MATCH {anchor} WHERE {seek} "
                    f"OPTIONAL MATCH (n)-[:{ct_alt_count}]->(child) "
                    "RETURN n, count(DISTINCT child) as childCount"
                )
            else:
                cy = f"MATCH {anchor} WHERE {seek} RETURN n"
            try:
                res = await self._ro_query(
                    cy,
                    params={"urns": bucket},
                    timeout=FALKORDB_CHILDREN_QUERY_TIMEOUT_SECS,
                    op="nodes.batch",
                )
                return res.result_set or []
            except Exception as exc:
                logger.warning("get_nodes_batch bucket failed: %s", exc)
                return []

        try:
            rows_per_bucket = await asyncio.gather(*[
                _fetch(label, bucket)
                for label, bucket in await self._label_buckets(urns)
            ])
        except Exception as exc:
            logger.warning("get_nodes_batch failed: %s", exc)
            return []
        out: List[GraphNode] = []
        for rows in rows_per_bucket:
            for row in rows:
                child_count = None
                if ct_alt_count and isinstance(row, (list, tuple)) and len(row) >= 2:
                    node = self._extract_node_from_result([row[0]])
                    child_count = row[1]
                else:
                    node = self._extract_node_from_result(row)
                if not node:
                    continue
                if child_count is not None:
                    node.child_count = int(child_count)
                    if node.properties is not None:
                        node.properties['childCount'] = int(child_count)
                out.append(node)
        return out

    # Schema-level caches are persisted in Postgres by the stats service;
    # this in-memory Redis layer is just a short-term memoization for
    # repeated calls within a polling interval. Default 300s (5 min) —
    # matches the stats service poll interval. Set to 0 to disable.
    _SCHEMA_CACHE_TTL = int(os.getenv("FALKORDB_SCHEMA_CACHE_TTL", "300"))

    async def get_stats(self, bypass_cache: bool = False) -> Dict[str, Any]:
        """Node/edge counts + per-type breakdowns (two grouped scans).

        ``bypass_cache=True`` skips the Redis cache READ but still
        writes-through on success — for refresh paths (the insights
        counts poll) that must never persist pre-aged cached counts as
        fresh, while still priming the cache for other callers.
        """
        await self._ensure_connected()

        # Check Redis cache (best-effort; Postgres is the source of truth)
        cache_key = f"{self._cache_ns}:stats_cache"
        if self._SCHEMA_CACHE_TTL > 0 and not bypass_cache:
            try:
                cached = await self._redis.get(cache_key)
                if cached:
                    return json.loads(cached)
            except Exception:
                pass

        # Empty / never-created graphs raise "Invalid graph operation on
        # empty key" on GRAPH.RO_QUERY — a valid 0-node / 0-edge state, not
        # an outage. Tolerate it so discovery reports the asset as empty
        # rather than the whole provider as down.
        entity_type_counts: Dict[str, Any] = {}
        node_count = 0
        edge_type_counts: Dict[str, Any] = {}
        edge_count = 0
        #: Set when the graph KEY is not there. Its only job is to keep the
        #: property-name probe below from asking a graph that does not exist,
        #: which on a cluster costs a second empty-key verification for an
        #: answer already known.
        missing = False
        # The node/edge count scans are O(nodes)+O(edges) — on a million-edge
        # graph they exceed the 5s read default and the stats refresh fails
        # (then the asset shows stale). Give them a dedicated, generous
        # timeout so a cache-miss scan can complete and warm {graph}:stats_cache.
        _stats_q_timeout = float(os.getenv("FALKORDB_STATS_QUERY_TIMEOUT_SECS", "30"))
        try:
            # Optimize: Combine node counting with type aggregation
            type_res = await self._ro_query(
                "MATCH (n) RETURN labels(n)[0] AS lbl, count(*) AS c",
                timeout=_stats_q_timeout,
            )
            for row in (type_res.result_set or []):
                lbl = row[0] or "unknown"
                cnt = row[1]
                if is_derived_label(lbl):
                    # Platform-written bookkeeping (_AggMeta run stamp,
                    # _Projection scaffolding, _GVRollupMeta watermark) — not
                    # user entities. Skipped BEFORE node_count, exactly as
                    # get_schema_stats already does, so the two agree and the
                    # counts-parity check stops reporting an off-by-one on
                    # every aggregated graph. Leaving them in put a phantom
                    # type in profiling that toggles as rebuilds stamp and
                    # seeds wipe it, raising a severe "type is gone" finding
                    # each time.
                    continue
                entity_type_counts[lbl] = cnt
                node_count += cnt

            # Optimize: Combine edge counting with type aggregation
            edge_type_res = await self._ro_query(
                "MATCH ()-[r]->() RETURN type(r) AS t, count(*) AS c",
                timeout=_stats_q_timeout,
            )
            for row in (edge_type_res.result_set or []):
                t = row[0] or "UNKNOWN"
                cnt = row[1]
                edge_type_counts[t] = cnt
                edge_count += cnt
        except Exception as exc:
            if not await self._is_verified_missing_graph(exc):
                raise
            logger.info(
                "get_stats on %s: graph key does not exist yet (empty graph) "
                "— returning zero stats.", self._graph_name,
            )
            entity_type_counts, node_count = {}, 0
            edge_type_counts, edge_count = {}, 0
            # A graph key that is not there has no property names to count,
            # and asking anyway costs a SECOND cluster empty-key verification
            # for an answer already known.
            missing = True

        result = {
            "nodeCount": node_count,
            "edgeCount": edge_count,
            "entityTypeCounts": entity_type_counts,
            "edgeTypeCounts": edge_type_counts,
            "propertyKeyCount": (
                None if missing else await self.property_key_count()
            ),
        }

        if self._SCHEMA_CACHE_TTL > 0:
            try:
                await self._redis.setex(cache_key, self._SCHEMA_CACHE_TTL, json.dumps(result))
            except Exception:
                pass

        return result

    async def get_counts_fast(self) -> Optional[Dict[str, Any]]:
        """Same payload as :meth:`get_stats`, without scanning the graph.

        FalkorDB's ``reduce_count`` optimization answers ``count()`` over an
        unfiltered pattern from the label/relation matrix counters — the plan
        is ``Results / Project`` with no scan operator at all. Projecting
        ``labels(n)[0]`` or ``type(r)`` alongside the count is what loses it,
        which is exactly what ``get_stats`` does and why its two queries cost
        ~514ms on a 500k-node / 850k-edge graph where this costs ~1.3ms.

        So the per-type breakdown comes from the schema catalogue
        (``db.labels()`` / ``db.relationshipTypes()``, both O(#types)) plus one
        constant-time count each. **Never add a projection to these queries.**

        Cost is ``4 + labels + types`` round trips and is therefore constant in
        the SIZE of the graph but linear in the size of its SCHEMA — the exact
        inverse of ``get_stats``. On a small graph with a wide schema the two
        converge; the win is on the large graphs that forced the 900s poll
        interval in the first place.

        Returns ``None`` — not an error — when the counts cannot be trusted,
        so the caller falls back to :meth:`get_stats`. That happens when the
        label counts sum ABOVE the node total, which means multi-label nodes:
        per-label counting then double-counts relative to ``labels(n)[0]``
        semantics. Our own writers are single-label by construction
        (``MERGE (n:{label} {urn: …})``) but an external loader need not be.
        """
        await self._ensure_connected()

        async def _count(cypher: str) -> int:
            res = await self._ro_query_tolerant(cypher, op="probe.count")
            rows = res.result_set or []
            return int(rows[0][0] or 0) if rows and rows[0] else 0

        async def _catalogue(cypher: str) -> List[str]:
            res = await self._ro_query_tolerant(cypher, op="probe.catalogue")
            return [row[0] for row in (res.result_set or []) if row and row[0]]

        labels = await _catalogue(
            "CALL db.labels() YIELD label RETURN label"
        )
        rel_types = await _catalogue(
            "CALL db.relationshipTypes() YIELD relationshipType "
            "RETURN relationshipType"
        )
        node_count = await _count("MATCH (n) RETURN count(n)")
        edge_count = await _count("MATCH ()-[r]->() RETURN count(r)")

        # Zero-count buckets are DROPPED, not reported. The catalogue keeps
        # listing a label/type after its last row is deleted, where get_stats
        # simply returns no row for it — and a {"Ghost": 0} key hashes
        # differently from an absent one, so keeping it would read as drift on
        # the first probe of every graph that ever deleted a type.
        entity_type_counts: Dict[str, Any] = {}
        for label in labels:
            safe = str(label).replace("`", "")
            count = await _count(f"MATCH (n:`{safe}`) RETURN count(n)")
            if is_derived_label(label):
                # Same exclusion as get_stats — but here it MUST also come off
                # node_count (an unfiltered `MATCH (n)` total). The remainder
                # branch below attributes `node_count - label_sum` to
                # "unknown"; dropping the label alone would simply re-add these
                # nodes under that bucket, trading one phantom type for a worse
                # one that raises the identical finding when it moves. That is
                # why the count above is still issued for a label we discard —
                # it is a constant-time matrix read, and there are at most
                # three such labels.
                node_count -= count
                continue
            if count:
                entity_type_counts[label] = count

        edge_type_counts: Dict[str, Any] = {}
        for rel_type in rel_types:
            safe = str(rel_type).replace("`", "")
            count = await _count(f"MATCH ()-[r:`{safe}`]->() RETURN count(r)")
            if count:
                edge_type_counts[rel_type] = count

        label_sum = sum(entity_type_counts.values())
        if label_sum > node_count:
            logger.info(
                "get_counts_fast on %s: label counts sum to %d over %d nodes "
                "(multi-label graph) — deferring to the full scan",
                self._graph_name, label_sum, node_count,
            )
            return None
        if label_sum < node_count:
            # Unlabelled nodes: invisible to per-label counts, and get_stats
            # buckets them under `labels(n)[0] or "unknown"`. Deriving the
            # remainder reproduces that bucket exactly.
            entity_type_counts["unknown"] = node_count - label_sum

        # An edge carries exactly one type, so unlike nodes there is no honest
        # remainder to attribute. A disagreement means the catalogue is not
        # describing this graph; refuse rather than report a wrong shape.
        if sum(edge_type_counts.values()) != edge_count:
            logger.info(
                "get_counts_fast on %s: edge-type counts sum to %d over %d "
                "edges — deferring to the full scan",
                self._graph_name, sum(edge_type_counts.values()), edge_count,
            )
            return None

        result = {
            "nodeCount": node_count,
            "edgeCount": edge_count,
            "entityTypeCounts": entity_type_counts,
            "edgeTypeCounts": edge_type_counts,
            "propertyKeyCount": await self.property_key_count(),
        }
        # Same payload get_stats would have produced, so priming its cache
        # keeps the two from disagreeing for the TTL.
        await self.prime_stats_cache(result)
        return result

    async def count_entity_types(self) -> Optional[TypeCounts]:
        """How many entities carry each label, read live: one count a label,
        which FalkorDB answers from its label matrix without a scan (the rule
        of :meth:`get_counts_fast` holds: **never add a projection to the
        count**), all asked together. So it costs the schema's size, never the
        graph's. The projector's own labels, and labels no entity carries any
        more, are left out. An entity with two labels counts under each, as a
        type's pages list it under each."""
        await self._ensure_connected()
        res = await self._ro_query_tolerant(
            "CALL db.labels() YIELD label RETURN label", op="types.labels")
        labels = [row[0] for row in (res.result_set or [])
                  if row and row[0] and not is_derived_label(row[0])]

        async def count(label: str) -> int:
            safe = str(label).replace("`", "")
            rows = (await self._ro_query_tolerant(
                f"MATCH (n:`{safe}`) RETURN count(n)", op="types.count")).result_set or []
            return int(rows[0][0] or 0) if rows and rows[0] else 0

        counted = await asyncio.gather(*(count(label) for label in labels))
        return TypeCounts(counts={label: n for label, n in zip(labels, counted) if n})

    #: How long a property-name count is reused. The number only moves when a
    #: writer registers a name the graph has never held, which is rare once a
    #: source has loaded once — and every reader of THIS is a statistic, not a
    #: decision. The budget and the rebuild pre-flight take their own fresh
    #: readings precisely because they decide something.
    _PROPERTY_KEY_COUNT_TTL_S = 60.0

    async def property_key_count(self) -> Optional[int]:
        """How many distinct property NAMES this graph has registered, or
        ``None`` when the store would not say.

        FalkorDB numbers property names with a 16-bit id per graph and never
        frees one, so this is a RATCHET: it only goes up, and a graph that
        reaches ``_ATTRIBUTE_NAME_LIMIT`` can only be recreated. Collecting
        it as a statistic is what turns that from a surprise into a trend —
        one production graph reached the ceiling with nothing anywhere having
        recorded it climbing.

        Counted in the ENGINE rather than enumerated here. The native budget's
        ``_registered_property_names`` needs every name and pays for them; a
        statistic needs only the number, and on a graph near the ceiling that
        is one row against 65,534 strings per poll. It is also what keeps this
        inside the cluster query ceiling that now bounds every read.

        Never raises. A probe that fails leaves the figure UNKNOWN, which is
        what the column then stores: null is not zero, and a graph nobody
        could measure must never read as a graph carrying no properties.
        """
        now = time.monotonic()
        cached = getattr(self, "_property_key_count_cache", None)
        if (
            cached is not None
            and now - cached[0] < self._PROPERTY_KEY_COUNT_TTL_S
        ):
            return cached[1]
        try:
            res = await self._ro_query_tolerant(
                "CALL db.propertyKeys() YIELD propertyKey "
                "RETURN count(propertyKey)",
                op="probe.property_keys",
            )
        except Exception as exc:                          # noqa: BLE001 — a statistic
            logger.debug(
                "property_key_count on %s: %s", self._graph_name, exc,
            )
            return None
        rows = getattr(res, "result_set", None) or []
        # A graph key that does not exist yields an empty result, and that is
        # not a count of zero — there is no graph to have properties.
        if not rows or not rows[0] or rows[0][0] is None:
            return None
        count = int(rows[0][0])
        self._property_key_count_cache = (now, count)
        return count

    async def prime_stats_cache(self, stats: Dict[str, Any]) -> None:
        """Write-through prime of the ``{graph}:stats_cache`` Redis key.

        Called by the insights collector after a poll derives fresh
        counts (from ``get_schema_stats``), so subsequent ``get_stats``
        callers — per-asset discovery, web-tier data-source stats —
        serve poll-fresh values instead of re-scanning. Best-effort.
        """
        if self._SCHEMA_CACHE_TTL <= 0:
            return
        await self._ensure_connected()
        try:
            await self._redis.setex(
                f"{self._cache_ns}:stats_cache",
                self._SCHEMA_CACHE_TTL,
                json.dumps(stats),
            )
        except Exception:
            pass

    async def get_schema_stats(
        self, *, budget_s: Optional[float] = None, bypass_cache: bool = False,
    ) -> GraphSchemaStats:
        """Label/type/tag breakdowns for the whole graph — THREE full scans.

        ``budget_s`` is the caller's own wall clock, and it is a DEADLINE
        shared by all three scans, not a per-query allowance. Without it each
        scan carried the full ``FALKORDB_STATS_QUERY_TIMEOUT_SECS`` (30s) while
        every caller waited only ``SCHEDULER_DRIFT_CHECK_TIMEOUT`` (5s): past
        five seconds the caller walked away and the node kept burning a query
        thread for up to ninety seconds more, on a graph nobody was reading the
        answer for. FalkorDB serves from a small fixed thread count, so enough
        abandoned scans and the node answers nothing at all.

        Cached in Redis for the same TTL as the other schema reads. ``get_stats``
        has had this cache since the scans were measured at "O(nodes)+O(edges)";
        this method makes the same three scans and had none, while being the one
        the 60-second drift sweep calls for every source.
        """
        await self._ensure_connected()

        cache_key = f"{self._cache_ns}:schema_stats_cache"
        if self._SCHEMA_CACHE_TTL > 0 and not bypass_cache:
            try:
                cached = await self._redis.get(cache_key)
                if cached:
                    return GraphSchemaStats(**json.loads(cached))
            except Exception:
                pass

        entity_stats = []
        total_nodes = 0
        edge_stats = []
        total_edges = 0
        # Empty / never-created graph → valid empty schema, not an outage.
        _env_stats_timeout = float(os.getenv("FALKORDB_STATS_QUERY_TIMEOUT_SECS", "30"))
        _deadline = (
            time.monotonic() + budget_s if budget_s is not None else None
        )

        def _stats_budget() -> float:
            """What is left of the caller's wall clock, never more than the
            env ceiling. No caller deadline ⇒ the env ceiling, as before."""
            if _deadline is None:
                return _env_stats_timeout
            return max(0.1, min(_env_stats_timeout, _deadline - time.monotonic()))

        _stats_q_timeout = _stats_budget()
        try:
            # Single query: counts + samples per label using collect() with slicing
            type_res = await self._ro_query(
                "MATCH (n) "
                "WITH labels(n)[0] AS lbl, n.displayName AS name "
                "WITH lbl, count(*) AS c, collect(name)[0..3] AS samples "
                "RETURN lbl, c, samples",
                timeout=_stats_q_timeout,
            )
            for row in (type_res.result_set or []):
                lbl = row[0] or "unknown"
                if is_derived_label(lbl):
                    # Platform-written bookkeeping — not user entity types;
                    # surfacing them puts phantom types in the ontology
                    # wizard. Matched against the shared list rather than a
                    # bare "_" prefix: these are OUR writes with known
                    # spellings, while a customer's own `_`-prefixed label is
                    # their data and must keep showing up as theirs.
                    continue
                cnt = row[1]
                samples = [s for s in (row[2] or []) if s]
                total_nodes += cnt
                entity_stats.append(EntityTypeSummary(id=lbl, name=lbl, count=cnt, sampleNames=samples))

            edge_type_res = await self._ro_query(
                "MATCH ()-[r]->() RETURN type(r) AS t, count(*) AS c",
                timeout=_stats_budget(),
            )
            for row in (edge_type_res.result_set or []):
                t = row[0] or "UNKNOWN"
                cnt = row[1]
                edge_stats.append(EdgeTypeSummary(id=t, name=t, count=cnt))
                total_edges += cnt
        except Exception as exc:
            if not await self._is_verified_missing_graph(exc):
                raise
            logger.info(
                "get_schema_stats on %s: graph key does not exist yet "
                "(empty graph) — returning empty schema.", self._graph_name,
            )
            return GraphSchemaStats(
                totalNodes=0, totalEdges=0,
                entityTypeStats=[], edgeTypeStats=[], tagStats=[],
            )

        # Tag stats — a full node scan like the two above; give it the
        # same generous stats budget (it previously ran on the default
        # connection timeout and was the silent killer on large graphs).
        try:
            # Grouped by the stored text (a JSON list, which Cypher can't
            # split) and returned as ONE row: the server cuts a reply at its
            # row cap (RESULTSET_SIZE) without a word, and a row a tagged
            # entity was cut at 10,000 on the stock image.
            tag_res = await self._ro_query(
                "MATCH (n) WHERE n.tags IS NOT NULL AND n.tags <> '[]' "
                "WITH n.tags AS t, count(*) AS c RETURN collect([t, c])",
                timeout=_stats_budget(),
            )
            tag_rows = tag_res.result_set or []
            tag_groups = (tag_rows[0][0] or []) if tag_rows and tag_rows[0] else []
            tag_counts: Dict[str, int] = {}
            tag_types: Dict[str, Set[str]] = {}
            for tags_raw, held in tag_groups:
                try:
                    tags = json.loads(tags_raw) if isinstance(tags_raw, str) else (tags_raw or [])
                except Exception:
                    continue
                for tag in tags:
                    tag_counts[tag] = tag_counts.get(tag, 0) + int(held)
                    if tag not in tag_types:
                        tag_types[tag] = set()
                    tag_types[tag].add("entity")
            tag_stats = [TagSummary(tag=t, count=c, entityTypes=list(tag_types.get(t, {"entity"}))) for t, c in tag_counts.items()]
        except Exception as e:
            logger.warning(f"Failed to fetch tag stats: {e}")
            tag_stats = []

        stats = GraphSchemaStats(
            totalNodes=total_nodes,
            totalEdges=total_edges,
            entityTypeStats=entity_stats,
            edgeTypeStats=edge_stats,
            tagStats=tag_stats,
        )
        if self._SCHEMA_CACHE_TTL > 0:
            try:
                await self._redis.setex(
                    cache_key, self._SCHEMA_CACHE_TTL,
                    json.dumps(stats.model_dump(by_alias=True)),
                )
            except Exception:
                pass
        return stats

    async def get_ontology_metadata(self) -> OntologyMetadata:
        """
        Build ontology metadata including containment and lineage roles.
        Optimized to use Cypher aggregations instead of full scans.
        Cached in Redis with 60s TTL — ontology rarely changes.
        """
        await self._ensure_connected()

        cache_key = f"{self._cache_ns}:ontology_cache"
        if self._SCHEMA_CACHE_TTL > 0:
            try:
                cached = await self._redis.get(cache_key)
                if cached:
                    cached_meta = OntologyMetadata(**json.loads(cached))
                    # Keep the sync case-fold floor (_alias_rel_types) warm even
                    # on a cache hit: the metadata's edge-type keys ARE the
                    # observed physical spellings, so trace/top-level resolve
                    # declared→physical correctly without re-probing the graph.
                    self._observed_rel_types = set(cached_meta.edge_type_metadata or {})
                    return cached_meta
            except Exception:
                pass

        # Introspection must NOT depend on containment having been injected.
        # ``_resolve_ontology`` calls this method BEFORE ``_inject_resolved`` on a
        # fresh provider, and ``_get_containment_edge_types`` raises when the set
        # isn't configured yet. Letting that raise here aborts the whole
        # introspection (observed vocabulary discovery below), which leaves the
        # per-source case-alias map empty on the FIRST resolve — so declared
        # UPPER_SNAKE types get injected verbatim into case-sensitive Cypher and
        # match nothing (a flat hierarchy on a freshly-onboarded data source).
        # Containment here is only a classification hint for the observed types;
        # treat "not configured yet" as empty and let the rest run.
        try:
            containment = list(self._get_containment_edge_types())
        except ProviderConfigurationError:
            containment = []
        containment_upper = {t.upper() for t in containment}
        
        # 1. Determine Lineage Types
        # db.relationshipTypes() reads the graph schema catalog — O(#types),
        # no edge scan. The DISTINCT type(r) scan (O(#edges): ~1s per million
        # edges, and this runs on every ontology-cache miss) remains only as
        # a fallback for engines without the procedure. The catalog can list
        # types whose last edge was deleted — harmless here: downstream
        # classification treats the list as "observed vocabulary" and a
        # stale entry simply classifies an absent type.
        all_types: List[str] = []
        try:
            type_res = await self._ro_query_tolerant(
                "CALL db.relationshipTypes() YIELD relationshipType "
                "RETURN relationshipType",
                op="ontology.reltypes",
            )
            all_types = [row[0] for row in (type_res.result_set or []) if row and row[0]]
        except Exception as exc:
            logger.debug("db.relationshipTypes() unavailable (%s) — falling back to edge scan", exc)
        if not all_types:
            type_res = await self._ro_query_tolerant(
                "MATCH ()-[r]->() RETURN DISTINCT type(r)", op="ontology.edge_scan",
            )
            all_types = [row[0] for row in (type_res.result_set or [])]

        # Feed the sync case-fold floor (_alias_rel_types) the observed
        # vocabulary discovered here (catalog ∪ edge-scan fallback), so every
        # read-path consumer resolves declared→physical case variants without
        # depending on the injected per-source alias map being non-empty.
        self._observed_rel_types = {str(t) for t in all_types if t}

        # Use ontology-resolved edge metadata if available, otherwise fall back to heuristics
        resolved_meta = getattr(self, "_resolved_edge_metadata", None)
        resolved_lineage = getattr(self, "_resolved_lineage_types", None)

        if resolved_meta is not None and resolved_lineage is not None:
            # Ontology-driven classification
            lineage_types = [t for t in all_types if t.upper() in resolved_lineage]
        else:
            # Heuristic fallback (pre-ontology or no ontology)
            config_lineage = os.getenv("LINEAGE_EDGE_TYPES", "").strip()
            if config_lineage:
                lineage_types = [t.strip() for t in config_lineage.split(",") if t.strip()]
            else:
                config_metadata = os.getenv("METADATA_EDGE_TYPES", "").strip()
                metadata_types = {t.strip().upper() for t in config_metadata.split(",") if t.strip()} if config_metadata else set()
                lineage_types = []
                for t in all_types:
                    if t.upper() not in containment_upper and t.upper() not in metadata_types and t.upper() != "AGGREGATED":
                        lineage_types.append(t)

        lineage_upper = {t.upper() for t in lineage_types}

        # 2. Build Edge Metadata
        edge_type_metadata: Dict[str, EdgeTypeMetadata] = {}
        for et in all_types:
            et_upper = et.upper()
            is_containment = et_upper in containment_upper
            is_lineage = et_upper in lineage_upper

            # Prefer resolved ontology metadata for direction/category
            if resolved_meta and et_upper in resolved_meta:
                meta = resolved_meta[et_upper]
                direction = meta.get("direction", "bidirectional") if isinstance(meta, dict) else getattr(meta, "direction", "bidirectional")
                category = meta.get("category", "association") if isinstance(meta, dict) else getattr(meta, "category", "association")
            elif is_containment:
                category = "structural"
                direction = "parent-to-child"
            elif is_lineage:
                category = "flow"
                direction = "source-to-target"
            else:
                category = "association"
                direction = "bidirectional"

            edge_type_metadata[et] = EdgeTypeMetadata(
                isContainment=is_containment,
                isLineage=is_lineage,
                direction=direction,
                category=category,
                description=f"{category} relationship: {et}",
            )

        # 3. Build Entity Hierarchy
        # Query containment relationships directly
        hierarchy_cypher = (
            "MATCH (p)-[r]->(c) "
            "WHERE type(r) IN $containment "
            "RETURN DISTINCT labels(p)[0], labels(c)[0], type(r)"
        )
        hierarchy_res = await self._ro_query_tolerant(
            hierarchy_cypher,
            params={"containment": containment}
        )
        
        entity_type_hierarchy: Dict[str, EntityTypeHierarchy] = {}
        found_parent_types = set()
        found_child_types = set()
        
        for row in (hierarchy_res.result_set or []):
            p_type, c_type, r_type = row[0], row[1], row[2]
            if not p_type or not c_type: continue
            
            # Normalize for direction
            meta = edge_type_metadata.get(r_type)
            if meta and meta.direction == "child-to-parent":
                parent_t, child_t = c_type, p_type
            else:
                parent_t, child_t = p_type, c_type
                
            if parent_t not in entity_type_hierarchy:
                entity_type_hierarchy[parent_t] = EntityTypeHierarchy(canContain=[], canBeContainedBy=[])
            if child_t not in entity_type_hierarchy:
                entity_type_hierarchy[child_t] = EntityTypeHierarchy(canContain=[], canBeContainedBy=[])
                
            if child_t not in entity_type_hierarchy[parent_t].can_contain:
                entity_type_hierarchy[parent_t].can_contain.append(child_t)
            if parent_t not in entity_type_hierarchy[child_t].can_be_contained_by:
                entity_type_hierarchy[child_t].can_be_contained_by.append(parent_t)
                
            found_parent_types.add(parent_t)
            found_child_types.add(child_t)

        root_entity_types = list(found_parent_types - found_child_types)

        result = OntologyMetadata(
            containmentEdgeTypes=containment,
            lineageEdgeTypes=lineage_types,
            edgeTypeMetadata=edge_type_metadata,
            entityTypeHierarchy=entity_type_hierarchy,
            rootEntityTypes=root_entity_types,
        )

        if self._SCHEMA_CACHE_TTL > 0:
            try:
                await self._redis.setex(cache_key, self._SCHEMA_CACHE_TTL, result.model_dump_json())
            except Exception:
                pass

        return result

    async def get_node_degrees(
        self, urns: List[str], edge_types: Optional[List[str]] = None,
        *, include_rollups: bool = False,
    ) -> Dict[str, Dict[str, int]]:
        """TOTAL lineage degree (in/out) per URN over the FULL graph.

        The canvas subtracts its loaded (internal) degree from these
        totals to derive how much lineage lies OUTSIDE the current
        view's scope — the "no lineage" vs "lineage outside this view"
        distinction for curated subset views. Per-node adjacency
        aggregates (never a set-membership XOR over all edges), with
        label-bucketed URN seeks so no bucket falls back to a full node
        scan.

        Semantics: a URN ABSENT from the result is UNKNOWN (its bucket's
        query failed) — callers must not treat absence as zero. URNs in
        a successfully-queried bucket that simply have no edges are
        explicitly zero-filled. A failed roll-up probe leaves only its
        flag absent: the raw counts were answered.

        ``include_rollups`` adds ``rollupIn`` / ``rollupOut``: 1 when the
        node has a roll-up cell (:AGGREGATED, on the projection graph) in
        that direction, else 0. That is how a collapsed container whose
        lineage all sits below it shows it has some; the raw count reads the
        source graph, which in dedicated mode holds no cells. Presence only:
        a count of cells is not a count of flows, and an anchor's cells run
        to thousands.
        """
        out: Dict[str, Dict[str, int]] = {}
        if not urns:
            return out
        await self._ensure_connected()
        # In the graph's own spelling, as get_edges asks: types match
        # case-sensitively, and a miss counts zero for every card.
        types = [t for t in self._alias_rel_types([t for t in (edge_types or []) if t]) if t]
        rel_alt = "|".join(_sanitize_label(t) for t in types)
        rel_frag = f":{rel_alt}" if rel_alt else ""
        zero = {"in": 0, "out": 0, **({"rollupIn": 0, "rollupOut": 0} if include_rollups else {})}
        ident = self._identity_property()
        for label, bucket_urns in await self._label_buckets(urns):
            lbl_frag = f":{label}" if label else ""
            bucket_ok = True
            lost: List[str] = []
            counts: Dict[str, Dict[str, int]] = {}
            # The raw counts read the source graph, under the source's
            # identity; the roll-up seeks below read cells, which are only
            # ever attached by ``urn``.
            count = (f"WHERE {_ident_match(ident, 'n', 'urns')} "
                     f"RETURN {_ident_of(ident, 'n')} AS urn, count(r) AS c")
            asks = [
                ("out", self._ro_query, f"MATCH (n{lbl_frag})-[r{rel_frag}]->() {count}"),
                ("in", self._ro_query, f"MATCH (n{lbl_frag})<-[r{rel_frag}]-() {count}"),
            ]
            if include_rollups:
                # A pattern predicate stops at the first cell (a Semi Apply).
                seek = f"MATCH (n{lbl_frag}) WHERE n.urn IN $urns AND"
                asks += [
                    ("rollupOut", self._proj_ro_query,
                     f"{seek} (n)-[:AGGREGATED]->() RETURN n.urn AS urn, 1 AS c"),
                    ("rollupIn", self._proj_ro_query,
                     f"{seek} (n)<-[:AGGREGATED]-() RETURN n.urn AS urn, 1 AS c"),
                ]
            for direction, run, cypher in asks:
                try:
                    result = await run(
                        cypher, params={"urns": bucket_urns}, timeout=2.0,
                        op="node_degrees",
                    )
                except Exception as exc:
                    # A shed is flow control, not "unknown": the client is
                    # told when to ask again (429 + Retry-After).
                    if _is_load_shed(exc):
                        raise
                    logger.warning(
                        "get_node_degrees %s failed (%d urns, label=%r): %s",
                        direction, len(bucket_urns), label, exc,
                    )
                    if direction.startswith("rollup"):
                        lost.append(direction)
                        continue
                    bucket_ok = False
                    break
                for row in (result.result_set or []):
                    counts.setdefault(str(row[0]), dict(zero))[direction] = int(row[1] or 0)
            if not bucket_ok:
                continue  # absent = unknown, never zero
            for urn in bucket_urns:
                out[urn] = counts.get(urn, dict(zero))
                for direction in lost:
                    out[urn].pop(direction, None)
        return out

    #: URNs per label-qualified seek in ``resolve_identities``.
    _RESOLVE_IDENTITIES_CHUNK = 5000
    #: Seeks in flight at once. A view from another environment can name tens of thousands of
    #: entities that aren't here, each sought under every label: one at a time, 30,000 of them
    #: across 30 labels took 2.4 s; four at a time with the larger chunk, 0.54 s.
    _RESOLVE_IDENTITIES_CONCURRENCY = 4

    async def _cached_urn_labels(self, urns: List[str]) -> Dict[str, str]:
        """The urn→label cache's entries for ``urns`` (sanitized labels), and nothing else: no
        bootstrap on a miss. Empty when the cache can't be read."""
        if self._redis is None:
            return {}
        try:
            pipe = self._redis.pipeline(transaction=False)
            for urn in urns:
                pipe.hget(self._urn_label_key(), urn)
            raws = await pipe.execute()
        except Exception as exc:  # noqa: BLE001 — every URN then goes through the full seek
            logger.debug("resolve_identities: urn→label cache unreadable: %s", exc)
            return {}
        return {
            urn: _sanitize_label(raw.decode("utf-8") if isinstance(raw, bytes) else str(raw))
            for urn, raw in zip(urns, raws) if raw is not None
        }

    async def _identity_seek(self, label: str, urns: List[str]) -> Dict[str, Dict[str, Any]]:
        """One label-qualified index seek: the found subset of ``urns`` with its identity.
        Raises on failure; the caller decides what a failure means."""
        ident = self._identity_property()
        cypher = (
            f"MATCH (n:{label}) WHERE {_ident_match(ident, 'n', 'urns')} "
            f"RETURN {_ident_of(ident, 'n')}, labels(n)[0], coalesce(n.displayName, n.name, n.title, n.label), "
            "n.qualifiedName"
        )
        result = await self._ro_query(cypher, params={"urns": urns}, timeout=10.0,
                                      op="resolve_identities")
        found: Dict[str, Dict[str, Any]] = {}
        for row in (result.result_set or []):
            urn = _identity_str(row[0]) if row else None
            if not urn:
                continue
            found[urn] = {
                "type": str(row[1]) if row[1] is not None else "unknown",
                "name": str(row[2]) if row[2] is not None else urn,
                "qualifiedName": str(row[3]) if row[3] is not None else None,
            }
        return found

    async def resolve_identities(self, urns: List[str]) -> Dict[str, Optional[Dict[str, Any]]]:
        """Which of ``urns`` exist, and as what. See the interface for the three states.

        Overridden because ``get_nodes`` logs and swallows a failed label query, so the default
        would report a failure as "missing". Two passes, both label-qualified index seeks (this
        build has no label-less URN index, so an unlabeled ``IN`` would be a full scan):

        1. Seek each URN under the label the urn→label cache holds for it. That finds nearly
           everything in one query per label per chunk.
        2. Seek whatever pass 1 didn't find under EVERY label in the graph. The cache is not
           proof of absence: its entries can be stale (a re-typed node lives under a new label)
           or missing. A URN is reported absent only when every label's seek succeeded and
           none held it; a URN whose seek failed and wasn't found elsewhere stays unknown.

        Pass 1 reads the cache alone, not ``_label_buckets``: on a miss that one bootstraps by
        seeking every label itself, so a URN that isn't here was sought under every label twice.
        Seeks run a few at a time (``_RESOLVE_IDENTITIES_CONCURRENCY``).
        """
        wanted = list(dict.fromkeys(u for u in urns if isinstance(u, str) and u))
        out: Dict[str, Optional[Dict[str, Any]]] = {}
        if not wanted:
            return out
        await self._ensure_connected()
        size = self._RESOLVE_IDENTITIES_CHUNK
        slots = asyncio.Semaphore(self._RESOLVE_IDENTITIES_CONCURRENCY)

        async def seek(label: str, chunk: List[str]) -> Dict[str, Dict[str, Any]]:
            async with slots:
                return await self._identity_seek(label, chunk)

        cached = await self._cached_urn_labels(wanted)
        buckets: Dict[str, List[str]] = {}
        pending: List[str] = []
        for urn in wanted:
            if cached.get(urn):
                buckets.setdefault(cached[urn], []).append(urn)
            else:
                pending.append(urn)
        chunks = [(label, bucket[start:start + size]) for label, bucket in sorted(buckets.items())
                  for start in range(0, len(bucket), size)]
        results = await asyncio.gather(*(seek(label, chunk) for label, chunk in chunks),
                                       return_exceptions=True)
        for (label, chunk), found in zip(chunks, results):
            if isinstance(found, BaseException):
                logger.warning("resolve_identities seek failed (%d urns, label=%r): %s",
                               len(chunk), label, found)
                pending.extend(chunk)
                continue
            out.update(found)
            pending.extend(u for u in chunk if u not in found)

        if not pending:
            return out
        try:
            res = await self._ro_query("CALL db.labels() YIELD label RETURN label", timeout=5.0,
                                       op="resolve_identities")
            labels = [_sanitize_label(str(r[0])) for r in (res.result_set or [])
                      if r and r[0] and not str(r[0]).startswith("_")]
        except Exception as exc:
            logger.warning("resolve_identities: label enumeration failed: %s", exc)
            return out  # every pending URN stays unknown
        failed: set = set()
        remaining = pending
        # Labels in waves as wide as the seeks allowed at once: what one wave finds isn't sought
        # again under the labels after it.
        wave_size = self._RESOLVE_IDENTITIES_CONCURRENCY
        for first in range(0, len(labels), wave_size):
            if not remaining:
                break
            chunks = [(label, remaining[start:start + size]) for label in labels[first:first + wave_size]
                      for start in range(0, len(remaining), size)]
            results = await asyncio.gather(*(seek(label, chunk) for label, chunk in chunks),
                                           return_exceptions=True)
            for (label, chunk), found in zip(chunks, results):
                if isinstance(found, BaseException):
                    logger.warning("resolve_identities confirm seek failed (%d urns, label=%r): %s",
                                   len(chunk), label, found)
                    failed.update(chunk)
                    continue
                out.update(found)
            remaining = [u for u in remaining if u not in out]
        for urn in remaining:
            if urn not in failed:
                out[urn] = None
        return out

    async def get_distinct_values(self, property_name: str) -> List[Any]:
        await self._ensure_connected()
        if property_name in ("entityType", "entitytype"):
            res = await self._ro_query("MATCH (n) RETURN DISTINCT labels(n)[0] AS lbl")
            return [row[0] for row in (res.result_set or []) if row[0]]
        if property_name == "tags":
            res = await self._ro_query("MATCH (n) RETURN n.tags")
            seen = set()
            for row in (res.result_set or []):
                raw = row[0]
                try:
                    tags = json.loads(raw) if isinstance(raw, str) else (raw or [])
                    for t in tags:
                        seen.add(t)
                except Exception:
                    pass
            return list(seen)
        safe_prop = "".join(c for c in property_name if c.isalnum() or c == "_") or "urn"
        try:
            res = await self._ro_query(
                f"MATCH (n) WHERE n.{safe_prop} IS NOT NULL RETURN DISTINCT n.{safe_prop} AS v LIMIT 100"
            )
            return [row[0] for row in (res.result_set or [])]
        except Exception:
            return []

    async def get_ancestors(self, urn: str, limit: int = 100, offset: int = 0) -> List[GraphNode]:
        """Get ancestors using pre-computed Redis chain (2 calls: 1 Redis + 1 Cypher)."""
        await self._ensure_connected()
        chain = await self._get_ancestor_chain(urn)
        chain = chain[offset : offset + limit]
        if not chain:
            return []
        nodes = await self.get_nodes(NodeQuery(urns=chain, limit=len(chain), include_child_count=False))
        # Preserve containment order (parent → grandparent → ...)
        urn_to_node = {n.urn: n for n in nodes}
        return [urn_to_node[u] for u in chain if u in urn_to_node]

    async def get_ancestor_chains(self, urns: List[str]) -> Dict[str, List[str]]:
        """Many chains in one pass: one pipelined read of the precomputed
        chain cache, one bulk Cypher for whatever missed it (see
        ``_compute_and_store_ancestors_bulk``). Urns only — no node fetch."""
        await self._ensure_connected()
        return await self._compute_and_store_ancestors_bulk(list(dict.fromkeys(urns)))

    async def get_descendants(
        self,
        urn: str,
        depth: int = 5,
        entity_types: Optional[List[str]] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> List[GraphNode]:
        """Single Cypher query to fetch descendants instead of per-node BFS."""
        await self._ensure_connected()
        containment = list(self._get_containment_edge_types())
        if not containment:
            # No containment types — flat graph, no descendants
            return []
        containment_cypher = "|".join([_sanitize_label(t) for t in containment])

        conditions = [_ident_match(self._identity_property(), "root", "urn", "=")]
        params: Dict[str, Any] = {"urn": urn, "skip": offset, "lim": limit}

        if entity_types:
            types = [t.value if hasattr(t, "value") else str(t) for t in entity_types]
            params["entityTypes"] = types
            conditions.append("labels(desc)[0] IN $entityTypes")

        where = " AND ".join(conditions)
        # Label-qualified through the urn->label cache: an index seek, where
        # the bare ``(root)`` scanned every node.
        root_label = await self._get_cached_label(urn)
        root = f"(root:{_sanitize_label(root_label)})" if root_label else "(root)"
        cypher = (
            f"MATCH {root}-[:{containment_cypher}*1..{depth}]->(desc) "
            f"WHERE {where} "
            f"RETURN DISTINCT desc "
            f"SKIP $skip LIMIT $lim"
        )

        result = await self._ro_query(cypher, params=params)
        nodes = []
        for row in (result.result_set or []):
            n = self._extract_node_from_result(row)
            if n:
                nodes.append(n)
        return nodes

    async def get_nodes_by_tag(self, tag: str, limit: int = 100, offset: int = 0) -> List[GraphNode]:
        await self._ensure_connected()
        tag_pattern = json.dumps(tag)
        result = await self._ro_query(
            "MATCH (n) WHERE n.tags IS NOT NULL AND n.tags CONTAINS $tag RETURN n SKIP $skip LIMIT $limit",
            params={"tag": tag_pattern, "skip": offset, "limit": limit},
        )
        nodes = []
        for row in (result.result_set or []):
            n = self._extract_node_from_result(row)
            if n and tag in (n.tags or []):
                nodes.append(n)
        return nodes

    async def get_nodes_by_layer(
        self, layer_id: str, limit: int = 100, offset: int = 0,
        sort_direction: str = "asc", cursor: Optional[str] = None,
    ) -> List[GraphNode]:
        """Nodes with `layerAssignment = layer_id`, ordered by (displayName, urn)
        in `sort_direction`, with keyset-cursor pagination (offset fallback).

        Label-anchored UNION over the indexed label set (same pattern as
        `get_top_level_or_orphan_nodes`) so the label-scoped `layerAssignment`
        index serves the filter — a bare `MATCH (n)` cannot use label-scoped
        indexes and full-scans. Falls back to the bare match when no ontology
        vocabulary has been applied (pre-ontology graphs); a case-drifted
        physical label outside the vocabulary is, by construction, not in the
        union (mirrors the top-level path's coverage tradeoff).
        """
        await self._ensure_connected()
        sort_direction = _validate_sort_direction(sort_direction)
        from backend.app.providers.index_policy import indexed_labels

        params: Dict[str, Any] = {"lid": layer_id, "limit": int(limit)}
        cmp = "<" if sort_direction == "desc" else ">"
        dir_kw = "DESC" if sort_direction == "desc" else "ASC"

        filters = ["n.layerAssignment = $lid"]
        n_of = _ident_of(self._identity_property(), "n")
        skip_clause = ""
        after = ""
        if cursor:
            cursor_name, cursor_urn = _decode_keyset_cursor(str(cursor), sort_direction)
            params["cursorName"] = cursor_name
            # On the name and identity taken as values, as the top level's cursor: FalkorDB 4.18
            # answers a string range from the name's range index wrongly.
            after = f" WITH n, n.displayName AS name, {n_of} AS u WHERE "
            if cursor_urn:
                params["cursorUrn"] = cursor_urn
                after += f"(name {cmp} $cursorName OR (name = $cursorName AND u {cmp} $cursorUrn))"
            else:
                after += f"name {cmp} $cursorName"  # legacy cursor
        else:
            params["skip"] = int(offset)
            skip_clause = " SKIP $skip"

        where = " WHERE " + " AND ".join(filters)
        order = f" ORDER BY n.displayName {dir_kw}, {n_of} {dir_kw}"

        vocabulary = getattr(self, "_indexed_entity_type_ids", None)
        if vocabulary:
            branches = " UNION ".join(
                f"MATCH (n:{_sanitize_label(label)}){where}{after} RETURN n"
                for label in indexed_labels(vocabulary)
            )
            cypher = "CALL { " + branches + " }" + f" WITH n{order}{skip_clause} LIMIT $limit RETURN n"
        else:
            cypher = f"MATCH (n){where}{after} WITH n{order}{skip_clause} LIMIT $limit RETURN n"

        result = await self._ro_query(cypher, params=params, op="nodes.byLayer")
        nodes: List[GraphNode] = []
        for row in (result.result_set or []):
            n = self._extract_node_from_result(row[0] if isinstance(row, (list, tuple)) else row)
            if n:
                nodes.append(n)
        # Defensive re-sort (same rationale as the other keyset readers).
        return _keyset_sort(nodes, sort_direction)

    # TTL for the observed-casing maps below. Long enough to amortize the
    # vocabulary probe across a bulk load's many calls; short enough that
    # an out-of-band writer's new spelling is picked up quickly.
    _TYPE_CASING_TTL_S = 60.0

    _PROPERTY_NAMES_TTL_S = 60.0

    async def _registered_property_names(self, *, fresh: bool = True) -> Set[str]:
        """Every attribute name the graph has registered — what the native
        property budget counts against (``_admit_native_keys``). ``CALL
        db.propertyKeys()`` enumerates the attribute map: exact, one round
        trip, and read on the WRITE node so a name the previous batch
        registered is already in it (a replica can lag a batch behind, and
        a key one batch admits and the next demotes is the split state the
        budget exists to prevent). The graph is the only counter — a copy
        kept anywhere else drifts on every recreate. A bulk write reads it
        fresh; ``create_node`` may reuse a reading for a short while, adding
        the names it admits."""
        now = time.monotonic()
        cached = getattr(self, "_property_names_cache", None)
        if (
            not fresh and cached is not None
            and now - cached[0] < self._PROPERTY_NAMES_TTL_S
        ):
            return cached[1]
        res = await self._query(
            "CALL db.propertyKeys() YIELD propertyKey RETURN propertyKey",
        )
        names = {
            str(row[0]) for row in (res.result_set or []) if row and row[0] is not None
        }
        self._property_names_cache = (now, names)
        return names

    async def _reserve_platform_property_names(self, registered: Set[str]) -> None:
        """Stake the platform's own property names before this instance's
        next data write — see :func:`reserve_platform_property_names`.

        Not latched. ``registered`` is the graph's own registered-name set
        (the cached reading is authoritative enough — this only ever adds
        names), so the reserve no-ops once the graph holds them and happens
        again by itself after a drop, a re-create out of band, or a
        transient failure here. The names staked are folded into the caller's
        set, which is the cache object, so the next call sees them."""
        registered.update(await reserve_platform_property_names(
            lambda cypher, params: self._query(cypher, params=params),
            self._graph_name, registered,
        ))

    def _native_property_budget(self) -> int:
        """This graph's budget: the PROVIDER's ``nativePropertyBudget``, else
        the fleet env.

        Provider-level and not per data source, deliberately. Every name the
        budget admits is permanent, so a budget set too low leaves that
        graph's keys unsearchable for good — which makes it a graph-store
        capacity decision, at the privilege level that owns the store. The
        merge in ``ProviderManager._merge_extra_config`` drops a data
        source's attempt to set it, the way it drops ``cacheConnection``."""
        cached = getattr(self, "_native_budget_cached", None)
        if cached is not None:
            return cached
        raw = (self._extra_config or {}).get("nativePropertyBudget")
        if raw is None:
            budget = _native_property_budget()
        else:
            budget = _clamp_native_property_budget(raw)
            logger.info(
                "FalkorDB %s: native property budget %d from provider config "
                "(fleet default %d).",
                self._graph_name, budget, _native_property_budget(),
            )
        self._native_budget_cached = budget
        return budget

    def _native_key_reserve(self) -> Set[str]:
        """Names the read path reads natively BEFORE it merges the blob back
        (``_node_from_props``): the source's identity and name properties,
        and the name fallbacks. Always admitted."""
        return {
            getattr(self, "_node_identity_property", "") or "",
            getattr(self, "_name_property", "") or "",
            "name", "title", "label",
        } - {""}

    async def _edge_native_keys(
        self, where: str, rel_type: str, properties: Optional[Dict[str, Any]],
    ) -> Set[str]:
        """Which of one relationship's property keys a single-edge write stores natively: the
        same budget, over the same registered names, as :meth:`create_node`. None of a rollup's
        (``AGGREGATED``), whose attributes are the platform's own."""
        if is_derived_edge_type(rel_type):
            return set()
        registered = await self._registered_property_names(fresh=False)
        await self._reserve_platform_property_names(registered)
        budget = self._native_property_budget()
        native_keys, demoted = _admit_native_keys(
            [_countable_edge_properties(properties)],
            registered=registered, budget=budget, reserve=self._native_key_reserve(),
        )
        if demoted:
            self._log_demoted_keys(where, demoted, native_keys, budget)
        return native_keys

    def _names_registered(self, native: Dict[str, Any]) -> None:
        """Note in the registered-names cache what a write just registered."""
        cached = getattr(self, "_property_names_cache", None)
        if cached is not None:
            cached[1].update(native)

    def _log_demoted_keys(
        self, where: str, demoted: List[str], native: Set[str], budget: int,
    ) -> None:
        logger.warning(
            "%s on %s: %d property key(s) stored as values (an item's propertiesRaw, "
            "a relationship's r.properties) rather than as native properties — shown "
            "in the Properties panel and searched from that text, without an index. "
            "The graph holds %d of the %d "
            "native property names FALKORDB_NATIVE_PROPERTY_BUDGET allows. "
            "Most common first: %s",
            where, self._graph_name, len(demoted), len(native), budget, demoted[:5],
        )

    async def _type_casing_maps(self) -> Tuple[Dict[str, str], Dict[str, str]]:
        """``casefold(name) → observed spelling`` for relationship types and
        labels, TTL-cached per provider instance. Newly-written spellings are
        added to the cached maps by ``_consistent_casing`` so consistency
        holds across calls inside the TTL window. Probe failure ⇒ empty maps
        (write-as-given) — casing consistency must never block a write."""
        now = time.monotonic()
        cached = getattr(self, "_casing_maps_cache", None)
        if cached is not None and now - cached[0] < self._TYPE_CASING_TTL_S:
            return cached[1], cached[2]
        rels: Dict[str, str] = {}
        labels: Dict[str, str] = {}
        try:
            res = await self._ro_query("CALL db.relationshipTypes()")
            for row in (res.result_set or []):
                if row and row[0]:
                    rels.setdefault(str(row[0]).casefold(), str(row[0]))
            res = await self._ro_query("CALL db.labels()")
            for row in (res.result_set or []):
                if row and row[0]:
                    labels.setdefault(str(row[0]).casefold(), str(row[0]))
        except Exception as exc:
            logger.debug(
                "type-casing vocabulary probe failed (%s) — writing types "
                "as given this window", exc,
            )
        self._casing_maps_cache = (now, rels, labels)
        return rels, labels

    @staticmethod
    def _consistent_casing(name: str, fold_map: Dict[str, str]) -> str:
        """The graph's canonical spelling for ``name``: an already-observed
        case-fold variant wins (FalkorDB matches types/labels case-
        sensitively — a second casing fragments one logical type across two
        relation matrices, and a differently-cased label makes MERGE mint a
        DUPLICATE of an existing urn node); a genuinely new spelling is
        recorded and becomes canonical for subsequent writes."""
        got = fold_map.get(name.casefold())
        if got is not None:
            return got
        fold_map[name.casefold()] = name
        return name

    async def _bulk_write_batch(self, cypher: str, params: dict, *, what: str) -> None:
        """Execute ONE bulk-load write batch, waiting out a FalkorDB restart/loading instead
        of dropping it.

        This is the line between a resumable multi-million-row load and silently losing data.
        A large load can OOM-restart the server (or trip an AOF rewrite); it comes back in a
        LOADING state that rejects writes for many seconds while it replays its dataset into
        memory. The old code caught that error, logged "batch failed", and moved on — so every
        batch during the reload window was dropped while the caller still saw success. Here we
        instead POLL until the server is ready and retry the SAME batch, and RAISE once the wait
        budget is spent so the caller fails loudly with an accurate progress count. Real errors
        (bad cypher, constraint) are never retried — they raise immediately."""
        try:
            max_wait = float(os.getenv("FALKORDB_LOAD_MAX_WAIT_S", "900"))   # a big graph can take minutes to reload
        except ValueError:
            max_wait = 900.0
        try:
            delay = float(os.getenv("FALKORDB_LOAD_RETRY_BASE_S", "0.5"))
        except ValueError:
            delay = 0.5
        waited = 0.0
        attempt = 0
        while True:
            attempt += 1
            try:
                await self._query(cypher, params=params)
                if attempt > 1:
                    logger.info(
                        "FalkorDB %s: %s written after waiting %.0fs for the server to come back.",
                        self._graph_name, what, waited,
                    )
                return
            except Exception as exc:
                # ProviderUnavailable covers ProviderLoading (its subclass). Anything else that
                # is a transient connection / redis-loading error is also worth waiting out.
                from backend.common.adapters import ProviderUnavailable
                recoverable = (
                    isinstance(exc, ProviderUnavailable)
                    or _is_loading_error(exc)
                    or _is_transient_connection_error(exc)
                )
                if not recoverable or waited >= max_wait:
                    logger.error(
                        "FalkorDB %s: %s could not be written (%s) after %.0fs — aborting the "
                        "load instead of dropping the batch.",
                        self._graph_name, what, type(exc).__name__, waited,
                    )
                    raise
                await asyncio.sleep(delay)
                waited += delay
                delay = min(delay * 1.5, 5.0)
                try:
                    await self._ensure_connected()   # rebuild the handle a restart invalidated
                except Exception:
                    pass                             # the next _query re-attempts the connection

    async def save_custom_graph(
        self, nodes: List[GraphNode], edges: List[GraphEdge],
        endpoint_labels: Optional[Dict[str, str]] = None,
    ) -> bool:
        """Batch-save nodes and edges using UNWIND for bulk writes.

        Groups nodes by label (entity type) so each UNWIND+MERGE targets
        a single label — enabling index-assisted lookups. Turns N individual
        queries into ceil(N/batch_size) queries per label.

        Edges are likewise grouped by (relationship type, source label, target
        label) so the endpoint MATCH carries a label and hits the per-label urn
        index (``Node By Index Scan``) instead of an ``All Node Scan`` — the
        difference between ~180k and ~90 edges/s on a large graph. Endpoint
        labels are resolved from the nodes saved in THIS call plus the optional
        ``endpoint_labels`` (urn→entityType) the caller supplies for edges whose
        endpoints were saved in a previous call (the importer's separate node/
        edge passes). An endpoint with no known label falls back to a label-less
        MATCH (correct, just unindexed) — never a dropped edge.

        ``FALKORDB_SAVE_BATCH_SIZE`` tunes the UNWIND batch size (default
        2000, clamped 100-10000): larger batches amortize parse/plan
        overhead on multi-million-row initial loads; smaller ones bound
        single-query time on constrained instances.
        """
        await self._ensure_connected()
        try:
            batch_size = max(100, min(10000, int(os.getenv("FALKORDB_SAVE_BATCH_SIZE", "2000"))))
        except ValueError:
            batch_size = 2000

        # Under a mapped identity, a node held by its mapped property alone is
        # stamped first, so the urn-keyed MERGE / MATCH below land on it.
        await self.stamp_identity_for(
            [n.urn for n in nodes] + [u for e in edges for u in (e.source_urn, e.target_urn)],
            source_writable=True,
        )

        # Observed-casing maps: everything this call CREATES is written in
        # the graph's existing casing (or mints the canonical one) so one
        # logical type/label never fragments across case variants.
        rel_casing, label_casing = await self._type_casing_maps()

        # Which user property keys this call writes natively — see
        # ``_admit_native_keys``. The graph's registered names are read on
        # the write node once per call. Nodes and relationships draw on one
        # budget: FalkorDB numbers a graph's property names in one map.
        native_keys: Optional[Set[str]] = None
        if nodes or edges:
            # Before the first data write: the platform's names are
            # registered by us, not by whichever source key happens to
            # arrive first. The reading this call already takes is what
            # decides whether the reserve is needed, and the names staked
            # are folded into it so the budget counts them.
            registered = await self._registered_property_names()
            await self._reserve_platform_property_names(registered)
            budget = self._native_property_budget()
            native_keys, demoted = _admit_native_keys(
                itertools.chain((node.properties for node in nodes),
                                (_countable_edge_properties(edge.properties)
                                 for edge in edges
                                 if not is_derived_edge_type(str(edge.edge_type)))),
                registered=registered,
                budget=budget, reserve=self._native_key_reserve(),
            )
            if demoted:
                self._log_demoted_keys("save_custom_graph", demoted, native_keys, budget)

        # Group nodes by label for label-specific MERGE
        nodes_by_label: Dict[str, list] = defaultdict(list)
        for node in nodes:
            label = self._consistent_casing(
                _sanitize_label(str(node.entity_type)), label_casing,
            )
            native_props, residual_blob = _split_user_properties(node.properties, native_keys)
            nodes_by_label[label].append({
                "urn": node.urn,
                "displayName": node.display_name or "",
                "qualifiedName": node.qualified_name or "",
                "description": node.description or "",
                "nativeProps": native_props,
                "propertiesRaw": residual_blob,
                "tags": json.dumps(node.tags or []),
                "layerAssignment": node.layer_assignment or "",
                "childCount": node.child_count or 0,
                "sourceSystem": node.source_system or "",
                "lastSyncedAt": node.last_synced_at or "",
                "level": self._get_node_level(node.entity_type),
                "searchableText": _compute_searchable_text(
                    node.display_name, node.qualified_name,
                    node.description, _text_properties(node.properties), tags=node.tags,
                ),
            })

        # Ensure per-label URN indexes BEFORE the writes: node MERGE and
        # edge MATCH both look up by urn, and without the index each row
        # is a label scan. Once per provider instance — CREATE INDEX is
        # idempotent but there's no point re-issuing DDL per chunk.
        if nodes_by_label and not getattr(self, "_save_indices_ensured", False):
            try:
                await self.ensure_indices(list(nodes_by_label.keys()))
                self._save_indices_ensured = True
            except Exception as exc:
                logger.warning(
                    "save_custom_graph: ensure_indices failed (continuing; "
                    "writes will be slower without URN indexes): %s", exc,
                )

        # Bulk-cache urn→label mappings
        label_mapping = {}
        for label, items in nodes_by_label.items():
            for item in items:
                label_mapping[item["urn"]] = label
            for i in range(0, len(items), batch_size):
                batch = items[i : i + batch_size]
                try:
                    # Notes on the SET / REMOVE shape:
                    # - `n += item.nativeProps` merges user-supplied scalar
                    #   properties as real node fields. Merge semantics —
                    #   keys that disappear across upserts are NOT removed
                    #   (delete via an explicit op if needed). This matches
                    #   how every other reserved field is upserted here.
                    # - `n.propertiesRaw` always written (always a string,
                    #   "{}" when empty) so we don't need a separate REMOVE
                    #   round-trip when the residual goes empty.
                    # - `REMOVE n.properties` strips the legacy blob on
                    #   every write so the read-path transitional code
                    #   becomes dead weight as soon as a node is touched.
                    # - `n.level = coalesce(item.level, n.level)` keeps the
                    #   pre-refactor semantics: if the engine hasn't
                    #   injected the entity-type→level map yet (seed-from-
                    #   file before ontology resolution), level stays as-is.
                    await self._bulk_write_batch(
                        f"UNWIND $batch AS item "
                        f"MERGE (n:{label} {{urn: item.urn}}) "
                        f"SET n.displayName = item.displayName, "
                        f"n.qualifiedName = item.qualifiedName, "
                        f"n.description = item.description, "
                        f"n.tags = item.tags, "
                        f"n.layerAssignment = item.layerAssignment, "
                        f"n.childCount = item.childCount, "
                        f"n.sourceSystem = item.sourceSystem, "
                        f"n.lastSyncedAt = item.lastSyncedAt, "
                        f"n.propertiesRaw = item.propertiesRaw, "
                        f"n.level = coalesce(item.level, n.level), "
                        f"n.searchableText = item.searchableText, "
                        f"n += item.nativeProps "
                        f"REMOVE n.properties",
                        {"batch": batch},
                        what=f"node batch :{label}",
                    )
                except Exception as e:
                    logger.error(f"Node merge failed for label {label}: {e}")
                    raise
        await self._cache_urn_labels_bulk(label_mapping)

        # urn → label for endpoint MATCH: same-call nodes (authoritative) over
        # the caller-supplied map (endpoints saved in a prior call). Resolve ONLY the
        # endpoints referenced by THIS call's edges — ``endpoint_labels`` can be the whole
        # graph (millions of urns), so iterating/sanitizing all of it per call is O(graph)
        # per batch (~1.4s/10k-chunk at 2M nodes → ~11min of pure Python for a 5M-edge
        # load). A small value cache avoids re-sanitizing the handful of distinct labels.
        referenced = {u for e in edges for u in (e.source_urn, e.target_urn)}
        urn_label: Dict[str, str] = {}
        _san_cache: Dict[str, str] = {}
        for urn in referenced:
            lbl = label_mapping.get(urn)          # already sanitized (same-call node)
            if lbl is None and endpoint_labels:
                raw = endpoint_labels.get(urn)
                if raw is not None:
                    lbl = _san_cache.get(raw)
                    if lbl is None:
                        lbl = _sanitize_label(str(raw))
                        _san_cache[raw] = lbl
            if lbl is not None:
                urn_label[urn] = lbl

        # Endpoints still unknown (edges into nodes saved in a prior call
        # with no caller-supplied label): resolve through the urn→label
        # cache / graph in one bulk pass so they hit the indexed MATCH
        # too; anything unresolvable keeps the label-less fallback below.
        unknown = list(referenced - set(urn_label))
        if unknown:
            try:
                resolved = await self._resolve_urn_labels_bulk(unknown)
                urn_label.update(
                    {u: lbl for u, lbl in resolved.items() if lbl}
                )
            except Exception as exc:
                logger.warning(
                    "save_custom_graph: bulk urn→label resolve failed (%s) — "
                    "%d endpoint(s) fall back to unlabeled matches",
                    exc, len(unknown),
                )

        # Group edges by (relationship type, source label, target label) so each
        # UNWIND's endpoint MATCH is label-qualified (index-eligible). A None label
        # means "unknown endpoint" → label-less MATCH (correct, unindexed fallback).
        edges_grouped: Dict[tuple, list] = defaultdict(list)
        for edge in edges:
            rel_type = self._consistent_casing(
                _sanitize_label(str(edge.edge_type)), rel_casing,
            )
            key = (rel_type, urn_label.get(edge.source_urn), urn_label.get(edge.target_urn))
            native_props, bag = _split_edge_properties(
                edge.properties, set() if is_derived_edge_type(rel_type) else native_keys)
            edges_grouped[key].append({
                "src": edge.source_urn,
                "tgt": edge.target_urn,
                "eid": edge.id,
                "conf": edge.confidence,
                "props": bag,
                "nativeProps": native_props,
            })

        for (rel_type, src_label, tgt_label), items in edges_grouped.items():
            a_pat = f"(a:{src_label} {{urn: item.src}})" if src_label else "(a {urn: item.src})"
            b_pat = f"(b:{tgt_label} {{urn: item.tgt}})" if tgt_label else "(b {urn: item.tgt})"
            for i in range(0, len(items), batch_size):
                batch = items[i : i + batch_size]
                await self._bulk_write_batch(
                    f"UNWIND $batch AS item "
                    f"MATCH {a_pat} "
                    f"MATCH {b_pat} "
                    f"MERGE (a)-[r:{rel_type}]->(b) "
                    f"SET r.id = item.eid, r.confidence = item.conf, "
                    f"r.properties = item.props "
                    f"SET r += item.nativeProps",
                    {"batch": batch},
                    what=f"edge batch :{rel_type}",
                )

        return True

    async def create_node(self, node: GraphNode, containment_edge: Optional[GraphEdge] = None) -> bool:
        await self._ensure_connected()
        try:
            rel_casing, label_casing = await self._type_casing_maps()
            label = self._consistent_casing(
                _sanitize_label(str(node.entity_type)), label_casing,
            )
            registered = await self._registered_property_names(fresh=False)
            await self._reserve_platform_property_names(registered)
            budget = self._native_property_budget()
            native_keys, demoted = _admit_native_keys(
                [node.properties,
                 _countable_edge_properties(containment_edge.properties if containment_edge else None)],
                registered=registered,
                budget=budget, reserve=self._native_key_reserve(),
            )
            if demoted:
                self._log_demoted_keys("create_node", demoted, native_keys, budget)
            native_props, residual_blob = _split_user_properties(node.properties, native_keys)
            # Reserved fields go into the merge map alongside native user
            # props — `SET n += $p` writes them all in one pass. The native
            # user props sit at the top level of the map (they ARE the new
            # node fields); the legacy blob is stripped via REMOVE.
            params: Dict[str, Any] = {
                "displayName": node.display_name or "",
                "qualifiedName": node.qualified_name or "",
                "description": node.description or "",
                "propertiesRaw": residual_blob,
                "tags": json.dumps(node.tags or []),
                "layerAssignment": node.layer_assignment or "",
                "sourceSystem": node.source_system or "",
                "lastSyncedAt": node.last_synced_at or "",
                "searchableText": _compute_searchable_text(
                    node.display_name, node.qualified_name,
                    node.description, _text_properties(node.properties), tags=node.tags,
                ),
            }
            if node.child_count is not None:
                params["childCount"] = node.child_count
            # Only include level when the engine has injected the mapping;
            # otherwise omit the key so SET n += $p doesn't overwrite an
            # existing level with null.
            level = self._get_node_level(node.entity_type)
            if level is not None:
                params["level"] = level
            # Merge native user props on top — they become real node
            # fields. Reserved-key collisions were already dropped by
            # _split_user_properties so this is safe.
            params.update(native_props)
            await self._query(
                f"MERGE (n:{label} {{urn: $urn}}) SET n += $p REMOVE n.properties",
                params={"urn": node.urn, "p": params},
            )
            cached = getattr(self, "_property_names_cache", None)
            if cached is not None:
                cached[1].update(native_props)    # what this write just registered
            await self._cache_urn_label(node.urn, label)
            if containment_edge:
                rel_type = self._consistent_casing(
                    _sanitize_label(str(containment_edge.edge_type)), rel_casing,
                )
                edge_native, edge_bag = _split_edge_properties(
                    containment_edge.properties, native_keys)
                # The parent may be held by its mapped identity alone (see stamp_identity_for).
                await self.stamp_identity_for([containment_edge.source_urn], source_writable=True)
                await self._query(
                    f"""
                    MATCH (a {{urn: $src}}) MATCH (b {{urn: $tgt}})
                    MERGE (a)-[r:{rel_type}]->(b)
                    SET r.id = $eid, r.confidence = $conf, r.properties = $props
                    SET r += $native
                    """,
                    params={
                        "src": containment_edge.source_urn,
                        "tgt": containment_edge.target_urn,
                        "eid": containment_edge.id,
                        "conf": containment_edge.confidence,
                        # Write r.properties like every other edge writer — it was omitted here, so a
                        # containment edge created with properties lost them until the next rebuild.
                        "props": edge_bag,
                        "native": edge_native,
                    },
                )
                self._names_registered(edge_native)
            return True
        except AttributeNameLimitReached:
            # Terminal and operator-facing: a graph with no attribute ids
            # left is not one more failed write to log and return False for.
            raise
        except Exception as e:
            logger.error(f"create_node failed: {e}")
            return False

    async def create_edge(self, edge: GraphEdge) -> bool:
        """Create a single edge in FalkorDB."""
        await self._ensure_connected()
        try:
            rel_casing, _ = await self._type_casing_maps()
            rel_type = self._consistent_casing(
                _sanitize_label(str(edge.edge_type)), rel_casing,
            )
            native_keys = await self._edge_native_keys("create_edge", rel_type, edge.properties)
            native, bag = _split_edge_properties(edge.properties, native_keys)
            # Either end may be held by its mapped identity alone (see stamp_identity_for).
            await self.stamp_identity_for([edge.source_urn, edge.target_urn], source_writable=True)
            await self._query(
                f"MATCH (a {{urn: $src}}) MATCH (b {{urn: $tgt}}) "
                f"MERGE (a)-[r:{rel_type}]->(b) "
                f"SET r.id = $eid, r.confidence = $conf, r.properties = $props "
                f"SET r += $native",
                params={
                    "src": edge.source_urn,
                    "tgt": edge.target_urn,
                    "eid": edge.id,
                    # Pass confidence through RAW (may be None) — matching save_custom_graph, the
                    # projector reseed, and create_node's containment edge. `edge.confidence or 1.0`
                    # silently rewrote a legitimate 0.0 (and None) to 1.0, fabricating a value the
                    # rebuild round-trip would then treat as real.
                    "conf": edge.confidence,
                    "props": bag,
                    "native": native,
                },
            )
            self._names_registered(native)
            return True
        except AttributeNameLimitReached:
            raise
        except Exception as e:
            logger.error(f"create_edge failed: {e}")
            return False

    async def update_edge(self, edge_id: str, properties: Dict[str, Any]) -> Optional[GraphEdge]:
        """PATCH an edge's properties by edge ID (see the provider interface).

        ``r.properties`` is one JSON string, so the stored bag is read, patched and written
        back — SETting the patch alone replaced the bag and dropped every property it didn't
        name. (Two queries: a concurrent PATCH of the same edge can interleave; the versioned
        write path above this provider is what serialises edits.)

        A relationship another tool wrote holds its properties natively as well
        (:func:`_native_edge_properties`): they are read as the edge's, and one the patch removes
        is removed natively too — else the next read would bring it back.
        """
        await self._ensure_connected()
        try:
            ident = self._identity_property()
            read = await self._query(
                "MATCH ()-[r]->() WHERE r.id = $eid RETURN type(r), properties(r) LIMIT 1",
                params={"eid": edge_id},
            )
            if not read.result_set:
                return None
            rel, raw = read.result_set[0][0], dict(read.result_set[0][1] or {})
            patched = apply_properties_patch(_edge_from_row("", "", rel, raw).properties, properties)
            native_keys = await self._edge_native_keys("update_edge", rel, patched)
            native, bag = _split_edge_properties(patched, native_keys)
            # A native key the edge no longer holds natively goes: removed by the patch, or now in
            # the bag. A non-number ``confidence`` (or non-bag ``properties``) another tool wrote is
            # the edge's property until the patch removes it.
            gone = {k: None for k in _native_edge_properties(rel, raw)
                    if k not in native and (k not in _EDGE_ENVELOPE_KEYS
                                            or (k not in patched and k != "properties"))}
            result = await self._query(
                "MATCH (a)-[r]->(b) WHERE r.id = $eid "
                "SET r += $gone SET r.properties = $props SET r += $native "
                f"RETURN {_ident_of(ident, 'a')}, {_ident_of(ident, 'b')}, type(r), properties(r)",
                params={"eid": edge_id, "gone": gone, "native": native, "props": bag},
            )
            if not result.result_set:
                return None
            self._names_registered(native)
            row = result.result_set[0]
            edge = _edge_from_cells(row[0], row[1], row[2], row[3] or {})
            if edge is None:
                logger.warning("update_edge: edge %s was updated but an end has no identity", edge_id)
            return edge
        except AttributeNameLimitReached:
            raise
        except Exception as e:
            logger.error(f"update_edge failed: {e}")
            return None

    async def delete_edge(self, edge_id: str) -> bool:
        """Delete an edge by its ID property.

        True means the edge is gone because of this call — INCLUDING when
        this call's own transparent retry is what removed it. ``_run_guarded``
        re-issues a write whose connection dropped, and a reset that arrives
        after the DELETE has already applied leaves the retry matching
        nothing: ``count(r) = 0``, which the endpoint turned into a 404 for a
        delete that had in fact succeeded, on a shard that was merely being
        rotated. So the edge is looked for first — on the MASTER, since a
        replica a moment behind would report the same 0 — and no rows deleted
        for an edge that was there is reported as the success it was. A
        concurrent delete of the same edge is the only way the two can
        disagree, and both callers wanted the same end state.
        """
        await self._ensure_connected()
        try:
            with read_from_master_only():
                probe = await self._ro_query(
                    "MATCH ()-[r]->() WHERE r.id = $eid RETURN count(r)",
                    params={"eid": edge_id}, op="edge.delete_probe",
                )
            existed = bool(probe.result_set and probe.result_set[0][0])
            result = await self._query(
                "MATCH ()-[r]->() WHERE r.id = $eid DELETE r RETURN count(r)",
                params={"eid": edge_id},
            )
            if result.result_set and result.result_set[0][0] > 0:
                return True
            return existed
        except Exception as e:
            logger.error(f"delete_edge failed: {e}")
            return False

    # ------------------------------------------------------------------ #
    # ProviderRegistry lifecycle helpers                                   #
    # ------------------------------------------------------------------ #

    async def list_graphs(self) -> list:
        """Return all graph keys on this FalkorDB instance via GRAPH.LIST.

        Raises on connection / auth / timeout failure so the discovery
        worker can stamp ``last_error`` and the UI can surface a
        reachable-failure reason (e.g. "tcp_refused: localhost:6379")
        instead of an empty list that the user can't distinguish from
        "no graphs exist". Only an empty result is normalised to ``[]``.
        """
        await self._ensure_connected()
        # On a CLUSTER, self._db is pinned to ONE node and a node only holds the
        # graph keys in its own slots — a single-node GRAPH.LIST silently
        # UNDER-reports (insights discovery would show a partial asset list). Fan
        # out over every primary and union, exactly as list_graph_keys_for_config
        # does for the registry path.
        if self._conn_cfg is not None and self._conn_cfg.mode == "cluster":
            from backend.app.providers.falkordb_connection import (
                list_graph_keys_for_config,
            )
            keys = await asyncio.wait_for(
                list_graph_keys_for_config(self._conn_cfg),
                timeout=self._READ_TIMEOUT,
            )
            return sorted(keys)
        # GRAPH.LIST is a one-off Redis-protocol command on the FalkorDB
        # client (not Cypher, not the TimeoutRedis proxy) so it has no
        # natural wrapper.  Bound it inline at the read-query timeout to
        # honour the per-operation deadline contract.
        result = await asyncio.wait_for(
            self._db.execute_command("GRAPH.LIST"),
            timeout=self._READ_TIMEOUT,
        )
        return list(result) if result else []

    async def close(self) -> None:
        """Release both connection pools held by this provider."""
        # Pool teardown still hits the network (graceful socket close) so it
        # qualifies under the per-operation deadline contract.  Use the
        # short init/teardown timeout — a stuck shutdown should fail fast,
        # not block the event loop forever.
        _close_timeout = float(os.getenv("FALKORDB_INIT_TIMEOUT", "3"))

        # P1.7 — cancel any in-flight reconcile task FIRST so it doesn't
        # keep using the pool we're about to close. Without this:
        #   - shutdown can stall (reconcile holds a Redis connection that
        #     keeps the pool's aclose() waiting)
        #   - on eviction-then-rebuild, two reconcile tasks can race on
        #     the same FalkorDB graph (idempotent CREATE INDEX is fine,
        #     but the warnings spam logs)
        children_sets = getattr(self, "_children_sets_held", None)
        if children_sets is not None:
            children_sets.cancel()
        reconcile_task = getattr(self, "_reconcile_task", None)
        if reconcile_task is not None and not reconcile_task.done():
            reconcile_task.cancel()
            try:
                await asyncio.wait_for(reconcile_task, timeout=0.5)
            except (asyncio.CancelledError, asyncio.TimeoutError):
                pass
            except Exception as exc:
                logger.warning(
                    "FalkorDB reconcile task raised on close: %s", exc,
                )
        # Reset so a re-instantiated provider can schedule a fresh
        # reconcile without colliding with the cancelled one.
        self._reconcile_task = None
        self._reconcile_started = False

        # Per-replica clients first: they are ours alone, and a pool left
        # behind here leaks for the life of the process.
        try:
            await asyncio.wait_for(
                self._release_pinned_replicas(), timeout=_close_timeout,
            )
        except Exception as exc:                          # noqa: BLE001 — best effort
            logger.debug("FalkorDB replica clients close skipped: %s", exc)
        # So are the native queries' clients.
        native_pools = getattr(self, "_native_pools", None)
        if native_pools is not None:
            self._native_pools = None
            try:
                await asyncio.wait_for(native_pools.aclose(), timeout=_close_timeout)
            except Exception as exc:                      # noqa: BLE001 — best effort
                logger.debug("FalkorDB native clients close skipped: %s", exc)

        try:
            if hasattr(self, "_redis") and self._redis is not None:
                await asyncio.wait_for(self._redis.aclose(), timeout=_close_timeout)
            if self._redis_pool is not None:
                await asyncio.wait_for(self._redis_pool.aclose(), timeout=_close_timeout)
            # Close the graph CLIENTS as well as the pinned pools: in cluster mode
            # the client is a RedisCluster owning a pool per node, so closing
            # self._pool alone leaked every node pool. _proj_db is self._db outside
            # cluster mode, where the second close is a harmless no-op.
            from backend.app.providers.falkordb_connection import aclose_graph_client

            await asyncio.wait_for(
                aclose_graph_client(self._db, self._pool), timeout=_close_timeout,
            )
            if self._proj_db is not None:
                await asyncio.wait_for(
                    aclose_graph_client(self._proj_db, self._proj_pool),
                    timeout=_close_timeout,
                )
        except Exception as exc:
            logger.warning("Error closing FalkorDB pools: %s", exc)
        finally:
            self._graph = None
            self._proj_graph = None
            self._pool = None
            self._proj_pool = None
            self._redis_pool = None
            self._redis = None
            self._db = None
            self._proj_db = None
