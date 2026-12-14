"""Edges on imports into a versioned external graph — containment and lineage, FalkorDB + Postgres.

The workflow: an external FalkorDB graph is turned into a versioned one (the enable), then NDJSON
imports add/update it or replace it, run after run, by ``prop.Internal/my_identifier`` — an edge's
ends named by the file's own node ids, by the property's values or by ``source.<name>`` — or by
``urn``. An edge row carries no properties and no id of its own: its type and its two ends, a
containment parent -> child and a lineage edge alike, while the graph's edges hold properties (and
ids) the file never gives.

Each case pins the rows' outcomes and the graph after; that the same file again writes nothing;
and that after a publish FalkorDB holds exactly the links history holds:

* the graph's own hierarchy and lineage, imported back: nothing refused, nothing written, and every
  edge keeps its id and the properties no row gives;
* a child under another parent than the graph's is moved there; the same parent by another
  containment type leaves one link, of the file's type; a child holding two links (the enable
  kept both) keeps the one the file names;
* two rows placing one child in two places: the later is refused, naming the earlier; the same
  row twice is one placement;
* a restructure that passes through a loop on its way (a row before the row that frees it; a
  replace inverting two levels, the link that closed the loop left out) lands, the rows held back
  retried once the others are in — and resumed there by the next worker when one stops in that
  retry; the same inversion as an add/update keeps that link, and is refused, naming the loop; a
  loop the whole file makes is refused, naming it;
* ``BELONGS_TO`` (child -> parent) children are judged by their direction, and a delete of their
  parent takes them;
* parallel lineage edges (two ids, one triple): a row matches the same one every run, and a
  replace keeps exactly that one;
* an edges-only file names its ends by the property's values;
* a move the ontology forbids is refused with its reason, and the child stays where it was; a
  replace that leaves a child its type needs a parent for without one says so.

Windows of three rows make every case cross a window.

Needs Postgres (``GRAPHVER_E2E=1``) and FalkorDB:
  GRAPHVER_E2E=1 RUN_FALKOR_LIVE=1 FALKORDB_HOST=localhost FALKORDB_PORT=6379 \\
    python -m pytest -q tests/integration/test_import_edge_structure.py
"""
import json
import os
import shutil
import tempfile
from collections import Counter
from dataclasses import dataclass
from typing import Any, Dict, List, Tuple

import pytest
from falkordb.asyncio import FalkorDB
from redis.asyncio import ConnectionPool
from sqlalchemy import select

from backend.app.services.node_identity import ResolvedNodeIdentity
from backend.app.services.storage.object_store import LocalFsObjectStore, storage_key
from backend.app.services.versioning import config, db, models
from backend.app.services.versioning.bootstrap_worker import BootstrapRunner, create_bootstrap_job
from backend.app.services.versioning.import_export.import_worker import ImportWorker, lease_job
from backend.app.services.versioning.import_export.resolve import (
    edge_pointer_id,
    key_pointer_id,
    pointer_id,
)
from backend.app.services.versioning.import_export.service import ImportExportService
from backend.app.services.versioning.job_lease import Lease
from backend.app.services.versioning.models import EdgeVersionORM, ImportRowORM, JobORM
from backend.app.services.versioning.ontology import EdgeRule, EntityRule, OntologyRules
from backend.app.services.versioning.projection import FalkorProjector
from backend.app.services.versioning.service import GraphVersioningService, OntologyViolation

pytestmark = [pytest.mark.integration, pytest.mark.skipif(
    not os.getenv("GRAPHVER_E2E") or os.getenv("RUN_FALKOR_LIVE") != "1",
    reason="set GRAPHVER_E2E=1 and RUN_FALKOR_LIVE=1 with FalkorDB reachable")]

WS = "ws_edges"
ID = "Internal/my_identifier"
BY_PROP = f"prop.{ID}"
CONTAINMENT = ["CONTAINS", "BELONGS_TO"]
ONTOLOGY = {"node_types": ["Domain", "Schema", "Table"],
            "edge_types": ["CONTAINS", "BELONGS_TO", "FLOWS_TO"], "containment": CONTAINMENT}

#: The external graph's nodes: name -> (label, its value of Internal/my_identifier). The source
#: keys each by ``urn:<name>``, which the enable makes its id.
NODES = {"d1": ("Domain", "D1"), "s1": ("Schema", "S1"), "s2": ("Schema", "S2"),
         "t1": ("Table", "T1"), "t2": ("Table", "T2"), "t3": ("Table", "T3")}
#: Its relationships (containment parent -> child), each with the id and the properties the source
#: keeps on it — which no row of a file gives.
HIERARCHY = [("d1", "CONTAINS", "s1", {"id": "c1"}), ("d1", "CONTAINS", "s2", {"id": "c2"}),
             ("s1", "CONTAINS", "t1", {"id": "c3", "since": "2020"}),
             ("s1", "CONTAINS", "t2", {"id": "c4"}), ("s2", "CONTAINS", "t3", {"id": "c5"})]
LINEAGE = [("t1", "FLOWS_TO", "t2", {"id": "l1", "job": "etl"}), ("t2", "FLOWS_TO", "t3", {"id": "l2"})]
#: How a file names an edge's ends: the file's own node ids, the property's values in
#: ``source_entity_id``, ``source.<name>``, or (by urn) the urn in ``source_entity_id``.
ENDS = ("file_id", "value", "keys", "urn")


async def _ontology(_ws, _ds):
    return ONTOLOGY


async def _identity(_ws, _ds):
    return ResolvedNodeIdentity()


# ── the external graph, and turning it into a versioned one ───────────────────────────────────

@dataclass
class World:
    client: Any
    svc: GraphVersioningService
    ie: ImportExportService
    ds: str
    gid: str
    scope: str
    labels: Dict[str, str]


async def _external(client, nodes, rels) -> None:
    for name, (label, value) in nodes.items():
        await client.query(f"CREATE (n:{label}) SET n = $p",
                           {"p": {"urn": f"urn:{name}", "displayName": name, ID: value}})
    for label in sorted({label for label, _v in nodes.values()}):
        await client.query(f"CREATE INDEX FOR (n:{label}) ON (n.urn)")
    for a, rel, b, props in rels:
        await client.query(f"MATCH (a {{urn: $a}}), (b {{urn: $b}}) CREATE (a)-[r:{rel}]->(b) SET r = $p",
                           {"a": f"urn:{a}", "b": f"urn:{b}", "p": props})


async def _take(job_id) -> Lease:
    async with db.graphver_session() as s:
        job = await s.get(JobORM, job_id)
        job.retry_count += 1
        job.status = "running"
        job.updated_at = models._now()
        return Lease(job_id=job.id, job_type=job.job_type, epoch=job.retry_count,
                     workspace_id=job.workspace_id, graph_id=job.graph_id)


@pytest.fixture(autouse=True)
def _small_windows(monkeypatch):
    monkeypatch.setattr(config, "BOOTSTRAP_SCAN_WIDTH", 3)
    monkeypatch.setattr(config, "BOOTSTRAP_BACKFILL_PAUSE_MS", 0)
    monkeypatch.setattr(config, "IMPORT_COMMIT_WINDOW", 3)


@pytest.fixture
async def make_world():
    """``await make_world(rels, nodes)``: an external graph of ``nodes`` and ``rels`` on FalkorDB,
    enabled (versioned in place), with an import service on it. Its graphs are deleted after."""
    pool = ConnectionPool(host=os.getenv("FALKORDB_HOST", "localhost"),
                          port=int(os.getenv("FALKORDB_PORT", "6379")), max_connections=4)
    handle, made = FalkorDB(connection_pool=pool), []
    root = tempfile.mkdtemp(prefix="import-edges-")

    async def make(rels=HIERARCHY + LINEAGE, nodes=NODES) -> World:
        client = handle.select_graph("gvt_edges_" + os.urandom(4).hex())
        made.append(client)
        await _external(client, nodes, rels)
        await models.create_schema_and_partitions()
        ds = "ds_edges_" + os.urandom(4).hex()
        res = await create_bootstrap_job(data_source_id=ds, workspace_id=WS, actor="alice",
                                         falkor_graph_name=client.name, falkor_provider=None)
        out = await BootstrapRunner(lambda _n, _p=None: client).run_job(await _take(res["job_id"]))
        assert out["status"] == "completed", out
        svc = GraphVersioningService()
        ie = ImportExportService(versioning=svc, store=LocalFsObjectStore(root),
                                 ontology_resolver=_ontology, identity_resolver=_identity)
        return World(client, svc, ie, ds, res["graph_id"], await svc.identity_scope(res["graph_id"]),
                     {n: label for n, (label, _v) in nodes.items()})

    try:
        yield make
    finally:
        for g in made:
            try:
                await g.delete()
            except Exception:                              # never created: nothing to delete
                pass
        await pool.disconnect()
        shutil.rmtree(root, ignore_errors=True)
        await db.dispose_engine()
        from backend.app.db.engine import close_db
        await close_db()


# ── the file ──────────────────────────────────────────────────────────────────────────────────

def _identifier(ends: str) -> str:
    return "urn" if ends == "urn" else BY_PROP


def _value(name: str) -> str:
    return name.upper()                                   # as NODES gives it: d1 -> D1


def _node(w: World, name: str, ends: str, **extra) -> dict:
    row = {"kind": "node", "entityType": w.labels.get(name, "Table"), "displayName": name, **extra}
    if ends == "urn":
        row["urn"] = f"urn:{name}"
        return row
    row[f"prop.{ID}"] = _value(name)
    if ends == "file_id":
        row["entity_id"] = f"n-{name}"
    elif ends == "value":
        row["entity_id"] = _value(name)
    return row


def _edge(a: str, rel: str, b: str, ends: str) -> dict:
    """An edge row as the file gives it: its type and its two ends — no properties, no id."""
    row = {"kind": "edge", "edgeType": rel}
    for end, name in (("source", a), ("target", b)):
        if ends == "file_id":
            row[f"{end}_entity_id"] = f"n-{name}"
        elif ends == "value":
            row[f"{end}_entity_id"] = _value(name)
        elif ends == "keys":
            row[f"{end}.{ID}"] = _value(name)
        else:                                             # urn: the node's id, which is its urn
            row[f"{end}_entity_id"] = f"urn:{name}"
    return row


def _bare(rels, bare: bool):
    """The source's relationships — with no id and no property at all when ``bare``."""
    return [(a, t, b, {} if bare else p) for a, t, b, p in rels]


def _file(w: World, ends: str, rels, nodes=None) -> List[dict]:
    names = list(w.labels) if nodes is None else nodes
    return [_node(w, n, ends) for n in names] + [_edge(a, rel, b, ends) for a, rel, b, *_p in rels]


# ── running it ───────────────────────────────────────────────────────────────────────────────

async def _create(w: World, lines, *, mode: str, ends: str = "file_id") -> str:
    """The file uploaded, and an import job of it made: its id."""
    key = storage_key(WS, w.gid, "job", f"{os.urandom(3).hex()}.ndjson")
    body = ("\n".join(json.dumps(x) for x in lines) + "\n").encode()

    async def _one():
        yield body
    await w.ie.store.put_stream(key, _one())
    job = await w.ie.create_import_job(workspace_id=WS, data_source_id=w.ds, graph_id=w.gid,
                                       actor="u", import_format="ndjson", source_uri=key,
                                       reconcile_mode=mode, identifier=_identifier(ends))
    return job["job_id"]


async def _run(w: World, job_id: str) -> dict:
    """The job run as the transfer lane runs it (a refused replace fails its job): the job."""
    await w.ie._run_safe(job_id, await lease_job(job_id), w.ie.run_import)
    return await w.ie.get_job(job_id)


async def _import(w: World, lines, *, mode: str, ends: str = "file_id") -> dict:
    return await _run(w, await _create(w, lines, mode=mode, ends=ends))


def _wrote(job) -> Tuple[int, int, int]:
    s = job.get("summary") or {}
    return s.get("new", 0), s.get("updated", 0), s.get("deleted", 0)


def _structure(job) -> Dict[str, int]:
    """What the job's summary counts of the edge rows' effect on the graph's structure."""
    s = job.get("summary") or {}
    return {k: s[k] for k in ("moved", "linksRemoved", "parallelCopies", "heldBack", "landedOnRetry")
            if k in s}


async def _rows(job) -> List[Any]:
    async with db.graphver_session() as s:
        return (await s.execute(
            select(ImportRowORM.row_index, ImportRowORM.kind, ImportRowORM.resolved_op,
                   ImportRowORM.code, ImportRowORM.matched_entity_id, ImportRowORM.reasons)
            .where(ImportRowORM.job_id == job["jobId"]).order_by(ImportRowORM.row_index))).all()


def _refused(rows) -> Dict[int, Tuple[str, List[str]]]:
    return {r.row_index: (r.code, r.reasons) for r in rows if r.resolved_op == "invalid"}


async def _publish(w: World, job, ontology_rules=None) -> None:
    """Publish the import's draft as the publish route does — with the ontology's containment
    types — and project main into the source graph, whose verify is clean."""
    assert job["status"] == "completed", (job["status"], job["summary"])
    if not any(_wrote(job)):
        return
    await w.svc.publish(graph_id=w.gid, branch_id=job["branchId"], actor="u", message="import",
                        containment_edge_types=CONTAINMENT, ontology_rules=ontology_rules)
    res = await FalkorProjector(lambda _n, _p=None: w.client).project_graph(w.gid)
    assert res.get("verify_error") is None, res


async def _links(w: World) -> Dict[str, Tuple[str, str, str]]:
    """Main's live edges: ``{edge id: (source, TYPE, target)}``."""
    main = await w.svc.main_branch_id(w.gid)
    async with db.graphver_session() as s:
        rows = (await s.execute(
            select(EdgeVersionORM.entity_id, EdgeVersionORM.op, EdgeVersionORM.source_entity_id,
                   EdgeVersionORM.edge_type, EdgeVersionORM.target_entity_id)
            .where(EdgeVersionORM.graph_id == w.gid, EdgeVersionORM.branch_id == main)
            .order_by(EdgeVersionORM.commit_seq))).all()
    last: Dict[str, tuple] = {}
    for eid, op, src, etype, tgt in rows:
        was = last.get(eid)
        last[eid] = (op, src, str(etype or (was[2] if was else "")).upper(), tgt)
    return {eid: (src, t, tgt) for eid, (op, src, t, tgt) in last.items() if op != "delete"}


async def _edge_props(w: World) -> Counter:
    """The source graph's relationships, each with every property it holds."""
    rows = (await w.client.query("MATCH (a)-[r]->(b) RETURN a.urn, type(r), b.urn, properties(r)")
            ).result_set or []
    return Counter((a, t, b, json.dumps(props, sort_keys=True)) for a, t, b, props in rows)


async def _projected(w: World) -> None:
    """FalkorDB holds exactly the links history holds."""
    rows = (await w.client.query("MATCH (a)-[r]->(b) WHERE type(r) <> 'AGGREGATED' "
                                 "RETURN a.urn, type(r), b.urn")).result_set or []
    assert Counter((a, t.upper(), b) for a, t, b in rows) == Counter((await _links(w)).values())


def _placed(links) -> Dict[str, List[Tuple[str, str, str]]]:
    """Each child's containment links, by direction: ``{child: [(parent, TYPE, edge id)]}``."""
    out: Dict[str, list] = {}
    for eid, (src, t, tgt) in links.items():
        if t == "CONTAINS":
            out.setdefault(tgt, []).append((src, t, eid))
        elif t == "BELONGS_TO":
            out.setdefault(src, []).append((tgt, t, eid))
    return {child: sorted(v) for child, v in out.items()}


def _new_link(w: World, parent: str, rel: str, child: str) -> Tuple[str, str, str]:
    """``(parent, TYPE, id)``: a link an import makes, under the id it derives for its triple."""
    src, tgt = (child, parent) if rel == "BELONGS_TO" else (parent, child)
    return parent, rel, edge_pointer_id(w.scope, src, tgt, rel)


def _nid(w: World, name: str, ends: str = "file_id") -> str:
    """A node's id in history: the enable's (its urn), else the one an import derived for it."""
    if name in w.labels:
        return f"urn:{name}"
    if ends == "urn":
        return pointer_id(w.scope, f"urn:{name}")
    return key_pointer_id(w.scope, ID, _value(name))


async def _same_again(w: World, lines, *, mode: str, ends: str = "file_id") -> None:
    """The same file again: nothing refused, nothing written, the graph as it was."""
    before = await _links(w)
    job = await _import(w, lines, mode=mode, ends=ends)
    assert job["status"] == "completed", job["summary"]
    assert _refused(await _rows(job)) == {}
    assert _wrote(job) == (0, 0, 0), job["summary"]
    assert await _links(w) == before


# ── the graph's own structure, imported back ──────────────────────────────────────────────────

@pytest.mark.parametrize("bare", [False, True], ids=["ids", "bare"])
@pytest.mark.parametrize("ends", ENDS)
@pytest.mark.parametrize("mode", ["upsert", "replace"])
async def test_the_graph_imported_back_refuses_nothing_and_writes_nothing(make_world, mode, ends, bare):
    """The checkpoint: the graph's own hierarchy and lineage, imported back by its identifier, finds
    every node and every edge — so a refusal here is an identity mismatch, never structure. The
    source's relationships hold ids and properties, or (``bare``) nothing at all."""
    w = await make_world(_bare(HIERARCHY + LINEAGE, bare))
    before, props = await _links(w), await _edge_props(w)
    lines = _file(w, ends, HIERARCHY + LINEAGE)
    for _run in range(2):
        job = await _import(w, lines, mode=mode, ends=ends)
        assert job["status"] == "completed", job["summary"]
        assert _refused(await _rows(job)) == {}
        assert _wrote(job) == (0, 0, 0), job["summary"]
        assert await _links(w) == before
    assert await _edge_props(w) == props, "the properties no row gives are the edges' still"


# ── containment: a row places its child ──────────────────────────────────────────────────────

@pytest.mark.parametrize("bare", [False, True], ids=["ids", "bare"])
@pytest.mark.parametrize("ends", ENDS)
@pytest.mark.parametrize("mode", ["upsert", "replace"])
async def test_a_child_under_another_parent_is_moved_there(make_world, mode, ends, bare):
    w = await make_world(_bare(HIERARCHY + LINEAGE, bare))
    [old] = [e for e, link in (await _links(w)).items() if link == ("urn:s1", "CONTAINS", "urn:t2")]
    [l1] = [e for e, link in (await _links(w)).items() if link == ("urn:t1", "FLOWS_TO", "urn:t2")]
    rels = [r for r in HIERARCHY if r[2] != "t2"] + [("s2", "CONTAINS", "t2", {})] + LINEAGE
    lines = _file(w, ends, rels)
    job = await _import(w, lines, mode=mode, ends=ends)
    rows = await _rows(job)
    assert _refused(rows) == {}
    [move] = [r for r in rows if r.kind == "edge" and r.resolved_op not in ("unchanged",)]
    assert move.resolved_op == "move", move
    assert _structure(job) == {"moved": 1, "linksRemoved": 1}, job["summary"]
    await _publish(w, job)
    links = await _links(w)
    assert _placed(links)["urn:t2"] == [_new_link(w, "urn:s2", "CONTAINS", "urn:t2")]
    assert old not in links and links[l1] == ("urn:t1", "FLOWS_TO", "urn:t2")
    await _projected(w)
    await _same_again(w, lines, mode=mode, ends=ends)


@pytest.mark.parametrize("mode", ["upsert", "replace"])
async def test_the_same_parent_by_another_containment_type_leaves_one_link_of_the_file_s_type(
        make_world, mode):
    w = await make_world()
    rels = [r for r in HIERARCHY if r[2] != "t2"] + [("t2", "BELONGS_TO", "s1", {})] + LINEAGE
    lines = _file(w, "file_id", rels)
    job = await _import(w, lines, mode=mode)
    assert _refused(await _rows(job)) == {}
    await _publish(w, job)
    links = await _links(w)
    assert _placed(links)["urn:t2"] == [_new_link(w, "urn:s1", "BELONGS_TO", "urn:t2")]
    assert "c4" not in links
    await _projected(w)
    await _same_again(w, lines, mode=mode)


@pytest.mark.parametrize("mode", ["upsert", "replace"])
async def test_a_child_holding_two_links_keeps_the_one_the_file_names(make_world, mode):
    """The source holds t3 in s2 and in s1; the enable keeps both links."""
    w = await make_world(HIERARCHY + [("s1", "CONTAINS", "t3", {"id": "c6"})] + LINEAGE)
    assert sorted(p for p, _t, _e in _placed(await _links(w))["urn:t3"]) == ["urn:s1", "urn:s2"]
    lines = _file(w, "file_id", HIERARCHY + LINEAGE)
    job = await _import(w, lines, mode=mode)
    assert _refused(await _rows(job)) == {}
    assert _structure(job) == {"moved": 1, "linksRemoved": 1}, job["summary"]
    await _publish(w, job)
    assert _placed(await _links(w))["urn:t3"] == [("urn:s2", "CONTAINS", "c5")]
    await _projected(w)
    await _same_again(w, lines, mode=mode)


@pytest.mark.parametrize("mode", ["upsert", "replace"])
async def test_two_rows_placing_one_child_refuse_the_later_and_the_same_row_twice_is_one(
        make_world, mode):
    w = await make_world()
    before = await _links(w)
    # The same row twice: one placement, nothing refused.
    twice = _file(w, "file_id", HIERARCHY + [("s1", "CONTAINS", "t2", {})] + LINEAGE)
    job = await _import(w, twice, mode=mode)
    assert job["status"] == "completed" and _refused(await _rows(job)) == {}, job["summary"]
    assert _wrote(job) == (0, 0, 0) and await _links(w) == before
    # t2 in s1 (row 9: the graph's link) and in s2 (row 13): the later is refused, naming the
    # earlier; nothing changes.
    lines = _file(w, "file_id", HIERARCHY + LINEAGE + [("s2", "CONTAINS", "t2", {})])
    job = await _import(w, lines, mode=mode)
    refused = _refused(await _rows(job))
    assert list(refused) == [len(lines) - 1], refused
    code, reasons = refused[len(lines) - 1]
    assert code == "placed_already" and "row 10 " in reasons[0], reasons
    if mode == "replace":                                 # a refused row stops a replace
        assert (job["status"], job["summary"]["failure"]["code"]) == ("failed", "rows_refused")
    else:
        await _publish(w, job)
    assert await _links(w) == before


# ── order: a restructure, and a loop ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("mode", ["upsert", "replace"])
async def test_a_restructure_that_passes_through_a_loop_lands(make_world, mode):
    """Two levels inverted — t1 now holds s1 — with the row that puts s1 under t1 two windows
    before the row that takes t1 out of s1."""
    w = await make_world()
    rels = [("t1", "CONTAINS", "s1", {}), ("s1", "CONTAINS", "t2", {}), ("d1", "CONTAINS", "s2", {}),
            ("s2", "CONTAINS", "t3", {}), ("t2", "FLOWS_TO", "t3", {}), ("t1", "FLOWS_TO", "t2", {}),
            ("d1", "CONTAINS", "t1", {})]
    lines = _file(w, "file_id", rels)
    job = await _import(w, lines, mode=mode)
    assert _refused(await _rows(job)) == {}
    assert job["summary"].get("held", 0) == 0, job["summary"]
    # A replace deletes s1's old link (no row names it) before the retry, which then makes a link.
    moves = 2 if mode == "upsert" else 1
    assert _structure(job) == {"moved": moves, "linksRemoved": moves, "heldBack": 1,
                               "landedOnRetry": 1}, job["summary"]
    await _publish(w, job)
    placed = _placed(await _links(w))
    assert placed["urn:t1"] == [_new_link(w, "urn:d1", "CONTAINS", "urn:t1")]
    assert placed["urn:s1"] == [_new_link(w, "urn:t1", "CONTAINS", "urn:s1")]
    assert placed["urn:t2"] == [("urn:s1", "CONTAINS", "c4")]
    assert "urn:d1" not in placed
    await _projected(w)
    await _same_again(w, lines, mode=mode)


@pytest.mark.parametrize("mode", ["upsert", "replace"])
async def test_two_levels_inverted_with_the_link_that_closed_the_loop_left_out(make_world, mode):
    """t1 now holds s1 and nothing holds t1: the link that closes the loop on the way — s1 holds
    t1 — is one the file leaves out. A replace deletes it before it tries the row putting s1 in t1
    again, and that row lands; an add/update keeps it, so that row is refused, naming the loop."""
    w = await make_world()
    before = await _links(w)
    rels = [("t1", "CONTAINS", "s1", {}), ("s1", "CONTAINS", "t2", {}), ("d1", "CONTAINS", "s2", {}),
            ("s2", "CONTAINS", "t3", {})] + LINEAGE
    lines = _file(w, "file_id", rels)
    job = await _import(w, lines, mode=mode)
    assert job["summary"].get("held", 0) == 0, job["summary"]
    assert _structure(job) == ({"heldBack": 1} if mode == "upsert"
                               else {"heldBack": 1, "landedOnRetry": 1}), job["summary"]
    refused = _refused(await _rows(job))
    if mode == "upsert":
        row = len(w.labels)                               # the first edge row: s1 in t1
        assert list(refused) == [row], refused
        code, reasons = refused[row]
        assert code == "write_refused" and "loop" in reasons[0], reasons
        await _publish(w, job)
        assert await _links(w) == before
        return
    assert refused == {}
    await _publish(w, job)
    placed = _placed(await _links(w))
    assert placed["urn:s1"] == [_new_link(w, "urn:t1", "CONTAINS", "urn:s1")]
    assert placed["urn:t2"] == [("urn:s1", "CONTAINS", "c4")]
    assert "urn:t1" not in placed and "urn:d1" not in placed, placed
    await _projected(w)
    await _same_again(w, lines, mode=mode)


class _Stop(Exception):
    """The worker dies here, mid-job."""


@pytest.mark.parametrize("mode", ["upsert", "replace"])
async def test_an_import_stopped_in_the_retry_of_its_held_rows_resumes_there(make_world, mode,
                                                                            monkeypatch):
    """t1 now holds s1 and t3 holds s2, each row before the one taking the table out of its schema:
    both are held back, and retried a window (here a row) at a time from their own cursor. A worker
    that dies after the first lands leaves the second to the next worker, which retries only it."""
    monkeypatch.setattr(config, "IMPORT_COMMIT_WINDOW", 1)
    w = await make_world()
    rels = [("t1", "CONTAINS", "s1", {}), ("t3", "CONTAINS", "s2", {}), ("s1", "CONTAINS", "t2", {}),
            ("d1", "CONTAINS", "t1", {}), ("d1", "CONTAINS", "t3", {})] + LINEAGE
    lines = _file(w, "file_id", rels)
    job_id = await _create(w, lines, mode=mode)
    real = ImportWorker._next_window

    async def dies_after_the_first_retry(self, job_id, *args):
        cursor = (await self._position(job_id)).cursor or ""
        if cursor.startswith("held:") and cursor != "held:-1":
            raise _Stop(cursor)
        return await real(self, job_id, *args)

    monkeypatch.setattr(ImportWorker, "_next_window", dies_after_the_first_retry)
    with pytest.raises(_Stop):
        await w.ie.run_import(job_id, lease=await lease_job(job_id))
    stopped = await w.ie.get_job(job_id)
    assert stopped["summary"]["held"] == 1, stopped["summary"]          # one retried, one left
    monkeypatch.setattr(ImportWorker, "_next_window", real)
    job = await _run(w, job_id)
    assert job["status"] == "completed" and job["summary"].get("held", 0) == 0, job["summary"]
    moves = 4 if mode == "upsert" else 2                # a replace deleted s1's and s2's old links
    assert _structure(job) == {"moved": moves, "linksRemoved": moves, "heldBack": 2,
                               "landedOnRetry": 2}, job["summary"]
    assert _refused(await _rows(job)) == {}
    await _publish(w, job)
    placed = _placed(await _links(w))
    assert placed["urn:s1"] == [_new_link(w, "urn:t1", "CONTAINS", "urn:s1")]
    assert placed["urn:s2"] == [_new_link(w, "urn:t3", "CONTAINS", "urn:s2")]
    assert placed["urn:t1"] == [_new_link(w, "urn:d1", "CONTAINS", "urn:t1")]
    assert placed["urn:t3"] == [_new_link(w, "urn:d1", "CONTAINS", "urn:t3")]
    assert "urn:d1" not in placed, placed
    await _projected(w)
    await _same_again(w, lines, mode=mode)


@pytest.mark.parametrize("mode", ["upsert", "replace"])
async def test_a_loop_the_whole_file_makes_is_refused_naming_it(make_world, mode):
    w = await make_world()
    before = await _links(w)
    lines = _file(w, "file_id", HIERARCHY + LINEAGE + [("t1", "CONTAINS", "d1", {})])
    job = await _import(w, lines, mode=mode)
    refused = _refused(await _rows(job))
    assert list(refused) == [len(lines) - 1], refused
    code, reasons = refused[len(lines) - 1]
    assert code == "write_refused" and "loop" in reasons[0], reasons
    assert job["summary"].get("held", 0) == 0, job["summary"]
    assert _structure(job) == {"heldBack": 1}, job["summary"]
    if mode == "replace":            # refused before the deletes: the file closes the loop itself
        assert (job["status"], job["summary"]["failure"]["code"]) == ("failed", "rows_refused")
        assert job["summary"]["deleted"] == 0, job["summary"]
    else:
        await _publish(w, job)
    assert await _links(w) == before


# ── direction: BELONGS_TO children ───────────────────────────────────────────────────────────

BELONGING = [("d1", "CONTAINS", "s1", {"id": "c1"}), ("d1", "CONTAINS", "s2", {"id": "c2"}),
             ("t1", "BELONGS_TO", "s1", {"id": "b1"}), ("t2", "BELONGS_TO", "s1", {"id": "b2"}),
             ("t3", "BELONGS_TO", "s2", {"id": "b3"})]


@pytest.mark.parametrize("mode", ["upsert", "replace"])
async def test_belongs_to_children_are_judged_child_to_parent(make_world, mode):
    w = await make_world(BELONGING + LINEAGE)
    # A new child of s1, and t2 moved to s2 — each by BELONGS_TO, child -> parent.
    rels = [r for r in BELONGING if r[0] != "t2"] + [("t4", "BELONGS_TO", "s1", {}),
                                                     ("t2", "BELONGS_TO", "s2", {})] + LINEAGE
    lines = _file(w, "file_id", rels, nodes=list(w.labels) + ["t4"])
    job = await _import(w, lines, mode=mode)
    assert _refused(await _rows(job)) == {}
    await _publish(w, job)
    placed = _placed(await _links(w))
    t4 = _nid(w, "t4")
    assert placed[t4] == [_new_link(w, "urn:s1", "BELONGS_TO", t4)]
    assert placed["urn:t2"] == [_new_link(w, "urn:s2", "BELONGS_TO", "urn:t2")]
    assert placed["urn:t1"] == [("urn:s1", "BELONGS_TO", "b1")]
    await _projected(w)
    await _same_again(w, lines, mode=mode)

    # A delete of s1 takes what it holds — its BELONGS_TO children — as on the canvas.
    gone = await _import(w, [{**_node(w, "s1", "file_id"), "_op": "delete"}], mode="upsert")
    assert _refused(await _rows(gone)) == {}
    await _publish(w, gone)
    links = await _links(w)
    nodes_left = {e for link in links.values() for e in (link[0], link[2])}
    assert not nodes_left & {"urn:s1", "urn:t1", t4}, links
    await _projected(w)


# ── lineage: one edge per triple ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("mode", ["upsert", "replace"])
async def test_parallel_lineage_edges_match_the_same_edge_every_run(make_world, mode):
    """The source holds t1 -> t2 twice, under two ids (l1b made first) and saying the same thing:
    the enable keeps both (copies that differ it holds for a person to decide, keeping one)."""
    w = await make_world(HIERARCHY + [("t1", "FLOWS_TO", "t2", {"id": "l1b", "job": "etl"}),
                                      ("t1", "FLOWS_TO", "t2", {"id": "l1", "job": "etl"}),
                                      ("t2", "FLOWS_TO", "t3", {"id": "l2"})])
    assert {"l1", "l1b"} <= set(await _links(w))
    lines = _file(w, "file_id", HIERARCHY + LINEAGE)
    for run in range(3):
        job = await _import(w, lines, mode=mode)
        rows = await _rows(job)
        assert _refused(rows) == {}
        [l1] = [r for r in rows if r.kind == "edge" and r.matched_entity_id in ("l1", "l1b")]
        assert l1.matched_entity_id == "l1", (run, l1)
        copies = 1 if mode == "upsert" or run == 0 else 0
        assert _structure(job) == ({"parallelCopies": 1} if copies else {}), (run, job["summary"])
        await _publish(w, job)
        links = await _links(w)
        assert "l1" in links and ("l1b" in links) == (mode == "upsert"), (run, links)
        await _projected(w)


@pytest.mark.parametrize("mode", ["upsert", "replace"])
async def test_parallel_lineage_edges_exported_and_imported_back_are_each_their_own(make_world, mode):
    """The same two copies, exported and imported back by entity_id: each row names its copy by its
    own id and is that copy, unchanged. Nothing is written: a replace keeps both."""
    w = await make_world(HIERARCHY + [("t1", "FLOWS_TO", "t2", {"id": "l1b", "job": "etl"}),
                                      ("t1", "FLOWS_TO", "t2", {"id": "l1", "job": "etl"}),
                                      ("t2", "FLOWS_TO", "t3", {"id": "l2"})])
    exp = await w.ie.create_export_job(workspace_id=WS, data_source_id=w.ds, graph_id=w.gid, actor="u",
                                       export_format="ndjson")
    await w.ie.run_export(exp["job_id"])
    body = b"".join([chunk async for chunk in w.ie.store.open_stream(exp["result_uri"])])
    lines = [json.loads(line) for line in body.decode().splitlines() if line.strip()]
    key = storage_key(WS, w.gid, "job", f"{os.urandom(3).hex()}.ndjson")

    async def _one():
        yield body
    await w.ie.store.put_stream(key, _one())
    job = await _run(w, (await w.ie.create_import_job(
        workspace_id=WS, data_source_id=w.ds, graph_id=w.gid, actor="u", import_format="ndjson",
        source_uri=key, reconcile_mode=mode, identifier="entity_id"))["job_id"])
    rows = await _rows(job)
    assert _refused(rows) == {}
    edges = {r.matched_entity_id: r.resolved_op for r in rows if r.kind == "edge"}
    assert edges["l1"] == edges["l1b"] == "unchanged", edges
    assert len(rows) == len(lines) and _wrote(job) == (0, 0, 0) and _structure(job) == {}, job["summary"]


@pytest.mark.parametrize("mode", ["upsert", "replace"])
async def test_an_edges_only_file_names_its_ends_by_their_values(make_world, mode):
    """No node rows: each end is the value of Internal/my_identifier in ``source_entity_id``. A
    replace keeps the nodes the rows name as ends."""
    w = await make_world()
    rels = ([r for r in HIERARCHY if r[2] != "t2"] + [("s2", "CONTAINS", "t2", {})] + LINEAGE
            + [("t1", "FLOWS_TO", "t3", {})])
    lines = [_edge(a, rel, b, "value") for a, rel, b, _p in rels]
    job = await _import(w, lines, mode=mode, ends="value")
    assert _refused(await _rows(job)) == {}
    await _publish(w, job)
    links = await _links(w)
    assert _placed(links)["urn:t2"] == [_new_link(w, "urn:s2", "CONTAINS", "urn:t2")]
    assert links[edge_pointer_id(w.scope, "urn:t1", "urn:t3", "FLOWS_TO")] == (
        "urn:t1", "FLOWS_TO", "urn:t3")
    await _projected(w)
    await _same_again(w, lines, mode=mode, ends="value")


# ── the ontology's rules ─────────────────────────────────────────────────────────────────────

RULES = OntologyRules(
    entity_types={"Domain": EntityRule(can_contain=frozenset({"Schema"})),
                  "Schema": EntityRule(can_contain=frozenset({"Table"})),
                  "Table": EntityRule(can_contain=frozenset({"Column"}))},
    edge_types={"CONTAINS": EdgeRule(is_containment=True), "BELONGS_TO": EdgeRule(is_containment=True),
                "FLOWS_TO": EdgeRule()},
    containment_edge_types=frozenset(CONTAINMENT),
    edge_type_canonical={"CONTAINS": "CONTAINS", "BELONGS_TO": "BELONGS_TO", "FLOWS_TO": "FLOWS_TO"},
    root_entity_types=frozenset({"Domain"}))


async def test_a_move_the_ontology_forbids_is_refused_and_the_child_stays(make_world):
    w = await make_world()
    before = await _links(w)
    rels = [r for r in HIERARCHY if r[2] != "t2"] + [("t1", "CONTAINS", "t2", {})] + LINEAGE
    job = await _import(w, _file(w, "file_id", rels), mode="upsert")
    with pytest.raises(OntologyViolation) as refused:
        await _publish(w, job, ontology_rules=RULES)
    assert [v["rule"] for v in refused.value.violations] == ["containment_not_allowed"], (
        refused.value.violations)
    assert await _links(w) == before


async def test_a_replace_leaving_a_child_without_the_parent_its_type_needs_says_so(make_world):
    w = await make_world()
    before = await _links(w)
    rels = [r for r in HIERARCHY if r[2] != "t3"] + LINEAGE           # t3 kept, its link left out
    job = await _import(w, _file(w, "file_id", rels), mode="replace")
    with pytest.raises(OntologyViolation) as refused:
        await _publish(w, job, ontology_rules=RULES)
    assert [(v["rule"], v["entity_id"]) for v in refused.value.violations] == [
        ("parent_required", "urn:t3")], refused.value.violations
    assert await _links(w) == before
