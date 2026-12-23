"""LIVE FalkorDB: the engine orders names as the board does.

The board keeps the server's order (``model/serverOrder.ts``) so a container's window is a prefix
of the pages it asked for. That order is FalkorDB's: ``ORDER BY displayName, urn`` compares code
point by code point and puts a missing name last. Here the engine sorts the shared vectors
(``tests/fixtures/server_order_vectors.json``) as they stand, and a folder's pages, read as the
board reads them (by offset), list its named children in that order.

Needs a FalkorDB at FALKORDB_HOST / FALKORDB_PORT (default localhost:6379) and RUN_FALKOR_LIVE=1;
seeds its own graph (deleted after).

Run:  RUN_FALKOR_LIVE=1 FALKORDB_HOST=localhost FALKORDB_PORT=6379 \\
      python -m pytest tests/integration/test_server_order_live.py -q
"""
from __future__ import annotations

import asyncio
import json
import os
import uuid
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.getenv("RUN_FALKOR_LIVE") != "1",
                       reason="Set RUN_FALKOR_LIVE=1 (with FalkorDB reachable) to sort on a live engine."),
]

HOST = os.getenv("FALKORDB_HOST", "localhost")
PORT = int(os.getenv("FALKORDB_PORT", "6379"))
ORDER = json.loads((Path(__file__).parent.parent / "fixtures" / "server_order_vectors.json")
                   .read_text(encoding="utf-8"))["order"]


async def _key(rows):
    """A folder holding ``rows``, a name stored only where one has a name; and a provider over
    it."""
    from falkordb.asyncio import FalkorDB

    from backend.app.providers.falkordb_provider import FalkorDBProvider

    name = f"serverorder_{uuid.uuid4().hex[:8]}"
    graph = FalkorDB(host=HOST, port=PORT).select_graph(name)
    await graph.query("CREATE (:Folder {urn: 'p', displayName: 'parent'})")
    await graph.query("UNWIND $rows AS r MATCH (p:Folder {urn: 'p'}) "
                      "CREATE (p)-[:CONTAINS]->(c:Table {urn: r.urn}) "
                      "FOREACH (_ IN CASE WHEN r.name IS NULL THEN [] ELSE [1] END | "
                      "SET c.displayName = r.name)", {"rows": rows})
    p = FalkorDBProvider(host=HOST, port=PORT, graph_name=name, auth_enabled=False)
    p._redis = None
    p.set_containment_edge_types(["CONTAINS"], from_ontology=True)
    return p, graph


def test_the_engine_sorts_the_vectors_as_they_stand():
    async def run():
        _, graph = await _key(ORDER)
        try:
            res = await graph.ro_query("MATCH (n:Table) RETURN n.urn ORDER BY n.displayName, n.urn")
            assert [row[0] for row in res.result_set] == [e["urn"] for e in ORDER]
        finally:
            await graph.delete()

    asyncio.run(run())


def test_a_folders_pages_list_its_children_in_that_order():
    async def run():
        named = [e for e in ORDER if e["name"] is not None]
        p, graph = await _key(named)
        try:
            listed = []
            for offset in range(0, len(named), 5):
                page = await p.get_children_with_edges("p", offset=offset, limit=5,
                                                       include_lineage_edges=False)
                listed += [c.urn for c in page.children]
            assert listed == [e["urn"] for e in named]
        finally:
            await graph.delete()

    asyncio.run(run())
