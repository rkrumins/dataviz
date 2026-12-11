"""Relationships: conditions on the entities related to each one.

"Datasets whose parent is a domain", "fed by a topic", "every column
described", "at least three sources", "feeds a dashboard within three hops
through confident edges whose parent is Finance". Here: the model's rules,
the service's caps, the reference semantics (the stub, which
``tests/integration/test_search_relations_live.py`` holds every FalkorDB
engine to), and the Cypher the compiler writes — a relationship in the tail
after the head, walked from the entities it names when it names them,
degree counted the way a projection allows, names never shared between two
comprehensions of a statement.
"""
from __future__ import annotations

import re
from dataclasses import replace
from types import SimpleNamespace

import pytest
from pydantic import TypeAdapter, ValidationError as PydanticValidationError

from backend.app.providers.falkordb_deep_search import (
    CompileError,
    _build_candidate_cypher,
    _build_compiler_for_provider,
    _build_within_hops_continuation,
    _Compiler,
    explain_deep_search,
    refuse_trace,
    tail_clauses,
    within_hops_parts,
)
from backend.app.providers.falkordb_search import membership
from backend.app.providers.falkordb_search.keys import SortKey, SortSpec
from backend.app.providers.falkordb_search.plan import (
    Context,
    Unit,
    match_statement,
    raw_probe_statement,
)
from backend.app.providers.falkordb_search.raw_properties import RawLeaf
from backend.app.services import view_library
from backend.app.services.advanced_search_service import (
    AdvancedSearchService,
    ValidationError,
    _count_and_validate,
    _validate_predicate,
    follows_relationships,
)
from backend.app.services.view_scope import EffectiveViewScope
from backend.common.models.search import (
    Predicate,
    RelatedPredicate,
    SearchQuery,
    anchor_groups,
)
from backend.graph.adapters.stub_deep_search import StubDeepSearchProvider

P = TypeAdapter(Predicate).validate_python


def rel(axis, where=None, **kw):
    p = {"kind": "related", "axis": axis, **kw}
    if where is not None:
        p["where"] = where
    return p


def TYPE(*values):
    return {"kind": "entityType", "values": list(values)}


def IS(*urns):
    return {"kind": "is", "refs": [{"urn": u} for u in urns]}


def AND(*children):
    return {"kind": "group", "op": "and", "children": list(children)}


def OR(*children):
    return {"kind": "group", "op": "or", "children": list(children)}


def _query(predicate) -> SearchQuery:
    return SearchQuery.model_validate({"predicate": predicate, "scope": {"viewId": "v"},
                                       "options": {"results": "hits"}})


def _compiler(**kw) -> _Compiler:
    return _Compiler(lineage_edge_types={"FLOWS_TO", "AGGREGATED"},
                     containment_edge_types={"CONTAINS"}, **kw)


# ---------------------------------------------------------------------------
# The model
# ---------------------------------------------------------------------------

class TestModel:
    @pytest.mark.parametrize("raw, why", [
        (rel("parent", maxHops=2), "parent is one step"),
        (rel("child", minHops=2, maxHops=2), "child is one step"),
        (rel("root", maxHops=3), "root takes no hops"),
        (rel("ancestor", edge={"kind": "edgeHasProperty", "key": "k"}),
         "edge conditions apply to links"),
        (rel("descendant", edgeTypes=["X"]), "edge types and edge conditions apply to links"),
        (rel("child", edgeClass="links"), "not to the hierarchy"),
        (rel("upstream", edgeClass="links", edgeTypes=["X"]),
         "name edge types or an edge class, not both"),
        (rel("upstream", minHops=3, maxHops=2), "maxHops is less than minHops"),
        (rel("downstream", maxHops=11), "at most 10 hops"),
        (rel("child", quantifier="none", count={"op": "gt", "value": 1}),
         "count takes the place of the quantifier"),
    ])
    def test_a_relationship_takes_a_shape_its_axis_has(self, raw, why):
        with pytest.raises(PydanticValidationError, match=why):
            P(raw)

    def test_named_entities_a_walk_can_start_from(self):
        inside = rel("ancestor", IS("x"))
        spans = lambda raw: [(g.lo, g.hi, g.up) for g in anchor_groups(P(raw))]  # noqa: E731
        assert spans(IS("x")) == [(0, 0, False)]
        assert spans(inside) == [(1, 20, False)]
        assert spans(OR(IS("x"), inside)) == [(0, 0, False), (1, 20, False)]
        assert spans(AND(IS("x"))) == [(0, 0, False)]
        # Its children; above it, its parent and its ancestors.
        assert spans(rel("parent", IS("x"))) == [(1, 1, False)]
        assert spans(rel("child", IS("x"))) == [(1, 1, True)]
        assert spans(rel("descendant", IS("x"))) == [(1, 20, True)]
        assert spans(rel("descendant", IS("x"), minHops=2, maxHops=3)) == [(2, 3, True)]
        # "Inside" itself, as deep as it says or the scope's (None).
        inside_x = {"kind": "descendantOf", "urns": ["x"]}
        assert spans(inside_x) == [(0, None, False)]
        assert spans({**inside_x, "maxDepth": 4}) == [(0, 4, False)]
        assert [r.urn for r in anchor_groups(P(inside_x))[0].refs] == ["x"]
        # X, everything inside it and everything above it.
        assert spans(OR(inside_x, rel("descendant", IS("x")))) == [
            (0, None, False), (1, 20, True)]
        for raw in (TYPE("x"), AND(IS("x"), TYPE("t")), OR(IS("x"), TYPE("t")),
                    rel("ancestor", IS("x"), quantifier="none"), rel("ancestor", TYPE("t")),
                    rel("descendant", IS("x"), count={"op": "gte", "value": 1}),
                    rel("child", TYPE("t")), rel("root", IS("x")),
                    {"kind": "group", "op": "not", "children": [IS("x")]}):
            assert anchor_groups(P(raw)) is None, raw

    def test_how_far_each_axis_reaches_by_default(self):
        assert P(rel("parent")).hop_range() == (1, 1)
        assert P(rel("upstream")).hop_range() == (1, 1)
        assert P(rel("downstream", minHops=2)).hop_range() == (2, 2)
        assert P(rel("neighbor", maxHops=3)).hop_range() == (1, 3)
        assert P(rel("ancestor")).hop_range() == (1, 20)
        assert P(rel("descendant", minHops=2)).hop_range() == (2, 20)
        assert P(rel("root")).hop_range() == (1, 20)

    def test_conditions_nest_and_round_trip(self):
        raw = rel("downstream", rel("parent", TYPE("workspace")), maxHops=3,
                  edge={"kind": "edgeProperty", "key": "confidence", "op": "gte",
                        "value": 0.8, "valueType": "number"},
                  edgeTypes=["FLOWS_TO"], count={"op": "gte", "value": 2})
        p = P(AND(raw))
        assert isinstance(p.children[0], RelatedPredicate)
        assert isinstance(p.children[0].where, RelatedPredicate)
        again = P(p.model_dump(by_alias=True, exclude_none=True))
        assert again == p


# ---------------------------------------------------------------------------
# The service's caps
# ---------------------------------------------------------------------------

class TestValidation:
    def test_relationships_nest_three_deep(self):
        _validate_predicate(P(rel("upstream", rel("parent", rel("root", TYPE("domain"))))))
        with pytest.raises(ValidationError, match=r"\$.where.where.where.*more than 3 deep"):
            _validate_predicate(P(rel("upstream", rel("parent", rel("root",
                                                                     rel("child"))))))

    def test_lineage_past_three_hops_is_traced_at_the_top(self):
        """Past the hops a candidate tests itself, a relationship is traced
        from its far end: at least one relative, at the top of the query.
        Anywhere else it is refused, pointing at Cypher."""
        _validate_predicate(P(rel("downstream", TYPE("dashboard"), maxHops=3)))
        _validate_predicate(P(rel("downstream", TYPE("dashboard"), maxHops=4)))
        _validate_predicate(P(AND(TYPE("dataset"), rel("upstream", TYPE("topic"), maxHops=10))))
        too_far = rel("downstream", TYPE("dashboard"), maxHops=4)
        for raw in (OR(TYPE("dataset"), too_far),
                    {"kind": "group", "op": "not", "children": [too_far]},
                    {**too_far, "quantifier": "none"}, {**too_far, "quantifier": "all"},
                    {**too_far, "count": {"op": "gte", "value": 2}},
                    rel("parent", too_far)):
            with pytest.raises(ValidationError, match=r"4 hops\. Following more than 3 works for "
                                                       r"'at least one' at the top.*Cypher"):
                _validate_predicate(P(raw))

    def test_a_query_traces_one_relationship_at_most(self):
        traced = rel("upstream", TYPE("topic"), maxHops=5)
        _count_and_validate(_query(AND(traced, rel("downstream", TYPE("dashboard")))))
        # Walked from the entities it names: not a trace.
        _count_and_validate(_query(AND(traced, rel("downstream", IS("u"), maxHops=10))))
        with pytest.raises(ValidationError, match="2 relationships in this query follow "
                                                  "lineage more than 3 hops, and one may"):
            _count_and_validate(_query(AND(traced, rel("downstream", TYPE("dashboard"),
                                                       maxHops=6))))

    def test_lineage_walked_from_named_entities_goes_ten(self):
        _validate_predicate(P(AND(TYPE("dataset"), rel("upstream", IS("u"), maxHops=10))))
        # Not walked from them: under OR, quantified, or nested.
        for raw in (OR(TYPE("dataset"), rel("upstream", IS("u"), maxHops=10)),
                    rel("upstream", IS("u"), maxHops=10, quantifier="none"),
                    rel("parent", rel("upstream", IS("u"), maxHops=10))):
            with pytest.raises(ValidationError, match="Following more than 3 works"):
                _validate_predicate(P(raw))

    def test_lineage_from_inside_named_entities_goes_ten_too(self):
        """What a container's lineage question asks: is it, or is inside it."""
        _validate_predicate(P(rel("upstream", OR(IS("ds"), rel("ancestor", IS("ds"))), maxHops=10)))
        # More than named entities: traced from what it matches instead.
        _validate_predicate(P(rel("upstream", OR(IS("ds"), TYPE("t")), maxHops=4)))
        with pytest.raises(ValidationError, match="Following more than 3 works"):
            _validate_predicate(P(rel("upstream", OR(IS("ds"), TYPE("t")), maxHops=4,
                                      quantifier="none")))

    def test_a_rule_follows_lineage_one_hop(self):
        _validate_predicate(P(rel("upstream", TYPE("topic"))), rule=True)
        with pytest.raises(ValidationError, match="a rule follows lineage one hop"):
            _validate_predicate(P(rel("upstream", TYPE("topic"), maxHops=2)), rule=True)
        with pytest.raises(view_library.LibraryError, match="a rule follows lineage one hop"):
            view_library._check_predicate(rel("downstream", IS("u"), maxHops=2), rule=True)
        # A saved query may.
        view_library._check_predicate(rel("downstream", IS("u"), maxHops=2), rule=False)

    def test_a_rule_may_use_every_other_relationship(self):
        for raw in (rel("parent", TYPE("domain")), rel("root", IS("u")),
                    rel("child", {"kind": "property", "key": "description",
                                  "op": "isNotEmpty"}, quantifier="all"),
                    rel("child", count={"op": "gt", "value": 100}),
                    rel("upstream", {"kind": "hasProperty", "key": "owner"})):
            view_library._check_predicate(raw, rule=True)

    @pytest.mark.parametrize("inner", [
        {"kind": "withinHops", "urns": ["u"], "hops": 2},
        {"kind": "path", "sourceUrns": ["a"], "targetUrns": ["b"]},
    ])
    def test_route_kinds_cant_sit_in_a_relationships_condition(self, inner):
        with pytest.raises(ValidationError, match=r"\$.where.*can't sit inside"):
            _validate_predicate(P(rel("parent", inner)))

    def test_inside_a_container_may_be_a_relatives_condition(self):
        inside = {"kind": "descendantOf", "urns": ["u"]}
        assert _validate_predicate(P(rel("parent", inside))) == 2
        assert _validate_predicate(P(rel("downstream", OR(inside, TYPE("t"))))) == 3

    def test_rollups_are_followed_one_hop(self):
        _validate_predicate(P(rel("downstream", edgeTypes=["AGGREGATED"])))
        with pytest.raises(ValidationError, match="AGGREGATED edges.*one hop"):
            _validate_predicate(P(rel("downstream", edgeTypes=["AGGREGATED"], maxHops=2)))

    def test_a_relationships_edge_filter_is_held_to_the_edge_caps(self):
        many = {"kind": "edgeGroup", "op": "and", "children": [
            {"kind": "edgeHasProperty", "key": f"k{i}"} for i in range(17)]}
        with pytest.raises(ValidationError, match=r"\$.edge has 17 conditions"):
            _validate_predicate(P(rel("upstream", edge=many)))
        with pytest.raises(ValidationError, match="confidence"):
            _validate_predicate(P(rel("upstream", edge={
                "kind": "edgeProperty", "key": "confidence", "op": "gt", "value": "high",
                "valueType": "number"})))

    def test_a_conditions_leaves_count(self):
        assert _validate_predicate(P(rel("parent", AND(TYPE("a"), TYPE("b"))))) == 3
        wide = rel("child", AND(*[TYPE(f"t{i}") for i in range(64)]))
        with pytest.raises(ValidationError, match="65 leaves"):
            _count_and_validate(_query(wide))

    def test_a_share_link_never_follows_one(self):
        assert follows_relationships(P(AND(TYPE("dataset"), rel("parent", TYPE("domain")))))
        assert not follows_relationships(P(AND(TYPE("dataset"))))


# ---------------------------------------------------------------------------
# The reference semantics
# ---------------------------------------------------------------------------

def _graph() -> StubDeepSearchProvider:
    """Sales ⊃ {orders ⊃ {id, amount}, customers, shared}; Finance ⊃ shared;
    events → orders → revenue; a → b → c → a; d1 → {d2, d3} → d4; and a
    rollup Sales ⇒ Finance."""
    nodes = [
        ("sales", "domain"), ("finance", "workspace"), ("orders", "dataset"),
        ("id", "column"), ("amount", "column"), ("customers", "dataset"),
        ("shared", "dataset"), ("events", "topic"), ("revenue", "dashboard"),
        ("a", "dataset"), ("b", "dataset"), ("c", "dataset"),
        ("d1", "dataset"), ("d2", "dataset"), ("d3", "dataset"), ("d4", "dataset"),
    ]
    contains = [("sales", "orders"), ("orders", "id"), ("orders", "amount"),
                ("sales", "customers"), ("sales", "shared"), ("finance", "shared")]
    lineage = [("events", "orders", 0.9), ("orders", "revenue", 0.5), ("a", "b", 0.9),
               ("b", "c", 0.9), ("c", "a", 0.9), ("d1", "d2", 0.9), ("d1", "d3", 0.9),
               ("d2", "d4", 0.9), ("d3", "d4", 0.9)]
    return StubDeepSearchProvider(
        nodes=[{"urn": u, "entityType": t, "displayName": u,
                **({"description": "pk"} if u == "id" else {})} for u, t in nodes],
        edges=([{"source": s, "target": t, "type": "CONTAINS"} for s, t in contains]
               + [{"source": s, "target": t, "type": "FLOWS_TO", "confidence": c}
                  for s, t, c in lineage]
               + [{"source": "sales", "target": "finance", "type": "AGGREGATED"}]))


async def _matching(raw) -> list:
    stub = _graph()
    answer = await stub.deep_search_membership(
        SimpleNamespace(root_urns=None, entity_types=None), [("q", P(raw))],
        [n["urn"] for n in stub._nodes])
    return sorted(answer["matches"]["q"])


class TestSemantics:
    async def test_the_tree_axes(self):
        assert await _matching(rel("parent", TYPE("domain"))) == [
            "customers", "orders", "shared"]
        assert await _matching(rel("child", TYPE("column"))) == ["orders"]
        assert await _matching(rel("descendant", TYPE("column"))) == ["orders", "sales"]
        assert await _matching(rel("ancestor", TYPE("domain"), minHops=2)) == ["amount", "id"]

    async def test_a_root_is_a_container_nothing_contains(self):
        # "shared" has two; either will do. A top-level entity has none.
        assert "shared" in await _matching(rel("root", IS("finance")))
        assert "shared" in await _matching(rel("root", IS("sales")))
        assert "sales" not in await _matching(rel("root"))
        assert await _matching(rel("root", IS("orders"))) == []

    async def test_an_entity_is_never_its_own_relative(self):
        """Round the cycle a → b → c → a, a reaches itself at three hops."""
        assert await _matching(rel("downstream", IS("a"), maxHops=3)) == ["b", "c"]

    async def test_a_route_passes_no_entity_twice(self):
        """x ⇄ y → … x → z: z is one hop from x, never three (x → y → x → z)."""
        stub = StubDeepSearchProvider(
            nodes=[{"urn": u, "entityType": "dataset", "displayName": u} for u in "xyz"],
            edges=[{"source": a, "target": b, "type": "FLOWS_TO"}
                   for a, b in (("x", "y"), ("y", "x"), ("x", "z"))])
        answer = await stub.deep_search_membership(
            SimpleNamespace(root_urns=None, entity_types=None),
            [("q", P(rel("downstream", IS("z"), minHops=2, maxHops=3)))], ["x", "y", "z"])
        assert answer["matches"]["q"] == ["y"]

    async def test_a_containment_route_passes_no_entity_twice(self):
        """x ⇄ y, x ⊃ z: z is one level below x, never three (x → y → x → z) —
        so x is no ancestor of z's from level 2, and holds it from level 2
        only by way of y."""
        stub = StubDeepSearchProvider(
            nodes=[{"urn": u, "entityType": "folder", "displayName": u} for u in "xyz"],
            edges=[{"source": a, "target": b, "type": "CONTAINS"}
                   for a, b in (("x", "y"), ("y", "x"), ("x", "z"))])

        async def matching(raw):
            answer = await stub.deep_search_membership(
                SimpleNamespace(root_urns=None, entity_types=None), [("q", P(raw))], ["x", "y", "z"])
            return sorted(answer["matches"]["q"])
        assert await matching(rel("ancestor", IS("x"), minHops=2, maxHops=3)) == []
        assert await matching(rel("descendant", IS("z"), minHops=2, maxHops=3)) == ["y"]
        # From level 1, as before: a shorter route reaches whatever a longer one does.
        assert await matching(rel("ancestor", IS("x"), maxHops=3)) == ["y", "z"]

    async def test_counts_are_of_distinct_entities(self):
        """d1 reaches d4 two ways; it counts once."""
        assert "d1" in await _matching(rel("downstream", maxHops=2,
                                           count={"op": "eq", "value": 3}))

    async def test_every_one_needs_one_at_least(self):
        described = {"kind": "property", "key": "description", "op": "isNotEmpty"}
        assert await _matching(rel("child", described, quantifier="all")) == []
        assert "id" not in await _matching(rel("child", quantifier="all", where=TYPE("x")))
        assert "id" in await _matching(rel("child", TYPE("x"), quantifier="none"))

    async def test_rollups_count_only_when_named(self):
        assert await _matching(rel("downstream", TYPE("workspace"))) == []
        assert await _matching(rel("downstream", TYPE("workspace"),
                                   edgeTypes=["AGGREGATED"])) == ["sales"]

    async def test_every_edge_walked_meets_the_edge_filter(self):
        confident = {"kind": "edgeProperty", "key": "confidence", "op": "gte",
                     "value": 0.8, "valueType": "number"}
        assert await _matching(rel("downstream", TYPE("dashboard"), maxHops=2)) == [
            "events", "orders"]
        assert await _matching(rel("downstream", TYPE("dashboard"), maxHops=2,
                                   edge=confident)) == []


# ---------------------------------------------------------------------------
# The Cypher
# ---------------------------------------------------------------------------

class TestCompiler:
    def test_a_relationship_waits_in_the_tail_behind_the_head(self):
        c = _compiler()
        head = c.compile(P(AND(TYPE("dataset"), rel("parent", TYPE("domain")))))
        assert head == "toLower(labels(n)[0]) IN $p0"
        assert c.tail == [
            "ANY(_xb1 IN [(n)<-[:CONTAINS]-(_xr1) WHERE ID(_xr1) <> ID(n) "
            "AND toLower(labels(_xr1)[0]) IN $p2 | true] WHERE _xb1)"]
        assert c.params == {"p0": ["dataset"], "p2": ["domain"]}

    def test_cheaper_relationships_run_first(self):
        c = _compiler()
        c.compile(P(AND(rel("descendant", TYPE("c")), rel("downstream", maxHops=3),
                        rel("parent"))))
        parent, downstream, descendant = c.tail
        assert "[(n)<-[:CONTAINS]-(" in parent
        assert "[(n)-[:FLOWS_TO*1..3]->(" in downstream
        assert "[(n)-[:CONTAINS*1..20]->(" in descendant

    def test_a_relatives_simple_tests_filter_and_the_rest_is_projected(self):
        c = _compiler()
        c.compile(P(rel("child", AND(TYPE("column"), rel("upstream")))))
        [stage] = c.tail
        assert stage.startswith("ANY(_xb0 IN [(n)-[:CONTAINS]->(_xr0) WHERE ID(_xr0) <> ID(n) "
                                "AND toLower(labels(_xr0)[0]) IN $p1 | coalesce(ANY(_xb2 IN "
                                "[(_xr0)<-[:FLOWS_TO]-(_xr2) WHERE ID(_xr2) <> ID(_xr0)")
        # The default lineage types leave the rollups out.
        assert "AGGREGATED" not in stage

    def test_quantifiers_and_counts(self):
        def tail(raw):
            c = _compiler()
            c.compile(P(raw))
            return c.tail[0]

        assert tail(rel("child", quantifier="none")).startswith("NOT ANY(_xb0 IN [")
        every = tail(rel("child", TYPE("column"), quantifier="all"))
        assert every.startswith("coalesce(reduce(_xa0 = null, _xb0 IN [(n)-[:CONTAINS]->(_xr0) "
                                "WHERE ID(_xr0) <> ID(n) | coalesce(toLower(labels(_xr0)[0])")
        counted = tail(rel("upstream", maxHops=2, count={"op": "gte", "value": 3}))
        assert counted.startswith("size(reduce(_xa0 = [], _xi0 IN [(n)<-[:FLOWS_TO*1..2]-(_xr0)")
        assert counted.endswith(") >= $p1")

    def test_a_root_is_said_in_the_projection(self):
        c = _compiler()
        c.compile(P(rel("root", TYPE("domain"))))
        assert ("[(n)<-[:CONTAINS*1..20]-(_xr0) WHERE ID(_xr0) <> ID(n) AND "
                "toLower(labels(_xr0)[0]) IN $p1 | size([(_xr0)<-[:CONTAINS]-(_xy0) | 1]) = 0]"
                in c.tail[0])

    def test_one_edge_or_a_path_of_them_meets_the_edge_filter(self):
        edge = {"kind": "edgeHasProperty", "key": "confidence"}
        c = _compiler()
        c.compile(P(AND(rel("upstream", edge=edge), rel("upstream", maxHops=2, edge=edge))))
        one, path = c.tail
        assert "[(n)<-[_xe0:FLOWS_TO]-(_xr0) WHERE ID(_xr0) <> ID(n) AND " \
               "(EXISTS(_xe0.`confidence`) OR coalesce(_xe0.properties, '') CONTAINS $p" in one
        assert re.search(r"\[_xp(\d) = \(n\)<-\[:FLOWS_TO\*1\.\.2\]-\(_xr\1\) WHERE ID\(_xr\1\) "
                         r"<> ID\(n\) AND ALL\(_xe\1 IN relationships\(_xp\1\) WHERE "
                         r"\(EXISTS\(_xe\1\.`confidence`\) OR coalesce\(_xe\1\.properties, ''\) "
                         r"CONTAINS \$p", path), path

    def test_a_users_edge_property_is_read_from_the_json_there_too(self):
        c = _compiler()
        c.compile(P(rel("upstream", edge={"kind": "edgeHasProperty", "key": "transform"})))
        assert ("AND (EXISTS(_xe0.`transform`) OR coalesce(_xe0.properties, '') CONTAINS $p1) "
                "| true]") in c.tail[0]
        assert c.params["p1"] == '"transform": '

    def test_lineage_naming_its_far_end_is_walked_from_it(self):
        c = _compiler()
        head = c.compile(P(AND(TYPE("dataset"),
                               rel("upstream", IS("src"), minHops=2, maxHops=4))))
        assert head == "toLower(labels(n)[0]) IN $p0" and c.tail == []
        fragment, params, _ = _build_within_hops_continuation(c.hoisted_within_hops, 7)
        # Past one hop, a route that passes an entity twice is refused
        # outright: FalkorDB's own walk lets one end on an entity it passed.
        assert fragment == (
            "MATCH _whP0 = (anchor)-[:FLOWS_TO*2..4]->(n) WHERE anchor.urn IN $_whUrns7 "
            "AND ID(anchor) <> ID(n) AND size(nodes(_whP0)) = size(reduce(_xs_wh0 = [], "
            "_xm_wh0 IN nodes(_whP0) | CASE WHEN _xm_wh0 IN _xs_wh0 THEN _xs_wh0 "
            "ELSE _xs_wh0 + [_xm_wh0] END)) WITH DISTINCT n")
        assert params == {"_whUrns7": ["src"]}

    def test_lineage_from_inside_named_entities_is_walked_from_their_contents(self):
        c = _compiler()
        head = c.compile(P(rel("upstream", OR(IS("ds"), rel("ancestor", IS("ds"))), maxHops=3)))
        assert head == "true" and c.tail == []
        fragment, params, _ = _build_within_hops_continuation(c.hoisted_within_hops, 0)
        # Back from the candidate to an entity on a route, then up the tree
        # from it — one parent a step — to the one named, or to itself.
        assert fragment == (
            "MATCH _whP0 = (anchor)-[:FLOWS_TO*1..3]->(n) "
            "MATCH _whC0 = (anchor)<-[:CONTAINS*0..20]-(_whG0) WHERE "
            "((_whG0.urn IN $_whUrns0 AND length(_whC0) >= 0 AND length(_whC0) <= 0) OR "
            "(_whG0.urn IN $_whUrns1 AND length(_whC0) >= 1 AND length(_whC0) <= 20)) "
            "AND ID(anchor) <> ID(n) WITH DISTINCT n")
        assert params == {"_whUrns0": ["ds"], "_whUrns1": ["ds"]}

    def test_lineage_from_two_levels_inside_named_entities_climbs_no_entity_twice(self):
        c = _compiler()
        c.compile(P(rel("upstream", OR(IS("ds"), rel("ancestor", IS("ds"), minHops=2)), maxHops=3)))
        fragment, _, _ = _build_within_hops_continuation(c.hoisted_within_hops, 0)
        assert ("(_whG0.urn IN $_whUrns1 AND length(_whC0) >= 2 AND length(_whC0) <= 20 AND "
                "size(nodes(_whC0)) = size(reduce(_xs_whc0_1 = [], _xm_whc0_1 IN nodes(_whC0) | ") in fragment
        # The entity itself (level 0) is tested as before.
        assert "(_whG0.urn IN $_whUrns0 AND length(_whC0) >= 0 AND length(_whC0) <= 0)" in fragment
        # Above named entities, from level 2, the chain down passes none twice either.
        c = _compiler()
        c.compile(P(rel("upstream", OR(IS("x"), rel("descendant", IS("x"), minHops=2)), maxHops=3)))
        fragment, _, _ = _build_within_hops_continuation(c.hoisted_within_hops, 0)
        assert ("[_whQ0_1 = (anchor)-[:CONTAINS*2..20]->(_whX0_1) WHERE _whX0_1.urn IN $_whUrns1 AND "
                "size(nodes(_whQ0_1)) = size(reduce(") in fragment

    def test_inside_needs_the_containment_edges(self):
        c = _Compiler(lineage_edge_types={"FLOWS_TO"}, containment_edge_types=None)
        with pytest.raises(CompileError, match="containment edge types"):
            c.compile(P(rel("upstream", rel("ancestor", IS("ds")))))

    def test_past_one_hop_a_route_passes_no_entity_twice(self):
        c = _compiler()
        c.compile(P(rel("downstream", TYPE("dataset"), minHops=2, maxHops=3)))
        assert c.tail[0].startswith(
            "ANY(_xb0 IN [_xp0 = (n)-[:FLOWS_TO*2..3]->(_xr0) WHERE ID(_xr0) <> ID(n) AND "
            "size(nodes(_xp0)) = size(reduce(_xs0 = [], _xm0 IN nodes(_xp0) | ")

    def test_past_level_one_a_containment_route_passes_no_entity_twice(self):
        """FalkorDB follows trails: a route never takes a relationship twice
        but may pass an entity again, so a loop would bring one in."""
        c = _compiler()
        c.compile(P(rel("descendant", TYPE("dataset"), minHops=2, maxHops=3)))
        assert c.tail[0].startswith(
            "ANY(_xb0 IN [_xp0 = (n)-[:CONTAINS*2..3]->(_xr0) WHERE ID(_xr0) <> ID(n) AND "
            "size(nodes(_xp0)) = size(reduce(_xs0 = [], _xm0 IN nodes(_xp0) | ")
        c = _compiler()
        c.compile(P(rel("ancestor", IS("sales"), minHops=2, maxHops=3)))
        assert c.tail[0].startswith(
            "ANY(_xb0 IN [_xp0 = (n)<-[:CONTAINS*2..3]-(_xr0) WHERE ID(_xr0) <> ID(n) AND "
            "size(nodes(_xp0)) = size(reduce(_xs0 = [], _xm0 IN nodes(_xp0) | ")
        # From level 1 a shorter route reaches whatever a longer one does: no check.
        c = _compiler()
        c.compile(P(rel("descendant", TYPE("dataset"), maxHops=3)))
        assert "size(nodes(" not in c.tail[0]

    def test_containment_naming_its_far_end_clamps_and_keeps_the_exact_test(self):
        c = _compiler()
        assert c.compile(P(rel("ancestor", IS("sales"), maxHops=3))) == "true"
        assert (c.hoisted_root_urns, c.hoisted_max_depths) == ([["sales"]], [3])
        assert c.tail == ["ANY(_xb0 IN [(n)<-[:CONTAINS*1..3]-(_xr0) WHERE ID(_xr0) <> ID(n) "
                          "AND _xr0.urn IN $p1 | true] WHERE _xb0)"]

    def test_a_reference_that_named_nothing_matches_nothing(self):
        """What the service makes of it (``_NOTHING``): no relative meets it."""
        c = _compiler()
        nothing = {"kind": "group", "op": "not", "children": [{"kind": "all"}]}
        assert c.compile(P(rel("upstream", nothing))) == "true"
        assert c.tail[0].startswith("ANY(_xb0 IN [(n)<-[:FLOWS_TO]-(_xr0) WHERE "
                                    "ID(_xr0) <> ID(n) AND NOT (true)")

    def test_no_such_edges_relate_nothing(self):
        c = _Compiler(lineage_edge_types=set(), containment_edge_types={"CONTAINS"})
        c.compile(P(AND(rel("upstream", quantifier="none"), rel("downstream"),
                        rel("upstream", count={"op": "lte", "value": 2}))))
        assert c.tail == ["true", "false", "true"]

    def test_degree_in_a_projection_is_a_comprehension(self):
        c = _compiler()
        c.projected = True
        where = c.compile(P({"kind": "isOrphan", "edgeClass": "lineage"}))
        assert where == ("(size([(n)<-[:AGGREGATED|FLOWS_TO]-(_xd0) | 1]) + "
                         "size([(n)-[:AGGREGATED|FLOWS_TO]->(_xo0) | 1])) = $p1")
        c = _compiler()
        c.compile(P(rel("upstream", {"kind": "isRoot", "edgeClass": "lineage"})))
        assert "size([(_xr0)<-[:AGGREGATED|FLOWS_TO]-(_xd1) | 1]) = $p2" in c.tail[0]

    def test_a_relatives_properties_are_compared_natively(self):
        """The raw-property probe answers for a unit's own entities, not
        for their relatives."""
        c = _compiler()
        c.raw_leaves = []
        prop = {"kind": "property", "key": "owner", "op": "eq", "value": "x"}
        c.compile(P(OR(prop, rel("parent", prop))))
        assert [leaf.key for leaf in c.raw_leaves] == ["owner"]
        # The relative is never looked up in the probe's lists: its only ID
        # test is the one that keeps it from being the entity itself.
        assert "ID(n) IN $" in c.tail[0] and c.tail[0].count("ID(_xr") == 1


class TestStatements:
    def test_the_capped_prefix_runs_the_tail_before_its_cap(self):
        cypher = _build_candidate_cypher(
            where_fragment="n.a = 1", entity_types_param=False, candidate_cap=50,
            within_hops_continuation="MATCH h WITH DISTINCT n",
            tail=tail_clauses(["S1", "S2"]))
        assert cypher == ("MATCH (n) WHERE n.a = 1 MATCH h WITH DISTINCT n "
                          "WITH n, S1 AS _xt0 WHERE _xt0 WITH n, S2 AS _xt1 WHERE _xt1 "
                          "WITH n WITH n LIMIT 50")

    def test_a_unit_runs_it_after_its_clamps_and_hops_and_never_probes_it(self):
        ctx = Context(where="n.a = 1", params={}, sort=SortSpec((SortKey("n.urn"),)),
                      containment=("CONTAINS",), max_depth=12, within_hops="HOPS",
                      tail=("S1",))
        cypher, _ = match_statement(Unit("range", "L"), ctx, [[1]])
        assert cypher.endswith("WHERE ID(_r0) IN $_roots0 WITH DISTINCT n HOPS "
                               "WITH n, S1 AS _xt0 WHERE _xt0 WITH n")
        probe, _ = raw_probe_statement(Unit("range", "L"), replace_raw(ctx))
        assert "S1" not in probe and "HOPS" not in probe

    def test_an_ids_unit_leaves_out_the_walk_its_ids_already_meet(self):
        ctx = Context(where="n.a = 1", params={}, sort=SortSpec((SortKey("n.urn"),)),
                      containment=("CONTAINS",), max_depth=12, within_hops="H0 H1",
                      hop_parts=("H0", "H1"))
        cypher, params = match_statement(Unit("ids", roots=[4, 2], satisfies=0), ctx, [])
        assert cypher == ("UNWIND $_ids AS _ii MATCH (n) WHERE ID(n) = _ii AND "
                          "n.urn IS NOT NULL AND (n.a = 1) H1")
        assert params["_ids"] == [4, 2]
        # Every other unit takes every walk.
        assert match_statement(Unit("range", "L"), ctx, [])[0].endswith(" H0 H1")
        assert [u.roots for u in Unit("ids", roots=[1, 2, 3], satisfies=0).split()] == [[1], [2, 3]]
        assert Unit.from_dict(Unit("ids", roots=[1], satisfies=0).to_dict()).satisfies == 0
        assert Unit.from_dict({"kind": "range", "label": "L"}).satisfies is None

    def test_rules_side_by_side_never_share_a_name(self):
        provider = SimpleNamespace(_get_lineage_edge_types=lambda: {"FLOWS_TO"},
                                   _get_containment_edge_types=lambda: {"CONTAINS"})
        items = [(f"r{i}", P(rel("upstream", rel("parent", TYPE("domain")))))
                 for i in range(3)]
        columns, *_ = membership._compile(provider, items, {})
        per_rule = [set(re.findall(r"_x[a-z]\d+", where)) for _, where in columns]
        assert all(per_rule)
        assert per_rule[0].isdisjoint(per_rule[1]) and per_rule[1].isdisjoint(per_rule[2])

    def test_a_rule_tests_lineage_where_it_stands(self):
        """Membership runs no hop continuation: a lineage relationship naming
        its far end is tested from the entity instead."""
        provider = SimpleNamespace(_get_lineage_edge_types=lambda: {"FLOWS_TO"},
                                   _get_containment_edge_types=lambda: {"CONTAINS"})
        errors = {}
        columns, *_ = membership._compile(provider, [("r", P(rel("upstream", IS("u"))))],
                                          errors)
        assert not errors
        assert columns == [("r", "(ANY(_xb0 IN [(n)<-[:FLOWS_TO]-(_xr0) WHERE ID(_xr0) <> "
                                 "ID(n) AND _xr0.urn IN $p1 | true] WHERE _xb0))")]

    def test_a_rule_reads_inside_under_an_or_as_deep_as_the_scope(self):
        """Under an OR, "inside" is each entity's own test, read from its
        ancestors — as far up as the View's scope reaches, as a search's."""
        provider = SimpleNamespace(_get_lineage_edge_types=lambda: {"FLOWS_TO"},
                                   _get_containment_edge_types=lambda: {"CONTAINS"})
        rule = P(OR({"kind": "descendantOf", "urns": ["x"]}, TYPE("domain")))
        for scope_depth, reach in ((3, "*1..3]"), (None, "*1..12]")):
            errors = {}
            [(_, where)] = membership._compile(provider, [("r", rule)], errors,
                                               scope_depth=scope_depth)[0]
            assert not errors
            assert f"(n)<-[:CONTAINS{reach}-(_xr" in where


def replace_raw(ctx):
    return replace(ctx, raw_leaves=(RawLeaf("k", None, "exact", "r", "t"),))


# ---------------------------------------------------------------------------
# The service
# ---------------------------------------------------------------------------

def _service(stub) -> AdvancedSearchService:
    svc = AdvancedSearchService(SimpleNamespace(provider=stub), session=None, workspace_id="ws")
    eff = EffectiveViewScope(
        view_id="v", workspace_id="ws", data_source_id=None, canvas_kind="graph",
        root_urns=(), entity_type_allow_list=frozenset(), layer_allow_list=frozenset(),
        max_depth=12, scope_hash="h")

    async def resolve(requested):
        return eff

    async def guard(scope):
        return None

    svc._resolve_scope, svc._guard_view_data_source = resolve, guard
    return svc


class TestReachPlan:
    """A lineage relationship naming its far end drives the plan: one walk
    out from the entities it names — or from what is inside them — and only
    what it reaches, in scope, is read."""

    @staticmethod
    def _run(seen, *, reached=(20, 21, 22), anchors=(10, 11, 12)):
        async def run(cypher, params):
            seen.append((cypher, params))
            if cypher.startswith("MATCH (r:"):                      # the named entities
                return SimpleNamespace(result_set=[[10]])
            if "]->(_a)" in cypher:                                 # what is inside them
                return SimpleNamespace(result_set=[[list(anchors)]])
            if "MATCH _whP0" in cypher:                             # the walk
                return SimpleNamespace(result_set=[[list(reached)]])
            if "labels(n)" in cypher:                               # the scope's check
                return SimpleNamespace(result_set=[
                    [20, "u20", ["Column"], []], [21, None, ["Column"], []],
                    [22, "u22", ["_AggMeta"], []]])
            raise AssertionError(cypher)
        return run

    @staticmethod
    def _compiled(where):
        c = _compiler()
        c.compile(P(rel("upstream", where, maxHops=3)))
        return c

    async def test_it_reads_only_what_the_walk_reaches_in_scope(self):
        from backend.app.providers.falkordb_search import plan as plan_mod
        seen = []
        c = self._compiled(OR(IS("ds"), rel("ancestor", IS("ds"))))
        provider = SimpleNamespace(_entity_type_levels={"column": 1})
        plan = await plan_mod.reach_plan(self._run(seen), provider, _query({"kind": "all"}), c,
                                         ["Column"], ("CONTAINS",), width=2, notes=[])
        # 21 has no URN, 22 is bookkeeping: what the scope's own units skip.
        assert [(u.kind, u.roots, u.satisfies) for u in plan.units] == [("ids", [20], 0)]
        walk = next(p for cy, p in seen if "MATCH _whP0" in cy)
        assert walk["_anchors"] == [10, 11, 12]
        assert "ID(anchor) <> ID(n)" in next(cy for cy, _ in seen if "MATCH _whP0" in cy)
        # One row each, however many IDs: FalkorDB cuts a reply at
        # RESULTSET_SIZE rows (10,000 on the stock image) without saying so.
        assert all(cy.endswith("RETURN collect(ID(_a))") or cy.endswith("RETURN collect(ID(n))")
                   for cy, _ in seen if "]->(_a)" in cy or "MATCH _whP0" in cy)

    async def test_it_steps_aside_when_the_walk_reaches_too_far(self, monkeypatch):
        from backend.app.providers.falkordb_search import plan as plan_mod
        c = self._compiled(IS("ds"))
        provider = SimpleNamespace(_entity_type_levels={})
        monkeypatch.setattr(plan_mod, "REACH_MAX", 2)
        assert await plan_mod.reach_plan(self._run([]), provider, _query({"kind": "all"}), c,
                                         ["Column"], ("CONTAINS",), width=2, notes=[]) is None
        monkeypatch.setattr(plan_mod, "REACH_MAX", 50_000)
        monkeypatch.setattr(plan_mod, "REACH_ANCHORS_MAX", 2)
        c = self._compiled(rel("ancestor", IS("ds")))
        assert await plan_mod.reach_plan(self._run([]), provider, _query({"kind": "all"}), c,
                                         ["Column"], ("CONTAINS",), width=2, notes=[]) is None

    async def test_a_large_set_of_anchors_is_walked_in_parts(self, monkeypatch):
        from backend.app.providers.falkordb_search import plan as plan_mod
        seen = []
        c = self._compiled(rel("ancestor", IS("ds")))
        provider = SimpleNamespace(_entity_type_levels={"column": 1})
        monkeypatch.setattr(plan_mod, "REACH_STEP", 2)
        plan = await plan_mod.reach_plan(self._run(seen), provider, _query({"kind": "all"}), c,
                                         ["Column"], ("CONTAINS",), width=2, notes=[])
        assert [p["_anchors"] for cy, p in seen if "MATCH _whP0" in cy] == [[10, 11], [12]]
        assert [(u.kind, u.roots) for u in plan.units] == [("ids", [20])]
        # It stops as soon as what the parts reach passes the bound.
        seen.clear()
        monkeypatch.setattr(plan_mod, "REACH_MAX", 2)
        assert await plan_mod.reach_plan(self._run(seen), provider, _query({"kind": "all"}), c,
                                         ["Column"], ("CONTAINS",), width=2, notes=[]) is None
        assert len([1 for cy, _ in seen if "MATCH _whP0" in cy]) == 1

    async def test_it_steps_aside_when_the_walk_runs_out_of_time(self):
        from backend.app.providers.falkordb_search import plan as plan_mod

        async def run(cypher, params):
            if cypher.startswith("MATCH (r:"):
                return SimpleNamespace(result_set=[[10]])
            raise Exception("Query timed out")

        c = self._compiled(IS("ds"))
        provider = SimpleNamespace(_entity_type_levels={})
        assert await plan_mod.reach_plan(run, provider, _query({"kind": "all"}), c,
                                         ["Column"], ("CONTAINS",), width=2, notes=[]) is None

    async def test_entities_not_in_the_graph_reach_nothing(self):
        from backend.app.providers.falkordb_search import plan as plan_mod

        async def run(cypher, params):
            return SimpleNamespace(result_set=[])

        notes = []
        plan = await plan_mod.reach_plan(run, SimpleNamespace(_entity_type_levels={}),
                                         _query({"kind": "all"}), self._compiled(IS("ds")),
                                         ["Column"], ("CONTAINS",), width=2, notes=notes)
        assert plan.units == [] and "not in the graph" in notes[0]


class TestAboveX:
    """X's parent and ancestors are named entities too: found by walking up
    from X — a handful of nodes — never by every entity testing whether X
    lies below it."""

    @staticmethod
    def _run(seen, *, found=(10,), walked=(3, 4)):
        async def run(cypher, params):
            seen.append((cypher, params))
            if cypher.startswith("MATCH (r:"):                      # the named entities
                return SimpleNamespace(result_set=[[i] for i in found])
            if "collect(ID(_a))" in cypher:                         # the walk from them
                return SimpleNamespace(result_set=[[list(walked)]])
            if "labels(n)" in cypher:                               # the scope's check
                return SimpleNamespace(result_set=[
                    [i, f"u{i}", ["Column"], []] for i in params["_ids"]])
            raise AssertionError(cypher)
        return run

    async def test_ancestors_are_walked_up_and_children_down(self):
        from backend.app.providers.falkordb_search import plan as plan_mod
        seen = []
        entry = {"groups": [{"urns": ["x"], "lo": 1, "hi": 20, "up": True},
                            {"urns": ["x"], "lo": 1, "hi": 1}], "containment": ["CONTAINS"]}
        assert await plan_mod._anchor_ids(self._run(seen), ["Column"], entry) == [3, 4]
        walks = [cy for cy, _ in seen if "collect(ID(_a))" in cy]
        assert "MATCH (_a)-[:CONTAINS*1..20]->(_w)" in walks[0]
        assert "MATCH (_w)-[:CONTAINS*1..1]->(_a)" in walks[1]

    async def test_from_level_2_the_walk_from_them_passes_no_entity_twice(self):
        from backend.app.providers.falkordb_search import plan as plan_mod
        seen = []
        entry = {"groups": [{"urns": ["x"], "lo": 2, "hi": 20},
                            {"urns": ["x"], "lo": 2, "hi": 20, "up": True}], "containment": ["CONTAINS"]}
        await plan_mod._anchor_ids(self._run(seen), ["Column"], entry)
        walks = [cy for cy, _ in seen if "collect(ID(_a))" in cy]
        assert ("MATCH _ap = (_w)-[:CONTAINS*2..20]->(_a) WHERE size(nodes(_ap)) = "
                "size(reduce(_xs_ap = [], ") in walks[0]
        assert "MATCH _ap = (_a)-[:CONTAINS*2..20]->(_w) WHERE size(nodes(_ap)) = " in walks[1]

    async def test_a_search_naming_x_and_its_family_starts_from_them(self):
        from backend.app.providers.falkordb_search import plan as plan_mod
        seen = []
        family = OR(IS("x"), rel("ancestor", IS("x")), rel("descendant", IS("x")))
        query = _query(AND(family, TYPE("column")))
        c = _compiler()
        c.compile(query.predicate)
        plan = await plan_mod.named_plan(self._run(seen, walked=(3, 4)), SimpleNamespace(
            _entity_type_levels={}), query, c, ["Column"], ("CONTAINS",), width=2, notes=[])
        # X itself, what is below it, what is above it — each still tested.
        assert [(u.kind, u.roots, u.satisfies) for u in plan.units] == [
            ("ids", [3, 4], None), ("ids", [10], None)]
        walks = [cy for cy, _ in seen if "collect(ID(_a))" in cy]
        assert any("(_w)-[:CONTAINS*1..20]->(_a)" in w for w in walks)
        assert any("(_a)-[:CONTAINS*1..20]->(_w)" in w for w in walks)

    async def test_what_the_scopes_walk_bounds_is_left_to_it(self):
        from backend.app.providers.falkordb_search import plan as plan_mod
        for where in ({"kind": "descendantOf", "urns": ["x"]}, rel("ancestor", IS("x")),
                      rel("parent", IS("x")), TYPE("column")):
            query = _query(where)
            c = _compiler()
            c.compile(query.predicate)
            assert await plan_mod.named_plan(self._run([]), SimpleNamespace(
                _entity_type_levels={}), query, c, ["Column"], ("CONTAINS",),
                width=2, notes=[]) is None, where

    async def test_inside_under_an_or_reaches_as_deep_as_the_scope(self):
        from backend.app.providers.falkordb_search import plan as plan_mod
        seen = []
        query = SearchQuery.model_validate({
            "predicate": OR(IS("y"), {"kind": "descendantOf", "urns": ["x"]}),
            "scope": {"viewId": "v", "maxDepth": 4}, "options": {"results": "hits"}})
        c = _compiler()
        c.compile(query.predicate, scope_depth=query.scope.max_depth)
        await plan_mod.named_plan(self._run(seen), SimpleNamespace(_entity_type_levels={}),
                                  query, c, ["Column"], ("CONTAINS",), width=2, notes=[])
        assert any("(_w)-[:CONTAINS*0..4]->(_a)" in cy for cy, _ in seen)
        assert "(n)<-[:CONTAINS*1..4]-(_xr" in c.tail[0]

    def test_lineage_to_x_or_above_it_is_tested_on_the_walks_start(self):
        c = _compiler()
        c.compile(P(rel("upstream", OR(IS("x"), rel("descendant", IS("x"))), maxHops=3)))
        [entry] = c.hoisted_within_hops
        assert entry["groups"] == [{"urns": ["x"], "lo": 0, "hi": 0},
                                   {"urns": ["x"], "lo": 1, "hi": 20, "up": True}]
        [part], params, _ = within_hops_parts(c.hoisted_within_hops, 0)
        # One chain can't climb and descend at once: each group is a test on
        # the anchor, projected after the walk.
        assert re.fullmatch(
            r"MATCH _whP0 = \(anchor\)-\[:FLOWS_TO\*1\.\.3\]->\(n\) WHERE ID\(anchor\) <> ID\(n\) "
            r"WITH n, \(anchor\.urn IN \$_whUrns0 OR ANY\(_whB0_1 IN \[\(anchor\)-\[:CONTAINS\*1\.\.20\]"
            r"->\(_whX0_1\) WHERE _whX0_1\.urn IN \$_whUrns1 \| true\] WHERE _whB0_1\)\) AS _whA0 "
            r"WHERE _whA0 WITH DISTINCT n", part), part
        assert params == {"_whUrns0": ["x"], "_whUrns1": ["x"]}

    def test_lineage_to_what_is_inside_x_keeps_its_chain(self):
        c = _compiler()
        c.compile(P(rel("upstream", {"kind": "descendantOf", "urns": ["x"]}, maxHops=3)),
                  scope_depth=6)
        [entry] = c.hoisted_within_hops
        assert entry["groups"] == [{"urns": ["x"], "lo": 0, "hi": 6}]
        [part], _, _ = within_hops_parts(c.hoisted_within_hops, 0)
        assert "MATCH _whC0 = (anchor)<-[:CONTAINS*0..6]-(_whG0)" in part

    def test_lineage_above_x_goes_as_far_as_named_entities_do(self):
        # Walked from X's ancestors, so past the hops a candidate tests itself.
        assert _validate_predicate(P(rel("downstream", rel("descendant", IS("x")),
                                         maxHops=6))) == 3


def _tracing() -> _Compiler:
    c = _compiler()
    c.trace_beyond = 3
    return c


class TestTrace:
    """A relationship followed past the hops a candidate tests itself, asking
    for at least one relative at the top of the query, is traced from its far
    end: the head keeps every candidate and the walk is the whole test."""

    def test_it_is_hoisted_with_its_far_end_and_its_walk(self):
        c = _tracing()
        far = AND(TYPE("topic"), rel("parent", TYPE("domain")))
        head = c.compile(P(AND(TYPE("dataset"), rel("upstream", far, minHops=2, maxHops=6))))
        assert head.startswith("toLower(labels(n)[0]) IN $p")
        assert c.tail == [] and c.hoisted_within_hops == []
        t = c.hoisted_trace
        # From the far end to the candidate: what feeds it, followed forwards.
        assert (t["hops"], t["min_hops"], t["direction"], t["edge_types"], t["types"]) == (
            6, 2, "out", ["FLOWS_TO"], ["topic"])
        # The far end's plain conditions in one stage, its relationship in the next.
        assert len(t["far_end"]) == 2 and "labels(n)[0]" in t["far_end"][0]

    def test_only_one_at_the_top_asking_for_a_relative_is_traced(self):
        for raw in (rel("upstream", TYPE("topic"), maxHops=3),
                    rel("upstream", IS("u"), maxHops=6),
                    rel("upstream", TYPE("topic"), maxHops=6, quantifier="none"),
                    OR(TYPE("dataset"), rel("upstream", TYPE("topic"), maxHops=6))):
            c = _tracing()
            c.compile(P(raw))
            assert c.hoisted_trace is None, raw
        # Not where a trace can't run (membership), nor without the limit.
        c = _tracing()
        c.anchor_lineage = False
        c.compile(P(rel("upstream", TYPE("topic"), maxHops=6)))
        assert c.hoisted_trace is None and c.tail
        c = _compiler()
        c.compile(P(rel("upstream", TYPE("topic"), maxHops=6)))
        assert c.hoisted_trace is None and c.tail

    def test_one_over_no_edges_relates_nothing(self):
        c = _Compiler(lineage_edge_types=set(), containment_edge_types={"CONTAINS"})
        c.trace_beyond = 3
        assert c.compile(P(rel("upstream", TYPE("topic"), maxHops=6))) == "false"
        assert c.hoisted_trace is None

    def test_the_capped_engine_refuses_it(self):
        c = _tracing()
        c.compile(P(rel("upstream", TYPE("topic"), maxHops=6)))
        with pytest.raises(CompileError, match="more than 3 hops works for a search that "
                                               "lists its matches.*Cypher"):
            refuse_trace(c)
        refuse_trace(_compiler())

    def test_explain_shows_each_candidate_testing_it_and_says_how_it_runs(self):
        class _Provider:
            _entity_type_levels = {"dataset": 0}

            def _get_lineage_edge_types(self):
                return {"FLOWS_TO"}

            def _get_containment_edge_types(self):
                return {"CONTAINS"}

        result = explain_deep_search(_Provider(), _query(rel("upstream", TYPE("topic"),
                                                             maxHops=6)))
        assert "[:FLOWS_TO*1..6]" in result["hits_cypher"]
        assert any("walks out from there" in n for n in result["notes"])


class TestTracePlan:
    """What the far end matches is found across the data source, a band of a
    label at a time; one walk runs out from it; only what it reaches, in
    scope, is read — and past a bound or out of time, it is refused."""

    @staticmethod
    def _run(seen, *, matched=(10, 11), reached=(20, 21, 22)):
        async def run(cypher, params):
            seen.append((cypher, params))
            if cypher.startswith("CALL db.meta.stats()"):
                return SimpleNamespace(result_set=[[{"Column": 4, "Dataset": 3, "Topic": 2}]])
            if "AS first" in cypher:
                return SimpleNamespace(result_set=[["Topic", 10]])
            if "MATCH _whP0" in cypher:                             # the walk
                return SimpleNamespace(result_set=[[list(reached)]])
            if cypher.startswith("MATCH (n:"):                      # the far end's scan
                return SimpleNamespace(result_set=[[list(matched)]])
            if "labels(n)" in cypher:                               # the scope's check
                return SimpleNamespace(result_set=[
                    [20, "u20", ["Column"], []], [21, None, ["Column"], []],
                    [22, "u22", ["_AggMeta"], []]])
            raise AssertionError(cypher)
        return run

    @staticmethod
    async def _plan(run, *, labels=("Column", "Dataset", "Topic"), notes=None):
        from backend.app.providers.falkordb_search import plan as plan_mod
        c = _tracing()
        c.compile(P(rel("upstream", TYPE("topic"), maxHops=6)))
        return await plan_mod.reach_plan(run, SimpleNamespace(_entity_type_levels={"column": 1}),
                                         _query({"kind": "all"}), c, list(labels),
                                         ("CONTAINS",), width=2,
                                         notes=[] if notes is None else notes)

    async def test_it_reads_only_what_the_walk_from_the_far_end_reaches(self):
        seen = []
        plan = await self._plan(self._run(seen))
        # 21 has no URN, 22 is bookkeeping: what the scope's own units skip.
        # Every unit is the trace's answer, and the rest of the query applies.
        assert [(u.kind, u.roots, u.satisfies) for u in plan.units] == [("ids", [20], None)]
        scans = [cy for cy, _ in seen if cy.startswith("MATCH (n:") and "AS first" not in cy]
        # Only the label the far end's type can hold; its condition on each.
        assert scans and all(cy.startswith("MATCH (n:`Topic`)") for cy in scans)
        assert all("toLower(labels(n)[0]) IN $p" in cy and cy.endswith("RETURN collect(ID(n))")
                   for cy in scans)
        walk, params = next((cy, p) for cy, p in seen if "MATCH _whP0" in cy)
        assert params["_anchors"] == [10, 11]
        assert "(anchor)-[:FLOWS_TO*1..6]->(n)" in walk and "ID(anchor) <> ID(n)" in walk

    async def test_it_refuses_past_its_bounds(self, monkeypatch):
        from backend.app.providers.falkordb_search import plan as plan_mod
        monkeypatch.setattr(plan_mod, "REACH_ANCHORS_MAX", 1)
        with pytest.raises(CompileError, match="More than 1 entities match the far end this "
                                               "search follows more than 3 hops to"):
            await self._plan(self._run([]))
        monkeypatch.setattr(plan_mod, "REACH_ANCHORS_MAX", 200_000)
        monkeypatch.setattr(plan_mod, "REACH_MAX", 2)
        with pytest.raises(CompileError, match="reaches more than 2 entities"):
            await self._plan(self._run([]))

    async def test_it_refuses_when_it_runs_out_of_time(self):
        async def run(cypher, params):
            if cypher.startswith("CALL db.meta.stats()"):
                return SimpleNamespace(result_set=[[{"Topic": 2}]])
            if "AS first" in cypher:
                return SimpleNamespace(result_set=[["Topic", 10]])
            raise Exception("Query timed out")

        with pytest.raises(CompileError, match="took too long"):
            await self._plan(run)

    async def test_a_far_end_matching_nothing_reaches_nothing(self):
        seen, notes = [], []
        plan = await self._plan(self._run(seen, matched=()), notes=notes)
        assert plan.units == [] and "nothing in the data source matches" in notes[0]
        assert not any("MATCH _whP0" in cy for cy, _ in seen)


class TestService:
    async def test_a_search_by_relationship_end_to_end(self):
        page, _ = await _service(_graph()).search(_query(AND(
            TYPE("dataset"), rel("downstream", TYPE("dashboard")))))
        assert [h.node.urn for h in page.hits] == ["orders"]

    async def test_names_inside_a_condition_are_resolved(self):
        page, _ = await _service(_graph()).search(_query(AND(
            rel("upstream", {"kind": "is", "refs": [{"path": ["**", "events"]}]}))))
        assert [h.node.urn for h in page.hits] == ["orders"]
        [resolved] = page.scope_diagnostics.resolved_refs
        assert resolved.at == "$.children[0].where.refs[0]" and resolved.count == 1

    async def test_a_relationship_past_its_caps_is_a_400(self):
        with pytest.raises(ValidationError, match="Following more than 3 works"):
            await _service(_graph()).search(_query(AND(
                rel("downstream", TYPE("dashboard"), maxHops=5, quantifier="none"))))

    async def test_a_relationship_past_three_hops_is_traced(self):
        """events → orders → revenue, a → b → c → a, d1 → {d2, d3} → d4: fed by
        a topic within five hops; fed, two to five hops back, by what is
        itself fed — in the cycle only (events and d1 are fed by nothing)."""
        page, _ = await _service(_graph()).search(_query(AND(
            rel("upstream", TYPE("topic"), maxHops=5))))
        assert sorted(h.node.urn for h in page.hits) == ["orders", "revenue"]
        page, _ = await _service(_graph()).search(_query(AND(
            rel("upstream", rel("upstream"), minHops=2, maxHops=5))))
        assert sorted(h.node.urn for h in page.hits) == ["a", "b", "c"]


# ---------------------------------------------------------------------------
# Edge types: named in any case, every link, every edge
# ---------------------------------------------------------------------------

#: A data source's edge types, each one's upper case → its spellings there:
#: the graph keeps ``produces`` in lower case beside the declared PRODUCES.
SPELLINGS = {"AGGREGATED": ["AGGREGATED"], "CONTAINS": ["CONTAINS"], "FLOWS_TO": ["FLOWS_TO"],
             "PRODUCES": ["PRODUCES", "produces"], "TAGGED_WITH": ["TAGGED_WITH"]}


def _spelled() -> _Compiler:
    return _compiler(edge_type_spellings=SPELLINGS)


def _tagged() -> StubDeepSearchProvider:
    """job → orders → revenue (lineage); orders and revenue tagged PII;
    job contains a step; ``lonely`` has no edges at all."""
    nodes = [("job", "dataJob"), ("step", "task"), ("orders", "dataset"),
             ("revenue", "dashboard"), ("pii", "tag"), ("lonely", "dataset")]
    edges = [("job", "orders", "produces"), ("orders", "revenue", "FLOWS_TO"),
             ("orders", "pii", "TAGGED_WITH"), ("revenue", "pii", "TAGGED_WITH"),
             ("job", "step", "CONTAINS")]
    return StubDeepSearchProvider(
        nodes=[{"urn": u, "entityType": t, "displayName": u} for u, t in nodes],
        edges=[{"source": s, "target": t, "type": k} for s, t, k in edges],
        lineage_edge_types=["produces", "FLOWS_TO"])


async def _tagged_matching(raw) -> list:
    stub = _tagged()
    answer = await stub.deep_search_membership(
        SimpleNamespace(root_urns=None, entity_types=None), [("q", P(raw))],
        [n["urn"] for n in stub._nodes])
    return sorted(answer["matches"]["q"])


class TestEdgeTypes:
    def test_a_named_type_is_read_whatever_its_case(self):
        c = _spelled()
        c.compile(P(rel("downstream", TYPE("dataset"), edgeTypes=["Produces"])))
        assert "(n)-[:PRODUCES|produces]->(_xr0)" in c.tail[0]
        assert _spelled().compile(P({"kind": "isLeaf", "edgeTypes": ["tagged_with"]})) == (
            "NOT (n)-[:TAGGED_WITH]->()")

    def test_a_type_the_data_source_lacks_is_refused_naming_the_nearest(self):
        with pytest.raises(CompileError, match="Edge type 'PRODUCE' isn't in this data source "
                                               "— did you mean PRODUCES"):
            _spelled().compile(P(rel("downstream", edgeTypes=["PRODUCE"])))
        with pytest.raises(CompileError, match="Edge type 'qqq' isn't in this data source$"):
            _spelled().compile(P({"kind": "hasIncoming", "edgeTypes": ["qqq"]}))

    def test_a_relationship_never_walks_containment_as_a_link(self):
        with pytest.raises(CompileError, match="contains is a containment edge — follow it "
                                               "with Contains or Is inside"):
            _spelled().compile(P(rel("upstream", edgeTypes=["contains"])))
        # Counting its edges is another matter: more than five children.
        c = _spelled()
        c.compile(P({"kind": "degree", "direction": "out", "op": "gt", "value": 5,
                     "edgeTypes": ["contains"]}))
        assert c.tail == ["size([(n)-[:CONTAINS]->(_xo0) | 1]) > $p1"]

    def test_links_are_every_type_but_containment(self):
        assert _spelled().compile(P({"kind": "isOrphan", "edgeClass": "links"})) == (
            "(NOT (n)<-[:AGGREGATED|FLOWS_TO|PRODUCES|TAGGED_WITH|produces]-() AND "
            "NOT (n)-[:AGGREGATED|FLOWS_TO|PRODUCES|TAGGED_WITH|produces]->())")

    def test_a_relationship_through_every_link_leaves_out_the_rollups(self):
        c = _spelled()
        c.compile(P(rel("neighbor", TYPE("tag"), edgeClass="links")))
        assert "(n)-[:FLOWS_TO|PRODUCES|TAGGED_WITH|produces]-(_xr0)" in c.tail[0]

    def test_any_is_every_edge_type(self):
        assert _spelled().compile(P({"kind": "hasIncoming", "edgeClass": "any"})) == (
            "(n)<-[:AGGREGATED|CONTAINS|FLOWS_TO|PRODUCES|TAGGED_WITH|produces]-()")
        c = _spelled()
        c.compile(P({"kind": "withinHops", "urns": ["u"], "hops": 2, "edgeClass": "any"}))
        assert "TAGGED_WITH" in c.hoisted_within_hops[0]["edge_types"]

    def test_every_link_counts_in_a_projection_too(self):
        c = _spelled()
        c.compile(P(rel("upstream", {"kind": "isRoot", "edgeClass": "links"})))
        assert ("size([(_xr0)<-[:AGGREGATED|FLOWS_TO|PRODUCES|TAGGED_WITH|produces]-(_xd1) "
                "| 1]) = $p2") in c.tail[0]

    def test_every_link_needs_the_resolved_ontology(self):
        for raw in ({"kind": "isRoot", "edgeClass": "links"}, rel("upstream", edgeClass="links")):
            c = _Compiler()
            with pytest.raises(CompileError, match="ontology resolution must complete"):
                c.compile(P(raw))

    def test_without_the_data_sources_types_names_are_taken_as_given(self):
        c = _compiler()
        c.compile(P(rel("downstream", edgeTypes=["Whatever"])))
        assert "[:Whatever]" in c.tail[0]
        # And any edge is what the ontology classifies.
        assert _compiler().compile(P({"kind": "hasIncoming", "edgeClass": "any"})) == (
            "(n)<-[:AGGREGATED|CONTAINS|FLOWS_TO]-()")

    def test_the_provider_spells_every_type_it_has(self):
        """What the ontology declares, what the graph holds, each in every
        spelling the graph has it in."""
        from backend.app.providers.falkordb_provider import FalkorDBProvider

        provider = FalkorDBProvider(host="localhost", port=1, graph_name="x", auth_enabled=False)
        provider.set_containment_edge_types(["CONTAINS"], from_ontology=True)
        provider.set_resolved_edge_metadata({"PRODUCES": {}, "TAGGED_WITH": {}, "FLOWS_TO": {}},
                                            ["FLOWS_TO", "PRODUCES"])
        provider._observed_rel_types = {"produces", "FLOWS_TO", "Custom", "CONTAINS"}
        c = _build_compiler_for_provider(provider)
        assert c._edge_type_spellings == {
            "CONTAINS": ["CONTAINS"], "CUSTOM": ["CUSTOM", "Custom"], "FLOWS_TO": ["FLOWS_TO"],
            "PRODUCES": ["PRODUCES", "produces"], "TAGGED_WITH": ["TAGGED_WITH"]}
        # Before the ontology is resolved, nothing is known to refuse a name by.
        bare = FalkorDBProvider(host="localhost", port=1, graph_name="y", auth_enabled=False)
        assert _build_compiler_for_provider(bare)._edge_type_spellings is None

    def test_a_walk_over_every_link_runs_after_a_lineage_one(self):
        c = _spelled()
        c.compile(P(AND(rel("neighbor", TYPE("tag"), edgeClass="links"),
                        rel("neighbor", TYPE("dataset")))))
        assert "[:FLOWS_TO]-(" in c.tail[0] and "TAGGED_WITH" in c.tail[1]

    async def test_the_reference_reads_names_and_classes_alike(self):
        assert await _tagged_matching(rel("downstream", TYPE("dataset"),
                                          edgeTypes=["PRODUCES"])) == ["job"]
        assert await _tagged_matching(rel("neighbor", TYPE("tag"))) == []
        assert await _tagged_matching(rel("neighbor", TYPE("tag"), edgeClass="links")) == [
            "orders", "revenue"]
        assert await _tagged_matching({"kind": "isOrphan"}) == ["lonely", "pii", "step"]
        assert await _tagged_matching({"kind": "isOrphan", "edgeClass": "links"}) == [
            "lonely", "step"]
        assert await _tagged_matching({"kind": "isOrphan", "edgeClass": "any"}) == ["lonely"]
        assert await _tagged_matching({"kind": "degree", "direction": "out", "op": "gte",
                                       "value": 2, "edgeClass": "any"}) == ["job", "orders"]
