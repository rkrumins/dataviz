"""Per-label indexes on a FalkorDB key the versioning layer writes: ``urn``, the board's
parent count (``gxPc``, which the roots' reads seek on), and the full-text index on its names'
words (``gxAlt``, which the board's word search reads).

The projector MERGEs every node as ``MERGE (n:<Label> {urn: …})`` and anchors every edge on
``MATCH (a:<Label> {urn: …})``. FalkorDB indexes are label-scoped, so without an index on
``(:Label).urn`` each of those is a scan of the whole label — per UNWIND row. On a graph the
platform did not mint, the reader's ``ensure_indices`` creates the indexes; on a key the
versioning layer writes itself (a brand-new data source seeded from a package, or the nodes a
duplicate collapse re-points) nothing did, and a 100k-node label turned a seed into an O(n²)
crawl that hit the per-query budget.

``ensure_urn_indexes`` is the one helper for that: idempotent ``CREATE INDEX`` per label,
optionally waiting until FalkorDB reports each index operational (an index still under
construction is not used by the planner, so a write issued right after the DDL would still
scan). ``ensure_indexes`` and ``wait_for_indexes`` do the same for any one property.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

#: The field the board's word search reads: each node's name's words (``name_words``), which the
#: helpers write (``gxAlt``).
WORDS_FIELD = "gxAlt"

# How long ``wait=True`` gives a fresh index to finish building before it gives up waiting
# (the index still builds; queries in the meantime are slower, never wrong).
_INDEX_WAIT_SECS = 300.0
_INDEX_POLL_SECS = 0.5
_DDL_TIMEOUT_MS = 60_000


def _label(s: str) -> str:
    """The label as the projector writes it (``falkordb_provider._sanitize_label``)."""
    return "".join(c if c.isalnum() or c == "_" else "_" for c in str(s))


def index_ddl(labels: Iterable[str], prop: str = "urn") -> List[str]:
    """``CREATE INDEX FOR (n:<Label>) ON (n.<prop>)`` per distinct label, in first-seen order."""
    seen: set = set()
    out: List[str] = []
    for raw in labels:
        lbl = _label(raw)
        if lbl and lbl not in seen:
            seen.add(lbl)
            out.append(f"CREATE INDEX FOR (n:{lbl}) ON (n.{prop})")
    return out


def urn_index_ddl(labels: Iterable[str]) -> List[str]:
    """``CREATE INDEX FOR (n:<Label>) ON (n.urn)`` per distinct label, in first-seen order."""
    return index_ddl(labels, "urn")


async def _query(client, cypher: str, *, read_only: bool = False, missing: str = "fallback"):
    # Through the versioning layer's one seam to FalkorDB (``projection._q``), so the DDL gets its
    # server budget, the cluster window's write clamp and the client-side hang net like every
    # other statement. Imported here because ``projection`` imports this module.
    from .projection import _q
    return await _q(client, cypher, timeout_ms=_DDL_TIMEOUT_MS, read_only=read_only,
                    missing=missing)


def _building_labels(rows, labels: set, prop: str = "urn") -> set:
    """The labels among ``labels`` whose ``prop`` index ``CALL db.indexes()`` lists as still
    being built, or does not list at all. Version-tolerant: a cell scan, since column order varies
    between FalkorDB builds (the same reading as ``falkordb_materialize._agg_index_state``)."""
    ready: set = set()
    building: set = set()
    for row in rows or []:
        cells = [c for c in (row or []) if c is not None]
        text = [str(c) for c in cells]
        props = next((c for c in cells if isinstance(c, (list, tuple))), None)
        if props is not None and prop not in [str(p) for p in props]:
            continue
        if props is None and not any(t == prop for t in text):
            continue
        label = next((t for t in text if t in labels), None)
        if label is None:
            continue
        if any("UNDER CONSTRUCTION" in t.upper() for t in text):
            building.add(label)
        else:
            ready.add(label)
    return (labels - ready) | building


async def ensure_indexes(client, labels: Iterable[str], prop: str = "urn", *,
                         strict: bool = False, wait: bool = False,
                         wait_secs: Optional[float] = None) -> List[str]:
    """Create the ``prop`` index of every label in ``labels`` on ``client``'s graph (a no-op for
    one that exists). ``wait``: :func:`wait_for_indexes`, for up to ``wait_secs`` (default 5
    minutes). Best effort unless ``strict``: a refused statement is logged and skipped; with
    ``strict`` it raises, for a job that must not write unindexed. Returns the statements
    issued."""
    labels = list(labels)
    statements = index_ddl(labels, prop)
    for cypher in statements:
        try:
            await _query(client, cypher)
        except Exception as exc:  # noqa: BLE001 — "already indexed" is success; the rest per strict
            if "already indexed" in str(exc).lower():
                continue
            if strict:
                raise
            logger.warning("%s index not created (%s): %s", prop, cypher, exc)
    if wait and statements:
        await wait_for_indexes(client, labels, prop, wait_secs)
    return statements


async def wait_for_indexes(client, labels: Iterable[str], prop: str = "urn",
                           wait_secs: Optional[float] = None) -> set:
    """Poll ``CALL db.indexes()`` until the ``prop`` index of every label in ``labels`` reports
    operational, for up to ``wait_secs`` (default 5 minutes). Read-only, and never makes the key:
    a key that is not there stops the wait, as any catalogue that cannot be read does. Returns
    the labels still building when it stopped."""
    want = {_label(lbl) for lbl in labels if _label(lbl)}
    deadline = time.monotonic() + (wait_secs if wait_secs is not None else _INDEX_WAIT_SECS)
    while want:
        try:
            res = await _query(client, "CALL db.indexes()", read_only=True, missing="raise")
            want = _building_labels(getattr(res, "result_set", None), want, prop)
        except Exception as exc:  # noqa: BLE001 — cannot see the catalogue: stop waiting
            logger.info("cannot read the index catalogue to wait on it: %s", exc)
            break
        if not want or time.monotonic() >= deadline:
            break
        await asyncio.sleep(_INDEX_POLL_SECS)
    if want:
        logger.warning("%s indexes still building after the wait: %s", prop, sorted(want))
    return want


async def ensure_urn_indexes(client, labels: Iterable[str], *, strict: bool = False,
                             wait: bool = False, wait_secs: Optional[float] = None) -> List[str]:
    """Create the urn index of every label in ``labels`` (:func:`ensure_indexes`)."""
    return await ensure_indexes(client, labels, "urn", strict=strict, wait=wait,
                                wait_secs=wait_secs)


def words_index_ddl(label: str) -> str:
    """The full-text index the board's word search reads on ``label``: its names' words, with no
    stemming, so a word start finds the words that start with it — what the search's Cypher form
    finds where no index serves. No stop words: FalkorDB's default, kept in the label's settings
    (which :func:`words_indexes` reads back). Given here, those settings would be refused on a
    label that keeps other indexes once its full-text index was dropped ("Can not override index
    configuration")."""
    return (f"CALL db.idx.fulltext.createNodeIndex('{_label(label)}', "
            f"{{field: '{WORDS_FIELD}', nostem: true}})")


def words_indexes(rows) -> Dict[str, Tuple[bool, bool]]:
    """``CALL db.indexes()``'s rows read for the words' full-text index: every label that has one,
    with whether it is operational and whether it keeps no stop words. Version-tolerant: cells
    are found by shape, as ``_building_labels`` reads them — the label the first text, the types
    the map naming the field, the stop words the list that is not the index's properties."""
    out: Dict[str, Tuple[bool, bool]] = {}
    for row in rows or []:
        cells = [c for c in (row or []) if c is not None]
        types = next((c for c in cells if isinstance(c, dict) and WORDS_FIELD in c), None)
        kinds = types.get(WORDS_FIELD) if types is not None else None
        kinds = kinds if isinstance(kinds, (list, tuple)) else [kinds]
        if not any(str(k).upper() == "FULLTEXT" for k in kinds):
            continue
        label = next((c for c in cells if isinstance(c, str)), None)
        if label is None:
            continue
        lists = [c for c in cells if isinstance(c, (list, tuple))]
        stopwords = next((c for c in lists if WORDS_FIELD not in [str(x) for x in c]), None)
        built = not any(isinstance(c, str) and "UNDER CONSTRUCTION" in c.upper() for c in cells)
        # While a label's index is built again (a field added or dropped), FalkorDB lists it twice:
        # the one being built and the one still serving. The label's is built when either is.
        built = built or out.get(label, (False, False))[0]
        out[label] = (built, stopwords is not None and len(stopwords) == 0)
    return out


async def ensure_words_indexes(client, labels: Iterable[str]) -> List[str]:
    """Make the words' full-text index of every label in ``labels`` that has none (``CALL
    db.indexes()`` read first). Never waited on: it fills in the background, and the search reads
    it only once it is operational. Best effort: a refusal is logged and the label left to the
    search's Cypher form. Returns the labels one was made on."""
    want = [lbl for lbl in dict.fromkeys(_label(x) for x in labels) if lbl]
    if not want:
        return []
    res = await _query(client, "CALL db.indexes()", read_only=True, missing="raise")
    have = words_indexes(getattr(res, "result_set", None))
    made: List[str] = []
    for lbl in want:
        if lbl in have:
            continue
        try:
            await _query(client, words_index_ddl(lbl))
            made.append(lbl)
        except Exception as exc:  # noqa: BLE001 — the search reads the label by its Cypher form
            if "already indexed" not in str(exc).lower():
                logger.warning("words' full-text index not made on %s: %s", lbl, exc)
    return made
