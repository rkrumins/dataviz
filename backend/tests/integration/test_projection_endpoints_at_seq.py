"""A pass pinned at a seq keys a relationship's ends as main had them there — needs a live Postgres.

A seed, a rebuild or a heal of a graph too large to hold writes main as of one seq a page at a time
(``_reconcile_streamed``), each relationship keyed by its ends' urn and label at that seq
(``FalkorProjector._prefetch_endpoints``). An end whose head on main is at or before the seq is
read from that head's version, by id; only one main changed since, or one with no urn there, is
read from the log, whose ``DISTINCT ON`` reads every version the node ever had on main. Both give
what the log alone gave: here for a node left alone, one re-keyed, one retyped and one deleted
after the seq, one deleted before it, and one that never had a urn.
"""
import asyncio
import os

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from backend.app.services.versioning import db, models
from backend.app.services.versioning.models import BranchORM, GraphORM, NodeVersionORM
from backend.app.services.versioning.projection import FalkorProjector
from backend.app.services.versioning.service import GraphVersioningService

pytestmark = pytest.mark.integration


def _node(eid, op="create", **payload):
    return {"op": op, "entity_kind": "node", "entity_id": eid,
            "payload": {"entityType": "Table", "displayName": eid, **payload}}


def _delete(eid):
    return {"op": "delete", "entity_kind": "node", "entity_id": eid, "payload": None}


class _Recording:
    """The session, recording the SQL of each statement it runs."""

    def __init__(self, s):
        self.s, self.sql = s, []

    async def execute(self, stmt, *args, **kwargs):
        self.sql.append(str(stmt.compile(dialect=postgresql.dialect())))
        return await self.s.execute(stmt, *args, **kwargs)


async def _log_answer(s, gid, main_id, eid, seq):
    """What the log alone says: the newest version on main at ``seq`` that has a urn."""
    row = (await s.execute(
        select(NodeVersionORM.urn, NodeVersionORM.entity_type).where(
            NodeVersionORM.graph_id == gid, NodeVersionORM.branch_id == main_id,
            NodeVersionORM.entity_id == eid, NodeVersionORM.urn.is_not(None),
            NodeVersionORM.commit_seq <= seq)
        .order_by(NodeVersionORM.commit_seq.desc(), NodeVersionORM.created_at.desc()).limit(1))).first()
    return (str(row[0]), str(row[1] or "Entity")) if row and row[0] else None


async def _run() -> None:
    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    gid = (await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws1",
                                  actor="u"))["graph_id"]
    keep, rekey, retype, late, gone, bare = "KEEP", "REKEY", "RETYPE", "LATE", "GONE", "BARE"
    await svc.apply_ops(graph_id=gid, actor="u", message="seed", ops=[
        _node(keep, urn="urn:t:keep"), _node(rekey, urn="urn:t:old"), _node(retype, urn="urn:t:rt"),
        _node(late, urn="urn:t:late"), _node(gone, urn="urn:t:gone"), _node(bare)])
    await svc.apply_ops(graph_id=gid, actor="u", message="before the pass", ops=[
        _node(keep, op="update", urn="urn:t:keep", displayName="kept"), _delete(gone)])
    async with db.graphver_session() as s:
        main_id = (await s.execute(select(BranchORM.id).where(
            BranchORM.graph_id == gid, BranchORM.kind == "main"))).scalar_one()
        seq = (await s.get(GraphORM, gid)).main_head_commit_seq
    await svc.apply_ops(graph_id=gid, actor="u", message="after the pass's seq", ops=[
        _node(rekey, op="update", urn="urn:t:new"),
        _node(retype, op="update", urn="urn:t:rt", entityType="View"), _delete(late)])

    proj = FalkorProjector(graph_client_factory=lambda *a, **k: None, session_factory=db.graphver_session)
    ids = [keep, rekey, retype, late, gone, bare]
    async with db.graphver_session() as s:
        graph = await s.get(GraphORM, gid)
        expect = {e: a for e in ids if (a := await _log_answer(s, gid, main_id, e, seq)) is not None}
        assert expect == {keep: ("urn:t:keep", "Table"), rekey: ("urn:t:old", "Table"),
                          retype: ("urn:t:rt", "Table"), late: ("urn:t:late", "Table"),
                          gone: ("urn:t:gone", "Table")}, expect

        urn_of, label_of = {}, {}
        await proj._prefetch_endpoints(s, graph, main_id, ids, urn_of, label_of, at_seq=seq)
        assert {e: (urn_of[e], label_of[e]) for e in urn_of} == expect, (urn_of, label_of)

        # An end main has not changed since the seq never reaches the log.
        rec, urn_of, label_of = _Recording(s), {}, {}
        await proj._prefetch_endpoints(rec, graph, main_id, [keep], urn_of, label_of, at_seq=seq)
        assert (urn_of, label_of) == ({keep: "urn:t:keep"}, {keep: "Table"})
        assert not [q for q in rec.sql if "DISTINCT ON" in q], rec.sql
    await db.dispose_engine()


@pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres")
def test_endpoints_at_seq_match_the_log():
    asyncio.run(_run())
