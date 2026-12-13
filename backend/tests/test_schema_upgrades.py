"""``ck_jobs_type`` allows every job type the code writes, on every kind of graphver store — and
the graphver tables and indexes added since (``bootstrap_nodes``; the import_rows index swap) reach
every store too.

``20260928_1000_jobs_publish`` rebuilt the check from a list that forgot ``purge``, dropping it on
every database without a purge row; a store built from the models never had it either — so deleting
a data source permanently failed at the INSERT. Migration ``20261008_1000_jobs_check_widen`` widens
it back (and adds ``package_inspect``), and ``create_schema_and_partitions`` applies the same widening
on every worker start, because a separate ``GRAPHVER_DB_URL`` is a database alembic never reaches.
Widen-only: a type some row already holds is never dropped, in either direction.

The ORM/migration agreement is checked without a database; the rest needs Postgres
(``GRAPHVER_E2E=1``) and rewrites the check of the ``MANAGEMENT_DB_URL`` database's graphver.jobs.
"""
from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from backend.app.services.versioning import config, db, models
from backend.app.services.versioning.job_lease import QUEUED
from backend.app.services.versioning.models import JOB_TYPES, JobORM

_VERSIONS = Path(__file__).resolve().parents[1] / "alembic" / "versions"
_MIGRATION = _VERSIONS / "20261008_1000_jobs_check_widen.py"


def _migration(path=_MIGRATION):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_models_and_the_migration_require_the_same_types():
    check = next(c for c in JobORM.__table__.constraints if getattr(c, "name", "") == "ck_jobs_type")
    for job_type in JOB_TYPES:
        assert f"'{job_type}'" in str(check.sqltext)
    assert {"purge", "package_inspect"} <= set(JOB_TYPES)
    migration = _migration()
    assert set(migration._REQUIRED) <= set(JOB_TYPES)
    assert migration.down_revision == "20260930_1000_outbox_type_time"
    # The latest migration to widen it requires every type the code writes.
    assert set(_migration(_FORK_SYNC)._REQUIRED) | {"save", "property"} == set(JOB_TYPES)
    assert set(_migration(_SAVE_JOBS)._REQUIRED) | {"property"} == set(JOB_TYPES)
    property_jobs = _migration(_PROPERTY_JOBS)
    assert set(property_jobs._REQUIRED) == set(JOB_TYPES)
    assert property_jobs.revision == _PROPERTY_JOBS.stem and len(property_jobs.revision) <= 32
    assert property_jobs.down_revision == "20261119_1500_merge_view_members"


def test_the_preflight_table_and_the_import_rows_indexes_follow_on():
    """``bootstrap_nodes`` (20261008_1100) and the import_rows index swap (20261008_1200) follow the
    widen, and the models declare what they create."""
    nodes = _migration(_VERSIONS / "20261008_1100_bootstrap_nodes.py")
    rows = _migration(_VERSIONS / "20261008_1200_import_rows_idx.py")
    assert nodes.down_revision == "20261008_1000_jobs_check_widen"
    assert rows.down_revision == nodes.revision == "20261008_1100_bootstrap_nodes"
    table = models.BootstrapNodeORM.__table__
    assert [c.name for c in table.primary_key.columns] == ["graph_id", "falkor_id"]
    assert table.c.last_synced_at.type.timezone, "ranked chronologically, so TIMESTAMPTZ"
    dupes = next(i for i in table.indexes if i.name == "ix_bootstrap_nodes_dupes")
    assert "copy_rank IS NOT NULL" in str(dupes.dialect_options["postgresql"]["where"])
    assert {i.name for i in models.ImportRowORM.__table__.indexes} == {
        "ix_import_rows_kind_row", "ix_import_rows_matched"}


e2e = pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres")
_JOBS = f'"{models._SCHEMA}"."jobs"'
_PUBLISH_ERA = "'ingest','projection','rebuild','export','bootstrap','publish'"


@pytest.fixture
async def store():
    db._engine = None
    db._session_factory = None
    await models.create_schema_and_partitions()
    yield db.get_engine()
    async with db.get_engine().begin() as conn:            # leave it as the code needs it
        await conn.run_sync(models._ensure_schema_upgrades)
    await db.dispose_engine()


@contextlib.asynccontextmanager
async def _scratch(engine):
    """A transaction that is rolled back, on a jobs table holding no row of the types under test —
    so only the REQUIRED list, never a row that happens to be there, can make the check allow them."""
    async with engine.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.execute(text(
                f"DELETE FROM {_JOBS} WHERE job_type IN ('purge', 'package_inspect')"))
            yield conn
        finally:
            await trans.rollback()


async def _set_check(conn, values: str) -> None:
    await conn.execute(text(f"ALTER TABLE {_JOBS} DROP CONSTRAINT IF EXISTS ck_jobs_type"))
    await conn.execute(text(f"ALTER TABLE {_JOBS} ADD CONSTRAINT ck_jobs_type "
                            f"CHECK (job_type IN ({values})) NOT VALID"))


async def _check(conn):
    return (await conn.execute(text(
        "SELECT oid, pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'ck_jobs_type' "
        f"AND conrelid = CAST('{_JOBS}' AS regclass)"))).one()


async def _insert(conn, job_type: str) -> None:
    await conn.execute(text(
        f"INSERT INTO {_JOBS} (id, job_type, graph_id, status, progress, total, processed, "
        "batch_size, retry_count, max_retries, last_sequence, auto_publish, created_at) "
        "VALUES (:id, :t, 'g_schema', 'cancelled', 0, 0, 0, 1, 0, 0, 0, false, '2026-10-08')"),
        {"id": f"vjob_schema_{job_type}_{os.urandom(3).hex()}", "t": job_type})


@e2e
async def test_a_store_alembic_never_reached_is_widened_on_start(store):
    async with _scratch(store) as conn:
        await _set_check(conn, _PUBLISH_ERA)               # what 20260928 left without purge rows
        await conn.run_sync(models._ensure_schema_upgrades)
        _oid, definition = await _check(conn)
        for job_type in JOB_TYPES:
            assert f"'{job_type}'" in definition
        await _insert(conn, "purge")
        await _insert(conn, "package_inspect")


@e2e
async def test_a_wide_enough_check_is_left_alone_and_a_present_type_is_kept(store):
    async with store.begin() as conn:
        await conn.execute(text(f"ALTER TABLE {_JOBS} DROP CONSTRAINT IF EXISTS ck_jobs_type"))
        await _insert(conn, "legacy_kind")                 # some other producer's type
        await conn.run_sync(models.widen_job_type_check, JOB_TYPES)
        oid, definition = await _check(conn)
        assert "'legacy_kind'" in definition, "a type a row holds is never dropped"
        await conn.run_sync(models.widen_job_type_check, JOB_TYPES)
        assert (await _check(conn))[0] == oid, "already wide enough: not rebuilt"
        await conn.execute(text(f"DELETE FROM {_JOBS} WHERE job_type = 'legacy_kind'"))
        await conn.execute(text(f"ALTER TABLE {_JOBS} DROP CONSTRAINT ck_jobs_type"))


@e2e
async def test_the_migration_widens_up_and_never_narrows_down(store):
    migration = _migration()
    async with _scratch(store) as conn:
        await _set_check(conn, _PUBLISH_ERA)

        def upgrade(sync_conn):
            migration.op = SimpleNamespace(get_bind=lambda: sync_conn)
            migration.upgrade()

        def downgrade(sync_conn):
            migration.op = SimpleNamespace(get_bind=lambda: sync_conn)
            migration.downgrade()

        await conn.run_sync(upgrade)
        await _insert(conn, "purge")
        await conn.run_sync(downgrade)
        _oid, definition = await _check(conn)
        assert "'purge'" in definition and "'package_inspect'" in definition


@e2e
async def test_lane_pods_starting_together_all_bring_the_schema_up(store):
    async with store.begin() as conn:
        await _set_check(conn, _PUBLISH_ERA)
    await asyncio.gather(*[models.create_schema_and_partitions() for _ in range(4)])
    async with store.begin() as conn:
        _oid, definition = await _check(conn)
        assert "'purge'" in definition and "'package_inspect'" in definition


async def _indexes(conn, table: str) -> set:
    return {r[0] for r in (await conn.execute(text(
        "SELECT indexname FROM pg_indexes WHERE schemaname = :s AND tablename = :t"),
        {"s": models._SCHEMA, "t": table})).all()}


@e2e
async def test_a_store_alembic_never_reached_gets_the_import_rows_indexes(store):
    rows = f'"{models._SCHEMA}"."import_rows"'
    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.execute(text(f'DROP INDEX IF EXISTS "{models._SCHEMA}".ix_import_rows_kind_row'))
            await conn.execute(text(f"CREATE INDEX ix_import_rows_match ON {rows} "
                                    "(job_id, kind, match_key)"))
            await conn.execute(text(f"CREATE INDEX ix_import_rows_status ON {rows} (job_id, status)"))
            await conn.run_sync(models._ensure_schema_upgrades)
            got = await _indexes(conn, "import_rows")
            assert "ix_import_rows_kind_row" in got
            assert not {"ix_import_rows_match", "ix_import_rows_status"} & got
            await conn.run_sync(models._ensure_schema_upgrades)        # and again: a no-op
        finally:
            await trans.rollback()


@e2e
async def test_the_preflight_and_index_migrations_round_trip(store):
    nodes = _migration(_VERSIONS / "20261008_1100_bootstrap_nodes.py")
    rows = _migration(_VERSIONS / "20261008_1200_import_rows_idx.py")

    def run(module, step):
        def apply(sync_conn):
            module.op = SimpleNamespace(get_bind=lambda: sync_conn)
            getattr(module, step)()
        return apply

    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.run_sync(run(rows, "downgrade"))
            await conn.run_sync(run(nodes, "downgrade"))
            assert "ix_import_rows_status" in await _indexes(conn, "import_rows")
            assert not await _indexes(conn, "bootstrap_nodes")
            await conn.run_sync(run(nodes, "upgrade"))
            await conn.run_sync(run(rows, "upgrade"))
            assert await _indexes(conn, "bootstrap_nodes") == {
                "pk_bootstrap_nodes", "ix_bootstrap_nodes_urn", "ix_bootstrap_nodes_dupes"}
            assert "ix_import_rows_kind_row" in await _indexes(conn, "import_rows")
            await conn.run_sync(run(nodes, "upgrade"))                  # idempotent
            await conn.run_sync(run(rows, "upgrade"))
        finally:
            await trans.rollback()


# ── uq_ps_key: one versioned graph per FalkorDB graph (20261017_1500_gv_ps_keys) ──────────────
_PS_KEYS = _VERSIONS / "20261017_1500_gv_ps_keys.py"


def test_one_versioned_graph_per_falkordb_key_is_declared_and_migrated():
    index = next(i for i in models.ProjectionStateORM.__table__.indexes if i.name == "uq_ps_key")
    assert index.unique
    assert "falkor_graph_name IS NOT NULL" in str(index.dialect_options["postgresql"]["where"])
    keys = _migration(_PS_KEYS)
    assert keys.revision == _PS_KEYS.stem


async def _pin(conn, name: str, *, deleted: bool = False, owns: bool = False) -> str:
    from sqlalchemy import insert
    gid = (await conn.execute(insert(models.GraphORM).values(
        data_source_id="ds_keys_" + os.urandom(3).hex(), workspace_id="ws_keys", kind="manual",
        deleted_at=models._now() if deleted else None).returning(models.GraphORM.id))).scalar_one()
    await conn.execute(insert(models.ProjectionStateORM).values(
        graph_id=gid, falkor_graph_name=name, owns_falkor_graph=owns))
    return gid


async def _pin_of(conn, gid: str):
    return (await conn.execute(text(
        f'SELECT falkor_graph_name FROM "{models._SCHEMA}".projection_state WHERE graph_id = :g'),
        {"g": gid})).scalar_one()


@contextlib.asynccontextmanager
async def _without_ps_key(engine):
    async with engine.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.execute(text(f'DROP INDEX IF EXISTS "{models._SCHEMA}".uq_ps_key'))
            yield conn
        finally:
            await trans.rollback()


@e2e
async def test_a_store_alembic_never_reached_gets_uq_ps_key(store):
    async with _without_ps_key(store) as conn:
        key = "gvt_keys_" + os.urandom(3).hex()
        live = await _pin(conn, key)
        stale = await _pin(conn, key, deleted=True)          # a tombstoned graph not owning the key
        await conn.run_sync(models._ensure_schema_upgrades)
        assert "uq_ps_key" in await _indexes(conn, "projection_state")
        assert await _pin_of(conn, stale) is None and await _pin_of(conn, live) == key
        await conn.run_sync(models._ensure_schema_upgrades)        # and again: a no-op


@e2e
async def test_live_duplicates_never_stop_a_worker_but_stop_the_migration(store, caplog):
    async with _without_ps_key(store) as conn:
        key = "gvt_keys_" + os.urandom(3).hex()
        first, second = await _pin(conn, key), await _pin(conn, key)
        await conn.run_sync(models._ensure_schema_upgrades)        # logs, never raises
        assert "uq_ps_key" not in await _indexes(conn, "projection_state")
        assert first in caplog.text and second in caplog.text

        migration = _migration(_PS_KEYS)

        def upgrade(sync_conn):
            migration.op = SimpleNamespace(get_bind=lambda: sync_conn,
                                           execute=lambda sql: sync_conn.execute(text(sql)))
            migration.upgrade()

        with pytest.raises(RuntimeError, match=first):
            await conn.run_sync(upgrade)


@e2e
async def test_the_ps_key_migration_round_trips(store):
    migration = _migration(_PS_KEYS)

    def run(step):
        def apply(sync_conn):
            migration.op = SimpleNamespace(get_bind=lambda: sync_conn,
                                           execute=lambda sql: sync_conn.execute(text(sql)))
            getattr(migration, step)()
        return apply

    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.run_sync(run("downgrade"))
            assert "uq_ps_key" not in await _indexes(conn, "projection_state")
            await conn.run_sync(run("upgrade"))
            assert "uq_ps_key" in await _indexes(conn, "projection_state")
            await conn.run_sync(run("upgrade"))                     # idempotent
        finally:
            await trans.rollback()


# ── projection fencing (20261017_1550_gv_ps_fencing) ──────────────────────────────────────────
_PS_FENCING = _VERSIONS / "20261017_1550_gv_ps_fencing.py"
_FENCING_COLUMNS = {"epoch", "failed_attempts", "next_retry_at"}


def test_the_fencing_columns_are_declared_and_migrated():
    """A store ``create_all`` builds must equal the migrated one: the NOT NULL columns carry their
    default on the server too."""
    table = models.ProjectionStateORM.__table__
    for name in ("epoch", "failed_attempts"):
        assert not table.c[name].nullable and str(table.c[name].server_default.arg) == "0", name
    assert table.c.next_retry_at.nullable
    fencing = _migration(_PS_FENCING)
    assert fencing.revision == _PS_FENCING.stem
    assert fencing.down_revision == "20261017_1500_gv_ps_keys"


async def _ps_columns(conn) -> set:
    return {r[0] for r in (await conn.execute(text(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = :s AND table_name = 'projection_state'"),
        {"s": models._SCHEMA})).all()}


@e2e
async def test_a_store_alembic_never_reached_gets_the_fencing_columns(store):
    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            for column in sorted(_FENCING_COLUMNS):
                await conn.execute(text(
                    f'ALTER TABLE "{models._SCHEMA}".projection_state DROP COLUMN {column}'))
            await conn.run_sync(models._ensure_schema_upgrades)
            assert _FENCING_COLUMNS <= await _ps_columns(conn)
            await conn.run_sync(models._ensure_schema_upgrades)        # and again: a no-op
        finally:
            await trans.rollback()


@e2e
async def test_the_fencing_migration_round_trips(store):
    migration = _migration(_PS_FENCING)

    def run(step):
        def apply(sync_conn):
            migration.op = SimpleNamespace(get_bind=lambda: sync_conn,
                                           execute=lambda sql: sync_conn.execute(text(sql)))
            getattr(migration, step)()
        return apply

    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.run_sync(run("downgrade"))
            assert not _FENCING_COLUMNS & await _ps_columns(conn)
            await conn.run_sync(run("upgrade"))
            assert _FENCING_COLUMNS <= await _ps_columns(conn)
            await conn.run_sync(run("upgrade"))                     # idempotent
        finally:
            await trans.rollback()


# ── uq_commits_idem: one commit per idempotency key on a branch (20261017_1900_gv_commits_idem) ──
_COMMITS_IDEM = _VERSIONS / "20261017_1900_gv_commits_idem.py"


def test_the_commit_key_index_is_migrated():
    assert _migration(_COMMITS_IDEM).revision == _COMMITS_IDEM.stem


async def _commit(conn, gid: str, branch: str, seq: int, key: str) -> str:
    cid = f"cmt_idem_{os.urandom(4).hex()}"
    await conn.execute(text(
        f'INSERT INTO "{models._SCHEMA}".commits (graph_id, id, branch_id, commit_seq, kind, '
        "created_at, idempotency_key) VALUES (:g, :id, :b, :seq, 'edit', '2026-10-17', :k)"),
        {"g": gid, "id": cid, "b": branch, "seq": seq, "k": key})
    return cid


async def _key_of(conn, gid: str, cid: str):
    return (await conn.execute(text(
        f'SELECT idempotency_key FROM "{models._SCHEMA}".commits WHERE graph_id = :g AND id = :id'),
        {"g": gid, "id": cid})).scalar_one()


@contextlib.asynccontextmanager
async def _without_commits_idem(engine):
    async with engine.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.execute(text(f'DROP INDEX IF EXISTS "{models._SCHEMA}".uq_commits_idem'))
            yield conn
        finally:
            await trans.rollback()


@e2e
async def test_a_store_alembic_never_reached_gets_uq_commits_idem(store):
    async with _without_commits_idem(store) as conn:
        gid = "g_idem_" + os.urandom(3).hex()
        first = await _commit(conn, gid, "br_a", 1, "changes:u:k")
        repeat = await _commit(conn, gid, "br_a", 2, "changes:u:k")   # raced in before the index
        other = await _commit(conn, gid, "br_b", 1, "changes:u:k")    # another branch: its own
        await conn.run_sync(models._ensure_schema_upgrades)
        assert "uq_commits_idem" in await _indexes(conn, "commits")
        assert await _key_of(conn, gid, first) == "changes:u:k"
        assert await _key_of(conn, gid, repeat) is None
        assert await _key_of(conn, gid, other) == "changes:u:k"
        await conn.run_sync(models._ensure_schema_upgrades)        # and again: a no-op


@e2e
async def test_a_commit_key_index_that_cannot_be_built_never_stops_a_worker(store, monkeypatch):
    def refuse(conn):
        raise RuntimeError("lock timeout")

    monkeypatch.setattr(models, "ensure_commits_idem_index", refuse)
    async with _without_commits_idem(store) as conn:
        await conn.run_sync(models._ensure_schema_upgrades)        # logs, never raises
        assert (await conn.execute(text("SELECT 1"))).scalar() == 1


@e2e
async def test_a_busy_table_never_stalls_a_worker_start(store):
    """A save or a job's heartbeat holding ``commits`` or ``jobs`` open: each index build waits at
    most five seconds for its table, then is left for the next start, rather than queue every
    later write on the table behind it. The statement timeout stands in for a wait that has no
    end of its own."""
    async with store.begin() as conn:
        await conn.execute(text(f'DROP INDEX IF EXISTS "{models._SCHEMA}".uq_commits_idem'))
        await conn.execute(text(f'DROP INDEX IF EXISTS "{models._SCHEMA}".uq_jobs_ingest_active'))
    async with store.connect() as holder, store.connect() as conn:
        held = await holder.begin()
        try:
            await holder.execute(text(
                f'LOCK TABLE "{models._SCHEMA}".commits, {_JOBS} IN ROW EXCLUSIVE MODE'))
            async with conn.begin():
                await conn.execute(text("SET LOCAL statement_timeout = '20s'"))
                started = time.monotonic()
                await conn.run_sync(models._ensure_schema_upgrades)    # logs, never raises
                waited = time.monotonic() - started
                assert "uq_commits_idem" not in await _indexes(conn, "commits")
                assert "uq_jobs_ingest_active" not in await _indexes(conn, "jobs")
        finally:
            await held.rollback()
    assert waited < 15, f"waited {waited:.0f}s for the busy tables"   # the store fixture rebuilds them


@e2e
@pytest.mark.parametrize("table", ["jobs", "merge_requests", "graphs"])
async def test_a_busy_table_stops_a_worker_start_that_needs_its_step(store, table):
    """``ck_jobs_type``, ``merge_requests.approvals`` and the graphs' lifecycle columns are steps
    the running code needs: without them a new job type fails its INSERT and every merge request
    or graph query its SELECT. Their wait is bounded too, but then the start fails, so the
    worker's restart tries again, rather than run without them."""
    async with store.begin() as conn:
        if table == "jobs":
            await _set_check(conn, _PUBLISH_ERA)
        elif table == "merge_requests":
            await conn.execute(text(
                f'ALTER TABLE "{models._SCHEMA}".merge_requests DROP COLUMN approvals'))
        else:
            await conn.execute(text(
                f'ALTER TABLE "{models._SCHEMA}".graphs DROP COLUMN lifecycle_rev'))
    async with store.connect() as holder, store.connect() as conn:
        held = await holder.begin()
        try:
            await holder.execute(text(
                f'LOCK TABLE "{models._SCHEMA}"."{table}" IN ACCESS SHARE MODE'))
            async with conn.begin():
                await conn.execute(text("SET LOCAL statement_timeout = '20s'"))
                with pytest.raises(DBAPIError, match="lock timeout"):
                    await conn.run_sync(models._ensure_schema_upgrades)
        finally:
            await held.rollback()                           # the store fixture brings them back


@e2e
async def test_the_commit_key_migration_round_trips(store):
    migration = _migration(_COMMITS_IDEM)

    def run(step):
        def apply(sync_conn):
            migration.op = SimpleNamespace(get_bind=lambda: sync_conn,
                                           execute=lambda sql: sync_conn.execute(text(sql)))
            getattr(migration, step)()
        return apply

    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.run_sync(run("downgrade"))
            assert "uq_commits_idem" not in await _indexes(conn, "commits")
            assert "ix_commits_idem" in await _indexes(conn, "commits")
            await conn.run_sync(run("upgrade"))
            assert "uq_commits_idem" in await _indexes(conn, "commits")
            await conn.run_sync(run("upgrade"))                     # idempotent
        finally:
            await trans.rollback()


# ── uq_jobs_ingest_active: one active import per draft (20261017_1950_gv_ingest_active) ──
_INGEST_ACTIVE = _VERSIONS / "20261017_1950_gv_ingest_active.py"


def test_one_active_import_per_draft_is_migrated_and_modelled():
    migration = _migration(_INGEST_ACTIVE)
    assert migration.revision == _INGEST_ACTIVE.stem
    assert migration.down_revision == "20261017_1900_gv_commits_idem"
    index = next(i for i in JobORM.__table__.indexes if i.name == "uq_jobs_ingest_active")
    assert index.unique and [c.name for c in index.columns] == ["branch_id"]
    assert str(index.dialect_options["postgresql"]["where"]) == models._INGEST_ACTIVE


def _ago(secs: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=secs)).isoformat()


async def _ingest(conn, branch: str, *, status: str = "pending", phase=None, created: float = 0,
                  updated=None, started=None) -> str:
    jid = f"vjob_one_{os.urandom(4).hex()}"
    await conn.execute(text(
        f"INSERT INTO {_JOBS} (id, job_type, graph_id, branch_id, status, current_phase, progress, "
        "total, processed, batch_size, retry_count, max_retries, last_sequence, auto_publish, "
        "created_at, updated_at, started_at) VALUES (:id, 'ingest', 'g_one', :b, :st, :ph, 0, 0, 0, "
        "1, 0, 0, 0, false, :c, :u, :s)"),
        {"id": jid, "b": branch, "st": status, "ph": phase, "c": _ago(created),
         "u": _ago(updated if updated is not None else created),
         "s": _ago(started) if started is not None else None})
    return jid


async def _state(conn, jid: str):
    return tuple((await conn.execute(text(
        f"SELECT status, error_message FROM {_JOBS} WHERE id = :id"), {"id": jid})).one())


def _branch() -> str:
    return "br_one_" + os.urandom(3).hex()


@contextlib.asynccontextmanager
async def _without_ingest_active(engine):
    async with engine.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.execute(text(f'DROP INDEX IF EXISTS "{models._SCHEMA}".uq_jobs_ingest_active'))
            yield conn
        finally:
            await trans.rollback()


def _run_ingest_active(step: str):
    migration = _migration(_INGEST_ACTIVE)

    def apply(sync_conn):
        migration.op = SimpleNamespace(get_bind=lambda: sync_conn,
                                       execute=lambda sql: sync_conn.execute(text(sql)))
        getattr(migration, step)()
    return apply


@e2e
async def test_a_store_alembic_never_reached_gets_uq_jobs_ingest_active(store):
    """Before the build, the jobs nothing will run are failed by the reaper's rules, and of two
    queued imports on one draft the later is failed: it never started."""
    async with _without_ingest_active(store) as conn:
        cut_off, live = _branch(), _branch()
        never_queued = await _ingest(conn, cut_off, created=2 * 3600)   # its upload was cut off
        retried = await _ingest(conn, cut_off, phase=QUEUED, created=60)
        timed_out = await _ingest(conn, _branch(), phase=QUEUED,
                                  updated=config.TRANSFER_QUEUE_TIMEOUT_SECS + 60)
        first = await _ingest(conn, live, phase=QUEUED, created=60)
        second = await _ingest(conn, live, phase=QUEUED, created=30)
        await conn.run_sync(models._ensure_schema_upgrades)
        assert "uq_jobs_ingest_active" in await _indexes(conn, "jobs")
        assert await _state(conn, never_queued) == ("failed", config.JOB_NEVER_QUEUED)
        assert await _state(conn, timed_out) == ("failed", config.JOB_NOT_STARTED)
        assert await _state(conn, retried) == await _state(conn, first) == ("pending", None)
        status, message = await _state(conn, second)
        assert status == "failed" and "Another import was already running" in message
        await conn.run_sync(models._ensure_schema_upgrades)        # and again: a no-op


@e2e
async def test_a_running_import_is_never_failed_to_build_the_index(store):
    """Two imports running on one draft (old workers mid-upgrade): the migration stops and names
    them; a worker start leaves the index for a later start."""
    async with _without_ingest_active(store) as conn:
        branch = _branch()
        a = await _ingest(conn, branch, status="running", started=60, created=90)
        b = await _ingest(conn, branch, status="running", started=30, created=60)
        with pytest.raises(RuntimeError, match=branch):
            await conn.run_sync(_run_ingest_active("upgrade"))
        await conn.run_sync(models._ensure_schema_upgrades)        # logs, never raises
        assert "uq_jobs_ingest_active" not in await _indexes(conn, "jobs")
        assert await _state(conn, a) == await _state(conn, b) == ("running", None)


@e2e
async def test_the_one_active_import_migration_round_trips(store):
    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.run_sync(_run_ingest_active("downgrade"))
            assert "uq_jobs_ingest_active" not in await _indexes(conn, "jobs")
            await conn.run_sync(_run_ingest_active("upgrade"))
            assert "uq_jobs_ingest_active" in await _indexes(conn, "jobs")
            await conn.run_sync(_run_ingest_active("upgrade"))      # idempotent
        finally:
            await trans.rollback()


# ── reseeding status (20261017_2000_gv_ps_reseeding) ──────────────────────────────────────────
_PS_RESEEDING = _VERSIONS / "20261017_2000_gv_ps_reseeding.py"
_PS = f'"{models._SCHEMA}"."projection_state"'


def test_the_reseeding_status_is_declared_and_migrated():
    check = next(c for c in models.ProjectionStateORM.__table__.constraints
                 if getattr(c, "name", "") == "ck_proj_status")
    assert "'reseeding'" in str(check.sqltext)
    reseeding = _migration(_PS_RESEEDING)
    assert reseeding.revision == _PS_RESEEDING.stem
    assert reseeding.down_revision == "20261017_1950_gv_ingest_active"


async def _status_check(conn):
    return (await conn.execute(text(
        "SELECT oid, pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'ck_proj_status' "
        f"AND conrelid = CAST('{_PS}' AS regclass)"))).one()


@e2e
async def test_a_store_alembic_never_reached_allows_reseeding(store):
    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.execute(text(f"ALTER TABLE {_PS} DROP CONSTRAINT ck_proj_status"))
            await conn.execute(text(
                f"ALTER TABLE {_PS} ADD CONSTRAINT ck_proj_status "
                "CHECK (status IN ('idle','projecting','rebuilding','evicted'))"))
            await conn.run_sync(models._ensure_schema_upgrades)
            oid, definition = await _status_check(conn)
            assert "'reseeding'" in definition, definition
            await conn.run_sync(models._ensure_schema_upgrades)        # and again: a no-op
            assert (await _status_check(conn))[0] == oid
        finally:
            await trans.rollback()


@e2e
async def test_the_reseeding_migration_round_trips(store):
    """Down, a graph waiting for its reseed reads idle: its watermark is 0, so the poll still
    reseeds it."""
    migration = _migration(_PS_RESEEDING)

    def run(step):
        def apply(sync_conn):
            migration.op = SimpleNamespace(get_bind=lambda: sync_conn,
                                           execute=lambda sql: sync_conn.execute(text(sql)))
            getattr(migration, step)()
        return apply

    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.execute(text(
                f"INSERT INTO {_PS} (graph_id, projected_commit_seq, target_commit_seq, status, "
                "owns_falkor_graph, updated_at) "
                "VALUES ('g_schema_reseeding', 0, 3, 'reseeding', false, '2026-10-17')"))
            await conn.run_sync(run("downgrade"))
            assert "'reseeding'" not in (await _status_check(conn))[1]
            assert (await conn.execute(text(
                f"SELECT status FROM {_PS} WHERE graph_id = 'g_schema_reseeding'"))).scalar() == "idle"
            await conn.run_sync(run("upgrade"))
            assert "'reseeding'" in (await _status_check(conn))[1]
            await conn.run_sync(run("upgrade"))                     # idempotent
        finally:
            await trans.rollback()


# ── merge_requests.approvals: the head each approval was of (20261018_1000_gv_mr_approvals) ──
_MR_APPROVALS = _VERSIONS / "20261018_1000_gv_mr_approvals.py"


async def _mr_columns(conn) -> set:
    return {r[0] for r in (await conn.execute(text(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = :s AND table_name = 'merge_requests'"),
        {"s": models._SCHEMA})).all()}


def test_the_approvals_column_is_declared_and_migrated():
    assert models.MergeRequestORM.__table__.c.approvals.nullable
    migration = _migration(_MR_APPROVALS)
    assert migration.revision == _MR_APPROVALS.stem
    assert migration.down_revision == "20261017_2000_gv_ps_reseeding"


@e2e
async def test_a_store_alembic_never_reached_gets_the_approvals_column(store):
    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.execute(text(f'ALTER TABLE "{models._SCHEMA}".merge_requests DROP COLUMN approvals'))
            await conn.run_sync(models._ensure_schema_upgrades)
            assert "approvals" in await _mr_columns(conn)
            await conn.run_sync(models._ensure_schema_upgrades)        # and again: a no-op
        finally:
            await trans.rollback()


@e2e
async def test_the_approvals_migration_round_trips(store):
    migration = _migration(_MR_APPROVALS)

    def run(step):
        def apply(sync_conn):
            migration.op = SimpleNamespace(get_bind=lambda: sync_conn,
                                           execute=lambda sql: sync_conn.execute(text(sql)))
            getattr(migration, step)()
        return apply

    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.run_sync(run("downgrade"))
            assert "approvals" not in await _mr_columns(conn)
            await conn.run_sync(run("upgrade"))
            assert "approvals" in await _mr_columns(conn)
            await conn.run_sync(run("upgrade"))                     # idempotent
        finally:
            await trans.rollback()


# ── merge_requests.merged_source_seq: the fork's head a merged review took (20261030_1000_gv_mr_merged_seq) ──
_MR_MERGED_SEQ = _VERSIONS / "20261030_1000_gv_mr_merged_seq.py"
_MRS = f'"{models._SCHEMA}"."merge_requests"'
_COMMITS = f'"{models._SCHEMA}"."commits"'


def test_the_merged_source_seq_is_declared_and_migrated():
    assert models.MergeRequestORM.__table__.c.merged_source_seq.nullable
    migration = _migration(_MR_MERGED_SEQ)
    assert migration.revision == _MR_MERGED_SEQ.stem and len(migration.revision) <= 32
    assert migration.down_revision == "20261029_1100_drafts_policy"
    assert "ensure_mr_merged_source_seq" in _MR_MERGED_SEQ.read_text()


async def _seed_fork_reviews(conn) -> None:
    """A fork whose main reached seq 7, and its review merged by a squash into its parent that
    names the fork's commits; a review of the fork merged with no change (no squash); and a
    draft's review merged within the parent."""
    commits = [("g_fk_fork", "c_fk_5", 5, None), ("g_fk_fork", "c_fk_7", 7, None),
               ("g_fk_fork", "c_fk_6", 6, None),
               ("g_fk_parent", "c_fk_sq", 12, '["c_fk_5", "c_fk_6", "c_fk_7"]'),
               ("g_fk_parent", "c_fk_draft", 13, '["c_fk_x"]')]
    for gid, cid, seq, names in commits:
        await conn.execute(text(
            f"INSERT INTO {_COMMITS} (graph_id, id, branch_id, commit_seq, kind, created_at, "
            "source_commit_ids) VALUES (:g, :c, :b, :seq, 'squash_publish', '2026-10-30', "
            "CAST(:names AS JSONB))"), {"g": gid, "c": cid, "b": f"br_{gid}", "seq": seq,
                                        "names": names})
    for mid, gid, status, result in (("mr_fk_merged", "g_fk_fork", "merged", "c_fk_sq"),
                                     ("mr_fk_noop", "g_fk_fork", "merged", None),
                                     ("mr_fk_draft", "g_fk_parent", "merged", "c_fk_draft")):
        await conn.execute(text(
            f"INSERT INTO {_MRS} (id, graph_id, source_branch_id, target_graph_id, target_branch, "
            "status, resulting_commit_id, created_at, updated_at) VALUES (:id, :g, :b, "
            "'g_fk_parent', 'main', :status, :result, '2026-10-30', '2026-10-30')"),
            {"id": mid, "g": gid, "b": f"br_{mid}", "status": status, "result": result})


@e2e
async def test_a_store_alembic_never_reached_gets_the_merged_source_seq(store):
    """A fork's review merged before the column existed gets the latest of the fork's commits its
    squash names; one merged with no change, and a draft's review, get none."""
    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.execute(text(f"ALTER TABLE {_MRS} DROP COLUMN merged_source_seq"))
            await _seed_fork_reviews(conn)
            await conn.run_sync(models._ensure_schema_upgrades)
            took = dict((await conn.execute(text(
                f"SELECT id, merged_source_seq FROM {_MRS} WHERE id LIKE 'mr_fk_%'"))).all())
            assert took == {"mr_fk_merged": 7, "mr_fk_noop": None, "mr_fk_draft": None}, took
            await conn.run_sync(models._ensure_schema_upgrades)        # and again: a no-op
        finally:
            await trans.rollback()


@e2e
async def test_the_merged_source_seq_migration_round_trips(store):
    migration = _migration(_MR_MERGED_SEQ)

    def run(step):
        def apply(sync_conn):
            migration.op = SimpleNamespace(get_bind=lambda: sync_conn,
                                           execute=lambda sql: sync_conn.execute(text(sql)))
            getattr(migration, step)()
        return apply

    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await _seed_fork_reviews(conn)
            await conn.run_sync(run("downgrade"))
            assert "merged_source_seq" not in await _mr_columns(conn)
            await conn.run_sync(run("upgrade"))
            assert "merged_source_seq" in await _mr_columns(conn)
            assert (await conn.execute(text(
                f"SELECT merged_source_seq FROM {_MRS} WHERE id = 'mr_fk_merged'"))).scalar() == 7
            await conn.run_sync(run("upgrade"))                     # idempotent
        finally:
            await trans.rollback()


# ── fork_bases: the parent seq a fork reads from each fork seq on (20261030_1100_gv_fork_bases) ──
_FORK_BASES = _VERSIONS / "20261030_1100_gv_fork_bases.py"
_BASES = f'"{models._SCHEMA}"."fork_bases"'
_FORKS = f'"{models._SCHEMA}"."graphs"'


def test_the_fork_bases_are_declared_and_migrated():
    """A store ``create_all`` builds must equal the migrated one; a fork's rows go with it."""
    table = models.ForkBaseORM.__table__
    assert [c.name for c in table.primary_key.columns] == ["fork_graph_id", "fork_seq"]
    (fk,) = table.c.fork_graph_id.foreign_keys
    assert fk.target_fullname == f"{models._SCHEMA}.graphs.id" and fk.ondelete == "CASCADE"
    assert not table.c.parent_seq.nullable and table.c.created_by.nullable
    assert table.c.created_at.type.timezone and str(table.c.created_at.server_default.arg) == "now()"
    migration = _migration(_FORK_BASES)
    assert migration.revision == _FORK_BASES.stem and len(migration.revision) <= 32
    assert migration.down_revision == "20261030_1000_gv_mr_merged_seq"
    assert "ensure_fork_bases" in _FORK_BASES.read_text()


async def _seed_forks(conn) -> None:
    """A graph, a fork of it at seq 7, one at 3, and one forked with no fork point."""
    for gid, parent, base in (("g_fb_parent", None, None), ("g_fb_fork", "g_fb_parent", 7),
                              ("g_fb_other", "g_fb_parent", 3), ("g_fb_legacy", "g_fb_parent", None)):
        await conn.execute(text(
            f"INSERT INTO {_FORKS} (id, data_source_id, workspace_id, kind, ontology_enforcement, "
            "audit_tier, main_head_commit_seq, fork_parent_graph_id, fork_base_commit_seq, "
            "created_at, updated_at, created_by) VALUES (:id, :id, 'ws_schema', 'manual', "
            "'permissive', 'commit_only', 0, :parent, :base, '2026-10-30', '2026-10-30', 'bob')"),
            {"id": gid, "parent": parent, "base": base})


async def _bases(conn) -> list:
    return [tuple(r) for r in (await conn.execute(text(
        f"SELECT fork_graph_id, fork_seq, parent_seq, created_by FROM {_BASES} "
        "WHERE fork_graph_id LIKE 'g_fb_%' ORDER BY 1, 2"))).all()]


@e2e
async def test_a_store_alembic_never_reached_gets_the_fork_bases(store):
    """Each fork with a fork point gets its first row there; a fork with none gets none, and one
    that has its rows keeps them as they are."""
    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.execute(text(f"DROP TABLE {_BASES}"))
            await _seed_forks(conn)
            await conn.run_sync(models._ensure_schema_upgrades)
            assert await _bases(conn) == [("g_fb_fork", 7, 7, "bob"), ("g_fb_other", 3, 3, "bob")]
            await conn.execute(text(f"DELETE FROM {_BASES} WHERE fork_graph_id = 'g_fb_fork'"))
            await conn.execute(text(f"INSERT INTO {_BASES} (fork_graph_id, fork_seq, parent_seq) "
                                    "VALUES ('g_fb_fork', 9, 12)"))
            await conn.run_sync(models._ensure_schema_upgrades)        # and again: a no-op
            assert await _bases(conn) == [("g_fb_fork", 9, 12, None), ("g_fb_other", 3, 3, "bob")]
        finally:
            await trans.rollback()


@e2e
async def test_the_fork_bases_migration_round_trips(store):
    """Down drops the table; up builds and fills it again, once; a purged fork's rows go with it."""
    migration = _migration(_FORK_BASES)

    def run(step):
        def apply(sync_conn):
            migration.op = SimpleNamespace(get_bind=lambda: sync_conn,
                                           execute=lambda sql: sync_conn.execute(text(sql)))
            getattr(migration, step)()
        return apply

    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await _seed_forks(conn)
            await conn.run_sync(run("downgrade"))
            assert (await conn.execute(text("SELECT to_regclass(:t)"), {"t": _BASES})).scalar() is None
            await conn.run_sync(run("upgrade"))
            assert await _bases(conn) == [("g_fb_fork", 7, 7, "bob"), ("g_fb_other", 3, 3, "bob")]
            await conn.run_sync(run("upgrade"))                     # idempotent
            assert len(await _bases(conn)) == 2
            await conn.execute(text(f"DELETE FROM {_FORKS} WHERE id = 'g_fb_fork'"))
            assert await _bases(conn) == [("g_fb_other", 3, 3, "bob")]
        finally:
            await trans.rollback()


# ── sync_parent, merging and the fork jobs: Update from parent and a fork's merge (20261101_1000_gv_fork_sync) ──
_FORK_SYNC = _VERSIONS / "20261101_1000_gv_fork_sync.py"
_SAVE_JOBS = _VERSIONS / "20261117_1400_gv_save_jobs.py"
_PROPERTY_JOBS = _VERSIONS / "20261121_1000_gv_property_jobs.py"


def _check_of(model, name: str) -> str:
    return str(next(c for c in model.__table__.constraints if getattr(c, "name", "") == name).sqltext)


def test_the_fork_sync_values_are_declared_and_migrated():
    """Update from parent's commit kind, a fork's review being merged by a job, and the two jobs:
    a store ``create_all`` builds allows them, and so does a migrated one."""
    assert "'sync_parent'" in _check_of(models.CommitORM, "ck_commits_kind")
    assert "'merging'" in _check_of(models.MergeRequestORM, "ck_mr_status")
    assert {"fork_update", "fork_merge"} <= set(JOB_TYPES)
    migration = _migration(_FORK_SYNC)
    assert migration.revision == _FORK_SYNC.stem and len(migration.revision) <= 32
    assert migration.down_revision == "20261102_1000_feature_impact_on"
    assert "ensure_fork_sync_checks" in _FORK_SYNC.read_text()


async def _definition(conn, table: str, name: str):
    return (await conn.execute(text(
        "SELECT oid, pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = :name "
        "AND conrelid = CAST(:t AS regclass)"), {"name": name, "t": table})).one()


async def _before_fork_sync(conn) -> None:
    """The checks as the revision before this one left them (not checked against the rows: the
    store may hold this code's already)."""
    await conn.execute(text(f"ALTER TABLE {_COMMITS} DROP CONSTRAINT ck_commits_kind"))
    await conn.execute(text(
        f"ALTER TABLE {_COMMITS} ADD CONSTRAINT ck_commits_kind CHECK (kind IN ('genesis','edit',"
        "'checkpoint','squash_publish','import','sync','revert','restore','pull')) NOT VALID"))
    await conn.execute(text(f"ALTER TABLE {_MRS} DROP CONSTRAINT ck_mr_status"))
    await conn.execute(text(
        f"ALTER TABLE {_MRS} ADD CONSTRAINT ck_mr_status "
        "CHECK (status IN ('open','conflicts','mergeable','approved','merged','closed')) NOT VALID"))
    await conn.execute(text(f"DELETE FROM {_JOBS} WHERE job_type IN ('fork_update', 'fork_merge')"))
    await _set_check(conn, _PUBLISH_ERA + ",'purge','package_inspect'")


async def _allows_fork_sync(conn) -> list:
    oids = []
    for table, name, value in ((_COMMITS, "ck_commits_kind", "'sync_parent'"),
                               (_MRS, "ck_mr_status", "'merging'"),
                               (_JOBS, "ck_jobs_type", "'fork_update'"),
                               (_JOBS, "ck_jobs_type", "'fork_merge'")):
        oid, definition = await _definition(conn, table, name)
        assert value in definition, definition
        oids.append(oid)
    return oids


@e2e
async def test_a_store_alembic_never_reached_allows_the_fork_sync_values(store):
    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await _before_fork_sync(conn)
            await conn.run_sync(models._ensure_schema_upgrades)
            oids = await _allows_fork_sync(conn)
            await conn.run_sync(models._ensure_schema_upgrades)        # and again: a no-op
            assert await _allows_fork_sync(conn) == oids
        finally:
            await trans.rollback()


@e2e
async def test_a_value_a_check_allows_is_kept_when_it_is_widened(store):
    """Widen-only: a value the check allows that this code does not write (a later release's) stays."""
    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.execute(text(f"ALTER TABLE {_MRS} DROP CONSTRAINT ck_mr_status"))
            await conn.execute(text(
                f"ALTER TABLE {_MRS} ADD CONSTRAINT ck_mr_status CHECK (status IN ('open',"
                "'conflicts','mergeable','approved','merged','closed','queued_elsewhere'))"))
            await conn.run_sync(models.ensure_fork_sync_checks)
            _oid, definition = await _definition(conn, _MRS, "ck_mr_status")
            assert "'merging'" in definition and "'queued_elsewhere'" in definition
        finally:
            await trans.rollback()


@e2e
async def test_the_fork_sync_migration_widens_up_and_never_narrows_down(store):
    migration = _migration(_FORK_SYNC)

    def run(step):
        def apply(sync_conn):
            migration.op = SimpleNamespace(get_bind=lambda: sync_conn,
                                           execute=lambda sql: sync_conn.execute(text(sql)))
            getattr(migration, step)()
        return apply

    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await _before_fork_sync(conn)
            await conn.run_sync(run("upgrade"))
            oids = await _allows_fork_sync(conn)
            await conn.run_sync(run("upgrade"))                     # idempotent
            assert await _allows_fork_sync(conn) == oids
            await conn.run_sync(run("downgrade"))                   # widen-only: nothing narrows
            await _allows_fork_sync(conn)
        finally:
            await trans.rollback()


# ── projection_state.retired_keys: a moved graph's old keys (20261018_1100_gv_ps_retired) ──
_PS_RETIRED = _VERSIONS / "20261018_1100_gv_ps_retired.py"


def test_the_retired_keys_column_is_declared_and_migrated():
    assert models.ProjectionStateORM.__table__.c.retired_keys.nullable
    migration = _migration(_PS_RETIRED)
    assert migration.revision == _PS_RETIRED.stem
    assert migration.down_revision == "20261018_1000_gv_mr_approvals"


@e2e
async def test_a_store_alembic_never_reached_gets_the_retired_keys_column(store):
    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.execute(text(f"ALTER TABLE {_PS} DROP COLUMN retired_keys"))
            await conn.run_sync(models._ensure_schema_upgrades)
            assert "retired_keys" in await _ps_columns(conn)
            await conn.run_sync(models._ensure_schema_upgrades)        # and again: a no-op
        finally:
            await trans.rollback()


@e2e
async def test_the_retired_keys_migration_round_trips(store):
    migration = _migration(_PS_RETIRED)

    def run(step):
        def apply(sync_conn):
            migration.op = SimpleNamespace(get_bind=lambda: sync_conn,
                                           execute=lambda sql: sync_conn.execute(text(sql)))
            getattr(migration, step)()
        return apply

    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.run_sync(run("downgrade"))
            assert "retired_keys" not in await _ps_columns(conn)
            await conn.run_sync(run("upgrade"))
            assert "retired_keys" in await _ps_columns(conn)
            await conn.run_sync(run("upgrade"))                     # idempotent
        finally:
            await trans.rollback()


# ── graphs.lifecycle_*: a graph's freeze and its revision (20261018_1200_gv_lifecycle) ──
_GV_LIFECYCLE = _VERSIONS / "20261018_1200_gv_lifecycle.py"
_GRAPHS = f'"{models._SCHEMA}"."graphs"'
_LIFECYCLE_COLUMNS = {"lifecycle_state", "lifecycle_rev", "lifecycle_changed_at"}


def test_the_lifecycle_columns_are_declared_and_migrated():
    """A store ``create_all`` builds must equal the migrated one: the NOT NULL columns carry their
    default on the server too, and only live and frozen are ever stored."""
    table = models.GraphORM.__table__
    assert not table.c.lifecycle_state.nullable
    assert str(table.c.lifecycle_state.server_default.arg) == "'live'"
    assert not table.c.lifecycle_rev.nullable and str(table.c.lifecycle_rev.server_default.arg) == "0"
    assert table.c.lifecycle_changed_at.nullable
    check = next(c for c in table.constraints if getattr(c, "name", "") == "ck_graphs_lifecycle_state")
    assert str(check.sqltext) == "lifecycle_state IN ('live','frozen')"
    migration = _migration(_GV_LIFECYCLE)
    assert migration.revision == _GV_LIFECYCLE.stem and len(migration.revision) <= 32
    assert migration.down_revision == "20261018_1100_gv_ps_retired"
    assert "ensure_graph_lifecycle_columns" in _GV_LIFECYCLE.read_text()


async def _graphs_columns(conn) -> set:
    return {r[0] for r in (await conn.execute(text(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = :s AND table_name = 'graphs'"),
        {"s": models._SCHEMA})).all()}


async def _insert_graph(conn, graph_id: str, state: str = None) -> None:
    columns, values = "", ""
    if state is not None:
        columns, values = ", lifecycle_state", f", '{state}'"
    await conn.execute(text(
        f"INSERT INTO {_GRAPHS} (id, data_source_id, workspace_id, kind, ontology_enforcement, "
        f"audit_tier, main_head_commit_seq, created_at, updated_at{columns}) "
        f"VALUES (:id, :id, 'ws_schema', 'manual', 'permissive', 'commit_only', 0, "
        f"'2026-10-18', '2026-10-18'{values})"), {"id": graph_id})


@e2e
async def test_a_store_alembic_never_reached_gets_the_lifecycle_columns(store):
    """An existing graph reads live at rev 0, and a trashed state is never stored: trash is
    ``deleted_at``."""
    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await _insert_graph(conn, "g_schema_lifecycle")
            for column in sorted(_LIFECYCLE_COLUMNS):
                await conn.execute(text(f"ALTER TABLE {_GRAPHS} DROP COLUMN {column}"))
            await conn.run_sync(models._ensure_schema_upgrades)
            assert _LIFECYCLE_COLUMNS <= await _graphs_columns(conn)
            assert (await conn.execute(text(
                f"SELECT lifecycle_state, lifecycle_rev, lifecycle_changed_at FROM {_GRAPHS} "
                "WHERE id = 'g_schema_lifecycle'"))).one() == ("live", 0, None)
            with pytest.raises(DBAPIError, match="ck_graphs_lifecycle_state"):
                async with conn.begin_nested():
                    await _insert_graph(conn, "g_schema_trashed", "trashed")
            await conn.run_sync(models._ensure_schema_upgrades)        # and again: a no-op
        finally:
            await trans.rollback()


@e2e
async def test_the_lifecycle_migration_round_trips(store, caplog):
    """Down drops the columns, and with them every freeze, saying how many graphs it resumed; the
    graphs stay."""
    migration = _migration(_GV_LIFECYCLE)

    def run(step):
        def apply(sync_conn):
            migration.op = SimpleNamespace(get_bind=lambda: sync_conn,
                                           execute=lambda sql: sync_conn.execute(text(sql)))
            getattr(migration, step)()
        return apply

    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await _insert_graph(conn, "g_schema_frozen", "frozen")
            frozen = (await conn.execute(text(
                f"SELECT count(*) FROM {_GRAPHS} WHERE lifecycle_state = 'frozen'"))).scalar()
            caplog.set_level("WARNING", logger="alembic.runtime.migration")
            await conn.run_sync(run("downgrade"))
            assert f"{frozen} graph(s) had editing paused" in caplog.text
            assert not _LIFECYCLE_COLUMNS & await _graphs_columns(conn)
            assert (await conn.execute(text(
                f"SELECT count(*) FROM {_GRAPHS} WHERE id = 'g_schema_frozen'"))).scalar() == 1
            await conn.run_sync(run("upgrade"))
            assert _LIFECYCLE_COLUMNS <= await _graphs_columns(conn)
            await conn.run_sync(run("upgrade"))                     # idempotent
        finally:
            await trans.rollback()


@e2e
async def test_the_lifecycle_step_never_stalls_graph_reads_for_long(store):
    """While the step waits for ``graphs``, every read of a graph queues behind its request. Each
    try waits half a second, so a read waits about that long rather than the step's whole bound,
    and the step tries again until the long holder lets go."""
    async with store.begin() as conn:
        await conn.execute(text(f"ALTER TABLE {_GRAPHS} DROP COLUMN lifecycle_rev"))
    async with store.connect() as holder, store.connect() as conn, store.connect() as reader:
        held = await holder.begin()
        await holder.execute(text(f"LOCK TABLE {_GRAPHS} IN ACCESS SHARE MODE"))

        async def upgrade():
            async with conn.begin():
                await conn.execute(text("SET LOCAL statement_timeout = '20s'"))
                await conn.run_sync(models._ensure_schema_upgrades)
                assert _LIFECYCLE_COLUMNS <= await _graphs_columns(conn)

        async def read():
            await asyncio.sleep(1)
            started = time.monotonic()
            async with reader.begin():
                await reader.execute(text("SET LOCAL statement_timeout = '20s'"))
                await reader.execute(text(f"SELECT count(*) FROM {_GRAPHS}"))
            return time.monotonic() - started

        async def release():
            await asyncio.sleep(2.5)
            await held.rollback()

        _, waited, _ = await asyncio.gather(upgrade(), read(), release())
    assert waited < 1, f"a graph read waited {waited:.1f}s behind the schema step"


# ── projection_state.physical_types and external_drift: a customer graph's own spelling of its
#    types, and what was written to it outside history (20261028_1000_gv_ps_unowned) ──
_PS_UNOWNED = _VERSIONS / "20261028_1000_gv_ps_unowned.py"
_UNOWNED_COLUMNS = {"physical_types", "external_drift"}


def test_the_customer_key_columns_are_declared_and_migrated():
    table = models.ProjectionStateORM.__table__
    assert table.c.physical_types.nullable and table.c.external_drift.nullable
    migration = _migration(_PS_UNOWNED)
    assert migration.revision == _PS_UNOWNED.stem and len(migration.revision) <= 32
    assert migration.down_revision == "20261018_1200_gv_lifecycle"
    assert "ensure_ps_customer_key_columns" in _PS_UNOWNED.read_text()


@e2e
async def test_a_store_alembic_never_reached_gets_the_customer_key_columns(store):
    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            for column in sorted(_UNOWNED_COLUMNS):
                await conn.execute(text(f"ALTER TABLE {_PS} DROP COLUMN {column}"))
            await conn.run_sync(models._ensure_schema_upgrades)
            assert _UNOWNED_COLUMNS <= await _ps_columns(conn)
            await conn.run_sync(models._ensure_schema_upgrades)        # and again: a no-op
        finally:
            await trans.rollback()


@e2e
async def test_the_customer_key_migration_round_trips(store, caplog):
    """Down drops both columns, saying how many customer graphs go back to the declared spelling
    and how many lose their flag of outside changes."""
    migration = _migration(_PS_UNOWNED)

    def run(step):
        def apply(sync_conn):
            migration.op = SimpleNamespace(get_bind=lambda: sync_conn,
                                           execute=lambda sql: sync_conn.execute(text(sql)))
            getattr(migration, step)()
        return apply

    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.execute(text(
                f"INSERT INTO {_PS} (graph_id, projected_commit_seq, target_commit_seq, status, "
                "owns_falkor_graph, updated_at, physical_types, external_drift) VALUES "
                "('g_schema_unowned', 0, 0, 'idle', false, '2026-10-28', "
                "CAST(:types AS JSONB), CAST(:drift AS JSONB))"),
                {"types": '{"nodes": {"Table": "table"}, "edges": {}}',
                 "drift": '{"at": "2026-10-28", "nodes": 1, "edges": 0, "via": "verify"}'})
            spelled, drifted = (await conn.execute(text(
                f"SELECT count(physical_types), count(external_drift) FROM {_PS}"))).one()
            caplog.set_level("WARNING", logger="alembic.runtime.migration")
            await conn.run_sync(run("downgrade"))
            assert f"{spelled} graph(s) had their own spelling of types recorded" in caplog.text
            assert f"{drifted} graph(s) were flagged with changes made outside history" in caplog.text
            assert not _UNOWNED_COLUMNS & await _ps_columns(conn)
            await conn.run_sync(run("upgrade"))
            assert _UNOWNED_COLUMNS <= await _ps_columns(conn)
            await conn.run_sync(run("upgrade"))                     # idempotent
        finally:
            await trans.rollback()


# ── projection_state.property_names: how many property names a graph uses
#    (20261203_1000_gv_ps_prop_names) ──
_PS_PROP_NAMES = _VERSIONS / "20261203_1000_gv_ps_prop_names.py"


def test_the_property_names_column_is_declared_and_migrated():
    assert models.ProjectionStateORM.__table__.c.property_names.nullable
    migration = _migration(_PS_PROP_NAMES)
    assert migration.revision == _PS_PROP_NAMES.stem and len(migration.revision) <= 32
    assert migration.down_revision == "20261202_1000_bootstrap_review"
    assert "ensure_ps_property_names_column" in _PS_PROP_NAMES.read_text()


@e2e
async def test_a_store_alembic_never_reached_gets_the_property_names_column(store):
    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.execute(text(f"ALTER TABLE {_PS} DROP COLUMN property_names"))
            await conn.run_sync(models._ensure_schema_upgrades)
            assert "property_names" in await _ps_columns(conn)
            await conn.run_sync(models._ensure_schema_upgrades)        # and again: a no-op
        finally:
            await trans.rollback()


@e2e
async def test_the_property_names_migration_round_trips(store):
    migration = _migration(_PS_PROP_NAMES)

    def run(step):
        def apply(sync_conn):
            migration.op = SimpleNamespace(get_bind=lambda: sync_conn,
                                           execute=lambda sql: sync_conn.execute(text(sql)))
            getattr(migration, step)()
        return apply

    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.run_sync(run("downgrade"))
            assert "property_names" not in await _ps_columns(conn)
            await conn.run_sync(run("upgrade"))
            assert "property_names" in await _ps_columns(conn)
            await conn.run_sync(run("upgrade"))                     # idempotent
        finally:
            await trans.rollback()


# ── branches.visibility: a draft is public or private (20261029_1000_gv_branch_vis) ──
_BRANCH_VIS = _VERSIONS / "20261029_1000_gv_branch_vis.py"
_BRANCHES = f'"{models._SCHEMA}"."branches"'
_MEMBERS = f'"{models._SCHEMA}"."branch_members"'


def test_the_draft_visibility_is_declared_and_migrated():
    """A store ``create_all`` builds must equal the migrated one: the column carries its default on
    the server too, only public and private are ever stored, and the listing and the lookup of a
    person's drafts each have their index."""
    table = models.BranchORM.__table__
    assert not table.c.visibility.nullable
    assert str(table.c.visibility.server_default.arg) == "'private'"
    check = next(c for c in table.constraints if getattr(c, "name", "") == "ck_branches_visibility")
    assert str(check.sqltext) == "visibility IN ('public','private')"
    assert [c.name for c in next(i for i in table.indexes if i.name == "ix_branches_graph_vis").columns] \
        == ["graph_id", "visibility", "status"]
    members = models.BranchMemberORM.__table__
    assert [c.name for c in next(i for i in members.indexes if i.name == "ix_bm_subject").columns] \
        == ["subject_type", "subject_id"]
    migration = _migration(_BRANCH_VIS)
    assert migration.revision == _BRANCH_VIS.stem and len(migration.revision) <= 32
    assert migration.down_revision == "20261028_1000_gv_ps_unowned"
    assert "ensure_branch_visibility" in _BRANCH_VIS.read_text()


async def _branch_columns(conn) -> set:
    return {r[0] for r in (await conn.execute(text(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = :s AND table_name = 'branches'"),
        {"s": models._SCHEMA})).all()}


async def _index_names(conn, table: str) -> set:
    return {r[0] for r in (await conn.execute(text(
        "SELECT indexname FROM pg_indexes WHERE schemaname = :s AND tablename = :t"),
        {"s": models._SCHEMA, "t": table})).all()}


async def _seed_drafts(conn) -> None:
    """A graph with its main, a private draft that still holds a member row (it granted nothing),
    a draft marked shared with no members left, and a shared draft with a member."""
    await _insert_graph(conn, "g_schema_vis")
    for bid, kind, shared in (("br_vis_main", "main", False), ("br_vis_private", "draft", False),
                              ("br_vis_empty", "draft", True), ("br_vis_shared", "draft", True)):
        await conn.execute(text(
            f"INSERT INTO {_BRANCHES} (id, graph_id, kind, owner, is_shared, status, created_at, "
            "updated_at) VALUES (:id, 'g_schema_vis', :kind, 'ana', :shared, 'open', '2026-10-29', "
            "'2026-10-29')"), {"id": bid, "kind": kind, "shared": shared})
    for mid, bid in (("bm_vis_left", "br_vis_private"), ("bm_vis_kept", "br_vis_shared")):
        await conn.execute(text(
            f"INSERT INTO {_MEMBERS} (id, branch_id, subject_type, subject_id, role, created_at) "
            "VALUES (:id, :bid, 'user', 'bo', 'editor', '2026-10-29')"), {"id": mid, "bid": bid})


async def _drafts(conn) -> dict:
    return {r[0]: (r[1], r[2]) for r in (await conn.execute(text(
        f"SELECT id, visibility, is_shared FROM {_BRANCHES} WHERE graph_id = 'g_schema_vis'"))).all()}


async def _member_ids(conn) -> set:
    return {r[0] for r in (await conn.execute(text(
        f"SELECT id FROM {_MEMBERS} WHERE id LIKE 'bm_vis_%'"))).all()}


@e2e
async def test_a_store_alembic_never_reached_gets_the_draft_visibility(store):
    """Every existing draft reads private and ``main`` public. A member row left on a draft that
    isn't shared is deleted, since it granted nothing and would grant access from now on; a draft
    marked shared with no members left is unmarked, so ``is_shared`` means "has members"."""
    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.execute(text(f'DROP INDEX IF EXISTS "{models._SCHEMA}"."ix_bm_subject"'))
            await conn.execute(text(f'DROP INDEX IF EXISTS "{models._SCHEMA}"."ix_branches_graph_vis"'))
            await conn.execute(text(f"ALTER TABLE {_BRANCHES} DROP COLUMN visibility"))
            await _seed_drafts(conn)
            await conn.run_sync(models._ensure_schema_upgrades)
            assert "visibility" in await _branch_columns(conn)
            assert await _drafts(conn) == {
                "br_vis_main": ("public", False), "br_vis_private": ("private", False),
                "br_vis_empty": ("private", False), "br_vis_shared": ("private", True)}
            assert await _member_ids(conn) == {"bm_vis_kept"}
            assert "ix_branches_graph_vis" in await _index_names(conn, "branches")
            assert "ix_bm_subject" in await _index_names(conn, "branch_members")
            with pytest.raises(DBAPIError, match="ck_branches_visibility"):
                async with conn.begin_nested():
                    await conn.execute(text(
                        f"UPDATE {_BRANCHES} SET visibility = 'team' WHERE id = 'br_vis_private'"))
            await conn.run_sync(models._ensure_schema_upgrades)        # and again: a no-op
            assert await _member_ids(conn) == {"bm_vis_kept"}
        finally:
            await trans.rollback()


@e2e
async def test_the_draft_visibility_migration_round_trips(store, caplog):
    """Down drops the column, its check and both indexes, saying how many public drafts go back
    to their owner alone; the drafts stay."""
    migration = _migration(_BRANCH_VIS)

    def run(step):
        def apply(sync_conn):
            migration.op = SimpleNamespace(get_bind=lambda: sync_conn,
                                           execute=lambda sql: sync_conn.execute(text(sql)))
            getattr(migration, step)()
        return apply

    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await _seed_drafts(conn)
            await conn.execute(text(
                f"UPDATE {_BRANCHES} SET visibility = 'public' WHERE id = 'br_vis_shared'"))
            public = (await conn.execute(text(
                f"SELECT count(*) FROM {_BRANCHES} WHERE visibility = 'public' AND kind <> 'main'"
            ))).scalar()
            caplog.set_level("WARNING", logger="alembic.runtime.migration")
            await conn.run_sync(run("downgrade"))
            assert f"{public} draft(s) were public" in caplog.text
            assert "visibility" not in await _branch_columns(conn)
            assert "ix_branches_graph_vis" not in await _index_names(conn, "branches")
            assert "ix_bm_subject" not in await _index_names(conn, "branch_members")
            assert (await conn.execute(text(
                f"SELECT count(*) FROM {_BRANCHES} WHERE graph_id = 'g_schema_vis'"))).scalar() == 4
            await conn.run_sync(run("upgrade"))
            assert "visibility" in await _branch_columns(conn)
            await conn.run_sync(run("upgrade"))                     # idempotent
        finally:
            await trans.rollback()


@e2e
async def test_the_draft_visibility_step_never_stalls_draft_reads_for_long(store):
    """Every draft request reads ``branches``, and queues behind the step's lock request while it
    waits. Each try waits half a second, so a read waits about that long rather than the step's
    whole bound, and the step tries again until the long holder lets go."""
    async with store.begin() as conn:
        await conn.execute(text(f"ALTER TABLE {_BRANCHES} DROP COLUMN visibility"))
    async with store.connect() as holder, store.connect() as conn, store.connect() as reader:
        held = await holder.begin()
        await holder.execute(text(f"LOCK TABLE {_BRANCHES} IN ACCESS SHARE MODE"))

        async def upgrade():
            async with conn.begin():
                await conn.execute(text("SET LOCAL statement_timeout = '20s'"))
                await conn.run_sync(models._ensure_schema_upgrades)
                assert "visibility" in await _branch_columns(conn)

        async def read():
            await asyncio.sleep(1)
            started = time.monotonic()
            async with reader.begin():
                await reader.execute(text("SET LOCAL statement_timeout = '20s'"))
                await reader.execute(text(f"SELECT count(*) FROM {_BRANCHES}"))
            return time.monotonic() - started

        async def release():
            await asyncio.sleep(2.5)
            await held.rollback()

        _, waited, _ = await asyncio.gather(upgrade(), read(), release())
    assert waited < 1, f"a draft read waited {waited:.1f}s behind the schema step"


# ── projection_state residency: a graph's class, its last read, why it was evicted and its size;
#    the rehydrating and waiting_capacity statuses (20261030_1300_gv_ps_residency) ──
_PS_RESIDENCY = _VERSIONS / "20261030_1300_gv_ps_residency.py"
_RESIDENCY_COLUMNS = {"residency", "last_read_at", "evicted_reason", "size_bytes", "size_measured_at",
                      "rehydrating_since"}
_STATUSES_BEFORE = "'idle','projecting','rebuilding','evicted','reseeding'"


def _check_sql(name: str) -> str:
    check = next(c for c in models.ProjectionStateORM.__table__.constraints
                 if getattr(c, "name", "") == name)
    return str(check.sqltext)


def test_the_residency_columns_are_declared_and_migrated():
    """A store ``create_all`` builds must equal the migrated one: every graph has a class,
    Standard unless set; the rest is unknown until measured, read or evicted."""
    table = models.ProjectionStateORM.__table__
    assert not table.c.residency.nullable
    assert str(table.c.residency.server_default.arg) == "'standard'"
    for name in ("last_read_at", "evicted_reason", "size_bytes", "size_measured_at",
                 "rehydrating_since"):
        assert table.c[name].nullable, name
    assert table.c.last_read_at.type.timezone and table.c.size_measured_at.type.timezone
    assert table.c.rehydrating_since.type.timezone
    assert "residency IN ('always','standard','coldline')" in _check_sql("ck_ps_residency")
    assert ("evicted_reason IN ('idle_standard','idle_coldline','pressure','lost','admin',"
            "'load_stalled')" in _check_sql("ck_ps_evicted_reason"))
    assert {"'rehydrating'", "'waiting_capacity'", "'reseeding'"} <= {
        s.strip() for s in _check_sql("ck_proj_status").split("(")[1].rstrip(")").split(",")}
    migration = _migration(_PS_RESIDENCY)
    assert migration.revision == _PS_RESIDENCY.stem and len(migration.revision) <= 32
    assert migration.down_revision == "20261030_1200_ds_fork_of"
    assert "ensure_ps_residency" in _PS_RESIDENCY.read_text()


async def _checks(conn) -> dict:
    return dict((await conn.execute(text(
        "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint "
        "WHERE conrelid = CAST(:ps AS regclass) AND contype = 'c'"), {"ps": _PS})).all())


@e2e
async def test_a_store_alembic_never_reached_gets_the_residency_columns(store):
    """The columns, their checks and the two statuses arrive on start; a second start finds
    nothing to do and rebuilds no check."""
    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            for column in sorted(_RESIDENCY_COLUMNS):
                await conn.execute(text(f"ALTER TABLE {_PS} DROP COLUMN {column}"))
            await conn.execute(text(f"ALTER TABLE {_PS} DROP CONSTRAINT ck_proj_status"))
            await conn.execute(text(f"ALTER TABLE {_PS} ADD CONSTRAINT ck_proj_status "
                                    f"CHECK (status IN ({_STATUSES_BEFORE}))"))
            await conn.run_sync(models._ensure_schema_upgrades)
            assert _RESIDENCY_COLUMNS <= await _ps_columns(conn)
            checks = await _checks(conn)
            assert "'waiting_capacity'" in checks["ck_proj_status"]
            assert "'coldline'" in checks["ck_ps_residency"]
            assert "'pressure'" in checks["ck_ps_evicted_reason"]
            assert "'load_stalled'" in checks["ck_ps_evicted_reason"]
            oid = (await _status_check(conn))[0]
            await conn.run_sync(models._ensure_schema_upgrades)        # and again: a no-op
            assert (await _status_check(conn))[0] == oid
        finally:
            await trans.rollback()


@e2e
async def test_the_residency_migration_round_trips(store):
    """Down, a graph waiting for its load or being loaded reads evicted at watermark 0, which the
    code before reseeds as it reseeded every evicted graph; up again, every graph is Standard."""
    migration = _migration(_PS_RESIDENCY)

    def run(step):
        def apply(sync_conn):
            migration.op = SimpleNamespace(get_bind=lambda: sync_conn,
                                           execute=lambda sql: sync_conn.execute(text(sql)))
            getattr(migration, step)()
        return apply

    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            for gid, status, seq in (("g_res_wait", "waiting_capacity", 0),
                                     ("g_res_load", "rehydrating", 4)):
                await conn.execute(text(
                    f"INSERT INTO {_PS} (graph_id, projected_commit_seq, target_commit_seq, status, "
                    "owns_falkor_graph, updated_at, residency, evicted_reason, epoch) "
                    "VALUES (:g, :seq, 4, :st, true, '2026-10-30', 'coldline', 'pressure', 3)"),
                    {"g": gid, "st": status, "seq": seq})
            await conn.run_sync(run("downgrade"))
            assert not _RESIDENCY_COLUMNS & await _ps_columns(conn)
            assert "'waiting_capacity'" not in (await _status_check(conn))[1]
            rows = (await conn.execute(text(
                f"SELECT graph_id, status, projected_commit_seq, epoch FROM {_PS} "
                "WHERE graph_id LIKE 'g_res_%' ORDER BY 1"))).all()
            assert [tuple(r) for r in rows] == [("g_res_load", "evicted", 0, 4),
                                                ("g_res_wait", "evicted", 0, 4)]
            await conn.run_sync(run("upgrade"))
            assert _RESIDENCY_COLUMNS <= await _ps_columns(conn)
            assert "'waiting_capacity'" in (await _status_check(conn))[1]
            assert (await conn.execute(text(
                f"SELECT DISTINCT residency FROM {_PS} WHERE graph_id LIKE 'g_res_%'"))).scalar() \
                == "standard"
            await conn.run_sync(run("upgrade"))                     # idempotent
        finally:
            await trans.rollback()


# ── projection_quarantine and projection_state.quarantine_next_at (20261112_1000_gv_proj_quarantine) ──
_PS_QUARANTINE = _VERSIONS / "20261112_1000_gv_proj_quarantine.py"


def test_the_quarantine_is_declared_and_migrated():
    assert models.ProjectionStateORM.__table__.c.quarantine_next_at.nullable
    assert {c.name for c in models.ProjectionQuarantineORM.__table__.primary_key} == {
        "graph_id", "statement", "entity_key"}
    migration = _migration(_PS_QUARANTINE)
    assert migration.revision == _PS_QUARANTINE.stem and len(migration.revision) <= 32
    assert migration.down_revision == "20261111_1000_gv_draft_prune"


async def _has_quarantine_table(conn) -> bool:
    return bool((await conn.execute(text(
        "SELECT 1 FROM information_schema.tables "
        "WHERE table_schema = :s AND table_name = 'projection_quarantine'"),
        {"s": models._SCHEMA})).first())


@e2e
async def test_a_store_alembic_never_reached_gets_the_quarantine(store):
    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.execute(text(
                f'ALTER TABLE "{models._SCHEMA}".projection_state DROP COLUMN quarantine_next_at'))
            await conn.run_sync(models._ensure_schema_upgrades)
            assert "quarantine_next_at" in await _ps_columns(conn)
            await conn.run_sync(models._ensure_schema_upgrades)        # and again: a no-op
        finally:
            await trans.rollback()


@e2e
async def test_the_quarantine_migration_round_trips(store):
    migration = _migration(_PS_QUARANTINE)

    def run(step):
        def apply(sync_conn):
            migration.op = SimpleNamespace(get_bind=lambda: sync_conn,
                                           execute=lambda sql: sync_conn.execute(text(sql)))
            getattr(migration, step)()
        return apply

    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.run_sync(run("downgrade"))
            assert "quarantine_next_at" not in await _ps_columns(conn)
            assert not await _has_quarantine_table(conn)
            await conn.run_sync(run("upgrade"))
            assert "quarantine_next_at" in await _ps_columns(conn)
            assert await _has_quarantine_table(conn)
            assert await _table_columns(conn, "projection_quarantine") == _model_columns(
                models.ProjectionQuarantineORM)
            await conn.run_sync(run("upgrade"))                     # idempotent
        finally:
            await trans.rollback()


async def _table_columns(conn, table: str) -> list:
    """``(name, type, nullable)`` per column of a graphver table, in order."""
    return [tuple(r) for r in (await conn.execute(text(
        "SELECT column_name, data_type, is_nullable = 'YES' FROM information_schema.columns "
        "WHERE table_schema = :s AND table_name = :t ORDER BY ordinal_position"),
        {"s": models._SCHEMA, "t": table})).all()]


def _model_columns(orm) -> list:
    """The same, as the model declares them: what a migration's own DDL must match."""
    from sqlalchemy.dialects import postgresql
    return [(c.name, c.type.compile(dialect=postgresql.dialect()).lower(), bool(c.nullable))
            for c in orm.__table__.columns]


# ── rollup_deltas (20261112_1100_gv_rollup_deltas) ──
_ROLLUP_DELTAS = _VERSIONS / "20261112_1100_gv_rollup_deltas.py"


def test_the_rollup_deltas_table_is_declared_and_migrated():
    assert [c.name for c in models.RollupDeltaORM.__table__.primary_key] == [
        "graph_id", "to_seq", "s", "t"]
    migration = _migration(_ROLLUP_DELTAS)
    assert migration.revision == _ROLLUP_DELTAS.stem and len(migration.revision) <= 32
    assert migration.down_revision == "20261112_1000_gv_proj_quarantine"


@e2e
async def test_the_rollup_deltas_migration_round_trips_to_the_models_table(store):
    migration = _migration(_ROLLUP_DELTAS)

    def run(step):
        def apply(sync_conn):
            migration.op = SimpleNamespace(get_bind=lambda: sync_conn)
            getattr(migration, step)()
        return apply

    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.run_sync(run("downgrade"))
            assert await _table_columns(conn, "rollup_deltas") == []
            await conn.run_sync(run("upgrade"))
            assert await _table_columns(conn, "rollup_deltas") == _model_columns(
                models.RollupDeltaORM)
            await conn.run_sync(run("upgrade"))                     # idempotent
        finally:
            await trans.rollback()


# ── projection_state.rollup_state (20261112_1200_gv_ps_rollup_state) ──
_PS_ROLLUP_STATE = _VERSIONS / "20261112_1200_gv_ps_rollup_state.py"


def test_the_rollup_state_is_declared_and_migrated():
    assert models.ProjectionStateORM.__table__.c.rollup_state.nullable
    migration = _migration(_PS_ROLLUP_STATE)
    assert migration.revision == _PS_ROLLUP_STATE.stem and len(migration.revision) <= 32
    assert migration.down_revision == "20261112_1100_gv_rollup_deltas"


@e2e
async def test_a_store_alembic_never_reached_gets_the_rollup_state(store):
    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.execute(text(
                f'ALTER TABLE "{models._SCHEMA}".projection_state DROP COLUMN rollup_state'))
            await conn.run_sync(models._ensure_schema_upgrades)
            assert "rollup_state" in await _ps_columns(conn)
            await conn.run_sync(models._ensure_schema_upgrades)        # and again: a no-op
        finally:
            await trans.rollback()


@e2e
async def test_the_rollup_state_migration_round_trips(store):
    migration = _migration(_PS_ROLLUP_STATE)

    def run(step):
        def apply(sync_conn):
            migration.op = SimpleNamespace(get_bind=lambda: sync_conn,
                                           execute=lambda sql: sync_conn.execute(text(sql)))
            getattr(migration, step)()
        return apply

    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.run_sync(run("downgrade"))
            assert "rollup_state" not in await _ps_columns(conn)
            await conn.run_sync(run("upgrade"))
            assert "rollup_state" in await _ps_columns(conn)
            await conn.run_sync(run("upgrade"))                     # idempotent
        finally:
            await trans.rollback()


# ── import_rows.code (20261112_1300_gv_import_row_code) ──
_IMPORT_ROW_CODE = _VERSIONS / "20261112_1300_gv_import_row_code.py"


def test_the_import_row_code_is_declared_and_migrated():
    assert models.ImportRowORM.__table__.c.code.nullable
    migration = _migration(_IMPORT_ROW_CODE)
    assert migration.revision == _IMPORT_ROW_CODE.stem and len(migration.revision) <= 32
    assert migration.down_revision == "20261112_1200_gv_ps_rollup_state"


async def _import_row_columns(conn) -> set:
    return {r[0] for r in (await conn.execute(text(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = :s AND table_name = 'import_rows'"), {"s": models._SCHEMA})).all()}


@e2e
async def test_a_store_alembic_never_reached_gets_the_import_row_code(store):
    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.execute(text(f'ALTER TABLE "{models._SCHEMA}".import_rows DROP COLUMN code'))
            await conn.run_sync(models._ensure_schema_upgrades)
            assert "code" in await _import_row_columns(conn)
            await conn.run_sync(models._ensure_schema_upgrades)        # and again: a no-op
        finally:
            await trans.rollback()


@e2e
async def test_the_import_row_code_migration_round_trips(store):
    migration = _migration(_IMPORT_ROW_CODE)

    def run(step):
        def apply(sync_conn):
            migration.op = SimpleNamespace(get_bind=lambda: sync_conn,
                                           execute=lambda sql: sync_conn.execute(text(sql)))
            getattr(migration, step)()
        return apply

    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.run_sync(run("downgrade"))
            assert "code" not in await _import_row_columns(conn)
            await conn.run_sync(run("upgrade"))
            assert "code" in await _import_row_columns(conn)
            await conn.run_sync(run("upgrade"))                     # idempotent
        finally:
            await trans.rollback()


# ── jobs.allow_mass_delete (20261112_1400_gv_job_mass_delete) ──
_JOB_MASS_DELETE = _VERSIONS / "20261112_1400_gv_job_mass_delete.py"


def test_a_jobs_mass_delete_allowance_is_declared_and_migrated():
    assert models.JobORM.__table__.c.allow_mass_delete.nullable
    migration = _migration(_JOB_MASS_DELETE)
    assert migration.revision == _JOB_MASS_DELETE.stem and len(migration.revision) <= 32
    assert migration.down_revision == "20261112_1300_gv_import_row_code"


async def _job_columns(conn) -> set:
    return {r[0] for r in (await conn.execute(text(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = :s AND table_name = 'jobs'"), {"s": models._SCHEMA})).all()}


@e2e
async def test_a_store_alembic_never_reached_gets_the_mass_delete_allowance(store):
    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.execute(text(
                f'ALTER TABLE "{models._SCHEMA}".jobs DROP COLUMN allow_mass_delete'))
            await conn.run_sync(models._ensure_schema_upgrades)
            assert "allow_mass_delete" in await _job_columns(conn)
            await conn.run_sync(models._ensure_schema_upgrades)        # and again: a no-op
        finally:
            await trans.rollback()


@e2e
async def test_the_mass_delete_allowance_migration_round_trips(store):
    migration = _migration(_JOB_MASS_DELETE)

    def run(step):
        def apply(sync_conn):
            migration.op = SimpleNamespace(get_bind=lambda: sync_conn,
                                           execute=lambda sql: sync_conn.execute(text(sql)))
            getattr(migration, step)()
        return apply

    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.run_sync(run("downgrade"))
            assert "allow_mass_delete" not in await _job_columns(conn)
            await conn.run_sync(run("upgrade"))
            assert "allow_mass_delete" in await _job_columns(conn)
            await conn.run_sync(run("upgrade"))                     # idempotent
        finally:
            await trans.rollback()


# ── key_index and entity_keys (20261112_1500_gv_entity_keys) ──
_ENTITY_KEYS = _VERSIONS / "20261112_1500_gv_entity_keys.py"


def test_the_matching_property_index_is_declared_and_migrated():
    assert [c.name for c in models.EntityKeyORM.__table__.primary_key] == [
        "graph_id", "key_name", "key_value", "entity_id"]
    assert [c.name for c in models.KeyIndexORM.__table__.primary_key] == ["graph_id", "key_name"]
    migration = _migration(_ENTITY_KEYS)
    assert migration.revision == _ENTITY_KEYS.stem and len(migration.revision) <= 32
    assert migration.down_revision == "20261112_1400_gv_job_mass_delete"


@e2e
async def test_the_matching_property_migration_round_trips_to_the_models_tables(store):
    migration = _migration(_ENTITY_KEYS)

    def run(step):
        def apply(sync_conn):
            migration.op = SimpleNamespace(get_bind=lambda: sync_conn)
            getattr(migration, step)()
        return apply

    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.run_sync(run("downgrade"))
            assert await _table_columns(conn, "entity_keys") == []
            assert await _table_columns(conn, "key_index") == []
            await conn.run_sync(run("upgrade"))
            assert await _table_columns(conn, "entity_keys") == _model_columns(models.EntityKeyORM)
            assert await _table_columns(conn, "key_index") == _model_columns(models.KeyIndexORM)
            await conn.run_sync(run("upgrade"))                     # idempotent
        finally:
            await trans.rollback()


# ── import settings (20261112_1600_import_settings) ──
_IMPORT_SETTINGS = _VERSIONS / "20261112_1600_import_settings.py"
_DS_IMPORT_COLUMNS = ("import_identifier", "import_replace_min_live", "import_replace_delete_fraction",
                      "import_replace_create_fraction", "import_replace_min_match_fraction")


def test_import_settings_are_declared_and_migrated():
    from backend.app.db.models import WorkspaceDataSourceORM
    assert models.JobORM.__table__.c.import_settings.nullable
    assert all(WorkspaceDataSourceORM.__table__.c[name].nullable for name in _DS_IMPORT_COLUMNS)
    migration = _migration(_IMPORT_SETTINGS)
    assert migration.revision == _IMPORT_SETTINGS.stem and len(migration.revision) <= 32
    assert migration.down_revision == "20261112_1500_gv_entity_keys"
    assert [name for name, _kind in migration._COLUMNS] == list(_DS_IMPORT_COLUMNS)


@e2e
async def test_a_store_alembic_never_reached_gets_the_jobs_import_settings(store):
    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.execute(text(f'ALTER TABLE "{models._SCHEMA}".jobs DROP COLUMN import_settings'))
            await conn.run_sync(models._ensure_schema_upgrades)
            assert "import_settings" in await _job_columns(conn)
            await conn.run_sync(models._ensure_schema_upgrades)        # and again: a no-op
        finally:
            await trans.rollback()


async def _ds_columns(conn) -> set:
    return {r[0] for r in (await conn.execute(text(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = current_schema() AND table_name = 'workspace_data_sources'"))).all()}


@e2e
async def test_the_import_settings_migration_round_trips(store):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    migration = _migration(_IMPORT_SETTINGS)

    def run(step):
        def apply(sync_conn):
            with Operations.context(MigrationContext.configure(sync_conn)):
                getattr(migration, step)()
        return apply

    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            if not await _ds_columns(conn):
                pytest.skip("no management tables in this database")
            await conn.run_sync(run("downgrade"))
            assert "import_settings" not in await _job_columns(conn)
            assert not set(_DS_IMPORT_COLUMNS) & await _ds_columns(conn)
            await conn.run_sync(run("upgrade"))
            assert "import_settings" in await _job_columns(conn)
            assert set(_DS_IMPORT_COLUMNS) <= await _ds_columns(conn)
            await conn.run_sync(run("upgrade"))                     # idempotent
        finally:
            await trans.rollback()


# ── projection_state.pressure_failures (20261112_1700_gv_ps_pressure) ──
_PS_PRESSURE = _VERSIONS / "20261112_1700_gv_ps_pressure.py"


def test_the_pressure_failures_are_declared_and_migrated():
    column = models.ProjectionStateORM.__table__.c.pressure_failures
    assert not column.nullable and str(column.server_default.arg) == "0"
    migration = _migration(_PS_PRESSURE)
    assert migration.revision == _PS_PRESSURE.stem and len(migration.revision) <= 32
    assert migration.down_revision == "20261112_1600_import_settings"


@e2e
async def test_a_store_alembic_never_reached_gets_the_pressure_failures(store):
    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.execute(text(
                f'ALTER TABLE "{models._SCHEMA}".projection_state DROP COLUMN pressure_failures'))
            await conn.run_sync(models._ensure_schema_upgrades)
            assert "pressure_failures" in await _ps_columns(conn)
            await conn.run_sync(models._ensure_schema_upgrades)        # and again: a no-op
        finally:
            await trans.rollback()


@e2e
async def test_the_pressure_failures_migration_round_trips(store):
    migration = _migration(_PS_PRESSURE)

    def run(step):
        def apply(sync_conn):
            migration.op = SimpleNamespace(get_bind=lambda: sync_conn,
                                           execute=lambda sql: sync_conn.execute(text(sql)))
            getattr(migration, step)()
        return apply

    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.run_sync(run("downgrade"))
            assert "pressure_failures" not in await _ps_columns(conn)
            await conn.run_sync(run("upgrade"))
            assert "pressure_failures" in await _ps_columns(conn)
            await conn.run_sync(run("upgrade"))                     # idempotent
        finally:
            await trans.rollback()


# ── projection_state.served_commit_seq (20261112_1800_gv_ps_served) ──
_PS_SERVED = _VERSIONS / "20261112_1800_gv_ps_served.py"


def test_the_served_version_is_declared_and_migrated():
    assert models.ProjectionStateORM.__table__.c.served_commit_seq.nullable
    migration = _migration(_PS_SERVED)
    assert migration.revision == _PS_SERVED.stem and len(migration.revision) <= 32
    assert migration.down_revision == "20261112_1700_gv_ps_pressure"


@e2e
async def test_a_store_alembic_never_reached_gets_the_served_version(store):
    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.execute(text(
                f'ALTER TABLE "{models._SCHEMA}".projection_state DROP COLUMN served_commit_seq'))
            await conn.run_sync(models._ensure_schema_upgrades)
            assert "served_commit_seq" in await _ps_columns(conn)
            await conn.run_sync(models._ensure_schema_upgrades)        # and again: a no-op
        finally:
            await trans.rollback()


@e2e
async def test_the_served_version_migration_round_trips(store):
    migration = _migration(_PS_SERVED)

    def run(step):
        def apply(sync_conn):
            migration.op = SimpleNamespace(get_bind=lambda: sync_conn,
                                           execute=lambda sql: sync_conn.execute(text(sql)))
            getattr(migration, step)()
        return apply

    async with store.connect() as conn:
        trans = await conn.begin()
        try:
            await conn.run_sync(run("downgrade"))
            assert "served_commit_seq" not in await _ps_columns(conn)
            await conn.run_sync(run("upgrade"))
            assert "served_commit_seq" in await _ps_columns(conn)
            await conn.run_sync(run("upgrade"))                     # idempotent
        finally:
            await trans.rollback()


# ── import_row_payloads (20261206_1000_gv_import_payloads) ──
_IMPORT_PAYLOADS = _VERSIONS / "20261206_1000_gv_import_payloads.py"


def test_the_import_row_payloads_are_declared_and_migrated():
    """A staged row's payload beside it, written once; the row's own ``raw`` NULL from then on
    (tests/integration/test_import_payloads_schema.py runs both against Postgres)."""
    assert models.ImportRowORM.__table__.c.raw.nullable
    table = models.ImportRowPayloadORM.__table__
    assert [c.name for c in table.primary_key.columns] == ["job_id", "row_index"]
    assert not table.c.raw.nullable and not table.indexes, "insert-only: its key is its one index"
    migration = _migration(_IMPORT_PAYLOADS)
    assert migration.revision == _IMPORT_PAYLOADS.stem and len(migration.revision) <= 32
    assert migration.down_revision == "20261205_1000_gv_heads_identity"
