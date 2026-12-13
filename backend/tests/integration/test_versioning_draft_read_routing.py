"""Branch-aware provider selection in ContextEngine.for_workspace (journey Phase G) — Postgres.

The graph endpoints gained an optional branchId; this asserts the selection rule that backs it.
A resolved draft on a versioned graph is served by the DraftOverlayProvider — main ⊕ the draft's
sparse delta — wrapping WHATEVER serves main (the live provider while the FalkorDB projection's key
serves a version of main, else the Postgres main reader), so a no-change draft reads identically to
main. For 'main' (and omission, and the opaque main id) the live provider serves while the key holds
a version: the head (the hot path), or, while the projection catches up after a merge or rebuilds
in place, the version it last published — reads stay complete, and the view says a newer one is on
its way. Only a key that holds no version reads main from Postgres. An unknown branch on a versioned graph is a
KeyError (which the dependency maps to HTTP 404); and a branchId against a NON-versioned data source
is ignored (lenient). A fresh projection serves main only through a provider that reads the pinned
key (``serves_pin``): one resolved to another key falls back to Postgres. No FalkorDB — the live provider is a stub since only the *selection* is under
test; ontology resolution and the projection watermark are stubbed so the test is independent of DB
ontology and any running projector (the route's state, as ContextEngine reads it from the route
cache, for the stubbed watermarks).
"""
import asyncio
import os

import pytest

from backend.app.services.versioning import db, models, route_cache
from backend.app.services.versioning import config as vconfig
from backend.app.services.versioning.projection import FalkorProjector
from backend.app.services.versioning.service import GraphVersioningService
from backend.tests.integration.test_versioning_projection import FakeFalkor
from backend.app.providers.versioned_branch_provider import VersionedBranchProvider
from backend.app.providers.draft_overlay_provider import DRAFT_SEARCH_NOTE, DraftOverlayProvider
from backend.app.providers.versioned_write_provider import VersionedWriteProvider
from backend.app.db.repositories import data_source_repo
from backend.app.services.context_engine import ContextEngine
from backend.app.services.graph_reads import resolve_physical_graph_id


class _StubProvider:
    name = "stub-live-provider"


class _StubRegistry:
    def __init__(self, manager_cache_key=None):
        self._key = manager_cache_key

    async def get_provider_for_workspace(self, workspace_id, session, data_source_id):
        provider = _StubProvider()
        if self._key is not None:
            provider.manager_cache_key = self._key
        return provider


async def _for_workspace(ds, branch_id, registry=None):
    async with db.graphver_session() as session:
        return await ContextEngine.for_workspace(
            "ws1", registry or _StubRegistry(), session, data_source_id=ds, branch_id=branch_id)


async def _run() -> None:
    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    ds = "ds_" + os.urandom(4).hex()
    # Pinned to a key, so the projector (a fake FalkorDB below) can catch it up.
    G = await svc.create_graph(data_source_id=ds, workspace_id="ws1", actor="u",
                               falkor_graph_name="gvt_" + os.urandom(3).hex())
    gid, main = G["graph_id"], G["main_branch_id"]
    await svc.apply_ops(graph_id=gid, actor="u", message="seed", ops=[
        {"op": "create", "entity_kind": "node", "entity_id": "N1",
         "payload": {"urn": "N1", "entityType": "Table", "displayName": "N1"}}])
    draft = await svc.open_draft(graph_id=gid, owner="u")

    # Isolate the selection rule: write-through opted out (a versioned graph is wrapped
    # anyway), no ontology or management DB dependency, and a deterministic projection watermark
    # (no FalkorDB / projector running here).
    prev_writes = vconfig.VERSIONED_WRITES_ENABLED
    prev_resolve = ContextEngine._resolve_ontology
    prev_wm = route_cache.RouteSnapshot.state
    prev_ds = data_source_repo.get_data_source_orm
    vconfig.VERSIONED_WRITES_ENABLED = False

    async def _noop(self):
        return None

    async def _no_ds(session, ds_id):
        return None
    ContextEngine._resolve_ontology = _noop
    data_source_repo.get_data_source_orm = _no_ds
    try:
        # resolved draft on a versioned graph → the overlay provider, bound to that branch. No
        # projector ran, so the key holds no version of main and the overlay's base is the Postgres
        # main reader — a draft still reads main ⊕ its delta, just with a Postgres base.
        eng = await _for_workspace(ds, draft)
        assert isinstance(eng.provider, DraftOverlayProvider)
        assert eng.provider._branch == draft and eng._branch_id == draft
        assert isinstance(eng.provider._base, VersionedBranchProvider) and eng.provider._base._branch == main

        # The watermark's readRoute names the store this rule picks, from the same real watermark:
        # main with no version in its key is served from Postgres, and a draft always overlays
        # whatever serves main.
        assert (await svc.projection_watermark(gid))["read_route"] == {"main": "postgres", "drafts": "overlay"}
        assert isinstance((await _for_workspace(ds, "main")).provider, VersionedBranchProvider)
        # Once the projection holds the head, both say FalkorDB (the live provider).
        await FalkorProjector(graph_client_factory=FakeFalkor()).project_graph(gid)
        assert (await svc.projection_watermark(gid))["read_route"] == {"main": "falkordb", "drafts": "overlay"}
        live_main = (await _for_workspace(ds, "main")).provider
        assert isinstance(live_main, VersionedWriteProvider) and isinstance(live_main._inner, _StubProvider)
        assert isinstance((await _for_workspace(ds, draft)).provider._base, _StubProvider)

        # A rebuild resets the watermark to 0, not what the key holds: it is rebuilt in place, and
        # reads keep the version it last published until the rebuild publishes.
        published = (await svc.projection_watermark(gid))["committed"]
        assert await svc.request_projection_rebuild(gid)
        wm = await svc.projection_watermark(gid)
        assert (wm["projected"], wm["status"], wm["served"]) == (0, "rebuilding", published)
        assert wm["read_route"] == {"main": "falkordb", "drafts": "overlay"} and not wm["fresh"]
        assert isinstance((await _for_workspace(ds, "main")).provider, VersionedWriteProvider)
        assert isinstance((await _for_workspace(ds, draft)).provider._base, _StubProvider)
        await FalkorProjector(graph_client_factory=FakeFalkor()).project_graph(gid)
        assert (await svc.projection_watermark(gid))["fresh"] is True

        # Fresh, but the provider in hand serves another key than the pin (a move committed after
        # it was resolved, or a stale versioned-set cache): main and a draft's base read Postgres.
        pin = ("prov_B", "K2_" + os.urandom(3).hex())
        async with db.graphver_session() as s:
            ps = await s.get(models.ProjectionStateORM, gid)
            old_pin = (ps.falkor_provider, ps.falkor_graph_name)
            ps.falkor_provider, ps.falkor_graph_name = pin
        assert (await svc.projection_watermark(gid))["fresh"] is True
        elsewhere = _StubRegistry(manager_cache_key=("prov_A", "K1"))
        e = await _for_workspace(ds, "main", elsewhere)
        assert isinstance(e.provider, VersionedBranchProvider) and e.provider._branch == main
        assert isinstance((await _for_workspace(ds, draft, elsewhere)).provider._base,
                          VersionedBranchProvider)
        # The provider that serves the pin is the hot path again.
        served = _StubRegistry(manager_cache_key=pin)
        e = await _for_workspace(ds, "main", served)
        assert isinstance(e.provider, VersionedWriteProvider) and isinstance(e.provider._inner, _StubProvider)
        assert isinstance((await _for_workspace(ds, draft, served)).provider._base, _StubProvider)
        async with db.graphver_session() as s:
            ps = await s.get(models.ProjectionStateORM, gid)
            ps.falkor_provider, ps.falkor_graph_name = old_pin

        # 'main' (explicit alias), the opaque main id, and omission, projection FRESH → live
        # provider, wrapped so a write commits to versioning even with GRAPHVER_VERSIONED_WRITES=0
        async def _fresh(self):
            return {"fresh": True, "committed": 1, "projected": 1, "served": 1}
        route_cache.RouteSnapshot.state = _fresh
        for b in ("main", main, None):
            e = await _for_workspace(ds, b)
            assert isinstance(e.provider, VersionedWriteProvider)
            assert isinstance(e.provider._inner, _StubProvider)

        # a draft while main is FRESH → overlay wraps the LIVE main provider (reusing its
        # materialized aggregated lineage), not a Postgres reader. This is the scalable hot path.
        e_draft_fresh = await _for_workspace(ds, draft)
        assert isinstance(e_draft_fresh.provider, DraftOverlayProvider)
        assert isinstance(e_draft_fresh.provider._base, _StubProvider)

        # same reads, but the projection LAGS the committed head → its key still serves the version
        # it last published, complete, until the newer one is in: the live provider, main and draft
        async def _behind(self):
            return {"fresh": False, "committed": 2, "projected": 1, "served": 1}
        route_cache.RouteSnapshot.state = _behind
        for b in ("main", main, None):
            e = await _for_workspace(ds, b)
            assert isinstance(e.provider, VersionedWriteProvider)
            assert isinstance(e.provider._inner, _StubProvider)
        assert isinstance((await _for_workspace(ds, draft)).provider._base, _StubProvider)

        # behind, and its key holds no version (written from nothing: a move, a first seed) →
        # the Postgres reader, for main and under a draft
        async def _empty(self):
            return {"fresh": False, "committed": 2, "projected": 0, "served": None}
        route_cache.RouteSnapshot.state = _empty
        for b in ("main", main, None):
            e = await _for_workspace(ds, b)
            assert isinstance(e.provider, VersionedBranchProvider)
            assert e.provider._branch == main
        assert isinstance((await _for_workspace(ds, draft)).provider._base, VersionedBranchProvider)

        # unknown branch on a versioned graph → KeyError (the dependency maps this to HTTP 404)
        with pytest.raises(KeyError):
            await _for_workspace(ds, "br_does_not_exist")

        # branchId against a NON-versioned data source → ignored (lenient), live provider
        e_nv = await _for_workspace("ds_not_versioned_" + os.urandom(3).hex(), draft)
        assert isinstance(e_nv.provider, _StubProvider)
    finally:
        vconfig.VERSIONED_WRITES_ENABLED = prev_writes
        ContextEngine._resolve_ontology = prev_resolve
        route_cache.RouteSnapshot.state = prev_wm
        data_source_repo.get_data_source_orm = prev_ds

    await db.dispose_engine()


@pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres to run")
def test_versioning_draft_read_routing_e2e():
    asyncio.run(_run())


def _n(eid):
    return {"op": "create", "entity_kind": "node", "entity_id": eid,
            "payload": {"urn": eid, "entityType": "Table", "displayName": eid}}


async def _run_large() -> None:
    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    ds = "ds_" + os.urandom(4).hex()
    G = await svc.create_graph(data_source_id=ds, workspace_id="ws1", actor="u")
    gid, main = G["graph_id"], G["main_branch_id"]
    await svc.apply_ops(graph_id=gid, actor="u", message="seed", ops=[_n("N1")])
    small = await svc.open_draft(graph_id=gid, owner="u")
    await svc.apply_ops(graph_id=gid, branch_id=small, actor="u", ops=[_n("A"), _n("B")])
    large = await svc.open_draft(graph_id=gid, owner="u")
    await svc.apply_ops(graph_id=gid, branch_id=large, actor="u", ops=[_n(x) for x in "CDEF"])

    prev = (vconfig.VERSIONED_WRITES_ENABLED, vconfig.DRAFT_OVERLAY_MAX, vconfig.DRAFT_PG_MAIN_MAX,
            ContextEngine._resolve_ontology, data_source_repo.get_data_source_orm,
            GraphVersioningService.branch_overlay_delta, vconfig.OVERLAY_CACHE_ENTRIES)
    vconfig.VERSIONED_WRITES_ENABLED = False
    vconfig.DRAFT_OVERLAY_MAX = 3

    async def _noop(self):
        return None

    async def _no_ds(session, ds_id):
        return None

    async def _never(*_a, **_k):
        raise AssertionError("a draft past the cutoff was overlaid")
    ContextEngine._resolve_ontology = _noop
    data_source_repo.get_data_source_orm = _no_ds
    try:
        # Two changes: overlaid on main's reader. The draft's freshness, which its canvas polls, says
        # where its reads go, as each step below does; main's says nothing.
        overlaid = (await _for_workspace(ds, small)).provider
        assert isinstance(overlaid, DraftOverlayProvider)
        assert overlaid._size == 2                  # what its build reserves in the process's cache
        assert (await svc.branch_freshness(graph_id=gid, branch_id=small))["reads_from"] == "overlay"
        assert (await svc.branch_freshness(graph_id=gid, branch_id=main))["reads_from"] is None

        # Four, past what a process's overlay cache holds (three here), whatever DRAFT_OVERLAY_MAX
        # says: read from Postgres too.
        vconfig.DRAFT_OVERLAY_MAX, vconfig.OVERLAY_CACHE_ENTRIES = 1000, 3
        assert isinstance((await _for_workspace(ds, large)).provider, VersionedBranchProvider)
        assert (await svc.branch_freshness(graph_id=gid, branch_id=large))["reads_from"] == "postgres"
        vconfig.DRAFT_OVERLAY_MAX, vconfig.OVERLAY_CACHE_ENTRIES = 3, prev[6]

        # Four: read from Postgres a page at a time, its patch set never built; its search runs on
        # main's reader, and says so.
        GraphVersioningService.branch_overlay_delta = _never
        e = await _for_workspace(ds, large)
        assert isinstance(e.provider, VersionedBranchProvider)
        assert e.provider._branch == large and e._branch_id == large
        assert (await svc.branch_freshness(graph_id=gid, branch_id=large))["reads_from"] == "postgres"
        assert isinstance(e.provider._search_base, VersionedBranchProvider)
        assert e.provider._search_base._branch == main
        assert e.provider.is_overlay and e.provider.search_scope_note == DRAFT_SEARCH_NOTE
        top = await e.provider.get_top_level_or_orphan_nodes(limit=10)
        assert {n.urn for n in top.nodes} == {"N1", "C", "D", "E", "F"}
        # Its cached answers are keyed by its version: a commit to it, from anywhere, moves them.
        before = resolve_physical_graph_id(e.provider)
        assert before.startswith("draftpg@")
        await svc.apply_ops(graph_id=gid, branch_id=large, actor="u", ops=[_n("G")])
        after = resolve_physical_graph_id((await _for_workspace(ds, large)).provider)
        assert after.startswith("draftpg@") and after != before
        GraphVersioningService.branch_overlay_delta = prev[5]

        # A published draft reads as main: an empty patch set, overlaid whatever it changed.
        await svc.publish(graph_id=gid, branch_id=large, actor="u", message="publish")
        assert isinstance((await _for_workspace(ds, large)).provider, DraftOverlayProvider)
        assert (await svc.branch_freshness(graph_id=gid, branch_id=large))["reads_from"] == "overlay"

        # What main changed since a draft branched counts too, as the overlay rewinds it: the
        # small draft's two changes and the five main took in since make seven.
        assert isinstance((await _for_workspace(ds, small)).provider, VersionedBranchProvider)
        assert (await svc.branch_freshness(graph_id=gid, branch_id=small))["reads_from"] == "postgres"

        # Over a published graph past DRAFT_PG_MAIN_MAX (main holds six now), its top level, type
        # lists and search would read too much of main from Postgres: it stays overlaid.
        vconfig.DRAFT_PG_MAIN_MAX = 5
        assert isinstance((await _for_workspace(ds, small)).provider, DraftOverlayProvider)
        vconfig.DRAFT_PG_MAIN_MAX = 6
        assert isinstance((await _for_workspace(ds, small)).provider, VersionedBranchProvider)

        # A fork's draft has no page-at-a-time reads: overlaid at any size.
        fork = (await svc.fork_graph(parent_graph_id=gid, workspace_id="ws1", actor="u"))["graph_id"]
        fd = await svc.open_draft(graph_id=fork, owner="u")
        await svc.apply_ops(graph_id=fork, branch_id=fd, actor="u", ops=[_n(x) for x in "PQRSTU"])
        version = await svc.overlay_version(graph_id=fork, branch_id=fd)
        assert await svc.draft_reads_from(graph_id=fork, branch_id=fd, version=version) == "overlay"
    finally:
        (vconfig.VERSIONED_WRITES_ENABLED, vconfig.DRAFT_OVERLAY_MAX, vconfig.DRAFT_PG_MAIN_MAX,
         ContextEngine._resolve_ontology, data_source_repo.get_data_source_orm,
         GraphVersioningService.branch_overlay_delta, vconfig.OVERLAY_CACHE_ENTRIES) = prev
    await db.dispose_engine()


@pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres to run")
def test_a_draft_past_the_cutoff_is_read_from_postgres_a_page_at_a_time():
    """A draft that changed more than ``DRAFT_OVERLAY_MAX`` entities, or than a process's overlay
    cache holds, counting what main changed since it branched, is read from Postgres a page at a
    time and never overlaid, unless main holds
    more than ``DRAFT_PG_MAIN_MAX``; a published draft, and a fork's, are overlaid whatever their
    size. The draft's freshness says which, as its reads do."""
    asyncio.run(_run_large())


if __name__ == "__main__":
    asyncio.run(_run())
    print("versioning draft read routing e2e: OK")
