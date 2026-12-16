"""LIVE: a FalkorDB copy that serves nobody is loaded from Postgres in bulk (``bulk_load``).

A key that holds only a graph's empty first version, or nothing readers read (a first load, a
reload, a rebuild of a key nobody reads), is filled in one go: ``main``'s live heads read in one
Postgres snapshot and written with ``GRAPH.BULK`` (or Cypher ``CREATE``), instead of merged a batch
at a time. Pinned here, on a real FalkorDB:

* B1 — a key at genesis, with the whole graph in the next version: one pass of the worker's
  projector loads it in bulk and serves it from FalkorDB, its urn indexes made.
* B2 — what the load writes is what the merge writes, entity by entity, on varied data: native
  and stored properties, arrays, big and negative numbers, unicode, empty strings, nulls,
  containment and lineage, an updated entity at its last version, deleted entities absent.
* B3 — FalkorDB refuses ``GRAPH.BULK``: under ``bulk_then_cypher`` Cypher loads the same key;
  under ``bulk`` the pass merges as before and says why; ``cypher`` never sends ``GRAPH.BULK``;
  ``merge`` merges as before.
* B4 — a load that fails after its first call leaves no key behind, and the next pass loads it.
* B5 — a version published while the load reads lands with the next pass, as a normal catch-up.
* B6 — a rebuild of a key that serves readers, with no room for a second copy beside it, is made
  in place, as before, and nothing loads (with room it is loaded in bulk beside it and switched
  to: ``test_bulk_reload_live`` R9).
* B7 — a merge of the whole version already under way (from before this release) is dropped for
  a load; a merge that a refused load started is resumed, not dropped and started again.
* B8 — a projector that doesn't load in bulk (a web process's) merges as before.
* B9 — a rebuild of a graph that reads Keep serving, switch when ready is loaded in bulk into a
  key of its own beside the serving one, which serves its version untouched until the switch.
* B10 — one load at a time in a process: a pass that would load while another graph's load runs
  writes nothing, isn't counted a failure, and is asked again shortly; it loads once that's done.
* B11 — a rebuild built beside waits the same way, and says so, while its serving key serves.
* B12 — a graph loaded again after it was unloaded is loaded in bulk, and stays ``rehydrating``
  until its summaries are there, as after a merge.

Needs ``GRAPHVER_E2E=1``, Postgres and a real FalkorDB (``FALKORDB_HOST`` / ``FALKORDB_PORT``).
"""
import asyncio
import json
import os
from datetime import datetime, timezone

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError, ResponseError
from sqlalchemy import func

from backend.app.providers.falkordb_connection import graph_clients
from backend.app.services.versioning import bulk_load, config, db, models
from backend.app.services.versioning.models import ProjectionStateORM
from backend.app.services.versioning.projection import (
    FalkorProjector,
    _read_cursor,
    make_falkor_graph_factory,
    read_projection_marker,
)
from backend.app.services.versioning.reconcile import falkor_counts
from backend.app.services.versioning.service import GraphVersioningService, serving_seq
from backend.tests.integration.test_projection_builds_e2e import builds_on  # noqa: F401
from backend.tests.integration.test_versioning_projection import _edge, _edit_publish, _node


def _falkordb_available() -> bool:
    try:
        import redis
        c = redis.Redis(host=os.getenv("FALKORDB_HOST", "localhost"),
                        port=int(os.getenv("FALKORDB_PORT", "6379")), socket_connect_timeout=2)
        return c.ping() is True
    except Exception:
        return False


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not (os.getenv("GRAPHVER_E2E") and _falkordb_available()),
                       reason="set GRAPHVER_E2E=1 + live Postgres + a real FalkorDB to run"),
]


# ── fixtures ────────────────────────────────────────────────────────────────────────────────────
def _create(kind: str, eid: str, payload: dict) -> dict:
    return {"op": "create", "entity_kind": kind, "entity_id": eid, "payload": payload}


def _varied() -> list:
    """Two commits of varied data: the second deletes what the first made only to delete."""
    def node(eid, name, etype, props=None, urn=None):
        p = _node(name, props, etype)
        if urn:
            p["urn"] = urn
        return _create("node", eid, p)

    def edge(eid, src, tgt, etype, props=None, confidence=None):
        p = _edge(src, tgt, etype)
        if props is not None:
            p["properties"] = props
        if confidence is not None:
            p["confidence"] = confidence
        return _create("edge", eid, p)

    first = [
        node("d1", "Sales", "Domain", {"owner": "team-a", "tier": 1}),
        node("t1", "orders", "Table",
             {"rows": 2 ** 62, "ratio": -0.5, "pii": True, "tags": ["a", "b"],
              "nested": {"k": [1, {"x": 2}]}}, urn="urn:li:dataset:(orders)"),
        node("t2", "Zürich ☃ 東京", "Table",
             {"empty": "", "gone": None, "neg": -(2 ** 62), "mixed": [1, "a", None]}),
        node("c1", "id", "Column", {"type": "int", "nullable": False}),
        node("c2", "amount", "Column", {"type": "decimal", "precision": 18.0}),
        node("x1", "scratch", "Dataset", {"temp": True}),
        edge("e1", "d1", "t1", "CONTAINS"),
        edge("e2", "t1", "c1", "CONTAINS"),
        edge("e3", "t1", "c2", "CONTAINS"),
        edge("e4", "t1", "t2", "FLOWS_TO", {"job": "etl", "weights": [1.5, 2.5]}, confidence=0.9),
        edge("e6", "c1", "c2", "DERIVED_FROM", {"expr": "id * 2", "meta": {"by": "dbt"}}),
        edge("e7", "x1", "t1", "FLOWS_TO"),
    ]
    second = [
        {"op": "delete", "entity_kind": "edge", "entity_id": "e7"},
        {"op": "delete", "entity_kind": "node", "entity_id": "x1"},
        {"op": "update", "entity_kind": "node", "entity_id": "c2",
         "payload": _node("amount", {"type": "decimal", "precision": 20.0}, "Column")},
    ]
    return [first, second]


def _bulky(n: int) -> list:
    """One commit of ``n`` nodes in a chain of lineage."""
    ops = [_create("node", f"n{i:05d}", _node(f"node {i}", {"i": i}, "Dataset")) for i in range(n)]
    ops += [_create("edge", f"l{i:05d}", _edge(f"n{i:05d}", f"n{i + 1:05d}", "FLOWS_TO"))
            for i in range(n - 1)]
    return [ops]


async def _ps(gid: str):
    async with db.graphver_session() as s:
        return await s.get(ProjectionStateORM, gid)


def _bulk_projector(factory) -> FalkorProjector:
    """The worker's projector: it loads a copy that serves nobody in bulk."""
    return FalkorProjector(graph_client_factory=factory, bulk_loads=True)


async def _new_graph(svc, name: str) -> str:
    return (await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(),
                                   workspace_id="ws_bulk", actor="a", falkor_graph_name=name,
                                   owns_falkor_graph=True))["graph_id"]


async def _at_genesis(svc, factory, name: str, commits: list) -> str:
    """A graph whose key holds its empty first version (seq 1), with ``commits`` published after
    it: the state of a graph whose whole content arrived in one import after it was made."""
    gid = await _new_graph(svc, name)
    assert (await FalkorProjector(graph_client_factory=factory).project_graph(gid))["projected"] == 1
    for i, ops in enumerate(commits):
        await _edit_publish(svc, gid, "a", ops, f"commit {i + 2}")
    return gid


async def _dump(graph) -> tuple:
    """Every entity the key holds, as comparable text: nodes by label and properties,
    relationships by type, ends and properties. Bookkeeping and summaries left out."""
    nodes = (await graph.query("MATCH (n) WHERE NOT labels(n)[0] STARTS WITH '_' "
                               "RETURN labels(n), properties(n)")).result_set
    rels = (await graph.query("MATCH (a)-[r]->(b) WHERE type(r) <> 'AGGREGATED' "
                              "RETURN type(r), a.entityId, b.entityId, properties(r)")).result_set

    def norm(rows):
        return sorted(json.dumps(r, sort_keys=True, default=repr) for r in rows)
    return norm(nodes), norm(rels)


async def _urn_indexed(graph) -> set:
    rows = (await graph.query("CALL db.indexes()")).result_set or []
    return {row[0] for row in rows if "urn" in (row[1] or [])}


async def _exists(name: str) -> bool:
    import redis.asyncio as aioredis
    r = aioredis.Redis(host=os.getenv("FALKORDB_HOST", "localhost"),
                       port=int(os.getenv("FALKORDB_PORT", "6379")))
    try:
        return bool(await r.exists(name))
    finally:
        await r.aclose()


class _Sends:
    """Wraps every ``GRAPH.BULK`` a load sends: counts loads and calls, and refuses or fails the
    calls a test says."""

    def __init__(self, monkeypatch, *, refuse: bool = False, fail_on_call: int = 0):
        self.loads = self.calls = 0
        sends = self
        real = bulk_load._BulkSink.__init__

        class Client:
            def __init__(self, inner):
                self._inner = inner

            def __getattr__(self, item):
                return getattr(self._inner, item)

            async def execute_command(self, *args, **kwargs):
                if args and args[0] == "GRAPH.BULK":
                    sends.calls += 1
                    if refuse:
                        raise ResponseError("unknown command 'GRAPH.BULK', with args beginning with")
                    if fail_on_call and sends.calls == fail_on_call:
                        raise RedisConnectionError("Connection closed by server.")
                return await self._inner.execute_command(*args, **kwargs)

        def init(sink, client, name, *args, **kwargs):
            sends.loads += 1
            real(sink, Client(client), name, *args, **kwargs)

        monkeypatch.setattr(bulk_load._BulkSink, "__init__", init)


async def _live(run, *names) -> None:
    """Run ``run`` on fresh FalkorDB keys ``names``; delete them and close what it opened after."""
    await models.create_schema_and_partitions()
    factory = make_falkor_graph_factory()
    graphs = [await factory(n) for n in names]
    try:
        await run(GraphVersioningService(), factory, *graphs)
    finally:
        for g in graphs:
            try:
                await g.delete()
            except Exception:
                pass                    # cleanup only: the graph may be gone already
        await graph_clients().aclose()      # the factory's pools are bound to this loop
        await db.dispose_engine()


def _names(n: int) -> list:
    tag = f"{os.getpid()}_{os.urandom(3).hex()}"
    return [f"gvt_bulk_{tag}_{i}" for i in range(n)]


# ── B1 ──────────────────────────────────────────────────────────────────────────────────────────
def test_a_key_at_genesis_is_loaded_in_bulk_and_serves_the_graph():
    async def run(svc, factory, graph):
        gid = await _at_genesis(svc, factory, graph.name, _varied())
        head = 3
        res = await _bulk_projector(factory).project_graph(gid)
        assert res["projected"] == head and res.get("load", {}).get("method") == "bulk", res
        assert res["load"]["nodes"] == 5 and res["load"]["edges"] == 5, res["load"]
        ps = await _ps(gid)
        assert (ps.projected_commit_seq, ps.served_commit_seq, ps.status, ps.last_error) == \
            (head, head, "idle", None), (ps.projected_commit_seq, ps.served_commit_seq, ps.status,
                                         ps.last_error)
        assert serving_seq(ps.projected_commit_seq, head, ps.status, ps.served_commit_seq) == head
        assert await read_projection_marker(graph) == (True, head)
        assert await falkor_counts(graph) == (5, 5)
        assert {"Domain", "Table", "Column"} <= await _urn_indexed(graph)

    asyncio.run(_live(run, *_names(1)))


# ── B2 ──────────────────────────────────────────────────────────────────────────────────────────
def test_the_load_writes_what_the_merge_writes():
    async def run(svc, factory, loaded, seeded, windowed):
        merge = FalkorProjector(graph_client_factory=factory)
        # Loaded: a key at genesis, then the whole graph, loaded in bulk.
        a = await _at_genesis(svc, factory, loaded.name, _varied())
        assert (await _bulk_projector(factory).project_graph(a))["load"]["method"] == "bulk"
        # Seeded: the whole graph merged into a new key in one full pass.
        b = await _new_graph(svc, seeded.name)
        for i, ops in enumerate(_varied()):
            await _edit_publish(svc, b, "a", ops, f"commit {i + 2}")
        res = await merge.project_graph(b)
        assert res["projected"] == 3 and "load" not in res, res
        # Windowed: a key at genesis, then the whole graph merged as one window.
        c = await _at_genesis(svc, factory, windowed.name, _varied())
        res = await merge.project_graph(c)
        assert res["projected"] == 3 and "load" not in res, res

        want = await _dump(seeded)
        assert await _dump(loaded) == want
        assert await _dump(windowed) == want

    asyncio.run(_live(run, *_names(3)))


# ── B3 ──────────────────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("method", ["bulk_then_cypher", "bulk", "cypher", "merge"])
def test_each_load_method_when_falkordb_refuses_graph_bulk(method, monkeypatch, settings_world):
    settings_world.set("updates.loadMethod", "platform", "", method)
    sends = _Sends(monkeypatch, refuse=True)

    async def run(svc, factory, graph, reference):
        gid = await _at_genesis(svc, factory, graph.name, _varied())
        res = await _bulk_projector(factory).project_graph(gid)
        assert res["projected"] == 3, res
        ps = await _ps(gid)
        if method == "bulk_then_cypher":
            assert res["load"]["method"] == "cypher" and "GRAPH.BULK" in res["load"]["fallback"]
            assert sends.loads == 1 and ps.last_error is None, (sends.loads, ps.last_error)
        elif method == "bulk":
            assert res["load"]["method"] == "bulk" and "GRAPH.BULK" in res["load"]["refused"]
            assert "GRAPH.BULK" in (ps.last_error or ""), ps.last_error
        elif method == "cypher":
            assert res["load"]["method"] == "cypher" and sends.loads == 0, (res, sends.loads)
        else:
            assert "load" not in res and sends.loads == 0, (res, sends.loads)
        assert not await _read_cursor(graph)
        ref = await _new_graph(svc, reference.name)
        for i, ops in enumerate(_varied()):
            await _edit_publish(svc, ref, "a", ops, f"commit {i + 2}")
        await FalkorProjector(graph_client_factory=factory).project_graph(ref)
        assert await _dump(graph) == await _dump(reference)

    asyncio.run(_live(run, *_names(2)))


# ── B4 ──────────────────────────────────────────────────────────────────────────────────────────
def test_a_load_that_fails_part_way_leaves_no_key_and_the_next_pass_loads(monkeypatch):
    monkeypatch.setattr(bulk_load, "BULK_CALL_BYTES", 256)        # many small calls
    sends = _Sends(monkeypatch, fail_on_call=2)

    async def run(svc, factory, graph):
        gid = await _at_genesis(svc, factory, graph.name, _bulky(40))
        proj = _bulk_projector(factory)
        with pytest.raises(RedisConnectionError):
            await proj.project_graph(gid)
        assert sends.calls == 2
        assert not await _exists(graph.name)                         # nothing half-written
        ps = await _ps(gid)
        assert ps.projected_commit_seq == 1 and ps.failed_attempts == 1, ps.failed_attempts
        assert "Connection closed" in (ps.last_error or ""), ps.last_error
        assert serving_seq(ps.projected_commit_seq, 2, ps.status, ps.served_commit_seq) is None
        res = await proj.project_graph(gid)
        assert res["projected"] == 2 and res["load"]["method"] == "bulk", res
        assert await falkor_counts(graph) == (40, 39)

    asyncio.run(_live(run, *_names(1)))


# ── B5 ──────────────────────────────────────────────────────────────────────────────────────────
def test_a_version_published_during_the_load_lands_with_the_next_pass(monkeypatch):
    async def run(svc, factory, graph):
        gid = await _at_genesis(svc, factory, graph.name, _varied())
        real, published = bulk_load._edge_pages, []

        async def edge_pages(conn, graph_id, main_id, *, ends):
            if not published:                     # once the load's snapshot holds version 3
                published.append(True)
                await _edit_publish(svc, gid, "a",
                                    [_create("node", "late", _node("late", None, "Dataset"))],
                                    "late")
            async for rows in real(conn, graph_id, main_id, ends=ends):
                yield rows
        monkeypatch.setattr(bulk_load, "_edge_pages", edge_pages)
        proj = _bulk_projector(factory)
        res = await proj.project_graph(gid)
        assert res["projected"] == 3 and res["load"]["seq"] == 3, res
        assert await falkor_counts(graph) == (5, 5)
        res = await proj.project_graph(gid)
        assert res["projected"] == 4 and "load" not in res, res      # a normal catch-up
        assert await falkor_counts(graph) == (6, 5)

    asyncio.run(_live(run, *_names(1)))


# ── B6 ──────────────────────────────────────────────────────────────────────────────────────────
def test_a_rebuild_of_a_key_that_serves_readers_with_no_room_beside_it_is_made_in_place(
        monkeypatch):
    from backend.app.services.versioning import residency
    from backend.app.services.versioning.residency import Admitted

    sends = _Sends(monkeypatch)

    async def no_room(graph_id, provider, taken, record, key=None):
        return Admitted(False, "node1", 1 << 30, "capacity"), None
    monkeypatch.setattr(residency, "admit_build_seed", no_room)

    async def run(svc, factory, graph):
        gid = await _at_genesis(svc, factory, graph.name, _varied())
        proj = _bulk_projector(factory)
        assert (await proj.project_graph(gid))["load"]["method"] == "bulk"
        assert sends.loads == 1
        assert await svc.request_projection_rebuild(gid)
        await proj.project_graph(gid)                 # no room for a copy beside it: dropped
        ps = await _ps(gid)
        # Readers keep the version the key holds while it is rebuilt in place.
        assert ps.candidate_state is None, ps.candidate_state
        assert ps.projected_commit_seq == 0 and ps.served_commit_seq == 3
        assert serving_seq(0, 3, ps.status, ps.served_commit_seq) == 3
        res = await proj.project_graph(gid)
        assert res["projected"] == 3 and "load" not in res, res
        assert sends.loads == 1                                        # nothing loaded
        assert await falkor_counts(graph) == (5, 5)

    asyncio.run(_live(run, *_names(1)))


# ── B7 ──────────────────────────────────────────────────────────────────────────────────────────
def test_a_merge_of_the_whole_version_under_way_is_dropped_for_a_load(monkeypatch):
    async def run(svc, factory, graph):
        gid = await _at_genesis(svc, factory, graph.name, _bulky(30))
        # A merge from before this release: the window paged, stopped after its first page.
        monkeypatch.setattr(config, "PROJECTION_PAGED_ABOVE", 2)
        monkeypatch.setattr(config, "PROJECTION_PAGE", 5)
        monkeypatch.setattr(config, "PROJECTION_PASS_MAX_SECS", 1e-6)
        res = await FalkorProjector(graph_client_factory=factory).project_graph(gid)
        assert res.get("partial") and "load" not in res, res
        found = await _read_cursor(graph)
        assert found is not None and found[0] == 1, found
        monkeypatch.setattr(config, "PROJECTION_PASS_MAX_SECS", 900)
        res = await _bulk_projector(factory).project_graph(gid)
        assert res["projected"] == 2 and res["load"]["method"] == "bulk", res
        assert await _read_cursor(graph) is None
        assert await falkor_counts(graph) == (30, 29)

    asyncio.run(_live(run, *_names(1)))


def test_a_merge_a_refused_load_started_is_resumed_not_started_again(monkeypatch, settings_world):
    settings_world.set("updates.loadMethod", "platform", "", "bulk")
    sends = _Sends(monkeypatch, refuse=True)

    async def run(svc, factory, graph):
        gid = await _at_genesis(svc, factory, graph.name, _bulky(30))
        # The merge the refusal falls back to is streamed a page at a time, one page per pass.
        monkeypatch.setattr(config, "PROJECTION_RECONCILE_STREAMED_ABOVE", 2)
        monkeypatch.setattr(config, "PROJECTION_PAGE", 5)
        monkeypatch.setattr(config, "PROJECTION_PASS_MAX_SECS", 1e-6)
        proj = _bulk_projector(factory)
        res = await proj.project_graph(gid)
        assert res.get("partial") and "GRAPH.BULK" in res["load"]["refused"], res
        passes = 1
        while res.get("partial"):
            passes += 1
            assert passes < 40, "the merge never finished"
            res = await proj.project_graph(gid)
        assert passes > 2, passes                      # it went on over several passes ...
        assert sends.loads == 1, sends.loads           # ... none of which tried to load again
        assert res["projected"] == 2, res
        assert await falkor_counts(graph) == (30, 29)

    asyncio.run(_live(run, *_names(1)))


# ── B8 ──────────────────────────────────────────────────────────────────────────────────────────
def test_a_projector_that_does_not_load_in_bulk_merges_as_before(monkeypatch):
    sends = _Sends(monkeypatch)

    async def run(svc, factory, graph):
        gid = await _at_genesis(svc, factory, graph.name, _varied())
        res = await FalkorProjector(graph_client_factory=factory).project_graph(gid)
        assert res["projected"] == 3 and "load" not in res and sends.loads == 0, res
        assert await falkor_counts(graph) == (5, 5)

    asyncio.run(_live(run, *_names(1)))


# ── B9 ──────────────────────────────────────────────────────────────────────────────────────────
def test_a_rebuild_built_beside_is_loaded_in_bulk_while_the_serving_key_serves(
        builds_on, monkeypatch):  # noqa: F811 — a fixture
    """New-version builds on, the graph reading Keep serving, switch when ready, and rebuilds built
    beside (``builds_on``): the rebuild's key is loaded in bulk at the head, the serving key keeps
    serving its version untouched, then one switch and the new key holds what it held."""
    sends = _Sends(monkeypatch)

    async def run(svc, factory, graph):
        gid = await _at_genesis(svc, factory, graph.name, _varied())
        assert (await FalkorProjector(graph_client_factory=factory).project_graph(gid)
                )["projected"] == 3                    # served from FalkorDB, merged as before
        found, _before = await svc.set_read_mode(gid, "beside")
        assert found
        before = await _dump(graph)
        proj = _bulk_projector(factory)
        built = None
        try:
            assert await svc.request_projection_rebuild(gid)
            ps = await _ps(gid)
            assert (ps.candidate_state["reason"], ps.candidate_state["mode"]) == ("rebuild",
                                                                                  "reseed")
            await proj.project_graph(gid)               # the build's key, loaded in bulk
            ps = await _ps(gid)
            built = ps.candidate_graph_name
            assert built and built != graph.name, built
            assert (sends.loads, ps.candidate_state["step"], ps.candidate_state["seedSeq"]) == (
                1, "catching_up", 3), (sends.loads, ps.candidate_state)
            assert sends.calls >= 1
            assert (ps.falkor_graph_name, ps.served_commit_seq) == (graph.name, 3)
            assert await _dump(graph) == before, "the serving key is never written"
            await proj.project_graph(gid)               # checked, then switched to
            ps = await _ps(gid)
            assert (ps.falkor_graph_name, ps.projected_commit_seq, ps.served_commit_seq,
                    ps.candidate_state) == (built, 3, 3, None)
            assert await _dump(await factory(built)) == before
            assert sends.loads == 1, "the switch loads nothing more"
        finally:
            if built:
                try:
                    await (await factory(built)).delete()
                except Exception:
                    pass                # cleanup only: the build's key may be gone already

    asyncio.run(_live(run, *_names(1)))


def _held_load(monkeypatch, graph_id_of):
    """Hold the load of the graph ``graph_id_of()`` names at its relationships, until ``go`` is set:
    the process's one load running. Returns ``(inside, go)``."""
    real = bulk_load._edge_pages
    inside, go = asyncio.Event(), asyncio.Event()

    async def edge_pages(conn, graph_id, main_id, *, ends):
        if graph_id == graph_id_of():
            inside.set()
            await go.wait()
        async for rows in real(conn, graph_id, main_id, ends=ends):
            yield rows
    monkeypatch.setattr(bulk_load, "_edge_pages", edge_pages)
    return inside, go


# ── B10 ─────────────────────────────────────────────────────────────────────────────────────────
def test_a_second_load_waits_for_the_one_running_and_is_not_a_failure(monkeypatch):
    """One load at a time in a process: a pass that would load while another graph's load runs
    writes nothing, isn't counted a failed pass, and is asked again shortly (its retry time); once
    that load is done, its next pass loads."""
    graphs: dict = {}
    inside, go = _held_load(monkeypatch, lambda: graphs.get("first"))

    async def run(svc, factory, first, second):
        graphs["first"] = await _at_genesis(svc, factory, first.name, _varied())
        other = await _at_genesis(svc, factory, second.name, _varied())
        proj = _bulk_projector(factory)
        loading = asyncio.ensure_future(proj.project_graph(graphs["first"]))
        try:
            await asyncio.wait_for(inside.wait(), 60)
            res = await proj.project_graph(other)
            assert (res.get("skipped"), res["projected"], "load" in res) == (
                "load_waiting", 1, False), res
            ps = await _ps(other)
            assert (ps.projected_commit_seq, ps.status, ps.failed_attempts, ps.last_error) == (
                1, "idle", 0, None)
            assert ps.next_retry_at == res["retryAt"]
            assert ps.next_retry_at > datetime.now(timezone.utc).isoformat()
            assert await falkor_counts(second) == (0, 0), "its key is left as it was"
        finally:
            go.set()
        res = await loading
        assert res["projected"] == 3 and res["load"]["method"] == "bulk", res
        res = await proj.project_graph(other)
        assert res["projected"] == 3 and res["load"]["method"] == "bulk", res
        assert await falkor_counts(second) == (5, 5)

    asyncio.run(_live(run, *_names(2)))


# ── B11 ─────────────────────────────────────────────────────────────────────────────────────────
def test_a_build_beside_waits_for_the_load_running(builds_on, monkeypatch):  # noqa: F811 — a fixture
    """A rebuild built beside its serving key waits the same way for the load another graph runs in
    the process: the build waits, says so, and loads once that load is done. The serving key
    serves its version untouched throughout."""
    from backend.app.services.versioning import projection

    monkeypatch.setattr(projection, "_LOAD_WAIT_SECS", 0)     # asked again at once, once free
    sends = _Sends(monkeypatch)
    graphs: dict = {}
    inside, go = _held_load(monkeypatch, lambda: graphs.get("first"))

    async def run(svc, factory, first, second):
        graphs["first"] = await _at_genesis(svc, factory, first.name, _varied())
        other = await _at_genesis(svc, factory, second.name, _varied())
        assert (await FalkorProjector(graph_client_factory=factory).project_graph(other)
                )["projected"] == 3
        found, _before = await svc.set_read_mode(other, "beside")
        assert found
        before = await _dump(second)
        proj = _bulk_projector(factory)
        built = None
        loading = asyncio.ensure_future(proj.project_graph(graphs["first"]))
        try:
            await asyncio.wait_for(inside.wait(), 60)
            assert await svc.request_projection_rebuild(other)
            res = await proj.project_graph(other)
            assert res.get("skipped") == "build_waiting" and res.get("retryAt") is not None, res
            ps = await _ps(other)
            built = ps.candidate_graph_name
            assert ps.candidate_state["step"] == "seeding" and ps.candidate_state.get("waiting"), (
                ps.candidate_state)
            assert sends.loads == 1, "only the first graph's load runs"
            go.set()
            assert (await loading)["projected"] == 3
            await proj.project_graph(other)               # the build's key, loaded in bulk now
            ps = await _ps(other)
            assert (sends.loads, ps.candidate_state["step"], ps.candidate_state.get("waiting")) == (
                2, "catching_up", None), ps.candidate_state
            assert (ps.falkor_graph_name, ps.served_commit_seq) == (second.name, 3)
            assert await _dump(second) == before, "the serving key is never written"
        finally:
            go.set()
            if built:
                try:
                    await (await factory(built)).delete()
                except Exception:
                    pass                # cleanup only: the build's key may be gone already

    asyncio.run(_live(run, *_names(2)))


# ── B12 ─────────────────────────────────────────────────────────────────────────────────────────
def test_a_graph_loaded_again_after_it_was_unloaded_is_loaded_in_bulk():
    """A graph out of FalkorDB whose load was admitted (doc 17 §12: a fresh key, ``rehydrating`` at
    watermark 0, nothing served): the pass that is its load loads in bulk, what a merge would write,
    and the graph stays ``rehydrating`` until its summaries are there, as after a merge."""
    async def run(svc, factory, graph, fresh):
        gid = await _at_genesis(svc, factory, graph.name, _varied())
        assert (await FalkorProjector(graph_client_factory=factory).project_graph(gid)
                )["projected"] == 3                    # merged as before: what a load must equal
        before = await _dump(graph)
        async with db.graphver_session() as s:
            ps = await s.get(ProjectionStateORM, gid)
            ps.falkor_graph_name, ps.projected_commit_seq, ps.served_commit_seq = fresh.name, 0, None
            ps.status, ps.rehydrating_since = "rehydrating", func.now()
        res = await _bulk_projector(factory).project_graph(gid)
        assert res["projected"] == 3 and res["load"]["method"] == "bulk", res
        ps = await _ps(gid)
        assert (ps.status, ps.projected_commit_seq, ps.falkor_graph_name) == (
            "rehydrating", 3, fresh.name)
        assert await _dump(fresh) == before

    asyncio.run(_live(run, *_names(2)))


# ── B13 ─────────────────────────────────────────────────────────────────────────────────────────
def test_a_load_whose_indexes_cannot_be_made_leaves_no_key(monkeypatch):
    """The urn indexes are made after the load. One that can't be made fails the pass, and the
    loaded key goes with it rather than hold the graph's memory until the next pass."""
    from backend.app.services.versioning import projection

    real = projection.ensure_urn_indexes
    fail = [True]

    async def indexes(client, labels, **kwargs):
        if fail[0] and kwargs.get("wait"):
            raise RuntimeError("the index stayed under construction")
        return await real(client, labels, **kwargs)

    monkeypatch.setattr(projection, "ensure_urn_indexes", indexes)

    async def run(svc, factory, graph):
        gid = await _at_genesis(svc, factory, graph.name, _bulky(40))
        proj = _bulk_projector(factory)
        with pytest.raises(RuntimeError):
            await proj.project_graph(gid)
        assert not await _exists(graph.name)
        ps = await _ps(gid)
        assert (ps.projected_commit_seq, ps.failed_attempts) == (1, 1)
        fail[0] = False
        res = await proj.project_graph(gid)
        assert res["projected"] == 2 and res["load"]["method"] == "bulk", res
        assert await falkor_counts(graph) == (40, 39)

    asyncio.run(_live(run, *_names(1)))
