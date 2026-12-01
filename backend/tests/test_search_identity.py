"""Search under a MAPPED node identity.

On a source whose node identity is mapped (to ``id``…), an entity the
aggregation's identity stamp has not reached carries only that property. Search
keyed every node on ``urn`` — ``n.urn IS NOT NULL``, ``n.urn IN $…``, the
``n.urn`` tie-break its pages resume on — so such an entity was in no answer:
no hit, no count, no highlight, no reference, no connection, no export row.

Every search module now keys nodes on the identity its request pinned
(``_snapshots_identity`` on the provider's search entry points, read through
``_pinned_identity``). Outside a pinned request, and for a source keyed by
``urn``, it reads exactly as before: the exact-string assertions across
``test_search_*.py`` are those goldens. Against a real engine:
``integration/test_search_mapped_identity_live.py``.
"""
import contextlib
from types import SimpleNamespace

import pytest
from pydantic import TypeAdapter

from backend.app.providers import falkordb_provider as fp
from backend.app.providers.falkordb_deep_search import _Compiler, within_hops_parts
from backend.app.providers.falkordb_placement import _value
from backend.app.providers.falkordb_search import plan as plan_mod
from backend.app.providers.falkordb_search.edges import edge_sort
from backend.app.providers.falkordb_search.engine import query_identity
from backend.app.providers.falkordb_search.export import _edge_record, _projection, _record
from backend.app.providers.falkordb_search.keys import SortKey, SortSpec, build_sort_spec
from backend.app.providers.falkordb_search.membership import _node_ids
from backend.app.providers.falkordb_search.plan import (
    Context, Unit, match_statement, tally_statement,
)
from backend.common.models.search import Predicate, SearchQuery
from backend.tests.test_falkordb_trace_structural import _run

P = TypeAdapter(Predicate).validate_python
ID = "coalesce(n.`urn`, n.`id`)"


@contextlib.contextmanager
def _pinned(ident):
    token = fp._identity_snapshot.set((0, ident))
    try:
        yield
    finally:
        fp._identity_snapshot.reset(token)


def _ctx(**kw):
    return Context(where="n.x = $p0", params={"p0": 1}, sort=SortSpec((SortKey("n.name"),)),
                   containment=("CONTAINS",), max_depth=12, **kw)


def _query(**options):
    return SearchQuery.model_validate({
        "predicate": {"kind": "property", "key": "owner", "op": "eq", "value": "x"},
        "scope": {"viewId": "v", "scopeMode": "data_source"},
        "options": {"results": "hits", **options}})


@pytest.mark.parametrize("unit", [Unit("range", "A", 0, 10), Unit("walk", roots=[1]),
                                  Unit("ids", roots=[1])], ids=lambda u: u.kind)
def test_a_unit_holds_every_entity_its_identity_names(unit):
    with _pinned("id"):
        cypher, _ = match_statement(unit, _ctx(), [])
    assert f"{ID} IS NOT NULL" in cypher and "n.urn IS NOT NULL" not in cypher


def test_a_visible_unit_seeks_the_identity():
    with _pinned("id"):
        cypher, params = match_statement(Unit("visible", "A"), _ctx(visible=["u"]), [])
    assert "(n.urn IN $_visible OR n.`id` IN $_visible)" in cypher


def test_tallies_are_keyed_by_the_identity():
    with _pinned("id"):
        cypher, _ = tally_statement(Unit("range", "A"), _ctx(), [])
    assert cypher.endswith("RETURN ID(_c), coalesce(_c.`urn`, _c.`id`), _c.displayName, "
                           "labels(_c)[0], _per")


@pytest.mark.parametrize("options", [{"sort": "relevance"}, {"sort": "displayName"},
                                     {"sortProperty": "rowCount"}, {"sort": "depth"}])
def test_every_order_ends_on_the_identity(options):
    with _pinned("id"):
        assert build_sort_spec(_query(**options)).keys[-1] == SortKey(ID)
    assert build_sort_spec(_query(**options)).keys[-1] == SortKey("n.urn")


def test_a_connection_orders_on_its_ends_identities():
    with _pinned("id"):
        keys = edge_sort("n", "m", None).keys
    assert (keys[3], keys[4]) == (SortKey(ID), SortKey("coalesce(m.`urn`, m.`id`)"))


def test_ids_are_resolved_through_the_identity():
    sent = []

    async def run(cypher, params, *a):
        sent.append(cypher)
        return SimpleNamespace(result_set=[[1]])

    with _pinned("id"):
        _run(plan_mod._ids_of(run, ["A"], ["u1"]))
    assert sent == ["MATCH (r:`A`) WHERE (r.urn IN $_urns OR r.`id` IN $_urns) RETURN ID(r) AS id"]


def _compiler():
    return _Compiler(lineage_edge_types={"FLOWS_TO"}, containment_edge_types={"CONTAINS"})


def test_a_reference_and_a_container_are_tested_by_the_identity():
    with _pinned("id"):
        c = _compiler()
        assert c.compile(P({"kind": "is", "refs": [{"urn": "a"}]})) == \
            "(n.urn IN $p0 OR n.`id` IN $p0)"
        # Inside a named container: its ancestors are tested by the identity.
        c = _compiler()
        c.compile(P({"kind": "related", "axis": "ancestor", "maxHops": 3,
                     "where": {"kind": "is", "refs": [{"urn": "sales"}]}}))
    assert "AND (_xr0.urn IN $p1 OR _xr0.`id` IN $p1) | true]" in c.tail[0]


def test_a_hop_anchor_is_tested_by_the_identity():
    with _pinned("id"):
        c = _compiler()
        c.compile(P({"kind": "related", "axis": "upstream", "maxHops": 2,
                     "where": {"kind": "is", "refs": [{"urn": "src"}]}}))
        parts, _, _ = within_hops_parts(c.hoisted_within_hops, 0)
    assert "(anchor.urn IN $_whUrns0 OR anchor.`id` IN $_whUrns0)" in " ".join(parts)


def test_a_layer_rule_on_the_urn_reads_the_identity():
    with _pinned("id"):
        assert _value("n", "urn") == ID
    assert _value("n", "urn") == "n.urn"


def test_an_export_carries_each_entitys_identity_as_text():
    with _pinned("id"):
        assert _projection(["urn", "displayName"]) == f"{ID}, n.displayName"
    assert _record([0, None, 7, "x"], ["urn", "displayName"])["urn"] == "7"
    edge = _edge_record([1, "FLOWS", {}, 7, "a", "A", [8, "p"], "t", "b", "B", None], [])
    assert (edge["sourceUrn"], edge["sourceParentUrn"], edge["edgeId"]) == ("7", "8", "7|FLOWS|t")


def test_highlighting_keys_an_entity_by_its_identity_as_text():
    async def run(cypher, params):
        assert "(r.urn IN $_urns OR r.`id` IN $_urns)" in cypher
        return SimpleNamespace(result_set=[[7, 3], [None, 4]])

    with _pinned("id"):
        assert _run(_node_ids(run, ["A"], ["7"])) == {"7": 3}


def test_a_session_from_before_a_mapping_is_never_reused_under_it():
    q = _query()
    plain = query_identity(q, "h", 50)
    with _pinned("urn"):
        assert query_identity(q, "h", 50) == plain        # a source keyed by urn: unchanged
    with _pinned("id"):
        assert query_identity(q, "h", 50) != plain


@pytest.mark.parametrize("method", [
    "deep_search", "deep_search_session", "deep_search_count", "deep_search_membership",
    "deep_search_edge_membership", "deep_search_catalog", "deep_search_export",
    "deep_search_ancestor_counts", "deep_search_resolve_refs", "deep_search_export_open",
    "deep_search_explain"])
def test_every_search_entry_point_pins_its_requests_identity(method):
    """The provider instance is shared: a search keeps the identity its request
    started with while another source's request re-points it."""
    layer, layers = getattr(fp.FalkorDBProvider, method), []
    while layer is not None:
        layers.append(layer.__code__.co_qualname)
        layer = getattr(layer, "__wrapped__", None)
    assert "_snapshots_identity.<locals>.wrapper" in layers, layers


def test_a_pinned_identity_survives_a_repoint_of_the_shared_provider():
    p = fp.FalkorDBProvider(host="x", graph_name="g")
    p.set_node_identity("id", None)
    seen = []

    async def body(self):
        self.set_node_identity(None, None)           # another source's request, meanwhile
        seen.append(fp._pinned_identity())

    _run(fp._snapshots_identity(body)(p))
    assert seen == ["id"] and fp._pinned_identity() == "urn"


def test_an_entity_tested_for_being_inside_a_container_is_tested_by_the_identity():
    """``descendantOf`` under an OR or a NOT: each entity is tested itself."""
    with _pinned("id"):
        c = _compiler()
        inside = c._inside(P({"kind": "descendantOf", "refs": [{"urn": "r"}]}), 3)
    pn = next(iter(c.params))
    assert inside.startswith(f"((n.urn IN ${pn} OR n.`id` IN ${pn}) OR ANY(")
    assert f"(_xr0.urn IN ${pn} OR _xr0.`id` IN ${pn}) | true]" in inside
