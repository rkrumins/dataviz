"""Reads on stored child counts (R6.3a), against a live FalkorDB.

On a key whose board helpers are written whole and trusted (``helpers_keeper.backfill_key``),
every read that counts children takes each count from ``gxCc`` — and answers exactly what it
answers counting them, with the operator's switch (``GRAPH_HELPERS_READS=0``) sending the same
read live:
- on the scale estate's rules (``scripts/scale_estate.py``: wide containers, chains to depth 30,
  shared folders, the cycle, columns), seeded as the board benchmark seeds it: the top level (first
  page, at a cursor, one type), a children page (first, at a cursor, at an offset), a children
  batch (both lineage scopes), get_children, get_node, nodes by urn, a type's page and the trace's
  nodes batch;
- on a key written by hand with what the estate lacks: parallel copies of a containment
  relationship (equal properties and not), a second spelling of a containment type (a child held
  through both), a self-loop, a cycle, and a relationship of another type.

Doubted (the stamp marked dirty and the graph's generation bumped, as the projector and the keeper
do), the very next read counts live, and still answers the same.

The top level, trusted, is each label's nodes whose stored parent count is 0 (R6.3b): the same
entities as walking each node's parents, with no type named (every label the key holds but the
platform's own) as with types named, at a cursor, by a search and descending; each statement
seeks them in that count's index. Where the engine's indexes may have lost their zeros (R6.3h,
``falkordb_engine``) each label's roots are found walking their parents instead, label by label,
and answer the same. Each form is pinned here (these keys were never loaded again; the reload
test is ``test_board_roots_reload_live.py``); the reads that compare answers take whichever form
the server's version gives.

Needs a FalkorDB at FALKORDB_HOST / FALKORDB_PORT (default localhost:6379) and RUN_FALKOR_LIVE=1;
seeds its own graphs (deleted after) and keeps the provider's cache in database 1 of that server
unless BOARD_PLANS_CACHE_URL names another Redis.

Run:  RUN_FALKOR_LIVE=1 FALKORDB_HOST=localhost FALKORDB_PORT=6379 \\
      python -m pytest tests/integration/test_board_stored_counts_live.py -q
"""
from __future__ import annotations

import asyncio
import copy
import os
import uuid

import pytest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.getenv("RUN_FALKOR_LIVE") != "1",
                       reason="Set RUN_FALKOR_LIVE=1 (with FalkorDB reachable) to read on stored counts."),
]

HOST = os.getenv("FALKORDB_HOST", "localhost")
PORT = int(os.getenv("FALKORDB_PORT", "6379"))
CACHE_URL = os.getenv("BOARD_PLANS_CACHE_URL", f"redis://{HOST}:{PORT}/1")


def _spec():
    """The estate's rules on a few thousand entities, as the plan-shape test takes them."""
    from backend.scripts.scale_estate import load_spec

    spec = copy.deepcopy(load_spec())
    spec.update(roots=3, orphans=30, wide={"r:0/f:0": 400, "r:1/f:0": 150})
    spec["levels"] = [{"share": 1, "fan": 30}, {"share": 0.3, "fan": 12}, {"share": 0.3, "fan": 6}]
    spec["chains"] = {"every": 20, "fan": 3, "depth": 30}
    spec["shared"] = {"every": 4, "depth": 2}
    spec["lineage"] = {"every": 3, "hubs": 3}
    return spec


def _graph(name):
    from falkordb.asyncio import FalkorDB

    return FalkorDB(host=HOST, port=PORT).select_graph(name)


async def _backfill(name):
    from backend.app.services.versioning.board_helpers import Helpers
    from backend.app.services.versioning.helpers_keeper import backfill_key

    assert await backfill_key(_graph(name), Helpers.of(["CONTAINS"])) == "ready"


async def _drop(cfg):
    import redis.asyncio as aioredis

    from backend.scripts import bench_board_scale as bench

    await _graph(cfg["graph"]).delete()
    cache = aioredis.Redis.from_url(CACHE_URL, decode_responses=True)
    ns = bench.make_provider(cfg)._cache_ns
    async for key in cache.scan_iter(match=f"{ns}:*"):
        await cache.delete(key)
    await cache.aclose()


@pytest.fixture(scope="module")
def estate():
    """The scale estate in a graph of its own, its helpers written whole: (config, estate, sampler)."""
    from backend.scripts import bench_board_scale as bench
    from backend.scripts.scale_estate import ScaleEstate

    cfg = {"host": HOST, "port": PORT, "graph": f"boardcounts_{uuid.uuid4().hex[:8]}",
           "cache_url": CACHE_URL, "resultset_size": 0}
    est, sampler = ScaleEstate(_spec()), bench.Sampler(keep=500)

    async def seed():
        import redis.asyncio as aioredis

        cache = aioredis.Redis.from_url(CACHE_URL, decode_responses=True)
        label_key = bench.make_provider(cfg)._urn_label_key()
        await bench.seed(_graph(cfg["graph"]), est, None, cache, label_key, sampler, 2000, 60_000)
        await bench.connect_and_index(cfg)
        await bench.wait_for_indexes(_graph(cfg["graph"]), timeout_s=120)
        await cache.aclose()
        await _backfill(cfg["graph"])

    asyncio.run(seed())
    yield cfg, est, sampler
    asyncio.run(_drop(cfg))


def _pin_roots(monkeypatch, by_index):
    """The top level's roots sought in the parent count's index, or found walking parents,
    whatever the server's version."""
    from backend.app.providers.falkordb_provider import FalkorDBProvider

    async def _pinned(self):
        return by_index

    monkeypatch.setattr(FalkorDBProvider, "_roots_by_index", _pinned)


async def _provider(cfg):
    """The board's provider on ``cfg``'s graph, as ContextEngine configures it, looking at the
    graph's generation before every read (production: at most every 2 s)."""
    from backend.app.providers.graph_generation import GraphRebuildWatch
    from backend.scripts import bench_board_scale as bench

    p = await bench.connect(cfg)
    p._rebuild_watch = GraphRebuildWatch(interval_s=0.0)
    await p.get_ontology_metadata()                 # the observed spellings, as ContextEngine reads them
    return p


def _plain(value):
    """A read's answer as data, lists of nodes in urn order and of relationships in their own: a
    count's grouping orders rows its own way, and neither form orders the relationships between
    one parent and one child (two spellings, parallel copies)."""
    if hasattr(value, "model_dump"):
        value = value.model_dump()
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        items = [_plain(v) for v in value]
        if items and all(isinstance(i, dict) and ("urn" in i or "source_urn" in i) for i in items):
            items.sort(key=lambda i: (str(i.get("urn", "")), repr(i)))
        return items
    return value


async def _both(p, read, monkeypatch):
    """``read``'s answer on the stored counts, the statements it sent, and its answer counting."""
    from backend.scripts import bench_board_scale as bench

    rec = bench.Recorder(p, 0, keep_statements=True)
    stored = await read(p)
    sent = [c for c in rec.statements if "childCount" in c]
    monkeypatch.setenv("GRAPH_HELPERS_READS", "0")
    try:
        counted = await read(p)
    finally:
        monkeypatch.delenv("GRAPH_HELPERS_READS")
    return _plain(stored), sent, _plain(counted)


def _first(est, kind, under, n):
    return [u for u in est.children_of(under) if est.kind_of(u) == kind][:n]


async def _top_level(p, est, s):
    kw = dict(root_entity_types=["domain"], limit=20, include_child_count=True)
    first = await p.get_top_level_or_orphan_nodes(entity_types=["domain", "folder", "table", "column"], **kw)
    after = await p.get_top_level_or_orphan_nodes(entity_types=["domain", "folder", "table", "column"],
                                                  cursor=first.next_cursor, known_total_count=first.total_count,
                                                  **kw)
    tables = await p.get_top_level_or_orphan_nodes(entity_types=["table"], **kw)
    # The board's own request names no type: every label the key holds.
    board = await p.get_top_level_or_orphan_nodes(**kw)
    down = await p.get_top_level_or_orphan_nodes(sort_direction="desc", **kw)
    assert board.next_cursor and down.next_cursor, "the top level fits one page: no cursor read"
    return [first, after, tables, board, down,
            await p.get_top_level_or_orphan_nodes(cursor=board.next_cursor, **kw),
            await p.get_top_level_or_orphan_nodes(cursor=down.next_cursor, sort_direction="desc", **kw),
            await p.get_top_level_or_orphan_nodes(search_query="1", **kw)]


async def _children_pages(p, est, s):
    kw = dict(edge_types=["CONTAINS"], lineage_edge_types=["FLOWS_TO"], limit=100,
              include_lineage_edges=True, lineage_scope="siblings")
    out = [await p.get_children_with_edges("r:2", **kw)]
    first = await p.get_children_with_edges("r:0/f:0", **kw)
    out += [first, await p.get_children_with_edges("r:0/f:0", cursor=first.next_cursor, **kw),
            await p.get_children_with_edges("r:0/f:0", offset=200, **kw)]
    for urn in s.second_parent[:5] + s.pools["bottom"][:3] + s.pools["table"][:3]:
        out.append(await p.get_children_with_edges(urn, **kw))
    return out


async def _children_batch(p, est, s):
    from backend.common.models.graph import ChildrenBatchParent

    parents = _first(est, "folder", "r:2", 3) + _first(est, "folder", "r:1", 2) + s.pools["table"][:3]
    out = []
    for scope in ("siblings", "page"):
        out.append(await p.get_children_batch(
            [ChildrenBatchParent(urn=u, offset=5 if i == 0 else 0) for i, u in enumerate(parents)],
            edge_types=["CONTAINS"], lineage_edge_types=["FLOWS_TO"], limit=100,
            include_lineage_edges=True, lineage_scope=scope))
    return out


async def _get_children(p, est, s):
    return [await p.get_children(u, edge_types=["CONTAINS"], limit=50)
            for u in ["r:2", "r:0/f:0", *s.second_parent[:3], *s.pools["table"][:2]]]


def _urns(s):
    return (s.pools["1"][:10] + s.pools["2"][:20] + s.pools["3"][:10] + s.pools["deep"][:10]
            + s.pools["column"][:10] + s.second_parent[:5] + ["r:0", "r:1", "o:3"])


async def _get_node(p, est, s):
    return [await p.get_node(u) for u in _urns(s)[:25]]


async def _nodes_by_urn(p, est, s):
    from backend.common.models.graph import NodeQuery

    urns = _urns(s)
    return await p.get_nodes(NodeQuery(urns=urns, limit=len(urns), include_child_count=True))


async def _type_pages(p, est, s):
    from backend.common.models.graph import NodeQuery

    return [await p.get_nodes_page(NodeQuery(entity_types=[t], limit=50, offset=o, include_child_count=True))
            for t in ("folder", "table") for o in (0, 50)]


async def _nodes_batch(p, est, s):
    return await p.get_nodes_batch(_urns(s))


READS = {"the top level": _top_level, "children pages": _children_pages, "a children batch": _children_batch,
         "get_children": _get_children, "get_node": _get_node, "nodes by urn": _nodes_by_urn,
         "a type's pages": _type_pages, "the trace's nodes batch": _nodes_batch}


@pytest.mark.parametrize("name", list(READS))
def test_a_read_on_stored_counts_answers_as_it_does_counting(estate, name, monkeypatch):
    cfg, est, s = estate

    async def run():
        p = await _provider(cfg)
        try:
            return await _both(p, lambda q: READS[name](q, est, s), monkeypatch)
        finally:
            await p.close()

    stored, sent, counted = asyncio.run(run())
    assert sent and all("gxCc" in c for c in sent), f"{name}: a statement counted: {sent}"
    assert stored == counted


def test_a_doubt_counts_the_next_read_live(estate, monkeypatch):
    """The projector or the keeper marks the stamp and bumps the graph's generation: the next
    read counts, and answers the same."""
    from backend.app.providers.graph_generation import bump_graph_generation
    from backend.app.services.versioning.board_helpers import MARK_DIRTY
    from backend.scripts import bench_board_scale as bench

    from backend.app.services.aggregation import redis_client

    cfg, est, s = estate

    async def run():
        # The bus the bump is sent on and the provider reads generations from: this loop's (a
        # client made in an earlier test's loop loses the bump).
        redis_client._client = None
        p = await _provider(cfg)
        try:
            before = _plain(await _children_pages(p, est, s))
            await _graph(cfg["graph"]).query(MARK_DIRTY)
            await bump_graph_generation(cfg["graph"], reason="test: board helpers doubted")
            rec = bench.Recorder(p, 0, keep_statements=True)
            after = _plain(await _children_pages(p, est, s))
            return before, [c for c in rec.statements if "childCount" in c], after
        finally:
            await p.close()
            await _backfill(cfg["graph"])               # trusted again for the other tests
            await redis_client.close_redis()

    before, sent, after = asyncio.run(run())
    assert sent and not any("gxCc" in c for c in sent)
    assert before == after


# ── a key written by hand ─────────────────────────────────────────────────────────────────

_HAND = [
    # (source, type, target, properties)
    ("d:1", "CONTAINS", "s:1", {"eid": "e1"}),
    ("d:1", "CONTAINS", "s:1", {"eid": "e1"}),       # a parallel copy, equal properties
    ("d:1", "CONTAINS", "s:2", {"eid": "e2"}),
    ("d:1", "CONTAINS", "s:2", {"eid": "e3"}),       # a parallel copy, other properties
    ("d:1", "contains", "s:3", {"eid": "e4"}),       # the type's other spelling
    ("s:1", "CONTAINS", "t:1", {"eid": "e5"}),
    ("s:1", "CONTAINS", "t:2", {"eid": "e6"}),
    ("s:2", "CONTAINS", "s:2", {"eid": "e7"}),       # a self-loop
    ("s:3", "CONTAINS", "t:3", {"eid": "e8"}),
    ("t:3", "CONTAINS", "s:3", {"eid": "e9"}),       # a cycle
    ("t:1", "FLOWS_TO", "t:2", {"eid": "e10"}),      # not containment
    ("d:2", "CONTAINS", "t:1", {"eid": "e11"}),      # a second parent
    ("d:2", "contains", "t:1", {"eid": "e12"}),      # the same child, through the other spelling
    ("d:2", "contains", "s:4", {"eid": "e13"}),      # held only through the other spelling
    ("s:5", "CONTAINS", "s:5", {"eid": "e14"}),      # its own only parent
    ("t:4", "CONTAINS", "t:5", {"eid": "e15"}),
    ("t:5", "CONTAINS", "t:4", {"eid": "e16"}),      # a cycle no way leads into
    ("t:6", "FLOWS_TO", "t:2", {"eid": "e17"}),      # no parent, only a relationship of another type
]


@pytest.fixture(scope="module")
def hand():
    cfg = {"host": HOST, "port": PORT, "graph": f"boardcounts_hand_{uuid.uuid4().hex[:8]}",
           "cache_url": CACHE_URL, "resultset_size": 0}
    kinds = {"d": "domain", "s": "folder", "t": "table"}

    async def seed():
        g = _graph(cfg["graph"])
        urns = sorted({u for a, _, b, _ in _HAND for u in (a, b)})
        for u in urns:
            await g.query(f"CREATE (:{kinds[u[0]]} {{urn: $u, displayName: $u, entityType: $t}})",
                          {"u": u, "t": kinds[u[0]]})
        for a, rel, b, props in _HAND:
            await g.query(f"MATCH (a {{urn: $a}}), (b {{urn: $b}}) CREATE (a)-[r:{rel}]->(b) "
                          "SET r.eid = $eid", {"a": a, "b": b, "eid": props["eid"]})
        await _backfill(cfg["graph"])

    asyncio.run(seed())
    yield cfg
    asyncio.run(_drop(cfg))


async def _hand_reads(p):
    from backend.common.models.graph import ChildrenBatchParent, NodeQuery

    urns = ["d:1", "d:2", "s:1", "s:2", "s:3", "t:1", "t:2", "t:3"]
    kw = dict(edge_types=["CONTAINS"], lineage_edge_types=["FLOWS_TO"], limit=10, include_lineage_edges=True)
    return {
        "top": await p.get_top_level_or_orphan_nodes(entity_types=["domain", "folder", "table"], limit=20,
                                                     include_child_count=True),
        "pages": [await p.get_children_with_edges(u, **kw) for u in urns],
        "batch": await p.get_children_batch([ChildrenBatchParent(urn=u, offset=0) for u in urns], **kw),
        "children": [await p.get_children(u, edge_types=["CONTAINS"]) for u in urns],
        "node": [await p.get_node(u) for u in urns],
        "nodes": await p.get_nodes(NodeQuery(urns=urns, limit=len(urns), include_child_count=True)),
        "batch nodes": await p.get_nodes_batch(urns),
    }


def _counts(value, out=None):
    """Every child count in an answer, by urn."""
    out = {} if out is None else out
    if isinstance(value, dict):
        if "urn" in value and ("childCount" in value or "child_count" in value):
            out.setdefault(value["urn"], set()).add(value.get("childCount", value.get("child_count")))
        for v in value.values():
            _counts(v, out)
    elif isinstance(value, list):
        for v in value:
            _counts(v, out)
    return out


def _uncounted(value):
    """An answer with its child counts taken out."""
    if isinstance(value, dict):
        return {k: _uncounted(v) for k, v in value.items() if k not in ("childCount", "child_count")}
    if isinstance(value, list):
        return [_uncounted(v) for v in value]
    return value


def test_parallel_copies_spellings_loops_and_cycles(hand, monkeypatch):
    """The same pages as counting, and each count a recount of the node's children (every
    spelling; each child once, however many relationships reach it), as the top level and an
    entity's details count them live. A page and get_children count a child's own children per
    relationship that reached it, so a child reached twice shows twice its count there: the stored
    count does not."""
    async def run():
        p = await _provider(hand)
        try:
            answers = await _both(p, _hand_reads, monkeypatch)
            res = await _graph(hand["graph"]).ro_query(
                "MATCH (n) WHERE n.urn IS NOT NULL "
                "OPTIONAL MATCH (n)-[o]->(x) WHERE toUpper(type(o)) = 'CONTAINS' "
                "RETURN n.urn, count(DISTINCT x)")
            return answers, {r[0]: r[1] for r in res.result_set}
        finally:
            await p.close()

    (stored, sent, counted), truth = asyncio.run(run())
    assert sent and all("gxCc" in c for c in sent)
    assert _uncounted(stored) == _uncounted(counted)
    seen = _counts(stored)
    assert seen and all(got == {truth[urn]} for urn, got in seen.items()), (seen, truth)
    doubled = {urn for urn, got in _counts(counted).items() if got != {truth[urn]}}
    assert doubled <= {"s:1", "s:2"}, doubled          # the children reached twice


@pytest.mark.parametrize("by_index", [True, False], ids=["sought in the index", "walking parents"])
def test_the_top_level_by_the_stored_parent_count(hand, monkeypatch, by_index):
    """The entities no containment relationship of either spelling reaches: not one held only
    through the other spelling, nor one that holds itself, nor a cycle no way leads into; one with
    only a relationship of another type is. Never the platform's own nodes (the key's stamp).
    With no type named and with types named, the same as walking each node's parents, whether
    the roots are sought in the parent count's index or found walking parents."""
    _pin_roots(monkeypatch, by_index)

    async def reads(p):
        kw = dict(limit=20, include_child_count=True)
        return [await p.get_top_level_or_orphan_nodes(**kw),
                await p.get_top_level_or_orphan_nodes(entity_types=["domain", "folder", "table"], **kw)]

    async def run():
        p = await _provider(hand)
        try:
            return await _both(p, reads, monkeypatch)
        finally:
            await p.close()

    stored, sent, counted = asyncio.run(run())
    assert sent and all(("n.gxPc = 0" in c) is by_index and ("NOT (n)<-[" in c) is not by_index
                        and "gxCc" in c for c in sent), sent
    assert stored == counted
    for answer in stored:
        assert [n["urn"] for n in answer["nodes"]] == ["d:1", "d:2", "t:6"], answer
        assert answer["total_count"] == 3


def test_the_top_level_seeks_its_roots_in_the_parent_counts_index(estate, monkeypatch):
    """Each label's branch is an index scan on the parent count: no label scanned, no node's
    relationships walked, at a cursor and with a search too (tested past the WITH)."""
    from backend.scripts import bench_board_scale as bench

    cfg, est, s = estate
    _pin_roots(monkeypatch, True)

    async def run():
        p = await _provider(cfg)
        try:
            rec = bench.Recorder(p, 0, keep_statements=True)
            await _top_level(p, est, s)
            return [(c, (await p._graph.explain(c, seen["params"])).plan)
                    for c, seen in rec.statements.items() if "n.gxPc = 0" in c]
        finally:
            await p.close()

    plans = asyncio.run(run())
    assert plans
    for cypher, plan in plans:
        ops = "\n".join(plan)
        assert ops.count("Node By Index Scan") == cypher.count("n.gxPc = 0"), f"{cypher}\n{ops}"
        assert not any(op in ops for op in ("All Node Scan", "Label Scan", "Conditional Traverse")), \
            f"{cypher}\n{ops}"


def test_walking_parents_each_label_is_scanned_for_its_roots_never_every_node(estate, monkeypatch):
    """Where the index can't be trusted, each label's branch scans that label and tests each of its
    nodes for a parent: never every node of the key. The scan is seen, so a renamed operator
    can't make the test above pass by finding none."""
    from backend.scripts import bench_board_scale as bench

    cfg, est, s = estate
    _pin_roots(monkeypatch, False)

    async def run():
        p = await _provider(cfg)
        try:
            rec = bench.Recorder(p, 0, keep_statements=True)
            await _top_level(p, est, s)
            return [(c, (await p._graph.explain(c, seen["params"])).plan)
                    for c, seen in rec.statements.items() if "NOT (n)<-[" in c and "gxCc" in c]
        finally:
            await p.close()

    plans = asyncio.run(run())
    assert plans
    for cypher, plan in plans:
        ops = "\n".join(plan)
        assert ops.count("Node By Label Scan") == cypher.count("NOT (n)<-["), f"{cypher}\n{ops}"
        assert "All Node Scan" not in ops and "gxPc" not in cypher, f"{cypher}\n{ops}"
