"""An import job resumes from its cursor, and records its work only as a fenced checkpoint.

The import worker runs on its job's lease (``job_lease``). Each unit of work — a batch of parsed
rows staged, a window of rows resolved and built onto the draft — commits in ONE transaction with
the job's checkpoint: the cursor (``parse:<n>`` | ``node:<row>`` | ``edge:<row>`` | ``replace``),
how far it has got (``processed``/``total``/``progress``) and its running tallies. So a job taken
over or handed back resumes exactly where the last unit landed, and a superseded worker's unit
rolls back at its checkpoint. Proven here with the store, the lease and the versioning service
faked at their boundaries; integration/test_import_windows.py runs the same on Postgres, crashing
an import at every kind of unit and resuming it.

Also here: a failed job a person retries is queued again — only a failed one — and an export's
every attempt writes a file of its own, and its progress keeps the job's takeover count.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import shutil
import tempfile
from types import SimpleNamespace

import pytest

from backend.app.services.node_identity import ResolvedNodeIdentity
from backend.app.services.storage.object_store import LocalFsObjectStore
from backend.app.services.versioning import db as ver_db, job_lease
from backend.app.services.versioning.import_export.resolve import FIXES
from backend.app.services.versioning.import_export import (
    export_worker,
    import_worker,
    service as service_mod,
    snapshot,
    stream,
)
from backend.app.services.versioning.import_export.export_worker import ExportWorker, epoch_key
from backend.app.services.versioning.import_export.import_worker import (
    ImportWorker,
    _Position,
    _window_after,
)
from backend.app.services.versioning.import_export.service import ImportExportService
from backend.app.services.versioning.job_lease import QUEUED, Lease, Superseded

_NO_TALLIES = {"new": 0, "updated": 0, "unchanged": 0, "deleted": 0, "invalid": 0}


class _Session:
    def __init__(self, log, row=None):
        self._log, self._row = log, row

    async def execute(self, stmt, params=None):
        self._log.append(("sql", stmt, params))
        return SimpleNamespace(rowcount=1)

    async def get(self, _orm, _key, **_kw):
        return self._row

    async def scalar(self, stmt):
        self._log.append(("sql", stmt, None))
        return None


def _sessions(log, row=None):
    @contextlib.asynccontextmanager
    async def session():
        yield _Session(log, row)
    return session


class _Lease:
    """The job's lease: records its checkpoints in the session's log, in order."""

    epoch = 1

    def __init__(self, log, *, superseded=False, finishes=True):
        self._log, self._superseded, self._finishes = log, superseded, finishes
        self.finished = None

    def check(self):
        pass

    async def checkpoint(self, s, **values):
        if self._superseded:
            raise Superseded("taken over")
        self._log.append(("checkpoint", values))

    async def retry_transient(self, fn, *_args, **_kwargs):
        return await fn()

    async def finish(self, status="completed", **values):
        self.finished = (status, values)
        return self._finishes


def _at(worker, cursor, summary=None, processed=0, total=0):
    """The job's row says it got to ``cursor``."""
    async def position(_job_id):
        worker._cursor = cursor
        return _Position(cursor, dict(summary or {}), processed, total)
    worker._position = position


def _checkpoints(log):
    return [entry[1] for entry in log if entry[0] == "checkpoint"]


def test_the_cursor_says_where_the_next_window_starts():
    assert _window_after("node:-1") == ("node", -1)
    assert _window_after("node:41") == ("node", 41)
    assert _window_after("edge:7") == ("edge", 7)
    assert _window_after("replace") == (None, -1)          # every window done


async def test_a_resumed_parse_stages_only_the_rows_past_its_cursor(monkeypatch):
    """Staged before: rows 0-2 (``parse:3``). The file is read again from the start; rows 3-6 are
    staged, each batch with the cursor past it in the same transaction, compare-and-set on the
    cursor before it — then the job moves on to its first window, with how many rows it has."""
    log = []
    monkeypatch.setattr(ver_db, "graphver_session", _sessions(log))
    monkeypatch.setattr(import_worker, "_PARSE_BATCH", 2)
    root = tempfile.mkdtemp(prefix="import-resume-")
    try:
        store = LocalFsObjectStore(root)

        async def body():
            yield "".join(json.dumps({"kind": "node", "urn": f"urn:{i}", "entityType": "T"}) + "\n"
                          for i in range(7)).encode()
        await store.put_stream("source", body())
        worker = ImportWorker(versioning=None, store=store)
        worker._lease = _Lease(log)
        _at(worker, "parse:3")
        await worker._stage("vjob_1", "source", "ndjson")
    finally:
        shutil.rmtree(root, ignore_errors=True)

    staged = [list(entry[2]["idx"]) for entry in log if entry[0] == "sql"]
    assert staged == [[3, 4], [5], [6]], \
        "rows below the cursor are never staged again; ``_PARSE_BATCH`` rows a statement"
    assert [entry[0] for entry in log] == ["sql", "sql", "checkpoint", "sql", "checkpoint", "checkpoint"], \
        "each batch commits with its checkpoint"
    assert _checkpoints(log) == [
        {"expect_cursor": "parse:3", "last_cursor": "parse:6", "total": 6, "current_phase": "parse"},
        {"expect_cursor": "parse:6", "last_cursor": "parse:7", "total": 7, "current_phase": "parse"},
        {"expect_cursor": "parse:7", "last_cursor": "node:-1", "total": 7, "current_phase": "nodes"},
    ]


async def test_a_job_past_its_parse_is_not_parsed_again():
    worker = ImportWorker(versioning=None, store=None)
    _at(worker, "edge:12")

    async def parse(*_args):
        raise AssertionError("parsed again")
    worker._parse = parse
    await worker._stage("vjob_1", "source", "ndjson")


class _Versioning:
    """apply_ops ends its transaction with the caller's hook, as the real one does."""

    def __init__(self, log):
        self._log, self.applied = log, []

    async def apply_ops(self, *, on_commit=None, **kwargs):
        self.applied.append(kwargs)
        self._log.append(("ops", [op["entity_id"] for op in kwargs["ops"]]))
        await on_commit(_Session(self._log))


class _Snapshot:
    """What a window reads through; its lookups are stubbed (``_windowed``), so nothing."""

    @contextlib.contextmanager
    def reading_once(self):
        yield self


def _windowed(worker, rows_by_start):
    async def window(_job_id, kind, after, held=False):
        return [dict(row) for row in rows_by_start.get((kind, after), [])]

    async def lookups(_snap, _rows):
        return {}

    async def no_token(_branch_id, _snap):          # no snapshot: nothing read for the write to take
        return None
    worker._window, worker._node_lookups, worker._edge_lookups = window, lookups, lookups
    worker._draft_token = no_token
    worker._identity_read = True            # the job's identity state: nothing created, no keys


async def test_a_window_lands_its_ops_resolutions_and_checkpoint_in_one_transaction(monkeypatch):
    log = []
    monkeypatch.setattr(ver_db, "graphver_session", _sessions(log))
    svc = _Versioning(log)
    worker = ImportWorker(svc, store=None)
    worker._lease = _Lease(log)
    _at(worker, "node:-1", {"takeovers": 1}, processed=0, total=4)
    _windowed(worker, {("node", -1): [
        {"kind": "node", "urn": "urn:a", "entityType": "T", "_row_index": 0},
        {"kind": "node", "urn": "urn:b", "_row_index": 2}]})          # no type: quarantined

    assert await worker._next_window("vjob_1", _Snapshot(), "g1", "br1", "usr_1") is True
    [applied] = svc.applied
    assert (applied["graph_id"], applied["branch_id"], applied["message"]) == ("g1", "br1", "import")
    assert [entry[0] for entry in log] == ["ops", "sql", "checkpoint"], \
        "the resolutions, then the checkpoint, inside the ops' transaction"
    _kind, stmt, params = log[1]
    assert stmt is import_worker._RESOLVE_ROWS and params["idx"] == [0, 2]
    assert params["statuses"] == ["new", "invalid"]
    assert _checkpoints(log) == [{
        "expect_cursor": "node:-1", "last_cursor": "node:2", "processed": 2, "progress": 50,
        "current_phase": "nodes", "summary": {**_NO_TALLIES, "takeovers": 1, "new": 1, "invalid": 1,
                                              "refused": {
            "total": 1, "byCode": {"missing_type": 1}, "fixes": {"missing_type": FIXES["missing_type"]},
            "byKind": {"node": 1},
            "rows": [{"rowIndex": 2, "kind": "node", "label": "urn:b", "code": "missing_type",
                      "reason": "node create requires entityType"}]}}}]


async def test_a_window_is_written_with_the_sources_node_identity(monkeypatch):
    """Imported nodes get their own name / identity properties: each window hands apply_ops the
    data source's mapping, which binds them as they are written."""
    log = []
    monkeypatch.setattr(ver_db, "graphver_session", _sessions(log))
    svc = _Versioning(log)
    mapping = ResolvedNodeIdentity(identity_property="id", name_property="title")
    worker = ImportWorker(svc, store=None, node_identity=mapping)
    worker._lease = _Lease(log)
    _at(worker, "node:-1", total=1)
    _windowed(worker, {("node", -1): [{"kind": "node", "urn": "urn:a", "entityType": "T",
                                       "_row_index": 0}]})

    assert await worker._next_window("vjob_1", _Snapshot(), "g1", "br1", "usr_1") is True
    assert svc.applied[0]["node_identity"] is mapping


async def test_run_import_resolves_the_mapping_for_its_worker(monkeypatch):
    seen = {}
    mapping = ResolvedNodeIdentity(identity_property="id", name_property="title")

    async def resolve(ws, ds):
        seen["scope"] = (ws, ds)
        return mapping

    class _Worker:
        def __init__(self, svc, store, scope=None, ontology=None, facts=True, node_identity=None,
                     auto_publish=False):
            seen["node_identity"] = node_identity

        async def run(self, _job_id):
            return dict(_NO_TALLIES)

    row = SimpleNamespace(workspace_id="ws", data_source_id="ds", scope_view_id=None,
                          reconcile_mode="upsert", branch_id="br_1",
                          graph_id="g1", auto_publish=False, import_settings=None)
    monkeypatch.setattr(ver_db, "graphver_session", _sessions([], row))
    monkeypatch.setattr(service_mod, "ImportWorker", _Worker)
    await ImportExportService(versioning=object(), store=object(),
                              identity_resolver=resolve).run_import("vjob_1")
    assert seen == {"scope": ("ws", "ds"), "node_identity": mapping}


async def test_run_import_waits_out_an_ontology_read_that_fails_for_a_while(monkeypatch):
    """The ontology an import gates its rows by is read, never assumed: a fault reading it is waited
    out, as the node identity's is, and one that outlasts the wait fails the job, resumably, rather
    than run it without the gate (or, with no ontology, on the in-memory path)."""
    real_sleep = asyncio.sleep
    monkeypatch.setattr(job_lease.asyncio, "sleep", lambda _d: real_sleep(0))
    # Waits of 1 s and 2 s (not slept here), and the next, 4 s, would outlast the outage's budget.
    monkeypatch.setattr(job_lease.config, "BOOTSTRAP_RETRY_BUDGET_SECS", 3)
    calls, seen = [], []
    types = {"node_types": ["Table"], "edge_types": ["FLOWS_TO"]}

    async def flaky(ws, ds):
        calls.append((ws, ds))
        if len(calls) < 3:
            raise ConnectionResetError("connection reset by peer")
        return types

    async def down(_ws, _ds):
        calls.append("down")
        raise ConnectionResetError("connection reset by peer")

    class _Worker:
        def __init__(self, svc, store, scope=None, ontology=None, facts=True, node_identity=None,
                     auto_publish=False):
            seen.append(ontology)

        async def run(self, _job_id, lease=None):
            return dict(_NO_TALLIES)

    row = SimpleNamespace(workspace_id="ws", data_source_id="ds", scope_view_id=None,
                          reconcile_mode="upsert", branch_id="br_1",
                          graph_id="g1", auto_publish=False, import_settings=None)
    monkeypatch.setattr(ver_db, "graphver_session", _sessions([], row))
    monkeypatch.setattr(service_mod, "ImportWorker", _Worker)
    lease = Lease(job_id="vjob_1", job_type="ingest", epoch=1, workspace_id="ws", graph_id="g1")
    await ImportExportService(versioning=object(), store=object(),
                              ontology_resolver=flaky).run_import("vjob_1", lease=lease)
    assert calls == [("ws", "ds")] * 3 and seen == [types]

    calls.clear()
    with pytest.raises(ConnectionResetError):
        await asyncio.wait_for(ImportExportService(versioning=object(), store=object(), ontology_resolver=down)
                               .run_import("vjob_1", lease=lease), timeout=10)
    assert len(calls) == 3 and seen == [types], "waited, then failed: no worker ran without the gate"


async def test_the_ontology_read_raises_rather_than_say_there_are_no_types(monkeypatch):
    """``None`` from the import's ontology read means the data source's ontology defines no types
    (no gate); a read of the assigned ontology that fails says so, so the run waits it out
    (above), where the ontology service's own resolve takes it for "none assigned"."""
    from backend.app.api.v1.endpoints import versioning as versioning_ep
    from backend.app.db import engine
    from backend.app.ontology.adapters.sqlalchemy_repo import SQLAlchemyOntologyRepository

    @contextlib.asynccontextmanager
    async def session():
        yield object()

    async def unassigned(_self, _ws, _ds=None):
        return None

    async def unreachable(_self, _ws, _ds=None):
        raise ConnectionResetError("connection reset by peer")

    monkeypatch.setattr(engine, "get_async_session", session)
    monkeypatch.setattr(SQLAlchemyOntologyRepository, "get_for_data_source", unassigned)
    assert await versioning_ep._resolve_ontology_types("ws", "ds") is None
    monkeypatch.setattr(SQLAlchemyOntologyRepository, "get_for_data_source", unreachable)
    with pytest.raises(ConnectionResetError):
        await versioning_ep._resolve_ontology_types("ws", "ds")


async def test_an_import_template_without_its_ontology_says_less(caplog):
    """The import template and record schema read the ontology best effort: one that can't be read
    gives the template without its types, and the node identity property all the same."""
    async def down(_ws, _ds):
        raise ConnectionResetError("connection reset by peer")

    async def identity(_ws, _ds):
        return ResolvedNodeIdentity(identity_property="id", name_property="title")

    ie = ImportExportService(versioning=object(), store=object(), ontology_resolver=down,
                             identity_resolver=identity)
    assert await ie.contract_context("ws", "ds") == (None, "id")
    assert "ontology" in caplog.text


def test_the_service_factory_wires_the_identity_resolver():
    from backend.app.api.v1.endpoints import versioning as versioning_ep
    svc = versioning_ep.get_import_export_service()
    assert svc._identity_resolver is versioning_ep._resolve_node_identity_for_import


async def test_a_window_with_nothing_to_apply_still_commits_its_checkpoint(monkeypatch):
    log = []
    monkeypatch.setattr(ver_db, "graphver_session", _sessions(log))
    svc = _Versioning(log)
    worker = ImportWorker(svc, store=None)
    worker._lease = _Lease(log)
    _at(worker, "edge:3", {**_NO_TALLIES, "new": 5}, processed=8, total=10)
    _windowed(worker, {("edge", 3): [{"kind": "edge", "edgeType": "E", "sourceUrn": "urn:x",
                                      "targetUrn": "urn:y", "_row_index": 9}]})

    assert await worker._next_window("vjob_1", _Snapshot(), "g1", "br1", "usr_1") is True
    assert svc.applied == [], "no ops: no commit onto the draft"
    assert [entry[0] for entry in log] == ["sql", "checkpoint"]
    assert _checkpoints(log)[0]["last_cursor"] == "edge:9"
    summary = _checkpoints(log)[0]["summary"]
    assert {k: v for k, v in summary.items() if k != "refused"} == {**_NO_TALLIES, "new": 5, "invalid": 1}
    assert (summary["refused"]["total"], summary["refused"]["rows"][0]["rowIndex"]) == (1, 9), \
        "the window's refusal is reported in its own checkpoint"
    assert (_checkpoints(log)[0]["processed"], _checkpoints(log)[0]["progress"]) == (9, 90)


async def test_the_windows_run_nodes_then_edges_then_stop():
    worker = ImportWorker(versioning=None, store=None)
    asked = []

    async def window(_job_id, kind, after, held=False):
        asked.append((kind, after, held))
        return []
    worker._window = window
    _at(worker, "node:12")
    assert await worker._next_window("vjob_1", _Snapshot(), "g1", "br1", "u") is False
    assert asked == [("node", 12, False), ("edge", -1, False)], \
        "past the last node row: the edges, from the first"
    asked.clear()
    _at(worker, "replace")
    assert await worker._next_window("vjob_1", _Snapshot(), "g1", "br1", "u") is False
    assert asked == [], "every window done"
    _at(worker, "held:7")
    assert await worker._next_window("vjob_1", _Snapshot(), "g1", "br1", "u") is False
    assert asked == [("edge", 7, True)], "the retry: the edge rows held back, after its cursor"


async def test_a_superseded_window_raises_rather_than_carry_on(monkeypatch):
    """The checkpoint finds the job is no longer this worker's: the window's transaction rolls
    back (the exception leaves apply_ops), and the worker stops — it is not a failure to record."""
    log = []
    monkeypatch.setattr(ver_db, "graphver_session", _sessions(log))
    worker = ImportWorker(_Versioning(log), store=None)
    worker._lease = _Lease(log, superseded=True)
    _at(worker, "node:-1", total=1)
    _windowed(worker, {("node", -1): [{"kind": "node", "urn": "urn:a", "entityType": "T",
                                       "_row_index": 0}]})
    with pytest.raises(Superseded):
        await worker._next_window("vjob_1", _Snapshot(), "g1", "br1", "usr_1")
    assert _checkpoints(log) == []


def _finishing_worker(monkeypatch, log, *, facts, finishes=True):
    monkeypatch.setattr(ver_db, "graphver_session", _sessions(log))
    worker = ImportWorker(versioning=None, store=None, facts=facts)
    lease = _Lease(log, finishes=finishes)

    async def job(_job_id):
        return {"graph_id": "g1", "branch_id": "br1", "source_uri": "k", "import_format": "ndjson",
                "reconcile_mode": "upsert"}

    async def owner(*_args):
        return "usr_1"

    async def stage(*_args):
        log.append(("stage",))

    async def build(*_args):
        log.append(("build",))
        return {**_NO_TALLIES, "new": 3}

    async def derive(*_args):
        log.append(("facts",))

    async def keep(*_args):
        log.append(("change list", lease.finished))

    for name, fake in (("_job", job), ("_branch_owner", owner), ("_stage", stage),
                       ("_resolve_and_build", build), ("_derive_facts", derive),
                       ("_keep_change_list", keep)):
        setattr(worker, name, fake)
    return worker, lease


async def test_an_import_finishes_through_its_fenced_finish(monkeypatch):
    log = []
    worker, lease = _finishing_worker(monkeypatch, log, facts=True)
    assert await worker.run("vjob_1", lease=lease) == {**_NO_TALLIES, "new": 3}
    # The layout facts come from the whole import; the draft's change list is built after them,
    # in its own phase, before the import says it is done (nothing finished yet).
    assert log == [("stage",), ("build",), ("facts",), ("checkpoint", {"current_phase": "changes"}),
                   ("change list", None)]
    assert lease.finished == ("completed", {"summary": {**_NO_TALLIES, "new": 3}, "progress": 100})

    log.clear()
    worker, lease = _finishing_worker(monkeypatch, log, facts=False)
    await worker.run("vjob_1", lease=lease)
    assert ("facts",) not in log, "no view to write them to: no facts"


async def test_an_import_taken_over_at_its_finish_stops_there(monkeypatch):
    worker, lease = _finishing_worker(monkeypatch, [], facts=True, finishes=False)
    with pytest.raises(Superseded):
        await worker.run("vjob_1", lease=lease)


@pytest.mark.parametrize("status, cursor, queued, cleared", [
    ("failed", "edge:41", True, False),          # resumes from its cursor
    ("failed", None, True, True),                # staged before leases: starts over, rows dropped
    ("running", "edge:41", False, False),        # its worker's: never queued twice
    ("pending", None, False, False),
    ("completed", "edge:41", False, False),
])
async def test_only_a_failed_job_is_queued_again(monkeypatch, status, cursor, queued, cleared):
    log = []
    row = SimpleNamespace(job_type="ingest", graph_id="g_1", branch_id="br_1", status=status,
                          last_cursor=cursor, current_phase=None, error_message="it broke",
                          completed_at="t", updated_at="t",
                          summary={**_NO_TALLIES, "new": 9, "takeovers": 4,
                                   "failure": {"code": "infrastructure", "action": "resume"}})
    monkeypatch.setattr(ver_db, "graphver_session", _sessions(log, row))

    async def lock_branch(_s, graph_id, branch_id):
        log.append(("lock", branch_id))
    svc = ImportExportService(versioning=SimpleNamespace(_lock_branch=lock_branch), store=object())

    assert await svc.requeue_failed("vjob_1") is queued
    assert (("lock", "br_1") in log) is (status == "failed"), "its draft's lock, to look for another"
    deletes = [entry[1] for entry in log if getattr(entry[1], "is_delete", False)]
    assert bool(deletes) is cleared
    if queued:
        assert (row.status, row.current_phase, row.error_message, row.completed_at) == \
            ("pending", QUEUED, None, None)
        assert row.summary == {**_NO_TALLIES, "new": 9}, "its takeovers start over, its failure goes"
        assert row.last_cursor == cursor, "kept: the next claim resumes from it"
    else:
        assert row.status == status


def test_every_export_attempt_writes_a_file_of_its_own():
    key = "ws1/ds1/g1/vjob_1/export.ndjson"
    assert epoch_key(key, 1) == key, "the first attempt: the key the job was created with"
    assert epoch_key(key, 2) == "ws1/ds1/g1/vjob_1/export-e2.ndjson"
    assert epoch_key("ws1/ds1/g1/vjob_1/export.csv", 7) == "ws1/ds1/g1/vjob_1/export-e7.csv"


async def test_an_export_saying_how_far_it_has_got_keeps_its_takeover_count(monkeypatch):
    """A running export's progress merges into the row's summary: its ``takeovers`` is how a claim
    tells a job that keeps killing its worker, so an export that cleared it with every tick would be
    taken over forever instead of failing as poison."""
    log = []
    row = SimpleNamespace(graph_id="g1", import_format="ndjson", as_of_seq=None, branch_id=None,
                          result_uri="ws1/ds1/g1/vjob_1/export.ndjson", summary={"takeovers": 2})
    monkeypatch.setattr(ver_db, "graphver_session", _sessions(log, row))
    monkeypatch.setattr(export_worker, "_PROGRESS_SECS", 0)          # a tick with every chunk

    async def no_snapshot(**_kwargs):
        return None

    async def body():
        yield b"{}\n"
        yield b"{}\n"

    monkeypatch.setattr(snapshot, "open_snapshot", no_snapshot)
    monkeypatch.setattr(stream, "in_turn", lambda chunks: chunks)
    monkeypatch.setattr(stream, "write_export", lambda _pages, **_kwargs: body())

    class _Store:
        async def put_stream(self, _key, chunks):
            return SimpleNamespace(size=sum([len(c) async for c in chunks]))

    await ExportWorker(versioning=None, store=_Store()).run("vjob_1", lease=_Lease(log))
    ticks = _checkpoints(log)
    assert [t["summary"]["bytes"] for t in ticks] == [3, 6]
    assert all(t["summary"]["takeovers"] == 2 for t in ticks), ticks
