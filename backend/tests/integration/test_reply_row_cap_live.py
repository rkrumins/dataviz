"""LIVE FalkorDB: the server's row cap (R6.3f).

FalkorDB cuts a reply at ``RESULTSET_SIZE`` rows and drops the rest with no error and no marker.
Here the cap is set low for this module. The provider reads it when it connects; a children batch
cuts its statements so that each reply stays below it, and answers every parent's page as that
parent's own read does — under the stock 10,000 instead, the same batch asks in one statement whose
reply is cut, and pages go missing; and a reply that reaches the cap is counted, and logged.

Needs a FalkorDB at FALKORDB_HOST / FALKORDB_PORT (default localhost:6379) and RUN_FALKOR_LIVE=1;
sets the cap for this module and puts it back after; seeds its own graphs (deleted after).

Run:  RUN_FALKOR_LIVE=1 FALKORDB_HOST=localhost FALKORDB_PORT=6379 \\
      python -m pytest tests/integration/test_reply_row_cap_live.py -q
"""
from __future__ import annotations

import asyncio
import logging
import os
import uuid

import pytest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.getenv("RUN_FALKOR_LIVE") != "1",
                       reason="Set RUN_FALKOR_LIVE=1 (with FalkorDB reachable) to read under a row cap."),
]

HOST = os.getenv("FALKORDB_HOST", "localhost")
PORT = int(os.getenv("FALKORDB_PORT", "6379"))
#: The cap set for this module: a batch's pages of three rows (two children and the probe row) fit
#: two to a reply, below it.
CAP = 7
PARENTS = 4
CHILDREN = 5
COUNTER = "falkordb_replies_at_row_cap_total"


@pytest.fixture(scope="module")
def capped():
    """The cap, set on the server for this module and put back after."""
    import redis

    r = redis.Redis(host=HOST, port=PORT)
    _, before = r.execute_command("GRAPH.CONFIG", "GET", "RESULTSET_SIZE")
    r.execute_command("GRAPH.CONFIG", "SET", "RESULTSET_SIZE", CAP)
    try:
        yield
    finally:
        r.execute_command("GRAPH.CONFIG", "SET", "RESULTSET_SIZE", int(before))
        r.close()


async def _key():
    """A key of PARENTS folders holding CHILDREN folders each, and a provider connected to it: the
    cap is read off the node as it connects."""
    from falkordb.asyncio import FalkorDB

    from backend.app.providers.falkordb_provider import FalkorDBProvider

    name = f"rowcap_{uuid.uuid4().hex[:8]}"
    graph = FalkorDB(host=HOST, port=PORT).select_graph(name)
    await graph.query("CREATE INDEX FOR (n:Folder) ON (n.urn)")
    await graph.query(
        "UNWIND range(0, $p - 1) AS i "
        "CREATE (f:Folder {urn: 'p' + toString(i), displayName: 'p' + toString(i)}) "
        "WITH f, i UNWIND range(0, $c - 1) AS j "
        "CREATE (f)-[:CONTAINS]->(:Folder {urn: 'p' + toString(i) + '/c' + toString(j), "
        "displayName: 'c' + toString(j)})",
        {"p": PARENTS, "c": CHILDREN})
    p = FalkorDBProvider(host=HOST, port=PORT, graph_name=name, auth_enabled=False)
    p._redis = None
    p.set_containment_edge_types(["CONTAINS"], from_ontology=True)
    await p._ensure_connected()
    await p._server_limits_task
    return p, graph


def test_the_provider_reads_the_cap_when_it_connects(capped):
    async def run():
        p, graph = await _key()
        try:
            assert p.server_resultset_size() == CAP
            assert p._board_row_cap() == CAP
        finally:
            await graph.delete()

    asyncio.run(run())


def test_a_batch_reads_every_page_whole_in_statements_below_the_cap(capped):
    from backend.common.interfaces.provider import ChildrenBatchParent

    async def run():
        p, graph = await _key()
        try:
            sent = []
            ro = p._ro_query

            async def recording(cypher, params=None, timeout=None, op=None):
                res = await ro(cypher, params=params, timeout=timeout, op=op)
                if op == "children.batch":
                    sent.append(([q["urn"] for q in params["parents"]], len(res.result_set or [])))
                return res

            p._ro_query = recording
            parents = [ChildrenBatchParent(urn=f"p{i}", offset=0) for i in range(PARENTS)]

            async def batch():
                sent.clear()
                pages = await p.get_children_batch(parents, ["CONTAINS"], [], limit=2,
                                                   include_lineage_edges=False)
                return {u: ([c.urn for c in r.children], r.has_more) for u, r in pages.items()}

            whole = {f"p{i}": ([f"p{i}/c0", f"p{i}/c1"], True) for i in range(PARENTS)}
            assert await batch() == whole
            assert sent == [(["p0", "p1"], 6), (["p2", "p3"], 6)]       # below the cap of 7
            for u, (urns, more) in whole.items():                        # as each parent's own read
                one = await p.get_children_with_edges(u, ["CONTAINS"], [], limit=2, include_lineage_edges=False)
                assert ([c.urn for c in one.children], one.has_more) == (urns, more)
            # Under the stock 10,000 the same batch asks in one statement of 12 rows, whose reply
            # the server cuts at 7: pages go missing.
            p._server_limits.clear()
            cut = await batch()
            assert sent == [(["p0", "p1", "p2", "p3"], CAP)]
            assert cut != whole
        finally:
            await graph.delete()

    asyncio.run(run())


def test_a_reply_that_reaches_the_cap_is_counted_and_logged(capped, monkeypatch, caplog):
    from backend.app.jobs import metrics

    counted = []
    monkeypatch.setattr(metrics, "increment",
                        lambda name, value=1.0, **labels: counted.append((name, labels)))

    async def run():
        p, graph = await _key()
        try:
            with caplog.at_level(logging.WARNING):
                cut = await p._ro_query("MATCH (n:Folder) RETURN n.urn", op="rowcap.all")
                short = await p._ro_query("MATCH (n:Folder) RETURN n.urn LIMIT 3", op="rowcap.three")
            assert len(cut.result_set) == CAP and len(short.result_set) == 3
            assert [c for c in counted if c[0] == COUNTER] == [(COUNTER, {"op": "rowcap.all"})]
            lines = [r.getMessage() for r in caplog.records if "reply at the row cap" in r.getMessage()]
            assert len(lines) == 1 and "op=rowcap.all" in lines[0] and f"rows={CAP}" in lines[0], lines
        finally:
            await graph.delete()

    asyncio.run(run())
