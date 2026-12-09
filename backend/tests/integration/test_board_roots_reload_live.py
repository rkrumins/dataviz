"""The board's top level after its key is loaded again, against a live FalkorDB (R6.3h).

FalkorDB before 4.22.3 drops a range index's entries of 0 when it builds the index again from an
RDB (``falkordb_engine``, FalkorDB #3512), while the nodes keep their properties: a top level sought
in the stored parent count's index (``n.gxPc = 0``) came back empty after a restart. Here a key
whose helpers are trusted is loaded again each way an index is built again: GRAPH.COPY (read on
the copy, as the versioning "beside" build reads one), DUMP and RESTORE, DEBUG RELOAD where the
server allows it, and a restart where FALKORDB_RESTART_CMD says how. After each, on any engine:
- the top level (a first page, the next one at its cursor, and the total; with no type named and
  with types named) is the one walking each node's parents finds, and every root of the key;
- on an engine that keeps the zeros, it is sought in the parent count's index, and that index,
  the ``level`` index and aggregated lineage's depth and level pairs each answer what reading
  every node or relationship answers;
- on any other it is read walking parents, and the parent count's index comes back short. If it
  does not, the reload rebuilt nothing and the test proves nothing: it fails.
The ancestor chains, the other read that tests the stored parent count (on a node a walk reached,
which no index serves), are the walked ones too.

Needs a FalkorDB at FALKORDB_HOST / FALKORDB_PORT (default localhost:6379) and RUN_FALKOR_LIVE=1.
Seeds its own graphs (deleted after) and keeps the provider's cache in database 1 of that server
unless BOARD_PLANS_CACHE_URL names another Redis. DEBUG RELOAD and the restart reload every key on
the server; the restart saves it first, and sets its ``save`` config back after.

Run:  RUN_FALKOR_LIVE=1 FALKORDB_HOST=localhost FALKORDB_PORT=6379 \\
      FALKORDB_RESTART_CMD='docker restart falkordb' \\
      python -m pytest tests/integration/test_board_roots_reload_live.py -q
"""
from __future__ import annotations

import asyncio
import os
import shlex
import subprocess
import time
import uuid

import pytest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.getenv("RUN_FALKOR_LIVE") != "1",
                       reason="Set RUN_FALKOR_LIVE=1 (with FalkorDB reachable) to reload a key."),
]

HOST = os.getenv("FALKORDB_HOST", "localhost")
PORT = int(os.getenv("FALKORDB_PORT", "6379"))
CACHE_URL = os.getenv("BOARD_PLANS_CACHE_URL", f"redis://{HOST}:{PORT}/1")
RESTART_CMD = os.getenv("FALKORDB_RESTART_CMD", "")

DOMAINS, FOLDERS, TABLES, ORPHANS = 300, 100, 20, 20
#: Every domain, and the tables no folder holds.
ROOTS = DOMAINS + ORPHANS

#: Each index form and how many nodes or relationships hold the 0 it seeks, read one by one.
FORMS = {
    "gxPc": ("MATCH (n:{label}) WHERE n.gxPc = 0 RETURN count(n)",
             "MATCH (n:{label}) RETURN n.gxPc"),
    "level": ("MATCH (n:{label}) WHERE n.level = 0 RETURN count(n)",
              "MATCH (n:{label}) RETURN n.level"),
    "AGGREGATED depths": ("MATCH ()-[r:AGGREGATED]->() WHERE r.sourceDepth = 0 AND r.targetDepth = 0 "
                          "RETURN count(r)",
                          "MATCH ()-[r:AGGREGATED]->() RETURN r.sourceDepth + r.targetDepth"),
    "AGGREGATED levels": ("MATCH ()-[r:AGGREGATED]->() WHERE r.sourceLevel = 0 AND r.targetLevel = 0 "
                          "RETURN count(r)",
                          "MATCH ()-[r:AGGREGATED]->() RETURN r.sourceLevel + r.targetLevel"),
}


def _graph(name):
    from falkordb.asyncio import FalkorDB

    return FalkorDB(host=HOST, port=PORT).select_graph(name)


def _client():
    import redis.asyncio as aioredis

    return aioredis.Redis(host=HOST, port=PORT)


async def _engine():
    """The server's graph module version, and whether its indexes keep their zeros on a reload."""
    from backend.app.providers.falkordb_engine import graph_module_version, keeps_index_zeros

    client = _client()
    try:
        version = graph_module_version(await client.info("modules"))
    finally:
        await client.aclose()
    return version, keeps_index_zeros(version)


async def _seed(name):
    """Domains, a third of which hold a folder, a fifth of whose folders hold a table, and tables
    no folder holds; aggregated lineage between domains at depth and level 0 and between folders at
    1. The platform's indexes, then the helpers written whole and trusted."""
    from backend.app.services.versioning.board_helpers import Helpers
    from backend.app.services.versioning.helpers_keeper import backfill_key
    from backend.scripts import bench_board_scale as bench

    g = _graph(name)
    await g.query("UNWIND range(0, $n - 1) AS i CREATE (:domain {urn: 'd:' + toString(i), "
                  "displayName: 'Domain ' + toString(i), entityType: 'domain', level: 0})", {"n": DOMAINS})
    await g.query("UNWIND range(0, $n - 1) AS i MATCH (d:domain {urn: 'd:' + toString(i * 3)}) "
                  "CREATE (d)-[:CONTAINS]->(:folder {urn: 'f:' + toString(i), "
                  "displayName: 'Folder ' + toString(i), entityType: 'folder', level: 1})", {"n": FOLDERS})
    await g.query("UNWIND range(0, $n - 1) AS i MATCH (f:folder {urn: 'f:' + toString(i * 5)}) "
                  "CREATE (f)-[:CONTAINS]->(:table {urn: 't:' + toString(i), "
                  "displayName: 'Table ' + toString(i), entityType: 'table', level: 2})", {"n": TABLES})
    await g.query("UNWIND range(0, $n - 1) AS i CREATE (:table {urn: 'o:' + toString(i), "
                  "displayName: 'Orphan ' + toString(i), entityType: 'table', level: 2})", {"n": ORPHANS})
    for label, n, depth in (("domain", DOMAINS, 0), ("folder", FOLDERS, 1)):
        await g.query(f"UNWIND range(0, $n - 2, 10) AS i MATCH (a:{label} {{urn: $p + toString(i)}}), "
                      f"(b:{label} {{urn: $p + toString(i + 1)}}) CREATE (a)-[:AGGREGATED "
                      "{sourceDepth: $d, targetDepth: $d, sourceLevel: $d, targetLevel: $d}]->(b)",
                      {"n": n, "p": label[0] + ":", "d": depth})
    cfg = {"host": HOST, "port": PORT, "graph": name, "cache_url": CACHE_URL, "resultset_size": 0}
    await bench.connect_and_index(cfg)
    assert await backfill_key(g, Helpers.of(["CONTAINS"])) == "ready"
    await bench.wait_for_indexes(g, timeout_s=120)
    return cfg


async def _drop(name):
    import redis.asyncio as aioredis

    from backend.scripts import bench_board_scale as bench

    client = _client()
    try:
        await client.delete(name)
    finally:
        await client.aclose()
    cache = aioredis.Redis.from_url(CACHE_URL, decode_responses=True)
    ns = bench.make_provider({"host": HOST, "port": PORT, "graph": name, "cache_url": CACHE_URL})._cache_ns
    async for key in cache.scan_iter(match=f"{ns}:*"):
        await cache.delete(key)
    await cache.aclose()


# ── the ways a key is loaded again ──────────────────────────────────────────────────────────

async def _copy(name):
    """GRAPH.COPY: the copy's indexes are built from the source's serialized graph."""
    copy = f"{name}_copy"
    client = _client()
    try:
        await client.execute_command("GRAPH.COPY", name, copy)
    finally:
        await client.aclose()
    return copy


async def _dump_restore(name):
    """DUMP, then RESTORE under the same name (FalkorDB 4.18 aborts restoring a graph's dump under
    another name while the key it came from is there)."""
    client = _client()
    try:
        dump = await client.dump(name)
        await client.delete(name)
        await client.restore(name, 0, dump)
    finally:
        await client.aclose()
    return name


async def _debug_reload(name):
    """DEBUG RELOAD: the whole server saved and loaded again, in place."""
    import redis

    client = _client()
    try:
        await client.execute_command("DEBUG", "RELOAD")
    except redis.ResponseError as exc:
        pytest.skip(f"the server refuses DEBUG RELOAD ({exc}): start it with --enable-debug-command")
    finally:
        await client.aclose()
    return name


async def _restart(name):
    """The server saved, restarted by FALKORDB_RESTART_CMD, and back once it has loaded; its
    ``save`` config set back as it was."""
    import redis

    if not RESTART_CMD:
        pytest.skip("set FALKORDB_RESTART_CMD to restart the server")
    client = _client()
    try:
        save = (await client.config_get("save")).get("save", "")
        await client.save()
    finally:
        await client.aclose()
    subprocess.run(shlex.split(RESTART_CMD), check=True, timeout=300)
    deadline = time.monotonic() + 300
    while True:
        client = _client()
        try:
            if not int((await client.info("persistence")).get("loading", 0)):
                await client.config_set("save", save)
                return name
        except (redis.ConnectionError, redis.BusyLoadingError, OSError):
            pass                        # not up, or still loading: ask again
        finally:
            await client.aclose()
        assert time.monotonic() < deadline, "the server did not come back"
        await asyncio.sleep(0.5)


RELOADS = {"GRAPH.COPY": _copy, "DUMP and RESTORE": _dump_restore, "DEBUG RELOAD": _debug_reload,
           "a restart": _restart}


# ── what is read after ──────────────────────────────────────────────────────────────────────

async def _provider(cfg):
    """The board's provider, as the stored-counts tests make it, its server's version read."""
    from backend.app.providers.graph_generation import GraphRebuildWatch
    from backend.scripts import bench_board_scale as bench

    p = await bench.connect(cfg)
    p._rebuild_watch = GraphRebuildWatch(interval_s=0.0)
    await p.get_ontology_metadata()
    return p


def _plain(result):
    data = result.model_dump()
    data["nodes"] = [(n["urn"], n.get("childCount", n.get("child_count"))) for n in data["nodes"]]
    return data


#: Each urn's chain up, nearest parent first.
CHAINS = {"t:0": ["f:0", "d:0"], "t:7": ["f:35", "d:105"], "f:3": ["d:9"], "d:5": [], "o:0": []}


async def _top_level(p):
    """The board's request (no type named), its next page, and one naming the types; then the
    chains up from a few entities, walked (not from the provider's chain cache)."""
    from backend.scripts.bench_board_scale import COLD

    kw = dict(root_entity_types=["domain"], limit=50, include_child_count=True)
    board = await p.get_top_level_or_orphan_nodes(**kw)
    token = COLD.set(True)
    try:
        chains = await p.get_ancestor_chains(list(CHAINS))
    finally:
        COLD.reset(token)
    return [_plain(board),
            _plain(await p.get_top_level_or_orphan_nodes(cursor=board.next_cursor, **kw)),
            _plain(await p.get_top_level_or_orphan_nodes(entity_types=["domain", "folder", "table"], **kw)),
            {u: list(c) for u, c in chains.items()}]


async def _read(cfg, monkeypatch):
    """The top level on the helpers, the statements that read it, and the same read walking
    parents (the operator's switch off)."""
    from backend.scripts import bench_board_scale as bench

    p = await _provider(cfg)
    try:
        rec = bench.Recorder(p, 0, keep_statements=True)
        stored = await _top_level(p)
        sent = [c for c in rec.statements if "childCount" in c or "total" in c]
        monkeypatch.setenv("GRAPH_HELPERS_READS", "0")
        try:
            live = await _top_level(p)
        finally:
            monkeypatch.delenv("GRAPH_HELPERS_READS")
        return stored, sent, live
    finally:
        await p.close()


async def _forms(name):
    """Each index form's count, what reading one by one counts, and whether its plan seeks the
    index."""
    from backend.scripts import bench_board_scale as bench

    g = _graph(name)
    await bench.wait_for_indexes(g, timeout_s=120)
    out = {}
    for form, (seek, each) in FORMS.items():
        labels = ["domain", "table"] if "{label}" in seek else [""]
        for label in labels:
            cypher = seek.format(label=label)
            plan = "\n".join((await g.explain(cypher)).plan)
            sought = (await g.ro_query(cypher)).result_set[0][0]
            counted = sum(1 for r in (await g.ro_query(each.format(label=label))).result_set if r[0] == 0)
            out[f"{form} {label}".strip()] = (sought, counted, "By Index Scan" in plan)
    return out


@pytest.mark.parametrize("how", list(RELOADS))
def test_the_top_level_after_the_key_is_loaded_again(how, monkeypatch):
    name = f"boardreload_{uuid.uuid4().hex[:8]}"

    async def run():
        version, keeps = await _engine()
        cfg = await _seed(name)
        before = await _forms(name)
        read_name = await RELOADS[how](name)
        try:
            forms = await _forms(read_name)
            stored, sent, live = await _read({**cfg, "graph": read_name}, monkeypatch)
        finally:
            if read_name != name:
                await _drop(read_name)
        return version, keeps, before, forms, stored, sent, live

    try:
        version, keeps, before, forms, stored, sent, live = asyncio.run(run())
    finally:
        asyncio.run(_drop(name))

    assert all(sought == counted and indexed for sought, counted, indexed in before.values()), before
    assert stored == live
    for answer in (stored[0], stored[2]):
        assert answer["total_count"] == ROOTS and len(answer["nodes"]) == 50, answer
    assert len({urn for urn, _ in stored[0]["nodes"] + stored[1]["nodes"]}) == 100
    assert stored[3] == CHAINS
    assert sent
    if keeps:
        assert all("n.gxPc = 0" in c for c in sent), (version, sent)
        assert all(sought == counted for sought, counted, _ in forms.values()), (version, forms)
    else:
        assert not any("n.gxPc = 0" in c for c in sent), (version, sent)
        assert forms["gxPc domain"][0] < forms["gxPc domain"][1], \
            f"this reload rebuilt nothing: engine {version}, {forms}"
