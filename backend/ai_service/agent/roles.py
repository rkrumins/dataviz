"""What part a connection, a property or an entity plays — in any graph.

A data lake calls its definitions ``glossaryTerm`` linked by ``DEFINED_BY``; a
process map calls them ``Policy`` linked by ``GOVERNED_BY``; a revenue model
keeps a ``formula`` on each ``Metric``. The answers a business person needs —
what something means, who owns it, how it is checked, when it runs, how it is
calculated — read the same parts under different names. This module names the
parts once, from the semantic layer's classes and from the words in ids,
names and property keys, so no answer depends on a type being called
anything in particular. A part nothing names stays what the graph calls it.
"""
from __future__ import annotations

import re
from typing import Any, Iterable, Optional

#: Keys that say when something runs.
SCHEDULE_KEYS = re.compile(r"schedule|cron|interval|frequency|trigger", re.I)
#: Keys on an edge that record what it does to the data.
TRANSFORM_KEYS = re.compile(r"transform|expression|logic|sql|mapping|formula|rule|derivation", re.I)
#: Keys that commonly hold an owner, before the catalogue is asked.
OWNER_KEYS = ("owner", "owners", "data_owner", "dataOwner", "steward", "data_steward",
              "owner_email", "ownerEmail", "team", "owning_team", "contact")
#: Tags and values that mark an asset as one people rely on.
CRITICAL = re.compile(r"certified|critical|gold|tier ?[01]|sla|regulated|gdpr", re.I)

#: Bookkeeping every catalogue adds; never a fact about the thing itself.
SYSTEM_KEYS = frozenset({"urn", "id", "displayname", "qualifiedname", "layerassignment", "childcount",
                         "searchabletext", "searchabletextlower", "name", "tags", "description"})
#: When the catalogue last read the entity — not when its data changed.
CATALOGUE_SYNC_KEYS = frozenset({"lastsyncedat", "last_synced_at", "syncedat", "ingestedat"})


def snake(key: Any) -> str:
    """``transformLogic`` → ``transform_logic``; ``SLA-minutes`` → ``sla_minutes``."""
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", str(key or ""))
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def _words(*patterns: str) -> re.Pattern:
    return re.compile(r"(^|_)(" + "|".join(patterns) + r")(_|$)")


# ── Properties ──────────────────────────────────────────────────────────

#: (role, pattern over the snake-cased key), first match wins.
PROPERTY_ROLES: tuple[tuple[str, re.Pattern], ...] = (
    ("description", _words("description", "summary", "purpose", "notes?", "comment")),
    ("meaning", _words("definition", "meaning", "glossary", "business_definition", "business_meaning",
                       "synonyms?")),
    ("owner", _words(r"owners?", "steward", "responsible", "accountable", "assignee", "team",
                     "owning_team", "contact", "approver")),
    ("belongs_to", _words(r"domains?", "data_domain", "business_domain", "subject_area", "business_area",
                          r"areas?", "department", "business_unit", "division", "line_of_business", "lob",
                          "portfolio", "org_unit")),
    ("schedule", _words("schedule", r"schedule_\w+", "cron", "interval", "frequency", "trigger",
                        "run_after", "cadence")),
    ("timebound", _words("sla", r"sla_\w+", "deadline", "duration", r"\w*_hours", r"\w*_minutes",
                         r"\w*_days", "lead_time", "cycle_time", "turnaround", "retention", "timeout",
                         "latency", "due", "target_time", "max_age")),
    ("check", _words(r"tests?", r"test_\w+", r"checks?", r"assert\w*", r"expectations?", "quality",
                     "severity", "validation", r"monitors?")),
    ("logic", _words(r"transform\w*", "expression", "logic", "sql", "mapping", "formula", r"rules?",
                     "derivation", "calculation", "calc", "aggregation", r"conditions?", "criteria",
                     "computed_as", "query")),
    ("status", _words("status", "state", "stage", "lifecycle", "health", "result")),
    ("updated", _words("updated", "modified", "refreshed", "last_run", "as_of", "last_updated",
                       r"updated_\w+", r"modified_\w+")),
    ("audience", _words("distribution", "recipients", "audience", "subscribers", "consumers")),
    ("measure", _words("amount", "revenue", "cost", "price", "value", "margin", "rate", "score",
                       "total", "volume")),
)


#: A semantic layer field's kind of value, when neither its key nor its name says more.
_FIELD_TYPE_ROLES = {"user": "owner", "status": "status", "progress": "measure"}


def property_role(key: Any, field: Optional[dict] = None) -> Optional[str]:
    """The part a property plays, or None when nothing says. Its key is read
    first, then — when the semantic layer declares it (*field*: its ``name``
    and ``type``) — the name people see and the kind of value it holds, so a
    field keyed ``attr_7`` but named "Data steward" is an owner."""
    k = snake(key)
    if not k or k.replace("_", "") in SYSTEM_KEYS - {"description"}:
        return None
    if k.replace("_", "") in CATALOGUE_SYNC_KEYS or k in CATALOGUE_SYNC_KEYS:
        return "synced"
    for text in (k, snake((field or {}).get("name"))):
        for role, pattern in PROPERTY_ROLES:
            if text and pattern.search(text):
                return role
    return _FIELD_TYPE_ROLES.get(str((field or {}).get("type") or "").lower())


def label(key: Any, fields: Optional[dict] = None) -> str:
    """What people call a property: its semantic layer field's name, else its key."""
    return str(((fields or {}).get(str(key)) or {}).get("name") or key)


def properties_by_role(props: Optional[dict], fields: Optional[dict] = None) -> dict[str, list[tuple[str, Any]]]:
    """An entity's set properties, grouped by the part they play; the rest
    under ``other``. *fields*: the semantic layer's fields by key."""
    out: dict[str, list[tuple[str, Any]]] = {}
    for key, value in (props or {}).items():
        if value in (None, "", [], {}):
            continue
        if snake(key).replace("_", "") in SYSTEM_KEYS:
            continue
        role = property_role(key, (fields or {}).get(str(key)))
        out.setdefault(role or "other", []).append((str(key), value))
    return out


def display_value(value: Any, limit: int = 300) -> str:
    if isinstance(value, (list, tuple)):
        text = ", ".join(str(v) for v in value[:8])
    else:
        text = str(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"


# ── Connections ─────────────────────────────────────────────────────────

#: (role, pattern over the link's id, name, description and the types it
#: joins), first match wins. Anything else stays "linked".
LINK_ROLES: tuple[tuple[str, re.Pattern], ...] = (
    ("owned_by", re.compile(r"\bown|steward|responsib|accountab|\bassign|managed by|maintain|perform|"
                            r"handled by|done by|carried out", re.I)),
    ("checked_by", re.compile(r"\btest|\bcheck|quality|\bassert|expectation|validat|monitor", re.I)),
    ("meaning", re.compile(r"defin|glossar|\bterms?\b|concept|polic|semantic|meaning|govern", re.I)),
    ("classified_as", re.compile(r"\btag|classif|\blabel|categor", re.I)),
    ("belongs_to", re.compile(r"belong|domain|\barea\b|department|business unit|division|part of|member", re.I)),
    ("uses", re.compile(r"\buses?\b|runs (on|in)|hosted|\bsystems?\b|platform|\btools?\b", re.I)),
)

ROLE_LABELS = {
    "meaning": "What it means", "belongs_to": "Belongs to", "owned_by": "Owned by",
    "classified_as": "Classified as", "checked_by": "Checked by", "uses": "Uses", "linked": "Linked to",
}


def link_role(rel: dict, type_names: Optional[dict[str, str]] = None) -> str:
    """The part a non-hierarchy, non-flow connection plays: read from its own
    id and name first, then from its description and the types it joins — a
    ``BELONGS_TO`` from a glossary term is belonging, not meaning."""
    names = type_names or {}
    ends = [names.get(t, t) for t in [*(rel.get("from") or []), *(rel.get("to") or [])]]
    for parts in ((rel.get("id"), rel.get("name")), (rel.get("description"), *ends)):
        text = snake(" ".join(str(x) for x in parts if x)).replace("_", " ")
        for role, pattern in LINK_ROLES:
            if pattern.search(text):
                return role
    return "linked"


def relationship_class(rel: dict) -> str:
    """``inside`` (hierarchy), ``flow`` (lineage, next step, hand-off) or ``link``."""
    cls = rel.get("class")
    return "inside" if cls == "containment" else "flow" if cls == "lineage" else "link"


_AGAINST_FLOW = re.compile(r"\b(consum\w*|reads?|uses|depends? on|subscribes?( to)?)\b", re.I)


def backwards_flow(schema: Optional[dict]) -> list[dict]:
    """Flow relationships that point from the reader to what it reads: named
    so ("a dashboard consumes a table"), and with readers that take part in no
    other flow. What they carry moves the other way, so their readers sit
    where flow begins, not where it ends. Named so but pointing the way
    things move (a column "consumes" into a job that feeds a table) is not."""
    flows = [r for r in (schema or {}).get("relationshipTypes") or [] if relationship_class(r) == "flow"]
    out = []
    for rel in flows:
        if not _AGAINST_FLOW.search(f"{rel.get('id') or ''} {rel.get('name') or ''}".replace("_", " ")):
            continue
        elsewhere = {t for other in flows if other is not rel
                     for t in [*(other.get("from") or []), *(other.get("to") or [])]}
        if any(t not in elsewhere for t in rel.get("from") or []):
            out.append(rel)
    return out


# ── Entities ────────────────────────────────────────────────────────────

_CHECK_WORDS = re.compile(r"(^|_)(tests?|checks?|assert\w*|expectations?|quality|validation|monitors?|dq)(_|$)")


def is_check(node: Optional[dict], kind: Any = None) -> bool:
    """Whether an entity is a check on something: its type (or *kind*, what
    a generic graph's type property says it is) says so, or its properties
    record what a check records."""
    if not isinstance(node, dict):
        return False
    for t in (node.get("entityType") or node.get("type"), kind):
        if t and _CHECK_WORDS.search(snake(t)):
            return True
    keys = (node.get("properties") or {}).keys()
    return any(property_role(k) == "check" for k in keys)


def is_critical(node: Optional[dict]) -> bool:
    if not isinstance(node, dict):
        return False
    return any(CRITICAL.search(str(t)) for t in node.get("tags") or [])


# ── A graph's parts, from its grounding ─────────────────────────────────


def graph_roles(g) -> dict:
    """What this graph records, by part: the links its semantic layer
    declares (with their counts) and the properties its entities carry."""
    schema = g.schema or {}
    type_names = {str(t.get("id")): str(t.get("name") or t.get("id")) for t in schema.get("entityTypes") or []}
    counts = {k.lower(): v for k, v in g.edge_counts().items()}
    links = []
    for rel in schema.get("relationshipTypes") or []:
        if relationship_class(rel) != "link":
            continue
        links.append({"id": rel.get("id"), "name": rel.get("name") or rel.get("id"),
                      "role": link_role(rel, type_names),
                      "from": [type_names.get(t, t) for t in rel.get("from") or []],
                      "to": [type_names.get(t, t) for t in rel.get("to") or []],
                      "count": counts.get(str(rel.get("id") or "").lower())})
    props: dict[str, list[dict]] = {}
    fields = g.fields()
    for p in g.properties():
        role = property_role(p.get("key"), fields.get(str(p.get("key"))))
        if role and role not in ("description", "synced"):
            props.setdefault(role, []).append({"key": p.get("key"), "count": int(p.get("count") or 0)})
    return {"links": links, "properties": props}


def records(g) -> dict:
    """Which business parts this graph can answer about — ``owners``,
    ``checks``, ``logic``, ``timing``, ``meaning`` — each True, False, or
    None when the catalogue is incomplete and absence proves nothing."""
    if not g.catalog:
        return {}
    parts = graph_roles(g)
    link_roles = {l["role"] for l in parts["links"] if l.get("count") != 0}
    prop_roles = set(parts["properties"])
    known = bool(g.catalog_complete)

    def has(*, links: Iterable[str] = (), props: Iterable[str] = ()) -> Optional[bool]:
        found = bool(link_roles & set(links)) or bool(prop_roles & set(props))
        return True if found else (False if known else None)

    check_types = any(is_check({"entityType": t}) for t in
                      [*g.type_counts(), *(str(v.get("value")) for v in g.display_types())])
    return {
        "owners": has(links=("owned_by",), props=("owner",)),
        "checks": True if check_types else has(links=("checked_by",), props=("check",)),
        "logic": has(props=("logic",)),
        "timing": has(props=("schedule", "timebound")),
        "meaning": has(links=("meaning",), props=("meaning",)),
    }


_RECORD_WORDS = (("owners", "who owns anything"), ("checks", "quality checks"),
                 ("logic", "how values are calculated"))


def not_recorded(g) -> list[str]:
    """The business parts this graph certainly does not record, in words."""
    rec = records(g)
    return [words for key, words in _RECORD_WORDS if rec.get(key) is False]


def for_model(g) -> dict:
    """What this graph records, compactly: the links by part and the
    property keys by part, so the model knows which questions it can answer."""
    parts = graph_roles(g)
    out: dict[str, list[str]] = {}
    for link in parts["links"]:
        ends = f"{'/'.join(link['from'][:2]) or '?'} → {'/'.join(link['to'][:2]) or '?'}"
        count = f" ({link['count']:,})" if isinstance(link.get("count"), int) else ""
        out.setdefault(link["role"], []).append(f"{link['id']}: {ends}{count}")
    for role, keys in parts["properties"].items():
        out.setdefault(role, []).extend(
            f"property {k['key']} ({k['count']:,})" for k in sorted(keys, key=lambda k: -k["count"])[:4])
    missing = not_recorded(g)
    if missing:
        out["notRecorded"] = missing
    return out
