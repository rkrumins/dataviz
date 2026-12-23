"""A draft read from Postgres reads a page at a time, and reads what the log says (live Postgres).

A draft past ``GRAPHVER_DRAFT_OVERLAY_MAX`` changes is read by ``VersionedBranchProvider`` straight
from Postgres. Its reads used to start from every entity the draft ever wrote — and their payloads —
which a draft a half-million-row import made can't afford: they now find a page through the head
pointers (the draft's own over main's at its branch point) and load the values of that page only.

Proven on a draft that creates a container of 300 children and 90 new roots under a published graph,
renames, removes and moves published nodes, removes published lineage and adds its own; once with
main as the draft found it, once with main moved on after the draft branched (what main changed
since must not show through):

* every read answers exactly what the same read answers from the version log (heads reads off) —
  node for node, edge for edge, page for page, in the same order;
* the overlay over main's reader holds the same top level, page for page as a set;
* each read loads the values of what it serves (and their parents and ends), never the draft's.
"""
import asyncio
import contextlib
import os

import pytest
from sqlalchemy import event

from backend.app.providers.draft_overlay_provider import DraftOverlayProvider
from backend.app.providers.versioned_branch_provider import VersionedBranchProvider
from backend.app.services.versioning import db, draft_heads, models
from backend.app.services.versioning.service import GraphVersioningService
from backend.common.models.graph import EdgeQuery, NodeQuery

CONT = ["CONTAINS", "BELONGS_TO"]
LIN = ["LINEAGE"]
HUB_KIDS = 300
NEW_ROOTS = 90


def _node(eid, typ, name, **props):
    return {"op": "create", "entity_kind": "node", "entity_id": eid,
            "payload": {"urn": eid, "entityType": typ, "displayName": name, "qualifiedName": f"q.{eid}",
                        "properties": props}}


def _edge(eid, src, tgt, typ, **props):
    return {"op": "create", "entity_kind": "edge", "entity_id": eid,
            "payload": {"edgeType": typ, "sourceEntityId": src, "targetEntityId": tgt,
                        "confidence": 0.5, "properties": props}}


def _update(eid, **payload):
    return {"op": "update", "entity_kind": "node", "entity_id": eid, "payload": payload}


def _delete(kind, eid):
    return {"op": "delete", "entity_kind": kind, "entity_id": eid, "payload": None}


def _node_view(n):
    return (n.urn, n.entity_type, n.display_name, n.qualified_name, n.child_count,
            tuple(sorted((n.properties or {}).items())), n.version)


def _shape(n):
    """A node without its child count, which the overlay leaves off nodes it lists."""
    props = {k: v for k, v in (n.properties or {}).items() if k != "childCount"}
    return (n.urn, n.entity_type, n.display_name, n.qualified_name, tuple(sorted(props.items())), n.version)


def _edge_view(e):
    return (e.id, e.source_urn, e.target_urn, e.edge_type, e.confidence,
            tuple(sorted((e.properties or {}).items())), e.version)


@contextlib.contextmanager
def _from_the_log():
    """Reads with the heads' identity off: every read decided by the version log."""
    prev = os.environ.get("GRAPHVER_HEADS_INDEX_READS")
    os.environ["GRAPHVER_HEADS_INDEX_READS"] = "0"
    try:
        yield
    finally:
        if prev is None:
            os.environ.pop("GRAPHVER_HEADS_INDEX_READS", None)
        else:
            os.environ["GRAPHVER_HEADS_INDEX_READS"] = prev


class _Loads:
    """How many entity values each read loads, and how many statements it sends."""

    def __init__(self):
        self.ids, self.statements = 0, 0

    def reset(self):
        self.ids, self.statements = 0, 0


async def _build(svc, main_moves_on: bool):
    gid = (await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws1",
                                  actor="alice"))["graph_id"]
    seed = []
    for p in range(5):
        seed.append(_node(f"P{p}", "Schema", f"parent {p}"))
        for c in range(6):
            seed += [_node(f"P{p}.m{c}", "Table", f"main {p}.{c}", rank=c),
                     _edge(f"cm{p}.{c}", f"P{p}", f"P{p}.m{c}", "CONTAINS")]
    seed += [_edge(f"ml{p}", f"P{p}.m0", f"P{p}.m1", "LINEAGE") for p in range(5)]
    seed += [_node("loner", "Table", "a loner")]
    await svc.apply_ops(graph_id=gid, actor="alice", message="seed", ops=seed, containment_edge_types=CONT)

    draft = await svc.open_draft(graph_id=gid, owner="alice")
    kids = [f"H.k{i:03d}" for i in range(HUB_KIDS)]
    roots = [f"R{i:03d}" for i in range(NEW_ROOTS)]
    ops = [_node("H", "Schema", "the hub"), _edge("cH", "P0", "H", "CONTAINS")]
    ops += [_node(k, "Table", f"kid {(i * 37) % HUB_KIDS:03d}", i=i) for i, k in enumerate(kids)]
    ops += [_edge(f"cH{i:03d}", "H", k, "CONTAINS") for i, k in enumerate(kids)]
    ops += [_edge(f"kl{i:03d}", kids[i], kids[i + 1], "LINEAGE", via=i) for i in range(0, 60, 3)]
    ops += [_edge(f"xl{i}", kids[i], f"P1.m{i}", "LINEAGE") for i in range(3)]
    ops += [_node(r, "Table" if i % 3 else "View", f"root {(i * 7) % NEW_ROOTS:03d}") for i, r in enumerate(roots)]
    ops += [_edge("b1", "R000", "R001", "BELONGS_TO")]
    for start in range(0, len(ops), 200):
        await svc.apply_ops(graph_id=gid, branch_id=draft, actor="alice", containment_edge_types=CONT,
                            ops=ops[start:start + 200])
    # Published nodes: renamed (one past every other name, one before), removed, moved, its lineage cut.
    await svc.apply_ops(graph_id=gid, branch_id=draft, actor="alice", containment_edge_types=CONT, ops=[
        _update("P1.m2", displayName="zz main 1.2 renamed", properties={"edited": True}),
        _update("P2.m3", displayName="aa main 2.3 renamed"),
        _delete("node", "P4.m5"), _delete("edge", "cm4.5"),
        _delete("edge", "ml0"),
        _delete("edge", "cm1.4"), _edge("cmv", "P2", "P1.m4", "CONTAINS"),
        _delete("node", "P3"), _delete("edge", "cm3.0"), _delete("edge", "cm3.1"), _delete("edge", "cm3.2"),
        _delete("edge", "cm3.3"), _delete("edge", "cm3.4"), _delete("edge", "cm3.5"),
    ])
    # Main moves on after the draft branched: the draft reads main at its branch point.
    if main_moves_on:
        await svc.apply_ops(graph_id=gid, actor="alice", message="main moves on",
                            containment_edge_types=CONT, ops=[
                                _update("P0.m1", displayName="main 0.1 renamed on main"),
                                _node("P0.late", "Table", "late on main"),
                                _edge("cml", "P0", "P0.late", "CONTAINS"),
                                _delete("edge", "ml1"),
                                _update("loner", displayName="loner renamed on main"),
                            ])
    return gid, draft, kids, roots


async def _run(main_moves_on: bool) -> None:
    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    gid, draft, kids, roots = await _build(svc, main_moves_on)
    main = await svc.main_branch_id(gid)

    loads = _Loads()
    values_at = GraphVersioningService._values_at

    async def counting_values_at(self, s, graph_id, branch_id, ids, seq):
        ids = list(ids)
        loads.ids += len(set(ids))
        return await values_at(self, s, graph_id, branch_id, ids, seq)

    def count_statement(*_a, **_k):
        loads.statements += 1

    pg = VersionedBranchProvider(svc, graph_id=gid, branch_id=draft)
    overlay = DraftOverlayProvider(VersionedBranchProvider(svc, graph_id=gid, branch_id=main),
                                   svc=svc, graph_id=gid, branch_id=draft)
    for p in (pg, overlay):
        p.set_containment_edge_types(CONT)

    engine = db.get_engine().sync_engine

    async def both(call, *, served=None, most=None):
        """``call`` on the draft from the heads, bounded, and the same call from the log."""
        loads.reset()
        GraphVersioningService._values_at = counting_values_at
        event.listen(engine, "before_cursor_execute", count_statement)
        try:
            got = await call()
        finally:
            GraphVersioningService._values_at = values_at
            event.remove(engine, "before_cursor_execute", count_statement)
        if most is not None:
            assert loads.ids <= most, (loads.ids, most)
            assert loads.statements <= 40, loads.statements
        with _from_the_log():
            want = await call()
        return got, want

    # ── the top level, page by page, each reader with its own cursor: the log's, and the
    # overlay's as a set ──
    pages, cursor, log_cursor = [], None, None
    for _ in range(40):
        got, want = await both(lambda: pg.get_top_level_or_orphan_nodes(limit=7, cursor=cursor),
                               most=7 * 3)
        with _from_the_log():
            want = await pg.get_top_level_or_orphan_nodes(limit=7, cursor=log_cursor)
        assert [_node_view(n) for n in got.nodes] == [_node_view(n) for n in want.nodes], cursor
        assert got.has_more == want.has_more
        pages.append(got)
        if not got.has_more:
            break
        cursor, log_cursor = got.next_cursor, want.next_cursor
    top = [n for p in pages for n in p.nodes]
    assert len({n.urn for n in top}) == len(top)
    names = [n.display_name for n in top]
    assert names == sorted(names)
    tops = {n.urn for n in top}
    assert {"P0", "P1", "P2", "P4", "H"} - tops == {"H"} and "P3" not in tops
    assert set(roots) - {"R001"} <= tops and "R001" not in tops          # under R000 (BELONGS_TO)
    assert "loner" in tops and next(n for n in top if n.urn == "loner").display_name == "a loner"
    over, cursor = [], None
    for _ in range(60):
        page = await overlay.get_top_level_or_orphan_nodes(limit=7, cursor=cursor)
        over += page.nodes
        if not page.has_more:
            break
        cursor = page.next_cursor
    assert {_shape(n) for n in over} == {_shape(n) for n in top}

    # ── nodes by type, by urn, and a search ──
    for types in (["Table"], ["View"], ["Schema"]):
        for offset in (0, 13, 26, 39, 260):
            got, want = await both(lambda: pg.get_nodes(NodeQuery(entity_types=types, limit=13, offset=offset)),
                                   most=13 * 3)
            assert [_node_view(n) for n in got] == [_node_view(n) for n in want], (types, offset)
    urns = ["P1.m2", "P2.m3", "P4.m5", "P0.m1", kids[5], roots[3], "nope"]
    got, want = await both(lambda: pg.get_nodes(NodeQuery(urns=urns, limit=20)), most=20)
    assert [_node_view(n) for n in got] == [_node_view(n) for n in want]
    assert {n.urn for n in got} == {"P1.m2", "P2.m3", "P0.m1", kids[5], roots[3]}
    assert next(n for n in got if n.urn == "P0.m1").display_name == "main 0.1"
    for q in ("kid 01", "renamed", "main 3", "q.r"):
        got, want = await both(lambda: pg.search_nodes(q, limit=10), most=10 * 3)
        assert [_node_view(n) for n in got] == [_node_view(n) for n in want], q
    got, _want = await both(lambda: pg.search_nodes("renamed", limit=10))
    assert {n.urn for n in got} == {"P1.m2", "P2.m3"}

    # ── one node at a time ──
    for urn in ("H", "P0", "P1.m2", kids[7], roots[0], "P4.m5", "P3", "P0.late", "nope"):
        got, want = await both(lambda: pg.get_node(urn), most=4)
        assert (got and _node_view(got)) == (want and _node_view(want)), urn
    hub = await pg.get_node("H")
    assert hub.properties["childCount"] == HUB_KIDS
    assert await pg.get_node("P4.m5") is None and await pg.get_node("P0.late") is None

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
    moved = await pg.get_children_with_edges("P2", edge_types=CONT, limit=50)
    assert "P1.m4" in {c.urn for c in moved.children}
    got, want = await both(lambda: pg.get_children_with_edges(
        "H", edge_types=CONT, lineage_edge_types=LIN, limit=20, offset=40, lineage_scope="siblings"), most=20 * 4 + 10)
    assert {_edge_view(e) for e in got.lineage_edges} == {_edge_view(e) for e in want.lineage_edges}
    assert got.lineage_edges

    # ── edges by their ends, and by type ──
    for q in (EdgeQuery(anyUrns=[kids[0]], limit=50),
              EdgeQuery(sourceUrns=["P0", "P1", "P2"], edgeTypes=["CONTAINS"], limit=50),
              EdgeQuery(targetUrns=["P1.m1", "P1.m0", "P0.m1"], limit=50),
              EdgeQuery(anyUrns=["P0.m0", "P0.m1", "P1.m0"], edgeTypes=["LINEAGE"], limit=50),
              EdgeQuery(sourceUrns=["H"], targetUrns=kids[:9], limit=5, offset=3),
              EdgeQuery(edgeTypes=["LINEAGE"], limit=9, offset=0),
              EdgeQuery(edgeTypes=["LINEAGE"], limit=9, offset=18),
              EdgeQuery(edgeTypes=["BELONGS_TO", "CONTAINS"], limit=25, offset=225)):
        got, want = await both(lambda: pg.get_edges(q), most=60 * 3)
        assert [_edge_view(e) for e in got] == [_edge_view(e) for e in want], q

    # ── a trace, an expand and the roll-up the bootstrap asks for ──
    got, want = await both(lambda: pg.trace_at_level(
        kids[3], 0, 3, 3, LIN, CONT, max_nodes=50, timeout_ms=10_000, include_containment_edges=True))
    assert {_node_view(n) for n in got.nodes} == {_node_view(n) for n in want.nodes}
    assert {_edge_view(e) for e in got.edges} == {_edge_view(e) for e in want.edges}
    assert {_edge_view(e) for e in got.containment_edges} == {_edge_view(e) for e in want.containment_edges}
    got, want = await both(lambda: pg.expand_aggregated(
        "H", "P1", 1, LIN, CONT, max_nodes=500, timeout_ms=10_000, include_containment_edges=True))
    assert {_node_view(n) for n in got.nodes} == {_node_view(n) for n in want.nodes}
    assert {_edge_view(e) for e in got.edges} == {_edge_view(e) for e in want.edges}
    roots_now = sorted(tops)
    got, want = await both(lambda: pg.get_aggregated_edges_between(roots_now, roots_now, None, CONT, LIN))
    assert sorted((e.source_urn, e.target_urn, e.edge_count) for e in got.aggregated_edges) == \
        sorted((e.source_urn, e.target_urn, e.edge_count) for e in want.aggregated_edges)
    await db.dispose_engine()


@pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres to run")
@pytest.mark.parametrize("main_moves_on", [False, True], ids=["main_still", "main_moved_on"])
def test_a_draft_read_from_postgres_reads_a_page_at_a_time_and_reads_like_the_log(main_moves_on):
    asyncio.run(_run(main_moves_on))


async def _held_twice() -> None:
    """A child held through two containment types is one child, read from the draft's heads as from
    the log: a second type declared containment later, or a legacy copy, leaves such a pair."""
    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    gid = (await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws1",
                                  actor="alice"))["graph_id"]
    await svc.apply_ops(graph_id=gid, actor="alice", message="seed", containment_edge_types=["CONTAINS"], ops=[
        _node("P", "Schema", "parent"), _node("Q", "Schema", "middle"), _node("d", "Table", "leaf"),
        _edge("cPQ", "P", "Q", "CONTAINS"), _edge("cQd", "Q", "d", "CONTAINS")])
    draft = await svc.open_draft(graph_id=gid, owner="alice")
    # Written where only CONTAINS is containment; read below where HOLDS is too.
    await svc.apply_ops(graph_id=gid, branch_id=draft, actor="alice", containment_edge_types=["CONTAINS"],
                        ops=[_edge("hPQ", "P", "Q", "HOLDS"), _edge("hQd", "Q", "d", "HOLDS")])
    held = ["CONTAINS", "HOLDS"]
    pg = VersionedBranchProvider(svc, graph_id=gid, branch_id=draft)
    pg.set_containment_edge_types(held)

    async def counts():
        top = (await pg.get_top_level_or_orphan_nodes(limit=10)).nodes
        page = await pg.get_children_with_edges("P", edge_types=held, limit=10)
        return {"P's top-level row": next(n for n in top if n.urn == "P").properties["childCount"],
                "P": (await pg.get_node("P")).properties["childCount"],
                "Q": (await pg.get_node("Q")).properties["childCount"],
                "Q's row on P's page": next(c for c in page.children if c.urn == "Q").properties["childCount"]}

    asked = []
    child_counts = draft_heads.child_counts

    async def counting(*a, **k):
        asked.append(1)
        return await child_counts(*a, **k)

    draft_heads.child_counts = counting
    try:
        from_heads = await counts()
        assert len(asked) >= 3, "the draft's heads didn't answer its counts"
        with _from_the_log():
            from_log = await counts()
    finally:
        draft_heads.child_counts = child_counts
    one_each = {"P's top-level row": 1, "P": 1, "Q": 1, "Q's row on P's page": 1}
    assert from_log == one_each, from_log
    assert from_heads == one_each, from_heads
    await db.dispose_engine()


@pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres to run")
def test_a_draft_read_from_postgres_counts_a_child_held_twice_once():
    asyncio.run(_held_twice())
