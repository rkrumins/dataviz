"""The head pointers' identity — reads of current state through ``entity_heads``, not the log.

``entity_heads`` holds, per (graph, branch, entity), the version that is current. Since
``20261205_1000_gv_heads_identity`` it also carries what that version says the entity IS: a node's
``urn``, ``qualified_name`` and ``entity_type``, an edge's ``source_entity_id``,
``target_entity_id`` and ``edge_type`` (``models.HEADS_IDENTITY_COLUMNS``). With its partial indexes
(``models.HEADS_IDENTITY_INDEXES``), a read of a branch's current state finds the entities a urn,
a qualified name or an edge's end names in one index probe each.

Before them, such a read searched the version log: every version ever written with that urn, from
that source, on every branch, then each candidate's newest version again. Each import that updates
a graph's entities adds a version to each on its draft and another on ``main`` when it publishes,
so every lookup cost more than the one before — the cost of an import grew with how many imports
came before it, not with the rows it carried.

**Keeping them.** Every writer of this release sets the columns in the statement that moves the
pointer, and vouches for them (``graphver.heads_vouched``, transaction-local). A writer that does
not — a release from before the columns, during a rolling deploy or after a rollback — has them
filled from the version row by ``trg_heads_identity`` (``models.ensure_heads_identity``).

**Readiness.** A graph's heads carry identity once ``graphs.heads_identity_at`` is set: at birth for
a graph made since the columns exist, or once :func:`backfill_graph` has passed over every head of
an older one, over as many passes as that takes (``graphs.heads_identity_cursor`` says where the last
one stopped). The indexes are usable once Postgres says they are valid. :func:`usable` asks both;
until then readers search the log, as before. ``GRAPHVER_HEADS_INDEX_READS=0`` keeps every reader
on the log.

**Building them online.** A partitioned table can't build an index ``CONCURRENTLY``, so
:func:`build_indexes` creates each one ``ON ONLY`` the parent (invalid, instantly), builds it on
each partition ``CONCURRENTLY`` — writes go on meanwhile — and attaches the partition's index; once
every partition's is attached, the parent's is valid. A build that gave up part-way leaves an
invalid index behind, which the next pass drops and builds again. A store built from the models
(``create_all``) has them from the start.

**Names.** Since ``20261215_1000_gv_heads_names`` a node's head also carries its version's name
(``entity_heads.display_name``, '' for none), kept the same way: set by every writer, vouched for
(``graphver.heads_named``), set by ``trg_heads_names`` for a writer that doesn't, and swept into
the graphs made before it (:func:`backfill_names`, ``graphs.heads_names_at`` and
``heads_names_cursor``). With their indexes (``models.HEADS_NAMES_INDEXES``), built online with the
others, a read of current state pages a branch's nodes in name order and finds the names that start
with a text (:func:`names_usable`).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from sqlalchemy import text

from . import config, db
from .models import HEADS_IDENTITY_INDEXES, HEADS_NAMES_INDEXES, GraphORM

logger = logging.getLogger(__name__)

#: Heads one backfill statement passes over: a short transaction holding their row locks.
BACKFILL_PAGE = int(os.getenv("GRAPHVER_HEADS_BACKFILL_PAGE", "5000"))
#: How long a closed answer "the indexes are not valid yet" is kept before it is asked again.
_RECHECK_SECS = 60.0
#: The indexes each readiness answer asks about, and the order the upkeep builds them in.
_INDEXES = {"identity": HEADS_IDENTITY_INDEXES, "names": HEADS_NAMES_INDEXES}

_valid: Dict[str, bool] = {}
_checked_at: Dict[str, float] = {}


def reads_enabled() -> bool:
    """``GRAPHVER_HEADS_INDEX_READS`` (on by default): off, every reader searches the version log."""
    return os.getenv("GRAPHVER_HEADS_INDEX_READS", "1").lower() not in ("0", "false", "no")


def _schema() -> str:
    return config.graphver_schema()


def _qualified(name: str) -> str:
    return f'"{_schema()}".{name}'


def _valid_sql(indexes=HEADS_IDENTITY_INDEXES) -> str:
    names = ", ".join(f"to_regclass('{_qualified(name)}')" for name, _c, _w in indexes)
    return (f"SELECT count(*) FILTER (WHERE x.indisvalid), count(*) FROM pg_index x "
            f"WHERE x.indexrelid IN ({names})")


async def _indexes_valid(which: str) -> bool:
    """Whether every one of ``_INDEXES[which]`` is there and valid. Kept once true (an index is not
    dropped under a running release); a false answer is asked again after a minute."""
    if _valid.get(which):
        return True
    now = time.monotonic()
    if which in _valid and now - _checked_at[which] < _RECHECK_SECS:
        return False
    indexes = _INDEXES[which]
    try:
        async with db.graphver_session() as s:
            ok, n = (await s.execute(text(_valid_sql(indexes)))).one()
        _valid[which] = n == len(indexes) and ok == n
    except Exception:  # noqa: BLE001 — unknown: read the log
        logger.debug("heads %s: could not tell whether the indexes are valid", which, exc_info=True)
        _valid[which] = False
    _checked_at[which] = now
    return _valid[which]


async def indexes_valid() -> bool:
    """Whether every identity index is there and valid (:func:`_indexes_valid`)."""
    return await _indexes_valid("identity")


def _forget() -> None:
    """Ask Postgres again next time (after a build, and in tests)."""
    _valid.clear()
    _checked_at.clear()


async def usable(s, graph_ids: Iterable[str]) -> bool:
    """Whether reads of ``graph_ids``' current state may go through the heads' identity: reads are
    on, every one of the graphs' heads carries identity, and the indexes are valid."""
    if not reads_enabled():
        return False
    for gid in dict.fromkeys(graph_ids):
        graph = await s.get(GraphORM, gid)
        if graph is None or graph.heads_identity_at is None:
            return False
    return await indexes_valid()


async def names_usable(s, graph_ids: Iterable[str]) -> bool:
    """Whether reads of ``graph_ids``' current state may page nodes in name order, and find names
    by how they start, through the heads' names: reads are on, every one of the graphs' node heads
    carries its name, and the names indexes are valid. Asked beside :func:`usable`, never instead."""
    if not reads_enabled():
        return False
    for gid in dict.fromkeys(graph_ids):
        graph = await s.get(GraphORM, gid)
        if graph is None or graph.heads_names_at is None:
            return False
    return await _indexes_valid("names")


# --------------------------------------------------------------------------- #
# Building the indexes online                                                  #
# --------------------------------------------------------------------------- #
def _parent_sql(name: str, cols: Sequence[str], where: str) -> str:
    return (f'CREATE INDEX IF NOT EXISTS {name} ON ONLY "{_schema()}"."entity_heads" '
            f"({', '.join(cols)}) WHERE {where}")


def _missing_sql() -> str:
    """The partitions of ``entity_heads`` with no index attached to the parent ``:index``."""
    return ("SELECT c.relname FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
            "WHERE i.inhparent = to_regclass(:table) AND NOT EXISTS ("
            "  SELECT 1 FROM pg_inherits ii JOIN pg_index x ON x.indexrelid = ii.inhrelid "
            "  WHERE ii.inhparent = to_regclass(:index) AND x.indrelid = c.oid) "
            "ORDER BY c.relname")


def _child_steps(name: str, cols: Sequence[str], where: str, partition: str) -> List[Tuple[str, str]]:
    """``(what, sql)`` to give ``partition`` its index of ``name`` and attach it: dropped first when
    an earlier build left it invalid."""
    child = f"{partition}_{name}"
    return [
        ("drop_invalid", child),
        ("create", f'CREATE INDEX CONCURRENTLY IF NOT EXISTS {child} ON "{_schema()}"."{partition}" '
                   f"({', '.join(cols)}) WHERE {where}"),
        ("attach", f"ALTER INDEX {_qualified(name)} ATTACH PARTITION {_qualified(child)}"),
    ]


_INVALID_SQL = ("SELECT x.indisvalid FROM pg_index x WHERE x.indexrelid = to_regclass(:child)")
_ALL_INDEXES = HEADS_IDENTITY_INDEXES + HEADS_NAMES_INDEXES


def build_indexes_sync(conn, *, deadline: Optional[float] = None,
                       indexes: Sequence[Tuple[str, Sequence[str], str]] = HEADS_IDENTITY_INDEXES) -> bool:
    """:func:`build_indexes` on a synchronous connection in autocommit (an Alembic migration's
    ``autocommit_block``, a test's), for ``indexes``. True when every one of them is valid."""
    table = f'"{_schema()}".entity_heads'
    conn.execute(text("SET lock_timeout = '5s'"))
    try:
        for name, cols, where in indexes:
            conn.execute(text(_parent_sql(name, cols, where)))
            for (partition,) in conn.execute(text(_missing_sql()), {"table": table,
                                                                      "index": _qualified(name)}).all():
                if deadline is not None and time.monotonic() > deadline:
                    return False
                for what, sql in _child_steps(name, cols, where, partition):
                    if what == "drop_invalid":
                        if conn.execute(text(_INVALID_SQL), {"child": _qualified(sql)}).scalar() is False:
                            conn.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {_qualified(sql)}"))
                        continue
                    conn.execute(text(sql))
        ok, n = conn.execute(text(_valid_sql(indexes))).one()
        return n == len(indexes) and ok == n
    finally:
        conn.execute(text("RESET lock_timeout"))


async def build_indexes(*, deadline: Optional[float] = None) -> bool:
    """Build every identity and names index that is not there or not valid yet, online: a partition at a time,
    ``CONCURRENTLY``, on a connection in autocommit (no transaction may hold one). A statement that
    waits more than five seconds for a lock gives up and the next pass goes on from there. Behind a
    pooler (:func:`db.behind_pooler`), where a session's setting would stay on a server connection
    that others are then lent, the parent's index and each attach wait so in a transaction of
    their own, and the online builds as long as they must: waiting, they hold up no write. True
    when every index is valid."""
    pooled = db.behind_pooler()
    table = f'"{_schema()}".entity_heads'
    async with db.get_engine().connect() as raw:
        conn = await raw.execution_options(isolation_level="AUTOCOMMIT")
        if not pooled:
            await conn.execute(text("SET lock_timeout = '5s'"))
        try:
            for name, cols, where in _ALL_INDEXES:
                await _bounded(conn, _parent_sql(name, cols, where), pooled)
                missing = (await conn.execute(text(_missing_sql()), {
                    "table": table, "index": _qualified(name)})).all()
                for (partition,) in missing:
                    if deadline is not None and time.monotonic() > deadline:
                        return False
                    for what, sql in _child_steps(name, cols, where, partition):
                        if what == "drop_invalid":
                            if (await conn.execute(text(_INVALID_SQL), {"child": _qualified(sql)})).scalar() is False:
                                await conn.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {_qualified(sql)}"))
                            continue
                        if what == "attach":
                            await _bounded(conn, sql, pooled)
                        else:
                            await conn.execute(text(sql))
            ok, n = (await conn.execute(text(_valid_sql(_ALL_INDEXES)))).one()
        finally:
            if not pooled:
                await conn.execute(text("RESET lock_timeout"))
    _forget()
    return n == len(_ALL_INDEXES) and ok == n


async def _bounded(conn, sql: str, pooled: bool) -> None:
    """``sql``, giving up past five seconds' wait for a lock: under ``conn``'s own setting, or behind
    a pooler in a transaction of its own that sets it."""
    if not pooled:
        await conn.execute(text(sql))
        return
    async with db.get_engine().begin() as tx:
        await tx.execute(text("SET LOCAL lock_timeout = '5s'"))
        await tx.execute(text(sql))


# --------------------------------------------------------------------------- #
# Backfilling the graphs made before the columns                              #
# --------------------------------------------------------------------------- #
#: A page of a graph's heads, from a keyset, passed over by moving each pointer onto itself: the
#: trigger (``trg_heads_identity``, which runs for any writer that didn't vouch) fills its identity
#: from its version row. A head moved meanwhile was written with its identity already. ``{only}``
#: narrows the heads it passes (:data:`_NAMES_ONLY`).
_BACKFILL_PAGE_SQL = (
    "WITH page AS ("
    "  SELECT branch_id, entity_id FROM {heads} "
    "  WHERE graph_id = :g AND (graph_id, branch_id, entity_id) > (:g, :b, :e){only} "
    "  ORDER BY branch_id, entity_id LIMIT :n"
    "), done AS ("
    "  UPDATE {heads} h SET head_version_id = h.head_version_id FROM page "
    "  WHERE h.graph_id = :g AND h.branch_id = page.branch_id AND h.entity_id = page.entity_id"
    "  RETURNING 1"
    ") SELECT (SELECT count(*) FROM page), "
    "  (SELECT branch_id FROM page ORDER BY branch_id DESC, entity_id DESC LIMIT 1), "
    "  (SELECT entity_id FROM page ORDER BY branch_id DESC, entity_id DESC LIMIT 1), "
    "  (SELECT count(*) FROM done)")


#: The names sweep's pages: only the nodes' heads, the identity vouched for, so of the two
#: triggers only ``trg_heads_names`` runs. It reads the version row in a statement of its own, so
#: a head a publish moved while the page waited for its lock is named from the version that
#: publish wrote, which the page's own statement could not yet see.
_NAMES_ONLY = " AND entity_kind = 'node'"
_VOUCH_IDENTITY = "SELECT set_config('graphver.heads_vouched', 'on', true)"


async def backfill_graph(graph_id: str, *, deadline: Optional[float] = None,
                         page: int = BACKFILL_PAGE) -> bool:
    """Fill the identity of every head of ``graph_id`` a page at a time, each page its own short
    transaction, then stamp the graph (``heads_identity_at``).

    It starts where the last pass stopped: after each page, the last head it passed is kept
    (``graphs.heads_identity_cursor``), so a graph of tens of millions of heads is filled over as
    many passes as it takes, each within its ``deadline``, never from the start again. The cursor is
    written in a transaction of its own, once the page's has committed: one that also held the
    page's head locks while it waited for the graph's row, which a publish holds while it moves
    those heads, would deadlock with it. A page whose cursor was not kept (the process stopped in
    between) is passed again, and filled again, alike. True when the graph is stamped."""
    if not await _sweep(graph_id, "heads_identity", "", None, deadline, page):
        return False
    logger.info("heads identity: graph %s backfilled", graph_id)
    return True


async def backfill_names(graph_id: str, *, deadline: Optional[float] = None,
                         page: int = BACKFILL_PAGE) -> bool:
    """Name every node head of ``graph_id`` from its version row, then stamp the graph
    (``heads_names_at``): :func:`backfill_graph`'s sweep, over the nodes' heads only, from where the
    last pass stopped (``heads_names_cursor``). True when the graph is stamped."""
    if not await _sweep(graph_id, "heads_names", _NAMES_ONLY, _VOUCH_IDENTITY, deadline, page):
        return False
    logger.info("heads names: graph %s backfilled", graph_id)
    return True


async def _sweep(graph_id: str, column: str, only: str, vouch: Optional[str],
                 deadline: Optional[float], page: int) -> bool:
    """The sweep of :func:`backfill_graph` and :func:`backfill_names`: ``_BACKFILL_PAGE_SQL``'s
    pages (narrowed by ``only``, each after ``vouch``) from the cursor ``{column}_cursor`` keeps,
    then ``{column}_at`` stamped. False when ``deadline`` passed first."""
    heads, graphs = f'"{_schema()}".entity_heads', f'"{_schema()}".graphs'
    stmt = text(_BACKFILL_PAGE_SQL.format(heads=heads, only=only))
    keep = text(f"UPDATE {graphs} SET {column}_cursor = :c WHERE id = :g")
    async with db.graphver_session() as s:
        kept = (await s.execute(text(f"SELECT {column}_cursor FROM {graphs} WHERE id = :g"),
                                {"g": graph_id})).scalar()
    after_b, after_e = json.loads(kept) if kept else ("", "")
    while True:
        if deadline is not None and time.monotonic() > deadline:
            return False
        async with db.graphver_session() as s:
            if vouch:
                await s.execute(text(vouch))
            row = (await s.execute(stmt, {"g": graph_id, "b": after_b, "e": after_e, "n": page})).one()
        seen, last_b, last_e, _updated = row
        if not seen:
            break
        after_b, after_e = last_b, last_e
        if seen < page:
            break
        async with db.graphver_session() as s:
            await s.execute(keep, {"g": graph_id, "c": json.dumps([after_b, after_e])})
    async with db.graphver_session() as s:
        await s.execute(text(f"UPDATE {graphs} SET {column}_at = now()::text, "
                             f"{column}_cursor = NULL WHERE id = :g AND {column}_at IS NULL"),
                        {"g": graph_id})
    return True


async def pending_graphs(limit: int = 100) -> List[str]:
    """Graphs whose heads have not been backfilled yet, smallest first (an untouched trash's last)."""
    return await _pending("heads_identity_at", limit)


async def pending_names(limit: int = 100) -> List[str]:
    """Graphs whose node heads have not been named yet, in :func:`pending_graphs`' order."""
    return await _pending("heads_names_at", limit)


async def _pending(stamp: str, limit: int) -> List[str]:
    async with db.graphver_session() as s:
        return list((await s.execute(text(
            f'SELECT id FROM "{_schema()}".graphs WHERE {stamp} IS NULL '
            "ORDER BY (deleted_at IS NOT NULL), main_head_commit_seq, id LIMIT :n"), {"n": limit})).scalars())


async def maintain(*, budget_secs: float = 240.0) -> Dict[str, object]:
    """One pass of upkeep, within ``budget_secs``: build the indexes that are missing or invalid,
    then backfill the graphs made before the identity columns, then name the heads of those made
    before the names. Only one process runs it at a time (an advisory lock; another returns at
    once). Returns what it did: ``pending`` counts what is left of both sweeps."""
    deadline = time.monotonic() + budget_secs
    out: Dict[str, object] = {"indexes": None, "graphs": 0, "named": 0, "pending": None}
    async with db.graphver_lock_session() as s:
        got = (await s.execute(text("SELECT pg_try_advisory_lock(hashtext('graphver:heads_identity'))"))).scalar()
        if not got:
            out["skipped"] = "another process runs it"
            return out
        try:
            try:
                out["indexes"] = await build_indexes(deadline=deadline)
            except Exception as exc:  # noqa: BLE001 — a lock it didn't get: the next pass
                logger.warning("heads identity: building the indexes stopped: %s", exc)
                out["indexes"] = False
            for gid in await pending_graphs():
                if time.monotonic() > deadline:
                    break
                if await backfill_graph(gid, deadline=deadline):
                    out["graphs"] = int(out["graphs"]) + 1
            for gid in await pending_names():
                if time.monotonic() > deadline:
                    break
                if await backfill_names(gid, deadline=deadline):
                    out["named"] = int(out["named"]) + 1
            out["pending"] = len(await pending_graphs(limit=1)) + len(await pending_names(limit=1))
        finally:
            await s.execute(text("SELECT pg_advisory_unlock(hashtext('graphver:heads_identity'))"))
    return out


def run_maintain_cli() -> None:  # pragma: no cover - operator entry point
    """``python -m backend.app.services.versioning.heads_identity``: build the indexes, backfill and
    name every graph now, as the projection lane would over its passes."""
    async def _all():
        while True:
            out = await maintain(budget_secs=3600)
            print(out, flush=True)
            if out.get("skipped") or (out.get("indexes") and not out.get("pending")):
                break
        await db.dispose_engine()
    asyncio.run(_all())


if __name__ == "__main__":  # pragma: no cover
    run_maintain_cli()
