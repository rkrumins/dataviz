"""The canvas's own reads under a MAPPED node identity.

The trace closure's identity bug (see ``test_trace_closure_identity.py``) was
one instance of a provider-wide one: every read keyed nodes on raw ``urn``,
while a source whose identity is mapped (to ``id``…) holds nodes the
aggregation's identity stamp has not reached. On such a source, measured live:
expanding a container with sibling lineage — what the Context View does for
every container — and reading the edges from or around a node raised the same
``GraphEdge`` validation error (a 500); an unstamped container listed no
children; and lineage into an unstamped node simply was not there.

Pinned here, as for the trace: a source keyed by ``urn`` runs BYTE-IDENTICAL
Cypher on every one of these reads, and a mapped source anchors (index-
seekably) and returns the mapped identity on all of them — except the
projection's rollup cells in a DEDICATED projection, whose copies are keyed by
``urn``. Behaviour against a real engine is in
``integration/test_mapped_identity_reads_live.py``.
"""
import re

import pytest

from backend.app.providers.falkordb_provider import FalkorDBProvider, _encode_keyset_cursor
from backend.common.models.graph import ChildrenBatchParent, EdgeQuery
from backend.tests.test_falkordb_trace_structural import _Result, _run

_CHILDREN = [[{"urn": "c1", "displayName": "c1"}, 0, "p1", "HAS", {}],
             [{"urn": "c2", "displayName": "c2"}, 0, "p1", "HAS", {}]]


def _recording_provider(ident=None, projection_mode=None):
    rec = []
    p = FalkorDBProvider(host="x", graph_name="g")
    p._entity_type_levels = {"Tbl": 0, "Col": 1}
    p._redis = None
    p._resolved_containment_types = {"HAS"}
    if ident:
        p._node_identity_property = ident
    if projection_mode:
        p._projection_mode = projection_mode

    async def _noop():
        return None

    async def _top():
        return 5

    p._scan_top = _top

    async def ro(cypher, params=None, timeout=None, **kw):
        rec.append(cypher)
        if "db.labels()" in cypher:
            return _Result([["Col"]])
        if cypher.rstrip().endswith(" AS u"):
            return _Result([[u] for u in (params or {}).get("urns", [])])
        if "collect([c, type(r), properties(r)])" in cypher:
            return _Result([[*_CHILDREN[0], 0]])
        if "count(gc) as childCount" in cypher:
            return _Result(_CHILDREN)
        if cypher.rstrip().endswith("RETURN count(r)"):
            return _Result([[1]])
        return _Result([])

    async def proj(cypher, params=None, timeout=None, **kw):
        rec.append("PROJ " + cypher)
        return _Result([])

    p._ensure_connected = _noop
    p._ro_query = ro
    p._proj_ro_query = proj
    p._get_containment_edge_types = lambda: ["HAS"]
    p._get_lineage_edge_types = lambda: ["FLOWS"]
    return p, rec


def _labeled(fn):
    async def run(p):
        async def lbl(urn):
            return "Tbl"
        p._get_cached_label = lbl
        await fn(p)
    return run


_CALLS = {
    "children.page": lambda p: p.get_children_with_edges("p1", ["HAS"], ["FLOWS"], lineage_scope="page"),
    "children.page_labeled": _labeled(
        lambda p: p.get_children_with_edges("p1", ["HAS"], ["FLOWS"], lineage_scope="page")),
    "children.siblings": _labeled(
        lambda p: p.get_children_with_edges("p1", ["HAS"], ["FLOWS"], lineage_scope="siblings")),
    "children.search_cursor": lambda p: p.get_children_with_edges(
        "p1", ["HAS"], ["FLOWS"], search_query="x", cursor=_encode_keyset_cursor("c0", "c0", "asc")),
    "children.batch": lambda p: p.get_children_batch([ChildrenBatchParent(urn="p1", offset=0)], ["HAS"], ["FLOWS"]),
    "children.batch_siblings": lambda p: p.get_children_batch(
        [ChildrenBatchParent(urn="p1", offset=0)], ["HAS"], ["FLOWS"], lineage_scope="siblings"),
    "edges.source": lambda p: p.get_edges(EdgeQuery(sourceUrns=["u1"], edgeTypes=["FLOWS"])),
    "edges.target": lambda p: p.get_edges(EdgeQuery(targetUrns=["u1"], edgeTypes=["FLOWS"])),
    "edges.pairs": lambda p: p.get_edges(EdgeQuery(sourceUrns=["u1"], targetUrns=["u2"], edgeTypes=["FLOWS"])),
    "edges.any": lambda p: p.get_edges(EdgeQuery(anyUrns=["u1"], edgeTypes=["FLOWS"])),
    "edges.offset": lambda p: p.get_edges(EdgeQuery(sourceUrns=["u1"], targetUrns=["u2"], offset=5)),
    "rel.between": lambda p: p.relationships_between([("u1", "u2")]),
    "rel.at": lambda p: p.relationships_at(["u1"], limit=10),
    "expand.set_out": lambda p: p._expand_aggregated_set(["u1"], {"u1": "Col"}, "outgoing", 1, ["FLOWS"], 10, 1.0),
    "expand.set_in": lambda p: p._expand_aggregated_set(["u1"], {"u1": "Col"}, "incoming", 1, ["FLOWS"], 10, 1.0),
    "sets.raw": lambda p: p._edges_between_sets_once(["u1"], ["u2"], ["FLOWS"], True, 10),
    "sets.agg": lambda p: p._edges_between_sets_once(["u1"], ["u2"], ["FLOWS"], False, 10),
    # The container lines before a source's first aggregation run (nothing
    # stamped yet): synthesised from raw lineage, by source, pair or target.
    "synth.source": lambda p: p._synthesize_raw_lineage_pairs(["u1"], None, ["FLOWS"]),
    "synth.pairs": lambda p: p._synthesize_raw_lineage_pairs(["u1"], ["u2"], ["FLOWS"]),
    "synth.target": lambda p: p._synthesize_raw_lineage_pairs([], ["u9"], ["FLOWS"]),
    "scan.edges": lambda p: _drain(p.scan_edges(page_size=10)),
}


async def _drain(gen):
    async for _ in gen:
        pass

# Captured from these reads BEFORE the identity work; no difference intended.
_GOLDEN_CONFORMING = {'children.page': ['MATCH (p)-[r:HAS]->(c) WHERE p.urn = $parent WITH p, r, c ORDER BY '
                   'c.displayName, c.urn, id(c) SKIP $skip LIMIT $lim OPTIONAL MATCH '
                   '(c)-[rc:HAS]->(gc) RETURN c, count(gc) as childCount, p.urn as parentUrn, '
                   'type(r) as relType, properties(r) as rprops',
                   'CALL db.labels() YIELD label RETURN label',
                   'MATCH (n:Col) WHERE n.urn IN $urns RETURN n.urn AS u',
                   'MATCH (a:Col)-[lr]->(b) WHERE a.urn IN $bucketUrns AND b.urn IN $pageUrns AND '
                   'toUpper(type(lr)) IN $lineageUpper RETURN a.urn, b.urn, type(lr), '
                   'properties(lr)'],
 'children.page_labeled': ['MATCH (p:Tbl)-[r:HAS]->(c) WHERE p.urn = $parent WITH p, r, c ORDER BY '
                           'c.displayName, c.urn, id(c) SKIP $skip LIMIT $lim OPTIONAL MATCH '
                           '(c)-[rc:HAS]->(gc) RETURN c, count(gc) as childCount, p.urn as '
                           'parentUrn, type(r) as relType, properties(r) as rprops',
                           'CALL db.labels() YIELD label RETURN label',
                           'MATCH (n:Col) WHERE n.urn IN $urns RETURN n.urn AS u',
                           'MATCH (a:Col)-[lr]->(b) WHERE a.urn IN $bucketUrns AND b.urn IN '
                           '$pageUrns AND toUpper(type(lr)) IN $lineageUpper RETURN a.urn, b.urn, '
                           'type(lr), properties(lr)'],
 'children.siblings': ['MATCH (p:Tbl)-[r:HAS]->(c) WHERE p.urn = $parent WITH p, r, c ORDER BY '
                       'c.displayName, c.urn, id(c) SKIP $skip LIMIT $lim OPTIONAL MATCH '
                       '(c)-[rc:HAS]->(gc) RETURN c, count(gc) as childCount, p.urn as parentUrn, '
                       'type(r) as relType, properties(r) as rprops',
                       'CALL db.labels() YIELD label RETURN label',
                       'MATCH (n:Col) WHERE n.urn IN $urns RETURN n.urn AS u',
                       'MATCH (p:Tbl) WHERE p.urn = $parent MATCH (a:Col)-[lr]->(b) WHERE a.urn IN '
                       '$bucketUrns AND toUpper(type(lr)) IN $lineageUpper AND (b = p OR '
                       '(p)-[:HAS]->(b)) RETURN a.urn, b.urn, type(lr), properties(lr)',
                       'MATCH (p:Tbl) WHERE p.urn = $parent MATCH (b)-[lr]->(a:Col) WHERE a.urn IN '
                       '$bucketUrns AND toUpper(type(lr)) IN $lineageUpper AND (b = p OR '
                       '(p)-[:HAS]->(b)) RETURN b.urn, a.urn, type(lr), properties(lr)'],
 'children.search_cursor': ['MATCH (p)-[r:HAS]->(c) WHERE p.urn = $parent AND '
                            '(toLower(c.displayName) CONTAINS toLower($searchQuery) OR '
                            'toLower(c.urn) CONTAINS toLower($searchQuery)) AND (c.displayName > '
                            '$cursorName OR (c.displayName = $cursorName AND c.urn > $cursorUrn)) '
                            'WITH p, r, c ORDER BY c.displayName, c.urn, id(c) LIMIT $lim OPTIONAL '
                            'MATCH (c)-[rc:HAS]->(gc) RETURN c, count(gc) as childCount, p.urn as '
                            'parentUrn, type(r) as relType, properties(r) as rprops',
                            'CALL db.labels() YIELD label RETURN label',
                            'MATCH (n:Col) WHERE n.urn IN $urns RETURN n.urn AS u',
                            'MATCH (a:Col)-[lr]->(b) WHERE a.urn IN $bucketUrns AND b.urn IN '
                            '$pageUrns AND toUpper(type(lr)) IN $lineageUpper RETURN a.urn, b.urn, '
                            'type(lr), properties(lr)'],
 'children.batch': ['CALL db.labels() YIELD label RETURN label',
                    'MATCH (n:Col) WHERE n.urn IN $urns RETURN n.urn AS u',
                    'UNWIND $parents AS q CALL { WITH q MATCH (p:Col)-[r:HAS]->(c) WHERE p.urn = '
                    'q.urn AND (q.cn IS NULL OR c.displayName > q.cn OR (q.cu IS NOT NULL AND '
                    'c.displayName = q.cn AND c.urn > q.cu)) WITH r, c ORDER BY c.displayName, '
                    'c.urn, id(c) LIMIT $window RETURN collect([c, type(r), properties(r)]) AS '
                    'page } WITH q, page[q.skip..q.skip + $lim] AS page UNWIND range(0, size(page) '
                    '- 1) AS i WITH q, i, page[i][0] AS c, page[i][1] AS relType, page[i][2] AS '
                    'rprops OPTIONAL MATCH (c)-[:HAS]->(gc) RETURN c, count(gc) AS childCount, '
                    'q.urn AS parentUrn, relType, rprops, i'],
 'children.batch_siblings': ['CALL db.labels() YIELD label RETURN label',
                             'MATCH (n:Col) WHERE n.urn IN $urns RETURN n.urn AS u',
                             'UNWIND $parents AS q CALL { WITH q MATCH (p:Col)-[r:HAS]->(c) WHERE '
                             'p.urn = q.urn AND (q.cn IS NULL OR c.displayName > q.cn OR (q.cu IS '
                             'NOT NULL AND c.displayName = q.cn AND c.urn > q.cu)) WITH r, c ORDER '
                             'BY c.displayName, c.urn, id(c) LIMIT $window RETURN collect([c, '
                             'type(r), properties(r)]) AS page } WITH q, page[q.skip..q.skip + '
                             '$lim] AS page UNWIND range(0, size(page) - 1) AS i WITH q, i, '
                             'page[i][0] AS c, page[i][1] AS relType, page[i][2] AS rprops '
                             'OPTIONAL MATCH (c)-[:HAS]->(gc) RETURN c, count(gc) AS childCount, '
                             'q.urn AS parentUrn, relType, rprops, i',
                             'CALL db.labels() YIELD label RETURN label',
                             'MATCH (n:Col) WHERE n.urn IN $urns RETURN n.urn AS u',
                             'MATCH (a:Col)-[lr]->(b) WHERE a.urn IN $bucketUrns AND '
                             'toUpper(type(lr)) IN $lineageUpper MATCH (p)-[:HAS]->(a) WHERE p.urn '
                             'IN $parentUrns WITH p, a, b, lr WHERE b = p OR (p)-[:HAS]->(b) '
                             'RETURN p.urn AS parent, a.urn AS near, a.urn AS src, b.urn AS tgt, '
                             'type(lr), properties(lr)',
                             'MATCH (b)-[lr]->(a:Col) WHERE a.urn IN $bucketUrns AND '
                             'toUpper(type(lr)) IN $lineageUpper MATCH (p)-[:HAS]->(a) WHERE p.urn '
                             'IN $parentUrns WITH p, a, b, lr WHERE b = p OR (p)-[:HAS]->(b) '
                             'RETURN p.urn AS parent, a.urn AS near, b.urn AS src, a.urn AS tgt, '
                             'type(lr), properties(lr)'],
 'edges.source': ['CALL db.labels() YIELD label RETURN label',
                  'MATCH (n:Col) WHERE n.urn IN $urns RETURN n.urn AS u',
                  'MATCH (a:Col)-[r:FLOWS]->(b) WHERE a.urn IN $anchorUrns RETURN a.urn AS src, '
                  'b.urn AS tgt, type(r) AS relType, properties(r) AS rprops LIMIT $limit'],
 'edges.target': ['CALL db.labels() YIELD label RETURN label',
                  'MATCH (n:Col) WHERE n.urn IN $urns RETURN n.urn AS u',
                  'MATCH (a)-[r:FLOWS]->(b:Col) WHERE b.urn IN $anchorUrns RETURN a.urn AS src, '
                  'b.urn AS tgt, type(r) AS relType, properties(r) AS rprops LIMIT $limit'],
 'edges.pairs': ['CALL db.labels() YIELD label RETURN label',
                 'MATCH (n:Col) WHERE n.urn IN $urns RETURN n.urn AS u',
                 'CALL db.labels() YIELD label RETURN label',
                 'MATCH (n:Col) WHERE n.urn IN $urns RETURN n.urn AS u',
                 'MATCH (a:Col) WHERE a.urn IN $sourceUrns MATCH (b:Col) WHERE b.urn IN '
                 '$targetUrns WITH a, b MATCH (a)-[r:FLOWS]->(b) RETURN a.urn AS src, b.urn AS '
                 'tgt, type(r) AS relType, properties(r) AS rprops LIMIT $limit'],
 'edges.any': ['MATCH (a)-[r:FLOWS]->(b) WHERE (a.urn IN $anyUrns OR b.urn IN $anyUrns) RETURN '
               'a.urn AS src, b.urn AS tgt, type(r) AS relType, properties(r) AS rprops SKIP $skip '
               'LIMIT $limit'],
 'edges.offset': ['MATCH (a)-[r]->(b) WHERE a.urn IN $sourceUrns AND b.urn IN $targetUrns RETURN '
                  'a.urn AS src, b.urn AS tgt, type(r) AS relType, properties(r) AS rprops SKIP '
                  '$skip LIMIT $limit'],
 'rel.between': ['CALL db.labels() YIELD label RETURN label',
                 'MATCH (n:Col) WHERE n.urn IN $urns RETURN n.urn AS u',
                 'UNWIND $_pairs AS _p MATCH (a:Col) WHERE a.urn = _p[0] MATCH (b:Col) WHERE b.urn '
                 '= _p[1] WITH a, b MATCH (a)-[r]->(b) RETURN a.urn, b.urn, type(r), '
                 'properties(r)'],
 'rel.at': ['CALL db.labels() YIELD label RETURN label',
            'MATCH (n:Col) WHERE n.urn IN $urns RETURN n.urn AS u',
            'MATCH (a:Col)-[r]->(b) WHERE a.urn IN $_urns AND NOT toUpper(type(r)) IN $_skip WITH '
            'r LIMIT $_n RETURN count(r)',
            'MATCH (a)-[r]->(b:Col) WHERE b.urn IN $_urns AND NOT toUpper(type(r)) IN $_skip WITH '
            'r LIMIT $_n RETURN count(r)',
            'MATCH (a:Col)-[r]->(b) WHERE a.urn IN $_urns AND NOT toUpper(type(r)) IN $_skip AND '
            'ID(r) > $_after WITH a, b, r ORDER BY ID(r) LIMIT $_page RETURN ID(r), a.urn, b.urn, '
            'type(r), properties(r)',
            'MATCH (a)-[r]->(b:Col) WHERE b.urn IN $_urns AND NOT toUpper(type(r)) IN $_skip AND '
            'ID(r) > $_after WITH a, b, r ORDER BY ID(r) LIMIT $_page RETURN ID(r), a.urn, b.urn, '
            'type(r), properties(r)'],
 'expand.set_out': ["PROJ MATCH (m:_AggMeta {id: 'singleton'}) RETURN m.regime, m.stampVersion, "
                    'm.maxDepth, m.lastMaterializedAt LIMIT 1',
                    'PROJ MATCH (f:Col)-[r:AGGREGATED]->(other) WHERE f.urn IN $frontier AND '
                    'r.sourceLevel = $level AND r.targetLevel = $level AND (r.sourceEdgeTypes IS '
                    'NULL OR any(et IN r.sourceEdgeTypes WHERE et IN $ltypes)) WITH f.urn AS '
                    'sourceUrn, other.urn AS targetUrn, id(r) AS edgeId, type(r) AS edgeType, '
                    'COALESCE(r.sourceEdgeTypes, [type(r)]) AS edgeTypes, COALESCE(r.weight, 1) AS '
                    'weight, other AS otherNode ORDER BY weight DESC RETURN sourceUrn, targetUrn, '
                    'edgeId, edgeType, edgeTypes, weight, otherNode LIMIT $limit',
                    'PROJ MATCH (f:Col)-[r:FLOWS]->(other) WHERE f.urn IN $frontier AND '
                    'labels(other)[0] IN $types WITH f.urn AS sourceUrn, other.urn AS targetUrn, '
                    'id(r) AS edgeId, type(r) AS edgeType, COALESCE(r.sourceEdgeTypes, [type(r)]) '
                    'AS edgeTypes, COALESCE(r.weight, 1) AS weight, other AS otherNode RETURN '
                    'sourceUrn, targetUrn, edgeId, edgeType, edgeTypes, weight, otherNode LIMIT '
                    '$limit'],
 'expand.set_in': ["PROJ MATCH (m:_AggMeta {id: 'singleton'}) RETURN m.regime, m.stampVersion, "
                   'm.maxDepth, m.lastMaterializedAt LIMIT 1',
                   'PROJ MATCH (f:Col)<-[r:AGGREGATED]-(other) WHERE f.urn IN $frontier AND '
                   'r.sourceLevel = $level AND r.targetLevel = $level AND (r.sourceEdgeTypes IS '
                   'NULL OR any(et IN r.sourceEdgeTypes WHERE et IN $ltypes)) WITH other.urn AS '
                   'sourceUrn, f.urn AS targetUrn, id(r) AS edgeId, type(r) AS edgeType, '
                   'COALESCE(r.sourceEdgeTypes, [type(r)]) AS edgeTypes, COALESCE(r.weight, 1) AS '
                   'weight, other AS otherNode ORDER BY weight DESC RETURN sourceUrn, targetUrn, '
                   'edgeId, edgeType, edgeTypes, weight, otherNode LIMIT $limit',
                   'PROJ MATCH (f:Col)<-[r:FLOWS]-(other) WHERE f.urn IN $frontier AND '
                   'labels(other)[0] IN $types WITH other.urn AS sourceUrn, f.urn AS targetUrn, '
                   'id(r) AS edgeId, type(r) AS edgeType, COALESCE(r.sourceEdgeTypes, [type(r)]) '
                   'AS edgeTypes, COALESCE(r.weight, 1) AS weight, other AS otherNode RETURN '
                   'sourceUrn, targetUrn, edgeId, edgeType, edgeTypes, weight, otherNode LIMIT '
                   '$limit'],
 'sets.raw': ['MATCH (s)-[r]->(t) WHERE s.urn IN $sUrns AND t.urn IN $tUrns   AND type(r) IN '
              '$ltypes RETURN s.urn AS sUrn, t.urn AS tUrn, type(r) AS edgeType, id(r) AS edgeId, '
              'properties(r) AS props LIMIT $limit'],
 'sets.agg': ['PROJ MATCH (s)-[r:AGGREGATED]->(t) WHERE s.urn IN $sUrns AND t.urn IN $tUrns AND '
              'any(et IN r.sourceEdgeTypes WHERE et IN $ltypes) RETURN s.urn AS sUrn, t.urn AS '
              "tUrn, 'AGGREGATED' AS edgeType, id(r) AS edgeId, {sourceEdgeTypes: "
              'r.sourceEdgeTypes, weight: r.weight} AS props LIMIT $limit']}

_GOLDEN_CONFORMING.update({'synth.source': ['CALL db.labels() YIELD label RETURN label',
                  'MATCH (n:Col) WHERE n.urn IN $urns RETURN n.urn AS u',
                  'MATCH (s:Col)-[r]->(t) WHERE s.urn IN $sourceUrns AND type(r) IN $ltypes AND '
                  's.urn <> t.urn RETURN s.urn AS sUrn, t.urn AS tUrn, count(r) AS weight, '
                  'collect(DISTINCT type(r)) AS types'],
 'synth.pairs': ['CALL db.labels() YIELD label RETURN label',
                 'MATCH (n:Col) WHERE n.urn IN $urns RETURN n.urn AS u',
                 'MATCH (s:Col)-[r]->(t) WHERE s.urn IN $sourceUrns AND t.urn IN $targetUrns AND '
                 'type(r) IN $ltypes AND s.urn <> t.urn RETURN s.urn AS sUrn, t.urn AS tUrn, '
                 'count(r) AS weight, collect(DISTINCT type(r)) AS types'],
 'synth.target': ['CALL db.labels() YIELD label RETURN label',
                  'MATCH (n:Col) WHERE n.urn IN $urns RETURN n.urn AS u',
                  'MATCH (s)-[r]->(t:Col) WHERE t.urn IN $targetUrns AND type(r) IN $ltypes AND '
                  's.urn <> t.urn RETURN s.urn AS sUrn, t.urn AS tUrn, count(r) AS weight, '
                  'collect(DISTINCT type(r)) AS types'],
 'scan.edges': ['MATCH (a)-[r]->(b) WHERE ID(a) >= $lo AND ID(a) < $hi RETURN a.urn, b.urn, '
                'type(r), properties(r) SKIP $skip LIMIT $limit']})


@pytest.mark.parametrize("name", list(_CALLS))
def test_a_conforming_source_runs_the_historical_cypher_byte_for_byte(name):
    p, rec = _recording_provider()
    _run(_CALLS[name](p))
    assert rec == _GOLDEN_CONFORMING[name]


#: The mapped shapes: an index-seekable anchor (against a parameter, an UNWIND
#: row's field or a pair element), and the identity read.
_MAPPED = re.compile(
    r"\((\w+)\.urn (IN|=) (\$\w+|\w+\.\w+|_p\[\d\]) OR \1\.`id` \2 \3\)"
    r"|coalesce\((\w+)\.`urn`, \4\.`id`\)"
)


def _unmapped(q):
    left = _MAPPED.sub("", q).replace("q.urn", "")       # q.urn: the requested identity itself
    return re.findall(r"\w+\.urn\b|\{urn:", left)


@pytest.mark.parametrize("name", list(_CALLS))
def test_a_mapped_source_anchors_and_reads_the_mapped_identity_everywhere(name):
    p, rec = _recording_provider("id")
    _run(_CALLS[name](p))
    for q in rec:
        if q.startswith("CALL db.labels") or "_AggMeta" in q:
            continue
        assert not _unmapped(q), q


@pytest.mark.parametrize("name", ["expand.set_out", "sets.agg"])
def test_a_dedicated_projection_is_read_by_urn(name):
    """A dedicated projection's copies are written keyed by ``urn``, and only
    the source graph's labels are indexed on the mapped property: an OR on it
    there would scan the label on every hop."""
    p, rec = _recording_provider("id", projection_mode="dedicated")
    _run(_CALLS[name](p))
    projection = [q for q in rec if q.startswith("PROJ ") and "_AggMeta" not in q]
    assert projection and all("`id`" not in q for q in projection)


def test_an_unstamped_containers_search_reads_its_identity_as_text():
    """A mapped identity may be stored as a number; ``toLower`` of one fails
    the statement, so the search reads it as text."""
    p, rec = _recording_provider("id")
    _run(_CALLS["children.search_cursor"](p))
    assert "toLower(toString(coalesce(c.`urn`, c.`id`))) CONTAINS" in rec[0]
