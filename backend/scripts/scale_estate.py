"""The Graph board's scale estate, in Python: the same ~5.3M entities and ~6M relationships the
browser harness generates (``frontend/src/harness/graphScaleFixtures.ts``), from the same spec
(``frontend/src/harness/scaleEstateSpec.json``), so the backend benchmark
(``scripts/bench_board_scale.py``) seeds exactly the estate the board is measured on. A golden
sample (``frontend/src/harness/__golden__/scaleEstate.sample.json``) holds the two in step
(``tests/test_scale_estate_golden.py``).

Every fact is a pure function of the URN (``r:<i>`` a domain, ``o:<i>`` a top-level table, ``…/f:<j>``
a folder or a table, ``…/c:<k>`` a column) and an FNV-1a hash of it — the rules are documented
in the TypeScript. Two ways in:

* per URN — ``kind_of``, ``name_of``, ``children_of`` (unordered: the server orders children
  itself), ``child_count``, ``parents_of``, ``hubs``, ``flows_from``, ``top_level``;
* the whole estate — ``walk()``, a generator over every entity in breadth-first order and every
  relationship (``CONTAINS`` for each parent, the extra parents of shared folders and the cycle
  included; ``FLOWS_TO`` lineage), holding one frontier of containers, never the estate.
  ``budget`` stops after that many entities (keeping every relationship between them);
  ``ScaleEstate(roots=N)`` scales the estate down.

Run it to count an estate::

    python -m backend.scripts.scale_estate --roots 10
"""
from __future__ import annotations

import argparse
import json
import time
from collections import deque
from pathlib import Path
from typing import Any, Deque, Dict, Iterator, List, NamedTuple, Optional, Set, Tuple, Union

SPEC_PATH = Path(__file__).resolve().parents[2] / "frontend" / "src" / "harness" / "scaleEstateSpec.json"

CONTAINS = "CONTAINS"
FLOWS_TO = "FLOWS_TO"
KINDS = ("domain", "folder", "table", "column")

FNV_OFFSET = 2166136261
FNV_PRIME = 16777619
_MASK = 0xFFFFFFFF


def fnv1a(s: str, h: int = FNV_OFFSET) -> int:
    """``hash`` of ``graphFixtures.ts``: 32-bit FNV-1a over UTF-16 code units (``charCodeAt``,
    ``Math.imul``, ``>>> 0``). Pass ``h`` — the hash of a prefix — to hash ``prefix + s``."""
    if s.isascii():
        for c in s.encode():
            h = ((h ^ c) * FNV_PRIME) & _MASK
        return h
    data = s.encode("utf-16-le")
    for i in range(0, len(data), 2):
        h = ((h ^ (data[i] | data[i + 1] << 8)) * FNV_PRIME) & _MASK
    return h


def load_spec(path: Optional[Union[str, Path]] = None) -> Dict[str, Any]:
    with open(path or SPEC_PATH, encoding="utf-8") as f:
        return json.load(f)


class Node(NamedTuple):
    urn: str
    name: str
    kind: str
    child_count: int
    depth: int
    #: The primary parent (the URN's own path) and its kind; None at the top.
    parent: Optional[str]
    parent_kind: Optional[str]
    #: ``fnv1a(urn)`` (0 for a column: nothing about a column reads it).
    hash: int


class Edge(NamedTuple):
    source: str
    target: str
    type: str
    source_kind: str
    target_kind: str


def _parent_path(urn: str) -> Optional[str]:
    i = urn.rfind("/")
    return None if i < 0 else urn[:i]


def _index_of(seg: str) -> int:
    return int(seg[seg.index(":") + 1:])


def depth_of(urn: str) -> int:
    """Depth below the top of the estate (a domain or an orphan is 0)."""
    return urn.count("/")


class ScaleEstate:
    def __init__(self, spec: Optional[Dict[str, Any]] = None, *, roots: Optional[int] = None):
        self.spec = dict(spec or load_spec())
        if roots is not None:
            self.spec["roots"] = int(roots)
        s = self.spec
        self.roots: int = int(s["roots"])
        self.orphans: int = int(s["orphans"])
        self.levels: List[Dict[str, Any]] = s["levels"]
        self.L = len(self.levels)
        self.wide: Dict[str, int] = {k: int(v) for k, v in s["wide"].items()}
        self.cycle: str = s["cycle"]
        self.cycle_inner = f"{self.cycle}/f:0"
        self.chain_every: int = int(s["chains"]["every"])
        self.chain_fan: int = int(s["chains"]["fan"])
        self.chain_depth: int = int(s["chains"]["depth"])
        self.columns_every: int = int(s["columns"]["every"])
        self.columns_count: int = int(s["columns"]["count"])
        self.shared_every: int = int(s["shared"]["every"])
        self.shared_depth: int = int(s["shared"]["depth"])
        self.lineage_every: int = int(s["lineage"]["every"])
        self.lineage_hubs: int = int(s["lineage"]["hubs"])
        self.words: Dict[str, List[str]] = s["words"]
        # ``hash % 10000 < share × 10000`` — the same float comparison as the TypeScript.
        self._share: List[float] = [lv["share"] * 10000 for lv in self.levels]
        self._kinds: Dict[str, str] = {}
        self._hubs: Optional[List[str]] = None

    # ── Per URN ───────────────────────────────────────────────────────

    def _chain_start(self, urn: str) -> bool:
        return fnv1a(urn) % self.chain_every == 0

    def _on_chain(self, urn: str) -> bool:
        segs = urn.split("/")
        if len(segs) - 1 < self.L:
            return False
        if not self._chain_start("/".join(segs[:self.L + 1])):
            return False
        return all(s == "f:0" for s in segs[self.L + 1:])

    def kind_of(self, urn: str) -> str:
        known = self._kinds.get(urn)
        if known:
            return known
        segs = urn.split("/")
        if segs[-1].startswith("c:"):
            kind = "column"
        elif len(segs) == 1:
            kind = "table" if urn.startswith("o:") else "domain"
        elif urn in self.wide or urn == self.cycle or urn == self.cycle_inner:
            kind = "folder"
        else:
            d = len(segs) - 1
            if d < self.L:
                kind = "folder" if fnv1a(urn) % 10000 < self._share[d] else "table"
            else:
                kind = "folder" if self._on_chain(urn) and d < self.chain_depth else "table"
        self._kinds[urn] = kind
        return kind

    def rule_fan(self, urn: str) -> int:
        """How many folders and tables an entity holds by the depth rules (extras aside)."""
        if urn in self.wide:
            return self.wide[urn]
        kind = self.kind_of(urn)
        if kind != "domain" and kind != "folder":
            return 0
        d = depth_of(urn)
        if d < self.L:
            return int(self.levels[d]["fan"])
        return self.chain_fan if self._on_chain(urn) and d < self.chain_depth else 0

    def _columns_of(self, urn: str) -> List[str]:
        if fnv1a(urn) % self.columns_every != 0:
            return []
        return [f"{urn}/c:{k}" for k in range(self.columns_count)]

    def sibling(self, urn: str, delta: int) -> Optional[str]:
        parent = _parent_path(urn)
        if parent is None:
            return None
        i = _index_of(urn.rsplit("/", 1)[1]) + delta
        if i < 0 or i >= self.rule_fan(parent):
            return None
        return f"{parent}/f:{i}"

    def is_shared(self, urn: str) -> bool:
        """A folder also held by its parent's next sibling."""
        return (depth_of(urn) == self.shared_depth and self.kind_of(urn) == "folder"
                and fnv1a(f"{urn}#shared") % self.shared_every == 0)

    def name_of(self, urn: str) -> str:
        w = self.words
        segs = urn.split("/")
        last = segs[-1]
        i = _index_of(last)
        if last.startswith("c:"):
            cols = w["columns"]
            return cols[i % len(cols)] + (f"_{i // len(cols)}" if i >= len(cols) else "")
        if len(segs) == 1:
            if urn.startswith("o:"):
                return f"{w['tables'][i % len(w['tables'])]}_orphan_{i}"
            doms = w["domains"]
            return doms[i % len(doms)] + (f" {i // len(doms) + 1}" if i >= len(doms) else "")
        h = fnv1a(urn)
        if self.kind_of(urn) == "folder":
            zones = w["zones"]
            return f"{zones[(i + (h >> 5)) % len(zones)]}_{i}"
        tables = w["tables"]
        return tables[(i + (h >> 7)) % len(tables)] + (f"_{i // len(tables)}" if i >= len(tables) else "")

    def children_of(self, urn: str) -> List[str]:
        """What an entity holds — in rule order, extras last (the server orders children itself)."""
        kind = self.kind_of(urn)
        if kind == "column":
            return []
        if kind == "table":
            return self._columns_of(urn)
        kids = [f"{urn}/f:{j}" for j in range(self.rule_fan(urn))]
        # Folders its previous sibling holds and shares with it.
        prev = self.sibling(urn, -1) if kind == "folder" else None
        if prev and self.kind_of(prev) == "folder" and depth_of(urn) + 1 == self.shared_depth:
            for j in range(self.rule_fan(prev)):
                y = f"{prev}/f:{j}"
                if self.is_shared(y):
                    kids.append(y)
        if urn == self.cycle_inner:
            kids.append(self.cycle)
        return kids

    def child_count(self, urn: str) -> int:
        return len(self.children_of(urn))

    def parents_of(self, urn: str) -> List[str]:
        primary = _parent_path(urn)
        out = [primary] if primary else []
        if self.is_shared(urn):
            nxt = self.sibling(primary, 1)
            if nxt and self.kind_of(nxt) == "folder":
                out.append(nxt)
        if urn == self.cycle:
            out.append(self.cycle_inner)
        return out

    def hubs(self) -> List[str]:
        """The first table under each of the first domains."""
        if self._hubs is None:
            self._hubs = []
            for k in range(min(self.lineage_hubs, self.roots)):
                root = f"r:{k}"
                for j in range(self.rule_fan(root)):
                    t = f"{root}/f:{j}"
                    if self.kind_of(t) == "table":
                        self._hubs.append(t)
                        break
        return self._hubs

    def flows_from(self, urn: str) -> List[str]:
        """The tables a table flows into."""
        if self.kind_of(urn) != "table":
            return []
        out: List[str] = []
        hs = self.hubs()
        if fnv1a(f"{urn}#flow") % self.lineage_every == 0 and hs:
            hub = hs[(fnv1a(urn) >> 8) % len(hs)]
            if hub != urn:
                out.append(hub)
        if fnv1a(f"{urn}#next") % self.lineage_every == 0:
            nxt = self.sibling(urn, 1)
            if nxt and self.kind_of(nxt) == "table":
                out.append(nxt)
        return out

    def top_level(self) -> List[str]:
        """The entities no one contains (unordered)."""
        return [f"r:{i}" for i in range(self.roots)] + [f"o:{i}" for i in range(self.orphans)]

    # ── The whole estate ──────────────────────────────────────────────

    def walk(self, budget: Optional[int] = None, *, primary_edges: bool = True
             ) -> Iterator[Union[Node, Edge]]:
        """Every entity in breadth-first order (top level, then depth 1, …), each followed by its
        primary ``CONTAINS`` edge (unless ``primary_edges`` is False: ``Node.parent`` says it), the
        extra ``CONTAINS`` of shared folders and the cycle, and ``FLOWS_TO`` lineage — each edge
        after both its ends. ``budget`` stops after that many entities and keeps every edge
        between them. Memory: the frontier of containers (about 150k at 5.3M), plus the set of
        entities yielded when ``budget`` is given."""
        W = self.words
        zones, tables, columns, domains = W["zones"], W["tables"], W["columns"], W["domains"]
        nz, nt, nc, nd = len(zones), len(tables), len(columns), len(domains)
        L, share, levels = self.L, self._share, self.levels
        level_fan = [int(lv["fan"]) for lv in levels]
        wide, cycle, cycle_inner = self.wide, self.cycle, self.cycle_inner
        forced = set(wide) | {cycle, cycle_inner}
        chain_every, chain_fan, chain_depth = self.chain_every, self.chain_fan, self.chain_depth
        col_every, col_count = self.columns_every, self.columns_count
        shared_every, shared_depth = self.shared_every, self.shared_depth
        lin_every = self.lineage_every
        hubs = self.hubs()
        n_hubs = len(hubs)
        hub_set = set(hubs)
        hubs_seen: Set[str] = set()
        #: Flows into a hub not yet yielded: (source, hub).
        deferred: List[Tuple[str, str]] = []
        yielded: Optional[Set[str]] = set() if budget is not None else None
        left = budget if budget is not None else -1
        f = fnv1a

        def fan_of(urn: str, depth: int, on_chain: bool) -> int:
            if urn in wide:
                return wide[urn]
            if depth < L:
                return level_fan[depth]
            return chain_fan if on_chain and depth < chain_depth else 0

        def shared_extras(prev: str, prev_h: int, prev_fan: int) -> List[str]:
            """The folders ``prev`` holds and shares with its next sibling (``is_shared``)."""
            out = []
            d = depth_of(prev) + 1
            if d != shared_depth:
                return out
            ps = f("/f:", prev_h)
            for j in range(prev_fan):
                sj = str(j)
                y = f"{prev}/f:{sj}"
                hy = f(sj, ps)
                if y in forced:
                    kind = "folder"
                elif d < L:
                    kind = "folder" if hy % 10000 < share[d] else "table"
                else:
                    kind = self.kind_of(y)
                if kind == "folder" and f("#shared", hy) % shared_every == 0:
                    out.append(y)
            return out

        # The frontier: containers to open, in the order they were yielded —
        # (urn, hash, kind, depth, on_chain, rule fan, extra children).
        queue: Deque[Tuple[str, int, str, int, bool, int, List[str]]] = deque()

        def table_flows(urn: str, h: int) -> Iterator[Edge]:
            """A table's flow into a hub (the next-sibling flow is the caller's)."""
            if n_hubs and f("#flow", h) % lin_every == 0:
                hub = hubs[(h >> 8) % n_hubs]
                if hub != urn:
                    if hub in hubs_seen:
                        yield Edge(urn, hub, FLOWS_TO, "table", "table")
                    else:
                        deferred.append((urn, hub))

        def saw_hub(urn: str) -> Iterator[Edge]:
            hubs_seen.add(urn)
            keep = []
            for src, hub in deferred:
                if hub == urn:
                    yield Edge(src, hub, FLOWS_TO, "table", "table")
                else:
                    keep.append((src, hub))
            deferred[:] = keep

        # ── The top level ──
        for i in range(self.roots):
            if left == 0:
                break
            urn = f"r:{i}"
            h = f(urn)
            fan = level_fan[0] if urn not in wide else wide[urn]
            name = domains[i % nd] + (f" {i // nd + 1}" if i >= nd else "")
            yield Node(urn, name, "domain", fan, 0, None, None, h)
            if yielded is not None:
                yielded.add(urn)
                left -= 1
            if fan:
                queue.append((urn, h, "domain", 0, False, fan, []))
        for i in range(self.orphans):
            if left == 0:
                break
            urn = f"o:{i}"
            h = f(urn)
            cols = col_count if h % col_every == 0 else 0
            yield Node(urn, f"{tables[i % nt]}_orphan_{i}", "table", cols, 0, None, None, h)
            if yielded is not None:
                yielded.add(urn)
                left -= 1
            yield from table_flows(urn, h)
            if cols:
                queue.append((urn, h, "table", 0, False, cols, []))

        # ── Breadth first ──
        while queue and left != 0:
            urn, h, kind, depth, on_chain, fan, extras = queue.popleft()
            # Extra children first: they were yielded by their own parents, earlier.
            for y in extras:
                if yielded is None or y in yielded:
                    yield Edge(urn, y, CONTAINS, kind, "folder")
            if kind == "table":
                # A table's columns.
                prefix = f"{urn}/c:"
                for k in range(fan):
                    if left == 0:
                        break
                    c = f"{prefix}{k}"
                    yield Node(c, columns[k % nc] + (f"_{k // nc}" if k >= nc else ""),
                               "column", 0, depth + 1, urn, "table", 0)
                    if yielded is not None:
                        yielded.add(c)
                        left -= 1
                    if primary_edges:
                        yield Edge(urn, c, CONTAINS, "table", "column")
                continue
            d = depth + 1
            prefix = f"{urn}/f:"
            ps = f("/f:", h)
            prev: Optional[Tuple[str, int, str, int]] = None     # (urn, hash, kind, fan)
            prev_next_flow = False
            for j in range(fan):
                if left == 0:
                    break
                sj = str(j)
                c = prefix + sj
                hc = f(sj, ps)
                # Its kind (kind_of), and whether it carries a chain on.
                c_on_chain = False
                if c in forced:
                    ck = "folder"
                elif d < L:
                    ck = "folder" if hc % 10000 < share[d] else "table"
                else:
                    c_on_chain = (hc % chain_every == 0) if d == L else (on_chain and j == 0)
                    ck = "folder" if c_on_chain and d < chain_depth else "table"
                if ck == "folder":
                    cfan = fan_of(c, d, c_on_chain)
                    c_extras: List[str] = []
                    # Folders its previous sibling holds and shares with it.
                    if prev is not None and prev[2] == "folder" and d + 1 == shared_depth:
                        c_extras = shared_extras(prev[0], prev[1], prev[3])
                    if c == cycle_inner:
                        c_extras.append(cycle)
                    yield Node(c, f"{zones[(j + (hc >> 5)) % nz]}_{sj}", "folder",
                               cfan + len(c_extras), d, urn, kind, hc)
                    if yielded is not None:
                        yielded.add(c)
                        left -= 1
                    if primary_edges:
                        yield Edge(urn, c, CONTAINS, kind, "folder")
                    prev_next_flow = False          # a table flows only into a table
                    if cfan or c_extras:
                        queue.append((c, hc, "folder", d, c_on_chain, cfan, c_extras))
                    prev = (c, hc, "folder", cfan)
                else:
                    cols = col_count if hc % col_every == 0 else 0
                    yield Node(c, tables[(j + (hc >> 7)) % nt] + (f"_{j // nt}" if j >= nt else ""),
                               "table", cols, d, urn, kind, hc)
                    if yielded is not None:
                        yielded.add(c)
                        left -= 1
                    if primary_edges:
                        yield Edge(urn, c, CONTAINS, kind, "table")
                    if prev_next_flow:
                        yield Edge(prev[0], c, FLOWS_TO, "table", "table")
                    yield from table_flows(c, hc)
                    prev_next_flow = j + 1 < fan and f("#next", hc) % lin_every == 0
                    if cols:
                        queue.append((c, hc, "table", d, False, cols, []))
                    prev = (c, hc, "table", 0)
                if c in hub_set:
                    yield from saw_hub(c)

        # Out of budget: what is still waiting to open has extra edges between entities yielded.
        if yielded is not None:
            for urn, _, kind, _, _, _, extras in queue:
                for y in extras:
                    if y in yielded:
                        yield Edge(urn, y, CONTAINS, kind, "folder")
        for src, hub in deferred:
            if yielded is None or hub in yielded:
                yield Edge(src, hub, FLOWS_TO, "table", "table")


def main() -> None:
    args = argparse.ArgumentParser(description="Count the scale estate (entities and relationships by kind).")
    args.add_argument("--roots", type=int, default=None, help="Domains (default: the spec's).")
    args.add_argument("--nodes", type=int, default=None, help="Stop after this many entities.")
    opts = args.parse_args()
    estate = ScaleEstate(roots=opts.roots)
    started = time.perf_counter()
    nodes: Dict[str, int] = {}
    edges: Dict[str, int] = {}
    deepest = 0
    for item in estate.walk(opts.nodes):
        if isinstance(item, Node):
            nodes[item.kind] = nodes.get(item.kind, 0) + 1
            deepest = max(deepest, item.depth)
        else:
            edges[item.type] = edges.get(item.type, 0) + 1
    took = time.perf_counter() - started
    print(json.dumps({"roots": estate.roots, "nodes": nodes, "totalNodes": sum(nodes.values()),
                      "edges": edges, "totalEdges": sum(edges.values()), "deepest": deepest,
                      "seconds": round(took, 1)}, indent=1))


if __name__ == "__main__":
    main()
