"""A key a newer build wrote, with the Graph board's helpers, projected by this build — LIVE.

Newer builds keep the board's helpers on the entity nodes of a key the platform owns (``gxCc``,
``gxPc``, ``gxGen``, ``gxAlt``) and one stamp node (``_GVHelperMeta``) saying whether readers may
trust them. A deployment that goes back to this build finds them there. On Postgres and a real
FalkorDB, such a key:

1. publishes: the verify counts what Postgres holds, the stamp left out;
2. keeps the helpers on every node a window writes, while a user property the payload no longer
   has is removed, as ever;
3. has its stamp marked dirty, so the newer build, back again, counts live and writes the helpers
   whole before it trusts them;
4. after a full rebuild, still holds the stamp (bookkeeping, not an urn-less stray) and the
   helpers, and the stamp is marked again.

Run inside the dev backend container:
  GRAPHVER_E2E=1 python -m pytest backend/tests/integration/test_board_helpers_tolerated_live.py
"""
import asyncio
import os

import pytest

from backend.app.services.versioning import db as gvdb
from backend.app.services.versioning.models import ProjectionStateORM
from backend.app.services.versioning.projection import (
    FalkorProjector,
    make_falkor_graph_factory,
)
from backend.app.services.versioning.reconcile import falkor_counts
from backend.app.services.versioning.service import GraphVersioningService
from backend.common.derived_artifacts import HELPER_META_LABEL, HELPER_NODE_KEYS
from backend.common.property_patch import PROP_DELETE

CONT, LIN = ["CONTAINS"], ["TRANSFORMS"]

#: What a newer build leaves on the key: the helpers on every entity node, and a stamp that
#: readers trust (ready, clean).
_AS_A_NEWER_BUILD_LEFT_IT = (
    "MATCH (n) WHERE n.urn IS NOT NULL SET n.gxCc = 0, n.gxPc = 0, n.gxGen = 7, n.gxAlt = 'x'",
    (f"CREATE (:{HELPER_META_LABEL} {{gxVersion: 2, gxDigest: 'd', gxEpoch: 'e', gxReady: true, "
     "gxDirty: false, gxAt: 0})"),
)


async def _edge_types(_svc, _graph_id):
    return (CONT, LIN)


def _node(urn, etype, **props):
    payload = {"urn": urn, "entityType": etype, "displayName": urn.rsplit(":", 1)[-1]}
    if props:
        payload["properties"] = props
    return {"op": "create", "entity_kind": "node", "entity_id": urn, "payload": payload}


def _edge(eid, src, tgt):
    return {"op": "create", "entity_kind": "edge", "entity_id": eid,
            "payload": {"edgeType": "CONTAINS", "sourceEntityId": src, "targetEntityId": tgt}}


async def _rows(client, cypher, params=None):
    res = await client.query(cypher, params or {})
    return res.result_set or []


async def _stamp(client):
    return await _rows(client, f"MATCH (m:{HELPER_META_LABEL}) RETURN m.gxReady, m.gxDirty")


async def _keys(client, urn):
    [[keys]] = await _rows(client, "MATCH (n {urn: $u}) RETURN keys(n)", {"u": urn})
    return set(keys)


async def _run() -> None:
    svc = GraphVersioningService()
    sfx = os.urandom(3).hex()
    name = f"gvt_hlp_{sfx}"                              # gvt_ prefix → session cleanup covers it
    gid = (await svc.create_graph(data_source_id="ds_hlp_" + sfx, workspace_id="ws_hlp",
                                  actor="bot", falkor_graph_name=name,
                                  owns_falkor_graph=True))["graph_id"]
    factory = make_falkor_graph_factory()
    proj = FalkorProjector(factory, edge_types_resolver=_edge_types)
    client = factory(name)
    if asyncio.iscoroutine(client):
        client = await client
    D, TA, TB, TC = (f"urn:t:{x}_{sfx}" for x in ("dom", "tabA", "tabB", "tabC"))

    async def publish(ops):
        await svc.apply_ops(graph_id=gid, actor="bot", containment_edge_types=CONT, ops=ops)
        return await proj.project_graph(gid)

    try:
        first = await publish([_node(D, "domain"), _node(TA, "table", owner="ana"),
                               _node(TB, "table"), _edge("dta", D, TA), _edge("dtb", D, TB)])
        assert first.get("verify_error") is None, first
        for cypher in _AS_A_NEWER_BUILD_LEFT_IT:
            await client.query(cypher)
        assert await falkor_counts(client) == (3, 2), "the stamp is bookkeeping, not an entity"

        # ── 1–3. a window: TA renamed and its owner gone, TC made under D ──────────────
        out = await publish([
            {"op": "update", "entity_kind": "node", "entity_id": TA,
             "payload": {"displayName": "renamed", "properties": {"owner": PROP_DELETE}}},
            _node(TC, "table"), _edge("dtc", D, TC)])
        assert out.get("verify_error") is None and out["projected"] > first["projected"], out
        assert await falkor_counts(client) == (4, 3)
        assert await _stamp(client) == [[True, True]], "marked dirty, and never removed"
        held = await _keys(client, TA)
        assert set(HELPER_NODE_KEYS) <= held, ", ".join(sorted(held))
        assert "owner" not in held, ", ".join(sorted(held))
        assert await _rows(client, "MATCH (n {urn: $u}) RETURN n.displayName",
                           {"u": TA}) == [["renamed"]]

        # ── 4. a full rebuild ──────────────────────────────────────────────────────────
        await client.query(f"MATCH (m:{HELPER_META_LABEL}) SET m.gxDirty = false")
        async with gvdb.graphver_session() as s, s.begin():
            (await s.get(ProjectionStateORM, gid)).projected_commit_seq = 0
        again = await proj.project_graph(gid)
        assert again.get("verify_error") is None and again["projected"] == out["projected"], again
        assert await _stamp(client) == [[True, True]], "a full pass keeps the stamp and marks it"
        assert set(HELPER_NODE_KEYS) <= await _keys(client, TB)
        assert await falkor_counts(client) == (4, 3)
        print("BOARD-HELPERS-TOLERATED-LIVE OK")
    finally:
        try:
            await client.delete()
        except Exception:
            pass
        async with gvdb.graphver_session() as s:
            ps = await s.get(ProjectionStateORM, gid)
            if ps is not None:
                ps.falkor_graph_name = None              # unpin → the worker never re-projects it


@pytest.mark.skipif(os.getenv("GRAPHVER_E2E") != "1", reason="needs Postgres+FalkorDB (set GRAPHVER_E2E=1)")
def test_a_key_holding_the_boards_helpers_is_projected_safely():
    asyncio.run(_run())


if __name__ == "__main__":
    asyncio.run(_run())
