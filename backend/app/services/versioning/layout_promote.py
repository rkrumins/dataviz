"""Pure 3-way merge of a Context View's ``referenceLayout``, used when a draft
branch's view layout is promoted into the published base on merge/publish.

No DB / ORM / SQLAlchemy imports — pure dict logic, deterministic, and it never
mutates its inputs — so it is safe to unit-test in isolation (see
backend/tests/test_layout_promote.py) and to call from the promote path where
failure must self-heal rather than raise.

A ``referenceLayout`` is the canonical shape produced by
``backend.app.services.layout_config.parse_reference_layout``:

    {"layers":      [ {"id": ..., "name": ..., "order": ..., ...}, ... ],
     "assignments": { "<urn>": {"layerId": ..., "inheritsChildren": ..., ...} }}

The merge treats the layout as two independently keyed collections — the
``assignments`` map (keyed by urn) and the ``layers`` list (keyed by
``layer.id``) — and applies the same per-key 3-way rule to each:

    F = fork-point base   (snapshot when the draft was opened)
    P = current published  (may have moved since the fork)
    D = draft's effective  (F + draft edits)

Per key, comparing the value on each side (any side may be ABSENT):
  * draft untouched (D == F) -> take P: preserves published's own since-fork
    create/update/delete (P absent => the key stays deleted).
  * draft changed   (D != F) -> DRAFT WINS: take D (D absent => delete),
    whether or not published also moved (conflict resolves to the draft).

Layers are the one exception to whole-value merging: a layer's position
(``order``/``sequence``) is left out when its content is compared, and the
column ORDER merges on its own — by each side's display order (``order``, the
way the canvas draws it, never array position): the draft's when the draft
reordered, else published's when published reordered since the fork, else the
draft's; a column one side added is woven in after its neighbour there.
``order`` is renumbered 0..n-1 on the final list. A final referential-integrity pass
drops any surviving assignment whose ``layerId`` is no longer a merged layer,
and any column anchor on an unsaved (``urn:staged:``) entity.

``merge_scope_3way`` (scalar ``entityScope``), ``merge_display_rules_3way``
(the ``displayRules`` list, keyed by rule id as layers are) and
``merge_default_sort_3way`` (the scalar ``defaultNodeSortMode``) apply the
same draft-wins rule to the referenceLayout's side-fields and are kept
separate so callers compose them with ``merge_layout_3way`` — which, merging
only the ``layers``/``assignments`` collections, would otherwise drop them.

Because layers and assignments merge as WHOLE values per key (a layer's
position aside), the node-ordering fields riding on them — ``layer.nodeSortMode``
and ``assignment.orderKey`` — inherit these semantics: a draft that touches an
entry in any way draft-wins the entire entry.
"""
from __future__ import annotations

import copy
from typing import Any

from backend.app.services.layout_config import parse_reference_layout

# Sentinel for "this key is present on no side" / "deleted on the winning side".
_ABSENT = object()


def _guard_bare_layout(layout: dict) -> dict:
    """Guard against a FULL view config being passed where a bare
    ``referenceLayout`` is expected.

    A bare referenceLayout carries ``layers``/``assignments`` at top level; a
    full view config instead nests them under ``layout.referenceLayout`` and
    carries ``content``/``layout`` wrappers. Without this guard a full config
    double-nests to ``{"layout": {"referenceLayout": {"layout": ...}}}`` and
    normalizes to EMPTY — so every published layer/assignment looks deleted and
    the merge silently WIPES the published layout. Auto-unwrap a recoverable
    ``layout.referenceLayout``; otherwise raise so the mistake is loud."""
    looks_like_full_config = "layout" in layout or "content" in layout
    is_bare_layout = "layers" in layout or "assignments" in layout
    if looks_like_full_config and not is_bare_layout:
        nested = layout.get("layout")
        if isinstance(nested, dict) and isinstance(nested.get("referenceLayout"), dict):
            return nested["referenceLayout"]
        raise ValueError(
            "merge_layout_3way expects a bare referenceLayout, got a full view config"
        )
    return layout


def _normalize(layout: Any) -> tuple[list[dict], dict[str, dict]]:
    """Up-convert a bare ``referenceLayout`` dict to ``(layers, assignments)``
    via the shared parser — the single source of truth for the
    entityAssignments / exact-rule up-convert semantics. Non-dict input (None,
    ``{}``, malformed) normalizes to empty rather than raising."""
    raw = layout if isinstance(layout, dict) else {}
    if raw:
        raw = _guard_bare_layout(raw)
    parsed = parse_reference_layout({"layout": {"referenceLayout": raw}})
    return parsed.layers, parsed.assignments


def _values_equal(a: Any, b: Any) -> bool:
    """Deep value equality where ``_ABSENT`` equals only ``_ABSENT``. Python
    ``==`` on dicts is key-order-insensitive and deep, which is exactly the
    assignment/layer entry semantics we need."""
    if a is _ABSENT or b is _ABSENT:
        return a is _ABSENT and b is _ABSENT
    return a == b


def _pick(f: Any, p: Any, d: Any) -> Any:
    """The per-key 3-way choice, returning the winning value or ``_ABSENT`` when
    the key resolves to deleted/absent. Draft untouched (``d == f``) yields the
    published value (its own since-fork change); draft changed yields the draft
    value (draft wins conflicts)."""
    if _values_equal(d, f):
        return p
    return d


def _layers_by_id(layers: list) -> dict:
    """Key a layer list by ``id`` (first occurrence wins on duplicate ids).
    Non-dict or id-less entries can't participate in a keyed merge and are
    dropped — canonical layers always carry an id."""
    out: dict = {}
    for layer in (layers if isinstance(layers, list) else []):
        if isinstance(layer, dict) and layer.get("id") is not None:
            out.setdefault(layer["id"], layer)
    return out


def _merge_keyed(f_items: list, p_items: list, d_items: list) -> list:
    """3-way merge a list of entries keyed by id — each id by ``_pick`` — and
    order the survivors by the draft's array order, appending published-only
    entries."""
    f_by_id = _layers_by_id(f_items)
    p_by_id = _layers_by_id(p_items)
    d_by_id = _layers_by_id(d_items)

    merged: dict = {}
    for lid in set(f_by_id) | set(p_by_id) | set(d_by_id):
        chosen = _pick(
            f_by_id.get(lid, _ABSENT), p_by_id.get(lid, _ABSENT), d_by_id.get(lid, _ABSENT)
        )
        if chosen is not _ABSENT:
            merged[lid] = copy.deepcopy(chosen)

    ordered: list = []
    emitted: set = set()

    def _emit_in_order(source_layers: list) -> None:
        for layer in (source_layers if isinstance(source_layers, list) else []):
            lid = layer.get("id") if isinstance(layer, dict) else None
            if lid in merged and lid not in emitted:
                ordered.append(merged[lid])
                emitted.add(lid)

    _emit_in_order(d_items)  # draft array order first
    _emit_in_order(p_items)  # then published-only survivors, appended
    # Safety net: any survivor unreachable via draft/published order (should be
    # empty for canonical inputs) — sorted for determinism.
    for lid in sorted((k for k in merged if k not in emitted), key=repr):
        ordered.append(merged[lid])
        emitted.add(lid)
    return ordered


#: Where a column sits, not what it is: compared and merged apart from its content.
_POSITION_KEYS = ("order", "sequence")


def _content(layer: Any) -> Any:
    """A layer without its position, so a column that only moved (or was
    renumbered by an insert or delete beside it) reads as unchanged."""
    if isinstance(layer, dict):
        return {k: v for k, v in layer.items() if k not in _POSITION_KEYS}
    return layer


def _display_sequence(layers: list) -> list:
    """Layer ids left to right as the canvas draws them: by ``order``, ties (or
    a missing ``order``) in array order. First occurrence of an id wins, as in
    ``_layers_by_id``."""
    first: dict = {}
    for index, layer in enumerate(layers if isinstance(layers, list) else []):
        if isinstance(layer, dict) and layer.get("id") is not None and layer["id"] not in first:
            first[layer["id"]] = (layer, index)

    def key(item: tuple) -> tuple:
        layer, index = item
        order = layer.get("order")
        number = isinstance(order, (int, float)) and not isinstance(order, bool)
        return (0 if number else 1, order if number else 0, index)

    return [layer["id"] for layer, _ in sorted(first.values(), key=key)]


def _reordered(seq: list, f_seq: list) -> bool:
    """Whether ``seq`` puts the layers it shares with the fork in another order.
    Adding or removing a layer alone is not a reorder."""
    shared = set(seq) & set(f_seq)
    return [x for x in seq if x in shared] != [x for x in f_seq if x in shared]


def _weave(primary: list, secondary: list, keep: set) -> list:
    """``primary`` (kept ids only), with each kept id only ``secondary`` has
    placed right after its nearest earlier neighbour in ``secondary`` (first
    when it has none), so a column added on one side lands where it was added."""
    out = [x for x in primary if x in keep]
    placed = set(out)
    for i, lid in enumerate(secondary):
        if lid not in keep or lid in placed:
            continue
        anchor = next((secondary[j] for j in range(i - 1, -1, -1) if secondary[j] in placed), None)
        out.insert(out.index(anchor) + 1 if anchor is not None else 0, lid)
        placed.add(lid)
    return out


def _merge_layers(f_layers: list, p_layers: list, d_layers: list) -> list:
    """3-way merge the layer set (keyed by id) and their left-to-right order.

    Each layer's CONTENT merges by ``_pick`` with its position left out, so a
    draft that only moved a column, or inserted one beside it (which renumbers
    the ones after), doesn't overwrite published's rename of it. The ORDER is
    each side's display order (``order``, not array position): the draft's
    when the draft reordered, else published's when published did, else the
    draft's; a column the other side added is woven in after its neighbour.
    ``order`` (and ``sequence``, where a layer has one) is renumbered 0..n-1."""
    f_by_id = _layers_by_id(f_layers)
    p_by_id = _layers_by_id(p_layers)
    d_by_id = _layers_by_id(d_layers)

    merged: dict = {}
    for lid in set(f_by_id) | set(p_by_id) | set(d_by_id):
        f, p, d = (side.get(lid, _ABSENT) for side in (f_by_id, p_by_id, d_by_id))
        chosen = p if _values_equal(_content(d), _content(f)) else d
        if chosen is not _ABSENT:
            merged[lid] = copy.deepcopy(chosen)

    f_seq, p_seq, d_seq = (_display_sequence(x) for x in (f_layers, p_layers, d_layers))
    if not _reordered(d_seq, f_seq) and _reordered(p_seq, f_seq):
        primary, secondary = p_seq, d_seq
    else:
        primary, secondary = d_seq, p_seq
    sequence = _weave(primary, secondary, set(merged))
    # Safety net: a survivor neither side's order reaches (none for canonical
    # inputs) — sorted for determinism.
    sequence += sorted((k for k in merged if k not in set(sequence)), key=repr)

    ordered = [merged[lid] for lid in sequence]
    for index, layer in enumerate(ordered):
        if isinstance(layer, dict):
            layer["order"] = index
            if "sequence" in layer:
                layer["sequence"] = index
    return ordered


def _merge_assignments(f_map: dict, p_map: dict, d_map: dict) -> dict:
    """3-way merge the assignment map (keyed by urn). Keys iterated in sorted
    order for deterministic construction."""
    out: dict = {}
    for urn in sorted(set(f_map) | set(p_map) | set(d_map), key=repr):
        chosen = _pick(
            f_map.get(urn, _ABSENT), p_map.get(urn, _ABSENT), d_map.get(urn, _ABSENT)
        )
        if chosen is not _ABSENT:
            out[urn] = copy.deepcopy(chosen)
    return out


def _prune_orphan_assignments(assignments: dict, layers: list) -> dict:
    """Referential-integrity self-heal: drop any assignment whose ``layerId`` is
    not one of the merged layers (e.g. the draft deleted the layer but an
    assignment onto it survived on published). Never raises."""
    layer_ids = {layer.get("id") for layer in layers if isinstance(layer, dict)}
    return {
        urn: entry
        for urn, entry in assignments.items()
        if isinstance(entry, dict) and entry.get("layerId") in layer_ids
    }


#: The temp urn prefix a draft gives an entity it created until its save mints
#: the real one (frontend ``assignmentMutations.TEMP_URN_PREFIX``).
_TEMP_URN_PREFIX = "urn:staged:"


def _strip_staged_anchors(layers: list) -> list:
    """Referential-integrity self-heal for a column mapped to an entity: drop an
    ``anchorUrn`` that names an unsaved entity (``urn:staged:…``). The draft
    re-points it at the minted urn when the entity is saved; one that survives
    names an entity no graph has (its create was discarded before the save), so
    the published column keeps everything else and is mapped to nothing — as an
    assignment to a deleted layer is dropped. Mutates the merged layers, which
    the merge owns. Never raises."""
    for layer in layers:
        anchor = layer.get("anchorUrn") if isinstance(layer, dict) else None
        if isinstance(anchor, str) and anchor.startswith(_TEMP_URN_PREFIX):
            del layer["anchorUrn"]
    return layers


def merge_layout_3way(fork_base: dict, published: dict, draft: dict) -> dict:
    """3-way merge a Context View's ``referenceLayout`` on branch merge/publish.

    ``fork_base`` (F): base referenceLayout snapshot when the draft was opened.
    ``published`` (P): CURRENT published base referenceLayout (may have moved
    since the fork).
    ``draft`` (D): the draft's effective referenceLayout (F + draft edits).
    Returns P' — the merged referenceLayout to write back to the published base.

    All three are canonical ``{layers: [...], assignments: {urn: {...}}}`` (or
    anything ``parse_reference_layout`` up-converts to that). Inputs are never
    mutated; the result is freshly owned.
    """
    f_layers, f_assign = _normalize(fork_base)
    p_layers, p_assign = _normalize(published)
    d_layers, d_assign = _normalize(draft)

    merged_layers = _strip_staged_anchors(_merge_layers(f_layers, p_layers, d_layers))
    merged_assignments = _merge_assignments(f_assign, p_assign, d_assign)
    merged_assignments = _prune_orphan_assignments(merged_assignments, merged_layers)

    return {"layers": merged_layers, "assignments": merged_assignments}


def merge_scope_3way(fork_scope: str, published_scope: str, draft_scope: str) -> str:
    """3-way merge the scalar ``entityScope`` with the same draft-wins rule:
    the draft's value when the draft changed it, else the (possibly since-fork
    moved) published value."""
    if draft_scope != fork_scope:
        return draft_scope
    return published_scope


def _display_rules_of(layout: Any) -> list | None:
    """Extract the ``displayRules`` array from a bare ``referenceLayout``, or
    ``None`` when absent/malformed. Applies ``_guard_bare_layout`` so a full
    config accidentally passed here reads its nested displayRules rather than
    silently normalizing to none (the same wipe the guard prevents for
    layers/assignments)."""
    raw = layout if isinstance(layout, dict) else {}
    if raw:
        raw = _guard_bare_layout(raw)
    rules = raw.get("displayRules")
    return rules if isinstance(rules, list) else None


def _default_sort_of(layout: Any) -> str | None:
    """Extract the scalar ``defaultNodeSortMode`` side-field from a bare
    ``referenceLayout``, or ``None`` when absent/malformed. Applies
    ``_guard_bare_layout`` for the same wipe-protection as
    ``_display_rules_of``."""
    raw = layout if isinstance(layout, dict) else {}
    if raw:
        raw = _guard_bare_layout(raw)
    value = raw.get("defaultNodeSortMode")
    return value if isinstance(value, str) else None


def merge_default_sort_3way(fork_base: dict, published: dict, draft: dict) -> str | None:
    """3-way merge a ``referenceLayout``'s scalar ``defaultNodeSortMode``
    (view-wide default node sort for layers without their own
    ``nodeSortMode``) with the same draft-wins rule as ``merge_scope_3way``:
    the draft's value when the draft changed it vs the fork-point base, else
    the (possibly since-fork moved) published value.

    Kept separate from ``merge_layout_3way`` for the same reason as
    ``merge_display_rules_3way`` — the caller re-attaches the result so the
    promote never wipes it. Returns ``None`` when it resolves to absent."""
    f = _default_sort_of(fork_base)
    p = _default_sort_of(published)
    d = _default_sort_of(draft)
    if d != f:
        return d
    return p


def _keyed_rules(rules: list | None) -> bool:
    return all(isinstance(r, dict) and r.get("id") is not None for r in rules or [])


def merge_display_rules_3way(fork_base: dict, published: dict, draft: dict) -> list | None:
    """3-way merge a ``referenceLayout``'s ``displayRules``, keyed by rule id
    as layers are: each rule is the draft's when the draft added, edited or
    removed it since the fork, else published's — so a rule published added
    or edited since the fork survives a draft that edited a different one.
    Rules keep the draft's order; rules only published has are appended. A
    rule without an id can't be told apart from its edits, so when any side
    has one the array merges as one value, draft-wins as ``merge_scope_3way``.

    Kept separate from ``merge_layout_3way`` (which returns only the merged
    ``layers``/``assignments``) so the caller re-attaches the result and the
    promote never wipes displayRules. Returns the merged array, or ``None`` when
    it resolves to absent (the caller then writes no ``displayRules`` key)."""
    f = _display_rules_of(fork_base)
    p = _display_rules_of(published)
    d = _display_rules_of(draft)
    if d == f:
        return p
    if not (_keyed_rules(f) and _keyed_rules(p) and _keyed_rules(d)):
        return d
    merged = _merge_keyed(f or [], p or [], d or [])
    if not merged and d is None:
        return None
    return merged
