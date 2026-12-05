"""Export -> re-import round-trip (live Postgres): export IS a re-importable backup.

Seed graph A (2 nodes + a lineage edge), export it to an ndjson artifact, verify the artifact
carries the identity + qualified-name columns, then import that artifact into a FRESH graph B and
confirm B reconstructs the same nodes + edge on a draft — a faithful clone/restore driven entirely
by the exported file.

Then every format, and every scope an export takes:
- a draft, exported in each of the five formats, imported into a fresh graph, holds the same
  entities and relationships (CSV and TSV carry numbers and booleans as text, as documented);
- a past revision, a view, chosen entities with everything inside them, and some entity types,
  each exported as NDJSON and as CSV, import into a fresh graph as exactly that subset;
- each file imported back where it came from changes nothing.
"""
import asyncio
import json
import os
import shutil
import tempfile

import pytest

from backend.app.services.storage.object_store import LocalFsObjectStore
from backend.app.services.versioning import db, models
from backend.app.services.versioning.models import GraphORM
from backend.app.services.versioning.import_export.resolve import pointer_id
from backend.app.services.versioning.import_export.service import ImportExportService
from backend.app.services.versioning.service import GraphVersioningService


def _n(eid, urn, qname, dn):
    return {"op": "create", "entity_kind": "node", "entity_id": eid,
            "payload": {"urn": urn, "entityType": "Table", "displayName": dn, "qualifiedName": qname}}


def _e(eid, s, t):
    return {"op": "create", "entity_kind": "edge", "entity_id": eid,
            "payload": {"edgeType": "LINEAGE", "sourceEntityId": s, "targetEntityId": t}}


async def _drain(aiter):
    out = b""
    async for c in aiter:
        out += c
    return out


async def _run() -> None:
    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    A = await svc.create_graph(data_source_id="ds_A_" + os.urandom(4).hex(), workspace_id="ws1", actor="u")
    gA = A["graph_id"]
    await svc.apply_ops(graph_id=gA, actor="u", message="seed", ops=[
        _n("ent_A", "urn:A", "a", "A"), _n("ent_B", "urn:B", "b", "B"), _e("ev_1", "ent_A", "ent_B")])

    root = tempfile.mkdtemp(prefix="export-rt-")
    try:
        store = LocalFsObjectStore(root)
        ie = ImportExportService(versioning=svc, store=store)

        # ---- export A ----
        exp = await ie.create_export_job(
            workspace_id="ws1", data_source_id=A["graph_id"], graph_id=gA, actor="u",
            export_format="ndjson")
        summary = await ie.run_export(exp["job_id"])
        assert summary["nodes"] == 2 and summary["edges"] == 1 and summary["bytes"] > 0, summary

        # ---- the artifact carries identity + qualified names (re-importable) ----
        raw = (await _drain(store.open_stream(exp["result_uri"]))).decode()
        recs = [json.loads(l) for l in raw.splitlines() if l.strip()]
        nodes = [r for r in recs if r["kind"] == "node"]
        edges = [r for r in recs if r["kind"] == "edge"]
        assert {n["urn"] for n in nodes} == {"urn:A", "urn:B"}
        assert all("entity_id" in n and "qualifiedName" in n for n in nodes)
        assert edges[0]["sourceQualifiedName"] == "a" and edges[0]["targetQualifiedName"] == "b"

        # ---- clone: import the artifact into a FRESH graph B ----
        B = await svc.create_graph(data_source_id="ds_B_" + os.urandom(4).hex(), workspace_id="ws1", actor="u")
        gB = B["graph_id"]
        imp = await ie.create_import_job(
            workspace_id="ws1", data_source_id=B["graph_id"], graph_id=gB, actor="u",
            import_format="ndjson", source_uri=exp["result_uri"])
        s2 = await ie.run_import(imp["job_id"])
        assert s2 == {"new": 3, "updated": 0, "unchanged": 0, "deleted": 0, "invalid": 0}, s2

        # In another graph the export's ids (not urn:uuids, which it would keep) name nothing, and
        # its urns find nothing: the nodes are made anew, keeping their urns, under ids derived
        # from them — the same ids each time it is imported there.
        scope = await svc.identity_scope(gB)
        delta = await svc.branch_overlay_delta(graph_id=gB, branch_id=imp["branch_id"])
        assert {(n["urn"], n["entityId"]) for n in delta["nodesUpsert"]} == {
            ("urn:A", pointer_id(scope, "urn:A")), ("urn:B", pointer_id(scope, "urn:B"))}, delta
        assert len(delta["edgesUpsert"]) == 1 and delta["edgesUpsert"][0]["edgeType"] == "LINEAGE"
    finally:
        shutil.rmtree(root, ignore_errors=True)

    await db.dispose_engine()


@pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres")
def test_export_roundtrip_e2e():
    asyncio.run(_run())


def _node(eid, urn, typ, name, **props):
    return {"op": "create", "entity_kind": "node", "entity_id": eid,
            "payload": {"urn": urn, "entityType": typ, "displayName": name, "properties": props}}


def _edge(eid, src, tgt, typ, **props):
    return {"op": "create", "entity_kind": "edge", "entity_id": eid,
            "payload": {"edgeType": typ, "sourceEntityId": src, "targetEntityId": tgt, "properties": props}}


#: Published: a domain holding two tables, a column in one, lineage between them; values of every
#: kind a property holds.
_MAIN = [
    _node("d1", "urn:rt:d1", "Domain", "Sales", owner="team-a"),
    _node("t1", "urn:rt:t1", "Table", "orders", rows=100, pii=True, ratio=2.5, tags=["a", "b"],
          meta={"x": 1}),
    _node("t2", "urn:rt:t2", "Table", "customers", rows=7),
    _node("c1", "urn:rt:c1", "Column", "id"),
    _edge("e1", "d1", "t1", "CONTAINS"), _edge("e2", "d1", "t2", "CONTAINS"),
    _edge("e3", "t1", "c1", "CONTAINS"), _edge("e4", "t1", "t2", "LINEAGE", sql="select *"),
]
#: A draft over it: a rename, a table outside the domain, lineage to it.
_DRAFT = [
    {"op": "update", "entity_kind": "node", "entity_id": "t2", "payload": {"displayName": "customers v2"}},
    _node("t3", "urn:rt:t3", "Table", "invoices", rows=3),
    _edge("e5", "t2", "t3", "LINEAGE"),
]
_VIEW = {"assigned_urns": ["urn:rt:t1"], "inherit_urns": ["urn:rt:t1"], "containment_types": ["CONTAINS"]}


async def _state(svc, gid, bid, seq=None):
    """Nodes by urn as ``(type, name, properties)``; relationships by ``(source urn, target urn,
    type)`` as their properties."""
    st = await svc.materialize_state(graph_id=gid, branch_id=bid, as_of_seq=seq)
    urn = {eid: n.get("urn") for eid, n in st["nodes"].items()}
    nodes = {n["urn"]: (n.get("entityType"), n.get("displayName"), n.get("properties") or {})
             for n in st["nodes"].values()}
    edges = {(urn[e.get("sourceEntityId") or e.get("source_entity_id")],
              urn[e.get("targetEntityId") or e.get("target_entity_id")], e.get("edgeType")):
             e.get("properties") or {} for e in st["edges"].values()}
    return nodes, edges


def _only(state, urns):
    nodes, edges = state
    return ({u: v for u, v in nodes.items() if u in urns},
            {k: v for k, v in edges.items() if k[0] in urns and k[1] in urns})


def _as_text(state):
    """CSV and TSV carry numbers and booleans as text (08-import-export.md, Lossless round-trip)."""
    flat = lambda props: {k: str(v) if isinstance(v, (bool, int, float)) else v  # noqa: E731
                          for k, v in props.items()}
    nodes, edges = state
    return ({u: (t, n, flat(p)) for u, (t, n, p) in nodes.items()}, {k: flat(p) for k, p in edges.items()})


async def _scoped(fmt: str, scope: str) -> None:
    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    dsA = "ds_A_" + os.urandom(4).hex()
    gA = (await svc.create_graph(data_source_id=dsA, workspace_id="ws1", actor="u"))["graph_id"]
    main = await svc.main_branch_id(gA)
    await svc.apply_ops(graph_id=gA, actor="u", message="seed", ops=_MAIN)
    async with db.graphver_session() as s:
        seeded = (await s.get(GraphORM, gA)).main_head_commit_seq
    # Published moves on after the revision a past-revision export reads.
    await svc.apply_ops(graph_id=gA, actor="u", message="later", ops=[
        {"op": "update", "entity_kind": "node", "entity_id": "d1", "payload": {"displayName": "Sales 2"}},
        _node("t9", "urn:rt:t9", "Table", "later")])
    draft = await svc.open_draft(graph_id=gA, owner="u")
    await svc.apply_ops(graph_id=gA, branch_id=draft, actor="u", ops=_DRAFT)

    async def view_scope(_ws, _ds, view_id, _branch):
        return _VIEW if view_id == "v1" else None

    root = tempfile.mkdtemp(prefix="export-rt-")
    try:
        store = LocalFsObjectStore(root)
        ie = ImportExportService(versioning=svc, store=store, scope_resolver=view_scope)
        on_draft = await _state(svc, gA, draft)
        args, back = {"branch_id": draft}, draft
        if scope == "draft":
            want = on_draft
        elif scope == "as_of":
            args, back = {"as_of_seq": seeded}, None
            want = await _state(svc, gA, main, seeded)
        elif scope == "view":
            args["scope_view_id"] = "v1"
            want = _only(on_draft, {"urn:rt:t1", "urn:rt:c1"})
        elif scope == "ids_with_children":
            args.update(select_ids=["urn:rt:d1"], select_children={"CONTAINS": False})
            want = _only(on_draft, {"urn:rt:d1", "urn:rt:t1", "urn:rt:t2", "urn:rt:c1"})
        else:
            args["select_types"] = ["Table"]
            want = _only(on_draft, {u for u, (typ, _n, _p) in on_draft[0].items() if typ == "Table"})
        exp = await ie.create_export_job(workspace_id="ws1", data_source_id=dsA, graph_id=gA,
                                         actor="u", export_format=fmt, **args)
        summary = await ie.run_export(exp["job_id"])
        assert (summary["nodes"], summary["edges"]) == (len(want[0]), len(want[1])), summary

        # Into a fresh graph: the same entities and relationships.
        dsB = "ds_B_" + os.urandom(4).hex()
        gB = (await svc.create_graph(data_source_id=dsB, workspace_id="ws1", actor="u"))["graph_id"]
        imp = await ie.create_import_job(workspace_id="ws1", data_source_id=dsB, graph_id=gB, actor="u",
                                         import_format=fmt, source_uri=exp["result_uri"])
        got = await ie.run_import(imp["job_id"])
        assert got["new"] == len(want[0]) + len(want[1]) and got["invalid"] == 0, got
        assert await _state(svc, gB, imp["branch_id"]) == (_as_text(want) if fmt in ("csv", "tsv") else want)

        # Back where it came from: nothing changes.
        if back:
            again = await ie.create_import_job(workspace_id="ws1", data_source_id=dsA, graph_id=gA,
                                               actor="u", import_format=fmt, source_uri=exp["result_uri"],
                                               branch_id=back)
            got = await ie.run_import(again["job_id"])
            assert got == {"new": 0, "updated": 0, "unchanged": len(want[0]) + len(want[1]),
                           "deleted": 0, "invalid": 0}, got
    finally:
        shutil.rmtree(root, ignore_errors=True)
        await db.dispose_engine()


@pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres")
@pytest.mark.parametrize("fmt", ["ndjson", "json", "csv", "tsv", "xlsx"])
def test_a_draft_exported_in_each_format_imports_as_it_was(fmt):
    asyncio.run(_scoped(fmt, "draft"))


@pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres")
@pytest.mark.parametrize("scope", ["as_of", "view", "ids_with_children", "types"])
@pytest.mark.parametrize("fmt", ["ndjson", "csv"])
def test_a_scoped_export_imports_as_that_subset(fmt, scope):
    asyncio.run(_scoped(fmt, scope))


if __name__ == "__main__":
    asyncio.run(_run())
    print("export -> re-import round-trip e2e: OK")
