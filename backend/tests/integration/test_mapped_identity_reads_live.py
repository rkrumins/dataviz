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

from backend.app.providers.falkordb_provider import FalkorDBProvider, _ident_match
from backend.common.models.graph import ChildrenBatchParent, EdgeQuery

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
