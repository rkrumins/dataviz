"""The person who started an import hears what became of it, once.

The notices sweep (``import_export.job_notices``) looks at imports as it does at bulk property
jobs. Whoever started one (its request's actor) is told when it completed a minute or more after it
was asked for, or when it failed. They aren't told of one they watched to the end, of one a purge
cancelled as its graph was deleted (an import has no cancel of its own), or of one an API key's
service account started. The notice says what the import did, in which draft, and links to it.

What reads ``graphver`` is shown here as the SQL it sends; the sweep itself, on Postgres, is in
``integration/test_import_notices_e2e.py``.
"""
from __future__ import annotations

import contextlib
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from backend.app.db.models import NotificationORM
from backend.app.services.versioning.import_export import job_notices
from backend.app.services.versioning.import_export.job_notices import (
    IMPORT_COMPLETED, IMPORT_FAILED, Ended, JobNotices, compose, kind_of,
)
from backend.app.services.versioning.models import IMPORTS_UNNOTIFIED, JobORM

T0 = datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc)


def _import(status="completed", secs=90, *, summary=None, actor="alice", **over) -> Ended:
    return Ended(**{
        "id": "vjob_1", "status": status, "created_at": T0.isoformat(),
        "completed_at": (T0 + timedelta(seconds=secs)).isoformat(), "error_message": None,
        "workspace_id": "ws1", "data_source_id": "ds1", "branch_id": "br_1",
        "fields": {"actor": actor} if actor else {}, "summary": summary or {}, "branch_name": None,
        "branch_owner": "alice", "view_id": "view_1", "job_type": "ingest", **over})


# ── who hears of what ─────────────────────────────────────────────────────────
def test_an_import_watched_to_the_end_is_no_news():
    assert kind_of(_import(secs=59)) is None
    assert kind_of(_import(secs=60)) == IMPORT_COMPLETED


def test_a_failed_import_is_news_however_quick():
    assert kind_of(_import("failed", secs=1)) == IMPORT_FAILED


def test_a_cancelled_import_is_no_news():
    """Only a purge cancels an import, as its graph is deleted."""
    assert kind_of(_import("cancelled", summary={"cancelledBy": "bob"})) is None
    assert kind_of(_import("cancelled")) is None


def test_an_import_nobody_or_a_service_account_started_tells_nobody():
    assert kind_of(_import("failed", actor=None)) is None
    assert kind_of(_import("failed", actor="svc_0123456789ab")) is None


# ── what they read ────────────────────────────────────────────────────────────
def test_a_completed_import_says_what_it_did_where():
    n = compose(_import(summary={"new": 1204, "updated": 30, "deleted": 0, "unchanged": 5}), "Sales")
    assert n.kind == IMPORT_COMPLETED and n.user_id == "alice" and n.actor_id is None
    assert n.title == "Import finished in your Sales draft: 1,204 new, 30 updated"
    assert n.body == "Open the draft to review the changes before you publish them."
    assert n.link == "/views/view_1?branch=br_1"


def test_refused_rows_are_counted_with_where_to_see_why():
    n = compose(_import(summary={"new": 2, "deleted": 1, "invalid": 3}), "Sales")
    assert n.title == "Import finished in your Sales draft: 2 new, 1 deleted"
    assert n.body == "3 rows were refused. Open the draft to see which, and why."
    n = compose(_import(summary={"updated": 1, "invalid": 1}), "Sales")
    assert n.body == "1 row was refused. Open the draft to see which, and why."


def test_an_import_that_changed_nothing_says_so():
    n = compose(_import(summary={"unchanged": 40}), None)
    assert n.title == "Import finished in your draft: nothing changed"
    assert n.body == "Every row matched what the graph already holds."
    # No view to open it in: the data source's drafts.
    assert n.link == "/workspaces/ws1?ds=ds1&dstab=versioning"


def test_an_import_published_by_itself_says_so_instead_of_asking_for_a_review():
    n = compose(_import(summary={"new": 5, "publish": {"state": "queued"}}), "Sales")
    assert n.body == "Its changes are being published."
    n = compose(_import(summary={"new": 5, "publish": {"state": "published"}}), "Sales")
    assert n.body == "Its changes were published."


def test_a_failed_import_says_why_in_its_title():
    n = compose(_import("failed", error_message="The replace would delete 9,000 entities. "
                                                "Nothing was deleted; its rows are on the draft."), "Sales")
    assert n.kind == IMPORT_FAILED
    assert n.title == "Import failed in your Sales draft: The replace would delete 9,000 entities"
    assert n.body == "Nothing was deleted; its rows are on the draft."
    n = compose(_import("failed", summary={"new": 10}), None)
    assert n.title == "Import failed in your draft: it stopped before it finished"
    assert n.body == "What it wrote before it stopped stays in the draft. Import the file again to finish."
    n = compose(_import("failed"), None)
    assert n.body == "Nothing was written. Import the file again from the draft."


def test_someone_elses_draft_is_named_as_theirs():
    n = compose(_import(summary={"new": 1}, branch_owner="bob", branch_name="Q4 load"), None)
    assert n.title == "Import finished in the Q4 load draft: 1 new"


# ── what the sweep reads ──────────────────────────────────────────────────────
def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))


def test_the_sweep_reads_ended_imports_by_their_own_index_a_batch_at_a_time_locked():
    sql = _sql(job_notices.pick(cutoff="2026-12-10T08:00:00+00:00", limit=200, where=IMPORTS_UNNOTIFIED))
    assert IMPORTS_UNNOTIFIED in sql                 # written out, as the index's predicate is
    assert "graphver.jobs.completed_at >= '2026-12-10T08:00:00+00:00'" in sql
    assert sql.rstrip().endswith("LIMIT 200 FOR UPDATE SKIP LOCKED")
    index = next(i for i in JobORM.__table__.indexes if i.name == "ix_jobs_ingest_unnotified")
    assert [c.name for c in index.columns] == ["completed_at"]
    assert str(index.dialect_options["postgresql"]["where"]) == IMPORTS_UNNOTIFIED


async def test_the_sweep_tells_whoever_started_the_import_once(monkeypatch, db_session):
    stamps: list = []

    class _Graphver:
        async def execute(self, stmt, params=None):
            assert stmt is job_notices._STAMP
            stamps.append(list(params["ids"]))

    jobs = [_import("failed", id="vjob_f", error_message="boom"), _import(id="vjob_q", secs=5)]

    async def ended(_s, *, cutoff, limit):
        done = {i for ids in stamps for i in ids}
        return [j for j in jobs if j.id not in done]

    @contextlib.asynccontextmanager
    async def graphver():
        yield _Graphver()

    @contextlib.asynccontextmanager
    async def management():
        yield db_session

    monkeypatch.setattr(job_notices, "ended", ended)
    sweep = JobNotices(session_factory=graphver, management=management)
    assert await sweep.run_once() == {"looked": 2, "told": 1}
    assert stamps == [["vjob_f", "vjob_q"]]
    told = (await db_session.execute(select(NotificationORM).where(
        NotificationORM.resource_type == "import_job"))).scalars().all()
    assert [(n.resource_id, n.kind, n.user_id) for n in told] == [("vjob_f", IMPORT_FAILED, "alice")]
    assert await sweep.run_once() == {"looked": 0, "told": 0}
