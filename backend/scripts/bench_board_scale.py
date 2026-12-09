"""The Graph board's reads, timed on the scale estate (plan PS0, "measure first").

Seeds FalkorDB with the estate the browser harness generates (``scripts/scale_estate.py``, the
same spec: ~5.38M entities, ~6.2M relationships), as the platform stores it — one label per
entity type (``domain``, ``folder``, ``table``, ``column``), the platform's node properties,
``CONTAINS`` and ``FLOWS_TO`` relationships, the indexes ``ensure_indices`` creates — then times
the board's requests through the provider methods their endpoints call, warm and with the
response cache bypassed, at 1, 4 and 8 concurrent readers (separate processes, as API workers):

* ``top.first`` / ``top.cursor`` / ``top.type`` — ``/nodes/top-level``: the first page with its
  count, a deep cursor (the count as the count side-cache serves it), one entity type;
* ``children.300`` — a domain's first page (``/children-with-edges``, as the board asks it:
  100 rows, ``lineageScope=siblings``); ``children.100k.*`` — the 100,000-child folder
  ``r:0/f:0`` at its first page, at a deep cursor and at offset 50,000;
* ``children.batch`` — ``/nodes/children-batch`` as ``loadChildrenBatch`` sends it: 50 parents ×
  100, each at its own offset (a fifth of them at their second page, as after Show more);
* ``chains.cold`` / ``chains.cached`` — ``/nodes/ancestor-chains`` for 1,000 urns down to depth
  30 (shared folders included): walked (the chain cache bypassed), and answered from the cache;
* ``nodes.byurn`` — ``/nodes/query``: 1,000 nodes by urn with child counts;
* ``edges.between`` — ``/edges/between`` over a drawn set of ~500; ``edges.prime`` — the
  board's lineage priming (``/edges/query`` from and to 25 rows);
* ``agg.lineage`` — ``/edges/aggregated`` among what the board draws closed (the domains, and
  folders of the domains opened: 150) — what it serves without the roll-up backfill, unless
  ``--aggregate`` runs the backfill first;
* ``search.first`` / ``search.count`` / ``search.inside`` — ``/search/advanced`` as the board
  sends it (its box's default: a word's start in names, ``match`` ``fulltext``; ``searchOptions.ts``:
  pages of 1,000, the ancestor facet, ancestor paths, a candidate cap of 50,000; ``waitMs`` 800),
  in the scope the server stamps for a Graph
  view the wizard made (the view's types, no roots, 64 deep): its first answer, the answer with
  the exact count, and the same word inside ``r:0/f:0``. Each search runs on a data version of
  its own, as the first search after a write does — it pays the engine's once-per-version read
  of which labels keep raw properties; ``search.ancestors`` — ``/search/ancestor-counts`` for
  500 containers from a complete search's tally;
* ``types.counts`` — ``/types/counts``: how many of each type, counted live; ``types.page`` /
  ``types.page.deep`` — ``/nodes/page`` for the largest type as the Types tab asks it: 50 a page,
  in the order the store keeps it (the tab's order for a type of 25,000 or more), its first page
  and one at the cursor the tab holds after 100,000 (or half the type).

It reports p50 / p95 / max per request kind (a Markdown table; JSON with ``--out``), FalkorDB's
memory (``INFO memory``, ``GRAPH.MEMORY USAGE``), the ``GRAPH.EXPLAIN`` plan of every distinct
statement those reads send (``All Node Scan`` flagged), and every reply whose row count equals a
positive ``RESULTSET_SIZE``. Each reader runs the mix once untimed before its rounds, and reports
its statements slower than ``--slow-ms`` and its urn→label cache misses by request kind, so a
p95 far above its p50 has a cause. ``--profile`` adds ``GRAPH.PROFILE`` of every distinct
statement (records and milliseconds per operator).

``--spikes`` measures what PS3 rests on: ``count(n:L)``; a full-text index on ``displayName``
(build time, memory, word and word-prefix latency); an ``ID(n)`` range seek; an edge index as a
plan's entry point; a Redis ``ZRANGEBYLEX`` page against FalkorDB's ``ORDER BY … LIMIT`` at the
100,000-child folder (``GRAPH.PROFILE`` says whether it sorts the whole range). And what R6
builds on (``spike_words``, ``spike_roots``, ``spike_chains``, ``spike_type_pages``): ways to
find names by their words and word starts — exactly, against a scan — with what each costs in
memory and time; the parent count kept on every node, and roots and chains read from it; and a
type's first page sorted live, by the type's size. These write helper properties into the
graph, so they run last. ``--replay
trace.json`` replays a harness provider trace (``__harness.report.trace``, the graph harness
with ``?estate=scale&trace``), at its own pacing or as fast as it goes.

``--helpers`` writes the board's helpers whole first (``helpers_keeper.backfill_key``, as the
keeper writes a platform key's; a kept graph whose helpers are ready keeps them), so the reads
that may take them do: the stored child counts, the top level and the chains by the stored
parent count, a big container's pages from a sorted set on the cache. It reports how long that
took and the memory after it. ``GRAPH_HELPERS_READS=0`` in the environment times the same
graph's reads live. Not with ``--spikes``, which write and clear the same properties.

FalkorDB is falkordblite's (``pip install 'falkordblite==0.10.0'``): its bundled redis-server and
FalkorDB module, started on a local port with the production module arguments (docker-compose.yml)
and the stock image's ``RESULTSET_SIZE`` (10,000), persistence off — unless ``--host/--port`` name
a server. ``FALKORDB_MODULE`` names another module for that redis-server to load (a FalkorDB
release's ``falkordb-x64.so``: production's, docker-compose's 4.22.6, is its v4.22.6 asset).
0.10.0 bundles FalkorDB 4.18.3, production's major; 0.12 and later bundle 6.2, whose planner reads
several of these statements differently (the ancestor walk becomes an All Node Scan per urn), so
the run warns when the major differs. It warns too on an engine whose indexes lose their zero
entries when they are built again from an RDB (before 4.22.3, and 6.x: ``falkordb_engine``), such
as 0.10.0's: there the board reads its top level walking parents, not from the stored parent
count's index, and the report says which (``roots``). A
second, plain Redis is the provider's cache (the urn→label and chain caches), as in production;
the urn→label cache is filled as the platform's write path fills it.

Run (from the repository root; ~730k entities, a few minutes)::

    python -m backend.scripts.bench_board_scale --roots 10 --spikes --out board-10.json

The whole estate (5.38M entities, 6.2M relationships: ~4 minutes to seed at ~23k entities/s;
~5 GB of FalkorDB memory by the 10-domain run's ~1 KB per entity, more at peak)::

    python -m backend.scripts.bench_board_scale --spikes --keep --out board-5m.json

``--keep`` keeps the seeded graph (an RDB in ``--data-dir`` for falkordblite), so the next run
with ``--keep`` skips seeding; ``--nodes`` stops the estate after that many entities. The reads
with the board's helpers, then the same graph's without them::

    python -m backend.scripts.bench_board_scale --roots 10 --helpers --keep --out helpers.json
    GRAPH_HELPERS_READS=0 python -m backend.scripts.bench_board_scale --roots 10 --helpers --keep --out live.json
"""
from __future__ import annotations

import argparse
import asyncio
import bisect
import contextvars
import itertools
import json
import logging
import math
import multiprocessing as mp
import os
import random
import re
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import uuid
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))

from backend.scripts.scale_estate import (  # noqa: E402
    CONTAINS, FLOWS_TO, KINDS, Edge, Node, ScaleEstate,
)

LABELS = list(KINDS)                      # the ontology's type ids are the labels
TYPE_LEVEL = {"domain": 0, "folder": 1, "table": 2, "column": 3}
ROOT_TYPES = ["domain"]
PAGE = 100                                # CHILDREN_PAGE_SIZE (frontend/src/config/pagination.ts)
TOP_PAGE = 200                            # EXPLORER_TOP_LEVEL_PAGE (frontend/src/store/graphExplorer.ts)
TYPE_PAGE = 50                            # TYPE_PAGE (frontend/src/components/canvas/graph/navigator/TypesPanel.tsx)
WIDE = "r:0/f:0"
#: docker-compose.yml's falkordb/falkordb image.
PRODUCTION_FALKORDB = "4.22.6"
TAG_SETS = [["pii"], ["certified"], ["gold", "certified"]]           # graphScaleFixtures.ts nodeOf
OWNERS = ["usr_ada", "data-platform", "usr_grace", "finance-data"]
#: docker-compose.yml's FALKORDB_ARGS (THREAD_COUNT follows this machine's CPUs).
MODULE_ARGS = ["OMP_THREAD_COUNT", "1", "TIMEOUT_DEFAULT", "30000", "TIMEOUT_MAX", "180000",
               "MAX_QUEUED_QUERIES", "64", "QUERY_MEM_CAPACITY", "536870912", "CACHE_SIZE", "256",
               "EFFECTS_THRESHOLD", "0"]
#: The PS3 exit budget per request at 5M, p50 / p95 ms: board_budgets.json's targets.
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "board_budgets.json"),
          encoding="utf-8") as _budgets:
    TARGETS = {kind: tuple(budget) for kind, budget in json.load(_budgets)["targets"].items()}
log = logging.getLogger("bench_board_scale")


# ── Servers ───────────────────────────────────────────────────────────

def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class LocalServer:
    """falkordblite's redis-server on a local port — with the FalkorDB module and ``module_args``
    unless ``module_args`` is None — persistence off, until ``stop``."""

    def __init__(self, data_dir: str, module_args: Optional[List[str]], dbfilename: str):
        self.data_dir, self.module_args, self.dbfilename = data_dir, module_args, dbfilename
        self.port = _free_port()
        self.proc: Optional[subprocess.Popen] = None

    def start(self, timeout_s: float = 1800) -> "LocalServer":
        try:
            import redislite
        except ImportError:
            raise SystemExit("falkordblite is not installed: pip install 'falkordblite==0.10.0' "
                             "(or pass --host/--port)") from None
        import redis
        from redis.backoff import NoBackoff
        from redis.retry import Retry

        os.makedirs(self.data_dir, exist_ok=True)
        logfile = os.path.join(self.data_dir, f"{self.dbfilename}.log")
        cmd = [redislite.__redis_executable__, "--port", str(self.port), "--bind", "127.0.0.1",
               "--save", "", "--appendonly", "no", "--dir", self.data_dir,
               "--dbfilename", self.dbfilename, "--daemonize", "no", "--protected-mode", "no",
               "--loglevel", "warning", "--logfile", logfile]
        if self.module_args is not None:
            module = os.getenv("FALKORDB_MODULE") or redislite.__falkordb_module__
            cmd += ["--loadmodule", module, *self.module_args]
        # Its own session: a Ctrl-C reaches this process, which stops the server itself.
        self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     start_new_session=True)
        # A server loading a large graph can leave a PING unanswered past the read deadline
        # (FalkorDB builds its indexes as the load ends): that is still loading, not a failure.
        client = redis.Redis(host="127.0.0.1", port=self.port, socket_timeout=5,
                             retry=Retry(NoBackoff(), 0))
        deadline = time.monotonic() + timeout_s
        while True:
            if self.proc.poll() is not None:
                raise SystemExit(f"redis-server exited with {self.proc.returncode}: see {logfile}")
            try:
                client.ping()
                return self
            except (redis.BusyLoadingError, redis.ConnectionError, redis.TimeoutError):
                if time.monotonic() > deadline:
                    raise SystemExit(f"redis-server did not answer in {timeout_s:.0f}s: see {logfile}") from None
                time.sleep(0.2)

    def stop(self, *, save: bool = False) -> None:
        import redis
        from redis.backoff import NoBackoff
        from redis.retry import Retry

        if self.proc is None or self.proc.poll() is not None:
            return
        # No read deadline and no retry: a SAVE at 5M entities takes most of a minute, and redis-py
        # gives a reply up after 5 s by default, then sends the command again.
        client = redis.Redis(host="127.0.0.1", port=self.port, socket_timeout=None,
                             retry=Retry(NoBackoff(), 0))
        try:
            if save:
                client.save()
            client.shutdown(nosave=True)
        except redis.ConnectionError:
            pass  # already down: a shutdown closes the connection it was sent on
        try:
            self.proc.wait(timeout=120)
        except subprocess.TimeoutExpired:
            self.proc.kill()


# ── Seeding ───────────────────────────────────────────────────────────

_PROPS = ("urn: r[1], displayName: r[2], qualifiedName: '', description: '', tags: r[4], "
          "layerAssignment: '', childCount: r[3], sourceSystem: 'scale-estate', lastSyncedAt: '', "
          "propertiesRaw: '{{}}', level: {level}, searchableText: r[5]")


def _node_row(n: Node) -> list:
    """``[parent, urn, name, childCount, tags, searchableText, owner]`` — the facts the harness's
    ``nodeOf`` gives a table (tags, owner), and the text search reads as the write path builds it
    (``_compute_searchable_text``: name, string properties, tags; lowercased)."""
    tags: List[str] = []
    owner = None
    if n.kind == "table":
        if n.hash % 3 == 0:
            tags = TAG_SETS[(n.hash >> 4) % 3]
        if n.hash % 3 != 1:
            owner = OWNERS[(n.hash >> 6) % 4]
    text = " ".join([n.name, *([owner] if owner else []), *tags]).lower()
    return [n.parent or "", n.urn, n.name, n.child_count, json.dumps(tags), text, owner]


class Sampler:
    """What the requests are asked about, picked while the estate streams by: the top level, the
    wide folder's children, and reservoirs by depth, of depth-1 folders, of tables, and of the
    entities with a second parent."""

    def __init__(self, seed: int = 7, keep: int = 20_000):
        self.rng = random.Random(seed)
        self.keep = keep
        self.top: List[Tuple[str, str]] = []                 # (name, urn)
        self.top_kinds: Dict[str, int] = defaultdict(int)    # the top level's entities by type
        self.wide: List[Tuple[str, str]] = []                # (name, urn) of WIDE's children
        self.pools: Dict[str, List[str]] = defaultdict(list)
        self.seen: Dict[str, int] = defaultdict(int)
        self.second_parent: List[str] = []
        self.counts: Dict[str, int] = defaultdict(int)
        self.edges: Dict[str, int] = defaultdict(int)
        #: Each depth-1 folder's child count: which can be asked a second page.
        self.child_counts: Dict[str, int] = {}

    def _offer(self, pool: str, urn: str) -> None:
        self.seen[pool] += 1
        items = self.pools[pool]
        if len(items) < self.keep:
            items.append(urn)
        else:
            j = self.rng.randrange(self.seen[pool])
            if j < self.keep:
                items[j] = urn

    def node(self, n: Node) -> None:
        self.counts[n.kind] += 1
        if n.depth == 0:
            self.top.append((n.name, n.urn))
            self.top_kinds[n.kind] += 1
        if n.parent == WIDE:
            self.wide.append((n.name, n.urn))
        bucket = "column" if n.kind == "column" else (str(n.depth) if n.depth <= 3 else "deep")
        self._offer(bucket, n.urn)
        if n.depth >= 25:
            self._offer("bottom", n.urn)
        if n.kind == "table":
            self._offer("table", n.urn)
        if n.kind == "folder" and n.depth == 1 and n.child_count and n.urn not in (WIDE, "r:1/f:0"):
            self._offer("folder1", n.urn)
            self.child_counts[n.urn] = n.child_count

    def edge(self, e: Edge) -> None:
        """An edge of a walk without primary edges: a ``CONTAINS`` is a second parent."""
        self.edges[e.type] += 1
        if e.type == CONTAINS:
            self.second_parent.append(e.target)


async def seed(graph, estate: ScaleEstate, budget: Optional[int], cache, label_key: str,
               sampler: Sampler, batch: int, timeout_ms: int) -> Dict[str, Any]:
    """Stream the estate into ``graph``: each BFS level's entities created with their primary
    ``CONTAINS`` (one statement per parent label and label, its parent sought by urn), then the
    other edges, both ends sought by urn — and their labels into the urn→label cache."""
    for label in LABELS:
        await graph.query(f"CREATE INDEX FOR (n:{label}) ON (n.urn)")
    node_buf: Dict[Tuple[str, str], List[list]] = defaultdict(list)
    edge_buf: Dict[Tuple[str, str, str], List[list]] = defaultdict(list)
    labels: Dict[str, str] = {}
    started = time.perf_counter()
    stats = {"statements": 0, "nodes": 0}

    async def run(cypher: str, rows: list) -> None:
        await graph.query(cypher, {"rows": rows}, timeout=timeout_ms)
        stats["statements"] += 1

    async def flush_nodes() -> None:
        for (pk, k), rows in node_buf.items():
            if not rows:
                continue
            props = _PROPS.format(level=TYPE_LEVEL[k])
            if pk:
                await run(f"UNWIND $rows AS r MATCH (p:{pk} {{urn: r[0]}}) "
                          f"CREATE (p)-[:{CONTAINS} {{id: 'contains:' + r[0] + '>' + r[1], "
                          f"confidence: 1.0, properties: '{{}}'}}]->(n:{k} {{{props}}}) "
                          "SET n.owner = r[6]", rows)
            else:
                await run(f"UNWIND $rows AS r CREATE (n:{k} {{{props}}}) SET n.owner = r[6]", rows)
            rows.clear()
        if labels:
            await cache.hset(label_key, mapping=labels)
            labels.clear()

    async def flush_edges() -> None:
        await flush_nodes()                     # both ends first
        for (t, sk, tk), rows in edge_buf.items():
            if rows:
                prefix = "contains" if t == CONTAINS else "flow"
                await run(f"UNWIND $rows AS r MATCH (a:{sk} {{urn: r[0]}}) MATCH (b:{tk} {{urn: r[1]}}) "
                          f"CREATE (a)-[:{t} {{id: '{prefix}:' + r[0] + '>' + r[1], confidence: 1.0, "
                          "properties: '{}'}]->(b)", rows)
                rows.clear()

    depth = 0
    last_report = time.monotonic()
    for item in estate.walk(budget, primary_edges=False):
        if isinstance(item, Node):
            if item.depth != depth:
                await flush_nodes()             # a level's parents before its children
                depth = item.depth
            sampler.node(item)
            node_buf[(item.parent_kind or "", item.kind)].append(_node_row(item))
            labels[item.urn] = item.kind
            stats["nodes"] += 1
            if len(node_buf[(item.parent_kind or "", item.kind)]) >= batch:
                await flush_nodes()
        else:
            sampler.edge(item)
            rows = edge_buf[(item.type, item.source_kind, item.target_kind)]
            rows.append([item.source, item.target])
            if len(rows) >= batch:
                await flush_edges()
        if time.monotonic() - last_report > 30:
            last_report = time.monotonic()
            took = time.perf_counter() - started
            log.info("seeding: %s entities in %.0fs (%.0f/s)", f"{stats['nodes']:,}", took,
                     stats["nodes"] / took)
    await flush_edges()
    await cache.expire(label_key, 7 * 24 * 3600)
    stats["seconds"] = round(time.perf_counter() - started, 1)
    return stats


async def sample_only(estate: ScaleEstate, budget: Optional[int], cache, label_key: str,
                      sampler: Sampler) -> None:
    """A graph seeded before (``--keep``): the same walk, for the samples and the label cache."""
    labels: Dict[str, str] = {}
    for item in estate.walk(budget, primary_edges=False):
        if isinstance(item, Node):
            sampler.node(item)
            labels[item.urn] = item.kind
            if len(labels) >= 20_000:
                await cache.hset(label_key, mapping=labels)
                labels.clear()
        else:
            sampler.edge(item)
    if labels:
        await cache.hset(label_key, mapping=labels)
    await cache.expire(label_key, 7 * 24 * 3600)


async def wait_for_indexes(graph, timeout_s: float = 3600) -> float:
    """Until every index reports itself operational; how long that took."""
    started = time.perf_counter()
    while True:
        res = await graph.ro_query("CALL db.indexes() YIELD label, status RETURN label, status")
        pending = [r for r in res.result_set if str(r[1]).upper() != "OPERATIONAL"]
        if not pending or time.perf_counter() - started > timeout_s:
            return time.perf_counter() - started
        await asyncio.sleep(0.5)


# ── The provider, as the board's endpoints use it ────────────────────

#: Set around a ``chains.cold`` request: the provider's chain cache answers nothing.
COLD = contextvars.ContextVar("cold", default=False)
#: The request kind a statement is sent for.
KIND = contextvars.ContextVar("kind", default="")


def make_provider(cfg: Dict[str, Any]):
    """A FalkorDBProvider configured as ContextEngine configures it for this estate's ontology:
    ``CONTAINS`` containment, ``FLOWS_TO`` lineage, levels per type."""
    from backend.app.providers.falkordb_provider import FalkorDBProvider

    # Before a query the provider reads its graph's generation off the job-bus Redis: one GET
    # at most every 2 s, bounded at 0.25 s (``graph_generation.py``). With no bus that read
    # waits out its bound, and every read after two quiet seconds paid 250 ms that production
    # never pays. The cache Redis stands in for the bus (readers inherit it).
    os.environ.setdefault("REDIS_URL", cfg["cache_url"])
    p = FalkorDBProvider(host=cfg["host"], port=cfg["port"], graph_name=cfg["graph"],
                         auth_enabled=False, cache_redis_url=cfg["cache_url"], auto_reconcile=False)
    p.set_containment_edge_types([CONTAINS], from_ontology=True)
    p.set_resolved_edge_metadata({CONTAINS: {"isContainment": True}, FLOWS_TO: {"isLineage": True}},
                                 [FLOWS_TO])
    original = p._cached_ancestor_chains

    async def cached_chains(urns):
        return {} if COLD.get() else await original(urns)

    p._cached_ancestor_chains = cached_chains
    return p


async def connect(cfg: Dict[str, Any], p=None):
    p = p or make_provider(cfg)
    await p._ensure_connected()
    p.set_entity_type_levels(TYPE_LEVEL)       # starts a background probe: needs the loop
    return p


class Recorder:
    """Every statement the provider sends (by its Cypher text): the request kinds and provider
    ops it served, how often, its largest reply, the parameters it was first sent with; and the
    replies whose row count is exactly ``RESULTSET_SIZE`` (positive): cut there, silently. Also
    the statements slower than ``slow_ms`` (when given), and by request kind the urns whose
    label the urn→label cache did not give (one at a time, or in bulk) — each of which anchors a
    read on every node."""

    SLOW_KEPT = 200

    def __init__(self, p, resultset_size: int, keep_statements: bool, slow_ms: Optional[float] = None):
        self.statements: Dict[str, Dict[str, Any]] = {}
        self.capped: Dict[str, int] = defaultdict(int)
        self.slow: List[Tuple[str, float, str]] = []
        self.misses: Dict[str, int] = defaultdict(int)
        original = p._read_query
        original_label = p._get_cached_label
        original_bulk = p._resolve_urn_labels_bulk

        async def cached_label(urn):
            label = await original_label(urn)
            if label is None:
                self.misses[KIND.get()] += 1
            return label

        async def bulk_labels(urns):
            labels = await original_bulk(urns)
            self.misses[KIND.get()] += sum(1 for label in labels.values() if label is None)
            return labels

        p._get_cached_label = cached_label
        p._resolve_urn_labels_bulk = bulk_labels

        async def read_query(graph_of, graph_key, cypher, params, t, op, *, kind):
            started = time.perf_counter()
            res = await original(graph_of, graph_key, cypher, params, t, op, kind=kind)
            ms = (time.perf_counter() - started) * 1000
            if slow_ms is not None and ms >= slow_ms and len(self.slow) < self.SLOW_KEPT:
                self.slow.append((KIND.get(), round(ms, 1), " ".join(cypher.split())[:200]))
            rows = len(getattr(res, "result_set", None) or [])
            if resultset_size > 0 and rows == resultset_size:
                self.capped[KIND.get()] += 1
            if keep_statements:
                rec = self.statements.setdefault(cypher, {
                    "kinds": defaultdict(int), "ops": set(), "calls": 0, "maxRows": 0,
                    "params": params or {}})
                rec["kinds"][KIND.get()] += 1
                rec["ops"].add(op or "")
                rec["calls"] += 1
                rec["maxRows"] = max(rec["maxRows"], rows)
            return res

        p._read_query = read_query


# ── The requests ──────────────────────────────────────────────────────

#: The board's search options (``frontend/src/components/canvas/search/searchOptions.ts``).
BOARD_SEARCH_OPTIONS = {
    "results": "both", "pageSize": 1000,
    "aggregations": [{"by": "ancestor", "maxBuckets": 20000, "sampleHitsPerBucket": 0}],
    "includeAncestorPath": True, "candidateCap": 50000, "softDeadlineMs": 45000}
#: ``useAdvancedSearch``'s progressive wait (``PROGRESS_WAIT_MS``).
PROGRESS_WAIT_MS = 800
#: How deep the board's search reaches (``GraphExplorerCanvas.tsx`` ``SEARCH_MAX_DEPTH``).
SEARCH_MAX_DEPTH = 64


def _search_query(word: str, inside: Optional[str] = None, *, wait_ms: int = PROGRESS_WAIT_MS):
    """As the board's header search sends it (``buildQuickPredicate`` with its default, words in
    names: ``GraphExplorerCanvas.tsx`` ``BOARD_QUICK``; ``requestPredicate``, ``SEARCH_OPTIONS``),
    in the scope the server stamps on it (``_stamp_resolved_scope``) for a Graph view the wizard
    made: its config names every type and no roots, and the board asks for 64 levels — so the
    view's search reads its types by ID band, and a search inside is rooted."""
    from backend.common.models.search import SearchQuery, SearchScope

    leaf = {"kind": "text", "target": "name", "value": word, "match": "fulltext"}
    children = [leaf] if inside is None else [leaf, {"kind": "descendantOf", "urns": [inside]}]
    scope = SearchScope(view_id="bench", scope_mode="view", max_depth=SEARCH_MAX_DEPTH,
                        entity_types=list(LABELS))
    return SearchQuery.model_validate({
        "predicate": {"kind": "group", "op": "and", "children": children},
        "scope": scope.model_dump(by_alias=True),
        "options": {**BOARD_SEARCH_OPTIONS, "waitMs": wait_ms}})


async def _search(p, inp: Dict[str, Any], *, until_complete: bool, keep: Optional[dict] = None) -> int:
    """One search, followed as the board follows it (its session named until it completes).
    ``keep`` receives the session and scope hash it ran under."""
    from backend.app.providers.falkordb_search.engine import execute_session_search
    from backend.app.services.deep_search import SearchRunContext

    q = _search_query(inp["word"], inp.get("inside"))
    # A session of its own (a scan from the start), on a data version of its own: the first
    # search after a write, which reads again what the engine reads once per version (the labels
    # that keep raw properties: a scan of every node).
    context = SearchRunContext(data_version=uuid.uuid4().hex, scope_hash=uuid.uuid4().hex)
    for _ in range(2000):
        page = await execute_session_search(p, q, context=context)
        if not until_complete or page.status == "complete":
            if keep is not None:
                keep.update(session=page.session_id, scope_hash=context.scope_hash)
            return int(page.total_count or 0) if until_complete else len(page.hits or [])
        q = q.model_copy(update={"options": q.options.model_copy(update={"session_id": page.session_id})})
    raise RuntimeError("the search never completed")


async def q_top(p, inp):
    res = await p.get_top_level_or_orphan_nodes(
        root_entity_types=ROOT_TYPES, entity_types=inp.get("types", LABELS), limit=TOP_PAGE,
        cursor=inp.get("cursor"), include_child_count=True, known_total_count=inp.get("total"))
    # A short page is a wrong answer, not a fast one: after a restart, FalkorDB 4.18's indexes
    # lost every 0 they held, and the top level sought by its stored parent count came back empty.
    if len(res.nodes) < inp.get("expect", 0):
        raise RuntimeError(f"the top level listed {len(res.nodes)} of the {inp['expect']} the estate holds there")
    return len(res.nodes)


async def q_children(p, inp):
    res = await p.get_children_with_edges(
        inp["urn"], edge_types=[CONTAINS], lineage_edge_types=[FLOWS_TO], limit=PAGE,
        offset=inp.get("offset", 0), cursor=inp.get("cursor"), include_lineage_edges=True,
        lineage_scope="siblings")
    return len(res.children)


async def q_batch(p, inp):
    from backend.common.models.graph import ChildrenBatchParent

    res = await p.get_children_batch(
        [ChildrenBatchParent(urn=u, offset=o) for u, o in inp["parents"]], edge_types=[CONTAINS],
        lineage_edge_types=[FLOWS_TO], limit=PAGE, include_lineage_edges=True,
        lineage_scope="siblings")
    return sum(len(r.children) for r in res.values())


async def q_chains_cold(p, inp):
    token = COLD.set(True)
    try:
        return len(await p.get_ancestor_chains(inp["urns"]))
    finally:
        COLD.reset(token)


async def q_chains_cached(p, inp):
    await p.get_ancestor_chains(inp["urns"])         # cached by this, then timed
    started = time.perf_counter()
    chains = await p.get_ancestor_chains(inp["urns"])
    return len(chains), (time.perf_counter() - started) * 1000


async def q_nodes(p, inp):
    from backend.common.models.graph import NodeQuery

    return len(await p.get_nodes(NodeQuery(urns=inp["urns"], limit=len(inp["urns"]),
                                           include_child_count=True)))


async def q_between(p, inp):
    from backend.common.models.graph import EdgeQuery

    return len(await p.get_edges(EdgeQuery(source_urns=inp["urns"], target_urns=inp["urns"],
                                           limit=50_000)))


async def q_prime(p, inp):
    from backend.common.models.graph import EdgeQuery

    out, into = await asyncio.gather(
        p.get_edges(EdgeQuery(source_urns=inp["urns"], edge_types=[FLOWS_TO], limit=500)),
        p.get_edges(EdgeQuery(target_urns=inp["urns"], edge_types=[FLOWS_TO], limit=500)))
    return len(out) + len(into)


async def q_aggregated(p, inp):
    res = await p.get_aggregated_edges_between(
        source_urns=inp["urns"], target_urns=inp["urns"], granularity=None,
        containment_edges=[CONTAINS], lineage_edges=[FLOWS_TO], timeout=60.0)
    return len(res.aggregated_edges)


async def q_search_first(p, inp):
    return await _search(p, inp, until_complete=False)


async def q_search_count(p, inp):
    return await _search(p, inp, until_complete=True)


async def q_search_ancestors(p, inp):
    """The board's ``searchAncestorCounts`` after a complete search: timed alone."""
    from backend.app.providers.falkordb_search.engine import read_ancestor_counts

    ran: Dict[str, Any] = {}
    token = KIND.set("search.ancestors.search")        # recorded apart from the timed read
    try:
        await _search(p, inp, until_complete=True, keep=ran)
    finally:
        KIND.reset(token)
    started = time.perf_counter()
    answer = await read_ancestor_counts(p, ran["session"], inp["urns"], scope_hash=ran["scope_hash"])
    ms = (time.perf_counter() - started) * 1000
    if answer["status"] != "complete":
        raise RuntimeError(f"ancestor counts {answer['status']}")
    return sum(1 for c in answer["counts"].values() if c["count"] > 0), ms


async def q_type_counts(p, inp):
    return len((await p.count_entity_types()).counts)


async def q_type_page(p, inp):
    from backend.common.models.graph import NodeQuery

    page = await p.get_nodes_page(NodeQuery(entity_types=["table"], limit=TYPE_PAGE, order="stored",
                                            cursor=inp.get("cursor")))
    if page.order != "stored":
        raise RuntimeError("a page asked for in stored order came back by name")
    return len(page.nodes)


REQUESTS: Dict[str, Callable[[Any, Dict[str, Any]], Awaitable[Any]]] = {
    "top.first": q_top, "top.cursor": q_top, "top.type": q_top,
    "children.300": q_children, "children.100k.first": q_children,
    "children.100k.cursor": q_children, "children.100k.offset": q_children,
    "children.batch": q_batch,
    "chains.cold": q_chains_cold, "chains.cached": q_chains_cached,
    "nodes.byurn": q_nodes, "edges.between": q_between, "edges.prime": q_prime,
    "agg.lineage": q_aggregated,
    "search.first": q_search_first, "search.count": q_search_count, "search.inside": q_search_count,
    "search.ancestors": q_search_ancestors,
    "types.counts": q_type_counts, "types.page": q_type_page, "types.page.deep": q_type_page,
}


async def timed(kind: str, p, inp) -> Tuple[float, Any, Optional[str]]:
    """(ms, rows, error) of one request."""
    token = KIND.set(kind)
    started = time.perf_counter()
    try:
        out = await REQUESTS[kind](p, inp)
        ms = (time.perf_counter() - started) * 1000
        if isinstance(out, tuple):
            out, ms = out
        return ms, out, None
    except Exception as exc:                                   # noqa: BLE001 — recorded, not fatal
        return (time.perf_counter() - started) * 1000, None, f"{type(exc).__name__}: {str(exc)[:200]}"
    finally:
        KIND.reset(token)


# ── Inputs ────────────────────────────────────────────────────────────

def build_inputs(estate: ScaleEstate, s: Sampler, sets: int, word: str) -> Dict[str, List[Dict[str, Any]]]:
    """Each kind's inputs: ``sets`` of them where they vary, so readers and rounds ask about
    different things."""
    from backend.app.providers.falkordb_provider import _encode_keyset_cursor

    rng = random.Random(11)
    pick = lambda pool, n: rng.sample(s.pools[pool], min(n, len(s.pools[pool])))  # noqa: E731
    out: Dict[str, List[Dict[str, Any]]] = {}
    # The server's order: displayName, then urn, byte-wise.
    top = sorted(s.top)
    # ``expect``: how many the page must list, from the estate.
    out["top.first"] = [{"expect": min(TOP_PAGE, len(top))}]
    # Deep in the top level, a whole page still to come.
    out["top.cursor"] = [{"cursor": _encode_keyset_cursor(*top[i], "asc"), "total": len(top),
                          "expect": min(TOP_PAGE, len(top) - i - 1)}
                         for i in sorted({int(len(top) * f) for f in (0.4, 0.6, 0.75)}) if i > 0]
    out["top.type"] = [{"types": ["table"], "expect": min(TOP_PAGE, s.top_kinds.get("table", 0))}]
    # Not the two domains holding the wide folders: a page's child counts would count those.
    domains = [u for _, u in top if u.startswith("r:") and u not in ("r:0", "r:1")]
    out["children.300"] = [{"urn": u} for u in domains[:20]]
    if len(s.wide) > 3 * PAGE:
        wide = sorted(s.wide)
        deep = [min(len(wide) - PAGE - 1, int(len(wide) * f)) for f in (0.80, 0.85, 0.90, 0.95)]
        out["children.100k.first"] = [{"urn": WIDE}]
        out["children.100k.cursor"] = [{"urn": WIDE, "cursor": _encode_keyset_cursor(*wide[i], "asc")}
                                       for i in deep]
        out["children.100k.offset"] = [{"urn": WIDE, "offset": min(50_000, len(wide) // 2)}]
        out["search.inside"] = [{"word": word, "inside": WIDE}]
    if s.pools["folder1"]:
        def batch() -> List[Tuple[str, int]]:
            """50 parents at the offsets the board asks them at: a fifth at their second page,
            as after Show more, where they have one."""
            return [(u, PAGE if i % 5 == 0 and s.child_counts.get(u, 0) > PAGE else 0)
                    for i, u in enumerate(pick("folder1", 50))]
        out["children.batch"] = [{"parents": batch()} for _ in range(sets)]

    def mixed(n: int) -> List[str]:
        """``n`` urns across the estate's depths: the chains to the bottom, columns, and the
        entities with two parents among them."""
        shares = [("1", 0.10), ("2", 0.25), ("3", 0.30), ("deep", 0.12), ("bottom", 0.08),
                  ("column", 0.10)]
        urns = set(rng.sample(s.second_parent, min(len(s.second_parent), int(n * 0.05))))
        for pool, share in shares:
            urns.update(pick(pool, int(n * share)))
        for pool in ("3", "2", "1", "column", "deep"):         # topped up where pools run short
            if len(urns) < n:
                urns.update(pick(pool, n - len(urns)))
        out = sorted(urns)
        rng.shuffle(out)
        return out[:n]

    out["chains.cold"] = [{"urns": mixed(1000)} for _ in range(sets)]
    out["chains.cached"] = out["chains.cold"][: max(1, sets // 4)]
    out["nodes.byurn"] = [{"urns": mixed(1000)} for _ in range(sets)]

    def drawn(root: str) -> List[str]:
        """What the board draws of a domain opened, and four of its folders opened: ~500 urns."""
        kids = sorted(estate.children_of(root), key=lambda u: (estate.name_of(u), u))[:PAGE]
        urns = [root, *kids]
        for f in [k for k in kids if estate.kind_of(k) == "folder"][:4]:
            urns += sorted(estate.children_of(f), key=lambda u: (estate.name_of(u), u))[:PAGE]
        return urns

    out["edges.between"] = [{"urns": drawn(d)} for d in domains[:max(1, min(sets, 12))]]
    out["edges.prime"] = [{"urns": pick("table", 25)} for _ in range(sets)]
    # What the board draws closed: the top level's domains, and folders of the domains opened.
    every_domain = [u for _, u in top if u.startswith("r:")][:100]
    out["agg.lineage"] = [{"urns": every_domain + pick("folder1", 150 - len(every_domain))}
                          for _ in range(sets)]
    out["search.first"] = [{"word": word}]
    out["search.count"] = [{"word": word}]
    # The containers whose counts the board asks: what it draws closed, 500 of them.
    out["search.ancestors"] = [{"word": word, "urns": every_domain + pick("folder1", 500 - len(every_domain))}]
    out["types.counts"] = [{}]
    out["types.page"] = [{}]
    # At the cursor the Types tab holds once it has listed this many (``stored_cursors``).
    out["types.page.deep"] = [{"listed": min(100_000, s.counts.get("table", 0) // 2)}]
    return {k: v for k, v in out.items() if v}


async def stored_cursors(p, inputs: Dict[str, List[Dict[str, Any]]]) -> Dict[str, List[Dict[str, Any]]]:
    """A deep page of a type in stored order is asked at the cursor the Types tab would hold: the
    id of the last entity it listed, and how many it listed. Read here, before anything is timed
    (one sort of the type's ids)."""
    from backend.app.providers.falkordb_provider import _encode_stored_cursor

    deep = []
    for inp in inputs.get("types.page.deep", []):
        listed = inp["listed"]
        if listed < 1:
            continue
        res = await p._graph.ro_query("MATCH (n:table) WITH ID(n) AS i ORDER BY i SKIP $k LIMIT 1 "
                                      "RETURN i", {"k": listed - 1})
        if res.result_set:
            deep.append({"cursor": _encode_stored_cursor(int(res.result_set[0][0]), listed)})
    return {**{k: v for k, v in inputs.items() if k != "types.page.deep"},
            **({"types.page.deep": deep} if deep else {})}


async def keep_existing(p, inputs: Dict[str, List[Dict[str, Any]]]) -> Dict[str, List[Dict[str, Any]]]:
    """With ``--nodes``, the inputs' urns that the graph holds (an input left empty is dropped)."""
    wanted = set()
    for items in inputs.values():
        for inp in items:
            wanted.update(inp.get("urns", []) + [u for u, _ in inp.get("parents", [])])
            if "urn" in inp:
                wanted.add(inp["urn"])
    held = set()
    for label in LABELS:
        res = await p._graph.ro_query(f"UNWIND $u AS x MATCH (n:{label} {{urn: x}}) RETURN n.urn",
                                      {"u": list(wanted)})
        held.update(r[0] for r in res.result_set)
    out = {}
    for kind, items in inputs.items():
        kept = []
        for inp in items:
            inp = dict(inp)
            if "urns" in inp:
                inp["urns"] = [u for u in inp["urns"] if u in held]
            if "parents" in inp:
                inp["parents"] = [(u, o) for u, o in inp["parents"] if u in held]
            if ("urn" in inp and inp["urn"] not in held) or any(
                    key in inp and not inp[key] for key in ("urns", "parents")):
                continue
            kept.append(inp)
        if kept:
            out[kind] = kept
    return out


# ── Readers ───────────────────────────────────────────────────────────

def reader_entry(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """One reader process: its own provider, the request mix in rounds, started with the
    level's other readers (a barrier)."""
    logging.basicConfig(level=logging.ERROR)
    return asyncio.run(_reader(cfg))


async def _reader(cfg: Dict[str, Any]) -> Dict[str, Any]:
    p = await connect(cfg)
    # The mix once, untimed: a new process's first request of each kind pays for its
    # connections and first uses, which no API worker that has served before pays.
    for kind, items in cfg["inputs"].items():
        await timed(kind, p, items[0])
    rec = Recorder(p, cfg["resultset_size"], keep_statements=False, slow_ms=cfg["slow_ms"])
    rng = random.Random(cfg["reader"] * 7919 + 1)
    lat: Dict[str, List[float]] = defaultdict(list)
    rows: Dict[str, List[Any]] = defaultdict(list)
    errors: Dict[str, List[str]] = defaultdict(list)
    await asyncio.to_thread(cfg["barrier"].wait)
    deadline = time.monotonic() + cfg["seconds"]
    for rnd in range(cfg["rounds"]):
        order = list(cfg["inputs"])
        rng.shuffle(order)
        for kind in order:
            items = cfg["inputs"][kind]
            inp = items[(cfg["reader"] + rnd * cfg["readers"]) % len(items)]
            ms, n, err = await timed(kind, p, inp)
            if err:
                errors[kind].append(err)
            else:
                lat[kind].append(ms)
                rows[kind].append(n)
        if time.monotonic() > deadline:
            break
    await p.close()
    return {"lat": dict(lat), "rows": dict(rows), "errors": dict(errors), "capped": dict(rec.capped),
            "slow": rec.slow, "misses": dict(rec.misses)}


def _pct(values: List[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(q * len(ordered)) - 1)]


async def run_level(cfg: Dict[str, Any], readers: int, rounds: int, seconds: float) -> Dict[str, Any]:
    ctx = mp.get_context("spawn")
    with ctx.Manager() as manager, ProcessPoolExecutor(max_workers=readers, mp_context=ctx) as pool:
        barrier = manager.Barrier(readers)
        loop = asyncio.get_running_loop()
        started = time.perf_counter()
        results = await asyncio.gather(*[loop.run_in_executor(pool, reader_entry, {
            **cfg, "reader": i, "readers": readers, "rounds": rounds, "seconds": seconds,
            "barrier": barrier}) for i in range(readers)])
        wall = time.perf_counter() - started
    slow = sorted((s for r in results for s in r["slow"]), key=lambda s: -s[1])
    out: Dict[str, Any] = {"readers": readers, "seconds": round(wall, 1), "kinds": {},
                           "slowest": [{"kind": k, "ms": ms, "cypher": cy} for k, ms, cy in slow[:30]]}
    for kind in cfg["inputs"]:
        lat = [ms for r in results for ms in r["lat"].get(kind, [])]
        errs = [e for r in results for e in r["errors"].get(kind, [])]
        rows = [n for r in results for n in r["rows"].get(kind, [])]
        capped = sum(r["capped"].get(kind, 0) for r in results)
        entry: Dict[str, Any] = {"n": len(lat), "errors": len(errs), "capped": capped,
                                 "labelMisses": sum(r["misses"].get(kind, 0) for r in results),
                                 "slowStatements": sum(1 for s in slow if s[0] == kind)}
        if lat:
            entry.update(p50=round(statistics.median(lat), 1), p95=round(_pct(lat, 0.95), 1),
                         max=round(max(lat), 1),
                         rows=rows[0] if min(rows) == max(rows) else f"{min(rows)}–{max(rows)}")
        if errs:
            entry["firstError"] = errs[0]
        out["kinds"][kind] = entry
    return out


# ── Plans, memory, config ─────────────────────────────────────────────

async def explain_all(p, statements: Dict[str, Dict[str, Any]], resultset_size: int) -> List[Dict[str, Any]]:
    plans = []
    for cypher, rec in statements.items():
        try:
            plan = (await p._graph.explain(cypher, rec["params"])).plan
        except Exception as exc:                               # noqa: BLE001 — recorded
            plan = [f"EXPLAIN failed: {type(exc).__name__}: {exc}"]
        plans.append({
            "kinds": sorted(rec["kinds"]), "ops": sorted(rec["ops"]), "calls": rec["calls"],
            "callsByKind": dict(rec["kinds"]),
            "maxRows": rec["maxRows"], "atRowCap": 0 < resultset_size == rec["maxRows"],
            "allNodeScan": any("All Node Scan" in line for line in plan),
            "cypher": cypher if len(cypher) <= 2000 else cypher[:2000] + "…", "plan": plan})
    return plans


def _operators(plan) -> List[Dict[str, Any]]:
    """A profiled plan's operators, depth first: name, arguments, records and the operator's
    own milliseconds (FalkorDB times each operator apart from its children)."""
    out, stack = [], [(plan.structured_plan, 0)]
    while stack:
        op, depth = stack.pop()
        out.append({"op": op.name.strip(), "args": (op.args or "").strip()[:200], "depth": depth,
                    "records": op.records_produced, "ms": round(op.execution_time, 3)})
        stack.extend((child, depth + 1) for child in reversed(op.children))
    return out


async def profile_all(p, statements: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """``GRAPH.PROFILE`` of every distinct statement, run once more with the parameters it was
    first sent with; and per request kind, where its time goes: each operator's milliseconds
    times the calls the kind made of that statement in its warm run."""
    statements_out, by_kind = [], defaultdict(lambda: defaultdict(float))
    for cypher, rec in statements.items():
        entry: Dict[str, Any] = {"kinds": dict(rec["kinds"]),
                                 "cypher": cypher if len(cypher) <= 2000 else cypher[:2000] + "…"}
        try:
            ops = _operators(await p._graph.profile(cypher, rec["params"]))
        except Exception as exc:                               # noqa: BLE001 — recorded
            entry["error"] = f"{type(exc).__name__}: {exc}"
            statements_out.append(entry)
            continue
        entry.update(ms=round(sum(o["ms"] for o in ops), 2), ops=ops)
        statements_out.append(entry)
        for kind, calls in rec["kinds"].items():
            for o in ops:
                by_kind[kind][o["op"]] += o["ms"] * calls
    kinds = {kind: {"ms": round(sum(ops.values()), 1),
                    "top": [[op, round(ms, 1)] for op, ms in sorted(ops.items(), key=lambda x: -x[1])[:6]]}
             for kind, ops in by_kind.items()}
    return {"kinds": kinds, "statements": sorted(statements_out, key=lambda e: -e.get("ms", 0))}


async def memory(client, graph: str) -> Dict[str, Any]:
    info = await client.info("memory")
    out = {"used_memory_mb": round(info["used_memory"] / 2**20, 1),
           "used_memory_peak_mb": round(info["used_memory_peak"] / 2**20, 1)}
    def mapping(v: Any) -> Any:
        """A reply map (a dict, or RESP2's flat list of pairs), its keys decoded."""
        if isinstance(v, list):
            v = dict(zip(v[::2], v[1::2]))
        if isinstance(v, dict):
            return {(k.decode() if isinstance(k, bytes) else k): mapping(x) if isinstance(x, (dict, list)) else x
                    for k, x in v.items()}
        return v

    try:
        out["graph"] = mapping(await client.execute_command("GRAPH.MEMORY", "USAGE", graph))
    except Exception as exc:                                   # noqa: BLE001 — not on every build
        out["graph"] = f"unavailable: {exc}"
    return out


async def config_int(client, name: str) -> Optional[int]:
    try:
        raw = await client.execute_command("GRAPH.CONFIG", "GET", name)
        return int(raw[1])
    except Exception:                                          # noqa: BLE001
        return None


# ── Spikes ────────────────────────────────────────────────────────────

async def _ms(fn: Callable[[], Awaitable[Any]], runs: int = 5) -> Tuple[float, Any]:
    """Median ms of ``runs`` (after one untimed run) and the last result."""
    out = await fn()
    times = []
    for _ in range(runs):
        started = time.perf_counter()
        out = await fn()
        times.append((time.perf_counter() - started) * 1000)
    return round(statistics.median(times), 2), out


def _sort_input(plan) -> Optional[int]:
    """Rows a profiled plan's Sort took in: what its child produced."""
    stack = [plan.structured_plan]
    while stack:
        op = stack.pop()
        if op.name.strip().lower() == "sort" and op.children:
            return op.children[0].records_produced
        stack.extend(op.children)
    return None


def _indices_mb(mem: Dict[str, Any]) -> Optional[int]:
    """``GRAPH.MEMORY USAGE``'s index size (``memory``'s ``graph``), when the build reports it."""
    return mem["graph"].get("indices_sz_mb") if isinstance(mem.get("graph"), dict) else None


async def spike_counts(g) -> Dict[str, Any]:
    """``count(n:L)``: answered from the label's size, or a scan?"""
    counts = {}
    for label in LABELS:
        cypher = f"MATCH (n:{label}) RETURN count(n)"
        ms, res = await _ms(lambda: g.ro_query(cypher))
        counts[label] = {"ms": ms, "count": res.result_set[0][0], "plan": (await g.explain(cypher)).plan}
    ms, res = await _ms(lambda: g.ro_query("MATCH (n) RETURN count(n)"))
    counts["*"] = {"ms": ms, "count": res.result_set[0][0]}
    return counts


async def spike_fulltext(g, client, graph: str) -> Dict[str, Any]:
    """One full-text index on ``table.displayName``: how long it takes to fill, what it costs,
    and what words and word starts find in snake_case names."""
    before = await memory(client, graph)
    started = time.perf_counter()
    try:
        await g.query("CALL db.idx.fulltext.createNodeIndex('table', 'displayName')")
        drop = "CALL db.idx.fulltext.drop('table')"
    except Exception:                                          # noqa: BLE001 — the DDL form (v6)
        await g.query("CREATE FULLTEXT INDEX FOR (n:table) ON (n.displayName)")
        drop = "DROP FULLTEXT INDEX FOR (n:table) ON (n.displayName)"
    created = time.perf_counter() - started
    built = await wait_for_indexes(g)
    after = await memory(client, graph)
    queries = {}
    for q in ("orders", "orders_3", "ord*", "ledger*", "ledger_entries", "entries", "entr*"):
        cy = "CALL db.idx.fulltext.queryNodes('table', $q) YIELD node RETURN node.urn LIMIT 50"
        ms, _ = await _ms(lambda: g.ro_query(cy, {"q": q}))
        cms, cres = await _ms(lambda: g.ro_query(
            "CALL db.idx.fulltext.queryNodes('table', $q) YIELD node RETURN count(node)", {"q": q}), 3)
        queries[q] = {"first50Ms": ms, "countMs": cms, "count": cres.result_set[0][0]}
    scan_ms, scan = await _ms(lambda: g.ro_query(
        "MATCH (n:table) WHERE toLower(n.displayName) CONTAINS $q RETURN count(n)", {"q": "ord"}), 3)
    await g.query(drop)
    return {"label": "table", "createMs": round(created * 1000, 1), "buildS": round(built, 1),
            "usedMemoryMbBefore": before["used_memory_mb"], "usedMemoryMbAfter": after["used_memory_mb"],
            "indicesMbBefore": _indices_mb(before), "indicesMbAfter": _indices_mb(after), "queries": queries,
            "containsScanOrd": {"ms": scan_ms, "count": scan.result_set[0][0]}}


async def spike_id_seek(g) -> Dict[str, Any]:
    """A window of 1,000 internal ids, with and without a label."""
    top = (await g.ro_query("MATCH (n) RETURN max(ID(n))")).result_set[0][0] or 0
    params = {"lo": top // 2, "hi": top // 2 + 1000}
    out: Dict[str, Any] = {"window": 1000}
    for name, cy in (("labelled", "MATCH (n:table) WHERE ID(n) >= $lo AND ID(n) < $hi RETURN n.urn"),
                     ("unlabelled", "MATCH (n) WHERE ID(n) >= $lo AND ID(n) < $hi RETURN n.urn")):
        ms, res = await _ms(lambda: g.ro_query(cy, params))
        out[name] = {"ms": ms, "rows": len(res.result_set), "plan": (await g.explain(cy, params)).plan}
    return out


async def spike_edge_index(g, client, graph: str) -> Dict[str, Any]:
    """An edge index as a plan's entry point (an edge by id, and a page of edge ids after a
    cursor), against no index."""
    found = (await g.ro_query("MATCH ()-[r:FLOWS_TO]->() RETURN r.id SKIP 1000 LIMIT 1")).result_set
    if not found:
        return {"skipped": "no FLOWS_TO edge"}
    params = {"id": found[0][0]}
    lookup = "MATCH (a)-[r:FLOWS_TO]->(b) WHERE r.id = $id RETURN a.urn, b.urn"
    page = "MATCH ()-[r:FLOWS_TO]->() WHERE r.id > $id RETURN r.id ORDER BY r.id LIMIT 100"

    async def measure() -> Dict[str, Any]:
        return {"lookupMs": (await _ms(lambda: g.ro_query(lookup, params), 3))[0],
                "pageMs": (await _ms(lambda: g.ro_query(page, params), 3))[0],
                "lookupPlan": (await g.explain(lookup, params)).plan,
                "pagePlan": (await g.explain(page, params)).plan}

    without = await measure()
    before = await memory(client, graph)
    started = time.perf_counter()
    await g.query("CREATE INDEX FOR ()-[r:FLOWS_TO]-() ON (r.id)")
    built = await wait_for_indexes(g)
    after = await memory(client, graph)
    with_index = {**await measure(), "buildS": round(built, 1),
                  "createMs": round((time.perf_counter() - started) * 1000 - built * 1000, 1),
                  "indicesMbBefore": _indices_mb(before), "indicesMbAfter": _indices_mb(after)}
    await g.query("DROP INDEX FOR ()-[r:FLOWS_TO]-() ON (r.id)")
    flows = (await g.ro_query("MATCH ()-[r:FLOWS_TO]->() RETURN count(r)")).result_set[0][0]
    return {"flowsTo": flows, "without": without, "with": with_index}


async def spike_sorted_children(p, cache, s: Sampler) -> Dict[str, Any]:
    """The 100,000-child folder's page after a deep cursor and at an offset: a Redis sorted set
    of ``lower(name)\\0urn`` (then the page hydrated by urn) against FalkorDB's
    ``ORDER BY … LIMIT`` — and whether FalkorDB sorts every child past the cursor to give 100."""
    from backend.common.models.graph import NodeQuery

    if len(s.wide) <= 3 * PAGE:
        return {"skipped": f"{WIDE} not seeded"}
    g = p._graph
    key = f"bench_board_scale:children:{WIDE}"
    members = sorted(f"{name.lower()}\x00{urn}" for name, urn in s.wide)
    await cache.delete(key)
    started = time.perf_counter()
    for i in range(0, len(members), 10_000):
        await cache.zadd(key, {m: 0 for m in members[i:i + 10_000]})
    build_ms = (time.perf_counter() - started) * 1000
    zset_bytes = await cache.memory_usage(key)
    at = int(len(members) * 0.9)
    lex_ms, page = await _ms(lambda: cache.zrangebylex(key, f"({members[at]}", "+", start=0, num=PAGE), 20)
    mid = len(members) // 2
    rank_ms, _ = await _ms(lambda: cache.zrange(key, mid, mid + PAGE - 1), 20)
    urns = [m.split("\x00", 1)[1] for m in page]
    hydrate_ms, _ = await _ms(lambda: p.get_nodes(NodeQuery(urns=urns, limit=PAGE, include_child_count=True)))
    await cache.delete(key)
    name_at = sorted(s.wide)[at][0]
    cy = ("MATCH (p:folder {urn: $parent})-[:CONTAINS]->(c) WHERE c.displayName > $cursor "
          "RETURN c.urn ORDER BY c.displayName LIMIT 100")
    params = {"parent": WIDE, "cursor": name_at}
    falkor_ms, _ = await _ms(lambda: g.ro_query(cy, params))
    first_cy = cy.replace("WHERE c.displayName > $cursor ", "")
    first_ms, _ = await _ms(lambda: g.ro_query(first_cy, params))
    prof, first = await g.profile(cy, params), await g.profile(first_cy, params)
    sorted_rows = _sort_input(prof)
    return {"children": len(members), "zaddMs": round(build_ms, 1), "zsetBytes": zset_bytes,
            "zrangebylexMs": lex_ms, "zrangeOffsetMs": rank_ms, "hydrate100Ms": hydrate_ms,
            "cursorAt": at, "falkorAfterCursorMs": falkor_ms, "falkorFirstPageMs": first_ms,
            "falkorSortInputRows": sorted_rows, "falkorSortInputRowsFirstPage": _sort_input(first),
            "sortsWholeRange": bool(sorted_rows and sorted_rows >= len(members) - at - 1),
            "profile": prof.plan}


# ── R6 spikes: what the stored helpers are measured against ────────────

async def _top_id(g) -> int:
    return (await g.ro_query("MATCH (n) RETURN max(ID(n))")).result_set[0][0] or 0


async def _urns_by_id(g, label: str, window: int = 8000) -> List[str]:
    """``label``'s urns, read in internal-id windows (each reply under the row cap)."""
    out: List[str] = []
    for lo in range(0, await _top_id(g) + 1, window):
        res = await g.ro_query(f"MATCH (n:{label}) WHERE ID(n) >= $lo AND ID(n) < $hi RETURN n.urn",
                               {"lo": lo, "hi": lo + window})
        out.extend(r[0] for r in res.result_set)
    return out


async def _write(g, label: str, sets: str, rows: List[list], batch: int = 5000) -> float:
    """``SET sets`` on ``label``'s nodes by urn (``r[0]``; the rest of ``r`` the values), in
    batches: seconds taken."""
    started = time.perf_counter()
    for i in range(0, len(rows), batch):
        await g.query(f"UNWIND $rows AS r MATCH (n:{label} {{urn: r[0]}}) SET {sets}",
                      {"rows": rows[i:i + batch]})
    return time.perf_counter() - started


async def spike_type_pages(p) -> Dict[str, Any]:
    """Per type, by its size: the first page sorted live by name then urn (``/nodes/page``,
    and the bare statement) — and a page after an internal-id cursor, in the label's scan
    order and sorted by id: where a large type switches to stored order (R6.3)."""
    from backend.common.models.graph import NodeQuery

    g = p._graph
    out: Dict[str, Any] = {}
    for label in LABELS:
        lo, hi, n = (await g.ro_query(
            f"MATCH (x:{label}) RETURN min(ID(x)), max(ID(x)), count(x)")).result_set[0]
        after = {"after": (lo + hi) // 2}
        provider_ms, _ = await _ms(lambda: p.get_nodes_page(NodeQuery(
            entity_types=[label], limit=PAGE, offset=0, include_child_count=True)), 3)
        by_name = f"MATCH (x:{label}) RETURN x.urn ORDER BY x.displayName, x.urn LIMIT {PAGE}"
        by_name_ms, _ = await _ms(lambda: g.ro_query(by_name), 3)
        scan = f"MATCH (x:{label}) WHERE ID(x) > $after RETURN ID(x) LIMIT {PAGE}"
        scan_ms, rows = await _ms(lambda: g.ro_query(scan, after))
        ids = [r[0] for r in rows.result_set]
        by_id = f"MATCH (x:{label}) WHERE ID(x) > $after RETURN ID(x) ORDER BY ID(x) LIMIT {PAGE}"
        by_id_ms, _ = await _ms(lambda: g.ro_query(by_id, after), 3)
        out[label] = {
            "entities": n, "providerFirstPageMs": provider_ms, "byNameMs": by_name_ms,
            "afterIdMs": scan_ms, "afterIdInIdOrder": ids == sorted(ids) and min(ids, default=hi) > after["after"],
            "afterIdSortedMs": by_id_ms,
            "plans": {"byName": (await g.explain(by_name)).plan, "afterId": (await g.explain(scan, after)).plan,
                      "afterIdSorted": (await g.explain(by_id, after)).plan}}
    return out


async def spike_roots(p, client, graph: str) -> Dict[str, Any]:
    """The child and parent counts (``gxCc``, ``gxPc``) written on every node in internal-id
    windows, as the backfill writes them (its throughput and memory); ``gxPc`` indexed; and the
    top level read from it — its first page by name, a page after a name cursor, its count —
    against the provider's count of the nodes nothing contains. Leaves ``gxPc`` for the chains
    spike."""
    g = p._graph
    window = 10_000
    top = await _top_id(g)
    before = await memory(client, graph)
    started = time.perf_counter()
    for lo in range(0, top + 1, window):
        await g.query("MATCH (n) WHERE ID(n) >= $lo AND ID(n) < $hi "
                      f"OPTIONAL MATCH (n)-[:{CONTAINS}]->(c) WITH n, count(c) AS cc "
                      f"OPTIONAL MATCH (n)<-[:{CONTAINS}]-(q) WITH n, cc, count(q) AS pc "
                      "SET n.gxCc = cc, n.gxPc = pc", {"lo": lo, "hi": lo + window})
    write_s = time.perf_counter() - started
    written = await memory(client, graph)
    started = time.perf_counter()
    for label in LABELS:
        await g.query(f"CREATE INDEX FOR (n:{label}) ON (n.gxPc)")
    index_s = time.perf_counter() - started + await wait_for_indexes(g)
    indexed = await memory(client, graph)

    def union(extra: str = "") -> str:
        return " UNION ".join(f"MATCH (n:{label}) WHERE n.gxPc = 0{extra} RETURN n" for label in LABELS)

    first = f"CALL {{ {union()} }} WITH n ORDER BY n.displayName, n.urn LIMIT {TOP_PAGE} RETURN n.displayName, n.urn"
    count = f"CALL {{ {union()} }} RETURN count(n)"
    first_ms, page = await _ms(lambda: g.ro_query(first))
    count_ms, counted = await _ms(lambda: g.ro_query(count))
    rows = page.result_set
    cursor = {"name": rows[len(rows) // 2][0], "urn": rows[len(rows) // 2][1]} if rows else {"name": "", "urn": ""}
    # A name range beside ``gxPc = 0`` goes into the index scan with it (even after a WITH), where
    # RediSearch unions every name in the range; read through an alias, it stays a filter.
    pushed = (f"CALL {{ {union(' AND (n.displayName > $name OR (n.displayName = $name AND n.urn > $urn))')} }} "
              f"WITH n ORDER BY n.displayName, n.urn LIMIT {TOP_PAGE} RETURN n.urn")
    after = (f"CALL {{ {union()} }} WITH n, n.displayName AS name "
             "WHERE name > $name OR (name = $name AND n.urn > $urn) "
             f"WITH n, name ORDER BY name, n.urn LIMIT {TOP_PAGE} RETURN n.urn")
    pushed_ms, _ = await _ms(lambda: g.ro_query(pushed, cursor), 1)
    after_ms, _ = await _ms(lambda: g.ro_query(after, cursor))
    live = await p.get_top_level_or_orphan_nodes(root_entity_types=ROOT_TYPES, entity_types=LABELS,
                                                 limit=TOP_PAGE, include_child_count=True)
    return {
        "nodes": top + 1, "writeS": round(write_s, 1), "writePerS": round((top + 1) / write_s),
        "usedMemoryMb": {"before": before["used_memory_mb"], "written": written["used_memory_mb"],
                         "indexed": indexed["used_memory_mb"]},
        "indexS": round(index_s, 1), "firstPageMs": first_ms, "afterCursorMs": after_ms,
        "afterCursorPushedMs": pushed_ms, "countMs": count_ms,
        "roots": counted.result_set[0][0], "providerRoots": live.total_count,
        "firstPageEqualsProvider": [r[1] for r in rows] == [n.urn for n in live.nodes],
        "plans": {"count": (await g.explain(count)).plan, "first": (await g.explain(first)).plan,
                  "afterCursor": (await g.explain(after, cursor)).plan}}


async def spike_chains(p, urn_sets: List[List[str]]) -> Dict[str, Any]:
    """Ancestor chains from maximal upward paths only — those ending at a root (``gxPc = 0``)
    or at the hop bound — against today's statement, which builds every prefix of every path,
    on the same label buckets and ``urn_sets`` (1,000 urns each): time, and whether each chain
    comes out the same. Equal-length routes may differ: each statement takes the engine's order
    among them. A urn with parents and no maximal path (a cycle with no root) would fall back
    to today's statement."""
    g = p._graph
    bound = p._containment_hop_bound()

    def statement(label: str, maximal: bool) -> str:
        where = f" WHERE a.gxPc = 0 OR length(path) = {bound}" if maximal else ""
        return (f"MATCH (child:{label}) WHERE child.urn IN $urns "
                f"OPTIONAL MATCH path = (child)<-[:{CONTAINS}*1..{bound}]-(a){where} "
                "WITH child.urn AS u, child.gxPc AS pc, [x IN nodes(path)[1..] | x.urn] AS chain, "
                "coalesce(length(path), 0) AS plen ORDER BY u, plen DESC "
                "WITH u, pc, collect(chain) AS chains RETURN u, pc, coalesce(chains[0], [])")

    out: Dict[str, Any] = {"bound": bound, "urns": sum(map(len, urn_sets))}
    chains: Dict[str, Dict[str, List[str]]] = {"today": {}, "maximal": {}}
    no_path = 0
    for which in chains:
        times = []
        for urns in urn_sets:
            buckets = await p._label_buckets(urns)

            async def run() -> Dict[str, Any]:
                got = {}
                for label, bucket in buckets:
                    res = await g.ro_query(statement(label, which == "maximal"), {"urns": bucket})
                    got.update({r[0]: (r[1], list(r[2] or [])) for r in res.result_set})
                return got

            ms, got = await _ms(run, 3)
            times.append(ms)
            for u, (pc, chain) in got.items():
                chains[which][u] = chain
                if which == "maximal" and pc and not chain:
                    no_path += 1
        out[f"{which}Ms"] = round(statistics.median(times), 1)
        label, bucket = max(await p._label_buckets(urn_sets[0]), key=lambda lb: len(lb[1]))
        prof = await g.profile(statement(label, which == "maximal"), {"urns": bucket})
        out[f"{which}Profile"] = {"label": label, "urns": len(bucket), "ops": _operators(prof)}
    same = same_length = differ = 0
    for u, chain in chains["today"].items():
        other = chains["maximal"].get(u)
        if other == chain:
            same += 1
        elif other is not None and len(other) == len(chain):
            same_length += 1
        else:
            differ += 1
    out.update(same=same, sameLengthOtherRoute=same_length, differ=differ, noMaximalPath=no_path,
               atBound=sum(1 for c in chains["today"].values() if len(c) >= bound))
    return out


#: The words spike's vocabulary begins with words common in data names, most frequent first.
_DATA_WORDS = list(dict.fromkeys("""
id name date created updated at by customer order account amount status type code key value total
count price product user event ledger entry payment invoice balance region country currency source
system batch valid from to is active flag number desc category score risk band rate tax discount unit
quantity channel session contract lead shipment return refund subscription position transaction
address email phone first last city state zip postal street line start end time timestamp day month
year week quarter fiscal period version hash ref parent child owner group team org dept cost center
profit margin revenue sales budget forecast actual plan target metric dim fact stg raw src tgt tmp old
new main primary secondary external internal legacy current previous next net gross""".split()))
_SYLLABLES = [c + v for c in "bcdfghjklmnprstvwz" for v in "aeiou"]
#: Word starts the prefix arrays hold, up to this long; a longer start is sought by its first
#: ``_PRE_MAX`` letters and checked against ``gxAlt``.
_PRE_MAX = 6


def _split_words(text: str) -> List[str]:
    """A name's words, lowercased: split at anything not a letter or digit, at camelCase
    (``createdAt``, ``HTTPServer``) and between letters and digits. (ASCII: the spike's names
    are.)"""
    return [w.lower() for w in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+", text)]


def _vocabulary(size: int, rng: random.Random) -> Tuple[List[str], List[float]]:
    """``size`` words — the common data words, then made-up ones of 2–4 syllables — and their
    cumulative Zipf weights (rank ``r`` drawn ∝ 1 / r^1.05)."""
    words, seen = list(_DATA_WORDS), set(_DATA_WORDS)
    while len(words) < size:
        w = "".join(rng.choice(_SYLLABLES) for _ in range(rng.choice((2, 2, 3, 3, 4))))
        if rng.random() < 0.3:
            w += rng.choice("nrstlx")
        if w not in seen:
            seen.add(w)
            words.append(w)
    return words, list(itertools.accumulate(1 / r ** 1.05 for r in range(1, size + 1)))


def _data_name(rng: random.Random, vocab: List[str], cum: List[float]) -> str:
    """A name as data names are written: 1–4 words in snake_case, camelCase or spaced title
    case, sometimes with a number."""
    ws = [vocab[bisect.bisect(cum, rng.random() * cum[-1])]
          for _ in range(rng.choices((1, 2, 3, 4), (25, 40, 25, 10))[0])]
    style = rng.random()
    if style < 0.6:
        name = "_".join(ws)
    elif style < 0.85:
        name = ws[0] + "".join(w.capitalize() for w in ws[1:])
    else:
        name = " ".join(w.capitalize() for w in ws)
    return name + f"_{rng.randrange(1, 50)}" if rng.random() < 0.2 else name


async def spike_words(p, client, graph: str, estate: ScaleEstate, s: Sampler) -> Dict[str, Any]:
    """Ways to find names by their words and word starts, exactly, on the estate's largest
    label (tables), with names from a realistic vocabulary (``_vocabulary``: the estate's own
    ~70 words would never reach the full-text index's limit on how far a prefix expands):

    * ``ftPrefix``: a full-text index on the name's words (``gxAlt``), each query word asked as
      a prefix term. RediSearch expands a prefix to a bounded number of terms, so a start with
      more words than that misses matches;
    * ``ftVocabulary``: the same index, each start first expanded to its words through a
      vocabulary (a ``_GVWord`` node per word, its range index read as a range), then asked as
      a union of exact terms;
    * ``arrayVocabulary``: the words as an array (``gxWords``) under a range index, which serves
      an exact ``IN``, through the same vocabulary;
    * ``prefixArray``: every word start up to ``_PRE_MAX`` letters as an array (``gxPre``) under
      a range index: one exact ``IN`` per query word, a longer start checked on ``gxAlt``;
    * ``cypher``: no index — each start tested on ``gxAlt`` (``(' ' + gxAlt) CONTAINS (' ' +
      start)``), a scan of the label.

    Each is held to the exact answer computed here, with its build time and memory. Then a
    start inside the 100,000-child folder and inside a small one: the walk with the Cypher form,
    against an index head clamped as the search engine clamps a range unit."""
    g = p._graph
    rng = random.Random(23)
    vocab, cum = _vocabulary(60_000, rng)
    urns = await _urns_by_id(g, "table")
    names = [_data_name(rng, vocab, cum) for _ in urns]
    words = [list(dict.fromkeys(_split_words(n))) for n in names]
    holders: Dict[str, List[int]] = defaultdict(list)
    for i, ws in enumerate(words):
        for w in ws:
            holders[w].append(i)
    present = sorted(holders)
    tokens = [set(re.split(r"[ \-./|?~:\t]+", n.lower())) for n in names]

    def expand(start: str) -> List[str]:
        return present[bisect.bisect_left(present, start):bisect.bisect_left(present, start + "\U0010ffff")]

    def truth(query: List[str], among: Optional[set] = None) -> int:
        found: Optional[set] = None
        for start in query:
            hit = {i for w in expand(start) for i in holders[w]}
            found = hit if found is None else found & hit
        return len(found & among if among is not None else found)

    out: Dict[str, Any] = {
        "tables": len(urns), "vocabulary": len(vocab), "distinctWords": len(present),
        "wordsPerName": round(sum(map(len, words)) / len(words), 2), "names": names[:12],
        # Names whose words the index's own tokens (split at spaces and . - / | ? ~ :) don't give.
        "splittingAdds": round(sum(1 for ws, t in zip(words, tokens) if not set(ws) <= t) / len(words), 3)}
    mem: Dict[str, float] = {"start": (await memory(client, graph))["used_memory_mb"]}
    build: Dict[str, float] = {}

    async def settled_mb() -> float:
        """``used_memory`` once an index build's working memory is let go."""
        await asyncio.sleep(2)
        return (await memory(client, graph))["used_memory_mb"]

    async def step(name: str, coro: Awaitable[Any]) -> None:
        started = time.perf_counter()
        await coro
        build[name] = round(time.perf_counter() - started + await wait_for_indexes(g), 1)
        mem[name] = await settled_mb()

    await step("gxAlt", _write(g, "table", "n.gxAlt = r[1]", [[u, " ".join(ws)] for u, ws in zip(urns, words)]))
    await step("fulltext", g.query("CALL db.idx.fulltext.createNodeIndex({label: 'table', stopwords: []}, "
                                   "{field: 'gxAlt', nostem: true})"))

    async def vocabulary() -> None:
        for i in range(0, len(present), 5000):
            await g.query("UNWIND $w AS w CREATE (:_GVWord {w: w})", {"w": present[i:i + 5000]})
        await g.query("CREATE INDEX FOR (v:_GVWord) ON (v.w)")

    await step("vocabulary", vocabulary())
    await step("gxWords", _write(g, "table", "n.gxWords = r[1]", [[u, ws] for u, ws in zip(urns, words)]))
    await step("gxWordsIndex", g.query("CREATE INDEX FOR (n:table) ON (n.gxWords)"))
    pre = [sorted({w[:k] for w in ws for k in range(2, min(len(w), _PRE_MAX) + 1)}) for ws in words]
    await step("gxPre", _write(g, "table", "n.gxPre = r[1]", [[u, x] for u, x in zip(urns, pre)]))
    await step("gxPreIndex", g.query("CREATE INDEX FOR (n:table) ON (n.gxPre)"))
    names_ = list(mem)
    out["build"] = {"seconds": build, "usedMemoryMb": mem,
                    "addedMb": {k: round(mem[k] - mem[names_[i - 1]], 1) for i, k in enumerate(names_) if i},
                    "prefixesPerName": round(sum(map(len, pre)) / len(pre), 2)}

    # The queries: per start length, the start with the most words and a median one; the start
    # nearest to just past the full-text limit (~100 words); whole words, common to rare; two words.
    width = {n: Counter(w[:n] for w in present if len(w) >= n) for n in (2, 3, 4)}
    queries: Dict[str, List[str]] = {}
    for n in (2, 3, 4):
        ranked = sorted(width[n].items(), key=lambda kv: (-kv[1], kv[0]))
        queries[f"widest{n}"] = [ranked[0][0]]
        queries[f"median{n}"] = [ranked[len(ranked) // 2][0]]
    queries["pastLimit"] = [min((pre_ for n in (3, 4) for pre_ in width[n]),
                                key=lambda x: (abs(width[len(x)][x] - 130), x))]
    by_use = sorted(present, key=lambda w: (-len(holders[w]), w))
    queries.update(common=["customer"], mid=[by_use[500]], rare=[by_use[len(by_use) * 3 // 4]],
                   twoCommon=["customer", "id"], twoMixed=[by_use[500], queries["widest3"][0]])

    async def vocab_words(start: str) -> List[str]:
        hi = start[:-1] + chr(ord(start[-1]) + 1)
        res = await g.ro_query("MATCH (v:_GVWord) WHERE v.w >= $lo AND v.w < $hi RETURN v.w", {"lo": start, "hi": hi})
        return [r[0] for r in res.result_set]

    def ft_count(q: str):
        return g.ro_query("CALL db.idx.fulltext.queryNodes('table', $q) YIELD node RETURN count(node)", {"q": q})

    def ft_first(q: str):
        return g.ro_query("CALL db.idx.fulltext.queryNodes('table', $q) YIELD node RETURN node.urn LIMIT 50", {"q": q})

    async def union_query(query: List[str]) -> Optional[str]:
        groups = [await vocab_words(w) for w in query]
        return None if not all(groups) else " ".join("(" + "|".join(ws) + ")" for ws in groups)

    def array_tail(groups: int) -> str:
        """The further query words' tests, one flat parameter each (``$w1`` …): on 4.18 a filter
        of nested quantifiers over a list parameter is placed after the count, and drops its
        row."""
        tests = " AND ".join(f"any(x IN n.gxWords WHERE x IN $w{i})" for i in range(1, groups))
        return "WITH DISTINCT n " + (f"WHERE {tests} " if tests else "")
    prefix_where = ("$head IN n.gxPre AND all(x IN $others WHERE x IN n.gxPre) "
                    "AND all(x IN $long WHERE (' ' + n.gxAlt) CONTAINS (' ' + x))")

    def prefix_params(query: List[str]) -> Dict[str, Any]:
        return {"head": query[0][:_PRE_MAX], "others": [w[:_PRE_MAX] for w in query[1:]],
                "long": [w for w in query if len(w) > _PRE_MAX]}

    async def methods(query: List[str]) -> Dict[str, Tuple[Callable, Callable]]:
        async def ft_vocab(first: bool):
            q = await union_query(query)
            if q is None:
                return 0
            res = await (ft_first(q) if first else ft_count(q))
            return len(res.result_set) if first else res.result_set[0][0]

        async def array_vocab(first: bool):
            groups = [await vocab_words(w) for w in query]
            if not all(groups):
                return 0
            cy = (f"UNWIND $w0 AS w MATCH (n:table) WHERE w IN n.gxWords {array_tail(len(groups))}"
                  + ("RETURN n.urn LIMIT 50" if first else "RETURN count(n)"))
            res = await g.ro_query(cy, {f"w{i}": ws for i, ws in enumerate(groups)})
            return len(res.result_set) if first else res.result_set[0][0]

        async def prefix_array(first: bool):
            cy = f"MATCH (n:table) WHERE {prefix_where} " + ("RETURN n.urn LIMIT 50" if first else "RETURN count(n)")
            res = await g.ro_query(cy, prefix_params(query))
            return len(res.result_set) if first else res.result_set[0][0]

        prefix_q = " ".join(f"{w}*" for w in query)

        async def ft_prefix(first: bool):
            res = await (ft_first(prefix_q) if first else ft_count(prefix_q))
            return len(res.result_set) if first else res.result_set[0][0]

        return {"ftPrefix": ft_prefix, "ftVocabulary": ft_vocab, "arrayVocabulary": array_vocab,
                "prefixArray": prefix_array}

    results: Dict[str, Any] = {}
    for qname, query in queries.items():
        entry: Dict[str, Any] = {"query": query, "words": [len(expand(w)) for w in query], "exact": truth(query)}
        for mname, fn in (await methods(query)).items():
            try:
                count_ms, n = await _ms(lambda: fn(False), 3)
                first_ms, _ = await _ms(lambda: fn(True), 3)
                entry[mname] = {"count": n, "exact": n == entry["exact"], "countMs": count_ms, "firstMs": first_ms}
            except Exception as exc:                           # noqa: BLE001 — recorded
                entry[mname] = {"error": f"{type(exc).__name__}: {str(exc)[:300]}"}
        if qname in ("widest2", "rare", "twoMixed"):
            cy = "MATCH (n:table) WHERE all(x IN $q WHERE (' ' + n.gxAlt) CONTAINS (' ' + x)) RETURN count(n)"
            ms, res = await _ms(lambda: g.ro_query(cy, {"q": query}), 1)
            entry["cypher"] = {"count": res.result_set[0][0], "exact": res.result_set[0][0] == entry["exact"], "countMs": ms}
        results[qname] = entry
        log.info("words %-10s %s", qname, json.dumps(entry, default=str)[:600])
    out["queries"] = results
    out["plans"] = {
        "arrayVocabulary": (await g.explain(f"UNWIND $w0 AS w MATCH (n:table) WHERE w IN n.gxWords {array_tail(2)}"
                                            "RETURN count(n)", {"w0": ["a"], "w1": ["b"]})).plan,
        "prefixArray": (await g.explain(f"MATCH (n:table) WHERE {prefix_where} RETURN count(n)",
                                        prefix_params(["customer", "id"]))).plan}

    # Inside a folder: its tables, walked, against an index head and the engine's upward clamp.
    index_of = {u: i for i, u in enumerate(urns)}

    def subtree(root: str) -> Tuple[set, int]:
        seen, stack, tables = {root}, [root], set()
        while stack:
            for c in estate.children_of(stack.pop()):
                if c not in seen:
                    seen.add(c)
                    stack.append(c)
                    if c in index_of:
                        tables.add(index_of[c])
        return tables, len(seen) - 1

    small = min(s.pools["folder1"][:200], key=lambda u: abs(subtree(u)[1] - 300))
    clamp = "WITH n MATCH (n)<-[:" + CONTAINS + "*0..64]-(_r) WHERE ID(_r) IN $roots RETURN count(DISTINCT n)"
    inside: Dict[str, Any] = {}
    for root in (WIDE, small):
        tables, size = subtree(root)
        rid = (await g.ro_query("MATCH (r:folder {urn: $u}) RETURN ID(r)", {"u": root})).result_set[0][0]
        for qname in ("rare", "median3", "widest2"):
            query = queries[qname]
            entry = {"root": root, "descendants": size, "query": query, "exact": truth(query, tables)}
            walk = (f"MATCH (r:folder {{urn: $root}})-[:{CONTAINS}*1..64]->(n:table) "
                    "WHERE all(x IN $q WHERE (' ' + n.gxAlt) CONTAINS (' ' + x)) RETURN count(DISTINCT n)")
            forms = {
                "walkCypher": (walk, {"root": root, "q": query}),
                "prefixArrayHead": (f"MATCH (n:table) WHERE {prefix_where} {clamp}",
                                    {**prefix_params(query), "roots": [rid]}),
                "ftVocabularyHead": ("CALL db.idx.fulltext.queryNodes('table', $ft) YIELD node "
                                     f"WITH node AS n {clamp}", {"ft": await union_query(query) or "zzzz", "roots": [rid]}),
            }
            for fname, (cy, params) in forms.items():
                try:
                    ms, res = await _ms(lambda: g.ro_query(cy, params), 3)
                    entry[fname] = {"count": res.result_set[0][0], "exact": res.result_set[0][0] == entry["exact"],
                                    "ms": ms}
                except Exception as exc:                       # noqa: BLE001 — recorded
                    entry[fname] = {"error": f"{type(exc).__name__}: {str(exc)[:300]}"}
            inside[f"{'wide' if root == WIDE else 'small'}.{qname}"] = entry
            log.info("words inside %s %s", root, json.dumps(entry, default=str)[:400])
    out["inside"] = inside

    # What each held, read again as it is taken down: dropping frees at once, with none of a
    # build's working memory in the way.
    freed: Dict[str, float] = {}

    async def unset(prop: str) -> None:
        for lo in range(0, await _top_id(g) + 1, 10_000):
            await g.query(f"MATCH (n:table) WHERE ID(n) >= $lo AND ID(n) < $hi SET n.{prop} = NULL",
                          {"lo": lo, "hi": lo + 10_000})

    async def vocabulary_down() -> None:
        await g.query("DROP INDEX FOR (v:_GVWord) ON (v.w)")
        while (await g.query("MATCH (v:_GVWord) WITH v LIMIT 10000 DELETE v RETURN count(v)")).result_set[0][0]:
            pass

    for name, undo in (("gxPreIndex", lambda: g.query("DROP INDEX FOR (n:table) ON (n.gxPre)")),
                       ("gxPre", lambda: unset("gxPre")),
                       ("gxWordsIndex", lambda: g.query("DROP INDEX FOR (n:table) ON (n.gxWords)")),
                       ("gxWords", lambda: unset("gxWords")),
                       ("vocabulary", vocabulary_down),
                       ("fulltext", lambda: g.query("CALL db.idx.fulltext.drop('table')")),
                       ("gxAlt", lambda: unset("gxAlt"))):
        before = await settled_mb()
        await undo()
        await wait_for_indexes(g)
        freed[name] = round(before - await settled_mb(), 1)
    out["build"]["freedMb"] = freed
    return out


async def drop_r6_helpers(g) -> None:
    """What the R6 spikes added: their indexes, the helper properties, the vocabulary."""
    for stmt in ("CALL db.idx.fulltext.drop('table')", "DROP INDEX FOR (n:table) ON (n.gxWords)",
                 "DROP INDEX FOR (n:table) ON (n.gxPre)", "DROP INDEX FOR (v:_GVWord) ON (v.w)",
                 *[f"DROP INDEX FOR (n:{label}) ON (n.gxPc)" for label in LABELS]):
        try:
            await g.query(stmt)
        except Exception:                                      # noqa: BLE001 — not made
            pass
    for lo in range(0, await _top_id(g) + 1, 10_000):
        await g.query("MATCH (n) WHERE ID(n) >= $lo AND ID(n) < $hi SET n.gxAlt = NULL, n.gxWords = NULL, "
                      "n.gxPre = NULL, n.gxCc = NULL, n.gxPc = NULL", {"lo": lo, "hi": lo + 10_000})
    while (await g.query("MATCH (v:_GVWord) WITH v LIMIT 10000 DELETE v RETURN count(v)")).result_set[0][0]:
        pass


async def spikes(p, client, cache, graph: str, s: Sampler, estate: ScaleEstate,
                 inputs: Dict[str, List[Dict[str, Any]]]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    chain_sets = [inp["urns"] for inp in inputs.get("chains.cold", [])[:3]]
    try:
        for name, run in (("countByLabel", lambda: spike_counts(p._graph)),
                          ("fulltext", lambda: spike_fulltext(p._graph, client, graph)),
                          ("idRangeSeek", lambda: spike_id_seek(p._graph)),
                          ("edgeIndex", lambda: spike_edge_index(p._graph, client, graph)),
                          ("sortedChildren", lambda: spike_sorted_children(p, cache, s)),
                          ("typePages", lambda: spike_type_pages(p)),
                          ("roots", lambda: spike_roots(p, client, graph)),
                          ("chains", lambda: spike_chains(p, chain_sets)),
                          ("words", lambda: spike_words(p, client, graph, estate, s))):
            try:
                out[name] = await run()
            except Exception as exc:                           # noqa: BLE001 — one spike, not all
                out[name] = {"error": f"{type(exc).__name__}: {exc}"}
            log.info("spike %s: %s", name, json.dumps(out[name], default=str)[:400])
    finally:
        await drop_r6_helpers(p._graph)
    return out


# ── Replay ────────────────────────────────────────────────────────────

async def replay(p, path: str, estate: ScaleEstate, pace: str) -> Dict[str, Any]:
    """A harness trace (``{method, at, args}``) against the provider: pages as recorded (a
    top-level cursor — the harness's, a name — becomes the server's keyset cursor at that name);
    the calls that carry only counts ask about that many urns the replay has loaded."""
    from backend.app.providers.falkordb_provider import _encode_keyset_cursor
    from backend.common.models.graph import ChildrenBatchParent, EdgeQuery, NodeQuery

    with open(path, encoding="utf-8") as f:
        trace = json.load(f)
    if isinstance(trace, dict):
        trace = trace.get("trace") or trace.get("report", {}).get("trace") or []
    by_name = {estate.name_of(u): u for u in estate.top_level()}
    loaded: List[str] = []
    rng = random.Random(3)
    some = lambda n: rng.sample(loaded, min(int(n or 0), len(loaded))) if loaded else []  # noqa: E731
    lat: Dict[str, List[float]] = defaultdict(list)
    skipped: Dict[str, int] = defaultdict(int)
    errors: Dict[str, List[str]] = defaultdict(list)
    child_kw = dict(edge_types=[CONTAINS], lineage_edge_types=[FLOWS_TO], include_lineage_edges=True,
                    lineage_scope="siblings")

    async def call(method: str, a: Dict[str, Any]) -> Optional[str]:
        """The provider call for one trace entry; the name it is reported under, or None."""
        if method == "getTopLevelNodes":
            cursor = a.get("cursor")
            cursor = _encode_keyset_cursor(cursor, by_name[cursor], "asc") if cursor in by_name else None
            res = await p.get_top_level_or_orphan_nodes(
                root_entity_types=ROOT_TYPES, entity_types=LABELS, limit=a.get("limit") or TOP_PAGE,
                cursor=cursor, include_child_count=True)
            loaded.extend(n.urn for n in res.nodes)
        elif method == "getChildrenWithEdges":
            res = await p.get_children_with_edges(a["urn"], offset=a.get("offset") or 0,
                                                  limit=a.get("limit") or PAGE, **child_kw)
            loaded.extend(c.urn for c in res.children)
        elif method == "getChildrenBatch":
            res = await p.get_children_batch(
                [ChildrenBatchParent(urn=q["urn"], offset=q.get("offset") or 0) for q in a["parents"]],
                limit=a.get("limit") or PAGE, **child_kw)
            loaded.extend(c.urn for r in res.values() for c in r.children)
        elif method == "getChildren":
            await p.get_children(a["urn"], edge_types=[CONTAINS])
        elif method == "getAncestors":
            await p.get_ancestors(a["urn"])
        elif method == "getParent":
            await p.get_parent(a["urn"])
        elif method == "getNodes" and loaded:
            urns = some(a.get("urns"))
            await p.get_nodes(NodeQuery(urns=urns, limit=len(urns), include_child_count=True))
            return "getNodes~"
        elif method == "getAncestorChains" and loaded:
            await p.get_ancestor_chains(some(a.get("urns")))
            return "getAncestorChains~"
        elif method == "getEdgesBetween" and loaded:
            urns = some(a.get("urns"))
            await p.get_edges(EdgeQuery(source_urns=urns, target_urns=urns, limit=a.get("limit") or 50_000))
            return "getEdgesBetween~"
        elif method == "getEdges" and loaded:
            await p.get_edges(EdgeQuery(source_urns=some(a.get("urns")), edge_types=[FLOWS_TO],
                                        limit=a.get("limit") or 500))
            return "getEdges~"
        elif method == "getAggregatedEdges" and loaded:
            await p.get_aggregated_edges_between(
                source_urns=some(a.get("sources")), target_urns=some(a.get("targets")) or None,
                granularity=None, containment_edges=[CONTAINS], lineage_edges=[FLOWS_TO], timeout=60.0)
            return "getAggregatedEdges~"
        else:
            return None
        return method

    async def one(entry: Dict[str, Any]) -> None:
        method, args = entry.get("method", ""), entry.get("args") or {}
        started = time.perf_counter()
        try:
            name = await call(method, args)
        except Exception as exc:                               # noqa: BLE001 — recorded
            errors[method].append(f"{type(exc).__name__}: {str(exc)[:200]}")
            return
        if name is None:
            skipped[method] += 1
        else:
            lat[name].append((time.perf_counter() - started) * 1000)

    entries = sorted(trace, key=lambda e: e.get("at", 0))
    started = time.perf_counter()
    if pace == "original" and entries:
        t0 = entries[0].get("at", 0)
        tasks = []
        for e in entries:
            delay = (e.get("at", 0) - t0) / 1000 - (time.perf_counter() - started)
            if delay > 0:
                await asyncio.sleep(delay)
            tasks.append(asyncio.create_task(one(e)))
        await asyncio.gather(*tasks)
    else:
        gate = asyncio.Semaphore(6)                            # a browser's connections per host

        async def gated(e):
            async with gate:
                await one(e)
        await asyncio.gather(*[gated(e) for e in entries])
    wall = time.perf_counter() - started
    span = (entries[-1].get("at", 0) - entries[0].get("at", 0)) / 1000 if entries else 0
    return {
        "calls": len(entries), "pace": pace, "wallS": round(wall, 2), "traceSpanS": round(span, 2),
        "methods": {m: {"n": len(v), "p50": round(statistics.median(v), 1),
                        "p95": round(_pct(v, 0.95), 1), "max": round(max(v), 1)} for m, v in lat.items()},
        "skipped": dict(skipped), "errors": {m: {"n": len(v), "first": v[0]} for m, v in errors.items()},
    }


# ── Report ────────────────────────────────────────────────────────────

def table(levels: List[Dict[str, Any]]) -> str:
    kinds = list(levels[0]["kinds"]) if levels else []
    head = ["request", "rows"] + [f"c={lv['readers']} p50 / p95 / max" for lv in levels] + ["PS3 target p50 / p95"]
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for kind in kinds:
        first = levels[0]["kinds"][kind]
        cells = [kind, str(first.get("rows", ""))]
        for lv in levels:
            e = lv["kinds"].get(kind, {})
            cell = f"{e['p50']:,.0f} / {e['p95']:,.0f} / {e['max']:,.0f}" if "p50" in e else "—"
            if e.get("errors"):
                cell += f" ({e['errors']} failed)"
            if e.get("capped"):
                cell += f" ({e['capped']} at the row cap)"
            cells.append(cell)
        target = TARGETS.get(kind)
        cells.append(f"{target[0]} / {target[1]}" if target else "")
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


# ── Main ──────────────────────────────────────────────────────────────

async def main() -> None:
    args = argparse.ArgumentParser(description=__doc__.split("\n")[0],
                                   formatter_class=argparse.RawDescriptionHelpFormatter)
    args.add_argument("--roots", type=int, default=None, help="Domains (default the spec's 300): scale the estate down.")
    args.add_argument("--nodes", type=int, default=None, help="Stop the estate after this many entities.")
    args.add_argument("--host", default=None, help="A FalkorDB to use instead of starting falkordblite.")
    args.add_argument("--port", type=int, default=6379)
    args.add_argument("--cache-url", default=None,
                      help="The provider's cache Redis (default: a local one started here).")
    args.add_argument("--graph", default="board_scale")
    args.add_argument("--keep", action="store_true",
                      help="Keep the seeded graph (falkordblite: an RDB in --data-dir); reuse one kept before.")
    args.add_argument("--data-dir", default=os.path.join(tempfile.gettempdir(), "bench_board_scale"))
    args.add_argument("--readers", default="1,4,8", help="Concurrency levels.")
    args.add_argument("--rounds", type=int, default=5, help="Rounds of the request mix per reader.")
    args.add_argument("--level-seconds", type=float, default=600,
                      help="A level's readers start no round past this.")
    args.add_argument("--word", default="archive", help="The search word (default: a folder-name word).")
    args.add_argument("--resultset-size", type=int, default=None,
                      help="Set FalkorDB's RESULTSET_SIZE (default: 10000, the stock image's, on falkordblite).")
    args.add_argument("--batch", type=int, default=5000, help="Rows per seeding statement.")
    args.add_argument("--aggregate", action="store_true", help="Materialize the roll-ups (the aggregation backfill) first.")
    args.add_argument("--helpers", action="store_true",
                      help="Write the board's helpers whole first, so the reads take them.")
    args.add_argument("--spikes", action="store_true")
    args.add_argument("--slow-ms", type=float, default=100,
                      help="Report each reader's statements slower than this (ms).")
    args.add_argument("--profile", action="store_true",
                      help="GRAPH.PROFILE every distinct statement the board's reads send.")
    args.add_argument("--replay", default=None, help="A harness provider trace (JSON) to replay.")
    args.add_argument("--replay-pace", choices=["original", "fast"], default="original")
    args.add_argument("--out", default=None, help="Write the report as JSON here.")
    opts = args.parse_args()
    if opts.helpers and opts.spikes:
        args.error("--spikes writes and clears the helpers' properties itself: run it without --helpers")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    for noisy in ("backend", "redis", "falkordb", "httpx"):
        logging.getLogger(noisy).setLevel(logging.ERROR)

    import redis.asyncio as aioredis
    from falkordb.asyncio import FalkorDB

    servers: List[LocalServer] = []
    report: Dict[str, Any] = {"args": {k: v for k, v in vars(opts).items()}}
    embedded = opts.host is None
    data_dir = opts.data_dir if opts.keep else tempfile.mkdtemp(prefix="bench_board_scale_")
    try:
        start_s = None
        if embedded:
            threads = str(os.cpu_count() or 4)
            started = time.perf_counter()
            falkor = LocalServer(data_dir, ["THREAD_COUNT", threads, *MODULE_ARGS], "board.rdb").start()
            # Until it answers: on a graph kept by an earlier run (--keep), loading it from its RDB.
            start_s = round(time.perf_counter() - started, 1)
            servers.append(falkor)
            host, port = "127.0.0.1", falkor.port
            log.info("falkordblite on port %d in %.1fs (THREAD_COUNT %s, data in %s)", port, start_s,
                     threads, data_dir)
        else:
            host, port = opts.host, opts.port
        cache_url = opts.cache_url
        if cache_url is None:
            cache_server = LocalServer(data_dir, None, "cache.rdb").start()
            servers.append(cache_server)
            cache_url = f"redis://127.0.0.1:{cache_server.port}/0"
        client = aioredis.Redis(host=host, port=port)
        cache = aioredis.Redis.from_url(cache_url, decode_responses=True)
        rs = opts.resultset_size if opts.resultset_size is not None else (10_000 if embedded else None)
        if rs is not None:
            await client.execute_command("GRAPH.CONFIG", "SET", "RESULTSET_SIZE", rs)
        resultset_size = await config_int(client, "RESULTSET_SIZE")
        from backend.app.providers.falkordb_engine import graph_module_version, keeps_index_zeros, version_name

        module_version = graph_module_version(await client.info("modules"))
        version = version_name(module_version)
        report["server"] = {"host": host, "port": port, "embedded": embedded, "falkordb": version,
                            "startS": start_s, "resultsetSize": resultset_size,
                            "threadCount": await config_int(client, "THREAD_COUNT"),
                            "cacheSize": await config_int(client, "CACHE_SIZE")}
        log.info("FalkorDB %s (RESULTSET_SIZE %s)", version, resultset_size)
        if not version.startswith(PRODUCTION_FALKORDB.split(".")[0] + "."):
            log.warning("FalkorDB %s is not production's %s: plans differ between majors (on 6.x the "
                        "ancestor walk scans every node per urn). falkordblite 0.10.0 bundles 4.18.3.",
                        version, PRODUCTION_FALKORDB)
        if not keeps_index_zeros(module_version):
            log.warning("FalkorDB %s loses an index's zero entries when it builds the index again from an "
                        "RDB (FalkorDB #3512, fixed in 4.22.3): the board reads its top level walking "
                        "parents here, not from the stored parent count's index. FALKORDB_MODULE can name a "
                        "4.22 release's falkordb-x64.so.", version)

        cfg = {"host": host, "port": port, "graph": opts.graph, "cache_url": cache_url,
               "resultset_size": resultset_size or 0, "slow_ms": opts.slow_ms}
        p = make_provider(cfg)
        label_key = p._urn_label_key()
        estate = ScaleEstate(roots=opts.roots)
        sampler = Sampler()
        graph = FalkorDB(host=host, port=port).select_graph(opts.graph)
        meta_key = f"bench_board_scale:meta:{opts.graph}"
        want = {"spec": estate.spec["version"], "roots": estate.roots, "nodes": opts.nodes}
        have = await client.get(meta_key)
        if opts.keep and have and json.loads(have).get("estate") == want:
            log.info("reusing the kept graph %r; walking the estate for samples", opts.graph)
            await sample_only(estate, opts.nodes, cache, label_key, sampler)
            report["seed"] = {**json.loads(have), "reused": True}
        else:
            try:
                await graph.delete()
            except Exception:                                  # noqa: BLE001 — nothing to delete
                pass
            await client.delete(meta_key)
            log.info("seeding %r: roots=%d nodes=%s", opts.graph, estate.roots, opts.nodes or "all")
            timeout_max = await config_int(client, "TIMEOUT_MAX")
            stats = await seed(graph, estate, opts.nodes, cache, label_key, sampler, opts.batch,
                               timeout_max if timeout_max and timeout_max > 0 else 600_000)
            await connect_and_index(cfg)
            stats["indexBuildS"] = round(await wait_for_indexes(graph), 1)
            stats["entities"] = dict(sampler.counts)
            stats["relationships"] = {CONTAINS: stats["nodes"] - len(sampler.top) + sampler.edges[CONTAINS],
                                      FLOWS_TO: sampler.edges[FLOWS_TO]}
            report["seed"] = {"estate": want, **stats}
            await client.set(meta_key, json.dumps(report["seed"]))
            log.info("seeded: %s", json.dumps(stats))
        report["memoryAfterSeed"] = await memory(client, opts.graph)
        report["cacheMemoryMb"] = (await memory(cache, "-"))["used_memory_mb"]

        p = await connect(cfg, p)
        if opts.aggregate:
            started = time.perf_counter()
            stats = await p.materialize_aggregated_edges_batch(
                batch_size=1000, containment_edge_types=[CONTAINS], lineage_edge_types=[FLOWS_TO])
            report["aggregate"] = {"seconds": round(time.perf_counter() - started, 1), "stats": stats}
            log.info("aggregated in %.0fs", time.perf_counter() - started)
        from backend.app.services.versioning.board_helpers import Helpers, reads_on

        if opts.helpers:
            from backend.app.services.versioning.helpers_keeper import backfill_key

            started = time.perf_counter()
            state = await backfill_key(graph, Helpers.of([CONTAINS]))
            report["helpers"] = {"state": state, "seconds": round(time.perf_counter() - started, 1),
                                 "memory": await memory(client, opts.graph)}
            log.info("board helpers %s in %.0fs; reads take them: %s", state,
                     time.perf_counter() - started, reads_on())
        report["helpersReads"] = reads_on()
        sets = max(8, 8 * opts.rounds)
        inputs = build_inputs(estate, sampler, sets, opts.word)
        if opts.nodes:
            inputs = await keep_existing(p, inputs)
        inputs = await stored_cursors(p, inputs)

        # Warm: every kind once, its statements recorded and explained.
        rec = Recorder(p, resultset_size or 0, keep_statements=True)
        warm = {}
        for kind, items in inputs.items():
            ms, rows, err = await timed(kind, p, items[0])
            warm[kind] = {"ms": round(ms, 1), "rows": rows, **({"error": err} if err else {})}
            log.info("warm %-22s %8.1f ms  rows=%s%s", kind, ms, rows, f"  {err}" if err else "")
        report["warm"] = warm
        report["warmAtRowCap"] = dict(rec.capped)
        # How the top level found its roots: the stored parent count's index, or walking parents.
        report["roots"] = "index" if any("n.gxPc = 0" in c for c in rec.statements) else "walking parents"
        log.info("the top level's roots: %s", report["roots"])
        report["plans"] = await explain_all(p, rec.statements, resultset_size or 0)
        if opts.profile:
            report["profile"] = await profile_all(p, rec.statements)
            for kind, where in sorted(report["profile"]["kinds"].items()):
                log.info("profile %-22s %8.1f ms  %s", kind, where["ms"],
                         ", ".join(f"{op} {ms:,.1f}" for op, ms in where["top"][:4]))
        if "agg.lineage" in inputs:
            res = await p.get_aggregated_edges_between(
                source_urns=inputs["agg.lineage"][0]["urns"], target_urns=inputs["agg.lineage"][0]["urns"],
                granularity=None, containment_edges=[CONTAINS], lineage_edges=[FLOWS_TO], timeout=60.0)
            report["aggregatedRead"] = {"cells": len(res.aggregated_edges), "stale": res.stale,
                                        "staleReason": res.stale_reason, "regime": res.regime}
        flagged = [pl for pl in report["plans"] if pl["allNodeScan"]]
        log.info("%d distinct statements, %d with an All Node Scan (%s)", len(report["plans"]),
                 len(flagged), ", ".join(sorted({k for pl in flagged for k in pl["kinds"]})))

        levels = []
        reader_cfg = {**cfg, "inputs": inputs}
        for readers in [int(x) for x in opts.readers.split(",") if x.strip()]:
            log.info("timing with %d reader(s)", readers)
            levels.append(await run_level(reader_cfg, readers, opts.rounds, opts.level_seconds))
        report["levels"] = levels
        report["table"] = table(levels)
        print("\n" + report["table"] + "\n")
        mem = report["memoryAfterSeed"]
        g_mem = mem.get("graph") if isinstance(mem.get("graph"), dict) else {}
        print(f"FalkorDB {version} used_memory after seeding: {mem['used_memory_mb']:,.0f} MB (graph "
              f"{g_mem.get('total_graph_sz_mb', '?')} MB, indices {g_mem.get('indices_sz_mb', '?')} MB); "
              f"cache Redis {report['cacheMemoryMb']:,.0f} MB; RESULTSET_SIZE {resultset_size}")
        for pl in flagged:
            print(f"All Node Scan in {', '.join(pl['kinds'])}: {pl['cypher'][:160]}")
        for pl in report["plans"]:
            if pl["atRowCap"]:
                print(f"Reply at RESULTSET_SIZE ({resultset_size}) in {', '.join(pl['kinds'])}: {pl['cypher'][:160]}")
        save(report, opts.out)

        if opts.spikes:
            log.info("spikes")
            report["spikes"] = await spikes(p, client, cache, opts.graph, sampler, estate, inputs)
            save(report, opts.out)
        if opts.replay:
            log.info("replaying %s (%s pace)", opts.replay, opts.replay_pace)
            try:
                report["replay"] = await replay(p, opts.replay, estate, opts.replay_pace)
            except Exception as exc:                           # noqa: BLE001 — reported
                report["replay"] = {"error": f"{type(exc).__name__}: {exc}"}
            print(json.dumps(report["replay"], indent=1, default=str)[:4000])
        report["memoryAtEnd"] = await memory(client, opts.graph)
        await p.close()
        save(report, opts.out)
        if opts.out:
            print(f"report: {opts.out}")
        if not opts.keep:
            await graph.delete()
            await client.delete(meta_key)
    finally:
        for server in servers:
            server.stop(save=opts.keep and server.dbfilename == "board.rdb")
        if not opts.keep:
            shutil.rmtree(data_dir, ignore_errors=True)


def save(report: Dict[str, Any], path: Optional[str]) -> None:
    if path:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=1, default=str)


async def connect_and_index(cfg: Dict[str, Any]) -> None:
    """The rest of the platform's indexes (``ensure_indices``), once the estate is in."""
    p = make_provider(cfg)
    await p._ensure_connected()
    await p.ensure_indices(LABELS, force=True)
    await p.close()


if __name__ == "__main__":
    asyncio.run(main())
