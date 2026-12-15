"""A draft's reads a page at a time, through the head pointers.

A draft holds a head pointer for each entity it changed; the rest of its state is ``main`` as it
stood when the draft branched. The service's draft reads started from every entity the draft ever
wrote, loaded each one's value, then filtered and sorted in Python: the whole draft on every read,
which a draft a half-million-row import made cannot afford.

Here a read finds its page in SQL, over the draft's state in up to three layers with the same
columns (:func:`_layers`):

* the draft's own head pointers, deletes included, since a draft's delete hides main's entity;
* ``main``'s head pointers for what the draft never wrote, that main has not changed since the
  branch point;
* when main moved on after the branch point, what it changed since, as it stood then. This is
  one backward probe of an entity's history for each entity main changed.

The caller then loads the values of that page only.

Names are read by key, one version row per head (a scalar subquery), never by joining the heads to
the version rows. On a partition a large import has just filled, the planner takes its estimate
of that join literally and loops over the graph's versions once per head
(``GraphVersioningService._newest_rows``).

This only applies to a draft of a graph that is no fork, read at its head, while the heads carry
identity (:func:`heads_identity.usable`). Otherwise :func:`draft_of` is ``None`` and the caller
reads the log as before.
"""
from __future__ import annotations

import asyncio
import bisect
import json
import logging
import re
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
#: How many of a draft's top-level nodes, or of its nodes of some types, are kept in (name, id)
#: order once a version of the draft (:class:`Orders`): its pages are slices of them. Past them a
#: page is found as before. As many as a view's health check reads of a top level.
KEPT = 20_000

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Draft:
    """A draft whose reads the head pointers answer."""
    graph_id: str
    draft_id: str
    main_id: str
    base: int       # the draft's branch point on main
    moved: bool     # main committed after it
    head: Optional[str] = None   # the draft's newest commit: what a version of its state is named by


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
                 branch.head_commit_id)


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

    async def get(self, key: tuple, build: Callable[[], Awaitable[list]], wait: float) -> Tuple[list, bool]:
        hit = self._items.get(key)
        if hit is not None:
            self._items.move_to_end(key)
            return hit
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
            return
        self._items[key] = task.result()
        while len(self._items) > self._held:
            self._items.popitem(last=False)

    def clear(self) -> None:
        self._items.clear()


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
    (:func:`_with`)."""
    heads = (f"SELECT h.entity_id AS eid, h.head_version_id AS vid, h.is_tombstone AS dead, h.urn, "
             f"h.entity_type AS etype, h.source_entity_id AS src, h.target_entity_id AS tgt, "
             f"h.edge_type AS ltype FROM {_HEADS} h WHERE h.graph_id = :g AND h.entity_kind = '{kind}'")
    main = f"{heads} AND h.branch_id = :m AND {_unwritten('h.entity_id')}"
    if not d.moved:
        return [f"{heads} AND h.branch_id = :d", main]
    main += (f" AND (SELECT v.commit_seq FROM {_VERSIONS[kind]} v WHERE v.graph_id = :g "
             f"AND v.id = h.head_version_id) <= :base")
    return [f"{heads} AND h.branch_id = :d", main, f"SELECT * FROM moved_{kind}s"]


def _with(d: Draft) -> str:
    """What main changed after the draft branched, as it stood at the branch point, a kind each
    (computed once a statement): one backward probe of each such entity's history, left out
    where the draft wrote it."""
    if not d.moved:
        return ""
    cols = {"node": "v.urn, v.entity_type AS etype, NULL::text AS src, NULL::text AS tgt, "
                    "NULL::text AS ltype",
            "edge": "NULL::text AS urn, NULL::text AS etype, NULLIF(v.source_entity_id, '') AS src, "
                    "NULLIF(v.target_entity_id, '') AS tgt, v.edge_type AS ltype"}
    return "WITH " + ", ".join(
        f"moved_{kind}s AS MATERIALIZED (SELECT r.* FROM (SELECT DISTINCT entity_id FROM {v} "
        f"WHERE graph_id = :g AND branch_id = :m AND commit_seq > :base) mv CROSS JOIN LATERAL ("
        f"SELECT v.entity_id AS eid, v.id AS vid, v.op = 'delete' AS dead, {cols[kind]} FROM {v} v "
        f"WHERE v.graph_id = :g AND v.entity_id = mv.entity_id AND v.branch_id = :m "
        f"AND v.commit_seq <= :base ORDER BY v.commit_seq DESC, v.created_at DESC LIMIT 1) r "
        f"WHERE {_unwritten('r.eid')})"
        for kind, v in _VERSIONS.items()) + " "


def _over(d: Draft, kind: str, cols: str, where: str, tail: str = "") -> str:
    """``SELECT cols … WHERE where tail`` over each layer of the draft's state of ``kind`` (``c``),
    UNION ALL'd."""
    return " UNION ALL ".join(f"(SELECT {cols} FROM ({layer}) c WHERE {where} {tail})"
                              for layer in _layers(d, kind))


def _name(vid: str) -> str:
    """A node's name for ordering, read by key from the version row ``vid`` names."""
    return (f"(SELECT coalesce(n.display_name, '') FROM {_NV} n WHERE n.graph_id = :g "
            f"AND n.id = {vid}) COLLATE \"C\"")


async def _rows(s, d: Draft, sql: str, **params) -> list:
    sql = _with(d) + sql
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


async def node_page(s, d: Draft, *, types=None, urns=None, q: str = "", offset: int = 0,
                    limit: int = 100) -> List[str]:
    """The ids of a page of the draft's live nodes in (name, id) order, as
    ``get_nodes_from_state`` cuts it."""
    params: dict = {}
    where = _node_where(types, urns, q, params)
    rows = await _rows(s, d, f"SELECT eid FROM ({_by_name(d, where)}) t "
                             f"ORDER BY nm, eid COLLATE \"C\" LIMIT :limit OFFSET :offset",
                       k=offset + limit, limit=limit, offset=offset, **params)
    return [r[0] for r in rows]


def _uncontained(d: Draft) -> str:
    """No live edge of a containment type (``:cset``, upper case) points at node ``c``."""
    return " AND ".join(
        f"NOT EXISTS (SELECT 1 FROM ({layer}) e WHERE e.tgt = c.eid AND e.tgt IS NOT NULL "
        f"AND NOT e.dead AND upper(e.ltype) = ANY(:cset))"
        for layer in _layers(d, "edge"))


async def top_level_page(s, d: Draft, *, cset: Collection[str], types=None, q: str = "",
                         cursor: Optional[str] = None, limit: int = 100) -> List[Tuple[str, str]]:
    """Up to ``limit + 1`` of the draft's top-level nodes (no live containment edge points at them)
    after ``cursor``, as ``[(id, name)]`` in (name, id) order. ``cursor``: a page's last (name, id)
    (:func:`cursor_after`), or a name, as the log's reader pages."""
    params: dict = {"cset": [t.upper() for t in cset]}
    where = f"{_node_where(types, None, q, params)} AND {_uncontained(d)}"
    after = ""
    if cursor is not None and cursor.startswith(CURSOR):
        params["cn"], params["ci"] = json.loads(cursor[len(CURSOR):])
        after = "WHERE (w.nm > :cn OR (w.nm = :cn AND w.eid COLLATE \"C\" > :ci))"
    elif cursor:
        params["cn"] = cursor
        after = "WHERE w.nm > :cn"
    rows = await _rows(s, d, f"SELECT eid, nm FROM ({_by_name(d, where, after)}) t "
                             f"ORDER BY nm, eid COLLATE \"C\" LIMIT :k", k=limit + 1, **params)
    return [(r[0], r[1]) for r in rows]


def cursor_after(name: str, eid: str) -> str:
    return CURSOR + json.dumps([name, eid])


def _node_at(col: str) -> str:
    """The name of the live node ``col`` names in the draft's state: its draft head, else its
    newest version on main at the branch point (one backward probe). No row when it is none."""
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
        f"CROSS JOIN LATERAL ({_node_at('k.tgt')}) n "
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
        f"ORDER BY e.tgt) k CROSS JOIN LATERAL ({_node_at('k.tgt')}) n",
        p=parent, cset=[t.upper() for t in cset])
    return [], int(total[0][0])


async def child_counts(s, d: Draft, ids: Collection[str], cset: Collection[str]) -> Dict[str, int]:
    """How many children each of ``ids`` holds: the targets of its live containment edges
    (``cset``), each once. A child held through two containment types, or a legacy copy, is one
    child, as FalkorDB and the version log count it (and as :func:`children_page` lists it)."""
    where = "c.src = ANY(:ids) AND c.src IS NOT NULL AND NOT c.dead AND upper(c.ltype) = ANY(:cset)"
    sql = f"SELECT src, count(DISTINCT tgt) FROM ({_over(d, 'edge', 'c.src, c.tgt', where)}) t GROUP BY src"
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
    tail = 'ORDER BY c.eid COLLATE "C" LIMIT :k'
    sql = (f"SELECT eid FROM ({_over(d, 'edge', 'c.eid', ' AND '.join(where), tail)}) t "
           'ORDER BY eid COLLATE "C" LIMIT :limit OFFSET :offset')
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
