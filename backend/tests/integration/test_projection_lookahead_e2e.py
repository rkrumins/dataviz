"""Reading one page ahead (``PROJECTION_LOOKAHEAD``) changes when a pass reads, never what it writes
— needs Postgres and a live FalkorDB (GRAPHVER_E2E=1).

- A paged window and a streamed reconcile land the same nodes and relationships with it on and
  off, in a key the platform minted and in a customer's: the scenarios of
  ``test_versioning_paged_projection`` and ``test_versioning_streamed_reconcile``.
- A pass stopped at its time box after each page, with its next page's read in flight, hands
  every graphver connection back and leaves nothing running, and the passes that resume it land
  what one pass would: a paged window, and a streamed reconcile of a key that lost a node.
- A page that fails to land fails the pass, again with no read left running and no connection
  out, and the next pass lands the window.
"""
import asyncio
import os

import pytest

from backend.app.services.versioning import config, db, models
from backend.app.services.versioning.models import ProjectionStateORM
from backend.app.services.versioning.projection import FalkorProjector, make_falkor_graph_factory
from backend.app.services.versioning.service import GraphVersioningService
from backend.tests.integration import test_versioning_paged_projection as paged
from backend.tests.integration import test_versioning_streamed_reconcile as streamed

pytestmark = paged.pytestmark


async def _with_lookahead(on: bool, run):
    saved = config.PROJECTION_LOOKAHEAD
    config.PROJECTION_LOOKAHEAD = on
    try:
        return await run()
    finally:
        config.PROJECTION_LOOKAHEAD = saved


def _idle() -> tuple:
    """What a pass may leave behind: graphver connections out of the pool, tasks still running."""
    return db.get_engine().pool.checkedout(), len(asyncio.all_tasks()) - 1


async def _parity() -> None:
    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    factory = make_falkor_graph_factory()
    for owned in (True, False):
        off = await _with_lookahead(False, lambda: paged._projected(svc, factory, paged=True,
                                                                    owned=owned))
        on = await _with_lookahead(True, lambda: paged._projected(svc, factory, paged=True,
                                                                  owned=owned))
        assert on == off, ("paged", owned, on, off)
        off_out, off = await _with_lookahead(False, lambda: streamed._rebuilt(
            svc, factory, streamed=True, owned=owned))
        on_out, on = await _with_lookahead(True, lambda: streamed._rebuilt(
            svc, factory, streamed=True, owned=owned))
        assert on == off, ("streamed", owned, on, off)
        assert not off_out.get("verify_error") and not on_out.get("verify_error"), (off_out, on_out)
    await db.dispose_engine()


def test_a_paged_window_and_a_streamed_reconcile_land_the_same_with_it_on_or_off():
    asyncio.run(_parity())


async def _graph(svc, factory, ops):
    name = f"gvt_ahead_{os.getpid()}_{os.urandom(3).hex()}"
    graph = await factory(name)
    gid = (await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws1",
                                  actor="u", falkor_graph_name=name))["graph_id"]
    await paged._publish(svc, gid, ops, "baseline")
    return graph, gid


async def _to_the_end(proj, gid, idle) -> list:
    """Passes until one is not stopped at its time box; after each, nothing left behind."""
    passes = []
    while True:
        out = await proj.project_graph(gid)
        passes.append(out)
        assert _idle() == idle, (len(passes), _idle(), idle)
        if not out.get("partial"):
            return passes
        assert len(passes) < 60, passes


async def _time_boxed() -> None:
    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    factory = make_falkor_graph_factory()
    saved = {k: getattr(config, k) for k in (
        "PROJECTION_PAGED_ABOVE", "PROJECTION_PAGE", "PROJECTION_PASS_MAX_SECS",
        "PROJECTION_RECONCILE_STREAMED_ABOVE", "PROJECTION_LOOKAHEAD")}
    graphs = []
    try:
        config.PROJECTION_LOOKAHEAD = True
        idle = _idle()

        # A paged window, a pass a page, each next page's reads made slow enough to be in flight.
        graph, gid = await _graph(svc, factory, paged.BASE)
        graphs.append(graph)
        proj = FalkorProjector(graph_client_factory=factory)
        await proj.project_graph(gid)
        await paged._publish(svc, gid, paged.WINDOW, "window")
        real_before = proj._before_window

        async def slow_before(*a, **k):
            await asyncio.sleep(0.2)
            return await real_before(*a, **k)

        proj._before_window = slow_before
        config.PROJECTION_PAGED_ABOVE, config.PROJECTION_PAGE = 0, 2
        config.PROJECTION_PASS_MAX_SECS = 1e-6
        passes = await _to_the_end(proj, gid, idle)
        assert len(passes) >= 3 and not passes[-1].get("verify_error"), passes
        held = await paged._held(graph)
        for k in ("PROJECTION_PAGED_ABOVE", "PROJECTION_PAGE", "PROJECTION_PASS_MAX_SECS"):
            setattr(config, k, saved[k])
        assert held == await paged._projected(svc, factory, paged=False, owned=True)

        # A streamed full reconcile of a key that lost a node and its relationships, a pass a
        # page, each next page of heads slow to come.
        graph, gid = await _graph(svc, factory, streamed.BASE)
        graphs.append(graph)
        proj = FalkorProjector(graph_client_factory=factory)
        assert not (await proj.project_graph(gid)).get("verify_error")
        await graph.query("MATCH (n:Dataset {urn: 'urn:t:N3'}) DETACH DELETE n")
        async with db.graphver_session() as s, s.begin():
            (await s.get(ProjectionStateORM, gid)).projected_commit_seq = 0
        real_heads = proj._live_head_pages

        async def slow_heads(*a, **k):
            async for page in real_heads(*a, **k):
                await asyncio.sleep(0.2)
                yield page

        proj._live_head_pages = slow_heads
        config.PROJECTION_RECONCILE_STREAMED_ABOVE, config.PROJECTION_PAGE = 0, 2
        config.PROJECTION_PASS_MAX_SECS = 1e-6
        passes = await _to_the_end(proj, gid, idle)
        assert len(passes) >= 3 and not passes[-1].get("verify_error"), passes
        held = await streamed._held(graph)
        for k in ("PROJECTION_RECONCILE_STREAMED_ABOVE", "PROJECTION_PAGE",
                  "PROJECTION_PASS_MAX_SECS"):
            setattr(config, k, saved[k])
        twin, twin_gid = await _graph(svc, factory, streamed.BASE)
        graphs.append(twin)
        assert not (await FalkorProjector(graph_client_factory=factory)
                    .project_graph(twin_gid)).get("verify_error")
        assert held == await streamed._held(twin)
    finally:
        for k, v in saved.items():
            setattr(config, k, v)
        for g in graphs:
            try:
                await g.delete()
            except Exception:
                pass
        await db.dispose_engine()


def test_a_pass_stopped_at_its_time_box_mid_read_leaves_nothing_behind_and_resumes():
    asyncio.run(_time_boxed())


async def _failed_page() -> None:
    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    factory = make_falkor_graph_factory()
    saved = {k: getattr(config, k) for k in (
        "PROJECTION_PAGED_ABOVE", "PROJECTION_PAGE", "PROJECTION_LOOKAHEAD")}
    graph = None
    try:
        config.PROJECTION_LOOKAHEAD = True
        idle = _idle()
        graph, gid = await _graph(svc, factory, paged.BASE)
        proj = FalkorProjector(graph_client_factory=factory)
        await proj.project_graph(gid)
        await paged._publish(svc, gid, paged.WINDOW, "window")
        config.PROJECTION_PAGED_ABOVE, config.PROJECTION_PAGE = 0, 2
        real_apply, real_before = proj._apply, proj._before_window
        calls = 0

        async def failing(*a, **k):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError("the graph store went away")
            return await real_apply(*a, **k)

        async def slow_before(*a, **k):
            await asyncio.sleep(0.2)
            return await real_before(*a, **k)

        proj._apply, proj._before_window = failing, slow_before
        with pytest.raises(RuntimeError, match="went away"):
            await proj.project_graph(gid)
        assert calls == 2 and _idle() == idle, (calls, _idle(), idle)
        del proj._apply, proj._before_window
        out = await proj.project_graph(gid)
        assert not out.get("verify_error") and not out.get("partial"), out
        held = await paged._held(graph)
        for k in ("PROJECTION_PAGED_ABOVE", "PROJECTION_PAGE"):
            setattr(config, k, saved[k])
        assert held == await paged._projected(svc, factory, paged=False, owned=True)
    finally:
        for k, v in saved.items():
            setattr(config, k, v)
        if graph is not None:
            try:
                await graph.delete()
            except Exception:
                pass
        await db.dispose_engine()


def test_a_page_that_fails_to_land_leaves_no_read_running():
    asyncio.run(_failed_page())
