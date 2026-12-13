"""How an import matches edge rows (``resolve_rows``, pure; and the window's ``_quarantine``).

* A containment row places its child: in its parent, by its type, and nowhere else. A child that
  sits elsewhere too is moved (a ``move`` op, as "Move to" makes one); one an earlier row of the
  file put in another place refuses the row (``placed_already``), naming that row.
* Any other edge row matches one edge per (source, target, TYPE): of the copies the graph holds,
  the lowest id, whatever order they are read in.
* By ``prop.<name>``, an end's ``source_entity_id`` that names no node is read as the property's
  value — unless it is a node row of the file that was refused.
* A move the write gate refuses is that row's alone: the window's other rows are applied. Refused
  only for what a later row may change — its child's other parent, a loop on the way — a new
  link's row is held back for its retry instead; refused for anything else, it is refused.
* The summary counts what the rows that applied did to the structure: the moves, the links they
  removed, the copies of a matched edge no row names, the rows held back and those that then landed.
"""
from backend.app.services.versioning.import_export.import_worker import _quarantine, tally_structure
from backend.app.services.versioning.import_export.resolve import resolve_rows

ONTOLOGY = {"node_types": ["Schema", "Table"], "edge_types": ["CONTAINS", "BELONGS_TO", "FLOWS_TO"],
            "containment": ["CONTAINS", "BELONGS_TO"]}
NODES = {"s1", "s2", "t1", "t2", "t3"}


def _edge(i, src, etype, tgt, **kw):
    return {"_row_index": i, "kind": "edge", "op": kw.pop("op", "upsert"), "entity_id": "",
            "edgeType": etype, "source_entity_id": src, "target_entity_id": tgt, **kw}


def _held(src, etype, tgt):
    return {"edgeType": etype, "sourceEntityId": src, "targetEntityId": tgt}


def _derived(src, tgt, etype):
    return f"e:{src}>{tgt}:{etype.upper()}"


def _resolve(rows, *, edges=(), links=None, earlier=None, identifier="entity_id", **indexes):
    """``edges``: the live edges, ``(id, source, TYPE, target)``."""
    idx = {"urn_to_eid": {}, "qname_to_eid": {}, "node_eids": set(NODES), "edge_eids": set(),
           "edge_to_eid": {}, "current": {}, "links": links or {}, "earlier": earlier or {}}
    for eid, src, etype, tgt in edges:
        idx["edge_to_eid"].setdefault((src, tgt, etype), []).append(eid)
        idx["current"][eid] = _held(src, etype, tgt)
    idx.update(indexes)
    ops, res = resolve_rows(rows, idx, mint_id=lambda: "never", ontology=ONTOLOGY,
                            derive_edge=_derived, identifier=identifier)
    return ops, {r["_row_index"]: r for r in res}


def _move(child, parent, etype, edge_id):
    return {"op": "move", "entity_kind": "node", "entity_id": child,
            "payload": {"parentEntityId": parent, "edgeType": etype, "edgeId": edge_id}}


# ── containment: a row places its child ──────────────────────────────────────

def test_a_child_in_another_place_is_moved_where_the_row_puts_it():
    ops, res = _resolve([_edge(0, "s2", "CONTAINS", "t2")], edges=[("c4", "s1", "CONTAINS", "t2")],
                        links={"t2": {"c4": ("s1", "CONTAINS")}})
    new = _derived("s2", "t2", "CONTAINS")
    assert ops == [_move("t2", "s2", "CONTAINS", new)]
    assert (res[0]["resolved_op"], res[0]["status"], res[0]["matched_entity_id"]) == (
        "move", "updated", new)


def test_a_move_carries_the_rows_properties_to_the_link_it_makes():
    ops, _res = _resolve([_edge(0, "s2", "CONTAINS", "t2", properties={"since": "2024"})],
                         links={"t2": {"c4": ("s1", "CONTAINS")}})
    assert (ops[0]["op"], ops[0]["payload"]["properties"]) == ("move", {"since": "2024"})


def test_a_child_where_the_row_puts_it_keeps_that_link_and_loses_its_others():
    edges = [("c5", "s2", "CONTAINS", "t3"), ("c6", "s1", "CONTAINS", "t3")]
    links = {"t3": {"c5": ("s2", "CONTAINS"), "c6": ("s1", "CONTAINS")}}
    ops, res = _resolve([_edge(0, "s2", "CONTAINS", "t3")], edges=edges, links=links)
    assert ops == [_move("t3", "s2", "CONTAINS", "c5")]
    assert (res[0]["resolved_op"], res[0]["matched_entity_id"]) == ("move", "c5")
    # Its one link already: nothing to write.
    ops, res = _resolve([_edge(0, "s2", "CONTAINS", "t3")], edges=edges[:1],
                        links={"t3": {"c5": ("s2", "CONTAINS")}})
    assert ops == [] and (res[0]["resolved_op"], res[0]["matched_entity_id"]) == ("unchanged", "c5")


def test_the_same_parent_by_another_type_moves_the_child_to_that_type():
    ops, res = _resolve([_edge(0, "t2", "BELONGS_TO", "s1")], edges=[("c4", "s1", "CONTAINS", "t2")],
                        links={"t2": {"c4": ("s1", "CONTAINS")}})
    new = _derived("t2", "s1", "BELONGS_TO")
    assert ops == [_move("t2", "s1", "BELONGS_TO", new)] and res[0]["resolved_op"] == "move"


def test_a_child_in_no_place_gets_a_new_link():
    ops, res = _resolve([_edge(0, "t3", "BELONGS_TO", "s1")])
    new = _derived("t3", "s1", "BELONGS_TO")
    assert ops == [{"op": "create", "entity_kind": "edge", "entity_id": new,
                    "payload": _held("t3", "BELONGS_TO", "s1")}]
    assert res[0]["resolved_op"] == "create"


def test_a_child_placed_twice_by_the_file_refuses_the_later_row_naming_the_earlier():
    edges, links = [("c4", "s1", "CONTAINS", "t2")], {"t2": {"c4": ("s1", "CONTAINS")}}
    # In one window: the same row twice is one placement; another place refuses the later row.
    ops, res = _resolve([_edge(0, "s1", "CONTAINS", "t2"), _edge(1, "s1", "CONTAINS", "t2"),
                         _edge(2, "t2", "BELONGS_TO", "s2")], edges=edges, links=links)
    assert ops == [] and [res[i]["resolved_op"] for i in (0, 1)] == ["unchanged", "unchanged"]
    assert (res[2]["resolved_op"], res[2]["code"]) == ("invalid", "placed_already")
    assert res[2]["reasons"][0].startswith("row 1 of this file already places entity_id t2, in s1 by "
                                           "CONTAINS"), res[2]
    # Across windows: an earlier window's row matched the link the child holds.
    ops, res = _resolve([_edge(20, "s2", "CONTAINS", "t2")], edges=edges, links=links,
                        earlier={"c4": 9})
    assert ops == [] and res[20]["code"] == "placed_already"
    assert res[20]["reasons"][0].startswith("row 10 of this file"), res[20]


def test_a_row_after_one_deleting_the_childs_link_gives_it_a_new_one():
    ops, res = _resolve([_edge(0, "s1", "CONTAINS", "t2", op="delete"), _edge(1, "s2", "CONTAINS", "t2")],
                        edges=[("c4", "s1", "CONTAINS", "t2")], links={"t2": {"c4": ("s1", "CONTAINS")}})
    assert [(o["op"], o["entity_id"]) for o in ops] == [
        ("delete", "c4"), ("create", _derived("s2", "t2", "CONTAINS"))]
    assert [res[i]["resolved_op"] for i in (0, 1)] == ["delete", "create"]


# ── lineage: one edge per triple ─────────────────────────────────────────────

def test_parallel_copies_match_the_lowest_id_whatever_order_they_come_in():
    copies = [("l1b", "t1", "FLOWS_TO", "t2"), ("l1", "t1", "FLOWS_TO", "t2"),
              ("l1c", "t1", "flows_to", "t2")]
    for order in (copies, copies[::-1]):
        ops, res = _resolve([_edge(0, "t1", "FLOWS_TO", "t2")], edges=order)
        assert ops == [] and (res[0]["resolved_op"], res[0]["matched_entity_id"]) == ("unchanged", "l1")


# ── ends by the identifier's value ───────────────────────────────────────────

def test_by_a_property_an_end_is_found_by_its_value_given_as_its_entity_id():
    by_value = {"S2": "s2", "T2": "t2", "T3": "t3"}
    ops, res = _resolve([_edge(0, "S2", "CONTAINS", "T2"), _edge(1, "s1", "CONTAINS", "T3")],
                        identifier="prop.ext", urn_to_eid=by_value,
                        refused_names={"T3": ("line 4", "duplicate_value")})
    assert (res[0]["resolved_op"], ops[0]["payload"]["sourceEntityId"],
            ops[0]["payload"]["targetEntityId"]) == ("create", "s2", "t2")
    # A value whose own node row was refused stays that row's: the edge says so.
    assert (res[1]["resolved_op"], res[1]["code"]) == ("invalid", "end_refused"), res[1]
    assert "line 4" in res[1]["reasons"][0]


# ── a move the write gate refuses ────────────────────────────────────────────

def test_a_refused_move_is_its_rows_alone_and_the_child_stays():
    ops = [_move("t2", "s2", "CONTAINS", "e1"),
           {"op": "create", "entity_kind": "edge", "entity_id": "e2", "payload": _held("s1", "CONTAINS", "t3")}]
    resolutions = [{"_row_index": 0, "resolved_op": "move", "status": "updated", "matched_entity_id": "e1"},
                   {"_row_index": 1, "resolved_op": "create", "status": "new", "matched_entity_id": "e2"}]
    rest = _quarantine(ops, resolutions, [{"entity_id": "e1", "reason": "This move would create a "
                                                                        "containment loop."}])
    assert rest == ops[1:]
    assert (resolutions[0]["resolved_op"], resolutions[0]["code"], resolutions[0]["matched_entity_id"]) == (
        "invalid", "write_refused", None)
    assert resolutions[1]["resolved_op"] == "create"
    # A refusal naming nothing the window writes is not the rows': the window fails as before.
    assert _quarantine(ops, resolutions, [{"entity_id": "t2", "reason": "?"}]) is None


def test_a_new_link_refused_for_a_loop_or_a_second_parent_is_held_back_and_anything_else_refused():
    ops = [_move("t2", "s2", "CONTAINS", "e1"),
           {"op": "create", "entity_kind": "edge", "entity_id": "e2", "payload": _held("s1", "CONTAINS", "t3")},
           {"op": "create", "entity_kind": "edge", "entity_id": "e3", "payload": _held("s1", "FLOWS_TO", "t3")},
           {"op": "create", "entity_kind": "edge", "entity_id": "e4", "payload": _held("t1", "CONTAINS", "t1")},
           {"op": "update", "entity_kind": "edge", "entity_id": "e5", "payload": {"properties": {"a": 1}}}]
    resolutions = [{"_row_index": i, "resolved_op": op["op"], "status": "?", "matched_entity_id": eid,
                    "reasons": [], "code": None, "mentions": ["s"]}
                   for i, (op, eid) in enumerate(zip(ops, ["e1", "e2", "e3", "e4", "e5"]))]
    violations = [{"entity_id": "e1", "rule": "containment_loop", "reason": "a loop"},
                  {"entity_id": "e2", "rule": "second_parent", "reason": "a second parent"},
                  {"entity_id": "e3", "reason": "already connected"},                  # no rule
                  {"entity_id": "e4", "rule": "containment_loop", "reason": "a loop"},
                  {"entity_id": "e4", "reason": "can't contain itself"},
                  {"entity_id": "e5", "rule": "containment_loop", "reason": "a loop"}]  # not a new link
    assert _quarantine(ops, [dict(r) for r in resolutions], violations) == [], "no hold: all refused"
    assert _quarantine(ops, resolutions, violations, hold=True) == []
    assert [(r["status"], r["resolved_op"], r["matched_entity_id"], r["code"], r["reasons"])
            for r in resolutions] == [
        ("held", None, None, None, ["a loop"]),
        ("held", None, None, None, ["a second parent"]),
        ("invalid", "invalid", None, "write_refused", ["already connected"]),
        ("invalid", "invalid", None, "write_refused", ["a loop", "can't contain itself"]),
        ("invalid", "invalid", "e5", "write_refused", ["a loop"])]
    assert all(r["mentions"] == ["s"] for r in resolutions), "a held row still names its ends"


# ── what the summary counts ──────────────────────────────────────────────────

def _counted(resolutions, **kw):
    summary = {}
    tally_structure(summary, resolutions, **kw)
    return summary


def test_the_summary_counts_the_moves_the_links_they_remove_and_the_copies_no_row_names():
    # t2 sits in s1 and moves to s2 (c4 goes); t3 sits in s2 and s1 (c6 goes); t1 -> t2 has three
    # copies, which two rows name (the second names the edge again: counted once).
    edges = [("c4", "s1", "CONTAINS", "t2"), ("c5", "s2", "CONTAINS", "t3"), ("c6", "s1", "CONTAINS", "t3"),
             ("l1", "t1", "FLOWS_TO", "t2"), ("l1b", "t1", "FLOWS_TO", "t2"), ("l1c", "t1", "flows_to", "t2")]
    links = {"t2": {"c4": ("s1", "CONTAINS")}, "t3": {"c5": ("s2", "CONTAINS"), "c6": ("s1", "CONTAINS")}}
    _ops, res = _resolve([_edge(0, "s2", "CONTAINS", "t2"), _edge(1, "s2", "CONTAINS", "t3"),
                          _edge(2, "t1", "FLOWS_TO", "t2"), _edge(3, "t1", "FLOWS_TO", "t2")],
                         edges=edges, links=links)
    assert _counted(res.values()) == {"moved": 2, "linksRemoved": 2, "parallelCopies": 2}


def test_a_containment_links_copy_is_a_link_its_move_removes_not_a_parallel_copy():
    edges = [("c4", "s1", "CONTAINS", "t2"), ("c4b", "s1", "CONTAINS", "t2")]
    _ops, res = _resolve([_edge(0, "s1", "CONTAINS", "t2")], edges=edges,
                         links={"t2": {"c4": ("s1", "CONTAINS"), "c4b": ("s1", "CONTAINS")}})
    assert (res[0]["resolved_op"], res[0]["matched_entity_id"]) == ("move", "c4")
    assert _counted(res.values()) == {"moved": 1, "linksRemoved": 1}


def test_a_row_naming_its_edge_by_its_own_id_leaves_the_copies_to_their_own_rows():
    edges = [("l1", "t1", "FLOWS_TO", "t2"), ("l1b", "t1", "FLOWS_TO", "t2")]
    _ops, res = _resolve([_edge(0, "t1", "FLOWS_TO", "t2", entity_id="l1")], edges=edges,
                         edge_eids={"l1", "l1b"})
    assert res[0]["matched_entity_id"] == "l1" and _counted(res.values()) == {}


def test_a_row_held_back_counts_as_held_and_one_refused_counts_nothing():
    held = {"_row_index": 0, "resolved_op": None, "status": "held", "unlinked": 1}
    refused = {"_row_index": 1, "resolved_op": "invalid", "status": "invalid", "copies": 1}
    moved = {"_row_index": 2, "resolved_op": "move", "status": "updated", "unlinked": 1}
    assert _counted([held, refused, moved]) == {"heldBack": 1, "moved": 1, "linksRemoved": 1}
    # Retried, a row that applies has landed; one refused again has not.
    created = {"_row_index": 0, "resolved_op": "create", "status": "new"}
    assert _counted([created, refused], retry=True) == {"landedOnRetry": 1}


# ── ensure: a view package's links above its entities ───────────────────────

def test_an_ensure_link_leaves_a_child_placed_elsewhere_where_it_is():
    """A container a view package carries sits, in the target, where the target put it: its
    ``ensure`` row moves nothing, and names the child and both parents so a replace keeps them."""
    ops, res = _resolve([_edge(0, "s2", "CONTAINS", "t2", op="ensure")],
                        edges=[("c4", "s1", "CONTAINS", "t2")], links={"t2": {"c4": ("s1", "CONTAINS")}})
    assert ops == [] and (res[0]["resolved_op"], res[0]["matched_entity_id"]) == ("unchanged", None)
    assert set(res[0]["mentions"]) >= {"s2", "t2"}


def test_an_ensure_link_the_target_holds_is_unchanged_whatever_its_row_says():
    ops, res = _resolve([_edge(0, "s1", "CONTAINS", "t2", op="ensure", properties={"since": "2024"})],
                        edges=[("c4", "s1", "CONTAINS", "t2")], links={"t2": {"c4": ("s1", "CONTAINS")}})
    assert ops == [] and (res[0]["resolved_op"], res[0]["matched_entity_id"]) == ("unchanged", "c4")


def test_an_ensure_link_to_a_child_in_no_place_is_made():
    ops, res = _resolve([_edge(0, "t3", "BELONGS_TO", "s1", op="ensure")])
    new = _derived("t3", "s1", "BELONGS_TO")
    assert ops == [{"op": "create", "entity_kind": "edge", "entity_id": new,
                    "payload": _held("t3", "BELONGS_TO", "s1")}]
    assert res[0]["resolved_op"] == "create"


def test_an_ensure_link_after_a_row_that_placed_its_child_elsewhere_is_unchanged_not_refused():
    ops, res = _resolve([_edge(0, "s1", "CONTAINS", "t3"), _edge(1, "s2", "CONTAINS", "t3", op="ensure")])
    assert [o["op"] for o in ops] == ["create"]
    assert (res[0]["resolved_op"], res[1]["resolved_op"]) == ("create", "unchanged")
