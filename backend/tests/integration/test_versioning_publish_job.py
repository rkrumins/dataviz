"""A publish run as a job lands exactly as one run inside the request — and says why when it can't.

The job goes through the same hook the API wires into the import/export service (the target's
live ontology, the route's refusals, then what a publish sets off), so this runs it end to end
against Postgres: the draft's changes reach main and the job carries the commit, and the revision
of main that holds it; a draft that fell
behind main while its job waited is refused with the route's own answer, for the client to raise
the same error; the
merge of a draft's review goes the same way, and one its reviewer has not approved is refused
before it is queued. And a job run again after its draft merged — its worker died after the
squash, or a superseded attempt's squash landed under it — completes with that merge, publishing
nothing twice, and what a publish sets off runs. A job that finds main busy with another publish
asks again, with backoff, until it lands, and is refused as busy only past its budget.
The draft is ``publishing`` while its job is queued, ``open`` again when the job is refused, and
``merged`` when it lands.
"""
import asyncio
import os

import pytest

from backend.app.services.versioning import db, models
from backend.app.services.versioning.service import ApprovalRequired


async def _run(monkeypatch) -> None:
    from backend.app.api.v1.endpoints import versioning as ep
    from backend.app.api.v1.endpoints.versioning import get_import_export_service, get_versioning_service
    from backend.app.services.versioning.import_export.import_worker import lease_job

    await models.create_schema_and_partitions()
    svc, ie = get_versioning_service(), get_import_export_service()

    async def status(branch_id):
        return (await svc.branch_statuses([branch_id]))[branch_id]
    ds = "ds_" + os.urandom(4).hex()
    gid = (await svc.create_graph(data_source_id=ds, workspace_id="ws1", actor="alice"))["graph_id"]
    await svc.bulk_ingest(graph_id=gid, actor="alice", rows=[
        {"kind": "node", "entity_id": k, "urn": f"urn:{k}", "entityType": "Dataset", "displayName": k}
        for k in ("A", "B")])

    def upd(eid, **payload):
        return {"op": "update", "entity_kind": "node", "entity_id": eid, "payload": payload}

    draft = await svc.open_draft(graph_id=gid, owner="alice")
    await svc.apply_ops(graph_id=gid, branch_id=draft, actor="alice", ops=[upd("A", properties={"reviewed": True})])
    job = await ie.create_publish_job(workspace_id="ws1", data_source_id=ds, graph_id=gid,
                                      branch_id=draft, actor="alice", message="publish by job")
    assert await status(draft) == "publishing"
    result = await ie.run_publish(job["job_id"])
    assert await status(draft) == "merged"
    got = await ie.get_job(job["job_id"])
    assert got["status"] == "completed" and got["summary"] == result and result.get("commitId"), got
    main = await svc.main_branch_id(gid)
    nodes = (await svc.materialize_state(graph_id=gid, branch_id=main))["nodes"]
    assert nodes["A"]["properties"] == {"reviewed": True}
    log = await svc.commit_log(graph_id=gid, branch_id=main)
    assert log[0]["commit_id"] == result["commitId"] and log[0]["message"] == "publish by job", log[0]
    assert result["revisionId"] == log[0]["commit_seq"], (result, log[0])

    # A draft that fell behind main while its job waited: refused with the route's own answer. (One
    # already behind is refused before it is queued: test_versioning_publish_fence.)
    behind = await svc.open_draft(graph_id=gid, owner="alice")
    await svc.apply_ops(graph_id=gid, branch_id=behind, actor="alice", ops=[upd("B", displayName="b")])
    job2 = await ie.create_publish_job(workspace_id="ws1", data_source_id=ds, graph_id=gid,
                                       branch_id=behind, actor="alice", message="too late")
    other = await svc.open_draft(graph_id=gid, owner="bob")
    await svc.apply_ops(graph_id=gid, branch_id=other, actor="bob", ops=[upd("A", displayName="a")])
    await svc.publish(graph_id=gid, branch_id=other, actor="bob", message="first")
    result2 = await ie.run_publish(job2["job_id"])
    assert result2["error"]["status"] == 409, result2
    assert result2["error"]["detail"]["type"] == "not_up_to_date", result2
    assert (await ie.get_job(job2["job_id"]))["status"] == "failed"
    assert await status(behind) == "open", "a refused job hands the draft back"

    # The merge of a draft's review, as a job: refused until the reviewer approves, then merged.
    reviewed = await svc.open_draft(graph_id=gid, owner="alice")
    await svc.apply_ops(graph_id=gid, branch_id=reviewed, actor="alice", ops=[upd("B", displayName="reviewed")])
    mr = await svc.open_draft_mr(graph_id=gid, branch_id=reviewed, actor="alice", reviewers=["carol"])

    async def merge_by_job():
        job = await ie.create_publish_job(workspace_id="ws1", data_source_id=ds, graph_id=gid, branch_id=reviewed,
                                          actor="alice", message="ship it", merge_request_id=mr)
        return await ie.run_publish(job["job_id"])

    # Refused before it is queued: the draft is never closed as publishing for a merge that can't land.
    with pytest.raises(ApprovalRequired) as ei:
        await merge_by_job()
    assert (ei.value.pending, ei.value.stale) == (["carol"], [])
    assert await status(reviewed) == "open", "refused before queuing: the draft stays open"
    await svc.approve_pr(pr_id=mr, actor="carol")
    merged = await merge_by_job()
    pr = await svc.get_pr(mr)
    assert pr["status"] == "merged" and pr["resulting_commit_id"] == merged["commitId"], (pr, merged)
    nodes = (await svc.materialize_state(graph_id=gid, branch_id=main))["nodes"]
    assert nodes["B"]["displayName"] == "reviewed"

    # What a publish sets off, as it runs.
    set_off = []

    async def promote(branch_id, actor):
        set_off.append(("promote", branch_id))

    async def nudge(graph_id):
        set_off.append(("nudge", graph_id))

    monkeypatch.setattr(ep, "_promote_view_layout_overlay", promote)
    monkeypatch.setattr(ep, "nudge_projection", nudge)

    async def squashes_of(branch_id):
        return [c for c in await svc.commit_log(graph_id=gid, branch_id=main)
                if c["kind"] == "squash_publish" and c.get("source_branch_id") == branch_id]

    # The worker died after its squash committed, before it finished the job: the next attempt
    # publishes nothing again, completes with the merge, and what a publish sets off runs.
    crashed = await svc.open_draft(graph_id=gid, owner="alice")
    await svc.apply_ops(graph_id=gid, branch_id=crashed, actor="alice", ops=[upd("A", displayName="crashed")])
    job = await ie.create_publish_job(workspace_id="ws1", data_source_id=ds, graph_id=gid,
                                      branch_id=crashed, actor="alice", message="crashed")
    await lease_job(job["job_id"])                      # the first attempt's worker...
    landed = await svc.publish(graph_id=gid, branch_id=crashed, actor="alice", message="crashed",
                               queued=True)
    result = await ie.run_publish(job["job_id"])       # ...died here; the next attempt runs it
    got = await ie.get_job(job["job_id"])
    squashes = await squashes_of(crashed)
    assert [c["commit_id"] for c in squashes] == [landed], "published once"
    assert (got["status"], got["attempt"], result) == (
        "completed", 2, {"commitId": landed, "revisionId": squashes[0]["commit_seq"], "outcome": "published"}), got
    assert set_off == [("promote", crashed), ("nudge", gid)]

    # A superseded attempt's squash lands between this attempt's look and its publish: the publish
    # is refused (the draft merged), and the job completes with that merge all the same.
    raced = await svc.open_draft(graph_id=gid, owner="alice")
    await svc.apply_ops(graph_id=gid, branch_id=raced, actor="alice", ops=[upd("B", displayName="raced")])
    job = await ie.create_publish_job(workspace_id="ws1", data_source_id=ds, graph_id=gid,
                                      branch_id=raced, actor="alice", message="raced")
    looked = svc.merged_commit_id
    zombie = []

    async def looks_then_the_zombie_lands(**kwargs):
        merged = await looked(**kwargs)
        if not zombie:
            zombie.append(await svc.publish(graph_id=gid, branch_id=raced, actor="alice", message="zombie",
                                            queued=True))
        return merged
    monkeypatch.setattr(svc, "merged_commit_id", looks_then_the_zombie_lands)
    set_off.clear()
    result = await ie.run_publish(job["job_id"])
    squashes = await squashes_of(raced)
    assert [c["commit_id"] for c in squashes] == zombie
    assert result == {"commitId": zombie[0], "revisionId": squashes[0]["commit_seq"], "outcome": "published"}
    assert (await ie.get_job(job["job_id"]))["status"] == "completed"
    assert set_off == [("promote", raced), ("nudge", gid)]

    # Main busy with another publish past every retry of the squash's own: the job asks again, with
    # backoff, until it lands — and, still busy past its budget, is refused as busy, the draft back.
    from backend.app.services.versioning import config
    from backend.app.services.versioning.errors import LockBusy
    publish, busy = svc.publish, []

    async def busy_twice(**kwargs):
        if len(busy) < 2:
            busy.append(kwargs["branch_id"])
            raise LockBusy("main is busy with another change; try again shortly")
        return await publish(**kwargs)
    monkeypatch.setattr(svc, "publish", busy_twice)
    waited = await svc.open_draft(graph_id=gid, owner="alice")
    await svc.apply_ops(graph_id=gid, branch_id=waited, actor="alice", ops=[upd("A", displayName="waited")])
    job = await ie.create_publish_job(workspace_id="ws1", data_source_id=ds, graph_id=gid,
                                      branch_id=waited, actor="alice", message="waited")
    result = await ie.run_publish(job["job_id"])
    assert busy == [waited, waited] and result.get("outcome") == "published", result
    assert await status(waited) == "merged"
    busy.clear()
    monkeypatch.setattr(config, "BOOTSTRAP_RETRY_BUDGET_SECS", 0)
    gave_up = await svc.open_draft(graph_id=gid, owner="alice")
    await svc.apply_ops(graph_id=gid, branch_id=gave_up, actor="alice", ops=[upd("B", displayName="gave up")])
    job = await ie.create_publish_job(workspace_id="ws1", data_source_id=ds, graph_id=gid,
                                      branch_id=gave_up, actor="alice", message="gave up")
    result = await ie.run_publish(job["job_id"])
    assert busy == [gave_up] and result["error"]["status"] == 503, result
    assert result["error"]["detail"]["type"] == "lock_busy", result
    assert (await ie.get_job(job["job_id"]))["status"] == "failed"
    assert await status(gave_up) == "open", "a refused job hands the draft back"
    await db.dispose_engine()


@pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres to run")
def test_a_publish_job_lands_like_a_publish_and_says_why_when_it_cannot(monkeypatch):
    asyncio.run(_run(monkeypatch))
