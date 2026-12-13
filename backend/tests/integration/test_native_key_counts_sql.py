"""The native-key count read where the payloads are stored — needs Postgres.

A projection window admits a property key to FalkorDB's native storage by how many of its items
hold a native value under it (``_admit_native_keys``). For a committed version standing in for its
payload (``_Pending``) the count is taken in Postgres (``_native_key_counts_sql``), so it must be
the Python rule exactly: a scalar, or a flat list of scalars (``_is_native_value``), never a null,
and never one of a relationship's envelope names.
"""
import asyncio
import os
from collections import Counter

import pytest
from sqlalchemy import select

from backend.app.services.versioning import db, models
from backend.app.services.versioning.models import EdgeVersionORM, NodeVersionORM
from backend.app.services.versioning.projection import FalkorProjector, _Pending
from backend.app.services.versioning.service import GraphVersioningService

pytestmark = [pytest.mark.integration, pytest.mark.skipif(
    not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres to run")]

# Every shape a property value takes, and whether FalkorDB stores it natively.
_EVERY_SHAPE = {
    "s": "x", "n": 1, "f": 1.5, "b": True,         # scalars: native
    "flat": [1, "a", True], "empty": [],             # flat lists, the empty one too: native
    "nested": {"k": 1}, "nul": None,                 # an object, a null: not
    "withNull": [1, None], "withObject": [{"a": 1}], "deep": [[1]],   # lists of non-scalars: not
}


def _n(eid, **props):
    return {"op": "create", "entity_kind": "node", "entity_id": eid,
            "payload": {"urn": eid, "entityType": "Table", "displayName": eid,
                        **({"properties": props} if props else {})}}


def _e(eid, src, tgt, **props):
    return {"op": "create", "entity_kind": "edge", "entity_id": eid,
            "payload": {"edgeType": "FLOWS", "sourceEntityId": src, "targetEntityId": tgt,
                        **({"properties": props} if props else {})}}


def _run(case):
    async def go():
        await models.create_schema_and_partitions()
        try:
            await case(GraphVersioningService())
        finally:
            await db.dispose_engine()
    asyncio.run(go())


async def _versions(gid, orm):
    async with db.graphver_session() as s:
        return dict((await s.execute(select(orm.id, orm.payload).where(orm.graph_id == gid))).all())


def test_a_pending_payloads_native_keys_are_counted_in_postgres_as_in_python():
    async def case(svc):
        gid = (await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(),
                                      workspace_id="ws1", actor="alice"))["graph_id"]
        await svc.apply_ops(graph_id=gid, actor="alice", message="seed", ops=[
            _n("A", **_EVERY_SHAPE), _n("B", s="y", flat=[2], nested={"k": 2}), _n("C"),
            _e("E1", "A", "B", id="x", confidence=0.5, gvHash="h", properties="p", s="z",
               w=[2, 3], nested={}),
            _e("E2", "B", "C"),
        ])
        nodes, edges = await _versions(gid, NodeVersionORM), await _versions(gid, EdgeVersionORM)
        proj = FalkorProjector(graph_client_factory=lambda *_a, **_k: None)

        async def counted(kind, versions, *, edges=False):
            pending = [(_Pending((kind, gid, vid), ()),) for vid in versions]
            in_sql = await proj._native_key_counts(pending, at=0, edges=edges)
            in_python = await proj._native_key_counts(
                [(versions[vid],) for vid in versions], at=0, edges=edges)
            assert in_sql == in_python
            return in_sql

        assert await counted("node", nodes) == Counter(
            {"s": 2, "n": 1, "f": 1, "b": 1, "flat": 2, "empty": 1})
        # A relationship's envelope names stay in its bag, whatever their values.
        assert await counted("edge", edges, edges=True) == Counter({"s": 1, "w": 1})
        # Only the versions asked for are counted.
        b = next(vid for vid, p in nodes.items() if p["urn"] == "B")
        assert await counted("node", {b: nodes[b]}) == Counter({"s": 1, "flat": 1})
    _run(case)
