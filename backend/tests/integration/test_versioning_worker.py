"""Projection worker e2e — needs Postgres (+ optional Redis for the stream path).

Verifies the reconciling poll backstop (project every lagging graph), per-graph
serialization, and — when a broker Redis is reachable — the inline-nudge → Redis
stream → project path with XACK. FalkorDB content correctness is covered by
test_versioning_projection; here we assert the *watermark* advances (the worker's
job). The graph client is that file's in-memory FakeFalkor, not a no-op: each pass verifies what
it wrote, and a client that answers nothing reads as an empty graph, which is rebuilt rather than
published.
"""
import asyncio
import os
import time

import pytest

from backend.app.services.versioning import db, models
from backend.app.services.versioning.messaging import (
    CONSUMER_GROUP,
    PROJECTION_STREAM,
    close_broker_redis,
    ensure_consumer_group,
    get_broker_redis,
    nudge_projection,
)
from backend.app.services.versioning.models import ProjectionStateORM
from backend.app.services.versioning.projection import FalkorProjector
from backend.app.services.versioning.service import GraphVersioningService
from backend.app.services.versioning.worker import ProjectionWorker
from backend.tests.integration.test_versioning_projection import FakeFalkor


async def _seed_graph(svc) -> str:
    g = await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws1", actor="a",
                               falkor_graph_name="gvt_" + os.urandom(3).hex())
    gid = g["graph_id"]
    d = await svc.open_draft(graph_id=gid, owner="a")
    await svc.stage_changes(graph_id=gid, branch_id=d, actor="a", ops=[
        {"op": "create", "entity_kind": "node", "entity_id": "A",
         "payload": {"displayName": "A", "entityType": "Dataset"}},
    ])
    await svc.checkpoint(graph_id=gid, branch_id=d, actor="a")
    await svc.publish(graph_id=gid, branch_id=d, actor="a", message="seed")
    return gid


async def _watermark(gid: str) -> int:
    async with db.graphver_session() as s:
        return (await s.get(ProjectionStateORM, gid)).projected_commit_seq


async def _quiet_others(keep) -> None:
    """Other suites in this job leave graphs that lag, or have a build, with no worker of theirs to
    finish them. One pass of the poll takes the stalest 100 (``project_pending``), and this test's
    graphs lag by one commit, the least there is: past 100 others they would wait for a later pass.
    The others go to the trash, as the residency suite trashes its own."""
    from sqlalchemy import func, or_, select, update

    from backend.app.services.versioning.models import GraphORM

    others = select(ProjectionStateORM.graph_id).join(
        GraphORM, GraphORM.id == ProjectionStateORM.graph_id).where(
        ProjectionStateORM.graph_id.notin_(list(keep)),
        or_(ProjectionStateORM.candidate_state.isnot(None),
            ProjectionStateORM.quarantine_next_at.isnot(None),
            ProjectionStateORM.projected_commit_seq
            < func.greatest(ProjectionStateORM.target_commit_seq, GraphORM.main_head_commit_seq)))
    async with db.graphver_session() as s, s.begin():
        await s.execute(update(GraphORM)
                        .where(GraphORM.id.in_(others), GraphORM.deleted_at.is_(None))
                        .values(deleted_at=models._now()))


async def _redis_ok() -> bool:
    try:
        await get_broker_redis().ping()
        return True
    except Exception:
        return False


async def _run() -> None:
    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    worker = ProjectionWorker(FalkorProjector(graph_client_factory=FakeFalkor()), poll_secs=100)

    # ── poll backstop catches up every lagging graph ─────────────────────
    gids = [await _seed_graph(svc) for _ in range(2)]
    assert [await _watermark(g) for g in gids] == [1, 1]        # parked at genesis, lags the head
    await _quiet_others(gids)
    await worker.reconcile_once()
    assert [await _watermark(g) for g in gids] == [2, 2]        # all caught up to head

    # ── per-graph serialization: a graph already in-flight is skipped ────
    worker._inflight.add(gids[0])
    assert await worker._project_one(gids[0]) is None
    worker._inflight.discard(gids[0])
    assert (await worker._project_one(gids[0]))["noop"] is True  # now allowed, already caught up

    # ── inline-nudge → Redis stream → project (skipped if no broker) ─────
    if await _redis_ok():
        await ensure_consumer_group()
        gid = await _seed_graph(svc)                            # projected=1, head=2
        await nudge_projection(gid)                             # XADD wake-up
        client = get_broker_redis()
        hit = False
        # Earlier tests in the same run leave nudges of their own on the shared stream: read on
        # until ours turns up or the stream runs dry.
        while not hit:
            resp = await client.xreadgroup(CONSUMER_GROUP, "test", {PROJECTION_STREAM: ">"},
                                           count=200, block=1000)
            if not resp or not any(msgs for _stream, msgs in resp):
                break
            for _stream, msgs in resp:
                for msg_id, fields in msgs:
                    if (fields or {}).get("graph_id") == gid:
                        await worker._project_one(gid)
                        hit = True
                    await client.xack(PROJECTION_STREAM, CONSUMER_GROUP, msg_id)
        assert hit, "nudge did not land on the stream"
        assert await _watermark(gid) == 2
        # nudge is best-effort even on a bad id — never raises
        await nudge_projection("does-not-exist")
        await close_broker_redis()

    await db.dispose_engine()


@pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres to run")
def test_versioning_worker_e2e():
    asyncio.run(_run())


async def _two_workers() -> None:
    """Two projection workers, as two pods, over one store and one stream: each graph behind is
    projected once, by one of them, and both take part."""
    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    gids = [await _seed_graph(svc) for _ in range(10)]
    await _quiet_others(gids)
    passes = []                                  # (worker, graph) of each pass that projected

    def projector(name):
        proj = FalkorProjector(graph_client_factory=FakeFalkor())
        locked = proj._project_graph_locked

        async def project(graph_id, **kw):
            if graph_id in gids:
                await asyncio.sleep(0.3)         # long enough that one worker can't take them all
            out = await locked(graph_id, **kw)
            if graph_id in gids and not out.get("noop"):
                passes.append((name, graph_id))
            return out

        proj._project_graph_locked = project
        return proj

    workers = [ProjectionWorker(projector(name), poll_secs=0.2, consumer_name=name,
                                lanes={"projection"}) for name in ("w1", "w2")]
    tasks = [asyncio.create_task(w.run()) for w in workers]
    try:
        if await _redis_ok():
            for gid in gids:
                await nudge_projection(gid)
        deadline = time.monotonic() + 60
        while [await _watermark(g) for g in gids] != [2] * len(gids):
            assert time.monotonic() < deadline, "the graphs did not all land"
            await asyncio.sleep(0.2)
    finally:
        for w in workers:
            w.stop()
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 60)
    assert sorted(g for _, g in passes) == sorted(gids), passes      # each projected once
    assert {w for w, _ in passes} == {"w1", "w2"}, passes            # by both workers
    await close_broker_redis()
    await db.dispose_engine()


@pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres to run")
def test_two_workers_share_the_graphs_and_project_each_once(monkeypatch):
    from backend.app.services.versioning import config

    async def idle(self):
        await self._stop.wait()

    monkeypatch.setattr(config, "PROJECTION_CONCURRENCY", 3)
    # The lane's other loops act on every graph in the store; this test is about the projection.
    for loop in ("_sweep_loop", "_capacity_loop", "_liveness_loop", "_retire_loop", "_tell_loop",
                 "_heads_identity_loop"):
        monkeypatch.setattr(ProjectionWorker, loop, idle)
    asyncio.run(_two_workers())


if __name__ == "__main__":
    asyncio.run(_run())
    print("versioning projection worker e2e: OK")
