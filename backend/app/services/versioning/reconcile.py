"""Projection reconciler — validate the FalkorDB read cache against Postgres (the SoR).

Postgres (`graphver`) is the source of truth; FalkorDB is a **rebuildable read cache** of
committed ``main`` maintained by :class:`FalkorProjector`.  This module answers the operational
question the projector's inline verify (``_verify_and_heal``) only answers by *count*: **is ALL
of committed ``main`` actually present in the cache, entity-for-entity?**  It never composes the
whole graph in memory — every level streams in bounded batches (O(batch) memory, cooperative
async iteration), so it stays safe on a million-node graph:

1. **Counts** — the same live node/edge counts the projector's verify uses (shared helpers below,
   so the count SQL/cypher lives in exactly one place).
2. **Id-set diff** (always) — FULL coverage of ids: a sorted-merge of Postgres' live ``main``
   ``entity_heads`` against a FalkorDB scan, reporting entities missing from the cache (present in
   the SoR) and extra in the cache (absent from the SoR).  ``sample_limit`` bounds only the
   *reported* samples per bucket (``truncated`` flags when drift ran past it) — never the scan.
3. **Deep field check** (``deep=True``) — FULL scan, not a sample: for each streamed Postgres batch,
   batch-fetch the same nodes from FalkorDB by urn and compare ``entityId`` / ``displayName`` /
   ``entityType`` (label), reading each entity's head payload straight from the version row the
   ``entity_heads`` pointer names (NOT ``materialize_state``, which composes the entire graph).

Only committed ``main`` is projected (drafts overlay Postgres and are never cached), so reconcile
is a ``main``-only, non-fork concern — matching the projector's own count semantics.
"""
from __future__ import annotations

import contextlib
import inspect
import json
import logging
import time
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Callable, Dict, List, Optional, Tuple

from sqlalchemy import func, select


def _bounded_query(client, cypher: str, params=None):
    """The projector's bounded query helper: a server-side kill budget AND a
    client-side asyncio.wait_for. Reconcile's queries used to be BARE
    ``await client.query(...)``, bounded only by the pool's 75s socket hang-net — and
    ResilientGraph retries once, so a black-holed socket could stall a single
    reconcile query for ~150s. Imported lazily: projection imports this module during
    its own init, so a module-level import is circular."""
    from .projection import _READ_TIMEOUT_MS, _q

    return _q(client, cypher, params=params, timeout_ms=_READ_TIMEOUT_MS, read_only=True)

from backend.app.services.settings import effective

from . import config
from .errors import AmbiguousSpelling
from .lookahead import ahead
from .models import (
    BranchORM,
    EdgeVersionORM,
    EntityHeadORM,
    GraphORM,
    NodeVersionORM,
    ProjectionStateORM,
)

# Derived in-graph bookkeeping, excluded from every cache-vs-committed-main
# comparison. Built from the ONE definition in ``common.derived_artifacts`` —
# see the note there on the two separate ways a second copy of this list broke.
_NOT_DERIVED = config.not_derived_clause("n")

# Reuse the reader/projector's label sanitiser so the deep check compares against the SAME
# label the projector wrote (``_sanitize_label(entityType)``), not the raw ontology type.
from backend.app.providers.falkordb_provider import _edge_from_row, _sanitize_label
from backend.common.derived_artifacts import DERIVED_LABELS

logger = logging.getLogger(__name__)

# A customer graph's own spelling of its types (:func:`spelling` of ``projection_state.
# physical_types``, or of what :func:`graph_spelling` read from the graph when nothing recorded
# it) while a projection pass or a sync check works on its key. The projector writes and matches,
# and the check compares, the labels and types ``spelled_label`` / ``spelled_type`` give, so a
# ``:table`` graph keeps ``:table``. Unset (a key the platform owns): the declared spelling.
SPELLING: ContextVar[Optional[dict]] = ContextVar("gv_projection_spelling", default=None)


def spelling(types: Optional[dict], ambiguous: Optional[dict] = None) -> dict:
    """What :data:`SPELLING` holds: ``types`` (``{"nodes": {type: label}, "edges": {...}}``)
    keyed without case, since history spells a type the ontology's way and the ontology may
    change its casing; and ``ambiguous``, the types the graph spells more than one way
    (``{"nodes": {TYPE: [labels]}, ...}``), which are never written (:class:`AmbiguousSpelling`)."""
    out = {kind: {spelling_key(t): s for t, s in ((types or {}).get(kind) or {}).items()}
           for kind in ("nodes", "edges")}
    out["ambiguous"] = ambiguous or {}
    return out


def spelling_key(t: str) -> str:
    """A type as a spelling is recorded under: any casing of it is the same type."""
    return _sanitize_label(t).upper()


def _spelled(kind: str, t: str) -> str:
    sp = SPELLING.get()
    if not sp:
        return _sanitize_label(t)
    key = spelling_key(t)
    found = (sp.get(kind) or {}).get(key)
    if found is None and key in ((sp.get("ambiguous") or {}).get(kind) or {}):
        raise AmbiguousSpelling({t: sp["ambiguous"][kind][key]})
    return _sanitize_label(found or t)


def spelled_label(entity_type: Optional[str]) -> str:
    """The node label the projector writes for ``entity_type``."""
    return _spelled("nodes", entity_type or "Entity")


def spelled_type(edge_type: Optional[str]) -> str:
    """The relationship type the projector writes for ``edge_type``."""
    return _spelled("edges", edge_type or "REL")


def _rows(res) -> list:
    return list(getattr(res, "result_set", None) or [])


async def graph_spelling(client) -> Tuple[dict, dict]:
    """A customer's graph's own spelling of its types, read from the graph, for one whose enable
    recorded none (it predates the record): each label and relationship type, keyed without
    case. Labels outlive their nodes, so of several spellings of one type only those still
    holding something count; if more than one does, the type is ambiguous. Derived labels and
    the rollups are left out. Returns ``(types, ambiguous)`` for :func:`spelling`."""
    types: Dict[str, dict] = {"nodes": {}, "edges": {}}
    ambiguous: Dict[str, dict] = {"nodes": {}, "edges": {}}
    for kind, call, probe in (
            ("nodes", "CALL db.labels()", "MATCH (n:`{}`) RETURN 1 LIMIT 1"),
            ("edges", "CALL db.relationshipTypes()", "MATCH ()-[r:`{}`]->() RETURN 1 LIMIT 1")):
        groups: Dict[str, List[str]] = {}
        for row in _rows(await _bounded_query(client, call)):
            name = str(row[0])
            if name not in config.DERIVED_LABELS and name != "AGGREGATED":
                groups.setdefault(spelling_key(name), []).append(name)
        for key, names in groups.items():
            if len(names) > 1:
                names = [n for n in names if _rows(await _bounded_query(
                    client, probe.format(n.replace("`", "``"))))]
            if len(names) == 1:
                types[kind][key] = names[0]
            elif names:
                ambiguous[kind][key] = sorted(names)
    return types, ambiguous


# --------------------------------------------------------------------------- #
# Shared count helpers — the single home of the count SQL/cypher.              #
# ``FalkorProjector._pg_live_counts`` / ``_falkor_counts`` delegate here, so   #
# the reconciler and the projector's inline verify can never drift apart.      #
# --------------------------------------------------------------------------- #
async def pg_live_counts(session, graph_id: str, branch_id: str) -> Tuple[int, int]:
    """Live (non-tombstone) node/edge counts on *branch_id* from ``entity_heads`` —
    O(1)-ish via ``ix_heads_kind``. Returns ``(nodes, edges)`` — the TRUE counts (every distinct
    edge id), for the drift report the operator reads."""
    pg_nodes = (await session.execute(
        select(func.count()).select_from(EntityHeadORM).where(
            EntityHeadORM.graph_id == graph_id, EntityHeadORM.branch_id == branch_id,
            EntityHeadORM.entity_kind == "node", EntityHeadORM.is_tombstone.is_(False),
        ))).scalar_one()
    pg_edges = (await session.execute(
        select(func.count()).select_from(EntityHeadORM).where(
            EntityHeadORM.graph_id == graph_id, EntityHeadORM.branch_id == branch_id,
            EntityHeadORM.entity_kind == "edge", EntityHeadORM.is_tombstone.is_(False),
        ))).scalar_one()
    return int(pg_nodes), int(pg_edges)


async def pg_live_counts_projectable(session, graph_id: str, branch_id: str) -> Tuple[int, int]:
    """Node count + DISTINCT edge-TRIPLE count — what a FAITHFUL FalkorDB projection actually holds,
    so it can be compared 1:1 with :func:`falkor_counts`.

    The projector writes edges id-lessly (``MERGE (a)-[r:TYPE]->(b)``), so N Postgres edges that share
    a ``(source, type, target)`` triple collapse to ONE relationship in FalkorDB (the model's
    parallel-edge invariant). Comparing FalkorDB's edge count against the TRUE edge count
    (:func:`pg_live_counts`) therefore reports a false shortfall on ANY graph with parallel edges and
    holds the rebuild back forever. Counting DISTINCT triples models the collapse exactly: a genuine
    dropped triple still shows as a shortfall, an extra still shows as a surplus. Nodes never collapse,
    so the node count is unchanged. O(E) — one indexed aggregation, not per-edge.

    The triple's TYPE must be the SAME string the projector stamps as the relationship type —
    ``_sanitize_label(edgeType or "REL")`` — NOT the raw ``edge_type`` column: ``_sanitize_label`` maps
    every non-alphanumeric/underscore char to ``_`` (so ``depends on`` / ``depends-on`` / ``depends.on``
    ALL become ``depends_on``) and an empty/NULL type defaults to ``REL``. Counting the raw column would
    treat those as distinct triples while FalkorDB collapses them to one — the very false shortfall this
    function exists to prevent. ``[:alnum:]`` (POSIX, locale-aware) mirrors Python ``str.isalnum`` for
    the punctuation cases that actually occur in imported free-form labels."""
    pg_nodes = (await session.execute(
        select(func.count()).select_from(EntityHeadORM).where(
            EntityHeadORM.graph_id == graph_id, EntityHeadORM.branch_id == branch_id,
            EntityHeadORM.entity_kind == "node", EntityHeadORM.is_tombstone.is_(False),
        ))).scalar_one()
    projected_type = func.regexp_replace(
        func.coalesce(func.nullif(EdgeVersionORM.edge_type, ""), "REL"),
        "[^[:alnum:]_]", "_", "g")               # == _sanitize_label(edge_type or "REL")
    triples = (await session.execute(
        select(func.count(func.distinct(func.concat(
            EdgeVersionORM.source_entity_id, "\x1f",
            projected_type, "\x1f",
            EdgeVersionORM.target_entity_id,
        )))).select_from(EntityHeadORM).join(
            EdgeVersionORM,
            (EdgeVersionORM.graph_id == EntityHeadORM.graph_id)
            & (EdgeVersionORM.id == EntityHeadORM.head_version_id),
        ).where(
            EntityHeadORM.graph_id == graph_id, EntityHeadORM.branch_id == branch_id,
            EntityHeadORM.entity_kind == "edge", EntityHeadORM.is_tombstone.is_(False),
            # EXCLUDE THE ROLLUP LAYER, exactly as `falkor_counts` does.
            #
            # Reconciliation is about RAW committed lineage; `:AGGREGATED` edges are a
            # derived cache the aggregation worker maintains. FalkorDB's side has always
            # excluded them (`type(r) <> 'AGGREGATED'`) on the assumption that they are
            # never committed to main. On a graph where they ARE — publishing a draft can
            # commit materialised rollups into the version log — the two sides counted
            # different things and the verify became PERMANENTLY unsatisfiable:
            # Postgres 4,959 against FalkorDB 2,267, a difference of exactly the 2,692
            # rollups. Every heal wrote all 4,959 edges correctly, then failed a comparison
            # it could not satisfy, held the watermark back, and routed every read to
            # Postgres — which serves no rollups at all. One publish silently cost a data
            # source its entire aggregated-lineage layer, with no way to recover.
            EdgeVersionORM.edge_type != "AGGREGATED",
        ))).scalar_one()
    return int(pg_nodes), int(triples)


async def falkor_counts(client, *, owned: bool = True) -> Tuple[int, int]:
    """Node/edge counts in a FalkorDB cache graph, excluding derived-cache artifacts.

    The ``:AGGREGATED`` rollup layer and the bookkeeping nodes beside it are derived (aggregation
    worker + projector's incremental maintenance), NOT committed-main entities — exclude them or
    every graph with rollups reads as "extra entities vs committed main".

    ALL of ``config.DERIVED_LABELS``, not just ``_GVRollupMeta``. In ``in_source`` mode — the mode
    versioned graphs use — the aggregation pipeline stamps an ``_AggMeta`` singleton into this same
    graph, so omitting it left the count one high after ANY aggregation job (including one the
    projector queued itself via ``on_rollups_stale``). ``_sweep_tombstoned`` cannot clear it — it
    carries no tombstone — so the verify reported extra entities, ``published`` went False, and
    ``_apply`` pinned the watermark: reads fell back to Postgres until someone rebuilt by hand.

    ``owned=False`` is a graph the projector did not mint (``projection_state.owns_falkor_graph``):
    a customer's own graph, pinned by "enable version control". Postgres holds only what the reader
    can see of it (``bootstrap_worker``), so that is what is counted: nodes with a (non-empty) ``urn``, and
    edges between two of them as DISTINCT ``(source, type, target)`` triples — the same shape as
    :func:`pg_live_counts_projectable`, because such a graph may hold parallel relationships of one
    type between one pair, which the projector's own graphs never do. Counting every node and every
    relationship there reported the urn-less nodes and the parallel copies as "extra entities" on
    every verify. A graph the projector owns is counted as before: anything there that it did not
    write IS drift."""
    if not owned:
        return await _paged_counts(client)
    # Unfiltered counts, answered from FalkorDB's label and relation matrix counters
    # (``reduce_count``: no scan operator, constant time — 1.3 ms against 514 ms on a 500k-node
    # graph, see ``FalkorDBProvider.get_counts_fast``), less the derived labels' own counts and
    # the rollups'. A WHERE on every node or relationship is what made this a whole-graph scan,
    # which timed out on the large graphs it most needs to count.
    nodes = await _count(client, "MATCH (n) RETURN count(n) AS c")
    for label in DERIVED_LABELS:
        nodes -= await _count(client, f"MATCH (n:`{label}`) RETURN count(n) AS c")
    edges = await _count(client, "MATCH ()-[r]->() RETURN count(r) AS c")
    edges -= await _count(client, "MATCH ()-[r:`AGGREGATED`]->() RETURN count(r) AS c")
    return nodes, edges


async def _count(client, cypher: str, params=None) -> int:
    res = await _bounded_query(client, cypher, params)
    rows = getattr(res, "result_set", None) or []
    return int(rows[0][0] or 0) if rows and rows[0] else 0


#: Internal node ids per statement of a customer key's counts (``_paged_counts``).
_COUNT_PAGE = 20000


async def _paged_counts(client) -> Tuple[int, int]:
    """A customer key's counts, as :func:`falkor_counts` describes them, a window of internal node
    ids at a time: ``id(n)`` ranges compile to a NodeByIdSeek, so each statement costs its window,
    not the graph, and none runs past the read budget however large the key. Relationships are
    windowed by their source, so a triple's parallel copies all fall in one window and
    ``count(DISTINCT …)`` per window sums exactly."""
    top = await _count(client, "MATCH (n) RETURN max(id(n)) AS c")
    nodes = edges = 0
    for lo in range(0, top + 1, _COUNT_PAGE):
        window = {"lo": lo, "hi": lo + _COUNT_PAGE}
        nodes += await _count(
            client,
            "MATCH (n) WHERE id(n) >= $lo AND id(n) < $hi AND n.urn IS NOT NULL AND n.urn <> '' "
            f"AND {_NOT_DERIVED} RETURN count(n) AS c", window)
        edges += await _count(
            client,
            "MATCH (a)-[r]->(b) WHERE id(a) >= $lo AND id(a) < $hi AND type(r) <> 'AGGREGATED' "
            "AND a.urn IS NOT NULL AND a.urn <> '' AND b.urn IS NOT NULL AND b.urn <> '' "
            "RETURN count(DISTINCT [a.urn, type(r), b.urn]) AS c", window)
    return nodes, edges


@dataclass
class RollupHealth:
    """What a graph's ``:AGGREGATED`` rollups can be trusted for. The ONE reading of it —
    the projector decides "move by delta vs hand to the batch job" on it, and "Check sync"
    reports it — so the two can never disagree about a graph."""
    aggregated: int              # rollup relationships stored
    stubs: int                   # rollups with no aggKey: rows replayed from an old import, never computed
    baseline: bool               # an aggregation run derived the whole set (its _AggMeta stamp is present)
    maintained: bool             # the projector has been moving them by delta (_GVRollupMeta present)
    reconcile_interrupted: bool  # a reconcile died between its raw and rollup writes, and no
                                 # aggregation run has STARTED since to re-derive them

    def trusted(self, lineage_edges: int) -> bool:
        """Exactly what the raw edges imply, so a difference can be applied by delta: a set an
        aggregation run derived (and deltas have kept since), or the empty set over no lineage.
        Anything else — a first seed, a restore after eviction, a graph no run ever covered —
        goes to the batch job, which also writes the _AggMeta stamp readers need."""
        if self.stubs or self.reconcile_interrupted:
            return False
        return self.baseline or (self.aggregated == 0 and lineage_edges == 0)

    @property
    def status(self) -> str:
        if self.stubs or self.reconcile_interrupted:
            return "untrusted"
        if self.aggregated == 0 and not (self.baseline or self.maintained):
            return "missing"
        return "ok"


async def _one(client, cypher: str):
    res = await _bounded_query(client, cypher)
    rows = getattr(res, "result_set", None) or []
    return rows[0][0] if rows and rows[0] else None


async def reconcile_interrupted(client) -> bool:
    """Two point reads — cheap enough for every projection pass. See :class:`RollupHealth`."""
    reconciling = await _one(client, "MATCH (m:_GVRollupMeta) RETURN m.reconciling")
    if not reconciling:
        return False
    run_start = await _one(client, "MATCH (m:_AggMeta {id: 'singleton'}) RETURN m.runStartMs")
    return not (run_start and int(run_start) > int(reconciling))


async def rollup_health(client) -> RollupHealth:
    """Read a graph's rollup health (a few small reads; the stub count scans the rollup layer
    only). A reconcile's ``reconciling`` flag is cleared by the reconcile that set it, or
    superseded by an aggregation run that STARTED after it (``_AggMeta.runStartMs``) — a run
    that read the graph before the interruption cannot vouch for what was written after."""
    aggregated = int(await _one(client, "MATCH ()-[r:AGGREGATED]->() RETURN count(r)") or 0)
    stubs = int(await _one(
        client, "MATCH ()-[r:AGGREGATED]->() WHERE r.aggKey IS NULL RETURN count(r)") or 0) \
        if aggregated else 0
    baseline = int(await _one(client, "MATCH (m:_AggMeta {id: 'singleton'}) RETURN count(m)") or 0) > 0
    maintained = int(await _one(client, "MATCH (m:_GVRollupMeta) RETURN count(m)") or 0) > 0
    interrupted = await reconcile_interrupted(client)
    return RollupHealth(aggregated=aggregated, stubs=stubs, baseline=baseline,
                        maintained=maintained, reconcile_interrupted=interrupted)


# --- Scan cypher (streamed via SKIP/LIMIT; see docstring on the pagination cost) --- #
# Ordered by the stable ``entityId`` / ``r.id`` so the Postgres keyset stream (also ordered by
# entity_id) and this scan sorted-merge without either side materialising. SKIP/LIMIT re-scans per
# page (O(n²/batch) total) — acceptable at current scale; upgrade to keyset if a graph outgrows it.
# The sorted-merge ASSUMES FalkorDB's string ``ORDER BY`` matches Postgres' ``COLLATE "C"`` (byte /
# code-point) order — true for the ASCII entity ids used in practice; non-ASCII ids whose two orders
# disagree could mis-align the merge and surface false missing/extra (re-run resolves nothing here —
# it needs a keyset upgrade with a shared collation if such ids are ever introduced).
# The ``IS NOT NULL`` guards exclude legacy never-versioned cache entries that lack these ids: a
# null key would break the sorted-merge's id comparison (str vs None). They still surface via count
# drift (``falkor_counts`` counts them), which is the coherent signal for "the cache holds something
# the SoR doesn't".
# The scans carry the DEEP fields too (displayName + labels for nodes; type + confidence + properties
# for edges), so the sorted-merge compares them inline on a matched id — one ordered scan does BOTH
# the id-set coverage AND the field check, O(N+E). (The old design added a SEPARATE per-entity fetch
# — `MATCH (n {urn})` / `MATCH ()-[r {id}]->()` — an UNINDEXED scan PER entity, i.e. O(N²+E²), which
# hung a 60k rebuild.) Nodes ordered by entityId; edges by r.id — the FalkorDB relationship key that
# the id-less MERGE stamps to the LAST writer, so a collapsed parallel edge's surviving r.id AND its
# attributes come from the SAME Postgres edge, and comparing FalkorDB against that Postgres row by id
# is consistent.
_SCAN_NODES = (f"MATCH (n) WHERE {_NOT_DERIVED} AND n.entityId IS NOT NULL "
               "RETURN n.entityId, n.urn, n.displayName, labels(n) ORDER BY n.entityId SKIP $s LIMIT $l")
# Edges RETURN the whole relationship: a customer's key holds an edge's properties ON it as well as
# in the ``r.properties`` bag, and the reader (``_edge_from_row``) decides which are the edge's. Ids
# compare as text, as history holds them (another tool may have written a number).
_SCAN_EDGES = ("MATCH ()-[r]->() WHERE type(r) <> 'AGGREGATED' AND r.id IS NOT NULL "
               "RETURN toString(r.id) AS rid, type(r), properties(r) ORDER BY rid SKIP $s LIMIT $l")

_PG_BATCH = 5000      # keyset page size for the Postgres entity_heads stream


@dataclass
class DriftReport:
    graph_id: str
    falkor_graph_name: Optional[str]
    committed_seq: int
    projected_seq: int
    status: str
    fresh: bool
    pg_nodes: int
    pg_edges: int
    falkor_nodes: int
    falkor_edges: int
    missing_nodes: List[dict]                             # bounded samples {entityId, urn, displayName}
    extra_nodes: List[dict]                               # bounded samples {entityId, urn}
    missing_edges: List[str]                              # bounded entity-id samples
    extra_edges: List[str]                                # bounded entity-id samples
    mismatched: List[dict]                                # deep only: node {entityId, field, pg, falkor}
    edge_mismatched: List[dict]                           # deep only: edge {entityId, field, pg, falkor}
    truncated: bool                                       # drift exceeded sample_limit somewhere
    in_sync: bool
    checked_at: str
    duration_ms: int
    skipped_reason: Optional[str] = None                 # why nothing was compared, if not
    rollups: Optional[dict] = None                        # {status, aggregated, stubs} — see RollupHealth


_SENTINEL = object()


async def _anext(aiter: AsyncIterator) -> Any:
    """``anext`` with a sentinel instead of ``StopAsyncIteration`` (3.9-safe)."""
    try:
        return await aiter.__anext__()
    except StopAsyncIteration:
        return _SENTINEL


async def _merge(pg_iter, fk_iter, pg_key, fk_key):
    """Sorted-merge two ascending streams keyed by the same (byte-ordered) id. Yields
    ``("missing", pg_item)`` for ids only in Postgres (present in the SoR, absent from the cache),
    ``("extra", fk_item)`` for ids only in FalkorDB, and ``("match", (pg_item, fk_item))`` for ids in
    BOTH — so the caller can field-compare a present entity without a second fetch. O(1) state beyond
    the two look-ahead rows — the whole point is to never hold either side's id-set in memory."""
    pg = await _anext(pg_iter)
    fk = await _anext(fk_iter)
    while pg is not _SENTINEL and fk is not _SENTINEL:
        pk, fkk = pg_key(pg), fk_key(fk)
        if pk == fkk:
            yield "match", (pg, fk)
            pg = await _anext(pg_iter)
            fk = await _anext(fk_iter)
        elif pk < fkk:
            yield "missing", pg
            pg = await _anext(pg_iter)
        else:
            yield "extra", fk
            fk = await _anext(fk_iter)
    while pg is not _SENTINEL:
        yield "missing", pg
        pg = await _anext(pg_iter)
    while fk is not _SENTINEL:
        yield "extra", fk
        fk = await _anext(fk_iter)


class ProjectionReconciler:
    """Streams a full-coverage drift report of a graph's FalkorDB cache against Postgres.

    ``session_factory`` is the graphver session scope (``db.graphver_session``); ``client_factory``
    maps a FalkorDB graph name to a query client — the SAME factories the projector/read path use,
    so the reconciler reads exactly what the reader reads.
    """

    def __init__(self, session_factory, client_factory: Callable[[str], object]):
        self._session = session_factory
        self._client = client_factory

    async def reconcile(
        self, graph_id: str, *, deep: bool = False, sample_limit: int = 50
    ) -> DriftReport:
        started = time.monotonic()
        checked_at = datetime.now(timezone.utc).isoformat()
        await effective.refresh()            # updates.readAhead, updates.checkPageSize as saved now

        # Watermark + PG-only counts first — cheap, and the guards below skip the FalkorDB scan
        # entirely when there is nothing to compare against.
        async with self._session() as s:
            graph = await s.get(GraphORM, graph_id)
            ps = await s.get(ProjectionStateORM, graph_id)
            main_id = await self._main_branch_id(s, graph_id) if graph is not None else None
            committed = graph.main_head_commit_seq if graph is not None else 0
            projected = ps.projected_commit_seq if ps is not None else 0
            status = ps.status if ps is not None else "idle"
            name = ps.falkor_graph_name if ps is not None else None
            provider_id = ps.falkor_provider if ps is not None else None
            owned = bool(ps.owns_falkor_graph) if ps is not None else True
            recorded = ps.physical_types if ps is not None else None
            # Collapse-modeled counts (node count + DISTINCT-triple edge count) so the report is
            # apples-to-apples with FalkorDB (which collapses parallel edges) — a parallel-edge graph
            # is NOT reported as a false shortfall / out-of-sync.
            pg_nodes, pg_edges = (
                await pg_live_counts_projectable(s, graph_id, main_id) if main_id is not None else (0, 0)
            )
        fresh = projected >= committed

        def _report(**kw) -> DriftReport:
            base = dict(
                graph_id=graph_id, falkor_graph_name=name, committed_seq=committed,
                projected_seq=projected, status=status, fresh=fresh,
                pg_nodes=pg_nodes, pg_edges=pg_edges,
                falkor_nodes=0, falkor_edges=0,
                missing_nodes=[], extra_nodes=[], missing_edges=[], extra_edges=[],
                mismatched=[], edge_mismatched=[], truncated=False, in_sync=False,
                checked_at=checked_at, duration_ms=int((time.monotonic() - started) * 1000),
                skipped_reason=None,
            )
            base.update(kw)
            return DriftReport(**base)

        # A fork has no FalkorDB copy to compare (a key an earlier release pinned for it is never
        # written again): it reads through its parent's graph.
        if graph is not None and graph.fork_parent_graph_id:
            return _report(skipped_reason="a fork reads through its parent's graph")
        # No REAL FalkorDB target (unpinned: NULL or the synthetic ``gv_<id>`` placeholder nothing
        # reads) — nothing is cached; reads fall back to Postgres. Report PG counts, skip the scan.
        if not name or name == f"gv_{graph_id}":
            return _report(skipped_reason="no projection target")
        # A projection/rebuild is actively catching the cache up — a scan now would flag transient
        # drift that the in-flight pass is about to resolve. Skip until it settles. This guard is
        # evaluated ONCE here, at reconcile start: a projection that begins mid-scan can still shift
        # the SKIP/LIMIT pages under us and surface transient false missing/extra — this is a
        # best-effort operator tool, so re-running the reconcile once the cache is fresh resolves it.
        if status in ("projecting", "rebuilding") and not fresh:
            return _report(skipped_reason="projection in flight")
        # Out of FalkorDB (residency, doc 17): its key was dropped, or is being written again, and
        # its reads are on Postgres meanwhile — a scan would report everything missing.
        if status in ("evicted", "waiting_capacity"):
            return _report(skipped_reason="out of FalkorDB: its reads are on Postgres until it is "
                                          "loaded again")
        if status == "rehydrating":
            return _report(skipped_reason="being loaded into FalkorDB: check again once it is")

        # Factory contract is (name, provider_id=None); a registry-backed factory may
        # resolve the provider asynchronously — await the result when it's awaitable.
        client = self._client(name, provider_id)
        if inspect.isawaitable(client):
            client = await client
        falkor_nodes, falkor_edges = await falkor_counts(client, owned=owned)

        # A customer's graph is compared in its own spelling: recorded, or read from it.
        if owned:
            spelled = None
        elif recorded is not None:
            spelled = spelling(recorded)
        else:
            spelled = spelling(*await graph_spelling(client))
        token = SPELLING.set(spelled)
        try:
            missing_nodes, extra_nodes, mismatched, trunc_n = await self._diff_nodes(
                client, graph_id, main_id, sample_limit, deep)
            # Edge missing/extra BY ID is collapse-noisy — N Postgres edges sharing a
            # (src,type,tgt) triple collapse to ONE FalkorDB relationship, so the collapsed-away ids
            # read as "missing" though the triple is present. Edge COVERAGE is owned by the
            # DISTINCT-triple count compare (``pg_edges == falkor_edges`` below, where ``pg_edges``
            # is the projectable triple count); drop the id samples and keep only the per-edge
            # ATTRIBUTE drift on matched ids.
            _me, _xe, edge_mismatched, trunc_e = await self._diff_edges(
                client, graph_id, main_id, sample_limit, deep)
        except AmbiguousSpelling as exc:          # which spelling is the graph's own is unknown
            return _report(falkor_nodes=falkor_nodes, falkor_edges=falkor_edges,
                           skipped_reason=str(exc))
        finally:
            SPELLING.reset(token)
        truncated = trunc_n or trunc_e

        in_sync = (
            not missing_nodes and not extra_nodes
            and not mismatched and not edge_mismatched
            and pg_nodes == falkor_nodes and pg_edges == falkor_edges
        )
        if not owned:
            # A customer's key may also hold what its other writers put there: kept and flagged
            # (``external_drift``), not out of sync.
            in_sync = (not missing_nodes and not mismatched and not edge_mismatched
                       and falkor_nodes >= pg_nodes and falkor_edges >= pg_edges)
        try:
            health = await rollup_health(client)
            rollups = {"status": health.status, "aggregated": health.aggregated,
                       "stubs": health.stubs}
        except Exception:                                # pragma: no cover - infra
            logger.debug("rollup health unavailable for %s", graph_id, exc_info=True)
            rollups = None
        return _report(
            rollups=rollups,
            falkor_nodes=falkor_nodes, falkor_edges=falkor_edges,
            missing_nodes=missing_nodes, extra_nodes=extra_nodes,
            missing_edges=[], extra_edges=[],
            mismatched=mismatched, edge_mismatched=edge_mismatched,
            truncated=truncated, in_sync=in_sync,
        )

    async def content_drift(
        self, client, graph_id: str, main_id: str, *, deep: bool = True, sample_limit: int = 5
    ) -> Tuple[List[dict], List[dict], List[str], List[str], List[dict], List[dict]]:
        """Guard-free content diff of committed ``main`` against an ALREADY-RESOLVED cache client:
        the id-set diff (nodes + edges) plus, when ``deep``, the per-node field check
        (entityId / displayName / entityType-label) AND the per-edge attribute check
        (edgeType / confidence / properties). Returns ``(missing_nodes, extra_nodes,
        missing_edges, extra_edges, node_mismatched, edge_mismatched)``.

        Unlike :meth:`reconcile`, this takes the client directly and skips the watermark /
        in-flight guards — the projector's inline full-seed verify calls it while it still holds
        the graph mid-rebuild (status ``rebuilding``, ``fresh`` still false), where those guards
        would otherwise short-circuit. ``sample_limit`` bounds only the reported samples, not the
        (full) scan, so any drift is detected."""
        missing_n, extra_n, node_mm, _ = await self._diff_nodes(
            client, graph_id, main_id, sample_limit, deep)
        _me, _xe, edge_mm, _ = await self._diff_edges(
            client, graph_id, main_id, sample_limit, deep)
        # Edge missing/extra BY ID is collapse-noisy — parallel edges share ONE FalkorDB relationship,
        # so the collapsed-away ids read as "missing" though the triple is present. Edge COVERAGE is
        # owned by the DISTINCT-triple count verify (run before this), so drop the edge id samples and
        # keep only the per-edge ATTRIBUTE drift (type/confidence/properties) on matched ids.
        return missing_n, extra_n, [], [], node_mm, edge_mm

    # ------------------------------------------------------------------ #
    # Streams                                                            #
    # ------------------------------------------------------------------ #
    async def _main_branch_id(self, s, graph_id: str) -> Optional[str]:
        return (await s.execute(
            select(BranchORM.id).where(
                BranchORM.graph_id == graph_id, BranchORM.kind == "main")
        )).scalar_one_or_none()

    async def _stream_pg_nodes(self, graph_id: str, branch_id: str):
        """Ascending stream of live ``main`` nodes as ``{entityId, urn, entityType, displayName}``.

        Keyset-paginated on ``entity_id`` under ``COLLATE "C"`` (byte order) so the ordering
        matches FalkorDB's lexicographic scan for the sorted-merge. ``urn`` is the FalkorDB KEY:
        the committed urn, or the ``gv:<entity_id>`` fallback the projector keys manual nodes by.
        The head payload comes from the version row the ``entity_heads`` pointer names (join on
        ``head_version_id``) — never ``materialize_state``. O(batch) memory (two pages while the next
        is read ahead, ``updates.readAhead``), short session per page."""
        async def pages():
            cursor = ""
            while True:
                async with self._session() as s:
                    rows = (await s.execute(
                        select(
                            EntityHeadORM.entity_id, NodeVersionORM.urn,
                            NodeVersionORM.entity_type, NodeVersionORM.display_name,
                        ).join(
                            NodeVersionORM,
                            (NodeVersionORM.graph_id == EntityHeadORM.graph_id)
                            & (NodeVersionORM.id == EntityHeadORM.head_version_id),
                        ).where(
                            EntityHeadORM.graph_id == graph_id,
                            EntityHeadORM.branch_id == branch_id,
                            EntityHeadORM.entity_kind == "node",
                            EntityHeadORM.is_tombstone.is_(False),
                            EntityHeadORM.entity_id.collate("C") > cursor,
                        ).order_by(EntityHeadORM.entity_id.collate("C")).limit(_PG_BATCH)
                    )).all()
                yield rows
                if len(rows) < _PG_BATCH:
                    return
                cursor = rows[-1][0]

        read_ahead = effective.value("updates.readAhead")
        async with contextlib.aclosing(ahead(pages(), read_ahead)) as read:
            async for rows in read:
                for eid, urn, etype, dname in rows:
                    yield {"entityId": eid, "urn": urn or f"gv:{eid}",
                           "entityType": etype, "displayName": dname}

    async def _stream_pg_edges(self, graph_id: str, branch_id: str):
        """Ascending (``COLLATE "C"``) stream of live ``main`` edges as
        ``{entityId, edgeType, confidence, properties}``, read from the head ``edge_versions``
        payload the ``entity_heads`` pointer names — the SAME source the projector serialised into
        the cache, so the deep check compares the cache against exactly what SHOULD have been
        written. Confidence/edgeType/properties are taken from the payload (not the denormalised
        columns) because ``_edge_item`` writes ``r.confidence = payload['confidence']`` and the
        payload's properties (natively within the name budget, the rest in ``r.properties``). Its
        next page is read while this one is merged (``updates.readAhead``)."""
        async def pages():
            cursor = ""
            while True:
                async with self._session() as s:
                    rows = (await s.execute(
                        select(EntityHeadORM.entity_id, EdgeVersionORM.payload).join(
                            EdgeVersionORM,
                            (EdgeVersionORM.graph_id == EntityHeadORM.graph_id)
                            & (EdgeVersionORM.id == EntityHeadORM.head_version_id),
                        ).where(
                            EntityHeadORM.graph_id == graph_id,
                            EntityHeadORM.branch_id == branch_id,
                            EntityHeadORM.entity_kind == "edge",
                            EntityHeadORM.is_tombstone.is_(False),
                            EntityHeadORM.entity_id.collate("C") > cursor,
                        ).order_by(EntityHeadORM.entity_id.collate("C")).limit(_PG_BATCH)
                    )).all()
                yield rows
                if len(rows) < _PG_BATCH:
                    return
                cursor = rows[-1][0]

        read_ahead = effective.value("updates.readAhead")
        async with contextlib.aclosing(ahead(pages(), read_ahead)) as read:
            async for rows in read:
                for eid, payload in rows:
                    p = payload or {}
                    yield {"entityId": eid, "edgeType": p.get("edgeType"),
                           "confidence": p.get("confidence"),
                           "properties": p.get("properties") or {}}

    async def _scan_falkor(self, client, cypher: str):
        """Ascending stream of a FalkorDB scan's rows via SKIP/LIMIT paging (O(page) memory), a
        page of ``updates.checkPageSize`` rows: each page sorts the whole graph again. The next
        page is read while this one is merged (``updates.readAhead``)."""
        async def pages():
            skip, page = 0, effective.value("updates.checkPageSize")
            while True:
                res = await _bounded_query(client, cypher, params={"s": skip, "l": page})
                rows = getattr(res, "result_set", None) or []
                yield rows
                if len(rows) < page:
                    return
                skip += page

        read_ahead = effective.value("updates.readAhead")
        async with contextlib.aclosing(ahead(pages(), read_ahead)) as read:
            async for rows in read:
                for row in rows:
                    yield row

    # ------------------------------------------------------------------ #
    # Diff levels — ONE ordered scan per entity type does coverage AND    #
    # (when deep) the field check, on a matched id — no per-entity fetch. #
    # ------------------------------------------------------------------ #
    async def _diff_nodes(self, client, graph_id, branch_id, sample_limit, deep=False):
        """Sorted-merge live ``main`` nodes against the cache scan: ids only-in-PG (missing) /
        only-in-Falkor (extra), and — when ``deep`` — displayName / entityType-label drift on a
        matched id. Everything comes from the single ordered ``_SCAN_NODES`` (which now RETURNs
        displayName + labels), so there is no separate per-node fetch."""
        missing, extra, mismatched = [], [], []
        truncated = False
        merge = _merge(
            self._stream_pg_nodes(graph_id, branch_id),
            self._scan_falkor(client, _SCAN_NODES),
            pg_key=lambda n: n["entityId"], fk_key=lambda r: r[0],
        )
        async for kind, item in merge:
            if kind == "missing":
                if len(missing) < sample_limit:
                    missing.append({"entityId": item["entityId"], "urn": item["urn"],
                                    "displayName": item["displayName"]})
                else:
                    truncated = True
            elif kind == "extra":
                if len(extra) < sample_limit:
                    extra.append({"entityId": item[0], "urn": item[1]})
                else:
                    truncated = True
            elif deep:                                   # ("match", (pg, fk)); fk = [eid, urn, dname, labels]
                pg, fk = item
                for fname, pg_val, fk_val in _field_mismatches(pg, fk[0], fk[2], list(fk[3] or [])):
                    if len(mismatched) < sample_limit:
                        mismatched.append({"entityId": pg["entityId"], "field": fname,
                                           "pg": pg_val, "falkor": fk_val})
                    else:
                        truncated = True
        return missing, extra, mismatched, truncated

    async def _diff_edges(self, client, graph_id, branch_id, sample_limit, deep=False):
        """Sorted-merge live ``main`` edges against the cache scan BY ``r.id``: missing / extra ids,
        and — when ``deep`` — edgeType / confidence / properties drift on a matched id, all from the
        single ordered ``_SCAN_EDGES`` (which now RETURNs type + confidence + properties).

        Parallel edges (same (src,type,tgt) triple, different ids) COLLAPSE to one FalkorDB
        relationship whose ``r.id`` is the last writer, so the collapsed-away ids surface here as
        ``missing``. That id-level 'missing' is NOT edge loss — the triple is present — which is why
        edge COVERAGE is owned by the DISTINCT-triple count verify and :meth:`content_drift` drops the
        edge missing/extra samples, keeping only the attribute drift. The matched id's FalkorDB
        attributes AND its ``r.id`` were both stamped from the SAME Postgres edge (the last writer), so
        comparing FalkorDB against that Postgres row by id is collapse-consistent."""
        missing, extra, mismatched = [], [], []
        truncated = False
        merge = _merge(
            self._stream_pg_edges(graph_id, branch_id),
            self._scan_falkor(client, _SCAN_EDGES),
            pg_key=lambda e: e["entityId"], fk_key=lambda r: r[0],
        )
        async for kind, item in merge:
            if kind == "missing":
                if len(missing) < sample_limit:
                    missing.append(item["entityId"])
                else:
                    truncated = True
            elif kind == "extra":
                if len(extra) < sample_limit:
                    extra.append(item[0])
                else:
                    truncated = True
            elif deep:                                   # ("match", (pg, fk)); fk = [r.id, type, properties(r)]
                pg, fk = item
                edge = _edge_from_row("", "", fk[1], dict(fk[2] or {}))
                for fname, pg_val, fk_val in _edge_field_mismatches(pg, fk[1], edge.confidence,
                                                                    edge.properties):
                    if len(mismatched) < sample_limit:
                        mismatched.append({"entityId": pg["entityId"], "field": fname,
                                           "pg": pg_val, "falkor": fk_val})
                    else:
                        truncated = True
        return missing, extra, mismatched, truncated


def _field_mismatches(pg_node: dict, f_eid, f_dname, f_labels) -> List[tuple]:
    """The ``(field, pg_value, falkor_value)`` triples where a cached node disagrees with its
    Postgres head payload — comparing the SAME derivations the projector wrote (empty-string
    normalised ``displayName``; sanitised ``entityType`` label, in the graph's spelling)."""
    out: List[tuple] = []
    if pg_node["entityId"] != f_eid:
        out.append(("entityId", pg_node["entityId"], f_eid))
    if (pg_node["displayName"] or "") != (f_dname or ""):
        out.append(("displayName", pg_node["displayName"], f_dname))
    pg_label = spelled_label(pg_node["entityType"])
    if pg_label not in f_labels:
        out.append(("entityType", pg_label, f_labels))
    return out


def _edge_field_mismatches(pg_edge: dict, f_type, f_conf, f_props) -> List[tuple]:
    """The ``(field, pg_value, falkor_value)`` triples where a cached edge disagrees with its
    committed-``main`` payload — comparing the SAME derivations the projector wrote: the sanitised
    ``edgeType`` label in the graph's spelling (``spelled_type``), the top-level ``confidence``
    scalar, and the JSON-serialised nested ``properties``."""
    out: List[tuple] = []
    pg_type = spelled_type(pg_edge["edgeType"])
    if pg_type != f_type:
        out.append(("edgeType", pg_type, f_type))
    if not _conf_equal(pg_edge["confidence"], f_conf):
        out.append(("confidence", pg_edge["confidence"], f_conf))
    if (pg_edge["properties"] or {}) != _parse_props(f_props):
        out.append(("properties", pg_edge["properties"], f_props))
    return out


def _conf_equal(a, b) -> bool:
    """Confidence equality tolerant of float representation. ``None`` (edge carries no confidence)
    equals only ``None``; two numbers compare within a tiny epsilon (the cache round-trips a double,
    so a drift is a real value change, not a rounding artefact)."""
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    try:
        return abs(float(a) - float(b)) <= 1e-9
    except (TypeError, ValueError):
        return a == b


def _parse_props(f_props) -> dict:
    """The cache stores edge ``properties`` as a JSON string (``json.dumps(... or {})``); parse it
    back to a dict for comparison, tolerating a legacy native value or an unparseable residual."""
    if isinstance(f_props, str):
        try:
            return json.loads(f_props or "{}")
        except (ValueError, TypeError):
            return {}
    return f_props or {}
