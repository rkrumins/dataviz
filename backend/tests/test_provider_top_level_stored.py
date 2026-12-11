"""The top level on the board helpers (R6.3b). Where the key's stamp trusts them for the read's
containment types, the top level is each label's nodes whose stored parent count (``gxPc``) is 0,
sought through that count's index: no node's incoming relationships are walked, and no node that
is not top level is read. The search and the cursor test the name and the identity as values past
a WITH, so FalkorDB does not push a range on the name into the index scan beside its equality
(R6.0: 2.9 ms against 1,455 at a cursor). With no entity type named, it looks in every label the
key holds but the platform's own. Anywhere else the read is as before, less the platform's own
nodes (a stamp, a projection's meta), which no read can show.

The index is sought only where the master's graph module keeps an index's zero entries when it
builds the index again from an RDB (R6.3h, ``falkordb_engine``), and then on the master: on any
other engine, or one whose version was not read, each label's roots are found walking their
parents, their child counts still the stored ones, and each such read is counted."""
import asyncio
import re
from types import SimpleNamespace

import pytest

from backend.app.providers.falkordb_provider import FalkorDBProvider, _encode_keyset_cursor, _read_consistency
from backend.common.derived_artifacts import not_derived_clause

LABELS = ["folder", "_GVHelperMeta", "Table", "_GVProjMeta", "we`ird"]


def _reader(stored: bool, labels=LABELS, version=42206):
    """A provider that records each statement by its op and where it was sent, answers ``labels``
    to ``db.labels()`` and nothing to anything else, is told whether its stamp trusts the helpers,
    and has read its master's graph module ``version`` (4.22.6 unless told otherwise)."""
    p = FalkorDBProvider(host="x", graph_name="g")
    p._redis = None
    p.set_containment_edge_types(["CONTAINS"], from_ontology=True)
    p._graph_module_version = version
    p.sent, p.sent_to = {}, {}

    async def _ro(cypher, params=None, timeout=None, op=None):
        p.sent.setdefault(op, []).append((cypher, dict(params or {})))
        p.sent_to.setdefault(op, []).append(_read_consistency.get())
        if op == "toplevel.labels":
            return SimpleNamespace(result_set=[[label] for label in labels])
        return SimpleNamespace(result_set=[])

    async def _stored_counts(types):
        return stored

    async def _connected():
        return None

    p._ro_query = _ro
    p._stored_counts = _stored_counts
    p._ensure_connected = _connected
    return p


def _top(p, **kw):
    kw.setdefault("limit", 10)
    return asyncio.run(p.get_top_level_or_orphan_nodes(**kw))


def _one(p, op):
    (sent,) = p.sent[op]
    return sent


def _seeks(cypher):
    return re.findall(r"MATCH \(n:(`(?:[^`]|``)*`|\w+)\) WHERE n\.gxPc = 0 WITH ", cypher)


def test_named_types_seek_each_ones_roots_through_the_parent_count():
    p = _reader(stored=True)
    _top(p, entity_types=["folder", "Table"])
    page, _ = _one(p, "toplevel.page")
    count, _ = _one(p, "toplevel.count")
    for cypher in (page, count):
        assert _seeks(cypher) == ["folder", "Table"], cypher
        assert "MATCH (n:folder) WHERE n.gxPc = 0 WITH n, n.displayName AS name, n.urn AS u RETURN n" in cypher
        assert "<-[" not in cypher and "MATCH (n)" not in cypher, cypher
    assert page.endswith(" WITH n ORDER BY n.displayName ASC, n.urn ASC LIMIT $limit"
                         " RETURN n, n.gxCc as childCount"), page
    assert count.endswith(" } RETURN count(n) as total"), count
    assert "toplevel.labels" not in p.sent                 # the labels are the ones named


def test_with_no_type_named_it_seeks_in_every_label_the_key_holds_but_the_platforms_own():
    p = _reader(stored=True)
    _top(p)
    for op in ("toplevel.page", "toplevel.count"):
        cypher, _ = _one(p, op)
        assert _seeks(cypher) == ["`Table`", "`folder`", "`we``ird`"], cypher
        assert "_GV" not in cypher
    _one(p, "toplevel.labels")                             # read once, for the page and the total


def test_a_search_and_a_cursor_test_the_name_and_the_identity_as_values():
    p = _reader(stored=True)
    _top(p, entity_types=["folder"], search_query="Ab", cursor=_encode_keyset_cursor("m", "u:5"))
    page, params = _one(p, "toplevel.page")
    count, count_params = _one(p, "toplevel.count")
    seek = "MATCH (n:folder) WHERE n.gxPc = 0 WITH n, n.displayName AS name, n.urn AS u WHERE "
    search = "(toLower(toString(name)) CONTAINS $search OR toLower(toString(u)) CONTAINS $search)"
    after = "(name > $cursorName OR (name = $cursorName AND u > $cursorUrn))"
    assert seek + search + " AND " + after + " RETURN n }" in page, page
    assert seek + search + " RETURN n }" in count, count  # the total takes no cursor
    assert "n.displayName >" not in page and "n.displayName =" not in page
    assert params == {"limit": 11, "search": "ab", "cursorName": "m", "cursorUrn": "u:5"}
    assert count_params == {"search": "ab"}


def test_a_descending_page_and_a_cursor_minted_before_it_carried_the_urn():
    p = _reader(stored=True)
    _top(p, entity_types=["folder"], sort_direction="desc", cursor=_encode_keyset_cursor("m", "u:5", "desc"))
    page, _ = _one(p, "toplevel.page")
    assert "(name < $cursorName OR (name = $cursorName AND u < $cursorUrn))" in page, page
    assert "ORDER BY n.displayName DESC, n.urn DESC LIMIT $limit" in page
    p = _reader(stored=True)
    _top(p, entity_types=["folder"], cursor="m")           # the name only
    page, params = _one(p, "toplevel.page")
    assert "WITH n, n.displayName AS name, n.urn AS u WHERE name > $cursorName RETURN n }" in page, page
    assert "cursorUrn" not in params


def test_without_child_counts_none_is_read():
    p = _reader(stored=True)
    _top(p, entity_types=["folder"], include_child_count=False)
    page, _ = _one(p, "toplevel.page")
    assert page.endswith(" RETURN n, 0 as childCount") and "gxCc" not in page, page


def test_a_key_that_holds_no_label_of_its_own_holds_no_top_level():
    p = _reader(stored=True, labels=["_GVHelperMeta"])
    res = _top(p)
    assert (res.nodes, res.total_count, res.has_more) == ([], 0, False)
    assert set(p.sent) == {"toplevel.labels"}


def test_a_total_the_caller_knows_is_not_counted_again():
    p = _reader(stored=True)
    _top(p, entity_types=["folder"], known_total_count=7)
    assert "toplevel.count" not in p.sent


@pytest.mark.parametrize("types", [None, ["folder"]])
def test_untrusted_it_walks_each_nodes_parents_as_before(types):
    p = _reader(stored=False)
    _top(p, entity_types=types)
    for op in ("toplevel.page", "toplevel.count"):
        cypher, _ = _one(p, op)
        assert "NOT (n)<-[:CONTAINS]-()" in cypher and "gxPc" not in cypher, cypher
    assert "toplevel.labels" not in p.sent


def test_untrusted_with_no_type_named_the_platforms_own_nodes_are_left_out():
    """Every node was a candidate, a stamp or a projection's meta too: with no parent, it counted in
    the total and, past the last named entity, took a page's place it could not be shown in (it has
    no urn). The labels a read names are entities'."""
    p = _reader(stored=False)
    _top(p)
    for op in ("toplevel.page", "toplevel.count"):
        cypher, _ = _one(p, op)
        assert cypher.startswith("MATCH (n) WHERE ") and not_derived_clause("n") in cypher, cypher
    p = _reader(stored=False)
    _top(p, entity_types=["folder"])
    assert not_derived_clause("n") not in _one(p, "toplevel.page")[0]


def test_the_index_is_read_on_the_master():
    """A replica may run an engine whose indexes lost their zeros, or have loaded the master's
    RDB on one: only the master's version was read."""
    p = _reader(stored=True)
    _top(p)
    assert p.sent_to == {"toplevel.labels": ["auto"], "toplevel.page": ["master"], "toplevel.count": ["master"]}


def _walks(cypher):
    return re.findall(r"MATCH \(n:(`(?:[^`]|``)*`|\w+)\) WHERE NOT \(n\)<-\[:CONTAINS\]-\(\) WITH ", cypher)


@pytest.mark.parametrize("version", [None, 41803, 41811, 42006, 42201, 60201])
@pytest.mark.parametrize("types", [None, ["folder", "Table"]])
def test_where_the_engine_loses_index_zeros_each_labels_roots_are_found_walking_parents(
        version, types, monkeypatch):
    """Label by label (no node of another label is read), the search and the cursor as values, the
    child counts the stored ones; read wherever reads go, and counted."""
    from backend.app.jobs import metrics

    counted = []
    monkeypatch.setattr(metrics, "increment", lambda name, value=1.0, **labels: counted.append((name, labels)))
    p = _reader(stored=True, version=version)
    _top(p, entity_types=types, search_query="Ab", cursor=_encode_keyset_cursor("m", "u:5"))
    page, _ = _one(p, "toplevel.page")
    count, _ = _one(p, "toplevel.count")
    labels = ["folder", "Table"] if types else ["`Table`", "`folder`", "`we``ird`"]
    for cypher in (page, count):
        assert _walks(cypher) == labels and "gxPc" not in cypher and "_GV" not in cypher, cypher
    search = "(toLower(toString(name)) CONTAINS $search OR toLower(toString(u)) CONTAINS $search)"
    after = "(name > $cursorName OR (name = $cursorName AND u > $cursorUrn))"
    assert (f"WITH n, n.displayName AS name, n.urn AS u WHERE {search} AND {after} RETURN n" in page), page
    assert page.endswith(" RETURN n, n.gxCc as childCount"), page
    assert p.sent_to["toplevel.page"] == p.sent_to["toplevel.count"] == ["auto"]
    reason = "unknown" if version is None else "unverified"
    assert counted == [("falkordb_roots_read_live_total", {"reason": reason})]


def test_a_key_whose_helpers_are_not_trusted_counts_no_such_read(monkeypatch):
    from backend.app.jobs import metrics

    counted = []
    monkeypatch.setattr(metrics, "increment", lambda name, value=1.0, **labels: counted.append(name))
    _top(_reader(stored=False, version=None))
    assert "falkordb_roots_read_live_total" not in counted
