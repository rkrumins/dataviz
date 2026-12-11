"""The board's helpers written whole by the keeper's backfill, against a live FalkorDB (R6.2).

A scratch key is written without the helpers, as a seed or a load writes one: nodes of three
labels, some holding stale helpers, some names not text; containment of two types (one spelled in
lower case), lineage, parallel copies, self-loops, a shared child and a cycle. Then
``backfill_key`` writes it whole in small windows, and every node's ``gxCc`` and ``gxPc`` must
equal a recount of its children and parents (each once, however many relationships join them),
each hold a generation and its name's words, and the stamp be ready, with the parent count's
index made, and the full-text index on the names' words (R6.6) — also:
- when it is stopped part-way and run again (it goes on from its cursor);
- when the projector's passes, keeping the helpers, write the key between its windows;
- when a pass that keeps none writes between them (it marks the stamp dirty: from the first id
  again);
- when a node is written behind the projector's back with no mark (the last check finds it).

And the hourly drift check (``check_key``): what a script changes behind the projector's back on a
trusted key, it finds, drawing its nodes by id; and the marks say whether they turned a stamp
readers trusted.

The words' full-text index, once built, finds a name by the start of each of its words exactly as
the word search's Cypher form does, with no stemming and with stop words (FalkorDB keeps none by
default, which the search depends on); the parent count's index still serves the roots after the
label's index is built again with it; and dropped, the next look makes it again.

Run:  RUN_FALKOR_LIVE=1 FALKORDB_HOST=localhost FALKORDB_PORT=6379 \\
      python -m pytest tests/integration/test_board_helpers_backfill_live.py -q
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import random
import time
import uuid

import pytest

from backend.app.services.versioning import helpers_keeper as hk
from backend.app.services.versioning import projection as P
from backend.app.services.versioning.falkor_indexes import words_indexes
from backend.app.services.versioning.board_helpers import (
    DOUBT_OTHER, HELPERS, MARK_DIRTY, STAMP_READ, Helpers, Stamp, turned,
)
from backend.common.derived_artifacts import HELPER_META_LABEL

pytestmark = [
    pytest.mark.skipif(
        os.getenv("RUN_FALKOR_LIVE") != "1",
        reason="Set RUN_FALKOR_LIVE=1 (with FalkorDB reachable) to run the helpers' backfill.",
    ),
]

SEED = int(os.getenv("HELPERS_BACKFILL_SEED") or random.randrange(1, 10**9))
CONTAINS, SCHEMA, FLOWS = "CONTAINS", "has_schema", "FLOWS_TO"
H = Helpers.of([CONTAINS, SCHEMA])
LABELS = ("Domain", "System", "Table")
NAMES = ("ledger_entries", "Orders", "customerAccounts", "HTTPLogs2", "dim_date", "x", "", "Café")
NODES = 1200
WIDTH = 500                       # the narrowest a window is: several windows on a small key


def _db():
    from falkordb.asyncio import FalkorDB

    return FalkorDB(host=os.getenv("FALKORDB_HOST", "localhost"),
                    port=int(os.getenv("FALKORDB_PORT", "6379")))


class _Spy:
    """The key, with each window's first id noted."""

    def __init__(self, g):
        self.g, self.name, self.windows = g, g.name, []

    async def query(self, cypher, params=None, timeout=None):
        if cypher.startswith("MATCH (n) WHERE ID(n) >= $lo"):
            self.windows.append(params["lo"])
        return await self.g.query(cypher, params, timeout=timeout)

    async def ro_query(self, cypher, params=None, timeout=None):
        return await self.g.ro_query(cypher, params, timeout=timeout)


async def _rows(g, cypher, params=None):
    return (await g.query(cypher, params or {})).result_set


async def _raw_key(g, rng):
    """A key written without the helpers. Returns the internal ids of its nodes."""
    for label in LABELS:
        rows = [{"u": f"urn:{label}:{i}", "d": rng.choice(NAMES)} for i in range(NODES // 3)]
        await _rows(g, f"UNWIND $rows AS r CREATE (:{label} {{urn: r.u, displayName: r.d}})",
                    {"rows": rows})
    ids = [r[0] for r in await _rows(g, "MATCH (n) RETURN id(n) ORDER BY id(n)")]
    # Stale helpers on some, a name that is not text on others: written right by the backfill.
    await _rows(g, "MATCH (n) WHERE id(n) % 7 = 0 SET n.gxCc = 99, n.gxPc = -1, n.gxAlt = 'stale'")
    await _rows(g, "MATCH (n) WHERE id(n) % 11 = 0 SET n.gxGen = 5")
    await _rows(g, "MATCH (n) WHERE id(n) % 13 = 0 SET n.displayName = 42")
    for rel in (CONTAINS, SCHEMA, FLOWS):
        pairs = [{"a": rng.choice(ids), "b": rng.choice(ids)} for _ in range(NODES // 2)]
        pairs += pairs[:5]                                          # parallel copies
        pairs += [{"a": i, "b": i} for i in rng.sample(ids, 3)]     # self-loops
        await _rows(g, f"UNWIND $p AS p MATCH (a), (b) WHERE id(a) = p.a AND id(b) = p.b "
                       f"CREATE (a)-[:{rel}]->(b)", {"p": pairs})
    a, b, c = rng.sample(ids, 3)                                    # a cycle
    await _rows(g, f"UNWIND $p AS p MATCH (x), (y) WHERE id(x) = p[0] AND id(y) = p[1] "
                   f"CREATE (x)-[:{CONTAINS}]->(y)", {"p": [[a, b], [b, c], [c, a]]})
    return ids


async def _check(g, helpers=H):
    """Every node's counts equal a recount; each holds a generation and its name's words; the
    stamp is ready for ``helpers``; the parent count's index is made."""
    t = helpers.types
    rows = await _rows(
        g, f"MATCH (n) WHERE NOT n:{HELPER_META_LABEL} "
           f"OPTIONAL MATCH (n)-[o]->(x) WHERE toUpper(type(o)) IN {t} "
           "WITH n, count(DISTINCT x) AS cc "
           f"OPTIONAL MATCH (y)-[i]->(n) WHERE toUpper(type(i)) IN {t} "
           "RETURN id(n), n.displayName, n.gxCc, n.gxPc, n.gxGen, n.gxAlt, cc, count(DISTINCT y)")
    assert rows, "an empty key proves nothing"
    for nid, name, gcc, gpc, gen, alt, cc, pc in rows:
        assert (gcc, gpc) == (cc, pc), (SEED, nid, gcc, gpc, cc, pc)
        assert isinstance(gen, int), (SEED, nid, gen)
        assert alt == hk.words_of(name), (SEED, nid, name, alt)
    stamp = Stamp.of_rows(await _rows(g, STAMP_READ))
    assert stamp is not None and stamp.trusts(helpers) and stamp.epoch, (SEED, stamp)
    indexed = await _rows(g, "CALL db.indexes()")
    words = words_indexes(indexed)
    for label in LABELS:
        assert any(label in map(str, row) and "gxPc" in str(row) for row in indexed), \
            (label, indexed)
        # The words' full-text index, with no stop words: made, never waited on.
        assert label in words and words[label][1], (label, indexed)


def _key():
    return _db().select_graph(f"gvt_helpers_bf_{uuid.uuid4().hex[:8]}")


def _run(body):
    async def go():
        g = _key()
        try:
            await body(g, random.Random(SEED))
        finally:
            await g.delete()
    asyncio.run(go())


def _hold(between):
    """A hold that runs ``between(n)`` before its ``n``-th step: what writes the key between two
    of the keeper's steps, outside them, as a pass holding the lock in between would."""
    steps = {"n": 0}

    @contextlib.asynccontextmanager
    async def hold():
        steps["n"] += 1
        await between(steps["n"])
        yield

    return hold


def test_a_key_written_without_them_is_written_whole():
    async def body(g, rng):
        await _raw_key(g, rng)
        spy = _Spy(g)
        assert await hk.backfill_key(spy, H, width=WIDTH) == "ready"
        assert spy.windows[:3] == [0, WIDTH, 2 * WIDTH]
        await _check(g)
        # Trusted now: a second run writes nothing.
        spy.windows.clear()
        assert await hk.backfill_key(spy, H, width=WIDTH) == "ready"
        assert spy.windows == []
    _run(body)


def test_stopped_part_way_it_goes_on_from_its_cursor():
    async def body(g, rng):
        await _raw_key(g, rng)
        spy = _Spy(g)

        async def stop_at_the_third(n):
            if n == 3:
                raise hk.Stop("stopping")

        with pytest.raises(hk.Stop):
            await hk.backfill_key(spy, H, hold=_hold(stop_at_the_third), width=WIDTH)
        assert spy.windows == [0, WIDTH]
        assert Stamp.of_rows(await _rows(g, STAMP_READ)).cursor == 2 * WIDTH
        spy.windows.clear()
        assert await hk.backfill_key(spy, H, width=WIDTH) == "ready"
        assert spy.windows[0] == 2 * WIDTH
        await _check(g)
    _run(body)


def test_passes_that_keep_the_helpers_may_write_between_its_windows():
    async def body(g, rng):
        ids = await _raw_key(g, rng)
        proj = P.FalkorProjector(lambda *a, **k: g)
        made = []

        async def a_pass(n):
            """Nodes made, containment made and deleted, a node deleted: through the projector's
            own statements, keeping the helpers, as a pass between two windows would."""
            HELPERS.set(H)
            eid = f"p{n}"
            made.append(eid)
            ups = [(eid, f"urn:p:{eid}", {"entityType": "Table", "displayName": "new_table"})]
            await proj._apply(g, ups, [], [], [], owned=True)
            parent = rng.choice(made)
            await proj._apply(g, [], [(f"r{n}", f"urn:p:{parent}", f"urn:p:{eid}",
                                       {"edgeType": CONTAINS}, "Table", "Table")], [], [],
                              owned=True)
            if len(made) > 3 and n % 2:
                gone = made.pop(0)
                await proj._apply(g, [], [], [(f"urn:p:{gone}", "Table")], [], owned=True)
            HELPERS.set(None)

        assert ids
        assert await hk.backfill_key(g, H, hold=_hold(a_pass), width=WIDTH) == "ready"
        await _check(g)
    _run(body)


def test_a_pass_that_keeps_none_marks_them_dirty_and_it_starts_again():
    async def body(g, rng):
        await _raw_key(g, rng)
        spy = _Spy(g)
        proj = P.FalkorProjector(lambda *a, **k: g)

        async def an_uncounted_pass(n):
            if n == 3:
                HELPERS.set(None)
                await _rows(g, MARK_DIRTY)                 # as _doubt_helpers, before it writes
                await proj._apply(g, [("u1", "urn:u1", {"entityType": "Table",
                                                       "displayName": "uncounted"})],
                                  [], [], [], owned=True)
                kids = await _rows(g, "MATCH (n:Table) WHERE n.urn <> 'urn:u1' "
                                      "RETURN n.urn LIMIT 3")
                await proj._apply(g, [], [(f"ur{i}", "urn:u1", u, {"edgeType": CONTAINS},
                                           "Table", "Table") for i, (u,) in enumerate(kids)],
                                  [], [], owned=True)

        assert await hk.backfill_key(spy, H, hold=_hold(an_uncounted_pass), width=WIDTH) \
            == "ready"
        assert spy.windows[:2] == [0, WIDTH] and spy.windows[2] == 0       # from the first id
        await _check(g)
    _run(body)


def test_a_node_written_behind_its_back_with_no_mark_is_found_and_it_starts_again():
    async def body(g, rng):
        ids = await _raw_key(g, rng)
        spy = _Spy(g)

        async def behind_its_back(n):
            """A script deletes a node the windows passed and makes one, which takes its id: below
            the cursor, with no counts, and nothing marked."""
            if n == 3:
                await _rows(g, "MATCH (n) WHERE id(n) = $i DETACH DELETE n", {"i": ids[3]})
                made = await _rows(g, "CREATE (n:Table {urn: 'urn:raw', displayName: "
                                      "'raw_table'}) RETURN id(n)")
                assert made[0][0] < 2 * WIDTH, "FalkorDB gives a new node a deleted node's id"

        assert await hk.backfill_key(spy, H, hold=_hold(behind_its_back), width=WIDTH) \
            == "ready"
        assert spy.windows.count(0) == 2
        await _check(g)
    _run(body)


def test_helpers_of_other_types_are_not_trusted_and_are_written_again():
    async def body(g, rng):
        await _raw_key(g, rng)
        assert await hk.backfill_key(g, H, width=WIDTH) == "ready"
        other = Helpers.of([CONTAINS])
        assert not Stamp.of_rows(await _rows(g, STAMP_READ)).trusts(other)
        assert await hk.backfill_key(g, other, width=WIDTH) == "ready"
        await _check(g, other)
    _run(body)


# --- The drift check (R6.2b) ------------------------------------------------------------------- #

EVERY = 10 * NODES                # a sample past the largest id: every node drawn


async def _trusted_key(g, rng):
    ids = await _raw_key(g, rng)
    assert await hk.backfill_key(g, H, width=WIDTH) == "ready"
    assert await hk.check_key(g, H, sample=EVERY) is None           # it holds up
    return ids


@pytest.mark.parametrize("change, found", [
    ("MATCH (a), (b) WHERE id(a) = $i AND id(b) = $j CREATE (a)-[:CONTAINS]->(b)", "a recount"),
    ("MATCH (a), (b) WHERE id(a) = $i AND id(b) = $j CREATE (a)-[:has_schema]->(b)", "a recount"),
    ("MATCH (n) WHERE id(n) = $i SET n.gxPc = n.gxPc + 1", "a recount"),
    ("MATCH (n) WHERE id(n) = $i SET n.gxGen = NULL", "holds no generation"),
    ("MATCH (n) WHERE id(n) = $i SET n.displayName = 'renamed_behind_its_back'",
     "holds other words than its name's"),
], ids=["a child", "a child of the other type", "a count", "a generation", "a name"])
def test_a_change_behind_the_projectors_back_is_drift(change, found):
    async def body(g, rng):
        ids = await _trusted_key(g, rng)
        await _rows(g, change, {"i": ids[10], "j": await _not_held_by(g, ids, ids[10])})
        drift = await hk.check_key(g, H, sample=EVERY)
        assert drift is not None and found in drift, (SEED, drift)
    _run(body)


async def _held_by(g, parent):
    return {r[0] for r in await _rows(g, f"MATCH (a)-[o]->(b) WHERE id(a) = $i AND "
                                         f"toUpper(type(o)) IN {H.types} RETURN id(b)",
                                      {"i": parent})}


async def _not_held_by(g, ids, parent):
    """A node that ``parent`` holds through no containment: joining them makes a child."""
    held = await _held_by(g, parent)
    return next(i for i in ids if i != parent and i not in held)


@pytest.mark.parametrize("rel", [CONTAINS, SCHEMA])
def test_a_second_relationship_to_a_child_behind_its_back_is_no_drift(rel):
    """Containment of either type to a node already held is no other child (a parallel copy, a
    second type): the counts hold."""
    async def body(g, rng):
        await _trusted_key(g, rng)
        parent, child = (await _rows(g, f"MATCH (a)-[o]->(b) WHERE toUpper(type(o)) IN {H.types} "
                                        "RETURN id(a), id(b) ORDER BY id(a), id(b) LIMIT 1"))[0]
        await _rows(g, f"MATCH (a), (b) WHERE id(a) = $i AND id(b) = $j CREATE (a)-[:{rel}]->(b)",
                    {"i": parent, "j": child})
        assert await hk.check_key(g, H, sample=EVERY) is None
    _run(body)


def test_lineage_behind_its_back_is_no_drift():
    async def body(g, rng):
        ids = await _trusted_key(g, rng)
        await _rows(g, f"MATCH (a), (b) WHERE id(a) = $i AND id(b) = $j CREATE (a)-[:{FLOWS}]->(b)",
                    {"i": ids[10], "j": ids[11]})
        assert await hk.check_key(g, H, sample=EVERY) is None
    _run(body)


def test_a_node_made_behind_its_back_is_drift_and_the_check_seeks_what_it_draws():
    async def body(g, rng):
        await _trusted_key(g, rng)
        await _rows(g, "CREATE (:Table {urn: 'urn:raw', displayName: 'raw_table'})")
        assert await hk.check_key(g, H, sample=0) == "1 node(s) hold none"
        plan = " | ".join(line.strip() for line in
                          (await g.explain(hk.drift_cypher(H), {"ids": [1, 2, 3]})).plan)
        assert "NodeByIdSeek" in plan and "All Node Scan" not in plan, plan
        plan = " | ".join(line.strip() for line in
                          (await g.explain(hk._UNKEPT, {"lo": 0, "hi": 10})).plan)
        assert "NodeByIdSeek" in plan and "All Node Scan" not in plan, plan
    _run(body)


def test_a_mark_says_whether_it_turned_a_stamp_readers_trusted():
    async def body(g, rng):
        assert await _rows(g, MARK_DIRTY) == []                     # no stamp: nothing marked
        await _trusted_key(g, rng)
        assert turned(await g.query(MARK_DIRTY))                    # trusted until then
        assert await _rows(g, MARK_DIRTY) == [[False]]              # already doubted
        assert Stamp.of_rows(await _rows(g, STAMP_READ)).dirty
        assert await hk.backfill_key(g, H, width=WIDTH) == "ready"
        # A pass keeping these helpers leaves their stamp; one keeping other ones doubts it.
        assert await _rows(g, DOUBT_OTHER, {"d": H.digest}) == []
        assert Stamp.of_rows(await _rows(g, STAMP_READ)).trusts(H)
        assert await _rows(g, DOUBT_OTHER, {"d": Helpers.of([CONTAINS]).digest}) == [[True]]
        assert not Stamp.of_rows(await _rows(g, STAMP_READ)).trusts(H)
    _run(body)


# --- The words' full-text index (R6.6) ---------------------------------------------------------- #

async def _built(g, wait_s=60.0):
    """Until every label's words' full-text index is built."""
    deadline = time.monotonic() + wait_s
    while True:
        words = words_indexes(await _rows(g, "CALL db.indexes()"))
        if all(words.get(label, (False,))[0] for label in LABELS):
            return
        assert time.monotonic() < deadline, ("the words' full-text index still building", words)
        await asyncio.sleep(0.2)


async def _found(g, label, query):
    """What the index finds, and what the word search's Cypher form finds: every query word starts
    a word of the name's words."""
    words = query.split()
    by_index = {r[0] for r in await _rows(
        g, "CALL db.idx.fulltext.queryNodes($l, $q) YIELD node RETURN id(node)",
        {"l": label, "q": " ".join(f"{w}*" for w in words)})}
    by_cypher = {r[0] for r in await _rows(
        g, f"MATCH (n:{label}) WHERE all(x IN $w WHERE (' ' + n.gxAlt) CONTAINS (' ' + x)) "
           "RETURN id(n)", {"w": words})}
    return by_index, by_cypher


def test_the_words_index_finds_word_starts_and_is_made_again_once_dropped():
    async def body(g, rng):
        await _raw_key(g, rng)
        await _rows(g, "CREATE (:Table {urn: 'urn:the', displayName: 'the_ledger_of_a_year'})")
        assert await hk.backfill_key(g, H, width=WIDTH) == "ready"
        await _check(g)
        await _built(g)
        for label in LABELS:
            for query in ("led", "entr", "ledger entries", "customer acc", "http", "dim d", "caf",
                          "orders", "x", "o", "the", "of", "a", "the ledger of a"):
                by_index, by_cypher = await _found(g, label, query)
                assert by_index == by_cypher, (SEED, label, query, by_index ^ by_cypher)
        by_index, _ = await _found(g, "Table", "the ledger of a year")
        assert by_index, "stop words kept out of the index: the word search would miss them"
        # No stemming: a word is not found by another form of it.
        assert await _rows(g, "CALL db.idx.fulltext.queryNodes('Table', 'entry') YIELD node "
                              "RETURN id(node)") == []
        # The label's index was built again with the words: the roots still come from it.
        for label in LABELS:
            plan = " | ".join((await g.explain(f"MATCH (n:{label}) WHERE n.gxPc = 0 "
                                               "RETURN count(n)")).plan)
            assert "Index Scan" in plan, plan
            seek = await _rows(g, f"MATCH (n:{label}) WHERE n.gxPc = 0 RETURN count(n)")
            scan = await _rows(g, f"MATCH (n:{label}) WHERE toInteger(n.gxPc) = 0 "
                                  "RETURN count(n)")
            assert seek == scan and seek[0][0] > 0, (label, seek, scan)
        # Dropped: the label's index is built again without the words while the old one serves
        # (both listed); once it is gone, the next look makes it again, in the same form (the
        # label keeps its settings while it keeps the parent count's index).
        await _rows(g, "CALL db.idx.fulltext.drop('Table')")
        deadline = time.monotonic() + 60
        while "Table" in words_indexes(await _rows(g, "CALL db.indexes()")):
            assert time.monotonic() < deadline, "the dropped index still listed"
            await asyncio.sleep(0.05)
        await hk._words_index(g, hk._free)
        await _check(g)
        await _built(g)
        by_index, by_cypher = await _found(g, "Table", "ledger entries")
        assert by_index and by_index == by_cypher
    _run(body)
