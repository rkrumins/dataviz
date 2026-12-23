"""LIVE FalkorDB and Redis: a big container's pages from its set on the cache (R6.5).

A folder of 2,600 children, its board helpers written whole (``helpers_keeper.backfill_key``),
read through the provider with its cache in database 1 of the same server: the first read is the
store's and builds the set; from then on the folder's pages come from the set and are the store's
pages (``GRAPH_HELPERS_READS=0`` sends the same read to the store), by offset and walked by cursor,
in Redis's order of members and FalkorDB's order of names alike. Each change the projector makes
(a child added, removed, renamed, given a new urn or a new label), written with the projector's own
helper statements (``board_helpers``), moves the folder's generation: the next read is the
store's, and the set is built again and agrees. A child without a name of its own marks the
folder as one a set can't list. A set dropped from the cache is built again, and a folder deleted
and made again under its urn never reads its old one.

Needs a FalkorDB at FALKORDB_HOST / FALKORDB_PORT (default localhost:6379) and RUN_FALKOR_LIVE=1;
seeds its own graph (deleted after) and keeps the provider's cache in database 1 of that server
unless BOARD_PLANS_CACHE_URL names another Redis.

Run:  RUN_FALKOR_LIVE=1 FALKORDB_HOST=localhost FALKORDB_PORT=6379 \\
      python -m pytest tests/integration/test_children_sets_live.py -q
"""
from __future__ import annotations

import asyncio
import os
import random
import uuid

import pytest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.getenv("RUN_FALKOR_LIVE") != "1",
                       reason="Set RUN_FALKOR_LIVE=1 (with FalkorDB reachable) to page from the cache."),
]

HOST = os.getenv("FALKORDB_HOST", "localhost")
PORT = int(os.getenv("FALKORDB_PORT", "6379"))
CACHE_URL = os.getenv("BOARD_PLANS_CACHE_URL", f"redis://{HOST}:{PORT}/1")
N = 2600
WORDS = ["Account", "account", "ACCOUNT", "Billing 12", "Billing 3", "ledger_2", "ledger_10", "Éclair",
         "eclair", "Ωmega", "αlpha", "中文", "日本", "x\ue000", "x\U0001f600", "x", "z~", "Z"]


def _graph(name):
    from falkordb.asyncio import FalkorDB

    return FalkorDB(host=HOST, port=PORT).select_graph(name)


def _h():
    from backend.app.services.versioning.board_helpers import Helpers

    return Helpers.of(["CONTAINS"])


async def _seed(name):
    from backend.app.services.versioning.helpers_keeper import backfill_key

    g = _graph(name)
    for q in ("CREATE INDEX FOR (n:Folder) ON (n.urn)", "CREATE INDEX FOR (n:Table) ON (n.urn)",
              "CREATE INDEX FOR (n:View) ON (n.urn)", "CREATE INDEX FOR (n:Table) ON (n.displayName)"):
        await g.query(q)
    await g.query("CREATE (:Folder {urn: 'p', displayName: 'parent'})")
    rnd = random.Random(5)
    rows = [{"u": f"urn:t:{rnd.randrange(10**9):09d}:{i}", "n": f"{rnd.choice(WORDS)} {rnd.randrange(30)}"}
            for i in range(N)]
    await g.query("MATCH (p:Folder {urn: 'p'}) UNWIND $rows AS r "
                  "CREATE (p)-[:CONTAINS]->(:Table {urn: r.u, displayName: r.n})", {"rows": rows})
    assert await backfill_key(g, _h()) == "ready"


async def _provider(name):
    from backend.app.providers.graph_generation import GraphRebuildWatch
    from backend.scripts import bench_board_scale as bench

    p = await bench.connect({"host": HOST, "port": PORT, "graph": name, "cache_url": CACHE_URL,
                             "resultset_size": 0})
    p._rebuild_watch = GraphRebuildWatch(interval_s=0.0)
    await p.get_ontology_metadata()                 # the observed spellings, as ContextEngine reads them
    # The folder's label, where the projector keeps it (bench.seed writes it too): a read anchors
    # its container by it, and without it neither the store's index nor a set serves the read.
    await p._redis.hset(p._urn_label_key(), "p", "Folder")
    p.ops = []
    sent = p._ro_query

    async def _ro(*a, **k):
        p.ops.append(k.get("op"))
        return await sent(*a, **k)

    p._ro_query = _ro
    return p


async def _drop(p, name):
    import redis.asyncio as aioredis

    ns = p._cache_ns
    await p.close()
    await _graph(name).delete()
    cache = aioredis.Redis.from_url(CACHE_URL, decode_responses=True)
    async for key in cache.scan_iter(match=f"{ns}:*"):
        await cache.delete(key)
    await cache.aclose()


async def _page(p, **kw):
    kw.setdefault("limit", 100)
    return await p.get_children_with_edges("p", edge_types=["CONTAINS"], include_lineage_edges=False, **kw)


def _facts(r):
    """A page as data: its children (properties and counts), relationships, total and where the
    next page starts."""
    return r.model_dump()


async def _store(p, monkeypatch, **kw):
    """The same read, sent to the store (the operator's switch off)."""
    monkeypatch.setenv("GRAPH_HELPERS_READS", "0")
    try:
        return await _page(p, **kw)
    finally:
        monkeypatch.delenv("GRAPH_HELPERS_READS")


async def _agrees(p, monkeypatch):
    """The folder's pages, walked by cursor and by offset, come from its set and are the store's.
    Returns the children the walk listed."""
    listed, cursor = [], None
    while True:
        p.ops.clear()
        got = await _page(p, cursor=cursor, limit=400)
        assert "children.page" not in p.ops
        assert _facts(got) == _facts(await _store(p, monkeypatch, cursor=cursor, limit=400))
        listed += [c.urn for c in got.children]
        if not got.has_more:
            break
        cursor = got.next_cursor
    total = len(listed)
    for offset in (0, total // 2, total - 50, total):
        p.ops.clear()
        got = await _page(p, offset=offset)
        assert "children.page" not in p.ops and "children.set.page" in p.ops or offset >= total, offset
        assert _facts(got) == _facts(await _store(p, monkeypatch, offset=offset)), offset
    return listed


async def _rebuilt(p):
    """The next read is the store's (the folder moved on), and the set is built again."""
    p.ops.clear()
    await _page(p, offset=7)
    assert "children.page" in p.ops
    await p._children_sets().settle()
    assert "children.set.build" in p.ops


def test_a_big_folders_pages_come_from_its_set_through_every_change(monkeypatch):
    from backend.app.services.versioning import board_helpers as bh

    async def run():
        name = f"kidsets_{uuid.uuid4().hex[:8]}"
        await _seed(name)
        p = await _provider(name)
        g, h = _graph(name), _h()
        try:
            await _rebuilt(p)
            listed = await _agrees(p, monkeypatch)
            assert len(listed) == N and len(set(listed)) == N

            some = listed[1000:1006]
            changes = [
                ("added", "MERGE (n:Table {urn: 'urn:t:new'}) " + bh.NODE_CREATED + "SET n.displayName = 'Billing 3 new' "
                 "WITH n MATCH (a:Folder {urn: 'p'}) WITH 1 AS item, a, n AS b " + bh.edge_fresh(h)
                 + "MERGE (a)-[r:CONTAINS]->(b) " + bh.EDGE_CREATED, {}),
                ("removed", "MATCH (n:Table {urn: $u}) " + bh.node_released(h) + "WITH n DETACH DELETE n",
                 {"u": some[0]}),
                ("renamed", "MATCH (n:Table {urn: $u}) SET n.displayName = '\U00020000 last' WITH n "
                 + bh.parents_moved(h), {"u": some[1]}),
                ("given a new urn", "MATCH (n:Table {urn: $u}) SET n.urn = 'urn:t:rekeyed' WITH n "
                 + bh.parents_moved(h), {"u": some[2]}),
                ("given a new label", "MATCH (n:Table {urn: $u}) SET n:View REMOVE n:Table WITH n "
                 + bh.parents_moved(h), {"u": some[3]}),
            ]
            for what, cypher, params in changes:
                await g.query(cypher, params)
                await _rebuilt(p)
                listed = await _agrees(p, monkeypatch)
                assert len(listed) == len(set(listed)), what
            assert listed[-1] == some[1] and "urn:t:rekeyed" in listed and "urn:t:new" in listed
            assert some[0] not in listed

            # Dropped from the cache: built again.
            sets = p._children_sets()
            async for key in sets.redis.scan_iter(match=f"{p._cache_ns}:kids:*"):
                await sets.redis.delete(key)
            await _rebuilt(p)
            await _agrees(p, monkeypatch)

            # Deleted, and made again under its urn with other children: its generation starts
            # afresh, so the old set is never read.
            await g.query("MATCH (n:Folder {urn: 'p'}) " + bh.node_released(h) + "WITH n DETACH DELETE n")
            await g.query("MERGE (n:Folder {urn: 'p'}) " + bh.NODE_CREATED + "SET n.displayName = 'parent'")
            rows = [{"u": f"urn:t2:{i:05d}", "n": f"{WORDS[i % len(WORDS)]} again {i % 50}"} for i in range(2100)]
            await g.query("UNWIND $rows AS item MATCH (a:Folder {urn: 'p'}) MERGE (n:Table {urn: item.u}) "
                          + bh.NODE_CREATED + "SET n.displayName = item.n WITH item, a, n AS b "
                          + bh.edge_fresh(h) + "MERGE (a)-[r:CONTAINS]->(b) " + bh.EDGE_CREATED, {"rows": rows})
            await _rebuilt(p)
            listed = await _agrees(p, monkeypatch)
            assert sorted(listed) == sorted(r["u"] for r in rows)

            # A child without a name of its own: the folder is read from the store from then on.
            await g.query("MATCH (n:Table {urn: $u}) REMOVE n.displayName WITH n " + bh.parents_moved(h),
                          {"u": listed[500]})
            await _rebuilt(p)
            p.ops.clear()
            got = await _page(p, offset=1200)
            assert "children.page" in p.ops and "children.set.build" not in p.ops
            assert _facts(got) == _facts(await _store(p, monkeypatch, offset=1200))
        finally:
            await _drop(p, name)

    asyncio.run(run())
