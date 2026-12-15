"""A draft's top level and its nodes of a type, paged from the order kept once a version of the
draft (``draft_heads.ORDERS``): every page is the page found through the heads, a cursor or an
offset at a time — runs of equal names, past the rows kept, and after the draft moves on.

Live Postgres (``GRAPHVER_E2E=1``)."""
from __future__ import annotations

import asyncio
import os

import pytest

from backend.app.services.versioning import db, draft_heads, models
from backend.app.services.versioning.service import GraphVersioningService

pytestmark = pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres")

CONT = ["CONTAINS"]


def _n(eid, name, etype="T"):
    return {"op": "create", "entity_kind": "node", "entity_id": eid,
            "payload": {"urn": eid, "entityType": etype, "displayName": name}}


def _e(eid, s, t):
    return {"op": "create", "entity_kind": "edge", "entity_id": eid,
            "payload": {"edgeType": "CONTAINS", "sourceEntityId": s, "targetEntityId": t}}


def _del(eid, kind="node"):
    return {"op": "delete", "entity_kind": kind, "entity_id": eid, "payload": None}


async def _heads(svc, gid, draft):
    """The pages found through the heads, as before: the top level two at a time by cursor, and
    nodes of type T two at a time by offset."""
    async with db.graphver_session() as s:
        main = await svc._main_branch_id(s, gid)
        d = await draft_heads.draft_of(s, gid, draft, main, None)
        assert d is not None
        top, cursor = [], None
        while True:
            rows = await draft_heads.top_level_page(s, d, cset=CONT, cursor=cursor, limit=2)
            top.append([e for e, _n in rows[:2]])
            if len(rows) <= 2:
                break
            cursor = draft_heads.cursor_after(rows[1][1], rows[1][0])
        typed = [await draft_heads.node_page(s, d, types=["T"], offset=o, limit=2) for o in range(0, 14, 2)]
    return top, typed


async def _served(svc, gid, draft):
    top, cursor = [], None
    while True:
        page = await svc.top_level_from_state(graph_id=gid, branch_id=draft, containment_edge_types=CONT,
                                              limit=2, cursor=cursor, include_child_count=False)
        top.append([n["urn"] for n in page["nodes"]])
        if not page["hasMore"]:
            break
        cursor = page["nextCursor"]
    typed = [[n["urn"] for n in await svc.get_nodes_from_state(
        graph_id=gid, branch_id=draft, entity_types=["T"], limit=2, offset=o, include_child_count=False)]
        for o in range(0, 14, 2)]
    return top, typed


async def _run() -> None:
    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    G = await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws1", actor="u")
    gid = G["graph_id"]
    await svc.apply_ops(graph_id=gid, actor="u", message="seed", containment_edge_types=CONT, ops=[
        _n("R1", "beta"), _n("R2", "delta"), _n("R3", "omega"), _n("C1", "child", "C"), _n("C2", "kid"),
        _e("c1", "R1", "C1"), _e("c2", "R2", "C2")])
    d = await svc.open_draft(graph_id=gid, owner="u")
    # New roots in runs of equal names, a root deleted, a child let loose, a root put under another.
    await svc.stage_changes(graph_id=gid, branch_id=d, actor="u", ops=[
        *[_n(f"N{i}", "alpha" if i < 3 else "gamma") for i in range(6)], _n("N9", "Zeta", "C"),
        _del("R3"), _del("c2", "edge"), _e("c3", "R1", "R2")])
    await svc.checkpoint(graph_id=gid, branch_id=d, actor="u", containment_edge_types=CONT)

    draft_heads.ORDERS.clear()
    want = await _heads(svc, gid, d)
    assert [u for page in want[0] for u in page] == ["N9", "N0", "N1", "N2", "R1", "N3", "N4", "N5", "C2"]
    # Every page served, and each order found through the heads once, not once a page.
    found = {"top": 0, "type": 0}
    top_level_page, node_page = draft_heads.top_level_page, draft_heads.node_page

    async def counted_top(*a, **kw):
        found["top"] += 1
        return await top_level_page(*a, **kw)

    async def counted_type(*a, **kw):
        found["type"] += 1
        return await node_page(*a, **kw)
    draft_heads.top_level_page, draft_heads.node_page = counted_top, counted_type
    try:
        assert await _served(svc, gid, d) == want
        assert await _served(svc, gid, d) == want
    finally:
        draft_heads.top_level_page, draft_heads.node_page = top_level_page, node_page
    assert found == {"top": 1, "type": 1}, found
    # Past the rows kept, the pages are found through the heads as before.
    saved = draft_heads.KEPT
    try:
        draft_heads.KEPT = 3
        draft_heads.ORDERS.clear()
        assert await _served(svc, gid, d) == want
    finally:
        draft_heads.KEPT = saved
    # A name alone, as the log's reader pages: what comes after it.
    page = await svc.top_level_from_state(graph_id=gid, branch_id=d, containment_edge_types=CONT,
                                          limit=3, cursor="beta", include_child_count=False)
    assert [n["urn"] for n in page["nodes"]] == ["N3", "N4", "N5"]

    # The draft moves on: its next version is ordered afresh.
    await svc.stage_changes(graph_id=gid, branch_id=d, actor="u", ops=[_n("N7", "aardvark")])
    await svc.checkpoint(graph_id=gid, branch_id=d, actor="u", containment_edge_types=CONT)
    moved = await _heads(svc, gid, d)
    assert moved[0][0] == ["N9", "N7"]
    assert await _served(svc, gid, d) == moved


def test_draft_pages_from_its_kept_orders_e2e():
    asyncio.run(_run())
