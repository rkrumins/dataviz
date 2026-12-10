"""LIVE FalkorDB: a containment range from level 2 follows routes that pass no
entity twice, whatever loops and shared folders the containment holds.

FalkorDB 4.20 and later follow trails in a variable-length step: never a
relationship twice, but an entity again. So through a loop a range from
level 2 could reach past it: with L1 ⇄ L2 and L1 ⊃ L3, the trail
L1 → L2 → L1 → L3 would put L3 three levels inside L1. The reference
semantics (``StubDeepSearchProvider``) count a route only when it passes no
entity twice; from level 1 that changes nothing, since a shorter route
reaches whatever a longer one does. Here, on a pure loop, a loop hung under a
root, a diamond across two roots, a diamond inside one root and filler roots
around them, every containment range — named entities walked from, a
condition each candidate tests, lineage walked from what lies inside or
above named entities — must match exactly the same entities in the uncapped
engine, the capped one and a rule's membership, in a data source and in a
view.

Run:  RUN_FALKOR_LIVE=1 FALKORDB_HOST=localhost FALKORDB_PORT=6379 \\
      python -m pytest tests/integration/test_search_shared_containment_live.py -q
"""
from __future__ import annotations

import os
import uuid

import pytest
import pytest_asyncio

from backend.app.services.advanced_search_service import ValidationError, _validate_predicate
from backend.app.services.deep_search import SearchRunContext
from backend.common.models.search import SearchQuery, SearchScope
from backend.graph.adapters.stub_deep_search import StubDeepSearchProvider

pytestmark = [
    pytest.mark.skipif(
        os.getenv("RUN_FALKOR_LIVE") != "1",
        reason="Set RUN_FALKOR_LIVE=1 (with FalkorDB reachable) to run the live containment test.",
    ),
    pytest.mark.asyncio(loop_scope="module"),
]

# id, label, displayName
NODES = [
    # Filler roots: a domain, a folder, a dataset.
    (1, "domain", "Filler 1"), (2, "folder", "Filler 1 folder"), (3, "dataset", "filler_1"),
    (4, "domain", "Filler 2"), (5, "folder", "Filler 2 folder"), (6, "dataset", "filler_2"),
    (7, "domain", "Filler 3"), (8, "folder", "Filler 3 folder"), (9, "dataset", "filler_3"),
    # A pure loop, P1 → P2 → P3 → P1, with P4 hung off P3: no root above it.
    (20, "folder", "P1"), (21, "folder", "P2"), (22, "folder", "P3"), (23, "dataset", "P4"),
    # A loop hung under a root: R ⊃ L1, L1 ⇄ L2, L1 ⊃ L3.
    (30, "domain", "R"), (31, "folder", "L1"), (32, "folder", "L2"), (33, "dataset", "L3"),
    # A diamond across two roots: D1 ⊃ S, D2 ⊃ S, S ⊃ T ⊃ C.
    (40, "domain", "D1"), (41, "domain", "D2"), (42, "folder", "S"), (43, "folder", "T"),
    (44, "dataset", "C"),
    # A diamond inside one root: Q ⊃ A ⊃ M, Q ⊃ B ⊃ M, M ⊃ N.
    (50, "domain", "Q"), (51, "folder", "A"), (52, "folder", "B"), (53, "folder", "M"),
    (54, "dataset", "N"),
    # What the shapes above feed, in Filler 1's folder.
    (60, "dataset", "X1"), (61, "dataset", "X2"), (62, "dataset", "X3"), (63, "dataset", "X4"),
]
# parent -> child
CONTAINMENT = [
    (1, 2), (2, 3), (4, 5), (5, 6), (7, 8), (8, 9),
    (2, 60), (2, 61), (2, 62), (2, 63),
    (20, 21), (21, 22), (22, 20), (22, 23),
    (30, 31), (31, 32), (32, 31), (31, 33),
    (40, 42), (41, 42), (42, 43), (43, 44),
    (50, 51), (50, 52), (51, 53), (52, 53), (53, 54),
]
# source -> target, FLOWS_TO
LINEAGE = [(33, 60), (31, 61), (32, 62), (23, 63), (44, 60), (54, 62), (20, 61)]

L1, L3 = 31, 33


def U(i: int) -> str:
    return f"urn:{i}"


def rel(axis, where=None, **kw):
    p = {"kind": "related", "axis": axis, **kw}
    if where is not None:
        p["where"] = where
    return p


def OR(*c):
    return {"kind": "group", "op": "or", "children": list(c)}


def AND(*c):
    return {"kind": "group", "op": "and", "children": list(c)}


def NOT(c):
    return {"kind": "group", "op": "not", "children": [c]}


def TYPE(*t):
    return {"kind": "entityType", "values": list(t)}


def IS(*ids):
    return {"kind": "is", "refs": [{"urn": U(i)} for i in ids]}


# --- the matrix ---------------------------------------------------------------

#: From level 1 (the control: nothing changes there), from level 2, exactly
#: level 2, levels 2 to 3, from level 3.
RANGES = [{}, {"minHops": 2}, {"minHops": 2, "maxHops": 2}, {"minHops": 2, "maxHops": 3},
          {"minHops": 3}]
#: Named for what lies inside them: the roots, the loops' members, the
#: diamonds' shared folders. Named for what lies above them: the loops'
#: members, the shared folders and the leaves below them.
INSIDE_OF = [20, 22, 30, 31, 32, 40, 42, 50, 53]
ABOVE = [20, 22, 23, 31, 32, 33, 42, 44, 53, 54]


def _matrix():
    cases = []
    # Named entities, walked from: inside them (ancestor IS), above them
    # (descendant IS).
    for x in INSIDE_OF:
        cases += [rel("ancestor", IS(x), **hops) for hops in RANGES]
    for x in ABOVE:
        cases += [rel("descendant", IS(x), **hops) for hops in RANGES]
    # A condition each candidate tests, quantified.
    for axis in ("ancestor", "descendant"):
        for hops in RANGES[1:]:
            cases += [
                rel(axis, TYPE("folder"), **hops),
                rel(axis, TYPE("domain"), **hops, quantifier="none"),
                rel(axis, TYPE("folder"), **hops, quantifier="all"),
                rel(axis, None, **hops, count={"op": "gte", "value": 2}),
                rel(axis, None, **hops, count={"op": "eq", "value": 1}),
            ]
    # Named entities beside other conditions, under OR and NOT: tested by
    # each candidate.
    cases += [
        AND(TYPE("dataset"), rel("ancestor", IS(30), minHops=2)),
        OR(TYPE("domain"), rel("ancestor", IS(L1), minHops=2)),
        OR(IS(23), rel("descendant", IS(23), minHops=2, maxHops=3)),
        NOT(rel("ancestor", IS(L1), minHops=2)),
        NOT(rel("descendant", IS(L3), minHops=2)),
        rel("child", rel("ancestor", IS(20), minHops=2)),
        rel("parent", rel("descendant", IS(54), minHops=2)),
    ]
    # Lineage to what lies inside or above named entities: walked from them.
    for x in (20, 21, 22, 30, 31, 32, 40, 42, 50, 53):
        cases += [
            rel("upstream", rel("ancestor", IS(x), minHops=2)),
            rel("upstream", OR(IS(x), rel("ancestor", IS(x), minHops=2)), maxHops=2),
            rel("downstream", rel("ancestor", IS(x), minHops=2, maxHops=3)),
            rel("upstream", rel("descendant", IS(x), minHops=2)),
            rel("downstream", rel("descendant", IS(x), minHops=2), maxHops=2),
        ]
    return cases


CASES = _matrix()
SCOPES = {
    "data_source": SearchScope(view_id="v", scope_mode="data_source"),
    # A loop member, both of the diamond's roots, the hung loop's root, a
    # filler: the view's roots.
    "view": SearchScope(view_id="v", scope_mode="view",
                        root_urns=[U(20), U(30), U(40), U(41), U(50), U(1)]),
}


def _query(predicate, scope, **options):
    return SearchQuery.model_validate({
        "predicate": predicate, "scope": scope.model_dump(by_alias=True),
        "options": {"results": "hits", "pageSize": 200, **options}})


# --- the graph ----------------------------------------------------------------

@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def provider():
    from backend.app.providers.falkordb_provider import FalkorDBProvider
    p = FalkorDBProvider(
        host=os.getenv("FALKORDB_HOST", "localhost"),
        port=int(os.getenv("FALKORDB_PORT", "6379")),
        graph_name=f"shared_containment_{uuid.uuid4().hex[:8]}",
        auth_enabled=False,
    )
    p.set_containment_edge_types(["CONTAINS"], from_ontology=True)
    p.set_resolved_edge_metadata({"FLOWS_TO": {"isLineage": True}}, ["FLOWS_TO"])
    await p._ensure_connected()
    for label in sorted({label for _, label, _ in NODES}):
        await p._graph.query(f"CREATE INDEX FOR (n:`{label}`) ON (n.urn)")
    for nid, label, name in NODES:
        await p._graph.query(
            f"CREATE (:`{label}` {{urn: $urn, displayName: $name, qualifiedName: $name}})",
            {"urn": U(nid), "name": name})
    for s, t in CONTAINMENT:
        await p._graph.query("MATCH (a {urn: $s}), (b {urn: $t}) CREATE (a)-[:CONTAINS]->(b)",
                             {"s": U(s), "t": U(t)})
    for s, t in LINEAGE:
        await p._graph.query(
            "MATCH (a {urn: $s}), (b {urn: $t}) CREATE (a)-[:FLOWS_TO {properties: '{}'}]->(b)",
            {"s": U(s), "t": U(t)})
    try:
        yield p
    finally:
        await p._graph.delete()
        await p.close()


def _stub() -> StubDeepSearchProvider:
    return StubDeepSearchProvider(
        nodes=[{"urn": U(i), "entityType": label, "displayName": name, "qualifiedName": name}
               for i, label, name in NODES],
        edges=([{"source": U(a), "target": U(b), "type": "CONTAINS"} for a, b in CONTAINMENT]
               + [{"source": U(a), "target": U(b), "type": "FLOWS_TO"} for a, b in LINEAGE]),
        lineage_edge_types=["FLOWS_TO"])


ALL_URNS = [U(i) for i, *_ in NODES]


async def _expected(scope, predicates):
    queries = [_query(p, scope) for p in predicates]
    answer = await _stub().deep_search_membership(
        scope, [(str(i), q.predicate) for i, q in enumerate(queries)], ALL_URNS)
    assert not answer["errors"], answer["errors"]
    return [sorted(answer["matches"][str(i)]) for i in range(len(queries))]


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def expected():
    return {name: await _expected(scope, CASES) for name, scope in SCOPES.items()}


def _report(wrong) -> str:
    lines = [f"{len(wrong)} case(s) differ from the reference semantics:"]
    for i, predicate, got, want in wrong[:15]:
        lines.append(f"  #{i} {predicate}\n      got  {got}\n      want {want}")
    return "\n".join(lines)


# --- the reference ------------------------------------------------------------

async def test_the_reference_holds_ranges_from_level_2_to_routes_through_distinct_entities():
    """What the engines are held to, by hand: L3 is not two levels or more
    inside L1, since the one longer route there, L1 → L2 → L1 → L3, passes
    L1 twice; L3 lies two levels inside L2 and R. Around the pure loop P4
    lies one level inside P3, two inside P2 and three inside P1, and only P2
    lies two levels or more inside P3 — never through the loop again. No
    entity of a loop is inside itself."""
    got = dict(zip(["in L1 from 2", "in L1 from 1", "in L2 from 2", "above L3 from 2",
                    "in P1 from 2", "in P3 from 2", "above P4 from 2", "in R from 2"],
                   await _expected(SCOPES["data_source"], [
                       rel("ancestor", IS(L1), minHops=2), rel("ancestor", IS(L1)),
                       rel("ancestor", IS(32), minHops=2), rel("descendant", IS(L3), minHops=2),
                       rel("ancestor", IS(20), minHops=2), rel("ancestor", IS(22), minHops=2),
                       rel("descendant", IS(23), minHops=2),
                       rel("ancestor", IS(30), minHops=2)])))
    assert got == {
        "in L1 from 2": [],
        "in L1 from 1": sorted([U(32), U(33)]),
        "in L2 from 2": [U(33)],
        "above L3 from 2": sorted([U(30), U(32)]),
        "in P1 from 2": sorted([U(22), U(23)]),
        "in P3 from 2": [U(21)],
        "above P4 from 2": sorted([U(20), U(21)]),
        "in R from 2": sorted([U(32), U(33)]),
    }


async def test_the_matrix_is_broad(expected):
    """Most cases match some entities and miss others: an engine answering
    nothing, or everything, could not pass by accident."""
    answers = expected["data_source"]
    telling = [a for a in answers if 0 < len(a) < len(ALL_URNS)]
    assert len(CASES) >= 150
    assert len(telling) > 0.6 * len(answers)


# --- the engines --------------------------------------------------------------

async def test_what_lies_two_levels_inside_a_loop_member_passes_it_once(provider):
    """"Inside L1 from level 2" is nothing at all, in every engine: FalkorDB's
    trail L1 → L2 → L1 → L3 is not a route to L3."""
    for name, scope in SCOPES.items():
        query = _query(rel("ancestor", IS(L1), minHops=2), scope)
        page = await provider.deep_search_session(
            query, context=SearchRunContext(data_version="shared-v1", scope_hash=f"h-l1-{name}"))
        capped = await provider.deep_search(query)
        assert [h.node.urn for h in page.hits] == [], name
        assert [h.node.urn for h in capped.hits] == [], name


@pytest.mark.parametrize("scope_name", list(SCOPES))
async def test_uncapped_search_and_count(provider, expected, scope_name):
    scope = SCOPES[scope_name]
    context = SearchRunContext(data_version="shared-v1", scope_hash=f"h-{scope_name}")
    wrong = []
    for i, predicate in enumerate(CASES):
        query = _query(predicate, scope)
        page = await provider.deep_search_session(query, context=context)
        count = await provider.deep_search_count(query, context=context)
        got = sorted(h.node.urn for h in page.hits)
        want = expected[scope_name][i]
        if got != want or page.total_count != len(want) or count["count"] != len(want):
            wrong.append((i, predicate, (got, page.total_count, count["count"]), want))
    assert not wrong, _report(wrong)


@pytest.mark.parametrize("scope_name", list(SCOPES))
async def test_capped_search(provider, expected, scope_name):
    scope = SCOPES[scope_name]
    wrong = []
    for i, predicate in enumerate(CASES):
        page = await provider.deep_search(_query(predicate, scope))
        got = sorted(h.node.urn for h in page.hits)
        if got != expected[scope_name][i]:
            wrong.append((i, predicate, got, expected[scope_name][i]))
    assert not wrong, _report(wrong)


def _rule_cases():
    """The cases a display rule may be."""
    out = []
    for i, predicate in enumerate(CASES):
        try:
            _validate_predicate(_query(predicate, SCOPES["view"]).predicate, rule=True)
        except ValidationError:
            continue
        out.append(i)
    return out


RULE_CASES = _rule_cases()


@pytest.mark.parametrize("scope_name", list(SCOPES))
async def test_a_rules_membership(provider, expected, scope_name):
    assert RULE_CASES, "no case is one a display rule may be"
    scope = SCOPES[scope_name]
    answer = await provider.deep_search_membership(
        scope, [(str(i), _query(CASES[i], scope).predicate) for i in RULE_CASES], ALL_URNS,
        context=SearchRunContext())
    assert not answer["errors"], answer["errors"]
    wrong = [(i, CASES[i], sorted(answer["matches"][str(i)]), expected[scope_name][i])
             for i in RULE_CASES if sorted(answer["matches"][str(i)]) != expected[scope_name][i]]
    assert not wrong, _report(wrong)
