"""LIVE FalkorDB: ancestor chains on the board helpers (R6.3d).

With the key's helpers trusted, a chain is read from the upward paths that can be the longest —
those that end at the hop bound, at a root (``gxPc = 0``), or at an entity already on the path —
and answers what reading every prefix of every path answers with the operator's switch off
(``GRAPH_HELPERS_READS=0``): a chain as long, each a real way up, nearest parent first.
- On a key written by hand: a cycle above a root, the way round it longer than the way up to the
  root (today's chain goes round); a cycle with no root; a self-loop; two containment types
  between the same two entities; a folder held at two depths; a chain past the hop bound.
- On random keys: shared parents, cycles, a second containment type.
- On the scale estate's rules: its wide containers, shared folders, chains to depth 30, its cycle.

Needs a FalkorDB at FALKORDB_HOST / FALKORDB_PORT (default localhost:6379) and RUN_FALKOR_LIVE=1;
seeds its own graphs (deleted after).

Run:  RUN_FALKOR_LIVE=1 FALKORDB_HOST=localhost FALKORDB_PORT=6379 \\
      python -m pytest tests/integration/test_ancestor_chains_stored_live.py -q
"""
from __future__ import annotations

import asyncio
import os
import random
import uuid

import pytest

from backend.tests.integration.test_board_stored_counts_live import (  # noqa: F401 — the estate fixture
    _provider, estate,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.getenv("RUN_FALKOR_LIVE") != "1",
                       reason="Set RUN_FALKOR_LIVE=1 (with FalkorDB reachable) to read chains on stored counts."),
]

HOST = os.getenv("FALKORDB_HOST", "localhost")
PORT = int(os.getenv("FALKORDB_PORT", "6379"))
TYPES = ["CONTAINS", "HOLDS"]

#: (parent, child, type) on the hand-written key.
HAND = [
    # A cycle above a root: A ⊃ X; C ⊃ A; B ⊃ C; D ⊃ B; A ⊃ D; the root R ⊃ B. Up from X the way
    # to R is 4 long, the way round to A again 5: today's chain goes round.
    ("A", "X", "CONTAINS"), ("C", "A", "CONTAINS"), ("B", "C", "CONTAINS"), ("D", "B", "CONTAINS"),
    ("A", "D", "CONTAINS"), ("R", "B", "CONTAINS"),
    # A cycle with no root: P ⊃ Q ⊃ S ⊃ P, and P ⊃ Y.
    ("P", "Q", "CONTAINS"), ("Q", "S", "CONTAINS"), ("S", "P", "CONTAINS"), ("P", "Y", "CONTAINS"),
    # A self-loop under a root: K ⊃ L, L ⊃ L, L ⊃ Z. FalkorDB 4.18 walks no further from an entity
    # it comes back to, so up from Z the way round the loop (L, L) ends there, as long as L, K.
    # From 4.20 a walk never takes a relationship twice but goes on from one it comes back to, so
    # the way round the loop goes on up to K: L, L, K.
    ("K", "L", "CONTAINS"), ("L", "L", "CONTAINS"), ("L", "Z", "CONTAINS"),
    # Two containment types between the same two: M ⊃ N twice, N ⊃ W.
    ("M", "N", "CONTAINS"), ("M", "N", "HOLDS"), ("N", "W", "CONTAINS"),
    # A folder held at two depths: G ⊃ H ⊃ I ⊃ J, G ⊃ J, J ⊃ V.
    ("G", "H", "CONTAINS"), ("H", "I", "CONTAINS"), ("I", "J", "CONTAINS"), ("G", "J", "HOLDS"),
    ("J", "V", "CONTAINS"),
    # Past the hop bound (16): f0 ⊃ f1 ⊃ … ⊃ f39.
    *[(f"f{i - 1}", f"f{i}", "CONTAINS") for i in range(1, 40)],
]
#: Today's chains there: the one longest way up, or either of two as long (in the engine's order).
#: Not A's as today reads it: FalkorDB 4.18 lists a way up that comes back round to the urn itself
#: from its far end when nothing filters the walk (D, B, C, A, and D is not A's parent). The stored
#: statement filters the walk, and lists it from the urn.
HAND_CHAINS = {
    "X": [["A", "C", "B", "D", "A"]], "A": [["C", "B", "D", "A"]], "R": [[]],
    "Y": [["P", "S", "Q", "P"]], "Z": [["L", "L"], ["L", "K"]], "W": [["N", "M"]],
    "V": [["J", "I", "H", "G"]], "f39": [[f"f{i}" for i in range(38, -1, -1)]],
}
#: The same from FalkorDB 4.20, whose walks follow trails: Z's goes round L's loop and on to K.
HAND_CHAINS_TRAILS = {**HAND_CHAINS, "Z": [["L", "L", "K"]]}


def _random_edges(seed: int, n: int = 40):
    """Each entity under one earlier entity, a fifth under two; a few relationships from a deeper
    entity back up to one above it (cycles), and a few repeated in the second type."""
    rng = random.Random(seed)
    edges = set()
    for i in range(1, n):
        for j in rng.sample(range(i), k=min(i, rng.choice([1, 1, 1, 1, 2]))):
            edges.add((f"e{j}", f"e{i}", "CONTAINS"))
    for _ in range(rng.randint(0, 3)):
        a, b = sorted(rng.sample(range(1, n), 2))
        edges.add((f"e{b}", f"e{a}", "CONTAINS"))
    for s, t, _ in rng.sample(sorted(edges), k=rng.randint(0, 2)):
        edges.add((s, t, "HOLDS"))
    return sorted(edges)


def _parents(edges):
    out: dict = {}
    for parent, child, _ in edges:
        out.setdefault(child, set()).add(parent)
    return out


def _assert_same(stored, today, parents):
    """The same urns answered, each chain as long as today's and a real way up, nearest first."""
    assert set(stored) == set(today)
    for u, chain in stored.items():
        assert len(chain) == len(today[u]), (u, chain, today[u])
        below = u
        for a in chain:
            assert a in parents.get(below, ()), (u, chain, below, a)
            below = a


async def _chains(p, urns, monkeypatch, *, maximal: bool):
    """``urns``' chains, read on the stored counts or (``maximal`` False) with the switch off; and
    whether each chain statement sent was the maximal one."""
    sent = []
    ro = p._ro_query

    async def recording(cypher, params=None, timeout=None, op=None):
        if op == "trace.chains":
            sent.append("a.gxPc = 0" in cypher)
        return await ro(cypher, params=params, timeout=timeout, op=op)

    p._ro_query = recording
    if not maximal:
        monkeypatch.setenv("GRAPH_HELPERS_READS", "0")
    try:
        chains = await p._compute_ancestor_chains_bulk_cypher(list(urns))
    finally:
        p._ro_query = ro
        monkeypatch.delenv("GRAPH_HELPERS_READS", raising=False)
    assert sent and set(sent) == {maximal}, sent
    return chains


async def _key(edges):
    """A key holding ``edges``, every entity a Folder, its helpers written whole and trusted."""
    from falkordb.asyncio import FalkorDB

    from backend.app.providers.falkordb_provider import FalkorDBProvider
    from backend.app.services.versioning.board_helpers import Helpers
    from backend.app.services.versioning.helpers_keeper import backfill_key

    name = f"chains_{uuid.uuid4().hex[:8]}"
    graph = FalkorDB(host=HOST, port=PORT).select_graph(name)
    urns = sorted({u for e in edges for u in e[:2]})
    await graph.query("CREATE INDEX FOR (n:Folder) ON (n.urn)")
    await graph.query("UNWIND $urns AS u CREATE (:Folder {urn: u, displayName: u})", {"urns": urns})
    for t in TYPES:
        pairs = [[s, c] for s, c, typ in edges if typ == t]
        await graph.query(f"UNWIND $pairs AS e MATCH (a:Folder {{urn: e[0]}}), (b:Folder {{urn: e[1]}}) "
                          f"CREATE (a)-[:{t}]->(b)", {"pairs": pairs})
    assert await backfill_key(graph, Helpers.of(TYPES)) == "ready"
    p = FalkorDBProvider(host=HOST, port=PORT, graph_name=name, auth_enabled=False)
    p._redis = None
    p.set_containment_edge_types(TYPES, from_ontology=True)
    await p._ensure_connected()
    return p, graph, urns


async def _trails(graph) -> bool:
    """Whether this FalkorDB's walks follow trails, as from 4.20: never a relationship twice, an
    entity as often as one comes round."""
    from backend.app.providers.falkordb_engine import graph_module_version

    version = graph_module_version(await graph.client.connection.info("modules"))
    assert version is not None, "INFO modules names no graph module"
    return version >= 42000


def test_a_hand_written_key_answers_todays_chains(monkeypatch):
    async def run():
        p, graph, urns = await _key(HAND)
        try:
            stored = await _chains(p, urns, monkeypatch, maximal=True)
            today = await _chains(p, urns, monkeypatch, maximal=False)
            hand = HAND_CHAINS_TRAILS if await _trails(graph) else HAND_CHAINS
            for u, ways in hand.items():
                assert stored[u] in ways, (u, stored[u])
                assert u == "A" or today[u] in ways, (u, today[u])
            _assert_same(stored, today, _parents(HAND))
        finally:
            await graph.delete()

    asyncio.run(run())


@pytest.mark.parametrize("seed", range(12))
def test_a_random_key_answers_chains_as_long_as_todays(seed, monkeypatch):
    async def run():
        edges = _random_edges(seed)
        p, graph, urns = await _key(edges)
        try:
            stored = await _chains(p, urns, monkeypatch, maximal=True)
            today = await _chains(p, urns, monkeypatch, maximal=False)
            assert len(today) == len(urns)
            _assert_same(stored, today, _parents(edges))
        finally:
            await graph.delete()

    asyncio.run(run())


def test_the_scale_estate_answers_chains_as_long_as_todays(request, monkeypatch):
    cfg, _est, _sampler = request.getfixturevalue("estate")

    async def run():
        p = await _provider(cfg)
        urns = [r[0] for r in (await p._graph.ro_query(
            "MATCH (n) WHERE n.gxPc IS NOT NULL RETURN n.urn")).result_set]
        edges = [(a, b, "CONTAINS") for a, b in (await p._graph.ro_query(
            "MATCH (a)-[:CONTAINS]->(b) RETURN a.urn, b.urn")).result_set]
        stored = await _chains(p, urns, monkeypatch, maximal=True)
        today = await _chains(p, urns, monkeypatch, maximal=False)
        assert len(today) == len(urns)
        _assert_same(stored, today, _parents(edges))

    asyncio.run(run())
