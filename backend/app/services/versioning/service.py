"""Graph versioning write path — Postgres-first, the durable source of truth.

Implements the core flow (plan §3, §8, §11):

  create_graph → open_draft → stage_changes → checkpoint → publish (squash to main)

plus the read/audit helpers ``materialize_state``, ``entity_history`` and
``diff_commits``.  Everything writes the ``graphver`` store first; FalkorDB
projection (plan §5) is a separate worker that consumes committed state — it is
NOT on this path, so writes are durable regardless of projection lag.

Design choices honoured here:

* Append-only version tables; "latest" tracked via the :class:`EntityHeadORM`
  pointer (no ``is_head`` churn — plan §16.5 #4).
* A checkpoint folds the durable ``working_changes`` buffer into version rows,
  squash-deduping no-op edits via :mod:`changeset`.
* A draft has its own linear ``commit_seq``; publishing squashes the whole draft
  into one ``main`` commit carrying contributor attribution (plan §8).
* Concurrent advance of ``main`` is detected (OCC) and surfaced rather than
  silently mis-merged; field-level rebase reuses :mod:`merge` (wired next).
"""
from __future__ import annotations

import asyncio
from array import array
import contextlib
import json
import logging
import random
import sys
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from typing import (Any, Awaitable, Callable, Collection, Dict, Iterable, List, Mapping, NamedTuple,
                    Optional, Sequence, Set, Tuple)

from sqlalchemy import (TIMESTAMP, Boolean, Text, TextClause, any_, bindparam, cast, select, func,
                        delete, null, literal, text, true, update, or_, tuple_, and_, case, union)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, JSONPATH
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import aliased

from . import build_policy, candidates, config, db, draft_heads, keymigrate
from .changeset import Delta, fold_batch_ops, materialize, net_delta, diff_states
from backend.common.property_patch import apply_patch, compose_patches, strip_deletes
from backend.common.service_accounts import is_service_account
from .entity_serde import edge_payload_from_parts
from . import change_sets
from .change_index import (ROOT, ChangeEntry, ChangeIndex, ChangeIndexBuilder, ChangeOrigin, ChangeTree, EndNames, IndexCache,
                           InsideCounts, TreeHierarchy, classify, compact_entries, container_of, count_up, entry_dict,
                           restore_closure, review_closure, review_requirements, stat_changes)
from .errors import (ChangesRequested, DraftMoved, AccessDenied, AmbiguousSpelling, AmbiguousUrn, BranchNotOpen, ChangeListBusy,
                     ChangeListFailed, GraphReadBusy,
                     ContentionExhausted, CrossesUpdate, CurationAtRisk, DraftNotReadable, DraftPruned,
                     EdgeEndsMissing, EntityExists, FieldViolation, StagedChangesUnsaved, UniqueViolation,
                     DraftRoleRequired, ForkLimit, ForkNotRestorable, ForkNotUpToDate,
                     ForkUpdateConflicts, GraphMoved, GraphNotWritable,
                     GroupsUnavailable, HeadMoved, IneligibleMember, JobActive, LiveForks, LockBusy,
                     MainWriteForbidden, MassDeleteBlocked, NotAFork, NotAnEdge, NotDraftOwner,
                     PersonRequired, ProjectionAlreadyAdopted, ProjectionPassInFlight,
                     ProjectionKeyInUse, ProjectionKeyInvalid, ProjectionNotAdopted,
                     ResolutionsWithoutConflict, ReviewRequired, SelfMerge, SelfReview,
                     VersionConflict, DecisionConflict, ReviewIncomplete, ChangesRejected,
                     NothingAccepted, PartialMergeUnsupported)
from .ids import derived_entity_id, new_entity_id, prefixed_id, uuid_urn
from .merge import three_way_merge
from .merkle import MerkleTree, content_hash
from .merkle_store import MerkleStore
from . import main_activity, provenance, review_state
from .review_state import ReviewRule
from .provenance import commit_provenance
from .ontology import (
    FieldFindings, Ontology, OntologyRules, canonicalize_payload_types, field_violations,
    validate_entities, validate_entities_rich,
)
from .models import (
    HEADS_IDENTITY_COLUMNS,
    BranchORM,
    BranchMemberORM,
    CommitORM,
    EdgeVersionORM,
    EntityHeadORM,
    ForkBaseORM,
    GraphORM,
    JobORM,
    MergeRequestORM,
    NodeVersionORM,
    ProjectionStateORM,
    ReviewCommentORM,
    ReviewDecisionORM,
    ReviewEventORM, ReviewSeenORM,
    ReviewRequestORM,
    REVIEW_VERDICTS,
    WorkingChangeORM,
    _now,
)
from .import_export.runner import never_runs
from .purge_worker import PURGE_JOB_TYPE, MoveBlocked
# Strip reserved keys from incoming node `properties` so they don't pollute stored payloads (and
# flood the projector with reserved-key-drop warnings). The provider owns the canonical key set.
from backend.app.providers.falkordb_provider import _sanitize_node_properties
from backend.app.services.node_identity import ResolvedNodeIdentity, bind_node_writes
from backend.app.services.view_placement import containment_directions

logger = logging.getLogger(__name__)

# Keys read out of a payload into denormalised, queryable version columns.
_NODE_DENORM = {
    "urn": "urn",
    "entityType": "entity_type",
    "displayName": "display_name",
    "qualifiedName": "qualified_name",
}


# content_hash of the empty/absent state — exactly what a tombstone (deleted) head row stores, and
# the pre-image a "create" logically reads (the entity was absent). Used by the head CAS below.
_HASH_NONE = content_hash(None)
# ...and of an empty payload, which diffs read as absent (no urn, no type: not a live entity).
_HASH_EMPTY = content_hash({})


class _Stored(NamedTuple):
    """An entity's stored value on a branch at a seq, without its payload (:meth:`_hashes_at`)."""
    kind: str                       # "node" | "edge"
    content_hash: str
    urn: Optional[str]              # nodes only
    type: Optional[str]             # a node's entityType, an edge's edgeType
    src: Optional[str] = None       # an edge's ends, from its version row
    tgt: Optional[str] = None
    name: Optional[str] = None      # a node's displayName and qualifiedName, from its version row
    qname: Optional[str] = None


class _Head(NamedTuple):
    """An entity a branch changed, without its payload (:meth:`_head_index`)."""
    kind: str
    version_id: str
    content_hash: str
    live: bool                      # not deleted, and not an empty or null payload
    urn: Optional[str]              # a node head's urn, from its version row
    type: Optional[str]             # a live head's entityType / edgeType, from its version row
    # The rest of what a version row says without its payload: a node's displayName and
    # qualifiedName; an edge's ends. The table it is in (``node_versions``) says ``table``.
    name: Optional[str] = None
    qname: Optional[str] = None
    src: Optional[str] = None
    tgt: Optional[str] = None
    table: Optional[str] = None


def _heads_of(heads, rows: Dict[str, tuple]) -> Dict[str, _Head]:
    """:meth:`GraphVersioningService._head_index`'s index from its heads and their version rows —
    pure CPU, run in a thread. A kind and a type repeat on every row: one string each, not one per
    head (a large draft holds hundreds of thousands)."""
    out: Dict[str, _Head] = {}
    for eid, kind, vid, chash, tomb in heads:
        table, urn, typ, name, qname, src, tgt = rows.get(vid) or (None,) * 7
        out[eid] = _Head(sys.intern(kind), vid, chash,
                         not tomb and chash not in (_HASH_EMPTY, _HASH_NONE), urn,
                         sys.intern(typ) if typ else typ, name, qname, src, tgt, table)
    return out


def _stage_values(edges: Mapping[str, _Head], at_base: Mapping[str, tuple]) -> Dict[str, list]:
    """``_STAGE_EDGES``' arrays: a page's edge heads (one or more), and their version rows on
    ``main`` at the base (:meth:`GraphVersioningService._skeleton_rows_at`'s)."""
    hs, prev = list(edges.values()), [at_base.get(eid) for eid in edges]
    cols = zip(*(p or (None,) * 7 for p in prev))
    return {"news": [p is None or _planned_stored(*p) is None for p in prev], "eids": list(edges),
            "kinds": [h.kind for h in hs], "vids": [h.version_id for h in hs],
            "hashes": [h.content_hash for h in hs], "types": [h.type for h in hs],
            "srcs": [h.src for h in hs], "tgts": [h.tgt for h in hs],
            **dict(zip(("prev_kinds", "prev_ops", "prev_hashes", "prev_urns", "prev_types", "prev_srcs",
                        "prev_tgts"), map(list, cols)))}


def _staged_heads(page) -> Tuple[Dict[str, _Head], Dict[str, _Stored], Dict[str, Optional[dict]]]:
    """A page of the paged squash's staged edges (``_STAGED_EDGES``) as its node pass resolved them:
    each one's :class:`_Head`, as :func:`_heads_of` built it (a live head in the edge table), and
    its version row on ``main`` at the base, where it had one, as the plan and the gates read it
    (:func:`_plan_and_prior`)."""
    heads: Dict[str, _Head] = {}
    at_base: Dict[str, tuple] = {}
    for eid, kind, vid, chash, typ, src, tgt, *prev in page:
        heads[eid] = _Head(sys.intern(kind), vid, chash, True, None,
                           sys.intern(typ) if typ else typ, None, None, src, tgt, "edge")
        if prev[0] is not None:
            at_base[eid] = tuple(prev)
    return (heads, *_plan_and_prior(at_base))


def _ends(values: Mapping[str, Any]) -> set:
    """The entity ids the edges among ``values`` (:class:`_Head` or :class:`_Stored`) run between."""
    return {x for v in values.values() if v.kind != "node" for x in (v.src, v.tgt) if x}


def _payload_ends(values: Mapping[str, Optional[dict]]) -> set:
    """The entity ids the edge payloads among ``values`` run between."""
    return {x for v in values.values() if v and _is_edge_payload(v) for x in _edge_src_tgt(v) if x}


def _end(urns: Mapping[str, str], eid: Optional[str]) -> str:
    """An edge end as a reader names it: its node's urn (:meth:`GraphVersioningService._current_urns`)."""
    return urns.get(eid, eid) if eid else ""


def _with_refs(entries: List[dict], names: Mapping[str, str]) -> List[dict]:
    """Each entry of a refusal that names an entity by id, with the name the batch sent it by
    (``ref``), so a client finds its own change in it."""
    for e in entries:
        if e.get("entity_id") in names:
            e["ref"] = names[e["entity_id"]]
    return entries


def _key_text(v: Any) -> Optional[str]:
    """A field value as a unique field compares it: a scalar's text, trimmed (``None``: no value).
    The import's ``key_value``, which this module can't import."""
    if v is None or isinstance(v, (dict, list)):
        return None
    s = str(v).strip()
    return s or None


def _refuse_bad_creates(ops: Sequence[Mapping]) -> None:
    """An edge create naming no source or no target is refused: stored, its payload reads as a
    node's (:func:`_is_edge_payload`) and every reader takes it for one."""
    missing = [o["entity_id"] for o in ops
               if o.get("op") == "create" and o.get("entity_kind") == "edge"
               and not all(_edge_src_tgt(o.get("payload") or {}))]
    if missing:
        raise EdgeEndsMissing(missing)


def _overlay_patch(heads: Dict[str, _Head], node_ids, edge_ids, base_nodes, held,
                   urns: Mapping[str, str], held_urns: Mapping[str, str]) -> tuple:
    """The draft's own part of :meth:`GraphVersioningService.branch_overlay_delta`, from hashes and
    version-row columns: ``(nodesUpsert, nodesModified, nodesRemove, edgesUpsert, edgesRemove,
    nodesNew)`` — pure CPU, run in a thread. ``held``: each of the draft's edges as its store holds
    it, main at its head, which a removal takes out and an edit counts against (``was``). Edge ends
    are named by urn: ``urns`` as the draft holds its ends, ``held_urns`` as main's head does."""
    nodes_upsert: List[dict] = []
    nodes_modified: List[dict] = []    # {urn, entityId}: the reader loads the payload it serves
    nodes_remove: List[dict] = []
    edges_upsert: List[dict] = []
    edges_remove: List[dict] = []
    nodes_new: List[str] = []          # urns the draft CREATED (absent in main@base) vs merely modified
    # A degenerate empty payload ({}) is not a live entity (no urn/entityType/endpoints) — it reads
    # as absent (``_Head.live``, ``_hashes_at``), so as a deletion, never as a node that fails
    # GraphNode validation downstream (the reported 500) or shows as an empty diff row.
    for eid in node_ids:
        h, b = heads[eid], base_nodes.get(eid)
        if not h.live:
            if b is not None:                          # removed on the draft
                nodes_remove.append({"entityId": eid, "urn": b.urn or f"gv:{eid}"})
        elif b is None:                                # created in the draft — not present in main
            urn = h.urn or f"gv:{eid}"                 # a skeleton; loaded when a read serves it
            nodes_upsert.append({"urn": urn, "entityId": eid, "entityType": h.type or "unknown",
                                 "displayName": h.name or "", "qualifiedName": h.qname, "lazy": True})
            nodes_new.append(urn)
        else:                                          # modified → loaded when a read serves it
            nodes_modified.append({"entityId": eid, "urn": h.urn or b.urn or f"gv:{eid}"})
    for eid in edge_ids:
        h, b = heads[eid], held.get(eid)
        if not h.live and b is None:
            continue
        # A version row holds an edge's ends as entity ids; a reader matches them by urn, and an
        # imported node's id is not its urn.
        if not h.live:                                 # removed on the draft → its type and ends
            edges_remove.append({"id": eid, "sourceUrn": _end(held_urns, b.src),
                                 "targetUrn": _end(held_urns, b.tgt), "edgeType": b.type or "unknown"})
        else:                                          # added/modified → loaded when a read serves it
            edges_upsert.append({"id": eid, "sourceUrn": _end(urns, h.src),
                                 "targetUrn": _end(urns, h.tgt), "edgeType": h.type or "unknown",
                                 "lazy": True, **_was(b, held_urns)})
    return nodes_upsert, nodes_modified, nodes_remove, edges_upsert, edges_remove, nodes_new


def _was(held: Optional[_Stored], urns: Mapping[str, str]) -> dict:
    """An overlay edge's ``was``: where the base holds it (its ends, by urn, and type), so a reader
    serves the overlay's value and counts the edge where it runs — once, never on top of the base's
    count. Nothing for an edge the base does not hold."""
    if held is None:
        return {}
    return {"was": {"sourceUrn": _end(urns, held.src), "targetUrn": _end(urns, held.tgt),
                    "edgeType": held.type or "unknown"}}


#: The lists of a reader-shaped patch set (:meth:`GraphVersioningService.branch_overlay_delta`),
#: and what each entry is keyed by.
_PATCH_KEYS = (("nodesUpsert", "entityId"), ("nodesModified", "entityId"),
               ("nodesRemove", "entityId"), ("edgesUpsert", "id"), ("edgesRemove", "id"))


def _fork_patch(ids, ours: Dict[str, _Stored], theirs: Dict[str, _Stored],
                our_urns: Mapping[str, str], their_urns: Mapping[str, str]) -> Dict[str, list]:
    """A fork's ``main`` against its root's store, for ``ids``: ``ours`` the fork's live value of
    each at its head, ``theirs`` the root's at the root's head (absent: not live there) — as
    :func:`_overlay_patch` gives a draft's, from hashes and version-row columns. Only the fork has
    it: created (a skeleton); only the root: removed; both, as different values: modified; equal:
    nothing. Edge ends by urn, as each side names them. Pure CPU, run in a thread."""
    out: Dict[str, list] = {key: [] for key, _k in _PATCH_KEYS}
    out["nodesNew"] = []
    for eid in ids:
        f, r = ours.get(eid), theirs.get(eid)
        if f is None and r is None:
            continue
        if f is not None and r is not None and f.content_hash == r.content_hash:
            continue
        if (f or r).kind == "node":
            if r is None:
                urn = f.urn or f"gv:{eid}"
                out["nodesUpsert"].append({"urn": urn, "entityId": eid,
                                           "entityType": f.type or "unknown",
                                           "displayName": f.name or "", "qualifiedName": f.qname,
                                           "lazy": True})
                out["nodesNew"].append(urn)
            elif f is None:
                out["nodesRemove"].append({"entityId": eid, "urn": r.urn or f"gv:{eid}"})
            else:
                out["nodesModified"].append({"entityId": eid, "urn": f.urn or r.urn or f"gv:{eid}"})
        elif f is None:
            out["edgesRemove"].append({"id": eid, "sourceUrn": _end(their_urns, r.src),
                                       "targetUrn": _end(their_urns, r.tgt),
                                       "edgeType": r.type or "unknown"})
        else:
            out["edgesUpsert"].append({"id": eid, "sourceUrn": _end(our_urns, f.src),
                                       "targetUrn": _end(our_urns, f.tgt),
                                       "edgeType": f.type or "unknown", "lazy": True,
                                       **_was(r, their_urns)})
    return out


def _extended_patch(prev: Mapping[str, list], window: Mapping[str, list], ids: set) -> Dict[str, list]:
    """``prev``, a fork's patch set, with what it said of ``ids`` replaced by ``window``'s — the
    entities the root changed since ``prev`` was built, classified again. Pure CPU."""
    out: Dict[str, list] = {key: [x for x in prev[key] if x[k] not in ids] + window[key]
                            for key, k in _PATCH_KEYS}
    gone = {n["urn"] for n in prev["nodesUpsert"] if n["entityId"] in ids}
    out["nodesNew"] = [u for u in prev["nodesNew"] if u not in gone] + window["nodesNew"]
    return out


class _SquashRow(NamedTuple):
    """One entity's change in a narrow squash (:func:`_plan_squash`), told without its payload."""
    entity_id: str
    kind: str                           # the version table it is written to
    op: str                             # create | update | delete
    version_id: Optional[str]           # the draft's version a create/update copies
    prev_content_hash: Optional[str]
    content_hash: str
# Entity heads written per statement. Each column goes as one array parameter (unnest), so the
# statements' text never changes: compiled and prepared once, whatever the batch.
_HEAD_BATCH = 5000


#: The arrays a batch of heads is written from: the pointer, then what its version says the entity
#: is (``models.HEADS_IDENTITY_COLUMNS``: a node's urn, qualified name and type; an edge's ends and
#: type), so the heads' identity indexes answer reads of current state (``heads_identity.py``).
_HEAD_ARRAYS = ("eids", "vids", "hashes", "tombs", "kinds", "urns", "qnames", "etypes", "srcs", "tgts",
                "rtypes")


def _head_arrays():
    return [bindparam(name, type_=ARRAY(Boolean if name == "tombs" else Text)) for name in _HEAD_ARRAYS]


_INTO_HEADS = (
    f"INSERT INTO {EntityHeadORM.__table__.fullname} (graph_id, branch_id, entity_id, entity_kind, "
    "head_version_id, content_hash, is_tombstone, updated_at, urn, qualified_name, entity_type, "
    "source_entity_id, target_entity_id, edge_type) ")
_INSERT_HEADS = (
    _INTO_HEADS
    + "SELECT :graph_id, :branch_id, v.entity_id, v.kind, v.vid, v.hash, v.tomb, :now, v.urn, v.qname, "
    "v.etype, v.src, v.tgt, v.rtype "
    "FROM unnest(:eids, :vids, :hashes, :tombs, :kinds, :urns, :qnames, :etypes, :srcs, :tgts, :rtypes) "
    "AS v(entity_id, vid, hash, tomb, kind, urn, qname, etype, src, tgt, rtype) "
    "ON CONFLICT (graph_id, branch_id, entity_id) ")
_SET_IDENTITY = ("urn = EXCLUDED.urn, qualified_name = EXCLUDED.qualified_name, "
                 "entity_type = EXCLUDED.entity_type, source_entity_id = EXCLUDED.source_entity_id, "
                 "target_entity_id = EXCLUDED.target_entity_id, edge_type = EXCLUDED.edge_type")
_ADVANCE_TO_EXCLUDED = (
    "DO UPDATE SET head_version_id = EXCLUDED.head_version_id, "
    "content_hash = EXCLUDED.content_hash, is_tombstone = EXCLUDED.is_tombstone, "
    "entity_kind = EXCLUDED.entity_kind, updated_at = EXCLUDED.updated_at, " + _SET_IDENTITY)
# Point every head at its new version, whatever it was.
_UPSERT_HEADS = text(_INSERT_HEADS + _ADVANCE_TO_EXCLUDED).bindparams(*_head_arrays())
# The compare-and-swap of a batch of heads, one upsert: a head still at its pre-image (``:pres``,
# each entity's, one JSON object) advances, an entity with no head on the branch gets one, and one
# whose head moved gets neither; returns the ones written. A head whose payload is {} reads as
# absent, so the pre-image of "absent" (:absent) matches it too. Driven by the batch, each row
# finding its head by the primary key in the executor, it reads the batch's heads and no others,
# whatever the planner believes the branch holds. As an UPDATE joined to the unnest, then an
# INSERT for the rest, it was planned: for a draft whose statistics (taken as the job began) said
# it held nothing, a custom plan read the draft's every head for each batch, and the generic plan a
# prepared statement comes to after five runs rescanned the batch for each head it named.
_CAS_HEADS = text(
    _INSERT_HEADS + _ADVANCE_TO_EXCLUDED
    + f" WHERE {EntityHeadORM.__tablename__}.content_hash = (:pres ->> EXCLUDED.entity_id) "
    f"OR ((:pres ->> EXCLUDED.entity_id) = :absent AND {EntityHeadORM.__tablename__}.content_hash "
    "= :empty) RETURNING entity_id",
).bindparams(*_head_arrays(), bindparam("pres", type_=JSONB))
# Every head this transaction writes carries its identity, set by the statement that writes it:
# ``trg_heads_identity`` need not read each one's version row (models.ensure_heads_identity).
_VOUCH_HEADS = text("SELECT set_config('graphver.heads_vouched', 'on', true)")


#: The columns a commit's version rows go as, an array each (unnest), ``_HEAD_BATCH`` rows a
#: statement, as the bootstrap writes its windows: an executemany sent a statement a row, and
#: encoding each row's parameters cost more than Postgres spent inserting it. Payloads go as JSON
#: text, cast by the statement (a delete's as JSON ``null``, as the JSONB column stored it).
_VERSION_ARRAYS = {
    "node": ("id", "entity_id", "op", "content_hash", "prev_content_hash", "payload", "actor", "urn",
             "entity_type", "display_name", "qualified_name"),
    "edge": ("id", "entity_id", "op", "content_hash", "prev_content_hash", "payload", "actor",
             "source_entity_id", "target_entity_id", "edge_type", "confidence", "discriminator"),
}


def _insert_versions_sql(kind: str) -> TextClause:
    names = _VERSION_ARRAYS[kind]
    table = (NodeVersionORM if kind == "node" else EdgeVersionORM).__table__.fullname
    picked = ", ".join(f"CAST(v.{c} AS jsonb)" if c == "payload" else f"v.{c}" for c in names)
    arrays = ", ".join(f"CAST(:{c} AS {'float8' if c == 'confidence' else 'text'}[])" for c in names)
    return text(f"INSERT INTO {table} (graph_id, commit_id, commit_seq, branch_id, created_at, "
                f"{', '.join(names)}) SELECT :graph_id, :commit_id, :commit_seq, :branch_id, "
                f":created_at, {picked} FROM unnest({arrays}) AS v({', '.join(names)})")


_INSERT_VERSIONS = {kind: _insert_versions_sql(kind) for kind in _VERSION_ARRAYS}


def _version_arrays(kind: str, rows: Sequence[dict]) -> Dict[str, list]:
    return {c: [json.dumps(r[c]) if c == "payload" else r[c] for r in rows] for c in _VERSION_ARRAYS[kind]}


def _head_identity(kind: str, payload: Optional[Mapping]) -> Tuple[Optional[str], ...]:
    """What a head pointer carries of its version (``_HEAD_ARRAYS``' last six): the columns the
    version row is written with, from its payload — a node's urn, qualified name and type, an
    edge's ends (``''`` read as none) and type (its payload's ``edge_type`` when it spells it so,
    as ``_skeletons_at`` reads it). None everywhere for a delete."""
    p = payload or {}
    if kind == "edge":
        return (None, None, None,
                p.get("sourceEntityId") or p.get("source_entity_id") or None,
                p.get("targetEntityId") or p.get("target_entity_id") or None,
                p.get("edgeType") if p.get("edgeType") is not None else p.get("edge_type"))
    return p.get("urn"), p.get("qualifiedName"), p.get("entityType"), None, None, None


def _live_heads_sql(model, kind: str, join: str = "") -> str:
    """``FROM … WHERE`` of a branch's live head versions of one kind: its head pointers joined to
    the version rows they name (and to ``join``), the tombstones left out."""
    return (f"FROM {EntityHeadORM.__table__.fullname} AS h JOIN {model.__table__.fullname} AS v "
            f"ON v.graph_id = :graph_id AND v.id = h.head_version_id {join}"
            f"WHERE h.graph_id = :graph_id AND h.branch_id = :branch_id AND h.entity_kind = '{kind}' "
            "AND NOT h.is_tombstone ")


# What a schema panel counts on a branch, in Postgres (:meth:`GraphVersioningService.schema_counts`).
_NODE_TYPE = "coalesce(v.entity_type, v.payload->>'entityType')"
_COUNT_NODE_TYPES = text(f"SELECT {_NODE_TYPE}, count(*) {_live_heads_sql(NodeVersionORM, 'node')}"
                         "GROUP BY 1")
_COUNT_EDGE_TYPES = text("SELECT coalesce(v.edge_type, v.payload->>'edgeType'), count(*) "
                         f"{_live_heads_sql(EdgeVersionORM, 'edge')}GROUP BY 1")
_NAMES_BY_ID = text(f"SELECT {_NODE_TYPE}, coalesce(v.display_name, v.payload->>'displayName') "
                    f"{_live_heads_sql(NodeVersionORM, 'node')}ORDER BY h.entity_id LIMIT :rows")
_TAGS_OF_V = ("CROSS JOIN LATERAL jsonb_array_elements_text(CASE WHEN jsonb_typeof(v.payload->'tags') "
              "= 'array' THEN v.payload->'tags' ELSE '[]'::jsonb END) AS t(tag) ")
_COUNT_TAGS = text(f"SELECT t.tag, count(*) {_live_heads_sql(NodeVersionORM, 'node', _TAGS_OF_V)}"
                   "AND t.tag <> '' GROUP BY 1")


def _copy_versions_sql(model, columns: str) -> "TextClause":
    """``INSERT … SELECT``: version rows of ``model`` written onto a branch as copies of the rows
    ``:src`` names in graph ``:src_graph`` — their payloads, identity ``columns`` and content hashes
    taken in Postgres, never read out — under the new ids ``:ids`` with ``:ops`` and ``:prevs`` (the
    narrow squash; a fork's merge copies from the fork). Each copy keeps its row's own ``actor`` —
    who made that change, not who published it (the commit names the publisher); ``:actor`` only
    for a row that names nobody. In the same statement each copy's entity's head on the branch is
    pointed at it, with the copy's hash and the identity a head carries (:func:`_head_identity`'s,
    as the copy holds it) — :data:`_UPSERT_HEADS`, without the copies read out and sent back.
    Returns how many heads it wrote: one a copy, so fewer than ``:src`` names only where a source
    row is missing."""
    table = model.__table__.fullname
    kind = "node" if model is NodeVersionORM else "edge"
    identity = ("urn, qualified_name, entity_type, NULL::text, NULL::text, NULL::text" if kind == "node"
                else "NULL::text, NULL::text, NULL::text, NULLIF(source_entity_id, ''), "
                     "NULLIF(target_entity_id, ''), coalesce(edge_type, payload ->> 'edge_type')")
    return text(
        f"WITH copied AS (INSERT INTO {table} (graph_id, id, entity_id, commit_id, commit_seq, "
        f"branch_id, op, content_hash, prev_content_hash, payload, actor, change_reason, created_at, "
        f"{columns}) "
        "SELECT :graph_id, v.id, s.entity_id, :commit_id, :commit_seq, :branch_id, v.op, "
        f"s.content_hash, v.prev, s.payload, COALESCE(s.actor, :actor), NULL, :now, "
        f"{', '.join('s.' + c.strip() for c in columns.split(','))} "
        "FROM unnest(:src, :ids, :ops, :prevs) AS v(src, id, op, prev) "
        f"JOIN {table} AS s ON s.graph_id = :src_graph AND s.id = v.src "
        f"RETURNING entity_id, id, content_hash, {identity}), "
        f"headed AS ({_INTO_HEADS}SELECT :graph_id, :branch_id, c.entity_id, '{kind}', c.id, "
        "c.content_hash, false, :now, c.urn, c.qname, c.etype, c.src, c.tgt, c.rtype "
        "FROM copied AS c(entity_id, id, content_hash, urn, qname, etype, src, tgt, rtype) "
        f"ON CONFLICT (graph_id, branch_id, entity_id) {_ADVANCE_TO_EXCLUDED} RETURNING 1) "
        "SELECT count(*) FROM headed",
    ).bindparams(*(bindparam(name, type_=ARRAY(Text)) for name in ("src", "ids", "ops", "prevs")))


_COPY_NODE_VERSIONS = _copy_versions_sql(NodeVersionORM, "urn, entity_type, display_name, qualified_name")
_COPY_EDGE_VERSIONS = _copy_versions_sql(
    EdgeVersionORM, "source_entity_id, target_entity_id, edge_type, confidence, discriminator")
#: The paged squash's edges, staged by its node pass for its two edge passes
#: (:meth:`GraphVersioningService._squash_paged`): each live edge head of the draft as its version
#: row resolved it, with its version row on ``main`` at the base as
#: :meth:`GraphVersioningService._skeleton_rows_at` read it (``prev_*``; NULL where ``main`` had
#: none), and ``is_new`` where ``main`` held no live value. Temporary, so it goes with the
#: transaction, committed or not.
_STAGED_COLUMNS = ("entity_id, kind, version_id, content_hash, edge_type, source_id, target_id, "
                   "prev_kind, prev_op, prev_hash, prev_urn, prev_type, prev_src, prev_tgt")
_STAGE_EDGES_TABLE = text(
    "CREATE TEMP TABLE squash_edges (is_new boolean NOT NULL, entity_id text NOT NULL, kind text, "
    "version_id text, content_hash text, edge_type text, source_id text, target_id text, "
    "prev_kind text, prev_op text, prev_hash text, prev_urn text, prev_type text, prev_src text, "
    "prev_tgt text, PRIMARY KEY (is_new, entity_id)) ON COMMIT DROP")
_STAGE_EDGES = text(
    f"INSERT INTO pg_temp.squash_edges (is_new, {_STAGED_COLUMNS}) SELECT * FROM unnest(:news, :eids, "
    ":kinds, :vids, :hashes, :types, :srcs, :tgts, :prev_kinds, :prev_ops, :prev_hashes, :prev_urns, "
    ":prev_types, :prev_srcs, :prev_tgts)",
).bindparams(bindparam("news", type_=ARRAY(Boolean)), *(bindparam(name, type_=ARRAY(Text)) for name in (
    "eids", "kinds", "vids", "hashes", "types", "srcs", "tgts", "prev_kinds", "prev_ops", "prev_hashes",
    "prev_urns", "prev_types", "prev_srcs", "prev_tgts")))
_STAGED_EDGES = text(
    f"SELECT {_STAGED_COLUMNS} FROM pg_temp.squash_edges WHERE is_new = :new AND entity_id > :after "
    "ORDER BY entity_id LIMIT :rows")
# SET LOCAL lock_timeout with a bound value (set_config's third argument, is_local).
_SET_LOCK_TIMEOUT = text("SELECT set_config('lock_timeout', :ms, true)")
# SET LOCAL plan_cache_mode, the same way.
_PLAN_CACHE_MODE = text("SELECT set_config('plan_cache_mode', :mode, true)")


class _StaleHead(Exception):
    """Internal retry signal: a per-entity head compare-and-swap missed — the entity's head moved
    between this commit's state read and its write (a concurrent same-branch writer won the race, or
    a concurrent create beat us). Caught by ``_retry_seq``, which re-runs the whole commit against
    fresh state (auto-rebase; a genuine same-field clash then surfaces as ``MergeConflict``). This is
    what makes same-branch concurrent writes lose-free without a coarse per-graph lock."""


class ConcurrencyError(RuntimeError):
    """Raised when a publish would violate referential integrity (e.g. a
    surviving edge points at a node the merge tombstoned). A stale base is *not*
    an error — it is auto-rebased; only genuine conflicts block a publish."""


class ChangeListTooLarge(RuntimeError):
    """An origin past ``CHANGE_LIST_MAX``: counted, not listed — so not exported either."""

    def __init__(self, too_large: Mapping[str, object]):
        super().__init__("too many changes to list")
        self.too_large = dict(too_large)


class MergeConflict(RuntimeError):
    """Raised when a 3-way rebase/merge has unresolved field-level conflicts.

    ``.conflicts`` is a JSON-able list of ``{entity_id, path, base, ours, theirs,
    kind}`` for the UI to resolve; resubmit ``publish(..., resolutions=...)`` with
    the chosen payloads to land the merge.
    """

    def __init__(self, conflicts, current: Optional[Mapping[str, Tuple[str, Optional[dict]]]] = None,
                 seeds: Optional[Mapping[str, Optional[dict]]] = None):
        super().__init__(f"{len(conflicts)} unresolved merge conflict(s)")
        self.conflicts = conflicts
        #: entity_id → (kind, the value the edit conflicts WITH) — what a client rebases onto.
        #: Filled by ``apply_ops``'s optimistic-concurrency check; empty for a merge/publish.
        self.current = dict(current or {})
        #: entity_id → the draft's own value of each conflicting entity — what a resolution is
        #: built on (as a pull answers). Filled by a review's merge.
        self.seeds = dict(seeds or {})


@dataclass
class ApplyResult:
    """What one ``apply_ops`` batch wrote."""

    commit_id: Optional[str]
    #: entity_id → (kind, the value after this batch — ``None`` once deleted) for every entity the
    #: batch addressed or cascaded, changed or not: what a client refreshes its copies (and their
    #: optimistic-concurrency tokens) from, so the next edit of the same entity is not a conflict
    #: with its own last save.
    written: Dict[str, Tuple[str, Optional[dict]]]
    #: node entity_id → urn for every node the batch read or wrote (edge endpoints included).
    urns: Dict[str, str] = field(default_factory=dict)
    #: entity_id → the name the batch called it by, for each op a urn was resolved for
    #: (``from_client``): what the caller answers and refers to it as.
    names: Dict[str, str] = field(default_factory=dict)


class KnownState(NamedTuple):
    """What a writer of a draft read of it for a batch, for :meth:`GraphVersioningService.apply_ops`
    to take instead of reading the same rows again (an import window's lookups). ``token``: the
    draft's ``(head_commit_id, base_commit_seq)`` as it was BEFORE those reads. ``values``: each
    live entity's payload, as JSON text (parsed afresh by every attempt, so none shares a value).
    ``skeletons``: entities as :meth:`GraphVersioningService._current_skeletons` gives them.

    Taken on a batch's first attempt only, and only while the draft, under its lock, still has
    that head and base: every write to a draft's heads is a commit that moves its head, and main
    at the draft's base never changes, so nothing has changed what was read."""
    token: Tuple[Optional[str], int]
    values: Mapping[str, str]
    skeletons: Mapping[str, Optional[dict]]


class OntologyViolation(RuntimeError):
    """Raised when ops/commit entities violate a graph's ontology under ``strict``
    enforcement. ``.violations`` is a JSON-able ``[{entity_id, kind, reason}]``."""

    def __init__(self, violations):
        super().__init__(f"{len(violations)} ontology violation(s)")
        self.violations = violations


class ApprovalRequired(RuntimeError):
    """A PR's approvals don't meet its rule yet — merge is blocked. ``pending``: those asked who
    haven't approved (a group as ``group:<id>``); ``stale``: those of them whose approval was of an
    earlier version of the PR; ``required`` / ``have``: approvals needed, and standing."""

    def __init__(self, pr_id: str, pending, stale=(), required: int = 0, have: int = 0):
        super().__init__(f"pr {pr_id} needs approval from {pending}")
        self.pr_id = pr_id
        self.pending = list(pending)
        self.stale = list(stale)
        self.required, self.have = required, have


class ThreadsOpen(RuntimeError):
    """The data source's policy holds a review while it has open threads: resolve them first."""

    def __init__(self, pr_id: str, count: int):
        super().__init__(f"pr {pr_id} has {count} open thread(s)")
        self.pr_id, self.count = pr_id, count


# Peak bytes of RSS `sync_ingest` costs per entity, MEASURED — not guessed. A 478,430-entity
# resync peaked at 2,095 MiB over a 65 MiB baseline: 2,030 MiB / 478,430 = 4.45 KiB/entity,
# rounded up. It is the price of holding ~6 whole-graph structures at once (the snapshot, base,
# ours, theirs, merged, plus the urn/edge match indexes). Used only to tell the operator the
# truth in the refusal message, and to size the default limit.
_SYNC_BYTES_PER_ENTITY = 4_600

# A node's fields a read of a FalkorDB graph hands back filled in when the node has none: the
# projector writes each so (`projection._node_item`), and the reader's model defaults some. Empty
# like this, a field the node's history doesn't hold is not a change (_as_history_holds).
_FILLED_IN = {"displayName": "", "qualifiedName": "", "description": "", "tags": [],
              "layerAssignment": "", "childCount": 0, "sourceSystem": "", "lastSyncedAt": "",
              "properties": {}}


def _same_type(held: Optional[str], read: Optional[str]) -> bool:
    """One type in two casings: types are matched without case (``canonicalize_payload_types``)."""
    return bool(held and read) and str(held).upper() == str(read).upper()


class GraphTooLargeToSync(RuntimeError):
    """A re-sync of this graph would not fit in memory, so we refuse it instead of dying.

    ``sync_ingest`` reconstructs the ENTIRE graph several times over to do its 3-way merge —
    the external snapshot, the state at the last sync, the state at head, the merged result,
    and the indexes used to match them. Measured on a 478,430-entity graph: **2.03 GB of RAM
    to compute 808 changes**, in one HTTP request, on the web tier. That is ~4.5 KiB per
    entity, and it scales linearly: the 7.7M-entity model would ask for roughly 30 GB and
    take the API process down with it.

    This is a real limitation, not a policy: above the threshold the operation does not work.
    Refusing with an honest number is strictly better than an OOM, because an OOM kills every
    other request in flight too, and tells nobody why.

    The fix is designed (stream the snapshot, discard by content hash, merge only the touched
    set, run it on the worker rather than the web tier) — see
    ``docs/versioning/11-resync-at-any-scale.md``. When it lands, this guard goes.
    """

    def __init__(self, entities: int, limit: int):
        gb = entities * _SYNC_BYTES_PER_ENTITY / 1_073_741_824
        super().__init__(
            f"this data source has {entities:,} items, and re-syncing currently loads the "
            f"whole graph into memory — about {gb:.1f} GB for this one, which would take the "
            f"service down. Re-sync is limited to {limit:,} items until the streaming "
            f"re-sync ships."
        )
        self.entities = entities
        self.limit = limit
        self.estimated_bytes = int(entities * _SYNC_BYTES_PER_ENTITY)


class DiffTooLarge(RuntimeError):
    """A draft changes more entities than its Changes tree lays out (``DIFF_TREE_MAX_CHANGES``):
    its summary is counts only, and the tree has no children to page through."""

    def __init__(self, changed: int, limit: int, listing: Optional[Dict[str, object]] = None):
        super().__init__(f"this draft changes {changed} entities; the tree lists up to {limit}")
        self.changed = changed
        self.limit = limit
        #: Where the same changes are listed a page at a time (``/graphs/{gid}/diff/*``) when that
        #: is not the review's own draft — a fork's: ``{graphId, fromSeq, toSeq}``.
        self.listing = listing


#: Why a draft behind ``main`` must pull before it lands (``NotUpToDate.reason``, doc 19 §3.5).
PULL_PEOPLE = "people"      # a person changed main since the draft's base
PULL_OVERLAP = "overlap"    # automation changed an entity the draft changes, or an edge's end
PULL_SIZE = "size"          # too large a draft to merge onto a moved main: pull, then publish


class NotUpToDate(RuntimeError):
    """A draft is behind ``main`` and must pull the latest changes (rebase) before it can be
    merged — the 'require up to date before merging' gate. ``.behind_by`` is how many commits it
    lags so the UI can prompt a one-click 'Pull latest'; ``.reason`` why it must
    (``PULL_PEOPLE``, ``PULL_OVERLAP`` or ``PULL_SIZE``: :meth:`GraphVersioningService._pull_needed`)."""

    def __init__(self, branch_id: str, base_seq: int, head_seq: int, *, reason: str = PULL_PEOPLE):
        why = {PULL_OVERLAP: "automation changed what it changes since",
               PULL_SIZE: "it is too large to merge onto a moved main"}.get(reason, "")
        super().__init__(
            f"draft {branch_id} is out of date (base {base_seq} < main {head_seq})"
            + (f": {why}" if why else "") + "; pull the latest changes before merging")
        self.branch_id = branch_id
        self.base_seq = base_seq
        self.head_seq = head_seq
        self.behind_by = head_seq - base_seq
        self.reason = reason


class PullRequestExists(RuntimeError):
    """A branch already has a live (non-terminal) pull request, and a branch may have at most one.

    This is not an arbitrary restriction — it falls out of what a PR *is* here. A PR points at a
    source *branch* and its diff is computed live from that branch at read time, never snapshotted.
    So commits pushed after the PR was raised are **already** part of it, and a second PR from the
    same branch would be a duplicate of the first, not a new proposal. Merging either one marks the
    branch ``merged``, at which point the sibling is unmergeable (it fails ``_require_open``) — a
    dead row the UI still renders as actionable.

    ``.pr_id`` lets the caller route the user to the review that already exists instead of dead-ending
    on an error."""

    def __init__(self, pr_id: str, branch_id: str, title: Optional[str] = None):
        super().__init__(
            f"branch {branch_id} already has an open pull request ({pr_id}); "
            f"its new commits are already included in that review")
        self.pr_id = pr_id
        self.branch_id = branch_id
        self.title = title


#: editor and maintainer may edit; only maintainer (and the owner) may manage/publish.
ROLE_RANK = {"viewer": 1, "editor": 2, "maintainer": 3}

# Terminal PR statuses — a merged or closed PR no longer "needs attention", so it is excluded
# from the active-PR scope the view indicator counts (the rest: open/mergeable/approved/conflicts).
# It is also the definition of "live" for the one-live-PR-per-branch invariant (PullRequestExists,
# uq_mr_live_source_branch): a PR is live until it is merged or closed.
_TERMINAL_PR_STATUS = ("merged", "closed")
#: The review inbox's queues (:meth:`GraphVersioningService.review_inbox`).
INBOX_QUEUES = ("needs_review", "waiting", "sent_back", "ready", "open", "done")
#: The most live reviews the inbox reads at once; past it, the oldest are left out (``capped``).
INBOX_LIVE_CAP = 1000
#: A draft's own rows, table by table — its heads first, so a draft whose removal is cut off reads as
#: ``main`` from the start — each with the columns of the index that finds a branch's rows, which
#: its windows are ordered by so each window is an index scan (``purge_worker.delete_window``).
_DRAFT_ROWS: Tuple[Tuple[str, str], ...] = (
    ("entity_heads", "graph_id, branch_id, entity_id"),
    ("working_changes", "graph_id, branch_id, seq"),
    ("merkle_nodes", "graph_id, branch_id, path, commit_seq"),
    ("edge_versions", "graph_id, branch_id, commit_seq"),
    ("node_versions", "graph_id, branch_id, commit_seq"),
)


def _of_workspaces(graph_id, workspace_ids: Optional[Collection[str]],
                   except_ids: Collection[str]) -> List[Any]:
    """What keeps a sweep to the graphs (``graph_id``, a column) of ``workspace_ids`` (None: any)
    and of none of ``except_ids``: the graph store can't join the workspaces whose settings decide."""
    where: List[Any] = []
    if workspace_ids is not None:
        where.append(graph_id.in_(select(GraphORM.id).where(GraphORM.workspace_id.in_(workspace_ids))))
    if except_ids:
        where.append(graph_id.not_in(select(GraphORM.id).where(GraphORM.workspace_id.in_(except_ids))))
    return where

# Commit kinds a machine writes; every other kind on main is a person's work. The same split
# lifecycle.py uses. The sync curation guard reads it (see _human_commit_in_sync_base).
_MACHINE_COMMIT_KINDS = ("genesis", "import", "sync")

# How many of others' newest commits a freshness poll reads for "saved since": a client that sends an
# old head costs no more than one that keeps up (branch_freshness).
_SAVED_SINCE_SCAN = 200

# The biggest draft a freshness poll reads in full to say whether automation that moved main touched
# what it changes (branch_freshness). Past it, publishing says so (``reason: overlap``).
_FRESHNESS_OVERLAP_MAX = 10_000

# What a live fork in a fork list says of how far it is from its parent (_fork_distance).
_FORK_DISTANCE = ("ahead", "behind", "update_recommended", "reads_from", "counts_capped")

# A fork's candidate count (_fork_candidates) per version of the fork and ceiling, as each engine a
# request builds for a fork asks for it (fork_reads_from): at 145,000 candidates it costs 70 ms. And
# where a draft's reads go (draft_reads_from), per version of the draft and limits.
_FORK_COUNTS: "OrderedDict[tuple, int | str]" = OrderedDict()
_FORK_COUNTS_KEPT = 4096

# An "enable version control" job in one of these states means its graph isn't a graph yet: the
# head is parked at genesis and the import is half-written. A failed job counts — it must be
# resumed or cancelled, never written around (bootstrap_unfinished, main_heads).
_UNFINISHED_ENABLEMENT = ("pending", "running", "failed")

# The "nothing came in" answer for a pull that was already up to date (see _incoming_from_main).
# Same shape as a real one, so a client never has to special-case the no-op.
_EMPTY_INCOMING: Dict[str, object] = {
    "branch_id": None, "commit_ids": [], "commit_count": 0, "contributors": [],
    "stats": {"create": 0, "update": 0, "delete": 0}, "from_seq": 0, "to_seq": 0,
}


def serves_head(projected: int, committed: int, status: Optional[str]) -> bool:
    """Whether a projection serves reads of main at its head: it holds the head and no load of it is
    under way — a loaded key serves once its summaries are built too. Whatever the Graph residency
    switch says: only residency writes ``rehydrating``, and its load is finished either way."""
    return projected >= committed and status != "rehydrating"


# A key in none of these states has nothing to serve: it is out of FalkorDB or being loaded into
# it, or an operator reset it (doc 17; ``reseeding``).
_SERVES_NOTHING = ("rehydrating", "evicted", "waiting_capacity", "reseeding")


def serving_seq(projected: int, committed: int, status: Optional[str],
                served: Optional[int], max_lag: Optional[int] = None) -> Optional[int]:
    """The version of main a projection's key serves reads of main at; None sends them to Postgres.

    The head while the key holds it (:func:`serves_head`). Behind it, while the projection catches
    up or rebuilds in place: the version the key last published (its watermark, or during a
    rebuild, which resets that, ``served_commit_seq``) — complete with its lineage summaries, with
    part of the next window or of the rebuild's repairs over it. ``max_lag`` caps how many versions
    behind: the graph's, as its read mode resolves (``build_policy.read_mode_for``: 0, the head
    only, for a graph read ``latest``; else ``reads.maxVersionsBehind``, -1 for any); None, the
    deployment's ``GRAPHVER_READ_MAX_LAG``. None while the key is out of FalkorDB, being loaded
    or reset, or holds no published version (a first seed, a move, an Adopt, a lost key). Seq 1 is
    a graph's genesis, its empty first commit: a key at it holds nothing anyone published — a new
    graph's key is empty, and an enabled source's own graph is not yet a version history holds."""
    if serves_head(projected, committed, status):
        return committed
    if status in _SERVES_NOTHING:
        return None
    held = projected or served or 0
    lag = config.READ_MAX_LAG if max_lag is None else max_lag
    if held <= 1 or (lag >= 0 and committed - held > lag):
        return None
    return held


def fork_serving_seq(serving: Optional[int], fresh: bool, status: Optional[str],
                     window_rows: Optional[int], last_error: Optional[str]) -> Optional[int]:
    """The version of its root's main a fork lays its patch set over in the root's key: the one the
    key serves main's readers (``serving``, :func:`serving_seq`) while the key holds exactly that —
    its head, or behind it, idle since it published, with no window in flight (``window_rows``) and
    no failed pass (``last_error``) that may have written part of one. Main's readers take a key
    part-way through a window as it is; a fork never shows a change its root made after the fork's
    base, and a key part-way through one would show some. None: the fork reads its root's main
    from Postgres."""
    if fresh or (status == "idle" and window_rows is None and not last_error):
        return serving
    return None


def residency_state_of(status: str, projected: int, key: Optional[str],
                       graph_id: str) -> Optional[str]:
    """Whether a graph's key is in FalkorDB, as residency shows it (doc 17): ``evicted``,
    ``rehydrating`` (being loaded) or ``waiting_capacity`` as its status says; None with no key
    (unpinned); ``rehydrating`` too while its key is written from nothing (a move's, an Adopt's,
    a first seed: watermark 0); else ``resident``."""
    if status in ("evicted", "rehydrating", "waiting_capacity"):
        return status
    if key in (None, f"gv_{graph_id}"):
        return None
    return "rehydrating" if projected == 0 else "resident"


def residency_state_sql(status, projected, key, graph_id):
    """:func:`residency_state_of` as a SQL expression over the columns that decide it (``status``
    already coalesced to ``idle``): the same answer, row for row, so a filter lists the graphs a
    figure counts and a row says."""
    return case(
        (status.in_(("evicted", "rehydrating", "waiting_capacity")), status),
        (or_(key.is_(None), key == literal("gv_") + graph_id), null()),
        (func.coalesce(projected, 0) == 0, "rehydrating"),
        else_="resident")


def bootstrap_unfinished(graph_id) -> tuple:
    """The ``jobs`` rows that say a graph's "enable version control" job has not COMPLETED
    (:meth:`GraphVersioningService._assert_not_bootstrapping`). ``graph_id`` is an id or a
    column, so the same test correlates into a query over many graphs."""
    return (JobORM.job_type == "bootstrap", JobORM.graph_id == graph_id,
            JobORM.status.in_(_UNFINISHED_ENABLEMENT))


async def fork_base_at(s, fork: GraphORM, seq: int) -> int:
    """The seq of its parent's ``main`` a fork's ``main`` reads at ``seq``: the ``parent_seq`` of
    the latest base it took at or before ``seq`` (``fork_bases``), or ``seq`` itself before the
    first — a fork shares its parent's history up to its fork point. A fork with no base row (one
    forked before the table, not yet given its row) reads at its fork point, as it always did."""
    latest = (select(ForkBaseORM.parent_seq)
              .where(ForkBaseORM.fork_graph_id == fork.id, ForkBaseORM.fork_seq <= seq)
              .order_by(ForkBaseORM.fork_seq.desc()).limit(1).scalar_subquery())
    based = select(ForkBaseORM.fork_seq).where(ForkBaseORM.fork_graph_id == fork.id).exists()
    parent_seq, has_base = (await s.execute(select(latest, based))).one()
    if parent_seq is not None:
        return parent_seq
    if has_base:
        return seq
    if fork.fork_base_commit_seq is None:
        logger.warning("fork %s has no fork_base_commit_seq; reading its parent at genesis (0)",
                       fork.id)
    return min(seq, fork.fork_base_commit_seq or 0)


@dataclass(frozen=True)
class Viewer:
    """Who is asking — used to scope draft/PR reads. ``can_manage`` is workspace
    ``datasource:manage``; ``can_read`` is ``datasource:read``, which opens public drafts. Managing
    opens no private draft: those are read by their owner, their members and their review's people
    only. Supplied only from the HTTP layer; when a read is called without a Viewer (internal
    callers / tests) no scoping is applied. ``groups``: the actor's teams, when the caller already
    has them; used as given. Left empty, as every route leaves it (``viewer_ctx`` reads no teams),
    the service looks them up itself (:func:`_load_actor_groups`, which leaves a deleted team out),
    only when a team's row could decide. A public draft's reads never need them, and a service
    account's lookup costs no query."""
    actor: str
    can_manage: bool = False
    groups: Tuple[str, ...] = ()
    can_read: bool = False


async def _load_actor_groups(actor: str) -> Tuple[str, ...]:
    """The live group ids *actor* belongs to, from the management DB (READONLY pool, so it never waits
    on a second WEB-pool connection while the request holds one). A deleted group keeps its member
    rows and the drafts' rows for it, so it is left out here. A failed lookup is
    :class:`GroupsUnavailable`, never "no groups": that would refuse a member. A service account
    is in no team: ``()``, with no query."""
    if is_service_account(actor):
        return ()
    from backend.app.db.engine import get_readonly_session
    from backend.app.db.models import GroupMemberORM, GroupORM
    try:
        async with get_readonly_session() as ms:
            return tuple((await ms.execute(
                select(GroupMemberORM.group_id).join(GroupORM, GroupORM.id == GroupMemberORM.group_id)
                .where(GroupMemberORM.user_id == actor, GroupORM.deleted_at.is_(None))
            )).scalars().all())
    except Exception as exc:
        raise GroupsUnavailable() from exc


def _forget_build(ps, *, keep: Optional[Tuple[str, str]] = None) -> None:
    """Drop the build a graph has, if any, inside the caller's transaction: its key is retired at
    once (the next retire run drops it) and the build columns are cleared. For a change that makes
    a build pointless, a rebuild or a move: the serving key it was built beside no longer holds
    what it is copied from. ``keep`` (``(provider, key)``): the key the change goes on with, when
    it is the build's — that one is not retired. A move's build onto a key that was waiting out
    its grace (``target.retired``) gives that key back its own entry, as it was: readers finishing
    on it keep it, and a move back onto it stays cheap, until its grace ends."""
    state = getattr(ps, "candidate_state", None)
    if not isinstance(state, dict):
        return
    default = config.DEFAULT_FALKOR_PROVIDER
    if ps.candidate_graph_name and (ps.candidate_provider or default,
                                    ps.candidate_graph_name) != keep:
        target = state.get("target") if isinstance(state.get("target"), dict) else {}
        was = [e for e in target.get("retired") or [] if isinstance(e, dict)]
        ps.retired_keys = [*(ps.retired_keys or []), *(was or [{
            "name": ps.candidate_graph_name, "provider": ps.candidate_provider,
            "retireAfter": datetime.now(timezone.utc).isoformat(), "afterSeq": 0,
            "build": state.get("id")}])]
    ps.candidate_graph_name = ps.candidate_provider = None
    ps.candidate_seq = None
    ps.candidate_state = None


def _read_mode(ps, graph) -> "build_policy.ReadMode":
    """A graph's read mode from its rows (``build_policy.read_mode_for``): its workspace and data
    source, whether its copy is the platform's, and the mode its projection state holds. A graph
    with no projection state has no copy of its own."""
    return build_policy.read_mode_for(
        workspace_id=graph.workspace_id if graph is not None else None,
        data_source_id=graph.data_source_id if graph is not None else None,
        platform_copy=bool(getattr(ps, "owns_falkor_graph", False)),
        own=getattr(ps, "read_mode", None))


def _beside_ok(ps, graph, *, reason: str) -> bool:
    """Whether a graph's row lets a rebuild or a move (``reason``) be built beside its key, as
    ``candidates.beside_wanted`` lets the policy: a live graph and no fork; a key the platform owns
    and has pinned; idle (no pass in flight, no rebuild or reset in place, not out of FalkorDB);
    and serving reads of main a version it published (``serving_seq``, within the graph's
    ``reads.maxVersionsBehind``), past genesis — so its readers keep that version until the switch,
    and a build only ever exists beside a key that serves. A move also needs the key to hold that
    version whole as far as the row tells, with no window part-written into it: beside would keep
    its readers on a key part way between versions, where a move in place sends them to Postgres,
    which is exact. A rebuild takes the key as it is: in place would serve it partly written too.
    Read under the graph's lock, with the row locked."""
    if graph is None or graph.deleted_at is not None or graph.fork_parent_graph_id is not None:
        return False
    if not ps.owns_falkor_graph or ps.falkor_graph_name in (None, f"gv_{ps.graph_id}"):
        return False
    if ps.status != "idle" or (ps.projected_commit_seq or 0) <= 1:
        return False
    if serving_seq(ps.projected_commit_seq, graph.main_head_commit_seq, ps.status,
                   ps.served_commit_seq, _read_mode(ps, graph).max_behind) is None:
        return False
    if reason == "move":
        return ps.served_commit_seq == ps.projected_commit_seq and ps.window_rows is None
    return True


#: :func:`_record_build`'s ``last_error`` when the build leaves it as it is.
_KEEP = object()


def _record_build(ps, *, state: Dict[str, object], name: Optional[str],
                  provider: Optional[str], last_error: object = _KEEP) -> None:
    """Ask for a build of ``ps``'s graph inside the caller's transaction, which holds the graph's
    lock and the row: ``state`` (``candidates.new_state``) in key ``name`` on ``provider``, holding
    no version yet. The poll's backoff is cleared, so it takes the build up at once, and the epoch
    is bumped: a pass that read the row before this transaction loses its claim, writing nothing.
    The serving key keeps everything it serves from: its watermark, its served version, its status,
    a window in flight, its pin and shard map — and its last error, which describes it, not the
    build (``last_error`` replaces it: a rebuild the projector started on its own says why)."""
    ps.candidate_graph_name, ps.candidate_provider = name, provider
    ps.candidate_seq = None
    ps.candidate_state = state
    ps.failed_attempts = 0
    ps.next_retry_at = None
    if last_error is not _KEEP:
        ps.last_error = last_error
    ps.epoch = ProjectionStateORM.epoch + 1


def _rebuild_in_place(ps, head: int, *, cause: str, why: Optional[str] = None) -> None:
    """A rebuild in place, inside the caller's transaction: the watermark goes to 0 and the target
    to ``head``, so the next pass reconciles the serving key with committed main from Postgres,
    and the epoch is bumped so a pass in flight cannot publish over it. An operator's rebuild
    (``cause`` operator) clears the last error, as a request always has; one the projector started
    on its own (``drift``, ``failures``) says why (``why``) until it publishes, and starts the
    count of failures under pressure again (``FalkorProjector._escalate``)."""
    ps.projected_commit_seq = 0
    ps.target_commit_seq = head
    ps.epoch = ProjectionStateORM.epoch + 1
    ps.failed_attempts = 0
    ps.next_retry_at = None
    if cause == "operator":
        ps.status = "rebuilding"
        ps.last_error = None
        return
    ps.status = "rehydrating" if ps.status == "rehydrating" else "rebuilding"
    ps.pressure_failures = 0
    ps.last_error = f"rebuilding on its own: {why}"[:500]


def _move_in_place(ps, graph, *, key: str, provider: str, actor: Optional[str],
                   shard_map: Optional[dict], grace_secs: int) -> Tuple[Dict[str, object], bool]:
    """A move in place, inside the caller's transaction (doc 14 §6 KeyMigration, phase 1: a reseed
    move): the pin swaps to ``key`` on ``provider``, the platform owning it; the watermark goes to
    0 (``reseeding``), so the next pass reconciles all of committed main into the new key while
    reads fall back to Postgres; the epoch is bumped so a pass in flight cannot publish over it.
    The old key joins ``retired_keys``, due once the new key has caught up and ``grace_secs`` have
    passed, and ``key`` leaves them (a move back). A graph out of FalkorDB only changes its pin: a
    load in flight is fenced off and the graph evicted again, to wait its turn. Returns the retired
    entry, and whether the graph is out of FalkorDB (its load is the caller's to ask for)."""
    default = config.DEFAULT_FALKOR_PROVIDER
    retired = list(ps.retired_keys or [])
    own = [e for e in retired if ((e.get("provider") or default), e["name"]) == (provider, key)]
    entry = {"name": ps.falkor_graph_name, "provider": ps.falkor_provider,
             "retireAfter": (datetime.now(timezone.utc)
                             + timedelta(seconds=grace_secs)).isoformat(),
             "afterSeq": graph.main_head_commit_seq, "movedBy": actor}
    ps.falkor_graph_name, ps.falkor_provider, ps.owns_falkor_graph = key, provider, True
    ps.projected_commit_seq = 0
    ps.served_commit_seq = None        # the new key is written from nothing
    ps.target_commit_seq = graph.main_head_commit_seq
    out = ps.status in ("evicted", "waiting_capacity", "rehydrating")
    if not out:
        ps.status = "reseeding"
    elif ps.status == "rehydrating":
        ps.status, ps.rehydrating_since = "evicted", None
    ps.last_error = None
    ps.failed_attempts = 0
    ps.next_retry_at = None
    ps.progress_done = ps.progress_total = None
    ps.epoch = ProjectionStateORM.epoch + 1     # a pass in flight must not write over it
    ps.retired_keys = [e for e in retired if e not in own] + [entry]
    ps.shard_map = shard_map
    return entry, out


def _rebuild_after_move(ps, graph, rebuild: Dict[str, object], *, beside: bool) -> str:
    """What becomes of the rebuild a cancelled move carried (``rebuild``: ``{cause, why}``), inside
    the caller's transaction, which holds the graph's lock and the row: built beside the key the
    graph is on when ``beside`` (the policy's and :func:`_beside_ok`'s answer), else made in place
    as its request or the escalation would have made it (:func:`_rebuild_in_place`). Returns
    ``beside``, ``in_place``, ``load`` (an operator's rebuild of a graph out of FalkorDB: its load
    is the caller's to ask for, after the commit) or ``dropped`` (one the projector started, of a
    graph out of FalkorDB: its next read loads it), as
    :meth:`GraphVersioningService.drop_candidate` does for a rebuild's dropped build."""
    cause, why = str(rebuild.get("cause") or "operator"), rebuild.get("why")
    if beside:
        serving = ps.falkor_graph_name
        _record_build(
            ps, state=candidates.new_state("rebuild", now=_now(),
                                           rebuild={"cause": cause, "why": why}),
            name=keymigrate.build_key(serving, {serving, *(
                e.get("name") for e in ps.retired_keys or [])}),
            provider=ps.falkor_provider,
            **({} if cause == "operator" else
               {"last_error": f"rebuilding beside on its own: {why}"[:500]}))
        return "beside"
    if ps.status == "idle":
        _rebuild_in_place(ps, graph.main_head_commit_seq, cause=cause, why=why)
        return "in_place"
    if ps.status in ("evicted", "waiting_capacity") and cause == "operator":
        return "load"
    return "dropped"


def _move_not_made(ps) -> None:
    """A move's build dropped without the move, inside the caller's transaction: another graph
    projects into its key, so the graph stays on the key it serves from. The key is retired at
    once (the retire run leaves another graph's pin alone), and the last error says why."""
    key = ps.candidate_graph_name
    _forget_build(ps)
    ps.last_error = f"the move to '{key}' was not made: another graph projects into it"


async def source_drafts(s, commits: Sequence[Any]) -> Dict[str, Dict[str, Optional[str]]]:
    """``{commit id: {source_draft_name, source_draft_note}}`` for the published revisions among
    ``commits`` (each with ``id``, ``kind`` and ``source_branch_id``): the draft each came from, and
    what that draft says of itself — a promotion's says where its data came from. Drafts are never
    deleted, so a revision keeps its origin after the draft's changes are pruned."""
    of = {c.id: c.source_branch_id for c in commits if c.kind == "squash_publish" and c.source_branch_id}
    if not of:
        return {}
    said = {b.id: b for b in (await s.execute(
        select(BranchORM.id, BranchORM.name, BranchORM.description)
        .where(BranchORM.id.in_(set(of.values()))))).all()}
    return {cid: {"source_draft_name": said[bid].name, "source_draft_note": said[bid].description}
            for cid, bid in of.items() if bid in said}


class GraphVersioningService:
    """Service over the ``graphver`` store.  Each public method is one
    transaction (via :func:`db.graphver_session`) unless a session is passed."""

    def __init__(self, session_factory=db.graphver_session):
        self._session = session_factory
        self._merkle = MerkleStore()

    @contextlib.asynccontextmanager
    async def _session_scope(self, session=None):
        """Run within a caller-provided session (the caller owns commit/rollback, so
        several service calls compose into ONE atomic transaction) or, when none is
        given, open a fresh self-committing one. Lets the bootstrap create the graph
        and seed it in a single all-or-nothing transaction."""
        if session is not None:
            yield session
        else:
            async with self._session() as s:
                yield s

    # ------------------------------------------------------------------ #
    # Graph + branch lifecycle                                            #
    # ------------------------------------------------------------------ #
    async def create_graph(
        self,
        *,
        data_source_id: str,
        workspace_id: str,
        kind: str = "manual",
        # True ONLY when the versioning layer itself mints the FalkorDB graph (blank models,
        # forks). False when we are PINNED to a graph that already existed — the customer's.
        # Defaults to False on purpose: see the note at the ProjectionStateORM below.
        owns_falkor_graph: bool = False,
        actor: Optional[str] = None,
        base_ontology_id: Optional[str] = None,
        tenant_id: Optional[str] = None,
        falkor_graph_name: Optional[str] = None,
        falkor_provider: Optional[str] = None,
        provider_aliases: Sequence[str] = (),
        ontology_spec: Optional[Mapping] = None,
        ontology_enforcement: Optional[str] = None,
        session=None,
    ) -> Dict[str, str]:
        """Create a blank versioned graph: graph row + ``main`` branch + empty
        genesis commit + projection state, in the residency class in force for it
        (``residency_policy.default_class``).  Returns ids and the genesis seq.

        ``provider_aliases``: the providers on ``falkor_provider``'s server, through any of which
        another graph may already hold ``falkor_graph_name`` (:meth:`_claim_projection_key`).

        Pass ``session`` to compose with a following ingest in one transaction (the
        atomic bootstrap), so a seed failure also rolls back the graph creation."""
        async with self._session_scope(session) as s:
            if falkor_graph_name:
                await self._claim_projection_key(s, falkor_graph_name, falkor_provider,
                                                 provider_aliases=provider_aliases,
                                                 data_source_id=data_source_id)
            graph = GraphORM(
                data_source_id=data_source_id,
                workspace_id=workspace_id,
                tenant_id=tenant_id,
                kind=kind,
                base_ontology_id=base_ontology_id,
                ontology_spec=dict(ontology_spec) if ontology_spec else None,
                created_by=actor,
                main_head_commit_seq=1,
                **({"ontology_enforcement": ontology_enforcement} if ontology_enforcement else {}),
            )
            s.add(graph)
            await s.flush()

            main = BranchORM(
                graph_id=graph.id, kind="main", name="main", visibility="public", created_by=actor
            )
            s.add(main)
            await s.flush()

            genesis = CommitORM(
                graph_id=graph.id,
                branch_id=main.id,
                commit_seq=1,
                kind="genesis",
                message="genesis",
                actor=actor, **commit_provenance(actor),
                merkle_root=MerkleTree.build({}).root,
                stats={"nodes": 0, "edges": 0},
            )
            s.add(genesis)
            await s.flush()                      # materialise genesis.id before linking
            main.head_commit_id = genesis.id
            # A key we did not mint holds data the log does not: a genesis-only graph must never
            # full-seed into it, so it starts parked and its first projection is the first
            # commit's window.
            parked = bool(falkor_graph_name) and not owns_falkor_graph
            from .residency_policy import default_class
            s.add(
                ProjectionStateORM(
                    graph_id=graph.id, projected_commit_seq=1 if parked else 0, target_commit_seq=1,
                    # The class in force for it, which every graph's row keeps, residency on or off.
                    residency=await default_class(workspace_id, data_source_id),
                    falkor_graph_name=falkor_graph_name,   # the data source's real graph
                    falkor_provider=falkor_provider,       # FalkorDB instance (per-provider eviction)
                    # THE GUARDRAIL, recorded at birth from a fact we actually know: we own the
                    # FalkorDB graph IFF WE GENERATED ITS NAME. A bootstrap pins us to the
                    # customer's real graph (`nexus_lineage`) — that is theirs, it predates us, it
                    # may be shared, and a purge must never touch it. Default FALSE: a graph we
                    # cannot PROVE we created is a graph we will not delete.
                    owns_falkor_graph=bool(owns_falkor_graph),
                )
            )
            return {"graph_id": graph.id, "main_branch_id": main.id, "genesis_commit_id": genesis.id}

    async def enable_versioning(
        self, *, data_source_id: str, workspace_id: str, actor: str,
        provider=None, falkor_graph_name: Optional[str] = None,
        kind: str = "manual", batch: int = 2000, ontology_rules=None,
    ) -> Dict[str, object]:
        """Turn on versioning for a data source that may ALREADY hold data in its provider
        (e.g. a FalkorDB-only graph). The supported, explicit enablement entry point.

        * **Idempotent** on the data source: if a versioned graph already exists, returns
          it untouched (``already_enabled=True``) — never re-imports.
        * **Complete + atomic**: snapshots the provider's FULL current state (paged
          OUTSIDE the transaction, since paging is slow) and writes create-graph +
          ``import`` commit in ONE transaction, so a provider-read failure leaves NO
          half-enabled graph hijacking reads. Pass ``provider`` to import its rows; omit
          it to enable an empty graph.
        * After this, the projector makes FalkorDB a derived view of committed ``main``
          (``falkor_graph_name`` pins it to the data source's real graph), so every
          editable entity has a Postgres version row and edits can't spawn phantoms."""
        existing = await self.get_graph_by_data_source(data_source_id)
        if existing is not None:
            return {"graph_id": existing["graph_id"], "already_enabled": True,
                    "imported": 0, "rows": 0}
        rows = None
        if provider is not None:
            from backend.app.providers.versioned_bootstrap import (
                canonicalize_rows, collect_provider_rows)
            rows = await collect_provider_rows(provider, batch=batch)   # slow paging — OUTSIDE the txn
            # Seed-time canonicalization (Task E): make OUR versioned copy internally
            # case-consistent when the source has an assigned ontology. Source untouched.
            canon = canonicalize_rows(rows, ontology_rules)
            if canon:
                logger.info("enable_versioning %s: canonicalized %d row type spellings",
                            data_source_id, canon)
        try:
            async with self._session() as s:
                gid = (await self.create_graph(
                    data_source_id=data_source_id, workspace_id=workspace_id, kind=kind,
                    actor=actor, falkor_graph_name=falkor_graph_name, session=s))["graph_id"]
                imported = 0
                if rows:
                    report = await self.bulk_ingest(
                        graph_id=gid, rows=rows, actor=actor,
                        idempotency_key=f"bootstrap:{gid}",
                        message="enable versioning import", session=s)
                    st = report.get("stats") or {}
                    imported = int(report.get("applied")
                                   or (st.get("nodes", 0) + st.get("edges", 0)))
            return {"graph_id": gid, "already_enabled": False,
                    "imported": imported, "rows": len(rows or [])}
        except IntegrityError:
            # Lost a concurrent enable race (uq_graphs_data_source) — return the winner.
            again = await self.get_graph_by_data_source(data_source_id)
            if again is None:
                raise
            return {"graph_id": again["graph_id"], "already_enabled": True,
                    "imported": 0, "rows": 0}

    async def _assert_not_bootstrapping(self, s, graph_id: str) -> None:
        """A graph whose "enable version control" job hasn't COMPLETED is not a graph yet:
        its head is parked at genesis, its seq-2 ``import`` commit is half-written, and its
        projection watermark is parked so nothing reseeds the source.

        Writing to it in that state is not merely racy — it is destructive. A commit would
        advance ``main_head_commit_seq`` PAST the partial import commit, un-parking the
        watermark; the projector would then see work to do, and (the graph being pinned to
        the data source's real FalkorDB graph) DROP that graph and reseed it from a main
        that holds a fraction of the entities. One stray canvas edit would destroy the
        user's source data.

        So the gate covers **failed** jobs too, not just in-flight ones: a failed enablement
        must be resumed or abandoned, never edited around. One indexed lookup
        (``ix_jobs_graph_status``)."""
        unfinished = await s.scalar(select(JobORM.status).where(
            *bootstrap_unfinished(graph_id)).limit(1))
        if unfinished == "failed":
            raise ConcurrencyError(
                "enabling version control for this data source didn't finish — resume it "
                "or cancel it before making changes")
        if unfinished:
            raise ConcurrencyError(
                "version control is still being enabled for this data source — "
                "try again once it finishes")

    async def _assert_writable(self, s, graph_id: str) -> None:
        """Refuse a content write to a graph that is not live (:class:`GraphNotWritable`):
        editing is paused (``frozen``), it is in the trash (``trashed``), or a purge of it exists
        (``purging``, the rule restore uses). An unknown graph passes, for the caller's own 404.

        The row is read FOR KEY SHARE and held to the end of the write (doc 15 §8, position 6:
        after ``_lock_graph``, before a draft's row). It waits only for a row lock taken FOR
        UPDATE — :meth:`set_frozen`, a restore, a purge being queued, a trash — so a freeze waits
        for the writes in flight, and a write after it sees it: a draft writer has taken the
        lifecycle key shared first (:meth:`_lock_lifecycle`), so it cannot overtake one. A wait
        that runs out is :class:`LockBusy`, which ``_retry_seq`` retries."""
        row = (await self._bounded_lock(s, select(GraphORM.lifecycle_state, GraphORM.deleted_at)
               .where(GraphORM.id == graph_id).with_for_update(read=True, key_share=True),
               f"graph {graph_id}")).first()
        if row is None:
            return
        if row.deleted_at is not None:
            purging = await s.scalar(select(JobORM.id).where(
                JobORM.job_type == PURGE_JOB_TYPE, JobORM.graph_id == graph_id).limit(1))
            raise GraphNotWritable("purging" if purging else "trashed")
        if row.lifecycle_state != "live":
            raise GraphNotWritable(row.lifecycle_state)

    async def _claim_projection_key(self, s, name: str, provider: Optional[str], *,
                                    provider_aliases: Sequence[str] = (),
                                    exclude_graph_id: Optional[str] = None,
                                    data_source_id: Optional[str] = None) -> None:
        """Take FalkorDB graph ``name`` on ``provider`` as one versioned graph's projection target.

        Two versioned graphs projecting into one key would each reconcile the other's entities
        away. A key is one physical graph however it is reached: ``provider_aliases`` are the
        providers on ``provider``'s server (``managed_sources.same_server_providers``, asked of
        the management database by the caller), and a holder through any of them holds this
        key. A tombstoned holder that does not own the key lets go of it (its pin is cleared, as
        the ``20261017_1500_gv_ps_keys`` migration does); any other holder refuses the claim
        (:class:`ConcurrencyError`). Claims of one name take its advisory lock, held to the end of
        ``s``'s transaction, so two racing past this check serialize: ``uq_ps_key`` compares
        provider ids, and is left unbuilt while pins conflict.

        A holder that is ``data_source_id``'s own graph is not a rival: the caller lost a
        concurrent create for that data source, and ``uq_graphs_data_source`` refuses it."""
        default = config.DEFAULT_FALKOR_PROVIDER
        await s.execute(select(func.pg_advisory_xact_lock(func.hashtext(f"gvkey:{name}"))))
        key = [func.coalesce(ProjectionStateORM.falkor_provider, default).in_(
                   [provider or default, *provider_aliases]),
               ProjectionStateORM.falkor_graph_name == name]
        if exclude_graph_id is not None:
            key.append(ProjectionStateORM.graph_id != exclude_graph_id)
        # Returning the graphs it clears names them to every process's route cache, which would
        # otherwise read every graph's route again (route_cache).
        await s.execute(update(ProjectionStateORM).where(
            *key, ProjectionStateORM.owns_falkor_graph.is_(False),
            ProjectionStateORM.graph_id.in_(
                select(GraphORM.id).where(GraphORM.deleted_at.isnot(None))),
        ).values(falkor_graph_name=None).returning(ProjectionStateORM.graph_id)
            .execution_options(synchronize_session=False))
        if data_source_id is not None:
            key.append(ProjectionStateORM.graph_id.not_in(
                select(GraphORM.id).where(GraphORM.data_source_id == data_source_id)))
        if await s.scalar(select(ProjectionStateORM.graph_id).where(*key).limit(1)):
            raise ConcurrencyError(
                "another versioned data source already projects into this FalkorDB graph")

    async def open_draft(
        self,
        *,
        graph_id: str,
        owner: str,
        name: Optional[str] = None,
        originating_view_id: Optional[str] = None,
        shared: bool = False,
        visibility: str = "private",
    ) -> str:
        """Open a per-user draft based on the graph's current ``main`` head.

        ``visibility``: ``public`` (everyone who reads the data source reads it, and everyone who
        changes it writes it) or ``private`` (its owner's, its members' and its review's). Every
        app caller passes its data source's policy (``drafts_policy``); private when none does,
        which fails closed. ``shared=True`` opens a collaborative draft: other users added via
        :meth:`add_branch_member` can edit it, and checkpoints field-merge
        concurrent edits (raising on same-field clashes) instead of clobbering."""
        async with self._session() as s:
            return await self._add_draft(s, graph_id=graph_id, owner=owner, name=name,
                                         originating_view_id=originating_view_id, shared=shared,
                                         visibility=visibility)

    async def _add_draft(self, s, *, graph_id: str, owner: str, name: Optional[str] = None,
                         originating_view_id: Optional[str] = None, shared: bool = False,
                         visibility: str = "private") -> str:
        """:meth:`open_draft` in the caller's transaction ``s``; returns the new draft's id."""
        if visibility not in ("public", "private"):
            raise ValueError(f"unknown draft level {visibility!r}")
        graph = await s.get(GraphORM, graph_id)
        if graph is None:
            raise ValueError(f"unknown graph {graph_id}")
        await self._assert_not_bootstrapping(s, graph_id)
        await self._lock_lifecycle(s, graph_id, shared=True)
        await self._assert_writable(s, graph_id)
        draft = BranchORM(
            graph_id=graph_id,
            kind="draft",
            name=name,
            owner=owner,
            is_shared=shared,
            visibility=visibility,
            base_commit_seq=graph.main_head_commit_seq,
            base_ontology_version_id=graph.base_ontology_version_id,
            originating_view_id=originating_view_id,
            created_by=owner,
        )
        s.add(draft)
        await s.flush()
        return draft.id

    # ------------------------------------------------------------------ #
    # Shared-draft membership (plan §8)                                   #
    # ------------------------------------------------------------------ #
    async def add_branch_member(
        self, *, graph_id: str, branch_id: str, subject_type: str, subject_id: str,
        role: str, actor: str, actor_groups: Sequence[str] = (),
        check_eligible: Optional[Callable[[], Awaitable[None]]] = None,
        **checkpoint_kwargs,
    ) -> dict:
        """Grant a user/group a role on a draft (maintainer/owner only). Adding a
        member marks the draft shared; re-adding an existing subject updates role.
        ``check_eligible`` (raising :class:`IneligibleMember`) runs only once the actor
        is authorized, under the draft's lock. A role lowered so that someone no longer writes
        the draft has what they staged committed first (:meth:`_settled_change`)."""
        if role not in ROLE_RANK:
            raise ValueError(f"unknown role {role!r}")
        if subject_type not in ("user", "group"):
            raise ValueError(f"unknown subject_type {subject_type!r}")
        async with self._settled_change(graph_id, branch_id, actor, actor_groups, checkpoint_kwargs,
                                        role=(subject_type, subject_id, role),
                                        message=f"Saved before {subject_id}'s role changed") as (s, branch):
            if subject_type == "user" and subject_id == branch.owner:
                raise IneligibleMember(subject_id, "owner")
            if check_eligible:
                await check_eligible()
            if not branch.is_shared:                     # before the select: drop rows left behind
                await s.execute(delete(BranchMemberORM).where(BranchMemberORM.branch_id == branch.id))
                branch.is_shared = True
            row = (await s.execute(select(BranchMemberORM).where(
                BranchMemberORM.branch_id == branch_id,
                BranchMemberORM.subject_type == subject_type,
                BranchMemberORM.subject_id == subject_id,
            ))).scalar_one_or_none()
            if row is None:
                s.add(BranchMemberORM(branch_id=branch_id, subject_type=subject_type,
                                      subject_id=subject_id, role=role))
            else:
                row.role = role
            return {"subjectType": subject_type, "subjectId": subject_id, "role": role}

    async def remove_branch_member(
        self, *, graph_id: str, branch_id: str, subject_type: str, subject_id: str,
        actor: str, actor_groups: Sequence[str] = (), **checkpoint_kwargs,
    ) -> None:
        """Remove a member (maintainer/owner only). Whoever no longer writes the draft without
        that row has what they staged committed first (:meth:`_settled_change`)."""
        async with self._settled_change(graph_id, branch_id, actor, actor_groups, checkpoint_kwargs,
                                        without=(subject_type, subject_id),
                                        message=f"Saved before {subject_id} was removed") as (s, branch):
            await s.execute(delete(BranchMemberORM).where(
                BranchMemberORM.branch_id == branch_id,
                BranchMemberORM.subject_type == subject_type,
                BranchMemberORM.subject_id == subject_id,
            ))
            if not await s.scalar(select(BranchMemberORM.branch_id).where(
                    BranchMemberORM.branch_id == branch_id).limit(1)):
                branch.is_shared = False                 # shared means "has members"

    async def list_branch_members(self, *, graph_id: str, branch_id: str) -> List[dict]:
        """A private draft has none: rows left on it grant nothing."""
        async with self._session() as s:
            branch = await self._get_branch(s, graph_id, branch_id)
            if not branch.is_shared:
                return []
            rows = (await s.execute(select(BranchMemberORM).where(
                BranchMemberORM.branch_id == branch_id
            ).order_by(BranchMemberORM.created_at))).scalars().all()
            return [{"subjectType": r.subject_type, "subjectId": r.subject_id, "role": r.role}
                    for r in rows]

    async def set_visibility(self, *, graph_id: str, branch_id: str, visibility: str, actor: str,
                             actor_groups: Sequence[str] = (), **checkpoint_kwargs) -> dict:
        """Make a draft public or private (its owner or a maintainer). Made private, the writers it
        loses — not its owner or its editor and maintainer members — have what they staged
        committed first, each under their own name in the order they staged it; edits that clash
        with the draft leave it as it was (:class:`StagedChangesUnsaved`). Its members stay."""
        if visibility not in ("public", "private"):
            raise ValueError(f"unknown draft level {visibility!r}")
        async with self._session() as s:                 # refused before anyone's edits are saved
            branch = await self._get_branch(s, graph_id, branch_id)
            if branch.kind == "main":
                raise MainWriteForbidden()
            self._require_open(branch)
        async with self._settled_change(graph_id, branch_id, actor, actor_groups, checkpoint_kwargs,
                                        visibility=visibility,
                                        message="Saved before the draft was made private") as (s, branch):
            self._require_open(branch)
            if branch.visibility != visibility:
                branch.visibility = visibility
                branch.updated_at = _now()
            return self._branch_meta(branch)

    async def visibility_impact(self, *, graph_id: str, branch_id: str, visibility: str, actor: str,
                                actor_groups: Sequence[str] = ()) -> dict:
        """What making the draft ``visibility`` would do, for its owner or a maintainer to see
        first: who it takes write access from has edits staged, and how many — committed under
        their names before it changes."""
        async with self._session() as s:
            branch = await self._get_branch(s, graph_id, branch_id)
            await self._require_manage(s, branch, actor, actor_groups)
            saved = [{"actor": who, "changes": n} for who, n in await self._stagers(s, graph_id, branch_id)
                     if await self._still_writes(s, branch, who)
                     and not await self._still_writes(s, branch, who, visibility=visibility)]
            return {"visibility": visibility, "saved": saved}

    async def transfer_branch(
        self, *, graph_id: str, branch_id: str, to: str, actor: str, actor_groups: Sequence[str] = (),
        keep_previous: bool = True,
        owner_left: Optional[Callable[[str], Awaitable[bool]]] = None,
        check_eligible: Optional[Callable[[], Awaitable[None]]] = None,
        **checkpoint_kwargs,
    ) -> dict:
        """Hand a draft to ``to``. Its owner does, at any time; so does whoever is given
        ``owner_left`` (the route gives it to a workspace admin), once it says the owner left. The
        previous owner stays on as a maintainer (``keep_previous``); else, if that takes their write
        access, what they staged is committed first, under their name (:meth:`_settled_change`).
        ``check_eligible`` (raising :class:`IneligibleOwner`) runs once the actor is authorized,
        under the draft's lock. Returns the draft's metadata and its ``previous_owner``: an admin
        who takes over a draft they may not read sees no more of it."""
        async with self._session() as s:                 # refused before anyone's edits are saved
            branch = await self._get_branch(s, graph_id, branch_id)
            if branch.kind == "main":
                raise MainWriteForbidden()
            self._require_open(branch)

        async def may_hand_on(s, branch):
            if actor == branch.owner or (owner_left is not None and await owner_left(branch.owner)):
                return
            await self._unknown_unless_readable(s, branch, actor, actor_groups)
            raise NotDraftOwner(branch.id, branch.owner)

        async with self._settled_change(graph_id, branch_id, actor, actor_groups, checkpoint_kwargs,
                                        owner=None if keep_previous else to, authorize=may_hand_on,
                                        message="Saved before the draft changed hands") as (s, branch):
            self._require_open(branch)
            previous = branch.owner
            if to == previous:
                return {**self._branch_meta(branch), "previous_owner": previous}
            if check_eligible:
                await check_eligible()
            if not branch.is_shared:                     # before the selects: drop rows left behind
                await s.execute(delete(BranchMemberORM).where(BranchMemberORM.branch_id == branch.id))
            await s.execute(delete(BranchMemberORM).where(   # an owner needs no row
                BranchMemberORM.branch_id == branch.id, BranchMemberORM.subject_type == "user",
                BranchMemberORM.subject_id == to))
            if keep_previous:
                row = (await s.execute(select(BranchMemberORM).where(
                    BranchMemberORM.branch_id == branch.id, BranchMemberORM.subject_type == "user",
                    BranchMemberORM.subject_id == previous))).scalar_one_or_none()
                if row is None:
                    s.add(BranchMemberORM(branch_id=branch.id, subject_type="user", subject_id=previous,
                                          role="maintainer"))
                else:
                    row.role = "maintainer"
            await s.flush()
            branch.is_shared = bool(await s.scalar(select(BranchMemberORM.branch_id).where(
                BranchMemberORM.branch_id == branch.id).limit(1)))     # shared means "has members"
            branch.owner = to
            branch.updated_at = _now()
            return {**self._branch_meta(branch), "previous_owner": previous}

    async def draft_owners(self, *, workspace_id: str) -> List[str]:
        """Who owns an open draft of the workspace's versioned graphs."""
        async with self._session() as s:
            return list((await s.execute(
                select(BranchORM.owner).distinct()
                .join(GraphORM, GraphORM.id == BranchORM.graph_id)
                .where(GraphORM.workspace_id == workspace_id, GraphORM.deleted_at.is_(None),
                       BranchORM.kind == "draft", BranchORM.status.in_(("open", "publishing")),
                       BranchORM.owner.isnot(None))
            )).scalars().all())

    async def drafts_owned_by(self, *, workspace_id: str, owners: Sequence[str],
                              limit: int = 500) -> List[dict]:
        """The open drafts of the workspace's versioned graphs that ``owners`` own, the latest
        changed first: what a workspace admin sees of a draft they may not read — where it is, its
        name, owner, level and status — never what it holds."""
        if not owners:
            return []
        async with self._session() as s:
            rows = (await s.execute(
                select(BranchORM, GraphORM.data_source_id)
                .join(GraphORM, GraphORM.id == BranchORM.graph_id)
                .where(GraphORM.workspace_id == workspace_id, GraphORM.deleted_at.is_(None),
                       BranchORM.kind == "draft", BranchORM.status.in_(("open", "publishing")),
                       BranchORM.owner.in_(list(owners)))
                .order_by(BranchORM.updated_at.desc(), BranchORM.id)
                .limit(limit)
            )).all()
            return [{"graph_id": b.graph_id, "branch_id": b.id, "data_source_id": ds, "name": b.name,
                     "owner": b.owner, "visibility": b.visibility, "status": b.status,
                     "updated_at": b.updated_at} for b, ds in rows]

    @contextlib.asynccontextmanager
    async def _settled_change(self, graph_id: str, branch_id: str, actor: str, actor_groups,
                              checkpoint_kwargs: dict, *, message: str,
                              visibility: Optional[str] = None,
                              without: Optional[Tuple[str, str]] = None,
                              role: Optional[Tuple[str, str, str]] = None,
                              owner: Optional[str] = None,
                              authorize: Optional[Callable[[Any, BranchORM], Awaitable[None]]] = None):
        """A change to who writes a draft (its level, ``visibility``; a member row removed,
        ``without``; a member's ``role`` changed; or its ``owner``), made once nobody it takes
        write access from has anything staged. Under the draft's lock, with the actor authorized
        (``authorize(session, branch)``; else as its owner or a maintainer): those writers'
        staged edits are committed first, each under their own name in the order they staged
        (outside the lock, which a checkpoint takes), and the check repeats. Yields ``(session,
        branch)`` with the lock held and nobody left to settle. Edits that clash with the draft
        are :class:`StagedChangesUnsaved`; people staging through three rounds, :class:`LockBusy`."""
        for _round in range(3):
            async with self._session() as s:
                branch = await self._lock_branch(s, graph_id, branch_id)
                if authorize is None:
                    await self._require_manage(s, branch, actor, actor_groups)
                else:
                    await authorize(s, branch)
                losing = [who for who, _n in await self._stagers(s, graph_id, branch_id)
                          if await self._still_writes(s, branch, who)
                          and not await self._still_writes(s, branch, who, visibility=visibility,
                                                           without=without, role=role, owner=owner)]
                if not losing:
                    yield s, branch
                    return
            unsaved = await self._save_staged(graph_id=graph_id, branch_id=branch_id, actors=losing,
                                              message=message, **checkpoint_kwargs)
            if unsaved:
                raise StagedChangesUnsaved(unsaved)
        raise LockBusy("people kept saving edits to this draft; try again")

    async def _still_writes(self, s, branch: BranchORM, who: str, *, visibility: Optional[str] = None,
                            without: Optional[Tuple[str, str]] = None,
                            role: Optional[Tuple[str, str, str]] = None,
                            owner: Optional[str] = None) -> bool:
        """Whether ``who`` writes the draft at level ``visibility`` (its own when None), without the
        member row ``without`` (subject type, id), with ``role`` (subject type, id, role) on an
        existing row, or owned by ``owner`` (its own when None): its owner always; on a public
        draft anyone who changes its data source; else an editor or maintainer member, directly or
        through a team."""
        if who == (owner or branch.owner):
            return True
        if (visibility or branch.visibility) == "public":
            return True
        if not branch.is_shared:
            return False
        writers = set()
        for r in (await s.execute(select(BranchMemberORM).where(
                BranchMemberORM.branch_id == branch.id))).scalars().all():
            key = (r.subject_type, r.subject_id)
            if key == without:
                continue
            if ROLE_RANK[role[2] if role and key == role[:2] else r.role] >= ROLE_RANK["editor"]:
                writers.add(key)
        if ("user", who) in writers:
            return True
        teams = {sid for kind, sid in writers if kind == "group"}
        return bool(teams and teams & set(await _load_actor_groups(who)))

    @staticmethod
    async def _stagers(s, graph_id: str, branch_id: str) -> List[Tuple[str, int]]:
        """Who has edits staged on the draft, and how many, in the order they first staged."""
        rows = (await s.execute(
            select(WorkingChangeORM.actor, func.count(), func.min(WorkingChangeORM.seq))
            .where(WorkingChangeORM.graph_id == graph_id, WorkingChangeORM.branch_id == branch_id,
                   WorkingChangeORM.committed_into_commit_id.is_(None))
            .group_by(WorkingChangeORM.actor)
            .order_by(func.min(WorkingChangeORM.seq))
        )).all()
        return [(who, int(n)) for who, n, _first in rows]

    async def _save_staged(self, *, graph_id: str, branch_id: str, actors: Sequence[str], message: str,
                           **checkpoint_kwargs) -> List[str]:
        """Commit each of ``actors``' staged edits under their own name, in turn. Returns the ones
        whose edits clash with the draft (or break its ontology), left staged."""
        unsaved = []
        for who in actors:
            try:
                await self.checkpoint(graph_id=graph_id, branch_id=branch_id, actor=who, message=message,
                                      only_actor=who, **checkpoint_kwargs)
            except (MergeConflict, OntologyViolation):
                unsaved.append(who)
        return unsaved

    async def my_branch_role(self, *, graph_id: str, branch_id: str, actor: str) -> Optional[str]:
        """*actor*'s role on the draft: ``'owner'``, a member role, or ``None``."""
        async with self._session() as s:
            branch = await self._get_branch(s, graph_id, branch_id)
            if branch.owner == actor:
                return "owner"
            return await self._branch_role(s, branch, actor)

    # ------------------------------------------------------------------ #
    # Staging + checkpoint                                                #
    # ------------------------------------------------------------------ #
    async def stage_changes(
        self,
        *,
        graph_id: str,
        branch_id: str,
        ops: Sequence[Mapping],
        actor: str,
        actor_groups: Sequence[str] = (),
        ontology_rules: Optional[OntologyRules] = None,
    ) -> Dict[str, str]:
        """Bulk-append working changes to a draft (plan decision #10).

        Each op: ``{ref?, op, entity_kind, entity_id?, payload, change_reason?}``.
        A ``create`` without an ``entity_id`` is named here: a node by its payload's urn, else a
        new ``urn:uuid:`` that becomes its urn too (one identity); an edge by a new ``urn:uuid:``.
        Returns
        ``{ref_or_entity_id: entity_id}`` so the client can reconcile.

        With injected ``ontology_rules`` (strict graphs only) staged CREATES are
        rich-validated eagerly for fast feedback. Edge endpoints that exist only
        as earlier *uncommitted* working changes can't be typed here, so those
        edges are skipped — **checkpoint is the authoritative rich gate**.
        """
        assigned: Dict[str, str] = {}
        async with self._session() as s:
            await self._lock_lifecycle(s, graph_id, shared=True)
            await self._assert_writable(s, graph_id)
            branch = await self._lock_branch(s, graph_id, branch_id)   # serializes the seq allocation
            if branch.kind == "main":
                raise MainWriteForbidden()
            self._require_open(branch)
            await self._require_edit(s, branch, actor, actor_groups)
            graph = await s.get(GraphORM, graph_id)
            ontology = Ontology.from_spec(graph.ontology_spec) if graph else None
            entities: List[tuple] = []
            rich_entities: List[tuple] = []   # (entity_id, kind, payload, op) for the rich gate
            start = (
                await s.execute(
                    select(func.coalesce(func.max(WorkingChangeORM.seq), 0)).where(
                        WorkingChangeORM.graph_id == graph_id,
                        WorkingChangeORM.branch_id == branch_id,
                    )
                )
            ).scalar_one()
            seq = int(start)
            for op in ops:
                if op.get("op") not in ("create", "update", "delete"):
                    # Staged changes are folded op by op at checkpoint; anything else (a `move` is
                    # resolved against stored state only by apply_ops) would be misread there.
                    raise ValueError(f"unsupported staged op {op.get('op')!r}: create | update | delete")
                seq += 1
                payload = op.get("payload")
                # A new node that brings no id is named by its urn: the one it brings, else a new
                # urn:uuid for both.
                new_node = (op["op"] == "create" and op["entity_kind"] == "node"
                            and not op.get("entity_id"))
                entity_id = (op.get("entity_id") or ((payload or {}).get("urn") if new_node else None)
                             or new_entity_id())
                ref = op.get("ref", entity_id)
                assigned[ref] = entity_id
                if op["op"] == "create":
                    payload = strip_deletes(payload)     # a new entity has nothing to remove
                    if new_node and isinstance(payload, dict) and not payload.get("urn"):
                        payload = {**payload, "urn": entity_id}
                if op["entity_kind"] == "node":
                    payload = _sanitize_node_properties(payload)
                if op["op"] != "delete":
                    entities.append((entity_id, op["entity_kind"], payload))
                rich_entities.append((entity_id, op["entity_kind"], payload, op["op"]))
                base_hash = None
                if op["op"] != "create":
                    base_hash = await self._effective_head_hash(
                        s, graph_id, branch_id, entity_id
                    )
                s.add(
                    WorkingChangeORM(
                        graph_id=graph_id,
                        branch_id=branch_id,
                        seq=seq,
                        op=op["op"],
                        entity_kind=op["entity_kind"],
                        entity_id=entity_id,
                        payload=payload,
                        base_content_hash=base_hash,
                        actor=actor,
                        change_reason=op.get("change_reason"),
                    )
                )
            violations = validate_entities(entities, ontology)
            if violations and graph is not None and graph.ontology_enforcement == "strict":
                raise OntologyViolation(violations)      # rolls back — nothing staged
            if ontology_rules is not None and graph is not None \
                    and graph.ontology_enforcement == "strict":
                # Endpoint types: batch node payloads first, then committed heads.
                endpoint_types: Dict[str, str] = {
                    eid: p["entityType"] for eid, k, p, o in rich_entities
                    if k == "node" and o != "delete" and p and p.get("entityType")
                }
                unknown = {ep for _e, k, p, o in rich_entities
                           if k == "edge" and o == "create" and p
                           for ep in _edge_src_tgt(p) if ep and ep not in endpoint_types}
                if unknown:
                    cur = await self._current_values(s, graph_id, branch_id, list(unknown))
                    for ep, v in cur.items():
                        if v and v.get("entityType"):
                            endpoint_types[ep] = v["entityType"]
                rich_viol = validate_entities_rich(rich_entities, endpoint_types, ontology_rules)
                if rich_viol:
                    raise OntologyViolation(rich_viol)   # rolls back — nothing staged
            return assigned

    async def checkpoint(
        self,
        *,
        graph_id: str,
        branch_id: str,
        actor: str,
        message: Optional[str] = None,
        resolutions: Optional[Mapping[str, Optional[dict]]] = None,
        actor_groups: Sequence[str] = (),
        containment_edge_types: Optional[Sequence[str]] = None,
        ontology_rules: Optional[OntologyRules] = None,
        publishing_ok: bool = False,
        node_identity: Optional[ResolvedNodeIdentity] = None,
        only_actor: Optional[str] = None,
    ) -> Optional[str]:
        """Fold uncommitted working changes into a draft commit, retrying on a
        ``commit_seq`` collision so two collaborators checkpointing the SAME shared
        draft concurrently don't crash (one retries against the other's new head).

        ``node_identity`` (the data source's resolved mapping) keeps each node's own
        name and identity properties in step with what the checkpoint writes —
        ``node_identity.bind_node_write``; ``None`` binds nothing. ``only_actor`` folds that
        person's staged changes alone (a level or member change saving them first)."""
        return await self._retry_seq(
            f"checkpoint {branch_id}",
            lambda: self._checkpoint_once(
                graph_id=graph_id, branch_id=branch_id, actor=actor, message=message,
                resolutions=resolutions, actor_groups=actor_groups,
                containment_edge_types=containment_edge_types,
                ontology_rules=ontology_rules, publishing_ok=publishing_ok,
                node_identity=node_identity, only_actor=only_actor),
        )

    async def _checkpoint_once(
        self,
        *,
        graph_id: str,
        branch_id: str,
        actor: str,
        message: Optional[str] = None,
        resolutions: Optional[Mapping[str, Optional[dict]]] = None,
        actor_groups: Sequence[str] = (),
        containment_edge_types: Optional[Sequence[str]] = None,
        ontology_rules: Optional[OntologyRules] = None,
        publishing_ok: bool = False,
        node_identity: Optional[ResolvedNodeIdentity] = None,
        only_actor: Optional[str] = None,
    ) -> Optional[str]:
        """Fold uncommitted working changes into version rows under a new draft
        commit.  Returns the commit id, or ``None`` if nothing was staged.

        On a **shared** draft, concurrent edits from different collaborators are
        field-merged; a same-field clash raises :class:`MergeConflict` unless a
        ``resolutions`` payload (``{entity_id: payload|None}``) settles it."""
        async with self._session() as s:
            await self._lock_lifecycle(s, graph_id, shared=True)
            await self._assert_writable(s, graph_id)
            branch = await self._lock_branch(s, graph_id, branch_id)
            if branch.kind == "main":
                raise MainWriteForbidden()
            self._require_open(branch, publishing_ok=publishing_ok)
            await self._require_edit(s, branch, actor, actor_groups)

            changes = (
                await s.execute(
                    select(WorkingChangeORM)
                    .where(
                        WorkingChangeORM.graph_id == graph_id,
                        WorkingChangeORM.branch_id == branch_id,
                        WorkingChangeORM.committed_into_commit_id.is_(None),
                        *((WorkingChangeORM.actor == only_actor,) if only_actor is not None else ()),
                    )
                    .order_by(WorkingChangeORM.seq)
                )
            ).scalars().all()
            # Staged by someone who may no longer write the draft (removed, un-shared, out of the
            # group): withdrawn, never folded into this commit, and so never published.
            barred = set()
            for who in {c.actor for c in changes} - {actor}:
                try:
                    await self._require_edit(s, branch, who, ())
                except AccessDenied:
                    barred.add(who)
            for c in changes:
                if c.actor in barred:
                    await s.delete(c)
            changes = [c for c in changes if c.actor not in barred]
            if not changes:
                return None

            kind_by_entity = {c.entity_id: c.entity_kind for c in changes}
            touched = list(kind_by_entity)

            # Base = the draft's current effective state for each touched entity,
            # fork-aware (draft over this graph's main over any fork parent), so a
            # checkpoint on a fork classifies edits to inherited entities as
            # updates (not creates) and keeps hash continuity intact. Read for the touched
            # entities alone: the whole state is every payload of the graph, on every save.
            composed = await self._current_values(s, graph_id, branch_id, touched)
            base_state = {eid: composed.get(eid) for eid in touched}
            if branch.is_shared or branch.visibility == "public":
                # Resolve the value each edit was STAGED against (per base_content_hash, first
                # occurrence per entity) so the fold's OCC ancestor is the editor's view, not the
                # live head — catching a stale single-actor checkpoint, not just within-batch clashes.
                staged_tokens: Dict[str, str] = {}
                for c in changes:
                    if c.base_content_hash and c.entity_id not in staged_tokens:
                        staged_tokens[c.entity_id] = c.base_content_hash
                base_by_entity = await self._payloads_by_content_hash(
                    s, graph_id, staged_tokens, kind_by_entity) if staged_tokens else {}
                head_state, conflicts = _fold_shared(
                    base_state, changes, frozenset(config.SET_FIELDS), resolutions or {},
                    base_by_entity,
                )
                if conflicts:
                    raise MergeConflict(conflicts)       # rolls back — nothing committed
            else:
                ops = [
                    {"entity_id": c.entity_id, "op": c.op, "payload": c.payload}
                    for c in changes
                ]
                head_state = materialize(base_state, ops)

            # Cascade containment deletes (ontology-driven): expand a deleted node to its
            # subtree + all incident edges so a checkpoint can't orphan descendants or dangle
            # edges — parity with apply_ops, via the same shared helper.
            # Nodes this checkpoint leaves deleted (a delete later undone by a re-create is not one).
            del_nodes = {eid for eid, k in kind_by_entity.items()
                         if k == "node" and head_state.get(eid) is None}
            if del_nodes:
                subtree, inc_edges = await self._cascade_deletes(
                    s, graph_id, branch_id, del_nodes, containment_edge_types, overlay=head_state)
                for e in subtree | set(inc_edges):             # touched in this checkpoint: prior known
                    if e in base_state:
                        head_state[e] = None
                        kind_by_entity[e] = "edge" if e in inc_edges else "node"
                extra = [e for e in (subtree | set(inc_edges)) if e not in base_state]
                extra_cur = await self._current_values(s, graph_id, branch_id, extra) if extra else {}
                for e in extra:
                    cur = extra_cur.get(e)
                    if cur is None:
                        continue
                    base_state[e] = cur            # so net_delta sees a delete
                    head_state[e] = None           # tombstone the descendant / incident edge
                    kind_by_entity[e] = "edge" if _is_edge_payload(cur) else "node"
            # Each node's own name / identity properties, kept in step with what the fold wrote
            # (judged against the state the staged edits apply to, after the shared-draft merge,
            # so a mirrored value never shows up as a clash of its own).
            if node_identity is not None:
                head_state.update(bind_node_writes(
                    head_state, base_state, kind_by_entity=kind_by_entity, identity=node_identity,
                    created={c.entity_id for c in changes if c.op == "create"}))
            # Canonicalize entity/edge-type casing to the ontology's declared spelling BEFORE
            # the squash, so the folded version rows (and their projection) carry canonical
            # casing regardless of what the client staged (a case variant never fails).
            if ontology_rules is not None:
                for v in head_state.values():
                    canonicalize_payload_types(v, ontology_rules)
            deltas = net_delta(base_state, head_state)

            # The gate every write path shares, on what this checkpoint WRITES: no untyped
            # creation, hierarchy integrity for new / re-pointed edges, and — strict graphs — the
            # ontology (the authoritative check for staged edits: stage_changes can't type endpoints
            # that exist only as uncommitted working changes; the composed head state can).
            if deltas:
                graph = await s.get(GraphORM, graph_id)
                await self._enforce_written(
                    s, graph_id, branch_id, {d.entity_id: d.payload for d in deltas},
                    base_state, kind_by_entity,
                    containment_edge_types=containment_edge_types or [],
                    ontology_rules=ontology_rules,
                    strict=graph is not None and graph.ontology_enforcement == "strict",
                    known=head_state,
                    edited={c.entity_id for c in changes if c.op == "update"}
                    - {c.entity_id for c in changes if c.op == "create"})

            commit_seq = await self._next_seq(s, graph_id, branch_id)
            commit = CommitORM(
                graph_id=graph_id,
                branch_id=branch_id,
                commit_seq=commit_seq,
                parent_commit_id=branch.head_commit_id,
                kind="checkpoint" if branch.head_commit_id else "edit",
                message=message or "checkpoint",
                actor=actor, **commit_provenance(actor),
                originating_view_id=branch.originating_view_id,   # attribute to the draft's view
            )
            s.add(commit)
            await s.flush()

            await self._write_deltas(
                s, graph_id, branch_id, commit, deltas, kind_by_entity, actor
            )

            commit.merkle_root = None              # a draft carries no fingerprint (_commit_merkle)
            commit.stats = _delta_stats(deltas)

            for c in changes:
                c.committed_into_commit_id = commit.id
            branch.head_commit_id = commit.id
            branch.updated_at = _now()
            return commit.id

    async def _flush_pending_changes(
        self, *, graph_id: str, branch_id: str, actor: str,
        actor_groups: Sequence[str] = (),
        containment_edge_types: Optional[Sequence[str]] = None,
        ontology_rules: Optional[OntologyRules] = None,
        publishing_ok: bool = False,
        node_identity: Optional[ResolvedNodeIdentity] = None,
    ) -> Optional[str]:
        """Fold any staged-but-uncommitted ``working_changes`` on a draft into a
        checkpoint commit. Publish/merge read the draft side from committed heads
        (``_branch_own_payloads`` → ``entity_heads``), so a draft that staged edits
        but never checkpointed would otherwise publish/merge an EMPTY delta and
        silently drop those edits. Returns the new commit id, or ``None`` if there
        was nothing pending."""
        async with self._session() as s:
            pending = await self._pending_count(s, graph_id, branch_id)
        if not pending:
            return None
        return await self.checkpoint(
            graph_id=graph_id, branch_id=branch_id, actor=actor,
            message="auto-checkpoint pending changes before merge",
            actor_groups=actor_groups, containment_edge_types=containment_edge_types,
            ontology_rules=ontology_rules, publishing_ok=publishing_ok,
            node_identity=node_identity,
        )

    @staticmethod
    async def _pending_count(s, graph_id: str, branch_id: str) -> int:
        """How many of the draft's staged ``working_changes`` no checkpoint has folded yet."""
        return (await s.execute(
            select(func.count()).select_from(WorkingChangeORM).where(
                WorkingChangeORM.graph_id == graph_id,
                WorkingChangeORM.branch_id == branch_id,
                WorkingChangeORM.committed_into_commit_id.is_(None),
            )
        )).scalar_one()

    # ------------------------------------------------------------------ #
    # Publish (squash draft → main)                                       #
    # ------------------------------------------------------------------ #
    async def publish(
        self,
        *,
        graph_id: str,
        branch_id: str,
        actor: str,
        message: str,
        resolutions: Optional[Mapping[str, Optional[dict]]] = None,
        actor_groups: Sequence[str] = (),
        containment_edge_types: Optional[Sequence[str]] = None,
        ontology_rules: Optional[OntologyRules] = None,
        queued: bool = False,
        node_identity: Optional[ResolvedNodeIdentity] = None,
        self_merge: bool = True,
    ) -> str:
        """Squash an UP-TO-DATE draft into a single ``main`` commit (plan §8) — the
        ungated path (admin / no review). The reviewed path is :meth:`open_draft_mr`
        + :meth:`merge_mr`, which share the squash body in :meth:`_apply_draft_squash`.
        ``self_merge`` False: its data source's policy says nobody merges their own changes, and
        a direct publish is its publisher's own merge (:class:`ReviewRequired`).

        Require-up-to-date gate: if ``main`` advanced under the draft this raises
        :class:`NotUpToDate` — the later arrival must :meth:`rebase_draft` (pull latest,
        resolving any same-field clashes there) before it can publish, so what lands is
        exactly what the user reviewed. Once up-to-date (base == current head) the squash
        reduces to the draft's own delta; a residual clash still raises
        :class:`MergeConflict`.

        ``queued``: the draft's publish job runs this, and the job set the draft ``publishing``.
        """
        if not self_merge:
            raise ReviewRequired(branch_id)

        async def _once():
            # Who may publish is settled before anything is written: the fold below commits the
            # draft's staged edits under the caller's name, which someone refused the publish must
            # never do. Asked again under the draft's lock below, where it decides.
            async with self._session() as s:
                draft = await self._get_branch(s, graph_id, branch_id)
                if draft.kind != "main":
                    self._require_open(draft, publishing_ok=queued)
                    await self._require_publish(s, draft, actor, actor_groups)
            # Fold any staged-but-uncommitted edits first, so a publish never silently
            # drops working changes that were staged but not checkpointed.
            await self._flush_pending_changes(
                graph_id=graph_id, branch_id=branch_id, actor=actor, actor_groups=actor_groups,
                ontology_rules=ontology_rules, publishing_ok=queued, node_identity=node_identity,
            )
            async with self._session() as s:
                await self._lock_graph(s, graph_id)       # serialize same-graph merges (see _lock_graph)
                graph = await s.get(GraphORM, graph_id)
                if graph is None:
                    raise ValueError("unknown graph/branch")
                await self._assert_writable(s, graph_id)
                # The draft's lock: a save in flight is published with the draft, a later one finds
                # it merged. An edit staged after the fold above is folded by the retry.
                draft = await self._lock_branch(s, graph_id, branch_id)
                self._require_open(draft, publishing_ok=queued)
                await self._require_no_import(s, branch_id)
                if await self._pending_count(s, graph_id, branch_id):
                    raise _StaleHead()
                await self._require_publish(s, draft, actor, actor_groups)
                main_id = await self._main_branch_id(s, graph_id)
                # Require-up-to-date gate (Git "update branch before merging"): a draft that is BEHIND
                # main must explicitly pull latest (rebase_draft) before it can publish, so the user
                # reviews the rebased result rather than having main silently folded in at publish time
                # — unless only automation moved main, on nothing the draft changes (_pull_needed).
                # This is the branch→main half of the concurrency model (the same-branch half is the
                # per-entity head CAS in _apply_ops_once); see docs/versioning/03 §3.13. Read under
                # _lock_graph so the head can't advance between this check and the squash below.
                await self._require_landable(s, graph_id, main_id, draft, graph.main_head_commit_seq)
                if self._narrow_squash(graph, draft, resolutions):
                    return await self._squash_up_to_date(
                        s, graph, draft, main_id, actor, message,
                        containment_edge_types=containment_edge_types, ontology_rules=ontology_rules,
                        merged_via="direct_publish")
                # Up-to-date (base == current head) → base == theirs, so the merge reduces to the draft's
                # own delta; a genuine same-field clash still raises MergeConflict (the only hard stop).
                merged_state, conflicts, theirs = await self._compute_merge_bounded(
                    s, graph_id, graph, draft, main_id, dict(resolutions or {})
                )
                if conflicts:
                    raise MergeConflict(conflicts)
                return await self._apply_draft_squash(
                    s, graph, draft, main_id, merged_state, theirs, actor, message,
                    containment_edge_types=containment_edge_types,
                    ontology_rules=ontology_rules,
                    merged_via="direct_publish",   # this path bypasses any open review on the branch
                )
        return await self._retry_seq(f"publish {branch_id}", _once)

    async def _apply_draft_squash(
        self, s, graph, draft, main_id, merged_state, theirs, actor, message,
        containment_edge_types: Optional[Sequence[str]] = None,
        ontology_rules: Optional[OntologyRules] = None,
        merged_via: str = "review",
    ) -> str:
        """Squash a draft's (already-merged, conflict-free) state onto ``main`` as a
        single ``squash_publish`` commit: cascade incident-edge deletes, assert
        referential integrity, write the net delta, advance the head + merkle, and
        mark the draft merged + projection target. Shared by :meth:`publish` and the
        reviewed :meth:`merge_mr` (so both attribute contributors and re-gate ontology
        identically).

        ``merged_via`` records HOW the branch reached main for any PR this squash resolves:
        ``review`` (merged through the PR) or ``direct_publish`` (an admin published the branch,
        bypassing its open review). Resolving PRs *here* — in the body BOTH entry points share —
        is what makes "no live PR survives a squash of its source branch" an invariant rather than
        a thing each caller must remember."""
        # merged_state/theirs may be SPARSE (bounded merge). Hydrate the live main
        # neighborhood the next two guards reason about so they behave identically to the
        # full-state path: incident edges of tombstoned nodes (to cascade) + endpoints of
        # added edges (so an edge between two unchanged nodes isn't a false dangle).
        await self._hydrate_merge_neighborhood(s, graph.id, main_id, merged_state, theirs)
        # Deleting a node cascades to its incident edges in this same commit;
        # the guard then only rejects edges to an endpoint that never existed
        # (cross-entity conflict the per-entity merge can't see — §16.5 #8).
        self._cascade_incident_edges(merged_state)
        self._assert_referential_integrity(merged_state)

        # Canonicalize type casing to the ontology's declared spelling before the squash, so
        # a draft that accumulated a case variant (Has/HAS/has) publishes canonical rows —
        # the case-sensitive FalkorDB projection then matches the containment predicate.
        if ontology_rules is not None:
            for v in merged_state.values():
                canonicalize_payload_types(v, ontology_rules)

        deltas = net_delta(theirs, merged_state)   # what publish adds to main
        if not deltas:
            return await self._merged_unchanged(s, graph, draft, actor, merged_via)

        squash = await self._squash_commit(s, graph, draft, main_id, actor, message)

        kind_by_entity = await self._kind_map_multi(
            s, [(graph.id, draft.id), (graph.id, main_id)],
            entity_ids=[d.entity_id for d in deltas],
        )
        kind_by_entity = self._resolve_delta_kinds(deltas, kind_by_entity)  # payload wins over stale head
        ontology = Ontology.from_spec(graph.ontology_spec)   # PR re-validation gate (§16.5 #6)
        if ontology is not None and graph.ontology_enforcement == "strict":
            viol = validate_entities(
                [(d.entity_id, kind_by_entity.get(d.entity_id, "node"), d.payload)
                 for d in deltas if d.op != "delete"], ontology)
            if viol:
                raise OntologyViolation(viol)
        unique = await self._unique_violations(
            s, graph.id, main_id, {d.entity_id: d.payload for d in deltas}, ontology_rules)
        if unique:
            raise UniqueViolation(unique)
        fields = await self._field_violations(
            s, graph.id, main_id, {d.entity_id: d.payload for d in deltas}, ontology_rules)
        if fields:
            raise FieldViolation(fields)
        # Re-gated at merge time against CURRENT main, with rules resolved from the CURRENT
        # published ontology by the caller — the same gate as every other write path, on what the
        # publish writes: a draft opened before an ontology tightening cannot merge violating
        # entities onto main, and two drafts that are each clean in isolation cannot compose into
        # a two-parent or cyclic hierarchy. Edge ends are typed from ``merged_state`` (already
        # hydrated with added edges' endpoints by _hydrate_merge_neighborhood).
        await self._enforce_written(
            s, graph.id, main_id, {d.entity_id: d.payload for d in deltas}, theirs,
            kind_by_entity, containment_edge_types=containment_edge_types or [],
            ontology_rules=ontology_rules, strict=graph.ontology_enforcement == "strict",
            known=merged_state)
        await self._write_deltas(s, graph.id, main_id, squash, deltas, kind_by_entity, actor,
                                 editors=await self._editors(s, graph.id, draft.id, deltas))
        return await self._finish_squash(s, graph, draft, main_id, squash, deltas, actor, merged_via)

    async def _merged_unchanged(self, s, graph, draft, actor, merged_via: str, only=None) -> str:
        """A squash that changes nothing on ``main``: the draft is merged all the same, and no commit
        is written. ``""`` says so — a publish or merge that landed no commit of its own
        (:meth:`publish_outcome` answers it ``unchanged``); never the draft's own head, which is
        not on ``main``. ``only``: a review merged in part (:meth:`_landed_in_part`)."""
        if only is not None:
            return await self._landed_in_part(s, graph, draft, None, only, actor)
        draft.status = "merged"
        draft.base_commit_seq = graph.main_head_commit_seq
        # Nothing reaches main, yet the branch is merged all the same (what it holds in views
        # goes live with it), so no review raised from it may be left live either.
        await self._resolve_live_prs(s, draft.id, None, actor, merged_via)
        return ""

    async def _squash_commit(self, s, graph, draft, main_id, actor, message) -> "CommitORM":
        """The ``squash_publish`` commit a squash of ``draft`` writes onto ``main``, at the next seq."""
        contributors = await self._branch_contributors(s, graph.id, draft.id)
        source_commits = await self._branch_commit_ids(s, graph.id, draft.id)
        main = await s.get(BranchORM, main_id)
        squash = CommitORM(
            graph_id=graph.id,
            branch_id=main_id,
            commit_seq=graph.main_head_commit_seq + 1,
            parent_commit_id=main.head_commit_id,
            kind="squash_publish",
            message=message,
            actor=actor, **commit_provenance(actor),
            contributors=contributors,
            source_branch_id=draft.id,
            source_commit_ids=source_commits,
            source_commit_count=len(source_commits),
            originating_view_id=draft.originating_view_id,
        )
        s.add(squash)
        await s.flush()
        return squash

    async def _finish_squash(self, s, graph, draft, main_id, squash, deltas: List[Delta], actor,
                             merged_via: str, only=None) -> str:
        """What every squash does once its rows are written: ``main``'s head and Merkle root
        advance, the draft is merged, and the projection is pointed at the new head. ``deltas``
        need only their ids, ops and hashes."""
        new_seq = squash.commit_seq
        main = await s.get(BranchORM, main_id)
        main.head_commit_id = squash.id
        graph.main_head_commit_seq = new_seq       # advance head before merkle
        main_activity.note(s, graph, squash)
        squash.merkle_root = await self._commit_merkle(s, graph.id, main_id, squash, deltas)
        squash.stats = _delta_stats(deltas)
        if only is not None:
            return await self._landed_in_part(s, graph, draft, squash, only, actor)
        return await self._squash_landed(s, graph, draft, squash, actor, merged_via)

    async def _landed_in_part(self, s, graph, draft, squash, only, actor) -> str:
        """A review merged in part: ``main`` holds what was accepted (``squash``, or nothing to
        write), and the draft stays open with the rest. Its base moves to ``main``'s new head, where
        every accepted change now equals ``main``'s — so it is no longer the draft's change, and a
        later change to it on ``main`` pulls in as any other — recorded as a ``pull`` commit, as a
        pull records ``main``'s changes arriving. Every change left was untouched on ``main``
        between the two bases (the squash wrote only accepted ones), so it stands as it was."""
        main_id = await self._main_branch_id(s, graph.id)
        from_seq, to_seq = draft.base_commit_seq or 0, graph.main_head_commit_seq
        commit = CommitORM(
            graph_id=graph.id, branch_id=draft.id, commit_seq=await self._next_seq(s, graph.id, draft.id),
            parent_commit_id=draft.head_commit_id, kind="pull",
            message=f"{len(only):,} accepted change{'' if len(only) == 1 else 's'} merged into main; "
                    "the rest stay on this draft",
            actor=actor, **commit_provenance(actor), originating_view_id=draft.originating_view_id,
            source_branch_id=main_id, source_commit_ids=[squash.id] if squash is not None else None,
            source_commit_count=1 if squash is not None else 0,
            contributors=[actor] if squash is not None else None,
        )
        s.add(commit)
        await s.flush()
        commit.merkle_root = None              # a draft carries no fingerprint (_commit_merkle)
        commit.stats = {**(dict(squash.stats or {}) if squash is not None else {}),
                        "rebased": _delta_stats([]), "from_seq": from_seq, "to_seq": to_seq,
                        "landed": len(only)}
        draft.head_commit_id = commit.id
        draft.base_commit_seq = to_seq
        draft.updated_at = graph.updated_at = _now()
        if squash is None:
            return ""
        await self._note_property_jobs(s, graph.id, draft.id, squash, only=only)
        ps = await s.get(ProjectionStateORM, graph.id)
        if ps is not None:
            ps.target_commit_seq = squash.commit_seq
        return squash.id

    async def _squash_landed(self, s, graph, draft, squash, actor, merged_via: str) -> str:
        """What every squash does once ``main``'s head is at it: the draft is merged and the
        projection is pointed at the new head."""
        new_seq = squash.commit_seq
        graph.updated_at = _now()
        draft.status = "merged"
        draft.base_commit_seq = new_seq            # rebased onto new main

        # The branch is now merged, so every PR raised from it is settled — its changes ARE on main.
        # Leaving them live (what `publish` used to do) stranded a PR pointing at a dead branch:
        # unmergeable (`_require_open` rejects it) yet still rendered as actionable, with an empty
        # diff. Resolve them all here, in the shared body, so no squash path can skip it.
        await self._resolve_live_prs(s, draft.id, squash.id, actor, merged_via)
        await self._note_property_jobs(s, graph.id, draft.id, squash)

        ps = await s.get(ProjectionStateORM, graph.id)
        if ps is not None:
            ps.target_commit_seq = new_seq
        return squash.id

    async def _note_property_jobs(self, s, graph_id: str, draft_id: str, squash, *, only=None) -> None:
        """The bulk property jobs a squash of ``draft_id`` takes to ``main``, listed in its commit —
        ``stats.propertyJobs = {total, jobs: [...]}``, the first ``AUDIT_LISTED`` of them oldest first
        (``property_job.audit_entry``), which its activity event carries — and each stamped with it
        (``summary.publishedCommitId``), so no later squash lists it again. A job is one that ended
        having written to the draft (``commits``) and no squash has stamped yet; none can be running
        (``_require_no_import``, under the draft's lock, as this is).

        ``only``: a review merged in part (:meth:`_landed_in_part`) — the entities that landed. A job
        none of whose changes landed is not listed; one some of whose did is listed ``partial`` and
        not stamped, so the squash that lands the rest lists it again — but the squash is added to its
        ``summary.landedCommitIds``, so what reads the job (an undo) knows part of it is on ``main``;
        one all of whose did is listed and stamped. What a job changed is what its window commits
        wrote (found by their messages)."""
        from .import_export import property_job
        rows = (await s.execute(select(JobORM).where(
            JobORM.graph_id == graph_id, JobORM.status.in_(("completed", "failed", "cancelled")),
            JobORM.branch_id == draft_id, JobORM.job_type == "property",
        ).order_by(JobORM.created_at, JobORM.id))).scalars().all()
        entries: List[dict] = []
        for row in rows:
            summary = row.summary if isinstance(row.summary, dict) else {}
            if int(summary.get("commits") or 0) <= 0 or summary.get("publishedCommitId"):
                continue
            partial = False
            if only is not None:
                wrote, landed = await self._property_job_entities(s, graph_id, draft_id, row, only)
                if not landed:
                    continue
                partial = landed < wrote
            entries.append(property_job.audit_entry(row, partial=partial))
            if partial:
                row.summary = {**summary, "landedCommitIds": [
                    *(summary.get("landedCommitIds") or []), squash.id]}
            else:
                row.summary = {**summary, "publishedCommitId": squash.id}
        if entries:
            squash.stats = {**dict(squash.stats or {}), "propertyJobs": {
                "total": len(entries), "jobs": entries[:property_job.AUDIT_LISTED]}}

    @staticmethod
    async def _property_job_entities(s, graph_id: str, draft_id: str, job,
                                     landed: Collection[str]) -> Tuple[int, int]:
        """How many entities a bulk property job's window commits wrote on its draft, and how many
        of those are among ``landed`` — counted in SQL, never loaded: the version rows of the draft
        within the job's seqs (its changeset index), of the job's commits."""
        from .import_export import property_job
        fields = job.field_scope if isinstance(job.field_scope, dict) else {}
        summary = job.summary if isinstance(job.summary, dict) else {}
        ends = [summary.get("firstCommitId"), summary.get("lastCommitId")]
        seqs = dict((await s.execute(select(CommitORM.id, CommitORM.commit_seq).where(
            CommitORM.graph_id == graph_id, CommitORM.id.in_([e for e in ends if e])))).all())
        if not all(e in seqs for e in ends) or not isinstance(fields.get("op"), dict):
            return 0, 0
        lo, hi = seqs[ends[0]], seqs[ends[1]]
        commits = select(CommitORM.id).where(
            CommitORM.graph_id == graph_id, CommitORM.branch_id == draft_id,
            CommitORM.commit_seq.between(lo, hi),
            CommitORM.actor == fields.get("actor"),
            CommitORM.message.in_(property_job.window_messages(
                fields["op"], fields.get("message"), int(summary.get("chunks") or 0))))
        wrote = union(*(select(table.entity_id).where(
            table.graph_id == graph_id, table.branch_id == draft_id,
            table.commit_seq.between(lo, hi), table.commit_id.in_(commits))
            for table in (NodeVersionORM, EdgeVersionORM))).subquery()
        row = (await s.execute(
            select(func.count(), func.count().filter(
                wrote.c.entity_id == any_(bindparam("landed", type_=ARRAY(Text))))).select_from(wrote),
            {"landed": sorted(landed)})).one()
        return int(row[0]), int(row[1])

    @staticmethod
    def _narrow_squash(graph, draft, resolutions) -> bool:
        """Whether a squash of ``draft`` may take :meth:`_squash_up_to_date`: it is up to date with
        ``main``, the graph is not a fork, and no conflict is being resolved."""
        return (config.NARROW_SQUASH and not graph.fork_parent_graph_id and not resolutions
                and (draft.base_commit_seq or 0) == graph.main_head_commit_seq)

    async def _squash_up_to_date(
        self, s, graph, draft, main_id, actor, message, *,
        containment_edge_types: Optional[Sequence[str]] = None,
        ontology_rules: Optional[OntologyRules] = None,
        merged_via: str = "review",
        only: Optional[set] = None,
    ) -> str:
        """:meth:`_apply_draft_squash` for the common publish (:meth:`_narrow_squash`), at any size.

        ``main`` has not moved since the draft branched, so the 3-way merge of every entity the
        draft changed is the draft's own value (``three_way_merge(base, ours, base) == ours``):
        nothing has to be merged, and what changed can be told from content hashes — the draft's
        heads against ``main``'s. The full path loads every changed payload (twice: main's and the
        draft's), merges and re-hashes each one in this process under the graph's lock, and at 200k
        changes that was over a gigabyte. Here the plan is built from hashes, the gates judge the
        version rows' identity columns (the only fields they read), and the rows are copied from
        the draft's inside Postgres, keeping their stored hashes. The one exception is a row whose
        type the ontology spells differently: its payload is canonicalized and re-hashed in Python,
        as the full path does. The outcome is the full path's: the same rows, heads, stats, Merkle
        root, cascade and violations, in one transaction under ``_lock_graph``. A draft that changed
        more than ``SQUASH_PAGED_ABOVE`` entities goes a page at a time (:meth:`_squash_paged`).

        ``only``: a review merged in part — just these of the draft's changes land (its accepted
        ones, which take what they need with them); the rest stay on the draft
        (:meth:`_landed_in_part`). Nothing kept may be touched on ``main`` by what lands: a delete
        that would cascade to an edge the draft keeps a change of is refused."""
        gid, head_seq = graph.id, graph.main_head_commit_seq
        changed = (await s.execute(select(func.count()).select_from(EntityHeadORM).where(
            EntityHeadORM.graph_id == gid, EntityHeadORM.branch_id == draft.id))).scalar_one()
        if changed > config.SQUASH_PAGED_ABOVE and only is None:
            return await self._squash_paged(
                s, graph, draft, main_id, actor, message,
                containment_edge_types=containment_edge_types, ontology_rules=ontology_rules,
                merged_via=merged_via)
        heads = await self._head_index(s, gid, draft.id)
        kept: set = set()
        if only is not None:
            kept = set(heads) - only
            heads = {eid: h for eid, h in heads.items() if eid in only}
        # What the plan reads of main (hashes) and the gates judge against (skeletons): one read.
        main, prior_of = await asyncio.to_thread(_plan_and_prior, await self._skeleton_rows_at(
            s, gid, main_id, list(heads), head_seq))
        live = {eid for eid, h in heads.items() if h.live and h.table}
        dead = {eid for eid in heads if eid not in live}          # the merged state's tombstones

        # A deleted node takes the edges on it — the draft's own and main's (the full path's
        # _hydrate_merge_neighborhood + _cascade_incident_edges).
        hydrated = {eid: v for eid, v in (await self._incident_live_edge_skeletons(
            s, gid, main_id, sorted(dead)) if dead else {}).items() if eid not in heads}
        gone = {eid for eid in live
                if heads[eid].src and (heads[eid].src in dead or heads[eid].tgt in dead)}
        cascaded = sorted(eid for eid, v in hydrated.items() if v.get("sourceEntityId")
                          and (v["sourceEntityId"] in dead or v.get("targetEntityId") in dead))
        leaked = [eid for eid in cascaded if eid in kept]
        if leaked:
            raise ReviewIncomplete(leaked[:50], len(leaked))

        # Every edge left standing needs both ends standing (_assert_referential_integrity).
        standing = [(eid, heads[eid].src or None, heads[eid].tgt or None)
                    for eid in sorted(live - gone) if heads[eid].table == "edge"]
        standing += [(eid, v.get("sourceEntityId"), v.get("targetEntityId"))
                     for eid, v in sorted(hydrated.items()) if eid not in cascaded]
        outside = sorted({e for _eid, a, b in standing for e in (a, b) if e and e not in heads})
        ends = await self._skeletons_at(s, gid, main_id, outside, head_seq) if outside else {}

        for eid, a, b in standing:
            if not (a or b):
                continue
            for e in (a, b):
                if not (e and ((e in live and e not in gone) if e in heads
                               else ends.get(e) is not None)):
                    raise ConcurrencyError(f"edge {eid} would dangle (endpoint tombstoned): {a}->{b}")

        def reread(h: _Head) -> bool:
            if h.table == "edge" and not h.type:
                return True                   # its type may be spelled in the payload alone
            if ontology_rules is None or not h.type:
                return False
            canon = (ontology_rules.canonical_entity_type(h.type) if h.table == "node"
                     else ontology_rules.canonical_edge_type(h.type))
            return bool(canon) and canon != h.type

        # Pure CPU over every entity the draft changed (200k at a large publish): off the loop.
        rows, lane = await asyncio.to_thread(_plan_squash, heads, main, gone, reread)
        # The Python lane: the payload, canonicalized and hashed as the full path does.
        deltas: List[Delta] = []
        if lane:
            payload_of = await self._payloads_by_version(
                s, [(heads[eid].table, gid, heads[eid].version_id) for eid in lane])
            for eid in lane:
                p = payload_of.get(heads[eid].version_id)
                if p:
                    canonicalize_payload_types(p, ontology_rules)
                b = main.get(eid)
                if p and b is None:
                    deltas.append(Delta(eid, "create", p, None, content_hash(p)))
                elif not p and b is not None:
                    deltas.append(Delta(eid, "delete", None, b.content_hash, _HASH_NONE))
                elif p and content_hash(p) != b.content_hash:
                    deltas.append(Delta(eid, "update", p, b.content_hash, content_hash(p)))
        if cascaded:
            held, cascaded_prior = _plan_and_prior(await self._skeleton_rows_at(
                s, gid, main_id, cascaded, head_seq))
            prior_of.update(cascaded_prior)
            for eid, b in held.items():
                deltas.append(Delta(eid, "delete", None, b.content_hash, _HASH_NONE))
        deltas += [Delta(r.entity_id, "delete", None, r.prev_content_hash, r.content_hash)
                   for r in rows if r.op == "delete"]
        copies = [r for r in rows if r.op != "delete"]
        if not deltas and not copies:
            return await self._merged_unchanged(s, graph, draft, actor, merged_via, only)

        squash = await self._squash_commit(s, graph, draft, main_id, actor, message)

        # The gates, on what the squash writes, in entity order as the full path judges it.
        kind_by_entity = {r.entity_id: r.kind for r in rows}
        kind_by_entity.update({eid: heads[eid].table for eid in lane})
        kind_by_entity.update({eid: "edge" for eid in cascaded})
        written = await asyncio.to_thread(_written_values, copies, heads, deltas)
        prior = {eid: prior_of[eid] for eid in written if eid in prior_of}
        strict = graph.ontology_enforcement == "strict"
        known: Optional[Dict[str, Optional[dict]]] = None
        if strict and ontology_rules is not None:     # the only gate that types the edges' ends
            # What the written edges' ends are, as the full path's merged state holds them (canonical).
            known = {eid: dict(v) if v else v for eid, v in ends.items()}
            known.update({eid: (_head_skeleton(h) if eid in live and eid not in gone else None)
                          for eid, h in heads.items()})
            for v in known.values():
                canonicalize_payload_types(v, ontology_rules)
        ontology = Ontology.from_spec(graph.ontology_spec)   # PR re-validation gate (§16.5 #6)
        if ontology is not None and strict:
            viol = validate_entities(
                [(eid, kind_by_entity.get(eid, "node"), v) for eid, v in written.items() if v is not None],
                ontology)
            if viol:
                raise OntologyViolation(viol)
        await self._enforce_written(
            s, gid, main_id, written, prior, kind_by_entity,
            containment_edge_types=containment_edge_types or [],
            ontology_rules=ontology_rules, strict=strict, known=known)
        unique = await self._unique_violations(s, gid, main_id, written, ontology_rules,
                                               source=(gid, draft.id))
        if unique:
            raise UniqueViolation(unique)
        fields = await self._field_violations(s, gid, main_id, written, ontology_rules,
                                              source=(gid, draft.id))
        if fields:
            raise FieldViolation(fields)
        del written, prior, prior_of, known, heads, main, live, ends, standing   # per change: not into the writes

        await self._copy_versions(s, gid, main_id, squash, copies, actor)
        await self._write_deltas(s, gid, main_id, squash, deltas, kind_by_entity, actor,
                                 editors=await self._editors(s, gid, draft.id, deltas))
        deltas += [Delta(r.entity_id, r.op, None, r.prev_content_hash, r.content_hash) for r in copies]
        del rows, copies, kind_by_entity
        return await self._finish_squash(s, graph, draft, main_id, squash, deltas, actor, merged_via, only)

    async def _squash_paged(
        self, s, graph, draft, main_id, actor, message, *,
        containment_edge_types: Optional[Sequence[str]] = None,
        ontology_rules: Optional[OntologyRules] = None,
        merged_via: str = "review",
    ) -> str:
        """:meth:`_squash_up_to_date` for a draft that changed more than ``SQUASH_PAGED_ABOVE``
        entities: the same plan, gates and rows, ``SQUASH_PAGE`` of the draft's heads at a time,
        so the worker holds a page of the draft, never all of it. Still one commit, in one
        transaction under ``_lock_graph``: a refusal on any page writes nothing.

        Each page is written once judged, ``main``'s head already at the squash, so a page's gates
        see what the pages before it wrote, as one batch's gates see the whole batch. For that to
        judge what one batch would, nothing a page is judged by waits on a later page: the deletes
        go first (with the edges on a deleted node the draft left alone), then the nodes, then the
        edges re-pointed or changed, then the new edges. An edge's ends are typed from the draft's
        own view of them — ``main`` at its base, which is the head, where it left them alone — and
        whether a node is left outside every parent is asked last, of everything the squash wrote.
        Above ``BOOTSTRAP_MERKLE_INLINE_MAX`` changes the commit's Merkle root is left unset, as an
        enable of that size leaves its own.

        A page whose values break their fields' rules stops the writing, but not the reading: the
        pages after it, the nodes' and the edges', are judged by their fields alone (an edge's ends
        still checked first), so the refusal counts every value to change (``FieldViolation``'s
        total and per-field counts), not only the first page's — and, raised once every page is
        judged, it lands nothing of the pages written before it, which share its transaction.

        Each of the draft's heads is resolved once, and its hash on ``main`` read once: the node
        pass stages the edges it resolves, with their hashes on ``main``, for the edge passes
        (``_STAGE_EDGES_TABLE``)."""
        gid, base = graph.id, graph.main_head_commit_seq
        strict = graph.ontology_enforcement == "strict"
        ontology = Ontology.from_spec(graph.ontology_spec) if strict else None
        cset = containment_edge_types or []
        stats = _delta_stats([])
        merkle: Optional[Dict[str, Optional[str]]] = {}
        squash: Optional[CommitORM] = None
        fields = FieldFindings()                      # what the field rules refuse, every page's

        async def write(copies: List["_SquashRow"], deltas: List[Delta], kinds: Dict[str, str]):
            nonlocal squash, merkle
            if fields or (not copies and not deltas):  # refused: nothing more is written
                return
            if squash is None:
                squash = await self._squash_commit(s, graph, draft, main_id, actor, message)
                (await s.get(BranchORM, main_id)).head_commit_id = squash.id
                graph.main_head_commit_seq = squash.commit_seq   # what later pages read
                main_activity.note(s, graph, squash)
            await self._copy_versions(s, gid, main_id, squash, copies, actor)
            await self._write_deltas(s, gid, main_id, squash, deltas, kinds, actor,
                                     editors=await self._editors(s, gid, draft.id, deltas))
            for op, eid, chash in ([(r.op, r.entity_id, r.content_hash) for r in copies]
                                   + [(d.op, d.entity_id, d.content_hash) for d in deltas]):
                stats[op] += 1
                if merkle is not None:
                    merkle[eid] = None if op == "delete" else chash
            if merkle is not None and len(merkle) > config.BOOTSTRAP_MERKLE_INLINE_MAX:
                merkle = None

        async def lane(heads: Mapping[str, "_Head"], ids: List[str], main: Mapping[str, "_Stored"]):
            """The Python lane (a type the ontology spells otherwise): payload read, canonicalized
            and hashed, as :meth:`_squash_up_to_date` does."""
            deltas: List[Delta] = []
            payload_of = await self._payloads_by_version(
                s, [(heads[eid].table, gid, heads[eid].version_id) for eid in ids])
            for eid in ids:
                p = payload_of.get(heads[eid].version_id)
                if p:
                    canonicalize_payload_types(p, ontology_rules)
                b = main.get(eid)
                if p and b is None:
                    deltas.append(Delta(eid, "create", p, None, content_hash(p)))
                elif not p and b is not None:
                    deltas.append(Delta(eid, "delete", None, b.content_hash, _HASH_NONE))
                elif p and content_hash(p) != b.content_hash:
                    deltas.append(Delta(eid, "update", p, b.content_hash, content_hash(p)))
            return deltas

        def reread(h: _Head) -> bool:
            if h.table == "edge" and not h.type:
                return True
            if ontology_rules is None or not h.type:
                return False
            canon = (ontology_rules.canonical_entity_type(h.type) if h.table == "node"
                     else ontology_rules.canonical_edge_type(h.type))
            return bool(canon) and canon != h.type

        unique_seen: Dict[Tuple[str, str, str], set] = {}    # unique values the pages wrote

        async def judge(heads, copies, deltas, kinds, prior_of: Mapping[str, Optional[dict]]):
            """The gates on what a page writes (:meth:`_squash_up_to_date`'s), against ``main`` as
            the pages before it left it; ``prior_of``: the page's values on ``main`` at the base, as
            :meth:`_skeletons_at` gives them (:func:`_plan_and_prior`)."""
            written = await asyncio.to_thread(_written_values, copies, heads, deltas)
            if not written:
                return
            if not fields:
                prior = {eid: prior_of[eid] for eid in written if eid in prior_of}
                if ontology is not None:
                    viol = validate_entities(
                        [(eid, kinds.get(eid, "node"), v) for eid, v in written.items() if v is not None],
                        ontology)
                    if viol:
                        raise OntologyViolation(viol)
                await self._enforce_written(
                    s, gid, main_id, written, prior, kinds, containment_edge_types=cset,
                    ontology_rules=ontology_rules, strict=strict, also_writing=draft.id,
                    parentless=False)
                unique = await self._unique_violations(s, gid, main_id, written, ontology_rules,
                                                       seen=unique_seen, source=(gid, draft.id))
                if unique:
                    raise UniqueViolation(unique)
            # Refused already, a page is judged by its fields alone: how many break them in all.
            await self._field_violations(s, gid, main_id, written, ontology_rules,
                                         source=(gid, draft.id), into=fields)

        # 1. What the draft deleted, and the edges on it that the draft left alone.
        async for heads in self._head_pages(s, gid, draft.id, live=False):
            main = await self._hashes_at(s, gid, main_id, list(heads), base)
            deltas = [Delta(eid, "delete", None, main[eid].content_hash, _HASH_NONE)
                      for eid in sorted(heads) if eid in main]
            kinds = {eid: heads[eid].kind for eid in heads}
            incident = await self._incident_live_edge_skeletons(s, gid, main_id, sorted(heads))
            mine = await self._heads_present(s, gid, draft.id, list(incident))
            # An edge that once touched a deleted node but points elsewhere now stays.
            cascaded = sorted(eid for eid, v in incident.items()
                              if eid not in mine and v.get("sourceEntityId")
                              and (v["sourceEntityId"] in heads or v.get("targetEntityId") in heads))
            for eid, b in (await self._hashes_at(s, gid, main_id, cascaded, base)).items():
                deltas.append(Delta(eid, "delete", None, b.content_hash, _HASH_NONE))
                kinds[eid] = "edge"
            await write([], deltas, kinds)

        # 2. The nodes it created or changed (and a head whose version row is missing: a delete).
        # The page's edges are staged for 3 and 4, each with its version row on ``main`` at the base.
        await s.execute(_STAGE_EDGES_TABLE)
        async for heads in self._head_pages(s, gid, draft.id, live=True):
            at_base = await self._skeleton_rows_at(s, gid, main_id, list(heads), base)
            edges = {eid: h for eid, h in heads.items() if h.table == "edge"}
            if edges:
                await s.execute(_STAGE_EDGES, _stage_values(edges, at_base))
            heads = {eid: h for eid, h in heads.items() if h.table != "edge"}
            main, prior_of = await asyncio.to_thread(
                _plan_and_prior, {eid: row for eid, row in at_base.items() if eid in heads})
            rows, slow = await asyncio.to_thread(_plan_squash, heads, main, (), reread)
            deltas = (await lane(heads, slow, main) if slow else []) + [
                Delta(r.entity_id, "delete", None, r.prev_content_hash, r.content_hash)
                for r in rows if r.op == "delete"]
            copies = [r for r in rows if r.op != "delete"]
            kinds = {r.entity_id: r.kind for r in rows}
            kinds.update({eid: heads[eid].table for eid in slow})
            await judge(heads, copies, deltas, kinds, prior_of)
            await write(copies, deltas, kinds)

        # 3 and 4. Its edges: re-pointed or changed ones (and those on a node it deleted, which go),
        # then new ones — so a new edge is judged against where the changed ones now point. Read
        # and judged by their fields too once a page is refused (relationship types have fields),
        # their ends still checked first, as the other squashes check them before any gate.
        for new in (False, True):
            async for heads, main, prior_of in self._staged_edge_pages(s, new=new):
                # Its ends as the squash leaves them: the draft's where it changed them, else main's.
                ends = sorted({e for h in heads.values() for e in (h.src, h.tgt) if e})
                drafted = await self._heads_live(s, gid, draft.id, ends)
                outside = [e for e in ends if e not in drafted]
                stored = await self._skeletons_at(s, gid, main_id, outside, base) if outside else {}
                dead = {e for e, live in drafted.items() if not live}
                gone = {eid for eid, h in heads.items() if h.src and (h.src in dead or h.tgt in dead)}
                for eid, h in sorted(heads.items()):
                    if eid in gone or not (h.src or h.tgt):
                        continue
                    for e in (h.src, h.tgt):
                        if not (e and (drafted[e] if e in drafted else stored.get(e) is not None)):
                            raise ConcurrencyError(
                                f"edge {eid} would dangle (endpoint tombstoned): {h.src}->{h.tgt}")
                rows, slow = await asyncio.to_thread(_plan_squash, heads, main, gone, reread)
                deltas = (await lane(heads, slow, main) if slow else []) + [
                    Delta(r.entity_id, "delete", None, r.prev_content_hash, r.content_hash)
                    for r in rows if r.op == "delete"]
                copies = [r for r in rows if r.op != "delete"]
                kinds = {r.entity_id: r.kind for r in rows}
                kinds.update({eid: heads[eid].table for eid in slow})
                await judge(heads, copies, deltas, kinds, prior_of)
                await write(copies, deltas, kinds)
        if fields:                                    # every page judged, nodes' and edges'
            raise FieldViolation(fields)

        if squash is None:
            return await self._merged_unchanged(s, graph, draft, actor, merged_via)

        # 5. Nothing the squash created or un-nested is left outside every parent the ontology
        # requires one of — asked of what it wrote, now that all of it is there.
        if strict and ontology_rules is not None and ontology_rules.root_entity_types:
            async for ids in self._commit_entity_pages(s, gid, main_id, squash.commit_seq):
                written = await self._skeletons_at(s, gid, main_id, ids, squash.commit_seq)
                written.update({eid: None for eid in ids if eid not in written})
                prior = await self._skeletons_at(s, gid, main_id, ids, base)
                kinds = {eid: ("edge" if _is_edge_payload(v or prior.get(eid) or {}) else "node")
                         for eid, v in written.items()}
                viol = await self._parentless_violations(
                    s, gid, main_id, written, prior, kinds, ontology_rules)
                if viol:
                    raise OntologyViolation(viol)

        squash.stats = stats
        squash.merkle_root = (await self._merkle.commit_tree(
            s, gid, main_id, squash.id, squash.commit_seq, merkle) if merkle is not None else None)
        return await self._squash_landed(s, graph, draft, squash, actor, merged_via)

    async def _head_pages(self, s, graph_id: str, branch_id: str, *, live: bool):
        """A branch's heads, ``SQUASH_PAGE`` at a time in id order (a keyset on the primary key), as
        :meth:`_head_index` gives them: the live ones, or the rest (deleted, or an empty payload)."""
        conn = await s.connection()
        dead = or_(EntityHeadORM.is_tombstone.is_(True),
                   EntityHeadORM.content_hash.in_([_HASH_EMPTY, _HASH_NONE]))
        after = ""
        while True:
            page = (await conn.execute(
                select(EntityHeadORM.entity_id, EntityHeadORM.entity_kind,
                       EntityHeadORM.head_version_id, EntityHeadORM.content_hash,
                       EntityHeadORM.is_tombstone)
                .where(EntityHeadORM.graph_id == graph_id, EntityHeadORM.branch_id == branch_id,
                       EntityHeadORM.entity_id > after, ~dead if live else dead)
                .order_by(EntityHeadORM.entity_id).limit(config.SQUASH_PAGE)
            )).all()
            if page:
                yield await self._heads_from_rows(conn, graph_id, page)
            if len(page) < config.SQUASH_PAGE:
                return
            after = page[-1][0]

    async def _staged_edge_pages(self, s, *, new: bool):
        """The edges :meth:`_squash_paged`'s node pass staged (``_STAGE_EDGES_TABLE``) that ``main``
        held at the base, or (``new``) those it did not, ``SQUASH_PAGE`` at a time in id order: each
        page as their heads and their values on ``main`` at the base, as the plan and the gates
        read them (:func:`_staged_heads`)."""
        conn = await s.connection()
        after = ""
        while True:
            page = (await conn.execute(_STAGED_EDGES, {"new": new, "after": after,
                                                       "rows": config.SQUASH_PAGE})).all()
            if page:
                yield await asyncio.to_thread(_staged_heads, page)
            if len(page) < config.SQUASH_PAGE:
                return
            after = page[-1][0]

    async def _commit_entity_pages(self, s, graph_id: str, branch_id: str, seq: int):
        """The ids of the entities a commit wrote, ``SQUASH_PAGE`` at a time in id order."""
        conn = await s.connection()
        for model in (NodeVersionORM, EdgeVersionORM):
            after = ""
            while True:
                ids = (await conn.execute(
                    select(model.entity_id).where(
                        model.graph_id == graph_id, model.branch_id == branch_id,
                        model.commit_seq == seq, model.entity_id > after)
                    .order_by(model.entity_id).limit(config.SQUASH_PAGE))).scalars().all()
                if ids:
                    yield list(ids)
                if len(ids) < config.SQUASH_PAGE:
                    break
                after = ids[-1]

    async def _editors(self, s, graph_id: str, branch_id: str, deltas: Sequence[Delta]) -> Dict[str, str]:
        """Who made each of ``deltas``' changes on ``branch_id`` — the actor of the entity's head
        version there — so a squash's version rows on ``main`` name the person who edited each
        entity, not whoever published the draft (the go-live review's HISTORY-1). An entity the
        draft didn't change itself (a cascade, a hydrated neighbour) names the publisher."""
        out: Dict[str, str] = {}
        ids = [d.entity_id for d in deltas]
        for model in (NodeVersionORM, EdgeVersionORM):
            for chunk in _chunks(ids, _IN_LIST_MAX):
                rows = await s.execute(
                    select(EntityHeadORM.entity_id, model.actor)
                    .join(model, and_(model.graph_id == EntityHeadORM.graph_id,
                                      model.id == EntityHeadORM.head_version_id))
                    .where(EntityHeadORM.graph_id == graph_id, EntityHeadORM.branch_id == branch_id,
                           EntityHeadORM.entity_id.in_(chunk)))
                out.update({eid: who for eid, who in rows.all() if who})
        return out

    async def _copy_versions(self, s, graph_id, branch_id, commit, rows: Sequence["_SquashRow"],
                             actor, src_graph_id: Optional[str] = None) -> None:
        """Write ``rows`` onto ``branch_id`` as copies of the version rows they name — payload,
        identity columns and content hash taken inside Postgres (``INSERT … SELECT``), a chunk of
        ``_IN_LIST_MAX`` per statement — and point their heads at the copies, in the same statement
        (:func:`_copy_versions_sql`). The rows are ``src_graph_id``'s (a fork a merge copies from),
        else ``graph_id``'s."""
        if not rows:
            return
        now = _now()
        await s.execute(_VOUCH_HEADS)          # each head carries its identity: no trigger reads it
        for kind, stmt in (("node", _COPY_NODE_VERSIONS), ("edge", _COPY_EDGE_VERSIONS)):
            todo = [r for r in rows if r.kind == kind]
            for chunk in _chunks(todo, _IN_LIST_MAX):
                headed = (await s.execute(stmt, {
                    "graph_id": graph_id, "src_graph": src_graph_id or graph_id,
                    "branch_id": branch_id, "commit_id": commit.id,
                    "commit_seq": commit.commit_seq, "actor": actor, "now": now,
                    "src": [r.version_id for r in chunk],
                    "ids": [prefixed_id("nv" if kind == "node" else "ev") for _ in chunk],
                    "ops": [r.op for r in chunk], "prevs": [r.prev_content_hash for r in chunk],
                })).scalar_one()
                if headed != len(chunk):
                    raise RuntimeError(f"squash copied {headed} of {len(chunk)} {kind} versions: a "
                                       "source version row is missing")

    async def _squash_fork(
        self, s, parent: GraphORM, fork: GraphORM, took: int, actor: str, message: str, *,
        containment_edge_types: Optional[Sequence[str]] = None,
        ontology_rules: Optional[OntologyRules] = None,
        before_write: Optional[Callable[[], Awaitable[None]]] = None,
    ) -> Tuple[Optional[CommitORM], List[dict]]:
        """Write a fork's review onto its parent's ``main``, the fork up to date with it (the
        caller's gate, under the parent's lock): the fork's own changes since its last merged review
        — its rows in ``(merge base, took]`` (:meth:`_fork_merge_base`) — each its value at ``took``
        against the parent's at its head, every difference a change: what :meth:`_fork_merge`
        previews. Planned from content hashes and copied from the fork's version rows inside
        Postgres, as a draft's narrow squash is (:meth:`_squash_paged`), in its order — what the
        review deletes (and the parent's edges on a node it deletes, when the review leaves them
        alone), its nodes, its edges re-pointed or changed, its new edges — each judged against what
        the steps before it wrote, by the gate every write shares and the parent's ontology (a
        strict one refuses; a permissive one's findings are returned). Past ``SQUASH_PAGED_ABOVE``
        changes, ``SQUASH_PAGE`` at a time: the worker holds a page of the review, never all of it.
        ``before_write`` runs once, before the first row is written (the review's approvals).

        One commit in the caller's transaction, a refusal anywhere writing nothing. Returns the
        squash (None: nothing differs) and the ontology findings."""
        gid, base = parent.id, parent.main_head_commit_seq
        parent_main = await self._main_branch_id(s, gid)
        fork_main = await self._main_branch_id(s, fork.id)
        since = await self._fork_merge_base(s, fork)
        n = await self._own_change_count(s, fork.id, fork_main, since, took, config.SQUASH_PAGED_ABOVE)
        page = config.SQUASH_PAGE if n > config.SQUASH_PAGED_ABOVE else None
        strict = parent.ontology_enforcement == "strict"
        ontology = Ontology.from_spec(parent.ontology_spec)
        cset = containment_edge_types or []
        stats = _delta_stats([])
        merkle: Optional[Dict[str, Optional[str]]] = None if parent.fork_parent_graph_id else {}
        findings: List[dict] = []
        squash: Optional[CommitORM] = None

        def review(ids):
            return self._review_heads(s, fork.id, fork_main, since, took, ids)

        async def merged_view(ids) -> Dict[str, Optional[dict]]:
            """Those of ``ids`` the review writes, as it writes them (an end typed, an edge judged)."""
            out: Dict[str, Optional[dict]] = {}
            for eid, h in (await review(ids)).items():
                v = _head_skeleton(h) if h.live and h.table else None
                if v:
                    canonicalize_payload_types(v, ontology_rules)
                out[eid] = v
            return out

        async def write(copies: List["_SquashRow"], deltas: List[Delta], kinds: Dict[str, str]):
            nonlocal squash, merkle
            if not copies and not deltas:
                return
            if squash is None:
                if before_write is not None:
                    await before_write()
                main = await s.get(BranchORM, parent_main)
                source = await self._branch_commit_ids(s, fork.id, fork_main)
                squash = CommitORM(
                    graph_id=gid, branch_id=parent_main, commit_seq=base + 1,
                    parent_commit_id=main.head_commit_id, kind="squash_publish", message=message,
                    actor=actor, **commit_provenance(actor), contributors=await self._branch_contributors(s, fork.id, fork_main),
                    source_branch_id=fork_main, source_commit_ids=source,
                    source_commit_count=len(source))
                s.add(squash)
                await s.flush()
                main.head_commit_id = squash.id
                parent.main_head_commit_seq = squash.commit_seq   # what later steps read
                main_activity.note(s, parent, squash)
            await self._copy_versions(s, gid, parent_main, squash, copies, actor, src_graph_id=fork.id)
            await self._write_deltas(s, gid, parent_main, squash, deltas, kinds, actor)
            for op, eid, chash in ([(r.op, r.entity_id, r.content_hash) for r in copies]
                                   + [(d.op, d.entity_id, d.content_hash) for d in deltas]):
                stats[op] += 1
                if merkle is not None:
                    merkle[eid] = None if op == "delete" else chash
            if merkle is not None and len(merkle) > config.BOOTSTRAP_MERKLE_INLINE_MAX:
                merkle = None

        async def lane(heads: Mapping[str, "_Head"], ids: List[str], held: Mapping[str, "_Stored"]):
            """The Python lane (a type the ontology spells otherwise), from the fork's payloads."""
            deltas: List[Delta] = []
            payload_of = await self._payloads_by_version(
                s, [(heads[eid].table, fork.id, heads[eid].version_id) for eid in ids])
            for eid in ids:
                p = payload_of.get(heads[eid].version_id)
                if p:
                    canonicalize_payload_types(p, ontology_rules)
                b = held.get(eid)
                if p and b is None:
                    deltas.append(Delta(eid, "create", p, None, content_hash(p)))
                elif not p and b is not None:
                    deltas.append(Delta(eid, "delete", None, b.content_hash, _HASH_NONE))
                elif p and content_hash(p) != b.content_hash:
                    deltas.append(Delta(eid, "update", p, b.content_hash, content_hash(p)))
            return deltas

        def reread(h: _Head) -> bool:
            if h.table == "edge" and not h.type:
                return True
            if ontology_rules is None or not h.type:
                return False
            canon = (ontology_rules.canonical_entity_type(h.type) if h.table == "node"
                     else ontology_rules.canonical_edge_type(h.type))
            return bool(canon) and canon != h.type

        async def judge(heads, copies, deltas, kinds):
            written = await asyncio.to_thread(_written_values, copies, heads, deltas)
            if not written:
                return
            viol = validate_entities(
                [(eid, kinds.get(eid, "node"), v) for eid, v in written.items() if v is not None],
                ontology)
            if viol and strict:
                raise OntologyViolation(viol)
            findings.extend(viol)
            prior = await self._skeletons_at(s, gid, parent_main, list(written), base)
            await self._enforce_written(
                s, gid, parent_main, written, prior, kinds, containment_edge_types=cset,
                ontology_rules=ontology_rules, strict=strict, review=merged_view, parentless=False)
            unique = await self._unique_violations(s, gid, parent_main, written, ontology_rules,
                                                   source=(fork.id, fork_main))
            if unique:
                raise UniqueViolation(unique)
            fields = await self._field_violations(s, gid, parent_main, written, ontology_rules,
                                                  source=(fork.id, fork_main))
            if fields:
                raise FieldViolation(fields)

        async def planned(heads, held, gone=()):
            rows, slow = await asyncio.to_thread(_plan_squash, heads, held, gone, reread)
            deltas = (await lane(heads, slow, held) if slow else []) + [
                Delta(r.entity_id, "delete", None, r.prev_content_hash, r.content_hash)
                for r in rows if r.op == "delete"]
            copies = [r for r in rows if r.op != "delete"]
            kinds = {r.entity_id: r.kind for r in rows}
            kinds.update({eid: heads[eid].table for eid in slow})
            await judge(heads, copies, deltas, kinds)
            await write(copies, deltas, kinds)

        # 1. What the review deletes, and the parent's edges on it that the review leaves alone.
        async for heads in self._review_pages(s, fork.id, fork_main, since, took, page, live=False):
            held = await self._hashes_at(s, gid, parent_main, list(heads), base)
            deltas = [Delta(eid, "delete", None, held[eid].content_hash, _HASH_NONE)
                      for eid in sorted(heads) if eid in held]
            # The parent's kind, where the parent reads what it deletes: never the fork's row's.
            kinds = {eid: held[eid].kind for eid in heads if eid in held}
            incident = await self._incident_live_edge_skeletons(s, gid, parent_main, sorted(heads))
            mine = set(await review(list(incident))) if incident else set()
            cascaded = sorted(eid for eid, v in incident.items()
                              if eid not in mine and v.get("sourceEntityId"))
            for eid, b in (await self._hashes_at(s, gid, parent_main, cascaded, base)).items():
                deltas.append(Delta(eid, "delete", None, b.content_hash, _HASH_NONE))
                kinds[eid] = "edge"
            await write([], deltas, kinds)

        # 2. The nodes it creates or changes.
        async for heads in self._review_pages(s, fork.id, fork_main, since, took, page, live=True,
                                              table="node"):
            await planned(heads, await self._hashes_at(s, gid, parent_main, list(heads), base))

        # 3 and 4. Its edges: re-pointed or changed ones (and those on a node it deleted, which go),
        # then new ones — so a new edge is judged against where the changed ones now point.
        for new in (False, True):
            async for heads in self._review_pages(s, fork.id, fork_main, since, took, page,
                                                  live=True, table="edge"):
                held = await self._hashes_at(s, gid, parent_main, list(heads), base)
                heads = {eid: h for eid, h in heads.items() if (eid not in held) == new}
                if not heads:
                    continue
                # Its ends as the merge leaves them: the review's where it changes them, else the
                # parent's, which the fork reads the same (it is up to date).
                ends = sorted({e for h in heads.values() for e in (h.src, h.tgt) if e})
                changed = {eid: h.live for eid, h in (await review(ends)).items()}
                outside = [e for e in ends if e not in changed]
                stored = await self._skeletons_at(s, gid, parent_main, outside, base) if outside else {}
                dead = {e for e, live in changed.items() if not live}
                gone = {eid for eid, h in heads.items() if h.src and (h.src in dead or h.tgt in dead)}
                for eid, h in sorted(heads.items()):
                    if eid in gone or not (h.src or h.tgt):
                        continue
                    for e in (h.src, h.tgt):
                        if not (e and (changed[e] if e in changed else stored.get(e) is not None)):
                            raise ConcurrencyError(
                                f"edge {eid} would dangle (endpoint tombstoned): {h.src}->{h.tgt}")
                await planned(heads, held, gone)

        if squash is None:
            return None, findings

        # 5. Nothing the squash created or un-nested is left outside every parent the ontology
        # requires one of — asked of what it wrote, now that all of it is there.
        if strict and ontology_rules is not None and ontology_rules.root_entity_types:
            async for ids in self._commit_entity_pages(s, gid, parent_main, squash.commit_seq):
                written = await self._skeletons_at(s, gid, parent_main, ids, squash.commit_seq)
                written.update({eid: None for eid in ids if eid not in written})
                prior = await self._skeletons_at(s, gid, parent_main, ids, base)
                kinds = {eid: ("edge" if _is_edge_payload(v or prior.get(eid) or {}) else "node")
                         for eid, v in written.items()}
                viol = await self._parentless_violations(
                    s, gid, parent_main, written, prior, kinds, ontology_rules)
                if viol:
                    raise OntologyViolation(viol)

        squash.stats = stats
        squash.merkle_root = (await self._merkle.commit_tree(
            s, gid, parent_main, squash.id, squash.commit_seq, merkle) if merkle is not None else None)
        parent.updated_at = _now()
        ps = await s.get(ProjectionStateORM, gid)
        if ps is not None:
            ps.target_commit_seq = squash.commit_seq
        return squash, findings

    async def _review_pages(self, s, fork_id: str, fork_main: str, since: int, took: int,
                            page: Optional[int], *, live: bool, table: Optional[str] = None):
        """A fork's review, ``page`` entities at a time (all at once when None) in id order, a table
        after the other: what the fork changed in ``(since, took]`` as its row at ``took`` says
        (:meth:`_review_heads`) — the live ones, or the rest. ``table`` keeps to one."""
        for kind, model in (("node", NodeVersionORM), ("edge", EdgeVersionORM)):
            if table not in (None, kind):
                continue
            after = ""
            while True:
                stmt = (select(model.entity_id).where(
                    model.graph_id == fork_id, model.branch_id == fork_main,
                    model.commit_seq > since, model.commit_seq <= took, model.entity_id > after)
                    .distinct().order_by(model.entity_id))
                ids = (await s.execute(stmt.limit(page) if page else stmt)).scalars().all()
                heads = {eid: h for eid, h in (await self._review_heads(
                    s, fork_id, fork_main, since, took, ids)).items() if h.live == live}
                if heads:
                    yield heads
                if not page or len(ids) < page:
                    break
                after = ids[-1]

    async def _review_heads(self, s, fork_id: str, fork_main: str, since: int, took: int,
                            ids) -> Dict[str, "_Head"]:
        """Of ``ids``, those a fork changed in ``(since, took]``, each as its row at ``took`` says (a
        :class:`_Head`, without its payload); nothing for the rest."""
        ids = list(ids)
        if not ids:
            return {}
        conn = await s.connection()
        rows: List[tuple] = []
        for kind, model in (("node", NodeVersionORM), ("edge", EdgeVersionORM)):
            stmt = (select(model.entity_id, model.id, model.op, model.content_hash, model.commit_seq)
                    .where(model.graph_id == fork_id, model.branch_id == fork_main,
                           model.entity_id == any_(bindparam("ids", type_=ARRAY(Text))),
                           model.commit_seq <= took)
                    .order_by(model.entity_id, model.commit_seq.desc(), model.created_at.desc())
                    .distinct(model.entity_id))
            for chunk in _chunks(ids, _IN_LIST_MAX):
                rows += [(eid, kind, vid, chash, op == "delete") for eid, vid, op, chash, seq in
                         (await conn.execute(stmt, {"ids": list(chunk)})).all() if seq > since]
        return await self._heads_from_rows(conn, fork_id, rows)

    async def rebase_draft(
        self, *, graph_id: str, branch_id: str, actor: str,
        resolutions: Optional[Mapping[str, Optional[dict]]] = None,
        message: str = "pull latest from main", publishing_ok: bool = False,
    ) -> Dict[str, object]:
        """Pull the latest ``main`` into a draft ("update branch"): re-base the draft's edits onto
        current main with the same field-level 3-way merge as publish, but writing the result back
        into the DRAFT (the mirror of :meth:`_apply_draft_squash`). Same-field conflicts are returned
        (``{clean: False, conflicts}``) for resolution — resubmit with ``resolutions={entity_id:
        payload|None}``. On a clean rebase the draft's own edits are rewritten to the merged result
        and ``base_commit_seq`` advances to the current main head, so the draft is up-to-date and
        mergeable.

        A clean pull ALWAYS writes a ``pull`` commit on the draft, even when the draft's own edits
        needed no rewriting. It previously wrote a commit only when `deltas` was non-empty — and
        `deltas` covers only the entities the draft itself touched, so the ordinary case (upstream
        work that doesn't collide with yours) recorded *nothing*: `base_commit_seq` moved and the
        branch history showed a silent gap exactly where someone else's changes arrived. The commit
        carries the upstream commits it folded in (``source_commit_ids``/``source_commit_count``/
        ``contributors``), so history can say "pulled N changes from Published" and drill into them.

        Returns ``{clean, conflicts, changes, incoming, base_commit_seq}`` where ``changes`` is the
        rewrite to YOUR edits and ``incoming`` is what came in from main. They are different things:
        conflating them is why the UI could only ever report the former.

        A draft past ``SQUASH_PAGED_ABOVE`` changes is pulled reading only its entities main
        changed too, and what they meet at an edge (:meth:`_pull_paged`): the same merge, holding
        O(what main changed) rather than the whole draft. ``publishing_ok``: the draft's own publish
        job pulls the draft it holds (``publishing``), to publish it again.

        ``_retry_seq``-wrapped like every other commit-writing path. It has to be, now that a pull
        ALWAYS commits: two concurrent pulls on one draft would otherwise both allocate the same
        ``commit_seq`` and one would die on ``uq_commits_branch_seq``. (It escaped that before only
        because the common case wrote no commit at all.) On retry the loser re-reads the draft, finds
        ``base_commit_seq`` already advanced, and returns ``already_up_to_date`` — one pull lands,
        the other is correctly a no-op."""
        return await self._retry_seq(
            f"rebase {branch_id}",
            lambda: self._rebase_draft_once(
                graph_id=graph_id, branch_id=branch_id, actor=actor,
                resolutions=resolutions, message=message, publishing_ok=publishing_ok,
            ),
        )

    async def _rebase_draft_once(
        self, *, graph_id: str, branch_id: str, actor: str,
        resolutions: Optional[Mapping[str, Optional[dict]]] = None,
        message: str = "pull latest from main", publishing_ok: bool = False,
    ) -> Dict[str, object]:
        """One attempt at :meth:`rebase_draft` — re-run wholesale by ``_retry_seq`` on a seq
        collision, so it must re-read all state from a fresh session (it does)."""
        async with self._session() as s:
            await self._lock_lifecycle(s, graph_id, shared=True)
            await self._assert_writable(s, graph_id)
            # The draft's lock first, so main's head is read after any save, checkpoint or pull of
            # this draft that held it has committed.
            draft = await self._lock_branch(s, graph_id, branch_id)
            if draft.kind == "main":
                raise MainWriteForbidden()
            self._require_open(draft, publishing_ok=publishing_ok)
            await self._require_edit(s, draft, actor, ())
            graph = await s.get(GraphORM, graph_id)
            main_id = await self._main_branch_id(s, graph_id)
            from_seq = draft.base_commit_seq or 0
            to_seq = graph.main_head_commit_seq
            if from_seq >= to_seq:
                return {"clean": True, "conflicts": [], "changes": _delta_stats([]),
                        "incoming": _EMPTY_INCOMING, "base_commit_seq": draft.base_commit_seq,
                        "already_up_to_date": True}

            # The draft's own edits, read once: the merge and the rewrite below use the same read. A
            # draft past SQUASH_PAGED_ABOVE reads only those main changed too or a resolution names,
            # and what they meet at an edge: nothing else it holds can merge to anything but itself
            # (_pull_paged).
            paged = await self._change_count(s, graph_id, draft.id) > config.SQUASH_PAGED_ABOVE
            if paged:
                own = await self._own_payloads_of(s, graph_id, draft.id, set(resolutions or ()) | (
                    await self._changed_in_window(s, graph_id, main_id, from_seq, to_seq)))
            else:
                own = await self._branch_own_payloads(s, graph_id, draft.id)
            merged_state, conflicts, theirs = await self._compute_merge_bounded(
                s, graph_id, graph, draft, main_id, dict(resolutions or {}), own=own
            )
            if paged and not conflicts:
                await self._pull_paged(s, graph_id, draft.id, own, merged_state)
            if conflicts:
                # The draft's own value of each conflicting entity, to resolve from — just those.
                seeds = await self._current_values(
                    s, graph_id, branch_id, sorted({c["entity_id"] for c in conflicts}))
                return {"clean": False, "conflicts": conflicts, "seeds": seeds}

            # What arrived from main in (from_seq, to_seq] — the record of what this pull brought in.
            incoming = await self._incoming_from_main(s, graph_id, main_id, from_seq, to_seq)

            # Rewrite ONLY the draft's own edits to the merged result, then re-base onto the new main
            # head — entities the draft never touched come from the advanced base automatically.
            # The merge holds only what changed: the edges on what it deletes and the ends of the
            # edges it keeps come from main, for the cascade and integrity checks below.
            await self._hydrate_merge_neighborhood(s, graph_id, main_id, merged_state, theirs)
            self._cascade_incident_edges(merged_state)
            self._assert_referential_integrity(merged_state)
            deltas = net_delta(own, {eid: merged_state.get(eid) for eid in own})

            # ALWAYS commit. The version rows written are still only the draft's own rebased edits
            # (a draft must hold nothing but its own changed entities — `_composed_state` depends on
            # it), so with no rewrites this is a commit with no version rows. That is fine and
            # intended: genesis has none either. The COMMIT ROW is the record; the version rows are
            # the data. Without this, the pull is invisible.
            kind_by_entity = await self._kind_map_multi(
                s, [(graph_id, draft.id), (graph_id, main_id)],
                entity_ids=[d.entity_id for d in deltas],
            ) if deltas else {}
            commit = CommitORM(
                graph_id=graph_id, branch_id=draft.id,
                commit_seq=await self._next_seq(s, graph_id, draft.id),
                parent_commit_id=draft.head_commit_id, kind="pull",
                message=message, actor=actor, **commit_provenance(actor),
                originating_view_id=draft.originating_view_id,
                source_branch_id=main_id,
                source_commit_ids=incoming["commit_ids"] or None,
                source_commit_count=incoming["commit_count"],
                contributors=incoming["contributors"] or None,
            )
            s.add(commit)
            await s.flush()
            await self._write_deltas(s, graph_id, draft.id, commit, deltas, kind_by_entity, actor,
                                     occ_guard=True)
            commit.merkle_root = None              # a draft carries no fingerprint (_commit_merkle)
            # `stats` describes what CAME IN, not the rewrite to your own edits — it's what the user
            # means by "what did I just pull". The rebase of your edits is reported separately as
            # `changes`, and its version rows are the commit's actual data.
            commit.stats = dict(incoming["stats"])
            commit.stats["rebased"] = _delta_stats(deltas)
            commit.stats["from_seq"] = from_seq
            commit.stats["to_seq"] = to_seq
            draft.head_commit_id = commit.id

            draft.base_commit_seq = to_seq
            draft.updated_at = _now()
            return {"clean": True, "conflicts": [], "changes": _delta_stats(deltas),
                    "incoming": incoming, "base_commit_seq": draft.base_commit_seq}

    async def diff_window(
        self, *, graph_id: str, branch_id: str, from_seq: int, to_seq: int,
        viewer: Optional[Viewer] = None,
    ) -> Dict[str, list]:
        """Whole-payload before/after diff of a branch between two seqs — the ``DiffVsMainResponse``
        shape the Changes panel and the canvas overlay consume.

        Distinct from :meth:`diff_commits`, which answers the same question in an **id-keyed** shape
        (`added: [id]`, `modified: {id: fields}`). That's enough to *count* what changed but not to
        *show* it: with no payloads the UI can only render raw URNs instead of names. This is what
        lets "what came in when I pulled" be reviewed in the same visual language as every other diff.

        **O(changed)**, same two-phase technique as `diff_commits`: scan only the version rows in
        ``(from_seq, to_seq]``, then resolve those entities at each endpoint. A window past
        ``DIFF_TREE_MAX_CHANGES`` entities is :class:`DiffTooLarge`; its change list
        (:meth:`change_entries`) pages it instead."""
        async with self._session() as s:
            branch = await self._get_branch(s, graph_id, branch_id)
            await self._assert_branch_readable(s, branch, viewer)
            self._require_changes(branch)
            too_large = await self._window_too_large(s, graph_id, branch_id, from_seq, to_seq)
            if too_large is not None:
                raise DiffTooLarge(too_large, config.DIFF_TREE_MAX_CHANGES)
            changed = await self._changed_in_window(s, graph_id, branch_id, from_seq, to_seq)
            if not changed:
                return {"added": [], "removed": [], "modified": []}
            before = await self._values_at(s, graph_id, branch_id, changed, from_seq)
            after = await self._values_at(s, graph_id, branch_id, changed, to_seq)
            added: List[dict] = []
            removed: List[dict] = []
            modified: List[dict] = []
            for eid in changed:
                was, now = before.get(eid), after.get(eid)
                kind = "edge" if _is_edge_payload(now or was or {}) else "node"
                if was is None and now is not None:
                    added.append({"entityId": eid, "kind": kind, "after": now})
                elif was is not None and now is None:
                    removed.append({"entityId": eid, "kind": kind, "before": was})
                elif was is not None and now is not None and was != now:
                    modified.append({"entityId": eid, "kind": kind, "before": was, "after": now})
            return {"added": added, "removed": removed, "modified": modified}

    async def _incoming_from_main(
        self, s, graph_id: str, main_id: str, from_seq: int, to_seq: int,
    ) -> Dict[str, object]:
        """What arrived on ``main`` in ``(from_seq, to_seq]`` — the payload of a pull.

        Two halves, both **O(changed)**, never O(graph):
          • the commits folded in (ids, count, distinct actors) — the provenance a `pull` commit
            records, and what the "merged N commits" drill-down reads back;
          • the NET effect on state, classified create/update/delete by resolving the changed
            entities at each endpoint (the same technique as :meth:`diff_commits`). Net, not the sum
            of each commit's own stats: an entity created and then renamed upstream arrived once, and
            telling the user "2 changes" for it would be a lie.

        The full field-level diff is deliberately NOT computed here — the client fetches it from the
        existing ``diff`` endpoint on main with these same seqs, which already handles the fork-CoW
        and inherited-entity cases."""
        rows = (await s.execute(
            select(CommitORM.id, CommitORM.actor)
            .where(CommitORM.graph_id == graph_id, CommitORM.branch_id == main_id,
                   CommitORM.commit_seq > from_seq, CommitORM.commit_seq <= to_seq)
            .order_by(CommitORM.commit_seq)
        )).all()
        commit_ids = [r[0] for r in rows]
        contributors = list(dict.fromkeys([r[1] for r in rows if r[1]]))   # distinct, order-stable

        stats = {"create": 0, "update": 0, "delete": 0}
        changed = await self._changed_in_window(s, graph_id, main_id, from_seq, to_seq)
        if changed:
            # Told from content hashes, as the change index tells them — a pull after a large
            # publish counts what came in without loading every payload at both ends.
            before = await self._hashes_at(s, graph_id, main_id, changed, from_seq)
            after = await self._hashes_at(s, graph_id, main_id, changed, to_seq)
            for eid in changed:
                was, now = before.get(eid), after.get(eid)
                if was is None and now is not None:
                    stats["create"] += 1
                elif was is not None and now is None:
                    stats["delete"] += 1
                elif was is not None and now is not None and was.content_hash != now.content_hash:
                    stats["update"] += 1
        return {
            # The window is a range of MAIN's commit_seqs, and commit_seq is per-BRANCH — so the
            # branch it applies to has to travel with it. Without this the client has to source the
            # main branch id from somewhere else, and the one place it lives (branchStore, populated
            # by the canvas's BranchSwitcher) is empty when a reviewer pulls from the Reviews inbox,
            # where no canvas is mounted. Self-describing payload; no client state required.
            "branch_id": main_id,
            "commit_ids": commit_ids,
            "commit_count": len(commit_ids),
            "contributors": contributors,
            "stats": stats,
            "from_seq": from_seq,
            "to_seq": to_seq,
        }

    async def abandon_draft(
        self, *, graph_id: str, branch_id: str, actor: str,
        actor_groups: Sequence[str] = (),
    ) -> dict:
        """Mark an open draft ``abandoned`` (plan §17 #8): it becomes inert — no
        further stage/checkpoint/publish — and its open review is closed (``closed_review_id``).
        Re-abandoning is idempotent; ``main`` and already-merged drafts cannot be abandoned. The owner abandons it, or a maintainer of
        a shared draft. Staged rows are left in place for audit (the branch is simply unreachable),
        until the retention window removes the draft's changes (:meth:`prune_closed_drafts`)."""
        async with self._session() as s:
            branch = await self._lock_branch(s, graph_id, branch_id)
            if branch.kind == "main":
                raise ValueError("cannot abandon main")
            if branch.status == "abandoned":
                return self._branch_meta(branch)          # idempotent
            self._require_open(branch)                    # merged/publishing → reject
            await self._require_manage(s, branch, actor, actor_groups)
            branch.status = "abandoned"
            branch.updated_at = now = _now()
            # Its review closes with it: a draft nobody can merge waits on no reviewer.
            closed = None
            for pr in (await s.execute(select(MergeRequestORM).where(
                    MergeRequestORM.source_branch_id == branch.id,
                    MergeRequestORM.status.notin_(_TERMINAL_PR_STATUS)))).scalars():
                pr.status, pr.closed_at, pr.closed_by, pr.updated_at = "closed", now, actor, now
                closed = pr.id
            return {**self._branch_meta(branch), "closed_review_id": closed}

    async def update_branch(
        self, *, graph_id: str, branch_id: str, actor: str, actor_groups: Sequence[str] = (),
        name: Optional[str] = None, description: Optional[str] = None,
    ) -> dict:
        """Edit a draft's metadata — display ``name`` and optional ``description``. Its owner and
        maintainers may; who it is shared with changes through its members, and its level through
        its own route. ``main`` is immutable and a terminal (merged/abandoned) branch is read-only.
        Only the fields passed are changed (``None`` = leave as-is; pass ``""`` to clear
        name/description). Returns the updated branch meta."""
        async with self._session() as s:
            branch = await self._lock_branch(s, graph_id, branch_id)
            if branch.kind == "main":
                raise ValueError("cannot edit the main branch")
            self._require_open(branch)
            if branch.owner != actor:
                await self._require_manage(s, branch, actor, actor_groups)   # raises AccessDenied
            if name is not None:
                branch.name = name.strip() or None
            if description is not None:
                branch.description = description.strip() or None
            branch.updated_at = _now()
            return self._branch_meta(branch)

    async def sweep_idle_drafts(
        self, *, ttl_days: int, now: Optional[datetime] = None,
        workspace_ids: Optional[Collection[str]] = None, except_workspace_ids: Collection[str] = (),
    ) -> List[str]:
        """Auto-abandon open drafts idle past the TTL, ``ttl_days`` (``drafts.idleCloseDays``;
        plan §17 #8), and return the ids swept. One ``UPDATE … RETURNING`` — O(stale), atomic.
        Only ``open`` drafts/fork-drafts are touched; ``main`` and terminal branches are left be.
        ``updated_at`` is the idle clock (bumped by checkpoint/publish/abandon).
        An idle draft still in use is kept: one with a live PR, staged (uncheckpointed)
        work, or on a deleted graph (its purge owns it). A ``publishing`` draft is not open.
        Nor is a frozen graph's draft touched — nobody can edit it — and its clock restarts at
        the unfreeze (``lifecycle_changed_at``), so a freeze never costs a draft. Only the drafts
        of graphs in ``workspace_ids`` (None: any) and in none of ``except_workspace_ids``: the
        worker's sweep runs once per window (``settings.effective.by_workspace``)."""
        cutoff = ((now or datetime.now(timezone.utc)) - timedelta(days=ttl_days)).isoformat()
        live_pr = select(1).where(MergeRequestORM.source_branch_id == BranchORM.id,
                                  MergeRequestORM.status.not_in(_TERMINAL_PR_STATUS))
        staged = select(1).where(WorkingChangeORM.graph_id == BranchORM.graph_id,
                                 WorkingChangeORM.branch_id == BranchORM.id,
                                 WorkingChangeORM.committed_into_commit_id.is_(None))
        held = select(1).where(GraphORM.id == BranchORM.graph_id, or_(
            GraphORM.deleted_at.isnot(None), GraphORM.lifecycle_state != "live",
            GraphORM.lifecycle_changed_at >= cutoff))
        async with self._session() as s:
            swept = (await s.execute(
                update(BranchORM)
                .where(
                    BranchORM.kind.in_(("draft", "fork_draft")),
                    BranchORM.status == "open",
                    BranchORM.updated_at < cutoff,
                    ~live_pr.exists(), ~staged.exists(), ~held.exists(),
                    *_of_workspaces(BranchORM.graph_id, workspace_ids, except_workspace_ids),
                )
                .values(status="abandoned", updated_at=_now())
                .returning(BranchORM.id, BranchORM.graph_id)
            )).all()
        from backend.app.services.settings import signals
        for _branch_id, graph_id in swept:                   # once the sweep has committed
            signals.bump("drafts.idle_closed", graph_id=graph_id)
        return [branch_id for branch_id, _graph_id in swept]

    async def release_publishing(
        self, *, graph_id: Optional[str] = None, branch_id: Optional[str] = None,
    ) -> List[str]:
        """Reopen the ``publishing`` drafts whose publish job ended without landing — refused,
        failed, poisoned or timed out — and return their ids. Its lease makes a pending or running
        job the whole definition of a live one, so no clock is read here. A draft whose row is
        locked is skipped, not waited on: after the wait this statement would not see the job a
        concurrent ``create_publish_job`` just queued, and would reopen its draft. Never waiting on a
        branch, it cannot invert the branch-before-job lock order, whatever its caller holds."""
        b = aliased(BranchORM)
        live_job = select(JobORM.id).where(
            JobORM.job_type == "publish", JobORM.branch_id == b.id,
            JobORM.status.in_(("pending", "running")))
        stuck = select(b.id).where(b.status == "publishing", ~live_job.exists())
        if graph_id is not None:
            stuck = stuck.where(b.graph_id == graph_id)
        if branch_id is not None:
            stuck = stuck.where(b.id == branch_id)
        async with self._session() as s:
            return list((await s.execute(
                update(BranchORM)
                .where(BranchORM.id.in_(stuck.with_for_update(key_share=True, skip_locked=True)))
                .values(status="open", updated_at=_now())
                .returning(BranchORM.id)
                .execution_options(synchronize_session=False)
            )).scalars().all())

    async def prune_closed_drafts(
        self, *, older_than_days: int, budget_secs: Optional[float] = None,
        now: Optional[datetime] = None, graph_id: Optional[str] = None,
        workspace_ids: Optional[Collection[str]] = None, except_workspace_ids: Collection[str] = (),
    ) -> List[str]:
        """Remove the changes of drafts merged or abandoned more than ``older_than_days`` ago, and
        return the ids of those whose removal finished. A merged draft's changes are in ``main`` —
        the publish copied them there, so nothing on ``main`` reads the draft's rows — and an
        abandoned one's were never published. Each keeps its record: the branch row, its members,
        its commits and its review.

        A draft is closed at ``updated_at``, which a publish or an abandon sets, and it is kept
        while something may still need its rows: a live review, a pending or running job, or a
        deleted or frozen graph (whose clock restarts at the unfreeze), as :meth:`sweep_idle_drafts`
        keeps an idle one. ``pruned_at`` is set first, so reads of its changes are refused
        (:meth:`_require_changes`) before any row goes; then its rows are deleted in windows, each
        its own transaction, until they are gone (``prune_finished_at``). Neither stamp moves
        ``updated_at``.

        Spends at most ``budget_secs`` (``DRAFT_PRUNE_PASS_SECS``): a removal cut off is carried on
        first by the next pass, wherever it runs. Two workers on one draft only repeat each
        other's deletes; it is called finished only once none of its rows is found. ``graph_id``
        keeps the pass to one graph's drafts. ``workspace_ids`` (None: any) and
        ``except_workspace_ids`` keep the drafts it newly takes to some workspaces' graphs, for the
        worker's sweep, which runs once per window (``settings.effective.by_workspace``); a
        removal already under way is finished whoever's it is."""
        from .purge_worker import delete_window

        deadline = time.monotonic() + (config.DRAFT_PRUNE_PASS_SECS if budget_secs is None
                                       else budget_secs)
        cutoff = ((now or datetime.now(timezone.utc)) - timedelta(days=older_than_days)).isoformat()
        # The oldest draft due, as its own aliased select so it is not correlated with the UPDATE
        # that marks it; a row another worker is marking is skipped, not waited on.
        b = aliased(BranchORM)
        live_pr = select(1).where(MergeRequestORM.source_branch_id == b.id,
                                  MergeRequestORM.status.not_in(_TERMINAL_PR_STATUS))
        live_job = select(1).where(JobORM.branch_id == b.id, JobORM.status.in_(("pending", "running")))
        held = select(1).where(GraphORM.id == b.graph_id, or_(
            GraphORM.deleted_at.isnot(None), GraphORM.lifecycle_state != "live",
            GraphORM.lifecycle_changed_at >= cutoff))
        due = (select(b.id).where(
            b.kind.in_(("draft", "fork_draft")), b.status.in_(("merged", "abandoned")),
            b.pruned_at.is_(None), b.updated_at < cutoff,
            ~live_pr.exists(), ~live_job.exists(), ~held.exists(),
            *_of_workspaces(b.graph_id, workspace_ids, except_workspace_ids),
        ).order_by(b.updated_at).limit(1).with_for_update(skip_locked=True))
        under_way = select(BranchORM.id, BranchORM.graph_id).where(
            BranchORM.pruned_at.isnot(None), BranchORM.prune_finished_at.is_(None),
        ).order_by(BranchORM.pruned_at).limit(1)
        if graph_id is not None:
            due, under_way = due.where(b.graph_id == graph_id), under_way.where(BranchORM.graph_id == graph_id)
        finished: List[str] = []
        while time.monotonic() < deadline:
            async with self._session() as s:
                row = (await s.execute(under_way)).first()
                if row is None:
                    row = (await s.execute(
                        update(BranchORM).where(BranchORM.id.in_(due))
                        .values(pruned_at=_now(), updated_at=BranchORM.updated_at)
                        .returning(BranchORM.id, BranchORM.graph_id)
                        .execution_options(synchronize_session=False))).first()
            if row is None:
                break                                    # nothing is due
            branch_id, gid = row
            removed, gone = 0, True
            for table, order in _DRAFT_ROWS:
                while True:
                    if time.monotonic() >= deadline:
                        gone = False
                        break
                    async with self._session() as s:
                        n = await delete_window(s, table, order, gid, where="branch_id = :b",
                                                params={"b": branch_id})
                    removed += n
                    if n == 0:
                        break
                if not gone:
                    break
            if gone:
                # A window another worker emptied at the same moment deleted nothing here: look again.
                async with self._session() as s:
                    for table, _order in _DRAFT_ROWS:
                        if (await s.execute(text(
                                f'SELECT 1 FROM "{config.graphver_schema()}"."{table}" '
                                "WHERE graph_id = :g AND branch_id = :b LIMIT 1"),
                                {"g": gid, "b": branch_id})).first() is not None:
                            gone = False
                            break
                    if gone:
                        marked = await s.execute(
                            update(BranchORM).where(BranchORM.id == branch_id,
                                                    BranchORM.prune_finished_at.is_(None))
                            .values(prune_finished_at=_now(), updated_at=BranchORM.updated_at)
                            .execution_options(synchronize_session=False))
                        finished.append(branch_id)
            logger.info("removed %d rows of closed draft %s on graph %s%s", removed, branch_id,
                        gid, "" if gone else "; carried on next pass")
            if gone and marked.rowcount:      # finished here (not by another worker), committed
                from backend.app.services.settings import signals
                signals.bump("drafts.changes_removed", graph_id=gid)
        return finished

    @staticmethod
    def _require_changes(branch: BranchORM) -> None:
        """:class:`DraftPruned` for a closed draft whose changes were removed
        (:meth:`prune_closed_drafts`): a read of them would find ``main`` alone, and say the draft
        changed nothing. Its record still reads."""
        if branch.pruned_at is not None:
            raise DraftPruned(branch.id, branch.pruned_at)

    async def set_frozen(self, *, graph_id: str, frozen: bool, expected_rev: int) -> Dict[str, object]:
        """Pause (``frozen``) or resume editing of a graph: every content write is refused while
        it is frozen (:meth:`_assert_writable`); reads, exports and projection go on.

        A compare-and-set on ``lifecycle_rev``, under the graph lock and the row FOR UPDATE (doc 15
        §7), so it waits for the writes in flight. A graph already in the asked state answers
        ``changed: False`` whatever ``expected_rev`` says, so a retried freeze is not a conflict;
        otherwise a stale ``expected_rev`` is :class:`VersionConflict`. A trashed or unknown graph
        is ``ValueError``. Not retried: a busy graph is :class:`LockBusy`, for the person to retry.
        A graph in any other state (one a later schema stores) is :class:`GraphNotWritable`, and one
        whose enablement has not finished is not frozen (:class:`ConcurrencyError`): its import
        commit still lands on main."""
        to = "frozen" if frozen else "live"
        async with self._session() as s:
            await self._lock_lifecycle(s, graph_id)
            await self._lock_graph(s, graph_id)
            g = (await self._bounded_lock(s, select(GraphORM).where(GraphORM.id == graph_id)
                 .with_for_update().execution_options(populate_existing=True),
                 f"graph {graph_id}")).scalar_one_or_none()
            if g is None or g.deleted_at is not None:
                raise ValueError(f"unknown graph {graph_id}")
            if g.lifecycle_state not in ("live", "frozen"):
                raise GraphNotWritable(g.lifecycle_state)
            if frozen:
                await self._assert_not_bootstrapping(s, graph_id)
            changed = g.lifecycle_state != to
            if changed:
                if g.lifecycle_rev != expected_rev:
                    raise VersionConflict("lifecycle", g.lifecycle_rev)
                g.lifecycle_state, g.lifecycle_rev, g.lifecycle_changed_at = to, g.lifecycle_rev + 1, _now()
            return {"graph_id": graph_id, "state": g.lifecycle_state, "rev": g.lifecycle_rev,
                    "changed": changed}

    async def preview_merge(self, *, graph_id: str, branch_id: str) -> Dict[str, object]:
        """Dry-run the publish merge: report conflicts + change counts without
        committing, so the UI can resolve before publishing."""
        async with self._session() as s:
            graph = await s.get(GraphORM, graph_id)
            draft = await s.get(BranchORM, branch_id)
            if graph is None or draft is None:
                raise ValueError("unknown graph/branch")
            main_id = await self._main_branch_id(s, graph_id)
            merged_state, conflicts, theirs = await self._compute_merge_bounded(
                s, graph_id, graph, draft, main_id, {}
            )
            return {
                "clean": not conflicts,
                "conflicts": conflicts,
                "changes": _delta_stats(net_delta(theirs, merged_state)),
            }

    async def revert_commit(
        self, *, graph_id: str, commit_id: str, actor: str, message: Optional[str] = None,
    ) -> str:
        """Apply the inverse of a published commit as a new ``revert`` commit on
        main (plan §17): restore every entity that commit touched to its
        pre-commit state. If a later commit also changed one of those entities the
        revert can't apply cleanly and raises :class:`MergeConflict`. Deleting a
        node on revert cascades to its incident edges, same as publish. A fork's
        Update from parent is not reverted (:class:`CrossesUpdate`)."""
        return await self._retry_seq(
            f"revert {commit_id}",
            lambda: self._revert_commit_once(
                graph_id=graph_id, commit_id=commit_id, actor=actor, message=message))

    async def _revert_commit_once(
        self, *, graph_id: str, commit_id: str, actor: str, message: Optional[str],
    ) -> str:
        """One attempt at :meth:`revert_commit`, under the graph lock."""
        async with self._session() as s:
            await self._lock_graph(s, graph_id)
            await self._assert_not_bootstrapping(s, graph_id)
            graph = await s.get(GraphORM, graph_id)
            if graph is None:
                raise ValueError(f"unknown graph {graph_id}")
            await self._assert_writable(s, graph_id)
            main_id = await self._main_branch_id(s, graph_id)
            target = await s.get(CommitORM, (graph_id, commit_id))
            if target is None or target.branch_id != main_id:
                raise ValueError("commit is not on this graph's main")
            if target.kind == "genesis":
                raise ValueError("cannot revert the genesis commit")
            if target.kind == "sync_parent":
                raise CrossesUpdate(graph_id, commit_id)

            k, head_seq = target.commit_seq, graph.main_head_commit_seq
            touched = await self._changed_in_window(s, graph_id, main_id, k - 1, k)
            # Bounded (O(touched)): read only the touched entities at the three points via the
            # index-backed _values_at (a fork's through its parent), not the O(history) _state_as_of.
            before = await self._values_at(s, graph_id, main_id, touched, k - 1)
            after = await self._values_at(s, graph_id, main_id, touched, k)
            cur = await self._values_at(s, graph_id, main_id, touched, head_seq)
            merged = {eid: before.get(eid) for eid in touched}   # restore (None ⇒ tombstone)
            theirs = {eid: cur.get(eid) for eid in touched}

            conflicts = [
                {"entity_id": eid, "path": [], "reason": "modified after the reverted commit"}
                for eid in sorted(touched)
                if content_hash(cur.get(eid)) != content_hash(after.get(eid))
            ]
            if conflicts:
                raise MergeConflict(conflicts)

            # Hydrate the live neighborhood for the in-dict cascade/integrity guards (sparse-safe).
            await self._hydrate_merge_neighborhood(s, graph_id, main_id, merged, theirs)
            self._cascade_incident_edges(merged)
            self._assert_referential_integrity(merged)

            deltas = net_delta(theirs, merged)
            if not deltas:
                return ""                              # nothing to undo

            new_seq = head_seq + 1
            main = await s.get(BranchORM, main_id)
            revert = CommitORM(
                graph_id=graph_id, branch_id=main_id, commit_seq=new_seq,
                parent_commit_id=main.head_commit_id, kind="revert",
                message=message or f"revert {commit_id}", actor=actor, **commit_provenance(actor),
            )
            s.add(revert)
            await s.flush()
            kind_by_entity = await self._kind_map_multi(s, await self._layer_pairs(
                s, graph_id, main_id, head_seq), entity_ids=[d.entity_id for d in deltas])
            kind_by_entity = self._resolve_delta_kinds(deltas, kind_by_entity)  # payload wins over stale head
            await self._write_deltas(s, graph_id, main_id, revert, deltas, kind_by_entity, actor)
            main.head_commit_id = revert.id
            graph.main_head_commit_seq = new_seq
            main_activity.note(s, graph, revert)
            revert.merkle_root = await self._commit_merkle(s, graph_id, main_id, revert, deltas)
            graph.updated_at = _now()
            revert.stats = _delta_stats(deltas)
            ps = await s.get(ProjectionStateORM, graph_id)
            if ps is not None:
                ps.target_commit_seq = new_seq
            return revert.id

    async def _restore_delta(self, s, graph, main_id, target):
        """Shared compute for restore-to-commit (write) and its preview (read):
        the net delta that returns main to its state at ``target``.

        ``touched`` = entities changed in ``(k, head]`` — everything after the
        target commit. Each returns to its value AT ``k`` (absent at k ⇒ None ⇒
        tombstone, so entities created later are deleted and entities deleted
        later are resurrected). Bounded O(touched) via ``_values_at`` (a fork's
        through its parent). The same hydrate → cascade →
        integrity guards as publish/revert run so the delta (and therefore the
        preview counts) is exactly what a restore will write. A fork is not restored
        to before its latest Update from parent (:meth:`_assert_within_base`)."""
        graph_id = graph.id
        await self._assert_within_base(s, graph, target)
        k, head_seq = target.commit_seq, graph.main_head_commit_seq
        touched = await self._changed_in_window(s, graph_id, main_id, k, head_seq)
        before = await self._values_at(s, graph_id, main_id, touched, k)
        cur = await self._values_at(s, graph_id, main_id, touched, head_seq)
        merged = {eid: before.get(eid) for eid in touched}   # restore (None ⇒ tombstone)
        theirs = {eid: cur.get(eid) for eid in touched}

        # Hydrate the live neighborhood for the in-dict cascade/integrity guards (sparse-safe).
        await self._hydrate_merge_neighborhood(s, graph_id, main_id, merged, theirs)
        self._cascade_incident_edges(merged)
        self._assert_referential_integrity(merged)
        return net_delta(theirs, merged)

    async def restore_to_commit(
        self, *, graph_id: str, commit_id: str, actor: str, message: Optional[str] = None,
    ) -> str:
        """Reset main to its state at ``commit_id`` as ONE new ``restore``
        commit — the point-in-time rollback counterpart of :meth:`revert_commit`
        (which inverts a single commit and conflicts when later commits touched
        the same entities). A restore overrides everything after the target by
        definition, so there is NO conflict path; history is never rewritten and
        the restore itself is revertable. Restoring to the genesis commit is the
        well-defined "empty the graph". Ontology rules are deliberately not
        applied (administrative path, same as revert — must be able to restore
        pre-ontology states)."""
        return await self._retry_seq(
            f"restore to {commit_id}",
            lambda: self._restore_to_commit_once(
                graph_id=graph_id, commit_id=commit_id, actor=actor, message=message))

    async def _restore_to_commit_once(
        self, *, graph_id: str, commit_id: str, actor: str, message: Optional[str],
    ) -> str:
        """One attempt at :meth:`restore_to_commit`, under the graph lock."""
        async with self._session() as s:
            await self._lock_graph(s, graph_id)
            await self._assert_not_bootstrapping(s, graph_id)
            graph = await s.get(GraphORM, graph_id)
            if graph is None:
                raise ValueError(f"unknown graph {graph_id}")
            await self._assert_writable(s, graph_id)
            main_id = await self._main_branch_id(s, graph_id)
            target = await s.get(CommitORM, (graph_id, commit_id))
            if target is None or target.branch_id != main_id:
                raise ValueError("commit is not on this graph's main")

            deltas = await self._restore_delta(s, graph, main_id, target)
            if not deltas:
                return ""                              # already at (or equal to) the target

            head_seq = graph.main_head_commit_seq
            new_seq = head_seq + 1
            main = await s.get(BranchORM, main_id)
            restore = CommitORM(
                graph_id=graph_id, branch_id=main_id, commit_seq=new_seq,
                parent_commit_id=main.head_commit_id, kind="restore",
                message=message or f"restore to {commit_id}", actor=actor, **commit_provenance(actor),
                source_commit_ids=[commit_id],         # provenance: the restore target
            )
            s.add(restore)
            await s.flush()
            kind_by_entity = await self._kind_map_multi(s, await self._layer_pairs(
                s, graph_id, main_id, head_seq), entity_ids=[d.entity_id for d in deltas])
            kind_by_entity = self._resolve_delta_kinds(deltas, kind_by_entity)  # payload wins over stale head
            await self._write_deltas(s, graph_id, main_id, restore, deltas, kind_by_entity, actor)
            main.head_commit_id = restore.id
            graph.main_head_commit_seq = new_seq
            main_activity.note(s, graph, restore)
            restore.merkle_root = await self._commit_merkle(s, graph_id, main_id, restore, deltas)
            graph.updated_at = _now()
            restore.stats = _delta_stats(deltas)
            ps = await s.get(ProjectionStateORM, graph_id)
            if ps is not None:
                ps.target_commit_seq = new_seq
            return restore.id

    # A preview is a synchronous web request, so it must not be allowed to materialize an
    # arbitrarily large delta: restoring a freshly-enabled 7M-entity graph back to genesis
    # touches every entity in it. Past this many touched entities we answer with the shape
    # of the change (how many revisions roll back) and say the item counts are approximate,
    # rather than dragging millions of payloads through the web tier to render a dialog.
    _RESTORE_PREVIEW_MAX_TOUCHED = 200_000

    async def restore_preview(
        self, *, graph_id: str, commit_id: str,
    ) -> Dict[str, object]:
        """What :meth:`restore_to_commit` would do — exact per-kind create/update/
        delete counts (same compute, same cascade guards, nothing written) plus
        how many later commits the restore rolls back. Bounded O(touched), and
        short-circuits to approximate counts above ``_RESTORE_PREVIEW_MAX_TOUCHED``."""
        async with self._session() as s:
            graph = await s.get(GraphORM, graph_id)
            if graph is None:
                raise ValueError(f"unknown graph {graph_id}")
            main_id = await self._main_branch_id(s, graph_id)
            target = await s.get(CommitORM, (graph_id, commit_id))
            if target is None or target.branch_id != main_id:
                raise ValueError("commit is not on this graph's main")
            await self._assert_within_base(s, graph, target)

            commits_undone = await s.scalar(
                select(func.count()).select_from(CommitORM).where(
                    CommitORM.graph_id == graph_id,
                    CommitORM.branch_id == main_id,
                    CommitORM.commit_seq > target.commit_seq,
                    CommitORM.commit_seq <= graph.main_head_commit_seq,
                )
            )
            touched_n = await self._count_changed_in_window(
                s, graph_id, main_id, target.commit_seq, graph.main_head_commit_seq)
            if touched_n > self._RESTORE_PREVIEW_MAX_TOUCHED:
                # Too big to price exactly without hurting the request. Be honest about it.
                return {"commitsUndone": int(commits_undone or 0),
                        "approximate": True, "touchedEstimate": int(touched_n),
                        "nodes": {"create": 0, "update": 0, "delete": 0},
                        "edges": {"create": 0, "update": 0, "delete": 0}}

            deltas = await self._restore_delta(s, graph, main_id, target)
            kind_by_entity = await self._kind_map_multi(s, await self._layer_pairs(
                s, graph_id, main_id, graph.main_head_commit_seq),
                entity_ids=[d.entity_id for d in deltas])
            kind_by_entity = self._resolve_delta_kinds(deltas, kind_by_entity)
            counts = {"nodes": {"create": 0, "update": 0, "delete": 0},
                      "edges": {"create": 0, "update": 0, "delete": 0}}
            for d in deltas:
                bucket = "edges" if kind_by_entity.get(d.entity_id) == "edge" else "nodes"
                counts[bucket][d.op] = counts[bucket].get(d.op, 0) + 1
            return {"commitsUndone": int(commits_undone or 0), "approximate": False,
                    "nodes": counts["nodes"], "edges": counts["edges"]}

    async def _count_changed_in_window(self, s, graph_id, branch_id, from_seq, to_seq) -> int:
        """How many entities commits in ``(from_seq, to_seq]`` touched — the size of the
        restore, WITHOUT materializing the id set (which for a restore-to-genesis on a
        freshly-enabled graph is every entity in it). A fork's ``main`` counts its parent's
        between its bases too, as :meth:`_changed_in_window` takes them."""
        total = 0
        for model in (NodeVersionORM, EdgeVersionORM):
            total += int(await s.scalar(
                select(func.count(func.distinct(model.entity_id))).where(
                    model.graph_id == graph_id, model.branch_id == branch_id,
                    model.commit_seq > from_seq, model.commit_seq <= to_seq,
                )
            ) or 0)
        parent = await self._parent_window(s, graph_id, branch_id, from_seq, to_seq)
        if parent is not None:
            total += await self._count_changed_in_window(s, *parent)
        return total

    async def _layer_pairs(self, s, graph_id: str, branch_id: str, seq: int) -> List[Tuple[str, str]]:
        """The ``(graph, branch)`` head sets a read of ``branch_id`` at ``seq`` composes
        (:meth:`_layers`): what an entity's kind is told from — for a fork's ``main``, its parent's
        too, where an entity the fork never wrote has its only rows."""
        return [(g, b) for g, b, _at in await self._layers(s, graph_id, branch_id, seq)]

    @staticmethod
    async def _assert_within_base(s, graph: GraphORM, target: CommitORM) -> None:
        """A fork is restored only to a commit since its latest Update from parent (its latest
        ``fork_bases`` row): before it, the fork read another parent commit, which no commit of its
        own can bring back (:class:`CrossesUpdate`)."""
        if not graph.fork_parent_graph_id:
            return
        latest = await s.scalar(select(func.max(ForkBaseORM.fork_seq)).where(
            ForkBaseORM.fork_graph_id == graph.id,
            ForkBaseORM.fork_seq <= graph.main_head_commit_seq))
        if latest is not None and target.commit_seq < latest:
            raise CrossesUpdate(graph.id, target.id)

    # ------------------------------------------------------------------ #
    # Forking + pull requests (copy-on-write — plan §8, §12.5)            #
    # ------------------------------------------------------------------ #
    @staticmethod
    async def _forks_allowed(s, parent: GraphORM) -> int:
        """How many live forks ``parent`` may have (``forks.maxPerGraph``): its graph's value (a
        fork's, its root's), else its workspace's, else the platform's, as this process last read
        them. Its callers refresh them before they lock."""
        from backend.app.services.settings import effective

        root = parent
        while root.fork_parent_graph_id:
            above = await s.get(GraphORM, root.fork_parent_graph_id)
            if above is None:
                break
            root = above
        return effective.value("forks.maxPerGraph", workspace_id=parent.workspace_id,
                               graph_id=root.data_source_id)

    async def _fork_slot(self, s, parent_graph_id: str) -> Optional[GraphORM]:
        """The live parent a new fork may read, or None when it is missing or trashed. Its row
        is read FOR KEY SHARE, so a purge being queued (FOR UPDATE) finishes first and is seen,
        or waits and counts the fork. At most :meth:`_forks_allowed` live forks
        (:class:`ForkLimit`); the caller holds the parent's graph lock, so the count and the
        insert are one step."""
        parent = (await self._bounded_lock(s, select(GraphORM).where(
            GraphORM.id == parent_graph_id).with_for_update(read=True, key_share=True)
            .execution_options(populate_existing=True), f"graph {parent_graph_id}")
        ).scalar_one_or_none()
        if parent is None or parent.deleted_at is not None:
            return None
        live_forks = await s.scalar(select(func.count()).select_from(GraphORM).where(
            GraphORM.fork_parent_graph_id == parent_graph_id, GraphORM.deleted_at.is_(None)))
        limit = await self._forks_allowed(s, parent)
        if live_forks >= limit:
            raise ForkLimit(limit)
        return parent

    async def fork_preflight(self, *, parent_graph_id: str, workspace_id: str) -> None:
        """What :meth:`fork_graph` would refuse, read without its locks, so a route refuses before
        it writes anything of its own: a parent that is missing, trashed or in another workspace
        (``ValueError``), one whose editing is paused (:class:`GraphNotWritable`), or one at its
        fork cap (:class:`ForkLimit`). fork_graph checks all of it again under the parent's lock."""
        from backend.app.services.settings import effective

        await effective.refresh()
        async with self._session() as s:
            parent = await s.get(GraphORM, parent_graph_id)
            if parent is None or parent.deleted_at is not None or parent.workspace_id != workspace_id:
                raise ValueError(f"unknown parent graph {parent_graph_id}")
            if parent.lifecycle_state != "live":
                raise GraphNotWritable(parent.lifecycle_state)
            live_forks = await s.scalar(select(func.count()).select_from(GraphORM).where(
                GraphORM.fork_parent_graph_id == parent_graph_id, GraphORM.deleted_at.is_(None)))
            limit = await self._forks_allowed(s, parent)
            if live_forks >= limit:
                raise ForkLimit(limit)

    async def fork_graph(
        self,
        *,
        parent_graph_id: str,
        workspace_id: str,
        actor: str,
        tenant_id: Optional[str] = None,
        data_source_id: Optional[str] = None,
    ) -> Dict[str, object]:
        """Copy-on-write fork: a new graph whose ``main`` inherits the parent's
        state at its current head **without copying any rows**.  Divergence accrues
        only as the fork's own commits; reads compose parent@fork_base + own (plan
        §8 cross-team flow).

        ``data_source_id`` is the fork's data source, the ``dsfork_…`` id of the row the route
        made for it; one is minted when it is left out.

        At most ``forks.maxPerGraph`` live forks per parent (:class:`ForkLimit`), and none of a
        trashed parent (:meth:`_fork_slot`)."""
        from backend.app.services.settings import effective

        if data_source_id is not None and not data_source_id.startswith("dsfork_"):
            raise ValueError(f"a fork's data source id starts with dsfork_, not {data_source_id!r}")
        await effective.refresh()                   # before the lock: the fork cap is read under it
        async with self._session() as s:
            await self._lock_graph(s, parent_graph_id)
            parent = await self._fork_slot(s, parent_graph_id)
            # Read under the lock a move takes: a parent moved out of the workspace since the
            # route found it is not forked into the old one.
            if parent is None or parent.workspace_id != workspace_id:
                raise ValueError(f"unknown parent graph {parent_graph_id}")
            await self._assert_writable(s, parent_graph_id)    # only a live graph is forked
            base_seq = parent.main_head_commit_seq
            parent_main = await self._main_branch_id(s, parent_graph_id)
            fork = GraphORM(
                data_source_id=data_source_id or prefixed_id("dsfork"),
                workspace_id=workspace_id,
                tenant_id=tenant_id,
                kind=parent.kind,
                base_ontology_id=parent.base_ontology_id,
                base_ontology_version_id=parent.base_ontology_version_id,
                fork_parent_graph_id=parent_graph_id,
                fork_base_commit_seq=base_seq,
                main_head_commit_seq=base_seq,
                created_by=actor,
            )
            s.add(fork)
            await s.flush()
            s.add(ForkBaseORM(fork_graph_id=fork.id, fork_seq=base_seq, parent_seq=base_seq,
                              created_by=actor))
            main = BranchORM(graph_id=fork.id, kind="main", name="main", visibility="public",
                             created_by=actor)
            s.add(main)
            await s.flush()
            # Fork-point commit carries the root the parent stored at its head (none when the
            # parent is a fork itself); no version rows.
            parent_head = await s.get(BranchORM, parent_main)
            stored = await s.scalar(select(CommitORM.merkle_root).where(
                CommitORM.graph_id == parent_graph_id, CommitORM.id == parent_head.head_commit_id))
            fork_point = CommitORM(
                graph_id=fork.id, branch_id=main.id, commit_seq=base_seq,
                kind="genesis", message=f"fork of {parent_graph_id}@{base_seq}",
                actor=actor, **commit_provenance(actor), source_branch_id=parent_main, merkle_root=stored, stats={},
            )
            s.add(fork_point)
            await s.flush()                      # materialise fork_point.id before linking
            main.head_commit_id = fork_point.id
            # A fork has no FalkorDB copy: it reads through its root's store, its patch set over
            # it. Its row names no key, as every graph has one (the watermark reads its root's).
            s.add(ProjectionStateORM(graph_id=fork.id, projected_commit_seq=0,
                                     target_commit_seq=base_seq, owns_falkor_graph=False))
            return {
                "graph_id": fork.id,
                "data_source_id": fork.data_source_id,
                "main_branch_id": main.id,
                "fork_base_commit_seq": base_seq,
            }

    async def open_pr(
        self, *, source_graph_id: str, actor: str, title: Optional[str] = None,
        description: Optional[str] = None, reviewers: Optional[Sequence[str]] = None,
    ) -> str:
        """Open a PR from a fork's ``main`` back to its parent's ``main``,
        recording the current mergeability/conflict set (plan §12.5).

        ``reviewers`` makes approval a merge precondition: every listed reviewer
        must :meth:`approve_pr` before the PR can merge (plan §17 #5). A service account is never
        a reviewer (:class:`PersonRequired`)."""
        if any(is_service_account(r) for r in reviewers or ()):
            raise PersonRequired("a service account cannot review a PR: name a person")
        async with self._session() as s:
            # FOR KEY SHARE (15 §8): a delete_fork holding the row sees this PR, or we see its
            # tombstone; the fork's own publishes do not wait.
            fork = (await self._bounded_lock(s, select(GraphORM).where(
                GraphORM.id == source_graph_id).with_for_update(read=True, key_share=True),
                f"graph {source_graph_id}")).scalar_one_or_none()
            if fork is None or fork.deleted_at is not None or not fork.fork_parent_graph_id:
                raise ValueError("source graph is not a fork")
            fork_main = await self._main_branch_id(s, source_graph_id)
            await self._assert_no_live_pr(s, fork_main)
            revs = list(dict.fromkeys(reviewers or []))      # dedup, keep order
            # No conflicts to record: a fork settles them with Update from parent before it merges.
            pr = MergeRequestORM(
                graph_id=source_graph_id,
                source_branch_id=fork_main,
                target_graph_id=fork.fork_parent_graph_id,
                target_branch="main",
                base_commit_seq=fork.fork_base_commit_seq,
                status="mergeable",
                title=(title or None),
                description=(description or None),
                reviewers=revs or None,
                approval_status="pending" if revs else None,
                actor=actor,
            )
            s.add(pr)
            await s.flush()
            if revs:
                await self._set_requests(s, pr, users=revs, actor=actor)
            return pr.id

    @staticmethod
    def _assert_minted_fork(g: GraphORM) -> None:
        """Only a fork :meth:`fork_graph` minted (its ``dsfork_`` id) is trashed and restored on
        its own; any other graph goes with its data source (:class:`NotAFork`)."""
        if not g.fork_parent_graph_id or not (g.data_source_id or "").startswith("dsfork_"):
            raise NotAFork(g.id)

    async def delete_fork(self, *, graph_id: str, workspace_id: str, actor: str) -> str:
        """Move a fork to the trash; returns its parent's id. Its drafts and pull requests are
        kept, and it can be restored (:meth:`restore_fork`) until a purge of it is queued: by
        the reaper once ``trash.restoreDays`` have passed, or by its parent's purge, which
        takes it along. Refused while its pull request into the parent is live
        (:class:`PullRequestExists`) or forks of its own are (:class:`LiveForks`). The row is
        held FOR UPDATE, so an open_pr or fork_graph on it (FOR KEY SHARE) is seen or sees us."""
        async with self._session() as s:
            fork = (await self._bounded_lock(s, select(GraphORM).where(
                GraphORM.id == graph_id, GraphORM.workspace_id == workspace_id)
                .with_for_update(), f"graph {graph_id}")).scalar_one_or_none()
            if fork is None or fork.deleted_at is not None:
                raise ValueError("graph not found in workspace")
            self._assert_minted_fork(fork)
            await self._assert_no_live_pr(s, await self._main_branch_id(s, graph_id))
            live = await s.scalar(select(func.count()).select_from(GraphORM).where(
                GraphORM.fork_parent_graph_id == graph_id, GraphORM.deleted_at.is_(None)))
            if live:
                raise LiveForks(graph_id, live)
            fork.deleted_at, fork.deleted_by = _now(), actor
            return fork.fork_parent_graph_id

    async def restore_fork(self, *, graph_id: str, workspace_id: str) -> Optional[str]:
        """Bring a trashed fork back; returns its parent's id, or None when it was not trashed.
        Refused once a purge of it exists (:class:`ForkNotRestorable` ``purging``), while its
        parent is missing or trashed (``parent_deleted``), and at the parent's fork cap
        (:class:`ForkLimit`), counted under the parent's graph lock as fork_graph counts."""
        from backend.app.services.settings import effective

        await effective.refresh()                   # before the lock: the fork cap is read under it
        async with self._session() as s:
            f = await s.get(GraphORM, graph_id)
            if f is None or f.workspace_id != workspace_id:
                raise ValueError("graph not found in workspace")
            self._assert_minted_fork(f)
            if f.deleted_at is None:
                return None
            parent_id = f.fork_parent_graph_id
            await self._lock_graph(s, parent_id)
            if await self._fork_slot(s, parent_id) is None:
                raise ForkNotRestorable(graph_id, "parent_deleted")
            f = (await self._bounded_lock(s, select(GraphORM).where(GraphORM.id == graph_id)
                 .with_for_update().execution_options(populate_existing=True),
                 f"graph {graph_id}")).scalar_one_or_none()
            if f is None or f.workspace_id != workspace_id:
                raise ValueError("graph not found in workspace")
            if f.deleted_at is None:
                return None
            if await s.scalar(select(JobORM.id).where(JobORM.job_type == PURGE_JOB_TYPE,
                                                      JobORM.graph_id == graph_id).limit(1)):
                raise ForkNotRestorable(graph_id, "purging")
            f.deleted_at = f.deleted_by = None
            return parent_id

    async def list_forks(self, *, graph_id: str, workspace_id: str, limit: int) -> List[dict]:
        """A graph's direct forks, newest first, live and trashed: when a trashed one was
        deleted and by whom, whether its purge is queued (no undo then), and when its undo
        window (``trash.restoreDays``, its workspace's) ends. A live one says how far it is from
        this graph (:meth:`_fork_distance`)."""
        from backend.app.services.settings import effective

        restore_days = await effective.value_of("trash.restoreDays", workspace_id=workspace_id)
        purging = select(JobORM.id).where(JobORM.job_type == PURGE_JOB_TYPE,
                                          JobORM.graph_id == GraphORM.id).exists()
        async with self._session() as s:
            rows = (await s.execute(
                select(GraphORM, purging.label("purging")).where(
                    GraphORM.fork_parent_graph_id == graph_id,
                    GraphORM.workspace_id == workspace_id)
                .order_by(GraphORM.created_at.desc(), GraphORM.id.desc()).limit(limit))).all()
            distance = {g.id: await self._fork_distance(s, g) for g, _p in rows
                        if g.deleted_at is None}
        return [{
            **self._graph_meta(g), "deleted_at": g.deleted_at, "deleted_by": g.deleted_by,
            "purging": bool(p),
            "purge_after": (datetime.fromisoformat(g.deleted_at)
                            + timedelta(days=restore_days)).isoformat()
            if g.deleted_at else None,
            **distance.get(g.id, dict.fromkeys(_FORK_DISTANCE)),
        } for g, p in rows]

    async def _fork_distance(self, s, fork: GraphORM) -> Dict[str, object]:
        """How far a fork is from its parent: ``ahead``, the entities it changed since its last
        merged review, or its fork point (:meth:`_fork_merge_base`); ``behind``, those its parent
        changed that it has not taken in — the parent's window since the base the fork agrees with
        (:meth:`_fork_agreed_base`); ``update_recommended`` for what Update from parent can fix: when
        that reaches ``config.FORK_REWIND_WARN``, or when the fork's reads are past the ceiling,
        which ``reads_from`` says (``overlay`` | ``postgres``, as :meth:`fork_reads_from`), and
        taking the parent's changes in would bring it back under: a fork of the root whose own
        changes alone fit (an update moves its base, past its own merged reviews too). A fork of a
        fork reads its parent's own history up to its base, which taking in more of it can only
        grow. Each count stops at the ceiling, ``config.FORK_REWIND_MAX`` (``counts_capped``)."""
        cap = config.FORK_REWIND_MAX
        main_id = await self._main_branch_id(s, fork.id)
        head = fork.main_head_commit_seq
        ahead = await self._own_change_count(
            s, fork.id, main_id, await self._fork_merge_base(s, fork), head, cap)
        parent = await s.get(GraphORM, fork.fork_parent_graph_id)
        parent_main = await self._main_branch_id(s, parent.id)
        agreed, read = await self._fork_agreed_base(s, fork, head), await fork_base_at(s, fork, head)
        behind = await self._window_count(
            s, parent.id, parent_main, agreed, parent.main_head_commit_seq, cap)
        n = await self._fork_candidates(s, fork, main_id, cap)
        past = n > cap
        # Of a fork of the root, what its reads overlay beyond its own changes is its parent's window
        # since the base it reads: ``behind``, unless that is below the base it agrees with.
        overlaid = behind if read == agreed else await self._window_count(
            s, parent.id, parent_main, read, parent.main_head_commit_seq, cap)
        fixable = past and parent.fork_parent_graph_id is None and n - overlaid <= cap
        return {"ahead": min(ahead, cap), "behind": min(behind, cap),
                "update_recommended": fixable or behind >= config.FORK_REWIND_WARN,
                "reads_from": "postgres" if past else "overlay",
                "counts_capped": ahead > cap or behind > cap}

    async def _window_count(self, s, graph_id: str, branch_id: str, lo: int, hi: int,
                            cap: int) -> int:
        """:meth:`_count_changed_in_window`, each graph's count stopping past ``cap``."""
        n = await self._own_change_count(s, graph_id, branch_id, lo, hi, cap)
        parent = await self._parent_window(s, graph_id, branch_id, lo, hi)
        return n + (await self._window_count(s, *parent, cap) if parent is not None else 0)

    async def update_fork_from_parent(
        self, *, fork_graph_id: str, actor: str,
        resolutions: Optional[Mapping[str, Optional[dict]]] = None,
        parent_seq: Optional[int] = None, parent_label: Optional[str] = None,
        containment_edge_types: Sequence[str] = (), ontology_rules: Optional[OntologyRules] = None,
    ) -> Dict[str, object]:
        """Take a fork's parent's changes into it ("Update from parent"): the parent's ``main`` from
        the seq the fork agrees with at its head (``B``, :meth:`_fork_agreed_base`: the base it reads
        there, past the squashes of its own reviews that landed right after it) to its head (``P``,
        read once; ``parent_seq`` pins it, as a queued update does). Returns ``{commit_id,
        parent_seq, wrote, up_to_date}``: at ``P`` already, nothing is written, ``commit_id`` is
        None and ``parent_seq`` is ``B`` — unless the fork reads its parent from below ``B``: then
        the commit moves its base to ``B``, with no rows.

        What only the parent changed shows through once the base moves. What the fork has rows of
        and the parent changed in ``(B, P]`` goes through the 3-way merge — base the parent at
        ``B``, ours the fork at its head, theirs the parent at ``P`` — and fields both changed,
        differently, are :class:`ForkUpdateConflicts`, which ``resolutions`` (``{entity_id: payload |
        None}``) settle field by field, as a pull's are — those and nothing else: a resolution for
        an entity in no conflict is :class:`ResolutionsWithoutConflict`. A node the parent deleted
        in the window takes the fork's own edges on it with it, and an edge the parent drew or
        pointed in it at a node the fork deleted is deleted on the fork. What is written is what
        the fork would read otherwise once its base moves: merged and resolved values, and those
        deletions. It faces the gate every write does (:meth:`_enforce_written`), by the fork's
        ontology (``ontology_rules``, ``containment_edge_types``). What the update would leave the
        fork holding that breaks its hierarchy between what each side did — a duplicate, a second
        parent, a loop, a node left outside the parent its type needs (:meth:`_broken_structure`)
        — is a conflict too, of kind ``structure`` and whole-entity, on the entity the update brings
        in, and settled as the others are.

        One ``sync_parent`` commit on the fork's ``main`` — written with no rows too, so history
        shows the update — and the base the fork reads from it on, ``(that commit's seq, P)`` in
        ``fork_bases``, in one transaction; a read before the commit keeps the base before it.
        Drafts on the fork are behind then, and take it with Pull latest. ``parent_label`` names
        the parent in the commit's message (its data source's label; its graph id when None)."""
        return await self._retry_seq(
            f"update {fork_graph_id} from its parent",
            lambda: self._update_fork_once(
                fork_graph_id=fork_graph_id, actor=actor, resolutions=dict(resolutions or {}),
                parent_seq=parent_seq, parent_label=parent_label,
                containment_edge_types=containment_edge_types, ontology_rules=ontology_rules))

    async def fork_update_size(self, *, fork_graph_id: str,
                               containment_edge_types: Sequence[str] = ()) -> Dict[str, object]:
        """What :meth:`update_fork_from_parent` would take now, counted in SQL without running it:
        ``{changes, parent_seq, up_to_date}`` — the entities it would merge, the edges its
        cascades may delete and those its hierarchy check judges (each query counted no further
        than ``SYNC_PUBLISH_MAX_CHANGES + 1``), and the parent's head it would update to. What the
        route sizes an update by, to run it in the request or queue it as a job pinned to
        ``parent_seq``."""
        cap = config.SYNC_PUBLISH_MAX_CHANGES
        async with self._session() as s:
            fork, parent = await self._fork_and_parent(s, fork_graph_id)
            fork_main = await self._main_branch_id(s, fork.id)
            base = await self._fork_agreed_base(s, fork, fork.main_head_commit_seq)
            to = parent.main_head_commit_seq
            if to <= base:
                return {"changes": 0, "parent_seq": base,
                        "up_to_date": await fork_base_at(s, fork, fork.main_head_commit_seq) >= base}
            window = await self._window_chain(
                s, parent.id, await self._main_branch_id(s, parent.id), base, to)
            changes = 0
            for stmt in [*self._both_queries(fork.id, fork_main, window),
                         *self._cascade_queries(fork.id, fork_main, window),
                         *self._structure_queries(fork.id, fork_main, window,
                                                  containment_edge_types)]:
                changes += int(await s.scalar(select(func.count()).select_from(
                    stmt.distinct().limit(cap + 1).subquery())) or 0)
            return {"changes": changes, "parent_seq": to, "up_to_date": False}

    @staticmethod
    async def _fork_and_parent(s, fork_graph_id: str) -> Tuple[GraphORM, GraphORM]:
        """A live fork and its parent, for Update from parent: an unknown or trashed graph, or a
        parent gone, is ``ValueError``; a graph with no parent, :class:`NotAFork`."""
        fork = await s.get(GraphORM, fork_graph_id)
        if fork is None or fork.deleted_at is not None:
            raise ValueError(f"unknown graph {fork_graph_id}")
        if not fork.fork_parent_graph_id:
            raise NotAFork(fork_graph_id, f"graph {fork_graph_id} is not a fork: it has no parent "
                                          "to update from")
        parent = await s.get(GraphORM, fork.fork_parent_graph_id)
        if parent is None:
            raise ValueError(f"the graph fork {fork.id} was forked from is gone")
        return fork, parent

    async def _update_fork_once(
        self, *, fork_graph_id: str, actor: str, resolutions: Dict[str, Optional[dict]],
        parent_seq: Optional[int], parent_label: Optional[str],
        containment_edge_types: Sequence[str], ontology_rules: Optional[OntologyRules],
    ) -> Dict[str, object]:
        """One attempt at :meth:`update_fork_from_parent`, under the fork's graph lock."""
        async with self._session() as s:
            # The fork's lock only. What an update reads of the parent are its rows at seqs up to P,
            # and those never change once P is the parent's head: it waits on no publish of the
            # parent, and a large update holds none up. A path that holds both graphs' locks takes
            # the parent's first.
            await self._lock_graph(s, fork_graph_id)
            fork, parent = await self._fork_and_parent(s, fork_graph_id)
            await self._assert_writable(s, fork.id)
            fork_main = await self._main_branch_id(s, fork.id)
            parent_main = await self._main_branch_id(s, parent.id)
            head = fork.main_head_commit_seq
            base = await self._fork_agreed_base(s, fork, head)
            to = parent.main_head_commit_seq if parent_seq is None else parent_seq
            if to <= base:
                if await fork_base_at(s, fork, head) >= base:
                    if resolutions:
                        raise ResolutionsWithoutConflict(resolutions)
                    return {"commit_id": None, "parent_seq": base, "wrote": 0, "up_to_date": True}
                # Nothing of the parent's to take, but the fork reads it from before the squashes
                # of its own reviews, which its reads then count twice: only the base moves, to the
                # one it agrees with — a commit with no rows.
                to = base
            new_seq = head + 1
            # The base the fork reads from the update's commit on, first: a read at ``new_seq`` in
            # this transaction is then the fork as the update leaves it, before it writes a row.
            s.add(ForkBaseORM(fork_graph_id=fork.id, fork_seq=new_seq, parent_seq=to,
                              created_by=actor))
            await s.flush()
            window = await self._window_chain(s, parent.id, parent_main, base, to)
            changed = await self._ids_of(s, self._both_queries(fork.id, fork_main, window))
            was = await self._values_at(s, parent.id, parent_main, changed, base)
            ours = await self._values_at(s, fork.id, fork_main, changed, head)
            theirs = await self._values_at(s, parent.id, parent_main, changed, to)
            set_fields = frozenset(config.SET_FIELDS)
            merged: Dict[str, Optional[dict]] = {}
            conflicts: List[dict] = []
            settled: set = set()
            for eid in sorted(changed):
                out = three_way_merge(was.get(eid), ours.get(eid), theirs.get(eid), set_fields)
                if out.conflicts and eid in resolutions:
                    merged[eid] = _settle_conflicts(
                        out.merged, _normalize_resolution(resolutions[eid]), out.conflicts)
                    settled.add(eid)
                    continue
                merged[eid] = out.merged
                conflicts += [{"entity_id": eid, "path": list(c.path), "base": c.base,
                               "ours": c.ours, "theirs": c.theirs, "kind": c.kind}
                              for c in out.conflicts]
            if conflicts:
                raise ForkUpdateConflicts(conflicts, {
                    eid: ours.get(eid) for eid in sorted({c["entity_id"] for c in conflicts})})
            view = _collapse_empty_payloads(merged)
            await self._sync_neighborhood(s, fork.id, fork_main, window, view, new_seq)
            self._cascade_incident_edges(view)
            # Judged against the fork as the update leaves it: its head is the update's seq for what
            # this transaction reads from here on — its base moved, before a row is written.
            fork.main_head_commit_seq = new_seq
            after = await self._values_at(s, fork.id, fork_main, list(view), new_seq)
            # A resolution's own value is the gate's to judge, below; the rest is the update's.
            broken = [v for v in await self._broken_structure(
                s, fork, fork_main, head, window, view, after, containment_edge_types, ontology_rules)
                if v["entity_id"] not in settled]
            blamed = sorted({v["entity_id"] for v in broken})
            if set(resolutions) - settled - set(blamed):
                raise ResolutionsWithoutConflict(set(resolutions) - settled - set(blamed))
            unsettled = [eid for eid in blamed if eid not in resolutions]
            if unsettled:
                raise ForkUpdateConflicts(*await self._structure_conflicts(
                    s, broken, unsettled, (parent.id, parent_main, base), (fork.id, fork_main, head),
                    (parent.id, parent_main, to)))
            if blamed:
                view.update({eid: _normalize_resolution(resolutions[eid]) for eid in blamed})
                await self._sync_neighborhood(s, fork.id, fork_main, window, view, new_seq)
                self._cascade_incident_edges(view)
                after = await self._values_at(s, fork.id, fork_main, list(view), new_seq)
            self._assert_referential_integrity(view)
            deltas = net_delta({eid: after.get(eid) for eid in view}, view)

            kind_by_entity: Dict[str, str] = {}
            if deltas:
                kind_by_entity = self._resolve_delta_kinds(deltas, await self._kind_map_multi(
                    s, [(g, b) for g, b, _at in await self._layers(s, fork.id, fork_main, new_seq)],
                    entity_ids=[d.entity_id for d in deltas]))
                await self._enforce_written(
                    s, fork.id, fork_main, {d.entity_id: d.payload for d in deltas}, after,
                    kind_by_entity, containment_edge_types=containment_edge_types,
                    ontology_rules=ontology_rules, strict=fork.ontology_enforcement == "strict",
                    known=view)
            main = await s.get(BranchORM, fork_main)
            commit = CommitORM(
                graph_id=fork.id, branch_id=fork_main, commit_seq=new_seq,
                parent_commit_id=main.head_commit_id, kind="sync_parent",
                message=f"Update from {parent_label or parent.id}@{to}", actor=actor, **commit_provenance(actor),
                source_branch_id=parent_main,
            )
            s.add(commit)
            await s.flush()
            if deltas:
                await self._write_deltas(s, fork.id, fork_main, commit, deltas, kind_by_entity, actor)
            main.head_commit_id = commit.id
            fork.main_head_commit_seq = new_seq
            fork.updated_at = _now()
            commit.merkle_root = await self._commit_merkle(s, fork.id, fork_main, commit, deltas)
            # ``rebased``, as a pull's: what the update rewrote of the fork's own (_approvals).
            written = _delta_stats(deltas)
            commit.stats = {**written, "rebased": dict(written), "from_seq": base, "to_seq": to}
            ps = await s.get(ProjectionStateORM, fork.id)
            if ps is not None:
                ps.target_commit_seq = new_seq
            return {"commit_id": commit.id, "parent_seq": to, "wrote": len(deltas),
                    "up_to_date": False}

    async def _fork_agreed_base(self, s, fork: GraphORM, seq: int) -> int:
        """The seq of its parent's ``main`` a fork agrees with at ``seq``: the base it reads there
        (:func:`fork_base_at`), and past it each squash of one of its own reviews (of its head at
        ``seq`` or before) that landed right after it. Such a review merged up to date, so its squash
        wrote the fork's own values: the fork has them already, and reads the parent the same at
        either seq. What Update from parent merges from — so the fork's own merged changes are not
        its parent's for it to take, nor a conflict with what it changed since — and what a merge
        is up to date against."""
        base = await fork_base_at(s, fork, seq)
        landed = (await s.execute(
            select(CommitORM.commit_seq)
            .join(MergeRequestORM, and_(MergeRequestORM.target_graph_id == CommitORM.graph_id,
                                        MergeRequestORM.resulting_commit_id == CommitORM.id))
            .where(MergeRequestORM.graph_id == fork.id,
                   MergeRequestORM.target_graph_id == fork.fork_parent_graph_id,
                   MergeRequestORM.status == "merged", MergeRequestORM.merged_source_seq <= seq,
                   CommitORM.graph_id == fork.fork_parent_graph_id, CommitORM.commit_seq > base)
            .order_by(CommitORM.commit_seq))).scalars().all()
        for at in landed:
            if at != base + 1:
                break
            base = at
        return base

    async def _window_chain(self, s, graph_id: str, branch_id: str, lo: int,
                            hi: int) -> List[Tuple[str, str, int, int]]:
        """The windows :meth:`_changed_in_window` reads, as ``(graph, branch, lo, hi)``: the branch's
        own, then up each fork above it (:meth:`_parent_window`) — for a query that joins a
        window to other rows in SQL."""
        chain = [(graph_id, branch_id, lo, hi)]
        while (up := await self._parent_window(s, *chain[-1])) is not None:
            chain.append(up)
        return chain

    @staticmethod
    def _both_queries(fork_id: str, fork_main: str, window) -> list:
        """Of the entities a fork's parent changed in ``window`` (:meth:`_window_chain`), those the
        fork has rows of (a head on its ``main``): what Update from parent merges, as a query a
        table and window, joined in SQL — never the window's ids in this process."""
        mine = select(EntityHeadORM.entity_id).where(
            EntityHeadORM.graph_id == fork_id, EntityHeadORM.branch_id == fork_main)
        return [select(model.entity_id).where(
                    model.graph_id == gid, model.branch_id == bid, model.commit_seq > lo,
                    model.commit_seq <= hi, model.entity_id.in_(mine))
                for gid, bid, lo, hi in window for model in (NodeVersionORM, EdgeVersionORM)]

    @staticmethod
    def _cascade_queries(fork_id: str, fork_main: str, window) -> list:
        """The edges Update from parent may have to delete on the fork, as queries: the fork's own
        edges on a node its parent deleted in ``window`` (:meth:`_window_chain`), and the parent's
        edges written in it — drawn, or pointed elsewhere — at a node the fork deleted. More than
        that, at times: whether one is left on a node gone is told from what the fork reads after
        the update (:meth:`_sync_neighborhood`)."""
        ev, nv = EdgeVersionORM, NodeVersionORM
        gone = select(EntityHeadORM.entity_id).where(
            EntityHeadORM.graph_id == fork_id, EntityHeadORM.branch_id == fork_main,
            EntityHeadORM.is_tombstone.is_(True))
        queries = []
        for gid, bid, lo, hi in window:
            deleted = select(nv.entity_id).where(
                nv.graph_id == gid, nv.branch_id == bid, nv.commit_seq > lo, nv.commit_seq <= hi,
                nv.op == "delete")
            for end in (ev.source_entity_id, ev.target_entity_id):
                queries.append(select(ev.entity_id).where(
                    ev.graph_id == fork_id, ev.branch_id == fork_main, end.in_(deleted)))
                queries.append(select(ev.entity_id).where(
                    ev.graph_id == gid, ev.branch_id == bid, ev.commit_seq > lo,
                    ev.commit_seq <= hi, ev.op != "delete", end.in_(gone)))
        return queries

    @staticmethod
    def _structure_queries(fork_id: str, fork_main: str, window,
                           containment_edge_types: Sequence[str]) -> list:
        """The parent's edges that may break a fork's hierarchy once Update from parent moves its
        base, as queries: those drawn, or pointed elsewhere, in ``window`` (:meth:`_window_chain`)
        that the fork has no rows of (they show through) — into a node an edge of the fork's own
        points at (a duplicate of it, or a second parent beside it), and, while the fork has a live
        containment link of its own, every containment link among them: a loop runs through one of
        the fork's links and one of the parent's new ones, however far apart. More than that, at
        times: which of them the fork reads new or re-pointed is told from what it reads
        (:meth:`_broken_structure`)."""
        ev, own = EdgeVersionORM, aliased(EdgeVersionORM)
        cset = sorted({t.upper() for t in containment_edge_types or ()})

        def contained(m):
            return or_(func.upper(m.edge_type).in_(cset), m.edge_type.is_(None))

        # An anti-join on the heads' key: a NOT IN over a large fork's heads is no hashed plan.
        mine = select(EntityHeadORM.entity_id).where(
            EntityHeadORM.graph_id == fork_id, EntityHeadORM.branch_id == fork_main,
            EntityHeadORM.entity_id == ev.entity_id).exists()
        ends = select(own.target_entity_id).where(own.graph_id == fork_id, own.branch_id == fork_main)
        linked = select(own.entity_id).where(own.graph_id == fork_id, own.branch_id == fork_main,
                                             own.op != "delete", contained(own)).exists()
        queries = []
        for gid, bid, lo, hi in window:
            drawn = select(ev.entity_id).where(
                ev.graph_id == gid, ev.branch_id == bid, ev.commit_seq > lo, ev.commit_seq <= hi,
                ev.op != "delete", ~mine)
            queries.append(drawn.where(ev.target_entity_id.in_(ends)))
            if cset:
                queries.append(drawn.where(contained(ev), linked))
        return queries

    async def _broken_structure(
        self, s, fork: GraphORM, fork_main: str, head: int, window,
        view: Dict[str, Optional[dict]], after: Mapping[str, Optional[dict]],
        containment_edge_types: Sequence[str], ontology_rules: Optional[OntologyRules],
    ) -> List[dict]:
        """What Update from parent would leave a fork holding that breaks its hierarchy where
        neither side did alone, as the gate words it: a duplicate, a second parent or a loop between
        an edge the update brings in — the parent's, new or re-pointed against what the fork read at
        ``head``, shown through (:meth:`_structure_queries`) or merged (in ``view``) — and the
        fork's own (:meth:`_validate_edge_integrity`); and under strict enforcement, a node left
        outside every parent its type needs (:meth:`_parentless_violations`, of ``view`` against
        ``after``: what the fork reads once its base moves). Judged against the fork as the update
        leaves it: the caller has made its head the update's seq in ``s``."""
        at = fork.main_head_commit_seq
        near = await self._ids_of(s, self._structure_queries(
            fork.id, fork_main, window, containment_edge_types))
        shown = near - view.keys()
        edges = shown | {eid for eid, p in view.items() if p and _is_edge_payload(p)}
        was = await self._skeletons_at(s, fork.id, fork_main, edges, head)
        now = await self._skeletons_at(s, fork.id, fork_main, shown, at)
        now.update({eid: view[eid] for eid in edges - shown})
        creates = [(eid, now[eid]) for eid in sorted(edges)
                   if now.get(eid) and _redefines(was.get(eid), now[eid], "edge")]
        viol = (await self._validate_edge_integrity(
            s, fork.id, fork_main, creates, {eid for eid, p in view.items() if p is None},
            containment_edge_types) if creates else [])
        if ontology_rules is not None and fork.ontology_enforcement == "strict":
            kinds = {eid: "edge" if _is_edge_payload(p or after.get(eid) or {}) else "node"
                     for eid, p in view.items()}
            viol += await self._parentless_violations(
                s, fork.id, fork_main, view, after, kinds, ontology_rules)
        return viol

    async def _structure_conflicts(self, s, broken: List[dict], ids: List[str], base, ours,
                                   theirs) -> Tuple[List[dict], Dict[str, Optional[dict]]]:
        """:meth:`_broken_structure`'s violations of ``ids`` as an update's conflicts, in a pull's
        shape — whole-entity (``path`` empty), ``kind`` ``structure``, and the gate's words as
        their ``reason`` — with their seeds: each entity's value at ``base``, ``ours`` and
        ``theirs``, each ``(graph, branch, seq)``."""
        values = [await self._values_at(s, g, b, ids, at) for g, b, at in (base, ours, theirs)]
        reasons: Dict[str, List[str]] = {}
        for v in broken:
            reasons.setdefault(v["entity_id"], []).append(v["reason"])
        return ([{"entity_id": eid, "path": [], "base": values[0].get(eid),
                  "ours": values[1].get(eid), "theirs": values[2].get(eid), "kind": "structure",
                  "reason": " ".join(dict.fromkeys(reasons[eid]))} for eid in ids],
                {eid: values[1].get(eid) for eid in ids})

    @staticmethod
    async def _ids_of(s, queries) -> set:
        """The entity ids ``queries`` select, together."""
        ids: set = set()
        for stmt in queries:
            ids.update((await s.execute(stmt.distinct())).scalars())
        return ids

    async def _sync_neighborhood(self, s, fork_id: str, fork_main: str, window,
                                 view: Dict[str, Optional[dict]], at: int) -> None:
        """Add to an update's SPARSE result (``view``) what its cascade and integrity guards reason
        about, each at what the fork reads at ``at`` (the update's seq, its base moved): the edges
        that may be left on a node gone — :meth:`_cascade_queries`', and every edge on a node the
        merge deletes — and the ends of every live edge in it, the deleted ones too (as None), so
        the cascade sees them gone. Each nets to nothing unless the cascade then deletes it.
        Bounded by what the window and the merge changed."""
        edges = await self._ids_of(s, self._cascade_queries(fork_id, fork_main, window))
        tomb = [eid for eid, p in view.items() if p is None]
        if tomb:
            edges |= await self._incident_edge_ids(s, fork_id, fork_main, tomb, as_of_seq=at)
        edges -= view.keys()
        if edges:
            view.update({eid: p for eid, p in (
                await self._values_at(s, fork_id, fork_main, edges, at)).items() if p is not None})
        ends = {e for p in view.values() if p for e in _edge_src_tgt(p) if e} - view.keys()
        if ends:
            view.update(await self._values_at(s, fork_id, fork_main, ends, at))

    async def approve_pr(
        self, *, pr_id: str, actor: str, expected_head_commit_id: Optional[str] = None,
        self_approval: bool = True, groups: Optional[Sequence[str]] = None, rule: ReviewRule = ReviewRule(),
    ) -> dict:
        """``actor`` approves a PR: :meth:`submit_review` with the verdict ``approve``."""
        return await self.submit_review(pr_id=pr_id, actor=actor, verdict="approve",
                                        expected_head_commit_id=expected_head_commit_id,
                                        self_approval=self_approval, groups=groups, rule=rule)

    async def submit_review(
        self, *, pr_id: str, actor: str, verdict: str, body: Optional[str] = None,
        expected_head_commit_id: Optional[str] = None, self_approval: bool = True,
        groups: Optional[Sequence[str]] = None, rule: ReviewRule = ReviewRule(),
    ) -> dict:
        """``actor`` gives their review of a PR, of the source branch's head now: a verdict —
        ``approve``; ``request_changes``, which sends a draft's review back (it doesn't merge until
        the draft changes, or they take it back); or ``comment``, feedback with no verdict — and a
        summary (``body``). A verdict replaces their earlier one: approving takes back their request
        for changes, and asking for changes takes back their approval. What they did is recorded
        with it (their decisions and threads on the review).

        Whoever opened a PR approves it too, unless its data source's policy says someone else does
        (``self_approval`` False: :class:`SelfReview`). An approval answers for the groups asked that
        ``actor`` is in (``groups``: theirs; None looks them up, when a group is asked). ``expected_head_commit_id`` is the head the reviewer saw
        (:class:`HeadMoved` for a verdict when the branch has moved on since). A fork's review is
        sent back by closing it (``fork_review``). A service account never reviews
        (:class:`PersonRequired`): its managers would, through it.

        Under the PR's row lock, so two reviewers at the same moment both count; the approval
        status (and approved ⇄ mergeable) is then written under ``rule`` (:meth:`_restate`)."""
        if verdict not in REVIEW_VERDICTS:
            raise ValueError(f"unknown verdict {verdict!r}")
        if is_service_account(actor):
            raise PersonRequired({"approve": "a service account cannot approve a PR: approving is a person's call",
                                  "request_changes": "a service account cannot send a review back: "
                                                     "that is a person's call"}.get(
                verdict, "a service account cannot review a PR: reviewing is a person's call"))
        summary = (body or "").strip()[:10_000] or None
        async with self._session() as s:
            pr = await self._lock_pr(s, pr_id)
            if pr is None:
                raise ValueError(f"unknown pr {pr_id}")
            if pr.status in ("merged", "closed") or (verdict == "request_changes" and pr.status == "merging"):
                raise ValueError(f"pr {pr_id} is {pr.status}")
            if verdict == "request_changes" and not self._is_draft_mr(pr):
                raise PartialMergeUnsupported("fork_review", "A fork's review is sent back by closing it.")
            if verdict == "approve" and not self_approval and actor == pr.actor:
                raise SelfReview(pr_id)
            src = await s.get(BranchORM, pr.source_branch_id)
            head = src.head_commit_id if src else None
            if verdict != "comment" and expected_head_commit_id is not None and expected_head_commit_id != head:
                raise HeadMoved(pr_id, head)
            # The head's own seq: a checkpoint committed since the head was read is after it.
            head_seq = (await s.scalar(select(CommitORM.commit_seq).where(
                CommitORM.graph_id == pr.graph_id, CommitORM.id == head))) if head else 0
            answers = None
            if verdict == "approve":
                asked = set((await s.execute(select(ReviewRequestORM.subject_id).where(
                    ReviewRequestORM.pr_id == pr.id, ReviewRequestORM.subject_type == "group"))).scalars())
                if asked and groups is None:            # their teams, as they are now
                    groups = await _load_actor_groups(actor)
                answers = sorted(asked & set(groups or ())) or None
            s.add(ReviewEventORM(
                pr_id=pr.id, graph_id=pr.target_graph_id, actor=actor, kind="reviewed", verdict=verdict,
                body=summary, head_commit_id=head, head_seq=head_seq, groups=answers,
                tally=await self._reviewer_tally(s, pr.id, actor), created_at=_now()))
            await s.flush()
            await self._restate(s, pr, rule)
            return await self._pr_meta(s, pr)

    async def withdraw_review(self, *, pr_id: str, actor: str, only: Optional[str] = None,
                              rule: ReviewRule = ReviewRule()) -> dict:
        """``actor`` takes back their verdict on a PR — their approval or their request for changes
        (``only``: just that one). Refused (:class:`AccessDenied`) when they hold no such verdict and
        someone else does; a no-op when nobody does."""
        async with self._session() as s:
            pr = await self._lock_pr(s, pr_id)
            if pr is None:
                raise ValueError(f"unknown pr {pr_id}")
            if pr.status in ("merged", "closed"):
                raise ValueError(f"pr {pr_id} is {pr.status}")
            st = await self._standing(s, pr)
            mine = {"approve": actor in st.approvals,
                    "request_changes": any(r["by"] == actor for r in st.change_requests)}
            anyone = {"approve": bool(st.approvals), "request_changes": bool(st.change_requests)}
            kinds = [only] if only else list(mine)
            if not any(mine[k] for k in kinds):
                if any(anyone[k] for k in kinds):
                    raise AccessDenied("only the reviewer who asked for changes withdraws the request"
                                       if only == "request_changes" else
                                       "only the reviewer who gave a verdict takes it back")
                return await self._pr_meta(s, pr)
            s.add(ReviewEventORM(pr_id=pr.id, graph_id=pr.target_graph_id, actor=actor,
                                 kind="withdrew", created_at=_now()))
            await s.flush()
            await self._restate(s, pr, rule)
            return await self._pr_meta(s, pr)

    async def close_pr(self, *, pr_id: str, actor: Optional[str] = None) -> dict:
        """Close a PR without merging — terminal: approve_pr and merge_pr both
        reject a closed PR. Idempotent; an already-merged PR cannot be closed, nor one a job is
        merging (:class:`JobActive`). Under the PR's row lock, which that job's queueing takes."""
        async with self._session() as s:
            pr = await self._lock_pr(s, pr_id)
            if pr is None:
                raise ValueError(f"unknown pr {pr_id}")
            if pr.status == "closed":
                return await self._pr_meta(s, pr)              # idempotent
            if pr.status == "merged":
                raise ValueError(f"pr {pr_id} is merged")
            if pr.status == "merging":
                raise JobActive(await self._merging_job(s, pr_id),
                                "This review is being merged by a job; it can be closed if that "
                                "job ends without merging it.")
            pr.status = "closed"
            pr.closed_at = _now()
            pr.closed_by = actor
            pr.updated_at = _now()
            return await self._pr_meta(s, pr)

    async def request_changes(
        self, *, pr_id: str, actor: str, reason: Optional[str] = None,
        expected_head_commit_id: Optional[str] = None, rule: ReviewRule = ReviewRule(),
    ) -> dict:
        """Send a draft's review back to its author (:meth:`submit_review`, ``request_changes``,
        ``reason`` its summary). The caller tells the author."""
        return await self.submit_review(pr_id=pr_id, actor=actor, verdict="request_changes",
                                        body=(reason or "").strip()[:2000] or None,
                                        expected_head_commit_id=expected_head_commit_id, rule=rule)

    async def withdraw_changes_request(self, *, pr_id: str, actor: str, admin: bool = False,
                                       rule: ReviewRule = ReviewRule()) -> dict:
        """Withdraw a request for changes — its reviewer's call (:meth:`withdraw_review`). ``admin``
        is not used: nobody takes back someone else's verdict."""
        return await self.withdraw_review(pr_id=pr_id, actor=actor, only="request_changes", rule=rule)

    @staticmethod
    async def _lock_pr(s, pr_id: str) -> Optional[MergeRequestORM]:
        """Take a PR's row lock for the transaction and return the row as committed (bounded wait,
        :meth:`_bounded_lock`): the read-modify-writes of its review state serialize here."""
        return (await GraphVersioningService._bounded_lock(
            s,
            select(MergeRequestORM).where(MergeRequestORM.id == pr_id)
            .with_for_update().execution_options(populate_existing=True),
            f"pr {pr_id}",
        )).scalar_one_or_none()

    async def update_pr(
        self, *, pr_id: str, title: Optional[str] = None, description: Optional[str] = None,
        reviewers: Optional[Sequence[str]] = None, reviewer_groups: Optional[Sequence[str]] = None,
        actor: Optional[str] = None, rule: ReviewRule = ReviewRule(),
    ) -> dict:
        """Edit a PR's human title + description, and who must review it: people (``reviewers``)
        and groups (``reviewer_groups``, any member answers for one). PATCH semantics: a
        field left ``None`` is untouched, an empty string (or list) clears it. New reviewers
        re-judge ``approval_status`` from the approvals that still stand (:meth:`_approvals`);
        a merged or closed PR's reviewers are settled, and a merging one's held while its job runs
        (:class:`JobActive`). A service account is never a reviewer (:class:`PersonRequired`)."""
        if any(is_service_account(r) for r in reviewers or ()):
            raise PersonRequired("a service account cannot review a PR: name a person")
        async with self._session() as s:
            pr = await self._lock_pr(s, pr_id)
            if pr is None:
                raise ValueError(f"unknown pr {pr_id}")
            if title is not None:
                pr.title = title.strip() or None
            if description is not None:
                pr.description = description.strip() or None
            if reviewers is not None or reviewer_groups is not None:
                await self._reviewers_open(s, pr)
                await self._set_requests(s, pr, users=None if reviewers is None else list(dict.fromkeys(reviewers)),
                                         groups=reviewer_groups, actor=actor)
                await self._restate(s, pr, rule)
            pr.updated_at = _now()
            return await self._pr_meta(s, pr)

    async def _reviewers_open(self, s, pr: MergeRequestORM) -> None:
        """A merged or closed PR's reviewers are settled, and a merging one's held while its job runs."""
        if pr.status in ("merged", "closed"):
            raise ValueError(f"pr {pr.id} is {pr.status}")
        if pr.status == "merging":
            raise JobActive(await self._merging_job(s, pr.id),
                            "This review is being merged by a job; its reviewers can change "
                            "if that job ends without merging it.")

    async def re_request(self, *, pr_id: str, users: Sequence[str] = (), groups: Sequence[str] = (),
                         actor: Optional[str] = None) -> dict:
        """Ask people and groups already asked to review a PR again: it is back in their queue
        (needs review) until they give their review again, whatever they said before. Someone not
        asked is a :class:`ValueError` — add them as a reviewer instead."""
        want = [("user", u) for u in dict.fromkeys(users)] + [("group", g) for g in dict.fromkeys(groups)]
        if not want:
            raise ValueError("name who to ask again")
        async with self._session() as s:
            pr = await self._lock_pr(s, pr_id)
            if pr is None:
                raise ValueError(f"unknown pr {pr_id}")
            await self._reviewers_open(s, pr)
            rows = {(r.subject_type, r.subject_id): r for r in (await s.execute(
                select(ReviewRequestORM).where(ReviewRequestORM.pr_id == pr.id))).scalars()}
            missing = [i for t, i in want if (t, i) not in rows]
            if missing:
                raise ValueError(f"not asked to review {pr_id}: {', '.join(missing)}")
            now = _now()
            for k in want:
                rows[k].requested_at, rows[k].requested_by = now, actor
            s.add(ReviewEventORM(pr_id=pr.id, graph_id=pr.target_graph_id, actor=actor or pr.actor or "system",
                                 kind="re_requested", created_at=now,
                                 subjects=[{"type": t, "id": i} for t, i in want]))
            pr.updated_at = now
            await s.flush()
            return await self._pr_meta(s, pr)

    async def preview_pr(self, *, pr_id: str) -> Dict[str, object]:
        """Dry-run a fork PR's merge into the parent (conflicts + change counts)."""
        async with self._session() as s:
            pr = await s.get(MergeRequestORM, pr_id)
            if pr is None:
                raise ValueError(f"unknown pr {pr_id}")
            fork = await s.get(GraphORM, pr.graph_id)
            merged, conflicts, theirs = await self._fork_merge(s, fork)
            return {
                "clean": not conflicts,
                "conflicts": conflicts,
                "changes": _delta_stats(net_delta(theirs, merged)),
            }

    async def merge_pr(
        self,
        *,
        pr_id: str,
        actor: str,
        message: str,
        resolutions: Optional[Mapping[str, Optional[dict]]] = None,
        containment_edge_types: Optional[Sequence[str]] = None,
        ontology_rules: Optional[OntologyRules] = None,
        self_merge: bool = True,
        pinned_seq: Optional[int] = None,
        queued: bool = False,
        rule: ReviewRule = ReviewRule(),
    ) -> str:
        """Squash-merge a fork's review into its parent's ``main`` (plan §8, §12.5). Only up to date
        with the parent: the base the fork agrees with at the head it merges
        (:meth:`_fork_agreed_base`) must be the parent's head, read under its lock — else
        :class:`ForkNotUpToDate`, "Update from parent first", as a draft publishes only up to date
        with ``main``. Update from parent settles conflicts on the fork's side, so the merge is a copy
        of the fork's own changes since its last merged review (:meth:`_squash_fork`), with nothing
        to resolve: ``resolutions`` is not used. The parent's rules gate it (its ontology, the gate
        every write shares) and its reviewers' approvals, before anything is written.

        The head it merges is the fork's now, or ``pinned_seq``, the head a queued merge pinned; a
        merge records it even when it changed nothing (``merged_source_seq``): the fork's next review
        merges what it changed since (:meth:`_fork_merge_base`). ``queued``: a job's merge, of a
        review it holds ``merging``; any other merge of a review held so is :class:`JobActive`.
        ``self_merge`` as for :meth:`merge_mr`.

        It holds the parent's graph lock, then the review's row; a path that holds the fork's lock
        too takes it after the parent's."""
        async def _once():
            async with self._session() as s:
                pr = await s.get(MergeRequestORM, pr_id)
                if pr is None:
                    raise ValueError(f"unknown pr {pr_id}")
                if self._is_draft_mr(pr):                 # before anything counts how far behind
                    raise ValueError(f"pr {pr_id} is a draft's review, not a fork's")
                if pr.status in ("merged", "closed"):
                    raise ValueError(f"pr {pr_id} is {pr.status}")
                if not self_merge and actor == pr.actor:
                    raise SelfMerge(pr_id)
                fork = await s.get(GraphORM, pr.graph_id)
                parent = await s.get(GraphORM, pr.target_graph_id)
                if fork is None or parent is None or fork.deleted_at is not None:
                    raise ValueError("pr endpoints missing")
                await self._lock_graph(s, parent.id)      # serialize merges into this parent's main
                await s.refresh(parent)                   # head may have advanced before the lock
                # Read again under the lock: a merge of the same PR may have landed while we waited.
                pr = (await s.execute(select(MergeRequestORM).where(MergeRequestORM.id == pr_id)
                                      .with_for_update().execution_options(populate_existing=True))
                      ).scalar_one()
                if pr.status in ("merged", "closed"):
                    raise ValueError(f"pr {pr_id} is {pr.status}")
                if pr.status == "merging" and not queued:
                    raise JobActive(await self._merging_job(s, pr_id),
                                    "This review is being merged by a job; it can be merged again "
                                    "if that job ends without merging it.")
                await self._assert_writable(s, parent.id)   # the target; a frozen fork may propose
                took = fork.main_head_commit_seq if pinned_seq is None else pinned_seq
                await self._assert_up_to_date(s, fork, took, parent)
                # Its approvals as they stand now (_approvals): a content commit on the fork after
                # the head a job pinned makes them stale, though that head is what it merges — the
                # reviewers look again.
                squash, warnings = await self._squash_fork(
                    s, parent, fork, took, actor, message,
                    containment_edge_types=containment_edge_types, ontology_rules=ontology_rules,
                    before_write=lambda: self._review_gate(s, pr, rule))
                pr.checks_status = {"ontology": {"ok": True, "violations": warnings[:100],
                                                 "total": len(warnings)}}
                pr.status = "merged"
                pr.resulting_commit_id = squash.id if squash is not None else None
                pr.merged_at = pr.updated_at = _now()
                pr.merged_by = actor
                pr.merged_source_seq = took
                return squash.id if squash is not None else ""
        return await self._retry_seq(f"merge_pr {pr_id}", _once)

    async def _assert_up_to_date(self, s, fork: GraphORM, took: int, parent: GraphORM) -> None:
        """A fork's review of its head at ``took`` merges only up to date with its parent (as it is
        in ``s``): :class:`ForkNotUpToDate` otherwise, with how far behind it is."""
        base = await self._fork_agreed_base(s, fork, took)
        if base != parent.main_head_commit_seq:
            behind = await self._window_count(
                s, parent.id, await self._main_branch_id(s, parent.id), base,
                parent.main_head_commit_seq, config.FORK_REWIND_MAX)
            raise ForkNotUpToDate(fork.id, min(behind, config.FORK_REWIND_MAX))

    @staticmethod
    async def _merging_job(s, pr_id: str) -> str:
        """The job merging a review held ``merging`` (its latest ``fork_merge`` job)."""
        return await s.scalar(select(JobORM.id).where(
            JobORM.job_type == "fork_merge", JobORM.field_scope["prId"].astext == pr_id)
            .order_by(JobORM.created_at.desc()).limit(1)) or ""

    async def fork_merge_size(self, *, pr_id: str) -> int:
        """How many entities merging a fork's review writes, counted no further than
        ``SYNC_PUBLISH_MAX_CHANGES + 1``: the fork's own changes since its last merged review. What
        the merge routes size a merge by, to run it in the request or as a job. A draft's review
        is not a fork's: 0."""
        async with self._session() as s:
            pr = await s.get(MergeRequestORM, pr_id)
            if pr is None:
                raise ValueError(f"unknown pr {pr_id}")
            if self._is_draft_mr(pr):
                return 0
            fork = await s.get(GraphORM, pr.graph_id)
            if fork is None or fork.deleted_at is not None:
                raise ValueError("pr endpoints missing")
            fork_main = await self._main_branch_id(s, fork.id)
            return await self._own_change_count(
                s, fork.id, fork_main, await self._fork_merge_base(s, fork),
                fork.main_head_commit_seq, config.SYNC_PUBLISH_MAX_CHANGES)

    async def release_merging(self, *, pr_id: Optional[str] = None) -> List[str]:
        """Hand back the fork reviews held ``merging`` whose merge job ended without landing them —
        refused, failed, poisoned or timed out — and return their ids: ``approved`` while their
        reviewers' approval stands as it was stored, else ``mergeable``. A pending or running job is
        the whole definition of a live one, as for :meth:`release_publishing`, and a review whose
        row is locked is skipped, not waited on: after the wait this statement would not see the
        job a concurrent queueing just made."""
        mr = aliased(MergeRequestORM)
        live_job = select(JobORM.id).where(
            JobORM.job_type == "fork_merge", JobORM.status.in_(("pending", "running")),
            JobORM.field_scope["prId"].astext == mr.id)
        stuck = select(mr.id).where(mr.status == "merging", ~live_job.exists())
        if pr_id is not None:
            stuck = stuck.where(mr.id == pr_id)
        async with self._session() as s:
            return list((await s.execute(
                update(MergeRequestORM)
                .where(MergeRequestORM.id.in_(stuck.with_for_update(skip_locked=True)))
                .values(status=case((MergeRequestORM.approval_status == "approved", "approved"),
                                    else_="mergeable"), updated_at=_now())
                .returning(MergeRequestORM.id)
                .execution_options(synchronize_session=False)
            )).scalars().all())

    # ---- the one-live-PR-per-branch invariant ----------------------------- #
    async def _resolve_live_prs(self, s, branch_id: str, commit_id: Optional[str], actor: str,
                                merged_via: str) -> None:
        """Mark every live PR raised from a branch that has just merged as merged too."""
        for pr in await self._live_prs_for_branch(s, branch_id):
            pr.status = "merged"
            pr.resulting_commit_id = commit_id
            pr.merged_at = _now()
            pr.merged_by = actor
            pr.merged_via = merged_via
            pr.updated_at = _now()

    async def claim_draft(
        self, *, graph_id: str, branch_id: str, actor: str, view_id: Optional[str] = None,
    ) -> Dict[str, object]:
        """A draft an import writes into: open, on ``graph_id``, and ``actor``'s own. With
        ``view_id``, a draft that names no view yet becomes that view's (a draft opened for a
        package's data, then given the new view that came with it), so the view opens on it.

        Raises ``ValueError`` for an unknown or closed draft and :class:`AccessDenied` for someone
        else's."""
        async with self._session() as s:
            draft = await self._lock_branch(s, graph_id, branch_id)
            if draft.kind != "draft":
                raise ValueError("not a draft")
            self._require_open(draft)
            if draft.owner != actor:
                raise AccessDenied("this draft belongs to someone else")
            if view_id and draft.originating_view_id is None:
                draft.originating_view_id = view_id
            return {"branch_id": draft.id, "name": draft.name, "originating_view_id": draft.originating_view_id}

    async def branch_statuses(self, branch_ids: Sequence[str]) -> Dict[str, str]:
        """The status (open, publishing, merged, abandoned) of each branch named that exists."""
        ids = sorted(set(branch_ids))
        out: Dict[str, str] = {}
        async with self._session() as s:
            for i in range(0, len(ids), 500):
                rows = (await s.execute(
                    select(BranchORM.id, BranchORM.status).where(BranchORM.id.in_(ids[i:i + 500]))
                )).all()
                out.update({bid: status for bid, status in rows})
        return out

    async def _live_prs_for_branch(self, s, branch_id: str) -> List[MergeRequestORM]:
        """Every non-terminal PR raised from ``branch_id``, newest first.

        Returns a list rather than one row on purpose: the partial unique index guarantees at most
        one going forward, but databases that predate it may still hold duplicates, and the squash
        path must resolve *all* of them or it would leave exactly the zombie rows this work exists
        to remove."""
        rows = await s.execute(
            select(MergeRequestORM)
            .where(MergeRequestORM.source_branch_id == branch_id,
                   MergeRequestORM.status.not_in(_TERMINAL_PR_STATUS))
            .order_by(MergeRequestORM.created_at.desc())
        )
        return list(rows.scalars())

    async def _assert_no_live_pr(self, s, branch_id: str) -> None:
        """Reject a second PR from a branch that already has a live one (:class:`PullRequestExists`).

        The partial unique index ``uq_mr_live_source_branch`` is the real enforcement — it closes the
        race two concurrent openers would otherwise win together. This check exists so the *common*
        case produces a useful error carrying the existing ``pr_id``, instead of an opaque
        IntegrityError, letting the UI offer "view the review that already exists"."""
        existing = await self._live_prs_for_branch(s, branch_id)
        if existing:
            pr = existing[0]
            raise PullRequestExists(pr.id, branch_id, pr.title)

    # ---- draft → main merge request (reviewed publish) ------------------- #
    @staticmethod
    def _is_draft_mr(pr: MergeRequestORM) -> bool:
        """A same-graph draft→main MR (vs a legacy fork PR, where source_graph_id is
        NULL or the parent)."""
        return bool(pr.source_graph_id and pr.source_graph_id == pr.target_graph_id)

    async def open_draft_mr(
        self, *, graph_id: str, branch_id: str, actor: str,
        title: Optional[str] = None, description: Optional[str] = None,
        reviewers: Optional[Sequence[str]] = None, reviewer_groups: Optional[Sequence[str]] = None,
    ) -> str:
        """Open a merge request from a per-user ``draft`` back to its own graph's
        ``main`` — the reviewed alternative to a bare :meth:`publish`. Records the
        current mergeability/conflict set + the ``title``/``description``;
        ``reviewers`` (people) and ``reviewer_groups`` make approval a merge precondition
        (plan §17 #5). A service account is never a reviewer (:class:`PersonRequired`)."""
        if any(is_service_account(r) for r in reviewers or ()):
            raise PersonRequired("a service account cannot review a PR: name a person")
        async with self._session() as s:
            graph = await s.get(GraphORM, graph_id)
            draft = await s.get(BranchORM, branch_id)
            if graph is None or draft is None or draft.graph_id != graph_id:
                raise ValueError("unknown graph/branch")
            if draft.kind == "main":
                raise ValueError("cannot open a merge request for main")
            self._require_open(draft)
            await self._require_edit(s, draft, actor, ())
            await self._assert_no_live_pr(s, branch_id)
            main_id = await self._main_branch_id(s, graph_id)
            _merged, conflicts, _theirs = await self._compute_merge_bounded(
                s, graph_id, graph, draft, main_id, {}
            )
            revs = list(dict.fromkeys(reviewers or []))      # dedup, keep order
            teams = list(dict.fromkeys(reviewer_groups or []))
            pr = MergeRequestORM(
                graph_id=graph_id,
                source_graph_id=graph_id,                    # source == target ⇒ draft MR
                source_branch_id=branch_id,
                target_graph_id=graph_id,
                target_branch="main",
                base_commit_seq=draft.base_commit_seq,
                status="conflicts" if conflicts else "mergeable",
                title=(title or None),
                description=(description or None),
                conflicts=conflicts or None,
                reviewers=revs or None,
                approval_status="pending" if revs or teams else None,
                actor=actor,
            )
            s.add(pr)
            await s.flush()
            if revs or teams:
                await self._set_requests(s, pr, users=revs, groups=teams, actor=actor)
            return pr.id

    async def preview_mr(self, *, mr_id: str) -> Dict[str, object]:
        """Dry-run a merge request's merge (conflicts + change counts), dispatching
        draft→main vs fork→parent."""
        async with self._session() as s:
            pr = await s.get(MergeRequestORM, mr_id)
            if pr is None:
                raise ValueError(f"unknown merge request {mr_id}")
            await self._require_review_changes(s, pr)
            if self._is_draft_mr(pr):
                graph = await s.get(GraphORM, pr.target_graph_id)
                draft = await s.get(BranchORM, pr.source_branch_id)
                main_id = await self._main_branch_id(s, graph.id)
                merged, conflicts, theirs = await self._compute_merge_bounded(
                    s, graph.id, graph, draft, main_id, {}
                )
            else:
                fork = await s.get(GraphORM, pr.graph_id)
                merged, conflicts, theirs = await self._fork_merge(s, fork)
            return {
                "clean": not conflicts,
                "conflicts": conflicts,
                "changes": _delta_stats(net_delta(theirs, merged)),
            }

    async def _review_squash(self, s, pr: MergeRequestORM) -> Optional[CommitORM]:
        """The commit a merged draft review landed as on ``main``: what merging it changed, which
        its diff is read from. Merging it again against ``main`` — which already holds it — would
        change nothing, and the draft's own rows are removed after the retention window. None for
        an open or closed review, a fork's, or a merge that landed no commit of its own (its draft
        changed nothing)."""
        if pr.status != "merged" or not pr.resulting_commit_id or not self._is_draft_mr(pr):
            return None
        commit = await s.get(CommitORM, (pr.target_graph_id, pr.resulting_commit_id))
        if commit is None or commit.source_branch_id != pr.source_branch_id:
            return None
        if commit.branch_id != await self._main_branch_id(s, pr.target_graph_id):
            return None
        return commit

    async def _require_review_changes(self, s, pr: MergeRequestORM) -> None:
        """:class:`DraftPruned` for a closed draft review whose draft's changes were removed: what
        it proposed is gone. A merged one reads from its commit (:meth:`_review_squash`), and an
        open one's draft is never removed."""
        if self._is_draft_mr(pr) and pr.status != "merged":
            draft = await s.get(BranchORM, pr.source_branch_id)
            if draft is not None:
                self._require_changes(draft)

    async def _pr_merge_states(self, s, pr, containment_edge_types=None):
        """``(merged, theirs)`` for a PR — the 3-way merge result and the target side, the
        shared basis for both the flat diff and the hierarchical summary. Dispatches
        draft→main vs fork→parent (same as :meth:`diff_pr` / :meth:`preview_mr`).

        A draft's merge holds only what changed (:meth:`_compute_merge_bounded`), so the
        unchanged entities a diff shows around it are added to both sides alike, where
        ``net_delta`` nets them out: the ends of the edges it names, and with
        ``containment_edge_types`` the containers each change nests under. A fork's likewise
        (:meth:`_fork_merge`), its containers as the fork has them."""
        if self._is_draft_mr(pr):
            graph = await s.get(GraphORM, pr.target_graph_id)
            draft = await s.get(BranchORM, pr.source_branch_id)
            main_id = await self._main_branch_id(s, graph.id)
            merged, _conflicts, theirs = await self._compute_merge_bounded(
                s, graph.id, graph, draft, main_id, {}
            )
            changed = {d.entity_id for d in net_delta(theirs, merged)}
            await self._hydrate_merge_neighborhood(s, graph.id, main_id, merged, theirs)
            cset = {t.upper() for t in (containment_edge_types or [])}
            await self._augment_containment_skeleton(
                s, graph.id, draft.id, changed, merged, theirs, merged, cset)
        else:
            fork = await s.get(GraphORM, pr.graph_id)
            merged, _conflicts, theirs = await self._fork_merge(s, fork)
            changed = {d.entity_id for d in net_delta(theirs, merged)}
            cset = {t.upper() for t in (containment_edge_types or [])}
            await self._augment_containment_skeleton(
                s, fork.id, await self._main_branch_id(s, fork.id), changed, merged, theirs,
                merged, cset)
        return merged, theirs

    async def diff_pr(self, *, pr_id: str) -> Dict[str, object]:
        """Itemised **Files Changed** for a PR — the SAME 3-way computation as
        :meth:`preview_mr` (so the diff's item count equals the preview's change count),
        reshaped into the UI's ``DiffVsMainResponse`` overlay shape. Dispatches draft→main
        vs fork→parent; the diff is the merge's net effect on the target
        (``net_delta(theirs, merged)``), i.e. what merging this PR changes in the base. A merged
        draft review's is what its merge changed: its commit on ``main`` (:meth:`_review_squash`)."""
        async with self._session() as s:
            pr = await s.get(MergeRequestORM, pr_id)
            if pr is None:
                raise ValueError(f"unknown pull request {pr_id}")
            squash = await self._review_squash(s, pr)
            if squash is not None:
                big = await self._commit_too_large(s, squash.graph_id, squash.id, None)
                if big is not None:
                    raise DiffTooLarge(big[2], config.DIFF_TREE_MAX_CHANGES)
                merged, theirs = await self._commit_diff_states(s, squash.graph_id, squash.id, None)
            else:
                await self._require_review_changes(s, pr)
                big = await self._pr_too_large(s, pr)
                if big is not None:
                    raise DiffTooLarge(big[1], config.DIFF_TREE_MAX_CHANGES, big[2])
                merged, theirs = await self._pr_merge_states(s, pr)
        # Pure CPU over every changed entity: off the event loop, so one large review never
        # stalls the requests sharing this worker.
        return await asyncio.to_thread(lambda: _deltas_to_diff_vs_main(net_delta(theirs, merged), theirs))

    async def diff_pr_summary(
        self, *, pr_id: str, containment_edge_types, limit: int = 200,
    ) -> Dict[str, object]:
        """Top level of a PR's **hierarchical** Files Changed: changed entities grouped into
        a containment tree (top-level containers + type buckets) with rolled-up counts and an
        entityType impact summary, capped at ``limit``. Same 3-way merge as :meth:`diff_pr`
        (so the global counts equal the flat diff's), reshaped lazily so a huge change set
        stays a bounded response (children load per :meth:`diff_pr_children`)."""
        async with self._session() as s:
            pr = await s.get(MergeRequestORM, pr_id)
            if pr is None:
                raise ValueError(f"unknown pull request {pr_id}")
            squash = await self._review_squash(s, pr)
            if squash is None:
                await self._require_review_changes(s, pr)
                big = await self._pr_too_large(s, pr)
                if big is None:
                    merged, theirs = await self._pr_merge_states(s, pr, containment_edge_types)
                    # A fork's review lists (and exports) as a window of its main, at any size.
                    listing = None if self._is_draft_mr(pr) else await self._fork_window(s, pr)
        if squash is not None:
            return await self.diff_commit_summary(graph_id=squash.graph_id, commit_id=squash.id,
                                                  containment_edge_types=containment_edge_types,
                                                  limit=limit)
        if big is not None:
            # Counted from the change index — a draft's: what it changes where it branched off,
            # which is what merging it changes once it is up to date; a fork's: its own changes
            # since its last merged review — instead of merging every changed entity in the web
            # process for a row of the review inbox.
            draft, changed, listing = big
            if draft is not None:
                index = await self._change_index(pr.target_graph_id, ChangeOrigin(branch_id=draft.id),
                                                 containment_edge_types, viewer=None,
                                                 answer_within=config.CHANGE_LIST_ANSWER_SECS)
            else:
                index = await self._change_index(
                    listing["graphId"], ChangeOrigin(from_seq=listing["fromSeq"], to_seq=listing["toSeq"]),
                    containment_edge_types, viewer=None, answer_within=config.CHANGE_LIST_ANSWER_SECS)
                # Where the panel lists them: that window of the fork's main.
                return {**_counted_tree_summary(index, changed), "list": listing}
            return _counted_tree_summary(index, changed)
        index = await asyncio.to_thread(_build_diff_hierarchy, merged, theirs, containment_edge_types)
        view = _hierarchy_summary_view(index, limit)
        return {**view, "list": listing} if listing else view

    async def diff_pr_children(
        self, *, pr_id: str, container_key: str, containment_edge_types,
        limit: int = 200, offset: int = 0,
    ) -> Dict[str, object]:
        """One container's (or bucket's) direct children in a PR's hierarchical diff — the
        lazy-load step behind :meth:`diff_pr_summary`. Sub-containers come back as expandable
        group rows; leaves carry whole-payload before/after for the diff overlay."""
        async with self._session() as s:
            pr = await s.get(MergeRequestORM, pr_id)
            if pr is None:
                raise ValueError(f"unknown pull request {pr_id}")
            squash = await self._review_squash(s, pr)
            if squash is None:
                await self._require_review_changes(s, pr)
                big = await self._pr_too_large(s, pr)
                if big is not None:
                    raise DiffTooLarge(big[1], config.DIFF_TREE_MAX_CHANGES, big[2])
                merged, theirs = await self._pr_merge_states(s, pr, containment_edge_types)
        if squash is not None:
            return await self.diff_commit_children(
                graph_id=squash.graph_id, commit_id=squash.id, container_key=container_key,
                containment_edge_types=containment_edge_types, limit=limit, offset=offset)
        index = await asyncio.to_thread(_build_diff_hierarchy, merged, theirs, containment_edge_types)
        return _hierarchy_children_view(index, container_key, limit, offset)

    async def _fork_window(self, s, pr) -> Optional[Dict[str, object]]:
        """A fork's review as a window of the fork's ``main`` — its own changes since its last
        merged review, what a change list (and its export) reads: ``{graphId, fromSeq, toSeq}``,
        or None when it has none."""
        fork = await s.get(GraphORM, pr.graph_id)
        if fork is None:
            return None
        base = await self._fork_merge_base(s, fork)
        head = fork.main_head_commit_seq or 0
        return {"graphId": fork.id, "fromSeq": base, "toSeq": head} if head > base else None

    async def _pr_too_large(
        self, s, pr,
    ) -> Optional[Tuple[Optional[BranchORM], int, Optional[Dict[str, object]]]]:
        """A review too large to merge inside a request for its diff: ``(draft, at least how many,
        listing)`` past ``DIFF_TREE_MAX_CHANGES``, else None.

        A draft's counts its own changes, and main's since it branched off when it is behind (the
        merge composes both); its list is the draft's change list (``/graphs/{gid}/diff/*``), so
        ``listing`` is None. A fork's counts its own changes since its last merged review — the
        window :meth:`_compute_fork_merge` reads — and lists them as that window of the fork's
        ``main``: ``listing`` is ``{graphId, fromSeq, toSeq}``, ``draft`` None."""
        cap = config.DIFF_TREE_MAX_CHANGES
        if not self._is_draft_mr(pr):
            listing = await self._fork_window(s, pr)
            if listing is None:
                return None
            fork_main = await self._main_branch_id(s, listing["graphId"])
            changed = await self._own_change_count(s, listing["graphId"], fork_main,
                                                   listing["fromSeq"], listing["toSeq"], cap)
            if changed <= cap:
                return None
            return None, changed, listing
        draft = await s.get(BranchORM, pr.source_branch_id)
        if draft is None:
            return None
        changed = await self._change_count(s, pr.target_graph_id, draft.id)
        if changed <= cap:
            graph = await s.get(GraphORM, pr.target_graph_id)
            base, head = draft.base_commit_seq or 0, (graph.main_head_commit_seq or 0) if graph else 0
            if head > base:
                main_id = await self._main_branch_id(s, pr.target_graph_id)
                changed += await self._own_change_count(s, pr.target_graph_id, main_id, base, head, cap)
        return (draft, changed, None) if changed > cap else None

    async def merge_mr(
        self, *, mr_id: str, actor: str, message: str,
        resolutions: Optional[Mapping[str, Optional[dict]]] = None,
        containment_edge_types: Optional[Sequence[str]] = None,
        ontology_rules: Optional[OntologyRules] = None,
        queued: bool = False,
        node_identity: Optional[ResolvedNodeIdentity] = None,
        self_merge: bool = True,
        mode: str = "all",
        rule: ReviewRule = ReviewRule(),
    ) -> str:
        """Merge a merge request, dispatching on its kind: a fork PR delegates to
        :meth:`merge_pr`; a draft→main MR recomputes the 3-way merge at merge time
        (main may have advanced under continued editing), enforces the
        reviewer-approval gate, then squashes via the shared :meth:`_apply_draft_squash`.
        ``queued`` as for :meth:`publish`. ``self_merge`` False: its data source's policy says
        someone other than whoever opened it merges it (:class:`SelfMerge`).

        ``mode="accepted"``: a draft's review merges only its accepted changes
        (:meth:`decide_changes`) and the draft keeps the rest (:meth:`_merge_scope`); a review with
        a rejected change merges no other way (:class:`ChangesRejected`)."""
        async with self._session() as s:
            pr = await s.get(MergeRequestORM, mr_id)
            if pr is None:
                raise ValueError(f"unknown merge request {mr_id}")
            is_draft = self._is_draft_mr(pr)
            opener = pr.actor
            flush_gid = pr.target_graph_id
            flush_bid = pr.source_branch_id
            draft_branch = await s.get(BranchORM, pr.source_branch_id)
            flush_actor = (draft_branch.owner if draft_branch else None) or actor
        if not is_draft:
            if mode == "accepted":
                raise PartialMergeUnsupported(
                    "fork_review", "A fork's review merges its committed history whole.")
            return await self.merge_pr(
                pr_id=mr_id, actor=actor, message=message, resolutions=resolutions,
                containment_edge_types=containment_edge_types, ontology_rules=ontology_rules,
                self_merge=self_merge, rule=rule,
            )
        if not self_merge and actor == opener:
            raise SelfMerge(mr_id)
        async def _once():
            # Fold the draft's staged-but-uncommitted edits first (attributed to its owner),
            # so the merge never silently drops working changes that were never checkpointed.
            await self._flush_pending_changes(
                graph_id=flush_gid, branch_id=flush_bid, actor=flush_actor,
                ontology_rules=ontology_rules, publishing_ok=queued, node_identity=node_identity,
            )
            async with self._session() as s:
                await self._lock_graph(s, flush_gid)      # serialize merges into this graph's main
                pr = await s.get(MergeRequestORM, mr_id)
                if pr.status in ("merged", "closed"):
                    raise ValueError(f"merge request {mr_id} is {pr.status}")
                graph = await s.get(GraphORM, pr.target_graph_id)
                if graph is None:
                    raise ValueError("merge request endpoints missing")
                await self._assert_writable(s, graph.id)
                draft = await self._lock_branch(s, graph.id, pr.source_branch_id)   # as in publish
                self._require_open(draft, publishing_ok=queued)
                await self._require_no_import(s, pr.source_branch_id)
                if await self._pending_count(s, graph.id, pr.source_branch_id):
                    raise _StaleHead()
                # The review's gate (plan §17 #5), ahead of the merge computation: a refusal costs
                # a few indexed reads, never a 3-way merge of the draft — its approvals under the
                # rule, any request for changes that holds, and open threads where they hold it.
                await self._review_gate(s, pr, rule)
                main_id = await self._main_branch_id(s, graph.id)
                # Require-up-to-date gate (see publish / docs 03 §3.13): a PR whose source draft is
                # behind main must pull latest (rebase_draft) before merging, so the reviewed diff is
                # the diff that actually lands. Read under _lock_graph so main can't advance between
                # here and the squash.
                await self._require_landable(s, graph.id, main_id, draft, graph.main_head_commit_seq)
                narrow = self._narrow_squash(graph, draft, resolutions)
                only = await self._merge_scope(s, pr, draft, mode, narrow, containment_edge_types)
                if not narrow:                                # the narrow squash has no conflicts
                    merged_state, conflicts, theirs = await self._compute_merge_bounded(
                        s, graph.id, graph, draft, main_id, dict(resolutions or {})
                    )
                    if conflicts:
                        # Each conflicting entity's own value comes with them — what a resolution
                        # is built on — so a reviewer never downloads the review's whole diff.
                        seeds = await self._current_values(
                            s, graph.id, draft.id, sorted({c["entity_id"] for c in conflicts}))
                        raise MergeConflict(conflicts, seeds=seeds)
                if narrow:
                    commit_id = await self._squash_up_to_date(
                        s, graph, draft, main_id, actor, message,
                        containment_edge_types=containment_edge_types, ontology_rules=ontology_rules,
                        only=only)
                else:
                    commit_id = await self._apply_draft_squash(
                        s, graph, draft, main_id, merged_state, theirs, actor, message,
                        containment_edge_types=containment_edge_types,
                        ontology_rules=ontology_rules,
                    )
                pr.status = "merged"
                pr.resulting_commit_id = commit_id or None   # a draft that changed nothing lands none
                pr.merged_at = _now()
                pr.merged_by = actor
                pr.updated_at = _now()
                if only is not None:
                    pr.merged_via = "review_partial"         # the draft stays open with the rest
                return commit_id
        return await self._retry_seq(f"merge_mr {mr_id}", _once)

    async def refuse_if_rejected(self, *, pr_id: str) -> None:
        """:class:`ChangesRejected` when a review has a rejected change that still holds: it merges
        what is accepted, never all of it — asked before a merge is queued as a job, too."""
        async with self._session() as s:
            pr = await s.get(MergeRequestORM, pr_id)
            if pr is not None and self._is_draft_mr(pr):
                await self._refuse_rejected(s, pr)

    async def _refuse_rejected(self, s, pr: MergeRequestORM) -> None:
        rejected = [eid for (eid,) in (await s.execute(select(ReviewDecisionORM.entity_id).where(
            ReviewDecisionORM.pr_id == pr.id, ReviewDecisionORM.verdict == "rejected"))).all()]
        if rejected:
            states = await self._decision_states(s, pr, pr.source_branch_id, rejected)
            held = sum(1 for _r, fresh in states.values() if fresh)
            if held:
                raise ChangesRejected(held)

    async def _merge_scope(self, s, pr: MergeRequestORM, draft, mode: str, narrow: bool,
                           containment_edge_types) -> Optional[set]:
        """What a draft's review merge lands: all of it (``None``), or — ``mode="accepted"`` — its
        accepted changes, once they hold together (:class:`ReviewIncomplete` naming what they
        need) and the draft is up to date with ``main`` (the narrow squash writes them). Accepting
        everything is an ordinary merge."""
        if mode != "accepted":
            await self._refuse_rejected(s, pr)
            return None
        if not narrow:
            raise PartialMergeUnsupported(
                "pull_first", "Pull the latest from main into this draft first: what is accepted "
                "merges onto a draft that is up to date.")
        _pr, _draft, index = await self._decidable(pr.id, containment_edge_types)
        t = await self._review_tally(pr, draft, index)
        if t["missing"]:
            raise ReviewIncomplete(sorted(t["missing"])[:50], len(t["missing"]))
        if not t["accepted"]:
            raise NothingAccepted()
        if len(t["accepted"]) > config.SYNC_PUBLISH_MAX_CHANGES:
            raise PartialMergeUnsupported(
                "too_large", f"Merge at most {config.SYNC_PUBLISH_MAX_CHANGES:,} accepted changes at a "
                "time, or accept the whole review to merge it as a job.")
        return None if len(t["accepted"]) == t["total"] else set(t["accepted"])

    # ------------------------------------------------------------------ #
    # A draft's review decided change by change; merging what is accepted  #
    # ------------------------------------------------------------------ #
    async def _decidable(self, pr_id: str, containment_edge_types, *, live: bool = True,
                         answer_within: Optional[float] = None):
        """``(pr, draft, index)`` for deciding a review's changes: a draft's review (a fork's
        merges committed history whole), still live, whose changes are listed. ``answer_within``
        as for :meth:`_change_index`: a person reading or deciding them is told the list is still
        being prepared; a merge waits for it."""
        async with self._session() as s:
            pr = await s.get(MergeRequestORM, pr_id)
            if pr is None:
                raise ValueError(f"unknown merge request {pr_id}")
            if not self._is_draft_mr(pr):
                raise PartialMergeUnsupported(
                    "fork_review", "A fork's review merges its committed history whole: its changes "
                    "are not accepted one by one.")
            if live and pr.status in ("merged", "closed"):
                raise ValueError(f"merge request {pr_id} is {pr.status}")
            draft = await s.get(BranchORM, pr.source_branch_id)
            s.expunge_all()
        index = await self._change_index(pr.graph_id, ChangeOrigin(branch_id=draft.id), containment_edge_types,
                                         None, answer_within=answer_within)
        if index.too_large is not None:
            raise PartialMergeUnsupported(
                "too_large", f"This review changes more than {config.CHANGE_LIST_MAX:,} entities — too "
                "many to decide one by one. Merge it whole, or split the draft.")
        return pr, draft, index

    @staticmethod
    async def _review_rules(index: ChangeIndex):
        """The index's entries by id and what each needs merged with it, worked out once per
        version of the index (it is cached, and a draft's changes are what they are until it moves)."""
        cached = getattr(index, "_review_rules", None)
        if cached is None:
            def build():
                by_id = {e.entity_id: e for e in index.entries}
                return by_id, review_requirements(by_id)
            cached = await asyncio.to_thread(build)
            index._review_rules = cached
        return cached

    async def _decision_states(self, s, pr: MergeRequestORM, draft_id: str, ids=None) -> Dict[str, Tuple[ReviewDecisionORM, bool]]:
        """Each decision of a review (of ``ids`` only, when given), and whether it still holds: the
        draft's content hash of the entity is the one it was decided on."""
        stmt = select(ReviewDecisionORM).where(ReviewDecisionORM.pr_id == pr.id)
        rows: List[ReviewDecisionORM] = []
        if ids is None:
            rows = list((await s.execute(stmt)).scalars())
        else:
            for chunk in _chunks(sorted(ids), _IN_LIST_MAX):
                rows += list((await s.execute(stmt.where(ReviewDecisionORM.entity_id.in_(chunk)))).scalars())
        hashes = await self._head_hashes(s, pr.graph_id, draft_id, [r.entity_id for r in rows])
        return {r.entity_id: (r, hashes.get(r.entity_id) == r.content_hash) for r in rows}

    @staticmethod
    async def _head_hashes(s, graph_id: str, branch_id: str, ids) -> Dict[str, str]:
        out: Dict[str, str] = {}
        for chunk in _chunks(sorted(set(ids)), _IN_LIST_MAX):
            rows = await s.execute(select(EntityHeadORM.entity_id, EntityHeadORM.content_hash).where(
                EntityHeadORM.graph_id == graph_id, EntityHeadORM.branch_id == branch_id,
                EntityHeadORM.entity_id == any_(bindparam("ids", type_=ARRAY(Text)))), {"ids": list(chunk)})
            out.update({eid: h for eid, h in rows.all()})
        return out

    async def decide_changes(
        self, *, pr_id: str, actor: str, verdict: Optional[str], containment_edge_types,
        entity_ids: Optional[Sequence[str]] = None, filter: Optional[Mapping[str, object]] = None,
        reason: Optional[str] = None, expected_head_commit_id: Optional[str] = None,
        dry_run: bool = False, force: bool = False,
    ) -> Dict[str, object]:
        """Accept or reject changes of a draft's review — ``entity_ids``, or every change ``filter``
        lists (``kind``, ``statuses``, ``type``, ``q``) — or clear their decision (``verdict``
        None). What they need decides with them (:func:`review_requirements`): accepting a new edge
        accepts the new entities it joins; rejecting an entity rejects what needs it. Reversing a
        decision already made on one of those is refused (:class:`DecisionConflict`) unless
        ``force``. ``expected_head_commit_id``: the draft's head the reviewer saw
        (:class:`HeadMoved` when it moved on). ``dry_run``: what it would decide, deciding nothing."""
        if verdict not in (None, "accepted", "rejected"):
            raise ValueError("verdict is accepted, rejected or null")
        pr, draft, index = await self._decidable(pr_id, containment_edge_types,
                                                 answer_within=config.CHANGE_LIST_ANSWER_SECS)
        if expected_head_commit_id is not None and expected_head_commit_id != draft.head_commit_id:
            raise HeadMoved(pr_id, draft.head_commit_id)
        by_id, requires = await self._review_rules(index)
        if entity_ids is not None:
            chosen = [eid for eid in dict.fromkeys(entity_ids) if eid in by_id]
        else:
            f = dict(filter or {})
            positions = await asyncio.to_thread(index.view, kind=f.get("kind"), statuses=f.get("statuses") or (),
                                                type_=f.get("type"), q=f.get("q"))
            chosen = [index.entries[i].entity_id for i in positions]
            if f.get("decision"):                              # what the list shows: e.g. the undecided
                async with self._session() as s:
                    states = await self._decision_states(s, pr, draft.id)
                chosen = [eid for eid in chosen if _decision_is(states.get(eid), f["decision"])]
        if not chosen:
            return {"decided": 0, "implied": [], "impliedCount": 0, "overrides": [], "overrideCount": 0,
                    "dryRun": dry_run}
        closure = (await asyncio.to_thread(review_closure, requires, chosen, accept=verdict != "rejected")
                   if verdict else {eid: None for eid in chosen})
        implied = [{"entityId": eid, "impliedBy": by} for eid, by in closure.items() if by is not None]
        async with self._session() as s:
            # One decision write at a time per review, and none while the draft moves on.
            await s.execute(select(MergeRequestORM.id).where(MergeRequestORM.id == pr_id).with_for_update())
            head = await s.scalar(select(BranchORM.head_commit_id).where(BranchORM.id == draft.id).with_for_update(read=True))
            if head != draft.head_commit_id:
                raise HeadMoved(pr_id, head)
            states = await self._decision_states(s, pr, draft.id, closure.keys())
            overrides = [{"entityId": eid, "verdict": row.verdict, "impliedBy": closure[eid]}
                         for eid, (row, fresh) in states.items()
                         if verdict and fresh and closure[eid] is not None and row.verdict != verdict]
            answer = {"decided": len(chosen), "implied": implied[:200], "impliedCount": len(implied),
                      "overrides": overrides[:200], "overrideCount": len(overrides), "dryRun": dry_run}
            if dry_run:
                return answer
            if overrides and not force:
                raise DecisionConflict(overrides[:200], len(overrides))
            if verdict is None:
                # The ids as one array each (``= ANY``): two IN lists of a chunk passed Postgres's
                # 32,767 bind parameters past 16k changes, and clearing them failed.
                ids = bindparam("ids", type_=ARRAY(Text))
                for chunk in _chunks(chosen, _IN_LIST_MAX):
                    await s.execute(delete(ReviewDecisionORM).where(
                        ReviewDecisionORM.pr_id == pr_id,
                        or_(ReviewDecisionORM.entity_id == any_(ids), ReviewDecisionORM.implied_by == any_(ids))),
                        {"ids": list(chunk)})
                return answer
            hashes = await self._head_hashes(s, pr.graph_id, draft.id, closure.keys())
            now, why = _now(), (reason or "").strip()[:2000] or None
            rows = [{"pr_id": pr_id, "entity_id": eid, "graph_id": pr.graph_id, "verdict": verdict,
                     "reason": why if verdict == "rejected" else None, "content_hash": hashes.get(eid),
                     "implied_by": by, "actor": actor, "decided_at": now} for eid, by in closure.items()]
            # One statement, compiled once and sent for many rows: building a multi-row VALUES per
            # thousand rows spent seconds compiling its binds at 50k changes.
            stmt = pg_insert(ReviewDecisionORM.__table__)
            stmt = stmt.on_conflict_do_update(
                index_elements=[ReviewDecisionORM.pr_id, ReviewDecisionORM.entity_id],
                set_={c: stmt.excluded[c] for c in ("verdict", "reason", "content_hash", "implied_by",
                                                    "actor", "decided_at")})
            conn = await s.connection()
            for chunk in _chunks(rows, 5000):
                await conn.execute(stmt, chunk)
            return answer

    async def _review_tally(self, pr: MergeRequestORM, draft, index: ChangeIndex) -> Dict[str, object]:
        """Where a review's decisions stand: what is accepted and rejected (still holding), what
        went stale, and what the accepted changes need that is not accepted (``missing``)."""
        by_id, requires = await self._review_rules(index)
        async with self._session() as s:
            states = await self._decision_states(s, pr, draft.id)
        accepted = {eid for eid, (r, fresh) in states.items() if fresh and r.verdict == "accepted" and eid in by_id}
        rejected = {eid for eid, (r, fresh) in states.items() if fresh and r.verdict == "rejected" and eid in by_id}
        stale = {eid for eid, (_r, fresh) in states.items() if not fresh and eid in by_id}
        missing = set(await asyncio.to_thread(review_closure, requires, accepted)) - accepted if accepted else set()
        return {"states": states, "accepted": accepted, "rejected": rejected, "stale": stale,
                "missing": missing, "total": len(by_id)}

    async def review_decision_summary(self, *, pr_id: str, containment_edge_types) -> Dict[str, object]:
        """A review's decisions, counted: accepted, rejected, undecided, changed since decided —
        and what *Merge accepted* would need first (``missing``)."""
        pr, draft, index = await self._decidable(pr_id, containment_edge_types, live=False,
                                                 answer_within=config.CHANGE_LIST_ANSWER_SECS)
        t = await self._review_tally(pr, draft, index)
        decided = len(t["accepted"]) + len(t["rejected"])
        return {"total": t["total"], "accepted": len(t["accepted"]), "rejected": len(t["rejected"]),
                "stale": len(t["stale"]), "undecided": t["total"] - decided,
                "missing": len(t["missing"]), "missingIds": sorted(t["missing"])[:50],
                "headCommitId": draft.head_commit_id}

    async def review_change_entries(
        self, *, pr_id: str, containment_edge_types, decision: Optional[str] = None,
        kind: Optional[str] = None, statuses: Sequence[str] = (), type_: Optional[str] = None,
        q: Optional[str] = None, offset: int = 0, limit: int = 100, summary: bool = False,
        paths: bool = False,
    ) -> Dict[str, object]:
        """:meth:`change_entries` of a draft's review, each with its decision (verdict, reason, who,
        when, what it came with, and ``stale`` once the change was edited since), narrowed by
        ``decision`` too: ``undecided`` (none that still holds), ``accepted``, ``rejected``, ``stale``."""
        pr, draft, index = await self._decidable(pr_id, containment_edge_types, live=False,
                                                 answer_within=config.CHANGE_LIST_ANSWER_SECS)
        positions = await asyncio.to_thread(index.view, kind=kind, statuses=statuses, type_=type_, q=q)
        async with self._session() as s:
            states = await self._decision_states(s, pr, draft.id)
        if decision:
            positions = array("I", [i for i in positions
                                    if _decision_is(states.get(index.entries[i].entity_id), decision)])
        page = index.page(positions, offset, limit)
        names = await self._end_names(pr.graph_id, ChangeOrigin(branch_id=draft.id), index, page)
        out = []
        for e in page:
            row = entry_dict(e, names)
            st = states.get(e.entity_id)
            row["decision"] = None if st is None else {
                "verdict": st[0].verdict, "reason": st[0].reason, "actor": st[0].actor,
                "decidedAt": st[0].decided_at, "impliedBy": st[0].implied_by, "stale": not st[1]}
            out.append(row)
        if summary:
            await self._with_field_summaries(pr.graph_id, ChangeOrigin(branch_id=draft.id), out, None)
        if paths and out:
            await self._with_paths(pr.graph_id, ChangeOrigin(branch_id=draft.id), containment_edge_types, out, None)
        return {"entries": out, "total": len(positions), "offset": offset, "limit": limit,
                "hasMore": offset + len(page) < len(positions), "tooLarge": None}

    @staticmethod
    async def _last_content_seq(s, pr: MergeRequestORM, since: int) -> int:
        """The seq of the last content commit on a review's source branch after ``since`` (0: none).
        A pull that rewrote none of the draft's own edits (``stats.rebased`` all zero) is not
        content, nor a fork's Update from parent that wrote no rows. Past 1000 later commits, the
        oldest of them counts."""
        rows = (await s.execute(
            select(CommitORM.commit_seq, CommitORM.kind, CommitORM.stats)
            .where(CommitORM.graph_id == pr.graph_id, CommitORM.branch_id == pr.source_branch_id,
                   CommitORM.commit_seq > since)
            .order_by(CommitORM.commit_seq.desc()).limit(1001))).all()
        for seq, kind, stats in rows:
            rebased = (stats or {}).get("rebased")
            if kind not in ("pull", "sync_parent") or rebased is None or any(rebased.values()):
                return seq
        return rows[-1].commit_seq if len(rows) > 1000 else 0

    # ------------------------------------------------------------------ #
    # Where a review stands (review_state)                                #
    # ------------------------------------------------------------------ #
    @staticmethod
    async def _review_rows(s, pr_ids: Sequence[str]) -> Tuple[Dict[str, List[dict]], Dict[str, List[dict]]]:
        """Each review's requests, and its events oldest first: two reads, however many reviews."""
        requests: Dict[str, List[dict]] = {p: [] for p in pr_ids}
        events: Dict[str, List[dict]] = {p: [] for p in pr_ids}
        if not pr_ids:
            return requests, events
        ids = list(pr_ids)
        for r in (await s.execute(select(ReviewRequestORM).where(ReviewRequestORM.pr_id.in_(ids))
                                  .order_by(ReviewRequestORM.requested_at, ReviewRequestORM.subject_id))).scalars():
            requests[r.pr_id].append({"subject_type": r.subject_type, "subject_id": r.subject_id,
                                      "requested_at": r.requested_at, "requested_by": r.requested_by})
        for e in (await s.execute(select(ReviewEventORM).where(ReviewEventORM.pr_id.in_(ids))
                                  .order_by(ReviewEventORM.created_at, ReviewEventORM.id))).scalars():
            events[e.pr_id].append({"id": e.id, "actor": e.actor, "kind": e.kind, "verdict": e.verdict,
                                    "body": e.body, "head_commit_id": e.head_commit_id,
                                    "head_seq": e.head_seq, "groups": e.groups, "subjects": e.subjects,
                                    "tally": e.tally, "created_at": e.created_at})
        return requests, events

    async def _standing(self, s, pr: MergeRequestORM, requests: Optional[List[dict]] = None,
                        events: Optional[List[dict]] = None, last: Optional[int] = None) -> "review_state.Standing":
        """Where ``pr`` stands (:mod:`review_state`): its requests and events — read here when not
        given — against the source branch's last content commit since the earliest verdict (``last``,
        when the caller read it: :meth:`_last_content_seqs`)."""
        if requests is None or events is None:
            rq, ev = await self._review_rows(s, [pr.id])
            requests, events = rq[pr.id], ev[pr.id]
        if last is None:
            since = review_state.since_seq(events)
            last = await self._last_content_seq(s, pr, since) if since is not None else 0
        return review_state.standing(requests, events, last, live=pr.status not in ("merged", "closed"))

    @staticmethod
    async def _last_content_seqs(s, prs: Sequence[MergeRequestORM]) -> Dict[str, int]:
        """Each review's last content commit on its source branch (0: none), by :meth:`_last_content_seq`'s
        rule, in one read however many reviews. All of a branch's commits are read, not just those after
        its earliest verdict: a content commit before it leaves every verdict standing either way."""
        pairs = sorted({(pr.graph_id, pr.source_branch_id) for pr in prs if pr.source_branch_id})
        if not pairs:
            return {pr.id: 0 for pr in prs}
        content = text(
            "(commits.kind NOT IN ('pull', 'sync_parent') "
            "OR jsonb_typeof(commits.stats -> 'rebased') IS DISTINCT FROM 'object' "
            "OR EXISTS (SELECT 1 FROM jsonb_each(commits.stats -> 'rebased') kv "
            "WHERE kv.value NOT IN ('0', 'false', 'null', '\"\"')))")
        last = {(g, b): int(seq) for g, b, seq in (await s.execute(
            select(CommitORM.graph_id, CommitORM.branch_id, func.max(CommitORM.commit_seq))
            .where(CommitORM.graph_id.in_(sorted({g for g, _ in pairs})),
                   tuple_(CommitORM.graph_id, CommitORM.branch_id).in_(pairs), content)
            .group_by(CommitORM.graph_id, CommitORM.branch_id))).all()}
        return {pr.id: last.get((pr.graph_id, pr.source_branch_id), 0) for pr in prs}

    async def _restate(self, s, pr: MergeRequestORM, rule: ReviewRule) -> "review_state.Standing":
        """Write ``pr``'s approval status — and approved ⇄ mergeable — as its approvals now leave it
        under ``rule``: what the status filter, and a merge job handing a review back, read."""
        st = await self._standing(s, pr)
        verdict = review_state.apply_rule(st.reviewers, len(st.standing), rule)
        pr.approval_status = verdict["status"]
        pr.status = review_state.shown_status(pr.status, verdict["status"])
        pr.updated_at = _now()
        return st

    async def _set_requests(self, s, pr: MergeRequestORM, *, users: Optional[Sequence[str]] = None,
                            groups: Optional[Sequence[str]] = None, actor: Optional[str] = None):
        """Who ``pr`` asks to review it: ``users`` and ``groups`` (None leaves that kind as it is).
        Records who is newly asked and who no longer is (``review_events``), and mirrors the people
        in ``merge_requests.reviewers`` — which the reads deciding who may see a private draft use.
        Returns ``(added, removed)``, each a list of ``(type, id)``."""
        rows = (await s.execute(select(ReviewRequestORM).where(ReviewRequestORM.pr_id == pr.id))).scalars().all()
        have = {(r.subject_type, r.subject_id): r for r in rows}
        want = [k for k in have if (k[0] == "user" and users is None) or (k[0] == "group" and groups is None)]
        want += [("user", u) for u in dict.fromkeys(users or ())] + [("group", g) for g in dict.fromkeys(groups or ())]
        added = [k for k in want if k not in have]
        removed = [k for k in have if k not in want]
        now = _now()
        for k in removed:
            await s.delete(have[k])
        for kind, sid in added:
            s.add(ReviewRequestORM(pr_id=pr.id, subject_type=kind, subject_id=sid, graph_id=pr.target_graph_id,
                                   requested_by=actor, requested_at=now))
        for kind_of_event, subjects in (("requested", added), ("unrequested", removed)):
            if subjects:
                s.add(ReviewEventORM(pr_id=pr.id, graph_id=pr.target_graph_id, actor=actor or pr.actor or "system",
                                     kind=kind_of_event, created_at=now,
                                     subjects=[{"type": t, "id": i} for t, i in subjects]))
        people = [i for t, i in want if t == "user"]
        pr.reviewers = people or None
        await s.flush()
        return added, removed

    async def review_events(self, *, pr_id: str) -> List[dict]:
        """What happened on a review, oldest first: opened, who was asked (and asked again, and no
        longer), each review given — verdict, summary, the head it was of, the groups an approval
        answers for, and what the reviewer did — each verdict taken back, and merged or closed."""
        async with self._session() as s:
            pr = await s.get(MergeRequestORM, pr_id)
            if pr is None:
                raise ValueError(f"unknown pr {pr_id}")
            rows = (await s.execute(select(ReviewEventORM).where(ReviewEventORM.pr_id == pr_id)
                                    .order_by(ReviewEventORM.created_at, ReviewEventORM.id))).scalars().all()
        out = [{"kind": "opened", "actor": pr.actor, "at": pr.created_at}]
        out += [{"kind": e.kind, "actor": e.actor, "at": e.created_at, "verdict": e.verdict, "body": e.body,
                 "head_commit_id": e.head_commit_id, "subjects": e.subjects or [], "groups": e.groups or [],
                 "tally": e.tally} for e in rows]
        if pr.merged_at:
            out.append({"kind": "merged", "actor": pr.merged_by, "at": pr.merged_at})
        if pr.closed_at and pr.status == "closed":
            out.append({"kind": "closed", "actor": pr.closed_by, "at": pr.closed_at})
        return sorted(out, key=lambda e: e["at"] or "")       # stable: opened first, events in order

    @staticmethod
    async def _reviewer_tally(s, pr_id: str, actor: str) -> dict:
        """What ``actor`` did on a review so far: changes accepted and rejected, threads started."""
        by_verdict = dict((await s.execute(
            select(ReviewDecisionORM.verdict, func.count()).where(
                ReviewDecisionORM.pr_id == pr_id, ReviewDecisionORM.actor == actor)
            .group_by(ReviewDecisionORM.verdict))).all())
        threads = await s.scalar(select(func.count()).select_from(ReviewCommentORM).where(
            ReviewCommentORM.pr_id == pr_id, ReviewCommentORM.author == actor,
            ReviewCommentORM.thread_id == ReviewCommentORM.id, ReviewCommentORM.deleted_at.is_(None)))
        return {"accepted": int(by_verdict.get("accepted") or 0), "rejected": int(by_verdict.get("rejected") or 0),
                "threads": int(threads or 0)}

    @staticmethod
    async def _open_threads(s, pr_ids: Sequence[str]) -> Dict[str, int]:
        """Each review's open threads (not resolved, not deleted): one read."""
        if not pr_ids:
            return {}
        return {p: int(n) for p, n in (await s.execute(
            select(ReviewCommentORM.pr_id, func.count()).where(
                ReviewCommentORM.pr_id.in_(list(pr_ids)), ReviewCommentORM.thread_id == ReviewCommentORM.id,
                ReviewCommentORM.resolved_at.is_(None), ReviewCommentORM.deleted_at.is_(None))
            .group_by(ReviewCommentORM.pr_id))).all()}

    async def _require_approvals(self, s, pr: MergeRequestORM,
                                 rule: ReviewRule = ReviewRule()) -> "review_state.Standing":
        """The approval gate (plan §17 #5): the approvals that still hold must meet ``rule`` —
        everyone asked (a PR asking no one needs none), or N of anyone's. Returns the standing."""
        st = await self._standing(s, pr)
        verdict = review_state.apply_rule(st.reviewers, len(st.standing), rule)
        if not verdict["satisfied"]:
            pending = [m["id"] if m["type"] == "user" else f"group:{m['id']}" for m in verdict["missing"]]
            raise ApprovalRequired(pr.id, pending, stale=sorted(set(pending) & set(st.stale)),
                                   required=verdict["required"], have=verdict["have"])
        return st

    async def _review_gate(self, s, pr: MergeRequestORM, rule: ReviewRule = ReviewRule()) -> None:
        """What a review must clear to merge, before any merge work: its approvals under ``rule``
        (:class:`ApprovalRequired`); no request for changes that still holds
        (:class:`ChangesRequested`); and, where the rule says, no open thread (:class:`ThreadsOpen`)."""
        st = await self._require_approvals(s, pr, rule)
        held = st.holding
        if held:
            raise ChangesRequested(pr.id, held[0]["by"] or "")
        if rule.threads_hold:
            n = (await self._open_threads(s, [pr.id])).get(pr.id, 0)
            if n:
                raise ThreadsOpen(pr.id, n)

    # ------------------------------------------------------------------ #
    # The review inbox: who each live review waits on, and what is unread  #
    # ------------------------------------------------------------------ #
    async def review_inbox(
        self, *, workspace_id: str, viewer: "Viewer", queue: str = "needs_review",
        rule_of: Optional[Callable[[Optional[str]], Awaitable[ReviewRule]]] = None,
        q: Optional[str] = None, data_source_id: Optional[str] = None, author: Optional[str] = None,
        sort: str = "activity", limit: int = 50, offset: int = 0,
    ) -> dict:
        """A workspace's reviews as ``viewer`` works through them, in queues (:data:`INBOX_QUEUES`):

        * ``needs_review`` — they are asked (themselves, or a group of theirs no member has
          answered for since), it is not theirs, and they have not reviewed it as it is now;
        * their own (``actor``): ``sent_back`` — a request for changes holds; ``ready`` — its
          approvals meet its rule and nothing holds its merge; ``waiting`` — the rest;
        * ``open`` — every live review they may see; ``done`` — merged or closed, newest first.

        Each queue's count, and how many in it are unread: something someone else did on a review
        since ``viewer`` last looked (:meth:`mark_review_seen`), on a review they are part of.
        ``rule_of``: a data source's rule (``drafts_policy``), asked once per data source. Filters:
        ``q`` (the title, the description or the id), ``data_source_id``, ``author``. The live set is
        read whole, up to :data:`INBOX_LIVE_CAP` (``capped`` past it), in a fixed number of reads;
        ``done`` is paged in SQL. ``limit`` 0 counts only. Items are PR reads (:meth:`_pr_meta`) with
        ``unread``, ``last_activity_at`` and ``target_data_source_id``."""
        if queue not in INBOX_QUEUES:
            raise ValueError(f"unknown queue {queue!r}")
        me = viewer.actor
        rules: Dict[Optional[str], ReviewRule] = {}

        async def rule_for(ds: Optional[str]) -> ReviewRule:
            if ds not in rules:
                rules[ds] = await rule_of(ds) if rule_of is not None else ReviewRule()
            return rules[ds]

        async with self._session() as s:
            groups = await self._viewer_groups(s, viewer)

            def scoped(stmt, *, live: bool):
                stmt = stmt.join(GraphORM, GraphORM.id == MergeRequestORM.target_graph_id).where(
                    GraphORM.workspace_id == workspace_id, GraphORM.deleted_at.is_(None),
                    MergeRequestORM.status.notin_(_TERMINAL_PR_STATUS) if live
                    else MergeRequestORM.status.in_(_TERMINAL_PR_STATUS))
                if data_source_id:
                    stmt = stmt.where(GraphORM.data_source_id == data_source_id)
                if author:
                    stmt = stmt.where(MergeRequestORM.actor == author)
                if q and q.strip():
                    like = "%" + q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
                    stmt = stmt.where(or_(MergeRequestORM.title.ilike(like, escape="\\"),
                                          MergeRequestORM.description.ilike(like, escape="\\"),
                                          MergeRequestORM.id == q.strip()))
                return self._pulls_filtered(stmt, target_graph_id=None, data_source_id=None,
                                            originating_view_id=None, status=None, active_only=False,
                                            viewer=viewer, groups=groups)

            live = (await s.execute(scoped(select(MergeRequestORM, GraphORM.data_source_id), live=True)
                                    .order_by(MergeRequestORM.created_at.desc())
                                    .limit(INBOX_LIVE_CAP + 1))).all()
            capped = len(live) > INBOX_LIVE_CAP
            live = live[:INBOX_LIVE_CAP]
            prs = [pr for pr, _ in live]
            ds_of = {pr.id: ds for pr, ds in live}
            ids = [pr.id for pr in prs]
            requests, events = await self._review_rows(s, ids)
            last = await self._last_content_seqs(s, prs)
            threads = await self._open_threads(s, ids)
            said = dict((await s.execute(
                select(ReviewCommentORM.pr_id, func.max(ReviewCommentORM.created_at)).where(
                    ReviewCommentORM.pr_id.in_(ids), ReviewCommentORM.author != me,
                    ReviewCommentORM.deleted_at.is_(None)).group_by(ReviewCommentORM.pr_id))).all()) if ids else {}
            seen = dict((await s.execute(select(ReviewSeenORM.pr_id, ReviewSeenORM.seen_at).where(
                ReviewSeenORM.pr_id.in_(ids), ReviewSeenORM.user_id == me))).all()) if ids else {}
            if any(r["subject_type"] == "group" for rows in requests.values() for r in rows) and not groups:
                try:
                    groups = set(await _load_actor_groups(me))
                except GroupsUnavailable:
                    groups = set()

            members: Dict[str, List[MergeRequestORM]] = {k: [] for k in INBOX_QUEUES}
            unread: Dict[str, int] = {k: 0 for k in INBOX_QUEUES}
            flags: Dict[str, dict] = {}
            for pr in prs:
                st = review_state.standing(requests[pr.id], events[pr.id], last[pr.id])
                rule = await rule_for(ds_of[pr.id])
                verdict = review_state.apply_rule(st.reviewers, len(st.standing), rule)
                asked = review_state.asked_of(me, groups, requests[pr.id])
                mine = st.reviewed.get(me)
                others = [e["created_at"] for e in events[pr.id] if e["actor"] != me]
                if pr.actor != me:
                    others.append(pr.created_at)
                if said.get(pr.id):
                    others.append(said[pr.id])
                theirs = max(others) if others else None
                involved = bool(asked) or pr.actor == me or mine is not None
                flags[pr.id] = {
                    "unread": bool(involved and theirs and theirs > (seen.get(pr.id) or "")),
                    "last_activity_at": max([pr.updated_at or pr.created_at, theirs or ""]
                                            + [e["created_at"] for e in events[pr.id]]),
                }
                held = bool(st.holding) or bool(rule.threads_hold and threads.get(pr.id))
                inn = ["open"]
                if review_state.waits_on(me, pr.actor, asked, st):
                    inn.append("needs_review")
                if pr.actor == me:
                    inn.append("sent_back" if st.holding else "ready" if verdict["satisfied"] and not held
                               else "waiting")
                for k in inn:
                    members[k].append(pr)
                    unread[k] += flags[pr.id]["unread"]

            done_q = scoped(select(MergeRequestORM, GraphORM.data_source_id), live=False)
            counts = {k: len(v) for k, v in members.items()}
            counts["done"] = int(await s.scalar(scoped(select(func.count(MergeRequestORM.id)), live=False)) or 0)
            out = {"queue": queue, "items": [], "total": counts[queue], "counts": counts, "unread": unread,
                   "capped": capped}
            if limit <= 0:
                return out
            if queue == "done":
                page = (await s.execute(done_q.order_by(
                    (MergeRequestORM.created_at if sort == "created" else MergeRequestORM.updated_at).desc(),
                    MergeRequestORM.id.desc()).limit(limit).offset(offset))).all()
                rows = [pr for pr, _ in page]
                ds_of.update({pr.id: ds for pr, ds in page})
                requests, events = await self._review_rows(s, [pr.id for pr in rows])
                threads = await self._open_threads(s, [pr.id for pr in rows])
                for pr in rows:
                    flags[pr.id] = {"unread": False, "last_activity_at": pr.updated_at or pr.created_at}
            else:
                key = (lambda pr: pr.created_at or "") if sort == "created" else \
                    (lambda pr: flags[pr.id]["last_activity_at"] or "")
                rows = sorted(members[queue], key=key, reverse=True)[offset:offset + limit]
            for pr in rows:
                meta = await self._pr_meta(s, pr, rows=(requests[pr.id], events[pr.id]), threads=threads)
                meta.update(flags[pr.id], target_data_source_id=ds_of.get(pr.id))
                out["items"].append(meta)
            await self._name_drafts(s, out["items"])
            return out

    @staticmethod
    async def _name_drafts(s, metas: List[dict]) -> List[dict]:
        """Each review's draft name and note (what the draft says of itself, a promotion's origin
        among them), in one read for the page."""
        ids = {m["source_branch_id"] for m in metas if m.get("source_branch_id")}
        named = {bid: (name, note) for bid, name, note in (await s.execute(
            select(BranchORM.id, BranchORM.name, BranchORM.description)
            .where(BranchORM.id.in_(ids)))).all()} if ids else {}
        for m in metas:
            m["source_branch_name"], m["source_branch_note"] = named.get(m.get("source_branch_id"), (None, None))
        return metas

    async def mark_review_seen(self, *, pr_id: str, user_id: str) -> str:
        """``user_id`` looked at a review now: what others did on it until now is read."""
        async with self._session() as s:
            pr = await s.get(MergeRequestORM, pr_id)
            if pr is None:
                raise ValueError(f"unknown pr {pr_id}")
            now = _now()
            await s.execute(pg_insert(ReviewSeenORM).values(
                pr_id=pr_id, user_id=user_id, graph_id=pr.target_graph_id, seen_at=now)
                .on_conflict_do_update(index_elements=["pr_id", "user_id"], set_={"seen_at": now}))
            return now

    async def _fork_merge_base(self, s, fork) -> int:
        """The seq of the fork's ``main`` its next PR merges from: the fork's head its last merged
        PR took, as git merges from the last merged commit, else its fork point. A merge that
        recorded none (merged before the column existed, with no change) leaves the one before."""
        took = await s.scalar(select(func.max(MergeRequestORM.merged_source_seq)).where(
            MergeRequestORM.graph_id == fork.id,
            MergeRequestORM.target_graph_id == fork.fork_parent_graph_id,
            MergeRequestORM.status == "merged"))
        # Update from parent does not move it: an edit the fork made before an update is still its
        # own change since its last merged review, and what the update merged into one of those is
        # in the window too, its value then the fork's own and its parent's together.
        return fork.fork_base_commit_seq if took is None else took

    async def _fork_merge(self, s, fork, head: Optional[int] = None):
        """:meth:`_compute_fork_merge` with what its cascade reasons about around it
        (:meth:`_fork_merge_neighborhood`), and the cascade run: ``(merged, conflicts, theirs)`` as
        the merge writes them (:meth:`_squash_fork`), for every read that previews it. No conflict:
        a fork takes its parent's changes, and settles what both changed, with Update from parent."""
        merged, theirs, base = await self._compute_fork_merge(s, fork, head)
        await self._fork_merge_neighborhood(s, fork, merged, theirs, base)
        self._cascade_incident_edges(merged)
        return merged, [], theirs

    async def _fork_merge_neighborhood(self, s, fork, merged, theirs, base: int) -> None:
        """Add to a fork's SPARSE review (:meth:`_compute_fork_merge`) what the cascade and integrity
        guards reason about, each as the parent has it at ``base``, what the review is against: the
        parent's edges on each node the review deletes, and the ends of every live edge in it, the
        deleted ones too. Added to ``theirs`` alike, so each nets to nothing unless the cascade then
        deletes it. Bounded by the degree of the deleted nodes and the edges the fork changed."""
        parent_id = fork.fork_parent_graph_id
        parent_main = await self._main_branch_id(s, parent_id)
        tomb = [eid for eid, p in merged.items() if p is None]
        need = set(await self._incident_edge_ids(s, parent_id, parent_main, tomb,
                                                 as_of_seq=base)) if tomb else set()
        for _round in range(2):              # the incident edges, then the ends of every live edge
            need -= merged.keys()
            if need:
                for eid, p in (await self._values_at(s, parent_id, parent_main, need, base)).items():
                    merged[eid] = theirs[eid] = p
            need = {e for p in merged.values() if p for e in _edge_src_tgt(p) if e}

    async def _compute_fork_merge(self, s, fork, head: Optional[int] = None):
        """A fork's review as its merge writes it, O(changed): the fork's own changes since its last
        merged review (:meth:`_fork_merge_base`) — its rows in ``(merge base, head]``, never its
        parent's window — each the fork's value at ``head`` (its head now when None) against the
        parent's at the base the fork agrees with there (:meth:`_fork_agreed_base`), which the merge
        requires to be the parent's head. Every difference is a change: Update from parent settled
        what both changed on the fork's side. Returns SPARSE ``(merged, theirs, base)``;
        :meth:`_fork_merge` adds what is around them."""
        parent = await s.get(GraphORM, fork.fork_parent_graph_id)
        if parent is None:
            raise ValueError("fork parent missing")
        # A missing fork base is a corrupt fork row, not an empty genesis — merging against
        # base 0 would treat the entire parent history as the fork's addition. Fail loud.
        if fork.fork_base_commit_seq is None:
            raise ValueError(
                f"fork {fork.id} missing fork_base_commit_seq — refusing merge against empty base")
        parent_main = await self._main_branch_id(s, parent.id)
        fork_main = await self._main_branch_id(s, fork.id)
        head = fork.main_head_commit_seq if head is None else head
        base = await self._fork_agreed_base(s, fork, head)
        changed = await self._own_window(s, fork.id, fork_main, await self._fork_merge_base(s, fork),
                                         head)
        ours = await self._values_at(s, fork.id, fork_main, changed, head)
        theirs = await self._values_at(s, parent.id, parent_main, changed, base)
        return _collapse_empty_payloads({eid: ours.get(eid) for eid in changed}), theirs, base

    @staticmethod
    async def _own_window(s, graph_id: str, branch_id: str, lo: int, hi: int) -> set:
        """Entity ids a branch's own commits in ``(lo, hi]`` touched — its rows alone, where
        :meth:`_changed_in_window` adds a fork's parent's between its bases."""
        changed: set = set()
        for model in (NodeVersionORM, EdgeVersionORM):
            changed.update((await s.execute(select(model.entity_id).where(
                model.graph_id == graph_id, model.branch_id == branch_id, model.commit_seq > lo,
                model.commit_seq <= hi).distinct())).scalars().all())
        return changed

    # ------------------------------------------------------------------ #
    # Reads / audit                                                       #
    # ------------------------------------------------------------------ #
    async def main_branch_id(self, graph_id: str) -> str:
        """Public accessor for a graph's ``main`` branch id."""
        async with self._session() as s:
            return await self._main_branch_id(s, graph_id)

    async def publish_outcome(self, *, graph_id: str, commit_id: Optional[str],
                              at_revision: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """What a publish or merge which answered ``commit_id`` did to ``main``:

        * ``published``: it landed as that commit (``commit_id``), and ``revision_id`` is the
          commit's sequence number on ``main`` — what ``asOfSeq`` reads ``main`` as of;
        * ``unchanged``: ``main`` held what it carried already, so it wrote no commit and ``main``
          did not move. ``commit_id`` is ``main``'s head, the commit that already holds it (not
          one this made), and ``revision_id`` that commit's sequence number. So too for a
          ``commit_id`` that is not on ``main``, such as the draft's own head an older publish
          answered. ``at_revision``, the revision an answer recorded when it ran, names the commit
          at that revision instead of the head now.

        ``None`` for a graph that is gone."""
        async with self._session() as s:
            graph = await s.get(GraphORM, graph_id)
            if graph is None:
                return None
            main_id = await self._main_branch_id(s, graph_id)
            if commit_id:
                seq = await s.scalar(select(CommitORM.commit_seq).where(
                    CommitORM.graph_id == graph_id, CommitORM.id == commit_id,
                    CommitORM.branch_id == main_id))
                if seq is not None:
                    return {"outcome": "published", "commit_id": commit_id, "revision_id": int(seq)}
            seq = int(graph.main_head_commit_seq or 0) if at_revision is None else int(at_revision)
            held_by = await s.scalar(select(CommitORM.id).where(
                CommitORM.graph_id == graph_id, CommitORM.branch_id == main_id,
                CommitORM.commit_seq == seq))
            return {"outcome": "unchanged", "commit_id": held_by, "revision_id": seq}

    async def materialize_state(
        self, *, graph_id: str, branch_id: str, as_of_seq: Optional[int] = None,
        viewer: Optional[Viewer] = None,
    ) -> Dict[str, Dict[str, dict]]:
        """Node/edge payloads for a branch (fork-aware composition). ``as_of_seq``
        reconstructs the state at ``commit_seq <= as_of_seq`` (time-travel); ``None``
        is the branch's current head.

        Read straight from the version store (the source of truth); the FalkorDB
        projection is the hot read path and sits behind the same API.
        """
        async with self._session() as s:
            branch = await self._get_branch(s, graph_id, branch_id)
            await self._assert_branch_readable(s, branch, viewer)
            self._require_changes(branch)
            state = (
                await self._composed_state(s, graph_id, branch_id)
                if as_of_seq is None
                else await self._composed_state_as_of(s, graph_id, branch_id, as_of_seq)
            )
            nodes, edges = {}, {}
            for eid, p in state.items():
                if p is None:
                    continue
                (edges if _is_edge_payload(p) else nodes)[eid] = p
            return {"nodes": nodes, "edges": edges}

    async def schema_counts(self, *, graph_id: str, branch_id: str) -> Optional[Dict[str, object]]:
        """``main``'s live nodes and edges by type, its nodes' names by type and the tags they
        carry, counted in Postgres from its head pointers — what a schema panel shows, without
        loading every entity into this process as :meth:`materialize_state` does:
        ``{"nodes": {type: n}, "edges": {type: n}, "names": [(type, name)], "tags": {tag: n}}``.

        ``names`` holds the first three names of each type among the first
        ``_SCHEMA_SAMPLE_ROWS`` nodes by id, in id order: on a smaller graph, exactly the names the
        whole state gives first. ``None`` where the head pointers don't hold the whole state: a
        draft's fall back to ``main`` for what it didn't change, and a fork's to its parent. The
        answer is kept for the head it counted (``_schema_counts_cache``): every reader between two
        commits asks the same question."""
        async with self._session() as s:
            graph = await s.get(GraphORM, graph_id)
            if (graph is None or graph.fork_parent_graph_id
                    or branch_id != await self._main_branch_id(s, graph_id)):
                return None
            key = (graph_id, graph.main_head_commit_seq)
            if key in _schema_counts_cache:
                _schema_counts_cache.move_to_end(key)
                return _schema_counts_cache[key]
            conn = await s.connection()
            at = {"graph_id": graph_id, "branch_id": branch_id}
            nodes = dict((await conn.execute(_COUNT_NODE_TYPES, at)).all())
            edges = dict((await conn.execute(_COUNT_EDGE_TYPES, at)).all())
            tags = dict((await conn.execute(_COUNT_TAGS, at)).all())
            names: List[Tuple[Optional[str], str]] = []
            named: Dict[Optional[str], int] = {}
            for typ, name in (await conn.execute(
                    _NAMES_BY_ID, {**at, "rows": _SCHEMA_SAMPLE_ROWS})).all():
                if name and named.get(typ, 0) < 3:
                    named[typ] = named.get(typ, 0) + 1
                    names.append((typ, name))
        counts = {"nodes": nodes, "edges": edges, "names": names, "tags": tags}
        _schema_counts_cache[key] = counts
        while len(_schema_counts_cache) > _SCHEMA_COUNTS_KEPT:
            _schema_counts_cache.popitem(last=False)
        return counts

    async def state_at_commit(
        self, *, graph_id: str, commit_id: str, viewer: Optional[Viewer] = None,
    ) -> Dict[str, Dict[str, dict]]:
        """Full branch state as of a specific commit (time-travel by commit id)."""
        async with self._session() as s:
            c = await s.get(CommitORM, (graph_id, commit_id))
            if c is None:
                raise ValueError(f"unknown commit {commit_id}")
            branch_id, seq = c.branch_id, c.commit_seq
            await self._assert_branch_readable(s, await self._get_branch(s, graph_id, branch_id), viewer)
        return await self.materialize_state(graph_id=graph_id, branch_id=branch_id, as_of_seq=seq)

    @staticmethod
    async def _projection_quarantine(s, graph_id: str, sample: int = 20) -> Optional[Dict[str, object]]:
        """The entities a projection pass could not write on their own, held so the rest of its
        window published (``projection_quarantine``): how many, and the oldest ``sample`` with
        why. None when there are none."""
        from .models import ProjectionQuarantineORM as Q
        count = (await s.execute(select(func.count()).select_from(Q)
                                 .where(Q.graph_id == graph_id))).scalar_one()
        if not count:
            return None
        rows = (await s.execute(select(Q).where(Q.graph_id == graph_id)
                                .order_by(Q.first_at).limit(sample))).scalars().all()
        return {"count": int(count), "entities": [
            {"statement": r.statement, "entityKind": r.entity_kind, "entityKey": r.entity_key,
             "error": r.error, "attempts": r.attempts, "firstAt": r.first_at, "lastAt": r.last_at}
            for r in rows]}

    async def note_rollup_ask(self, graph_id: str, outcome: Optional[str]) -> None:
        """Record how an ask for a graph's lineage-summaries build went. ``active`` (a job was
        already running, which may have read the graph before the change that asked) and
        ``unreachable`` keep it owed, in ``projection_state.rollup_state``, for the liveness loop
        to ask again; anything else (``queued``, ``refused``, None: nothing to ask for) clears it.
        What a full seed owes the job (``moved``, which its publish hands over) stays either way.
        Never raises: an ask that can't be recorded is made again by the next change that hands
        the summaries over."""
        try:
            async with self._session() as s:
                ps = await s.get(ProjectionStateORM, graph_id)
                if ps is None:
                    return
                state = ps.rollup_state if isinstance(ps.rollup_state, dict) else {}
                moved = state.get("moved")
                kept = {"moved": moved} if moved else {}
                if outcome not in ("active", "unreachable"):
                    if ps.rollup_state != (kept or None):
                        ps.rollup_state = kept or None
                    return
                now = _now()
                ps.rollup_state = {"pending": outcome, "asked": now,
                                   "since": state.get("since") or now, **kept}
        except Exception:                                # pragma: no cover - infra
            logger.warning("the rollup ask for %s (%s) was not recorded", graph_id, outcome,
                           exc_info=True)

    async def projection_watermark(self, graph_id: str) -> Dict[str, object]:
        """Read freshness for a graph's FalkorDB projection — attached to reads so
        a client knows whether it's seeing the latest committed `main`.

        A fork has no projection: it reads through its root's store (``reads_through``, the root's
        graph id), so its watermark is its root's — the root's revisions, freshness and state —
        naming no key, owning none: nothing reads a fork's key through it, and no screen shows a
        fork behind on a projection it does not have. Its route is where its reads come from
        (``reads_from``, :meth:`fork_reads_from`): past the ceiling its own layered reads in
        Postgres serve its main, whatever the root's projection holds. Residency (doc 17): the
        state is its root's, and a fork has no class of its own (``residency`` None)."""
        async with self._session() as s:
            graph = await s.get(GraphORM, graph_id)
            root = graph
            while root is not None and root.fork_parent_graph_id:
                parent = await s.get(GraphORM, root.fork_parent_graph_id)
                if parent is None:              # purged under it (an earlier release did)
                    raise ValueError(f"the graph fork {root.id} was forked from is gone")
                root = parent
        if root is not None and root.id != graph_id:
            wm = await self.projection_watermark(root.id)
            reads_from = await self.fork_reads_from(graph_id)
            # A fork lays its patch set over its root's store at the version the root's key serves,
            # while the key holds exactly that (ContextEngine._fork_main_reader, fork_serving_seq);
            # else the fork reads its root from Postgres.
            on_store = reads_from != "postgres" and fork_serving_seq(
                wm["served"], wm["fresh"], wm["status"], wm["window_rows"],
                wm["last_error"]) is not None
            if not on_store:
                wm["served"] = wm["served_revision"] = None
            wm["read_route"] = {**wm["read_route"], "main": "falkordb" if on_store else "postgres"}
            return {**wm, "reads_through": root.id, "reads_from": reads_from,
                    "falkor_graph_name": None, "falkor_provider": None,
                    "owns_falkor_graph": False, "retired_keys": [], "external_drift": None,
                    "residency": None, "candidate": None}
        async with self._session() as s:
            graph = await s.get(GraphORM, graph_id)
            ps = await s.get(ProjectionStateORM, graph_id)
            committed = graph.main_head_commit_seq if graph else 0
            # What a pass retries: an evicted, waiting or trashed graph's are not (a load's full
            # seed clears them, or the purge).
            quarantine = (await self._projection_quarantine(s, graph_id)
                          if getattr(ps, "quarantine_next_at", None)
                          and ps.status not in ("evicted", "waiting_capacity")
                          and graph is not None and graph.deleted_at is None else None)
            projected = ps.projected_commit_seq if ps else 0
            status = ps.status if ps else "idle"
            fresh = serves_head(projected, committed, status)
            # The graph's read mode, graph → workspace → platform: ``latest`` serves the key only
            # at the head.
            await build_policy.resolve()
            mode = _read_mode(ps, graph)
            served = serving_seq(projected, committed, status, ps.served_commit_seq if ps else None,
                                 mode.max_lag)
            # The revision each side is at — the main commit with that seq (one indexed read). The
            # sync indicators show it, so "version #12" can be matched to a commit in History.
            revisions: Dict[int, CommitORM] = {}
            if graph and (committed or projected or served):
                main_id = await self._main_branch_id(s, graph_id)
                rows = (await s.execute(
                    select(CommitORM).where(
                        CommitORM.graph_id == graph_id, CommitORM.branch_id == main_id,
                        CommitORM.commit_seq.in_({committed, projected, served or 0}),
                    )
                )).scalars().all()
                revisions = {int(c.commit_seq): c for c in rows}

            def _rev(seq: int) -> Optional[Dict[str, object]]:
                c = revisions.get(int(seq))
                return None if c is None else {
                    "commit_id": c.id, "created_at": c.created_at,
                    "actor": c.actor, "message": c.message,
                }
            return {
                "committed_revision": _rev(committed),
                "projected_revision": _rev(projected),
                # The version reads of main are served at (``serving_seq``): the head, or, while
                # the projection catches up or rebuilds, the version the key last published. None:
                # reads of main go to Postgres.
                "served": served,
                "served_revision": None if served is None else _rev(served),
                "committed": committed,
                "projected": projected,
                "target": ps.target_commit_seq if ps else 0,
                "status": status,
                "falkor_graph_name": ps.falkor_graph_name if ps else None,
                "falkor_provider": ps.falkor_provider if ps else None,
                "fresh": fresh,
                # Where reads go, by ContextEngine.for_workspace's rule: main from FalkorDB while
                # its key serves a version of it (``served``), else Postgres; a draft always
                # overlays whatever serves main.
                "read_route": {"main": "falkordb" if served is not None else "postgres",
                               "drafts": "overlay"},
                # What its readers get while a newer version lands (``config.READ_MODES``): the
                # mode in force; the one chosen, and where (graph, workspace, platform, env or
                # default); and why they differ (``{code, text, fix}``: Keep serving, switch when
                # ready updates in place while New-version builds are off, ``builds_off``, or on a
                # connected graph, ``connected_graph``).
                "read_mode": mode.effective,
                "read_mode_declared": mode.declared,
                "read_mode_source": mode.source,
                "read_mode_why": list(mode.why),
                # Failure reason + last success + live full-reseed progress — the Data
                # health UI needs these to converge to an honest done/failed state.
                "last_error": ps.last_error if ps else None,
                "last_projected_at": ps.last_projected_at if ps else None,
                "progress_done": ps.progress_done if ps else None,
                "progress_total": ps.progress_total if ps else None,
                # The version rows of a window written a page at a time, in flight: eviction leaves
                # the graph alone until it lands, and a fork reads its root from Postgres meanwhile.
                "window_rows": ps.window_rows if ps else None,
                # A new version built beside the serving key, while one is (``candidates.block``):
                # the serving key keeps serving ``served`` whole meanwhile.
                "candidate": candidates.block(ps) if ps else None,
                # Whose key it is, the fencing epoch, and the poll's backoff — so a graph backing
                # off can be told from a wedged one. A liveness reset records its reason in
                # last_error with this prefix (FalkorProjector.check_liveness).
                "owns_falkor_graph": bool(ps.owns_falkor_graph) if ps else False,
                "epoch": ps.epoch if ps else 0,
                "failed_attempts": ps.failed_attempts if ps else 0,
                "next_retry_at": ps.next_retry_at if ps else None,
                "liveness_error": (ps.last_error if ps and (ps.last_error or "").startswith("liveness:")
                                   else None),
                # Old platform keys a move left, waiting to be dropped (move_projection).
                "retired_keys": list(ps.retired_keys or []) if ps else [],
                # What a customer's key holds that history doesn't, kept and flagged.
                "external_drift": ps.external_drift if ps else None,
                # Its property names as its last update left them (``projection_state``).
                "property_names": ps.property_names if ps else None,
                # Entities a pass could not write on their own, held so the rest published.
                "quarantine": quarantine,
                # Residency (doc 17): the class a system admin set, whether the key is in
                # FalkorDB (resident, evicted, rehydrating: being loaded, waiting_capacity: its
                # master has no room for it yet), why it was evicted, its last read and its size.
                "residency": ps.residency if ps else "standard",
                "residency_state": residency_state_of(
                    status, projected, ps.falkor_graph_name if ps else None, graph_id),
                "evicted_reason": ps.evicted_reason if ps else None,
                "last_read_at": ps.last_read_at if ps else None,
                "size_bytes": ps.size_bytes if ps else None,
                # When its load in flight started; a load has no timeout.
                "rehydrating_since": (ps.rehydrating_since if ps and status == "rehydrating"
                                      else None),
            }

    async def set_read_mode(self, graph_id: str, mode: Optional[str], *,
                            actor: Optional[str] = None, reason: Optional[str] = None,
                            source: str = "api", session=None,
                            on_change: Optional[Callable[[Any, Optional[str]],
                                                         Awaitable[None]]] = None,
                            check: Optional[Callable[..., Awaitable[None]]] = None,
                            ) -> Tuple[bool, Optional[str]]:
        """Set what a graph's readers get while a newer version lands (``config.READ_MODES``), or
        None for its workspace's or the platform's: ``(found, the graph's own mode before)``;
        nothing is saved for a graph with no projection state (not found). Saved as the graph's
        value in the settings store (``reads.mode`` at its data source, by ``actor`` for
        ``reason``, ``source`` as the store records it), in ``session`` (the management
        database's; else one of its own), under the store's writer lock, so saves go one at a time
        and the last one wins. In the same transaction it is written through to
        ``projection_state.read_mode``, for the previous image, and ``on_change(session, before)``
        runs when the graph's own mode changed (the route's activity record). ``check(session,
        scope, scope_id, changes)`` runs under the lock before anything is saved, and refuses by
        raising (``settings.service.checker``: the platform's lock among the rest). Then the
        graph's route is announced and this process reads the settings again: the next read in
        any process goes by it."""
        if mode is not None and mode not in config.READ_MODES:
            raise ValueError(f"unknown read mode {mode!r}")
        async with self._session() as s:
            graph = await s.get(GraphORM, graph_id)
            ps = await s.get(ProjectionStateORM, graph_id)
            if graph is None or ps is None:
                return False, None
            data_source_id, held = graph.data_source_id, ps.read_mode
        from backend.app.db.engine import get_async_session
        from backend.app.services.settings import effective, effects, legacy, registry, store

        domain = registry().DOMAIN
        async with (contextlib.nullcontext(session) if session is not None
                    else get_async_session()) as ms:
            await store.lock(ms, domain)
            row = next((r for r in await store.read_scope(ms, domain, "graph", data_source_id)
                        if r.key == "reads.mode"), None)
            # Until the graphs' own values are in the store, a graph's own mode is the one its
            # projection state holds (``legacy.graph_values_imported``).
            before = (row.value if row is not None
                      else None if legacy.graph_values_imported() else held)

            async def through(sess, change_set) -> None:
                await legacy.write_through(sess, change_set)
                if not change_set.applied and held != mode:
                    # The store holds it already, but the graph store doesn't (a mode only the
                    # graph store held, cleared before the graphs' values were copied): there too.
                    async with self._session() as gs:
                        (await gs.get(ProjectionStateORM, graph_id)).read_mode = mode
                if on_change is not None and before != mode:
                    await on_change(sess, before)

            changes = [store.Change("reads.mode", "graph", data_source_id,
                                    row.version if row is not None else 0, value=mode)]
            if check is not None:
                await check(ms, "graph", data_source_id, changes)
            change_set = await store.apply(ms, domain, changes, actor=actor, reason=reason,
                                           source=source, before_commit=through)
        await effects.after_save(change_set)
        await effective.refresh(strict=True)
        return True, before

    async def residency_state(self, graph_id: str) -> Optional[Dict[str, object]]:
        """What a read needs to know of a graph's residency (doc 17), in one small read: its
        projection ``status``, its class (``residency``), its measured ``size_bytes``, the head it
        is at (``committed``), and its store — ``projected``, ``fresh`` (:func:`serves_head`), the
        version it serves reads of main at (``serving``, :func:`serving_seq`), whether a window is
        in flight or a pass failed (``window_rows``, ``last_error``: :func:`fork_serving_seq`) and
        its pin. None for a graph with no projection row."""
        async with self._session() as s:
            row = (await s.execute(
                select(ProjectionStateORM.status, ProjectionStateORM.residency,
                       ProjectionStateORM.size_bytes, GraphORM.main_head_commit_seq,
                       ProjectionStateORM.projected_commit_seq, ProjectionStateORM.falkor_provider,
                       ProjectionStateORM.falkor_graph_name, ProjectionStateORM.served_commit_seq,
                       ProjectionStateORM.window_rows, ProjectionStateORM.last_error,
                       ProjectionStateORM.read_mode, GraphORM.workspace_id,
                       GraphORM.data_source_id, ProjectionStateORM.owns_falkor_graph)
                .join(GraphORM, GraphORM.id == ProjectionStateORM.graph_id)
                .where(ProjectionStateORM.graph_id == graph_id))).first()
        if row is None:
            return None
        await build_policy.resolve()
        mode = build_policy.read_mode_for(workspace_id=row[11], data_source_id=row[12],
                                          platform_copy=bool(row[13]), own=row[10])
        return {"status": row[0], "residency": row[1], "size_bytes": row[2], "committed": row[3],
                "projected": row[4], "fresh": serves_head(row[4], row[3], row[0]),
                "serving": serving_seq(row[4], row[3], row[0], row[7], mode.max_lag),
                "window_rows": row[8], "last_error": row[9],
                "falkor_provider": row[5], "falkor_graph_name": row[6]}

    async def clear_external_changes(self, graph_id: str, seen_at: Optional[str] = None) -> None:
        """What the graph held that history didn't has been brought into it: the flag goes,
        whichever check raised it (``projection_state.external_drift``) — the flag as it was when
        the graph was read (``seen_at``, its ``at``; None: there was none). One raised since, say
        by a writer's notification that arrived during the read, stays: what it reports may not
        be in what was read."""
        at = ProjectionStateORM.external_drift["at"].astext
        async with self._session() as s:
            await s.execute(update(ProjectionStateORM)
                            .where(ProjectionStateORM.graph_id == graph_id,
                                   func.coalesce(at, "") == (seen_at or ""))
                            .values(external_drift=None)
                            .execution_options(synchronize_session=False))

    async def ensure_projection_target(
        self, *, graph_id: str, falkor_graph_name: str, provider_aliases: Sequence[str] = (),
    ) -> Optional[str]:
        """Pin an UNPINNED graph's FalkorDB projection to ``falkor_graph_name`` (the data source's
        real graph — the one the canvas reads). Self-healing: graphs auto-created before the name was
        injected have no pin, or the orphan ``gv_<id>`` that nothing reads, so merged main state never
        surfaces. A graph pinned to any other key keeps it: ``projection_state`` is authoritative and
        a pinned key changes only through :meth:`move_projection`.
        Re-pointing here and resetting ``projected_commit_seq`` to 0 makes the next projection replay
        the full committed ``main`` window ``(0, target]`` into the real graph — idempotent
        MERGE/DETACH DELETE, so it converges to exactly committed main (deletes included), once.
        Returns the OLD name when it changed (so the caller can drop the now-orphaned graph), else
        ``None``. A fork is left untouched — it has no FalkorDB graph of its own.

        Refused (:class:`ConcurrencyError`) while the graph's "enable version control" job is
        unfinished, and when another versioned graph already projects into ``falkor_graph_name``
        through the graph's provider or one of ``provider_aliases``, the providers on its server
        (:meth:`_claim_projection_key`)."""
        async with self._session() as s:
            graph = await s.get(GraphORM, graph_id)
            if graph is None or graph.fork_parent_graph_id is not None:
                return None
            ps = await s.get(ProjectionStateORM, graph_id)
            if ps is None or ps.falkor_graph_name == falkor_graph_name:
                return None
            await self._assert_not_bootstrapping(s, graph_id)
            # projection_state is authoritative: only an unpinned graph (NULL, or the gv_<id>
            # placeholder nothing reads) is healed; a pinned key changes only through move_projection.
            if ps.falkor_graph_name not in (None, f"gv_{graph_id}"):
                return None
            await self._claim_projection_key(s, falkor_graph_name, ps.falkor_provider,
                                             provider_aliases=provider_aliases,
                                             exclude_graph_id=graph_id)
            old = ps.falkor_graph_name
            ps.falkor_graph_name = falkor_graph_name
            ps.projected_commit_seq = 0      # replay full main into the real graph on the next projection
            ps.served_commit_seq = None      # which holds no version of it yet
            ps.epoch = ProjectionStateORM.epoch + 1     # a pass in flight must not write over it
            return old

    async def request_projection_rebuild(self, graph_id: str) -> bool:
        """Force the next projection pass to replay ALL of committed ``main`` from Postgres —
        the operational "rebuild the read cache from the source of truth" primitive. Resets
        ``projected_commit_seq`` to 0 and ``target_commit_seq`` to the current committed head,
        and flips ``status`` to ``rebuilding``; the next :meth:`FalkorProjector.project_graph`
        then does a clean wipe + full reseed (which re-fires the ``on_rollups_stale`` hook, so
        derived rollups rebuild too — no extra work here).

        Idempotent and race-safe: returns ``False`` WITHOUT touching state when a projection or
        rebuild is already in flight (``status in {projecting, rebuilding}`` and still behind its
        target), so a double-click or a poll-loop overlap can't rewind an in-progress apply. Takes
        the same per-graph advisory lock the main-advancing writes take, so two concurrent rebuild
        requests serialise on the watermark reset.

        Refused (:class:`ConcurrencyError`) while the graph's "enable version control" job is
        unfinished: a rebuild would wipe the data source's own FalkorDB graph and reseed it from a
        main parked at genesis. ``False`` for a fork, which has no FalkorDB copy to rebuild.

        An evicted graph (or one waiting for room) is left as it is and its load asked for instead,
        for the capacity loop to admit (``residency.request_load``) — whatever the Graph residency
        switch says: off, the loop brings such graphs back through admission too. A load in flight
        is a rebuild already running.

        A graph that reads ``beside`` (New-version builds on, ``buildForRebuilds`` on) on a key the
        platform owns, idle and serving a version (:func:`_beside_ok`), has its rebuild built beside
        that key instead (``candidates``): a new key seeded from Postgres while its readers keep
        exactly the version they have, then switched to; dropped, the rebuild is made in place, as
        here (``drop_candidate``). A build in flight: a window's is replaced (its key retired at
        once), a rebuild's is already running (False), and a move's rebuilds too, its raw layer
        coming from Postgres anyway (False when it already does)."""
        policy = await build_policy.resolve()
        switch_on = await build_policy.switch_state()
        async with self._session() as s:
            await self._lock_graph(s, graph_id)
            await self._assert_not_bootstrapping(s, graph_id)
            ps = (await s.execute(
                select(ProjectionStateORM).where(ProjectionStateORM.graph_id == graph_id)
                .with_for_update().execution_options(populate_existing=True)
            )).scalar_one_or_none()
            graph = await s.get(GraphORM, graph_id)
            if ps is None or graph is None or graph.fork_parent_graph_id:
                return False
            if ps.status == "rehydrating":
                return False
            if ps.status in ("evicted", "waiting_capacity"):
                from .residency import request_load
                await request_load(graph_id)
                return True
            build = ps.candidate_state if isinstance(ps.candidate_state, dict) else None
            decided = candidates.on_request(build, reason="rebuild")
            if decided == "keep":
                return False
            if decided == "upgrade":
                ps.candidate_state = {**build, "rebuild": {"cause": "operator", "why": None},
                                      "rollupsStale": True}
                return True
            if ps.status in ("projecting", "rebuilding") and ps.projected_commit_seq < ps.target_commit_seq:
                return False
            beside = candidates.beside_wanted(
                read_mode=_read_mode(ps, graph).effective, switch_on=switch_on,
                for_rebuilds=policy["buildForRebuilds"]) and _beside_ok(ps, graph,
                                                                        reason="rebuild")
            _forget_build(ps)          # a window's build: the rebuild supersedes it
            if not beside:
                _rebuild_in_place(ps, graph.main_head_commit_seq, cause="operator")
                return True
            serving = ps.falkor_graph_name
            _record_build(
                ps, state=candidates.new_state("rebuild", now=_now(),
                                               rebuild={"cause": "operator"}),
                name=keymigrate.build_key(serving, {serving, *(
                    e.get("name") for e in ps.retired_keys or [])}),
                provider=ps.falkor_provider)
        from backend.app.jobs.metrics import increment
        increment("graphver_builds_total", step="queued")
        return True

    async def record_rebuild(self, graph_id: str, *, epoch: int, policy, switch_on: Optional[bool],
                             cause: str, why: str, summaries_moved: bool = False) -> bool:
        """Build beside the serving key the rebuild the pass at ``epoch`` escalated to on its own
        (``FalkorProjector._escalate``: ``cause`` drift or failures, ``why``), when the policy
        (``candidates.beside_wanted``, from ``policy`` and ``switch_on``, read by the caller) and
        the row (:func:`_beside_ok`) want it: readers keep the version the key serves, and forks
        read their root from Postgres (the last error says why) until the switch. The summaries a
        window that escalated moved are owed the batch job (``rollup_state.moved``), as the
        rebuild in place would owe them, so that one keeps them if the build is dropped. False,
        nothing written, when the epoch moved, a build exists, or either says in place. The policy
        is asked first, without the graph's lock: a graph that does not read ``beside`` answers at
        once, so its rebuild in place never waits on that lock."""
        async with self._session() as s:
            row = (await s.execute(
                select(GraphORM.workspace_id, GraphORM.data_source_id,
                       ProjectionStateORM.owns_falkor_graph, ProjectionStateORM.read_mode)
                .join(ProjectionStateORM, ProjectionStateORM.graph_id == GraphORM.id)
                .where(GraphORM.id == graph_id))).first()
        if row is None or not candidates.beside_wanted(
                read_mode=build_policy.read_mode_for(
                    workspace_id=row.workspace_id, data_source_id=row.data_source_id,
                    platform_copy=bool(row.owns_falkor_graph), own=row.read_mode).effective,
                switch_on=switch_on, for_rebuilds=policy["buildForRebuilds"]):
            return False
        async with self._session() as s:
            await self._lock_graph(s, graph_id)
            graph = await s.get(GraphORM, graph_id)
            ps = (await s.execute(
                select(ProjectionStateORM).where(ProjectionStateORM.graph_id == graph_id)
                .with_for_update().execution_options(populate_existing=True)
            )).scalar_one_or_none()
            if (ps is None or ps.epoch != epoch or ps.candidate_state is not None
                    or not candidates.beside_wanted(
                        read_mode=_read_mode(ps, graph).effective,
                        switch_on=switch_on, for_rebuilds=policy["buildForRebuilds"])
                    or not _beside_ok(ps, graph, reason="rebuild")):
                return False
            serving = ps.falkor_graph_name
            _record_build(
                ps, state=candidates.new_state("rebuild", now=_now(),
                                               rebuild={"cause": cause, "why": why}),
                name=keymigrate.build_key(serving, {serving, *(
                    e.get("name") for e in ps.retired_keys or [])}),
                provider=ps.falkor_provider,
                last_error=f"rebuilding beside on its own: {why}"[:500])
            ps.pressure_failures = 0
            if summaries_moved:
                state = ps.rollup_state if isinstance(ps.rollup_state, dict) else {}
                ps.rollup_state = {**state, "moved": _now()}
        return True

    async def move_projection(self, *, graph_id: str, provider: str, key: str, actor: str,
                              shard_map: dict, admitted: bool = False) -> Dict[str, object]:
        """Move a graph's projection to FalkorDB key ``key`` on ``provider`` (doc 14 §6
        KeyMigration, phase 1: a reseed move). Swaps the pin, bumps the epoch so a pass in flight
        cannot publish over it, and lowers the watermark to 0 (``reseeding``), so the next pass
        reconciles all of committed main into the new key while reads fall back to Postgres. The
        old key is appended to ``retired_keys``, to be dropped once the new key has caught up and
        ``retireGraceSecs`` (New-version builds) have passed; until then a move back onto it is
        allowed, and takes it off that list.

        Only keys the platform owns move: an unpinned graph and a graph still projecting into the
        customer's own key are refused (:class:`ProjectionNotAdopted`), and nothing is written. The
        target must be this graph's own platform key or one of its retired keys
        (:class:`ProjectionKeyInvalid`), and no other graph's pin (:class:`ProjectionKeyInUse`).
        Moving to the current pin changes nothing (``changed: False``). Refused
        (:class:`ConcurrencyError`) while the graph's "enable version control" job is unfinished.
        No FalkorDB I/O: the caller checks the key is free there and schedules the reseed. A graph
        that is not in FalkorDB — whatever the Graph residency switch says — only changes its pin,
        and its load is asked for again (``residency.request_load``) to seed the new key once
        admitted; a load in flight is fenced off and the graph is evicted again, to wait its turn.

        A graph that reads ``beside`` (New-version builds on, ``buildForRebuilds`` on), idle and
        serving a version it holds whole with no window part-written (:func:`_beside_ok`), has the
        move built beside instead (``candidates``, ``beside``): the new key is seeded from Postgres
        while readers keep the version they have, then switched to; nothing retires until the
        switch (``retiring`` None). ``admitted``: the caller admitted the seed's room with the
        request, under the capacity lock, so the build starts seeding; otherwise it is admitted on
        its first step. Dropped, the move is made in place, as here (``drop_candidate``). A build
        in flight: the same move answers ``changed: False`` with it (``building``); a move back to
        the pin cancels it (``cancelled``), and a rebuild the move carried goes on, built beside
        (``building``) or made in place (:func:`_rebuild_after_move`); any other move replaces it,
        its key retired at once (a rebuild's carried on by the move that replaces it). A move's
        build onto a key waiting out its grace takes that key off ``retired_keys`` and keeps its
        entry, which goes back as it was should the build be cancelled or replaced
        (:func:`_forget_build`)."""
        policy = await build_policy.resolve()
        switch_on = await build_policy.switch_state()
        default = config.DEFAULT_FALKOR_PROVIDER
        out = False                      # not in FalkorDB under residency: its load is asked for
        entry, building, cancelled = None, None, None
        try:
            async with self._session() as s:
                await self._lock_graph(s, graph_id)
                graph = await s.get(GraphORM, graph_id)
                if graph is None or graph.deleted_at is not None:
                    raise ValueError(f"unknown graph {graph_id}")
                await self._assert_not_bootstrapping(s, graph_id)
                ps = (await s.execute(
                    select(ProjectionStateORM).where(ProjectionStateORM.graph_id == graph_id)
                    .with_for_update().execution_options(populate_existing=True)
                )).scalar_one_or_none()
                if ps is None:
                    raise ValueError(f"unknown graph {graph_id}")
                cur = {"providerId": ps.falkor_provider or default, "key": ps.falkor_graph_name}
                tgt = {"providerId": provider, "key": key}
                build = ps.candidate_state if isinstance(ps.candidate_state, dict) else None
                decided = candidates.on_request(build, reason="move", target=tgt, pin=cur)
                if cur == tgt and decided == "cancel":
                    cancelled = build["id"]
                    _forget_build(ps)      # its key is retired at once, or as it was before
                    if build.get("rebuild"):
                        # The move goes; a rebuild it carried does not.
                        kept = _rebuild_after_move(
                            ps, graph, build["rebuild"], beside=candidates.beside_wanted(
                                read_mode=_read_mode(ps, graph).effective,
                                switch_on=switch_on, for_rebuilds=policy["buildForRebuilds"]
                            ) and _beside_ok(ps, graph, reason="rebuild"))
                        building = candidates.block(ps) if kept == "beside" else None
                        out = kept == "load"
                elif cur != tgt:
                    if ps.falkor_graph_name in (None, f"gv_{graph_id}"):
                        raise ProjectionNotAdopted(
                            "unpinned", "this graph has no FalkorDB key yet; nothing to move")
                    if not ps.owns_falkor_graph:
                        raise ProjectionNotAdopted(
                            "customer_key", "this graph projects into the customer's own FalkorDB "
                            "graph; only platform keys can be moved")
                    retired = list(ps.retired_keys or [])
                    own = [e for e in retired
                           if ((e.get("provider") or default), e["name"]) == (provider, key)]
                    if not (own or keymigrate.is_owned_key(graph_id, key) or decided == "keep"):
                        raise ProjectionKeyInvalid(key)
                    try:
                        await self._claim_projection_key(s, key, provider,
                                                         exclude_graph_id=graph_id)
                    except ConcurrencyError:
                        raise ProjectionKeyInUse(provider, key) from None
                    if decided == "keep":          # this move is already under way
                        return {"changed": False, "from": cur, "to": tgt, "retiring": None,
                                "beside": True, "building": candidates.block(ps), "cancelled": None}
                    beside = candidates.beside_wanted(
                        read_mode=_read_mode(ps, graph).effective,
                        switch_on=switch_on, for_rebuilds=policy["buildForRebuilds"]
                    ) and _beside_ok(ps, graph, reason="move")
                    if beside:
                        # A rebuild in flight: the move replacing it makes it too.
                        rebuild = (build or {}).get("rebuild") if decided == "replace" else None
                        _forget_build(ps, keep=(provider, key))
                        if own:                    # a move back: the key is no longer to retire
                            ps.retired_keys = [e for e in ps.retired_keys or [] if e not in own]
                        _record_build(ps, state=candidates.new_state(
                            "move", now=_now(), rebuild=rebuild,
                            step="seeding" if admitted else "queued",
                            target={"providerId": provider, "key": key, "shardMap": shard_map,
                                    "movedBy": actor, "retired": own or None}),
                            name=key, provider=provider)
                        building = candidates.block(ps)
                    else:
                        entry, out = _move_in_place(
                            ps, graph, key=key, provider=provider, actor=actor,
                            shard_map=shard_map, grace_secs=int(policy["retireGraceSecs"]))
                        # A build beside the old key has nothing to switch from: its key goes,
                        # unless it is the one moved to.
                        _forget_build(ps, keep=(provider, key))
        except IntegrityError:
            raise ProjectionKeyInUse(provider, key) from None     # uq_ps_key: a concurrent claim won
        if out:
            from .residency import request_load
            await request_load(graph_id)
        if building is not None:
            from backend.app.jobs.metrics import increment
            increment("graphver_builds_total", step="queued")
        return {"changed": cur != tgt, "from": cur, "to": tgt, "retiring": entry,
                "beside": building is not None, "building": building, "cancelled": cancelled}

    # ── a new version built beside the serving key (read mode ``beside``; see ``candidates``) ──

    async def record_candidate(self, graph_id: str, *, epoch: int, name: str,
                               provider: Optional[str], state: Dict[str, object]) -> bool:
        """Ask for a new version of ``graph_id`` to be built beside its serving key, in ``name`` on
        ``provider`` (``candidates.new_state``). Fenced on the pass's ``epoch`` and on the graph
        having no build yet, so two passes never record two: False, nothing written, when either
        moved."""
        async with self._session() as s:
            row = (await s.execute(
                update(ProjectionStateORM)
                .where(ProjectionStateORM.graph_id == graph_id,
                       ProjectionStateORM.epoch == epoch,
                       ProjectionStateORM.candidate_state.is_(None))
                .values(candidate_graph_name=name, candidate_provider=provider,
                        candidate_seq=None, candidate_state=state)
                .returning(ProjectionStateORM.graph_id)
                .execution_options(synchronize_session=False))).first()
        return row is not None

    async def _locked_build(self, s, graph_id: str, build_id: str):
        """``graph_id``'s projection row, locked, while build ``build_id`` is its build; else
        None."""
        ps = (await s.execute(
            select(ProjectionStateORM).where(ProjectionStateORM.graph_id == graph_id)
            .with_for_update().execution_options(populate_existing=True)
        )).scalar_one_or_none()
        state = getattr(ps, "candidate_state", None)
        if ps is None or not isinstance(state, dict) or state.get("id") != build_id:
            return None
        return ps

    async def update_candidate(self, graph_id: str, build_id: str, *,
                               seq: Optional[int] = None, name: Optional[str] = None,
                               **changes: object) -> bool:
        """Move build ``build_id`` of ``graph_id`` on: merge ``changes`` into its state (its step,
        attempts, error, retryAt, waiting, progress) and, given ``seq``, record the version its
        key now holds whole; given ``name``, the key it is built in (one placed for a seed from
        Postgres). Fenced on the build: False, nothing written, when it is no longer the
        graph's."""
        async with self._session() as s:
            ps = await self._locked_build(s, graph_id, build_id)
            if ps is None:
                return False
            ps.candidate_state = {**ps.candidate_state, **changes}
            if seq is not None:
                ps.candidate_seq = seq
            if name is not None:
                ps.candidate_graph_name = name
        return True

    async def switch_to_candidate(self, graph_id: str, *, build_id: str, seq: int,
                                  grace_secs: int, rollups_stale: bool = False) -> Optional[bool]:
        """Switch ``graph_id``'s readers to the key build ``build_id`` holds ``seq`` whole in, in
        one transaction. The build's key becomes the pin, serving ``seq``: projected and served at
        ``seq``, idle, and the epoch bumped so nothing in flight publishes over it. The key that
        served until now joins ``retired_keys``, to be dropped once ``grace_secs`` have passed, so
        reads already under way on it finish there. Whatever main gained past ``seq`` is written
        into the new key by the next ordinary pass, in place. A move's build (``target``) also
        takes the move's ``shard_map``, and the retired key says who moved it.

        Returns whether the lineage summaries are owed the batch job: ``rollups_stale`` (the
        build could not keep them exact), the build's own state as locked here says so (a rebuild
        asked while the switching pass ran: ``rollupsStale``, ``rebuild``), or a full seed owed
        them (``rollup_state.moved``, which no later window publish would hand over once the key
        serves a version). Owed, the ask is recorded in the same transaction
        (``rollup_state.pending``), so the liveness loop makes it again should the caller's
        hand-off never run.

        Refused (None, nothing written) when the build is no longer the graph's, the graph is in
        the trash or not idle (out of FalkorDB, or a pass that does not build has the row), or
        another graph projects into the build's key."""
        async with self._session() as s:
            await self._lock_graph(s, graph_id)
            graph = await s.get(GraphORM, graph_id)
            ps = await self._locked_build(s, graph_id, build_id)
            if graph is None or graph.deleted_at is not None or ps is None or ps.status != "idle":
                return None
            name, provider = ps.candidate_graph_name, ps.candidate_provider
            try:
                await self._claim_projection_key(s, name, provider, exclude_graph_id=graph_id)
            except ConcurrencyError:
                return None
            now = datetime.now(timezone.utc)
            target = ps.candidate_state.get("target")
            entry = {"name": ps.falkor_graph_name, "provider": ps.falkor_provider,
                     "retireAfter": (now + timedelta(seconds=max(grace_secs, 0))).isoformat(),
                     "afterSeq": seq, "build": build_id,
                     **({"movedBy": target.get("movedBy")} if target else {})}
            ps.retired_keys = [*(ps.retired_keys or []), entry]
            if target:
                ps.shard_map = target.get("shardMap")
            build = ps.candidate_state
            state = dict(ps.rollup_state) if isinstance(ps.rollup_state, dict) else {}
            moved = state.pop("moved", None)
            owed = bool(rollups_stale or moved or build.get("rollupsStale") or build.get("rebuild"))
            if owed:
                state = {**state, "pending": "switched", "asked": now.isoformat(),
                         "since": state.get("since") or now.isoformat()}
            ps.rollup_state = state or None
            ps.falkor_graph_name, ps.falkor_provider = name, provider
            ps.projected_commit_seq = ps.served_commit_seq = seq
            ps.target_commit_seq = max(ps.target_commit_seq or 0, graph.main_head_commit_seq)
            ps.status = "idle"
            ps.last_error = None
            ps.failed_attempts = ps.pressure_failures = 0
            ps.next_retry_at = None
            ps.window_rows = None
            ps.progress_done = ps.progress_total = None
            ps.last_projected_at = now.isoformat()
            ps.candidate_graph_name = ps.candidate_provider = None
            ps.candidate_seq = None
            ps.candidate_state = None
            ps.epoch = ProjectionStateORM.epoch + 1
        return owed

    async def drop_candidate(self, graph_id: str, *, build_id: str,
                             grace_secs: int = config.RETIRE_GRACE_SECS) -> Optional[str]:
        """Forget build ``build_id`` of ``graph_id``, and make what it was for in place, as the
        graph would without builds: its key joins ``retired_keys`` due at once (the next retire run
        drops it), and the graph has no build again. Returns what became of it:

        * ``window`` — the window is written into the serving key, in place: it is marked in flight
          (``window_rows``), so the next pass writes it rather than ask for another build of it, and
          its publish clears the mark;
        * ``rebuild`` — the rebuild is made in place, as its request or the escalation would have
          made it (:func:`_rebuild_in_place`): the next pass reconciles the serving key from
          Postgres;
        * ``load`` — an operator's rebuild of a graph out of FalkorDB: its load is asked for, as
          the request would have;
        * ``move`` — the move is made in place to the key it was built in, which becomes the pin,
          as the request would have made it (:func:`_move_in_place`, retiring the old key after
          ``grace_secs``): the next pass reconciles it from Postgres, keeping what the build wrote
          that is right. Its summaries are owed the batch job once the build wrote any there. A
          graph out of FalkorDB has that key retired at once (the load writes its own) and its load
          asked for;
        * ``stayed`` — the move is not made: another graph projects into its key. The key is
          retired at once (the retire run leaves another's pin), and the last error says so;
        * ``dropped`` — nothing more to do: the graph is in the trash, where nothing may reseed it,
          or its key is already being written from Postgres (a reset, a load), or out of FalkorDB
          after a rebuild the projector started on its own (its next read loads it).

        None, nothing written, when the build is no longer the graph's. Under the graph's lock, as
        a rebuild's or a move's request takes it."""
        load = moving = False
        try:
            async with self._session() as s:
                await self._lock_graph(s, graph_id)
                ps = await self._locked_build(s, graph_id, build_id)
                if ps is None:
                    return None
                graph = await s.get(GraphORM, graph_id)
                state = dict(ps.candidate_state)
                if state.get("reason") == "window":
                    ps.window_rows = int(state.get("rows") or 1)
                    _forget_build(ps)
                    return "window"
                if graph is None or graph.deleted_at is not None:
                    _forget_build(ps)
                    return "dropped"
                if state.get("reason") == "move":
                    moving = True
                    took, load = await self._move_after_build(s, ps, graph, state, grace_secs)
                else:
                    _forget_build(ps)
                    rebuild = state.get("rebuild") or {}
                    if ps.status == "idle":
                        _rebuild_in_place(ps, graph.main_head_commit_seq,
                                          cause=rebuild.get("cause") or "operator",
                                          why=rebuild.get("why"))
                        took = "rebuild"
                    elif (ps.status in ("evicted", "waiting_capacity")
                          and rebuild.get("cause") == "operator"):
                        load, took = True, "load"
                    else:
                        took = "dropped"
        except IntegrityError:
            if not moving:
                raise
            # uq_ps_key: another graph took the move's key as the move committed.
            async with self._session() as s:
                await self._lock_graph(s, graph_id)
                ps = await self._locked_build(s, graph_id, build_id)
                if ps is None:
                    return None
                _move_not_made(ps)
            return "stayed"
        if load:
            from .residency import request_load
            await request_load(graph_id)
        return took

    async def _move_after_build(self, s, ps, graph, state: Dict[str, object],
                                grace_secs: int) -> Tuple[str, bool]:
        """:meth:`drop_candidate` for a move's build, in its transaction: ``("move", out of
        FalkorDB)`` once made in place, or ``("stayed", False)``."""
        key, provider = ps.candidate_graph_name, ps.candidate_provider
        try:
            await self._claim_projection_key(s, key, provider, exclude_graph_id=ps.graph_id)
        except ConcurrencyError:
            _move_not_made(ps)
            return "stayed", False
        target = state.get("target") or {}
        _entry, out = _move_in_place(
            ps, graph, key=key, provider=provider or config.DEFAULT_FALKOR_PROVIDER,
            actor=target.get("movedBy"), shard_map=target.get("shardMap"), grace_secs=grace_secs)
        ps.candidate_graph_name = ps.candidate_provider = None   # the key is the pin now
        ps.candidate_seq = None
        ps.candidate_state = None
        if out:
            ps.retired_keys = [*ps.retired_keys, {
                "name": key, "provider": provider, "afterSeq": 0, "build": state.get("id"),
                "retireAfter": datetime.now(timezone.utc).isoformat()}]
        if state.get("rollupsStale") or state.get("step") != "queued":
            # The build carried summaries over leniently or not at all yet, or wrote raw content
            # its summaries were not moved by: the reseed in place hands them to the batch job.
            rollup = ps.rollup_state if isinstance(ps.rollup_state, dict) else {}
            ps.rollup_state = {**rollup, "moved": _now()}
        return "move", out

    async def adopt_projection(self, *, graph_id: str, key: str, actor: str,
                               shard_map: dict) -> Dict[str, object]:
        """Adopt (doc 17): move a graph that projects into the customer's own FalkorDB key onto
        its platform key ``key`` on the same provider — the reseed move of doc 14 §6. The pin
        swaps, the platform owns the key from then (its residency class applies), the epoch is
        bumped so a pass in flight cannot publish over it, and the watermark goes to 0
        (``reseeding``): the next pass seeds the key from Postgres, which serves the graph's reads
        until it catches up. The customer's key is left exactly as it was: never written,
        dropped, renamed, relabelled or retired. What it held that history didn't is no longer
        flagged (``external_drift``, returned as ``externalDrift``): the graph reads its own copy,
        and Bring into history no longer sees that key.

        Refused: an unpinned graph (:class:`ProjectionNotAdopted`), one already on a platform key
        (:class:`ProjectionAlreadyAdopted`), a key that is not this graph's platform key
        (:class:`ProjectionKeyInvalid`) or that another graph holds (:class:`ProjectionKeyInUse`),
        and while the graph's "enable version control" job is unfinished
        (:class:`ConcurrencyError`). No FalkorDB I/O: the caller checks the key is free there and
        schedules the reseed.

        Under the graph's projection lock, taken as a try: a pass in flight is fenced only when it
        finishes, after it has written its window and its marker into the customer's key, so
        while one holds the lock Adopt waits for it (:class:`ProjectionPassInFlight`)."""
        default = config.DEFAULT_FALKOR_PROVIDER
        lock_scope = (db.graphver_lock_session() if self._session is db.graphver_session
                      else self._session())
        lock_s = await lock_scope.__aenter__()
        lock_arg = func.hashtext(f"gvproj:{graph_id}")
        acquired = False
        try:
            acquired = bool(await lock_s.scalar(select(func.pg_try_advisory_lock(lock_arg))))
            if not acquired:
                raise ProjectionPassInFlight(graph_id)
            return await self._adopt_locked(graph_id, key, actor, shard_map, default)
        finally:
            try:
                if acquired:
                    await lock_s.execute(select(func.pg_advisory_unlock(lock_arg)))
            finally:
                await lock_scope.__aexit__(None, None, None)

    async def _adopt_locked(self, graph_id: str, key: str, actor: str, shard_map: dict,
                            default: str) -> Dict[str, object]:
        try:
            async with self._session() as s:
                await self._lock_graph(s, graph_id)
                graph = await s.get(GraphORM, graph_id)
                if graph is None or graph.deleted_at is not None:
                    raise ValueError(f"unknown graph {graph_id}")
                await self._assert_not_bootstrapping(s, graph_id)
                ps = (await s.execute(
                    select(ProjectionStateORM).where(ProjectionStateORM.graph_id == graph_id)
                    .with_for_update().execution_options(populate_existing=True)
                )).scalar_one_or_none()
                if ps is None:
                    raise ValueError(f"unknown graph {graph_id}")
                if ps.falkor_graph_name in (None, f"gv_{graph_id}"):
                    raise ProjectionNotAdopted(
                        "unpinned", "this graph has no FalkorDB key yet; nothing to adopt")
                if ps.owns_falkor_graph:
                    raise ProjectionAlreadyAdopted(ps.falkor_graph_name)
                if not keymigrate.is_owned_key(graph_id, key):
                    raise ProjectionKeyInvalid(key)
                try:
                    await self._claim_projection_key(s, key, ps.falkor_provider,
                                                     exclude_graph_id=graph_id)
                except ConcurrencyError:
                    raise ProjectionKeyInUse(ps.falkor_provider or default, key) from None
                cur = {"providerId": ps.falkor_provider or default, "key": ps.falkor_graph_name}
                drift = ps.external_drift
                ps.falkor_graph_name, ps.owns_falkor_graph, ps.shard_map = key, True, shard_map
                ps.projected_commit_seq = 0
                ps.served_commit_seq = None        # the new key is written from nothing
                ps.target_commit_seq = graph.main_head_commit_seq
                ps.status = "reseeding"
                ps.external_drift = None
                ps.last_error = None
                ps.failed_attempts = 0
                ps.next_retry_at = None
                ps.progress_done = ps.progress_total = None
                ps.epoch = ProjectionStateORM.epoch + 1     # a pass in flight must not write over it
        except IntegrityError:
            raise ProjectionKeyInUse(cur["providerId"], key) from None   # uq_ps_key: claimed
        return {"from": cur, "to": {"providerId": cur["providerId"], "key": key},
                "externalDrift": drift}

    async def reset_projection_watermarks(self, *, provider: str, actor: str,
                                          dry_run: bool = False) -> List[str]:
        """Disaster recovery: make the projector reseed every live graph on FalkorDB ``provider``
        (``'default'`` for the env instance) — after a restore, a shard rebuild or a region loss,
        when the keys may hold less than their watermarks say and graphs without a pass marker
        cannot tell. Lowers each projected watermark to 0, marks it ``reseeding`` (not an error:
        nothing failed) and bumps its epoch, so a pass in flight cannot publish over it; the poll
        then reseeds each key in place, writing only what differs. Graphs the poll does not
        project (unpinned, tombstoned, still being enabled for version control) are left alone,
        as are graphs parked at genesis on their data source's own key. A load in flight is not
        reseeded outside admission, whatever the Graph residency switch says: it is fenced off,
        evicted again and its load asked for again; a graph not in FalkorDB is at watermark 0,
        with nothing to reset.
        Returns the ids reset; ``dry_run`` returns the ids it would reset and changes nothing."""
        ps = ProjectionStateORM
        resettable = (
            func.coalesce(func.nullif(ps.falkor_provider, ""),
                          config.DEFAULT_FALKOR_PROVIDER) == provider,
            ps.projected_commit_seq > 0,
            # Parked at genesis on a key we did not mint: the key is the data source's own
            # graph, and a reseed from genesis would empty it (liveness's and eviction's rule).
            or_(ps.owns_falkor_graph.is_(True), ps.projected_commit_seq > 1),
            ps.falkor_graph_name.isnot(None),
            ps.falkor_graph_name != literal("gv_").concat(ps.graph_id),
            select(1).where(GraphORM.id == ps.graph_id, GraphORM.deleted_at.is_(None))
            .correlate(ps).exists(),
            ~select(1).where(*bootstrap_unfinished(ps.graph_id)).correlate(ps).exists(),
        )
        if dry_run:
            async with self._session() as s:
                return list((await s.execute(
                    select(ps.graph_id).where(*resettable).order_by(ps.graph_id)
                )).scalars().all())
        loading = ps.status == "rehydrating"
        async with self._session() as s:
            ids = (await s.execute(
                update(ps)
                .where(*resettable, ~loading)
                .values(projected_commit_seq=0, served_commit_seq=None, epoch=ps.epoch + 1,
                        status="reseeding", last_error=None,
                        failed_attempts=0, next_retry_at=None, updated_at=_now())
                .returning(ps.graph_id)
                .execution_options(synchronize_session=False)
            )).scalars().all()
            requeued = (await s.execute(
                update(ps)
                .where(*resettable, loading)
                .values(projected_commit_seq=0, served_commit_seq=None, epoch=ps.epoch + 1,
                        status="evicted", rehydrating_since=None, last_error=None,
                        failed_attempts=0, next_retry_at=None, updated_at=_now())
                .returning(ps.graph_id)
                .execution_options(synchronize_session=False)
            )).scalars().all()
        if requeued:
            from .residency import request_load
            for gid in requeued:
                await request_load(gid)
        logger.warning("%s reset the projection watermarks of %d graph(s) on FalkorDB provider %s",
                       actor, len(ids) + len(requeued), provider)
        return [*ids, *requeued]

    async def fence_projection_passes(self, *, provider: str) -> None:
        """FalkorDB ``provider`` moved to another server: bump the epoch of its graphs at
        watermark 0, so a full replay in flight — bound to the old server, and skipped by
        :meth:`reset_projection_watermarks` — cannot publish; the next pass reseeds on the new
        server. Harmless for a row at 0 with no pass: its next claim reads the new epoch."""
        ps = ProjectionStateORM
        async with self._session() as s:
            await s.execute(
                update(ps)
                .where(func.coalesce(func.nullif(ps.falkor_provider, ""),
                                     config.DEFAULT_FALKOR_PROVIDER) == provider,
                       ps.projected_commit_seq == 0)
                .values(epoch=ps.epoch + 1)
                .execution_options(synchronize_session=False))

    async def neighbors_from_state(
        self, *, graph_id: str, urn: str, branch_id: Optional[str] = None,
        as_of_seq: Optional[int] = None, depth: int = 1,
        direction: str = "both", edge_types: Optional[Sequence[str]] = None,
        limit: int = 500,
    ) -> Dict[str, List[dict]]:
        """Bounded neighborhood of a node on a branch (default `main`), served from
        Postgres — the fallback for the FalkorDB traversal when the projection
        lags/evicts, and the only path for drafts and as-of reads.

        Cost is **O(neighborhood)**, not O(graph): a hop-by-hop BFS that resolves only
        the start node and, per hop, the frontier's incident live edges via
        ix_ev_source/ix_ev_target (bounded by degree) — never composing full state.
        Reader-compatible shapes (GraphNode/GraphEdge by alias).
        """
        et = set(edge_types) if edge_types else None
        async with self._session() as s:
            if branch_id is None:
                branch_id = await self._main_branch_id(s, graph_id)
            start = await self._eid_for_urn(s, graph_id, branch_id, urn, as_of_seq)
            if start is None:
                return {"nodes": [], "edges": []}

            seen_nodes = {start}
            seen_edges: Dict[str, dict] = {}
            frontier = {start}
            for _ in range(max(1, depth)):
                if not frontier or len(seen_nodes) >= limit:
                    break
                inc = await self._incident_live_edges(s, graph_id, branch_id, frontier, as_of_seq)
                nxt: set = set()
                for eid, p in inc.items():
                    if eid in seen_edges:
                        continue
                    if et is not None and (p.get("edgeType") not in et):
                        continue
                    src, tgt = _edge_src_tgt(p)
                    hit = None
                    if direction in ("out", "both") and src in frontier:
                        hit = tgt
                    elif direction in ("in", "both") and tgt in frontier:
                        hit = src
                    if hit is None:
                        continue
                    seen_edges[eid] = p
                    if hit not in seen_nodes:
                        if len(seen_nodes) >= limit:
                            continue
                        seen_nodes.add(hit)
                        nxt.add(hit)
                frontier = nxt

            payloads = await self._current_values(s, graph_id, branch_id, seen_nodes, as_of_seq)

        nodes = {eid: p for eid, p in payloads.items() if p is not None and not _is_edge_payload(p)}
        urn_of = {eid: (p.get("urn") or f"gv:{eid}") for eid, p in nodes.items()}
        out_nodes = [_graphnode_dict(eid, urn_of[eid], nodes[eid]) for eid in nodes]
        out_edges = [
            _graphedge_dict(eid, p, urn_of) for eid, p in seen_edges.items()
            if _edge_src_tgt(p)[0] in nodes and _edge_src_tgt(p)[1] in nodes
        ]
        return {"nodes": out_nodes, "edges": out_edges}

    async def _branch_read_seqs(
        self, s, graph_id: str, branch_id: str, main_id: str, as_of_seq: Optional[int],
    ) -> Tuple[int, Optional[int]]:
        """The two sequence bounds a branch read composes over: the discovery cap on the
        shared ``main`` base and the overlay cap on the branch. ``main`` itself has no
        overlay (``None``); ``as_of_seq`` caps both for time-travel."""
        if branch_id == main_id:
            g = await s.get(GraphORM, graph_id)
            head = g.main_head_commit_seq if g else 0
            return (head if as_of_seq is None else min(head, as_of_seq)), None
        b = await s.get(BranchORM, branch_id)
        base_seq = b.base_commit_seq or 0
        base = base_seq if as_of_seq is None else min(base_seq, as_of_seq)
        overlay = (1 << 62) if as_of_seq is None else as_of_seq
        return base, overlay

    async def _latest_live_ids(
        self, s, model, graph_id: str, branch_id: str, seq: int,
        *, where: Optional[Callable] = None, limit: Optional[int] = None,
        by_name: bool = False,
    ) -> List[str]:
        """Entity ids whose latest version on ``branch_id`` at ``commit_seq <= seq`` is live
        (not a tombstone), optionally narrowed by ``where`` (predicates over the denormalised
        version columns). DISTINCT ON picks the latest row per entity *before* the live/where
        filter, so a stale revision can never shadow the current one. Bounded by ``limit`` and
        ordered by entity_id for a stable window — or, ``by_name``, by (display name, entity_id)
        in BYTE order with a missing name as "": exactly the order a caller then sorts in
        Python, so a window of the first N ids holds the first N rows a page can need.

        A fork's ``main`` lists what it inherited too: each graph its reads compose
        (:meth:`_layers`), an entity decided by the nearest that has a row of it; the window is
        the first rows of each, merged."""
        layers = await self._layers(s, graph_id, branch_id, seq)
        found: List[tuple] = []
        for i, (gid, bid, at) in enumerate(layers):
            latest = (
                select(model)
                .where(model.graph_id == gid, model.branch_id == bid, model.commit_seq <= at)
                .order_by(model.entity_id, model.commit_seq.desc(), model.created_at.desc())
                .distinct(model.entity_id)
                .subquery()
            )
            name = func.coalesce(latest.c.display_name, "").collate("C") if by_name else null()
            stmt = select(latest.c.entity_id, name).where(latest.c.op != "delete")
            for near_gid, near_bid, near_at in layers[:i]:      # a nearer layer's row decides
                near = aliased(model)
                stmt = stmt.where(~select(near.id).where(
                    near.graph_id == near_gid, near.branch_id == near_bid,
                    near.entity_id == latest.c.entity_id, near.commit_seq <= near_at).exists())
            if where is not None:
                preds = where(latest.c)
                if preds:
                    stmt = stmt.where(*preds)
            if by_name:
                stmt = stmt.order_by(name, latest.c.entity_id.collate("C"))
            else:
                stmt = stmt.order_by(latest.c.entity_id)
            if limit is not None:
                stmt = stmt.limit(limit)
            found.extend((await s.execute(stmt)).all())
        if len(layers) > 1:
            found.sort(key=lambda r: (r[1], r[0]) if by_name else r[0])
        return [eid for eid, _name in found[:limit]]

    async def _eids_for_urns(
        self, s, graph_id: str, branch_id: str, urns, as_of_seq: Optional[int] = None,
    ) -> set:
        """Resolve a small set of seed urns to live entity_ids on a branch (bounded)."""
        out: set = set()
        for u in urns or []:
            eid = await self._eid_for_urn(s, graph_id, branch_id, u, as_of_seq)
            if eid is not None:
                out.add(eid)
        return out

    async def ancestor_chains(
        self, *, graph_id: str, branch_id: str, urns: Sequence[str],
        containment_edge_types: Sequence[str], as_of_seq: Optional[int] = None,
    ) -> Dict[str, List[str]]:
        """Each urn's containment chain on a branch — ``{urn: [parent, …, root]}``, ``[]`` for a root —
        read from the branch's own state (a draft's moves included). An urn that is not a live node
        here is absent (UNKNOWN), never a root. Bounded by hierarchy depth; batched per level. A
        fork finds a node it inherited by its urn among its layers' rows (:meth:`_layer_graph_ids`)."""
        cset = containment_directions(containment_edge_types)
        if not urns or not cset:
            return {}
        async with self._session() as s:
            # urn → live entity id, in batches (a node's id is usually its urn; imported ones may not be).
            cand: Dict[str, set] = {}
            for u in urns:
                if u.startswith("gv:"):
                    cand.setdefault(u[3:], set()).add(u)
                cand.setdefault(u, set()).add(u)
            graphs = await self._layer_graph_ids(s, graph_id)
            for chunk in _chunks(list(urns), _IN_LIST_MAX):
                for eid, urn in (await s.execute(
                    select(NodeVersionORM.entity_id, NodeVersionORM.urn).where(
                        NodeVersionORM.graph_id.in_(graphs), NodeVersionORM.urn.in_(chunk),
                    ).distinct()
                )).all():
                    cand.setdefault(eid, set()).add(urn)
            vals = await self._current_values(s, graph_id, branch_id, list(cand), as_of_seq)
            eid_of: Dict[str, str] = {}
            for eid, asked in cand.items():
                v = vals.get(eid)
                if v is None or _is_edge_payload(v):
                    continue
                for u in asked:
                    if v.get("urn") == u or f"gv:{eid}" == u or eid == u:
                        eid_of.setdefault(u, eid)
            if not eid_of:
                return {}
            seen, edges = await self._containment_parents_climb(
                s, graph_id, branch_id, set(eid_of.values()), cset, as_of_seq)
            parent: Dict[str, str] = {}
            for p in edges.values():
                a, b = _parent_child(p, cset)
                if a and b:
                    parent.setdefault(b, a)
            node_vals = await self._current_values(s, graph_id, branch_id, list(seen), as_of_seq)
            urn_of = {e: ((v or {}).get("urn") or f"gv:{e}") for e, v in node_vals.items()}
            out: Dict[str, List[str]] = {}
            for u, eid in eid_of.items():
                chain, at, guard = [], parent.get(eid), set()
                while at and at not in guard:
                    guard.add(at)
                    chain.append(urn_of.get(at, at))
                    at = parent.get(at)
                out[u] = chain
            return out

    async def get_node_from_state(
        self, *, graph_id: str, urn: str, branch_id: Optional[str] = None,
        as_of_seq: Optional[int] = None, containment_edge_types: Optional[Sequence[str]] = None,
    ) -> Optional[dict]:
        """A single node by urn on a branch (default ``main``), branch/as-of composed — the
        draft/as-of counterpart of the provider's ``get_node``. Reader-shaped or ``None``;
        carries ``childCount`` (parity with FalkorDB) when containment types are supplied."""
        cset = {t.upper() for t in (containment_edge_types or [])}
        async with self._session() as s:
            if branch_id is None:
                branch_id = await self._main_branch_id(s, graph_id)
            eid = await self._eid_for_urn(s, graph_id, branch_id, urn, as_of_seq)
            if eid is None:
                return None
            p = (await self._current_values(s, graph_id, branch_id, [eid], as_of_seq)).get(eid)
            if p is None or _is_edge_payload(p):
                return None
            nd = _graphnode_dict(eid, p.get("urn") or f"gv:{eid}", p)
            await self._attach_child_counts(s, graph_id, branch_id, [nd], cset, as_of_seq)
        return nd

    async def _attach_child_counts(self, s, graph_id, branch_id, node_dicts, cset, as_of_seq):
        """Attach each node's OUT-containment child count to its reader dict — the single
        count-shaping path shared by every branch/as-of node read (``get_nodes_from_state``,
        ``get_children_with_edges_from_state``, ``top_level_from_state``), so the Postgres
        reader can't drift from FalkorDB (which counts children in every read). One bounded
        ``_incident_live_edges`` scan over the page's ids; ``childCount`` is always set (0 when
        there are no containment children), matching FalkorDB's ``0 as childCount``."""
        ids = {nd["entityId"] for nd in node_dicts}
        counts: Dict[str, int] = {}
        d = await self._draft_heads(s, graph_id, branch_id, as_of_seq) if cset and ids else None
        if d is not None:
            counts = await draft_heads.child_counts(s, d, ids, cset)
        elif cset and ids:
            kids: Dict[str, set] = {}
            inc = await self._incident_live_edges(s, graph_id, branch_id, ids, as_of_seq)
            for _eid, p in inc.items():
                if (p.get("edgeType") or "").upper() not in cset:
                    continue
                a, b = _edge_src_tgt(p)
                if a in ids:
                    kids.setdefault(a, set()).add(b)     # each child once, as FalkorDB counts it
            counts = {a: len(b) for a, b in kids.items()}
        for nd in node_dicts:
            _set_child_count(nd, counts.get(nd["entityId"], 0))

    async def get_nodes_from_state(
        self, *, graph_id: str, branch_id: Optional[str] = None,
        as_of_seq: Optional[int] = None, urns: Optional[Sequence[str]] = None,
        entity_types: Optional[Sequence[str]] = None,
        search_query: Optional[str] = None, limit: int = 100, offset: int = 0,
        containment_edge_types: Optional[Sequence[str]] = None,
        include_child_count: bool = True,
    ) -> List[dict]:
        """Branch- and as-of-aware node filter read, served from Postgres — the draft/as-of
        counterpart of the provider's ``get_nodes``, so a user working in a draft sees their
        draft's view, not ``main``'s. Bounded: discover candidate ids from the shared ``main``
        base (pushed-down denorm-column filters, capped) ∪ the draft's tiny overlay, compose
        the authoritative value via ``_current_values``, then re-apply the predicate (so an
        overlay edit that flips whether a base node matches is honoured). Never composes full
        state. Reader-shaped GraphNode dicts, sorted by display name.

        Pagination is exact for a page that fits the fetch window (the common draft case); a
        very large filtered set at a deep ``offset`` is best-effort — the hot, deeply-paged
        path is ``main`` via FalkorDB, not this fallback."""
        urn_set = set(urns) if urns else None
        type_set = set(entity_types) if entity_types else None
        q = (search_query or "").strip().lower()

        def matches(p: dict) -> bool:
            if urn_set is not None and p.get("urn") not in urn_set:
                return False
            if type_set is not None and p.get("entityType") not in type_set:
                return False
            if q:
                hay = " ".join(str(p.get(k) or "")
                               for k in ("displayName", "qualifiedName", "urn")).lower()
                if q not in hay:
                    return False
            return True

        def where(c):
            preds = []
            if type_set is not None:
                preds.append(c.entity_type.in_(list(type_set)))
            if urn_set is not None:
                preds.append(c.urn.in_(list(urn_set)))
            if q:
                like = f"%{q}%"
                preds.append(or_(func.lower(c.display_name).like(like),
                                 func.lower(c.qualified_name).like(like),
                                 func.lower(c.urn).like(like)))
            return preds

        async with self._session() as s:
            if branch_id is None:
                branch_id = await self._main_branch_id(s, graph_id)
            main_id = await self._main_branch_id(s, graph_id)
            d = await draft_heads.draft_of(s, graph_id, branch_id, main_id, as_of_seq)
            if d is not None:
                # A draft's page, found through its head pointers: the values of that page only. Of
                # some types, a slice of their order, found once a version of the draft.
                ids = None
                if type_set is not None and urn_set is None and not q:
                    kept, complete = await self._draft_order(
                        d, ("type", tuple(sorted(type_set))),
                        lambda s2: draft_heads.node_page(s2, d, types=type_set, limit=draft_heads.KEPT + 1))
                    if complete or offset + limit <= len(kept):
                        ids = kept[offset:offset + limit]
                if ids is None:
                    ids = await draft_heads.node_page(s, d, types=type_set, urns=urn_set, q=q,
                                                      offset=offset, limit=limit)
                vals = await self._current_values(s, graph_id, branch_id, ids)
                page = [_graphnode_dict(eid, p.get("urn") or f"gv:{eid}", p)
                        for eid in ids if (p := vals.get(eid)) is not None]
                if include_child_count:
                    cset = {t.upper() for t in (containment_edge_types or [])}
                    await self._attach_child_counts(s, graph_id, branch_id, page, cset, as_of_seq)
                return page
            base_seq, overlay_seq = await self._branch_read_seqs(
                s, graph_id, branch_id, main_id, as_of_seq)
            overlay_ids: List[str] = []
            if overlay_seq is not None:
                overlay_ids = list((await s.execute(
                    select(NodeVersionORM.entity_id).where(
                        NodeVersionORM.graph_id == graph_id,
                        NodeVersionORM.branch_id == branch_id,
                        NodeVersionORM.commit_seq <= overlay_seq,
                    ).distinct()
                )).scalars().all())
            # The window must be the first rows in the order the page is cut from
            # (name, then id) — in entity_id order it was an arbitrary slice, and a
            # deep page skipped rows and repeated others.
            window = offset + limit + len(overlay_ids) + 1
            cand = set(await self._latest_live_ids(
                s, NodeVersionORM, graph_id, main_id, base_seq, where=where, limit=window,
                by_name=True))
            cand.update(overlay_ids)
            vals = await self._current_values(s, graph_id, branch_id, cand, as_of_seq)
            rows = [
                _graphnode_dict(eid, p.get("urn") or f"gv:{eid}", p)
                for eid, p in vals.items()
                if p is not None and not _is_edge_payload(p) and matches(p)
            ]
            rows.sort(key=lambda r: ((r.get("displayName") or ""), r["entityId"]))
            page = rows[offset: offset + limit]
            if include_child_count:
                cset = {t.upper() for t in (containment_edge_types or [])}
                await self._attach_child_counts(s, graph_id, branch_id, page, cset, as_of_seq)
        return page

    async def search_from_state(
        self, *, graph_id: str, query: str, branch_id: Optional[str] = None,
        as_of_seq: Optional[int] = None, limit: int = 25,
    ) -> List[dict]:
        """Name/qualified-name/urn substring search on a branch (default ``main``) — the
        draft/as-of counterpart of the provider's search. Thin wrapper over
        ``get_nodes_from_state``."""
        return await self.get_nodes_from_state(
            graph_id=graph_id, branch_id=branch_id, as_of_seq=as_of_seq,
            search_query=query, limit=limit)

    async def get_edges_from_state(
        self, *, graph_id: str, branch_id: Optional[str] = None,
        as_of_seq: Optional[int] = None, source_urns: Optional[Sequence[str]] = None,
        target_urns: Optional[Sequence[str]] = None, any_urns: Optional[Sequence[str]] = None,
        edge_types: Optional[Sequence[str]] = None, min_confidence: Optional[float] = None,
        limit: int = 100, offset: int = 0,
    ) -> List[dict]:
        """Branch- and as-of-aware edge filter read, served from Postgres — the draft/as-of
        counterpart of the provider's ``get_edges``. With endpoint urns it walks the
        endpoints' incident live edges (bounded by degree via ix_ev_source/ix_ev_target);
        otherwise it discovers edges by type from the shared base ∪ the draft overlay.
        Endpoints are resolved to urns for reader-shaped GraphEdge dicts."""
        et = set(edge_types) if edge_types else None
        async with self._session() as s:
            if branch_id is None:
                branch_id = await self._main_branch_id(s, graph_id)
            main_id = await self._main_branch_id(s, graph_id)
            d = await draft_heads.draft_of(s, graph_id, branch_id, main_id, as_of_seq)
            if d is not None:
                return await self._draft_edge_page(
                    s, d, source_urns=source_urns, target_urns=target_urns, any_urns=any_urns,
                    edge_types=edge_types, min_confidence=min_confidence, offset=offset, limit=limit)

            src_ids = await self._eids_for_urns(s, graph_id, branch_id, source_urns, as_of_seq) if source_urns else None
            tgt_ids = await self._eids_for_urns(s, graph_id, branch_id, target_urns, as_of_seq) if target_urns else None
            any_ids = await self._eids_for_urns(s, graph_id, branch_id, any_urns, as_of_seq) if any_urns else None

            cand_edges: Dict[str, dict] = {}
            if src_ids is not None or tgt_ids is not None or any_ids is not None:
                seeds: set = set()
                for grp in (src_ids, tgt_ids, any_ids):
                    if grp:
                        seeds.update(grp)
                inc = await self._incident_live_edges(s, graph_id, branch_id, seeds, as_of_seq)
                for eid, p in inc.items():
                    a, b = _edge_src_tgt(p)
                    if src_ids is not None and a not in src_ids:
                        continue
                    if tgt_ids is not None and b not in tgt_ids:
                        continue
                    if any_ids is not None and not (a in any_ids or b in any_ids):
                        continue
                    cand_edges[eid] = p
            else:
                base_seq, overlay_seq = await self._branch_read_seqs(
                    s, graph_id, branch_id, main_id, as_of_seq)
                overlay_ids: List[str] = []
                if overlay_seq is not None:
                    overlay_ids = list((await s.execute(
                        select(EdgeVersionORM.entity_id).where(
                            EdgeVersionORM.graph_id == graph_id,
                            EdgeVersionORM.branch_id == branch_id,
                            EdgeVersionORM.commit_seq <= overlay_seq,
                        ).distinct()
                    )).scalars().all())
                window = offset + limit + len(overlay_ids) + 1
                cand = set(await self._latest_live_ids(
                    s, EdgeVersionORM, graph_id, main_id, base_seq,
                    where=(lambda c: [c.edge_type.in_(list(et))]) if et is not None else None,
                    limit=window))
                cand.update(overlay_ids)
                vals = await self._current_values(s, graph_id, branch_id, cand, as_of_seq)
                cand_edges = {eid: p for eid, p in vals.items()
                              if p is not None and _is_edge_payload(p)}

            sel: Dict[str, dict] = {}
            for eid, p in cand_edges.items():
                if et is not None and p.get("edgeType") not in et:
                    continue
                if min_confidence is not None and (p.get("confidence") or 0.0) < min_confidence:
                    continue
                sel[eid] = p

            endpoint_ids: set = set()
            for p in sel.values():
                a, b = _edge_src_tgt(p)
                endpoint_ids.add(a)
                endpoint_ids.add(b)
            node_vals = await self._current_values(s, graph_id, branch_id, endpoint_ids, as_of_seq)

        urn_of = {
            eid: ((p.get("urn") if (p is not None and not _is_edge_payload(p)) else None) or f"gv:{eid}")
            for eid, p in node_vals.items()
        }
        out = [_graphedge_dict(eid, p, urn_of) for eid, p in sel.items()]
        out.sort(key=lambda r: r["id"])
        return out[offset: offset + limit]

    async def get_children_with_edges_from_state(
        self, *, graph_id: str, parent_urn: str, containment_edge_types: Sequence[str],
        lineage_edge_types: Optional[Sequence[str]] = None, branch_id: Optional[str] = None,
        as_of_seq: Optional[int] = None, include_lineage_edges: bool = True,
        include_child_count: bool = True, limit: int = 100, offset: int = 0,
        lineage_scope: str = "page",
    ) -> Dict[str, object]:
        """Branch/as-of-aware children-with-edges — the draft/as-of counterpart of the
        provider's ``get_children_with_edges``. One bounded round trip: the parent's OUT
        containment edges give the children (in = ancestors), then the page children's
        cross-edges give the lineage edges within {parent} ∪ children. Bounded by the
        parent's and the page's degree (ix_ev_source/target); mirrors ChildrenWithEdgesResult.
        Edge-type classification is the graph's ontology sets, matched case-insensitively.
        ``lineage_scope="siblings"`` widens the far end from this page to EVERY child
        of the parent (the incident scan is still over the page only)."""
        cset = {t.upper() for t in (containment_edge_types or [])}
        lset = {t.upper() for t in lineage_edge_types} if lineage_edge_types else None
        empty = {"children": [], "containmentEdges": [], "lineageEdges": [],
                 "totalChildren": 0, "hasMore": False, "nextCursor": None, "nextOffset": offset}
        async with self._session() as s:
            if branch_id is None:
                branch_id = await self._main_branch_id(s, graph_id)
            parent = await self._eid_for_urn(s, graph_id, branch_id, parent_urn, as_of_seq)
            if parent is None:
                return empty
            d = await self._draft_heads(s, graph_id, branch_id, as_of_seq)
            if d is not None:
                return await self._draft_children(
                    s, d, parent, cset, lset, include_lineage_edges=include_lineage_edges,
                    include_child_count=include_child_count, limit=limit, offset=offset,
                    lineage_scope=lineage_scope)
            # parent's live incident edges → OUT containment edges name the children
            inc = await self._incident_live_edges(s, graph_id, branch_id, {parent}, as_of_seq)
            cont_edge: Dict[str, Tuple[str, dict]] = {}   # child_eid -> (edge_id, payload)
            for eid, p in inc.items():
                if (p.get("edgeType") or "").upper() not in cset:
                    continue
                a, b = _edge_src_tgt(p)
                if a == parent and b != parent:
                    cont_edge[b] = (eid, p)
            child_vals = await self._current_values(s, graph_id, branch_id, list(cont_edge), as_of_seq)
            live = [(eid, p) for eid, p in child_vals.items()
                    if p is not None and not _is_edge_payload(p)]
            live.sort(key=lambda kv: ((kv[1].get("displayName") or ""), kv[0]))
            total = len(live)
            page = live[offset: offset + limit]
            page_ids = {eid for eid, _ in page}

            lineage: List[Tuple[str, dict]] = []
            child_kids: Dict[str, set] = {}
            if page_ids and (include_lineage_edges or include_child_count):
                scope = page_ids | {parent}
                if lineage_scope == "siblings":
                    scope = scope | set(cont_edge)
                # One incident scan over the page serves both the lineage edges and each child's
                # OUT-containment count (so an expanded child shows its own chevron) — no extra query.
                for eid, p in (await self._incident_live_edges(s, graph_id, branch_id, page_ids, as_of_seq)).items():
                    et = (p.get("edgeType") or "").upper()
                    a, b = _edge_src_tgt(p)
                    if et in cset:
                        if include_child_count and a in page_ids:
                            child_kids.setdefault(a, set()).add(b)   # each child once
                        continue
                    if include_lineage_edges and (lset is None or et in lset) and a in scope and b in scope:
                        lineage.append((eid, p))

            need = page_ids | {parent}
            for _, p in lineage:
                a, b = _edge_src_tgt(p)
                need.update((a, b))
            node_vals = await self._current_values(s, graph_id, branch_id, need, as_of_seq)

        urn_of = {
            eid: ((p.get("urn") if (p is not None and not _is_edge_payload(p)) else None) or f"gv:{eid}")
            for eid, p in node_vals.items()
        }
        children_out = [_graphnode_dict(eid, urn_of.get(eid, f"gv:{eid}"), p) for eid, p in page]
        if include_child_count:
            for nd in children_out:
                _set_child_count(nd, len(child_kids.get(nd["entityId"], ())))
        cont_out = [_graphedge_dict(cont_edge[eid][0], cont_edge[eid][1], urn_of) for eid, _ in page]
        lin_out = [_graphedge_dict(eid, p, urn_of) for eid, p in lineage]
        has_more = offset + len(page) < total
        return {
            "children": children_out,
            "containmentEdges": cont_out,
            "lineageEdges": lin_out,
            "totalChildren": total,
            "hasMore": has_more,
            "nextCursor": (children_out[-1]["displayName"] if (children_out and has_more) else None),
            "nextOffset": offset + len(page),
        }

    async def top_level_from_state(
        self, *, graph_id: str, containment_edge_types: Sequence[str],
        root_entity_types: Optional[Sequence[str]] = None,
        branch_id: Optional[str] = None, as_of_seq: Optional[int] = None,
        entity_types: Optional[Sequence[str]] = None, search_query: Optional[str] = None,
        limit: int = 100, cursor: Optional[str] = None, include_child_count: bool = True,
    ) -> Dict[str, object]:
        """Branch/as-of-aware top-level/orphan read — the draft/as-of counterpart of the
        provider's ``get_top_level_or_orphan_nodes``. A node is "top-level" iff no live edge of
        a containment type points *at* it (root instances ∪ orphans of non-root types). Bounded:
        discover candidate ids from the shared base ∪ the draft overlay (capped), then one
        incident-edge scan over the candidates (bounded by their degree) classifies each and,
        optionally, counts its OUT containment children. Keyset-paginated by displayName; mirrors
        TopLevelNodesResult. Best-effort for very large sets — the hot path is ``main`` via FalkorDB."""
        cset = {t.upper() for t in (containment_edge_types or [])}
        rset = {str(t) for t in (root_entity_types or [])}
        type_set = set(entity_types) if entity_types else None
        q = (search_query or "").strip().lower()

        def matches(p: dict) -> bool:
            if type_set is not None and p.get("entityType") not in type_set:
                return False
            if q:
                hay = " ".join(str(p.get(k) or "")
                               for k in ("displayName", "qualifiedName", "urn")).lower()
                if q not in hay:
                    return False
            return True

        def where(c):
            preds = []
            if type_set is not None:
                preds.append(c.entity_type.in_(list(type_set)))
            if q:
                like = f"%{q}%"
                preds.append(or_(func.lower(c.display_name).like(like),
                                 func.lower(c.qualified_name).like(like),
                                 func.lower(c.urn).like(like)))
            return preds

        async with self._session() as s:
            if branch_id is None:
                branch_id = await self._main_branch_id(s, graph_id)
            main_id = await self._main_branch_id(s, graph_id)
            d = await draft_heads.draft_of(s, graph_id, branch_id, main_id, as_of_seq)
            if d is not None:
                return await self._draft_top_level(
                    s, d, cset=cset, rset=rset, type_set=type_set, q=q, cursor=cursor, limit=limit,
                    include_child_count=include_child_count)
            base_seq, overlay_seq = await self._branch_read_seqs(
                s, graph_id, branch_id, main_id, as_of_seq)
            overlay_ids: List[str] = []
            if overlay_seq is not None:
                overlay_ids = list((await s.execute(
                    select(NodeVersionORM.entity_id).where(
                        NodeVersionORM.graph_id == graph_id,
                        NodeVersionORM.branch_id == branch_id,
                        NodeVersionORM.commit_seq <= overlay_seq,
                    ).distinct()
                )).scalars().all())
            # Discover candidates with a GROWING window until a full page of
            # top-level nodes emerges or the candidate space is exhausted.
            # The old fixed ``limit*4`` over-fetch sampled candidates in
            # arbitrary order and pruned AFTER — on graphs whose roots sit
            # late in that order (observed live: 10 Roots among 275
            # contained Nodes), the UNFILTERED browse returned ZERO rows and
            # the view wizard rendered "the graph may be empty" while the
            # type-filtered chips worked (their predicate narrows discovery
            # BEFORE the sample).
            window = (limit * 4) + len(overlay_ids) + 1
            while True:
                cand = set(await self._latest_live_ids(
                    s, NodeVersionORM, graph_id, main_id, base_seq, where=where, limit=window))
                exhausted = len(cand) < window
                cand.update(overlay_ids)
                vals = await self._current_values(s, graph_id, branch_id, cand, as_of_seq)
                nodes = {eid: p for eid, p in vals.items()
                         if p is not None and not _is_edge_payload(p) and matches(p)}
                inc = await self._incident_live_edges(s, graph_id, branch_id, set(nodes), as_of_seq)
                has_incoming_cont: set = set()
                child_kids: Dict[str, set] = {}
                for eid, p in inc.items():
                    if (p.get("edgeType") or "").upper() not in cset:
                        continue
                    a, b = _edge_src_tgt(p)
                    if b in nodes:
                        has_incoming_cont.add(b)
                    if include_child_count and a in nodes:
                        child_kids.setdefault(a, set()).add(b)   # each child once
                top = [(eid, p) for eid, p in nodes.items() if eid not in has_incoming_cont]
                past_cursor = (
                    [kv for kv in top if (kv[1].get("displayName") or "") > cursor]
                    if cursor else top
                )
                if exhausted or len(past_cursor) > limit:
                    break
                window *= 4

        top.sort(key=lambda kv: ((kv[1].get("displayName") or ""), kv[0]))
        total = len(top)
        after = [kv for kv in top if (kv[1].get("displayName") or "") > cursor] if cursor else top
        page = after[:limit]
        has_more = len(after) > limit
        out_nodes: List[dict] = []
        root_count = 0
        orphan_count = 0
        for eid, p in page:
            nd = _graphnode_dict(eid, p.get("urn") or f"gv:{eid}", p)
            if include_child_count:
                _set_child_count(nd, len(child_kids.get(eid, ())))
            out_nodes.append(nd)
            if rset and p.get("entityType") in rset:
                root_count += 1
            else:
                orphan_count += 1
        return {
            "nodes": out_nodes,
            # A window that stopped early saw only part of the set: no total
            # rather than a too-low one.
            "totalCount": total if exhausted else None,
            "hasMore": has_more,
            "nextCursor": (out_nodes[-1]["displayName"] if (out_nodes and has_more) else None),
            "rootTypeCount": root_count,
            "orphanCount": orphan_count,
        }

    async def _draft_heads(self, s, graph_id: str, branch_id: str,
                           as_of_seq: Optional[int]) -> Optional[draft_heads.Draft]:
        """The draft ``branch_id`` when its head pointers answer its reads a page at a time
        (:mod:`.draft_heads`); ``None``: the log answers them."""
        return await draft_heads.draft_of(s, graph_id, branch_id,
                                          await self._main_branch_id(s, graph_id), as_of_seq)

    @staticmethod
    def _urns_of(values: Mapping[str, Optional[dict]]) -> Dict[str, str]:
        """The urn each node of ``values`` is read by; ``gv:<id>`` for one with none, or none live."""
        return {eid: ((p.get("urn") if (p is not None and not _is_edge_payload(p)) else None)
                      or f"gv:{eid}") for eid, p in values.items()}

    async def _draft_edge_page(self, s, d: draft_heads.Draft, *, source_urns, target_urns,
                               any_urns, edge_types, min_confidence, offset: int,
                               limit: int) -> List[dict]:
        """:meth:`get_edges_from_state` of a draft its heads answer: the page found through them,
        then the values of its edges and their ends only."""
        ends: Dict[str, set] = {}
        for key, urns in (("src", source_urns), ("tgt", target_urns), ("any_", any_urns)):
            if urns:
                ends[key] = await draft_heads.node_ids(s, d, urns)
                if not ends[key]:
                    return []
        ids = await draft_heads.edge_page(s, d, **ends, types=edge_types or None,
                                          min_confidence=min_confidence, offset=offset, limit=limit)
        vals = await self._current_values(s, d.graph_id, d.draft_id, ids)
        edges = [(eid, p) for eid in ids if (p := vals.get(eid)) is not None]
        node_vals = await self._current_values(
            s, d.graph_id, d.draft_id, {e for _eid, p in edges for e in _edge_src_tgt(p)})
        urn_of = self._urns_of(node_vals)
        return [_graphedge_dict(eid, p, urn_of) for eid, p in edges]

    async def _draft_children(self, s, d: draft_heads.Draft, parent: str, cset: set,
                              lset: Optional[set], *, include_lineage_edges: bool,
                              include_child_count: bool, limit: int, offset: int,
                              lineage_scope: str) -> Dict[str, object]:
        """:meth:`get_children_with_edges_from_state` of a draft its heads answer: a page of the
        children found through them, then the values of the page, its containment edges, the
        lineage among it and those edges' ends only."""
        gid, bid = d.graph_id, d.draft_id
        rows, total = (await draft_heads.children_page(s, d, parent, cset, offset=offset, limit=limit)
                       if cset else ([], 0))
        vals = await self._current_values(s, gid, bid, [c for _e, c in rows] + [parent])
        cont = await self._current_values(s, gid, bid, [e for e, _c in rows])
        page = [(e, c) for e, c in rows if vals.get(c) is not None and cont.get(e) is not None]
        page_ids = [c for _e, c in page]
        lineage: List[Tuple[str, dict]] = []
        child_cc: Dict[str, int] = {}
        if page_ids and include_child_count:
            child_cc = await draft_heads.child_counts(s, d, page_ids, cset)
        if page_ids and include_lineage_edges:
            near = await draft_heads.edges_near(s, d, page_ids, cset, lset)
            scope = set(page_ids) | {parent}
            far = {x for _e, a, b in near for x in (a, b)} - scope
            if lineage_scope == "siblings" and far:
                scope |= await draft_heads.contained_in(s, d, parent, far, cset)
            keep = [e for e, a, b in near if a in scope and b in scope]
            lineage = [(e, p) for e, p in (await self._current_values(s, gid, bid, keep)).items()
                       if p is not None]
            vals.update(await self._current_values(
                s, gid, bid, {x for _e, p in lineage for x in _edge_src_tgt(p)} - set(vals)))
        urn_of = self._urns_of(vals)
        children_out = [_graphnode_dict(c, urn_of.get(c, f"gv:{c}"), vals[c]) for c in page_ids]
        if include_child_count:
            for nd in children_out:
                _set_child_count(nd, child_cc.get(nd["entityId"], 0))
        has_more = offset + len(page) < total
        return {
            "children": children_out,
            "containmentEdges": [_graphedge_dict(e, cont[e], urn_of) for e, _c in page],
            "lineageEdges": [_graphedge_dict(e, p, urn_of) for e, p in lineage],
            "totalChildren": total,
            "hasMore": has_more,
            "nextCursor": (children_out[-1]["displayName"] if (children_out and has_more) else None),
            "nextOffset": offset + len(page),
        }

    async def _draft_top_level(self, s, d: draft_heads.Draft, *, cset: set, rset: set,
                               type_set: Optional[set], q: str, cursor: Optional[str], limit: int,
                               include_child_count: bool) -> Dict[str, object]:
        """:meth:`top_level_from_state` of a draft its heads answer: the page found through them,
        then the values of that page only. Paged by (name, id), so a run of equal names is never
        cut short; a name alone, as the log's reader pages, is still read as a cursor. Unsearched, a
        slice of the top level's order, found once a version of the draft."""
        rows = None
        if not q:
            async def find(s2):
                return [(n, e) for e, n in await draft_heads.top_level_page(
                    s2, d, cset=cset, types=type_set, limit=draft_heads.KEPT)]
            kept, complete = await self._draft_order(
                d, ("top", tuple(sorted(cset)), tuple(sorted(type_set)) if type_set is not None else None),
                find)
            at = draft_heads.page_after(kept, cursor)
            if complete or at + limit + 1 <= len(kept):
                rows = [(e, n) for n, e in kept[at:at + limit + 1]]
        if rows is None:
            rows = await draft_heads.top_level_page(s, d, cset=cset, types=type_set, q=q, cursor=cursor,
                                                    limit=limit)
        has_more = len(rows) > limit
        rows = rows[:limit]
        vals = await self._current_values(s, d.graph_id, d.draft_id, [e for e, _n in rows])
        page = [(e, p) for e, _n in rows if (p := vals.get(e)) is not None]
        counts = (await draft_heads.child_counts(s, d, [e for e, _p in page], cset)
                  if include_child_count and cset and page else {})
        out_nodes: List[dict] = []
        root_count = orphan_count = 0
        for eid, p in page:
            nd = _graphnode_dict(eid, p.get("urn") or f"gv:{eid}", p)
            if include_child_count:
                _set_child_count(nd, counts.get(eid, 0))
            out_nodes.append(nd)
            if rset and p.get("entityType") in rset:
                root_count += 1
            else:
                orphan_count += 1
        return {
            "nodes": out_nodes,
            # Counting them all is a pass over the whole draft: only a first page that holds them.
            "totalCount": len(out_nodes) if cursor is None and not has_more else None,
            "hasMore": has_more,
            "nextCursor": draft_heads.cursor_after(rows[-1][1], rows[-1][0]) if (rows and has_more) else None,
            "rootTypeCount": root_count,
            "orphanCount": orphan_count,
        }

    async def _draft_order(self, d: draft_heads.Draft, listing: tuple,
                           find: Callable[[Any], Awaitable[list]]) -> Tuple[list, bool]:
        """:data:`draft_heads.ORDERS`' rows of ``listing`` for this version of the draft, found on a
        session of their own whose statements run under the build limit, since every reader after
        this one slices them. This reader waits ``CHANGE_LIST_ANSWER_SECS`` for them, then is told
        to try again (:class:`GraphReadBusy`) while they are found."""
        async def build():
            async with self._session() as s:
                await s.execute(_STATEMENT_TIMEOUT, {"ms": str(config.CHANGE_INDEX_BUILD_STATEMENT_TIMEOUT_MS)})
                return await find(s)
        try:
            return await draft_heads.ORDERS.get((d.graph_id, d.draft_id, d.head, d.base, *listing), build,
                                                config.CHANGE_LIST_ANSWER_SECS)
        except asyncio.TimeoutError:
            raise GraphReadBusy(retry_after=3) from None

    async def _containment_ancestors(
        self, s, graph_id: str, branch_id: str, node_ids: set,
        cset: set, as_of_seq: Optional[int], max_climb: int = 64,
    ) -> Tuple[set, Dict[str, dict]]:
        """Climb live IN containment edges from *node_ids* to their roots — bounded by the
        hierarchy depth. Returns (all node ids incl. inputs + ancestors, {edge_id: payload})."""
        seen = set(node_ids)
        edges: Dict[str, dict] = {}
        frontier = set(node_ids)
        for _ in range(max_climb):
            if not frontier:
                break
            inc = await self._incident_live_edges(s, graph_id, branch_id, frontier, as_of_seq,
                                                  sides=("target",), edge_types=cset)
            nxt: set = set()
            for eid, p in inc.items():
                if (p.get("edgeType") or "").upper() not in cset:
                    continue
                a, b = _edge_src_tgt(p)   # a = parent (source), b = child (target)
                if b in frontier and a:
                    edges[eid] = p
                    if a not in seen:
                        seen.add(a)
                        nxt.add(a)
            frontier = nxt
        return seen, edges

    async def _containment_parents_climb(
        self, s, graph_id: str, branch_id: str, node_ids: set,
        cset: set, as_of_seq: Optional[int], max_climb: int = 64, *, skeleton: bool = False,
    ) -> Tuple[set, Dict[str, dict]]:
        """:meth:`_containment_ancestors`, reading only what a climb needs: per level, the
        containment edges that hold the frontier as their CHILD — into it for a parent -> child
        type (``ix_ev_target``), out of it for a child -> parent one such as ``BELONGS_TO``
        (``ix_ev_source``) — then their values as-of. ``cset``: the containment types, each
        read in its direction (:func:`containment_directions`). The general helper reads every
        edge touching the frontier in both directions, lineage included — for a batch of
        endpoints under wide containers that is millions of rows to find a few parents.
        ``skeleton`` returns the edges as :meth:`_skeletons_at` (no payload read)."""
        dirs = containment_directions(cset)
        sides = [(side, types) for side, types in (
            ("target", {t for t, up in dirs.items() if not up}),
            ("source", {t for t, up in dirs.items() if up})) if types]
        seen = set(node_ids)
        edges: Dict[str, dict] = {}
        frontier = set(node_ids)
        read = self._current_skeletons if skeleton else self._current_values
        for _ in range(max_climb):
            if not frontier:
                break
            cand: set = set()
            for side, types in sides:
                cand |= await self._incident_edge_ids(s, graph_id, branch_id, frontier,
                                                      sides=(side,), edge_types=types,
                                                      as_of_seq=as_of_seq)
            vals = await read(s, graph_id, branch_id, cand, as_of_seq)
            nxt: set = set()
            for eid, p in vals.items():
                if p is None or (p.get("edgeType") or "").upper() not in dirs:
                    continue
                a, b = _parent_child(p, dirs)
                if b in frontier and a:
                    edges[eid] = p
                    if a not in seen:
                        seen.add(a)
                        nxt.add(a)
            frontier = nxt
        return seen, edges

    async def _containment_descendants(
        self, s, graph_id: str, branch_id: str, root_ids: set,
        cset: set, as_of_seq: Optional[int], cap: int, max_depth: int = 64,
    ) -> set:
        """Walk live OUT containment edges down from *root_ids* — the subtree, bounded by ``cap``."""
        seen = set(root_ids)
        frontier = set(root_ids)
        for _ in range(max_depth):
            if not frontier or len(seen) >= cap:
                break
            inc = await self._incident_live_edges(s, graph_id, branch_id, frontier, as_of_seq,
                                                  sides=("source",), edge_types=cset, skeleton=True)
            nxt: set = set()
            for eid, p in inc.items():
                if (p.get("edgeType") or "").upper() not in cset:
                    continue
                a, b = _edge_src_tgt(p)   # a = parent (source), b = child (target)
                if a in frontier and b and b not in seen:
                    if len(seen) >= cap:
                        break
                    seen.add(b)
                    nxt.add(b)
            frontier = nxt
        return seen

    async def _enforce_written(
        self, s, graph_id: str, branch_id: str,
        written: Mapping[str, Optional[dict]], prior: Mapping[str, Optional[dict]],
        kind_by_entity: Mapping[str, str], *,
        containment_edge_types: Sequence[str], ontology_rules: Optional[OntologyRules],
        strict: bool, known: Optional[Mapping[str, Optional[dict]]] = None,
        edited: Collection[str] = (), also_writing: Optional[str] = None, parentless: bool = True,
        review: Optional[Callable[[List[str]], Awaitable[Dict[str, Optional[dict]]]]] = None,
    ) -> None:
        """The ONE gate every write path shares (canvas save, checkpoint, publish): it judges the
        state being WRITTEN (``written``: entity → new value, ``None`` = delete) against what it
        replaces (``prior``), never the ops that expressed it. Raises :class:`OntologyViolation`.

        * Nothing is created untyped — every enforcement mode.
        * Hierarchy integrity for every NEW or RE-POINTED edge (no duplicate, no second
          containment parent, no loop) — every enforcement mode.
        * Under strict enforcement with the graph's ontology: a node's type must be declared, an
          edge's type declared and its ends of the allowed types, a containment allowed by the
          parent's ``can_contain``. Judged as a create for anything new AND for anything whose
          type-defining fields change (a retype, a re-pointed or re-typed edge) — only an edit
          that leaves them alone is exempt, so legacy data stays editable. Retyping a node
          re-judges its existing edges against its NEW type, so a retype cannot leave the graph
          holding relationships the ontology forbids.
        ``known`` adds values the caller already holds (e.g. a merge's composed state) for typing
        edge ends; anything else is read from the branch.

        A write judged a page at a time (:meth:`_squash_paged`) names the branch whose heads its
        other pages write (``also_writing``): an edge on a retyped node that one of them rewrites is
        judged there, with its new value. A fork's review, judged a step at a time
        (:meth:`_squash_fork`), gives its own view of that instead (``review``): which of some
        entities it writes, as it writes them. ``parentless=False`` leaves the parent check to the
        caller, once every page is written."""
        live = {eid: v for eid, v in written.items() if v is not None}

        untyped = _untyped_creations(
            {eid: v for eid, v in live.items() if prior.get(eid) is None}, kind_by_entity, edited)
        if untyped:
            raise OntologyViolation(untyped)

        judged: Dict[str, str] = {
            eid: ("create" if _redefines(prior.get(eid), v, kind_by_entity.get(eid, "node"))
                  else "update")
            for eid, v in live.items()}
        edge_writes = [(eid, v) for eid, v in live.items()
                       if kind_by_entity.get(eid) == "edge" and judged[eid] == "create"]
        deleted_edges = {eid for eid, v in written.items()
                         if v is None and kind_by_entity.get(eid) == "edge"}
        if edge_writes:
            viol = await self._validate_edge_integrity(
                s, graph_id, branch_id, edge_writes, deleted_edges, containment_edge_types or [])
            if viol:
                raise OntologyViolation(viol)

        if ontology_rules is None or not strict:
            return
        rich = [(eid, kind_by_entity.get(eid, "node"), v, judged[eid]) for eid, v in live.items()]
        retyped = [eid for eid, v in live.items()
                   if kind_by_entity.get(eid, "node") == "node" and judged[eid] == "create"
                   and prior.get(eid) is not None]
        if retyped:
            incident = await self._incident_live_edges(s, graph_id, branch_id, retyped)
            if review is not None and incident:
                elsewhere = set(await review(list(incident)))
            else:
                elsewhere = (await self._heads_present(s, graph_id, also_writing, list(incident))
                             if also_writing and incident else set())
            for eid, v in incident.items():
                if eid not in written and eid not in elsewhere:   # judged with their new values
                    rich.append((eid, "edge", v, "create"))
        endpoint_types: Dict[str, str] = {}
        unknown: set = set()
        for _eid, kind, v, op in rich:
            if kind != "edge" or op != "create":
                continue
            for ep in _edge_src_tgt(v):
                if not ep or ep in endpoint_types:
                    continue
                ev = written.get(ep) if ep in written else (known or {}).get(ep) or prior.get(ep)
                if ev and ev.get("entityType"):
                    endpoint_types[ep] = ev["entityType"]
                elif ep not in written:
                    unknown.add(ep)
        if unknown:
            # A page types an end another page writes as the merged state holds it: the draft's own
            # view (``main`` where the draft left it alone), canonical as ``known`` would hold it.
            values = await self._current_skeletons(s, graph_id, also_writing or branch_id, list(unknown))
            if review is not None:
                values.update(await review(list(unknown)))
            elif also_writing:
                for ep in await self._heads_present(s, graph_id, also_writing, list(values)):
                    if values[ep]:
                        canonicalize_payload_types(values[ep], ontology_rules)
            for ep, ev in values.items():
                if ev and ev.get("entityType"):
                    endpoint_types[ep] = ev["entityType"]
        viol = validate_entities_rich(rich, endpoint_types, ontology_rules)
        if viol:
            raise OntologyViolation(viol)
        if not parentless:
            return
        viol = await self._parentless_violations(
            s, graph_id, branch_id, written, prior, kind_by_entity, ontology_rules)
        if viol:
            raise OntologyViolation(viol)

    async def _parentless_violations(
        self, s, graph_id: str, branch_id: str,
        written: Mapping[str, Optional[dict]], prior: Mapping[str, Optional[dict]],
        kind_by_entity: Mapping[str, str], rules: OntologyRules,
    ) -> List[dict]:
        """An entity whose type the ontology does not allow at the top level must sit inside a
        parent. Judged only for what this write can leave parentless — a node it creates, and the
        child of every containment link it deletes or re-points (an un-nest, a move to the top
        level) — so legacy data that predates the rule stays editable. A link's child is read by
        its type's direction (``BELONGS_TO`` points child -> parent)."""
        if not rules.root_entity_types:
            return []
        dirs = rules.containment_directions()
        if not dirs:
            return []

        def _cont(v: Optional[Mapping]) -> bool:
            return bool(v) and str(v.get("edgeType") or v.get("edge_type") or "").upper() in dirs

        candidates: set = set()
        for eid, v in written.items():
            kind = kind_by_entity.get(eid, "node")
            if kind == "node" and v is not None and prior.get(eid) is None:
                candidates.add(eid)
            elif kind == "edge" and _cont(prior.get(eid)):
                old_child = _parent_child(prior[eid], dirs)[1]
                if v is None or _parent_child(v, dirs)[1] != old_child:
                    candidates.add(old_child)
        candidates = {c for c in candidates if c and written.get(c, True) is not None}
        if not candidates:
            return []
        unknown = [c for c in candidates if c not in written]
        values = dict(await self._current_skeletons(s, graph_id, branch_id, unknown)) if unknown else {}
        values.update({c: written[c] for c in candidates if c in written})
        stored: Dict[str, dict] = {}
        for side, types in (("target", {t for t, up in dirs.items() if not up}),
                            ("source", {t for t, up in dirs.items() if up})):
            if types:
                stored.update(await self._incident_live_edge_skeletons(
                    s, graph_id, branch_id, list(candidates), sides=(side,), edge_types=types))
        has_parent: set = set()
        for eid, v in stored.items():
            if eid not in written and _cont(v) and _parent_child(v, dirs)[1] in candidates:
                has_parent.add(_parent_child(v, dirs)[1])      # an untouched stored parent link
        for eid, v in written.items():
            if v is not None and kind_by_entity.get(eid) == "edge" and _cont(v):
                has_parent.add(_parent_child(v, dirs)[1])      # a parent link this write keeps / adds
        out: List[dict] = []
        for c in sorted(candidates - has_parent):
            v = values.get(c)
            if not v or _is_edge_payload(v):
                continue
            et = v.get("entityType")
            if not rules.is_root_type(et):
                out.append({"entity_id": c, "kind": "node", "rule": "parent_required",
                            "reason": f"A {et} can't be at the top level — it must sit inside a parent "
                                      f"(top-level types: {', '.join(sorted(rules.root_entity_types))})."})
        return out

    async def _validate_edge_integrity(
        self, s, graph_id: str, branch_id: str,
        edge_creates: Sequence[Tuple[str, Mapping]], deleted_edge_ids: set,
        containment_edge_types: Sequence[str],
    ) -> List[dict]:
        """Structural integrity for a batch of edge CREATES against a branch's live state —
        the batch's deletes subtracted and its other creates overlaid: no edge may (a)
        duplicate an existing one (same source+target+type), (b) give a node a SECOND
        containment parent, or (c) form a containment cycle. Shared by the write path
        (:meth:`_apply_ops_once`) and the merge/squash path (:meth:`_apply_draft_squash`),
        so an invariant no single commit can violate can't be composed onto ``main`` by
        merging two individually-clean drafts either. Returns ``[{entity_id, kind, reason}]``.

        Linear in the batch and the live edges it touches: the live edges into the batch's
        targets are read once (without payloads) and indexed, and cycles are found with one
        batched ancestor climb and one strongly-connected-components pass — never a scan of
        every live edge per created edge, which held an import window's CPU for minutes.

        A containment edge's parent and child are read by its type's direction
        (:func:`containment_directions`: a ``BELONGS_TO`` points child -> parent), so a child's
        links are the ones into it of a parent -> child type and out of it of a child -> parent
        one, whichever way each was drawn."""
        dirs = containment_directions(containment_edge_types)
        cset = set(dirs)

        def _etype(p: Mapping) -> str:
            return str(p.get("edgeType") or p.get("edge_type") or "").upper()

        create_targets = {t for _e, v in edge_creates for _s2, t in [_edge_src_tgt(v)] if t}
        existing_incident = (await self._incident_live_edge_skeletons(
            s, graph_id, branch_id, create_targets, sides=("target",)) if create_targets else {})
        # The links a new containment edge's child already has, on its own side of each: into it
        # for a parent -> child type (read above when it is a target), out of it for a
        # child -> parent one.
        children = {c for _e, v in edge_creates if _etype(v) in cset
                    for _p, c in [_parent_child(v, dirs)] if c}
        down = {t for t, up in dirs.items() if not up}
        up = {t for t, v in dirs.items() if v}
        if down and children - create_targets:
            existing_incident.update(await self._incident_live_edge_skeletons(
                s, graph_id, branch_id, children - create_targets, sides=("target",), edge_types=down))
        if up and children:
            existing_incident.update(await self._incident_live_edge_skeletons(
                s, graph_id, branch_id, children, sides=("source",), edge_types=up))
        # An edge this batch re-points is judged where it now points, never where it was.
        rewritten = {eid for eid, _v in edge_creates}
        # Index the live edges read once: (source, target, type) → their ids, and child →
        # {containment edge id: parent}.
        by_triple: Dict[Tuple[str, str, str], set] = {}
        parents_of: Dict[str, Dict[str, str]] = {}
        for oeid, op_ in existing_incident.items():
            if oeid in deleted_edge_ids or oeid in rewritten:
                continue
            osrc, otgt = _edge_src_tgt(op_)
            oet = _etype(op_)
            by_triple.setdefault((osrc, otgt, oet), set()).add(oeid)
            if oet in cset:
                parent, child = _parent_child(op_, dirs)
                if parent and child:
                    parents_of.setdefault(child, {})[oeid] = parent
        viol: List[dict] = []
        batch_parent: Dict[str, set] = {}     # child → containment parents added in THIS batch
        batch_seen: set = set()               # (src,tgt,type) created in THIS batch
        for eid, v in edge_creates:
            src, tgt = _edge_src_tgt(v)
            if not src or not tgt:
                continue
            etype = _etype(v)
            # (a) duplicate — against existing live edges + earlier creates in this batch.
            key = (src, tgt, etype)
            if key in batch_seen or any(oeid != eid for oeid in by_triple.get(key, ())):
                viol.append({"entity_id": eid, "kind": "edge",
                             "reason": "These entities are already connected by this relationship."})
            batch_seen.add(key)
            # (b) second containment parent.
            if etype in cset:
                parent, child = _parent_child(v, dirs)
                parents = {par for oeid, par in parents_of.get(child, {}).items() if oeid != eid}
                parents |= batch_parent.get(child, set())
                if parents - {parent}:
                    viol.append({"entity_id": eid, "kind": "edge", "rule": "second_parent",
                                 "reason": "This entity already has a parent — use “Move to” to change it, "
                                           "rather than adding a second parent."})
                batch_parent.setdefault(child, set()).add(parent)
        # (c) containment cycle — a new parent→child edge cycles if the child is an ancestor
        #     of the parent in the EFFECTIVE post-batch graph: live edges MINUS this batch's
        #     deletes PLUS its other creates. Overlaying the batch both admits a legitimate
        #     one-commit restructure (delete P→C + create C→P) and catches a cycle built
        #     entirely inside one batch (create A→B + create B→A).
        if cset:
            batch_cont = {eid: v for eid, v in edge_creates if _etype(v) in cset}
            checks = [(eid, *_parent_child(v, dirs)) for eid, v in batch_cont.items()]
            checks = [(eid, a, b) for eid, a, b in checks if a and b]
            looped: set = set()
            if any(a != b for _e, a, b in checks):
                # Every live containment edge on a path up from any batch endpoint: one climb
                # for the whole batch, a query per hierarchy LEVEL.
                ends = {x for _e, a, b in checks for x in (a, b)}
                _seen, live = await self._containment_parents_climb(
                    s, graph_id, branch_id, ends, dirs, None, skeleton=True)
                graph_edges = [(oeid, *_parent_child(p, dirs)) for oeid, p in live.items()
                               if oeid not in deleted_edge_ids and oeid not in rewritten]
                graph_edges += checks
                if len(graph_edges) > _CYCLE_THREAD_MIN:
                    looped = await asyncio.to_thread(_containment_cycle_edges, graph_edges, checks)
                else:
                    looped = _containment_cycle_edges(graph_edges, checks)
            for eid, src, tgt in checks:
                if src == tgt:
                    viol.append({"entity_id": eid, "kind": "edge",
                                 "reason": "An entity can’t contain itself."})
                elif eid in looped:
                    viol.append({"entity_id": eid, "kind": "edge", "rule": "containment_loop",
                                 "reason": CONTAINMENT_LOOP})
        return viol

    async def trace_from_state(
        self, *, graph_id: str, urn: str, level: int,
        upstream_depth: int, downstream_depth: int,
        lineage_edge_types: Sequence[str], containment_edge_types: Sequence[str],
        max_nodes: int, branch_id: Optional[str] = None, as_of_seq: Optional[int] = None,
        include_containment_edges: bool = True,
    ) -> Dict[str, object]:
        """Branch/as-of-aware RAW lineage trace — the draft/as-of counterpart of the provider's
        ``trace_at_level``. A bounded hop-by-hop BFS over lineage edges (upstream follows IN,
        downstream follows OUT), capped at ``max_nodes``; then every result node's containment
        ancestor chain is added so the canvas layer-assignment invariant holds. RAW only — a draft
        has no AGGREGATED rollups (those are FalkorDB-only), so ``level`` is informational and
        ``effectiveLevel`` echoes it. Mirrors TraceResult."""
        lset = {t.upper() for t in lineage_edge_types} if lineage_edge_types else None
        cset = {t.upper() for t in (containment_edge_types or [])}
        async with self._session() as s:
            if branch_id is None:
                branch_id = await self._main_branch_id(s, graph_id)
            focus = await self._eid_for_urn(s, graph_id, branch_id, urn, as_of_seq)
            if focus is None:
                return {
                    "nodes": [], "edges": [], "containmentEdges": [],
                    "upstreamUrns": [], "downstreamUrns": [],
                    "focus": {"urn": urn, "level": level, "entityType": "unknown"},
                    "effectiveLevel": level, "truncated": False, "truncationReason": "orphan",
                }
            seen_nodes = {focus}
            lineage_edges: Dict[str, dict] = {}
            upstream_ids: set = set()
            downstream_ids: set = set()
            truncated = False

            async def _bfs(direction: str, depth: int, collected: set):
                nonlocal truncated
                frontier = {focus}
                for _ in range(max(0, depth)):
                    if not frontier or len(seen_nodes) >= max_nodes:
                        truncated = truncated or len(seen_nodes) >= max_nodes
                        break
                    inc = await self._incident_live_edges(
                        s, graph_id, branch_id, frontier, as_of_seq,
                        sides=("target",) if direction == "up" else ("source",), edge_types=lset)
                    nxt: set = set()
                    for eid, p in inc.items():
                        et = (p.get("edgeType") or "").upper()
                        if et in cset or (lset is not None and et not in lset):
                            continue
                        src, tgt = _edge_src_tgt(p)
                        hit = tgt if (direction == "down" and src in frontier) else (
                            src if (direction == "up" and tgt in frontier) else None)
                        if not hit:
                            continue
                        lineage_edges[eid] = p
                        if hit not in seen_nodes:
                            if len(seen_nodes) >= max_nodes:
                                truncated = True
                                continue
                            seen_nodes.add(hit)
                            collected.add(hit)
                            nxt.add(hit)
                    frontier = nxt

            await _bfs("up", upstream_depth, upstream_ids)
            await _bfs("down", downstream_depth, downstream_ids)

            cont_edges: Dict[str, dict] = {}
            if include_containment_edges and cset:
                seen_nodes, cont_edges = await self._containment_ancestors(
                    s, graph_id, branch_id, set(seen_nodes), cset, as_of_seq)
            node_vals = await self._current_values(s, graph_id, branch_id, seen_nodes, as_of_seq)

        nodes = {eid: p for eid, p in node_vals.items() if p is not None and not _is_edge_payload(p)}
        urn_of = {eid: (p.get("urn") or f"gv:{eid}") for eid, p in nodes.items()}
        out_nodes = [_graphnode_dict(eid, urn_of[eid], nodes[eid]) for eid in nodes]
        out_lineage = [_graphedge_dict(eid, p, urn_of) for eid, p in lineage_edges.items()
                       if _edge_src_tgt(p)[0] in nodes and _edge_src_tgt(p)[1] in nodes]
        out_cont = [_graphedge_dict(eid, p, urn_of) for eid, p in cont_edges.items()
                    if _edge_src_tgt(p)[0] in nodes and _edge_src_tgt(p)[1] in nodes]
        focus_type = (nodes.get(focus) or {}).get("entityType") or "unknown"
        return {
            "nodes": out_nodes,
            "edges": out_lineage,
            "containmentEdges": out_cont,
            "upstreamUrns": [urn_of[e] for e in upstream_ids if e in nodes],
            "downstreamUrns": [urn_of[e] for e in downstream_ids if e in nodes],
            "focus": {"urn": urn, "level": level, "entityType": focus_type},
            "effectiveLevel": level,
            "truncated": truncated,
            "truncationReason": ("max_nodes" if truncated else None),
        }

    async def expand_from_state(
        self, *, graph_id: str, source_urn: str, target_urn: str, next_level: int,
        lineage_edge_types: Sequence[str], containment_edge_types: Sequence[str],
        max_nodes: int, branch_id: Optional[str] = None, as_of_seq: Optional[int] = None,
        include_containment_edges: bool = True,
    ) -> Dict[str, object]:
        """Branch/as-of-aware RAW expand — the draft/as-of counterpart of the provider's
        ``expand_aggregated``. A draft carries only RAW lineage, so this returns the raw lineage
        edges from the source anchor's containment subtree to the target anchor's subtree (bounded
        by ``max_nodes``), plus the ancestor chains for the canvas invariant. ``next_level`` is
        informational (no level rollup on a draft). Mirrors TraceResult, focused on the source."""
        lset = {t.upper() for t in lineage_edge_types} if lineage_edge_types else None
        cset = {t.upper() for t in (containment_edge_types or [])}
        async with self._session() as s:
            if branch_id is None:
                branch_id = await self._main_branch_id(s, graph_id)
            src = await self._eid_for_urn(s, graph_id, branch_id, source_urn, as_of_seq)
            tgt = await self._eid_for_urn(s, graph_id, branch_id, target_urn, as_of_seq)
            if src is None or tgt is None:
                return {
                    "nodes": [], "edges": [], "containmentEdges": [],
                    "upstreamUrns": [], "downstreamUrns": [],
                    "focus": {"urn": source_urn, "level": next_level, "entityType": "unknown"},
                    "effectiveLevel": next_level, "truncated": False, "truncationReason": "orphan",
                }
            src_sub = await self._containment_descendants(
                s, graph_id, branch_id, {src}, cset, as_of_seq, max_nodes) if cset else {src}
            tgt_sub = await self._containment_descendants(
                s, graph_id, branch_id, {tgt}, cset, as_of_seq, max_nodes) if cset else {tgt}
            lineage_edges: Dict[str, dict] = {}
            result_nodes: set = set()
            for eid, p in (await self._incident_live_edges(
                    s, graph_id, branch_id, src_sub, as_of_seq, sides=("source",),
                    edge_types=lset)).items():
                et = (p.get("edgeType") or "").upper()
                if et in cset or (lset is not None and et not in lset):
                    continue
                a, b = _edge_src_tgt(p)
                if a in src_sub and b in tgt_sub:
                    lineage_edges[eid] = p
                    result_nodes.add(a)
                    result_nodes.add(b)
            truncated = len(result_nodes) >= max_nodes
            cont_edges: Dict[str, dict] = {}
            if include_containment_edges and cset and result_nodes:
                result_nodes, cont_edges = await self._containment_ancestors(
                    s, graph_id, branch_id, set(result_nodes), cset, as_of_seq)
            node_vals = await self._current_values(s, graph_id, branch_id, result_nodes, as_of_seq)

        nodes = {eid: p for eid, p in node_vals.items() if p is not None and not _is_edge_payload(p)}
        urn_of = {eid: (p.get("urn") or f"gv:{eid}") for eid, p in nodes.items()}
        out_nodes = [_graphnode_dict(eid, urn_of[eid], nodes[eid]) for eid in nodes]
        out_lineage = [_graphedge_dict(eid, p, urn_of) for eid, p in lineage_edges.items()
                       if _edge_src_tgt(p)[0] in nodes and _edge_src_tgt(p)[1] in nodes]
        out_cont = [_graphedge_dict(eid, p, urn_of) for eid, p in cont_edges.items()
                    if _edge_src_tgt(p)[0] in nodes and _edge_src_tgt(p)[1] in nodes]
        focus_type = (nodes.get(src) or {}).get("entityType") or "unknown"
        return {
            "nodes": out_nodes,
            "edges": out_lineage,
            "containmentEdges": out_cont,
            "upstreamUrns": [],
            "downstreamUrns": [urn_of[e] for e in (result_nodes - {src}) if e in nodes],
            "focus": {"urn": source_urn, "level": next_level, "entityType": focus_type},
            "effectiveLevel": next_level,
            "truncated": truncated,
            "truncationReason": ("max_nodes" if truncated else None),
        }

    async def entity_history(
        self, *, graph_id: str, entity_id: str, viewer: Optional[Viewer] = None,
    ) -> List[dict]:
        """Full revision timeline of one entity (plan §7 tier 1). With a ``viewer``, versions written
        on drafts the caller can't read are dropped (the published main history stays visible)."""
        async with self._session() as s:
            rows = (
                await s.execute(
                    select(NodeVersionORM)
                    .where(
                        NodeVersionORM.graph_id == graph_id,
                        NodeVersionORM.entity_id == entity_id,
                    )
                    .order_by(NodeVersionORM.commit_seq, NodeVersionORM.created_at)
                )
            ).scalars().all()
            if not rows:
                rows = (
                    await s.execute(
                        select(EdgeVersionORM)
                        .where(
                            EdgeVersionORM.graph_id == graph_id,
                            EdgeVersionORM.entity_id == entity_id,
                        )
                        .order_by(EdgeVersionORM.commit_seq, EdgeVersionORM.created_at)
                    )
                ).scalars().all()
            if viewer is not None:
                ok = await self._readable_branch_ids(s, [r.branch_id for r in rows], viewer)
                rows = [r for r in rows if r.branch_id in ok]
            return [
                {
                    "commit_id": r.commit_id,
                    "commit_seq": r.commit_seq,
                    "branch_id": r.branch_id,
                    "op": r.op,
                    "content_hash": r.content_hash,
                    "prev_content_hash": r.prev_content_hash,
                    "actor": r.actor,
                    "change_reason": r.change_reason,
                    "payload": r.payload,
                    "created_at": r.created_at,
                }
                for r in rows
            ]

    @staticmethod
    def _commit_meta(c: "CommitORM") -> dict:
        # The commit log's wire shape: keep ``CommitLogEntry`` (endpoints/versioning.py) in step.
        kind = c.actor_kind or provenance.actor_kind(c.actor)
        return {
            "commit_id": c.id, "commit_seq": c.commit_seq,
            "parent_commit_id": c.parent_commit_id, "kind": c.kind,
            "message": c.message, "actor": c.actor, "contributors": c.contributors,
            "source_branch_id": c.source_branch_id,
            "source_commit_count": c.source_commit_count,
            "originating_view_id": c.originating_view_id,
            "merkle_root": c.merkle_root, "stats": c.stats, "created_at": c.created_at,
            "actor_kind": kind, "api_key_id": c.api_key_id, "correlation_id": c.correlation_id,
            "automation": provenance.is_automation(kind, c.actor, c.api_key_id),
            "change_reason": c.change_reason,
        }

    async def commit_log(
        self, *, graph_id: str, branch_id: Optional[str] = None,
        originating_view_id: Optional[str] = None, published_only: bool = False,
        limit: int = 100, offset: int = 0, before: Optional[int] = None,
        after: Optional[int] = None, viewer: Optional[Viewer] = None,
        origin: Optional[str] = None,
    ) -> List[dict]:
        """Newest-first commit log for a graph (plan §7). Default: a branch (``main`` if
        unset). When ``originating_view_id`` is given, scope to that view's history.

        ``before`` / ``after`` are exclusive bounds on ``commit_seq`` — exact keyset paging on
        one branch, where seqs are unique and only ever grow. ``main``'s log stops at its head:
        enabling version control writes the import commit before the head moves to it, and
        every other read path already stops there, so a commit the log shows has landed and
        will never change its place.

        Two view-scoped modes:
        - ``published_only=False`` (raw): every commit attributed to the view across ALL
          branches — the draft checkpoints/edits plus the squash on main. Fine-grained but
          noisy; a single-view graph shows far more rows than the graph's ``main`` log.
        - ``published_only=True`` (the "This view" default): only the PUBLISHED (``main``)
          timeline as it originated from this view — the view's squash-publishes PLUS the
          graph-level events every view shares (genesis / import / revert, which carry no
          view). For a single-view data source this equals the whole-graph log by
          construction; each squash then drills down to its raw commits via
          :meth:`squashed_commits`. Scales cleanly: reads the bounded ``main`` timeline
          (covered by ``uq_commits_branch_seq``), not every draft commit ever made.

        A fork's log holds only its own divergence — inherited history lives on the parent.
        With a ``viewer``, a draft branch is gated (:meth:`_branch_readable`) and the
        raw view-scoped log drops non-viewable drafts (published_only rows are all on the
        readable ``main``).

        ``origin``: ``people`` (made by a person by hand) or ``automation`` (a service account,
        the platform, or any API key — :mod:`.provenance`); every commit when unset."""
        commits, _more = await self.commit_log_page(
            graph_id=graph_id, branch_id=branch_id, originating_view_id=originating_view_id,
            published_only=published_only, limit=limit, offset=offset, before=before,
            after=after, viewer=viewer, origin=origin)
        return commits

    async def commit_log_page(
        self, *, graph_id: str, branch_id: Optional[str] = None,
        originating_view_id: Optional[str] = None, published_only: bool = False,
        limit: int = 100, offset: int = 0, before: Optional[int] = None,
        after: Optional[int] = None, viewer: Optional[Viewer] = None,
        origin: Optional[str] = None,
    ) -> Tuple[List[dict], bool]:
        """:meth:`commit_log`, and whether more commits lie past this page — counted before the
        raw view-scoped log drops drafts the viewer can't read, so a short page there is never
        mistaken for the end."""
        async with self._session() as s:
            stmt = select(CommitORM).where(CommitORM.graph_id == graph_id)
            main_id = None
            if originating_view_id is not None and published_only:
                main_id = await self._main_branch_id(s, graph_id)
                stmt = stmt.where(
                    CommitORM.branch_id == main_id,
                    or_(CommitORM.originating_view_id == originating_view_id,
                        CommitORM.originating_view_id.is_(None)),
                )
            elif originating_view_id is not None:
                stmt = stmt.where(CommitORM.originating_view_id == originating_view_id)
            else:
                if branch_id is None:
                    branch_id = await self._main_branch_id(s, graph_id)
                branch = await self._get_branch(s, graph_id, branch_id)
                await self._assert_branch_readable(s, branch, viewer)
                stmt = stmt.where(CommitORM.branch_id == branch_id)
                if branch.kind == "main":
                    main_id = branch_id
            if main_id is not None:
                head = (await s.get(GraphORM, graph_id)).main_head_commit_seq
                stmt = stmt.where(CommitORM.commit_seq <= head)
            if before is not None:
                stmt = stmt.where(CommitORM.commit_seq < before)
            if after is not None:
                stmt = stmt.where(CommitORM.commit_seq > after)
            if origin is not None:
                cols = (CommitORM.actor_kind, CommitORM.actor, CommitORM.api_key_id)
                stmt = stmt.where(provenance.is_people_sql(*cols) if origin == "people"
                                  else provenance.is_automation_sql(*cols))
            rows = (await s.execute(
                stmt.order_by(CommitORM.commit_seq.desc()).limit(limit + 1).offset(offset)
            )).scalars().all()
            has_more = len(rows) > limit
            rows = rows[:limit]
            if viewer is not None and originating_view_id is not None and not published_only:
                ok = await self._readable_branch_ids(s, [r.branch_id for r in rows], viewer)
                rows = [r for r in rows if r.branch_id in ok]
            # A published revision names the draft it came from (source_drafts).
            drafts = await source_drafts(s, rows)
            out = []
            for r in rows:
                meta = self._commit_meta(r)
                meta.update(drafts.get(r.id, {}))
                out.append(meta)
            return out, has_more

    async def squashed_commits(
        self, *, graph_id: str, commit_id: str, limit: int = 100, offset: int = 0,
    ) -> List[dict]:
        """The raw draft commits squashed into a squash/merge commit — its provenance,
        newest-first and paginated. Reads the squash's stored ``source_commit_ids`` (the
        draft's own checkpoints/edits, retained after publish) and fetches that bounded set.
        Empty for a non-squash commit (genesis/edit/import have no source commits). This is
        the drill-down behind the "merged N commits" affordance so the published "This view"
        timeline stays short while every squash remains fully auditable on demand."""
        async with self._session() as s:
            ids = (await s.execute(select(CommitORM.source_commit_ids).where(
                CommitORM.graph_id == graph_id, CommitORM.id == commit_id))).scalar_one_or_none()
            if not ids:
                return []
            rows = (await s.execute(select(CommitORM).where(
                CommitORM.graph_id == graph_id, CommitORM.id.in_(list(ids)),
            ).order_by(CommitORM.commit_seq.desc()).limit(limit).offset(offset))).scalars().all()
            return [self._commit_meta(r) for r in rows]
    async def diff_commits(
        self, *, graph_id: str, branch_id: str, from_seq: int, to_seq: int,
        viewer: Optional[Viewer] = None,
    ) -> Dict[str, object]:
        """Field-level diff between two commits of a branch (plan §7), **O(changed)**:
        scans only the version rows in ``(from_seq, to_seq]`` (a commit writes rows
        only for changed entities), then resolves each changed entity's value at
        each endpoint. Never reconstructs full graph state."""
        async with self._session() as s:
            branch = await self._get_branch(s, graph_id, branch_id)
            await self._assert_branch_readable(s, branch, viewer)
            self._require_changes(branch)
            changed = await self._changed_in_window(s, graph_id, branch_id, from_seq, to_seq)
            if not changed:
                return {"added": [], "removed": [], "modified": {}}
            a = await self._values_at(s, graph_id, branch_id, changed, from_seq)
            b = await self._values_at(s, graph_id, branch_id, changed, to_seq)
            # As :meth:`_commit_diff_states` reads it: the per-commit summary == the flat diff.
            await self._inherited_before(s, graph_id, branch, changed, a, from_seq, to_seq)
            return diff_states(a, b)

    async def diff_branch_vs_base(
        self, *, graph_id: str, branch_id: str, viewer: Optional[Viewer] = None,
        payloads: str = "all",
    ) -> Dict[str, object]:
        """UI-shaped net diff of a draft against its base (``main`` at the branch
        point): full node/edge payloads with before/after, classified
        added/removed/modified. This is the shape the canvas diff overlay needs —
        a removed entity renders as a ghost, so it carries its whole payload, not
        just an id.

        Unlike :meth:`diff_commits` (two seqs on one branch), this is a *cross-branch*
        diff: a draft numbers its commits in its own seq space, so the change set is
        the entities the draft wrote rows for (bounded by draft size). ``before`` is
        each entity's value on ``main`` at the branch point; ``after`` its effective
        value on the draft (base overlaid with the draft's edits).

        ``payloads="changes"`` classifies the same way from content hashes, without loading a
        modified entity's payloads: a modified entry is its ``entityId`` and ``kind`` alone, while
        added and removed entries keep the payload the canvas draws them from. It is what the
        draft bar needs — counts and which nodes to ring — up to ``DIFF_TREE_MAX_CHANGES`` changes.

        A draft past it lists nothing, before anything is read: a payload per added and removed
        entity is tens of megabytes at 100,000. Its readers use its change list
        (:meth:`change_summary`, :meth:`change_index_compact`) instead. ``payloads="changes"``
        answers how many it changed (``tooLarge: {changed, limit}``, the lists empty), which is how
        the draft bar learns to: one indexed count, so the bar shows the total at once.
        ``payloads="all"`` is :class:`DiffTooLarge`."""
        async with self._session() as s:
            branch = await self._get_branch(s, graph_id, branch_id)
            await self._assert_branch_readable(s, branch, viewer)
            self._require_changes(branch)
            changed_n = await self._change_count(s, graph_id, branch_id)
            if changed_n > config.DIFF_TREE_MAX_CHANGES:
                if payloads == "changes":
                    return {"added": [], "removed": [], "modified": [],
                            "tooLarge": {"changed": changed_n, "limit": config.DIFF_TREE_MAX_CHANGES}}
                raise DiffTooLarge(changed_n, config.DIFF_TREE_MAX_CHANGES)
            main_id = await self._main_branch_id(s, graph_id)
            base_seq = branch.base_commit_seq or 0
            if payloads == "changes":
                return await self._diff_changes_vs_base(s, graph_id, branch_id, main_id, base_seq)
            changed: set = set()
            for model in (NodeVersionORM, EdgeVersionORM):
                rows = (await s.execute(
                    select(model.entity_id).where(
                        model.graph_id == graph_id, model.branch_id == branch_id,
                    ).distinct()
                )).scalars().all()
                changed.update(rows)
            if not changed:
                return {"added": [], "removed": [], "modified": []}
            before = await self._values_at(s, graph_id, main_id, changed, base_seq)
            after = await self._current_values(s, graph_id, branch_id, list(changed))
        added: List[dict] = []
        removed: List[dict] = []
        modified: List[dict] = []
        for eid in changed:
            # A degenerate empty payload ({}) is not a live entity (no urn/entityType/endpoints) —
            # normalize it to absent so it reads as a deletion, never as a node that fails GraphNode
            # validation downstream (the reported 500) or shows as an empty diff row. Guards against
            # any pre-existing malformed row as well as a freshly-corrupt one.
            b, a = before.get(eid) or None, after.get(eid) or None
            if b is None and a is None:
                continue
            kind = "edge" if _is_edge_payload(a or b or {}) else "node"
            if b is None:
                added.append({"entityId": eid, "kind": kind, "after": a})
            elif a is None:
                removed.append({"entityId": eid, "kind": kind, "before": b})
            elif b != a:
                modified.append({"entityId": eid, "kind": kind, "before": b, "after": a})
        return {"added": added, "removed": removed, "modified": modified}

    async def _diff_changes_vs_base(self, s, graph_id, branch_id, main_id, base_seq) -> Dict[str, object]:
        """:meth:`diff_branch_vs_base` with ``payloads="changes"``: the draft's heads against
        main's content hashes at the branch point. An empty payload counts as absent, as there."""
        heads = await self._head_index(s, graph_id, branch_id)
        before = await self._hashes_at(s, graph_id, main_id, list(heads), base_seq)
        added_refs: Dict[str, tuple] = {}
        removed_ids: List[str] = []
        modified: List[dict] = []
        for eid, h in heads.items():
            b = before.get(eid)                              # live at the branch point
            if b is None and h.live:
                added_refs[eid] = (h.kind, graph_id, h.version_id)
            elif b is not None and not h.live:
                removed_ids.append(eid)
            elif b is not None and b.content_hash != h.content_hash:
                modified.append({"entityId": eid, "kind": b.kind})
        after = await self._payloads_by_version(s, added_refs.values())
        gone = await self._values_at(s, graph_id, main_id, removed_ids, base_seq)
        # Each entity named as the canvas names it — a node by its urn, an edge's ends by their
        # nodes' urns — the draft's as the draft holds them, a removed one's as main did at the
        # branch point. Entity ids stay ``entityId``: an imported node's is not its urn.
        now_ends = _payload_ends({vid: after.get(vid) for _k, _g, vid in added_refs.values()})
        now_ends |= {x for m in modified if m["kind"] != "node"
                     for x in (heads[m["entityId"]].src, heads[m["entityId"]].tgt) if x}
        now_urns = await self._current_urns(s, graph_id, branch_id, now_ends, known=heads)
        was_urns = await self._current_urns(s, graph_id, main_id, _payload_ends(gone), as_of_seq=base_seq)

        def _named(eid: str, kind: str, value: Optional[dict], urns: Mapping[str, str]) -> dict:
            h, b = heads.get(eid), before.get(eid)
            if kind == "node":
                return {"urn": (value or {}).get("urn") or (h and h.urn) or (b and b.urn)
                        or f"gv:{eid}"}
            src, tgt = _edge_src_tgt(value) if value else (h.src, h.tgt)
            return {"sourceUrn": _end(urns, src), "targetUrn": _end(urns, tgt)}

        return {
            "added": [{"entityId": eid, "kind": kind, "after": after[vid],
                       **_named(eid, kind, after[vid], now_urns)}
                      for eid, (kind, _, vid) in added_refs.items() if after.get(vid)],
            "removed": [{"entityId": eid, "kind": before[eid].kind, "before": gone[eid],
                         **_named(eid, before[eid].kind, gone[eid], was_urns)}
                        for eid in removed_ids if gone.get(eid)],
            "modified": [{**m, **_named(m["entityId"], m["kind"], None, now_urns)} for m in modified],
        }

    async def branch_overlay_delta(self, *, graph_id: str, branch_id: str,
                                   extend: Optional[Mapping[str, object]] = None,
                                   root_at: Optional[int] = None) -> Dict[str, object]:
        """The draft's patch set vs **main at the draft's fork point**, **reader-shaped** for a
        read-overlay (:class:`DraftOverlayProvider`): the draft's effective nodes/edges to upsert
        and the before-values of those it removed, PLUS a rewind of any change main took after the
        fork (see below). Bounded by draft size + main's post-fork advance. **Empty only when the
        draft has no edits AND is up to date with main** — that is the pure pass-through case (the
        draft reads exactly like ``main``).

        Fork-point isolation: the overlay is applied on a LIVE main (head) read, but a draft must
        read ``main`` AS OF ITS FORK POINT ⊕ its own edits. So when main advanced after the fork
        (another branch merged into it), this patch also rewinds those advances — main-added
        entities are removed, main-modified/deleted ones restored to their fork-point value — for
        every entity the draft did not itself touch. Without this a draft silently reflects changes
        it never merged (a commit-less "pull"). Edge endpoints are named by their nodes' urns
        (:meth:`_current_urns`), as the projector names them in FalkorDB: an imported node's
        ``entity_id`` is not its urn.

        A node the draft MODIFIED comes as ``nodesModified`` — its urn and entity id, never its
        payload: a reader loads the payloads of just the nodes it is about to serve
        (:meth:`overlay_payloads`), so a draft that changed 100k nodes costs each read a page of
        payloads, not 100k of them. A node the draft created comes as a skeleton in
        ``nodesUpsert`` — what its version row says (urn, entityId, entityType, displayName,
        qualifiedName; ``lazy``), all a reader lists, matches and searches it by — and an edge the
        draft added or changed likewise (id, edgeType, its ends; ``lazy``): a reader loads their
        payloads too for what it serves (``overlay_payloads``, ``kind='edge'``). One it removed
        comes as its urn or, for an edge, its type and ends. The rewind of main's post-fork advance
        comes the same way (:meth:`_rewound`): a draft's value of an entity it did not touch is
        main's at its branch point, which is what a read loads for it. So building the patch set
        reads no payload, whatever the draft's size or main's advance since it branched.

        A fork's ``main`` is read the same way over its root's store: its patch set is
        :meth:`_fork_overlay_delta`'s, against the root at ``root_at`` (the version the root's key
        serves; its head when None), and ``extend`` is one an earlier call returned for it."""
        empty = {"nodesUpsert": [], "nodesModified": [], "nodesRemove": [], "edgesUpsert": [],
                 "edgesRemove": [], "nodesNew": []}
        async with self._session() as s:
            branch = await self._get_branch(s, graph_id, branch_id)
            if branch.kind == "main":
                graph = await s.get(GraphORM, graph_id)
                if graph is not None and graph.fork_parent_graph_id:
                    return await self._fork_overlay_delta(s, graph, branch, extend, root_at)
            if getattr(branch, "status", None) == "merged":
                # Everything the draft changed is IN main now: reading it as main ⊕ its edits
                # applied them twice — each added child counted again in its parent's count (a
                # "Load 2 more" that loads nothing in a tab still showing the published draft).
                return empty
            main_id = await self._main_branch_id(s, graph_id)
            graph = await s.get(GraphORM, graph_id)
            base_seq = branch.base_commit_seq or 0
            head_seq = graph.main_head_commit_seq if graph is not None else base_seq
            heads = await self._head_index(s, graph_id, branch_id)
            changed: set = set(heads)
            # Fork-point isolation: entities MAIN advanced in (base_seq, head] since this draft forked,
            # minus the draft's own touched set (its edits already win via the delta below). The overlay
            # applies on a LIVE main (head) read, so without this a draft silently reflects any change
            # another branch merged into main — a commit-less "pull". Empty when the draft is up to date.
            advanced: set = set()
            if head_seq > base_seq:
                advanced = (await self._changed_in_window(
                    s, graph_id, main_id, base_seq, head_seq)) - changed
            if not changed and not advanced:
                return empty                       # no draft edits AND up to date → pure pass-through
            node_ids = [eid for eid, h in heads.items() if h.kind == "node"]
            edge_ids = [eid for eid, h in heads.items() if h.kind != "node"]
            # Which the draft created, modified or removed, from hashes; what each is, from version
            # rows — no payload (a draft's own edges are what it holds now: its heads). Its edges
            # are counted against where the store holds them: main at its head, not at the branch
            # point, where an edge main deleted or re-pointed since would be counted nowhere.
            base_nodes = await self._hashes_at(s, graph_id, main_id, node_ids, base_seq)
            held = await self._hashes_at(s, graph_id, main_id, edge_ids, head_seq) if edge_ids else {}
            # Edge ends by urn: the draft's edges as the draft holds their ends (its own nodes,
            # then main at the branch point); the store's as main's head holds them.
            urns = await self._current_urns(s, graph_id, branch_id, _ends(heads), known=heads)
            held_urns = await self._current_urns(s, graph_id, main_id, _ends(held), as_of_seq=head_seq)
            # ── Fork-point rewind ── undo main's post-fork advances so the read reflects main@base_seq
            # ⊕ the draft (never live main), for each entity main changed after the fork that the
            # draft did NOT touch: main-ADDED → removed from the read; main-DELETED → restored;
            # main-MODIFIED → its fork-point value, loaded when a read serves it, and an edge main
            # moved counted where it ran then (``was``), never twice. Bounded by main's advance,
            # told from hashes: a 100k publish costs the drafts still open a classification of it,
            # never its payloads. A fork's: its parent's at the fork point for what its main has no
            # row of.
            rewind = (await self._rewound(s, graph_id, main_id, advanced, base_seq, head_seq)
                      if advanced else None)
        # One dict per entity the draft changed: built in a thread, as its head index was — on a
        # draft's first read this runs in the web process, and 200k of them are a stall of their own.
        nodes_upsert, nodes_modified, nodes_remove, edges_upsert, edges_remove, nodes_new = (
            await asyncio.to_thread(_overlay_patch, heads, node_ids, edge_ids, base_nodes, held,
                                    urns, held_urns))
        if rewind is not None:
            nodes_upsert += rewind["nodesUpsert"]
            nodes_modified += rewind["nodesModified"]
            nodes_remove += rewind["nodesRemove"]
            edges_upsert += rewind["edgesUpsert"]
            edges_remove += rewind["edgesRemove"]
            nodes_new += rewind["nodesNew"]
        return {"nodesUpsert": nodes_upsert, "nodesModified": nodes_modified, "nodesRemove": nodes_remove,
                "edgesUpsert": edges_upsert, "edgesRemove": edges_remove, "nodesNew": nodes_new}

    async def _fork_overlay_delta(self, s, fork: GraphORM, main: BranchORM,
                                  extend: Optional[Mapping[str, object]],
                                  root_at: Optional[int] = None) -> Dict[str, object]:
        """A fork's ``main`` as a patch set over its root's store (the graph up its
        ``fork_parent_graph_id`` that is no fork): the fork's value at its head against the root's
        at the root's head (:func:`_fork_patch`), for every entity the two may differ on — the
        fork's own changes (its heads), each fork between it and the root up to the base the level
        below reads it at, and the root's changes since the outermost base. Bounded by those
        changes, never by the graph, and told from hashes and version-row columns: a reader loads
        the fork's value of what it serves (:meth:`overlay_payloads`, through :meth:`_layers` —
        its own, or its parent's at the base).

        ``root_at``: the root's seq its store holds, when not its head — the version the root's key
        serves while its projection catches up or rebuilds. The patch set is then against the root
        there, and holds the root's changes between it and the outermost base, either way.

        ``since`` says what it is of: the fork's head, the seq each of its layers reads, the root's
        seq. ``extend`` — one an earlier call returned, of the same fork head and bases — is
        extended by the root's changes since its root seq instead of built again."""
        layers = await self._layers(s, fork.id, main.id, fork.main_head_commit_seq)
        root_id, root_main, base = layers[-1]
        root_head = ((await s.get(GraphORM, root_id)).main_head_commit_seq if root_at is None
                     else root_at)
        since = {"head": main.head_commit_id, "layers": [at for _g, _b, at in layers],
                 "rootHead": root_head}
        prev = (extend or {}).get("since")
        if (prev and prev["head"] == since["head"] and prev["layers"] == since["layers"]
                and prev["rootHead"] <= root_head):
            ids = await self._changed_in_window(s, root_id, root_main, prev["rootHead"], root_head)
            window = await self._fork_classified(s, layers, ids, root_head)
            return {**await asyncio.to_thread(_extended_patch, extend, window, ids), "since": since}
        heads = await self._head_index(s, fork.id, main.id)
        ids = set(heads)
        for gid, bid, at in layers[1:-1]:              # each fork between: its own, to its base
            ids |= await self._own_changes(s, gid, bid, at)
        if root_head != base:                          # the root's, between its store and the base
            ids |= await self._changed_in_window(s, root_id, root_main, *sorted((base, root_head)))
        return {**await self._fork_classified(s, layers, ids, root_head, heads), "since": since}

    async def _fork_classified(self, s, layers, ids, root_head: int,
                               heads: Optional[Mapping[str, "_Head"]] = None) -> Dict[str, list]:
        """:func:`_fork_patch` of ``ids``: the fork's value at its head — from ``heads``, its own,
        where it has one, else through its layers (``layers``, :meth:`_layers` at its head) —
        against the root's at ``root_head``."""
        fork_id, fork_main, head_seq = layers[0]
        if heads is None:
            ours = await self._hashes_at(s, fork_id, fork_main, ids, head_seq)
        else:
            ours = {eid: _Stored(h.kind, h.content_hash, h.urn, h.type, h.src, h.tgt, h.name, h.qname)
                    for eid, h in heads.items() if h.live and eid in ids}
            rest = [eid for eid in ids if eid not in heads]
            if rest:
                ours.update(await self._hashes_at(s, *layers[1][:2], rest, layers[1][2]))
        root_id, root_main, _base = layers[-1]
        theirs = await self._hashes_at(s, root_id, root_main, ids, root_head)
        our_urns = await self._current_urns(s, fork_id, fork_main, _ends(ours), known=ours)
        their_urns = await self._current_urns(s, root_id, root_main, _ends(theirs),
                                              as_of_seq=root_head, known=theirs)
        return await asyncio.to_thread(_fork_patch, ids, ours, theirs, our_urns, their_urns)

    async def _own_changes(self, s, graph_id: str, branch_id: str, at: int) -> set:
        """Entity ids a branch's own commits up to ``at`` touched — its rows alone, where
        :meth:`_changed_in_window` adds a fork's parent's between its bases."""
        changed: set = set()
        for model in (NodeVersionORM, EdgeVersionORM):
            changed.update((await s.execute(select(model.entity_id).where(
                model.graph_id == graph_id, model.branch_id == branch_id,
                model.commit_seq <= at).distinct())).scalars().all())
        return changed

    @staticmethod
    async def _own_change_count(s, graph_id: str, branch_id: str, lo: int, hi: int, cap: int) -> int:
        """How many entities a branch's own commits in ``(lo, hi]`` touched, counted no further than
        ``cap + 1`` a kind: the size of a window that may be large, at the cost of ``cap``."""
        total = 0
        for model in (NodeVersionORM, EdgeVersionORM):
            ids = select(model.entity_id).where(
                model.graph_id == graph_id, model.branch_id == branch_id,
                model.commit_seq > lo, model.commit_seq <= hi).distinct().limit(cap + 1).subquery()
            total += int(await s.scalar(select(func.count()).select_from(ids)) or 0)
        return total

    async def _fork_candidates(self, s, fork: GraphORM, main_id: str, cap: int,
                               layers: Optional[list] = None,
                               root_head: Optional[int] = None) -> int:
        """At least as many entities as a fork's patch set classifies (:meth:`_fork_overlay_delta`):
        its own changes, each fork between up to its base and the root's since the outermost base,
        each counted no further than ``cap + 1``. Kept per version of the fork (its head, the base
        each layer reads, its root's head) and ``cap``: while none of them moves, history being
        append-only, nothing it counts does."""
        if layers is None:
            layers = await self._layers(s, fork.id, main_id, fork.main_head_commit_seq)
        root_id, root_main, base = layers[-1]
        if root_head is None:
            root_head = (await s.get(GraphORM, root_id)).main_head_commit_seq
        key = (fork.id, fork.main_head_commit_seq, tuple(at for _g, _b, at in layers), root_head, cap)
        if key in _FORK_COUNTS:
            _FORK_COUNTS.move_to_end(key)
            return _FORK_COUNTS[key]
        own = select(EntityHeadORM.entity_id).where(
            EntityHeadORM.graph_id == fork.id, EntityHeadORM.branch_id == main_id).limit(cap + 1)
        total = int(await s.scalar(select(func.count()).select_from(own.subquery())) or 0)
        for gid, bid, at in layers[1:-1]:
            total += await self._own_change_count(s, gid, bid, -1, at, cap)
        total += await self._own_change_count(s, root_id, root_main, *sorted((base, root_head)), cap)
        _FORK_COUNTS[key] = total
        while len(_FORK_COUNTS) > _FORK_COUNTS_KEPT:
            _FORK_COUNTS.popitem(last=False)
        return total

    async def fork_read_plan(self, graph_id: str) -> Dict[str, object]:
        """What reading a fork's ``main`` takes, read in one session: its version (as
        :meth:`overlay_version` gives it — the reader is handed it, so its first read does not
        compute it again); how it is read (``reads_from``, :meth:`fork_reads_from`'s answer from
        the count kept per version); its root (graph, ``main``, data source, in the trash or not);
        and the root's store as its ``projection_state`` row says it is now: its committed and
        projected seqs, its status (``fresh`` by :func:`serves_head`), the version of the root's
        main its key serves (``serving``, :func:`serving_seq`), whether a window is in flight or a
        pass failed (``window_rows``, ``last_error``), its pin, and its class and size (what marks
        a read of it while it is out of FalkorDB, ``residency.mark``). The version and the count
        are of the fork against its root at the version a fork reads in that key
        (:func:`fork_serving_seq`), else at the root's head. That row is read every time: an
        eviction moves the store without moving any seq the version holds.
        With residency on, a person's read holds the root's read lease after this, and its store as
        then read decides instead (``ContextEngine._fork_main_reader``)."""
        async with self._session() as s:
            graph = await s.get(GraphORM, graph_id)
            if graph is None or not graph.fork_parent_graph_id:
                raise ValueError(f"not a fork: {graph_id}")
            main_id = await self._main_branch_id(s, graph_id)
            branch = await self._get_branch(s, graph_id, main_id)
            layers = await self._layers(s, graph_id, main_id, graph.main_head_commit_seq)
            root_id, root_main, _base = layers[-1]
            root = await s.get(GraphORM, root_id)
            ps = await s.get(ProjectionStateORM, root_id)
            committed = root.main_head_commit_seq
            projected = ps.projected_commit_seq if ps is not None else 0
            status = ps.status if ps is not None else "idle"
            await build_policy.resolve()
            serving = serving_seq(projected, committed, status,
                                  ps.served_commit_seq if ps is not None else None,
                                  _read_mode(ps, root).max_lag)
            window_rows = ps.window_rows if ps is not None else None
            last_error = ps.last_error if ps is not None else None
            on_key = fork_serving_seq(serving, serves_head(projected, committed, status), status,
                                      window_rows, last_error)
            root_at = committed if on_key is None else on_key
            n = await self._fork_candidates(s, graph, main_id, config.FORK_REWIND_MAX,
                                            layers=layers, root_head=root_at)
            return {
                "main_id": main_id,
                "version": (branch.head_commit_id, tuple(at for _g, _b, at in layers), root_at,
                            getattr(branch, "status", None)),
                "reads_from": "postgres" if n > config.FORK_REWIND_MAX else "overlay",
                "root_id": root_id, "root_main": root_main,
                "root_data_source_id": root.data_source_id, "root_trashed": root.deleted_at is not None,
                "committed": committed, "projected": projected, "status": status,
                "fresh": serves_head(projected, committed, status), "serving": serving,
                "window_rows": window_rows, "last_error": last_error,
                "falkor_provider": ps.falkor_provider if ps is not None else None,
                "falkor_graph_name": ps.falkor_graph_name if ps is not None else None,
                "residency": ps.residency if ps is not None else None,
                "size_bytes": ps.size_bytes if ps is not None else None,
            }

    async def fork_reads_from(self, graph_id: str) -> str:
        """How a fork's ``main`` is read: ``"overlay"``, its patch set over its root's store, or —
        past ``config.FORK_REWIND_MAX`` entities to classify — ``"postgres"``, its layered reads
        (``VersionedBranchProvider``)."""
        async with self._session() as s:
            graph = await s.get(GraphORM, graph_id)
            main_id = await self._main_branch_id(s, graph_id)
            n = await self._fork_candidates(s, graph, main_id, config.FORK_REWIND_MAX)
        return "postgres" if n > config.FORK_REWIND_MAX else "overlay"

    async def revision_read_plan(self, graph_id: str, as_of_seq: int) -> Dict[str, object]:
        """What reading ``main`` as it was at revision ``as_of_seq`` takes, read in one session:
        main's id and head, the revision's commit, and how far behind the head it is — a count of
        the entities main changed since, capped at ``REVISION_REWIND_MAX`` and kept per
        (revision, head): history never changes, so neither does the count. ``too_far`` past the
        cap; ``fork`` when the graph is a fork's, whose past is not opened yet. ``ValueError`` for
        a seq that is not a revision of main's."""
        async with self._session() as s:
            graph = await s.get(GraphORM, graph_id)
            if graph is None:
                raise ValueError(f"unknown graph {graph_id}")
            main_id = await self._main_branch_id(s, graph_id)
            head = graph.main_head_commit_seq or 0
            commit_id = None
            if 0 <= as_of_seq <= head:
                commit_id = await s.scalar(select(CommitORM.id).where(
                    CommitORM.graph_id == graph_id, CommitORM.branch_id == main_id,
                    CommitORM.commit_seq == as_of_seq))
            if commit_id is None:
                raise ValueError(f"no revision {as_of_seq} on this graph's main")
            cap = config.REVISION_REWIND_MAX
            key = ("rev", graph_id, as_of_seq, head, cap)
            changed = _FORK_COUNTS.get(key)
            if changed is None:
                changed = await self._own_change_count(s, graph_id, main_id, as_of_seq, head, cap)
                _FORK_COUNTS[key] = changed
                while len(_FORK_COUNTS) > _FORK_COUNTS_KEPT:
                    _FORK_COUNTS.popitem(last=False)
            else:
                _FORK_COUNTS.move_to_end(key)
        return {"main_id": main_id, "head": head, "commit_id": commit_id, "changed": changed,
                "too_far": changed > cap, "fork": bool(graph.fork_parent_graph_id)}

    async def revision_overlay_delta(
        self, *, graph_id: str, as_of_seq: int, head_seq: int,
        extend: Optional[Mapping[str, object]] = None,
    ) -> Dict[str, object]:
        """``main`` as it was at revision ``as_of_seq``, as a patch set over ``main`` at
        ``head_seq`` — the store a read goes through: a fork of main at that revision with no
        changes of its own (:func:`_fork_patch`). For every entity main changed since, its value
        then against its value at the head, told from content hashes and version-row columns,
        never a payload; a read loads the values it serves (:meth:`overlay_payloads` with
        ``as_of_seq``). Bounded by what changed since the revision, never by the graph.

        ``head_seq`` is the head the caller keyed the delta by, so a delta is never built against
        another head than its key names. ``extend`` — one an earlier call returned for the same
        revision at an older head — is extended by what main changed since that head instead of
        built again. Never :meth:`branch_overlay_delta` for ``main``: its head index is all of it."""
        since = {"asOf": as_of_seq, "head": head_seq}
        async with self._session() as s:
            main_id = await self._main_branch_id(s, graph_id)
            prev = (extend or {}).get("since") or {}
            if prev.get("asOf") == as_of_seq and isinstance(prev.get("head"), int) \
                    and prev["head"] <= head_seq:
                ids = await self._changed_in_window(s, graph_id, main_id, prev["head"], head_seq)
                window = await self._rewound(s, graph_id, main_id, ids, as_of_seq, head_seq)
                return {**await asyncio.to_thread(_extended_patch, extend, window, ids), "since": since}
            cap = config.REVISION_REWIND_MAX
            own = await self._own_change_count(s, graph_id, main_id, as_of_seq, head_seq, cap)
            pairs = await self._composed_window(s, graph_id, main_id, as_of_seq, head_seq, own) \
                if own <= cap else None
            if pairs is not None:
                # Composed from each revision's kept changes: no window of history read again.
                ids = sorted(eid for eid, _b, _a in pairs)
                patch = await self._rewound(
                    s, graph_id, main_id, ids, as_of_seq, head_seq,
                    known=({e: b for e, b, _a in pairs if b is not None}, {e: a for e, _b, a in pairs if a is not None}))
            else:
                ids = sorted(await self._changed_in_window(s, graph_id, main_id, as_of_seq, head_seq))
                patch = await self._rewound(s, graph_id, main_id, ids, as_of_seq, head_seq)
        return {**patch, "since": since}

    async def _rewound(self, s, graph_id: str, main_id: str, ids, at_seq: int,
                       head_seq: int, known: Optional[Tuple[dict, dict]] = None) -> Dict[str, list]:
        """``ids`` as ``main`` held them at ``at_seq``, as a patch set over ``main`` at ``head_seq``
        (:func:`_fork_patch`): what main made since is removed, what it deleted is back, and what
        it changed is named — told from content hashes and version-row columns alone. A read loads
        the values it serves: a revision's at ``at_seq``, a draft's at its branch point. ``known``:
        each side's states already in hand (composed from kept revisions), as :meth:`_hashes_at`
        gives them."""
        if known is not None:
            ours, theirs = known
        else:
            ours = await self._hashes_at(s, graph_id, main_id, ids, at_seq)
            theirs = await self._hashes_at(s, graph_id, main_id, ids, head_seq)
        # Edge ends by urn, as main named them at each side's seq.
        our_urns = await self._current_urns(s, graph_id, main_id, _ends(ours), as_of_seq=at_seq,
                                            known=ours)
        their_urns = await self._current_urns(s, graph_id, main_id, _ends(theirs), as_of_seq=head_seq,
                                              known=theirs)
        return await asyncio.to_thread(_fork_patch, ids, ours, theirs, our_urns, their_urns)

    async def draft_reads_from(self, *, graph_id: str, branch_id: str, version: tuple) -> str:
        """Where a draft's canvas reads go: ``"overlay"`` (main's reader with the draft's patch set
        over it, built whole in each process) while the draft and what main changed since it
        branched add up to at most ``DRAFT_OVERLAY_MAX`` entities, and ``"postgres"`` (a page at a
        time through its head pointers, :mod:`.draft_heads`) past that, while main holds at most
        ``DRAFT_PG_MAIN_MAX``: read from Postgres, the top level, type lists and search go through
        main's nodes too. A merged draft's patch set is empty, and a draft its heads can't answer
        (on a fork, or before they carry identity) has no page-at-a-time reads: those are overlaid
        at any size. Counted no further than each limit, and kept per ``version``
        (:meth:`overlay_version`): while it holds, nothing it counts moves."""
        cap, main_cap = config.DRAFT_OVERLAY_MAX, config.DRAFT_PG_MAIN_MAX
        key = ("draft_reads_from", graph_id, branch_id, version, cap, main_cap)
        route = _FORK_COUNTS.get(key)
        if route is not None:
            _FORK_COUNTS.move_to_end(key)
            return route
        route = "overlay"
        async with self._session() as s:

            async def heads(branch: str, most: int) -> int:
                """How many head pointers ``branch`` holds, counted no further than past ``most``."""
                ids = select(EntityHeadORM.entity_id).where(
                    EntityHeadORM.graph_id == graph_id,
                    EntityHeadORM.branch_id == branch).limit(most + 1)
                return int(await s.scalar(select(func.count()).select_from(ids.subquery())) or 0)

            branch = await self._get_branch(s, graph_id, branch_id)
            main_id = await self._main_branch_id(s, graph_id)
            d = await draft_heads.draft_of(s, graph_id, branch_id, main_id, None)
            if d is not None and getattr(branch, "status", None) != "merged":
                total = await heads(branch_id, cap)
                if total <= cap and d.moved:
                    head = (await s.get(GraphORM, graph_id)).main_head_commit_seq
                    total += await self._own_change_count(s, graph_id, main_id, d.base, head, cap)
                if total > cap and await heads(main_id, main_cap) <= main_cap:
                    route = "postgres"
        _FORK_COUNTS[key] = route
        while len(_FORK_COUNTS) > _FORK_COUNTS_KEPT:
            _FORK_COUNTS.popitem(last=False)
        return route

    async def overlay_version(self, *, graph_id: str, branch_id: str,
                              root_at: Optional[int] = None) -> tuple:
        """What a draft's :meth:`branch_overlay_delta` depends on: the draft's head and branch point,
        main's head, and the draft's status. Equal versions give equal deltas, so a reader may
        reuse one across requests instead of recomputing it for each. A fork's ``main``'s: its
        head, the seq each of its layers reads (its bases), the root's seq its store is read at
        (``root_at``: what the root's key serves; else the root's head) and its status."""
        async with self._session() as s:
            branch = await self._get_branch(s, graph_id, branch_id)
            graph = await s.get(GraphORM, graph_id)
            if branch.kind == "main" and graph is not None and graph.fork_parent_graph_id:
                layers = await self._layers(s, graph_id, branch_id, graph.main_head_commit_seq)
                root = await s.get(GraphORM, layers[-1][0])
                return (branch.head_commit_id, tuple(at for _g, _b, at in layers),
                        root.main_head_commit_seq if root_at is None else root_at,
                        getattr(branch, "status", None))
            return (branch.head_commit_id, branch.base_commit_seq,
                    getattr(graph, "main_head_commit_seq", None), getattr(branch, "status", None))

    async def overlay_payloads(self, *, graph_id: str, branch_id: str, entity_ids: Sequence[str],
                               kind: str = "node", as_of_seq: Optional[int] = None) -> List[dict]:
        """The draft's current value of each of ``entity_ids``, reader-shaped — the nodes
        (:meth:`branch_overlay_delta`'s ``nodesModified`` and created skeletons) or, with
        ``kind='edge'``, the edges a read loads for the page it serves. ``as_of_seq``: ``main``'s
        value at that revision (:meth:`revision_overlay_delta`'s patch set)."""
        async with self._session() as s:
            values = await self._current_values(s, graph_id, branch_id, list(entity_ids),
                                                as_of_seq=as_of_seq)
            urns = (await self._current_urns(s, graph_id, branch_id, _payload_ends(values),
                                             as_of_seq=as_of_seq)
                    if kind == "edge" else {})
        if kind == "edge":
            return [_graphedge_dict(eid, v, urns) for eid, v in values.items() if v]
        return [_graphnode_dict(eid, v.get("urn") or f"gv:{eid}", v) for eid, v in values.items() if v]

    async def draft_search_window(self, *, graph_id: str, branch_id: str,
                                  commit_id: Optional[str], since_seq: Optional[int] = None,
                                  limit: int = 0,
                                  containment_types: Optional[Sequence[str]] = None,
                                  edge_ids: bool = False) -> Dict[str, object]:
        """What a draft's search answers fold in one step (``providers.draft_search``): the seq of
        the draft's commit ``commit_id`` — its head, as :meth:`overlay_version` read it — and,
        given ``since_seq``, the nodes the draft's commits after that seq wrote, by entity id
        (``None`` past ``limit``), and whether those commits wrote an edge that may move a node
        (``edges``): one of ``containment_types`` (any case), one whose row names no type (a
        delete), or one that was of such a type, or of none, before them (retyped out of the
        hierarchy) — any edge, without them. An edge of another type moves nothing a fold reads;
        past ``limit`` edges, what they were before isn't read, and they may.

        With ``containment_types``, ``renamed``: a node they wrote holds a urn there that it held
        in no row before them (one they created aside) — where it sits, and the ends its edges
        are named by, move with it. ``edge_ids``: the edges they wrote too, by entity id
        (``edgeIds``; ``None`` past ``limit``) — what a fold of relationship counts reads.
        "Before them" is as the draft read it at ``since_seq``: its own rows, else main at its
        branch point. Index-backed, as :meth:`_changed_in_window` is: a commit writes rows only
        for what it changed."""
        out: Dict[str, object] = {"seq": None, "nodes": None, "edges": False, "renamed": False}
        if edge_ids:
            out["edgeIds"] = None
        async with self._session() as s:
            if commit_id:
                out["seq"] = await s.scalar(select(CommitORM.commit_seq).where(
                    CommitORM.graph_id == graph_id, CommitORM.branch_id == branch_id,
                    CommitORM.id == commit_id))
            seq = out["seq"]
            if seq is None or since_seq is None:
                return out

            def window(model):
                return (model.graph_id == graph_id, model.branch_id == branch_id,
                        model.commit_seq > since_seq, model.commit_seq <= seq)

            nodes = (await s.execute(select(NodeVersionORM.entity_id).where(
                *window(NodeVersionORM)).distinct().limit(limit + 1))).scalars().all()
            out["nodes"] = sorted(nodes) if len(nodes) <= limit else None
            written: Sequence[str] = ()
            if edge_ids or containment_types is not None:
                written = (await s.execute(select(EdgeVersionORM.entity_id).where(
                    *window(EdgeVersionORM)).distinct().limit(limit + 1))).scalars().all()
                if edge_ids:
                    out["edgeIds"] = sorted(written) if len(written) <= limit else None
            moves = () if containment_types is None else (or_(
                EdgeVersionORM.edge_type.is_(None),
                func.upper(EdgeVersionORM.edge_type).in_([t.upper() for t in containment_types])),)
            out["edges"] = await s.scalar(select(EdgeVersionORM.entity_id).where(
                *window(EdgeVersionORM), *moves).limit(1)) is not None
            if containment_types is None or out["edges"]:
                return out
            branch = await self._get_branch(s, graph_id, branch_id)
            main_id = await self._main_branch_id(s, graph_id)
            base_seq = branch.base_commit_seq or 0

            async def before(ids: Sequence[str]) -> Dict[str, Optional[dict]]:
                held = await self._skeletons_at(s, graph_id, branch_id, ids, since_seq)
                rest = [i for i in ids if i not in held]
                if rest:
                    held.update(await self._skeletons_at(s, graph_id, main_id, rest, base_seq))
                return held

            if len(written) > limit:
                out["edges"] = True
                return out
            kinds = {t.upper() for t in containment_types}
            out["edges"] = any(v is not None and (not v.get("edgeType")
                                                  or str(v["edgeType"]).upper() in kinds)
                               for v in (await before(written)).values())
            if out["edges"] or not out["nodes"]:
                return out
            was = {eid: v.get("urn") or f"gv:{eid}"
                   for eid, v in (await before(out["nodes"])).items() if v is not None}
            held = (await s.execute(select(NodeVersionORM.entity_id, NodeVersionORM.urn).where(
                *window(NodeVersionORM), NodeVersionORM.op != "delete").distinct())).all()
            out["renamed"] = any(eid in was and (urn or f"gv:{eid}") != was[eid]
                                 for eid, urn in held)
        return out

    async def draft_edges_as_of(self, *, graph_id: str, branch_id: str,
                                entity_ids: Sequence[str], seq: int) -> Dict[str, Optional[dict]]:
        """Each of ``entity_ids`` (edges) the draft held apart from main as of its commit ``seq``,
        as :meth:`draft_nodes_as_of` gives nodes: what the draft had written of it by then, or —
        main changed it after the draft's branch point and the draft had not — main's value at the
        branch point, which the draft reads instead (None when main didn't hold it then).
        ``{edge id: reader-shaped edge, or None when not a live edge}``, its ends named as the
        draft names them (main's at the branch point, for main's); an id the draft read as main
        does is absent. What a fold of relationship counts subtracts (``providers.draft_search``)."""
        ids = list(dict.fromkeys(entity_ids))
        if not ids:
            return {}
        async with self._session() as s:
            branch = await self._get_branch(s, graph_id, branch_id)
            main_id = await self._main_branch_id(s, graph_id)
            graph = await s.get(GraphORM, graph_id)
            base_seq = branch.base_commit_seq or 0
            head_seq = graph.main_head_commit_seq if graph is not None else base_seq
            own = await self._values_at(s, graph_id, branch_id, ids, seq)
            mains: Dict[str, Optional[dict]] = {}
            rest = [i for i in ids if i not in own]
            if rest and head_seq > base_seq:
                advanced: set = set()
                for chunk in _chunks(rest, _IN_LIST_MAX):
                    advanced.update((await s.execute(select(EdgeVersionORM.entity_id).where(
                        EdgeVersionORM.graph_id == graph_id, EdgeVersionORM.branch_id == main_id,
                        EdgeVersionORM.entity_id.in_(chunk), EdgeVersionORM.commit_seq > base_seq,
                        EdgeVersionORM.commit_seq <= head_seq).distinct())).scalars().all())
                if advanced:
                    at_base = await self._values_at(s, graph_id, main_id, sorted(advanced), base_seq)
                    mains = {i: at_base.get(i) for i in advanced}
            urns = await self._current_urns(s, graph_id, branch_id, _payload_ends(own))
            base_urns = (await self._current_urns(s, graph_id, main_id, _payload_ends(mains),
                                                  as_of_seq=base_seq) if mains else {})
        out: Dict[str, Optional[dict]] = {}
        for held, named in ((own, urns), (mains, base_urns)):
            for eid, v in held.items():
                out[eid] = (_graphedge_dict(eid, v, named)
                            if isinstance(v, dict) and _is_edge_payload(v) else None)
        return out

    async def draft_nodes_as_of(self, *, graph_id: str, branch_id: str,
                                entity_ids: Sequence[str], seq: int) -> Dict[str, dict]:
        """Each of ``entity_ids`` the draft held apart from main as of its commit ``seq``: what the
        draft had written of it by then, or — main changed it after the draft's branch point and
        the draft had not — main's value at the branch point, which the draft reads instead.
        ``{entity id: {"urn", "node": reader-shaped node, or None when not a live node}}``; an id
        the draft read as main does is absent. What a draft's search answers subtract when they
        fold the commits after ``seq`` in (``providers.draft_search``)."""
        ids = list(dict.fromkeys(entity_ids))
        if not ids:
            return {}
        async with self._session() as s:
            branch = await self._get_branch(s, graph_id, branch_id)
            main_id = await self._main_branch_id(s, graph_id)
            graph = await s.get(GraphORM, graph_id)
            base_seq = branch.base_commit_seq or 0
            head_seq = graph.main_head_commit_seq if graph is not None else base_seq
            values = await self._values_at(s, graph_id, branch_id, ids, seq)
            rest = [i for i in ids if i not in values]
            if rest and head_seq > base_seq:
                advanced: set = set()
                for chunk in _chunks(rest, _IN_LIST_MAX):
                    advanced.update((await s.execute(select(NodeVersionORM.entity_id).where(
                        NodeVersionORM.graph_id == graph_id, NodeVersionORM.branch_id == main_id,
                        NodeVersionORM.entity_id.in_(chunk), NodeVersionORM.commit_seq > base_seq,
                        NodeVersionORM.commit_seq <= head_seq).distinct())).scalars().all())
                if advanced:
                    at_base = await self._values_at(s, graph_id, main_id, sorted(advanced), base_seq)
                    values.update({i: at_base.get(i) for i in advanced})
            urns = await self._current_urns(s, graph_id, branch_id, list(values))
        out: Dict[str, dict] = {}
        for eid, v in values.items():
            urn = (v or {}).get("urn") or urns.get(eid) or f"gv:{eid}"
            live = isinstance(v, dict) and bool(v) and not v.get("edgeType")
            out[eid] = {"urn": urn, "node": _graphnode_dict(eid, urn, v) if live else None}
        return out

    async def diff_branch_summary(
        self, *, graph_id: str, branch_id: str, containment_edge_types, limit: int = 200,
        viewer: Optional[Viewer] = None,
    ) -> Dict[str, object]:
        """Hierarchical counterpart of :meth:`diff_branch_vs_base` — the draft's changes as a
        containment tree for the canvas Changes panel, grouped from its kept change tree
        (:meth:`_grouped_summary`): edits nest under their real container (a column under its
        table), and only the rows served read their values.

        A draft past ``DIFF_TREE_MAX_CHANGES`` is counted, not laid out: the same counts and a
        per-type rollup of the changed entities, from the narrow change index, with no groups and
        ``tooLarge`` saying so."""
        async with self._session() as s:
            changed = await self._too_large_count(s, graph_id, branch_id, viewer)
        origin = ChangeOrigin(branch_id=branch_id)
        if changed is not None:
            # Counted from the draft's change index — built once per version of the draft and
            # kept, on a bounded session — not by re-reading every head per request: a 100k
            # draft's Changes tab opens on its counts at once and lists them a page at a time.
            index = await self._change_index(graph_id, origin, containment_edge_types, viewer=viewer,
                                             answer_within=config.CHANGE_LIST_ANSWER_SECS)
            return _counted_tree_summary(index, changed)
        return await self._grouped_summary(graph_id, origin, containment_edge_types, limit, viewer)

    async def diff_branch_children(
        self, *, graph_id: str, branch_id: str, container_key: str, containment_edge_types,
        limit: int = 200, offset: int = 0, viewer: Optional[Viewer] = None,
    ) -> Dict[str, object]:
        """One container's direct children in a draft's hierarchical diff (lazy-load step).
        :class:`DiffTooLarge` for a draft the tree doesn't lay out."""
        async with self._session() as s:
            changed = await self._too_large_count(s, graph_id, branch_id, viewer)
            if changed is not None:
                raise DiffTooLarge(changed, config.DIFF_TREE_MAX_CHANGES)
        return await self._grouped_children(graph_id, ChangeOrigin(branch_id=branch_id),
                                            containment_edge_types, container_key, limit, offset, viewer)

    async def branch_change_count(self, *, graph_id: str, branch_id: str) -> int:
        """How many entities a draft has changed (its own heads) — one indexed count, to decide
        whether it publishes inside a request or as a job."""
        async with self._session() as s:
            return await self._change_count(s, graph_id, branch_id)

    async def merged_commit_id(self, *, graph_id: str, branch_id: str) -> Optional[str]:
        """The ``main`` commit a MERGED draft landed as, or ``None`` while the draft is not merged.

        How a publish job knows its publish already happened: its worker may have died (or been
        superseded) after the squash committed and before the job finished, and publishing again
        only fails on a merged draft. The squash commit names the draft (``source_branch_id``); a
        draft whose squash changed nothing is merged with no commit of its own, and then the answer
        is what the publish returned: ``""``, no commit."""
        async with self._session() as s:
            draft = await s.get(BranchORM, branch_id)
            if draft is None or draft.graph_id != graph_id or draft.status != "merged":
                return None
            squash = await s.scalar(select(CommitORM.id).where(
                CommitORM.graph_id == graph_id, CommitORM.kind == "squash_publish",
                CommitORM.source_branch_id == branch_id,
            ).order_by(CommitORM.commit_seq.desc()).limit(1))
            return squash or ""

    @staticmethod
    async def _change_count(s, graph_id: str, branch_id: str, most: Optional[int] = None) -> int:
        """How many entities a draft changes: counted no further than past ``most``, when given."""
        if most is None:
            return await s.scalar(select(func.count()).select_from(EntityHeadORM).where(
                EntityHeadORM.graph_id == graph_id, EntityHeadORM.branch_id == branch_id)) or 0
        ids = select(EntityHeadORM.entity_id).where(
            EntityHeadORM.graph_id == graph_id, EntityHeadORM.branch_id == branch_id).limit(most + 1)
        return int(await s.scalar(select(func.count()).select_from(ids.subquery())) or 0)

    async def _too_large_count(self, s, graph_id, branch_id, viewer) -> Optional[int]:
        """How many entities a draft past ``DIFF_TREE_MAX_CHANGES`` changes — or ``None`` for one
        the tree can lay out. One indexed count; its summary comes from the change index."""
        branch = await self._get_branch(s, graph_id, branch_id)
        await self._assert_branch_readable(s, branch, viewer)
        self._require_changes(branch)
        changed = await self._change_count(s, graph_id, branch_id)
        return changed if changed > config.DIFF_TREE_MAX_CHANGES else None

    # ------------------------------------------------------------------ #
    # Change lists at any size (change_index.py)                          #
    # ------------------------------------------------------------------ #
    async def change_summary(
        self, *, graph_id: str, origin: ChangeOrigin, containment_edge_types,
        viewer: Optional[Viewer] = None,
    ) -> Dict[str, object]:
        """What an origin changes — a draft against ``main`` at its branch point, or ``main``
        between two revisions — counted by kind, status and type, from the same index its list
        pages through, so the two always agree. Payload-free at any size; past
        ``CHANGE_LIST_MAX`` the origin is counted, not listed (``tooLarge``)."""
        index = await self._change_index(graph_id, origin, containment_edge_types, viewer,
                                         answer_within=config.CHANGE_LIST_ANSWER_SECS)
        return index.summary(origin)

    async def change_entries(
        self, *, graph_id: str, origin: ChangeOrigin, containment_edge_types,
        viewer: Optional[Viewer] = None, kind: Optional[str] = None,
        statuses: Sequence[str] = (), type_: Optional[str] = None, q: Optional[str] = None,
        offset: int = 0, limit: int = 100, summary: bool = False, paths: bool = False,
        cursor: Optional[str] = None, under: Optional[str] = None,
    ) -> Dict[str, object]:
        """A page of an origin's changes in the index's fixed order (entities, then
        relationships, then structure; by type, then name), narrowed by kind, status, type and
        text. No payload: what a row shows comes from version-row columns, and an edge's ends are
        named for the page it is on. ``summary``: each row also says what it changed
        (:meth:`_with_field_summaries`).

        ``under``: only the changes beneath that container (an entity id, an urn or ``gv:<id>``),
        at any depth, in the Changes tree's order (:meth:`ChangeTree.under`) — for a draft whose
        changes are listed (:class:`ChangeListTooLarge` past ``CHANGE_LIST_MAX``).

        A draft past ``CHANGE_LIST_MAX`` is counted, not held: its pages are read from its heads
        in the order they are kept (``order: "saved"``, by entity id), from ``cursor`` on
        (:meth:`_flat_entries`), each with the ``cursor`` of the next; ``total`` is the counted
        number the filter keeps, None when it narrows by text. Such a list has no positions: a
        request for a later page by ``offset`` alone gets no rows, never the first page again."""
        index = await self._change_index(graph_id, origin, containment_edge_types, viewer,
                                         answer_within=config.CHANGE_LIST_ANSWER_SECS)
        if under is not None:
            if index.too_large is not None:
                raise ChangeListTooLarge(index.too_large)
            tree = await self._answered(self._change_tree(graph_id, origin, containment_edge_types, viewer))
            eid = under
            if origin.branch_id is not None:
                eid = (await self._entity_ids_named(graph_id, origin.branch_id, [under]))[under]
            positions = await asyncio.to_thread(tree.under, eid, kind=kind, statuses=statuses,
                                                type_=type_, q=q)
        elif index.too_large is not None and origin.branch_id is not None:
            page, after = [], None
            if offset == 0 or cursor:
                page, after = await self._flat_entries(
                    graph_id, origin.branch_id, containment_edge_types, kind=kind, statuses=statuses,
                    type_=type_, q=q, after=cursor or "", limit=limit, scan=_FLAT_SCAN)
            names = await self._end_names(graph_id, origin, index, page)
            entries = [entry_dict(e, names) for e in page]
            if summary:
                await self._with_field_summaries(graph_id, origin, entries, viewer)
            return {"entries": entries, "total": _filtered_total(index, kind, statuses, type_, q),
                    "offset": 0, "limit": limit, "cursor": after, "hasMore": after is not None,
                    "order": "saved", "tooLarge": index.too_large}
        else:
            positions = await asyncio.to_thread(index.view, kind=kind, statuses=statuses,
                                                type_=type_, q=q)
        page = index.page(positions, offset, limit)
        names = await self._end_names(graph_id, origin, index, page)
        entries = [entry_dict(e, names) for e in page]
        if summary:
            await self._with_field_summaries(graph_id, origin, entries, viewer)
        if paths and entries:
            await self._with_paths(graph_id, origin, containment_edge_types, entries, viewer)
        return {"entries": entries, "total": len(positions),
                "offset": offset, "limit": limit,
                "hasMore": offset + len(page) < len(positions), "tooLarge": index.too_large}

    async def _flat_entries(self, graph_id: str, branch_id: str, containment_edge_types, *,
                            kind: Optional[str], statuses: Sequence[str], type_: Optional[str],
                            q: Optional[str], after: str, limit: int,
                            scan: Optional[int]) -> Tuple[List[ChangeEntry], Optional[str]]:
        """Up to ``limit`` of a draft's changes the filter keeps, from its heads past entity id
        ``after``, in entity-id order: each page of heads classified as the count pass classifies
        it (against ``main`` at the branch point, from content hashes), with no list held. Reads
        heads until it has ``limit``, or has read ``scan`` of them (None: no bound), and returns
        where to go on from (None at the end) — so a filter few changes match answers each request
        in bounded time, however far it has to look."""
        cset = tuple(sorted({(t or "").upper() for t in (containment_edge_types or [])}))
        heads_kind = None if kind is None else ("node" if kind == "node" else "edge")
        out: List[ChangeEntry] = []
        read = 0
        async with self._bounded_session() as s:
            branch = await self._get_branch(s, graph_id, branch_id)
            main_id = await self._main_branch_id(s, graph_id)
            base = branch.base_commit_seq or 0
            conn = await s.connection()
            async for rows in self._head_row_pages(conn, graph_id, branch_id, after=after, kind=heads_kind):
                heads = await self._heads_from_rows(conn, graph_id, rows)
                before = await self._hashes_at(s, graph_id, main_id, list(heads), base)
                builder = ChangeIndexBuilder(cset)
                await asyncio.to_thread(_add_draft_page, builder, heads, before)
                page = await asyncio.to_thread(builder.finish)
                # In the heads' own order — the database's, which the cursor goes on from.
                rank = {row[0]: i for i, row in enumerate(rows)}
                kept = sorted((page.entries[i] for i in page.view(
                    kind=kind, statuses=statuses, type_=type_, q=q)), key=lambda e: rank[e.entity_id])
                if len(out) + len(kept) >= limit:
                    out.extend(kept[:limit - len(out)])
                    return out, out[-1].entity_id
                out.extend(kept)
                read += len(rows)
                if len(rows) < _HEAD_PAGE:
                    return out, None
                if scan is not None and read >= scan:
                    return out, rows[-1][0]
        return out, None

    async def _with_field_summaries(self, graph_id: str, origin: ChangeOrigin, entries: List[dict],
                                    viewer: Optional[Viewer]) -> None:
        """Give each row of a page what it changed, counted, with its first few fields and their
        values (``change_csv.field_summary``) — read in one batch for the page, both sides. A read
        that fails leaves the rows as they were (no ``fields``): a summary never fails a page."""
        from backend.app.services.versioning import change_csv
        if not entries:
            return
        try:
            before, after = await self._values_either_side(
                graph_id, origin, [e["entityId"] for e in entries], viewer)
        except (DraftNotReadable, AccessDenied):
            raise
        except Exception:  # noqa: BLE001 — the page stands without its summaries
            logger.warning("change summaries for %s unavailable", graph_id, exc_info=True)
            return

        def build():
            for e in entries:
                e["fields"] = change_csv.field_summary(
                    before.get(e["entityId"]), after.get(e["entityId"]), "edge" if e.get("kind") == "edge" else "node")
        await asyncio.to_thread(build)

    # ------------------------------------------------------------------ #
    # Changes top-down: their containment tree, a level at a time          #
    # ------------------------------------------------------------------ #
    async def _with_paths(self, graph_id: str, origin: ChangeOrigin, containment_edge_types,
                          entries: List[dict], viewer: Optional[Viewer]) -> None:
        """Each row's ``path``: its containers' names, top down (from the change tree, built once
        per version of the list) — and a relationship's, where each of its ends sits
        (``sourcePath``, ``targetPath``). A failed build leaves the rows without them (logged)."""
        try:
            tree = await self._change_tree(graph_id, origin, containment_edge_types, viewer)
        except (DraftNotReadable, AccessDenied):
            raise
        except Exception:  # noqa: BLE001 — the page stands without its paths
            logger.warning("change paths for %s unavailable", graph_id, exc_info=True)
            return
        named = lambda ids: [tree.name_of(p) or p for p in ids]  # noqa: E731
        for e in entries:
            e["path"] = named(tree.path(e["entityId"]))
            src, tgt = e.get("sourceEntityId"), e.get("targetEntityId")
            if src and tgt:
                e["sourcePath"] = named(tree.ancestors_of(src))
                e["targetPath"] = named(tree.ancestors_of(tgt))

    async def _change_tree(self, graph_id: str, origin: ChangeOrigin, containment_edge_types,
                           viewer: Optional[Viewer]) -> ChangeTree:
        """An origin's :class:`ChangeTree`, built once per version of its change index (cached on
        it, built by one request while others wait for it). An origin too large to list is too
        large to lay out (:class:`ChangeListTooLarge`)."""
        index = await self._change_index(graph_id, origin, containment_edge_types, viewer)
        if index.too_large is not None:
            raise ChangeListTooLarge(index.too_large)
        tree = getattr(index, "_tree", None)
        if tree is not None:
            return tree
        lock = index.__dict__.setdefault("_tree_lock", asyncio.Lock())
        async with lock:
            tree = getattr(index, "_tree", None)
            if tree is None:
                def build():
                    return self._build_change_tree(graph_id, origin, containment_edge_types, index)
                kept = getattr(index, "kept_as", None)
                if kept is None:
                    tree = await build()
                else:
                    skey, kept_as = kept
                    tree = await change_sets.shared(
                        change_sets.STORE, graph_id, f"{skey}.tree", kept_as, build=build,
                        dump=change_sets.dump_tree, load=lambda body: change_sets.load_tree(index, body),
                        size_of=lambda t: len(t.parent_of),
                        keep_prefix=skey if kept_as != "window" else None)
                index._tree = tree
        return tree

    async def _build_change_tree(self, graph_id: str, origin: ChangeOrigin, containment_edge_types,
                                 index: ChangeIndex) -> ChangeTree:
        """Each changed entity's container, then theirs, level by level up to the top: a parent
        pointer from the containment links the origin changed, else from the live link at its
        state (from version-row columns, never a payload — one batched read a level), else, for
        what the origin removed, where it was. O(changed × depth)."""
        cset = {(t or "").upper() for t in (containment_edge_types or [])}
        async with self._bounded_session(build=f"the change tree of {graph_id} {origin.as_dict()}") as s:
            main_id = await self._main_branch_id(s, graph_id)
            if origin.branch_id is not None:
                branch = await self._get_branch(s, graph_id, origin.branch_id)
                after_branch, after_seq, before_seq = branch.id, None, branch.base_commit_seq or 0
            else:
                after_branch, after_seq, before_seq = main_id, origin.to_seq, origin.from_seq
            parent_of: Dict[str, Optional[str]] = {}
            removed_from: Dict[str, str] = {}
            for e in index.entries:
                if e.structural and e.src and e.tgt:
                    if e.status == "removed":
                        removed_from.setdefault(e.tgt, e.src)
                    else:
                        parent_of[e.tgt] = e.src
            todo = {e.entity_id for e in index.entries if e.kind == "node"}
            todo |= {e.src for e in index.entries if e.kind == "edge" and e.src}
            todo |= {p for p in parent_of.values() if p}
            # What the tree is laid out from; a relationship's target is climbed too, but only to
            # say where it sits (``path_parent_of``) — never a row of the tree.
            seeds = set(todo) | set(parent_of)
            todo |= {e.tgt for e in index.entries if e.kind == "edge" and e.tgt}
            for _depth in range(32):
                frontier = sorted(x for x in todo if x not in parent_of)
                if not frontier or not cset:
                    break
                found = await self._parents_at(s, graph_id, after_branch, frontier, cset, after_seq)
                missing = [c for c in frontier if c not in found]
                for c in missing:
                    if c in removed_from:
                        found[c] = removed_from[c]
                still = [c for c in missing if c not in found]
                if still:
                    found.update(await self._parents_at(s, graph_id, main_id, still, cset, before_seq))
                for c in frontier:
                    parent_of[c] = found.get(c)
                todo = {p for p in found.values() if p and p not in parent_of}
            for x in todo:
                parent_of.setdefault(x, None)
            laid_out: Set[str] = set()
            stack = [x for x in seeds if x]
            while stack:
                x = stack.pop()
                if x in laid_out:
                    continue
                laid_out.add(x)
                up = parent_of.get(x)
                if up:
                    stack.append(up)
            path_parent_of = {x: p for x, p in parent_of.items() if x not in laid_out}
            for x in path_parent_of:
                del parent_of[x]
            changed = {e.entity_id for e in index.entries}
            ancestors = sorted({x for x in parent_of if x not in changed} | {p for p in parent_of.values() if p and p not in changed})
            path_only = sorted({p for p in path_parent_of.values() if p and p not in changed and p not in parent_of})
            names: Dict[str, Tuple[Optional[str], Optional[str]]] = {}
            if ancestors or path_only:
                # Untouched by the origin: as main has them — at the draft's base, or the window's end.
                seq = after_seq if after_seq is not None else before_seq
                for eid, st in (await self._hashes_at(s, graph_id, main_id, ancestors + path_only, seq)).items():
                    names[eid] = (st.name or st.urn, st.type)
                for eid in ancestors:
                    parent_of.setdefault(eid, None)
                for eid in path_only:
                    path_parent_of.setdefault(eid, None)
        return await asyncio.to_thread(ChangeTree, index, parent_of, names, path_parent_of)

    async def _parents_at(self, s, graph_id: str, branch_id: str, child_ids, cset, seq: Optional[int]) -> Dict[str, str]:
        """Each child's container at a state, from its live containment link's version-row
        columns: ``{child: parent}``. A child with none is left out."""
        edges = await self._incident_edge_ids(s, graph_id, branch_id, child_ids, sides=("target",),
                                              edge_types=cset, as_of_seq=seq)
        if not edges:
            return {}
        skel = await self._current_skeletons(s, graph_id, branch_id, edges, as_of_seq=seq)
        wanted = set(child_ids)
        out: Dict[str, str] = {}
        for _eid, p in sorted(skel.items()):
            if not p or (p.get("edgeType") or "").upper() not in cset:
                continue
            tgt, src = p.get("targetEntityId"), p.get("sourceEntityId")
            if tgt in wanted and src and tgt not in out:
                out[tgt] = src
        return out

    async def change_tree_level(
        self, *, graph_id: str, origin: ChangeOrigin, containment_edge_types, parent: Optional[str] = None,
        viewer: Optional[Viewer] = None, offset: int = 0, limit: int = 100, summary: bool = False,
        decisions_for: Optional[str] = None,
    ) -> Dict[str, object]:
        """One level of an origin's changes top-down: what sits directly in ``parent`` (the top
        when none), most-changed first, a page at a time. Each item is a change (as a change list
        row, with its summary when asked) or a container no change touched, with how many changes
        are under it (``inside``) and whether it holds more (``hasChildren``). ``path``: the
        containers down to ``parent``, named."""
        tree = await self._change_tree(graph_id, origin, containment_edge_types, viewer)
        key = parent or ROOT
        kids = tree.children.get(key, [])
        page_ids = kids[offset:offset + limit]
        page_entries = [tree.entry(eid) for eid in page_ids]
        names = await self._end_names(graph_id, origin, tree.index, [e for e in page_entries if e is not None])
        items: List[dict] = []
        changed_rows: List[dict] = []
        for eid, e in zip(page_ids, page_entries):
            inside = tree.rollup.get(eid, [0, 0, 0])
            item: Dict[str, Any] = {
                "id": eid, "inside": {"added": inside[0], "modified": inside[1], "removed": inside[2]},
                "hasChildren": bool(tree.children.get(eid)),
            }
            if e is not None:
                row = entry_dict(e, names)
                item["change"] = row
                changed_rows.append(row)
            else:
                item["name"] = tree.name_of(eid) or eid
                item["type"] = tree.type_of(eid)
            items.append(item)
        if summary and changed_rows:
            await self._with_field_summaries(graph_id, origin, changed_rows, viewer)
        if decisions_for and changed_rows:
            async with self._session() as s:
                pr = await s.get(MergeRequestORM, decisions_for)
                states = await self._decision_states(s, pr, origin.branch_id, [r["entityId"] for r in changed_rows]) if pr else {}
            for r in changed_rows:
                st = states.get(r["entityId"])
                r["decision"] = None if st is None else {
                    "verdict": st[0].verdict, "reason": st[0].reason, "actor": st[0].actor,
                    "decidedAt": st[0].decided_at, "impliedBy": st[0].implied_by, "stale": not st[1]}
        path = [{"id": p, "name": tree.name_of(p) or p} for p in (tree.path(parent) + [parent] if parent else [])]
        return {"items": items, "total": len(kids), "offset": offset, "limit": limit,
                "hasMore": offset + len(page_ids) < len(kids), "path": path}

    async def change_tree_path(self, *, graph_id: str, origin: ChangeOrigin, containment_edge_types,
                               entity_id: str, viewer: Optional[Viewer] = None) -> Dict[str, object]:
        """Where a change sits, from the top down — what a search result reveals in the tree: each
        container, and the change itself, with where it sits among its container's children
        (``at``), so a reveal opens the page it is on."""
        tree = await self._change_tree(graph_id, origin, containment_edge_types, viewer)
        return {"entityId": entity_id, "at": tree.rank.get(entity_id),
                "path": [{"id": p, "name": tree.name_of(p) or p, "at": tree.rank.get(p)} for p in tree.path(entity_id)]}

    # ------------------------------------------------------------------ #
    # A draft's saved changes discarded: each back to where it started    #
    # ------------------------------------------------------------------ #
    async def restore_draft_changes(
        self, *, graph_id: str, branch_id: str, actor: str, containment_edge_types,
        entity_ids: Optional[Sequence[str]] = None, filter: Optional[Mapping[str, object]] = None,
        expected_head_commit_id: Optional[str] = None, dry_run: bool = False,
        message: Optional[str] = None, viewer: Optional[Viewer] = None,
    ) -> Dict[str, object]:
        """Discard saved changes from a draft — ``entity_ids``, or every change ``filter`` lists
        (``kind``, ``statuses``, ``type``, ``q``) — as ONE ``restore`` commit that puts each back
        to its value where the draft began (main at the draft's base): a new entity goes, a removed
        one comes back, an edit is undone; the draft's change list no longer lists them. What holds
        a change together goes with it (:func:`restore_closure`). History is never rewritten: the
        restore is a commit like any other, and changing the entity again undoes it.

        ``expected_head_commit_id``: the head the person chose from (:class:`DraftMoved` when it
        moved on). ``dry_run``: what it would restore, writing nothing. Staged edits the draft has
        not committed yet are committed first (attributed to its owner), as a merge does."""
        async with self._session() as s:
            branch = await self._get_branch(s, graph_id, branch_id)
            if branch.kind == "main":
                raise ValueError("main's changes are undone with Revert or Restore to a revision")
            self._require_open(branch)
            owner = branch.owner or actor
        if not dry_run:
            await self._flush_pending_changes(graph_id=graph_id, branch_id=branch_id, actor=owner,
                                              containment_edge_types=containment_edge_types)
        async with self._session() as s:
            head = await s.scalar(select(BranchORM.head_commit_id).where(BranchORM.id == branch_id))
        if expected_head_commit_id is not None and expected_head_commit_id != head:
            raise DraftMoved(branch_id, head)
        index = await self._change_index(graph_id, ChangeOrigin(branch_id=branch_id), containment_edge_types, viewer)
        if index.too_large is not None:
            raise ChangeListTooLarge(index.too_large)
        by_id, requires = await self._review_rules(index)
        if entity_ids is not None:
            chosen = [eid for eid in dict.fromkeys(entity_ids) if eid in by_id]
        else:
            f = dict(filter or {})
            positions = await asyncio.to_thread(index.view, kind=f.get("kind"), statuses=f.get("statuses") or (),
                                                type_=f.get("type"), q=f.get("q"))
            chosen = [index.entries[i].entity_id for i in positions]
        closure = await asyncio.to_thread(restore_closure, by_id, requires, chosen) if chosen else {}
        implied = [{"entityId": eid, "impliedBy": by} for eid, by in closure.items() if by is not None]
        answer: Dict[str, object] = {
            "restored": len(closure), "chosen": len(chosen), "implied": implied[:200],
            "impliedCount": len(implied), "dryRun": dry_run, "commitId": None, "headCommitId": head}
        if dry_run or not closure:
            return answer
        kinds = {eid: by_id[eid].kind for eid in closure}
        commit_id = await self._retry_seq(
            f"restore on {graph_id}/{branch_id}",
            lambda: self._restore_draft_once(graph_id=graph_id, branch_id=branch_id, ids=list(closure),
                                             kinds=kinds, head=head, actor=actor,
                                             message=message or f"Discarded {len(closure):,} change(s)"))
        answer["commitId"] = commit_id
        answer["headCommitId"] = commit_id or head
        return answer

    async def discard_rejected(self, *, pr_id: str, actor: str, containment_edge_types) -> Dict[str, object]:
        """After *Merge accepted*: discard what the review rejected (and still holds) from its draft
        (:meth:`restore_draft_changes`), so what stays on it is what nobody decided yet."""
        async with self._session() as s:
            pr = await s.get(MergeRequestORM, pr_id)
            if pr is None or not self._is_draft_mr(pr):
                raise ValueError(f"unknown draft review {pr_id}")
            states = await self._decision_states(s, pr, pr.source_branch_id)
            title = pr.title
        rejected = sorted(eid for eid, (row, fresh) in states.items() if fresh and row.verdict == "rejected")
        if not rejected:
            return {"restored": 0, "chosen": 0, "implied": [], "impliedCount": 0, "dryRun": False, "commitId": None}
        return await self.restore_draft_changes(
            graph_id=pr.graph_id, branch_id=pr.source_branch_id, actor=actor,
            containment_edge_types=containment_edge_types, entity_ids=rejected,
            message=f"Discarded the {len(rejected):,} change(s) the review" + (f" “{title}”" if title else "") + " rejected")

    async def _restore_draft_once(self, *, graph_id: str, branch_id: str, ids: List[str],
                                  kinds: Mapping[str, str], head: Optional[str], actor: str,
                                  message: str) -> Optional[str]:
        """One attempt at :meth:`restore_draft_changes`' write, under the draft's lock."""
        async with self._session() as s:
            await self._assert_not_bootstrapping(s, graph_id)
            graph = await s.get(GraphORM, graph_id)
            if graph is None:
                raise ValueError(f"unknown graph {graph_id}")
            await self._lock_lifecycle(s, graph_id, shared=True)
            await self._assert_writable(s, graph_id)
            branch = await self._lock_branch(s, graph_id, branch_id)
            self._require_open(branch)
            await self._require_no_import(s, branch_id)
            if branch.head_commit_id != head:
                raise DraftMoved(branch_id, branch.head_commit_id)
            main_id = await self._main_branch_id(s, graph_id)
            base = await self._values_at(s, graph_id, main_id, ids, branch.base_commit_seq or 0)
            cur = await self._current_values(s, graph_id, branch_id, ids)
            merged: Dict[str, Optional[dict]] = {eid: base.get(eid) for eid in ids}   # None ⇒ tombstone
            theirs: Dict[str, Optional[dict]] = {eid: cur.get(eid) for eid in ids}
            # The draft's own neighborhood, for the cascade and integrity guards: the live edges of
            # what goes, and the ends of every edge that stays (present in both: no delta).
            gone = [eid for eid, v in merged.items() if v is None and kinds.get(eid) != "edge"]
            for eid, p in (await self._incident_live_edges(s, graph_id, branch_id, gone) if gone else {}).items():
                merged.setdefault(eid, p)
                theirs.setdefault(eid, p)
            ends = {x for p in merged.values() if p for x in _edge_src_tgt(p) if x} - set(merged)
            for eid, v in (await self._current_skeletons(s, graph_id, branch_id, ends)).items():
                if v is not None:
                    merged.setdefault(eid, v)
                    theirs.setdefault(eid, v)
            self._cascade_incident_edges(merged)
            self._assert_referential_integrity(merged)
            deltas = net_delta(theirs, merged)
            if not deltas:
                return None
            kind_by_entity = {d.entity_id: kinds.get(d.entity_id) or (
                "edge" if _is_edge_payload(theirs.get(d.entity_id) or merged.get(d.entity_id) or {}) else "node")
                for d in deltas}
            last = await s.scalar(select(CommitORM.commit_seq).where(
                CommitORM.graph_id == graph_id, CommitORM.branch_id == branch_id,
            ).order_by(CommitORM.commit_seq.desc()).limit(1)) or 0
            commit = CommitORM(
                graph_id=graph_id, branch_id=branch_id, commit_seq=last + 1,
                parent_commit_id=branch.head_commit_id, kind="restore", message=message,
                actor=actor, **commit_provenance(actor), originating_view_id=branch.originating_view_id,
            )
            s.add(commit)
            await s.flush()
            await self._write_deltas(s, graph_id, branch_id, commit, deltas, kind_by_entity, actor)
            branch.head_commit_id = commit.id
            commit.merkle_root = await self._commit_merkle(s, graph_id, branch_id, commit, deltas)
            commit.stats = _delta_stats(deltas)
            graph.updated_at = _now()
            return commit.id

    async def change_export_rows(
        self, *, graph_id: str, origin: ChangeOrigin, containment_edge_types,
        viewer: Optional[Viewer] = None, kind: Optional[str] = None,
        statuses: Sequence[str] = (), type_: Optional[str] = None, q: Optional[str] = None,
        detail: str = "changes", chunk: int = 1000,
    ):
        """A change list as CSV rows (``change_csv``), a page of ``chunk`` changes at a time, in
        the list's order and with its filters: one row per change, or — ``detail="properties"`` —
        one per changed field and property, each page's values read in one batch. A draft past
        ``CHANGE_LIST_MAX`` comes in the order its changes are kept (:meth:`_flat_entries`), a
        page at a time; ``main`` between two revisions past it raises ``ChangeListTooLarge``."""
        from backend.app.services.versioning import change_csv

        index = await self._change_index(graph_id, origin, containment_edge_types, viewer)
        if index.too_large is not None and origin.branch_id is None:
            raise ChangeListTooLarge(index.too_large)
        flat = index.too_large is not None
        positions = (None if flat else
                     await asyncio.to_thread(index.view, kind=kind, statuses=statuses, type_=type_, q=q))
        offset, cursor = 0, ""
        while cursor is not None:
            if flat:
                page, cursor = await self._flat_entries(
                    graph_id, origin.branch_id, containment_edge_types, kind=kind, statuses=statuses,
                    type_=type_, q=q, after=cursor, limit=chunk, scan=None)
            else:
                page = index.page(positions, offset, chunk)
                offset += chunk
                cursor = "" if offset < len(positions) else None
            if not page:
                continue
            names = await self._end_names(graph_id, origin, index, page)
            entries = [entry_dict(e, names) for e in page]
            if detail != "properties":
                yield [change_csv.change_row(e) for e in entries]
                continue
            before, after = await self._values_either_side(graph_id, origin, [e["entityId"] for e in entries], viewer)
            yield [row for e in entries
                   for row in change_csv.field_rows(e, before.get(e["entityId"]), after.get(e["entityId"]))]

    async def _values_either_side(self, graph_id: str, origin: ChangeOrigin, ids: Sequence[str],
                                  viewer: Optional[Viewer]) -> Tuple[Dict[str, Optional[dict]], Dict[str, Optional[dict]]]:
        """Each id's value before and after an origin — :meth:`change_entry`'s two reads, for a
        page of ids at once."""
        async with self._session() as s:
            if origin.branch_id is not None:
                branch = await self._draft_of(s, graph_id, origin.branch_id, viewer)
                main_id = await self._main_branch_id(s, graph_id)
                before = await self._values_at(s, graph_id, main_id, ids, branch.base_commit_seq or 0)
                after = await self._current_values(s, graph_id, branch.id, ids)
            else:
                main_id = await self._window_main(s, graph_id, origin)
                before = await self._values_at(s, graph_id, main_id, ids, origin.from_seq)
                after = await self._values_at(s, graph_id, main_id, ids, origin.to_seq)
        return before, after

    async def change_entry(
        self, *, graph_id: str, origin: ChangeOrigin, entity_id: str,
        viewer: Optional[Viewer] = None,
    ) -> Dict[str, object]:
        """One entity's value before and after, for an origin — what a row of a change list
        shows when it is opened: two point reads, whatever the origin's size."""
        async with self._session() as s:
            if origin.branch_id is not None:
                branch = await self._draft_of(s, graph_id, origin.branch_id, viewer)
                main_id = await self._main_branch_id(s, graph_id)
                before = (await self._values_at(s, graph_id, main_id, [entity_id],
                                                branch.base_commit_seq or 0)).get(entity_id)
                after = (await self._current_values(s, graph_id, branch.id, [entity_id])).get(entity_id)
            else:
                main_id = await self._window_main(s, graph_id, origin)
                before = (await self._values_at(s, graph_id, main_id, [entity_id],
                                                origin.from_seq)).get(entity_id)
                after = (await self._values_at(s, graph_id, main_id, [entity_id],
                                               origin.to_seq)).get(entity_id)
        before, after = before or None, after or None        # an empty payload is no entity
        if before is None and after is None:
            raise ValueError(f"{entity_id} is not in this change list")
        status = ("added" if before is None else "removed" if after is None else
                  "modified" if before != after else "unchanged")
        kind = "edge" if _is_edge_payload(after or before) else "node"
        return {"entityId": entity_id, "kind": kind, "status": status,
                "before": before, "after": after}

    async def change_index_compact(
        self, *, graph_id: str, origin: ChangeOrigin, containment_edge_types,
        viewer: Optional[Viewer] = None,
    ) -> Dict[str, object]:
        """Every change of an origin as a short array (:func:`compact_entries`) — what the canvas
        decorates entities by, and finds a draft's created entities and their parents from — at
        about 70 bytes an entity. Past ``CHANGE_LIST_MAX``, ``truncated`` and no entries."""
        index = await self._change_index(graph_id, origin, containment_edge_types, viewer,
                                         answer_within=config.CHANGE_LIST_ANSWER_SECS)
        return {"origin": origin.as_dict(), "entries": await asyncio.to_thread(compact_entries, index),
                "total": sum(index.counts.values()), "truncated": index.too_large is not None}

    async def change_statuses(
        self, *, graph_id: str, branch_id: str, urns: Sequence[str], containment_edge_types,
        viewer: Optional[Viewer] = None,
    ) -> Dict[str, object]:
        """What a draft did to the nodes the canvas names ``urns`` (an urn, or ``gv:<id>`` for a
        node with none), as :meth:`change_index_compact` entries: what rings the nodes a canvas
        has loaded of a draft whose index lists none (past ``CHANGE_LIST_MAX``). Their heads by
        urn and by id, each classified against ``main`` at the branch point: O(urns), whatever the
        draft's size. A node it left as it was has no entry."""
        names = [u for u in dict.fromkeys(urns) if u]
        ids = [u[3:] if u.startswith("gv:") else u for u in names]
        cset = tuple(sorted({(t or "").upper() for t in (containment_edge_types or [])}))
        heads_of = select(EntityHeadORM.entity_id, EntityHeadORM.entity_kind,
                          EntityHeadORM.head_version_id, EntityHeadORM.content_hash,
                          EntityHeadORM.is_tombstone).where(
            EntityHeadORM.graph_id == graph_id, EntityHeadORM.entity_kind == "node")
        async with self._bounded_session() as s:
            branch = await self._draft_of(s, graph_id, branch_id, viewer)
            main_id = await self._main_branch_id(s, graph_id)
            conn = await s.connection()
            rows: Dict[str, tuple] = {}
            for chunk in _chunks(names, _IN_LIST_MAX):
                # ``NOT is_tombstone`` (not ``IS false``) is what lets Postgres use the
                # partial ``ix_heads_urn``; a deleted node's head has no urn anyway.
                for row in (await conn.execute(heads_of.where(
                        EntityHeadORM.branch_id == branch.id, ~EntityHeadORM.is_tombstone,
                        EntityHeadORM.urn == any_(bindparam("urns", type_=ARRAY(Text)))),
                        {"urns": list(chunk)})).all():
                    rows[row[0]] = tuple(row)
            for chunk in _chunks(ids, _IN_LIST_MAX):
                for row in (await conn.execute(heads_of.where(
                        EntityHeadORM.branch_id == branch.id,
                        EntityHeadORM.entity_id == any_(bindparam("ids", type_=ARRAY(Text)))),
                        {"ids": list(chunk)})).all():
                    rows[row[0]] = tuple(row)
            heads = await self._heads_from_rows(conn, graph_id, list(rows.values()))
            before = await self._hashes_at(s, graph_id, main_id, list(heads), branch.base_commit_seq or 0)
        builder = ChangeIndexBuilder(cset)
        await asyncio.to_thread(_add_draft_page, builder, heads, before)
        index = await asyncio.to_thread(builder.finish)
        return {"origin": {"branchId": branch.id}, "entries": compact_entries(index),
                "total": len(index.entries), "truncated": True}

    async def changes_inside(
        self, *, graph_id: str, branch_id: str, names: Sequence[str], containment_edge_types,
        viewer: Optional[Viewer] = None,
    ) -> Dict[str, object]:
        """How many of a draft's changes sit beneath each of the containers the canvas names
        (``names``: an urn, or ``gv:<id>``): ``[added, modified, removed]`` at any depth, as the
        Changes tree counts them under a container. Only those with any are listed.

        A listed draft's from its change tree; one too large to list (past ``CHANGE_LIST_MAX``)
        counted a page of heads at a time, built once per version of the draft. Either is waited
        for ``CHANGE_LIST_ANSWER_SECS`` at most (:class:`ChangeListBusy`; the build goes on).
        ``steppable``: whether its changes beneath a container can be listed (``under``)."""
        origin = ChangeOrigin(branch_id=branch_id)
        index = await self._change_index(graph_id, origin, containment_edge_types, viewer,
                                         answer_within=config.CHANGE_LIST_ANSWER_SECS)
        steppable = index.too_large is None
        rollup = (await self._answered(
            self._change_tree(graph_id, origin, containment_edge_types, viewer) if steppable
            else self._counted_inside(graph_id, branch_id, containment_edge_types))).rollup
        ids = await self._entity_ids_named(graph_id, branch_id, names)
        inside: Dict[str, List[int]] = {}
        for name, eid in ids.items():
            counts = rollup.get(eid)
            if counts and any(counts):
                inside[name] = list(counts)
        return {"inside": inside, "steppable": steppable}

    @staticmethod
    async def _answered(build: Awaitable[Any]) -> Any:
        """What ``build`` makes, waited for ``CHANGE_LIST_ANSWER_SECS`` at most: past that the
        reader is told it is still being prepared (:class:`ChangeListBusy`) while it goes on, kept
        for whoever asks next."""
        made = asyncio.ensure_future(build)
        # Gone on without its reader: what it failed with is logged where it is built.
        made.add_done_callback(lambda t: t.cancelled() or t.exception())
        try:
            return await asyncio.wait_for(asyncio.shield(made), config.CHANGE_LIST_ANSWER_SECS)
        except asyncio.TimeoutError:
            raise ChangeListBusy(retry_after=3) from None

    async def entity_id_named(self, *, graph_id: str, branch_id: Optional[str], name: str,
                              kind: Optional[str] = None) -> str:
        """The id of the entity a reader names as the canvas does: ``gv:<id>``, or its urn — a live
        head of that urn on the draft, else on ``main``; else the newest version row with that urn
        on either, so a deleted entity's history still opens; else the name itself (an id already,
        as an edge's is). An imported entity's id is not its urn, so its history, summary and
        baseline asked by urn found nothing. A few indexed reads (``ix_heads_urn``, ``ix_nv_urn``)."""
        if name.startswith("gv:"):
            return name[3:]
        if kind == "edge":
            return name
        async with self._bounded_session() as s:
            main_id = await self._main_branch_id(s, graph_id)
        eid = (await self._entity_ids_named(graph_id, branch_id or main_id, [name]))[name]
        if eid != name:
            return eid
        async with self._bounded_session() as s:
            gone = (await s.execute(
                select(NodeVersionORM.entity_id).where(
                    NodeVersionORM.graph_id == graph_id, NodeVersionORM.urn == name,
                    NodeVersionORM.branch_id.in_([b for b in (branch_id, main_id) if b]))
                .order_by(NodeVersionORM.created_at.desc()).limit(1))).scalar_one_or_none()
        return gone or name

    async def _entity_ids_named(self, graph_id: str, branch_id: str, names: Sequence[str]) -> Dict[str, str]:
        """Each canvas name's entity id: ``gv:<id>`` names it; an urn, by the draft's head of that
        urn, else ``main``'s (a container the draft never touched has no head of its own); else
        the name itself, which may be an entity id."""
        out: Dict[str, str] = {}
        urns: List[str] = []
        for name in dict.fromkeys(n for n in names if n):
            if name.startswith("gv:"):
                out[name] = name[3:]
            else:
                urns.append(name)
        if urns:
            async with self._bounded_session() as s:
                main_id = await self._main_branch_id(s, graph_id)
                conn = await s.connection()
                for branch in (branch_id, main_id):
                    left = [u for u in urns if u not in out]
                    for chunk in _chunks(left, _IN_LIST_MAX):
                        rows = (await conn.execute(
                            select(EntityHeadORM.urn, EntityHeadORM.entity_id).where(
                                EntityHeadORM.graph_id == graph_id, EntityHeadORM.branch_id == branch,
                                EntityHeadORM.entity_kind == "node", ~EntityHeadORM.is_tombstone,
                                EntityHeadORM.urn == any_(bindparam("urns", type_=ARRAY(Text)))),
                            {"urns": list(chunk)})).all()
                        for urn, eid in rows:
                            out.setdefault(urn, eid)
        for name in urns:
            out.setdefault(name, name)
        return out

    async def _counted_inside(self, graph_id: str, branch_id: str, containment_edge_types) -> InsideCounts:
        """A draft too large to list: the changes beneath each container, built once per version
        of the draft (keyed as its change index is) and kept in this process."""
        cset = tuple(sorted({(t or "").upper() for t in (containment_edge_types or [])}))
        async with self._session() as s:
            branch = await self._get_branch(s, graph_id, branch_id)
            key = ("inside", graph_id, branch.id, branch.head_commit_id,
                   branch.base_commit_seq or 0, branch.status, cset)
        return await _INSIDE_COUNTS.get(key, lambda: self._build_counted_inside(graph_id, branch_id, set(cset)))

    async def _build_counted_inside(self, graph_id: str, branch_id: str, cset: set) -> InsideCounts:
        """:meth:`_counted_inside`'s build: the draft's heads a page at a time, each classified
        against ``main`` at the branch point as its change index classifies them, then counted at
        its container and every one above (:func:`count_up`) — each container found as the change
        tree finds it: its live containment link on the draft, else where it was on ``main`` at
        the branch point. Holds the containers and their counts, never the changes."""
        async with self._bounded_session(build=f"the changes inside the containers of draft {branch_id}") as s:
            branch = await self._get_branch(s, graph_id, branch_id)
            main_id = await self._main_branch_id(s, graph_id)
            base = branch.base_commit_seq or 0
            parent_of: Dict[str, Optional[str]] = {}
            rollup: Dict[str, List[int]] = {}

            async def climb(ids: Iterable[str]) -> None:
                todo = {x for x in ids if x and x not in parent_of}
                for _depth in range(32):
                    frontier = sorted(todo)
                    if not frontier or not cset:
                        break
                    found = await self._parents_at(s, graph_id, branch.id, frontier, cset, None)
                    still = [c for c in frontier if c not in found]
                    if still:
                        found.update(await self._parents_at(s, graph_id, main_id, still, cset, base))
                    for c in frontier:
                        parent_of[c] = found.get(c)
                    todo = {p for p in found.values() if p and p not in parent_of}
                for x in todo:
                    parent_of.setdefault(x, None)

            conn = await s.connection()
            async for page in self._head_row_pages(conn, graph_id, branch.id):
                heads = await self._heads_from_rows(conn, graph_id, page)
                before = await self._hashes_at(s, graph_id, main_id, list(heads), base)
                builder = ChangeIndexBuilder(cset)
                await asyncio.to_thread(_add_draft_page, builder, heads, before)
                index = await asyncio.to_thread(builder.finish)
                nodes = [e.entity_id for e in index.entries if e.kind == "node"]
                await climb(nodes + [e.src for e in index.entries if e.kind == "edge" and e.src])

                def tally() -> None:
                    up = parent_of.get
                    for e in index.entries:
                        count_up(rollup, container_of(e, up), e.status, up)
                    # What only this page climbed from and holds nothing is forgotten: what is
                    # kept is the containers, however many pages the draft takes.
                    for x in nodes:
                        if x not in rollup:
                            parent_of.pop(x, None)
                await asyncio.to_thread(tally)
        return InsideCounts(rollup)

    async def _change_index(self, graph_id: str, origin: ChangeOrigin, containment_edge_types,
                            viewer: Optional[Viewer], *,
                            answer_within: Optional[float] = None) -> ChangeIndex:
        """The origin's index from this process's cache, built once per version of it: a draft's
        by its head, branch point and status; a window by its two seqs, which never change. The
        viewer's access is checked on every request, before the cache is.

        ``answer_within``: seconds a reader waits for a build before it is told the list is still
        being prepared (:class:`ChangeListBusy`) — the build goes on, and a later ask finds it.
        None waits for it: what builds it ahead, or merges a review by it."""
        cset = tuple(sorted({(t or "").upper() for t in (containment_edge_types or [])}))
        async with self._session() as s:
            if origin.branch_id is not None:
                branch = await self._draft_of(s, graph_id, origin.branch_id, viewer)
                key = ("draft", graph_id, branch.id, branch.head_commit_id,
                       branch.base_commit_seq or 0, branch.status, cset)
                branch_id = branch.id

                def build():
                    return self._build_draft_change_index(graph_id, branch_id, cset)
                kept_as = f"draft:{branch_id}"
            else:
                main_id = await self._window_main(s, graph_id, origin)
                lo, hi = origin.from_seq, origin.to_seq
                key = ("window", graph_id, main_id, lo, hi, cset)

                def build():
                    return self._build_window_change_index(graph_id, main_id, lo, hi, cset)
                kept_as = "window"
        skey = change_sets.key_of(*key, config.CHANGE_LIST_MAX)       # what it lists depends on the cap

        async def build_once() -> ChangeIndex:
            # Built once for every process, and kept (change_sets.py): read back, or built here
            # while the others asking wait for it.
            index = await change_sets.shared(
                change_sets.STORE, graph_id, skey, kept_as, build=build,
                dump=change_sets.dump_index, load=change_sets.load_index,
                size_of=lambda i: len(i.entries), keep_prefix=skey if kept_as != "window" else None)
            index.kept_as = (skey, kept_as)
            return index
        if answer_within is None:
            return await _CHANGE_INDEXES.get(key, build_once)
        try:
            return await asyncio.wait_for(_CHANGE_INDEXES.get(key, build_once), answer_within)
        except asyncio.TimeoutError:
            raise ChangeListBusy(retry_after=3) from None

    async def _draft_of(self, s, graph_id: str, branch_id: str, viewer: Optional[Viewer]) -> BranchORM:
        """The draft a change list of a branch is of, once the viewer may read it. ``main``'s
        changes are listed between two of its revisions instead."""
        branch = await self._get_branch(s, graph_id, branch_id)
        if branch.kind == "main":
            raise ValueError("main's changes are listed between two of its revisions: "
                             "name fromSeq and toSeq instead of the branch")
        await self._assert_branch_readable(s, branch, viewer)
        self._require_changes(branch)
        return branch

    async def _window_main(self, s, graph_id: str, origin: ChangeOrigin) -> str:
        """``main``'s id, once ``origin`` names two of its revisions: ``0 <= from < to <= head``."""
        graph = await s.get(GraphORM, graph_id)
        if graph is None:
            raise ValueError(f"unknown graph {graph_id}")
        head = graph.main_head_commit_seq or 0
        lo, hi = origin.from_seq, origin.to_seq
        if lo is None or hi is None or not 0 <= lo < hi <= head:
            raise ValueError(f"no such revisions: compare 0 <= fromSeq < toSeq <= {head}, "
                             "main's newest")
        return await self._main_branch_id(s, graph_id)

    @contextlib.asynccontextmanager
    async def _bounded_session(self, *, build: Optional[str] = None):
        """A session whose every statement Postgres cancels past
        ``CHANGE_INDEX_STATEMENT_TIMEOUT_MS``, answered as :class:`ChangeListBusy`: for the reads a
        person waits on that a bad plan could otherwise stretch to minutes on a pooled connection.

        ``build``: what the session builds and keeps for every reader, said in the log. Nobody
        waits on a build (its readers are answered within ``CHANGE_LIST_ANSWER_SECS``), so its
        statements run under ``CHANGE_INDEX_BUILD_STATEMENT_TIMEOUT_MS``; one cancelled there fails
        the build (:class:`ChangeListFailed`), logged, rather than reading as still being prepared."""
        ms = config.CHANGE_INDEX_BUILD_STATEMENT_TIMEOUT_MS if build else config.CHANGE_INDEX_STATEMENT_TIMEOUT_MS
        began = time.monotonic()
        try:
            async with self._session() as s:
                await s.execute(_STATEMENT_TIMEOUT, {"ms": str(ms)})
                yield s
        except DBAPIError as exc:
            if getattr(exc.orig, "sqlstate", None) == _QUERY_CANCELED:
                if build:
                    logger.warning("building %s failed after %.1f s: a statement ran past %d ms: %s",
                                   build, time.monotonic() - began, ms,
                                   " ".join(str(exc.statement or "").split())[:200])
                    raise ChangeListFailed() from exc
                raise ChangeListBusy() from exc
            raise

    async def _build_draft_change_index(self, graph_id: str, branch_id: str, cset) -> ChangeIndex:
        """A draft's changes against ``main`` at its branch point — its heads a page at a time,
        each classified against main's value there from content hashes. Holds the entries of a
        draft up to ``CHANGE_LIST_MAX``; past it, counts them a page at a time and keeps none."""
        async with self._bounded_session(build=f"the change list of draft {branch_id}") as s:
            branch = await self._get_branch(s, graph_id, branch_id)
            main_id = await self._main_branch_id(s, graph_id)
            base = branch.base_commit_seq or 0
            changed = await self._change_count(s, graph_id, branch_id)
            keep = changed <= config.CHANGE_LIST_MAX
            builder = ChangeIndexBuilder(cset, keep=keep)
            conn = await s.connection()
            async for page in self._head_row_pages(conn, graph_id, branch_id):
                heads = await self._heads_from_rows(conn, graph_id, page)
                before = await self._hashes_at(s, graph_id, main_id, list(heads), base)
                await asyncio.to_thread(_add_draft_page, builder, heads, before)
            too_large = None if keep else {"changed": changed, "limit": config.CHANGE_LIST_MAX}
            index = await asyncio.to_thread(builder.finish, too_large=too_large)
            index.end_urns = await self._end_urns(s, graph_id, branch_id, index)
        return index

    async def _build_window_change_index(self, graph_id: str, main_id: str, lo: int, hi: int,
                                         cset) -> ChangeIndex:
        """``main``'s changes in ``(lo, hi]``: composed from each revision's own changes, kept once
        built (:meth:`_composed_window`) — else the entities its commits there touched
        (:meth:`_changed_in_window`), each resolved at both ends from content hashes, a chunk at a
        time. A window past ``CHANGE_LIST_MAX`` entities is counted from what its revisions
        recorded of themselves instead, without reading its entities."""
        cap = config.CHANGE_LIST_MAX
        async with self._bounded_session(build=f"the changes of {graph_id} in ({lo}, {hi}]") as s:
            window, stats = await self._window_commits(s, graph_id, main_id, lo, hi)
            ids: Optional[set] = None
            pairs: Optional[list] = None
            own = await self._own_change_count(s, graph_id, main_id, lo, hi, cap)
            if own <= cap:
                pairs = await self._composed_window(s, graph_id, main_id, lo, hi, own)
                if pairs is None:
                    ids = await self._changed_in_window(s, graph_id, main_id, lo, hi)
            listed = len(pairs) if pairs is not None else len(ids) if ids is not None else cap + 1
            if listed > cap:
                create, update, delete = stats
                return ChangeIndex.counted(
                    {"added": create, "modified": update, "removed": delete},
                    too_large={"changed": max(create + update + delete, cap + 1), "limit": cap},
                    window=window, approximate=window["commitCount"] > 1)
            builder = ChangeIndexBuilder(cset)
            if pairs is not None:
                await asyncio.to_thread(builder.add_pairs, pairs)
            else:
                for chunk in _chunks(list(ids), _IN_LIST_MAX):
                    before = await self._hashes_at(s, graph_id, main_id, chunk, lo)
                    after = await self._hashes_at(s, graph_id, main_id, chunk, hi)
                    await asyncio.to_thread(_add_window_chunk, builder, chunk, before, after)
            index = await asyncio.to_thread(builder.finish, window=window)
            index.end_urns = await self._end_urns(s, graph_id, main_id, index, as_of_seq=hi)
        return index

    # ------------------------------------------------------------------ #
    # Each revision's own changes, kept: what two revisions compared are  #
    # composed from (change_sets.py)                                      #
    # ------------------------------------------------------------------ #
    @staticmethod
    def _revision_key(graph_id: str, main_id: str, seq: int) -> str:
        return change_sets.key_of("revision", graph_id, main_id, seq)

    async def _composed_window(self, s, graph_id: str, main_id: str, lo: int, hi: int,
                               own: int) -> Optional[List[tuple]]:
        """``(lo, hi]``'s changes, each entity as it was at ``lo`` and at ``hi`` — composed from
        each revision's own changes (an entity is as its first revision there found it, and as its
        last one left it), with no version row read again. The revisions not kept yet are built and
        kept now (:meth:`_revision_changes`), unless that would read much more than the window
        itself (``REVISION_SETS_INLINE_FACTOR`` × ``own``, its rows): then None — the caller reads
        the window directly — and they are kept in the background, for the next compare."""
        seqs = list(range(lo + 1, hi + 1))
        keys = {k: self._revision_key(graph_id, main_id, k) for k in seqs}
        bodies = await change_sets.STORE.get_many(graph_id, list(keys.values()))
        missing = [k for k in seqs if keys[k] not in bodies]
        if missing:
            recorded = (await s.execute(select(CommitORM.stats).where(
                CommitORM.graph_id == graph_id, CommitORM.branch_id == main_id,
                CommitORM.commit_seq.in_(missing)))).scalars().all()
            if sum(sum(stat_changes(st)) for st in recorded) > config.REVISION_SETS_INLINE_FACTOR * max(own, 1):
                # Kept once this window is built, so as not to slow it down.
                asyncio.current_task().add_done_callback(
                    lambda _t: self._keep_revisions_later(graph_id, main_id, missing))
                return None
        revisions: List[list] = []
        for k in seqs:
            if keys[k] in bodies:
                rows = await asyncio.to_thread(change_sets.load_revision, bodies[keys[k]])
            else:
                rows = await self._revision_changes(graph_id, main_id, k)
            if rows is None:                                 # a revision too large to keep
                return None
            revisions.append(rows)
        return await asyncio.to_thread(_compose_revisions, revisions)

    async def _revision_changes(self, graph_id: str, main_id: str, seq: int) -> Optional[List[list]]:
        """Revision ``seq`` of ``main``'s own changes — each entity it changed, as it was at
        ``seq - 1`` and at ``seq`` — built once for every process and kept (change_sets.py). None
        for one past ``CHANGE_LIST_MAX`` entities, which is not kept."""
        async def build() -> Optional[List[list]]:
            cap = config.CHANGE_LIST_MAX
            async with self._bounded_session(build=f"revision {seq} of {graph_id}") as s:
                if await self._own_change_count(s, graph_id, main_id, seq - 1, seq, cap) > cap:
                    return None
                ids = sorted(await self._changed_in_window(s, graph_id, main_id, seq - 1, seq))
                if len(ids) > cap:
                    return None
                rows: List[list] = []
                for chunk in _chunks(ids, _IN_LIST_MAX):
                    before = await self._hashes_at(s, graph_id, main_id, chunk, seq - 1)
                    after = await self._hashes_at(s, graph_id, main_id, chunk, seq)
                    rows += [_revision_row(eid, before.get(eid), after.get(eid)) for eid in chunk
                             if classify(before.get(eid), after.get(eid)) is not None]
                return rows

        return await change_sets.shared(
            change_sets.STORE, graph_id, self._revision_key(graph_id, main_id, seq), "revision",
            build=build, dump=change_sets.dump_revision, load=change_sets.load_revision, size_of=len)

    def _keep_revisions_later(self, graph_id: str, main_id: str, seqs: Sequence[int]) -> None:
        """Keep these revisions' own changes in the background, newest first (at most 200 at a
        time), each once however many compares ask for it. Best-effort."""
        todo = [k for k in sorted(seqs, reverse=True) if (graph_id, k) not in _REVISIONS_KEEPING][:200]
        if not todo:
            return
        _REVISIONS_KEEPING.update((graph_id, k) for k in todo)

        async def run() -> None:
            try:
                for k in todo:
                    await self._revision_changes(graph_id, main_id, k)
            except Exception:  # noqa: BLE001 — kept when next asked for instead
                logger.warning("keeping the revisions of %s failed", graph_id, exc_info=True)
            finally:
                _REVISIONS_KEEPING.difference_update((graph_id, k) for k in todo)
        task = asyncio.ensure_future(run())
        _BACKGROUND.add(task)
        task.add_done_callback(_BACKGROUND.discard)

    async def keep_recent_revisions(self, graph_id: str, n: int = 20) -> None:
        """Keep ``main``'s newest revisions' own changes — those not kept yet, up to ``n`` back —
        so a look at one, or a compare of them, is composed at once rather than read from history.
        Run after a write advanced ``main``. Best-effort: never raises."""
        try:
            async with self._session() as s:
                graph = await s.get(GraphORM, graph_id)
                if graph is None or graph.deleted_at is not None:
                    return
                main_id = await self._main_branch_id(s, graph_id)
                head = graph.main_head_commit_seq or 0
            seqs = list(range(max(1, head - n + 1), head + 1))
            keys = {k: self._revision_key(graph_id, main_id, k) for k in seqs}
            kept = await change_sets.STORE.get_many(graph_id, list(keys.values()))
            for k in reversed(seqs):
                if keys[k] not in kept:
                    await self._revision_changes(graph_id, main_id, k)
        except Exception:  # noqa: BLE001 — kept when first asked for instead
            logger.warning("keeping the newest revisions of %s failed", graph_id, exc_info=True)

    async def keep_change_sets(self, *, graph_id: str, containment_edge_types,
                               branch_id: Optional[str] = None, seq: Optional[int] = None) -> None:
        """Build ahead what will be opened next, and keep it for every process (change_sets.py):
        after ``main`` gains revision ``seq`` (a publish, a merge), that revision's own changes and
        its change list and tree, as History opens them; after a draft changes (an import), its
        change list and tree, as its Changes tab opens them. Best-effort: never raises."""
        try:
            if seq is not None:
                async with self._session() as s:
                    main_id = await self._main_branch_id(s, graph_id)
                await self._revision_changes(graph_id, main_id, seq)
                origin = ChangeOrigin(from_seq=seq - 1, to_seq=seq)
            else:
                origin = ChangeOrigin(branch_id=branch_id)
            index = await self._change_index(graph_id, origin, containment_edge_types, None)
            if index.too_large is None:
                await self._change_tree(graph_id, origin, containment_edge_types, None)
            # Kept for every process now; this one, the worker that made the change, opens none.
            # Held here, a draft's list of 200k changes took over 100 MB from its next jobs.
            _CHANGE_INDEXES.discard(index)
        except Exception:  # noqa: BLE001 — built when first opened instead
            logger.warning("keeping the change list of %s (%s) failed", graph_id,
                           branch_id or f"revision {seq}", exc_info=True)

    async def _end_urns(self, s, graph_id: str, branch_id: str, index: ChangeIndex,
                        as_of_seq: Optional[int] = None) -> Dict[str, str]:
        """The urns of ``index``'s edge ends where they are not the ends' ids (an imported node's):
        an end the index itself lists by its entry, the rest as a read of ``branch_id`` (at
        ``as_of_seq``) names them (:meth:`_current_urns`). Once per index, which is cached."""
        nodes = {e.entity_id: e.urn or f"gv:{e.entity_id}" for e in index.entries if e.kind == "node"}
        ends = {x for e in index.entries if e.kind == "edge" for x in (e.src, e.tgt) if x}
        urns = {i: nodes[i] for i in ends if i in nodes}
        rest = [i for i in ends if i not in urns]
        if rest:
            urns.update(await self._current_urns(s, graph_id, branch_id, rest, as_of_seq))
        return {i: u for i, u in urns.items() if u != i}

    async def _window_commits(self, s, graph_id: str, main_id: str, lo: int,
                              hi: int) -> Tuple[Dict[str, object], Tuple[int, int, int]]:
        """The revisions a window of ``main`` spans — how many, by whom, when, and the revisions
        at its two ends — and the ``(create, update, delete)`` they recorded of themselves."""
        rows = (await s.execute(
            select(CommitORM.commit_seq, CommitORM.id, CommitORM.kind, CommitORM.message,
                   CommitORM.actor, CommitORM.contributors, CommitORM.created_at, CommitORM.stats)
            .where(CommitORM.graph_id == graph_id, CommitORM.branch_id == main_id,
                   CommitORM.commit_seq >= lo, CommitORM.commit_seq <= hi)
            .order_by(CommitORM.commit_seq)
        )).all()

        def end(r) -> Dict[str, object]:
            return {"seq": r.commit_seq, "commitId": r.id, "kind": r.kind, "message": r.message,
                    "actor": r.actor, "createdAt": r.created_at}

        start = next((r for r in rows if r.commit_seq == lo), None)
        inside = [r for r in rows if r.commit_seq > lo]
        people: Dict[str, None] = {}
        create = update = delete = 0
        for r in inside:
            for person in [r.actor, *(r.contributors or [])]:
                if person:
                    people.setdefault(person, None)
            c, u, d = stat_changes(r.stats)
            create, update, delete = create + c, update + u, delete + d
        window = {
            "commitCount": len(inside),
            "contributors": list(people)[:_WINDOW_CONTRIBUTORS_LISTED],
            "contributorCount": len(people),
            "firstAt": inside[0].created_at if inside else None,
            "lastAt": inside[-1].created_at if inside else None,
            "from": end(start) if start is not None else None,
            "to": end(inside[-1]) if inside and inside[-1].commit_seq == hi else None,
        }
        return window, (create, update, delete)

    async def _end_names(self, graph_id: str, origin: ChangeOrigin, index: ChangeIndex,
                         page: Sequence) -> EndNames:
        """Display names, and types, of the ends of a page's edges: from the index where the
        origin changed the node (as it is now, or as it was if removed), else from ``main`` where
        the origin left it (a draft's branch point, a window's end) — one lookup for the page."""
        ends = {x for e in page if e.kind == "edge" for x in (e.src, e.tgt) if x}
        names = EndNames()
        rest: List[str] = []
        for eid in ends:
            i = index.by_id.get(eid)
            if i is not None and index.entries[i].kind == "node":
                names[eid] = index.entries[i].name or index.entries[i].urn
                names.types[eid] = index.entries[i].type
            else:
                rest.append(eid)
        if rest and origin.branch_id is not None and index.too_large is not None:
            # A draft too large to hold lists no node to name its ends from: the ends it created
            # or renamed are named from its own rows, as they are now.
            async with self._session() as s:
                stored = await self._hashes_at(s, graph_id, origin.branch_id, rest, 1 << 62)
            names.update({eid: v.name or v.urn for eid, v in stored.items() if v.kind == "node"})
            names.types.update({eid: v.type for eid, v in stored.items() if v.kind == "node"})
            rest = [eid for eid in rest if eid not in names]
        if rest:
            async with self._session() as s:
                main_id = await self._main_branch_id(s, graph_id)
                if origin.branch_id is not None:
                    seq = (await self._get_branch(s, graph_id, origin.branch_id)).base_commit_seq or 0
                else:
                    seq = origin.to_seq
                stored = await self._hashes_at(s, graph_id, main_id, rest, seq)
            names.update({eid: v.name or v.urn for eid, v in stored.items() if v.kind == "node"})
            names.types.update({eid: v.type for eid, v in stored.items() if v.kind == "node"})
        return names

    async def history_months(
        self, *, graph_id: str, tz: str, originating_view_id: Optional[str] = None,
    ) -> Dict[str, object]:
        """``main``'s revisions by month and day in the reader's time zone — the History tab's
        calendar, and how "the graph at the end of October" finds its revision (a month's
        ``lastSeq``). One grouped read of main's commits up to its head, kept per head.
        ``originating_view_id`` counts what the "This view" timeline lists: the view's publishes
        and the graph-wide revisions every view shares."""
        try:
            ZoneInfo(tz)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown time zone {tz!r}") from exc
        async with self._bounded_session() as s:
            graph = await s.get(GraphORM, graph_id)
            if graph is None:
                raise ValueError(f"unknown graph {graph_id}")
            head = graph.main_head_commit_seq or 0
            key = (graph_id, head, tz, originating_view_id)
            hit = _HISTORY_MONTHS.get(key)
            if hit is not None:
                _HISTORY_MONTHS.move_to_end(key)
                return hit
            main_id = await self._main_branch_id(s, graph_id)
            local = func.timezone(tz, cast(CommitORM.created_at, TIMESTAMP(timezone=True)))
            inner = select(func.to_char(local, "YYYY-MM-DD").label("day"),
                           CommitORM.commit_seq.label("seq"), CommitORM.created_at.label("at")
                           ).where(CommitORM.graph_id == graph_id, CommitORM.branch_id == main_id,
                                   CommitORM.commit_seq <= head)
            if originating_view_id is not None:
                inner = inner.where(or_(CommitORM.originating_view_id == originating_view_id,
                                        CommitORM.originating_view_id.is_(None)))
            days = inner.subquery()
            rows = (await s.execute(
                select(days.c.day, func.count(), func.min(days.c.seq), func.max(days.c.seq),
                       func.max(days.c.at)).group_by(days.c.day).order_by(days.c.day)
            )).all()
        months: "OrderedDict[str, Dict[str, object]]" = OrderedDict()
        for day, count, first, last, last_at in rows:
            month = months.setdefault(day[:7], {"month": day[:7], "count": 0, "firstSeq": first,
                                                "lastSeq": last, "lastAt": last_at, "days": []})
            month["count"] += int(count)
            month["firstSeq"] = min(month["firstSeq"], first)
            month["lastSeq"], month["lastAt"] = max(month["lastSeq"], last), last_at
            month["days"].append({"day": day, "count": int(count), "firstSeq": first, "lastSeq": last})
        answer = {"headSeq": head, "tz": tz, "months": list(months.values())}
        _HISTORY_MONTHS[key] = answer
        while len(_HISTORY_MONTHS) > _HISTORY_MONTHS_KEPT:
            _HISTORY_MONTHS.popitem(last=False)
        return answer

    async def diff_commit_summary(
        self, *, graph_id: str, commit_id: str, containment_edge_types, limit: int = 200,
        viewer: Optional[Viewer] = None,
    ) -> Dict[str, object]:
        """Hierarchical summary of ONE commit's changes — the History tab's drill-down. Same
        containment tree as the draft/PR diff, scoped to exactly the rows this commit wrote; the
        global counts equal the flat ``diff_commits`` tally for the commit's window."""
        async with self._session() as s:
            window = await self._commit_window(s, graph_id, commit_id)
            big = await self._commit_too_large(s, graph_id, commit_id, viewer, window)
            if big is None and window is None:
                merged, theirs = await self._commit_diff_states(s, graph_id, commit_id, containment_edge_types, viewer=viewer)
        if big is None and window is not None:
            # A window of main: grouped from its kept change tree, its values read per row served.
            return await self._grouped_summary(graph_id, window, containment_edge_types, limit, None)
        if big is not None:
            commit, branch, changed = big
            if window is not None or branch.kind == "main":
                # Counted by type from the window's change index, which lists it a page at a time.
                index = await self._change_index(
                    graph_id, window or ChangeOrigin(from_seq=commit.commit_seq - 1, to_seq=commit.commit_seq),
                    containment_edge_types, viewer=None)
                return _counted_tree_summary(index, changed)
            create, update, delete = stat_changes(commit.stats)
            return {"groups": [], "groupTotal": 0, "counts": {"added": create, "modified": update,
                                                              "removed": delete},
                    "entityCounts": {}, "edgeCounts": {}, "impact": {},
                    "tooLarge": {"changed": changed, "limit": config.DIFF_TREE_MAX_CHANGES}}
        index = _build_diff_hierarchy(merged, theirs, containment_edge_types)
        return _hierarchy_summary_view(index, limit)

    async def diff_commit_children(
        self, *, graph_id: str, commit_id: str, container_key: str, containment_edge_types,
        limit: int = 200, offset: int = 0, viewer: Optional[Viewer] = None,
    ) -> Dict[str, object]:
        """One container's direct children in a commit's hierarchical diff (lazy-load step).
        :class:`DiffTooLarge` for a commit the tree doesn't lay out."""
        async with self._session() as s:
            window = await self._commit_window(s, graph_id, commit_id)
            big = await self._commit_too_large(s, graph_id, commit_id, viewer, window)
            if big is not None:
                raise DiffTooLarge(big[2], config.DIFF_TREE_MAX_CHANGES)
            if window is None:
                merged, theirs = await self._commit_diff_states(s, graph_id, commit_id, containment_edge_types, viewer=viewer)
        if window is not None:
            return await self._grouped_children(graph_id, window, containment_edge_types, container_key,
                                                limit, offset, None)
        index = _build_diff_hierarchy(merged, theirs, containment_edge_types)
        return _hierarchy_children_view(index, container_key, limit, offset)

    async def _commit_window(self, s, graph_id: str, commit_id: str) -> Optional[ChangeOrigin]:
        """The window of ``main`` a commit's changes are listed and grouped from: a commit of
        ``main``'s own, ``(seq - 1, seq]``; a draft's pull, the revisions it brought in
        (``stats.from_seq``/``to_seq``) — its own rows are only its rebased edits, so they show
        nothing of what came in. None for any other commit of a draft, and on a fork, whose
        windows compose its parent too (listed the way they always were)."""
        commit = await s.get(CommitORM, (graph_id, commit_id))
        if commit is None or commit.commit_seq < 1:
            return None
        graph = await s.get(GraphORM, graph_id)
        if graph is None or graph.fork_parent_graph_id:
            return None
        if commit.branch_id == await self._main_branch_id(s, graph_id):
            return ChangeOrigin(from_seq=commit.commit_seq - 1, to_seq=commit.commit_seq)
        stats = commit.stats if commit.kind == "pull" and isinstance(commit.stats, Mapping) else {}
        lo, hi = stats.get("from_seq"), stats.get("to_seq")
        if isinstance(lo, int) and isinstance(hi, int) and lo < hi:
            return ChangeOrigin(from_seq=lo, to_seq=hi)
        return None

    async def _grouped(self, graph_id: str, origin: ChangeOrigin, containment_edge_types,
                       viewer: Optional[Viewer]) -> TreeHierarchy:
        """An origin's changes grouped as the Changes tree shows them, from its kept change tree —
        derived once per tree in this process."""
        tree = await self._change_tree(graph_id, origin, containment_edge_types, viewer)
        grouped = getattr(tree, "_grouped", None)
        if grouped is None:
            grouped = await asyncio.to_thread(TreeHierarchy, tree)
            tree._grouped = grouped
        return grouped

    async def _with_values(self, graph_id: str, origin: ChangeOrigin, rows: List[dict],
                           viewer: Optional[Viewer]) -> List[dict]:
        """The served rows that are changes, with their values before and after (one read for the
        page): what the tree's rows show when opened."""
        ids = [r["key"] for r in rows if r["kind"] != "bucket" and r["status"] != "unchanged"]
        if ids:
            before, after = await self._values_either_side(graph_id, origin, ids, viewer)
            for r in rows:
                if r["key"] in before or r["key"] in after:
                    r["before"], r["after"] = before.get(r["key"]), after.get(r["key"])
        return rows

    async def _grouped_summary(self, graph_id: str, origin: ChangeOrigin, containment_edge_types,
                               limit: int, viewer: Optional[Viewer]) -> Dict[str, object]:
        """The Changes tree's top (``DiffSummaryResponse``): its groups, capped at ``limit``, with
        the counts of the origin's change index."""
        grouped = await self._grouped(graph_id, origin, containment_edge_types, viewer)
        index = grouped.tree.index
        edges = grouped.edges(grouped.roots)
        names = await self._end_names(graph_id, origin, index, edges) if edges else {}
        top = grouped.top(names)
        groups = await self._with_values(graph_id, origin, top[:max(0, limit)], viewer)
        return {"groups": groups, "groupTotal": len(top), "counts": dict(index.counts),
                "entityCounts": dict(index.entity_counts or {}), "edgeCounts": dict(index.edge_counts or {}),
                "impact": dict(grouped.impact)}

    async def _grouped_children(self, graph_id: str, origin: ChangeOrigin, containment_edge_types,
                                key: str, limit: int, offset: int, viewer: Optional[Viewer]) -> Dict[str, object]:
        """What sits directly in one group of the Changes tree, a page at a time."""
        grouped = await self._grouped(graph_id, origin, containment_edge_types, viewer)
        edges = grouped.edges(grouped.members(key))
        names = await self._end_names(graph_id, origin, grouped.tree.index, edges) if edges else {}
        rows = grouped.children(key, names)
        page = await self._with_values(graph_id, origin, rows[offset:offset + max(0, limit)], viewer)
        return {"entries": page, "total": len(rows)}

    async def _commit_too_large(self, s, graph_id: str, commit_id: str, viewer: Optional[Viewer],
                                window: Optional[ChangeOrigin] = None,
                                ) -> Optional[Tuple[CommitORM, BranchORM, int]]:
        """A commit too large for its tree — ``(commit, branch, at least how many)`` past
        ``DIFF_TREE_MAX_CHANGES`` entities written (a fork's Update from parent counts its
        parent's window too) — else None. The tree reads every payload the commit wrote at both
        ends; a publish of a large import is the whole import. With ``window`` (its
        :meth:`_commit_window`), what is counted is that window of ``main``."""
        commit = await s.get(CommitORM, (graph_id, commit_id))
        if commit is None:
            raise ValueError(f"unknown commit {commit_id}")
        branch = await self._get_branch(s, graph_id, commit.branch_id)
        await self._assert_branch_readable(s, branch, viewer)
        self._require_changes(branch)
        if window is not None:
            changed = await self._window_too_large(s, graph_id, await self._main_branch_id(s, graph_id),
                                                   window.from_seq, window.to_seq)
        else:
            changed = await self._window_too_large(s, graph_id, commit.branch_id,
                                                   commit.commit_seq - 1, commit.commit_seq)
        return None if changed is None else (commit, branch, changed)

    async def _window_too_large(self, s, graph_id: str, branch_id: str, lo: int,
                                hi: int) -> Optional[int]:
        """How many entities ``(lo, hi]`` on a branch touched, when that is past
        ``DIFF_TREE_MAX_CHANGES`` (a fork's window counts its parent's too) — else None. Decided
        by a count capped at the limit, so a small window costs a small count; past it, one exact
        count over the window's rows says how many."""
        cap = config.DIFF_TREE_MAX_CHANGES
        changed = await self._own_change_count(s, graph_id, branch_id, lo, hi, cap)
        parent = await self._parent_window(s, graph_id, branch_id, lo, hi)
        if parent is not None and changed <= cap:
            changed += await self._own_change_count(s, *parent, cap)
        if changed <= cap:
            return None
        return await self._count_changed_in_window(s, graph_id, branch_id, lo, hi)

    async def _augment_containment_skeleton(
        self, s, graph_id, branch_id, changed, after, theirs, merged, cset,
    ):
        """Add the *unchanged* containment skeleton (ancestor nodes + the containment edges linking
        them) of the changed nodes to BOTH ``theirs`` and ``merged`` identically — so ``net_delta``
        still yields exactly the changes, while the hierarchy gets real containers to nest under.
        Shared by the draft and per-commit diff paths so they can't drift. Resolved at branch head
        (containment is stable); mutates ``theirs``/``merged`` in place; no-op when ``cset`` empty."""
        if not cset:
            return
        # A changed relationship's ends, named and placed: their own values where the states lack
        # them, and the containers above them — for saying where each end sits, not as rows. A
        # containment link whose child did not change is shown as a relationship (:func:`_build_diff_hierarchy`).
        ends: set = set()
        for eid in changed:
            for p in (after.get(eid), theirs.get(eid)):
                if not p or not _is_edge_payload(p):
                    continue
                src = p.get("sourceEntityId") or p.get("source_entity_id")
                tgt = p.get("targetEntityId") or p.get("target_entity_id")
                if (p.get("edgeType") or "").upper() not in cset or tgt not in changed:
                    ends |= {x for x in (src, tgt) if x}
        absent = {x for x in ends if x not in changed and merged.get(x) is None and theirs.get(x) is None}
        if absent:
            for eid, p in (await self._current_values(s, graph_id, branch_id, absent)).items():
                if p is not None:
                    theirs[eid] = p
                    merged[eid] = p
        skel_nodes, skel_edges = await self._containment_skeleton(
            s, graph_id, branch_id, changed, after, cset, also=ends - changed)
        for eid, p in {**skel_edges, **skel_nodes}.items():
            if eid not in changed:                 # add only the unchanged structure
                theirs[eid] = p
                merged[eid] = p
        # Label any container referenced by a containment edge but not yet present — e.g. the
        # surviving parent of a deleted subtree (the skeleton walk seeds from live nodes only, so
        # it never reaches it). Bounded: one lookup of the missing parents.
        referenced: set = set()
        for p in theirs.values():
            if p and _is_edge_payload(p) and (p.get("edgeType") or "").upper() in cset:
                src = p.get("sourceEntityId") or p.get("source_entity_id")
                if src:
                    referenced.add(src)
        missing = referenced - merged.keys()
        if missing:
            for eid, p in (await self._current_values(s, graph_id, branch_id, missing)).items():
                if p is not None:
                    theirs[eid] = p
                    merged[eid] = p

    async def _commit_diff_states(self, s, graph_id, commit_id, containment_edge_types, viewer=None):
        """``(merged, theirs)`` for a single commit — exactly the rows it wrote (the
        ``(seq-1, seq]`` window). before/after are resolved with the SAME primitives as
        :meth:`diff_commits` (``_values_at``, a fork's through its parent), so a
        commit's hierarchical summary counts equal the flat ``diff_commits`` tally for every kind
        of commit; the containment skeleton (resolved at branch head) gives the changes their
        containers to nest under."""
        commit = await s.get(CommitORM, (graph_id, commit_id))
        if commit is None:
            raise ValueError(f"unknown commit {commit_id}")
        branch_id, seq = commit.branch_id, commit.commit_seq
        branch = await self._get_branch(s, graph_id, branch_id)
        await self._assert_branch_readable(s, branch, viewer)
        self._require_changes(branch)
        changed = await self._changed_in_window(s, graph_id, branch_id, seq - 1, seq)
        if not changed:
            return {}, {}
        before = await self._values_at(s, graph_id, branch_id, changed, seq - 1)
        after = await self._values_at(s, graph_id, branch_id, changed, seq)
        await self._inherited_before(s, graph_id, branch, changed, before, seq - 1, seq)
        theirs: Dict[str, Optional[dict]] = {eid: before.get(eid) for eid in changed}
        merged: Dict[str, Optional[dict]] = {eid: after.get(eid) for eid in changed}
        cset = {t.upper() for t in (containment_edge_types or [])}
        await self._augment_containment_skeleton(
            s, graph_id, branch_id, changed, after, theirs, merged, cset)
        return merged, theirs

    async def _containment_skeleton(self, s, graph_id, branch_id, changed, changed_after, cset, also=()):
        """Walk UP from the changed *live* nodes (and ``also``: unchanged entities, such as the
        ends of a changed relationship) to their roots via incoming containment edges,
        returning ``({node_eid: payload}, {edge_eid: payload})`` for the unchanged structure
        linking changes to their containers. Bounded by (changed nodes × containment depth)."""
        skel_nodes: Dict[str, dict] = {}
        skel_edges: Dict[str, dict] = {}
        frontier = {
            eid for eid in changed
            if changed_after.get(eid) is not None and not _is_edge_payload(changed_after.get(eid) or {})
        } | set(also)
        seen = set(frontier)
        depth = 0
        while frontier and depth < 64:
            links = await self._incoming_containment_edges(s, graph_id, branch_id, frontier, cset)
            to_fetch: set = set()
            next_frontier: set = set()
            for _child, (edge_eid, parent_eid, edge_p) in links.items():
                skel_edges.setdefault(edge_eid, edge_p)
                if parent_eid not in seen:
                    seen.add(parent_eid)
                    next_frontier.add(parent_eid)
                    if parent_eid not in changed:
                        to_fetch.add(parent_eid)
            if to_fetch:
                vals = await self._current_values(s, graph_id, branch_id, to_fetch)
                for eid, p in vals.items():
                    if p is not None:
                        skel_nodes[eid] = p
            frontier = next_frontier
            depth += 1
        return skel_nodes, skel_edges

    async def _incoming_containment_edges(self, s, graph_id, branch_id, child_ids, cset):
        """Live containment edges whose TARGET is in *child_ids* →
        ``{child_eid: (edge_eid, parent_eid, payload)}`` — the child→parent step of the
        upward walk, bounded by ``|child_ids|`` (≈ one parent each) via ix_ev_target; a fork's
        through its parent (:meth:`_incident_edge_ids`)."""
        if not child_ids:
            return {}
        cand = await self._incident_edge_ids(s, graph_id, branch_id, child_ids, sides=("target",),
                                             edge_types={c.upper() for c in cset})
        vals = await self._current_values(s, graph_id, branch_id, cand)
        out: Dict[str, Tuple[str, str, dict]] = {}
        child_set = set(child_ids)
        for eid, p in vals.items():
            if p is None or not _is_edge_payload(p):
                continue
            if (p.get("edgeType") or "").upper() not in cset:
                continue
            src = p.get("sourceEntityId") or p.get("source_entity_id")
            tgt = p.get("targetEntityId") or p.get("target_entity_id")
            if src and tgt and tgt in child_set:
                out[tgt] = (eid, src, p)
        return out

    async def get_graph(self, graph_id: str) -> Optional[Dict[str, object]]:
        """Graph metadata (or ``None``) — also the API's tenant-isolation guard.

        Soft-deleted graphs are invisible here, as in :meth:`get_graph_by_data_source`: a graph
        in the trash, or being purged, is no graph to any route."""
        async with self._session() as s:
            g = await s.get(GraphORM, graph_id)
            return None if g is None or g.deleted_at is not None else self._graph_meta(g)

    async def get_graph_by_data_source(self, data_source_id: str) -> Optional[Dict[str, object]]:
        """Reverse lookup: the versioned graph backing a data source (1:1 via the
        ``uq_graphs_data_source`` unique constraint), or ``None``.

        Soft-deleted graphs are invisible here. A graph awaiting purge is being dismantled row by
        row; anything that resolved it would be reading a graph that is half gone."""
        async with self._session() as s:
            g = (await s.execute(
                select(GraphORM).where(GraphORM.data_source_id == data_source_id,
                                       GraphORM.deleted_at.is_(None))
            )).scalar_one_or_none()
            return None if g is None else self._graph_meta(g)

    async def move_graph_workspace(self, data_source_id: str, new_workspace_id: str, *,
                                   from_workspace_id: str, refuse_failed_enable: bool = True,
                                   refuse_active_jobs: bool = True,
                                   tombstone_by: Optional[str] = None) -> List[str]:
        """Re-home a data source's versioned graph, and every fork of it, from
        ``from_workspace_id`` into ``new_workspace_id`` — the graphver half of moving the data
        source. Returns the moved graph ids, root first; ``[]`` when the source is not versioned.

        Each graph is locked before its forks are read: a fork is created under its graph's
        lock, and a job under its move lock (:meth:`_lock_move`), in the workspace it reads
        there, so none appears unseen or in the old workspace. A graph found already in
        ``new_workspace_id`` moves again (a retry that finishes a move); one in any other
        workspace was moved by another request (:class:`GraphMoved`). Nothing moves while any of
        them has a pending or running job (:class:`JobActive`), because a job runs in the
        workspace it was queued in; the finished ones move with their graph, so lookups scoped by
        workspace still find them. ``refuse_active_jobs=False`` waives that, for putting the graph
        back after its source failed to commit: the source never left, so its graph, and any job
        started on it meanwhile, belong where it is.

        Open drafts and review requests move with their graph: each graph row is held FOR UPDATE
        first, so one being opened, a restore or a trash in flight finishes and moves along.
        Taking the graph out of ``from_workspace_id`` is refused (:class:`MoveBlocked`) while an
        enable that failed waits to be resumed or cancelled where it was started.
        ``refuse_failed_enable=False`` waives that — putting the graph back after its source
        failed to commit, and the reaper re-filing a graph whose source already lives elsewhere —
        and ``tombstone_by`` also trashes a still-live graph, as that actor, in this transaction
        (after its lifecycle key, as the trash takes it)."""
        async with self._session() as s:
            root = await s.scalar(
                select(GraphORM.id).where(GraphORM.data_source_id == data_source_id))
            if root is None:
                return []
            if tombstone_by:
                await self._lock_lifecycle(s, root)
            ids, todo = [], [root]
            while todo:
                gid = todo.pop(0)
                await self._lock_graph(s, gid)
                await self._lock_move(s, gid)
                if gid == root:
                    at = await s.scalar(select(GraphORM.workspace_id).where(GraphORM.id == root))
                    if at not in (from_workspace_id, new_workspace_id):
                        raise GraphMoved(root)
                ids.append(gid)
                todo += sorted((await s.execute(select(GraphORM.id).where(
                    GraphORM.fork_parent_graph_id == gid))).scalars().all())
            active = None if not refuse_active_jobs else await s.scalar(select(JobORM.id).where(
                JobORM.graph_id.in_(ids), JobORM.status.in_(("pending", "running"))).limit(1))
            if active is not None:
                raise JobActive(active, "Version control is busy with this data source — turning "
                                        "it on, an import, an export or a publish. Try again once "
                                        "that finishes.")
            for gid in ids:         # parent before child: what is opening on one finishes first
                await self._bounded_lock(s, select(GraphORM.id).where(GraphORM.id == gid)
                                         .with_for_update(), f"graph {gid}")
            if (refuse_failed_enable and at == from_workspace_id and await s.scalar(
                    select(JobORM.id).where(*bootstrap_unfinished(root)).limit(1)) is not None):
                raise MoveBlocked("Turning on version control for this data source didn't "
                                  "finish. Resume or cancel it first.")
            await s.execute(update(GraphORM).where(GraphORM.id.in_(ids))
                            .values(workspace_id=new_workspace_id))
            await s.execute(update(JobORM).where(JobORM.graph_id.in_(ids))
                            .values(workspace_id=new_workspace_id))
            if tombstone_by:
                await s.execute(update(GraphORM).where(GraphORM.id == root,
                                                       GraphORM.deleted_at.is_(None))
                                .values(deleted_at=_now(), deleted_by=tombstone_by))
            return ids

    async def projection_placements(self, graph_ids: Sequence[str]) -> Dict[str, Dict[str, object]]:
        """Where each live graph projects, for the placement routes: its workspace (their gate),
        data source, and the FalkorDB key and provider from ``projection_state`` — the key the
        projector writes, which for a fork or a blank model is not its data source's
        ``graph_name``. Soft-deleted and unknown ids are absent; one query."""
        if not graph_ids:
            return {}
        async with self._session() as s:
            rows = (await s.execute(
                select(GraphORM.id, GraphORM.workspace_id, GraphORM.data_source_id,
                       ProjectionStateORM.falkor_graph_name, ProjectionStateORM.falkor_provider)
                .outerjoin(ProjectionStateORM, ProjectionStateORM.graph_id == GraphORM.id)
                .where(GraphORM.id.in_(list(graph_ids)), GraphORM.deleted_at.is_(None))
            )).all()
        return {r.id: {"workspace_id": r.workspace_id, "data_source_id": r.data_source_id,
                       "falkor_graph_name": r.falkor_graph_name, "falkor_provider": r.falkor_provider}
                for r in rows}

    async def main_heads(
        self, *, workspace_id: str, data_source_ids: Sequence[str],
    ) -> Dict[str, Dict[str, object]]:
        """``{data_source_id: {graph_id, kind, main_head_commit_seq, main_head_commit_id,
        main_head_committed_at}}`` for each of ``data_source_ids`` whose version control is on in
        ``workspace_id``: a live graph there (the tenancy rule :meth:`resolve_graph` applies) whose
        "enable version control" job, if it had one, finished. A source that is absent is not
        versioned here.

        While version control is still being turned on the graph is left out: until the job
        finishes the graph isn't one yet, and a cancelled enable deletes it — the next enable
        makes a new graph id — so nothing that might vanish is handed out. Three indexed reads
        per ``_HEADS_PER_READ`` sources: the graphs with their ``main``, any unfinished enable
        among them, and the head commits."""
        ids = list(data_source_ids)
        if not ids:
            return {}
        out: Dict[str, Dict[str, object]] = {}
        async with self._session() as s:
            for chunk in _chunks(ids, _HEADS_PER_READ):
                out.update(await self._main_heads(s, workspace_id, chunk))
        return out

    async def _main_heads(self, s, workspace_id: str, ids: List[str]) -> Dict[str, Dict[str, object]]:
        graphs = (await s.execute(
            select(GraphORM.id, GraphORM.data_source_id, GraphORM.kind,
                   GraphORM.main_head_commit_seq, BranchORM.id)
            .join(BranchORM, (BranchORM.graph_id == GraphORM.id) & (BranchORM.kind == "main"))
            .where(GraphORM.data_source_id.in_(ids), GraphORM.workspace_id == workspace_id,
                   GraphORM.deleted_at.is_(None))
        )).all()
        if not graphs:
            return {}
        enabling = set((await s.execute(
            select(JobORM.graph_id).where(
                JobORM.job_type == "bootstrap", JobORM.graph_id.in_([g[0] for g in graphs]),
                JobORM.status.in_(_UNFINISHED_ENABLEMENT))
        )).scalars())
        live = [g for g in graphs if g[0] not in enabling]
        heads: Dict[str, Tuple[str, str]] = {}
        if live:
            heads = {gid: (cid, at) for gid, cid, at in (await s.execute(
                select(CommitORM.graph_id, CommitORM.id, CommitORM.created_at).where(
                    CommitORM.graph_id.in_([g[0] for g in live]),      # partition pruning
                    tuple_(CommitORM.graph_id, CommitORM.branch_id, CommitORM.commit_seq).in_(
                        [(gid, main, seq) for gid, _ds, _kind, seq, main in live]))
            )).all()}
        return {
            ds: {"graph_id": gid, "kind": kind, "main_head_commit_seq": int(seq),
                 "main_head_commit_id": heads.get(gid, (None, None))[0],
                 "main_head_committed_at": heads.get(gid, (None, None))[1]}
            for gid, ds, kind, seq, _main in live
        }

    @staticmethod
    def _draft_ref(b: BranchORM) -> dict:
        return {"branch_id": b.id, "head_commit_id": b.head_commit_id,
                "base_commit_seq": b.base_commit_seq,
                "originating_view_id": b.originating_view_id}

    async def resolve_graph(
        self, *, data_source_id: str, actor: str, workspace_id: Optional[str] = None,
        open_draft_if_absent: bool = True, originating_view_id: Optional[str] = None,
        draft_visibility: str = "private",
    ) -> Optional[Dict[str, object]]:
        """Resolve a data source to its versioned graph plus the caller's editing
        draft — the UI's boot lookup. Returns the graph's ``main`` head, its lifecycle state and
        rev, and the actor's newest open draft (opening one when absent if requested), or ``None``
        when no versioned graph backs the data source (optionally scoped to a
        workspace for tenant isolation)."""
        async with self._session() as s:
            g = (await s.execute(
                select(GraphORM).where(GraphORM.data_source_id == data_source_id,
                                       GraphORM.deleted_at.is_(None))   # purge in flight => gone
            )).scalar_one_or_none()
            if g is None or (workspace_id is not None and g.workspace_id != workspace_id):
                return None
            graph_id, main_head, graph_kind = g.id, g.main_head_commit_seq, g.kind
            lifecycle_state, lifecycle_rev = g.lifecycle_state, g.lifecycle_rev
            main_id = await self._main_branch_id(s, graph_id)
            draft_q = select(BranchORM).where(
                BranchORM.graph_id == graph_id, BranchORM.owner == actor,
                BranchORM.kind == "draft", BranchORM.status == "open",
            ).order_by(BranchORM.created_at.desc())
            if originating_view_id is None:
                # Legacy/no-view caller: the owner's most-recent open draft (unchanged).
                draft = (await s.execute(draft_q)).scalars().first()
            else:
                # Branch-per-view: a draft is isolated per (data source, owner, view).
                # Prefer THIS view's own (most-recent) draft; else claim a not-yet-attributed
                # (originating_view_id IS NULL) legacy draft for this view; else this view has
                # no draft (only OTHER views' drafts exist) and one is opened below if requested.
                drafts = (await s.execute(draft_q)).scalars().all()
                draft = next(
                    (d for d in drafts if d.originating_view_id == originating_view_id), None)
                if draft is None:
                    # Claim-if-null: a draft opened before view tracking (or from a path that
                    # couldn't name its view) adopts the caller's view — but ONLY on a
                    # write-intent resolve (open_draft_if_absent); a plain read must not
                    # write-on-read (two concurrent reads from different views could
                    # otherwise race to claim the same null draft). A read still SEES the
                    # null draft (the view shows it) without mutating it; an already-
                    # attributed draft is never re-assigned.
                    draft = next((d for d in drafts if d.originating_view_id is None), None)
                    if draft is not None and open_draft_if_absent:
                        draft.originating_view_id = originating_view_id
            my_draft = self._draft_ref(draft) if draft is not None else None
        if my_draft is None and open_draft_if_absent:
            branch_id = await self.open_draft(
                graph_id=graph_id, owner=actor, originating_view_id=originating_view_id,
                visibility=draft_visibility)
            async with self._session() as s:
                my_draft = self._draft_ref(await s.get(BranchORM, branch_id))
        return {
            "graph_id": graph_id, "main_branch_id": main_id,
            "main_head_commit_seq": main_head, "my_draft": my_draft,
            "kind": graph_kind, "lifecycle_state": lifecycle_state, "lifecycle_rev": lifecycle_rev,
        }

    async def list_branches(
        self, *, graph_id: str, limit: int = 100, cursor: Optional[str] = None,
        status: Sequence[str] = ("open", "publishing"),
        viewer: Optional[Viewer] = None, originating_view_id: Optional[str] = None,
        scope: str = "all", visibility: Optional[str] = None,
    ) -> Tuple[List[dict], Optional[str]]:
        """A page of a graph's branches (``main`` + drafts/forks) and the cursor of the next page
        (``None`` on the last). ``main`` comes first, then drafts newest first. Graph-keyed by
        DEFAULT (every view's branches, the Data-Source rollup); ``originating_view_id`` narrows
        to that view's own branches (``main`` carries no view, so it drops out). ``status`` keeps
        those statuses (``"all"`` keeps every one). A ``viewer`` gets only the branches
        :meth:`_branch_readable` lets them read, filtered here in SQL before the LIMIT so others'
        private drafts can't crowd theirs off a page. ``scope`` narrows that to the viewer's own
        drafts (``mine``), the drafts shared with them as a member (``shared``) or the public ones
        (``public``), and ``visibility`` to one level; either leaves ``main`` out. With a ``viewer``
        each row carries ``my_role``: theirs on it, as :meth:`my_branch_role` answers (``None`` on
        ``main``), and ``access``: what they may do with it (:meth:`_access`), so a client offers
        changes only on the drafts that take them. ``ValueError`` on a malformed cursor.
        Every page but the last is full. The viewer's teams are ``viewer.groups`` when given, else
        looked up only when a team's row could decide."""
        rank = case((BranchORM.kind == "main", 0), else_=1)       # main first
        stmt = select(BranchORM).where(BranchORM.graph_id == graph_id)
        if originating_view_id is not None:
            stmt = stmt.where(BranchORM.originating_view_id == originating_view_id)
        if "all" not in status:
            stmt = stmt.where(BranchORM.status.in_(status))
        if cursor is not None:
            after_rank, after_at, after_id = cursor.split("|", 2)
            stmt = stmt.where(or_(
                rank > int(after_rank),
                and_(rank == int(after_rank),
                     tuple_(BranchORM.created_at, BranchORM.id) < tuple_(after_at, after_id))))
        async with self._session() as s:
            groups = None
            if viewer is not None:
                groups = await self._viewer_groups(s, viewer, graph_id=graph_id)
                stmt = stmt.where(or_(BranchORM.kind == "main",
                                      self._readable_draft_clause(viewer, groups, graph_id=graph_id)))
            if scope != "all" or visibility is not None:
                stmt = stmt.where(BranchORM.kind != "main")
            if visibility is not None:
                stmt = stmt.where(BranchORM.visibility == visibility)
            if scope == "public":
                stmt = stmt.where(BranchORM.visibility == "public")
            elif scope in ("mine", "shared") and viewer is not None:
                if scope == "mine":
                    stmt = stmt.where(BranchORM.owner == viewer.actor)
                else:
                    stmt = stmt.where(BranchORM.owner != viewer.actor, BranchORM.is_shared,
                                      BranchORM.id.in_(select(BranchMemberORM.branch_id).where(
                                          self._member_of(viewer, groups))))
            rows = (await s.execute(
                stmt.order_by(rank, BranchORM.created_at.desc(), BranchORM.id.desc()).limit(limit + 1)
            )).scalars().all()
            out = [self._branch_meta(b) for b in rows[:limit]]
            if viewer is not None:
                roles = await self._my_roles(s, rows[:limit], viewer.actor, groups)
                for b, m in zip(rows[:limit], out):
                    m["my_role"] = roles.get(m["branch_id"])
                    m["access"] = self._access(b, m["my_role"], viewer)
        nxt = None
        if len(rows) > limit:
            last = rows[limit - 1]
            nxt = f"{0 if last.kind == 'main' else 1}|{last.created_at}|{last.id}"
        return out, nxt

    async def get_branch(self, *, graph_id: str, branch_id: str, viewer: "Viewer") -> dict:
        """One branch as the list shows it, with ``my_role`` and ``access``. ``ValueError`` when
        it isn't one of the graph's branches, :class:`DraftNotReadable` when ``viewer`` may not
        read it."""
        async with self._session() as s:
            branch = await self._get_branch(s, graph_id, branch_id)
            await self._assert_branch_readable(s, branch, viewer)
            meta = self._branch_meta(branch)
            groups = await self._viewer_groups(s, viewer, graph_id=graph_id)
            meta["my_role"] = (await self._my_roles(s, [branch], viewer.actor, groups)).get(branch.id)
            meta["access"] = self._access(branch, meta["my_role"], viewer)
            meta["contributors"] = await self._contributors(s, graph_id, branch_id)
            return meta

    @staticmethod
    async def _my_roles(s, branches: Sequence[BranchORM], actor: str,
                        groups: Optional[set] = None) -> Dict[str, str]:
        """*actor*'s role on each of *branches* that gives one — :meth:`_branch_role` for a page,
        in one query for the shared drafts' member rows. The actor's groups are ``groups`` when
        already loaded, else looked up once, and only when a group row could raise a role; when that
        lookup fails a row keeps its user role, so a groups outage never takes the whole list down."""
        roles = {b.id: "owner" for b in branches if b.kind != "main" and b.owner == actor}
        shared = [b.id for b in branches if b.is_shared and b.id not in roles]
        if not shared:
            return roles
        rows = (await s.execute(select(BranchMemberORM).where(
            BranchMemberORM.branch_id.in_(shared)))).scalars().all()
        for bid in shared:
            mine = [r for r in rows if r.branch_id == bid]
            best = max((r.role for r in mine if r.subject_type == "user" and r.subject_id == actor),
                       key=ROLE_RANK.__getitem__, default=None)
            higher = [r for r in mine if r.subject_type == "group"
                      and ROLE_RANK[r.role] > ROLE_RANK.get(best, 0)]
            if higher:
                if groups is None:
                    try:
                        groups = set(await _load_actor_groups(actor))
                    except GroupsUnavailable:
                        groups = set()
                best = max([r.role for r in higher if r.subject_id in groups] + ([best] if best else []),
                           key=ROLE_RANK.__getitem__, default=None)
            if best:
                roles[bid] = best
        return roles

    async def get_pr(self, pr_id: str) -> Optional[dict]:
        async with self._session() as s:
            pr = await s.get(MergeRequestORM, pr_id)
            if pr is None:
                return None
            meta = await self._pr_meta(s, pr)
            # Enrich with the SOURCE branch's owner so the review drawer can show who owns the
            # draft (one PK lookup; the lists name the draft, and give its note, in one read a page).
            src = await s.get(BranchORM, pr.source_branch_id) if pr.source_branch_id else None
            if src is not None:
                meta["source_branch_owner"] = src.owner
                meta["source_branch_name"] = src.name
                meta["source_branch_note"] = src.description
                meta["originating_view_id"] = src.originating_view_id   # for "back to the view" nav
            # A merged draft review's commit on main, by seq: what its change list pages through
            # (main between seq - 1 and seq) when it is too large for one diff, its draft's own
            # rows removed or not.
            squash = await self._review_squash(s, pr)
            meta["resulting_commit_seq"] = squash.commit_seq if squash is not None else None
            return meta

    @staticmethod
    def _pulls_filtered(stmt, *, target_graph_id, data_source_id, originating_view_id,
                        status, active_only, viewer=None, groups=None):
        """Apply the optional PR scope filters shared by :meth:`list_pulls`/:meth:`count_pulls`.
        ``data_source_id`` joins the target graph (all PRs on a data source & its views);
        ``originating_view_id`` joins the source branch (PRs raised from one view) — both stay
        within the versioning store, so the join is local. ``active_only`` drops the terminal
        (merged/closed) PRs — the "still needs attention" set the indicator counts. ``status``
        "open" means the same set (a PR is stored as mergeable/conflicts/approved, never plain
        "open"); any other ``status`` is an exact match. A ``viewer`` sees the PRs they authored or
        review, a draft's review when they may read the draft (``groups``: their teams, as
        :meth:`_viewer_groups` loads them), and, when they manage, a fork's PR."""
        if data_source_id is not None:
            stmt = stmt.join(GraphORM, GraphORM.id == MergeRequestORM.target_graph_id).where(
                GraphORM.data_source_id == data_source_id)
        if target_graph_id is not None:
            stmt = stmt.where(MergeRequestORM.target_graph_id == target_graph_id)
        if originating_view_id is not None:
            stmt = stmt.join(BranchORM, BranchORM.id == MergeRequestORM.source_branch_id).where(
                BranchORM.originating_view_id == originating_view_id)
        if status == "open":
            active_only = True
        elif status is not None:
            stmt = stmt.where(MergeRequestORM.status == status)
        if active_only:
            stmt = stmt.where(MergeRequestORM.status.notin_(_TERMINAL_PR_STATUS))
        if viewer is not None:
            draft_mr = MergeRequestORM.source_graph_id == MergeRequestORM.target_graph_id
            seen = [MergeRequestORM.actor == viewer.actor,
                    MergeRequestORM.reviewers.contains([viewer.actor]),
                    *GraphVersioningService._asked_as_group(groups or ()),
                    and_(draft_mr, MergeRequestORM.source_branch_id.in_(
                        select(BranchORM.id).where(
                            GraphVersioningService._readable_draft_clause(viewer, groups))))]
            if viewer.can_manage:
                seen.append(or_(MergeRequestORM.source_graph_id.is_(None), ~draft_mr))
            stmt = stmt.where(or_(*seen))
        return stmt

    async def list_pulls(
        self, *, target_graph_id: Optional[str] = None, data_source_id: Optional[str] = None,
        originating_view_id: Optional[str] = None, status: Optional[str] = None,
        active_only: bool = False, limit: int = 100, offset: int = 0,
        viewer: Optional[Viewer] = None,
    ) -> List[dict]:
        """PRs in scope, newest first. Scope is any combination of: a target graph's ``main``
        (the base owner's review queue), a data source (every view's PRs against it), or a
        single originating view — optionally narrowed to one ``status`` or to ``active_only``
        (not merged/closed). A ``viewer`` sees the PRs :meth:`_pulls_filtered` lets them."""
        async with self._session() as s:
            stmt = self._pulls_filtered(
                select(MergeRequestORM), target_graph_id=target_graph_id,
                data_source_id=data_source_id, originating_view_id=originating_view_id,
                status=status, active_only=active_only, viewer=viewer,
                groups=await self._viewer_groups(s, viewer) if viewer is not None else None,
            ).order_by(MergeRequestORM.created_at.desc()).limit(limit).offset(offset)
            rows = (await s.execute(stmt)).scalars().all()
            ids = [pr.id for pr in rows]
            requests, events = await self._review_rows(s, ids)
            threads = await self._open_threads(s, ids)
            return await self._name_drafts(s, [
                await self._pr_meta(s, pr, rows=(requests[pr.id], events[pr.id]), threads=threads)
                for pr in rows])

    async def count_pulls(
        self, *, target_graph_id: Optional[str] = None, data_source_id: Optional[str] = None,
        originating_view_id: Optional[str] = None, status: Optional[str] = None,
        active_only: bool = False, viewer: Optional[Viewer] = None,
    ) -> int:
        """Count PRs matching the same scope filters as :meth:`list_pulls` — for the view's
        PR indicator (active PRs from this view vs on its whole data source)."""
        async with self._session() as s:
            stmt = self._pulls_filtered(
                select(func.count(MergeRequestORM.id)), target_graph_id=target_graph_id,
                data_source_id=data_source_id, originating_view_id=originating_view_id,
                status=status, active_only=active_only, viewer=viewer,
                groups=await self._viewer_groups(s, viewer) if viewer is not None else None,
            )
            return int((await s.execute(stmt)).scalar_one())

    @staticmethod
    def _graph_meta(g: GraphORM) -> Dict[str, object]:
        return {
            "graph_id": g.id, "workspace_id": g.workspace_id, "tenant_id": g.tenant_id,
            "data_source_id": g.data_source_id,
            "kind": g.kind, "base_ontology_id": g.base_ontology_id,
            "fork_parent_graph_id": g.fork_parent_graph_id,
            "fork_base_commit_seq": g.fork_base_commit_seq,
            "main_head_commit_seq": g.main_head_commit_seq,
            "created_by": g.created_by, "created_at": g.created_at,
            "deleted_at": g.deleted_at,
        }

    @staticmethod
    def _branch_meta(b: BranchORM) -> dict:
        # ``is_shared`` for clients that predate levels: someone besides its owner reads it (a
        # public draft, or one with members), as it meant before.
        return {
            "branch_id": b.id, "kind": b.kind, "name": b.name, "description": b.description,
            "owner": b.owner, "is_shared": b.is_shared or (b.kind != "main" and b.visibility == "public"),
            "visibility": b.visibility,
            "status": b.status, "base_commit_seq": b.base_commit_seq,
            "head_commit_id": b.head_commit_id, "originating_view_id": b.originating_view_id,
            "created_by": b.created_by, "created_at": b.created_at, "updated_at": b.updated_at,
            "pruned_at": b.pruned_at,
        }

    async def branch_freshness(self, *, graph_id: str, branch_id: str,
                               since_seq: Optional[int] = None,
                               viewer: Optional["Viewer"] = None) -> Dict[str, object]:
        """O(1) collaboration signal: has ``main`` advanced under this draft since it branched?
        Compares the draft's branch point (``base_commit_seq``) to the graph's CURRENT main head
        (which bumps in the same transaction as any publish/merge, so this is live). Deliberately
        cheap — just two PK reads and an int compare — so a client can poll it frequently while
        editing; the expensive 3-way merge / conflict detection runs only when the user actually
        pulls or publishes. ``main`` (and a fork's own main) is never behind itself.

        Also the branch's own head (``head_commit_seq``, its latest commit's seq on it) and level.
        With ``since_seq`` (the head a client last saw), what others committed to it since:
        ``saved_since`` {commits, changes, by (most commits first, then the latest), capped} —
        ``viewer``'s own commits aside, and of others' only the newest ``_SAVED_SINCE_SCAN``. With
        ``viewer``, what they may do with it (``access``), so a write lost to a change of level
        shows on the next poll. For a draft, where its canvas reads go (``reads_from``)."""
        async with self._session() as s:
            graph = await s.get(GraphORM, graph_id)
            branch = await s.get(BranchORM, branch_id)
            if graph is None or branch is None or branch.graph_id != graph_id:
                raise ValueError("unknown graph/branch")
            main_head = graph.main_head_commit_seq or 0
            base = branch.base_commit_seq or 0
            behind_by = 0 if branch.kind == "main" else max(0, main_head - base)
            main_id = await self._main_branch_id(s, graph_id)
            people = (await self._people_since(s, graph_id, main_id, base, main_head)) if behind_by else 0
            # Why the draft must pull before it lands (_pull_needed), so the client can say so before
            # anyone presses Publish. Behind automation alone, whether it touched what the draft
            # changes is read only for a draft small enough to read on every poll; a bigger one
            # finds out when it publishes (``reason: overlap``).
            reason = PULL_PEOPLE if people else None
            if behind_by and not people and \
                    await self._change_count(s, graph_id, branch_id, _FRESHNESS_OVERLAP_MAX) <= _FRESHNESS_OVERLAP_MAX:
                reason = await self._pull_needed(s, graph_id, main_id, branch, main_head)
            out = {
                "behind": behind_by > 0,
                "behind_by": behind_by,
                "behind_by_people": people,
                "pull_required": reason is not None,
                "pull_reason": reason,
                "main_head_commit_seq": main_head,
                "base_commit_seq": base,
                "status": branch.status,      # a closed draft says so without listing every draft
                "head_commit_seq": int(await s.scalar(
                    select(func.coalesce(func.max(CommitORM.commit_seq), 0)).where(
                        CommitORM.graph_id == graph_id, CommitORM.branch_id == branch_id))),
                "visibility": branch.visibility,
                "saved_since": None,
                "access": None,
            }
            if since_seq is not None:
                others = [CommitORM.graph_id == graph_id, CommitORM.branch_id == branch_id,
                          CommitORM.commit_seq > since_seq]
                if viewer is not None:
                    others.append(CommitORM.actor != viewer.actor)
                rows = (await s.execute(
                    select(CommitORM.actor, CommitORM.stats, CommitORM.commit_seq).where(*others)
                    .order_by(CommitORM.commit_seq.desc()).limit(_SAVED_SINCE_SCAN + 1))).all()
                capped = len(rows) > _SAVED_SINCE_SCAN
                rows = rows[:_SAVED_SINCE_SCAN]
                out["saved_since"] = {
                    "commits": len(rows),
                    "changes": sum(sum((stats or {}).get(op, 0) for op in ("create", "update", "delete"))
                                   for _actor, stats, _seq in rows),
                    "by": _most_commits_first((actor, seq) for actor, _stats, seq in rows if actor),
                    "capped": capped,
                }
            if viewer is not None:
                groups = await self._viewer_groups(s, viewer, graph_id=graph_id)
                role = (await self._my_roles(s, [branch], viewer.actor, groups)).get(branch.id)
                out["access"] = self._access(branch, role, viewer)
            draft = branch.kind != "main"
        # Where the draft's canvas reads go, as its reads decide it (:meth:`draft_reads_from`). Kept
        # per the draft's version: a poll counts again only once the draft or main has moved.
        out["reads_from"] = await self.draft_reads_from(
            graph_id=graph_id, branch_id=branch_id,
            version=await self.overlay_version(graph_id=graph_id, branch_id=branch_id),
        ) if draft else None
        return out

    async def draft_people(self, *, graph_id: str, branch_id: str, limit: int = 200) -> dict:
        """Who to tell what became of a draft: its ``people`` — its owner, its members (people; a
        team's members aren't listed one by one) and whoever committed to it, the most active first,
        ``limit`` at most — and which of them may read it now (``readers``): on a private draft its
        owner, its members (teams included) and the people on its review. With its ``name`` and
        the view it was opened from, to say which draft it is and where."""
        async with self._session() as s:
            branch = await self._get_branch(s, graph_id, branch_id)
            people = [branch.owner] if branch.owner else []
            if branch.is_shared:
                people += list((await s.execute(select(BranchMemberORM.subject_id).where(
                    BranchMemberORM.branch_id == branch_id,
                    BranchMemberORM.subject_type == "user"))).scalars())
            people += await self._contributors(s, graph_id, branch_id, limit=limit)
            people = list(dict.fromkeys(people))[:limit]
            readers = [who for who in people
                       if await self._branch_readable(s, branch, Viewer(actor=who, can_read=True))]
            return {"name": branch.name, "originating_view_id": branch.originating_view_id,
                    "people": people, "readers": readers}

    async def _contributors(self, s, graph_id: str, branch_id: str, limit: int = 50) -> List[str]:
        """Who committed to a branch, most commits first, then the latest: ``limit`` of them."""
        rows = (await s.execute(
            select(CommitORM.actor, func.count(), func.max(CommitORM.commit_seq))
            .where(CommitORM.graph_id == graph_id, CommitORM.branch_id == branch_id,
                   CommitORM.actor.isnot(None))
            .group_by(CommitORM.actor)
            .order_by(func.count().desc(), func.max(CommitORM.commit_seq).desc())
            .limit(limit))).all()
        return [actor for actor, _n, _latest in rows]

    async def _pr_meta(self, s, pr: MergeRequestORM, rows: Optional[Tuple[List[dict], List[dict]]] = None,
                       threads: Optional[Dict[str, int]] = None) -> dict:
        # A draft MR is "behind" when its base lags the target graph's main head; the FE gates
        # Merge on this so reviewers pull latest first. A fork's PR waits on its fork's Update
        # from parent instead (ForkNotUpToDate at merge; the fork's listing says how far behind it
        # is), not on a Pull latest, so behind stays null for it. (``s.get`` is identity-mapped, so
        # listing many PRs on one graph doesn't re-query the head.)
        #
        # Read the base from the LIVE source branch, never from ``pr.base_commit_seq``: that column
        # is frozen at PR-creation time, but ``rebase_draft`` advances the BRANCH's base and does
        # not touch the PR row. Reading the frozen value made a pulled draft report behind forever
        # — and since the FE swaps Merge for "Pull latest" on that flag, the PR could never be
        # merged (re-pulling short-circuits as already_up_to_date). This now mirrors the gate
        # merge_mr actually enforces (it reads draft.base_commit_seq), so UI and server agree.
        behind = behind_by = people = None
        src = await s.get(BranchORM, pr.source_branch_id)
        if self._is_draft_mr(pr):
            graph = await s.get(GraphORM, pr.target_graph_id)
            base = (src.base_commit_seq if src else pr.base_commit_seq) or 0
            head = graph.main_head_commit_seq if graph else 0
            behind_by = max(0, head - base)
            behind = behind_by > 0
            # Merge waits on a pull only for people's commits (_pull_needed); see branch_freshness.
            people = (await self._people_since(s, pr.target_graph_id, await self._main_branch_id(
                s, pr.target_graph_id), base, head)) if behind else 0
        # A live PR shows only the approvals that still hold, so a reviewer whose approval went
        # stale is asked again, and the PR is no longer shown as approved. ``stale`` names them.
        # Judged here under the built-in rule (everyone asked); the route applies the data source's
        # own (``_review_out``). ``rows``/``threads``: read already, for a list of reviews.
        requests, events = rows if rows is not None else (lambda r: (r[0][pr.id], r[1][pr.id]))(
            await self._review_rows(s, [pr.id]))
        st = await self._standing(s, pr, requests, events)
        live = pr.status not in ("merged", "closed")
        verdict = review_state.apply_rule(st.reviewers, len(st.standing), ReviewRule())
        status = review_state.shown_status(pr.status, verdict["status"]) if live else pr.status
        approval_status = verdict["status"] if live else pr.approval_status
        approved_by = (st.standing if live else list(st.approvals)) if st.approvals else None
        stale = st.stale if live else []
        held = st.holding if self._is_draft_mr(pr) else []
        open_threads = (threads if threads is not None else await self._open_threads(s, [pr.id])).get(pr.id, 0)
        return {
            "pr_id": pr.id, "graph_id": pr.graph_id, "source_graph_id": pr.source_graph_id,
            "source_branch_id": pr.source_branch_id,
            # The source's head now: what an approval is of (``approve_pr``'s expected head).
            "head_commit_id": src.head_commit_id if src else None,
            "target_graph_id": pr.target_graph_id, "target_branch": pr.target_branch,
            "base_commit_seq": pr.base_commit_seq, "status": status,
            "behind": behind, "behind_by": behind_by,
            "behind_by_people": people, "pull_required": None if people is None else people > 0,
            "title": pr.title, "description": pr.description,
            "conflicts": pr.conflicts, "resulting_commit_id": pr.resulting_commit_id,
            "reviewers": pr.reviewers, "approved_by": approved_by, "stale_approved_by": stale,
            "approval_status": approval_status, "checks_status": pr.checks_status,
            # The latest request for changes that still holds (the draft has not changed since).
            "changes_requested": ({k: held[0][k] for k in ("by", "at", "reason", "headCommitId", "headSeq")}
                                  if held else None),
            # Who is asked and where each stands, every request for changes, and open threads.
            "review": {
                "requiredApprovals": 0,
                "approvals": {k: verdict[k] for k in ("required", "have", "satisfied")},
                "reviewers": [{k: r[k] for k in ("type", "id", "state", "by", "at", "requestedAt")}
                              for r in st.reviewers],
                "changeRequests": [{k: r[k] for k in ("by", "at", "reason", "holds")} for r in st.change_requests],
                # Each person's latest review, and whether it is of the draft as it is now.
                "reviews": [{"by": a, "verdict": r["verdict"], "at": r["at"], "current": st.current(a)}
                            for a, r in st.reviewed.items()],
                "threads": {"open": open_threads, "holdMerge": False},
            },
            "actor": pr.actor, "created_at": pr.created_at, "updated_at": pr.updated_at,
            "merged_at": pr.merged_at, "merged_by": pr.merged_by, "merged_via": pr.merged_via,
            "closed_at": pr.closed_at, "closed_by": pr.closed_by,
        }

    # ------------------------------------------------------------------ #
    # Internal helpers                                                    #
    # ------------------------------------------------------------------ #
    async def _main_branch_id(self, s, graph_id: str) -> str:
        return (
            await s.execute(
                select(BranchORM.id).where(
                    BranchORM.graph_id == graph_id, BranchORM.kind == "main"
                )
            )
        ).scalar_one()

    async def _get_branch(self, s, graph_id: str, branch_id: str) -> BranchORM:
        b = await s.get(BranchORM, branch_id)
        if b is None or b.graph_id != graph_id:
            raise ValueError("unknown branch")
        return b

    async def _branch_role(self, s, branch: BranchORM, actor: str, groups: Sequence[str] = (),
                           need: Optional[str] = None):
        """Effective role of *actor* on *branch*: the owner is an implicit
        maintainer; on a private draft nobody else has one (member rows left on it
        grant nothing); otherwise the highest role from matching user/group members.
        The actor's groups are ``groups`` when given, else looked up
        (:func:`_load_actor_groups`) only when a group row could decide the answer:
        one that ranks above the actor's own row and meets ``need``."""
        if branch.owner == actor:
            return "maintainer"
        if not branch.is_shared:
            return None
        rows = (await s.execute(select(BranchMemberORM).where(
            BranchMemberORM.branch_id == branch.id
        ))).scalars().all()
        best = None
        for r in rows:
            if r.subject_type == "user" and r.subject_id == actor:
                if best is None or ROLE_RANK[r.role] > ROLE_RANK[best]:
                    best = r.role
        if need and best and ROLE_RANK[best] >= ROLE_RANK[need]:
            return best
        floor = max(ROLE_RANK.get(best, 0) + 1, ROLE_RANK[need] if need else 0)
        cand = [r for r in rows if r.subject_type == "group" and ROLE_RANK[r.role] >= floor]
        if cand:
            mine = set(groups) if groups else set(await _load_actor_groups(actor))
            for r in cand:
                if r.subject_id in mine and (best is None or ROLE_RANK[r.role] > ROLE_RANK[best]):
                    best = r.role
        return best

    @staticmethod
    def _require_open(branch: BranchORM, *, publishing_ok: bool = False) -> None:
        """Edits/checkpoints/publish need an ``open`` draft. Merged or abandoned
        drafts are inert (plan §17 #8); ``main`` stays open for its lifetime. A draft
        being published by a job is closed to everyone but that job (``publishing_ok``)."""
        if branch.status != "open" and not (publishing_ok and branch.status == "publishing"):
            raise BranchNotOpen(branch.id, branch.status)

    @staticmethod
    async def _active_draft_job(s, branch_id: str):
        """The import or bulk property job pending or running on draft ``branch_id``, as a row of
        ``(id, job_type)``, or None. A pending one the transfer lane's reaper will fail
        (:func:`never_runs`) does not count."""
        return (await s.execute(select(JobORM.id, JobORM.job_type).where(
            JobORM.branch_id == branch_id, JobORM.job_type.in_(("ingest", "property")),
            JobORM.status.in_(("pending", "running")),
            # IS NOT TRUE: a phase that is NULL makes the queued rule NULL, not false.
            and_(JobORM.status == "pending", or_(*never_runs())).is_not(True)).limit(1))).first()

    @staticmethod
    async def _require_no_import(s, branch_id: str) -> None:
        """A draft is not published while an import or a bulk property job is pending or running
        on it (:class:`JobActive`): main would get the windows it has written so far, and the job
        fail on the closed draft. Under the draft's lock, so no window lands in between."""
        active = await GraphVersioningService._active_draft_job(s, branch_id)
        if active is not None:
            what = "A bulk property edit" if active.job_type == "property" else "An import"
            raise JobActive(active.id, f"{what} is still running on this draft (job {active.id}). "
                                       "Publish once it has finished.")

    async def _require_edit(self, s, branch: BranchORM, actor: str, groups: Sequence[str], *,
                            can_manage: bool = True) -> None:
        """Who writes a draft: its owner; an editor or maintainer member; and, on a public draft,
        anyone who changes its data source (``can_manage``: the routes that write require it, so
        only a route that doesn't — a view's — passes it in)."""
        if branch.kind == "main" or branch.owner == actor:
            return
        if branch.visibility == "public" and can_manage:
            return
        if not branch.is_shared:                          # a private draft is its owner's alone (D4)
            await self._unknown_unless_readable(s, branch, actor, groups)
            raise NotDraftOwner(branch.id, branch.owner)
        role = await self._branch_role(s, branch, actor, groups, need="editor")
        if role is None or ROLE_RANK[role] < ROLE_RANK["editor"]:
            await self._unknown_unless_readable(s, branch, actor, groups)
            raise DraftRoleRequired(branch.id, "editor")

    async def _require_manage(self, s, branch: BranchORM, actor: str, groups: Sequence[str]) -> None:
        role = await self._branch_role(s, branch, actor, groups, need="maintainer")
        if role != "maintainer":
            await self._unknown_unless_readable(s, branch, actor, groups)
            if not branch.is_shared:
                raise NotDraftOwner(branch.id, branch.owner)
            raise DraftRoleRequired(branch.id, "maintainer")

    async def _unknown_unless_readable(self, s, branch: BranchORM, actor: str, groups: Sequence[str]) -> None:
        """Before a refusal names a draft's owner or a role on it: a private draft the actor may not
        even read is unknown to them (:class:`DraftNotReadable`, a 404 as on a read), so a write
        can't learn it is there. Whoever reaches a write reads the data source, so a public draft
        is known to them."""
        if branch.visibility == "public":
            return
        if branch.is_shared and await self._branch_role(s, branch, actor, groups, need="viewer") is not None:
            return
        if not await self._is_pr_participant_for_branch(s, branch.id, actor, groups):
            raise DraftNotReadable(f"{actor} cannot view branch {branch.id}")

    async def _require_publish(self, s, branch: BranchORM, actor: str, groups: Sequence[str]) -> None:
        """Publishing a draft needs its owner or a maintainer, at either level: a public draft's
        other writers ask for a review. The refusal says so (``hint: merge_request``): a merge
        request on the draft is merged by anyone who may publish there, whoever owns the draft —
        how a service account lands a person's draft, or a person a service account's."""
        try:
            await self._require_manage(s, branch, actor, groups)
        except (NotDraftOwner, DraftRoleRequired) as exc:
            exc.detail = {
                **exc.detail, "hint": "merge_request",
                "message": (f"{exc.detail['message']}: only its owner or a maintainer publishes it "
                            "directly. Open a merge request on it instead; anyone who may publish "
                            "here can merge that."),
            }
            raise

    # ── Read visibility (draft privacy + PR scoping) ──────────────────────────
    async def _is_pr_participant_for_branch(self, s, branch_id: str, actor: str,
                                            groups: Collection[str] = ()) -> bool:
        """True if *actor* authored or is a reviewer of any MR sourced from this branch — asked
        themselves, or through a group of theirs in ``groups`` — which lets PR reviewers read the
        draft's commits/diff without being draft members. One indexed lookup."""
        row = (await s.execute(
            select(MergeRequestORM.id).where(
                MergeRequestORM.source_branch_id == branch_id,
                or_(MergeRequestORM.actor == actor,
                    MergeRequestORM.reviewers.contains([actor]),
                    *GraphVersioningService._asked_as_group(groups)),
            ).limit(1)
        )).first()
        return row is not None

    @staticmethod
    def _asked_as_group(groups: Collection[str]) -> list:
        """A review that asks one of ``groups``: a condition on ``merge_requests`` (none for none)."""
        if not groups:
            return []
        return [MergeRequestORM.id.in_(select(ReviewRequestORM.pr_id).where(
            ReviewRequestORM.subject_type == "group", ReviewRequestORM.subject_id.in_(sorted(groups))))]

    async def _branch_readable(self, s, branch: BranchORM, viewer: "Viewer") -> bool:
        """Who may READ a branch's history/content. ``main`` is readable by any
        ``datasource:read`` caller, and so is a public draft. A private draft is its owner's, its
        members' (any role, directly or through a team) and its reviews' authors and reviewers;
        managing the workspace opens none. Owner and public short-circuit before any query, so
        the common paths stay O(1). :meth:`_readable_draft_clause` says the same in SQL."""
        if branch.kind == "main":
            return True
        if branch.owner == viewer.actor or (branch.visibility == "public" and viewer.can_read):
            return True
        if branch.is_shared and await self._branch_role(s, branch, viewer.actor, viewer.groups,
                                                        need="viewer") is not None:
            return True
        return await self._is_pr_participant_for_branch(
            s, branch.id, viewer.actor, await self._viewer_groups(s, viewer, graph_id=branch.graph_id))

    @staticmethod
    def _readable_draft_clause(viewer: "Viewer", groups, *, graph_id: Optional[str] = None):
        """The drafts ``viewer`` may read, as a condition on ``branches`` (:meth:`_branch_readable`
        in one query): their own; the public ones when they read the data source; those they, or a
        team of theirs in ``groups``, are a member of; those a review of theirs comes from.
        ``graph_id`` narrows the reviews looked at to one graph's."""
        member = GraphVersioningService._member_of(viewer, groups)
        reviews = select(MergeRequestORM.source_branch_id).where(
            or_(MergeRequestORM.actor == viewer.actor, MergeRequestORM.reviewers.contains([viewer.actor]),
                *GraphVersioningService._asked_as_group(groups or ())))
        if graph_id is not None:
            reviews = reviews.where(MergeRequestORM.graph_id == graph_id)
        terms = [BranchORM.owner == viewer.actor,
                 and_(BranchORM.is_shared, BranchORM.id.in_(select(BranchMemberORM.branch_id).where(member))),
                 BranchORM.id.in_(reviews)]
        if viewer.can_read:
            terms.insert(1, BranchORM.visibility == "public")
        return or_(*terms)

    @staticmethod
    def _member_of(viewer: "Viewer", groups):
        """A member row naming ``viewer``, or a team of theirs in ``groups``."""
        member = and_(BranchMemberORM.subject_type == "user", BranchMemberORM.subject_id == viewer.actor)
        if groups:
            member = or_(member, and_(BranchMemberORM.subject_type == "group",
                                      BranchMemberORM.subject_id.in_(groups)))
        return member

    @staticmethod
    def _access(branch, role: Optional[str], viewer: "Viewer") -> Dict[str, bool]:
        """What ``viewer``, holding ``role`` on a branch they read (``'owner'``, a member role or
        None), may do with it: write it, and manage it (rename, abandon, its level and members).
        ``main`` is written only through publishing. A public draft is written by anyone who
        changes its data source. The draft's status is not considered: a closed draft takes no
        write from anyone."""
        if branch.kind == "main":
            return {"canRead": True, "canWrite": False, "canManage": False}
        writes = role in ("owner", "maintainer", "editor") or (
            branch.visibility == "public" and viewer.can_manage)
        return {"canRead": True, "canWrite": writes, "canManage": role in ("owner", "maintainer")}

    @staticmethod
    async def _viewer_groups(s, viewer: "Viewer", *, graph_id: Optional[str] = None) -> set:
        """``viewer``'s teams for :meth:`_readable_draft_clause`: as given, else looked up once,
        and only when a shared draft (of ``graph_id``, when given) has a team's row, or a review
        asks a team; a failed lookup keeps their own rows, as in :meth:`_my_roles`."""
        if viewer.groups:
            return set(viewer.groups)
        teams = select(BranchMemberORM.branch_id).join(
            BranchORM, BranchORM.id == BranchMemberORM.branch_id).where(
            BranchORM.is_shared, BranchMemberORM.subject_type == "group")
        asked = select(ReviewRequestORM.pr_id).where(ReviewRequestORM.subject_type == "group")
        if graph_id is not None:
            teams = teams.where(BranchORM.graph_id == graph_id)
            asked = asked.where(or_(      # a fork's review is on its parent: its draft, on the fork
                ReviewRequestORM.graph_id == graph_id,
                ReviewRequestORM.pr_id.in_(select(MergeRequestORM.id).where(
                    MergeRequestORM.source_graph_id == graph_id))))
        if not await s.scalar(teams.limit(1)) and not await s.scalar(asked.limit(1)):
            return set()
        try:
            return set(await _load_actor_groups(viewer.actor))
        except GroupsUnavailable:
            return set()

    async def _assert_branch_readable(self, s, branch: BranchORM, viewer: Optional["Viewer"]) -> None:
        """No-op when ``viewer`` is None (internal/test callers); else raise on a private draft."""
        if viewer is not None and not await self._branch_readable(s, branch, viewer):
            raise DraftNotReadable(f"{viewer.actor} cannot view branch {branch.id}")

    async def assert_branch_readable(self, *, graph_id: str, branch_id: str, viewer: Optional["Viewer"],
                                     changes: bool = False) -> None:
        """Raise ``ValueError`` when ``branch_id`` isn't one of the graph's branches, and
        ``AccessDenied`` when ``viewer`` may not read it (someone else's private draft). With
        ``changes`` — the caller reads the draft's changes, not only its record —
        :class:`DraftPruned` too for a closed draft whose changes were removed."""
        async with self._session() as s:
            branch = await self._get_branch(s, graph_id, branch_id)
            await self._assert_branch_readable(s, branch, viewer)
            if changes:
                self._require_changes(branch)

    async def check_view_branch(self, *, data_source_id: Optional[str], branch_id: str, viewer: "Viewer",
                                write: bool) -> None:
        """The gate for a view route's ``branchId`` (VIEWS-5). ``ValueError`` (404) unless the
        branch is on the live graph of ``data_source_id`` and ``viewer`` may read it. Main reads
        as the published view; a write to it is ``MainWriteForbidden``. A draft write needs the
        draft open (``BranchNotOpen``) and ``_require_edit`` (``AccessDenied``). Reads of a merged
        or abandoned draft pass: a tab still on it must load."""
        async with self._session() as s:
            branch = await s.get(BranchORM, branch_id)
            graph = await s.get(GraphORM, branch.graph_id) if branch is not None else None
            if (graph is None or graph.deleted_at is not None or graph.data_source_id != data_source_id
                    or not await self._branch_readable(s, branch, viewer)):
                raise ValueError("unknown branch")
            if not write:
                return
            if branch.kind == "main":
                raise MainWriteForbidden()
            self._require_open(branch)
            await self._require_edit(s, branch, viewer.actor, (), can_manage=viewer.can_manage)

    async def _readable_branch_ids(self, s, branch_ids, viewer: "Viewer") -> set:
        """Subset of *branch_ids* the viewer may read — for filtering cross-branch results
        (view-scoped commit logs, entity history): :meth:`_readable_draft_clause` in one query."""
        ids = {b for b in branch_ids if b}
        if not ids:
            return set()
        groups = await self._viewer_groups(s, viewer)
        return set((await s.execute(select(BranchORM.id).where(
            BranchORM.id.in_(ids),
            or_(BranchORM.kind == "main", self._readable_draft_clause(viewer, groups))))).scalars().all())

    async def _next_seq(self, s, graph_id: str, branch_id: str) -> int:
        cur = (
            await s.execute(
                select(func.coalesce(func.max(CommitORM.commit_seq), 0)).where(
                    CommitORM.graph_id == graph_id, CommitORM.branch_id == branch_id
                )
            )
        ).scalar_one()
        return int(cur) + 1

    async def _heads(self, s, graph_id: str, branch_id: str) -> Dict[str, EntityHeadORM]:
        rows = (
            await s.execute(
                select(EntityHeadORM).where(
                    EntityHeadORM.graph_id == graph_id,
                    EntityHeadORM.branch_id == branch_id,
                )
            )
        ).scalars().all()
        return {r.entity_id: r for r in rows}

    async def _effective_head_hash(
        self, s, graph_id: str, branch_id: str, entity_id: str
    ) -> Optional[str]:
        main_id = await self._main_branch_id(s, graph_id)
        for bid in (branch_id, main_id):
            row = await s.get(EntityHeadORM, (graph_id, bid, entity_id))
            if row is not None:
                return None if row.is_tombstone else row.content_hash
        return None

    async def _composed_state(self, s, graph_id: str, branch_id: str) -> Dict[str, Optional[dict]]:
        """Live payload state of a branch, fork-aware — the one primitive every
        read/merge path composes from (so 'current state' has a single definition).

        * ``main`` → the graph's reconstructed state at its head (a fork's main is
          seeded copy-on-write from its parent at the fork point).
        * a draft → the graph's ``main`` at the draft's branch point overlaid with
          the draft's own staged changes (the 'ours' side of a rebase).
        """
        main_id = await self._main_branch_id(s, graph_id)
        if branch_id == main_id:
            graph = await s.get(GraphORM, graph_id)
            return await self._state_as_of(s, graph_id, main_id, graph.main_head_commit_seq)
        branch = await s.get(BranchORM, branch_id)
        base = await self._state_as_of(s, graph_id, main_id, branch.base_commit_seq or 0)
        base.update(await self._branch_own_payloads(s, graph_id, branch_id))
        return base

    async def entity_indexes(self, *, graph_id: str, branch_id: str) -> Dict[str, object]:
        """Match indexes over a branch's composed state (plan Phase 3 — import matching).

        Returns ``{"urn_to_eid": {urn: eid}, "qname_to_eid": {qualifiedName: eid},
        "edge_to_eid": {(src_eid, tgt_eid, edge_type): eid}, "node_eids": set, "edge_eids": set}``
        so a re-import can match file rows to EXISTING entities (nodes by ``urn``, edges by
        endpoint-triple — the same keying :meth:`sync_ingest`'s ``_external_state`` uses; a
        ``qualifiedName`` index resolves human-authored edge endpoints, last-writer-wins since
        qnames aren't unique) instead of duplicating them. Composed over ``main`` ⊕ the draft, so
        an import onto a draft still matches ``main``'s entities.
        """
        async with self._session() as s:
            state = await self._composed_state(s, graph_id, branch_id)
        urn_to_eid: Dict[str, str] = {}
        qname_to_eid: Dict[str, str] = {}
        edge_to_eid: Dict[tuple, str] = {}
        node_eids: set = set()
        edge_eids: set = set()
        for eid, payload in state.items():
            if payload is None:
                continue
            if _is_edge_payload(payload):
                edge_eids.add(eid)
                edge_to_eid[(payload.get("sourceEntityId"), payload.get("targetEntityId"),
                             payload.get("edgeType"))] = eid
            else:
                node_eids.add(eid)
                if payload.get("urn"):
                    urn_to_eid[payload["urn"]] = eid
                if payload.get("qualifiedName"):
                    qname_to_eid[payload["qualifiedName"]] = eid
        current = {eid: payload for eid, payload in state.items() if payload is not None}
        return {"urn_to_eid": urn_to_eid, "qname_to_eid": qname_to_eid,
                "edge_to_eid": edge_to_eid, "node_eids": node_eids, "edge_eids": edge_eids,
                "current": current}

    async def _composed_state_as_of(
        self, s, graph_id: str, branch_id: str, as_of_seq: int
    ) -> Dict[str, Optional[dict]]:
        """As-of analogue of :meth:`_composed_state` — branch state at
        ``commit_seq <= as_of_seq`` (fork-aware). ``main`` reconstructs at the seq;
        a draft seeds from ``main`` at its branch point (capped at the seq) overlaid
        with the draft's own version rows ≤ the seq."""
        main_id = await self._main_branch_id(s, graph_id)
        if branch_id == main_id:
            return await self._state_as_of(s, graph_id, main_id, as_of_seq)
        branch = await s.get(BranchORM, branch_id)
        base_seq = min(as_of_seq, branch.base_commit_seq or 0)
        base = await self._state_as_of(s, graph_id, main_id, base_seq)
        base.update(await self._state_as_of(s, graph_id, branch_id, as_of_seq))
        return base

    async def _people_since(self, s, graph_id: str, main_id: str, base_seq: int, head_seq: int) -> int:
        """How many of ``main``'s commits in ``(base_seq, head_seq]`` people made by hand — what
        makes a draft pull before it lands (:meth:`_pull_needed`). One indexed count over the
        window, cheap enough for the freshness poll."""
        if head_seq <= base_seq:
            return 0
        return int(await s.scalar(select(func.count()).select_from(CommitORM).where(
            CommitORM.graph_id == graph_id, CommitORM.branch_id == main_id,
            CommitORM.commit_seq > base_seq, CommitORM.commit_seq <= head_seq,
            provenance.is_people_sql(CommitORM.actor_kind, CommitORM.actor, CommitORM.api_key_id),
        )) or 0)

    async def _require_landable(self, s, graph_id: str, main_id: str, draft: BranchORM,
                                head_seq: int) -> None:
        """:class:`NotUpToDate` when ``draft`` must pull before it lands (:meth:`_pull_needed`)."""
        reason = await self._pull_needed(s, graph_id, main_id, draft, head_seq)
        if reason is not None:
            raise NotUpToDate(draft.id, draft.base_commit_seq or 0, head_seq, reason=reason)

    async def _pull_needed(self, s, graph_id: str, main_id: str, draft: BranchORM,
                           head_seq: int) -> Optional[str]:
        """Why ``draft`` must pull the latest before it is published or merged, or ``None`` when it
        may land as it is (doc 19 §3.5).

        Up to date, it lands. Behind ``main``, it still lands when **every** commit since its base
        is automation's (:func:`.provenance.is_automation` — a service account, the platform, an
        API key) and none of them changed an entity the draft changes, or met it at an edge (an
        edge onto a node the draft deletes; a node deleted under an edge the draft makes). Then the
        bounded merge (:meth:`_compute_merge_bounded`) lands exactly the draft's
        own changes onto current main, with nothing to merge, and the squash re-checks the ontology
        and edge integrity against current main, as every publish does. A stream that commits every
        few minutes would otherwise block every person's publish until they pulled.

        Otherwise the person pulls first, so what they review is what lands, as before:
        ``PULL_PEOPLE`` when anyone else changed main; ``PULL_OVERLAP`` when automation changed
        what the draft changes; ``PULL_SIZE`` for a draft past ``SQUASH_PAGED_ABOVE``, which only
        the paged, up-to-date squash publishes."""
        base_seq = draft.base_commit_seq or 0
        if base_seq >= head_seq:
            return None
        made = (await s.execute(
            select(CommitORM.actor_kind, CommitORM.actor, CommitORM.api_key_id).where(
                CommitORM.graph_id == graph_id, CommitORM.branch_id == main_id,
                CommitORM.commit_seq > base_seq, CommitORM.commit_seq <= head_seq,
            ))).all()
        if not made or not all(provenance.is_automation(k, a, key) for k, a, key in made):
            return PULL_PEOPLE
        graph = await s.get(GraphORM, graph_id)
        if graph is not None and graph.fork_parent_graph_id:
            return PULL_PEOPLE           # a fork's main also moves with its parent: pull, as before
        if await self._change_count(s, graph_id, draft.id) > config.SQUASH_PAGED_ABOVE:
            return PULL_SIZE
        heads = await self._heads(s, graph_id, draft.id)
        if set(heads) & await self._changed_in_window(s, graph_id, main_id, base_seq, head_seq):
            return PULL_OVERLAP          # both changed one entity
        # Changes of different entities that still meet at an edge. Deleting a node deletes its edges
        # in the same commit, so the draft would delete an edge automation just made; and an edge the
        # draft makes would end at a node automation deleted. A new edge onto a node the other side
        # renamed merges cleanly, and lands.
        deleted = {e for e, h in heads.items() if h.entity_kind == "node" and h.is_tombstone}
        if deleted & await self._window_edge_ends(s, graph_id, main_id, base_seq, head_seq):
            return PULL_OVERLAP
        ends: set = set()
        live_edges = [h.head_version_id for h in heads.values()
                      if h.entity_kind == "edge" and not h.is_tombstone]
        for chunk in _chunks(live_edges, _IN_LIST_MAX):
            for src, tgt in (await s.execute(
                    select(EdgeVersionORM.source_entity_id, EdgeVersionORM.target_entity_id).where(
                        EdgeVersionORM.graph_id == graph_id, EdgeVersionORM.id.in_(chunk)))).all():
                ends.update(e for e in (src, tgt) if e)
        if ends and ends & set((await s.execute(select(NodeVersionORM.entity_id).where(
                NodeVersionORM.graph_id == graph_id, NodeVersionORM.branch_id == main_id,
                NodeVersionORM.commit_seq > base_seq, NodeVersionORM.commit_seq <= head_seq,
                NodeVersionORM.op == "delete").distinct())).scalars()):
            return PULL_OVERLAP
        return None

    @staticmethod
    async def _window_edge_ends(s, graph_id: str, branch_id: str, base_seq: int, head_seq: int) -> set:
        """The nodes that edges made or changed on ``branch_id`` in ``(base_seq, head_seq]`` end at."""
        ends: set = set()
        for src, tgt in (await s.execute(
                select(EdgeVersionORM.source_entity_id, EdgeVersionORM.target_entity_id).where(
                    EdgeVersionORM.graph_id == graph_id, EdgeVersionORM.branch_id == branch_id,
                    EdgeVersionORM.commit_seq > base_seq, EdgeVersionORM.commit_seq <= head_seq,
                    EdgeVersionORM.op != "delete").distinct())).all():
            ends.update(e for e in (src, tgt) if e)
        return ends

    async def _branch_own_payloads(
        self, s, graph_id: str, branch_id: str
    ) -> Dict[str, Optional[dict]]:
        """Payloads for entities THIS branch itself changed (its own heads only);
        tombstone → None.  Used as the 'ours' side of a rebase merge."""
        heads = await self._heads(s, graph_id, branch_id)
        out: Dict[str, Optional[dict]] = {}
        refs, kindvid = [], {}
        for eid, h in heads.items():
            if h.is_tombstone:
                out[eid] = None
            else:
                kindvid[eid] = h.head_version_id
                refs.append((h.entity_kind, graph_id, h.head_version_id))
        # Chunked: a draft can change more entities than one statement may name (asyncpg caps a
        # statement at 32,767 parameters) — a large import or a bulk property change.
        payload_by_vid = await self._payloads_by_version(s, refs)
        for eid, vid in kindvid.items():
            out[eid] = payload_by_vid.get(vid)
        return out

    async def _own_payloads_of(self, s, graph_id: str, branch_id: str, ids) -> Dict[str, Optional[dict]]:
        """:meth:`_branch_own_payloads` for ``ids`` only: the branch's own heads among them."""
        out: Dict[str, Optional[dict]] = {}
        refs, vid_of = [], {}
        for chunk in _chunks(list(ids), _IN_LIST_MAX):
            for h in (await s.execute(select(EntityHeadORM).where(
                    EntityHeadORM.graph_id == graph_id, EntityHeadORM.branch_id == branch_id,
                    EntityHeadORM.entity_id.in_(chunk)))).scalars():
                if h.is_tombstone:
                    out[h.entity_id] = None
                else:
                    vid_of[h.entity_id] = h.head_version_id
                    refs.append((h.entity_kind, graph_id, h.head_version_id))
        payloads = await self._payloads_by_version(s, refs)
        out.update({eid: payloads.get(vid) for eid, vid in vid_of.items()})
        return out

    async def _pull_paged(self, s, graph_id: str, branch_id: str, own: Dict[str, Optional[dict]],
                          merged: Dict[str, Optional[dict]]) -> None:
        """Complete the merge of a pull that read only the draft's entities main changed too
        (``own``, a large draft's): add the draft's own entities the rest of the pull reasons
        about, each merging to itself. They are its live edges onto a node main deleted, which the
        cascade then deletes, as a pull reading the whole draft would; and the draft's own value of
        each end of a live edge in the merge, for the integrity check. So the pull rewrites the same
        entities whichever way it read the draft, holding O(what main changed), never O(draft)."""
        gone = [eid for eid, v in merged.items() if v is None]
        extra: Dict[str, Optional[dict]] = {}
        for chunk in _chunks(gone, _IN_LIST_MAX // 2):
            rows = await s.execute(
                select(EdgeVersionORM.entity_id, EdgeVersionORM.payload).join(EntityHeadORM, and_(
                    EntityHeadORM.graph_id == EdgeVersionORM.graph_id,
                    EntityHeadORM.branch_id == EdgeVersionORM.branch_id,
                    EntityHeadORM.entity_id == EdgeVersionORM.entity_id,
                    EntityHeadORM.head_version_id == EdgeVersionORM.id)).where(
                    EdgeVersionORM.graph_id == graph_id, EdgeVersionORM.branch_id == branch_id,
                    or_(EdgeVersionORM.source_entity_id.in_(chunk),
                        EdgeVersionORM.target_entity_id.in_(chunk)),
                    EntityHeadORM.is_tombstone.is_(False)))
            extra.update({eid: p for eid, p in rows.all() if p and eid not in merged})
        ends: set = set()
        for p in (*merged.values(), *extra.values()):
            if p:
                ends.update(e for e in _edge_src_tgt(p) if e)
        extra.update(await self._own_payloads_of(
            s, graph_id, branch_id, [e for e in ends if e not in merged and e not in extra]))
        own.update(extra)
        merged.update(extra)

    async def _compute_merge(self, s, graph_id, graph, draft, main_id, resolutions, own=None):
        """3-way merge a draft onto current main.

        base   = main state at the draft's branch point (common ancestor)
        ours   = base + the draft's own changes (``own``, when the caller already read them)
        theirs = current main state
        Returns ``(merged_state, conflicts, theirs_state)``.
        """
        base = await self._state_as_of(s, graph_id, main_id, draft.base_commit_seq or 0)
        theirs = await self._state_as_of(s, graph_id, main_id, graph.main_head_commit_seq)
        ours = dict(base)
        ours.update(own if own is not None else await self._branch_own_payloads(s, graph_id, draft.id))

        set_fields = frozenset(config.SET_FIELDS)
        merged: Dict[str, Optional[dict]] = {}
        conflicts: List[dict] = []
        for eid in sorted(set(base) | set(theirs) | set(ours)):
            out = three_way_merge(base.get(eid), ours.get(eid), theirs.get(eid), set_fields)
            if eid in resolutions:
                # Settle only the conflicting field-paths on top of the auto-merge (see
                # _settle_conflicts) — never wholesale-replace, so the other side's non-conflicting
                # changes to this entity are not dropped when the resolution omits them.
                merged[eid] = _settle_conflicts(
                    out.merged, _normalize_resolution(resolutions[eid]), out.conflicts)
                continue
            merged[eid] = out.merged
            for c in out.conflicts:
                conflicts.append({
                    "entity_id": eid, "path": list(c.path),
                    "base": c.base, "ours": c.ours, "theirs": c.theirs, "kind": c.kind,
                })
        return _collapse_empty_payloads(merged), conflicts, theirs

    async def _compute_merge_bounded(self, s, graph_id, graph, draft, main_id, resolutions,
                                     own=None):
        """Bounded (O(changed)) analogue of :meth:`_compute_merge` for the write path and every
        read that previews it (pull latest, the publish preview, a review's diff).

        Composes base/theirs/ours only over the entities that actually changed — the draft's
        own edits ∪ entities main changed since the draft's branch point ∪ explicit
        resolutions — via the index-backed :meth:`_values_at` (DISTINCT ON), NOT the
        O(history) :meth:`_state_as_of` full replay. Entities outside this set are identical
        on all three sides, so they contribute nothing to ``net_delta(theirs, merged)``;
        excluding them is exact. Returns SPARSE ``(merged, conflicts, theirs)`` — the
        squash then hydrates the live neighborhood the cascade/integrity guards need
        (:meth:`_hydrate_merge_neighborhood`). ``own`` as for :meth:`_compute_merge`. A fork's
        main reads its parent's at the fork point for what it has no row of (:meth:`_values_at`)."""
        base_seq = draft.base_commit_seq or 0
        head_seq = graph.main_head_commit_seq
        if own is None:
            own = await self._branch_own_payloads(s, graph_id, draft.id)
        changed = set(own) | set(resolutions)
        changed |= await self._changed_in_window(s, graph_id, main_id, base_seq, head_seq)
        base = await self._values_at(s, graph_id, main_id, changed, base_seq)
        # Up to date (so at publish and merge but for a draft behind only automation that touched
        # none of its entities, _pull_needed): main's side IS the base — one copy of every changed
        # payload fewer to hold.
        theirs = base if head_seq == base_seq else await self._values_at(s, graph_id, main_id, changed, head_seq)
        ours = {eid: base.get(eid) for eid in changed}
        ours.update(own)

        set_fields = frozenset(config.SET_FIELDS)
        merged: Dict[str, Optional[dict]] = {}
        conflicts: List[dict] = []
        for eid in sorted(changed):
            out = three_way_merge(base.get(eid), ours.get(eid), theirs.get(eid), set_fields)
            if eid in resolutions:
                # Settle only the conflicting field-paths (see _settle_conflicts) — never
                # wholesale-replace — so a non-conflicting change the other side made survives.
                merged[eid] = _settle_conflicts(
                    out.merged, _normalize_resolution(resolutions[eid]), out.conflicts)
                continue
            merged[eid] = out.merged
            for c in out.conflicts:
                conflicts.append({
                    "entity_id": eid, "path": list(c.path),
                    "base": c.base, "ours": c.ours, "theirs": c.theirs, "kind": c.kind,
                })
        return _collapse_empty_payloads(merged), conflicts, theirs

    async def _hydrate_merge_neighborhood(self, s, graph_id, main_id, merged, theirs) -> None:
        """Make a SPARSE merged/theirs (from :meth:`_compute_merge_bounded`) safe for the
        in-dict cascade + referential-integrity guards, which only see entities present in
        the dict. Pulls the live MAIN neighborhood the guards reason about:

        * live incident edges (on main) of every tombstoned entity in ``merged`` — so a
          node delete cascades to an edge that the draft didn't itself touch, AND
        * the current value of every endpoint referenced by a live edge in ``merged`` — so
          an edge added between two UNCHANGED main nodes doesn't trip a false 'dangling' error.

        Each hydrated entity is added at its current main value to BOTH ``merged`` and
        ``theirs`` (so it nets to zero in ``net_delta`` unless the cascade then tombstones
        it). Bounded by the degree of the tombstoned nodes — never the whole graph."""
        graph = await s.get(GraphORM, graph_id)
        head = graph.main_head_commit_seq if graph else (1 << 62)
        tomb = [eid for eid, p in merged.items() if p is None]
        incident = await self._incident_live_edges(s, graph_id, main_id, tomb) if tomb else {}
        endpoints: set = set()
        for p in list(merged.values()) + list(incident.values()):
            if not p:
                continue
            a, b = _edge_src_tgt(p)
            if a:
                endpoints.add(a)
            if b:
                endpoints.add(b)
        need = [e for e in (set(incident) | endpoints) if e not in merged]
        if not need:
            return
        main_vals = await self._values_at(s, graph_id, main_id, need, head)
        for eid in need:
            v = main_vals.get(eid)
            if v is None:
                continue                     # absent/tombstoned on main — nothing to hydrate
            merged.setdefault(eid, v)        # present as current main value (unchanged → no delta)
            theirs.setdefault(eid, v)        # mirror so net_delta nets it to zero

    async def _kind_map_multi(
        self, s, pairs: Sequence[Tuple[str, str]],
        entity_ids: Optional[Sequence[str]] = None,
    ) -> Dict[str, str]:
        """``entity_id → kind`` across several ``(graph_id, branch_id)`` head sets
        (first match wins) — spans a fork and its parent for cross-graph merges.

        ``entity_ids`` bounds the lookup to those ids via chunked IN-lists on the
        ``(graph_id, branch_id, entity_id)`` PK. The merge/rebase/revert paths only
        need kinds for their DELTA, so resolving them stays O(delta) — a full-branch
        head scan here ran inside the merge advisory lock and made publishing a
        5-entity change O(entire graph)."""
        out: Dict[str, str] = {}
        id_chunks: Optional[List[list]] = None
        if entity_ids is not None:
            ids = list(dict.fromkeys(entity_ids))
            if not ids:
                return out
            id_chunks = list(_chunks(ids, _IN_LIST_MAX))
        for gid, bid in pairs:
            for chunk in (id_chunks if id_chunks is not None else [None]):
                stmt = select(EntityHeadORM.entity_id, EntityHeadORM.entity_kind).where(
                    EntityHeadORM.graph_id == gid, EntityHeadORM.branch_id == bid,
                )
                if chunk is not None:
                    stmt = stmt.where(EntityHeadORM.entity_id.in_(chunk))
                for eid, kind in (await s.execute(stmt)).all():
                    out.setdefault(eid, kind)
        return out

    @staticmethod
    def _resolve_delta_kinds(
        deltas: List[Delta], fallback: Dict[str, str]
    ) -> Dict[str, str]:
        """Authoritative node/edge kind for each delta being written: the PAYLOAD
        shape wins (``_is_edge_payload``), matching the edit/sync paths
        (``_apply_ops_once``/``sync_ingest``). A delete delta carries no payload, so
        it falls back to the head-pointer kind, then ``node``.

        The merge paths previously trusted only the mutable ``EntityHeadORM`` kind
        (``_kind_map_multi``), which — combined with the head upsert formerly omitting
        ``entity_kind`` — could be stale and steer a merged delta into the WRONG
        version table, so it then read back as missing (deleted) and got re-created.
        Deriving kind from the payload here makes the write table deterministic."""
        out = dict(fallback)
        for d in deltas:
            if d.payload is not None:
                out[d.entity_id] = "edge" if _is_edge_payload(d.payload) else "node"
            else:
                out.setdefault(d.entity_id, fallback.get(d.entity_id, "node"))
        return out

    async def _commit_merkle(self, s, graph_id: str, branch_id: str, commit,
                             deltas: List[Delta]) -> Optional[str]:
        """Merkle root for a commit. For a **non-fork `main`** (linear, long-lived)
        this is the incremental persisted CoW build — O(changed·depth), writing
        only changed-path rows. A draft's commit and a fork's get none: only a non-fork
        ``main``'s roots are ever read (the projector's diff); an import window would otherwise
        write tens of thousands of tree rows nobody reads, and a fork's would be built from its
        parent's whole state on every commit."""
        branch = await s.get(BranchORM, branch_id)
        if branch is not None and branch.kind != "main":
            return None
        graph = await s.get(GraphORM, graph_id)
        if graph is not None and graph.fork_parent_graph_id:
            return None
        changes: Dict[str, Optional[str]] = {
            d.entity_id: (None if d.op == "delete" else d.content_hash) for d in deltas
        }
        return await self._merkle.commit_tree(
            s, graph_id, branch_id, commit.id, commit.commit_seq, changes
        )

    async def bulk_ingest(
        self, *, graph_id: str, rows, actor: str,
        idempotency_key: Optional[str] = None, message: str = "bulk import",
        session=None, standard_ids: bool = False,
    ) -> Dict[str, object]:
        """Day-0 / large-delta import (plan §4, §10): validate rows, assign stable
        entity_ids (urn-keyed for idempotent re-sync), and write ONE ``import``
        commit on ``main`` via **chunked bulk inserts** — never row-by-row. Invalid
        rows are skipped and returned in a ``rejected`` report; valid rows still
        land. Idempotent on ``idempotency_key`` (a retry returns the first commit).

        ATOMIC: the whole import (every insert chunk + the Merkle update + the commit
        row) runs in one transaction — any chunk failing rolls the entire commit back,
        so a graph is never left partially seeded. Pass ``session`` to fold this into a
        larger transaction (e.g. create-graph + seed as one unit).

        Without ``session`` (the API path) it runs under the graph lock, is retried, and seeds
        only an EMPTY graph: every row becomes a ``create`` with no prior, so on a graph that has
        entities it would write versions that ignore what main holds. Updating one is a sync.

        ``standard_ids`` (the API route): a new entity's id is what an import gives it — a
        ``urn:uuid`` the row brings, else one derived from its urn or its own id (an edge's, from
        its ends and type). Otherwise (the bootstrap) a node is named by its id or urn as given."""
        rows = list(rows)        # every attempt reads it
        scope = await self.identity_scope(graph_id) if standard_ids else None

        async def once():
            return await self._bulk_ingest_once(
                graph_id=graph_id, rows=rows, actor=actor, idempotency_key=idempotency_key,
                message=message, session=session, scope=scope)
        if session is not None:  # seeding a graph made in this transaction: no one else sees it
            return await once()
        return await self._retry_seq(f"bulk import into {graph_id}", once)

    async def _bulk_ingest_once(
        self, *, graph_id: str, rows, actor: str, idempotency_key: Optional[str],
        message: str, session, scope: Optional[str] = None,
    ) -> Dict[str, object]:
        """One attempt at :meth:`bulk_ingest`."""
        async with self._session_scope(session) as s:
            if session is None:
                await self._lock_graph(s, graph_id)
                await self._assert_not_bootstrapping(s, graph_id)
            graph = await s.get(GraphORM, graph_id)
            if graph is None:
                raise ValueError(f"unknown graph {graph_id}")
            main_id = await self._main_branch_id(s, graph_id)

            if idempotency_key:
                prior = await s.scalar(select(CommitORM).where(
                    CommitORM.graph_id == graph_id,
                    CommitORM.idempotency_key == idempotency_key,
                ))
                if prior is not None:
                    st = prior.stats or {}
                    return {"commit_id": prior.id, "commit_seq": prior.commit_seq,
                            "ingested": st.get("nodes", 0) + st.get("edges", 0),
                            "rejected": [], "idempotent_replay": True}
            if session is None:              # after the replay: an import that landed still answers
                await self._assert_writable(s, graph_id)
            if session is None and await s.scalar(select(EntityHeadORM.entity_id).where(
                    EntityHeadORM.graph_id == graph_id, EntityHeadORM.branch_id == main_id,
                    EntityHeadORM.is_tombstone.is_(False)).limit(1)) is not None:
                raise ConcurrencyError("bulk import only seeds an empty graph — this one already "
                                       "has entities; use sync to update it")

            rejected: List[dict] = []
            node_deltas: List[Delta] = []
            edge_src: List[tuple] = []
            urn_to_eid: Dict[str, str] = {}
            node_eids: set = set()

            for i, row in enumerate(rows):
                kind = (row or {}).get("kind")
                if kind == "node":
                    if not row.get("entityType"):
                        rejected.append({"row": i, "reason": "node missing entityType"})
                        continue
                    # One identity: a node is named by its urn when it brings no id, and a node
                    # that brings neither is given a urn:uuid that is its urn too. Minting
                    # (``scope``), it takes the id an import would give it.
                    if scope is not None:
                        eid = _derived_node_id(scope, row) or new_entity_id()
                    else:
                        eid = row.get("entity_id") or row.get("id") or row.get("urn") or new_entity_id()
                    if eid in node_eids:
                        rejected.append({"row": i, "reason": f"another node in this file is '{eid}'"})
                        continue
                    node_eids.add(eid)
                    payload = _sanitize_node_properties(
                        {k: v for k, v in row.items() if k not in ("kind", "id", "entity_id")})
                    if not payload.get("urn"):
                        payload["urn"] = eid
                    node_deltas.append(Delta(eid, "create", payload, None, content_hash(payload)))
                    if row.get("urn"):
                        urn_to_eid[row["urn"]] = eid
                    for own in (row.get("entity_id"), row.get("id")):     # the file's own names
                        if own:
                            urn_to_eid.setdefault(own, eid)
                    urn_to_eid[eid] = eid
                elif kind == "edge":
                    edge_src.append((i, row))
                else:
                    rejected.append({"row": i, "reason": f"unknown kind {kind!r}"})

            edge_deltas: List[Delta] = []
            edge_eids: set = set()
            for i, row in edge_src:
                et, src, tgt = row.get("edgeType"), row.get("source"), row.get("target")
                if not (et and src and tgt):
                    rejected.append({"row": i, "reason": "edge missing edgeType/source/target"})
                    continue
                seid, teid = urn_to_eid.get(src), urn_to_eid.get(tgt)
                if not (seid and teid):
                    rejected.append({"row": i, "reason": "edge endpoint not found"})
                    continue
                eid = (_derived_edge_id(scope, row, seid, teid, et) if scope is not None
                       else row.get("entity_id") or row.get("id") or new_entity_id())
                if eid in edge_eids:
                    rejected.append({"row": i, "reason": f"another edge in this file is '{eid}'"})
                    continue
                edge_eids.add(eid)
                payload = edge_payload_from_parts(edge_type=et, source_entity_id=seid,
                                                  target_entity_id=teid, row=row)
                edge_deltas.append(Delta(eid, "create", payload, None, content_hash(payload)))

            deltas = node_deltas + edge_deltas
            if not deltas:
                return {"commit_id": None, "ingested": 0, "rejected": rejected}

            new_seq = graph.main_head_commit_seq + 1
            main = await s.get(BranchORM, main_id)
            commit = CommitORM(
                graph_id=graph_id, branch_id=main_id, commit_seq=new_seq,
                parent_commit_id=main.head_commit_id, kind="import", message=message,
                actor=actor, **commit_provenance(actor), idempotency_key=idempotency_key,
                stats={"nodes": len(node_deltas), "edges": len(edge_deltas)},
            )
            s.add(commit)
            await s.flush()
            await self._bulk_insert_versions(s, graph_id, main_id, commit, node_deltas, edge_deltas, actor)
            main.head_commit_id = commit.id
            graph.main_head_commit_seq = new_seq
            if session is None:     # with one, it seeds a graph being enabled: `enabled` says so
                main_activity.note(s, graph, commit)
            commit.merkle_root = await self._commit_merkle(s, graph_id, main_id, commit, deltas)
            graph.updated_at = _now()
            ps = await s.get(ProjectionStateORM, graph_id)
            if ps is not None:
                ps.target_commit_seq = new_seq
            return {"commit_id": commit.id, "commit_seq": new_seq, "ingested": len(deltas),
                    "nodes": len(node_deltas), "edges": len(edge_deltas), "rejected": rejected}

    async def resync_from_provider(
        self, *, graph_id: str, provider, actor: str, source: str = "provider",
        strategy: str = "merge", resolutions: Optional[Mapping[str, Optional[dict]]] = None,
        containment_edge_types: Optional[Sequence[str]] = None, batch: int = 2000,
        allow_curation_risk: bool = False, allow_mass_delete: bool = False,
    ) -> Dict[str, object]:
        """Re-synchronize a versioned graph from its provider's CURRENT state, on demand —
        runnable at any time for any versioned graph (requirement: on-demand sync). Pages
        the provider's full snapshot (OUTSIDE the txn) and feeds it through the 3-way
        :meth:`sync_ingest`, so authoritative source changes land on ``main`` WITHOUT
        clobbering user edits (a field both sides changed conflicts unless
        ``strategy='external_wins'``). The projector then refreshes FalkorDB. The
        ``collect_provider_rows`` output shape (kind/urn/entityType for nodes;
        edgeType/source/target for edges) is exactly what ``sync_ingest`` consumes."""
        # Refuse BEFORE paging the provider. `collect_provider_rows` is the first of the six
        # whole-graph allocations, and by the time it has finished the process may already be
        # dead — so the check that saves us has to come before it, not inside sync_ingest's
        # transaction. (sync_ingest checks too: it is O(graph) for its OWN callers regardless
        # of how many rows they hand it.)
        await self._assert_syncable(graph_id)
        async with self._session() as s:      # nor for a graph that is not writable
            await self._assert_writable(s, graph_id)
        # A sync refused for curation at risk is refused whatever the provider holds, so ask
        # first. sync_ingest asks again under the lock.
        if not allow_curation_risk:
            async with self._session() as s:
                main_id = await self._main_branch_id(s, graph_id)
                human = await self._human_commit_in_sync_base(
                    s, graph_id, main_id, await self._last_sync_seq(s, graph_id, main_id))
            if human is not None:
                raise _curation_at_risk(human)
        from backend.app.providers.versioned_bootstrap import collect_provider_rows
        rows = await collect_provider_rows(provider, batch=batch)
        return await self.sync_ingest(
            graph_id=graph_id, rows=rows, actor=actor, source=source,
            strategy=strategy, resolutions=resolutions,
            containment_edge_types=containment_edge_types, message="resync from provider",
            allow_curation_risk=allow_curation_risk, allow_mass_delete=allow_mass_delete)

    async def bring_into_history(self, *, graph_id: str, client, rules, actor: str,
                                 strategy: str = "merge") -> Dict[str, object]:
        """Take what a customer's FalkorDB graph holds that history doesn't into ``main``, as
        one ``sync`` commit. ``client`` is the key the projection publishes into, read whole as
        the enable reads it (``BootstrapRunner.read_graph``, each type spelled by ``rules``). The
        caller has seen that key hold main — a fresh watermark, on a key the platform doesn't
        own — so every edit people made is in it and none reads back as an old value
        (``curation_at_risk`` does not apply). A field both people and the graph changed
        conflicts unless ``strategy='external_wins'``.

        Nothing is deleted from history: a node the graph lacks may be one a read missed, and a
        publish writes history back into the key. Identifiers several nodes in the graph share
        with different contents are left out (``duplicates``).

        The projector writes each type back in the graph's spelling of it, as read here and
        recorded (``physical_types``). A type the graph spells more than one way is refused
        (:class:`AmbiguousSpelling`): brought in, what one spelling holds would be written back
        as a copy under the other."""
        await self._assert_syncable(graph_id)       # before the read, as for any re-sync
        async with self._session() as s:
            await self._assert_writable(s, graph_id)
        from .bootstrap_worker import BootstrapRunner
        rows, spelled, clashes = await BootstrapRunner(None).read_graph(client, rules)
        twice = {t: s for kind in ("nodes", "edges") for t, s in spelled[kind].items() if len(s) > 1}
        if twice:
            raise AmbiguousSpelling(twice)
        await self._record_spelling(graph_id, spelled)
        await self._as_history_holds(graph_id, rows)
        result = await self.sync_ingest(
            graph_id=graph_id, rows=rows, actor=actor, source="provider", strategy=strategy,
            message="bring into history", holds_main=True, deletes=False)
        return {**result, "duplicates": sorted(clashes)[:200]}

    async def _record_spelling(self, graph_id: str, spelled: Mapping[str, Mapping[str, Set[str]]]
                               ) -> None:
        """Record, over what was recorded, a customer's graph's spelling of each type a read of
        it found spelled one way (``projection_state.physical_types``): the graph's own word is
        what the projector writes. A key the platform owns is spelled as declared."""
        from .reconcile import spelling_key
        async with self._session() as s:
            ps = await s.get(ProjectionStateORM, graph_id, with_for_update=True)
            if ps is None or ps.owns_falkor_graph:
                return
            types = {}
            for kind in ("nodes", "edges"):
                seen = {t: next(iter(v)) for t, v in (spelled.get(kind) or {}).items() if len(v) == 1}
                keys = {spelling_key(t) for t in seen}
                types[kind] = {t: v for t, v in ((ps.physical_types or {}).get(kind) or {}).items()
                               if spelling_key(t) not in keys}
                types[kind].update(seen)
            ps.physical_types = types

    async def _as_history_holds(self, graph_id: str, rows: List[dict]) -> None:
        """Make a FalkorDB graph's rows say what history would, so a sync of them holds only
        real changes. A field filled in empty (:data:`_FILLED_IN`) that the node's head doesn't
        hold is dropped; an edge whose id is also a node's is ``edge:<id>``, as the enable keys
        it (``bootstrap_worker._rekey``) — else it would take the node's place in the merge; and
        a type history holds the item as, in another casing (the ontology changed its own since),
        is history's. One indexed lookup per chunk."""
        async with self._session() as s:
            main_id = await self._main_branch_id(s, graph_id)
            nodes = [r for r in rows if r.get("kind") == "node" and r.get("urn")]
            for chunk in _chunks(nodes, 5000):
                held = dict((await s.execute(
                    select(NodeVersionORM.urn, NodeVersionORM.payload)
                    .join(EntityHeadORM, (EntityHeadORM.graph_id == NodeVersionORM.graph_id)
                          & (EntityHeadORM.head_version_id == NodeVersionORM.id))
                    .where(EntityHeadORM.graph_id == graph_id, EntityHeadORM.branch_id == main_id,
                           EntityHeadORM.is_tombstone.is_(False),
                           NodeVersionORM.urn.in_([r["urn"] for r in chunk])))).all())
                for r in chunk:
                    head = held.get(r["urn"])
                    for k, empty in (_FILLED_IN.items() if head is not None else ()):
                        if k in r and k not in head and r[k] == empty:
                            del r[k]
                    if head is not None and _same_type(head.get("entityType"), r.get("entityType")):
                        r["entityType"] = head["entityType"]
            named = {r["id"] for r in nodes if r.get("id")}       # a new node's id is its urn
            edges = [r for r in rows if r.get("kind") == "edge" and r.get("id")]
            for chunk in _chunks([r["id"] for r in edges if r["id"] not in named], 10000):
                named.update((await s.execute(select(EntityHeadORM.entity_id).where(
                    EntityHeadORM.graph_id == graph_id, EntityHeadORM.branch_id == main_id,
                    EntityHeadORM.entity_kind == "node",
                    EntityHeadORM.entity_id.in_(chunk)))).scalars())
            for r in edges:
                if r["id"] in named:
                    r["id"] = f"edge:{r['id']}"
            for chunk in _chunks([r["id"] for r in edges], 10000):
                typed = dict((await s.execute(
                    select(EntityHeadORM.entity_id, EdgeVersionORM.edge_type)
                    .join(EdgeVersionORM, (EdgeVersionORM.graph_id == EntityHeadORM.graph_id)
                          & (EdgeVersionORM.id == EntityHeadORM.head_version_id))
                    .where(EntityHeadORM.graph_id == graph_id, EntityHeadORM.branch_id == main_id,
                           EntityHeadORM.entity_kind == "edge",
                           EntityHeadORM.is_tombstone.is_(False),
                           EntityHeadORM.entity_id.in_(chunk)))).all())
                for r in edges:
                    if _same_type(typed.get(r["id"]), r.get("edgeType")):
                        r["edgeType"] = typed[r["id"]]

    async def _assert_syncable(self, graph_id: str) -> None:
        """Refuse a sync the machine cannot survive, with the number that proves it.

        See :class:`GraphTooLargeToSync`. The count is the only cheap thing in this operation:
        one indexed count against `entity_heads`, versus the several gigabytes the merge would
        otherwise ask for. Fail fast, fail honestly, change nothing."""
        limit = config.RESYNC_MAX_ENTITIES
        if limit <= 0:
            return                                      # explicitly disabled by an operator
        async with self._session() as s:
            main_id = await self._main_branch_id(s, graph_id)
            entities = await self._main_live_count(s, graph_id, main_id)
        if entities > limit:
            logger.warning(
                "refusing sync for graph %s: %d entities exceeds the %d limit (~%.1f GB)",
                graph_id, entities, limit, entities * _SYNC_BYTES_PER_ENTITY / 1_073_741_824)
            raise GraphTooLargeToSync(entities, limit)

    async def _main_live_count(self, s, graph_id: str, main_id: str) -> int:
        return await s.scalar(
            select(func.count()).select_from(EntityHeadORM).where(
                EntityHeadORM.graph_id == graph_id,
                EntityHeadORM.branch_id == main_id,
                EntityHeadORM.is_tombstone.is_(False),
            )) or 0

    async def _last_sync_seq(self, s, graph_id: str, main_id: str) -> int:
        """Main's newest import or sync commit: the seq a sync's merge base is read at."""
        return await s.scalar(select(CommitORM.commit_seq).where(
            CommitORM.graph_id == graph_id, CommitORM.branch_id == main_id,
            CommitORM.kind.in_(("import", "sync")),
        ).order_by(CommitORM.commit_seq.desc()).limit(1)) or 0

    async def _human_commit_in_sync_base(self, s, graph_id: str, main_id: str, last_seq: int):
        """The newest human commit on main OLDER than the last import or sync, or None.

        Not "any human commit since the last sync": those are outside the merge base, so the
        3-way merge keeps them as ours. The ones before it are IN the base, so a sync reads
        them as the source's old values and reverts them, and deletes what people created
        (AUTOVSHUMAN-01). Stop-gap until INGEST S1's source shadow becomes the base."""
        return (await s.execute(
            select(CommitORM.id, CommitORM.commit_seq, CommitORM.kind, CommitORM.actor,
                   CommitORM.created_at).where(
                CommitORM.graph_id == graph_id, CommitORM.branch_id == main_id,
                CommitORM.commit_seq < last_seq,
                CommitORM.kind.notin_(_MACHINE_COMMIT_KINDS),
            ).order_by(CommitORM.commit_seq.desc()).limit(1))).first()

    async def edge_payload_health(
        self, graph_id: str, *, sample_limit: int = 20
    ) -> Dict[str, object]:
        """Flag edges on ``main`` whose durable payload is in the pre-contract FLATTENED shape
        (user properties spread at the top level, ``confidence`` dropped) — i.e. graphs bootstrapped
        or synced before the serialization contract. A non-zero ``flattened`` count means the graph
        should be re-imported from its source via :meth:`resync_from_provider`
        (``strategy='external_wins'``) to recover properties AND confidence — iff the source still
        holds them. Keyset-paged over ``entity_heads`` (O(batch) memory). Returns
        ``{scanned, flattened, samples}`` with ``samples`` bounded to ``sample_limit``."""
        from .entity_serde import is_flattened_edge_payload
        scanned = 0
        flattened = 0
        samples: List[dict] = []
        async with self._session() as s:
            main_id = await self._main_branch_id(s, graph_id)
        if main_id is None:
            return {"scanned": 0, "flattened": 0, "samples": []}
        cursor = ""
        while True:
            async with self._session() as s:
                rows = (await s.execute(
                    select(EntityHeadORM.entity_id, EdgeVersionORM.payload).join(
                        EdgeVersionORM,
                        (EdgeVersionORM.graph_id == EntityHeadORM.graph_id)
                        & (EdgeVersionORM.id == EntityHeadORM.head_version_id),
                    ).where(
                        EntityHeadORM.graph_id == graph_id,
                        EntityHeadORM.branch_id == main_id,
                        EntityHeadORM.entity_kind == "edge",
                        EntityHeadORM.is_tombstone.is_(False),
                        EntityHeadORM.entity_id.collate("C") > cursor,
                    ).order_by(EntityHeadORM.entity_id.collate("C")).limit(2000)
                )).all()
            for eid, payload in rows:
                scanned += 1
                if is_flattened_edge_payload(payload or {}):
                    flattened += 1
                    if len(samples) < sample_limit:
                        samples.append({"entityId": eid,
                                        "edgeType": (payload or {}).get("edgeType")})
            if len(rows) < 2000:
                break
            cursor = rows[-1][0]
        return {"scanned": scanned, "flattened": flattened, "samples": samples}

    async def sync_ingest(
        self, *, graph_id: str, rows, actor: str, source: str = "external",
        idempotency_key: Optional[str] = None, message: str = "external sync",
        strategy: str = "merge", resolutions: Optional[Mapping[str, Optional[dict]]] = None,
        containment_edge_types: Optional[Sequence[str]] = None,
        allow_curation_risk: bool = False, allow_mass_delete: bool = False,
        holds_main: bool = False, deletes: bool = True, standard_ids: bool = False,
    ) -> Dict[str, object]:
        """Re-sync an authoritative/external snapshot into ``main`` as a single ``sync``
        commit **without clobbering user edits** (plan §D5). 3-way merge: base = the
        previous import/sync snapshot, ours = current main (the user's edits since),
        theirs = the external snapshot. A field both sides changed conflicts under
        ``strategy='merge'`` (resubmit with ``resolutions``) or takes the external value
        under ``strategy='external_wins'``. The snapshot is authoritative: an entity it
        drops is deleted if the user hadn't touched it. Idempotent on ``idempotency_key``.

        MEMORY: this reconstructs the whole graph several times over (base, ours, theirs,
        merged, plus the urn/edge match indexes), so it is O(graph) for EVERY caller — no
        matter how few rows they pass. Pushing a SINGLE row into a 7.7M-entity graph asks for
        ~30 GB just as surely as a full re-sync does. That is why the guard lives here and not
        only on the resync path. See :class:`GraphTooLargeToSync`.

        Two stop-gap refusals, each with an admin override that is named in the commit message
        and in the report's ``overrides``: :class:`CurationAtRisk` when main holds a human commit
        older than the last import or sync (``allow_curation_risk``), and
        :class:`MassDeleteBlocked` when the sync would delete more than
        max(``SYNC_DELETE_MAX_ABS``, ``SYNC_DELETE_MAX_FRACTION`` x live) entities
        (``allow_mass_delete``). ``holds_main``: the snapshot is the graph's own published key
        (:meth:`bring_into_history`), which nothing people did is missing from, so
        :class:`CurationAtRisk` does not apply. ``deletes=False``: the snapshot may be partial,
        so an entity it doesn't mention is left as it is.

        ``standard_ids`` (the API route): an entity the snapshot brings that main doesn't hold
        takes the id an import would give it (``_derived_node_id``, ``_derived_edge_id``). One
        that names an entity by an id it already has — whatever its format, from before, a
        ``urn:uuid`` in any case — is that entity, so it is updated or deleted as ever; a row with
        no urn that names one so is taken as it comes. A node a row with no urn makes carries its
        id as its urn, and the row finds it by that id next time, whatever urn it carries by then.
        One main deleted comes back under its id: a node by the urn it last had, an edge by the
        ends and type it last joined. An edge names a node of the snapshot by its urn or its own
        id."""
        await self._assert_syncable(graph_id)
        rows = list(rows)        # every attempt reads it; a spent iterator would delete everything
        scope = await self.identity_scope(graph_id) if standard_ids else None
        return await self._retry_seq(
            f"sync {graph_id}",
            lambda: self._sync_ingest_once(
                graph_id=graph_id, rows=rows, actor=actor, source=source,
                idempotency_key=idempotency_key, message=message, strategy=strategy,
                resolutions=resolutions, containment_edge_types=containment_edge_types,
                allow_curation_risk=allow_curation_risk, allow_mass_delete=allow_mass_delete,
                holds_main=holds_main, deletes=deletes, scope=scope))

    async def _sync_ingest_once(
        self, *, graph_id: str, rows, actor: str, source: str,
        idempotency_key: Optional[str], message: str, strategy: str,
        resolutions: Optional[Mapping[str, Optional[dict]]],
        containment_edge_types: Optional[Sequence[str]],
        allow_curation_risk: bool, allow_mass_delete: bool, holds_main: bool = False,
        deletes: bool = True, scope: Optional[str] = None,
    ) -> Dict[str, object]:
        """One attempt at :meth:`sync_ingest`, under the graph lock: the idempotent replay, the
        last sync and main's head are all read with main held still."""
        async with self._session() as s:
            await self._lock_graph(s, graph_id)
            await self._assert_not_bootstrapping(s, graph_id)
            graph = await s.get(GraphORM, graph_id)
            if graph is None:
                raise ValueError(f"unknown graph {graph_id}")
            main_id = await self._main_branch_id(s, graph_id)

            if idempotency_key:
                prior = await s.scalar(select(CommitORM).where(
                    CommitORM.graph_id == graph_id,
                    CommitORM.idempotency_key == idempotency_key,
                ))
                if prior is not None:
                    st = prior.stats or {}
                    return {"commit_id": prior.id, "commit_seq": prior.commit_seq,
                            "applied": st.get("nodes", 0) + st.get("edges", 0),
                            "rejected": [], "idempotent_replay": True}
            await self._assert_writable(s, graph_id)     # after the replay, as for bulk

            last_seq = await self._last_sync_seq(s, graph_id, main_id)
            # After the replay, so a retried key still answers; before any O(graph) work.
            overrides: List[str] = []
            human = (None if holds_main
                     else await self._human_commit_in_sync_base(s, graph_id, main_id, last_seq))
            if human is not None:
                if not allow_curation_risk:
                    raise _curation_at_risk(human)
                overrides.append("curation_at_risk")

            # BOUNDED. This used to be two full `_state_as_of` replays plus an `_external_state`
            # that indexed the whole of `ours` — six whole-graph structures resident at once, and
            # 2.03 GB of RSS measured to compute 808 changes on a 478k graph.
            #
            # It is exact to leave the rest out, for the same reason `_compute_merge_bounded`
            # gives on the PR path: an entity identical on all three sides contributes nothing to
            # `net_delta`. Here we can prove "identical" cheaply — if the external payload hashes
            # to what `entity_heads` already holds, then theirs == ours, and three_way_merge
            # returns ours whatever base was. So it is dropped the moment it is read.
            #
            # Deletions are the one thing that CANNOT be dropped, because they are defined by
            # ABSENCE: an entity the snapshot no longer mentions must be deleted, and you cannot
            # see an absence by looking at what is there. So the external id SET is kept (strings
            # only) and the live head is streamed against it.
            theirs, seen, rejected = await self._external_state_bounded(s, graph_id, main_id, rows,
                                                                        scope=scope)
            deletions = (await self._live_ids_absent_from(s, graph_id, main_id, seen)
                         if deletes else set())
            changed = set(theirs) | deletions | set(resolutions or {})
            base = await self._values_at(s, graph_id, main_id, changed, last_seq)
            ours = await self._values_at(s, graph_id, main_id, changed, graph.main_head_commit_seq)

            set_fields = frozenset(config.SET_FIELDS)
            res = dict(resolutions or {})
            merged: Dict[str, Optional[dict]] = {}
            conflicts: List[dict] = []
            overridden: List[dict] = []
            # `external_wins` is a FIELD-level policy, not an entity-level one. It used to be
            # `merged[eid] = theirs` — replacing the whole entity with the external payload and
            # discarding the field merge entirely. One disputed field therefore took the entire
            # entity down with it, silently deleting any curation the source had never heard of
            # (`businessOwner`, `classification`, …). It destroyed most where the graph was worth
            # most. Now the source wins the FIELDS it disputes; everything a human added that the
            # source never touched survives.
            policy = "theirs" if strategy == "external_wins" else "ours"
            # `changed` IS the union that matters — everything else is identical on all three
            # sides by construction (see the note above), and would net to zero anyway.
            for eid in sorted(changed):
                if eid in res:
                    merged[eid] = _normalize_resolution(res[eid])
                    continue
                out = three_way_merge(base.get(eid), ours.get(eid), theirs.get(eid), set_fields,
                                      on_conflict=policy)
                merged[eid] = out.merged
                for c in out.conflicts:
                    row = {
                        "entity_id": eid, "path": list(c.path),
                        "base": c.base, "ours": c.ours, "theirs": c.theirs, "kind": c.kind,
                    }
                    # Under external_wins the conflict is not an error to resolve — it is a
                    # RECEIPT. Overwriting someone's work is allowed; doing it silently is not,
                    # so the caller gets back exactly which edits the source overruled.
                    (overridden if policy == "theirs" else conflicts).append(row)
            if conflicts:
                raise MergeConflict(conflicts)
            if overridden:
                logger.info("sync overrode %d user edit(s) on graph %s (external_wins)",
                            len(overridden), graph_id)

            _collapse_empty_payloads(merged)                            # {} → tombstone before guards
            # `merged` is now SPARSE, and the three guards below only reason about entities that
            # are IN the dict. Without this, a node deleted by the source would not cascade to an
            # edge the snapshot never mentioned (dangling edge = corruption), and an edge between
            # two unchanged nodes would trip a false "dangling endpoint" error because neither
            # endpoint is in the dict. Hydrating the live neighbourhood is how the PR merge path
            # already solves exactly this — do NOT try to window the cascades themselves; that is
            # where a silent, data-losing bug would come from. Bounded by the degree of the
            # deleted nodes, never by the graph.
            await self._hydrate_merge_neighborhood(s, graph_id, main_id, merged, ours)
            self._cascade_containment(merged, containment_edge_types)   # drop orphaned descendants
            self._cascade_incident_edges(merged)                        # then their dangling edges
            self._assert_referential_integrity(merged)
            deltas = net_delta(ours, merged)                 # changes to apply on top of current main
            if not deltas:
                return {"commit_id": None, "commit_seq": graph.main_head_commit_seq,
                        "applied": 0, "rejected": rejected, "idempotent_replay": False,
                        # WHICH user edits the source overruled. Overwriting a
                        # person's work is allowed; doing it silently is not.
                        "overridden": overridden[:200], "overrides": overrides}

            # Counts the cascaded deletes too: that is what lands.
            deletes = sum(1 for d in deltas if d.op == "delete")
            if deletes > config.SYNC_DELETE_MAX_ABS:
                live = await self._main_live_count(s, graph_id, main_id)
                limit = max(config.SYNC_DELETE_MAX_ABS, int(config.SYNC_DELETE_MAX_FRACTION * live))
                if deletes > limit:
                    if not allow_mass_delete:
                        raise MassDeleteBlocked(
                            deletes, limit,
                            f"this sync would delete {deletes:,} of {live:,} entities (limit "
                            f"{limit:,}). A snapshot that is missing rows reads as 'the source "
                            "deleted them'. A workspace admin can re-run with allowMassDelete.",
                            live=live)
                    overrides.append("mass_delete")
            if overrides:
                message = f"{message} (admin override: {', '.join(overrides)})"
                logger.warning("sync on graph %s by %s proceeded under admin override: %s",
                               graph_id, actor, overrides)

            kind_by_entity = {eid: ("edge" if _is_edge_payload(p) else "node")
                              for eid, p in ours.items() if p is not None}
            kind_by_entity.update({eid: ("edge" if _is_edge_payload(p) else "node")
                                   for eid, p in merged.items() if p is not None})

            new_seq = graph.main_head_commit_seq + 1
            main = await s.get(BranchORM, main_id)
            commit = CommitORM(
                graph_id=graph_id, branch_id=main_id, commit_seq=new_seq,
                parent_commit_id=main.head_commit_id, kind="sync", message=message,
                actor=actor, **commit_provenance(actor), idempotency_key=idempotency_key, change_reason=source,
            )
            s.add(commit)
            await s.flush()
            await self._write_deltas(s, graph_id, main_id, commit, deltas, kind_by_entity, actor)
            main.head_commit_id = commit.id
            graph.main_head_commit_seq = new_seq
            main_activity.note(s, graph, commit)
            commit.merkle_root = await self._commit_merkle(s, graph_id, main_id, commit, deltas)
            graph.updated_at = _now()
            commit.stats = _delta_stats(deltas)
            ps = await s.get(ProjectionStateORM, graph_id)
            if ps is not None:
                ps.target_commit_seq = new_seq
            return {"commit_id": commit.id, "commit_seq": new_seq,
                    "applied": len(deltas), "rejected": rejected, "idempotent_replay": False,
                        # WHICH user edits the source overruled. Overwriting a
                        # person's work is allowed; doing it silently is not.
                        "overridden": overridden[:200], "overrides": overrides}

    async def _external_state_bounded(self, s, graph_id: str, main_id: str, rows,
                                      scope: Optional[str] = None):
        """`_external_state`, without holding the graph. ``scope``: what main doesn't hold takes
        an id as an import mints it (:meth:`sync_ingest`'s ``standard_ids``).

        Returns ``(theirs, seen, rejected)`` where

        * ``theirs`` — {entity_id: payload} for ONLY the rows that can produce a delta, i.e.
          those that are new, or whose payload differs from what main already holds;
        * ``seen``   — every external entity id, including the discarded ones. This set is the
          price of authoritative deletion and cannot be avoided: an entity the snapshot no longer
          mentions must be DELETED, and you cannot see an absence by looking at what is present.
          Strings only — a few tens of MB at 478k, versus the gigabytes the payloads cost.

        The discard rule is exact, not a heuristic. If the external payload hashes to what
        ``entity_heads`` already holds then theirs == ours, and ``three_way_merge(base, X, X)``
        returns X for any base: no conflict, no delta, nothing to do. A tombstoned head is never
        discarded — there, "same hash" would mean the user DELETED something the source still has,
        which is a real decision the merge has to make.

        The old code instead built ``urn_index`` and ``edge_index`` by iterating the whole of
        ``ours``, which is what made even a ONE-ROW /sync call O(graph).
        """
        # The SAME hash the write path stamps onto entity_heads (`_write_deltas` → merkle
        # .content_hash). If it were a different function the discard rule would be silently
        # wrong: every entity would look changed, or worse, changed ones would look identical.
        _ch = content_hash

        rows = list(rows)
        theirs: Dict[str, dict] = {}
        seen: set = set()
        rejected: List[dict] = []

        # ── nodes ────────────────────────────────────────────────────────────
        node_rows = [(i, r) for i, r in enumerate(rows) if (r or {}).get("kind") == "node"]
        # The urn a row's node carries: its own, or — minting, for a row with none — the id it
        # derives, which a node made from that row carries as its urn.
        keys = {i: r.get("urn") or (_derived_node_id(scope, r) if scope is not None else None)
                for i, r in node_rows}
        known = await self._heads_by_urn(s, graph_id, main_id, keys.values())   # urn -> (eid, hash, tomb)
        # Minting: the deleted nodes whose urn it last was, and which of the ids a row not found by
        # its urn could be named by main holds — its own id (an entity made before, kept whatever
        # its format) and the one it would mint (a urn:uuid it brings, in canonical form).
        held: set = set()
        gone: Dict[str, set] = {}
        if scope is not None:
            gone = await self._deleted_by(s, graph_id, main_id, NodeVersionORM, ("urn",),
                                          {k for k in keys.values() if k and k not in known})
            held = await self._heads_present(s, graph_id, main_id, {
                v for i, r in node_rows if keys[i] not in known
                for v in (r.get("entity_id"), r.get("id"), _derived_node_id(scope, r)) if v})
        urn_to_eid: Dict[str, str] = {}
        for i, row in node_rows:
            if not row.get("entityType"):
                rejected.append({"row": i, "reason": "node missing entityType"})
                continue
            urn = row.get("urn")
            hit = known.get(keys[i]) if keys[i] else None
            payload = _sanitize_node_properties(
                {k: v for k, v in row.items() if k not in ("kind", "id", "entity_id")})
            given = row.get("entity_id") or row.get("id")
            named = next((v for v in (given, uuid_urn(given)) if v and v in held), None)
            if hit or scope is None:
                # A new node is named by its urn, as the bootstrap names every node; an earlier
                # sync's ``sync:<urn>`` is found by its urn (``known``) and kept.
                eid = (hit[0] if hit else None) or given or urn
            elif named:                        # an entity it names by the id it has
                eid = named
            elif not urn and keys[i] in held:  # the node it made, whatever urn it carries now
                eid = keys[i]
            else:
                eid = _id_to_take(_derived_node_id(scope, row), gone.get(keys[i]) or set(), held)
            # A node with no urn carries the id its row derives, which finds it next time; one the
            # row names by an id from before is taken as the row comes, as it always was.
            if scope is not None and not urn and (hit or not named):
                payload["urn"] = keys[i] or eid
            if not eid:                        # neither a urn nor an id: a urn:uuid for both
                eid = new_entity_id()
                payload["urn"] = eid
            seen.add(eid)
            if urn:
                urn_to_eid[urn] = eid
            for own in (row.get("entity_id"), row.get("id")):     # the row's own names, in any case
                for name in (own, uuid_urn(own)):
                    if name:
                        urn_to_eid[name] = eid
            urn_to_eid[eid] = eid
            if hit and not hit[2] and hit[1] == _ch(payload):
                continue                       # identical to what we hold → cannot produce a delta
            theirs[eid] = payload

        # ── edges ────────────────────────────────────────────────────────────
        edge_rows = [(i, r) for i, r in enumerate(rows) if (r or {}).get("kind") == "edge"]
        # Endpoints the node pass did not resolve (an edge may reference a node the snapshot
        # doesn't re-send). Batch-look those up rather than indexing the whole graph.
        need = {u for _, r in edge_rows for u in (r.get("source"), r.get("target"))
                if u and u not in urn_to_eid}
        for urn, hit in (await self._heads_by_urn(s, graph_id, main_id, list(need))).items():
            urn_to_eid[urn] = hit[0]

        triples = []
        for _, r in edge_rows:
            se, te = urn_to_eid.get(r.get("source")), urn_to_eid.get(r.get("target"))
            if se and te and r.get("edgeType"):
                triples.append((se, te, r["edgeType"]))
        by_triple = await self._heads_by_edge_triple(s, graph_id, main_id, triples)
        held = set()
        gone = {}
        if scope is not None:
            minted = {}                        # row → the id it would mint, if main lacks it
            for i, r in edge_rows:
                se, te, et = urn_to_eid.get(r.get("source")), urn_to_eid.get(r.get("target")), r.get("edgeType")
                if se and te and et and (se, te, et) not in by_triple:
                    minted[i] = _derived_edge_id(scope, r, se, te, et)
            held = await self._heads_present(s, graph_id, main_id, {
                v for i, r in edge_rows if i in minted
                for v in (r.get("entity_id"), r.get("id"), minted[i]) if v})
            # The deleted edges that last joined those ends with that type.
            gone = await self._deleted_by(
                s, graph_id, main_id, EdgeVersionORM, ("source_entity_id", "target_entity_id", "edge_type"),
                {t for t in triples if t not in by_triple})

        for i, row in edge_rows:
            et, src, tgt = row.get("edgeType"), row.get("source"), row.get("target")
            if not (et and src and tgt):
                rejected.append({"row": i, "reason": "edge missing edgeType/source/target"})
                continue
            seid, teid = urn_to_eid.get(src), urn_to_eid.get(tgt)
            if not (seid and teid):
                rejected.append({"row": i, "reason": "edge endpoint not found"})
                continue
            hit = by_triple.get((seid, teid, et))
            given = row.get("entity_id") or row.get("id")
            named = next((v for v in (given, uuid_urn(given)) if v and v in held), None)
            if hit or scope is None:
                eid = (hit[0] if hit else None) or given or f"sync:e:{seid}->{teid}:{et}"
            elif named:                        # an edge it names by the id it has
                eid = named
            else:
                eid = _id_to_take(_derived_edge_id(scope, row, seid, teid, et),
                                  gone.get((seid, teid, et)) or set(), held)
            payload = edge_payload_from_parts(edge_type=et, source_entity_id=seid,
                                              target_entity_id=teid, row=row)
            seen.add(eid)
            if hit and not hit[2] and hit[1] == _ch(payload):
                continue
            theirs[eid] = payload

        return theirs, seen, rejected

    async def resolve_identities(self, *, graph_id: str, identifier: str,
                                 values: Sequence[str]) -> List[Dict[str, object]]:
        """What each of ``values`` names on ``main``, as an import naming ``identifier`` finds a
        row's entity (doc 08 §3b), without importing anything: ``{value, status, entityId}`` with
        ``status`` ``found``, ``none`` or ``duplicate`` (``entityIds``: the live nodes holding it).
        ``entity_id``: a live entity of that id. ``urn``: the live nodes whose urn it is, else the
        live node an import derived from it. On a fork both read its main as an import into it
        does: its own rows, then its parent's at the fork point. ``prop.<name>``: the live nodes
        holding it, by the property's index (:mod:`.import_export.keys`), caught up first;
        ``NotIndexed`` before an import has built it, ``NotOnAFork`` on a fork.
        ``prop.<name>,urn``: by the property, then — a value no node holds as it — as a urn. Values
        compare as an import's keys do (trimmed text)."""
        from .import_export import keys as matching
        from .import_export.resolve import key_value, pointer_id, pointer_seed
        asked = {v: key_value(v) for v in values}
        wanted = sorted({k for k in asked.values() if k})
        holders: Dict[str, set] = {}
        async with self._session() as s:
            main_id = await self._main_branch_id(s, graph_id)

            # Main as a read composes it: on a fork, its own rows, then its parent's at the fork point.
            async def live(ids):
                state = await self._current_skeletons(s, graph_id, main_id, set(ids))
                return {e for e, skeleton in state.items() if skeleton is not None}

            async def by_urn(values):
                carried = await self._holders_by_urn(s, graph_id, main_id, set(values))
                state = await self._current_skeletons(
                    s, graph_id, main_id, {e for ids in carried.values() for e in ids})
                for urn, ids in carried.items():
                    on = {e for e in ids if (state.get(e) or {}).get("urn") == urn}
                    if on:
                        holders[urn] = on
                rest = [v for v in values if v not in holders]
                if rest:
                    scope = await self.identity_scope(graph_id)
                    derived = {pointer_id(scope, pointer_seed(v)): v for v in rest}
                    for eid in await live(derived):
                        holders[derived[eid]] = {eid}

            if identifier == "entity_id":
                found = await live(wanted)
                holders = {v: {v} for v in wanted if v in found}
            elif identifier == "urn":
                await by_urn(wanted)
            else:
                from .import_export import identifier as identifiers
                name = identifiers.property_of(identifier)
                await matching.ensure_ready(graph_id, name)
                for v, held in (await matching.lookup(graph_id, name, wanted)).items():
                    on = {e for e, is_live in held if is_live}
                    if on:
                        holders[v] = on
                if identifiers.falls_back(identifier):      # what no node holds as it, by its urn
                    await by_urn([v for v in wanted if v not in holders])
        out: List[Dict[str, object]] = []
        for v, k in asked.items():
            ids = sorted(holders.get(k, ())) if k else []
            status = "found" if len(ids) == 1 else "duplicate" if ids else "none"
            out.append({"value": v, "status": status, "entityId": ids[0] if len(ids) == 1 else None,
                        **({"entityIds": ids} if len(ids) > 1 else {})})
        return out

    async def _heads_present(self, s, graph_id: str, main_id: str, ids) -> set:
        """Those of ``ids`` main holds a head of, live or deleted. O(ids), by primary key."""
        out: set = set()
        for chunk in _chunks([i for i in dict.fromkeys(ids) if i], 5000):
            out.update((await s.execute(select(EntityHeadORM.entity_id).where(
                EntityHeadORM.graph_id == graph_id, EntityHeadORM.branch_id == main_id,
                EntityHeadORM.entity_id.in_(list(chunk))))).scalars())
        return out

    async def _heads_by_urn(self, s, graph_id: str, main_id: str, urns):
        """urn → (entity_id, content_hash, is_tombstone) at main's head. O(urns), via ix_nv_urn."""
        out: Dict[str, tuple] = {}
        uniq = [u for u in dict.fromkeys(urns) if u]
        for chunk in _chunks(uniq, 5000):
            rows = (await s.execute(
                select(NodeVersionORM.urn, EntityHeadORM.entity_id,
                       EntityHeadORM.content_hash, EntityHeadORM.is_tombstone)
                .join(NodeVersionORM,
                      (NodeVersionORM.graph_id == EntityHeadORM.graph_id)
                      & (NodeVersionORM.id == EntityHeadORM.head_version_id))
                .where(EntityHeadORM.graph_id == graph_id,
                       EntityHeadORM.branch_id == main_id,
                       NodeVersionORM.urn.in_(list(chunk)))
            )).all()
            for urn, eid, ch, tomb in rows:
                out[urn] = (eid, ch, bool(tomb))
        return out

    async def _heads_by_edge_triple(self, s, graph_id: str, main_id: str, triples):
        """(source, target, type) → (entity_id, content_hash, is_tombstone). O(triples).

        Edge identity in a sync is the endpoint triple, not a urn — the same keying the old
        `_external_state` used, except that one built the whole index in memory."""
        out: Dict[tuple, tuple] = {}
        uniq = list(dict.fromkeys(triples))
        for chunk in _chunks(uniq, 3000):
            rows = (await s.execute(
                select(EdgeVersionORM.source_entity_id, EdgeVersionORM.target_entity_id,
                       EdgeVersionORM.edge_type, EntityHeadORM.entity_id,
                       EntityHeadORM.content_hash, EntityHeadORM.is_tombstone)
                .join(EdgeVersionORM,
                      (EdgeVersionORM.graph_id == EntityHeadORM.graph_id)
                      & (EdgeVersionORM.id == EntityHeadORM.head_version_id))
                .where(EntityHeadORM.graph_id == graph_id,
                       EntityHeadORM.branch_id == main_id,
                       tuple_(EdgeVersionORM.source_entity_id,
                              EdgeVersionORM.target_entity_id,
                              EdgeVersionORM.edge_type).in_(list(chunk)))
            )).all()
            for se, te, et, eid, ch, tomb in rows:
                out[(se, te, et)] = (eid, ch, bool(tomb))
        return out

    async def _deleted_by(self, s, graph_id: str, main_id: str, model, columns: Sequence[str],
                          keys) -> Dict[Any, set]:
        """key → the entities deleted on main whose last live version held it in ``columns`` (a
        node's urn; an edge's ends and type, as a tuple). A delete's version holds none, so the
        lookups through the head (:meth:`_heads_by_urn`, :meth:`_heads_by_edge_triple`) miss them.
        O(keys): each step seeks by index, its keys bound as arrays — the entities whose rows held
        a key (``ix_nv_urn``; an edge's by both ends, ``ix_ev_source`` and ``ix_ev_target``), those
        of them deleted (by primary key), then their last live versions (``ix_*_entity_hist``) —
        and is planned for its graph and keys each time. The generic plan a prepared statement
        comes to after five runs takes ``graph_id = $1`` for a few rows, so it reads the whole
        graph and tests each row against every key."""
        cols = [getattr(model, c) for c in columns]
        carriers = select(model.entity_id, *cols).where(
            model.graph_id == graph_id, model.branch_id == main_id,
            *(c == any_(bindparam(f"k{n}", type_=ARRAY(Text))) for n, c in enumerate(cols))).distinct()
        last = (select(model.entity_id, *cols)
                .where(model.graph_id == graph_id, model.branch_id == main_id,
                       model.entity_id == any_(bindparam("ids", type_=ARRAY(Text))),
                       model.op != "delete")
                .order_by(model.entity_id, model.commit_seq.desc(), model.created_at.desc())
                .distinct(model.entity_id))

        def key_of(vals):
            return vals[0] if len(vals) == 1 else tuple(vals)

        out: Dict[Any, set] = {}
        keys = list(dict.fromkeys(k for k in keys if k))
        if not keys:
            return out
        was = await s.scalar(text("SELECT current_setting('plan_cache_mode')"))
        await s.execute(_PLAN_CACHE_MODE, {"mode": "force_custom_plan"})     # put back below
        for chunk in _chunks(keys, _IN_LIST_MAX):
            wanted = set(chunk)
            parts = zip(*chunk) if len(cols) > 1 else [chunk]
            carried = {eid for eid, *vals in (await s.execute(
                carriers, {f"k{n}": sorted(set(p)) for n, p in enumerate(parts)})).all()
                if key_of(vals) in wanted}
            deleted = [e for e, live in (await self._heads_live(s, graph_id, main_id, carried)).items()
                       if not live]
            for ids in _chunks(deleted, _IN_LIST_MAX):
                for eid, *vals in (await s.execute(last, {"ids": list(ids)})).all():
                    if key_of(vals) in wanted:
                        out.setdefault(key_of(vals), set()).add(eid)
        await s.execute(_PLAN_CACHE_MODE, {"mode": was})
        return out

    async def _live_ids_absent_from(self, s, graph_id: str, main_id: str, seen: set) -> set:
        """Live entities on main the snapshot no longer mentions — i.e. the DELETIONS.

        Streamed in keyset windows and membership-tested against `seen`, so main's head is never
        held in memory. This is the one thing a bounded sync cannot dodge: absence is only visible
        by looking at everything present and subtracting. Get it wrong and the sync silently stops
        deleting, which is the failure nobody notices until the graph is quietly wrong.
        """
        gone: set = set()
        after = ""
        while True:
            rows = (await s.execute(
                select(EntityHeadORM.entity_id)
                .where(EntityHeadORM.graph_id == graph_id,
                       EntityHeadORM.branch_id == main_id,
                       EntityHeadORM.is_tombstone.is_(False),
                       EntityHeadORM.entity_id > after)
                .order_by(EntityHeadORM.entity_id)
                .limit(20000)
            )).all()
            if not rows:
                return gone
            for (eid,) in rows:
                if eid not in seen:
                    gone.add(eid)
            after = rows[-1][0]

    @staticmethod
    def _external_state(rows, ours: Mapping[str, Optional[dict]]):
        """Parse external rows into a desired ``{entity_id: payload}`` state, matching
        each row to an EXISTING main entity so a re-sync updates in place rather than
        duplicating: nodes by ``urn``, edges by ``(source, target, edgeType)``. New
        external entities get a stable id. Returns ``(state, rejected)``."""
        urn_index: Dict[str, str] = {}
        edge_index: Dict[tuple, str] = {}
        for eid, p in ours.items():
            if p is None:
                continue
            if _is_edge_payload(p):
                edge_index[(p.get("sourceEntityId"), p.get("targetEntityId"), p.get("edgeType"))] = eid
            elif p.get("urn"):
                urn_index[p["urn"]] = eid

        theirs: Dict[str, dict] = {}
        rejected: List[dict] = []
        urn_to_eid: Dict[str, str] = {}
        for i, row in enumerate(rows):
            if (row or {}).get("kind") != "node":
                continue
            if not row.get("entityType"):
                rejected.append({"row": i, "reason": "node missing entityType"})
                continue
            urn = row.get("urn")
            eid = (urn_index.get(urn) or row.get("entity_id") or row.get("id")
                   or (f"sync:{urn}" if urn else new_entity_id()))
            payload = _sanitize_node_properties(
                {k: v for k, v in row.items() if k not in ("kind", "id", "entity_id")})
            theirs[eid] = payload
            if urn:
                urn_to_eid[urn] = eid
            if row.get("id"):
                urn_to_eid[row["id"]] = eid
            urn_to_eid[eid] = eid

        for i, row in enumerate(rows):
            if (row or {}).get("kind") != "edge":
                continue
            et, src, tgt = row.get("edgeType"), row.get("source"), row.get("target")
            if not (et and src and tgt):
                rejected.append({"row": i, "reason": "edge missing edgeType/source/target"})
                continue
            seid = urn_to_eid.get(src) or urn_index.get(src)
            teid = urn_to_eid.get(tgt) or urn_index.get(tgt)
            if not (seid and teid):
                rejected.append({"row": i, "reason": "edge endpoint not found"})
                continue
            eid = (edge_index.get((seid, teid, et)) or row.get("entity_id")
                   or row.get("id") or f"sync:e:{seid}->{teid}:{et}")
            payload = edge_payload_from_parts(edge_type=et, source_entity_id=seid,
                                              target_entity_id=teid, row=row)
            theirs[eid] = payload
        return theirs, rejected

    async def _retry_seq(self, label: str, fn):
        """Run ``fn`` — an async thunk that opens its OWN session, RE-FETCHES state, and
        commits — retrying with bounded, full-jitter backoff when it lost to a concurrent
        writer: a ``commit_seq`` unique-constraint collision, a head CAS miss, or a lock not
        granted within ``GRAPH_LOCK_TIMEOUT_MS`` (:class:`LockBusy`). Because the whole body
        re-runs on each attempt, the write is always recomputed against the current head: this
        fixes both the crash (unhandled ``IntegrityError``) AND the read-stale-then-write race
        where a merge computed against a stale ``main`` would otherwise silently drop
        intervening edits. Raises :class:`ContentionExhausted` (503, retryable) when every
        attempt lost."""
        for attempt in range(config.COMMIT_MAX_RETRIES):
            try:
                return await fn()
            except (DBAPIError, _StaleHead, LockBusy) as exc:
                if isinstance(exc, ContentionExhausted):   # an inner retry gave up: not again
                    raise
                # Only a unique-key race is "the branch moved": any other integrity error (a
                # check or a not-null) fails the same way every time, and re-running a large
                # import window or publish for it only multiplies the work. Of the other database
                # errors, a deadlock, a serialization failure and a lock wait that ran out of its
                # lock_timeout outside _bounded_lock (55P03) lost to a concurrent writer too.
                state = getattr(getattr(exc, "orig", None), "sqlstate", None)
                if isinstance(exc, IntegrityError) and state not in (None, "23505"):
                    raise
                if (isinstance(exc, DBAPIError) and not isinstance(exc, IntegrityError)
                        and state not in _RETRYABLE_SQLSTATES):
                    raise
                # IntegrityError = commit_seq collision; _StaleHead = per-entity head CAS miss;
                # LockBusy = another writer still holds the lock. All mean "the branch moved (or is
                # moving) under us" — re-run the thunk, which re-reads current state and recomputes
                # (auto-rebase / 3-way merge) against the new head.
                if attempt + 1 >= config.COMMIT_MAX_RETRIES:
                    raise ContentionExhausted(f"{label}: every attempt lost to a concurrent "
                                              "writer; try again") from exc
                # Full jitter: writers that collided once do not collide again in lockstep.
                await asyncio.sleep(random.uniform(0, min(2.0, 0.02 * (2 ** attempt))))

    @staticmethod
    async def _bounded_lock(s, stmt, what: str):
        """Execute the lock-taking ``stmt``, waiting at most ``GRAPH_LOCK_TIMEOUT_MS`` for the
        lock: a wait that runs out (SQLSTATE 55P03) is :class:`LockBusy`, which ``_retry_seq``
        retries. The timeout is ``SET LOCAL`` (``set_config(..., true)``), so it holds for the
        rest of the transaction and ends with it."""
        ms = config.GRAPH_LOCK_TIMEOUT_MS
        await s.execute(_SET_LOCK_TIMEOUT, {"ms": str(ms)})
        try:
            return await s.execute(stmt)
        except DBAPIError as exc:
            if getattr(exc.orig, "sqlstate", None) != "55P03":
                raise
            raise LockBusy(f"{what} is busy with another change; try again shortly",
                           retry_after=max(1, ms // 1000)) from exc

    @staticmethod
    async def _lock_graph(s, graph_id: str) -> None:
        """Serialize same-graph main-advancing writes (publish, merge, revert, restore, sync,
        bulk import, and apply_ops on main) with a transaction-scoped Postgres advisory lock
        (auto-released at commit/rollback). Acquire it BEFORE reading ``main`` head/state so the
        write composes against the current main; different graphs never contend, so this adds no
        cross-graph latency and makes the commit-seq retry converge in ~1 attempt. The wait is
        bounded (:meth:`_bounded_lock`)."""
        await GraphVersioningService._bounded_lock(
            s, select(func.pg_advisory_xact_lock(func.hashtext(graph_id))), f"graph {graph_id}")

    @staticmethod
    async def _lock_lifecycle(s, graph_id: str, *, shared: bool = False) -> None:
        """Take the graph's lifecycle key for the transaction: ``shared`` for a draft writer,
        before :meth:`_assert_writable`; exclusive for a transition (freeze, trash, restore, a purge
        queued), before :meth:`_lock_graph` and the row. Row locks let each new FOR KEY SHARE past a
        waiting FOR UPDATE, so overlapping draft saves could hold a transition off for ever; this
        key's queue is fair, so the saves that ask after a transition wait for it. Main writers do
        not take it: they hold the graph lock, which a transition takes after this key. The wait is
        bounded (:meth:`_bounded_lock`)."""
        take = func.pg_advisory_xact_lock_shared if shared else func.pg_advisory_xact_lock
        await GraphVersioningService._bounded_lock(
            s, select(take(func.hashtext(f"gvlifecycle:{graph_id}"))), f"graph {graph_id}")

    @staticmethod
    async def _lock_move(s, graph_id: str, *, shared: bool = False) -> None:
        """The lock a move of the graph's data source holds (exclusive, after :meth:`_lock_graph`)
        and a job's creation takes ``shared``: jobs fence against a move without waiting on main
        writers or on each other. The wait is bounded (:meth:`_bounded_lock`)."""
        lock = func.pg_advisory_xact_lock_shared if shared else func.pg_advisory_xact_lock
        await GraphVersioningService._bounded_lock(
            s, select(lock(func.hashtext(f"gvmove:{graph_id}"))), f"graph {graph_id}")

    @staticmethod
    async def _lock_branch(s, graph_id: str, branch_id: str) -> BranchORM:
        """Take a branch's row lock for the transaction and return the row as committed. Every
        writer of one draft (apply_ops, stage, checkpoint, pull, claim, abandon) serializes here,
        so a writer that waited sees what the holder committed, a closed status included. FOR NO
        KEY UPDATE: inserts that reference the branch (its members) do not wait on it. Scoped to
        the graph, so another graph's draft is unknown here. The wait is bounded
        (:meth:`_bounded_lock`)."""
        branch = (await GraphVersioningService._bounded_lock(
            s,
            select(BranchORM).where(BranchORM.id == branch_id, BranchORM.graph_id == graph_id)
            .with_for_update(key_share=True).execution_options(populate_existing=True),
            f"draft {branch_id}",
        )).scalar_one_or_none()
        if branch is None:
            raise ValueError("unknown branch")
        return branch

    async def apply_ops(
        self, *, graph_id: str, ops: Sequence[Mapping], actor: str,
        message: str = "edit", branch_id: Optional[str] = None,
        containment_edge_types: Optional[Sequence[str]] = None,
        ontology_rules: Optional[OntologyRules] = None,
        on_commit: Optional[Callable[[Any], Awaitable[None]]] = None,
        allow_main: bool = False,
        node_identity: Optional[ResolvedNodeIdentity] = None,
        from_client: bool = False,
        exact_types: bool = False,
        known: Optional[KnownState] = None,
    ) -> Optional[str]:
        """Apply create/update/delete ops as ONE audited commit (default on ``main``) —
        the 'versioned write' primitive behind provider write-through, so an ordinary
        graph write becomes a durable, attributed commit without a draft round-trip.
        Each op is ``{op, entity_kind, entity_id, payload}``. Returns the commit id, or
        ``None`` if the ops are a no-op against current state.

        Cost is **O(ops)**, not O(graph): it resolves only the affected entities' current
        values (``_current_values``), cascades node deletes to their live incident edges
        via a bounded degree query (``_incident_live_edges``), and checks referential
        integrity only for the edges this commit writes — never composing full state.

        Concurrent writers to the same branch race for the next ``commit_seq``; on the
        unique-constraint collision this retries (bounded backoff) before giving up with
        :class:`ContentionExhausted`. Under ``strict`` ontology enforcement the written
        entities are validated (the write-through gate, parity with publish/stage).

        ``on_commit(session)``, when given, is awaited at the end of the batch's transaction, in
        its session — after the commit is written, or when the ops turn out to change nothing —
        so what the caller records with it lands or rolls back WITH the batch: an import window's
        row resolutions and its job checkpoint. A retry re-runs it with the batch; anything it
        raises rolls the batch back and propagates.

        A ``branch_id`` that names main (its id or ``'main'``) raises :class:`MainWriteForbidden`
        unless ``allow_main``: a caller that writes drafts must never be handed main. A draft that
        is not open raises :class:`BranchNotOpen`, and someone else's private draft
        :class:`NotDraftOwner`.

        ``node_identity``, the data source's resolved mapping, keeps each written node's own
        name and identity properties in step with its ``displayName`` / ``urn``
        (``node_identity.bind_node_write``); a node create op marked ``minted`` had its urn
        minted for this write. ``None`` binds nothing.

        ``from_client``: the ops are a client's — the canvas, the graph API — which names a node
        by its urn. An op id, a move's parent or an edge's end that is no entity id but the urn of
        one live node is resolved to that node (a create, to the one deleted node holding it: a
        restore); a urn several live nodes carry is refused (:class:`AmbiguousUrn`). A create
        never replaces a live entity (:class:`EntityExists`), and an edge create needs both ends
        (:class:`EdgeEndsMissing`). An import and the system's own writes leave it off.

        ``exact_types``: each property an update sends is written as sent, kind and all, where a
        save keeps a stored value sent back in a lossier form (``property_patch``) — a bulk
        property job's writes, which the server computed and whose kind is the one asked for.

        ``known``: what the caller read of the draft for these ops (:class:`KnownState`), taken
        instead of reading it again while the draft has not moved since.
        """
        result = await self.apply_ops_detailed(
            graph_id=graph_id, ops=ops, actor=actor, message=message, branch_id=branch_id,
            containment_edge_types=containment_edge_types, ontology_rules=ontology_rules,
            on_commit=on_commit, allow_main=allow_main, node_identity=node_identity,
            from_client=from_client, exact_types=exact_types, known=known)
        return result.commit_id

    async def apply_ops_detailed(
        self, *, graph_id: str, ops: Sequence[Mapping], actor: str,
        message: str = "edit", branch_id: Optional[str] = None,
        containment_edge_types: Optional[Sequence[str]] = None,
        ontology_rules: Optional[OntologyRules] = None,
        on_commit: Optional[Callable[[Any], Awaitable[None]]] = None,
        allow_main: bool = False,
        idempotency_key: Optional[str] = None,
        aim_edges: bool = False,
        node_identity: Optional[ResolvedNodeIdentity] = None,
        from_client: bool = False,
        exact_types: bool = False,
        known: Optional[KnownState] = None,
    ) -> ApplyResult:
        """:meth:`apply_ops`, answering with every addressed entity's value after the batch.

        With ``idempotency_key``, a batch whose commit on the branch already carries the key is
        not applied again: the answer is that commit, with the addressed entities' current values.
        A replay runs no ``on_commit``, so the two never go together.

        ``aim_edges``: each edge update or delete goes to the edge its id names on the branch
        (:meth:`resolve_edges`), once the branch has been found writable by ``actor`` and a
        retry answered; an id that names only an item is refused (:class:`NotAnEdge`)."""
        assert not (idempotency_key and on_commit), "a replay would skip on_commit"
        first = [known]                         # the first attempt's: a retry reads afresh

        def attempt():
            taken, first[0] = first[0], None
            return self._apply_ops_once(
                graph_id=graph_id, ops=ops, actor=actor, message=message,
                branch_id=branch_id, containment_edge_types=containment_edge_types,
                ontology_rules=ontology_rules, on_commit=on_commit, allow_main=allow_main,
                idempotency_key=idempotency_key, aim_edges=aim_edges,
                node_identity=node_identity, from_client=from_client, exact_types=exact_types,
                known=taken)
        return await self._retry_seq(f"apply_ops on {graph_id}/{branch_id or 'main'}", attempt)

    async def _apply_ops_once(
        self, *, graph_id: str, ops: Sequence[Mapping], actor: str,
        message: str, branch_id: Optional[str],
        containment_edge_types: Optional[Sequence[str]] = None,
        ontology_rules: Optional[OntologyRules] = None,
        on_commit: Optional[Callable[[Any], Awaitable[None]]] = None,
        allow_main: bool = False,
        idempotency_key: Optional[str] = None,
        aim_edges: bool = False,
        node_identity: Optional[ResolvedNodeIdentity] = None,
        from_client: bool = False,
        exact_types: bool = False,
        known: Optional[KnownState] = None,
    ) -> ApplyResult:
        async with self._session() as s:
            await self._assert_not_bootstrapping(s, graph_id)
            graph = await s.get(GraphORM, graph_id)
            if graph is None:
                raise ValueError(f"unknown graph {graph_id}")
            main_id = await self._main_branch_id(s, graph_id)
            bid = main_id if branch_id in (None, "main") else branch_id

            # Serialize main-advancing writes on this graph BEFORE reading the head, so a
            # write-through composes against — and advances — the current main atomically
            # (head read → commit → head advance): the same lock publish/merge/revert take,
            # without which a write-through racing a merge reads a stale head and spuriously
            # trips NotUpToDate / flaps the projection target. The graph row was loaded before
            # the lock, and the holder may have moved main since: re-read it, or every read of
            # main below (values, skeletons, cascades) is at the old head. A draft write takes
            # the draft's row lock instead, then checks the draft is still open: its writers
            # serialize, and none lands on a merged or abandoned draft. Both are xact-scoped, so
            # _retry_seq re-takes them on each fresh-session attempt. The graph's row is checked in
            # between (after the graph lock, before the draft's); a refusal waits for the replay.
            if bid == main_id:
                if branch_id is not None and not allow_main:
                    raise MainWriteForbidden()
                await self._lock_graph(s, graph_id)
                await s.refresh(graph)
            else:
                await self._lock_lifecycle(s, graph_id, shared=True)
            refusal = None
            try:
                await self._assert_writable(s, graph_id)
            except GraphNotWritable as exc:
                refusal = exc
            branch = (await s.get(BranchORM, bid) if bid == main_id
                      else await self._lock_branch(s, graph_id, bid))

            # A retry of a save that already landed answers with its commit. After the lock, so a
            # retry racing its first attempt waits for it and then finds it (uq_commits_idem, which
            # _retry_seq retries on, is the backstop); before the open check, so a save that
            # landed on a draft closed since still reports what it did.
            if idempotency_key:
                prior = await s.scalar(select(CommitORM.id).where(
                    CommitORM.graph_id == graph_id, CommitORM.branch_id == bid,
                    CommitORM.idempotency_key == idempotency_key))
                if prior is not None:
                    if aim_edges:                  # at the edges that save wrote, as it aimed them
                        ops = await self._aimed_as_written(s, graph_id, prior, ops)
                    names: Dict[str, str] = {}
                    if from_client:                # at the nodes that save wrote, as it named them
                        ops, names = await self._by_entity_id(s, graph_id, bid, ops, written_by=prior)
                    kinds = {o["entity_id"]: o.get("entity_kind", "node") for o in ops}
                    cur = await self._current_values(s, graph_id, bid, list(kinds))
                    return ApplyResult(
                        prior, {eid: (k, cur.get(eid)) for eid, k in kinds.items()},
                        {eid: (v.get("urn") or eid) for eid, v in cur.items()
                         if v is not None and not _is_edge_payload(v)}, names)
            if refusal is not None:
                raise refusal
            if bid != main_id:
                self._require_open(branch)
                await self._require_edit(s, branch, actor, ())
            if known is not None and (bid == main_id or known.token != (
                    branch.head_commit_id, branch.base_commit_seq or 0)):
                known = None                    # the draft moved since it was read: read it again
            if aim_edges:
                ops = await self._aimed(s, graph_id, bid, ops)
            names = {}
            if from_client:
                # Inside the lock and after the open/edit checks: the names resolve against what
                # this batch composes on, on every retry, and never read a draft the actor can't
                # edit. Before the moves expand and the fold, which key on entity ids.
                ops, names = await self._by_entity_id(s, graph_id, bid, ops)
                _refuse_bad_creates(ops)

            ops = await self._expand_moves(s, graph_id, bid, ops, containment_edge_types)

            # Resolve ops → new payloads for the AFFECTED entities only. Several ops on ONE
            # entity in one batch COMPOSE, in order: an update after a create (a node renamed
            # before its first save) patches the create's payload, and two updates become one
            # patch that keeps BOTH updates' property removals (applying the first onto the
            # second dropped the first's removal). Replacing instead stored a renamed new node
            # as {displayName} alone — no type, no urn — which then failed every read of the draft.
            fold = fold_batch_ops(
                ops, is_edge_payload=_is_edge_payload, sanitize_node=_sanitize_node_properties,
                exact=exact_types)
            new_vals: Dict[str, Optional[dict]] = fold.new_vals
            kind_by_entity: Dict[str, str] = fold.kind_by_entity
            update_ids: set = fold.update_ids
            base_versions: Dict[str, str] = fold.base_versions   # entity_id → client's OCC token

            # Prior values of just the affected entities (bounded; base+overlay for a draft).
            cur_vals = await self._known_values(s, graph_id, bid, list(new_vals), known)
            if from_client:
                # A create that holds a live entity's id would replace it whole (the fold reads a
                # create as a full replace) or turn an edge into a node. A deleted one's is a
                # restore. One the batch deleted first is a replace the client asked for.
                first: Dict[str, str] = {}
                for o in ops:
                    first.setdefault(o["entity_id"], o.get("op", "update"))
                taken = [eid for eid, op in first.items()
                         if op == "create" and cur_vals.get(eid) is not None]
                if taken:
                    raise EntityExists(taken, names)

            # An `update` is a field-level PATCH onto the entity's current value (a version row stores
            # the FULL payload, composed last-writer-wins per ENTITY), preserving fields the op didn't
            # mention. When the op carries a `base_version` (the content_hash the client edited FROM),
            # enforce OPTIMISTIC CONCURRENCY: 3-way merge (base, base⊕patch, current_head) so two users
            # editing the SAME field concurrently CONFLICT instead of one silently overwriting the
            # other; disjoint fields still auto-merge. No / unresolvable token ⇒ plain PATCH-onto-current
            # (backward-compatible — provider write-through and full-payload callers are unaffected).
            base_payloads = (await self._payloads_by_content_hash(
                s, graph_id, base_versions, kind_by_entity) if base_versions else {})
            occ_conflicts: List[dict] = []
            occ_set_fields = frozenset(config.SET_FIELDS)
            for eid in update_ids:
                patch = new_vals.get(eid)
                if patch is None:
                    continue
                cur = cur_vals.get(eid)
                base = base_payloads.get(eid)
                if base is not None and cur is not None:
                    out = three_way_merge(base, self._patch_payload(base, patch, exact=exact_types),
                                          cur, occ_set_fields)
                    new_vals[eid] = out.merged
                    for cf in out.conflicts:
                        occ_conflicts.append({
                            "entity_id": eid, "entity_kind": kind_by_entity.get(eid, "node"),
                            "path": list(cf.path), "base": cf.base,
                            "ours": cf.ours, "theirs": cf.theirs, "kind": cf.kind})
                else:
                    new_vals[eid] = self._patch_payload(cur, patch, exact=exact_types)
            if occ_conflicts:
                # Each conflicting entity's CURRENT value rides along, so the client can rebase the
                # user's edit onto it without another read.
                raise MergeConflict(_with_refs(occ_conflicts, names), current={
                    c["entity_id"]: (c["entity_kind"], cur_vals.get(c["entity_id"]))
                    for c in occ_conflicts})

            # Each node's own name / identity properties, kept in step with what this batch writes.
            # Judged on the composed, merged values against their priors — after the OCC merge, so
            # a mirrored value is never "ours" in it and a conflict only names fields the caller sent.
            if node_identity is not None:
                new_vals.update(bind_node_writes(
                    new_vals, cur_vals, kind_by_entity=kind_by_entity, identity=node_identity,
                    created={e for e in new_vals if e not in update_ids},
                    minted={o["entity_id"] for o in ops if o.get("minted")}))

            # Cascade a node delete to its containment subtree (ontology-driven) AND every
            # live edge incident to any deleted node (source or target, ANY type) — so no
            # descendant is orphaned and no edge dangles. One commit ⇒ the cascade is atomic.
            deleted_nodes = {eid for eid, v in new_vals.items()
                             if v is None and kind_by_entity.get(eid) == "node"}
            if deleted_nodes:
                subtree, inc_edges = await self._cascade_deletes(
                    s, graph_id, bid, deleted_nodes, containment_edge_types, overlay=new_vals)
                new_desc = [d for d in subtree if d not in new_vals]
                if new_desc:
                    desc_vals = await self._current_values(s, graph_id, bid, new_desc)
                    for d in new_desc:
                        if desc_vals.get(d) is not None:        # a live descendant node
                            new_vals[d] = None
                            cur_vals[d] = desc_vals[d]
                            kind_by_entity[d] = "node"
                for d in subtree:                                # a descendant edited in this save
                    new_vals[d] = None                           # goes too (its prior is known)
                for eid, payload in inc_edges.items():           # all incident edges, any type
                    if eid not in new_vals:                      # stored, untouched: prior = stored
                        cur_vals.setdefault(eid, payload)
                    new_vals[eid] = None                         # incl. ones drawn in this save
                    kind_by_entity[eid] = "edge"

            # Referential integrity (bounded): every edge written here must have live
            # endpoints in the resulting state. Resolve only unknown endpoints.
            endpoints: set = set()
            for v in new_vals.values():
                if v is None:
                    continue
                src = v.get("sourceEntityId") or v.get("source_entity_id")
                tgt = v.get("targetEntityId") or v.get("target_entity_id")
                if src is not None or tgt is not None:
                    endpoints.update((src, tgt))
            endpoints.discard(None)
            unknown = [e for e in endpoints if e not in new_vals and e not in cur_vals]
            if unknown:
                # Liveness, urn and type are all the endpoints are read for — never their payloads
                # (an import edge window's endpoints are ~100k nodes).
                held = known.skeletons if known is not None else {}
                cur_vals.update({e: None if held[e] is None else dict(held[e])
                                 for e in unknown if e in held})
                cur_vals.update(await self._current_skeletons(
                    s, graph_id, bid, [e for e in unknown if e not in held]))

            def _live(eid) -> bool:
                return (new_vals[eid] if eid in new_vals else cur_vals.get(eid)) is not None

            for eid, v in new_vals.items():
                if v is None:
                    continue
                src = v.get("sourceEntityId") or v.get("source_entity_id")
                tgt = v.get("targetEntityId") or v.get("target_entity_id")
                if src is None and tgt is None:
                    continue                                   # a node
                if not _live(src) or not _live(tgt):
                    raise ConcurrencyError(f"edge {eid} would dangle: {src}->{tgt}")

            # Untyped creations, hierarchy integrity and the ontology — judged on what is WRITTEN
            # (a patch of nothing is a creation; a retype or a re-pointed edge is judged in full).
            try:
                await self._enforce_written(
                    s, graph_id, bid, new_vals, cur_vals, kind_by_entity,
                    containment_edge_types=containment_edge_types or [],
                    ontology_rules=ontology_rules,
                    strict=graph.ontology_enforcement == "strict",
                    edited=update_ids)
            except OntologyViolation as exc:            # in the names the batch was sent in
                _with_refs(exc.violations, names)
                raise

            ontology = Ontology.from_spec(graph.ontology_spec)   # write-through ontology gate
            if ontology is not None and graph.ontology_enforcement == "strict":
                viol = validate_entities(
                    [(eid, kind_by_entity.get(eid, "node"), v)
                     for eid, v in new_vals.items() if v is not None], ontology)
                if viol:
                    raise OntologyViolation(_with_refs(viol, names))

            # Canonicalize entity/edge-type casing to the ontology's declared spelling before
            # the delta is content-hashed and written, so a write-through (or the repair script)
            # that carries a case variant lands canonical rows — the case-sensitive FalkorDB
            # projection then matches the containment predicate. Ungated by enforcement mode:
            # normalization is always safe (a case variant is never a violation).
            if ontology_rules is not None:
                for v in new_vals.values():
                    canonicalize_payload_types(v, ontology_rules)

            written = {eid: (kind_by_entity.get(eid, "node"), v) for eid, v in new_vals.items()}
            urns = {eid: (v.get("urn") or eid) for eid, v in {**cur_vals, **new_vals}.items()
                    if v is not None and not _is_edge_payload(v)}
            deltas = net_delta({k: cur_vals.get(k) for k in new_vals}, new_vals)
            if not deltas:
                if on_commit is not None:
                    await on_commit(s)
                return ApplyResult(None, written, urns, names)
            for d in deltas:
                kind_by_entity.setdefault(
                    d.entity_id, "edge" if _is_edge_payload(cur_vals.get(d.entity_id) or {}) else "node")

            last = await s.scalar(select(CommitORM.commit_seq).where(
                CommitORM.graph_id == graph_id, CommitORM.branch_id == bid,
            ).order_by(CommitORM.commit_seq.desc()).limit(1)) or 0
            new_seq = last + 1
            commit = CommitORM(
                graph_id=graph_id, branch_id=bid, commit_seq=new_seq,
                parent_commit_id=branch.head_commit_id, kind="edit",
                message=message, actor=actor, **commit_provenance(actor),
                # Attribute to the draft's view (NULL on main write-throughs) so the
                # per-view history filter sees interactive canvas saves too.
                originating_view_id=branch.originating_view_id,
                idempotency_key=idempotency_key,
            )
            s.add(commit)
            await s.flush()
            await self._write_deltas(s, graph_id, bid, commit, deltas, kind_by_entity, actor,
                                     occ_guard=True)
            branch.head_commit_id = commit.id
            commit.merkle_root = await self._commit_merkle(s, graph_id, bid, commit, deltas)
            commit.stats = _delta_stats(deltas)
            if branch.kind == "main":
                # Only a write that moves main touches the graph's row (it holds the graph's lock).
                # A draft's window never did need it, and updating that one row from every draft's
                # transaction made concurrent imports into one graph's drafts wait on each other
                # from the write to the commit; the draft's own row says when it changed.
                graph.updated_at = _now()
                graph.main_head_commit_seq = new_seq
                main_activity.note(s, graph, commit)
                ps = await s.get(ProjectionStateORM, graph_id)
                if ps is not None:
                    ps.target_commit_seq = new_seq
            if on_commit is not None:
                # The commit's pending ORM writes first, so the hook's (a job-row checkpoint) is
                # the last statement and holds that row's lock only until the commit.
                await s.flush()
                await on_commit(s)
            return ApplyResult(commit.id, written, urns, names)

    async def _bulk_insert_versions(self, s, graph_id, branch_id, commit, node_deltas, edge_deltas, actor) -> None:
        """Chunked multi-row INSERTs into the version tables + a bulk head upsert
        (the COPY-style bulk path; never one INSERT per row)."""
        now = _now()
        head_rows: List[dict] = []
        node_dicts: List[dict] = []
        for d in node_deltas:
            vid = prefixed_id("nv"); p = d.payload or {}
            node_dicts.append(dict(
                graph_id=graph_id, id=vid, entity_id=d.entity_id, commit_id=commit.id,
                commit_seq=commit.commit_seq, branch_id=branch_id, op="create",
                content_hash=d.content_hash, prev_content_hash=None, payload=d.payload,
                actor=actor, created_at=now, urn=p.get("urn"), entity_type=p.get("entityType"),
                display_name=p.get("displayName"), qualified_name=p.get("qualifiedName"),
            ))
            head_rows.append(dict(graph_id=graph_id, branch_id=branch_id, entity_id=d.entity_id,
                                  entity_kind="node", head_version_id=vid, content_hash=d.content_hash,
                                  is_tombstone=False, updated_at=now,
                                  **dict(zip(HEADS_IDENTITY_COLUMNS, _head_identity("node", p)))))
        edge_dicts: List[dict] = []
        for d in edge_deltas:
            vid = prefixed_id("ev"); p = d.payload or {}
            edge_dicts.append(dict(
                graph_id=graph_id, id=vid, entity_id=d.entity_id, commit_id=commit.id,
                commit_seq=commit.commit_seq, branch_id=branch_id, op="create",
                content_hash=d.content_hash, prev_content_hash=None, payload=d.payload,
                actor=actor, created_at=now,
                source_entity_id=p.get("sourceEntityId") or "", target_entity_id=p.get("targetEntityId") or "",
                edge_type=p.get("edgeType"), confidence=p.get("confidence"), discriminator=p.get("discriminator"),
            ))
            head_rows.append(dict(graph_id=graph_id, branch_id=branch_id, entity_id=d.entity_id,
                                  entity_kind="edge", head_version_id=vid, content_hash=d.content_hash,
                                  is_tombstone=False, updated_at=now,
                                  **dict(zip(HEADS_IDENTITY_COLUMNS, _head_identity("edge", p)))))
        # PostgreSQL caps bind parameters at 65535 PER statement. A multi-row INSERT
        # uses rows × columns params, so chunking purely by row count (e.g. 5000 rows ×
        # 17 edge columns = 85k) overflows it. Size each batch by the column count so a
        # large bootstrap commit (thousands of nodes/edges) stays under the cap.
        for batch in _chunks(node_dicts, _rows_per_insert(node_dicts)):
            await s.execute(pg_insert(NodeVersionORM).values(batch))
        for batch in _chunks(edge_dicts, _rows_per_insert(edge_dicts)):
            await s.execute(pg_insert(EdgeVersionORM).values(batch))
        if head_rows:
            await s.execute(_VOUCH_HEADS)         # every head below carries its identity
        for batch in _chunks(head_rows, _rows_per_insert(head_rows)):
            stmt = pg_insert(EntityHeadORM).values(batch)
            await s.execute(stmt.on_conflict_do_update(
                index_elements=["graph_id", "branch_id", "entity_id"],
                set_={"head_version_id": stmt.excluded.head_version_id,
                      "content_hash": stmt.excluded.content_hash,
                      "is_tombstone": stmt.excluded.is_tombstone,
                      "entity_kind": stmt.excluded.entity_kind,
                      "updated_at": stmt.excluded.updated_at,
                      **{c: getattr(stmt.excluded, c) for c in HEADS_IDENTITY_COLUMNS}},
            ))

    @staticmethod
    def _patch_payload(base: Optional[dict], patch: dict, *, exact: bool = False) -> dict:
        """Apply a partial update `patch` onto `base` (see ``backend.common.property_patch``):
        top-level fields override, ``properties`` is merged key by key, and a property marked
        for removal (``unsetProperties`` on the wire, or an import's ``\\N``) is removed.
        ``exact``: each value is written as sent (``apply_ops``' ``exact_types``)."""
        return apply_patch(base, patch, exact=exact)

    @staticmethod
    def _compose_patches(first: dict, second: dict) -> dict:
        """Two partial updates of ONE entity in one batch, as the one patch they make in order
        (see ``backend.common.property_patch.compose_patches``): a removal stays a removal until
        it meets the stored value."""
        return compose_patches(first, second)

    async def _payloads_by_content_hash(
        self, s, graph_id: str, eid_to_token: Mapping[str, str], kind_by_entity: Mapping[str, str]
    ) -> Dict[str, dict]:
        """Resolve each entity's payload at the version whose ``content_hash`` == the client's
        echoed OCC token — the base the client edited from. Bounded point-lookups via
        ``ix_nv_content_hash``/``ix_ev_content_hash``; a token with no matching row (squashed /
        GC'd / cross-graph) is simply absent (OCC degrades to a plain patch for that entity)."""
        out: Dict[str, dict] = {}
        node_ids = [e for e in eid_to_token if kind_by_entity.get(e) != "edge"]
        edge_ids = [e for e in eid_to_token if kind_by_entity.get(e) == "edge"]
        for model, ids in ((NodeVersionORM, node_ids), (EdgeVersionORM, edge_ids)):
            if not ids:
                continue
            # Two arrays a chunk (``= ANY``), never an IN list per id and per token: a large save
            # updating 20,000+ entities would bind past Postgres's 32,767 parameters.
            stmt = select(model.entity_id, model.content_hash, model.payload).where(
                model.graph_id == graph_id,
                model.entity_id == any_(bindparam("ids", type_=ARRAY(Text))),
                model.content_hash == any_(bindparam("tokens", type_=ARRAY(Text))))
            for chunk in _chunks(ids, _IN_LIST_MAX):
                rows = (await s.execute(stmt, {
                    "ids": list(chunk), "tokens": list({eid_to_token[e] for e in chunk})})).all()
                by = {(eid, h): p for eid, h, p in rows}
                for e in chunk:
                    p = by.get((e, eid_to_token[e]))
                    if p is not None:
                        out[e] = p
        return out

    async def _write_deltas(
        self, s, graph_id, branch_id, commit, deltas: List[Delta], kind_by_entity, actor,
        *, occ_guard: bool = False, editors: Optional[Mapping[str, str]] = None,
    ) -> None:
        """Write ``deltas`` as version rows of ``commit`` and move their heads. Each row names
        ``actor`` — or, for an entity in ``editors``, who made that change (a squash: the draft's
        editor, not its publisher)."""
        now = _now()
        editors = editors or {}
        node_rows: List[dict] = []
        edge_rows: List[dict] = []
        heads: List[dict] = []
        for d in deltas:
            kind = kind_by_entity.get(d.entity_id, "node")
            p = d.payload or {}
            if kind == "node":
                vid = prefixed_id("nv")
                node_rows.append(dict(
                    id=vid, entity_id=d.entity_id, op=d.op,
                    content_hash=d.content_hash, prev_content_hash=d.prev_content_hash,
                    payload=d.payload, actor=editors.get(d.entity_id) or actor,
                    urn=p.get("urn"), entity_type=p.get("entityType"),
                    display_name=p.get("displayName"), qualified_name=p.get("qualifiedName"),
                ))
            else:
                vid = prefixed_id("ev")
                edge_rows.append(dict(
                    id=vid, entity_id=d.entity_id, op=d.op,
                    content_hash=d.content_hash, prev_content_hash=d.prev_content_hash,
                    payload=d.payload, actor=editors.get(d.entity_id) or actor,
                    source_entity_id=p.get("sourceEntityId") or p.get("source_entity_id") or "",
                    target_entity_id=p.get("targetEntityId") or p.get("target_entity_id") or "",
                    edge_type=p.get("edgeType"), confidence=p.get("confidence"),
                    discriminator=p.get("discriminator"),
                ))
            heads.append({"entity_id": d.entity_id, "entity_kind": kind, "head_version_id": vid,
                          "content_hash": d.content_hash, "is_tombstone": d.op == "delete",
                          "pre_image": d.prev_content_hash or _HASH_NONE,
                          "identity": _head_identity(kind, d.payload)})
        # The version rows, an array a column and a statement a batch (``_VERSION_ARRAYS``).
        for kind, rows in (("node", node_rows), ("edge", edge_rows)):
            for chunk in _chunks(rows, _HEAD_BATCH):
                await s.execute(_INSERT_VERSIONS[kind], {
                    "graph_id": graph_id, "commit_id": commit.id, "commit_seq": commit.commit_seq,
                    "branch_id": branch_id, "created_at": now, **_version_arrays(kind, chunk)})
        # Upsert the head pointers (keeps version tables append-only), a batch per statement.
        for i in range(0, len(heads), _HEAD_BATCH):
            await self._upsert_heads(s, graph_id, branch_id, heads[i:i + _HEAD_BATCH], occ_guard,
                                     commit.commit_seq)

    async def _upsert_heads(self, s, graph_id, branch_id, heads: List[dict], occ_guard: bool,
                            seq: int) -> None:
        """Point each entity's head at its new version. ``deltas`` hold one change per entity
        (``net_delta``), so no statement names an entity twice.

        With ``occ_guard`` it is a per-entity compare-and-swap: a head advances ONLY if it is still
        the pre-image this commit read. Under concurrent same-branch writes a stale-read-then-write
        becomes a no-op we detect and retry (``_StaleHead``) — closing the lost-update window
        without a coarse lock. Versions are append-only; the mutable head pointer is the only
        contended resource, and this is its CAS. A create reads the entity as absent, so its
        pre-image is the empty-state hash (content_hash(None)) — which is exactly what a tombstone
        head stores, so a legit delete→re-create (resurrect) MATCHES, while a concurrent LIVE
        create (different hash) correctly misses. One statement a batch, not one per entity
        (``_CAS_HEADS``): an upsert that advances the heads still at their pre-image and adds the
        entities with no head yet.

        A head it missed whose version (the newest on the branch before this commit, ``seq``)
        hashes, as read back, to the pre-image still holds what this commit read: jsonb gives some
        numbers back spelled differently from how they were written (``1e16`` as
        ``10000000000000000``, ``-0.0`` as ``0.0``), so the hash of what a commit read can differ
        from the one its head stores. Such a head is swapped again at the hash it stores; the
        first swap locked it, so nothing moved it meanwhile. An entity written no way lost the
        race."""
        def arrays(hs: List[dict]) -> dict:
            idents = [h.get("identity") or (None,) * 6 for h in hs]
            return {"eids": [h["entity_id"] for h in hs], "vids": [h["head_version_id"] for h in hs],
                    "hashes": [h["content_hash"] for h in hs], "tombs": [h["is_tombstone"] for h in hs],
                    "kinds": [h["entity_kind"] for h in hs],
                    **{name: [i[n] for i in idents] for n, name in enumerate(_HEAD_ARRAYS[5:])}}
        scalars = {"graph_id": graph_id, "branch_id": branch_id, "now": _now()}
        await s.execute(_VOUCH_HEADS)
        if not occ_guard:
            await s.execute(_UPSERT_HEADS, {**arrays(heads), **scalars})
            return
        cas = {**scalars, "absent": _HASH_NONE, "empty": _HASH_EMPTY}
        written = set((await s.execute(_CAS_HEADS, {
            **arrays(heads), **cas, "pres": {h["entity_id"]: h["pre_image"] for h in heads}})).scalars())
        missed = [h for h in heads if h["entity_id"] not in written]
        if missed:
            rows = await self._newest_rows(s.execute, graph_id, branch_id, [h["entity_id"] for h in missed],
                                           seq - 1, lambda model, _kind: (model.op, model.payload,
                                                                          model.content_hash))
            stored = {}
            for h in missed:
                _kind, (op, payload, chash) = rows.get(h["entity_id"]) or (None, (None, None, None))
                if chash and content_hash(None if op == "delete" else payload) == h["pre_image"]:
                    stored[h["entity_id"]] = chash
            again = [h for h in missed if h["entity_id"] in stored]
            if again:
                written |= set((await s.execute(_CAS_HEADS, {
                    **arrays(again), **cas, "pres": stored})).scalars())
        for h in heads:
            if h["entity_id"] not in written:
                raise _StaleHead(h["entity_id"])

    async def _branch_contributors(self, s, graph_id, branch_id) -> List[str]:
        rows = (await s.execute(
            select(CommitORM.actor).where(
                CommitORM.graph_id == graph_id, CommitORM.branch_id == branch_id,
                CommitORM.actor.is_not(None),
            ).distinct()
        )).scalars().all()
        return sorted(set(rows))

    async def _branch_commit_ids(self, s, graph_id, branch_id) -> List[str]:
        rows = (await s.execute(
            select(CommitORM.id).where(
                CommitORM.graph_id == graph_id, CommitORM.branch_id == branch_id,
            ).order_by(CommitORM.commit_seq)
        )).scalars().all()
        return list(rows)

    async def _state_as_of(self, s, graph_id, branch_id, seq: int) -> Dict[str, Optional[dict]]:
        """Reconstruct a branch's state at ``commit_seq <= seq`` from version rows.

        Copy-on-write fork aware: a fork's ``main`` is seeded from its parent's
        state at the base it read at ``seq`` (:func:`fork_base_at`; recursively, so a
        fork-of-a-fork resolves) before the fork's own divergence is overlaid — no
        parent rows are ever copied.

        Two-phase, O(live state) not O(history): phase 1 picks each entity's WINNING
        version at the seq via a NARROW ``DISTINCT ON`` over ``ix_*_entity_hist``
        (entity_id, version id, op — payloads never enter the sort, and superseded
        versions are never transferred); phase 2 point-fetches payloads by version id
        for the LIVE winners only (deletes skip payload I/O entirely). Replaces the
        full-history replay that loaded every version row ever written.
        """
        state: Dict[str, Optional[dict]] = {}
        graph = await s.get(GraphORM, graph_id)
        if graph is not None and graph.fork_parent_graph_id:
            main_id = await self._main_branch_id(s, graph_id)
            if branch_id == main_id:
                parent_main = await self._main_branch_id(s, graph.fork_parent_graph_id)
                state.update(await self._state_as_of(
                    s, graph.fork_parent_graph_id, parent_main, await fork_base_at(s, graph, seq),
                ))
        for model in (NodeVersionORM, EdgeVersionORM):
            winners = (await s.execute(
                select(model.entity_id, model.id, model.op)
                .where(model.graph_id == graph_id, model.branch_id == branch_id,
                       model.commit_seq <= seq)
                .order_by(model.entity_id, model.commit_seq.desc(), model.created_at.desc())
                .distinct(model.entity_id)
            )).all()
            live_vids = [vid for _eid, vid, op in winners if op != "delete"]
            payload_by_vid: Dict[str, dict] = {}
            for chunk in _chunks(live_vids, _IN_LIST_MAX):
                for vid, payload in (await s.execute(
                    select(model.id, model.payload).where(
                        model.graph_id == graph_id, model.id.in_(chunk))
                )).all():
                    payload_by_vid[vid] = payload
            for eid, vid, op in winners:
                state[eid] = None if op == "delete" else payload_by_vid.get(vid)
        return state

    async def _heads_as_of(self, s, graph_id, branch_id, seq) -> Dict[str, Optional[tuple]]:
        """The NARROW form of :meth:`_state_as_of` — the same winners (fork-aware, the same
        ordering), but no payloads: ``entity_id -> None`` (deleted) or a tuple

        * node: ``("node", graph_id, version_id, content_hash, urn, entity_type)``
        * edge: ``("edge", graph_id, version_id, content_hash, edge_type, source_id, target_id)``

        ``graph_id`` is the graph whose rows hold the version (a fork's base lives in its
        parent), for :meth:`_payloads_by_version`. What a reconcile diffs on: a few dozen bytes
        per entity instead of its whole payload, and no JSON to hash."""
        heads: Dict[str, Optional[tuple]] = {}
        graph = await s.get(GraphORM, graph_id)
        if graph is not None and graph.fork_parent_graph_id:
            main_id = await self._main_branch_id(s, graph_id)
            if branch_id == main_id:
                parent_main = await self._main_branch_id(s, graph.fork_parent_graph_id)
                heads.update(await self._heads_as_of(
                    s, graph.fork_parent_graph_id, parent_main, await fork_base_at(s, graph, seq)))
        for model, kind in ((NodeVersionORM, "node"), (EdgeVersionORM, "edge")):
            cols = ((model.entity_id, model.id, model.op, model.content_hash,
                     model.urn, model.entity_type) if kind == "node" else
                    (model.entity_id, model.id, model.op, model.content_hash,
                     model.edge_type, model.source_entity_id, model.target_entity_id))
            rows = (await s.execute(
                select(*cols)
                .where(model.graph_id == graph_id, model.branch_id == branch_id,
                       model.commit_seq <= seq)
                .order_by(model.entity_id, model.commit_seq.desc(), model.created_at.desc())
                .distinct(model.entity_id)
            )).all()
            for eid, vid, op, chash, *rest in rows:
                heads[eid] = None if op == "delete" else (kind, graph_id, vid, chash, *rest)
        return heads

    async def _payloads_by_version(self, s, refs,
                                   hashes: Optional[Dict[str, str]] = None) -> Dict[str, dict]:
        """``version_id -> payload`` for ``refs`` = iterable of ``(kind, graph_id, version_id)``
        — the second phase: only for what a reconcile must actually write. ``hashes``, when
        given, is filled with each version's stored ``content_hash``."""
        grouped: Dict[Tuple[str, str], List[str]] = {}
        for kind, gid, vid in refs:
            grouped.setdefault((kind, gid), []).append(vid)
        out: Dict[str, dict] = {}
        for (kind, gid), vids in grouped.items():
            model = NodeVersionORM if kind == "node" else EdgeVersionORM
            stmt = select(model.id, model.payload, model.content_hash).where(
                model.graph_id == gid, model.id == any_(bindparam("vids", type_=ARRAY(Text))))
            for chunk in _chunks(vids, _IN_LIST_MAX):
                for vid, payload, chash in (await s.execute(stmt, {"vids": list(chunk)})).all():
                    out[vid] = payload
                    if hashes is not None:
                        hashes[vid] = chash
        return out

    async def _changed_in_window(self, s, graph_id, branch_id, from_seq, to_seq) -> set:
        """Entity ids touched by commits in ``(from_seq, to_seq]`` — O(changed),
        index-backed by ``ix_*_branch_changeset`` (a commit writes rows only for
        the entities it changed). A fork's ``main`` adds what its parent's changed between
        the bases it read at either end (:meth:`_parent_window`), up a fork of a fork too."""
        changed: set = set()
        for model in (NodeVersionORM, EdgeVersionORM):
            rows = (await s.execute(
                select(model.entity_id).where(
                    model.graph_id == graph_id, model.branch_id == branch_id,
                    model.commit_seq > from_seq, model.commit_seq <= to_seq,
                ).distinct()
            )).scalars().all()
            changed.update(rows)
        parent = await self._parent_window(s, graph_id, branch_id, from_seq, to_seq)
        if parent is not None:
            changed |= await self._changed_in_window(s, *parent)
        return changed

    async def _parent_window(self, s, graph_id, branch_id, from_seq, to_seq):
        """``(parent graph, its main, lo, hi)`` when ``branch_id`` is a fork's ``main`` whose
        reads at ``from_seq`` and ``to_seq`` compose its parent at different seqs
        (:func:`fork_base_at`), the window of the parent's history between them; else None.

        A window's ends are taken no earlier than the fork point (its first ``fork_seq``): the
        fork's own history starts there, so its genesis commit's window (the seq before it, to it)
        holds nothing of the parent's commit at that seq."""
        graph = await s.get(GraphORM, graph_id)
        if (graph is None or not graph.fork_parent_graph_id
                or branch_id != await self._main_branch_id(s, graph_id)):
            return None
        point = graph.fork_base_commit_seq or 0
        lo, hi = sorted((await fork_base_at(s, graph, max(from_seq, point)),
                         await fork_base_at(s, graph, max(to_seq, point))))
        if lo == hi:
            return None
        parent_id = graph.fork_parent_graph_id
        return parent_id, await self._main_branch_id(s, parent_id), lo, hi

    async def _layers(self, s, graph_id: str, branch_id: str, seq: int) -> List[Tuple[str, str, int]]:
        """The ``(graph, branch, seq)`` a read of ``branch_id`` at ``seq`` composes, nearest first:
        the branch itself and, for a fork's ``main``, its parent's ``main`` at the base the fork read
        at ``seq`` (:func:`fork_base_at`: at ``seq``, before the fork point), and so up a fork of a
        fork — a fork copies no row of its parent's."""
        layers = [(graph_id, branch_id, seq)]
        graph = await s.get(GraphORM, graph_id)
        while graph is not None and graph.fork_parent_graph_id:
            if branch_id != await self._main_branch_id(s, graph.id):
                break
            if await s.get(GraphORM, graph.fork_parent_graph_id) is None:
                # Purged under it (an earlier release did): not found, never a crash.
                raise ValueError(f"the graph fork {graph.id} was forked from is gone")
            branch_id = await self._main_branch_id(s, graph.fork_parent_graph_id)
            seq = await fork_base_at(s, graph, seq)
            layers.append((graph.fork_parent_graph_id, branch_id, seq))
            graph = await s.get(GraphORM, graph.fork_parent_graph_id)
        return layers

    async def _newest_rows(self, execute, graph_id: str, branch_id: str, ids: Sequence[str], seq: int,
                           columns: Callable[[Any, str], Sequence[Any]]) -> Dict[str, Tuple[str, tuple]]:
        """Each of ``ids`` with a version row on ``branch_id`` at ``commit_seq <= seq``: its newest
        such row's ``columns(model, kind)``, as ``{entity_id: (kind, row)}`` — what
        :func:`_latest_versions` reads, at any depth of history.

        A branch's head pointer names its newest version of every entity it ever wrote (a commit
        moves the heads in the transaction that writes its versions). So an entity with no head on
        the branch has no row there, and one whose head version is at or before ``seq`` is decided
        by that version: a primary-key read of the heads, then of their version rows by id — never
        a walk of the entity's history, which every earlier version of it and every other branch's
        rows lengthen. Only an entity the branch changed after ``seq``, or a head whose version row
        is not there, is probed in the log (:func:`_latest_versions`). The heads read is of a pointer
        a later commit only moves past ``seq``, and the rest of rows that never change, so the answer
        holds under READ COMMITTED whatever commits meanwhile.

        Two statements, never one join of heads to versions: on a partition a large import has just
        filled, the planner takes its stale estimate literally and loops over the graph's versions
        once per head (:meth:`_head_index`). ``execute`` is the caller's (``s.execute``, or a plain
        connection's). With ``GRAPHVER_HEADS_INDEX_READS`` off, the log decides every id."""
        from . import heads_identity

        out: Dict[str, Tuple[str, tuple]] = {}
        id_list = list(dict.fromkeys(i for i in ids if i))
        if not id_list:
            return out
        models = (("node", NodeVersionORM), ("edge", EdgeVersionORM))
        if not heads_identity.reads_enabled():
            for chunk in _chunks(id_list, _IN_LIST_MAX):
                for kind, model in models:
                    ids_ = [e for e in chunk if e not in out]
                    if not ids_:
                        break
                    stmt = _latest_versions(model, columns(model, kind), graph_id, branch_id, seq)
                    for eid, *row in (await execute(stmt, {"ids": ids_})).all():
                        out[eid] = (kind, tuple(row))
            return out
        by_vid = {kind: select(model.id, model.commit_seq, *columns(model, kind)).where(
                      model.graph_id == graph_id, model.id == any_(bindparam("vids", type_=ARRAY(Text))))
                  for kind, model in models}
        for chunk in _chunks(id_list, _IN_LIST_MAX):
            heads = (await execute(_HEADS_BY_ID, {"graph_id": graph_id, "branch_id": branch_id,
                                                   "ids": list(chunk)})).all()
            if not heads:
                continue
            # Each head's version in its kind's table, then the other's (a head whose kind went stale).
            pending = {vid: (eid, kind) for eid, kind, vid in heads}
            found: Dict[str, Tuple[str, int, tuple]] = {}
            for own in (True, False):
                for kind, _model in models:
                    vids = [vid for vid, (_e, k) in pending.items() if (k == kind) == own]
                    if not vids:
                        continue
                    for vid, commit_seq, *row in (await execute(by_vid[kind], {"vids": vids})).all():
                        eid, _k = pending.pop(vid)
                        found[eid] = (kind, commit_seq, tuple(row))
            probe: Dict[str, str] = {}
            for eid, kind, _vid in heads:
                got = found.get(eid)
                if got is not None and got[1] <= seq:
                    out[eid] = (got[0], got[2])
                else:
                    probe[eid] = kind
            # Changed after ``seq`` (or a head without its row): the log decides, as it always did —
            # in the head's kind's table, and in the other's only for what that one lacks.
            for own in (True, False):
                for kind, model in models:
                    ids_ = [e for e, k in probe.items() if (k == kind) == own and e not in out]
                    if not ids_:
                        continue
                    stmt = _latest_versions(model, columns(model, kind), graph_id, branch_id, seq)
                    for eid, *row in (await execute(stmt, {"ids": ids_})).all():
                        out[eid] = (kind, tuple(row))
        return out

    async def _window_starts(self, s, graph_id: str, branch_id: str, ids_by_kind: Dict[str, Sequence[str]],
                             seq: int, columns: Callable[[Any, str], Sequence[Any]]
                             ) -> Dict[Tuple[str, str], tuple]:
        """:meth:`_newest_rows` of entities each known to have changed on ``branch_id`` after ``seq``
        — a window's, as they were at its start — by kind (``ids_by_kind``), as ``{(kind,
        entity_id): row}``. Their heads could only send them to the log, so it is probed straight
        away, in their own kind's table only. A fork's ``main`` reads its parent's for what it has
        no row of (:meth:`_layers`)."""
        out: Dict[Tuple[str, str], tuple] = {}
        if not any(ids_by_kind.values()):
            return out
        layers = await self._layers(s, graph_id, branch_id, seq)
        gid, bid, at = layers[0]
        for kind, model in (("node", NodeVersionORM), ("edge", EdgeVersionORM)):
            stmt = _latest_versions(model, columns(model, kind), gid, bid, at)
            for chunk in _chunks(list(dict.fromkeys(ids_by_kind.get(kind) or ())), _IN_LIST_MAX):
                for eid, *row in (await s.execute(stmt, {"ids": list(chunk)})).all():
                    out[(kind, eid)] = tuple(row)
        rest = {(k, e) for k, ids in ids_by_kind.items() for e in ids if (k, e) not in out}
        for gid, bid, at in layers[1:]:
            if not rest:
                break
            rows = await self._newest_rows(s.execute, gid, bid, sorted({e for _k, e in rest}), at, columns)
            for eid, (kind, row) in rows.items():
                if (kind, eid) in rest:
                    out[(kind, eid)] = row
                    rest.discard((kind, eid))
        return out

    async def _values_at(self, s, graph_id, branch_id, ids, seq) -> Dict[str, Optional[dict]]:
        """Latest value (``commit_seq <= seq``) per entity in *ids* — O(ids), from the branch's
        heads (:meth:`_newest_rows`). Deleted → ``None``; absent ids omitted. A fork's ``main``
        reads its parent's for what it has no row of (:meth:`_layers`)."""
        out: Dict[str, Optional[dict]] = {}
        id_list = list(dict.fromkeys(ids))
        if not id_list:
            return out
        for gid, bid, at in await self._layers(s, graph_id, branch_id, seq):
            rows = await self._newest_rows(s.execute, gid, bid, id_list, at,
                                           lambda model, _kind: (model.op, model.payload))
            for eid, (_kind, (op, payload)) in rows.items():
                out[eid] = None if op == "delete" else payload
            id_list = [i for i in id_list if i not in out]
            if not id_list:
                break
        return out

    async def _inherited_before(self, s, graph_id: str, branch, changed, before: Dict[str, Optional[dict]],
                                lo: int, hi: int) -> None:
        """Fill in ``before`` — a draft's values at ``lo`` — for the ``changed`` entities the draft
        had no row of by then, which it inherited from Published: the value each one's first row in
        ``(lo, hi]`` was written over (:meth:`_replaced_values`). Without them an edit or delete of an
        inherited entity reads from nothing, and a delete None → None is dropped: the commit shows
        no change. Not Published at the draft's base: a pull moves that base past the commit, and a
        merge to the merge itself, where every change the commit made is already in. Only an id whose
        replaced value no version here holds (a fork's parent's) still reads Published at the base."""
        if branch.kind == "main":
            return
        inherit = [eid for eid in changed if eid not in before]
        if not inherit:
            return
        replaced = await self._replaced_values(s, graph_id, branch.id, inherit, lo, hi)
        before.update({eid: v for eid, v in replaced.items() if v is not None})
        rest = [eid for eid in inherit if eid not in replaced]
        if rest and branch.base_commit_seq:
            main_id = await self._main_branch_id(s, graph_id)
            base = await self._values_at(s, graph_id, main_id, rest, branch.base_commit_seq)
            before.update({eid: v for eid, v in base.items() if v is not None})

    async def _replaced_values(self, s, graph_id: str, branch_id: str, ids, lo: int,
                               hi: int) -> Dict[str, Optional[dict]]:
        """What each of ``ids`` held just before the branch's first row for it in ``(lo, hi]``: the
        value that row was written over, by its ``prev_content_hash`` — None for a create (or a
        re-create of what was deleted), else the payload of any version of the entity in this graph
        with that hash (a content hash names one payload). Omitted: ids with no row in the window,
        and those whose hash no version here holds. One scan of the window's rows, then one
        indexed probe per id whose replaced value is asked for, a chunk at a time."""
        out: Dict[str, Optional[dict]] = {}
        asked = set(ids)
        for model in (NodeVersionORM, EdgeVersionORM):
            # The window's rows, one range scan of ``ix_*_branch_changeset`` as
            # :meth:`_changed_in_window` reads them — never a probe per id, which on a partition an
            # import has just filled the planner runs as that same scan once per id.
            first: Dict[str, Tuple[int, Any, Optional[str]]] = {}
            rows = await s.execute(
                select(model.entity_id, model.commit_seq, model.created_at, model.prev_content_hash)
                .where(model.graph_id == graph_id, model.branch_id == branch_id,
                       model.commit_seq > lo, model.commit_seq <= hi))
            for eid, seq, at, prev in rows:
                if eid in asked and (eid not in first or (seq, at) < first[eid][:2]):
                    first[eid] = (seq, at, prev)
            wanted = {eid: f[2] for eid, f in first.items() if f[2] not in (None, _HASH_NONE)}
            out.update({eid: None for eid in first if eid not in wanted})
            for chunk in _chunks(list(wanted), _IN_LIST_MAX):
                out.update((await s.execute(_payloads_by_hash(model, graph_id), {
                    "ids": chunk, "hashes": [wanted[e] for e in chunk]})).all())
        return out

    async def _hashes_at(self, s, graph_id, branch_id, ids, seq) -> Dict[str, "_Stored"]:
        """:meth:`_values_at` without the payloads: a :class:`_Stored` per id live at ``seq``
        (deleted, absent, empty- and null-payload ids omitted) — whether a value changed, what it
        is called and where an edge points, told without loading it."""
        out: Dict[str, _Stored] = {}
        id_list = list(dict.fromkeys(ids))
        if not id_list:
            return out
        # A draft's first read runs this over every id the draft changed, on the web process's
        # loop: the ids go as one array, not an IN list compiled one bind at a time, and the rows
        # come back plain, without the ORM's loading.
        conn = await s.connection()

        def named(model, kind):
            return (model.op, model.content_hash,
                    *((model.urn, model.entity_type, null(), null(), model.display_name,
                       model.qualified_name) if kind == "node"
                      else (null(), model.edge_type, model.source_entity_id, model.target_entity_id,
                            null(), null())))

        for gid, bid, at in await self._layers(s, graph_id, branch_id, seq):
            rows = await self._newest_rows(conn.execute, gid, bid, id_list, at, named)
            for eid, (kind, (op, chash, urn, typ, src, tgt, name, qname)) in rows.items():
                if op != "delete" and chash not in (_HASH_EMPTY, _HASH_NONE):
                    out[eid] = _Stored(kind, chash, urn, typ, src, tgt, name, qname)
            id_list = [i for i in id_list if i not in rows]     # a fork's: on to its parent's
            if not id_list:
                break
        return out

    async def _skeleton_rows_at(self, s, graph_id, branch_id, ids, seq) -> Dict[str, tuple]:
        """Each of ``ids`` with a version row at ``seq``, as :meth:`_skeletons_at` reads it: the table
        it is in and its :func:`_skeleton_columns` — ``(kind, op, hash, urn, type, source,
        target)``. One read for what :meth:`_hashes_at` and :meth:`_skeletons_at` would each give
        of the same ids (:func:`_plan_and_prior`). The rows come back plain, as ``_hashes_at``'s."""
        out: Dict[str, tuple] = {}
        id_list = list(dict.fromkeys(ids))
        if not id_list:
            return out
        conn = await s.connection()
        for gid, bid, at in await self._layers(s, graph_id, branch_id, seq):
            rows = await self._newest_rows(conn.execute, gid, bid, id_list, at, _skeleton_columns)
            for eid, (kind, row) in rows.items():
                out[eid] = (kind, *row)
            id_list = [i for i in id_list if i not in rows]     # a fork's: on to its parent's
            if not id_list:
                break
        return out

    async def _skeletons_at(self, s, graph_id, branch_id, ids, seq) -> Dict[str, Optional[dict]]:
        """:meth:`_values_at` built from the version row's identity columns instead of its payload:
        a node as ``{urn, entityType}``, an edge as ``{edgeType, sourceEntityId, targetEntityId}``,
        an empty payload as ``{}``. Deleted → ``None``; absent ids omitted — the same liveness as
        :meth:`_values_at`, for the checks that only need to know what an entity is and where an
        edge points (integrity, typing an edge's ends) and not what it holds."""
        out: Dict[str, Optional[dict]] = {}
        id_list = list(dict.fromkeys(ids))
        if not id_list:
            return out
        for gid, bid, at in await self._layers(s, graph_id, branch_id, seq):
            rows = await self._newest_rows(s.execute, gid, bid, id_list, at, _skeleton_columns)
            for eid, (kind, row) in rows.items():
                out[eid] = _skeleton_of(kind, *row)
            id_list = [i for i in id_list if i not in out]      # a fork's: on to its parent's
            if not id_list:
                break
        return out

    async def _property_names_at(self, s, graph_id, branch_id, ids, seq, *, native: bool = False,
                                 through: Optional[int] = None) -> Dict[str, Optional[Set[str]]]:
        """Each of ``ids``' user property names — its payload's ``properties`` keys — at ``seq``, as
        :meth:`_values_at` would give them, but read in SQL (``_PROPERTY_NAMES_PATH``): the names,
        never the payload. Deleted → None; absent ids omitted. What a projection that rewrites an
        entity may have to strip from what it held.

        ``native``: only the names whose value FalkorDB stores as a property (a scalar, or a flat
        list of scalars: ``_NATIVE_NAMES_PATH``, as ``_is_native_value`` has it). ``through``: also
        the names of every version the branch itself wrote after ``seq`` up to ``through``."""
        out: Dict[str, Optional[Set[str]]] = {}
        id_list = list(dict.fromkeys(ids))
        if not id_list:
            return out

        def named(model, _kind):
            return (model.op, _property_names_column(model, native))

        later = (await self._property_names_after(s, graph_id, branch_id, id_list, seq, through,
                                                  native=native)
                 if through is not None and through > seq else {})
        for gid, bid, at in await self._layers(s, graph_id, branch_id, seq):
            rows = await self._newest_rows(s.execute, gid, bid, id_list, at, named)
            for eid, (_kind, (op, names)) in rows.items():
                out[eid] = None if op == "delete" else set(names or ())
            id_list = [i for i in id_list if i not in out]      # a fork's: on to its parent's
            if not id_list:
                break
        for eid, names in later.items():
            out[eid] = (out.get(eid) or set()) | names
        return out

    async def _property_names_after(self, s, graph_id, branch_id, ids, seq: int, through: int, *,
                                    native: bool, kind: Optional[str] = None) -> Dict[str, Set[str]]:
        """The property names (``native``: only those FalkorDB stores natively) of every version
        ``branch_id`` wrote of each of ``ids`` after ``seq`` up to ``through``; an id with none is
        left out. ``kind``: the ids are all of it, so only its table is read."""
        later: Dict[str, Set[str]] = {}
        for model in ((NodeVersionORM, EdgeVersionORM) if kind is None else
                      (NodeVersionORM if kind == "node" else EdgeVersionORM,)):
            stmt = select(model.entity_id, _property_names_column(model, native)).where(
                model.graph_id == graph_id, model.branch_id == branch_id,
                model.entity_id == any_(bindparam("ids", type_=ARRAY(Text))),
                model.commit_seq > seq, model.commit_seq <= through)
            for chunk in _chunks(list(ids), _IN_LIST_MAX):
                for eid, names in (await s.execute(stmt, {"ids": list(chunk)})).all():
                    later.setdefault(eid, set()).update(names or ())
        return later

    async def _head_index(self, s, graph_id: str, branch_id: str) -> Dict[str, "_Head"]:
        """A branch's own heads without their payloads: a :class:`_Head` per entity it changed —
        what its version row says (a node's urn, type and names; an edge's type and ends). What a
        draft changed, at any draft size.

        The heads first, then their version rows by id, ``_IN_LIST_MAX`` at a time — never one
        join of the two: on a partition a large import has just filled and nothing has analyzed
        yet, the planner reads its estimate of one row literally and joins in a nested loop that
        scans the graph's versions once per head (four minutes for a 20k+20k draft).

        This runs in the web process on a draft's first read, so nothing in it holds the event
        loop for long: the heads come in ``_HEAD_PAGE`` pages (a keyset on the primary key), their
        version rows by ``= ANY(<one array>)`` (an IN list of thousands is compiled one bind at a
        time), as plain rows (no ORM loading), and the index is built in a thread. One 200k-row
        result plus 200k ``_Head`` built in one go was half a second the loop served nothing else."""
        conn = await s.connection()
        heads: List[tuple] = []
        async for page in self._head_row_pages(conn, graph_id, branch_id):
            heads.extend(page)
        return await self._heads_from_rows(conn, graph_id, heads)

    @staticmethod
    async def _head_row_pages(conn, graph_id: str, branch_id: str, after: str = "",
                              kind: Optional[str] = None):
        """A branch's head-pointer rows (entity id, kind, version id, content hash, tombstone),
        ``_HEAD_PAGE`` at a time in entity-id order — a keyset on the primary key — for readers
        that classify a large draft a page at a time (:meth:`_head_index`, the change index).
        ``after``: from past this entity id on; ``kind``: ``node`` or ``edge`` heads alone."""
        while True:
            page = (await conn.execute(
                select(EntityHeadORM.entity_id, EntityHeadORM.entity_kind,
                       EntityHeadORM.head_version_id, EntityHeadORM.content_hash,
                       EntityHeadORM.is_tombstone)
                .where(EntityHeadORM.graph_id == graph_id, EntityHeadORM.branch_id == branch_id,
                       EntityHeadORM.entity_id > after,
                       *([EntityHeadORM.entity_kind == kind] if kind else []))
                .order_by(EntityHeadORM.entity_id).limit(_HEAD_PAGE)
            )).all()
            if page:
                yield page
            if len(page) < _HEAD_PAGE:
                return
            after = page[-1][0]

    async def _heads_from_rows(self, conn, graph_id: str, heads: Sequence[tuple]) -> Dict[str, "_Head"]:
        """:meth:`_head_index`'s :class:`_Head` for each of ``heads`` (head-pointer rows: entity
        id, kind, version id, content hash, tombstone), from their version rows."""
        # vid -> (table, urn, type, displayName, qualifiedName, source, target). A head is looked
        # for in its kind's table first, then the other one (a head whose kind went stale).
        rows: Dict[str, tuple] = {}
        for first in ("node", "edge"):
            for table in (first, "edge" if first == "node" else "node"):
                vids = [vid for _e, kind, vid, _h, _t in heads if kind == first and vid not in rows]
                model = NodeVersionORM if table == "node" else EdgeVersionORM
                named = ((model.urn, model.entity_type, model.display_name, model.qualified_name,
                          null(), null()) if table == "node" else
                         (null(), model.edge_type, null(), null(), model.source_entity_id,
                          model.target_entity_id))
                stmt = select(model.id, *named).where(
                    model.graph_id == graph_id,
                    model.id == any_(bindparam("vids", type_=ARRAY(Text))))
                for chunk in _chunks(vids, _HEAD_PAGE):
                    for vid, *cols in (await conn.execute(stmt, {"vids": list(chunk)})).all():
                        rows[vid] = (table, *cols)
        return await asyncio.to_thread(_heads_of, heads, rows)

    async def _heads_present(self, s, graph_id: str, branch_id: str, ids) -> set:
        """Those of ``ids`` that have a head on ``branch_id`` (a draft changed them)."""
        return set(await self._heads_live(s, graph_id, branch_id, ids))

    async def _heads_live(self, s, graph_id: str, branch_id: str, ids) -> Dict[str, bool]:
        """For each of ``ids`` with a head on ``branch_id``, whether that head is live (as
        :class:`_Head` says: not deleted, and not an empty or null payload)."""
        ids = list(ids)
        if not ids:
            return {}
        conn = await s.connection()
        stmt = select(EntityHeadORM.entity_id, EntityHeadORM.is_tombstone,
                      EntityHeadORM.content_hash).where(
            EntityHeadORM.graph_id == graph_id, EntityHeadORM.branch_id == branch_id,
            EntityHeadORM.entity_id == any_(bindparam("ids", type_=ARRAY(Text))))
        out: Dict[str, bool] = {}
        for chunk in _chunks(ids, _IN_LIST_MAX):
            for eid, tomb, chash in (await conn.execute(stmt, {"ids": list(chunk)})).all():
                out[eid] = not tomb and chash not in (_HASH_EMPTY, _HASH_NONE)
        return out

    async def _current_values(
        self, s, graph_id: str, branch_id: str, ids, as_of_seq: Optional[int] = None,
    ) -> Dict[str, Optional[dict]]:
        """Value of each id on a branch, bounded to *ids* (absent ids omitted).
        ``as_of_seq`` reconstructs the value at that commit (time-travel); ``None`` = head.
        ``main`` → values at the seq; a draft → ``main`` at its branch point overlaid with
        the draft's own rows. O(ids) via ``_values_at`` — never composes full state."""
        ids = list(ids)
        if not ids:
            return {}
        main_id = await self._main_branch_id(s, graph_id)
        if branch_id == main_id:
            graph = await s.get(GraphORM, graph_id)
            seq = graph.main_head_commit_seq if as_of_seq is None else as_of_seq
            return await self._values_at(s, graph_id, main_id, ids, seq)
        branch = await s.get(BranchORM, branch_id)
        base_seq = branch.base_commit_seq or 0
        if as_of_seq is not None:
            base_seq = min(base_seq, as_of_seq)
        # The draft's own rows first, then main only for the ids the draft never wrote: an import's
        # edge window names ends its node windows rewrote, and read them all from main too.
        overlay_seq = (1 << 62) if as_of_seq is None else as_of_seq
        out = await self._values_at(s, graph_id, branch_id, ids, overlay_seq)
        out.update(await self._values_at(s, graph_id, main_id, [i for i in ids if i not in out], base_seq))
        return out

    async def _known_values(self, s, graph_id: str, branch_id: str, ids,
                            known: Optional[KnownState]) -> Dict[str, Optional[dict]]:
        """:meth:`_current_values` of ``ids``, taking each ``known`` holds as it was read."""
        held = known.values if known is not None else {}
        out = {e: json.loads(held[e]) for e in ids if e in held}
        out.update(await self._current_values(s, graph_id, branch_id, [e for e in ids if e not in out]))
        return out

    async def _current_skeletons(
        self, s, graph_id: str, branch_id: str, ids, as_of_seq: Optional[int] = None,
    ) -> Dict[str, Optional[dict]]:
        """:meth:`_current_values` as :meth:`_skeletons_at` — the same layering (``main`` at the
        seq, or a draft over ``main`` at its branch point) and liveness, without a payload."""
        ids = list(ids)
        if not ids:
            return {}
        main_id = await self._main_branch_id(s, graph_id)
        if branch_id == main_id:
            graph = await s.get(GraphORM, graph_id)
            seq = graph.main_head_commit_seq if as_of_seq is None else as_of_seq
            return await self._skeletons_at(s, graph_id, main_id, ids, seq)
        branch = await s.get(BranchORM, branch_id)
        base_seq = branch.base_commit_seq or 0
        if as_of_seq is not None:
            base_seq = min(base_seq, as_of_seq)
        overlay_seq = (1 << 62) if as_of_seq is None else as_of_seq
        out = await self._skeletons_at(s, graph_id, branch_id, ids, overlay_seq)
        out.update(await self._skeletons_at(s, graph_id, main_id, [i for i in ids if i not in out], base_seq))
        return out

    async def _current_urns(
        self, s, graph_id: str, branch_id: str, ids, as_of_seq: Optional[int] = None,
        known: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, str]:
        """The urn a read of ``branch_id`` names each node id by — :meth:`_current_values`'s
        layering (``main`` at the seq, or a draft's own rows over ``main`` at its branch point),
        from version-row columns, no payload. ``known``: values in hand (:class:`_Head` or
        :class:`_Stored`) whose node urn decides. A node with no urn is ``gv:<id>``, as the
        projector names it (``_node_urn``); an id no layer holds as a node takes the last urn any
        row of it carried, else stands for itself, as it did before ids and urns could differ.

        Version rows hold an edge's ends as entity ids and readers match them by urn: an imported
        node's id (``ent_…``) is not its urn, where a canvas or bootstrap node's is."""
        want = [i for i in dict.fromkeys(ids) if i]
        out: Dict[str, str] = {}
        for i in want:
            v = (known or {}).get(i)
            if v is not None and v.kind == "node" and v.urn:
                out[i] = v.urn
        rest = [i for i in want if i not in out]
        if rest:
            main_id = await self._main_branch_id(s, graph_id)
            if branch_id == main_id:
                graph = await s.get(GraphORM, graph_id)
                at = [(main_id, graph.main_head_commit_seq if as_of_seq is None else as_of_seq)]
            else:
                base = (await s.get(BranchORM, branch_id)).base_commit_seq or 0
                at = [(branch_id, (1 << 62) if as_of_seq is None else as_of_seq),
                      (main_id, base if as_of_seq is None else min(base, as_of_seq))]
            for bid, seq in at:
                for i, v in (await self._hashes_at(s, graph_id, bid, rest, seq)).items():
                    if v.kind == "node":
                        out[i] = v.urn or f"gv:{i}"
                rest = [i for i in rest if i not in out]
                if not rest:
                    break
        if rest:
            out.update(await self._last_urns(s, graph_id, rest))
        return {i: out.get(i, i) for i in want}

    async def _last_urns(self, s, graph_id: str, ids: Sequence[str]) -> Dict[str, str]:
        """The last urn any row of each node id carried, here or up a fork's parents: the name of
        an end its layers no longer hold live (an edge removed with its node)."""
        graph_ids = [gid for gid, _b, _at in await self._layers(
            s, graph_id, await self._main_branch_id(s, graph_id), 1 << 62)]
        stmt = (select(NodeVersionORM.entity_id, NodeVersionORM.urn)
                .where(NodeVersionORM.graph_id == bindparam("gid"),
                       NodeVersionORM.entity_id == any_(bindparam("ids", type_=ARRAY(Text))),
                       NodeVersionORM.urn.isnot(None))
                .order_by(NodeVersionORM.entity_id, NodeVersionORM.created_at.desc())
                .distinct(NodeVersionORM.entity_id))
        out: Dict[str, str] = {}
        for gid in graph_ids:
            rest = [i for i in ids if i not in out]
            for chunk in _chunks(rest, _IN_LIST_MAX):
                out.update((await s.execute(stmt, {"gid": gid, "ids": list(chunk)})).all())
            if len(out) == len(ids):
                break
        return out

    async def _incident_edge_ids(
        self, s, graph_id: str, branch_id: str, node_ids, *, sides=("source", "target"),
        edge_types: Optional[Collection[str]] = None, as_of_seq: Optional[int] = None,
    ) -> set:
        """Ids of every edge that ever touched *node_ids* on the branch's own layers — ``main`` and,
        for a draft, the draft, and for a fork's ``main`` its parent's (the rows
        :meth:`_current_values` composes) — via ix_ev_source/ix_ev_target. ``edge_types``
        (upper-case) narrows to those types, keeping rows whose type column is unset so a
        payload-only spelling is still judged.

        ``as_of_seq``: the state the caller reads the candidates at. Every caller that reads them
        anywhere but at the branch's head must pass it: at the head, the edges whose head touches
        *node_ids* answer (:meth:`_incident_from_heads`), and an edge that touched them only
        earlier is not among those."""
        ids = list(node_ids)
        if not ids:
            return set()
        heads = await self._incident_from_heads(s, graph_id, branch_id, ids, sides, edge_types,
                                                as_of_seq)
        if heads is not None:
            return heads
        main_id = await self._main_branch_id(s, graph_id)
        layers = [(graph_id, [main_id] if branch_id == main_id else [main_id, branch_id])]
        layers += [(gid, [bid]) for gid, bid, _at in (await self._layers(s, graph_id, main_id, 0))[1:]]
        cols = {"source": EdgeVersionORM.source_entity_id, "target": EdgeVersionORM.target_entity_id}
        cand: set = set()
        for gid, branches in layers:
            for side in sides:
                stmt = select(EdgeVersionORM.entity_id).where(
                    EdgeVersionORM.graph_id == gid, EdgeVersionORM.branch_id.in_(branches),
                    cols[side] == any_(bindparam("ids", type_=ARRAY(Text))))
                if edge_types is not None:
                    stmt = stmt.where(or_(func.upper(EdgeVersionORM.edge_type).in_(list(edge_types)),
                                          EdgeVersionORM.edge_type.is_(None)))
                for chunk in _chunks(ids, _IN_LIST_MAX):   # one array a chunk (see _values_at)
                    cand.update((await s.execute(stmt.distinct(), {"ids": list(chunk)})).scalars().all())
        return cand

    async def _incident_from_heads(self, s, graph_id: str, branch_id: str, ids: List[str],
                                   sides: Sequence[str], edge_types: Optional[Collection[str]],
                                   as_of_seq: Optional[int] = None) -> Optional[set]:
        """:meth:`_incident_edge_ids` through the heads' identity (heads_identity.py): the edges
        whose head on ``main`` — and on the draft, for one — has an end among ``ids``, whatever
        their history. Only when every layer read is at its head: ``main`` of a graph that is no
        fork, or a draft based on ``main``'s head — read again after the heads, so a commit landing
        meanwhile sends the read to the log instead. None otherwise (the log answers)."""
        from . import heads_identity

        graph = await s.get(GraphORM, graph_id)
        if graph is None or graph.fork_parent_graph_id:
            return None
        main_id = await self._main_branch_id(s, graph_id)
        head = graph.main_head_commit_seq
        if as_of_seq is not None and (as_of_seq < head or branch_id != main_id):
            return None                                  # read as of an earlier commit: the log
        branches = [main_id]
        if branch_id != main_id:
            draft = await s.get(BranchORM, branch_id)
            if draft is None or (draft.base_commit_seq or 0) != head:
                return None
            branches.append(branch_id)
        if not await heads_identity.usable(s, [graph_id]):
            return None
        conn = await s.connection()
        typed = edge_types is not None
        cand: set = set()
        for side in sides:
            col = "source_entity_id" if side == "source" else "target_entity_id"
            stmt = text(
                f"SELECT entity_id FROM {EntityHeadORM.__table__.fullname} WHERE graph_id = :g "
                f"AND branch_id = ANY(:bids) AND {col} = ANY(:ids) AND {col} IS NOT NULL "
                "AND NOT is_tombstone"
                + (" AND (upper(edge_type) = ANY(:types) OR edge_type IS NULL)" if typed else "")
            ).bindparams(bindparam("bids", type_=ARRAY(Text)), bindparam("ids", type_=ARRAY(Text)),
                         *([bindparam("types", type_=ARRAY(Text))] if typed else []))
            for chunk in _chunks(ids, _IN_LIST_MAX):
                cand.update((await conn.execute(stmt, {
                    "g": graph_id, "bids": branches, "ids": list(chunk),
                    **({"types": list(edge_types)} if typed else {})})).scalars())
        now = (await conn.execute(select(GraphORM.main_head_commit_seq).where(GraphORM.id == graph_id))).scalar()
        return cand if now == head else None

    async def _some_incident_edge_ids(
        self, s, graph_id: str, branch_id: str, node_ids, *, side: str = "source",
        edge_types: Optional[Collection[str]] = None, per_node: int = 256,
    ) -> Dict[str, List[str]]:
        """At most ``per_node`` edge version rows for each of *node_ids* on ``side``, in each
        layer :meth:`_incident_edge_ids` reads. They come through the same index, one LIMIT per
        node (a LATERAL join). Returns each node's rows as their edge ids, one per row, so an edge
        with several versions appears several times. A node with fewer than ``per_node`` rows has
        every edge it ever had here; one with as many may have more.

        This is for a question one live edge answers, such as whether a node holds a child. A
        container with 500,000 children then costs ``per_node`` rows, not all of its edges'."""
        ids = list(node_ids)
        out: Dict[str, List[str]] = {}
        if not ids:
            return out
        main_id = await self._main_branch_id(s, graph_id)
        layers = [(graph_id, [main_id] if branch_id == main_id else [main_id, branch_id])]
        layers += [(gid, [bid]) for gid, bid, _at in (await self._layers(s, graph_id, main_id, 0))[1:]]
        col = {"source": EdgeVersionORM.source_entity_id,
               "target": EdgeVersionORM.target_entity_id}[side]
        node = func.unnest(bindparam("ids", type_=ARRAY(Text))).table_valued("id").render_derived()
        for gid, branches in layers:
            some = select(EdgeVersionORM.entity_id).where(
                EdgeVersionORM.graph_id == gid, EdgeVersionORM.branch_id.in_(branches),
                col == node.c.id)
            if edge_types is not None:
                some = some.where(or_(func.upper(EdgeVersionORM.edge_type).in_(list(edge_types)),
                                      EdgeVersionORM.edge_type.is_(None)))
            some = some.limit(per_node).lateral()
            stmt = select(node.c.id, some.c.entity_id).select_from(node).join(some, true())
            for chunk in _chunks(ids, _IN_LIST_MAX):
                for nid, eid in (await s.execute(stmt, {"ids": list(chunk)})).all():
                    out.setdefault(nid, []).append(eid)
        return out

    async def _incident_live_edges(
        self, s, graph_id: str, branch_id: str, node_ids, as_of_seq: Optional[int] = None, *,
        sides=("source", "target"), edge_types: Optional[Collection[str]] = None,
        skeleton: bool = False,
    ) -> Dict[str, dict]:
        """Currently-live edges on a branch incident to any of *node_ids* — bounded by
        node degree via ix_ev_source/ix_ev_target. Returns {edge_entity_id: payload}. ``sides``
        and ``edge_types`` (upper case) narrow the candidates as :meth:`_incident_edge_ids` does,
        the caller still judging each value; ``skeleton`` reads them as :meth:`_current_skeletons`
        (no payload)."""
        cand = await self._incident_edge_ids(s, graph_id, branch_id, node_ids, sides=sides,
                                             edge_types=edge_types, as_of_seq=as_of_seq)
        read = self._current_skeletons if skeleton else self._current_values
        vals = await read(s, graph_id, branch_id, cand, as_of_seq)
        return {eid: p for eid, p in vals.items() if p is not None}

    async def _incident_live_edge_skeletons(
        self, s, graph_id: str, branch_id: str, node_ids, *, sides=("source", "target"),
        edge_types: Optional[Collection[str]] = None,
    ) -> Dict[str, dict]:
        """:meth:`_incident_live_edges` at head as skeletons (:meth:`_skeletons_at`) — where each
        live edge points and its type, never its payload."""
        cand = await self._incident_edge_ids(s, graph_id, branch_id, node_ids, sides=sides,
                                             edge_types=edge_types)
        vals = await self._current_skeletons(s, graph_id, branch_id, cand)
        return {eid: p for eid, p in vals.items() if p is not None}

    async def _expand_moves(
        self, s, graph_id: str, branch_id: str, ops: Sequence[Mapping],
        containment_edge_types: Optional[Sequence[str]],
    ) -> List[Mapping]:
        """Expand each ``move`` op — ``{op: "move", entity_id: child, payload: {parentEntityId,
        edgeType, edgeId}}`` — into the edits it means, resolved against what is STORED: delete
        every containment link the child has (on this branch, plus any this batch created before
        the move), then, unless the move is to the top level (no parent), create the new one. A
        link that already holds the child where the move puts it — that parent, by that type — is
        kept as it is (no new version), and only the child's other links go. A link's parent and
        child are read by its type's direction (a ``BELONGS_TO`` points child -> parent), and the
        new link is drawn in its type's, with the ``properties`` and ``confidence`` the move gives
        (an import's row).

        A move used to be expressed by the client as "delete the old link I can see + create the
        new one"; a link the canvas had not loaded was never deleted, and the node kept two
        parents. Here the server finds the links, so a move is exact whatever the client loaded.
        They are read as skeletons, on the child's own side of each link: never its other edges."""
        if not any(o.get("op") == "move" for o in ops):
            return list(ops)
        dirs = containment_directions(containment_edge_types)
        if not dirs:
            raise ValueError("a move needs the ontology's containment relationship types")

        def _etype(p: Mapping) -> str:
            return str(p.get("edgeType") or p.get("edge_type") or "").upper()

        def _is_cont(p: Optional[Mapping]) -> bool:
            return bool(p) and _etype(p) in dirs

        children = [o["entity_id"] for o in ops if o.get("op") == "move"]
        stored: Dict[str, dict] = {}
        for side, types in (("target", {t for t, up in dirs.items() if not up}),
                            ("source", {t for t, up in dirs.items() if up})):
            if types:
                stored.update(await self._incident_live_edge_skeletons(
                    s, graph_id, branch_id, children, sides=(side,), edge_types=types))
        out: List[Mapping] = []
        for o in ops:
            if o.get("op") != "move":
                out.append(o)
                continue
            child = o["entity_id"]
            p = o.get("payload") or {}
            parent, etype = p.get("parentEntityId"), str(p.get("edgeType") or "").upper()
            gone = {x["entity_id"] for x in out if x.get("op") == "delete"}
            links = {eid: v for eid, v in stored.items()
                     if eid not in gone and _is_cont(v) and _parent_child(v, dirs)[1] == child}
            links.update({x["entity_id"]: x["payload"] for x in out   # created earlier in this batch
                          if x.get("op") == "create" and x.get("entity_kind") == "edge"
                          and _is_cont(x.get("payload")) and _parent_child(x["payload"], dirs)[1] == child})
            keep = next((eid for eid in sorted(links) if parent and _etype(links[eid]) == etype
                         and _parent_child(links[eid], dirs)[0] == parent), None)
            for eid in sorted(links):
                if eid != keep:
                    out.append({"op": "delete", "entity_kind": "edge", "entity_id": eid, "payload": None})
            if parent and keep is None:
                if not p.get("edgeType") or not p.get("edgeId"):
                    raise ValueError("a move under a parent needs edgeType and edgeId")
                src, tgt = (child, parent) if dirs.get(etype) else (parent, child)
                out.append({"op": "create", "entity_kind": "edge", "entity_id": p["edgeId"],
                            "payload": {"sourceEntityId": src, "targetEntityId": tgt,
                                        "edgeType": p["edgeType"],
                                        **{k: p[k] for k in ("properties", "confidence") if k in p}}})
        return out

    async def _effective_incident_edges(
        self, s, graph_id: str, branch_id: str, node_ids, as_of_seq: Optional[int],
        overlay: Optional[Mapping[str, Optional[dict]]],
    ) -> Dict[str, dict]:
        """Live edges incident to *node_ids*: the branch's stored ones with *overlay* (the write
        in progress — entity → new value, ``None`` = deleted) laid over them, plus the overlay's
        own edges touching *node_ids*. Without the overlay this is :meth:`_incident_live_edges`."""
        inc = await self._incident_live_edges(s, graph_id, branch_id, node_ids, as_of_seq)
        if not overlay:
            return inc
        ids = set(node_ids)
        out: Dict[str, dict] = {}
        for eid, p in inc.items():
            v = overlay[eid] if eid in overlay else p
            if v is not None and (set(_edge_src_tgt(v)) & ids):
                out[eid] = v
        for eid, v in overlay.items():
            if eid not in out and v is not None and _is_edge_payload(v) \
                    and (set(_edge_src_tgt(v)) & ids):
                out[eid] = v
        return out

    async def _cascade_subtree(
        self, s, graph_id: str, branch_id: str, root_ids: set,
        cset: set, as_of_seq: Optional[int], cap: int, max_depth: int = 64,
        overlay: Optional[Mapping[str, Optional[dict]]] = None,
    ) -> set:
        """Containment subtree to delete when *root_ids* are deleted, respecting SHARED
        children: a descendant is included only when ALL of its containment parents are in
        the delete set — a child that still has a surviving parent is re-parented, not
        deleted. BFS from the roots; a child is (re)considered whenever any of its parents is
        newly deleted, so multi-parent (DAG) containment converges correctly. A link's parent and
        child are read by its type's direction (``cset``: :func:`containment_directions`)."""
        dirs = containment_directions(cset)
        deleted = set(root_ids)
        frontier = set(root_ids)
        for _ in range(max_depth):
            if not frontier or len(deleted) >= cap:
                break
            # Children reachable via containment OUT-edges from the newly-deleted frontier.
            inc = await self._effective_incident_edges(
                s, graph_id, branch_id, frontier, as_of_seq, overlay)
            candidates: set = set()
            for p in inc.values():
                if (p.get("edgeType") or "").upper() not in dirs:
                    continue
                a, b = _parent_child(p, dirs)
                if a in frontier and b and b not in deleted:
                    candidates.add(b)
            if not candidates:
                break
            # Gather EVERY containment parent of each candidate; delete it only when they're
            # all already in the delete set (otherwise a surviving parent keeps it alive).
            cand_inc = await self._effective_incident_edges(
                s, graph_id, branch_id, candidates, as_of_seq, overlay)
            parents_of: Dict[str, set] = {}
            for p in cand_inc.values():
                if (p.get("edgeType") or "").upper() not in dirs:
                    continue
                a, b = _parent_child(p, dirs)
                if b in candidates and a:
                    parents_of.setdefault(b, set()).add(a)
            nxt: set = set()
            for c in candidates:
                ps = parents_of.get(c)
                if ps and ps <= deleted and len(deleted) < cap:
                    deleted.add(c)
                    nxt.add(c)
            frontier = nxt
        return deleted

    async def _cascade_deletes(
        self, s, graph_id: str, branch_id: str, root_node_ids,
        containment_edge_types, as_of_seq: Optional[int] = None,
        overlay: Optional[Mapping[str, Optional[dict]]] = None,
    ) -> Tuple[set, Dict[str, dict]]:
        """The full tombstone set for deleting *root_node_ids* on a branch:

        * the **containment subtree** of nodes (transitive children via the ontology's
          containment edge types — `containment_edge_types`, resolved live by the caller,
          never hardcoded; shared children with a surviving parent are kept), and
        * **every live edge incident** to any of those nodes (source OR target, ANY type —
          containment, lineage, aggregated — so nothing dangles).

        Lineage-connected nodes are NOT added to the node set; only their edges are cleaned.
        Returns ``(subtree_node_ids, {edge_entity_id: payload})``. The same helper backs the
        read-only delete-impact preview AND the commit-time cascade, so they always agree.

        A write passes itself as *overlay* so the cascade follows the hierarchy AS WRITTEN: a
        child linked under the node in the same save goes with it, a relationship drawn to it in
        the same save goes too, and a child moved away from it in the same save stays."""
        roots = {r for r in root_node_ids if r}
        if not roots:
            return set(), {}
        cset = containment_directions(containment_edge_types)
        subtree = await self._cascade_subtree(
            s, graph_id, branch_id, set(roots), cset, as_of_seq, _CASCADE_MAX_NODES, overlay=overlay,
        ) if cset else set(roots)
        subtree |= roots
        edges = await self._effective_incident_edges(
            s, graph_id, branch_id, subtree, as_of_seq, overlay)
        return subtree, edges

    async def delete_impact(
        self, *, graph_id: str, branch_id: str, root_urn: str, containment_edge_types,
        limit: int = 1000,
    ) -> Dict[str, object]:
        """Read-only preview: what deleting the node at *root_urn* would remove on this
        branch — the containment subtree (node payloads) + all incident edges (edge
        payloads), with accurate totals (the lists are capped at ``limit`` for the UI, the
        totals are not). Same traversal as the commit-time cascade, so the preview matches
        the result. Empty when the urn doesn't resolve to a live node."""
        async with self._session() as s:
            root = await self._eid_for_urn(s, graph_id, branch_id, root_urn)
            if root is None:
                return {"nodes": [], "edges": [], "node_total": 0, "edge_total": 0}
            subtree, edges = await self._cascade_deletes(
                s, graph_id, branch_id, {root}, containment_edge_types)
            node_vals = await self._current_values(s, graph_id, branch_id, list(subtree))
            live_node_ids = [eid for eid in subtree if node_vals.get(eid) is not None]
            edge_ids = list(edges)
            nodes = [{"entityId": eid, **(node_vals[eid] or {})} for eid in live_node_ids[:limit]]
            edge_list = [{"entityId": eid, **(edges[eid] or {})} for eid in edge_ids[:limit]]
            return {"nodes": nodes, "edges": edge_list,
                    "node_total": len(live_node_ids), "edge_total": len(edge_ids)}

    async def _eid_for_urn(
        self, s, graph_id: str, branch_id: str, urn: str, as_of_seq: Optional[int] = None,
    ) -> Optional[str]:
        """Resolve a seed urn to its live node's entity_id on a branch (bounded via
        ix_nv_urn + the ``gv:<eid>`` fast path); ``None`` if absent/tombstoned/not a node. A fork
        (its ``main``, or a draft on it) finds a node it only inherited: the candidates come from
        the rows of every graph its reads compose (:meth:`_layer_graph_ids`)."""
        cand: List[str] = [urn[3:]] if urn.startswith("gv:") else []
        graphs = await self._layer_graph_ids(s, graph_id)
        cand.extend((await s.execute(
            select(NodeVersionORM.entity_id).where(
                NodeVersionORM.graph_id.in_(graphs), NodeVersionORM.urn == urn,
            ).distinct()
        )).scalars().all())
        if not cand:
            return None
        vals = await self._current_values(s, graph_id, branch_id, cand, as_of_seq)
        for eid in cand:
            p = vals.get(eid)
            if p is not None and not _is_edge_payload(p) and (p.get("urn") == urn or f"gv:{eid}" == urn):
                return eid
        return None

    async def _layer_graph_ids(self, s, graph_id: str) -> List[str]:
        """The graphs whose rows a read on ``graph_id`` composes: itself, and for a fork every graph
        up its chain (:meth:`_layers`) — where a node it only inherited has its version rows."""
        graph = await s.get(GraphORM, graph_id)
        if graph is None or not graph.fork_parent_graph_id:
            return [graph_id]
        main_id = await self._main_branch_id(s, graph_id)
        return [gid for gid, _b, _at in await self._layers(s, graph_id, main_id, 0)]

    async def entity_recorded(self, *, graph_id: str, entity_id: str) -> bool:
        """Whether main holds any version of the entity, live OR deleted — how the write-through
        tells a node versioning never saw from one main deleted. This graph's rows only (not
        fork-aware)."""
        async with self._session() as s:
            main_id = await self._main_branch_id(s, graph_id)
            if entity_id in await self._current_skeletons(s, graph_id, main_id, [entity_id]):
                return True
            # An imported node is keyed by a minted id and carries its urn on its rows: a
            # write-through naming it by that urn names something main has recorded too.
            return bool((await self._holders_by_urn(s, graph_id, main_id, [entity_id])).get(entity_id))

    async def entity_value(
        self, *, graph_id: str, entity_id: str, branch_id: Optional[str] = None,
    ) -> Optional[dict]:
        """Current payload of one entity on a branch (default ``main``), or ``None`` — a
        bounded lookup for provider write-through (no full-state materialize)."""
        async with self._session() as s:
            bid = branch_id or await self._main_branch_id(s, graph_id)
            return (await self._current_values(s, graph_id, bid, [entity_id])).get(entity_id)

    async def values_before(self, graph_id: str, branch_id: str, ids, seq: int) -> Dict[str, Optional[dict]]:
        """Each of ``ids`` as ``branch_id`` held it just before its commit ``seq`` — what undoing
        that commit puts back. Deleted → ``None``; never held → omitted. A draft's own rows first
        (:meth:`_values_at`), then ``main`` at the base the draft read then: a pull since moved the
        base, so it is the ``to_seq`` of the last pull before ``seq``, else the ``from_seq`` of the
        first one after it. A fork's ``main`` reads its parent's (:meth:`_layers`)."""
        async with self._session() as s:
            out = await self._values_at(s, graph_id, branch_id, ids, seq - 1)
            rest = [i for i in dict.fromkeys(ids) if i not in out]
            main_id = await self._main_branch_id(s, graph_id)
            if not rest or branch_id == main_id:
                return out
            base = (await s.get(BranchORM, branch_id)).base_commit_seq or 0
            pulls = (await s.execute(select(CommitORM.commit_seq, CommitORM.stats).where(
                CommitORM.graph_id == graph_id, CommitORM.branch_id == branch_id, CommitORM.kind == "pull",
            ).order_by(CommitORM.commit_seq))).all()
            earlier = [p.stats for p in pulls if p.commit_seq < seq]
            later = [p.stats for p in pulls if p.commit_seq >= seq]
            if earlier and (earlier[-1] or {}).get("to_seq") is not None:
                base = earlier[-1]["to_seq"]
            elif later and (later[0] or {}).get("from_seq") is not None:
                base = later[0]["from_seq"]
            out.update(await self._values_at(s, graph_id, main_id, rest, base))
            return out

    async def resolve_edges(
        self, *, graph_id: str, edge_ids: Collection[str], branch_id: Optional[str] = None,
    ) -> Dict[str, Optional[Tuple[str, dict]]]:
        """The edge each id names on a branch (default ``main``): ``{id: (entity id, payload)}``;
        None for an id that names only a node; an id that names nothing is left out. Nodes and
        edges share one id space, so an edge whose id was also a node's was re-keyed ``edge:<id>``
        when its graph was copied in (``bootstrap_worker._rekey``), while the graph still calls it
        ``<id>``: that edge answers for ``<id>``. A node never does."""
        async with self._session() as s:
            bid = branch_id or await self._main_branch_id(s, graph_id)
            return await self._edges_named(s, graph_id, bid, edge_ids)

    async def _edges_named(self, s, graph_id: str, bid: str, edge_ids: Collection[str]
                           ) -> Dict[str, Optional[Tuple[str, dict]]]:
        ids = list(dict.fromkeys(edge_ids))
        vals = await self._current_values(s, graph_id, bid, ids + [f"edge:{i}" for i in ids])
        out: Dict[str, Optional[Tuple[str, dict]]] = {}
        for i in ids:
            eid = next((e for e in (i, f"edge:{i}") if _is_edge_payload(vals.get(e))), None)
            if eid is not None:
                out[i] = (eid, vals[eid])
            elif vals.get(i) is not None:
                out[i] = None
        return out

    async def _by_entity_id(self, s, graph_id: str, bid: str, ops: Sequence[Mapping],
                            written_by: Optional[str] = None) -> Tuple[List[Mapping], Dict[str, str]]:
        """``ops`` with each node they name by urn named by its entity id, and ``{entity id: the
        name sent}`` for the ops' own ids it changed. A client names a node by its urn; canvas and
        bootstrap nodes are keyed by it, an imported node by a minted id (``ent_…``).

        A node op's id, a move's parent and an edge's ends that are no entity id on the branch and
        are the urn of one live node become that node's id; of several, the batch is refused
        (:class:`AmbiguousUrn`); of none, they go as they came (today's errors). A create's id that
        is a live node's urn is refused (:class:`EntityExists`); one only a single deleted node
        held restores that node. Ids this batch creates are its own. ``written_by``, a retry's
        first commit: the names resolve to what it wrote, as they did then."""
        def _node(o: Mapping) -> bool:
            return o.get("entity_kind", "node") != "edge"

        created = {o["entity_id"] for o in ops if o.get("op") == "create"}
        asked: set = set()
        for o in ops:
            p = o.get("payload") or {}
            if _node(o) and o.get("op") != "create":
                asked.add(o["entity_id"])
            if o.get("op") == "move" and p.get("parentEntityId"):
                asked.add(p["parentEntityId"])
            if not _node(o) and o.get("op") in ("create", "update"):
                asked.update(x for x in _edge_src_tgt(p) if x)
        asked -= created
        creates = {o["entity_id"] for o in ops if o.get("op") == "create" and _node(o)}
        if not asked and not creates:
            return list(ops), {}
        known = await self._current_skeletons(s, graph_id, bid, asked | creates)
        unknown = (asked | creates) - set(known)          # no entity of the branch has that id
        mapping: Dict[str, str] = {}
        # A node with no urn reads as ``gv:<id>`` (``_current_urns``): that names its id.
        gv = {n: n[3:] for n in unknown if n.startswith("gv:")}
        if gv:
            held = await self._current_skeletons(s, graph_id, bid, set(gv.values()))
            mapping.update({n: e for n, e in gv.items() if e in held})
            unknown -= set(mapping)
        if written_by is not None and unknown:
            # A retry: what the first attempt wrote, by the urn each of its nodes carried.
            wrote = (await s.execute(select(NodeVersionORM.entity_id).where(
                NodeVersionORM.graph_id == graph_id,
                NodeVersionORM.commit_id == written_by))).scalars().all()
            by_urn = {u: e for e, u in (await self._last_urns(s, graph_id, list(wrote))).items()}
            mapping.update({n: by_urn[n] for n in unknown if n in by_urn})
        rest = unknown - set(mapping)
        if rest:
            holders = await self._holders_by_urn(s, graph_id, bid, rest)
            state = await self._current_skeletons(
                s, graph_id, bid, {e for ids in holders.values() for e in ids})
            ambiguous, existing = [], []
            for name in sorted(rest):
                ids = holders.get(name, set())
                live = [e for e in ids if (state.get(e) or {}).get("urn") == name]
                if name in creates:
                    if live:
                        existing.append(name)              # a second node with a live one's urn
                    elif len(ids) == 1:
                        mapping[name] = next(iter(ids))    # the one node that held it: restored
                elif len(live) == 1:
                    mapping[name] = live[0]
                elif len(live) > 1:
                    ambiguous.append(name)
            if ambiguous:
                raise AmbiguousUrn(ambiguous)
            if existing:
                raise EntityExists(existing)
        if not mapping:
            return list(ops), {}
        out: List[Mapping] = []
        names: Dict[str, str] = {}
        for o in ops:
            o2 = dict(o)
            if _node(o) and o["entity_id"] in mapping:
                o2["entity_id"] = mapping[o["entity_id"]]
                names[o2["entity_id"]] = o["entity_id"]
                p = o.get("payload") or {}
                if o["entity_id"].startswith("gv:") and p.get("urn") == o["entity_id"]:
                    # Restored as it was: a node with no urn, not one with ``gv:`` in it.
                    o2["payload"] = {k: v for k, v in p.items() if k != "urn"}
            p = o2.get("payload")
            if p:
                keys = (("parentEntityId",) if o.get("op") == "move" else ()) + (
                    () if _node(o) else ("sourceEntityId", "source_entity_id",
                                         "targetEntityId", "target_entity_id"))
                if any(p.get(k) in mapping for k in keys):
                    o2["payload"] = {**p, **{k: mapping[p[k]] for k in keys if p.get(k) in mapping}}
            out.append(o2)
        return out, names

    async def _unique_violations(self, s, graph_id: str, main_id: str,
                                 written: Mapping[str, Optional[dict]],
                                 ontology_rules: Optional[OntologyRules],
                                 seen: Optional[Dict[Tuple[str, str, str], set]] = None,
                                 source: Optional[Tuple[str, str]] = None) -> List[dict]:
        """Each value of a field its type keeps unique (``EntityRule.unique_fields``) that a node
        ``written`` carries and another live node of the type carries too — another written here,
        or one on ``main`` this write leaves as it is: ``[{type, field, value, entities}]``. One
        query a type and field over ``main``'s rows (its layers, a fork's), kept to the values asked,
        then those nodes' current values. Nothing when no type keeps a field unique. ``seen``: what
        the pages before this one wrote, for a publish written a page at a time. ``source``: the
        ``(graph, branch)`` a squash copies rows from, whose values ``written`` holds only as their
        identity columns — read in full for the types that keep a field unique."""
        if ontology_rules is None or not any(r.unique_fields for r in ontology_rules.entity_types.values()):
            return []

        def _keys(v: Optional[dict]) -> List[Tuple[str, str, str]]:
            if not v or _is_edge_payload(v):
                return []
            etype = ontology_rules.canonical_entity_type(v.get("entityType"))
            rule = ontology_rules.entity_types.get(etype) if etype else None
            props = v.get("properties") or {}
            return [(etype, f, val) for f in sorted(rule.unique_fields if rule else ())
                    if (val := _key_text(props.get(f))) is not None]

        if source is not None:
            need = [eid for eid, v in written.items()
                    if v and not _is_edge_payload(v) and "properties" not in v
                    and (r := ontology_rules.entity_types.get(
                        ontology_rules.canonical_entity_type(v.get("entityType")) or ""))
                    and r.unique_fields]
            if need:
                full = await self._current_values(s, source[0], source[1], need)
                written = {**written, **{e: full[e] for e in need if full.get(e) is not None}}
        holders: Dict[Tuple[str, str, str], set] = {}
        for eid, v in written.items():
            for key in _keys(v):
                holders.setdefault(key, set()).add(eid)
        if not holders:
            return []
        if seen is not None:
            for key, ids in holders.items():
                earlier = seen.setdefault(key, set())
                ids |= earlier - set(written)
                earlier |= ids
        wanted: Dict[Tuple[str, str], set] = {}
        for etype, field_, val in holders:
            wanted.setdefault((etype, field_), set()).add(val)
        graph = await s.get(GraphORM, graph_id)
        found: set = set()
        for gid, bid, at in await self._layers(s, graph_id, main_id, graph.main_head_commit_seq):
            for (etype, field_), vals in wanted.items():
                found.update((await s.execute(
                    select(NodeVersionORM.entity_id).where(
                        NodeVersionORM.graph_id == gid, NodeVersionORM.branch_id == bid,
                        NodeVersionORM.commit_seq <= at, NodeVersionORM.entity_type == etype,
                        NodeVersionORM.payload["properties"][field_].astext
                        == any_(bindparam("vals", type_=ARRAY(Text)))).distinct(),
                    {"vals": sorted(vals)})).scalars().all())
        for eid, v in (await self._current_values(s, graph_id, main_id, found - set(written))).items():
            for key in _keys(v):
                if key in holders:
                    holders[key].add(eid)
        return [{"type": t, "field": f, "value": val, "entities": sorted(ids)}
                for (t, f, val), ids in sorted(holders.items()) if len(ids) > 1]

    async def _field_violations(self, s, graph_id: str, main_id: str,
                                written: Mapping[str, Optional[dict]],
                                ontology_rules: Optional[OntologyRules],
                                source: Optional[Tuple[str, str]] = None,
                                into: Optional[FieldFindings] = None) -> FieldFindings:
        """The property values a publish would write that their type's fields refuse
        (``EntityRule.fields``, ``EdgeRule.fields``; :func:`~.ontology.field_violations`), judged
        against each entity's value on ``main`` before the publish, so only what it changes is
        judged. Read for the nodes and relationships of a type that has field rules only: nothing
        when none has. ``source``: as :meth:`_unique_violations` takes it — the ``(graph, branch)``
        whose values ``written`` holds only as identity columns, read in full here.

        ``FIELD_CHECK_PAGE`` entities at a time, judged off the event loop, kept in ``into`` (else
        a new :class:`~.ontology.FieldFindings`): a hundred examples and the counts, never every
        violation, and never every value at once."""
        found = into if into is not None else FieldFindings()
        if ontology_rules is None or not any(
                r.fields for r in (*ontology_rules.entity_types.values(), *ontology_rules.edge_types.values())):
            return found

        def governed(v: Optional[dict]) -> bool:
            if not v:
                return False
            if _is_edge_payload(v):
                canon = ontology_rules.canonical_edge_type(v.get("edgeType") or v.get("edge_type"))
                rule = ontology_rules.edge_types.get(canon.upper()) if canon else None
            else:
                rule = ontology_rules.entity_types.get(
                    ontology_rules.canonical_entity_type(v.get("entityType")) or "")
            return bool(rule and rule.fields)

        ids = [eid for eid, v in written.items() if governed(v)]
        for page in _chunks(ids, config.FIELD_CHECK_PAGE):
            after = {eid: written[eid] for eid in page}
            if source is not None:
                need = [eid for eid in page if "properties" not in written[eid]]
                if need:
                    full = await self._current_values(s, source[0], source[1], need)
                    after.update({e: full[e] for e in need if full.get(e) is not None})
            before = await self._current_values(s, graph_id, main_id, page)
            found.add(await asyncio.to_thread(
                field_violations, [(eid, after[eid], before.get(eid)) for eid in page], ontology_rules))
        return found

    async def identities_taken(self, *, graph_id: str, branch_id: str,
                               names: Collection[str]) -> Tuple[set, Dict[str, str]]:
        """For the names new nodes would take as their id and urn: those taken — an entity of the
        branch holds the id (live or deleted, node or edge), or a live node carries the urn — and
        ``{name: id}`` for each only one deleted node ever carried as its urn, which a create of it
        brings back rather than a second entity with that urn (the projector deletes by urn)."""
        wanted = {n for n in names if n}
        if not wanted:
            return set(), {}
        async with self._session() as s:
            held = await self._current_skeletons(s, graph_id, branch_id, wanted)
            taken = set(held)
            # A name only a deleted entity holds as its id can still be one a deleted node carried
            # as its urn — a urn:uuid, whose id and urn are one — and so is brought back too.
            live = {e for e, skeleton in held.items() if skeleton is not None}
            holders = await self._holders_by_urn(s, graph_id, branch_id, wanted - live)
            state = await self._current_skeletons(
                s, graph_id, branch_id, {e for ids in holders.values() for e in ids})
        restore: Dict[str, str] = {}
        for name, ids in holders.items():
            if any((state.get(e) or {}).get("urn") == name for e in ids):
                taken.add(name)
            elif len(ids) == 1 and next(iter(ids)) in state and state[next(iter(ids))] is None:
                restore[name] = next(iter(ids))
        return taken, restore

    async def identity_scope(self, graph_id: str) -> str:
        """What an import derives node ids in: the data source at the root of the graph's fork
        lineage. A data source keeps its id while its graph is made again — a conversion
        abandoned and redone — and a fork shares its root's ids, so a file imported again lands
        on the nodes it made, wherever in the lineage it goes."""
        async with self._session() as s:
            root = (await self._layer_graph_ids(s, graph_id))[-1]
            graph = await s.get(GraphORM, root)
        return (graph.data_source_id if graph is not None else None) or root

    async def _holders_by_urn(self, s, graph_id: str, bid: str, urns) -> Dict[str, set]:
        """``{urn: entity ids}`` of the nodes whose rows on the branch — its own and ``main``'s,
        and up a fork's parents — ever carried each urn (``ix_nv_urn``). Who holds it now is the
        caller's to judge (:meth:`_current_skeletons`)."""
        main_id = await self._main_branch_id(s, graph_id)
        scopes = [(graph_id, sorted({bid, main_id}))] + [
            (gid, [b]) for gid, b, _at in (await self._layers(s, graph_id, main_id, 1 << 62))[1:]]
        stmt = (select(NodeVersionORM.urn, NodeVersionORM.entity_id)
                .where(NodeVersionORM.graph_id == bindparam("gid"),
                       NodeVersionORM.branch_id == any_(bindparam("bids", type_=ARRAY(Text))),
                       NodeVersionORM.urn == any_(bindparam("urns", type_=ARRAY(Text))))
                .distinct())
        out: Dict[str, set] = {}
        wanted = sorted(urns)
        for gid, bids in scopes:
            for chunk in _chunks(wanted, _IN_LIST_MAX):
                for urn, eid in (await s.execute(stmt, {"gid": gid, "bids": bids,
                                                        "urns": list(chunk)})).all():
                    out.setdefault(urn, set()).add(eid)
        return out

    async def _aimed(self, s, graph_id: str, bid: str, ops: Sequence[Mapping]) -> List[Mapping]:
        """``ops`` with each edge update or delete aimed at the edge its id names on the branch
        (:meth:`_edges_named`). An id that names only an item there is refused
        (:class:`NotAnEdge`); one that names nothing goes as it came."""
        asked = [o["entity_id"] for o in ops
                 if o.get("entity_kind") == "edge" and o.get("op") in ("update", "delete")]
        if not asked:
            return list(ops)
        named = await self._edges_named(s, graph_id, bid, asked)
        items = {i for i in asked if i in named and named[i] is None}
        if items:
            raise NotAnEdge(items)
        return [{**o, "entity_id": named[o["entity_id"]][0]}
                if o.get("entity_kind") == "edge" and o.get("op") in ("update", "delete")
                and named.get(o["entity_id"]) else o for o in ops]

    async def _aimed_as_written(self, s, graph_id: str, commit_id: str,
                                ops: Sequence[Mapping]) -> List[Mapping]:
        """A retried batch's edge ops aimed as its first attempt aimed them: at the ``edge:<id>``
        that attempt's commit wrote, when it wrote that and not ``<id>``. The edge may be deleted
        since, so what the branch holds now can't say."""
        wrote = set((await s.execute(select(EdgeVersionORM.entity_id).where(
            EdgeVersionORM.graph_id == graph_id, EdgeVersionORM.commit_id == commit_id)
        )).scalars())
        return [{**o, "entity_id": f"edge:{o['entity_id']}"}
                if o.get("entity_kind") == "edge" and o["entity_id"] not in wrote
                and f"edge:{o['entity_id']}" in wrote else o for o in ops]

    async def _entity_value_at(self, s, graph_id, branch_id, entity_id, seq) -> Optional[dict]:
        """One entity's value at ``seq`` (fork-aware): this graph, else the parent
        at the fork point (recursively)."""
        return (await self._values_at(s, graph_id, branch_id, [entity_id], seq)).get(entity_id)

    @staticmethod
    def _cascade_incident_edges(state: Dict[str, Optional[dict]]) -> List[str]:
        """Tombstone every live edge incident to a tombstoned node so that deleting
        a node cascades to its edges within the same commit (plan §16.5 #8). Mutates
        ``state`` in place and returns the cascaded edge ids. Edges pointing at an
        endpoint that *never existed* are left for the integrity guard to reject."""
        tomb = {eid for eid, p in state.items() if p is None}
        if not tomb:
            return []
        cascaded = [
            eid for eid, p in state.items()
            if p is not None
            and (p.get("sourceEntityId") or p.get("source_entity_id")) is not None
            and ((p.get("sourceEntityId") or p.get("source_entity_id")) in tomb
                 or (p.get("targetEntityId") or p.get("target_entity_id")) in tomb)
        ]
        for eid in cascaded:
            state[eid] = None
        return cascaded

    @staticmethod
    def _cascade_containment(state: Dict[str, Optional[dict]], containment_edge_types) -> List[str]:
        """Tombstone the containment-descendants of every tombstoned node, in-memory over a
        FULL state (the sync/merge path's analog of the DB-backed `_cascade_deletes`).
        Ontology-driven via *containment_edge_types* — walks parent→child along containment
        edges present in the state. Mutates ``state``; returns the cascaded node ids.
        (Incident-edge cleanup runs separately via `_cascade_incident_edges`.)"""
        cset = {t.upper() for t in (containment_edge_types or [])}
        if not cset:
            return []
        children: Dict[str, set] = {}
        parents_of: Dict[str, set] = {}
        for p in state.values():
            if p is None or not _is_edge_payload(p):
                continue
            if (p.get("edgeType") or "").upper() not in cset:
                continue
            src = p.get("sourceEntityId") or p.get("source_entity_id")
            tgt = p.get("targetEntityId") or p.get("target_entity_id")
            if src and tgt:
                children.setdefault(src, set()).add(tgt)
                parents_of.setdefault(tgt, set()).add(src)
        cascaded: List[str] = []
        deleted = {eid for eid, p in state.items() if p is None}
        frontier = set(deleted)
        while frontier:
            nxt: set = set()
            for parent in frontier:
                for child in children.get(parent, ()):
                    if child in deleted:
                        continue
                    ps = parents_of.get(child)               # delete only if NO parent survives
                    if ps and ps <= deleted:
                        state[child] = None
                        deleted.add(child)
                        cascaded.append(child)
                        nxt.add(child)
            frontier = nxt
        return cascaded

    @staticmethod
    def _assert_referential_integrity(state: Mapping[str, Optional[dict]]) -> None:
        live = {eid for eid, p in state.items() if p is not None}
        for eid, p in state.items():
            if p is None:
                continue
            src = p.get("sourceEntityId") or p.get("source_entity_id")
            tgt = p.get("targetEntityId") or p.get("target_entity_id")
            if src is None and tgt is None:
                continue  # a node
            if src not in live or tgt not in live:
                raise ConcurrencyError(
                    f"edge {eid} would dangle (endpoint tombstoned): {src}->{tgt}"
                )


def _redefines(before: Optional[dict], after: Mapping, kind: str) -> bool:
    """Whether writing *after* over *before* defines a (partly) NEW entity for the ontology: it
    did not exist, or a type-defining field changed — a node's type; an edge's type or either
    end. Such a write faces the full ontology gate; any other edit is exempt."""
    if not before:
        return True
    if kind == "node":
        return (before.get("entityType") or "") != (after.get("entityType") or "")
    return (str(before.get("edgeType") or before.get("edge_type") or "").upper()
            != str(after.get("edgeType") or after.get("edge_type") or "").upper()
            or _edge_src_tgt(before) != _edge_src_tgt(after))


def _untyped_creations(
    created: Mapping[str, Optional[dict]], kind_by_entity: Mapping[str, str],
    edited: Collection[str] = (),
) -> List[dict]:
    """Violations for entities about to be CREATED without a type (a node's ``entityType``, an
    edge's ``edgeType``). Every reader needs one, so this holds in every enforcement mode — one
    untyped node made every read of its draft fail. Callers pass only entities that do not exist
    yet: ones already stored untyped (legacy data) stay editable, so they can be fixed."""
    out: List[dict] = []
    for eid, v in created.items():
        if v is None:
            continue
        kind = kind_by_entity.get(eid, "node")
        name = v.get("displayName") or eid
        typed = v.get("entityType") if kind == "node" else (v.get("edgeType") or v.get("edge_type"))
        if typed:
            continue
        if eid in edited:
            # An EDIT of something this branch does not have — never a creation the user meant.
            out.append({"entity_id": eid, "kind": kind, "rule": "entity_not_found", "name": name,
                        "reason": f"'{name}' isn't on this draft — the change edits "
                                  f"{'an entity' if kind == 'node' else 'a relationship'} that does not "
                                  "exist here (it may have been deleted). Refresh the view and try again."})
        elif kind == "node":
            out.append({"entity_id": eid, "kind": kind, "rule": "missing_entity_type", "name": name,
                        "reason": f"'{name}' has no entity type. Choose a type from the ontology."})
        else:
            out.append({"entity_id": eid, "kind": kind, "rule": "missing_edge_type", "name": name,
                        "reason": "A relationship needs a relationship type from the ontology."})
    return out


def _fold_shared(
    base_state: Mapping[str, Optional[dict]],
    changes: Sequence["WorkingChangeORM"],
    set_fields: frozenset,
    resolutions: Mapping[str, Optional[dict]],
    base_by_entity: Optional[Mapping[str, Optional[dict]]] = None,
) -> Tuple[Dict[str, Optional[dict]], List[dict]]:
    """Fold a shared draft's working changes into head state with per-collaborator
    3-way field merge (shared-draft OCC, plan §8).

    The OCC ancestor is the value each edit was STAGED against (``base_by_entity``,
    resolved from ``WorkingChangeORM.base_content_hash``), NOT the live head — so a
    same-field clash is caught even across separate checkpoints, not just within one
    batch. Different actors' edits 3-way merge over that ancestor (disjoint union,
    same-field → conflict); then, if the live head (``base_state``) MOVED since staging
    (e.g. a concurrent ``apply_ops`` on the shared draft), the folded result is 3-way
    merged against the current head too — so a single-actor stale checkpoint conflicts
    instead of silently overwriting. ``resolutions`` (``{entity_id: payload|None}``)
    settles an entity outright.
    """
    head: Dict[str, Optional[dict]] = dict(base_state)
    conflicts: List[dict] = []
    by_entity: Dict[str, List["WorkingChangeORM"]] = {}
    for c in changes:                                    # arrive in seq order
        by_entity.setdefault(c.entity_id, []).append(c)
    base_by_entity = base_by_entity or {}

    for eid, chs in by_entity.items():
        if eid in resolutions:                           # caller settled this entity
            head[eid] = _normalize_resolution(resolutions[eid])
            continue
        current = base_state.get(eid)                    # live committed head
        ancestor = base_by_entity.get(eid, current)      # what the editors staged against
        order: List[str] = []                            # actors, first-seen order
        net: Dict[str, Optional[dict]] = {}
        for c in chs:
            # Each collaborator's ops COMPOSE onto the staged ancestor exactly as ``materialize``
            # folds a private draft: an update is a PATCH. Taking the last payload as the whole
            # value dropped every field a partial update did not mention — a new node renamed
            # before checkpoint lost its type, and the 3-way merge read the missing fields as
            # deletions.
            if c.actor not in net:
                order.append(c.actor)
                net[c.actor] = ancestor
            net[c.actor] = materialize(
                {eid: net[c.actor]},
                [{"entity_id": eid, "op": c.op, "payload": c.payload}])[eid]
        merged = net[order[0]]
        for a in order[1:]:                              # iterative 3-way over the staged ancestor
            out = three_way_merge(ancestor, merged, net[a], set_fields)
            merged = out.merged
            for cf in out.conflicts:
                conflicts.append({
                    "entity_id": eid, "path": list(cf.path),
                    "base": cf.base, "ours": cf.ours, "theirs": cf.theirs, "kind": cf.kind,
                })
        # OCC vs the live head: if it moved since these edits were staged, reconcile.
        if content_hash(ancestor) != content_hash(current):
            out = three_way_merge(ancestor, merged, current, set_fields)
            merged = out.merged
            for cf in out.conflicts:
                conflicts.append({
                    "entity_id": eid, "path": list(cf.path),
                    "base": cf.base, "ours": cf.ours, "theirs": cf.theirs, "kind": cf.kind,
                })
        head[eid] = merged
    return _collapse_empty_payloads(head), conflicts


def _is_edge_payload(payload: Mapping) -> bool:
    """Edge payloads carry both endpoints; node payloads don't.  Lets a composed
    state be split into nodes/edges without a second kind lookup (the same
    heuristic the referential-integrity guard uses)."""
    if not payload:
        return False
    has_src = "sourceEntityId" in payload or "source_entity_id" in payload
    has_tgt = "targetEntityId" in payload or "target_entity_id" in payload
    return has_src and has_tgt


def _curation_at_risk(human) -> CurationAtRisk:
    """The refusal for :meth:`GraphVersioningService._human_commit_in_sync_base`'s row."""
    commit_id, seq, kind, actor, created_at = human
    return CurationAtRisk(
        f"main has human changes from before the last sync (latest: {kind} commit {commit_id} "
        f"by {actor}); a sync would treat them as source data and could silently revert or "
        "delete them. A workspace admin can re-run with force to proceed.",
        {"id": commit_id, "seq": seq, "kind": kind, "actor": actor, "createdAt": created_at})


def _collapse_empty_payloads(state: Dict[str, Optional[dict]]) -> Dict[str, Optional[dict]]:
    """In place: collapse any degenerate EMPTY payload ({}) in a merged state to None (a tombstone).
    A {} entity has no identity (no urn/entityType/endpoints); three_way_merge can emit one on the
    auto-merge branch (both sides reduce every field to MISSING), and that value would otherwise slip
    past the cascade + referential-integrity guards (which key off ``p is None``) and net_delta as a
    live node — the delete/modify 500 class. Running this before those guards makes such a value
    delete + cascade like any other tombstone. Returns the same dict for chaining."""
    for eid, p in list(state.items()):
        if p is not None and not p:
            state[eid] = None
    return state


_RES_MISSING = object()


def _settle_conflicts(auto_merged: Optional[dict], resolution: Optional[dict], conflicts) -> Optional[dict]:
    """Apply a user conflict resolution by settling ONLY the conflicting field-paths on top of the
    3-way auto-merge — never a whole-entity replace. Any field the OTHER branch changed that this
    resolution didn't touch (a NON-conflicting change) therefore survives, instead of being silently
    dropped when the resolution payload omits it. A ``None`` resolution (accept deletion) or an
    entity-level delete/modify conflict (empty path) settles the whole entity, since the whole entity
    is the unit that diverged."""
    if resolution is None:
        return None
    if auto_merged is None or any(not c.path for c in conflicts):
        return resolution
    result = dict(auto_merged)
    for c in conflicts:
        _overlay_at_path(result, resolution, c.path)
    return result


def _overlay_at_path(target: dict, source, path) -> None:
    """Overlay ``source``'s value at ``path`` onto ``target``, copy-on-writing intermediate dicts so
    shared sub-objects are never mutated; if ``source`` lacks the path (the field was resolved to
    'removed') the leaf is deleted from ``target``."""
    sv = source
    for k in path:
        if isinstance(sv, Mapping) and k in sv:
            sv = sv[k]
        else:
            sv = _RES_MISSING
            break
    node = target
    for k in path[:-1]:
        child = node.get(k)
        child = dict(child) if isinstance(child, dict) else {}
        node[k] = child
        node = child
    leaf = path[-1]
    if sv is _RES_MISSING:
        node.pop(leaf, None)
    else:
        node[leaf] = sv


def _normalize_resolution(payload: Optional[dict]) -> Optional[dict]:
    """Interpret a conflict resolution. ``None`` means "delete this entity"; so does a
    degenerate EMPTY payload (``{}``) — which is what a client sends when it encodes "accept the
    upstream deletion" of a delete/modify conflict as an empty object instead of ``null`` (the
    whole-entity ``setIn(seed, [], null)`` case). Mapping both to ``None`` keeps an accepted
    deletion from landing as a LIVE but identity-less node (no urn/entityType), which then fails
    GraphNode validation on every read (the reported 500). A real resolution payload is returned
    unchanged."""
    return payload or None


def _edge_src_tgt(p: Mapping) -> Tuple[str, str]:
    return (p.get("sourceEntityId") or p.get("source_entity_id") or "",
            p.get("targetEntityId") or p.get("target_entity_id") or "")


def _parent_child(p: Mapping, dirs: Mapping[str, bool]) -> Tuple[str, str]:
    """A containment edge's ``(parent, child)``, by its type's direction: ``dirs`` is
    ``{TYPE: child is source}`` (:func:`containment_directions`) — a ``BELONGS_TO`` points child
    -> parent, a ``CONTAINS`` parent -> child."""
    src, tgt = _edge_src_tgt(p)
    etype = str(p.get("edgeType") or p.get("edge_type") or "").upper()
    return (tgt, src) if dirs.get(etype) else (src, tgt)


def _graphnode_dict(entity_id: str, urn: str, payload: dict) -> dict:
    """Reader-compatible GraphNode shape (by alias) from a version payload. Surfaces the same
    top-level denormalised fields FalkorDB returns (``_node_from_props``) so a draft node is
    shaped identically to main; ``childCount`` is stamped separately by ``_attach_child_counts``."""
    return {
        "urn": urn,
        "entityId": entity_id,
        # "unknown" like main's reader (``_node_from_props``): writes refuse an untyped creation,
        # but one stored before that rule must still read — shown so it can be retyped, never a
        # 500 that takes the whole draft down with it.
        "entityType": payload.get("entityType") or "unknown",
        "displayName": payload.get("displayName") or "",
        "qualifiedName": payload.get("qualifiedName"),
        "description": payload.get("description"),
        "properties": payload.get("properties") or {},
        "tags": payload.get("tags") or [],
        "layerAssignment": payload.get("layerAssignment"),
        "sourceSystem": payload.get("sourceSystem"),
        "lastSyncedAt": payload.get("lastSyncedAt"),
        # OCC token: content_hash of THIS stored payload (matches the version row's content_hash, so
        # the client can echo it as `baseVersion` and the server resolves the base it edited from).
        "version": content_hash(payload),
    }


def _set_child_count(nd: dict, cc: int) -> None:
    """Stamp a reader node dict with its containment ``childCount`` (top-level field + mirrored
    into ``properties`` — the canvas reads either). The one attach shape every branch/as-of node
    read shares, so drafts stay at parity with FalkorDB's per-read child counts."""
    nd["childCount"] = cc
    nd["properties"] = {**(nd.get("properties") or {}), "childCount": cc}


def _graphedge_dict(entity_id: str, payload: dict, urn_of: Mapping) -> dict:
    src, tgt = _edge_src_tgt(payload)
    return {
        "id": entity_id,
        "sourceUrn": urn_of.get(src, f"gv:{src}"),
        "targetUrn": urn_of.get(tgt, f"gv:{tgt}"),
        "edgeType": payload.get("edgeType") or payload.get("edge_type") or "unknown",   # never a 500 (see above)
        "confidence": payload.get("confidence"),
        "properties": payload.get("properties") or {},
        "version": content_hash(payload),       # OCC token (see _graphnode_dict)
    }


def _decision_is(state, decision: str) -> bool:
    """Whether a change's decision (``(row, holds)`` or None) is what a review's list narrows to:
    ``undecided`` (none that still holds), ``stale`` (one made before an edit), or a verdict."""
    if decision == "undecided":
        return state is None or not state[1]
    if decision == "stale":
        return state is not None and not state[1]
    return state is not None and state[1] and state[0].verdict == decision


def _chunks(seq, n):
    for i in range(0, len(seq), max(1, n)):
        yield seq[i:i + max(1, n)]


def _derived_node_id(scope: str, row: Mapping[str, Any]) -> Optional[str]:
    """A new node's id as an import makes it (doc 18 §3): a ``urn:uuid`` the row brings — as its
    ``entity_id``, ``id`` or ``urn`` — in canonical form; else one derived from its urn, as an
    import by urn derives it, else from its own id. ``None`` for a row with neither."""
    from .import_export.resolve import pointer_id, pointer_seed
    for v in (row.get("entity_id"), row.get("id"), row.get("urn")):
        if uuid_urn(v):
            return uuid_urn(v)
    seed = pointer_seed(row.get("urn")) or pointer_seed(row.get("entity_id"), row.get("id"))
    return pointer_id(scope, seed) if seed else None


def _derived_edge_id(scope: str, row: Mapping[str, Any], source: str, target: str,
                     edge_type: str) -> str:
    """A new edge's id as an import makes it: a ``urn:uuid`` the row brings, in canonical form;
    else one derived from its own id, or — with none — from its ends and type."""
    from .import_export.resolve import edge_pointer_id, key_value
    for v in (row.get("entity_id"), row.get("id")):
        if uuid_urn(v):
            return uuid_urn(v)
    own = key_value(row.get("entity_id")) or key_value(row.get("id"))
    return (derived_entity_id("edge", f"{scope}/pointer:{own}") if own
            else edge_pointer_id(scope, source, target, edge_type))


def _id_to_take(derived: Optional[str], back: Set[str], held: Collection[str]) -> str:
    """The id a synced entity main holds no live one of takes: a deleted one that last carried
    what names it (``back``), brought back — the one it derives first; else the id it derives,
    as an import mints it, unless another entity holds that; else a new v7."""
    if derived in back:
        return derived
    if len(back) == 1:
        return next(iter(back))
    return derived if derived and derived not in held else new_entity_id()


# Above this many edges the containment-loop pass runs in a thread, off the event loop.
_CYCLE_THREAD_MIN = 5000
# Why a containment edge that would close a loop is refused.
CONTAINMENT_LOOP = "This move would create a containment loop."


def _containment_cycle_edges(edges: Sequence[Tuple[str, str, str]],
                             checks: Sequence[Tuple[str, str, str]]) -> set:
    """The ids in *checks* — ``(edge_id, parent, child)`` — whose edge closes a containment
    loop in *edges* (the same shape, the checked edges included): the child is an ancestor of
    the parent once every version of the edge itself is set aside. O(V+E).

    An edge whose ends sit in different strongly connected components is on no loop. Inside
    one, an edge with no other version in *edges* always is: a shortest way back from its child
    to its parent never runs along the edge itself. Only a re-pointed edge — its stored version
    still listed beside the new one — needs a search that sets both aside."""
    adj: Dict[str, List[Tuple[str, str]]] = {}
    versions: Dict[str, int] = {}
    for eid, a, b in edges:
        if a and b:
            adj.setdefault(a, []).append((eid, b))
            adj.setdefault(b, [])
            versions[eid] = versions.get(eid, 0) + 1
    comp = _strongly_connected(adj)
    out: set = set()
    for eid, a, b in checks:
        ca = comp.get(a)
        if a == b or ca is None or ca != comp.get(b):
            continue
        if versions.get(eid, 0) <= 1:
            out.add(eid)
            continue
        seen, stack = {b}, [b]
        while stack and eid not in out:
            for oeid, m in adj[stack.pop()]:
                if oeid == eid or m in seen or comp.get(m) != ca:
                    continue
                if m == a:
                    out.add(eid)
                    break
                seen.add(m)
                stack.append(m)
    return out


def _strongly_connected(adj: Mapping[str, Sequence[Tuple[str, str]]]) -> Dict[str, int]:
    """Tarjan's strongly connected components, iteratively (a hierarchy can be deeper than
    Python's recursion limit): node → component number."""
    index: Dict[str, int] = {}
    low: Dict[str, int] = {}
    on_stack: set = set()
    stack: List[str] = []
    comp: Dict[str, int] = {}
    counter = ncomp = 0
    for root in adj:
        if root in index:
            continue
        index[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on_stack.add(root)
        work = [(root, 0)]
        while work:
            v, i = work[-1]
            nbrs = adj[v]
            if i < len(nbrs):
                work[-1] = (v, i + 1)
                w = nbrs[i][1]
                if w not in index:
                    index[w] = low[w] = counter
                    counter += 1
                    stack.append(w)
                    on_stack.add(w)
                    work.append((w, 0))
                elif w in on_stack:
                    low[v] = min(low[v], index[w])
                continue
            work.pop()
            if work:
                u = work[-1][0]
                low[u] = min(low[u], low[v])
            if low[v] == index[v]:
                while True:
                    w = stack.pop()
                    on_stack.discard(w)
                    comp[w] = ncomp
                    if w == v:
                        break
                ncomp += 1
    return comp


# asyncpg caps bind parameters at 32767 (signed int16) per statement — stricter than
# PostgreSQL's own 65535. Stay under it with headroom. A multi-row INSERT costs
# rows × columns params.
_PG_MAX_BIND_PARAMS = 32000

# Max ids in a single ``... IN (:ids)`` predicate (the list dominates the param count;
# a handful of fixed predicates add the rest) — keeps a cascade's bounded reads safe.
_IN_LIST_MAX = 20000
#: Database errors a write lost to a concurrent writer, which re-running it settles
#: (:meth:`GraphVersioningService._retry_seq`): a deadlock, a serialization failure, a lock wait past
#: its lock_timeout.
_RETRYABLE_SQLSTATES = frozenset({"40P01", "40001", "55P03"})


#: A branch's head pointers for the ids bound as ``ids`` (:meth:`GraphVersioningService._newest_rows`).
_HEADS_BY_ID = select(EntityHeadORM.entity_id, EntityHeadORM.entity_kind, EntityHeadORM.head_version_id).where(
    EntityHeadORM.graph_id == bindparam("graph_id"), EntityHeadORM.branch_id == bindparam("branch_id"),
    EntityHeadORM.entity_id == any_(bindparam("ids", type_=ARRAY(Text))))


#: A payload's user property names, as a JSON array: its ``properties`` keys, none when they are
#: not an object, NULL when it holds none (:meth:`GraphVersioningService._property_names_at`).
_PROPERTY_NAMES_PATH = 'strict $ ? (@.type() == "object").keyvalue().key'
#: The names of those whose value is native to FalkorDB: a string, number or boolean, or an array
#: of only those (empty included) — ``falkordb_provider._is_native_value``.
_NATIVE_NAMES_PATH = (
    'strict $ ? (@.type() == "object").keyvalue() ? (@.value.type() == "string" '
    '|| @.value.type() == "number" || @.value.type() == "boolean" || (@.value.type() == "array" '
    '&& !exists(@.value[*] ? (!(@.type() == "string" || @.type() == "number" '
    '|| @.type() == "boolean"))))).key')


def _skeleton_columns(model, kind: str) -> tuple:
    """The columns :func:`_skeleton_of` reads of a version row: its op and stored hash, a node's
    urn and type, an edge's type and ends — never its payload, but for an edge's type that only
    its payload has."""
    return (model.op, model.content_hash,
            *((model.urn, model.entity_type, null(), null()) if kind == "node" else
              (null(), func.coalesce(model.edge_type, model.payload["edge_type"].astext),
               model.source_entity_id, model.target_entity_id)))


def _skeleton_of(kind: str, op, chash, urn, typ, src, tgt) -> Optional[dict]:
    """An entity as :meth:`GraphVersioningService._skeletons_at` gives it, from its version row's
    :func:`_skeleton_columns`: a node as ``{urn, entityType}``, an edge as ``{edgeType,
    sourceEntityId, targetEntityId}``, an empty payload as ``{}``; None for a delete or a null
    payload."""
    if op == "delete" or chash == _HASH_NONE:
        return None
    if chash == _HASH_EMPTY:
        return {}
    if kind == "node":
        return {k: v for k, v in (("urn", urn), ("entityType", typ)) if v is not None}
    return {k: v for k, v in (("edgeType", typ), ("sourceEntityId", src), ("targetEntityId", tgt)) if v}


def _planned_stored(kind: str, op, chash, *_identity) -> Optional[_Stored]:
    """An entity's :class:`_Stored` as far as a squash's plan reads it (:func:`_plan_squash`: its
    kind and hash), from its version row's :func:`_skeleton_columns`; None where
    :meth:`GraphVersioningService._hashes_at` gives none (a delete, an empty or a null payload)."""
    if op == "delete" or chash in (_HASH_EMPTY, _HASH_NONE):
        return None
    return _Stored(kind, chash, None, None)


def _plan_and_prior(rows: Mapping[str, tuple]) -> Tuple[Dict[str, _Stored], Dict[str, Optional[dict]]]:
    """Entities' version rows at a seq (:meth:`GraphVersioningService._skeleton_rows_at`) as the
    two reads a squash makes of them: what ``_hashes_at`` gives as far as its plan reads it
    (:func:`_planned_stored`), and what ``_skeletons_at`` gives, the values its gates judge against
    (:func:`_skeleton_of`) — pure CPU, run in a thread."""
    plan = {}
    for eid, row in rows.items():
        st = _planned_stored(*row)
        if st is not None:
            plan[eid] = st
    return plan, {eid: _skeleton_of(*row) for eid, row in rows.items()}


def _property_names_column(model, native: bool):
    """A version row's user property names, as a JSON array, read in SQL
    (:meth:`GraphVersioningService._property_names_at`): with ``native``, only those whose value
    FalkorDB stores as a property."""
    path = cast(literal(_NATIVE_NAMES_PATH if native else _PROPERTY_NAMES_PATH), JSONPATH)
    return func.jsonb_path_query_array(model.payload["properties"], path, type_=JSONB)


def _latest_versions(model, columns: Sequence[Any], graph_id: str, branch_id: str, seq: int):
    """Each of the ids bound as ``ids`` (an array, no repeats), as its newest version row on
    ``branch_id`` at or before ``seq`` had it: rows ``(entity_id, *columns)``, none for an id with
    no such row. One backward probe of ``ix_*_entity_hist`` per id, stopping at the first row —
    where ``DISTINCT ON`` read and sorted every version each entity ever had, on every branch, so
    its cost grew with the history, not with the ids asked. The branch as an expression no index
    can serve, as ``digest`` has it: while the statistics don't know the branch (a draft, a graph
    grown since they were taken), ``ix_*_branch_changeset`` costs the same as the entity's index,
    and was taken — read the branch's every version for each id."""
    ids = func.unnest(bindparam("ids", type_=ARRAY(Text))).table_valued("e").render_derived(name="i")
    cols = [c.label(f"c{n}") for n, c in enumerate(columns)]
    latest = (select(*cols)
              .where(model.graph_id == graph_id, func.coalesce(model.branch_id, "") == branch_id,
                     model.entity_id == ids.c.e, model.commit_seq <= seq)
              .order_by(model.commit_seq.desc(), model.created_at.desc()).limit(1)
              .lateral("l"))
    return select(ids.c.e, *[latest.c[f"c{n}"] for n in range(len(cols))]).select_from(
        ids.join(latest, true()))
def _payloads_by_hash(model, graph_id: str):
    """The payload of each id bound as ``ids`` with the content hash at the same place in
    ``hashes``, from any of its versions in the graph: rows ``(entity_id, payload)``, none for a
    pair no version holds. One probe of ``ix_*_entity_hist`` per id."""
    pairs = func.unnest(bindparam("ids", type_=ARRAY(Text)), bindparam("hashes", type_=ARRAY(Text))
                        ).table_valued("e", "h").render_derived(name="w")
    hit = (select(model.payload.label("p"))
           .where(model.graph_id == graph_id, model.entity_id == pairs.c.e,
                  model.content_hash == pairs.c.h, model.payload.is_not(None))
           .limit(1)
           .lateral("v"))
    return select(pairs.c.e, hit.c.p).select_from(pairs.join(hit, true()))


# Nodes, by id, whose names :meth:`GraphVersioningService.schema_counts` samples per type.
_SCHEMA_SAMPLE_ROWS = 50_000
# Graphs whose schema counts this process keeps, for their head at the time (least recent out first).
_SCHEMA_COUNTS_KEPT = 64
_schema_counts_cache: "OrderedDict[Tuple[str, int], Dict[str, object]]" = OrderedDict()

# Data sources per round of ``main_heads``: its head-commit read binds four parameters per graph.
_HEADS_PER_READ = _PG_MAX_BIND_PARAMS // 5

# Rows per statement where a draft's first read builds its overlay (``_head_index``): the read runs
# on the web process's event loop, and each statement's rows are turned into Python objects there
# in one uninterrupted step — 20k at a time was a few hundred milliseconds of nothing else served.
_HEAD_PAGE = 5000

# Heads a page of a draft too large to list reads before it answers with what it found (maybe
# nothing) and where to go on from: a filter few changes match is answered a stretch at a time.
_FLAT_SCAN = 50_000

#: This process's change indexes (change_index.py), bounded by the entries they hold together.
_CHANGE_INDEXES = IndexCache(lambda: config.CHANGE_INDEX_CACHE_ENTRIES)
#: The changes inside each container of drafts too large to list, one per version of each.
_INSIDE_COUNTS = IndexCache(lambda: config.CHANGE_INDEX_CACHE_ENTRIES)
#: Revisions being kept in the background in this process, and the tasks keeping them.
_REVISIONS_KEEPING: set = set()
_BACKGROUND: set = set()


def _names(v: "_Stored") -> list:
    return [v.type, v.name, v.qname, v.urn, v.src, v.tgt]


def _revision_row(eid: str, before: Optional["_Stored"], after: Optional["_Stored"]) -> list:
    """One entity a revision changed, as it is kept (``change_sets.RevisionRow``)."""
    names_after = _names(after) if after is not None else None
    names_before = _names(before) if before is not None else None
    return [eid, (after or before).kind, before.content_hash if before is not None else None,
            after.content_hash if after is not None else None, names_after,
            names_before if names_before != names_after else None]


def _stored_of(kind: str, chash: Optional[str], names: Optional[list]) -> Optional["_Stored"]:
    if chash is None:
        return None
    typ, name, qname, urn, src, tgt = names
    return _Stored(kind, chash, urn, typ, src, tgt, name, qname)


def _compose_revisions(revisions: Sequence[Sequence[list]]) -> List[tuple]:
    """Consecutive revisions' own changes as one window's: each entity as its first revision there
    found it and as its last one left it — ``(entity_id, before, after)``, each a :class:`_Stored`
    or None. Pure CPU, run in a thread."""
    first: Dict[str, tuple] = {}
    last: Dict[str, tuple] = {}
    for rows in revisions:
        for eid, kind, before, after, names_after, names_before in rows:
            if eid not in first:
                first[eid] = (kind, before, names_before if names_before is not None else names_after)
            last[eid] = (after, names_after)
    out = []
    for eid, (kind, before, names_before) in first.items():
        after, names_after = last[eid]
        out.append((eid, _stored_of(kind, before, names_before), _stored_of(kind, after, names_after)))
    return out
#: History calendars by (graph, main head, time zone, view): a new revision moves the head, so an
#: answer is never served for a head it was not counted at.
_HISTORY_MONTHS: "OrderedDict[tuple, Dict[str, object]]" = OrderedDict()
_HISTORY_MONTHS_KEPT = 256
#: Bounds every statement of a session a person waits on (``_bounded_session``). SET LOCAL takes
#: no parameter; set_config(..., is_local => true) is SET LOCAL, and keeps the value bound.
_STATEMENT_TIMEOUT = text("SELECT set_config('statement_timeout', :ms, true)")
_QUERY_CANCELED = "57014"
#: Contributors a window's summary names; past this it counts them.
_WINDOW_CONTRIBUTORS_LISTED = 50


def _filtered_total(index: ChangeIndex, kind: Optional[str], statuses: Sequence[str],
                    type_: Optional[str], q: Optional[str]) -> Optional[int]:
    """How many of a counted index's changes a filter keeps, from its counts: by kind, status and
    type. None for a filter by text, which only reading the changes answers."""
    if (q or "").strip():
        return None
    wanted = tuple(statuses or ()) or ("added", "modified", "removed")
    if type_ is not None:
        return sum(row[st] for row in index.by_type for st in wanted
                   if row["type"] == type_ and (kind is None or row["kind"] == kind))
    counts = {None: index.counts, "node": index.entity_counts, "edge": index.edge_counts,
              "structure": index.structure_counts}.get(kind) or {}
    return sum(counts.get(st, 0) for st in wanted)


def _add_draft_page(builder: ChangeIndexBuilder, heads: Mapping[str, "_Head"],
                    before: Mapping[str, "_Stored"]) -> None:
    """A page of a draft's heads into its change index: each against ``main`` at the branch
    point, a head that is not live as gone. Pure CPU, run in a thread."""
    builder.add_pairs((eid, before.get(eid), h if h.live else None) for eid, h in heads.items())


def _counted_tree_summary(index: ChangeIndex, changed: int) -> Dict[str, object]:
    """The Changes tree's summary (``DiffSummaryResponse``) of an origin too large to lay out
    as a tree — no groups, its counts from the change index, ``tooLarge`` naming the tree's cap
    — so the panel says how much changed and lists it from ``/graphs/{gid}/diff/entries``."""
    return {"groups": [], "groupTotal": 0, "counts": dict(index.counts),
            "entityCounts": dict(index.entity_counts or {}), "edgeCounts": dict(index.edge_counts or {}),
            "impact": dict(index.impact),
            "tooLarge": {"changed": changed, "limit": config.DIFF_TREE_MAX_CHANGES}}


def _add_window_chunk(builder: ChangeIndexBuilder, ids: Sequence[str],
                      before: Mapping[str, "_Stored"], after: Mapping[str, "_Stored"]) -> None:
    """A chunk of the entities a window of ``main`` touched into its change index, each as it
    was at the window's start and at its end. Pure CPU, run in a thread."""
    builder.add_pairs((eid, before.get(eid), after.get(eid)) for eid in ids)

# Upper bound on a single cascade-delete's containment subtree, so a pathological graph
# can't run unbounded. Generous; the chunked writes handle the volume.
_CASCADE_MAX_NODES = 1_000_000


def _rows_per_insert(dicts: List[dict]) -> int:
    """Rows per multi-row INSERT so rows × columns stays under the bind-param cap.
    Bounded by ``INGEST_BATCH_SIZE`` so it never exceeds the configured batch size."""
    ncols = len(dicts[0]) if dicts else 1
    return max(1, min(config.INGEST_BATCH_SIZE, _PG_MAX_BIND_PARAMS // ncols))


def _most_commits_first(commits: Iterable[Tuple[str, int]]) -> List[str]:
    """The actors of ``(actor, commit_seq)`` pairs, most commits first, then the latest."""
    count: Dict[str, int] = {}
    latest: Dict[str, int] = {}
    for actor, seq in commits:
        count[actor] = count.get(actor, 0) + 1
        latest[actor] = max(latest.get(actor, 0), seq)
    return sorted(count, key=lambda a: (-count[a], -latest[a]))


def _delta_stats(deltas: List[Delta]) -> dict:
    out = {"create": 0, "update": 0, "delete": 0}
    for d in deltas:
        out[d.op] += 1
    return out


def _plan_squash(
    heads: Mapping[str, "_Head"], main: Mapping[str, "_Stored"], gone: Collection[str],
    reread: Callable[["_Head"], bool],
) -> Tuple[List["_SquashRow"], List[str]]:
    """The narrow squash's plan: ``net_delta(main, draft)`` over the entities a draft changed, told
    from content hashes alone. ``heads`` are the draft's (:meth:`_head_index`), ``main`` its
    live values at the same seq (:meth:`_hashes_at`), ``gone`` the draft's live entities the
    squash deletes all the same (edges on a node it deleted). Returns ``(rows, reread)``: the rows
    to write, and the live entities ``reread`` picks whose payload must be read to decide (a type
    the ontology spells differently) — in entity order."""
    rows: List[_SquashRow] = []
    lane: List[str] = []
    for eid in sorted(heads):
        h = heads[eid]
        b = main.get(eid)
        live = h.live and bool(h.table) and eid not in gone
        if live and reread(h):
            lane.append(eid)
        elif live and b is None:
            rows.append(_SquashRow(eid, h.table, "create", h.version_id, None, h.content_hash))
        elif not live and b is not None:
            rows.append(_SquashRow(eid, h.kind, "delete", None, b.content_hash, _HASH_NONE))
        elif live and b.content_hash != h.content_hash:
            rows.append(_SquashRow(eid, h.table, "update", h.version_id, b.content_hash, h.content_hash))
    return rows, lane


def _written_values(copies: Sequence["_SquashRow"], heads: Mapping[str, "_Head"],
                    deltas: Sequence[Delta]) -> Dict[str, Optional[dict]]:
    """What a narrow squash writes, in entity order as the gates judge it: a copied row's value as
    its identity columns give it (:func:`_head_skeleton`), a delta's payload."""
    written: Dict[str, Optional[dict]] = {r.entity_id: _head_skeleton(heads[r.entity_id])
                                          for r in copies}
    written.update({d.entity_id: d.payload for d in deltas})
    return {eid: written[eid] for eid in sorted(written)}


def _head_skeleton(h: "_Head") -> dict:
    """A head's value as its version row's identity columns give it — :meth:`_skeletons_at`'s
    shape, plus a node's displayName, which the gate's messages name it by."""
    if h.table == "edge":
        return {k: v for k, v in (("edgeType", h.type), ("sourceEntityId", h.src),
                                  ("targetEntityId", h.tgt)) if v}
    return {k: v for k, v in (("urn", h.urn), ("entityType", h.type), ("displayName", h.name))
            if v is not None}


def _deltas_to_diff_vs_main(
    deltas: List[Delta], theirs: Mapping[str, Optional[dict]],
) -> Dict[str, list]:
    """Reshape a squash (``net_delta(theirs, merged)``) into the UI's
    ``DiffVsMainResponse`` shape — added/removed/modified with whole-payload
    before/after, exactly what :meth:`diff_branch_vs_base` emits — so a PR's Files
    Changed renders through the identical canvas/diff overlay. ``before`` is the
    target-side payload (``theirs``; a delete carries ``payload=None``, so its before
    must come from here); ``after`` is the merged payload."""
    added: List[dict] = []
    removed: List[dict] = []
    modified: List[dict] = []
    for d in deltas:
        before = theirs.get(d.entity_id)
        kind = "edge" if _is_edge_payload(d.payload or before or {}) else "node"
        if d.op == "create":
            added.append({"entityId": d.entity_id, "kind": kind, "after": d.payload})
        elif d.op == "delete":
            removed.append({"entityId": d.entity_id, "kind": kind, "before": before})
        else:
            modified.append({"entityId": d.entity_id, "kind": kind, "before": before, "after": d.payload})
    return {"added": added, "removed": removed, "modified": modified}


# --------------------------------------------------------------------------- #
# Hierarchical diff — reshape a flat squash into a lazy-loadable containment    #
# tree for the review UIs (canvas Changes panel + PR Files Changed). Pure /     #
# in-memory over two materialised states, so it is unit-testable without a DB.  #
# --------------------------------------------------------------------------- #
_OP_STATUS = {"create": "added", "update": "modified", "delete": "removed"}


def _build_diff_hierarchy(
    merged: Mapping[str, Optional[dict]],
    theirs: Mapping[str, Optional[dict]],
    containment_edge_types,
) -> dict:
    """Index a flat squash (``net_delta(theirs, merged)``) as a containment tree.

    Changed nodes nest under their real containment parent, walked up to a root; a change with
    no containment parent appears as its OWN top-level row (consistently named, whether or not it
    has changed descendants); a non-containment edge change is bucketed by edgeType.
    A containment-edge change is *structural* when its child node changed too — implied by that
    create/delete, it counts toward the global totals but never gets its own row. One whose child
    did not change (a commit of links alone, as a large import's later windows are; a move) is
    shown as itself, bucketed by edgeType like a relationship. The PR
    path passes full merge states (every container present); the branch path passes its changes
    plus the unchanged ancestor skeleton. O(changed + containment edges in the states).

    Returns an index consumed by :func:`_hierarchy_summary_view` / `_hierarchy_children_view`.
    """
    cset = {t.upper() for t in (containment_edge_types or [])}
    deltas = net_delta(theirs, merged)
    delta_by_eid: Dict[str, Delta] = {d.entity_id: d for d in deltas}

    def payload_of(eid: str) -> dict:
        p = merged.get(eid)
        return (p if p is not None else theirs.get(eid)) or {}

    def is_edge(eid: str) -> bool:
        return _is_edge_payload(payload_of(eid))

    # child -> parent from containment edges (theirs first so merged wins on a reparent; a
    # deleted edge survives only in theirs, keeping a deleted child under its old parent).
    parent_of: Dict[str, str] = {}
    for state in (theirs, merged):
        for p in state.values():
            if not p or not _is_edge_payload(p):
                continue
            if (p.get("edgeType") or "").upper() not in cset:
                continue
            src = p.get("sourceEntityId") or p.get("source_entity_id")
            tgt = p.get("targetEntityId") or p.get("target_entity_id")
            if src and tgt:
                parent_of[tgt] = src

    changed_nodes = [eid for eid in delta_by_eid if not is_edge(eid)]
    changed_edges = [eid for eid in delta_by_eid if is_edge(eid)]

    def structural(eid: str) -> bool:
        p = payload_of(eid)
        return ((p.get("edgeType") or "").upper() in cset
                and (p.get("targetEntityId") or p.get("target_entity_id")) in delta_by_eid)

    def ancestors(eid: str) -> List[str]:
        chain: List[str] = []
        cur = parent_of.get(eid)
        while cur is not None and cur not in chain and len(chain) < 64:
            chain.append(cur)
            cur = parent_of.get(cur)
        return chain

    # relevant tree nodes = changed nodes + their (possibly unchanged) containment ancestors
    relevant: set = set(changed_nodes)
    for eid in changed_nodes:
        relevant.update(ancestors(eid))

    children_of: Dict[str, List[str]] = {}              # forest: each node has ≤1 parent
    for eid in relevant:
        par = parent_of.get(eid)
        if par in relevant:
            children_of.setdefault(par, []).append(eid)

    buckets: Dict[str, List[str]] = {}
    roots: List[str] = []
    for eid in relevant:
        if parent_of.get(eid) in relevant:
            continue                                     # nested under a relevant container
        if eid in children_of:
            roots.append(eid)                            # top-level container w/ changed descendants
        else:                                            # parent-less changed leaf → type bucket (scale)
            buckets.setdefault("type:" + (payload_of(eid).get("entityType") or "Other"), []).append(eid)
    for eid in changed_edges:
        if structural(eid):
            continue                                     # implied by its child's own change
        buckets.setdefault("edge:" + (payload_of(eid).get("edgeType") or "Relationship"), []).append(eid)

    # A SINGLE-member bucket reads better as that entity by name — so a lone changed domain shows
    # by name (consistent with a changed container that has children), while only genuinely large
    # same-type groups stay bucketed. This also bounds the top level: a flat graph with no
    # containment would otherwise promote every changed node to its own (truncatable) root.
    for key in list(buckets):
        if len(buckets[key]) == 1:
            roots.append(buckets.pop(key)[0])

    # per-container rollup of changed-node counts (memoised DFS over the forest)
    subtree: Dict[str, dict] = {}

    def rollup(eid: str) -> dict:
        if eid in subtree:
            return subtree[eid]
        c = {"added": 0, "modified": 0, "removed": 0}
        d = delta_by_eid.get(eid)
        if d is not None and not is_edge(eid):
            c[_OP_STATUS[d.op]] += 1
        for ch in children_of.get(eid, ()):
            cc = rollup(ch)
            for k in c:
                c[k] += cc[k]
        subtree[eid] = c
        return c

    def node_view(eid: str) -> dict:
        d = delta_by_eid.get(eid)
        child = children_of.get(eid, [])
        p = payload_of(eid)
        single = {"added": 0, "modified": 0, "removed": 0}
        if d is not None:
            single[_OP_STATUS[d.op]] += 1
        ends: dict = {}
        if is_edge(eid):                                  # edge change → "source → target" + edgeType
            src = p.get("sourceEntityId") or p.get("source_entity_id") or "?"
            tgt = p.get("targetEntityId") or p.get("target_entity_id") or "?"
            src_name = payload_of(src).get('displayName') or src
            tgt_name = payload_of(tgt).get('displayName') or tgt
            label = f"{src_name} → {tgt_name}"
            entity_type = p.get("edgeType")
            # Each end named and typed, and where each sits: its containers' names, top down.
            named = lambda ids: [payload_of(a).get("displayName") or payload_of(a).get("urn") or a  # noqa: E731
                                 for a in reversed(ids)]
            ends = {"sourceName": src_name, "targetName": tgt_name,
                    "sourceType": payload_of(src).get("entityType"), "targetType": payload_of(tgt).get("entityType"),
                    "sourcePath": named(ancestors(src)), "targetPath": named(ancestors(tgt))}
        else:
            label = p.get("displayName") or p.get("urn") or eid
            entity_type = p.get("entityType")
        return {
            **ends,
            "key": eid,
            "kind": "container" if child else "leaf",
            "entityKind": "edge" if is_edge(eid) else "node",
            "label": label,
            "entityType": entity_type,
            "status": _OP_STATUS[d.op] if d else "unchanged",
            "counts": rollup(eid) if child else single,
            "childTotal": len(child),
            "deleted": bool(d and d.op == "delete"),
            "before": theirs.get(eid),
            "after": merged.get(eid),
        }

    def bucket_view(key: str) -> dict:
        members = buckets[key]
        c = {"added": 0, "modified": 0, "removed": 0}
        for m in members:
            d = delta_by_eid.get(m)
            if d:
                c[_OP_STATUS[d.op]] += 1
        kind, _, name = key.partition(":")
        return {
            "key": key, "kind": "bucket", "entityKind": "edge" if kind == "edge" else "node",
            "label": name,
            "entityType": name if kind == "type" else None,
            "status": None, "counts": c, "childTotal": len(members),
            "deleted": False, "before": None, "after": None,
        }

    root_views = sorted(
        (node_view(e) for e in roots),
        key=lambda g: (-sum(g["counts"].values()), g["label"].lower()),
    )
    bucket_views = sorted((bucket_view(k) for k in buckets), key=lambda g: g["label"].lower())

    # Split the change tally into entities (nodes) vs relationships (the edges shown as rows) so the
    # UI can show both dimensions clearly. Structural containment edges (suppressed in the tree)
    # are counted only in the grand total. ``impact`` stays an entityType rollup for the entity line.
    counts = {"added": 0, "modified": 0, "removed": 0}
    entity_counts = {"added": 0, "modified": 0, "removed": 0}
    edge_counts = {"added": 0, "modified": 0, "removed": 0}
    for d in deltas:
        st = _OP_STATUS[d.op]
        counts[st] += 1
        if is_edge(d.entity_id):
            if not structural(d.entity_id):
                edge_counts[st] += 1                       # an edge with its own row
        else:
            entity_counts[st] += 1
    impact: Dict[str, int] = {}
    for eid in relevant:
        et = payload_of(eid).get("entityType") or "Other"
        impact[et] = impact.get(et, 0) + 1

    return {
        "top": root_views + bucket_views,
        "counts": counts,
        "entity_counts": entity_counts,
        "edge_counts": edge_counts,
        "impact": impact,
        "children_of": children_of,
        "buckets": buckets,
        "node_view": node_view,
    }


def _hierarchy_summary_view(index: dict, limit: int) -> dict:
    """Top-level groups (capped) + global counts + entity/relationship split + entityType impact."""
    top = index["top"]
    return {
        "groups": top[: max(0, limit)],
        "groupTotal": len(top),
        "counts": index["counts"],
        "entityCounts": index["entity_counts"],
        "edgeCounts": index["edge_counts"],
        "impact": index["impact"],
    }


def _hierarchy_children_view(index: dict, key: str, limit: int, offset: int) -> dict:
    """One group's direct children (a page) — containers first, then leaves, label-ordered."""
    member_eids = index["children_of"].get(key) or index["buckets"].get(key) or []
    views = [index["node_view"](e) for e in member_eids]
    views.sort(key=lambda v: (0 if v["kind"] == "container" else 1, v["label"].lower(), v["key"]))
    return {"entries": views[offset: offset + max(0, limit)], "total": len(views)}
