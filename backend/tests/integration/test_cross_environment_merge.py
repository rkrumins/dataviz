"""Every import merges from the last version both sides share, whichever way the file travels —
needs Postgres.

Each exported row carries its entity's earlier versions where it was exported (``priorVersions``:
its newest, its versions at the View's earlier packages, its first), so the target merges from the
newest of them it holds: the source's changes apply, the target's own stay, and a field both
changed is refused, naming it. The workflows:

  - promoting dev → UAT → prod, cycle after cycle (each target keeps its own edits);
  - working on UAT for a long time, then promoting it to prod;
  - starting over: bringing a fix made in UAT back to dev, as a View package, an NDJSON file or a
    workbook, before or after many more changes in UAT;
  - nothing in common (an entity each made on its own, or a CSV, which carries no earlier
    versions): the file's values are set, and the preview counts them (``unshared``).

And :meth:`Snapshot.recent_versions` reads what they come from: newest first, a draft's own above
main's, a past revision's bounded by it, never a deletion, and the first.
"""
import asyncio
import os
import tempfile

import pytest
from sqlalchemy import select

from backend.app.services.storage.object_store import LocalFsObjectStore
from backend.app.services.versioning import db, models
from backend.app.services.versioning.import_export import stream
from backend.app.services.versioning.import_export.service import ImportExportService
from backend.app.services.versioning.import_export.snapshot import open_snapshot
from backend.app.services.versioning.service import GraphVersioningService
from backend.tests.integration.test_view_package_roundtrip import (
    _containment_ontology, _edge_op, _into, _lines, _node_op, _node_with, _uid, _update, _view_package,
)

_E2E = pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres to run")


async def _versions(gid, name):
    """The entity's content hashes in ``gid``, oldest first, with each one's op."""
    async with db.graphver_session() as s:
        return [(h, op) for h, op in (await s.execute(
            select(models.NodeVersionORM.content_hash, models.NodeVersionORM.op)
            .where(models.NodeVersionORM.graph_id == gid, models.NodeVersionORM.entity_id == _uid(name))
            .order_by(models.NodeVersionORM.commit_seq))).all()]


async def _recent_run() -> None:
    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    gid = (await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws", actor="u"))["graph_id"]
    await svc.apply_ops(graph_id=gid, actor="u", message="seed",
                        ops=[_node_op("t1", "Table", n=0), _node_op("t9", "Table")])
    pinned = None
    for i in range(1, 4):
        await svc.apply_ops(graph_id=gid, actor="u", message=f"edit {i}", ops=[
            _update("node", "t1", properties={"n": i})])
        if i == 1:
            pinned = (await svc.get_graph(gid))["main_head_commit_seq"]
    await svc.apply_ops(graph_id=gid, actor="u", message="gone", ops=[
        {"op": "delete", "entity_kind": "node", "entity_id": _uid("t9"), "payload": None}])
    h = [x for x, _op in await _versions(gid, "t1")]
    (h9, _), (tomb, op) = await _versions(gid, "t9")
    assert op == "delete"

    main = await open_snapshot(graph_id=gid)
    got = await main.recent_versions("node", [_uid("t1"), _uid("t9")], 1)
    assert got[_uid("t1")] == ([h[3], h[2]], h[0]), "newest first, limit + 1 of them, and the first"
    assert got[_uid("t9")] == ([h9], h9) and tomb not in got[_uid("t9")][0], "a deletion is no version"

    then = await open_snapshot(graph_id=gid, as_of_seq=pinned)
    assert (await then.recent_versions("node", [_uid("t1")], 5))[_uid("t1")] == ([h[1], h[0]], h[0])

    draft = await svc.open_draft(graph_id=gid, owner="u")
    await svc.apply_ops(graph_id=gid, branch_id=draft, actor="u", ops=[_update("node", "t1", properties={"n": 9})])
    mine = [x for x, _op in await _versions(gid, "t1") if x not in h]
    on_draft = await open_snapshot(graph_id=gid, branch_id=draft)
    assert (await on_draft.recent_versions("node", [_uid("t1")], 2))[_uid("t1")] == (
        [mine[-1], h[3], h[2]], h[0]), "the draft's own above main's"
    await db.dispose_engine()


@_E2E
def test_recent_versions_are_newest_first_with_the_first_never_a_deletion():
    asyncio.run(_recent_run())


# ── The workflows ───────────────────────────────────────────────────────────────

_SCOPE = None


def _scopes():
    from backend.app.services.view_placement import ContainmentTypes
    cont = ContainmentTypes(["CONTAINS"], {"CONTAINS": False})
    scope = {"assigned_urns": [_uid("sch")], "inherit_urns": [_uid("sch")], "containment_types": cont}
    return {n: scope for n in range(1, 10)}


def _seed():
    return [_node_op("sch", "Schema"),
            _node_with("t1", "Table", properties={"owner": "alice", "tier": "gold"}),
            _node_with("t2", "Table", description="d0"),
            _node_with("t3", "Table", description="d0", properties={"tier": "gold"}),
            _edge_op("c_s1", "sch", "t1"), _edge_op("c_s2", "sch", "t2"), _edge_op("c_s3", "sch", "t3")]


async def _env(svc, name):
    g = await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id=f"ws_{name}", actor="bob")
    return g["graph_id"]


async def _promote(svc, ie, gid, source):
    """``source`` into a draft of ``gid``, published: the import job."""
    job, draft = await _into(svc, ie, gid, source)
    await svc.publish(graph_id=gid, branch_id=draft, actor="bob", message="promote")
    return job


async def _nodes(svc, gid, branch=None):
    branch = branch or await svc.main_branch_id(gid)
    return (await svc.materialize_state(graph_id=gid, branch_id=branch))["nodes"]


async def _cycles_run(root: str, monkeypatch) -> None:
    """Dev → UAT → prod, twice, then weeks of work on UAT before the next promotion to prod."""
    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    store = LocalFsObjectStore(root)
    ie = ImportExportService(versioning=svc, store=store, ontology_resolver=_containment_ontology)
    scopes = _scopes()
    dev, uat, prod = (await _env(svc, "dev")), (await _env(svc, "uat")), (await _env(svc, "prod"))
    await svc.apply_ops(graph_id=dev, actor="alice", message="seed", containment_edge_types=["CONTAINS"], ops=_seed())

    # ── Cycle 1 ──────────────────────────────────────────────────────────────────
    _m, d1 = await _view_package(svc, ie, store, root, dev, 1, scopes, monkeypatch)
    await _promote(svc, ie, uat, d1)
    _m, u1 = await _view_package(svc, ie, store, root, uat, 1, scopes, monkeypatch)
    await _promote(svc, ie, prod, u1)

    # ── Cycle 2: each environment edits; dev's and UAT's changes reach prod, prod's own stay ──
    await svc.apply_ops(graph_id=dev, actor="alice", message="dev", ops=[_update("node", "t1", properties={"tier": "silver"})])
    await svc.apply_ops(graph_id=uat, actor="bob", message="uat", ops=[_update("node", "t1", properties={"owner": "bob"})])
    await svc.apply_ops(graph_id=prod, actor="carol", message="prod", ops=[_update("node", "t2", description="prod's")])
    _m, d2 = await _view_package(svc, ie, store, root, dev, 2, scopes, monkeypatch)
    await _promote(svc, ie, uat, d2)
    assert (await _nodes(svc, uat))[_uid("t1")]["properties"] == {"owner": "bob", "tier": "silver"}
    _m, u2 = await _view_package(svc, ie, store, root, uat, 2, scopes, monkeypatch)
    await _promote(svc, ie, prod, u2)
    in_prod = await _nodes(svc, prod)
    assert in_prod[_uid("t1")]["properties"] == {"owner": "bob", "tier": "silver"}, "dev's and UAT's"
    assert in_prod[_uid("t2")]["description"] == "prod's", "prod's own stays"

    # ── Weeks on UAT: 25 edits to t1 since its last package to prod; prod edits t1 too ──
    for i in range(25):
        await svc.apply_ops(graph_id=uat, actor="bob", message=f"uat {i}", ops=[
            _update("node", "t1", description=f"uat {i}")])
    await svc.apply_ops(graph_id=prod, actor="carol", message="prod", ops=[_update("node", "t1", properties={"owner": "carol"})])
    _m, u3 = await _view_package(svc, ie, store, root, uat, 3, scopes, monkeypatch)
    t1 = {r["entity_id"]: r for r in await _lines(store, u3)}[_uid("t1")]
    assert len(t1["priorVersions"]) > stream.PRIOR_VERSIONS, "its newest, its packages' and its first"
    job = await _promote(svc, ie, prod, u3)
    assert job["summary"]["invalid"] == 0, job["summary"]
    t1 = (await _nodes(svc, prod))[_uid("t1")]
    assert t1["description"] == "uat 24" and t1["properties"] == {"owner": "carol", "tier": "silver"}
    await db.dispose_engine()


@_E2E
def test_promotion_cycles_and_long_work_on_uat_keep_each_targets_own_edits(monkeypatch):
    with tempfile.TemporaryDirectory() as root:
        asyncio.run(_cycles_run(root, monkeypatch))


async def _export(ie, svc, gid, fmt):
    graph = await svc.get_graph(gid)
    job = await ie.create_export_job(workspace_id=graph["workspace_id"], data_source_id=graph["data_source_id"],
                                     graph_id=gid, actor="bob", export_format=fmt)
    await ie.run_export(job["job_id"])
    return job["result_uri"]


async def _file_into(svc, ie, gid, source, fmt):
    """A data file into a new draft of ``gid``: the job and the draft's nodes."""
    graph = await svc.get_graph(gid)
    job = await ie.create_import_job(workspace_id=graph["workspace_id"], data_source_id=graph["data_source_id"],
                                     graph_id=gid, actor="alice", import_format=fmt, source_uri=source,
                                     reconcile_mode="upsert")
    await ie.run_import(job["job_id"])
    done = await ie.get_job(job["job_id"])
    assert done["status"] == "completed", done
    return done, await _nodes(svc, gid, job["branch_id"])


async def _preview(svc, ie, store, gid, source, fmt):
    graph = await svc.get_graph(gid)
    blob = b"".join([c async for c in store.open_stream(source)])
    return await ie.validate_import(graph_id=gid, workspace_id=graph["workspace_id"],
                                    data_source_id=graph["data_source_id"], branch_id=None,
                                    data=blob, import_format=fmt)


async def _diverged(svc, ie, store, root, scopes, monkeypatch):
    """Dev and a UAT it promoted to, each changed since: UAT, which has never exported a package,
    fixes t1's owner and t2's description and changes t3 25 times; dev changes t1's tier, t2's
    description and t3's tier. ``solo`` each made on its own: the same id, nothing in common."""
    dev, uat = (await _env(svc, "dev")), (await _env(svc, "uat"))
    await svc.apply_ops(graph_id=dev, actor="alice", message="seed", containment_edge_types=["CONTAINS"],
                        ops=[*_seed(), _node_with("solo", "Table", description="dev's own")])
    _m, d1 = await _view_package(svc, ie, store, root, dev, 1, scopes, monkeypatch)
    await _promote(svc, ie, uat, d1)
    await svc.apply_ops(graph_id=uat, actor="bob", message="own", ops=[_node_with("solo", "Table", description="uat's own")])
    await svc.apply_ops(graph_id=uat, actor="bob", message="fix", ops=[
        _update("node", "t1", properties={"owner": "uat-fix"}), _update("node", "t2", description="uat's")])
    for i in range(25):
        await svc.apply_ops(graph_id=uat, actor="bob", message=f"uat {i}", ops=[
            _update("node", "t3", description=f"uat {i}")])
    await svc.apply_ops(graph_id=dev, actor="alice", message="dev", ops=[
        _update("node", "t1", properties={"tier": "silver"}), _update("node", "t2", description="dev's"),
        _update("node", "t3", properties={"tier": "platinum"})])
    return dev, uat


def _merged(nodes):
    assert nodes[_uid("t1")]["properties"] == {"owner": "uat-fix", "tier": "silver"}, "UAT's fix, dev's tier"
    assert nodes[_uid("t2")]["description"] == "dev's", "both changed it: dev's kept, refused"
    assert nodes[_uid("t3")]["description"] == "uat 24", "after 25 changes in UAT: from its first"
    assert nodes[_uid("t3")]["properties"] == {"tier": "platinum"}


async def _back_run(root: str, monkeypatch) -> None:
    """Starting over: UAT's fix brought back to dev, which changed the same entities since — as a
    View package, an NDJSON file, a workbook and a CSV, each into a dev and UAT of its own (an
    import's lookup finds a version in any draft, so a second import would find the first's)."""
    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    store = LocalFsObjectStore(root)
    ie = ImportExportService(versioning=svc, store=store, ontology_resolver=_containment_ontology)
    scopes = _scopes()

    # As a View package (UAT's first: no earlier package to remember).
    dev, uat = await _diverged(svc, ie, store, root, scopes, monkeypatch)
    _m, u1 = await _view_package(svc, ie, store, root, uat, 1, scopes, monkeypatch)
    job, draft = await _into(svc, ie, dev, u1)
    assert job["summary"]["invalid"] == 1, job["summary"]
    _merged(await _nodes(svc, dev, draft))

    # As data files: NDJSON and a workbook, the preview first.
    for fmt in ("ndjson", "xlsx"):
        dev, uat = await _diverged(svc, ie, store, root, scopes, monkeypatch)
        source = await _export(ie, svc, uat, fmt)
        preview = await _preview(svc, ie, store, dev, source, fmt)
        refused = [r for r in preview["rows"] if r["op"] == "invalid"]
        assert [r["reasons"][0] for r in refused] == [
            "changed both here and where this file was made, since the last version they shared: "
            "description — change it here, or there and export again"], (fmt, refused)
        assert preview["unshared"] == 1, (fmt, "solo: nothing in common, set as the file has it")
        job, nodes = await _file_into(svc, ie, dev, source, fmt)
        assert job["summary"]["invalid"] == 1, (fmt, job["summary"])
        _merged(nodes)
        assert nodes[_uid("solo")]["description"] == "uat's own"

    # A CSV carries no earlier versions: its rows set what they carry, and the preview says so.
    dev, uat = await _diverged(svc, ie, store, root, scopes, monkeypatch)
    source = await _export(ie, svc, uat, "csv")
    assert b"priorVersions" not in b"".join([c async for c in store.open_stream(source)])
    preview = await _preview(svc, ie, store, dev, source, "csv")
    assert preview["unshared"] == 4, preview["unshared"]   # t1, t2, t3 and solo: t2's clash unseen
    assert preview["summary"]["invalid"] == 0
    await db.dispose_engine()


@_E2E
def test_starting_over_brings_uats_fix_back_to_dev_keeping_devs_changes(monkeypatch):
    with tempfile.TemporaryDirectory() as root:
        asyncio.run(_back_run(root, monkeypatch))


async def _same_env_run(root: str) -> None:
    """Working in one environment: a workbook exported, edited by someone meanwhile, imported back,
    merges from the version it was exported at, as before; its hidden column comes and goes."""
    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    store = LocalFsObjectStore(root)
    ie = ImportExportService(versioning=svc, store=store, ontology_resolver=_containment_ontology)
    gid = await _env(svc, "one")
    await svc.apply_ops(graph_id=gid, actor="u", message="seed", containment_edge_types=["CONTAINS"], ops=_seed())
    await svc.apply_ops(graph_id=gid, actor="u", message="edit", ops=[_update("node", "t1", properties={"tier": "silver"})])
    source = await _export(ie, svc, gid, "xlsx")
    await svc.apply_ops(graph_id=gid, actor="v", message="meanwhile", ops=[_update("node", "t1", properties={"owner": "dana"})])
    preview = await _preview(svc, ie, store, gid, source, "xlsx")
    assert preview["unshared"] == 0 and preview["summary"]["invalid"] == 0
    assert preview["unknownColumns"] == []
    job, nodes = await _file_into(svc, ie, gid, source, "xlsx")
    assert job["summary"]["updated"] == 0, "nothing changed in the file: dana's owner stays"
    assert nodes[_uid("t1")]["properties"] == {"owner": "dana", "tier": "silver"}
    await db.dispose_engine()


@_E2E
def test_working_in_one_environment_merges_as_before():
    with tempfile.TemporaryDirectory() as root:
        asyncio.run(_same_env_run(root))
