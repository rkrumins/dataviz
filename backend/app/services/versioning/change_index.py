"""Change lists that open at any size: a draft's changes, a revision's, two revisions compared.

Every surface that shows "what changed" used to build its answer per request from every changed
payload: the review drawer downloaded ~100 MB for a 100k-change draft, a revision's drill-down
had no size guard, and the Changes tab stopped at "too many to list". A change list is now one
**index per origin**, classified once from content hashes and version-row columns — no payload —
and kept for its pages:

- a **draft**: its heads against ``main`` at its branch point (what the draft changes);
- a **window** of ``main``: ``(from_seq, to_seq]`` — one revision is ``(K-1, K]``, two
  revisions compared are ``(A, B]``, what came in since a revision is ``(K, head]``.

The summary (counts by kind, status and type) and the list come from the same index, so they
always agree. Pages are offsets into its filtered view: its order is fixed when it is built and
the index is immutable for its key, so an offset means the same thing on every page and in every
process. Past ``CHANGE_LIST_MAX`` entities an origin is counted and not listed.

This module is pure: the entry type, classification, ordering, filtering and the cache. Reading
the store is :class:`GraphVersioningService`'s (``change_summary`` and its siblings).
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from array import array
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Mapping, NamedTuple, Optional, Set, Tuple

from .errors import ChangeListFailed

logger = logging.getLogger(__name__)

STATUSES = ("added", "modified", "removed")
#: What a list can be narrowed to: entities, relationships, or the containment links that say
#: what is inside what (structure, which the Changes tree draws as nesting).
KINDS = ("node", "edge", "structure")


@dataclass(frozen=True)
class ChangeOrigin:
    """Whose changes: a draft's (``branch_id``) or ``main``'s between two of its revisions
    (``from_seq`` exclusive, ``to_seq`` inclusive). Exactly one of the two."""

    branch_id: Optional[str] = None
    from_seq: Optional[int] = None
    to_seq: Optional[int] = None

    def as_dict(self) -> Dict[str, Any]:
        if self.branch_id is not None:
            return {"branchId": self.branch_id}
        return {"fromSeq": self.from_seq, "toSeq": self.to_seq}


class ChangeEntry(NamedTuple):
    """One entity's change, told without its payload: what its version row says of it."""

    entity_id: str
    kind: str                       # "node" | "edge"
    status: str                     # "added" | "modified" | "removed"
    type: Optional[str]             # a node's entityType, an edge's edgeType
    name: Optional[str]             # a node's displayName
    qname: Optional[str]            # a node's qualifiedName
    urn: Optional[str]              # a node's urn
    src: Optional[str]              # an edge's ends, as entity ids
    tgt: Optional[str]
    structural: bool                # a containment edge: structure, not a relationship


def classify(before: Any, after: Any) -> Optional[str]:
    """What happened to one entity between two states, from content hashes. ``before`` and
    ``after`` are its stored values (anything with a ``content_hash``), ``None`` where it is not
    live. ``None`` back: no net change (it was changed and changed back)."""
    if before is None:
        return "added" if after is not None else None
    if after is None:
        return "removed"
    return "modified" if before.content_hash != after.content_hash else None


def _zero() -> Dict[str, int]:
    return {"added": 0, "modified": 0, "removed": 0}


def _bucket(entry: ChangeEntry) -> str:
    if entry.kind == "node":
        return "node"
    return "structure" if entry.structural else "edge"


def _sort_key(e: ChangeEntry) -> tuple:
    # Entities first, then relationships, then structure; within each by type, then name (an
    # edge has none of its own: its ends are named per page), then id — a total order.
    return (_bucket(e) != "node", e.structural, (e.type or "").casefold(),
            (e.name or e.urn or "").casefold(), e.entity_id)


class ChangeIndexBuilder:
    """Classifies an origin's entities a page at a time: counts always, entries while ``keep``
    (an origin past ``CHANGE_LIST_MAX`` is counted without keeping them). Pure CPU — callers run
    :meth:`add_pairs` and :meth:`finish` in a thread."""

    def __init__(self, containment_types: Iterable[str], keep: bool = True):
        self._cset = frozenset((t or "").upper() for t in (containment_types or ()))
        self._keep = keep
        self._entries: List[ChangeEntry] = []
        self._counts = {"all": _zero(), "node": _zero(), "edge": _zero(), "structure": _zero()}
        self._impact: Dict[str, int] = {}
        self._by_type: Dict[Tuple[str, Optional[str]], Dict[str, int]] = {}

    def add(self, entity_id: str, before: Any, after: Any) -> None:
        status = classify(before, after)
        if status is None:
            return
        # Named as it is now (added, modified) or as it was (removed).
        live = after if after is not None else before
        kind = "node" if live.kind == "node" else "edge"
        typ = live.type
        structural = kind == "edge" and (typ or "").upper() in self._cset
        bucket = "node" if kind == "node" else ("structure" if structural else "edge")
        self._counts["all"][status] += 1
        self._counts[bucket][status] += 1
        if kind == "node":
            self._impact[typ or "Other"] = self._impact.get(typ or "Other", 0) + 1
        slot = self._by_type.setdefault((bucket, typ), _zero())
        slot[status] += 1
        if self._keep:
            self._entries.append(ChangeEntry(
                entity_id, kind, status, typ,
                live.name if kind == "node" else None, live.qname if kind == "node" else None,
                live.urn if kind == "node" else None,
                live.src if kind == "edge" else None, live.tgt if kind == "edge" else None,
                structural))

    def add_pairs(self, pairs: Iterable[Tuple[str, Any, Any]]) -> None:
        for entity_id, before, after in pairs:
            self.add(entity_id, before, after)

    def finish(self, *, too_large: Optional[Dict[str, int]] = None,
               window: Optional[Dict[str, Any]] = None) -> "ChangeIndex":
        entries = sorted(self._entries, key=_sort_key) if self._keep else []
        by_type = [{"kind": bucket, "type": typ, **counts}
                   for (bucket, typ), counts in self._by_type.items()]
        by_type.sort(key=lambda r: (-(r["added"] + r["modified"] + r["removed"]),
                                    r["kind"], (r["type"] or "").casefold()))
        return ChangeIndex(
            entries,
            counts=self._counts["all"], entity_counts=self._counts["node"],
            edge_counts=self._counts["edge"], structure_counts=self._counts["structure"],
            impact=self._impact, by_type=by_type, too_large=too_large, window=window)


def _matches(e: ChangeEntry, kind: Optional[str], statuses: frozenset, type_: Optional[str],
             q: Optional[str]) -> bool:
    if kind is not None and _bucket(e) != kind:
        return False
    if statuses and e.status not in statuses:
        return False
    if type_ is not None and e.type != type_:
        return False
    if q:
        return any(q in (v or "").casefold() for v in (e.name, e.qname, e.urn, e.type, e.entity_id))
    return True


class ChangeIndex:
    """An origin's classified changes in their fixed order, with their counts. Immutable once
    built; filtered views are kept per filter (the last few), since paging through one asks for
    the same view again and again."""

    _VIEWS_KEPT = 8

    def __init__(self, entries: List[ChangeEntry], *, counts: Dict[str, int],
                 entity_counts: Optional[Dict[str, int]], edge_counts: Optional[Dict[str, int]],
                 structure_counts: Optional[Dict[str, int]], impact: Dict[str, int],
                 by_type: List[Dict[str, Any]], too_large: Optional[Dict[str, int]] = None,
                 window: Optional[Dict[str, Any]] = None, approximate: bool = False):
        self.entries = entries
        self.by_id: Dict[str, int] = {e.entity_id: i for i, e in enumerate(entries)}
        self.counts = counts
        self.entity_counts = entity_counts
        self.edge_counts = edge_counts
        self.structure_counts = structure_counts
        self.impact = impact
        self.by_type = by_type
        self.too_large = too_large
        self.window = window
        self.approximate = approximate
        #: An edge end's urn by its entity id, where the two differ (an imported node's): what the
        #: canvas names the end by. Filled once, by whoever built the index.
        self.end_urns: Dict[str, str] = {}
        self._views: "OrderedDict[tuple, array]" = OrderedDict()
        self._lock = threading.Lock()

    @classmethod
    def counted(cls, counts: Dict[str, int], *, too_large: Dict[str, int],
                window: Optional[Dict[str, Any]], approximate: bool) -> "ChangeIndex":
        """An origin too large to list, counted from what each revision recorded of itself
        (``commits.stats``): no per-kind or per-type split, and over more than one revision an
        upper bound (an entity changed twice is counted twice)."""
        return cls([], counts=counts, entity_counts=None, edge_counts=None, structure_counts=None,
                   impact={}, by_type=[], too_large=too_large, window=window,
                   approximate=approximate)

    @property
    def size(self) -> int:
        """What it holds against the cache's bound: an entry each (one for a counted origin)."""
        return max(1, len(self.entries))

    def summary(self, origin: ChangeOrigin) -> Dict[str, Any]:
        return {
            "origin": origin.as_dict(),
            "counts": dict(self.counts),
            "entityCounts": self.entity_counts,
            "edgeCounts": self.edge_counts,
            "structureCounts": self.structure_counts,
            "impact": dict(self.impact),
            "byType": list(self.by_type),
            "total": sum(self.counts.values()),
            "listed": len(self.entries),
            "approximate": self.approximate,
            "tooLarge": self.too_large,
            "window": self.window,
        }

    def view(self, *, kind: Optional[str] = None, statuses: Iterable[str] = (),
             type_: Optional[str] = None, q: Optional[str] = None) -> array:
        """The positions of the entries a filter keeps, in the index's order. O(entries) the first
        time a filter is asked for; run it in a thread."""
        wanted = frozenset(statuses or ())
        needle = (q or "").strip().casefold() or None
        key = (kind, wanted, type_, needle)
        with self._lock:
            hit = self._views.get(key)
            if hit is not None:
                self._views.move_to_end(key)
                return hit
        if kind is None and not wanted and type_ is None and needle is None:
            positions = array("I", range(len(self.entries)))
        else:
            positions = array("I", (i for i, e in enumerate(self.entries)
                                    if _matches(e, kind, wanted, type_, needle)))
        with self._lock:
            self._views[key] = positions
            while len(self._views) > self._VIEWS_KEPT:
                self._views.popitem(last=False)
        return positions

    def page(self, positions: array, offset: int, limit: int) -> List[ChangeEntry]:
        return [self.entries[i] for i in positions[offset:offset + limit]]

    def status_of(self, entity_id: str) -> Optional[str]:
        i = self.by_id.get(entity_id)
        return self.entries[i].status if i is not None else None


class EndNames(dict):
    """The display names of a page's relationship ends (entity id → name), with ``types``: each
    end's entity type, where known."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.types: Dict[str, Optional[str]] = {}


def _end_types(names: Mapping[str, Optional[str]]) -> Mapping[str, Optional[str]]:
    return getattr(names, "types", {})


def entry_dict(e: ChangeEntry, names: Mapping[str, Optional[str]]) -> Dict[str, Any]:
    """An entry as the list's rows read it. An edge's ends are named, and typed, from ``names``
    (an :class:`EndNames`), looked up for the page it is on."""
    out: Dict[str, Any] = {"entityId": e.entity_id, "kind": e.kind, "status": e.status,
                           "type": e.type, "structural": e.structural}
    if e.kind == "node":
        out.update({"displayName": e.name, "qualifiedName": e.qname, "urn": e.urn})
    else:
        types = _end_types(names)
        out.update({"sourceEntityId": e.src, "targetEntityId": e.tgt,
                    "sourceName": names.get(e.src or ""), "targetName": names.get(e.tgt or ""),
                    "sourceType": types.get(e.src or ""), "targetType": types.get(e.tgt or "")})
    return out


_STATUS_CODE = {"added": "a", "modified": "m", "removed": "r"}


def compact_entries(index: ChangeIndex) -> List[list]:
    """Every entry as a short array — ``[entityId, "n"|"e", "a"|"m"|"r", type]``, an edge with
    its ends after — what the canvas decorates by and finds created entities and their parents
    from, at about 70 bytes an entry instead of a payload. The canvas names a node by its urn,
    which an imported node's id is not: a node's urn follows its type when the two differ
    (``gv:<id>`` for one with none), and an edge's ends' urns follow its ends when either does."""
    out: List[list] = []
    urns = index.end_urns
    for e in index.entries:
        status = _STATUS_CODE[e.status]
        if e.kind == "node":
            urn = e.urn or f"gv:{e.entity_id}"
            out.append([e.entity_id, "n", status, e.type] + ([urn] if urn != e.entity_id else []))
        else:
            src, tgt = urns.get(e.src or "", e.src), urns.get(e.tgt or "", e.tgt)
            out.append([e.entity_id, "e", status, e.type, e.src, e.tgt]
                       + ([src, tgt] if (src, tgt) != (e.src, e.tgt) else []))
    return out


def stat_changes(stats: Any) -> Tuple[int, int, int]:
    """``(create, update, delete)`` a revision recorded of itself in ``commits.stats``. Imports
    and genesis record ``{nodes, edges}`` (everything they brought in); the rest record
    ``{create, update, delete}``, nodes and edges together."""
    if not isinstance(stats, Mapping):
        return 0, 0, 0
    if any(k in stats for k in ("create", "update", "delete")):
        return (int(stats.get("create") or 0), int(stats.get("update") or 0),
                int(stats.get("delete") or 0))
    return int(stats.get("nodes") or 0) + int(stats.get("edges") or 0), 0, 0


class IndexCache:
    """This process's change indexes, keyed by what an index is of (an immutable version of its
    origin), each built once however many readers ask at the same time. Bounded by the entries
    they hold together (``limit()``), not by their number; the newest is kept whatever its size.
    A reader that gives up does not cancel a build another is waiting on."""

    def __init__(self, limit: Callable[[], int]):
        self._limit = limit
        self._held = 0
        self._items: "OrderedDict[tuple, ChangeIndex]" = OrderedDict()
        self._building: Dict[tuple, asyncio.Task] = {}

    async def get(self, key: tuple, build: Callable[[], Awaitable[ChangeIndex]]) -> ChangeIndex:
        hit = self._items.get(key)
        if hit is not None:
            self._items.move_to_end(key)
            return hit
        task = self._building.get(key)
        if task is None or task.get_loop() is not asyncio.get_running_loop():
            task = asyncio.ensure_future(build())
            self._building[key] = task
            began = time.monotonic()
            task.add_done_callback(lambda t, k=key: self._settle(k, t, began))
        return await asyncio.shield(task)

    def _settle(self, key: tuple, task: asyncio.Task, began: float) -> None:
        if self._building.get(key) is task:
            del self._building[key]
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            # Its readers may all have been answered "still preparing" and gone: said here, or nowhere.
            # A build its statement limit cancelled is logged where that is known, with the statement.
            if not isinstance(exc, ChangeListFailed):
                logger.warning("building the change list %s failed after %.1f s: %r",
                               key, time.monotonic() - began, exc)
            return
        index = task.result()
        old = self._items.pop(key, None)
        if old is not None:
            self._held -= old.size
        self._items[key] = index
        self._held += index.size
        while self._held > self._limit() and len(self._items) > 1:
            self._held -= self._items.popitem(last=False)[1].size

    def discard(self, index: ChangeIndex) -> None:
        """Forget ``index``, if this process keeps it."""
        for key, held in list(self._items.items()):
            if held is index:
                del self._items[key]
                self._held -= held.size

    def clear(self) -> None:
        self._items.clear()
        self._held = 0


# --------------------------------------------------------------------------- #
# A review's changes decided one by one: what each takes with it               #
# --------------------------------------------------------------------------- #
def review_requirements(entries: Mapping[str, ChangeEntry]) -> Dict[str, Set[str]]:
    """What merging each change of a draft needs merged with it, so that what lands holds
    together and what stays on the draft does too — ``{change: {changes it needs}}``:

    * a new or changed edge needs the new entities it joins (they are not on main yet);
    * a removed entity takes the changes to its edges (they go with it);
    * a new entity takes the new link to its parent (it is not left outside every parent);
    * an entity's links to its parents change together (a move takes one off and one on);
    * a removed link to a removed child takes the child (a subtree is deleted whole).

    Containment edges run parent → child (source → target). Pure: over the change index's
    entries, which carry each edge's ends."""
    req: Dict[str, Set[str]] = {}
    on_end: Dict[str, List[str]] = {}
    to_child: Dict[str, List[str]] = {}

    def need(a: str, b: str) -> None:
        if a != b:
            req.setdefault(a, set()).add(b)

    for e in entries.values():
        if e.kind == "edge":
            for end in {e.src, e.tgt}:
                if end:
                    on_end.setdefault(end, []).append(e.entity_id)
            if e.structural and e.tgt:
                to_child.setdefault(e.tgt, []).append(e.entity_id)
    for e in entries.values():
        if e.kind == "edge":
            if e.status != "removed":
                for end in (e.src, e.tgt):
                    other = entries.get(end) if end else None
                    if other is not None and other.kind == "node" and other.status == "added":
                        need(e.entity_id, other.entity_id)
            elif e.structural and e.tgt:
                child = entries.get(e.tgt)
                if child is not None and child.kind == "node" and child.status == "removed":
                    need(e.entity_id, child.entity_id)
        elif e.status == "removed":
            for eid in on_end.get(e.entity_id, ()):
                need(e.entity_id, eid)
        elif e.status == "added":
            for eid in to_child.get(e.entity_id, ()):
                if entries[eid].status == "added":
                    need(e.entity_id, eid)
    for links in to_child.values():
        for a in links:
            for b in links:
                need(a, b)
    return req


def review_closure(requires: Mapping[str, Set[str]], chosen: Iterable[str], *,
                   accept: bool = True) -> Dict[str, Optional[str]]:
    """``chosen`` and everything deciding them decides too — ``{change: the chosen one it came
    with}`` (``None`` for a chosen one). Accepting takes what each needs (:func:`review_requirements`);
    rejecting takes whatever needs it."""
    graph: Mapping[str, Set[str]] = requires
    if not accept:
        inverse: Dict[str, Set[str]] = {}
        for a, bs in requires.items():
            for b in bs:
                inverse.setdefault(b, set()).add(a)
        graph = inverse
    out: Dict[str, Optional[str]] = {c: None for c in chosen}
    stack = list(out)
    while stack:
        x = stack.pop()
        for y in graph.get(x, ()):
            if y not in out:
                out[y] = out[x] or x
                stack.append(y)
    return out


def restore_closure(entries: Mapping[str, ChangeEntry], requires: Mapping[str, Set[str]],
                    chosen: Iterable[str]) -> Dict[str, Optional[str]]:
    """``chosen`` and what discarding them from the draft takes with them — ``{change: the chosen
    one it came with}`` (``None`` for a chosen one) — so the draft still holds together: a change
    put back takes whatever needs it (a new entity, its new relationships and the link to its
    parent; one link of a move, the other), and a removed entity brought back brings back what it
    lost with it (its links and relationships — a removed subtree comes back whole). Over
    :func:`review_requirements`."""
    inverse: Dict[str, Set[str]] = {}
    for a, bs in requires.items():
        for b in bs:
            inverse.setdefault(b, set()).add(a)
    out: Dict[str, Optional[str]] = {c: None for c in chosen}
    stack = list(out)
    while stack:
        x = stack.pop()
        nxt = set(inverse.get(x, ()))
        e = entries.get(x)
        if e is not None and e.kind == "node" and e.status == "removed":
            nxt |= requires.get(x, set())
        for y in nxt:
            if y not in out:
                out[y] = out[x] or x
                stack.append(y)
    return out


# --------------------------------------------------------------------------- #
# Changes top-down: the containment tree they sit in                           #
# --------------------------------------------------------------------------- #
ROOT = ""

#: How far a count climbs: a cycle in bad data never loops forever.
_CLIMB_MAX = 64


def container_of(e: ChangeEntry, parent_of: Callable[[str], Optional[str]]) -> str:
    """Where a change counts: an entity under its container, a relationship or a containment link
    under its source (``ROOT`` when it has none)."""
    if e.kind == "node":
        return parent_of(e.entity_id) or ROOT
    return e.src or ROOT


def count_up(rollup: Dict[str, List[int]], start: str, status: str,
             parent_of: Callable[[str], Optional[str]]) -> None:
    """Count one change of ``status`` at ``start`` and every container above it: ``rollup`` holds
    ``[added, modified, removed]`` under each — the changes beneath it, at any depth."""
    k = _STATUS_SLOT[status]
    seen = 0
    at: Optional[str] = start
    while at and seen < _CLIMB_MAX:
        rollup.setdefault(at, [0, 0, 0])[k] += 1
        at = parent_of(at)
        seen += 1


class InsideCounts:
    """A draft's changes beneath each container, ``[added, modified, removed]`` at any depth, as
    its :class:`ChangeTree`'s ``rollup`` counts them (:func:`count_up`) — counted a page of heads at
    a time without holding the changes: what a draft too large to list (past ``CHANGE_LIST_MAX``)
    has in place of a tree. ``size`` is what :class:`IndexCache` weighs it by."""

    def __init__(self, rollup: Dict[str, List[int]]):
        self.rollup = rollup
        self.size = len(rollup)


class ChangeTree:
    """An origin's changes in the containment tree they sit in, built once per version of its
    change index from what each change's version row says and a parent pointer per entity — no
    payloads. Every change sits under its container: an entity under its parent, a relationship or
    a containment link under its source. Each container counts the changes under it, at any depth
    (``rollup``), and lists its children most-changed first (``children``), so a level is a page
    of a list already sorted."""

    def __init__(self, index: "ChangeIndex", parent_of: Mapping[str, Optional[str]],
                 names: Mapping[str, Tuple[Optional[str], Optional[str]]],
                 path_parent_of: Optional[Mapping[str, Optional[str]]] = None):
        self.index = index
        #: Entity → its container (``None``: at the top). Changed entities and their ancestors.
        self.parent_of: Dict[str, Optional[str]] = dict(parent_of)
        #: The same, for what only a relationship's target reached: for saying where that end
        #: sits, never a row of the tree.
        self.path_parent_of: Dict[str, Optional[str]] = dict(path_parent_of or {})
        #: An unchanged ancestor's name and type, from its version row.
        self.names = dict(names)
        self.position: Dict[str, int] = {e.entity_id: i for i, e in enumerate(index.entries)}
        rollup: Dict[str, List[int]] = {}
        kids: Dict[str, List[str]] = {}

        up = self.parent_of.get
        for e in index.entries:
            at = container_of(e, up)
            kids.setdefault(at, []).append(e.entity_id)
            count_up(rollup, at, e.status, up)
        # Unchanged ancestors under their own containers, so every level can be walked down to.
        for eid, parent in self.parent_of.items():
            if eid not in self.position:
                kids.setdefault(parent or ROOT, []).append(eid)
        self.rollup = rollup

        def order(eid: str) -> tuple:
            e = self.entry(eid)
            node = e is None or e.kind == "node"
            inside = sum(rollup.get(eid, (0, 0, 0)))
            name = (e.name if e is not None else (self.names.get(eid) or (None, None))[0]) or eid
            return (not node, -inside, name.casefold(), eid)
        self.children = {k: sorted(dict.fromkeys(v), key=order) for k, v in kids.items()}
        #: Where each sits among its container's children — the page a reveal opens there.
        self.rank: Dict[str, int] = {eid: i for v in self.children.values() for i, eid in enumerate(v)}

    def entry(self, eid: str) -> Optional[ChangeEntry]:
        i = self.position.get(eid)
        return self.index.entries[i] if i is not None else None

    _UNDER_KEPT = 16

    def under(self, eid: str, *, kind: Optional[str] = None, statuses: Iterable[str] = (),
              type_: Optional[str] = None, q: Optional[str] = None) -> array:
        """The positions of the changes beneath ``eid``, at any depth, in the tree's own order —
        each level most-changed first, a container's changes before its next sibling's — narrowed
        as :meth:`ChangeIndex.view` narrows. O(what is beneath it) the first time; the last few
        asked for are kept. Run it in a thread."""
        wanted = frozenset(statuses or ())
        needle = (q or "").strip().casefold() or None
        key = (eid, kind, wanted, type_, needle)
        kept = self.__dict__.setdefault("_under", OrderedDict())
        hit = kept.get(key)
        if hit is not None:
            kept.move_to_end(key)
            return hit
        out = array("I")
        seen: Set[str] = {eid}
        stack = list(reversed(self.children.get(eid, [])))
        while stack:
            x = stack.pop()
            if x in seen:
                continue
            seen.add(x)
            i = self.position.get(x)
            if i is not None and _matches(self.index.entries[i], kind, wanted, type_, needle):
                out.append(i)
            stack.extend(reversed(self.children.get(x, [])))
        kept[key] = out
        while len(kept) > self._UNDER_KEPT:
            kept.popitem(last=False)
        return out

    def _up(self, eid: str) -> Optional[str]:
        if eid in self.parent_of:
            return self.parent_of[eid]
        return self.path_parent_of.get(eid)

    def path(self, eid: str) -> List[str]:
        """Its containers from the top down, itself not included."""
        e = self.entry(eid)
        return self._climb(self._up(eid) if e is None or e.kind == "node" else (e.src or None))

    def ancestors_of(self, eid: str) -> List[str]:
        """An entity's containers from the top down, itself not included — any entity the tree
        climbed from, a relationship's end included."""
        return self._climb(self._up(eid))

    def _climb(self, at: Optional[str]) -> List[str]:
        out: List[str] = []
        while at and len(out) < 64:
            out.append(at)
            at = self._up(at)
        return list(reversed(out))

    def name_of(self, eid: str) -> Optional[str]:
        e = self.entry(eid)
        if e is not None:
            return e.name or e.urn
        return (self.names.get(eid) or (None, None))[0]

    def type_of(self, eid: str) -> Optional[str]:
        e = self.entry(eid)
        return e.type if e is not None else (self.names.get(eid) or (None, None))[1]


_STATUS_SLOT = {"added": 0, "modified": 1, "removed": 2}


class TreeHierarchy:
    """An origin's changes grouped as the Changes tree shows them (``DiffSummaryResponse`` and its
    children), from its :class:`ChangeTree` — no payload. Changed entities nest under their
    containers, up to a top-level one; a change with no container is bucketed by its type, and a
    relationship by its type (a bucket of one shows as that entity); a containment link is
    structure, counted but not a row, when its child changed too — one whose child did not is a
    row, as a relationship is. A container counts the changed entities under it. The rows
    carry no before and after: the caller reads those for the page it serves."""

    def __init__(self, tree: ChangeTree):
        self.tree = tree
        index = tree.index
        self.changed: Dict[str, ChangeEntry] = {e.entity_id: e for e in index.entries}
        parent_of = tree.parent_of
        nodes = [e.entity_id for e in index.entries if e.kind == "node"]
        relevant: Set[str] = set(nodes)
        for eid in nodes:
            at, seen = parent_of.get(eid), 0
            while at and at not in relevant and seen < 64:
                relevant.add(at)
                at, seen = parent_of.get(at), seen + 1
        self.children_of: Dict[str, List[str]] = {}
        for eid in relevant:
            par = parent_of.get(eid)
            if par in relevant:
                self.children_of.setdefault(par, []).append(eid)
        self.buckets: Dict[str, List[str]] = {}
        roots: List[str] = []
        for eid in relevant:
            if parent_of.get(eid) in relevant:
                continue
            if eid in self.children_of:
                roots.append(eid)
            else:
                self.buckets.setdefault("type:" + (self.type_of(eid) or "Other"), []).append(eid)
        for e in index.entries:
            # A containment link is structure when its child changed too; one whose child did not
            # (links filed alone, a move) is a row, as the commit tree shows it.
            if e.kind == "edge" and not (e.structural and e.tgt in self.changed):
                self.buckets.setdefault("edge:" + (e.type or "Relationship"), []).append(e.entity_id)
        for key in list(self.buckets):
            if len(self.buckets[key]) == 1:
                roots.append(self.buckets.pop(key)[0])
        self.roots = roots
        self._rollup: Dict[str, Dict[str, int]] = {}
        self.impact: Dict[str, int] = {}
        for eid in relevant:
            t = self.type_of(eid) or "Other"
            self.impact[t] = self.impact.get(t, 0) + 1

    def type_of(self, eid: str) -> Optional[str]:
        return self.tree.type_of(eid)

    def edges(self, eids: Iterable[str]) -> List[ChangeEntry]:
        """The relationship changes among ``eids``: what needs its ends named to be labelled."""
        return [e for e in (self.changed.get(x) for x in eids) if e is not None and e.kind == "edge"]

    def rollup(self, eid: str) -> Dict[str, int]:
        hit = self._rollup.get(eid)
        if hit is not None:
            return hit
        c = _zero()
        stack, order = [eid], []
        while stack:                                   # iterative: a deep tree never recurses out
            x = stack.pop()
            order.append(x)
            stack.extend(self.children_of.get(x, ()))
        for x in order:
            e = self.changed.get(x)
            if e is not None and e.kind == "node":
                c[e.status] += 1
        self._rollup[eid] = c
        return c

    def view(self, eid: str, names: Mapping[str, Optional[str]]) -> Dict[str, Any]:
        e = self.changed.get(eid)
        kids = self.children_of.get(eid, [])
        single = _zero()
        if e is not None:
            single[e.status] += 1
        ends: Dict[str, Any] = {}
        if e is not None and e.kind == "edge":
            src = names.get(e.src or '') or e.src or '?'
            tgt = names.get(e.tgt or '') or e.tgt or '?'
            label = f"{src} → {tgt}"
            # Each end named and typed, and where each sits: its containers' names, top down.
            named = lambda x: [self.tree.name_of(a) or a for a in self.tree.ancestors_of(x)] if x else []  # noqa: E731
            types = _end_types(names)
            ends = {"sourceName": src, "targetName": tgt,
                    "sourceType": types.get(e.src or ""), "targetType": types.get(e.tgt or ""),
                    "sourcePath": named(e.src), "targetPath": named(e.tgt)}
        else:
            label = self.tree.name_of(eid) or eid
        return {**ends, "key": eid, "kind": "container" if kids else "leaf",
                "entityKind": "edge" if e is not None and e.kind == "edge" else "node",
                "label": label, "entityType": self.type_of(eid),
                "status": e.status if e is not None else "unchanged",
                "counts": self.rollup(eid) if kids else single, "childTotal": len(kids),
                "deleted": e is not None and e.status == "removed", "before": None, "after": None}

    def bucket_view(self, key: str) -> Dict[str, Any]:
        members = self.buckets[key]
        c = _zero()
        for m in members:
            c[self.changed[m].status] += 1
        kind, _, name = key.partition(":")
        return {"key": key, "kind": "bucket", "entityKind": "edge" if kind == "edge" else "node",
                "label": name, "entityType": name if kind == "type" else None, "status": None,
                "counts": c, "childTotal": len(members), "deleted": False, "before": None, "after": None}

    def top(self, names: Mapping[str, Optional[str]]) -> List[Dict[str, Any]]:
        """The top level: containers and lone changes, most-changed first, then the buckets."""
        roots = sorted((self.view(e, names) for e in self.roots),
                       key=lambda g: (-sum(g["counts"].values()), g["label"].lower()))
        return roots + sorted((self.bucket_view(k) for k in self.buckets), key=lambda g: g["label"].lower())

    def members(self, key: str) -> List[str]:
        return self.children_of.get(key) or self.buckets.get(key) or []

    def children(self, key: str, names: Mapping[str, Optional[str]]) -> List[Dict[str, Any]]:
        """What sits directly in ``key`` (a container, or a bucket): containers first, by label."""
        views = [self.view(e, names) for e in self.members(key)]
        views.sort(key=lambda v: (0 if v["kind"] == "container" else 1, v["label"].lower(), v["key"]))
        return views
