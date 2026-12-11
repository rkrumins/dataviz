"""LIVE FalkorDB: a page's lineage legs typed with the key's own spellings (R6.3c).

A children page reads the lineage between its children (and, in siblings scope, to every child of
the same parent). The leg matched each relationship of the nodes it starts from and tested its type
(`toUpper(type(lr)) IN $lineageUpper`), so a container on the page walked all its own children's
containment relationships to find its few lineage ones. Typed with every spelling the key holds
whose upper case is a lineage type, it walks only those, and answers the same: two spellings of one
type, a second lineage type, a relationship of a type not asked for, the parent's own lineage, a
cousin, in both scopes, on the single read and the batch.

Run:  RUN_FALKOR_LIVE=1 FALKORDB_HOST=localhost FALKORDB_PORT=6379 \\
      pytest backend/tests/integration/test_children_lineage_typed_live.py
"""
import asyncio
import os
import uuid

import pytest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.getenv("RUN_FALKOR_LIVE") != "1",
                       reason="Set RUN_FALKOR_LIVE=1 (with FalkorDB reachable) to read typed lineage."),
]

HOST = os.getenv("FALKORDB_HOST", "localhost")
PORT = int(os.getenv("FALKORDB_PORT", "6379"))
BIG = 3000                                              # the page's container holds this many

SEED = [
    "CREATE INDEX FOR (n:container) ON (n.urn)",
    "CREATE INDEX FOR (n:dataset) ON (n.urn)",
    "CREATE (:container {urn: 'P', displayName: 'P'}), (:container {urn: 'Q', displayName: 'Q'}), "
    + "(:container {urn: 'K', displayName: 'k9 big'})",
    "UNWIND range(0, 5) AS i CREATE (:dataset {urn: 'k' + toString(i), displayName: 'k' + toString(i)})",
    "CREATE (:dataset {urn: 'q0', displayName: 'q0'})",
    "MATCH (p:container {urn: 'P'}), (c) WHERE c.urn IN ['k0', 'k1', 'k2', 'k3', 'k4', 'k5', 'K'] "
    + "CREATE (p)-[:CONTAINS]->(c)",
    "MATCH (q:container {urn: 'Q'}), (c:dataset {urn: 'q0'}) CREATE (q)-[:CONTAINS]->(c)",
    f"MATCH (k:container {{urn: 'K'}}) UNWIND range(0, {BIG - 1}) AS i "
    "CREATE (k)-[:CONTAINS]->(:dataset {urn: 'g' + toString(i), displayName: 'g' + toString(i)})",
    # Lineage among the page, in two spellings of one type and a second type; one relationship of a
    # type not asked for; the parent's own; a cousin's; and lineage deep inside the container.
    "MATCH (a:dataset {urn: 'k0'}), (b:dataset {urn: 'k1'}) CREATE (a)-[:TRANSFORMS {id: 't1'}]->(b)",
    "MATCH (a:dataset {urn: 'k1'}), (b:dataset {urn: 'k2'}) CREATE (a)-[:transforms {id: 't2'}]->(b)",
    "MATCH (a:dataset {urn: 'k2'}), (b:container {urn: 'K'}) CREATE (a)-[:FEEDS {id: 'f1'}]->(b)",
    "MATCH (a:container {urn: 'K'}), (b:dataset {urn: 'k3'}) CREATE (a)-[:TRANSFORMS {id: 't3'}]->(b)",
    "MATCH (a:dataset {urn: 'k3'}), (b:dataset {urn: 'k4'}) CREATE (a)-[:USES {id: 'u1'}]->(b)",
    "MATCH (a:container {urn: 'P'}), (b:dataset {urn: 'k5'}) CREATE (a)-[:transforms {id: 't4'}]->(b)",
    "MATCH (a:dataset {urn: 'k4'}), (b:dataset {urn: 'q0'}) CREATE (a)-[:TRANSFORMS {id: 't5'}]->(b)",
    "MATCH (a:dataset {urn: 'g0'}), (b:dataset {urn: 'g1'}) CREATE (a)-[:TRANSFORMS {id: 't6'}]->(b)",
]
#: The page's lineage: both ends in {P} ∪ its children (t5 reaches a cousin, t6 lies deeper).
ON_PAGE = {("k0", "k1", "TRANSFORMS", "t1"), ("k1", "k2", "transforms", "t2"), ("k2", "K", "FEEDS", "f1"),
           ("K", "k3", "TRANSFORMS", "t3"), ("P", "k5", "transforms", "t4")}


def _edges(result):
    """Each lineage relationship as (source, target, type, id): the provider reads a relationship's
    ``id`` into the edge's own."""
    return {(e.source_urn, e.target_urn, e.edge_type, e.id) for e in result.lineage_edges}


async def _provider():
    from backend.app.providers.falkordb_provider import FalkorDBProvider

    p = FalkorDBProvider(host=HOST, port=PORT, graph_name=f"nxtyped_{uuid.uuid4().hex[:8]}", auth_enabled=False)
    p.set_containment_edge_types(["CONTAINS"], from_ontology=True)
    p.set_resolved_edge_metadata({"TRANSFORMS": {}, "FEEDS": {}}, ["TRANSFORMS", "FEEDS"])
    await p._ensure_connected()
    for statement in SEED:
        await p._graph.query(statement)
    return p


async def _reads(p):
    """Every lineage leg's answer: the single read in both scopes, whole and paged by three, and
    the batch in both scopes."""
    from backend.common.interfaces.provider import ChildrenBatchParent

    out = {}
    for scope in ("page", "siblings"):
        whole = await p.get_children_with_edges("P", ["CONTAINS"], ["TRANSFORMS", "FEEDS"], lineage_scope=scope)
        assert len(whole.children) == 7
        out[f"single.{scope}"] = _edges(whole)
        paged, offset = set(), 0
        while True:
            page = await p.get_children_with_edges("P", ["CONTAINS"], ["TRANSFORMS", "FEEDS"], limit=3,
                                                   offset=offset, lineage_scope=scope)
            paged |= _edges(page)
            offset = page.next_offset
            if not page.has_more:
                break
        out[f"paged.{scope}"] = paged
        batch = await p.get_children_batch([ChildrenBatchParent(urn="P", offset=0), ChildrenBatchParent(urn="Q", offset=0)],
                                           ["CONTAINS"], ["TRANSFORMS", "FEEDS"], lineage_scope=scope)
        out[f"batch.{scope}"] = {u: _edges(r) for u, r in batch.items()}
    return out


async def _records(p, cypher, params):
    """The rows the traversals of ``cypher``'s plan produced (GRAPH.PROFILE)."""
    total, stack = 0, [(await p._graph.profile(cypher, params)).structured_plan]
    while stack:
        op = stack.pop()
        total += op.records_produced if "Traverse" in op.name else 0
        stack.extend(op.children)
    return total


def test_typed_lineage_answers_what_testing_each_type_answered_and_walks_less():
    async def run():
        p = await _provider()
        try:
            sent = []
            ro = p._ro_query

            async def recording(cypher, params=None, timeout=None, op=None):
                if op and op.startswith("children") and "lineage" in op:
                    sent.append((op, cypher, dict(params or {})))
                return await ro(cypher, params=params, timeout=timeout, op=op)

            p._ro_query = recording
            typed = await _reads(p)
            typed_legs = list(sent)
            assert typed_legs and all("[lr:`FEEDS`|`TRANSFORMS`|`transforms`]" in c for _, c, _ in typed_legs), typed_legs

            async def unread(upper):
                return None                     # the key's types not read: each type tested

            sent.clear()
            p._lineage_spellings = unread
            tested = await _reads(p)
            tested_legs = list(sent)
            assert tested_legs and all("toUpper(type(lr))" in c for _, c, _ in tested_legs)

            assert typed == tested
            assert typed["single.page"] == ON_PAGE
            assert typed["paged.siblings"] == ON_PAGE                       # every page's, together
            assert typed["batch.page"]["P"] == ON_PAGE and typed["batch.page"]["Q"] == set()
            assert typed["batch.siblings"]["P"] == ON_PAGE

            # The container on the page: its leg walked its 3,000 children to find one relationship.
            def k_leg(legs):
                return next((c, prm) for op, c, prm in legs
                            if op == "children.lineage" and "(a:container)" in c and "K" in prm.get("bucketUrns", []))

            walked_typed = await _records(p, *k_leg(typed_legs))
            walked_tested = await _records(p, *k_leg(tested_legs))
            assert walked_tested >= BIG > 20 * max(walked_typed, 1), (walked_typed, walked_tested)
        finally:
            try:
                await p._graph.delete()
            except Exception:
                pass                    # clean-up only: a key already gone is fine

    asyncio.run(run())
