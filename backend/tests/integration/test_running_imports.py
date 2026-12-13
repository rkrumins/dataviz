"""The imports running in a workspace, listed wherever someone is in the app — over HTTP, needs
Postgres.

Alice imports into her private draft, and Bob into two public ones. ``GET …/versioning/imports``
lists the imports queued or running in the workspace, oldest first, with how far each has got and
who started it. Alice sees all three. Bob doesn't see Alice's, because an import into a draft is left
out for anyone who can't read that draft; nor does Carol, who manages the workspace. ``graphId``
narrows the list to one graph and ``branchId`` to one draft. An import that ended, an export, and an
import in another workspace are never listed. The per-graph history (``…/graphs/{gid}/imports``)
takes ``branchId`` too, and says how far each import has got.
"""
import asyncio
import os
from datetime import datetime, timedelta, timezone

import pytest

from backend.app.services.versioning import db, models

from .test_api_graph_draft_journey import _IMPORT_NDJSON, _StubCache, _StubManager
from .test_private_draft_read import _app


def _ago(secs: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=secs)).isoformat()


async def _run() -> None:
    from httpx import ASGITransport, AsyncClient

    await models.create_schema_and_partitions()
    app, G = _app()
    orig_pm, orig_cache = G.provider_manager, G.get_graph_cache
    G.provider_manager = _StubManager()
    G.get_graph_cache = lambda: _StubCache()
    ds = "ds_" + os.urandom(4).hex()
    V1 = "/api/v1/ws1/versioning"
    setup = {"X-User": "alice", "X-Manage": "1", "X-Publish": "1"}
    try:
        c = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
        async with c:
            r = await c.post(f"{V1}/graphs", json={"dataSourceId": ds, "workspaceId": "ws1"}, headers=setup)
            assert r.status_code == 201, r.text
            gid = r.json()["graphId"]
            r = await c.post(f"{V1}/graphs/{gid}/bulk-ingest", content=_IMPORT_NDJSON, headers=setup)
            assert r.status_code == 200, r.text

            async def draft(owner: str, **body) -> str:
                r = await c.post(f"{V1}/graphs/{gid}/branches", json=body, headers={**setup, "X-User": owner})
                assert r.status_code == 201, r.text
                return r.json()["branchId"]

            mine = await draft("alice", name="Alice's import", visibility="private")
            his = await draft("bob", name="Bob's import", visibility="public")
            silent_draft = await draft("bob", visibility="public")
            ended_draft = await draft("bob", visibility="public")

            def job(**kw) -> models.JobORM:
                kw.setdefault("workspace_id", "ws1")
                return models.JobORM(id="vjob_" + os.urandom(4).hex(), graph_id=gid, data_source_id=ds, **kw)

            # Oldest first: silent, then running, then queued.
            silent = job(job_type="ingest", branch_id=silent_draft, status="running", current_phase="apply",
                         created_at=_ago(900), started_at=_ago(890), updated_at=_ago(600))
            running = job(job_type="ingest", branch_id=mine, status="running", current_phase="apply",
                          progress=42, processed=4200, total=10000, provenance={"actor": "alice"},
                          created_at=_ago(30), started_at=_ago(25), updated_at=_ago(1))
            queued = job(job_type="ingest", branch_id=his, status="pending", current_phase="queued",
                         provenance={"actor": "bob"}, created_at=_ago(20))
            ended = job(job_type="ingest", branch_id=ended_draft, status="completed",
                        provenance={"actor": "bob"}, created_at=_ago(60), completed_at=_ago(40))
            export = job(job_type="export", status="running", created_at=_ago(10))
            elsewhere = job(job_type="ingest", workspace_id="ws2", branch_id="br_" + os.urandom(4).hex(),
                            status="running", created_at=_ago(10))
            async with db.graphver_session() as s:
                s.add_all([silent, running, queued, ended, export, elsewhere])

            async def listed(user: str, manage: bool = False, **params) -> list:
                h = {"X-User": user, "X-Manage": "1" if manage else "0"}
                r = await c.get(f"{V1}/imports", params=params, headers=h)
                assert r.status_code == 200, r.text
                return r.json()

            def ids(rows: list) -> list:
                return [row["jobId"] for row in rows if row["graphId"] == gid]

            # Every import queued or running in the workspace that Alice may see, oldest first.
            everything = await listed("alice")
            assert ids(everything) == [silent.id, running.id, queued.id]
            assert ended.id not in ids(everything) and export.id not in {r["jobId"] for r in everything}
            assert elsewhere.id not in {r["jobId"] for r in everything}

            row = {r["jobId"]: r for r in everything}
            assert {k: row[running.id][k] for k in (
                "graphId", "dataSourceId", "branchId", "branchName", "status", "phase", "progress",
                "processed", "total", "stale", "queuedAhead", "startedBy")} == {
                "graphId": gid, "dataSourceId": ds, "branchId": mine, "branchName": "Alice's import",
                "status": "running", "phase": "apply", "progress": 42, "processed": 4200, "total": 10000,
                "stale": False, "queuedAhead": None, "startedBy": "alice"}
            assert "startedByName" in row[running.id] and row[running.id]["createdAt"]
            # Queued: how many jobs are ahead of it.
            assert row[queued.id]["status"] == "pending" and isinstance(row[queued.id]["queuedAhead"], int)
            assert row[queued.id]["startedBy"] == "bob"
            # Running but silent past a takeover's time: about to be resumed elsewhere.
            assert row[silent.id]["stale"] is True
            # Started by a request with no actor: its draft's owner.
            assert row[silent.id]["startedBy"] == "bob"

            # Alice's private draft is left out for anyone who can't read it.
            assert ids(await listed("bob")) == [silent.id, queued.id]
            assert ids(await listed("carol", manage=True)) == [silent.id, queued.id]

            # Narrowed to one graph, or to one draft.
            assert ids(await listed("alice", graphId=gid)) == [silent.id, running.id, queued.id]
            assert await listed("alice", graphId="g_" + os.urandom(4).hex()) == []
            assert ids(await listed("alice", branchId=his)) == [queued.id]
            assert ids(await listed("alice", graphId=gid, branchId=mine)) == [running.id]
            assert await listed("bob", branchId=mine) == []

            # The graph's import history, by draft, with how far each import has got.
            async def history(branch: str, user: str = "alice") -> list:
                r = await c.get(f"{V1}/graphs/{gid}/imports", params={"branchId": branch},
                                headers={"X-User": user, "X-Manage": "0"})
                assert r.status_code == 200, r.text
                return r.json()

            assert [j["jobId"] for j in await history(ended_draft)] == [ended.id]
            (one,) = await history(mine)
            assert (one["jobId"], one["progress"], one["processed"], one["total"], one["stale"]) == (
                running.id, 42, 4200, 10000, False)
            assert await history(mine, user="bob") == []
    finally:
        G.provider_manager, G.get_graph_cache = orig_pm, orig_cache


@pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres to run")
def test_running_imports_are_listed_per_workspace_graph_and_draft(data_sources):
    asyncio.run(_run())
