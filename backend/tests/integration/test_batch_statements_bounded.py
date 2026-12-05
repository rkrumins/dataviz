"""An import's batch statements read what their batch names, whatever the planner believes the
draft or the job holds, and however it plans them — needs Postgres.

The statistics taken as a job begins say its draft, and its staged rows, hold nothing. Joined to an
unnest alone, the heads' compare-and-swap, the pair lookup, the staged rows' resolution and the
mentions' check were then planned as a hash of the whole draft (or job) for each batch: a batch cost
what the draft held by then, and a 1M-row import the square of it. Nested loops are disabled here,
the choice those statistics led to; each statement must still read only the rows its batch names.

A prepared statement is planned for its values five times and may then keep one generic plan, which
takes each array for 10 elements: there, an UPDATE joined to its batch's unnest rescanned the batch
for each row it named, 5000 × 5000 a batch. Each statement runs under its generic plan here too, and
its plan's nodes must handle, over all their loops, a few times its batch and no more.
"""
import json
import os
from datetime import datetime

import pytest
from sqlalchemy import text

from backend.app.services.versioning import db
from backend.app.services.versioning import service as service_mod
from backend.app.services.versioning.import_export import import_worker, snapshot
from backend.app.services.versioning.models import (EntityHeadORM, ImportMentionORM, ImportRowORM,
                                                    ImportRowPayloadORM)
from backend.tests.integration.test_fork_overlay_delta import _run

pytestmark = [pytest.mark.integration, pytest.mark.skipif(
    not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres to run")]

N = 400          # the draft's nodes, and its edges
BATCH = 40
#: The rows a batch statement's plan may handle, over all its nodes and loops (:func:`_work`): a
#: few passes over the batch. A plan that rescans the batch for each of its rows handles BATCH².
WORK_MAX = 6 * BATCH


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


def _work(plan) -> int:
    """Rows the plan's nodes handled, over all their loops: those each returned, and those its
    filters removed."""
    per_loop = sum(plan.get(k, 0) for k in ("Actual Rows", "Rows Removed by Filter",
                                            "Rows Removed by Join Filter", "Rows Removed by Index Recheck"))
    return per_loop * plan.get("Actual Loops", 1) + sum(_work(p) for p in plan.get("Plans", ()))


def _literal(value) -> str:
    """``value`` as an untyped SQL literal, read as the prepared statement's parameter type."""
    def element(v):
        if v is None:
            return "NULL"
        if isinstance(v, bool):
            return "t" if v else "f"
        return '"' + str(v).replace("\\", "\\\\").replace('"', '\\"') + '"'

    if value is None:
        return "NULL"
    if isinstance(value, (list, tuple)):
        value = "{" + ",".join(element(v) for v in value) + "}"
    elif isinstance(value, dict):
        value = json.dumps(value)
    elif isinstance(value, datetime):
        value = value.isoformat()
    return "'" + str(value).replace("'", "''") + "'"


async def _generic_work(stmt, params) -> int:
    """Run ``stmt`` under its generic plan (``PREPARE``, ``force_generic_plan``), rolled back: the
    rows its plan handled (:func:`_work`)."""
    name = "gp_" + os.urandom(4).hex()
    async with db.graphver_session() as s:
        conn = await s.connection()
        compiled = stmt.compile(dialect=conn.dialect)
        args = ", ".join(_literal(params[p]) for p in compiled.positiontup)
        await s.execute(text("SET LOCAL plan_cache_mode = force_generic_plan"))
        await s.execute(service_mod._VOUCH_HEADS)
        await conn.exec_driver_sql(f"PREPARE {name} AS {compiled.string}")
        plan = (await conn.exec_driver_sql(
            f"EXPLAIN (ANALYZE, FORMAT JSON) EXECUTE {name}({args})")).scalar()
        await conn.exec_driver_sql(f"DEALLOCATE {name}")
        await s.rollback()
    plan = plan if isinstance(plan, list) else json.loads(plan)
    return _work(plan[0]["Plan"])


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
               "pres": {e: held[e] for e in ids}, "absent": service_mod._HASH_NONE,
               "empty": service_mod._HASH_EMPTY}
        assert await _rows_read(service_mod._CAS_HEADS, cas, "entity_heads") <= 2 * BATCH
        assert await _generic_work(service_mod._CAS_HEADS, cas) <= WORK_MAX
        pairs = {"g": gid, "b": draft, "srcs": ids, "tgts": [f"N{i + 1}" for i in range(BATCH)]}
        assert await _rows_read(snapshot._PAIRS, pairs, "entity_heads") <= 2 * BATCH
        assert await _generic_work(snapshot._PAIRS, pairs) <= WORK_MAX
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
                f"INSERT INTO {table} (job_id, row_index, kind, matched_entity_id, resolved_op) "
                "SELECT :j, i, 'node', 'M' || i, 'update' FROM generate_series(0, :n - 1) AS i"),
                {"j": job_id, "n": 2 * N})
            await s.execute(text(
                f"INSERT INTO {payloads} (job_id, row_index, raw) "
                """SELECT :j, i, '{"urn": "u"}'::jsonb FROM generate_series(0, :n - 1) AS i"""),
                {"j": job_id, "n": 2 * N})
        try:
            idx = list(range(100, 100 + BATCH))
            resolve = {"job_id": job_id, "kind": "node", "idx": idx, "eids": [f"M{i}" for i in idx],
                       "ops": ["update"] * BATCH, "statuses": ["updated"] * BATCH,
                       "reasons": [None] * BATCH, "codes": [None] * BATCH}
            assert await _rows_read(import_worker._RESOLVE_ROWS, resolve, "import_rows") <= 2 * BATCH
            assert await _generic_work(import_worker._RESOLVE_ROWS, resolve) <= WORK_MAX
            mentions = {"job_id": job_id, "ids": [f"M{i}" for i in idx]}
            assert await _rows_read(import_worker._KEEP_MENTIONS, mentions, "import_rows") <= 2 * BATCH
            assert await _generic_work(import_worker._KEEP_MENTIONS, mentions) <= WORK_MAX
            # Only what no row of the job matched is kept: an id before, between or after the
            # matched ones, past a row that matched nothing, and never another job's row.
            async with db.graphver_session() as s:
                await s.execute(text(
                    f"INSERT INTO {table} (job_id, row_index, kind, matched_entity_id, resolved_op) "
                    "VALUES (:j, :n, 'node', NULL, 'invalid'), (:j || 'z', 0, 'node', 'Z1', 'update')"),
                    {"j": job_id, "n": 2 * N})
                named = ["A", "M100", "M1005", "M799", "Z1", "Z2"]
                await s.execute(import_worker._KEEP_MENTIONS, {"job_id": job_id, "ids": named})
                kept = (await s.execute(text(
                    f"SELECT entity_id FROM {ImportMentionORM.__table__.fullname} WHERE job_id = :j "
                    "ORDER BY 1"), {"j": job_id})).scalars().all()
                await s.rollback()
            assert kept == ["A", "M1005", "Z1", "Z2"], kept
            window = {"job_id": job_id, "idx": idx}
            assert await _rows_read(import_worker._PAYLOADS, window, "import_row_payloads") <= 2 * BATCH
            assert await _generic_work(import_worker._PAYLOADS, window) <= WORK_MAX
            # The resolution lands on the rows it names, and only on them.
            async with db.graphver_session() as s:
                await s.execute(import_worker._RESOLVE_ROWS, resolve)
                assert (await s.execute(text(
                    f"SELECT count(*) FILTER (WHERE status = 'updated'), count(*) FROM {table} "
                    "WHERE job_id = :j"), {"j": job_id})).one() == (BATCH, 2 * N)
            # The first earlier row of each entity a window names, of its kind and not refused.
            before = idx[BATCH // 2]
            earlier = await import_worker.ImportWorker._earlier(
                None, job_id, "node", before, {"node_eids": {f"M{i}" for i in idx} | {"M_none"}})
            assert earlier == {f"M{i}": i for i in idx if i < before}
        finally:
            async with db.graphver_session() as s:
                await s.execute(text(f"DELETE FROM {table} WHERE job_id = :j"), {"j": job_id})
                await s.execute(text(f"DELETE FROM {payloads} WHERE job_id = :j"), {"j": job_id})
    _run(case)
