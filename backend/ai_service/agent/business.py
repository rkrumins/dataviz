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
from collections import Counter, defaultdict
from typing import Any, Optional

from ..platform_client import PlatformError
from . import grounding as G
from . import impact
from . import predicates as P
from . import roles
from .events import new_id
from .tools import ToolContext, ToolFailed, ensure_searchable, entity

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


def _role(g, key: Any) -> Optional[str]:
    """A property's part, read with the semantic layer's field for it."""
    return roles.property_role(key, g.fields().get(str(key)))


def _is_check(g, node: Optional[dict]) -> bool:
    """Whether *node* is a check, by its type or — on a generic graph — its kind."""
    return roles.is_check(node, g.display_type(node))


def _of_kinds(g, kinds: list[str]) -> dict:
    """Entities of these types — or, on a generic graph, of these kinds."""
    tp = g.type_property
    if not tp:
        return P.of_types(kinds)
    return P.rewrite_types(P.of_types(kinds), on=tp["on"], key=tp["key"],
                           kinds={str(v["value"]) for v in g.display_types()})


def _ent(node: dict, hops: Optional[int] = None, g=None) -> dict:
    out = entity(node, g=g)
    if hops is not None:
        out["hops"] = hops
    return out


#: How long a business search or count waits for an exact answer before taking what it has
#: found: on a graph of a million entities a total can take far longer than an answer should.
_SEARCH_DEADLINE_MS = 8000


async def _search(ctx: ToolContext, predicate: dict, *, scope_mode: str, size: int,
                  by_type: bool = False, by_parent: int = 0) -> dict:
    """A search; *by_type* counts its matches by type, *by_parent* (that many
    buckets) by what holds each."""
    target = ctx.target
    tp = ctx.grounding.type_property
    # On a generic graph, what kind each thing is is its type property, not its type.
    by = {"by": "property", "propertyKey": tp["key"]} if tp else {"by": "entityType"}
    aggregations = [{**by, "maxBuckets": 8, "sampleHitsPerBucket": 0}] if by_type else []
    if by_parent:
        aggregations.append({"by": "parent", "maxBuckets": by_parent, "sampleHitsPerBucket": 0})
    query: dict[str, Any] = {
        "predicate": P.validate(predicate), "scope": target.scope(scope_mode),
        "options": {"results": "both", "pageSize": size, "includeAncestorPath": True,
                    "softDeadlineMs": _SEARCH_DEADLINE_MS, "aggregations": aggregations},
    }
    return await ctx.client.search(target.workspace_id, target.data_source_id, query)


def _link_for(links: list[dict], hit_type: Any, anchor_type: Any = None) -> tuple[dict, bool]:
    """The link that joins an entity of *hit_type* to the anchor, and whether
    it points from the hit to the anchor (the hit is not the anchor's term,
    owner or domain — the anchor is the hit's). A side the semantic layer
    lists no types for takes any type, but only once no link names both."""
    for loose in (False, True):
        def takes(types: list, t: Any) -> bool:
            return t in types or (loose and not types)
        for reverse in (False, True):
            for link in links:
                a, b = (link["to"], link["from"]) if reverse else (link["from"], link["to"])
                if takes(b, hit_type) and (anchor_type is None or takes(a, anchor_type)):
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
    if not links or not _follows(ctx):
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
                        "check": _is_check(g, node)})
        return out

    rows = await asyncio.gather(*(one(*place) for place in places))
    seen, out = set(), []
    for row in (r for batch in rows for r in batch):
        if row["entity"]["urn"] not in seen:
            seen.add(row["entity"]["urn"])
            out.append(row)
    return out


def _follows(ctx: ToolContext) -> bool:
    """Whether searches may follow relationships: a view shared with this
    reader can't, since they lead outside it."""
    return not ctx.target.view_only


#: What a reader of a shared view is told when links and checks can't be read.
_NOT_FOLLOWED = ("Its links (terms, owners, domains) and checks aren't read here: this view is shared "
                 "with you, and they lead outside it.")


def _check_predicate(g) -> Optional[dict]:
    """What makes an entity a check in this graph: a check's properties, or a
    type whose name says so. None when nothing does."""
    keys = [p["key"] for p in roles.graph_roles(g)["properties"].get("check", [])][:8]
    types = sorted(t for t in {**g.source_counts(), **g.type_counts()} if roles.is_check({"entityType": t}))
    kinds = sorted(str(v["value"]) for v in g.display_types() if roles.is_check({}, v["value"]))
    return _or(*[{"kind": "hasProperty", "key": k} for k in keys],
               {"kind": "entityType", "op": "in", "values": types} if types else None,
               _of_kinds(g, kinds) if kinds else None)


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
    if not check or not where or not _follows(ctx):
        return []
    predicate = P.all_of(check, {"kind": "related", "axis": "neighbor", "edgeClass": "links", "where": where})
    try:
        page = await _search(ctx, predicate, scope_mode="data_source", size=_LINKED_PAGE)
    except (PlatformError, ToolFailed) as exc:
        logger.info("checks read failed: %s", exc)
        return []
    return [h.get("node") or {} for h in page.get("hits") or []]


def _check_detail(g, node: dict) -> Optional[str]:
    parts = [roles.display_value(v, 60) for k, v in _props(node).items()
             if _role(g, k) in ("check", "status")]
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


def _fine_types(g) -> dict[str, str]:
    """Flow types kept directly inside another flow type — a table's columns —
    each with what holds it: the same flow at a finer grain."""
    from .brief import hierarchy_chains  # noqa: PLC0415 — brief imports nothing of this

    flow = _flow_types(g)
    present = {t: n for t, n in {**g.source_counts(), **g.type_counts()}.items() if n}
    out: dict[str, str] = {}
    for chain in hierarchy_chains(g.schema, limit=12, present=present or None):
        for parent, child in zip(chain, chain[1:]):
            if parent in flow and child in flow and parent != child:
                out.setdefault(child, parent)
    return out


def _flow_stages(g, starts: tuple = (), kinds: Optional[dict] = None) -> list[dict]:
    """The view's types in the order things flow through them, from the
    semantic layer's flow relationships, with how many of each are here. A
    type kept inside another (columns in tables) sits in its stage. A cycle
    (columns → jobs → columns) is broken at the types flow begins with
    (*starts*). On a generic graph, *kinds* (:func:`_kind_structure`) says
    which kinds feed and hold which, read from the data instead."""
    if kinds:
        present = in_view = kinds["counts"]
        fine = kinds["fine"]
        pairs = kinds["feeds"]
    else:
        present = {t: n for t, n in {**g.source_counts(), **g.type_counts()}.items() if n}
        in_view = g.type_counts()
        fine = _fine_types(g)
        pairs = [(a, b) for rel in (g.schema or {}).get("relationshipTypes") or []
                 if roles.relationship_class(rel) == "flow" for a in rel.get("from") or [] for b in rel.get("to") or []]

    def grain(t: str) -> str:
        while t in fine:
            t = fine[t]
        return t

    edges, shown = set(), set()
    for a, b in pairs:
        if a != b and a in present and b in present:
            shown.update((a, b))
            if grain(a) != grain(b):
                edges.add((grain(a), grain(b)))
    if len(shown) < 2:
        return []
    types = sorted({t for e in edges for t in e} | {grain(t) for t in shown})
    if len(types) < 2:
        return []
    starts = tuple(grain(t) for t in starts)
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
    for t in shown:
        level[t] = level[grain(t)]
    stages: dict[int, list[dict]] = defaultdict(list)
    for t in sorted(shown | set(types)):
        stages[level[t]].append({"type": t, "label": g.plural(t), "count": in_view.get(t) or present.get(t)})
    return [{"types": sorted(stages[i], key=lambda r: -(r["count"] or 0))} for i in sorted(stages)]


#: The most kinds of thing a generic graph's structure is read for.
_KINDS_MAX = 8


async def _kind_structure(ctx: ToolContext, flows: bool) -> Optional[dict]:
    """On a generic graph — everything a ``Node``, nested in ``Node``s under
    root nodes, its kind in a property — the semantic layer can only say a
    Node feeds and holds a Node. Which kinds feed (one hop of flow) and hold
    (one level of nesting) which is read from the data instead: per kind, one
    search for what it feeds and one for what it holds, counted by kind.
    None when no type property is confirmed."""
    g = ctx.grounding
    if not g.type_property:
        return None
    counts = {str(v["value"]): int(v.get("count") or 0) for v in g.display_types()
              if not roles.is_check({}, v["value"])}
    kinds = sorted(counts, key=lambda k: -counts[k])[:_KINDS_MAX]
    # The other types here — root nodes above the nested ones — hold kinds too.
    others = sorted((t for t, n in g.type_counts().items() if n and t != g.type_property["on"]),
                    key=lambda t: -g.type_counts()[t])[:4]

    async def row(axis: str, kind: str) -> list[tuple[str, str]]:
        where = P.of_types([kind]) if kind in others else _of_kinds(g, [kind])
        predicate = {"kind": "related", "axis": axis, "where": where}
        if axis == "upstream":
            predicate["maxHops"] = 1
        try:
            page = await _search(ctx, predicate, scope_mode="view", size=1, by_type=True)
        except (PlatformError, ToolFailed) as exc:
            logger.info("overview: kinds read failed: %s", exc)
            return []
        return [(kind, str(t["type"])) for t in _bucket_types(page, g)
                if t["count"] and str(t["type"]) in counts]

    rows = await asyncio.gather(*([row("upstream", k) for k in kinds] if flows else []),
                                *(row("parent", k) for k in [*others, *kinds]))
    feeds = sorted({p for r in rows[:len(kinds)] for p in r}) if flows else []
    holds = sorted({p for r in (rows[len(kinds):] if flows else rows) for p in r})
    counts.update({t: g.type_counts()[t] for t in others})
    flowing = {k for pair in feeds for k in pair}
    fine: dict[str, str] = {}
    for parent, child in sorted(holds, key=lambda p: (-counts.get(p[0], 0), p)):
        if parent != child and parent in flowing and child in flowing:
            fine.setdefault(child, parent)
    return {"counts": counts, "feeds": feeds, "holds": holds, "fine": fine}


def _kind_chains(structure: dict) -> list[list[str]]:
    """How the kinds nest, top to bottom, as the semantic layer's types would."""
    from .brief import hierarchy_chains  # noqa: PLC0415 — brief imports nothing of this

    contains: dict[str, list[str]] = defaultdict(list)
    for parent, child in structure["holds"]:
        contains[parent].append(child)
    pseudo = {"entityTypes": [{"id": k, "canContain": v} for k, v in contains.items()]}
    return hierarchy_chains(pseudo, present=structure["counts"])


_WHOLE_CANDIDATES = 128


async def _whole_things(ctx: ToolContext, predicate: dict, parts_moving: dict) -> Optional[dict]:
    """What *predicate* matches in the view, less what has parts matching
    *parts_moving*: a page as a search answers, its total None when there were
    more candidates than were read."""
    try:
        page = await _search(ctx, predicate, scope_mode="view", size=_WHOLE_CANDIDATES)
    except (PlatformError, ToolFailed) as exc:
        logger.info("overview: whole things failed: %s", exc)
        return None
    candidates = page.get("hits") or []
    urns = [(h.get("node") or {}).get("urn") for h in candidates if (h.get("node") or {}).get("urn")]
    moving: set = set()
    for i in range(0, len(urns), 64):
        batch = urns[i:i + 64]
        try:
            inner = await _search(ctx, P.all_of({"kind": "descendantOf", "urns": batch, "maxDepth": 1}, parts_moving),
                                  scope_mode="data_source", size=1, by_parent=len(batch))
        except (PlatformError, ToolFailed) as exc:
            logger.info("overview: parts read failed: %s", exc)
            return None
        moving |= {b.get("ancestorUrn") for b in (inner.get("aggregates") or [[]])[0] if (b.get("matchCount") or 0)}
    kept = [h for h in candidates if (h.get("node") or {}).get("urn") not in moving]
    complete = (page.get("totalCount") or 0) <= len(candidates)
    by_type = Counter(ctx.grounding.display_type(h.get("node") or {}) for h in kept)
    return {"totalCount": len(kept) if complete else None, "hits": kept[:8],
            "aggregates": [[{"ancestorUrn": t, "ancestorDisplayName": t, "matchCount": c}
                            for t, c in by_type.most_common()]]}


def _bucket_types(page: dict, g) -> list[dict]:
    rows = (page.get("aggregates") or [[]])[0] if page.get("aggregates") else []
    return [{"type": b.get("ancestorUrn") or b.get("ancestorDisplayName"),
             "label": g.type_label(b.get("ancestorUrn") or b.get("ancestorDisplayName") or ""),
             "count": b.get("matchCount")} for b in rows if isinstance(b, dict)]


async def explain_view(ctx: ToolContext, args: dict) -> Any:
    target = await ensure_searchable(ctx)
    g = ctx.grounding
    key = ("overview", ctx.user_id, ctx.client.reach, target.view_only, target.view_id,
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

    follows = _follows(ctx)
    is_check = _check_predicate(g)
    has_flow = bool(g.lineage_edge_types)
    starts, ends = _starts(is_check if follows else None), _ends(is_check if follows else None)
    items = [{"id": "all", "predicate": {"kind": "all"}},
             # Not hasProperty: a node loaded without a description is stored with an empty one.
             {"id": "described", "predicate": {"kind": "property", "key": "description", "op": "isNotEmpty"}}]
    owned = _or(has_any(owner_keys),
                {"kind": "related", "axis": "neighbor", "edgeTypes": owned_links} if owned_links and follows else None)
    if owned:
        items.append({"id": "owned", "predicate": owned})
    checked = _or(
        {"kind": "related", "axis": "neighbor", "where": is_check} if has_flow and is_check else None,
        {"kind": "related", "axis": "neighbor", "edgeTypes": check_links} if check_links else None) \
        if follows else None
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
            return (await ctx.client.counts(target.workspace_id, target.data_source_id, target.scope("view"),
                                            items, budget_seconds=_SEARCH_DEADLINE_MS / 1000)).get("counts") or {}
        except PlatformError as exc:
            logger.info("overview counts failed: %s", exc)
            return {}

    async def page(predicate: dict) -> Optional[dict]:
        try:
            return await _search(ctx, predicate, scope_mode="view", size=8, by_type=True)
        except (PlatformError, ToolFailed) as exc:
            logger.info("overview search failed: %s", exc)
            return None

    # A generic graph's kinds, and how they feed and nest, from the data.
    kinds = await _kind_structure(ctx, has_flow) if g.type_property else None
    fine = sorted((kinds or {}).get("fine") or {}) if kinds else sorted(_fine_types(g)) if has_flow else []

    async def whole(predicate: dict, parts_moving: dict) -> Optional[dict]:
        """Whole things first — a table, not its columns — each only when none
        of its parts flow on (or in) either: a table whose own links end while
        its columns feed the next table is not where flow ends. The parts
        themselves when that leaves nothing."""
        if fine:
            kept = await _whole_things(ctx, P.all_of(predicate, _not(_of_kinds(g, fine))), parts_moving)
            if kept and kept.get("hits"):
                return kept
        return await page(predicate)

    if has_flow:
        counted, start_page, end_page = await asyncio.gather(
            counts(), whole(starts, {"kind": "hasIncoming"}), whole(ends, {"kind": "hasOutgoing"}))
    else:
        counted, start_page, end_page = await counts(), None, None

    def n(rid: str) -> Optional[int]:
        row = counted.get(rid) or {}
        return row.get("count") if row.get("error") is None else None

    def floor(rid: str) -> bool:
        """Cut short: what it found so far, and there may be more."""
        row = counted.get(rid) or {}
        return row.get("status") == "running" or bool(row.get("lowerBound"))

    total = (None if floor("all") else n("all")) or (g.catalog or {}).get("entities") or n("all") or 0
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
        checks = n("checks")
        coverage.append({"key": "checked", "label": "Are checked", "count": n("checked"), "of": total,
                         **({"note": f"{checks:,} check{'' if checks == 1 else 's'}"} if is_check else {})})
    if timing_keys:
        coverage.append({"key": "timed", "label": "Record a schedule or time limit", "count": n("timed"),
                         "of": total})
    if logic_keys:
        coverage.append({"key": "logic", "label": "Record how they're calculated", "count": n("logic"),
                         "of": total})
    for row in coverage:
        if floor(row["key"]):    # a floor of nothing says nothing
            row.update({"atLeast": True} if row["count"] else {"count": None})

    gaps = []                    # claimed only from exact counts
    described = None if floor("described") else n("described")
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
    backwards = impact.backwards_readers(g)
    if backwards:
        gaps.append(f"{backwards[0]} points from the reader to what it reads, so "
                    f"{', '.join(backwards[1])} show up where flow begins rather than where it ends.")

    about = {k: v for k, v in {
        "name": (g.view or {}).get("name") or target.view_name, "description": (g.view or {}).get("description"),
        "workspace": (g.view or {}).get("workspace") or target.workspace_name,
        "dataSource": (g.view or {}).get("dataSource") or target.data_source_name,
        "semanticLayer": (g.semantic_layer or {}).get("name"),
    }.items() if v}
    from .brief import hierarchy_chains  # noqa: PLC0415 — brief imports nothing of this

    stages = _flow_stages(g, tuple(b["type"] for b in _bucket_types(start_page or {}, g)),
                          kinds) if has_flow else []
    present = {**g.source_counts(), **{t: c for t, c in g.type_counts().items() if c}}
    nesting = (_kind_chains(kinds) if kinds and kinds["holds"] else []) or \
        hierarchy_chains(g.schema, present=present or None)
    data = {
        "about": about, "entities": total,
        "layers": [{"name": l.get("name"), "types": l.get("types")} for l in (g.view or {}).get("layers") or []][:12],
        "stages": stages,
        "hierarchy": nesting if not stages else [],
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
        "coverage": [f"{c['label']}: not counted in time" if c["count"] is None else
                     f"{c['label']}: {'at least ' if c.get('atLeast') else ''}{c['count']} of {c['of']}"
                     for c in coverage],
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


def _belongs_values(g, node: dict, chain: list[dict]) -> list[dict]:
    """The domain, area or unit its properties record — or, when it records
    none, the nearest container's (a column is in its table's domain)."""
    for i, current in enumerate([node, *chain][:6]):
        found = [{"key": k, "label": roles.label(k, g.fields()), "value": roles.display_value(v, 120),
                  "on": None if i == 0 else impact._name(current)}
                 for k, v in _props(current).items() if v not in (None, "", []) and _role(g, k) == "belongs_to"]
        if found:
            return found[:4]
    return []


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
    fields = g.fields()
    by_role = roles.properties_by_role(summary.get("properties") or _props(node), fields)

    # Meaning. A link pointing here is something this describes, not its meaning.
    forward = [r for r in linked if not r["reverse"]]
    referenced_by = [{"entity": r["entity"], "relationship": r["relationship"]}
                     for r in linked if r["reverse"]][:8]
    meaning = [{"entity": r["entity"], "relationship": r["relationship"], "description": r["description"],
                "via": r["via"]} for r in forward if r["role"] == "meaning"][:8]
    belongs = [{"entity": r["entity"], "relationship": r["relationship"], "via": r["via"]}
               for r in forward if r["role"] == "belongs_to" and r["via"] != "inside"][:6]
    # What its own properties say it means, or what it belongs to.
    definitions = [{"key": k, "label": roles.label(k, fields), "value": roles.display_value(v, 600)}
                   for k, v in by_role.get("meaning", [])][:4]
    belongs_values = _belongs_values(g, node, chain)
    classified = [r["entity"]["name"] for r in forward if r["role"] == "classified_as" and r["via"] == "on"][:10]
    other_links = [{"entity": r["entity"], "relationship": r["relationship"], "via": r["via"]}
                   for r in forward if r["role"] in ("uses", "linked") and r["via"] != "inside"][:8]
    tags = list(dict.fromkeys([*(summary.get("tags") or node.get("tags") or []), *classified]))[:16]

    # Ownership.
    owner_keys = g.owner_keys() or list(roles.OWNER_KEYS)
    owners = []
    found = _owner(node, chain, owner_keys)
    if found:
        owners.append({**found, "label": roles.label(found["property"], fields)})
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
        return {"entity": _ent(n, g=g), "detail": _check_detail(g, n), "description": _describe(n)}

    checks_on = {r["entity"]["urn"]: {"entity": r["entity"], "detail": _check_detail(g, r["node"]),
                                      "description": r["description"]}
                 for r in forward if r["role"] == "checked_by" and r["via"] != "parent"}
    checks_on.update({n["urn"]: check_row(n) for n in checks_on_nodes if n.get("urn") not in checks_on})
    checks_up = [check_row(n) for n in {n.get("urn"): n for n in checks_up_nodes}.values()
                 if n.get("urn") and n["urn"] not in checks_on]
    checks_on = list(checks_on.values())
    timing = []
    for key, value in by_role.get("schedule", []) + by_role.get("timebound", []):
        timing.append({"entity": None, "key": key, "label": roles.label(key, fields),
                       "value": roles.display_value(value, 80),
                       "human": impact.humanize_cron(str(value)) if _role(g, key) == "schedule" else None})
    if up:
        jobs = sorted((u for u in up.reached if u in up.nodes and not roles.is_check(up.nodes[u])
                       and any(_role(g, k) in ("schedule", "timebound") for k in _props(up.nodes[u]))),
                      key=lambda u: (up.hops.get(u, 99), u))
        for u in jobs[:3]:
            n = up.nodes[u]
            for key, value in _props(n).items():
                role = _role(g, key)
                if role in ("schedule", "timebound") and value not in (None, ""):
                    timing.append({"entity": _ent(n, up.hops.get(u), g=g), "key": key,
                                   "label": roles.label(key, fields), "value": roles.display_value(value, 80),
                                   "human": impact.humanize_cron(str(value)) if role == "schedule" else None})

    facts = [{"key": k, "label": roles.label(k, fields), "value": roles.display_value(v), "role": role}
             for role in ("measure", "status", "updated", "audience", "logic", "check", "synced")
             for k, v in by_role.get(role, [])][:16]
    other = [{"key": k, "label": roles.label(k, fields), "value": roles.display_value(v, 200)}
             for k, v in by_role.get("other", [])][:30]

    # Signals, each with its evidence.
    description = summary.get("description") or _describe(node)
    signals = [{"key": "documented", "label": "Documented",
                "state": "yes" if description else "no",
                "evidence": "Has a description." if description else "No description is recorded."}]
    # A glossary term or a policy is itself what defines; it is not undefined.
    is_definition = any(l["role"] == "meaning" and raw_type in l["to"] for l in _link_types(g))
    # The platform's search returns only the view's kinds of entity, so a term
    # outside them can't be listed: ask whether a definition link is there at all.
    unlisted = None
    meaning_links = [l for l in _link_types(g) if l["role"] == "meaning"]
    if not meaning and meaning_links and not is_definition and _follows(ctx):
        probe = P.all_of(P.is_urns([urn]), {"kind": "related", "axis": "neighbor",
                                            "edgeTypes": [l["id"] for l in meaning_links]})
        try:
            if (await _search(ctx, probe, scope_mode="data_source", size=1)).get("hits"):
                unlisted = meaning_links[0]
        except (PlatformError, ToolFailed) as exc:
            logger.info("definition probe failed: %s", exc)
    if meaning or unlisted or definitions or (rec.get("meaning") and not is_definition):
        own = [m for m in meaning if m["via"] == "on"]
        signals.append({"key": "defined", "label": "Defined",
                        "state": "yes" if own or unlisted or definitions else "partly" if meaning else "no",
                        "evidence": f"{own[0]['relationship']} {own[0]['entity']['name']}." if own
                        else f"Its {definitions[0]['label']} says what it means." if definitions
                        else f"It has a {unlisted['name']} link, but search here can't list "
                             f"{', '.join(g.plural(t) for t in unlisted['to']) or 'what it links to'}, "
                             "so its name isn't shown." if unlisted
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
    if not _follows(ctx):
        # Definitions and checks are reached by links, which aren't read here: unknown, not "no".
        for sg in signals:
            if sg["key"] in ("defined", "checked") and sg["state"] in ("no", "partly"):
                sg.update(state="unknown", evidence="Not read here: its links lead outside this shared view.")
    missing = [s["evidence"] for s in signals if s["state"] == "no"]
    if not _follows(ctx):
        missing.append(_NOT_FOLLOWED)
    backwards = impact.backwards_readers(g) if has_flow else None
    if backwards:
        missing.append(f"{', '.join(backwards[1])} read through {backwards[0]}, which points from the reader "
                       "to what it reads, so they may be missing from what uses it.")

    target_entity = {**_ent(node, g=g), "path": node.get("_path")}
    data = {
        "target": target_entity, "description": description,
        "meaning": meaning, "definitions": definitions, "belongsTo": belongs,
        "belongsToValues": belongs_values, "tags": tags, "links": other_links,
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
        "definitions": {d["label"]: d["value"] for d in definitions} or None,
        "referencedBy": [f"{r['entity']['name']} ({r['relationship']})" for r in referenced_by] or None,
        "belongsTo": [b["entity"]["name"] for b in belongs]
        + [f"{b['value']} ({b['label']}{', on ' + b['on'] if b['on'] else ''})" for b in belongs_values] or None,
        "tags": tags or None,
        "owners": [{"properties": {o.get("label") or o.get("relationship") or "owner": o["owner"]},
                    "on": o.get("on")} for o in owners] or None,
        "upstream": {"total": (upstream or {}).get("total"),
                     "sources": [i["name"] for i in (upstream or {}).get("items") or []]} if upstream else None,
        "downstream": {"total": (downstream or {}).get("total"),
                       "endsAt": [i["name"] for i in (downstream or {}).get("items") or []]} if downstream else None,
        "checks": {"onIt": [c["entity"]["name"] for c in checks_on], "upstream": len(checks_up)},
        "timing": [{"on": (t["entity"] or {}).get("name") or name, "properties": {t["key"]: t["value"]},
                    "human": t["human"]} for t in timing[:4]] or None,
        "properties": {f["label"]: f["value"] for f in facts} or None,
        "signals": {s["key"]: s["state"] for s in signals}, "notRecorded": missing or None,
        "shownToPerson": "a profile card with all of this; answer the question in two or three "
                         "sentences and say plainly what is not recorded",
    }


async def _none() -> None:
    return None


# ── How is X calculated? ────────────────────────────────────────────────


def _logic(g, node: Optional[dict]) -> list[dict]:
    return [{"key": k, "label": roles.label(k, g.fields()), "value": roles.display_value(v, 400)}
            for k, v in _props(node).items() if _role(g, k) == "logic" and v not in (None, "")]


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
                    "entity": _ent(n, g=g), "description": _describe(n), "logic": _logic(g, n),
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
    formula = _logic(g, node) + ([] if basis is node else _logic(g, basis))
    definition = [{"entity": r["entity"], "description": r["description"], "relationship": r["relationship"]}
                  for r in linked if r["role"] == "meaning" and not r["reverse"]][:4]
    has_logic = bool(formula) or any(s.get("logic") or (s.get("via") or {}).get("detail")
                                     for p in paths for s in p["steps"])
    notes = [] if _follows(ctx) else ["Its definition isn't read here: this view is shared with you, and "
                                      "links lead outside it."]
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
            out["properties"] = {l["label"]: l["value"] for l in s["logic"]}
        if (s.get("via") or {}).get("detail"):
            out["via"] = {"properties": {"transform": s["via"]["detail"]}}
        return out

    return {
        "target": name, "shownOn": shown_on["name"] if shown_on else None,
        "definition": [{"name": d["entity"]["name"], "description": d["description"]} for d in definition] or None,
        "formula": {"properties": {f["label"]: f["value"] for f in formula}} if formula else None,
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


#: How many of a graph's text properties (definitions, formulas, domains) a search reads.
_TEXT_KEYS = 8
#: Properties a "where do I find" search reads besides names and descriptions.
_TEXT_ROLES = ("meaning", "logic", "belongs_to")


def _text_keys(g) -> list[str]:
    """The graph's definition, calculation and domain properties that hold
    text, most used first: read directly, a phrase is found in them on a graph
    whose entities carry no combined search text (bulk-loaded ones don't)."""
    fields = g.fields()
    rows = [p for p in g.properties()
            if roles.property_role(p.get("key"), fields.get(str(p.get("key")))) in _TEXT_ROLES
            and "String" in (p.get("kinds") or {"String": 1})]
    rows.sort(key=lambda p: -int(p.get("count") or 0))
    return [str(p["key"]) for p in rows[:_TEXT_KEYS]]


def _why(node: dict, terms: list[str], g=None) -> str:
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
                return f"Its {roles.label(key, g.fields() if g else None)} mentions “{t}”"
    return f"Linked to something named like “{terms[0]}”"


async def find_assets(ctx: ToolContext, args: dict) -> Any:
    target = await ensure_searchable(ctx)
    g = ctx.grounding
    terms = _terms(args)
    if not terms:
        raise ToolFailed("Say what to find (what), with a few synonyms.")
    follows = _follows(ctx)
    link_ids = [l["id"] for l in _link_types(g) if l["role"] in ("meaning", "belongs_to", "classified_as")] \
        if follows else []
    # One search per word, each bounded by the types here: an OR of free-text
    # searches can outgrow what the graph database will read, and a view with
    # no boundaries refuses a word on its own.
    present = sorted(t for t, n in {**g.source_counts(), **g.type_counts()}.items() if n)
    bound = {"kind": "entityType", "op": "in", "values": present} if present else None
    searches = [P.validate(P.all_of({"kind": "text", "value": t, "target": "any", "match": "substring"}, bound))
                for t in terms]
    searches += [P.validate({"kind": "related", "axis": "neighbor", "edgeTypes": link_ids,
                             "where": {"kind": "text", "value": t, "target": "name", "match": "substring"}})
                 for t in terms[:3]] if link_ids else []
    # Descriptions, definitions, formulas and domains, read field by field:
    # "any" reads them only through the combined text a bulk load doesn't write.
    text_keys = _text_keys(g)
    searches += [P.validate(P.all_of(P.any_of(
        {"kind": "text", "value": t, "target": "description", "match": "substring"},
        *[{"kind": "text", "value": t, "target": "property", "propertyKey": k, "match": "substring"}
          for k in text_keys]), bound)) for t in terms[:3]]
    title = f"Where to find {terms[0]}"
    step = ctx.turn.step(f"Looking for {terms[0]}")

    async def one(predicate: dict) -> Any:
        try:
            return await _search(ctx, predicate, scope_mode="data_source", size=25)
        except (PlatformError, ToolFailed) as exc:
            logger.info("find_assets: a search failed: %s", exc)
            return exc

    pages = await asyncio.gather(*(one(p) for p in searches))
    answered = [p for p in pages if isinstance(p, dict)]
    if not answered:
        failed = pages[0]
        ctx.turn.finish_step(step, status="error", detail="The search was refused")
        raise ToolFailed(failed.for_model() if isinstance(failed, PlatformError) else str(failed))
    hits: list[dict] = []
    seen: set = set()
    for page in answered:
        for h in page.get("hits") or []:
            urn = (h.get("node") or {}).get("urn")
            if urn and urn not in seen:
                seen.add(urn)
                hits.append(h)
    exact = len(answered) == len(pages) and all(
        (p.get("totalCount") or 0) <= len(p.get("hits") or []) and p.get("countStatus") != "lowerBound"
        and not p.get("deadlineExceeded") for p in answered)
    total = len(hits) if exact else max([len(hits), *(p.get("totalCount") or 0 for p in answered)])

    # What people use: where flow ends, or inside it — read for these matches in one search.
    ready_urns: set = set()
    if g.lineage_edge_types and hits:
        ends = _ends(_check_predicate(g) if follows else None)
        urns = [(h.get("node") or {}).get("urn") for h in hits][:64]
        for product in ([P.any_of(ends, {"kind": "related", "axis": "ancestor", "where": ends}), ends]
                        if follows else [ends]):
            try:
                page = await _search(ctx, P.all_of(P.is_urns(urns), product), scope_mode="data_source", size=64)
                ready_urns = {(h.get("node") or {}).get("urn") for h in page.get("hits") or []}
                break
            except (PlatformError, ToolFailed) as exc:
                logger.info("find_assets: ready search failed: %s", exc)
    ready_hits = [h for h in hits if (h.get("node") or {}).get("urn") in ready_urns]
    ctx.turn.finish_step(step, detail=f"{total:,}{'' if exact else '+'} found")

    scope_mode = target.scope("data_source")["scopeMode"]
    match = searches[0] if len(terms) == 1 else P.validate(P.any_of(*searches[:len(terms)]))
    ref = ctx.state.add_result(label=title, predicate=match, workspace_id=target.workspace_id,
                               data_source_id=target.data_source_id, view_id=target.view_id,
                               scope_mode=scope_mode, total=total)
    by_type = Counter(entity(h.get("node") or {}, g=g)["type"] for h in hits)
    notes = [f"Looked for {', '.join(f'“{t}”' for t in terms)} one at a time; Advanced Search opens "
             f"on “{terms[0]}”."] if len(terms) > 1 else []
    data = {
        "title": title, "total": total, "totalExact": exact,
        "byType": [{"type": t, "label": g.type_label(t), "count": c} for t, c in by_type.most_common()]
        if exact else [],
        "byContainer": [], "resultRef": ref.id,
        "query": {"predicate": searches[0], "scopeMode": scope_mode}, "notes": notes,
        **_scope_fields(target),
    }
    summary = {"resultRef": ref.id, "total": total, "exact": exact,
               "byType": [{"type": t, "count": c} for t, c in by_type.most_common()] if exact else None}

    why_order = ("Name", "Description", "Tagged", "Linked", "Its")
    parts = _fine_types(g)

    def rank(h: dict) -> tuple:
        node = h.get("node") or {}
        why = _why(node, terms, g)
        return (_is_check(g, node), not roles.is_critical(node), g.display_type(node) in parts,
                next((i for i, w in enumerate(why_order) if why.startswith(w)), 9),
                str(node.get("displayName") or ""))

    ready_urns = {(h.get("node") or {}).get("urn") for h in ready_hits}
    ordered = sorted(ready_hits, key=rank) + sorted((h for h in hits if (h.get("node") or {}).get("urn")
                                                     not in ready_urns), key=rank)
    items = []
    for h in ordered[:25]:
        node = h.get("node") or {}
        items.append({**entity(node, path=h.get("ancestorPath"), g=g), "why": _why(node, terms, g),
                      "group": "ready" if node.get("urn") in ready_urns else "also",
                      "certified": roles.is_critical(node) or None})
    data["items"] = items
    data["groups"] = [{"key": "ready", "label": "Ready to use", "count": len(ready_hits)},
                      {"key": "also", "label": "Also matches", "count": max(0, len(items) - len(ready_hits))}] \
        if ready_hits else None
    data["terms"] = terms
    ctx.turn.block("results", data)
    ctx.turn.add_actions([{"id": new_id("act"), "kind": "open_search", "label": "Open in Advanced Search",
                           "payload": {"viewId": target.view_id, "predicate": searches[0]}}])
    if items:
        ctx.turn.add_followups([f"Can I trust {items[0]['name']}?", f"How is {items[0]['name']} calculated?"])
    return {
        **summary,
        "readyToUse": [{"name": i["name"], "type": i["type"], "why": i["why"]} for i in items
                       if i["group"] == "ready"] or None,
        "alsoMatches": [{"name": i["name"], "type": i["type"], "why": i["why"]} for i in items
                        if i["group"] == "also"][:10] or None,
        "shownToPerson": "a results card, what people use first, each with why it matched",
    }
