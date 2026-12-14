"""Rows that name live entities by id skip the lookups that can't change what they find — Postgres.

Pins:
- A file exported and imported back, each row naming its entity by its id as an export writes it,
  looks none of its node urns up, checks none of its edges' ids as ids a new edge would take, and
  asks for no edge by its ends. Each row's id found its entity, and those lookups never decide such
  a row: a node row matches by its id first (resolve's ``_named``), and an edge row naming a live
  edge by its own id matches that edge or is refused as moved.
- Row by row, such a file does what it did before, as a replace and as an add: rows unchanged, a
  name changed, a urn changed to a new one (not stored, with a note) or to another node's (refused),
  a urn:uuid urn spelled in capitals, an edge whose ends moved (refused), an edge deleted by its id,
  and new edges given a live edge's urn:uuid id spelled in capitals (made under another id) or an id
  nothing holds (made under it). (Parallel copies of an edge, each by its own id:
  ``test_import_edge_structure.py``, whose enabled graphs hold them.)
- A urn two live nodes carry decides what it did before: a row naming one of them by its id is that
  one, and a replace deletes the other; a row refused as it was read keeps the node the urn names
  too, and a row naming the urn without an id is that node — the urn looked up, as before.
"""
import asyncio
import json
import os
import shutil
import tempfile
import uuid

import pytest
from sqlalchemy import select

from backend.app.services.storage.object_store import LocalFsObjectStore, storage_key
from backend.app.services.versioning import db, models
from backend.app.services.versioning.import_export import snapshot
from backend.app.services.versioning.import_export.import_worker import lease_job
from backend.app.services.versioning.import_export.service import ImportExportService
from backend.app.services.versioning.service import GraphVersioningService

pytestmark = [pytest.mark.integration, pytest.mark.skipif(
    not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres to run")]

#: The names urn lookups asked for (``Snapshot.nodes_by_urn``).
URNS: set = set()
#: The names checks of identities asked about (``identities_taken``).
TAKEN: set = set()
#: The (source, target) pairs lookups of edges by their ends asked for (``edge_ids_by_pairs``).
PAIRS: list = []


@pytest.fixture(autouse=True)
def _spies(monkeypatch):
    URNS.clear()
    TAKEN.clear()
    PAIRS.clear()
    by_urn = snapshot.Snapshot.nodes_by_urn

    async def urns(self, names):
        names = list(names)
        URNS.update(names)
        return await by_urn(self, names)
    monkeypatch.setattr(snapshot.Snapshot, "nodes_by_urn", urns)
    taken = GraphVersioningService.identities_taken

    async def checked(self, *, graph_id, branch_id, names):
        TAKEN.update(names)
        return await taken(self, graph_id=graph_id, branch_id=branch_id, names=names)
    monkeypatch.setattr(GraphVersioningService, "identities_taken", checked)
    by_pairs = snapshot.Snapshot.edge_ids_by_pairs

    async def pairs(self, asked):
        asked = list(asked)
        PAIRS.extend(asked)
        return await by_pairs(self, asked)
    monkeypatch.setattr(snapshot.Snapshot, "edge_ids_by_pairs", pairs)


def _uid() -> str:
    return f"urn:uuid:{uuid.uuid4()}"


def _n(eid: str, urn: str, name: str) -> dict:
    return {"op": "create", "entity_kind": "node", "entity_id": eid,
            "payload": {"urn": urn, "entityType": "Table", "displayName": name}}


def _e(eid: str, s: str, t: str) -> dict:
    return {"op": "create", "entity_kind": "edge", "entity_id": eid,
            "payload": {"edgeType": "LINEAGE", "sourceEntityId": s, "targetEntityId": t}}


async def _graph(svc, ops) -> str:
    ds = "ds_" + os.urandom(4).hex()
    gid = (await svc.create_graph(data_source_id=ds, workspace_id="ws1", actor="u"))["graph_id"]
    await svc.apply_ops(graph_id=gid, actor="u", message="seed", ops=ops)
    return gid


async def _exported(ie, store, gid) -> list:
    """The graph's main, exported as NDJSON: its rows."""
    job = await ie.create_export_job(workspace_id="ws1", data_source_id=gid, graph_id=gid, actor="u",
                                     export_format="ndjson")
    await ie.run_export(job["job_id"])
    body = b""
    async for chunk in store.open_stream(job["result_uri"]):
        body += chunk
    return [json.loads(line) for line in body.decode().splitlines() if line.strip()]


async def _run_job(ie, store, gid, lines, mode, **kw) -> tuple:
    """An import by entity_id, run the way the transfer lane runs it: its job and its outcome."""
    key = storage_key("ws1", gid, "job", f"{os.urandom(3).hex()}.ndjson")
    body = ("\n".join(json.dumps(x) for x in lines) + "\n").encode()

    async def _one():
        yield body
    await store.put_stream(key, _one())
    job = await ie.create_import_job(workspace_id="ws1", data_source_id=gid, graph_id=gid, actor="u",
                                     import_format="ndjson", source_uri=key, reconcile_mode=mode,
                                     identifier="entity_id", **kw)
    lease = await lease_job(job["job_id"])
    await ie._run_safe(job["job_id"], lease, ie.run_import)
    return job, await ie.get_job(job["job_id"])


async def _rows(job_id) -> list:
    """Each row's outcome, in file order: (status, code, the entity it matched or made)."""
    async with db.graphver_session() as s:
        got = (await s.execute(select(
            models.ImportRowORM.status, models.ImportRowORM.code, models.ImportRowORM.matched_entity_id)
            .where(models.ImportRowORM.job_id == job_id)
            .order_by(models.ImportRowORM.row_index))).all()
    return [tuple(r) for r in got]


async def _state(svc, gid, branch_id) -> tuple:
    """A branch's nodes (id, urn, name) and edges (id, source, target)."""
    state = await svc.materialize_state(graph_id=gid, branch_id=branch_id)
    return (sorted((eid, p.get("urn"), p.get("displayName")) for eid, p in state["nodes"].items()),
            sorted((eid, p["sourceEntityId"], p["targetEntityId"]) for eid, p in state["edges"].items()))


def _run(case):
    async def run():
        await models.create_schema_and_partitions()
        root = tempfile.mkdtemp(prefix="unchanged-rows-")
        try:
            svc = GraphVersioningService()
            ie = ImportExportService(versioning=svc, store=LocalFsObjectStore(root))
            await case(svc, ie, ie.store)
        finally:
            shutil.rmtree(root, ignore_errors=True)
            await db.dispose_engine()
    asyncio.run(run())


#: Eight tables, the sixth keyed by a urn:uuid, and five edges with urn:uuid ids.
UUID5 = _uid()
E0, E1, E2, E3, E4 = (_uid() for _ in range(5))
NODES = [_n(f"n{i}", UUID5 if i == 5 else f"urn:t:{i}", f"t{i}") for i in range(8)]
EDGES = [_e(E0, "n0", "n1"), _e(E1, "n1", "n2"), _e(E2, "n2", "n3"), _e(E3, "n3", "n4"),
         _e(E4, "n4", "n6")]


def test_an_export_imported_back_skips_the_lookups_its_ids_answer():
    async def case(svc, ie, store):
        gid = await _graph(svc, NODES + EDGES)
        rows = await _exported(ie, store, gid)
        assert len(rows) == 13, rows
        for mode in ("replace", "upsert"):
            URNS.clear()
            TAKEN.clear()
            PAIRS.clear()
            job, got = await _run_job(ie, store, gid, rows, mode)
            assert got["status"] == "completed", got
            assert {k: got["summary"].get(k) for k in ("new", "updated", "unchanged", "deleted", "invalid")} == {
                "new": 0, "updated": 0, "unchanged": 13, "deleted": 0, "invalid": 0}, (mode, got["summary"])
            assert not URNS & {r["urn"] for r in rows if r["kind"] == "node"}, (mode, sorted(URNS))
            assert not TAKEN & {E0, E1, E2, E3, E4}, (mode, sorted(TAKEN))
            assert PAIRS == [], (mode, PAIRS)
    _run(case)


def _edited(rows: list, refusing: bool) -> tuple:
    """The export, edited as the parity case says (see its test), and the id nothing held."""
    by_id = {r["entity_id"]: r for r in rows}
    out = []
    for i in range(8):
        row = dict(by_id[f"n{i}"])
        if i == 1:
            row["displayName"] = "renamed"
        elif i == 2:
            row["urn"] = "urn:t:new"
        elif i == 3 and refusing:
            row["urn"] = "urn:t:4"
        elif i == 5:
            row["urn"] = UUID5.upper()
        out.append(row)
    out += [dict(by_id[E0]), {**by_id[E1], "source_entity_id": "n0"} if refusing else dict(by_id[E1]),
            dict(by_id[E2]), {**by_id[E3], "_op": "delete"}]
    fresh = _uid()
    out += [{"kind": "edge", "entity_id": E4.upper(), "edgeType": "LINEAGE",
             "source_entity_id": "n6", "target_entity_id": "n7"},
            {"kind": "edge", "entity_id": E0.upper(), "edgeType": "LINEAGE",
             "source_entity_id": "n7", "target_entity_id": "n0"},
            {"kind": "edge", "entity_id": fresh, "edgeType": "LINEAGE",
             "source_entity_id": "n5", "target_entity_id": "n6"}]
    return out, fresh


@pytest.mark.parametrize("mode,refusing", [("upsert", True), ("replace", True), ("replace", False)])
def test_each_row_does_what_it_did_before(mode, refusing):
    """The export, edited: n1 renamed; n2 given a new urn (not stored, with a note); n5's urn:uuid
    urn in capitals; E3 deleted by its id; E4's row left out; and three new edges: one given E4's id
    in capitals and one E0's (each made under an id derived from its ends, those ids being taken),
    and one an id nothing holds (made under it). ``refusing``: n3 given n4's urn too (refused,
    two_entities) and E1's source moved (refused, edge_moved) — which stops a replace before it
    deletes what the file left out (rows_refused); without them, a replace deletes E4."""
    async def case(svc, ie, store):
        gid = await _graph(svc, NODES + EDGES)
        lines, fresh = _edited(await _exported(ie, store, gid), refusing)
        job, got = await _run_job(ie, store, gid, lines, mode)
        stopped = mode == "replace" and refusing
        assert got["status"] == ("failed" if stopped else "completed"), got
        assert ((got["summary"].get("failure") or {}).get("code") == "rows_refused") == stopped, got["summary"]
        rows = await _rows(job["job_id"])
        made = [eid for _status, _code, eid in rows[-3:]]
        assert rows == [
            ("unchanged", None, "n0"), ("updated", None, "n1"), ("unchanged", None, "n2"),
            ("invalid", "two_entities", "n3") if refusing else ("unchanged", None, "n3"),
            ("unchanged", None, "n4"), ("unchanged", None, "n5"), ("unchanged", None, "n6"),
            ("unchanged", None, "n7"), ("unchanged", None, E0),
            ("invalid", "edge_moved", E1) if refusing else ("unchanged", None, E1),
            ("unchanged", None, E2), ("deleted", None, E3),
            ("new", None, made[0]), ("new", None, made[1]), ("new", None, fresh)], rows
        assert made[0] not in (E4, E4.upper()) and made[1] not in (E0, E0.upper()), made
        nodes, edges = await _state(svc, gid, job["branch_id"])
        assert nodes == sorted((f"n{i}", UUID5 if i == 5 else f"urn:t:{i}", "renamed" if i == 1 else f"t{i}")
                               for i in range(8)), nodes
        kept = [(E0, "n0", "n1"), (E1, "n1", "n2"), (E2, "n2", "n3")]
        kept += [] if mode == "replace" and not refusing else [(E4, "n4", "n6")]
        assert edges == sorted(kept + [(made[0], "n6", "n7"), (made[1], "n7", "n0"), (fresh, "n5", "n6")]), edges
    _run(case)


def test_a_urn_two_live_nodes_carry_decides_what_it_did_before():
    """d1 and d2 both carry urn:dup, and the file names d1 by its id. A replace keeps d1 and deletes
    d2. With d1's row refused as it was read (an _op it doesn't know) and the replace sent on past
    it (maxRefusedRows), it keeps d2 too: the node the urn names, which the refused row's mentions
    keep. With a second row naming urn:dup without an id, that row is the node the urn names: d2,
    renamed."""
    async def case(svc, ie, store):
        dups = [_n("d1", "urn:dup", "first"), _n("d2", "urn:dup", "second")]
        for variant in ("by_id", "refused", "by_urn_too"):
            gid = await _graph(svc, NODES + dups)
            rows = [r for r in await _exported(ie, store, gid) if r.get("entity_id") != "d2"]
            if variant == "refused":
                rows = [{**r, "_op": "bogus"} if r.get("entity_id") == "d1" else r for r in rows]
            elif variant == "by_urn_too":
                rows.append({"kind": "node", "urn": "urn:dup", "entityType": "Table", "displayName": "via urn"})
            go_on = {"import_settings": {"maxRefusedRows": "-1"}} if variant == "refused" else {}
            job, got = await _run_job(ie, store, gid, rows, "replace", **go_on)
            assert got["status"] == "completed", (variant, got["status"], got.get("summary"))
            nodes, _edges = await _state(svc, gid, job["branch_id"])
            held = [n for n in nodes if n[1] == "urn:dup"]
            assert held == {"by_id": [("d1", "urn:dup", "first")],
                            "refused": [("d1", "urn:dup", "first"), ("d2", "urn:dup", "second")],
                            "by_urn_too": [("d1", "urn:dup", "first"), ("d2", "urn:dup", "via urn")]}[variant], (
                variant, held, await _rows(job["job_id"]))
    _run(case)
