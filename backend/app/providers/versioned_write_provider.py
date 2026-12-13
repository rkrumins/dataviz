"""Provider write-through versioning — the out-of-the-box audit trail + branching.

Wraps any :class:`GraphDataProvider`: reads (and lifecycle hooks) delegate unchanged,
but every write lands as an audited commit on the data source's versioned graph — and
ONLY there. The projector is the one process that writes a versioned graph's FalkorDB
data; a direct provider write would be a second writer outside its ordering. Until the
projection catches up, ContextEngine serves main from Postgres (read-your-writes).

Entity ids in the versioned graph are aligned to provider identifiers (node ``urn``,
edge ``id``) so a write maps to the same versioned entity every time. An edge endpoint
main has never recorded is backfilled from the inner provider so the versioned graph
stays referentially whole.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, List, Optional

from backend.common.models.graph import GraphEdge, GraphNode
from backend.app.services.feature_flags import (
    FeatureDisabledError,
    feature_flags,
)
from backend.app.providers import write_batch
from backend.app.services.versioning.messaging import nudge_projection
from backend.app.services.versioning.service import ApplyResult, GraphVersioningService

logger = logging.getLogger(__name__)


class VersioningNotEnabled(RuntimeError):
    """A write reached a data source that has no versioned graph yet. Enablement is an
    explicit, guided job (it copies the whole source graph) — never an implicit
    side-effect of a write. Mapped to 409 by the app's exception handler."""


async def _require_versioning_flag() -> None:
    """Backstop for the admin ``versioningEnabled`` flag on the write-through path.

    The API layer already 403s versioning routes, but canvas CRUD arrives through
    the graph endpoints and lands here — one check blocks every such write (and the
    implicit heavy enablement in ``_graph_id``) without touching each CRUD route.
    Cache-first (30s TTL), so steady-state writes don't pay a DB round-trip. Maps
    to 403 ``feature_disabled`` via the global handler in ``main.py``.
    """
    if not await feature_flags.is_enabled_self_session("versioningEnabled", default=True):
        raise FeatureDisabledError("versioningEnabled")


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


class VersionedWriteProvider:
    """Records every write to the versioning service; the wrapped provider is never
    written. Everything not overridden here (all reads + lifecycle) delegates
    transparently via ``__getattr__``."""

    def __init__(self, inner, *, workspace_id: str, data_source_id: str,
                 actor: str, svc: Optional[GraphVersioningService] = None,
                 falkor_graph_name: Optional[str] = None):
        self._inner = inner
        self._ws = workspace_id
        self._ds = data_source_id
        self._actor = actor or "system"
        self._svc = svc or GraphVersioningService()
        # The data source's real FalkorDB graph (the one the canvas reads) — so projection of merged
        # main state lands where reads look, instead of an orphan gv_<id>. Resolved by the caller
        # (app layer); None falls back to the synthetic name (tests / non-FalkorDB providers).
        self._falkor_graph_name = falkor_graph_name
        self._gid: Optional[str] = None
        self._lock = asyncio.Lock()
        self._containment_types: List[str] = []
        self._ontology_rules = None   # injected OntologyRules (see set_ontology_rules)

    def __getattr__(self, name):                         # delegate reads/lifecycle to inner
        if name.startswith("_"):                         # never delegate privates (and avoid recursion)
            raise AttributeError(name)
        return getattr(self._inner, name)

    # The ontology's edge classification is a read like any other; private
    # names are never delegated, so these two are forwarded by hand.
    def _get_containment_edge_types(self):
        return self._inner._get_containment_edge_types()

    def _get_lineage_edge_types(self):
        return self._inner._get_lineage_edge_types()

    def set_containment_edge_types(self, edge_types, from_ontology: bool = False) -> None:
        """Intercept the engine's ontology push-down (``__getattr__`` would otherwise send it
        straight to the inner provider): keep a copy so every recorded commit can enforce
        containment integrity (single parent, no cycles) in ``apply_ops`` — the same types the
        ``/changes`` path passes explicitly — then forward to the inner provider unchanged."""
        self._containment_types = list(edge_types or [])
        setter = getattr(self._inner, "set_containment_edge_types", None)
        if callable(setter):
            setter(edge_types, from_ontology)

    def set_ontology_rules(self, rules) -> None:
        """Intercept the engine's rich-rules push-down (assigned ontology only; ``None``
        clears): every recorded commit then enforces endpoint-type + containment rules in
        ``apply_ops`` — the same gate the ``/changes`` batch path passes explicitly."""
        self._ontology_rules = rules
        setter = getattr(self._inner, "set_ontology_rules", None)
        if callable(setter):
            setter(rules)

    # ------------------------------------------------------------------ #
    async def _graph_id(self) -> str:
        """Resolve the data source's versioned graph.

        Deliberately does NOT enable versioning on the fly. Enablement copies the
        WHOLE source graph, which at real scale is a multi-minute job — kicking that
        off from a stray canvas write made the web tier's memory O(graph) and left the
        user staring at a hung request. It is now an explicit, guided, resumable flow
        (``POST /graph/bootstrap``); a write to an un-versioned source says so.
        """
        if self._gid is None:
            async with self._lock:
                if self._gid is None:
                    res = await self._svc.resolve_graph(
                        data_source_id=self._ds, actor=self._actor,
                        workspace_id=self._ws, open_draft_if_absent=False)
                    if res is None:
                        raise VersioningNotEnabled(
                            "Version control isn't enabled for this data source yet — "
                            "turn it on to start editing.")
                    self._gid = res["graph_id"]
        return self._gid

    async def _record(self, ops: List[dict], message: str,
                      from_client: bool = True, defer: bool = True) -> Optional[ApplyResult]:
        """Commit the ops to main, then nudge the projector to carry them to FalkorDB.
        ``from_client``: urns resolve to the nodes they name and a create never replaces what holds
        its id (:meth:`GraphVersioningService.apply_ops`); a whole-graph save opts out.

        Inside a write batch (:mod:`.write_batch`) the ops are held for its one commit and nothing
        is answered; ``defer`` False commits what the batch holds with them, in order, for a
        caller that needs the committed answer."""
        ops = [o for o in ops if o is not None]
        if not ops:
            return None
        batch = write_batch.current()
        if batch is not None and from_client:
            if defer and batch.take(self, ops):
                return None
            if batch.owner is self:
                ops = batch.drain() + ops
        gid = await self._graph_id()
        res = await self._svc.apply_ops_detailed(
            graph_id=gid, ops=ops, actor=self._actor,
            message=message, containment_edge_types=self._containment_types,
            ontology_rules=self._ontology_rules, from_client=from_client)
        if res.commit_id is not None:
            await nudge_projection(gid)
        return res

    async def commit_deferred(self, ops: List[dict], message: str) -> Optional[ApplyResult]:
        """Commit a write batch's ops (:mod:`.write_batch`) as one commit."""
        return await self._record(ops, message, defer=False)

    async def get_node(self, urn: str) -> Optional[GraphNode]:
        held = write_batch.node(urn)
        return held if held is not None else await self._inner.get_node(urn)

    async def _endpoint_op(self, urn: str) -> Optional[dict]:
        """A create op for an edge endpoint node main has never recorded (fetched from the
        inner provider), so the versioned graph stays referentially whole. A recorded one —
        live or deleted — is left alone: re-sending FalkorDB's copy as a full-replace create
        would overwrite, or bring back, what main committed."""
        if await self._svc.entity_recorded(graph_id=await self._graph_id(), entity_id=urn):
            return None
        try:
            node = await self._inner.get_node(urn)
        except Exception:                                # pragma: no cover - provider read hiccup
            return None
        if node is not None:
            # Read through a mapped identity, the node may hold only that property: stamp its
            # urn so the projector's urn-keyed MERGE lands on it rather than beside it.
            stamp = getattr(self._inner, "stamp_identity_for", None)
            if stamp is not None:
                await stamp([urn])
        return None if node is None else {
            "op": "create", "entity_kind": "node", "entity_id": urn, "payload": _node_payload(node)}

    # ---- writes: record to versioning only; the projector applies them ---- #
    # Each checks the admin flag first, before any service call.
    async def create_node(self, node: GraphNode, containment_edge: Optional[GraphEdge] = None) -> bool:
        await _require_versioning_flag()
        ops = [{"op": "create", "entity_kind": "node", "entity_id": node.urn,
                "payload": _node_payload(node)}]
        if containment_edge is not None:
            ops.append(await self._endpoint_op(containment_edge.source_urn))
            ops.append({"op": "create", "entity_kind": "edge",
                        "entity_id": containment_edge.id, "payload": _edge_payload(containment_edge)})
        await self._record(ops, f"create node {node.urn}")
        write_batch.held(node, containment_edge)
        return True

    async def create_edge(self, edge: GraphEdge) -> bool:
        await _require_versioning_flag()
        ops = [await self._endpoint_op(edge.source_urn), await self._endpoint_op(edge.target_urn),
               {"op": "create", "entity_kind": "edge", "entity_id": edge.id, "payload": _edge_payload(edge)}]
        await self._record(ops, f"create edge {edge.id}")
        write_batch.held(None, edge)
        return True

    async def update_edge(self, edge_id: str, properties: Dict[str, Any]) -> Optional[GraphEdge]:
        # `properties` is a PATCH (a removal is PROP_DELETE) that versioning applies onto the
        # stored edge; the answer is the edge as committed. An edge main does not hold is not
        # found (ContextEngine says so), as on VersionedBranchProvider.
        # The id names the edge it resolves to — never a node that shares it (resolve_edges).
        await _require_versioning_flag()
        found = (await self._svc.resolve_edges(graph_id=await self._graph_id(),
                                               edge_ids=[edge_id])).get(edge_id)
        if found is None:
            return None
        eid = found[0]
        res = await self._record([{"op": "update", "entity_kind": "edge", "entity_id": eid,
                                   "payload": {"properties": dict(properties or {})}}],
                                 f"update edge {eid}", defer=False)
        _, payload = res.written[eid]
        return GraphEdge(
            id=edge_id,
            sourceUrn=payload.get("sourceEntityId") or payload.get("source_entity_id") or "",
            targetUrn=payload.get("targetEntityId") or payload.get("target_entity_id") or "",
            edgeType=payload.get("edgeType"),
            confidence=payload.get("confidence"),
            properties=payload.get("properties") or {})

    async def delete_edge(self, edge_id: str) -> bool:
        await _require_versioning_flag()
        if write_batch.has_edge(edge_id):              # made earlier in this batch: not on main yet
            await self._record([{"op": "delete", "entity_kind": "edge", "entity_id": edge_id,
                                 "payload": None}], f"delete edge {edge_id}")
            return True
        found = (await self._svc.resolve_edges(graph_id=await self._graph_id(),
                                               edge_ids=[edge_id])).get(edge_id)
        if found is None:
            return False
        await self._record([{"op": "delete", "entity_kind": "edge",
                             "entity_id": found[0], "payload": None}], f"delete edge {found[0]}")
        return True

    async def save_custom_graph(self, nodes: List[GraphNode], edges: List[GraphEdge]) -> bool:
        await _require_versioning_flag()
        ops = [{"op": "create", "entity_kind": "node", "entity_id": n.urn, "payload": _node_payload(n)}
               for n in nodes]
        ops += [{"op": "create", "entity_kind": "edge", "entity_id": e.id, "payload": _edge_payload(e)}
                for e in edges]
        await self._record(ops, "save custom graph", from_client=False)
        return True
