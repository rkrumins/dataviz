"""The board's stored helpers written whole, and trusted (R6.2).

The projector keeps the helpers in the same statement as each change it makes
(``board_helpers``), but a count it never wrote stays missing — a node that predates them, a key
seeded, rebuilt or loaded whole — and a pass that could not keep them leaves them wrong. The
keeper writes them whole: every node's counts recounted, its generation where it has none, its
name's words. Then it marks the key's stamp ready, which is what readers check before they trust
them.

**When.** The projection lane runs :meth:`HelpersKeeper.run_once` every ``HELPERS_SCAN_SECS``, on
one worker at a time (the ``gvhelpers`` lock), over every live key the platform owns: each whose
stamp is missing, not ready, dirty, or of another version or other containment types is written
whole — after a seed, a rebuild, an adoption, a load or a move, a change to the ontology's
containment, or a write that kept no helpers. ``scripts/backfill_board_helpers.py`` runs it for
one graph, now.

**How** (:func:`backfill_key`): a window of node ids at a time, each under the graph's projection
lock — the projector's own (``gvproj``), which an eviction, a move and a rebuild take too — so no
pass writes the key and nothing drops it while a window runs; released after each, and not taken
while the graph has versions to project, so passes and reads get through. Under the lock, first:

- the graph is read again (:meth:`HelpersKeeper._hold`): its key still the one, the platform's,
  live, nothing being built beside it — and the key there: a write to a missing key would make it;
- the stamp says where to go on. Missing, of another version or other types, or dirty (something
  wrote the key without the helpers since the last window): a fresh stamp, from the first id.
  Else from its cursor, so a backfill stopped part-way (a worker restart) goes on where it stopped.

A window sets each node's counts to a recount (absolute: a count already written is put right),
its generation where it has none and its name's words, then moves the cursor. Past the last id
(read again, in case the key grew), every node must hold its counts and generation (a read-only
check); the parent count's index is made (the roots' reads use it), and the full-text index on
its names' words where a label has none (the board's word search reads it once it is built: never
waited on); and the stamp is made ready, under the lock, only while it is still clean and the
ontology's types are still its own.

Why that is enough: a pass that keeps the helpers keeps every count it touches right and leaves a
missing one missing (null + 1 is null); a pass that keeps none marks the stamp dirty before it
writes (``FalkorProjector._doubt_helpers``), under the same lock, so the next window or the last
step sees it and starts again. A write behind the projector's back marks it too
(``clear_content_caches``), or leaves a node without counts, which the last check finds.

Nothing here reads a key it could make: every read is read-only and refuses a missing key, which
ends the backfill as ``gone``.

**Drift** (the amended ruling's check). Once an hour, a key whose helpers readers trust is checked
against a recount (:func:`check_key`): a thousand of its nodes drawn at random — each one's counts,
generation and name's words — then that every node holds its counts. A difference means something
wrote the key behind the projector's back without saying so: the stamp is marked dirty (readers
count live at once), readers are told (the graph's generation, and every cached read of its data
source, which may hold a page built on them), the drift is counted
(``graphver_helpers_drift_total``), and the key is written whole again. A check that finds nothing
also makes the words' full-text index on any label that has none: a key made ready before the
index was part of the helpers, a label new since, an index dropped.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import time
import uuid
from typing import AsyncIterator, Awaitable, Callable, Dict, List, Optional, Tuple

from sqlalchemy import func, select

from backend.app.providers.falkordb_provider import _is_missing_graph_error, _pressure_kind
from backend.common.derived_artifacts import (
    HELPER_META_LABEL, is_derived_label, not_derived_clause,
)
from backend.common.name_words import words_field

from . import config, db
from .board_helpers import HELPERS_VERSION, MARK_DIRTY, STAMP_READ, Helpers, Stamp, turned
from .falkor_indexes import (
    ensure_indexes, ensure_words_indexes, wait_for_indexes, words_indexes,
)
from .models import GraphORM, ProjectionStateORM
from .projection import _READ_TIMEOUT_MS, _q
from .service import bootstrap_unfinished

logger = logging.getLogger(__name__)

#: Between two windows, at least as long as the last one took and never less than this: the
#: reads queued behind a window's write go through (a FalkorDB write holds the graph's write lock
#: while it runs), so the keeper writes the key at most half the time — reads come first, as the
#: projector paces its own writes.
_PAUSE_S = 0.2
#: The widest a window is: one row comes back per node, and a server with ``RESULTSET_SIZE`` set
#: would cut a longer reply without a word (the board's statements stay at or under 10,000 rows).
_MAX_WINDOW = 10_000
#: The narrowest a window too big for the server's budget is cut to.
_MIN_WINDOW = 500
#: How long a step waits for the graph's projection lock, and for the graph to have no version
#: left to project, before the run leaves the graph for the next.
_LOCK_WAIT_S = 60.0
_LOCK_POLL_S = 0.5
#: How long the parent count's new index is given to finish building.
_INDEX_WAIT_S = 120.0
#: Fresh starts one run makes on a key before it leaves it for the next: something keeps writing
#: it without the helpers.
_ATTEMPTS = 3
#: One keeper at a time across the workers.
_LEADER = "gvhelpers"
#: How often a key whose helpers readers trust is checked against a recount (the amended ruling's
#: drift check), and how many of its nodes, drawn at random, each check reads.
_DRIFT_EVERY_S = 3600.0
_DRIFT_SAMPLE = 1000
#: What the keeper waits with (tests replace it).
_sleep = asyncio.sleep

_M = HELPER_META_LABEL
#: A fresh stamp: of these helpers, not ready, clean, from the first id.
_STAMP_START = (f"MERGE (m:{_M}) SET m.gxVersion = $v, m.gxDigest = $d, m.gxReady = false, "
                "m.gxDirty = false, m.gxCursor = 0, m.gxEpoch = null, m.gxAt = timestamp()")
_STAMP_CURSOR = f"MATCH (m:{_M}) SET m.gxCursor = $c"
#: Ready, only while the stamp is still these helpers' and clean: one statement, so nothing
#: marks it dirty between the test and the write.
_STAMP_READY = (f"MATCH (m:{_M}) WHERE m.gxVersion = $v AND m.gxDigest = $d "
                "AND m.gxDirty = false AND m.gxReady = false "
                "SET m.gxReady = true, m.gxEpoch = $e, m.gxCursor = null, m.gxAt = timestamp() "
                "RETURN count(m)")
_MAX_ID = "MATCH (n) RETURN max(ID(n))"
#: Nodes the helpers do not cover, in one window of ids (``$lo`` to ``$hi``, a seek): what keeps
#: a key from being ready, read a window at a time (:func:`_unkept`).
_UNKEPT = (f"MATCH (n) WHERE ID(n) >= $lo AND ID(n) < $hi AND {not_derived_clause('n')} "
           "AND (n.gxCc IS NULL OR n.gxPc IS NULL OR n.gxGen IS NULL) RETURN count(n)")
#: Node ids per read of :data:`_UNKEPT`. On FalkorDB 4.18 a window costs about 40 ms, where a key
#: of a million nodes read whole took 1.5 s: the hour's check and each backfill's end would hold a
#: read that long, and the projector's writes would wait behind it.
_CHECK_WINDOW = 25_000
_LABELS = "CALL db.labels()"
#: A window's words, by node id. The id is taken into a variable first: FalkorDB seeks a node by an
#: id held in a variable, and scans every node for each row where the id is read from the row's map.
_WORDS = "UNWIND $rows AS r WITH r.i AS i, r.w AS w MATCH (n) WHERE ID(n) = i SET n.gxAlt = w"


def window_cypher(helpers: Helpers) -> str:
    """One window of node ids (``$lo`` to ``$hi``, a seek): each node's counts recounted and set,
    its generation where it has none; returns each one's id, name and words, for the words."""
    return (f"MATCH (n) WHERE ID(n) >= $lo AND ID(n) < $hi AND {not_derived_clause('n')} "
            f"{_recount(helpers)} "
            "SET n.gxCc = cc, n.gxPc = pc, "
            "n.gxGen = coalesce(n.gxGen, toInteger(rand() * 1000000000)) "
            "RETURN ID(n), n.displayName, n.gxAlt")


def words_of(name) -> Optional[str]:
    """What a node's ``gxAlt`` holds for the name the key has: the projector's words of it
    (``words_field``); none for a node with no name, or one that is not text."""
    return words_field(name) if isinstance(name, str) else None


def _recount(helpers: Helpers) -> str:
    """The matched node ``n``'s children and parents, as ``cc`` and ``pc``: each node a
    containment relationship joins it to, once however many do (``board_helpers``)."""
    t = helpers.types
    return (f"OPTIONAL MATCH (n)-[o]->(x) WHERE toUpper(type(o)) IN {t} "
            "WITH n, count(DISTINCT x) AS cc "
            f"OPTIONAL MATCH (y)-[i]->(n) WHERE toUpper(type(i)) IN {t} "
            "WITH n, cc, count(DISTINCT y) AS pc")


def drift_cypher(helpers: Helpers) -> str:
    """Nodes drawn by id (``$ids``, a seek each): each one's helpers beside a recount, and its
    name — what the drift check compares."""
    return (f"UNWIND $ids AS k MATCH (n) WHERE ID(n) = k AND {not_derived_clause('n')} "
            f"{_recount(helpers)} "
            "RETURN ID(n), n.gxCc, n.gxPc, n.gxGen, n.gxAlt, n.displayName, cc, pc")


def _what_drifted(row) -> Optional[str]:
    """What is wrong with one node's helpers, from a row of :func:`drift_cypher`; None when they
    are right."""
    node_id, cc, pc, gen, alt, name, live_cc, live_pc = (list(row) + [None] * 8)[:8]
    if (cc, pc) != (live_cc, live_pc):
        return (f"node {node_id} holds {cc} children and {pc} parents, a recount {live_cc} and "
                f"{live_pc}")
    if gen is None:
        return f"node {node_id} holds no generation"
    if alt != words_of(name):
        return f"node {node_id} holds other words than its name's"
    return None


class Stop(Exception):
    """The key may not be written now: ``reason`` says why (``busy``, ``gone``, ``stopping``)."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


async def _ro(client, cypher: str, params: Optional[dict] = None, *,
              timeout_ms: int = _READ_TIMEOUT_MS):
    """A read of the key that never makes it: a key that is not there is :class:`Stop`
    ``gone``."""
    try:
        return await _q(client, cypher, params, read_only=True, missing="raise",
                        timeout_ms=timeout_ms)
    except Exception as exc:
        if _is_missing_graph_error(exc):
            raise Stop("gone") from exc
        raise


def _first(res):
    rows = getattr(res, "result_set", None) or []
    return rows[0][0] if rows and rows[0] else None


async def read_stamp(client) -> Optional[Stamp]:
    """The key's stamp, or None for a key with none (:class:`Stop` ``gone`` for no key)."""
    res = await _ro(client, STAMP_READ, timeout_ms=5000)
    return Stamp.of_rows(getattr(res, "result_set", None))


async def _top(client) -> int:
    """The key's largest node id now; -1 for an empty key."""
    top = _first(await _ro(client, _MAX_ID))
    return -1 if top is None else int(top)


async def _window(client, cypher: str, lo: int, width: int) -> Tuple[int, int]:
    """One window from ``lo``. Returns where the next starts and the width it took: cut in half
    while the write is too big for the server's budget now."""
    while True:
        try:
            res = await _q(client, cypher, {"lo": lo, "hi": lo + width})
            break
        except Exception as exc:
            if _pressure_kind(exc) not in ("timeout", "memory") or width <= _MIN_WINDOW:
                raise
            width = max(_MIN_WINDOW, width // 2)
            logger.warning("board helpers: a window cut to %d ids (from %d): %s", width, lo,
                           type(exc).__name__)
    rows = [{"i": int(node_id), "w": words}
            for node_id, name, kept in getattr(res, "result_set", None) or []
            if (words := words_of(name)) != kept]
    if rows:
        await _q(client, _WORDS, {"rows": rows})
    return lo + width, width


async def _unkept(client, top: int) -> int:
    """How many nodes up to id ``top`` hold no helpers: read a window of ids at a time, with a
    pause as long as each took between them, so reads of the key come first."""
    unkept = 0
    for lo in range(0, top + 1, _CHECK_WINDOW):
        took = time.monotonic()
        unkept += int(_first(await _ro(client, _UNKEPT, {"lo": lo, "hi": lo + _CHECK_WINDOW}))
                      or 0)
        if lo + _CHECK_WINDOW <= top:
            await _sleep(time.monotonic() - took)
    return unkept


@contextlib.asynccontextmanager
async def _free() -> AsyncIterator[None]:
    yield


async def _labels(client) -> List[str]:
    """The labels the key holds, the derived ones (the stamp's) left out."""
    res = await _ro(client, _LABELS)
    return [str(r[0]) for r in getattr(res, "result_set", None) or []
            if r and r[0] is not None and not is_derived_label(str(r[0]))]


async def _index(client, hold) -> None:
    """The parent count's index on every label the key holds: made under the lock (a DDL writes
    the key), waited on outside it."""
    labels = await _labels(client)
    if not labels:
        return
    async with hold():
        await read_stamp(client)                         # the key still there
        await ensure_indexes(client, labels, "gxPc")
    await wait_for_indexes(client, labels, "gxPc", _INDEX_WAIT_S)


async def _words_index(client, hold) -> None:
    """The full-text index on the names' words (``gxAlt``) of every label the key holds that has
    none: made under the lock (a DDL writes the key), the lock taken only when one is missing.
    Never waited on — the board's word search reads a label's index only once it is built, and
    its Cypher form until then — so it holds nothing up; and best effort: a busy lock or a refusal
    is logged and the next look tries again (a key made ready is looked at again within
    ``_DRIFT_EVERY_S``); a key gone or a worker stopping (:class:`Stop`) goes through."""
    try:
        labels = await _labels(client)
        if not labels:
            return
        have = words_indexes(getattr(await _ro(client, "CALL db.indexes()"), "result_set", None))
        if all(lbl in have for lbl in labels):
            return
        async with hold():
            await read_stamp(client)                     # the key still there
            made = await ensure_words_indexes(client, labels)
    except Stop as stop:
        if stop.reason != "busy":
            raise
        logger.info("board helpers on %s: the words' full-text index waits for the lock",
                    _name(client))
        return
    except Exception as exc:                             # noqa: BLE001 — the search reads by Cypher
        logger.warning("board helpers on %s: the words' full-text index not made: %s",
                       _name(client), exc)
        return
    if made:
        logger.info("board helpers on %s: the words' full-text index made on %s", _name(client),
                    ", ".join(made))


async def backfill_key(client, helpers: Helpers, *,
                       hold: Optional[Callable[[], contextlib.AbstractAsyncContextManager]] = None,
                       current: Optional[Callable[[], Awaitable[Optional[Helpers]]]] = None,
                       width: Optional[int] = None) -> str:
    """Write the helpers of every node of ``client``'s key whole, then mark its stamp ready.

    ``hold()`` is entered around every step that writes: the graph's projection lock and its
    checks (:meth:`HelpersKeeper._hold`), raising :class:`Stop` when the key may not be written
    now; None for a key no graph owns (the board benchmark's), which nothing else writes.
    ``current()`` reads the containment types again before the stamp is made ready (None: they do
    not change). ``width``: node ids per window, at most ``_MAX_WINDOW``
    (``BOOTSTRAP_BACKFILL_MAX_WRITES``, the enable's cap on one write, by default).

    Returns ``ready`` (also when the stamp turns out ready already); ``changed``, the ontology's
    containment types are not these any more; or ``unsettled``, the key kept being written without
    the helpers. :class:`Stop` goes through."""
    hold = hold or _free
    full = max(_MIN_WINDOW, min(_MAX_WINDOW, int(width or config.BOOTSTRAP_BACKFILL_MAX_WRITES)))
    cypher = window_cypher(helpers)
    size, top, starts = full, None, 0
    while True:
        async with hold():
            stamp = await read_stamp(client)
            if stamp is not None and stamp.trusts(helpers):
                return "ready"
            if stamp is None or not stamp.kept_by(helpers) or stamp.dirty or stamp.cursor is None:
                if starts == _ATTEMPTS:
                    return "unsettled"
                if starts:
                    logger.info("board helpers on %s: written without them since — from the "
                                "first id again", _name(client))
                starts += 1
                await _q(client, _STAMP_START, {"v": HELPERS_VERSION, "d": helpers.digest})
                cursor, top = 0, None
            else:
                cursor = int(stamp.cursor)
            if top is None or cursor > top:
                top = await _top(client)
            more = cursor <= top
            if more:
                wrote = time.monotonic()
                cursor, size = await _window(client, cypher, cursor, size)
                await _q(client, _STAMP_CURSOR, {"c": cursor})
                wrote = time.monotonic() - wrote
        if more:
            size = min(full, size * 2)
            await _sleep(max(_PAUSE_S, wrote))
            continue
        # Past the last id: every node must hold its counts. One that does not was written behind
        # the projector's back with no mark; marked now, the next step starts again.
        unkept = await _unkept(client, top)
        if unkept:
            logger.warning("board helpers on %s: %d node(s) without them after the last window",
                           _name(client), unkept)
            async with hold():
                await read_stamp(client)
                await _q(client, MARK_DIRTY)
            continue
        await _index(client, hold)
        await _words_index(client, hold)
        if current is not None and await current() != helpers:
            return "changed"
        async with hold():
            await read_stamp(client)
            made = _first(await _q(client, _STAMP_READY, {
                "v": HELPERS_VERSION, "d": helpers.digest, "e": uuid.uuid4().hex[:16]}))
        if made:
            return "ready"
        # Marked dirty, or made ready by another, since the last step: the next one sees which.


async def check_key(client, helpers: Helpers, *, sample: int = _DRIFT_SAMPLE) -> Optional[str]:
    """The drift check: ``sample`` of the key's nodes drawn at random, each one's counts against
    a recount, its generation and its name's words; then that every node holds its counts and
    generation. Returns what it found wrong, or None. Read-only, and it takes no lock: each
    statement sees the key as one write left it, and every write keeps the helpers or marks the
    stamp before it writes."""
    top = await _top(client)
    if top >= 0:
        ids = random.sample(range(top + 1), min(sample, top + 1))
        res = await _ro(client, drift_cypher(helpers), {"ids": ids})
        for row in getattr(res, "result_set", None) or []:
            found = _what_drifted(row)
            if found:
                return found
    unkept = await _unkept(client, top)
    return f"{unkept} node(s) hold none" if unkept else None


def _name(client) -> str:
    return str(getattr(client, "name", None) or "the key")


def _keepable() -> tuple:
    """A graph whose key the keeper writes: the platform's own, live (idle, nothing built beside
    it), not a fork's, not in the trash, its version control enabled."""
    return (ProjectionStateORM.owns_falkor_graph.is_(True),
            ProjectionStateORM.status == "idle",
            ProjectionStateORM.falkor_graph_name.isnot(None),
            ProjectionStateORM.candidate_state.is_(None),
            GraphORM.fork_parent_graph_id.is_(None),
            GraphORM.deleted_at.is_(None),
            ~select(1).where(*bootstrap_unfinished(ProjectionStateORM.graph_id))
            .correlate(ProjectionStateORM).exists())


class HelpersKeeper:
    """Writes the board's helpers whole on the keys the platform owns, and marks them ready:
    run by the projection lane (``worker._helpers_loop``), and for one graph on demand
    (``scripts/backfill_board_helpers.py``)."""

    def __init__(self, projector, *, stopping: Callable[[], bool] = lambda: False):
        self._proj = projector
        self._stopping = stopping
        self._checked: Dict[str, float] = {}             # graph id -> last drift check

    def _lock_scope(self):
        """A session for a session-level advisory lock: a connection of its own, as the
        projector's passes take theirs (``FalkorProjector.project_graph``)."""
        s = self._proj._session
        return db.graphver_lock_session() if s is db.graphver_session else s()

    async def run_once(self) -> Dict[str, str]:
        """One look over the owned keys, on one worker at a time: each whose helpers readers may
        not trust is written whole, in turn. Returns what became of each it wrote."""
        if self._proj._containment_resolver is None:
            return {}
        async with self._lock_scope() as lead:
            lock = func.hashtext(_LEADER)
            if not bool(await lead.scalar(select(func.pg_try_advisory_lock(lock)))):
                return {}
            try:
                done: Dict[str, str] = {}
                for graph_id, name, provider in await self._owned():
                    if self._stopping():
                        break
                    try:
                        outcome = await self.keep(graph_id, name, provider)
                    except Exception as exc:                # the next look tries again
                        logger.warning("board helpers on %s (%s) not written: %s", graph_id,
                                       name, exc)
                        outcome = "failed"
                    if outcome != "trusted":
                        done[graph_id] = outcome
                return done
            finally:
                await lead.execute(select(func.pg_advisory_unlock(lock)))

    async def keep(self, graph_id: str, name: Optional[str] = None,
                   provider: Optional[str] = None) -> str:
        """Write the graph's helpers whole if readers may not trust them, or if they do but the
        helpers no longer hold up against a recount (:func:`check_key`, once every
        ``_DRIFT_EVERY_S``). ``trusted``, nothing to write (a check that finds nothing makes the
        words' full-text index where a label has none); ``ready``, written whole; or why not:
        ``not owned`` (the keeper does not write this graph's key), ``unresolved`` (its containment
        types could not be read), ``busy``, ``gone``, ``stopping``, ``changed`` or
        ``unsettled``."""
        if name is None:
            live = await self._live(graph_id)
            if live is None:
                return "not owned"
            name, provider, _ = live
        helpers = await self._proj._resolve_helpers(graph_id)
        if helpers is None:
            return "unresolved"
        client = await self._proj._graph_client(name, provider)
        started = time.monotonic()
        try:
            stamp = await read_stamp(client)
            if stamp is not None and stamp.trusts(helpers):
                if time.monotonic() - self._checked.get(graph_id, float("-inf")) < _DRIFT_EVERY_S:
                    return "trusted"
                drift = await check_key(client, helpers)
                if drift is None:
                    self._checked[graph_id] = time.monotonic()
                    await _words_index(client, lambda: self._held(graph_id, name, provider))
                    return "trusted"
                # Not marked (the lock busy, the key gone): the next look checks again.
                async with self._lock_scope() as lock_s:
                    async with self._hold(lock_s, graph_id, name, provider):
                        # Still the stamp checked: a mark made since told readers itself.
                        marked = (await read_stamp(client) == stamp
                                  and turned(await _q(client, MARK_DIRTY)))
                if marked:
                    await self._drifted(graph_id, name, drift)
                started = time.monotonic()
            logger.info("board helpers on %s (%s): writing them whole", graph_id, name)
            async with self._lock_scope() as lock_s:
                outcome = await backfill_key(
                    client, helpers,
                    hold=lambda: self._hold(lock_s, graph_id, name, provider),
                    current=lambda: self._proj._resolve_helpers(graph_id))
        except Stop as stop:
            return stop.reason
        logger.info("board helpers on %s (%s): %s after %.1fs", graph_id, name, outcome,
                    time.monotonic() - started)
        if outcome == "ready":
            self._checked[graph_id] = time.monotonic()
            # Readers read the stamp once per graph generation.
            from backend.app.providers.graph_generation import bump_graph_generation
            await bump_graph_generation(name, reason="board helpers ready")
        return outcome

    async def _drifted(self, graph_id: str, name: str, drift: str) -> None:
        """Helpers that no longer hold up, the stamp marked: readers told — the graph's generation,
        and every cached read of its data source, which may hold a page built on them
        (``FalkorProjector.tell_readers``) — and the drift counted."""
        logger.warning("board helpers on %s (%s) do not hold up against a recount (%s): reads "
                       "count live until they are written whole again", graph_id, name, drift)
        from backend.app.jobs.metrics import increment
        increment("graphver_helpers_drift_total")
        await self._proj.tell_readers(name, graph_id, reason="board helpers drifted")

    async def _owned(self) -> List[Tuple[str, str, Optional[str]]]:
        async with self._proj._session() as s:
            rows = (await s.execute(
                select(ProjectionStateORM.graph_id, ProjectionStateORM.falkor_graph_name,
                       ProjectionStateORM.falkor_provider)
                .join(GraphORM, GraphORM.id == ProjectionStateORM.graph_id)
                .where(*_keepable())
                .order_by(ProjectionStateORM.graph_id))).all()
        return [(str(g), str(n), p) for g, n, p in rows]

    async def _live(self, graph_id: str) -> Optional[Tuple[str, Optional[str], bool]]:
        """The graph's key now, if the keeper may write it: (name, provider, whether the graph
        has versions to project)."""
        async with self._proj._session() as s:
            row = (await s.execute(
                select(ProjectionStateORM.falkor_graph_name, ProjectionStateORM.falkor_provider,
                       ProjectionStateORM.projected_commit_seq,
                       ProjectionStateORM.target_commit_seq, GraphORM.main_head_commit_seq)
                .join(GraphORM, GraphORM.id == ProjectionStateORM.graph_id)
                .where(ProjectionStateORM.graph_id == graph_id, *_keepable()))).first()
        if row is None:
            return None
        name, provider, projected, target, head = row
        return str(name), provider, int(projected or 0) < max(int(target or 0), int(head or 0))

    @contextlib.asynccontextmanager
    async def _held(self, graph_id: str, name: str,
                    provider: Optional[str]) -> AsyncIterator[None]:
        """:meth:`_hold` on a lock session of its own, taken only when the step runs."""
        async with self._lock_scope() as lock_s:
            async with self._hold(lock_s, graph_id, name, provider):
                yield

    @contextlib.asynccontextmanager
    async def _hold(self, lock_s, graph_id: str, name: str,
                    provider: Optional[str]) -> AsyncIterator[None]:
        """One step under the graph's projection lock, with the graph read again under it:
        :class:`Stop` when the worker is stopping, when the graph's key is no longer this one the
        platform's to write (``gone``), or when the lock, or a moment with no version to project,
        did not come within ``_LOCK_WAIT_S`` (``busy``)."""
        lock = func.hashtext(f"gvproj:{graph_id}")
        deadline = time.monotonic() + _LOCK_WAIT_S
        while True:
            if self._stopping():
                raise Stop("stopping")
            if bool(await lock_s.scalar(select(func.pg_try_advisory_lock(lock)))):
                live = await self._live(graph_id)
                if live is None or live[:2] != (name, provider):
                    await lock_s.execute(select(func.pg_advisory_unlock(lock)))
                    raise Stop("gone")
                if not live[2]:
                    break
                # Versions to project: their pass goes first.
                await lock_s.execute(select(func.pg_advisory_unlock(lock)))
            if time.monotonic() >= deadline:
                raise Stop("busy")
            await _sleep(_LOCK_POLL_S)
        try:
            yield
        finally:
            await lock_s.execute(select(func.pg_advisory_unlock(lock)))
