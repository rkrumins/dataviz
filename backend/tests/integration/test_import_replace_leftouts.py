"""A replace finds what its file left out from the heads, and deletes it a commit window at a time —
Postgres.

Pins:
- A whole-graph replace into a draft of a graph's own main never walks the graph's live entities: it
  finds what the file left out from the branches' heads, and deletes it in batches of the commit
  window, each with the job's checkpoint — not a page at a time.
- It deletes what the walk deletes, with the same guard verdict, tallies and end state (the walk
  run beside it on a second draft): main unchanged since the draft's base; main changed since
  (entities made, changed and deleted after it); a draft with changes of its own; what edge rows
  and refused rows name kept; an edge a stale delete row kept, taken with its absent end
  (``edgesCascaded``); a delete pass interrupted and resumed; the guard refusing, and overridden.
- The walk still runs where the heads can't say alone what the draft reads: a view's replace, a
  keyed replace, a fork, and a main that moved past the correction's limit since the draft's base.
  Its check of a page of ids sends them as one array: the same statements for any number of ids.
"""
import asyncio
import json
import os
import shutil
import tempfile

import pytest
from sqlalchemy import event, select

from backend.app.services.storage.object_store import LocalFsObjectStore, storage_key
from backend.app.services.versioning import config, db, models
from backend.app.services.versioning.import_export import import_worker, snapshot
from backend.app.services.versioning.import_export.import_worker import ImportWorker, lease_job
from backend.app.services.versioning.import_export.service import ImportExportService
from backend.app.services.versioning.service import GraphVersioningService

pytestmark = [pytest.mark.integration, pytest.mark.skipif(
    not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres to run")]

#: Each page of ids the walk read (``_in_scope``), as ``(kind, size)``.
PAGED: list = []
#: Each page of live entities read whole (``Snapshot.iter_live``), as ``(kind, size)``.
WALKED: list = []
#: How many entities each delete batch committed (``_count_deleted``'s checkpoint), in order.
COMMITS: list = []
#: Set: the replace walks, as it did before it read the heads.
WALK_ONLY = {"on": False}
#: The view's placements, as its scope resolver reads them on the import's draft.
VIEW = {"scope": None}


async def _scope(_ws, _ds, _view_id, _branch_id):
    return VIEW["scope"]


@pytest.fixture(autouse=True)
def _spies(monkeypatch):
    for seen in (PAGED, WALKED, COMMITS):
        seen.clear()
    WALK_ONLY["on"] = False
    in_scope = import_worker._in_scope

    async def paged(snap, kind, keep):
        async for page in in_scope(snap, kind, keep):
            PAGED.append((kind, len(page)))
            yield page
    monkeypatch.setattr(import_worker, "_in_scope", paged)
    iter_live = snapshot.Snapshot.iter_live

    async def walked(self, kind, payload=False, limit=None):
        async for page in iter_live(self, kind, payload, limit):
            WALKED.append((kind, len(page)))
            yield page
    monkeypatch.setattr(snapshot.Snapshot, "iter_live", walked)
    count_deleted = ImportWorker._count_deleted

    def counted(self, job_id, n, cascaded=0):
        checkpoint = count_deleted(self, job_id, n, cascaded)

        async def committing(s):
            await checkpoint(s)
            COMMITS.append(n)
        return committing
    monkeypatch.setattr(ImportWorker, "_count_deleted", counted)
    whole_draft = getattr(ImportWorker, "_whole_draft", None)

    def heads_or_walk(self, snap):
        return not WALK_ONLY["on"] and whole_draft is not None and whole_draft(self, snap)
    monkeypatch.setattr(ImportWorker, "_whole_draft", heads_or_walk, raising=False)


def _urn(key: str, i: int) -> str:
    return f"urn:{key}:{i}"


def _node(key: str, i: int, **extra) -> dict:
    return {"kind": "node", "urn": _urn(key, i), "entityType": "Table", "displayName": f"{key}{i}", **extra}


def _edge(a: str, b: str, **extra) -> dict:
    return {"kind": "edge", "edgeType": "LINEAGE", "sourceUrn": a, "targetUrn": b, **extra}


def _chain(key: str, n: int) -> list:
    """``n`` nodes keyed ``key`` and an edge from each to the next: ``2n - 1`` entities."""
    return [_node(key, i) for i in range(n)] + [_edge(_urn(key, i), _urn(key, i + 1)) for i in range(n - 1)]


#: The graph each parity case starts from: a chain of 12 tables and 6 more (29 entities).
SEED = _chain("v", 12) + [_node("x", i) for i in range(6)]
#: A file that keeps the chain's first 8 tables and their links, 3 of the 6, and makes 2 more: it
#: leaves out 4 of the chain's tables, the 4 links to them and 3 of the 6 (11 entities).
FILE = _chain("v", 8) + [_node("x", i) for i in range(3)] + [_node("n", i) for i in range(2)]


async def _run_job(ie, store, gid, lines, **kw):
    """An import (a replace by urn, unless it says otherwise) run the way the transfer lane runs
    it, so a refusal fails the job: its job and its row."""
    key = storage_key("ws1", gid, "job", f"{os.urandom(3).hex()}.ndjson")
    body = ("\n".join(json.dumps(x) for x in lines) + "\n").encode()

    async def _one():
        yield body
    await store.put_stream(key, _one())
    kw.setdefault("reconcile_mode", "replace")
    kw.setdefault("identifier", "urn")
    job = await ie.create_import_job(workspace_id="ws1", data_source_id=gid, graph_id=gid, actor="u",
                                     import_format="ndjson", source_uri=key, **kw)
    lease = await lease_job(job["job_id"])
    await ie._run_safe(job["job_id"], lease, ie.run_import)
    return job, await ie.get_job(job["job_id"])


async def _upsert(ie, store, gid, lines, branch_id=None) -> dict:
    job, got = await _run_job(ie, store, gid, lines, reconcile_mode="upsert", branch_id=branch_id)
    assert got["status"] == "completed", got
    return job


async def _published(svc, ie, store, gid, lines) -> None:
    job = await _upsert(ie, store, gid, lines)
    await svc.publish(graph_id=gid, branch_id=job["branch_id"], actor="u", message="seed")


async def _graph(svc, ie, store, lines) -> str:
    ds = "ds_" + os.urandom(4).hex()
    gid = (await svc.create_graph(data_source_id=ds, workspace_id="ws1", actor="u"))["graph_id"]
    await _published(svc, ie, store, gid, lines)
    return gid


async def _state(svc, gid, branch_id) -> tuple:
    """A branch's nodes by urn, and its edges by their ends' urns and type."""
    state = await svc.materialize_state(graph_id=gid, branch_id=branch_id)
    urn = {eid: p["urn"] for eid, p in state["nodes"].items()}
    edges = sorted((urn.get(p["sourceEntityId"]), urn.get(p["targetEntityId"]), p["edgeType"])
                   for p in state["edges"].values())
    return sorted(urn.values()), edges


async def _outcome(svc, gid, job, got) -> dict:
    """What a replace did: its status, tallies and guard verdict, and the state its draft holds."""
    summary = got["summary"]
    guard = summary.get("replaceGuard") or {}
    nodes, edges = await _state(svc, gid, job["branch_id"])
    return {"status": got["status"], "failure": (summary.get("failure") or {}).get("code"),
            "tallies": {k: summary.get(k) for k in ("new", "updated", "unchanged", "deleted", "invalid",
                                                    "edgesCascaded")},
            "guard": {k: guard.get(k) for k in ("state", "live", "deletes", "creates")},
            "nodes": nodes, "edges": edges}


async def _twice(svc, ie, store, gid, lines, drafts=(None, None), **kw) -> dict:
    """The replace of ``lines`` from the heads (into ``drafts[0]``, else a new draft) and by the walk
    (``drafts[1]``): the same outcome, the first having walked nothing and committed its deletes a
    window at a time. That outcome."""
    seen = []
    for walk, draft in zip((False, True), drafts):
        for log in (PAGED, WALKED, COMMITS):
            log.clear()
        WALK_ONLY["on"] = walk
        job, got = await _run_job(ie, store, gid, lines, branch_id=draft, **kw)
        seen.append((await _outcome(svc, gid, job, got), list(PAGED), list(WALKED), list(COMMITS)))
    WALK_ONLY["on"] = False
    (heads, paged, walked, commits), (walk, walk_paged, _walked, _commits) = seen
    assert heads == walk, (heads, walk)
    assert (paged, walked) == ([], []), "read from the heads, the replace walks nothing"
    assert walk_paged, "the walk walked"
    window = config.IMPORT_COMMIT_WINDOW
    assert all(0 < n <= window for n in commits), commits
    return heads


def _run(case, monkeypatch):
    monkeypatch.setattr(config, "IMPORT_REPLACE_GUARD_MIN_LIVE", 10)

    async def run():
        await models.create_schema_and_partitions()
        root = tempfile.mkdtemp(prefix="replace-leftouts-")
        try:
            svc = GraphVersioningService()
            ie = ImportExportService(versioning=svc, store=LocalFsObjectStore(root),
                                     replace_scope_resolver=_scope)
            await case(svc, ie, ie.store)
        finally:
            shutil.rmtree(root, ignore_errors=True)
            await db.dispose_engine()
    asyncio.run(run())


async def _behind(gid, branch_id) -> bool:
    """Whether main has moved on since the draft ``branch_id`` branched from it."""
    async with db.graphver_session() as s:
        base = (await s.get(models.BranchORM, branch_id)).base_commit_seq or 0
        return base < (await s.get(models.GraphORM, gid)).main_head_commit_seq


async def _main_id(gid) -> str:
    async with db.graphver_session() as s:
        return (await s.execute(select(models.BranchORM.id).where(
            models.BranchORM.graph_id == gid, models.BranchORM.kind == "main"))).scalar_one()


def test_a_whole_graph_replace_deletes_what_its_file_left_out_a_window_at_a_time(monkeypatch):
    async def case(svc, ie, store):
        gid = await _graph(svc, ie, store, [_node("t", i) for i in range(3000)])
        job, got = await _run_job(ie, store, gid, [_node("t", i) for i in range(0, 3000, 2)])
        assert got["status"] == "completed", got
        assert got["summary"]["deleted"] == 1500, got["summary"]
        assert COMMITS == [1500], "one batch, one commit"
        assert (PAGED, WALKED) == ([], []), "no walk of the graph's live entities"
        nodes, _edges = await _state(svc, gid, job["branch_id"])
        assert nodes == sorted(_urn("t", i) for i in range(0, 3000, 2))
    _run(case, monkeypatch)


def test_it_deletes_what_the_walk_deletes_with_main_where_the_draft_branched(monkeypatch):
    async def case(svc, ie, store):
        gid = await _graph(svc, ie, store, SEED)
        got = await _twice(svc, ie, store, gid, FILE)
        assert (got["status"], got["tallies"]["deleted"], got["tallies"]["new"]) == ("completed", 11, 2), got
        assert got["guard"] == {"state": "passed", "live": 29, "deletes": 11, "creates": 2}, got
        assert got["nodes"] == sorted([_urn("v", i) for i in range(8)] + [_urn("x", i) for i in range(3)]
                                      + [_urn("n", i) for i in range(2)])
    _run(case, monkeypatch)


def test_it_deletes_what_the_walk_deletes_with_main_moved_on_since_the_drafts_base(monkeypatch):
    """Main changes after both drafts branched: two tables made (with a link), one changed, two
    deleted and a link deleted. The drafts still read main as it was. The file leaves out one table
    main deleted and the link: the drafts' to delete. It changes the table main changed and the
    other table main deleted, and makes one of the tables main made (same urn, same id): those the
    drafts hold, counted once each. What main made and the file doesn't name isn't the drafts'."""
    async def case(svc, ie, store):
        gid = await _graph(svc, ie, store, SEED)
        drafts = [await svc.open_draft(graph_id=gid, owner="u") for _ in range(2)]
        gone = {"kind": "node", "entityType": "Table", "_op": "delete"}
        await _published(svc, ie, store, gid, [
            _node("m", 0), _node("m", 1), _edge(_urn("m", 0), _urn("m", 1)),
            _node("v", 2, displayName="changed on main"), {**gone, "urn": _urn("x", 4)},
            {**gone, "urn": _urn("x", 5)}, _edge(_urn("v", 9), _urn("v", 10), _op="delete")])
        assert await _behind(gid, drafts[0])
        lines = ([{**r, "displayName": "changed in the file"} if r.get("urn") == _urn("v", 2) else r
                  for r in FILE] + [_node("x", 5, displayName="kept by the file"), _node("m", 0)])
        got = await _twice(svc, ie, store, gid, lines, drafts=drafts)
        # v8..v11, the links to them (one main deleted since), x3 and x4 (main deleted it since).
        assert (got["status"], got["tallies"]["deleted"]) == ("completed", 10), got
        assert got["guard"] == {"state": "passed", "live": 29, "deletes": 10, "creates": 3}, got
        assert {_urn("m", 0), _urn("x", 5)} <= set(got["nodes"]), got["nodes"]
        assert _urn("m", 1) not in got["nodes"] and _urn("x", 4) not in got["nodes"]
    _run(case, monkeypatch)


def test_it_deletes_what_the_walk_deletes_from_a_draft_with_changes_of_its_own(monkeypatch):
    """Both drafts already made two tables and a link, and deleted a table and a link, before the
    replace: what they made and the file leaves out goes; what they deleted isn't deleted again."""
    async def case(svc, ie, store):
        gid = await _graph(svc, ie, store, SEED)
        drafts = [await svc.open_draft(graph_id=gid, owner="u") for _ in range(2)]
        for draft in drafts:
            await _upsert(ie, store, gid, [
                _node("e", 0), _node("e", 1), _edge(_urn("e", 0), _urn("v", 0)),
                {"kind": "node", "urn": _urn("x", 5), "entityType": "Table", "_op": "delete"},
                _edge(_urn("v", 10), _urn("v", 11), _op="delete")], branch_id=draft)
        got = await _twice(svc, ie, store, gid, FILE, drafts=drafts)
        assert (got["status"], got["tallies"]["deleted"]) == ("completed", 12), got
        assert _urn("e", 0) not in got["nodes"] and _urn("x", 5) not in got["nodes"]
    _run(case, monkeypatch)


def test_it_keeps_what_edge_rows_and_refused_rows_name_as_the_walk_does(monkeypatch):
    """Edge rows name their ends, which a replace keeps though no node row names them; a refused
    edge row (its target found nowhere) keeps the source it names."""
    async def case(svc, ie, store):
        gid = await _graph(svc, ie, store, SEED)
        lines = ([_node("v", i) for i in range(4)] + [_edge(_urn("v", 0), _urn("v", 1)),
                 _edge(_urn("v", 5), _urn("v", 6)), _edge(_urn("x", 0), _urn("nowhere", 0))])
        got = await _twice(svc, ie, store, gid, lines, import_settings={"maxRefusedRows": "-1"})
        assert got["status"] == "completed", got
        assert {_urn("v", 5), _urn("v", 6)} <= set(got["nodes"]), got["nodes"]
        assert got["edges"] == [(_urn("v", 0), _urn("v", 1), "LINEAGE"),
                                (_urn("v", 5), _urn("v", 6), "LINEAGE")], got["edges"]
    _run(case, monkeypatch)


def test_an_edge_a_stale_delete_row_kept_goes_with_its_absent_end_as_in_the_walk(monkeypatch):
    """A delete row for a link changed since it was exported is refused, and keeps the link; the
    file names neither of its ends, so the end the file leaves out takes it with it."""
    async def case(svc, ie, store):
        gid = await _graph(svc, ie, store, SEED)
        main_id = await _main_id(gid)
        state = await svc.materialize_state(graph_id=gid, branch_id=main_id)
        ids = {p["urn"]: eid for eid, p in state["nodes"].items()}
        link = next(eid for eid, p in state["edges"].items()
                    if (p["sourceEntityId"], p["targetEntityId"]) == (ids[_urn("v", 0)], ids[_urn("v", 1)]))
        await _published(svc, ie, store, gid, [_edge(_urn("v", 0), _urn("v", 1), **{"prop.note": "since"})])
        async with db.graphver_session() as s:              # main's first version: the one exported
            exported = (await s.execute(select(models.EdgeVersionORM.content_hash).where(
                models.EdgeVersionORM.graph_id == gid, models.EdgeVersionORM.branch_id == main_id,
                models.EdgeVersionORM.entity_id == link)
                .order_by(models.EdgeVersionORM.commit_seq))).scalars().first()
        stale = _edge(_urn("v", 0), _urn("v", 1), entity_id=link, baseVersion=exported, _op="delete")
        lines = [_node("v", i) for i in range(1, 12)] + [stale] + SEED[13:23] + [_node("x", i) for i in range(6)]
        got = await _twice(svc, ie, store, gid, lines, import_settings={"maxRefusedRows": "-1"})
        assert (got["status"], got["tallies"]["invalid"]) == ("completed", 1), got
        assert (got["tallies"]["deleted"], got["tallies"]["edgesCascaded"]) == (1, 1), got
        assert _urn("v", 0) not in got["nodes"]
    _run(case, monkeypatch)


def test_a_delete_pass_interrupted_and_resumed_deletes_what_the_walk_does(monkeypatch):
    async def case(svc, ie, store):
        gid = await _graph(svc, ie, store, SEED)
        monkeypatch.setattr(config, "IMPORT_COMMIT_WINDOW", 3)
        apply_ops = svc.apply_ops
        deletes = {"n": 0}

        async def failing(**kw):
            if all(op["op"] == "delete" for op in kw["ops"]):
                deletes["n"] += 1
                if deletes["n"] == 2:                    # the second batch of deletes, once a run
                    raise ConnectionError("connection lost mid-batch")
            return await apply_ops(**kw)
        monkeypatch.setattr(svc, "apply_ops", failing)
        runs = []
        for walk in (False, True):
            deletes["n"] = 0
            for log in (PAGED, WALKED, COMMITS):
                log.clear()
            WALK_ONLY["on"] = walk
            job, got = await _run_job(ie, store, gid, FILE)
            runs.append((await _outcome(svc, gid, job, got), list(PAGED), list(COMMITS)))
        WALK_ONLY["on"] = False
        (heads, paged, commits), (walk, _paged, _commits) = runs
        assert heads == walk, (heads, walk)
        assert (heads["status"], heads["tallies"]["deleted"]) == ("completed", 11), heads
        assert paged == [] and sum(commits) == 11 and max(commits) <= 3, (paged, commits)
    _run(case, monkeypatch)


def test_the_guard_refuses_and_is_overridden_as_in_the_walk(monkeypatch):
    async def case(svc, ie, store):
        gid = await _graph(svc, ie, store, SEED)
        monkeypatch.setattr(config, "IMPORT_REPLACE_MIN_MATCH_FRACTION", 0)
        other = _chain("o", 12)
        refused = await _twice(svc, ie, store, gid, other)
        assert (refused["status"], refused["failure"]) == ("failed", "mass_delete_blocked"), refused
        assert refused["guard"] == {"state": "blocked", "live": 29, "deletes": 29, "creates": 23}, refused
        allowed = await _twice(svc, ie, store, gid, other, allow_mass_delete=True)
        assert (allowed["status"], allowed["tallies"]["deleted"]) == ("completed", 29), allowed
        assert allowed["guard"]["state"] == "overridden", allowed
        assert allowed["nodes"] == sorted(_urn("o", i) for i in range(12))
    _run(case, monkeypatch)


def test_the_walk_still_reads_what_the_heads_cant_say_alone(monkeypatch):
    """A view's replace, a keyed replace, a fork's replace and a replace into a draft whose main has
    moved past the correction's limit since it branched walk the draft, as before."""
    async def case(svc, ie, store):
        # A view of the chain's first 8 tables; the file keeps 6 of them.
        gid = await _graph(svc, ie, store, SEED)
        VIEW["scope"] = {"assigned_urns": [_urn("v", i) for i in range(8)], "inherit_urns": [],
                         "containment_types": []}
        _job, got = await _run_job(ie, store, gid, _chain("v", 6), scope_view_id="v1")
        assert (got["status"], got["summary"]["deleted"]) == ("completed", 4), got["summary"]
        assert PAGED, "a view's replace walks"

        # Keyed by a property the graph's tables hold: the file keeps 10 of 12.
        keyed = await _graph(svc, ie, store, [_node("k", i, **{"prop.uid": f"K-{i}"}) for i in range(12)])
        PAGED.clear()
        _job, got = await _run_job(ie, store, keyed, [_node("k", i, **{"prop.uid": f"K-{i}"}) for i in range(10)],
                                   identifier="prop.uid", import_settings={"replaceScope": "keyed"})
        assert (got["status"], got["summary"]["deleted"]) == ("completed", 2), got["summary"]
        assert PAGED, "a keyed replace walks"

        # A fork of the chain: the file keeps its first 8 tables and their links.
        parent = await _graph(svc, ie, store, _chain("f", 12))
        fork = (await svc.fork_graph(parent_graph_id=parent, workspace_id="ws1", actor="u"))["graph_id"]
        PAGED.clear()
        _job, got = await _run_job(ie, store, fork, _chain("f", 8))
        assert (got["status"], got["summary"]["deleted"]) == ("completed", 8), got["summary"]
        assert PAGED, "a fork's replace walks"

        # A draft whose main moved past the correction's limit since it branched.
        far = await _graph(svc, ie, store, SEED)
        draft = await svc.open_draft(graph_id=far, owner="u")
        await _published(svc, ie, store, far, [_node("m", i) for i in range(3)])
        monkeypatch.setattr(snapshot, "_CORRECTION_MAX", 1)
        PAGED.clear()
        job, got = await _run_job(ie, store, far, FILE, branch_id=draft)
        assert (got["status"], got["summary"]["deleted"]) == ("completed", 11), got["summary"]
        assert PAGED, "past the correction's limit, the replace walks"
        nodes, _edges = await _state(svc, far, job["branch_id"])
        assert _urn("m", 0) not in nodes
    _run(case, monkeypatch)


def test_the_walk_checks_a_page_of_ids_in_the_same_statements_for_any_number_of_them(monkeypatch):
    """The walk's check of a page of ids (:meth:`ImportWorker._unmatched`) sends them as one array:
    the same statements for 3 ids or 4, prepared once and planned for the ids each time — not an IN
    list compiled, and prepared, anew for each number of ids."""
    async def case(svc, _ie, _store):
        sent: list = []

        def record(_conn, _cursor, statement, *_rest):
            sent.append(statement)
        worker = ImportWorker(svc, store=None)
        engine = db.get_engine().sync_engine
        event.listen(engine, "before_cursor_execute", record)
        try:
            for n in (3, 4):
                ids = [f"e{i}" for i in range(n)]
                assert await worker._unmatched("vjob_none", ids) == ids
        finally:
            event.remove(engine, "before_cursor_execute", record)
        assert sent and sent[:len(sent) // 2] == sent[len(sent) // 2:], sent
    _run(case, monkeypatch)
