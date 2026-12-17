"""While a graph is read from Postgres, the search box's search answers by name (live Postgres).

The canvas's search runs on FalkorDB. While FalkorDB can't serve a published graph (its first load,
a copy holding only the empty first version, a reload, waiting for room, a move), the graph's reader
in Postgres had nothing to search with: every search answered 501, "Search isn't available while
the published graph is catching up", for as long as the copy took to land, an hour for a graph of
millions. So did a draft too large to overlay whose published graph FalkorDB can't serve.

Now the search box's own search (one text condition, perhaps inside a container) is answered from
the heads by name: names that start with the text, whatever their case, and exact urns and
qualified names, in the view's types and under its roots, a page at a time, with a note saying what
isn't searched. Proven on the published graph read from Postgres and on a large draft over it:

* the hits are those, in (lowercased name, id) order, each with the containers above it, paged;
* the page is complete, and its count a floor, the hits so far: the panel then asks for no counts
  of its matches, which would wait for FalkorDB;
* the note is on the page, and a draft searched by its own names doesn't say its results come from
  the published graph;
* a view's roots and types, a container the search is inside, and the urns on screen bound it;
* anything else (properties, tags, names that end with the text) answers 501 as before;
* a large draft whose published graph FalkorDB serves still searches that, as before.
"""
import json
import os

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.db.models import ViewORM, WorkspaceORM
from backend.app.providers.draft_overlay_provider import DRAFT_SEARCH_NOTE, DraftOverlayProvider
from backend.app.providers import versioned_branch_provider as vbp
from backend.app.providers.versioned_branch_provider import (
    _NO_DEEP_SEARCH,
    POSTGRES_SEARCH_NOTE,
    VersionedBranchProvider,
)
from backend.app.services.advanced_search_service import AdvancedSearchService
from backend.app.services.versioning import db, models
from backend.app.services.versioning.service import GraphVersioningService
from backend.common.models.search import (
    AggregationSpec,
    DescendantOfPredicate,
    GroupPredicate,
    SearchOptions,
    SearchQuery,
    SearchScope,
    TagPredicate,
    TextPredicate,
)
from backend.tests.integration.test_draft_postgres_names import _build
from backend.tests.test_deep_search_overlay_providers import _FakeEngine, _RecordingBase

pytestmark = pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"),
                                reason="set GRAPHVER_E2E=1 + a live Postgres to run")

CONT = ["CONTAINS", "BELONGS_TO"]
TYPES = ["Dataset", "Schema", "Table", "View"]


async def _view(db_session: AsyncSession, ws_id: str, **content) -> str:
    view = ViewORM(name="View", workspace_id=ws_id, view_type="graph",
                   config=json.dumps({"content": content}))
    db_session.add(view)
    await db_session.flush()
    return view.id


def _quick(view_id: str, value: str, *, target="any", match="substring", inside=None, page_size=1000,
           cursor=None, scope_mode="view", visible=None) -> SearchQuery:
    """What the search box sends: one text condition, perhaps inside a container, in an AND."""
    leaf = TextPredicate(value=value, target=target, match=match)
    children = [leaf] + ([DescendantOfPredicate(urns=[inside])] if inside else [])
    return SearchQuery(
        predicate=GroupPredicate(op="and", children=children),
        scope=SearchScope(view_id=view_id, scope_mode=scope_mode, visible_urns=visible),
        options=SearchOptions(results="both", page_size=page_size, cursor=cursor, include_ancestor_path=True,
                              aggregations=[AggregationSpec(by="ancestor")]))


async def test_the_search_box_answers_by_name_while_a_graph_is_read_from_postgres(
        db_session: AsyncSession, monkeypatch):
    monkeypatch.setenv("GRAPHVER_HEADS_INDEX_READS", "1")
    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    gid, draft, kids, _news = await _build(svc, False)
    main = await svc.main_branch_id(gid)
    main_pg = VersionedBranchProvider(svc, graph_id=gid, branch_id=main)
    large = VersionedBranchProvider(svc, graph_id=gid, branch_id=draft, search_base=main_pg)
    for p in (main_pg, large):
        p.set_containment_edge_types(CONT)

    ws = WorkspaceORM(name="WS")
    db_session.add(ws)
    await db_session.flush()
    every = await _view(db_session, ws.id, visibleEntityTypes=TYPES)

    async def search(provider, query):
        return await AdvancedSearchService(_FakeEngine(provider), session=db_session,
                                           workspace_id=ws.id).search(query)

    async def hits(provider, query):
        page, _eff = await search(provider, query)
        return [h.node.urn for h in page.hits]

    # ── the published graph: names that start with the text, whatever their case; exact urns and
    # qualified names; (lowercased name, id) order; each hit with the containers above it ──
    page, _eff = await search(main_pg, _quick(every, "alp"))
    assert [h.node.urn for h in page.hits] == ["R000", "R001", "R002", "R003"]
    assert (page.status, page.count_status, page.candidate_count) == ("complete", "lowerBound", 4)
    assert page.total_count in (None, 4) and page.cursor is None and not page.session_id
    assert POSTGRES_SEARCH_NOTE in page.scope_diagnostics.notes
    assert DRAFT_SEARCH_NOTE not in page.scope_diagnostics.notes
    assert await hits(main_pg, _quick(every, "ALP")) == ["R000", "R001", "R002", "R003"]
    assert await hits(main_pg, _quick(every, "lph")) == []           # inside a name: once FalkorDB serves it
    assert await hits(main_pg, _quick(every, "P1.m2")) == ["P1.m2"]
    assert await hits(main_pg, _quick(every, "q.P0")) == ["P0"]
    assert await hits(main_pg, _quick(every, "alpha", target="name", match="prefix")) == ["R000", "R001", "R002"]
    assert await hits(main_pg, _quick(every, "alpha", target="name", match="exact")) == ["R000", "R001", "R002"]
    page, _eff = await search(main_pg, _quick(every, "kid 00"))
    kid = page.hits[0]
    assert [(a.urn, a.display_name, a.entity_type) for a in kid.ancestor_path] == \
        [("P0", "parent 0", "Schema"), ("H", "the hub", "Schema")]
    page, _eff = await search(main_pg, _quick(every, "P1.m4"))
    assert [a.urn for a in page.hits[0].ancestor_path] == ["P2"]      # where it was moved to
    assert (await search(main_pg, _quick(every, "R000")))[0].hits[0].ancestor_path == []

    # ── a page at a time ──
    whole = await hits(main_pg, _quick(every, "kid"))
    assert len(whole) == len([k for i, k in enumerate(kids) if i % 10])
    pages, cursor = [], None
    for _ in range(5):
        page, _eff = await search(main_pg, _quick(every, "kid", page_size=7, cursor=cursor))
        # The hits so far: the panel keeps the last page's count, and asks no counts of a
        # result whose count its hits reach.
        assert page.candidate_count == len(pages) + len(page.hits) and page.count_status == "lowerBound"
        pages += [h.node.urn for h in page.hits]
        cursor = page.cursor
        assert cursor
    assert pages == whole[:35]

    # ── bounded by the view's types and roots, a container it's inside, the urns on screen ──
    tables = await _view(db_session, ws.id, visibleEntityTypes=["Table"])
    assert await hits(main_pg, _quick(tables, "alp")) == ["R000", "R003"]
    under_p1 = await _view(db_session, ws.id, rootUrns=["P1"], visibleEntityTypes=TYPES)
    assert await hits(main_pg, _quick(under_p1, "main 1.")) == ["P1.m0", "P1.m1", "P1.m3", "P1.m5"]
    assert await hits(main_pg, _quick(under_p1, "alp")) == []
    assert await hits(main_pg, _quick(every, "main", inside="P2")) == \
        ["P1.m4", "P2.m0", "P2.m1", "P2.m2", "P2.m4", "P2.m5"]
    assert await hits(main_pg, _quick(every, "alp", scope_mode="visible",
                                      visible=["R000", "R003", "P0"])) == ["R000", "R003"]

    # ── a container's nodes, or those on screen, are searched among themselves, not through every
    # name: its hits come on one page however few they are among the graph's names; past
    # _BY_NAME_AMONG of them, every name is walked as before, a page at a time, to the same hits ──
    with monkeypatch.context() as few:
        few.setattr(vbp, "_BY_NAME_READ", 10)
        for provider, inside, want in ((main_pg, "P2", ["P1.m4", "P2.m0", "P2.m1", "P2.m2", "P2.m4",
                                                        "P2.m5"]),
                                       (large, "D", ["P2.m0"])):
            page, _eff = await search(provider, _quick(every, "main", inside=inside))
            assert [h.node.urn for h in page.hits] == want and page.cursor is None
            few.setattr(vbp, "_BY_NAME_AMONG", 2)
            walked, cursor = [], None
            for _ in range(20):
                page, _eff = await search(provider, _quick(every, "main", inside=inside, cursor=cursor))
                walked += [h.node.urn for h in page.hits]
                cursor = page.cursor
                if not cursor:
                    break
            assert walked == want
            few.setattr(vbp, "_BY_NAME_AMONG", 5_000)
        page, _eff = await search(main_pg, _quick(every, "main 1", scope_mode="visible",
                                                  visible=["P1.m0", "P1.m3", "R000"]))
        assert [h.node.urn for h in page.hits] == ["P1.m0", "P1.m3"] and page.cursor is None

    # ── anything else answers 501, as before ──
    for query in (_quick(every, "alp", target="description"), _quick(every, "alp", match="suffix"),
                  SearchQuery(predicate=TagPredicate(values=["PII"]), scope=SearchScope(view_id=every),
                              options=SearchOptions(results="both"))):
        with pytest.raises(NotImplementedError) as refused:
            await search(main_pg, query)
        assert str(refused.value) == _NO_DEEP_SEARCH

    # ── a large draft over it: its own names, as the draft has them, and no note that its results
    # come from the published graph ──
    page, _eff = await search(large, _quick(every, "alp"))
    assert {h.node.urn for h in page.hits} == {"N00", "N01", "N02", "R002", "R003", kids[5], "D"}
    assert POSTGRES_SEARCH_NOTE in page.scope_diagnostics.notes
    assert DRAFT_SEARCH_NOTE not in page.scope_diagnostics.notes
    paths = {h.node.urn: [a.urn for a in h.ancestor_path] for h in page.hits}
    assert paths["R002"] == ["N00"] and paths[kids[5]] == ["P0", "H"]
    assert await hits(large, _quick(every, "zz alpha")) == ["R000"]
    assert await hits(large, _quick(every, "R001")) == []                # removed in the draft
    assert await hits(large, _quick(every, "main", inside="D")) == ["P2.m0"]   # moved under the draft's

    # ── a small draft over it searches the published graph by name, and says both ──
    overlay = DraftOverlayProvider(main_pg, svc=svc, graph_id=gid, branch_id=draft)
    page, _eff = await search(overlay, _quick(every, "alp"))
    assert [h.node.urn for h in page.hits] == ["R000", "R001", "R002", "R003"]
    assert {POSTGRES_SEARCH_NOTE, DRAFT_SEARCH_NOTE} <= set(page.scope_diagnostics.notes)

    # ── a large draft whose published graph FalkorDB serves searches that, as before ──
    served = _RecordingBase()
    page, _eff = await search(VersionedBranchProvider(svc, graph_id=gid, branch_id=draft, search_base=served),
                              _quick(every, "alp"))
    assert len(served.searches) == 1 and DRAFT_SEARCH_NOTE in page.scope_diagnostics.notes
    assert POSTGRES_SEARCH_NOTE not in page.scope_diagnostics.notes
    await db.dispose_engine()
