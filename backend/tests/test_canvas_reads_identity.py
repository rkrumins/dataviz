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

from backend.app.providers.falkordb_provider import AggRunMeta, FalkorDBProvider, _encode_keyset_cursor
from backend.app.services.versioning.board_helpers import STAMP_READ
from backend.common.models.graph import ChildrenBatchParent, EdgeQuery, NodeQuery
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
        if cypher == STAMP_READ:        # the board helpers' stamp: none here, so every count is live
            return _Result([])
        if cypher.startswith("CALL db.relationshipTypes() YIELD relationshipType RETURN relationshipType, "):
            return _Result([["HAS", "HAS"], ["FLOWS", "FLOWS"]])    # the key's own spellings
        rec.append(cypher)
        if "db.labels()" in cypher:
            return _Result([["Col"]])
        if cypher.rstrip().endswith(" AS u"):
            return _Result([[u] for u in (params or {}).get("urns", [])])
        if "collect([c, type(r), properties(r)])" in cypher:
            return _Result([[*_CHILDREN[0], 0]])
        if "count(DISTINCT gc) as childCount" in cypher:
            return _Result(_CHILDREN)
        if cypher.rstrip().endswith("RETURN count(r)"):
            return _Result([[1]])
        if "(n)-[:HAS]->() RETURN" in cypher:      # leafness: the "k…" urns are containers
            return _Result([[u] for u in (params or {}).get("urns", []) if u.startswith("k")])
        return _Result([])

    async def proj(cypher, params=None, timeout=None, **kw):
        rec.append("PROJ " + cypher)
        return _Result([])

    async def rw(cypher, params=None, timeout=None, **kw):
        rec.append("RW " + cypher)
        if cypher.rstrip().endswith("LIMIT 1"):
            return _Result([["FLOWS", {"id": "e1"}]])
        return _Result([])

    p._ensure_connected = _noop
    p._ro_query = ro
    p._proj_ro_query = proj
    p._query = rw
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
    # Node reads: by urn (search-hit reveal, bootstrap, view members, and the
    # ancestors a reveal hydrates), by search, by page.
    "nodes.one": lambda p: p.get_nodes(NodeQuery(urns=["u1"])),
    "nodes.many_counted": lambda p: p.get_nodes(NodeQuery(urns=["u1", "u2"], include_child_count=True)),
    "nodes.search": lambda p: p.get_nodes(NodeQuery(search_query="x")),
    "nodes.types_search": lambda p: p.get_nodes(NodeQuery(entity_types=["Col"], search_query="x")),
    "nodes.page": lambda p: p.get_nodes_page(NodeQuery(entity_types=["Col"], search_query="x")),
    "nodes.parent": lambda p: p.get_parent("u1"),
    "nodes.parent_labeled": _labeled(lambda p: p.get_parent("u1")),
    # Browsing: top-level and layer pages resume on (displayName, identity).
    "nodes.top": lambda p: p.get_top_level_or_orphan_nodes(limit=10),
    "nodes.top_search_cursor": lambda p: p.get_top_level_or_orphan_nodes(
        search_query="x", limit=10, cursor=_encode_keyset_cursor("n0", "u0", "desc"), sort_direction="desc"),
    "nodes.top_roots": lambda p: p.get_top_level_or_orphan_nodes(
        root_entity_types=["Tbl"], limit=10, cursor=_encode_keyset_cursor("n0", "u0", "asc")),
    "nodes.layer": lambda p: p.get_nodes_by_layer("L1"),
    "nodes.layer_cursor": lambda p: p.get_nodes_by_layer("L1", cursor=_encode_keyset_cursor("n0", "u0", "asc")),
    "nodes.descendants": lambda p: p.get_descendants("u1", entity_types=["Col"]),
    "nodes.descendants_labeled": _labeled(lambda p: p.get_descendants("u1", entity_types=["Col"])),
    # The container lines once aggregated (boundary cells, stamp v2): raw
    # lineage completes the cells, by pair (leaf and container sources),
    # source or target.
    "ondemand.pairs": lambda p: p._synthesize_ondemand_lineage_pairs(["u1"], ["u2"], ["HAS"], ["FLOWS"], meta=_B2),
    "ondemand.container_pairs": lambda p: p._synthesize_ondemand_lineage_pairs(
        ["k1"], ["u2"], ["HAS"], ["FLOWS"], meta=_B2),
    "ondemand.source": lambda p: p._synthesize_ondemand_lineage_pairs(["u1"], None, ["HAS"], ["FLOWS"], meta=_B2),
    "ondemand.target": lambda p: p._synthesize_ondemand_lineage_pairs([], ["u2"], ["HAS"], ["FLOWS"], meta=_B2),
    # A view's export / import asks which entities exist; an edit returns the edge.
    "identities.resolve": lambda p: p.resolve_identities(["u1"]),
    "edge.update": lambda p: p.update_edge("e1", {"note": "x"}),
}

_B2 = AggRunMeta("boundary", 2, 3, None)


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

_GOLDEN_CONFORMING.update({'edge.update': ['RW MATCH ()-[r]->() WHERE r.id = $eid RETURN type(r), properties(r) LIMIT 1',
                 'RW CALL db.propertyKeys() YIELD propertyKey RETURN propertyKey',
                 'RW CREATE (r:_PropReserve) SET r += $names',
                 'RW MATCH (r:_PropReserve) DELETE r',
                 'RW MATCH (a)-[r]->(b) WHERE r.id = $eid SET r += $gone SET r.properties = $props '
                 'SET r += $native RETURN a.urn, b.urn, type(r), properties(r)'],
 'identities.resolve': ['CALL db.labels() YIELD label RETURN label',
                        'MATCH (n:Col) WHERE n.urn IN $urns RETURN n.urn, labels(n)[0], '
                        'coalesce(n.displayName, n.name, n.title, n.label), n.qualifiedName'],
 'nodes.descendants': ['MATCH (root)-[:HAS*1..5]->(desc) WHERE root.urn = $urn AND labels(desc)[0] '
                       'IN $entityTypes RETURN DISTINCT desc SKIP $skip LIMIT $lim'],
 'nodes.layer': ['MATCH (n) WHERE n.layerAssignment = $lid WITH n ORDER BY n.displayName ASC, '
                 'n.urn ASC SKIP $skip LIMIT $limit RETURN n'],
 'nodes.layer_cursor': ['MATCH (n) WHERE n.layerAssignment = $lid AND (n.displayName > $cursorName '
                        'OR (n.displayName = $cursorName AND n.urn > $cursorUrn)) WITH n ORDER BY '
                        'n.displayName ASC, n.urn ASC LIMIT $limit RETURN n'],
 'nodes.many_counted': ['CALL db.labels() YIELD label RETURN label',
                        'MATCH (n:Col) WHERE n.urn IN $urns RETURN n.urn AS u',
                        'MATCH (n:Col) WHERE n.urn IN $urnList WITH n OPTIONAL MATCH '
                        '(n)-[:HAS]->(child) RETURN n, count(child) as childCount'],
 'nodes.one': ['CALL db.labels() YIELD label RETURN label',
               'MATCH (n:Col) WHERE n.urn IN $urns RETURN n.urn AS u',
               'MATCH (n:Col) WHERE n.urn IN $urnList WITH n OPTIONAL MATCH (n)-[:HAS]->(child) '
               'RETURN n, count(child) as childCount'],
 'nodes.page': ['CALL { MATCH (n:Col) WHERE (toLower(toString(n.displayName)) CONTAINS $search OR '
                'toLower(toString(n.urn)) CONTAINS $search) RETURN n } WITH n ORDER BY '
                'n.displayName, n.urn, id(n) SKIP $skip LIMIT $limit RETURN n, '
                'size([(n)-[:HAS]->(child) | 1]) as childCount'],
 'nodes.parent': ['MATCH (p)-[r:HAS]->(c {urn: $child}) RETURN p'],
 'nodes.parent_labeled': ['MATCH (p)-[r:HAS]->(c:Tbl {urn: $child}) RETURN p'],
 'nodes.search': ['MATCH (n) WHERE (toLower(toString(n.displayName)) CONTAINS $search OR '
                  'toLower(toString(n.urn)) CONTAINS $search) WITH n SKIP $skip LIMIT $limit '
                  'OPTIONAL MATCH (n)-[:HAS]->(child) RETURN n, count(child) as childCount'],
 'nodes.top': ['MATCH (n) WHERE NOT (n)<-[:HAS]-() WITH n ORDER BY n.displayName ASC, n.urn ASC '
               'LIMIT $limit OPTIONAL MATCH (n)-[:HAS]->(child) WITH n, count(child) as childCount '
               'ORDER BY n.displayName ASC, n.urn ASC RETURN n, childCount',
               'MATCH (n) WHERE NOT (n)<-[:HAS]-() RETURN count(n) as total'],
 'nodes.top_roots': ['MATCH (n) WHERE NOT (n)<-[:HAS]-() AND (n.displayName > $cursorName OR '
                     '(n.displayName = $cursorName AND n.urn > $cursorUrn)) WITH n ORDER BY '
                     'n.displayName ASC, n.urn ASC LIMIT $limit OPTIONAL MATCH (n)-[:HAS]->(child) '
                     'WITH n, count(child) as childCount ORDER BY n.displayName ASC, n.urn ASC '
                     'RETURN n, childCount',
                     'MATCH (n) WHERE NOT (n)<-[:HAS]-() RETURN count(n) as total'],
 'nodes.top_search_cursor': ['MATCH (n) WHERE (toLower(toString(n.displayName)) CONTAINS $search '
                             'OR toLower(toString(n.urn)) CONTAINS $search) AND NOT (n)<-[:HAS]-() '
                             'AND (n.displayName < $cursorName OR (n.displayName = $cursorName AND '
                             'n.urn < $cursorUrn)) WITH n ORDER BY n.displayName DESC, n.urn DESC '
                             'LIMIT $limit OPTIONAL MATCH (n)-[:HAS]->(child) WITH n, count(child) '
                             'as childCount ORDER BY n.displayName DESC, n.urn DESC RETURN n, '
                             'childCount',
                             'MATCH (n) WHERE (toLower(toString(n.displayName)) CONTAINS $search '
                             'OR toLower(toString(n.urn)) CONTAINS $search) AND NOT (n)<-[:HAS]-() '
                             'RETURN count(n) as total'],
 'nodes.types_search': ['CALL { MATCH (n:Col) WHERE (toLower(toString(n.displayName)) CONTAINS '
                        '$search OR toLower(toString(n.urn)) CONTAINS $search) RETURN n } WITH n '
                        'ORDER BY n.displayName, n.urn, id(n) SKIP $skip LIMIT $limit RETURN n, '
                        'size([(n)-[:HAS]->(child) | 1]) as childCount'],
 'ondemand.container_pairs': ['CALL db.labels() YIELD label RETURN label',
                              'MATCH (n:Col) WHERE n.urn IN $urns RETURN n.urn AS u',
                              'MATCH (n:Col) WHERE n.urn IN $urns AND (n)-[:HAS]->() RETURN n.urn',
                              'CALL db.labels() YIELD label RETURN label',
                              'MATCH (n:Col) WHERE n.urn IN $urns RETURN n.urn AS u',
                              'PROJ MATCH (f:Col)-[r:AGGREGATED]->() WHERE f.urn IN $urns AND '
                              'r.sourceDepth IS NOT NULL RETURN f.urn, max(r.sourceDepth)',
                              'PROJ MATCH ()-[r:AGGREGATED]->(f:Col) WHERE f.urn IN $urns AND '
                              'r.targetDepth IS NOT NULL RETURN f.urn, max(r.targetDepth)',
                              'CALL db.labels() YIELD label RETURN label',
                              'MATCH (n:Col) WHERE n.urn IN $urns RETURN n.urn AS u',
                              'MATCH (n:Col) WHERE n.urn IN $urns AND (n)-[:HAS]->() RETURN n.urn',
                              'CALL db.labels() YIELD label RETURN label',
                              'MATCH (n:Col) WHERE n.urn IN $urns RETURN n.urn AS u',
                              'MATCH (s)-[r:FLOWS]->(y:Col) WHERE y.urn IN $ys RETURN y.urn, '
                              's.urn, count(r), collect(DISTINCT type(r)) LIMIT 1000000'],
 'ondemand.pairs': ['CALL db.labels() YIELD label RETURN label',
                    'MATCH (n:Col) WHERE n.urn IN $urns RETURN n.urn AS u',
                    'MATCH (n:Col) WHERE n.urn IN $urns AND (n)-[:HAS]->() RETURN n.urn',
                    'CALL db.labels() YIELD label RETURN label',
                    'MATCH (n:Col) WHERE n.urn IN $urns RETURN n.urn AS u',
                    'MATCH (n:Col) WHERE n.urn IN $urns AND (n)-[:HAS]->() RETURN n.urn',
                    'CALL db.labels() YIELD label RETURN label',
                    'MATCH (n:Col) WHERE n.urn IN $urns RETURN n.urn AS u',
                    'MATCH (x:Col)-[r:FLOWS]->(t) WHERE x.urn IN $xs RETURN x.urn, t.urn, '
                    'count(r), collect(DISTINCT type(r)) LIMIT 1000000'],
 'ondemand.source': ['CALL db.labels() YIELD label RETURN label',
                     'MATCH (n:Col) WHERE n.urn IN $urns RETURN n.urn AS u',
                     'MATCH (n:Col) WHERE n.urn IN $urns AND (n)-[:HAS]->() RETURN n.urn',
                     'CALL db.labels() YIELD label RETURN label',
                     'MATCH (n:Col) WHERE n.urn IN $urns RETURN n.urn AS u',
                     'MATCH (x:Col)-[r:FLOWS]->(t) WHERE x.urn IN $xs AND t.urn <> x.urn RETURN '
                     'x.urn AS sUrn, t.urn AS tUrn, count(r) AS weight, collect(DISTINCT type(r)) '
                     'AS types LIMIT 1000000'],
 'ondemand.target': ['CALL db.labels() YIELD label RETURN label',
                     'MATCH (n:Col) WHERE n.urn IN $urns RETURN n.urn AS u',
                     'MATCH (n:Col) WHERE n.urn IN $urns AND (n)-[:HAS]->() RETURN n.urn',
                     'CALL db.labels() YIELD label RETURN label',
                     'MATCH (n:Col) WHERE n.urn IN $urns RETURN n.urn AS u',
                     'MATCH (s)-[r:FLOWS]->(y:Col) WHERE y.urn IN $ys AND s.urn <> y.urn RETURN '
                     's.urn AS sUrn, y.urn AS tUrn, count(r) AS weight, collect(DISTINCT type(r)) '
                     'AS types LIMIT 1000000']})

# New with the label-qualified anchors (no historical form: the anchors were always
# bare, and so scanned every node). With no cached label they stay bare, as above.
_GOLDEN_CONFORMING.update({'nodes.descendants_labeled': ['MATCH (root:Tbl)-[:HAS*1..5]->(desc) WHERE root.urn = $urn AND '
                               'labels(desc)[0] IN $entityTypes RETURN DISTINCT desc SKIP $skip '
                               'LIMIT $lim']})

#: With no label named, the top level leaves the platform's own nodes out (R6.3b).
_NOT_DERIVED = ("NOT '_GVRollupMeta' IN labels(n) AND NOT '_AggMeta' IN labels(n) AND NOT '_Projection' "
                "IN labels(n) AND NOT '_PropReserve' IN labels(n) AND NOT '_GVProjMeta' IN labels(n) AND "
                "NOT '_GVHelperMeta' IN labels(n)")
for _name in ("nodes.top", "nodes.top_roots", "nodes.top_search_cursor"):
    _GOLDEN_CONFORMING[_name] = [q.replace("NOT (n)<-[:HAS]-()", f"NOT (n)<-[:HAS]-() AND {_NOT_DERIVED}")
                                 for q in _GOLDEN_CONFORMING[_name]]
#: A page's lineage legs typed with the key's own spellings of the lineage types, where each
#: relationship's type was tested (R6.3c).
for _name in ("children.page", "children.page_labeled", "children.siblings", "children.search_cursor",
              "children.batch_siblings"):
    _GOLDEN_CONFORMING[_name] = [q.replace("[lr]", "[lr:`FLOWS`]").replace(" AND toUpper(type(lr)) IN $lineageUpper", "")
                                 for q in _GOLDEN_CONFORMING[_name]]

#: A page at a cursor compares the name and identity taken as values, never the node's own name: a
#: range index answers a string range wrongly (R6.3a′).
for _name in ("nodes.top_roots", "nodes.top_search_cursor", "nodes.layer_cursor"):
    _GOLDEN_CONFORMING[_name] = [
        q.replace(f" AND (n.displayName {c} $cursorName OR (n.displayName = $cursorName AND n.urn {c} $cursorUrn))",
                  f" WITH n, n.displayName AS name, n.urn AS u WHERE (name {c} $cursorName OR (name = $cursorName "
                  f"AND u {c} $cursorUrn))")
        for q in _GOLDEN_CONFORMING[_name] for c in ("<" if "DESC" in q else ">",)]

#: The siblings' lineage binds the parent once: two MATCH clauses were planned as a Cartesian
#: Product that sought the parent again for every row (R6.7).
_GOLDEN_CONFORMING["children.siblings"] = [
    q.replace("WHERE p.urn = $parent MATCH ", "WHERE p.urn = $parent WITH p MATCH ")
    for q in _GOLDEN_CONFORMING["children.siblings"]]

#: Each child counted once, however many containment relationships join the two: a parent holding
#: a child by two (``CONTAINS`` and ``contains``) counted it twice, and a pager waited for a child no
#: page would bring (R7.1). A type's page counts after its window, then puts its rows back in order.
_TYPE_PAGE_COUNT = " RETURN n, size([(n)-[:HAS]->(child) | 1]) as childCount"
for _name in _GOLDEN_CONFORMING:
    _GOLDEN_CONFORMING[_name] = [
        q.replace("count(gc)", "count(DISTINCT gc)").replace("count(child)", "count(DISTINCT child)")
        .replace(_TYPE_PAGE_COUNT, " OPTIONAL MATCH (n)-[:HAS]->(child) WITH n, count(DISTINCT child) AS childCount"
                 " ORDER BY n.displayName, n.urn, id(n) RETURN n, childCount")
        for q in _GOLDEN_CONFORMING[_name]]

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
        if q.startswith("CALL db.labels") or "_AggMeta" in q or any(c in q for c in _ROLLUP_CELLS):
            continue
        assert not _unmapped(q), q


#: Reads of rollup cells alone, which stay on urn: the materialiser writes a
#: cell only between nodes it matched by urn (falkordb_materialize), so
#: every cell end has one.
_ROLLUP_CELLS = ("max(r.sourceDepth)", "max(r.targetDepth)")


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


@pytest.mark.parametrize("ends, expected", [(("c2", "c3"), ("c2", "c3")), ((7, "c3"), ("7", "c3")), (("c2", None), None)])
def test_an_edited_edge_comes_back_by_its_mapped_ends(ends, expected, caplog):
    """The edit is applied either way; the reply carries the ends as the client
    holds them, and an end with no identity at all is reported, not a 500."""
    p, rec = _recording_provider("id")

    async def rw(cypher, params=None, timeout=None, **kw):
        if cypher.rstrip().endswith("LIMIT 1"):
            return _Result([["FLOWS", {"id": "e1"}]])
        if "RETURN coalesce(a.`urn`, a.`id`), coalesce(b.`urn`, b.`id`)" in cypher:
            return _Result([[*ends, "FLOWS", {"id": "e1"}]])
        return _Result([])

    p._query = rw
    edge = _run(p.update_edge("e1", {"note": "x"}))
    assert (edge and (edge.source_urn, edge.target_urn)) == expected
    assert ("an end has no identity" in caplog.text) == (expected is None)
