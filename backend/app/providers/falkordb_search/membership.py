"""Which of the entities on screen match which rules.

A display rule used to be evaluated by downloading every entity it matched
— up to 125,000 URNs, capped — and looking up the ones on the canvas. The
canvas only ever needs the answer for what it shows, so it now asks exactly
that: "of these (at most 1,000) URNs, which match rules A…K?".

One statement per label the URNs carry, through that label's urn index,
each rule a boolean column. A column is wrapped in ``ANY(… WHERE …)``:
FalkorDB short-circuits AND / OR there, never in a bare projection — 1,000
URNs × 10 rules cost 36 ms wrapped, 65 ms bare (S0_FINDINGS §8).

The view's scope is enforced here, on the server: an entity outside it
never matches, whatever it holds. Containment scope — the view's roots, and
a rule's own ``descendantOf`` — is checked against each entity's ancestors,
read in the same statement: the roots' to the scope's depth, a
``descendantOf``'s to its own ``maxDepth``. A view whose members are too many
to list as roots holds a member as much as what lies under its roots: which
of the URNs are members is one query of where the view keeps them per 1,000.
``withinHops`` and ``path`` say
nothing about one entity on its own, so a rule using them is refused
(``errors``).

A property a node keeps raw (``propertiesRaw``) is answered as a search
answers it (``raw_properties``): the batch's raw JSON is read first, when
the graph keeps anything raw.

A rule that styles relationships — a Connections search — is asked about
the relationships on screen instead (``evaluate_edge_membership``), by the
Connections search's own statement.
"""
from __future__ import annotations

import dataclasses
import time
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from backend.app.providers.falkordb_deep_search import (
    _build_compiler_for_provider,
    _sanitize_label,
    _searchable_labels,
)
from backend.app.providers.falkordb_provider import (
    _ident_match, _ident_of, _identity_mapped, _identity_str, _pinned_identity,
)
from backend.app.providers.falkordb_search.edges import _ends, _far_scope, edge_context, edge_match
from backend.app.providers.falkordb_search.plan import Unit, _ids_of, _labels_in_scope, _quote, _rel
from backend.app.providers.falkordb_search.session import store_for
from backend.app.providers.falkordb_search.raw_properties import (
    RawLeaf, answered, empty_params, evaluate_rows, graph_raw_labels, probe_condition,
)
from backend.app.services.deep_search import CompileError
from backend.app.services.native_query.parse_cost import (
    MAX_PARSE_COST, grouped, operand, parse_cost,
)
from backend.common.models.search import SearchQuery, SearchScope


async def evaluate_membership(
    provider, scope: SearchScope, items: Sequence[Tuple[str, Any]], urns: Sequence[str],
    *, run, timeout_s: float, data_version: str = "", members=None,
) -> Dict[str, Any]:
    """``{"matches": {item: [urn…]}, "errors": {item: why}, "elapsedMs"}``.

    ``scope`` is the RESOLVED scope (the service stamps it): its roots, its
    entity types, its visible URNs. ``run(cypher, params)`` executes one
    statement under the caller's admission; ``data_version`` keys whether
    the graph keeps any property raw. ``members``: the view's members, too
    many to list among its roots (``SearchRunContext.members``)."""
    started = time.monotonic()
    matches: Dict[str, List[str]] = {item_id: [] for item_id, _ in items}
    errors: Dict[str, str] = {}
    urns = list(dict.fromkeys(u for u in urns if u))
    if not urns:
        return _result(matches, errors, started)
    raw_labels = await graph_raw_labels(provider, run, data_version,
                                        shared=store_for(provider))
    columns, params, hoisted, raw_leaves = _compile(provider, items, errors,
                                                    raw=bool(raw_labels), scope_depth=scope.max_depth)
    if not columns:
        return _result(matches, errors, started)

    containment = _containment(provider)
    depth = int(scope.max_depth or 12)
    roots = set(scope.root_urns or []) if scope.scope_mode == "view" else set()
    visible = (set(scope.visible_urns or [])
               if scope.scope_mode == "visible" and scope.visible_urns else None)
    ancestors_needed = bool(containment) and (bool(roots) or any(hoisted.values()))
    # The depths ancestors are read to: the view's roots reach the scope's,
    # a rule's descendantOf its own maxDepth.
    depths: List[int] = []
    if ancestors_needed:
        wanted = {depth} if roots else set()
        wanted.update(d or depth for sets in hoisted.values() for _, d in sets)
        depths = sorted(wanted)
    held = await members.holds(urns) if members is not None else None
    labels = None
    allowed = None
    if visible is None and not (roots and containment) and held is None:
        labels = await _searchable_labels(provider, timeout_s=timeout_s)
        allowed = {lbl.lower() for lbl in _labels_in_scope(provider, labels, scope.entity_types)}
    by_label = await _labels_by_urn(provider, run, labels, urns, timeout_s)

    # Each list its own variable: FalkorDB binds a name reused across pattern
    # comprehensions, and the second ``_ma`` list comes back empty.
    ident = _pinned_identity()
    anc = (", ".join(f"[(n)<-[:{_rel(containment)}*0..{d}]-(_ma{i}) | {_ident_of(ident, f'_ma{i}')}]"
                     for i, d in enumerate(depths))
           if depths else "[]")
    width = max(1, len(depths))
    chunks = _chunks(columns)
    # A statement after the first reads no ancestors again: empty lists, each named.
    blank = ", ".join(f"[] AS _ma{i}" for i in range(width))
    rows: Dict[str, Tuple[Set[str], Dict[int, Set[str]], List[bool]]] = {}
    for label, label_urns in by_label.items():
        lists = (await _raw_answers(run, label, label_urns, raw_leaves)
                 if label in raw_labels else empty_params(raw_leaves))
        for n, chunk in enumerate(chunks):
            flags = ", ".join(
                f"{operand(f'ANY(_mz IN [0] WHERE {answered(columns[i][1], raw_leaves, lists)})')} "
                f"AS m{i}" for i in chunk)
            res = await run(
                f"MATCH (n:`{_sanitize_label(label)}`) WHERE {_ident_match(ident, 'n', '_urns')} "
                f"RETURN {_ident_of(ident, 'n')}, labels(n), {anc if n == 0 else blank}, {flags}",
                {**params, **lists, "_urns": label_urns},
            )
            for row in res.result_set or []:
                # Identities as the client holds them: text.
                urn, node_labels, values = _identity_str(row[0]), row[1], row[2 + width:]
                seen = rows.get(urn)
                if seen is None:
                    seen = rows[urn] = ({str(x).lower() for x in node_labels or []}, {},
                                        [False] * len(columns))
                # A node read under two labels: the same answer, its ancestors once more.
                for i, d in enumerate(depths):
                    seen[1].setdefault(d, set()).update(
                        a for a in map(_identity_str, row[2 + i] or []) if a)
                for i, value in zip(chunk, values):
                    seen[2][i] = bool(value)

    for urn in urns:
        found = rows.get(urn)
        if found is None:
            continue
        node_labels, ancestors, values = found
        if visible is not None and urn not in visible:
            continue
        under = bool(ancestors.get(depth, set()) & roots) if containment else urn in roots
        if held is not None and urn not in held and not under:
            continue
        if held is None and roots and containment and not under:
            continue
        if allowed is not None and not (node_labels & allowed):
            continue
        for (item_id, _), value in zip(columns, values):
            if value and all(ancestors.get(d or depth, set()) & s
                             for s, d in hoisted[item_id]):
                matches[item_id].append(urn)
    return _result(matches, errors, started)


async def _raw_answers(run, label: str, urns: List[str], leaves: Sequence[RawLeaf]
                      ) -> Dict[str, List[int]]:
    """The rules' property conditions answered for the values these
    entities keep raw — nothing to ask when no rule reads a property."""
    if not leaves:
        return {}
    cond, params = probe_condition(leaves)
    res = await run(f"MATCH (n:`{_sanitize_label(label)}`) "
                    f"WHERE {_ident_match(_pinned_identity(), 'n', '_urns')} AND {cond} "
                    "RETURN ID(n), n.propertiesRaw", {**params, "_urns": urns})
    return evaluate_rows(res.result_set or [], leaves)


#: What one membership statement may cost FalkorDB to parse (``parse_cost``): a quarter of
#: what the provider refuses. Rules past it go in a statement of their own, so a view's many
#: rules never make one statement that holds a FalkorDB thread for long.
_STATEMENT_COST = MAX_PARSE_COST // 4


def _chunks(columns: Sequence[Tuple[str, str]]) -> List[List[int]]:
    """The rules' columns by statement, in order, each statement's under ``_STATEMENT_COST``
    — a rule over it on its own still gets one."""
    out: List[List[int]] = [[]]
    cost = 0
    for i, (_, where) in enumerate(columns):
        each = parse_cost(f"RETURN ANY(_mz IN [0] WHERE {where}) = true AS m{i}")
        if out[-1] and cost + each > _STATEMENT_COST:
            out.append([])
            cost = 0
        out[-1].append(i)
        cost += each
    return out


def _compile(provider, items, errors, *, raw: bool = False, scope_depth: Optional[int] = None
             ) -> Tuple[List[Tuple[str, str]], Dict[str, Any],
                        Dict[str, List[Tuple[Set[str], Optional[int]]]], List[RawLeaf]]:
    """Each rule's WHERE fragment — parameters numbered on from the last
    rule's, so every rule shares one statement — its ``descendantOf`` URN
    sets with each one's own ``maxDepth`` (None: the scope's, ``scope_depth``,
    as for one under an OR or a NOT) and, when the graph keeps properties
    ``raw``, every rule's property conditions to answer for them."""
    columns: List[Tuple[str, str]] = []
    params: Dict[str, Any] = {}
    hoisted: Dict[str, List[Tuple[Set[str], Optional[int]]]] = {}
    raw_leaves: List[RawLeaf] = []
    counter = 0
    for item_id, predicate in items:
        compiler = _build_compiler_for_provider(provider)
        compiler._param_counter = counter
        # Every rule is a column of the RETURN: a projection, where degree
        # needs its comprehension form, and no hop continuation can run.
        compiler.projected = True
        compiler.anchor_lineage = False
        if raw:
            compiler.raw_leaves = []
        try:
            where = " AND ".join(grouped(w) for w in [compiler.compile(predicate, scope_depth=scope_depth),
                                                      *compiler.tail] if w != "true")
        except CompileError as exc:
            errors[item_id] = str(exc)
            continue
        if compiler.hoisted_within_hops or compiler.hoisted_path is not None:
            errors[item_id] = ("A rule can't use 'within hops' or a path: they "
                               "describe a route through the graph, not an entity.")
            continue
        counter = compiler._param_counter
        params.update(compiler.params)
        hoisted[item_id] = [(set(s), d) for s, d in
                            zip(compiler.hoisted_root_urns, compiler.hoisted_max_depths)]
        raw_leaves.extend(compiler.raw_leaves or [])
        columns.append((item_id, where if where else "true"))
    return columns, params, hoisted, raw_leaves


async def _labels_by_urn(provider, run, labels, urns: List[str], timeout_s: float
                         ) -> Dict[str, List[str]]:
    """The URNs grouped by a label each carries: from the provider's
    urn→label cache (a Redis pipeline, seeking the label indexes only for
    what it has never seen), else through every label's urn index."""
    resolve = getattr(provider, "_resolve_urn_labels_bulk", None)
    if resolve is not None:
        out: Dict[str, List[str]] = {}
        for urn, label in (await resolve(urns)).items():
            if label:
                out.setdefault(str(label), []).append(urn)
        return out
    if labels is None:
        labels = await _searchable_labels(provider, timeout_s=timeout_s)
    return await _labels_of(run, labels, urns)


async def _labels_of(run, labels: Sequence[str], urns: List[str]) -> Dict[str, List[str]]:
    """Which label each URN is under, through the per-label urn index."""
    if not labels:
        return {}
    ident = _pinned_identity()
    union = " UNION ALL ".join(
        f"MATCH (n:`{_sanitize_label(lbl)}`) WHERE {_ident_match(ident, 'n', '_urns')} "
        f"RETURN '{_quote(lbl)}' AS label, {_ident_of(ident, 'n')} AS urn"
        for lbl in labels
    )
    res = await run(union, {"_urns": urns})
    out: Dict[str, List[str]] = {}
    for label, urn in res.result_set or []:
        out.setdefault(str(label), []).append(_identity_str(urn))
    return out


def _containment(provider) -> Tuple[str, ...]:
    try:
        return tuple(sorted(provider._get_containment_edge_types()))
    except Exception:
        return ()


async def evaluate_edge_membership(
    provider, scope: SearchScope, items: Sequence[Tuple[str, Any]], edges: Sequence[Any],
    *, run, timeout_s: float,
) -> Dict[str, Any]:
    """``{"matches": {item: [edge id…]}, "errors": {item: why}, "elapsedMs"}``: which of the
    relationships on screen (``edges``: each its id and its ends' urns) each rule that styles
    relationships — a Connections search — matches, inside the RESOLVED ``scope``.

    Each rule is its Connections search's own statement (``edges.edge_match``), read from the
    relationships' ends rather than the scope's units: one ``ids`` unit of their sources' node
    IDs — found once, through the urn index of each label the scope reads, so an end of
    another type is never one — the view's roots and the rule's own "inside" clamping it as
    they clamp a unit, and each relationship sought among its source's edges by its id (one
    stored without an id by its ends and type, as an edge read names it). ``either`` reads a
    second pass from the targets, as the search does. The far end is held to the scope as the
    search holds it (``edges._far_scope``); on the canvas (``visible``), both ends are."""
    started = time.monotonic()
    matches: Dict[str, List[str]] = {item_id: [] for item_id, _ in items}
    errors: Dict[str, str] = {}
    wanted: Dict[str, Any] = {}
    for edge in edges:
        wanted.setdefault(edge.id, edge)
    if not wanted or not items:
        return _result(matches, errors, started)
    labels = await _searchable_labels(provider, timeout_s=timeout_s)
    containment = _containment(provider)
    visible = (set(scope.visible_urns or [])
               if scope.scope_mode == "visible" and scope.visible_urns else None)
    rooted = scope.scope_mode == "view" and bool(scope.root_urns) and bool(containment)
    anchors = (labels if visible is not None or rooted
               else _labels_in_scope(provider, labels, scope.entity_types))
    ends = sorted({u for e in wanted.values() for u in (e.source, e.target)
                   if visible is None or u in visible})
    ids = await _node_ids(run, anchors, ends)
    far = await _far_scope(run, provider, SearchQuery(predicate=items[0][1], scope=scope),
                           labels, containment)
    eids = list(wanted)
    for item_id, predicate in items:
        try:
            ectx = edge_context(provider, SearchQuery(predicate=predicate, scope=scope),
                                {"anchor": "source", **far})
        except CompileError as exc:
            errors[item_id] = str(exc)
            continue
        if not ectx.types:
            continue                     # no edges of these types in the data source
        clamps: Optional[List[List[int]]] = []
        if containment:
            for urns, _ in ectx.anchor_sets:
                found = await _ids_of(run, labels, urns)
                if not found:
                    clamps = None        # nothing is inside roots that aren't there
                    break
                clamps.append(found)
        if clamps is None:
            continue
        ectx = dataclasses.replace(ectx, anchor=dataclasses.replace(
            ectx.anchor, clamp_depths=tuple(d for _, d in ectx.anchor_sets)))
        hit: Set[str] = set()
        for reverse in (False, True) if predicate.direction == "either" else (False,):
            # The first pass reads each relationship from its source, the second from its target.
            roots = sorted({ids[u] for e in wanted.values()
                            for u in [e.target if reverse else e.source] if u in ids})
            if not roots:
                continue
            unit = Unit("ids", roots=roots, reverse=reverse)
            _, src, tgt = _ends(unit, ectx)
            # The id an edge with none of its own is read under: its ends' identities.
            ident = _pinned_identity()
            s_of, t_of = _ident_of(ident, src), _ident_of(ident, tgt)
            if _identity_mapped(ident):
                s_of, t_of = f"toString({s_of})", f"toString({t_of})"
            key = f"coalesce(toString(e.id), {s_of} + '|' + type(e) + '|' + {t_of})"
            seek = " AND ".join(w for w in (grouped(ectx.edge_where) if ectx.edge_where else "",
                                            f"{key} IN $_eids") if w)
            cypher, params, _, _ = edge_match(unit, dataclasses.replace(ectx, edge_where=seek),
                                              clamps)
            params["_eids"] = eids
            res = await run(f"{cypher} RETURN DISTINCT {key}", params)
            hit.update(str(r[0]) for r in res.result_set or [] if r and r[0] is not None)
        matches[item_id] = [eid for eid in eids if eid in hit]
    return _result(matches, errors, started)


async def _node_ids(run, labels: Sequence[str], urns: Sequence[str]) -> Dict[str, int]:
    """Each of ``urns`` under one of ``labels``, by its node ID, through the labels' urn index."""
    if not labels or not urns:
        return {}
    ident = _pinned_identity()
    union = " UNION ALL ".join(
        f"MATCH (r:`{_sanitize_label(lbl)}`) WHERE {_ident_match(ident, 'r', '_urns')} "
        f"RETURN {_ident_of(ident, 'r')} AS urn, ID(r) AS id"
        for lbl in labels
    )
    res = await run(union, {"_urns": list(urns)})
    return {_identity_str(r[0]): int(r[1]) for r in res.result_set or []
            if r and r[0] is not None and r[1] is not None}


def _result(matches, errors, started) -> Dict[str, Any]:
    return {"matches": {k: v for k, v in matches.items() if k not in errors},
            "errors": errors, "elapsedMs": int((time.monotonic() - started) * 1000)}
