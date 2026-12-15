"""Each node's head pointer carries its name — needs Postgres.

``entity_heads.display_name`` holds, beside each node's pointer, the name of the version it points at
('' for a node without one; NULL on an edge's). The published graph read from Postgres pages through
its nodes in name order, and finds the names that start with a text, through the heads' own indexes:
a head whose name disagrees with its version would list its node in the wrong place, or miss it in a
search. These hold every way a head is written to that: the commit path (saves, imports, renames,
removals), a publish (the narrow squash's copies and the paged squash's), a bulk seed, a bootstrap
(``test_bootstrap_job``), a writer from before the column (the trigger: one that vouches for nothing,
and one that vouches only for the identity columns, as the release before this one does), and a
graph made before the column (the backfill, which resumes where a pass stopped).
"""
import json
import os
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from backend.app.services.versioning import config, db, heads_identity
from backend.app.services.versioning.models import GraphORM
from backend.tests.integration.test_fork_overlay_delta import _d, _run

pytestmark = [pytest.mark.integration, pytest.mark.skipif(
    not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres to run")]

#: Every head of a graph whose name is not what its version says: a node's, its version row's name
#: ('' for none); an edge's, none.
_NAME_DRIFT = text("""
SELECT h.branch_id, h.entity_id, h.entity_kind, h.display_name, n.display_name AS version_name
FROM graphver.entity_heads h
LEFT JOIN graphver.node_versions n ON n.graph_id = h.graph_id AND n.id = h.head_version_id
WHERE h.graph_id = :g AND (
      (h.entity_kind = 'node' AND h.display_name IS DISTINCT FROM coalesce(n.display_name, ''))
   OR (h.entity_kind <> 'node' AND h.display_name IS NOT NULL))
ORDER BY h.branch_id, h.entity_id
""")


async def _name_drift(gid):
    async with db.graphver_session() as s:
        return (await s.execute(_NAME_DRIFT, {"g": gid})).all()


async def _names(gid, branch_id):
    async with db.graphver_session() as s:
        return dict((await s.execute(text(
            "SELECT entity_id, display_name FROM graphver.entity_heads WHERE graph_id = :g AND branch_id = :b"),
            {"g": gid, "b": branch_id})).all())


async def _unname(gid):
    """As a graph made before the column: no names on its heads, no stamp."""
    async with db.graphver_session() as s:
        await s.execute(text("UPDATE graphver.entity_heads SET display_name = NULL WHERE graph_id = :g"),
                        {"g": gid})
        await s.execute(text("UPDATE graphver.graphs SET heads_names_at = NULL WHERE id = :g"), {"g": gid})


async def _graph(svc):
    return (await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws1",
                                   actor="alice"))["graph_id"]


def _n(eid, name, etype="Table"):
    """A node named ``name``; ``None``: a node with no name at all."""
    payload = {"urn": f"urn:{eid}", "entityType": etype}
    if name is not None:
        payload["displayName"] = name
    return {"op": "create", "entity_kind": "node", "entity_id": eid, "payload": payload}


def _e(eid, src, tgt, etype="FLOWS_TO"):
    return {"op": "create", "entity_kind": "edge", "entity_id": eid,
            "payload": {"edgeType": etype, "sourceEntityId": src, "targetEntityId": tgt}}


def _u(eid, **payload):
    return {"op": "update", "entity_kind": "node", "entity_id": eid, "payload": payload}


def test_every_writer_keeps_each_heads_name_its_versions(monkeypatch):
    async def case(svc):
        gid = await _graph(svc)
        main = await svc.main_branch_id(gid)
        # The commit path on main: named, unnamed and empty-named nodes, a name past ASCII, edges; then
        # a rename, a name emptied, an edit that leaves the name alone, a removal.
        await svc.apply_ops(graph_id=gid, actor="alice", message="seed", ops=[
            _n("A", "alpha"), _n("B", "Bravo"), _n("C", "Ωmega ü"), _n("D", None), _n("E", ""),
            _n("F", "foxtrot"), _e("ab", "A", "B"), _e("bc", "B", "C")])
        await svc.apply_ops(graph_id=gid, actor="alice", message="edit", ops=[
            _u("A", displayName="ALPHA renamed"), _u("B", displayName=""), _u("C", owner="ana"), _d("F")])
        assert await _name_drift(gid) == []
        names = await _names(gid, main)
        assert (names["A"], names["B"], names["C"], names["D"], names["E"]) == (
            "ALPHA renamed", "", "Ωmega ü", "", "")
        assert names["ab"] is None and names["bc"] is None

        # A draft's own commits, then the narrow squash's copies onto main.
        draft = await svc.open_draft(graph_id=gid, owner="alice", name="d")
        await svc.apply_ops(graph_id=gid, actor="alice", message="draft", branch_id=draft, ops=[
            _n("G", "golf"), _u("C", displayName="charlie"), _u("D", displayName="delta"), _d("E"),
            _e("cg", "C", "G")])
        assert await _name_drift(gid) == []
        assert (await _names(gid, draft))["C"] == "charlie"
        await svc.publish(graph_id=gid, branch_id=draft, actor="alice", message="publish")
        assert await _name_drift(gid) == []
        names = await _names(gid, main)
        assert (names["C"], names["D"], names["G"], names["cg"]) == ("charlie", "delta", "golf", None)

        # A draft past the paged squash's threshold lands a page at a time.
        monkeypatch.setattr(config, "SQUASH_PAGED_ABOVE", 0)
        monkeypatch.setattr(config, "SQUASH_PAGE", 2)
        draft = await svc.open_draft(graph_id=gid, owner="alice", name="paged")
        await svc.apply_ops(graph_id=gid, actor="alice", message="draft 2", branch_id=draft, ops=[
            _n("H", "hotel"), _n("I", "india"), _u("A", displayName="alpha again"), _u("G", displayName=""),
            _e("hi", "H", "I")])
        await svc.publish(graph_id=gid, branch_id=draft, actor="alice", message="publish paged")
        monkeypatch.undo()
        assert await _name_drift(gid) == []
        names = await _names(gid, main)
        assert (names["A"], names["G"], names["H"], names["I"]) == ("alpha again", "", "hotel", "india")

        # A bulk seed of a new graph.
        seeded = await _graph(svc)
        await svc.bulk_ingest(graph_id=seeded, actor="a", rows=[
            {"kind": "node", "id": "P", "urn": "urn:P", "entityType": "Dataset", "displayName": "papa"},
            {"kind": "node", "id": "Q", "urn": "urn:Q", "entityType": "Dataset"},
            {"kind": "edge", "id": "PQ", "edgeType": "FLOWS_TO", "source": "urn:P", "target": "urn:Q"}])
        assert await _name_drift(seeded) == []
        names = await _names(seeded, await svc.main_branch_id(seeded))
        assert (names["P"], names["Q"], names["PQ"]) == ("papa", "", None)
    _run(case)


def test_a_writer_from_before_the_column_has_its_heads_named_by_the_trigger():
    """A release from before the column moves pointers without naming them: one vouching for
    nothing it writes, and the release just before this one, which vouches for the identity
    columns it writes but knows nothing of names."""
    async def case(svc):
        gid = await _graph(svc)
        main = await svc.main_branch_id(gid)
        await svc.apply_ops(graph_id=gid, actor="alice", message="seed", ops=[
            _n("A", "alpha"), _n("B", "bravo"), _n("C", "charlie"), _e("ab", "A", "B")])
        await svc.apply_ops(graph_id=gid, actor="alice", message="rename", ops=[
            _u("A", displayName="alpha 2"), _u("B", displayName="bravo 2"), _u("C", displayName="charlie 2")])
        async with db.graphver_session() as s:
            first = dict((await s.execute(text(
                "SELECT DISTINCT ON (entity_id) entity_id, id FROM graphver.node_versions "
                "WHERE graph_id = :g ORDER BY entity_id, commit_seq"), {"g": gid})).all())
            edge_first = (await s.execute(text(
                "SELECT id FROM graphver.edge_versions WHERE graph_id = :g AND entity_id = 'ab' "
                "ORDER BY commit_seq LIMIT 1"), {"g": gid})).scalar()
        # Vouching for nothing: A's pointer moved back to its first version.
        async with db.graphver_session() as s:
            await s.execute(text("UPDATE graphver.entity_heads SET head_version_id = :v "
                                 "WHERE graph_id = :g AND branch_id = :b AND entity_id = 'A'"),
                            {"v": first["A"], "g": gid, "b": main})
        # Vouching for identity only: B's pointer written again from scratch, C's moved back, an
        # edge's moved, all naming nothing.
        async with db.graphver_session() as s:
            await s.execute(text("SELECT set_config('graphver.heads_vouched', 'on', true)"))
            await s.execute(text("DELETE FROM graphver.entity_heads WHERE graph_id = :g AND branch_id = :b "
                                 "AND entity_id = 'B'"), {"g": gid, "b": main})
            await s.execute(text(
                "INSERT INTO graphver.entity_heads (graph_id, branch_id, entity_id, entity_kind, "
                "head_version_id, content_hash, is_tombstone, updated_at, urn, entity_type) "
                "VALUES (:g, :b, 'B', 'node', :v, 'h', false, 'now', 'urn:B', 'Table')"),
                {"g": gid, "b": main, "v": first["B"]})
            await s.execute(text("UPDATE graphver.entity_heads SET head_version_id = :v "
                                 "WHERE graph_id = :g AND branch_id = :b AND entity_id = 'C'"),
                            {"v": first["C"], "g": gid, "b": main})
            await s.execute(text("UPDATE graphver.entity_heads SET head_version_id = :v "
                                 "WHERE graph_id = :g AND branch_id = :b AND entity_id = 'ab'"),
                            {"v": edge_first, "g": gid, "b": main})
        assert await _name_drift(gid) == []
        names = await _names(gid, main)
        assert (names["A"], names["B"], names["C"], names["ab"]) == ("alpha", "bravo", "charlie", None)
    _run(case)


def test_a_graph_made_before_the_column_is_backfilled_then_ready_to_read_by_name(monkeypatch):
    monkeypatch.setenv("GRAPHVER_HEADS_INDEX_READS", "1")       # read through them, whatever runs this

    async def case(svc):
        gid = await _graph(svc)
        main = await svc.main_branch_id(gid)
        await svc.apply_ops(graph_id=gid, actor="alice", message="seed", ops=[
            *(_n(f"N{i:02d}", f"name {29 - i:02d}") for i in range(30)),
            *(_e(f"E{i:02d}", f"N{i:02d}", f"N{i + 1:02d}") for i in range(29))])
        draft = await svc.open_draft(graph_id=gid, owner="alice", name="d")
        await svc.apply_ops(graph_id=gid, actor="alice", message="draft", branch_id=draft,
                            ops=[_u("N03", displayName="renamed"), _d("N07")])
        async with db.graphver_session() as s:
            assert await heads_identity.names_usable(s, [gid])        # made since: ready at birth
        await _unname(gid)
        assert len(await _name_drift(gid)) > 0
        async with db.graphver_session() as s:
            assert not await heads_identity.names_usable(s, [gid])
            assert await heads_identity.usable(s, [gid])              # its identity is still there
        assert gid in await heads_identity.pending_names(limit=10_000)
        assert await heads_identity.backfill_names(gid, page=7)       # pages of 7: many pages
        assert await _name_drift(gid) == []
        async with db.graphver_session() as s:
            assert (await s.get(GraphORM, gid)).heads_names_at is not None
            assert await heads_identity.names_usable(s, [gid])
        assert gid not in await heads_identity.pending_names(limit=10_000)
        assert (await _names(gid, draft))["N03"] == "renamed"
        assert (await _names(gid, main))["N03"] == "name 26"
    _run(case)


def test_a_names_backfill_stopped_at_its_deadline_resumes_after_the_last_head_it_passed(monkeypatch):
    """A graph too large for one pass is named over several, each from where the last stopped:
    started again from the first head each time, a pass that never reaches the end of its budget
    would never finish one."""
    async def case(svc):
        gid = await _graph(svc)
        await svc.apply_ops(graph_id=gid, actor="alice", message="seed", ops=[
            *(_n(f"N{i:02d}", f"n{i}") for i in range(20)),
            *(_e(f"E{i:02d}", f"N{i:02d}", f"N{i + 1:02d}") for i in range(19))])
        await _unname(gid)
        async with db.graphver_session() as s:              # what a pass names: the nodes' heads
            keys = [tuple(r) for r in (await s.execute(text(
                "SELECT branch_id, entity_id FROM graphver.entity_heads WHERE graph_id = :g "
                "AND entity_kind = 'node' ORDER BY branch_id, entity_id"), {"g": gid})).all()]

        # The first pass's budget runs out after two pages: it keeps the last head it passed.
        ticks = iter([0.0, 0.0, 10.0])
        monkeypatch.setattr(heads_identity, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
        assert not await heads_identity.backfill_names(gid, deadline=5.0, page=7)
        monkeypatch.undo()
        async with db.graphver_session() as s:
            graph = await s.get(GraphORM, gid)
            assert graph.heads_names_at is None
            assert tuple(json.loads(graph.heads_names_cursor)) == keys[13]
        assert {(b, e) for b, e, *_rest in await _name_drift(gid)} == set(keys[14:])

        # Unnamed behind the cursor, a head stays unnamed: the next pass starts after the cursor.
        async with db.graphver_session() as s:
            await s.execute(text("UPDATE graphver.entity_heads SET display_name = NULL WHERE graph_id = :g "
                                 "AND branch_id = :b AND entity_id = :e"),
                            {"g": gid, "b": keys[0][0], "e": keys[0][1]})
        assert await heads_identity.backfill_names(gid, page=7)
        assert [(b, e) for b, e, *_rest in await _name_drift(gid)] == [keys[0]]
        async with db.graphver_session() as s:
            graph = await s.get(GraphORM, gid)
            assert graph.heads_names_at is not None and graph.heads_names_cursor is None
    _run(case)
