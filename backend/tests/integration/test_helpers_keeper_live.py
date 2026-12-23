"""The board's helpers kept by the projection lane's keeper, against Postgres and FalkorDB (R6.2).

* It writes only the keys the platform owns and that are live: not a customer's graph, a fork's,
  one in the trash, one building a new version beside its key, nor one whose version control is
  still being enabled.
* It writes an owned key whole and marks its stamp ready; a second look finds it trusted.
* It lets a graph with versions to project go first, and leaves it busy past its wait.
* It takes the graph's own projection lock: a pass holding it keeps the keeper out.
* The words' full-text index (R6.6), dropped on a trusted key, is made again by the next check,
  under the graph's lock; while a pass holds it, the key stays trusted and the check after makes it.

Needs ``GRAPHVER_E2E=1`` (Postgres) and ``RUN_FALKOR_LIVE=1`` (FalkorDB).
"""
import asyncio
import os
import uuid

import pytest
from sqlalchemy import func, select, update

from backend.app.services.versioning import db, helpers_keeper as hk, models
from backend.app.services.versioning.board_helpers import STAMP_READ, Stamp
from backend.app.services.versioning.falkor_indexes import words_indexes
from backend.app.services.versioning.models import GraphORM, JobORM, ProjectionStateORM
from backend.app.services.versioning.projection import FalkorProjector

pytestmark = pytest.mark.skipif(
    not (os.getenv("GRAPHVER_E2E") and os.getenv("RUN_FALKOR_LIVE") == "1"),
    reason="set GRAPHVER_E2E=1 with a live Postgres, and RUN_FALKOR_LIVE=1 with FalkorDB")


def _falkor():
    from falkordb.asyncio import FalkorDB

    return FalkorDB(host=os.getenv("FALKORDB_HOST", "localhost"),
                    port=int(os.getenv("FALKORDB_PORT", "6379")))


async def _seed_graph(gid, key, *, owned=True, status="idle", fork_of=None, deleted=False,
                      build=None, projected=3, target=3, head=3):
    async with db.graphver_session() as s:
        s.add(GraphORM(id=gid, data_source_id=f"ds_{gid}", workspace_id="ws_keeper",
                       kind="manual", main_head_commit_seq=head, fork_parent_graph_id=fork_of,
                       deleted_at=models._now() if deleted else None))
        s.add(ProjectionStateORM(graph_id=gid, projected_commit_seq=projected,
                                 target_commit_seq=target, status=status, falkor_provider=None,
                                 falkor_graph_name=key, owns_falkor_graph=owned,
                                 candidate_state=build))


async def _run() -> None:
    from backend.app.db.engine import close_db

    await models.create_schema_and_partitions()
    tag = uuid.uuid4().hex[:8]
    falkor = _falkor()
    graphs = {n: f"gk_{tag}_{n}" for n in ("a_owned", "b_customer", "c_fork", "d_trash",
                                             "e_building", "f_enabling", "g_evicted")}
    keys = {n: f"gvt_keeper_{tag}_{n}" for n in graphs}
    try:
        await _seed_graph(graphs["a_owned"], keys["a_owned"])
        await _seed_graph(graphs["b_customer"], keys["b_customer"], owned=False)
        await _seed_graph(graphs["c_fork"], keys["c_fork"], fork_of=graphs["a_owned"])
        await _seed_graph(graphs["d_trash"], keys["d_trash"], deleted=True)
        await _seed_graph(graphs["e_building"], keys["e_building"],
                          build={"id": f"build_{tag}", "step": "queued", "reason": "window"})
        await _seed_graph(graphs["f_enabling"], keys["f_enabling"])
        await _seed_graph(graphs["g_evicted"], keys["g_evicted"], status="evicted")
        async with db.graphver_session() as s:
            s.add(JobORM(job_type="bootstrap", graph_id=graphs["f_enabling"], status="running"))
        g = falkor.select_graph(keys["a_owned"])
        await g.query("UNWIND range(1, 50) AS i CREATE (:Dataset {urn: 'urn:' + toString(i), "
                      "displayName: 'table_' + toString(i)})")
        await g.query("MATCH (a:Dataset {urn: 'urn:1'}), (b:Dataset) WHERE b.urn <> 'urn:1' "
                      "CREATE (a)-[:CONTAINS]->(b)")

        async def containment(_svc, _gid):
            return ["CONTAINS"]

        proj = FalkorProjector(lambda name, provider_id=None: falkor.select_graph(name),
                               containment_resolver=containment)
        keeper = hk.HelpersKeeper(proj)

        mine = [gid for gid, *_ in await keeper._owned() if tag in gid]
        assert mine == [graphs["a_owned"]]
        for name in ("b_customer", "c_fork", "d_trash", "e_building", "f_enabling", "g_evicted"):
            assert await keeper.keep(graphs[name]) == "not owned", name

        # A pass holding the graph's projection lock keeps the keeper out.
        hk_wait = hk._LOCK_WAIT_S
        hk._LOCK_WAIT_S = 1.0
        try:
            async with db.graphver_lock_session() as other:
                lock = func.hashtext(f"gvproj:{graphs['a_owned']}")
                assert await other.scalar(select(func.pg_try_advisory_lock(lock)))
                assert await keeper.keep(graphs["a_owned"]) == "busy"
                await other.execute(select(func.pg_advisory_unlock(lock)))
            # Versions to project: their pass goes first, and past the wait it is left busy.
            async with db.graphver_session() as s:
                await s.execute(update(ProjectionStateORM)
                                .where(ProjectionStateORM.graph_id == graphs["a_owned"])
                                .values(target_commit_seq=4))
            assert await keeper.keep(graphs["a_owned"]) == "busy"
            async with db.graphver_session() as s:
                await s.execute(update(ProjectionStateORM)
                                .where(ProjectionStateORM.graph_id == graphs["a_owned"])
                                .values(target_commit_seq=3))
        finally:
            hk._LOCK_WAIT_S = hk_wait

        # One look over the owned keys (only this test's: the dev Postgres holds others).
        every_owned = keeper._owned

        async def only_these():
            return [row for row in await every_owned() if tag in row[0]]

        keeper._owned = only_these
        assert (await keeper.run_once()).get(graphs["a_owned"]) == "ready"
        stamp = Stamp.of_rows((await g.query(STAMP_READ)).result_set)
        assert stamp is not None and stamp.ready and not stamp.dirty
        counts = (await g.query("MATCH (n:Dataset) RETURN n.urn, n.gxCc, n.gxPc, n.gxAlt "
                                "ORDER BY n.urn")).result_set
        assert ["urn:1", 49, 0, "table 1"] in counts
        assert all(r[2] == 1 for r in counts if r[0] != "urn:1")
        # Trusted now: the next look writes nothing and reports nothing.
        assert graphs["a_owned"] not in await keeper.run_once()

        async def words():
            return words_indexes((await g.query("CALL db.indexes()")).result_set)

        assert "Dataset" in await words()
        await g.query("CALL db.idx.fulltext.drop('Dataset')")
        while "Dataset" in await words():             # the old one serves until it is built again
            await asyncio.sleep(0.05)
        hk._LOCK_WAIT_S = 1.0
        try:
            async with db.graphver_lock_session() as other:
                lock = func.hashtext(f"gvproj:{graphs['a_owned']}")
                assert await other.scalar(select(func.pg_try_advisory_lock(lock)))
                keeper._checked[graphs["a_owned"]] -= hk._DRIFT_EVERY_S
                assert await keeper.keep(graphs["a_owned"]) == "trusted"
                assert "Dataset" not in await words()
                await other.execute(select(func.pg_advisory_unlock(lock)))
        finally:
            hk._LOCK_WAIT_S = hk_wait
        keeper._checked[graphs["a_owned"]] -= hk._DRIFT_EVERY_S
        assert await keeper.keep(graphs["a_owned"]) == "trusted"
        assert "Dataset" in await words()
        assert Stamp.of_rows((await g.query(STAMP_READ)).result_set) == stamp
    finally:
        for key in keys.values():
            try:
                await falkor.select_graph(key).delete()
            except Exception:
                pass                    # clean-up only: a key already gone is fine
        await db.dispose_engine()
        await close_db()


def test_the_keeper_writes_owned_live_keys_whole_and_no_other():
    asyncio.run(_run())
