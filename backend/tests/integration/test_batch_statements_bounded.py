"""An import's batch statements read what their batch names, whatever the planner believes the
draft or the job holds — needs Postgres.

The statistics taken as a job begins say its draft, and its staged rows, hold nothing. Joined to an
unnest alone, the heads' compare-and-swap, the pair lookup, the staged rows' resolution and the
mentions' check were then planned as a hash of the whole draft (or job) for each batch: a batch cost
what the draft held by then, and a 1M-row import the square of it. Nested loops are disabled here,
the choice those statistics led to; each statement must still read only the rows its batch names.
"""
import json
import os

import pytest
from sqlalchemy import text

from backend.app.services.versioning import db
from backend.app.services.versioning import service as service_mod
from backend.app.services.versioning.import_export import import_worker, snapshot
from backend.app.services.versioning.models import EntityHeadORM, ImportRowORM, ImportRowPayloadORM
from backend.tests.integration.test_fork_overlay_delta import _run

pytestmark = [pytest.mark.integration, pytest.mark.skipif(
    not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres to run")]

N = 400          # the draft's nodes, and its edges
BATCH = 20


def _n(eid):
    return {"op": "create", "entity_kind": "node", "entity_id": eid,
            "payload": {"urn": f"urn:{eid}", "entityType": "Table", "displayName": eid, "properties": {}}}


def _e(eid, src, tgt):
    return {"op": "create", "entity_kind": "edge", "entity_id": eid,
            "payload": {"edgeType": "FLOWS_TO", "sourceEntityId": src, "targetEntityId": tgt}}


def _u(eid, kind):
    return {"op": "update", "entity_kind": kind, "entity_id": eid, "payload": {"properties": {"rev": 1}}}


def _scanned(plan, table: str) -> int:
    """Rows the plan's scans of ``table`` (its partitions too) returned, over all their loops."""
    own = 0
    if plan["Node Type"].endswith("Scan") and str(plan.get("Relation Name", "")).startswith(table):
        own = plan["Actual Rows"] * plan["Actual Loops"]
    return own + sum(_scanned(p, table) for p in plan.get("Plans", ()))


async def _rows_read(stmt, params, table: str) -> int:
    """Run ``stmt`` with nested loops off, rolled back: the rows its scans of ``table`` read."""
    explained = text("EXPLAIN (ANALYZE, FORMAT JSON) " + stmt.text).bindparams(*stmt._bindparams.values())
    async with db.graphver_session() as s:
        await s.execute(text("SET LOCAL enable_nestloop = off"))
        await s.execute(service_mod._VOUCH_HEADS)
        plan = (await s.execute(explained, params)).scalar()
        await s.rollback()
    plan = plan if isinstance(plan, list) else json.loads(plan)
    return _scanned(plan[0]["Plan"], table)


def test_a_drafts_batches_read_only_the_heads_they_name():
    async def case(svc):
        gid = (await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws1",
                                      actor="alice"))["graph_id"]
        await svc.apply_ops(graph_id=gid, actor="alice", message="seed", ops=[
            *(_n(f"N{i}") for i in range(N)), *(_e(f"E{i}", f"N{i}", f"N{i + 1}") for i in range(N - 1))])
        draft = await svc.open_draft(graph_id=gid, owner="alice", name="d")
        await svc.apply_ops(graph_id=gid, actor="alice", message="all", branch_id=draft, ops=[
            *(_u(f"N{i}", "node") for i in range(N)), *(_u(f"E{i}", "edge") for i in range(N - 1))])
        ids = [f"N{i}" for i in range(BATCH)]
        async with db.graphver_session() as s:
            held = dict((await s.execute(text(
                f"SELECT entity_id, content_hash FROM {EntityHeadORM.__table__.fullname} "
                "WHERE graph_id = :g AND branch_id = :b AND entity_id = ANY(:ids)"),
                {"g": gid, "b": draft, "ids": ids})).all())
        assert len(held) == BATCH
        cas = {"graph_id": gid, "branch_id": draft, "now": service_mod._now(), "eids": ids,
               "vids": [f"nv_new{i}" for i in range(BATCH)], "hashes": ["h"] * BATCH,
               "tombs": [False] * BATCH, "kinds": ["node"] * BATCH,
               **{name: [None] * BATCH for name in service_mod._HEAD_ARRAYS[5:]},
               "pres": [held[e] for e in ids], "absent": service_mod._HASH_NONE,
               "empty": service_mod._HASH_EMPTY}
        assert await _rows_read(service_mod._ADVANCE_HEADS, cas, "entity_heads") <= 2 * BATCH
        pairs = {"g": gid, "b": draft, "srcs": ids, "tgts": [f"N{i + 1}" for i in range(BATCH)]}
        assert await _rows_read(snapshot._PAIRS, pairs, "entity_heads") <= 2 * BATCH
        # Still the right answers: every pair's edge, through the draft's heads.
        snap = await snapshot.open_snapshot(graph_id=gid, branch_id=draft)
        found = await snap.edges_by_pairs(zip(pairs["srcs"], pairs["tgts"]))
        assert found == {(f"N{i}", f"N{i + 1}", "FLOWS_TO"): f"E{i}" for i in range(BATCH)}
    _run(case)


def test_a_jobs_batches_read_only_the_staged_rows_they_name():
    async def case(_svc):
        job_id = "vjob_bounded_" + os.urandom(6).hex()
        table = ImportRowORM.__table__.fullname
        payloads = ImportRowPayloadORM.__table__.fullname
        async with db.graphver_session() as s:
            await s.execute(text(
                f"INSERT INTO {table} (job_id, row_index, kind, matched_entity_id) "
                "SELECT :j, i, 'node', 'M' || i FROM generate_series(0, :n - 1) AS i"),
                {"j": job_id, "n": 2 * N})
            await s.execute(text(
                f"INSERT INTO {payloads} (job_id, row_index, raw) "
                """SELECT :j, i, '{"urn": "u"}'::jsonb FROM generate_series(0, :n - 1) AS i"""),
                {"j": job_id, "n": 2 * N})
        try:
            idx = list(range(100, 100 + BATCH))
            resolve = {"job_id": job_id, "idx": idx, "eids": [f"M{i}" for i in idx],
                       "ops": ["update"] * BATCH, "statuses": ["updated"] * BATCH,
                       "reasons": [None] * BATCH, "codes": [None] * BATCH}
            assert await _rows_read(import_worker._RESOLVE_ROWS, resolve, "import_rows") <= 2 * BATCH
            mentions = {"job_id": job_id, "ids": [f"M{i}" for i in idx]}
            assert await _rows_read(import_worker._KEEP_MENTIONS, mentions, "import_rows") <= 2 * BATCH
            window = {"job_id": job_id, "idx": idx}
            assert await _rows_read(import_worker._PAYLOADS, window, "import_row_payloads") <= 2 * BATCH
        finally:
            async with db.graphver_session() as s:
                await s.execute(text(f"DELETE FROM {table} WHERE job_id = :j"), {"j": job_id})
                await s.execute(text(f"DELETE FROM {payloads} WHERE job_id = :j"), {"j": job_id})
    _run(case)
