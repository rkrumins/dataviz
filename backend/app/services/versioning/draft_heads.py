"""A branch's reads a page at a time, through the head pointers.

A branch read at its head is up to three layers of the same columns (:func:`_layers`), nearest first:

* a draft's own head pointers, deletes included, since a draft's delete hides main's entity;
* ``main``'s head pointers: under a draft, for what the draft never wrote, that main has not
  changed since the branch point; for ``main`` itself, its whole state;
* when main moved on after a draft's branch point, what it changed since, as it stood then. This is
  one backward probe of an entity's history for each entity main changed.

A read finds its page in SQL; the caller then loads the values of that page only. The service's
draft reads used to start from every entity the draft ever wrote, load each one's value, then
filter and sort in Python: the whole draft on every read, which a draft a half-million-row import
made cannot afford.

Once the heads carry their names (:func:`heads_identity.names_usable`), a page of nodes is a walk of
each layer's heads in the order of an index, cut short at the page: ``ix_heads_names`` a type, and
``ix_heads_name_prefix`` for a search, which finds the names that start with the text, whatever
their case, plus exact urns and qualified names. A walk of main's heads under a draft leaves out
what the draft wrote a row at a time, so a draft's page costs the draft's changes, not main's size
(:func:`_page`). The first :data:`KEPT` rows of a top level are kept a version (:class:`Orders`),
its first page in id order while they are still being found past :data:`ORDER_WAIT_SECS`.

Until the heads are named, main's nodes come in id order (the primary key's) and a search finds
exact urns and qualified names only; a draft's layers are each sorted by the names of their version
rows, and a search finds what a name, qualified name or urn holds, as before.

Names not on the heads are read by key, one version row per head (a scalar subquery), never by
joining the heads to the version rows. On a partition a large import has just filled, the planner
takes its estimate of that join literally and loops over the graph's versions once per head
(``GraphVersioningService._newest_rows``).

This only applies to a branch of a graph that is no fork, read at its head, while the heads carry
identity (:func:`heads_identity.usable`). Otherwise :func:`reader_of` is ``None`` and the caller
reads the log as before.
"""
from __future__ import annotations

import asyncio
import bisect
import json
import logging
import re
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Awaitable, Callable, Collection, Dict, List, Optional, Sequence, Set, Tuple

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.types import Text

from . import heads_identity
from .models import BranchORM, EdgeVersionORM, EntityHeadORM, GraphORM, NodeVersionORM

_HEADS = EntityHeadORM.__table__.fullname
_NV = NodeVersionORM.__table__.fullname
_EV = EdgeVersionORM.__table__.fullname
_VERSIONS = {"node": _NV, "edge": _EV}
#: The top level's cursor: a page's last (name, id), so a run of equal names is never cut short.
CURSOR = "~pg:"
#: A top level's cursor while its heads aren't named, or while its name order is still being found: a
#: page's last id.
ID_CURSOR = "~id:"
#: Past this many types in a layer, a page of nodes in name order is one sorted pass of it, not a
#: walk a type.
WALKED_TYPES = 200
#: How many of a draft's top-level nodes, or of its nodes of some types, are kept in (name, id)
#: order once a version of the draft (:class:`Orders`): its pages are slices of them. Past them a
#: page is found as before. As many as a view's health check reads of a top level.
KEPT = 20_000
#: How long the first page of a top level waits for its name order (:class:`Orders`), found once a
#: version, before it answers in id order instead (:data:`ID_CURSOR`): at millions of nodes finding
#: it takes longer than a reader should wait, and a draft an import is writing has a new version
#: every few seconds.
ORDER_WAIT_SECS = 5.0
#: How long after finding a top level's name order failed it isn't tried again; its first pages are
#: in id order meanwhile.
ORDER_RETRY_SECS = 300.0

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Draft:
    """A draft whose reads the head pointers answer, or ``main`` itself (:attr:`main`)."""
    graph_id: str
    draft_id: str
    main_id: str
    base: int       # the draft's branch point on main; main's head, for main
    moved: bool     # main committed after it
    head: Optional[str] = None   # the draft's newest commit: what a version of its state is named by
    names: bool = False   # the graph's heads carry their names, indexed (heads_identity.names_usable)

    @property
    def main(self) -> bool:
        return self.draft_id == self.main_id


async def draft_of(s, graph_id: str, branch_id: str, main_id: str,
                   as_of_seq: Optional[int]) -> Optional[Draft]:
    """The draft ``branch_id`` read at its head, when its heads answer its reads; else ``None``."""
    if as_of_seq is not None or branch_id == main_id:
        return None
    graph = await s.get(GraphORM, graph_id)
    if graph is None or graph.fork_parent_graph_id:
        return None
    branch = await s.get(BranchORM, branch_id)
    if branch is None or not await heads_identity.usable(s, [graph_id]):
        return None
    base = branch.base_commit_seq or 0
    return Draft(graph_id, branch_id, main_id, base, (graph.main_head_commit_seq or 0) > base,
                 branch.head_commit_id, names=await heads_identity.names_usable(s, [graph_id]))


async def reader_of(s, graph_id: str, branch_id: str, main_id: str,
                    as_of_seq: Optional[int]) -> Optional[Draft]:
    """``branch_id`` read at its head when its heads answer its reads: a draft (:func:`draft_of`),
    or ``main`` of a graph that is no fork; else ``None``, and the caller reads the log."""
    if branch_id != main_id:
        return await draft_of(s, graph_id, branch_id, main_id, as_of_seq)
    if as_of_seq is not None:
        return None
    graph = await s.get(GraphORM, graph_id)
    if graph is None or graph.fork_parent_graph_id or not await heads_identity.usable(s, [graph_id]):
        return None
    return Draft(graph_id, main_id, main_id, graph.main_head_commit_seq or 0, False,
                 names=await heads_identity.names_usable(s, [graph_id]))


class Orders:
    """The first :data:`KEPT` rows of a draft's top level, or of its nodes of some types, in
    (name, id) order, per version of the draft (its head and branch point): ``(rows, complete)``.

    Finding a page of them passes over every head the draft has — two seconds at half a million —
    and the canvas, and a view's health check, ask for page after page. So each is found once,
    however many readers ask at the same time, and the newest ``held`` are kept. A reader that
    gives up (``wait``) does not cancel a build another is waiting on."""

    def __init__(self, held: int = 16):
        self._held = held
        self._items: "OrderedDict[tuple, Tuple[list, bool]]" = OrderedDict()
        self._building: Dict[tuple, asyncio.Task] = {}
        self._failed: "OrderedDict[tuple, float]" = OrderedDict()

    async def get(self, key: tuple, build: Callable[[], Awaitable[list]], wait: float,
                  retry_failed_after: float = 0.0) -> Tuple[list, bool]:
        """``key``'s rows, found by ``build`` unless they are kept or being found, waiting ``wait``
        for them (:class:`asyncio.TimeoutError` past it). Within ``retry_failed_after`` of the last
        finding of them failing, :class:`OrderFailed` at once rather than another try."""
        hit = self._items.get(key)
        if hit is not None:
            self._items.move_to_end(key)
            return hit
        failed = self._failed.get(key)
        if failed is not None and time.monotonic() - failed < retry_failed_after:
            raise OrderFailed(key)
        task = self._building.get(key)
        if task is None or task.get_loop() is not asyncio.get_running_loop():
            task = asyncio.ensure_future(self._kept(build))
            self._building[key] = task
            task.add_done_callback(lambda t, k=key: self._settle(k, t))
        return await asyncio.wait_for(asyncio.shield(task), wait)

    @staticmethod
    async def _kept(build: Callable[[], Awaitable[list]]) -> Tuple[list, bool]:
        rows = await build()
        return rows[:KEPT], len(rows) <= KEPT

    def _settle(self, key: tuple, task: asyncio.Task) -> None:
        if self._building.get(key) is task:
            del self._building[key]
        if task.cancelled():
            return
        if task.exception() is not None:
            logger.warning("ordering %s failed: %r", key, task.exception())
            self._failed[key] = time.monotonic()
            self._failed.move_to_end(key)
            while len(self._failed) > self._held:
                self._failed.popitem(last=False)
            return
        self._failed.pop(key, None)
        self._items[key] = task.result()
        while len(self._items) > self._held:
            self._items.popitem(last=False)

    def clear(self) -> None:
        self._items.clear()
        self._failed.clear()


class OrderFailed(Exception):
    """Finding these rows failed too recently to try again (``Orders.get``'s ``retry_failed_after``)."""


ORDERS = Orders()


def page_after(rows: List[Tuple[str, str]], cursor: Optional[str]) -> int:
    """Where the page after ``cursor`` starts in ``rows``, ``[(name, id)]`` in (name, id) order, as
    :func:`top_level_page` reads a cursor: a page's last (name, id), or a name. Python orders
    strings by code point, which is the order of their UTF-8 bytes: Postgres's ``"C"``."""
    if cursor is None:
        return 0
    if cursor.startswith(CURSOR):
        name, eid = json.loads(cursor[len(CURSOR):])
        return bisect.bisect_right(rows, (name, eid))
    if cursor:
        return bisect.bisect_right(rows, cursor, key=lambda r: r[0])
    return 0


def _unwritten(col: str) -> str:
    """No head of the draft names ``col``: main's state of it is the draft's."""
    return (f"NOT EXISTS (SELECT 1 FROM {_HEADS} x WHERE x.graph_id = :g AND x.branch_id = :d "
            f"AND x.entity_id = {col})")


def _layers(d: Draft, kind: str) -> List[str]:
    """The draft's state of ``kind`` (``node``/``edge``), nearest layer first, as row sources of the
    same columns: ``eid, vid`` (its version row), ``dead``, a node's ``urn, etype``, an edge's
    ``src, tgt, ltype``. What main changed after the branch point comes from ``moved_<kind>s``
    (:func:`_moved`)."""
    heads = (f"SELECT h.entity_id AS eid, h.head_version_id AS vid, h.is_tombstone AS dead, h.urn, "
             f"h.entity_type AS etype, h.source_entity_id AS src, h.target_entity_id AS tgt, "
             f"h.edge_type AS ltype FROM {_HEADS} h WHERE h.graph_id = :g AND h.entity_kind = '{kind}'")
    if d.main:      # main's own heads are its whole state
        return [f"{heads} AND h.branch_id = :d"]
    main = f"{heads} AND h.branch_id = :m AND {_unwritten('h.entity_id')}"
    if not d.moved:
        return [f"{heads} AND h.branch_id = :d", main]
    main += (f" AND (SELECT v.commit_seq FROM {_VERSIONS[kind]} v WHERE v.graph_id = :g "
             f"AND v.id = h.head_version_id) <= :base")
    return [f"{heads} AND h.branch_id = :d", main, f"SELECT * FROM moved_{kind}s"]


def _moved(d: Draft) -> List[str]:
    """What main changed after the draft branched, as it stood at the branch point, a kind each
    (common table expressions, computed once a statement that reads them): one backward probe of
    each such entity's history, left out where the draft wrote it."""
    if not d.moved:
        return []
    cols = {"node": "v.urn, v.entity_type AS etype, NULL::text AS src, NULL::text AS tgt, "
                    "NULL::text AS ltype",
            "edge": "NULL::text AS urn, NULL::text AS etype, NULLIF(v.source_entity_id, '') AS src, "
                    "NULLIF(v.target_entity_id, '') AS tgt, v.edge_type AS ltype"}
    return [
        f"moved_{kind}s AS MATERIALIZED (SELECT r.* FROM (SELECT DISTINCT entity_id FROM {v} "
        f"WHERE graph_id = :g AND branch_id = :m AND commit_seq > :base) mv CROSS JOIN LATERAL ("
        f"SELECT v.entity_id AS eid, v.id AS vid, v.op = 'delete' AS dead, {cols[kind]} FROM {v} v "
        f"WHERE v.graph_id = :g AND v.entity_id = mv.entity_id AND v.branch_id = :m "
        f"AND v.commit_seq <= :base ORDER BY v.commit_seq DESC, v.created_at DESC LIMIT 1) r "
        f"WHERE {_unwritten('r.eid')})"
        for kind, v in _VERSIONS.items()]


def _over(d: Draft, kind: str, cols: str, where: str, tail: str = "") -> str:
    """``SELECT cols … WHERE where tail`` over each layer of the draft's state of ``kind`` (``c``),
    UNION ALL'd."""
    return " UNION ALL ".join(f"(SELECT {cols} FROM ({layer}) c WHERE {where} {tail})"
                              for layer in _layers(d, kind))


def _raw_name(vid: str) -> str:
    """A node's name, read by key from the version row ``vid`` names; ``''`` for none."""
    return f"(SELECT coalesce(n.display_name, '') FROM {_NV} n WHERE n.graph_id = :g AND n.id = {vid})"


def _name(vid: str) -> str:
    """A node's name for ordering, read by key from the version row ``vid`` names."""
    return f"{_raw_name(vid)} COLLATE \"C\""


async def _rows(s, d: Draft, sql: str, *, ctes: Sequence[str] = (), **params) -> list:
    """``sql``'s rows, after what main changed since a draft's branch point (:func:`_moved`) and
    ``ctes``, more common table expressions, recursive ones among them."""
    defs = [*_moved(d), *ctes]
    if defs:
        sql = f"{'WITH RECURSIVE' if ctes else 'WITH'} {', '.join(defs)} {sql}"
    used = set(re.findall(r"(?<!:):(\w+)", sql))
    values = {"g": d.graph_id, "d": d.draft_id, "m": d.main_id, "base": d.base, **params}
    values = {k: (list(v) if isinstance(v, (list, tuple, set, frozenset)) else v)
              for k, v in values.items() if k in used}
    stmt = text(sql).bindparams(*(bindparam(k, type_=ARRAY(Text))
                                  for k, v in values.items() if isinstance(v, list)))
    return (await s.execute(stmt, values)).all()


def _like(q: str) -> str:
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _node_where(types: Optional[Collection[str]], urns: Optional[Collection[str]], q: str,
                params: dict) -> str:
    """The live nodes of a type among ``types``, whose urn is among ``urns``, and whose name,
    qualified name and urn, joined by spaces, hold ``q`` (lower case), as
    ``get_nodes_from_state`` matches them."""
    where = ["NOT c.dead"]
    if types is not None:
        where.append("c.etype = ANY(:types)")
        params["types"] = types
    if urns is not None:
        where.append("c.urn = ANY(:urns) AND c.urn IS NOT NULL")
        params["urns"] = urns
    if q:
        where.append(
            f"(SELECT lower(coalesce(n.display_name, '') || ' ' || coalesce(n.qualified_name, '') "
            f"|| ' ' || coalesce(n.urn, '')) FROM {_NV} n WHERE n.graph_id = :g AND n.id = c.vid) "
            f"LIKE :like ESCAPE '\\'")
        params["like"] = _like(q)
    return " AND ".join(where)


def _by_name(d: Draft, where: str, after: str = "") -> str:
    """Each layer's first ``:k`` nodes matching ``where`` (and ``after``, over ``w.nm``/``w.eid``),
    in name then id order, UNION ALL'd. ``OFFSET 0`` keeps a name read once a row."""
    return " UNION ALL ".join(
        f"(SELECT w.eid, w.nm FROM (SELECT c.eid, {_name('c.vid')} AS nm FROM ({layer}) c "
        f"WHERE {where} OFFSET 0) w {after} ORDER BY w.nm, w.eid COLLATE \"C\" LIMIT :k)"
        for layer in _layers(d, "node"))


def _unnamed_draft(d: Draft) -> bool:
    """A draft whose heads carry no names: each of its layers is sorted by the names of their
    version rows, as before."""
    return not d.main and not d.names


async def node_page(s, d: Draft, *, types=None, urns=None, q: str = "", offset: int = 0,
                    limit: int = 100) -> List[str]:
    """The ids of a page of the reader's live nodes, as ``get_nodes_from_state`` cuts it: of a type
    among ``types``, by ``urns``, found by ``q`` as typed (:func:`_page`). Of a draft whose heads
    carry no names, in (name, id) order, ``q`` held by a name, qualified name or urn."""
    q = q.strip()
    if _unnamed_draft(d):
        params: dict = {}
        where = _node_where(types, urns, q.lower(), params)
        rows = await _rows(s, d, f"SELECT eid FROM ({_by_name(d, where)}) t "
                                 f"ORDER BY nm, eid COLLATE \"C\" LIMIT :limit OFFSET :offset",
                           k=offset + limit, limit=limit, offset=offset, **params)
        return [r[0] for r in rows]
    return [eid for eid, _nm in await _page(s, d, types=types, urns=urns, q=q, offset=offset,
                                            limit=limit)]


def _uncontained(d: Draft) -> str:
    """No live edge of a containment type (``:cset``, upper case) points at node ``c``."""
    return " AND ".join(
        f"NOT EXISTS (SELECT 1 FROM ({layer}) e WHERE e.tgt = c.eid AND e.tgt IS NOT NULL "
        f"AND NOT e.dead AND upper(e.ltype) = ANY(:cset))"
        for layer in _layers(d, "edge"))


async def top_level_page(s, d: Draft, *, cset: Collection[str], types=None, q: str = "",
                         cursor: Optional[str] = None,
                         limit: int = 100) -> List[Tuple[str, Optional[str]]]:
    """Up to ``limit + 1`` of the reader's top-level nodes (no live containment edge points at them)
    after ``cursor``, as ``[(id, name)]``: :func:`_page`'s order and cursors, ``q`` as typed. Of a
    draft whose heads carry no names, in (name, id) order, ``q`` held by a name, qualified name or
    urn, and ``cursor`` a page's last (name, id) (:func:`cursor_after`) or a name, as the log's
    reader pages; after an id cursor, in id order."""
    q = q.strip()
    if not _unnamed_draft(d) or not (q or not (cursor or "").startswith(ID_CURSOR)):
        return await _page(s, d, types=types, q=q, cset=cset, cursor=cursor, limit=limit + 1)
    params: dict = {"cset": [t.upper() for t in cset]}
    where = f"{_node_where(types, None, q.lower(), params)} AND {_uncontained(d)}"
    after = ""
    if cursor is not None and cursor.startswith(CURSOR):
        params["cn"], params["ci"] = json.loads(cursor[len(CURSOR):])
        after = "WHERE (w.nm > :cn OR (w.nm = :cn AND w.eid COLLATE \"C\" > :ci))"
    elif cursor and not cursor.startswith(ID_CURSOR):
        params["cn"] = cursor
        after = "WHERE w.nm > :cn"
    rows = await _rows(s, d, f"SELECT eid, nm FROM ({_by_name(d, where, after)}) t "
                             f"ORDER BY nm, eid COLLATE \"C\" LIMIT :k", k=limit + 1, **params)
    return [(r[0], r[1]) for r in rows]


def cursor_after(name: Optional[str], eid: str) -> str:
    """The cursor of the page after a row ``(id, name)``; a name of ``None``: id order."""
    return ID_CURSOR + eid if name is None else CURSOR + json.dumps([name, eid])


# --------------------------------------------------------------------------- #
# a page through the heads' indexes: main's, and a draft's over main's         #
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class _Heads:
    """A layer of the reader's state that is head pointers: those of the branch ``branch`` names
    (``:d``, ``:m``). Main's under a draft (``shadowed``) leave out what the draft wrote and, once
    main moved on (``at_base``), what main changed since the branch point: ``moved_<kind>s`` has
    that, as it stood then (:func:`_moved`)."""
    branch: str
    shadowed: bool = False
    at_base: bool = False


def _heads_layers(d: Draft) -> List[_Heads]:
    """The reader's layers of head pointers, nearest first: main's own; a draft's, then main's."""
    if d.main:
        return [_Heads(":d")]
    return [_Heads(":d"), _Heads(":m", shadowed=True, at_base=d.moved)]


def _of(layer: _Heads, kind: str, a: str) -> str:
    """The head pointers ``a`` of ``kind`` in ``layer``. What the draft wrote is left out of main's by
    a probe of the draft's primary key a row (``OFFSET 0`` keeps it a probe, not a join), so a walk
    of an index stays a walk, in its order."""
    cond = f"{a}.graph_id = :g AND {a}.branch_id = {layer.branch} AND {a}.entity_kind = '{kind}'"
    if layer.shadowed:
        cond += (f" AND NOT EXISTS (SELECT 1 FROM {_HEADS} x WHERE x.graph_id = :g "
                 f"AND x.branch_id = :d AND x.entity_id = {a}.entity_id OFFSET 0)")
    if layer.at_base:
        cond += (f" AND (SELECT v.commit_seq FROM {_VERSIONS[kind]} v WHERE v.graph_id = :g "
                 f"AND v.id = {a}.head_version_id) <= :base")
    return cond


def _uncontained_at(d: Draft, col: str) -> str:
    """No live edge of a containment type (``:cset``, upper case) points at the node ``col`` in the
    reader's state: a probe of ``ix_heads_target`` a layer of heads, and what main changed since the
    branch point."""
    conds = [f"NOT EXISTS (SELECT 1 FROM {_HEADS} e WHERE {_of(layer, 'edge', 'e')} "
             f"AND e.target_entity_id = {col} AND NOT e.is_tombstone "
             f"AND upper(e.edge_type) = ANY(:cset) OFFSET 0)" for layer in _heads_layers(d)]
    if d.moved:
        conds.append(f"NOT EXISTS (SELECT 1 FROM moved_edges e WHERE e.tgt = {col} AND NOT e.dead "
                     f"AND upper(e.ltype) = ANY(:cset))")
    return " AND ".join(conds)


def _cols(d: Draft, a: str, order: str) -> Dict[str, str]:
    """What :func:`_page`'s conditions name, of a head ``h`` or a row ``c`` of ``moved_nodes``: its
    ``eid``, ``etype``, ``urn`` and qualified name (``qn``), the ``key`` it is ordered by in
    ``order``, its lowercased name (``lname``), and that it is top-level (``uncontained``). A head's
    names are the ones it carries once the heads are named; else, and a moved row's, its version
    row's, read by key."""
    if a == "h":
        cols = {"eid": "h.entity_id", "etype": "h.entity_type", "urn": "h.urn",
                "qn": "h.qualified_name"}
        named, vid = d.names, "h.head_version_id"
    else:
        cols = {"eid": "c.eid", "etype": "c.etype", "urn": "c.urn",
                "qn": f"(SELECT n.qualified_name FROM {_NV} n WHERE n.graph_id = :g AND n.id = c.vid)"}
        named, vid = False, "c.vid"
    name = 'h.display_name COLLATE "C"' if named else _name(vid)
    lname = 'lower(h.display_name) COLLATE "C"' if named else f'lower({_raw_name(vid)}) COLLATE "C"'
    cols.update(key={"id": "NULL::text", "name": name, "lower": lname}[order], lname=lname,
                uncontained=_uncontained_at(d, cols["eid"]))
    return cols


#: A node's lowercased name starts with ``:q``'s: a range of ``ix_heads_name_prefix`` for a head.
_PREFIX = ('{lname} >= lower(CAST(:q AS text)) COLLATE "C" '
           'AND {lname} < (lower(CAST(:q AS text)) || chr(1114111)) COLLATE "C"')
#: A node's lowercased name is ``:q``'s.
_EXACT = '{lname} = lower(CAST(:q AS text)) COLLATE "C"'


async def _types(s, d: Draft) -> List[Optional[str]]:
    """The reader's node types: a probe of ``ix_heads_names`` each, a layer of heads (a skip scan),
    and those of what main changed since the branch point; ``None`` when a node has none. Past
    :data:`WALKED_TYPES` in a layer, one more than that. Main's layer may give a type no node of the
    draft's state is of (main's of a node the draft deleted): a walk of it finds nothing."""
    scans, parts, nulls = [], [], []
    for i, layer in enumerate(_heads_layers(d)):
        nodes = (f"{_HEADS} h WHERE h.graph_id = :g AND h.branch_id = {layer.branch} "
                 f"AND h.entity_kind = 'node' AND NOT h.is_tombstone")
        scans.append(
            f"t{i}(x, n) AS ((SELECT ty.entity_type, 1 FROM (SELECT h.entity_type FROM {nodes} "
            f"AND h.entity_type IS NOT NULL ORDER BY h.entity_type LIMIT 1) ty) UNION ALL "
            f"SELECT (SELECT h.entity_type FROM {nodes} AND h.entity_type > t{i}.x "
            f"ORDER BY h.entity_type LIMIT 1), t{i}.n + 1 FROM t{i} "
            f"WHERE t{i}.x IS NOT NULL AND t{i}.n <= :most)")
        parts.append(f"SELECT x FROM t{i} WHERE x IS NOT NULL")
        nulls.append(f"EXISTS (SELECT 1 FROM {nodes} AND h.entity_type IS NULL)")
    if d.moved:
        parts.append("SELECT etype FROM moved_nodes WHERE NOT dead AND etype IS NOT NULL")
        nulls.append("EXISTS (SELECT 1 FROM moved_nodes WHERE NOT dead AND etype IS NULL)")
    sql = f"{' UNION '.join(parts)} UNION ALL SELECT NULL WHERE {' OR '.join(nulls)}"
    return [r[0] for r in await _rows(s, d, sql, ctes=scans, most=WALKED_TYPES)]


def _by_type(types: Sequence[Optional[str]], params: dict) -> List[str]:
    """A condition on a node's type (``{etype}``) for each of ``types`` (``None``: of no type); past
    :data:`WALKED_TYPES`, one for them all."""
    if len(types) > WALKED_TYPES:
        params["types"] = [t for t in types if t is not None]
        return ["({etype} = ANY(:types) OR {etype} IS NULL)" if None in types
                else "{etype} = ANY(:types)"]
    conds = []
    for i, t in enumerate(types):
        if t is None:
            conds.append("{etype} IS NULL")
        else:
            params[f"t{i}"] = t
            conds.append(f"{{etype}} = :t{i}")
    return conds


async def _page(s, d: Draft, *, types=None, urns=None, q: str = "", cset=None,
                cursor: Optional[str] = None, offset: int = 0, limit: int = 100,
                exact: bool = False, ids: bool = True) -> List[Tuple[str, Optional[str]]]:
    """``limit`` of the reader's live nodes after ``offset``, as ``[(id, name)]``: of a type among
    ``types``, by ``urns``, found by ``q`` (names that start with it, whatever their case — that are
    it, ``exact`` — and, ``ids``, exact urns and qualified names), top-level when ``cset`` is given
    (no live containment edge points at them), and after ``cursor`` (:func:`cursor_after`).

    Each layer of the reader's state is walked on its own, in the order of an index of its heads,
    and cut short at the page; the few rows the walks give are then sorted. A walk of main's heads
    under a draft leaves out what the draft wrote a row at a time, so it stays a walk: a draft
    costs its changes, not main's size. What main changed since a draft's branch point is sorted
    whole, as it stood then.

    The order: found by ``q``, (lowercased name, id), a row's name the lowercased one; else, while
    the heads carry their names (:attr:`Draft.names`), (name, id), a walk of ``ix_heads_names`` a
    type; else, and after an id cursor, id order, the primary key's, with no name (a cursor that is
    no id reads from the start). Until the heads are named, ``q`` finds exact urns and qualified
    names only: how names start would be a pass over every node."""
    found = bool(q) or urns is not None
    by_id = not found and (not d.names or (cursor or "").startswith(ID_CURSOR))
    order = "lower" if q else "id" if by_id else "name"
    params: dict = {"k": limit, "o": offset, "ko": limit + offset}
    conds: List[str] = []
    if urns is not None:
        conds.append("{urn} = ANY(:urns) AND {urn} IS NOT NULL")
        params["urns"] = list(urns)
    if cset is not None:
        conds.append("{uncontained}")
        params["cset"] = [t.upper() for t in cset]
    if order == "id":
        if (cursor or "").startswith(ID_CURSOR):
            conds.append("{eid} > :ci")
            params["ci"] = cursor[len(ID_CURSOR):]
    elif cursor is not None and cursor.startswith(CURSOR):
        params["cn"], params["ci"] = json.loads(cursor[len(CURSOR):])
        conds.append('({key}, {eid} COLLATE "C") > (CAST(:cn AS text), CAST(:ci AS text))')
    elif cursor and not cursor.startswith(ID_CURSOR):
        params["cn"] = cursor
        conds.append("{key} > CAST(:cn AS text)")
    typed: List[str] = []
    if types is not None:
        params["types"] = list(types)
        typed = ["{etype} = ANY(:types)"]
    # Each head's walk: a match of ``q``, a range of its own index; else a type's walk of
    # ``ix_heads_names``, ordered and cut short on its own, the few rows they give then sorted —
    # Postgres can't merge walks of a partitioned table in their index's order, so the walks alone
    # would be a sort of every node of every type.
    walks, heads_typed = ["TRUE"], typed
    named = _EXACT if exact else _PREFIX
    if q:
        params["q"] = q
        walks = ["{urn} = :q AND {urn} IS NOT NULL", "{qn} = :q AND {qn} IS NOT NULL"] if ids else []
        if d.names:
            walks.append(named)
        if not walks:
            return []
    elif order == "name" and urns is None:
        walked = list(types) if types is not None else await _types(s, d)
        if not walked:
            return []
        walks, heads_typed = _by_type(sorted(set(walked), key=lambda t: (t is None, t or "")),
                                      params), []
    sort = "{eid}" if order == "id" else '{key}, {eid} COLLATE "C"'
    branches = []
    for layer in _heads_layers(d):
        h = _cols(d, "h", order)
        for walk in walks:
            where = " AND ".join([walk, *heads_typed, *conds]).format(**h)
            branches.append(f"(SELECT h.entity_id AS eid, {h['key']} AS nm FROM {_HEADS} h "
                            f"WHERE {_of(layer, 'node', 'h')} AND NOT h.is_tombstone AND {where} "
                            f"ORDER BY {sort.format(**h)} LIMIT :ko)")
    if d.moved:
        c = _cols(d, "c", order)
        match = ("(" + " OR ".join(f"({w})" for w in [*walks[:2 if ids else 0], named]) + ")"
                 if q else "TRUE")
        where = " AND ".join([match, *typed, *conds]).format(**c)
        branches.append(f"(SELECT c.eid, {c['key']} AS nm FROM moved_nodes c WHERE NOT c.dead "
                        f"AND {where} ORDER BY {sort.format(**c)} LIMIT :ko)")
    final = "eid" if order == "id" else 'nm, eid COLLATE "C"'
    sql = (f"SELECT eid, nm FROM ({(' UNION ' if found else ' UNION ALL ').join(branches)}) t "
           f"ORDER BY {final} LIMIT :k OFFSET :o")
    return [(r[0], r[1]) for r in await _rows(s, d, sql, **params)]


async def found_page(s, d: Draft, q: str, *, after: Optional[Tuple[str, str]] = None,
                     exact: bool = False, ids: bool = True, limit: int) -> List[Tuple[str, str]]:
    """``limit`` of the reader's live nodes found by ``q`` after ``after``, a row of them, as
    ``[(id, lowercased name)]`` in that order: :func:`_page`'s search, which ``POST /graph/search``
    makes too. Only once the heads carry their names: else ``[]``."""
    if not d.names or not q.strip():
        return []
    cursor = CURSOR + json.dumps([after[1], after[0]]) if after else None
    return [(eid, nm or "") for eid, nm in await _page(s, d, q=q.strip(), cursor=cursor, limit=limit,
                                                       exact=exact, ids=ids)]


async def found_among(s, d: Draft, eids: Collection[str], q: str, *,
                      after: Optional[Tuple[str, str]] = None, exact: bool = False,
                      ids: bool = True, limit: int) -> List[Tuple[str, str]]:
    """:func:`found_page`'s search among the live nodes ``eids`` only, in its order and after its
    cursors: a few nodes (a container's, those on screen), each read by key, rather than a walk of
    every name that drops those elsewhere. Only once the heads carry their names: else ``[]``."""
    q = q.strip()
    if not d.names or not q or not eids:
        return []
    by_key = f"FROM {_NV} n WHERE n.graph_id = :g AND n.id = c.vid"
    cols = (f'c.eid, (SELECT lower(n.display_name) {by_key}) COLLATE "C" AS nm, c.urn, '
            f"(SELECT n.qualified_name {by_key}) AS qn")
    match = [(_EXACT if exact else _PREFIX).format(lname="w.nm")]
    if ids:
        match += ["(w.urn = :q AND w.urn IS NOT NULL)", "(w.qn = :q AND w.qn IS NOT NULL)"]
    cond, params = f"({' OR '.join(match)})", {"ids": list(eids), "q": q, "k": limit}
    if after is not None:
        params["ci"], params["cn"] = after
        cond += ' AND (w.nm, w.eid COLLATE "C") > (CAST(:cn AS text), CAST(:ci AS text))'
    nodes = _over(d, "node", cols, "NOT c.dead AND c.eid = ANY(:ids)")
    rows = await _rows(s, d, f"SELECT w.eid, w.nm FROM ({nodes}) w WHERE {cond} "
                             f'ORDER BY w.nm, w.eid COLLATE "C" LIMIT :k', **params)
    return [(eid, nm or "") for eid, nm in rows]


async def subtree(s, d: Draft, roots: Collection[str], cset: Collection[str], depth: int,
                  most: int) -> Optional[Set[str]]:
    """The ids of the live nodes ``roots`` names (urns, or ``gv:<id>``) and of those within ``depth``
    levels of live containment edges (``cset``) below them, a level at a time through the edges'
    sources; ``None`` once they are more than ``most``."""
    seen = await node_ids(s, d, list(roots))
    level, upper = set(seen), [t.upper() for t in cset]
    where = "c.src = ANY(:ids) AND c.src IS NOT NULL AND NOT c.dead AND upper(c.ltype) = ANY(:cset)"
    for _ in range(depth):
        if not level or len(seen) > most:
            break
        rows = await _rows(s, d, f"SELECT DISTINCT tgt FROM ({_over(d, 'edge', 'c.tgt', where)}) t "
                                 f"WHERE tgt IS NOT NULL LIMIT :k",
                           ids=list(level), cset=upper, k=most + 1)
        if len(rows) > most:
            return None
        level = {r[0] for r in rows} - seen
        seen |= level
    return None if len(seen) > most else seen


def _node_at(d: Draft, col: str) -> str:
    """The name of the live node ``col`` names in the draft's state: its draft head, else its
    newest version on main at the branch point (one backward probe). No row when it is none. Of
    main: its head."""
    if d.main:
        nm = 'h.display_name COLLATE "C"' if d.names else _name("h.head_version_id")
        return (f"SELECT {nm} AS nm FROM {_HEADS} h WHERE h.graph_id = :g AND h.branch_id = :d "
                f"AND h.entity_kind = 'node' AND NOT h.is_tombstone AND h.entity_id = {col}")
    return (f"SELECT {_name('s.vid')} AS nm FROM ("
            f"(SELECT 0 AS o, h.head_version_id AS vid, h.is_tombstone AS dead, h.entity_kind AS kind "
            f"FROM {_HEADS} h WHERE h.graph_id = :g AND h.branch_id = :d AND h.entity_id = {col}) "
            f"UNION ALL (SELECT 1, v.id, v.op = 'delete', 'node' FROM {_NV} v WHERE v.graph_id = :g "
            f"AND v.entity_id = {col} AND v.branch_id = :m AND v.commit_seq <= :base "
            f"ORDER BY v.commit_seq DESC, v.created_at DESC LIMIT 1) ORDER BY o LIMIT 1) s "
            f"WHERE NOT s.dead AND s.kind = 'node'")


async def children_page(s, d: Draft, parent: str, cset: Collection[str], *, offset: int,
                        limit: int) -> Tuple[List[Tuple[str, str]], int]:
    """A page of ``parent``'s live children in (name, id) order, as ``[(containment edge id,
    child id)]``, and how many live children it has: the targets of its live containment edges
    (``cset``) that are live nodes."""
    edges = _over(d, "edge", "c.eid, c.tgt",
                  "c.src = :p AND c.src IS NOT NULL AND NOT c.dead AND c.tgt <> :p "
                  "AND upper(c.ltype) = ANY(:cset)")
    rows = await _rows(
        s, d,
        f"SELECT k.eid, k.tgt, count(*) OVER () FROM (SELECT DISTINCT ON (e.tgt) e.eid, e.tgt "
        f"FROM ({edges}) e ORDER BY e.tgt, e.eid COLLATE \"C\") k "
        f"CROSS JOIN LATERAL ({_node_at(d, 'k.tgt')}) n "
        f"ORDER BY n.nm, k.tgt COLLATE \"C\" LIMIT :limit OFFSET :offset",
        p=parent, cset=[t.upper() for t in cset], limit=limit, offset=offset)
    if rows:
        return [(r[0], r[1]) for r in rows], int(rows[0][2])
    if offset == 0:
        return [], 0
    # Past the last page: the total all the same.
    total = await _rows(
        s, d,
        f"SELECT count(*) FROM (SELECT DISTINCT ON (e.tgt) e.tgt FROM ({edges}) e "
        f"ORDER BY e.tgt) k CROSS JOIN LATERAL ({_node_at(d, 'k.tgt')}) n",
        p=parent, cset=[t.upper() for t in cset])
    return [], int(total[0][0])


async def child_counts(s, d: Draft, ids: Collection[str], cset: Collection[str]) -> Dict[str, int]:
    """How many live containment edges (``cset``) leave each of ``ids``."""
    where = "c.src = ANY(:ids) AND c.src IS NOT NULL AND NOT c.dead AND upper(c.ltype) = ANY(:cset)"
    sql = f"SELECT src, count(*) FROM ({_over(d, 'edge', 'c.src', where)}) t GROUP BY src"
    return {r[0]: int(r[1]) for r in await _rows(s, d, sql, ids=list(ids),
                                                    cset=[t.upper() for t in cset])}


async def node_ids(s, d: Draft, urns: Sequence[str]) -> Set[str]:
    """The live nodes ``urns`` name: by their urn, or ``gv:<id>``."""
    gv = [u[3:] for u in urns if u.startswith("gv:")]
    where = "NOT c.dead AND ((c.urn = ANY(:urns) AND c.urn IS NOT NULL) OR c.eid = ANY(:gv))"
    sql = f"SELECT DISTINCT eid FROM ({_over(d, 'node', 'c.eid', where)}) t"
    return {r[0] for r in await _rows(s, d, sql, urns=list(urns), gv=gv)}


async def edge_page(s, d: Draft, *, src: Optional[Collection[str]] = None,
                    tgt: Optional[Collection[str]] = None, any_: Optional[Collection[str]] = None,
                    types: Optional[Collection[str]] = None, min_confidence: Optional[float] = None,
                    offset: int = 0, limit: int = 100) -> List[str]:
    """The ids of a page of the draft's live edges in id order: leaving ``src``, entering ``tgt``,
    touching ``any_``, of a type among ``types`` (as spelled) and at least ``min_confidence``
    (none read as 0), as ``get_edges_from_state`` cuts it."""
    where, params = ["NOT c.dead"], {}
    for key, ends, cond in (("src", src, "c.src = ANY(:src) AND c.src IS NOT NULL"),
                            ("tgt", tgt, "c.tgt = ANY(:tgt) AND c.tgt IS NOT NULL"),
                            ("any", any_, "(c.src = ANY(:any) OR c.tgt = ANY(:any))")):
        if ends is not None:
            where.append(cond)
            params[key] = list(ends)
    if types is not None:
        where.append("c.ltype = ANY(:types)")
        params["types"] = list(types)
    if min_confidence is not None:
        where.append(f"(SELECT coalesce(v.confidence, 0) FROM {_EV} v WHERE v.graph_id = :g "
                     f"AND v.id = c.vid) >= :minc")
        params["minc"] = min_confidence
    # Main's edges with no end to start from are a walk of its primary key, in its order: sorted by
    # id, they would be a sort of every edge it has. The rest are few, and sorted.
    by = "" if d.main and src is None and tgt is None and any_ is None else ' COLLATE "C"'
    tail = f"ORDER BY c.eid{by} LIMIT :k"
    sql = (f"SELECT eid FROM ({_over(d, 'edge', 'c.eid', ' AND '.join(where), tail)}) t "
           f"ORDER BY eid{by} LIMIT :limit OFFSET :offset")
    return [r[0] for r in await _rows(s, d, sql, k=offset + limit, limit=limit, offset=offset,
                                      **params)]


async def edges_near(s, d: Draft, ids: Collection[str], cset: Collection[str],
                     lset: Optional[Collection[str]]) -> List[Tuple[str, str, str]]:
    """``[(id, source, target)]`` of the live edges touching ``ids`` that are not of a containment
    type (``cset``), and are of a type in ``lset`` when it is given (both upper case)."""
    where = ("NOT c.dead AND (c.src = ANY(:ids) OR c.tgt = ANY(:ids)) "
             "AND NOT (coalesce(upper(c.ltype), '') = ANY(:cset))")
    params = {"ids": list(ids), "cset": [t.upper() for t in cset]}
    if lset is not None:
        where += " AND upper(c.ltype) = ANY(:lset)"
        params["lset"] = [t.upper() for t in lset]
    return [(r[0], r[1], r[2]) for r in await _rows(
        s, d, f"SELECT eid, src, tgt FROM ({_over(d, 'edge', 'c.eid, c.src, c.tgt', where)}) t",
        **params)]


async def contained_in(s, d: Draft, parent: str, ids: Collection[str],
                       cset: Collection[str]) -> Set[str]:
    """Which of ``ids`` a live containment edge (``cset``) leaves ``parent`` for."""
    where = ("c.src = :p AND c.src IS NOT NULL AND c.tgt = ANY(:ids) AND NOT c.dead "
             "AND upper(c.ltype) = ANY(:cset)")
    return {r[0] for r in await _rows(s, d, f"SELECT tgt FROM ({_over(d, 'edge', 'c.tgt', where)}) t",
                                      p=parent, ids=list(ids), cset=[t.upper() for t in cset])}
