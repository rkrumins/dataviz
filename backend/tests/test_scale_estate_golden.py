"""The backend's scale estate (``scripts/scale_estate.py``) is the browser harness's
(``frontend/src/harness/graphScaleFixtures.ts``): it says what the golden sample the harness
writes says, URN by URN, and its breadth-first walk — what the benchmark seeds — says what the
per-URN rules say.

The sample is written by ``frontend/src/harness/__tests__/scaleEstate.test.ts``
(``UPDATE_GOLDEN=1``) when the rules change; this test then shows where the port must follow.
"""
import copy
import json
from pathlib import Path

import pytest

from backend.scripts.scale_estate import (
    CONTAINS,
    FLOWS_TO,
    Edge,
    Node,
    ScaleEstate,
    depth_of,
    fnv1a,
    load_spec,
)

GOLDEN = (Path(__file__).resolve().parents[2]
          / "frontend" / "src" / "harness" / "__golden__" / "scaleEstate.sample.json")


@pytest.fixture(scope="module")
def golden():
    with open(GOLDEN, encoding="utf-8") as f:
        return json.load(f)


@pytest.fixture(scope="module")
def estate():
    return ScaleEstate()


def test_hash_is_the_harness_fnv1a():
    # Offset basis for "", and the 32-bit wrap of Math.imul / >>> 0.
    assert fnv1a("") == 2166136261
    assert fnv1a("a") == 0xE40C292C
    assert fnv1a("foobar") == 0xBF9CF968
    # A hash continued from a prefix's is the hash of the whole.
    assert fnv1a("/f:12", fnv1a("r:3")) == fnv1a("r:3/f:12")


def test_the_sample_is_of_this_spec(golden):
    assert golden["spec"] == load_spec()["version"]
    assert len(golden["facts"]) > 500


def test_hubs(golden, estate):
    assert estate.hubs() == golden["hubs"]


def test_every_fact_of_the_sample(golden, estate):
    wrong = []
    for fact in golden["facts"]:
        urn = fact["urn"]
        mine = {
            "urn": urn,
            "name": estate.name_of(urn),
            "kind": estate.kind_of(urn),
            "childCount": estate.child_count(urn),
            "parents": estate.parents_of(urn),
            "flows": estate.flows_from(urn),
        }
        if mine != fact:
            wrong.append((fact, mine))
    assert not wrong, f"{len(wrong)} of {len(golden['facts'])} facts differ, first: {wrong[0]}"


def test_the_sample_reaches_every_rule(golden, estate):
    """The sample holds what the rules make: wide containers, a chain to the bottom, shared
    folders, the cycle, columns, both kinds of flow — so the comparison above covers each."""
    facts = {f["urn"]: f for f in golden["facts"]}
    assert facts["r:0/f:0"]["childCount"] == 100_000 and facts["r:1/f:0"]["childCount"] == 10_000
    assert max(depth_of(u) for u in facts) == estate.chain_depth
    assert any(len(f["parents"]) == 2 for u, f in facts.items() if u != estate.cycle)
    assert facts[estate.cycle]["parents"] == ["r:2", estate.cycle_inner]
    assert any(f["kind"] == "column" for f in facts.values())
    flows = [t for f in facts.values() for t in f["flows"]]
    assert any(t in golden["hubs"] for t in flows) and any(t not in golden["hubs"] for t in flows)


def _small_spec():
    """The spec's rules on a few thousand entities: narrower wide containers and more chains,
    so a whole walk reaches the bottom of several."""
    spec = copy.deepcopy(load_spec())
    spec.update(roots=4, orphans=40, wide={"r:0/f:0": 700, "r:1/f:0": 150})
    spec["levels"] = [{"share": 1, "fan": 30}, {"share": 0.3, "fan": 12}, {"share": 0.3, "fan": 6}]
    spec["chains"] = {"every": 20, "fan": 3, "depth": 30}
    spec["shared"] = {"every": 4, "depth": 2}
    spec["columns"] = {"every": 5, "count": 12}
    spec["lineage"] = {"every": 3, "hubs": 3}
    return spec


def _walked(estate, budget=None):
    nodes, edges = {}, []
    for item in estate.walk(budget):
        if isinstance(item, Node):
            assert item.urn not in nodes, f"{item.urn} yielded twice"
            nodes[item.urn] = item
        else:
            assert isinstance(item, Edge)
            # Each edge after both its ends.
            assert item.source in nodes and item.target in nodes, item
            edges.append(item)
    return nodes, edges


@pytest.mark.parametrize("budget", [None, 2_000])
def test_the_walk_says_what_the_rules_say(budget):
    estate = ScaleEstate(_small_spec())
    nodes, edges = _walked(estate, budget)
    if budget is None:
        # Everything under the top level, reached from it.
        expected, frontier = set(), list(estate.top_level())
        while frontier:
            urn = frontier.pop()
            if urn in expected:
                continue
            expected.add(urn)
            frontier.extend(estate.children_of(urn))
        assert set(nodes) == expected
        # Chains reach the bottom (a table there may still list its columns, one deeper).
        assert max(n.depth for n in nodes.values() if n.kind != "column") == estate.chain_depth
    else:
        assert len(nodes) == budget
        # Breadth first: no entity is shallower than one yielded before it.
        depths = [n.depth for n in nodes.values()]
        assert depths == sorted(depths)

    contains, flows = {}, {}
    for e in edges:
        bucket = contains if e.type == CONTAINS else flows
        assert e.type in (CONTAINS, FLOWS_TO)
        bucket.setdefault(e.target if e.type == CONTAINS else e.source, []).append(
            e.source if e.type == CONTAINS else e.target)
        assert (e.source_kind, e.target_kind) == (nodes[e.source].kind, nodes[e.target].kind)
    assert len({(e.source, e.target, e.type) for e in edges}) == len(edges), "an edge twice"
    for urn, n in nodes.items():
        assert n.name == estate.name_of(urn), urn
        assert n.kind == estate.kind_of(urn), urn
        assert n.child_count == estate.child_count(urn), urn
        assert n.depth == depth_of(urn)
        parents = estate.parents_of(urn)
        assert n.parent == (parents[0] if parents else None)
        # Every parent, and every flow, between entities walked.
        assert sorted(contains.get(urn, [])) == sorted(p for p in parents if p in nodes), urn
        assert sorted(flows.get(urn, [])) == sorted(t for t in estate.flows_from(urn) if t in nodes), urn
    if budget is None:
        assert any(len(p) == 2 for p in contains.values()), "no shared folder walked"
        assert estate.cycle_inner in contains[estate.cycle]
