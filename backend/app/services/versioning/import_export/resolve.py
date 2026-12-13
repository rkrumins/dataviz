"""resolve_rows — match normalized import rows to entities and build versioned ops (plan Phase 3).

Pure and deterministic (``mint_id`` injected). Two passes so an edge can reference a node created
earlier in the same import:

* **nodes** match an existing entity by ``entity_id`` -> their pointers (``urn``, the identifier
  value; not stored) -> ``qualifiedName`` (else a new node — its id derived from its first pointer,
  or minted — registered in the local indexes for later edges);
* **edges** resolve endpoints the same way and key by the ``(src_eid, tgt_eid, EDGE_TYPE)`` triple
  (the type upper-cased, as the edge-integrity gate compares it), keeping the stored spelling.

``qualifiedName`` identifies only a row (or an edge end) that has no urn: it is not unique, so a row
with a urn that matches nothing is a NEW entity, never folded into another urn's entity that
happens to share its qualifiedName; and a qualifiedName that several entities carry (``None`` in
``qname_to_eid``) names none of them — the row is quarantined rather than written to a guess. That
holds inside one file too: a node this batch created answers to the file ``entity_id`` it was
created from, and a later urn-less row carrying its qualifiedName under ANOTHER file entity_id is a
second item, not an update of the first — it is quarantined, and the qualifiedName names neither.

Emits ``{op, entity_kind, entity_id, payload}`` ops (nodes before edges) for
:meth:`GraphVersioningService.apply_ops`, plus a per-row resolution record
(``create|update|delete|invalid`` + status + reasons) for the preview/summary. A partial-acceptance
model: an unresolvable row is quarantined (``invalid`` with a reason), never fatal.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from backend.common.property_patch import apply_patch
from backend.common.moments import as_like, locale_readings, parse as parse_moment, same_moment

from backend.app.services.view_placement import containment_directions

from ..ids import derived_entity_id, uuid_urn
from .identifier import falls_back, property_of
from .rowmodel import PROP_DELETE

_NODE_FIELDS = (
    "urn", "entityType", "displayName", "qualifiedName",
    "description", "sourceSystem", "layerAssignment",
)

# A move (a containment row placing its child where it isn't) is an update of where the child is.
_STATUS = {"create": "new", "update": "updated", "unchanged": "unchanged",
           "delete": "deleted", "invalid": "invalid", "move": "updated"}


def _scalar_eq(a: Any, b: Any) -> bool:
    """Type-tolerant equality so a CSV round-trip (which stringifies everything) is a no-op:
    ``5 == "5"``, ``True == "True"``, and a date or moment written another way
    (``…T05:42:00Z`` and ``… 05:42:00+00:00``) is the same one. Nested values (dict/list) compare
    exactly."""
    if a is None or b is None:
        return a == b
    if isinstance(a, (dict, list)) or isinstance(b, (dict, list)):
        return a == b
    return str(a).strip() == str(b).strip() or same_moment(a, b)


def _settle_dates(payload: Dict[str, Any], cur: Mapping[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
    """The row's properties with each date or moment that a stored one stands against read as one:
    ISO in another form, or a spreadsheet's own writing (``18/11/2026``) — the stored value when it
    is the same, else the new one in the stored form and kind. Returns the properties whose
    spreadsheet date reads two ways, neither the stored one: those can't be taken."""
    props = payload.get("properties")
    stored = (cur or {}).get("properties") or {}
    if not props or not stored:
        return payload, []
    out: Dict[str, Any] = {}
    unclear: List[str] = []
    for k, v in props.items():
        was = stored.get(k)
        if isinstance(v, str) and parse_moment(was) is not None and v != PROP_DELETE:
            readings = locale_readings(v) or ([v] if parse_moment(v) is not None else [])
            if any(same_moment(r, was) for r in readings):
                v = was                                   # the same date: nothing changed
            elif len(readings) == 1:
                v = as_like(readings[0], was)
            elif readings:
                unclear.append(k)
        out[k] = v
    return {**payload, "properties": out}, unclear


def _unclear_dates(keys: List[str], props: Mapping[str, Any]) -> str:
    shown = ", ".join(f"{k} '{props.get(k)}'" for k in keys[:3]) + (" …" if len(keys) > 3 else "")
    return (f"{shown} could be read day-first or month-first — write dates as YYYY-MM-DD "
            "(and times as YYYY-MM-DDTHH:MM:SSZ)")


def _changed_props(new_props: Mapping[str, Any], cur_props: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    """Only the properties whose value actually changed (or are new), type-tolerant. A ``PROP_DELETE``
    sentinel is a removal — kept only when the property currently exists (else it's a no-op)."""
    cur = cur_props or {}
    out: Dict[str, Any] = {}
    for k, v in (new_props or {}).items():
        if v == PROP_DELETE:
            if k in cur:
                out[k] = v
        elif not _scalar_eq(v, cur.get(k)):
            out[k] = v
    return out


def _no_deletes(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Strip PROP_DELETE sentinels from a CREATE payload — you can't delete a property on a brand-new
    entity (the sentinel only means something against an existing entity's properties)."""
    props = payload.get("properties")
    if props:
        cleaned = {k: v for k, v in props.items() if v != PROP_DELETE}
        if cleaned:
            payload["properties"] = cleaned
        else:
            payload.pop("properties", None)
    return payload


def _changed_fields(new_payload: Mapping[str, Any], cur: Mapping[str, Any]) -> Dict[str, Any]:
    """Field-level diff of a provided payload vs the current stored payload. Returns only the
    fields that genuinely changed (empty => unchanged). ``properties`` is diffed per-key so an
    update patches just the changed/added properties; ``tags`` compares as an unordered set."""
    cur = cur or {}
    changed: Dict[str, Any] = {}
    for field, value in new_payload.items():
        if field == "properties":
            pc = _changed_props(value, cur.get("properties"))
            if pc:
                changed["properties"] = pc
        elif field == "tags":
            if set(value or []) != set(cur.get("tags") or []):
                changed["tags"] = value
        elif not _scalar_eq(value, cur.get(field)):
            changed[field] = value
    return changed


_ABSENT = object()


def _same(a: Any, b: Any) -> bool:
    if a is _ABSENT or b is _ABSENT:
        return a is b
    return _scalar_eq(a, b)


def _stale(row: Mapping[str, Any], eid: str, hash_of: Mapping[str, str],
           bases: Mapping[tuple, dict]) -> Optional[dict]:
    """The version a row was exported at (its baseVersion) when the entity has changed since
    and this graph holds that version; else None — the row is current, carries no
    baseVersion, or names a version from elsewhere (another graph's export) — and it applies as
    it stands."""
    at = row.get("baseVersion")
    if not at or eid not in hash_of or hash_of[eid] == at:
        return None
    return bases.get((eid, at))


def _arrived(row: Mapping[str, Any], eid: str, hash_of: Mapping[str, str],
             bases: Mapping[tuple, dict]) -> Optional[dict]:
    """A row from another environment whose ``baseVersion`` this graph doesn't hold (its source
    changed the entity since the two last shared a version): that version — the newest of its
    ``priorVersions`` this graph holds — when the entity has changed here since, to merge from, so
    the changes made here are kept. None when it hasn't changed here since (the row applies as it
    stands), or the two share no version (:func:`_unshared`)."""
    head = hash_of.get(eid)
    if head is None:
        return None
    for prior in row.get("priorVersions") or ():
        if prior == head:
            return None
        base = bases.get((eid, prior))
        if base is not None:
            return base
    return None


def _unshared(row: Mapping[str, Any], eid: str, hash_of: Mapping[str, str],
              bases: Mapping[tuple, dict]) -> bool:
    """A row exported in another environment that shares no version of its entity with this graph:
    neither its ``baseVersion`` nor any of its ``priorVersions`` is held here, nor is the version
    the entity has here now among them. Nothing to merge from, so it applies as it stands, its
    values replacing what's here; the preview counts such rows (``unshared``)."""
    at, head = row.get("baseVersion"), hash_of.get(eid)
    if not at or head is None or head == at or (eid, at) in bases:
        return False
    return not any(p == head or (eid, p) in bases for p in row.get("priorVersions") or ())


_BLANK = (None, "", [], {})


def _moved_on(row: Mapping[str, Any], eid: str, hash_of: Mapping[str, str],
              bases: Mapping[tuple, dict], said: Mapping[str, Any], cur: Mapping[str, Any],
              fields: Sequence[str]) -> bool:
    """A delete row exported from another graph — its baseVersion a version this graph doesn't
    hold, as a promotion's removals carry — whose entity here no longer reads as the row says it
    did (``said``, its payload; ``fields``, what one carries): changed here since it arrived, so
    the removal isn't the row's to make. Compared both ways (a property added here counts), blank
    as absent; the urn is its identity, not its content."""
    at = row.get("baseVersion")
    if not at or not cur or eid not in hash_of or hash_of[eid] == at or (eid, at) in bases:
        return False
    for field in [f for f in fields if f != "urn"] + ["tags", "properties"]:
        a, b = said.get(field), cur.get(field)
        if field == "properties":
            a = {k: v for k, v in (a or {}).items() if v not in _BLANK}
            b = {k: v for k, v in (b or {}).items() if v not in _BLANK}
            if a.keys() != b.keys() or not all(_scalar_eq(v, b[k]) for k, v in a.items()):
                return True
        elif field == "tags":
            if set(a or []) != set(b or []):
                return True
        elif (a in _BLANK) != (b in _BLANK) or (a not in _BLANK and not _scalar_eq(a, b)):
            return True
    return False


def _rebase(patch: Mapping[str, Any], base: Mapping[str, Any],
            cur: Mapping[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
    """patch cut to its user's own edits since base, the version its row was exported at,
    and the fields both sides changed differently. A cell still at its base value isn't an edit,
    so cur's value stands; one only the row changed applies; one both changed alike is a no-op;
    one both changed differently clashes. Tags merge as a set, keeping both sides' changes."""
    out: Dict[str, Any] = {}
    clashes: List[str] = []
    for field, value in patch.items():
        if field == "properties":
            was_props, now_props, props = base.get("properties") or {}, cur.get("properties") or {}, {}
            for k, v in value.items():
                mine = _ABSENT if v == PROP_DELETE else v
                was, now = was_props.get(k, _ABSENT), now_props.get(k, _ABSENT)
                if _same(mine, was):
                    continue
                if _same(now, was) or _same(mine, now):
                    props[k] = v
                else:
                    clashes.append(k)
            if props:
                out["properties"] = props
        elif field == "tags":
            mine, was = set(value or []), set(base.get("tags") or [])
            if mine != was:
                now = list(cur.get("tags") or [])
                out["tags"] = [t for t in now if t not in was - mine] + sorted(mine - was - set(now))
        elif not _scalar_eq(value, base.get(field)):
            if _scalar_eq(cur.get(field), base.get(field)) or _scalar_eq(value, cur.get(field)):
                out[field] = value
            else:
                clashes.append(field)
    return out, clashes


def _changed_since(fields: List[str]) -> str:
    return (f"changed since you exported it: {', '.join(fields)} — export again, or clear "
            "baseVersion to overwrite")


def _changed_both(fields: List[str]) -> str:
    """A row from another environment merged from the last version both shared (:func:`_arrived`),
    clashing."""
    return (f"changed both here and where this file was made, since the last version they shared: "
            f"{', '.join(fields)} — change it here, or there and export again")


_STALE_DELETE = ("changed since you exported it — export again, or clear baseVersion to delete it "
                 "anyway")
#: A removal from another environment (a promotion's) whose entity changed here since it arrived.
_MOVED_ON_DELETE = ("changed here since it arrived from where this file was made, so it's kept — "
                    "delete it here if it should go")


#: A delete of what the graph doesn't hold — deleted already (a delta sent again), or never there:
#: there is nothing to do, so nothing to refuse, and the row says so (a mistyped name isn't silent).
_ALREADY_GONE = "nothing to delete: it isn't in the graph (deleted already, or never there)"


def _named_already(first: int, noun: str) -> str:
    return f"row {first + 1} of this file already names this {noun} — give each {noun} one row"


def _placed_already(first: int, child: str, parent: str, etype: str) -> str:
    return (f"row {first + 1} of this file already places {child}, in {parent} by {etype} — a node "
            "sits in one place: give it one containment row")


def _identity_edit(given: Optional[str], eid: str, cur: Mapping[str, Any],
                   urn_to_eid: Mapping[str, str]) -> Optional[str]:
    """What a matched row's pointer given says of its node eid: None when it names it
    (as its urn, or by a name this import knows it by), "other" when it names another entity,
    "new" when it names nothing — a rename an import doesn't make: a node's urn is its
    identity."""
    if not given:
        return None
    hits = {urn_to_eid[n] for n in pointers(given) if n in urn_to_eid}
    own = cur.get("urn")
    if eid in hits or (own and (uuid_urn(own) or own) == (uuid_urn(given) or given)):
        return None
    return "other" if hits else "new"


_BY = {"entity_id": "its entity_id", "key": "the field it matches by"}


def _node_payload(row: Mapping[str, Any]) -> Dict[str, Any]:
    p: Dict[str, Any] = {}
    for field in _NODE_FIELDS:
        if row.get(field) not in (None, ""):
            p[field] = row[field]
    if row.get("tags"):
        p["tags"] = row["tags"]
    if row.get("properties"):
        p["properties"] = row["properties"]
    return p


def _edge_payload(row: Mapping[str, Any], seid: str, teid: str) -> Dict[str, Any]:
    p: Dict[str, Any] = {"edgeType": row["edgeType"], "sourceEntityId": seid, "targetEntityId": teid}
    if row.get("confidence") is not None:
        p["confidence"] = row["confidence"]
    if row.get("properties"):
        p["properties"] = row["properties"]
    return p


def _end_named(row: Mapping[str, Any], end: str) -> str:
    """How an edge row names one of its ends: the key it gives, as given."""
    for field, label in ((f"{end}_entity_id", "entity_id"), (f"{end}Urn", None),
                         (f"{end}QualifiedName", "qualifiedName")):
        if row.get(field):
            return f"{label} {row[field]}" if label else str(row[field])
    keys = row.get(f"{end}Keys") or {}
    if keys:
        name, value = next(iter(keys.items()))
        return f"{name} {value}"
    return ""


def where_in_file(at: Optional[Mapping[str, Any]]) -> Optional[str]:
    """Where a record is in its file, as the file shows it (``formats.AT``): ``line 12``,
    ``Edges row 7``, ``item 3``; None when its reader didn't say."""
    at = at or {}
    if at.get("sheet") and at.get("row"):
        return f"{at['sheet']} row {at['row']}"
    if at.get("line"):
        return f"line {at['line']}"
    if at.get("item") is not None:
        return f"item {at['item']}"
    return None


def refused_place(row: Mapping[str, Any], index: int) -> str:
    """Where a refused node row is, for the edges that name it (``end_refused``): as its file shows
    it (:func:`where_in_file`), else ``row <n>``, counted from 1."""
    return where_in_file(row.get("_at")) or f"row {index + 1}"


def _end_refused(row: Mapping[str, Any], seid: Optional[str], teid: Optional[str],
                 refused: Mapping[str, Tuple[str, str]], prop: Optional[str]) -> Optional[str]:
    """Why an edge's end names no node when the file's own row for that node was refused: which end,
    by what key, and where that row is in the file and why it was refused — so fixing that one row
    fixes the edge too. None when no refused row is the end."""
    for end, eid in (("source", seid), ("target", teid)):
        if eid:
            continue
        for key in (row.get(f"{end}_entity_id"), row.get(f"{end}Urn"),
                    (row.get(f"{end}Keys") or {}).get(prop) if prop else None):
            hit = refused.get(key_value(key)) if key_value(key) else None
            if hit:
                place, code = hit
                return (f"its {end} {_end_named(row, end)} is the node of the file's {place}, "
                        f"which was refused ({code}): fix that row, and this edge finds it")
    return None


def _ends_not_found(row: Mapping[str, Any], seid: Optional[str], teid: Optional[str],
                    prop: Optional[str] = None, fallback: bool = False) -> str:
    """Why an edge has no end to stand on: which end, by what key, names no node — the graph holds
    none, and the file makes none (a row of it for that node may have been refused). By a property
    alone, an end that gives only its urn says the identifier doesn't read it, and how it would."""
    none, unread = [], []
    for end, eid in (("source", seid), ("target", teid)):
        if eid:
            continue
        given = (row.get(f"{end}Keys") or {}).get(prop) if prop else None
        if prop and not fallback and not given and not row.get(f"{end}_entity_id") and row.get(f"{end}Urn"):
            unread.append(end)
        else:
            none.append(f"its {end} {_end_named(row, end) if not given else f'{prop} {given}'}".rstrip())
    said = []
    if none:
        said.append(f"{' and '.join(none)} {'names' if len(none) == 1 else 'name'} no node the graph "
                    "holds or the file makes")
    if unread:
        said.append(f"its {' and '.join(unread)} {'gives' if len(unread) == 1 else 'give'} no "
                    f"{'/'.join(f'{e}.{prop}' for e in unread)}, and identifier=prop.{prop} doesn't "
                    f"read {' or '.join(f'{e}Urn' for e in unread)}: "
                    f"send identifier=prop.{prop},urn to find an end by its urn")
    return "; ".join(said)


def _resolution(row: Mapping[str, Any], resolved_op: str, eid: str | None, *, reasons=None,
                code: Optional[str] = None, mentions=(), **counts: int) -> Dict[str, Any]:
    """A row's resolution. ``code`` (:data:`CODES`) is a refused row's reason, for a client to act
    on; ``reasons`` say it, and anything else of note, in words. ``mentions``: the live entities the
    row names besides ``eid`` — by any key it carries, or as an edge's ends — which a replace keeps
    whatever became of the row. ``counts``, kept when not 0, are what the job's summary counts of
    it (``import_worker.tally_structure``): ``unlinked``, the other links its move removes, and
    ``copies``, the parallel copies of the edge it matched that it leaves to the reconcile."""
    out = {
        "_row_index": row.get("_row_index"),
        "kind": row.get("kind"),
        "resolved_op": resolved_op,
        "matched_entity_id": eid,
        "status": _STATUS[resolved_op],
        "reasons": list(reasons or []),
        "code": code,
    }
    named = sorted({m for m in mentions if m and m != eid})
    if named:
        out["mentions"] = named
    out.update((k, n) for k, n in counts.items() if n)
    return out


#: Why a row was refused, as its resolution's ``code`` says it (``already_gone``: a delete with
#: nothing to delete, which changes nothing and is not refused).
CODES = {
    "invalid_row": "the record can't be read as a node or an edge",
    "invalid_type": "its type isn't one the ontology defines",
    "missing_type": "a new node or edge needs its type",
    "no_key": ("it names nothing its identifier reads: a new node couldn't be found again, and a "
               "delete can't tell what to delete"),
    "two_entities": "the keys it gives name two different entities",
    "duplicate_value": "a value it is matched by, or must keep unique, is held by another entity",
    "named_already": "an earlier row of the file names the same entity",
    "placed_already": "an earlier row of the file puts the same child in another place",
    "changed_since_export": "its entity changed since the file was exported, in the same field",
    "end_not_found": "an end of the edge names no node",
    "end_refused": "an end of the edge is a node whose own row was refused",
    "edge_moved": "its ends or type differ from the edge its entity_id names",
    "write_refused": "the graph's write gate refused it",
    "already_gone": "a delete of what the graph doesn't hold",
    "ambiguous_date": "a date in it reads both day-first and month-first",
}

#: What to do about a row refused for each reason (:data:`CODES`), and about a record that is
#: neither a node nor an edge: what an import's report and preview say beside the reason.
FIXES = {
    "invalid_row": "Correct the row as its reason says: each record is a node or an edge, with the "
                   "fields the import's schema has (GET …/imports/schema).",
    "invalid_type": "Use a type the data source's ontology defines (the reason names them), or add "
                    "the type to the ontology first.",
    "missing_type": "Give the row its type: entityType for a node, edgeType for an edge.",
    "no_key": "Give the row a key its identifier finds it by: a urn, the property that "
              "identifier=prop.<name> names, or the entity_id of an item in this graph. Rows that "
              "have a urn but not the property (a top-level container) are found by their urn with "
              "identifier=prop.<name>,urn.",
    "two_entities": "Keep one key, the one that names the item (its entity_id or its urn), or correct "
                    "the key that names another item. A row whose urn is an item's that has no <name> "
                    "yet is found by that urn with identifier=prop.<name>,urn, and the item takes its "
                    "value (or send the item's entity_id with the value).",
    "duplicate_value": "Make the value unique to one item, or name the row by its entity_id — or, by "
                       "identifier=prop.<name>,urn, by the urn of the item it means.",
    "named_already": "Keep one row per item: merge the rows that name it.",
    "placed_already": "Keep one containment row per child — the one for where it belongs: a node "
                      "sits in one place.",
    "changed_since_export": "Someone changed the same field since your export: export again and redo "
                            "the change, or edit the item in the app.",
    "end_not_found": "Name each end by a node the graph holds or the file makes: add a node row for a "
                     "missing end, or name the end by its entity_id, or what the identifier reads: "
                     "its urn; by identifier=prop.<name>, its source.<name>/target.<name> (with "
                     "prop.<name>,urn, an end without it by its urn).",
    "end_refused": "Fix the end's own node row, refused for the reason it gives: once that row "
                   "applies, this edge finds its end.",
    "edge_moved": "Keep the ends and type its entity_id has, or leave its entity_id out to make a new "
                  "edge.",
    "write_refused": "Change the row to meet the rule its reason names.",
    "already_gone": "Nothing to do: the item is already deleted. Leave the row out.",
    "ambiguous_date": "Write the date as YYYY-MM-DD (a time as YYYY-MM-DDTHH:MM:SSZ), or format the "
                      "column as text before editing it in a spreadsheet, and import the row again.",
    "not_node_or_edge": "Give each record its kind (node or edge), or leave the record out.",
}

#: A node row that names nothing — no urn, nothing its identifier finds — under each identifier.
_NO_KEY = {
    "entity_id": ("it names nothing an import could find it by again: give it a urn (or the "
                  "entity_id of a node in this graph). A row named only by the file's own entity_id "
                  "would be created again by every import"),
    "urn": ("it has no urn, and with identifier=urn a row is found by its urn (or the entity_id "
            "of a node in this graph): give it one"),
    "prop": ("it has no {name}, and with identifier=prop.{name} a row is found by its {name} (or "
             "the entity_id of a node in this graph): give it one"),
    "prop_urn": ("it has no {name} and no urn, and with identifier=prop.{name},urn a row is found by "
                 "its {name}, else its urn (or the entity_id of a node in this graph): give it one"),
}

#: A delete row that names nothing its identifier reads: what it would delete can't be told.
_NO_KEY_DELETE = ("it names nothing identifier={identifier} finds a node by, so what it would delete "
                  "can't be told: give it the {key} (or entity_id) of the node to delete")

#: Said of a row refused for having no {name} under identifier=prop.{name}, when it has a urn.
_HAS_URN = (". It has a urn: to find a row without its {name} by its urn, send "
            "identifier=prop.{name},urn")


def needs_identifier(identity_prop: Optional[str]) -> str:
    """Why an import that requires an identifier (``resolve_rows(require_identifier=True)``)
    refuses a node row that gives none: the keys that would be one."""
    return f"Needs an identifier (urn or {identity_prop})" if identity_prop else "Needs an identifier (urn)"


def _no_key(identifier: str, prop: Optional[str], fallback: bool, urn: Optional[str],
            delete: bool = False) -> str:
    """Why a node row (``delete``: a delete row) that names nothing its identifier reads is refused,
    and — by a property alone, for a row that has a urn — how to find such rows by their urn."""
    if delete:
        why = _NO_KEY_DELETE.format(identifier=identifier,
                                    key=f"{prop} or urn" if fallback else prop or "urn")
    elif not prop:
        return _NO_KEY.get(identifier, _NO_KEY["entity_id"])
    else:
        why = _NO_KEY["prop_urn" if fallback else "prop"].format(name=prop)
    return why + _HAS_URN.format(name=prop) if prop and urn and not fallback else why


def _lc(values) -> Optional[set]:
    """Lowercased set for case-tolerant type matching, or ``None`` when empty (skip the gate)."""
    s = {str(v).strip().lower() for v in (values or []) if str(v).strip()}
    return s or None


def _canonical_map(values) -> Dict[str, str]:
    """``lowercased type name → declared casing`` (first declared wins), for restoring the
    ontology's exact spelling on emitted ops. The import worker does not run ops through the
    commit-boundary canonicalizer (it does not pass ``ontology_rules`` into ``apply_ops``), so
    a case variant is normalized here instead — otherwise a lowercase ``has`` would project
    case-sensitively as ``:has`` and miss the ``:HAS`` containment predicate."""
    out: Dict[str, str] = {}
    for v in (values or []):
        s = str(v).strip()
        if s:
            out.setdefault(s.lower(), s)
    return out


def _canon(value, canon_map: Dict[str, str]):
    """Declared casing for *value* if it matches a declared type case-insensitively; else
    *value* unchanged (unknown/missing types are left for the per-row gate to judge)."""
    if value is None or not canon_map:
        return value
    return canon_map.get(str(value).strip().lower(), value)


class KeyIndex:
    """A job's reconciliation keys and unique fields, by value: which live nodes of a type carry
    ``value`` in a field the type matches imports by (``match``) or holds unique (``unique``). Built
    by the import worker from the draft's live nodes for the values its file uses, then extended by
    the nodes the job creates. :meth:`overlay` is a window's own copy: what a window creates joins
    the job's only once it is committed."""

    def __init__(self, match: Optional[Mapping[str, Sequence[str]]] = None,
                 unique: Optional[Mapping[str, Sequence[str]]] = None,
                 _base: Optional["KeyIndex"] = None) -> None:
        self.match = {t: list(f) for t, f in (match or {}).items() if f}
        self.unique = {t: list(f) for t, f in (unique or {}).items() if f}
        self.held: Dict[Tuple[str, str, str], set] = {}
        self.urn_of: Dict[str, str] = {}
        self._base = _base

    def overlay(self) -> "KeyIndex":
        return KeyIndex(self.match, self.unique, _base=self)

    def __bool__(self) -> bool:
        return bool(self.match or self.unique)

    def fields(self, etype: Optional[str]) -> List[str]:
        """The fields of ``etype`` this index keeps: those it matches by, then the unique ones."""
        out = list(self.match.get(etype or "", []))
        return out + [f for f in self.unique.get(etype or "", []) if f not in out]

    def values(self, etype: Optional[str], props: Optional[Mapping[str, Any]]) -> List[Tuple[str, str]]:
        return [(f, v) for f in self.fields(etype) if (v := key_value((props or {}).get(f))) is not None]

    def matchable(self, etype: Optional[str], props: Optional[Mapping[str, Any]]) -> bool:
        """Whether a row of ``etype`` carries a value of a field its type matches imports by: one a
        later import finds its node by again (a unique field only refuses a second node)."""
        return any(key_value((props or {}).get(f)) is not None for f in self.match.get(etype or "", []))

    def _holders(self, key: Tuple[str, str, str]) -> set:
        own = self.held.get(key, set())
        return own | self._base._holders(key) if self._base is not None else own

    def _name(self, eid: str) -> str:
        return self.urn_of.get(eid) or (self._base._name(eid) if self._base is not None else eid)

    def add(self, etype: Optional[str], props: Optional[Mapping[str, Any]], eid: str,
            urn: Optional[str] = None) -> None:
        for field, value in self.values(etype, props):
            self.held.setdefault((etype or "", field, value), set()).add(eid)
        if urn:
            self.urn_of[eid] = urn

    def node(self, etype: Optional[str], props) -> Tuple[Optional[str], Optional[str]]:
        """The node a row of ``etype`` names by a field its type matches by: ``(id, None)``, or
        ``(None, reason)`` when several carry the value, else ``(None, None)``."""
        for field in self.match.get(etype or "", []):
            value = key_value((props or {}).get(field))
            if value is None:
                continue
            holders = self._holders((etype or "", field, value))
            if len(holders) == 1:
                return next(iter(holders)), None
            if holders:
                return None, (f"{field} '{value}' matches {len(holders)} {etype} entities — "
                              "give the row a urn or an entity_id")
        return None, None

    def end(self, keys: Mapping[str, Any]) -> Tuple[Optional[str], Optional[str]]:
        """The node an edge end names by ``{field: value}`` — any type that matches by the field."""
        for field, raw in keys.items():
            value = key_value(raw)
            types = [t for t, fs in self.match.items() if field in fs]
            if value is None or not types:
                continue
            holders = set().union(*(self._holders((t, field, value)) for t in types))
            if len(holders) == 1:
                return next(iter(holders)), None
            if holders:
                return None, (f"{field} '{value}' matches {len(holders)} entities — "
                              "name the end by its urn")
        return None, None

    def clash(self, etype: Optional[str], props, *, but: Optional[str] = None) -> Optional[str]:
        """Why a node of ``etype`` can't carry ``props``: a unique field's value another node holds."""
        for field in self.unique.get(etype or "", []):
            value = key_value((props or {}).get(field))
            if value is None:
                continue
            others = self._holders((etype or "", field, value)) - {but}
            if others:
                return f"{field} '{value}' is already used by {self._name(sorted(others)[0])}"
        return None


def key_value(v: Any) -> Optional[str]:
    """A field value as keys compare it: a scalar's text, trimmed; ``None`` for a blank, a removal
    or a list or object (no key)."""
    if v is None or v == PROP_DELETE or isinstance(v, (dict, list)):
        return None
    s = str(v).strip()
    return s or None


def pointers(*values: Any) -> List[str]:
    """What a row (or an edge end) points at its node by — its urn, then its value of the data
    source's identifier property — each as given and, a ``urn:uuid:`` in any case, in canonical
    form too, so a stored urn spelled either way is found. Blanks and repeats dropped."""
    out: List[str] = []
    for v in values:
        given = key_value(v)
        for name in (given, uuid_urn(given)):
            if name and name not in out:
                out.append(name)
    return out


def _urn_hit(urn_hits: Mapping[str, str], value: Any) -> Optional[str]:
    """The node ``urn_hits`` says a urn names, the urn spelled as given or (a urn:uuid) canonical."""
    return next((urn_hits[n] for n in pointers(value) if n in urn_hits), None)


def pointer_seed(*values: Any) -> Optional[str]:
    """The name a new node's id is derived from: the first pointer, in canonical form."""
    for v in values:
        given = key_value(v)
        if given:
            return uuid_urn(given) or given
    return None


def pointer_id(scope: str, name: str) -> str:
    """The id of a node an import makes from ``name``: a ``urn:uuid:`` (v5) of the graph's
    identity scope — its data source — and the name, so a file imported again names the same
    node however often it is sent. ``pointer:`` keeps these seeds apart from a create's key."""
    return derived_entity_id("node", f"{scope}/pointer:{name}")


def key_pointer_id(scope: str, name: str, value: str) -> str:
    """The id of a node an import makes for a value of the matching property ``name``
    (``identifier=prop.<name>``): a ``urn:uuid:`` (v5) of the graph's identity scope, the property
    and the value, so the same value sent again, from another file or draft, names the same node."""
    return derived_entity_id("node", f"{scope}/prop.{name}:{value}")


def edge_pointer_id(scope: str, source: str, target: str, edge_type: str) -> str:
    """The id of an edge an import makes from ``source`` to ``target``: a ``urn:uuid:`` (v5) of
    the graph's identity scope, its ends' ids and its type (as edge identity compares it), so the
    same edge sent again — from another file, another draft, after a delete — is the same edge."""
    return derived_entity_id("edge", f"{scope}/edge:{source}|{target}|{_etype_key(edge_type)}")


def resolve_rows(
    rows: Sequence[Mapping[str, Any]],
    indexes: Mapping[str, Any],
    *,
    mint_id: Callable[[], str],
    ontology: Optional[Mapping[str, Any]] = None,
    mint_urn: Optional[Callable[[str], str]] = None,
    identity_prop: Optional[str] = None,
    derive_urn: Optional[Callable[[str], str]] = None,
    derive_edge: Optional[Callable[[str, str, str], str]] = None,
    identifier: str = "entity_id",
    derive_key: Optional[Callable[[str], str]] = None,
    require_identifier: bool = False,
) -> Tuple[List[dict], List[dict]]:
    """Return ``(ops, resolutions)`` for the given normalized ``rows``.

    ``require_identifier`` (an import into the Playground, ``playground_policy``): a node row it
    creates or updates must give its thing's urn or its value of the identifier property
    (``identity_prop``) — one that gives neither is refused (``no_key``, :func:`needs_identifier`)
    whatever else it is matched by, unless it names its entity by an entity_id.

    ``ontology`` (optional ``{"node_types": [...], "edge_types": [...]}``) enables the **per-row
    ontology gate**: a node whose ``entityType`` / an edge whose ``edgeType`` isn't a type the
    ontology defines is quarantined (invalid) rather than written — partial acceptance, so a few bad
    rows don't fail the batch. Absent/empty type lists → the gate is skipped (best-effort).

    The ids a file carries are POINTERS (:func:`pointers`): a row's urn and its value of the data
    source's identifier property (``identity_prop``) name a node that holds one as its urn, or
    whose id an earlier import derived from it (``indexes["urn_to_eid"]`` maps both, and a second
    name a row gave a node in this job), and are not stored. Two that name different entities
    refuse the row. ``mint_urn(entityType)``: a new node takes ONE identity, the server's — a
    pointer only a deleted node held brings that node back (``indexes["restore"]``); else a free
    ``urn:uuid:`` pointer is kept; else ``derive_urn(seed)`` derives it from the first pointer, so
    a re-import names it again; else (no pointer) a new urn is minted. Its identifier property
    takes the urn at the write. Without ``mint_urn``, a new node keeps the row's urn under an id
    from ``mint_id``. ``indexes["keys"]`` (:class:`KeyIndex`) matches rows and edge ends by the
    fields their types match imports by, and keeps unique fields unique.
    ``indexes["created_from"]``: the job's file entity ids of nodes it matched or created.

    ``identifier`` (:mod:`.identifier`) says what a row may name its entity by. ``entity_id``: all
    of the above, and a ``urn:uuid`` entity_id no entity holds — an export's, from another
    environment — is the new node's id. ``urn``: an entity id of the graph, else its urn; nothing
    else. Either way a node row that names nothing a later import could find it by is refused
    (``no_key``), rather than created again by every import; so is a delete row that names nothing
    its identifier reads, since what it would delete can't be told (by ``entity_id``, one named by a
    qualifiedName or a field its type matches by, which finds nothing, is ``already_gone``). A new
    node keeps the urn its row gives, under an id derived from it; one with no urn, or a
    ``urn:uuid`` (an id) another entity holds, takes its id as its urn. A new edge keeps a
    ``urn:uuid`` entity_id no entity holds (``indexes["edge_taken"]``: of the ids edge rows give,
    those an entity holds, live or deleted; absent, none is kept); else ``derive_edge(source,
    target, type)`` is its id, else ``mint_id``. Each resolution's ``code`` says why a row
    was refused (:data:`CODES`). An edge whose end is a node row of the file that was refused
    (``indexes["refused_names"]``: that row's keys -> where it is in the file, and its code) is
    refused as ``end_refused``, naming that row.

    ``prop.<name>``: an entity id of the graph, else the row's value of the property ``<name>``
    (``indexes["urn_to_eid"]`` then maps the values to the nodes holding them, ``indexes["dupes"]``
    the values several live nodes hold, which refuse their rows, and ``indexes["restore"]`` a value
    only a deleted node held to that node); an edge's ends by ``source.<name>``. A new node's id is
    ``derive_key(value)``, else (one that is live: its value has changed since) a minted one; it
    keeps the value, and the urn its row gives — unless a live node (``indexes["urn_held"]``: urn
    -> that node) or a node an earlier row of the batch makes holds that urn, which refuses the
    row (``two_entities``). ``prop.<name>,urn``: the property, then the urn — a row without the
    property, or whose value no node holds yet, is found by its urn as ``urn`` finds it
    (``indexes["urn_hits"]``), and a node found so takes the row's value; an edge end without
    ``source.<name>`` is found by its ``sourceUrn``.

    An edge row matches the live edge of its (source, target, TYPE) — of the copies the graph holds
    (``indexes["edge_to_eid"]`` may give every copy's id), the lowest id, the same every run — and
    never makes a second. A row of a containment type (``ontology["containment"]``, each type by
    its direction) places its child: in its parent, by its type, and nowhere else. A child that
    also sits elsewhere (``indexes["links"]``: child -> {edge id: (parent, TYPE)}, its live links)
    is moved — a ``move`` op, which removes its other links and keeps or makes this one — and a
    child an earlier row of the file put in another place refuses the row (``placed_already``)."""
    urn_to_eid: Dict[str, str] = dict(indexes.get("urn_to_eid") or {})
    qname_to_eid: Dict[str, Optional[str]] = dict(indexes.get("qname_to_eid") or {})   # None: several
    # The live edges of each (source, target, TYPE): an id, or every copy's (the enable keeps the
    # parallel relationships a source graph holds). A row matches the lowest, the same every run.
    copies: Dict[tuple, set] = {}
    for (s, t, et), ids in (indexes.get("edge_to_eid") or {}).items():
        copies.setdefault((s, t, _etype_key(et)), set()).update([ids] if isinstance(ids, str) else ids)
    edge_to_eid: Dict[tuple, str] = {key: min(ids) for key, ids in copies.items() if ids}
    edge_type_of: Dict[str, str] = {}             # an edge created by this batch -> its spelling
    # A node this job created, by the file entity_id of the row that created it (earlier windows'
    # and this one's); and a qualifiedName such a node registered -> that file entity_id (None: its
    # row carried none).
    created_from: Dict[str, str] = dict(indexes.get("created_from") or {})
    qname_from: Dict[str, Optional[str]] = {}
    taken: set = set(indexes.get("taken") or ())
    restore: Dict[str, str] = dict(indexes.get("restore") or {})
    base_keys: Optional[KeyIndex] = indexes.get("keys")
    keys: Optional[KeyIndex] = base_keys.overlay() if base_keys else None
    node_eids: set = set(indexes.get("node_eids") or set())
    current: Dict[str, dict] = dict(indexes.get("current") or {})   # eid -> current payload
    # An offline edit is reconciled, never silently lost: a stale row (its entity changed since its
    # baseVersion) applies only its own edits; and one entity takes one row of a file.
    hash_of: Mapping[str, str] = indexes.get("hash_of") or {}      # eid -> its head's content hash
    bases: Mapping[tuple, dict] = indexes.get("bases") or {}        # (eid, hash) -> that version
    edge_eids: set = set(indexes.get("edge_eids") or ())           # live edges rows name by id
    # Of the urn:uuid entity_ids edge rows give, those an entity of the graph holds, live or deleted.
    # None (not read): no edge row keeps its own id.
    edge_taken: Optional[set] = indexes.get("edge_taken")
    earlier: Mapping[str, int] = indexes.get("earlier") or {}       # eid -> an earlier window's row
    seen: Dict[str, int] = {}                                       # eid -> this window's row for it
    after: Dict[str, dict] = {}                                     # eid -> as that row left it
    node_types = _lc(ontology.get("node_types")) if ontology else None   # lowercased valid sets | None
    edge_types = _lc(ontology.get("edge_types")) if ontology else None
    node_type_canon = _canonical_map(ontology.get("node_types")) if ontology else {}
    edge_type_canon = _canonical_map(ontology.get("edge_types")) if ontology else {}
    strict = identifier == "urn"                   # by an entity id or the urn, nothing else
    prop = property_of(identifier)                 # or its value of a property
    fallback = falls_back(identifier)              # prop.<name>,urn: without it, by its urn
    dupes: Mapping[str, Sequence[str]] = indexes.get("dupes") or {}
    urn_held: Dict[str, str] = dict(indexes.get("urn_held") or {})   # by prop: urn -> its node
    # By a property, the live node each row's urn names, as identifier=urn finds it (its urn, the id
    # derived from it, a second name this job gave it): what a row without the property is found by
    # with ``,urn``, and what a refused row's urn names, which a replace keeps. With them, the ids a
    # new node found by its urn would take that a live node holds, and those a deleted one held.
    urn_hits: Dict[str, str] = dict(indexes.get("urn_hits") or {})
    urn_taken: set = set(indexes.get("urn_taken") or ())
    urn_restore: Dict[str, str] = dict(indexes.get("urn_restore") or {})
    # The keys of the file's node rows that were refused -> (where that row is in the file, its
    # code): an edge end they name says so (end_refused).
    refused_names: Mapping[str, Tuple[str, str]] = indexes.get("refused_names") or {}
    # Containment — the ontology's containment types, each by its direction: a row places its
    # child. The live links each child holds (``indexes["links"]``: child -> {edge id: (parent,
    # TYPE)}), where this window's rows put a child (child -> (row, parent, TYPE)), and the edges
    # they delete.
    dirs = containment_directions(ontology.get("containment")) if ontology else {}
    links: Mapping[str, Mapping[str, Tuple[str, str]]] = indexes.get("links") or {}
    placed: Dict[str, Tuple[int, str, str]] = {}
    gone: set = set()

    ops: List[dict] = []
    resolutions: List[dict] = []

    node_rows = [r for r in rows if r.get("kind") == "node"]
    edge_rows = [r for r in rows if r.get("kind") == "edge"]

    # ---- pass 1: nodes ----
    for row in node_rows:
        props = row.get("properties") or {}
        held_value = key_value(props.get(prop)) if prop else None
        row_urn = key_value(row.get("urn"))
        # prop.<name>,urn: a row without the property is found by its urn as identifier=urn finds
        # it — its names, its lookups and a new node's id are the urn's.
        by_urn = fallback and not held_value
        row_strict, row_prop = strict or by_urn, None if by_urn else prop
        u2e = urn_hits if by_urn else urn_to_eid
        row_restore = urn_restore if by_urn else restore
        row_taken = urn_taken if by_urn else taken
        ident = (key_value(props.get(identity_prop)) if identity_prop and not row_strict and not row_prop
                 else None)
        names = ([held_value] if held_value else []) if row_prop else pointers(row.get("urn"), ident)
        etype = _canon(row.get("entityType"), node_type_canon) if row.get("entityType") else None
        by_key = ((lambda t=etype, p=props: keys.node(t, p)) if keys and not row_strict and not row_prop
                  else None)
        matched_eid, ambiguous, by = _named(row.get("entity_id"), names,
                                            None if row_strict or row_prop else row.get("qualifiedName"),
                                            node_eids, u2e, qname_to_eid, created_from,
                                            qname_from, by_key)
        # Every live node it names by a key it carries: a replace keeps them, whatever becomes of
        # the row.
        named_too = [u2e[n] for n in names if n in u2e]
        if prop and row_urn:
            named_too.append(_urn_hit(urn_hits, row_urn))
        if key_value(row.get("entity_id")) in node_eids:
            named_too.append(key_value(row.get("entity_id")))
        if held_value and held_value in dupes and not matched_eid:
            named_too += list(dupes[held_value])
            holder = _urn_hit(urn_hits, row_urn) if fallback and row_urn else None
            if holder in dupes[held_value]:               # its urn says which of them it is
                matched_eid, by = holder, "urn"
            else:
                ambiguous = ("duplicate_value", f"{prop} '{held_value}' is held by "
                             f"{len(dupes[held_value])} nodes ({', '.join(dupes[held_value][:3])}): "
                             "make it unique to one, or give the row its entity_id")
        elif fallback and row_prop and row_urn and not ambiguous:
            by_its_urn = _urn_hit(urn_hits, row_urn)
            if not matched_eid and by_its_urn:            # no node holds its value yet: its urn's
                matched_eid, by = by_its_urn, "urn"       # takes it, and is found by it from now on
            elif matched_eid and by_its_urn not in (None, matched_eid):
                ambiguous = ("two_entities", f"its {prop} names node {matched_eid} and its urn "
                             f"node {by_its_urn} — give it one of them, or correct the other")
        if row.get("op") == "invalid":
            # Still names what it matched: a replace must not read that entity as absent.
            resolutions.append(_resolution(row, "invalid", None if ambiguous else matched_eid,
                                           reasons=[row.get("op_error") or "invalid row"],
                                           code="invalid_row", mentions=named_too))
            continue
        if ambiguous:
            if row.get("qualifiedName") and not row.get("urn"):
                qname_to_eid[row["qualifiedName"]] = None   # two items carry it: it names neither
            resolutions.append(_resolution(row, "invalid", None, reasons=[ambiguous[1]],
                                           code=ambiguous[0],
                                           mentions=[] if row.get("op") == "delete" else named_too))
            continue
        if (require_identifier and row.get("op") in ("upsert", "ensure") and by != "entity_id" and not row_urn
                and not (identity_prop and key_value(props.get(identity_prop)))):
            # Found by its qualifiedName or a team key, or new: the thing would be left (or made)
            # with no identifier of its own for the next file to find it by.
            resolutions.append(_resolution(row, "invalid", None, code="no_key",
                                           reasons=[needs_identifier(identity_prop)], mentions=named_too))
            continue
        first = earlier.get(matched_eid, seen.get(matched_eid)) if matched_eid else None
        if row.get("op") == "delete":
            if matched_eid and first is not None:
                resolutions.append(_resolution(row, "invalid", matched_eid, code="named_already",
                                               reasons=[_named_already(first, "node")]))
            elif matched_eid and _stale(row, matched_eid, hash_of, bases) is not None:
                resolutions.append(_resolution(row, "invalid", matched_eid, reasons=[_STALE_DELETE],
                                               code="changed_since_export"))
            elif matched_eid and _moved_on(row, matched_eid, hash_of, bases, _node_payload(row),
                                           after.get(matched_eid) or current.get(matched_eid), _NODE_FIELDS):
                resolutions.append(_resolution(row, "invalid", matched_eid, reasons=[_MOVED_ON_DELETE],
                                               code="changed_since_export"))
            elif matched_eid:
                ops.append({"op": "delete", "entity_kind": "node", "entity_id": matched_eid, "payload": None})
                resolutions.append(_resolution(row, "delete", matched_eid))
                seen[matched_eid] = row.get("_row_index")
            elif (not names and not key_value(row.get("entity_id"))
                  and (row_strict or row_prop or not (
                      row.get("qualifiedName") or (keys and keys.matchable(etype, props))))):
                # It names nothing its identifier reads, so what it would delete can't be told.
                resolutions.append(_resolution(row, "invalid", None, code="no_key", reasons=[
                    _no_key(identifier, prop, fallback, row_urn, delete=True)]))
                if prop and not fallback and row_urn:     # ,urn would find it: say so, once
                    resolutions[-1]["hint"] = "by_urn"
            else:
                resolutions.append(_resolution(row, "unchanged", None, reasons=[_ALREADY_GONE],
                                               code="already_gone"))
            continue
        if node_types is not None and row.get("entityType") and str(row["entityType"]).strip().lower() not in node_types:
            resolutions.append(_resolution(row, "invalid", matched_eid, code="invalid_type",
                reasons=[f"'{row['entityType']}' is not a valid entity type in this ontology"]))
            continue
        if matched_eid:
            np = _node_payload(row)
            if "entityType" in np:                                # normalize casing before diffing
                np["entityType"] = _canon(np["entityType"], node_type_canon)
            cur = after.get(matched_eid) or current.get(matched_eid) or {}
            notes: List[str] = []
            other = None
            if mint_urn is not None and not row_prop:             # an import never re-keys a node
                for column, given in (("urn", key_value(row.get("urn"))), (identity_prop, ident)):
                    said = _identity_edit(given, matched_eid, cur, u2e)
                    if said == "other":
                        other = column
                    elif said == "new":
                        notes.append(f"{column} '{given}' isn't stored: an import never changes a "
                                     "node's urn — keep your own id in another property")
            among = fallback and by == "urn" and matched_eid in (dupes.get(held_value) or ())
            if row_prop and held_value and ((held_value in dupes and not among)
                                            or urn_to_eid.get(held_value) not in (None, matched_eid)):
                other = prop                                      # its value is another node's
            if row_prop and by == "urn" and held_value != key_value((cur.get("properties") or {}).get(prop)):
                notes.append(f"found by its urn: it takes {prop} '{held_value}', and the next import "
                             f"finds it by its {prop}")
            if other:
                resolutions.append(_resolution(row, "invalid", matched_eid, code="two_entities",
                                               reasons=[(
                    f"{_BY.get(by, 'it')} and its {other} name two different entities — "
                    "give it one of them")], mentions=named_too))
                continue
            if by == "key" or mint_urn is not None:               # the file's ids point at the
                np.pop("urn", None)                               # node: it keeps its own
                held = np.get("properties") or {}
                if (mint_urn is not None and identity_prop in held
                        and key_value(held[identity_prop]) != cur.get("urn")):
                    np["properties"] = {k: v for k, v in held.items() if k != identity_prop}
            clash = keys.clash(np.get("entityType") or cur.get("entityType"), props,
                               but=matched_eid) if keys and row.get("op") != "ensure" else None
            if clash:
                resolutions.append(_resolution(row, "invalid", matched_eid, reasons=[clash],
                                               code="duplicate_value"))
                continue
            # Later rows of this window that point at it the same way find it too.
            if row.get("entity_id") and row["entity_id"] != matched_eid:
                created_from.setdefault(row["entity_id"], matched_eid)
            for name in names:
                if name not in dupes:                     # a value several hold names none of them
                    u2e.setdefault(name, matched_eid)
            if fallback and row_urn:
                urn_hits.setdefault(row_urn, matched_eid)
            if row.get("op") == "ensure":                         # a view package's container:
                seen.setdefault(matched_eid, row.get("_row_index"))   # the target's stays as it is
                resolutions.append(_resolution(row, "unchanged", matched_eid, reasons=notes))
                continue
            np, unclear = _settle_dates(np, cur)
            if unclear:
                resolutions.append(_resolution(row, "invalid", matched_eid, code="ambiguous_date",
                                               reasons=[_unclear_dates(unclear, np.get("properties") or {})]))
                continue
            base, arrived = _stale(row, matched_eid, hash_of, bases), False
            if base is None:                                      # a promotion's, changed here too
                base = _arrived(row, matched_eid, hash_of, bases)
                arrived = base is not None
            if base is not None:                                  # changed since it was exported
                np, clashes = _rebase(np, base, cur)
                if clashes:                                   # a second row's clash is its own
                    resolutions.append(_resolution(row, "invalid", matched_eid, reasons=[
                        _named_already(first, "node") if first is not None
                        else (_changed_both if arrived else _changed_since)(clashes), *notes],
                        code="named_already" if first is not None else "changed_since_export"))
                    continue
            changed = _changed_fields(np, cur)
            if changed and first is not None:                     # a second row, saying otherwise
                resolutions.append(_resolution(row, "invalid", matched_eid, code="named_already",
                                               reasons=[_named_already(first, "node")]))
                continue
            seen.setdefault(matched_eid, row.get("_row_index"))
            if not changed:                                       # a true no-op (e.g. an unchanged round-trip)
                resolutions.append(_resolution(row, "unchanged", matched_eid, reasons=notes))
                continue
            after[matched_eid] = apply_patch(cur, changed)
            ops.append({"op": "update", "entity_kind": "node", "entity_id": matched_eid, "payload": changed})
            resolutions.append(_resolution(row, "update", matched_eid,
                                           reasons=[*notes, *([f"matched by {by}"] if by == "key" else [])]))
            if base is None and _unshared(row, matched_eid, hash_of, bases):
                resolutions[-1]["unshared"] = True
            continue
        # A urn:uuid entity_id is an entity's own id (an export's, from another environment): one no
        # entity of this graph holds becomes the new node's id. Any other is a link between rows.
        given_id = (uuid_urn(key_value(row.get("entity_id"))) if not (row_strict or row_prop) else None)
        if not names and not given_id and (row_strict or row_prop or not (
                row.get("qualifiedName") or (keys and keys.matchable(etype, props)))):
            resolutions.append(_resolution(row, "invalid", None, code="no_key",
                                           reasons=[_no_key(identifier, prop, fallback, row_urn)],
                                           mentions=named_too))
            if prop and not fallback and row_urn:         # ,urn would find it: say so, once
                resolutions[-1]["hint"] = "by_urn"
            continue
        if not row.get("entityType"):
            resolutions.append(_resolution(row, "invalid", None, code="missing_type",
                                           reasons=["node create requires entityType"],
                                           mentions=named_too))
            continue
        urn = row.get("urn")
        clash = keys.clash(etype, props) if keys else None
        if clash:
            resolutions.append(_resolution(row, "invalid", None, reasons=[clash],
                                           code="duplicate_value", mentions=named_too))
            continue
        # The new node's id: the deleted node a pointer names brought back; else a free urn:uuid
        # the row brings as its urn, or as its entity_id, so an entity keeps its id from one
        # environment to the next; else one derived from the row's first pointer, which a
        # re-import derives again; else (it points by no name) one minted here. It keeps the urn
        # its row gives — a urn:uuid in canonical form — and takes its id as its urn when it gives
        # none; the identifier property is bound to the urn at the write.
        minted = False
        restored = next((n for n in names if n in row_restore), None)
        free = None if row_prop else next((n for n in names if uuid_urn(n) == n and n not in row_taken
                                           and n not in node_eids), None)
        kept = given_id if given_id and given_id not in row_taken and given_id not in node_eids else None
        seed = pointer_seed(urn, ident)
        # The row's urn as it is stored — but not a urn:uuid, which is an id: a free one is the
        # node's own (above), and one another entity holds is never a second entity's urn.
        own_urn = key_value(urn) if key_value(urn) and not uuid_urn(key_value(urn)) else None
        # By a property, a urn another node holds is never a second node's: the projection keys
        # nodes by their urn.
        if row_prop and own_urn in urn_held:
            holder = urn_held[own_urn]
            holds = (key_value(((current.get(holder) or {}).get("properties") or {}).get(prop))
                     if holder in current else True)      # read: said as it is; else as before
            resolutions.append(_resolution(row, "invalid", None, code="two_entities", reasons=[
                f"its urn '{own_urn}' is node {holder}'s, which holds another {prop}: to change "
                f"that node's {prop}, send its entity_id with the new value" if holds else
                f"its urn '{own_urn}' is node {holder}'s, which holds no {prop}: send "
                f"identifier=prop.{prop},urn to find it by its urn — it then takes this {prop}"],
                mentions=named_too))
            if not holds:                                 # ,urn would find it (by its urn)
                resolutions[-1]["hint"] = "by_urn"
            continue
        if mint_urn is None:
            eid, node_urn = mint_id(), urn
        elif restored and row_prop:                 # a node a value names, deleted since: back
            eid = row_restore.pop(restored)
            node_urn = own_urn or eid
        elif row_prop and derive_key is not None and names:
            eid = derive_key(names[0])
            if eid in row_taken or eid in node_eids:   # the node made for it holds another value now
                eid = mint_urn(etype)
            node_urn = own_urn or eid
        elif restored:
            eid, node_urn = row_restore.pop(restored), restored
        elif free:
            eid = node_urn = free
        elif kept:
            eid, node_urn = kept, own_urn or kept
        elif seed and derive_urn is not None:
            eid = derive_urn(seed)
            node_urn = own_urn or eid
        else:
            eid = node_urn = mint_urn(etype)
            minted = True
        node_eids.add(eid)
        row_taken.add(eid)
        if row.get("entity_id"):
            created_from[row["entity_id"]] = eid
        for name in (set(names) if row_prop else set(names) | {node_urn} - {None}):
            u2e[name] = eid                               # what the file calls it names it here
        if fallback and node_urn:                         # and later rows, ends too, by its urn
            urn_hits.setdefault(key_value(node_urn) or node_urn, eid)
        if prop and own_urn:
            urn_held[own_urn] = eid
        if row.get("qualifiedName"):                      # another entity's too: it names neither
            qn = row["qualifiedName"]
            qname_to_eid[qn] = None if qname_to_eid.get(qn, eid) != eid else eid
            qname_from.setdefault(qn, row.get("entity_id") or None)
        p = _no_deletes(_node_payload(row))
        if "entityType" in p:
            p["entityType"] = _canon(p["entityType"], node_type_canon)
        if mint_urn is not None:
            p["urn"] = node_urn
            if identity_prop in (p.get("properties") or {}):          # a pointer, not a value:
                p["properties"] = {k: v for k, v in p["properties"].items()   # the write binds
                                   if k != identity_prop}                     # it to the urn
        op = {"op": "create", "entity_kind": "node", "entity_id": eid, "payload": p}
        if minted:
            op["minted"] = True                           # the identifier property takes the urn
        if keys:
            keys.add(etype, props, eid, node_urn)
        seen[eid], after[eid] = row.get("_row_index"), p
        ops.append(op)
        resolutions.append(_resolution(row, "create", eid))

    # A node row refused above is an edge end's own reason below, when a window holds both (a dry
    # run's): its keys join the refused rows' an import's earlier windows gave.
    if node_rows and edge_rows:
        refused_names = dict(refused_names)
        by_index = {r.get("_row_index"): r for r in node_rows}
        for res in resolutions:
            if res["status"] != "invalid" or res.get("kind") != "node":
                continue
            row = by_index.get(res["_row_index"]) or {}
            place = refused_place(row, res["_row_index"])
            for key in (row.get("urn"), row.get("entity_id"),
                        (row.get("properties") or {}).get(prop) if prop else None):
                if key_value(key):
                    refused_names.setdefault(key_value(key), (place, res.get("code") or "invalid_row"))

    # ---- pass 2: edges ----
    for row in edge_rows:
        # The live edge it names by its own id, and that edge's ends: a replace keeps them though
        # the row is refused (unless it would delete the edge).
        own = key_value(row.get("entity_id"))
        own = own if own and own in edge_eids else None
        held = (current.get(own) or {}) if own else {}
        own_ends = [held.get("sourceEntityId"), held.get("targetEntityId")] if own else []
        keeps = row.get("op") != "delete"
        if row.get("op") == "invalid":
            resolutions.append(_resolution(row, "invalid", own, code="invalid_row",
                                           reasons=[row.get("op_error") or "invalid row"],
                                           mentions=own_ends))
            continue
        if edge_types is not None and row.get("edgeType") and str(row["edgeType"]).strip().lower() not in edge_types:
            resolutions.append(_resolution(row, "invalid", own if keeps else None, code="invalid_type",
                reasons=[f"'{row['edgeType']}' is not a valid edge type in this ontology"],
                mentions=own_ends if keeps else ()))
            continue
        seid, s_ambiguous = _resolve_endpoint(row, "source", node_eids, qname_to_eid, urn_to_eid,
                                              created_from, qname_from, keys, identity_prop, strict,
                                              prop, dupes, urn_hits, fallback, refused_names)
        teid, t_ambiguous = _resolve_endpoint(row, "target", node_eids, qname_to_eid, urn_to_eid,
                                              created_from, qname_from, keys, identity_prop, strict,
                                              prop, dupes, urn_hits, fallback, refused_names)
        # The nodes it names as its ends: kept by a replace, a node row for them or not.
        ends = [seid, teid, *own_ends] if keeps else []
        if not (row.get("edgeType") and seid and teid):
            if keeps and prop:
                # By a property, an end its identifier didn't find may still name a node by its urn,
                # and the two the edge it names: refused, both are kept all the same.
                s_any = seid or _urn_hit(urn_hits, row.get("sourceUrn"))
                t_any = teid or _urn_hit(urn_hits, row.get("targetUrn"))
                named_edge = (edge_to_eid.get((s_any, t_any, _etype_key(row.get("edgeType"))))
                              if s_any and t_any and row.get("edgeType") else None)
                ends += [s_any, t_any, named_edge]
            if row.get("op") == "delete" and row.get("edgeType") and not (s_ambiguous or t_ambiguous):
                # An end that's gone took its edges with it: nothing is left to delete.
                resolutions.append(_resolution(row, "unchanged", None, reasons=[_ALREADY_GONE],
                                               code="already_gone"))
                continue
            refused_end = (_end_refused(row, seid, teid, refused_names, prop)
                           if refused_names and row.get("edgeType") else None)
            code, reason = (("missing_type", "edge missing edgeType") if not row.get("edgeType")
                            else s_ambiguous or t_ambiguous
                            or (("end_refused", refused_end) if refused_end else None)
                            or ("end_not_found", _ends_not_found(row, seid, teid, prop, fallback)))
            resolutions.append(_resolution(row, "invalid", own if keeps else None, reasons=[reason],
                                           code=code, mentions=ends))
            continue
        etype = _canon(row["edgeType"], edge_type_canon)   # declared casing for a new edge
        key = (seid, teid, _etype_key(etype))
        matched_eid = edge_to_eid.get(key)
        named = row.get("entity_id")
        if named and named in edge_eids:                  # an exported edge, by its own id
            held = current.get(named) or {}
            if (held.get("sourceEntityId"), held.get("targetEntityId"),
                    _etype_key(held.get("edgeType"))) != key:
                resolutions.append(_resolution(row, "invalid", named, code="edge_moved", reasons=[(
                    f"its ends or type differ from edge {named}'s — to re-point an edge, mark its "
                    "row _op=delete and add a new row without an entity_id")], mentions=ends))
                continue
            matched_eid = named                           # that edge, beside any parallel one
        first = earlier.get(matched_eid, seen.get(matched_eid)) if matched_eid else None
        if row.get("op") == "delete":
            if matched_eid and first is not None:
                resolutions.append(_resolution(row, "invalid", matched_eid, code="named_already",
                                               reasons=[_named_already(first, "edge")]))
            elif matched_eid and _stale(row, matched_eid, hash_of, bases) is not None:
                resolutions.append(_resolution(row, "invalid", matched_eid, reasons=[_STALE_DELETE],
                                               code="changed_since_export"))
            elif matched_eid and _moved_on(row, matched_eid, hash_of, bases, _edge_payload(row, seid, teid),
                                           after.get(matched_eid) or current.get(matched_eid),
                                           ("edgeType", "confidence")):
                resolutions.append(_resolution(row, "invalid", matched_eid, reasons=[_MOVED_ON_DELETE],
                                               code="changed_since_export"))
            elif matched_eid:
                ops.append({"op": "delete", "entity_kind": "edge", "entity_id": matched_eid, "payload": None})
                resolutions.append(_resolution(row, "delete", matched_eid))
                seen[matched_eid] = row.get("_row_index")
                gone.add(matched_eid)
            else:
                resolutions.append(_resolution(row, "unchanged", None, reasons=[_ALREADY_GONE],
                                               code="already_gone"))
            continue
        # Containment: the row places its child — in its parent, by its type, and nowhere else. A
        # child an earlier row of the file put in another place refuses it; a child sitting in other
        # places too is moved there, its other links removed (a move, as "Move to" makes one).
        moving: List[str] = []
        up = dirs.get(key[2])
        if up is not None:
            parent, child = (teid, seid) if up else (seid, teid)
            here = placed.get(child)
            first_place = here or min(((earlier[link], p, t) for link, (p, t) in
                                       (links.get(child) or {}).items() if link in earlier), default=None)
            if (first_place is not None and first_place[1:] != (parent, key[2])
                    and row.get("op") != "ensure"):
                resolutions.append(_resolution(row, "invalid", None, code="placed_already", reasons=[
                    _placed_already(first_place[0], _end_named(row, "source" if up else "target"),
                                    first_place[1], first_place[2])], mentions=ends))
                continue
            if here is None:
                moving = sorted(link for link in (links.get(child) or {})
                                if link != matched_eid and link not in gone)
        if row.get("op") == "ensure" and (matched_eid or moving
                                          or (up is not None and first_place is not None)):
            # A view package's link above its entities: the target's stays as it is — the link,
            # and a place its child already has, here or by an earlier row.
            if matched_eid:
                seen.setdefault(matched_eid, row.get("_row_index"))
            resolutions.append(_resolution(row, "unchanged", matched_eid, mentions=ends))
            continue
        if matched_eid:
            ep = _edge_payload(row, seid, teid)
            # The matched edge keeps its spelling: a case variant is the same edge, not a retype.
            ep["edgeType"] = (edge_type_of.get(matched_eid)
                              or (current.get(matched_eid) or {}).get("edgeType") or etype)
            cur = after.get(matched_eid) or current.get(matched_eid) or {}
            ep, unclear = _settle_dates(ep, cur)
            if unclear:
                resolutions.append(_resolution(row, "invalid", matched_eid, code="ambiguous_date",
                                               reasons=[_unclear_dates(unclear, ep.get("properties") or {})],
                                               mentions=ends))
                continue
            base, arrived = _stale(row, matched_eid, hash_of, bases), False
            if base is None:                              # a promotion's, changed here too
                base = _arrived(row, matched_eid, hash_of, bases)
                arrived = base is not None
            if base is not None:                          # changed since it was exported
                ep, clashes = _rebase(ep, base, cur)
                if clashes:
                    resolutions.append(_resolution(row, "invalid", matched_eid, reasons=[
                        _named_already(first, "edge") if first is not None
                        else (_changed_both if arrived else _changed_since)(clashes)],
                        code="named_already" if first is not None else "changed_since_export",
                        mentions=ends))
                    continue
            changed = _changed_fields(ep, cur)
            if changed and first is not None:             # a second row, saying otherwise
                resolutions.append(_resolution(row, "invalid", matched_eid, code="named_already",
                                               reasons=[_named_already(first, "edge")], mentions=ends))
                continue
            # The copies of its edge besides the one it matched, when it is the first row to name
            # that edge and names it by its ends: an add/update leaves them, a replace deletes them.
            spare = (len(copies.get(key, set()) - {matched_eid} - gone)
                     if up is None and own is None and first is None else 0)
            seen.setdefault(matched_eid, row.get("_row_index"))
            if up is not None:
                placed.setdefault(child, (row.get("_row_index"), parent, key[2]))
            if not changed and not moving:
                resolutions.append(_resolution(row, "unchanged", matched_eid, mentions=ends,
                                               copies=spare))
                continue
            if changed:
                after[matched_eid] = apply_patch(cur, changed)
                ops.append({"op": "update", "entity_kind": "edge", "entity_id": matched_eid,
                            "payload": changed})
            if moving:                                    # its link stays; its other links go
                ops.append(_move_op(child, parent, ep["edgeType"], matched_eid))
            resolutions.append(_resolution(row, "move" if moving else "update", matched_eid,
                                           mentions=ends, unlinked=len(moving), copies=spare))
            if changed and base is None and _unshared(row, matched_eid, hash_of, bases):
                resolutions[-1]["unshared"] = True
        else:
            # A urn:uuid entity_id no entity of the graph holds is the edge's own id (an export's,
            # from another environment): kept, as a node keeps its own, so an edge has one id from
            # one environment to the next. Any other new edge's id is derived from its ends.
            given = uuid_urn(key_value(named)) if named and not (strict or prop) else None
            kept = (given if given and edge_taken is not None and given not in edge_taken
                    and given not in node_eids and given not in after else None)
            eid = kept or (derive_edge(seid, teid, etype) if derive_edge is not None else mint_id())
            edge_to_eid[key] = eid
            edge_type_of[eid] = etype
            ep = _no_deletes(_edge_payload(row, seid, teid))
            ep["edgeType"] = etype
            seen[eid], after[eid] = row.get("_row_index"), ep
            if up is not None:
                placed.setdefault(child, (row.get("_row_index"), parent, key[2]))
            if moving:
                ops.append(_move_op(child, parent, etype, eid, ep))
                resolutions.append(_resolution(row, "move", eid, mentions=ends, unlinked=len(moving)))
            else:
                ops.append({"op": "create", "entity_kind": "edge", "entity_id": eid, "payload": ep})
                resolutions.append(_resolution(row, "create", eid, mentions=ends))

    return ops, resolutions


def _etype_key(edge_type) -> str:
    """An edge type as edge identity compares it: case-insensitively (as the integrity gate does)."""
    return str(edge_type or "").upper()


def _move_op(child: str, parent: str, etype: str, edge_id: str,
             ep: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """The ``move`` op that puts ``child`` in ``parent`` by ``etype`` and nowhere else, as "Move to"
    makes one (:meth:`GraphVersioningService._expand_moves`): the child's other containment links
    go; its link ``edge_id`` is kept — or made, with what ``ep`` (its row's payload) gives."""
    payload: Dict[str, Any] = {"parentEntityId": parent, "edgeType": etype, "edgeId": edge_id}
    payload.update({k: ep[k] for k in ("properties", "confidence") if ep and k in ep})
    return {"op": "move", "entity_kind": "node", "entity_id": child, "payload": payload}


def _named(eid, names, qname, node_eids, urn_to_eid, qname_to_eid, created_from,
           qname_from, by_key=None) -> Tuple[str | None, Optional[Tuple[str, str]], str | None]:
    """The entity a row (or an edge end) names: by ``eid`` (an entity's, or the file's own id of a
    node this job matched or created), then the ``names`` it points at its node by
    (:func:`pointers`: its urn, its identifier value), then a field its type matches imports by
    (``by_key``), then — only when it points by no name — ``qname``. ``(entity_id | None, None,
    by)``, or ``(None, (code, reason), None)`` when its names point at two entities, or its
    qualifiedName or key value is carried by several, or by a node this batch created from another
    of the file's entity ids. ``by`` says how it matched."""
    if eid and eid in node_eids:
        return eid, None, "entity_id"
    if eid and eid in created_from:
        return created_from[eid], None, "entity_id"
    hits = {urn_to_eid[n] for n in names if n in urn_to_eid}
    if len(hits) > 1:
        return None, ("two_entities", "its urn and its identifier value name two different "
                      "entities — give it one of them"), None
    if hits:
        return next(iter(hits)), None, "urn"
    if by_key is not None:
        hit, why = by_key()
        if hit or why:
            return hit, ("duplicate_value", why) if why else None, "key" if hit else None
    if names:
        return None, None, None             # names that match nothing: a new entity
    if qname and qname in qname_to_eid:
        if qname_to_eid[qname] is None:
            return None, ("duplicate_value", f"qualifiedName '{qname}' matches more than one "
                          "entity — give the row a urn or an entity_id"), None
        if eid and qname_from.get(qname) not in (None, eid):
            return None, ("duplicate_value", f"qualifiedName '{qname}' is carried by more than one "
                          "item in this file — give the rows a urn"), None
        return qname_to_eid[qname], None, "qualifiedName"
    return None, None, None


def _resolve_endpoint(row, which, node_eids, qname_to_eid, urn_to_eid, created_from,
                      qname_from, keys=None, identity_prop=None, strict: bool = False,
                      prop: Optional[str] = None, dupes=None, urn_hits=None,
                      fallback: bool = False, refused=None) -> Tuple[str | None, Optional[Tuple[str, str]]]:
    """An edge end: by its entity_id, urn or qualifiedName, or by a property of its node
    (``source.<field>``): the identifier property, read as the urn, or a field its type matches by.
    ``strict`` (``identifier=urn``): by its entity_id or its urn only. ``prop``
    (``identifier=prop.<name>``): by its entity_id or ``source.<name>`` only — or by the value
    in ``source_entity_id``, when that names no node of the graph or of this job, nor a node row of
    the file that was refused (``refused``: its end is that row's, ``end_refused``); with
    ``fallback`` (``prop.<name>,urn``), an end that doesn't carry ``source.<name>`` by its
    ``sourceUrn`` (``urn_hits``), and one whose value names no node yet by its urn too — which must
    agree with its value when both name a node."""
    if prop:
        value = key_value((row.get(f"{which}Keys") or {}).get(prop))
        fid = key_value(row.get(f"{which}_entity_id"))
        if (not value and fid and fid not in node_eids and fid not in created_from
                and fid not in (refused or {})):
            value = fid                              # the end named by its value, as its entity_id
        by_urn = _urn_hit(urn_hits or {}, row.get(f"{which}Urn")) if fallback else None
        if value and value in (dupes or {}):
            if by_urn in dupes[value]:                    # its urn says which of them
                return by_urn, None
            return None, ("duplicate_value", f"{which}.{prop} '{value}' is held by "
                          f"{len(dupes[value])} nodes: make it unique to one")
        if fallback and not value:
            eid, why, _by = _named(row.get(f"{which}_entity_id"), pointers(row.get(f"{which}Urn")),
                                   None, node_eids, urn_hits or {}, qname_to_eid, created_from,
                                   qname_from)
            return eid, why
        eid, why, _by = _named(row.get(f"{which}_entity_id"), [value] if value else [], None,
                               node_eids, urn_to_eid, qname_to_eid, created_from, qname_from)
        if by_urn and not why:
            if not eid:                                   # its value names no node yet: its urn does
                return by_urn, None
            if by_urn != eid:
                return None, ("two_entities", f"its {which}.{prop} and its {which}Urn name two "
                              "different nodes — give it one of them")
        return eid, why
    named = {} if strict else dict(row.get(f"{which}Keys") or {})
    ident = named.pop(identity_prop, None) if identity_prop else None
    by_key = (lambda: keys.end(named)) if keys and named else None
    eid, why, _by = _named(row.get(f"{which}_entity_id"), pointers(row.get(f"{which}Urn"), ident),
                           None if strict else row.get(f"{which}QualifiedName"), node_eids,
                           urn_to_eid, qname_to_eid, created_from, qname_from, by_key)
    return eid, why
