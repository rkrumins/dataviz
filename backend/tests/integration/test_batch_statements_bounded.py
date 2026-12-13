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

Both meet in a partition many graphs share, as every one of the 64 is in production. Its statistics
put a graph at the partition's average, a few rows, and a branch at under one. The generic plan
assumes it of every graph: a big graph's heads read by a window's ids were read as the branch's
every head, each tested against the ids one by one (Postgres hashes an array only in a plan made
for it), 5–10 s a window. The versioned store plans each run of a statement for its values, so it
never settles on that plan; one made for its values may still walk a branch the statistics don't
know, once, each head tested against the hashed ids. Here a big graph lives in such a partition,
and every read an import makes by a list of keys, run as the store runs it, must handle a few times
its keys and the graph's rows in a table twice: never the graph's rows once for each key.
"""
import contextlib
import json
import os
import re
import shutil
import tempfile
from datetime import datetime

import pytest
from sqlalchemy import event, text

from backend.app.services.storage.object_store import LocalFsObjectStore, storage_key
from backend.app.services.versioning import config, db
from backend.app.services.versioning import service as service_mod
from backend.app.services.versioning.import_export import import_worker, snapshot
from backend.app.services.versioning.import_export.import_worker import ImportWorker
from backend.app.services.versioning.import_export.service import ImportExportService
from backend.app.services.versioning.models import (EdgeVersionORM, EntityHeadORM, GraphORM,
                                                    ImportMentionORM, ImportRowORM, ImportRowPayloadORM,
                                                    NodeVersionORM)
from backend.tests.integration.test_fork_overlay_delta import _run

pytestmark = [pytest.mark.integration, pytest.mark.skipif(
    not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres to run")]

N = 400          # the draft's nodes, and its edges
BATCH = 40
#: The rows a batch statement's plan may handle, over all its nodes and loops (:func:`_work`): a
#: few passes over the batch. A plan that rescans the batch for each of its rows handles BATCH².
WORK_MAX = 6 * BATCH
#: Small graphs sharing the big graph's partitions, each with this many node versions, edge versions
#: and heads of each kind: the statistics put any graph at fewer rows than a batch names, as they put
#: a production graph at fewer than an import window's 10,000, and any branch at under one.
CROWD = 1500
CROWD_ROWS = 20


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


#: A filter testing each row against an array parameter, as a generic plan reads one.
_ARRAY_FILTER = re.compile(r"= ANY \(\(?\$(\d+)\b")


def _work(plan, args=()) -> int:
    """Rows the plan's nodes handled, over all their loops: those each returned, and those its
    filters removed. Given the statement's ``args``, a row a filter tested against an array
    parameter of n elements counts n times: Postgres searches such an array element by element,
    and hashes only one it planned for (a constant of 9 elements or more)."""
    per_loop = sum(plan.get(k, 0) for k in ("Actual Rows", "Rows Removed by Filter",
                                            "Rows Removed by Join Filter", "Rows Removed by Index Recheck"))
    for n in map(int, _ARRAY_FILTER.findall(plan.get("Filter", ""))):
        array = args[n - 1] if n <= len(args) else None
        if isinstance(array, (list, tuple)) and len(array) > 1:
            per_loop += (plan.get("Actual Rows", 0) + plan.get("Rows Removed by Filter", 0)) * (len(array) - 1)
    return per_loop * plan.get("Actual Loops", 1) + sum(_work(p, args) for p in plan.get("Plans", ()))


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


async def _steady_work(sql: str, args, settings=()) -> int:
    """Run ``sql`` as a prepared statement six times, its ``$n`` bound to ``args``, planned as the
    versioned store's connections plan it (and as ``settings``, ``SET LOCAL`` ones, have it),
    rolled back: what its sixth run handled (:func:`_work`), by when Postgres may have settled on a
    generic plan."""
    name = "sp_" + os.urandom(4).hex()
    run = f"EXECUTE {name}" + (f"({', '.join(_literal(a) for a in args)})" if args else "")
    async with db.graphver_session() as s:
        conn = await s.connection()
        for setting in settings:
            await s.execute(text(f"SET LOCAL {setting}"))
        await s.execute(service_mod._VOUCH_HEADS)
        await conn.exec_driver_sql(f"PREPARE {name} AS {sql}")
        for _ in range(5):
            await conn.exec_driver_sql(run)
        plan = (await conn.exec_driver_sql(f"EXPLAIN (ANALYZE, FORMAT JSON) {run}")).scalar()
        await conn.exec_driver_sql(f"DEALLOCATE {name}")
        await s.rollback()
    plan = plan if isinstance(plan, list) else json.loads(plan)
    return _work(plan[0]["Plan"], args)


async def _steady(stmt, params) -> int:
    """:func:`_steady_work` of ``stmt`` bound to ``params``."""
    compiled = stmt.compile(dialect=db.get_engine().dialect)
    return await _steady_work(compiled.string, [params[p] for p in compiled.positiontup])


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


async def _crowded_graph(svc):
    """A graph of N nodes and N - 1 edges on main, each changed on a draft, grown in partitions
    CROWD small graphs fill, after their statistics were taken: ``(graph_id, main, draft, crowd)``,
    ``crowd`` the small graphs' ids (:func:`_uncrowd`). Each table's partition then holds enough
    that autovacuum leaves its statistics as they were until the test is done."""
    made = await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws1",
                                  actor="alice")
    gid, main = made["graph_id"], made["main_branch_id"]
    heads, nodes, edges = (m.__table__.fullname for m in (EntityHeadORM, NodeVersionORM, EdgeVersionORM))
    async with db.graphver_session() as s:
        r = (await s.execute(text(
            "SELECT r FROM generate_series(0, CAST(:m AS int) - 1) AS r "
            "WHERE satisfies_hash_partition(CAST(:t AS regclass), CAST(:m AS int), r, CAST(:g AS text))"),
            {"t": heads, "m": config.PARTITIONS, "g": gid})).scalar_one()
        crowd = (await s.execute(text(
            "SELECT g FROM (SELECT 'crowd_' || :tag || '_' || i AS g "
            "FROM generate_series(1, CAST(:tries AS int)) AS i) AS c "
            "WHERE satisfies_hash_partition(CAST(:t AS regclass), CAST(:m AS int), CAST(:r AS int), c.g) "
            "LIMIT :k"), {"tag": os.urandom(4).hex(), "tries": 4 * config.PARTITIONS * CROWD, "t": heads,
                          "m": config.PARTITIONS, "r": r, "k": CROWD})).scalars().all()
        assert len(crowd) == CROWD
        rows = ("FROM unnest(CAST(:crowd AS text[])) AS g, generate_series(1, CAST(:n AS int)) AS i")
        await s.execute(service_mod._VOUCH_HEADS)
        await s.execute(text(
            f"INSERT INTO {heads} (graph_id, branch_id, entity_id, entity_kind, head_version_id, "
            "content_hash, is_tombstone, updated_at) "
            "SELECT g, 'b_' || g, k || i, CASE k WHEN 'e' THEN 'node' ELSE 'edge' END, 'v' || k || i, "
            f"'h', false, '2026-01-01T00:00:00+00:00' {rows}, unnest(ARRAY['e', 'x']) AS k"),
            {"crowd": crowd, "n": CROWD_ROWS})
        await s.execute(text(
            f"INSERT INTO {nodes} (graph_id, id, entity_id, commit_id, commit_seq, branch_id, op, "
            "content_hash, created_at) "
            "SELECT g, 've' || i, 'e' || i, 'c_' || g, 1, 'b_' || g, 'create', 'h', "
            f"'2026-01-01T00:00:00+00:00' {rows}"), {"crowd": crowd, "n": CROWD_ROWS})
        await s.execute(text(
            f"INSERT INTO {edges} (graph_id, id, entity_id, commit_id, commit_seq, branch_id, op, "
            "content_hash, source_entity_id, target_entity_id, created_at) "
            "SELECT g, 'vx' || i, 'x' || i, 'c_' || g, 1, 'b_' || g, 'create', 'h', 'e' || i, "
            f"'e' || (i % CAST(:n AS int) + 1), '2026-01-01T00:00:00+00:00' {rows}"),
            {"crowd": crowd, "n": CROWD_ROWS})
    async with db.graphver_session() as s:
        for table in (heads, nodes, edges):
            await s.execute(text(f"ANALYZE {table}_p{r}"))
    named = [_n(f"N{i}") for i in range(N)]
    for op in named:
        op["payload"]["qualifiedName"] = "q." + op["entity_id"]
    await svc.apply_ops(graph_id=gid, actor="alice", message="seed", ops=[
        *named, *(_e(f"E{i}", f"N{i}", f"N{i + 1}") for i in range(N - 1))])
    draft = await svc.open_draft(graph_id=gid, owner="alice", name="d")
    await svc.apply_ops(graph_id=gid, actor="alice", message="all", branch_id=draft, ops=[
        *(_u(f"N{i}", "node") for i in range(N)), *(_u(f"E{i}", "edge") for i in range(N - 1))])
    return gid, main, draft, crowd


async def _uncrowd(crowd) -> None:
    async with db.graphver_session() as s:
        for model in (EntityHeadORM, NodeVersionORM, EdgeVersionORM):
            await s.execute(text(f"DELETE FROM {model.__table__.fullname} WHERE graph_id = ANY(:g)"),
                            {"g": list(crowd)})


@contextlib.contextmanager
def _key_reads():
    """Collect the reads run on the versioned store meanwhile with a list of more than one key: per
    statement, the run that named the most, as ``{statement: (parameters, keys)}``."""
    reads: dict = {}

    def seen(_conn, _cursor, statement, parameters, _context, executemany):
        words = statement.upper().split()
        if (executemany or not words or words[0] not in ("SELECT", "WITH") or "PG_TEMP" in words
                or any(w in words for w in ("INSERT", "UPDATE", "DELETE"))):
            return
        keys = max((len(p) for p in parameters or () if isinstance(p, (list, tuple))), default=0)
        if keys > 1 and keys > reads.get(statement, ((), 0))[1]:
            reads[statement] = (list(parameters), keys)

    engine = db.get_engine().sync_engine
    event.listen(engine, "before_cursor_execute", seen)
    try:
        yield reads
    finally:
        event.remove(engine, "before_cursor_execute", seen)


def _report(over) -> str:
    """``over`` (:func:`_over`) a line per statement."""
    return "\n".join(f"{' '.join(str(k).split())[:400]}: {v}" for k, v in over.items())


async def _most(graph_id: str) -> int:
    """The most rows ``graph_id`` holds in one table: of its heads, node versions or edge versions."""
    async with db.graphver_session() as s:
        return max([(await s.execute(text(f"SELECT count(*) FROM {m.__table__.fullname} WHERE graph_id = :g"),
                                     {"g": graph_id})).scalar_one()
                    for m in (EntityHeadORM, NodeVersionORM, EdgeVersionORM)])


def _bound(keys: int, most: int) -> int:
    """What a read by ``keys`` keys may handle: a few rows a key, and twice the most rows its graph
    holds in a table (:func:`_most`), the walks a plan the statistics misled may take. A read that
    tests each of the graph's rows against every key handles their product."""
    return 6 * keys + 2 * most


async def _over(reads, most: int) -> dict:
    """Those of ``reads`` (:func:`_key_reads`) whose sixth run as the store plans it
    (:func:`_steady_work`) handles more than :func:`_bound`: ``{statement: (work, keys)}``."""
    over: dict = {}
    for statement, (params, keys) in reads.items():
        work = await _steady_work(statement, params)
        if work > _bound(keys, most):
            over[statement] = (work, keys)
    return over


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
        tgts = [f"N{i + 1}" for i in range(BATCH)]
        for end, keys in (("source", ids), ("target", tgts)):
            # Planned for its keys whatever the connection's plan mode (test_a_pair_lookup_is_planned_
            # for_its_keys_on_any_connection): the keys' heads or, Postgres sure the draft is small
            # (as where its statistics don't know it), one walk of the draft. Never one a pair.
            by_end = {"g": gid, "b": draft, "keys": keys}
            assert await _rows_read(snapshot._PAIRS[end], by_end, "entity_heads") <= 2 * BATCH
            assert await _steady(snapshot._PAIRS[end], by_end) <= 2 * BATCH + 2 * N
        # Still the right answers: every pair's edge, through the draft's heads.
        snap = await snapshot.open_snapshot(graph_id=gid, branch_id=draft)
        found = await snap.edges_by_pairs(zip(ids, tgts))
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


def test_a_big_graph_in_a_crowded_partition_is_never_read_once_a_key():
    async def case(svc):
        gid, main, draft, crowd = await _crowded_graph(svc)
        try:
            ids = [f"N{i}" for i in range(BATCH)]
            most = await _most(gid)
            over = {}
            for branch in (main, draft):
                work = await _steady(service_mod._HEADS_BY_ID, {"graph_id": gid, "branch_id": branch, "ids": ids})
                if work > _bound(BATCH, most):
                    over[("heads by id", "draft" if branch == draft else "main")] = (work, BATCH)
            # A window's ids, newest at the draft's last commit (their heads) and at the commit before
            # (their history: each changed since).
            await svc.apply_ops(graph_id=gid, actor="alice", message="again", branch_id=draft, ops=[
                {"op": "update", "entity_kind": "node", "entity_id": i, "payload": {"properties": {"rev": 2}}}
                for i in ids])
            async with db.graphver_session() as s:
                seqs = (await s.execute(text(
                    f"SELECT DISTINCT commit_seq FROM {NodeVersionORM.__table__.fullname} "
                    "WHERE graph_id = :g AND branch_id = :b ORDER BY 1"), {"g": gid, "b": draft})).scalars().all()
            assert len(seqs) == 2, seqs
            most = await _most(gid)
            for seq in seqs:
                with _key_reads() as reads:
                    async with db.graphver_session() as s:
                        got = await svc._newest_rows(s.execute, gid, draft, ids, seq, service_mod._skeleton_columns)
                assert sorted(got) == sorted(ids)
                assert len(reads) >= 2, list(reads)
                over.update(await _over(reads, most))
            # The draft's snapshot, as an import's windows read it: its entities by id and by key,
            # and the edges at their ends.
            snap = await snapshot.open_snapshot(graph_id=gid, branch_id=draft)
            ends = [f"N{i + 1}" for i in range(BATCH)]
            with _key_reads() as reads:
                assert len(await snap.lookup_live("node", ids)) == BATCH
                assert len(await snap.lookup_live("edge", [f"E{i}" for i in range(BATCH)])) == BATCH
                assert len(await snap.nodes_by_urn([f"urn:{i}" for i in ids])) == BATCH
                assert len(await snap.nodes_by_qname([f"q.{i}" for i in ids])) == BATCH
                assert len(await snap.edge_ids_between(ids, ends)) == BATCH
                assert len(await snap.incident_edges(ids)) == BATCH
                assert len(await snap.containment_links(ids, {"FLOWS_TO": False})) == BATCH - 1
            assert len(reads) >= 6, list(reads)
            over.update(await _over(reads, most))
            assert not over, _report(over)
        finally:
            await _uncrowd(crowd)
    _run(case)


def test_an_imports_key_reads_never_read_the_graph_once_a_key(monkeypatch):
    monkeypatch.setattr(config, "IMPORT_COMMIT_WINDOW", BATCH)

    async def stale(_graph_id):
        """The partitions' statistics stay as they were before the graph grew."""

    monkeypatch.setattr(import_worker, "_analyze_graph", stale)

    def node(i, name):
        return {"kind": "node", "urn": f"urn:{i}", "entityType": "Table", "displayName": name}

    def edge(src, tgt):
        return {"kind": "edge", "edgeType": "FLOWS_TO", "sourceUrn": f"urn:{src}", "targetUrn": f"urn:{tgt}"}

    async def case(svc):
        gid, _main, draft, crowd = await _crowded_graph(svc)
        root = tempfile.mkdtemp(prefix="bounded-")
        store = LocalFsObjectStore(root)
        ie = ImportExportService(versioning=svc, store=store)

        async def run(mode, lines):
            key = storage_key("ws1", gid, os.urandom(4).hex(), "source.ndjson")

            async def body():
                yield ("\n".join(json.dumps(x) for x in lines) + "\n").encode()

            await store.put_stream(key, body())
            job = await ie.create_import_job(workspace_id="ws1", data_source_id=gid, graph_id=gid,
                                             actor="alice", import_format="ndjson", source_uri=key,
                                             reconcile_mode=mode, branch_id=draft)
            with _key_reads() as reads:
                summary = await ImportWorker(svc, store).run(job["job_id"])
            return {k: summary[k] for k in ("new", "updated", "unchanged", "deleted", "invalid")}, reads

        try:
            # Every node renamed, every edge as it was, and new nodes, each with an edge to it.
            summary, reads = await run("upsert", [
                *(node(f"N{i}", f"N{i}!") for i in range(N)), *(edge(f"N{i}", f"N{i + 1}") for i in range(N - 1)),
                *(node(f"M{i}", "M") for i in range(BATCH)), *(edge(f"N{i}", f"M{i}") for i in range(BATCH))])
            assert summary == {"new": 2 * BATCH, "updated": N, "unchanged": N - 1, "deleted": 0, "invalid": 0}, summary
            # Half the graph: the rest, the new nodes and every edge at them deleted.
            half = N // 2
            summary, replaced = await run("replace", [
                *(node(f"N{i}", f"N{i}!") for i in range(half)), *(edge(f"N{i}", f"N{i + 1}") for i in range(half - 1))])
            assert summary == {"new": 0, "updated": 0, "unchanged": 2 * half - 1,
                               "deleted": 2 * (N - half + BATCH), "invalid": 0}, summary
            assert len(reads) >= 3 and len(replaced) >= 3, (list(reads), list(replaced))
            most = await _most(gid)
            over = await _over(reads, most)
            over.update(await _over(replaced, most))
            assert not over, _report(over)
        finally:
            shutil.rmtree(root, ignore_errors=True)
            await _uncrowd(crowd)
    _run(case)


#: Postgres reading every table without an index (``SET LOCAL``): what it does with the one it takes
#: when the statistics cost them all alike.
_NO_INDEXES = ("enable_indexscan = off", "enable_indexonlyscan = off", "enable_bitmapscan = off")


async def _partitions_rows(graph_id: str) -> int:
    """The rows of the largest of the partitions ``graph_id``'s heads and versions live in."""
    async with db.graphver_session() as s:
        most = 0
        for model in (EntityHeadORM, NodeVersionORM, EdgeVersionORM):
            part = await s.scalar(text(f"SELECT tableoid::regclass::text FROM {model.__table__.fullname} "
                                       "WHERE graph_id = :g LIMIT 1"), {"g": graph_id})
            most = max(most, await s.scalar(text(f"SELECT count(*) FROM {part}")))
    return most


def test_an_edge_windows_pair_lookup_never_reads_a_branch_once_a_pair():
    """An edge window's lookup of its rows' pairs (``Snapshot.edges_by_pairs``), each of its reads
    run with Postgres reading the tables without an index. Where the statistics don't know a draft,
    every index of the heads costs the same for one pair, and Postgres takes the shortest,
    ``ix_heads_kind``: in a fresh database, a draft opened after its graph was analyzed (an
    edges-only import's, its node phase over with the draft empty) and grown to 10,000 heads was
    walked once per pair, 12.8 s for a window's 10,000 pairs, until autovacuum analyzed it. Each read
    may read the partitions a few times at most, never once a pair."""
    async def case(svc):
        gid = (await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws1",
                                      actor="alice"))["graph_id"]
        await svc.apply_ops(graph_id=gid, actor="alice", message="seed", ops=[
            *(_n(f"N{i}") for i in range(N)), *(_e(f"E{i}", f"N{i}", f"N{i + 1}") for i in range(N - 1))])
        draft = await svc.open_draft(graph_id=gid, owner="alice", name="d")
        await svc.apply_ops(graph_id=gid, actor="alice", message="edges", branch_id=draft,
                            ops=[_u(f"E{i}", "edge") for i in range(N - 1)])
        snap = await snapshot.open_snapshot(graph_id=gid, branch_id=draft)
        with _key_reads() as reads:
            found = await snap.edges_by_pairs((f"N{i}", f"N{i + 1}") for i in range(BATCH))
        assert found == {(f"N{i}", f"N{i + 1}", "FLOWS_TO"): f"E{i}" for i in range(BATCH)}
        assert reads, "the lookup read nothing by a list of keys"
        rows = await _partitions_rows(gid)
        over = {}
        for statement, (params, keys) in reads.items():
            work = await _steady_work(statement, params, _NO_INDEXES)
            if work > 6 * keys + 2 * rows:
                over[statement] = (work, keys)
        assert not over, _report(over)
    _run(case)


def test_a_pair_lookup_is_planned_for_its_keys_on_any_connection():
    """The pair lookup's keys are one array: a generic plan has them as a parameter, and a walk of
    the branch under it tests each head against the keys one by one. So the lookup has each run
    planned for its keys, even on a connection whose statements may come to generic plans
    (``GRAPHVER_PLAN_CACHE_MODE=auto``); here, one that forces them."""
    async def case(svc):
        made = await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws1",
                                      actor="alice")
        await svc.apply_ops(graph_id=made["graph_id"], actor="alice", message="seed", ops=[
            *(_n(f"N{i}") for i in range(3)), *(_e(f"E{i}", f"N{i}", f"N{i + 1}") for i in range(2))])
        async with snapshot.pinned_reads():
            s = snapshot._PINNED.get()
            await s.execute(text("SET LOCAL plan_cache_mode = force_generic_plan"))
            snap = await snapshot.open_snapshot(graph_id=made["graph_id"])
            found = await snap.edges_by_pairs([("N0", "N1"), ("N1", "N2")])
            plans = (await s.execute(text(
                "SELECT generic_plans, custom_plans FROM pg_prepared_statements WHERE position("
                "'SELECT entity_id, source_entity_id, target_entity_id FROM' IN statement) = 1"))).all()
        assert found == {("N0", "N1", "FLOWS_TO"): "E0", ("N1", "N2", "FLOWS_TO"): "E1"}
        assert plans and all(p.generic_plans == 0 and p.custom_plans > 0 for p in plans), plans
    _run(case)


def test_the_versioned_store_plans_every_run_for_its_values():
    async def case(_svc):
        probe = text(f"SELECT id FROM {GraphORM.__table__.fullname} WHERE id = :g /* plan-mode probe */")
        # The pool's connections, and those of their own a lock or a draft export's reads hold.
        for opened in (db.graphver_session, db.graphver_lock_session):
            async with opened() as s:
                for _ in range(10):
                    await s.execute(probe, {"g": "none"})
                plans = (await s.execute(text(
                    "SELECT generic_plans, custom_plans FROM pg_prepared_statements "
                    "WHERE statement LIKE '%plan-mode probe */'"))).one()
            assert (plans.generic_plans, plans.custom_plans) == (0, 10), (opened.__name__, plans)
    _run(case)

