"""A view's data travels in a package and lands in a draft — needs Postgres.

The export job writes the package once, to its own key, reading nothing back from the store: the
views' file, then the data streamed into it, and a manifest that says what the data holds. Uploaded
in parts somewhere else, a ``package_inspect`` job checks it; then an import job brings its data into
a draft of the target (main untouched), reading the upload in place — nothing copied — and another
target takes the same upload too. A sweep while an import is queued keeps the upload. Identity
lookups on the draft see the entities it brought, so a view checked against the draft finds them.
Older packages still import: one whose manifest never said what its data holds by type (counted
on inspection), and one in format 2, whose lines carry each payload whole (lossless).
"""
import asyncio
import contextlib
import json
import os
import tempfile
import time
import zipfile

import pytest

from backend.app.providers.draft_overlay_provider import DraftOverlayProvider
from backend.app.providers.versioned_branch_provider import VersionedBranchProvider
from backend.app.services.storage.object_store import LocalFsObjectStore
from backend.app.services.versioning import db, models
from backend.app.services.versioning.import_export import stream, uploads
from backend.app.services.versioning.import_export.resolve import pointer_id
from backend.app.services.versioning.import_export.service import ImportExportService
from backend.app.services.versioning.import_export.snapshot import open_snapshot
from backend.app.services.versioning.service import GraphVersioningService
from backend.app.services.view_transfer import package
from backend.app.services.view_transfer.package import DATA_PART, read_package, write_package
from backend.tests.test_view_transfer_package import BUNDLE


def _n(eid, etype="Table", **props):
    return {"op": "create", "entity_kind": "node", "entity_id": eid,
            "payload": {"urn": f"urn:{eid}", "entityType": etype, "displayName": eid, "properties": props}}


def _e(eid, s, t, etype="PRODUCES"):
    return {"op": "create", "entity_kind": "edge", "entity_id": eid,
            "payload": {"edgeType": etype, "sourceEntityId": s, "targetEntityId": t}}


class _Counted(LocalFsObjectStore):
    def __init__(self, root):
        super().__init__(root)
        self.puts, self.reads = [], 0

    async def put_stream(self, key, chunks):
        self.puts.append(key)
        return await super().put_stream(key, chunks)

    def open_stream(self, key, **kw):
        self.reads += 1
        return super().open_stream(key, **kw)


async def _bytes(chunks):
    return b"".join([c async for c in chunks])


async def _upload(store, ie, raw: bytes) -> str:
    """``raw`` uploaded in parts and checked by its inspect job; the upload's record key."""
    record = await uploads.create_package(store, owner="bob", file_name="p.zip", size=len(raw))
    for n in range(record["parts"]):
        start = n * record["partBytes"]

        async def part(data=raw[start:start + uploads.part_size(record, n)]):
            yield data
        await uploads.put_part(store, record, n, part())
    job_id, created = await ie.create_inspect_job(upload_id=record["uploadId"], source_uri=uploads.record_key(record))
    assert created
    await ie.run_inspect(job_id)
    assert (await ie.get_job(job_id))["status"] == "completed"
    record = await uploads.read_record(store, uploads.record_key(record))
    assert record["archive"]["member"] == DATA_PART, record
    return uploads.record_key(record)


async def _import(svc, ie, source, owner="bob"):
    """The upload's data into a new draft of a fresh graph, by an import job; the draft's state."""
    ds = "ds_" + os.urandom(4).hex()
    g = await svc.create_graph(data_source_id=ds, workspace_id="ws_uat", actor=owner)
    draft = await svc.open_draft(graph_id=g["graph_id"], owner=owner, name="Import")
    job = await ie.create_import_job(workspace_id="ws_uat", data_source_id=ds,
                                     graph_id=g["graph_id"], actor=owner, import_format="ndjson",
                                     source_uri=source, branch_id=draft, reconcile_mode="upsert")
    await ie.run_import(job["job_id"])
    assert (await ie.get_job(job["job_id"]))["status"] == "completed"
    return g, draft, await svc.materialize_state(graph_id=g["graph_id"], branch_id=draft)


async def _run(root: str, monkeypatch) -> None:
    await models.create_schema_and_partitions()
    monkeypatch.setattr(uploads, "PART_BYTES", 4096)
    svc = GraphVersioningService()
    store = _Counted(root)
    ie = ImportExportService(versioning=svc, store=store)

    dev_ds = "ds_" + os.urandom(4).hex()
    dev = await svc.create_graph(data_source_id=dev_ds, workspace_id="ws_dev", actor="alice")
    ops = ([_n(f"t{i:03d}", owner=f"team{i % 3}", schema={"cols": [i, i + 1]}) for i in range(120)]
           + [_n("revenue", "Metric")] + [_e(f"e{i:03d}", f"t{i:03d}", "revenue") for i in range(120)])
    await svc.apply_ops(graph_id=dev["graph_id"], actor="alice", message="seed", ops=ops)

    # ── Export: one write, to the attempt's own key, nothing read back ──────────
    async def bundle_of(_session, options, _ws, _ds):
        assert options["views"] == [{"viewId": "view_1", "version": 3}]
        return json.loads(BUNDLE), None

    monkeypatch.setattr(package, "build_bundle", bundle_of)
    created = await ie.create_export_job(
        workspace_id="ws_dev", data_source_id=dev_ds, graph_id=dev["graph_id"], actor="alice",
        as_of_seq=(await svc.get_graph(dev["graph_id"]))["main_head_commit_seq"],
        package={"fileName": "finance.v3.view-package.zip", "scope": "source", "dataVersion": "published",
                 "views": [{"viewId": "view_1", "version": 3}], "actor": "alice"},
        with_path={"CONTAINS": False})
    await svc.apply_ops(graph_id=dev["graph_id"], actor="alice", message="after the ask", ops=[_n("late")])
    store.puts.clear()
    summary = await ie.run_export(created["job_id"])
    job = await ie.get_job(created["job_id"])
    assert job["status"] == "completed" and job["resultUri"].endswith("/view-package.zip")
    assert store.puts == [job["resultUri"]] and store.reads == 0, "written once, never read back"
    assert job["fileName"] == "finance.v3.view-package.zip" and summary["package"]["bytes"] == summary["bytes"]
    assert job["package"]["views"] == [{"viewId": "view_1", "version": 3}] and "actor" not in job["package"]

    path = os.path.join(root, job["resultUri"])
    parsed = read_package(path)
    assert parsed.verified and json.loads(parsed.bundle) == json.loads(BUNDLE)
    assert parsed.manifest["formatVersion"] == 1
    assert parsed.manifest["data"] == {"version": "published", "nodes": 121, "edges": 120, "typeStats": {
        "nodeCount": 121, "edgeCount": 120, "entityTypeCounts": {"Table": 120, "Metric": 1},
        "edgeTypeCounts": {"PRODUCES": 120}}}, "pinned to the commit it was asked at: 'late' isn't in it"
    with zipfile.ZipFile(path) as z:
        first = json.loads(z.read(DATA_PART).splitlines()[0])
    assert (first["parentUrn"], first["path"], first["pathUrns"]) == (None, [], []), \
        "each entity says where it sits: here, nothing contains anything"

    # ── Import: uploaded in parts, checked, then read in place into two targets ──
    with open(path, "rb") as f:
        raw = f.read()
    source = await _upload(store, ie, raw)
    before = sorted(os.listdir(os.path.join(root, source.rsplit("/", 1)[0])))
    assert {"inspect.json", "view-bundle.json", "upload.json"} <= set(before)

    uat_ds = "ds_" + os.urandom(4).hex()
    uat_gid = (await svc.create_graph(data_source_id=uat_ds, workspace_id="ws_uat", actor="bob"))["graph_id"]
    await svc.apply_ops(graph_id=uat_gid, actor="bob", message="seed", ops=[_n("t000")])
    draft = await svc.open_draft(graph_id=uat_gid, owner="bob", name="Import: Finance")
    queued = await ie.create_import_job(workspace_id="ws_uat", data_source_id=uat_ds,
                                        graph_id=uat_gid, actor="bob", import_format="ndjson",
                                        source_uri=source, branch_id=draft, reconcile_mode="upsert")
    await ie.start_import(queued["job_id"])

    # A sweep while the import is queued keeps its upload, however old.
    upload_dir = os.path.join(root, source.rsplit("/", 1)[0])
    past = time.time() - 3 * 86_400
    for name in os.listdir(upload_dir):
        os.utime(os.path.join(upload_dir, name), (past, past))
    pins = await uploads.jobs_input_prefixes()
    assert source.rsplit("/", 1)[0] in pins
    await store.sweep(older_than_hours=24, keep_prefixes=pins)
    await package.prune_uploads(store, keep_prefixes=pins)
    assert sorted(os.listdir(upload_dir)) == before

    await ie.run_import(queued["job_id"])
    assert (await ie.get_job(queued["job_id"]))["status"] == "completed"
    assert sorted(os.listdir(upload_dir)) == before, "read in place: nothing copied, nothing deleted"
    assert not [k for k in store.puts if k.endswith(("source.ndjson", "graph.ndjson"))]

    main_id = await svc.main_branch_id(uat_gid)
    in_draft = await svc.materialize_state(graph_id=uat_gid, branch_id=draft)
    on_main = await svc.materialize_state(graph_id=uat_gid, branch_id=main_id)
    assert len(in_draft["nodes"]) == 121 and len(in_draft["edges"]) == 120
    assert not any({"parentUrn", "path", "pathUrns"} & set(p.get("properties") or {})
                   for p in in_draft["nodes"].values()), "where it sat is never imported"
    assert sorted(p.get("urn") for p in on_main["nodes"].values()) == ["urn:t000"], \
        "nothing lands on main until the draft is published"

    _g, _d, again = await _import(svc, ie, source)
    assert len(again["nodes"]) == 121 and len(again["edges"]) == 120, "another target, the same upload"

    # ── A view checked against the draft finds what the package brought ─────────
    # A node the package made keeps the urn it was imported with, under an id derived from it, so a
    # view naming that urn finds it as it stands. (Reconcile remaps a urn the target doesn't hold
    # onto its derived id, for nodes made when an import kept only the id —
    # test_view_transfer_import covers that.)
    revenue = pointer_id(await svc.identity_scope(uat_gid), "urn:revenue")
    assert in_draft["nodes"][revenue]["urn"] == "urn:revenue", "its id is derived from its urn"
    base = VersionedBranchProvider(svc, graph_id=uat_gid, branch_id=main_id, actor="bob")
    overlay = DraftOverlayProvider(base, svc=svc, graph_id=uat_gid, branch_id=draft, actor="bob")
    found = await overlay.resolve_identities(["urn:t000", "urn:revenue", "urn:missing"])
    assert found["urn:revenue"] is not None and found["urn:revenue"]["type"] == "Metric"
    assert found["urn:t000"] is not None and found["urn:missing"] is None

    # ── Older packages: no typeStats (format 1), and format 2's native lines ─────
    async def written(data: bytes, version: int) -> bytes:
        async def chunks():
            yield data

        def manifest_of(parts):
            return {"format": "view-package", "formatVersion": version, "scope": "source", "parts": parts}
        return await _bytes(write_package(BUNDLE, chunks(), manifest_of))

    with zipfile.ZipFile(path) as z:
        v1_data = z.read(DATA_PART)
    v1 = await _upload(store, ie, await written(v1_data, 1))
    inspection = json.loads(await _bytes(store.open_stream(uploads.upload_key(
        {"uploadId": v1.split("/")[1]}, package.INSPECTION))))
    assert inspection["package"]["data"]["typeStats"]["entityTypeCounts"] == {"Table": 120, "Metric": 1}, \
        "counted on inspection when the manifest didn't say"

    snap = await open_snapshot(graph_id=dev["graph_id"])
    native = await _bytes(stream.native_pages(snap, stream.Selection.of()))
    _g, _d, v2_state = await _import(svc, ie, await _upload(store, ie, await written(native, 2)))
    dev_state = await svc.materialize_state(graph_id=dev["graph_id"], branch_id=dev["main_branch_id"])
    # Named anew in the other graph (its urns are pointers there): matched by name.
    by_name = lambda state: {p["displayName"]: p for p in state["nodes"].values()}  # noqa: E731
    assert {n: p.get("properties") or {} for n, p in by_name(v2_state).items()} == \
        {n: p.get("properties") or {} for n, p in by_name(dev_state).items()}, "format 2 carries each payload whole"
    assert len(v2_state["edges"]) == 120

    await db.dispose_engine()


@pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres to run")
def test_a_package_carries_the_data_into_a_draft(monkeypatch):
    with tempfile.TemporaryDirectory() as root:
        asyncio.run(_run(root, monkeypatch))


# ── Promotion: dev → UAT → prod, every id kept ──────────────────────────────

async def _package_of(svc, ie, store, root, gid, monkeypatch) -> str:
    """The graph's main exported as a View + data package, uploaded and checked: its record key."""
    async def bundle_of(_session, _options, _ws, _ds):
        return json.loads(BUNDLE), None
    monkeypatch.setattr(package, "build_bundle", bundle_of)
    graph = await svc.get_graph(gid)
    created = await ie.create_export_job(
        workspace_id=graph["workspace_id"], data_source_id=graph["data_source_id"], graph_id=gid,
        actor="alice", as_of_seq=graph["main_head_commit_seq"],
        package={"fileName": "finance.view-package.zip", "scope": "source", "dataVersion": "published",
                 "views": [{"viewId": "view_1", "version": 3}], "actor": "alice"})
    await ie.run_export(created["job_id"])
    job = await ie.get_job(created["job_id"])
    assert job["status"] == "completed", job
    with open(os.path.join(root, job["resultUri"]), "rb") as f:
        return await _upload(store, ie, f.read())


async def _promotion_run(root: str, monkeypatch) -> None:
    """Entities made in dev (by the canvas: a urn:uuid id) keep their ids — nodes AND edges — when a
    package takes them to UAT and, from UAT once published, on to prod; and importing the package
    into prod a second time makes nothing twice."""
    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    store = LocalFsObjectStore(root)
    ie = ImportExportService(versioning=svc, store=store)

    def node_id(i):
        return f"urn:uuid:0192f5a4-0000-7000-8000-{i:012d}"

    def edge_id(i):
        return f"urn:uuid:0192f5a4-0000-7000-9000-{i:012d}"
    dev = await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws_dev",
                                 actor="alice")
    await svc.apply_ops(graph_id=dev["graph_id"], actor="alice", message="seed", ops=(
        [{"op": "create", "entity_kind": "node", "entity_id": node_id(i),
          "payload": {"urn": node_id(i), "entityType": "Table", "displayName": f"t{i}"}} for i in range(6)]
        + [_e(edge_id(i), node_id(i), node_id(i + 1)) for i in range(5)]))

    def ids(state):
        return sorted(state["nodes"]), sorted(state["edges"])
    expected = ([node_id(i) for i in range(6)], [edge_id(i) for i in range(5)])
    assert ids(await svc.materialize_state(graph_id=dev["graph_id"], branch_id=dev["main_branch_id"])) \
        == expected

    uat, uat_draft, in_uat = await _import(svc, ie, await _package_of(svc, ie, store, root, dev["graph_id"],
                                                                      monkeypatch))
    assert ids(in_uat) == expected, "dev's ids, nodes and edges alike"
    await svc.publish(graph_id=uat["graph_id"], branch_id=uat_draft, actor="bob", message="promote")

    from_uat = await _package_of(svc, ie, store, root, uat["graph_id"], monkeypatch)
    prod, prod_draft, in_prod = await _import(svc, ie, from_uat)
    assert ids(in_prod) == expected, "and prod's, from UAT"

    prod_ds = (await svc.get_graph(prod["graph_id"]))["data_source_id"]
    job = await ie.create_import_job(workspace_id="ws_uat", data_source_id=prod_ds,
                                     graph_id=prod["graph_id"], actor="bob", import_format="ndjson",
                                     source_uri=from_uat, branch_id=prod_draft, reconcile_mode="upsert")
    await ie.run_import(job["job_id"])
    assert (await ie.get_job(job["job_id"]))["status"] == "completed"
    again = await svc.materialize_state(graph_id=prod["graph_id"], branch_id=prod_draft)
    assert ids(again) == expected, "imported again: matched, nothing made twice"
    await db.dispose_engine()


@pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres to run")
def test_a_promotion_keeps_every_node_and_edge_id(monkeypatch):
    with tempfile.TemporaryDirectory() as root:
        asyncio.run(_promotion_run(root, monkeypatch))


# ── A new data source from the package, its views imported live ─────────────

async def _new_source_run(root: str, monkeypatch) -> None:
    """A two-view package becomes a NEW data source (the seed job, projected into its own key on a
    real FalkorDB), and then each of its views is imported live into it: every entity each view
    places is found there, and no draft was opened for any of it."""
    from types import SimpleNamespace

    from falkordb.asyncio import FalkorDB
    from redis.asyncio import ConnectionPool
    from sqlalchemy import func, select

    from backend.app.db.engine import PoolRole, close_db, get_session_factory
    from backend.app.db.models import ProviderORM, ViewORM, WorkspaceORM
    from backend.app.services import managed_sources
    from backend.app.services.versioning.bootstrap_worker import (
        BootstrapRunner, bootstrap_status, create_bootstrap_job)
    from backend.app.services.versioning.job_lease import Lease
    from backend.app.services.versioning.models import BranchORM, JobORM
    from backend.app.services.versioning.projection import FalkorProjector
    from backend.app.services.view_transfer import importing
    from backend.app.services.view_transfer.bundle import assemble_bundle, parse_bundle
    from backend.app.services.view_transfer.canonical import content_hash, portable_definition

    await close_db()                            # an earlier test's loop may hold its pool
    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    store = LocalFsObjectStore(root)
    ie = ImportExportService(versioning=svc, store=store)
    dev = await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws_dev",
                                 actor="alice")
    await svc.apply_ops(graph_id=dev["graph_id"], actor="alice", message="seed", ops=(
        [_n(f"t{i:03d}") for i in range(60)] + [_e(f"e{i:03d}", f"t{i:03d}", f"t{i + 1:03d}")
                                                for i in range(59)]))
    urns = [f"urn:t{i:03d}" for i in range(60)]

    def view(pid, placed):
        definition = portable_definition({"layout": {"type": "reference", "referenceLayout": {
            "layers": [{"id": "l1", "name": "Tables", "entityTypes": ["Table"], "order": 0}],
            "assignments": {u: {"layerId": "l1", "inheritsChildren": True} for u in placed}}}},
            "graph")
        return {"source": "s1", "portableId": pid, "version": 1, "metadata": {"name": pid},
                "definitionHash": content_hash(definition), "definition": definition}
    bundle = json.dumps(assemble_bundle(
        views=[view("pv_sources", urns[:30]), view("pv_marts", urns[30:])],
        sources={"s1": {"ontology": {}}}, exported_by=None, product=None,
        environment="dev")).encode()
    native = await _bytes(stream.native_pages(await open_snapshot(graph_id=dev["graph_id"]),
                                              stream.Selection.of()))

    async def chunks():
        yield native

    def manifest_of(parts):
        return {"format": "view-package", "formatVersion": 2, "scope": "source", "parts": parts,
                "data": {"version": "published", "nodes": 60, "edges": 59}}
    source = await _upload(store, ie, await _bytes(write_package(bundle, chunks(), manifest_of)))
    record = await uploads.read_record(store, source)

    # The new source, as the new-source route provisions it; then its seed.
    key = "gvt_rt_" + os.urandom(4).hex()
    sessions = get_session_factory(PoolRole.WEB)
    async with sessions() as s:
        ws, prov = WorkspaceORM(name="UAT"), ProviderORM(name="falkor-rt", provider_type="falkordb",
                                                         host="localhost", port=6379)
        s.add_all([ws, prov])
        await s.flush()
        ws_id = ws.id
        ds_id, _name = await managed_sources.create_managed_data_source(
            s, ws_id, provider_id=prov.id, ontology_id=None, label="Finance copy", actor="bob",
            graph_name=key, origin={"kind": "viewPackage", "uploadId": record["uploadId"]})
    res = await create_bootstrap_job(
        data_source_id=ds_id, workspace_id=ws_id, actor="bob", falkor_graph_name=key,
        falkor_provider=None, origin="package", payload_uri=source, upload_id=record["uploadId"],
        ontology_enforcement="permissive",
        package={"integrity": "verified", "scope": "source", "manifest": {"nodes": 60, "edges": 59}})
    pool = ConnectionPool(host=os.getenv("FALKORDB_HOST", "localhost"),
                          port=int(os.getenv("FALKORDB_PORT", "6379")), max_connections=4)
    handle = FalkorDB(connection_pool=pool)
    factory = lambda name, _p=None: handle.select_graph(name)  # noqa: E731
    try:
        async with db.graphver_session() as s:
            job = await s.get(JobORM, res["job_id"])
            job.retry_count += 1
            job.status = "running"
            lease = Lease(job_id=job.id, job_type=job.job_type, epoch=job.retry_count,
                          workspace_id=job.workspace_id, graph_id=job.graph_id)
        runner = BootstrapRunner(factory, projector=FalkorProjector(factory), store=store)
        assert (await runner.run_job(lease))["status"] == "completed", \
            await bootstrap_status(data_source_id=ds_id)
        gid = res["graph_id"]
        main_id = await svc.main_branch_id(gid)

        class _Engine:
            provider = VersionedBranchProvider(svc, graph_id=gid, branch_id=main_id, actor="bob")

            async def get_resolved_ontology(self):
                return SimpleNamespace(entity_type_definitions={"Table": SimpleNamespace(name="Table")},
                                       relationship_type_definitions={}, containment_edge_types=[],
                                       lineage_edge_types=[])

        async def engine_for(_session, workspace_id, data_source_id, *, branch_id=None, actor=None):
            assert (workspace_id, data_source_id, branch_id) == (ws_id, ds_id, None), \
                "checked against the new source as it is live"
            return _Engine()
        monkeypatch.setattr(importing, "engine_for", engine_for)

        imported = []
        async with sessions() as s:
            for parsed in parse_bundle(bundle).views:
                item = importing.ImportItem(
                    action="create", target=importing.Target(ws_id, ds_id),
                    metadata={"name": parsed.raw["metadata"]["name"], "viewType": "graph"},
                    definition=parsed.raw["definition"],
                    provenance={"portableId": parsed.raw["portableId"]}, history=[], exported={},
                    entities_resolved=True, resolutions_summary={}, expected_target_hash=None,
                    request_id=None, batch_id=None)
                result = await importing.import_item(s, item, actor="bob", ontology_digest=None)
                entities = result["report"]["summary"]["entities"]
                assert (entities["total"], entities["missing"], entities["matchRate"]) == \
                    (30, 0, 1.0), entities
                imported.append(result["viewId"])
            await s.commit()
        async with sessions() as s:
            rows = (await s.execute(select(ViewORM).where(ViewORM.id.in_(imported)))).scalars().all()
            assert len(rows) == 2 and all(r.draft_branch_id is None for r in rows), "live, not staged"
        async with db.graphver_session() as s:
            branches = int(await s.scalar(select(func.count()).select_from(BranchORM).where(
                BranchORM.graph_id == gid)))
        assert branches == 1, "no draft was opened: the data is the source's first version on main"
    finally:
        try:
            await handle.select_graph(key).delete()
        except Exception:
            pass                                        # best effort: the key may not exist
        await pool.disconnect()
        await db.dispose_engine()
        await close_db()
        from backend.app.services.aggregation import redis_client
        try:
            await redis_client.close_redis()    # the generation bump's bus: bound to this loop
        except Exception:
            redis_client._client = None


@pytest.mark.skipif(not os.getenv("GRAPHVER_E2E") or os.getenv("RUN_FALKOR_LIVE") != "1",
                    reason="set GRAPHVER_E2E=1 and RUN_FALKOR_LIVE=1 with FalkorDB reachable")
def test_a_package_makes_a_new_source_whose_views_import_live(monkeypatch):
    with tempfile.TemporaryDirectory() as root:
        asyncio.run(_new_source_run(root, monkeypatch))


# ── A View's promotion: dev's removals carried, containers ensured ──────────

def _uid(name: str) -> str:
    """A canvas-made entity's id (and urn): a urn:uuid, named for the test."""
    return f"urn:uuid:0192f5a4-0000-7000-8000-{name.encode().hex():0>12}"


async def _containment_ontology(_ws, _ds):
    return {"node_types": ["Warehouse", "Database", "Schema", "Table"],
            "edge_types": ["CONTAINS", "FEEDS"], "containment": ["CONTAINS"]}


def _node_op(name, etype, **props):
    return {"op": "create", "entity_kind": "node", "entity_id": _uid(name),
            "payload": {"urn": _uid(name), "entityType": etype, "displayName": name, "properties": props}}


def _edge_op(name, parent, child, etype="CONTAINS"):
    return {"op": "create", "entity_kind": "edge", "entity_id": _uid(name),
            "payload": {"edgeType": etype, "sourceEntityId": _uid(parent), "targetEntityId": _uid(child)}}


def _gone(kind, name):
    return {"op": "delete", "entity_kind": kind, "entity_id": _uid(name), "payload": None}


async def _view_package(svc, ie, store, root, gid, version, scopes, monkeypatch):
    """Version ``version`` of the view ``view_p`` and its data, from ``gid``'s main, as a package:
    its manifest and its upload's record key. ``scopes``: each version's data scope."""
    async def bundle_of(_session, options, _ws, _ds):
        return json.loads(BUNDLE), scopes[options["views"][0]["version"]]

    async def version_scopes(_view_id, numbers, _ws, _ds):
        return {n: scopes.get(n) for n in numbers}
    monkeypatch.setattr(package, "build_bundle", bundle_of)
    monkeypatch.setattr(package, "_version_scopes", version_scopes)
    graph = await svc.get_graph(gid)
    created = await ie.create_export_job(
        workspace_id=graph["workspace_id"], data_source_id=graph["data_source_id"], graph_id=gid,
        actor="alice", as_of_seq=graph["main_head_commit_seq"], scope_view_id="view_p",
        package={"fileName": f"sales.v{version}.view-package.zip", "scope": "view",
                 "dataVersion": "published", "views": [{"viewId": "view_p", "version": version}],
                 "actor": "alice"})
    await ie.run_export(created["job_id"])
    job = await ie.get_job(created["job_id"])
    assert job["status"] == "completed", job
    path = os.path.join(root, job["resultUri"])
    with open(path, "rb") as f:
        return read_package(path).manifest, await _upload(store, ie, f.read())


async def _into(svc, ie, gid, source, *, draft=None, description=None):
    """``source`` into a draft of ``gid`` (a new one unless ``draft``): the job and the draft."""
    graph = await svc.get_graph(gid)
    job = await ie.create_import_job(workspace_id=graph["workspace_id"],
                                     data_source_id=graph["data_source_id"], graph_id=gid,
                                     actor="bob", import_format="ndjson", source_uri=source,
                                     branch_id=draft, reconcile_mode="upsert",
                                     description=description)
    await ie.run_import(job["job_id"])
    done = await ie.get_job(job["job_id"])
    assert done["status"] == "completed", done
    return done, job["branch_id"]


async def _view_promotion_run(root: str, monkeypatch) -> None:
    """A View promoted dev → UAT → prod. Its containers come along, made only where the target has
    none — one the target has keeps its own name and place. What dev deleted, of what the View held
    at its earlier package, is removed in the target when the import carries it, unless the target
    changed it since; what dev only took out of the View, and what only the target has, stay. The
    preview counts what the import then does; the draft says where it came from; every id is dev's."""
    from sqlalchemy import select

    from backend.app.services.view_placement import ContainmentTypes

    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    store = LocalFsObjectStore(root)
    ie = ImportExportService(versioning=svc, store=store, ontology_resolver=_containment_ontology)
    cont = ContainmentTypes(["CONTAINS"], {"CONTAINS": False})
    scopes = {1: {"assigned_urns": [_uid("sch"), _uid("x1")], "inherit_urns": [_uid("sch")],
                  "containment_types": cont},
              2: {"assigned_urns": [_uid("sch")], "inherit_urns": [_uid("sch")], "containment_types": cont}}

    dev = await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws_dev",
                                 actor="alice")
    dev_gid = dev["graph_id"]
    await svc.apply_ops(graph_id=dev_gid, actor="alice", message="seed", containment_edge_types=["CONTAINS"], ops=[
        _node_op("wh", "Warehouse"), _node_op("db", "Database"), _node_op("sch", "Schema"),
        *[_node_op(t, "Table") for t in ("t1", "t2", "t3", "t4", "x1")],
        _edge_op("c_wd", "wh", "db"), _edge_op("c_ds", "db", "sch"), _edge_op("c_dx", "db", "x1"),
        *[_edge_op(f"c_s{i}", "sch", f"t{i}") for i in range(1, 5)],
        _edge_op("f1", "t1", "t2", "FEEDS"), _edge_op("f2", "t2", "t3", "FEEDS"),
        _edge_op("f3", "t1", "t4", "FEEDS")])

    # ── v1 to UAT: the View's entities and the containers above them ────────────
    first, v1 = await _view_package(svc, ie, store, root, dev_gid, 1, scopes, monkeypatch)
    assert (first["data"]["nodes"], first["data"]["edges"]) == (8, 10), "6 held + wh and db above"
    assert "removals" not in first["data"], "nothing held before: nothing to carry"
    uat = await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws_uat", actor="bob")
    uat_gid = uat["graph_id"]
    _job, d1 = await _into(svc, ie, uat_gid, v1)
    state = await svc.materialize_state(graph_id=uat_gid, branch_id=d1)
    assert sorted(state["nodes"]) == sorted(_uid(n) for n in ("wh", "db", "sch", "t1", "t2", "t3", "t4", "x1"))
    assert _uid("c_wd") in state["edges"] and _uid("c_ds") in state["edges"], "dev's ids, the links too"
    await svc.publish(graph_id=uat_gid, branch_id=d1, actor="bob", message="promote v1")

    # UAT's own changes: its warehouse renamed, its database moved under another one, a table of
    # its own in the schema, and t4 edited.
    await svc.apply_ops(graph_id=uat_gid, actor="bob", message="uat", containment_edge_types=["CONTAINS"], ops=[
        {"op": "update", "entity_kind": "node", "entity_id": _uid("wh"), "payload": {"displayName": "UAT warehouse"}},
        _gone("edge", "c_wd"), _node_op("wh2", "Warehouse"), _edge_op("c_w2d", "wh2", "db"),
        _node_op("u1", "Table"), _edge_op("c_su", "sch", "u1"),
        {"op": "update", "entity_kind": "node", "entity_id": _uid("t4"), "payload": {"properties": {"owner": "uat"}}}])

    # Dev deletes t3 and t4 (and their links) and the relationship t1 → t2, and takes x1 out of the View.
    await svc.apply_ops(graph_id=dev_gid, actor="alice", message="tidy", containment_edge_types=["CONTAINS"], ops=[
        _gone("edge", "c_s3"), _gone("edge", "f2"), _gone("node", "t3"),
        _gone("edge", "c_s4"), _gone("edge", "f3"), _gone("node", "t4"), _gone("edge", "f1")])
    second, v2 = await _view_package(svc, ie, store, root, dev_gid, 2, scopes, monkeypatch)
    assert second["data"]["removals"] == {"nodes": 2, "edges": 1}, "t3, t4 and f1: x1 is still dev's"
    record = await uploads.read_record(store, v2)
    assert record["removals"]["member"] == package.REMOVALS_PART

    # ── The preview says what the import then does ─────────────────────────────
    carried = uploads.with_removals(v2)
    async with contextlib.aclosing(uploads.open_source(store, carried)) as chunks:
        preview = await ie.validate_import(graph_id=uat_gid, workspace_id="ws_uat",
                                           data_source_id=(await svc.get_graph(uat_gid))["data_source_id"],
                                           branch_id=None, chunks=chunks, native=True, import_format="ndjson")
    job, d2 = await _into(svc, ie, uat_gid, carried, description="Promoted from dev: Sales v2.")
    for key in ("new", "updated", "deleted", "invalid"):
        assert preview["summary"][key] == job["summary"][key], (key, preview["summary"], job["summary"])
    assert preview["summary"]["deleted"] == 2, "t3 and f1"
    assert preview["summary"]["invalid"] == 1, "t4: UAT changed it since"
    kept, = [r for r in preview["rows"] if r["op"] == "invalid"]
    assert kept["code"] == "changed_since_export" and kept["reasons"][0].startswith(
        "changed here since it arrived"), kept
    assert [(r["kind"], r.get("name") or r.get("sourceName")) for r in preview["removals"]] == [
        ("node", "t3"), ("edge", "t1")], "each named: a relationship by its ends"
    assert preview["removedWith"] == {"nodes": 0, "edges": 2}, "t3's link and its t2 → t3"

    state = await svc.materialize_state(graph_id=uat_gid, branch_id=d2)
    nodes, edges = state["nodes"], state["edges"]
    assert _uid("t3") not in nodes and _uid("f1") not in edges, "what dev deleted is removed"
    assert nodes[_uid("t4")]["properties"]["owner"] == "uat", "changed in UAT since: kept, refused"
    assert _uid("x1") in nodes and _uid("u1") in nodes, "dev's still and UAT's own stay"
    assert nodes[_uid("wh")]["displayName"] == "UAT warehouse", "a container UAT has keeps its own"
    db_parents = sorted(e["sourceEntityId"] for e in edges.values()
                        if e["edgeType"] == "CONTAINS" and e["targetEntityId"] == _uid("db"))
    assert db_parents == [_uid("wh2")], "and its own place"
    async with db.graphver_session() as s:
        said = (await s.execute(select(models.BranchORM.description)
                                .where(models.BranchORM.id == d2))).scalar_one()
    assert said == "Promoted from dev: Sales v2.", "the draft says where it came from"

    # Without carrying them, nothing is removed.
    _job, d3 = await _into(svc, ie, uat_gid, v2)
    assert _uid("t3") in (await svc.materialize_state(graph_id=uat_gid, branch_id=d3))["nodes"]

    # Imported again into the same draft: nothing more to do.
    again, _d = await _into(svc, ie, uat_gid, carried, draft=d2)
    assert (again["summary"]["new"], again["summary"]["updated"], again["summary"]["deleted"]) == (0, 0, 0)

    # ── v2 to a fresh prod: the containers made, the removals harmless ──────────
    prod = await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws_prod", actor="bob")
    _job, dp = await _into(svc, ie, prod["graph_id"], carried)
    in_prod = await svc.materialize_state(graph_id=prod["graph_id"], branch_id=dp)
    assert sorted(in_prod["nodes"]) == sorted(_uid(n) for n in ("wh", "db", "sch", "t1", "t2"))
    assert sorted(in_prod["edges"]) == sorted(_uid(n) for n in ("c_wd", "c_ds", "c_s1", "c_s2"))
    await db.dispose_engine()


@pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres to run")
def test_a_views_promotion_carries_devs_removals_and_its_containers(monkeypatch):
    with tempfile.TemporaryDirectory() as root:
        asyncio.run(_view_promotion_run(root, monkeypatch))


# ── A View's promotion keeps what the target changed since the last one ─────

def _node_with(name, etype, **fields):
    return {"op": "create", "entity_kind": "node", "entity_id": _uid(name),
            "payload": {"urn": _uid(name), "entityType": etype, "displayName": name, **fields}}


def _update(kind, name, **payload):
    return {"op": "update", "entity_kind": kind, "entity_id": _uid(name), "payload": payload}


async def _hashes(gid, name):
    """Every content hash ``gid`` holds for the entity ``name``, in any of its branches."""
    from sqlalchemy import select
    async with db.graphver_session() as s:
        return set((await s.execute(select(models.NodeVersionORM.content_hash).where(
            models.NodeVersionORM.graph_id == gid,
            models.NodeVersionORM.entity_id == _uid(name)))).scalars().all())


async def _lines(store, source):
    """A package upload's data part, as records."""
    async with contextlib.aclosing(uploads.open_source(store, source)) as chunks:
        data = b"".join([c async for c in chunks])
    return [json.loads(line) for line in data.splitlines() if line.strip()]


async def _merge_promotion_run(root: str, monkeypatch) -> None:
    """A View promoted dev → UAT, and dev → prod skipping a version. Each package's rows name the
    versions their entities had at the View's earlier packages, so a target that changed an entity
    since it last took one merges: dev's changes apply, the target's own are kept, and a field both
    changed is refused, naming it — as the preview says beforehand."""
    from backend.app.services.view_placement import ContainmentTypes

    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    store = LocalFsObjectStore(root)
    ie = ImportExportService(versioning=svc, store=store, ontology_resolver=_containment_ontology)
    cont = ContainmentTypes(["CONTAINS"], {"CONTAINS": False})
    scope = {"assigned_urns": [_uid("sch")], "inherit_urns": [_uid("sch")], "containment_types": cont}
    scopes = {1: scope, 2: scope, 3: scope}

    dev = await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws_dev", actor="alice")
    dev_gid = dev["graph_id"]
    await svc.apply_ops(graph_id=dev_gid, actor="alice", message="seed", containment_edge_types=["CONTAINS"], ops=[
        _node_op("sch", "Schema"),
        _node_with("t1", "Table", properties={"owner": "alice", "tier": "gold"}),
        _node_with("t2", "Table", description="d0"),
        _edge_op("c_s1", "sch", "t1"), _edge_op("c_s2", "sch", "t2"),
        {"op": "create", "entity_kind": "edge", "entity_id": _uid("f1"),
         "payload": {"edgeType": "FEEDS", "sourceEntityId": _uid("t1"), "targetEntityId": _uid("t2"),
                     "properties": {"via": "etl"}}}])

    # ── v1 to UAT and to prod, published ────────────────────────────────────────
    _m, v1 = await _view_package(svc, ie, store, root, dev_gid, 1, scopes, monkeypatch)
    assert not any("priorVersions" in r for r in await _lines(store, v1)), "no earlier package"
    at_v1 = await _hashes(dev_gid, "t1")
    targets = {}
    for env in ("uat", "prod"):
        g = await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id=f"ws_{env}", actor="bob")
        _job, d = await _into(svc, ie, g["graph_id"], v1, description="Promoted from dev: Sales v1.")
        await svc.publish(graph_id=g["graph_id"], branch_id=d, actor="bob", message=f"promote v1 to {env}")
        targets[env] = g["graph_id"]
        assert at_v1 <= await _hashes(g["graph_id"], "t1"), "the target holds dev's version as it took it"
    uat_gid, prod_gid = targets["uat"], targets["prod"]

    # Its history in UAT says, on the published step, which draft it came from and what that says.
    from backend.app.services.versioning.entity_audit import entity_history_page
    published = [v for v in (await entity_history_page(svc, graph_id=uat_gid, entity_id=_uid("t1")))["versions"]
                 if v["commit_kind"] == "squash_publish"]
    assert [v["source_draft_note"] for v in published] == ["Promoted from dev: Sales v1."], published
    assert published[0]["source_draft_name"]

    # UAT edits t1's owner, t2's description and the relationship; dev edits t1's tier, t2's
    # description and the relationship's other property.
    await svc.apply_ops(graph_id=uat_gid, actor="bob", message="uat", ops=[
        _update("node", "t1", properties={"owner": "bob"}), _update("node", "t2", description="uat's"),
        _update("edge", "f1", properties={"note": "uat"})])
    await svc.apply_ops(graph_id=dev_gid, actor="alice", message="dev", ops=[
        _update("node", "t1", properties={"tier": "silver"}), _update("node", "t2", description="dev's"),
        _update("edge", "f1", properties={"via": "dbt"})])

    # ── v2 to UAT: merged from v1 ───────────────────────────────────────────────
    _m, v2 = await _view_package(svc, ie, store, root, dev_gid, 2, scopes, monkeypatch)
    rows = {r["entity_id"]: r for r in await _lines(store, v2)}
    assert rows[_uid("t1")]["priorVersions"] == sorted(at_v1), "t1's version at v1"
    assert "priorVersions" not in rows[_uid("sch")], "unchanged since v1: its version is the same"
    async with contextlib.aclosing(uploads.open_source(store, v2)) as chunks:
        preview = await ie.validate_import(graph_id=uat_gid, workspace_id="ws_uat",
                                           data_source_id=(await svc.get_graph(uat_gid))["data_source_id"],
                                           branch_id=None, chunks=chunks, native=True, import_format="ndjson")
    job, d2 = await _into(svc, ie, uat_gid, v2)
    for key in ("new", "updated", "invalid"):
        assert preview["summary"][key] == job["summary"][key], (key, preview["summary"], job["summary"])
    assert (job["summary"]["updated"], job["summary"]["invalid"]) == (2, 1), "t1 and f1; t2 refused"
    refused, = [r for r in preview["rows"] if r["op"] == "invalid"]
    assert refused["code"] == "changed_since_export" and refused["reasons"][0].startswith(
        "changed both here and where this file was made, since the last version they shared: description"), refused
    nodes, edges = (lambda st: (st["nodes"], st["edges"]))(
        await svc.materialize_state(graph_id=uat_gid, branch_id=d2))
    assert nodes[_uid("t1")]["properties"] == {"owner": "bob", "tier": "silver"}, "UAT's and dev's"
    assert nodes[_uid("t2")]["description"] == "uat's", "both changed it: UAT's kept, refused"
    assert edges[_uid("f1")]["properties"] == {"via": "dbt", "note": "uat"}

    # ── v3 to prod, which skipped v2: merged from v1, the newest it took ─────────
    await svc.apply_ops(graph_id=prod_gid, actor="bob", message="prod", ops=[
        _update("node", "t1", properties={"owner": "carol"})])
    await svc.apply_ops(graph_id=dev_gid, actor="alice", message="dev again", ops=[
        _update("node", "t1", properties={"tier": "platinum"})])
    _m, v3 = await _view_package(svc, ie, store, root, dev_gid, 3, scopes, monkeypatch)
    assert len({r["entity_id"]: r for r in await _lines(store, v3)}[_uid("t1")]["priorVersions"]) == 2
    _job, d3 = await _into(svc, ie, prod_gid, v3)
    t1 = (await svc.materialize_state(graph_id=prod_gid, branch_id=d3))["nodes"][_uid("t1")]
    assert t1["properties"] == {"owner": "carol", "tier": "platinum"}
    again, _d = await _into(svc, ie, prod_gid, v3, draft=d3)
    assert (again["summary"]["new"], again["summary"]["updated"]) == (0, 0), "imported again: nothing"
    await db.dispose_engine()


@pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres to run")
def test_a_views_promotion_keeps_what_the_target_changed_since_the_last(monkeypatch):
    with tempfile.TemporaryDirectory() as root:
        asyncio.run(_merge_promotion_run(root, monkeypatch))
