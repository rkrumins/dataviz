"""LIVE FalkorDB: pages at a cursor on a key with the platform's indexes.

``ensure_indices`` puts a range index on ``displayName`` on every indexed label, and FalkorDB 4.18
answers a string range from one wrongly: it repeats names before the bound and drops names after
it. A page at a cursor that compared the node's own name was answered there — sixteen top-level
entities paged three at a time came back as seven. Each read pages here by its cursor through
names of mixed case, digits, punctuation, accents, a run of one name across pages and names that
start others, both ways, and must hold every entity once, in the server's own order
(``_keyset_sort``).

Needs a FalkorDB at FALKORDB_HOST / FALKORDB_PORT (default localhost:6379) and RUN_FALKOR_LIVE=1;
seeds its own graph (deleted after).

Run:  RUN_FALKOR_LIVE=1 FALKORDB_HOST=localhost FALKORDB_PORT=6379 \\
      python -m pytest tests/integration/test_keyset_pages_live.py -q
"""
from __future__ import annotations

import asyncio
import os
import uuid

import pytest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.getenv("RUN_FALKOR_LIVE") != "1",
                       reason="Set RUN_FALKOR_LIVE=1 (with FalkorDB reachable) to page on a live key."),
]

HOST = os.getenv("FALKORDB_HOST", "localhost")
PORT = int(os.getenv("FALKORDB_PORT", "6379"))
LABELS = ["domain", "table"]
PAGE = 3

#: Names the index's comparison and a byte-wise one order differently.
NAMES = ["Finance", "Marketing", "Sales", "accounts", "payments", "positions", "zeta", "Zulu",
         "éclair", "Ébène", "_under", "10", "9", "Payments", "payments_2", "sales", "Sales Ops",
         "SALES", "pay", "Pay"] + ["Duplicated"] * 7


async def _key():
    """A key of top-level entities (domains, and tables with no parent) named ``NAMES``, one
    domain holding a table, every entity in layer ``L1``; and a provider on it with the
    platform's indexes."""
    from falkordb.asyncio import FalkorDB

    from backend.app.providers.falkordb_provider import FalkorDBProvider

    name = f"keyset_{uuid.uuid4().hex[:8]}"
    graph = FalkorDB(host=HOST, port=PORT).select_graph(name)
    rows = [{"urn": f"k:{i:02d}", "name": n, "label": LABELS[i % 2]} for i, n in enumerate(NAMES)]
    for label in LABELS:
        await graph.query(f"UNWIND $rows AS r CREATE (:{label} {{urn: r.urn, displayName: r.name, "
                          "layerAssignment: 'L1'})",
                          {"rows": [r for r in rows if r["label"] == label]})
    await graph.query("MATCH (d:domain {urn: 'k:00'}) CREATE (d)-[:CONTAINS]->(:table "
                      "{urn: 'k:00/t', displayName: 'held', layerAssignment: 'L2'})")
    p = FalkorDBProvider(host=HOST, port=PORT, graph_name=name, auth_enabled=False)
    p._redis = None
    p.set_containment_edge_types(["CONTAINS"], from_ontology=True)
    await p._ensure_connected()
    await p.ensure_indices(LABELS, force=True)
    for _ in range(100):                              # until the indexes serve reads
        res = await graph.ro_query("CALL db.indexes() YIELD status RETURN status")
        if all(str(r[0]).upper() == "OPERATIONAL" for r in res.result_set or []):
            break
        await asyncio.sleep(0.1)
    return p, graph, rows


async def _pages(read, direction):
    """Every node ``read(cursor)`` pages, cursor after cursor, until it says there is no more."""
    seen, cursor = [], None
    for _ in range(len(NAMES) + 2):
        nodes, cursor = await read(cursor)
        seen += [(n.display_name, n.urn) for n in nodes]
        if not cursor:
            return seen
    raise AssertionError(f"no last page after {len(seen)} rows, sorted {direction}")


def _want(rows, direction):
    """The server's own order: by name, code point by code point, then urn (``_keyset_sort``)."""
    return sorted(((r["name"], r["urn"]) for r in rows), reverse=direction == "desc")


@pytest.mark.parametrize("direction", ["asc", "desc"])
def test_the_top_level_pages_every_entity_once_in_order(direction):
    async def run():
        p, graph, rows = await _key()
        try:
            async def named(cursor):
                r = await p.get_top_level_or_orphan_nodes(entity_types=LABELS, limit=PAGE, cursor=cursor,
                                                          sort_direction=direction)
                return r.nodes, r.next_cursor

            async def unnamed(cursor):                # no types named: every node a candidate
                r = await p.get_top_level_or_orphan_nodes(limit=PAGE, cursor=cursor, sort_direction=direction)
                return r.nodes, r.next_cursor

            want = _want(rows, direction)
            assert await _pages(named, direction) == want
            assert await _pages(unnamed, direction) == want
        finally:
            await p.close()
            await graph.delete()

    asyncio.run(run())


@pytest.mark.parametrize("direction", ["asc", "desc"])
def test_a_layer_pages_every_entity_once_in_order(direction):
    from backend.app.providers.falkordb_provider import _encode_keyset_cursor

    async def run():
        p, graph, rows = await _key()
        try:
            async def layer(cursor):
                nodes = await p.get_nodes_by_layer("L1", limit=PAGE, cursor=cursor, sort_direction=direction)
                last = nodes[-1] if len(nodes) == PAGE else None
                return nodes, last and _encode_keyset_cursor(last.display_name, last.urn, direction)

            want = _want(rows, direction)
            assert await _pages(layer, direction) == want       # the indexed labels' union
            p._indexed_entity_type_ids = None                    # and a graph read before any ontology
            assert await _pages(layer, direction) == want
        finally:
            await p.close()
            await graph.delete()

    asyncio.run(run())
