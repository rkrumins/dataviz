"""The head pointers carry their version's identity — needs Postgres.

``entity_heads`` holds, beside each pointer, what the version it points at says the entity is: a
node's urn, qualified name and type, an edge's ends and type (``models.HEADS_IDENTITY_COLUMNS``).
Reads of a branch's current state find entities by those keys through the heads' own indexes, so a
head whose identity disagrees with its version would make an import miss the node a row names and
create it again. These hold every way a head is written to that: the commit path (``_write_deltas``:
saves, imports, cascades, retypes, re-pointed edges), the narrow squash's copies, a bulk seed, a
writer from before the columns (the trigger), and a graph made before them (the backfill, which
resumes where a pass stopped). Until its backfill, such a graph is read from the log: an import into
it finds what its rows name as it always did.
"""
import json
import os
import shutil
import tempfile
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from backend.app.services.storage.object_store import LocalFsObjectStore
from backend.app.services.versioning import db, heads_identity
from backend.app.services.versioning.import_export.service import ImportExportService
from backend.app.services.versioning.models import GraphORM
from backend.tests.integration.test_fork_overlay_delta import _d, _run

pytestmark = [pytest.mark.integration, pytest.mark.skipif(
    not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres to run")]

#: Every head of a graph whose identity is not what its version row says (the row of the head's
#: kind, else the other table's; none: NULLs).
_DRIFT = text("""
SELECT h.branch_id, h.entity_id, h.urn, h.qualified_name, h.entity_type, h.source_entity_id,
       h.target_entity_id, h.edge_type
FROM graphver.entity_heads h
LEFT JOIN graphver.node_versions n ON n.graph_id = h.graph_id AND n.id = h.head_version_id
LEFT JOIN graphver.edge_versions e ON e.graph_id = h.graph_id AND e.id = h.head_version_id
WHERE h.graph_id = :g AND (
      h.urn IS DISTINCT FROM (CASE WHEN e.id IS NULL THEN n.urn END)
   OR h.qualified_name IS DISTINCT FROM (CASE WHEN e.id IS NULL THEN n.qualified_name END)
   OR h.entity_type IS DISTINCT FROM (CASE WHEN e.id IS NULL THEN n.entity_type END)
   OR h.source_entity_id IS DISTINCT FROM NULLIF(e.source_entity_id, '')
   OR h.target_entity_id IS DISTINCT FROM NULLIF(e.target_entity_id, '')
   OR h.edge_type IS DISTINCT FROM coalesce(e.edge_type, e.payload ->> 'edge_type'))
""")


async def _drift(gid):
    async with db.graphver_session() as s:
        return (await s.execute(_DRIFT, {"g": gid})).all()


async def _heads(gid, branch_id):
    async with db.graphver_session() as s:
        return {r.entity_id: r for r in (await s.execute(text(
            "SELECT entity_id, is_tombstone, urn, qualified_name, entity_type, source_entity_id, "
            "target_entity_id, edge_type FROM graphver.entity_heads WHERE graph_id = :g AND branch_id = :b"),
            {"g": gid, "b": branch_id})).all()}


def _n(eid, urn=None, qname=None, etype="Table", **props):
    return {"op": "create", "entity_kind": "node", "entity_id": eid,
            "payload": {"urn": urn or f"urn:{eid}", "entityType": etype, "displayName": eid,
                        **({"qualifiedName": qname} if qname else {}),
                        **({"properties": props} if props else {})}}


def _e(eid, src, tgt, etype="FLOWS_TO"):
    return {"op": "create", "entity_kind": "edge", "entity_id": eid,
            "payload": {"edgeType": etype, "sourceEntityId": src, "targetEntityId": tgt}}


def _u(eid, kind="node", **payload):
    return {"op": "update", "entity_kind": kind, "entity_id": eid, "payload": payload}


def test_every_writer_keeps_each_heads_identity_its_versions():
    async def case(svc):
        gid = (await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws1",
                                      actor="alice"))["graph_id"]
        main = await svc.main_branch_id(gid)
        # The commit path on main: creates, a urn and a type changed, an edge re-pointed, a node
        # deleted with its edges (the cascade), a property edit that changes no identity.
        await svc.apply_ops(graph_id=gid, actor="alice", message="seed", ops=[
            _n("A", qname="db.a"), _n("B", qname="db.b"), _n("C"), _n("D"),
            _e("ab", "A", "B"), _e("bc", "B", "C", "CONTAINS"), _e("cd", "C", "D")])
        await svc.apply_ops(graph_id=gid, actor="alice", message="edit", ops=[
            _u("A", urn="urn:A2", qualifiedName="db.a2"), _u("B", entityType="View"),
            _u("ab", kind="edge", targetEntityId="C"), _u("C", owner="ana"), _d("D")])
        assert await _drift(gid) == []
        heads = await _heads(gid, main)
        assert (heads["A"].urn, heads["A"].qualified_name) == ("urn:A2", "db.a2")
        assert heads["B"].entity_type == "View"
        assert (heads["ab"].source_entity_id, heads["ab"].target_entity_id, heads["ab"].edge_type) == (
            "A", "C", "FLOWS_TO")
        assert heads["D"].is_tombstone and heads["D"].urn is None
        assert heads["cd"].is_tombstone and heads["cd"].source_entity_id is None      # cascaded

        # A draft's own commits, then the narrow squash's copies onto main.
        draft = await svc.open_draft(graph_id=gid, owner="alice", name="d")
        await svc.apply_ops(graph_id=gid, actor="alice", message="draft", branch_id=draft, ops=[
            _n("E", qname="db.e"), _e("ce", "C", "E"), _u("C", urn="urn:C2"), _d("bc", kind="edge")])
        assert await _drift(gid) == []
        await svc.publish(graph_id=gid, branch_id=draft, actor="alice", message="publish")
        assert await _drift(gid) == []
        heads = await _heads(gid, main)
        assert heads["C"].urn == "urn:C2" and heads["E"].qualified_name == "db.e"
        assert (heads["ce"].source_entity_id, heads["ce"].target_entity_id) == ("C", "E")
        assert heads["bc"].is_tombstone

        # A bulk seed of a new graph.
        seeded = (await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws1",
                                         actor="alice"))["graph_id"]
        await svc.bulk_ingest(graph_id=seeded, actor="a", rows=[
            {"kind": "node", "id": "P", "urn": "urn:P", "entityType": "Dataset", "displayName": "P"},
            {"kind": "node", "id": "Q", "urn": "urn:Q", "entityType": "Dataset", "displayName": "Q"},
            {"kind": "edge", "id": "PQ", "edgeType": "FLOWS_TO", "source": "urn:P", "target": "urn:Q"}])
        assert await _drift(seeded) == []
        heads = await _heads(seeded, await svc.main_branch_id(seeded))
        assert heads["P"].urn == "urn:P" and heads["PQ"].target_entity_id == "Q"
    _run(case)


def test_a_writer_from_before_the_columns_has_its_heads_filled_by_the_trigger():
    async def case(svc):
        gid = (await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws1",
                                      actor="alice"))["graph_id"]
        main = await svc.main_branch_id(gid)
        await svc.apply_ops(graph_id=gid, actor="alice", message="seed", ops=[
            _n("A", qname="db.a"), _n("B"), _e("ab", "A", "B")])
        await svc.apply_ops(graph_id=gid, actor="alice", message="edit", ops=[
            _u("A", urn="urn:A2"), _u("ab", kind="edge", sourceEntityId="B", targetEntityId="A")])
        async with db.graphver_session() as s:
            first = dict((await s.execute(text(
                "SELECT entity_id, id FROM graphver.node_versions WHERE graph_id = :g AND entity_id = 'A' "
                "ORDER BY commit_seq LIMIT 1"), {"g": gid})).all())
            edge_first = dict((await s.execute(text(
                "SELECT entity_id, id FROM graphver.edge_versions WHERE graph_id = :g AND entity_id = 'ab' "
                "ORDER BY commit_seq LIMIT 1"), {"g": gid})).all())
        # An older release's statements: pointers moved, identity columns not named (no vouching).
        async with db.graphver_session() as s:
            await s.execute(text("UPDATE graphver.entity_heads SET head_version_id = :v "
                                 "WHERE graph_id = :g AND branch_id = :b AND entity_id = 'A'"),
                            {"v": first["A"], "g": gid, "b": main})
            await s.execute(text("UPDATE graphver.entity_heads SET head_version_id = :v "
                                 "WHERE graph_id = :g AND branch_id = :b AND entity_id = 'ab'"),
                            {"v": edge_first["ab"], "g": gid, "b": main})
            await s.execute(text("DELETE FROM graphver.entity_heads WHERE graph_id = :g AND branch_id = :b "
                                 "AND entity_id = 'B'"), {"g": gid, "b": main})
            vid = (await s.execute(text("SELECT id FROM graphver.node_versions WHERE graph_id = :g "
                                        "AND entity_id = 'B' LIMIT 1"), {"g": gid})).scalar()
            await s.execute(text(
                "INSERT INTO graphver.entity_heads (graph_id, branch_id, entity_id, entity_kind, "
                "head_version_id, content_hash, is_tombstone, updated_at) "
                "VALUES (:g, :b, 'B', 'node', :v, 'h', false, 'now')"), {"g": gid, "b": main, "v": vid})
        assert await _drift(gid) == []
        heads = await _heads(gid, main)
        assert heads["A"].urn == "urn:A" and heads["A"].qualified_name == "db.a"   # its first version's
        assert (heads["ab"].source_entity_id, heads["ab"].target_entity_id) == ("A", "B")
        assert heads["B"].urn == "urn:B"
    _run(case)


def test_a_graph_made_before_the_columns_is_backfilled_then_read_through_its_heads(monkeypatch):
    monkeypatch.setenv("GRAPHVER_HEADS_INDEX_READS", "1")       # read through them, whatever runs this

    async def case(svc):
        gid = (await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws1",
                                      actor="alice"))["graph_id"]
        main = await svc.main_branch_id(gid)
        await svc.apply_ops(graph_id=gid, actor="alice", message="seed", ops=[
            *(_n(f"N{i}", qname=f"db.n{i}") for i in range(30)),
            *(_e(f"E{i}", f"N{i}", f"N{i + 1}") for i in range(29))])
        draft = await svc.open_draft(graph_id=gid, owner="alice", name="d")
        await svc.apply_ops(graph_id=gid, actor="alice", message="draft", branch_id=draft,
                            ops=[_u("N3", urn="urn:N3b"), _d("E7", kind="edge")])
        async with db.graphver_session() as s:
            assert await heads_identity.usable(s, [gid])              # made since: ready at birth
        # As a graph made before the columns: no identity, no stamp.
        async with db.graphver_session() as s:
            await s.execute(text("UPDATE graphver.entity_heads SET urn = NULL, qualified_name = NULL, "
                                 "entity_type = NULL, source_entity_id = NULL, target_entity_id = NULL, "
                                 "edge_type = NULL WHERE graph_id = :g"), {"g": gid})
            await s.execute(text("UPDATE graphver.graphs SET heads_identity_at = NULL WHERE id = :g"),
                            {"g": gid})
        assert len(await _drift(gid)) > 0
        async with db.graphver_session() as s:
            assert not await heads_identity.usable(s, [gid])
        assert gid in await heads_identity.pending_graphs(limit=10_000)
        assert await heads_identity.backfill_graph(gid, page=7)       # pages of 7: many pages
        assert await _drift(gid) == []
        async with db.graphver_session() as s:
            assert (await s.get(GraphORM, gid)).heads_identity_at is not None
            assert await heads_identity.usable(s, [gid])
        heads = await _heads(gid, draft)
        assert heads["N3"].urn == "urn:N3b" and heads["E7"].is_tombstone
        assert (await _heads(gid, main))["E5"].target_entity_id == "N6"
    _run(case)


def test_an_import_into_a_graph_not_backfilled_yet_finds_what_its_rows_name(monkeypatch):
    monkeypatch.setenv("GRAPHVER_HEADS_INDEX_READS", "1")

    async def case(svc):
        gid = (await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws1",
                                      actor="alice"))["graph_id"]
        await svc.apply_ops(graph_id=gid, actor="alice", message="seed", ops=[
            *(_n(f"N{i}", qname=f"db.n{i}") for i in range(5)),
            *(_e(f"E{i}", f"N{i}", f"N{i + 1}") for i in range(4))])
        # As a graph made before the columns: no identity, no stamp.
        async with db.graphver_session() as s:
            await s.execute(text("UPDATE graphver.entity_heads SET urn = NULL, qualified_name = NULL, "
                                 "entity_type = NULL, source_entity_id = NULL, target_entity_id = NULL, "
                                 "edge_type = NULL WHERE graph_id = :g"), {"g": gid})
            await s.execute(text("UPDATE graphver.graphs SET heads_identity_at = NULL WHERE id = :g"),
                            {"g": gid})
        async with db.graphver_session() as s:
            assert not await heads_identity.usable(s, [gid])
        lines = [{"kind": "node", "urn": "urn:N1", "entityType": "Table", "displayName": "one"},
                 {"kind": "node", "entityType": "Table", "qualifiedName": "db.n2", "displayName": "two"},
                 {"kind": "edge", "edgeType": "FLOWS_TO", "sourceUrn": "urn:N0", "targetUrn": "urn:N1"},
                 {"kind": "edge", "edgeType": "FLOWS_TO", "sourceUrn": "urn:N4", "targetUrn": "urn:N0"}]
        root = tempfile.mkdtemp(prefix="heads-unfilled-")
        try:
            store = LocalFsObjectStore(root)
            ie = ImportExportService(versioning=svc, store=store)

            async def body():
                yield "".join(json.dumps(line) + "\n" for line in lines).encode()
            await store.put_stream("rows.ndjson", body())
            job = await ie.create_import_job(workspace_id="ws1", data_source_id=gid, graph_id=gid,
                                             actor="alice", import_format="ndjson", source_uri="rows.ndjson")
            summary = await ie.run_import(job["job_id"])
        finally:
            shutil.rmtree(root, ignore_errors=True)
        assert {k: summary[k] for k in ("new", "updated", "unchanged", "invalid")} == {
            "new": 1, "updated": 2, "unchanged": 1, "invalid": 0}, summary
        state = await svc.materialize_state(graph_id=gid, branch_id=job["branch_id"])
        assert sorted(state["nodes"]) == [f"N{i}" for i in range(5)], sorted(state["nodes"])
        assert (state["nodes"]["N1"]["displayName"], state["nodes"]["N2"]["displayName"]) == ("one", "two")
        assert len(state["edges"]) == 5, state["edges"]
    _run(case)


def test_a_backfill_stopped_at_its_deadline_resumes_after_the_last_head_it_passed(monkeypatch):
    """A graph too large for one pass is filled over several, each from where the last stopped:
    started again from the first head each time, a pass that never reaches the end of its budget
    would never finish one."""
    async def case(svc):
        gid = (await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws1",
                                      actor="alice"))["graph_id"]
        await svc.apply_ops(graph_id=gid, actor="alice", message="seed", ops=[
            *(_n(f"N{i:02d}") for i in range(20)), *(_e(f"E{i:02d}", f"N{i:02d}", f"N{i + 1:02d}")
                                                    for i in range(19))])
        async with db.graphver_session() as s:                # as a graph made before the columns
            await s.execute(text("UPDATE graphver.entity_heads SET urn = NULL, qualified_name = NULL, "
                                 "entity_type = NULL, source_entity_id = NULL, target_entity_id = NULL, "
                                 "edge_type = NULL WHERE graph_id = :g"), {"g": gid})
            await s.execute(text("UPDATE graphver.graphs SET heads_identity_at = NULL WHERE id = :g"),
                            {"g": gid})
            keys = [tuple(r) for r in (await s.execute(text(
                "SELECT branch_id, entity_id FROM graphver.entity_heads WHERE graph_id = :g "
                "ORDER BY branch_id, entity_id"), {"g": gid})).all()]

        # The first pass's budget runs out after two pages: it keeps the last head it passed.
        ticks = iter([0.0, 0.0, 10.0])
        monkeypatch.setattr(heads_identity, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
        assert not await heads_identity.backfill_graph(gid, deadline=5.0, page=7)
        monkeypatch.undo()
        async with db.graphver_session() as s:
            graph = await s.get(GraphORM, gid)
            assert graph.heads_identity_at is None
            assert tuple(json.loads(graph.heads_identity_cursor)) == keys[13]
        assert {(b, e) for b, e, *_rest in await _drift(gid)} == set(keys[14:])

        # Undone behind the cursor, a head stays undone: the next pass starts after the cursor.
        async with db.graphver_session() as s:
            await s.execute(text("UPDATE graphver.entity_heads SET urn = NULL, qualified_name = NULL, "
                                 "entity_type = NULL, source_entity_id = NULL, target_entity_id = NULL, "
                                 "edge_type = NULL WHERE graph_id = :g AND branch_id = :b "
                                 "AND entity_id = :e"),
                            {"g": gid, "b": keys[0][0], "e": keys[0][1]})
        assert await heads_identity.backfill_graph(gid, page=7)
        assert [(b, e) for b, e, *_rest in await _drift(gid)] == [keys[0]]
        async with db.graphver_session() as s:
            graph = await s.get(GraphORM, gid)
            assert graph.heads_identity_at is not None and graph.heads_identity_cursor is None
    _run(case)
