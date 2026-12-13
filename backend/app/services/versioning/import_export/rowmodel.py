"""The flat-column <-> normalized-row mapping — what makes the template generic (plan §Template).

One shared column schema across every format (xlsx/csv/tsv/ndjson/json):

    locked identity : entity_id, urn, baseVersion (=content_hash)
    node core       : entityType, displayName, qualifiedName, description, sourceSystem,
                      layerAssignment, tags
    edge core       : edgeType, sourceQualifiedName, targetQualifiedName, sourceUrn, targetUrn,
                      source_entity_id, target_entity_id, confidence
    properties      : dynamic ``prop.<name>`` columns + a ``properties_json`` overflow
    op              : ``_op`` (blank = upsert, ``delete`` = delete, ``ensure`` = create only if
                      absent: what is already there is left exactly as it is)
    informational   : parentUrn, parentName, parentType, path, pathUrns — where a node sits, as an
                      export may write it; never read

``normalize`` turns one flat file record into the pipeline's normalized row: properties are
assembled from ``prop.*`` + ``properties_json``, **empty cells are dropped** (a blank never blanks
a field — PATCH semantics), and ``tags``/``confidence`` are coerced. ``denormalize_node`` /
``denormalize_edge`` do the reverse for export, spilling nested/complex property values into
``properties_json`` (mirroring the projector's native-vs-``propertiesRaw`` split so round-trips are
lossless). In TEXT formats a flat-list ``prop.*`` value is written by ``cell_text`` as JSON and read
back by ``parse_list_cells``.

A view package's format-2 line (``stream.native_pages``) carries the stored payload whole as an
object, which ``normalize(..., native=True)`` reads into the same normalized row.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from backend.common.ancestry_columns import ANCESTRY_COLUMNS
from backend.common.property_patch import PROP_DELETE

_NODE_CORE = (
    "urn", "entityType", "displayName", "qualifiedName",
    "description", "sourceSystem", "layerAssignment",
)
#: Where a node sits, as an export writes it (``common.ancestry_columns``): informational, so
#: ``normalize`` reads none of them. Not a field of the node and never a property, whatever the
#: cell holds: the graph's own containment edges say where a node sits.
INFORMATIONAL_COLUMNS = ANCESTRY_COLUMNS
_EDGE_CORE = (
    "edgeType", "sourceQualifiedName", "targetQualifiedName",
    # Endpoint URNs: entity ids are minted per graph, so an edge exported from one environment
    # finds its endpoints in another by URN (the same data source onboarded twice shares them).
    "sourceUrn", "targetUrn",
    "source_entity_id", "target_entity_id",
)

_PROP_PREFIX = "prop."


def _blank(v: Any) -> bool:
    return v is None or (isinstance(v, str) and v.strip() == "")


def _clean(v: Any) -> Any:
    return v.strip() if isinstance(v, str) else v


def _is_scalar_or_flat_list(v: Any) -> bool:
    """A value that maps to a ``prop.<name>`` column (vs the ``properties_json`` overflow)."""
    if v is None or isinstance(v, (str, int, float, bool)):
        return True
    if isinstance(v, list):
        return all(x is None or isinstance(x, (str, int, float, bool)) for x in v)
    return False


# Sentinel that flows to the update patch and tells it to REMOVE the property — the one internal
# removal form every write path shares (backend.common.property_patch). An EMPTY cell still means
# "leave unchanged" (PATCH); deletion is always explicit — a ``\N`` token in a prop.<name> cell, or
# a ``null`` value in properties_json.
_DELETE_TOKENS = {"\\n", "\\N", "\\NULL"}

#: How many of a row's ``priorVersions`` an import reads: more than an export writes (its imports'
#: and its view's packages', 20 each), so a damaged or oversized list costs no more than that.
PRIORS_READ = 50


def _assemble_properties(raw: Dict[str, Any]) -> Dict[str, Any]:
    props: Dict[str, Any] = {}
    for key, val in raw.items():
        if not key.startswith(_PROP_PREFIX):
            continue
        name = key[len(_PROP_PREFIX):]
        if isinstance(val, str) and val.strip() in _DELETE_TOKENS:
            props[name] = PROP_DELETE                 # explicit "delete this property"
        elif not _blank(val):
            props[name] = _clean(val)
    overflow = raw.get("properties_json")
    if not _blank(overflow):
        parsed = json.loads(overflow) if isinstance(overflow, str) else overflow
        if isinstance(parsed, dict):
            for k, v in parsed.items():
                props[k] = PROP_DELETE if v is None else v   # null in properties_json = delete
    return props


def normalize(raw: Dict[str, Any], kind: str, *, native: bool = False) -> Dict[str, Any]:
    """Flat file record -> normalized row (``kind`` is 'node' or 'edge'). ``native``: the record
    comes from a view package, whose lines may be format 2 (an object ``payload``) — only there:
    in a plain NDJSON import a ``payload`` key is the user's own column, not a format."""
    out: Dict[str, Any] = {"kind": kind}
    # ``_op`` accepts only blank/'upsert', 'delete' or 'ensure'. An unexpected value almost always means the
    # user's columns are shifted (e.g. a property value that fell into the _op slot) — flag it as
    # invalid rather than silently swallowing it as an upsert (which would drop their edit).
    _op = str(raw.get("_op") or "").strip().lower()
    if _op in ("", "upsert"):
        out["op"] = "upsert"
    elif _op == "delete":
        out["op"] = "delete"
    elif _op == "ensure":
        out["op"] = "ensure"
    else:
        out["op"] = "invalid"
        out["op_error"] = (
            f"unexpected _op value {str(raw.get('_op')).strip()!r} — the _op column only accepts "
            "blank, 'delete' or 'ensure'; a property value here usually means your columns are shifted")
    # Identity is always carried (empty string for a brand-new row) so the resolver can tell
    # "no id supplied → create" from "id supplied → match".
    out["entity_id"] = str(raw.get("entity_id") or "").strip()
    if not _blank(raw.get("baseVersion")):
        out["baseVersion"] = _clean(raw["baseVersion"])
    priors = raw.get("priorVersions")
    if isinstance(priors, str):                         # a spreadsheet's cell: the list as JSON
        priors = _list_in(priors)
    if isinstance(priors, list):
        priors = [str(h).strip() for h in priors[:PRIORS_READ] if isinstance(h, str) and h.strip()]
        if priors:
            out["priorVersions"] = priors
    if native and isinstance(raw.get("payload"), dict):
        _expand_payload(out, raw, kind)
        return out

    core = _NODE_CORE + ("tags",) if kind == "node" else _EDGE_CORE
    # A removal token removes a property (a prop.<name> cell). A node's or an edge's own field
    # can only be replaced, so a token there would be stored as the text itself: the row is
    # refused, saying what to do, instead.
    cleared = [f for f in core if isinstance(raw.get(f), str) and raw[f].strip() in _DELETE_TOKENS]
    if cleared and out["op"] == "upsert":
        out["op"] = "invalid"
        out["op_error"] = (
            f"{', '.join(cleared)}: \\N removes a property (a prop.<name> cell); a {kind}'s own "
            "field can't be removed by an import. Leave the cell blank to keep its value, or give "
            "the new one")
    for field in (_NODE_CORE if kind == "node" else _EDGE_CORE):
        if not _blank(raw.get(field)) and field not in cleared:
            out[field] = _clean(raw[field])

    if kind == "node" and not _blank(raw.get("tags")) and "tags" not in cleared:
        tags = raw["tags"]
        out["tags"] = tags if isinstance(tags, list) else [
            s.strip() for s in str(tags).split(",") if s.strip()
        ]
    if kind == "edge" and not _blank(raw.get("confidence")):
        out["confidence"] = float(raw["confidence"])
    if kind == "edge":
        # An end named by a property of its node: the data source's identifier property or a
        # field its type matches imports by (``source.sap_id``, ``target.sap_id``).
        for end in ("source", "target"):
            keys = {k[len(end) + 1:]: _clean(v) for k, v in raw.items()
                    if k.startswith(f"{end}.") and len(k) > len(end) + 1 and not _blank(v)}
            if keys:
                out[f"{end}Keys"] = keys

    out["properties"] = _assemble_properties(raw)
    return out


#: The portable names of an edge's ends, which a format-2 package line carries beside its payload
#: (an edge's payload holds only its endpoints' entity ids, minted per graph).
_EDGE_ENDS = ("sourceQualifiedName", "targetQualifiedName", "sourceUrn", "targetUrn")


def _expand_payload(out: Dict[str, Any], raw: Dict[str, Any], kind: str) -> None:
    """A format-2 package line — ``{kind, entity_id, baseVersion, payload}``, the stored payload
    whole — as the normalized row its format-1 (flat) record gives: the same fields, read from the
    payload rather than from columns. No ``prop.*`` spill, ``properties_json`` or comma-joined tags
    to undo, so the properties arrive exactly as they were stored. The payload's other top-level
    keys (a node's ``lastSyncedAt``, an edge's ``discriminator``) are not read: a format-1 record
    has no column for them, and the import writes only these fields (``resolve``)."""
    payload = raw["payload"]
    if kind == "node":
        for field in _NODE_CORE:
            if not _blank(payload.get(field)):
                out[field] = _clean(payload[field])
        tags = payload.get("tags")
        if tags:
            out["tags"] = tags if isinstance(tags, list) else [
                s.strip() for s in str(tags).split(",") if s.strip()
            ]
    else:
        for field, key in (("edgeType", "edgeType"), ("source_entity_id", "sourceEntityId"),
                           ("target_entity_id", "targetEntityId")):
            if not _blank(payload.get(key)):
                out[field] = _clean(payload[key])
        for field in _EDGE_ENDS:
            if not _blank(raw.get(field)):
                out[field] = _clean(raw[field])
        if payload.get("confidence") is not None:
            out["confidence"] = float(payload["confidence"])
    out["properties"] = dict(payload.get("properties") or {})


#: Characters a flat cell doesn't give back: an Excel cell drops the ones XML can't hold, and a CSV
#: line's CR is read as its end. A tab and a newline survive every format.
_CONTROL = frozenset(chr(c) for c in (*range(0x00, 0x09), *range(0x0b, 0x20), 0x7f, 0xfffe, 0xffff))


def _cell_gives_back(v: Any) -> bool:
    """Whether a flat cell holding ``v`` is read back as ``v``. A string isn't when it is blank (a
    blank cell means "leave unchanged"), padded (cells are trimmed), a removal token, text a TEXT
    format reads back as a list (:func:`parse_list_cells`), or holds a control character."""
    if not isinstance(v, str):
        return True
    return (v.strip() != "" and v == v.strip() and v not in _DELETE_TOKENS
            and _list_in(v) is None and not any(ch in _CONTROL for ch in v))


def _spill_properties(rec: Dict[str, Any], properties: Optional[Dict[str, Any]]) -> None:
    """Each property in its own ``prop.<name>`` column when a flat cell gives it back exactly — its
    value and its name — else in ``properties_json``, which an import reads as it was written
    (``_assemble_properties``): so every property comes back, whatever it holds."""
    overflow: Dict[str, Any] = {}
    for key, val in (properties or {}).items():
        if _is_scalar_or_flat_list(val) and _cell_gives_back(val) and _cell_gives_back(key):
            rec[f"{_PROP_PREFIX}{key}"] = val
        else:
            overflow[key] = val
    if overflow:
        rec["properties_json"] = json.dumps(overflow)


def denormalize_node(entity_id: str, base_version: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """Node version payload -> flat export record (scalars -> prop.*, nested -> properties_json)."""
    rec: Dict[str, Any] = {"entity_id": entity_id or "", "baseVersion": base_version or "", "_op": ""}
    for field in _NODE_CORE:
        if payload.get(field) is not None:
            rec[field] = payload[field]
    tags = payload.get("tags")
    if tags:
        rec["tags"] = ", ".join(tags) if isinstance(tags, list) else str(tags)
    _spill_properties(rec, payload.get("properties"))
    return rec


def denormalize_edge(
    entity_id: str,
    base_version: str,
    payload: Dict[str, Any],
    *,
    source_qname: Optional[str] = None,
    target_qname: Optional[str] = None,
    source_urn: Optional[str] = None,
    target_urn: Optional[str] = None,
) -> Dict[str, Any]:
    """Edge version payload -> flat export record (endpoint ids, human qualified names and URNs)."""
    rec: Dict[str, Any] = {"entity_id": entity_id or "", "baseVersion": base_version or "", "_op": ""}
    if payload.get("edgeType") is not None:
        rec["edgeType"] = payload["edgeType"]
    if payload.get("sourceEntityId"):
        rec["source_entity_id"] = payload["sourceEntityId"]
    if payload.get("targetEntityId"):
        rec["target_entity_id"] = payload["targetEntityId"]
    if source_qname is not None:
        rec["sourceQualifiedName"] = source_qname
    if target_qname is not None:
        rec["targetQualifiedName"] = target_qname
    if source_urn:
        rec["sourceUrn"] = source_urn
    if target_urn:
        rec["targetUrn"] = target_urn
    if payload.get("confidence") is not None:
        rec["confidence"] = payload["confidence"]
    _spill_properties(rec, payload.get("properties"))
    return rec


def cell_text(value: Any) -> str:
    """A flat-record value as a TEXT cell (csv/tsv, xlsx string cells). A flat list is written as
    JSON so :func:`parse_list_cells` reads it back as the same list — ``str`` would give Python's
    ``"['a', 'b']"``, which re-imports as a string. Scalars stay ``str`` (``5`` vs ``"5"`` already
    compare equal on re-import)."""
    if value is None:
        return ""
    if isinstance(value, list):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def parse_list_cells(rec: Dict[str, Any]) -> Dict[str, Any]:
    """The TEXT-format inverse of :func:`cell_text` (csv/tsv/xlsx parsers only): a ``prop.*`` cell
    holding a JSON list of scalars becomes that list again; anything else (``"[draft]"``) stays the
    string. ndjson/json values are already typed, so a ``"[1,2]"`` string there stays a string."""
    for key, val in rec.items():
        if not key.startswith(_PROP_PREFIX) or not isinstance(val, str):
            continue
        parsed = _list_in(val)
        if parsed is not None:
            rec[key] = parsed
    return rec


def _list_in(text: str) -> Optional[list]:
    """The flat list of scalars ``text`` is the JSON of, as :func:`parse_list_cells` reads a cell;
    None when it is anything else."""
    text = text.strip()
    if not (text.startswith("[") and text.endswith("]")):
        return None
    try:
        parsed = json.loads(text)
    except ValueError:
        return None
    return parsed if isinstance(parsed, list) and _is_scalar_or_flat_list(parsed) else None


_NODE_COL_ORDER = ["entity_id", "urn", "entityType", "displayName", "qualifiedName",
                   "description", "sourceSystem", "layerAssignment", "tags", "baseVersion"]
_EDGE_COL_ORDER = ["entity_id", "edgeType", "sourceQualifiedName", "targetQualifiedName",
                   "sourceUrn", "targetUrn",
                   "source_entity_id", "target_entity_id", "confidence", "baseVersion"]


def column_order(records: List[Dict[str, Any]], schema_props: Optional[Dict[str, List[str]]] = None) -> List[str]:
    """Deterministic, EDIT-READY column order (csv/tsv/xlsx; ndjson ignores).

    Property management is TABULAR — **every property is its own ``prop.<name>`` column**, like a
    spreadsheet/Airtable grid, so 10–50 properties are 10–50 columns you edit in place (never a
    bulky JSON blob). The property columns are the union of: what entities actually have + what the
    ontology defines for the types present (``schema_props`` = ``{"node": [...], "edge": [...]}``),
    so a defined-but-empty property is still a column to fill. ``properties_json`` is demoted to a
    pure OVERFLOW column for genuinely nested/complex values — emitted only when a record needs it.
    The full editable node core (description/tags/layer/…) is always present; edge columns only when
    the export has edges; where a node sits (:data:`INFORMATIONAL_COLUMNS`) after its core, only
    when the records carry it, so a template never has it."""
    has_edge = any(r.get("kind") == "edge" for r in records)
    schema_props = schema_props or {}
    cols: List[str] = ["kind"] + list(_NODE_COL_ORDER)
    if any("priorVersions" in r for r in records):      # after baseVersion: hidden in a workbook
        cols.append("priorVersions")
    cols += [c for c in INFORMATIONAL_COLUMNS if any(c in r for r in records)]
    if has_edge:
        cols += [c for c in _EDGE_COL_ORDER if c not in cols]
    prop_cols = {k for r in records for k in r if k.startswith("prop.")}
    prop_cols |= {f"prop.{n}" for n in (schema_props.get("node") or [])}
    if has_edge:
        prop_cols |= {f"prop.{n}" for n in (schema_props.get("edge") or [])}
    cols += sorted(prop_cols)
    if any("properties_json" in r for r in records):    # overflow only — nested values, when present
        cols.append("properties_json")
    cols.append("_op")
    seen, out = set(), []                                # dedup, preserve order
    for c in cols:
        if c not in seen:
            seen.add(c)
            out.append(c)
    return out
