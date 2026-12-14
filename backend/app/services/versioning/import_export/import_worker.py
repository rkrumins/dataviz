"""ImportWorker — parse an uploaded file, resolve it, and build it onto a draft branch.

Independent of the aggregation/ingestion worker: it copies that stateless-worker *pattern* but
imports none of it, and drives the **versioning service** (drafts), so an import is exactly the
manual create/edit flow at scale — repeated imports stack on one draft like successive manual edits.

Phases (all params on the ``JobORM`` row):
  parse    stream ``source_uri`` from the object store -> the format adapter -> :func:`normalize`
           -> ``import_rows`` (cursor-ordered, never buffering the whole file);
  resolve  a window of ``IMPORT_COMMIT_WINDOW`` rows at a time (nodes, then edges): look up just the
           entities the window names in the draft's composed state and build versioned ops
           (:func:`resolve_rows`);
  build    apply each window's ops via ``apply_ops(branch_id=draft)`` before the next is resolved.

Invalid rows are quarantined (partial acceptance), not fatal — but a replace then deletes nothing,
unless maxRefusedRows allows them; the tally lands on ``job.summary``.

The job runs on its lease (:mod:`..job_lease`) and RESUMES: every unit of work commits together with
the job's cursor (``last_cursor``) as one fenced transaction, so a worker that dies or is stopped
loses at most the unit it was in, and the next one carries on from the cursor —

  ``parse:<n>``   n rows staged; a resumed parse streams the file again and stages from row n;
  ``node:<row>``  the node windows applied up to staged row ``row`` (``node:-1``: parsed, none yet);
  ``edge:<row>``  every node window, and the edge windows up to ``row``;
  ``replace``     every window; a replace's deletes under way (run again whole: a deleted entity is
                  no longer there to delete);
  ``held:<row>``  all of the above; the retry of the containment rows held back (a later row may
                  clear what the write gate refused them for: a loop, a second parent), up to
                  ``row`` — once every other row is in, and a replace's deletes are done.

Reconciled in memory (the ``importInMemoryReconcile`` switch, when the draft holds nodes to be
unchanged against): the file is read twice, nodes then edges, and each batch of rows is resolved in
memory before anything is staged — exactly as its window would resolve it, the rows before it being
none that name what it names (:class:`_Seen`). A row that changes nothing is staged as a slim row,
already resolved; every other row is staged whole and resolved by its window, as above. The edges
are read once the node windows are in, so they are decided against the nodes as they then stand —

  ``mparse:<n>``  the file's node rows staged up to file row n;
  ``mnode:<row>`` the node windows applied up to staged row ``row``;
  ``eparse:<n>``  every node window, and the edge rows staged up to file row n;
  then ``edge:<row>`` and ``replace`` as above. A pass resumed by another run decides nothing more
  (what it would need to know of the rows before is gone with the run): it stages the rest whole.

A superseded worker (its job taken over, or no longer running) finds out at its next checkpoint,
whose transaction — the window's work with it — then rolls back.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Mapping, NamedTuple, Optional, Set, Tuple

from sqlalchemy import (BigInteger, Text, and_, any_, bindparam, delete, exists, false, func, null,
                        or_, select, text, tuple_)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

from backend.app.services.view_placement import NodeFacts, containment_directions, suggest_placement

from .. import config, db, heads_identity
from ..ids import new_entity_id, uuid_urn
from ..job_lease import QUEUED, Lease, Superseded
from ..models import (BranchORM, EdgeVersionORM, EntityHeadORM, ImportMentionORM, ImportRowORM,
                      ImportRowPayloadORM, JobORM, NodeVersionORM)
from ..service import CONTAINMENT_LOOP, KnownState, OntologyViolation, _parent_child, _skeleton_of
from . import identifier as identifiers
from . import keys as matching
from .formats import AT, get_adapter
from .resolve import (KeyIndex, _canonical_map, edge_pointer_id, key_pointer_id, key_value,
                      pointer_id, pointer_seed, pointers, refused_place, resolve_rows,
                      where_in_file)
from .rowmodel import PROP_DELETE, normalize
from .snapshot import HeadsLayer, VersionLayer, _session, _stream, open_snapshot, pinned_reads
from .stream import view_entities
from .uploads import WHOLE_FILE_FORMATS, is_archive_source, open_source, source_size, too_large

logger = logging.getLogger(__name__)

_PARSE_BATCH = 2000
_PERSIST_BATCH = 5000
#: Keys of refused node rows a run keeps for the edges that name them (``end_refused``).
_REFUSED_NAMES_MAX = 200_000
# Record a batch of resolutions: each column one array parameter, so the statement never changes.
# An upsert on the primary key, driven by the batch: each row finds its staged row by the key, in
# the executor, so the statement reads the batch's rows and no others whatever the planner believes
# the job holds. As an UPDATE joined to the unnest it was planned, and the generic plan a prepared
# statement comes to after five runs takes the batch for 10 rows: it rescanned the batch for each
# staged row it named, 5000 × 5000 a batch (180 s of a 100k import, against 2.5 s now). Every row is
# staged before it is resolved, so none is inserted (``kind`` only completes the row offered): were
# the job's rows gone (a retry, a purge), the window's checkpoint would fail, and this with it.
_RESOLVE_ROWS = text(
    f"INSERT INTO {ImportRowORM.__table__.fullname} (job_id, row_index, kind, matched_entity_id, "
    "resolved_op, status, reasons, code) "
    "SELECT :job_id, v.row_index, :kind, v.eid, v.op, v.status, CAST(v.reasons AS jsonb), v.code "
    "FROM unnest(:idx, :eids, :ops, :statuses, :reasons, :codes) "
    "AS v(row_index, eid, op, status, reasons, code) "
    "ON CONFLICT (job_id, row_index) DO UPDATE SET matched_entity_id = EXCLUDED.matched_entity_id, "
    "resolved_op = EXCLUDED.resolved_op, status = EXCLUDED.status, reasons = EXCLUDED.reasons, "
    "code = EXCLUDED.code",
).bindparams(bindparam("idx", type_=ARRAY(BigInteger)),
             *(bindparam(name, type_=ARRAY(Text))
               for name in ("eids", "ops", "statuses", "reasons", "codes")))
# Stage a batch of rows: each column one array (unnest), one statement — an executemany sent one a
# row. ``raw`` and ``reasons`` go as JSON text; a column a row doesn't set (a parsed row's
# resolution, a row without reasons) stays NULL. Each row's payload goes beside it, in
# ``import_row_payloads`` (none for an empty one), and its ``raw`` stays NULL: a window rewrites the
# row with its resolution, and rewrites a narrow row so (``ImportRowPayloadORM``).
_STAGE_ROWS = text(
    "WITH v AS (SELECT * FROM unnest(CAST(:idx AS bigint[]), CAST(:kinds AS text[]), "
    "CAST(:raws AS text[]), CAST(:eids AS text[]), CAST(:ops AS text[]), CAST(:statuses AS text[]), "
    "CAST(:reasons AS text[]), CAST(:codes AS text[])) "
    "AS v(row_index, kind, raw, eid, op, status, reasons, code)), "
    f"p AS (INSERT INTO {ImportRowPayloadORM.__table__.fullname} (job_id, row_index, raw) "
    "SELECT :job_id, v.row_index, CAST(v.raw AS jsonb) FROM v WHERE v.raw <> '{}') "
    f"INSERT INTO {ImportRowORM.__table__.fullname} (job_id, row_index, kind, matched_entity_id, "
    "resolved_op, status, reasons, code) SELECT :job_id, v.row_index, v.kind, v.eid, v.op, v.status, "
    "CAST(v.reasons AS jsonb), v.code FROM v")
# The payloads of a batch of staged rows, by row index: a probe of the primary key a row (LATERAL;
# OFFSET 0 keeps the planner from flattening it back into a join). The key is the table's only
# index, so no plan reads more than the batch's rows, whatever the planner thinks the job holds:
# as ``= ANY(:idx)``, a generic plan could read the job's every payload and test each against the
# whole batch.
_PAYLOADS = text(
    "SELECT i.row_index, p.raw FROM unnest(CAST(:idx AS bigint[])) AS i(row_index) CROSS JOIN LATERAL ("
    f"SELECT p.raw FROM {ImportRowPayloadORM.__table__.fullname} AS p WHERE p.job_id = :job_id "
    "AND p.row_index = i.row_index OFFSET 0) AS p")
#: A staged row's payload, read beside it (:func:`_with_raw`): in ``import_row_payloads``, or in
#: the row itself for one staged before that table; NULL for an empty one.
_RAW = func.coalesce(ImportRowPayloadORM.raw, ImportRowORM.raw, type_=JSONB)
# Keep the entities a batch of rows names (``mentions``) that no row of the job matched: one
# statement a chunk, the ids as one array, never an IN list of them and a round trip back. The
# check is one probe of ``ix_import_rows_matched`` an id: the job's first row at or after the id in
# that index's order, which is the id's own row if one matched it. No other index gives that order,
# so no plan reads more, whatever the planner believes the job holds. As an anti-join, the job's
# rows could be hashed whole; as a probe for ``job_id`` and the id, planned with no statistics, an
# index on ``job_id`` alone was as cheap, and read every earlier row of the job for each id.
_KEEP_MENTIONS = text(
    f"INSERT INTO {ImportMentionORM.__table__.fullname} (job_id, entity_id) "
    "SELECT :job_id, m.id FROM unnest(CAST(:ids AS text[])) AS m(id) "
    "WHERE NOT EXISTS (SELECT 1 FROM (SELECT r.job_id, r.matched_entity_id "
    f"FROM {ImportRowORM.__table__.fullname} AS r WHERE (r.job_id, r.matched_entity_id) >= (:job_id, m.id) "
    "ORDER BY r.job_id, r.matched_entity_id LIMIT 1) AS f "
    "WHERE f.job_id = :job_id AND f.matched_entity_id = m.id) ON CONFLICT DO NOTHING")
# The first row of the job before a window that resolved to each of a batch of entities, of the
# window's kind and not refused (:meth:`ImportWorker._earlier`): the ids as one array, read through
# ``ix_import_rows_matched``. Planned for its ids at each run (``_CUSTOM_PLANS``): the generic plan
# a prepared statement comes to after five runs, taking the ids for 10, read every earlier row of
# the kind and tested each against all 5000 ids in turn (82 s of a 100k import, against 1.1 s).
_EARLIER = (select(ImportRowORM.matched_entity_id, func.min(ImportRowORM.row_index))
            .where(ImportRowORM.job_id == bindparam("job_id"), ImportRowORM.kind == bindparam("kind"),
                   ImportRowORM.row_index < bindparam("before"),
                   ImportRowORM.matched_entity_id == any_(bindparam("ids", type_=ARRAY(Text))),
                   ImportRowORM.resolved_op != "invalid")
            .group_by(ImportRowORM.matched_entity_id))
# Plan the rest of the transaction's statements for their values, each run (SET LOCAL).
_CUSTOM_PLANS = text("SELECT set_config('plan_cache_mode', 'force_custom_plan', true)")
# Of a batch of ids, those a row of the job matched, and those a row names (``import_mentions``):
# what a replace keeps (:meth:`ImportWorker._unmatched`). The ids as one array: an IN list of them
# was compiled one bind at a time, and each length was a statement of its own to prepare.
_MATCHED_AMONG = select(ImportRowORM.matched_entity_id).where(
    ImportRowORM.job_id == bindparam("job_id"),
    ImportRowORM.matched_entity_id == any_(bindparam("ids", type_=ARRAY(Text))))
_NAMED_AMONG = select(ImportMentionORM.entity_id).where(
    ImportMentionORM.job_id == bindparam("job_id"),
    ImportMentionORM.entity_id == any_(bindparam("ids", type_=ARRAY(Text))))
_HEADS = EntityHeadORM.__table__.fullname
# A head ``h`` that no row of the job matched nor names: what :data:`_MATCHED_AMONG` and
# :data:`_NAMED_AMONG` leave to a replace to delete.
_NOT_NAMED = (f"NOT EXISTS (SELECT 1 FROM {ImportRowORM.__table__.fullname} r "
              "WHERE r.job_id = :job_id AND r.matched_entity_id = h.entity_id) "
              f"AND NOT EXISTS (SELECT 1 FROM {ImportMentionORM.__table__.fullname} m "
              "WHERE m.job_id = :job_id AND m.entity_id = h.entity_id)")
# What a replace leaves out of a draft (:meth:`ImportWorker._left_out`), by id: of main's live heads,
# those the draft holds no head for; of the draft's, those live. Each read once in id order, the
# heads by their primary key and the job's rows and mentions by their indexes on the entity id,
# merged (``_stream``'s ``merge``).
_LEFT_OUT_OF_MAIN = text(
    f"SELECT h.entity_id FROM {_HEADS} h WHERE h.graph_id = :graph_id AND h.branch_id = :main_id "
    "AND h.entity_kind = :kind AND NOT h.is_tombstone "
    f"AND NOT EXISTS (SELECT 1 FROM {_HEADS} d WHERE d.graph_id = :graph_id "
    "AND d.branch_id = :branch_id AND d.entity_id = h.entity_id AND d.entity_kind = :kind) "
    f"AND {_NOT_NAMED} ORDER BY h.entity_id")
_LEFT_OUT_OF_DRAFT = text(
    f"SELECT h.entity_id FROM {_HEADS} h WHERE h.graph_id = :graph_id AND h.branch_id = :branch_id "
    f"AND h.entity_kind = :kind AND NOT h.is_tombstone AND {_NOT_NAMED} ORDER BY h.entity_id")
# Of ``kind``: main's live heads, the draft's live heads, and the draft's heads over a live head of
# main's (:meth:`ImportWorker._count_by_heads`).
_HEAD_COUNTS = text(
    f"SELECT (SELECT count(*) FROM {_HEADS} h WHERE h.graph_id = :graph_id AND h.branch_id = :main_id "
    "AND h.entity_kind = :kind AND NOT h.is_tombstone), "
    f"(SELECT count(*) FROM {_HEADS} d WHERE d.graph_id = :graph_id AND d.branch_id = :branch_id "
    "AND d.entity_kind = :kind AND NOT d.is_tombstone), "
    f"(SELECT count(*) FROM {_HEADS} d JOIN {_HEADS} h ON h.graph_id = :graph_id "
    "AND h.branch_id = :main_id AND h.entity_id = d.entity_id AND h.entity_kind = :kind "
    "AND NOT h.is_tombstone WHERE d.graph_id = :graph_id AND d.branch_id = :branch_id "
    "AND d.entity_kind = :kind)")
# Main's and a draft's heads among some ids.
_HEADS_AMONG = select(EntityHeadORM.branch_id, EntityHeadORM.entity_id, EntityHeadORM.entity_kind,
                      EntityHeadORM.is_tombstone).where(
    EntityHeadORM.graph_id == bindparam("graph_id"),
    EntityHeadORM.branch_id == any_(bindparam("branches", type_=ARRAY(Text))),
    EntityHeadORM.entity_id == any_(bindparam("ids", type_=ARRAY(Text))))
# A node row's resolutions that leave it naming a node later rows may point at.
_LANDED = ("create", "update", "unchanged")
# What an import's summary tallies, per row by its resolution (``deleted`` also counts what a
# replace deleted because no row named it).
_TALLIES = ("new", "updated", "unchanged", "deleted", "invalid")
#: The write gate's refusals a later row of the file can clear — a child's other parent, a loop a
#: restructure passes through on its way — for which a containment row is held back until the
#: file's other rows are in, rather than refused (:func:`_quarantine`).
_WAIT_RULES = frozenset({"second_parent", "containment_loop"})
#: A held row's retry reads every other row of the file as before it (``_earlier``'s bound).
_EVERY_ROW = 1 << 62
# Times a window's other rows are applied again after the write gate refused some of them
# (``ImportWorker._apply_window``).
_QUARANTINE_ROUNDS = 4
#: Admin → Features: reconcile an import in memory, a batch at a time (``_stage_pass``). A row that
#: changes nothing is decided before it is staged, and recorded as a slim row (``_slim_row``)
#: instead of whole and then rewritten with its resolution: a file sent again with a few percent
#: changed writes into Postgres about what changed. Read when a job starts; the job keeps the mode it
#: started in (its cursor says so) whatever the switch says later.
IN_MEMORY_SWITCH = "importInMemoryReconcile"
#: Rows of a pass decided before it judges whether deciding pays, and the share of them that must
#: have been unchanged for it to go on: an import that mostly adds (a new subtree into a large
#: graph) stops deciding early and stages the rest whole, as before.
_DECIDE_PROBE_ROWS = 20_000
_DECIDE_MIN_UNCHANGED = 0.1


class _Seen:
    """What the rows of one pass of an in-memory import have named so far, in file order — file
    ids, urns and identifier values, qualified names, the entities they matched — as a Bloom
    filter. A row may be decided unchanged before the windows only when nothing it names was named
    before it: a second row for an entity, or a name a new node takes, changes what a later row
    resolves to, and only its window sees that. A false positive only sends a row the usual way;
    nothing named is ever missed. 12 bits a name: under 1% false positives at ``capacity``."""

    _PROBES = 4

    def __init__(self, capacity: int) -> None:
        self._size = max(1 << 16, capacity * 12)
        self._bits = bytearray((self._size + 7) // 8)

    def _positions(self, name: str):
        h = hash(name) & 0xFFFF_FFFF_FFFF_FFFF
        first, step = h & 0xFFFF_FFFF, (h >> 32) | 1
        return [(first + i * step) % self._size for i in range(self._PROBES)]

    def __contains__(self, name: str) -> bool:
        return all(self._bits[p >> 3] & (1 << (p & 7)) for p in self._positions(name))

    def add(self, name: str) -> None:
        for p in self._positions(name):
            self._bits[p >> 3] |= 1 << (p & 7)


async def _in_memory_switch() -> bool:
    """Whether new imports reconcile in memory (``IN_MEMORY_SWITCH``), as the flag cache has it.
    A switch that can't be read is off: the import runs as it always has."""
    from backend.app.services.feature_flags import feature_flags
    try:
        return await feature_flags.is_enabled_self_session(IN_MEMORY_SWITCH, default=False)
    except Exception:  # noqa: BLE001 — unread is off, the way that never surprises anyone
        logger.warning("imports: the %s switch could not be read; reconciling as before",
                       IN_MEMORY_SWITCH, exc_info=True)
        return False


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def lease_job(job_id: str) -> Lease:
    """Take ``job_id`` for a caller that runs it itself rather than on the transfer lane (a tool, a
    test): as a claim does — the next epoch, running — so it runs fenced like any other. Raises
    ``ValueError`` for an unknown job."""
    async with db.graphver_session() as s:
        row = await s.get(JobORM, job_id, with_for_update=True)
        if row is None:
            raise ValueError(f"unknown job {job_id}")
        now = _now()
        row.retry_count = (row.retry_count or 0) + 1
        row.status, row.updated_at, row.error_message = "running", now, None
        row.started_at = row.started_at or now
        if row.current_phase == QUEUED:
            row.current_phase = None
        return Lease(job_id=row.id, job_type=row.job_type, epoch=row.retry_count,
                     workspace_id=row.workspace_id, graph_id=row.graph_id)


class _Position(NamedTuple):
    """Where an import job has got, as its row says."""
    cursor: Optional[str]
    summary: Dict[str, Any]
    processed: int
    total: int


def _window_after(cursor: Optional[str]) -> Tuple[Optional[str], int]:
    """The kind and row a cursor's next window starts after: ``node:<row>``/``edge:<row>`` →
    ``(kind, row)``; ``replace`` (or anything else) → ``(None, -1)``, no window left. An import
    reconciled in memory says so in its cursor: ``mnode:<row>`` for its node windows (its edges are
    staged once they are in), ``eparse:<n>`` while its edges are staged from file row ``n``.
    ``held:<row>``: the retry of the rows held back (:func:`_quarantine`), up to staged row ``row``."""
    kind, _, row = (cursor or "").partition(":")
    return (kind, int(row)) if kind in ("node", "mnode", "eparse", "edge", "held") else (None, -1)


def _sniff_format(declared: str, head: bytes) -> str | None:
    """The format an upload's first bytes say it is, when that overrides the declared one. Only a
    declared ``ndjson``/``json`` is checked — clients (the UI's own detection included) mix the two
    up: the first non-whitespace byte after an optional UTF-8 BOM decides, ``[`` for a JSON array,
    ``{`` for json-lines. ``None`` keeps the declared format; csv/tsv/xlsx are never overridden."""
    declared = (declared or "").lower()
    if declared not in ("ndjson", "json"):
        return None
    first = head.removeprefix(b"\xef\xbb\xbf").lstrip()[:1]
    sniffed = {b"[": "json", b"{": "ndjson"}.get(first, declared)
    return sniffed if sniffed != declared else None


def _chunks(seq: List[Any], size: int):
    for i in range(0, len(seq), size):
        yield seq[i:i + size]


class ReplaceBlocked(Exception):
    """A replace that would delete most of its scope and make most of it again (what it makes
    counting its refused rows that matched nothing), refused before it deletes anything. The job's
    ``summary.replaceGuard`` says what it would have done, and the limits in force."""
    code, action = "mass_delete_blocked", "allow_mass_delete"


class _MainMovedTooMuch(Exception):
    """Main changed more entities since a draft's base than the heads' correction holds
    (``GRAPHVER_HEADS_CORRECTION_MAX``): what the draft reads of main is then read by the walk."""


class ReplaceRowsRefused(Exception):
    """A replace whose file holds rows it couldn't apply (records neither a node nor an edge, or
    refused rows), stopped before it deletes anything: what those rows name may be what the file
    means to keep. Fix the rows and import the file again. ``phase``: where the rows were refused —
    ``nodes`` when any node row was, else ``edges`` (the job's own phase is where it stopped)."""
    code, action = "rows_refused", "fix_rows"

    def __init__(self, message: str, phase: Optional[str] = None):
        super().__init__(message)
        self.phase = phase


class TooManyRows(Exception):
    """A file with more rows than one import may hold (its job's ``maxRows``: the Playground's
    ``maxImportRows`` there, else ``IMPORT_MAX_ROWS``), stopped while it is read, before any window:
    nothing is built, nothing published. ``limit``: that ceiling."""
    code, action = "too_many_rows", None

    def __init__(self, limit: int):
        super().__init__(f"too_many_rows: This file has more than {limit:,} rows, the most one import "
                         "here may hold. Split it into smaller files and import each one.")
        self.limit = limit


#: The refused rows an import's report names one by one — the first it met — beside its counts.
REFUSED_EXAMPLES = 20
#: A refused row's reason, as the report quotes it.
_REASON_CHARS = 300
#: A record that is neither a node nor an edge, as the report counts it.
NOT_A_RECORD = "not_node_or_edge"
_BUDGET = re.compile(r"^(-1|\d+|\d+(\.\d+)?%)$")


def refused_budget(value: Optional[str]) -> str:
    """``maxRefusedRows`` as an import takes it, checked: how many of its file's rows may be refused
    before the import holds — ``0``, none (the default); a count, ``100``; a share of the file's
    rows, ``0.5%``; or ``-1``, any. Raises ``ValueError``, saying what it may be. ``None`` is the
    platform's (``imports.maxRefusedRows``, as this process last read it). The environment's
    ``IMPORT_MAX_REFUSED_ROWS``, when it isn't a limit, holds on any refused row rather than stop
    every import."""
    if value is None:
        from backend.app.services.settings import effective, registry, resolver

        return resolver.encode(registry().BY_KEY["imports.maxRefusedRows"],
                               effective.value("imports.maxRefusedRows"))
    return _checked_budget(str(value))


def _checked_budget(value: str) -> str:
    budget = value.strip()
    if not _BUDGET.match(budget) or (budget.endswith("%") and float(budget[:-1]) > 100):
        raise ValueError(f"maxRefusedRows {budget!r} isn't a limit: send 0 (hold on any refused row), "
                         "a count such as 100, a share of the file's rows such as 0.5%, or -1 (any)")
    return budget


def within_budget(budget: str, refused: int, rows: int) -> bool:
    """Whether ``refused`` of a file's ``rows`` rows is within ``budget`` (:func:`refused_budget`)."""
    if budget == "-1":
        return True
    if budget.endswith("%"):
        return refused <= float(budget[:-1]) / 100 * max(rows, 0)
    return refused <= int(budget)


def tally_refused(report: Optional[Dict[str, Any]], resolutions, labels: Mapping[int, str],
                  where: Optional[Mapping[int, Any]] = None) -> Optional[Dict[str, Any]]:
    """The import's report of the rows it refused — how many in all (``total``), for each reason
    (``byCode``) and each kind of row (``byKind``), what to do about each reason (``fixes``), what
    one change of the import's would find (``hints``: ``by_urn``, :data:`BY_URN`), and the first
    :data:`REFUSED_EXAMPLES`, each with its ``rowIndex``, ``kind``, ``label``, ``code`` and
    ``reason`` — with a window's refusals added. It is kept on the job's summary and committed with
    the window, so a resumed import counts every row once, and nothing reads the job's rows again to
    report them. ``labels``: what each row is called, by its index; ``where``: where it is in its
    file (``formats.AT``: a line, a sheet's row, an array's item), as ``at``."""
    refused = [r for r in resolutions if r["status"] == "invalid"]
    if not refused:
        return report
    out = {"total": 0, "byCode": {}, "rows": [], **(report or {})}
    by_code, rows = dict(out["byCode"]), list(out["rows"])
    hints = dict(out.get("hints") or {})
    by_kind = dict(out.get("byKind") or {})
    for r in refused:
        code = r.get("code") or "invalid_row"
        by_code[code] = int(by_code.get(code) or 0) + 1
        kind = r.get("kind") or "node"
        by_kind[kind] = int(by_kind.get(kind) or 0) + 1
        if r.get("hint"):                          # e.g. by_urn: what one change would find
            hints[r["hint"]] = int(hints.get(r["hint"]) or 0) + 1
        if len(rows) < REFUSED_EXAMPLES:
            reason = next((str(x) for x in r.get("reasons") or () if x), "")
            rows.append({"rowIndex": r["_row_index"], "kind": r.get("kind"),
                         "label": labels.get(r["_row_index"]) or "", "code": code,
                         "reason": reason[:_REASON_CHARS],
                         **({"at": where[r["_row_index"]]} if where and r["_row_index"] in where else {})})
    return {**out, "total": int(out["total"]) + len(refused), "byCode": by_code, "rows": rows,
            "fixes": _fixes(by_code), "byKind": by_kind, **({"hints": hints} if hints else {})}


#: What the job's summary counts of what its edge rows did to the graph's structure, beside the
#: tallies (:func:`tally_structure`); the final summary keeps those that aren't 0.
STRUCTURE = ("moved", "linksRemoved", "parallelCopies", "heldBack", "landedOnRetry")


def tally_structure(summary: Dict[str, Any], resolutions, *, retry: bool = False) -> None:
    """Add to ``summary`` what ``resolutions`` did to the graph's structure: ``moved``, the
    containment rows that moved their child, and ``linksRemoved``, the child's other links those
    moves removed (a resolution's ``unlinked``); ``parallelCopies``, the copies of a matched edge
    that no row names (its ``copies``); ``heldBack``, the rows held back (:func:`_quarantine`); and,
    of a ``retry``'s rows, ``landedOnRetry``, those that applied. A refused row counts nothing."""
    def add(key: str, n: int) -> None:
        if n:
            summary[key] = int(summary.get(key) or 0) + n

    for res in resolutions:
        if res["status"] == "held":
            add("heldBack", 1)
        elif res["status"] != "invalid":
            add("landedOnRetry", int(retry))
            add("moved", int(res["resolved_op"] == "move"))
            add("linksRemoved", int(res.get("unlinked") or 0))
            add("parallelCopies", int(res.get("copies") or 0))


def with_not_a_record(report: Optional[Dict[str, Any]], skipped: int) -> Optional[Dict[str, Any]]:
    """The report, counting the file's records that are neither a node nor an edge (counted over
    the whole file as it is read, so none is named by its row)."""
    if not skipped:
        return report
    out = {"total": 0, "byCode": {}, "rows": [], **(report or {})}
    if NOT_A_RECORD in out["byCode"]:
        return out
    by_code = {**out["byCode"], NOT_A_RECORD: skipped}
    return {**out, "total": int(out["total"]) + skipped, "byCode": by_code, "fixes": _fixes(by_code)}


def _fixes(by_code: Mapping[str, int]) -> Dict[str, str]:
    """What to do about each reason the report counts."""
    from .resolve import FIXES
    return {code: FIXES[code] for code in by_code if code in FIXES}


def _label(row: Mapping[str, Any]) -> str:
    """What a staged row is called: its name, else its key; an edge, by its type and ends."""
    named = row.get("displayName") or row.get("qualifiedName") or row.get("urn") or row.get("entity_id")
    if named or row.get("kind") != "edge":
        return str(named or "")
    ends = [row.get(k) for k in ("source", "target", "sourceUrn", "targetUrn",
                                  "source_entity_id", "target_entity_id")]
    ends = [str(e) for e in ends if e][:2]
    return f"{row.get('edgeType') or 'edge'} {' → '.join(ends)}".strip()


def where_text(row: Mapping[str, Any]) -> str:
    """Where a refused row is, as its file shows it: ``line 12``, ``Edges row 7``, ``item 3`` — else
    its ``rowIndex``."""
    return where_in_file(row.get("at")) or f"rowIndex {row['rowIndex']}"


def by_urn_cause(by_urn: int, prop: Optional[str]) -> str:
    """By a property alone (``prop``), what ``identifier=prop.<name>,urn`` would find, by their urn,
    of the rows a count before it names (``hints.by_urn``: ``by_urn`` of them), as the sentence
    that follows that count, with its leading space; "" when it would find none."""
    return (f" identifier=prop.{prop},urn would find {by_urn} of them by their urn — rows without "
            f"{prop}, and rows whose urn is an item's that has no {prop} yet (it then takes "
            "theirs): send it so, and the edges refused for their ends find them too."
            if by_urn and prop else "")


def refused_digest(report: Optional[Dict[str, Any]], examples: int = 3,
                   prop: Optional[str] = None) -> str:
    """The report in a sentence or two, for a message: its reasons by count, what one change of
    the import's would fix (the root cause: rows that have a urn but not the property it matches
    by), then its first rows."""
    if not report:
        return ""
    ranked = sorted(report["byCode"].items(), key=lambda kv: -kv[1])
    codes = ", ".join(f"{n} {code}" for code, n in ranked)
    cause = by_urn_cause(int((report.get("hints") or {}).get(BY_URN) or 0), prop)
    rows = "; ".join(
        f"{where_text(r)}{' (' + r['label'] + ')' if r.get('label') else ''}: {r['code']}"
        f"{' — ' + r['reason'] if r.get('reason') else ''}" for r in report["rows"][:examples])
    fixes = report.get("fixes") or {}
    fix = " ".join(f"To fix {code}: {fixes[code]}" for code, _n in ranked[:2] if code in fixes)
    return (f" Refused: {codes}.{cause}" + (f" First: {rows}." if rows else "")
            + (f" {fix}" if fix else ""))


#: A node row refused, by a property alone, that ``identifier=prop.<name>,urn`` would find by its urn
#: — one without the property but with a urn (``no_key``), or one whose urn is a node's that holds no
#: value yet (``two_entities``): counted on the report (``hints``) so the failure names the one
#: change that fixes them all.
BY_URN = "by_urn"


async def _stage_rows(s, job_id: str, rows: List[Dict[str, Any]]) -> None:
    """Stage ``rows`` of the job — the parse's, or :func:`_whole_row`'s and ``_slim_row``'s shapes —
    in ``s``, ``_PARSE_BATCH`` a statement (:data:`_STAGE_ROWS`)."""
    for chunk in _chunks(rows, _PARSE_BATCH):
        await s.execute(_STAGE_ROWS, {
            "job_id": job_id, "idx": [r["row_index"] for r in chunk], "kinds": [r["kind"] for r in chunk],
            "raws": [json.dumps(r["raw"]) for r in chunk],
            "eids": [r.get("matched_entity_id") for r in chunk],
            "ops": [r.get("resolved_op") for r in chunk], "statuses": [r.get("status") for r in chunk],
            "reasons": [json.dumps(r["reasons"]) if r.get("reasons") else None for r in chunk],
            "codes": [r.get("code") for r in chunk]})


def _with_raw(stmt):
    """``stmt``, a select of a job's staged rows that reads :data:`_RAW`, with each row's payload
    joined beside it. For a read of the job's rows once a run; a window's or a page's own rows
    read theirs by index (:func:`staged_payloads`)."""
    return stmt.select_from(ImportRowORM).outerjoin(ImportRowPayloadORM, and_(
        ImportRowPayloadORM.job_id == ImportRowORM.job_id,
        ImportRowPayloadORM.row_index == ImportRowORM.row_index))


async def staged_payloads(s, job_id: str, rows) -> Dict[int, Dict[str, Any]]:
    """``{row_index: payload}`` for ``rows``, ``(row_index, raw)`` pairs of the job's staged rows
    as ``import_rows`` holds them: a row's own ``raw`` when it holds one (staged before
    ``import_row_payloads``), else the payload beside it, read for just those rows; ``{}`` for an
    empty one."""
    out = {idx: raw for idx, raw in rows if raw is not None}
    rest = [idx for idx, raw in rows if raw is None]
    for chunk in _chunks(rest, _PERSIST_BATCH):
        out.update((await s.execute(_PAYLOADS, {"job_id": job_id, "idx": chunk})).all())
    return {idx: out.get(idx) or {} for idx, _raw in rows}


async def _persist_mentions(s, job_id: str, resolutions) -> None:
    """Record, in ``s`` (the window's transaction), the live entities the rows name besides what
    they matched (``mentions``: an edge's ends, what a refused row names by its keys) that no row
    of this import matched: its replace keeps them (:meth:`ImportWorker._unmatched`), and nothing
    else reads them, so only a replace writes them. Those a row matched are kept already, so a file
    that lists every node it links writes none."""
    named = sorted({m for r in resolutions for m in r.get("mentions") or ()})
    for chunk in _chunks(named, _PERSIST_BATCH):
        await s.execute(_KEEP_MENTIONS, {"job_id": job_id, "ids": chunk})


class IdentifierMatchedNothing(Exception):
    """A replace whose first node window, however many rows it holds, found an entity for almost
    none of them: by its identifier, the file very likely names its entities by another key.
    Stopped there."""
    code, action = "identifier_matched_nothing", "identifier"


def platform_limits() -> Dict[str, Any]:
    """The replace guard's limits as the platform sets them (``imports.guardMinLive``,
    ``imports.guardDeleteShare``, ``imports.guardCreateShare``, ``imports.minMatchShare``, as this
    process last read them): a job made before its data source's were kept on it runs under
    these."""
    from backend.app.services.settings import effective

    limits = {"minLive": effective.value("imports.guardMinLive"),
              "deleteFraction": effective.value("imports.guardDeleteShare"),
              "createFraction": effective.value("imports.guardCreateShare"),
              "minMatchFraction": effective.value("imports.minMatchShare")}
    return {**limits, "sources": dict.fromkeys(limits, "platform")}


def replace_verdict(live: int, deletes: int, creates: int, *, allowed: bool,
                    limits: Optional[Dict[str, Any]] = None,
                    guard: Optional[bool] = None) -> Dict[str, Any]:
    """The replace guard on a scope of ``live`` entities, before the import, from which a replace
    would delete ``deletes`` and into which it made ``creates`` (with its refused rows that matched
    nothing, which the identifier found no entity for, as a create): ``state`` ``off`` (the guard,
    ``guard``, is off), ``passed``, ``overridden`` (past the limits, and sent with allowMassDelete)
    or ``blocked``, with the counts, the limits in force and where each came from. ``limits`` and
    ``guard`` are the job's, kept from its graph's; left out, the platform's
    (``imports.replaceGuard``)."""
    from backend.app.services.settings import effective

    limits = limits or platform_limits()
    guard = effective.value("imports.replaceGuard") if guard is None else guard
    names = ("minLive", "deleteFraction", "createFraction")
    in_force = {name: limits[name] for name in names}
    past = (live > 0 and live >= in_force["minLive"]
            and deletes >= in_force["deleteFraction"] * live
            and creates >= in_force["createFraction"] * live)
    state = ("off" if not guard else "passed" if not past
             else "overridden" if allowed else "blocked")
    sources = limits.get("sources") or {}
    return {"state": state, "live": live, "deletes": deletes, "creates": creates,
            "limits": in_force, "sources": {name: sources.get(name, "platform") for name in names}}


def _first_layer_id(layers: List[dict]) -> str:
    """The view's first layer (order 0). Stable sort keeps list order on ties / missing order."""
    return sorted(
        layers, key=lambda l: l.get("order") if isinstance(l.get("order"), (int, float)) else 0
    )[0]["id"]


def _match_layer_signal(signal, layers: List[dict], fallback_id: Optional[str]) -> Optional[str]:
    """Resolve a row's ``layerAssignment`` signal to a layer id: an exact layer-id match wins, then
    a case-insensitive layer-NAME match; otherwise the ``fallback_id`` (the view's first layer)."""
    if signal:
        s = str(signal).strip()
        for layer in layers:
            if layer.get("id") == s:
                return layer["id"]
        sl = s.lower()
        for layer in layers:
            if str(layer.get("name") or "").strip().lower() == sl:
                return layer["id"]
    return fallback_id


def compute_import_root_assignments(
    created_nodes: List[Dict[str, Any]],
    batch_edges: List[tuple],
    containment_types,
    layers: List[dict],
    existing_assignments: Dict[str, Any],
    *,
    now: str = None,
    spec=None,
) -> Dict[str, dict]:
    """The NEW canonical assignment entries (``key -> LayerAssignmentEntry``) to add for a view-scoped
    import's newly-created **top-level** entities — so a curated view renders them immediately.

    ``created_nodes`` are ``{eid, urn, layer_signal}`` for the batch's create-node ops; ``batch_edges``
    are ``(src_eid, tgt_eid, edge_type)`` for its create-edge ops. TOP-LEVEL = a created node that is
    NOT the child (containment-edge target) of any edge in the batch. A created node's containment
    parent edge is ALWAYS itself new (the edge references the new node's fresh eid), so the batch's own
    edges fully determine parentage — this subsumes the "descendant of an already-in-scope root" case
    (any such descendant has a batch parent edge). Descendants therefore get NO entry: containment
    inheritance places them under their root at read time.

    Never overwrites an ``existing_assignments`` key. The key is the node's projection key — its
    ``urn``, or ``gv:<eid>`` when it has none (mirrors the projector's node key). Target layer is the
    row's ``layerAssignment`` signal when it names a layer id / name in ``layers``, else the first
    layer. ``assignedBy`` is ``'import'``, ``inheritsChildren`` true. Returns ``{}`` when there are no
    layers to place into or no new roots.

    ``spec`` (the view's ``view_placement.PlacementSpec``, passed for an Add-more import) skips, in an
    OPEN view, a root the view already shows by its own stamp or a layer's rule
    (``suggest_placement``): the pin would change nothing on the canvas, and each one is an entry in
    the layout every open of the draft reads. Every entry still written is the one written without
    ``spec``. A curated view shows only what it places, so it is pinned as before.
    """
    valid_layers = [l for l in (layers or []) if isinstance(l, dict) and l.get("id")]
    if not valid_layers:
        return {}
    open_spec = spec if spec is not None and spec.scope != "curated" else None
    cont = {str(t).strip().upper() for t in (containment_types or [])}
    child_eids = {tgt for (_src, tgt, etype) in batch_edges
                  if tgt is not None and str(etype).strip().upper() in cont}
    fallback_id = _first_layer_id(valid_layers)
    stamp = now or _now()
    new_entries: Dict[str, dict] = {}
    for node in created_nodes:
        eid = node.get("eid")
        if eid in child_eids:                        # has a containment parent in the batch → inherits
            continue
        key = node.get("urn") or f"gv:{eid}"
        if key in existing_assignments or key in new_entries:
            continue                                 # never overwrite an existing / already-added entry
        signal = node.get("layer_signal")
        if open_spec is None:
            layer_id = _match_layer_signal(signal, valid_layers, fallback_id)
        else:
            layer_id, pin = suggest_placement(open_spec, _root_facts(node, key),
                                              _match_layer_signal(signal, valid_layers, None), fallback_id)
            if not pin:
                continue                             # the view's own stamp or rule shows it already
        new_entries[key] = {
            "layerId": layer_id,
            "inheritsChildren": True,
            "assignedBy": "import",
            "assignedAt": stamp,
        }
    return new_entries


def _root_facts(node: Dict[str, Any], key: str) -> NodeFacts:
    """What the placement contract reads about a root an import created (``created_node_facts``)."""
    signal = node.get("layer_signal")
    tags = node.get("tags")
    return NodeFacts(
        urn=key,
        entity_type=node.get("entity_type") or "",
        display_name=node.get("display_name"),
        tags=frozenset(t for t in tags if isinstance(t, str)) if isinstance(tags, list) else frozenset(),
        properties=node.get("properties") if isinstance(node.get("properties"), dict) else {},
        stamp=signal if isinstance(signal, str) and signal else None,
    )


def contract_import_root_assignments(
    created_nodes: List[Dict[str, Any]],
    batch_edges: List[tuple],
    spec,
    containment: Dict[str, bool],
    layers: List[dict],
    existing_assignments: Dict[str, Any],
    *,
    now: str = None,
) -> Dict[str, dict]:
    """:func:`compute_import_root_assignments` under the placement contract
    (``placementContractEnabled``).

    ``spec`` is the view's ``view_placement.PlacementSpec``; ``containment`` is
    ``{EDGE_TYPE: child is source}`` from the ontology, so a root is found with the containment
    DIRECTION (a ``BELONGS_TO`` child is the edge's source, not its target). Each root goes through
    ``suggest_placement``: the row's ``layerAssignment`` signal is the chosen layer when it names a
    layer id or name, else the contract decides (a stamp or rule in an open view; in a curated one
    the first layer by order when nothing else places it). An entry is written only when the view is
    curated or the contract would not already put the root there. Keys and entries otherwise as
    :func:`compute_import_root_assignments`.
    """
    valid_layers = [l for l in (layers or []) if isinstance(l, dict) and l.get("id")]
    if not valid_layers:
        return {}
    child_eids = set()
    for src, tgt, etype in batch_edges:
        child_is_source = containment.get(str(etype).strip().upper())
        if child_is_source is not None:
            child_eids.add(src if child_is_source else tgt)
    child_eids.discard(None)
    stamp = now or _now()
    new_entries: Dict[str, dict] = {}
    for node in created_nodes:
        eid = node.get("eid")
        if eid in child_eids:                        # has a containment parent in the batch → inherits
            continue
        key = node.get("urn") or f"gv:{eid}"
        if key in existing_assignments or key in new_entries:
            continue                                 # never overwrite an existing / already-added entry
        layer_id, pin = suggest_placement(spec, _root_facts(node, key),
                                          _match_layer_signal(node.get("layer_signal"), valid_layers, None))
        if pin:
            new_entries[key] = {
                "layerId": layer_id,
                "inheritsChildren": True,
                "assignedBy": "import",
                "assignedAt": stamp,
            }
    return new_entries


class ImportWorker:
    def __init__(self, versioning, store, scope=None, ontology=None, facts: bool = True,
                 node_identity=None, auto_publish: bool = False) -> None:
        self._svc = versioning
        self._store = store
        # An import that publishes itself (``autoPublish``): its draft merges as soon as it is
        # done, so nobody opens its change list — none is built ahead (``_keep_change_list``).
        self._auto_publish = auto_publish
        self._scope = scope          # view scope for scoped replace ({assigned_urns, ...}) | None
        self._ontology = ontology    # {node_types, edge_types} for the per-row gate | None
        # The data source's node-identity mapping (ResolvedNodeIdentity | None): each window's
        # nodes get their own name / identity properties as they are written (apply_ops binds).
        self._node_identity = node_identity
        # Raw facts for the post-commit layout write-back (view-scoped imports): the created NODE
        # entities ({eid, urn, layer_signal}) and the create-edge triples. Derived once the import
        # is built (_derive_facts); the ImportExportService hands them to the injected layout
        # writer. ``facts=False`` (no view to write them to) derives none.
        self._facts = facts
        self.created_node_facts: List[Dict[str, Any]] = []
        self.batch_edge_facts: List[tuple] = []
        # The job's lease (``run`` takes it), and its cursor as this worker last read it or staged
        # rows past it (what a parse batch's checkpoint expects to find).
        self._lease: Optional[Lease] = None
        self._cursor: Optional[str] = None
        # Rows of the file a previous run of the job already staged: a resumed parse skips them.
        self._skip = 0
        # The job's identity state (``_identity_state``): the file entity ids of the nodes its
        # committed windows matched or created, by the ids the server gave them; the second names
        # (an identifier value beside a different urn) rows gave those nodes; what the graph
        # derives node ids in; the property the data source identifies nodes by; the team keys
        # of the file's values.
        self._created_from: Dict[str, str] = {}
        self._aliases: Dict[str, str] = {}
        self._id_scope: str = ""
        self._identity_prop: Optional[str] = None
        self._keys: Optional[KeyIndex] = None
        self._canon: Dict[str, str] = _canonical_map((ontology or {}).get("node_types"))
        self._identity_read = False
        # What the job's rows find their entities by (identifier.py): the job's, once it is read.
        self._identifier: str = identifiers.platform_default()
        # The job's reconcile mode, and whether a replace may delete past the replace guard.
        self._reconcile_mode = "upsert"
        self._allow_mass_delete = False
        # How many of the file's rows may be refused before the import holds (refused_budget).
        self._refused_budget = refused_budget(None)
        # The most rows its file may hold (the job's ``maxRows``, else ``IMPORT_MAX_ROWS``; 0: no
        # limit): past it, the file's read stops (TooManyRows).
        self._max_rows = config.IMPORT_MAX_ROWS
        # Every node row must give its thing's urn or identifier value (the job's
        # ``identityRequired``: an import into the Playground) — ``resolve_rows``.
        self._identity_required = False
        # What a replace may delete: "all" in its scope the file leaves out, or "keyed" — by a
        # property, only the nodes that hold it, and the edges between two of them.
        self._replace_scope = "all"
        # The replace guard's and fail-fast's limits, and the guard's switch: the job's (its graph's
        # when it was made), with where each came from; a switch the job doesn't keep is the
        # platform's. The most properties its graph's imports may match by, likewise.
        self._limits: Dict[str, Any] = platform_limits()
        self._guard: Optional[bool] = None
        self._max_properties: Optional[int] = None
        # identifier=prop.<name>: the property, and the nodes the draft holds a value of it for
        # beyond what main's index says (its own changes, this job's windows, and the nodes main
        # changed after the draft's base), both ways; and the main commit those last are read to
        # (None on main, whose index is its view).
        self._prop: Optional[str] = None
        # identifier=prop.<name>,urn: a row that doesn't carry the property is found by its urn.
        self._urn_fallback = False
        # The keys of the node rows this import refused (a urn, the file's entity_id, the matching
        # property's value) -> (where that row is in the file, its code): an edge end one of them
        # was is refused as end_refused, naming the row to fix. Read again by a resumed run; at most
        # _REFUSED_NAMES_MAX keys, past which an end is just end_not_found.
        self._refused_names: Dict[str, Tuple[str, str]] = {}
        self._prop_of: Dict[str, Optional[str]] = {}
        self._prop_holders: Dict[str, set] = {}
        self._prop_seq: Optional[int] = None
        # Reconciling in memory: the file (read again for the edges), and per pass ("node",
        # "edge") what its rows have named — only for a pass this run started — whether it is still
        # deciding, and how many rows it decided and found unchanged.
        self._source: Tuple[Optional[str], Optional[str]] = (None, None)
        self._seen: Dict[str, _Seen] = {}
        self._deciding: Dict[str, bool] = {}
        self._decided: Dict[str, List[int]] = {}

    async def run(self, job_id: str, *, lease: Optional[Lease] = None) -> Dict[str, int]:
        """Run the import job to the end on ``lease`` — the transfer lane's; called without one,
        the job is taken here (:func:`lease_job`) — resuming from its cursor. Returns its tallies.
        Raises :class:`Superseded` once the job is no longer this worker's."""
        self._lease = lease or await lease_job(job_id)
        job = await self._job(job_id)
        graph_id, branch_id = job["graph_id"], job["branch_id"]
        self._identifier = job.get("identifier") or identifiers.platform_default()
        self._reconcile_mode = job.get("reconcile_mode") or "upsert"
        self._allow_mass_delete = bool(job.get("allow_mass_delete"))
        self._limits = (job.get("import_settings") or {}).get("replaceLimits") or platform_limits()
        self._refused_budget = refused_budget((job.get("import_settings") or {}).get("maxRefusedRows"))
        self._replace_scope = (job.get("import_settings") or {}).get("replaceScope") or "all"
        self._max_rows = (job.get("import_settings") or {}).get("maxRows", config.IMPORT_MAX_ROWS)
        self._identity_required = bool((job.get("import_settings") or {}).get("identityRequired"))
        self._guard = (job.get("import_settings") or {}).get("replaceGuard")
        self._max_properties = (job.get("import_settings") or {}).get("maxMatchingProperties")
        actor = await self._branch_owner(graph_id, branch_id)
        self._source = (job["source_uri"], job["import_format"])

        await self._lease.retry_transient(
            lambda: self._stage(job_id, job["source_uri"], job["import_format"], graph_id, branch_id))
        try:
            summary = await self._resolve_and_build(
                job_id, graph_id, branch_id, actor, job.get("reconcile_mode") or "upsert")
        except (ReplaceBlocked, ReplaceRowsRefused):
            # Refused before it deleted anything: what it made is on the draft for review, so it is
            # placed in the draft's view as a completed run's is.
            if self._facts:
                await self._derive_facts(job_id, graph_id, branch_id)
            raise
        if self._facts:
            await self._derive_facts(job_id, graph_id, branch_id)
        # A replace keeps the replace guard's verdict beside its tallies.
        guard = ((await self._position(job_id)).summary.get("replaceGuard")
                 if self._reconcile_mode == "replace" else None)
        if not self._auto_publish:
            # What it changed, ready before it says it is done: whoever opens the draft then reads
            # the kept list instead of counting half a million changes while they wait.
            async with db.graphver_session() as s:
                await self._lease.checkpoint(s, current_phase="changes")
            await self._keep_change_list(graph_id, branch_id)
        if not await self._lease.finish("completed", progress=100,
                                        summary={**summary, "replaceGuard": guard} if guard else summary):
            raise Superseded(f"import job {job_id} (epoch {self._lease.epoch}) was taken over "
                             "before it could finish")
        return summary

    async def _keep_change_list(self, graph_id: str, branch_id: str) -> None:
        """What the import changed, built now and kept for whoever opens it next
        (``change_sets.py``): a draft's change list and its tree, as its Changes tab and its review
        open them; on ``main``, its newest revisions. Best-effort: the import is done either way."""
        if not hasattr(self._svc, "keep_change_sets"):
            return
        try:
            async with db.graphver_session() as s:
                branch = await s.get(BranchORM, branch_id)
            if branch is None:
                return
            if branch.kind == "main":
                await self._svc.keep_recent_revisions(graph_id)
            else:
                await self._svc.keep_change_sets(
                    graph_id=graph_id, branch_id=branch_id,
                    containment_edge_types=(self._ontology or {}).get("containment") or [])
        except Exception:  # noqa: BLE001 — built when first opened instead
            logger.warning("keeping the change list of import into %s failed", branch_id, exc_info=True)

    # ------------------------------------------------------------------ #
    async def _job(self, job_id: str) -> Dict[str, Any]:
        async with db.graphver_session() as s:
            row = await s.get(JobORM, job_id)
            if row is None:
                raise ValueError(f"unknown import job {job_id}")
            return {"graph_id": row.graph_id, "branch_id": row.branch_id,
                    "source_uri": row.source_uri, "import_format": row.import_format,
                    "reconcile_mode": row.reconcile_mode, "identifier": row.identity_strategy,
                    "allow_mass_delete": row.allow_mass_delete,
                    "import_settings": row.import_settings}

    async def _position(self, job_id: str) -> _Position:
        """Where the job has got, read afresh by every unit of work: a unit retried after a fault
        whose commit landed after all then carries on past it instead of doing it again. Raises
        :class:`Superseded` when the row is no longer this worker's."""
        async with db.graphver_session() as s:
            row = (await s.execute(select(
                JobORM.last_cursor, JobORM.summary, JobORM.processed, JobORM.total,
                JobORM.retry_count, JobORM.status).where(JobORM.id == job_id))).one()
        if (row.retry_count, row.status) != (self._lease.epoch, "running"):
            raise Superseded(f"import job {job_id} (epoch {self._lease.epoch}) is no longer this "
                             "worker's")
        self._cursor = row.last_cursor
        return _Position(row.last_cursor, dict(row.summary) if isinstance(row.summary, dict) else {},
                         row.processed or 0, row.total or 0)

    async def _branch_owner(self, graph_id: str, branch_id: str) -> str:
        async with db.graphver_session() as s:
            branch = await s.get(BranchORM, branch_id)
            return (branch.owner if branch else None) or "system"

    async def _reject_binary(self, source_uri: str) -> bytes:
        """Fail fast with a clear message on a binary (non-text) file — uploading an Excel
        workbook (.xlsx/.xls) instead of CSV is a common mistake that would otherwise parse into
        meaningless rows. Raised in the normal flow (not inside a generator) so the message
        surfaces on the job. Returns the first chunk for the format sniff."""
        async with contextlib.aclosing(open_source(self._store, source_uri)) as chunks:
            async for chunk in chunks:
                if chunk[:4] in (b"PK\x03\x04", b"PK\x05\x06"):
                    raise ValueError(
                        "This looks like an Excel workbook (.xlsx). Please open it and 'Save As' "
                        "CSV (UTF-8), then import that file — spreadsheet workbooks aren't supported yet.")
                if chunk[:4] == b"\xd0\xcf\x11\xe0":
                    raise ValueError(
                        "This looks like a legacy Excel file (.xls). Please save it as CSV and import that.")
                return chunk  # only the first chunk is needed to sniff the file type
        return b""

    async def _stage(self, job_id: str, source_uri: str, fmt: str, graph_id: Optional[str] = None,
                     branch_id: Optional[str] = None) -> None:
        """Parse the file into ``import_rows`` from where an earlier run of the job got to, then
        point the job at its first window (``node:-1``), with how many rows it has (``total``).
        Nothing to do once the job is past parsing. A new job reconciles in memory instead
        (:meth:`_stage_pass`, cursor ``mparse``) when :meth:`_in_memory_wanted` says it should."""
        pos = await self._position(job_id)
        cursor = pos.cursor
        if cursor is None and graph_id and await self._in_memory_wanted(graph_id, branch_id):
            cursor = "mparse:0"
        if cursor is not None and cursor.startswith("mparse:"):
            snap = await open_snapshot(graph_id=graph_id, branch_id=branch_id)
            await self._decide_state(snap, graph_id, branch_id)
            await self._stage_pass(job_id, snap, "node", int(cursor.partition(":")[2]))
            return
        if cursor is not None and not cursor.startswith("parse:"):
            return
        self._skip = int(cursor.partition(":")[2]) if cursor else 0
        staged, skipped = await self._parse(job_id, source_uri, fmt)
        # Records that are neither a node nor an edge, kept on the job (a replace refuses them).
        tally = {"summary": {**pos.summary, "skipped": skipped}} if skipped else {}
        async with db.graphver_session() as s:
            await self._lease.checkpoint(s, expect_cursor=self._cursor, last_cursor="node:-1",
                                         total=staged, current_phase="nodes", **tally)
        self._cursor = "node:-1"

    async def _reader(self, job_id: str, source_uri: str, fmt: str):
        """``(adapter, native)``: what reads the file's records, and whether they are a view
        package's lines (which may be format 2) — checked first, so a file that can't be imported
        fails before anything is staged."""
        # xlsx IS a zip (PK); its adapter reads it natively. A view package's data is NDJSON read out
        # of its archive (uploads.open_source): nothing to sniff, and no second spool to sniff it.
        if (fmt or "").lower() != "xlsx" and not is_archive_source(source_uri):
            head = await self._reject_binary(source_uri)
            sniffed = _sniff_format(fmt, head)
            if sniffed:
                logger.info("import job %s: declared format %r overridden to %r by the content sniff",
                            job_id, fmt, sniffed)
                fmt = sniffed
        if (fmt or "").lower() in WHOLE_FILE_FORMATS:     # read whole: refuse one too large to hold
            reason = too_large(await source_size(self._store, source_uri), fmt)
            if reason:
                raise ValueError(reason)
        return get_adapter(fmt), is_archive_source(source_uri)

    async def _parse(self, job_id: str, source_uri: str, fmt: str) -> Tuple[int, int]:
        """Stage the file's rows past those already staged. Returns how many rows the file has, and
        how many of its records are neither a node nor an edge — counted over the whole file, a
        resumed parse's already staged part too."""
        adapter, native = await self._reader(job_id, source_uri, fmt)
        batch: List[Dict[str, Any]] = []
        idx = skipped = 0
        # Closed however the parse ends, so a package's spool goes with it.
        async with contextlib.aclosing(open_source(self._store, source_uri)) as chunks:
            async for page in _record_pages(adapter, chunks):
                # Normalizing is per-row Python work: a page at a time, off the event loop.
                rows, page_skipped = await asyncio.to_thread(_normalize_page, page, native)
                skipped += page_skipped
                for kind, row in rows:
                    if idx >= self._skip:              # below it: staged by an earlier run of the job
                        batch.append({"job_id": job_id, "row_index": idx, "kind": kind, "raw": row})
                    idx += 1
                self._within_ceiling(idx)
                if len(batch) >= _PARSE_BATCH:
                    await self._flush(batch)
                    batch = []
        if batch:
            await self._flush(batch)
        return idx, skipped

    def _within_ceiling(self, rows: int) -> None:
        """Stop the file's read once it is past the most rows one import may hold
        (:class:`TooManyRows`): it is read before any window, so nothing is built."""
        if self._max_rows and rows > self._max_rows:
            raise TooManyRows(self._max_rows)

    async def _in_memory_wanted(self, graph_id: str, branch_id: str) -> bool:
        """Whether a new job reconciles in memory: the switch is on, its types match imports by no
        team key (those match across the whole file: only the windows can see that), and the draft
        holds nodes for its rows to be unchanged against — a first load into an empty graph is all
        new, so deciding would only add reads."""
        if not await _in_memory_switch():
            return False
        onto = self._ontology or {}
        if KeyIndex(onto.get("keys"), onto.get("unique")):
            return False
        snap = await open_snapshot(graph_id=graph_id, branch_id=branch_id)
        async with contextlib.aclosing(snap.iter_live("node", limit=1)) as pages:
            async for _page in pages:
                return True
        return False

    async def _decide_state(self, snap, graph_id: str, branch_id: str) -> None:
        """What a batch is resolved against in memory before any window (as
        :meth:`validation_state`, with no team keys): what the graph derives node ids in, and the
        data source's identifier property. The links earlier windows leave come later, read by the
        first window (:meth:`_identity_state`) — slim rows' among them."""
        from backend.app.services.node_identity import identity_property
        self._graph_id, self._branch_id = graph_id, branch_id
        self._id_scope = await self._svc.identity_scope(graph_id)
        self._identity_prop = identity_property(self._node_identity)
        self._settle_identifier()
        await self._prop_state(snap, graph_id, branch_id, build=True)

    async def _stage_pass(self, job_id: str, snap, kind: str, resume: int) -> None:
        """Stage the file's ``kind`` rows from file row ``resume``, a batch at a time, each batch
        decided in memory first (:meth:`_decide`): an unchanged row as a slim row, already
        resolved (counted on the job as it is staged); every other row whole, for its window. Then
        point the job at the pass's windows: ``mnode:-1`` with how many rows the file has (nodes),
        or ``edge:-1`` (edges). Each batch commits with the job's cursor (``mparse:<n>`` /
        ``eparse:<n>``: the file read up to row n), so a resumed pass stages from there."""
        source_uri, fmt = self._source
        adapter, native = await self._reader(job_id, source_uri, fmt)
        if resume == 0:                         # this run starts the pass: it decides
            capacity = max(1 << 16, await source_size(self._store, source_uri) // 25)
            self._seen[kind], self._deciding[kind], self._decided[kind] = _Seen(capacity), True, [0, 0]
        elif kind not in self._seen:            # resumed by another run: nothing more is decided
            self._deciding[kind] = False
        prefix, done = ("mparse", "mnode:-1") if kind == "node" else ("eparse", "edge:-1")
        pos = await self._position(job_id)
        summary, processed = dict(pos.summary), pos.processed
        pending: List[Dict[str, Any]] = []
        idx = skipped = 0
        async with contextlib.aclosing(open_source(self._store, source_uri)) as chunks:
            async for page in _record_pages(adapter, chunks):
                rows, page_skipped = await asyncio.to_thread(_normalize_page, page, native)
                skipped += page_skipped
                for row_kind, row in rows:
                    if row_kind == kind and idx >= resume:
                        pending.append({**row, "_row_index": idx})
                    idx += 1
                    if len(pending) >= config.IMPORT_COMMIT_WINDOW:     # a window's worth
                        summary, processed = await self._flush_decided(
                            job_id, snap, kind, pending, summary, processed, f"{prefix}:{idx}")
                        pending = []
                self._within_ceiling(idx)
        end: Dict[str, Any] = {"current_phase": f"{kind}s"}
        if kind == "node":
            end["total"] = idx
            if skipped:         # records that are neither a node nor an edge (a replace refuses them)
                summary = {**summary, "skipped": skipped}
        await self._flush_decided(job_id, snap, kind, pending, summary, processed, done, **end)
        decided, unchanged = self._decided.get(kind) or [0, 0]
        logger.info("import job %s: %d %s row(s) decided in memory, %d of them unchanged and staged "
                    "slim", job_id, decided, kind, unchanged)

    async def _flush_decided(self, job_id: str, snap, kind: str, rows: List[Dict[str, Any]],
                             summary: Dict[str, Any], processed: int, cursor: str,
                             **values) -> Tuple[Dict[str, Any], int]:
        """Decide ``rows`` and stage them — the slim and the whole together — with the job's
        checkpoint (``cursor``, the tallies and progress the slim rows add) in ONE transaction,
        fenced like :meth:`_flush`. Returns the tallies and progress as the row now holds them."""
        slim, whole = await self._decide(snap, kind, rows) if rows else ([], [])
        summary = dict(summary)
        for _row, res in slim:
            summary[res["status"]] = int(summary.get(res["status"]) or 0) + 1
        tally_structure(summary, [res for _row, res in slim])
        processed += len(slim)
        staged = [self._slim_row(job_id, kind, row, res) for row, res in slim] + [
            _whole_row(job_id, kind, row) for row in whole]
        self._lease.check()
        async with db.graphver_session() as s:
            await _stage_rows(s, job_id, staged)
            if self._reconcile_mode == "replace":     # only a replace reads them (_unmatched)
                await _persist_mentions(s, job_id, [res for _row, res in slim])
            await self._lease.checkpoint(s, expect_cursor=self._cursor, last_cursor=cursor,
                                         processed=processed, summary=summary, **values)
        self._cursor = cursor
        return summary, processed

    async def _decide(self, snap, kind: str, rows: List[Dict[str, Any]]):
        """``(slim, whole)``: which of a batch's rows change nothing, as ``(row, resolution)``,
        and the rest. The batch is resolved in memory against the draft as it now stands, exactly
        as its windows would resolve it (``resolve_rows``, with the same lookups); a row is taken as
        unchanged only when that is the resolution AND nothing it names was named by a row before
        it (:class:`_Seen`) — then no earlier window can have changed what it resolves to. Once a
        pass finds deciding doesn't pay (``_DECIDE_PROBE_ROWS``), it stages the rest whole."""
        seen = self._seen.get(kind)
        if seen is None or not self._deciding.get(kind):
            return [], rows
        with snap.reading_once():
            lookups = await (self._node_lookups if kind == "node" else self._edge_lookups)(snap, rows)
        lookups.update(created_from=self._created_from, keys=self._keys, earlier={})
        ops, resolutions = await asyncio.to_thread(self.resolve, rows, lookups)
        by_index = {res["_row_index"]: res for res in resolutions}
        # The child each containment row's link holds: the one it matched, or the one it moves.
        child_of = {link: child for child, held in (lookups.get("links") or {}).items() for link in held}
        child_of.update((_written(op), op["entity_id"]) for op in ops if op["op"] == "move")
        slim, whole = [], []
        for row in rows:
            res = by_index[row["_row_index"]]
            names = self._names(kind, row, res, child_of.get(res["matched_entity_id"]))
            fresh = not any(name in seen for name in names)
            for name in names:
                seen.add(name)
            (slim.append((row, res)) if fresh and res["resolved_op"] == "unchanged" else whole.append(row))
        counts = self._decided[kind]
        counts[0] += len(rows)
        counts[1] += len(slim)
        if counts[0] >= _DECIDE_PROBE_ROWS and counts[1] < counts[0] * _DECIDE_MIN_UNCHANGED:
            self._deciding[kind] = False
            logger.info("import: %d of the first %d %s rows were unchanged; the rest are staged "
                        "whole, for their windows", counts[1], counts[0], kind)
        return slim, whole

    def _names(self, kind: str, row: Dict[str, Any], res: Dict[str, Any],
               child: Optional[str] = None) -> List[str]:
        """What a row names, for :class:`_Seen`: an entity's ids — its own file id, the entity it
        matched — and for a node the pointers its urn and identifier value make, and its qualified
        name (a node another row makes with it leaves it naming neither); for a containment row,
        the ``child`` it places (a row moving it elsewhere changes where a later row finds it)."""
        names: List[str] = ["c:" + child] if child else []
        if kind == "node":
            ident = (key_value((row.get("properties") or {}).get(self._identity_prop))
                     if self._identity_prop else None)
            names += ["p:" + n for n in pointers(row.get("urn"), ident)]
            if row.get("qualifiedName"):
                names.append("q:" + str(row["qualifiedName"]))
            if self._prop and (v := key_value((row.get("properties") or {}).get(self._prop))):
                names.append("v:" + v)
        if row.get("entity_id"):
            names.append("e:" + str(row["entity_id"]))
        if res.get("matched_entity_id"):
            names.append("e:" + str(res["matched_entity_id"]))
        return names

    def _slim_row(self, job_id: str, kind: str, row: Dict[str, Any], res: Dict[str, Any]) -> Dict[str, Any]:
        """The staged row of a row decided unchanged: already resolved, with its matched entity
        (what a replace's absence check and a later row naming it again read), and of the row only
        the links a node leaves for the rows after it (:meth:`_identity_state`) — the file's own id
        for it when that is not its id, and an identifier value beside its urn. Nothing else reads
        an unchanged row (the preview lists the rows that change something), so usually ``{}``."""
        raw: Dict[str, Any] = {}
        if kind == "node":
            fid = row.get("entity_id")
            if fid and fid != res["matched_entity_id"]:
                raw["entity_id"] = fid
            ident = self._identity_prop
            value = (row.get("properties") or {}).get(ident) if ident else None
            if value is not None and row.get("urn"):
                raw.update(urn=row["urn"], properties={ident: value})
        staged = {"job_id": job_id, "row_index": row["_row_index"], "kind": kind, "raw": raw,
                  "matched_entity_id": res["matched_entity_id"], "resolved_op": res["resolved_op"],
                  "status": res["status"]}
        if res["reasons"]:
            staged["reasons"] = res["reasons"]
        if res.get("code"):
            staged["code"] = res["code"]
        return staged

    async def _stage_edges(self, job_id: str, snap, graph_id: str, branch_id: str, resume: int) -> None:
        """An in-memory import's edge rows, staged once its node windows are in (or from file row
        ``resume``, resumed): decided against the nodes as they now stand, with the links this
        job's node rows left."""
        if not self._identity_read:
            await self._identity_state(job_id, snap, graph_id, branch_id)
            self._identity_read = True
        await self._stage_pass(job_id, snap, "edge", resume)

    async def _flush(self, batch: List[Dict[str, Any]]) -> None:
        """Stage a batch of parsed rows — batched multi-row INSERTs, no ORM object per row — and
        move the job's cursor past them in the SAME transaction, fenced: each row is staged once,
        by whichever run of the job got to it, and a superseded worker's batch rolls back."""
        self._lease.check()
        cursor = f"parse:{batch[-1]['row_index'] + 1}"
        async with db.graphver_session() as s:
            await _stage_rows(s, batch[0]["job_id"], batch)
            await self._lease.checkpoint(s, expect_cursor=self._cursor, last_cursor=cursor,
                                         total=batch[-1]["row_index"] + 1, current_phase="parse")
        self._cursor = cursor

    async def _resolve_and_build(self, job_id, graph_id, branch_id, actor,
                                 reconcile_mode: str = "upsert") -> Dict[str, int]:
        """Resolve the staged rows against the draft and build them onto it, a window at a time:
        every node window first, then every edge window, so an edge finds a node any row of the file
        creates. A window looks up only the entities its own rows name (by id, urn, qualifiedName,
        endpoints) in the draft's composed state, where the windows before it are already applied,
        so memory stays flat whatever the size of the file or of the graph. Each window is retried
        through a transient fault (``retry_transient``) from the cursor; returns the tallies.

        A replace deletes whatever no row matched nor names (``import_mentions``), so it refuses to
        while the file has more rows it couldn't apply than its ``maxRefusedRows`` allows (none, by
        default): they may name what it means to keep. Records that are neither a node nor an edge
        are counted before the first window, so nothing is written; refused rows once every window
        is in, before any delete. A replace within its budget goes on: what a refused row still
        names is kept, as every entity a row of the import matched is. Either way the job's
        ``summary.refused`` says which rows were refused, and why.

        A containment row the write gate refused for a loop or a second parent, which a later row
        of the file may clear (a restructure on its way), is held back (:func:`_quarantine`) and
        tried again once the windows are in — a replace's once its deletes are done, so a link the
        file leaves out no longer closes the loop. Before it deletes, a replace refuses those whose
        loop the file closes itself (:meth:`_refuse_own_loops`)."""
        pos = await self._position(job_id)
        skipped = int(pos.summary.get("skipped") or 0)
        if (reconcile_mode == "replace" and skipped
                and not within_budget(self._refused_budget, skipped, pos.total + skipped)):
            raise ReplaceRowsRefused(
                f"Nothing was deleted: {skipped} record(s) of the file are neither a node nor an "
                "edge, and a replace deletes whatever the file leaves out — which could include "
                "what those records name. Nothing was imported either. Fix those records and "
                "import the file again, or send it with maxRefusedRows (a count, a share such as "
                "1%, or -1 for any) to go on without them.")
        snap = await open_snapshot(graph_id=graph_id, branch_id=branch_id)
        retrying = (pos.cursor or "").startswith("held:")     # stopped in the retry: only it is left

        async def windows() -> None:
            more = True
            while more:
                more = await self._lease.retry_transient(
                    lambda: self._next_window(job_id, snap, graph_id, branch_id, actor))

        if not retrying:
            await windows()
        if reconcile_mode == "replace" and not retrying:   # delete-on-absence (counted as it goes)
            if (await self._position(job_id)).cursor != "replace":       # not deleting yet
                await self._lease.retry_transient(
                    lambda: self._refuse_own_loops(job_id, snap, graph_id, branch_id))
            pos = await self._position(job_id)
            invalid = int(pos.summary.get("invalid") or 0)
            if invalid and not within_budget(self._refused_budget, invalid + skipped, pos.total + skipped):
                report = pos.summary.get("refused") or {}
                kinds = report.get("byKind") or {}
                which = " and ".join(f"{n} {kind} row(s)" for kind, n in              # nodes first:
                                     sorted(kinds.items(), key=lambda kv: kv[0] != "node") if n)  # their edges follow
                raise ReplaceRowsRefused(
                    f"Nothing was deleted: {which or f'{invalid} row(s)'} of the file were refused, "
                    "and a replace deletes whatever the file leaves out — which could include what "
                    f"those rows name.{refused_digest(report, prop=None if self._urn_fallback else self._prop)} "
                    f"The job's summary.refused lists the first {REFUSED_EXAMPLES} with why, and "
                    f"GET …/imports/{job_id}/preview?refused=true all of them. The file's other rows "
                    "are on the draft. Fix those rows and import the file again, or send it with "
                    "maxRefusedRows (a count, a share such as 1%, or -1 for any) to replace with the "
                    "rows that applied: whatever a refused row names, by any key it carries, is kept "
                    "(a refused delete row keeps only what it matched), and so is every node an edge row "
                    "names as an end.",
                    phase="nodes" if kinds.get("node") or not kinds else "edges")
            if (await self._position(job_id)).cursor != "replace":       # not deleting yet
                await self._lease.retry_transient(
                    lambda: self._guard_replace(job_id, snap), never=(ReplaceBlocked,))
            await self._lease.retry_transient(
                lambda: self._delete_absent(job_id, snap, graph_id, branch_id, actor))
        # The rows held back, once the file's other rows are in — a replace's once its deletes are
        # done, so a link it leaves out no longer closes their loop.
        if await self._lease.retry_transient(lambda: self._start_retry(job_id)):
            await windows()
        summary = (await self._position(job_id)).summary
        tallies = {k: int(summary.get(k) or 0) for k in _TALLIES}
        if summary.get("edgesCascaded"):             # the edges a replace's node deletes took
            tallies["edgesCascaded"] = int(summary["edgesCascaded"])
        tallies.update((k, int(summary[k])) for k in STRUCTURE if summary.get(k))
        report = with_not_a_record(summary.get("refused"), skipped)
        if report:
            tallies["refused"] = report
        return {**tallies, "skipped": skipped} if skipped else tallies

    async def _next_window(self, job_id, snap, graph_id, branch_id, actor) -> bool:
        """Resolve and build the window after the job's cursor; False once none is left.

        The window's ops, its rows' resolutions and the job's checkpoint (cursor, progress, running
        tallies) commit as ONE transaction (``apply_ops(on_commit=...)``): a window lands whole or
        not at all, so a resumed import neither repeats nor skips one, and a superseded worker's
        window rolls back at its checkpoint. A window with no ops commits the rest on its own.

        The cursor ``held:<row>``: a window of the rows held back (:func:`_quarantine`), resolved
        again once every other row of the file is in — each judged against all of them — and
        refused if the write gate refuses it again."""
        pos = await self._position(job_id)
        step, after = _window_after(pos.cursor)
        if step == "eparse":                        # in memory, part-way through staging its edges
            await self._stage_edges(job_id, snap, graph_id, branch_id, after)
            return True
        if pos.cursor in ("node:-1", "mnode:-1", "edge:-1") and (pos.total or 0) > _PERSIST_BATCH:
            await _analyze_staged()                 # the rows the windows read next are all staged
        held = step == "held"
        kind = "node" if step == "mnode" else "edge" if held else step
        rows = await self._window(job_id, kind, after, held=held) if kind else []
        if not rows and kind == "node":             # the node windows are done: on to the edges
            await _analyze_graph(graph_id)
            if step == "mnode":                     # in memory: its edges are staged only now
                await self._stage_edges(job_id, snap, graph_id, branch_id, 0)
                return True
            step, kind, rows = "edge", "edge", await self._window(job_id, "edge", -1)
        if not rows:
            return False
        token, lookups, ops, resolutions = await self._resolve_window(
            job_id, snap, graph_id, branch_id, kind, rows, _EVERY_ROW if held else rows[0]["_row_index"])
        processed = pos.processed + (0 if held else len(rows))     # a held row counted already
        labels = {r["_row_index"]: _label(r) for r in rows}
        where = {r["_row_index"]: r["_at"] for r in rows if r.get("_at")}

        async def on_commit(s) -> None:
            # Tallied at the commit, so a row quarantined on the way counts as what it ended as.
            summary = {**dict.fromkeys(_TALLIES, 0), **pos.summary}
            if held:                                  # no longer waiting: counted as what it is
                summary["held"] = int(summary.get("held") or 0) - len(rows)
            for res in resolutions:
                summary[res["status"]] = int(summary.get(res["status"]) or 0) + 1
            tally_structure(summary, resolutions, retry=held)
            report = tally_refused(summary.get("refused"), resolutions, labels, where)
            if report:
                summary["refused"] = report
            await self._persist_resolutions(s, job_id, kind, resolutions)
            if self._reconcile_mode == "replace":     # only a replace reads them (_unmatched)
                await _persist_mentions(s, job_id, resolutions)
            await self._lease.checkpoint(
                s, expect_cursor=pos.cursor, last_cursor=f"{step}:{rows[-1]['_row_index']}",
                processed=processed, summary=summary, current_phase=f"{kind}s",
                progress=min(99, processed * 100 // pos.total) if pos.total else 0)

        known = None if token is None else KnownState(token, lookups["texts"], lookups.get("skeletons") or {})
        await self._apply_window(graph_id, branch_id, actor, ops, resolutions, on_commit, known,
                                 hold=kind == "edge" and not held)
        if kind == "node":
            self._remember_created(rows, ops, resolutions)
            self._remember_refused(rows, resolutions)
            # After the first node window — the whole file's nodes, for a small one: a few rows by
            # the wrong identifier would otherwise delete a large graph, the guard measuring what a
            # small file makes against all of it.
            if pos.cursor in ("node:-1", "mnode:-1"):
                await self._fail_fast(job_id, snap)
        return True

    async def _resolve_window(self, job_id, snap, graph_id, branch_id, kind: str, rows,
                              before: int) -> Tuple[Any, Dict[str, Any], List[dict], List[dict]]:
        """Resolve a window's ``rows`` (``kind``'s) against the draft as it stands, a row of the job
        before row ``before`` being an earlier one (:meth:`_earlier`): ``(token, lookups, ops,
        resolutions)``, the draft's token read before the lookups (:meth:`_draft_token`)."""
        if not self._identity_read:                # once a run, before its first window
            await self._identity_state(job_id, snap, graph_id, branch_id)
            self._identity_read = True
        token = await self._draft_token(branch_id, snap)          # before the lookups read the draft
        with snap.reading_once():
            lookups = await (self._node_lookups if kind == "node" else self._edge_lookups)(snap, rows)
        lookups.update(created_from=self._created_from, keys=self._keys,
                       earlier=await self._earlier(job_id, kind, before, lookups))
        ops, resolutions = await asyncio.to_thread(self.resolve, rows, lookups)  # pure Python
        return token, lookups, ops, resolutions

    async def _start_retry(self, job_id: str) -> bool:
        """Whether rows wait for their retry (held back, :func:`_quarantine`): its cursor
        (``held:-1``) set, when they do and it isn't yet."""
        pos = await self._position(job_id)
        if (pos.cursor or "").startswith("held:"):
            return True
        if int(pos.summary.get("held") or 0) <= 0:
            return False
        async with db.graphver_session() as s:
            await self._lease.checkpoint(s, expect_cursor=pos.cursor, last_cursor="held:-1")
        return True

    async def _refuse_own_loops(self, job_id: str, snap, graph_id: str, branch_id: str) -> None:
        """A replace, before it deletes anything: of the rows held back (:func:`_quarantine`),
        refuse now those its retry would refuse whatever it deletes — whose loop the file closes
        itself (:meth:`_loops_kept`), or which now resolve to a refusal — so they count against its
        ``maxRefusedRows`` like any refused row, and by default nothing is deleted. The rest wait
        for the retry, after the deletes: a loop through a link the file leaves out is gone then."""
        if int((await self._position(job_id)).summary.get("held") or 0) <= 0:
            return
        dirs = containment_directions((self._ontology or {}).get("containment"))
        after = -1
        while rows := await self._window(job_id, "edge", after, held=True):
            after = rows[-1]["_row_index"]
            _token, _lookups, ops, resolutions = await self._resolve_window(
                job_id, snap, graph_id, branch_id, "edge", rows, _EVERY_ROW)
            makes = {_written(op): ((op["payload"]["parentEntityId"], op["entity_id"])
                                    if op["op"] == "move" else _parent_child(op["payload"], dirs))
                     for op in ops if op["op"] == "move" or (
                         op["op"] == "create" and op["entity_kind"] == "edge"
                         and str(op["payload"].get("edgeType") or "").upper() in dirs)}
            looped = await self._loops_kept(job_id, snap, makes, dirs) if makes else set()
            refused = []
            for res in resolutions:
                if res["resolved_op"] in ("create", "move") and res["matched_entity_id"] in looped:
                    res.update(resolved_op="invalid", status="invalid", reasons=[CONTAINMENT_LOOP],
                               matched_entity_id=None, code="write_refused")
                if res["status"] == "invalid":
                    refused.append(res)
            if not refused:
                continue
            pos = await self._position(job_id)
            summary = {**pos.summary, "held": int(pos.summary.get("held") or 0) - len(refused),
                       "invalid": int(pos.summary.get("invalid") or 0) + len(refused)}
            report = tally_refused(summary.get("refused"), refused,
                                   {r["_row_index"]: _label(r) for r in rows},
                                   {r["_row_index"]: r["_at"] for r in rows if r.get("_at")})
            if report:
                summary["refused"] = report
            async with db.graphver_session() as s:
                await self._persist_resolutions(s, job_id, "edge", refused)
                await self._lease.checkpoint(s, expect_cursor=pos.cursor, summary=summary)

    async def _loops_kept(self, job_id: str, snap, makes: Mapping[str, Tuple[str, str]],
                          dirs: Mapping[str, bool]) -> set:
        """Of ``makes`` — ``{link id: (parent, child)}``, the links held rows would make — those
        whose child is an ancestor of their parent through links rows of the file name, which a
        replace keeps (:meth:`_unmatched`): the loop is the file's own. Climbed from every parent at
        once, one read of their links a level (:meth:`Snapshot.containment_links`)."""
        up: Dict[str, set] = {}
        seen: set = set()
        frontier = {parent for parent, _child in makes.values()}
        while frontier:
            seen |= frontier
            links = {eid: (parent, child)
                     for child, held in (await snap.containment_links(frontier, dirs)).items()
                     for eid, (parent, _type) in held.items()}
            gone = set(await self._unmatched(job_id, sorted(links))) if links else set()
            kept = [(parent, child) for eid, (parent, child) in links.items() if eid not in gone]
            for parent, child in kept:
                up.setdefault(child, set()).add(parent)
            frontier = {parent for parent, _child in kept} - seen
        return {eid for eid, (parent, child) in makes.items() if _climbs_to(up, parent, child)}

    async def _fail_fast(self, job_id: str, snap) -> None:
        """After a replace's first node window, however many rows it holds: stop
        (:class:`IdentifierMatchedNothing`) when fewer than the job's ``minMatchFraction``
        (its graph's, kept on the job: ``imports.minMatchShare``) of the rows decided so far
        found an entity, in a graph whose main as the draft reads it (a fork's with its parent's)
        holds at least its ``minLive``, rather than read the rest of the file and have the replace
        guard refuse it at the end. By a property alone, the message says how many of the rows
        ``identifier=prop.<name>,urn`` would find by their urn (``hints.by_urn``). A replace of a
        view's scope is left to the guard: its scope isn't the graph. One sent with allowMassDelete
        goes on, as the guard lets it through."""
        min_match = float(self._limits["minMatchFraction"])
        if (self._reconcile_mode != "replace" or self._scope is not None or self._allow_mass_delete
                or min_match <= 0):
            return
        tally = (await self._position(job_id)).summary
        matched = sum(int(tally.get(k) or 0) for k in ("updated", "unchanged", "deleted"))
        decided = matched + int(tally.get("new") or 0) + int(tally.get("invalid") or 0)
        if not decided or matched >= min_match * decided:
            return
        live = await _live_count(snap.main_at_base())
        if live < int(self._limits["minLive"]):
            return
        by_urn = int(((tally.get("refused") or {}).get("hints") or {}).get(BY_URN) or 0)
        from backend.app.services.settings import signals
        signals.bump("imports.replace_stopped_low_match", graph_id=snap.graph_id)
        raise IdentifierMatchedNothing(
            f"Stopped after the file's first {decided:,} node rows: by "
            f"identifier={self._identifier}, only {matched:,} of them found an entity, in a graph of "
            f"{live:,}. Replaced by this file, the graph would very likely be deleted and made "
            "again. Check what the file's rows name their entities by: identifier=entity_id finds a "
            "row's entity id, then its urn, its identifier value or a field its type matches imports "
            "by; identifier=urn, its entity id or its urn; identifier=prop.<name>, its entity id or "
            "its value of <name>; identifier=prop.<name>,urn, that value, else its urn (a node found "
            "by its urn takes the value)."
            f"{by_urn_cause(by_urn, None if self._urn_fallback else self._prop)} Nothing was "
            "deleted; the rows read so far are on the draft. If the file really replaces the graph, "
            "import it again with allowMassDelete=true.")

    async def _guard_replace(self, job_id: str, snap) -> None:
        """Before a replace deletes anything: count what it would delete and what it made, record the
        verdict on the job's summary (``replaceGuard``, :func:`replace_verdict`), and refuse
        (:class:`ReplaceBlocked`) past the guard's limits unless the job allows it. Nothing is
        deleted then, and the file's rows stay on the draft for review.

        A replace is measured against the main its draft reads (a fork's with its parent's): its
        scope as main holds it, and what the draft makes beyond main — so a file imported again into
        the draft an earlier import made it in is judged on what the draft would publish, not only
        on what this run added. A whole graph's scope is every entity main holds, and the draft makes
        what it holds beyond them. A view's is those of the view's entities main holds, and the
        draft makes every entity it holds that main doesn't: a file naming the view's entities by
        another key makes them all again outside the view, where its placements don't reach. A whole
        graph's is counted from the heads where they say what the draft reads (:meth:`_whole_draft`,
        :meth:`_count_by_heads`), else by walking the draft."""
        keep = (await view_entities(snap, self._scope))["keep"] if self._scope else None
        keyed = self._keyed()
        main = snap.main_at_base()
        counted = await self._count_by_heads(job_id, snap) if self._whole_draft(snap) else None
        if counted is not None:
            live, before, absent = counted
        else:
            live = absent = before = 0
            for kind in ("edge", "node"):
                async for page in self._scope_pages(snap, kind, keep):
                    live += len(page)
                    absent += len(await self._unmatched(job_id, page))
                    if keep is not None or keyed:
                        before += len(await main.lookup_live(kind, page))
        pos = await self._position(job_id)
        made = int(pos.summary.get("new") or 0)
        if keep is None:
            if not keyed and counted is None:
                before = await _live_count(main)
            creates = max(live - before, made)
        else:
            creates = await _made_on_draft(snap, main)
        # A refused row that matched nothing is a row the identifier found no entity for, as a
        # create is: counted with them, a file whose rows can't be matched is refused whatever
        # budget let its refused rows through, instead of deleting its scope and making nothing.
        unmatched = await self._refused_unmatched(job_id)
        verdict = replace_verdict(before, absent, creates + unmatched, allowed=self._allow_mass_delete,
                                  limits=self._limits, guard=self._guard)
        if unmatched:
            verdict["refusedUnmatched"] = unmatched
        if keyed:
            verdict["scope"] = "keyed"
        async with db.graphver_session() as s:
            await self._lease.checkpoint(s, summary={**pos.summary, "replaceGuard": verdict})
        if verdict["state"] == "overridden":
            logger.warning("import job %s deletes %d of %d entities and made %d, past the replace "
                           "guard, as allowMassDelete asked", job_id, absent, verdict["live"], creates)
        if verdict["state"] != "blocked":
            return
        from backend.app.services.settings import signals
        signals.bump("imports.replace_refused_by_guard", graph_id=snap.graph_id)
        limits = verdict["limits"]
        sources = verdict["sources"].values()
        whose = ("this data source's" if "data_source" in sources
                 else "this workspace's" if "workspace" in sources else "the platform's")
        prop = self._prop
        raise ReplaceBlocked(
            f"Nothing was deleted: this replace would delete {absent:,} of the {verdict['live']:,} "
            "entities in its scope"
            + (f" (the nodes that hold {prop}, and the edges between two of them)" if keyed else "")
            + f", and its draft makes {creates:,} new ones"
            + (f" while {unmatched:,} of its rows matched nothing and were refused" if unmatched else "")
            + ": past the replace "
            f"guard, which by {whose} limits refuses one "
            f"that deletes at least {limits['deleteFraction']:.0%} of a scope of "
            f"{limits['minLive']:,} or more and creates (counting rows refused because they matched "
            f"nothing) at least {limits['createFraction']:.0%} as many. That is what a file whose "
            "rows name their entities by another key looks like: check the import's identifier "
            f"(identifier={self._identifier})."
            + (f" Rows without {prop}, or whose urn is an item's that has no {prop} yet, match "
               f"nothing: identifier=prop.{prop},urn finds them by their urn."
               if prop and not self._urn_fallback else "")
            + " The file's rows are on the draft for review. To delete what it leaves out all the "
            "same, import it again with allowMassDelete=true.")

    def resolve(self, rows, lookups) -> Tuple[List[dict], List[dict]]:
        """:func:`resolve_rows` as this job resolves a batch: by its identifier, through its
        ontology's gate, a new node's id derived from its key in the graph's identity scope (else a
        urn:uuid minted, v7), a new edge's from its ends and type — and, into the Playground, each
        node row given its identifier."""
        scope = self._id_scope
        return resolve_rows(
            rows, lookups, mint_id=new_entity_id, ontology=self._ontology,
            identity_prop=self._identity_prop, mint_urn=lambda _etype: new_entity_id(),
            derive_urn=lambda seed: pointer_id(scope, seed),
            derive_edge=lambda source, target, etype: edge_pointer_id(scope, source, target, etype),
            identifier=self._identifier,
            derive_key=(lambda value: key_pointer_id(scope, self._prop, value)) if self._prop else None,
            require_identifier=self._identity_required)

    def _settle_identifier(self) -> None:
        """Once the data source's identifier property is known: ``prop.<it>`` (``,urn`` or not) is
        the urn, which that property holds; any other ``prop.<name>`` is matched through the
        property's index, and with ``,urn`` a row that doesn't carry it by its urn."""
        if self._identity_prop and identifiers.property_of(self._identifier) == self._identity_prop:
            self._identifier = identifiers.URN
        self._prop = identifiers.property_of(self._identifier)
        self._urn_fallback = identifiers.falls_back(self._identifier)

    async def _prop_state(self, snap, graph_id: str, branch_id: str, *, build: bool,
                          job_id: Optional[str] = None) -> None:
        """For ``identifier=prop.<name>``: the property's index caught up to main's head — built
        first when no import named it (``build``) — and, on a draft, the values the draft itself
        holds. On main (a dry run) the index is main's view, and nothing more is read."""
        if not self._prop:
            return
        if build:
            await matching.ensure(graph_id, self._prop, job_id=job_id, limit=self._max_properties)
        else:
            await matching.ensure_ready(graph_id, self._prop)
        self._prop_of, self._prop_holders = {}, {}
        self._prop_seq = snap.base_seq if snap.is_draft else None
        if not snap.is_draft:
            return
        for eid, value in (await matching.draft_values(graph_id, branch_id, self._prop)).items():
            self._note_prop(eid, value)

    async def _prop_moved_on_main(self, snap) -> None:
        """On a draft: the nodes main changed after its base (since the last call), noted as the
        draft sees them — its own value, else main's at its base — since main's index says what
        main's head holds. A node main deleted since is live in the draft; one main gave another
        value keeps its old one there. As many as main's changes since the base, their payloads
        read a chunk at a time and only their values kept; the commit they are read to moves once
        every one is noted, so a window retried after a fault here reads the rest again."""
        if self._prop_seq is None:
            return
        moved, seq = await matching.changed_on_main(self._graph_id, self._prop_seq)
        for chunk in _chunks([e for e in moved if e not in self._prop_of], _PERSIST_BATCH):
            live = await snap.lookup_live("node", chunk, payload=True)
            held = dict(await asyncio.to_thread(matching._values_of, list(live.values()), self._prop))
            for eid in chunk:
                self._note_prop(eid, held.get(eid))
        self._prop_seq = seq

    def _note_prop(self, eid: str, value: Optional[str]) -> None:
        """The draft holds ``value`` of the matching property for node ``eid`` (None: none, or it
        is deleted there)."""
        old = self._prop_of.get(eid)
        if old is not None:
            self._prop_holders.get(old, set()).discard(eid)
        self._prop_of[eid] = value
        if value is not None:
            self._prop_holders.setdefault(value, set()).add(eid)

    async def _prop_hits(self, snap, values) -> Tuple[Dict[str, str], Dict[str, List[str]], Dict[str, str]]:
        """``(hits, dupes, restore)`` for values of the matching property: the one live node of the
        draft holding each, the values several hold, and the values only a deleted node held (that
        node). Main's index, for the nodes neither the draft nor main has changed since the draft's
        base, where the draft's view holds them; the draft's view of the rest (main's changes read
        after the index, so they cover whatever it says)."""
        values = {v for v in values if v}
        main = await matching.lookup(self._graph_id, self._prop, values)
        await self._prop_moved_on_main(snap)
        candidates = {e for v in values for e, live in main.get(v, ())
                      if live and e not in self._prop_of}
        visible = set(await snap.lookup_live("node", candidates)) if candidates else set()
        hits: Dict[str, str] = {}
        dupes: Dict[str, List[str]] = {}
        restore: Dict[str, str] = {}
        for v in values:
            holders = {e for e, live in main.get(v, ()) if live and e in visible}
            holders |= self._prop_holders.get(v, set())
            if len(holders) == 1:
                hits[v] = next(iter(holders))
            elif holders:
                dupes[v] = sorted(holders)
            else:
                gone = {e for e, live in main.get(v, ()) if not live and e not in self._prop_of}
                if len(gone) == 1:
                    restore[v] = next(iter(gone))
        return hits, dupes, restore

    async def _identity_state(self, job_id: str, snap, graph_id: str, branch_id: str) -> None:
        """What every window resolves new nodes and named ends against, read once a run (a resumed
        job reads it again): what the graph derives node ids in (its data source); the nodes
        earlier windows matched or created, by the file entity id and the second name each row
        gave its node; the data source's identifier property; and the team keys — the fields each
        type matches imports by or keeps unique — holding the values the file uses, from one pass
        over the draft's live nodes of those types (none when the file uses none)."""
        from backend.app.services.node_identity import identity_property
        self._graph_id, self._branch_id = graph_id, branch_id
        self._id_scope = await self._svc.identity_scope(graph_id)
        self._identity_prop = ident = identity_property(self._node_identity)
        self._settle_identifier()
        await self._prop_state(snap, graph_id, branch_id, build=True, job_id=job_id)
        self._created_from, self._aliases = {}, {}
        self._refused_names = {}
        await self._read_refused(job_id)
        # Only the rows that leave a link: a file id that is not the node's own, or an identifier
        # value beside a urn — never a whole row, which a large job has millions of.
        fid, urn = _RAW["entity_id"].astext, _RAW["urn"].astext
        value = _RAW["properties"][ident].astext if ident else null()
        links = or_(and_(fid != "", fid != ImportRowORM.matched_entity_id),
                    and_(urn.isnot(None), value.isnot(None)) if ident else false())
        async with db.graphver_session() as s:
            landed = (await s.execute(_with_raw(
                select(fid, urn, value, ImportRowORM.matched_entity_id)
                .where(ImportRowORM.job_id == job_id, ImportRowORM.kind == "node",
                       ImportRowORM.resolved_op.in_(_LANDED), links,
                       ImportRowORM.matched_entity_id.is_not(None))))).all()  # not a delete of nothing
        for row_fid, row_urn, row_value, eid in landed:
            self._link(row_fid, row_urn, row_value, eid)
        onto = self._ontology or {}
        keys = KeyIndex(onto.get("keys"), onto.get("unique"))
        self._keys = keys if keys else None
        if self._keys is None:
            return
        async with db.graphver_session() as s:
            result = await s.stream(_with_raw(select(ImportRowORM.kind, _RAW)
                                              .where(ImportRowORM.job_id == job_id)))
            await self._read_keys(snap, result)

    async def validation_state(self, snap, graph_id: str, branch_id: str, rows) -> None:
        """The identity state a dry run (``ImportExportService.validate_import``) resolves its
        rows against: as :meth:`_identity_state`, for rows held in memory and no job."""
        from backend.app.services.node_identity import identity_property
        self._graph_id, self._branch_id = graph_id, branch_id
        self._id_scope = await self._svc.identity_scope(graph_id)
        self._identity_prop = identity_property(self._node_identity)
        self._settle_identifier()
        await self._prop_state(snap, graph_id, branch_id, build=False)
        onto = self._ontology or {}
        keys = KeyIndex(onto.get("keys"), onto.get("unique"))
        self._keys = keys if keys else None
        if self._keys is not None:
            async def held():
                for row in rows:
                    yield row["kind"], row
            await self._read_keys(snap, held())

    async def _read_keys(self, snap, rows) -> None:
        """Fill the team keys with their holders: the values ``rows`` (``(kind, raw)``, as staged)
        use, found in one pass over the draft's live nodes of the key types. A row staged slim reads
        back with no payload (``None``): it names no key, as the ``{}`` it was staged as."""
        keys = self._keys
        wanted: Dict[str, set] = {}
        async for kind, raw in rows:
            if not raw:
                continue
            if kind == "node":
                pairs = keys.values(self._canon.get(str(raw.get("entityType") or "").lower(),
                                                    raw.get("entityType")), raw.get("properties"))
            else:
                pairs = [(f, key_value(v)) for end in ("source", "target")
                         for f, v in (raw.get(f"{end}Keys") or {}).items()]
            for field, value in pairs:
                if value is not None:
                    wanted.setdefault(field, set()).add(value)
        if not wanted:
            return
        types = set(keys.match) | set(keys.unique)
        async with contextlib.aclosing(snap.iter_live("node", payload=True)) as pages:
            async for page in pages:
                for w in page:
                    if w.entity_type not in types or not w.payload:
                        continue
                    props = (json.loads(w.payload) or {}).get("properties") or {}
                    held = {f: v for f, v in keys.values(w.entity_type, props) if v in wanted.get(f, ())}
                    if held:
                        keys.add(w.entity_type, held, w.entity_id, w.urn)

    def _link(self, fid: Optional[str], urn: Optional[str], value: Any, eid: str) -> None:
        """What later windows find ``eid`` by, for a row that matched or made it: the file's own
        entity id ``fid`` (when it is not the node's id), and the identifier ``value`` the row
        gave it beside a different ``urn`` — a second name, which no stored urn or derived id
        answers to."""
        if fid and fid != eid:
            self._created_from[fid] = eid
        ident = key_value(value)
        if ident and urn and pointer_seed(ident) != pointer_seed(urn):
            for name in pointers(ident):
                self._aliases[name] = eid

    def _remember_refused(self, rows, resolutions) -> None:
        """A committed node window's refused rows, by the keys they carry, for :attr:`_refused_names`."""
        by_index = {r["_row_index"]: r for r in rows}
        for res in resolutions:
            if res.get("status") != "invalid" or res.get("kind") != "node":
                continue
            self._note_refused(by_index.get(res["_row_index"]) or {}, res["_row_index"],
                               res.get("code") or "invalid_row")

    def _note_refused(self, row: Mapping[str, Any], index: int, code: str) -> None:
        place = refused_place(row, index)
        for key in (row.get("urn"), row.get("entity_id"),
                    (row.get("properties") or {}).get(self._prop) if self._prop else None):
            k = key_value(key)
            if k and len(self._refused_names) < _REFUSED_NAMES_MAX:
                self._refused_names.setdefault(k, (place, code))

    async def _read_refused(self, job_id: str) -> None:
        """A resumed run: the keys of the node rows earlier windows refused (:meth:`_note_refused`)."""
        async with db.graphver_session() as s:
            rows = (await s.execute(_with_raw(
                select(ImportRowORM.row_index, ImportRowORM.code, _RAW)
                .where(ImportRowORM.job_id == job_id, ImportRowORM.kind == "node",
                       ImportRowORM.resolved_op == "invalid")
                .order_by(ImportRowORM.row_index).limit(_REFUSED_NAMES_MAX)))).all()
        for index, code, raw in rows:
            self._note_refused(raw or {}, index, code or "invalid_row")

    def _remember_created(self, rows, ops, resolutions) -> None:
        """A committed node window's rows, for the windows after it: the node each matched or
        created, by the file entity id and second name it came with; a create's team key values;
        and the matching property's value each node now holds, as its op wrote it (a stale row's
        update keeps the node's newer value of a cell it left as exported). Only what landed — a
        row the write gate turned away named nothing any later row may point at."""
        by_index = {r["_row_index"]: r for r in rows}
        urn_of = {o["entity_id"]: (o.get("payload") or {}).get("urn") for o in ops
                  if o.get("op") == "create"}
        wrote = {o["entity_id"]: (o.get("payload") or {}).get("properties") or {} for o in ops
                 if o.get("op") in ("create", "update")}
        for res in resolutions:
            eid = res.get("matched_entity_id")
            if self._prop and eid and res.get("resolved_op") in ("create", "update", "delete"):
                props = wrote.get(eid) or {}
                if res["resolved_op"] == "delete":
                    self._note_prop(eid, None)
                elif self._prop in props or res["resolved_op"] == "create":
                    self._note_prop(eid, key_value(props.get(self._prop)))
            if res.get("resolved_op") not in _LANDED or not eid:
                continue
            row = by_index.get(res["_row_index"]) or {}
            self._link(row.get("entity_id"), row.get("urn"),
                       (row.get("properties") or {}).get(self._identity_prop)
                       if self._identity_prop else None, eid)
            if res["resolved_op"] == "create" and self._keys is not None:
                etype = self._canon.get(str(row.get("entityType") or "").lower(), row.get("entityType"))
                self._keys.add(etype, row.get("properties"), eid, urn_of.get(eid))

    async def _apply_window(self, graph_id, branch_id, actor, ops, resolutions, on_commit,
                            known: Optional[KnownState] = None, hold: bool = False) -> None:
        """Apply a window's ``ops`` with its ``on_commit`` (which commits alone when there are none).

        A row the write gate refuses (:class:`OntologyViolation` — a type a strict ontology does
        not declare, an edge a case variant duplicates) is quarantined like any other bad row:
        its resolution turns ``invalid`` with the gate's reasons (recorded by ``on_commit`` with
        the rest of the window) and the window's other ops are applied again. The gate stops at
        its first failing check, so this takes up to ``_QUARANTINE_ROUNDS`` rounds; past them, or
        when a violation names an entity no op of the window writes, the window fails as before
        (resumable from its cursor). ``hold``: a containment row refused for what a later row may
        clear is held back instead (:func:`_quarantine`)."""
        for attempt in range(_QUARANTINE_ROUNDS + 1):
            if not ops:
                async with db.graphver_session() as s:
                    await on_commit(s)
                return
            try:
                # A row's _op=delete takes what the node contains, as a delete on the canvas does.
                await self._svc.apply_ops(graph_id=graph_id, ops=ops, actor=actor,
                                          branch_id=branch_id, message="import", on_commit=on_commit,
                                          node_identity=self._node_identity, known=known,
                                          containment_edge_types=(self._ontology or {}).get(
                                              "containment") or None)
                return
            except OntologyViolation as exc:
                rest = (_quarantine(ops, resolutions, exc.violations, hold=hold)
                        if attempt < _QUARANTINE_ROUNDS else None)
                if rest is None:
                    raise
                logger.info("import window: %d op(s) quarantined by the write gate, the other %d "
                            "applied again", len(ops) - len(rest), len(rest))
                ops = rest

    async def _earlier(self, job_id: str, kind: str, before: int, lookups) -> Dict[str, int]:
        """``{entity id: row}`` for the entities this window's rows may name that a row of this
        job before ``before`` already named (its first), so a second row for one is seen as one
        whichever window it falls in. One indexed read of the job's resolved rows per chunk."""
        # An edge window: every copy of the edges its rows name, and the links their children hold
        # (an earlier row placed one there: ``placed_already``).
        eids = (lookups.get("node_eids") or set()) if kind == "node" else (
            {e for ids in (lookups.get("edge_to_eid") or {}).values() for e in ids}
            | (lookups.get("edge_eids") or set())
            | {link for held in (lookups.get("links") or {}).values() for link in held})
        ids = sorted(e for e in eids if e)
        out: Dict[str, int] = {}
        if not ids:
            return out
        async with db.graphver_session() as s:
            await s.execute(_CUSTOM_PLANS)
            for chunk in _chunks(ids, _PERSIST_BATCH):
                out.update((await s.execute(_EARLIER, {
                    "job_id": job_id, "kind": kind, "before": before, "ids": chunk})).all())
        return out

    async def _draft_token(self, branch_id: str, snap) -> Optional[Tuple[Optional[str], int]]:
        """The draft's head, and the base ``snap`` reads main at, as they are before a window's
        lookups: its write takes what they read while the draft still has both (:class:`KnownState`).
        None for a snapshot of main."""
        if not snap.is_draft:
            return None
        async with db.graphver_session() as s:
            head = await s.scalar(select(BranchORM.head_commit_id).where(BranchORM.id == branch_id))
        return head, snap.base_seq or 0

    async def _window(self, job_id: str, kind: str, after: int, held: bool = False) -> List[Dict[str, Any]]:
        """The next ``IMPORT_COMMIT_WINDOW`` staged rows of ``kind`` after ``after``, in file order:
        those not resolved yet — a row an in-memory import decided as it staged it is not read
        again (the cursor's windows commit with their rows' resolutions, so every row after it is
        unresolved otherwise). ``held``: of those, the rows held back for their retry."""
        async with db.graphver_session() as s:
            rows = (await s.execute(
                select(ImportRowORM.row_index, ImportRowORM.raw)
                .where(ImportRowORM.job_id == job_id, ImportRowORM.kind == kind,
                       ImportRowORM.row_index > after, ImportRowORM.resolved_op.is_(None),
                       *([ImportRowORM.status == "held"] if held else []))
                .order_by(ImportRowORM.row_index).limit(config.IMPORT_COMMIT_WINDOW))).all()
            payloads = await staged_payloads(s, job_id, rows)
        return [{**payloads[idx], "_row_index": idx} for idx, _raw in rows]

    async def _pointer_hits(self, snap, names, by_urn: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        """``{name: node id}`` for the names rows point at nodes by: the live node that carries the
        name as its urn (``by_urn``, when the caller read it already); else the live node whose id
        the name derives (one an import made from it); else the node a row of this job gave it to
        as a second name."""
        names = {n for n in names if n}
        hits = dict(by_urn if by_urn is not None else await snap.nodes_by_urn(names))
        derived = {n: pointer_id(self._id_scope, pointer_seed(n)) for n in names - set(hits)}
        live = await snap.lookup_live("node", set(derived.values()))
        hits.update({n: d for n, d in derived.items() if d in live})
        hits.update({n: self._aliases[n] for n in names - set(hits) if n in self._aliases})
        return hits

    async def _node_lookups(self, snap, rows) -> Dict[str, Any]:
        """What ``resolve_rows`` needs to match these node rows: the live nodes they name by
        entity_id, urn (or the identifier property's value) or — a row without a urn —
        qualifiedName, each one's current payload; and, of the identities the rows that match
        nothing would take, which are taken and which a deleted node held. By a matching
        property, the nodes they name by its value instead (:meth:`_prop_node_lookups`)."""
        if self._prop:
            return await self._prop_node_lookups(snap, rows)
        ident = self._identity_prop
        wanted = {n for r in rows for n in pointers(
            r.get("urn"), (r.get("properties") or {}).get(ident) if ident else None)}
        # With their payloads, which ``_heads`` reads them for below: read once (reading_once).
        by_id = await snap.lookup_live("node", {r["entity_id"] for r in rows if r.get("entity_id")},
                                       payload=True)
        urn_to_eid = await self._pointer_hits(snap, wanted)
        qname_to_eid = await snap.nodes_by_qname(r.get("qualifiedName") for r in rows if not r.get("urn"))
        named = set(by_id) | set(urn_to_eid.values()) | {e for e in qname_to_eid.values() if e}
        # A node an earlier window of this job made, by the file's id for it: read with the rest,
        # so a later row for it is diffed against what it now holds.
        named |= {self._created_from[f] for r in rows if (f := r.get("entity_id")) in self._created_from}
        if self._keys is not None:          # a node a team key names, with its current value
            named |= {e for r in rows if (e := self._keys.node(
                self._canon.get(str(r.get("entityType") or "").lower(), r.get("entityType")),
                r.get("properties"))[0])}
        # And a urn:uuid entity_id no live node holds, which a create may keep as its id.
        own_ids = {u for r in rows if (u := uuid_urn(r.get("entity_id"))) and u not in by_id}
        taken, restore = await self._svc.identities_taken(
            graph_id=self._graph_id, branch_id=self._branch_id,
            names=(wanted - set(urn_to_eid)) | own_ids)
        current, hash_of, texts = await _heads(snap, "node", named)
        return {"urn_to_eid": urn_to_eid, "qname_to_eid": qname_to_eid, "node_eids": named,
                "current": current, "hash_of": hash_of, "texts": texts,
                "bases": await _bases(snap, "node", rows, hash_of), "taken": taken, "restore": restore}

    async def _prop_node_lookups(self, snap, rows) -> Dict[str, Any]:
        """:meth:`_node_lookups` for ``identifier=prop.<name>``: the live nodes the rows name by
        entity_id or by the property's value, with their current payloads; and of the ids the rows
        that match nothing would take (derived from their values), those a live node holds, and of
        their urns, the live node holding each. And the node each row's urn names as
        ``identifier=urn`` finds it (``urn_hits``), with its payload: with ``,urn`` what a row without
        the property is found by — and what a node found so would be made as, the ids its urn derives
        that are taken and those a deleted node held — and either way what a refused row names, which
        a replace keeps."""
        values = {v for r in rows if (v := key_value((r.get("properties") or {}).get(self._prop)))}
        named_by_urn = {n for r in rows for n in pointers(r.get("urn"))}   # as given, and canonical
        urns = {u for r in rows if (u := key_value(r.get("urn"))) and not uuid_urn(u)}
        by_id = await snap.lookup_live("node", {r["entity_id"] for r in rows if r.get("entity_id")},
                                       payload=True)        # as _node_lookups' (read once)
        hits, dupes, restore = await self._prop_hits(snap, values)
        held = await snap.nodes_by_urn(named_by_urn) if named_by_urn else {}
        urn_hits = await self._pointer_hits(snap, named_by_urn, by_urn=held)
        named = set(by_id) | set(hits.values()) | set(urn_hits.values())
        named |= {self._created_from[f] for r in rows if (f := r.get("entity_id")) in self._created_from}
        derived = {key_pointer_id(self._id_scope, self._prop, v)
                   for v in values - set(hits) - set(dupes) - set(restore)}
        taken = set(await snap.lookup_live("node", derived)) if derived else set()
        current, hash_of, texts = await _heads(snap, "node", named)
        lookups = {"urn_to_eid": hits, "dupes": dupes, "restore": restore, "taken": taken,
                   "urn_held": {u: e for u, e in held.items() if u in urns}, "urn_hits": urn_hits,
                   "qname_to_eid": {}, "node_eids": named, "current": current, "hash_of": hash_of,
                   "texts": texts,
                   "bases": await _bases(snap, "node", rows, hash_of)}
        if self._urn_fallback:
            by_its_urn = {n for r in rows
                          if not key_value((r.get("properties") or {}).get(self._prop))
                          for n in pointers(r.get("urn"))} - set(urn_hits)
            lookups["urn_taken"], lookups["urn_restore"] = await self._svc.identities_taken(
                graph_id=self._graph_id, branch_id=self._branch_id, names=by_its_urn)
        return lookups

    async def _prop_edge_lookups(self, snap, rows) -> Dict[str, Any]:
        """:meth:`_edge_lookups` for ``identifier=prop.<name>``: ends named by entity_id (an
        entity's, or the file's own id of a node the job made) or by the property's value — in
        ``source.<name>``, or in ``source_entity_id`` when that names neither."""
        ends = {}
        for end in ("source", "target"):
            by_id = await snap.lookup_live("node", {r[f"{end}_entity_id"] for r in rows
                                                    if r.get(f"{end}_entity_id")})
            hits, dupes, _restore = await self._prop_hits(snap, {
                key_value((r.get(f"{end}Keys") or {}).get(self._prop))
                or self._as_value(r.get(f"{end}_entity_id"), by_id) for r in rows})
            # An end by its sourceUrn, as identifier=urn finds it: with ,urn what it is found by;
            # by the property alone what a refused row names, with the edge between, both kept.
            by_urn = await self._pointer_hits(snap, {n for r in rows for n in pointers(r.get(f"{end}Urn"))})
            ends[end] = (by_id, hits, dupes, by_urn)
        (src_ids, src_hits, src_dupes, src_urns), (tgt_ids, tgt_hits, tgt_dupes, tgt_urns) = (
            ends["source"], ends["target"])
        # Only the pairs the rows name: each row's every candidate end, crossed with its other end's.
        maps = {"source": (src_ids, src_hits, src_urns), "target": (tgt_ids, tgt_hits, tgt_urns)}

        def cands(r, end):
            ids, hits, urns = maps[end]
            fid = r.get(f"{end}_entity_id")
            out = {fid} if fid and fid in ids else set()
            if fid and fid in self._created_from:
                out.add(self._created_from[fid])
            value = (key_value((r.get(f"{end}Keys") or {}).get(self._prop))
                     or self._as_value(fid, ids))
            if value and value in hits:
                out.add(hits[value])
            out.update(urns[n] for n in pointers(r.get(f"{end}Urn")) if n in urns)
            return out

        own = {r["entity_id"] for r in rows if r.get("entity_id")}
        await snap.lookup_live("edge", own, payload=True)          # as _plain_edge_lookups'
        edge_to_eid = await snap.edge_ids_by_pairs(
            (a, b) for r in rows for a in cands(r, "source") for b in cands(r, "target"))
        current, hash_of, texts = await _heads(
            snap, "edge", {e for ids in edge_to_eid.values() for e in ids} | own)
        return {"urn_to_eid": {**src_hits, **tgt_hits}, "dupes": {**src_dupes, **tgt_dupes},
                "urn_hits": {**src_urns, **tgt_urns},
                "qname_to_eid": {}, "node_eids": set(src_ids) | set(tgt_ids),
                "edge_to_eid": edge_to_eid, "edge_eids": own & set(hash_of), "current": current,
                "hash_of": hash_of, "texts": texts, "skeletons": _end_skeletons(src_ids, tgt_ids),
                "bases": await _bases(snap, "edge", rows, hash_of),
                "links": await self._links(snap, rows, cands)}

    def _as_value(self, fid: Optional[str], live_ids) -> Optional[str]:
        """By ``prop.<name>``, an end's ``source_entity_id`` read as the property's value: when it
        names no live node (``live_ids``), no node this job matched or made, and no node row of the
        file that was refused (whose edges say so: ``end_refused``)."""
        value = key_value(fid)
        if (not value or value in live_ids or value in self._created_from
                or value in self._refused_names):
            return None
        return value

    async def _links(self, snap, rows, cands) -> Dict[str, Dict[str, Tuple[str, str]]]:
        """Where the children of these rows' containment links sit — each such row's every
        candidate child end (``cands``), by its type's direction (:meth:`Snapshot.containment_links`):
        a row that places one elsewhere moves it."""
        dirs = containment_directions((self._ontology or {}).get("containment"))
        if not dirs:
            return {}
        children: set = set()
        for r in rows:
            up = dirs.get(str(r.get("edgeType") or "").upper())
            if up is not None and r.get("op") != "delete":
                children |= cands(r, "source" if up else "target")
        return await snap.containment_links(children, dirs)

    async def _edge_lookups(self, snap, rows) -> Dict[str, Any]:
        """What ``resolve_rows`` needs for these edge rows: the live nodes their endpoints name (by
        entity_id, urn, or — an end without a urn — qualifiedName), the live edges between those
        nodes, and each such edge's current payload; and the keys of the node rows this import
        refused, so an end one of them was says so (``end_refused``)."""
        lookups = await (self._prop_edge_lookups(snap, rows) if self._prop
                         else self._plain_edge_lookups(snap, rows))
        lookups["refused_names"] = self._refused_names
        return lookups

    async def _plain_edge_lookups(self, snap, rows) -> Dict[str, Any]:
        """:meth:`_edge_lookups` by ``entity_id`` or ``urn``."""
        ends = {}
        ident = self._identity_prop
        by_ids = {end: await snap.lookup_live("node", {r[f"{end}_entity_id"] for r in rows
                                                        if r.get(f"{end}_entity_id")})
                  for end in ("source", "target")}
        found = set(by_ids["source"]) | set(by_ids["target"])

        def unnamed(r, end) -> bool:
            # An end its entity_id names (a live node, or one this job made) is that node, whatever
            # else it carries (resolve's _named): only the others are sought by urn or name, so a
            # file exported and sent back costs one lookup an end.
            fid = r.get(f"{end}_entity_id")
            return not (fid and (fid in found or fid in self._created_from))

        for end in ("source", "target"):
            by_qname = await snap.nodes_by_qname(r.get(f"{end}QualifiedName") for r in rows
                                                 if not r.get(f"{end}Urn") and unnamed(r, end))
            # An end pointed at by its urn, or by the identifier property's value.
            by_urn = await self._pointer_hits(snap, {n for r in rows if unnamed(r, end) for n in pointers(
                r.get(f"{end}Urn"), (r.get(f"{end}Keys") or {}).get(ident) if ident else None)})
            ends[end] = (by_ids[end], by_qname, by_urn)
        (src_ids, src_qnames, src_urns), (tgt_ids, tgt_qnames, tgt_urns) = (ends["source"], ends["target"])
        # Only the pairs the rows name: each row's every candidate end (by any key it carries, as
        # resolve's _resolve_endpoint may find it), crossed with its other end's — one probe a pair,
        # where the sets of every source and every target read each source's every edge.
        maps = {"source": (src_ids, src_qnames, src_urns), "target": (tgt_ids, tgt_qnames, tgt_urns)}

        def cands(r, end):
            ids, qnames, urns = maps[end]
            fid = r.get(f"{end}_entity_id")
            out = {fid} if fid and fid in ids else set()
            if fid and fid in self._created_from:
                out.add(self._created_from[fid])
            keyed = r.get(f"{end}Keys") or {}
            out.update(urns[n] for n in pointers(r.get(f"{end}Urn"), keyed.get(ident) if ident else None)
                       if n in urns)
            if qnames.get(r.get(f"{end}QualifiedName")):
                out.add(qnames[r[f"{end}QualifiedName"]])
            if self._keys is not None and keyed:
                named = {k: v for k, v in keyed.items() if k != ident}
                out.update(e for e in (self._keys.end(keyed)[0], self._keys.end(named)[0] if named else None)
                           if e)
            return out

        # The edges rows name by their own id, as an export writes them: such a row updates that
        # edge, and one whose ends differ from it is refused rather than made a second edge. Read
        # with their payloads first, so the pairs' lookup and ``_heads`` read them once.
        own = {r["entity_id"] for r in rows if r.get("entity_id")}
        await snap.lookup_live("edge", own, payload=True)
        edge_to_eid = await snap.edge_ids_by_pairs(
            (a, b) for r in rows for a in cands(r, "source") for b in cands(r, "target"))
        current, hash_of, texts = await _heads(
            snap, "edge", {e for ids in edge_to_eid.values() for e in ids} | own)
        # Of the urn:uuid ids the rows give, those an entity of the branch holds, live or deleted:
        # a new edge keeps any other as its own id (resolve's ``edge_taken``), as a node does.
        given = {u for r in rows if (u := uuid_urn(r.get("entity_id")))}
        edge_taken = ((await self._svc.identities_taken(
            graph_id=self._graph_id, branch_id=self._branch_id, names=given))[0]
            if given and self._identifier != identifiers.URN else set())
        return {"urn_to_eid": {**src_urns, **tgt_urns}, "qname_to_eid": {**src_qnames, **tgt_qnames},
                "node_eids": set(src_ids) | set(tgt_ids), "edge_to_eid": edge_to_eid,
                "edge_eids": own & set(hash_of), "edge_taken": edge_taken,
                "current": current, "hash_of": hash_of,
                "texts": texts, "skeletons": _end_skeletons(src_ids, tgt_ids),
                "bases": await _bases(snap, "edge", rows, hash_of),
                "links": await self._links(snap, rows, cands)}

    async def _derive_facts(self, job_id: str, graph_id: str, branch_id: str) -> None:
        """The raw facts for the post-commit view layout write-back (created top-level entities),
        from what the whole import did rather than from this run's memory, which lacks the windows
        an earlier run of a resumed job applied: the node rows it created (their minted eids, urns,
        layer signals and the type, name, tags and properties the placement contract reads, in file
        order), and the endpoints of the edges it created as the draft holds them. The layout writer
        maps each eid to its projection key (urn or gv:<eid>) and reasons about parentage from the
        created edges."""
        created = (ImportRowORM.job_id == job_id, ImportRowORM.resolved_op == "create")
        async with db.graphver_session() as s:
            nodes = (await s.execute(_with_raw(
                select(ImportRowORM.matched_entity_id, _RAW["urn"].astext, _RAW["layerAssignment"],
                       _RAW["entityType"].astext, _RAW["displayName"].astext, _RAW["tags"],
                       _RAW["properties"])
                .where(*created, ImportRowORM.kind == "node").order_by(ImportRowORM.row_index)))).all()
            # Each created node's projection key is the urn it was stored with — the file's urn
            # is only a pointer — read from the draft's versions, as the edges are below.
            stored: Dict[str, Optional[str]] = {}
            for chunk in _chunks([n[0] for n in nodes], _PERSIST_BATCH):
                stored.update((await s.execute(
                    select(NodeVersionORM.entity_id, NodeVersionORM.urn)
                    .where(NodeVersionORM.graph_id == graph_id,
                           NodeVersionORM.branch_id == branch_id,
                           NodeVersionORM.entity_id.in_(chunk), NodeVersionORM.op == "create"))).all())
            # The containers a view package carries above its entities (``_op: ensure``), made here
            # or already here: never one of the view's roots, nor a parent that makes a root a child.
            context = set((await s.execute(_with_raw(
                select(ImportRowORM.matched_entity_id)
                .where(ImportRowORM.job_id == job_id, ImportRowORM.kind == "node",
                       ImportRowORM.resolved_op.in_(("create", "unchanged")),
                       _RAW["op"].astext == "ensure")))).scalars().all())
            edge_ids = (await s.execute(select(ImportRowORM.matched_entity_id)
                                        .where(*created, ImportRowORM.kind == "edge"))).scalars().all()
            edges = []
            for chunk in _chunks(edge_ids, _PERSIST_BATCH):
                edges += (await s.execute(
                    select(EdgeVersionORM.source_entity_id, EdgeVersionORM.target_entity_id,
                           EdgeVersionORM.edge_type)
                    .where(EdgeVersionORM.graph_id == graph_id, EdgeVersionORM.branch_id == branch_id,
                           EdgeVersionORM.entity_id.in_(chunk), EdgeVersionORM.op == "create"))).all()
        # A create drops a PROP_DELETE marker (resolve._no_deletes): no property the entity has.
        self.created_node_facts = [
            {"eid": eid, "urn": stored.get(eid) or urn, "layer_signal": signal, "entity_type": etype,
             "display_name": name, "tags": tags,
             "properties": {k: v for k, v in (props or {}).items() if v != PROP_DELETE}}
            for eid, urn, signal, etype, name, tags, props in nodes if eid not in context]
        self.batch_edge_facts = [tuple(edge) for edge in edges if not context.intersection(edge[:2])]

    async def _delete_absent(self, job_id, snap, graph_id, branch_id, actor) -> int:
        """Replace mode: the file is the authoritative snapshot for its scope, so every entity in
        scope that no row matched nor names (``import_mentions``) is deleted (reviewed on the draft
        before publish; ``apply_ops`` cascades incident edges, and nothing a row named goes with an
        absent container: what it
        contains is deleted only when it is absent too). Edges first, then nodes, a page at a time, each
        page's deletes committed with the job's checkpoint (cursor ``replace``) and their count. A
        view-scoped replace can delete only the view's own entities (its placements and their
        containment descendants, and the edges between them), never the rest of the data source.
        A whole graph's deletes are found from the heads where they say what the draft reads
        (:meth:`_whole_draft`, :meth:`_left_out`), a commit window at a time; else by walking the
        draft. Run again after an interruption, it finds only what is left to delete. Returns how
        many this run deleted."""
        deleted = 0
        if self._whole_draft(snap):
            try:
                for kind in ("edge", "node"):
                    async with contextlib.aclosing(self._left_out(job_id, snap, kind)) as batches:
                        async for absent in batches:
                            deleted += await self._delete(job_id, snap, graph_id, branch_id, actor,
                                                          kind, absent)
                return deleted
            except _MainMovedTooMuch:      # main moved on too far for its heads: the walk finds the rest
                pass
        keep = (await view_entities(snap, self._scope))["keep"] if self._scope else None
        for kind in ("edge", "node"):
            async for page in self._scope_pages(snap, kind, keep):
                absent = await self._unmatched(job_id, page)
                if absent:
                    deleted += await self._delete(job_id, snap, graph_id, branch_id, actor, kind, absent)
        return deleted

    async def _delete(self, job_id, snap, graph_id, branch_id, actor, kind: str, absent: List[str]) -> int:
        """Delete ``absent``, entities of ``kind``, in one transaction with the job's checkpoint."""
        # The edges that go with these nodes (``edgesCascaded``): after the edge pass, only those
        # reaching outside a view's scope, or kept by a refused row — a node an edge row named is kept.
        cascaded = len(await snap.incident_edges(absent)) if kind == "node" else 0
        await self._svc.apply_ops(
            graph_id=graph_id, actor=actor, branch_id=branch_id, message="import",
            ops=[{"op": "delete", "entity_kind": kind, "entity_id": eid, "payload": None}
                 for eid in absent],
            on_commit=self._count_deleted(job_id, len(absent), cascaded))
        return len(absent)

    def _whole_draft(self, snap) -> bool:
        """Whether the heads say what this replace leaves out (:meth:`_left_out`): a replace of the
        whole graph (no view, not keyed) into a draft of a graph's own main (no fork parent under
        it), the heads read (``GRAPHVER_HEADS_INDEX_READS``). Its draft reads main at its base and
        then its own heads, which are its draft's heads; main's heads are main now, corrected by
        what main changed since the base."""
        layers = getattr(snap, "layers", ())
        return (self._scope is None and not self._keyed() and heads_identity.reads_enabled()
                and len(layers) == 2 and isinstance(layers[0], VersionLayer)
                and isinstance(layers[1], HeadsLayer)
                and layers[0].graph_id == layers[1].graph_id == snap.graph_id
                and layers[0].branch_id == snap.main_branch_id and layers[1].branch_id == snap.branch_id)

    async def _left_out(self, job_id: str, snap, kind: str):
        """What a replace of the whole draft ``snap`` (:meth:`_whole_draft`) deletes of ``kind``: its
        live entities no row of the job matched nor names (as :meth:`_unmatched` reads them), in
        batches of at most a commit window — the walk's deletes, without walking. Three parts, each
        read once: main's live heads the draft holds no head for (:data:`_LEFT_OUT_OF_MAIN`), less
        what main changed since the draft's base; what main changed since the base, as the base
        held it (:meth:`~.snapshot.Snapshot._correction`); the draft's own live heads
        (:data:`_LEFT_OUT_OF_DRAFT`). Main's heads are main now: an entity main didn't change since
        the base is as it was then. The correction is read after the first statement starts, so it
        holds whatever main changed that the statement sees. Each batch is checked live as the
        draft reads it (:meth:`~.snapshot.Snapshot.lookup_live`): nothing goes that the walk would
        keep. :class:`_MainMovedTooMuch` when main moved past the correction's limit."""
        main, draft = snap.layers
        window = config.IMPORT_COMMIT_WINDOW
        params = {"graph_id": snap.graph_id, "branch_id": draft.branch_id, "kind": kind, "job_id": job_id}
        changed = None
        async with contextlib.aclosing(_stream(_LEFT_OUT_OF_MAIN.bindparams(main_id=main.branch_id, **params),
                                               window, merge=True)) as pages:
            async for rows in pages:
                if changed is None:
                    changed = await _main_changed(snap)
                batch = await _live_among(snap, kind, [r[0] for r in rows if r[0] not in changed.ids])
                if batch:
                    yield batch
        if changed is None:
            changed = await _main_changed(snap)
        at_base = sorted(eid for eid, w in changed.winners[kind].items() if w.live)
        for chunk in _chunks(at_base, window):
            held = await draft.lookup(kind, chunk)
            batch = await _live_among(snap, kind, await self._unmatched(
                job_id, [eid for eid in chunk if eid not in held]))
            if batch:
                yield batch
        async with contextlib.aclosing(_stream(_LEFT_OUT_OF_DRAFT.bindparams(**params), window,
                                               merge=True)) as pages:
            async for rows in pages:
                batch = await _live_among(snap, kind, [r[0] for r in rows])
                if batch:
                    yield batch

    async def _count_by_heads(self, job_id: str, snap) -> Optional[Tuple[int, int, int]]:
        """The replace guard's counts for a replace of the whole draft ``snap`` (:meth:`_whole_draft`),
        from the heads, in one snapshot of them (:func:`~.snapshot.pinned_reads`): ``(live, before,
        absent)`` — how many entities the draft holds live, how many main held live at the draft's
        base, and how many of the draft's the replace deletes (:meth:`_left_out`). Main's live heads
        now, corrected by what main changed since the base as the base held it; the draft's, by its
        own heads over them. None when main moved past the correction's limit: the walk counts."""
        main, draft = snap.layers
        params = {"graph_id": snap.graph_id, "main_id": main.branch_id, "branch_id": draft.branch_id}
        try:
            async with pinned_reads():
                absent = 0
                for kind in ("edge", "node"):
                    async with contextlib.aclosing(self._left_out(job_id, snap, kind)) as batches:
                        async for batch in batches:
                            absent += len(batch)
                changed = await _main_changed(snap)
                heads: Dict[Tuple[str, str], Tuple[str, bool]] = {}
                async with _session() as s:
                    for chunk in _chunks(sorted(changed.ids), _PERSIST_BATCH):
                        for branch, eid, kind, tomb in (await s.execute(_HEADS_AMONG, {
                                "graph_id": snap.graph_id, "branches": [main.branch_id, draft.branch_id],
                                "ids": chunk})).all():
                            heads[(branch, eid)] = (kind, tomb)
                live = before = 0
                for kind in ("edge", "node"):
                    async for rows in _stream(_HEAD_COUNTS.bindparams(kind=kind, **params), 1, merge=True):
                        main_all, draft_live, over_main = rows[0]
                    # What main changed since the base: live in main now, held by the draft, and
                    # live at the base (absent from the winners: made after it).
                    now = {eid for (b, eid), (k, tomb) in heads.items()
                           if b == main.branch_id and k == kind and not tomb}
                    held = {eid for (b, eid), (k, _tomb) in heads.items() if b == draft.branch_id and k == kind}
                    at_base = {eid for eid, w in changed.winners[kind].items() if w.live}
                    main_live = main_all - len(now) + len(at_base)
                    under_draft = over_main - len(now & held) + len(at_base & held)
                    before += main_live
                    live += main_live - under_draft + draft_live
        except _MainMovedTooMuch:
            return None
        return live, before, absent

    def _count_deleted(self, job_id: str, n: int, cascaded: int = 0):
        """The end of a replace page's transaction: the job's checkpoint, adding the page's ``n``
        deletes to the tally the row holds, and the ``cascaded`` edges they took with them
        (``edgesCascaded``)."""
        async def on_commit(s) -> None:
            summary = await s.scalar(select(JobORM.summary).where(JobORM.id == job_id))
            summary = dict(summary) if isinstance(summary, dict) else {}
            summary["deleted"] = int(summary.get("deleted") or 0) + n
            if cascaded:
                summary["edgesCascaded"] = int(summary.get("edgesCascaded") or 0) + cascaded
            await self._lease.checkpoint(s, last_cursor="replace", current_phase="replace",
                                         summary=summary)
        return on_commit

    def _keyed(self) -> bool:
        """Whether this replace deletes only what holds its identifier's property
        (``replaceScope=keyed``): by the urn or an entity id, every node holds its key."""
        return self._replace_scope == "keyed" and bool(self._prop)

    async def _scope_pages(self, snap, kind: str, keep):
        """:func:`_in_scope`'s pages, with ``replaceScope=keyed`` only what holds the property: a
        node that does, and an edge whose two ends do. A node made in the UI or by another source,
        which never had it, is left alone — and so are its edges, but for one to a node the replace
        deletes, which goes with that node (``edgesCascaded``)."""
        async for page in _in_scope(snap, kind, keep):
            if self._keyed():
                page = await self._holding_only(snap, kind, page)
            if page:
                yield page

    async def _holding_only(self, snap, kind: str, page: List[str]) -> List[str]:
        if kind == "node":
            holding = await self._holding(page)
            return [e for e in page if e in holding]
        edges = await snap.lookup_live("edge", page)
        holding = await self._holding({e for w in edges.values() for e in (w.source_id, w.target_id)})
        return [e for e in page
                if (w := edges.get(e)) is not None and w.source_id in holding and w.target_id in holding]

    async def _holding(self, nodes) -> set:
        """Those of ``nodes`` that hold the matching property, as the draft holds them: its own
        values (and this job's, and main's since its base) first, else main's index."""
        nodes = set(nodes)
        held = {e for e in nodes if self._prop_of.get(e)}
        rest = nodes - set(self._prop_of)
        return held | (await matching.holders_among(self._graph_id, self._prop, rest) if rest else set())

    async def _refused_unmatched(self, job_id: str) -> int:
        """How many of the import's rows were refused naming no entity it matched."""
        async with db.graphver_session() as s:
            return int(await s.scalar(select(func.count()).select_from(ImportRowORM).where(
                ImportRowORM.job_id == job_id, ImportRowORM.matched_entity_id.is_(None),
                ImportRowORM.resolved_op == "invalid")) or 0)

    async def _unmatched(self, job_id: str, eids: List[str]) -> List[str]:
        """Those of ``eids`` no row of this import matched, nor names (:class:`ImportMentionORM`:
        an edge row's ends, what a refused row names by a key it carries): what a replace deletes."""
        if not eids:
            return []
        async with db.graphver_session() as s:
            await s.execute(_CUSTOM_PLANS)
            params = {"job_id": job_id, "ids": list(eids)}
            matched = set((await s.execute(_MATCHED_AMONG, params)).scalars())
            matched |= set((await s.execute(_NAMED_AMONG, params)).scalars())
        return [eid for eid in eids if eid not in matched]

    @staticmethod
    async def _persist_resolutions(s, job_id: str, kind: str, resolutions) -> None:
        """Record each row's resolution, in the window's transaction (its rows ``kind``'s): one
        statement per few thousand rows (:data:`_RESOLVE_ROWS`), each column as one array (unnest),
        rather than a round trip per row (which took over a third of an import)."""
        for chunk in _chunks(resolutions, _PERSIST_BATCH):
            await s.execute(_RESOLVE_ROWS, {
                "job_id": job_id, "kind": kind, "idx": [r["_row_index"] for r in chunk],
                "eids": [r["matched_entity_id"] for r in chunk],
                "ops": [r["resolved_op"] for r in chunk], "statuses": [r["status"] for r in chunk],
                "reasons": [json.dumps(r["reasons"]) if r["reasons"] else None for r in chunk],
                "codes": [r.get("code") for r in chunk]})


async def _analyze_graph(graph_id: str) -> None:
    """Refresh the planner's statistics of the graph's partitions once the node windows are in.

    Until autovacuum gets to them, they describe the partitions without what those windows wrote
    (100k draft heads and versions into a new graph): the first edge window's lookups of its ends'
    draft heads, planned for a handful of rows, took 88 s of a 100k import where later windows
    take 5 s. Best effort (it needs the tables' owner): without it the plans only come later."""
    try:
        async with db.graphver_session() as s:
            for table in ("entity_heads", "node_versions", "edge_versions"):
                part = await s.scalar(text(
                    f'SELECT tableoid::regclass::text FROM "{config.graphver_schema()}"."{table}" '
                    "WHERE graph_id = :g LIMIT 1"), {"g": graph_id})
                if part:
                    await s.execute(text(f"ANALYZE {part}"))
    except Exception as exc:                                     # noqa: BLE001 — best effort
        logger.warning("import into %s: could not refresh statistics: %s", graph_id, exc)


async def _analyze_staged() -> None:
    """Refresh the planner's statistics of ``import_rows`` once a job's rows are staged, before its
    first window reads them. Until then they describe the table without the job and take its rows
    for a handful, so a window's read of a few thousand of them can be planned as a read of all of
    them. Best effort (it needs the table's owner), as :func:`_analyze_graph`. Another ANALYZE of
    the table (another import's, an operator's) holds its lock for as long as that takes, so this
    waits for it five seconds at most, then goes on with the statistics there are."""
    try:
        async with db.graphver_session() as s:
            await s.execute(text("SET LOCAL lock_timeout = '5s'"))
            await s.execute(text(f"ANALYZE {ImportRowORM.__table__.fullname}"))
    except Exception as exc:                                     # noqa: BLE001 — best effort
        logger.warning("import: could not refresh the staged rows' statistics: %s", exc)


async def sweep_staged_rows(*, older_than_days: float, batch: int = 50_000) -> int:
    """Delete the staged rows of import jobs that finished more than ``older_than_days`` ago, a
    batch per transaction (a large import stages millions). Their preview sample goes with them;
    the draft's changes, the review surface, stay. Returns how many rows went. A job is found by
    its payloads too: a worker from before they had their own table sweeps only the rows."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=older_than_days)).isoformat()
    async with db.graphver_session() as s:
        jobs = (await s.execute(select(JobORM.id).where(
            JobORM.job_type == "ingest", JobORM.status.in_(("completed", "failed", "cancelled")),
            JobORM.completed_at < cutoff,
            or_(exists().where(ImportRowORM.job_id == JobORM.id),
                exists().where(ImportRowPayloadORM.job_id == JobORM.id))))).scalars().all()
    removed = 0
    for job_id in jobs:
        while True:              # the payloads first: a job is found again by the rows it still has
            async with db.graphver_session() as s:
                first = (select(ImportRowPayloadORM.row_index)
                         .where(ImportRowPayloadORM.job_id == job_id).limit(batch))
                gone = (await s.execute(delete(ImportRowPayloadORM).where(
                    ImportRowPayloadORM.job_id == job_id,
                    ImportRowPayloadORM.row_index.in_(first)))).rowcount
            if gone < batch:
                break
        while True:
            async with db.graphver_session() as s:
                first = select(ImportRowORM.row_index).where(ImportRowORM.job_id == job_id).limit(batch)
                gone = (await s.execute(delete(ImportRowORM).where(
                    ImportRowORM.job_id == job_id, ImportRowORM.row_index.in_(first)))).rowcount
                if gone < batch:                   # its last rows: what they named goes with them
                    await s.execute(delete(ImportMentionORM).where(ImportMentionORM.job_id == job_id))
            removed += gone
            if gone < batch:
                break
    return removed


async def _record_pages(adapter, chunks):
    """The adapter's records a page at a time — decoded off the event loop where the adapter can
    (``parse_pages``), else gathered from its record stream."""
    if hasattr(adapter, "parse_pages"):
        async for page in adapter.parse_pages(chunks, _PARSE_BATCH, at=True):
            yield page
        return
    page: List[Dict[str, Any]] = []
    async for raw in adapter.parse(chunks, at=True):
        page.append(raw)
        if len(page) >= _PARSE_BATCH:
            yield page
            page = []
    if page:
        yield page


def _written(op: dict) -> str:
    """The entity an op writes: a ``move``'s, its child's link (its ``edgeId``)."""
    return (op.get("payload") or {}).get("edgeId") if op.get("op") == "move" else op["entity_id"]


def _quarantine(ops: List[dict], resolutions: List[dict], violations,
                hold: bool = False) -> Optional[List[dict]]:
    """``ops`` without the entities ``violations`` name, and the rows that wrote them turned
    ``invalid`` with the gate's reasons (in ``resolutions``, in place) — or ``None`` when a
    violation names an entity no op writes: then the window itself is not what is wrong. A ``move``
    writes its child's link (its ``edgeId``): a refusal of that link drops the move, and the child
    stays where it was.

    ``hold``: a row whose new link the gate refused only for what a later row of the file may
    change (:data:`_WAIT_RULES`: its child's other parent, a loop a restructure passes through on
    its way) is held back instead — ``held``, with no op and no entity yet, its ends still named
    (a replace keeps them) — for its retry once the file's other rows are in."""
    reasons: Dict[str, List[str]] = {}
    rules: Dict[str, set] = {}
    for v in violations or []:
        reasons.setdefault(v.get("entity_id"), []).append(
            str(v.get("reason") or v.get("rule") or "refused by the write gate"))
        rules.setdefault(v.get("entity_id"), set()).add(v.get("rule"))
    if not reasons or not set(reasons) <= {_written(op) for op in ops}:
        return None
    for res in resolutions:
        eid = res["matched_entity_id"]
        if eid in reasons and res["resolved_op"] in ("create", "update", "delete", "move"):
            # A minted id names nothing now — nor does the link a move would have made: a link
            # it kept is never refused (the gate judges what a write makes).
            created = res["resolved_op"] in ("create", "move")
            if hold and created and rules[eid] <= _WAIT_RULES:
                res.update(resolved_op=None, status="held", reasons=reasons[eid], matched_entity_id=None)
                continue
            res.update(resolved_op="invalid", status="invalid", reasons=reasons[eid],
                       matched_entity_id=None if created else eid, code="write_refused")
    return [op for op in ops if _written(op) not in reasons]


def _climbs_to(up: Mapping[str, Iterable[str]], start: str, goal: str) -> bool:
    """Whether ``goal`` is ``start`` or one of its ancestors in ``up`` (``{child: its parents}``)."""
    stack, met = [start], {start}
    while stack:
        node = stack.pop()
        if node == goal:
            return True
        for parent in up.get(node, ()):
            if parent not in met:
                met.add(parent)
                stack.append(parent)
    return False


def _whole_row(job_id: str, kind: str, row: Dict[str, Any]) -> Dict[str, Any]:
    """A row staged whole, for its window to resolve: as the parse stages every row."""
    return {"job_id": job_id, "row_index": row["_row_index"], "kind": kind,
            "raw": {k: v for k, v in row.items() if k != "_row_index"}}


def _normalize_page(page: List[Dict[str, Any]], native: bool = False) -> Tuple[List[tuple], int]:
    """``(kind, normalized row)`` for each node or edge record (its ``kind`` in any case), and how
    many records are neither: those are skipped and counted — a malformed record never aborts the
    parse. ``native``: a view package's lines. Where a record is in its file (``formats.AT``, as
    its reader found it) is taken off it before it is read as data, and kept on its row as ``_at``,
    which no payload reads: a refused row says where to find it."""
    out, skipped = [], 0
    for raw in page:
        kind = str(raw.get("kind") or "").strip().lower() if isinstance(raw, dict) else ""
        if kind in ("node", "edge"):
            at = raw.pop(AT, None)
            row = normalize(raw, kind, native=native)
            if at:
                row["_at"] = at
            out.append((kind, row))
        else:
            skipped += 1
    return out, skipped


async def _heads(snap, kind: str, eids) -> Tuple[Dict[str, dict], Dict[str, str], Dict[str, str]]:
    """The current payload of each live entity among ``eids``, its content hash, and the payload
    as the JSON text read (what the window's write takes instead of reading it again)."""
    live = await snap.lookup_live(kind, set(eids), payload=True)
    texts = {eid: w.payload for eid, w in live.items() if w.payload is not None}
    return ({eid: json.loads(t) for eid, t in texts.items()},
            {eid: live[eid].content_hash for eid in texts}, texts)


def _end_skeletons(*found: Dict[str, Any]) -> Dict[str, Optional[dict]]:
    """The live nodes a window read as its edges' ends (``{id: Winner}`` maps), as the write's
    integrity check reads its ends (``service._skeleton_of``)."""
    return {eid: _skeleton_of("node", "update", w.content_hash, w.urn, w.entity_type, None, None)
            for ids in found for eid, w in ids.items()}


async def _bases(snap, kind: str, rows, hash_of: Dict[str, str]) -> Dict[tuple, dict]:
    """``{(entity id, baseVersion): payload}``: the versions stale rows were exported at — rows
    naming a live entity by its id with a ``baseVersion`` its head has since moved past — that
    this graph holds, in any of its layers. Bounded by the window; a version it doesn't hold
    (another graph's export) is left out, and its row applies as it stands. A view package's row
    also asks for its ``priorVersions`` newer than the head (``resolve._arrived``)."""
    asked: Set[tuple] = set()
    for r in rows:
        eid, at = r.get("entity_id"), r.get("baseVersion")
        if not at or eid not in hash_of or hash_of[eid] == at:
            continue
        asked.add((eid, at))
        for prior in r.get("priorVersions") or ():
            if prior == hash_of[eid]:
                break
            asked.add((eid, prior))
    wanted = sorted(asked)
    if not wanted:
        return {}
    model = NodeVersionORM if kind == "node" else EdgeVersionORM
    graphs = sorted({layer.graph_id for layer in snap.layers})
    out: Dict[tuple, dict] = {}
    async with db.graphver_session() as s:
        for chunk in _chunks(wanted, _PERSIST_BATCH):
            out.update({(eid, at): payload for eid, at, payload in (await s.execute(
                select(model.entity_id, model.content_hash, model.payload)
                .where(model.graph_id.in_(graphs),
                       tuple_(model.entity_id, model.content_hash).in_(chunk),
                       model.payload.is_not(None)))).all()})
    return out


async def _live_count(snap) -> int:
    """How many entities ``snap`` holds live: from main's head pointers, in one indexed count, when
    it is a graph's own main at its head (:meth:`~.snapshot.Snapshot.head_counts`); else counted a
    page at a time — a fork's main is its parent's and its own."""
    counts = await snap.head_counts()
    if counts is not None:
        return sum(counts.values())
    live = 0
    for kind in ("node", "edge"):
        async for page in snap.iter_live(kind):
            live += len(page)
    return live


async def _main_changed(snap):
    """What main changed since the base of the draft ``snap`` reads it at
    (:meth:`~.snapshot.Snapshot._correction`); :class:`_MainMovedTooMuch` past the correction's limit."""
    changed = await snap._correction(0, snap.layers[0])
    if changed is None:
        raise _MainMovedTooMuch()
    return changed


async def _live_among(snap, kind: str, ids: List[str]) -> List[str]:
    """Those of ``ids`` live as ``snap`` reads them, in their order."""
    if not ids:
        return []
    live = await snap.lookup_live(kind, ids)
    return [eid for eid in ids if eid in live]


async def _made_on_draft(snap, main) -> int:
    """How many entities the draft ``snap`` holds live that ``main``, the main it reads, doesn't:
    what this import, an earlier one into the draft or a person made there. A page of the draft's
    own heads at a time, each looked up in main."""
    made = 0
    for kind in ("node", "edge"):
        async for page in snap.layers[-1].scan(kind, snap.page_size):
            ids = [w.entity_id for w in page if w.live]
            if ids:
                made += len(ids) - len(await main.lookup_live(kind, ids))
    return made


async def _in_scope(snap, kind: str, keep):
    """The live entities of ``kind`` a replace may delete, a page of ids at a time: the whole graph,
    or with ``keep`` (a view's nodes) those nodes and the edges between them."""
    if keep is None:
        async for page in snap.iter_live(kind):
            yield [w.entity_id for w in page]
        return
    ids = (list((await snap.lookup_live("node", keep)).keys()) if kind == "node"
           else await snap.edge_ids_between(keep, keep))
    for i in range(0, len(ids), snap.page_size):
        yield ids[i:i + snap.page_size]
