"""LIVE: a catch-up that changes enough of a graph reloads its FalkorDB copy in bulk, beside the one
serving readers, and switches to it; a smaller one is merged into the serving copy, as before.

``updates.bulkAbovePct`` and ``updates.bulkAboveItems`` (the platform's, a workspace's or a graph's
own values) say how much: a catch-up whose version rows reach both that share of the serving
copy's nodes and relationships and that many is reloaded. The head is loaded from Postgres in bulk
into a key beside the serving one (``bulk_load``), caught up with anything published meanwhile,
checked against Postgres and switched to; the serving key keeps serving the version it holds,
untouched, until then. Pinned here, on a real FalkorDB, with graphs of about 1,400 nodes and
relationships and the minimum at 1,000, the least the setting takes:

* R1 — over both, a graph read Keep serving, update in place: reloaded beside, readers kept on the
  version the serving key holds, a version published meanwhile caught up, then switched to; the new
  key holds what a merge writes; the old one is retired, not dropped at once.
* R2 — over the share, under the minimum: merged into the serving key, as before.
* R3 — over the minimum, under the share: merged, as before.
* R4 — a graph read Always the latest: reloaded beside too, its readers on Postgres until the
  switch, as while any catch-up runs.
* R5 — no room for a second copy on any node: merged into the serving key, as before.
* R6 — a workspace's value wins over the platform's, and a graph's own over both.
* R7 — Merge as before (``updates.loadMethod``): every catch-up merged, however large.
* R8 — a reload whose loads keep failing is tried again, then dropped, and the catch-up merged into
  the serving key, which serves its version untouched throughout.
* R9 — a rebuild of a key that serves readers is loaded in bulk beside it and switched to; readers
  keep its version meanwhile (with no room, it is made in place: ``test_bulk_load_live`` B6).
* R10 — a web process leaves a reload to the worker: a catch-up over the minimum isn't run inside a
  request, and a web pass leaves a reload that hasn't loaded yet as it is.
* R11 — Merge as before chosen before a reload has begun drops it: the catch-up is merged.
* R12 — a rebuild of a key that is gone (lost before liveness saw it): the reload's first step
  checks the key as liveness does, so its readers go to Postgres at once, not at the switch.

Needs ``GRAPHVER_E2E=1``, Postgres and a real FalkorDB (``FALKORDB_HOST`` / ``FALKORDB_PORT``).
"""
import asyncio
import os

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from backend.app.services.versioning import config, db, keymigrate, residency
from backend.app.services.versioning.models import GraphORM
from backend.app.services.versioning.projection import FalkorProjector
from backend.app.services.versioning.reconcile import falkor_counts
from backend.app.services.versioning.residency import Admitted
from backend.tests.integration.test_bulk_load_live import (
    _Sends,
    _bulk_projector,
    _bulky,
    _create,
    _dump,
    _falkordb_available,
    _live,
    _names,
    _new_graph,
    _ps,
)
from backend.tests.integration.test_versioning_projection import _edge, _edit_publish, _node

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not (os.getenv("GRAPHVER_E2E") and _falkordb_available()),
                       reason="set GRAPHVER_E2E=1 + live Postgres + a real FalkorDB to run"),
]

#: The chain every test starts from: 700 nodes and 699 relationships, 1,399 items.
_N = 700
#: What R1's catch-up leaves: 600 nodes updated, 200 added with a relationship each, the last 20
#: deleted with the relationship into each — 1,040 version rows, over 1,000 and over 30% of 1,399.
_BIG = {"update": 600, "add": 200, "drop": 20}
_AFTER_BIG = (_N - 20 + 200, _N - 1 - 20 + 200)


# ── fixtures ────────────────────────────────────────────────────────────────────────────────────
@pytest.fixture
def reload_world(monkeypatch, settings_world):
    """The minimum at 1,000 (the least ``updates.bulkAboveItems`` takes; the share at its default,
    30%), so these small graphs can cross it, and room for a second copy: the seed's admission
    (``residency.admit_build_seed``, which measures the nodes) answered here — a key of the graph's
    own beside the serving one, recorded while admitted, as the real one does — or none, while
    ``room["fits"]`` is False. The keys it gives are deleted after the test."""
    settings_world.set("updates.bulkAboveItems", "platform", "", 1000)
    room = {"fits": True, "keys": [], "asked": 0}

    async def admit(graph_id, provider, taken, record, key=None):
        room["asked"] += 1
        if not room["fits"]:
            return Admitted(False, "node1", 1 << 30, "capacity"), None
        if key is None:
            key = f"{(await _ps(graph_id)).falkor_graph_name}{keymigrate.BUILD_SUFFIX}9"
        room["keys"].append(key)
        return Admitted(True, "node1", None, None), key if await record(key, "node1") else None

    monkeypatch.setattr(residency, "admit_build_seed", admit)
    return room


def _run(run, room, n: int = 1) -> None:
    """``run`` on ``n`` fresh keys (``_live``), and every key built beside one deleted after."""
    async def wrapped(svc, factory, *graphs):
        try:
            await run(svc, factory, *graphs)
        finally:
            for key in room["keys"]:
                try:
                    await (await factory(key)).delete()
                except Exception:
                    pass                # cleanup only: the key may be gone already
    asyncio.run(_live(wrapped, *_names(n)))


def _changes(*, update: int, add: int = 0, drop: int = 0, n: int = _N) -> list:
    """One commit changing the chain of ``n``: its first ``update`` nodes updated, ``add`` nodes
    added with a relationship each into the chain, and its last ``drop`` nodes deleted with the
    relationship into each. ``update + 2 * add + 2 * drop`` version rows."""
    ops = [{"op": "update", "entity_kind": "node", "entity_id": f"n{i:05d}",
            "payload": _node(f"node {i}", {"i": i, "v": 2}, "Dataset")} for i in range(update)]
    ops += [_create("node", f"m{i:05d}", _node(f"new {i}", {"j": i}, "Dataset"))
            for i in range(add)]
    ops += [_create("edge", f"k{i:05d}", _edge(f"m{i:05d}", f"n{i:05d}", "FLOWS_TO"))
            for i in range(add)]
    for i in range(n - drop, n):
        ops += [{"op": "delete", "entity_kind": "edge", "entity_id": f"l{i - 1:05d}"},
                {"op": "delete", "entity_kind": "node", "entity_id": f"n{i:05d}"}]
    return ops


_ONE_MORE = [{"op": "update", "entity_kind": "node", "entity_id": "n00000",
              "payload": _node("node 0", {"i": 0, "v": 3}, "Dataset")}]


async def _serving(svc, factory, name: str, mode: str) -> str:
    """A graph whose key serves the chain (version 2), merged as before, read ``mode``."""
    gid = await _new_graph(svc, name)
    merge = FalkorProjector(graph_client_factory=factory)
    assert (await merge.project_graph(gid))["projected"] == 1
    await _edit_publish(svc, gid, "a", _bulky(_N)[0], "the chain")
    res = await merge.project_graph(gid)
    assert res["projected"] == 2 and "load" not in res, res
    found, _before = await svc.set_read_mode(gid, mode)
    assert found
    return gid


async def _source(gid: str) -> str:
    async with db.graphver_session() as s:
        return (await s.get(GraphORM, gid)).data_source_id


async def _served(svc, gid: str):
    """The version of main the graph's readers get from FalkorDB; None: they read Postgres."""
    return (await svc.projection_watermark(gid))["served"]


async def _until_switched(proj, gid: str, passes: int = 4) -> None:
    for _ in range(passes):
        if (await proj.project_graph(gid)).get("switched"):
            return
    raise AssertionError(f"not switched after {passes} passes: {(await _ps(gid)).candidate_state}")


async def _merged(svc, factory, gid: str, graph, sends, *, head: int = 3) -> None:
    """The catch-up was merged into the serving key, as before: no build, nothing loaded."""
    ps = await _ps(gid)
    assert (ps.falkor_graph_name, ps.projected_commit_seq, ps.served_commit_seq,
            ps.candidate_state) == (graph.name, head, head, None), (
        ps.falkor_graph_name, ps.projected_commit_seq, ps.candidate_state)
    assert sends.loads == 0
    assert await _served(svc, gid) == head


# ── R1 ──────────────────────────────────────────────────────────────────────────────────────────
def test_a_large_catch_up_is_reloaded_in_bulk_beside_and_switched_to(reload_world, monkeypatch):
    sends = _Sends(monkeypatch)

    async def run(svc, factory, graph, reference):
        gid = await _serving(svc, factory, graph.name, "in_place")
        before = await _dump(graph)
        await _edit_publish(svc, gid, "a", _changes(**_BIG), "a large change")
        proj = _bulk_projector(factory)
        await proj.project_graph(gid)                  # the head, loaded in bulk beside
        ps = await _ps(gid)
        state, built = ps.candidate_state, ps.candidate_graph_name
        assert state and (state["reason"], state["mode"], state["step"], state["seedSeq"]) == (
            "window", "bulk", "catching_up", 3), state
        assert built != graph.name and built in reload_world["keys"], built
        assert sends.loads == 1 and sends.calls >= 1, (sends.loads, sends.calls)
        # Its readers keep the version the serving key holds, which is never written.
        assert (ps.falkor_graph_name, ps.projected_commit_seq, ps.served_commit_seq) == (
            graph.name, 2, 2)
        assert await _served(svc, gid) == 2
        assert await _dump(graph) == before
        assert await falkor_counts(await factory(built)) == _AFTER_BIG
        # A version published meanwhile is caught up in the new key before the switch.
        await _edit_publish(svc, gid, "a", _ONE_MORE, "meanwhile")
        await _until_switched(proj, gid)
        ps = await _ps(gid)
        assert (ps.falkor_graph_name, ps.projected_commit_seq, ps.served_commit_seq,
                ps.candidate_state) == (built, 4, 4, None), (ps.falkor_graph_name,
                                                             ps.candidate_state)
        assert await _served(svc, gid) == 4
        assert sends.loads == 1, "the catch-up and the switch load nothing more"
        assert graph.name in {e.get("name") for e in (ps.retired_keys or [])}, ps.retired_keys
        assert await _dump(graph) == before, "retired as it was, for reads still under way"
        # What a merge writes: the same versions merged into another graph's key, as before.
        ref = await _serving(svc, factory, reference.name, "in_place")
        await _edit_publish(svc, ref, "a", _changes(**_BIG), "a large change")
        await _edit_publish(svc, ref, "a", _ONE_MORE, "meanwhile")
        assert (await FalkorProjector(graph_client_factory=factory).project_graph(ref)
                )["projected"] == 4
        assert await _dump(await factory(built)) == await _dump(reference)

    _run(run, reload_world, 2)


# ── R2 ──────────────────────────────────────────────────────────────────────────────────────────
def test_a_catch_up_over_the_share_but_under_the_minimum_is_merged(reload_world, monkeypatch):
    sends = _Sends(monkeypatch)

    async def run(svc, factory, graph):
        gid = await _serving(svc, factory, graph.name, "in_place")
        # 600 rows: over 30% of 1,399, under 1,000.
        await _edit_publish(svc, gid, "a", _changes(update=600), "a change")
        res = await _bulk_projector(factory).project_graph(gid)
        assert res["projected"] == 3 and "load" not in res, res
        await _merged(svc, factory, gid, graph, sends)
        assert reload_world["asked"] == 0, "no room was asked for"
        assert await falkor_counts(graph) == (_N, _N - 1)

    _run(run, reload_world)


# ── R3 ──────────────────────────────────────────────────────────────────────────────────────────
def test_a_catch_up_under_the_share_is_merged(reload_world, monkeypatch, settings_world):
    # 1,040 rows: over 1,000, under 90% of 1,399.
    settings_world.set("updates.bulkAbovePct", "platform", "", 90)
    sends = _Sends(monkeypatch)

    async def run(svc, factory, graph):
        gid = await _serving(svc, factory, graph.name, "in_place")
        await _edit_publish(svc, gid, "a", _changes(**_BIG), "a large change")
        res = await _bulk_projector(factory).project_graph(gid)
        assert res["projected"] == 3 and "load" not in res, res
        await _merged(svc, factory, gid, graph, sends)
        assert await falkor_counts(graph) == _AFTER_BIG

    _run(run, reload_world)


# ── R4 ──────────────────────────────────────────────────────────────────────────────────────────
def test_a_graph_read_always_the_latest_reads_postgres_until_the_switch(reload_world, monkeypatch):
    sends = _Sends(monkeypatch)

    async def run(svc, factory, graph):
        gid = await _serving(svc, factory, graph.name, "latest")
        before = await _dump(graph)
        await _edit_publish(svc, gid, "a", _changes(**_BIG), "a large change")
        proj = _bulk_projector(factory)
        await proj.project_graph(gid)
        ps = await _ps(gid)
        assert ps.candidate_state and ps.candidate_state["mode"] == "bulk", ps.candidate_state
        built = ps.candidate_graph_name
        assert await _served(svc, gid) is None, "the head only: read from Postgres meanwhile"
        assert await _dump(graph) == before
        await _until_switched(proj, gid)
        ps = await _ps(gid)
        assert (ps.falkor_graph_name, ps.projected_commit_seq) == (built, 3)
        assert await _served(svc, gid) == 3
        assert sends.loads == 1
        assert await falkor_counts(await factory(built)) == _AFTER_BIG

    _run(run, reload_world)


# ── R5 ──────────────────────────────────────────────────────────────────────────────────────────
def test_with_no_room_for_a_second_copy_the_catch_up_is_merged(reload_world, monkeypatch):
    reload_world["fits"] = False
    sends = _Sends(monkeypatch)

    async def run(svc, factory, graph):
        gid = await _serving(svc, factory, graph.name, "in_place")
        before = await _dump(graph)
        await _edit_publish(svc, gid, "a", _changes(**_BIG), "a large change")
        proj = _bulk_projector(factory)
        await proj.project_graph(gid)                  # no room: the reload is dropped
        ps = await _ps(gid)
        assert reload_world["asked"] == 1 and ps.candidate_state is None, ps.candidate_state
        assert (ps.projected_commit_seq, ps.served_commit_seq) == (2, 2)
        assert await _dump(graph) == before
        res = await proj.project_graph(gid)            # ... and the catch-up merged, as before
        assert res["projected"] == 3 and "load" not in res, res
        await _merged(svc, factory, gid, graph, sends)
        assert await falkor_counts(graph) == _AFTER_BIG

    _run(run, reload_world)


# ── R6 ──────────────────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("scope", ["workspace", "graph"])
def test_a_workspace_value_wins_over_the_platform_and_a_graph_value_over_both(
        scope, reload_world, monkeypatch, settings_world):
    """The platform reloads above 90%, which this catch-up isn't: the workspace's 30% reloads it.
    A graph whose own value is 90% under that workspace merges it."""
    settings_world.set("updates.bulkAbovePct", "platform", "", 90)
    settings_world.set("updates.bulkAbovePct", "workspace", "ws_bulk", 30)
    sends = _Sends(monkeypatch)

    async def run(svc, factory, graph):
        gid = await _serving(svc, factory, graph.name, "in_place")
        if scope == "graph":
            settings_world.set("updates.bulkAbovePct", "graph", await _source(gid), 90)
        await _edit_publish(svc, gid, "a", _changes(**_BIG), "a large change")
        res = await _bulk_projector(factory).project_graph(gid)
        ps = await _ps(gid)
        if scope == "workspace":
            assert ps.candidate_state and ps.candidate_state["mode"] == "bulk", (res, ps.candidate_state)
            assert sends.loads == 1
        else:
            assert res["projected"] == 3 and "load" not in res, res
            await _merged(svc, factory, gid, graph, sends)

    _run(run, reload_world)


# ── R7 ──────────────────────────────────────────────────────────────────────────────────────────
def test_merge_as_before_merges_every_catch_up(reload_world, monkeypatch, settings_world):
    settings_world.set("updates.loadMethod", "platform", "", "merge")
    sends = _Sends(monkeypatch)

    async def run(svc, factory, graph):
        gid = await _serving(svc, factory, graph.name, "in_place")
        await _edit_publish(svc, gid, "a", _changes(**_BIG), "a large change")
        res = await _bulk_projector(factory).project_graph(gid)
        assert res["projected"] == 3 and "load" not in res, res
        await _merged(svc, factory, gid, graph, sends)
        assert reload_world["asked"] == 0
        assert await falkor_counts(graph) == _AFTER_BIG

    _run(run, reload_world)


# ── R8 ──────────────────────────────────────────────────────────────────────────────────────────
def test_a_reload_whose_loads_keep_failing_is_dropped_and_the_catch_up_merged(
        reload_world, monkeypatch):
    """Each load fails (its node went away mid-load): the reload is tried again after its backoff,
    and once the loads have failed twice it is dropped and the catch-up merged into the serving key,
    which serves its version, untouched, until then."""
    monkeypatch.setattr(config, "PROJECTION_RETRY_BASE_SECS", 0)      # asked again at once
    tried = []

    async def load(self, *args, **kwargs):
        tried.append(args[1])
        raise RedisConnectionError("Connection closed by server.")
    monkeypatch.setattr(FalkorProjector, "_load", load)

    async def run(svc, factory, graph):
        gid = await _serving(svc, factory, graph.name, "in_place")
        before = await _dump(graph)
        await _edit_publish(svc, gid, "a", _changes(**_BIG), "a large change")
        proj = _bulk_projector(factory)
        for n in (1, 2):
            res = await proj.project_graph(gid)
            ps = await _ps(gid)
            assert res.get("build_error") and len(tried) == n, (res, tried)
            # Asked for room again after its backoff, its key made afresh.
            assert (ps.candidate_state["step"], ps.candidate_state["attempts"]) == ("queued", n)
            assert (ps.projected_commit_seq, ps.served_commit_seq) == (2, 2)
            assert await _served(svc, gid) == 2
            assert await _dump(graph) == before
        await proj.project_graph(gid)                  # loads failed twice: dropped
        ps = await _ps(gid)
        assert ps.candidate_state is None and len(tried) == 2, (ps.candidate_state, tried)
        res = await proj.project_graph(gid)            # ... and the catch-up merged
        assert res["projected"] == 3 and "load" not in res, res
        ps = await _ps(gid)
        assert (ps.falkor_graph_name, ps.projected_commit_seq, ps.served_commit_seq) == (
            graph.name, 3, 3)
        assert await falkor_counts(graph) == _AFTER_BIG

    _run(run, reload_world)


# ── R9 ──────────────────────────────────────────────────────────────────────────────────────────
def test_a_rebuild_of_a_key_that_serves_readers_is_loaded_in_bulk_beside_it(reload_world,
                                                                          monkeypatch):
    sends = _Sends(monkeypatch)

    async def run(svc, factory, graph):
        gid = await _serving(svc, factory, graph.name, "in_place")
        before = await _dump(graph)
        assert await svc.request_projection_rebuild(gid)
        ps = await _ps(gid)
        state = ps.candidate_state
        assert state and (state["reason"], state["mode"], state["step"]) == (
            "rebuild", "bulk", "queued"), state
        # Readers keep the version the key holds while it is rebuilt beside it.
        assert (ps.projected_commit_seq, ps.served_commit_seq) == (2, 2)
        assert await _served(svc, gid) == 2
        proj = _bulk_projector(factory)
        await proj.project_graph(gid)
        ps = await _ps(gid)
        built = ps.candidate_graph_name
        assert (sends.loads, ps.candidate_state["step"], ps.candidate_state["seedSeq"]) == (
            1, "catching_up", 2), ps.candidate_state
        assert await _dump(graph) == before
        await _until_switched(proj, gid)
        ps = await _ps(gid)
        assert (ps.falkor_graph_name, ps.projected_commit_seq, ps.served_commit_seq) == (
            built, 2, 2)
        assert await _dump(await factory(built)) == before
        assert sends.loads == 1

    _run(run, reload_world)


# ── R10 ─────────────────────────────────────────────────────────────────────────────────────────
def test_a_web_process_leaves_a_reload_to_the_worker(reload_world, monkeypatch):
    sends = _Sends(monkeypatch)

    async def run(svc, factory, graph):
        gid = await _serving(svc, factory, graph.name, "in_place")
        web = FalkorProjector(graph_client_factory=factory)       # a web process's: no loads
        # A catch-up over the minimum isn't run inside a request (``project_now``).
        await _edit_publish(svc, gid, "a", _changes(update=300), "a change")
        assert await web.fits_inline(gid)                         # 300 rows: under it
        await _edit_publish(svc, gid, "a", _changes(update=0, add=350), "a larger change")
        assert not await web.fits_inline(gid)                     # 1,000 rows: the worker's
        # A rebuild asked for is the worker's to load: a web pass leaves it as it is.
        assert await svc.request_projection_rebuild(gid)
        assert await web.loads_in_bulk(gid)                       # ``rebuild_now`` leaves it
        res = await web.project_graph(gid)
        ps = await _ps(gid)
        assert ps.candidate_state and ps.candidate_state["step"] == "queued", (res,
                                                                               ps.candidate_state)
        assert (ps.projected_commit_seq, sends.loads, reload_world["asked"]) == (2, 0, 0)
        await _until_switched(_bulk_projector(factory), gid)
        ps = await _ps(gid)
        assert (ps.projected_commit_seq, ps.candidate_state, sends.loads) == (4, None, 1)
        assert not await web.loads_in_bulk(gid)

    _run(run, reload_world)


# ── R11 ─────────────────────────────────────────────────────────────────────────────────────────
def test_merge_as_before_chosen_before_a_reload_begins_drops_it(reload_world, monkeypatch,
                                                                settings_world):
    sends = _Sends(monkeypatch)

    async def run(svc, factory, graph):
        gid = await _serving(svc, factory, graph.name, "in_place")
        await _edit_publish(svc, gid, "a", _changes(**_BIG), "a large change")
        web = FalkorProjector(graph_client_factory=factory)
        # The worker's pass asks for the reload, here without its first step running yet.
        real = FalkorProjector._advance_candidate

        async def asked_only(self, graph_id):
            return {"projected": 2, "applied": 0, "noop": True}
        monkeypatch.setattr(FalkorProjector, "_advance_candidate", asked_only)
        await _bulk_projector(factory).project_graph(gid)
        monkeypatch.setattr(FalkorProjector, "_advance_candidate", real)
        ps = await _ps(gid)
        assert ps.candidate_state and ps.candidate_state["step"] == "queued", ps.candidate_state
        settings_world.set("updates.loadMethod", "platform", "", "merge")
        await _bulk_projector(factory).project_graph(gid)        # dropped ...
        assert (await _ps(gid)).candidate_state is None
        res = await web.project_graph(gid)                         # ... and merged
        assert res["projected"] == 3 and "load" not in res, res
        await _merged(svc, factory, gid, graph, sends)

    _run(run, reload_world)


# ── R12 ─────────────────────────────────────────────────────────────────────────────────────────
def test_a_rebuild_of_a_key_that_is_gone_sends_its_readers_to_postgres_until_the_switch(
        reload_world, monkeypatch):
    sends = _Sends(monkeypatch)

    async def run(svc, factory, graph):
        gid = await _serving(svc, factory, graph.name, "in_place")
        before = await _dump(graph)
        await graph.delete()                     # lost behind the platform's back
        assert await svc.request_projection_rebuild(gid)
        state = (await _ps(gid)).candidate_state
        assert state and (state["reason"], state["mode"], state["step"]) == (
            "rebuild", "bulk", "queued"), state
        assert await _served(svc, gid) == 2, "the service can't see the key: still served"
        proj = _bulk_projector(factory)
        await proj.project_graph(gid)            # the reload's first step finds the key gone
        wm = await svc.projection_watermark(gid)
        assert (wm["served"], wm["read_route"]["main"]) == (None, "postgres"), wm
        await _until_switched(proj, gid)
        ps = await _ps(gid)
        assert (ps.projected_commit_seq, ps.served_commit_seq) == (2, 2)
        assert ps.falkor_graph_name != graph.name
        assert await _dump(await factory(ps.falkor_graph_name)) == before
        assert sends.loads == 1
        assert await _served(svc, gid) == 2

    _run(run, reload_world)
