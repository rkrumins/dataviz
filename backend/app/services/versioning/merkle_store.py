"""Persisted copy-on-write Merkle tree (plan §2 #2, §16.5 #3).

Makes ``_merkle_root`` **incremental** for a linear branch: instead of rebuilding
the whole tree from full state every commit (O(graph)), a commit recomputes only
the buckets containing its changed entities and bubbles to the root
(O(changed · depth)), persisting **only the changed-path rows**. Unchanged
subtrees are inherited from earlier commits via the as-of index
``(graph_id, branch_id, path, commit_seq)``.

The in-memory hashing/bucketing lives in :mod:`merkle`; this module is the
Postgres-backed persistence + as-of reconstruction + tree-diff + integrity check.

Scope: used for a **non-fork graph's `main`** (the long-lived linear branch where
the full rebuild hurts at scale). A fork's commits and a draft's carry no root at all.
"""
from __future__ import annotations

import asyncio
import json
from typing import Dict, Iterable, Optional, Tuple

from sqlalchemy import Text, bindparam, func, literal, select, text, true
from sqlalchemy.dialects.postgresql import ARRAY

from . import config
from .merkle import _EMPTY, _FANOUT, _leaf_hash, _leaf_path
from .models import MerkleNodeORM

Path = Tuple[int, ...]

#: Paths a commit writes per statement, an array a column (:data:`_INSERT_PATHS`).
_INSERT_ROWS = 10000
# A commit's changed paths, one INSERT a batch: an executemany sent a statement a path, and a
# commit that changes most entities rewrites ~70k of them. A bucket goes as JSON text (an internal
# path's as JSON ``null``, as the column has always stored it).
_INSERT_PATHS = text(
    f"INSERT INTO {MerkleNodeORM.__table__.fullname} (graph_id, branch_id, commit_id, commit_seq, "
    "path, level, hash, bucket) SELECT :graph_id, :branch_id, :commit_id, :commit_seq, v.path, "
    "v.level, v.hash, CAST(v.bucket AS jsonb) FROM unnest(CAST(:paths AS text[]), "
    "CAST(:levels AS int[]), CAST(:hashes AS text[]), CAST(:buckets AS text[])) "
    "AS v(path, level, hash, bucket)")
#: Paths per as-of read (:meth:`MerkleStore._as_of_many`), bound as one array.
_AS_OF_CHUNK = 20000


def _as_of_stmt(with_bucket: bool):
    """Each path bound in ``paths`` (an array) with its newest row on the branch at or before
    ``seq``: ``(path, hash, bucket)`` — the bucket NULL unless ``with_bucket``."""
    paths = func.unnest(bindparam("paths", type_=ARRAY(Text))).table_valued("p").render_derived(name="ps")
    latest = (select(MerkleNodeORM.hash.label("h"),
                     (MerkleNodeORM.bucket if with_bucket else literal(None)).label("b"))
              .where(MerkleNodeORM.graph_id == bindparam("graph_id"),
                     MerkleNodeORM.branch_id == bindparam("branch_id"),
                     MerkleNodeORM.path == paths.c.p, MerkleNodeORM.commit_seq <= bindparam("seq"))
              .order_by(MerkleNodeORM.commit_seq.desc()).limit(1).lateral("l"))
    return select(paths.c.p, latest.c.h, latest.c.b).select_from(paths.join(latest, true()))


_AS_OF_BUCKETS = _as_of_stmt(True)
_AS_OF_HASHES = _as_of_stmt(False)


def _path_str(path: Path) -> str:
    return "/".join(f"{n:x}" for n in path)


def _parse_path(s: str) -> Path:
    return tuple(int(c, 16) for c in s.split("/")) if s else ()


def _touched(changes: Dict[str, Optional[str]], depth: int):
    """A commit's changes by leaf, the internal paths above them, and every path whose stored
    row the rebuild reads (each dirty node's children, and the touched leaves)."""
    by_leaf: Dict[Path, Dict[str, Optional[str]]] = {}
    for eid, ch in changes.items():
        by_leaf.setdefault(_leaf_path(eid, depth), {})[eid] = ch

    touched_leaves = set(by_leaf)
    dirty_internal: set = set()
    for lp in touched_leaves:
        for lvl in range(depth):
            dirty_internal.add(lp[:lvl])
    need: set = set(touched_leaves)
    for prefix in dirty_internal:
        for idx in range(_FANOUT):
            need.add(prefix + (idx,))
    return by_leaf, dirty_internal, need


def _rebuilt(by_leaf, dirty_internal, parent: Dict[Path, dict], depth: int):
    """The changed paths' new rows, an array a column (:data:`_INSERT_PATHS`), and the new root."""
    new_hash: Dict[Path, str] = {}
    new_bucket: Dict[Path, dict] = {}
    for lp, ch in by_leaf.items():
        prow = parent.get(lp)
        bucket = dict((prow.get("bucket") if prow else None) or {})
        for eid, h in ch.items():
            if h is None:
                bucket.pop(eid, None)
            else:
                bucket[eid] = h
        new_bucket[lp] = bucket
        new_hash[lp] = _leaf_hash(bucket) if bucket else _EMPTY

    for lvl in range(depth - 1, -1, -1):
        for prefix in [p for p in dirty_internal if len(p) == lvl]:
            child_hashes = []
            for idx in range(_FANOUT):
                cp = prefix + (idx,)
                if cp in new_hash:
                    child_hashes.append(new_hash[cp])
                else:
                    row = parent.get(cp)
                    child_hashes.append(row["hash"] if row else _EMPTY)
            new_hash[prefix] = (
                _EMPTY if all(h == _EMPTY for h in child_hashes)
                else config.hash_parts(*(h.encode("ascii") for h in child_hashes))
            )

    rows = {"paths": [], "levels": [], "hashes": [], "buckets": []}
    for path, h in new_hash.items():
        prow = parent.get(path)
        if prow is not None and prow["hash"] == h:
            continue                       # unchanged subtree — inherit, write nothing
        rows["paths"].append(_path_str(path))
        rows["levels"].append(len(path))
        rows["hashes"].append(h)
        rows["buckets"].append(json.dumps(new_bucket.get(path) if len(path) == depth else None))
    return rows, new_hash.get((), _EMPTY)


class MerkleStore:
    def __init__(self, depth: Optional[int] = None):
        self._depth = config.MERKLE_DEPTH if depth is None else depth

    async def commit_tree(
        self, s, graph_id: str, branch_id: str, commit_id: str, commit_seq: int,
        changes: Dict[str, Optional[str]],
    ) -> str:
        """Incrementally build & persist the CoW tree for a commit; return the root.

        ``changes``: ``entity_id -> content_hash`` (upsert) or ``None`` (remove).
        Parent values are read as-of ``commit_seq - 1`` on this branch.
        """
        depth = self._depth
        if not changes:
            return await self.root_at(s, graph_id, branch_id, commit_seq - 1)

        # The hashing either side of the one read is pure CPU — for a 200k-entity commit, over a
        # second of it — and runs in a worker thread: the event loop carries every other job.
        by_leaf, dirty_internal, need = await asyncio.to_thread(_touched, changes, depth)
        parent = await self._as_of_many(s, graph_id, branch_id, need, commit_seq - 1)
        rows, root = await asyncio.to_thread(_rebuilt, by_leaf, dirty_internal, parent, depth)
        keys = dict(graph_id=graph_id, branch_id=branch_id, commit_id=commit_id, commit_seq=commit_seq)
        for i in range(0, len(rows["paths"]), _INSERT_ROWS):
            await s.execute(_INSERT_PATHS, {**keys, **{c: v[i:i + _INSERT_ROWS] for c, v in rows.items()}})
        return root

    async def root_at(self, s, graph_id: str, branch_id: str, seq: int) -> str:
        if seq < 1:
            return _EMPTY
        row = (await s.execute(
            select(MerkleNodeORM.hash).where(
                MerkleNodeORM.graph_id == graph_id, MerkleNodeORM.branch_id == branch_id,
                MerkleNodeORM.path == "", MerkleNodeORM.commit_seq <= seq,
            ).order_by(MerkleNodeORM.commit_seq.desc()).limit(1)
        )).scalar_one_or_none()
        return row or _EMPTY

    async def diff(self, s, graph_id: str, branch_id: str, seq_m: int, seq_n: int) -> Dict[str, Tuple]:
        """Entities that differ between two commits — top-down walk, pruning equal
        subtrees → ``{entity_id: (hash_at_m, hash_at_n)}``."""
        out: Dict[str, Tuple] = {}
        await self._walk(s, graph_id, branch_id, (), seq_m, seq_n, out)
        return out

    async def verify(self, s, graph_id: str, branch_id: str, seq: int, live: Dict[str, str]) -> bool:
        """Integrity check: the persisted root at ``seq`` equals a tree freshly
        built from ``live`` (``{entity_id: content_hash}``)."""
        from .merkle import MerkleTree
        return await self.root_at(s, graph_id, branch_id, seq) == MerkleTree.build(live, self._depth).root

    # ---- internals -------------------------------------------------------- #
    async def _as_of_many(self, s, graph_id, branch_id, paths: Iterable[Path], seq: int,
                          *, with_bucket: bool = True) -> Dict[Path, dict]:
        """Each path's newest row at or before ``seq``: one backward probe of ``ix_merkle_asof``
        per path, stopping at the first row (a LATERAL ``LIMIT 1``), and only the winner's bucket
        read. A ``DISTINCT ON (path)`` read and sorted every row each path ever had, buckets
        included — and a commit that changes most entities rewrites nearly every leaf, so each such
        publish made the next one's read longer. The paths go as one array per chunk."""
        path_strs = [_path_str(p) for p in paths]
        if not path_strs or seq < 1:
            return {}
        out: Dict[Path, dict] = {}
        conn = await s.connection()
        for i in range(0, len(path_strs), _AS_OF_CHUNK):
            stmt = _AS_OF_BUCKETS if with_bucket else _AS_OF_HASHES
            for p, h, b in (await conn.execute(stmt, {
                    "graph_id": graph_id, "branch_id": branch_id, "seq": seq,
                    "paths": path_strs[i:i + _AS_OF_CHUNK]})).all():
                out[_parse_path(p)] = {"hash": h, "bucket": b}
        return out

    async def _walk(self, s, graph_id, branch_id, prefix: Path, m: int, n: int, out: Dict[str, Tuple]) -> None:
        """Breadth-first: one batched as-of read per commit per LEVEL, descending only
        into subtrees whose hashes differ. The depth-first walk this replaces issued two
        queries per tree node visited — every sibling of every differing node included —
        so a 10,000-edge commit's diff cost ~255,000 round trips and dominated its
        projection (75 s of 78 s, measured); this costs ~2 per level."""
        # Hashes only while walking; a leaf's bucket (its entity→hash map, the bulk of a
        # row) is read only once that leaf is known to differ — not for every sibling.
        frontier = [prefix]
        while frontier:
            at_m = await self._as_of_many(s, graph_id, branch_id, frontier, m, with_bucket=False)
            at_n = await self._as_of_many(s, graph_id, branch_id, frontier, n, with_bucket=False)
            differing = [
                p for p in frontier
                if ((at_m.get(p) or {}).get("hash") or _EMPTY) != ((at_n.get(p) or {}).get("hash") or _EMPTY)
            ]
            leaves = [p for p in differing if len(p) == self._depth]
            if leaves:
                bm_all = await self._as_of_many(s, graph_id, branch_id, leaves, m)
                bn_all = await self._as_of_many(s, graph_id, branch_id, leaves, n)
                for p in leaves:
                    bm = (bm_all.get(p) or {}).get("bucket") or {}
                    bn = (bn_all.get(p) or {}).get("bucket") or {}
                    for eid in set(bm) | set(bn):
                        if bm.get(eid) != bn.get(eid):
                            out[eid] = (bm.get(eid), bn.get(eid))
            frontier = [p + (idx,) for p in differing if len(p) < self._depth
                        for idx in range(_FANOUT)]
