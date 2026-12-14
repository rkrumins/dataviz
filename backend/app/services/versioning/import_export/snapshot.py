"""Snapshot reader — a versioned graph's state, read in pages, pinned to one commit.

What an export streams from. ``materialize_state`` builds a branch's whole state in memory, which
is fine for a canvas but not for a multi-GB export (every node and edge several times over, on a
1–2 GiB pod). This reads the same state a page at a time and holds only that page.

The state is a stack of LAYERS, bottom to top, each a set of version rows:

* a graph's ``main`` at a commit (a copy-on-write fork's ``main`` sits on its parent's ``main`` at
  the fork point, recursively) — :class:`VersionLayer`;
* a draft at a commit (an as-of export of a draft) — :class:`VersionLayer` on the draft branch;
* a draft's current staged state — :class:`HeadsLayer` over its ``entity_heads``.

An entity's state is the one in the TOPMOST layer that has a row for it (a delete there hides it),
exactly as ``_composed_state``/``_state_as_of`` compose it. Streaming a layer, each page drops the
entities a higher layer decides, found with one indexed point lookup per higher layer, so every
live entity comes out once, from its deciding layer, with no global sort or in-memory map.

A layer pinned to a commit seq never changes (version rows are only ever added), so it is read by ONE
query, streamed a page at a time (:func:`_stream`); pinning ``main`` to a commit seq makes the whole
export one consistent snapshot. A draft's current state is keyset-paged on ``entity_id`` in the
database's own collation, each page in a short session that sees the draft as it is then. A draft
read as it stands now has no seq to pin to; :func:`pinned_reads` gives such a reader one
transaction instead.
"""
from __future__ import annotations

import contextlib
import itertools
import os
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import AsyncIterator, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple, Union

from sqlalchemy import Text, any_, bindparam, cast, func, select, text, true
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.sql.expression import ClauseElement, Executable

from .. import db
from ..models import (BranchORM, CommitORM, EdgeVersionORM, EntityHeadORM, GraphORM, JobORM,
                      NodeVersionORM)
from ..service import _latest_versions, fork_base_at

#: Rows per page. Big enough that per-page overhead is noise, small enough to hold comfortably.
PAGE_SIZE = int(os.getenv("GRAPH_EXPORT_PAGE_SIZE", "2000"))
#: Ids per point lookup.
_LOOKUP_CHUNK = 5000
#: A lookup's ids (or urns), as one array (``= ANY``): an IN list of thousands is compiled one bind at
#: a time, and each length is a statement of its own to prepare and plan.
_ANY = any_(bindparam("ids", type_=ARRAY(Text)))
_TARGETS = any_(bindparam("tids", type_=ARRAY(Text)))
_VIDS = any_(bindparam("vids", type_=ARRAY(Text)))
#: How many entities a layer pinned before its branch's head may have to read at its seq — those the
#: branch changed since — for a key lookup to go through the heads' identity (:meth:`Snapshot.
#: _correction`); past it, that layer's keys are sought in its version log, as before.
_CORRECTION_MAX = int(os.getenv("GRAPHVER_HEADS_CORRECTION_MAX", "50000"))
#: The heads' identity columns a key lookup may ask by.
_KEY_COLUMNS = {"urn": "node", "qualified_name": "node", "source_entity_id": "edge",
                "target_entity_id": "edge"}
#: A branch's head pointers for the ids bound as ``ids``.
_HEADS = select(EntityHeadORM.entity_id, EntityHeadORM.head_version_id, EntityHeadORM.is_tombstone,
                EntityHeadORM.content_hash, EntityHeadORM.entity_kind).where(
    EntityHeadORM.graph_id == bindparam("graph_id"), EntityHeadORM.branch_id == bindparam("branch_id"),
    EntityHeadORM.entity_id == _ANY)
# The live heads from each pair's source to its target (:meth:`Snapshot.edges_by_pairs`): each
# pair's ends bound into its own probe (LATERAL; OFFSET 0 keeps the planner from flattening it back
# into a join). As a join, a draft its statistics still thought small was hashed whole, every edge
# it held, for each chunk of pairs.
_PAIRS = text(
    f"SELECT x.entity_id FROM unnest(:srcs, :tgts) AS p(s, t) CROSS JOIN LATERAL ("
    f"SELECT h.entity_id FROM {EntityHeadORM.__table__.fullname} h WHERE h.graph_id = :g "
    "AND h.branch_id = :b AND h.source_entity_id = p.s AND h.target_entity_id = p.t "
    "AND h.source_entity_id IS NOT NULL AND NOT h.is_tombstone OFFSET 0) AS x"
).bindparams(bindparam("srcs", type_=ARRAY(Text)), bindparam("tgts", type_=ARRAY(Text)))
#: Up to this many targets (an import window's), ``edge_ids_between`` seeks both ends in SQL; past it
#: (a view's every node), the sources alone, the targets checked here: so many chunks of both would
#: multiply into too many statements.
_BOTH_ENDS_MAX = 4 * _LOOKUP_CHUNK

#: The session every read here goes through while :func:`pinned_reads` is open.
_PINNED: ContextVar[Optional[AsyncSession]] = ContextVar("snapshot_pinned_reads", default=None)


@contextlib.asynccontextmanager
async def _session():
    """The pinned session inside :func:`pinned_reads`; else a short session of the read's own."""
    pinned = _PINNED.get()
    if pinned is not None:
        yield pinned
        return
    async with db.graphver_session() as s:
        yield s


@contextlib.asynccontextmanager
async def pinned_reads():
    """Every read of a snapshot opened and read inside this block comes from ONE ``REPEATABLE READ
    READ ONLY`` transaction: one state of the database, whatever commits meanwhile.

    For a draft read as it stands now — its staged heads are not pinned to any commit, so a long
    export reading it page by page in sessions of their own could take edges to nodes it never
    wrote, or nodes and edges from two different states, as the draft is edited under it. On a
    connection of its own (the NullPool one long-held locks use), not one of the pool's sized for
    short window transactions. Reads only, in one task, one at a time."""
    async with db.graphver_lock_session() as s:
        await s.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        token = _PINNED.set(s)
        try:
            yield
        finally:
            _PINNED.reset(token)


@dataclass(frozen=True)
class Winner:
    """An entity's deciding row in one layer: its version (or that it was deleted there)."""

    entity_id: str
    live: bool
    version_id: Optional[str] = None
    graph_id: Optional[str] = None        # the graph whose rows hold the version (a fork's base)
    content_hash: Optional[str] = None
    urn: Optional[str] = None             # node
    qualified_name: Optional[str] = None  # node
    entity_type: Optional[str] = None     # node
    source_id: Optional[str] = None       # edge
    target_id: Optional[str] = None       # edge
    edge_type: Optional[str] = None       # edge
    #: The version's payload as JSON text, when the read asked for it (an export's pages do). Text,
    #: so the event loop only moves bytes and the caller parses it off the loop.
    payload: Optional[str] = field(default=None, compare=False)


def _model(kind: str):
    return NodeVersionORM if kind == "node" else EdgeVersionORM


def _columns(model, kind: str, payload: bool = False):
    base = [model.entity_id, model.id, model.op, model.content_hash]
    if kind == "node":
        base += [model.urn, model.qualified_name, model.entity_type]
    else:
        base += [model.source_entity_id, model.target_entity_id, model.edge_type]
    return base + [cast(model.payload, Text)] if payload else base


def _winner(kind: str, graph_id: str, row) -> Winner:
    live = row[2] != "delete"
    payload = row[7] if len(row) > 7 else None
    if kind == "node":
        return Winner(row[0], live, row[1], graph_id, row[3],
                      urn=row[4], qualified_name=row[5], entity_type=row[6], payload=payload)
    return Winner(row[0], live, row[1], graph_id, row[3],
                  source_id=row[4], target_id=row[5], edge_type=row[6], payload=payload)


def _chunks(items: Sequence[str], n: int) -> Iterable[Sequence[str]]:
    for i in range(0, len(items), n):
        yield items[i:i + n]


class _DeclareCursor(Executable, ClauseElement):
    """``DECLARE <name> NO SCROLL CURSOR FOR <query>``, the query's values sent as parameters."""

    inherit_cache = False

    def __init__(self, name: str, query) -> None:
        self.name, self.query = name, query


@compiles(_DeclareCursor)
def _compile_declare(element: _DeclareCursor, compiler, **kw) -> str:
    return f"DECLARE {element.name} NO SCROLL CURSOR FOR {compiler.process(element.query, **kw)}"


#: Names the cursors :func:`_stream` declares: unique in any transaction, a pinned one included.
_CURSORS = itertools.count()


#: Plan the cursor :func:`_stream` declares next to merge its inputs (``merge``)...
_MERGE_JOINS = text("SELECT set_config('enable_hashjoin', 'off', true), "
                    "set_config('enable_nestloop', 'off', true), "
                    "set_config('plan_cache_mode', 'force_custom_plan', true)")
#: ...and every statement after it as before.
_ANY_JOINS = (text("SET LOCAL enable_hashjoin TO DEFAULT"), text("SET LOCAL enable_nestloop TO DEFAULT"))


async def _stream(stmt, size: int, merge: bool = False) -> AsyncIterator[Sequence]:
    """``stmt``'s rows, ``size`` at a time, from ONE execution read through a server-side cursor.

    Not keyset pages (``… WHERE entity_id > :after … LIMIT :size``): each of those is planned on its
    own, and Postgres estimates how many rows a layer's ``DISTINCT ON`` yields from the partitioned
    table's own statistics, which autovacuum never collects. Without them it expects 200, so a page
    of 2,000 looks like the whole result, and each page sorted every version row after it: about
    500 entities a second on 2M nodes, hours for a large graph. Read once, the rows are sorted (or
    walked in index order) once, whatever the plan. The cursor's transaction stays open while the
    rows are read: the pinned one inside :func:`pinned_reads`, else a pooled session's, held for
    the read.

    The cursor is declared in SQL, which Postgres plans to start fast, not the wire protocol's
    (``yield_per``), which it plans for the whole result. Planned for the whole result, a layer read
    as of an earlier commit (a past revision, a draft behind main, a fork's parent) and any layer
    whose statement's plan Postgres had cached generic scanned every version row and sorted it
    before the first page: 2 s for 1.2M versions, spilled to disk, and growing with the history.

    ``merge``: for a statement whose joins are on entity ids its inputs' indexes hold in order
    (an anti-join of one branch's heads against another's, or a job's staged rows): planned to merge
    them, so it reads each input once in order, whatever Postgres estimates. Left to choose, it may
    probe an index for each row, and on a job's staged rows, whose statistics were taken before
    they matched anything, it can pick an index that reads every row of the job for each one."""
    name = f"gv_snapshot_{next(_CURSORS)}"
    async with _session() as s:
        if merge:
            await s.execute(_MERGE_JOINS)
        await s.execute(_DeclareCursor(name, stmt))
        if merge:                      # the cursor's plan is made: the session's next ones are not
            for reset in _ANY_JOINS:
                await s.execute(reset)
        try:
            while True:
                rows = (await s.execute(text(f"FETCH FORWARD {int(size)} FROM {name}"))).all()
                if rows:
                    yield rows
                if len(rows) < size:
                    return
        finally:
            with contextlib.suppress(Exception):        # a transaction that failed has closed it
                await s.execute(text(f"CLOSE {name}"))


@dataclass(frozen=True)
class VersionLayer:
    """A branch's version rows at ``commit_seq <= seq`` — the winner per entity is its newest."""

    graph_id: str
    branch_id: str
    seq: int

    def _winners(self, kind: str, payload: bool = False):
        model = _model(kind)
        return (select(*_columns(model, kind, payload))
                .where(model.graph_id == self.graph_id, model.branch_id == self.branch_id,
                       model.commit_seq <= self.seq)
                .order_by(model.entity_id, model.commit_seq.desc(), model.created_at.desc())
                .distinct(model.entity_id))

    async def scan(self, kind: str, size: int, payload: bool = False,
                   limit: Optional[int] = None) -> AsyncIterator[List[Winner]]:
        """Every winner of ``kind`` (the first ``limit``), in id order, ``size`` at a time, from one
        query (:func:`_stream`): rows at or below the seq never change, so one read is the layer."""
        stmt = self._winners(kind, payload)
        async for rows in _stream(stmt if limit is None else stmt.limit(limit), size):
            yield [_winner(kind, self.graph_id, r) for r in rows]

    async def lookup(self, kind: str, entity_ids: Sequence[str], payload: bool = False) -> Dict[str, Winner]:
        """The winners among ``entity_ids`` — each one's newest version at or before ``seq``, at any
        depth of history. The branch's head pointer names its newest version of every entity it
        ever wrote, so one with no head here has no row here, and one whose head version is at or
        before ``seq`` is that version: a primary-key read of the heads, then of their versions by
        id. Only an entity changed after ``seq`` (or a head without its row in this kind's table)
        is probed in the log, one backward index probe each (:func:`_latest_versions`) — where a
        ``DISTINCT ON`` sorted every version each entity ever had, on every branch, payloads
        included. Two statements, never one join: on a partition a large import has just filled,
        the planner's stale estimate loops over the versions once per head. With
        ``GRAPHVER_HEADS_INDEX_READS`` off, every id is probed in the log."""
        from .. import heads_identity

        model = _model(kind)
        columns = _columns(model, kind, payload)
        by_vid = select(*columns, model.commit_seq).where(model.graph_id == self.graph_id, model.id == _VIDS)
        probe_stmt = _latest_versions(model, columns[1:], self.graph_id, self.branch_id, self.seq)
        ids = list(dict.fromkeys(entity_ids))
        out: Dict[str, Winner] = {}
        if not ids:
            return out
        async with _session() as s:
            if not heads_identity.reads_enabled():
                for chunk in _chunks(ids, _LOOKUP_CHUNK):
                    for r in (await s.execute(probe_stmt, {"ids": list(chunk)})).all():
                        out[r[0]] = _winner(kind, self.graph_id, r)
                return out
            for chunk in _chunks(ids, _LOOKUP_CHUNK):
                heads = (await s.execute(_HEADS, {"graph_id": self.graph_id, "branch_id": self.branch_id,
                                                  "ids": list(chunk)})).all()
                if not heads:
                    continue
                rows = {r[1]: r for r in (await s.execute(by_vid, {"vids": [h[1] for h in heads]})).all()}
                probe = []
                for eid, vid, *_rest in heads:
                    r = rows.get(vid)
                    if r is not None and r[-1] <= self.seq:
                        out[eid] = _winner(kind, self.graph_id, r[:-1])
                    else:
                        probe.append(eid)
                if probe:
                    for r in (await s.execute(probe_stmt, {"ids": probe})).all():
                        out[r[0]] = _winner(kind, self.graph_id, r)
        return out


@dataclass(frozen=True)
class HeadsLayer:
    """A draft's current state: its own ``entity_heads`` (staged and committed changes alike)."""

    graph_id: str
    branch_id: str

    def _heads(self, kind: str, payload: bool = False):
        model = _model(kind)
        return (select(EntityHeadORM.entity_id, EntityHeadORM.head_version_id, EntityHeadORM.is_tombstone,
                       EntityHeadORM.content_hash, *_columns(model, kind, payload)[4:])
                .select_from(EntityHeadORM)
                .outerjoin(model, (model.graph_id == EntityHeadORM.graph_id)
                           & (model.id == EntityHeadORM.head_version_id))
                .where(EntityHeadORM.graph_id == self.graph_id, EntityHeadORM.branch_id == self.branch_id,
                       EntityHeadORM.entity_kind == kind))

    def _winner(self, kind: str, row) -> Winner:
        eid, vid, tomb, chash = row[0], row[1], row[2], row[3]
        return _winner(kind, self.graph_id, (eid, vid, "delete" if tomb else "update", chash, *row[4:]))

    async def page(self, kind: str, after: Optional[str], limit: int, payload: bool = False) -> List[Winner]:
        stmt = self._heads(kind, payload).order_by(EntityHeadORM.entity_id)
        if after is not None:
            stmt = stmt.where(EntityHeadORM.entity_id > after)
        async with _session() as s:
            rows = (await s.execute(stmt.limit(limit))).all()
        return [self._winner(kind, r) for r in rows]

    async def scan(self, kind: str, size: int, payload: bool = False,
                   limit: Optional[int] = None) -> AsyncIterator[List[Winner]]:
        """Every head of ``kind`` (the first ``limit``), in id order, ``size`` at a time: a query a
        page, each seeing the draft as it is then (a replace import deletes as it reads)."""
        after: Optional[str] = None
        while limit is None or limit > 0:
            want = size if limit is None else min(size, limit)
            page = await self.page(kind, after, want, payload)
            if page:
                yield page
            if len(page) < want:
                return
            after = page[-1].entity_id
            limit = None if limit is None else limit - want

    async def lookup(self, kind: str, entity_ids: Sequence[str], payload: bool = False) -> Dict[str, Winner]:
        """The draft's heads among ``entity_ids`` of ``kind``: the heads by primary key, then their
        version rows by id — two statements, never one join (a join planned on a partition an
        import has just filled loops over the versions once per head). A head whose version row
        is not in ``kind``'s table reads as it did through the join: its identity unknown."""
        model = _model(kind)
        by_vid = select(*_columns(model, kind, payload)).where(model.graph_id == self.graph_id,
                                                                model.id == _VIDS)
        ids = list(dict.fromkeys(entity_ids))
        out: Dict[str, Winner] = {}
        if not ids:
            return out
        width = len(_columns(model, kind, payload)) - 4          # the identity columns and payload
        async with _session() as s:
            for chunk in _chunks(ids, _LOOKUP_CHUNK):
                heads = [h for h in (await s.execute(_HEADS, {
                    "graph_id": self.graph_id, "branch_id": self.branch_id, "ids": list(chunk)})).all()
                    if h[4] == kind]
                if not heads:
                    continue
                rows = {r[1]: r for r in (await s.execute(by_vid, {"vids": [h[1] for h in heads]})).all()}
                for eid, vid, tomb, chash, _kind in heads:
                    r = rows.get(vid)
                    rest = tuple(r[4:]) if r is not None else (None,) * width
                    out[eid] = self._winner(kind, (eid, vid, tomb, chash, *rest))
        return out


Layer = Union[VersionLayer, HeadsLayer]


class _Correction:
    """What a pinned layer's branch changed after the layer's seq (:meth:`Snapshot._correction`):
    the entity ids, each one's winner at the seq by kind, and the branch head read up to."""

    __slots__ = ("head", "ids", "winners", "too_large")

    def __init__(self, seq: int) -> None:
        self.head = seq
        self.ids: Set[str] = set()
        self.winners: Dict[str, Dict[str, Winner]] = {"node": {}, "edge": {}}
        self.too_large = False


def _heads_table() -> str:
    return EntityHeadORM.__table__.fullname


def _commits_table() -> str:
    from ..models import CommitORM
    return CommitORM.__table__.fullname


class Snapshot:
    """One pinned view of a versioned graph's state, readable a page at a time."""

    def __init__(self, layers: List[Layer], *, graph_id: str, branch_id: str, main_branch_id: str,
                 as_of_seq: Optional[int], page_size: int = PAGE_SIZE,
                 base_seq: Optional[int] = None) -> None:
        self.layers = layers
        self.graph_id = graph_id
        self.branch_id = branch_id
        self.main_branch_id = main_branch_id
        #: The commit ``main`` is pinned to (the seq an export reports and a re-read repeats).
        self.as_of_seq = as_of_seq
        #: A draft's base: the commit of ``main`` it reads main at (None on main).
        self.base_seq = base_seq
        self.page_size = page_size
        #: Whether key lookups go through the heads' identity (heads_identity.usable), once asked.
        self._keyed: Optional[bool] = None
        #: Per pinned layer (by position): what its branch changed after its seq (:meth:`_correction`).
        self._corrections: Dict[int, "_Correction"] = {}
        #: Within :meth:`reading_once`, each entity's :meth:`lookup_live` answer by ``(kind, id)``:
        #: its winner (None when not live) and whether that was read with its payload.
        self._memo: Optional[Dict[Tuple[str, str], Tuple[Optional[Winner], bool]]] = None

    @property
    def is_draft(self) -> bool:
        return self.branch_id != self.main_branch_id

    def main_at_base(self) -> "Snapshot":
        """The ``main`` a draft reads: its layers below its own, at its base (a fork's with its
        parent's under them). A snapshot of main is that already."""
        if not self.is_draft:
            return self
        return Snapshot(self.layers[:-1], graph_id=self.graph_id, branch_id=self.main_branch_id,
                        main_branch_id=self.main_branch_id, as_of_seq=self.base_seq,
                        page_size=self.page_size)

    async def iter_live(self, kind: str, payload: bool = False,
                        limit: Optional[int] = None) -> AsyncIterator[List[Winner]]:
        """Every live entity of ``kind``, once each, a page at a time (order: by layer, then id),
        with each version's payload when ``payload``. ``limit`` reads only each layer's first
        ``limit`` entities, for a caller that wants a few (a starter template's rows)."""
        for i, layer in enumerate(self.layers):
            above = self.layers[i + 1:]
            async with contextlib.aclosing(layer.scan(kind, self.page_size, payload, limit)) as pages:
                async for page in pages:
                    decided: Set[str] = set()
                    ids = [w.entity_id for w in page]
                    for upper in above:
                        decided |= (await upper.lookup(kind, ids)).keys()
                    live = [w for w in page if w.live and w.entity_id not in decided]
                    if live:
                        yield live

    @contextlib.contextmanager
    def reading_once(self):
        """Within the block, :meth:`lookup_live` reads each entity once and answers again from
        that read: a window's lookups name its entities by id, then by key, then for their
        payloads, and read each up to three times. Only while nothing writes; the draft moves with
        each window's write."""
        self._memo = {}
        try:
            yield self
        finally:
            self._memo = None

    async def lookup_live(self, kind: str, entity_ids: Iterable[str], payload: bool = False) -> Dict[str, Winner]:
        """The live entities among ``entity_ids`` (deciding layer first, top down), with each
        version's payload when ``payload``. Within :meth:`reading_once`, each read once."""
        memo = self._memo
        if memo is None:
            return await self._read_live(kind, entity_ids, payload)
        out: Dict[str, Winner] = {}
        unread: Set[str] = set()
        for eid in set(entity_ids):
            known = memo.get((kind, eid))
            if known is None or (payload and not known[1]):
                unread.add(eid)
            elif known[0] is not None:
                out[eid] = known[0]
        if unread:
            found = await self._read_live(kind, unread, payload)
            for eid in unread:
                w = found.get(eid)
                memo[(kind, eid)] = (w, payload or w is None)
                if w is not None:
                    out[eid] = w
        return out

    async def _read_live(self, kind: str, entity_ids: Iterable[str], payload: bool) -> Dict[str, Winner]:
        remaining = set(entity_ids)
        out: Dict[str, Winner] = {}
        for layer in reversed(self.layers):
            if not remaining:
                break
            found = await layer.lookup(kind, list(remaining), payload)
            for eid, w in found.items():
                if w.live:
                    out[eid] = w
            remaining -= found.keys()
        return out

    async def import_points(self, limit: int) -> Dict[str, List[int]]:
        """``{branch id: [commit seq, …]}``: the commits that published an import (a ``squash_publish``
        of an ``ingest`` job's draft), the ``limit`` newest on each published layer, at or before its
        seq. What another environment may hold of an entity is a version that arrived here from it
        (``priorVersions``), or one a view's package sent (``Selection.priors``). One read per
        layer, on the branch's commits."""
        out: Dict[str, List[int]] = {}
        async with _session() as s:
            for layer in self.layers:
                if not isinstance(layer, VersionLayer):
                    continue
                drafts = select(JobORM.branch_id).where(
                    JobORM.job_type == "ingest", JobORM.graph_id == layer.graph_id,
                    JobORM.branch_id.is_not(None))
                seqs = (await s.execute(
                    select(CommitORM.commit_seq)
                    .where(CommitORM.graph_id == layer.graph_id, CommitORM.branch_id == layer.branch_id,
                           CommitORM.kind == "squash_publish", CommitORM.commit_seq <= layer.seq,
                           CommitORM.source_branch_id.in_(drafts))
                    .order_by(CommitORM.commit_seq.desc()).limit(limit))).scalars().all()
                if seqs:
                    out[layer.branch_id] = list(seqs)
        return out

    async def arrived_versions(self, kind: str, entity_ids: Iterable[str],
                               points: Mapping[str, Sequence[int]]) -> Dict[str, List[str]]:
        """``{entity id: [content hash, …]}``, newest first: the versions of ``entity_ids`` that
        published imports made (:meth:`import_points`), top layer first. A deletion is no version to
        hold. One read per layer: a backward probe of ``ix_*_entity_hist`` per id over the seqs its
        imports span (as :func:`~..service._latest_versions`), so it costs what those ids hold
        there, never what the rest of the graph, or another graph, made then."""
        ids = [e for e in dict.fromkeys(entity_ids) if e]
        out: Dict[str, List[str]] = {}
        if not ids:
            return out
        model = _model(kind)
        each = func.unnest(bindparam("ids", type_=ARRAY(Text))).table_valued("e").render_derived(name="i")
        async with _session() as s:
            for layer in reversed(self.layers):
                seqs = points.get(layer.branch_id) if isinstance(layer, VersionLayer) else None
                if not seqs:
                    continue
                wanted = set(seqs)
                came = (select(model.content_hash.label("h"), model.commit_seq.label("seq"))
                        .where(model.graph_id == layer.graph_id, model.branch_id == layer.branch_id,
                               model.entity_id == each.c.e, model.op != "delete",
                               model.commit_seq.between(min(seqs), max(seqs)))
                        .order_by(model.commit_seq.desc())
                        .lateral("v"))
                stmt = select(each.c.e, came.c.h, came.c.seq).select_from(each.join(came, true()))
                for chunk in _chunks(ids, _LOOKUP_CHUNK):
                    found: Dict[str, List[Tuple[int, str]]] = {}
                    for eid, h, seq in (await s.execute(stmt, {"ids": list(chunk)})).all():
                        if seq in wanted:
                            found.setdefault(eid, []).append((seq, h))
                    for eid, made in found.items():
                        seen = out.setdefault(eid, [])
                        for _seq, h in sorted(made, reverse=True):
                            if h not in seen:
                                seen.append(h)
        return out

    def _branches(self) -> Dict[str, List[str]]:
        """The branches the layers read, by graph: the only rows a candidate can come from (other
        drafts' rows would only be read to be thrown away)."""
        out: Dict[str, Set[str]] = {}
        for layer in self.layers:
            out.setdefault(layer.graph_id, set()).add(layer.branch_id)
        return {gid: sorted(bids) for gid, bids in out.items()}

    async def nodes_by_urn(self, urns: Iterable[str]) -> Dict[str, str]:
        """``urn -> entity_id`` for the live nodes carrying these URNs."""
        live = await self._nodes_by(NodeVersionORM.urn, "urn", urns)
        return {w.urn: eid for eid, w in live.items()}

    async def nodes_by_qname(self, qnames: Iterable[str]) -> Dict[str, Optional[str]]:
        """``qualifiedName -> entity_id`` for the live nodes carrying these qualified names — or
        ``None`` for one that several carry: a qualifiedName is not unique, and then it names none
        of them."""
        out: Dict[str, Optional[str]] = {}
        for eid, w in (await self._nodes_by(NodeVersionORM.qualified_name, "qualified_name", qnames)).items():
            out[w.qualified_name] = None if w.qualified_name in out else eid
        return out

    # -- Key lookups: through the heads' identity, or the version log --------------------------- #
    async def _keyed_ok(self) -> bool:
        """Whether key lookups may go through the heads' identity (heads_identity.usable): every
        layer's graph backfilled, the indexes valid, reads on. Asked once a snapshot."""
        if self._keyed is None:
            from .. import heads_identity
            async with _session() as s:
                self._keyed = await heads_identity.usable(s, {layer.graph_id for layer in self.layers})
        return self._keyed

    async def _correction(self, index: int, layer: "VersionLayer") -> Optional["_Correction"]:
        """What ``layer``'s branch changed after the layer's seq, up to its head now: each such
        entity's winner AT the seq (absent: not there then), read once and kept, then only what
        later commits add. The heads say what an entity is at the branch's head; for one changed
        since the seq, this says what it was at the seq. None past ``_CORRECTION_MAX`` entities:
        the layer's keys are then sought in its log."""
        corr = self._corrections.setdefault(index, _Correction(layer.seq))
        if corr.too_large:
            return None
        async with _session() as s:
            head = (await s.execute(text(
                f"SELECT max(commit_seq) FROM {_commits_table()} WHERE graph_id = :g AND branch_id = :b"),
                {"g": layer.graph_id, "b": layer.branch_id})).scalar() or 0
            if head <= corr.head:
                return corr
            fresh: Dict[str, Set[str]] = {}
            for kind in ("node", "edge"):
                model = _model(kind)
                ids = (await s.execute(
                    select(model.entity_id).where(
                        model.graph_id == layer.graph_id, model.branch_id == layer.branch_id,
                        model.commit_seq > corr.head, model.commit_seq <= head)
                    .distinct().limit(_CORRECTION_MAX + 1))).scalars().all()
                fresh[kind] = set(ids) - corr.ids
        if len(corr.ids) + sum(len(v) for v in fresh.values()) > _CORRECTION_MAX:
            corr.too_large = True
            return None
        for kind, ids in fresh.items():
            if ids:
                corr.winners[kind].update(await layer.lookup(kind, list(ids)))
                corr.ids |= ids
        corr.head = head
        return corr

    async def _key_hits(self, column: str, values: Iterable[str],
                        edge_types: Optional[Sequence[str]] = None) -> Optional[Set[str]]:
        """The entities that may hold one of ``values`` in ``column`` (``_KEY_COLUMNS``) in this
        snapshot: each layer's heads that carry one now (an index probe each), and, of what a pinned
        layer's branch changed since its seq, those that carried one then. A superset — a caller
        reads each candidate's winner (:meth:`lookup_live`) and keeps those whose value matches.
        ``edge_types`` (upper-cased): only edges of those types. None when the heads can't answer
        for a layer: its keys are sought in the log."""
        vals = [v for v in dict.fromkeys(values) if v]
        if not vals or not await self._keyed_ok():
            return None if vals else set()
        kind = _KEY_COLUMNS[column]
        attr = {"urn": "urn", "qualified_name": "qualified_name", "source_entity_id": "source_id",
                "target_entity_id": "target_id"}[column]
        wanted = set(vals)
        types = sorted(edge_types) if edge_types is not None else None
        hits: Set[str] = set()
        stmt = text(f"SELECT entity_id FROM {_heads_table()} WHERE graph_id = :g AND branch_id = :b "
                    f"AND {column} = ANY(:vals) AND {column} IS NOT NULL AND NOT is_tombstone"
                    + (" AND upper(edge_type) = ANY(:types)" if types is not None else "")
                    ).bindparams(bindparam("vals", type_=ARRAY(Text)),
                                 *([bindparam("types", type_=ARRAY(Text))] if types is not None else []))
        async with _session() as s:
            for layer in self.layers:
                for chunk in _chunks(vals, _LOOKUP_CHUNK):
                    hits.update((await s.execute(stmt, {"g": layer.graph_id, "b": layer.branch_id,
                                                        "vals": list(chunk),
                                                        **({"types": types} if types is not None else {})
                                                        })).scalars())
        # The corrections after the heads: every commit that moved a head read above is at or
        # before the branch head they read up to, so what it changed is among them.
        for i, layer in enumerate(self.layers):
            if isinstance(layer, VersionLayer):
                corr = await self._correction(i, layer)
                if corr is None:
                    return None
                hits.update(eid for eid, w in corr.winners[kind].items() if getattr(w, attr) in wanted
                            and (types is None or str(w.edge_type or "").upper() in types))
        return hits

    async def _log_hits(self, model, column, values: Iterable[str],
                        edge_types: Optional[Sequence[str]] = None) -> Set[str]:
        """The entities any version of which on the layers' branches carried one of ``values`` in
        ``column`` (``edge_types``, upper-cased: and was an edge of one of those types): what a key
        lookup searched before the heads' identity, and still does when the heads can't answer."""
        vals = [v for v in dict.fromkeys(values) if v]
        out: Set[str] = set()
        async with _session() as s:
            for graph_id, branches in self._branches().items():
                stmt = select(model.entity_id).where(
                    model.graph_id == graph_id, model.branch_id.in_(branches), column == _ANY,
                    *([func.upper(model.edge_type).in_(sorted(edge_types))] if edge_types is not None
                      else [])).distinct()
                for chunk in _chunks(vals, _LOOKUP_CHUNK):
                    out.update(r[0] for r in (await s.execute(stmt, {"ids": list(chunk)})).all())
        return out

    async def _nodes_by(self, column, attr: str, keys: Iterable[str]) -> Dict[str, Winner]:
        """The live nodes whose ``attr`` is one of ``keys``, by entity id."""
        wanted = [k for k in dict.fromkeys(keys) if k]
        if not wanted:
            return {}
        candidates = await self._key_hits(attr, wanted)
        if candidates is None:
            candidates = await self._log_hits(NodeVersionORM, column, wanted)
        live = await self.lookup_live("node", candidates)
        wanted_set = set(wanted)
        return {eid: w for eid, w in live.items() if getattr(w, attr) in wanted_set}

    async def edge_ids_between(self, sources: Iterable[str], targets: Iterable[str]) -> List[str]:
        """The ids of the live edges from one of ``sources`` to one of ``targets`` — every copy of
        a (source, target, type), as a replace scoped to a view deletes the ones no row matched.
        Through the heads' identity, the sources' current edges (their degree, not their
        history); else, up to ``_BOTH_ENDS_MAX`` targets, both ends sought in the log
        (``ix_ev_source``, ``ix_ev_target``). When the pairs are known — an import's rows name
        them — :meth:`edges_by_pairs` reads only those."""
        return sorted(await self._live_between(sources, targets))

    async def _live_between(self, sources: Iterable[str], targets: Iterable[str]) -> Dict[str, Winner]:
        """The live edges from one of ``sources`` to one of ``targets``, by entity id."""
        sources, targets = set(sources), set(targets)
        candidates = await self._heads_edges_between(sources, targets)
        if candidates is None:
            candidates = await self._log_edges_between(sources, targets)
        live = await self.lookup_live("edge", candidates)
        return {eid: w for eid, w in live.items() if w.source_id in sources and w.target_id in targets}

    async def _heads_edges_between(self, sources: Set[str], targets: Set[str]) -> Optional[Set[str]]:
        """:meth:`edge_ids_between`'s candidates through the heads' identity: each layer's live heads
        from one of ``sources`` — and, up to ``_BOTH_ENDS_MAX`` targets, to one of ``targets``, so a
        hub's other edges are never read out. The target is a filter, not a second index key: on
        Postgres 16 two arrays on two index columns are searched as every pair of their values.
        With what a pinned layer's branch changed since its seq (:meth:`_correction`). None when
        the heads can't answer."""
        srcs = [v for v in sources if v]
        if not srcs:
            return set()
        if not await self._keyed_ok():
            return None
        both = len(targets) <= _BOTH_ENDS_MAX
        stmt = text(
            f"SELECT entity_id FROM {_heads_table()} WHERE graph_id = :g AND branch_id = :b "
            "AND source_entity_id = ANY(:srcs) AND source_entity_id IS NOT NULL AND NOT is_tombstone"
            + (" AND (target_entity_id || '') = ANY(:tgts)" if both else "")
        ).bindparams(bindparam("srcs", type_=ARRAY(Text)),
                     *([bindparam("tgts", type_=ARRAY(Text))] if both else []))
        tgts = sorted(targets)
        out: Set[str] = set()
        async with _session() as s:
            for layer in self.layers:
                for chunk in _chunks(sorted(srcs), _LOOKUP_CHUNK):
                    out.update((await s.execute(stmt, {"g": layer.graph_id, "b": layer.branch_id,
                                                       "srcs": list(chunk), **({"tgts": tgts} if both else {})
                                                       })).scalars())
        for i, layer in enumerate(self.layers):          # after the heads (see _key_hits)
            if isinstance(layer, VersionLayer):
                corr = await self._correction(i, layer)
                if corr is None:
                    return None
                out.update(eid for eid, w in corr.winners["edge"].items()
                           if w.source_id in sources and w.target_id in targets)
        return out

    async def _log_edges_between(self, sources: Set[str], targets: Set[str]) -> Set[str]:
        both = len(targets) <= _BOTH_ENDS_MAX
        candidates: Set[str] = set()
        async with _session() as s:
            for graph_id, branches in self._branches().items():
                stmt = select(EdgeVersionORM.entity_id, EdgeVersionORM.target_entity_id).where(
                    EdgeVersionORM.graph_id == graph_id, EdgeVersionORM.branch_id.in_(branches),
                    EdgeVersionORM.source_entity_id == _ANY,
                    *([EdgeVersionORM.target_entity_id == _TARGETS] if both else [])).distinct()
                for chunk in _chunks(list(sources), _LOOKUP_CHUNK):
                    for ends in (_chunks(list(targets), _LOOKUP_CHUNK) if both else [None]):
                        rows = (await s.execute(stmt, {"ids": list(chunk), **(
                            {"tids": list(ends)} if both else {})})).all()
                        candidates.update(eid for eid, target in rows if target in targets)
        return candidates

    async def edges_by_pairs(self, pairs: Iterable[Tuple[str, str]]) -> Dict[tuple, str]:
        """``(source, target, edgeType) -> entity_id`` for the live edges from ``source`` to
        ``target`` of each of ``pairs``: one index probe per pair through the heads' identity —
        whatever either end's degree or history — where :meth:`edge_ids_between` reads every edge of
        every source. The log's set search (:meth:`edge_ids_between`) when the heads can't answer.
        Of parallel copies (one source, target and type spelling, several ids), the lowest id."""
        live = await self._live_by_pairs(pairs)
        return {(w.source_id, w.target_id, w.edge_type): eid
                for eid, w in sorted(live.items(), reverse=True)}

    async def edge_ids_by_pairs(self, pairs: Iterable[Tuple[str, str]]) -> Dict[tuple, List[str]]:
        """``(source, target, TYPE) -> [entity ids]``: :meth:`edges_by_pairs`, with every copy of an
        edge (an external graph may relate two nodes by one type more than once), its type as edge
        identity compares it — upper-cased — and the ids in order."""
        out: Dict[tuple, List[str]] = {}
        for eid, w in sorted((await self._live_by_pairs(pairs)).items()):
            out.setdefault((w.source_id, w.target_id, str(w.edge_type or "").upper()), []).append(eid)
        return out

    async def _live_by_pairs(self, pairs: Iterable[Tuple[str, str]]) -> Dict[str, Winner]:
        """The live edges from ``source`` to ``target`` of each of ``pairs``, by entity id."""
        pairs = {(a, b) for a, b in pairs if a and b}
        if not pairs:
            return {}

        async def from_log() -> Dict[str, Winner]:
            found = await self._live_between({a for a, _b in pairs}, {b for _a, b in pairs})
            return {eid: w for eid, w in found.items() if (w.source_id, w.target_id) in pairs}

        if not await self._keyed_ok():
            return await from_log()
        ordered = sorted(pairs)
        candidates: Set[str] = set()
        async with _session() as s:
            for layer in self.layers:
                for chunk in _chunks(ordered, _LOOKUP_CHUNK):
                    candidates.update((await s.execute(_PAIRS, {
                        "g": layer.graph_id, "b": layer.branch_id,
                        "srcs": [a for a, _b in chunk], "tgts": [b for _a, b in chunk]})).scalars())
        for i, layer in enumerate(self.layers):          # after the heads (see _key_hits)
            if isinstance(layer, VersionLayer):
                corr = await self._correction(i, layer)
                if corr is None:
                    return await from_log()
                candidates.update(eid for eid, w in corr.winners["edge"].items()
                                  if (w.source_id, w.target_id) in pairs)
        live = await self.lookup_live("edge", candidates)
        return {eid: w for eid, w in live.items() if (w.source_id, w.target_id) in pairs}

    async def containment_links(self, children: Iterable[str],
                                directions: Mapping[str, bool]) -> Dict[str, Dict[str, Tuple[str, str]]]:
        """Where each of ``children`` sits: ``{child: {edge id: (parent, TYPE)}}``, its live links
        of the containment types ``directions`` gives (``{TYPE: child is source}``, upper-cased) —
        the edges into it of a parent -> child type, out of it of a child -> parent one. Through
        the heads' identity, the children's current edges of those types, an index probe a side;
        else sought in the log, as :meth:`containment_ancestors` seeks them."""
        children = {c for c in children if c}
        if not children or not directions:
            return {}
        candidates: Set[str] = set()
        for column, model_column, up in (("target_entity_id", EdgeVersionORM.target_entity_id, False),
                                         ("source_entity_id", EdgeVersionORM.source_entity_id, True)):
            types = sorted(t for t, child_is_source in directions.items() if child_is_source == up)
            if not types:
                continue
            hits = await self._key_hits(column, children, types)
            if hits is None:
                hits = await self._log_hits(EdgeVersionORM, model_column, children, types)
            candidates |= hits
        out: Dict[str, Dict[str, Tuple[str, str]]] = {}
        for eid, w in (await self.lookup_live("edge", candidates)).items():
            kind = str(w.edge_type or "").upper()
            if kind not in directions:
                continue
            parent, child = ((w.target_id, w.source_id) if directions[kind]
                             else (w.source_id, w.target_id))
            if child in children and parent:
                out.setdefault(child, {})[eid] = (parent, kind)
        return out

    async def incident_edges(self, nodes: Iterable[str]) -> Set[str]:
        """The live edges with an end among ``nodes`` (either end, any type): what deleting them
        deletes with them. Through the heads' identity, the nodes' current edges; else both ends
        sought in the log (``ix_ev_source``, ``ix_ev_target``)."""
        nodes = {n for n in nodes if n}
        by_src = await self._key_hits("source_entity_id", nodes)
        by_tgt = await self._key_hits("target_entity_id", nodes) if by_src is not None else None
        if by_src is None or by_tgt is None:
            candidates = (await self._log_hits(EdgeVersionORM, EdgeVersionORM.source_entity_id, nodes)
                          | await self._log_hits(EdgeVersionORM, EdgeVersionORM.target_entity_id, nodes))
        else:
            candidates = by_src | by_tgt
        live = await self.lookup_live("edge", candidates)
        return {eid for eid, w in live.items() if w.source_id in nodes or w.target_id in nodes}

    async def containment_descendants(self, roots: Iterable[str], containment_types: Set[str],
                                      child_is_source: Set[str] = frozenset()) -> Set[str]:
        """Every node reachable from ``roots`` down live containment edges (the roots excluded).
        An edge's source is the parent, but for the types in ``child_is_source`` (upper-cased),
        whose edges point from the child to its parent."""
        found: Set[str] = set()
        seen: Set[str] = set(roots)
        frontier = list(seen)
        graphs = self._branches()
        # The parent's end of each edge: the source, and the target when a type points upwards.
        columns = [EdgeVersionORM.source_entity_id] + (
            [EdgeVersionORM.target_entity_id] if child_is_source else [])
        while frontier:
            nxt: List[str] = []
            for chunk in _chunks(frontier, _LOOKUP_CHUNK):
                candidates: Set[str] = set()
                for graph_id, branches in graphs.items():
                    for column in columns:
                        async with _session() as s:
                            rows = (await s.execute(
                                select(EdgeVersionORM.entity_id).where(
                                    EdgeVersionORM.graph_id == graph_id,
                                    EdgeVersionORM.branch_id.in_(branches),
                                    column == _ANY).distinct(),
                                {"ids": list(chunk)})).all()
                        candidates.update(r[0] for r in rows)
                parents = set(chunk)
                for w in (await self.lookup_live("edge", candidates)).values():
                    kind = str(w.edge_type or "").upper()
                    if kind not in containment_types:
                        continue
                    parent, child = ((w.target_id, w.source_id) if kind in child_is_source
                                     else (w.source_id, w.target_id))
                    if parent in parents and child and child not in seen:
                        seen.add(child)
                        found.add(child)
                        nxt.append(child)
            frontier = nxt
        return found

    async def containment_ancestors(self, ids: Iterable[str], containment_types: Set[str],
                                    child_is_source: Set[str] = frozenset(),
                                    parents: Optional[Dict[str, Optional[str]]] = None,
                                    ) -> Dict[str, List[str]]:
        """Each of ``ids``' containment chain: the nodes it sits in, up live containment edges,
        parent first and root last (``get_ancestor_chains``'s shape, by entity id). The mirror of
        :meth:`containment_descendants`, a level at a time. ``parents`` (child → its parent, or
        ``None`` at the top), when given, is read first and filled, so the containers a long
        export meets again and again are walked once. A node with several containers keeps the
        first by id; a containment cycle (bad data) ends the chain where it would repeat."""
        parents = {} if parents is None else parents
        graphs = self._branches()
        # The child's end of each edge, each with the types that point that way: an edge's target
        # is the child, but the source for the types in ``child_is_source``. Only edges that have
        # ever been of a containment type are candidates: a node's lineage edges, which may be
        # many, are never read.
        downward = sorted(t for t in containment_types if t not in child_is_source)
        upward = sorted(t for t in containment_types if t in child_is_source)
        ends = [(column, types) for column, types in ((EdgeVersionORM.target_entity_id, downward),
                                                      (EdgeVersionORM.source_entity_id, upward)) if types]
        frontier = [i for i in dict.fromkeys(ids) if i and i not in parents]
        while frontier and ends:
            found: Dict[str, str] = {}
            for chunk in _chunks(frontier, _LOOKUP_CHUNK):
                candidates: Set[str] = set()
                for graph_id, branches in graphs.items():
                    for column, types in ends:
                        async with _session() as s:
                            rows = (await s.execute(
                                select(EdgeVersionORM.entity_id).where(
                                    EdgeVersionORM.graph_id == graph_id,
                                    EdgeVersionORM.branch_id.in_(branches),
                                    column == _ANY,
                                    func.upper(EdgeVersionORM.edge_type).in_(types)).distinct(),
                                {"ids": list(chunk)})).all()
                        candidates.update(r[0] for r in rows)
                children = set(chunk)
                for w in (await self.lookup_live("edge", candidates)).values():
                    kind = str(w.edge_type or "").upper()
                    if kind not in containment_types:
                        continue
                    parent, child = ((w.target_id, w.source_id) if kind in child_is_source
                                     else (w.source_id, w.target_id))
                    if child in children and parent and (child not in found or parent < found[child]):
                        found[child] = parent
            for child in frontier:
                parents[child] = found.get(child)
            frontier = sorted({p for p in found.values() if p not in parents})
        out: Dict[str, List[str]] = {}
        for i in dict.fromkeys(ids):
            chain: List[str] = []
            seen = {i}
            p = parents.get(i)
            while p is not None and p not in seen:
                chain.append(p)
                seen.add(p)
                p = parents.get(p)
            out[i] = chain
        return out

    async def head_counts(self) -> Optional[Dict[str, int]]:
        """Live nodes and edges from ``main``'s head pointers, in one indexed count: only for a
        graph's own ``main`` at its current head (no fork parent, not a draft, not as of an earlier
        commit). ``None`` otherwise."""
        if self.is_draft or len(self.layers) != 1:
            return None
        async with _session() as s:
            graph = await s.get(GraphORM, self.graph_id)
            if graph is None or graph.main_head_commit_seq != self.as_of_seq:
                return None
            rows = (await s.execute(
                select(EntityHeadORM.entity_kind, func.count()).where(
                    EntityHeadORM.graph_id == self.graph_id, EntityHeadORM.branch_id == self.main_branch_id,
                    EntityHeadORM.is_tombstone.is_(False)).group_by(EntityHeadORM.entity_kind))).all()
        return {"node": 0, "edge": 0, **{kind: n for kind, n in rows}}


async def _main_layers(s, graph_id: str, seq: int) -> List[Layer]:
    """A graph's ``main`` at ``seq``: its fork parent's ``main`` at the base the fork read at ``seq``
    first (``fork_base_at``; recursively)."""
    graph = await s.get(GraphORM, graph_id)
    main_id = (await s.execute(select(BranchORM.id).where(
        BranchORM.graph_id == graph_id, BranchORM.kind == "main"))).scalar_one()
    layers: List[Layer] = []
    if graph is not None and graph.fork_parent_graph_id:
        layers += await _main_layers(s, graph.fork_parent_graph_id, await fork_base_at(s, graph, seq))
    layers.append(VersionLayer(graph_id, main_id, seq))
    return layers


async def open_snapshot(*, graph_id: str, branch_id: Optional[str] = None, as_of_seq: Optional[int] = None,
                        page_size: int = PAGE_SIZE) -> Snapshot:
    """The layers for ``graph_id`` on ``branch_id`` (default: published ``main``) at ``as_of_seq``
    (default: now — ``main`` pinned to its current head, so a long export is one snapshot)."""
    async with _session() as s:
        graph = await s.get(GraphORM, graph_id)
        if graph is None:
            raise LookupError(f"unknown graph {graph_id}")
        main_id = (await s.execute(select(BranchORM.id).where(
            BranchORM.graph_id == graph_id, BranchORM.kind == "main"))).scalar_one()
        branch_id = branch_id or main_id
        if branch_id == main_id:
            seq = graph.main_head_commit_seq if as_of_seq is None else as_of_seq
            return Snapshot(await _main_layers(s, graph_id, seq), graph_id=graph_id, branch_id=branch_id,
                            main_branch_id=main_id, as_of_seq=seq, page_size=page_size)
        branch = await s.get(BranchORM, branch_id)
        if branch is None or branch.graph_id != graph_id:
            raise LookupError(f"unknown branch {branch_id}")
        base_seq = branch.base_commit_seq or 0
        if as_of_seq is None:
            # A draft as it stands now: main where it branched, then its own (staged) changes.
            layers = await _main_layers(s, graph_id, base_seq) + [HeadsLayer(graph_id, branch_id)]
        else:
            base_seq = min(as_of_seq, base_seq)
            layers = (await _main_layers(s, graph_id, base_seq)
                      + [VersionLayer(graph_id, branch_id, as_of_seq)])
        return Snapshot(layers, graph_id=graph_id, branch_id=branch_id, main_branch_id=main_id,
                        as_of_seq=as_of_seq, page_size=page_size, base_seq=base_seq)
