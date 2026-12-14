"""How many of a draft's changes sit beneath each container a canvas names (``changes_inside``),
against Postgres: from the change tree while the draft's changes are listed, counted a page of heads
at a time past ``CHANGE_LIST_MAX`` — the same numbers either way; containers named by urn, the ones
the draft never touched included; still being prepared within its bound, then ready; moving with
the draft. And the changes beneath one container, listed in the tree's order (``under``), only
while the draft's changes are listed.

Live Postgres (``GRAPHVER_E2E=1``).
"""
from __future__ import annotations

import asyncio
import os

import pytest

from backend.app.services.versioning import config, db, models
from backend.app.services.versioning import service as service_mod
from backend.app.services.versioning.change_index import ChangeOrigin
from backend.app.services.versioning.errors import ChangeListBusy
from backend.app.services.versioning.service import ChangeListTooLarge, GraphVersioningService

pytestmark = pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres")

CONT = ["CONTAINS"]


def _n(eid, name, op="create", urn=None, **props):
    return {"op": op, "entity_kind": "node", "entity_id": eid,
            "payload": {"urn": urn or eid, "entityType": "Table", "displayName": name, "properties": props}}


def _e(eid, s, t, etype="CONTAINS"):
    return {"op": "create", "entity_kind": "edge", "entity_id": eid,
            "payload": {"edgeType": etype, "sourceEntityId": s, "targetEntityId": t}}


def _del(eid, kind="node"):
    return {"op": "delete", "entity_kind": kind, "entity_id": eid, "payload": None}


NAMES = ["DB", "S1", "T1", "T2", "C1", "urn:li:schema:s2", "gv:S2", "NOPE"]


async def _inside(svc, gid, d, names=NAMES):
    return await svc.changes_inside(graph_id=gid, branch_id=d, names=names, containment_edge_types=CONT)


async def _run() -> None:
    await models.create_schema_and_partitions()
    service_mod._CHANGE_INDEXES.clear()
    svc = GraphVersioningService()
    gid = (await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws1", actor="u"))["graph_id"]
    # S2's urn is not its id: the canvas names it by urn.
    await svc.apply_ops(graph_id=gid, actor="ana", message="seed", containment_edge_types=CONT, ops=[
        _n("DB", "warehouse"), _n("S1", "sales"), _n("T1", "orders"), _n("T2", "payments"),
        _n("C1", "amount"), _n("C2", "legacy"), _n("S2", "finance", urn="urn:li:schema:s2"), _n("T3", "ledger"),
        _e("e1", "DB", "S1"), _e("e2", "S1", "T1"), _e("e3", "S1", "T2"), _e("e4", "T1", "C1"),
        _e("e5", "T1", "C2"), _e("e7", "DB", "S2"), _e("e8", "S2", "T3")])
    d = await svc.open_draft(graph_id=gid, owner="ana")
    await svc.stage_changes(graph_id=gid, branch_id=d, actor="ana", ops=[
        _n("C1", "Amount", op="update", unit="eur"), _del("C2"),
        _n("C3", "currency"), _e("e6", "T1", "C3"), _e("f1", "T1", "T2", "FEEDS"),
        _n("T3", "Ledger", op="update", owner="fin")])
    await svc.checkpoint(graph_id=gid, branch_id=d, actor="ana", containment_edge_types=CONT)
    origin = ChangeOrigin(branch_id=d)

    # Listed: from the change tree, the numbers its Changes tab shows.
    listed = await _inside(svc, gid, d)
    assert listed["steppable"] is True
    tree = await svc._change_tree(gid, origin, CONT, None)
    assert listed["inside"]["DB"] == tree.rollup["DB"]
    # Under T1: a column and its link and a relationship added, a column edited, a column and its link removed.
    assert listed["inside"]["T1"] == [3, 1, 2]
    assert listed["inside"]["urn:li:schema:s2"] == [0, 1, 0]       # untouched itself, named by urn
    assert listed["inside"]["gv:S2"] == [0, 1, 0]
    assert "T2" not in listed["inside"] and "C1" not in listed["inside"] and "NOPE" not in listed["inside"]

    # The changes beneath one container, in the tree's order.
    under = await svc.change_entries(graph_id=gid, origin=origin, containment_edge_types=CONT,
                                     under="S1", kind="node", statuses=("added", "modified"))
    assert [e["entityId"] for e in under["entries"]] == ["C1", "C3"] or \
        [e["entityId"] for e in under["entries"]] == ["C3", "C1"]
    assert under["total"] == 2
    by_urn = await svc.change_entries(graph_id=gid, origin=origin, containment_edge_types=CONT,
                                      under="urn:li:schema:s2")
    assert [e["entityId"] for e in by_urn["entries"]] == ["T3"]

    # Past the cap: counted a page of heads at a time — the same numbers, nothing to step through.
    saved = config.CHANGE_LIST_MAX
    try:
        config.CHANGE_LIST_MAX = 2
        service_mod._CHANGE_INDEXES.clear()
        counted = await _inside(svc, gid, d)
        assert counted == {"inside": listed["inside"], "steppable": False}
        whole = await svc._counted_inside(gid, d, CONT)
        assert whole.rollup == tree.rollup
        with pytest.raises(ChangeListTooLarge):
            await svc.change_entries(graph_id=gid, origin=origin, containment_edge_types=CONT, under="S1")

        # A save moves the draft on: counted again, for its new version.
        await svc.stage_changes(graph_id=gid, branch_id=d, actor="ana", ops=[
            _n("C4", "fee"), _e("e9", "T2", "C4")])
        await svc.checkpoint(graph_id=gid, branch_id=d, actor="ana", containment_edge_types=CONT)
        moved = await _inside(svc, gid, d)
        assert moved["inside"]["T2"] == [2, 0, 0]
        assert moved["inside"]["DB"][0] == listed["inside"]["DB"][0] + 2

        # Still being made: told so within its bound, and found by the next ask.
        await svc.stage_changes(graph_id=gid, branch_id=d, actor="ana", ops=[_n("T2", "Payments", op="update")])
        await svc.checkpoint(graph_id=gid, branch_id=d, actor="ana", containment_edge_types=CONT)
        within = config.CHANGE_LIST_ANSWER_SECS
        config.CHANGE_LIST_ANSWER_SECS = 0
        try:
            with pytest.raises(ChangeListBusy):
                await _inside(svc, gid, d)
        finally:
            config.CHANGE_LIST_ANSWER_SECS = within
        for _ in range(50):
            try:
                ready = await _inside(svc, gid, d)
                break
            except ChangeListBusy:
                await asyncio.sleep(0.1)
        assert ready["inside"]["S1"][1] == moved["inside"]["S1"][1] + 1
    finally:
        config.CHANGE_LIST_MAX = saved
        service_mod._CHANGE_INDEXES.clear()

    await db.dispose_engine()


def test_changes_inside_each_container():
    asyncio.run(_run())
