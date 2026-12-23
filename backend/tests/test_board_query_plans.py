"""The Graph board's reads plan on indexes: no ``All Node Scan`` in the ``GRAPH.EXPLAIN`` of any
statement they send (plan PS0; after ``scripts/check_trace_query_plans.py``).

Each read runs through ``FalkorDBProvider`` — the method its endpoint calls, configured as
ContextEngine configures it for the scale estate's ontology — against a small scale estate
(``scripts/scale_estate.py``: every rule, a few thousand entities) seeded as
``scripts/bench_board_scale.py`` seeds it (the platform's labels, properties and indexes, the
urn→label cache filled as the write path fills it). Every statement a read sends is captured and
explained. A plan is the planner's choice of operators, not a measure of the data, so a small
graph says what a large one would.

Every read is explained twice: on a key that counts live, and on one whose board helpers are
written whole and trusted (``helpers_keeper.backfill_key``), where the reads that count children,
find the top level or walk up take the stored counts — each of those sends at least one statement
that reads them, so the stored path is the one explained. There, a container's pages also come from
its sorted set on the cache (R6.5): the read that starts its build, the build, and the pages it
serves are explained too. The top level there is explained in both its forms, whatever the
server's version picks (R6.3h): its roots sought in the parent count's index, and found walking
their parents. A statement that reads every node is explained as well, and must be seen to: a
renamed operator would otherwise let every read pass.

Needs a FalkorDB: skipped unless one answers at ``FALKORDB_HOST`` / ``FALKORDB_PORT`` (default
localhost:6379). It seeds its own graph (``boardplans_*``, deleted after) and keeps the provider's
cache in database 1 of that server unless ``BOARD_PLANS_CACHE_URL`` names another Redis. Plans
are the engine's: production pins FalkorDB 4.22.6 — falkordblite 0.10.0 bundles 4.18.3, 0.12 and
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


@pytest.fixture(scope="module", params=["counted live", "on helpers"])
def seeded(request):
    """The estate in a graph of its own, its helpers written whole when on helpers: (config,
    estate, sampler, whether on helpers)."""
    from backend.app.services.versioning.board_helpers import Helpers
    from backend.app.services.versioning.helpers_keeper import backfill_key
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
        if request.param == "on helpers":
            assert await backfill_key(graph, Helpers.of(["CONTAINS"])) == "ready"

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
    yield cfg, estate, sampler, request.param == "on helpers"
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


async def _children_from_a_set(p, e, s):
    from backend.app.providers import falkordb_children_sets as kids

    # A big container's pages from its sorted set on the cache (R6.5): its generation read by urn,
    # the build's one read of every child, and a page's children read back by urn. The 400-child
    # folder stands in for one past the threshold.
    kw = dict(edge_types=["CONTAINS"], limit=100, include_lineage_edges=False)
    held, kids.SET_MIN_CHILDREN = kids.SET_MIN_CHILDREN, 100
    try:
        await p.get_children_with_edges("r:0/f:0", **kw)          # the store's page; a build starts
        await p._children_sets().settle()
        page = await p.get_children_with_edges("r:0/f:0", offset=150, **kw)
        await p.get_children_with_edges("r:0/f:0", cursor=page.next_cursor, **kw)
    finally:
        kids.SET_MIN_CHILDREN = held


async def _children_batch(p, e, s):
    from backend.common.models.graph import ChildrenBatchParent

    parents = _first(e, "folder", "r:2", 3) + _first(e, "folder", "r:1", 2)
    for scope in ("siblings", "page"):
        await p.get_children_batch(
            [ChildrenBatchParent(urn=u, offset=5 if i == 0 else 0) for i, u in enumerate(parents)],
            edge_types=["CONTAINS"], lineage_edge_types=["FLOWS_TO"], limit=100,
            include_lineage_edges=True, lineage_scope=scope)


def _roots(p, by_index):
    """The top level's roots sought in the parent count's index, or found walking parents,
    whatever the server's version (``FalkorDBProvider._roots_by_index``)."""
    async def _pinned():
        return by_index

    p._roots_by_index = _pinned


async def _top_level_by_index(p, e, s):
    _roots(p, True)
    await _top_level(p, e, s)


async def _top_level_walking_parents(p, e, s):
    _roots(p, False)
    await _top_level(p, e, s)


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


async def _type_counts(p, e, s):
    counted = await p.count_entity_types()
    assert counted.counts and counted.counts.get("table"), counted


async def _type_page(p, e, s):
    from backend.common.models.graph import NodeQuery

    # As the Types tab asks for a type's page, and for one searched.
    page = await p.get_nodes_page(NodeQuery(entityTypes=["table"], offset=0, limit=50))
    assert page.nodes
    await p.get_nodes_page(NodeQuery(entityTypes=["table"], searchQuery="t", offset=50, limit=50))


async def _type_page_stored(p, e, s):
    from backend.common.models.graph import NodeQuery

    # As the Types tab pages a type of 25,000 or more: as the store keeps it, from its cursor; and
    # the seek on ids a page sends once a window comes back short, to learn where the store ends.
    page = await p.get_nodes_page(NodeQuery(entityTypes=["table"], order="stored", offset=0, limit=50))
    assert page.order == "stored" and page.nodes
    if page.has_more:
        await p.get_nodes_page(NodeQuery(entityTypes=["table"], order="stored", cursor=page.next_cursor,
                                         offset=page.next_offset, limit=50))
    assert await p._any_node_past(-1)


READS = {
    "children page": _children_page,
    "children page at a cursor and an offset": _children_offset_and_cursor,
    "children pages from a set": _children_from_a_set,
    "children batch": _children_batch,
    "top-level page": _top_level_by_index,
    "top-level page walking parents": _top_level_walking_parents,
    "ancestor chains": _ancestor_chains,
    "nodes by urn": _nodes_by_urn,
    "edges between": _edges_between,
    "type counts": _type_counts,
    "a type's page": _type_page,
    "a type's page in stored order": _type_page_stored,
}

# The reads that take the stored counts on a key whose helpers are trusted.
ON_HELPERS = {"children page", "children page at a cursor and an offset", "children pages from a set",
              "children batch",
              "top-level page", "top-level page walking parents", "ancestor chains", "nodes by urn",
              "a type's page", "a type's page in stored order"}
#: What a read on the helpers must send to be the form it is named for.
SENDS = {"top-level page": "n.gxPc = 0", "top-level page walking parents": "NOT (n)<-["}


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
    cfg, estate, sampler, on_helpers = seeded
    plans = asyncio.run(_explained(cfg, estate, sampler, READS[name]))
    assert plans, f"{name}: sent no statement"
    if on_helpers and name in ON_HELPERS:
        assert any("gxCc" in cypher or "gxPc" in cypher for cypher, _ in plans), \
            f"{name}: no statement read the stored counts"
    if on_helpers and name in SENDS:
        assert any(SENDS[name] in cypher for cypher, _ in plans), f"{name}: sent no {SENDS[name]!r}"
    if on_helpers and name == "children pages from a set":
        assert any("UNWIND $urns AS u" in cypher for cypher, _ in plans), f"{name}: no page came from the set"
    scans = [(cypher, plan) for cypher, plan in plans if any("All Node Scan" in line for line in plan)]
    assert not scans, f"{name}: {len(scans)} of {len(plans)} statements scan every node:\n" + "\n\n".join(
        f"{cypher}\n" + "\n".join(plan) for cypher, plan in scans)


def test_a_statement_that_reads_every_node_is_seen_to(seeded):
    """The control: the operator the reads above must not plan is named as this engine names it."""
    from backend.scripts import bench_board_scale as bench

    cfg, _estate, _sampler, _on_helpers = seeded

    async def run():
        p = await bench.connect(cfg)
        try:
            return (await p._graph.explain("MATCH (n) WHERE n.displayName = $name RETURN n", {"name": "x"})).plan
        finally:
            await p.close()

    plan = asyncio.run(run())
    assert any("All Node Scan" in line for line in plan), plan


def test_the_helpers_keeper_seeks_the_nodes_it_reads_and_writes(seeded):
    """The keeper's statements (``helpers_keeper``) find their nodes by id seeks: a backfill
    window and its words, the drift check's sample and the count of nodes the helpers miss. None
    scans every node, let alone once per row: FalkorDB seeks an id held in a variable or a
    parameter, not one read from a row's map (``falkordb_materialize`` notes the same). The key's
    largest id (``_MAX_ID``), read once a pass, is the one statement that reads every node."""
    from falkordb.asyncio import FalkorDB

    from backend.app.services.versioning import helpers_keeper as keeper
    from backend.app.services.versioning.board_helpers import Helpers

    cfg, _estate, _sampler, _on_helpers = seeded
    helpers = Helpers.of(["CONTAINS"])
    statements = {
        "a backfill window": (keeper.window_cypher(helpers), {"lo": 0, "hi": 500}),
        "its words": (keeper._WORDS, {"rows": [{"i": 1, "w": "a b"}, {"i": 2, "w": None}]}),
        "the drift check's sample": (keeper.drift_cypher(helpers), {"ids": [1, 2, 3]}),
        "the nodes the helpers miss": (keeper._UNKEPT, {"lo": 0, "hi": 500}),
    }

    async def explain():
        graph = FalkorDB(host=HOST, port=PORT).select_graph(cfg["graph"])
        return {what: (await graph.explain(cypher, params)).plan
                for what, (cypher, params) in statements.items()}

    plans = asyncio.run(explain())
    for what, plan in plans.items():
        assert not any("All Node Scan" in line for line in plan), f"{what} scans every node:\n" + "\n".join(plan)
        assert any("NodeByIdSeek" in line for line in plan), f"{what} seeks no id:\n" + "\n".join(plan)
