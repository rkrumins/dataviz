"""A branch of the versioned store, exposed as one ordinary ``GraphDataProvider``.

The journey-breaking gap was that the normal graph endpoints only ever saw ``main`` — a user
could view, but not actually *work in*, a draft. This makes a single branch a first-class graph
provider: the same ``ContextEngine`` and the same ``/graph`` endpoints serve it, gated only by
``branchId``. Reads compose the shared ``main`` base + the branch's overlay; writes are recorded
as audited commits on the branch via ``apply_ops``. Nothing about the read/write *stack* changes
for a draft — only which provider the engine resolves. ``main`` keeps using FalkorDB (the fast
projection); a branch (and as-of reads) use this, bounded Postgres, never a per-draft FalkorDB
graph.

So the full draft journey — open it, view it, edit it through ``/nodes/create`` / ``/edges`` /
``/save``, read your writes — is the normal graph API with ``branchId`` set, not a separate
versioning surface. Containment/lineage edge-type sets are passed in by the engine (resolved from
the data source's ontology, shared by every branch), so this object needs no ontology access.

Writes translate the provider's node/edge models into versioning ops and commit them to this
branch; reads then see them composed over the base. An as-of view is a historical snapshot and is
therefore read-only.
"""
from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional

from backend.app.providers import write_batch
from backend.common.interfaces.provider import resolve_identities_by_query
from backend.common.property_patch import apply_patch
from backend.common.models.graph import (
    AggregatedEdgeInfo, AggregatedEdgeResult, ChildrenWithEdgesResult, EdgeQuery, EdgeTypeSummary, EntityTypeSummary,
    GraphEdge, GraphNode, GraphSchemaStats, NodePage, NodeQuery, TagSummary, TopLevelNodesResult,
    TraceClosureResult, TraceFocus, TraceResult,
)


#: Bound on the derived-rollup containment descent (see
#: ``get_aggregated_edges_between``). A branch is draft-scale, so this is a
#: runaway guard, not a paging scheme — when it bites, the answer is
#: reported ``truncated``/``stale`` rather than quietly returned short. The
#: descent has no hop bound: a deep but narrow tree is small, and the scope
#: set already stops a containment cycle.
_DERIVE_SCOPE_CAP = 20_000

#: Surfaced verbatim as the 501 body, so it is product copy: what
#: happened and that waiting fixes it — no provider names, no internals.
_NO_DEEP_SEARCH = (
    "Search isn't available while the published graph is catching up — "
    "try again in a moment."
)


class SearchCatchingUp(NotImplementedError):
    """Deep search refused because FalkorDB can't serve the published graph yet: a first load, a
    copy still catching up, a move. Waiting fixes it, so the counts route answers 503 with
    Retry-After (``graph._map_not_implemented``); every other route answers 501, as before."""
#: The same, for a fork's ``main``, which no FalkorDB graph of its own backs.
FORK_NO_DEEP_SEARCH = (
    "Search reads a graph's own published store, and a fork reads through its parent. "
    "Search the parent, or browse the fork's data in the canvas."
)


#: What a search answered by name says on its page (:meth:`VersionedBranchProvider._by_name`):
#: product copy, as the 501's.
POSTGRES_SEARCH_NOTE = (
    "While this graph loads, search finds names that start with your text, and exact names. "
    "Matches inside names, descriptions and properties come back once it has loaded."
)
#: A search answered by name pages on from its last row, ``[lowercased name, id, hits before]``.
_BY_NAME_CURSOR = "~byname:"
#: How many found nodes a search answered by name reads a request, at most: a view's bounds may
#: leave few of them, and the next page reads on from where it stopped.
_BY_NAME_READ = 5_000
#: Up to this many nodes in a container a search is inside (or on screen), a search answered by
#: name is searched among them, found a level at a time, rather than through every name: complete
#: on one page, however few of the graph's names they are. Past it, every name is walked.
_BY_NAME_AMONG = 5_000


def _quick_search(query):
    """The search box's own search — one text condition on a name, or on everything, perhaps inside
    a container (``quickPredicate.ts``) — as ``(text, inside)``; ``None`` for anything else."""
    from backend.common.models.search import (DescendantOfPredicate, GroupPredicate, SearchQuery,
                                              TextPredicate)
    if not isinstance(query, SearchQuery):
        return None
    pred = query.predicate
    leaves = pred.children if isinstance(pred, GroupPredicate) and pred.op == "and" else [pred]
    texts = [p for p in leaves if isinstance(p, TextPredicate)]
    inside = [p for p in leaves if isinstance(p, DescendantOfPredicate)]
    opts = query.options
    if (len(texts) != 1 or len(inside) > 1 or len(texts) + len(inside) != len(leaves)
            or opts.results not in ("hits", "both") or opts.sort != "relevance"
            or opts.sort_property):
        return None
    text = texts[0]
    if (text.target not in ("any", "name") or text.match not in ("substring", "prefix", "exact")
            or text.case_sensitive or text.property_key or (inside and inside[0].refs)):
        return None
    return text, (inside[0] if inside else None)


def _by_label(counts: Dict[Optional[str], int], untyped: str) -> Dict[str, int]:
    """Type counts keyed as the projector labels them (``_sanitize_label(type or untyped)``)."""
    from .falkordb_provider import _sanitize_label
    out: Dict[str, int] = {}
    for typ, n in counts.items():
        lbl = _sanitize_label(typ or untyped)
        out[lbl] = out.get(lbl, 0) + n
    return out


def _node_payload(node: GraphNode) -> dict:
    return node.model_dump(by_alias=True, exclude_none=True)


def _edge_payload(edge: GraphEdge) -> dict:
    p: Dict[str, Any] = {"edgeType": edge.edge_type,
                         "sourceEntityId": edge.source_urn, "targetEntityId": edge.target_urn}
    if edge.confidence is not None:
        p["confidence"] = edge.confidence
    if edge.properties:
        p["properties"] = edge.properties
    return p


class VersionedBranchProvider:
    """A ``GraphDataProvider`` over one ``(graph_id, branch_id[, as_of_seq])`` — reads compose
    base + overlay, writes commit to the branch via ``apply_ops`` (as-of views are read-only)."""

    def __init__(self, svc, *, graph_id: str, branch_id: str,
                 actor: Optional[str] = None, as_of_seq: Optional[int] = None,
                 deep_search_gap: str = _NO_DEEP_SEARCH, read_svc=None,
                 read_ns: Optional[str] = None, search_base=None):
        self._svc = svc
        # Reads go through ``read_svc`` when given: ContextEngine's, whose sessions are bounded
        # (db.bounded_read_sessions) so a large graph read from Postgres can't take the pool.
        # Writes keep ``svc``.
        self._read = read_svc or svc
        self._gid = graph_id
        self._branch = branch_id
        self._actor = actor or "system"
        self._as_of = as_of_seq
        # Why deep search can't run here, as the 501 says it (a fork's main: FORK_NO_DEEP_SEARCH).
        self._deep_search_gap = deep_search_gap
        # A draft too large to overlay is read here (ContextEngine): ``read_ns`` names the version
        # of it every cached answer is keyed by (``physical_graph_id``), and its search runs on
        # ``search_base``, main's reader, as an overlay's does on its base.
        self._read_ns = read_ns
        self._search_base = search_base
        # Containment edge types, pushed in by ContextEngine._resolve_ontology (the same
        # push-down FalkorDB uses) — the structural input for the top-level/orphan read.
        self._containment_types: List[str] = []

    def set_containment_edge_types(self, edge_types, from_ontology: bool = False) -> None:
        self._containment_types = list(edge_types or [])

    @property
    def name(self) -> str:
        suffix = f"@{self._as_of}" if self._as_of is not None else ""
        return f"versioned-branch[{self._gid}:{self._branch}{suffix}]"

    # ---- reads: bounded Postgres over base + overlay -------------------- #
    async def get_node(self, urn: str) -> Optional[GraphNode]:
        held = write_batch.node(urn)                     # made earlier in this request's batch
        if held is not None:
            return held
        d = await self._read.get_node_from_state(
            graph_id=self._gid, branch_id=self._branch, as_of_seq=self._as_of, urn=urn,
            containment_edge_types=self._containment_types)
        return GraphNode(**d) if d else None

    async def get_nodes(self, query: NodeQuery) -> List[GraphNode]:
        # Pass the (engine-resolved) containment types so the draft read computes childCount,
        # exactly as FalkorDB does for main — without it, draft nodes lose their expand chevron.
        rows = await self._read.get_nodes_from_state(
            graph_id=self._gid, branch_id=self._branch, as_of_seq=self._as_of,
            urns=query.urns, entity_types=query.entity_types, search_query=query.search_query,
            limit=query.limit or 100, offset=query.offset or 0,
            containment_edge_types=self._containment_types,
            include_child_count=getattr(query, "include_child_count", True))
        return [GraphNode(**d) for d in rows]

    async def resolve_identities(self, urns: List[str]) -> Dict[str, Optional[Dict[str, Any]]]:
        """Which ``urns`` exist on this branch, and as what: the three states of
        ``GraphDataProvider.resolve_identities`` (found / absent / left out when its lookup
        failed), from bounded ``get_nodes`` reads. This class doesn't inherit that default, and
        without it every view checked against a version-controlled data source came back
        "couldn't be checked"."""
        return await resolve_identities_by_query(self, urns)

    async def get_nodes_page(self, query: NodeQuery) -> NodePage:
        # Same probe as the interface default (this class doesn't inherit it):
        # one row past the page says exactly whether another follows.
        limit = query.limit or 100
        offset = query.offset or 0
        rows = await self.get_nodes(query.model_copy(update={"limit": limit + 1}))
        page = rows[:limit]
        return NodePage(nodes=page, hasMore=len(rows) > limit, nextOffset=offset + len(page))

    async def search_nodes(self, query: str, limit: int = 10, offset: int = 0) -> List[GraphNode]:
        rows = await self._read.search_from_state(
            graph_id=self._gid, branch_id=self._branch, as_of_seq=self._as_of,
            query=query, limit=limit)
        return [GraphNode(**d) for d in rows]

    async def get_edges(self, query: EdgeQuery) -> List[GraphEdge]:
        rows = await self._read.get_edges_from_state(
            graph_id=self._gid, branch_id=self._branch, as_of_seq=self._as_of,
            source_urns=query.source_urns, target_urns=query.target_urns,
            any_urns=query.any_urns, edge_types=query.edge_types,
            min_confidence=query.min_confidence,
            limit=query.limit or 100, offset=query.offset or 0)
        return [GraphEdge(**d) for d in rows]

    # `sort_direction` is accepted for interface parity; the Postgres state
    # reads keep their native (asc) window order, so a desc request re-sorts
    # the returned PAGE in Python. Exact for parents whose children fit one
    # page (the common case on this as-of/audit path); a partially-paged desc
    # window is best-effort.
    @staticmethod
    def _page_resort(nodes: list, sort_direction: str) -> list:
        if sort_direction != "desc":
            return nodes
        return sorted(nodes, key=lambda n: ((n.display_name or ""), n.urn), reverse=True)

    async def get_children_with_edges(
        self, parent_urn: str, edge_types: Optional[List[str]] = None,
        lineage_edge_types: Optional[List[str]] = None, search_query: Optional[str] = None,
        offset: int = 0, limit: int = 100, include_lineage_edges: bool = True,
        sort_property: Optional[str] = "displayName", cursor: Optional[str] = None,
        sort_direction: str = "asc", lineage_scope: str = "page",
    ) -> ChildrenWithEdgesResult:
        # Pages by OFFSET (the cursor is not an input here) — which is why paging
        # clients send both: FalkorDB takes the cursor, this path the offset.
        d = await self._read.get_children_with_edges_from_state(
            graph_id=self._gid, branch_id=self._branch, as_of_seq=self._as_of,
            parent_urn=parent_urn, containment_edge_types=edge_types or [],
            lineage_edge_types=lineage_edge_types, include_lineage_edges=include_lineage_edges,
            limit=limit, offset=offset, lineage_scope=lineage_scope)
        result = ChildrenWithEdgesResult(**d)
        if sort_direction == "desc":
            result.children = self._page_resort(result.children, sort_direction)
        return result

    async def get_children(
        self, parent_urn: str, entity_types: Optional[List[str]] = None,
        edge_types: Optional[List[str]] = None, search_query: Optional[str] = None,
        offset: int = 0, limit: int = 100, sort_property: Optional[str] = "displayName",
        cursor: Optional[str] = None, sort_direction: str = "asc",
    ) -> List[GraphNode]:
        d = await self._read.get_children_with_edges_from_state(
            graph_id=self._gid, branch_id=self._branch, as_of_seq=self._as_of,
            parent_urn=parent_urn, containment_edge_types=edge_types or [],
            include_lineage_edges=False, limit=limit, offset=offset)
        return self._page_resort([GraphNode(**c) for c in d["children"]], sort_direction)

    async def get_top_level_or_orphan_nodes(
        self, *, root_entity_types: Optional[List[str]] = None,
        entity_types: Optional[List[str]] = None, search_query: Optional[str] = None,
        limit: int = 100, cursor: Optional[str] = None, include_child_count: bool = True,
        sort_direction: str = "asc",
    ) -> TopLevelNodesResult:
        d = await self._read.top_level_from_state(
            graph_id=self._gid, branch_id=self._branch, as_of_seq=self._as_of,
            containment_edge_types=self._containment_types,
            root_entity_types=root_entity_types, entity_types=entity_types,
            search_query=search_query, limit=limit, cursor=cursor,
            include_child_count=include_child_count)
        result = TopLevelNodesResult(**d)
        if sort_direction == "desc":
            result.nodes = self._page_resort(result.nodes, sort_direction)
        return result

    async def trace_at_level(
        self, urn: str, level: int, upstream_depth: int, downstream_depth: int,
        lineage_edge_types: List[str], containment_edge_types: List[str],
        max_nodes: int, timeout_ms: int, include_containment_edges: bool = False,
        include_inherited_lineage: bool = True,
    ) -> TraceResult:
        d = await self._read.trace_from_state(
            graph_id=self._gid, branch_id=self._branch, as_of_seq=self._as_of,
            urn=urn, level=level, upstream_depth=upstream_depth, downstream_depth=downstream_depth,
            lineage_edge_types=lineage_edge_types, containment_edge_types=containment_edge_types,
            max_nodes=max_nodes, include_containment_edges=include_containment_edges)
        return TraceResult(**d)

    async def trace_closure(
        self, urn: str, upstream_depth: int, downstream_depth: int,
        lineage_edge_types: List[str], containment_edge_types: List[str],
        max_nodes: int, timeout_ms: int,
        seed_urns: Optional[List[str]] = None,
        exclude_urns: Optional[List[str]] = None,
        after_cursor: Optional[str] = None,
        seed_cursor: Optional[str] = None,
    ) -> TraceClosureResult:
        """The closure walk over this branch's state (2026-08-20 — closes the
        501 that made the Lens and the native canvas trace structurally dead
        on every versioned source).

        One bounded, honest walk: a draft is draft-scale, so the whole flow
        ships in one response — no cursors are ever issued (the client's
        walk driver sees empty frontiers and reads the response as
        exhausted), and the ``max_nodes`` cap is said out loud via
        ``truncated``. Containment ancestor chains ship for nesting, exactly
        as the FalkorDB closure does.
        """
        def _empty(reason: Optional[str] = None) -> TraceClosureResult:
            return TraceClosureResult(
                nodes=[], edges=[], containmentEdges=[],
                upstreamUrns=set(), downstreamUrns=set(),
                focus=TraceFocus(urn=urn, level=0, entityType=""),
                effectiveLevel=0, isInherited=False, inheritedFromUrn=None,
                truncated=reason is not None, truncationReason=reason,
                frontierUp=[], frontierDown=[],
                seedTruncated=False, seedCursor=None,
            )

        # This provider never ISSUES cursors — an arriving continuation (a
        # client bug or a cross-provider cache echo) gets a safe empty page
        # rather than an error or a duplicate walk.
        if after_cursor or seed_cursor:
            return _empty()

        ltypes = [t for t in (lineage_edge_types or []) if t]
        ctypes = [t for t in (containment_edge_types or []) if t]
        if not ltypes:
            return _empty()

        chunk = 200
        hop_bound = 16

        async def _edges(*, sources: Optional[List[str]] = None,
                         targets: Optional[List[str]] = None,
                         types: List[str]) -> List[GraphEdge]:
            urns_list = sources if sources is not None else (targets or [])
            out: List[GraphEdge] = []
            for i in range(0, len(urns_list), chunk):
                batch = urns_list[i:i + chunk]
                out.extend(await self.get_edges(EdgeQuery(
                    source_urns=batch if sources is not None else None,
                    target_urns=batch if targets is not None else None,
                    edge_types=types, limit=max(1, max_nodes) * 4,
                )))
            return out

        # ── Seeds: the walk starts at whatever grain carries lineage — the
        # explicit seeds (or the focus) plus their containment descendants.
        seeds = set(seed_urns or [urn])
        seeds.add(urn)
        if ctypes:
            frontier = list(seeds)
            for _ in range(hop_bound):
                if not frontier or len(seeds) >= max_nodes:
                    break
                kids = await _edges(sources=frontier, types=ctypes)
                frontier = [e.target_urn for e in kids if e.target_urn not in seeds]
                seeds.update(frontier)

        # ── Lineage BFS, per-direction depths, capped at max_nodes.
        discovered = set(seeds)
        upstream_urns: set = set()
        downstream_urns: set = set()
        edges_by_id: Dict[str, GraphEdge] = {}
        truncation: Optional[str] = None
        up_frontier, down_frontier = list(seeds), list(seeds)
        for hop in range(1, max(upstream_depth, downstream_depth) + 1):
            if truncation or (not up_frontier and not down_frontier):
                break
            next_up: List[str] = []
            next_down: List[str] = []
            if hop <= upstream_depth and up_frontier:
                for e in await _edges(targets=up_frontier, types=ltypes):
                    edges_by_id[e.id] = e
                    if e.source_urn in discovered:
                        continue
                    if len(discovered) >= max_nodes:
                        truncation = "max_nodes"
                        break
                    discovered.add(e.source_urn)
                    upstream_urns.add(e.source_urn)
                    next_up.append(e.source_urn)
            if not truncation and hop <= downstream_depth and down_frontier:
                for e in await _edges(sources=down_frontier, types=ltypes):
                    edges_by_id[e.id] = e
                    if e.target_urn in discovered:
                        continue
                    if len(discovered) >= max_nodes:
                        truncation = "max_nodes"
                        break
                    discovered.add(e.target_urn)
                    downstream_urns.add(e.target_urn)
                    next_down.append(e.target_urn)
            up_frontier, down_frontier = next_up, next_down

        # Only edges whose BOTH endpoints were kept ship — a capped walk
        # must not carry hops into nodes it never delivered.
        edges = [e for e in edges_by_id.values()
                 if e.source_urn in discovered and e.target_urn in discovered]

        # ── Containment ancestor chains for every participant (nesting).
        containment_by_id: Dict[str, GraphEdge] = {}
        ancestor_urns: set = set()
        if ctypes:
            batch = list(discovered)
            seen_anc = set(discovered)
            for _ in range(hop_bound):
                if not batch:
                    break
                nxt: List[str] = []
                for e in await _edges(targets=batch, types=ctypes):
                    containment_by_id[e.id] = e
                    if e.source_urn not in seen_anc:
                        seen_anc.add(e.source_urn)
                        ancestor_urns.add(e.source_urn)
                        nxt.append(e.source_urn)
                batch = nxt

        # ── Hydrate. `exclude_urns` governs re-SHIPPING only (never where
        # the walk starts); the focus itself always ships.
        excluded = set(exclude_urns or [])
        excluded.discard(urn)
        ship = [u for u in (discovered | ancestor_urns) if u not in excluded]
        nodes: List[GraphNode] = []
        for i in range(0, len(ship), chunk):
            nodes.extend(await self.get_nodes(NodeQuery(urns=ship[i:i + chunk], limit=chunk)))
        focus_type = next((n.entity_type for n in nodes if n.urn == urn), "") or ""

        return TraceClosureResult(
            nodes=nodes,
            edges=edges,
            containmentEdges=list(containment_by_id.values()),
            upstreamUrns=upstream_urns,
            downstreamUrns=downstream_urns,
            focus=TraceFocus(urn=urn, level=0, entityType=focus_type),
            effectiveLevel=0, isInherited=False, inheritedFromUrn=None,
            truncated=truncation is not None,
            truncationReason=truncation,
            frontierUp=[], frontierDown=[],
            seedTruncated=False, seedCursor=None,
        )

    async def expand_aggregated(
        self, source_urn: str, target_urn: str, next_level: Optional[int],
        lineage_edge_types: List[str], containment_edge_types: List[str],
        max_nodes: int, timeout_ms: int, use_raw_edges: bool = False,
        include_containment_edges: bool = False,
        drill_anchor: Optional[str] = None,
    ) -> TraceResult:
        # `drill_anchor` is accepted for contract parity and ignored: a
        # branch state replays raw edges rather than reading AGGREGATED
        # cells, so there is no pair collection to make asymmetric.
        d = await self._read.expand_from_state(
            graph_id=self._gid, branch_id=self._branch, as_of_seq=self._as_of,
            source_urn=source_urn, target_urn=target_urn, next_level=next_level,
            lineage_edge_types=lineage_edge_types, containment_edge_types=containment_edge_types,
            max_nodes=max_nodes, include_containment_edges=include_containment_edges)
        return TraceResult(**d)

    async def get_aggregated_edges_between(
        self, source_urns: List[str], target_urns: Optional[List[str]],
        granularity: Any, containment_edges: List[str], lineage_edges: List[str],
        *, timeout: Optional[float] = None,
    ) -> AggregatedEdgeResult:
        """Roll-ups DERIVED from this branch's own committed state.

        This used to return an unconditional empty result, reasoning that ``:AGGREGATED``
        is a published-``main`` FalkorDB artifact a branch has none of, and that the canvas
        "still renders from raw edges". It does not, and cannot: ``get_children_with_edges``
        carries only the lineage BETWEEN a container's children, so this call is the ONLY
        channel by which lineage from OUTSIDE a container reaches the children an expand
        just revealed. Answering ``[]`` drew four dashboards with no wires into them — and,
        because nothing was dropped, nothing said so. That is what a data source whose
        projection watermark had fallen behind (``projected_commit_seq <
        main_head_commit_seq`` routes MAIN reads here too) looked like live.

        A rollup is a pure function of two relations this provider already reads from
        Postgres — containment and raw lineage — so derive it instead of declaring it
        absent: descend containment from the asked-about set, take the raw lineage inside
        that scope, and roll each edge up the cross-product of both endpoints' ancestor
        chains (``common.providers.pair_rules`` — the same rule the FalkorDB pipeline
        materialises and the projector mirrors, so a branch and a fresh main answer alike).
        With a collapsed source and an expanded container that is one cell per visible
        child, plus the coarse container cell the canvas stamps ``isDelegated`` so it does
        not double-draw over them.

        Bounded, and honest about it: the descent stops at ``_DERIVE_SCOPE_CAP`` nodes —
        and a single edge read stops at that same cap — and either says
        ``truncated``/``stale`` with the bound that bit as the reason, never a short
        answer that reads as a complete one, which was the whole defect.

        One side may be left open, as on the FalkorDB reader: no targets asks for
        every flow out of the sources, no sources for every flow into the targets
        (selecting a collapsed container asks both). No targets used to mean "the
        sources themselves", which answered a selected container nothing and marked
        it complete. The open side is not descended: its far end is named as the
        flow's own end, and the canvas places it through its chain."""
        from backend.common.providers.pair_rules import ancestor_closure, cube_pairs

        srcs = [u for u in (source_urns or []) if u]
        tgts = [u for u in (target_urns or []) if u]
        # AGGREGATED is the derived layer itself: publishing a draft can commit
        # materialised rollups into the version log, and replaying those as raw
        # lineage would count every flow twice.
        ltypes = [t for t in (lineage_edges or []) if t and t != "AGGREGATED"]
        if not (srcs or tgts) or not ltypes:
            return AggregatedEdgeResult(aggregatedEdges=[], totalSourceEdges=0)
        ctypes = [t for t in (containment_edges or []) if t]

        chunk = 200
        # Which bound bit, if any — the whole answer's honesty in one variable:
        # it is the `truncated`/`stale` flags AND the reason on the wire.
        bound: Optional[str] = None

        async def _edges(urns: List[str], types: List[str], *, into: bool = False) -> List[GraphEdge]:
            nonlocal bound
            out: List[GraphEdge] = []
            for i in range(0, len(urns), chunk):
                part = urns[i:i + chunk]
                rows = await self.get_edges(EdgeQuery(
                    **({"target_urns": part} if into else {"source_urns": part}),
                    edge_types=types, limit=_DERIVE_SCOPE_CAP))
                # A chunk that comes back AT the limit dropped edges we will
                # never see, so everything built on it is short.
                if len(rows) >= _DERIVE_SCOPE_CAP:
                    bound = bound or "derive_scope_cap"
                out.extend(rows)
            return out

        # ── Containment descent from the asked-about set: the raw lineage that rolls
        # up into a visible pair lives somewhere underneath it.
        parents: Dict[str, List[str]] = {}
        scope = set(srcs) | set(tgts)
        frontier = list(scope)
        while ctypes and frontier and not bound:
            nxt: List[str] = []
            for e in await _edges(frontier, ctypes):
                # Containment is a DAG — a node can have several parents, and the
                # closure below dedupes on that set.
                ps = parents.setdefault(e.target_urn, [])
                if e.source_urn not in ps:
                    ps.append(e.source_urn)
                if e.target_urn in scope:
                    continue
                if len(scope) >= _DERIVE_SCOPE_CAP:
                    bound = "derive_scope_cap"
                    break
                scope.add(e.target_urn)
                nxt.append(e.target_urn)
            frontier = nxt

        # ── Roll the raw lineage inside that scope up to the requested pairs.
        asked_src, asked_tgt = set(srcs), set(tgts)
        memo: Dict[str, Dict[str, int]] = {}
        cells: Dict[Any, List[Any]] = {}
        # With no sources named, the flows are the ones INTO the scope.
        for e in await _edges(sorted(scope), ltypes, into=not srcs):
            if tgts and e.target_urn not in scope:
                continue
            for a, b in cube_pairs(
                ancestor_closure(parents, e.source_urn, memo),
                ancestor_closure(parents, e.target_urn, memo),
                # The raw (s, t) mirror ships when the caller asked about both
                # endpoints, matching the FalkorDB read path
                # (`_synthesize_raw_lineage_pairs`): a cross-container leaf-to-leaf
                # flow reaches the canvas through no other call.
                include_leaf_mirror=True, s=e.source_urn, t=e.target_urn,
            ):
                if (srcs and a not in asked_src) or (tgts and b not in asked_tgt):
                    continue
                cell = cells.setdefault((a, b), [0, set()])
                cell[0] += 1
                if e.edge_type:
                    cell[1].add(e.edge_type)

        edges = [AggregatedEdgeInfo(
            id=f"agg-{a}-{b}", sourceUrn=a, targetUrn=b, edgeCount=w,
            edgeTypes=sorted(types), confidence=1.0, sourceEdgeIds=[])
            for (a, b), (w, types) in cells.items()]
        edges.sort(key=lambda x: (-x.edge_count, x.source_urn, x.target_urn))
        return AggregatedEdgeResult(
            aggregatedEdges=edges,
            totalSourceEdges=sum(e.edge_count for e in edges),
            truncated=bound is not None,
            stale=bound is not None,
            staleReason=bound,
        )

    async def get_ontology_metadata(self):
        """No ontology surface by design — the engine resolves ontology from the data source
        (shared by main and every branch) and passes edge-type sets into each call. Raising here
        makes ``ContextEngine._resolve_ontology``'s graceful-degradation explicit."""
        raise NotImplementedError("VersionedBranchProvider does not introspect ontology")

    def physical_graph_id(self) -> Optional[str]:
        """What cached answers of this reader are keyed by: the draft's version it reads (``read_ns``),
        so a commit to the draft from anywhere moves them. None for main's reader, as before."""
        return self._read_ns

    # ---- deep search: on the published graph for a large draft, else the search box's by name -- #
    @property
    def deep_searches(self) -> bool:
        """Whether a search here runs in full: on the published graph a large draft is over
        (``search_base``), while that one does. Else the search box's own search is answered by name
        from this reader's heads (:meth:`_by_name`), and any other is refused."""
        return (self._search_base is not None
                and bool(getattr(self._search_base, "deep_searches", True)))

    @property
    def is_overlay(self) -> bool:
        """Read by ``AdvancedSearchService._build_scope_diagnostics``, as an overlay's: the results
        are the published graph's, not the draft's."""
        return self.deep_searches

    @property
    def search_scope_note(self) -> str:
        from .draft_overlay_provider import DRAFT_SEARCH_NOTE   # it imports this module
        return DRAFT_SEARCH_NOTE

    def _searched(self):
        """What deep search runs on: the published graph, for a draft read here because it is too
        large to overlay, while it searches in full; else nothing (:meth:`_refusal`)."""
        if not self.deep_searches:
            raise self._refusal()
        return self._search_base

    def _refusal(self) -> NotImplementedError:
        """Why deep search can't run here, as the route answers it: :class:`SearchCatchingUp` while
        FalkorDB can't serve the published graph yet, which waiting fixes; a plain refusal for a
        fork's main (``FORK_NO_DEEP_SEARCH``), which it doesn't."""
        if self._deep_search_gap == _NO_DEEP_SEARCH:
            return SearchCatchingUp(self._deep_search_gap)
        return NotImplementedError(self._deep_search_gap)

    def _published(self, context):
        """``context`` keyed by the published graph's version, not the draft's, as an overlay's
        reads of main's answers are: main's own counts and catalog, shared with main and kept
        across the draft's commits, which an import makes every few seconds."""
        if context is None:
            return context
        from dataclasses import replace
        from backend.app.services.graph_reads import published_data_version
        return replace(context, data_version=published_data_version(context.data_version,
                                                                    self._search_base))

    def _get_containment_edge_types(self):
        if not self.deep_searches:
            return list(self._containment_types)    # what a search answered by name climbs
        return self._searched()._get_containment_edge_types()

    def _get_lineage_edge_types(self):
        return self._searched()._get_lineage_edge_types()

    @property
    def supports_search_sessions(self) -> bool:
        return self.deep_searches and bool(getattr(self._search_base, "supports_search_sessions",
                                                   False))

    @property
    def supports_member_scope(self) -> bool:
        return self.deep_searches and bool(getattr(self._search_base, "supports_member_scope", False))

    async def deep_search(self, query, *, deadline_ms=None):
        """Advanced search has no implementation over composed branch state.

        The predicate tree compiles to Cypher against the FalkorDB
        projection; this provider reads Postgres graph-version rows and —
        unlike :class:`DraftOverlayProvider` — wraps no graph provider to
        hand the query to. ``NotImplementedError`` is deliberate: the
        route maps it to 501, whereas simply not having the method (the
        state this replaces) surfaced as ``AttributeError`` → 500.

        Only reached while the projection lags a commit — a fresh main,
        and every draft overlaid on one, searches FalkorDB directly — or for a draft too large to
        overlay, which searches the published graph as an overlaid draft does, while FalkorDB
        serves that. Meanwhile the search box's own search is answered by name (:meth:`_by_name`)."""
        if not self.deep_searches:
            return await self._by_name(query)
        return await self._searched().deep_search(query, deadline_ms=deadline_ms)

    async def _by_name(self, query):
        """The search box's own search (:func:`_quick_search`), answered from this reader's heads by
        name: names that start with the text (that are it, for "is exactly"), whatever their case,
        and, looking in everything, exact urns and qualified names — of the view's types, under its
        roots, inside the container it is inside, among the urns on screen, as the compiler bounds
        a search (each container itself included, within its depth). A page at a time, in
        (lowercased name, id) order, each hit with the containers above it, root first; its count a
        floor, the hits so far, and :data:`POSTGRES_SEARCH_NOTE` on it. Anything else, and a reader
        whose heads can't answer it (a fork, an as-of read, names not on the heads yet), is refused:
        ``NotImplementedError``, the 501."""
        from backend.app.providers.falkordb_provider import _sanitize_label
        from backend.common.models.search import (AncestorRef, ScopeDiagnostics, SearchHit,
                                                  SearchResultPage)
        quick = _quick_search(query)
        cursor = query.options.cursor if quick else None
        if quick is None or (cursor and not cursor.startswith(_BY_NAME_CURSOR)):
            raise self._refusal()
        text, inside = quick
        started = time.monotonic()
        last, before = None, 0
        if cursor:
            name, eid, before = json.loads(cursor[len(_BY_NAME_CURSOR):])
            last = (eid, name)
        scope = query.scope
        depth = int(scope.max_depth or 12)
        types = ({_sanitize_label(t).lower() for t in scope.entity_types}
                 if scope.entity_types else None)
        visible = (set(scope.visible_urns)
                   if scope.scope_mode == "visible" and scope.visible_urns else None)
        bounds = ([(set(scope.root_urns), depth)]
                  if scope.scope_mode == "view" and scope.root_urns else [])
        if inside is not None:
            bounds.append((set(inside.urns), int(inside.max_depth or depth)))
        # The few nodes it can be searched among: those on screen, else those of a bound with few
        # below it (the others then checked above each hit); else every name is walked.
        among, rest = None, bounds
        for i, (urns, most) in enumerate([(visible, 0)] if visible is not None else bounds):
            among = await self._read.subtree_ids(
                graph_id=self._gid, branch_id=self._branch, roots=sorted(urns), depth=most,
                most=_BY_NAME_AMONG, containment_edge_types=self._containment_types,
                as_of_seq=self._as_of)
            if among is not None:
                rest = bounds if visible is not None else bounds[:i] + bounds[i + 1:]
                break
        size = query.options.page_size
        hits: List[GraphNode] = []
        chains: Dict[str, List[str]] = {}
        read, done = 0, False
        while len(hits) < size and not done and read < _BY_NAME_READ:
            want = min(_BY_NAME_READ - read, max(2 * (size - len(hits)), 100))
            rows = await self._read.name_search_page(
                graph_id=self._gid, branch_id=self._branch, q=text.value,
                exact=text.match == "exact", ids=text.target == "any", after=last, limit=want,
                containment_edge_types=self._containment_types, as_of_seq=self._as_of, among=among)
            if rows is None:
                raise self._refusal()
            read += len(rows)
            done = len(rows) < want
            typed = [n for _eid, _nm, n in rows if n is not None
                     and (types is None or _sanitize_label(n["entityType"]).lower() in types)
                     and (visible is None or n["urn"] in visible)]
            if rest:
                chains.update(await self.get_ancestor_chains([n["urn"] for n in typed]))
            kept = {n["urn"] for n in typed
                    if all(n["urn"] in urns or not urns.isdisjoint(chains.get(n["urn"], [])[:most])
                           for urns, most in rest)}
            for i, (eid, nm, n) in enumerate(rows):
                last = (eid, nm)
                if n is not None and n["urn"] in kept:
                    hits.append(GraphNode(**n))
                    if len(hits) == size:
                        done = done and i == len(rows) - 1
                        break
        named: Dict[str, GraphNode] = {}
        if query.options.include_ancestor_path:
            chains.update(await self.get_ancestor_chains(
                [n.urn for n in hits if n.urn not in chains]))
            above = {u for n in hits for u in chains.get(n.urn, [])}
            if above:
                named = {n.urn: n for n in await self.get_nodes(NodeQuery(
                    urns=sorted(above), limit=len(above), include_child_count=False))}
        page = [SearchHit(node=n, ancestor_path=(
            [AncestorRef(urn=u, display_name=named[u].display_name or "",
                         entity_type=named[u].entity_type or "")
             for u in reversed(chains.get(n.urn, [])) if u in named]
            if query.options.include_ancestor_path else None)) for n in hits]
        return SearchResultPage(
            hits=page, aggregates=None, truncated=False, deadline_exceeded=False, cache_hit=False,
            status="complete", count_status="lowerBound", candidate_count=before + len(hits),
            total_count=None, elapsed_ms=int((time.monotonic() - started) * 1000),
            cursor=None if done or last is None else _BY_NAME_CURSOR + json.dumps(
                [last[1], last[0], before + len(hits)]),
            scope_diagnostics=ScopeDiagnostics(effective_max_depth=depth,
                                               notes=[POSTGRES_SEARCH_NOTE]))

    async def deep_search_explain(self, query):
        """Compile-only path — same gap as :meth:`deep_search`."""
        return await self._searched().deep_search_explain(query)

    async def deep_search_discover(self, *, sample_per_label: int = 200):
        """Schema discovery — same gap as :meth:`deep_search`."""
        return await self._searched().deep_search_discover(sample_per_label=sample_per_label)

    async def deep_search_values(self, *, key, entity_types=None, q="", limit=25):
        """Value suggestions — same gap as :meth:`deep_search`."""
        return await self._searched().deep_search_values(key=key, entity_types=entity_types, q=q,
                                                         limit=limit)

    async def deep_search_resolve_refs(self, scope, refs, *, context, confined=False,
                                       with_paths=False):
        """Name references — same gap as :meth:`deep_search`. A draft overlaid on this
        provider hands them here."""
        return await self._searched().deep_search_resolve_refs(scope, refs, context=context,
                                                               confined=confined,
                                                               with_paths=with_paths)

    # The uncapped engine's reads — the same gap. A draft overlaid on this provider hands them
    # here too: without these, a draft over a lagging main read counts, rule membership and the
    # property catalog as an ``AttributeError`` — a 500 — where the route has a 501 for it.
    async def deep_search_session(self, query, *, context):
        return await self._searched().deep_search_session(query, context=context)

    async def deep_search_count(self, query, *, context, advance=True):
        return await self._searched().deep_search_count(query, context=self._published(context),
                                                        advance=advance)

    async def deep_search_membership(self, scope, items, urns, *, context):
        return await self._searched().deep_search_membership(scope, items, urns,
                                                             context=self._published(context))

    async def deep_search_edge_membership(self, scope, items, edges, *, context):
        return await self._searched().deep_search_edge_membership(
            scope, items, edges, context=self._published(context))

    async def deep_search_catalog(self, scope, *, context, wait_ms, session_id=None,
                                  refresh=False, values_for=None, subject="entities"):
        extra = {"values_for": values_for} if values_for else {}   # as an overlay passes them
        if subject != "entities":
            extra["subject"] = subject
        return await self._searched().deep_search_catalog(
            scope, context=self._published(context), wait_ms=wait_ms, session_id=session_id,
            refresh=refresh, **extra)

    async def deep_search_export(self, query, *, context, fmt, columns, wait_ms,
                                 session_id=None, with_path=False):
        return await self._searched().deep_search_export(
            query, context=context, fmt=fmt, columns=columns, wait_ms=wait_ms,
            session_id=session_id, with_path=with_path)

    async def deep_search_export_open(self, session_id, *, context):
        return await self._searched().deep_search_export_open(session_id, context=context)

    async def deep_search_ancestor_counts(self, session_id, urns, *, context):
        return await self._searched().deep_search_ancestor_counts(session_id, urns, context=context)

    async def relationships_at(self, urns, *, edge_types=None, except_types=(), limit):
        """What a draft's relationship counts read of main's store — the same gap."""
        return await self._searched().relationships_at(urns, edge_types=edge_types,
                                                       except_types=except_types, limit=limit)

    # ---- stats: counts + schema summaries over the composed branch state - #
    async def get_stats(self, bypass_cache: bool = False) -> Dict[str, Any]:
        """Node/edge counts + per-type breakdowns from the composed branch state.

        A branch (or stale-main) is served from Postgres, not FalkorDB — there is no projection to
        scan and no stats cache to bypass, so ``bypass_cache`` is accepted for provider-parity with
        the FalkorDB provider (the insights collector passes it) and ignored. Types are keyed exactly
        as the projector labels them (``_sanitize_label(entityType or "Entity")`` / ``edgeType or
        "REL"``) so the counts are byte-identical to what FalkorDB reports once main projects."""
        from .falkordb_provider import _sanitize_label  # reuse the projector's label sanitiser
        counted = await self._schema_counts()
        if counted is not None:
            entity_type_counts = _by_label(counted["nodes"], "Entity")
            edge_type_counts = _by_label(counted["edges"], "REL")
            return {
                "nodeCount": sum(entity_type_counts.values()),
                "edgeCount": sum(edge_type_counts.values()),
                "entityTypeCounts": entity_type_counts,
                "edgeTypeCounts": edge_type_counts,
            }
        state = await self._read.materialize_state(
            graph_id=self._gid, branch_id=self._branch, as_of_seq=self._as_of)
        entity_type_counts: Dict[str, int] = {}
        for p in state["nodes"].values():
            lbl = _sanitize_label(p.get("entityType") or "Entity")
            entity_type_counts[lbl] = entity_type_counts.get(lbl, 0) + 1
        edge_type_counts: Dict[str, int] = {}
        for p in state["edges"].values():
            t = _sanitize_label(p.get("edgeType") or "REL")
            edge_type_counts[t] = edge_type_counts.get(t, 0) + 1
        return {
            "nodeCount": len(state["nodes"]),
            "edgeCount": len(state["edges"]),
            "entityTypeCounts": entity_type_counts,
            "edgeTypeCounts": edge_type_counts,
        }

    async def get_schema_stats(
        self, *, budget_s: Optional[float] = None,
    ) -> GraphSchemaStats:
        """One composed-state pass → the same ``GraphSchemaStats`` shape FalkorDB builds (per-label
        counts + up-to-3 sample displayNames, per-edge-type counts, tag counts). Serves the insights
        deep facet + graph-schema build for a branch / stale-main, which have no projection to scan."""
        from .falkordb_provider import _sanitize_label
        counted = await self._schema_counts()
        if counted is not None:
            ent_counts = _by_label(counted["nodes"], "Entity")
            edge_counts = _by_label(counted["edges"], "REL")
            ent_samples: Dict[str, List[str]] = {}
            for typ, name in counted["names"]:
                samples = ent_samples.setdefault(_sanitize_label(typ or "Entity"), [])
                if len(samples) < 3:
                    samples.append(name)
            return GraphSchemaStats(
                totalNodes=sum(ent_counts.values()),
                totalEdges=sum(edge_counts.values()),
                entityTypeStats=[
                    EntityTypeSummary(id=lbl, name=lbl, count=c, sampleNames=ent_samples.get(lbl, []))
                    for lbl, c in ent_counts.items()],
                edgeTypeStats=[EdgeTypeSummary(id=t, name=t, count=c) for t, c in edge_counts.items()],
                tagStats=[TagSummary(tag=t, count=c, entityTypes=["entity"])
                          for t, c in counted["tags"].items()],
            )
        state = await self._read.materialize_state(
            graph_id=self._gid, branch_id=self._branch, as_of_seq=self._as_of)
        ent_counts: Dict[str, int] = {}
        ent_samples: Dict[str, List[str]] = {}
        tag_counts: Dict[str, int] = {}
        for p in state["nodes"].values():
            lbl = _sanitize_label(p.get("entityType") or "Entity")
            ent_counts[lbl] = ent_counts.get(lbl, 0) + 1
            name = p.get("displayName")
            if name and len(ent_samples.setdefault(lbl, [])) < 3:
                ent_samples[lbl].append(name)
            tags = p.get("tags")
            if isinstance(tags, list):
                for tag in tags:
                    if tag:
                        tag_counts[tag] = tag_counts.get(tag, 0) + 1
        edge_counts: Dict[str, int] = {}
        for p in state["edges"].values():
            t = _sanitize_label(p.get("edgeType") or "REL")
            edge_counts[t] = edge_counts.get(t, 0) + 1
        return GraphSchemaStats(
            totalNodes=len(state["nodes"]),
            totalEdges=len(state["edges"]),
            entityTypeStats=[
                EntityTypeSummary(id=lbl, name=lbl, count=c, sampleNames=ent_samples.get(lbl, []))
                for lbl, c in ent_counts.items()],
            edgeTypeStats=[EdgeTypeSummary(id=t, name=t, count=c) for t, c in edge_counts.items()],
            tagStats=[TagSummary(tag=t, count=c, entityTypes=["entity"]) for t, c in tag_counts.items()],
        )

    async def _schema_counts(self) -> Optional[Dict[str, Any]]:
        """Counted in Postgres when this reads ``main`` at its head (``schema_counts``): its whole
        state otherwise (an as-of read, a draft, a fork) — those come from the composed state."""
        if self._as_of is not None:
            return None
        return await self._read.schema_counts(graph_id=self._gid, branch_id=self._branch)

    async def get_ancestors(self, urn: str, limit: int = 100, offset: int = 0) -> List[GraphNode]:
        """An entity's ancestors on this branch, parent first, root last (as FalkorDB's reader)."""
        chain = (await self.get_ancestor_chains([urn])).get(urn, [])[offset: offset + limit]
        if not chain:
            return []
        nodes = await self.get_nodes(NodeQuery(urns=chain, limit=len(chain)))
        by_urn = {n.urn: n for n in nodes}
        return [by_urn[u] for u in chain if u in by_urn]

    async def get_ancestor_chains(self, urns: List[str]) -> Dict[str, List[str]]:
        """``{urn: [parent, …, root]}`` from this branch's own state (a draft's moves included);
        absent = unknown, ``[]`` = a root — the GraphDataProvider contract."""
        return await self._read.ancestor_chains(
            graph_id=self._gid, branch_id=self._branch, urns=urns,
            containment_edge_types=self._containment_types, as_of_seq=self._as_of)

    # ---- writes: one audited commit on this branch via apply_ops -------- #
    async def _commit(self, ops: List[dict], message: str, from_client: bool = True,
                      defer: bool = True) -> Optional[str]:
        if self._as_of is not None:
            raise PermissionError("cannot write to a historical (as-of) view")
        # Inside a write batch (write_batch), held for its one commit; ``defer`` False commits what
        # the batch holds with these ops, in order.
        batch = write_batch.current()
        if batch is not None and from_client:
            if defer and batch.take(self, ops):
                return None
            if batch.owner is self:
                ops = batch.drain() + ops
        # allow_main: ContextEngine serves a stale main through this provider, and its writes are
        # the ordinary main write-through (a draft id is unaffected by the flag). from_client: the
        # graph API names a node by its urn, which an imported node's id is not; a create never
        # replaces what holds its id. A whole-graph save replaces by design and opts out.
        return await self._svc.apply_ops(
            graph_id=self._gid, branch_id=self._branch, ops=ops, actor=self._actor, message=message,
            containment_edge_types=self._containment_types, allow_main=True,
            from_client=from_client)

    async def create_node(self, node: GraphNode, containment_edge: Optional[GraphEdge] = None) -> bool:
        ops = [{"op": "create", "entity_kind": "node", "entity_id": node.urn,
                "payload": _node_payload(node)}]
        if containment_edge is not None:
            ops.append({"op": "create", "entity_kind": "edge", "entity_id": containment_edge.id,
                        "payload": _edge_payload(containment_edge)})
        await self._commit(ops, f"create node {node.urn}")
        write_batch.held(node, containment_edge)
        return True

    async def create_edge(self, edge: GraphEdge) -> bool:
        await self._commit([{"op": "create", "entity_kind": "edge", "entity_id": edge.id,
                             "payload": _edge_payload(edge)}], f"create edge {edge.id}")
        write_batch.held(None, edge)
        return True

    async def commit_deferred(self, ops: List[dict], message: str) -> Optional[str]:
        """Commit a write batch's ops (:mod:`.write_batch`) as one commit."""
        return await self._commit(ops, message, defer=False)

    async def update_edge(self, edge_id: str, properties: Dict[str, Any]) -> Optional[GraphEdge]:
        # The id names the edge it resolves to — never a node that shares it (resolve_edges).
        found = (await self._read.resolve_edges(
            graph_id=self._gid, edge_ids=[edge_id], branch_id=self._branch)).get(edge_id)
        if found is None:
            return None
        eid, cur = found
        patch = {"properties": dict(properties or {})}   # a removal is PROP_DELETE
        await self._commit([{"op": "update", "entity_kind": "edge", "entity_id": eid,
                             "payload": patch}], f"update edge {eid}")
        payload = apply_patch(cur, patch)
        return GraphEdge(
            id=edge_id,
            sourceUrn=payload.get("sourceEntityId") or payload.get("source_entity_id") or "",
            targetUrn=payload.get("targetEntityId") or payload.get("target_entity_id") or "",
            edgeType=payload.get("edgeType"),
            confidence=payload.get("confidence"),
            properties=payload.get("properties") or {})

    async def delete_edge(self, edge_id: str) -> bool:
        if write_batch.has_edge(edge_id):              # made earlier in this batch: not stored yet
            await self._commit([{"op": "delete", "entity_kind": "edge", "entity_id": edge_id,
                                 "payload": None}], f"delete edge {edge_id}")
            return True
        found = (await self._read.resolve_edges(
            graph_id=self._gid, edge_ids=[edge_id], branch_id=self._branch)).get(edge_id)
        if found is None:
            return False
        await self._commit([{"op": "delete", "entity_kind": "edge", "entity_id": found[0],
                             "payload": None}], f"delete edge {found[0]}")
        return True

    async def save_custom_graph(self, nodes: List[GraphNode], edges: List[GraphEdge]) -> bool:
        ops = [{"op": "create", "entity_kind": "node", "entity_id": n.urn,
                "payload": _node_payload(n)} for n in nodes]
        ops += [{"op": "create", "entity_kind": "edge", "entity_id": e.id,
                 "payload": _edge_payload(e)} for e in edges]
        await self._commit(ops, "save custom graph", from_client=False)
        return True
