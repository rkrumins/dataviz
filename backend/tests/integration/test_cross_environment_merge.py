"""Every import merges from the last version both sides share, whichever way the file travels —
needs Postgres.

Each exported row carries the earlier versions of its entity another environment can hold
(``priorVersions``: what arrived with an import where it was exported, and its versions at the
View's earlier packages), so the target merges from the newest of them it holds: the source's
changes apply, the target's own stay, and a field both changed is refused, naming it. The
workflows:

  - promoting dev → UAT → prod, cycle after cycle (each target keeps its own edits);
  - working on UAT for a long time, then promoting it to prod;
  - starting over: bringing a fix made in UAT back to dev, as a View package, an NDJSON file or a
    workbook, before or after many more changes in UAT;
  - nothing in common (an entity each made on its own, a CSV, which carries no earlier versions,
    or a data file promoted again, which remembers no earlier sending): the file's values are set,
    and the preview counts them (``unshared``).

And :meth:`Snapshot.import_points` / :meth:`Snapshot.arrived_versions` read what arrived: the
versions published imports made, never an edit made here or an import not yet published, bounded
by the revision read; nothing at all where nothing was imported.
"""
import asyncio
import os
import tempfile

import pytest

from backend.app.services.storage.object_store import LocalFsObjectStore
from backend.app.services.versioning import db, models
from backend.app.services.versioning.import_export.service import ImportExportService
from backend.app.services.versioning.import_export.snapshot import open_snapshot
from backend.app.services.versioning.service import GraphVersioningService
from backend.tests.integration.test_view_package_roundtrip import (
    _containment_ontology, _edge_op, _into, _lines, _node_op, _node_with, _uid, _update, _view_package,
)

_E2E = pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres to run")


async def _publish_file(svc, ie, store, root, gid, nodes):
    """An NDJSON of ``nodes``, made in an environment of its own, imported into ``gid`` and
    published: the import's draft and the commit that published it."""
    src = await _env(svc, "src")
    await svc.apply_ops(graph_id=src, actor="u", message="made there", ops=nodes)
    source = await _export(ie, svc, src, "ndjson")
    job, _nodes_ = await _file_into(svc, ie, gid, source, "ndjson")
    await svc.publish(graph_id=gid, branch_id=job["branch_id"], actor="alice", message="publish")
    return job["branch_id"], (await svc.get_graph(gid))["main_head_commit_seq"]


async def _head(svc, gid, name):
    return (await (await open_snapshot(graph_id=gid)).lookup_live("node", [_uid(name)]))[_uid(name)].content_hash


async def _arrivals_run(root: str) -> None:
    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    store = LocalFsObjectStore(root)
    ie = ImportExportService(versioning=svc, store=store, ontology_resolver=_containment_ontology)
    gid = await _env(svc, "here")
    await svc.apply_ops(graph_id=gid, actor="u", message="seed",
                        ops=[_node_op("t1", "Table", n=0), _node_op("t2", "Table", n=0)])
    main = await open_snapshot(graph_id=gid)
    assert await main.import_points(20) == {}, "nothing imported: nothing to read"
    before = (await svc.get_graph(gid))["main_head_commit_seq"]

    _draft, seq = await _publish_file(svc, ie, store, root, gid,
                                      [_node_op("t1", "Table", n=7), _node_op("t5", "Table", n=7)])
    came = {n: await _head(svc, gid, n) for n in ("t1", "t5")}
    await svc.apply_ops(graph_id=gid, actor="u", message="edit here", ops=[
        _update("node", "t1", properties={"n": 8}), _update("node", "t2", properties={"n": 8})])
    pending = await svc.open_draft(graph_id=gid, owner="u")       # an import's draft, never published
    await svc.apply_ops(graph_id=gid, branch_id=pending, actor="u", ops=[_update("node", "t1", properties={"n": 9})])

    main = await open_snapshot(graph_id=gid)
    points = await main.import_points(20)
    assert list(points.values()) == [[seq]], points
    got = await main.arrived_versions("node", [_uid("t1"), _uid("t2"), _uid("t5")], points)
    assert got == {_uid("t1"): [came["t1"]], _uid("t5"): [came["t5"]]}, "what arrived, not what was made here"
    then = await open_snapshot(graph_id=gid, as_of_seq=before)
    assert await then.import_points(20) == {}, "bounded by the revision read"
    await db.dispose_engine()


@_E2E
def test_what_arrived_is_the_versions_published_imports_made():
    with tempfile.TemporaryDirectory() as root:
        asyncio.run(_arrivals_run(root))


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
    sent = [{r["entity_id"]: r for r in await _lines(store, u)}[_uid("t1")]["baseVersion"] for u in (u2, u1)]
    assert t1["priorVersions"] == sent, "what arrived and what its packages sent, never its 25 own edits"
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
    """A data file into a new draft of ``gid``: the job (with its draft, ``branch_id``) and the
    draft's nodes."""
    graph = await svc.get_graph(gid)
    job = await ie.create_import_job(workspace_id=graph["workspace_id"], data_source_id=graph["data_source_id"],
                                     graph_id=gid, actor="alice", import_format=fmt, source_uri=source,
                                     reconcile_mode="upsert")
    await ie.run_import(job["job_id"])
    done = await ie.get_job(job["job_id"])
    assert done["status"] == "completed", done
    return {**done, "branch_id": job["branch_id"]}, await _nodes(svc, gid, job["branch_id"])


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
    assert nodes[_uid("t3")]["description"] == "uat 24", "after 25 changes in UAT: from what arrived"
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


async def _again_run(root: str) -> None:
    """A data file promoted again remembers no earlier sending: dev's NDJSON into UAT a second time,
    where UAT changed since what dev changed, is counted (``unshared``) and set as the file has it.
    (A View package merges there: what its earlier packages sent travels with it.)"""
    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    store = LocalFsObjectStore(root)
    ie = ImportExportService(versioning=svc, store=store, ontology_resolver=_containment_ontology)
    dev, uat = (await _env(svc, "dev")), (await _env(svc, "uat"))
    await svc.apply_ops(graph_id=dev, actor="alice", message="seed", containment_edge_types=["CONTAINS"], ops=_seed())
    job, _nodes_ = await _file_into(svc, ie, uat, await _export(ie, svc, dev, "ndjson"), "ndjson")
    await svc.publish(graph_id=uat, branch_id=job["branch_id"], actor="alice", message="promote")
    await svc.apply_ops(graph_id=dev, actor="alice", message="dev", ops=[_update("node", "t1", properties={"tier": "silver"})])
    await svc.apply_ops(graph_id=uat, actor="bob", message="uat", ops=[_update("node", "t1", properties={"owner": "bob"})])
    preview = await _preview(svc, ie, store, uat, await _export(ie, svc, dev, "ndjson"), "ndjson")
    assert preview["unshared"] == 1 and preview["summary"]["invalid"] == 0, preview["unshared"]
    await db.dispose_engine()


@_E2E
def test_a_data_file_promoted_again_is_counted_where_it_cant_merge():
    with tempfile.TemporaryDirectory() as root:
        asyncio.run(_again_run(root))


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
