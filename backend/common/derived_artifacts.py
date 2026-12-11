"""Derived in-graph artifacts — the platform's own output, not source data.

The aggregation pipeline, the versioning projector and the dedicated-projection
scaffolding all write bookkeeping into the very graphs they maintain. Those
writes are OURS: they are not entities a user ingested, they carry no ontology
meaning, and every surface that enumerates "what is in this graph" has to leave
them out or it reports the platform back to the user as if it were their data.

Getting this wrong is not cosmetic, and it has bitten twice:

* ``versioning/reconcile.falkor_counts`` once excluded only ``_GVRollupMeta``,
  so after ANY aggregation job the node count came back one high, the verify
  reported "extra entities vs committed main", and the projection watermark
  was pinned until a human rebuilt by hand.
* ``get_stats``/``get_counts_fast`` never excluded any of them, so ``_AggMeta``
  reached the profiling snapshots. Because the aggregation pipeline MERGEs it
  per run while projection seeds and purges wipe it, it toggles 1 → 0 → 1 —
  and every dip raised a SEVERE ``type_gone`` finding plus a notification
  ("<source>: _AggMeta is gone"). The same unfiltered counts also fed the
  aggregation drift fingerprint, so a rebuild moved the baseline it was
  measured against and reported itself as drift.

Both were one missing copy of one list. Hence: **ONE definition, here**,
imported by everything that needs it — providers, repositories, the aggregation
reconciler, and the versioning package (which re-exports it for its own
callers). Adding an artifact means adding it here, once.

Membership is EXACT, not a ``_``-prefix rule. These are our own writes with
known spellings, while a customer's graph may legitimately contain a label of
its own that starts with an underscore — and that is their data, which must
keep showing up as theirs.
"""
from __future__ import annotations

from typing import Dict, Iterable, Mapping


#: The stamp of the Graph board's stored helpers: one node in each key a newer build keeps them
#: in, saying whether readers may trust them. This build keeps none: it leaves the stamp's node
#: alone, and marks it dirty whenever it writes a key the platform owns
#: (:data:`HELPER_META_MARK_DIRTY`).
HELPER_META_LABEL = "_GVHelperMeta"

#: In-graph bookkeeping NODES: the projector's rollup watermark, the
#: aggregation pipeline's run stamp, the dedicated-projection scaffolding,
#: the writers' property-name reserve, the projector's pass marker
#: (``_GVProjMeta {seq, epoch}``, the last write of every publishing pass),
#: and the board helpers' stamp.
#:
#: ``_PropReserve`` is the carrier the writers create, stamp with every
#: platform-owned property name and delete again in the next statement (see
#: ``reserve_platform_property_names``). The NODE is therefore only ever
#: seen when a run dies between the two statements. The LABEL is not: a
#: FalkorDB node schema is created on first write and never removed —
#: ``db.labels()`` walks the schema table, not the rows — so once the
#: writers have touched a graph, ``_PropReserve`` is in its label catalogue
#: for good, with no rows behind it. Every catalogue-driven surface has to
#: exclude it, count or no count, and this list is what they all filter on —
#: which is the whole reason the two incidents above happened.
DERIVED_LABELS: tuple = ("_GVRollupMeta", "_AggMeta", "_Projection", "_PropReserve",
                         "_GVProjMeta", HELPER_META_LABEL)

#: The board's stored helpers, which a newer build keeps on the entity nodes of a key the platform
#: owns: child and parent counts, a parent's generation, and the name's split words. Reserved node
#: keys (``falkordb_provider._RESERVED_NODE_KEYS`` spells them out, as a literal the front end's
#: parity test reads; a test holds the two together), never a person's data.
HELPER_NODE_KEYS: tuple = ("gxCc", "gxPc", "gxGen", "gxAlt")

#: The properties of the helpers' stamp: their version, the digest of the containment types they
#: count, the epoch each readiness starts, whether they are ready, whether something made them
#: doubtful, when the stamp last changed, and where a backfill under way goes on from.
HELPER_META_ATTRIBUTE_NAMES: tuple = ("gxVersion", "gxDigest", "gxEpoch", "gxReady", "gxDirty",
                                      "gxAt", "gxCursor")

#: Marks the helpers' stamp dirty, where a key has one: a newer build's readers then count live,
#: and it writes the helpers whole again before they trust them. A key with no stamp is left as it
#: is. This build's writes don't keep the helpers, so it sends this before it writes a key the
#: platform owns (``FalkorProjector._doubt_helpers``, ``FalkorDBProvider.clear_content_caches``).
HELPER_META_MARK_DIRTY = (f"MATCH (m:{HELPER_META_LABEL}) "
                          "SET m.gxDirty = true, m.gxAt = timestamp()")

#: Derived RELATIONSHIP types — materialised rollups, not ingested lineage.
#:
#: Deliberately separate from the labels above, because the two are not
#: excluded in the same places. Rollup volume is a real operational number, so
#: raw stats and edge counts KEEP reporting ``AGGREGATED``; only the profiling
#: surfaces (where it reads as a data-quality anomaly appearing and vanishing)
#: strip it. Never assume one implies the other.
DERIVED_EDGE_TYPES: tuple = ("AGGREGATED",)


def is_derived_label(name: str) -> bool:
    """True when *name* is one of the platform's own bookkeeping node labels."""
    return bool(name) and str(name) in DERIVED_LABELS


def is_derived_edge_type(name: str) -> bool:
    """True when *name* is a materialised (platform-written) relationship type.

    Case-insensitive, unlike :func:`is_derived_label`: the edge type reaches
    callers via ``type(r)`` from stats scans of graphs an external system may
    have loaded, so its casing is not guaranteed to be ours.
    """
    return bool(name) and str(name).upper() in {t.upper() for t in DERIVED_EDGE_TYPES}


def strip_derived_counts(
    counts: Mapping[str, int], *, edges: bool = False,
) -> Dict[str, int]:
    """Copy *counts* without the derived keys.

    ``edges=False`` (default) strips :data:`DERIVED_LABELS` from a node-type
    count map; ``edges=True`` strips :data:`DERIVED_EDGE_TYPES` from an
    edge-type one. Returns a new dict — callers routinely hold the original for
    a separate purpose (an unfiltered total, a digest over raw data), and
    mutating it in place is how those two uses get silently conflated.
    """
    drop = is_derived_edge_type if edges else is_derived_label
    return {k: v for k, v in (counts or {}).items() if not drop(k)}


def derived_edge_total(counts: Mapping[str, int]) -> int:
    """How much of an edge-type count map is the platform's OWN rollup.

    The other side of :func:`strip_derived_counts` with ``edges=True``: that
    one returns everything except the derived types, this one returns the sum
    of exactly those. Same list, same case-insensitive rule, opposite halves —
    so ``derived_edge_total(c) + sum(strip_derived_counts(c, edges=True).values())``
    is ``sum(c.values())`` for any map.

    The profiling surfaces need both: the rollup is not the customer's data
    and must never rank among their relationship types, but its volume is a
    real operational number and a rebuild wiping it is the event people come
    looking for. Stripping it was only ever half an answer.
    """
    return sum(
        int(v or 0) for k, v in (counts or {}).items() if is_derived_edge_type(k)
    )


def not_derived_clause(var: str, labels: Iterable[str] = DERIVED_LABELS) -> str:
    """Cypher predicate excluding every derived label from matches on *var*.

    e.g. ``MATCH (n) WHERE {not_derived_clause('n')} RETURN count(n)``. The
    label list is interpolated, never parameterised, because it is a module
    constant — no caller-supplied value reaches the query text.
    """
    return " AND ".join(f"NOT '{label}' IN labels({var})" for label in labels)
