"""Merging the duplicates a mapped node identity left behind — the decisions.

``backend/app/services/identity_duplicates.py`` folds each copy a write made
beside an original (held by the mapped identity alone) into that original.
Against a real engine: ``integration/test_identity_duplicates_live.py``. Here,
with a fake graph, what it decides and in what order — above all that a copy is
never deleted unless its original was found under the shared ``urn`` first.
"""
from types import SimpleNamespace

from backend.app.services.identity_duplicates import (
    DuplicateGroup,
    find_identity_duplicates,
    merge_identity_duplicates,
)
from backend.tests.test_falkordb_trace_structural import _run


def _result(rows):
    return SimpleNamespace(result_set=rows)


class _Graph:
    """Answers by statement ``op``; records every statement in order."""

    def __init__(self, ident="id", answers=None):
        self.ident = ident
        self.answers = answers or {}
        self.log = []
        self.stamped = []
        self.cleared = False

    def _identity_property(self):
        return self.ident

    async def _ro_query(self, cypher, params=None, timeout=None, op=None):
        self.log.append((op, cypher, params))
        answer = self.answers.get(op, [])
        return _result(answer(cypher, params) if callable(answer) else answer)

    async def _query(self, cypher, params=None, op=None):
        self.log.append((op, cypher, params))
        answer = self.answers.get(op, [[len((params or {}).get("rows") or [])]])
        return _result(answer(cypher, params) if callable(answer) else answer)

    async def stamp_identity_for(self, urns, *, source_writable=False):
        self.log.append(("stamp", None, {"urns": list(urns), "writable": source_writable}))
        self.stamped.extend(urns)
        return len(urns)

    async def clear_content_caches(self):
        self.cleared = True

    def ops(self):
        return [op for op, _, _ in self.log]


def test_a_source_keyed_by_urn_is_never_scanned():
    g = _Graph(ident="urn")
    assert _run(find_identity_duplicates(g)) == []
    assert g.log == []


def test_both_shapes_are_looked_for_in_every_label_but_the_platforms_own():
    def found(cypher, params):
        if params["lo"] != 0 or "`Dataset`" not in cypher:
            return []
        return [["ds1", 10, 1]] if "o.urn IS NULL" in cypher else [["ds2", 11, 2]]

    g = _Graph(answers={"dupes.labels": [["Dataset"], ["_AggMeta"]], "dupes.max_id": [[5]],
                        "dupes.find": found})
    groups = _run(find_identity_duplicates(g))
    finds = [c for op, c, _ in g.log if op == "dupes.find"]
    assert len(finds) == 2 and all("`_AggMeta`" not in c for c in finds)
    assert "d.urnSource IS NULL AND (d.`id` IS NULL OR d.`id` = d.urn)" in finds[0]
    assert "MATCH (o:`Dataset`) WHERE o.`id` = d.urn AND o.urn IS NULL" in finds[0]
    assert "o.urnSource = $ident AND ID(o) <> ID(d)" in finds[1]
    assert [(x.identity, x.originals, x.copies, x.stamped) for x in groups] == [
        ("ds1", [1], [10], False), ("ds2", [2], [11], True)]


def test_an_identity_held_by_two_originals_is_left_alone():
    g = _Graph(answers={"dupes.labels": [["Dataset"]], "dupes.max_id": [[5]],
                        "dupes.find": lambda c, p: [["ds3", 10, 1], ["ds3", 10, 2]]
                        if "o.urn IS NULL" in c else []})
    [group] = _run(find_identity_duplicates(g))
    assert group.originals == [1, 2] and group.reason
    summary = _run(merge_identity_duplicates(_Graph(), [group]))
    assert (summary["groups"], summary["skipped"]) == (0, 1)


def _group(identity="ds1", original=1, copies=(10,), stamped=False):
    return DuplicateGroup("Dataset", identity, originals=[original], copies=list(copies), stamped=stamped)


def test_the_original_is_stamped_then_given_the_copys_edges_then_the_copy_goes():
    g = _Graph(answers={"dupes.originals": [[1]],
                        "dupes.properties": lambda c, p: [] if "RETURN" in c else [[1]],
                        "dupes.edges": lambda c, p: [[10, 50, "FLOWS_TO", False]] if "(l)-[r]->(o)" in c else []})
    summary = _run(merge_identity_duplicates(g, [_group()]))
    ops = g.ops()
    assert ops.index("stamp") < ops.index("dupes.originals") < ops.index("dupes.move") < ops.index("dupes.delete")
    assert g.stamped == ["ds1"]
    [move] = [c for op, c, _ in g.log if op == "dupes.move"]
    assert "MERGE (w)-[n:`FLOWS_TO` {id: r.id}]->(o)" in move
    assert (summary["groups"], summary["deleted"]) == (1, 1) and g.cleared


def test_a_copy_whose_original_was_not_found_is_never_deleted():
    g = _Graph(answers={"dupes.originals": []})          # the stamp did not take
    summary = _run(merge_identity_duplicates(g, [_group()]))
    assert "dupes.delete" not in g.ops() and "dupes.move" not in g.ops()
    assert (summary["groups"], summary["skipped"]) == (0, 1)


def test_an_original_already_stamped_is_not_stamped_again():
    g = _Graph(answers={"dupes.originals": [[1]]})
    _run(merge_identity_duplicates(g, [_group(stamped=True)]))
    assert "stamp" not in g.ops()


def test_the_original_keeps_its_values_and_takes_only_what_it_lacks_but_the_fingerprint():
    def props(cypher, params):
        if "RETURN" in cypher:
            return [[1, {"urn": "ds1", "name": "copy", "owner": "a", "gvHash": 9, "entityId": "ds1"},
                     ["urn", "id", "name"]]]
        return [[1]]

    g = _Graph(answers={"dupes.originals": [[1]], "dupes.properties": props})
    _run(merge_identity_duplicates(g, [_group()]))
    [write] = [p for op, c, p in g.log if op == "dupes.properties" and "SET o += row.props" in c]
    assert write["rows"] == [{"urn": "ds1", "wid": 1, "props": {"owner": "a", "entityId": "ds1"}}]


def test_an_edge_between_the_copies_is_dropped_and_a_self_loop_kept():
    def edges(cypher, params):
        return [[10, 1, "FLOWS_TO", False], [10, 10, "FLOWS_TO", False]] if "(l)-[r]->(o)" in cypher else []

    g = _Graph(answers={"dupes.originals": [[1]], "dupes.edges": edges})
    _run(merge_identity_duplicates(g, [_group()]))
    moves = [c for op, c, _ in g.log if op == "dupes.move"]
    assert len(moves) == 1 and "MATCH (l)-[r:`FLOWS_TO`]->(l)" in moves[0]
