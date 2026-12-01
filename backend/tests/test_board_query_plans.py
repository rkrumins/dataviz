"""The Graph board's reads plan on indexes: no ``All Node Scan`` in the ``GRAPH.EXPLAIN`` of any
statement they send (plan PS0; after ``scripts/check_trace_query_plans.py``).

Each read runs through ``FalkorDBProvider`` — the method its endpoint calls, configured as
ContextEngine configures it for the scale estate's ontology — against a small scale estate
(``scripts/scale_estate.py``: every rule, a few thousand entities) seeded as
``scripts/bench_board_scale.py`` seeds it (the platform's labels, properties and indexes, the
urn→label cache filled as the write path fills it). Every statement a read sends is captured and
explained. A plan is the planner's choice of operators, not a measure of the data, so a small
graph says what a large one would.

Needs a FalkorDB: skipped unless one answers at ``FALKORDB_HOST`` / ``FALKORDB_PORT`` (default
localhost:6379). It seeds its own graph (``boardplans_*``, deleted after) and keeps the provider's
cache in database 1 of that server unless ``BOARD_PLANS_CACHE_URL`` names another Redis. Plans
are the engine's: production pins FalkorDB 4.18 — falkordblite 0.10.0 bundles 4.18.3, 0.12 and
later bundle 6.2, where the ancestor walk plans an All Node Scan.

Run:  FALKORDB_HOST=localhost FALKORDB_PORT=6379 python -m pytest tests/test_board_query_plans.py -q
"""
import asyncio
import copy
import os
import uuid

import pytest

HOST = os.getenv("FALKORDB_HOST", "localhost")
PORT = int(os.getenv("FALKORDB_PORT", "6379"))
CACHE_URL = os.getenv("BOARD_PLANS_CACHE_URL", f"redis://{HOST}:{PORT}/1")


def _falkordb_available() -> bool:
    try:
        import redis

        modules = redis.Redis(host=HOST, port=PORT, socket_connect_timeout=2).execute_command("MODULE", "LIST")
        return any(b"graph" in (m.get(b"name") or m.get("name") or b"") if isinstance(m, dict)
                   else b"graph" in m for m in modules)
    except Exception:
        return False


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not _falkordb_available(),
                       reason=f"no FalkorDB at {HOST}:{PORT} (set FALKORDB_HOST / FALKORDB_PORT)"),
]


def _spec():
    """The estate's rules on a few thousand entities (every rule reached: wide containers, chains
    to depth 30, shared folders, the cycle, columns, both flows)."""
    from backend.scripts.scale_estate import load_spec

    spec = copy.deepcopy(load_spec())
    spec.update(roots=3, orphans=30, wide={"r:0/f:0": 400, "r:1/f:0": 150})
    spec["levels"] = [{"share": 1, "fan": 30}, {"share": 0.3, "fan": 12}, {"share": 0.3, "fan": 6}]
    spec["chains"] = {"every": 20, "fan": 3, "depth": 30}
    spec["shared"] = {"every": 4, "depth": 2}
    spec["lineage"] = {"every": 3, "hubs": 3}
    return spec


@pytest.fixture(scope="module")
def seeded():
    """The estate in a graph of its own: (config, estate, sampler)."""
    from backend.scripts import bench_board_scale as bench
    from backend.scripts.scale_estate import ScaleEstate

    cfg = {"host": HOST, "port": PORT, "graph": f"boardplans_{uuid.uuid4().hex[:8]}",
           "cache_url": CACHE_URL, "resultset_size": 0}
    estate, sampler = ScaleEstate(_spec()), bench.Sampler(keep=500)

    async def seed():
        import redis.asyncio as aioredis
        from falkordb.asyncio import FalkorDB

        graph = FalkorDB(host=HOST, port=PORT).select_graph(cfg["graph"])
        cache = aioredis.Redis.from_url(CACHE_URL, decode_responses=True)
        label_key = bench.make_provider(cfg)._urn_label_key()
        await bench.seed(graph, estate, None, cache, label_key, sampler, 2000, 60_000)
        await bench.connect_and_index(cfg)
        await bench.wait_for_indexes(graph, timeout_s=120)
        await cache.aclose()

    async def drop():
        import redis.asyncio as aioredis
        from falkordb.asyncio import FalkorDB

        await FalkorDB(host=HOST, port=PORT).select_graph(cfg["graph"]).delete()
        cache = aioredis.Redis.from_url(CACHE_URL, decode_responses=True)
        ns = bench.make_provider(cfg)._cache_ns
        async for key in cache.scan_iter(match=f"{ns}:*"):
            await cache.delete(key)
        await cache.aclose()

    asyncio.run(seed())
    yield cfg, estate, sampler
    asyncio.run(drop())


def _first(estate, kind, under, n):
    """``n`` of what ``under`` holds of ``kind``, in rule order."""
    return [u for u in estate.children_of(under) if estate.kind_of(u) == kind][:n]


async def _children_page(p, e, s):
    await p.get_children_with_edges("r:2", edge_types=["CONTAINS"], lineage_edge_types=["FLOWS_TO"],
                                    limit=100, include_lineage_edges=True, lineage_scope="siblings")


async def _children_offset_and_cursor(p, e, s):
    kw = dict(edge_types=["CONTAINS"], lineage_edge_types=["FLOWS_TO"], limit=100,
              include_lineage_edges=True, lineage_scope="siblings")
    first = await p.get_children_with_edges("r:0/f:0", **kw)
    await p.get_children_with_edges("r:0/f:0", cursor=first.next_cursor, **kw)
    await p.get_children_with_edges("r:0/f:0", offset=200, **kw)
    await p.get_children_with_edges("r:2", offset=10, lineage_scope="page",
                                    **{k: v for k, v in kw.items() if k != "lineage_scope"})


async def _children_batch(p, e, s):
    from backend.common.models.graph import ChildrenBatchParent

    parents = _first(e, "folder", "r:2", 3) + _first(e, "folder", "r:1", 2)
    for scope in ("siblings", "page"):
        await p.get_children_batch(
            [ChildrenBatchParent(urn=u, offset=5 if i == 0 else 0) for i, u in enumerate(parents)],
            edge_types=["CONTAINS"], lineage_edge_types=["FLOWS_TO"], limit=100,
            include_lineage_edges=True, lineage_scope=scope)


async def _top_level(p, e, s):
    kw = dict(root_entity_types=["domain"], limit=20, include_child_count=True)
    first = await p.get_top_level_or_orphan_nodes(entity_types=["domain", "folder", "table", "column"], **kw)
    await p.get_top_level_or_orphan_nodes(entity_types=["domain", "folder", "table", "column"],
                                          cursor=first.next_cursor, known_total_count=first.total_count, **kw)
    await p.get_top_level_or_orphan_nodes(entity_types=["table"], **kw)


async def _ancestor_chains(p, e, s):
    from backend.scripts.bench_board_scale import COLD

    urns = (s.pools["bottom"][:5] + s.pools["deep"][:10] + s.pools["3"][:10] + s.pools["2"][:10]
            + s.pools["column"][:10] + s.second_parent[:5])
    assert s.pools["bottom"] and s.second_parent, "the estate reaches neither a chain's bottom nor a shared folder"
    token = COLD.set(True)          # walked, not read from the chain cache
    try:
        chains = await p.get_ancestor_chains(urns)
    finally:
        COLD.reset(token)
    assert set(chains) == set(urns), "chains left unknown"


async def _nodes_by_urn(p, e, s):
    from backend.common.models.graph import NodeQuery

    urns = s.pools["1"][:10] + s.pools["2"][:20] + s.pools["column"][:10] + ["r:0", "o:3"]
    nodes = await p.get_nodes(NodeQuery(urns=urns, limit=len(urns), include_child_count=True))
    assert len(nodes) == len(urns)


async def _edges_between(p, e, s):
    from backend.common.models.graph import EdgeQuery

    drawn = ["r:2", *e.children_of("r:2")[:20]]
    for folder in _first(e, "folder", "r:2", 2):
        drawn += e.children_of(folder)[:10]
    await p.get_edges(EdgeQuery(source_urns=drawn, target_urns=drawn, limit=50_000))
    # A few pairs: both ends bound by their urn indexes.
    await p.get_edges(EdgeQuery(source_urns=drawn[:3], target_urns=drawn[1:4], limit=100))


READS = {
    "children page": _children_page,
    "children page at a cursor and an offset": _children_offset_and_cursor,
    "children batch": _children_batch,
    "top-level page": _top_level,
    "ancestor chains": _ancestor_chains,
    "nodes by urn": _nodes_by_urn,
    "edges between": _edges_between,
}


async def _explained(cfg, estate, sampler, read):
    """Each statement ``read`` sends, with its plan."""
    from backend.scripts import bench_board_scale as bench

    p = await bench.connect(cfg)
    try:
        rec = bench.Recorder(p, 0, keep_statements=True)
        await read(p, estate, sampler)
        plans = []
        for cypher, seen in rec.statements.items():
            plans.append((cypher, (await p._graph.explain(cypher, seen["params"])).plan))
        return plans
    finally:
        await p.close()


@pytest.mark.parametrize("name", list(READS))
def test_board_read_plans_on_indexes(seeded, name):
    cfg, estate, sampler = seeded
    plans = asyncio.run(_explained(cfg, estate, sampler, READS[name]))
    assert plans, f"{name}: sent no statement"
    scans = [(cypher, plan) for cypher, plan in plans if any("All Node Scan" in line for line in plan)]
    assert not scans, f"{name}: {len(scans)} of {len(plans)} statements scan every node:\n" + "\n\n".join(
        f"{cypher}\n" + "\n".join(plan) for cypher, plan in scans)
