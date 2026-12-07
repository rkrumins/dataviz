"""A window's writes read what a node holds only when it may lose something — needs Postgres + a
real FalkorDB.

``n += nativeProps`` only adds, so before an update the projector used to read every node's keys
to null the ones the payload lost: one read per written chunk, for every update of a round trip
that changes values and keeps every key. It now reads only the nodes and relationships whose
names it may hold (as of the window's start natively, or in any version of the window, which a
pass that stopped part-way may have written) are not all written again natively. These hold the
landing to what Postgres says: a round trip reads nothing first and lands whole, a removed
property is still removed, one an interrupted pass wrote from a version since is removed by the
pass that finishes the window, and while statements are quarantined every update reads first.
"""
import asyncio
import os

import pytest
from sqlalchemy import text

from backend.app.services.versioning import db, models
from backend.app.services.versioning.models import ProjectionStateORM
from backend.app.services.versioning.projection import FalkorProjector, make_falkor_graph_factory
from backend.app.services.versioning.service import GraphVersioningService
from backend.common.property_patch import PROP_DELETE
from backend.tests.integration.test_versioning_falkor_live import _falkordb_available

pytestmark = [pytest.mark.integration, pytest.mark.skipif(
    not (os.getenv("GRAPHVER_E2E") and _falkordb_available()),
    reason="set GRAPHVER_E2E=1 + live Postgres + a real FalkorDB (FALKORDB_HOST/PORT) to run")]

N = 12


def _n(i, **props):
    return {"op": "create", "entity_kind": "node", "entity_id": f"N{i}",
            "payload": {"urn": f"urn:N{i}", "entityType": "Dataset", "displayName": f"N{i}",
                        "properties": props}}


def _e(i, **props):
    return {"op": "create", "entity_kind": "edge", "entity_id": f"E{i}",
            "payload": {"edgeType": "FLOWS_TO", "sourceEntityId": f"N{i}",
                        "targetEntityId": f"N{i + 1}", "properties": props}}


def _u(eid, kind="node", **props):
    return {"op": "update", "entity_kind": kind, "entity_id": eid, "payload": {"properties": props}}


def _run(case, monkeypatch, *, owned=True, nested=True):
    """``case(svc, gid, graph, project, reads)`` on a new graph seeded with ``N`` nodes (with a
    nested property: ``nested``) and a chain of edges, and projected, into a key the platform owns
    (``owned``) or a customer's; ``reads`` lists the kind of each key read a pass makes."""
    reads = []
    laddered = FalkorProjector._laddered

    async def counted(self, client, kind, *args, **kwargs):
        if kind in ("node_keys", "edge_keys"):
            reads.append(kind)
        return await laddered(self, client, kind, *args, **kwargs)

    monkeypatch.setattr(FalkorProjector, "_laddered", counted)

    async def go():
        await models.create_schema_and_partitions()
        svc = GraphVersioningService()
        factory = make_falkor_graph_factory()
        name = f"gv_skim_{os.getpid()}_{os.urandom(3).hex()}"
        graph = await factory(name)
        proj = FalkorProjector(graph_client_factory=factory)

        async def project():
            reads.clear()
            res = await proj.project_graph(gid)
            assert res.get("verify_error") is None and not res.get("error"), res
            return res

        try:
            gid = (await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws1",
                                          actor="a", falkor_graph_name=name,
                                          owns_falkor_graph=owned))["graph_id"]
            await svc.apply_ops(graph_id=gid, actor="a", message="seed", ops=[
                *(_n(i, owner="team", rev=0, **({"meta": {"k": i}} if nested else {}))
                  for i in range(N)),
                *(_e(i, w=0) for i in range(N - 1))])
            await project()
            await case(svc, gid, graph, project, reads)
        finally:
            try:
                await graph.delete()
            except Exception:
                pass
            await db.dispose_engine()

    asyncio.run(go())


async def _props(graph, urn):
    res = await graph.query("MATCH (n {urn: $u}) RETURN properties(n)", {"u": urn})
    return res.result_set[0][0]


async def _rel_props(graph, eid):
    res = await graph.query("MATCH ()-[r]->() WHERE r.id = $e RETURN properties(r)", {"e": eid})
    return res.result_set[0][0]


def test_a_round_trip_that_keeps_every_key_reads_nothing_first_and_lands_whole(monkeypatch):
    async def case(svc, gid, graph, project, reads):
        await svc.apply_ops(graph_id=gid, actor="a", message="every value", ops=[
            *(_u(f"N{i}", rev=1, meta={"k": -i}) for i in range(N)),
            *(_u(f"E{i}", kind="edge", w=1) for i in range(N - 1))])
        await project()
        assert reads == []
        for i in range(N):
            p = await _props(graph, f"urn:N{i}")
            assert (p["owner"], p["rev"]) == ("team", 1) and "meta" not in p
            assert '"k": %d' % -i in p["propertiesRaw"]                    # the nested one, in the blob
        assert [(await _rel_props(graph, f"E{i}"))["w"] for i in range(N - 1)] == [1] * (N - 1)

        # A property removed is still removed, from the node and the relationship that lost it.
        await svc.apply_ops(graph_id=gid, actor="a", message="drop", ops=[
            _u("N3", owner=PROP_DELETE, rev=2), _u("E4", kind="edge", w=PROP_DELETE),
            _u("N5", rev=2)])
        await project()
        assert sorted(reads) == ["edge_keys", "node_keys"]
        assert "owner" not in await _props(graph, "urn:N3")
        assert (await _props(graph, "urn:N5"))["owner"] == "team"
        assert "w" not in await _rel_props(graph, "E4")
    _run(case, monkeypatch)


def test_on_a_customers_key_a_round_trip_reads_nothing_first_and_a_removal_still_lands(monkeypatch):
    """A customer's key strips only what history held before the window: a write whose every such
    name is written again natively reads nothing first; one that lost one reads, and strips it."""
    async def case(svc, gid, graph, project, reads):
        await svc.apply_ops(graph_id=gid, actor="a", message="every value", ops=[
            *(_u(f"N{i}", rev=1) for i in range(N)),
            *(_u(f"E{i}", kind="edge", w=1) for i in range(N - 1))])
        await project()
        assert reads == []
        assert [(await _props(graph, f"urn:N{i}"))["rev"] for i in range(N)] == [1] * N
        await graph.query("MATCH (n {urn: 'urn:N3'}) SET n.etl = 'theirs'")      # something else's
        await svc.apply_ops(graph_id=gid, actor="a", message="drop", ops=[
            _u("N3", owner=PROP_DELETE), _u("E4", kind="edge", w=PROP_DELETE), _u("N5", rev=2)])
        await project()
        assert sorted(reads) == ["edge_keys", "node_keys"]
        p = await _props(graph, "urn:N3")
        assert "owner" not in p and p["etl"] == "theirs"
        assert "w" not in await _rel_props(graph, "E4")
    _run(case, monkeypatch, owned=False, nested=False)


def test_what_an_interrupted_pass_wrote_from_a_later_version_is_removed_by_the_next(monkeypatch):
    async def case(svc, gid, graph, project, reads):
        # Main gains a property, then loses it, while the window that holds both is unprojected —
        # and a pass that stopped part-way had already written the version that had it.
        await svc.apply_ops(graph_id=gid, actor="a", message="gain", ops=[
            _u("N2", temp=1), _u("E2", kind="edge", temp=1)])
        await svc.apply_ops(graph_id=gid, actor="a", message="lose", ops=[
            _u("N2", temp=PROP_DELETE, rev=5), _u("E2", kind="edge", temp=PROP_DELETE, w=5)])
        await graph.query("MATCH (n {urn: 'urn:N2'}) SET n.temp = 1")
        await graph.query("MATCH ()-[r]->() WHERE r.id = 'E2' SET r.temp = 1")
        await project()
        assert sorted(reads) == ["edge_keys", "node_keys"]
        p, r = await _props(graph, "urn:N2"), await _rel_props(graph, "E2")
        assert "temp" not in p and p["rev"] == 5
        assert "temp" not in r and r["w"] == 5
    _run(case, monkeypatch)


def test_while_statements_are_quarantined_every_update_reads_first(monkeypatch):
    async def case(svc, gid, graph, project, reads):
        await svc.apply_ops(graph_id=gid, actor="a", message="every value", ops=[
            _u(f"N{i}", rev=1) for i in range(N)])
        async with db.graphver_session() as s:
            await s.execute(text(
                "INSERT INTO graphver.projection_quarantine (graph_id, statement, entity_key, "
                "entity_kind, cypher, params, attempts, first_at, last_at) VALUES (:g, 'node_merge', "
                "'urn:N1', 'node', 'RETURN 1', '{}'::jsonb, 1, 'now', 'now')"), {"g": gid})
            ps = await s.get(ProjectionStateORM, gid)
            ps.quarantine_next_at = "2000-01-01T00:00:00+00:00"
        await project()
        assert reads == ["node_keys"]
        assert [(await _props(graph, f"urn:N{i}"))["rev"] for i in range(N)] == [1] * N
        async with db.graphver_session() as s:                # it landed, and left the table
            assert (await s.get(ProjectionStateORM, gid)).quarantine_next_at is None
    _run(case, monkeypatch)


def test_what_history_never_held_goes_with_the_next_read_of_its_node(monkeypatch):
    """A node can hold what its names don't say: an older projector's leftovers. A write that
    reads nothing first (its names say it loses none) leaves them; the next write that reads the
    node, one that drops a property, removes them with it. Its identity source stays. A rebuild
    from history never holds them."""
    async def case(svc, gid, graph, project, reads):
        await graph.query("MATCH (n {urn: 'urn:N2'}) "
                          "SET n.legacy = 1, n.urnSource = 'extId', n.extId = 'X-2'")
        await svc.apply_ops(graph_id=gid, actor="a", message="a value", ops=[_u("N2", rev=1)])
        await project()
        assert reads == [] and (await _props(graph, "urn:N2"))["legacy"] == 1
        await svc.apply_ops(graph_id=gid, actor="a", message="drop", ops=[
            _u("N2", owner=PROP_DELETE)])
        await project()
        p = await _props(graph, "urn:N2")
        assert reads == ["node_keys"]
        assert "legacy" not in p and "owner" not in p and (p["rev"], p["extId"]) == (1, "X-2")
    _run(case, monkeypatch, nested=False)


def test_what_a_failed_read_left_goes_with_the_write_that_follows(monkeypatch):
    """The read of what a node or relationship holds fails at its floor: on a key the platform
    owns, the write that follows still removes the property it lost — it reports it."""
    async def case(svc, gid, graph, project, reads):
        laddered = FalkorProjector._laddered

        async def unreadable(self, client, kind, *args, **kwargs):
            if kind not in ("node_keys", "edge_keys"):
                return await laddered(self, client, kind, *args, **kwargs)
            reads.append(kind)
            for row in args[1]:                       # each row times out, alone, every time
                assert await kwargs["at_floor"](row, TimeoutError("Query timed out"))

        monkeypatch.setattr(FalkorProjector, "_laddered", unreadable)
        await svc.apply_ops(graph_id=gid, actor="a", message="drop", ops=[
            _u("N3", owner=PROP_DELETE), _u("E4", kind="edge", w=PROP_DELETE)])
        await project()
        assert sorted(reads) == ["edge_keys", "node_keys"]
        assert "owner" not in await _props(graph, "urn:N3")
        assert "w" not in await _rel_props(graph, "E4")
        assert (await _props(graph, "urn:N4"))["owner"] == "team"
    _run(case, monkeypatch)
