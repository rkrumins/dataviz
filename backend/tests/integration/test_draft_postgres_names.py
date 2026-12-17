"""A large draft read from Postgres reads in name order through the names its heads carry (live Postgres).

A draft past ``GRAPHVER_DRAFT_OVERLAY_MAX`` changes is read from Postgres a page at a time, through
its own head pointers over main's (:mod:`draft_heads`). Its names used to be read from version rows,
one per node of every layer, to put a page in name order: a pass over every node of the published
graph too, which at millions of nodes outlasts a read. So a draft of a graph past
``GRAPHVER_DRAFT_PG_MAIN_MAX`` was built whole in each web process instead. The heads carry their
names now (``ix_heads_names``), main's and each draft's: a draft reads as main does, a walk of each
layer in name order, the draft's own heads shadowing main's.

Proven on a draft over a published graph whose names tie, differ only in case, are empty, missing
or past ASCII; the draft creates, renames, removes, moves and re-parents nodes, and creates one it
then removes. Once with main as the draft found it, once with main moved on since (what main
changed after the draft branched must not show through):

* every read answers what the same read answers from the version log (heads reads off), page for
  page, in the same order, without scanning the log;
* the order is the heads' names', each layer's: names changed under main's heads and the draft's
  move the pages, except where an upper layer shadows them;
* a search finds the names that start with the text, whatever their case, and exact urns and
  qualified names, as the draft has them: a node it renamed by its new name only, one it removed
  not at all, what main changed after it branched as it stood then;
* a large draft is read from Postgres whatever the published graph's size once the cap on main's
  size is ``0``, and a cap set back is kept.
"""
import asyncio
import os

import pytest
from sqlalchemy import event, text

from backend.app.providers.versioned_branch_provider import VersionedBranchProvider
from backend.app.services.versioning import config, db, draft_heads, models
from backend.app.services.versioning.service import GraphVersioningService
from backend.common.models.graph import NodeQuery
from backend.tests.integration.test_draft_postgres_reads import (
    _delete,
    _edge,
    _from_the_log,
    _Loads,
    _node_view,
    _update,
)
from backend.tests.integration.test_main_postgres_reads import _build as _build_main
from backend.tests.integration.test_main_postgres_reads import _node

CONT = ["CONTAINS", "BELONGS_TO"]
LIN = ["LINEAGE"]
#: The draft's new roots' names: among main's, apart by case, tied with them, empty, missing.
NEW = ["alpha", "Alpha draft", "ALPHA", "", None, "zeta", "same", "émile", "Ωmega", "main 1.9 draft",
       "a loner", "kid 050"]


async def _build(svc, main_moves_on: bool):
    gid, kids, roots = await _build_main(svc)
    draft = await svc.open_draft(graph_id=gid, owner="alice")
    news = [f"N{i:02d}" for i in range(len(NEW))]
    ops = [_node(n, ("Table", "View", "Dataset")[i % 3], NEW[i]) for i, n in enumerate(news)]
    ops += [_node("D", "Schema", "alpha container")]
    ops += [_node(f"D.k{i:02d}", "Table", f"draft kid {(i * 7) % 20:02d}") for i in range(20)]
    ops += [_edge(f"cD{i:02d}", "D", f"D.k{i:02d}", "CONTAINS") for i in range(20)]
    ops += [_node("gone", "Table", "alpha gone")]
    await svc.apply_ops(graph_id=gid, branch_id=draft, actor="alice", containment_edge_types=CONT, ops=ops)
    await svc.apply_ops(graph_id=gid, branch_id=draft, actor="alice", containment_edge_types=CONT, ops=[
        _update("R000", displayName="zz alpha renamed"),           # main's "alpha", renamed past all
        _update("P0.m3", displayName="aa main 0.3 renamed"),        # ...and before all
        _update("R020", displayName=""),                            # a name emptied
        _update(kids[5], displayName="alpha kid"),                  # a child, renamed into a search
        _delete("node", "R001"),                                    # main's "Alpha", removed
        _delete("node", "P0.m4"), _delete("edge", "cm0.4"),
        _delete("node", kids[10]), _delete("edge", "cH010"),
        _delete("edge", "cm2.0"), _edge("cDm", "D", "P2.m0", "CONTAINS"),   # moved under the draft's
        _delete("edge", "cm0.5"),                                   # P0.m5: top level now
        _edge("cNR", "N00", "R002", "CONTAINS"),                    # R002 ("ALPHA"): not any more
        _delete("node", "gone"),                                    # created, then removed
    ])
    if main_moves_on:
        # After the draft branched: the draft reads main as it stood then.
        await svc.apply_ops(graph_id=gid, actor="alice", message="main moves on",
                            containment_edge_types=CONT, ops=[
                                _update("R003", displayName="beta on main"),     # "alpine" at the branch point
                                _update("R000", displayName="aaa on main"),      # the draft's rename wins
                                _delete("node", "R004"),                         # "Ålpha": still the draft's
                                _node("late", "Table", "alpha late on main"),
                                _delete("edge", "cm1.0"),                        # P1.m0 under P1 in the draft
                            ])
    return gid, draft, kids, news


async def _run(main_moves_on: bool) -> None:
    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    gid, draft, kids, news = await _build(svc, main_moves_on)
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

    pg = VersionedBranchProvider(svc, graph_id=gid, branch_id=draft)
    pg.set_containment_edge_types(CONT)
    engine = db.get_engine().sync_engine

    async def heads(call, *, most=None):
        """``call`` on the draft through its heads: no scan of the log, the values of its page only."""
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
        got = await heads(call, most=most)
        with _from_the_log():
            want = await call()
        return got, want

    async def top_level(limit=7):
        pages, cursor = [], None
        for _ in range(60):
            page = await heads(lambda: pg.get_top_level_or_orphan_nodes(limit=limit, cursor=cursor),
                               most=limit * 3)
            pages.append(page)
            if not page.has_more:
                break
            cursor = page.next_cursor
        return pages

    async def in_id_order(urns):
        """``urns`` (each node's id, here) as the database orders ids: its own collation's order."""
        async with db.graphver_session() as s:
            return [r[0] for r in (await s.execute(
                text("SELECT u FROM unnest(CAST(:u AS text[])) u ORDER BY u"), {"u": list(urns)})).all()]

    # ── the top level, page by page, against the log's in one page ──
    with _from_the_log():
        everything = (await pg.get_top_level_or_orphan_nodes(limit=1000)).nodes
    pages = await top_level()
    for i, page in enumerate(pages):
        assert [_node_view(n) for n in page.nodes] == [_node_view(n) for n in everything[i * 7:(i + 1) * 7]], i
        assert page.has_more == ((i + 1) * 7 < len(everything)), i
    top = {n.urn: n for p in pages for n in p.nodes}
    assert len(top) == len(everything)
    assert {"D", "P0.m5", *news} <= set(top)
    assert not {"R001", "R002", "gone", "late", "P0.m4"} & set(top)
    assert top["R000"].display_name == "zz alpha renamed"
    if main_moves_on:
        assert "R004" in top and top["R003"].display_name == "alpine" and "P1.m0" not in top

    # ── the top level while its name order is still being found (a pass over every layer's nodes,
    # once a version of the draft, which an import into it moves every few seconds), and after
    # finding it failed: its first page at once in id order, and pages on in id order, as main's ──
    by_urn = {n.urn: n for n in everything}
    id_order = await in_id_order(by_urn)
    walk, wait, ordered = draft_heads.top_level_page, draft_heads.ORDER_WAIT_SECS, []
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
    draft_heads.top_level_page, draft_heads.ORDER_WAIT_SECS = ordering, 0.2
    config.CHANGE_LIST_ANSWER_SECS = 1.0
    try:
        first = await heads(lambda: pg.get_top_level_or_orphan_nodes(limit=7), most=7 * 3)
        assert [_node_view(n) for n in first.nodes] == [_node_view(by_urn[u]) for u in id_order[:7]]
        assert first.has_more and first.next_cursor.startswith(draft_heads.ID_CURSOR)
        second = await heads(lambda: pg.get_top_level_or_orphan_nodes(limit=7, cursor=first.next_cursor),
                             most=7 * 3)
        assert [n.urn for n in second.nodes] == id_order[7:14]
        held.set()                                       # found: the next first page is in name order
        draft_heads.ORDER_WAIT_SECS = 30.0
        again = await heads(lambda: pg.get_top_level_or_orphan_nodes(limit=7), most=7 * 3)
        assert [_node_view(n) for n in again.nodes] == [_node_view(n) for n in everything[:7]]
        assert len(ordered) == 1, ordered                # found once, for every reader of the version

        draft_heads.ORDERS.clear()
        ordered.clear()
        draft_heads.top_level_page, draft_heads.ORDER_WAIT_SECS = failing, 0.2
        for _ in range(3):
            got = await heads(lambda: pg.get_top_level_or_orphan_nodes(limit=7), most=7 * 3)
            assert [n.urn for n in got.nodes] == id_order[:7]
        assert len(ordered) == 1, ordered                # not tried again at once
    finally:
        draft_heads.top_level_page, draft_heads.ORDER_WAIT_SECS = walk, wait
        config.CHANGE_LIST_ANSWER_SECS = answer
        draft_heads.ORDERS.clear()

    # ── nodes by type, of every type, and by urn ──
    for types in (["Table"], ["View"], ["Dataset"], ["Schema"], ["Table", "View"], None):
        for offset in (0, 13, 26, 39, 130):
            got, want = await both(lambda: pg.get_nodes(NodeQuery(entity_types=types, limit=13, offset=offset)),
                                   most=13 * 3)
            assert [_node_view(n) for n in got] == [_node_view(n) for n in want], (types, offset)
    urns = ["R000", "R001", "P0.m3", "N04", "gone", "late", kids[5], kids[10], "R003", "nope"]
    got, want = await both(lambda: pg.get_nodes(NodeQuery(urns=urns, limit=20)), most=20)
    assert [_node_view(n) for n in got] == [_node_view(n) for n in want]

    # ── a search: names that start with the text, whatever their case, as the draft has them; exact
    # urns and qualified names. Not what the log finds (any text inside), so not against it ──
    async def found(q, limit=20):
        return [n.urn for n in await heads(lambda: pg.search_nodes(q, limit=limit), most=limit * 3)]

    alp = await found("alp")
    assert set(alp) == {"N00", "N01", "N02", "R002", "R003", kids[5], "D"}, alp
    assert await found("ALP") == alp and await found("  Alp ") == alp
    shown = {n.urn: n.display_name or "" for n in await pg.get_nodes(NodeQuery(urns=alp, limit=20))}
    assert alp == sorted(alp, key=lambda u: (shown[u].lower(), u.encode())), alp   # (lowercased name, id)
    assert await found("zz alpha") == ["R000"]          # the draft's name, not main's
    assert await found("Ålp") == ["R004"]               # main's, as it stood when the draft branched
    assert await found("beta") == []                    # main's name after the branch point
    assert await found("same") == ["N06", "R007", "R008", "R009"]    # a tie: in id order
    assert await found("lph") == []                     # inside a name: once FalkorDB serves the graph
    assert await found("P0.m4") == [] and await found("R001") == []  # removed in the draft
    assert await found("N03") == ["N03"] and await found("q.N03") == ["N03"]
    assert await found("gone") == [] and await found("late") == []
    top_alp = await heads(lambda: pg.get_top_level_or_orphan_nodes(search_query="alp", limit=20), most=20 * 3)
    assert {n.urn for n in top_alp.nodes} == {"N00", "N01", "N02", "D"} | {"R003"}

    # ── the order is the heads' names, each layer's: change the names main's heads and the draft's
    # carry (never so in use: a head takes its name from the version it points at) and the pages
    # follow, but for names an upper layer shadows: the draft's own, and main's as they stood when
    # the draft branched ──
    applied = {"R006": "!! main's first", "N03": "!! draft's first"}
    doctored = {(main, "R006"): applied["R006"], (draft, "N03"): applied["N03"],
                (main, "R000"): "!!! shadowed by the draft's rename"}
    if main_moves_on:
        doctored[(main, "R003")] = "!!!! changed after the draft branched"
    else:
        doctored[(main, "R012")] = applied["R012"] = "!!!! main's too"
    async with db.graphver_session() as s:
        for (branch, eid), name in doctored.items():
            await s.execute(text("UPDATE graphver.entity_heads SET display_name = :n WHERE graph_id = :g "
                                 "AND branch_id = :b AND entity_id = :e"),
                            {"n": name, "g": gid, "b": branch, "e": eid})
    draft_heads.ORDERS.clear()

    def reordered(nodes):
        """``nodes``' ids in the order of the names the heads now carry, then their ids, as "C" orders."""
        named = {n.urn: applied.get(n.urn, n.display_name or "") for n in nodes}
        return sorted(named, key=lambda u: (named[u].encode(), u.encode()))

    assert [n.urn for p in await top_level() for n in p.nodes] == reordered(everything)
    with _from_the_log():
        tables = await pg.get_nodes(NodeQuery(entity_types=["Table"], limit=1000))
    got = []
    for offset in range(0, len(tables), 13):
        got += [n.urn for n in await heads(lambda: pg.get_nodes(NodeQuery(entity_types=["Table"], limit=13,
                                                                          offset=offset)), most=13 * 3)]
    assert got == reordered(tables)

    # ── a large draft is read from Postgres whatever main's size once its cap is 0; a cap set back
    # is kept ──
    cap, main_cap = config.DRAFT_OVERLAY_MAX, config.DRAFT_PG_MAIN_MAX
    try:
        config.DRAFT_OVERLAY_MAX = 10
        version = await svc.overlay_version(graph_id=gid, branch_id=draft)
        config.DRAFT_PG_MAIN_MAX = 0
        assert await svc.draft_reads_from(graph_id=gid, branch_id=draft, version=version) == "postgres"
        config.DRAFT_PG_MAIN_MAX = 5
        assert await svc.draft_reads_from(graph_id=gid, branch_id=draft, version=version) == "overlay"
    finally:
        config.DRAFT_OVERLAY_MAX, config.DRAFT_PG_MAIN_MAX = cap, main_cap
    await db.dispose_engine()


@pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres to run")
@pytest.mark.parametrize("main_moves_on", [False, True], ids=["main_still", "main_moved_on"])
def test_a_large_draft_reads_in_name_order_through_the_names_its_heads_carry(main_moves_on, monkeypatch):
    monkeypatch.setenv("GRAPHVER_HEADS_INDEX_READS", "1")       # read through them, whatever runs this
    asyncio.run(_run(main_moves_on))
