"""LIVE: the canvas's reads on a source whose node identity is MAPPED.

A data source keyed by ``id`` holds nodes the aggregation's identity stamp has
not reached — no ``urn``. Measured on a real engine before the fix: expanding a
container with sibling lineage (what the Context View does for every
container) and reading the edges from or around a node raised ``GraphEdge``
validation errors (500s); an unstamped container listed no children; lineage
into an unstamped node was missing. The string-matching unit fakes
(``test_canvas_reads_identity.py``) pin the Cypher; this pins what the engine
answers.

Run (as ``test_trace_closure_live.py``): FALKORDB_HOST / FALKORDB_PORT at a
FalkorDB; skipped when it is unreachable.
"""
import os
import uuid

import pytest

from backend.app.providers.falkordb_provider import (
    AggRunMeta, FalkorDBProvider, _encode_keyset_cursor, _ident_match,
)
from backend.common.models.graph import ChildrenBatchParent, EdgeQuery, GraphEdge, GraphNode, NodeQuery

pytestmark = pytest.mark.integration

#: t1 is stamped (urn == id); t2 and c2, c3 carry only `id`; c4 a native urn;
#: ghost has no identity at all.
#:     t1 ⊃ c1, c2        t2 ⊃ c3, c4, ghost
#:     c1 -> c2 -> c3 -> c4      c2 -> ghost
SEED = """
CREATE
 (t1:Table  {urn:'t1', id:'t1', urnSource:'id', name:'orders'}),
 (t2:Table  {id:'t2', name:'orders_clean'}),
 (c1:Column {urn:'c1', id:'c1', urnSource:'id', name:'a_id'}),
 (c2:Column {id:'c2', name:'b_amount'}),
 (c3:Column {id:'c3', name:'c_amount'}),
 (c4:Column {urn:'c4', name:'d_total'}),
 (ghost:Column {name:'ghost'}),
 (t1)-[:CONTAINS]->(c1), (t1)-[:CONTAINS]->(c2),
 (t2)-[:CONTAINS]->(c3), (t2)-[:CONTAINS]->(c4), (t2)-[:CONTAINS]->(ghost),
 (c1)-[:FLOWS_TO]->(c2), (c2)-[:FLOWS_TO]->(c3), (c3)-[:FLOWS_TO]->(c4),
 (c2)-[:FLOWS_TO]->(ghost)
"""


@pytest.fixture()
async def mapped():
    p = FalkorDBProvider(
        host=os.getenv("FALKORDB_HOST", "falkordb"),
        port=int(os.getenv("FALKORDB_PORT", "6379")),
        graph_name=f"gvt_mapped_reads_{uuid.uuid4().hex[:8]}",
    )
    try:
        await p._ensure_connected()
    except Exception as exc:  # pragma: no cover - env-dependent
        pytest.skip(f"FalkorDB unreachable: {exc}")
    try:
        p.set_containment_edge_types(["CONTAINS"])
        p.set_node_identity("id", None)
        await p._query(SEED)
        await p.ensure_indices(["Table", "Column"])
        yield p
    finally:
        try:
            await p._graph.delete()
        except Exception as exc:  # pragma: no cover - cleanup best effort
            print(f"WARNING: leaked test graph {p._graph_name!r} ({exc})")


def _pairs(edges):
    return sorted((e.source_urn, e.target_urn) for e in edges)


@pytest.mark.parametrize("scope", ["page", "siblings"])
async def test_an_unstamped_container_expands_with_its_lineage(mapped, scope):
    r = await mapped.get_children_with_edges(
        "t2", ["CONTAINS"], ["FLOWS_TO"], lineage_scope=scope)
    assert sorted(c.urn for c in r.children) == ["c3", "c4"]     # ghost has no identity
    assert _pairs(r.containment_edges) == [("t2", "c3"), ("t2", "c4")]
    assert ("c3", "c4") in _pairs(r.lineage_edges)


async def test_sibling_lineage_into_an_entity_with_no_identity_is_not_a_500(mapped):
    r = await mapped.get_children_with_edges(
        "t1", ["CONTAINS"], ["FLOWS_TO"], lineage_scope="siblings")
    assert sorted(c.urn for c in r.children) == ["c1", "c2"]
    assert _pairs(r.lineage_edges) == [("c1", "c2")]


@pytest.mark.parametrize("scope", ["page", "siblings"])
async def test_the_batch_read_agrees_with_the_single_read(mapped, scope):
    batch = await mapped.get_children_batch(
        [ChildrenBatchParent(urn="t1", offset=0), ChildrenBatchParent(urn="t2", offset=0)],
        ["CONTAINS"], ["FLOWS_TO"], lineage_scope=scope)
    for parent in ("t1", "t2"):
        single = await mapped.get_children_with_edges(
            parent, ["CONTAINS"], ["FLOWS_TO"], lineage_scope=scope)
        got = batch[parent]
        assert [c.urn for c in got.children] == [c.urn for c in single.children]
        assert _pairs(got.lineage_edges) == _pairs(single.lineage_edges)


async def test_edges_from_to_and_around_an_unstamped_entity(mapped):
    out = await mapped.get_edges(EdgeQuery(sourceUrns=["c2"], edgeTypes=["FLOWS_TO"]))
    assert _pairs(out) == [("c2", "c3")]
    into = await mapped.get_edges(EdgeQuery(targetUrns=["c2"], edgeTypes=["FLOWS_TO"]))
    assert _pairs(into) == [("c1", "c2")]
    around = await mapped.get_edges(EdgeQuery(anyUrns=["c2"], edgeTypes=["FLOWS_TO"]))
    assert _pairs(around) == [("c1", "c2"), ("c2", "c3")]
    between = await mapped.get_edges(EdgeQuery(sourceUrns=["c2"], targetUrns=["c3"]))
    assert _pairs(between) == [("c2", "c3")]


async def test_the_relationship_drawer_reads_an_unstamped_entity(mapped):
    held = await mapped.relationships_between([("c2", "c3")])
    assert [t for t, _ in held[("c2", "c3")]] == ["FLOWS_TO"]
    at = await mapped.relationships_at(["c2"], edge_types=["FLOWS_TO"], limit=10)
    assert _pairs(at) == [("c1", "c2"), ("c2", "c3")]


async def test_the_mapped_container_anchor_is_an_index_scan(mapped):
    for cypher, params in (
        (f"MATCH (p:Table)-[r:CONTAINS]->(c) WHERE {_ident_match('id', 'p', 'parent', '=')} RETURN c",
         {"parent": "t2"}),
        (f"MATCH (a:Column) WHERE {_ident_match('id', 'a', 'sourceUrns')} "
         f"MATCH (b:Column) WHERE {_ident_match('id', 'b', 'targetUrns')} WITH a, b MATCH (a)-[r]->(b) RETURN r",
         {"sourceUrns": ["c2"], "targetUrns": ["c3"]}),
        # A node read by urn (search reveal, bootstrap, ancestors), and a view
        # export's existence check.
        (f"MATCH (n:Column) WHERE {_ident_match('id', 'n', 'urnList')} RETURN n",
         {"urnList": ["c2", "c3"]}),
        (f"MATCH (n:Table) WHERE {_ident_match('id', 'n', 'urns')} RETURN n.urn, labels(n)[0]",
         {"urns": ["t2"]}),
    ):
        plan = str(await mapped._graph.explain(cypher, params))
        assert "Index Scan" in plan and "Label Scan" not in plan, f"{cypher}\n{plan}"


async def test_the_container_lines_before_aggregation_include_unstamped_entities(mapped):
    """No rollups yet (the regime before a source's first aggregation run,
    when nothing is stamped): the canvas's container lines are synthesised
    from raw lineage — and an unstamped end used to drop out of them."""
    rows = await mapped._synthesize_raw_lineage_pairs(["c1", "c2"], None, ["FLOWS_TO"])
    assert sorted((r[0], r[1]) for r in rows) == [("c1", "c2"), ("c2", "c3")]


async def test_an_export_carries_every_edge_it_can_attach(mapped):
    edges = []
    async for page in mapped.scan_edges(page_size=50):
        edges.extend(page)
    lineage = sorted((e.source_urn, e.target_urn) for e in edges if e.edge_type == "FLOWS_TO")
    assert lineage == [("c1", "c2"), ("c2", "c3"), ("c3", "c4")]      # c2 -> ghost has nothing to attach to


# ── Round 2: the classic trace, node reads, browse, lines, export, edits ────

_LEVELS = {"Table": 0, "Column": 1}


def _edge_pairs(result):
    return {(e.source_urn, e.target_urn) for e in result.edges}


async def test_the_classic_trace_goes_through_unstamped_entities(mapped):
    """``/trace/v2`` — the Graph and Hierarchy canvases' trace — on an
    unstamped focus."""
    mapped._entity_type_levels = dict(_LEVELS)
    r = await mapped.trace_at_level(
        "c2", level=1, upstream_depth=3, downstream_depth=3,
        lineage_edge_types=["FLOWS_TO"], containment_edge_types=["CONTAINS"],
        max_nodes=100, timeout_ms=20000)
    assert {("c1", "c2"), ("c2", "c3"), ("c3", "c4")} <= _edge_pairs(r)
    assert {n.urn for n in r.nodes} >= {"c1", "c2", "c3", "c4"}



@pytest.mark.parametrize("ident, focus, root", [(None, "c1", "t1"), ("id", "c3", "t2")])
async def test_a_level_zero_trace_anchors_at_the_root(mapped, ident, focus, root):
    """The root anchor's depth read (``size(c)``) failed on this engine
    whenever an ancestor existed, keyed by urn or not; it fell back."""
    mapped.set_node_identity(ident, None)
    assert (await mapped._resolve_root_anchor(focus, ["CONTAINS"]))[0] == root


async def test_an_unstamped_entity_inherits_its_containers_lineage(mapped):
    """A container with no lineage of its own is traced through the nearest
    container above it that has some — found, and walked, by the identity."""
    mapped._entity_type_levels = {"Container": 0}
    await mapped._query(
        "CREATE (pa:Container {id:'pA', name:'parent'}), (ca:Container {id:'cA', name:'child'}), "
        "(pb:Container {id:'pB', name:'peer'}), (pa)-[:CONTAINS]->(ca), (pa)-[:FLOWS_TO]->(pb)")
    await mapped.ensure_indices(["Container"])

    async def warm_label(urn):          # the urn->label cache, warmed (no Redis here)
        return (await mapped._resolve_urn_labels_bulk([urn])).get(urn)

    mapped._get_cached_label = warm_label
    r = await mapped.trace_at_level(
        "cA", level=0, upstream_depth=2, downstream_depth=2,
        lineage_edge_types=["FLOWS_TO"], containment_edge_types=["CONTAINS"],
        max_nodes=100, timeout_ms=20000)
    assert (r.is_inherited, r.inherited_from_urn) == (True, "cA")
    assert ("pA", "pB") in _edge_pairs(r)

@pytest.mark.parametrize("drill_anchor", [None, "t2"])
async def test_a_drill_into_an_unstamped_container_reaches_its_columns(mapped, drill_anchor):
    """``/trace/expand`` from the table pair to the column level, symmetric
    or opening the unstamped side."""
    mapped._entity_type_levels = dict(_LEVELS)
    r = await mapped.expand_aggregated(
        "t1", "t2", next_level=1, lineage_edge_types=["FLOWS_TO"],
        containment_edge_types=["CONTAINS"], max_nodes=100, timeout_ms=20000,
        use_raw_edges=True, drill_anchor=drill_anchor)
    assert ("c2", "c3") in _edge_pairs(r)


async def test_nodes_and_ancestors_are_read_by_the_mapped_identity(mapped):
    """``/nodes/query`` (a search hit's reveal, a view's members) and
    ``/nodes/{urn}/ancestors`` (jump to a node, its placement)."""
    nodes = await mapped.get_nodes(NodeQuery(urns=["c2", "c3", "c4", "t2", "ghost"]))
    assert sorted(n.urn for n in nodes) == ["c2", "c3", "c4", "t2"]
    assert [n.urn for n in await mapped.get_ancestors("c3")] == ["t2"]
    parent = await mapped.get_parent("c3")
    assert parent is not None and parent.urn == "t2"
    assert sorted(n.urn for n in await mapped.get_descendants("t2")) == ["c3", "c4"]


async def test_the_container_lines_after_aggregation_include_unstamped_entities(mapped):
    """Boundary cells (stamp v2): raw lineage completes them, by pair, by
    source and by target — anchored on the unstamped ends."""
    meta = AggRunMeta("boundary", 2, 2, None)
    leaf, _, _, _ = await mapped._synthesize_ondemand_lineage_pairs(
        ["c2"], ["t2"], ["CONTAINS"], ["FLOWS_TO"], meta=meta)
    assert ("c2", "t2") in {(r[0], r[1]) for r in leaf}
    by_source, _, _, _ = await mapped._synthesize_ondemand_lineage_pairs(
        ["c2"], None, ["CONTAINS"], ["FLOWS_TO"], meta=meta)
    assert {(r[0], r[1]) for r in by_source} == {("c2", "c3")}      # c2 -> ghost has no far end
    by_target, _, _, _ = await mapped._synthesize_ondemand_lineage_pairs(
        [], ["c3"], ["CONTAINS"], ["FLOWS_TO"], meta=meta)
    assert {(r[0], r[1]) for r in by_target} == {("c2", "c3")}


async def test_a_view_export_finds_unstamped_entities(mapped):
    found = await mapped.resolve_identities(["c2", "t2", "c4", "nope"])
    assert found["c2"] and found["c2"]["name"] == "b_amount"
    assert found["t2"] and found["c4"]
    assert found.get("nope") is None


async def test_an_edit_to_an_edge_between_unstamped_entities_returns_it(mapped):
    await mapped._query("MATCH (a {id: 'c2'})-[r:FLOWS_TO]->(b {id: 'c3'}) SET r.id = 'e23'")
    edge = await mapped.update_edge("e23", {"note": "checked"})
    assert edge is not None and (edge.source_urn, edge.target_urn) == ("c2", "c3")
    assert edge.properties.get("note") == "checked"


@pytest.fixture()
async def same_named():
    """Three top-level tables with one display name and one layer: the
    identity is the only tiebreaker a page can resume on."""
    p = FalkorDBProvider(
        host=os.getenv("FALKORDB_HOST", "falkordb"),
        port=int(os.getenv("FALKORDB_PORT", "6379")),
        graph_name=f"gvt_mapped_pages_{uuid.uuid4().hex[:8]}",
    )
    try:
        await p._ensure_connected()
    except Exception as exc:  # pragma: no cover - env-dependent
        pytest.skip(f"FalkorDB unreachable: {exc}")
    try:
        p.set_containment_edge_types(["CONTAINS"])
        p.set_node_identity("id", None)
        await p._query(
            "CREATE (:Table {urn:'x1', id:'x1', displayName:'same', layerAssignment:'L1'}),"
            " (:Table {id:'x2', displayName:'same', layerAssignment:'L1'}),"
            " (:Table {id:'x3', displayName:'same', layerAssignment:'L1'})")
        await p.ensure_indices(["Table"])
        yield p
    finally:
        try:
            await p._graph.delete()
        except Exception as exc:  # pragma: no cover - cleanup best effort
            print(f"WARNING: leaked test graph {p._graph_name!r} ({exc})")


async def test_top_level_pages_resume_on_the_mapped_identity(same_named):
    seen, cursor = [], None
    for _ in range(5):
        page = await same_named.get_top_level_or_orphan_nodes(limit=1, cursor=cursor)
        seen.extend(n.urn for n in page.nodes)
        if not page.has_more:
            break
        cursor = page.next_cursor
    assert seen == ["x1", "x2", "x3"]


async def test_layer_pages_resume_on_the_mapped_identity(same_named):
    seen, cursor = [], None
    for _ in range(5):
        page = await same_named.get_nodes_by_layer("L1", limit=1, cursor=cursor)
        if not page:
            break
        seen.extend(n.urn for n in page)
        cursor = _encode_keyset_cursor(page[-1].display_name, page[-1].urn, "asc")
    assert seen == ["x1", "x2", "x3"]


async def test_a_level_drill_works_on_a_source_keyed_by_urn():
    """The level drill's variable-length walks failed on this engine for EVERY
    source ("expected List or Null but was Edge"), not only a mapped one."""
    p = FalkorDBProvider(
        host=os.getenv("FALKORDB_HOST", "falkordb"),
        port=int(os.getenv("FALKORDB_PORT", "6379")),
        graph_name=f"gvt_urn_drill_{uuid.uuid4().hex[:8]}",
    )
    try:
        await p._ensure_connected()
    except Exception as exc:  # pragma: no cover - env-dependent
        pytest.skip(f"FalkorDB unreachable: {exc}")
    try:
        p.set_containment_edge_types(["CONTAINS"])
        p._entity_type_levels = dict(_LEVELS)
        await p._query(
            "CREATE (t1:Table {urn:'t1'}), (c1:Column {urn:'c1'}), (ta:Table {urn:'ta'}), "
            "(ca:Column {urn:'ca'}), (t1)-[:CONTAINS]->(c1), (ta)-[:CONTAINS]->(ca), "
            "(c1)-[:FLOWS_TO]->(ca)")
        await p.ensure_indices(["Table", "Column"])
        for drill_anchor in (None, "ta"):
            r = await p.expand_aggregated(
                "t1", "ta", next_level=1, lineage_edge_types=["FLOWS_TO"],
                containment_edge_types=["CONTAINS"], max_nodes=100, timeout_ms=20000,
                use_raw_edges=True, drill_anchor=drill_anchor)
            assert r.truncation_reason is None, (drill_anchor, r.truncation_reason)
            assert _edge_pairs(r) == {("c1", "ca")}, drill_anchor
    finally:
        try:
            await p._graph.delete()
        except Exception as exc:  # pragma: no cover - cleanup best effort
            print(f"WARNING: leaked test graph {p._graph_name!r} ({exc})")


# ── Writes: land on an entity held by its mapped identity, never beside it ──

async def _one(p, cypher):
    return (await p._query(cypher)).result_set[0][0]


async def test_an_edge_drawn_between_unstamped_entities_lands_on_them(mapped):
    nodes = await _one(mapped, "MATCH (n) RETURN count(n)")
    assert await mapped.create_edge(
        GraphEdge(id="e-new", sourceUrn="c3", targetUrn="c2", edgeType="FLOWS_TO"))
    assert await _one(mapped, "MATCH ({id:'c3'})-[r:FLOWS_TO]->({id:'c2'}) RETURN count(r)") == 1
    assert await _one(mapped, "MATCH (n) RETURN count(n)") == nodes


async def test_a_new_entity_is_placed_under_an_unstamped_container(mapped):
    assert await mapped.create_node(
        GraphNode(urn="c9", entityType="Column", displayName="e_new"),
        GraphEdge(id="h9", sourceUrn="t2", targetUrn="c9", edgeType="CONTAINS"))
    assert await _one(mapped, "MATCH ({id:'t2'})-[r:CONTAINS]->({urn:'c9'}) RETURN count(r)") == 1
    assert await _one(mapped, "MATCH (n:Table) RETURN count(n)") == 2


async def test_saving_an_entity_held_by_its_mapped_identity_updates_it(mapped):
    await mapped.save_custom_graph(
        [GraphNode(urn="t2", entityType="Table", displayName="orders_v2")],
        [GraphEdge(id="e-t2c1", sourceUrn="t2", targetUrn="c1", edgeType="CONTAINS")])
    assert await _one(mapped, "MATCH (n:Table) RETURN count(n)") == 2          # no duplicate
    assert await _one(mapped, "MATCH (n:Table {id:'t2'}) RETURN n.displayName") == "orders_v2"
    assert await _one(mapped, "MATCH ({id:'t2'})-[r:CONTAINS]->({id:'c1'}) RETURN count(r)") == 1
