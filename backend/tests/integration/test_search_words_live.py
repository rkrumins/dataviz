"""A search by words (``match='fulltext'``, R6.6) answered by the uncapped engine, live.

A scratch key holds names written every way a name is: ``snake_case``, camelCase, dotted,
slashed, with digits, accents and punctuation, one-letter words, a word twice, a name that isn't
text and none at all, a word holding a character past U+FFFF — under three domains, one small
enough to walk, and a few entities of two types. The keeper's backfill writes its helpers, and each
type's words index is built. Then every answer is the Python reference's (``predicate_eval``),
walked page by page to its end through sessions that hold fewer rows than it has, its count exact:
- in ranges, under a few roots (clamped), and in a small walk;
- word starts of one or two letters too;
- under a NOT, where a name with no words matches;
- by relevance, in the order of the tiers ``_score_hit`` scores;
- its count, the search's;
- on a key whose helpers aren't trusted: each word anywhere in the name, and a note says so.

No statement asks a type's full-text index, built though it is: it can leave names out without
saying so (``docs/search-engine/S0_FINDINGS.md`` §18). Every statement sent is watched.

Run:  RUN_FALKOR_LIVE=1 FALKORDB_HOST=localhost FALKORDB_PORT=6379 \\
      python -m pytest tests/integration/test_search_words_live.py -q
"""
from __future__ import annotations

import asyncio
import os
import random
import time
import uuid

import pytest

from backend.app.providers.falkordb_search import engine as engine_mod
from backend.app.providers.falkordb_search import plan as plan_mod
from backend.app.services.deep_search import SearchRunContext, get_deep_search_settings
from backend.app.services.versioning import helpers_keeper as hk
from backend.app.services.versioning.board_helpers import Helpers
from backend.app.services.versioning.falkor_indexes import words_indexes
from backend.common.models.search import SearchQuery
from backend.common.predicate_eval import matches

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_FALKOR_LIVE") != "1",
    reason="Set RUN_FALKOR_LIVE=1 (with FalkorDB reachable) to run a search by words.")

HOST, PORT = os.getenv("FALKORDB_HOST", "localhost"), int(os.getenv("FALKORDB_PORT", "6379"))
SEED = int(os.getenv("SEARCH_WORDS_SEED") or random.randrange(1, 10**9))
NAMES = ("ledger_entries", "LedgerEntries", "general.ledger", "ledger/2024/q1", "v2_ledger",
         "Café Orders", "x", "a b c", "HTTPServerLogs", "order_items", "OrderItems", "dim_date",
         "Ledger-Entry", "ledgers", "myledger", "", None, 42, "entries ledger", "ünïcode_ledger",
         "the_ledger_of_a_year", "İSTANBUL_x", "Straße_Data", "a1b2", "ORDERS", "order's ledger",
         "émigré.data", "x_x_x", "ledger ledger entries", "\U00020bb7野家_orders")
RARE = "zebra_crossing"
SMALL, BIG, COLUMNS, BOTH = 300, 1_650, 400, 6     # tables per domain; columns; of two types
WIDTH = 1_000                                       # the engine's narrowest unit
PAGE = 200                                          # a session holds one page: many sessions


def _db():
    from falkordb.asyncio import FalkorDB

    return FalkorDB(host=HOST, port=PORT)


async def _rows(g, cypher, params=None):
    return (await g.query(cypher, params or {})).result_set


async def _seed(name):
    rng = random.Random(SEED)
    g = _db().select_graph(name)
    for label in ("Domain", "Table", "Column"):
        await _rows(g, f"CREATE INDEX FOR (n:{label}) ON (n.urn)")
    domains = {"urn:d:small": ("small domain", SMALL), "urn:d:big1": ("big domain one", BIG),
               "urn:d:big2": ("big_domain_two", BIG)}
    await _rows(g, "UNWIND $d AS d CREATE (:Domain {urn: d.u, displayName: d.n})",
                {"d": [{"u": u, "n": n} for u, (n, _) in domains.items()]})
    tables = [{"u": f"{d}:t{i}", "d": rng.choice(NAMES), "p": d}
              for d, (_, count) in domains.items() for i in range(count)]
    for t in rng.sample(tables[:SMALL], 4) + rng.sample(tables[SMALL:], 4):
        t["d"] = RARE
    await _rows(g, "UNWIND $rows AS r MATCH (d:Domain {urn: r.p}) "
                   "CREATE (d)-[:CONTAINS]->(t:Table {urn: r.u}) SET t.displayName = r.d",
                {"rows": tables})
    columns = [{"u": f"urn:c:{i}", "d": rng.choice(NAMES), "p": rng.choice(tables)["u"]}
               for i in range(COLUMNS)]
    await _rows(g, "UNWIND $rows AS r MATCH (t:Table {urn: r.p}) "
                   "CREATE (t)-[:CONTAINS]->(c:Column {urn: r.u}) SET c.displayName = r.d",
                {"rows": columns})
    both = [{"u": f"urn:both:{i}", "d": rng.choice(NAMES)} for i in range(BOTH)]
    await _rows(g, "UNWIND $rows AS r MATCH (d:Domain {urn: 'urn:d:big1'}) "
                   "CREATE (d)-[:CONTAINS]->(b:Table:Column {urn: r.u}) SET b.displayName = r.d",
                {"rows": both})
    assert await hk.backfill_key(g, Helpers.of(["CONTAINS"]), width=WIDTH) == "ready"
    deadline = time.monotonic() + 60
    while True:
        built = words_indexes(await _rows(g, "CALL db.indexes()"))
        if all(built.get(label, (False,))[0] for label in ("Domain", "Table", "Column")):
            return
        assert time.monotonic() < deadline, ("the words' full-text index still building", built)
        await asyncio.sleep(0.2)


@pytest.fixture(scope="module")
def key():
    name = f"gvt_words_{uuid.uuid4().hex[:8]}"
    try:
        asyncio.run(_seed(name))
        yield name
    finally:
        asyncio.run(_db().select_graph(name).delete())


@pytest.fixture(autouse=True)
def settings(monkeypatch):
    monkeypatch.setenv("DEEP_SEARCH_CHUNK_WIDTH", str(WIDTH))
    monkeypatch.setenv("DEEP_SEARCH_SESSION_ROWS", "50")
    get_deep_search_settings.cache_clear()
    yield
    get_deep_search_settings.cache_clear()


@pytest.fixture(autouse=True)
def asked(monkeypatch):
    """Every statement sent to FalkorDB while a test runs. None asks a type's full-text index,
    and the search's own statements were seen (each tests a word: ``_wq``)."""
    from falkordb.asyncio.graph import AsyncGraph

    seen = []
    for name in ("query", "ro_query"):
        def spy(self, q, *args, _real=getattr(AsyncGraph, name), **kwargs):
            seen.append(q)
            return _real(self, q, *args, **kwargs)
        monkeypatch.setattr(AsyncGraph, name, spy)
    yield seen
    index = [s for s in seen if "db.idx.fulltext" in s]
    assert not index, (SEED, index[:1])
    assert any("_wq" in s for s in seen), "the search's statements weren't seen"


@pytest.fixture
def plans(monkeypatch):
    """Each plan the engine makes."""
    seen = []
    real = engine_mod.make_plan

    async def spy(*args, **kwargs):
        plan = await real(*args, **kwargs)
        seen.append(plan)
        return plan
    monkeypatch.setattr(engine_mod, "make_plan", spy)
    return seen


def _run(key, body):
    async def go():
        from backend.app.providers.falkordb_provider import FalkorDBProvider

        p = FalkorDBProvider(host=HOST, port=PORT, graph_name=key, auth_enabled=False)
        p.set_containment_edge_types(["CONTAINS"], from_ontology=True)
        await p._ensure_connected()
        try:
            await body(p, await _estate(p))
        finally:
            await p.close()
    asyncio.run(go())


class _Estate:
    def __init__(self, nodes, under):
        self.nodes, self.under = nodes, under

    def want(self, predicate, within=None, words_by="words"):
        """What the reference finds: by words, or by Contains."""
        p = _query(predicate).predicate
        return {u for u, name in self.nodes if (within is None or u in self.under[within])
                and matches({"displayName": name}, p, words_by=words_by)}

    def shown(self, urns):
        """Those a page can show: of a name that isn't text the provider builds no entity (as
        before), so a search finds and counts it, but its page leaves it out."""
        names = dict(self.nodes)
        return {u for u in urns if names[u] is None or isinstance(names[u], str)}


async def _estate(p) -> _Estate:
    g = p._graph
    nodes = [(r[0], r[1]) for r in await _rows(
        g, "MATCH (n) WHERE n.urn IS NOT NULL RETURN n.urn, n.displayName")]
    under = {}
    for root in ("urn:d:small", "urn:d:big1"):
        under[root] = {r[0] for r in await _rows(
            g, "MATCH (:Domain {urn: $u})-[:CONTAINS*0..12]->(n) RETURN DISTINCT n.urn",
            {"u": root})}
    return _Estate(nodes, under)


def _words(value):
    return {"kind": "text", "target": "name", "match": "fulltext", "value": value}


def _query(predicate, scope=None, **options):
    return SearchQuery.model_validate({
        "predicate": predicate, "scope": {"viewId": "v", **(scope or {"scopeMode": "data_source"})},
        "options": {"results": "hits", "pageSize": PAGE, **options}})


async def _walk(p, predicate, scope=None, **options):
    """Every page of a search to its end: the hits' urns and scores in order, and its last page."""
    q = _query(predicate, scope, **options)
    context = SearchRunContext(data_version=uuid.uuid4().hex)
    urns, scores, cursor = [], [], None
    for _ in range(100):
        asked = q if cursor is None else q.model_copy(
            update={"options": q.options.model_copy(update={"cursor": cursor})})
        page = await engine_mod.execute_session_search(p, asked, context=context)
        urns += [h.node.urn for h in page.hits or ()]
        scores += [h.score for h in page.hits or ()]
        if not page.cursor:
            assert len(urns) == len(set(urns)), ("an entity on two pages", SEED, predicate)
            return urns, scores, page
        cursor = page.cursor
    raise AssertionError(("more than 100 pages", SEED, predicate))


def _kinds(plans):
    return {u.kind for plan in plans for u in plan.units}


def _notes(page):
    return page.scope_diagnostics.notes if page.scope_diagnostics else []


EXACT = ("ledger", "led", "ledger entries", "entr", "dim date", "caf", "ünï", "2024",
         "http server", "orders", "zzz", "LEDGER", "the ledger year", "émig", "straß", "stanb",
         "zebra", "order items", "domain", "\U00020bb7野",
         # Starts of one or two letters, which a type's index can't count.
         "l", "le", "x", "a b", "q1", "a1", "le ent", "the ledger of")


def test_each_answer_is_the_references_page_by_page(key, plans):
    async def body(p, estate):
        for value in EXACT:
            urns, _, last = await _walk(p, _words(value))
            want = estate.want(_words(value))
            assert set(urns) == want, (SEED, value, sorted(set(urns) ^ want)[:8])
            assert (last.count_status, last.total_count) == ("exact", len(want)), (SEED, value)
        assert estate.want(_words("\U00020bb7野")), "the name past U+FFFF wasn't seeded"
        assert _kinds(plans) == {"range"}
    _run(key, body)


def test_under_a_few_roots_and_inside_a_small_walk(key, plans):
    async def body(p, estate):
        big = {"scopeMode": "view", "rootUrns": ["urn:d:big1"]}
        for value in ("ledger", "dim date", "zebra", "orders"):
            urns, _, _ = await _walk(p, _words(value), big)
            assert set(urns) == estate.want(_words(value), "urn:d:big1"), (SEED, value)
        assert all(plan.clamps for plan in plans) and "walk" not in _kinds(plans)

        small = {"scopeMode": "view", "rootUrns": ["urn:d:small"]}
        plans.clear()
        urns, _, _ = await _walk(p, _words("zebra crossing"), small)
        assert set(urns) == estate.want(_words("zebra crossing"), "urn:d:small") and urns
        for value in ("ledger", "le"):
            urns, _, _ = await _walk(p, _words(value), small)
            assert set(urns) == estate.want(_words(value), "urn:d:small"), (SEED, value)
        assert _kinds(plans) == {"walk"}
    _run(key, body)


def test_under_a_not_a_name_with_no_words_matches(key):
    async def body(p, estate):
        for predicate in (
                {"kind": "group", "op": "not", "children": [_words("ledger")]},
                {"kind": "group", "op": "and", "children": [
                    _words("ledger"), {"kind": "group", "op": "not",
                                       "children": [_words("entries")]}]},
                {"kind": "group", "op": "or", "children": [_words("dim"), _words("orders")]}):
            urns, _, last = await _walk(p, predicate)
            want = estate.want(predicate)
            assert set(urns) == estate.shown(want), (SEED, predicate,
                                                     sorted(set(urns) ^ estate.shown(want))[:8])
            assert last.total_count == len(want), (SEED, predicate, last.total_count, len(want))
    _run(key, body)


def test_by_relevance_in_the_order_its_tiers_score(key):
    async def body(p, estate):
        for value in ("ledger entries", "ledger", "order", "dim d"):
            urns, scores, _ = await _walk(p, _words(value), sort="relevance")
            assert set(urns) == estate.want(_words(value)), (SEED, value)
            assert scores == sorted(scores, reverse=True), (SEED, value, scores[:20])
        _, scores, _ = await _walk(p, _words("ledger entries"), sort="relevance")
        assert scores[0] == 100.0
    _run(key, body)


def test_its_count_is_the_searches(key):
    async def body(p, estate):
        for value in ("ledger", "dim date", "le"):
            q = _query(_words(value), waitMs=30_000)
            answer = await engine_mod.execute_count_session(
                p, q, context=SearchRunContext(data_version=uuid.uuid4().hex))
            assert answer["status"] == "complete", answer
            want = len(estate.want(_words(value)))
            assert (answer["count"], answer["lowerBound"]) == (want, False), (SEED, value, answer)
    _run(key, body)


def test_where_the_helpers_arent_trusted_each_word_anywhere_in_the_name(key, monkeypatch):
    monkeypatch.setenv("GRAPH_HELPERS_READS", "0")

    async def body(p, estate):
        for value in ("edger", "ledger ent", "rder"):
            urns, _, last = await _walk(p, _words(value))
            want = estate.want(_words(value), words_by="contains")
            assert set(urns) == want, (SEED, value, sorted(set(urns) ^ want)[:8])
            assert plan_mod.WORDS_BY_CONTAINS_NOTE in _notes(last)
    _run(key, body)
