"""LIVE FalkorDB: search on a source whose node identity is MAPPED.

A data source keyed by ``id`` holds entities the aggregation's identity stamp
has not reached — no ``urn``. Search keyed every node on ``urn``, so they were
in no answer. Here, through the provider's own search entry points (each pins
its request's identity), on a real engine: they are hits, they page and count,
a reference and a container name them, a display rule holds them, and a
connection reaches them. An entity with no identity at all stays out.

Run:  RUN_FALKOR_LIVE=1 FALKORDB_HOST=localhost FALKORDB_PORT=6379 \\
      python -m pytest tests/integration/test_search_mapped_identity_live.py -q
"""
from __future__ import annotations

import os
import uuid

import pytest
from pydantic import TypeAdapter

from backend.app.providers.falkordb_provider import FalkorDBProvider, _ident_match
from backend.app.services.deep_search import SearchRunContext
from backend.common.models.search import Predicate, SearchQuery, SearchScope

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_FALKOR_LIVE") != "1",
    reason="Set RUN_FALKOR_LIVE=1 (with FalkorDB reachable) to run the live search test.",
)

#: ds1 and c1 carry only `id`; ds2 and c2 are stamped (urn == id); ds3 has a
#: native urn; the ghost has no identity at all.
#:     sales ⊃ ds1 ⊃ c1, ds2 ⊃ c2, ds3, ghost        c1 -> c2, ds1 -> ds3
SEED = """
CREATE
 (d:Domain   {urn:'d1', id:'d1', urnSource:'id', displayName:'sales'}),
 (ds1:Dataset {id:'ds1', displayName:'orders'}),
 (ds2:Dataset {urn:'ds2', id:'ds2', urnSource:'id', displayName:'orders archive'}),
 (ds3:Dataset {urn:'ds3', displayName:'orders native'}),
 (gh:Dataset  {displayName:'orders ghost'}),
 (c1:Column  {id:'c1', displayName:'order_id'}),
 (c2:Column  {urn:'c2', id:'c2', urnSource:'id', displayName:'order_id'}),
 (d)-[:CONTAINS]->(ds1), (d)-[:CONTAINS]->(ds2), (d)-[:CONTAINS]->(ds3), (d)-[:CONTAINS]->(gh),
 (ds1)-[:CONTAINS]->(c1), (ds2)-[:CONTAINS]->(c2),
 (c1)-[:FLOWS_TO]->(c2), (ds1)-[:FLOWS_TO]->(ds3)
"""

P = TypeAdapter(Predicate).validate_python
CONTEXT = SearchRunContext(data_version="1")
ORDERS = {"kind": "text", "value": "orders", "target": "name"}


@pytest.fixture()
async def provider():
    p = FalkorDBProvider(
        host=os.getenv("FALKORDB_HOST", "localhost"),
        port=int(os.getenv("FALKORDB_PORT", "6379")),
        graph_name=f"search_mapped_{uuid.uuid4().hex[:8]}",
        auth_enabled=False,
    )
    try:
        await p._ensure_connected()
    except Exception as exc:  # pragma: no cover - env-dependent
        pytest.skip(f"FalkorDB unreachable: {exc}")
    try:
        p.set_containment_edge_types(["CONTAINS"], from_ontology=True)
        p.set_resolved_edge_metadata({"FLOWS_TO": {"isLineage": True}}, ["FLOWS_TO"])
        p.set_node_identity("id", None)
        await p._graph.query(SEED)
        for label in ("Domain", "Dataset", "Column"):         # as ensure_indices makes them
            for prop in ("urn", "id"):
                await p._graph.query(f"CREATE INDEX FOR (n:{label}) ON (n.{prop})")
        yield p
    finally:
        try:
            await p._graph.delete()
        except Exception as exc:  # pragma: no cover - cleanup best effort
            print(f"WARNING: leaked test graph {p._graph_name!r} ({exc})")


def _query(predicate, scope=None, **options):
    return SearchQuery.model_validate({
        "predicate": predicate, "scope": {"viewId": "v", "scopeMode": "data_source", **(scope or {})},
        "options": {"results": "hits", **options}})


async def _walk(provider, query):
    seen, cursor, first = [], None, None
    for _ in range(50):
        q = query.model_copy(update={"options": query.options.model_copy(update={"cursor": cursor})})
        page = await provider.deep_search_session(q, context=CONTEXT)
        assert page.status == "complete"
        first = first or page
        seen += [h.node.urn for h in page.hits]
        cursor = page.cursor
        if not cursor:
            return first, seen
    raise AssertionError("the cursor never ran out")


async def test_hits_page_through_entities_held_by_their_mapped_identity(provider):
    first, seen = await _walk(provider, _query(ORDERS, sort="displayName", sortDir="asc",
                                               pageSize=1))
    assert seen == ["ds1", "ds2", "ds3"]              # the ghost has nothing to be named by
    assert first.total_count == 3


async def test_a_count_counts_them(provider):
    out = await provider.deep_search_count(_query(ORDERS), context=CONTEXT)
    assert (out["count"], out["status"]) == (3, "complete")


async def test_a_reference_names_an_unstamped_entity(provider):
    _, seen = await _walk(provider, _query({"kind": "is", "refs": [{"urn": "ds1"}]}))
    assert seen == ["ds1"]


async def test_what_is_inside_an_unstamped_container(provider):
    _, seen = await _walk(provider, _query({"kind": "descendantOf", "refs": [{"urn": "ds1"}]}))
    assert sorted(seen) == ["c1", "ds1"]                # it, and what it holds
    _, seen = await _walk(provider, _query({"kind": "text", "value": "order_id", "target": "name"},
                                           {"scopeMode": "view", "rootUrns": ["ds1"]}))
    assert seen == ["c1"]


async def test_a_display_rule_holds_them(provider):
    out = await provider.deep_search_membership(
        SearchScope(view_id="v", scope_mode="data_source"), [("orders", P(ORDERS))],
        ["ds1", "ds2", "ds3", "c1"], context=CONTEXT)
    assert out["errors"] == {}
    assert set(out["matches"]["orders"]) == {"ds1", "ds2", "ds3"}


async def test_a_connection_reaches_an_unstamped_end(provider):
    page = await provider.deep_search_session(
        _query({"kind": "edges", "edgeClass": "lineage"}), context=CONTEXT)
    pairs = {(h.source.urn, h.target.urn) for h in page.edges}
    assert pairs == {("c1", "c2"), ("ds1", "ds3")}


async def test_the_mapped_seek_is_an_index_scan(provider):
    plan = str(await provider._graph.explain(
        f"MATCH (r:Dataset) WHERE {_ident_match('id', 'r', '_urns')} RETURN ID(r) AS id",
        {"_urns": ["ds1"]}))
    assert "Index Scan" in plan and "Label Scan" not in plan, plan
