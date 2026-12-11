"""Pure unit tests for the branch-scoped-layout 3-way promote merge
(``backend.app.services.versioning.layout_promote``). No DB / ORM.

The module merges a Context View's canonical ``referenceLayout`` on branch
merge/publish: given the fork-point base (F), the current published base (P,
possibly moved since the fork) and the draft's effective layout (D = F + draft
edits), it produces P' — the layout to write back to the published base.

Per key (assignment urn, or layer id): draft-untouched (D == F) takes P
(preserving published's own since-fork change); draft-changed (D != F) takes D
(draft wins conflicts), a layer's position aside. Column order follows the
draft's display order (``order``) when the draft reordered, else published's;
a column one side added lands after its neighbour; ``order`` is renumbered
0..n-1. A final
referential-integrity pass drops assignments pointing at a deleted layer.
"""
import copy

import pytest

from backend.app.services.versioning.layout_promote import (
    merge_layout_3way,
    merge_scope_3way,
    merge_display_rules_3way,
    merge_default_sort_3way,
)


def _layout(layers=None, assignments=None):
    return {"layers": list(layers or []), "assignments": dict(assignments or {})}


def _layer(lid, name="L", order=0, **extra):
    return {"id": lid, "name": name, "order": order, **extra}


def _assign(layer_id, **extra):
    return {"layerId": layer_id, "inheritsChildren": True, **extra}


def _ids(layout):
    return [l["id"] for l in layout["layers"]]


def _orders(layout):
    return [l["order"] for l in layout["layers"]]


class TestDraftCreates:
    def test_draft_creates_layer_and_assignment_present_in_result(self):
        # (1) draft adds a new layer + an assignment onto it.
        f = _layout(layers=[_layer("l1", "Systems", 0)])
        p = _layout(layers=[_layer("l1", "Systems", 0)])
        d = _layout(
            layers=[_layer("l1", "Systems", 0), _layer("l2", "Data", 1)],
            assignments={"urn:b": _assign("l2")},
        )
        result = merge_layout_3way(f, p, d)
        assert _ids(result) == ["l1", "l2"]
        assert result["assignments"]["urn:b"]["layerId"] == "l2"


class TestDraftRenames:
    def test_draft_rename_layer_applied(self):
        # (2) same layer id, name changed on the draft only.
        f = _layout(layers=[_layer("l1", "Old", 0)])
        p = _layout(layers=[_layer("l1", "Old", 0)])
        d = _layout(layers=[_layer("l1", "New", 0)])
        result = merge_layout_3way(f, p, d)
        assert result["layers"][0]["name"] == "New"


class TestDraftDeletesLayer:
    def test_draft_delete_layer_gone_and_its_assignment_pruned(self):
        # (3) draft removes l1 (and its assignment) -> both gone from result.
        f = _layout(
            layers=[_layer("l1", "A", 0), _layer("l2", "B", 1)],
            assignments={"urn:a": _assign("l1"), "urn:b": _assign("l2")},
        )
        p = copy.deepcopy(f)
        d = _layout(layers=[_layer("l2", "B", 0)], assignments={"urn:b": _assign("l2")})
        result = merge_layout_3way(f, p, d)
        assert _ids(result) == ["l2"]
        assert "urn:a" not in result["assignments"]
        assert "urn:b" in result["assignments"]


class TestDraftDeletesAssignment:
    def test_draft_delete_assignment_gone_layer_kept(self):
        # (4) draft removes an assignment; its layer is untouched.
        f = _layout(layers=[_layer("l1", "A", 0)], assignments={"urn:a": _assign("l1")})
        p = copy.deepcopy(f)
        d = _layout(layers=[_layer("l1", "A", 0)], assignments={})
        result = merge_layout_3way(f, p, d)
        assert "urn:a" not in result["assignments"]
        assert _ids(result) == ["l1"]


class TestDraftReorders:
    def test_draft_reorder_result_follows_draft_order_renumbered(self):
        # (5) draft reorders layers; result follows draft array order and the
        # `order` fields are renumbered 0..n-1 (draft's stale 99s discarded).
        f = _layout(
            layers=[_layer("l1", "A", 0), _layer("l2", "B", 1), _layer("l3", "C", 2)]
        )
        p = copy.deepcopy(f)
        d = _layout(
            layers=[_layer("l3", "C", 99), _layer("l1", "A", 99), _layer("l2", "B", 99)]
        )
        result = merge_layout_3way(f, p, d)
        assert _ids(result) == ["l3", "l1", "l2"]
        assert _orders(result) == [0, 1, 2]

    def test_draft_order_field_wins_over_its_array_position(self):
        # A draft saved its reorder as `order` with the array left in the old
        # order (the canvas draws by `order`): the merge follows `order`.
        f = _layout(layers=[_layer("l1", "A", 0), _layer("l2", "B", 1), _layer("l3", "C", 2)])
        p = copy.deepcopy(f)
        d = _layout(layers=[_layer("l1", "A", 1), _layer("l2", "B", 2), _layer("l3", "C", 0)])
        result = merge_layout_3way(f, p, d)
        assert _ids(result) == ["l3", "l1", "l2"]
        assert _orders(result) == [0, 1, 2]

    def test_published_reorder_survives_a_draft_that_did_not_reorder(self):
        f = _layout(layers=[_layer("l1", "A", 0), _layer("l2", "B", 1), _layer("l3", "C", 2)])
        p = _layout(layers=[_layer("l3", "C", 0), _layer("l1", "A", 1), _layer("l2", "B", 2)])
        d = _layout(layers=[_layer("l1", "A2", 0), _layer("l2", "B", 1), _layer("l3", "C", 2)])
        result = merge_layout_3way(f, p, d)
        assert _ids(result) == ["l3", "l1", "l2"]
        assert result["layers"][1]["name"] == "A2"

    def test_a_draft_move_keeps_a_published_rename(self):
        # The draft only moved l1; published renamed it: both hold.
        f = _layout(layers=[_layer("l1", "A", 0), _layer("l2", "B", 1)])
        p = _layout(layers=[_layer("l1", "Renamed", 0), _layer("l2", "B", 1)])
        d = _layout(layers=[_layer("l2", "B", 0), _layer("l1", "A", 1)])
        result = merge_layout_3way(f, p, d)
        assert _ids(result) == ["l2", "l1"]
        assert result["layers"][1]["name"] == "Renamed"

    def test_a_draft_insert_keeps_a_published_rename_of_a_later_layer(self):
        # Inserting at the front renumbers l1/l2 on the draft; that is not an
        # edit of them, so published's rename of l2 survives.
        f = _layout(layers=[_layer("l1", "A", 0), _layer("l2", "B", 1)])
        p = _layout(layers=[_layer("l1", "A", 0), _layer("l2", "Renamed", 1)])
        d = _layout(layers=[_layer("new", "N", 0), _layer("l1", "A", 1), _layer("l2", "B", 2)])
        result = merge_layout_3way(f, p, d)
        assert _ids(result) == ["new", "l1", "l2"]
        assert result["layers"][2]["name"] == "Renamed"

    def test_a_published_insert_lands_where_it_was_added(self):
        f = _layout(layers=[_layer("l1", "A", 0), _layer("l2", "B", 1)])
        p = _layout(layers=[_layer("l1", "A", 0), _layer("pub", "P", 1), _layer("l2", "B", 2)])
        d = copy.deepcopy(f)
        assert _ids(merge_layout_3way(f, p, d)) == ["l1", "pub", "l2"]

    def test_sequence_is_renumbered_with_order(self):
        f = _layout(layers=[_layer("l1", "A", 0, sequence=0), _layer("l2", "B", 1, sequence=1)])
        p = copy.deepcopy(f)
        d = _layout(layers=[_layer("l1", "A", 1, sequence=0), _layer("l2", "B", 0, sequence=1)])
        result = merge_layout_3way(f, p, d)
        assert [(l["id"], l["order"], l["sequence"]) for l in result["layers"]] == [
            ("l2", 0, 0), ("l1", 1, 1)]


class TestConflictDraftWins:
    def test_conflict_both_changed_draft_wins_for_layer_and_assignment(self):
        # (6) published and draft both changed the same layer name and the same
        # assignment layerId, differently -> draft wins on both.
        f = _layout(
            layers=[_layer("l1", "Base", 0), _layer("l2", "Other", 1)],
            assignments={"urn:a": _assign("l1", note="base")},
        )
        p = _layout(
            layers=[_layer("l1", "PubName", 0), _layer("l2", "Other", 1)],
            assignments={"urn:a": _assign("l2", note="pub")},
        )
        d = _layout(
            layers=[_layer("l1", "DraftName", 0), _layer("l2", "Other", 1)],
            assignments={"urn:a": _assign("l1", note="draft")},
        )
        result = merge_layout_3way(f, p, d)
        assert result["layers"][0]["name"] == "DraftName"
        assert result["assignments"]["urn:a"]["note"] == "draft"
        assert result["assignments"]["urn:a"]["layerId"] == "l1"


class TestPublishedOnlyPreserved:
    def test_published_only_new_layer_preserved_and_appended(self):
        # (7) published added a layer since the fork; draft never touched it ->
        # preserved, appended after the draft's layers.
        f = _layout(layers=[_layer("l1", "A", 0)])
        d = _layout(layers=[_layer("l1", "A", 0)])
        p = _layout(layers=[_layer("l1", "A", 0), _layer("lpub", "Pub", 1)])
        result = merge_layout_3way(f, p, d)
        assert _ids(result) == ["l1", "lpub"]
        assert _orders(result) == [0, 1]

    def test_published_only_new_assignment_preserved(self):
        # (8) published added an assignment since the fork; draft untouched.
        f = _layout(layers=[_layer("l1", "A", 0)], assignments={})
        d = _layout(layers=[_layer("l1", "A", 0)], assignments={})
        p = _layout(layers=[_layer("l1", "A", 0)], assignments={"urn:p": _assign("l1")})
        result = merge_layout_3way(f, p, d)
        assert "urn:p" in result["assignments"]
        assert result["assignments"]["urn:p"]["layerId"] == "l1"


class TestReferentialIntegrity:
    def test_assignment_to_draft_deleted_layer_is_pruned(self):
        # (9) draft deleted layer l1 but the assignment onto it was untouched
        # (survives the value-merge from F==P==D) -> the referential-integrity
        # pass drops the now-orphaned assignment. Self-heal, never raises.
        f = _layout(layers=[_layer("l1", "A", 0)], assignments={"urn:a": _assign("l1")})
        p = copy.deepcopy(f)
        d = _layout(layers=[], assignments={"urn:a": _assign("l1")})
        result = merge_layout_3way(f, p, d)
        assert result["layers"] == []
        assert "urn:a" not in result["assignments"]

    def test_column_mapped_to_an_unsaved_entity_is_published_mapped_to_nothing(self):
        # A draft column mapped to an entity created in the draft keeps its temp
        # ``urn:staged:`` anchor only until the save re-points it. One that slips
        # through (its create discarded before the save) names an entity no graph
        # has: the published column keeps everything else and maps to nothing.
        f = _layout(layers=[_layer("l1", "A", 0)])
        p = copy.deepcopy(f)
        d = _layout(layers=[
            _layer("l1", "A", 0, anchorUrn="urn:staged:domain:new-1", nameFromAnchor=True, color="#10b981"),
            _layer("l2", "Sales", 1, anchorUrn="urn:li:domain:sales"),
        ])
        d_before = copy.deepcopy(d)
        result = merge_layout_3way(f, p, d)
        by_id = {l["id"]: l for l in result["layers"]}
        assert "anchorUrn" not in by_id["l1"]
        assert by_id["l1"]["nameFromAnchor"] is True and by_id["l1"]["color"] == "#10b981"
        assert by_id["l2"]["anchorUrn"] == "urn:li:domain:sales"
        assert d == d_before  # inputs are never mutated

    def test_published_side_staged_anchor_is_stripped_too(self):
        f = _layout(layers=[_layer("l1", "A", 0)])
        p = _layout(layers=[_layer("l1", "A", 0, anchorUrn="urn:staged:x:1")])
        d = copy.deepcopy(f)
        result = merge_layout_3way(f, p, d)
        assert "anchorUrn" not in result["layers"][0]


class TestScopeMerge:
    def test_scope_draft_changed_draft_wins(self):
        # (10a) draft flipped entityScope -> draft wins.
        assert merge_scope_3way("all", "all", "curated") == "curated"

    def test_scope_draft_unchanged_published_wins(self):
        # (10b) draft left entityScope alone but published changed it -> published.
        assert merge_scope_3way("all", "curated", "all") == "curated"

    def test_scope_no_change_anywhere(self):
        assert merge_scope_3way("curated", "curated", "curated") == "curated"


class TestNoOp:
    def test_identical_inputs_return_equivalent_layout(self):
        # (11) F == P == D -> result equals that layout (orders 0..n-1).
        base = _layout(
            layers=[_layer("l1", "A", 0), _layer("l2", "B", 1)],
            assignments={"urn:a": _assign("l1")},
        )
        result = merge_layout_3way(
            copy.deepcopy(base), copy.deepcopy(base), copy.deepcopy(base)
        )
        assert _ids(result) == ["l1", "l2"]
        assert _orders(result) == [0, 1]
        assert result["assignments"] == {"urn:a": _assign("l1")}


class TestPurity:
    def test_inputs_are_not_mutated(self):
        # (12) merge must not mutate any input (notably not renumber a draft
        # layer's `order` in place).
        f = _layout(
            layers=[_layer("l1", "A", 0)],
            assignments={"urn:a": _assign("l1")},
        )
        p = _layout(
            layers=[_layer("l1", "A", 0), _layer("lpub", "Pub", 1)],
            assignments={},
        )
        d = _layout(
            layers=[_layer("l1", "A", 99), _layer("l2", "New", 99)],
            assignments={"urn:b": _assign("l2")},
        )
        f_snap, p_snap, d_snap = copy.deepcopy(f), copy.deepcopy(p), copy.deepcopy(d)
        merge_layout_3way(f, p, d)
        assert f == f_snap
        assert p == p_snap
        assert d == d_snap


class TestRobustness:
    def test_all_empty_inputs(self):
        result = merge_layout_3way(_layout(), _layout(), _layout())
        assert result == {"layers": [], "assignments": {}}

    def test_bare_empty_dicts_and_none(self):
        # Non-canonical / missing inputs normalize to empty rather than raising.
        result = merge_layout_3way({}, None, {})
        assert result == {"layers": [], "assignments": {}}

    def test_determinism_repeated_runs_identical(self):
        f = _layout(layers=[_layer("l1", "A", 0)])
        p = _layout(
            layers=[_layer("l1", "A", 0), _layer("lp", "P", 1)],
            assignments={"urn:p": _assign("lp")},
        )
        d = _layout(
            layers=[_layer("l2", "B", 0), _layer("l1", "A", 1)],
            assignments={"urn:a": _assign("l1"), "urn:b": _assign("l2")},
        )
        first = merge_layout_3way(f, p, d)
        second = merge_layout_3way(f, p, d)
        assert first == second


class TestFullConfigGuard:
    """A bare referenceLayout carries `layers`/`assignments` at top level; a
    FULL view config instead nests them under `layout.referenceLayout` and
    carries `content`/`layout` wrappers. Passing a full config where a bare
    referenceLayout is expected used to silently normalize to EMPTY (every
    published layer/assignment looked deleted → wiped the published layout).
    The guard auto-unwraps a recoverable `layout.referenceLayout`, else raises.
    """

    def _full_config(self, layers=None, assignments=None):
        return {
            "content": {"entityScope": "curated"},
            "layout": {"referenceLayout": _layout(layers, assignments)},
            "filters": {},
        }

    def test_full_config_input_is_auto_unwrapped_not_wiped(self):
        # A full config accidentally passed as the DRAFT is unwrapped to its
        # bare referenceLayout instead of normalizing to empty and wiping.
        f = _layout(layers=[_layer("l1", "A", 0)])
        p = _layout(layers=[_layer("l1", "A", 0)])
        d = self._full_config(
            layers=[_layer("l1", "A", 0), _layer("l2", "New", 1)],
            assignments={"urn:b": _assign("l2")},
        )
        result = merge_layout_3way(f, p, d)
        assert _ids(result) == ["l1", "l2"]
        assert result["assignments"]["urn:b"]["layerId"] == "l2"

    def test_full_config_input_on_published_side_preserved(self):
        # Same guard applies to any side — published passed as a full config
        # keeps its layers rather than looking wholesale-deleted.
        f = _layout(layers=[_layer("l1", "A", 0)])
        p = self._full_config(layers=[_layer("l1", "A", 0), _layer("lpub", "Pub", 1)])
        d = _layout(layers=[_layer("l1", "A", 0)])
        result = merge_layout_3way(f, p, d)
        assert _ids(result) == ["l1", "lpub"]

    def test_full_config_without_reference_layout_raises(self):
        # A full config that carries `content` but no recoverable
        # `layout.referenceLayout` is unrecoverable → loud ValueError rather
        # than a silent wipe.
        bad = {"content": {"entityScope": "all"}, "filters": {}}
        with pytest.raises(ValueError, match="bare referenceLayout"):
            merge_layout_3way(_layout(), _layout(), bad)

    def test_empty_and_none_still_normalize_to_empty(self):
        # The guard must not fire on genuinely-empty / irrelevant inputs.
        assert merge_layout_3way({}, None, {}) == {"layers": [], "assignments": {}}
        assert merge_layout_3way(
            {"foo": 1}, {"bar": 2}, {}
        ) == {"layers": [], "assignments": {}}


def _dr(*names):
    """A displayRules array — one opaque rule object per name."""
    return [{"id": n, "op": "color", "value": n} for n in names]


def _with_rules(layout, rules):
    return {**layout, "displayRules": rules}


def _rule(rule_id, value):
    return {"id": rule_id, "op": "color", "value": value}


class TestDisplayRulesMerge:
    """``merge_display_rules_3way``: displayRules merge keyed by rule id, each
    rule by the same draft-wins rule as a layer; the draft's order, then
    rules only published has."""

    def test_rules_added_on_both_sides_are_all_kept(self):
        # Draft added a rule; published added another since the fork → both.
        f = _with_rules(_layout(), _dr("a"))
        p = _with_rules(_layout(), _dr("a", "pub"))
        d = _with_rules(_layout(), _dr("a", "draft"))
        assert merge_display_rules_3way(f, p, d) == _dr("a", "draft", "pub")

    def test_edits_to_different_rules_both_survive(self):
        f = _with_rules(_layout(), [_rule("a", 1), _rule("b", 1)])
        p = _with_rules(_layout(), [_rule("a", 1), _rule("b", "pub")])
        d = _with_rules(_layout(), [_rule("a", "draft"), _rule("b", 1)])
        assert merge_display_rules_3way(f, p, d) == [_rule("a", "draft"), _rule("b", "pub")]

    def test_draft_edit_wins_a_conflict_on_the_same_rule(self):
        f = _with_rules(_layout(), [_rule("a", 1)])
        p = _with_rules(_layout(), [_rule("a", "pub")])
        d = _with_rules(_layout(), [_rule("a", "draft")])
        assert merge_display_rules_3way(f, p, d) == [_rule("a", "draft")]

    def test_draft_removal_wins_and_published_removal_holds(self):
        # Draft removed b (published edited it: draft wins); published removed
        # c, which the draft left alone → gone too. The draft's edit of a keeps it.
        f = _with_rules(_layout(), [_rule("a", 1), _rule("b", 1), _rule("c", 1)])
        p = _with_rules(_layout(), [_rule("a", 1), _rule("b", "pub")])
        d = _with_rules(_layout(), [_rule("a", "draft"), _rule("c", 1)])
        assert merge_display_rules_3way(f, p, d) == [_rule("a", "draft")]

    def test_order_follows_the_draft(self):
        f = _with_rules(_layout(), _dr("a", "b"))
        p = _with_rules(_layout(), _dr("a", "b", "pub"))
        d = _with_rules(_layout(), _dr("b", "a"))
        assert merge_display_rules_3way(f, p, d) == _dr("b", "a", "pub")

    def test_rules_without_ids_merge_as_one_value(self):
        f = _with_rules(_layout(), [{"op": "color", "value": 1}])
        p = _with_rules(_layout(), [{"op": "color", "value": 1}, _rule("pub", 1)])
        d = _with_rules(_layout(), [{"op": "color", "value": "draft"}])
        assert merge_display_rules_3way(f, p, d) == [{"op": "color", "value": "draft"}]

    def test_draft_untouched_takes_published_since_fork_change(self):
        # Draft left rules as forked → published's own since-fork change survives.
        f = _with_rules(_layout(), _dr("a"))
        p = _with_rules(_layout(), _dr("a", "pub"))
        d = _with_rules(_layout(), _dr("a"))
        assert merge_display_rules_3way(f, p, d) == _dr("a", "pub")

    def test_draft_cleared_rules_removes_them(self):
        # Fork had rules, draft dropped the key entirely → draft (None) wins.
        f = _with_rules(_layout(), _dr("a"))
        p = _with_rules(_layout(), _dr("a"))
        d = _layout()  # no displayRules key
        assert merge_display_rules_3way(f, p, d) is None

    def test_draft_adds_rules_where_none_existed(self):
        f = _layout()
        p = _layout()
        d = _with_rules(_layout(), _dr("new"))
        assert merge_display_rules_3way(f, p, d) == _dr("new")

    def test_all_absent_is_none(self):
        assert merge_display_rules_3way(_layout(), _layout(), _layout()) is None

    def test_malformed_rules_treated_as_absent(self):
        # A non-list displayRules normalizes to None on every side.
        f = {"layers": [], "assignments": {}, "displayRules": "nope"}
        assert merge_display_rules_3way(f, f, f) is None

    def test_full_config_side_reads_nested_rules_not_wiped(self):
        # A full config passed as the draft is unwrapped to its bare
        # referenceLayout so its displayRules are read, not silently lost.
        f = _with_rules(_layout(), _dr("a"))
        p = _with_rules(_layout(), _dr("a"))
        d = {"layout": {"referenceLayout": _with_rules(_layout(), _dr("draft"))},
             "content": {}}
        assert merge_display_rules_3way(f, p, d) == _dr("draft")

    def test_round_trip_layout_plus_rules_preserves_both(self):
        # merge_layout_3way alone DROPS displayRules; composing it with
        # merge_display_rules_3way (as promote_overlay does) preserves them.
        f = _with_rules(_layout(layers=[_layer("l1", "A", 0)]), _dr("a"))
        p = _with_rules(_layout(layers=[_layer("l1", "A", 0)]), _dr("a"))
        d = _with_rules(
            _layout(
                layers=[_layer("l1", "A", 0), _layer("l2", "B", 1)],
                assignments={"urn:b": _assign("l2")},
            ),
            _dr("a", "draft"),
        )
        merged = merge_layout_3way(f, p, d)
        assert "displayRules" not in merged  # dropped by the keyed-only merge
        rules = merge_display_rules_3way(f, p, d)
        merged["displayRules"] = rules
        assert _ids(merged) == ["l1", "l2"]
        assert merged["displayRules"] == _dr("a", "draft")


class TestNodeOrderingFields:
    """`layer.nodeSortMode` / `assignment.orderKey` ride the whole-value keyed
    merge; the scalar `defaultNodeSortMode` side-field has its own 3-way merge
    (`merge_default_sort_3way`), composed by promote_overlay like displayRules."""

    def test_draft_sort_mode_change_wins_over_published(self):
        f = _layout(layers=[_layer("l1", "A", 0)])
        p = _layout(layers=[_layer("l1", "A", 0, nodeSortMode="alpha-desc")])
        d = _layout(layers=[_layer("l1", "A", 0, nodeSortMode="custom")])
        result = merge_layout_3way(f, p, d)
        assert result["layers"][0]["nodeSortMode"] == "custom"

    def test_untouched_draft_takes_published_sort_mode(self):
        f = _layout(layers=[_layer("l1", "A", 0)])
        p = _layout(layers=[_layer("l1", "A", 0, nodeSortMode="alpha-desc")])
        d = _layout(layers=[_layer("l1", "A", 0)])
        result = merge_layout_3way(f, p, d)
        assert result["layers"][0]["nodeSortMode"] == "alpha-desc"

    def test_draft_order_key_change_wins_over_published(self):
        f = _layout(layers=[_layer("l1", "A", 0)],
                    assignments={"urn:x": _assign("l1", orderKey="a0")})
        p = _layout(layers=[_layer("l1", "A", 0)],
                    assignments={"urn:x": _assign("l1", orderKey="a2")})
        d = _layout(layers=[_layer("l1", "A", 0)],
                    assignments={"urn:x": _assign("l1", orderKey="a1")})
        result = merge_layout_3way(f, p, d)
        assert result["assignments"]["urn:x"]["orderKey"] == "a1"

    def test_untouched_draft_takes_published_new_order_key(self):
        f = _layout(layers=[_layer("l1", "A", 0)],
                    assignments={"urn:x": _assign("l1")})
        p = _layout(layers=[_layer("l1", "A", 0)],
                    assignments={"urn:x": _assign("l1", orderKey="a3")})
        d = _layout(layers=[_layer("l1", "A", 0)],
                    assignments={"urn:x": _assign("l1")})
        result = merge_layout_3way(f, p, d)
        assert result["assignments"]["urn:x"]["orderKey"] == "a3"

    def test_orphan_prune_drops_keyed_assignment_to_deleted_layer(self):
        # Draft deletes layer l2; a published-side keyed assignment onto it is
        # pruned by the referential-integrity pass, orderKey notwithstanding.
        f = _layout(layers=[_layer("l1", "A", 0), _layer("l2", "B", 1)])
        p = _layout(layers=[_layer("l1", "A", 0), _layer("l2", "B", 1)],
                    assignments={"urn:x": _assign("l2", orderKey="a0")})
        d = _layout(layers=[_layer("l1", "A", 0)])
        result = merge_layout_3way(f, p, d)
        assert "urn:x" not in result["assignments"]


class TestLayerProperties:
    """A layer's own `properties` (an owner, a purpose, an SLA) ride the
    whole-value keyed merge with the rest of the layer."""

    def test_draft_properties_survive_promote(self):
        props = {"owner": "data-eng", "sla": {"hours": 4}, "tags": ["gold"]}
        f = _layout(layers=[_layer("l1", "A", 0)])
        p = _layout(layers=[_layer("l1", "A", 0)])
        d = _layout(layers=[_layer("l1", "A", 0, properties=props)])
        result = merge_layout_3way(f, p, d)
        assert result["layers"][0]["properties"] == props

    def test_untouched_draft_keeps_published_properties(self):
        f = _layout(layers=[_layer("l1", "A", 0)])
        p = _layout(layers=[_layer("l1", "A", 0, properties={"owner": "finance"})])
        d = _layout(layers=[_layer("l1", "A", 0)])
        result = merge_layout_3way(f, p, d)
        assert result["layers"][0]["properties"] == {"owner": "finance"}


class TestMergeDefaultSort3Way:
    def test_draft_changed_wins_over_published(self):
        f = {"layers": [], "assignments": {}}
        p = {"layers": [], "assignments": {}, "defaultNodeSortMode": "alpha-desc"}
        d = {"layers": [], "assignments": {}, "defaultNodeSortMode": "alpha-asc"}
        assert merge_default_sort_3way(f, p, d) == "alpha-asc"

    def test_draft_untouched_takes_published_since_fork_change(self):
        f = {"layers": [], "assignments": {}, "defaultNodeSortMode": "alpha-asc"}
        p = {"layers": [], "assignments": {}, "defaultNodeSortMode": "alpha-desc"}
        d = {"layers": [], "assignments": {}, "defaultNodeSortMode": "alpha-asc"}
        assert merge_default_sort_3way(f, p, d) == "alpha-desc"

    def test_draft_cleared_removes_it(self):
        f = {"layers": [], "assignments": {}, "defaultNodeSortMode": "alpha-desc"}
        p = {"layers": [], "assignments": {}, "defaultNodeSortMode": "alpha-desc"}
        d = {"layers": [], "assignments": {}}
        assert merge_default_sort_3way(f, p, d) is None

    def test_all_absent_is_none(self):
        f = {"layers": [], "assignments": {}}
        assert merge_default_sort_3way(f, f, f) is None

    def test_malformed_value_treated_as_absent(self):
        f = {"layers": [], "assignments": {}, "defaultNodeSortMode": 42}
        assert merge_default_sort_3way(f, f, f) is None

    def test_full_config_side_reads_nested_value_not_wiped(self):
        bare = {"layers": [], "assignments": {}, "defaultNodeSortMode": "alpha-desc"}
        f = {"layers": [], "assignments": {}}
        p = {"layers": [], "assignments": {}}
        d = {"layout": {"referenceLayout": bare}, "content": {}}
        assert merge_default_sort_3way(f, p, d) == "alpha-desc"
