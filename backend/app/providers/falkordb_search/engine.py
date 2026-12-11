"""Runs one request's share of a search session and answers with its page.

``execute_session_search`` replaces the capped candidate scan for every
search that returns hits:

1. compile the predicate and the order (``keys``, ``relevance``);
2. find the session this exact search already has, or plan a new one
   (``plan``) — a later page is its own session, of the rows after the
   page before;
3. run the units still pending, two at a time, each under its own fleet
   slot, until this request's wait is spent (``waitMs`` for a progressive
   client, ``softDeadlineMs`` otherwise, cut to fit the request timeout); a
   unit started runs to its end or to the end of its budget, and one that
   runs out of time is split in half and retried;
4. answer with the first rows found so far — already in their final order,
   because every unit returns its best rows and the merge keeps the best of
   all — hydrated into hits exactly as the capped engine hydrated its page.

The counts are exact: the units partition the scope and each counts its
own matches. Nothing is capped. The facets a query asks for still pivot on
the capped engine's statements (``_run_aggregation``); they are computed
once per session, in the background of the request that started it.
"""
from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import hashlib
import json
import logging
import math
import time
from datetime import datetime, timezone
from typing import Any, AsyncContextManager, Callable, Dict, List, Optional, Tuple

from backend.app.jobs.metrics import increment
from backend.app.providers.falkordb_deep_search import (
    _RESERVED_NODE_KEYS,
    _build_compiler_for_provider,
    _candidate_prefixes,
    _hydrate_ancestors,
    _hydrate_hits,
    _resolve_candidate_cap,
    _run_aggregation,
    decode_cursor,
    encode_cursor,
    refuse_trace,
)
from backend.app.providers.falkordb_provider import (
    _identity_str, _pinned_identity, search_replica_ceiling_s,
)
from backend.common.providers.identity import DEFAULT_IDENTITY_PROPERTY
from backend.app.providers.falkordb_search.keys import build_sort_spec
from backend.app.providers.falkordb_search.keys import SortSpec, identity_key
from backend.app.providers.falkordb_search.plan import (
    REPLY_ROWS_MAX,
    Context,
    Unit,
    after_statement,
    count_statement,
    describe_unit,
    expand_unit,
    make_plan,
    page_statements,
    raw_probe_statement,
    read_members,
    tally_statement,
    within_hops,
)
from backend.app.providers.falkordb_search.raw_properties import (
    answered,
    empty_params,
    evaluate_rows,
    graph_raw_labels,
)
from backend.app.providers.falkordb_search.relevance import score_expr
from backend.app.providers.falkordb_search.session import (
    COMPLETE,
    FAILED,
    RUNNING,
    Session,
    SessionStore,
    Tally,
    add_tally,
    store_for,
    wait_for_commit,
)
from backend.app.services.deep_search import (
    CompileError,
    NothingReusable,
    SearchFailed,
    SearchRunContext,
    SessionStoreUnavailable,
    get_deep_search_settings,
)
from backend.common.adapters.circuit import ProviderUnavailable, is_queue_full_reply
from backend.common.models.search import (
    ScopeDiagnostics,
    SearchAggregateBucket,
    SearchProgress,
    SearchQuery,
    SearchResultPage,
)

logger = logging.getLogger(__name__)

#: Bumped when a session's meaning changes, so no session from an older
#: build answers a newer one's request. (3: a search asking for the
#: ``ancestor`` facet tallies it during the scan. 4: a descendantOf reaches
#: its own ``maxDepth``, which older sessions ignored. 5: a unit carries a
#: band of edge IDs and a pass, a Connections search's. 6: a search by words,
#: which older builds refused.)
ENGINE_VERSION = "6"

#: Slack past the last unit's budget before a request stops waiting for it
#: (the budget ends a unit first), and in the request's lease.
_GRACE_S = 3.0

#: The longest a request runs: inside the 120 s timeout of ``/graph/`` routes
#: and the browser's 150 s. A unit a request starts is never given up for the
#: request's sake — only by its own budget (``unit_budget``) — so the wait a
#: request may spend starting units is cut to leave room for the last one's.
_REQUEST_S = 100.0

#: The least time a page's hits get to learn where they sit (their ancestor
#: paths) — a progressive wait may have been spent on the scan by then.
_PATHS_FLOOR_S = 1.5

#: The least time a page's hits (up to a session's 1000 rows) get to be
#: read — after a long scan the request's deadline is usually spent, and
#: half a second turned a finished search into a 504.
_HYDRATE_FLOOR_S = 5.0

#: How often the graph store may drop its connection on one unit, while it
#: answered others in between, before that unit is left out — rather than
#: knocking the store over every time it comes round.
_DROPS_MAX = 5

#: How long a failed session is kept: a request naming it hears why it
#: stopped. Deleted at once, the next poll found nothing, planned the search
#: again from zero and failed the same way — for as long as the client kept
#: asking. Only a fresh run (no ``sessionId``) plans it again.
FAILED_TTL_S = 120

#: Facets computed in this process, by session, while they run.
_FACET_TASKS: Dict[str, "asyncio.Task[None]"] = {}

#: Why a search in a view whose members are too many to list as its roots
#: answers without its facets (other than what its matches sit in).
FACETS_PAST_THE_CAP = ("This view has too many members for its facets to be counted, so they "
                       "are left empty — the matches and their count are exact.")


async def execute_session_search(
    provider, query: SearchQuery, *, context: SearchRunContext,
) -> SearchResultPage:
    if query.predicate.kind == "edges":
        from backend.app.providers.falkordb_search.edges import execute_edge_search
        return await execute_edge_search(provider, query, context=context)
    settings = get_deep_search_settings()
    started = time.monotonic()
    options = query.options
    progressive = options.wait_ms is not None
    wait_s = (options.wait_ms if progressive else options.soft_deadline_ms) / 1000.0
    deadline = request_deadline(started, wait_s, unit_budget(settings))
    admit = context.admit

    async def run(cypher: str, params: Dict[str, Any], timeout_s: float):
        async with (admit() if admit else contextlib.nullcontext()):
            return await provider._ro_query(cypher, params=params, timeout=timeout_s)

    page_size = options.page_size
    # The rows a session keeps: whole pages, at least ``session_rows``.
    k = page_size * max(1, math.ceil(settings.session_rows / page_size))
    query_id = query_identity(query, context.scope_hash, k)
    cursor = _read_cursor(options.cursor, query_id)
    store = store_for(provider)

    # A later page the session behind the previous one already holds.
    if cursor is not None and cursor.get("sid"):
        held = await store.load(cursor["sid"])
        if (held is not None and held.status == COMPLETE and held.query_id == query_id
                and int(cursor.get("pos", 0)) < len(held.rows)):
            return await _answer(provider, query, held, int(cursor["pos"]), context,
                                 started, deadline, total=cursor.get("t"), cache_hit=True,
                                 progressive=progressive, facets=None, wants_facets=False)

    after = cursor.get("after") if cursor is not None else None
    # A first page this query already has — this data's, or a recent one
    # inside the reuse window — answers without a scan. Past the window the
    # latest still answers, stale, until the scan that replaces it completes.
    last: Optional[Session] = None
    if after is None and not options.session_id and context.reuse_s > 0:
        reused, last = await _reusable(store, query_id, context)
        if reused is not None:
            return await _answer(provider, query, reused, 0, context, started, deadline,
                                 total=None, cache_hit=True, progressive=progressive,
                                 facets=None, wants_facets=False)

    async def last_one() -> SearchResultPage:
        # How often readers were spared a rescan's rows so far.
        increment("search_last_page_answers_total")
        return await _answer(provider, query, last, 0, context, started, deadline,
                             total=None, cache_hit=True, progressive=progressive,
                             facets=None, wants_facets=False)

    if not context.scan:
        # Only what is there: a scan another request runs answers with how far
        # it has got; anything else is the caller's to decide.
        there = (await _find(store, options.session_id, query_id, after)
                 or await store.load(session_id(query_id, context.data_version, after)))
        if there is None or there.status == FAILED:
            raise NothingReusable(query_id)
        if there.status != COMPLETE and last is not None:
            # A scan is replacing the last complete page. The caller moves it on
            # (``scan``), and that answers with the last page until it completes:
            # never the rows found so far, and never a wait on another's turn.
            raise NothingReusable(query_id)
        return await _answer(provider, query, there, 0, context, started, deadline,
                             total=cursor.get("t") if cursor else None,
                             cache_hit=there.status == COMPLETE, progressive=progressive,
                             facets=None, wants_facets=False)

    # Compiled only now, to start a scan or move one on: every answer above comes
    # from a session already there, and compiling first reads which labels keep
    # raw properties — a scan of every node — which none of them needs.
    compiler, raw_labels = await _compiler_for(provider, run, context, settings)
    where = compiler.compile(query.predicate, scope_depth=query.scope.max_depth)
    if compiler.hoisted_path is not None:
        raise CompileError("path search is not run by the uncapped engine")
    hops, hop_params, hop_parts = within_hops(compiler)
    name_key = getattr(provider, "_name_property", None)
    relevance = None
    if options.sort == "relevance" and not options.sort_property:
        relevance = score_expr(query, name_key=name_key,
                               reserved_keys=frozenset(_RESERVED_NODE_KEYS),
                               words_by=compiler.words_by)
    sort = build_sort_spec(query, name_key=name_key, relevance=relevance)
    containment = _containment(provider)
    ctx = Context(
        where=where, params={**compiler.params, **hop_params}, sort=sort,
        containment=containment, max_depth=int(query.scope.max_depth or 12),
        visible=(list(query.scope.visible_urns or [])
                 if query.scope.scope_mode == "visible" else None),
        within_hops=hops, hop_parts=hop_parts, tail=tuple(compiler.tail),
        tally=(options.results == "both" and bool(containment)
               and any(a.by == "ancestor" for a in options.aggregations or [])),
        raw_leaves=tuple(compiler.raw_leaves or ()), raw_labels=raw_labels,
        members=context.members,
    )
    session, created = await _session_for(provider, query, compiler, store, run, query_id,
                                          k, after, context, deadline, settings)

    facets = None
    wants_facets = (after is None and options.results == "both"
                    and bool(options.aggregations))
    # The ``ancestor`` facet is tallied by the scan itself; the others come
    # from the capped engine's statements, computed beside it.
    capped_specs = [a for a in options.aggregations or [] if a.by != "ancestor"]
    if wants_facets and capped_specs:
        # The capped statements read a view's listed roots alone, never its members.
        facets = (await _facets(provider, query, capped_specs, session.sid, store, run,
                                settings, compiler.words_by)
                  if context.members is None else {"refused": FACETS_PAST_THE_CAP})

    # With a complete page to answer while it runs, this request moves the scan on
    # if it can, and never waits on another request's turn at it.
    session = await _advance(session, created, store, _SearchWork(session, ctx, run),
                             deadline, settings, slot=context.slot, wait=last is None)
    if session.status != COMPLETE and last is not None:
        return await last_one()
    if session.status == FAILED:
        raise SearchFailed(f"search failed: {session.error}")
    if session.status == COMPLETE and session.after is None and context.reuse_s > 0:
        # The latest complete first page: what answers, marked stale, while
        # the data changes under it (``_reusable``).
        await store.point(_latest(query_id), session.sid, settings.session_ttl_seconds)
    if wants_facets and capped_specs and facets is None:
        facets = await _await_facets(store, session.sid, deadline)
    return await _answer(provider, query, session, 0, context, started, deadline,
                         total=cursor.get("t") if cursor else None, cache_hit=False,
                         progressive=progressive, facets=facets, wants_facets=wants_facets)


def _latest(query_id: str) -> str:
    return f"latest:{query_id}"


def reuse_window(query_id: str, reuse_s: float) -> float:
    """``reuse_s``, spread ±20 % by query, so the windows of feeds read
    together don't all close together and send them to scan at once."""
    return reuse_s * (0.8 + 0.4 * (int(query_id[:8], 16) / 0xFFFFFFFF))


async def _reusable(store: SessionStore, query_id: str,
                    context: SearchRunContext) -> Tuple[Optional[Session], Optional[Session]]:
    """A complete first page of this query: this data's, else the latest one
    while it is inside the reuse window — read before the data last changed,
    so answered stale and as of when it was read. None: it must be scanned.

    And the latest complete one of any age (while the store keeps it): what
    still answers, stale, while the scan that replaces it runs — never the
    rows that scan has found so far."""
    current = await store.load(session_id(query_id, context.data_version, None))
    if current is not None and current.status == COMPLETE:
        return current, current
    latest_sid = await store.pointed(_latest(query_id))
    if not latest_sid or (current is not None and latest_sid == current.sid):
        return None, None
    latest = await store.load(latest_sid)
    if not (latest is not None and latest.status == COMPLETE and latest.query_id == query_id
            and latest.after is None):
        return None, None
    if time.time() - latest.created < reuse_window(query_id, context.reuse_s):
        return latest, latest
    return None, latest


async def execute_count_session(
    provider, query: SearchQuery, *, context: SearchRunContext, advance: bool = True,
) -> Dict[str, Any]:
    """How many entities in scope match ``query.predicate`` — exactly, in
    as many requests as the scan takes. The count's own session: the same
    units a search reads, each only counted (no ordering, no rows), so a
    rule's total costs a fraction of a search. ``options.waitMs`` bounds
    this request; ``options.sessionId`` continues a count.

    ``advance=False`` only reads where the count has got to — no planning,
    no scanning — so a caller with many counts can decide which to move on."""
    if not advance:
        query_id = query_identity(query, context.scope_hash, 0)
        store = store_for(provider)
        session = await _find(store, query.options.session_id, query_id, None)
        if session is not None and session.status == FAILED:
            raise SearchFailed(f"count failed: {session.error}")
        session = session or await store.load(session_id(query_id, context.data_version, None))
        if session is None or session.status == FAILED:
            return {"count": 0, "status": "running", "sessionId": None, "progress": None,
                    "dataVersion": context.data_version, "notes": []}
        return _count_answer(session)
    if query.predicate.kind == "edges":
        from backend.app.providers.falkordb_search.edges import execute_edge_count
        return await execute_edge_count(provider, query, context=context)
    settings = get_deep_search_settings()
    started = time.monotonic()
    options = query.options
    deadline = request_deadline(started, (options.wait_ms if options.wait_ms is not None
                                          else options.soft_deadline_ms) / 1000.0,
                                unit_budget(settings))
    admit = context.admit

    async def run(cypher: str, params: Dict[str, Any], timeout_s: float):
        async with (admit() if admit else contextlib.nullcontext()):
            return await provider._ro_query(cypher, params=params, timeout=timeout_s)

    compiler, raw_labels = await _compiler_for(provider, run, context, settings)
    where = compiler.compile(query.predicate, scope_depth=query.scope.max_depth)
    if compiler.hoisted_path is not None:
        raise CompileError("a path search has no count")
    hops, hop_params, hop_parts = within_hops(compiler)
    ctx = Context(
        where=where, params={**compiler.params, **hop_params},
        sort=SortSpec((identity_key(),)), containment=_containment(provider),
        max_depth=int(query.scope.max_depth or 12),
        visible=(list(query.scope.visible_urns or [])
                 if query.scope.scope_mode == "visible" else None),
        within_hops=hops, hop_parts=hop_parts, tail=tuple(compiler.tail),
        raw_leaves=tuple(compiler.raw_leaves or ()), raw_labels=raw_labels,
        members=context.members,
    )
    query_id = query_identity(query, context.scope_hash, 0)
    store = store_for(provider)

    session, created = await _session_for(provider, query, compiler, store, run, query_id,
                                          0, None, context, deadline, settings)
    session = await _advance(session, created, store, _SearchWork(session, ctx, run),
                             deadline, settings)
    if session.status == FAILED:
        raise SearchFailed(f"count failed: {session.error}")
    return _count_answer(session)


async def _compiler_for(provider, run, context: SearchRunContext, settings):
    """The provider's compiler — answering property conditions for values
    kept in ``propertiesRaw`` too, when the graph keeps any, and a search by
    words as the key's helpers allow (``words_by``) — and the labels whose
    nodes keep values raw."""
    compiler = _build_compiler_for_provider(provider)
    compiler.words_by = await words_by(provider)
    timeout_s = max(1.0, statement_s(settings))
    raw_labels = await graph_raw_labels(provider, lambda c, p: run(c, p, timeout_s),
                                        context.data_version, shared=store_for(provider))
    if raw_labels:
        compiler.raw_leaves = []
    return compiler, raw_labels


async def words_by(provider) -> str:
    """How ``provider``'s searches by words are answered
    (``_Compiler.words_by``): on the words its board helpers keep of each name
    where its key's stamp trusts them (``_name_words``), else by Contains."""
    trusted = getattr(provider, "_name_words", None)
    return "words" if trusted is not None and await trusted() else "contains"


def _count_answer(session: Session) -> Dict[str, Any]:
    return {
        "count": session.count,
        "status": "complete" if session.status == COMPLETE else "running",
        "sessionId": session.sid,
        "progress": {"scanned": session.scanned,
                     "total": max(session.total, session.scanned),
                     "matched": session.count},
        "dataVersion": session.data_version,
        "notes": list(session.notes),
        "lowerBound": bool(session.left_out),
    }


async def _session_for(provider, query, compiler, store, run, query_id: str, k: int,
                       after, context: SearchRunContext, deadline: float, settings
                       ) -> Tuple[Session, bool]:
    """The session this request continues — the one the client named, if it
    answers this query, else this data version's — or a newly planned one.
    Also whether it was just created."""
    session = await _find(store, query.options.session_id, query_id, after)
    if session is not None:
        return session, False
    sid = session_id(query_id, context.data_version, after)
    session = await store.load(sid)
    if session is not None and session.status != FAILED:
        return session, False
    plan = await make_plan(
        provider, query, compiler,
        run=lambda c, p: run(c, p, max(1.0, statement_s(settings))),
        width=settings.chunk_width, walk_max=settings.walk_max,
        timeout_s=max(0.5, deadline - time.monotonic()), members=context.members,
    )
    return Session.start(sid, query_id, context.data_version, after, k, plan,
                         scope_hash=context.scope_hash), True


class _SearchWork:
    """What a search (or a count) takes from each unit: its exact count, its
    first rows and — when the search tallies ancestors — their counts, which
    the session commits beside it (so a unit is tallied exactly when it is
    counted)."""

    #: A part that can't be read is left out and said so (``_leave_out``).
    skips = True

    def __init__(self, session: Session, ctx: Context, run) -> None:
        self.session, self.ctx, self.run = session, ctx, run
        self.tally: Dict[str, Tally] = {}

    async def begin(self, store: SessionStore) -> None:
        """Called once the lease is held; a search keeps nothing to load."""

    async def unit(self, unit: Unit, timeout_s: float):
        return await _run_unit(unit, self.session, self.ctx, self.run, timeout_s)

    async def expand(self, unit: Unit, timeout_s: float) -> Optional[List[Unit]]:
        return await expand_unit(unit, self.ctx, self.run, timeout_s)

    async def describe(self, unit: Unit) -> Optional[str]:
        return await describe_unit(unit, self.run)

    def fold(self, unit: Unit, result) -> None:
        count, rows, tallied = result
        self.session.count += count
        if rows:
            self.session.rows = self.ctx.sort.merge(self.session.rows, rows,
                                                    limit=self.session.k)
        for urn, name, label, et, k in tallied:
            urn = _identity_str(urn)             # keyed as the client asks for it: text
            if urn:
                add_tally(self.tally, urn, [k, name or "", label or "", {et or "": k}])

    def commit(self) -> Dict[str, Any]:
        """What the store saves with the session, in the same transaction."""
        return {"tallies": self.tally or None}


def statement_s(settings) -> float:
    """How long one statement may run: the chunk timeout — on a cluster,
    never past what one search read may hold a replica
    (``search_replica_ceiling_s``)."""
    ceiling = search_replica_ceiling_s()
    configured = settings.chunk_timeout_ms / 1000.0
    return configured if ceiling is None else min(configured, ceiling)


def unit_budget(settings, passes: int = 1) -> float:
    """How long one unit may run: ``passes`` statements' timeout (a unit that
    reads in several passes gets more), within what a request can hold."""
    return min(passes * statement_s(settings), _REQUEST_S - 2 * _GRACE_S)


def _last_try_s() -> float:
    """The longest one unit may run: the whole of a request, less the grace
    at either end — on a cluster, what one search read may hold a replica.
    A unit that can't be cut gets it once (``_recover``)."""
    ceiling = search_replica_ceiling_s()
    longest = _REQUEST_S - 2 * _GRACE_S
    return longest if ceiling is None else min(longest, ceiling)


def request_deadline(started: float, wait_s: float, unit_s: float) -> float:
    """When a request stops starting units: after the wait it asked for, cut
    so that the last unit it starts still ends inside ``_REQUEST_S``."""
    return started + max(0.0, min(wait_s, _REQUEST_S - unit_s - 2 * _GRACE_S))


async def _advance(session: Session, created: bool, store: SessionStore, work,
                   deadline: float, settings, ttl_s: Optional[int] = None,
                   unit_s: Optional[float] = None,
                   slot: Optional[Callable[[], AsyncContextManager[bool]]] = None,
                   wait: bool = True) -> Session:
    """This request's share of the scan: under the session's lease, run
    what is pending until ``deadline`` — each unit by ``work``, within
    ``unit_s`` (``unit_budget``) — and commit it; or, when another request
    holds the lease, answer with its next commit.

    ``slot`` (``SearchRunContext.slot``) is taken only here, by the request
    that holds the lease: a request waiting on another's commit holds none.
    With none free, the lease goes straight back and the scan stands where it
    is — saved, when it is new, so whoever continues it finds it."""
    ttl_s = ttl_s or settings.session_ttl_seconds
    unit_s = unit_s or unit_budget(settings)
    if session.status != RUNNING:
        if created:
            # Nothing to run (an empty scope): keep the answer all the same.
            await store.save(session, None, ttl_s)
        return session
    budget_s = max(0.0, deadline - time.monotonic())
    # Held until the last unit this request starts has spent its budget, and
    # the commit after it — a last try's, when one is waiting (``_hop``).
    last_tries = any(u.last_try for u in session.pending)
    lease_ms = int((budget_s + (_last_try_s() if last_tries else unit_s) + 2 * _GRACE_S) * 1000)
    token = await store.lease(session.sid, lease_ms)
    if token is None:
        if not wait:
            return session
        return await wait_for_commit(store, session.sid, session, deadline) or session
    try:
        async with (slot() if slot is not None else contextlib.nullcontext(True)) as moving:
            if not moving:
                # No slot free: the scan stands as it is, for this request or
                # another to move on — not held while its readers wait.
                if created:
                    await store.save(session, token, ttl_s)
                return session
            # The lease is ours: carry on from the latest commit, not from what
            # was read before taking it — another request may have committed and
            # let go in between, and running its units again would count them
            # twice. A search planned afresh replaces the failed session it
            # shares an id with.
            latest = await store.load(session.sid)
            if latest is not None and not (created and latest.status == FAILED):
                session.adopt(latest)
            await work.begin(store)
            try:
                await _hop(session, work, deadline, settings, unit_s, last_tries=last_tries)
            finally:
                if session.status == FAILED:
                    await store.save(session, token, FAILED_TTL_S)
                else:
                    await store.save(session, token, ttl_s, **work.commit())
    finally:
        # Given back even when the commit failed: held to its expiry, the next
        # request found the session busy and only waited on it.
        try:
            await store.release(session.sid, token)
        except SessionStoreUnavailable:
            _release_later(store, session.sid, token, lease_ms / 1000.0)
            raise
    return session


#: How often a lease the cache couldn't take back is given back again.
_RELEASE_RETRY_S = 2.0

#: Those still being given back — held, so a pending one isn't collected.
_RELEASING: set = set()


def _release_later(store: SessionStore, sid: str, token: str, within_s: float) -> None:
    """Give a lease back once the cache answers again. With the cache gone,
    the commit and the release both fail, and the lease held the session to
    its expiry: every request after the cache came back only waited on it.
    Past ``within_s`` the lease has lapsed by itself; and a release names its
    token, so it never gives back another request's."""
    async def retry() -> None:
        end = time.monotonic() + within_s
        while time.monotonic() < end:
            await asyncio.sleep(_RELEASE_RETRY_S)
            with contextlib.suppress(SessionStoreUnavailable):
                await store.release(sid, token)
                return

    task = asyncio.get_running_loop().create_task(retry())
    _RELEASING.add(task)
    task.add_done_callback(_RELEASING.discard)


# ---------------------------------------------------------------------------
# Identity
# ---------------------------------------------------------------------------

def query_identity(query: SearchQuery, scope_hash: str, k: int) -> str:
    """What a session answers: the predicate, the resolved scope, the order,
    the facets and the rows it keeps — never the wait or the cursor. The
    rows kept are whole pages of at least ``session_rows``, so most page
    sizes share one session."""
    scope = query.scope
    payload = {
        "engine": ENGINE_VERSION,
        "predicate": query.predicate.model_dump(mode="json", by_alias=True),
        "scope": {
            "hash": scope_hash, "mode": scope.scope_mode,
            "roots": sorted(scope.root_urns or []),
            "visible": sorted(scope.visible_urns or []),
            "types": sorted(scope.entity_types or []),
            "depth": scope.max_depth,
        },
        "sort": [query.options.sort, query.options.sort_property, query.options.sort_dir],
        "facets": [a.model_dump(mode="json", by_alias=True)
                   for a in (query.options.aggregations or [])],
        "cap": query.options.candidate_cap,
        "k": k,
    }
    ident = _pinned_identity()
    if ident != DEFAULT_IDENTITY_PROPERTY:
        # A mapped identity answers differently (it reaches entities with no urn): a
        # session from before the mapping changed is never reused under it.
        payload["identity"] = ident
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha1(canonical.encode("utf-8")).hexdigest()


def session_id(query_id: str, data_version: str, after: Optional[List[Any]]) -> str:
    raw = json.dumps([query_id, data_version, after], separators=(",", ":"), default=str)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:32]


def _read_cursor(raw: Optional[str], query_id: str) -> Optional[Dict[str, Any]]:
    if not raw:
        return None
    state = decode_cursor(raw)
    if state.get("v") != 2 or state.get("q") != query_id:
        raise CompileError("cursor was issued for a different query — restart "
                           "from the first page")
    if not isinstance(state.get("after"), list):
        raise CompileError("cursor is malformed")
    return state


async def _find(store: SessionStore, sid: Optional[str], query_id: str,
                after: Optional[List[Any]]) -> Optional[Session]:
    """The session a client asked to continue — only if it answers this
    very query (a sessionId is a hint, never an authority). A failed one
    too (``FAILED_TTL_S``): the client is told why it stopped, rather than
    the search being planned again behind its back."""
    if not sid:
        return None
    session = await store.load(sid)
    if session is None or session.query_id != query_id or session.after != after:
        return None
    return session


def _containment(provider) -> Tuple[str, ...]:
    try:
        return tuple(sorted(provider._get_containment_edge_types()))
    except Exception:
        return ()


# ---------------------------------------------------------------------------
# The scan
# ---------------------------------------------------------------------------

async def _hop(session: Session, work, deadline: float, settings, unit_s: float,
               last_tries: bool = False) -> None:
    """Run pending units until ``deadline``, ``chunk_concurrency`` at a time,
    each by ``work``, folding each into the session as it lands.

    A unit started runs until it is done or has spent its budget
    (``unit_s``) — never given up because the request's wait is over: put
    back whole, it would be started again by the next request, and the next,
    and a unit slower than a client's wait would never finish. Over budget it
    is split, as a unit the graph timed out is (``_recover``).

    A graph that can't take a unit just now — busy, loading, failing over,
    unreachable — gets it back and nothing new starts (``_hold``); when this
    request moved nothing on, it answers with why, and the session keeps
    what it has. A last try runs only first, and only when the lease was
    taken for one (``last_tries``)."""
    timeout_s = statement_s(settings)
    longest = _last_try_s()
    in_flight: Dict["asyncio.Task[Any]", Unit] = {}
    held: Optional[BaseException] = None
    moved = False
    first_wave = True
    ends = 0.0
    try:
        while session.status == RUNNING:
            # Past the deadline nothing new starts — except the request's
            # first wave, so a client polling with no wait still moves the
            # scan on. Only that first wave: a unit started later would run
            # past the lease, which covers one unit's budget past the deadline.
            while (session.pending and held is None
                   and len(in_flight) < settings.chunk_concurrency
                   and (first_wave or time.monotonic() < deadline)):
                if session.pending[0].last_try and not (first_wave and last_tries):
                    break
                unit = session.pending.pop(0)
                budget = longest if unit.last_try else unit_s
                task = asyncio.ensure_future(asyncio.wait_for(
                    work.unit(unit, longest if unit.last_try else timeout_s), budget))
                in_flight[task] = unit
                ends = max(ends, time.monotonic() + budget)
            first_wave = False
            if not in_flight:
                break
            wait = max(0.0, max(deadline, ends) + _GRACE_S - time.monotonic())
            done, _ = await asyncio.wait(in_flight, timeout=wait,
                                         return_when=asyncio.FIRST_COMPLETED)
            if not done:
                break
            for task in done:
                unit = in_flight.pop(task)
                try:
                    result = task.result()
                except Exception as exc:        # noqa: BLE001 — classified below
                    why = _held_up(exc)
                    if why is not None:
                        held = held or exc
                        await _hold(session, work, unit, why)
                        continue
                    if _is_pressure(exc) and await _recover(session, work, unit, timeout_s):
                        continue
                    logger.warning("search session %s: unit failed: %r", session.sid, exc)
                    session.status = FAILED
                    session.error = _describe(exc)
                    break
                session.scanned += unit.size
                work.fold(unit, result)
                moved = True
        if session.status == RUNNING and not session.pending and not in_flight:
            session.status = COMPLETE
        if held is not None and not moved and session.status == RUNNING:
            raise held
    finally:
        for task, unit in in_flight.items():
            task.cancel()
            session.pending.insert(0, unit)


def _held_up(exc: BaseException) -> Optional[str]:
    """Why the graph could not take a unit just now: ``"busy"`` — full,
    loading, failing over, or its breaker open — or ``"dropped"``, the
    connection to it lost; None when the unit itself is the problem."""
    from backend.app.services.versioning.job_lease import is_transient
    if _is_pressure(exc):
        return None
    if isinstance(exc, ProviderUnavailable) or is_queue_full_reply(exc):
        return "busy"
    if is_transient(exc):
        return "dropped"
    return None


async def _hold(session: Session, work, unit: Unit, why: str) -> None:
    """Give back a unit the graph could not take: first in line when it is
    busy; last when the connection dropped, so the units behind it run once
    the store is back. A drop counts against the unit only when the store
    answered meanwhile — other units landed since its last drop, or it
    answers now — so an outage never leaves a unit out, but a unit that
    keeps knocking the store over is (``_DROPS_MAX``)."""
    if why == "busy":
        session.pending.insert(0, unit)
        return
    answered = session.scanned > unit.drop_mark or await _answers(work)
    drops = unit.drops + (1 if answered else 0)
    if drops >= _DROPS_MAX and getattr(work, "skips", False):
        await _leave_out(session, work, unit, "Checking {} kept cutting the connection to the "
                                              "graph store, so it was left out")
        return
    session.pending.append(dataclasses.replace(unit, drops=drops, drop_mark=session.scanned))


async def _answers(work) -> bool:
    """Whether the graph store answers at all just now."""
    try:
        await work.run("RETURN 1", {}, 2.0)
        return True
    except Exception:                                   # noqa: BLE001 — not answering is the answer
        return False


async def _recover(session: Session, work, unit: Unit, timeout_s: float) -> bool:
    """A unit that ran out of time or memory: retried as its halves; else
    read one level down (``work.expand``); else given one last try at the
    longest budget a unit may have (``_last_try_s``); else, when the work can
    do without it, left out and said so. False: it can't go on without the
    unit."""
    parts = unit.split()
    if not parts and not unit.last_try and hasattr(work, "expand"):
        try:
            parts = await work.expand(unit, timeout_s)
        except Exception as exc:                # noqa: BLE001 — the last try is next
            logger.info("search session %s: a unit could not be read one level down: %r",
                        session.sid, exc)
    if parts:
        session.pending[0:0] = parts
        return True
    if not unit.last_try:
        session.pending.insert(0, dataclasses.replace(unit, last_try=True))
        return True
    if getattr(work, "skips", False):
        await _leave_out(session, work, unit,
                         "{} couldn’t be checked in time, so it was left out")
        return True
    return False


async def _leave_out(session: Session, work, unit: Unit, why: str) -> None:
    """Count a unit as read without its matches — the count is then a floor
    — and say which part of the graph it was (the first few)."""
    session.scanned += unit.size
    session.left_out += 1
    if session.left_out <= 3:
        what = await work.describe(unit) if hasattr(work, "describe") else None
        sentence = why.format(what or "part of the graph")
        session.notes.append(sentence[:1].upper() + sentence[1:]
                             + " — there may be more matches than shown.")
    elif session.left_out == 4:
        session.notes.append("Other parts of the graph were left out too.")


async def unit_context(unit: Unit, ctx: Context, run, timeout_s: float) -> Context:
    """``ctx`` for one unit: the values its nodes keep raw answered first
    (``raw_properties``) — none to read in a label whose nodes keep nothing
    raw."""
    if not ctx.raw_leaves:
        return ctx
    lists = empty_params(ctx.raw_leaves)
    if unit.label is None or unit.label in ctx.raw_labels:
        rows: List[Any] = []
        after = -1
        while True:
            cypher, params = raw_probe_statement(unit, ctx, after)
            page = (await run(cypher, params, timeout_s)).result_set or []
            rows += page
            if len(page) < REPLY_ROWS_MAX:
                break
            after = page[-1][0]
        lists = evaluate_rows(rows, ctx.raw_leaves)
    return dataclasses.replace(
        ctx, where=answered(ctx.where, ctx.raw_leaves, lists),
        tail=tuple(answered(t, ctx.raw_leaves, lists) for t in ctx.tail),
        params={**ctx.params, **lists})


async def _run_unit(unit: Unit, session: Session, ctx: Context, run, timeout_s: float
                    ) -> Tuple[int, List[List[Any]], List[List[Any]]]:
    """One unit's exact count, ordered first rows and — when the search
    tallies ancestors — its ``[urn, name, label, entity type, matches]``
    rows (a later page's session counts nothing — the total is page 1's;
    a count session keeps no rows)."""
    unit = await read_members(unit, ctx)
    if unit.kind == "members" and not unit.urns:
        return 0, [], []        # every member of its band is whole, or inside one
    ctx = dataclasses.replace(ctx, clamp_depths=tuple(session.clamp_depths))
    ctx = await unit_context(unit, ctx, run, timeout_s)
    if session.k == 0:
        cypher, params = count_statement(unit, ctx, session.clamps)
        res = await run(cypher, params, timeout_s)
        rs = res.result_set or []
        return (int(rs[0][0]) if rs else 0), [], []
    if session.after is not None:
        cypher, params = after_statement(unit, ctx, session.clamps, session.k, session.after)
        res = await run(cypher, params, timeout_s)
        return 0, [list(r) for r in (res.result_set or [])], []
    count, rows, tallied = 0, [], []
    statements = page_statements(unit, ctx, session.clamps, session.k)
    reads = [run(c, p, timeout_s) for c, p, _ in statements]
    if ctx.tally:
        reads.append(_tally(unit, ctx, session.clamps, run, timeout_s))
    results = await asyncio.gather(*reads)
    if ctx.tally:
        tallied = results.pop()
    for (_, _, yields), res in zip(statements, results):
        rs = res.result_set or []
        if yields == "both":
            if rs:
                count, rows = int(rs[0][0]), [list(r) for r in (rs[0][1] or [])]
        elif yields == "count":
            count = int(rs[0][0]) if rs else 0
        else:
            rows = [list(r) for r in rs]
    return count, rows, tallied


async def _tally(unit: Unit, ctx: Context, clamps, run, timeout_s: float) -> List[List[Any]]:
    """The unit's ``[urn, name, label, entity type, matches]`` rows, read a
    page of ancestors at a time (``tally_statement``)."""
    tallied: List[List[Any]] = []
    after = -1
    while True:
        cypher, params = tally_statement(unit, ctx, clamps, after)
        page = (await run(cypher, params, timeout_s)).result_set or []
        for _, urn, name, label, per in page:
            tallied += [[urn, name, label, et, k] for et, k in per or []]
        if len(page) < REPLY_ROWS_MAX:
            return tallied
        after = page[-1][0]


def _is_pressure(exc: BaseException) -> bool:
    """A unit that ran out of time or memory: worth retrying smaller."""
    from backend.app.providers.falkordb_provider import (
        _is_query_memory_error,
        _is_query_timeout_error,
    )
    return (isinstance(exc, (asyncio.TimeoutError, TimeoutError))
            or _is_query_timeout_error(exc) or _is_query_memory_error(exc))


def _describe(exc: BaseException) -> str:
    text = str(exc) or type(exc).__name__
    return text[:300]


# ---------------------------------------------------------------------------
# Facets
# ---------------------------------------------------------------------------

async def _facets(provider, query: SearchQuery, specs, sid: str, store: SessionStore, run,
                  settings, words_by: Optional[str] = None
                  ) -> Optional[List[List[Dict[str, Any]]]]:
    """The session's ``specs`` facets when computed; otherwise start
    computing them (once per session, in this process) and answer None
    meanwhile. ``words_by``: as the search answers a search by words."""
    held = await store.load_facets(sid)
    if held is not None:
        return held
    budget_s = query.options.soft_deadline_ms / 1000.0
    if sid not in _FACET_TASKS and await store.claim_facets(sid, int(budget_s) + 30):
        task = asyncio.ensure_future(
            _compute_facets(provider, query, specs, sid, store, run, budget_s, settings,
                            words_by=words_by))
        _FACET_TASKS[sid] = task
        task.add_done_callback(lambda _t: _FACET_TASKS.pop(sid, None))
    return None


async def _compute_facets(provider, query: SearchQuery, specs, sid: str, store: SessionStore,
                          run, budget_s: float, settings, words_by: Optional[str] = None
                          ) -> None:
    """Each of ``specs``, by the capped engine's statement for it."""
    started = time.monotonic()
    compiler = _build_compiler_for_provider(provider)
    compiler.words_by = words_by
    where = compiler.compile(query.predicate, scope_depth=query.scope.max_depth)
    params: Dict[str, Any] = dict(compiler.params)
    try:
        refuse_trace(compiler)
    except CompileError as exc:
        # Expected, not a failure: the capped statements can't count a trace's matches.
        try:
            await store.save_facets(sid, {"error": _describe(exc), "refused": str(exc)},
                                    settings.session_ttl_seconds)
        except Exception as save_exc:             # noqa: BLE001
            logger.warning("search session %s: facets not stored: %r", sid, save_exc)
        return
    capped, uncapped = _candidate_prefixes(
        provider, query, compiler, where, params,
        _resolve_candidate_cap(query, settings),
    )

    class _Admitted:
        """The provider, with each facet statement admitted like a unit."""
        def __getattr__(self, name):
            return getattr(provider, name)

        async def _ro_query(self, cypher, params=None, *, timeout=None, op=None):
            return await run(cypher, params or {}, timeout or budget_s)

    facets: Any
    try:
        facets = []
        for spec in specs:
            remaining = max(0.5, budget_s - (time.monotonic() - started))
            buckets = await _run_aggregation(
                _Admitted(), capped, params, spec, query=query, timeout_s=remaining,
                uncapped_cypher=uncapped,
            )
            facets.append([b.model_dump(mode="json", by_alias=True) for b in buckets])
    except asyncio.CancelledError:
        raise
    except Exception as exc:                      # noqa: BLE001 — facets never cost the hits
        logger.warning("search session %s: facets failed: %r", sid, exc)
        facets = {"error": _describe(exc)}
    try:
        await store.save_facets(sid, facets, settings.session_ttl_seconds)
    except Exception as exc:                      # noqa: BLE001
        logger.warning("search session %s: facets not stored: %r", sid, exc)


async def _await_facets(store: SessionStore, sid: str, deadline: float):
    """This process's facet task, for as long as the request may wait; or
    the store, in case another process computed them."""
    task = _FACET_TASKS.get(sid)
    if task is not None:
        with contextlib.suppress(asyncio.TimeoutError, asyncio.CancelledError):
            await asyncio.wait_for(asyncio.shield(task),
                                   timeout=max(0.0, deadline - time.monotonic()))
    return await store.load_facets(sid)


async def _facet_models(query: SearchQuery, session: Session, store: SessionStore, facets
                        ) -> Tuple[Optional[List[List[SearchAggregateBucket]]], List[str]]:
    """Every requested facet, in request order — or None until they are all
    ready: the ``ancestor`` facet once the scan has tallied every unit, the
    others once the capped statements have answered. A capped facet that
    failed is empty, and a note says why."""
    specs = list(query.options.aggregations or [])
    capped = [a for a in specs if a.by != "ancestor"]
    notes: List[str] = []
    if capped and facets is None:
        return None, notes
    if isinstance(facets, dict):
        # Why is in the server's log (``_compute_facets``), not on the page —
        # unless it is the query's own limit, said in the user's terms.
        notes.append(facets.get("refused") or "facets could not be computed")
        facets = [[] for _ in capped]
    if len(capped) < len(specs) and session.status != COMPLETE:
        return None, notes
    computed = iter(facets or [])
    models: List[List[SearchAggregateBucket]] = []
    for spec in specs:
        if spec.by == "ancestor":
            models.append([_ancestor_bucket(urn, entry)
                           for urn, entry in await store.top_tallies(session.sid,
                                                                     spec.max_buckets)])
        else:
            models.append([SearchAggregateBucket.model_validate(b) for b in next(computed)])
    return models, notes


def _ancestor_bucket(urn: str, entry: Tally) -> SearchAggregateBucket:
    total, name, label, types = entry
    return SearchAggregateBucket(
        ancestor_urn=urn, ancestor_display_name=name or "", ancestor_entity_type=label or "",
        ancestor_depth_from_scope_root=0, match_count=int(total),
        type_counts={str(et): int(k) for et, k in types.items()},
    )


async def read_ancestor_counts(provider, session_id: str, urns: List[str], *,
                               scope_hash: str) -> Dict[str, Any]:
    """How many matches each of ``urns`` holds, from a search session's
    tally — any container's exact count, however many there are, not only
    the fullest ones the facet lists. ``expired`` when the session is gone
    or was planned for another scope; ``running`` counts are so far."""
    store = store_for(provider)
    session = await store.load(session_id)
    if session is None or session.scope_hash != scope_hash:
        return {"status": "expired", "counts": {}}
    held = await store.read_tallies(session_id, urns)
    none: Tally = [0, "", "", {}]
    return {
        "status": "complete" if session.status == COMPLETE else "running",
        "counts": {urn: {"count": int(total), "typeCounts": dict(types),
                         "displayName": name or "", "entityType": label or ""}
                   for urn in urns
                   for total, name, label, types in [held.get(urn, none)]},
    }


# ---------------------------------------------------------------------------
# The answer
# ---------------------------------------------------------------------------

async def _answer(provider, query: SearchQuery, session: Session, pos: int,
                  context: SearchRunContext, started: float, deadline: float, *,
                  total: Optional[int], cache_hit: bool, progressive: bool,
                  facets, wants_facets: bool) -> SearchResultPage:
    options = query.options
    rows = session.rows[pos:pos + options.page_size]
    remaining = max(_HYDRATE_FLOOR_S, deadline - time.monotonic())
    hits = await _hydrate_hits(provider, query, [_identity_str(r[-1]) for r in rows],
                               timeout_s=remaining)
    path_notes: List[str] = []
    paths_left_out = False
    if hits and options.include_ancestor_path:
        # Where each hit sits finishes the page, whatever the wait spent on
        # the scan. Running late leaves the paths out — the hits and the
        # count are no less complete for it.
        try:
            await asyncio.wait_for(
                _hydrate_ancestors(provider, hits),
                timeout=max(_PATHS_FLOOR_S, deadline - time.monotonic()))
        except asyncio.TimeoutError:
            for hit in hits:
                hit.ancestor_path = []
            paths_left_out = True
            path_notes.append("Where each match sits could not be read in time; "
                              "run the search again to see them grouped.")

    complete = session.status == COMPLETE
    first_page = session.after is None
    if first_page and complete:
        total = session.count
    facet_models, facet_notes = (await _facet_models(query, session, store_for(provider), facets)
                                 if wants_facets else (None, []))
    if wants_facets and facet_models is None:
        complete = False       # the page is not done until its facets are

    cursor = None
    end = pos + len(rows)
    if complete and rows:
        more = end < len(session.rows) or len(session.rows) >= session.k
        if first_page and total is not None:
            more = more and end < total
        if more:
            cursor = encode_cursor({
                "v": 2, "q": session.query_id,
                "sid": session.sid if end < len(session.rows) else None,
                "pos": end, "after": rows[-1], "t": total,
            })

    running = not complete
    stale = bool(context.data_version) and session.data_version != context.data_version
    notes = list(session.notes) + facet_notes + path_notes
    page = SearchResultPage(
        hits=hits,
        aggregates=facet_models if wants_facets else None,
        cursor=cursor,
        truncated=running and not progressive,
        candidate_count=session.count if first_page else (total or len(session.rows)),
        total_count=total if not running else None,
        deadline_exceeded=running and not progressive,
        elapsed_ms=int((time.monotonic() - started) * 1000),
        cache_hit=cache_hit,
        session_id=session.sid,
        status="running" if running else "complete",
        count_status=("exact" if total is not None and not running and not session.left_out
                      else "lowerBound"),
        progress=SearchProgress(scanned=session.scanned, total=max(session.total, session.scanned),
                                matched=session.count),
        data_version=session.data_version,
        stale=stale,
        as_of=datetime.fromtimestamp(session.created, tz=timezone.utc).isoformat() if stale else None,
    )
    if notes:
        # Carried to the service, which builds the response's diagnostics
        # and folds these in (``AdvancedSearchService.search``).
        page.scope_diagnostics = ScopeDiagnostics(effective_max_depth=0, notes=notes)
    page._paths_left_out = paths_left_out
    return page
