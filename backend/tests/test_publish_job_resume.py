"""A publish job is safe to run again: a draft its earlier attempt merged is never published twice.

A publish job's squash commits in one transaction, but the job is finished in another: a worker
that dies (or is taken over) between the two leaves a merged draft and a job still to finish. The
next attempt finds the draft merged and publishes nothing — it re-runs only what a publish sets
off (the read caches bumped, the views' "data updated" stamped, the draft's layout overlay
promoted, the projection lane nudged, the draft's people told) and completes with the commit the
draft landed as. So too
when a superseded attempt's squash lands under this one and its publish is refused for it. The
job ends through its lease's fenced finish; a job no longer this worker's stops quietly. The
versioning service, the job row and the lease are faked here; the same runs on Postgres in
integration/test_versioning_publish_job.py.

A queued publish holds its draft ``publishing``. A refusal that fails the job hands the draft back
at once (``release_publishing``); a job that lands, or is no longer this worker's, leaves it alone.
A busy graph is asked again, with backoff, while the job's lease holds, for up to its retry budget:
several imports that publish themselves into one graph land one after another. Past the budget the
refusal fails the job and hands the draft back. The job reads its data source's policy as it is when
it runs: one tightened since it was queued holds.
"""
from __future__ import annotations

import contextlib
from types import SimpleNamespace

import pytest

from backend.app.api.v1.endpoints import versioning as ep
from backend.app.services.versioning import db as ver_db
from backend.app.services import drafts_policy
from backend.app.services.versioning.errors import (BranchNotOpen, ContentionExhausted, GroupsUnavailable, LockBusy,
                                                   ReviewRequired)
from backend.app.services.versioning.import_export.service import ImportExportService
from backend.app.services.versioning.job_lease import Superseded
from backend.app.services.versioning.service import NotUpToDate


class _Versioning:
    """``merged`` answers each look at the draft in turn (None: not merged); ``publish`` is what the
    publish does: return its commit, or raise — a list, what each publish in turn does."""

    def __init__(self, merged, publish=None):
        self._merged, self._publish = list(merged), publish
        self.published, self.releases = [], []

    async def merged_commit_id(self, *, graph_id, branch_id):
        assert (graph_id, branch_id) == ("g1", "br1")
        return self._merged.pop(0)

    async def get_graph(self, graph_id):
        return {"graph_id": graph_id, "workspace_id": "ws1", "data_source_id": "ds1"}

    async def publish(self, **kwargs):
        self.published.append(kwargs)
        outcome = self._publish.pop(0) if isinstance(self._publish, list) else self._publish
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def release_publishing(self, **kwargs):
        self.releases.append(kwargs)
        return [kwargs.get("branch_id")]

    async def publish_outcome(self, *, graph_id, commit_id, at_revision=None):
        assert graph_id == "g1" and at_revision is None
        if commit_id in _REVISION_OF:
            return {"outcome": "published", "commit_id": commit_id, "revision_id": _REVISION_OF[commit_id]}
        return {"outcome": "unchanged", "commit_id": _HEAD_COMMIT, "revision_id": _HEAD}


#: The revision of main each commit landed as: what a publish job records beside its commit.
_REVISION_OF = {"cmt_new": 12, "cmt_landed": 11, "cmt_zombie": 13}
#: Main's head: the commit and revision that hold what a publish that changed nothing carried.
_HEAD_COMMIT, _HEAD = "cmt_zombie", 13


class _Lease:
    epoch = 2

    def __init__(self, finishes=True, lost_after=None):
        self._finishes, self._checks = finishes, lost_after
        self.finished = None
        self.released = self.failed = False

    def check(self):
        """Raises once the job is no longer this worker's: after ``lost_after`` checks."""
        if self._checks is not None:
            if self._checks <= 0:
                raise Superseded("taken over")
            self._checks -= 1

    async def finish(self, status="completed", **values):
        self.finished = (status, values)
        return self._finishes

    async def release(self):
        self.released = True

    async def fail(self, *args, **_kwargs):
        self.failed = args or True


@pytest.fixture
def set_off(monkeypatch):
    """What a publish sets off, recorded; the job row and the management DB faked."""
    calls = []

    def recorder(name):
        async def record(*args):
            calls.append((name, *args))
        return record

    for name in ("_bump_main_cache", "_touch_views_data_updated", "_promote_view_layout_overlay",
                 "nudge_projection"):
        monkeypatch.setattr(ep, name, recorder(name))

    async def told(_session, _svc, kind, **kw):
        calls.append(("_tell_draft_people", kind, kw["branch_id"], kw["actor"]))
    monkeypatch.setattr(ep, "_tell_draft_people", told)

    async def project_here(_graph_id):
        raise AssertionError("a job leaves the projection to the projection lane")
    monkeypatch.setattr(ep, "project_now", project_here)

    async def nothing(*_args):
        return None
    monkeypatch.setattr(ep, "_live_containment_types", nothing)
    monkeypatch.setattr(ep, "_rules_for_meta", nothing)

    async def builtin_policy(_session, data_source_id):
        assert data_source_id == "ds1"
        return drafts_policy.resolve()
    monkeypatch.setattr(ep, "_drafts_policy_of", builtin_policy)

    class _NoRows:                        # the workspace a job's publish is in: none (not the Playground)
        async def get(self, _orm, _key):
            return None

    @contextlib.asynccontextmanager
    async def management_session():
        yield _NoRows()
    monkeypatch.setattr("backend.app.db.engine.get_async_session", management_session)

    row = SimpleNamespace(field_scope={"actor": "usr_1", "message": "ship it"}, graph_id="g1",
                          branch_id="br1", workspace_id="ws1", data_source_id="ds1")

    class _Session:
        async def get(self, _orm, _key):
            return row

    @contextlib.asynccontextmanager
    async def job_session():
        yield _Session()
    monkeypatch.setattr(ver_db, "graphver_session", job_session)
    return calls


def _service(monkeypatch, svc):
    monkeypatch.setattr(ep, "get_versioning_service", lambda: svc)
    return ImportExportService(versioning=svc, store=object(), publish_hook=ep._publish_from_job)


_SET_OFF = [("_bump_main_cache", "g1"), ("_touch_views_data_updated", "g1", "usr_1"),
            ("_promote_view_layout_overlay", "br1", "usr_1"), ("nudge_projection", "g1"),
            ("_tell_draft_people", "draft.published", "br1", "usr_1")]


async def test_a_publish_job_publishes_and_sets_off_what_a_publish_does(monkeypatch, set_off):
    svc = _Versioning(merged=[None], publish="cmt_new")
    lease = _Lease()
    assert await _service(monkeypatch, svc).run_publish("vjob_1", lease) == {"commitId": "cmt_new",
                                                                               "revisionId": 12,
                                                                               "outcome": "published"}
    assert len(svc.published) == 1 and set_off == _SET_OFF
    assert svc.published[0]["queued"] is True, "the job's own draft is publishing: it may proceed"
    assert lease.finished == ("completed", {"summary": {"commitId": "cmt_new", "revisionId": 12, "outcome": "published"}})
    assert svc.releases == []


async def test_a_publish_job_that_changed_nothing_says_so_and_names_mains_head(monkeypatch, set_off):
    """Main held the draft's changes already: nothing is committed, and the commit and revision
    named are main's head, which holds them — not a blank, not the draft's own."""
    svc = _Versioning(merged=[None], publish="")
    lease = _Lease()
    unchanged = {"commitId": _HEAD_COMMIT, "revisionId": _HEAD, "outcome": "unchanged"}
    assert await _service(monkeypatch, svc).run_publish("vjob_1", lease) == unchanged
    assert lease.finished == ("completed", {"summary": unchanged})


async def test_a_publish_job_folds_staged_edits_with_the_sources_node_identity(monkeypatch, set_off):
    mapping = object()

    async def identity(_session, meta):
        assert meta["data_source_id"] == "ds1"
        return mapping
    monkeypatch.setattr(ep, "_node_identity_for_meta", identity)
    svc = _Versioning(merged=[None], publish="cmt_new")
    await _service(monkeypatch, svc).run_publish("vjob_1", _Lease())
    assert svc.published[0]["node_identity"] is mapping


async def test_a_publish_job_holds_to_the_policy_as_it_is_when_it_runs(monkeypatch, set_off):
    """Queued while the opener could merge; since then, someone else must: the publish is refused,
    as the route would refuse it now, and the draft is handed back."""
    async def someone_else_merges(_session, _ds):
        return drafts_policy.resolve(None, SimpleNamespace(review_self_merge=False))
    monkeypatch.setattr(ep, "_drafts_policy_of", someone_else_merges)
    svc = _Versioning(merged=[None, None], publish=ReviewRequired("br1"))
    result = await _service(monkeypatch, svc).run_publish("vjob_1", _Lease())
    assert svc.published[0]["self_merge"] is False
    assert result["error"]["status"] == 409 and result["error"]["detail"]["type"] == "review_required"
    assert svc.releases == [{"graph_id": "g1", "branch_id": "br1"}]


async def test_an_import_publishing_itself_holds_its_owner_to_publish_when_it_runs(monkeypatch, set_off):
    """An import that asked to publish itself (``autoPublish``) was allowed to when it was asked,
    perhaps hours before its publish job runs: its owner must still hold publish then (an API key
    acts as its owner), or the publish is refused as the route refuses it, and the draft is handed
    back."""
    from backend.app.services import permission_service
    from backend.app.services.permission_service import PermissionClaims

    grants = {"usr_1": ("workspace:datasource:read", "workspace:datasource:manage")}

    async def resolve(_session, user_id, *_args, **_kwargs):
        return PermissionClaims(sid="", ws_perms={"ws1": grants[user_id]})

    monkeypatch.setattr(permission_service, "resolve", resolve)
    row = SimpleNamespace(field_scope={"actor": "usr_1", "message": "ship it", "autoPublish": True},
                          graph_id="g1", branch_id="br1", workspace_id="ws1", data_source_id="ds1")

    class _Session:
        async def get(self, _orm, _key):
            return row

    @contextlib.asynccontextmanager
    async def job_session():
        yield _Session()
    monkeypatch.setattr(ver_db, "graphver_session", job_session)

    svc = _Versioning(merged=[None, None], publish="cmt_new")
    result = await _service(monkeypatch, svc).run_publish("vjob_1", _Lease())
    assert result["error"]["status"] == 403
    assert result["error"]["detail"]["code"] == "publish_required"
    assert svc.published == [] and svc.releases == [{"graph_id": "g1", "branch_id": "br1"}]

    grants["usr_1"] += ("workspace:datasource:publish",)
    svc = _Versioning(merged=[None], publish="cmt_new")
    assert await _service(monkeypatch, svc).run_publish("vjob_1", _Lease()) == {"commitId": "cmt_new",
                                                                                  "revisionId": 12,
                                                                                  "outcome": "published"}


async def test_a_job_whose_draft_already_merged_publishes_nothing_and_sets_off_the_rest(
        monkeypatch, set_off):
    """The worker died after its squash committed: the next attempt completes with that commit,
    the overlay promoted and the caches bumped, and nothing is published twice."""
    svc = _Versioning(merged=["cmt_landed"], publish=AssertionError("published twice"))
    lease = _Lease()
    assert await _service(monkeypatch, svc).run_publish("vjob_1", lease) == {"commitId": "cmt_landed",
                                                                               "revisionId": 11,
                                                                               "outcome": "published"}
    assert svc.published == [] and set_off == _SET_OFF
    assert lease.finished == ("completed", {"summary": {"commitId": "cmt_landed", "revisionId": 11, "outcome": "published"}})
    assert svc.releases == []


async def test_a_publish_refused_because_a_zombie_merged_the_draft_completes(monkeypatch, set_off):
    """Not merged when this attempt looked; merged by a superseded attempt's squash before this
    one's publish ran, which is refused for it (the draft is no longer open)."""
    svc = _Versioning(merged=[None, "cmt_zombie"], publish=BranchNotOpen("br1", "merged"))
    lease = _Lease()
    assert await _service(monkeypatch, svc).run_publish("vjob_1", lease) == {"commitId": "cmt_zombie",
                                                                               "revisionId": 13,
                                                                               "outcome": "published"}
    assert len(svc.published) == 1 and set_off == _SET_OFF, "set off once, after the merge is found"
    assert lease.finished == ("completed", {"summary": {"commitId": "cmt_zombie", "revisionId": 13, "outcome": "published"}})
    assert svc.releases == []


async def test_a_refused_publish_fails_the_job_with_the_routes_answer(monkeypatch, set_off):
    svc = _Versioning(merged=[None, None], publish=NotUpToDate("br1", 3, 5))
    lease = _Lease()
    result = await _service(monkeypatch, svc).run_publish("vjob_1", lease)
    assert result["error"]["status"] == 409 and result["error"]["detail"]["type"] == "not_up_to_date"
    status, values = lease.finished
    assert (status, values["summary"]) == ("failed", result) and values["error_message"]
    assert set_off == [], "nothing landed: nothing to set off"
    assert svc.releases == [{"graph_id": "g1", "branch_id": "br1"}], "the draft is handed back"


async def test_a_refusal_no_longer_this_workers_leaves_the_draft_alone(monkeypatch, set_off):
    """The job's new owner decides how it ends; only a failure that landed hands the draft back."""
    svc = _Versioning(merged=[None, None], publish=NotUpToDate("br1", 3, 5))
    with pytest.raises(Superseded):
        await _service(monkeypatch, svc).run_publish("vjob_1", _Lease(finishes=False))
    assert svc.releases == []


async def test_a_publish_job_no_longer_this_workers_stops_quietly(monkeypatch, set_off):
    svc = _Versioning(merged=["cmt_landed"])
    lease = _Lease(finishes=False)
    ie = _service(monkeypatch, svc)
    with pytest.raises(Superseded):
        await ie.run_publish("vjob_1", lease)
    svc = _Versioning(merged=["cmt_landed"])
    ie = _service(monkeypatch, svc)
    await ie.run_publish_safe("vjob_1", lease)
    assert not (lease.failed or lease.released), "the job's new owner finishes it"


_BUSY = [(LockBusy("graph g1 is busy"), "lock_busy"),
         (ContentionExhausted("graph g1 is busy"), "lock_busy"),
         (GroupsUnavailable(), "groups_unavailable")]


@pytest.fixture
def waits(monkeypatch):
    """The waits between a busy publish's tries, recorded instead of slept."""
    from backend.app.services.versioning.import_export import service as service_mod
    slept = []

    async def sleep(secs):
        slept.append(secs)
    monkeypatch.setattr(service_mod.asyncio, "sleep", sleep)
    return slept


@pytest.mark.parametrize("busy,kind", _BUSY)
async def test_a_publish_that_finds_the_graph_busy_asks_again_and_lands(monkeypatch, set_off, waits,
                                                                        busy, kind):
    """A busy graph, or a group lookup that failed (503, ``retryable``), is asked again after 1 s,
    then 2 s, …: the publish lands once the graph is free, and the draft is not handed back."""
    svc = _Versioning(merged=[None] * 5, publish=[busy, busy, "cmt_new"])
    lease = _Lease()
    await _service(monkeypatch, svc).run_publish_safe("vjob_1", lease)
    assert lease.finished == ("completed", {"summary": {"commitId": "cmt_new", "revisionId": 12,
                                                        "outcome": "published"}})
    assert len(svc.published) == 3 and waits == [1.0, 2.0]
    assert svc.releases == [] and set_off == _SET_OFF


async def test_a_publish_job_taken_over_while_it_waits_stops_quietly(monkeypatch, set_off, waits):
    """Its lease is checked between tries: a job taken over meanwhile is its new owner's to end."""
    svc = _Versioning(merged=[None] * 4, publish=[LockBusy("graph g1 is busy")] * 2)
    lease = _Lease(lost_after=1)
    await _service(monkeypatch, svc).run_publish_safe("vjob_1", lease)
    assert len(svc.published) == 2 and lease.finished is None
    assert not (lease.failed or lease.released) and svc.releases == []


@pytest.mark.parametrize("busy,kind", _BUSY)
async def test_a_publish_busy_past_its_budget_fails_and_hands_back_the_draft(monkeypatch, set_off, waits,
                                                                             busy, kind):
    """Busy for longer than ``BOOTSTRAP_RETRY_BUDGET_SECS``, the refusal is answered as the route
    answers it (503: publish again). Nothing can resume a publish job, so the job is not failed as
    an outage, and the draft is handed back."""
    from backend.app.services.versioning import config
    monkeypatch.setattr(config, "BOOTSTRAP_RETRY_BUDGET_SECS", 0)
    svc = _Versioning(merged=[None, None], publish=busy)
    lease = _Lease()
    await _service(monkeypatch, svc).run_publish_safe("vjob_1", lease)
    status, values = lease.finished
    error = values["summary"]["error"]
    assert (status, error["status"], error["detail"]["type"]) == ("failed", 503, kind)
    assert not lease.failed and set_off == []
    assert svc.releases == [{"graph_id": "g1", "branch_id": "br1"}], "the draft is handed back"
