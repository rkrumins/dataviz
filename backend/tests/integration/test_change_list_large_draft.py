"""A draft too large to list (past ``GRAPHVER_CHANGE_LIST_MAX``), listed all the same: its pages read
from its heads in the order they are kept, a cursor at a time; its CSV; and what it did to the nodes
a canvas has loaded — each against the same draft listed whole, under the default cap, as the oracle.
Then: the counts a reader waits for answer within their bound while the build goes on, and an
import's change list is kept before the import says it is done.

Live Postgres (``GRAPHVER_E2E=1``). Heads are read four at a time and a page looks through seven at
most, so pages end mid-way through a read and some come back empty with more to come.
"""
from __future__ import annotations

import asyncio
import os
import shutil
import tempfile

import pytest

from backend.app.services.storage.object_store import LocalFsObjectStore
from backend.app.services.versioning import config, models
from backend.app.services.versioning import service as service_mod
from backend.app.services.versioning.change_index import ChangeOrigin
from backend.app.services.versioning.errors import ChangeListBusy
from backend.app.services.versioning.import_export.import_worker import ImportWorker
from backend.app.services.versioning.import_export.service import ImportExportService
from backend.app.services.versioning.service import ChangeListTooLarge, GraphVersioningService
from backend.tests.integration.test_import_windows import _import_job, _row

pytestmark = pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres")

CONT = ["CONTAINS"]

# Filters the Changes panel sends: by kind, status, type and text, and together.
FILTERS = [
    {}, {"kind": "node"}, {"kind": "edge"}, {"kind": "structure"},
    {"statuses": ("added",)}, {"statuses": ("modified", "removed")},
    {"kind": "node", "type_": "Table"}, {"type_": "FLOWS_TO"},
    {"q": "urn:new"}, {"kind": "structure", "q": "n1"},
]


def _node(eid, name, etype="Table", urn=""):
    payload = {"entityType": etype, "displayName": name}
    if urn is not None:
        payload["urn"] = urn or eid
    return {"op": "create", "entity_kind": "node", "entity_id": eid, "payload": payload}


def _rename(eid, name, etype="Table"):
    return {"op": "update", "entity_kind": "node", "entity_id": eid,
            "payload": {"urn": eid, "entityType": etype, "displayName": name}}


def _edge(eid, src, tgt, etype="CONTAINS"):
    return {"op": "create", "entity_kind": "edge", "entity_id": eid,
            "payload": {"edgeType": etype, "sourceEntityId": src, "targetEntityId": tgt}}


def _delete(eid, kind="node"):
    return {"op": "delete", "entity_kind": kind, "entity_id": eid, "payload": None}


async def _listed(svc, gid, origin, summary=False, **f):
    """Every row and the total, offset-paged as a draft under the cap is."""
    rows, offset = [], 0
    while True:
        page = await svc.change_entries(graph_id=gid, origin=origin, containment_edge_types=CONT,
                                        offset=offset, limit=50, summary=summary, **f)
        assert page.get("order") is None
        rows += page["entries"]
        if not page["hasMore"]:
            return rows, page["total"]
        offset += len(page["entries"])


async def _paged(svc, gid, origin, summary=False, **f):
    """Every row and the total, three at a time from the cursor, as a draft past the cap is."""
    rows, cursor, totals = [], None, set()
    while True:
        page = await svc.change_entries(graph_id=gid, origin=origin, containment_edge_types=CONT,
                                        cursor=cursor, limit=3, summary=summary, **f)
        assert page["order"] == "saved" and len(page["entries"]) <= 3 and page["tooLarge"]
        totals.add(page["total"])
        rows += page["entries"]
        if not page["hasMore"]:
            assert page["cursor"] is None and len(totals) == 1, (page, totals)
            return rows, totals.pop()
        cursor = page["cursor"]


async def _csv(svc, gid, origin, **f):
    return sorted(tuple(row) for page in [p async for p in svc.change_export_rows(
        graph_id=gid, origin=origin, containment_edge_types=CONT, chunk=3, **f)] for row in page)


async def _large_draft(svc) -> None:
    G = await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws1", actor="u")
    gid, main = G["graph_id"], G["main_branch_id"]
    await svc.apply_ops(graph_id=gid, actor="ana", message="seed", containment_edge_types=CONT, ops=[
        _node("DOM", "Domain", "Dataset"), *[_node(f"T{i}", f"table {i}") for i in range(1, 7)],
        _node("C1", "amount", "Column"), _node("C2", "currency", "Column"),
        *[_edge(f"c_T{i}", "DOM", f"T{i}") for i in range(1, 7)],
        _edge("c_C1", "T1", "C1"), _edge("c_C2", "T1", "C2"),
        _edge("f_T1T2", "T1", "T2", "FLOWS_TO"), _edge("f_T3T4", "T3", "T4", "FLOWS_TO")])
    head = max(c["commit_seq"] for c in await svc.commit_log(graph_id=gid, branch_id=main, limit=10))

    # 38 changes: tables added (ten with a urn that is not their id, two with none), each placed
    # under the domain; flows between new tables and old; four renamed; two columns removed with
    # their links, and a flow.
    d = await svc.open_draft(graph_id=gid, owner="ana")
    await svc.stage_changes(graph_id=gid, branch_id=d, actor="ana", ops=[
        *[_node(f"N{i:02d}", f"new {i}", urn=f"urn:new:N{i:02d}") for i in range(1, 11)],
        _node("N11", "new 11", urn=None), _node("N12", "new 12", urn=None),
        *[_edge(f"c_N{i:02d}", "DOM", f"N{i:02d}") for i in range(1, 13)],
        _edge("f_N01N02", "N01", "N02", "FLOWS_TO"), _edge("f_N03N04", "N03", "N04", "FLOWS_TO"),
        _edge("f_N05T1", "N05", "T1", "FLOWS_TO"), _edge("f_T2N06", "T2", "N06", "FLOWS_TO"),
        _edge("f_N11N12", "N11", "N12", "FLOWS_TO"),
        *[_rename(f"T{i}", f"table {i} renamed") for i in range(1, 5)],
        _delete("c_C1", "edge"), _delete("C1"), _delete("c_C2", "edge"), _delete("C2"),
        _delete("f_T3T4", "edge")])
    await svc.checkpoint(graph_id=gid, branch_id=d, actor="ana", containment_edge_types=CONT)
    draft = ChangeOrigin(branch_id=d)

    # The oracle: the draft listed whole, under the default cap.
    summary = await svc.change_summary(graph_id=gid, origin=draft, containment_edge_types=CONT)
    assert summary["tooLarge"] is None and summary["total"] == 38, summary
    oracle = [await _listed(svc, gid, draft, **f) for f in FILTERS]
    with_fields, _ = await _listed(svc, gid, draft, summary=True)
    compact = await svc.change_index_compact(graph_id=gid, origin=draft, containment_edge_types=CONT)
    csvs = [await _csv(svc, gid, draft), await _csv(svc, gid, draft, kind="edge", detail="properties"),
            await _csv(svc, gid, draft, statuses=("removed",))]

    saved = config.CHANGE_LIST_MAX
    try:
        config.CHANGE_LIST_MAX = 10
        service_mod._CHANGE_INDEXES.clear()
        counted = await svc.change_summary(graph_id=gid, origin=draft, containment_edge_types=CONT)
        assert counted["tooLarge"] == {"changed": 38, "limit": 10} and counted["listed"] == 0
        assert counted["counts"] == summary["counts"] and counted["byType"] == summary["byType"]

        # Every filter lists exactly what the whole list does, each change once — its row as the
        # whole list shows it, edge ends named the same — and counts it the same, but by text.
        for f, (rows, total) in zip(FILTERS, oracle):
            got, got_total = await _paged(svc, gid, draft, **f)
            ids = [r["entityId"] for r in got]
            assert len(ids) == len(set(ids)), (f, ids)
            assert {r["entityId"]: r for r in got} == {r["entityId"]: r for r in rows}, f
            assert got_total == (None if f.get("q") else total), (f, got_total, total)
        got, _ = await _paged(svc, gid, draft, summary=True)
        assert {r["entityId"]: r for r in got} == {r["entityId"]: r for r in with_fields}
        # Such a list has no positions: a later page asked for by offset alone has no rows,
        # rather than the first page again.
        later = await svc.change_entries(graph_id=gid, origin=draft, containment_edge_types=CONT,
                                         offset=3, limit=3)
        assert later["entries"] == [] and not later["hasMore"] and later["total"] == 38, later

        # Exported whole, a page at a time: the same rows (in saved order, so compared sorted).
        assert [await _csv(svc, gid, draft), await _csv(svc, gid, draft, kind="edge", detail="properties"),
                await _csv(svc, gid, draft, statuses=("removed",))] == csvs
        # main between two revisions past the cap is still refused, before a row is written.
        with pytest.raises(ChangeListTooLarge):
            await svc.change_export_rows(graph_id=gid, origin=ChangeOrigin(from_seq=0, to_seq=head),
                                         containment_edge_types=CONT).__anext__()

        # The canvas's loaded nodes, by the names it gives them: what the draft did to each is the
        # whole index's entry for it; a node it left alone, or that isn't there, has none.
        assert (await svc.change_index_compact(graph_id=gid, origin=draft,
                                               containment_edge_types=CONT))["truncated"]
        asked = ["urn:new:N01", "urn:new:N05", "gv:N11", "T1", "T3", "T5", "DOM", "C1", "nope", "gv:nope"]
        statuses = await svc.change_statuses(graph_id=gid, branch_id=d, urns=asked,
                                             containment_edge_types=CONT)
        want = {"N01", "N05", "N11", "T1", "T3", "C1"}
        assert {e[0]: e for e in statuses["entries"]} == {
            e[0]: e for e in compact["entries"] if e[1] == "n" and e[0] in want}, statuses
        assert statuses["truncated"] and statuses["total"] == len(want)
        with pytest.raises(ValueError):                                   # main is no draft
            await svc.change_statuses(graph_id=gid, branch_id=main, urns=["T1"], containment_edge_types=CONT)

        # A reader is told the list is still being prepared, within its bound, while the build of
        # a new head goes on; a later ask finds it built.
        await svc.stage_changes(graph_id=gid, branch_id=d, actor="ana", ops=[_node("N13", "new 13")])
        await svc.checkpoint(graph_id=gid, branch_id=d, actor="ana", containment_edge_types=CONT)
        build, gate = svc._build_draft_change_index, asyncio.Event()

        async def slow(*args, **kwargs):
            await gate.wait()
            return await build(*args, **kwargs)
        svc._build_draft_change_index = slow
        saved_answer = config.CHANGE_LIST_ANSWER_SECS
        config.CHANGE_LIST_ANSWER_SECS = 0.2
        try:
            started = asyncio.get_running_loop().time()
            with pytest.raises(ChangeListBusy) as busy:
                await svc.change_summary(graph_id=gid, origin=draft, containment_edge_types=CONT)
            assert busy.value.headers == {"Retry-After": "3"}
            assert asyncio.get_running_loop().time() - started < 5
            gate.set()
            for _ in range(100):
                try:
                    again = await svc.change_summary(graph_id=gid, origin=draft, containment_edge_types=CONT)
                    break
                except ChangeListBusy:
                    await asyncio.sleep(0.05)
            assert again["total"] == 39 and again["tooLarge"] == {"changed": 39, "limit": 10}
        finally:
            config.CHANGE_LIST_ANSWER_SECS = saved_answer
            del svc._build_draft_change_index
    finally:
        config.CHANGE_LIST_MAX = saved
        service_mod._CHANGE_INDEXES.clear()


async def _import_keeps_its_list_first(svc) -> None:
    """The import builds its draft's change list before it says it is done: whoever opens the draft
    then reads the kept list instead of waiting for it to be counted."""
    root = tempfile.mkdtemp(prefix="change-list-large-")
    try:
        store = LocalFsObjectStore(root)
        ie = ImportExportService(versioning=svc, store=store)
        G = await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws1", actor="u")
        gid = G["graph_id"]
        await svc.apply_ops(graph_id=gid, actor="u", message="seed", ops=[_node("A", "a")])
        job = await _import_job(ie, store, gid, [
            {"kind": "node", "urn": f"urn:imp:{i}", "entityType": "Table", "displayName": f"t{i}"}
            for i in range(3)])
        seen = []
        keep = svc.keep_change_sets

        async def watching(**kwargs):
            row = await _row(job["job_id"])
            seen.append((row.status, row.current_phase))
            await keep(**kwargs)
        svc.keep_change_sets = watching
        try:
            await ImportWorker(svc, store).run(job["job_id"])
        finally:
            del svc.keep_change_sets
        assert seen == [("running", "changes")], seen
        assert (await _row(job["job_id"])).status == "completed"
    finally:
        shutil.rmtree(root, ignore_errors=True)


async def _run() -> None:
    await models.create_schema_and_partitions()
    service_mod._CHANGE_INDEXES.clear()
    svc = GraphVersioningService()
    await _large_draft(svc)
    await _import_keeps_its_list_first(svc)


def test_change_list_large_draft_e2e(monkeypatch):
    monkeypatch.setattr(service_mod, "_HEAD_PAGE", 4)
    monkeypatch.setattr(service_mod, "_FLAT_SCAN", 7)
    asyncio.run(_run())
