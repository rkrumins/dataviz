"""Trace closure under a MAPPED node identity — and with entities that have none.

THE BUG (reported live). A data source whose nodes are keyed by ``id`` (the
node-identity mapping, resolved data source → provider → workspace →
platform) holds nodes the aggregation's identity stamp has not reached: they
carry no ``urn``. The canvas shows them — ``_node_from_props`` falls back to
the mapped property — but every closure query read and anchored on raw
``urn``. So an edge into one came back with a null end, ``GraphEdge``
validation raised, and the WHOLE page was a 500 ("targetUrn: Input should be
a valid string"). Only from entities whose flow reaches such a node, and only
at the depth that reaches it: the Lens's depth-1 coarse leg was fine, its
depth-25 fine leg failed every time.

What is pinned here:
  * a source that conforms (identity ``urn``) runs BYTE-IDENTICAL Cypher;
  * a mapped source anchors (index-seekably) and returns the mapped identity on
    every query of the closure path — seed, hop, page, degrees, hydration,
    ancestor chains, containment — so unstamped entities are walked like any
    other;
  * a row whose end has no identity at all is skipped and logged once, never a
    500, and still counts toward the LIMIT that pages a hub;
  * one request keeps one identity, however the shared provider is re-pointed
    while it runs;
  * the coarse lane reads the rollup cells where they live (the projection).
"""
import asyncio
import logging
import re

import pytest

from backend.app.providers.falkordb_provider import FalkorDBProvider
from backend.app.services.context_engine import ContextEngine
from backend.app.services.node_identity import ResolvedNodeIdentity
from backend.app.services.versioning.board_helpers import STAMP_READ
from backend.common.models.graph import TraceClosureRequest, TraceClosureResult, TraceFocus
from backend.tests.test_falkordb_trace_structural import _Result, _TraceFake, _make_provider, _run
from backend.tests.test_resolved_ontology_cache import (  # noqa: F401 — fixtures
    _FakeOntologyService, _RecordingProvider, fake_redis, no_db,
)
from backend.tests.test_trace_closure_completeness import _closure, _edges, _fill_degrees


# ── The Cypher itself: unchanged when conforming, mapped everywhere when not ──

def _recording_provider(ident=None):
    """A bare provider whose every query is recorded (projection reads with
    a ``PROJ`` prefix) and answered just enough to reach the next query."""
    rec = []
    p = FalkorDBProvider(host="x", graph_name="g")
    p._entity_type_levels = {"Tbl": 0, "Col": 1}
    p._redis = None
    p._resolved_containment_types = {"HAS"}
    if ident:
        p._node_identity_property = ident

    async def _noop():
        return None

    async def ro(cypher, params=None, timeout=None, **kw):
        if cypher == STAMP_READ:        # the board helpers' stamp: none here, so every count is live
            return _Result([])
        rec.append(cypher)
        if "db.labels()" in cypher:
            return _Result([["Col"]])
        if cypher.rstrip().endswith(" AS u"):          # label bootstrap: every urn is a Col
            return _Result([[u] for u in (params or {}).get("urns", [])])
        return _Result([])

    async def proj(cypher, params=None, timeout=None, **kw):
        rec.append("PROJ " + cypher)
        return _Result([])

    async def _col(urn):
        return "Col"

    p._ensure_connected = _noop
    p._ro_query = ro
    p._proj_ro_query = proj
    p._get_containment_edge_types = lambda: ["HAS"]
    p._labeled = _col
    return p, rec


def _labeled(fn):
    async def run(p):
        p._get_cached_label = p._labeled
        await fn(p)
    return run


_CALLS = {
    "get_node.labeled": _labeled(lambda p: p.get_node("u1")),
    "get_node.unlabeled": lambda p: p.get_node("u1"),
    "labels_bulk": lambda p: p._resolve_urn_labels_bulk(["u1"]),
    "seed.focus": lambda p: p._collect_lineage_seed("u1", "Col", ["FLOWS"], ["HAS"], 10, 2.0),
    "seed.focus_after": lambda p: p._collect_lineage_seed(
        "u1", "Col", ["FLOWS"], ["HAS"], 10, 2.0, after_urn="u0"),
    "seed.focus_unlabeled": lambda p: p._collect_lineage_seed("u1", "", ["FLOWS"], ["HAS"], 10, 2.0),
    "seed.desc": lambda p: p._descendant_lineage_seed(["u1"], {"u1": "Col"}, ["FLOWS"], ["HAS"], 10, 2.0),
    "seed.desc_after": lambda p: p._descendant_lineage_seed(
        ["u1"], {"u1": "Col"}, ["FLOWS"], ["HAS"], 10, 2.0, after_urn="u0"),
    "degrees.walk": lambda p: p._lineage_degrees(
        [("u1", "Col")], ["FLOWS"], up=True, down=True, timeout=2.0),
    "expand.in": lambda p: p._expand_raw_lineage_set(["u1"], {"u1": "Col"}, "incoming", ["FLOWS"], 10, 2.0),
    "expand.out": lambda p: p._expand_raw_lineage_set(["u1"], {"u1": "Col"}, "outgoing", ["FLOWS"], 10, 2.0),
    "page.in": lambda p: p._page_raw_lineage_single("u1", "Col", "incoming", ["FLOWS"], 0, 10, 2.0),
    "page.out": lambda p: p._page_raw_lineage_single("u1", "Col", "outgoing", ["FLOWS"], 0, 10, 2.0),
    "page.unlabeled": lambda p: p._page_raw_lineage_single("u1", "", "outgoing", ["FLOWS"], 0, 10, 2.0),
    "degrees.probe": lambda p: p.get_node_degrees(["u1"], ["FLOWS"], include_rollups=True),
    "nodes_batch": lambda p: p.get_nodes_batch(["u1"]),
    "ancestors": lambda p: p._compute_ancestor_chains_bulk_cypher(["u1"]),
    "containment.pairs": lambda p: p._fetch_containment_edges(
        ["p1", "u1"], ["HAS"], chains={"u1": ["p1"]}, labels={"p1": "Tbl", "u1": "Col"}),
    "containment.cold": lambda p: p._fetch_containment_edges(["p1", "u1"], ["HAS"], chains={}, labels={}),
    "coarse": _labeled(lambda p: p.trace_closure_coarse("u1", "both", "AGGREGATED", ["HAS"], 10, 5000)),
}

# Captured from the closure path BEFORE the identity work. The only intended
# difference since: the coarse lane's two rollup reads go to the projection
# reader (``PROJ``), where the cells live.
_GOLDEN_CONFORMING = {'get_node.labeled': ['MATCH (n:Col {urn: $urn}) OPTIONAL MATCH (n)-[:HAS]->(child) RETURN n, '
                      'count(child) as childCount',
                      'MATCH (n) WHERE n.urn = $urn OPTIONAL MATCH (n)-[:HAS]->(child) RETURN n, '
                      'count(child) as childCount'],
 'get_node.unlabeled': ['MATCH (n) WHERE n.urn = $urn OPTIONAL MATCH (n)-[:HAS]->(child) RETURN n, '
                        'count(child) as childCount'],
 'labels_bulk': ['CALL db.labels() YIELD label RETURN label',
                 'MATCH (n:Col) WHERE n.urn IN $urns RETURN n.urn AS u'],
 'seed.focus': ['MATCH (f:Col {urn: $urn}) WHERE (f)-[:FLOWS]-() RETURN f.urn AS urn, labels(f)[0] '
                'AS label',
                'MATCH (f:Col {urn: $urn})-[c:HAS*1..16]->(d) WHERE (d)-[:FLOWS]-() RETURN '
                'DISTINCT d.urn AS urn, labels(d)[0] AS label ORDER BY urn LIMIT $cap'],
 'seed.focus_after': ['MATCH (f:Col {urn: $urn})-[c:HAS*1..16]->(d) WHERE (d)-[:FLOWS]-() AND '
                      'd.urn >= $after RETURN DISTINCT d.urn AS urn, labels(d)[0] AS label ORDER '
                      'BY urn LIMIT $cap'],
 'seed.focus_unlabeled': ['MATCH (f {urn: $urn}) WHERE (f)-[:FLOWS]-() RETURN f.urn AS urn, '
                          'labels(f)[0] AS label',
                          'MATCH (f {urn: $urn})-[c:HAS*1..16]->(d) WHERE (d)-[:FLOWS]-() RETURN '
                          'DISTINCT d.urn AS urn, labels(d)[0] AS label ORDER BY urn LIMIT $cap'],
 'seed.desc': ['MATCH (f:Col)-[c:HAS*1..16]->(d) WHERE f.urn IN $seeds AND (d)-[:FLOWS]-() RETURN '
               'DISTINCT d.urn AS urn, labels(d)[0] AS label ORDER BY urn LIMIT $cap'],
 'seed.desc_after': ['MATCH (f:Col)-[c:HAS*1..16]->(d) WHERE f.urn IN $seeds AND (d)-[:FLOWS]-() '
                     'AND d.urn >= $after RETURN DISTINCT d.urn AS urn, labels(d)[0] AS label '
                     'ORDER BY urn LIMIT $cap'],
 'degrees.walk': ['MATCH (n:Col)<-[r:FLOWS]-() WHERE n.urn IN $urns RETURN n.urn AS urn, count(r) '
                  'AS degree',
                  'MATCH (n:Col)-[r:FLOWS]->() WHERE n.urn IN $urns RETURN n.urn AS urn, count(r) '
                  'AS degree'],
 'expand.in': ['MATCH (f:Col)<-[r:FLOWS]-(o) WHERE f.urn IN $frontier RETURN o.urn AS sourceUrn, '
               'f.urn AS targetUrn, id(r) AS edgeId, type(r) AS edgeType, o.urn AS otherUrn, '
               'labels(o)[0] AS otherLabel LIMIT $limit'],
 'expand.out': ['MATCH (f:Col)-[r:FLOWS]->(o) WHERE f.urn IN $frontier RETURN f.urn AS sourceUrn, '
                'o.urn AS targetUrn, id(r) AS edgeId, type(r) AS edgeType, o.urn AS otherUrn, '
                'labels(o)[0] AS otherLabel LIMIT $limit'],
 'page.in': ['MATCH (f:Col {urn: $urn})<-[r:FLOWS]-(o) WHERE id(r) >= $after RETURN id(r) AS '
             'edgeId, o.urn AS sourceUrn, f.urn AS targetUrn, type(r) AS edgeType, o.urn AS '
             'otherUrn, labels(o)[0] AS otherLabel ORDER BY id(r) LIMIT $limit'],
 'page.out': ['MATCH (f:Col {urn: $urn})-[r:FLOWS]->(o) WHERE id(r) >= $after RETURN id(r) AS '
              'edgeId, f.urn AS sourceUrn, o.urn AS targetUrn, type(r) AS edgeType, o.urn AS '
              'otherUrn, labels(o)[0] AS otherLabel ORDER BY id(r) LIMIT $limit'],
 'page.unlabeled': ['MATCH (f {urn: $urn})-[r:FLOWS]->(o) WHERE id(r) >= $after RETURN id(r) AS '
                    'edgeId, f.urn AS sourceUrn, o.urn AS targetUrn, type(r) AS edgeType, o.urn AS '
                    'otherUrn, labels(o)[0] AS otherLabel ORDER BY id(r) LIMIT $limit'],
 'degrees.probe': ['CALL db.labels() YIELD label RETURN label',
                   'MATCH (n:Col) WHERE n.urn IN $urns RETURN n.urn AS u',
                   'MATCH (n:Col)-[r:FLOWS]->() WHERE n.urn IN $urns RETURN n.urn AS urn, count(r) '
                   'AS c',
                   'MATCH (n:Col)<-[r:FLOWS]-() WHERE n.urn IN $urns RETURN n.urn AS urn, count(r) '
                   'AS c',
                   'PROJ MATCH (n:Col) WHERE n.urn IN $urns AND (n)-[:AGGREGATED]->() RETURN n.urn '
                   'AS urn, 1 AS c',
                   'PROJ MATCH (n:Col) WHERE n.urn IN $urns AND (n)<-[:AGGREGATED]-() RETURN n.urn '
                   'AS urn, 1 AS c'],
 'nodes_batch': ['CALL db.labels() YIELD label RETURN label',
                 'MATCH (n:Col) WHERE n.urn IN $urns RETURN n.urn AS u',
                 'MATCH (n:Col) WHERE n.urn IN $urns OPTIONAL MATCH (n)-[:HAS]->(child) RETURN n, '
                 'count(child) as childCount'],
 'ancestors': ['CALL db.labels() YIELD label RETURN label',
               'MATCH (n:Col) WHERE n.urn IN $urns RETURN n.urn AS u',
               'MATCH (child:Col) WHERE child.urn IN $urns OPTIONAL MATCH path = '
               '(child)<-[:HAS*1..16]-(a) WITH child.urn AS u,      [n IN nodes(path)[1..] | '
               'n.urn] AS chain_candidate,      coalesce(length(path), 0) AS plen ORDER BY u, plen '
               'DESC WITH u, collect(chain_candidate) AS candidates RETURN u, '
               'coalesce(candidates[0], []) AS chain'],
 'containment.pairs': ['MATCH (s:Tbl)-[r:HAS]->(t) WHERE s.urn IN $sUrns AND t.urn IN $tUrns '
                       'RETURN s.urn AS sUrn, t.urn AS tUrn, type(r) AS edgeType, id(r) AS edgeId'],
 'containment.cold': ['MATCH (s)-[r:HAS]->(t) WHERE s.urn IN $urns AND t.urn IN $urns RETURN s.urn '
                      'AS sUrn, t.urn AS tUrn, type(r) AS edgeType, id(r) AS edgeId'],
 'coarse': ['MATCH (n:Col {urn: $urn}) OPTIONAL MATCH (n)-[:HAS]->(child) RETURN n, count(child) '
            'as childCount',
            'MATCH (n) WHERE n.urn = $urn OPTIONAL MATCH (n)-[:HAS]->(child) RETURN n, '
            'count(child) as childCount',
            'PROJ MATCH (f:Col {urn: $urn})<-[r:AGGREGATED]-(p) RETURN p.urn AS partner, '
            'labels(p)[0] AS label, coalesce(r.weight, 0) AS weight, r.sourceDepth AS sd, '
            'r.targetDepth AS td, r.latestUpdate AS lu, r.sourceEdgeTypes AS types ORDER BY weight '
            'DESC, partner LIMIT $cap',
            'PROJ MATCH (f:Col {urn: $urn})-[r:AGGREGATED]->(p) RETURN p.urn AS partner, '
            'labels(p)[0] AS label, coalesce(r.weight, 0) AS weight, r.sourceDepth AS sd, '
            'r.targetDepth AS td, r.latestUpdate AS lu, r.sourceEdgeTypes AS types ORDER BY weight '
            'DESC, partner LIMIT $cap',
            'CALL db.labels() YIELD label RETURN label',
            'MATCH (n:Col) WHERE n.urn IN $urns RETURN n.urn AS u',
            'MATCH (n:Col) WHERE n.urn IN $urns OPTIONAL MATCH (n)-[:HAS]->(child) RETURN n, '
            'count(child) as childCount']}

#: Each child counted once, however many containment relationships join the two (R7.1).
for _name in _GOLDEN_CONFORMING:
    _GOLDEN_CONFORMING[_name] = [q.replace("count(child)", "count(DISTINCT child)")
                                 for q in _GOLDEN_CONFORMING[_name]]


@pytest.mark.parametrize("name", list(_CALLS))
def test_a_conforming_source_runs_the_historical_cypher_byte_for_byte(name):
    p, rec = _recording_provider()
    _run(_CALLS[name](p))
    assert rec == _GOLDEN_CONFORMING[name]


#: The two mapped shapes: an index-seekable anchor, and the identity read.
_MAPPED = re.compile(
    r"\((\w+)\.urn (IN|=) \$(\w+) OR \1\.`id` \2 \$\3\)"
    r"|coalesce\((\w+)\.`urn`, \4\.`id`\)"
)


@pytest.mark.parametrize("name", list(_CALLS))
def test_a_mapped_source_anchors_and_reads_the_mapped_identity_everywhere(name):
    p, rec = _recording_provider("id")
    _run(_CALLS[name](p))
    for q in rec:
        if q.startswith("PROJ ") or q.startswith("CALL db.labels"):
            continue    # rollup cells are attached by urn; a label list has no identity
        leftover = _MAPPED.sub("", q)
        assert not re.search(r"\w+\.urn\b|\{urn:", leftover), q
        assert "`id`" in q, q


def test_the_mapped_anchor_is_never_a_function_over_the_property():
    """``coalesce(n.urn, n.id) IN $x`` would scan the label; the OR of two
    indexed properties is planned as one index scan (verified on FalkorDB
    v4.18 with GRAPH.EXPLAIN — see the live suite)."""
    p, rec = _recording_provider("id")
    _run(_CALLS["expand.out"](p))
    assert "WHERE (f.urn IN $frontier OR f.`id` IN $frontier) " in rec[0]
    assert "coalesce(f.`urn`, f.`id`) IN" not in rec[0]


# ── The reported 500: an edge into an entity with no identity ───────────────

def test_an_edge_into_an_entity_with_no_identity_is_skipped_not_a_500(caplog):
    """The live repro: depth 1 never reached the node, depth 25 always did."""
    fake = _TraceFake()
    fake.lineage = [
        ("col_up", "col_a", "FLOWS"),
        ("col_a", "col_b", "FLOWS"),
        ("col_b", None, "FLOWS"),         # downstream into a node with no urn
        (None, "col_up", "FLOWS"),        # …and upstream out of one
    ]
    p = _make_provider(fake)
    with caplog.at_level(logging.WARNING):
        r = _closure(p, "col_a", up=25, down=25, max_nodes=600)
    assert _edges(r) == {("col_up", "col_a"), ("col_a", "col_b")}
    assert r.truncation_reason is None          # a retry cannot fix it: not a failure
    assert all(n.urn for n in r.nodes)
    said = [m for m in caplog.messages if "no identity" in m]
    assert len(said) == 1
    assert "col_a" in said[0] and "skipped 2" in said[0]


def test_a_skipped_row_still_fills_a_hub_page_and_advances_its_cursor():
    """The row counted toward the page's LIMIT; dropping it before the
    fullness check would make a full page look short and end the paging."""
    fake = _TraceFake()
    fake.adjacency[("hub", "outgoing")] = [
        ("t0", "FLOWS"), (None, "FLOWS"), ("t2", "FLOWS"), ("t3", "FLOWS"),
    ]
    p = _make_provider(fake)
    seen, cursors, cursor = set(), [], "e:0"
    for _ in range(5):
        r = _closure(p, "hub", up=0, down=1, max_nodes=2, after_cursor=cursor)
        seen |= _edges(r)
        nxt = [f.next_cursor for f in r.frontier_down if f.urn == "hub" and f.next_cursor]
        if not nxt:
            break
        cursor = nxt[0]
        cursors.append(cursor)
    assert cursors == ["e:2", "e:4"]
    assert seen == {("hub", "t0"), ("hub", "t2"), ("hub", "t3")}


def test_a_degree_that_counts_an_identityless_edge_is_no_false_drift_or_cut():
    fake = _TraceFake()
    fake.lineage = [("col_a", "col_b", "FLOWS"), ("col_a", None, "FLOWS")]
    _fill_degrees(fake)
    p = _make_provider(fake)
    r = _closure(p, "col_a", up=0, down=1)
    assert _edges(r) == {("col_a", "col_b")}
    assert r.truncation_reason is None
    assert [f.urn for f in r.frontier_down] == []


# ── A mapped identity: unstamped entities are walked like any other ─────────

class _MappedFake(_TraceFake):
    """Handles ARE identities. A handle in ``unstamped`` carries only the
    mapped ``id`` — no ``urn`` — so a query that anchors or reads on ``urn``
    alone cannot see it, while one that reads the mapping can. Everything
    else is the shared fake."""

    def __init__(self, unstamped=()):
        super().__init__()
        self.unstamped = set(unstamped)
        self.queries = []

    def _hidden(self, cell):
        return isinstance(cell, str) and cell in self.unstamped

    async def ro_query(self, cypher, params=None, timeout=None, **kwargs):
        self.queries.append(cypher)
        params = dict(params or {})
        if "`id`" not in cypher:                       # anchors on urn alone
            for key in ("frontier", "urns", "seeds"):
                if key in params:
                    params[key] = [u for u in params[key] if not self._hidden(u)]
            if self._hidden(params.get("urn")):
                params["urn"] = "\x00no-such-urn"
        res = await super().ro_query(cypher, params=params, timeout=timeout, **kwargs)
        if "coalesce(" not in cypher:                  # reads urn alone
            res = _Result([[None if self._hidden(c) else c for c in row] for row in res.result_set])
        return res


def _mapped_provider(fake):
    p = _make_provider(fake)
    p.set_node_identity("id", None)
    return p


_FLOW = [
    ("col_up", "col_a", "FLOWS"),
    ("col_a", "col_x", "FLOWS"),       # col_x, col_y: unstamped — `id` only
    ("col_x", "col_y", "FLOWS"),
    ("col_y", "col_z", "FLOWS"),
]


def test_a_mapped_walk_goes_through_unstamped_entities():
    fake = _MappedFake(unstamped={"col_x", "col_y"})
    fake.lineage = list(_FLOW)
    _fill_degrees(fake)
    r = _closure(_mapped_provider(fake), "col_a", up=25, down=25, max_nodes=600)
    assert _edges(r) == {(s, t) for s, t, _ in _FLOW}
    assert {"col_x", "col_y", "col_z"} <= set(r.downstream_urns)
    assert r.truncation_reason is None


def test_without_the_mapping_the_same_estate_stops_at_the_unstamped_entity(caplog):
    """What the user saw, minus the 500: urn-only reads cannot see past an
    unstamped node — which is why the walk must honour the mapping."""
    fake = _MappedFake(unstamped={"col_x", "col_y"})
    fake.lineage = list(_FLOW)
    _fill_degrees(fake)
    with caplog.at_level(logging.WARNING):
        r = _closure(_make_provider(fake), "col_a", up=25, down=25, max_nodes=600)
    assert _edges(r) == {("col_up", "col_a")}
    assert any("no identity" in m for m in caplog.messages)


def test_an_unstamped_focus_is_walked_in_both_directions():
    fake = _MappedFake(unstamped={"col_x", "col_y"})
    fake.lineage = list(_FLOW)
    _fill_degrees(fake)
    r = _closure(_mapped_provider(fake), "col_x", up=25, down=25)
    assert _edges(r) == {(s, t) for s, t, _ in _FLOW}
    assert set(r.upstream_urns) == {"col_a", "col_up"}
    assert set(r.downstream_urns) == {"col_y", "col_z"}


def test_an_unstamped_container_seeds_its_unstamped_columns():
    fake = _MappedFake(unstamped={"tbl_t", "col_x"})
    fake.contain("tbl_t", "col_a")
    fake.contain("tbl_t", "col_x")
    fake.lineage = [("col_a", "col_b", "FLOWS"), ("col_x", "col_c", "FLOWS")]
    _fill_degrees(fake)
    r = _closure(_mapped_provider(fake), "tbl_t", up=1, down=1)
    assert _edges(r) == {("col_a", "col_b"), ("col_x", "col_c")}


def test_mapped_seed_pages_are_disjoint_and_resume_on_the_mapped_identity():
    fake = _MappedFake()
    for i in range(12):
        leaf, sink = f"leaf_{i:02d}", f"sink_{i:02d}"
        fake.contain("dom", leaf)
        fake.lineage.append((leaf, sink, "FLOWS"))
        if i % 2:
            fake.unstamped |= {leaf, sink}
    _fill_degrees(fake)
    p = _mapped_provider(fake)
    whole = _edges(_closure(p, "dom", max_nodes=2000))
    assert len(whole) == 12
    pages, cursor = [], None
    for _ in range(30):
        r = _closure(p, "dom", max_nodes=6, **({"seed_cursor": cursor} if cursor else {}))
        pages.append(_edges(r))
        cursor = r.seed_cursor
        if not cursor:
            break
    assert not cursor
    assert set().union(*pages) == whole
    assert sum(len(pg) for pg in pages) == len(whole)       # disjoint


def test_mapped_seed_urns_keep_the_seam_edge_into_a_held_entity():
    fake = _MappedFake(unstamped={"col_x"})
    fake.lineage = [("col_a", "col_x", "FLOWS"), ("col_x", "col_y", "FLOWS")]
    _fill_degrees(fake)
    r = _closure(_mapped_provider(fake), "col_x", up=1, down=1,
                 seed_urns=["col_x"], exclude_urns=["col_x", "col_a"])
    assert _edges(r) == {("col_a", "col_x"), ("col_x", "col_y")}
    assert "col_a" not in {n.urn for n in r.nodes}


def test_an_unstamped_hub_pages_by_cursor_under_the_mapping():
    fake = _MappedFake(unstamped={"hub_x"})
    fake.adjacency[("hub_x", "outgoing")] = [("t0", "FLOWS"), ("t1", "FLOWS"), ("t2", "FLOWS")]
    p = _mapped_provider(fake)
    seen, cursor = set(), "e:0"
    for _ in range(5):
        r = _closure(p, "hub_x", up=0, down=1, max_nodes=2, after_cursor=cursor)
        seen |= _edges(r)
        nxt = [f.next_cursor for f in r.frontier_down if f.urn == "hub_x" and f.next_cursor]
        if not nxt:
            break
        cursor = nxt[0]
    assert seen == {("hub_x", "t0"), ("hub_x", "t1"), ("hub_x", "t2")}


def test_one_request_keeps_one_identity_while_the_shared_provider_is_repointed():
    """Another data source's request re-points the shared, cached provider
    mid-walk: this walk must finish under the identity it started with."""
    fake = _MappedFake(unstamped={"col_x"})
    fake.lineage = [("col_a", "col_x", "FLOWS"), ("col_x", "col_y", "FLOWS")]
    _fill_degrees(fake)
    p = _mapped_provider(fake)
    orig = fake.ro_query

    async def repointing(cypher, params=None, timeout=None, **kwargs):
        p.set_node_identity(None, None)
        return await orig(cypher, params=params, timeout=timeout, **kwargs)

    p._ro_query = repointing
    r = _closure(p, "col_a", up=0, down=25)
    assert _edges(r) == {("col_a", "col_x"), ("col_x", "col_y")}
    assert fake.queries and all("`id`" in q for q in fake.queries)


def test_the_ancestor_cache_is_namespaced_by_a_mapped_identity_only():
    p = FalkorDBProvider(host="x", graph_name="g")
    p._resolved_containment_types = {"HAS"}
    base = p._ancestors_cache_key()
    assert re.fullmatch(r".+:ancestors:v2:[0-9a-f]{12}", base)
    p.set_node_identity("urn", None)
    assert p._ancestors_cache_key() == base
    p.set_node_identity("id", None)
    assert p._ancestors_cache_key() == base + ":id=id"


# ── The coarse lane ─────────────────────────────────────────────────────────

def test_coarse_reads_the_projection_and_skips_a_partner_with_no_identity(caplog):
    fake = _TraceFake()
    p = _make_provider(fake)

    async def proj(cypher, params=None, timeout=None, **kwargs):
        if "AS partner" in cypher and "]->(p)" in cypher:
            return _Result([
                ["tbl_b", "tbl", 3, 0, 0, None, ["FLOWS"]],
                [None, "tbl", 2, 0, 0, None, ["FLOWS"]],
            ])
        return _Result([])

    p._proj_ro_query = proj
    with caplog.at_level(logging.WARNING):
        r = _run(p.trace_closure_coarse("tbl_a", "both", "AGGREGATED", ["HAS"], 10, 5000))
    assert {(e.source_urn, e.target_urn) for e in r.edges} == {("tbl_a", "tbl_b")}
    assert r.truncation_reason is None
    assert sum("rollup cell" in m and "no identity" in m for m in caplog.messages) == 1


# ── The engine: the mapping reaches the index sweep and the walk ────────────

class _OrderProvider(_RecordingProvider):
    def __init__(self):
        super().__init__()
        self.events = []

    def set_node_identity(self, identity_property=None, name_property=None):
        self.events.append(("identity", identity_property))

    async def ensure_indices(self, entity_types):
        self.events.append(("indices", None))


def test_the_mapping_is_injected_before_the_index_sweep_indexes_it(fake_redis, no_db):
    """The sweep adds the mapped property's index per label — the index every
    mapped anchor seeks. Injected after it, the first sweep never made it."""
    p = _OrderProvider()
    e = ContextEngine(provider=p, ontology_service=_FakeOntologyService())
    e._workspace_id, e._data_source_id = "ws1", "ds1"

    async def _identity():
        return ResolvedNodeIdentity(identity_property="id")

    e._resolve_node_identity = _identity
    asyncio.new_event_loop().run_until_complete(e._resolve_ontology())
    assert p.events.index(("identity", "id")) < p.events.index(("indices", None))


class _IdentityCapturingProvider:
    """Records the identity the provider held at the moment each lane ran."""

    def __init__(self):
        self.ident = "urn"
        self.seen = []

    def set_node_identity(self, identity_property=None, name_property=None):
        self.ident = identity_property or "urn"

    def _result(self, urn):
        return TraceClosureResult(
            nodes=[], edges=[], containmentEdges=[], upstreamUrns=set(), downstreamUrns=set(),
            focus=TraceFocus(urn=urn, level=0, entityType="x"), effectiveLevel=0,
            isInherited=False, inheritedFromUrn=None, truncated=False, truncationReason=None,
        )

    async def trace_closure(self, **kwargs):
        self.seen.append(("fine", self.ident))
        return self._result(kwargs["urn"])

    async def trace_closure_coarse(self, **kwargs):
        self.seen.append(("coarse", self.ident))
        return self._result(kwargs["urn"])


class _Ontology:
    lineage_edge_types = ["FLOWS"]
    containment_edge_types = ["HAS"]
    entity_type_definitions: dict = {}


@pytest.mark.parametrize("grain", [None, "coarse"])
def test_each_lane_runs_under_its_own_requests_identity(grain):
    provider = _IdentityCapturingProvider()
    eng = object.__new__(ContextEngine)
    eng.provider = provider
    eng._node_identity = ResolvedNodeIdentity(identity_property="id")

    async def _resolve_ontology():
        provider.set_node_identity(None)    # another source's request re-pointed it meanwhile
        return _Ontology()

    eng._resolve_ontology = _resolve_ontology
    body = {"urn": "u1", **({"grain": grain} if grain else {})}
    _run(ContextEngine.trace_closure(eng, TraceClosureRequest.model_validate(body)))
    assert provider.seen == [("coarse" if grain else "fine", "id")]


# ── The urn→label warmup: an unstamped node is cached too ───────────────────

class _Pipe:
    def __init__(self, sink):
        self.sink = sink

    def hset(self, key, field, value):
        self.sink[field] = value

    def expire(self, *a):
        pass

    async def execute(self):
        return []


class _Redis:
    def __init__(self):
        self.cached = {}

    def pipeline(self, transaction=False):
        return _Pipe(self.cached)

    async def expire(self, *a):
        return True


@pytest.mark.parametrize("ident, read", [(None, "RETURN n.urn LIMIT"), ("id", "RETURN coalesce(n.`urn`, n.`id`) LIMIT")])
def test_the_label_warmup_reads_the_identity_a_lookup_will_ask_for(ident, read):
    """A focus the warmup did not cache is looked up with an UNLABELED scan
    of the whole graph. Under a mapped identity the warmup read `urn` alone,
    so every unstamped focus paid that scan on its first trace."""
    p = FalkorDBProvider(host="x", graph_name="g")
    p._redis = _Redis()
    if ident:
        p.set_node_identity(ident, None)
    seen = []

    class _Proj:
        async def ro_query(self, cypher, params=None):
            seen.append(cypher)
            if "db.labels()" in cypher:
                return _Result([["Col"]])
            if cypher.startswith("MATCH (n:Col)"):
                return _Result([["c1"], ["x9"], [None]])     # stamped, unstamped (mapped), identity-less
            return _Result([])

    p._graph = _Proj()           # in_source: the projection IS the graph
    _run(p._warmup_urn_label_cache_for_aggregation())
    fill = [q for q in seen if q.startswith("MATCH (n:Col)")]
    assert fill and read in fill[0]
    assert p._redis.cached == {"c1": "Col", "x9": "Col"}
