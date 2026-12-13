"""The questions a business person asks, answered on any graph.

* :func:`explain_view` — *what am I looking at?* What the view is for, how
  things move through it stage by stage, where it begins and what it
  produces, its busiest points, what describes it, and how much of it is
  documented, owned, checked and timed.
* :func:`profile_entity` — *tell me about X / can I trust X?* What it means,
  who owns it, where it comes from and what uses it, when it runs, what
  checks it, and — said plainly — what is not recorded.
* :func:`explain_derivation` — *how is X calculated?* The steps from where it
  starts to X, each with the logic recorded on it, and its definition.
* :func:`find_assets` — *where do I find X?* Matches by name, description or
  a linked term, the ends of the flow (what people use) first, each with why
  it matched.

None of them knows what a type is called. A graph's parts — what means,
owns, checks, times or calculates — come from :mod:`roles`, which reads the
semantic layer's classes and the words in names and keys, so a process map's
``Policy`` linked by ``GOVERNED_BY`` is read as a data lake's glossary term
linked by ``DEFINED_BY``. Nothing is inferred that the graph does not
record; what it does not record is said.
"""
from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from typing import Any, Optional

from ..platform_client import PlatformError
from . import grounding as G
from . import impact
from . import predicates as P
from . import roles
from .events import new_id
from .tools import ToolContext, ToolFailed, ensure_searchable, entity, search_block

logger = logging.getLogger(__name__)

_LINK_TYPES_MAX = 6
_LINKED_PAGE = 25
_PROFILE_BUDGET = 500
_PROFILE_DEPTH = 6
_DERIVATION_DEPTH = 10
_CHAIN_STEPS = 12
_BUSY_THRESHOLDS = (5, 10, 20, 50, 100)
#: The most things feeding an entity whose checks a profile looks for.
_NEAR_MAX = 128


# ── Shared reading ──────────────────────────────────────────────────────


def _type_names(g) -> dict[str, str]:
    return {str(t.get("id")): str(t.get("name") or t.get("id")) for t in g.entity_types}


def _link_types(g) -> list[dict]:
    """The graph's link relationships (neither hierarchy nor flow), with their
    part, those with most edges first; ones the graph has none of left out."""
    counts = {k.lower(): v for k, v in g.edge_counts().items()}
    names = _type_names(g)
    out = []
    for rel in (g.schema or {}).get("relationshipTypes") or []:
        if roles.relationship_class(rel) != "link":
            continue
        count = counts.get(str(rel.get("id") or "").lower())
        if count == 0:
            continue
        out.append({"id": rel.get("id"), "name": rel.get("name") or rel.get("id"),
                    "role": roles.link_role(rel, names), "count": count,
                    "from": list(rel.get("from") or []), "to": list(rel.get("to") or [])})
    out.sort(key=lambda r: -(r["count"] or 0))
    return out[:_LINK_TYPES_MAX]


def _or(*children: Optional[dict]) -> Optional[dict]:
    """Any of *children*, or None when there are none."""
    parts = [c for c in children if c]
    return P.any_of(*parts) if parts else None


def _not(child: dict) -> dict:
    return {"kind": "group", "op": "not", "children": [child]}


def _describe(node: dict) -> Optional[str]:
    summary = G.entity_summary(node) or {}
    text = summary.get("description")
    return roles.display_value(text, 400) if text else None


def _props(node: Optional[dict]) -> dict:
    return dict((node or {}).get("properties") or {})


def _ent(node: dict, hops: Optional[int] = None, g=None) -> dict:
    out = entity(node, g=g)
    if hops is not None:
        out["hops"] = hops
    return out


async def _search(ctx: ToolContext, predicate: dict, *, scope_mode: str, size: int,
                  by_type: bool = False) -> dict:
    target = ctx.target
    query: dict[str, Any] = {
        "predicate": P.validate(predicate), "scope": target.scope(scope_mode),
        "options": {"results": "both", "pageSize": size, "includeAncestorPath": True,
                    "softDeadlineMs": 20000,
                    "aggregations": [{"by": "entityType", "maxBuckets": 8, "sampleHitsPerBucket": 0}]
                    if by_type else []},
    }
    return await ctx.client.search(target.workspace_id, target.data_source_id, query)


def _link_for(links: list[dict], hit_type: Any, anchor_type: Any = None) -> tuple[dict, bool]:
    """The link that joins an entity of *hit_type* to the anchor, and whether
    it points from the hit to the anchor (the hit is not the anchor's term,
    owner or domain — the anchor is the hit's)."""
    for reverse in (False, True):
        for link in links:
            a, b = (link["to"], link["from"]) if reverse else (link["from"], link["to"])
            if hit_type in b and (anchor_type is None or anchor_type in a):
                return link, reverse
    return links[0], False


async def _linked(ctx: ToolContext, urn: str, *, anchor_type: Any = None, parent: Optional[dict] = None,
                  inside: bool = True) -> list[dict]:
    """What the graph links to *urn* — and to its container (*parent*) and to
    what is inside it — by link relationship: its part, the relationship's
    name, the entity, and ``via`` where the link attaches (``on``, ``parent``
    or ``inside``). A link pointing at *urn* from what it describes is
    ``reverse``. One search per place, over every link relationship."""
    g = ctx.grounding
    links = _link_types(g)
    if not links:
        return []
    ids = [link["id"] for link in links]
    places = [("on", P.is_urns([urn]), anchor_type)]
    if parent and parent.get("urn"):
        places.append(("parent", P.is_urns([parent["urn"]]), parent.get("entityType")))
    if inside:
        places.append(("inside", {"kind": "descendantOf", "urns": [urn], "maxDepth": 2}, None))

    async def one(via: str, where: dict, anchor: Any) -> list[dict]:
        predicate = {"kind": "related", "axis": "neighbor", "edgeTypes": ids, "where": where}
        try:
            page = await _search(ctx, predicate, scope_mode="data_source", size=_LINKED_PAGE)
        except (PlatformError, ToolFailed) as exc:
            logger.info("linked read (%s) failed: %s", via, exc)
            return []
        out = []
        for hit in page.get("hits") or []:
            node = hit.get("node") or {}
            if node.get("urn") in (urn, (parent or {}).get("urn")) or any(
                    a.get("urn") == urn for a in hit.get("ancestorPath") or []):
                continue
            link, reverse = _link_for(links, node.get("entityType"), anchor)
            out.append({"role": link["role"], "relationship": link["name"], "reverse": reverse, "via": via,
                        "node": node, "entity": _ent(node, g=g), "description": _describe(node),
                        "check": roles.is_check(node)})
        return out

    rows = await asyncio.gather(*(one(*place) for place in places))
    seen, out = set(), []
    for row in (r for batch in rows for r in batch):
        if row["entity"]["urn"] not in seen:
            seen.add(row["entity"]["urn"])
            out.append(row)
    return out


def _check_predicate(g) -> Optional[dict]:
    """What makes an entity a check in this graph: a check's properties, or a
    type whose name says so. None when nothing does."""
    keys = [p["key"] for p in roles.graph_roles(g)["properties"].get("check", [])][:8]
    types = sorted(t for t in {**g.source_counts(), **g.type_counts()} if roles.is_check({"entityType": t}))
    return _or(*[{"kind": "hasProperty", "key": k} for k in keys],
               {"kind": "entityType", "op": "in", "values": types} if types else None)


def _flow_side(direction: str, check: Optional[dict], *, none: bool = False) -> dict:
    """Has (or, *none*, has no) flow on *direction*'s side, a check aside: a
    quality test pointing at a table makes it neither fed nor a dead end."""
    if not check:
        if none:
            return {"kind": "isRoot" if direction == "upstream" else "isLeaf"}
        return {"kind": "hasIncoming" if direction == "upstream" else "hasOutgoing"}
    out = {"kind": "related", "axis": direction, "where": _not(check)}
    return {**out, "quantifier": "none"} if none else out


def _starts(check: Optional[dict]) -> dict:
    """Where flow begins: fed by nothing, feeding something."""
    return P.all_of(_flow_side("upstream", check, none=True), _flow_side("downstream", check),
                    _not(check) if check else None)


def _ends(check: Optional[dict]) -> dict:
    """What flow produces: feeding nothing, fed by something."""
    return P.all_of(_flow_side("downstream", check, none=True), _flow_side("upstream", check),
                    _not(check) if check else None)


async def _checks_near(ctx: ToolContext, check: Optional[dict], where: Optional[dict]) -> list[dict]:
    """The checks connected (by any edge but the hierarchy's) to what *where* matches."""
    if not check or not where:
        return []
    predicate = P.all_of(check, {"kind": "related", "axis": "neighbor", "edgeClass": "links", "where": where})
    try:
        page = await _search(ctx, predicate, scope_mode="data_source", size=_LINKED_PAGE)
    except (PlatformError, ToolFailed) as exc:
        logger.info("checks read failed: %s", exc)
        return []
    return [h.get("node") or {} for h in page.get("hits") or []]


def _check_detail(node: dict) -> Optional[str]:
    parts = [roles.display_value(v, 60) for k, v in _props(node).items()
             if roles.property_role(k) in ("check", "status")]
    return " · ".join(parts[:3]) or None


def _scope_fields(target) -> dict:
    return {"workspaceId": target.workspace_id, "dataSourceId": target.data_source_id,
            "viewId": target.view_id}


async def _walk_or_none(ctx: ToolContext, urn: str, direction: str, depth: int, budget: int):
    try:
        return await impact.walk(ctx, urn, direction, depth, budget=budget)
    except PlatformError as exc:
        logger.info("walk %s from %s failed: %s", direction, urn, exc)
        return None


# ── What am I looking at? ───────────────────────────────────────────────


def _flow_types(g) -> set:
    """The types any flow relationship joins."""
    return {t for rel in (g.schema or {}).get("relationshipTypes") or []
            if roles.relationship_class(rel) == "flow" for t in [*(rel.get("from") or []), *(rel.get("to") or [])]}


def _flow_stages(g, starts: tuple = ()) -> list[dict]:
    """The view's types in the order things flow through them, from the
    semantic layer's flow relationships, with how many of each are here. A
    cycle (columns → jobs → columns) is broken at the types flow begins
    with (*starts*)."""
    present = {t: n for t, n in {**g.source_counts(), **g.type_counts()}.items() if n}
    in_view = g.type_counts()
    edges = set()
    for rel in (g.schema or {}).get("relationshipTypes") or []:
        if roles.relationship_class(rel) != "flow":
            continue
        for a in rel.get("from") or []:
            for b in rel.get("to") or []:
                if a != b and a in present and b in present:
                    edges.add((a, b))
    types = sorted({t for e in edges for t in e})
    if len(types) < 2:
        return []
    incoming = {t: {a for a, b in edges if b == t} for t in types}
    outgoing = {t: sum(1 for a, _ in edges if a == t) for t in types}
    level: dict[str, int] = {}
    remaining = set(types)
    # Each type one stage after the latest of what flows into it; a cycle is
    # broken at the type with the fewest unplaced inputs, then the one that feeds most.
    while remaining:
        ready = sorted(t for t in remaining if incoming[t] <= set(level))
        if not ready:
            ready = [min(remaining, key=lambda t: (len(incoming[t] - set(level)), t not in starts,
                                                   -outgoing[t], t))]
        for t in ready:
            level[t] = 1 + max((level[p] for p in incoming[t] if p in level), default=-1)
            remaining.discard(t)
    stages: dict[int, list[dict]] = defaultdict(list)
    for t in types:
        stages[level[t]].append({"type": t, "label": g.plural(t), "count": in_view.get(t) or present.get(t)})
    return [{"types": sorted(stages[i], key=lambda r: -(r["count"] or 0))} for i in sorted(stages)]


def _bucket_types(page: dict, g) -> list[dict]:
    rows = (page.get("aggregates") or [[]])[0] if page.get("aggregates") else []
    return [{"type": b.get("ancestorUrn") or b.get("ancestorDisplayName"),
             "label": g.type_label(b.get("ancestorUrn") or b.get("ancestorDisplayName") or ""),
             "count": b.get("matchCount")} for b in rows if isinstance(b, dict)]


async def explain_view(ctx: ToolContext, args: dict) -> Any:
    target = await ensure_searchable(ctx)
    g = ctx.grounding
    key = ("overview", ctx.user_id, target.view_only, target.view_id,
           (g.type_property or {}).get("key"))
    cached = G._cached(key)
    if cached is None:
        step = ctx.turn.step("Reading the view as a whole")
        cached = await _overview(ctx, target)
        G._store(key, cached)
        ctx.turn.finish_step(step, detail=f"{cached[0]['entities'] or 0:,} entities read")
    data, summary = cached
    ctx.turn.block("overview", data)
    ends = (data.get("ends") or {}).get("items") or []
    ctx.turn.add_followups([q for q in (
        f"Can I trust {ends[0]['name']}?" if ends else None,
        f"How is {ends[0]['name']} calculated?" if ends and roles.records(g).get("logic") else None,
        "Who owns what's here?" if roles.records(g).get("owners") else None,
        "Where do I find …" if not ends else None,
    ) if q][:3])
    return summary


async def _overview(ctx: ToolContext, target) -> tuple[dict, dict]:
    g = ctx.grounding
    rec = roles.records(g)
    parts = roles.graph_roles(g)
    owner_keys = g.owner_keys()
    timing_keys = [p["key"] for r in ("schedule", "timebound") for p in parts["properties"].get(r, [])]
    logic_keys = [p["key"] for p in parts["properties"].get("logic", [])]
    links = _link_types(g)
    owned_links = [l["id"] for l in links if l["role"] == "owned_by"]
    check_links = [l["id"] for l in links if l["role"] == "checked_by"]

    def has_any(keys: list[str]) -> Optional[dict]:
        return _or(*[{"kind": "hasProperty", "key": k} for k in keys[:8]])

    is_check = _check_predicate(g)
    has_flow = bool(g.lineage_edge_types)
    starts, ends = _starts(is_check), _ends(is_check)
    items = [{"id": "all", "predicate": {"kind": "all"}},
             {"id": "described", "predicate": {"kind": "hasProperty", "key": "description"}}]
    owned = _or(has_any(owner_keys),
                {"kind": "related", "axis": "neighbor", "edgeTypes": owned_links} if owned_links else None)
    if owned:
        items.append({"id": "owned", "predicate": owned})
    checked = _or(
        {"kind": "related", "axis": "neighbor", "where": is_check} if has_flow and is_check else None,
        {"kind": "related", "axis": "neighbor", "edgeTypes": check_links} if check_links else None)
    if checked:
        items.append({"id": "checked", "predicate": P.all_of(checked, _not(is_check) if is_check else None)})
    if is_check:
        items.append({"id": "checks", "predicate": is_check})
    if timing_keys:
        items.append({"id": "timed", "predicate": has_any(timing_keys)})
    if logic_keys:
        items.append({"id": "logic", "predicate": has_any(logic_keys)})
    if has_flow:
        for n in _BUSY_THRESHOLDS:
            items.append({"id": f"busy{n}", "predicate": {"kind": "degree", "direction": "both", "op": "gte",
                                                          "value": n}})
    items = [{**i, "predicate": P.validate(i["predicate"])} for i in items]

    async def counts() -> dict:
        try:
            return (await ctx.client.counts(target.workspace_id, target.data_source_id,
                                            target.scope("view"), items)).get("counts") or {}
        except PlatformError as exc:
            logger.info("overview counts failed: %s", exc)
            return {}

    async def page(predicate: dict) -> Optional[dict]:
        try:
            return await _search(ctx, predicate, scope_mode="view", size=8, by_type=True)
        except (PlatformError, ToolFailed) as exc:
            logger.info("overview search failed: %s", exc)
            return None

    if has_flow:
        counted, start_page, end_page = await asyncio.gather(counts(), page(starts), page(ends))
    else:
        counted, start_page, end_page = await counts(), None, None

    def n(rid: str) -> Optional[int]:
        row = counted.get(rid) or {}
        return row.get("count") if row.get("error") is None else None

    total = n("all") or (g.catalog or {}).get("entities") or 0
    busy_items: list[dict] = []
    if has_flow:
        chosen = None
        for threshold in _BUSY_THRESHOLDS:
            c = n(f"busy{threshold}") or 0
            if c >= 1:
                chosen = threshold
            if 1 <= c <= 8:
                break
        if chosen:
            busy_page = await page({"kind": "degree", "direction": "both", "op": "gte", "value": chosen})
            busy_items = [_ent(h.get("node") or {}, g=g) for h in (busy_page or {}).get("hits") or []][:8]

    def side(p: Optional[dict]) -> Optional[dict]:
        if not p:
            return None
        return {"total": p.get("totalCount"), "byType": _bucket_types(p, g),
                "items": [_ent(h.get("node") or {}, g=g) | {"path": [a.get("displayName") for a in
                                                                    h.get("ancestorPath") or []]}
                          for h in p.get("hits") or []][:8]}

    describes = []
    for link in parts["links"]:
        describes.append({"role": link["role"], "label": roles.ROLE_LABELS.get(link["role"], "Linked to"),
                          "relationship": link["name"], "from": link["from"], "to": link["to"],
                          "count": link.get("count")})
    coverage = [{"key": "described", "label": "Have a description", "count": n("described"), "of": total}]
    if any(i["id"] == "owned" for i in items):
        coverage.append({"key": "owned", "label": "Have an owner", "count": n("owned"), "of": total})
    if any(i["id"] == "checked" for i in items):
        coverage.append({"key": "checked", "label": "Are checked", "count": n("checked"), "of": total,
                         "note": f"{n('checks') or 0:,} checks"})
    if timing_keys:
        coverage.append({"key": "timed", "label": "Record a schedule or time limit", "count": n("timed"),
                         "of": total})
    if logic_keys:
        coverage.append({"key": "logic", "label": "Record how they're calculated", "count": n("logic"),
                         "of": total})

    gaps = []
    described = n("described")
    if total and described is not None and described < total / 2:
        gaps.append(f"Only {described:,} of {total:,} have a description.")
    for row in coverage:
        if row["key"] in ("owned", "checked") and row["count"] == 0:
            gaps.append({"owned": "Nothing here records an owner.",
                         "checked": "Nothing here is checked."}[row["key"]])
    for words in roles.not_recorded(g):
        gaps.append(f"Nothing here records {words}.")
    if not has_flow:
        gaps.append("No connection is recorded as flow, so what feeds what can't be followed here.")

    about = {k: v for k, v in {
        "name": (g.view or {}).get("name") or target.view_name, "description": (g.view or {}).get("description"),
        "workspace": (g.view or {}).get("workspace") or target.workspace_name,
        "dataSource": (g.view or {}).get("dataSource") or target.data_source_name,
        "semanticLayer": (g.semantic_layer or {}).get("name"),
    }.items() if v}
    from .brief import hierarchy_chains  # noqa: PLC0415 — brief imports nothing of this

    stages = _flow_stages(g, tuple(b["type"] for b in _bucket_types(start_page or {}, g))) if has_flow else []
    present = {**g.source_counts(), **{t: c for t, c in g.type_counts().items() if c}}
    data = {
        "about": about, "entities": total,
        "layers": [{"name": l.get("name"), "types": l.get("types")} for l in (g.view or {}).get("layers") or []][:12],
        "stages": stages,
        "hierarchy": hierarchy_chains(g.schema, present=present or None) if not stages else [],
        "starts": side(start_page), "ends": side(end_page), "busiest": busy_items,
        "describes": describes, "coverage": coverage, "gaps": gaps, "records": rec,
        **_scope_fields(target),
    }
    summary = {
        "view": {k: v for k, v in about.items() if k != "description"}, "description": about.get("description"),
        "entities": total,
        "flow": [" + ".join(f"{t['label']} ({t['count']})" for t in s["types"]) for s in stages] or None,
        "hierarchy": [" › ".join(c) for c in data["hierarchy"]] or None,
        "beginsWith": [i["name"] for i in (data["starts"] or {}).get("items") or []] or None,
        "produces": [f"{i['name']} ({i['type']})" for i in (data["ends"] or {}).get("items") or []] or None,
        "busiest": [i["name"] for i in busy_items] or None,
        "describedBy": [f"{d['label']}: {d['relationship']} ({d['count']})" for d in describes] or None,
        "coverage": [f"{c['label']}: {c['count']} of {c['of']}" for c in coverage],
        "gaps": gaps or None,
        "shownToPerson": "an overview card with all of this; explain what the view is for and how things "
                         "move through it in plain words, do not repeat the card",
    }
    return data, {k: v for k, v in summary.items() if v is not None}


# ── Tell me about X / can I trust X? ────────────────────────────────────


def _owner(node: dict, chain: list[dict], keys: list[str]) -> Optional[dict]:
    for i, current in enumerate([node, *chain][:6]):
        props = _props(current)
        for key in keys:
            value = props.get(key)
            if value not in (None, "", []):
                return {"owner": roles.display_value(value, 120), "property": key,
                        "on": None if i == 0 else impact._name(current)}
    return None


async def profile_entity(ctx: ToolContext, args: dict) -> Any:
    node = await impact._resolve_target(ctx, args)
    if node is None:
        return {"status": "waiting_for_person"}
    g, target = ctx.grounding, ctx.target
    urn, name, raw_type = node["urn"], impact._name(node), node.get("entityType")
    node["entityType"] = g.display_type(node)
    chain = node.get("_chain") or []
    step = ctx.turn.step(f"Reading everything recorded about {name}")
    # A glossary term or a role never flows: walking from it reads nothing.
    has_flow = bool(g.lineage_edge_types) and (raw_type in _flow_types(g) or not _flow_types(g))
    check = _check_predicate(g) if has_flow else None
    on_or_inside = P.any_of(P.is_urns([urn]), {"kind": "descendantOf", "urns": [urn], "maxDepth": 2})
    up, down, linked, checks_on_nodes = await asyncio.gather(
        _walk_or_none(ctx, urn, "upstream", _PROFILE_DEPTH, _PROFILE_BUDGET) if has_flow else _none(),
        _walk_or_none(ctx, urn, "downstream", _PROFILE_DEPTH, _PROFILE_BUDGET) if has_flow else _none(),
        _linked(ctx, urn, anchor_type=raw_type, parent=chain[0] if chain else None),
        _checks_near(ctx, check, on_or_inside),
    )
    # Checks on what feeds it, nearest first: on those things or what holds them.
    feeders: list[str] = []
    if up:
        for u in sorted(up.reached, key=lambda u: (up.hops.get(u, 99), u)):
            feeders += [u, up.parents.get(u)]
    feeders = [u for u in dict.fromkeys(feeders) if u and u not in up.inside][:_NEAR_MAX] if up else []
    checks_up_nodes = []
    for i in range(0, len(feeders), 64):
        checks_up_nodes += await _checks_near(ctx, check, P.is_urns(feeders[i:i + 64]))
    ctx.turn.finish_step(step, detail=f"{len(linked)} linked · "
                         f"{len(up.reached) if up else 0} upstream · {len(down.reached) if down else 0} downstream")
    rec = roles.records(g)
    summary = G.entity_summary(node) or {}
    by_role = roles.properties_by_role(summary.get("properties") or _props(node))

    # Meaning. A link pointing here is something this describes, not its meaning.
    forward = [r for r in linked if not r["reverse"]]
    referenced_by = [{"entity": r["entity"], "relationship": r["relationship"]}
                     for r in linked if r["reverse"]][:8]
    meaning = [{"entity": r["entity"], "relationship": r["relationship"], "description": r["description"],
                "via": r["via"]} for r in forward if r["role"] == "meaning"][:8]
    belongs = [{"entity": r["entity"], "relationship": r["relationship"], "via": r["via"]}
               for r in forward if r["role"] == "belongs_to" and r["via"] != "inside"][:6]
    classified = [r["entity"]["name"] for r in forward if r["role"] == "classified_as" and r["via"] == "on"][:10]
    other_links = [{"entity": r["entity"], "relationship": r["relationship"], "via": r["via"]}
                   for r in forward if r["role"] in ("uses", "linked") and r["via"] != "inside"][:8]
    tags = list(dict.fromkeys([*(summary.get("tags") or node.get("tags") or []), *classified]))[:16]

    # Ownership.
    owner_keys = g.owner_keys() or list(roles.OWNER_KEYS)
    owners = []
    found = _owner(node, chain, owner_keys)
    if found:
        owners.append(found)
    owners += [{"owner": r["entity"]["name"], "property": None, "relationship": r["relationship"],
                "on": impact._name(chain[0]) if r["via"] == "parent" else None}
               for r in forward if r["role"] == "owned_by" and r["via"] != "inside"][:4]

    # Flow, checks and timing.
    def flow_side(w, terminal=None) -> Optional[dict]:
        if w is None:
            return None
        ends = [u for u in w.ends(terminal) if not roles.is_check(w.nodes.get(u))]
        reached = [u for u in w.reached if not roles.is_check(w.nodes.get(u))]
        return {"total": len(reached), "exact": not w.truncated,
                "items": [_ent(w.nodes[u], w.hops.get(u), g=g) for u in ends[:6]]}

    upstream = flow_side(up)
    downstream = flow_side(down, g.terminal_types())
    def check_row(n: dict) -> dict:
        return {"entity": _ent(n, g=g), "detail": _check_detail(n), "description": _describe(n)}

    checks_on = {r["entity"]["urn"]: {"entity": r["entity"], "detail": _check_detail(r["node"]),
                                      "description": r["description"]}
                 for r in forward if r["role"] == "checked_by" and r["via"] != "parent"}
    checks_on.update({n["urn"]: check_row(n) for n in checks_on_nodes if n.get("urn") not in checks_on})
    checks_up = [check_row(n) for n in {n.get("urn"): n for n in checks_up_nodes}.values()
                 if n.get("urn") and n["urn"] not in checks_on]
    checks_on = list(checks_on.values())
    timing = []
    for key, value in by_role.get("schedule", []) + by_role.get("timebound", []):
        timing.append({"entity": None, "key": key, "value": roles.display_value(value, 80),
                       "human": impact.humanize_cron(str(value)) if roles.property_role(key) == "schedule" else None})
    if up:
        jobs = sorted((u for u in up.reached if u in up.nodes and not roles.is_check(up.nodes[u])
                       and any(roles.property_role(k) in ("schedule", "timebound") for k in _props(up.nodes[u]))),
                      key=lambda u: (up.hops.get(u, 99), u))
        for u in jobs[:3]:
            n = up.nodes[u]
            for key, value in _props(n).items():
                role = roles.property_role(key)
                if role in ("schedule", "timebound") and value not in (None, ""):
                    timing.append({"entity": _ent(n, up.hops.get(u), g=g), "key": key,
                                   "value": roles.display_value(value, 80),
                                   "human": impact.humanize_cron(str(value)) if role == "schedule" else None})

    facts = [{"key": k, "value": roles.display_value(v), "role": role}
             for role in ("measure", "status", "updated", "audience", "logic", "synced")
             for k, v in by_role.get(role, [])][:16]
    other = [{"key": k, "value": roles.display_value(v, 200)} for k, v in by_role.get("other", [])][:30]

    # Signals, each with its evidence.
    description = summary.get("description") or _describe(node)
    signals = [{"key": "documented", "label": "Documented",
                "state": "yes" if description else "no",
                "evidence": "Has a description." if description else "No description is recorded."}]
    # A glossary term or a policy is itself what defines; it is not undefined.
    is_definition = any(l["role"] == "meaning" and raw_type in l["to"] for l in _link_types(g))
    if meaning or (rec.get("meaning") and not is_definition):
        own = [m for m in meaning if m["via"] == "on"]
        signals.append({"key": "defined", "label": "Defined", "state": "yes" if own else "partly" if meaning else "no",
                        "evidence": f"{own[0]['relationship']} {own[0]['entity']['name']}." if own
                        else f"Not itself; {'what it holds' if meaning[0]['via'] == 'inside' else 'what holds it'} "
                             f"is linked to {meaning[0]['entity']['name']}." if meaning
                        else "No business definition is linked to it."})
    signals.append({"key": "owned", "label": "Owned",
                    "state": "yes" if owners else "no" if rec.get("owners") is not False else "unknown",
                    "evidence": (f"{owners[0]['owner']}" + (f", on {owners[0]['on']}" if owners[0].get("on") else ""))
                    if owners else "No owner is recorded." if rec.get("owners") is not False
                    else "Nothing in this graph records owners."})
    if checks_on or checks_up or (rec.get("checks") and has_flow):
        signals.append({"key": "checked", "label": "Checked",
                        "state": "yes" if checks_on else "partly" if checks_up else "no",
                        "evidence": f"{len(checks_on)} check{'s' if len(checks_on) != 1 else ''} on it" if checks_on
                        else f"No checks on it; {len(checks_up)} on what feeds it" if checks_up
                        else "No checks on it or on what feeds it."})
    if timing or (rec.get("timing") and has_flow):
        first = timing[0] if timing else None
        signals.append({"key": "timed", "label": "Scheduled", "state": "yes" if timing else "no",
                        "evidence": (f"{first['entity']['name'] + ' — ' if first.get('entity') else ''}"
                                     f"{first['human'] or first['key'] + ' ' + first['value']}") if first
                        else "No schedule or time limit is recorded on it or nearby."})
    if roles.is_critical(node):
        signals.append({"key": "certified", "label": "Certified or critical", "state": "yes",
                        "evidence": ", ".join(t for t in tags if roles.CRITICAL.search(str(t)))})
    if has_flow:
        known = bool((upstream or {}).get("total") or (downstream or {}).get("total"))
        signals.append({"key": "flow", "label": "Flow known", "state": "yes" if known else "no",
                        "evidence": f"{(upstream or {}).get('total', 0):,} before it, "
                                    f"{(downstream or {}).get('total', 0):,} after it" if known
                        else "Nothing is recorded as feeding it or using it."})
    missing = [s["evidence"] for s in signals if s["state"] == "no"]

    target_entity = {**_ent(node, g=g), "path": node.get("_path")}
    data = {
        "target": target_entity, "description": description,
        "meaning": meaning, "belongsTo": belongs, "tags": tags, "links": other_links,
        "referencedBy": referenced_by,
        "owners": owners, "upstream": upstream, "downstream": downstream,
        "checks": {"onIt": checks_on[:8], "upstream": len(checks_up), "upstreamItems": checks_up[:5]},
        "timing": timing[:6], "facts": facts, "properties": other,
        "signals": signals, "missing": missing,
        "trace": {"urn": urn} if has_flow else None, **_scope_fields(target),
    }
    ctx.turn.block("profile", data)
    if target.view_id and has_flow:
        ctx.turn.add_actions([{"id": new_id("act"), "kind": "open_trace", "label": "Open the trace",
                               "payload": {"viewId": target.view_id, "urn": urn, "direction": "downstream",
                                           "depth": 6}}])
    ctx.turn.add_followups([q for q in (
        f"How is {name} calculated?" if rec.get("logic") or any(f["role"] == "logic" for f in facts) else None,
        f"What breaks if {name} changes?" if has_flow else None,
        f"Where does {name} come from?" if has_flow and upstream and upstream["total"] else None,
    ) if q])
    return {
        "target": {k: v for k, v in target_entity.items() if k != "urn"}, "description": description,
        "meaning": [{"name": m["entity"]["name"], "description": m["description"],
                     **({"on": "what it holds" if m["via"] == "inside" else "what holds it"}
                        if m["via"] != "on" else {})} for m in meaning] or None,
        "referencedBy": [f"{r['entity']['name']} ({r['relationship']})" for r in referenced_by] or None,
        "belongsTo": [b["entity"]["name"] for b in belongs] or None, "tags": tags or None,
        "owners": [{"properties": {o.get("property") or o.get("relationship") or "owner": o["owner"]},
                    "on": o.get("on")} for o in owners] or None,
        "upstream": {"total": (upstream or {}).get("total"),
                     "sources": [i["name"] for i in (upstream or {}).get("items") or []]} if upstream else None,
        "downstream": {"total": (downstream or {}).get("total"),
                       "endsAt": [i["name"] for i in (downstream or {}).get("items") or []]} if downstream else None,
        "checks": {"onIt": [c["entity"]["name"] for c in checks_on], "upstream": len(checks_up)},
        "timing": [{"on": (t["entity"] or {}).get("name") or name, "properties": {t["key"]: t["value"]},
                    "human": t["human"]} for t in timing[:4]] or None,
        "properties": {f["key"]: f["value"] for f in facts} or None,
        "signals": {s["key"]: s["state"] for s in signals}, "notRecorded": missing or None,
        "shownToPerson": "a profile card with all of this; answer the question in two or three "
                         "sentences and say plainly what is not recorded",
    }


async def _none() -> None:
    return None


# ── How is X calculated? ────────────────────────────────────────────────


def _logic(node: Optional[dict]) -> list[dict]:
    return [{"key": k, "value": roles.display_value(v, 400)} for k, v in _props(node).items()
            if roles.property_role(k) == "logic" and v not in (None, "")]


async def explain_derivation(ctx: ToolContext, args: dict) -> Any:
    node = await impact._resolve_target(ctx, args)
    if node is None:
        return {"status": "waiting_for_person"}
    g, target = ctx.grounding, ctx.target
    urn, name, raw_type = node["urn"], impact._name(node), node.get("entityType")
    node["entityType"] = g.display_type(node)
    if not g.lineage_edge_types:
        raise ToolFailed("Nothing in this graph is recorded as flow, so how things are built from one "
                         "another can't be followed. Say so, and offer profile_entity instead.")
    step = ctx.turn.step(f"Following what {name} is built from")
    w, linked = await asyncio.gather(
        _walk_or_none(ctx, urn, "upstream", _DERIVATION_DEPTH, impact._NODE_BUDGET),
        _linked(ctx, urn, anchor_type=raw_type, inside=False),
    )
    basis, shown_on = node, None
    real = [u for u in (w.reached if w else ()) if not roles.is_check(w.nodes.get(u))]
    if not real:
        # A measure kept inside what shows it: follow what shows it.
        for container in (node.get("_chain") or [])[:3]:
            cw = await _walk_or_none(ctx, container["urn"], "upstream", _DERIVATION_DEPTH, impact._NODE_BUDGET)
            if cw and any(not roles.is_check(cw.nodes.get(u)) for u in cw.reached):
                w, basis, shown_on = cw, container, _ent(container, g=g)
                break
    ctx.turn.finish_step(step, detail=f"{len(w.reached) if w else 0} entities before it")

    paths = []
    if w:
        sources = [u for u in w.ends() if not roles.is_check(w.nodes.get(u))]
        candidates = []
        for source in sources[:12]:
            found = w.path(source)
            if not found:
                continue
            urns, edges = found
            steps = []
            for i, u in enumerate(urns):
                n = w.nodes.get(u) or (basis if u == basis.get("urn") else {"urn": u, "displayName": u})
                via = edges[i - 1] if i else None
                steps.append({
                    "entity": _ent(n, g=g), "description": _describe(n), "logic": _logic(n),
                    "via": {"type": via.get("edgeType"), "detail": impact._transform_detail(via)} if via else None,
                })
            if len(steps) > _CHAIN_STEPS:
                steps = steps[:2] + [{"gap": len(steps) - _CHAIN_STEPS}] + steps[-(_CHAIN_STEPS - 2):]
            informative = sum(1 for s in steps if s.get("logic") or (s.get("via") or {}).get("detail"))
            # A source the recorded logic names comes first: many inputs can feed one job.
            texts = " ".join([*(l["value"] for st in steps for l in st.get("logic") or []),
                              *((st.get("via") or {}).get("detail") or "" for st in steps)]).lower()
            named = impact._name(w.nodes.get(source) or {}).lower() in texts if texts else False
            candidates.append((informative + named, len(steps), steps))
        candidates.sort(key=lambda c: (-c[0], -c[1]))
        paths = [{"steps": c[2]} for c in candidates[:3]]
    formula = _logic(node) + ([] if basis is node else _logic(basis))
    definition = [{"entity": r["entity"], "description": r["description"], "relationship": r["relationship"]}
                  for r in linked if r["role"] == "meaning" and not r["reverse"]][:4]
    has_logic = bool(formula) or any(s.get("logic") or (s.get("via") or {}).get("detail")
                                     for p in paths for s in p["steps"])
    notes = []
    if shown_on:
        notes.append(f"{name} has no flow of its own; it is shown on {shown_on['name']}, so this is how "
                     f"{shown_on['name']} is built.")
    if not has_logic:
        notes.append(f"No calculation is recorded on {name} or on what it is built from; this shows what "
                     "it is built from.")
    if w and w.truncated:
        notes.append("The walk stopped before the very first sources; the steps shown are the nearest.")
    if not paths:
        notes.append(f"Nothing is recorded as feeding {name}.")
    data = {
        "target": {**_ent(node, g=g), "path": node.get("_path")}, "shownOn": shown_on,
        "definition": definition, "formula": formula, "paths": paths, "hasLogic": has_logic,
        "sources": [s["steps"][0]["entity"] for s in paths if s["steps"] and "entity" in s["steps"][0]],
        "notes": notes, "trace": {"urn": basis["urn"], "direction": "upstream", "depth": _DERIVATION_DEPTH}, **_scope_fields(target),
    }
    ctx.turn.block("derivation", data)
    if target.view_id:
        ctx.turn.add_actions([{"id": new_id("act"), "kind": "open_trace", "label": "Open the trace",
                               "payload": {"viewId": target.view_id, "urn": basis["urn"], "direction": "upstream",
                                           "depth": _DERIVATION_DEPTH}}])
    ctx.turn.add_followups([f"Can I trust {name}?", f"What breaks if {name} changes?"])

    def step_text(s: dict) -> dict:
        if "gap" in s:
            return {"skipped": s["gap"]}
        out: dict[str, Any] = {"name": s["entity"]["name"], "type": s["entity"]["type"]}
        if s.get("logic"):
            out["properties"] = {l["key"]: l["value"] for l in s["logic"]}
        if (s.get("via") or {}).get("detail"):
            out["via"] = {"properties": {"transform": s["via"]["detail"]}}
        return out

    return {
        "target": name, "shownOn": shown_on["name"] if shown_on else None,
        "definition": [{"name": d["entity"]["name"], "description": d["description"]} for d in definition] or None,
        "formula": {"properties": {f["key"]: f["value"] for f in formula}} if formula else None,
        "paths": [[step_text(s) for s in p["steps"]] for p in paths], "hasLogic": has_logic,
        "notes": notes or None,
        "shownToPerson": "a calculation card with each step and its logic; explain it in plain words, "
                         "the main path first, and say what is not recorded",
    }


# ── Where do I find X? ──────────────────────────────────────────────────


def _terms(args: dict) -> list[str]:
    raw = [args.get("what"), *(args.get("synonyms") or [])]
    out = []
    for t in raw:
        t = " ".join(str(t or "").split())[:80]
        if t and t.lower() not in {o.lower() for o in out}:
            out.append(t)
    return out[:6]


def _why(node: dict, terms: list[str]) -> str:
    name = str(node.get("displayName") or "").lower()
    description = str((G.entity_summary(node) or {}).get("description") or "").lower()
    for t in terms:
        if t.lower() in name:
            return f"Name matches “{t}”"
    for t in terms:
        if t.lower() in description:
            return f"Description mentions “{t}”"
    for t in terms:
        if any(t.lower() in str(tag).lower() for tag in node.get("tags") or []):
            return f"Tagged “{t}”"
    for t in terms:
        for key, value in _props(node).items():
            if isinstance(value, str) and t.lower() in value.lower():
                return f"Its {key} mentions “{t}”"
    return f"Linked to something named like “{terms[0]}”"


async def find_assets(ctx: ToolContext, args: dict) -> Any:
    target = await ensure_searchable(ctx)
    g = ctx.grounding
    terms = _terms(args)
    if not terms:
        raise ToolFailed("Say what to find (what), with a few synonyms.")
    link_ids = [l["id"] for l in _link_types(g) if l["role"] in ("meaning", "belongs_to", "classified_as")]
    children = [{"kind": "text", "value": t, "target": "any", "match": "substring"} for t in terms]
    if link_ids:
        children += [{"kind": "related", "axis": "neighbor", "edgeTypes": link_ids,
                      "where": {"kind": "text", "value": t, "target": "name", "match": "substring"}}
                     for t in terms]
    match = P.validate(P.any_of(*children[:24]))
    title = f"Where to find {terms[0]}"
    step = ctx.turn.step(f"Looking for {terms[0]}")
    ready_hits: list[dict] = []
    if g.lineage_edge_types:
        ends = _ends(_check_predicate(g))
        product = P.any_of(ends, {"kind": "related", "axis": "ancestor", "where": ends})
        try:
            ready_page = await _search(ctx, P.all_of(match, product), scope_mode="data_source", size=12)
            ready_hits = ready_page.get("hits") or []
        except (PlatformError, ToolFailed) as exc:
            logger.info("find_assets: ready search failed: %s", exc)
    data, summary, hits = await search_block(ctx, match, title=title, scope_mode="data_source", limit=25)
    ctx.turn.finish_step(step, detail=f"{data['total']:,} found")

    why_order = ("Name", "Description", "Tagged", "Linked", "Its")

    def rank(h: dict) -> tuple:
        node = h.get("node") or {}
        why = _why(node, terms)
        return (roles.is_check(node), not roles.is_critical(node),
                next((i for i, w in enumerate(why_order) if why.startswith(w)), 9),
                str(node.get("displayName") or ""))

    ready_urns = {(h.get("node") or {}).get("urn") for h in ready_hits}
    ordered = sorted(ready_hits, key=rank) + sorted((h for h in hits if (h.get("node") or {}).get("urn")
                                                     not in ready_urns), key=rank)
    items = []
    for h in ordered[:25]:
        node = h.get("node") or {}
        items.append({**entity(node, path=h.get("ancestorPath"), g=g), "why": _why(node, terms),
                      "group": "ready" if node.get("urn") in ready_urns else "also",
                      "certified": roles.is_critical(node) or None})
    data["items"] = items
    data["groups"] = [{"key": "ready", "label": "Ready to use", "count": len(ready_hits)},
                      {"key": "also", "label": "Also matches", "count": max(0, len(items) - len(ready_hits))}] \
        if ready_hits else None
    data["terms"] = terms
    ctx.turn.block("results", data)
    ctx.turn.add_actions([{"id": new_id("act"), "kind": "open_search", "label": "Open in Advanced Search",
                           "payload": {"viewId": target.view_id, "predicate": match}}])
    if items:
        ctx.turn.add_followups([f"Can I trust {items[0]['name']}?", f"How is {items[0]['name']} calculated?"])
    return {
        **{k: v for k, v in summary.items() if k != "sample"},
        "readyToUse": [{"name": i["name"], "type": i["type"], "why": i["why"]} for i in items
                       if i["group"] == "ready"] or None,
        "alsoMatches": [{"name": i["name"], "type": i["type"], "why": i["why"]} for i in items
                        if i["group"] == "also"][:10] or None,
        "shownToPerson": "a results card, what people use first, each with why it matched",
    }
