"""Version-controlled transfers at 20k nodes + 20k edges, through the benchmark harness (plan P0.3).

Each scenario is a run of ``backend/scripts/bench_versioning.py`` — the real jobs, queued as their
routes queue them and claimed on a lease — so CI exercises the harness as well as the flows:

* a package of 20k + 20k (a third of the edges containment) is uploaded, inspected, imported into
  a draft of a new graph — every row new, no Merkle row on the draft — and published through a
  publish job, landing every change on main;
* once published, a bulk property job gives every node a property in a new draft, a window of
  10,000 a commit, and its undo puts every one back; with FalkorDB, the draft's counts and catalog,
  read as the draft-aware search answers them over the graph projected there, are exact; and a
  draft's publish is refused by field rules its attributes break, counting every one, then
  published under rules every node holds;
* the same kind of package seeds a new data source: FalkorDB ends up holding what Postgres holds;
* "enable version control" on a FalkorDB graph with 200 duplicated urns pauses before it copies
  anything, and once the collapse is decided completes with FalkorDB counted equal to Postgres
  and a clean verify after the next publish;
* the read modes, small: in each, a change of creates, updates and deletes lands while readers in a
  process of their own browse the graph — every change lands, no read fails, FalkorDB equals
  Postgres after each, and switch when ready shows one whole version at a time, its new key copied
  in one run and seeded from Postgres in the other.

The budgets are sanity bounds — several times a local run — not the plan's targets, which are for
100k + 100k (``bench_versioning run … --check``); later phases tighten them.

Needs Postgres (``GRAPHVER_E2E=1``); the draft's search, the seed and the bootstrap also FalkorDB:
  GRAPHVER_E2E=1 RUN_FALKOR_LIVE=1 FALKORDB_HOST=localhost FALKORDB_PORT=6379 \\
    python -m pytest -q tests/integration/test_versioning_scale_smoke.py
"""
import asyncio
import os

import pytest
from falkordb.asyncio import FalkorDB
from redis.asyncio import ConnectionPool

from backend.app.services.storage.object_store import LocalFsObjectStore
from backend.app.services.versioning import db
from backend.scripts import bench_versioning as bench

pytestmark = [pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 (Postgres)")]
falkor_live = pytest.mark.skipif(os.getenv("RUN_FALKOR_LIVE") != "1",
                                 reason="set RUN_FALKOR_LIVE=1 with FalkorDB reachable")

N = 20_000


@pytest.fixture(autouse=True)
def _shipped_widths(monkeypatch):
    """The scan widths the jobs ship with, whatever an earlier test in this process set them to
    (``test_bootstrap_job.py`` narrows them to 2 rows a window, and a seed's heads phase measured
    at those widths runs for minutes)."""
    from backend.app.services.versioning import config

    monkeypatch.setattr(config, "BOOTSTRAP_WINDOW", int(os.getenv("GRAPHVER_BOOTSTRAP_WINDOW", "50000")))
    monkeypatch.setattr(config, "BOOTSTRAP_SCAN_WIDTH",
                        int(os.getenv("GRAPHVER_BOOTSTRAP_SCAN_WIDTH", "100000")))
    monkeypatch.setattr(config, "BOOTSTRAP_BACKFILL_PAUSE_MS",
                        int(os.getenv("GRAPHVER_BOOTSTRAP_BACKFILL_PAUSE_MS", "200")))


@pytest.fixture
async def store(tmp_path):
    from backend.app.db.engine import close_db

    yield bench.counting_store(LocalFsObjectStore(tmp_path / "store"))
    await db.dispose_engine()
    await close_db()


@pytest.fixture
async def falkor():
    """A FalkorDB client factory on a pool of this test's own loop; its graphs are deleted after."""
    from backend.app.services.aggregation import redis_client
    from backend.app.services.aggregation.redis_client import close_redis

    try:
        await close_redis()
    except Exception:                              # a client of an earlier test's loop: forget it
        redis_client._client = None
    pool = ConnectionPool(host=os.getenv("FALKORDB_HOST", "localhost"),
                          port=int(os.getenv("FALKORDB_PORT", "6379")), max_connections=8)
    handle, made = FalkorDB(connection_pool=pool), set()

    def factory(name, _provider=None):
        made.add(name)
        return handle.select_graph(name)

    try:
        yield factory
    finally:
        for name in made:
            try:
                await handle.select_graph(name).delete()
            except Exception:                      # never created, or deleted by the run
                pass
        await pool.disconnect()
        await close_redis()


async def _package(tmp_path, store):
    path = str(tmp_path / "p.zip")
    made = await bench.gen_package(path, nodes=N, edges=N, containment=0.33)
    assert (made["nodes"], made["edges"]) == (N, N)
    inspected = await bench.run_inspect(package=path, store=store)
    assert inspected["status"] == "completed" and not inspected.get("error"), inspected
    return inspected["upload"]["key"]


async def _quiet_master(keep: str) -> None:
    """Earlier suites in this job leave graphs part way through a rebuild or a load, with no worker
    to finish them. The capacity plan counts each as a full write under way on its master, and
    takes one at a time there (residency), so a build's copy or seed on that master would wait for
    good. A deployment's worker finishes them; here they go to the trash, as the residency suite
    trashes its own graphs."""
    from sqlalchemy import or_, select, update

    from backend.app.services.versioning import models
    from backend.app.services.versioning.models import GraphORM, ProjectionStateORM as PS

    writing = select(PS.graph_id).where(
        PS.graph_id != keep,
        or_(PS.status.in_(("rebuilding", "reseeding", "rehydrating", "waiting_capacity")),
            PS.candidate_state["step"].astext == "seeding"))
    async with db.graphver_session() as s, s.begin():
        await s.execute(update(GraphORM)
                        .where(GraphORM.id.in_(writing), GraphORM.deleted_at.is_(None))
                        .values(deleted_at=models._now()))


def _within(result, **budgets):
    print(bench.markdown([result]))               # the 20k numbers, with ``pytest -s``
    for metric, limit in budgets.items():
        assert result["metrics"][metric] <= limit, (
            f"{result['run']}: {metric} {result['metrics'][metric]} over its budget of {limit}", result["probes"])


async def test_a_20k_package_imports_into_a_draft_and_publishes(tmp_path, store):
    upload = await _package(tmp_path, store)

    imported = await bench.run_import(upload_key=upload, store=store)
    assert imported["status"] == "completed", imported
    assert imported["tallies"]["new"] == 2 * N and imported["tallies"]["invalid"] == 0, imported["tallies"]
    assert imported["metrics"]["draft_merkle_rows"] == 0
    _within(imported, total_s=150)

    draft = imported["draft"]
    published = await bench.run_publish(graph_id=draft["graphId"], branch_id=draft["branchId"], store=store)
    assert published["status"] == "completed", published
    assert published["metrics"]["changes"] == 2 * N
    _within(published, total_s=90, lock_hold_s=60)


async def _published(tmp_path, store) -> str:
    """A 20k package imported and published: its graph."""
    upload = await _package(tmp_path, store)
    draft = (await bench.run_import(upload_key=upload, store=store))["draft"]
    published = await bench.run_publish(graph_id=draft["graphId"], branch_id=draft["branchId"], store=store)
    assert published["status"] == "completed", published
    return draft["graphId"]


async def _bulk_edited(gid, store):
    """A bulk property job over every node of the graph, in a new draft: the job and its draft."""
    edited = await bench.run_property(graph_id=gid, store=store)
    assert edited["status"] == "completed" and edited["metrics"]["changed_all"], edited["metrics"]
    assert edited["metrics"]["commits"] == 2                       # a window of 10,000 a commit
    _within(edited, total_s=120, window_max_s=15)
    return edited["jobId"], edited["draft"]["branchId"]


async def test_a_bulk_property_job_over_20k_undone_then_a_publish_held_to_field_rules(tmp_path, store):
    gid = await _published(tmp_path, store)
    job_id, branch = await _bulk_edited(gid, store)
    undone = await bench.run_undo(graph_id=gid, branch_id=branch, job_id=job_id, changed=N, store=store)
    assert undone["status"] == "completed" and undone["metrics"]["changed_all"], undone["metrics"]
    assert undone["metrics"]["restored_ok"], undone["metrics"]   # as main holds them: as before it
    _within(undone, total_s=120, window_max_s=15)

    _job, branch = await _bulk_edited(gid, store)
    refused = await bench.run_publish(graph_id=gid, branch_id=branch, store=store, field_rules="fail")
    assert refused["status"] == "refused" and refused["metrics"]["refusal_ok"], refused["metrics"]
    assert refused["metrics"]["refusal_total"] > 100                # counted past the 100 it names
    held = await bench.run_publish(graph_id=gid, branch_id=branch, store=store, field_rules="hold")
    assert held["status"] == "completed" and held["metrics"]["field_check_s"] > 0, held["metrics"]


@falkor_live
async def test_the_search_of_a_draft_a_bulk_job_changed_20k_of_is_exact(tmp_path, store, falkor):
    gid = await _published(tmp_path, store)
    _job, branch = await _bulk_edited(gid, store)
    projected = await bench.run_project(graph_id=gid, keep=True, full=True, factory=falkor)
    searched = await bench.run_draft_search(graph_id=gid, branch_id=branch, changed=N,
                                            falkor_graph=projected["projected"]["falkorGraph"])
    assert searched["status"] == "completed" and searched["metrics"]["answered_ok"], searched["metrics"]
    assert searched["counts"]["benchOwner"]["count"] == N and searched["catalog"]["benchOwner"] == N
    _within(searched, requests=60)


@falkor_live
async def test_a_20k_package_seeds_a_new_data_source(tmp_path, store, falkor):
    upload = await _package(tmp_path, store)

    seeded = await bench.run_seed(upload_key=upload, store=store, factory=falkor)
    assert seeded["status"] == "completed", seeded
    assert not seeded["failedChecks"], seeded["failedChecks"]
    assert seeded["metrics"]["falkor_eq_pg"] and seeded["metrics"]["pg"] == [N, N], seeded["metrics"]
    _within(seeded, total_s=120)


@falkor_live
async def test_enable_versioning_with_200_duplicates_pauses_then_completes(falkor):
    name = "gvt_smoke_" + os.urandom(4).hex()
    made = await bench.gen_falkor(falkor(name), nodes=N, edges=N, dupes=200, cross_label=0.5,
                                  string_synced=True)
    assert made["dupes"] == 200

    enabled = await asyncio.wait_for(bench.run_bootstrap(graph=name, factory=falkor), timeout=180)
    assert enabled["status"] == "completed", enabled
    assert enabled["duplicates"]["extraCopies"] == 200
    assert enabled["metrics"]["version_rows_at_pause"] == 0
    assert enabled["metrics"]["falkor_eq_pg"] and enabled["metrics"]["verify_clean"], enabled["metrics"]
    assert not enabled["failedChecks"], enabled["failedChecks"]
    _within(enabled, pause_s=30, after_decision_s=120)


@falkor_live
async def test_every_read_mode_lands_a_change_while_readers_read(tmp_path, store, falkor):
    n = 4_000
    path = str(tmp_path / "modes.zip")
    await bench.gen_package(path, nodes=n, edges=n)
    inspected = await bench.run_inspect(package=path, store=store)
    assert inspected["status"] == "completed", inspected
    imported = await bench.run_import(upload_key=inspected["upload"]["key"], store=store)
    draft = imported["draft"]
    published = await bench.run_publish(graph_id=draft["graphId"], branch_id=draft["branchId"],
                                        store=store)
    assert published["status"] == "completed", published
    await _quiet_master(draft["graphId"])

    result = await bench.run_readmodes(graph_id=draft["graphId"], store=store, nodes=n, edges=n,
                                       modes=list(bench.READ_MODE_RUNS), changes=2_000, readers=2,
                                       timeout_s=600, factory=falkor)
    print(bench.markdown([result]))
    assert result["status"] == "completed", result.get("error")
    m = result["metrics"]
    assert (m["read_errors"], m["falkor_eq_pg"], m["beside_exact"]) == (0, True, True), result["modes"]
    modes = result["modes"]
    assert modes["beside"]["landed"]["build"]["mode"] == "copy", modes["beside"]["landed"]
    assert modes["beside_seed"]["landed"]["build"]["mode"] == "reseed", modes["beside_seed"]["landed"]
    for name in ("latest", "in_place"):
        assert "build" not in modes[name]["landed"], (name, modes[name]["landed"])


async def _small_draft(svc) -> tuple:
    """A draft of five new nodes over a graph of one: its graph and branch. Nothing has built or
    kept its change list yet."""
    def node(eid, name):
        return {"op": "create", "entity_kind": "node", "entity_id": eid,
                "payload": {"urn": eid, "entityType": "Table", "displayName": name}}

    gid = (await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws1",
                                  actor="u"))["graph_id"]
    await svc.apply_ops(graph_id=gid, actor="u", message="seed", ops=[node("A", "a")])
    branch = await svc.open_draft(graph_id=gid, owner="u")
    await svc.stage_changes(graph_id=gid, branch_id=branch, actor="u",
                            ops=[node(f"N{i}", f"new {i}") for i in range(5)])
    await svc.checkpoint(graph_id=gid, branch_id=branch, actor="u",
                         containment_edge_types=[bench.CONTAINS])
    return gid, branch


async def test_a_draft_read_asks_for_its_change_counts_again_while_they_are_prepared(monkeypatch, store):
    """The draft's change counts, still being prepared when first asked, are asked for again as the
    canvas's change bar asks, and arrive: not a failed read. A list that can't be built fails at
    once, as the bar shows it, without asking again."""
    from backend.app.services.versioning import config, models
    from backend.app.services.versioning import service as service_mod
    from backend.app.services.versioning.errors import ChangeListFailed
    from backend.app.services.versioning.service import GraphVersioningService

    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    build = GraphVersioningService._build_draft_change_index

    async def held(self, *args, **kwargs):              # still being built past the answer window
        await asyncio.sleep(1.0)
        return await build(self, *args, **kwargs)
    monkeypatch.setattr(GraphVersioningService, "_build_draft_change_index", held)
    monkeypatch.setattr(config, "CHANGE_LIST_ANSWER_SECS", 0.1)
    service_mod._CHANGE_INDEXES.clear()
    gid, branch = await _small_draft(svc)

    result = await bench.run_draft_read(graph_id=gid, branch_id=branch, route="postgres")
    reads = {r["read"]: r for r in result["reads"]}
    counts = reads["change_summary"]
    assert result["metrics"]["read_errors"] == 0, result["reads"]
    assert counts["ok"] and counts["rows"] == 5 and counts["asks"] >= 2, counts
    assert result["metrics"]["change_counts_s"] == counts["secs"] >= 1.0, result["metrics"]

    async def failing(self, *args, **kwargs):
        raise ChangeListFailed()
    monkeypatch.setattr(GraphVersioningService, "_build_draft_change_index", failing)
    service_mod._CHANGE_INDEXES.clear()
    gid, branch = await _small_draft(svc)

    result = await bench.run_draft_read(graph_id=gid, branch_id=branch, route="postgres")
    counts = {r["read"]: r for r in result["reads"]}["change_summary"]
    assert not counts["ok"] and counts["asks"] == 1 and "ChangeListFailed" in counts["error"], counts
    service_mod._CHANGE_INDEXES.clear()
