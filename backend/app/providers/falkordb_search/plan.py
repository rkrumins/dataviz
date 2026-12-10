"""Which parts of the graph a search reads, and the Cypher for each part.

A plan is a list of UNITS. Each unit is one statement's worth of the scope
— small enough to finish in well under a second, report progress, share
the engine's threads and be retried — and the units partition the scope,
so their counts add up to the exact total. Measurements behind each shape
are in docs/search-engine/S0_FINDINGS.md.

``range``   One label, one band of node IDs: ``MATCH (n:L) WHERE ID(n) >=
            $lo AND ID(n) < $hi`` is a seek (§2 A2). A label is cut into
            bands holding about ``chunk_width`` of its nodes, from its first
            ID; the first band starts at 0 and the last is open-ended, so
            the bands cover the label whatever the estimate got wrong.
``visible`` One label, the URNs on the canvas: a per-label index lookup.
``walk``    Roots and everything under them: the roots are sought by ID
            (never ``root.urn IN`` on an unlabelled node — a scan of every
            node, §7) and walked down the containment edges.
``ids``     Entities by ID: those a lineage relationship's walk out from
            the entities it names reaches (``reach_plan``), already checked
            against the scope.
``members`` One label, a band of a view's members (``label_ord`` from ``lo``
            to ``hi``) when they are too many to list as its roots: their
            URNs are read where the view keeps them as the unit runs, and
            looked up as ``visible``'s are (``_member_plan``).

A node carrying two labels in scope is read under the first only
(``NOT n:Earlier``), so it is counted once.

How a view's roots bound the search (§7):

* a subtree that a bounded walk finds small is walked, in one unit;
* a large subtree under a few roots is read in ``range`` units, each
  clamped by an upward check — ``WITH n MATCH (n)<-[:C*0..D]-(_r) WHERE
  ID(_r) IN $roots`` — which runs only on nodes the predicate kept. The
  check compares every ancestor with every root, so it is only used for
  small root sets;
* a large subtree under many roots is walked in buckets of roots. Roots
  inside other roots are dropped first, and containment is a tree (a node
  has one parent — what ``_get_ancestor_chain`` relies on), so the
  buckets' subtrees are disjoint.
"""
from __future__ import annotations

import asyncio
import math
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Awaitable, Callable, Dict, FrozenSet, List, Optional, Sequence, Tuple

from backend.app.providers.falkordb_deep_search import (
    KEY_COMPARISON_NOTE,
    _build_within_hops_continuation,
    _collect_text_leaves,
    _conjuncts,
    _distinct_nodes,
    _placements_of,
    _ref_urns,
    _scope_urn_sets_with_depths,
    _sanitize_label,
    _searchable_labels,
    tail_clauses,
    within_hops_parts,
    within_hops_walk,
)
from backend.app.providers.falkordb_provider import (
    _ident_match, _ident_of, _identity_str, _pinned_identity,
)
from backend.app.providers.falkordb_search.keys import SortSpec
from backend.app.providers.falkordb_search.raw_properties import RawLeaf, probe_condition
from backend.app.services.deep_search import CompileError
from backend.app.services.native_query.parse_cost import grouped
from backend.common.models.search import TextPredicate, anchor_groups

#: The most rows FalkorDB sends in one reply on its stock image
#: (``RESULTSET_SIZE``): it cuts a reply there without saying so, so a
#: statement that may return more is read in pages of this many.
REPLY_ROWS_MAX = 10_000
#: Root sets up to this size clamp range units with an ``IN`` list. The
#: check costs (ancestor rows) × (roots): 50 roots cost 2× an unclamped
#: chunk, 5,000 cost 30× (§7), so a larger set is walked in buckets.
CLAMP_MAX_ROOTS = 64
#: Roots per walk bucket.
WALK_BUCKET_ROOTS = 32
#: A lineage relationship's walk out from the entities it names drives the
#: plan when it reaches at most this many entities, from at most
#: ``REACH_ANCHORS_MAX`` (a container with more inside it): past either,
#: the scope is read as usual and every candidate walks its own routes —
#: which on a graph of millions does not finish (45 s statements, timing
#: out one after another). So the bounds are what a plan may hold, the
#: reached IDs travelling in the session at about 8 bytes each, not what
#: one statement answers: on 2M nodes and 6M edges a database's 50,021
#: entities walk 3 hops out to 436,750 in about a second.
REACH_MAX = 500_000
REACH_ANCHORS_MAX = 200_000
#: Anchors one walk statement starts from, so each stays short.
REACH_STEP = 20_000
#: Members a ``members`` unit reads: one range of ``label_ord`` in the database,
#: one ``n.urn IN`` list in the graph — a lookup each in the label's urn index.
MEMBER_CHUNK = 2_000
#: Said with a search by words matched by Contains (``_Compiler.words_by``).
WORDS_BY_CONTAINS_NOTE = ("This graph's names aren't kept as words yet, so the search by words "
                          "matched each word anywhere in a name.")

Run = Callable[[str, Dict[str, Any]], Awaitable[Any]]


@dataclass
class Unit:
    kind: str                          # "range" | "visible" | "walk" | "ids" | "members"
    label: Optional[str] = None
    lo: Optional[int] = None           # None = from the first ID
    hi: Optional[int] = None           # None = open-ended
    roots: Optional[List[int]] = None  # walk: the root IDs walked; ids: the IDs
    exclude: Tuple[str, ...] = ()      # in-scope labels read before this one
    size: int = 1                      # estimated nodes, for progress
    span: int = 0                      # open-ended range: IDs it likely covers
    depth: Optional[int] = None        # walk: how far below its roots (None: the scope's)
    # ids: the hoisted lineage walk (its index) every one of them is known
    # to meet, so its continuation is left out.
    satisfies: Optional[int] = None
    # A Connections search's unit (``edges``) reads its nodes' edges, in a
    # band of edge IDs: from ``elo`` (None: the first) to ``ehi`` (None:
    # open-ended, likely ``espan`` IDs past ``elo``). ``reverse``: the
    # second pass of ``either`` — edges stored the other way round.
    reverse: bool = False
    elo: Optional[int] = None
    ehi: Optional[int] = None
    espan: int = 0
    # visible: the URNs this unit reads (None: every one on the canvas,
    # ``Context.visible``) — set once a unit is cut in halves. members: read
    # as the unit runs, never kept (``read_members``).
    urns: Optional[List[str]] = None
    # The session's clamps that hold this unit, by index (None: every one),
    # and the one it lies outside: a view's members are in it by being
    # members, and what lies under its roots is read under them.
    clamps: Optional[List[int]] = None
    outside: Optional[int] = None
    # members: the label the view keeps them under, when it is not ``label``
    # ("": their type was not read, so each label looks for them).
    bucket: Optional[str] = None
    # A unit that can't be cut further gets one last try at the longest
    # budget a request allows (``engine._hop``).
    last_try: bool = False
    # How often the graph store dropped the connection on this unit while it
    # answered others — a unit that keeps knocking it over is left out.
    drops: int = 0
    drop_mark: int = -1                # the session's ``scanned`` at the last drop

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["exclude"] = list(self.exclude)
        return d

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Unit":
        return cls(**{**d, "exclude": tuple(d.get("exclude") or ())})

    def split(self) -> Optional[List["Unit"]]:
        """Two halves of this unit, or None when it can't be cut further.
        A chunk that runs out of time is retried as its halves.

        A Connections unit is cut in its edges too, into quarters: a unit
        far past its usual time likely holds a hub, whose edges halving the
        nodes leaves whole in one half (a single node can't be halved)."""
        halves = self._split_nodes()
        if not self.banded:
            return halves
        quarters = [part for half in halves or [self] for part in half._split_band() or [half]]
        return quarters if len(quarters) > 1 else None

    @property
    def banded(self) -> bool:
        """A Connections unit, read in a band of edge IDs."""
        return self.espan > 0 or self.elo is not None or self.ehi is not None

    def _split_nodes(self) -> Optional[List["Unit"]]:
        if self.kind in ("range", "members"):
            lo = self.lo or 0
            # An open-ended range is cut where its nodes likely end; its
            # upper half stays open-ended, so nothing past the guess is lost.
            hi = self.hi if self.hi is not None else lo + self.span
            if hi - lo < 2:
                return None
            mid = lo + (hi - lo) // 2
            half = max(1, self.size // 2)
            return [replace(self, hi=mid, size=half, span=0),
                    replace(self, lo=mid, size=half,
                            span=0 if self.hi is not None else hi - mid)]
        if self.kind == "walk" and self.roots and len(self.roots) > 1:
            mid = len(self.roots) // 2
            half = max(1, self.size // 2)
            return [replace(self, roots=self.roots[:mid], size=half),
                    replace(self, roots=self.roots[mid:], size=half)]
        if self.kind == "ids" and self.roots and len(self.roots) > 1:
            mid = len(self.roots) // 2
            return [replace(self, roots=self.roots[:mid], size=mid),
                    replace(self, roots=self.roots[mid:], size=len(self.roots) - mid)]
        if self.kind == "visible" and self.urns and len(self.urns) > 1:
            mid = len(self.urns) // 2
            half = max(1, self.size // 2)
            return [replace(self, urns=self.urns[:mid], size=half),
                    replace(self, urns=self.urns[mid:], size=half)]
        return None

    def _split_band(self) -> Optional[List["Unit"]]:
        """Two halves of the edge-ID band, cut like an open-ended range."""
        lo = self.elo or 0
        hi = self.ehi if self.ehi is not None else lo + self.espan
        if hi - lo < 2:
            return None
        mid = lo + (hi - lo) // 2
        half = max(1, self.size // 2)
        return [replace(self, ehi=mid, espan=0, size=half),
                replace(self, elo=mid, size=half,
                        espan=0 if self.ehi is not None else hi - mid)]


@dataclass
class Plan:
    units: List[Unit]
    # Root-ID sets every match must descend from, checked per unit.
    clamps: List[List[int]] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    # How far below its roots each clamp reaches (none given: the scope's).
    clamp_depths: List[int] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {"units": [u.to_dict() for u in self.units],
                "clamps": self.clamps, "notes": self.notes,
                "clamp_depths": self.clamp_depths}

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Plan":
        return cls([Unit.from_dict(u) for u in d.get("units") or []],
                   [list(c) for c in d.get("clamps") or []],
                   list(d.get("notes") or []),
                   [int(x) for x in d.get("clamp_depths") or []])


@dataclass(frozen=True)
class Context:
    """What every unit's statement shares: the compiled predicate, the scope
    it runs in and the order it ranks by."""
    where: str
    params: Dict[str, Any]
    sort: SortSpec
    containment: Tuple[str, ...]
    max_depth: int
    visible: Optional[List[str]] = None
    within_hops: str = ""
    # ``within_hops`` one hoisted walk at a time, so an ``ids`` unit can
    # leave out the one it already meets.
    hop_parts: Tuple[str, ...] = ()
    # The predicate's relationship stages (``_Compiler.tail``), run on what
    # the head, the clamps and the hops keep.
    tail: Tuple[str, ...] = ()
    # A first page's units also tally their matches' containment ancestors
    # (the search asked for the ``ancestor`` facet: the canvas's badges).
    tally: bool = False
    # The predicate's property conditions, when the graph keeps values
    # raw: each unit of a label in ``raw_labels`` (and every walk or
    # visible unit) answers them first (``raw_probe_statement``).
    raw_leaves: Tuple[RawLeaf, ...] = ()
    raw_labels: FrozenSet[str] = frozenset()
    # The session's ``clamp_depths``: how far below its roots each clamp
    # reaches — a descendantOf's own maxDepth (none given: ``max_depth``).
    clamp_depths: Tuple[int, ...] = ()
    # A view's members too many to list as roots (``SearchRunContext.members``):
    # where a ``members`` unit reads its URNs.
    members: Any = None


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------

#: How many times more a layer filter as the canvas places costs an entity
#: than most tests: it reads the entity's ancestors and each one's rules (a
#: 50,000-node unit took 4.4 s on 200,000 catalog entities, a relationship's
#: 0.7 s), so its units hold that many times fewer nodes.
_LAYER_COST = 8


def unit_width(width: int, predicate) -> int:
    """The nodes a unit holds, so it ends in well under a second: ``width``,
    or fewer for a query holding a layer filter as the canvas places it."""
    return max(1_000, width // _LAYER_COST) if _placements_of(predicate) else width


async def make_plan(provider, query, compiler, *, run: Run, width: int,
                    walk_max: int, timeout_s: float, members=None) -> Plan:
    """The units ``query`` reads. ``run(cypher, params)`` executes one
    statement under the caller's admission and budget. ``members``: a view
    whose members are too many to list as its roots (``_member_plan``)."""
    width = unit_width(width, query.predicate)
    labels = await _searchable_labels(provider, timeout_s=timeout_s)
    containment = _containment(provider)
    notes: List[str] = []
    # Values kept raw (``raw_leaves`` collects them) aren't compared key to key.
    if compiler.compares_keys and compiler.raw_leaves is not None:
        notes.append(KEY_COMPARISON_NOTE)
    if compiler.words_by == "contains" and _by_words(query.predicate):
        notes.append(WORDS_BY_CONTAINS_NOTE)
    # A traced relationship's walk is its whole test: only its plan reads it.
    if compiler.hoisted_trace is None:
        named = await named_plan(run, provider, query, compiler, labels, containment,
                                 width=width, notes=notes, members=members)
        if named is not None:
            return named
    reach = await reach_plan(run, provider, query, compiler, labels, containment,
                             width=width, notes=notes, members=members)
    if reach is not None:
        return reach
    stats = await _label_stats(run, labels)

    root_sets, depths = _scope_urn_sets_with_depths(query, compiler)
    if query.scope.scope_mode == "visible" and query.scope.visible_urns:
        clamps = await _resolve_clamps(run, labels, root_sets, containment, notes)
        if clamps is None:
            return Plan([], notes=notes)
        in_scope = sorted(lbl for lbl in labels if stats.get(lbl, (0, 0))[0] > 0)
        units = [Unit("visible", label, exclude=tuple(in_scope[:i]),
                      size=max(1, len(query.scope.visible_urns) // max(1, len(in_scope))))
                 for i, label in enumerate(in_scope)]
        return Plan(units, clamps, notes, depths if clamps else [])

    if members is not None:
        return await _member_plan(run, members, query, root_sets, depths, stats, labels,
                                  containment, width=width, walk_max=walk_max, notes=notes)
    if root_sets and containment:
        clamps = await _resolve_clamps(run, labels, root_sets, containment, notes)
        if clamps is None:
            return Plan([], notes=notes)
        return await _rooted_plan(run, clamps, depths, stats, labels, containment,
                                  width=width, walk_max=walk_max, notes=notes)
    if root_sets:
        notes.append("containment edge types are not configured, so the view's "
                     "roots could not bound the search — it read every entity type")

    in_scope = _labels_in_scope(provider, labels, query.scope.entity_types)
    return Plan(_range_units(in_scope, stats, width), notes=notes)


def _containment(provider) -> Tuple[str, ...]:
    try:
        return tuple(sorted(provider._get_containment_edge_types()))
    except Exception:
        return ()


def _labels_in_scope(provider, labels: Sequence[str],
                     entity_types: Optional[Sequence[str]]) -> List[str]:
    """The labels a search without roots reads: the view's entity types —
    or, when it names none, the live ontology's — matched to the graph's
    labels case-insensitively (``_resolve_entity_types_scope``)."""
    wanted = [t for t in (entity_types or []) if t]
    if not wanted:
        wanted = list((getattr(provider, "_entity_type_levels", None) or {}).keys())
    if not wanted:
        return sorted(labels)
    lowered = {t.lower() for t in wanted}
    matched = sorted(lbl for lbl in labels if lbl.lower() in lowered)
    # A stale view config naming none of the live types still searches the
    # data source's own types, as the capped engine did.
    return matched or sorted(
        lbl for lbl in labels
        if lbl.lower() in {t.lower() for t in
                           (getattr(provider, "_entity_type_levels", None) or {})}
    ) or sorted(labels)


async def _label_stats(run: Run, labels: Sequence[str]) -> Dict[str, Tuple[int, int]]:
    """``label -> (count, first node ID)``. ``db.meta.stats()`` answers the
    counts in a millisecond; a label scan's first row is its lowest ID."""
    counts: Dict[str, int] = {}
    res = await run("CALL db.meta.stats() YIELD labels RETURN labels", {})
    row = (res.result_set or [[]])[0]
    if row and isinstance(row[0], dict):
        counts = {str(k): int(v) for k, v in row[0].items()}
    firsts: Dict[str, int] = {}
    if labels:
        union = " UNION ALL ".join(
            f"MATCH (n:`{_sanitize_label(lbl)}`) WITH n LIMIT 1 "
            f"RETURN '{_quote(lbl)}' AS label, ID(n) AS first"
            for lbl in labels
        )
        res = await run(union, {})
        firsts = {str(r[0]): int(r[1]) for r in (res.result_set or []) if r and r[1] is not None}
    return {lbl: (counts.get(lbl, 0), firsts.get(lbl, 0)) for lbl in labels}


def _quote(label: str) -> str:
    return label.replace("\\", "\\\\").replace("'", "\\'")


def _range_units(labels: Sequence[str], stats: Dict[str, Tuple[int, int]],
                 width: int) -> List[Unit]:
    """Each label in bands of about ``width`` of its nodes."""
    total = sum(c for c, _ in stats.values())
    units: List[Unit] = []
    for i, label in enumerate(labels):
        count, first = stats.get(label, (0, 0))
        exclude = tuple(labels[:i])
        if count == 0:
            # A label the schema remembers but no node carries (labels are
            # never forgotten) — there is nothing to read under it.
            continue
        if count <= width:
            units.append(Unit("range", label, exclude=exclude, size=max(1, count),
                              span=max(total, count)))
            continue
        pieces = math.ceil(count / width)
        # Assume the label's IDs spread evenly from its first to the top of
        # the graph's; the open-ended last band covers whatever lies past.
        span = max(count, total - first)
        step = max(1, math.ceil(span / pieces))
        for k in range(pieces):
            lo = None if k == 0 else first + k * step
            hi = None if k == pieces - 1 else first + (k + 1) * step
            units.append(Unit("range", label, lo, hi, exclude=exclude,
                              size=max(1, count // pieces),
                              span=0 if hi is not None else max(step, total - (lo or 0))))
    return units


def _by_words(predicate) -> bool:
    """Whether ``predicate`` holds a search by words."""
    return any(isinstance(p, TextPredicate) and p.match == "fulltext"
               for _, p in _collect_text_leaves(predicate))


async def _resolve_clamps(run: Run, labels: Sequence[str], root_sets: List[List[str]],
                          containment: Tuple[str, ...], notes: List[str]
                          ) -> Optional[List[List[int]]]:
    """Each URN set's node IDs, found per label through the urn index.
    None when a set names nothing that exists — nothing can descend from it.
    """
    if not root_sets or not containment:
        return []
    clamps: List[List[int]] = []
    for urns in root_sets:
        ids = await _ids_of(run, labels, urns)
        if not ids:
            notes.append("the search's roots are not in the graph, so nothing is inside them")
            return None
        clamps.append(ids)
    return clamps


async def _ids_of(run: Run, labels: Sequence[str], urns: Sequence[str]) -> List[int]:
    """The node IDs of ``urns``. Half a reply's rows at a time: a node read
    under two of the labels answers twice."""
    if not labels or not urns:
        return []
    union = " UNION ALL ".join(
        f"MATCH (r:`{_sanitize_label(lbl)}`) WHERE {_ident_match(_pinned_identity(), 'r', '_urns')} "
        "RETURN ID(r) AS id"
        for lbl in labels
    )
    urns = list(urns)
    step = REPLY_ROWS_MAX // 2
    ids = set()
    for i in range(0, len(urns), step):
        res = await run(union, {"_urns": urns[i:i + step]})
        ids.update(int(r[0]) for r in (res.result_set or []) if r and r[0] is not None)
    return sorted(ids)


async def _rooted_plan(run: Run, clamps: List[List[int]], depths: List[int], stats,
                       labels, containment, *, width: int, walk_max: int,
                       notes: List[str]) -> Plan:
    """``depths``: how far below its roots each of ``clamps`` reaches."""
    rel = _rel(containment)
    total = sum(c for c, _ in stats.values())
    limit = min(walk_max, max(width, total // 8))
    probes: List[int] = []
    for ids, depth in zip(clamps, depths):
        probes.append(await _walk_size(run, ids, rel, depth, limit) if limit else limit + 1)
    anchor = min(range(len(clamps)), key=lambda i: (probes[i], len(clamps[i])))
    others = [c for i, c in enumerate(clamps) if i != anchor]
    other_depths = [d for i, d in enumerate(depths) if i != anchor]
    if probes[anchor] <= limit:
        # Small enough to walk in one statement; the other sets clamp it.
        return Plan([Unit("walk", roots=clamps[anchor], size=max(1, probes[anchor]),
                          depth=depths[anchor])], others, notes, other_depths)
    if len(clamps[anchor]) <= CLAMP_MAX_ROOTS:
        return Plan(_range_units(sorted(labels), stats, width), clamps, notes, list(depths))
    roots = await _outermost(run, clamps[anchor], rel, depths[anchor])
    buckets = [roots[i:i + WALK_BUCKET_ROOTS] for i in range(0, len(roots), WALK_BUCKET_ROOTS)]
    per = max(1, total // max(1, len(buckets)))
    return Plan([Unit("walk", roots=b, size=per, depth=depths[anchor]) for b in buckets],
                others, notes, other_depths)


async def _member_plan(run: Run, members, query, root_sets: List[List[str]], depths: List[int],
                       stats, labels: Sequence[str], containment: Tuple[str, ...], *,
                       width: int, walk_max: int, notes: List[str]) -> Plan:
    """A view whose members are too many to list as its roots: the members,
    ``MEMBER_CHUNK`` at a time where the view keeps them (``members`` units),
    and its listed roots — the entries people placed and the members kept
    whole — read as any view's roots are. What lies under those roots is
    theirs to read (``Unit.outside``), so nothing is read twice; the query's
    own "inside" sets hold both (``Unit.clamps``)."""
    listed = bool(query.scope.root_urns)          # then the first set is the view's roots
    own, own_depths = (root_sets[1:], depths[1:]) if listed else (root_sets, depths)
    clamps = await _resolve_clamps(run, labels, own, containment, notes)
    if clamps is None:
        return Plan([], notes=notes)
    roots = await _ids_of(run, labels, root_sets[0]) if listed else []
    if roots and containment:
        plan = await _rooted_plan(run, [roots, *clamps], [depths[0], *own_depths], stats,
                                  labels, containment, width=width, walk_max=walk_max,
                                  notes=notes)
    else:
        # Nothing contains anything: the roots are only the entities they name.
        plan = Plan([Unit("ids", roots=roots, size=len(roots))] if roots else [], notes=notes)
    first = len(plan.clamps)
    under = roots if containment else []
    plan.units = [replace(u, clamps=list(range(first))) for u in plan.units]
    plan.clamps = [*plan.clamps, *clamps, *([under] if under else [])]
    plan.clamp_depths = [*plan.clamp_depths, *own_depths, *([depths[0]] if under else [])]
    held = list(range(first, first + len(clamps)))
    outside = first + len(clamps) if under else None
    for bucket, (count, end) in sorted((await members.counts()).items()):
        # Members whose type was not read (an answer restored or imported, until
        # its next update) are looked for under every label, as the canvas's are.
        each = [bucket] if bucket in labels else [] if bucket else sorted(labels)
        for i, label in enumerate(each):
            plan.units += [
                Unit("members", label, lo, min(end, lo + MEMBER_CHUNK),
                     exclude=() if bucket else tuple(each[:i]),
                     size=max(1, count * (min(end, lo + MEMBER_CHUNK) - lo) // end // len(each)),
                     clamps=held, outside=outside, bucket=None if bucket else "")
                for lo in range(0, end, MEMBER_CHUNK)]
    notes.append(f"This view has {members.count:,} members: the search reads the members "
                 "themselves, and everything inside the ones kept whole.")
    return plan


def _rel(containment: Sequence[str]) -> str:
    return "|".join(_sanitize_label(t) for t in containment)


async def reach_plan(run: Run, provider, query, compiler, labels: Sequence[str],
                     containment: Tuple[str, ...], *, width: int,
                     notes: List[str], members=None) -> Optional[Plan]:
    """Read only what the first hoisted lineage walk reaches.

    "What X feeds" asked of a view of millions means, read the usual way,
    every candidate walking its own routes back towards X. Here the walk
    runs once, out from X — or from everything inside X — and the entities
    it reaches that are in scope become ``ids`` units, which leave that
    walk's continuation out: they are exactly the candidates it keeps (the
    same walk, ``within_hops_walk``, from the other end).

    None — read the scope as usual — when there is no such walk, or it
    starts from more than ``REACH_ANCHORS_MAX`` entities, reaches more than
    ``REACH_MAX`` or runs out of time. A relationship traced from its far
    end plans the search instead (``trace_plan``)."""
    if compiler.hoisted_trace is not None:
        return await trace_plan(run, provider, query, compiler, labels, containment,
                                width=width, notes=notes, members=members)
    entries = compiler.hoisted_within_hops
    if not entries or not entries[0]["edge_types"]:
        return None
    entry = entries[0]
    try:
        anchors = await _anchor_ids(run, labels, entry)
        if anchors is None:
            return None
        if not anchors:
            notes.append("the entities the query names are not in the graph, "
                         "so nothing is related to them")
            return Plan([], notes=notes)
        reached = await _reached_ids(run, anchors, entry, compiler.params)
        if reached is None:
            return None
        ids = await _in_scope(run, provider, query, compiler, labels, containment, reached,
                              members)
    except Exception as exc:                                  # noqa: BLE001
        if not _timed_out(exc):
            raise
        return None
    return Plan([Unit("ids", roots=chunk, size=len(chunk), satisfies=0)
                 for chunk in (ids[i:i + width] for i in range(0, len(ids), max(1, width)))],
                notes=notes)


async def trace_plan(run: Run, provider, query, compiler, labels: Sequence[str],
                     containment: Tuple[str, ...], *, width: int,
                     notes: List[str], members=None) -> Plan:
    """Read only what the relationship traced from its far end reaches.

    Past the hops a candidate tests itself, "fed within ten hops by an
    uncertified dataset" can't be asked of every candidate: its routes
    multiply with each hop. So the entities the far end matches are found
    across the data source, a band of a label at a time; the walk runs once,
    out from them (``_reached_ids`` — ``within_hops_walk``, as from named
    entities); and the entities it reaches that are in scope become ``ids``
    units, which are the relationship's whole test. There is no reading the
    scope the usual way instead: past ``REACH_ANCHORS_MAX`` matches,
    ``REACH_MAX`` entities reached or a statement's time, it is refused."""
    trace, hops = compiler.hoisted_trace, compiler.trace_beyond
    try:
        anchors = await _far_end_ids(run, labels, trace, compiler.params, width)
        if anchors is None:
            raise CompileError(
                f"More than {REACH_ANCHORS_MAX:,} entities match the far end this search "
                f"follows more than {hops} hops to — narrow what it matches, or follow at "
                f"most {hops} hops.")
        reached = await _reached_ids(run, anchors, trace, compiler.params) if anchors else []
        if reached is None:
            raise CompileError(
                f"Following more than {hops} hops from what this search's far end matches "
                f"reaches more than {REACH_MAX:,} entities — narrow what it matches, or "
                f"follow fewer hops.")
        ids = await _in_scope(run, provider, query, compiler, labels, containment, reached,
                              members)
    except Exception as exc:                                  # noqa: BLE001
        if not _timed_out(exc):
            raise
        raise CompileError(
            f"Following more than {hops} hops from what this search's far end matches took "
            "too long — narrow what it matches, or follow fewer hops.") from exc
    if not anchors:
        notes.append("nothing in the data source matches the far end the search follows "
                     "lineage to, so nothing is related to it")
    return Plan([Unit("ids", roots=chunk, size=len(chunk))
                 for chunk in (ids[i:i + width] for i in range(0, len(ids), max(1, width)))],
                notes=notes)


async def _far_end_ids(run: Run, labels: Sequence[str], trace: Dict[str, Any],
                       params: Dict[str, Any], width: int) -> Optional[List[int]]:
    """The node IDs of every entity a traced relationship's far end
    matches: under each label its condition can hold (``types``), in bands
    of about ``width`` nodes — so no statement holds a query thread long.
    None past ``REACH_ANCHORS_MAX``."""
    wanted = set(trace.get("types") or ())
    scanned = sorted(lbl for lbl in labels if not wanted or lbl.lower() in wanted)
    stats = await _label_stats(run, scanned)
    tail = tail_clauses(list(trace["far_end"]))
    ids: set = set()
    for unit in _range_units(scanned, stats, width):
        conds: List[str] = []
        bounds: Dict[str, Any] = {}
        if unit.lo is not None:
            conds.append("ID(n) >= $_lo")
            bounds["_lo"] = unit.lo
        if unit.hi is not None:
            conds.append("ID(n) < $_hi")
            bounds["_hi"] = unit.hi
        if unit.exclude:
            conds.append("NOT (" + " OR ".join(
                f"n:`{_sanitize_label(lbl)}`" for lbl in unit.exclude) + ")")
        conds.append(f"{_ident_of(_pinned_identity(), 'n')} IS NOT NULL")
        res = await run(
            f"MATCH (n:`{_sanitize_label(unit.label or '')}`) WHERE {' AND '.join(conds)} "
            f"{tail} WITH n LIMIT $_lim RETURN collect(ID(n))",
            {**params, **bounds, "_lim": REACH_ANCHORS_MAX + 1 - len(ids)},
        )
        ids |= _collected(res)
        if len(ids) > REACH_ANCHORS_MAX:
            return None
    return sorted(ids)


def _timed_out(exc: BaseException) -> bool:
    """A statement that ran out of time — the walk is then too big to plan by."""
    return isinstance(exc, (asyncio.TimeoutError, TimeoutError)) or "timed out" in str(exc).lower()


async def _anchor_ids(run: Run, labels: Sequence[str], entry: Dict[str, Any]
                      ) -> Optional[List[int]]:
    """The node IDs the walk starts from: the named entities, or what lies
    their groups' levels below them — above them, for a group ``up`` (their
    parents, their ancestors). None past ``REACH_ANCHORS_MAX``."""
    groups = entry.get("groups") or [{"urns": entry["urns"], "lo": 0, "hi": 0}]
    rel = _rel(entry.get("containment") or ())
    ids: set = set()
    for group in groups:
        roots = await _ids_of(run, labels, group["urns"])
        if roots and int(group["hi"]) == 0:
            ids.update(roots)
        elif roots:
            levels = f"[:{rel}*{int(group['lo'])}..{int(group['hi'])}]"
            step = f"(_a)-{levels}->(_w)" if group.get("up") else f"(_w)-{levels}->(_a)"
            # From level 2, a route that passes no entity twice: FalkorDB
            # follows trails, so a loop would bring one in.
            if int(group["lo"]) > 1:
                step = f"_ap = {step} WHERE {_distinct_nodes('_ap', '_ap')}"
            res = await run(
                "UNWIND $_ids AS _wi MATCH (_w) WHERE ID(_w) = _wi "
                f"MATCH {step} "
                "WITH DISTINCT _a LIMIT $_lim RETURN collect(ID(_a))",
                {"_ids": roots, "_lim": REACH_ANCHORS_MAX + 1},
            )
            ids.update(_collected(res))
        if len(ids) > REACH_ANCHORS_MAX:
            return None
    return sorted(ids)


def _walked(m) -> bool:
    """A condition the scope's own walk already bounds: an "inside" in the
    top-level AND, or a relative up the tree that is a named entity — what
    the compiler hoists as roots (``_Compiler._anchorable``)."""
    return m.kind == "descendantOf" or (
        m.kind == "related" and m.axis in ("parent", "ancestor", "root")
        and m.quantifier == "any" and m.count is None
        and m.where is not None and m.where.kind == "is")


async def named_plan(run: Run, provider, query, compiler, labels: Sequence[str],
                     containment: Tuple[str, ...], *, width: int,
                     notes: List[str], members=None) -> Optional[Plan]:
    """The entities a condition in the query's top-level AND names — an
    ``is``, above one (its parent, its ancestors), or an OR of those and
    "inside one" (``anchor_groups``) — as ``ids`` units: found from them,
    by ID and up or down the tree, not in every label's bands. Each is still
    tested by the whole query. None — read the scope as usual — when none
    names entities the scope's own walk doesn't already bound (``_walked``),
    or they're more than ``REACH_ANCHORS_MAX`` or a statement's time can
    find."""
    groups = next((g for m in _conjuncts(query.predicate) if not _walked(m)
                   for g in [anchor_groups(m)] if g is not None), None)
    if groups is None or (not containment and any(g.hi != 0 for g in groups)):
        return None
    depth = int(query.scope.max_depth or 12)
    entry = {"groups": [{"urns": _ref_urns(g.refs, "a search's condition"), "lo": g.lo,
                         "hi": depth if g.hi is None else g.hi,
                         **({"up": True} if g.up else {})} for g in groups],
             "containment": list(containment)}
    try:
        ids = await _anchor_ids(run, labels, entry)
        if ids is None:
            return None
        ids = await _in_scope(run, provider, query, compiler, labels, containment, ids, members)
    except Exception as exc:                                  # noqa: BLE001
        if not _timed_out(exc):
            raise
        return None
    return Plan([Unit("ids", roots=ids[i:i + width], size=len(ids[i:i + width]))
                 for i in range(0, len(ids), max(1, width))], notes=notes)


async def _reached_ids(run: Run, anchors: List[int], entry: Dict[str, Any],
                       params: Dict[str, Any]) -> Optional[List[int]]:
    """Every entity the walk reaches from ``anchors``, or None past
    ``REACH_MAX``. ``params``: the compiler's — the edge filter's values."""
    pattern, conds = within_hops_walk(entry, 0)
    where = (" WHERE " + " AND ".join(conds)) if conds else ""
    reached: set = set()
    for i in range(0, len(anchors), REACH_STEP):
        res = await run(
            "UNWIND $_anchors AS _ai MATCH (anchor) WHERE ID(anchor) = _ai "
            f"MATCH {pattern}{where} WITH DISTINCT n LIMIT $_lim RETURN collect(ID(n))",
            {**params, "_anchors": anchors[i:i + REACH_STEP], "_lim": REACH_MAX + 1},
        )
        reached |= _collected(res)
        if len(reached) > REACH_MAX:
            return None
    return sorted(reached)


def _collected(res) -> set:
    """The IDs a ``RETURN collect(ID(…))`` answered. One row however many:
    FalkorDB cuts a reply at ``RESULTSET_SIZE`` rows (10,000 on the stock
    image) without saying so, which one row per ID would hit."""
    rows = res.result_set or []
    return {int(i) for i in ((rows[0][0] if rows and rows[0] else None) or []) if i is not None}


async def _in_scope(run: Run, provider, query, compiler, labels: Sequence[str],
                    containment: Tuple[str, ...], ids: List[int], members=None) -> List[int]:
    """Which of ``ids`` the scope holds — what the scope's own units would
    read: a searchable label (one the view's entity types name, when the
    scope has no roots), on the canvas in ``visible`` mode, and inside each
    root set within its depth. ``members`` (a view whose members are too many
    to list as roots): a member is in the view as much as what lies under
    its roots — the first set, when it lists any."""
    root_sets, depths = _scope_urn_sets_with_depths(query, compiler)
    listed = members is not None and bool(query.scope.root_urns)
    visible = (set(query.scope.visible_urns or ())
               if query.scope.scope_mode == "visible" and query.scope.visible_urns else None)
    clamps: List[set] = []
    if root_sets and containment:
        for i, urns in enumerate(root_sets):
            found = await _ids_of(run, labels, urns)
            if not found and not (listed and i == 0):
                return []                    # nothing is inside roots that aren't there
            clamps.append(set(found))
        allowed = set(labels)
    elif visible is not None or members is not None:
        allowed = set(labels)
    else:
        allowed = set(_labels_in_scope(provider, labels, query.scope.entity_types))
    rel = _rel(containment)
    deepest = max(depths) if clamps else 0
    n_of = _ident_of(_pinned_identity(), "n")
    up = (f"OPTIONAL MATCH _sp = (n)<-[:{rel}*0..{int(deepest)}]-(_r) "
          f"RETURN ID(n), {n_of}, labels(n), collect([ID(_r), length(_sp)])"
          if clamps else f"RETURN ID(n), {n_of}, labels(n), []")
    roots = set(query.scope.root_urns or ()) if members is not None else set()
    kept: List[int] = []
    step = 5_000
    for i in range(0, len(ids), step):
        res = await run(f"UNWIND $_ids AS _ii MATCH (n) WHERE ID(n) = _ii {up}",
                        {"_ids": ids[i:i + step]})
        # An identity as the client holds it: text (a mapped one may be stored otherwise).
        rows = [(r[0], _identity_str(r[1]), *r[2:]) for r in res.result_set or []]
        held = (await members.holds([r[1] for r in rows if r[1] is not None])
                if members is not None else set())
        for nid, urn, node_labels, ancestors in rows:
            if urn is None or not allowed.intersection(node_labels or ()):
                continue
            if visible is not None and urn not in visible:
                continue
            inside = [any(a and a[0] in clamp and a[1] <= depth for a in ancestors or ())
                      for clamp, depth in zip(clamps, depths)]
            if members is not None:
                # Under (or one of) the view's roots, or a member of it.
                under = inside.pop(0) if listed and clamps else urn in roots
                if not (under or urn in held):
                    continue
            if all(inside):
                kept.append(int(nid))
    return sorted(kept)


async def _walk_size(run: Run, ids: List[int], rel: str, max_depth: int, limit: int) -> int:
    """How many nodes the roots contain, counting no further than
    ``limit + 1`` — a bounded walk stops early (57 ms to learn a 1M
    subtree has more than 50k nodes)."""
    res = await run(
        "UNWIND $_ids AS _wi MATCH (_w) WHERE ID(_w) = _wi "
        f"MATCH (_w)-[:{rel}*0..{int(max_depth)}]->(n) "
        "WITH DISTINCT n LIMIT $_lim RETURN count(n)",
        {"_ids": ids, "_lim": limit + 1},
    )
    rs = res.result_set or []
    return int(rs[0][0]) if rs and rs[0] else 0


async def _outermost(run: Run, ids: List[int], rel: str, max_depth: int) -> List[int]:
    """The roots that are not inside another root — the rest add nothing
    but a second count of the same nodes."""
    res = await run(
        "UNWIND $_ids AS _wi MATCH (_w) WHERE ID(_w) = _wi "
        f"OPTIONAL MATCH (_w)<-[:{rel}*1..{int(max_depth)}]-(_a) "
        "RETURN ID(_w), collect(ID(_a))",
        {"_ids": ids},
    )
    roots = set(ids)
    return sorted(int(r[0]) for r in (res.result_set or [])
                  if not any(a in roots for a in (r[1] or []) if a is not None))


async def read_members(unit: Unit, ctx: Context) -> Unit:
    """A ``members`` unit with its URNs, read now from where the view keeps
    them (``Context.members``): a session holds the band it reads, never the
    URNs. Any other unit as it is."""
    if unit.kind != "members":
        return unit
    label = unit.label if unit.bucket is None else unit.bucket
    return replace(unit, urns=await ctx.members.read(label or "", unit.lo or 0, unit.hi or 0))


async def expand_unit(unit: Unit, ctx: Context, run, timeout_s: float
                      ) -> Optional[List[Unit]]:
    """A unit ``split`` can't cut, read one level down instead — or None.

    * A single root's subtree: the root itself, and its children walked
      one level less deep. Containment is a tree (``_rooted_plan``), so the
      two hold every node of the subtree once, and the children's walk
      splits as any walk of many roots does.
    * What is visible on the canvas, under one label: its URNs, halved.

    ``run(cypher, params, timeout_s)`` executes one statement."""
    if unit.kind == "visible" and unit.urns is None and len(ctx.visible or []) > 1:
        return replace(unit, urns=list(ctx.visible or [])).split()
    if unit.kind != "walk" or len(unit.roots or []) != 1 or not ctx.containment:
        return None
    depth = unit.depth if unit.depth is not None else ctx.max_depth
    if depth < 1:
        return None
    root = unit.roots[0]
    res = await run(f"MATCH (_w)-[:{_rel(ctx.containment)}]->(_c) WHERE ID(_w) = $_root "
                    "RETURN collect(ID(_c))", {"_root": root}, timeout_s)
    children = sorted(_collected(res))
    if not children or len(children) > REACH_MAX:
        return None
    rest = max(1, unit.size - 1)
    # One level down from the last: the children themselves (a walk's
    # depth of 0 reads as the scope's in ``match_statement``).
    below = (replace(unit, kind="ids", roots=children, depth=None, size=rest) if depth == 1
             else replace(unit, roots=children, depth=depth - 1, size=rest))
    return [replace(unit, kind="ids", roots=[root], depth=None, size=1), below]


async def describe_unit(unit: Unit, run) -> Optional[str]:
    """The one entity a unit that can't be cut reads, as a person names it
    — "“orders” (dataset)" — or None for anything else, or when it can't be
    read either. A walk is its root and what is inside it."""
    ident = _pinned_identity()
    n_of = _ident_of(ident, "n")
    if unit.kind == "visible" and unit.urns and len(unit.urns) == 1:
        cypher = (f"MATCH (n:`{_sanitize_label(unit.label or '')}`) "
                  f"WHERE {_ident_match(ident, 'n', '_u', '=')} "
                  f"RETURN n.displayName, {n_of}, labels(n)[0] LIMIT 1")
        params: Dict[str, Any] = {"_u": unit.urns[0]}
    elif unit.kind in ("walk", "ids") and len(unit.roots or []) == 1:
        cypher = f"MATCH (n) WHERE ID(n) = $_id RETURN n.displayName, {n_of}, labels(n)[0]"
        params = {"_id": unit.roots[0]}
    elif unit.kind == "range" and unit.hi is not None and unit.hi - (unit.lo or 0) == 1:
        cypher = (f"MATCH (n:`{_sanitize_label(unit.label or '')}`) WHERE ID(n) = $_id "
                  f"RETURN n.displayName, {n_of}, labels(n)[0]")
        params = {"_id": unit.lo or 0}
    else:
        return None
    try:
        rows = (await run(cypher, params, 5.0)).result_set or []
    except Exception:                                   # noqa: BLE001 — named or not, it is left out
        return None
    if not rows or not (rows[0][0] or rows[0][1]):
        return None
    name, urn, label = rows[0]
    named = f"“{name or urn}”" + (f" ({label})" if label else "")
    return f"{named} and what’s inside it" if unit.kind == "walk" else named


# ---------------------------------------------------------------------------
# Statements
# ---------------------------------------------------------------------------

def match_statement(unit: Unit, ctx: Context, clamps: List[List[int]]
                    ) -> Tuple[str, Dict[str, Any]]:
    """The statement up to ``n``: every match of this unit, once each, with
    the predicate's parameters bound."""
    params: Dict[str, Any] = dict(ctx.params)
    rel = _rel(ctx.containment)
    where = [] if ctx.where in ("", "true") else [grouped(ctx.where)]
    ident = _pinned_identity()
    held = f"{_ident_of(ident, 'n')} IS NOT NULL"       # an entity the client can name
    if unit.kind == "walk":
        params["_walk"] = list(unit.roots or [])
        head = ("UNWIND $_walk AS _wi MATCH (_w) WHERE ID(_w) = _wi "
                f"MATCH (_w)-[:{rel}*0..{int(unit.depth or ctx.max_depth)}]->(n) "
                "WITH DISTINCT n "
                "WHERE " + " AND ".join([held] + where))
    elif unit.kind == "ids":
        params["_ids"] = list(unit.roots or [])
        head = ("UNWIND $_ids AS _ii MATCH (n) WHERE ID(n) = _ii AND "
                + " AND ".join([held] + where))
    else:
        conds: List[str] = []
        if unit.kind in ("visible", "members"):
            conds.append(_ident_match(ident, "n", "_visible"))
            params["_visible"] = list(unit.urns if unit.urns is not None else ctx.visible or [])
        else:
            if unit.lo is not None:
                conds.append("ID(n) >= $_lo")
                params["_lo"] = unit.lo
            if unit.hi is not None:
                conds.append("ID(n) < $_hi")
                params["_hi"] = unit.hi
        if unit.exclude:
            conds.append("NOT (" + " OR ".join(
                f"n:`{_sanitize_label(lbl)}`" for lbl in unit.exclude) + ")")
        conds.append(held)
        head = (f"MATCH (n:`{_sanitize_label(unit.label or '')}`) WHERE "
                + " AND ".join(conds + where))
    parts = [head]
    for i, ids in enumerate(clamps):
        depth = ctx.clamp_depths[i] if i < len(ctx.clamp_depths) else ctx.max_depth
        if i == unit.outside:
            # Projected first: FalkorDB can't read a pattern comprehension in a
            # WITH's own WHERE.
            parts.append(f"WITH n, [(n)<-[:{rel}*0..{int(depth)}]-(_q{i}) | ID(_q{i})] AS _a{i} "
                         f"WHERE NOT ANY(_o{i} IN _a{i} WHERE _o{i} IN $_roots{i})")
        elif unit.clamps is None or i in unit.clamps:
            parts.append(f"WITH n MATCH (n)<-[:{rel}*0..{int(depth)}]-(_r{i}) "
                         f"WHERE ID(_r{i}) IN $_roots{i} WITH DISTINCT n")
        else:
            continue
        params[f"_roots{i}"] = list(ids)
    if ctx.hop_parts:
        parts.extend(p for i, p in enumerate(ctx.hop_parts) if i != unit.satisfies)
    elif ctx.within_hops:
        parts.append(ctx.within_hops)
    if ctx.tail:
        parts.append(tail_clauses(list(ctx.tail)))
    return " ".join(parts), params


def page_statements(unit: Unit, ctx: Context, clamps: List[List[int]], k: int
                    ) -> List[Tuple[str, Dict[str, Any], str]]:
    """``(cypher, params, yields)`` giving this unit's exact count and its
    first ``k`` rows; ``yields`` is ``both``, ``count`` or ``rows``.

    A range or visible unit does both in one statement: ``ORDER BY`` on a
    ``WITH``, then ``count(*)`` and the ordered ``collect`` — never slower
    than two statements, and the collect holds at most one chunk (§6). A
    walk's subtree can be far larger than a chunk, so it counts and ranks
    in two statements, each in bounded memory.
    """
    head, params = match_statement(unit, ctx, clamps)
    sort = ctx.sort
    params.update(sort.params)
    params["_k"] = int(k)
    ranked = f"{head} WITH n, {sort.projection()} ORDER BY {sort.order_by()}"
    aliases = ", ".join(sort.aliases)
    if unit.kind == "walk":
        return [
            (f"{head} RETURN count(n)", dict(params), "count"),
            (f"{ranked} LIMIT $_k RETURN {aliases}", dict(params), "rows"),
        ]
    return [(f"{ranked} WITH count(*) AS _c, collect([{aliases}]) AS _rows "
             "RETURN _c, _rows[..$_k]", params, "both")]


def count_statement(unit: Unit, ctx: Context, clamps: List[List[int]]
                    ) -> Tuple[str, Dict[str, Any]]:
    """This unit's exact count, and nothing else — a rule's total."""
    head, params = match_statement(unit, ctx, clamps)
    return f"{head} RETURN count(n)", params


def raw_probe_statement(unit: Unit, ctx: Context, after: int = -1
                        ) -> Tuple[str, Dict[str, Any]]:
    """The ids and raw JSON of this unit's nodes that may keep one of the
    predicate's keys raw — the unit's nodes alone: the predicate, the scope's
    clamps and hops belong to the statements that use the answer. A page of
    ``REPLY_ROWS_MAX`` past node ``after``: a unit may hold more."""
    head, params = match_statement(
        unit, replace(ctx, where="", params={}, within_hops="", tail=()), [])
    cond, cond_params = probe_condition(ctx.raw_leaves)
    params.update(cond_params, _rawafter=after, _rawpage=REPLY_ROWS_MAX)
    return (f"{head} WITH n WHERE ({cond}) AND ID(n) > $_rawafter "
            "WITH n ORDER BY ID(n) LIMIT $_rawpage RETURN ID(n), n.propertiesRaw", params)


def tally_statement(unit: Unit, ctx: Context, clamps: List[List[int]], after: int = -1
                    ) -> Tuple[str, Dict[str, Any]]:
    """Every containment ancestor of this unit's matches, with how many of
    them it holds per entity type — the canvas's "N matches inside" badges,
    one unit at a time instead of one statement over every match.
    ``count(DISTINCT n)``: a match reached down two paths counts once; the
    units partition the scope, so the sums across units are exact.

    A page of ``REPLY_ROWS_MAX`` ancestors past ancestor ``after``, each with
    its ``[entity type, count]`` pairs: a large unit's matches sit in more
    containers than one reply holds."""
    head, params = match_statement(unit, ctx, clamps)
    rel = _rel(ctx.containment)
    params.update(_tallyafter=after, _tallypage=REPLY_ROWS_MAX)
    return (f"{head} WITH n MATCH (_c)-[:{rel}*1..{int(ctx.max_depth)}]->(n) "
            "WHERE ID(_c) > $_tallyafter "
            "WITH _c, labels(n)[0] AS _et, count(DISTINCT n) AS _k "
            "WITH _c, collect([_et, _k]) AS _per ORDER BY ID(_c) LIMIT $_tallypage "
            f"RETURN ID(_c), {_ident_of(_pinned_identity(), '_c')}, _c.displayName, labels(_c)[0], _per",
            params)


def after_statement(unit: Unit, ctx: Context, clamps: List[List[int]], k: int,
                    after: Sequence[Any]) -> Tuple[str, Dict[str, Any]]:
    """This unit's first ``k`` rows strictly after ``after`` — a later page."""
    head, params = match_statement(unit, ctx, clamps)
    sort = ctx.sort
    cond, after_params = sort.after(after)
    params.update(sort.params)
    params.update(after_params)
    params["_k"] = int(k)
    aliases = ", ".join(sort.aliases)
    # A WITH's WHERE comes after its ORDER BY and LIMIT, so it would filter
    # the page instead of what the page is taken from: filter first, then
    # order in a second WITH.
    return (f"{head} WITH n, {sort.projection()} WHERE {cond} "
            f"WITH {aliases} ORDER BY {sort.order_by()} LIMIT $_k RETURN {aliases}",
            params)


def within_hops(compiler) -> Tuple[str, Dict[str, Any], Tuple[str, ...]]:
    """The predicate's ``withinHops`` anchors as continuations — the capped
    engine's own (``_build_within_hops_continuation``) — and the same one
    walk at a time (``Context.hop_parts``)."""
    fragment, _, _ = _build_within_hops_continuation(
        compiler.hoisted_within_hops, compiler._param_counter,
    )
    # The parts' parameters: every walk's, even when one over no edges cuts
    # the joined fragment short.
    parts, params, _ = within_hops_parts(compiler.hoisted_within_hops, compiler._param_counter)
    return fragment, params, tuple(parts)
