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
* ``children.batch`` — ``/nodes/children-batch``: 50 parents × 100;
* ``chains.cold`` / ``chains.cached`` — ``/nodes/ancestor-chains`` for 1,000 urns down to depth
  30 (shared folders included): walked (the chain cache bypassed), and answered from the cache;
* ``nodes.byurn`` — ``/nodes/query``: 1,000 nodes by urn with child counts;
* ``edges.between`` — ``/edges/between`` over a drawn set of ~500; ``edges.prime`` — the
  board's lineage priming (``/edges/query`` from and to 25 rows);
* ``agg.lineage`` — ``/edges/aggregated`` among what the board draws closed (the domains, and
  folders of the domains opened: 150) — what it serves without the roll-up backfill, unless
  ``--aggregate`` runs the backfill first;
* ``search.first`` / ``search.count`` / ``search.inside`` — ``/search/advanced`` as the canvas
  sends it (a word in any text, 50 hits, ancestor paths, ``waitMs`` 800): its first answer, the
  answer with the exact count, and the same word inside ``r:0/f:0``;
* ``types.counts`` — ``/introspection``; ``types.page`` / ``types.page.deep`` — ``/nodes/page``
  for one type, its first page (with its total) and a deep one.

It reports p50 / p95 / max per request kind (a Markdown table; JSON with ``--out``), FalkorDB's
memory (``INFO memory``, ``GRAPH.MEMORY USAGE``), the ``GRAPH.EXPLAIN`` plan of every distinct
statement those reads send (``All Node Scan`` flagged), and every reply whose row count equals a
positive ``RESULTSET_SIZE``.

``--spikes`` measures what PS3 rests on: ``count(n:L)``; a full-text index on ``displayName``
(build time, memory, word and word-prefix latency); an ``ID(n)`` range seek; an edge index as a
plan's entry point; a Redis ``ZRANGEBYLEX`` page against FalkorDB's ``ORDER BY … LIMIT`` at the
100,000-child folder (``GRAPH.PROFILE`` says whether it sorts the whole range). ``--replay
trace.json`` replays a harness provider trace (``__harness.report.trace``, the graph harness
with ``?estate=scale&trace``), at its own pacing or as fast as it goes.

FalkorDB is falkordblite's (``pip install 'falkordblite==0.10.0'``): its bundled redis-server and
FalkorDB module, started on a local port with the production module arguments (docker-compose.yml)
and the stock image's ``RESULTSET_SIZE`` (10,000), persistence off — unless ``--host/--port`` name
a server. 0.10.0 bundles FalkorDB 4.18.3, production's major (docker-compose pins 4.18.11);
0.12 and later bundle 6.2, whose planner reads several of these statements differently (the
ancestor walk becomes an All Node Scan per urn), so the run warns when the major differs. A
second, plain Redis is the provider's cache (the urn→label and chain caches), as in production;
the urn→label cache is filled as the platform's write path fills it.

Run (from the repository root; ~730k entities, a few minutes)::

    python -m backend.scripts.bench_board_scale --roots 10 --spikes --out board-10.json

The whole estate (5.38M entities, 6.2M relationships: ~4 minutes to seed at ~23k entities/s;
~5 GB of FalkorDB memory by the 10-domain run's ~1 KB per entity, more at peak)::

    python -m backend.scripts.bench_board_scale --spikes --keep --out board-5m.json

``--keep`` keeps the seeded graph (an RDB in ``--data-dir`` for falkordblite), so the next run
with ``--keep`` skips seeding; ``--nodes`` stops the estate after that many entities.
"""
from __future__ import annotations

import argparse
import asyncio
import contextvars
import json
import logging
import math
import multiprocessing as mp
import os
import random
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import uuid
from collections import defaultdict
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
WIDE = "r:0/f:0"
#: docker-compose.yml's falkordb/falkordb image.
PRODUCTION_FALKORDB = "4.18.11"
TAG_SETS = [["pii"], ["certified"], ["gold", "certified"]]           # graphScaleFixtures.ts nodeOf
OWNERS = ["usr_ada", "data-platform", "usr_grace", "finance-data"]
#: docker-compose.yml's FALKORDB_ARGS (THREAD_COUNT follows this machine's CPUs).
MODULE_ARGS = ["OMP_THREAD_COUNT", "1", "TIMEOUT_DEFAULT", "30000", "TIMEOUT_MAX", "180000",
               "MAX_QUEUED_QUERIES", "64", "QUERY_MEM_CAPACITY", "536870912", "CACHE_SIZE", "256",
               "EFFECTS_THRESHOLD", "0"]
#: The PS3 exit budget per request at 5M (plan, "Targets and budgets"), p50 / p95 ms.
TARGETS = {
    "top.first": (10, 30), "top.cursor": (10, 30), "top.type": (10, 30),
    "children.300": (8, 20), "children.100k.cursor": (12, 35), "children.100k.offset": (15, 45),
    "children.batch": (60, 150), "chains.cold": (30, 90),
    "search.count": (150, 400), "search.inside": (80, 250),
    "types.counts": (5, 15), "types.page": (10, 30), "types.page.deep": (10, 30),
}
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

        os.makedirs(self.data_dir, exist_ok=True)
        logfile = os.path.join(self.data_dir, f"{self.dbfilename}.log")
        cmd = [redislite.__redis_executable__, "--port", str(self.port), "--bind", "127.0.0.1",
               "--save", "", "--appendonly", "no", "--dir", self.data_dir,
               "--dbfilename", self.dbfilename, "--daemonize", "no", "--protected-mode", "no",
               "--loglevel", "warning", "--logfile", logfile]
        if self.module_args is not None:
            cmd += ["--loadmodule", redislite.__falkordb_module__, *self.module_args]
        # Its own session: a Ctrl-C reaches this process, which stops the server itself.
        self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     start_new_session=True)
        client = redis.Redis(host="127.0.0.1", port=self.port)
        deadline = time.monotonic() + timeout_s
        while True:
            if self.proc.poll() is not None:
                raise SystemExit(f"redis-server exited with {self.proc.returncode}: see {logfile}")
            try:
                client.ping()
                return self
            except (redis.BusyLoadingError, redis.ConnectionError):
                if time.monotonic() > deadline:
                    raise SystemExit(f"redis-server did not answer in {timeout_s:.0f}s: see {logfile}") from None
                time.sleep(0.2)

    def stop(self, *, save: bool = False) -> None:
        import redis

        if self.proc is None or self.proc.poll() is not None:
            return
        client = redis.Redis(host="127.0.0.1", port=self.port)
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
        self.wide: List[Tuple[str, str]] = []                # (name, urn) of WIDE's children
        self.pools: Dict[str, List[str]] = defaultdict(list)
        self.seen: Dict[str, int] = defaultdict(int)
        self.second_parent: List[str] = []
        self.counts: Dict[str, int] = defaultdict(int)
        self.edges: Dict[str, int] = defaultdict(int)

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
    replies whose row count is exactly ``RESULTSET_SIZE`` (positive): cut there, silently."""

    def __init__(self, p, resultset_size: int, keep_statements: bool):
        self.statements: Dict[str, Dict[str, Any]] = {}
        self.capped: Dict[str, int] = defaultdict(int)
        original = p._read_query

        async def read_query(graph_of, graph_key, cypher, params, t, op, *, kind):
            res = await original(graph_of, graph_key, cypher, params, t, op, kind=kind)
            rows = len(getattr(res, "result_set", None) or [])
            if resultset_size > 0 and rows == resultset_size:
                self.capped[KIND.get()] += 1
            if keep_statements:
                rec = self.statements.setdefault(cypher, {
                    "kinds": set(), "ops": set(), "calls": 0, "maxRows": 0, "params": params or {}})
                rec["kinds"].add(KIND.get())
                rec["ops"].add(op or "")
                rec["calls"] += 1
                rec["maxRows"] = max(rec["maxRows"], rows)
            return res

        p._read_query = read_query


# ── The requests ──────────────────────────────────────────────────────

def _search_query(word: str, inside: Optional[str] = None, *, wait_ms: int = 800):
    """As the canvas header search sends it (``buildQuickPredicate`` + ``useAdvancedSearch``)."""
    from backend.common.models.search import SearchQuery, SearchScope

    leaf = {"kind": "text", "target": "any", "value": word, "match": "substring"}
    predicate = leaf if inside is None else {
        "kind": "group", "op": "and", "children": [leaf, {"kind": "descendantOf", "urns": [inside]}]}
    scope = SearchScope(view_id="bench", scope_mode="data_source")
    return SearchQuery.model_validate({
        "predicate": predicate, "scope": scope.model_dump(by_alias=True),
        "options": {"results": "both", "pageSize": 50, "aggregations": [],
                    "includeAncestorPath": True, "waitMs": wait_ms}})


async def _search(p, inp: Dict[str, Any], *, until_complete: bool) -> int:
    from backend.app.providers.falkordb_search.engine import execute_session_search
    from backend.app.services.deep_search import SearchRunContext

    q = _search_query(inp["word"], inp.get("inside"))
    # A session of its own (a scan from the start), on the data version every search shares — as
    # between two writes, so what the engine reads once per version (the labels that keep raw
    # properties: a scan of every node) is read once, not per search.
    context = SearchRunContext(data_version="bench", scope_hash=uuid.uuid4().hex)
    for _ in range(2000):
        page = await execute_session_search(p, q, context=context)
        if not until_complete or page.status == "complete":
            return int(page.total_count or 0) if until_complete else len(page.hits or [])
        q = q.model_copy(update={"options": q.options.model_copy(update={"session_id": page.session_id})})
    raise RuntimeError("the search never completed")


async def q_top(p, inp):
    res = await p.get_top_level_or_orphan_nodes(
        root_entity_types=ROOT_TYPES, entity_types=inp.get("types", LABELS), limit=TOP_PAGE,
        cursor=inp.get("cursor"), include_child_count=True, known_total_count=inp.get("total"))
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
        [ChildrenBatchParent(urn=u) for u in inp["parents"]], edge_types=[CONTAINS],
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


async def q_type_counts(p, inp):
    return len((await p.get_schema_stats(bypass_cache=True)).entity_type_stats)


async def q_type_page(p, inp):
    from backend.common.models.graph import NodeQuery

    page = await p.get_nodes_page(NodeQuery(entity_types=["table"], limit=PAGE,
                                            offset=inp["offset"], include_child_count=True))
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
    out["top.first"] = [{}]
    # Deep in the top level, a whole page still to come.
    out["top.cursor"] = [{"cursor": _encode_keyset_cursor(*top[i], "asc"), "total": len(top)}
                         for i in sorted({int(len(top) * f) for f in (0.4, 0.6, 0.75)}) if i > 0]
    out["top.type"] = [{"types": ["table"]}]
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
        out["children.batch"] = [{"parents": pick("folder1", 50)} for _ in range(sets)]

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
    out["types.counts"] = [{}]
    out["types.page"] = [{"offset": 0}]
    out["types.page.deep"] = [{"offset": min(100_000, s.counts.get("table", 0) // 2)}]
    return {k: v for k, v in out.items() if v}


async def keep_existing(p, inputs: Dict[str, List[Dict[str, Any]]]) -> Dict[str, List[Dict[str, Any]]]:
    """With ``--nodes``, the inputs' urns that the graph holds (an input left empty is dropped)."""
    wanted = set()
    for items in inputs.values():
        for inp in items:
            wanted.update(inp.get("urns", []) + inp.get("parents", []))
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
            for key in ("urns", "parents"):
                if key in inp:
                    inp[key] = [u for u in inp[key] if u in held]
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
    rec = Recorder(p, cfg["resultset_size"], keep_statements=False)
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
    return {"lat": dict(lat), "rows": dict(rows), "errors": dict(errors), "capped": dict(rec.capped)}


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
    out: Dict[str, Any] = {"readers": readers, "seconds": round(wall, 1), "kinds": {}}
    for kind in cfg["inputs"]:
        lat = [ms for r in results for ms in r["lat"].get(kind, [])]
        errs = [e for r in results for e in r["errors"].get(kind, [])]
        rows = [n for r in results for n in r["rows"].get(kind, [])]
        capped = sum(r["capped"].get(kind, 0) for r in results)
        entry: Dict[str, Any] = {"n": len(lat), "errors": len(errs), "capped": capped}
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
            "maxRows": rec["maxRows"], "atRowCap": 0 < resultset_size == rec["maxRows"],
            "allNodeScan": any("All Node Scan" in line for line in plan),
            "cypher": cypher if len(cypher) <= 2000 else cypher[:2000] + "…", "plan": plan})
    return plans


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


async def spikes(p, client, cache, graph: str, s: Sampler) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for name, run in (("countByLabel", lambda: spike_counts(p._graph)),
                      ("fulltext", lambda: spike_fulltext(p._graph, client, graph)),
                      ("idRangeSeek", lambda: spike_id_seek(p._graph)),
                      ("edgeIndex", lambda: spike_edge_index(p._graph, client, graph)),
                      ("sortedChildren", lambda: spike_sorted_children(p, cache, s))):
        try:
            out[name] = await run()
        except Exception as exc:                               # noqa: BLE001 — one spike, not all
            out[name] = {"error": f"{type(exc).__name__}: {exc}"}
        log.info("spike %s: %s", name, json.dumps(out[name], default=str)[:400])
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
    args.add_argument("--spikes", action="store_true")
    args.add_argument("--replay", default=None, help="A harness provider trace (JSON) to replay.")
    args.add_argument("--replay-pace", choices=["original", "fast"], default="original")
    args.add_argument("--out", default=None, help="Write the report as JSON here.")
    opts = args.parse_args()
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
        if embedded:
            threads = str(os.cpu_count() or 4)
            falkor = LocalServer(data_dir, ["THREAD_COUNT", threads, *MODULE_ARGS], "board.rdb").start()
            servers.append(falkor)
            host, port = "127.0.0.1", falkor.port
            log.info("falkordblite on port %d (THREAD_COUNT %s, data in %s)", port, threads, data_dir)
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
        version = falkordb_version(await client.execute_command("MODULE", "LIST"))
        report["server"] = {"host": host, "port": port, "embedded": embedded, "falkordb": version,
                            "resultsetSize": resultset_size,
                            "threadCount": await config_int(client, "THREAD_COUNT"),
                            "cacheSize": await config_int(client, "CACHE_SIZE")}
        log.info("FalkorDB %s (RESULTSET_SIZE %s)", version, resultset_size)
        if not version.startswith(PRODUCTION_FALKORDB.split(".")[0] + "."):
            log.warning("FalkorDB %s is not production's %s: plans differ between majors (on 6.x the "
                        "ancestor walk scans every node per urn). falkordblite 0.10.0 bundles 4.18.3.",
                        version, PRODUCTION_FALKORDB)

        cfg = {"host": host, "port": port, "graph": opts.graph, "cache_url": cache_url,
               "resultset_size": resultset_size or 0}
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
        sets = max(8, 8 * opts.rounds)
        inputs = build_inputs(estate, sampler, sets, opts.word)
        if opts.nodes:
            inputs = await keep_existing(p, inputs)

        # Warm: every kind once, its statements recorded and explained.
        rec = Recorder(p, resultset_size or 0, keep_statements=True)
        warm = {}
        for kind, items in inputs.items():
            ms, rows, err = await timed(kind, p, items[0])
            warm[kind] = {"ms": round(ms, 1), "rows": rows, **({"error": err} if err else {})}
            log.info("warm %-22s %8.1f ms  rows=%s%s", kind, ms, rows, f"  {err}" if err else "")
        report["warm"] = warm
        report["warmAtRowCap"] = dict(rec.capped)
        report["plans"] = await explain_all(p, rec.statements, resultset_size or 0)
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
            report["spikes"] = await spikes(p, client, cache, opts.graph, sampler)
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


def falkordb_version(modules: Any) -> str:
    """``MODULE LIST``'s graph module version (``41803`` → ``4.18.3``)."""
    for m in modules or []:
        entry = m if isinstance(m, dict) else dict(zip(m[::2], m[1::2]))
        entry = {(k.decode() if isinstance(k, bytes) else k): v for k, v in entry.items()}
        name = entry.get("name")
        if (name.decode() if isinstance(name, bytes) else name) == "graph":
            ver = int(entry.get("ver") or 0)
            return f"{ver // 10000}.{ver // 100 % 100}.{ver % 100}"
    return "unknown"


async def connect_and_index(cfg: Dict[str, Any]) -> None:
    """The rest of the platform's indexes (``ensure_indices``), once the estate is in."""
    p = make_provider(cfg)
    await p._ensure_connected()
    await p.ensure_indices(LABELS, force=True)
    await p.close()


if __name__ == "__main__":
    asyncio.run(main())
