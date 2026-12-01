"""Writes under a MAPPED node identity land on the node, never beside it.

On a source whose identity is mapped (to ``id``…), a node the aggregation's
identity stamp has not reached carries only that property. Every FalkorDB
write keys nodes on ``urn`` (a MERGE cannot key on an expression), so writing
such a node by its identity MERGEd a duplicate beside it, and drawing an edge
to it MATCHed nothing — reporting success either way. The writes now stamp the
nodes they address first (``stamp_identity_for``, the conformance stamp scoped
to them), and their urn-keyed Cypher then lands on the original. A source keyed
by ``urn`` sends nothing new. Against a real engine:
``integration/test_mapped_identity_reads_live.py``.
"""
import pytest

from backend.common.models.graph import GraphEdge, GraphNode
from backend.tests.test_canvas_reads_identity import _Result, _recording_provider
from backend.tests.test_falkordb_trace_structural import _run

_EDGE = GraphEdge(id="e1", sourceUrn="u1", targetUrn="u2", edgeType="FLOWS")
_NODE = GraphNode(urn="n1", entityType="Col", displayName="n1")
_HAS = GraphEdge(id="h1", sourceUrn="p1", targetUrn="n1", edgeType="HAS")

_WRITES = {
    "create_edge": (lambda p: p.create_edge(_EDGE), ["u1", "u2"], "MATCH (a {urn: $src})"),
    "create_node": (lambda p: p.create_node(_NODE, _HAS), ["p1"], "MATCH (a {urn: $src})"),
    "save": (lambda p: p.save_custom_graph([_NODE], [_EDGE]), ["n1", "u1", "u2"], "MERGE (n:"),
}

_STAMP = "SET n.`urn` = CASE WHEN"


def _stamps(rec):
    return [i for i, q in enumerate(rec) if _STAMP in q]


@pytest.mark.parametrize("name", list(_WRITES))
def test_a_mapped_write_stamps_the_nodes_it_addresses_first(name):
    call, addressed, keyed_write = _WRITES[name]
    p, rec = _recording_provider("id")
    seen = []
    orig = p._query

    async def rw(cypher, params=None, **kw):
        if _STAMP in cypher:
            seen.extend(params["ids"])
        return await orig(cypher, params=params, **kw)

    p._query = rw
    _run(call(p))
    stamps = _stamps(rec)
    assert stamps, rec
    assert rec[stamps[0]].startswith("RW MATCH (n:Col) WHERE n.`id` IN $ids AND (")
    assert sorted(set(seen)) == sorted(addressed)
    write = next(i for i, q in enumerate(rec) if keyed_write in q)
    assert max(stamps) < write                     # stamped, then written on urn as before


@pytest.mark.parametrize("name", list(_WRITES))
def test_a_write_keyed_on_urn_sends_no_stamp(name):
    p, rec = _recording_provider()
    _run(_WRITES[name][0](p))
    assert not _stamps(rec)


def test_identities_no_node_carries_are_not_scanned_for():
    p, rec = _recording_provider("id")

    async def buckets(urns):
        return [("", list(urns))]               # under no label: no node has these

    p._label_buckets = buckets
    assert _run(p.stamp_identity_for(["new1", "new2"], source_writable=True)) == 0
    assert not _stamps(rec)


@pytest.mark.parametrize("writable, stamped", [(False, False), (True, True)])
def test_behind_a_dedicated_projection_only_a_write_to_the_source_stamps_it(writable, stamped):
    p, rec = _recording_provider("id", projection_mode="dedicated")
    _run(p.stamp_identity_for(["u1"], source_writable=writable))
    assert bool(_stamps(rec)) is stamped


def test_a_failed_stamp_never_fails_the_write():
    p, rec = _recording_provider("id")
    orig = p._query

    async def rw(cypher, params=None, **kw):
        if _STAMP in cypher:
            raise RuntimeError("busy")
        return await orig(cypher, params=params, **kw)

    p._query = rw
    _run(p.create_edge(_EDGE))
    assert any("MATCH (a {urn: $src})" in q for q in rec)


def test_the_scoped_stamp_sets_what_the_full_stamp_sets():
    """One rule for both: fill a missing urn (or re-point one this stamp wrote
    from another property), with its provenance; the same for the name."""
    p, rec = _recording_provider("id")
    full = []

    async def rw(cypher, params=None, **kw):
        full.append(cypher)
        return _Result([])

    async def max_id(cypher, params=None, **kw):
        return _Result([[0]])

    q = _recording_provider("id")[0]
    q._query, q._ro_query = rw, max_id
    _run(q.stamp_identity_urns())
    _run(p.stamp_identity_for(["u1"], source_writable=True))
    scoped = rec[_stamps(rec)[0]]
    assert full and full[0].split(" SET ", 1)[1] == scoped.split(" SET ", 1)[1]
