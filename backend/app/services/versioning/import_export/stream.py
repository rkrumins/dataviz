"""Streaming export — a versioned graph's state, written in any format as it is read.

``ExportWorker`` used to materialize the whole state, build every record and hand the lot to a
writer: several copies of the graph in memory, on a 1–2 GiB pod, and a job whose artifact then had
to be stored and fetched again. Here the state comes a page at a time from a
:class:`~.snapshot.Snapshot` pinned to one commit; each page is filtered, turned into records and
encoded off the event loop, and its bytes go straight to the caller. An export of any size runs in
flat memory and downloads while it is produced, from whichever pod serves the request.

The spreadsheet formats (csv/tsv/xlsx) need every column before their first row, so they take one
extra pass over the same records that keeps only their keys. A draft's current state isn't pinned
to a commit, so an edit landing between the two passes can add a property the header lacks.

An export asked for with them carries where each node sits, its parent and its path
(``common.ancestry_columns``): read up the same snapshot as its records (:class:`Placer`), on the
pass that writes the file only. An import ignores them.
"""
from __future__ import annotations

import asyncio
import contextlib
import fcntl
import json
import logging
import os
import tempfile
import time
from collections import ChainMap, Counter
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable, Dict, Iterable, List, Optional, Set, Tuple

from backend.common import ancestry_columns as ancestry

from .formats import get_adapter
from .rowmodel import column_order, denormalize_edge, denormalize_node
from .snapshot import Snapshot, Winner
from .xlsx_adapter import EXCEL_MAX_ROWS, sheet_columns

logger = logging.getLogger(__name__)

#: The largest export: one streamed or written past it is cut off. 50 GB, what an export prepared on
#: the workers and downloaded in resumable pieces is built for.
MAX_BYTES = int(os.getenv("GRAPH_EXPORT_MAX_BYTES", str(50 * 1024 ** 3)))
#: Exports one server streams at once: one pod, across all of its worker processes (an export keeps
#: about one CPU core busy). Another waits its turn for up to SLOT_WAIT_S, then fails.
CONCURRENCY = int(os.getenv("GRAPH_EXPORT_CONCURRENCY", "2"))
SLOT_WAIT_S = float(os.getenv("GRAPH_EXPORT_SLOT_WAIT_SECS", "900"))
#: How long a plan may spend finding a view's entities and counting before it answers without exact
#: counts: well inside the browser's 45 s and the timeout of a gateway in front of the app (often
#: 15 to 60 s), which would otherwise answer 504 for it.
PLAN_BUDGET_S = float(os.getenv("GRAPH_EXPORT_PLAN_BUDGET_SECS", "5"))

SPREADSHEET_FORMATS = ("csv", "tsv", "xlsx")
#: The formats whose records carry ``priorVersions`` (:attr:`Selection.history`): every one but the
#: plain-text tables, where a column of version hashes would sit in the way of the edits.
PRIOR_FORMATS = ("ndjson", "json", "xlsx")
#: How many of the graph's newest published imports an export reads what arrived with
#: (:meth:`Snapshot.import_points`), for ``priorVersions``.
IMPORT_POINTS = 20

MEDIA_TYPES = {
    "ndjson": "application/x-ndjson",
    "json": "application/json",
    "csv": "text/csv; charset=utf-8",
    "tsv": "text/tab-separated-values; charset=utf-8",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}


class ExportTooLarge(Exception):
    """The export passed :data:`MAX_BYTES`."""


class ExportsBusy(Exception):
    """No turn for the export came up within :data:`SLOT_WAIT_S`."""


class ExcelRowLimit(ValueError):
    """More rows than an Excel sheet holds."""


# ── What an export holds ─────────────────────────────────────────────────────


@dataclass
class Selection:
    """Which entities an export holds: a view's entities and/or an explicit selection.

    A node needs to be in the view and to match the selection. An edge needs both its ends kept:
    under a selection, both ends live and selected; under a view alone, both ends among the view's
    entities; with neither, every edge."""

    #: The view's entity ids; ``None`` for the whole data source.
    keep: Optional[Set[str]] = None
    #: Entity ids or URNs to export only.
    ids: Set[str] = field(default_factory=set)
    #: Entity types to export only (lower-cased).
    types: Set[str] = field(default_factory=set)
    #: What a view's package carries above its entities (:func:`context_above`), after them.
    context: Dict[str, Set[str]] = field(default_factory=dict)
    #: A view's package: each entity's versions at the view's earlier packages, newest first
    #: (``PackageExport.earlier``), written as its record's ``priorVersions``.
    priors: Dict[str, List[str]] = field(default_factory=dict)
    #: Each record carries the versions of its entity that arrived here with an import as
    #: ``priorVersions`` (:data:`PRIOR_FORMATS`), so an import where they came from merges from one.
    history: bool = False

    @classmethod
    def of(cls, *, keep: Optional[Set[str]] = None, ids: Iterable[str] = (),
           types: Iterable[str] = (), context: Optional[Dict[str, Set[str]]] = None) -> "Selection":
        return cls(keep=keep, ids={str(i) for i in ids if str(i).strip()},
                   types={str(t).strip().lower() for t in types if str(t).strip()},
                   context=context or {})

    @property
    def selects(self) -> bool:
        return bool(self.ids or self.types)

    def node_ok(self, w: Winner) -> bool:
        if self.keep is not None and w.entity_id not in self.keep:
            return False
        if self.ids and w.entity_id not in self.ids and w.urn not in self.ids:
            return False
        if self.types and str(w.entity_type or "").strip().lower() not in self.types:
            return False
        return True

    def edge_ok(self, w: Winner, ends: Dict[str, Winner]) -> bool:
        if self.selects:
            return all(e in ends and self.node_ok(ends[e]) for e in (w.source_id, w.target_id))
        if self.keep is not None:
            return w.source_id in self.keep and w.target_id in self.keep
        return True


async def resolve_placements(snap: Snapshot, keys: Iterable[str]) -> Dict[str, str]:
    """``key -> entity id`` for a view's placement keys that name a live node here. A key is the
    entity's URN, or ``gv:<entity id>`` for a node without one (as the canvas names it)."""
    keys = list(dict.fromkeys(k for k in keys if k))
    found = await snap.nodes_by_urn(keys)
    rest = {k: (k[3:] if k.startswith("gv:") else k) for k in keys if k not in found}
    live = await snap.lookup_live("node", set(rest.values()))
    return {**found, **{k: eid for k, eid in rest.items() if eid in live}}


async def with_children(snap: Snapshot, ids: Iterable[str], containment: Dict[str, bool], *,
                        budget_s: Optional[float] = None) -> Optional[Set[str]]:
    """``ids`` (entity ids, URNs, or ``gv:<entity id>``) as entity ids, with every node inside
    them down live containment edges. ``containment`` is ``{TYPE: child is source}``. Given
    ``budget_s`` (a plan's), ``None`` when that takes longer (a selection holding a large
    subtree)."""
    deadline = asyncio.timeout(budget_s)
    try:
        async with deadline:
            roots = set((await resolve_placements(snap, ids)).values())
            types = {str(t).upper() for t in containment}
            upward = {str(t).upper() for t, is_source in containment.items() if is_source}
            return roots | await snap.containment_descendants(roots, types, upward)
    except TimeoutError:
        if not deadline.expired():
            raise
        return None


async def view_entities(snap: Snapshot, scope: Dict[str, Any], *,
                        budget_s: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """A view's entities: every node it places, and the containment descendants of each placement
    that inherits its children. Returns ``{keep, placed, found}``: the entity ids, how many
    placements the view has, and how many of them were found here. Given ``budget_s`` (a plan's),
    ``None`` when they take longer than that to find (a placement inheriting a large subtree)."""
    placed = list(dict.fromkeys(scope.get("assigned_urns") or []))
    inherit = set(scope.get("inherit_urns") or [])
    containment = {str(t).upper() for t in (scope.get("containment_types") or [])}
    deadline = asyncio.timeout(budget_s)
    try:
        async with deadline:
            eid_of = await resolve_placements(snap, placed)
            roots = {eid for key, eid in eid_of.items() if key in inherit}
            keep = set(eid_of.values()) | await snap.containment_descendants(roots, containment)
    except TimeoutError:
        if not deadline.expired():
            raise
        return None
    return {"keep": keep, "placed": len(placed), "found": len(eid_of)}


async def context_above(snap: Snapshot, scope: Dict[str, Any], keep: Set[str]) -> Dict[str, Set[str]]:
    """What a view's package carries above its entities (``keep``), so they sit where they sat:
    ``nodes``, the containers the view doesn't hold itself, up to the top of the graph; ``links``,
    the containment edges that hold each of them in the next; ``own``, the edge that holds each of
    the view's top entities in its container. The first two travel as ``_op: ensure`` (made only
    where the target has none: its own containers stay as they are), the last as the view's
    content. Up each placement's chain, the first container (by id) where it has several; one the
    view holds ends the chain (it travels already)."""
    from backend.app.services.view_placement import containment_directions

    dirs = containment_directions(scope.get("containment_types"))
    empty: Dict[str, Set[str]] = {"nodes": set(), "links": set(), "own": set()}
    if not dirs or not keep:
        return empty
    tops = list(dict.fromkeys((await resolve_placements(snap, scope.get("assigned_urns") or [])).values()))
    chains = await snap.containment_ancestors(tops, set(dirs), {t for t, up in dirs.items() if up})
    nodes: Set[str] = set()
    pairs: Set[Tuple[str, str]] = set()               # (child, parent)
    for top, chain in chains.items():
        child = top
        for parent in chain:
            if parent in keep:
                break
            nodes.add(parent)
            pairs.add((child, parent))
            child = parent
    if not pairs:
        return empty
    children, parents = {c for c, _ in pairs}, {p for _, p in pairs}
    ids: Set[str] = set()
    if not all(dirs.values()):                        # parent -> child types
        ids.update(await snap.edge_ids_between(parents, children))
    if any(dirs.values()):                            # child -> parent types
        ids.update(await snap.edge_ids_between(children, parents))
    links: Set[str] = set()
    own: Set[str] = set()
    for eid, w in (await snap.lookup_live("edge", ids)).items():
        kind = str(w.edge_type or "").upper()
        if kind not in dirs:
            continue
        child, parent = (w.source_id, w.target_id) if dirs[kind] else (w.target_id, w.source_id)
        if (child, parent) in pairs:
            (own if child in keep else links).add(eid)
    return {"nodes": nodes, "links": links, "own": own}


# ── Records ──────────────────────────────────────────────────────────────────


class TypeStats:
    """How many nodes and edges an export holds, by type, in the shape a provider's stats take
    (``nodeCount``, ``edgeCount``, ``entityTypeCounts``, ``edgeTypeCounts``): what the onboarding
    wizard's ontology suggestions read, so a package's data can be matched to a semantic layer
    without its graph. A missing type counts as ``Entity`` / ``REL``, as the projector labels it."""

    def __init__(self) -> None:
        self.counts: Dict[str, Counter] = {"node": Counter(), "edge": Counter()}

    def add(self, kind: str, types: Iterable[Optional[str]]) -> None:
        fallback = "Entity" if kind == "node" else "REL"
        self.counts[kind].update(str(t) if t else fallback for t in types)

    def clear(self) -> None:
        for counter in self.counts.values():
            counter.clear()

    def as_dict(self) -> Dict[str, Any]:
        nodes, edges = self.counts["node"], self.counts["edge"]
        return {"nodeCount": sum(nodes.values()), "edgeCount": sum(edges.values()),
                "entityTypeCounts": dict(nodes), "edgeTypeCounts": dict(edges)}


async def _payload_pages(snap: Snapshot, sel: Selection, kind: str) -> AsyncIterator[List[Winner]]:
    """The live entities of ``kind`` with their payloads, a page at a time. With a view's entities
    (``sel.keep``) only theirs are read: its nodes by id, and of the edges, the skeletons first
    (ends, no payload) and then the payloads of those between two of its nodes — a view of 5,000
    entities on a 200,000-entity graph reads 5,000 payloads, not 200,000."""
    if sel.keep is None:
        async for page in snap.iter_live(kind, payload=True):
            yield page
        return
    if kind == "node":
        ids = sorted(sel.keep)
        for i in range(0, len(ids), snap.page_size):
            chunk = ids[i:i + snap.page_size]
            live = await snap.lookup_live("node", chunk, payload=True)
            if live:
                yield [live[eid] for eid in chunk if eid in live]
        return
    async for page in snap.iter_live("edge"):
        kept = [w.entity_id for w in page if w.source_id in sel.keep and w.target_id in sel.keep]
        live = await snap.lookup_live("edge", kept, payload=True) if kept else {}
        if live:
            yield [live[eid] for eid in kept if eid in live]


def _node_records(page: List[Winner]) -> List[Dict[str, Any]]:
    return [{"kind": "node", **denormalize_node(w.entity_id, w.content_hash, json.loads(w.payload))}
            for w in page if w.payload is not None]


def _edge_records(page: List[Winner], ends: Dict[str, Winner]) -> List[Dict[str, Any]]:
    out = []
    for w in page:
        if w.payload is None:
            continue
        p = json.loads(w.payload)
        s, t = ends.get(p.get("sourceEntityId")), ends.get(p.get("targetEntityId"))
        out.append({"kind": "edge", **denormalize_edge(
            w.entity_id, w.content_hash, p,
            source_qname=s.qualified_name if s else None, target_qname=t.qualified_name if t else None,
            source_urn=s.urn if s else None, target_urn=t.urn if t else None)})
    return out


async def _edge_page(snap: Snapshot, sel: Selection, page: List[Winner]):
    ends = await snap.lookup_live("node", {e for w in page for e in (w.source_id, w.target_id) if e})
    return [w for w in page if sel.edge_ok(w, ends)], ends


async def _edge_pages(snap: Snapshot, sel: Selection) -> AsyncIterator[tuple]:
    """Each page of live edges with payloads, as the selection keeps them, and their ends."""
    async for page in _payload_pages(snap, sel, "edge"):
        yield await _edge_page(snap, sel, page)


async def _read_ahead(pages: AsyncIterator[Any]) -> AsyncIterator[Any]:
    """``pages``, the next one read while the caller works on this one: the database's time on a
    page (an edge page's ends are a lookup of thousands of nodes) overlaps the records, encoding
    and compression of the one before. About 30% faster on edges; one page more held."""
    ahead = asyncio.ensure_future(anext(pages, None))
    try:
        while (page := await ahead) is not None:
            ahead = asyncio.ensure_future(anext(pages, None))
            yield page
    finally:
        if ahead.done():
            await pages.aclose()
        else:                  # closed early, mid-read: cancelled, ``pages`` ends where it waits
            ahead.cancel()


class Placer:
    """Where each node of an export sits (``common.ancestry_columns``): its containment chain up
    the snapshot its records come from (:meth:`Snapshot.containment_ancestors`, so a draft's
    chains are the draft's), and the URN, name and type of each container, read once whatever
    the rows in it. ``containment`` is ``{TYPE: child is source}``, the ontology's when the export
    was asked for. One chain read for every ``ancestry.CHUNK`` nodes, a level of containment at a
    time."""

    def __init__(self, snap: Snapshot, containment: Dict[str, bool]) -> None:
        self.snap = snap
        self.types = {str(t).upper() for t in containment}
        self.upward = {str(t).upper() for t, is_source in containment.items() if is_source}
        #: Child → parent, as walked so far; cleared past ``ancestry.NAMES_MAX``.
        self.parents: Dict[str, Optional[str]] = {}
        #: A container's URN, name and type, by entity id.
        self.known: Dict[str, Tuple[str, str, str]] = {}

    def _keep(self, eid: str, urn: Optional[str], name: Optional[str], kind: Optional[str]) -> None:
        if len(self.known) < ancestry.NAMES_MAX:
            urn = urn or f"gv:{eid}"                    # as the canvas names a node without one
            self.known.setdefault(eid, (urn, name or urn, kind or ""))

    async def __call__(self, records: List[Dict[str, Any]]) -> None:
        nodes = [r for r in records if r.get("kind") == "node" and r.get("entity_id")]
        for r in nodes:                                 # a container is often in the export itself
            self._keep(r["entity_id"], r.get("urn"), r.get("displayName"), r.get("entityType"))
        for i in range(0, len(nodes), ancestry.CHUNK):
            chunk = nodes[i:i + ancestry.CHUNK]
            if len(self.parents) > ancestry.NAMES_MAX:
                self.parents.clear()
            chains = await self.snap.containment_ancestors(
                [r["entity_id"] for r in chunk], self.types, self.upward, self.parents)
            unnamed = {a for chain in chains.values() for a in chain if a not in self.known}
            fresh = (await asyncio.to_thread(_containers, await self.snap.lookup_live(
                "node", unnamed, payload=True))) if unnamed else {}
            for eid, named in fresh.items():
                self._keep(eid, *named)
            names = ChainMap(fresh, self.known)
            for r in chunk:
                held = [names.get(a) or (f"gv:{a}", f"gv:{a}", "") for a in chains[r["entity_id"]]]
                r.update(ancestry.chains_to_columns([urn for urn, _, _ in held],
                                                    {urn: (name, kind) for urn, name, kind in held}))


def _containers(live: Dict[str, Winner]) -> Dict[str, Tuple[str, str, str]]:
    """Each container's URN, name and type, from its version."""
    out = {}
    for eid, w in live.items():
        urn = w.urn or f"gv:{eid}"
        name = (json.loads(w.payload).get("displayName") if w.payload else None) or urn
        out[eid] = (urn, name, w.entity_type or "")
    return out


async def _node_pages(snap: Snapshot, sel: Selection, place: Optional[Placer]) -> AsyncIterator[List[Dict[str, Any]]]:
    """The selection's node records, a page at a time, placed by ``place`` when given. Read ahead
    as a whole (:func:`_read_ahead`): a page's reads, its payloads' and its chains', come one after
    another, never beside the next page's, so they share a pinned transaction safely. Closed
    early, it closes the read under way (its cursor) at once."""
    async with contextlib.aclosing(_payload_pages(snap, sel, "node")) as pages:
        async for page in pages:
            page = [w for w in page if sel.node_ok(w)]
            if page:
                records = await asyncio.to_thread(_node_records, page)
                if place is not None:
                    await place(records)
                yield records


async def _context_pages(snap: Snapshot, sel: Selection, kind: str,
                         place: Optional[Placer]) -> AsyncIterator[List[Dict[str, Any]]]:
    """The records of what a view's package carries above its entities (:func:`context_above`),
    a page at a time: its containers (``kind`` node), or its links and its top entities' own
    (edge). What travels only to be there is marked ``_op: ensure``."""
    ids = sorted(sel.context.get("nodes", ()) if kind == "node"
                 else sel.context.get("links", set()) | sel.context.get("own", set()))
    ensure = sel.context.get("nodes", set()) | sel.context.get("links", set())
    for i in range(0, len(ids), snap.page_size):
        chunk = ids[i:i + snap.page_size]
        live = await snap.lookup_live(kind, chunk, payload=True)
        page = [live[eid] for eid in chunk if eid in live]
        if not page:
            continue
        if kind == "node":
            records = await asyncio.to_thread(_node_records, page)
            if place is not None:
                await place(records)
        else:
            ends = await snap.lookup_live("node", {e for w in page for e in (w.source_id, w.target_id) if e})
            records = await asyncio.to_thread(_edge_records, page, ends)
        for w, record in zip([w for w in page if w.payload is not None], records):
            if w.entity_id in ensure:
                record["_op"] = "ensure"
        yield records


async def _with_priors(snap: Snapshot, sel: Selection, kind: str, records: List[Dict[str, Any]],
                       points: Dict[str, List[int]]) -> List[Dict[str, Any]]:
    """Each record with ``priorVersions``, newest first, never the version it is exported at: its
    entity's versions that arrived here with an import (``points``,
    :meth:`Snapshot.arrived_versions`), then its versions at the view's earlier packages
    (``sel.priors``). An import where the file is taken merges from the newest it holds. A record
    with none is left as it is; with neither, nothing is read."""
    if not points and not sel.priors:
        return records
    arrived = (await snap.arrived_versions(kind, [r.get("entity_id") for r in records], points)
               if points else {})
    for r in records:
        eid = r.get("entity_id") or ""
        earlier: List[str] = []
        for h in (*arrived.get(eid, ()), *sel.priors.get(eid, ())):
            if h and h != r.get("baseVersion") and h not in earlier:
                earlier.append(h)
        if earlier:
            r["priorVersions"] = earlier
    return records


async def record_pages(snap: Snapshot, sel: Selection, tally: Optional[Dict[str, int]] = None,
                       stats: Optional[TypeStats] = None,
                       place: Optional[Placer] = None) -> AsyncIterator[List[Dict[str, Any]]]:
    """The export's records, a page at a time: every node, then every edge. ``tally``, when
    given, counts this pass's records by kind as they go, and the passes (a spreadsheet takes two);
    ``stats``, this pass's records by type. ``place``: each node says where it sits."""
    tally = tally if tally is not None else {}
    tally.update(node=0, edge=0, passes=tally.get("passes", 0) + 1)
    if stats is not None:
        stats.clear()
    points = await snap.import_points(IMPORT_POINTS) if sel.history else {}
    async for records in _read_ahead(_node_pages(snap, sel, place)):
        tally["node"] += len(records)
        if stats is not None:
            stats.add("node", (r.get("entityType") for r in records))
        yield await _with_priors(snap, sel, "node", records, points)
    async for records in _context_pages(snap, sel, "node", place):
        tally["node"] += len(records)
        if stats is not None:
            stats.add("node", (r.get("entityType") for r in records))
        yield records
    async for page, ends in _read_ahead(_edge_pages(snap, sel)):
        if page:
            records = await asyncio.to_thread(_edge_records, page, ends)
            tally["edge"] += len(records)
            if stats is not None:
                stats.add("edge", (r.get("edgeType") for r in records))
            yield await _with_priors(snap, sel, "edge", records, points)
    async for records in _context_pages(snap, sel, "edge", None):
        tally["edge"] += len(records)
        if stats is not None:
            stats.add("edge", (r.get("edgeType") for r in records))
        yield records


def _native_lines(kind: str, page: List[Winner], ends: Dict[str, Winner]) -> bytes:
    """Format-2 package lines for ``page``: identity, then the stored payload text verbatim."""
    out = []
    for w in page:
        head: Dict[str, Any] = {"kind": kind, "entity_id": w.entity_id, "baseVersion": w.content_hash}
        if kind == "edge":
            s, t = ends.get(w.source_id), ends.get(w.target_id)
            for key, value in (("sourceUrn", s and s.urn), ("targetUrn", t and t.urn),
                               ("sourceQualifiedName", s and s.qualified_name),
                               ("targetQualifiedName", t and t.qualified_name)):
                if value:
                    head[key] = value
        out.append(f'{json.dumps(head)[:-1]},"payload":{w.payload}}}\n')
    return "".join(out).encode("utf-8")


async def native_pages(snap: Snapshot, sel: Selection, tally: Optional[Dict[str, int]] = None,
                       stats: Optional[TypeStats] = None) -> AsyncIterator[bytes]:
    """The export as a view package's format-2 data lines, a page of bytes at a time: every node,
    then every edge, each ``{kind, entity_id, baseVersion, …, payload}`` with the payload exactly as
    stored — its JSON text written as read, never decoded and encoded again, so nothing a flat record
    can't hold is lost and the export costs no JSON work per row. An edge also carries its ends'
    URNs and qualified names (its payload has only their entity ids, minted per graph).
    ``tally``/``stats`` as for :func:`record_pages`, counted from the version columns.

    What the package writer switches to one release after readers accept format 2
    (``view_transfer.package``); ``rowmodel.normalize`` reads these lines today."""
    tally = tally if tally is not None else {}
    tally.update(node=0, edge=0, passes=tally.get("passes", 0) + 1)
    if stats is not None:
        stats.clear()
    async for page in _read_ahead(_payload_pages(snap, sel, "node")):
        page = [w for w in page if sel.node_ok(w) and w.payload is not None]
        if page:
            tally["node"] += len(page)
            if stats is not None:
                stats.add("node", (w.entity_type for w in page))
            yield await asyncio.to_thread(_native_lines, "node", page, {})
    async for page, ends in _read_ahead(_edge_pages(snap, sel)):
        page = [w for w in page if w.payload is not None]
        if page:
            tally["edge"] += len(page)
            if stats is not None:
                stats.add("edge", (w.edge_type for w in page))
            yield await asyncio.to_thread(_native_lines, "edge", page, ends)


async def first_records(snap: Snapshot, limit: int) -> List[Dict[str, Any]]:
    """Up to ``limit`` nodes and ``limit`` edges as export records — a starter template's rows —
    from the first page of each that holds any, never the whole graph."""
    records: List[Dict[str, Any]] = []
    async with contextlib.aclosing(snap.iter_live("node", payload=True, limit=limit)) as pages:
        async for page in pages:
            records += await asyncio.to_thread(_node_records, page[:limit])
            break
    async with contextlib.aclosing(snap.iter_live("edge", payload=True, limit=limit)) as pages:
        async for page in pages:
            page = page[:limit]
            ends = await snap.lookup_live("node", {e for w in page for e in (w.source_id, w.target_id) if e})
            records += await asyncio.to_thread(_edge_records, page, ends)
            break
    return records


@dataclass
class Columns:
    #: The export's columns, in ``column_order``'s order.
    columns: List[str]
    #: Each xlsx sheet's columns (``node``/``edge``).
    sheets: Dict[str, List[str]]
    counts: Dict[str, int]


async def columns_of(pages: AsyncIterator[List[Dict[str, Any]]], extra_props: Iterable[str] = (),
                     placed: bool = False) -> Columns:
    """The spreadsheet columns, from a pass over the records that keeps only their keys.
    ``placed``: the file's nodes say where they sit, which this pass adds as columns without
    reading where."""
    keys: Dict[str, Set[str]] = {"node": set(ancestry.ANCESTRY_COLUMNS if placed else ()), "edge": set()}
    counts = {"node": 0, "edge": 0}
    async for page in pages:
        for rec in page:
            keys[rec["kind"]].update(rec)
            counts[rec["kind"]] += 1
    # One record per kind carrying every key that kind has: what column_order and the sheet
    # columns read from a full record list, without keeping one.
    present = [{**dict.fromkeys(keys[k]), "kind": k} for k in ("node", "edge") if counts[k]]
    extra = [p for p in extra_props if str(p).strip()]
    columns = column_order(present, {"node": extra, "edge": extra} if extra else None)
    sheets = {k: sheet_columns([r for r in present if r["kind"] == k], columns) for k in ("node", "edge")}
    return Columns(columns=columns, sheets=sheets, counts=counts)


def excel_overflow(counts: Dict[str, int]) -> Optional[str]:
    """Why an Excel workbook can't hold ``counts`` (per kind), or ``None``."""
    for kind, sheet in (("node", "Nodes"), ("edge", "Edges")):
        if counts.get(kind, 0) > EXCEL_MAX_ROWS:
            return (f"This export has {counts[kind]:,} {kind}s, more than the {EXCEL_MAX_ROWS:,} rows "
                    f"an Excel sheet holds ({sheet}). Export it as CSV or NDJSON, or export a view or "
                    "a selection.")
    return None


def check_excel(counts: Dict[str, int]) -> None:
    reason = excel_overflow(counts)
    if reason:
        raise ExcelRowLimit(reason)


#: Opens a csv/tsv export: flushes the response at once (the columns take a pass to find), and tells
#: Excel the file is UTF-8, which it otherwise misreads. Imports strip it.
_BOM = "\ufeff".encode("utf-8")


async def _as_text(pages: AsyncIterator[List[Dict[str, Any]]]) -> AsyncIterator[List[Dict[str, Any]]]:
    """``pages`` with each path a text cell, as a spreadsheet shows it (``A / B``, ``a; b``)."""
    async with contextlib.aclosing(pages):
        async for page in pages:
            yield [ancestry.joined(r) for r in page]


async def write_export(pages: Callable[..., AsyncIterator[List[Dict[str, Any]]]], *, fmt: str,
                       columns: Optional[Columns] = None, props: Iterable[str] = (),
                       placed: bool = False) -> AsyncIterator[bytes]:
    """The export file's bytes, as they are produced. ``pages()`` starts a pass over the records
    (every node, then every edge); the spreadsheet formats take two, the first for their columns
    (with ``props`` added as empty ones), unless ``columns`` were already found.

    ``placed``: the file says where each node sits, which ``pages()`` fills. The column pass is
    then ``pages(placed=False)``: it reads no chain, and the columns are added as they are. In a
    spreadsheet a path is a text cell."""
    adapter = get_adapter(fmt)

    def file_pages() -> AsyncIterator[List[Dict[str, Any]]]:
        return _as_text(pages()) if placed and fmt in SPREADSHEET_FORMATS else pages()

    async def body() -> AsyncIterator[bytes]:
        found = columns
        if fmt in SPREADSHEET_FORMATS and fmt != "xlsx":
            yield _BOM
        if fmt in SPREADSHEET_FORMATS and found is None:
            found = await columns_of(pages(placed=False) if placed else pages(), props, placed)
        if fmt == "xlsx":
            check_excel(found.counts)
            async for chunk in adapter.write_pages(file_pages(), sheets=found.sheets):
                yield chunk
        elif fmt in SPREADSHEET_FORMATS:
            async for chunk in adapter.write_pages(file_pages(), columns=found.columns):
                yield chunk
        else:
            async for chunk in adapter.write_pages(file_pages()):
                yield chunk

    total = 0
    async for chunk in body():
        total += len(chunk)
        if total > MAX_BYTES:
            raise ExportTooLarge(f"export passed {MAX_BYTES:,} bytes")
        yield chunk


# ── Counting ─────────────────────────────────────────────────────────────────


async def count(snap: Snapshot, sel: Selection, *, budget_s: float = PLAN_BUDGET_S) -> Dict[str, Any]:
    """How many nodes and edges the export holds, without reading payloads, in at most ``budget_s``
    whatever the graph's size or shape. A whole published graph is counted from its head pointers at
    once; anything else page by page. When the time runs out, the read under way then (the head
    count, the first page of a large layer) is cancelled, and the counts come back as ``None``
    (unknown), with how many were ``seen`` by then."""
    counts = {"node": 0, "edge": 0}
    deadline = asyncio.timeout(budget_s)
    try:
        async with deadline:
            if sel.keep is None and not sel.selects:
                heads = await snap.head_counts()
                if heads is not None:
                    return {"nodes": heads["node"], "edges": heads["edge"], "exact": True}
            for kind in ("node", "edge"):
                async with contextlib.aclosing(snap.iter_live(kind)) as pages:
                    async for page in pages:
                        if kind == "node":
                            counts[kind] += sum(1 for w in page if sel.node_ok(w))
                        elif sel.selects:
                            counts[kind] += len((await _edge_page(snap, sel, page))[0])
                        else:
                            counts[kind] += sum(1 for w in page if sel.edge_ok(w, {}))
    except TimeoutError:
        if not deadline.expired():
            raise
        return {"nodes": None, "edges": None, "exact": False, "seen": counts["node"] + counts["edge"]}
    return {"nodes": counts["node"], "edges": counts["edge"], "exact": True}


# ── Taking turns ─────────────────────────────────────────────────────────────


class Slots:
    """At most ``limit`` exports streaming at once on this server. A turn is an exclusive lock on
    one of ``limit`` files in ``directory``, which every worker process of a pod shares, so the
    limit holds for the pod rather than for each of its workers; and the kernel drops a lock when
    its holder exits, so a worker that dies never keeps its turn."""

    def __init__(self, limit: int, directory: Optional[str] = None) -> None:
        directory = directory or tempfile.gettempdir()
        self.paths = [os.path.join(directory, f"graph-export-turn-{i}.lock") for i in range(max(1, limit))]

    def _take(self) -> Optional[int]:
        for path in self.paths:
            fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return fd
            except BlockingIOError:
                os.close(fd)
        return None

    async def acquire(self, wait_s: float) -> Optional[int]:
        """A turn, to hand back with :meth:`release`; ``None`` when none frees up in ``wait_s``."""
        deadline = time.monotonic() + wait_s
        while (turn := self._take()) is None:
            if time.monotonic() >= deadline:
                return None
            await asyncio.sleep(0.25)
        return turn

    @staticmethod
    def release(turn: int) -> None:
        os.close(turn)                              # closing the file drops its lock


slots = Slots(CONCURRENCY)


async def in_turn(body: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    """An export job's ``body``, once its turn comes, or :class:`ExportsBusy` if none does within
    :data:`SLOT_WAIT_S`. The turn goes back when the export ends or is closed. (A download takes
    its turn before its response starts, in ``graph_export.take_turn``.)"""
    turn = await slots.acquire(SLOT_WAIT_S)
    if turn is None:
        raise ExportsBusy("Too many exports are running right now. Try again in a few minutes.")
    try:
        async for chunk in body:
            yield chunk
    finally:
        slots.release(turn)
