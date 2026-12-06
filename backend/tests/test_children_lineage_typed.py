"""Children's reads at scale (R6.3c). A page's lineage legs are typed with the key's own spellings
of the lineage types, so each walks only those relationships of the nodes it starts from — testing
each relationship's type walked them all, a container's children too. And a children batch groups
its parents by how deep each page starts, so a parent pays for its own depth, in statements whose
replies stay within the server's rows."""
import asyncio
from types import SimpleNamespace

import pytest

from backend.app.providers import falkordb_provider as fp
from backend.app.providers.falkordb_provider import FalkorDBProvider, _batch_groups
from backend.common.interfaces.provider import ChildrenBatchParent

TYPES = [["HAS", "HAS"], ["FLOWS", "FLOWS"], ["flows", "FLOWS"], ["we`ird", "WE`IRD"], ["USES", "USES"]]


def _reader(types=TYPES, children=2):
    """A provider that records each statement by its op, answers ``types`` to the key's
    relationship types (or raises it, when it is an exception) and ``children`` children to a page."""
    p = FalkorDBProvider(host="x", graph_name="g")
    p._redis = None
    p.set_containment_edge_types(["HAS"], from_ontology=True)
    p.set_resolved_edge_metadata({"FLOWS": {}}, ["FLOWS"])
    p.sent = []

    async def _ro(cypher, params=None, timeout=None, op=None):
        p.sent.append((op, cypher, dict(params or {})))
        if op == "schema.relTypes":
            if isinstance(types, Exception):
                raise types
            return SimpleNamespace(result_set=types)
        if op == "children.page":
            return SimpleNamespace(result_set=[
                [{"urn": f"c{i}", "displayName": f"c{i}"}, 0, "p1", "HAS", {}] for i in range(children)])
        if op == "children.batch":                          # each parent's page, in order
            return SimpleNamespace(result_set=[
                [{"urn": f"{q['urn']}/c{i}", "displayName": f"c{i}"}, 0, q["urn"], "HAS", {}, i]
                for q in params["parents"] for i in range(children)])
        return SimpleNamespace(result_set=[])

    async def _connected():
        return None

    async def _label(urn):
        return "Tbl"

    async def _buckets(urns):
        return [("Tbl", list(dict.fromkeys(urns)))] if urns else []

    async def _counts(types):
        return False

    p._ro_query = _ro
    p._ensure_connected = _connected
    p._get_cached_label = _label
    p._label_buckets = _buckets
    p._stored_counts = _counts
    p._extract_node_from_result = lambda raw: __import__(
        "backend.common.models.graph", fromlist=["GraphNode"]).GraphNode(
        urn=raw["urn"], displayName=raw["displayName"], entityType="Tbl")
    return p


def _run(coro):
    return asyncio.run(coro)


def _ops(p, prefix):
    return [(cypher, params) for op, cypher, params in p.sent if op and op.startswith(prefix)]


@pytest.mark.parametrize("scope", ["page", "siblings"])
def test_a_pages_lineage_is_typed_with_each_spelling_the_key_holds(scope):
    p = _reader()
    _run(p.get_children_with_edges("p1", ["HAS"], ["FLOWS"], lineage_scope=scope))
    legs = _ops(p, "children.lineage")
    assert legs
    for cypher, params in legs:
        assert "[lr:`FLOWS`|`flows`]" in cypher, cypher     # the key's spellings, and only those
        assert "toUpper(type(lr))" not in cypher and "[lr]" not in cypher, cypher
        assert "lineageUpper" not in params


@pytest.mark.parametrize("scope", ["page", "siblings"])
def test_a_batchs_lineage_is_typed_the_same_way(scope):
    p = _reader()
    _run(p.get_children_batch([ChildrenBatchParent(urn="p1", offset=0)], ["HAS"], ["FLOWS", "USES"],
                              lineage_scope=scope))
    legs = _ops(p, "children.batch.lineage")
    assert legs
    for cypher, params in legs:
        assert "[lr:`FLOWS`|`USES`|`flows`]" in cypher, cypher
        assert "toUpper(type(lr))" not in cypher and "[lr]" not in cypher, cypher


def test_a_spelling_is_quoted_whatever_it_holds():
    p = _reader()
    assert _run(p._lineage_spellings(["WE`IRD", "FLOWS"])) == ["`FLOWS`", "`flows`", "`we``ird`"]


@pytest.mark.parametrize("scope", ["page", "siblings"])
def test_a_key_holding_none_of_the_types_reads_no_lineage(scope):
    p = _reader(types=[["HAS", "HAS"]])
    res = _run(p.get_children_with_edges("p1", ["HAS"], ["FLOWS"], lineage_scope=scope))
    assert [c.urn for c in res.children] == ["c0", "c1"] and res.lineage_edges == []
    assert not _ops(p, "children.lineage") and res.degraded_detail is None
    p = _reader(types=[["HAS", "HAS"]])
    _run(p.get_children_batch([ChildrenBatchParent(urn="p1", offset=0)], ["HAS"], ["FLOWS"], lineage_scope=scope))
    assert not _ops(p, "children.batch.lineage")


@pytest.mark.parametrize("scope", ["page", "siblings"])
def test_where_the_keys_types_cannot_be_read_each_relationships_type_is_tested_as_before(scope):
    p = _reader(types=TimeoutError("busy"))
    _run(p.get_children_with_edges("p1", ["HAS"], ["FLOWS"], lineage_scope=scope))
    legs = _ops(p, "children.lineage")
    assert legs
    for cypher, params in legs:
        assert "[lr]" in cypher and "toUpper(type(lr)) IN $lineageUpper" in cypher, cypher
        assert params["lineageUpper"] == ["FLOWS"]


def test_with_no_lineage_vocabulary_every_other_type_is_read_as_before():
    p = _reader()
    p._get_lineage_edge_types = lambda: set()
    _run(p.get_children_with_edges("p1", ["HAS"], None))
    (cypher, params), = _ops(p, "children.lineage")
    assert "[lr]" in cypher and "NOT type(lr) IN $excludeTypes" in cypher, cypher
    assert not [op for op, _, _ in p.sent if op == "schema.relTypes"]


def test_the_keys_types_are_read_once_a_while_and_again_once_forgotten(monkeypatch):
    p = _reader()
    now = [100.0]
    monkeypatch.setattr(fp.time, "monotonic", lambda: now[0])

    def reads():
        return len([op for op, _, _ in p.sent if op == "schema.relTypes"])

    assert _run(p._lineage_spellings(["FLOWS"])) == ["`FLOWS`", "`flows`"]
    assert _run(p._lineage_spellings(["USES", "NONE"])) == ["`USES`"]
    assert reads() == 1
    now[0] += p._REL_TYPES_TTL_S                           # held no longer than the stamp
    _run(p._lineage_spellings(["FLOWS"]))
    assert reads() == 2
    p._forget_graph_state()                                # a moved generation: read again at once
    _run(p._lineage_spellings(["FLOWS"]))
    assert reads() == 3


def test_a_failed_read_of_the_keys_types_is_not_held():
    p = _reader(types=TimeoutError("busy"))
    assert _run(p._lineage_spellings(["FLOWS"])) is None
    assert _run(p._lineage_spellings(["FLOWS"])) is None
    assert len([op for op, _, _ in p.sent if op == "schema.relTypes"]) == 2


def test_a_batchs_parents_are_grouped_by_how_deep_each_page_starts():
    asks = [{"urn": "a", "skip": 0}, {"urn": "b", "skip": 50_000}, {"urn": "c", "skip": 27},
            {"urn": "d", "skip": 100}]
    assert [(w, [a["urn"] for a in g]) for w, g in _batch_groups(asks, 100)] == [
        (128, ["a", "c"]), (256, ["d"]), (65_536, ["b"])]
    assert _batch_groups([{"urn": "a", "skip": 0}], 127) == [(128, [{"urn": "a", "skip": 0}])]


def test_a_batchs_group_is_cut_so_its_reply_stays_within_the_rows_cap():
    asks = [{"urn": f"p{i}", "skip": 0} for i in range(60)]
    groups = _batch_groups(asks, 200)                      # 201 rows a page: 49 pages a reply
    assert [len(g) for _, g in groups] == [49, 11]
    assert all(len(g) * 201 <= fp._BOARD_ROW_CAP for _, g in groups)
    assert [len(g) for _, g in _batch_groups(asks[:50], 100)] == [50]


def test_a_batch_reads_each_group_in_a_statement_of_its_own():
    p = _reader()
    _run(p.get_children_batch([ChildrenBatchParent(urn="p1", offset=0), ChildrenBatchParent(urn="p2", offset=50_000),
                               ChildrenBatchParent(urn="p3", offset=10)], ["HAS"], ["FLOWS"]))
    pages = [(params["window"], [q["urn"] for q in params["parents"]]) for _, params in _ops(p, "children.batch")
             if "parents" in params]
    assert pages == [(128, ["p1", "p3"]), (65_536, ["p2"])]
