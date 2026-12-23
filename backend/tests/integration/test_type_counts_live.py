"""LIVE FalkorDB: the Types tab's counts (R6.3e).

FalkorDB counts each label without a scan, and the count is what a type's pages hold; a draft
over it adds what it created and takes off what it removed, each removal's type looked up in main;
and the statistics' tag count is exact under a server row cap (``RESULTSET_SIZE``), which cut the
reply of one row a tagged entity.

Needs a FalkorDB at FALKORDB_HOST / FALKORDB_PORT (default localhost:6379) and RUN_FALKOR_LIVE=1;
seeds its own graphs (deleted after). The tag test sets the row cap and puts it back after.

Run:  RUN_FALKOR_LIVE=1 FALKORDB_HOST=localhost FALKORDB_PORT=6379 \\
      python -m pytest tests/integration/test_type_counts_live.py -q
"""
from __future__ import annotations

import asyncio
import json
import os
import uuid

import pytest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.getenv("RUN_FALKOR_LIVE") != "1",
                       reason="Set RUN_FALKOR_LIVE=1 (with FalkorDB reachable) to count types live."),
]

HOST = os.getenv("FALKORDB_HOST", "localhost")
PORT = int(os.getenv("FALKORDB_PORT", "6379"))
CAP = 7


async def _key():
    """A key of 3 folders holding 4 tables each, one table tagged in each of three ways a folder,
    and a stamp node of the projector's own; and a provider over it."""
    from falkordb.asyncio import FalkorDB

    from backend.app.providers.falkordb_provider import FalkorDBProvider

    name = f"typecounts_{uuid.uuid4().hex[:8]}"
    graph = FalkorDB(host=HOST, port=PORT).select_graph(name)
    await graph.query("CREATE INDEX FOR (n:Folder) ON (n.urn)")
    await graph.query("CREATE INDEX FOR (n:Table) ON (n.urn)")
    tags = [json.dumps(t) for t in (["pii"], ["pii", "gold"], ["gold"], [])]
    await graph.query(
        "UNWIND range(0, 2) AS i "
        "CREATE (f:Folder {urn: 'f' + toString(i), displayName: 'f' + toString(i)}) "
        "WITH f, i UNWIND range(0, 3) AS j "
        "CREATE (f)-[:CONTAINS]->(:Table {urn: 'f' + toString(i) + '/t' + toString(j), "
        "displayName: 't' + toString(j), tags: $tags[j]})", {"tags": tags})
    await graph.query("CREATE (:_GVHelperMeta {ready: true})")
    p = FalkorDBProvider(host=HOST, port=PORT, graph_name=name, auth_enabled=False)
    p._redis = None
    p.set_containment_edge_types(["CONTAINS"], from_ontology=True)
    return p, graph


def test_falkordb_counts_each_type_as_its_pages_hold_it():
    from backend.common.models.graph import NodeQuery, TypeCounts

    async def run():
        p, graph = await _key()
        try:
            counted = await p.count_entity_types()
            assert counted == TypeCounts(counts={"Folder": 3, "Table": 12})
            for kind, n in counted.counts.items():
                page = await p.get_nodes_page(NodeQuery(entityTypes=[kind], offset=0, limit=50))
                assert len(page.nodes) == n and not page.has_more
        finally:
            await graph.delete()

    asyncio.run(run())


def test_a_draft_counts_its_own_changes_over_main():
    from backend.app.providers.draft_overlay_provider import DraftOverlayProvider
    from backend.common.models.graph import TypeCounts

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
            delta = {
                "nodesUpsert": [{"urn": "v1", "entityType": "View", "displayName": "v1"},
                                {"urn": "f9", "entityType": "Folder", "displayName": "f9"}],
                "nodesNew": ["v1", "f9"],
                # Two tables and a folder main holds, and one it never held.
                "nodesRemove": [{"urn": u, "entityId": f"e-{u}"} for u in ("f0/t0", "f0/t1", "f2", "gone")],
                "edgesUpsert": [], "edgesRemove": [],
            }
            draft = DraftOverlayProvider(p, svc=_Svc(delta), graph_id="g", branch_id="d")
            assert await draft.count_entity_types() == TypeCounts(
                counts={"Folder": 3, "Table": 10, "View": 1})
        finally:
            await graph.delete()

    asyncio.run(run())


@pytest.fixture
def capped():
    """The server's row cap set low for one test, and put back after."""
    import redis

    r = redis.Redis(host=HOST, port=PORT)
    _, before = r.execute_command("GRAPH.CONFIG", "GET", "RESULTSET_SIZE")
    r.execute_command("GRAPH.CONFIG", "SET", "RESULTSET_SIZE", CAP)
    try:
        yield
    finally:
        r.execute_command("GRAPH.CONFIG", "SET", "RESULTSET_SIZE", int(before))
        r.close()


def test_the_statistics_count_every_tag_under_a_row_cap(capped):
    async def run():
        p, graph = await _key()
        try:
            stats = await p.get_schema_stats(bypass_cache=True)
            # 9 tagged tables, more than the cap's 7 rows: each tag counted on every one.
            assert {t.tag: t.count for t in stats.tag_stats} == {"pii": 6, "gold": 6}
        finally:
            await graph.delete()

    asyncio.run(run())
