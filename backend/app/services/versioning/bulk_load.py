"""Load ``main``'s whole head into a FalkorDB key that does not exist yet, in bulk.

A pass that fills an empty key the usual way MERGEs every item a batch at a time: each statement
looks every row up before it writes, pauses for readers, and splits under pressure. On 1M nodes +
1M relationships that took 285 s here. A key that does not exist holds nothing to look up, so
this reads ``main``'s live heads in one Postgres snapshot and writes them with FalkorDB's binary
loader (``GRAPH.BULK``: 99 s on that graph) or with plain Cypher ``CREATE`` statements (189 s).
Each item is built by the seed's own builders and rules (``_node_item`` / ``_edge_item``, the
fingerprints, the spelling, the native-property budget), so the key holds what a seed writes.

Used for a first load, a key that holds only the empty first version, a reload after eviction and
a rebuild built beside the serving key (``projection.py``). ``updates.loadMethod`` chooses how:

* ``bulk_then_cypher`` (the default): ``GRAPH.BULK``; Cypher ``CREATE`` when FalkorDB refuses it;
* ``bulk``: ``GRAPH.BULK`` only. A refusal ends the load, and the pass merges as before;
* ``cypher``: Cypher ``CREATE`` only;
* ``merge``: nothing here runs: today's paths.

What a seed writes and this doesn't: the lineage summaries (``AGGREGATED``), which the aggregation
job derives afterwards, as it does after every full seed; and a resume point. A load that fails or
is cancelled leaves no key behind, and the next pass loads again from the start.

Two entities that would share one node — the same label and urn — can't be loaded this way: the
merge folds them into one node, a load would make two. That raises :class:`LoadRefused` before
anything is kept, and the pass merges as before.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import struct
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import AsyncIterator, Awaitable, Callable, Dict, List, Optional, Set, Tuple

from sqlalchemy import select

from . import config
from .models import EdgeVersionORM, EntityHeadORM, GraphORM, NodeVersionORM
from .projection_reconcile import ROLLUP_EDGE_TYPE
from .reconcile import spelled_label, spelled_type
from .service import _HASH_EMPTY, _HASH_NONE

logger = logging.getLogger(__name__)

#: ``updates.loadMethod``'s values (``GRAPHVER_PROJECTION_LOAD_METHOD``).
METHODS = ("bulk_then_cypher", "bulk", "cypher", "merge")

#: About how many bytes one ``GRAPH.BULK`` call carries. FalkorDB holds the graph's write lock for
#: one call at a time: a few hundred milliseconds at this size.
BULK_CALL_BYTES = 32 * 1024 * 1024
#: Rows per Cypher ``CREATE`` statement.
CYPHER_ROWS = 5000
#: The longest one ``GRAPH.BULK`` call may take before the load is given up and its key dropped.
_BULK_CALL_SECS = 120
#: How many times a load starts again when something made the key between the drop and its first
#: write (a reader's query that found the key missing).
_BEGIN_TRIES = 3
#: Hashes that mark a version with nothing to write (``_live_head_pages`` skips them).
_SKIP = (_HASH_EMPTY, _HASH_NONE)
#: Rows decoded or built between handing the event loop back. Building an item is pure Python: a
#: page of 20,000 held the worker's loop for about a second, and every other pass in it waited.
_YIELD_ROWS = 1000


class LoadRefused(Exception):
    """What ``main`` holds can't be loaded this way, or ``GRAPH.BULK`` was refused under ``bulk``:
    the pass merges as before. Nothing of the key is kept."""


class BulkRefused(Exception):
    """FalkorDB refused ``GRAPH.BULK``, or what it made differs from what was sent."""


class _KeyExists(Exception):
    """``GRAPH.BULK BEGIN`` found the key there."""


@dataclass
class Loaded:
    """What a load wrote: ``main`` at ``seq``."""
    seq: int
    method: str                     # "bulk" | "cypher"
    nodes: int = 0
    edges: int = 0
    dangling: int = 0               # relationships with an end that isn't a node the load wrote
    parallel: int = 0               # relationships folded into one already written (same ends, type)
    labels: Set[str] = field(default_factory=set)
    calls: int = 0
    seconds: float = 0.0
    fallback: Optional[str] = None  # why GRAPH.BULK gave way to Cypher

    def as_dict(self) -> Dict[str, object]:
        out: Dict[str, object] = {
            "method": self.method, "seq": self.seq, "nodes": self.nodes, "edges": self.edges,
            "dangling": self.dangling, "parallel": self.parallel, "calls": self.calls,
            "seconds": round(self.seconds, 1)}
        if self.fallback:
            out["fallback"] = self.fallback
        return out


# ── GRAPH.BULK's wire format (FalkorDB src/bulk_insert) ─────────────────────────────────────────
# A call is ``GRAPH.BULK key [BEGIN] <nodes> <relationships> <node tokens> <relationship tokens>``
# and then the tokens. A token is a label or relationship type, NUL-terminated; a uint32 count of
# property names, each NUL-terminated; then its entities, one value per name in that order — a
# relationship's after its source's and its target's node ids (uint64 each). A value is a type
# byte, then nothing (null), one byte (bool), a double, a NUL-terminated string, an int64, or an
# array (int64 length, then its values). There is no map. Postgres holds no NUL in text or jsonb,
# so no string is cut short by its terminator.
_NULL, _BOOL, _DOUBLE, _STRING, _LONG, _ARRAY = 0, 1, 2, 3, 4, 5
_BQ = struct.Struct("=Bq").pack
_BD = struct.Struct("=Bd").pack
_BB = struct.Struct("=B?").pack
_ENDS = struct.Struct("=QQ").pack
_COUNT = struct.Struct("=I").pack
_LOW, _HIGH = -2 ** 63, 2 ** 63 - 1


def encode_value(v) -> bytes:
    """One property value as ``GRAPH.BULK`` reads it. An integer outside int64 is clamped to it,
    as FalkorDB stores one sent as a Cypher parameter. A map has no form: :class:`LoadRefused`."""
    t = type(v)
    if t is str:
        return b"\x03" + v.encode() + b"\x00"
    if v is None:
        return b"\x00"
    if t is bool:
        return _BB(_BOOL, v)
    if t is int:
        return _BQ(_LONG, _HIGH if v > _HIGH else _LOW if v < _LOW else v)
    if t is float:
        return _BD(_DOUBLE, v)
    if t is list or t is tuple:
        return _BQ(_ARRAY, len(v)) + b"".join(map(encode_value, v))
    raise LoadRefused(f"a property value FalkorDB can't store ({t.__name__})")


def token(name: str, keys: Tuple[str, ...], rows: List[bytes]) -> bytes:
    """The entities of one label (or relationship type) that carry exactly ``keys``, as a token."""
    return b"".join((name.encode(), b"\x00", _COUNT(len(keys)),
                     *(k.encode() + b"\x00" for k in keys), *rows))


# What a node's merge sets (``_node_merge_cypher``), before its native properties over them.
_NODE_FIELDS = ("entityId", "displayName", "qualifiedName", "description", "tags",
                "layerAssignment", "childCount", "sourceSystem", "lastSyncedAt", "propertiesRaw",
                "level", "searchableText", "gvHash")


def node_props(item: dict) -> Dict[str, object]:
    """A node item's properties as its merge leaves them on a new node: its fields, then its
    native properties over them (``n += item.nativeProps``). A null sets nothing."""
    props: Dict[str, object] = {"urn": item["urn"]}
    for k in _NODE_FIELDS:
        props[k] = item.get(k)
    props.update(item.get("nativeProps") or {})
    return {k: v for k, v in props.items() if v is not None}


def edge_props(item: dict) -> Dict[str, object]:
    """A relationship item's properties as its merge leaves them on a new relationship."""
    props: Dict[str, object] = {"id": item["eid"], "confidence": item.get("conf"),
                                "properties": item.get("props"), "gvHash": item.get("gvHash")}
    props.update(item.get("nativeProps") or {})
    return {k: v for k, v in props.items() if v is not None}


# ── writers ──────────────────────────────────────────────────────────────────────────────────────
def _refusal(exc: BaseException) -> bool:
    """A reply FalkorDB gave the command itself, rather than one about the node's state (out of
    memory, read-only, loading, a cluster move) or the link: a refusal, not a failure."""
    from redis.exceptions import ResponseError
    if not isinstance(exc, ResponseError):
        return False
    first = str(exc).split(" ", 1)[0].upper()
    return first not in ("OOM", "READONLY", "LOADING", "BUSY", "MASTERDOWN", "CLUSTERDOWN",
                         "TRYAGAIN", "MOVED", "ASK", "NOREPLICAS")


class _BulkSink:
    """``GRAPH.BULK`` calls of about ``per_call`` bytes into a key that doesn't exist yet: every
    node first, then the relationships. FalkorDB numbers a call's nodes in the order its tokens
    give them, after those it already holds, so each node's id is known once its call is sent,
    and a relationship names its ends by those ids. Relationships with the same ends and type are
    one relationship, as a merge makes them: the first sent is kept."""

    method = "bulk"
    ends_in_rows = False

    def __init__(self, client, name: str, per_call: Optional[int] = None):
        self._client, self._name, self._per_call = client, name, per_call or BULK_CALL_BYTES
        self._first = True
        self._pending: Dict[Tuple[str, Tuple[str, ...]], list] = {}
        self._size = self._rows = 0
        self._ids: Dict[str, int] = {}           # node entity id → FalkorDB node id
        self._types: Dict[str, int] = {}
        self._seen: Set[int] = set()             # (type, source, target) written, packed
        self.calls = self.nodes = self.edges = self.dangling = self.parallel = 0

    async def node(self, eid: str, label: str, props: Dict[str, object]) -> None:
        keys = tuple(sorted(props))
        blob = b"".join([encode_value(props[k]) for k in keys])
        self._pending.setdefault((label, keys), []).append((blob, eid))
        self._rows += 1
        self._size += len(blob)
        if self._size >= self._per_call:
            await self._send("n")

    async def edge(self, rel: str, src: str, tgt: str, props: Dict[str, object],
                   ends: tuple = ()) -> None:
        a, b = self._ids.get(src), self._ids.get(tgt)
        if a is None or b is None:
            self.dangling += 1
            return
        n = self.nodes
        packed = (self._types.setdefault(rel, len(self._types)) * n + a) * n + b
        if packed in self._seen:
            self.parallel += 1
            return
        self._seen.add(packed)
        keys = tuple(sorted(props))
        blob = _ENDS(a, b) + b"".join([encode_value(props[k]) for k in keys])
        self._pending.setdefault((rel, keys), []).append((blob, None))
        self._rows += 1
        self._size += len(blob)
        if self._size >= self._per_call:
            await self._send("e")

    async def _send(self, kind: str) -> None:
        if not self._rows:
            return
        tokens = []
        for (name, keys), members in self._pending.items():
            if kind == "n":                          # numbered in the order they are sent
                for _blob, eid in members:
                    self._ids[eid] = len(self._ids)
            tokens.append(token(name, keys, [blob for blob, _e in members]))
        counts = ([self._rows, 0, len(tokens), 0] if kind == "n"
                  else [0, self._rows, 0, len(tokens)])
        try:
            await asyncio.wait_for(self._client.execute_command(
                "GRAPH.BULK", self._name, *(["BEGIN"] if self._first else []), *counts, *tokens),
                _BULK_CALL_SECS)
        except Exception as exc:
            if self._first and "already exists" in str(exc):
                raise _KeyExists(str(exc)) from exc
            if _refusal(exc):
                raise BulkRefused(f"GRAPH.BULK: {exc}"[:300]) from exc
            raise
        if kind == "n":
            self.nodes += self._rows
        else:
            self.edges += self._rows
        self.calls += 1
        self._first = False
        self._pending, self._size, self._rows = {}, 0, 0

    async def nodes_done(self) -> None:
        await self._send("n")
        if not self.nodes:
            return
        # What FalkorDB made: as many nodes as were sent, numbered as this counted them. One that
        # numbered them otherwise would hang the relationships on the wrong nodes.
        from .projection import _q
        res = await _q(self._client, "MATCH (n) RETURN count(n), max(id(n))", read_only=True)
        made, last = (getattr(res, "result_set", None) or [[0, None]])[0]
        if int(made or 0) != self.nodes or last is None or int(last) != self.nodes - 1:
            raise BulkRefused(f"GRAPH.BULK made {made} node(s), the last numbered {last}, "
                              f"for {self.nodes} sent")

    async def done(self) -> None:
        await self._send("e")
        self._ids, self._seen = {}, set()
        if not self.edges:
            return
        from .projection import _q
        res = await _q(self._client, "MATCH ()-[r]->() RETURN count(r)", read_only=True)
        made = int((getattr(res, "result_set", None) or [[0]])[0][0] or 0)
        if made != self.edges:
            raise BulkRefused(f"GRAPH.BULK made {made} relationship(s) for {self.edges} sent")


class _CypherSink:
    """Cypher statements of ``CYPHER_ROWS`` rows into a key that was just dropped: each label's urn
    index made before its first node, nodes CREATEd, and relationships MERGEd between ends found
    through those indexes, so those with the same ends and type are one, the first sent kept. Each
    relationship's ends come with its row (``_EDGE_PAGE_ENDS``)."""

    method = "cypher"
    ends_in_rows = True

    def __init__(self, client, name: str, rows: Optional[int] = None):
        self._client, self._name, self._rows = client, name, rows or CYPHER_ROWS
        self._pending: Dict[tuple, list] = {}
        self._indexed: Set[str] = set()
        self._sent = 0                           # relationship rows sent, folded ones included
        self.calls = self.nodes = self.edges = self.dangling = self.parallel = 0

    async def node(self, eid: str, label: str, props: Dict[str, object]) -> None:
        for v in props.values():
            if isinstance(v, dict):                      # GRAPH.BULK's refusal, made alike
                raise LoadRefused("a property value FalkorDB can't store (dict)")
        rows = self._pending.setdefault(("n", label), [])
        rows.append(props)
        if len(rows) >= self._rows:
            await self._send(("n", label))

    async def edge(self, rel: str, src: str, tgt: str, props: Dict[str, object],
                   ends: tuple = ()) -> None:
        sl, su, tl, tu = ends
        if su is None or tu is None:
            self.dangling += 1
            return
        rows = self._pending.setdefault(("e", rel, sl, tl), [])
        rows.append({"s": su, "t": tu, "p": props})
        if len(rows) >= self._rows:
            await self._send(("e", rel, sl, tl))

    async def _send(self, group: tuple) -> None:
        from .falkor_indexes import ensure_urn_indexes
        from .projection import _q
        rows = self._pending.pop(group, None)
        if not rows:
            return
        if group[0] == "n":
            label = group[1]
            if label not in self._indexed:
                await ensure_urn_indexes(self._client, [label], strict=True)
                self._indexed.add(label)
            await _q(self._client, f"UNWIND $rows AS row CREATE (n:{label}) SET n = row",
                     params={"rows": rows})
            self.nodes += len(rows)
        else:
            _e, rel, sl, tl = group
            await _q(self._client,
                     f"UNWIND $rows AS row MATCH (a:{sl} {{urn: row.s}}) "
                     f"MATCH (b:{tl} {{urn: row.t}}) MERGE (a)-[r:{rel}]->(b) "
                     f"ON CREATE SET r = row.p", params={"rows": rows})
            self._sent += len(rows)
        self.calls += 1

    async def nodes_done(self) -> None:
        for group in [g for g in self._pending if g[0] == "n"]:
            await self._send(group)

    async def done(self) -> None:
        from .projection import _q
        for group in list(self._pending):
            await self._send(group)
        if not self._sent:
            return
        # What the key holds, counted once: a statement's own counters aren't readable on every
        # client (they come back as bytes where replies aren't decoded). The rows that made no
        # relationship are those folded into one already made, as a merge folds them.
        res = await _q(self._client, "MATCH ()-[r]->() RETURN count(r)", read_only=True)
        self.edges = int((getattr(res, "result_set", None) or [[0]])[0][0] or 0)
        self.parallel = self._sent - self.edges


# ── reading main ─────────────────────────────────────────────────────────────────────────────────
@contextlib.asynccontextmanager
async def _snapshot(session_factory, graph_id: str):
    """One read-only, repeatable-read transaction: ``main``'s head seq and every page read in it
    are one version of ``main``, whatever commits meanwhile. Yields the driver connection and
    that seq."""
    async with session_factory() as s:
        conn = await s.connection(execution_options={"isolation_level": "REPEATABLE READ",
                                                     "postgresql_readonly": True})
        seq = (await conn.execute(select(GraphORM.main_head_commit_seq)
                                  .where(GraphORM.id == graph_id))).scalar_one()
        raw = await conn.get_raw_connection()
        yield raw.driver_connection, int(seq or 0)


_H = EntityHeadORM.__table__.fullname
_NV = NodeVersionORM.__table__.fullname
_EV = EdgeVersionORM.__table__.fullname

# A page of main's live heads in their key's order, each joined to its version by the version's
# key, as ``_live_head_pages`` reads them at main's head: a page costs its own size.
_NODE_PAGE = (
    f"SELECT h.entity_id, h.content_hash, v.content_hash, v.urn, v.payload::text "
    f"FROM {_H} h JOIN {_NV} v ON v.graph_id = h.graph_id AND v.id = h.head_version_id "
    f"WHERE h.graph_id = $1 AND h.branch_id = $2 AND h.entity_kind = 'node' "
    f"AND NOT h.is_tombstone AND h.entity_id > $3 ORDER BY h.entity_id LIMIT $4")
# Relationships highest id first: of those that fold into one, the merge leaves the highest's.
_EDGE_COLUMNS = ("h.entity_id, h.content_hash, v.content_hash, v.source_entity_id, v.edge_type, "
                 "v.target_entity_id, v.payload::text")
_EDGE_FROM = f"FROM {_H} h JOIN {_EV} v ON v.graph_id = h.graph_id AND v.id = h.head_version_id "
_EDGE_WHERE = ("WHERE h.graph_id = $1 AND h.branch_id = $2 AND h.entity_kind = 'edge' "
               "AND NOT h.is_tombstone {after}ORDER BY h.entity_id DESC LIMIT $3")
# Each end's urn and label where it is a node the load wrote (Cypher finds the ends by them): the
# label as the node's own payload gives it, as its merge labels it.
_END = ("LEFT JOIN {h} {a} ON {a}.graph_id = h.graph_id AND {a}.branch_id = h.branch_id "
        "AND {a}.entity_id = v.{col} AND {a}.entity_kind = 'node' AND NOT {a}.is_tombstone "
        "AND {a}.content_hash <> ALL($4::text[]) "
        "LEFT JOIN {nv} {b} ON {b}.graph_id = {a}.graph_id AND {b}.id = {a}.head_version_id ")
_ENDS_COLUMNS = (", sh.entity_id IS NOT NULL, sv.urn, (sv.payload -> 'entityType')::text, "
                 "th.entity_id IS NOT NULL, tv.urn, (tv.payload -> 'entityType')::text ")
_ENDS_FROM = (_END.format(h=_H, nv=_NV, a="sh", b="sv", col="source_entity_id")
              + _END.format(h=_H, nv=_NV, a="th", b="tv", col="target_entity_id"))


def _edge_page(*, ends: bool, after: bool) -> str:
    """A page of relationships ($1 graph, $2 main, $3 page size; with their ends, $4 the hashes
    that mark a node not written), after the first from below the last one's id (the next $)."""
    bound = f"AND h.entity_id < ${5 if ends else 4} " if after else ""
    return ("SELECT " + _EDGE_COLUMNS + (_ENDS_COLUMNS if ends else " ") + _EDGE_FROM
            + (_ENDS_FROM if ends else "") + _EDGE_WHERE.format(after=bound))


async def _node_pages(conn, graph_id: str, main_id: str) -> AsyncIterator[list]:
    size, after = config.PROJECTION_PAGE, ""
    while True:
        rows = await conn.fetch(_NODE_PAGE, graph_id, main_id, after, size)
        if rows:
            yield rows
        if len(rows) < size:
            return
        after = rows[-1][0]


async def _edge_pages(conn, graph_id: str, main_id: str, *, ends: bool) -> AsyncIterator[list]:
    size, before = config.PROJECTION_PAGE, None
    first, rest = _edge_page(ends=ends, after=False), _edge_page(ends=ends, after=True)
    args = [graph_id, main_id, size, *([list(_SKIP)] if ends else [])]
    while True:
        rows = await (conn.fetch(first, *args) if before is None
                      else conn.fetch(rest, *args, before))
        if rows:
            yield rows
        if len(rows) < size:
            return
        before = rows[-1][0]


# ── the load ─────────────────────────────────────────────────────────────────────────────────────
class _Names:
    """The graph's property names as the merge would find them page by page: the platform's from
    the start (its first write reserves them), then each page's native keys once written. A page's
    keys are admitted against them as the merge's ``_apply`` admits its page's: the same budget,
    the same order."""

    def __init__(self) -> None:
        from backend.app.providers.falkordb_provider import (_native_property_budget,
                                                             platform_property_names)
        self.registered: Set[str] = set(platform_property_names())
        self.budget = _native_property_budget()
        self.demoted: Set[str] = set()

    def admit(self, payloads: List[dict], *, edges: bool) -> Set[str]:
        from backend.app.providers.falkordb_provider import (_EDGE_ENVELOPE_KEYS,
                                                             _admit_native_keys, _is_native_value)
        from .projection import _NAME_FALLBACK_KEYS, _record_property_names
        counts: Counter = Counter()
        for p in payloads:
            counts.update(k for k, v in ((p or {}).get("properties") or {}).items()
                          if v is not None and _is_native_value(v)
                          and not (edges and k in _EDGE_ENVELOPE_KEYS))
        native, demoted = _admit_native_keys(
            ({k: True} for k in counts.elements()), registered=self.registered,
            budget=self.budget, reserve=_NAME_FALLBACK_KEYS)
        self.demoted.update(demoted)
        _record_property_names(self.registered | native, self.budget, demoted,
                               set() if edges else set(counts), set(counts) if edges else set())
        return native


async def _load_into(sink, conn, *, client, name: str, graph_id: str, main_id: str,
                     level_map: Optional[Dict[str, int]],
                     progress: Optional[Callable[[int], Awaitable[None]]]) -> Set[str]:
    """Write main's live heads through ``sink``; returns the labels written."""
    from backend.app.providers.falkordb_provider import reserve_platform_property_names

    from .projection import (_edge_fingerprint, _edge_item, _node_fingerprint, _node_item, _q,
                             _registered_property_names)
    lm = level_map or {}
    names = _Names()
    labels: Set[str] = set()
    keys: Set[int] = set()                   # each node's (label, urn): two on one node refuse
    async for rows in _node_pages(conn, graph_id, main_id):
        live = []
        for start in range(0, len(rows), _YIELD_ROWS):
            live.extend((eid, chash, urn, json.loads(payload) if payload else {})
                        for eid, head_hash, chash, urn, payload in rows[start:start + _YIELD_ROWS]
                        if head_hash not in _SKIP)
            await asyncio.sleep(0)
        native = names.admit([p for *_x, p in live], edges=False)
        for n, (eid, chash, urn, p) in enumerate(live):
            if n and not n % _YIELD_ROWS:
                await asyncio.sleep(0)
            # As the merge writes a node: labelled by its payload's type, keyed by its version's
            # urn (``_write_missing`` → ``_apply``), fingerprinted by its stored hash.
            label = spelled_label(p.get("entityType"))
            u = urn or f"gv:{eid}"
            key = hash((label, u))
            if key in keys:
                raise LoadRefused(f"two entities would be one node ({label} {u})")
            keys.add(key)
            item = _node_item(eid, u, p, lm, native)
            item["gvHash"] = _node_fingerprint(label, chash, lm.get(p.get("entityType")))
            props = node_props(item)
            names.registered.update(props)
            labels.add(label)
            await sink.node(eid, label, props)
        if progress is not None:
            await progress(len(rows))
    keys = set()
    await sink.nodes_done()
    async for rows in _edge_pages(conn, graph_id, main_id, ends=sink.ends_in_rows):
        # The edge stream's filters (``_live_head_pages``): a stored hash with nothing to write,
        # and the platform's own summaries, which the aggregation job derives.
        live = [r for r in rows if r[1] not in _SKIP and (r[4] or "") != ROLLUP_EDGE_TYPE]
        payloads = []
        for start in range(0, len(live), _YIELD_ROWS):
            payloads.extend(json.loads(r[6]) if r[6] else {}
                            for r in live[start:start + _YIELD_ROWS])
            await asyncio.sleep(0)
        native = names.admit(payloads, edges=True)
        for n, (r, p) in enumerate(zip(live, payloads)):
            if n and not n % _YIELD_ROWS:
                await asyncio.sleep(0)
            eid, _h, chash, src, _etype, tgt = r[:6]
            rel = spelled_type(p.get("edgeType"))
            ends: tuple = ()
            if sink.ends_in_rows:
                s_live, s_urn, s_type, t_live, t_urn, t_type = r[7:13]
                ends = (spelled_label(json.loads(s_type) if s_type else None),
                        (s_urn or f"gv:{src}") if s_live else None,
                        spelled_label(json.loads(t_type) if t_type else None),
                        (t_urn or f"gv:{tgt}") if t_live else None)
            item = _edge_item(eid, "", "", p, native)
            item["gvHash"] = _edge_fingerprint(rel, chash)
            props = edge_props(item)
            names.registered.update(props)
            await sink.edge(rel, src, tgt, props, ends)
        if progress is not None:
            await progress(len(rows))
    await sink.done()
    # The platform's own property names, as a seed's first write stakes them (the merge's
    # ``reserve_platform_property_names``): every one registered whatever the data held.
    await reserve_platform_property_names(
        lambda cypher, params: _q(client, cypher, params=params), name,
        await _registered_property_names(client))
    if names.demoted:
        logger.warning(
            "projection load of %s: %d property key(s) stored as values (an item's "
            "propertiesRaw, a relationship's r.properties) rather than as native properties — "
            "FALKORDB_NATIVE_PROPERTY_BUDGET allows %d. Some: %s", graph_id,
            len(names.demoted), names.budget, sorted(names.demoted)[:5])
    return labels


async def load_main(client, session_factory, *, name: str, graph_id: str, main_id: str,
                    level_map: Optional[Dict[str, int]], method: str,
                    drop: Callable[[], Awaitable[None]],
                    progress: Optional[Callable[[int], Awaitable[None]]] = None) -> Loaded:
    """Write ``main``'s head into ``name``, which the caller has just dropped (``drop`` drops it
    again), by ``method``: ``bulk_then_cypher``, ``bulk`` or ``cypher``. Returns what it wrote and
    the seq it read. Whatever stops it — a refusal, an error, a cancel — the key is dropped before
    this raises: nothing is left half-written.

    :class:`LoadRefused`: ``main`` holds what can't be loaded this way, or ``GRAPH.BULK`` was
    refused under ``bulk``. The caller merges as before."""
    order = {"bulk_then_cypher": ("bulk", "cypher"), "bulk": ("bulk",),
             "cypher": ("cypher",)}.get(method)
    if order is None:
        raise ValueError(f"no load method {method!r}")
    started = time.monotonic()
    fallback: Optional[str] = None
    # A load that starts again (Cypher after a refusal, or a key made meanwhile) counts only what
    # goes past the rows an earlier attempt counted, so its progress never runs past the graph.
    counted = [0]

    async def onward(rows: int, mine: list) -> None:
        mine[0] += rows
        if progress is not None and mine[0] > counted[0]:
            more, counted[0] = mine[0] - counted[0], mine[0]
            await progress(more)

    for i, how in enumerate(order):
        for attempt in range(_BEGIN_TRIES):
            sink = (_BulkSink if how == "bulk" else _CypherSink)(client, name)
            mine = [0]
            try:
                async with _snapshot(session_factory, graph_id) as (conn, seq):
                    labels = await _load_into(sink, conn, client=client, name=name,
                                              graph_id=graph_id, main_id=main_id,
                                              level_map=level_map,
                                              progress=lambda n, mine=mine: onward(n, mine))
            except _KeyExists:
                await _shielded(drop)
                if attempt + 1 < _BEGIN_TRIES:
                    continue
                raise
            except BulkRefused as exc:
                await _shielded(drop)
                if i + 1 == len(order):
                    raise LoadRefused(str(exc)) from exc
                fallback = str(exc)
                logger.warning("projection load of %s: %s — loading it with Cypher instead",
                               graph_id, exc)
                break
            except BaseException:
                await _shielded(drop)
                raise
            return Loaded(seq=seq, method=sink.method, nodes=sink.nodes, edges=sink.edges,
                          dangling=sink.dangling, parallel=sink.parallel, labels=labels,
                          calls=sink.calls, seconds=time.monotonic() - started,
                          fallback=fallback)
    raise AssertionError("unreachable")                  # pragma: no cover


async def _shielded(drop: Callable[[], Awaitable[None]]) -> None:
    """Drop the key whatever happens to the task meanwhile: a cancel must not leave it there."""
    try:
        await asyncio.shield(drop())
    except Exception:                                    # pragma: no cover - infra
        logger.warning("could not drop a key a load left", exc_info=True)
