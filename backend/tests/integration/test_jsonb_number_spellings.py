"""A payload number that jsonb spells differently from Python must not make an entity look changed
when nothing changed. Needs Postgres, and a live FalkorDB for the projection case.

Postgres stores a JSON number as ``numeric``: ``1e16`` reads back as ``10000000000000000``, which
Python reads as an int, and ``-0.0`` reads back as ``0.0``. A version row's content hash is taken
over the payload as it was given, so a payload read back from jsonb can hash differently from the
hash its row stores.
- An edit compares the entity's head with the hash of the payload it read (the head
  compare-and-swap).
- A seed or a reconcile fingerprints each node and relationship from the stored hash, so what it
  writes must carry that same fingerprint, or every later reconcile rewrites it.
"""
import asyncio
import os

import pytest

from backend.app.services.versioning import config, db, models
from backend.app.services.versioning.models import ProjectionStateORM
from backend.app.services.versioning.service import GraphVersioningService

#: Numbers jsonb gives back spelled differently from how Python wrote them; ``ok`` it keeps. (Not
#: past 64 bits: FalkorDB holds such an integer clamped, which its verify rightly reports.)
_ODD = {"big": 1e16, "negz": -0.0, "ok": 2.5}


def _falkordb_available() -> bool:
    try:
        import redis
        c = redis.Redis(host=os.getenv("FALKORDB_HOST", "localhost"),
                        port=int(os.getenv("FALKORDB_PORT", "6379")), socket_connect_timeout=2)
        return c.ping() is True
    except Exception:
        return False


_E2E = pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"),
                          reason="set GRAPHVER_E2E=1 + a live Postgres to run")
_LIVE = pytest.mark.skipif(not (os.getenv("GRAPHVER_E2E") and _falkordb_available()),
                           reason="set GRAPHVER_E2E=1 + live Postgres + a real FalkorDB to run")


def _node(eid, op="create", **props):
    return {"op": op, "entity_kind": "node", "entity_id": eid,
            "payload": {"urn": f"urn:t:{eid}", "displayName": f"{eid} name", "entityType": "Dataset",
                        "properties": props}}


def _edge(eid, src, tgt, **props):
    return {"op": "create", "entity_kind": "edge", "entity_id": eid,
            "payload": {"edgeType": "FLOWS_TO", "sourceEntityId": src, "targetEntityId": tgt,
                        "properties": props}}


async def _graph(svc, **kw) -> str:
    return (await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws1",
                                   actor="u", **kw))["graph_id"]


async def _edits() -> None:
    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    gid = await _graph(svc)
    try:
        await svc.apply_ops(graph_id=gid, actor="u", ops=[_node("N", **_ODD)], allow_main=True)
        # A second write to the same head: its compare-and-swap reads the payload back.
        await svc.apply_ops(graph_id=gid, actor="u", allow_main=True, ops=[
            {"op": "update", "entity_kind": "node", "entity_id": "N",
             "payload": {"displayName": "renamed"}}])
        main = await svc.main_branch_id(gid)
        n = (await svc.materialize_state(graph_id=gid, branch_id=main))["nodes"]["N"]
        assert n["displayName"] == "renamed", n
    finally:
        await db.dispose_engine()


@_E2E
@pytest.mark.xfail(strict=True, reason="the compare-and-swap's pre-image is the hash of the payload "
                   "read back, not the hash the head stores: every attempt misses")
def test_a_second_edit_of_a_node_holding_such_numbers_lands():
    asyncio.run(_edits())


async def _reconciled(streamed: bool) -> list:
    from backend.app.services.versioning.projection import (
        FalkorProjector, make_falkor_graph_factory,
    )
    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    factory = make_falkor_graph_factory()
    name = f"gvt_numbers_{os.getpid()}_{os.urandom(3).hex()}"
    graph = await factory(name)
    gid = await _graph(svc, falkor_graph_name=name)
    proj = FalkorProjector(graph_client_factory=factory)
    saved = (config.PROJECTION_RECONCILE_STREAMED_ABOVE, config.PROJECTION_PAGE)
    if streamed:
        config.PROJECTION_RECONCILE_STREAMED_ABOVE, config.PROJECTION_PAGE = 0, 2
    else:
        config.PROJECTION_RECONCILE_STREAMED_ABOVE = 10 ** 9
    try:
        d = await svc.open_draft(graph_id=gid, owner="u")
        await svc.apply_ops(graph_id=gid, branch_id=d, actor="u", ops=[
            _node("A", **_ODD), _node("B", plain=1), _node("C", plain=2),
            _edge("E1", "A", "B", **_ODD), _edge("E2", "B", "C", plain=3)])
        await svc.publish(graph_id=gid, branch_id=d, actor="u", message="seeded")
        assert not (await proj.project_graph(gid)).get("verify_error")
        # FalkorDB loses the node and the relationship holding the numbers: a reconcile writes
        # them back, and a reconcile of what is then right writes nothing, every time.
        await graph.query("MATCH (n:Dataset {urn: 'urn:t:A'}) DETACH DELETE n")
        applied = []
        for _ in range(3):
            async with db.graphver_session() as s, s.begin():
                (await s.get(ProjectionStateORM, gid)).projected_commit_seq = 0
            out = await proj.project_graph(gid)
            assert not out.get("verify_error"), out
            applied.append(out["applied"])
        return applied
    finally:
        config.PROJECTION_RECONCILE_STREAMED_ABOVE, config.PROJECTION_PAGE = saved
        try:
            await graph.delete()
        except Exception:
            pass
        await db.dispose_engine()


@_LIVE
@pytest.mark.integration
@pytest.mark.parametrize("streamed", [False, True], ids=["in_place", "streamed"])
def test_a_reconcile_of_a_seeded_key_writes_nothing(streamed):
    healed, *again = asyncio.run(_reconciled(streamed))
    assert healed >= 2 and again == [0, 0], (healed, again)
