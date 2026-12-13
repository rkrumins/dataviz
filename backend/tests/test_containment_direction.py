"""Containment is judged by its type's direction wherever a write is.

A ``CONTAINS`` edge points parent -> child; a ``BELONGS_TO``, and any containment type the
ontology declares ``target-to-source`` or ``child-to-parent``, points child -> parent. The write
gate, its loop climb, ``move`` ops, ``_op=delete`` cascades, the parent rule and the ontology's
``can_contain`` used to take every link's target as its child, so in a ``BELONGS_TO`` hierarchy:

* every child after a parent's first was refused as a second parent;
* loops were judged backwards: a node under the same parent by both types was a "loop";
* a deleted container's children were left behind;
* ``can_contain`` and the parent rule judged the parent as the child.

No database: the reads come from an in-memory branch, through the low-level calls the service
builds its own reads from (edge ids by side and type, then their skeletons), so the service's
climb and readers run as they do against Postgres.
"""
import asyncio
import json
import random

from backend.app.services.versioning.ontology import (
    EdgeRule, EntityRule, OntologyRules, validate_entities_rich,
)
from backend.app.services.versioning.service import GraphVersioningService, _parent_child
from backend.app.services.view_placement import (
    ContainmentTypes, containment_directions, containment_from_ontology,
)

CSET = ["CONTAINS", "BELONGS_TO"]


def _p(src, tgt, etype):
    return {"edgeType": etype, "sourceEntityId": src, "targetEntityId": tgt}


class _Branch(GraphVersioningService):
    """A branch held in memory: ``live`` edge id → (source, target, type), ``nodes`` node id →
    entity type."""

    def __init__(self, live, nodes=None):           # noqa: D401 — no service state needed
        self.live = dict(live)
        self.nodes = dict(nodes or {})

    async def _incident_edge_ids(self, s, graph_id, branch_id, node_ids, *,
                                 sides=("source", "target"), edge_types=None, as_of_seq=None):
        ids = set(node_ids)
        types = None if edge_types is None else {t.upper() for t in edge_types}
        return {eid for eid, (a, b, t) in self.live.items()
                if (types is None or t.upper() in types)
                and (("source" in sides and a in ids) or ("target" in sides and b in ids))}

    async def _current_skeletons(self, s, graph_id, branch_id, ids, as_of_seq=None):
        out = {}
        for i in ids:
            if i in self.live:
                out[i] = _p(*self.live[i])
            elif i in self.nodes:
                out[i] = {"entityType": self.nodes[i]}
        return out

    async def _current_values(self, s, graph_id, branch_id, ids, as_of_seq=None):
        return await self._current_skeletons(s, graph_id, branch_id, ids, as_of_seq)


def _gate(svc, creates, deleted=(), cset=CSET):
    return asyncio.run(svc._validate_edge_integrity(None, "g", "b", creates, set(deleted), cset))


def _said(violations):
    return [(v["entity_id"], v["reason"][:12]) for v in violations]


# ── where the direction comes from ───────────────────────────────────────────

def test_a_types_direction_comes_from_the_ontology_or_else_its_name():
    assert containment_directions(["contains", "BELONGS_TO"]) == {"CONTAINS": False, "BELONGS_TO": True}
    assert containment_directions({"part_of": True}) == {"PART_OF": True}
    declared = ContainmentTypes(["PART_OF", "BELONGS_TO"], {"PART_OF": True, "BELONGS_TO": False})
    assert containment_directions(declared) == {"PART_OF": True, "BELONGS_TO": False}
    # Every caller still takes it as the list of names it always was; a copy is the names alone.
    assert declared == ["PART_OF", "BELONGS_TO"] and json.dumps(declared) == '["PART_OF", "BELONGS_TO"]'
    assert containment_directions(list(declared)) == {"PART_OF": False, "BELONGS_TO": True}


def test_the_ontology_declares_each_containment_types_direction():
    from backend.app.ontology.models import RelationshipTypeDefEntry, ResolvedOntology
    from backend.app.ontology.rules import resolved_ontology_to_rules
    resolved = ResolvedOntology(
        containment_edge_types=["CONTAINS", "BELONGS_TO", "PART_OF"],
        edge_type_metadata={"PART_OF": {"direction": "child-to-parent"}},
        relationship_type_definitions={
            "CONTAINS": RelationshipTypeDefEntry(is_containment=True),
            "BELONGS_TO": RelationshipTypeDefEntry(is_containment=True),
            "PART_OF": RelationshipTypeDefEntry(is_containment=True, direction="child-to-parent"),
            "FLOWS_TO": RelationshipTypeDefEntry(is_lineage=True),
        })
    want = {"CONTAINS": False, "BELONGS_TO": True, "PART_OF": True}
    # What a publish judges by...
    rules = resolved_ontology_to_rules(resolved)
    assert rules.containment_directions() == want
    assert rules.edge_types["FLOWS_TO"].child_is_source is None
    # ...and what the API hands the write path and the import.
    assert containment_directions(ContainmentTypes(resolved.containment_edge_types,
                                                   containment_from_ontology(resolved))) == want


def test_a_links_parent_and_child_are_read_by_its_type():
    dirs = containment_directions(CSET)
    assert _parent_child(_p("s", "t", "CONTAINS"), dirs) == ("s", "t")
    assert _parent_child(_p("t", "s", "belongs_to"), dirs) == ("s", "t")


# ── the write gate ───────────────────────────────────────────────────────────

def test_belongs_to_children_of_one_parent_are_not_second_parents():
    svc = _Branch({"l1": ("t1", "s", "BELONGS_TO")})
    assert _gate(svc, [("l2", _p("t2", "s", "BELONGS_TO")), ("l3", _p("t3", "s", "BELONGS_TO"))]) == []


def test_a_child_with_a_parent_is_refused_a_second_by_either_type():
    svc = _Branch({"l1": ("t", "s1", "BELONGS_TO"), "c1": ("s1", "u", "CONTAINS")})
    got = _gate(svc, [
        ("again", _p("t", "s1", "BELONGS_TO")),     # the link it has: a duplicate
        ("second", _p("t", "s2", "BELONGS_TO")),    # t already sits in s1
        ("mixed", _p("s2", "t", "CONTAINS")),       # ...whichever type says so
        ("other", _p("u", "s2", "BELONGS_TO")),     # u sits in s1 by a CONTAINS
    ])
    assert _said(got) == [("again", "These entiti"), ("second", "This entity "),
                          ("mixed", "This entity "), ("other", "This entity ")]


def test_belongs_to_loops_are_judged_child_to_parent():
    # a holds b, b holds c: putting a inside c closes a loop, whichever type says so.
    svc = _Branch({"l1": ("b", "a", "BELONGS_TO"), "l2": ("c", "b", "BELONGS_TO")})
    got = _gate(svc, [("up", _p("a", "c", "BELONGS_TO")), ("down", _p("c", "a", "CONTAINS"))])
    assert {v["entity_id"] for v in got if "loop" in v["reason"]} == {"up", "down"}
    # The same parent by the other type is no loop, and no second parent.
    assert _gate(_Branch({"l1": ("b", "a", "BELONGS_TO")}), [("x", _p("a", "b", "CONTAINS"))]) == []


def _mirror(edge):
    a, b, t = edge
    return (b, a, "BELONGS_TO" if t == "CONTAINS" else "belongs_to" if t == "contains" else t)


def test_a_belongs_to_graph_is_judged_as_its_contains_mirror_on_random_graphs():
    """The same graph drawn child -> parent gets the same verdicts, in the same order."""
    rng = random.Random(20261207)
    types = ["CONTAINS", "contains", "FLOWS", "DERIVES"]
    for trial in range(400):
        nodes = [f"n{i}" for i in range(rng.randint(2, 9))]
        live = {f"l{i}": (rng.choice(nodes), rng.choice(nodes), rng.choice(types))
                for i in range(rng.randint(0, 12))}
        creates = []
        for i in range(rng.randint(1, 8)):
            eid = rng.choice(list(live)) if live and rng.random() < 0.3 else f"c{i}"   # re-point some
            if eid in {e for e, _v in creates}:
                continue
            creates.append((eid, (rng.choice(nodes), rng.choice(nodes), rng.choice(types))))
        deleted = {e for e in live if rng.random() < 0.2}
        drawn_down = _gate(_Branch(live), [(e, _p(*v)) for e, v in creates], deleted)
        drawn_up = _gate(_Branch({e: _mirror(v) for e, v in live.items()}),
                         [(e, _p(*_mirror(v))) for e, v in creates], deleted)
        assert drawn_up == drawn_down, (trial, live, creates, deleted)
        # And a parent -> child graph is judged as before BELONGS_TO was declared alongside.
        assert drawn_down == _gate(_Branch(live), [(e, _p(*v)) for e, v in creates], deleted,
                                   cset=["CONTAINS"]), (trial, live, creates, deleted)


def test_the_climb_reads_each_type_on_its_childs_side():
    svc = _Branch({"l1": ("t", "s", "BELONGS_TO"), "l2": ("d", "s", "CONTAINS"),
                   "k": ("k", "t", "BELONGS_TO"), "f": ("t", "x", "FLOWS_TO")})
    seen, edges = asyncio.run(svc._containment_parents_climb(
        None, "g", "b", {"t"}, containment_directions(CSET), None, skeleton=True))
    assert seen == {"t", "s", "d"} and set(edges) == {"l1", "l2"}


# ── moves ────────────────────────────────────────────────────────────────────

def _moves(svc, ops):
    return asyncio.run(svc._expand_moves(None, "g", "b", ops, CSET))


def _move(child, parent, etype, edge_id="new"):
    return {"op": "move", "entity_id": child,
            "payload": {"parentEntityId": parent, "edgeType": etype, "edgeId": edge_id}}


def _delete(eid):
    return {"op": "delete", "entity_kind": "edge", "entity_id": eid, "payload": None}


def _create(eid, src, tgt, etype):
    return {"op": "create", "entity_kind": "edge", "entity_id": eid, "payload": {
        "sourceEntityId": src, "targetEntityId": tgt, "edgeType": etype}}


def test_a_move_keeps_the_link_already_there_and_removes_the_childs_others():
    svc = _Branch({"l1": ("p", "c", "CONTAINS"), "l2": ("q", "c", "CONTAINS"),
                   "l3": ("c", "r", "BELONGS_TO"), "own": ("c", "k", "CONTAINS"),
                   "f": ("c", "x", "FLOWS_TO")})
    assert _moves(svc, [_move("c", "p", "CONTAINS")]) == [_delete("l2"), _delete("l3")]
    # Nothing else to remove: the move writes nothing.
    assert _moves(_Branch({"l1": ("p", "c", "CONTAINS")}), [_move("c", "p", "CONTAINS")]) == []


def test_a_move_draws_its_link_in_its_types_direction():
    # The same parent by the other type: the link is replaced by one of the move's type.
    svc = _Branch({"l1": ("p", "c", "CONTAINS")})
    assert _moves(svc, [_move("c", "p", "BELONGS_TO", "e1")]) == [
        _delete("l1"), _create("e1", "c", "p", "BELONGS_TO")]
    # A BELONGS_TO child: its link out of it goes, never the links into it (its own children).
    svc = _Branch({"l1": ("c", "p", "BELONGS_TO"), "k1": ("k", "c", "BELONGS_TO")})
    assert _moves(svc, [_move("c", "q", "BELONGS_TO", "e2")]) == [
        _delete("l1"), _create("e2", "c", "q", "BELONGS_TO")]
    # To the top level: every link of the child goes.
    assert _moves(svc, [{"op": "move", "entity_id": "c", "payload": {}}]) == [_delete("l1")]


def test_a_move_counts_the_batchs_own_earlier_edits():
    svc = _Branch({"l1": ("p", "c", "CONTAINS")})
    # A link the batch already deleted is not deleted twice.
    assert _moves(svc, [_delete("l1"), _move("c", "q", "CONTAINS", "e1")]) == [
        _delete("l1"), _create("e1", "q", "c", "CONTAINS")]
    # A link the batch already created where the move says is the one kept.
    first = _create("e0", "q", "c", "CONTAINS")
    assert _moves(svc, [first, _move("c", "q", "CONTAINS", "e1")]) == [first, _delete("l1")]


# ── deletes, the parent rule and can_contain ─────────────────────────────────

def test_a_delete_takes_a_belongs_to_containers_children_with_it():
    svc = _Branch({"l1": ("s", "d", "BELONGS_TO"), "l2": ("t1", "s", "BELONGS_TO"),
                   "l3": ("t2", "s", "BELONGS_TO"), "l4": ("t2", "s2", "BELONGS_TO"),
                   "f": ("t1", "x", "FLOWS_TO")})
    got = asyncio.run(svc._cascade_subtree(None, "g", "b", {"d"}, containment_directions(CSET),
                                           None, cap=100))
    assert got == {"d", "s", "t1"}        # t2 also sits in s2: it stays


RULES = OntologyRules(
    entity_types={"Domain": EntityRule(), "Schema": EntityRule(can_contain=frozenset({"Table"})),
                  "Table": EntityRule(can_contain=frozenset({"Column"}))},
    edge_types={"BELONGS_TO": EdgeRule(is_containment=True, child_is_source=True),
                "CONTAINS": EdgeRule(is_containment=True)},
    containment_edge_types=frozenset({"BELONGS_TO", "CONTAINS"}),
    root_entity_types=frozenset({"Domain"}))


def test_a_child_left_without_its_belongs_to_parent_is_named():
    svc = _Branch({"l1": ("t1", "s", "BELONGS_TO"), "l2": ("t2", "s", "BELONGS_TO"),
                   "l3": ("t2", "s2", "BELONGS_TO")},
                  nodes={"t1": "Table", "t2": "Table", "s": "Schema", "s2": "Schema"})
    prior = {"l1": _p("t1", "s", "BELONGS_TO"), "l2": _p("t2", "s", "BELONGS_TO")}
    got = asyncio.run(svc._parentless_violations(
        None, "g", "b", {"l1": None, "l2": None}, prior, {"l1": "edge", "l2": "edge"}, RULES))
    assert [(v["entity_id"], v["rule"]) for v in got] == [("t1", "parent_required")]


def test_can_contain_judges_the_parent_by_direction():
    ents = [("e1", "edge", _p("t", "s", "BELONGS_TO"), "create"),   # s holds t: allowed
            ("e2", "edge", _p("s", "t", "BELONGS_TO"), "create"),   # t would hold s
            ("e3", "edge", _p("s", "t", "CONTAINS"), "create")]     # s holds t: allowed
    got = validate_entities_rich(ents, {"t": "Table", "s": "Schema"}, RULES)
    assert [(v["entity_id"], v["rule"]) for v in got] == [("e2", "containment_not_allowed")]
    assert "'Table' to contain 'Schema'" in got[0]["reason"]
