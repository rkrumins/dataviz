"""A change list whose build takes longer than a read may: built all the same, kept, and found by
the next ask, rather than answered "still preparing" for ever. And one whose build runs past its
own limit: answered as a list that couldn't be prepared, logged with the statement, never as one
still being prepared. Then every read a person waits on for a large draft or its review — the
Changes tab's counts, the review's, its decisions and their list — is told the list is still being
prepared within its bound while the build goes on, and finds it once it is built.

Live Postgres (``GRAPHVER_E2E=1``). Every statement of a session is made to take 0.3 s with a
``pg_sleep`` run first in it, so a limit of 0.1 s cancels it.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os

import pytest
from sqlalchemy import text

from backend.app.services.versioning import config, models
from backend.app.services.versioning import service as service_mod
from backend.app.services.versioning.change_index import ChangeOrigin
from backend.app.services.versioning.errors import ChangeListBusy, ChangeListFailed
from backend.app.services.versioning.service import GraphVersioningService

pytestmark = pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres")

CONT = ["CONTAINS"]


def _node(eid, name):
    return {"op": "create", "entity_kind": "node", "entity_id": eid,
            "payload": {"urn": eid, "entityType": "Table", "displayName": name}}


async def _draft(svc):
    G = await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws1", actor="u")
    gid = G["graph_id"]
    await svc.apply_ops(graph_id=gid, actor="u", message="seed", ops=[_node("A", "a")])
    d = await svc.open_draft(graph_id=gid, owner="u")
    await svc.stage_changes(graph_id=gid, branch_id=d, actor="u",
                            ops=[_node(f"N{i}", f"new {i}") for i in range(5)])
    await svc.checkpoint(graph_id=gid, branch_id=d, actor="u", containment_edge_types=CONT)
    return gid, ChangeOrigin(branch_id=d)


async def _asks(svc, gid, origin, n=6):
    """What each of ``n`` asks for the draft's counts is answered: a summary, or the error's name."""
    out = []
    for _ in range(n):
        try:
            out.append((await svc.change_summary(graph_id=gid, origin=origin,
                                                 containment_edge_types=CONT))["total"])
        except (ChangeListBusy, ChangeListFailed) as exc:
            out.append(type(exc).__name__)
    return out


async def _run(caplog) -> None:
    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    bounded = svc._bounded_session

    @contextlib.asynccontextmanager
    async def slow(**kw):
        async with bounded(**kw) as s:
            await s.execute(text("SELECT pg_sleep(0.3)"))
            yield s
    svc._bounded_session = slow
    saved = config.CHANGE_INDEX_STATEMENT_TIMEOUT_MS, config.CHANGE_INDEX_BUILD_STATEMENT_TIMEOUT_MS
    try:
        # Reads may take 0.1 s, builds as long as they need: the list is built once and kept.
        config.CHANGE_INDEX_STATEMENT_TIMEOUT_MS = 100
        service_mod._CHANGE_INDEXES.clear()
        gid, draft = await _draft(svc)
        assert await _asks(svc, gid, draft) == [5] * 6

        # A build that runs past its own limit fails, and says so: never "still preparing".
        config.CHANGE_INDEX_BUILD_STATEMENT_TIMEOUT_MS = 100
        service_mod._CHANGE_INDEXES.clear()
        gid, draft = await _draft(svc)
        with caplog.at_level(logging.WARNING, logger=service_mod.logger.name):
            assert await _asks(svc, gid, draft, 2) == ["ChangeListFailed"] * 2
        failed = [r.getMessage() for r in caplog.records if "failed after" in r.getMessage()]
        assert len(failed) == 2 and all("pg_sleep" in m and "ran past 100 ms" in m for m in failed), failed
        assert all(f"the change list of draft {draft.branch_id}" in m for m in failed), failed
    finally:
        config.CHANGE_INDEX_STATEMENT_TIMEOUT_MS, config.CHANGE_INDEX_BUILD_STATEMENT_TIMEOUT_MS = saved
        del svc._bounded_session
        service_mod._CHANGE_INDEXES.clear()


async def _waits_are_bounded() -> None:
    svc = GraphVersioningService()
    service_mod._CHANGE_INDEXES.clear()
    gid, draft = await _draft(svc)
    pr_id = await svc.open_draft_mr(graph_id=gid, branch_id=draft.branch_id, actor="u", title="Large")
    reads = {
        "tree": lambda: svc.diff_branch_summary(graph_id=gid, branch_id=draft.branch_id,
                                                containment_edge_types=CONT),
        "review": lambda: svc.diff_pr_summary(pr_id=pr_id, containment_edge_types=CONT),
        "decisions": lambda: svc.review_decision_summary(pr_id=pr_id, containment_edge_types=CONT),
        "decided": lambda: svc.review_change_entries(pr_id=pr_id, containment_edge_types=CONT),
    }
    build, gate = svc._build_draft_change_index, asyncio.Event()

    async def slow(*args, **kwargs):
        await gate.wait()
        return await build(*args, **kwargs)
    svc._build_draft_change_index = slow
    saved = config.DIFF_TREE_MAX_CHANGES, config.CHANGE_LIST_ANSWER_SECS
    config.DIFF_TREE_MAX_CHANGES, config.CHANGE_LIST_ANSWER_SECS = 2, 0.2
    try:
        for name, read in reads.items():
            with pytest.raises(ChangeListBusy):
                await asyncio.wait_for(read(), 5)             # not waiting for the build: told so
        gate.set()
        tree = await reads["tree"]()
        assert tree["tooLarge"] == {"changed": 5, "limit": 2}, tree
        assert (await reads["review"]())["tooLarge"]["changed"] == 5
        assert (await reads["decisions"]())["total"] == 5
        assert (await reads["decided"]())["total"] == 5
    finally:
        config.DIFF_TREE_MAX_CHANGES, config.CHANGE_LIST_ANSWER_SECS = saved
        del svc._build_draft_change_index
        service_mod._CHANGE_INDEXES.clear()


def test_change_list_build_limit_e2e(caplog):
    asyncio.run(_run(caplog))


def test_waits_for_a_large_drafts_list_are_bounded_e2e():
    asyncio.run(_waits_are_bounded())
