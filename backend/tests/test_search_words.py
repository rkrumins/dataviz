"""A search by words (``match='fulltext'``, R6.6), without a graph.

What it means — every word looked for starts a word of the entity's own name — written three ways
and held together here: the compiler's Cypher form on the words the board's helpers keep
(``gxAlt``), its Contains form where the key's helpers aren't trusted, and the Python reference
(``predicate_eval``). How the uncapped engine reads it: as it reads any search — in ranges, in a walk
under a view's roots, in clamped ranges — with the words tested in each statement, so its count is
exact. Each type's full-text index on the words is made (R6.6, 4b) but never asked: it can leave
names out without saying so (``docs/search-engine/S0_FINDINGS.md`` §18). How a hit is scored and
highlighted.

That the Cypher means what these assume — the Cypher form and the reference finding the same names
on a real FalkorDB, with no statement asking the index — is
``tests/integration/test_search_words_live.py``'s job.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.app.providers.falkordb_deep_search import _Compiler, _score_hit, _words_hit
from backend.app.providers.falkordb_search import engine as engine_mod
from backend.app.providers.falkordb_search import plan as plan_mod
from backend.app.providers.falkordb_search.keys import SortSpec
from backend.app.providers.falkordb_search.plan import (
    CLAMP_MAX_ROOTS,
    Context,
    make_plan,
    match_statement,
)
from backend.app.providers.falkordb_search.relevance import score_expr
from backend.app.services.deep_search import CompileError
from backend.app.services.versioning.import_export.property_job import predicate_recheck
from backend.common.models.search import SearchQuery, TextPredicate
from backend.common.predicate_eval import matches

NAMES = ["ledger_entries", "LedgerEntries", "general.ledger", "ledger/2024/q1", "v2_ledger",
         "Café Orders", "x", "a b c", "HTTPServerLogs", "myledger", "entries ledger", "", None, 42]


def _words(value, **kw):
    return TextPredicate(value=value, target=kw.pop("target", "name"), match="fulltext", **kw)


def _compiler(words_by="words"):
    c = _Compiler(lineage_edge_types=set(), containment_edge_types={"CONTAINS"})
    c.words_by = words_by
    return c


def _query(predicate, scope=None, **options):
    return SearchQuery.model_validate({
        "predicate": predicate, "scope": {"viewId": "v", **(scope or {"scopeMode": "data_source"})},
        "options": {"results": "hits", **options}})


def _leaf(value):
    return {"kind": "text", "target": "name", "match": "fulltext", "value": value}


def _pred(predicate):
    """A predicate as JSON, as the API takes it."""
    return _query(predicate).predicate


# --------------------------------------------------------------------------- #
# What it means                                                                 #
# --------------------------------------------------------------------------- #

class TestCompiler:
    def test_refused_wherever_a_search_s_own_results_dont_answer_it(self):
        """A rule, its counts, a Connections search, a path, the capped engine: their compiler
        is told nothing of the key's helpers."""
        for target in ("name", "any"):
            with pytest.raises(CompileError, match="match='fulltext'"):
                _Compiler().compile(_words("ledger", target=target))

    def test_by_words_each_starts_a_word_the_helpers_keep(self):
        c = _compiler()
        where = c.compile(_words("Ledger ENTRIES ledger"))
        assert where == "all(_wq1 IN $p0 WHERE (' ' + coalesce(n.gxAlt, '')) CONTAINS (' ' + _wq1))"
        assert c.params == {"p0": ["ledger", "entries"]}

    @pytest.mark.parametrize("op", ["and", "or", "not"])
    def test_in_any_group_each_leaf_tests_its_own_words(self, op):
        c = _compiler()
        children = [_leaf("ledger en"), _leaf("v2")] if op != "not" else [_leaf("ledger en")]
        where = c.compile(_pred({"kind": "group", "op": op, "children": children}))
        assert where.count("coalesce(n.gxAlt, '')") == len(children)
        assert list(c.params.values()) == [["ledger", "en"], ["v", "2"]][:len(children)]

    def test_by_contains_each_word_anywhere_in_the_name(self):
        c = _compiler("contains")
        where = c.compile(_words("ledger ent"))
        assert where == "all(_wq1 IN $p0 WHERE toLower(toString(n.displayName)) CONTAINS _wq1)"
        assert c.params == {"p0": ["ledger", "ent"]}

    def test_names_only_whatever_their_case(self):
        with pytest.raises(CompileError, match="names only"):
            _compiler().compile(_words("ledger", target="description"))
        with pytest.raises(CompileError, match="whatever their case"):
            _compiler().compile(_words("ledger", case_sensitive=True))

    def test_a_value_with_no_words_matches_nothing(self):
        c = _compiler()
        assert c.compile(_words(" _-. ")) == "false" and c.params == {}

    def test_a_view_rule_still_refuses_it(self):
        from backend.app.services.view_library import _rule_compile_problem
        assert "fulltext" in _rule_compile_problem(_words("orders"))


class TestReference:
    """``predicate_eval``: the meaning the stub provider and the drafts answer by."""

    @pytest.mark.parametrize("value, found", [
        ("ledger", {"ledger_entries", "LedgerEntries", "general.ledger", "ledger/2024/q1",
                    "v2_ledger", "entries ledger"}),
        ("ledg ent", {"ledger_entries", "LedgerEntries", "entries ledger"}),
        ("2024 q", {"ledger/2024/q1"}),
        ("server", {"HTTPServerLogs"}),
        ("caf", {"Café Orders"}),
        ("a c", {"a b c"}),
        ("edger", set()),
    ])
    def test_each_word_starts_a_word_of_the_name(self, value, found):
        hits = {n for n in NAMES if matches({"displayName": n}, _words(value))}
        assert hits == found

    def test_by_contains_each_word_is_anywhere_in_the_name(self):
        hits = {n for n in NAMES if matches({"displayName": n}, _words("edger"), words_by="contains")}
        assert hits == {"ledger_entries", "LedgerEntries", "general.ledger", "ledger/2024/q1",
                        "v2_ledger", "myledger", "entries ledger"}

    def test_not_holds_for_a_name_with_no_words(self):
        negated = {"kind": "group", "op": "not", "children": [_leaf("ledger")]}
        from backend.common.models.search import GroupPredicate
        g = GroupPredicate.model_validate(negated)
        assert matches({"displayName": None}, g) and matches({}, g)
        assert not matches({"displayName": "ledger"}, g)

    def test_names_only(self):
        with pytest.raises(CompileError, match="names only"):
            matches({"displayName": "x"}, _words("x", target="any"))


class TestBulkEditRecheck:
    """A bulk edit of a search's matches leaves alone those the draft changed so they no longer
    match — never one the search found as the reader saw it."""

    def test_a_search_by_words_is_checked_again_by_contains(self):
        check = predicate_recheck(_leaf("ledger"))
        # Found by Contains on a key whose helpers aren't trusted, and unchanged: still edited.
        assert check({"displayName": "myledger"})
        assert not check({"displayName": "orders"})        # renamed away in the draft

    def test_under_a_not_it_isnt_checked_again(self):
        assert predicate_recheck({"kind": "group", "op": "not", "children": [_leaf("x")]}) is None
        assert predicate_recheck({"kind": "group", "op": "and", "children": [
            {"kind": "group", "op": "not", "children": [_leaf("x")]},
            {"kind": "text", "value": "y"}]}) is None


# --------------------------------------------------------------------------- #
# How a hit is scored                                                           #
# --------------------------------------------------------------------------- #

def _node(name):
    return SimpleNamespace(display_name=name, urn="u", entity_type="t", properties={}, tags=[],
                           qualified_name=None, description=None)


class TestScore:
    @pytest.mark.parametrize("name, value, hit", [
        ("Ledger Entries", "ledger entries", (100.0, 0, 6)),     # the words looked for
        ("ledger_entries", "ledger ent", (60.0, 0, 6)),          # begin with them
        ("general.ledger", "ledger", (40.0, 8, 6)),              # each a whole word
        ("LedgerEntries", "ent", (20.0, 6, 3)),                  # each starts one
        ("entries ledger", "ledger entries", (40.0, 8, 6)),
        ("myledger", "edger", (20.0, 3, 5)),                     # matched by Contains
        ("orders", "ledger", None),
        ("Straße_Data", "data", (40.0, 7, 4)),
    ])
    def test_tiers_and_where_the_first_word_sits(self, name, value, hit):
        assert _words_hit(_node(name), _words(value)) == hit

    def test_a_name_lower_casing_lengthens_is_scored_but_not_pointed_into(self):
        assert _words_hit(_node("İSTANBUL_x"), _words("bul")) == (20.0, 0, 0)

    def test_the_hit_is_highlighted_on_its_name(self):
        score, matched, highlights = _score_hit(
            _node("general.ledger"), [(0, _words("ledger"))], want_highlights=True)
        assert (score, matched) == (40.0, [0])
        [h] = highlights
        assert h.field == "displayName"


class TestRelevance:
    def test_by_words_it_ranks_on_the_helpers_words_as_python_scores(self):
        q = _query(_leaf("Ledger entries"), sort="relevance")
        expr, params = score_expr(q, words_by="words")
        assert "coalesce(n.gxAlt, '')" in expr
        assert params == {"_rel0": "ledger entries", "_rel1": ["ledger", "entries"]}
        for tier in ("100.0", "60.0", "40.0", "20.0"):
            assert f"THEN {tier}" in expr

    @pytest.mark.parametrize("words_by", [None, "contains"])
    def test_by_contains_it_ranks_nothing_and_the_name_decides(self, words_by):
        assert score_expr(_query(_leaf("ledger"), sort="relevance"), words_by=words_by) is None

    def test_beside_other_text_each_is_ranked(self):
        q = _query({"kind": "group", "op": "or", "children": [
            _leaf("ledger"), {"kind": "text", "value": "pay", "target": "description"}]},
            sort="relevance")
        expr, params = score_expr(q, words_by="words")
        assert expr.startswith("reduce(") and "gxAlt" in expr and "n.description" in expr


# --------------------------------------------------------------------------- #
# How the uncapped engine reads it                                              #
# --------------------------------------------------------------------------- #

class _Db:
    """Answers the planner as a key whose every type has its words' full-text index built:
    label stats, the index catalogue, URN lookups, a walk's size and the outermost roots."""

    def __init__(self, *, counts, ids=None, walk=0):
        self.counts, self.ids, self.walk = counts, ids or {}, walk
        self.statements = []

    async def run(self, cypher, params):
        self.statements.append(cypher)
        rows = []
        if cypher.startswith("CALL db.labels()"):
            rows = [[lbl] for lbl in self.counts]
        elif cypher.startswith("CALL db.meta.stats()"):
            rows = [[self.counts]]
        elif cypher.startswith("CALL db.indexes()"):
            rows = [[lbl, ["gxAlt"], {"gxAlt": ["FULLTEXT"]}, "english", [], "NODE",
                     "OPERATIONAL", {}, {}, {}] for lbl in sorted(self.counts)]
        elif "RETURN ID(r) AS id" in cypher:
            rows = [[self.ids[u]] for u in params["_urns"] if u in self.ids]
        elif "WITH n LIMIT 1" in cypher:
            rows = [[lbl, 0] for lbl in self.counts]
        elif "LIMIT $_lim" in cypher:
            rows = [[min(self.walk, params["_lim"])]]
        elif cypher.startswith("UNWIND $_ids AS _wi"):
            rows = [[i, []] for i in params["_ids"]]
        return SimpleNamespace(result_set=rows)

    async def ro_query(self, cypher, params=None, timeout=None):
        return await self.run(cypher, params or {})


def _provider(db):
    # On the engine every index of the key's is trusted on (R6.3h), the words' index built.
    return SimpleNamespace(_ro_query=db.ro_query, _get_containment_edge_types=lambda: ["CONTAINS"],
                           _entity_type_levels={}, _graph_module_version=42206)


ROOTS = {f"r{i}": 7 + i for i in range(CLAMP_MAX_ROOTS + 6)}


class TestPlan:
    """A search by words is read as a search by Contains on the name is: the same units, the same
    clamps — its words tested in each statement — and no statement asks a full-text index, though
    each type's is built."""

    # A key of 200,000; units of 5,000; a walk reads at most 25,000 (an eighth).
    SCOPES = {
        "the data source, in ranges": (None, 0),
        "under a root, one walk": ({"scopeMode": "view", "rootUrns": ["r0"]}, 22_000),
        "under a few roots, clamped ranges": ({"scopeMode": "view", "rootUrns": ["r0", "r1"]},
                                              10**9),
        "under many roots, walks in buckets": ({"scopeMode": "view",
                                                "rootUrns": sorted(ROOTS)}, 10**9),
    }

    async def _plan(self, predicate, scope, walk, words_by="words"):
        db = _Db(counts={"A": 100_000, "B": 100_000}, ids=ROOTS, walk=walk)
        q = _query(predicate, scope)
        c = _compiler(words_by)
        where = c.compile(q.predicate)
        plan = await make_plan(_provider(db), q, c, run=db.run, width=5_000, walk_max=25_000,
                               timeout_s=1.0)
        ctx = Context(where=where, params=dict(c.params), sort=SortSpec(()),
                      containment=("CONTAINS",), max_depth=12)
        return plan, db.statements, [match_statement(u, ctx, plan.clamps)[0] for u in plan.units]

    @pytest.mark.parametrize("scope", sorted(SCOPES))
    async def test_planned_as_any_search_and_no_index_asked(self, scope):
        scope_, walk = self.SCOPES[scope]
        plan, asked, statements = await self._plan(_leaf("ledger ent"), scope_, walk)
        contains, _, _ = await self._plan(
            {"kind": "text", "target": "name", "match": "substring", "value": "ledger"},
            scope_, walk)
        assert [u.to_dict() for u in plan.units] == [u.to_dict() for u in contains.units]
        assert (plan.clamps, plan.clamp_depths, plan.notes) == (
            contains.clamps, contains.clamp_depths, [])
        assert {u.kind for u in plan.units} == {
            "the data source, in ranges": {"range"}, "under a root, one walk": {"walk"},
            "under a few roots, clamped ranges": {"range"},
            "under many roots, walks in buckets": {"walk"}}[scope]
        assert not any("db.idx.fulltext" in s or "db.indexes" in s for s in asked + statements)
        assert all("coalesce(n.gxAlt, '')" in s for s in statements)

    async def test_by_contains_it_says_so(self):
        plan, _, statements = await self._plan(_leaf("ledger"), None, 0, words_by="contains")
        assert plan.notes == [plan_mod.WORDS_BY_CONTAINS_NOTE]
        assert all("toLower(toString(n.displayName)) CONTAINS _wq" in s for s in statements)
        plan, _, _ = await self._plan({"kind": "text", "target": "name", "match": "substring",
                                       "value": "ledger"}, None, 0, words_by="contains")
        assert plan.notes == []


class TestHowItIsAnswered:
    async def test_by_words_where_the_key_s_helpers_are_trusted(self):
        async def trusted():
            return True

        async def doubted():
            return False
        assert await engine_mod.words_by(SimpleNamespace(_name_words=trusted)) == "words"
        assert await engine_mod.words_by(SimpleNamespace(_name_words=doubted)) == "contains"
        assert await engine_mod.words_by(SimpleNamespace()) == "contains"

    async def test_the_provider_trusts_them_as_it_trusts_their_counts(self, monkeypatch):
        from backend.app.providers.falkordb_provider import FalkorDBProvider
        p = FalkorDBProvider(host="falkor", graph_name="g")
        asked = []

        async def stored(types):
            asked.append(types)
            return True
        monkeypatch.setattr(p, "_stored_counts", stored)
        monkeypatch.setattr(p, "_get_containment_edge_types", lambda: ["CONTAINS"])
        assert await p._name_words() is True and asked == [["CONTAINS"]]

        def unconfigured():
            raise RuntimeError("no ontology yet")
        monkeypatch.setattr(p, "_get_containment_edge_types", unconfigured)
        assert await p._name_words() is False


class TestExplain:
    """The Cypher tab shows the statement a search by words runs, as the search answers it."""

    class _Stub:
        _entity_type_levels = {"dataset": 0}

        def _get_lineage_edge_types(self):
            return ["TRANSFORMS"]

        def _get_containment_edge_types(self):
            return ["CONTAINS"]

    @pytest.fixture
    def engine(self, monkeypatch):
        from backend.app.services.deep_search.settings import get_deep_search_settings

        def use(name):
            monkeypatch.setenv("DEEP_SEARCH_ENGINE", name)
            get_deep_search_settings.cache_clear()
        yield use
        get_deep_search_settings.cache_clear()

    def _explain(self, words_by, value="ledger ent"):
        from backend.app.providers.falkordb_deep_search import explain_deep_search
        return explain_deep_search(self._Stub(), _query(_leaf(value)), words_by=words_by)

    def test_by_words_on_the_helpers_words(self, engine):
        engine("v2")
        out = self._explain("words")
        assert "(' ' + coalesce(n.gxAlt, '')) CONTAINS (' ' + _wq" in out["cypher"]
        assert ["ledger", "ent"] in out["params"].values()
        assert plan_mod.WORDS_BY_CONTAINS_NOTE not in out.get("notes", [])

    def test_by_contains_with_its_note(self, engine):
        engine("v2")
        out = self._explain("contains")
        assert "toLower(toString(n.displayName)) CONTAINS _wq" in out["cypher"]
        assert plan_mod.WORDS_BY_CONTAINS_NOTE in out["notes"]

    @pytest.mark.parametrize("name, words_by", [("legacy", "words"), ("v2", None)])
    def test_refused_where_a_search_refuses_it(self, engine, name, words_by):
        """The capped engine answers no search by words, so its statement isn't shown either."""
        engine(name)
        with pytest.raises(CompileError, match="match='fulltext'"):
            self._explain(words_by)

    def test_a_path_search_refuses_it_as_running_it_does(self, engine):
        """A path search runs on the capped engine, which answers no search by words."""
        from backend.app.providers.falkordb_deep_search import explain_deep_search
        engine("v2")
        path = {"kind": "path", "sourceUrns": ["urn:a"], "targetWhere": _leaf("ledger")}
        with pytest.raises(CompileError, match="match='fulltext'"):
            explain_deep_search(self._Stub(), _query(path), words_by="words")

    async def test_the_provider_says_how_its_searches_answer(self, engine, monkeypatch):
        from backend.app.providers.falkordb_provider import FalkorDBProvider
        engine("v2")
        p = FalkorDBProvider(host="falkor", graph_name="g")

        async def connected():
            return None

        async def trusted():
            return True
        monkeypatch.setattr(p, "_ensure_connected", connected)
        monkeypatch.setattr(p, "_name_words", trusted)
        monkeypatch.setattr(p, "_get_lineage_edge_types", lambda: ["TRANSFORMS"])
        monkeypatch.setattr(p, "_get_containment_edge_types", lambda: ["CONTAINS"])
        out = await p.deep_search_explain(_query(_leaf("ledger")))
        assert "coalesce(n.gxAlt, '')" in out["cypher"]


def test_the_note_a_search_matched_by_contains_carries_is_the_one_the_board_reads():
    """The board marks its Match chip when a reply carries this note: its copy
    (``frontend/src/components/canvas/search/session/quickPredicate.ts``) is held to the same
    fixture."""
    fixture = Path(__file__).parent / "fixtures" / "search_notes.json"
    assert plan_mod.WORDS_BY_CONTAINS_NOTE == json.loads(fixture.read_text(encoding="utf-8"))["wordsByContains"]
