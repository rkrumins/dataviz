"""The board's stored helpers: what the projector keeps on the nodes of a key it owns, so the
board's reads at scale need not count children or split names live (R6, PS3).

- ``gxCc``: the node's children — each node a containment relationship reaches from it, once
  however many reach it (two containment types between the same two nodes, a legacy parallel
  copy): one card on the board, and what FalkorDB's typed traversals count live (``count(child)``
  takes such copies once).
- ``gxPc``: its parents, counted the same way. A root holds 0.
- ``gxGen``: the node's generation as a parent. It moves in the same statement as anything that
  moves a list of its children: a child added or removed, renamed, re-keyed or re-typed. It starts
  at random, so a parent made again under a reused internal id never matches a list kept for the
  one before it.
- ``gxAlt``: the words of the node's name (``common/name_words.words_field``).

Each is written in the same statement as the change it follows, so a reader part-way through a
window never sees a count that disagrees with the relationships it can see. A node that predates
the helpers holds none of them, and a missing count is never adjusted (null + 1 is null): the
backfill writes them whole.

Only into keys the platform owns, where the projector is the one writer (``owns_falkor_graph``),
and only by a projector given the graph's containment types (``containment_resolver``). Anywhere
else every statement is as it was.

Which relationships contain is the ontology's (``projection_target.resolve_containment_edge_types``),
matched without case in the key's own spelling (:func:`spelling_key`). The types are written
into each statement's text, never passed as a parameter: a quarantined statement is replayed from
its text and its one list parameter alone (``FalkorProjector._quarantine``).

The stamp, one ``_GVHelperMeta`` node per key, says whether readers may trust them: present, of
this version, for these containment types (:attr:`Helpers.digest`), ready and not dirty. A pass
that writes a key without keeping them marks it dirty (:data:`MARK_DIRTY`), and so does one that
keeps other ones than the stamp's (:data:`DOUBT_OTHER`). Readers take them by one rule,
:func:`helpers_ready`.

A relationship moves a count only where it is the first containment between its two nodes (a
create) or the last (a delete). Each statement reads how many join them before it writes — grouped
by the two nodes, so rows repeated or relationships of two types count once — and never reads its
own writes back.

The statements' forms were proven on FalkorDB 4.18 against a recount: re-sent rows, a shared
child, a self-loop, parallel copies, two containment types between the same two nodes, a parent
with null counts, a repeated id, a node deleted with its child in one batch, and a hub's
relationships deleted a page at a time. Two things it showed shape them: a pattern comprehension
is bound with ``WITH`` before a ``FOREACH`` reads it, and two comprehensions in one statement take
names of their own (sharing ``x`` and ``r``, the second came back empty).
"""
from __future__ import annotations

import hashlib
import os
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Iterable, Optional, Tuple

from backend.common.derived_artifacts import HELPER_META_LABEL

#: Bumped when what the helpers mean, or how they are written, changes: a stamp of another
#: version is not trusted, and the backfill writes them again.
HELPERS_VERSION = 2

#: Both marks below return whether the stamp was one readers trusted until then (ready and
#: clean): they are told when it was (:func:`turned`).
_MARK = ("WITH m, m.gxReady = true AND m.gxDirty = false AS was "
         "SET m.gxDirty = true, m.gxAt = timestamp() RETURN was")

#: Marks the key's stamp dirty, if it has one: readers then count live until the helpers are
#: written whole again. A key with no stamp is left as it is.
MARK_DIRTY = f"MATCH (m:{HELPER_META_LABEL}) {_MARK}"

#: Marks it dirty unless it is the stamp of the helpers whose digest is ``$d``: a pass that keeps
#: other ones than the stamp's (the ontology's containment changed since it was made) would leave
#: counts of no one set of types.
DOUBT_OTHER = f"MATCH (m:{HELPER_META_LABEL}) WHERE coalesce(m.gxDigest, '') <> $d {_MARK}"

#: The key's stamp, read whole (:class:`Stamp`).
STAMP_READ = (f"MATCH (m:{HELPER_META_LABEL}) RETURN m.gxVersion, m.gxDigest, m.gxReady, "
              "m.gxDirty, m.gxCursor, m.gxEpoch LIMIT 1")

#: How long a reader holds a stamp, from when its read began, though the graph's generation did
#: not move: a doubt whose bump it did not hear (the job bus unread) reaches it this soon. Readers
#: are told a doubt again once it has passed (``FalkorProjector.tell_readers``).
STAMP_HELD_S = 10.0


def spelling_key(t: str) -> str:
    """A type as a key's spellings are recorded under, any casing of it the same type:
    ``reconcile.spelling_key``'s rule (the provider's label sanitizing, upper-cased), written here
    so this module imports nothing of the projector's or the provider's, which both read it. A
    test holds the two equal."""
    return "".join(c if c.isalnum() or c == "_" else "_" for c in str(t)).upper()


@dataclass(frozen=True)
class Helpers:
    """The helpers one pass keeps: the key's containment types, each as ``spelling_key`` spells
    it (upper case), sorted."""

    containment: Tuple[str, ...]

    @classmethod
    def of(cls, types: Iterable[str]) -> "Helpers":
        return cls(tuple(sorted({spelling_key(t) for t in types if t})))

    def contains(self, rel: str) -> bool:
        """Whether a relationship of type ``rel`` (as a statement writes it, backticks or not)
        contains."""
        return spelling_key(str(rel).strip("`")) in self.containment

    @property
    def types(self) -> str:
        """The containment types as a Cypher list, for ``toUpper(type(r)) IN …``. Each is
        letters, digits and underscores only (``spelling_key``), so quoting needs no escape."""
        return "[" + ", ".join(f"'{t}'" for t in self.containment) + "]"

    @property
    def digest(self) -> str:
        """The version and the containment types, as the stamp records them and a quarantined
        statement carries them (``gxv``)."""
        text = f"{HELPERS_VERSION}:" + ",".join(self.containment)
        return hashlib.sha256(text.encode()).hexdigest()[:16]


@dataclass(frozen=True)
class Stamp:
    """A key's stamp (``_GVHelperMeta``), as :data:`STAMP_READ` reads it. ``cursor`` is where a
    backfill under way goes on from (``helpers_keeper``); ``epoch`` is new each time the stamp is
    made ready."""

    version: Optional[int]
    digest: Optional[str]
    ready: bool
    dirty: bool
    cursor: Optional[int]
    epoch: Optional[str]

    @classmethod
    def of_rows(cls, rows) -> Optional["Stamp"]:
        """None for a key with no stamp. A flag that is not set reads as the cautious side: not
        ready, dirty."""
        if not rows or not rows[0]:
            return None
        version, digest, ready, dirty, cursor, epoch = (list(rows[0]) + [None] * 6)[:6]
        return cls(version=None if version is None else int(version),
                   digest=None if digest is None else str(digest),
                   ready=ready is True, dirty=dirty is not False,
                   cursor=None if cursor is None else int(cursor),
                   epoch=None if epoch is None else str(epoch))

    def kept_by(self, helpers: Helpers) -> bool:
        """Whether it is these helpers' stamp: this version, these containment types."""
        return self.version == HELPERS_VERSION and self.digest == helpers.digest

    def trusts(self, helpers: Helpers) -> bool:
        """Whether readers may trust the helpers it stamps, for these containment types."""
        return self.kept_by(helpers) and self.ready and not self.dirty


def turned(res) -> bool:
    """Whether a mark (:data:`MARK_DIRTY`, :data:`DOUBT_OTHER`) turned a stamp readers trusted,
    so they must be told (the graph's generation)."""
    return any(row and row[0] is True for row in getattr(res, "result_set", None) or [])


def reads_on() -> bool:
    """The operator's switch: ``GRAPH_HELPERS_READS=0`` sends every read live whatever the stamps
    say, without a deploy (set it and restart). On by default."""
    return os.getenv("GRAPH_HELPERS_READS", "1").strip().lower() not in ("0", "false", "no", "off")


def helpers_ready(stamp: Optional[Stamp], types: Iterable[str]) -> bool:
    """Readers' one rule: a read takes counts, roots and words from the helpers only while the
    key's stamp trusts them for the containment types the read counts by (``types``, folded as
    :meth:`Helpers.of` folds them: present, of this version, for those types, ready and clean), and
    helper reads are on (:func:`reads_on`). Anything else reads live, as before. Ownership needs no
    check here: only keys the platform owns are ever stamped."""
    return reads_on() and stamp is not None and stamp.trusts(Helpers.of(types))


#: The helpers the current pass keeps; None while it keeps none (a customer's key, a projector
#: given no containment types, or types that could not be read). Set and reset by the pass.
HELPERS: ContextVar[Optional[Helpers]] = ContextVar("board_helpers", default=None)


def counting(helpers: Optional[Helpers]) -> bool:
    """Whether a statement keeps counts: helpers kept, and some relationship type contains."""
    return helpers is not None and bool(helpers.containment)


def counts_rel(helpers: Optional[Helpers], rel: str) -> bool:
    """Whether a statement on relationships of type ``rel`` keeps counts."""
    return counting(helpers) and helpers.contains(rel)


# --- Fragments the projector's statements take on with helpers (``projection.py``) ----------- #

#: A new node starts with no children and no parents, at a random generation.
NODE_CREATED = ("ON CREATE SET n.gxCc = 0, n.gxPc = 0, "
                "n.gxGen = toInteger(rand() * 1000000000) ")

def _joining(helpers: Helpers) -> str:
    """How many containment relationships go from ``a`` to ``b``, any type: read before a
    statement writes, so that a child counts once however many reach it."""
    return f"size([(a)-[o]->(b) WHERE toUpper(type(o)) IN {helpers.types} | 1])"


def edge_fresh(helpers: Helpers) -> str:
    """Before a containment ``MERGE (a)-[r]->(b)`` (rows ``item``): whether no containment
    relationship joins ``a`` to ``b`` yet, as ``fresh`` (:data:`EDGE_CREATED`)."""
    return f"WITH item, a, b, {_joining(helpers)} = 0 AS fresh "


#: A containment ``MERGE (a)-[r]->(b)`` that made a relationship: ``a`` moves on a generation, and
#: gains ``b`` as a child (``b`` gains ``a`` as a parent) where nothing joined them before
#: (:func:`edge_fresh`). One that found its relationship counts nothing: a re-sent row, or a row
#: repeated in the batch.
EDGE_CREATED = ("ON CREATE SET a.gxGen = a.gxGen + 1, "
                "a.gxCc = a.gxCc + CASE WHEN fresh THEN 1 ELSE 0 END, "
                "b.gxPc = b.gxPc + CASE WHEN fresh THEN 1 ELSE 0 END ")


def _released(last: str) -> str:
    """``a`` moves on a generation, and loses ``b`` as a child (``b`` loses ``a`` as a parent)
    where ``last`` holds: what was deleted was all the containment that joined them."""
    return (f"SET a.gxGen = a.gxGen + 1, a.gxCc = a.gxCc - CASE WHEN {last} THEN 1 ELSE 0 END, "
            f"b.gxPc = b.gxPc - CASE WHEN {last} THEN 1 ELSE 0 END")


def edge_deleted(helpers: Helpers) -> str:
    """Deletes the matched containment relationships ``(a)-[r]->(b)``, each once however many rows
    found it, grouped by their two nodes: those two are counted apart where these were all that
    joined them."""
    return ("WITH DISTINCT a, r, b WITH a, b, collect(r) AS rs "
            f"WITH a, b, rs, {_joining(helpers)} AS held "
            f"FOREACH (x IN rs | DELETE x) {_released('size(rs) >= held')}")


def _grouped_delete(helpers: Helpers) -> str:
    """Deletes the relationships ``rs`` between ``a`` and ``b``, of any type; where those that
    contain were all the containment that joined the two, they are counted apart."""
    return (f"WITH a, b, rs, size([x IN rs WHERE toUpper(type(x)) IN {helpers.types}]) AS gone, "
            f"{_joining(helpers)} AS held FOREACH (x IN rs | DELETE x) "
            f"FOREACH (_ IN CASE WHEN gone > 0 THEN [1] ELSE [] END | {_released('gone >= held')})")


def loose_deleted(helpers: Helpers) -> str:
    """Deletes the matched relationships ``(a)-[r]->(b)`` of any type, each once, grouped by their
    two nodes (:func:`_grouped_delete`)."""
    return f"WITH DISTINCT a, r, b WITH a, b, collect(r) AS rs {_grouped_delete(helpers)}"


def hub_page_deleted(helpers: Helpers) -> str:
    """A page of a hub node ``n``'s relationships deleted before the node itself (``$k`` of
    them), grouped by their two nodes (:func:`_grouped_delete`)."""
    return ("MATCH (n)-[r]-() WITH DISTINCT r LIMIT $k "
            "WITH r, startNode(r) AS a, endNode(r) AS b WITH a, b, collect(r) AS rs "
            f"{_grouped_delete(helpers)}")


def node_released(helpers: Helpers) -> str:
    """Before a matched node ``n`` is deleted: each node it is a child of loses a child (and moves
    on a generation), each node it holds loses a parent — once each, however many containment
    relationships join them. A node matched twice is released once."""
    t = helpers.types
    return (f"WITH n OPTIONAL MATCH (gp)-[gr]->(n) WHERE toUpper(type(gr)) IN {t} "
            "WITH n, collect(DISTINCT gp) AS gps "
            f"OPTIONAL MATCH (n)-[gs]->(gc) WHERE toUpper(type(gs)) IN {t} "
            "WITH n, gps, collect(DISTINCT gc) AS gcs "
            "FOREACH (x IN gps | SET x.gxCc = x.gxCc - 1, x.gxGen = x.gxGen + 1) "
            "FOREACH (y IN gcs | SET y.gxPc = y.gxPc - 1) ")


def parents_moved(helpers: Helpers) -> str:
    """The matched node ``n``'s parents move on a generation: its place in their lists moved (a
    rename, a new urn or label)."""
    return (f"MATCH (gp)-[gr]->(n) WHERE toUpper(type(gr)) IN {helpers.types} "
            "SET gp.gxGen = gp.gxGen + 1")
