"""LIVE FalkorDB: a type's pages in the order the store keeps it (R6.3e).

Paged from its cursor, a type lists every entity it holds once, in ascending internal id: across a
dense run, across thousands of other nodes, and while entities are removed and made ahead of the
cursor. Each row carries its child count. A first page carries the type's count. A draft with
changes answers by name, and says so.

Needs a FalkorDB at FALKORDB_HOST / FALKORDB_PORT (default localhost:6379) and RUN_FALKOR_LIVE=1;
seeds its own graphs (deleted after).

Run:  RUN_FALKOR_LIVE=1 FALKORDB_HOST=localhost FALKORDB_PORT=6379 \\
      python -m pytest tests/integration/test_type_pages_stored_live.py -q
"""
from __future__ import annotations

import asyncio
import os
import uuid

import pytest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.getenv("RUN_FALKOR_LIVE") != "1",
                       reason="Set RUN_FALKOR_LIVE=1 (with FalkorDB reachable) to page types live."),
]

HOST = os.getenv("FALKORDB_HOST", "localhost")
PORT = int(os.getenv("FALKORDB_PORT", "6379"))


async def _key():
    """A key of 300 tables, then 30,000 columns, then 3,000 nodes of which one in seven is a table;
    the first ten tables each hold two columns. And a provider over it."""
    from falkordb.asyncio import FalkorDB

    from backend.app.providers.falkordb_provider import FalkorDBProvider

    name = f"typepages_{uuid.uuid4().hex[:8]}"
    graph = FalkorDB(host=HOST, port=PORT).select_graph(name)
    await graph.query("CREATE INDEX FOR (n:Table) ON (n.urn)")
    await graph.query("CREATE INDEX FOR (n:Column) ON (n.urn)")
    await graph.query("UNWIND range(0, 299) AS i "
                      "CREATE (:Table {urn: 't' + toString(i), displayName: 'zt' + toString(i)})")
    for start in range(0, 30_000, 10_000):
        await graph.query("UNWIND range($s, $s + 9999) AS i "
                          "CREATE (:Column {urn: 'c' + toString(i), displayName: 'c' + toString(i)})",
                          {"s": start})
    await graph.query(
        "UNWIND range(0, 2999) AS i "
        "FOREACH (_ IN CASE WHEN i % 7 = 0 THEN [1] ELSE [] END | "
        "  CREATE (:Table {urn: 'u' + toString(i), displayName: 'a' + toString(i)})) "
        "FOREACH (_ IN CASE WHEN i % 7 <> 0 THEN [1] ELSE [] END | "
        "  CREATE (:Column {urn: 'v' + toString(i), displayName: 'v' + toString(i)}))")
    await graph.query("UNWIND range(0, 9) AS i MATCH (t:Table {urn: 't' + toString(i)}) "
                      "MATCH (c:Column) WHERE c.urn IN ['c' + toString(2 * i), 'c' + toString(2 * i + 1)] "
                      "CREATE (t)-[:CONTAINS]->(c)")
    p = FalkorDBProvider(host=HOST, port=PORT, graph_name=name, auth_enabled=False)
    p._redis = None
    p.set_containment_edge_types(["CONTAINS"], from_ontology=True)
    return p, graph


async def _tables(graph):
    """Every table's urn, in ascending internal id."""
    res = await graph.ro_query("MATCH (n:Table) RETURN n.urn ORDER BY ID(n)")
    return [row[0] for row in res.result_set]


async def _pages(p, limit, between=None):
    """Every page of the tables in stored order, from their cursors; ``between(k)`` runs after the
    k-th page."""
    from backend.common.models.graph import NodeQuery

    pages, cursor, offset = [], None, 0
    while True:
        page = await p.get_nodes_page(NodeQuery(entityTypes=["Table"], order="stored", cursor=cursor,
                                                offset=offset, limit=limit))
        pages.append(page)
        if between is not None:
            await between(len(pages))
        if not page.has_more:
            return pages
        cursor, offset = page.next_cursor, page.next_offset


def test_a_type_pages_every_entity_once_in_stored_order():
    async def run():
        p, graph = await _key()
        try:
            want = await _tables(graph)
            assert len(want) == 300 + 429
            pages = await _pages(p, limit=37)
            assert [n.urn for page in pages for n in page.nodes] == want
            assert all(page.order == "stored" for page in pages)
            assert pages[0].total_count == len(want) and all(page.total_count is None for page in pages[1:])
            assert all(page.nodes for page in pages[:-1]) and pages[-1].next_cursor is None
            counts = {n.urn: n.child_count for page in pages for n in page.nodes}
            assert {u for u, c in counts.items() if c} == {f"t{i}" for i in range(10)}
            assert {counts[f"t{i}"] for i in range(10)} == {2}
        finally:
            await graph.delete()

    asyncio.run(run())


def test_entities_removed_and_made_ahead_of_the_cursor_are_left_out_and_listed():
    async def run():
        p, graph = await _key()
        try:
            removed = ["u7", "u700", "u1400", "u2100", "u2996"]
            made = ["w0", "w1", "w2"]

            async def edit(k):
                if k == 1:                                   # after the first page, ahead of it
                    await graph.query("MATCH (n:Table) WHERE n.urn IN $urns DELETE n", {"urns": removed})
                    await graph.query("UNWIND $urns AS u CREATE (:Table {urn: u, displayName: u})",
                                      {"urns": made})

            pages = await _pages(p, limit=50, between=edit)
            listed = [n.urn for page in pages for n in page.nodes]
            assert listed == await _tables(graph)
            assert not set(removed) & set(listed) and set(made) <= set(listed)
            assert pages[-1].next_offset == len(listed)
        finally:
            await graph.delete()

    asyncio.run(run())


def test_a_draft_with_changes_answers_by_name():
    from backend.app.providers.draft_overlay_provider import DraftOverlayProvider
    from backend.common.models.graph import NodeQuery

    class _Svc:
        def __init__(self, delta):
            self._delta, self._version = delta, object()

        async def overlay_version(self, *, graph_id, branch_id):
            return (self._version,)

        async def branch_overlay_delta(self, *, graph_id, branch_id):
            return self._delta

        async def overlay_payloads(self, *, graph_id, branch_id, entity_ids):
            return []

    async def run():
        p, graph = await _key()
        try:
            delta = {"nodesUpsert": [{"urn": "x1", "entityType": "Table", "displayName": "a_new"}],
                     "nodesNew": ["x1"], "nodesRemove": [], "edgesUpsert": [], "edgesRemove": []}
            draft = DraftOverlayProvider(p, svc=_Svc(delta), graph_id="g", branch_id="d")
            page = await draft.get_nodes_page(NodeQuery(entityTypes=["Table"], order="stored", offset=0, limit=20))
            assert page.order == "name" and page.next_cursor is None and page.has_more
            names = [n.display_name for n in page.nodes if n.urn != "x1"]
            assert names == sorted(names) and "x1" in {n.urn for n in page.nodes}
        finally:
            await graph.delete()

    asyncio.run(run())
