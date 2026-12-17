"""The published graph read from Postgres reads a page at a time, through its head pointers (live Postgres).

While FalkorDB can't serve a published graph (its first load, a copy holding only the empty first
version, a reload after unloading, waiting for room, a move), the canvas reads it from Postgres.
Those reads used to start from every version of every entity (the version log), which a graph of
millions can't afford: the first page timed out, and the canvas retried for as long as the copy
took to land. They now find a page through main's head pointers, in name order through the names the
heads carry, and load the values of that page only.

Proven on a published graph with containers, lineage, renames, removals, a move, a removed parent,
and names that tie, differ only in case, are empty or missing, or sort past ASCII:

* every read answers what the same read answers from the version log (heads reads off) — node for
  node, edge for edge, page for page, in the same order — without scanning the log for its ids;
* while the top level's name order is still being found (at millions of nodes, a pass over them all,
  once a version), or after finding it failed, its first page comes at once in id order, and pages
  on in id order, rather than telling the canvas to try again;
* a search finds the names that start with the text, whatever their case, and exact urns and
  qualified names; matches inside a name come back once FalkorDB serves the graph;
* a graph whose heads aren't named yet lists in id order and searches exact urns and qualified names
  only, still without scanning the log;
* with the heads' reads switched off, the log answers, as before.
"""
import asyncio
import os

import pytest
from sqlalchemy import event, text

from backend.app.providers.versioned_branch_provider import VersionedBranchProvider
from backend.app.services.versioning import config, db, draft_heads, models
from backend.app.services.versioning.service import GraphVersioningService
from backend.common.models.graph import EdgeQuery, NodeQuery
from backend.tests.integration.test_draft_postgres_reads import (
    _delete,
    _edge,
    _edge_view,
    _from_the_log,
    _Loads,
    _node_view,
    _update,
)

CONT = ["CONTAINS", "BELONGS_TO"]
LIN = ["LINEAGE"]
HUB_KIDS = 120
ROOTS = 48
#: The first roots' names: apart only by case, past ASCII, tied, empty, missing.
ODD = ["alpha", "Alpha", "ALPHA", "alpine", "Ålpha", "émile", "Ωmega", "same", "same", "same", "", None]


def _node(eid, typ, name, **props):
    """A node named ``name``; ``None``: one with no name at all."""
    payload = {"urn": eid, "entityType": typ, "qualifiedName": f"q.{eid}", "properties": props}
    if name is not None:
        payload["displayName"] = name
    return {"op": "create", "entity_kind": "node", "entity_id": eid, "payload": payload}


async def _build(svc):
    gid = (await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws1",
                                  actor="alice"))["graph_id"]
    ops = []
    for p in range(5):
        ops.append(_node(f"P{p}", "Schema", f"parent {p}"))
        for c in range(6):
            ops += [_node(f"P{p}.m{c}", "Table", f"main {p}.{c}", rank=c),
                    _edge(f"cm{p}.{c}", f"P{p}", f"P{p}.m{c}", "CONTAINS")]
    ops += [_edge(f"ml{p}", f"P{p}.m0", f"P{p}.m1", "LINEAGE") for p in range(5)]
    kids = [f"H.k{i:03d}" for i in range(HUB_KIDS)]
    ops += [_node("H", "Schema", "the hub"), _edge("cH", "P0", "H", "CONTAINS")]
    ops += [_node(k, "Table", "twin" if i % 10 == 0 else f"kid {(i * 37) % HUB_KIDS:03d}", i=i)
            for i, k in enumerate(kids)]
    ops += [_edge(f"cH{i:03d}", "H", k, "CONTAINS") for i, k in enumerate(kids)]
    ops += [_edge(f"kl{i:03d}", kids[i], kids[i + 1], "LINEAGE", via=i) for i in range(0, 60, 3)]
    roots = [f"R{i:03d}" for i in range(ROOTS)]
    names = ODD + [f"root {(i * 7) % ROOTS:03d}" for i in range(len(ODD), ROOTS)]
    ops += [_node(r, ("Table", "View", "Dataset")[i % 3], names[i]) for i, r in enumerate(roots)]
    ops += [_edge("b1", "R020", "R021", "BELONGS_TO"), _node("loner", "Table", "a loner")]
    for start in range(0, len(ops), 200):
        await svc.apply_ops(graph_id=gid, actor="alice", message="seed", ops=ops[start:start + 200],
                            containment_edge_types=CONT)
    # Its history: renamed past every other name and before every other, a name emptied, a node
    # removed, lineage cut, a node moved, a parent removed (its children are orphans now).
    await svc.apply_ops(graph_id=gid, actor="alice", message="edits", containment_edge_types=CONT, ops=[
        _update("P1.m2", displayName="zz main 1.2 renamed", properties={"edited": True}),
        _update("P2.m3", displayName="aa main 2.3 renamed"),
        _update("R030", displayName=""),
        _delete("node", "P4.m5"), _delete("edge", "cm4.5"),
        _delete("edge", "ml0"),
        _delete("edge", "cm1.4"), _edge("cmv", "P2", "P1.m4", "CONTAINS"),
        _delete("node", "P3"), *(_delete("edge", f"cm3.{c}") for c in range(6)),
    ])
    return gid, kids, roots


async def _run() -> None:
    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    gid, kids, roots = await _build(svc)
    main = await svc.main_branch_id(gid)

    loads, scans = _Loads(), []
    values_at = GraphVersioningService._values_at
    latest_live_ids = GraphVersioningService._latest_live_ids

    async def counting_values_at(self, s, graph_id, branch_id, ids, seq):
        ids = list(ids)
        loads.ids += len(set(ids))
        return await values_at(self, s, graph_id, branch_id, ids, seq)

    async def scanning(self, s, model, *a, **k):
        scans.append(model.__name__)
        return await latest_live_ids(self, s, model, *a, **k)

    def count_statement(*_a, **_k):
        loads.statements += 1

    pg = VersionedBranchProvider(svc, graph_id=gid, branch_id=main)
    pg.set_containment_edge_types(CONT)
    engine = db.get_engine().sync_engine

    async def heads(call, *, most=None):
        """``call`` on main through its heads: no scan of the log, the values of its page only."""
        loads.reset()
        scans.clear()
        GraphVersioningService._values_at = counting_values_at
        GraphVersioningService._latest_live_ids = scanning
        event.listen(engine, "before_cursor_execute", count_statement)
        try:
            got = await call()
        finally:
            GraphVersioningService._values_at = values_at
            GraphVersioningService._latest_live_ids = latest_live_ids
            event.remove(engine, "before_cursor_execute", count_statement)
        assert scans == [], f"scanned the log for {scans}"
        if most is not None:
            assert loads.ids <= most, (loads.ids, most)
            assert loads.statements <= 40, loads.statements
        return got

    async def both(call, *, most=None):
        """``call`` through the heads, and the same call from the log."""
        got = await heads(call, most=most)
        with _from_the_log():
            want = await call()
        return got, want

    async def in_id_order(urns):
        """``urns`` (each node's id, here) as the database orders ids: its own collation's order."""
        async with db.graphver_session() as s:
            return [r[0] for r in (await s.execute(
                text("SELECT u FROM unnest(CAST(:u AS text[])) u ORDER BY u"), {"u": list(urns)})).all()]

    # ── the top level, page by page with its own cursor, against the log's in one page ──
    with _from_the_log():
        everything = (await pg.get_top_level_or_orphan_nodes(limit=1000)).nodes
    pages, cursor = [], None
    for i in range(40):
        got = await heads(lambda: pg.get_top_level_or_orphan_nodes(limit=7, cursor=cursor), most=7 * 3)
        assert [_node_view(n) for n in got.nodes] == [_node_view(n) for n in everything[i * 7:(i + 1) * 7]], i
        assert got.has_more == ((i + 1) * 7 < len(everything)), i
        pages.append(got)
        if not got.has_more:
            break
        cursor = got.next_cursor
    top = [n for p in pages for n in p.nodes]
    assert [_node_view(n) for n in top] == [_node_view(n) for n in everything]
    names = [n.display_name or "" for n in top]
    assert names == sorted(names)
    tops = {n.urn for n in top}
    assert "P3" not in tops and {f"P3.m{c}" for c in range(6)} <= tops
    assert {"loner", "R000", "R004", "R010", "R011", "R030"} <= tops and "H" not in tops

    # ── the top level while its name order is still being found (at millions of nodes, a pass over
    # them all, once a version), and after finding it failed: its first page comes at once, in id
    # order, and pages on in id order, rather than telling the canvas to try again ──
    by_urn = {n.urn: n for n in everything}
    id_order = await in_id_order(by_urn)
    walk, wait, ordered = draft_heads.top_level_page, getattr(draft_heads, "MAIN_ORDER_WAIT_SECS", None), []
    answer = config.CHANGE_LIST_ANSWER_SECS
    held = asyncio.Event()

    async def ordering(s, d, **k):
        if k.get("limit") == draft_heads.KEPT:          # the name order's own pass
            ordered.append(d.head)
            await held.wait()
        return await walk(s, d, **k)

    async def failing(s, d, **k):
        if k.get("limit") == draft_heads.KEPT:
            ordered.append(d.head)
            raise RuntimeError("the pass ran out of time")
        return await walk(s, d, **k)

    draft_heads.ORDERS.clear()
    draft_heads.top_level_page, draft_heads.MAIN_ORDER_WAIT_SECS = ordering, 0.2
    config.CHANGE_LIST_ANSWER_SECS = 1.0
    try:
        first = await heads(lambda: pg.get_top_level_or_orphan_nodes(limit=7), most=7 * 3)
        assert [_node_view(n) for n in first.nodes] == [_node_view(by_urn[u]) for u in id_order[:7]]
        assert first.has_more and first.next_cursor.startswith(draft_heads.ID_CURSOR)
        second = await heads(lambda: pg.get_top_level_or_orphan_nodes(limit=7, cursor=first.next_cursor),
                             most=7 * 3)
        assert [n.urn for n in second.nodes] == id_order[7:14]
        held.set()                                       # found: the next first page is in name order
        draft_heads.MAIN_ORDER_WAIT_SECS = 30.0
        again = await heads(lambda: pg.get_top_level_or_orphan_nodes(limit=7), most=7 * 3)
        assert [_node_view(n) for n in again.nodes] == [_node_view(n) for n in everything[:7]]
        assert len(ordered) == 1, ordered                # found once, for every reader of the version

        draft_heads.ORDERS.clear()
        ordered.clear()
        draft_heads.top_level_page, draft_heads.MAIN_ORDER_WAIT_SECS = failing, 0.2
        for _ in range(3):
            got = await heads(lambda: pg.get_top_level_or_orphan_nodes(limit=7), most=7 * 3)
            assert [n.urn for n in got.nodes] == id_order[:7]
        assert len(ordered) == 1, ordered                # not tried again at once
    finally:
        draft_heads.top_level_page, config.CHANGE_LIST_ANSWER_SECS = walk, answer
        if wait is None:
            del draft_heads.MAIN_ORDER_WAIT_SECS
        else:
            draft_heads.MAIN_ORDER_WAIT_SECS = wait
        draft_heads.ORDERS.clear()

    # ── nodes by type, of every type, and by urn ──
    for types in (["Table"], ["View"], ["Dataset"], ["Schema"], ["Table", "View"], None):
        for offset in (0, 13, 26, 39, 130):
            got, want = await both(lambda: pg.get_nodes(NodeQuery(entity_types=types, limit=13, offset=offset)),
                                   most=13 * 3)
            assert [_node_view(n) for n in got] == [_node_view(n) for n in want], (types, offset)
    urns = ["P1.m2", "P2.m3", "P4.m5", "P0.m1", kids[5], roots[3], "R030", "nope"]
    got, want = await both(lambda: pg.get_nodes(NodeQuery(urns=urns, limit=20)), most=20)
    assert [_node_view(n) for n in got] == [_node_view(n) for n in want]
    assert {n.urn for n in got} == {"P1.m2", "P2.m3", "P0.m1", kids[5], roots[3], "R030"}

    # ── a search: names that start with the text, whatever their case; exact urns and qualified
    # names. Not what the log finds (any text inside), so not against it ──
    async def found(q, limit=10):
        return [n.urn for n in await heads(lambda: pg.search_nodes(q, limit=limit), most=limit * 3)]

    alp = await found("alp")
    assert sorted(alp) == ["R000", "R001", "R002", "R003"], alp          # alpha, Alpha, ALPHA, alpine
    assert await found("ALP") == alp and await found("  Alp ") == alp
    assert await found("Ålp") == ["R004"]
    assert await found("same") == ["R007", "R008", "R009"]               # a tie: in id order
    assert await found("main 1.") == ["P1.m0", "P1.m1", "P1.m3", "P1.m4", "P1.m5"]
    assert await found("lph") == []                     # inside a name: once FalkorDB serves the graph
    assert await found("P1.m2") == ["P1.m2"]            # an exact urn
    assert await found("q.P0") == ["P0"]                # an exact qualified name...
    assert await found("q.P0.m") == []                  # ...matched whole
    kid_names = sorted((f"kid {(i * 37) % HUB_KIDS:03d}", k) for i, k in enumerate(kids) if i % 10)
    assert await found("kid", limit=4) == [k for _name, k in kid_names[:4]]   # the first of many
    top_alp = await heads(lambda: pg.get_top_level_or_orphan_nodes(search_query="alp", limit=10), most=10 * 3)
    assert sorted(n.urn for n in top_alp.nodes) == ["R000", "R001", "R002", "R003"]

    # ── one node at a time ──
    for urn in ("H", "P0", "P1.m2", kids[7], roots[0], "P4.m5", "P3", "R030", "nope"):
        got, want = await both(lambda: pg.get_node(urn), most=4)
        assert (got and _node_view(got)) == (want and _node_view(want)), urn
    assert (await pg.get_node("H")).properties["childCount"] == HUB_KIDS

    # ── a container's children, a page at a time ──
    for parent, total in (("H", HUB_KIDS), ("P0", 7), ("P1", 5), ("P2", 7), ("P3", 0), ("P4", 5)):
        seen = []
        for offset in range(0, total + 1, 30):
            got, want = await both(lambda: pg.get_children_with_edges(
                parent, edge_types=CONT, lineage_edge_types=LIN, limit=30, offset=offset), most=30 * 4 + 10)
            assert [_node_view(c) for c in got.children] == [_node_view(c) for c in want.children], parent
            assert [_edge_view(e) for e in got.containment_edges] == [_edge_view(e) for e in want.containment_edges]
            assert {_edge_view(e) for e in got.lineage_edges} == {_edge_view(e) for e in want.lineage_edges}
            assert (got.total_children, got.has_more, got.next_offset) == \
                (want.total_children, want.has_more, want.next_offset), (parent, offset)
            assert got.total_children == total, (parent, got.total_children)
            seen += got.children
        assert len({c.urn for c in seen}) == total

    # ── edges by their ends, by type, and all of them ──
    for q in (EdgeQuery(anyUrns=[kids[0]], limit=50),
              EdgeQuery(sourceUrns=["P0", "P1", "P2"], edgeTypes=["CONTAINS"], limit=50),
              EdgeQuery(targetUrns=["P1.m1", "P1.m0", "P0.m1"], limit=50),
              EdgeQuery(anyUrns=["P0.m0", "P0.m1", "P1.m0"], edgeTypes=["LINEAGE"], limit=50),
              EdgeQuery(sourceUrns=["H"], targetUrns=kids[:9], limit=5, offset=3),
              EdgeQuery(edgeTypes=["LINEAGE"], limit=9, offset=0),
              EdgeQuery(edgeTypes=["LINEAGE"], limit=9, offset=18),
              EdgeQuery(edgeTypes=["BELONGS_TO", "CONTAINS"], limit=25, offset=100),
              EdgeQuery(limit=30, offset=60)):
        got, want = await both(lambda: pg.get_edges(q), most=60 * 3)
        assert [_edge_view(e) for e in got] == [_edge_view(e) for e in want], q

    # ── a trace, an expand and the roll-up the canvas's first view asks for ──
    got, want = await both(lambda: pg.trace_at_level(
        kids[3], 0, 3, 3, LIN, CONT, max_nodes=50, timeout_ms=10_000, include_containment_edges=True))
    assert {_node_view(n) for n in got.nodes} == {_node_view(n) for n in want.nodes}
    assert {_edge_view(e) for e in got.edges} == {_edge_view(e) for e in want.edges}
    got, want = await both(lambda: pg.expand_aggregated(
        "H", "P1", 1, LIN, CONT, max_nodes=500, timeout_ms=10_000, include_containment_edges=True))
    assert {_node_view(n) for n in got.nodes} == {_node_view(n) for n in want.nodes}
    assert {_edge_view(e) for e in got.edges} == {_edge_view(e) for e in want.edges}
    roots_now = sorted(tops)
    got, want = await both(lambda: pg.get_aggregated_edges_between(roots_now, roots_now, None, CONT, LIN))
    assert sorted((e.source_urn, e.target_urn, e.edge_count) for e in got.aggregated_edges) == \
        sorted((e.source_urn, e.target_urn, e.edge_count) for e in want.aggregated_edges)

    # ── heads not named yet (a graph made before the column, its backfill to come): id order, and
    # exact matches only — still through the heads, never the log ──
    async with db.graphver_session() as s:
        await s.execute(text("UPDATE graphver.entity_heads SET display_name = NULL WHERE graph_id = :g"),
                        {"g": gid})
        await s.execute(text("UPDATE graphver.graphs SET heads_names_at = NULL WHERE id = :g"), {"g": gid})

    listed, cursor = [], None
    for _ in range(40):
        page = await heads(lambda: pg.get_top_level_or_orphan_nodes(limit=7, cursor=cursor), most=7 * 3)
        listed += page.nodes
        if not page.has_more:
            break
        cursor = page.next_cursor
    assert [_node_view(n) for n in listed] == [_node_view(by_urn[u]) for u in id_order]
    with _from_the_log():
        tables = await in_id_order(
            n.urn for n in await pg.get_nodes(NodeQuery(entity_types=["Table"], limit=1000)))
    got = await heads(lambda: pg.get_nodes(NodeQuery(entity_types=["Table"], limit=13, offset=13)), most=13 * 3)
    assert [n.urn for n in got] == tables[13:26]
    assert await found("alp") == []
    assert await found("P1.m2") == ["P1.m2"] and await found("q.P0") == ["P0"]

    # ── with the heads' reads switched off, the log answers ──
    scans.clear()
    GraphVersioningService._latest_live_ids = scanning
    try:
        with _from_the_log():
            await pg.get_top_level_or_orphan_nodes(limit=7)
    finally:
        GraphVersioningService._latest_live_ids = latest_live_ids
    assert scans, "with the heads' reads off, the log answers"
    await db.dispose_engine()


@pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres to run")
def test_the_published_graph_read_from_postgres_reads_a_page_at_a_time_through_its_heads(monkeypatch):
    monkeypatch.setenv("GRAPHVER_HEADS_INDEX_READS", "1")       # read through them, whatever runs this
    asyncio.run(_run())
