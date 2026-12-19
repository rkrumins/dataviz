"""A child count read live counts children, not the relationships that reach them (R7.1).

Two containment relationships between the same two entities — two containment types, or two
spellings of one, or parallel copies — are one child: the board helpers count it once (R6.2c), the
board lists it once (``storeIndex``), and so must every read that counts children live, or a
container shows a "+1 more" that no page can fill. Each such statement says so: ``count(DISTINCT
…)``, never a count of matched rows or a list of matched paths, whichever FalkorDB runs it (4.22
already merges an unnamed relationship's parallel copies in some forms; a filter on ``type()`` and a
pattern comprehension count every copy). The Postgres reader, which serves a draft or a past
version, counts each child once too.
"""
import asyncio
import re

import pytest

from backend.app.services.versioning.service import GraphVersioningService
from backend.common.models.graph import ChildrenBatchParent, NodeQuery
from backend.tests.test_canvas_reads_identity import _recording_provider
from backend.tests.test_falkordb_trace_structural import _Result, _run

# Every read that counts a node's children live, and a call that makes it.
_COUNTING = {
    "get_node": lambda p: p.get_node("u1"),
    "get_nodes by urns": lambda p: p.get_nodes(NodeQuery(urns=["u1", "u2"], include_child_count=True)),
    "get_nodes by types": lambda p: p.get_nodes(NodeQuery(entity_types=["Col"], include_child_count=True)),
    "get_nodes by a search": lambda p: p.get_nodes(NodeQuery(search_query="x", include_child_count=True)),
    "get_children": lambda p: p.get_children("p1", edge_types=["HAS"]),
    "get_children_with_edges": lambda p: p.get_children_with_edges("p1", ["HAS"], ["FLOWS"]),
    "get_children_batch": lambda p: p.get_children_batch([ChildrenBatchParent(urn="p1", offset=0)], ["HAS"], ["FLOWS"]),
    "get_top_level_or_orphan_nodes": lambda p: p.get_top_level_or_orphan_nodes(limit=10, include_child_count=True),
    "get_nodes_batch": lambda p: p.get_nodes_batch(["u1", "u2"]),
}

# A count of rows or of matched paths, where children are counted.
_PER_RELATIONSHIP = re.compile(r"count\((?!DISTINCT )(?:child|gc)\)|size\(\[\([a-z]+\)-\[")


def _types_stored_page(p):
    """A large type's page in the order the store keeps it (the Types tab): the type holds some."""
    ro = p._ro_query

    async def counted_type(cypher, params=None, **kw):
        if cypher.endswith("RETURN count(n)"):
            await ro(cypher, params, **kw)
            return _Result([[3]])
        return await ro(cypher, params, **kw)

    p._ro_query = counted_type
    return p._stored_page(NodeQuery(entity_types=["Col"], include_child_count=True), "Col")


_COUNTING["a type's page in stored order"] = _types_stored_page


@pytest.mark.parametrize("name", sorted(_COUNTING))
def test_each_live_child_count_counts_distinct_children(name):
    p, rec = _recording_provider()
    _run(_COUNTING[name](p))
    counted = [c for c in rec if ("(child)" in c or "(gc)" in c) and ("count(" in c or "size([" in c)]
    assert counted, f"{name}: no statement counted children live: {rec}"
    for c in counted:
        assert not _PER_RELATIONSHIP.search(c), c
        assert re.search(r"count\(DISTINCT [a-z]+\)", c), c


class _Svc(GraphVersioningService):
    """The Postgres reader's counting alone: the page's incident relationships, given."""

    def __init__(self, edges):
        self._edges = edges

    async def _draft_heads(self, s, graph_id, branch_id, as_of_seq):
        return None          # the version log's count (a draft its heads answer: draft_heads.child_counts)

    async def _incident_live_edges(self, s, graph_id, branch_id, ids, as_of_seq):
        return {eid: p for eid, p in self._edges.items()
                if p["sourceEntityId"] in ids or p["targetEntityId"] in ids}


def _rel(source, target, edge_type="CONTAINS"):
    return {"sourceEntityId": source, "targetEntityId": target, "edgeType": edge_type}


def test_the_postgres_reader_counts_a_child_held_twice_once():
    svc = _Svc({
        "e1": _rel("D", "P"), "e2": _rel("D", "P", "HOLDS"),          # P, under two containment types
        "e3": _rel("P", "C1"), "e4": _rel("P", "C1", "holds"), "e5": _rel("P", "C2"),
        "e6": _rel("C2", "C2"),                                        # C2 holds itself: its own child
        "e7": _rel("P", "C2", "FLOWS_TO"),                             # not containment
    })
    nodes = [{"entityId": e, "properties": {}} for e in ("D", "P", "C1", "C2")]
    asyncio.run(svc._attach_child_counts(None, "g", "b", nodes, {"CONTAINS", "HOLDS"}, None))
    assert {n["entityId"]: n["childCount"] for n in nodes} == {"D": 1, "P": 2, "C1": 0, "C2": 1}
