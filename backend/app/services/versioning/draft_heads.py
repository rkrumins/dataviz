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

``main`` read at its head is read the same way (:func:`reader_of`), while FalkorDB can't serve it:
its own heads are its whole state, one layer. Once they carry their names too
(:func:`heads_identity.names_usable`), a page of its nodes in name order is a walk of
``ix_heads_names`` a type, merged, and a search finds the names that start with the text through
``ix_heads_name_prefix``, plus exact urns and qualified names; a page of the top level, the first
:data:`KEPT` of which are kept a version, as a draft's are, its first page in id order while they
are still being found past :data:`MAIN_ORDER_WAIT_SECS`. Until its heads are named, its nodes come
in id order (the primary key's), and a search finds exact urns and qualified names only.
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
#: Main's top level's cursor while its heads aren't named, or while its name order is still being
#: found: a page's last id.
ID_CURSOR = "~id:"
#: Past this many types, a page of main's nodes in name order is one sorted pass, not a walk a type.
WALKED_TYPES = 200
#: How many of a draft's top-level nodes, or of its nodes of some types, are kept in (name, id)
#: order once a version of the draft (:class:`Orders`): its pages are slices of them. Past them a
#: page is found as before. As many as a view's health check reads of a top level.
KEPT = 20_000
#: How long the first page of main's top level waits for its name order (:class:`Orders`), a pass
#: over every node once a version, before it answers in id order instead (:data:`ID_CURSOR`): at
#: millions of nodes the pass takes longer than a reader should wait.
MAIN_ORDER_WAIT_SECS = 5.0
#: How long after finding main's name order failed it isn't tried again; its first pages are in id
#: order meanwhile.
MAIN_ORDER_RETRY_SECS = 300.0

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
    names: bool = False   # main's heads carry their names, indexed (heads_identity.names_usable)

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
                 branch.head_commit_id)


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
    (:func:`_with`)."""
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


def _raw_name(vid: str) -> str:
    """A node's name, read by key from the version row ``vid`` names; ``''`` for none."""
    return f"(SELECT coalesce(n.display_name, '') FROM {_NV} n WHERE n.graph_id = :g AND n.id = {vid})"


def _name(vid: str) -> str:
    """A node's name for ordering, read by key from the version row ``vid`` names."""
    return f"{_raw_name(vid)} COLLATE \"C\""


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
    ``get_nodes_from_state`` cuts it. Of main: :func:`_main_page`'s order, ``q`` as typed."""
    if d.main:
        return [eid for eid, _nm in await _main_page(s, d, types=types, urns=urns, q=q,
                                                     offset=offset, limit=limit)]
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
    (:func:`cursor_after`), or a name, as the log's reader pages. Of main: :func:`_main_page`'s
    order, ``q`` as typed."""
    if d.main:
        return await _main_page(s, d, types=types, q=q, cset=cset, cursor=cursor, limit=limit + 1)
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


def cursor_after(name: Optional[str], eid: str) -> str:
    """The cursor of the page after a row ``(id, name)``; a name of ``None``: main's id order."""
    return ID_CURSOR + eid if name is None else CURSOR + json.dumps([name, eid])


# --------------------------------------------------------------------------- #
# main, read at its head                                                       #
# --------------------------------------------------------------------------- #
def _main_nodes() -> str:
    """Main's live node heads ``h``, as the names indexes' predicate states them."""
    return (f"{_HEADS} h WHERE h.graph_id = :g AND h.branch_id = :d AND h.entity_kind = 'node' "
            f"AND NOT h.is_tombstone")


def _nm(d: Draft) -> str:
    """Main's head ``h``'s name for ordering: the name it carries, once its heads are named."""
    return 'h.display_name COLLATE "C"' if d.names else _name("h.head_version_id")


def _lk(d: Draft) -> str:
    """Main's head ``h``'s lowercased name for ordering: ``ix_heads_name_prefix``'s key."""
    return ('lower(h.display_name) COLLATE "C"' if d.names
            else f"lower({_raw_name('h.head_version_id')}) COLLATE \"C\"")


def _main_uncontained() -> str:
    """No live edge of a containment type (``:cset``, upper case) points at main's head ``h``."""
    return (f"NOT EXISTS (SELECT 1 FROM {_HEADS} e WHERE e.graph_id = :g AND e.branch_id = :d "
            f"AND e.target_entity_id = h.entity_id AND e.target_entity_id IS NOT NULL "
            f"AND NOT e.is_tombstone AND upper(e.edge_type) = ANY(:cset))")


async def _main_types(s, d: Draft) -> List[Optional[str]]:
    """Main's live node types, a probe of ``ix_heads_names`` each (a skip scan), and ``None`` when
    a node has none. Past :data:`WALKED_TYPES`, one more than that."""
    first = f"SELECT h.entity_type FROM {_main_nodes()} AND h.entity_type IS NOT NULL"
    sql = (f"WITH RECURSIVE t(x, n) AS ((SELECT ty.entity_type, 1 FROM ({first} "
           f"ORDER BY h.entity_type LIMIT 1) ty) UNION ALL SELECT (SELECT h.entity_type "
           f"FROM {_main_nodes()} AND h.entity_type > t.x ORDER BY h.entity_type LIMIT 1), t.n + 1 "
           f"FROM t WHERE t.x IS NOT NULL AND t.n <= :most) "
           f"SELECT x FROM t WHERE x IS NOT NULL UNION ALL "
           f"SELECT NULL WHERE EXISTS (SELECT 1 FROM {_main_nodes()} AND h.entity_type IS NULL)")
    return [r[0] for r in await _rows(s, d, sql, most=WALKED_TYPES)]


def _by_type(types: Sequence[Optional[str]], params: dict) -> List[str]:
    """A condition on main's head ``h`` for each of ``types`` (``None``: of no type); past
    :data:`WALKED_TYPES`, one for them all."""
    if len(types) > WALKED_TYPES:
        params["types"] = [t for t in types if t is not None]
        some = "h.entity_type = ANY(:types)"
        return [f"({some} OR h.entity_type IS NULL)" if None in types else some]
    conds = []
    for i, t in enumerate(types):
        if t is None:
            conds.append("h.entity_type IS NULL")
        else:
            params[f"t{i}"] = t
            conds.append(f"h.entity_type = :t{i}")
    return conds


async def _main_page(s, d: Draft, *, types=None, urns=None, q: str = "", cset=None,
                     cursor: Optional[str] = None, offset: int = 0,
                     limit: int = 100) -> List[Tuple[str, Optional[str]]]:
    """``limit`` of main's live nodes after ``offset``, as ``[(id, name)]``: of a type among
    ``types``, by ``urns``, found by ``q`` (:func:`_found`), top-level when ``cset`` is given (no
    live containment edge points at them), and after ``cursor`` (:func:`cursor_after`).

    In (name, id) order once main's heads are named: a walk of ``ix_heads_names`` a type, merged,
    from the cursor on. Found by ``q``, in (lowercased name, id) order, the name in a row being the
    lowercased one. Until then in id order, the primary key's, with no name (a cursor that is no
    id reads from the start): a name order would be a pass over every node."""
    params: dict = {"k": limit, "o": offset}
    where: List[str] = []
    if cset is not None:
        where.append(_main_uncontained())
        params["cset"] = [t.upper() for t in cset]
    if q or urns is not None:
        if urns is not None:
            where.append("h.urn = ANY(:urns) AND h.urn IS NOT NULL")
            params["urns"] = list(urns)
        if types is not None:
            where.append("h.entity_type = ANY(:types)")
            params["types"] = list(types)
        return await _main_found(s, d, q, where, params, cursor)
    if not d.names or (cursor or "").startswith(ID_CURSOR):
        # Main's id order: a walk of the primary key.
        if types is not None:
            where.append("h.entity_type = ANY(:types)")
            params["types"] = list(types)
        if (cursor or "").startswith(ID_CURSOR):
            where.append("h.entity_id > :ci")
            params["ci"] = cursor[len(ID_CURSOR):]
        sql = (f"SELECT h.entity_id, NULL::text FROM {_main_nodes()} "
               f"{''.join(' AND ' + w for w in where)} ORDER BY h.entity_id LIMIT :k OFFSET :o")
        return [(r[0], r[1]) for r in await _rows(s, d, sql, **params)]
    if cursor is not None and cursor.startswith(CURSOR):
        params["cn"], params["ci"] = json.loads(cursor[len(CURSOR):])
        where.append('(h.display_name COLLATE "C", h.entity_id COLLATE "C") '
                     '> (CAST(:cn AS text), CAST(:ci AS text))')
    elif cursor:
        params["cn"] = cursor
        where.append('h.display_name COLLATE "C" > CAST(:cn AS text)')
    if types is None:
        types = await _main_types(s, d)
    if not types:
        return []
    conds = _by_type(sorted(set(types), key=lambda t: (t is None, t or "")), params)
    # Each type's walk is ordered and cut short on its own, then the few rows they give are sorted:
    # Postgres can't merge walks of a partitioned table in their index's order, so the walks alone
    # would be a sort of every node of every type.
    params["ko"] = limit + offset
    walks = " UNION ALL ".join(
        f"(SELECT h.entity_id AS eid, h.display_name AS nm FROM {_main_nodes()} "
        f"AND {c}{''.join(' AND ' + w for w in where)} "
        f'ORDER BY h.display_name COLLATE "C", h.entity_id COLLATE "C" LIMIT :ko)' for c in conds)
    sql = f'SELECT eid, nm FROM ({walks}) t ORDER BY nm COLLATE "C", eid COLLATE "C" LIMIT :k OFFSET :o'
    return [(r[0], r[1]) for r in await _rows(s, d, sql, **params)]


def _prefix() -> str:
    """Main's head ``h``'s lowercased name starts with ``:q``'s: a range of ``ix_heads_name_prefix``."""
    lk = 'lower(h.display_name) COLLATE "C"'
    return (f"{lk} >= lower(CAST(:q AS text)) COLLATE \"C\" "
            f"AND {lk} < (lower(CAST(:q AS text)) || chr(1114111)) COLLATE \"C\"")


async def _main_found(s, d: Draft, q: str, where: List[str], params: dict,
                      cursor: Optional[str]) -> List[Tuple[str, Optional[str]]]:
    """:func:`_main_page` by ``q`` or urns (``where`` holds them): main's live nodes whose name
    starts with ``q``, whatever its case (once main's heads are named), or whose urn or qualified
    name is ``q``, in (lowercased name, id) order; by urns alone, in (name, id) order."""
    if not q:
        order = _nm(d)
    else:
        order = _lk(d)
        params["q"] = q
    if cursor is not None and cursor.startswith(CURSOR):
        params["cn"], params["ci"] = json.loads(cursor[len(CURSOR):])
        where = [*where, f'({order}, h.entity_id COLLATE "C") > (CAST(:cn AS text), CAST(:ci AS text))']
    elif cursor and not cursor.startswith(ID_CURSOR):
        params["cn"] = cursor
        where = [*where, f"{order} > CAST(:cn AS text)"]
    and_where = "".join(" AND " + w for w in where)
    if not q:
        branches = [f"SELECT h.entity_id AS eid, {order} AS nm FROM {_main_nodes()}{and_where}"]
    else:
        # Each match a range of its own index, so none is a pass over the graph's nodes.
        branches = [f"SELECT h.entity_id AS eid, {order} AS nm FROM {_main_nodes()} "
                    f"AND h.{col} = :q AND h.{col} IS NOT NULL{and_where}"
                    for col in ("urn", "qualified_name")]
        if d.names:
            params["ko"] = params["k"] + params["o"]
            branches.append(f"SELECT h.entity_id AS eid, {order} AS nm FROM {_main_nodes()} "
                            f"AND {_prefix()}{and_where} "
                            f'ORDER BY {order}, h.entity_id COLLATE "C" LIMIT :ko')
    sql = (f"SELECT eid, nm FROM ({' UNION '.join(f'({b})' for b in branches)}) t "
           f'ORDER BY nm, eid COLLATE "C" LIMIT :k OFFSET :o')
    return [(r[0], r[1]) for r in await _rows(s, d, sql, **params)]


def _node_at(d: Draft, col: str) -> str:
    """The name of the live node ``col`` names in the draft's state: its draft head, else its
    newest version on main at the branch point (one backward probe). No row when it is none. Of
    main: its head."""
    if d.main:
        return (f"SELECT {_nm(d)} AS nm FROM {_main_nodes()} AND h.entity_id = {col}")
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
