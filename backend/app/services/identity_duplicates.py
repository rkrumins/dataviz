"""Merge the duplicates a mapped node identity left behind.

On a data source whose node identity is mapped (to ``id``…), a node the
identity stamp had not reached carried only that property, while every write
keyed nodes on ``urn``. Before ``stamp_identity_for`` was run ahead of such
writes, they created a COPY beside the ORIGINAL:

* the versioned path adopted an edge endpoint main had never recorded — read
  through the mapped identity, so recorded as ``urn = <its id>`` — and the
  projector's ``MERGE (n:Label {urn: …})`` then made a second node for it;
* ``save_custom_graph`` / ``create_node`` MERGEd by ``urn`` the same way.

The copy holds the edges the platform drew; the original keeps the source's.
Once the identity stamp has since reached the original, both carry the same
``urn``: projector reads and writes bind both, and its verification counts a
surplus.

:func:`find_identity_duplicates` reports them, writing nothing; each group is
one original (the node holding the mapped property — unstamped, or stamped by
the identity stamp, ``urnSource``) and its copies (a ``urn`` set by a write,
no ``urnSource``, and no other identity of its own). :func:`merge_identity_duplicates`
folds each copy into its original: the original is stamped (so both share a
``urn``), takes the properties only the copy holds — never ``gvHash``, so the
projector's next full reconcile rewrites it from history rather than trusting
it — and takes the copy's relationships, which the bootstrap's own duplicate
collapse moves (one per edge row, none between the copies, rollups never: they
are rebuilt). The copy is then deleted. A re-run finds only what is left.
``backend/scripts/merge_identity_duplicates.py`` runs it for a data source.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from backend.app.providers.falkordb_provider import _identity_mapped
from backend.app.services.versioning.bootstrap_worker import (
    _discarded_by_label,
    _dupe_delete_cypher,
    _dupe_edges_cypher,
    _dupe_repoint_cypher,
    _dupe_self_loop_cypher,
)
from backend.common.derived_artifacts import HELPER_NODE_KEYS, is_derived_label
from backend.common.providers.identity import quote_property

logger = logging.getLogger(__name__)

#: Nodes read per candidate statement (an ID band of one label), and groups merged per batch.
WINDOW = 50_000
BATCH = 500

#: What a copy never gives its original: the projector's fingerprint, and the board's helpers,
#: which count the copy's own relationships, not the original's.
_NOT_CARRIED = frozenset({"gvHash", *HELPER_NODE_KEYS})


@dataclass
class DuplicateGroup:
    """One identity held by an original and the copies a write made beside it."""
    label: str
    identity: str
    originals: List[int] = field(default_factory=list)
    copies: List[int] = field(default_factory=list)
    #: The original already carries the identity as ``urn`` (the identity stamp reached it).
    stamped: bool = False
    #: Per copy, for the report: entityId (the projector's) or None (a raw write's), its name,
    #: its relationships and its rollup cells.
    details: List[Dict[str, Any]] = field(default_factory=list)

    @property
    def reason(self) -> Optional[str]:
        """Why this group is left alone, or None to merge it."""
        if len(self.originals) != 1:
            return f"{len(self.originals)} entities hold this identity: which is the original is not clear"
        return None


def _bt(label: str) -> str:
    return "`" + str(label).replace("`", "``") + "`"


async def _labels(provider) -> List[str]:
    res = await provider._ro_query("CALL db.labels() YIELD label RETURN label", op="dupes.labels")
    return sorted(str(r[0]) for r in res.result_set or [] if r and r[0] and not is_derived_label(str(r[0])))


async def _max_id(provider) -> int:
    res = await provider._ro_query("MATCH (n) RETURN max(ID(n))", op="dupes.max_id")
    rows = res.result_set or []
    return int(rows[0][0]) if rows and rows[0] and rows[0][0] is not None else -1


async def find_identity_duplicates(provider, *, window: int = WINDOW) -> List[DuplicateGroup]:
    """Every (label, identity) held by an original and copies a write made beside it. Reads only."""
    ident = provider._identity_property()
    if not _identity_mapped(ident):
        return []
    q = quote_property(ident)
    max_id = await _max_id(provider)
    groups: Dict[tuple, DuplicateGroup] = {}
    for label in await _labels(provider):
        L = _bt(label)
        copy = (f"MATCH (d:{L}) WHERE ID(d) >= $lo AND ID(d) < $hi AND d.urn IS NOT NULL "
                f"AND d.urnSource IS NULL AND (d.{q} IS NULL OR d.{q} = d.urn) WITH d ")
        shapes = (
            # The original the identity stamp has not reached: its mapped property alone.
            (False, copy + f"MATCH (o:{L}) WHERE o.{q} = d.urn AND o.urn IS NULL "
                           "RETURN d.urn, ID(d), ID(o)"),
            # The original it has: the same urn, stamped from the mapped property.
            (True, copy + f"MATCH (o:{L} {{urn: d.urn}}) WHERE o.urnSource = $ident AND ID(o) <> ID(d) "
                          "RETURN d.urn, ID(d), ID(o)"),
        )
        for lo in range(0, max_id + 1, window):
            for stamped, cypher in shapes:
                res = await provider._ro_query(cypher, params={"lo": lo, "hi": lo + window, "ident": ident},
                                               timeout=60.0, op="dupes.find")
                for urn, did, oid in res.result_set or []:
                    g = groups.setdefault((label, str(urn)), DuplicateGroup(label, str(urn)))
                    if int(did) not in g.copies:
                        g.copies.append(int(did))
                    if int(oid) not in g.originals:
                        g.originals.append(int(oid))
                    g.stamped = g.stamped or stamped
    out = sorted(groups.values(), key=lambda g: (g.label, g.identity))
    await _describe(provider, out)
    return out


async def _describe(provider, groups: List[DuplicateGroup]) -> None:
    """Each copy's report line: what wrote it, its name, its relationships and rollup cells."""
    by_label: Dict[str, List[dict]] = {}
    for g in groups:
        for did in g.copies:
            by_label.setdefault(g.label, []).append({"urn": g.identity, "lid": did})
    found: Dict[int, Dict[str, Any]] = {}
    for label, rows in by_label.items():
        for i in range(0, len(rows), BATCH):
            res = await provider._ro_query(
                f"UNWIND $rows AS row MATCH (d:{_bt(label)} {{urn: row.urn}}) WHERE ID(d) = row.lid "
                "RETURN ID(d), d.entityId, coalesce(d.displayName, d.name), "
                "size([(d)-[r]-() WHERE type(r) <> 'AGGREGATED' | 1]), size([(d)-[:AGGREGATED]-() | 1])",
                params={"rows": rows[i:i + BATCH]}, timeout=60.0, op="dupes.describe")
            for did, eid, name, edges, rollups in res.result_set or []:
                found[int(did)] = {"id": int(did), "entityId": eid, "name": name,
                                   "edges": int(edges or 0), "rollups": int(rollups or 0)}
    for g in groups:
        g.details = [found.get(did, {"id": did}) for did in g.copies]


async def merge_identity_duplicates(provider, groups: List[DuplicateGroup]) -> Dict[str, int]:
    """Fold each mergeable group's copies into its original; see the module's docstring."""
    summary = {"groups": 0, "skipped": 0, "stamped": 0, "properties": 0, "moved": 0, "deleted": 0}
    if not _identity_mapped(provider._identity_property()):
        return summary
    todo = [g for g in groups if g.reason is None]
    summary["skipped"] = len(groups) - len(todo)
    for i in range(0, len(todo), BATCH):
        batch = todo[i:i + BATCH]
        unstamped = [g.identity for g in batch if not g.stamped]
        if unstamped:
            summary["stamped"] += await provider.stamp_identity_for(unstamped, source_writable=True)
        ready = await _stamped_originals(provider, batch, summary)
        if not ready:
            continue
        summary["properties"] += await _carry_properties(provider, ready)
        summary["moved"] += await _move_relationships(provider, ready)
        for label, rows in _discarded_by_label(ready).items():
            res = await provider._query(_dupe_delete_cypher(label), params={"rows": rows},
                                        op="dupes.delete")
            summary["deleted"] += _count(res)
        summary["groups"] += len(ready)
    if summary["groups"]:
        await provider.clear_content_caches()
        logger.info("identity duplicates on %s: %s", getattr(provider, "_graph_name", "?"), summary)
    return summary


def _count(res) -> int:
    rows = getattr(res, "result_set", None) or []
    return int(rows[0][0]) if rows and rows[0] and rows[0][0] is not None else 0


async def _stamped_originals(provider, batch: List[DuplicateGroup], summary: Dict[str, int]) -> List[dict]:
    """The batch as the bootstrap collapse's groups — but only those whose original now carries
    the identity as ``urn``: the collapse finds both copies by it, and a copy whose original it
    could not find would be deleted with its relationships still on it."""
    rows_by_label: Dict[str, List[dict]] = {}
    for g in batch:
        rows_by_label.setdefault(g.label, []).append({"urn": g.identity, "wid": g.originals[0]})
    found = set()
    for label, rows in rows_by_label.items():
        res = await provider._ro_query(
            f"UNWIND $rows AS row MATCH (o:{_bt(label)} {{urn: row.urn}}) WHERE ID(o) = row.wid "
            "RETURN ID(o)", params={"rows": rows}, timeout=60.0, op="dupes.originals")
        found.update(int(r[0]) for r in res.result_set or [] if r)
    ready = []
    for g in batch:
        if g.originals[0] not in found:
            summary["skipped"] += 1
            logger.warning("identity duplicates: the original of %s:%s could not be stamped — left alone",
                           g.label, g.identity)
            continue
        ready.append({"urn": g.identity, "kept": (g.originals[0], g.label),
                      "discarded": [(did, g.label) for did in g.copies],
                      "skip": {g.originals[0], *g.copies}})
    return ready


async def _carry_properties(provider, ready: List[dict]) -> int:
    """Onto each original, the properties only its copies hold — never ``gvHash``: an original
    without the projector's fingerprint is rewritten from history by its next full reconcile; nor
    the board's helpers (:data:`_NOT_CARRIED`)."""
    carried = 0
    for label, rows in _discarded_by_label(ready).items():
        kept = {g["urn"]: g["kept"][0] for g in ready}
        rows = [{**row, "wid": kept[row["urn"]]} for row in rows]
        res = await provider._ro_query(
            f"UNWIND $rows AS row MATCH (d:{_bt(label)} {{urn: row.urn}}) WHERE ID(d) = row.lid "
            f"MATCH (o:{_bt(label)} {{urn: row.urn}}) WHERE ID(o) = row.wid "
            "RETURN row.wid, properties(d), keys(o)",
            params={"rows": rows}, timeout=60.0, op="dupes.properties")
        props: Dict[int, Dict[str, Any]] = {}
        held: Dict[int, set] = {}
        for wid, dprops, okeys in res.result_set or []:
            held.setdefault(int(wid), set(okeys or ()))
            mine = props.setdefault(int(wid), {})
            for k, v in (dprops or {}).items():
                if k not in _NOT_CARRIED and k not in held[int(wid)] and k not in mine:
                    mine[k] = v
        writes = [{"urn": next(g["urn"] for g in ready if g["kept"][0] == wid), "wid": wid, "props": p}
                  for wid, p in props.items() if p]
        if writes:
            await provider._query(
                f"UNWIND $rows AS row MATCH (o:{_bt(label)} {{urn: row.urn}}) WHERE ID(o) = row.wid "
                "SET o += row.props", params={"rows": writes}, op="dupes.properties")
            carried += sum(len(w["props"]) for w in writes)
    return carried


async def _move_relationships(provider, ready: List[dict]) -> int:
    """Each copy's relationships onto its original, as ``_backfill_dupes`` moves them."""
    rels: Dict[int, set] = {}
    for label, rows in _discarded_by_label(ready).items():
        for direction in ("out", "in"):
            res = await provider._ro_query(_dupe_edges_cypher(label, direction), params={"rows": rows},
                                           timeout=60.0, op="dupes.edges")
            for lid, oid, rtype, unkeyed in res.result_set or []:
                rels.setdefault(int(lid), set()).add((direction, int(oid), str(rtype), not unkeyed))
    moves: Dict[tuple, Dict[int, dict]] = {}
    for g in ready:
        kept_id, kept_label = g["kept"]
        for lid, label in g["discarded"]:
            row = {"urn": g["urn"], "lid": lid, "wid": kept_id}
            for direction, oid, rtype, keyed in rels.get(lid, ()):
                if oid == lid and direction == "out":           # a genuine self-loop
                    key = (label, kept_label, rtype, "loop", True)
                elif oid in g["skip"]:
                    continue                                    # between the copies: dropped
                else:
                    key = (label, kept_label, rtype, direction, keyed)
                moves.setdefault(key, {})[lid] = row
    moved = 0
    for (label, kept_label, rtype, direction, keyed), batch in moves.items():
        cypher = (_dupe_self_loop_cypher(label, kept_label, rtype) if direction == "loop"
                  else _dupe_repoint_cypher(label, kept_label, rtype, direction, keyed))
        moved += _count(await provider._query(cypher, params={"rows": list(batch.values())},
                                              op="dupes.move"))
    return moved
