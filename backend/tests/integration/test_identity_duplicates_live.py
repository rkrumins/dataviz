"""LIVE FalkorDB: merging the duplicates a mapped node identity left behind.

Before writes stamped the nodes they address, a write keyed on ``urn`` made a
COPY beside an ORIGINAL that held only the mapped ``id``
(``backend/app/services/identity_duplicates.py``). Here, on a real engine, both
shapes — an original still unstamped, and one the identity stamp has since
reached — are found without a write, then folded in: one node per identity,
the copy's relationships on the original once each, nothing between the copies
kept, rollups gone with the copy, the original's own values kept and the
copy's extras carried. A group whose original is not clear is left alone, and a
second run finds nothing more to do.

Run:  RUN_FALKOR_LIVE=1 FALKORDB_HOST=localhost FALKORDB_PORT=6379 \\
      python -m pytest tests/integration/test_identity_duplicates_live.py -q
"""
from __future__ import annotations

import os
import uuid

import pytest

from backend.app.providers.falkordb_provider import FalkorDBProvider
from backend.app.services.identity_duplicates import (
    find_identity_duplicates,
    merge_identity_duplicates,
)

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_FALKOR_LIVE") != "1",
    reason="Set RUN_FALKOR_LIVE=1 (with FalkorDB reachable) to run the live merge test.",
)

#: ds1: the original holds only `id`; its copy (a projector's: entityId, gvHash) draws a keyed
#:      edge out, an id-less edge in, an edge to the original and a rollup cell.
#: ds2: the original was stamped since; its copy carries a keyed edge and a self-loop.
#: ds3: two entities hold the identity — which is the original is not clear.
#: n1 (a native urn, no id-holder) and z1 (a node whose own id differs) are no duplicates.
SEED = """
CREATE
 (o1:Dataset {id:'ds1', name:'orders', source:'erp'}),
 (d1:Dataset {urn:'ds1', id:'ds1', entityId:'ds1', displayName:'orders (copy)', gvHash:123,
              owner:'team-a'}),
 (c1:Column  {id:'c1', name:'order_id'}),
 (x:Dataset  {urn:'x1', id:'x1', urnSource:'id'}),
 (y:Dataset  {urn:'y1', id:'y1', urnSource:'id'}),
 (o2:Dataset {urn:'ds2', id:'ds2', urnSource:'id', name:'payments'}),
 (d2:Dataset {urn:'ds2', entityId:'ds2', note:'reviewed'}),
 (o3a:Dataset {id:'ds3'}), (o3b:Dataset {id:'ds3'}),
 (d3:Dataset {urn:'ds3', entityId:'ds3'}),
 (n:Dataset {urn:'n1'}),
 (z:Dataset {urn:'z1', id:'zz'}), (w:Dataset {id:'z1'}),
 (o1)-[:CONTAINS]->(c1),
 (d1)-[:FLOWS_TO {id:'e1', confidence:0.9}]->(x),
 (y)-[:FLOWS_TO]->(d1),
 (d1)-[:FLOWS_TO {id:'between'}]->(o1),
 (d1)-[:AGGREGATED {aggKey:'ds1|x1', weight:1}]->(x),
 (d2)-[:FLOWS_TO {id:'e2'}]->(x),
 (d2)-[:FLOWS_TO {id:'self'}]->(d2)
"""


@pytest.fixture()
async def provider():
    p = FalkorDBProvider(
        host=os.getenv("FALKORDB_HOST", "localhost"),
        port=int(os.getenv("FALKORDB_PORT", "6379")),
        graph_name=f"gvt_dupes_{uuid.uuid4().hex[:8]}",
        auth_enabled=False,
    )
    try:
        await p._ensure_connected()
    except Exception as exc:  # pragma: no cover - env-dependent
        pytest.skip(f"FalkorDB unreachable: {exc}")
    try:
        p.set_containment_edge_types(["CONTAINS"])
        p.set_node_identity("id", None)
        await p._graph.query(SEED)
        for label in ("Dataset", "Column"):                 # as ensure_indices makes them
            for prop in ("urn", "id"):
                await p._graph.query(f"CREATE INDEX FOR (n:{label}) ON (n.{prop})")
        yield p
    finally:
        try:
            await p._graph.delete()
        except Exception as exc:  # pragma: no cover - cleanup best effort
            print(f"WARNING: leaked test graph {p._graph_name!r} ({exc})")


async def _rows(p, cypher):
    return (await p._graph.query(cypher)).result_set


async def _shape(p):
    nodes = (await _rows(p, "MATCH (n) RETURN count(n)"))[0][0]
    edges = (await _rows(p, "MATCH ()-[r]->() RETURN count(r)"))[0][0]
    return nodes, edges


async def test_a_dry_run_finds_both_shapes_and_writes_nothing(provider):
    before = await _shape(provider)
    groups = await find_identity_duplicates(provider)
    assert await _shape(provider) == before
    found = {g.identity: g for g in groups}
    assert set(found) == {"ds1", "ds2", "ds3"}
    assert (found["ds1"].stamped, found["ds1"].reason) == (False, None)
    assert (found["ds2"].stamped, found["ds2"].reason) == (True, None)
    assert found["ds3"].reason and len(found["ds3"].originals) == 2
    [copy] = found["ds1"].details
    assert (copy["entityId"], copy["edges"], copy["rollups"]) == ("ds1", 3, 1)


async def test_a_merge_leaves_one_entity_holding_everything(provider):
    summary = await merge_identity_duplicates(provider, await find_identity_duplicates(provider))
    assert (summary["groups"], summary["skipped"], summary["deleted"]) == (2, 1, 2)

    # ds1: the original, stamped, its own values kept and the copy's extras carried.
    [[props]] = await _rows(provider, "MATCH (n:Dataset) WHERE n.id = 'ds1' OR n.urn = 'ds1' "
                                      "RETURN properties(n)")
    assert props["urn"] == "ds1" and props["urnSource"] == "id"
    assert (props["name"], props["source"]) == ("orders", "erp")
    assert (props["entityId"], props["owner"]) == ("ds1", "team-a")
    assert props["displayName"] == "orders"          # its own name, stamped — not the copy's
    assert "gvHash" not in props
    rels = sorted(tuple(r) for r in await _rows(
        provider, "MATCH (o:Dataset {urn:'ds1'})-[r]-(m) "
                  "RETURN type(r), startNode(r) = o, coalesce(m.urn, m.id), r.id"))
    assert rels == [("CONTAINS", True, "c1", None),
                    ("FLOWS_TO", False, "y1", None),           # the id-less one, moved
                    ("FLOWS_TO", True, "x1", "e1")]            # the keyed one, once; no rollup
    # ds2: one node, the copy's edge and its self-loop on it.
    [[props2]] = await _rows(provider, "MATCH (n:Dataset {urn:'ds2'}) RETURN properties(n)")
    assert (props2["name"], props2["note"], props2["entityId"]) == ("payments", "reviewed", "ds2")
    assert sorted(r[0] for r in await _rows(
        provider, "MATCH (:Dataset {urn:'ds2'})-[r:FLOWS_TO]->() RETURN r.id")) == ["e2", "self"]
    # ds3 untouched; the look-alikes untouched.
    assert (await _rows(provider, "MATCH (n:Dataset) WHERE n.id = 'ds3' OR n.urn = 'ds3' "
                                  "RETURN count(n)"))[0][0] == 3
    assert (await _rows(provider, "MATCH (n:Dataset) WHERE n.urn IN ['n1','z1'] OR n.id = 'z1' "
                                  "RETURN count(n)"))[0][0] == 3


async def test_a_second_run_finds_only_what_it_left_alone(provider):
    await merge_identity_duplicates(provider, await find_identity_duplicates(provider))
    again = await find_identity_duplicates(provider)
    assert [g.identity for g in again] == ["ds3"]
    assert (await merge_identity_duplicates(provider, again))["groups"] == 0


async def test_a_source_keyed_by_urn_has_nothing_to_merge(provider):
    provider.set_node_identity(None, None)
    assert await find_identity_duplicates(provider) == []
