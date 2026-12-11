"""The person who started an import hears what became of it — against Postgres.

Imports on a real draft, ended every way an import ends, and the notices sweep (``job_notices``)
run over them, as the transfer lane runs it every minute:

* whoever started one is told, once, of an import that completed after a minute or more and of one
  that failed, linked to the draft in its view;
* not of one that completed quickly, one a service account started, or one that ended over an hour
  ago; each import looked at is stamped, told or not;
* the sweep reads ended imports by ``ix_jobs_ingest_unnotified``;
* the migration builds that index concurrently, and builds it again over one a stopped build left;
  a store alembic never reaches gets it at start-up.
"""
import asyncio
import importlib.util
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import select, text
from sqlalchemy.dialects import postgresql

from backend.app.services.versioning import db, models
from backend.app.services.versioning.import_export import job_notices
from backend.app.services.versioning.import_export.job_notices import (
    IMPORT_COMPLETED, IMPORT_FAILED, JobNotices,
)
from backend.app.services.versioning.models import IMPORTS_UNNOTIFIED
from backend.app.services.versioning.service import GraphVersioningService

pytestmark = pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"),
                                reason="set GRAPHVER_E2E=1 + a live Postgres to run")


def _ago(secs: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=secs)).isoformat()


async def _told(*job_ids):
    """{job id: [(kind, user, title, link)]}"""
    from backend.app.db.engine import get_async_session
    from backend.app.db.models import NotificationORM

    async with get_async_session() as m:
        rows = (await m.execute(select(NotificationORM).where(
            NotificationORM.resource_type == "import_job",
            NotificationORM.resource_id.in_(job_ids)))).scalars().all()
    out = {j: [] for j in job_ids}
    for r in rows:
        out[r.resource_id].append((r.kind, r.user_id, r.title, r.link))
    return out


async def _stamped(*job_ids):
    async with db.graphver_session() as s:
        rows = (await s.execute(select(models.JobORM.id, models.JobORM.summary).where(
            models.JobORM.id.in_(job_ids)))).all()
    return {r.id: bool((r.summary or {}).get("notifiedAt")) for r in rows}


async def _drain():
    """Every recent job a run before this one left unstamped, looked at."""
    while (await JobNotices().run_once())["looked"]:
        pass


async def _run() -> None:
    from backend.app.db.engine import get_async_session
    from backend.app.db.models import ViewORM, WorkspaceORM

    await models.create_schema_and_partitions()
    view = "view_" + os.urandom(4).hex()
    async with get_async_session() as m:
        if await m.get(WorkspaceORM, "ws1") is None:
            m.add(WorkspaceORM(id="ws1", name="Notices"))
            await m.flush()
        m.add(ViewORM(id=view, name="Sales", workspace_id="ws1"))
    svc = GraphVersioningService()
    ds = "ds_" + os.urandom(4).hex()
    gid = (await svc.create_graph(data_source_id=ds, workspace_id="ws1", actor="alice"))["graph_id"]
    await _drain()

    async def ended(status, secs, *, actor="alice", ended_ago=5, **kw):
        """An import into a draft of its own, asked for ``secs`` before it ended."""
        draft = await svc.open_draft(graph_id=gid, owner="alice", originating_view_id=view)
        job = models.JobORM(
            id="vjob_" + os.urandom(4).hex(), job_type="ingest", graph_id=gid, workspace_id="ws1",
            data_source_id=ds, branch_id=draft, status=status, provenance={"actor": actor},
            created_at=_ago(ended_ago + secs), completed_at=_ago(ended_ago), **kw)
        async with db.graphver_session() as s:
            s.add(job)
        return job.id, draft

    long_, long_draft = await ended("completed", 90, summary={"new": 3, "updated": 1})
    quick, _ = await ended("completed", 5, summary={"new": 1})
    failed, _ = await ended("failed", 2, error_message="The file could not be read. Check its format.")
    robot, _ = await ended("failed", 2, actor="svc_0123456789ab", error_message="boom")
    old, _ = await ended("completed", 90, ended_ago=7200, summary={"new": 1})

    while (await JobNotices().run_once())["looked"]:
        pass
    told = await _told(long_, quick, failed, robot, old)
    assert told[long_] == [(IMPORT_COMPLETED, "alice", "Import finished in your Sales draft: 3 new, 1 updated",
                            f"/views/{view}?branch={long_draft}")]
    assert [(k, u, t) for k, u, t, _ in told[failed]] == [
        (IMPORT_FAILED, "alice", "Import failed in your Sales draft: The file could not be read")]
    assert told[quick] == told[robot] == told[old] == []
    assert await _stamped(long_, quick, failed, robot, old) == {
        long_: True, quick: True, failed: True, robot: True, old: False}
    # Told once: a later sweep finds nothing more to say.
    assert (await JobNotices().run_once())["told"] == 0
    assert len((await _told(long_))[long_]) == 1

    # The sweep's read of ended imports is their index's.
    sql = str(job_notices.pick(cutoff=_ago(3600), limit=200, where=IMPORTS_UNNOTIFIED).compile(
        dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    async with db.graphver_session() as s:
        await s.execute(text("SET LOCAL enable_seqscan = off"))
        plan = "\n".join((await s.execute(text("EXPLAIN " + sql))).scalars())
    assert "ix_jobs_ingest_unnotified" in plan, plan
    await db.dispose_engine()


def test_whoever_started_an_import_hears_once_how_a_long_or_failed_one_ended():
    asyncio.run(_run())


# ── the migration ─────────────────────────────────────────────────────────────
def test_the_migration_builds_the_index_concurrently_and_again_over_a_broken_build():
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import create_engine

    path = Path(__file__).resolve().parents[2] / "alembic" / "versions" / "20261210_1000_gv_import_notices.py"
    spec = importlib.util.spec_from_file_location(path.stem, path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    asyncio.run(models.create_schema_and_partitions())
    asyncio.run(db.dispose_engine())
    url = os.environ["MANAGEMENT_DB_URL"].replace("+asyncpg", "+psycopg2")
    engine = create_engine(url)
    valid = text("SELECT indisvalid FROM pg_index WHERE indexrelid = "
                 "to_regclass('graphver.ix_jobs_ingest_unnotified')")

    def run(step):
        with engine.connect() as c:
            ctx = MigrationContext.configure(c, opts={"transaction_per_migration": True})
            with Operations.context(ctx), ctx.begin_transaction(_per_migration=True):
                step()
            c.commit()
            return c.execute(valid).scalar()

    try:
        assert run(migration.downgrade) is None
        # A store alembic never reaches gets it at start-up.
        with engine.begin() as c:
            models.ensure_imports_unnotified_index(c)
            assert c.execute(valid).scalar() is True
        assert run(migration.downgrade) is None
        assert run(migration.upgrade) is True
        assert run(migration.upgrade) is True                      # a no-op once it is there
        with engine.connect() as c:                                # as a build that gave up leaves it
            c.execute(text("UPDATE pg_index SET indisvalid = false WHERE indexrelid = "
                           "to_regclass('graphver.ix_jobs_ingest_unnotified')"))
            c.commit()
        assert run(migration.upgrade) is True
    finally:
        engine.dispose()
