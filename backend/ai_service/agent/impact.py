"""Impact and provenance: what breaks if something changes, and where it comes from.

The flagship playbook, deterministic so the same question gets the same
answer. For a target (by urn, or by name or path such as
``customers/first_name``):

1. **Resolve** it — several matches ask the person which one.
2. **Walk physical lineage** at the finest grain (``trace/closure``), up to a
   node budget. A container's lineage runs through what is inside it (a
   table's through its columns); the platform seeds that walk itself.
3. When the walk is cut short, read the **rolled-up lineage** (``coarse``,
   from the materialised ``AGGREGATED`` edges) for the breadth, and **count
   exactly** with a search walked from the target (``/search/counts``), so
   the totals hold however large the graph is. The report says which grain
   each number comes from.
4. From what was walked:
   * **who** — the consumers at the end (dashboards, reports, models) and the
     owners named on the affected assets or their containers;
   * **why** — the paths from the target to each consumer, with what each
     edge records about the transformation;
   * **when** — the schedules of the jobs on those paths ("the first job that
     reads it runs daily at 04:00 UTC");
   * a **severity**, with its reasons — a heuristic, and labelled as one.
5. The affected set is kept as a **result reference** (a predicate, not a
   list), so "who owns those?" or "only the dashboards" compose with it.

Nothing is guessed: no owner, schedule or transformation is reported that
the metadata does not carry, and the report says when it carries none.
"""
from __future__ import annotations

import logging
import re
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from typing import Any, Optional

from ..platform_client import PlatformError
from . import predicates as P
from . import roles
from .events import new_id
from .tools import ToolContext, ToolFailed, ensure_searchable

logger = logging.getLogger(__name__)

_NODE_BUDGET = 2000
_SCHEDULE_KEYS = roles.SCHEDULE_KEYS
_TRANSFORM_KEYS = roles.TRANSFORM_KEYS
_OWNER_KEYS = roles.OWNER_KEYS
_CRITICAL = roles.CRITICAL


def _name(node: dict) -> str:
    return str(node.get("displayName") or node.get("urn") or "")


def _entity(node: dict, hops: Optional[int] = None) -> dict:
    out = {"urn": node.get("urn"), "name": _name(node), "type": node.get("entityType")}
    if hops is not None:
        out["hops"] = hops
    return out


def humanize_cron(expr: str) -> Optional[str]:
    """Plain words for the common cron shapes; None when it is not one."""
    parts = str(expr or "").split()
    if len(parts) != 5:
        return None
    minute, hour, dom, month, dow = parts
    if not (minute.isdigit() and hour.isdigit()):
        if minute.isdigit() and hour == "*" and dom == month == dow == "*":
            return f"hourly at :{int(minute):02d}"
        if minute.startswith("*/") and hour == "*":
            return f"every {minute[2:]} minutes"
        return None
    at = f"{int(hour):02d}:{int(minute):02d} UTC"
    if dom == month == dow == "*":
        return f"daily at {at}"
    days = {"0": "Sunday", "1": "Monday", "2": "Tuesday", "3": "Wednesday", "4": "Thursday",
            "5": "Friday", "6": "Saturday", "7": "Sunday", "1-5": "weekdays"}
    if dom == month == "*" and dow in days:
        return f"{days[dow]} at {at}" if dow != "1-5" else f"weekdays at {at}"
    if dom.isdigit() and month == dow == "*":
        return f"monthly on day {dom} at {at}"
    return None


async def _resolve_target(ctx: ToolContext, args: dict) -> Optional[dict]:
    target = await ensure_searchable(ctx)
    urn = str(args.get("urn") or "").strip()
    if not urn:
        name = str(args.get("name") or "").strip()
        if not name and ctx.grounding.selection:
            urn = ctx.grounding.selection[0]["urn"]
        elif not name:
            raise ToolFailed("Name the entity (urn, or a name or path such as customers/first_name).")
        else:
            path = [p.strip() for p in re.split(r"\s*/\s*|\s*\.\s*(?=\S)", name) if p.strip()]
            # The platform compares names exactly under "**"; a full path may ignore case.
            refs = [{"path": ["**"] + path, "caseSensitive": True} if len(path) == 1
                    else {"path": path, "caseSensitive": False}]
            if len(path) > 1:
                refs.append({"path": ["**"] + path, "caseSensitive": True})
            try:
                body = await ctx.client.resolve(target.workspace_id, target.data_source_id,
                                                target.scope("data_source"), refs)
            except PlatformError as exc:
                raise ToolFailed(exc.for_model())
            matches = []
            for result in body.get("results") or []:
                for m in result.get("matches") or []:
                    if m.get("urn") not in {x.get("urn") for x in matches}:
                        matches.append(m)
            if not matches:
                raise ToolFailed(f"Nothing named {name!r} in this data source. Ask the person to check "
                                 "the name, or use find_entities with part of it.")
            if len(matches) > 1:
                options = [
                    {"label": " / ".join([a.get("displayName") for a in m.get("ancestorPath") or []]
                                         + [m.get("displayName")]),
                     "description": m.get("entityType"), "urn": m.get("urn")}
                    for m in matches[:6]
                ]
                payload = {
                    "id": new_id("clr"),
                    "question": f"More than one entity is called “{name}”. Which one do you mean?",
                    "concept": None,
                    "options": [{"id": f"opt_{i + 1}", "label": o["label"], "description": o["description"],
                                 "count": None} for i, o in enumerate(options)],
                    "allowRemember": False, "allowOther": True,
                }
                ctx.state.pending = {
                    "id": payload["id"], "kind": "choice", "question": ctx.question,
                    "options": {f"opt_{i + 1}": {"label": o["label"], "urn": o["urn"]}
                                for i, o in enumerate(options)},
                }
                ctx.turn.clarify(payload)
                ctx.stopped = True
                return None
            urn = matches[0]["urn"]
    try:
        node = await ctx.client.get_node(target.workspace_id, target.data_source_id, urn,
                                         view_id=target.view_id)
        chain = await ctx.client.ancestors(target.workspace_id, target.data_source_id, urn,
                                           view_id=target.view_id)
    except PlatformError as exc:
        raise ToolFailed(exc.for_model())
    node["_path"] = [_name(c) for c in reversed(chain)]
    node["_chain"] = list(chain)  # nearest container first
    return node


async def _closure(ctx: ToolContext, urn: str, direction: str, depth: int, grain: str,
                   budget: int = _NODE_BUDGET) -> dict:
    target = ctx.target
    body = {
        "urn": urn, "direction": direction,
        "upstreamDepth": depth if direction == "upstream" else 0,
        "downstreamDepth": depth if direction == "downstream" else 0,
        "maxNodes": budget, "grain": grain,
    }
    return await ctx.client.trace_closure(target.workspace_id, target.data_source_id, body,
                                          view_id=target.view_id)


@dataclass
class Walk:
    """One lineage walk from an entity, read: what it reached, how far away
    each thing is, and the way back to the start."""
    urn: str
    direction: str
    body: dict
    nodes: dict
    edges: list
    parents: dict
    #: What the walk reached, less the start and what is inside it.
    reached: set
    inside: set
    frontier: list
    truncated: bool
    forward: dict
    hops: dict
    came_from: dict

    def ends(self, terminal: Optional[set] = None) -> list[str]:
        """Where the walk ends — consumers downstream, sources upstream —
        nearest first, the types *terminal* names first (and only those, when
        any are reached)."""
        has_next = {s for s, outs in self.forward.items() if outs}
        frontier_urns = {f.get("urn") for f in self.frontier}
        ends = [u for u in self.reached
                if u in self.nodes and u not in has_next and u not in frontier_urns]
        ends.sort(key=lambda u: (bool(terminal) and self.nodes[u].get("entityType") not in terminal,
                                 self.hops.get(u, 99), u))
        if terminal:
            ends = [u for u in ends if self.nodes[u].get("entityType") in terminal] or ends
        return ends

    def path(self, end: str) -> Optional[tuple[list[str], list[dict]]]:
        """The way between the start and *end*, in the direction things flow
        (source first): the urns and the edges between them."""
        chain_nodes, chain_edges = [end], []
        cursor = end
        guard = 0
        while cursor in self.came_from and guard < 30:
            prev, edge = self.came_from[cursor]
            chain_nodes.append(prev)
            chain_edges.append(edge)
            cursor = prev
            guard += 1
        if len(chain_nodes) < 2:
            return None
        if self.direction == "downstream":
            chain_nodes.reverse()
            chain_edges.reverse()
        return chain_nodes, chain_edges


def read_walk(ctx: ToolContext, body: dict, urn: str, direction: str) -> Walk:
    """A closure response, read as a :class:`Walk`."""
    g = ctx.grounding
    nodes = {n["urn"]: n for n in body.get("nodes") or [] if n.get("urn")}
    for n in nodes.values():
        n["entityType"] = g.display_type(n)
    edges = body.get("edges") or []
    parents = {e.get("targetUrn"): e.get("sourceUrn") for e in body.get("containmentEdges") or []}
    reached_key = "downstreamUrns" if direction == "downstream" else "upstreamUrns"
    reached = set(body.get(reached_key) or [])
    inside = {u for u in nodes if _is_inside(u, urn, parents)} | {urn}
    reached -= inside
    frontier = body.get("frontierDown" if direction == "downstream" else "frontierUp") or []
    truncated = bool(body.get("truncated")) or bool(frontier) or bool(body.get("seedTruncated"))
    # Hops and the way back, from the start and what is inside it.
    forward = defaultdict(list)
    for e in edges:
        s, t = (e.get("sourceUrn"), e.get("targetUrn"))
        if direction == "upstream":
            s, t = t, s
        forward[s].append((t, e))
    hops: dict[str, int] = {u: 0 for u in inside}
    came_from: dict[str, tuple[str, dict]] = {}
    queue = deque(sorted(inside))
    while queue:
        u = queue.popleft()
        for v, e in forward.get(u, []):
            if v not in hops:
                hops[v] = hops[u] + 1
                came_from[v] = (u, e)
                queue.append(v)
    return Walk(urn=urn, direction=direction, body=body, nodes=nodes, edges=edges, parents=parents,
                reached=reached, inside=inside, frontier=frontier, truncated=truncated,
                forward=forward, hops=hops, came_from=came_from)


async def walk(ctx: ToolContext, urn: str, direction: str, depth: int, *,
               budget: int = _NODE_BUDGET) -> Walk:
    """Walk lineage from *urn* at the finest grain, up to *budget* entities."""
    body = await _closure(ctx, urn, direction, depth, "fine", budget)
    return read_walk(ctx, body, urn, direction)


def _type_rules(ctx: ToolContext, seen: Counter) -> list[tuple[str, str, dict]]:
    """(type, label, predicate) for counting what is affected by type: the
    kinds of thing a confirmed type property names, else the types in scope,
    most numerous first — whatever this data source calls them."""
    g = ctx.grounding
    tp = g.type_property
    if tp and g.display_types():
        return [(str(v["value"]), str(v["value"]),
                 P.all_of(P.of_types([tp["on"]]), {"kind": "property", "key": tp["key"], "op": "eq",
                                                   "value": v["value"]}))
                for v in g.display_types()[:20]]
    ranked = sorted(g.type_counts().items(), key=lambda kv: -kv[1])
    ids = [t for t, _ in ranked] or [t["id"] for t in g.entity_types] or [t for t, _ in seen.most_common()]
    return [(t, g.type_label(t), P.of_types([t])) for t in ids[:20] if t]


async def _exact_counts(ctx: ToolContext, urn: str, direction: str, depth: int,
                        type_rules: list[tuple[str, str, dict]]) -> Optional[dict]:
    target = ctx.target
    far_end = P.any_of(P.is_urns([urn]), {"kind": "descendantOf", "urns": [urn]})
    hops = max(1, min(10, depth))
    axis = "upstream" if direction == "downstream" else "downstream"
    reached = {"kind": "related", "axis": axis, "where": far_end, "maxHops": hops}
    items = [{"id": "all", "predicate": reached}]
    for i, (_t, _label, rule) in enumerate(type_rules[:20]):
        items.append({"id": f"t{i}", "predicate": P.all_of(reached, rule)})
    try:
        body = await ctx.client.counts(target.workspace_id, target.data_source_id,
                                       target.scope("data_source"), items, budget_seconds=25)
    except PlatformError as exc:
        logger.info("impact counts failed: %s", exc)
        return None
    counts = body.get("counts") or {}
    by_type = []
    for i, (t, label, _rule) in enumerate(type_rules[:20]):
        row = counts.get(f"t{i}") or {}
        if row.get("count"):
            by_type.append({"type": t, "label": label, "count": int(row["count"])})
    total_row = counts.get("all") or {}
    return {
        "total": total_row.get("count"),
        "exact": bool(body.get("complete")) and not total_row.get("lowerBound"),
        "byType": sorted(by_type, key=lambda r: -r["count"]),
        "predicate": reached, "hops": hops,
    }


def _transform_detail(edge: dict) -> Optional[str]:
    for key, value in (edge.get("properties") or {}).items():
        if _TRANSFORM_KEYS.search(str(key)) and value not in (None, ""):
            text = str(value)
            return text if len(text) <= 140 else text[:137] + "…"
    return None


def _owner_of(node: dict, parents: dict[str, str], nodes: dict[str, dict],
              keys: list[str]) -> Optional[tuple[str, str]]:
    seen = 0
    current: Optional[dict] = node
    while current is not None and seen < 6:
        props = current.get("properties") or {}
        for key in keys:
            value = props.get(key) if key else None
            if value not in (None, "", []):
                if isinstance(value, list):
                    value = ", ".join(str(v) for v in value[:3])
                return str(value)[:120], key
        parent = parents.get(current.get("urn"))
        current = nodes.get(parent) if parent else None
        seen += 1
    return None


def backwards_readers(g) -> Optional[tuple[str, list[str]]]:
    """A flow relationship that points from the reader to what it reads, and the
    readers present: the relationship's name and their plural names. A walk finds
    them on the wrong side, so a report that follows flow says so."""
    here = {t for t, c in {**g.source_counts(), **g.type_counts()}.items() if c}
    for rel in roles.backwards_flow(g.schema):
        readers = [g.plural(t) for t in rel.get("from") or [] if t in here]
        if readers:
            return str(rel.get("name") or rel.get("id")), readers
    return None


async def _report(ctx: ToolContext, args: dict, *, direction: str, change: Optional[str]) -> Any:
    target_node = await _resolve_target(ctx, args)
    if target_node is None:
        return {"status": "waiting_for_person"}
    target = ctx.target
    urn = target_node["urn"]
    depth = max(1, min(25, int(args.get("depth") or 10)))
    step = ctx.turn.step(f"Walking {direction} lineage from {_name(target_node)}")
    try:
        w = await walk(ctx, urn, direction, depth)
    except PlatformError as exc:
        ctx.turn.finish_step(step, status="error", detail=exc.message)
        raise ToolFailed(exc.for_model())

    fine, nodes, parents = w.body, w.nodes, w.parents
    g = ctx.grounding
    target_node["entityType"] = g.display_type(target_node)

    def ent(u: str, hop: Optional[int] = None) -> dict:
        """An entity named with its container when the walk knows it —
        "raw_customers.first_name", since many columns share a name."""
        out = _entity(nodes[u], hop)
        parent = nodes.get(parents.get(u) or "")
        if parent is not None:
            out["name"] = f"{_name(parent)}.{out['name']}"
        return out
    reached, inside, truncated = w.reached, w.inside, w.truncated
    ctx.turn.finish_step(step, detail=f"{len(reached):,} entities reached"
                         + (" (cut short — counting exactly next)" if truncated else ""))

    hops = w.hops

    type_counts = Counter(nodes[u].get("entityType") for u in reached if u in nodes)
    totals = {
        "entities": len(reached), "exact": not truncated,
        "byType": [{"type": t, "label": ctx.grounding.type_label(t or ""), "count": c}
                   for t, c in type_counts.most_common(10)],
    }
    notes: list[str] = []
    grain = "fine"
    if truncated:
        step = ctx.turn.step("Counting everything affected exactly")
        exact = await _exact_counts(ctx, urn, direction, depth, _type_rules(ctx, type_counts))
        if exact and exact.get("total") is not None:
            totals = {"entities": exact["total"], "exact": exact["exact"],
                      "byType": exact["byType"] or totals["byType"]}
            if depth > 10:
                notes.append("Exact counts reach 10 hops; the walk went further.")
            if target.view_only:
                notes.append("Counts stop at the edge of this view, which is shared with you.")
            ctx.turn.finish_step(step, detail=f"{exact['total']:,} in total")
        else:
            ctx.turn.finish_step(step, status="error", detail="Counted what the walk reached only")
            notes.append(f"The walk stopped at {len(nodes):,} entities; there are more.")
        try:
            coarse = await _closure(ctx, urn, direction, depth, "coarse")
            coarse_nodes = [n for n in coarse.get("nodes") or [] if n.get("urn") not in inside]
            if coarse_nodes:
                grain = "coarse" if len(reached) < 5 else "fine"
                notes.append(f"Rolled-up lineage shows {len(coarse_nodes):,} containers downstream"
                             if direction == "downstream" else
                             f"Rolled-up lineage shows {len(coarse_nodes):,} containers upstream")
                for n in coarse_nodes:
                    nodes.setdefault(n["urn"], n)
        except PlatformError as exc:
            logger.info("coarse closure failed: %s", exc)

    # Containers holding what is affected.
    by_parent = Counter(parents.get(u) for u in reached if parents.get(u))
    by_container = [
        {"entity": _entity(nodes[p]) if p in nodes else {"urn": p, "name": p, "type": None}, "count": c}
        for p, c in by_parent.most_common(10)
    ]

    # Who: consumers at the end (or sources at the start), and owners.
    # The ends of lineage are the consumers (or, upstream, the sources). The
    # semantic layer may say which types lineage ends at; those come first.
    terminal = g.terminal_types() if direction == "downstream" else None
    ends = w.ends(terminal)
    consumers = [ent(u, hops.get(u)) for u in ends[:12]]

    owner_ref = ctx.state.confirmed("owner", target.data_source_id)
    owner_key = None
    if owner_ref and owner_ref.get("predicate", {}).get("kind") == "hasProperty":
        owner_key = owner_ref["predicate"].get("key")
    owner_keys = g.owner_keys(owner_key) or list(_OWNER_KEYS)
    owners_map: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for u in reached:
        if u in nodes:
            found = _owner_of(nodes[u], parents, nodes, owner_keys)
            if found:
                owners_map[found].append(ent(u))
    owners = [
        {"owner": owner, "property": key, "count": len(assets), "assets": assets[:3]}
        for (owner, key), assets in sorted(owners_map.items(), key=lambda kv: -len(kv[1]))[:8]
    ]
    if not owners:
        notes.append("No owner is recorded on the affected assets or their containers.")

    # Why: the path to each end.
    def path_to(end: str) -> Optional[dict]:
        found = w.path(end)
        if found is None:
            return None
        chain_nodes, chain_edges = found
        return {"nodes": [ent(n) if n in nodes else {"urn": n, "name": n} for n in chain_nodes],
                "edges": [{"type": e.get("edgeType"), "detail": _transform_detail(e)} for e in chain_edges]}

    paths = [p for p in (path_to(c["urn"]) for c in consumers[:5]) if p]

    # When: schedules of the jobs on those paths, or among what is affected.
    on_paths = {n["urn"] for p in paths for n in p["nodes"]}
    # Whatever records a schedule is a job here, whatever its type is called.
    scheduled = []
    for u in on_paths | reached:
        if u not in nodes:
            continue
        for key, value in (nodes[u].get("properties") or {}).items():
            if _SCHEDULE_KEYS.search(str(key)) and value not in (None, ""):
                scheduled.append((u, str(value)))
                break
    scheduled.sort(key=lambda uv: (humanize_cron(uv[1]) is None, hops.get(uv[0], 99)))
    schedules = [{"job": ent(u, hops.get(u)), "schedule": value[:80], "human": humanize_cron(value)}
                 for u, value in scheduled[:6]]
    timing = None
    if schedules:
        first = schedules[0]
        when = first["human"] or first["schedule"]
        timing = {"schedules": schedules,
                  "note": f"The first job on the way, {first['job']['name']}, runs {when}."
                  if direction == "downstream" else f"Its nearest job, {first['job']['name']}, runs {when}."}
    elif direction == "downstream":
        notes.append("No job schedules are recorded on the way, so when it breaks depends on the "
                     "next pipeline run.")

    # Severity — a heuristic, and labelled as one.
    reasons: list[str] = []
    bi = [c for c in consumers if terminal and c.get("type") in terminal]
    if bi:
        reasons.append(f"Reaches {len(bi)} consumer{'s' if len(bi) != 1 else ''} such as "
                       f"{bi[0]['name']}")
    elif consumers and direction == "downstream":
        reasons.append(f"Ends at {len(consumers)} asset{'s' if len(consumers) != 1 else ''} such as "
                       f"{consumers[0]['name']}")
    total = int(totals.get("entities") or 0)
    if total:
        reasons.append(f"{total:,} entities {'downstream' if direction == 'downstream' else 'upstream'}")
    critical = [u for u in reached if u in nodes and (
        any(_CRITICAL.search(str(t)) for t in nodes[u].get("tags") or [])
    )]
    if critical:
        reasons.append(f"{len(critical)} affected asset{'s' if len(critical) != 1 else ''} tagged as "
                       "critical or certified")
    direct = [u for u in reached if hops.get(u) == 1]
    if direct and direction == "downstream":
        reasons.append(f"{len(direct)} directly downstream")
    severity = "high" if (bi or critical or total >= 50) else "medium" if (total >= 5 or consumers) else "low"

    target_entity = {"urn": urn, "name": _name(target_node), "type": target_node.get("entityType"),
                     "path": target_node.get("_path")}
    verb = {"drop": "Dropping", "remove": "Removing", "rename": "Renaming",
            "type_change": "Changing the type of"}.get(change or "", "")
    if direction == "downstream":
        summary = (f"{verb + ' ' if verb else ''}{target_entity['name']} "
                   f"{'affects' if verb else 'feeds'} {total:,} "
                   f"{'entity' if total == 1 else 'entities'}"
                   + (f", including {len(bi)} consumer{'s' if len(bi) != 1 else ''}" if bi
                      else f", ending in {len(consumers)} {_kind_words(g, consumers)}" if consumers else "")
                   + ".")
    else:
        summary = (f"{target_entity['name']} is fed by {total:,} upstream "
                   f"{'entity' if total == 1 else 'entities'}"
                   + (f", starting from {len(consumers)} source{'s' if len(consumers) != 1 else ''}"
                      if consumers else "") + ".")

    far_end = P.any_of(P.is_urns([urn]), {"kind": "descendantOf", "urns": [urn]})
    result_predicate = P.validate({
        "kind": "related", "axis": "upstream" if direction == "downstream" else "downstream",
        "where": far_end, "maxHops": min(10, depth),
    })
    ref = ctx.state.add_result(
        label=f"{'Downstream of' if direction == 'downstream' else 'Upstream of'} {target_entity['name']}",
        predicate=result_predicate, workspace_id=target.workspace_id,
        data_source_id=target.data_source_id, view_id=target.view_id,
        scope_mode="data_source", total=total,
    )
    if fine.get("truncationReason") and fine.get("truncationReason") != "max_nodes":
        notes.append(f"The walk stopped early ({str(fine['truncationReason']).replace('_', ' ')}).")
    backwards = backwards_readers(ctx.grounding)
    if backwards:
        name, readers = backwards
        notes.append(f"{', '.join(readers)} read through {name}, which points from the reader to what it "
                     + ("reads, so they may be missing here." if direction == "downstream"
                        else "reads, so they may show here as sources."))

    report = {
        "direction": direction, "target": target_entity, "change": change,
        "severity": severity, "severityReasons": reasons, "summary": summary,
        "totals": totals, "byContainer": by_container, "consumers": consumers,
        "owners": owners, "paths": paths, "timing": timing, "grain": grain,
        "truncated": truncated, "notes": notes,
        "trace": {"urn": urn, "direction": direction, "depth": min(depth, 25)},
        "resultRef": ref.id, "query": {"predicate": result_predicate, "scopeMode": "data_source"},
        "workspaceId": target.workspace_id, "dataSourceId": target.data_source_id,
        "viewId": target.view_id,
    }
    ctx.turn.block("impact", report)
    actions = []
    if target.view_id:
        actions.append({"id": new_id("act"), "kind": "open_trace", "label": "Open the trace",
                        "payload": {"viewId": target.view_id, "urn": urn, "direction": direction,
                                    "depth": min(depth, 25)}})
        actions.append({"id": new_id("act"), "kind": "open_search", "label": "Open in Advanced Search",
                        "payload": {"viewId": target.view_id, "predicate": result_predicate}})
    ctx.turn.add_actions(actions)
    if direction == "downstream":
        ctx.turn.add_followups([q for q in (
            "Who owns the affected assets?" if owners else "Which teams should I tell?",
            f"Show only the {_kind_words(g, consumers)}" if consumers else None,
            f"Where does {target_entity['name']} come from?",
        ) if q])
    else:
        ctx.turn.add_followups([f"What does {target_entity['name']} feed?", "Who owns these sources?"])

    def path_text(p: dict) -> str:
        parts = [p["nodes"][0]["name"]]
        for edge, node in zip(p["edges"], p["nodes"][1:]):
            parts.append(f"-[{edge['type']}{': ' + edge['detail'] if edge.get('detail') else ''}]-> {node['name']}")
        return " ".join(parts)

    return {
        "resultRef": ref.id, "target": target_entity, "severity": severity, "reasons": reasons,
        "totals": totals, "consumers": [{"name": c["name"], "type": c["type"], "hops": c.get("hops")}
                                        for c in consumers],
        "owners": [{"owner": o["owner"], "count": o["count"]} for o in owners],
        "paths": [path_text(p) for p in paths[:4]],
        "timing": timing["note"] if timing else None,
        "grain": grain, "notes": notes,
        "shownToPerson": "an impact report card with all of this; summarise, do not repeat it",
    }


def _kind_words(g, entities: list[dict]) -> str:
    """"dashboards" for a list that is mostly dashboards; "assets" otherwise."""
    kinds = Counter(e.get("type") for e in entities if e.get("type"))
    if not kinds:
        return "assets"
    top, n = kinds.most_common(1)[0]
    return g.plural(str(top)).lower() if n == len(entities) or len(kinds) == 1 else "assets"


def _is_inside(urn: str, container: str, parents: dict[str, str]) -> bool:
    seen = 0
    current = parents.get(urn)
    while current and seen < 20:
        if current == container:
            return True
        current = parents.get(current)
        seen += 1
    return False


async def analyze_impact(ctx: ToolContext, args: dict) -> Any:
    change = args.get("change") if args.get("change") in ("drop", "remove", "rename", "type_change") else "remove"
    return await _report(ctx, args, direction="downstream", change=change)


async def trace_lineage(ctx: ToolContext, args: dict) -> Any:
    direction = "upstream" if args.get("direction") == "upstream" else "downstream"
    return await _report(ctx, args, direction=direction, change=None)


async def explain_rollup(ctx: ToolContext, args: dict) -> Any:
    target = await ensure_searchable(ctx)
    try:
        body = await ctx.client.edges_beneath(
            target.workspace_id, target.data_source_id, str(args.get("sourceUrn") or ""),
            str(args.get("targetUrn") or ""), view_id=target.view_id,
        )
    except PlatformError as exc:
        raise ToolFailed(exc.for_model())
    edges = body.get("edges") or []
    return {
        "total": body.get("total", len(edges)), "truncated": body.get("truncated"),
        "edges": [{"from": e.get("sourceUrn"), "to": e.get("targetUrn"), "type": e.get("edgeType"),
                   "detail": _transform_detail(e)} for e in edges[:25]],
        "note": "These are the physical lineage edges the rolled-up link summarises.",
    }
