"""The classic trace (``/trace/v2``) and its drill-down under a MAPPED node identity.

The Graph and Hierarchy canvases trace through ``trace_at_level``; its drill-
down (``/trace/expand``) through ``expand_aggregated``. Both found the focus,
the anchor at a level and the children of an expanded pair by ``{urn: $x}``
and read ``x.urn`` back — so on a source whose identity is mapped (to ``id``…)
a node the aggregation's identity stamp has not reached could not be traced or
drilled into. The closure's fix (``test_trace_closure_identity.py``) applied:
a source keyed by ``urn`` runs BYTE-IDENTICAL Cypher, a mapped one anchors (an
index-seekable OR) and returns the mapped identity, and each request runs
under one identity while the shared provider is re-pointed for others.
"""
import pytest

from backend.app.services.context_engine import ContextEngine
from backend.app.services.node_identity import ResolvedNodeIdentity
from backend.common.models.graph import ExpandRequest, TraceRequest
from backend.tests.test_canvas_reads_identity import _Result, _labeled, _recording_provider, _unmapped
from backend.tests.test_falkordb_trace_structural import _run

_CALLS = {
    "root_anchor": lambda p: p._resolve_root_anchor("u1", ["HAS"]),
    "root_anchor_labeled": _labeled(lambda p: p._resolve_root_anchor("u1", ["HAS"])),
    "anchor_at_level": lambda p: p._resolve_anchor_at_level("u1", 1, ["HAS"]),
    "anchor_at_level_labeled": _labeled(lambda p: p._resolve_anchor_at_level("u1", 1, ["HAS"])),
    "has_aggregated": lambda p: p._has_aggregated_at_level("u1", 1, ["FLOWS"]),
    "has_aggregated_labeled": _labeled(lambda p: p._has_aggregated_at_level("u1", 1, ["FLOWS"])),
    "ancestor_with_lineage": lambda p: p._find_ancestor_with_lineage("u1", 0, ["HAS"], ["FLOWS"]),
    "ancestor_with_lineage_labeled": _labeled(
        lambda p: p._find_ancestor_with_lineage("u1", 0, ["HAS"], ["FLOWS"])),
    "children_pair": lambda p: p._collect_children_pair("s1", "t1", ["HAS"], 10),
    "children_pair_drill": lambda p: p._collect_children_pair("s1", "t1", ["HAS"], 10, drill_anchor="t1"),
    "descendants_pair": lambda p: p._collect_descendants_pair_at_level("s1", "t1", 1, ["HAS"], 10),
    "descendants_pair_flat": lambda p: p._collect_descendants_pair_at_level("s1", "t1", 1, [], 10),
    "descendants_pair_drill": lambda p: p._collect_descendants_pair_at_level(
        "s1", "t1", 1, ["HAS"], 10, drill_anchor="s1"),
    "level_and_subtree_untyped": lambda p: p._collect_level_and_subtree(
        "s1", "t1", 7, [], 10, drilled_is_source=False),
    # With the urn->label cache warm, every single-node anchor seeks its label.
    "children_pair_labeled": _labeled(lambda p: p._collect_children_pair("s1", "t1", ["HAS"], 10)),
    "children_pair_drill_labeled": _labeled(
        lambda p: p._collect_children_pair("s1", "t1", ["HAS"], 10, drill_anchor="t1")),
    "descendants_pair_labeled": _labeled(
        lambda p: p._collect_descendants_pair_at_level("s1", "t1", 1, ["HAS"], 10)),
    "level_and_subtree_labeled": _labeled(lambda p: p._collect_level_and_subtree(
        "s1", "t1", 1, ["HAS"], 10, drilled_is_source=True)),
}

# Captured from these reads BEFORE the identity work; no difference intended.
_GOLDEN_CONFORMING = {'ancestor_with_lineage': ['MATCH (a {urn: $anchor})<-[c:HAS*1..10]-(parent) WHERE '
                           'labels(parent)[0] IN $types WITH parent, length(c) AS depth ORDER BY '
                           'depth ASC LIMIT 5 WITH parent, depth WHERE '
                           '(parent)-[:AGGREGATED|FLOWS]-() RETURN parent.urn AS urn ORDER BY '
                           'depth ASC LIMIT 1'],
 'ancestor_with_lineage_labeled': ['MATCH (a:Tbl {urn: $anchor})<-[c:HAS*1..10]-(parent) WHERE '
                                   'labels(parent)[0] IN $types WITH parent, length(c) AS depth '
                                   'ORDER BY depth ASC LIMIT 5 WITH parent, depth WHERE '
                                   '(parent)-[:AGGREGATED|FLOWS]-() RETURN parent.urn AS urn ORDER '
                                   'BY depth ASC LIMIT 1'],
 'anchor_at_level': ['CALL db.labels() YIELD label RETURN label',
                     'MATCH (n:Col) WHERE n.urn IN $urns RETURN n.urn AS u',
                     'MATCH (child:Col) WHERE child.urn IN $urns OPTIONAL MATCH path = '
                     '(child)<-[:HAS*1..16]-(a) WITH child.urn AS u,      [n IN nodes(path)[1..] | '
                     'n.urn] AS chain_candidate,      coalesce(length(path), 0) AS plen ORDER BY '
                     'u, plen DESC WITH u, collect(chain_candidate) AS candidates RETURN u, '
                     'coalesce(candidates[0], []) AS chain',
                     'MATCH (focus {urn: $urn}) OPTIONAL MATCH path = (focus)<-[c:HAS*0..10]-(anc) '
                     'WHERE labels(anc)[0] IN $types RETURN coalesce(anc.urn, focus.urn) AS '
                     'anchorUrn ORDER BY length(path) ASC LIMIT 1'],
 'anchor_at_level_labeled': ['CALL db.labels() YIELD label RETURN label',
                             'MATCH (n:Col) WHERE n.urn IN $urns RETURN n.urn AS u',
                             'MATCH (child:Col) WHERE child.urn IN $urns OPTIONAL MATCH path = '
                             '(child)<-[:HAS*1..16]-(a) WITH child.urn AS u,      [n IN '
                             'nodes(path)[1..] | n.urn] AS chain_candidate,      '
                             'coalesce(length(path), 0) AS plen ORDER BY u, plen DESC WITH u, '
                             'collect(chain_candidate) AS candidates RETURN u, '
                             'coalesce(candidates[0], []) AS chain',
                             'MATCH (focus:Tbl {urn: $urn}) OPTIONAL MATCH path = '
                             '(focus)<-[c:HAS*0..10]-(anc) WHERE labels(anc)[0] IN $types RETURN '
                             'coalesce(anc.urn, focus.urn) AS anchorUrn ORDER BY length(path) ASC '
                             'LIMIT 1'],
 'children_pair': ['MATCH (a {urn: $source})-[c]->(child) WHERE type(c) IN $ctypes WITH DISTINCT '
                   "child.urn AS urn LIMIT $limit RETURN 's' AS side, collect(urn) AS urns UNION "
                   'MATCH (b {urn: $target})-[c]->(child) WHERE type(c) IN $ctypes WITH DISTINCT '
                   "child.urn AS urn LIMIT $limit RETURN 't' AS side, collect(urn) AS urns"],
 'children_pair_drill': ['MATCH (a {urn: $drill})-[c]->(child) WHERE type(c) IN $ctypes WITH '
                         "DISTINCT child.urn AS urn LIMIT $limit RETURN 'd' AS side, collect(urn) "
                         "AS urns UNION MATCH (b {urn: $partner}) RETURN 'p' AS side, [b.urn] AS "
                         'urns UNION MATCH (b {urn: $partner})-[c*1..10]->(sub) WHERE ALL(rel IN c '
                         'WHERE type(rel) IN $ctypes) WITH DISTINCT sub.urn AS urn LIMIT $limit '
                         "RETURN 'p' AS side, collect(urn) AS urns"],
 'descendants_pair': ["MATCH (a {urn: $source}) WHERE labels(a)[0] IN $types RETURN 's' AS side, "
                      '[a.urn] AS urns UNION MATCH (a {urn: $source})-[c*1..10]->(child) WHERE '
                      'ALL(rel IN c WHERE type(rel) IN $ctypes)   AND labels(child)[0] IN $types '
                      "WITH DISTINCT child.urn AS urn LIMIT $limit RETURN 's' AS side, "
                      'collect(urn) AS urns UNION MATCH (b {urn: $target}) WHERE labels(b)[0] IN '
                      "$types RETURN 't' AS side, [b.urn] AS urns UNION MATCH (b {urn: "
                      '$target})-[c*1..10]->(child) WHERE ALL(rel IN c WHERE type(rel) IN '
                      '$ctypes)   AND labels(child)[0] IN $types WITH DISTINCT child.urn AS urn '
                      "LIMIT $limit RETURN 't' AS side, collect(urn) AS urns"],
 'descendants_pair_drill': ["MATCH (a {urn: $drill}) WHERE labels(a)[0] IN $types RETURN 'd' AS "
                            'side, [a.urn] AS urns UNION MATCH (a {urn: '
                            '$drill})-[c*1..10]->(child) WHERE ALL(rel IN c WHERE type(rel) IN '
                            '$ctypes)   AND labels(child)[0] IN $types WITH DISTINCT child.urn AS '
                            "urn LIMIT $limit RETURN 'd' AS side, collect(urn) AS urns UNION MATCH "
                            "(b {urn: $partner}) RETURN 'p' AS side, [b.urn] AS urns UNION MATCH "
                            '(b {urn: $partner})-[c*1..10]->(sub) WHERE ALL(rel IN c WHERE '
                            'type(rel) IN $ctypes) WITH DISTINCT sub.urn AS urn LIMIT $limit '
                            "RETURN 'p' AS side, collect(urn) AS urns"],
 'descendants_pair_flat': ["MATCH (a {urn: $source}) WHERE labels(a)[0] IN $types RETURN 's' AS "
                           'side, [a.urn] AS urns UNION MATCH (b {urn: $target}) WHERE '
                           "labels(b)[0] IN $types RETURN 't' AS side, [b.urn] AS urns"],
 'has_aggregated': ['PROJ MATCH (a {urn: $anchor})-[r:AGGREGATED|FLOWS]-(peer) WHERE '
                    'labels(peer)[0] IN $types RETURN 1 LIMIT 1'],
 'has_aggregated_labeled': ['PROJ MATCH (a:Tbl {urn: $anchor})-[r:AGGREGATED|FLOWS]-(peer) WHERE '
                            'labels(peer)[0] IN $types RETURN 1 LIMIT 1'],
 'level_and_subtree_untyped': ["MATCH (a {urn: $drill}) RETURN 'd' AS side, [a.urn] AS urns UNION "
                               "MATCH (b {urn: $partner}) RETURN 'p' AS side, [b.urn] AS urns"],
 'root_anchor': ['MATCH (focus {urn: $urn}) OPTIONAL MATCH (focus)<-[c:HAS*1..10]-(anc) WITH '
                 'focus, anc, size(c) AS depth ORDER BY depth DESC LIMIT 1 RETURN '
                 'COALESCE(anc.urn, focus.urn) AS urn,        COALESCE(anc.level, focus.level, -1) '
                 'AS level'],
 'root_anchor_labeled': ['MATCH (focus:Tbl {urn: $urn}) OPTIONAL MATCH '
                         '(focus)<-[c:HAS*1..10]-(anc) WITH focus, anc, size(c) AS depth ORDER BY '
                         'depth DESC LIMIT 1 RETURN COALESCE(anc.urn, focus.urn) AS urn,        '
                         'COALESCE(anc.level, focus.level, -1) AS level']}


# Deliberately NOT historical: these variable-length containment walks filtered
# ``ALL(rel IN c WHERE type(rel) IN $ctypes)``, which FalkorDB v4.18 rejects
# ("expected List or Null but was Edge") whenever the walk has rows — every
# level drill failed, keyed by urn or not. They name the types in the pattern.
_GOLDEN_CONFORMING.update({'children_pair_drill': ['MATCH (a {urn: $drill})-[c]->(child) WHERE type(c) IN $ctypes WITH '
                         "DISTINCT child.urn AS urn LIMIT $limit RETURN 'd' AS side, collect(urn) "
                         "AS urns UNION MATCH (b {urn: $partner}) RETURN 'p' AS side, [b.urn] AS "
                         'urns UNION MATCH (b {urn: $partner})-[c:HAS*1..10]->(sub) WITH DISTINCT '
                         "sub.urn AS urn LIMIT $limit RETURN 'p' AS side, collect(urn) AS urns"],
 'descendants_pair': ["MATCH (a {urn: $source}) WHERE labels(a)[0] IN $types RETURN 's' AS side, "
                      '[a.urn] AS urns UNION MATCH (a {urn: $source})-[c:HAS*1..10]->(child) WHERE '
                      'labels(child)[0] IN $types WITH DISTINCT child.urn AS urn LIMIT $limit '
                      "RETURN 's' AS side, collect(urn) AS urns UNION MATCH (b {urn: $target}) "
                      "WHERE labels(b)[0] IN $types RETURN 't' AS side, [b.urn] AS urns UNION "
                      'MATCH (b {urn: $target})-[c:HAS*1..10]->(child) WHERE labels(child)[0] IN '
                      "$types WITH DISTINCT child.urn AS urn LIMIT $limit RETURN 't' AS side, "
                      'collect(urn) AS urns'],
 'descendants_pair_drill': ["MATCH (a {urn: $drill}) WHERE labels(a)[0] IN $types RETURN 'd' AS "
                            'side, [a.urn] AS urns UNION MATCH (a {urn: '
                            '$drill})-[c:HAS*1..10]->(child) WHERE labels(child)[0] IN $types WITH '
                            "DISTINCT child.urn AS urn LIMIT $limit RETURN 'd' AS side, "
                            "collect(urn) AS urns UNION MATCH (b {urn: $partner}) RETURN 'p' AS "
                            'side, [b.urn] AS urns UNION MATCH (b {urn: '
                            '$partner})-[c:HAS*1..10]->(sub) WITH DISTINCT sub.urn AS urn LIMIT '
                            "$limit RETURN 'p' AS side, collect(urn) AS urns"]})

# Deliberately NOT historical either: the root anchor read its depth with
# ``size(c)`` over a variable-length relationship, which FalkorDB v4.18 types as
# a Path there and rejects whenever an ancestor exists — every level-0 trace
# fell back to the per-level anchor. ``length(c)`` reads the same depth.
_GOLDEN_CONFORMING.update({'root_anchor': ['MATCH (focus {urn: $urn}) OPTIONAL MATCH (focus)<-[c:HAS*1..10]-(anc) WITH '
                 'focus, anc, length(c) AS depth ORDER BY depth DESC LIMIT 1 RETURN '
                 'COALESCE(anc.urn, focus.urn) AS urn,        COALESCE(anc.level, focus.level, -1) '
                 'AS level'],
 'root_anchor_labeled': ['MATCH (focus:Tbl {urn: $urn}) OPTIONAL MATCH '
                         '(focus)<-[c:HAS*1..10]-(anc) WITH focus, anc, length(c) AS depth ORDER '
                         'BY depth DESC LIMIT 1 RETURN COALESCE(anc.urn, focus.urn) AS urn,        '
                         'COALESCE(anc.level, focus.level, -1) AS level']})

# New with the label-qualified anchors (no historical form: the anchors were always
# bare, and so scanned every node). With no cached label they stay bare, as above.
_GOLDEN_CONFORMING.update({'children_pair_drill_labeled': ['MATCH (a:Tbl {urn: $drill})-[c]->(child) WHERE type(c) IN '
                                 "$ctypes WITH DISTINCT child.urn AS urn LIMIT $limit RETURN 'd' "
                                 'AS side, collect(urn) AS urns UNION MATCH (b:Tbl {urn: '
                                 "$partner}) RETURN 'p' AS side, [b.urn] AS urns UNION MATCH "
                                 '(b:Tbl {urn: $partner})-[c:HAS*1..10]->(sub) WITH DISTINCT '
                                 "sub.urn AS urn LIMIT $limit RETURN 'p' AS side, collect(urn) AS "
                                 'urns'],
 'children_pair_labeled': ['MATCH (a:Tbl {urn: $source})-[c]->(child) WHERE type(c) IN $ctypes '
                           "WITH DISTINCT child.urn AS urn LIMIT $limit RETURN 's' AS side, "
                           'collect(urn) AS urns UNION MATCH (b:Tbl {urn: $target})-[c]->(child) '
                           'WHERE type(c) IN $ctypes WITH DISTINCT child.urn AS urn LIMIT $limit '
                           "RETURN 't' AS side, collect(urn) AS urns"],
 'descendants_pair_labeled': ['MATCH (a:Tbl {urn: $source}) WHERE labels(a)[0] IN $types RETURN '
                              "'s' AS side, [a.urn] AS urns UNION MATCH (a:Tbl {urn: "
                              '$source})-[c:HAS*1..10]->(child) WHERE labels(child)[0] IN $types '
                              "WITH DISTINCT child.urn AS urn LIMIT $limit RETURN 's' AS side, "
                              'collect(urn) AS urns UNION MATCH (b:Tbl {urn: $target}) WHERE '
                              "labels(b)[0] IN $types RETURN 't' AS side, [b.urn] AS urns UNION "
                              'MATCH (b:Tbl {urn: $target})-[c:HAS*1..10]->(child) WHERE '
                              'labels(child)[0] IN $types WITH DISTINCT child.urn AS urn LIMIT '
                              "$limit RETURN 't' AS side, collect(urn) AS urns"],
 'level_and_subtree_labeled': ['MATCH (a:Tbl {urn: $drill}) WHERE labels(a)[0] IN $types RETURN '
                               "'d' AS side, [a.urn] AS urns UNION MATCH (a:Tbl {urn: "
                               '$drill})-[c:HAS*1..10]->(child) WHERE labels(child)[0] IN $types '
                               "WITH DISTINCT child.urn AS urn LIMIT $limit RETURN 'd' AS side, "
                               'collect(urn) AS urns UNION MATCH (b:Tbl {urn: $partner}) RETURN '
                               "'p' AS side, [b.urn] AS urns UNION MATCH (b:Tbl {urn: "
                               '$partner})-[c:HAS*1..10]->(sub) WITH DISTINCT sub.urn AS urn LIMIT '
                               "$limit RETURN 'p' AS side, collect(urn) AS urns"]})

@pytest.mark.parametrize("name", list(_CALLS))
def test_a_conforming_source_runs_the_historical_cypher_byte_for_byte(name):
    p, rec = _recording_provider()
    _run(_CALLS[name](p))
    assert rec == _GOLDEN_CONFORMING[name]


@pytest.mark.parametrize("name", list(_CALLS))
def test_a_mapped_source_anchors_and_reads_the_mapped_identity_everywhere(name):
    p, rec = _recording_provider("id")
    _run(_CALLS[name](p))
    assert rec
    for q in rec:
        if q.startswith("CALL db.labels"):
            continue
        assert not _unmapped(q), q


def test_a_dedicated_projection_is_probed_by_urn():
    """The has-lineage probe reads the projection, whose dedicated copies are
    keyed by ``urn``."""
    p, rec = _recording_provider("id", projection_mode="dedicated")
    _run(_CALLS["has_aggregated"](p))
    assert rec == _GOLDEN_CONFORMING["has_aggregated"]


def test_a_drill_returns_unstamped_children_and_drops_only_those_with_no_identity():
    p, _ = _recording_provider("id")

    async def ro(cypher, params=None, timeout=None, **kw):
        return _Result([["s", ["c1", None, 7]], ["t", []]])

    p._ro_query = ro
    s_urns, t_urns = _run(p._collect_children_pair("s1", "t1", ["HAS"], 10))
    assert sorted(s_urns) == ["7", "c1"]          # as the client holds it: text
    assert t_urns == ["t1"]                         # a childless side is the anchor itself


class _Repointed(Exception):
    pass


def test_a_trace_keeps_its_identity_while_the_shared_provider_is_repointed():
    p, _ = _recording_provider("id")
    seen = []

    async def get_node(urn):
        p.set_node_identity(None, None)              # another source's request, meanwhile
        seen.append(p._identity_property())
        raise _Repointed

    p.get_node = get_node
    with pytest.raises(_Repointed):
        _run(p.trace_at_level("u1", level=1, upstream_depth=1, downstream_depth=1,
                              lineage_edge_types=["FLOWS"], containment_edge_types=["HAS"],
                              max_nodes=100, timeout_ms=5000))
    assert seen == ["id"]


def test_a_drill_keeps_its_identity_while_the_shared_provider_is_repointed():
    p, _ = _recording_provider("id")
    seen = []

    async def stamps(s, t):
        p.set_node_identity(None, None)
        seen.append(p._identity_property())
        return None

    async def collect(*a, **kw):
        seen.append(p._identity_property())
        raise _Repointed

    p._edge_depth_stamps = stamps
    p._collect_descendants_pair_at_level = collect
    _run(p.expand_aggregated("s1", "t1", next_level=1, lineage_edge_types=["FLOWS"],
                             containment_edge_types=["HAS"], max_nodes=100, timeout_ms=5000))
    assert seen == ["id", "id"]


class _Ontology:
    lineage_edge_types = ["FLOWS"]
    containment_edge_types = ["HAS"]
    entity_type_definitions: dict = {}


class _CapturingProvider:
    def __init__(self):
        self.ident = "urn"
        self.seen = []

    def set_node_identity(self, identity_property=None, name_property=None):
        self.ident = identity_property or "urn"

    async def trace_at_level(self, **kwargs):
        self.seen.append(("trace", self.ident))

    async def expand_aggregated(self, **kwargs):
        self.seen.append(("expand", self.ident))


def _engine():
    provider = _CapturingProvider()
    eng = object.__new__(ContextEngine)
    eng.provider = provider
    eng._node_identity = ResolvedNodeIdentity(identity_property="id")

    async def _resolve_ontology():
        provider.set_node_identity(None)    # another source's request re-pointed it meanwhile
        return _Ontology()

    async def _resolve_level(level, urn, ontology):
        return 1

    eng._resolve_ontology = _resolve_ontology
    eng._resolve_level = _resolve_level
    eng._finest_level = lambda ontology: None
    return eng, provider


def test_the_engine_runs_a_trace_under_its_own_requests_identity():
    eng, provider = _engine()
    _run(ContextEngine.trace(eng, TraceRequest.model_validate({"urn": "u1"})))
    assert provider.seen == [("trace", "id")]


def test_the_engine_runs_a_drill_under_its_own_requests_identity():
    eng, provider = _engine()
    _run(ContextEngine.expand_aggregated_edge(
        eng, ExpandRequest.model_validate({"sourceUrn": "s1", "targetUrn": "t1"})))
    assert provider.seen == [("expand", "id")]
