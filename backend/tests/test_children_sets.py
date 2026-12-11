"""A big container's children, listed from a sorted set on the cache Redis (R6.5,
``falkordb_children_sets``): its pages are the store's pages, by offset and by cursor, once the set
is built (in the background, after a read the store answers); a set of another generation, of a
container a set can't list, or that a child no longer matches, is read past to the store; the
cache's failures read the store and leave the cache alone a while; builds hold a lock, write a set
whole, and write nothing when the container moved meanwhile.

The graph is a stand-in (each read answers from :class:`Store`, as FalkorDB would: the store's page
in ``ORDER BY displayName, urn``, which for names of their own is Python's order of code points);
the cache is fakeredis, which compares members as Redis does, byte by byte."""
import asyncio
import random
from types import SimpleNamespace

import fakeredis
import pytest

from backend.app.providers import falkordb_children_sets as kids
from backend.app.providers.falkordb_provider import FalkorDBProvider
from backend.app.services.versioning.board_helpers import HELPERS_VERSION, Helpers
from backend.common.adapters.timeout_redis import TimeoutRedis

@pytest.fixture(autouse=True)
def _deadlines_no_runner_misses(monkeypatch):
    """The cache's deadlines (``READ_S`` 0.25 s, ``WRITE_S`` 2 s) bound a real Redis. A runner paused
    for longer (a busy CI machine, the garbage collector) runs fakeredis past them, and a test then
    sees the cache given up instead of what it tests: no build, the store answering. Each test here
    gets deadlines no pause reaches; the deadline's own test sets its own."""
    monkeypatch.setattr(kids, "READ_S", 30.0)
    monkeypatch.setattr(kids, "WRITE_S", 30.0)


H = Helpers.of(["CONTAINS"])
TRUSTED = [HELPERS_VERSION, H.digest, True, False, None, "e1"]
#: Names whose order the cache must keep as the store does: capitals first, digits one by one,
#: accents, Greek, CJK, a character past U+FFFF against one above U+E000.
WORDS = ["Account", "account", "ACCOUNT", "Billing 12", "Billing 3", "ledger_2", "ledger_10", "Éclair",
         "eclair", "Ωmega", "αlpha", "中文", "日本", "x\ue000", "x\U0001f600", "x", "z~", "z-", "Z"]


class Store:
    """Container ``p`` and its children (``urn -> {name, label, held}``, ``held`` the containment
    relationships joining them), at generation ``gen``."""

    def __init__(self, n=3000, seed=1):
        rnd = random.Random(seed)
        self.kids = {}
        for i in range(n):
            urn = f"urn:t:{rnd.randrange(10**9):09d}:{i}"
            self.kids[urn] = {"name": f"{rnd.choice(WORDS)} {rnd.randrange(40)}" if i % 7 else rnd.choice(WORDS),
                              "label": "Table", "held": 1}
        self.gen = 7
        self.stamp = [TRUSTED]
        self.count = None            # the stored child count, when it should differ from the truth
        self.on_build = None         # runs as a build reads the children

    def order(self):
        """``ORDER BY displayName, urn``: names of their own in code point order, then the rest."""
        def key(u):
            name = self.kids[u]["name"]
            return (0, name, u) if isinstance(name, str) else (1, str(name), u)
        return sorted(self.kids, key=key)

    def row(self, urn):
        k = self.kids[urn]
        return {"urn": urn, "displayName": k["name"]}, 0, "p", "CONTAINS", {}

    def live(self, params):
        """The store's page: past the cursor or from the offset, ``lim`` rows, a row per relationship."""
        order = self.order()
        if "cursorName" in params:
            name, urn = params["cursorName"], params.get("cursorUrn")
            def past(u):
                own = self.kids[u]["name"]
                if not isinstance(own, str):
                    return False                 # a null never passes the store's comparison
                return (own, u) > (name, urn) if urn else own > name
            order = [u for u in order if past(u)]
        else:
            order = order[params["skip"]:]
        rows = []
        for u in order:
            rows += [list(self.row(u))] * self.kids[u]["held"]
        return rows[:params["lim"]]


def _provider(store, redis=None):
    """A provider over ``store`` and the cache ``redis`` (none: no cache Redis). ``p.ops`` lists
    each statement it sent, by op."""
    p = FalkorDBProvider(host="x", graph_name="g")
    p._redis = redis
    p.set_containment_edge_types(["CONTAINS"], from_ontology=True)
    p.ops = []

    async def _ro(cypher, params=None, timeout=None, op=None):
        p.ops.append(op)
        params = params or {}
        await asyncio.sleep(0)
        if op == "helpers.stamp":
            rows = list(store.stamp)
        elif op == "children.set.gen":
            rows = [[store.gen, len(store.kids) if store.count is None else store.count]] \
                if params["parent"] == "p" else []
        elif op == "children.set.build":
            if store.on_build is not None:
                store.on_build()
            rows = [[[[u, k["name"], [k["label"]] if isinstance(k["label"], str) else k["label"], k["held"]]
                      for u, k in store.kids.items()]]]
        elif op == "children.set.page":
            rows = []
            for u in params["urns"]:
                if u in store.kids and f":{store.kids[u]['label']} " in cypher:
                    rows += [list(store.row(u)) + [u, store.kids[u]["name"]]] * store.kids[u]["held"]
        elif op == "children.page":
            rows = store.live(params)
        else:
            rows = []
        return SimpleNamespace(result_set=rows)

    async def _rebuilt(name):
        return False

    async def _no_drift():
        return False

    async def _connected():
        return None

    async def _label(urn):
        return "Folder"

    p._ro_query = _ro
    p._rebuild_watch = SimpleNamespace(rebuilt=_rebuilt)
    p._id_tables_drifted = _no_drift
    p._ensure_connected = _connected
    p._get_cached_label = _label
    return p


def _cache():
    return TimeoutRedis(fakeredis.aioredis.FakeRedis(decode_responses=True), timeout=3.0)


async def _page(p, **kw):
    kw.setdefault("limit", 100)
    return await p.get_children_with_edges("p", edge_types=["CONTAINS"], include_lineage_edges=False, **kw)


def _same(a, b):
    """Two pages are the same page: their children and all a reader goes on from."""
    def facts(r):
        return ([(c.urn, c.display_name, c.child_count) for c in r.children],
                [(e.source_urn, e.target_urn, e.edge_type) for e in r.containment_edges],
                r.total_children, r.has_more, r.next_cursor, r.next_offset)
    assert facts(a) == facts(b)


async def _built(p):
    """Reads once (the store answers and a build starts) and waits for the build."""
    await _page(p)
    await p._children_sets().settle()


def _key(p):
    return kids.set_key(p._cache_ns, "e1", "p")


# --- The pages ------------------------------------------------------------------------------- #

def test_a_big_containers_pages_come_from_its_set_and_are_the_stores_pages():
    async def run():
        store = Store()
        p, live = _provider(store, _cache()), _provider(store)
        first = await _page(p)
        assert "children.page" in p.ops                  # the store answered, and a build began
        await p._children_sets().settle()
        assert "children.set.build" in p.ops
        _same(first, await _page(live))
        for offset in (0, 100, 1499, 2900, 2999, 3000, 4000):
            for limit in (1, 100, 250):
                p.ops.clear()
                got = await _page(p, offset=offset, limit=limit)
                assert "children.page" not in p.ops, (offset, limit)
                _same(got, await _page(live, offset=offset, limit=limit))

    asyncio.run(run())


def test_a_cursor_walks_every_child_once_in_the_stores_order():
    async def run():
        store = Store(n=2500, seed=3)
        p, live = _provider(store, _cache()), _provider(store)
        await _built(p)
        listed, cursor = [], None
        p.ops.clear()
        while True:
            got = await _page(p, cursor=cursor, limit=97)
            _same(got, await _page(live, cursor=cursor, limit=97))
            listed += [c.urn for c in got.children]
            if not got.has_more:
                break
            cursor = got.next_cursor
        assert listed == store.order()
        assert "children.page" not in p.ops

    asyncio.run(run())


def test_a_cursor_from_before_the_urn_joined_it_reads_past_every_child_of_its_name():
    async def run():
        store = Store(n=2200, seed=4)
        p, live = _provider(store, _cache()), _provider(store)
        await _built(p)
        for name in ("Billing 3 7", "Account", "x\U0001f600 3", "a", "zzz"):
            p.ops.clear()
            got = await _page(p, cursor=name, limit=50)
            assert "children.page" not in p.ops
            _same(got, await _page(live, cursor=name, limit=50))

    asyncio.run(run())


# --- Old sets, and containers a set can't list ------------------------------------------------ #

def test_a_moved_generation_reads_the_store_and_builds_the_set_again():
    async def run():
        store = Store(n=2100)
        p, live = _provider(store, _cache()), _provider(store)
        await _built(p)
        renamed = store.order()[5]
        store.kids[renamed]["name"] = "\U00020000 last"   # past every BMP character: last
        store.gen += 1                       # as the projector moves it with the rename
        p.ops.clear()
        got = await _page(p, offset=2000)
        assert "children.page" in p.ops
        _same(got, await _page(live, offset=2000))
        await p._children_sets().settle()
        assert "children.set.build" in p.ops
        p.ops.clear()
        got = await _page(p, offset=2000)
        assert "children.page" not in p.ops
        _same(got, await _page(live, offset=2000))
        assert got.children[-1].urn == renamed

    asyncio.run(run())


def _no_name(s, u):
    s.kids[u]["name"] = None


def _empty_name(s, u):
    s.kids[u]["name"] = ""


def _not_text(s, u):
    s.kids[u]["name"] = 12


def _nul(s, u):
    s.kids[u]["name"] = "a\x00b"


def _held_twice(s, u):
    s.kids[u]["held"] = 2


def _two_labels(s, u):
    s.kids[u]["label"] = ["Table", "View"]


@pytest.mark.parametrize("why", [_no_name, _empty_name, _not_text, _nul, _held_twice, _two_labels])
def test_a_container_a_set_cant_list_as_the_store_pages_it_is_read_from_the_store(why):
    async def run():
        store = Store(n=2100)
        why(store, store.order()[10])
        p = _provider(store, _cache())
        await _built(p)
        head = await p._children_sets().redis.zrange(_key(p), 0, -1)
        assert head == [kids.Header(gen="7", covered=False, parent="p").member()]   # marked, nothing listed
        p.ops.clear()
        await _page(p, offset=1000)
        assert "children.page" in p.ops and "children.set.build" not in p.ops    # until it moves

    asyncio.run(run())


def test_a_container_that_moves_while_its_set_is_built_gets_none():
    async def run():
        store = Store(n=2100)

        def _moved():
            store.gen += 1

        store.on_build = _moved
        p = _provider(store, _cache())
        await _built(p)
        assert await p._children_sets().redis.exists(_key(p)) == 0
        assert [k for k in await p._children_sets().redis.keys("*") if ":tmp:" in k] == []

    asyncio.run(run())


@pytest.mark.parametrize("how", ["moving", "failing"])
def test_a_container_being_written_is_not_read_whole_again_for_a_while(how):
    """A build that finds its container moving, or fails, keeps the lock a while: the reads
    meanwhile are the store's and start no build; once the pause is over, one does."""
    async def run():
        store = Store(n=2100)

        def _moved():
            store.gen += 1

        def _failed():
            raise RuntimeError("the read timed out")

        store.on_build = _moved if how == "moving" else _failed
        redis = _cache()
        p = _provider(store, redis)
        await _built(p)
        lock = f"{_key(p)}:build"
        assert 0 < await redis.pttl(lock) <= kids.PAUSE_AFTER_MS
        p.ops.clear()
        await _built(p)
        assert "children.page" in p.ops and "children.set.build" not in p.ops
        store.on_build = None
        await redis.delete(lock)                     # the pause over
        p.ops.clear()
        await _built(p)
        assert "children.set.build" in p.ops and await redis.exists(_key(p)) == 1

    asyncio.run(run())


@pytest.mark.parametrize("change", ["gone", "renamed", "relabelled", "held twice"])
def test_a_child_no_longer_held_as_the_set_says_reads_the_store(change):
    """A write the projector did not make (its generation unmoved): the page that lists the child
    finds it changed, and the store answers."""
    async def run():
        store = Store(n=2100)
        p, live = _provider(store, _cache()), _provider(store)
        await _built(p)
        u = store.order()[1200]
        if change == "gone":
            del store.kids[u]
        elif change == "renamed":
            store.kids[u]["name"] = "renamed behind the projector"
        elif change == "relabelled":
            store.kids[u]["label"] = "View"
        else:
            store.kids[u]["held"] = 2
        p.ops.clear()
        got = await _page(p, offset=1150)
        assert "children.page" in p.ops
        _same(got, await _page(live, offset=1150))

    asyncio.run(run())


@pytest.mark.parametrize("why, kw", [
    ("descending", {"sort_direction": "desc"}),
    ("searched", {"search_query": "bill"}),
    ("by another property", {"sort_property": "urn"}),
    ("a small container", {"n": 2048}),
    ("a container past the limit", {"count": kids.SET_MAX_CHILDREN + 1}),
    ("helpers doubted", {"stamp": [[HELPERS_VERSION, H.digest, True, True, None, "e1"]]}),
    ("no epoch", {"stamp": [[HELPERS_VERSION, H.digest, True, False, None, None]]}),
])
def test_reads_a_set_cant_serve_never_ask_the_cache(why, kw):
    async def run():
        store = Store(n=kw.pop("n", 2100))
        store.count = kw.pop("count", None)
        store.stamp = kw.pop("stamp", store.stamp)
        redis = _Counted(_cache())
        p, live = _provider(store, redis), _provider(store)
        got = await _page(p, **kw)
        asked = redis.asked
        assert asked == [] and "children.set.build" not in p.ops
        _same(got, await _page(live, **kw))

    asyncio.run(run())


# --- The cache ---------------------------------------------------------------------------------- #

class _Counted:
    """A cache that counts what it is asked."""

    def __init__(self, inner):
        self.inner, self.asked = inner, []

    def __getattr__(self, name):
        self.asked.append(name)
        return getattr(self.inner, name)


class _Broken:
    """A cache whose every call fails."""

    def __init__(self):
        self.calls = 0

    def pipeline(self, *a, **k):
        self.calls += 1
        raise ConnectionError("the cache is down")


class _Slow:
    """A cache whose every read answers ``delay`` seconds late (no set, when it answers);
    ``answered`` counts the reads that were waited for."""

    def __init__(self, delay):
        self.delay, self.calls, self.answered = delay, 0, 0

    def pipeline(self, *a, **k):
        self.calls += 1
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def zrange(self, *a, **k):
        pass

    def zrangebylex(self, *a, **k):
        pass

    async def execute(self):
        await asyncio.sleep(self.delay)
        self.answered += 1
        return [[], []]


def test_a_failing_cache_reads_the_store_and_is_left_alone_a_while(monkeypatch):
    async def run():
        store = Store(n=2100)
        broken = _Broken()
        p, live = _provider(store, broken), _provider(store)
        _same(await _page(p, offset=500), await _page(live, offset=500))
        assert broken.calls == 1
        await _page(p, offset=600)
        assert broken.calls == 1                         # left alone
        later = kids.time.monotonic() + kids.DOWN_FOR_S + 1
        monkeypatch.setattr(kids, "time", SimpleNamespace(monotonic=lambda: later))
        await _page(p, offset=700)
        assert broken.calls == 2

    asyncio.run(run())


def test_a_cache_slower_than_its_deadline_reads_the_store_and_is_left_alone_a_while(monkeypatch):
    monkeypatch.setattr(kids, "READ_S", 0.05)

    async def run():
        store = Store(n=2100)
        slow = _Slow(delay=0.5)
        p, live = _provider(store, slow), _provider(store)
        _same(await _page(p, offset=500), await _page(live, offset=500))
        assert slow.calls == 1 and slow.answered == 0         # given up at the deadline
        assert "children.page" in p.ops
        await p._children_sets().settle()
        assert "children.set.build" not in p.ops          # given up: no build starts
        await _page(p, offset=600)
        assert slow.calls == 1                            # left alone

    asyncio.run(run())


def test_without_a_cache_redis_the_store_answers():
    async def run():
        store = Store(n=2100)
        p = _provider(store, None)
        await _page(p, offset=10)
        assert "children.page" in p.ops and "children.set.gen" not in p.ops

    asyncio.run(run())


def test_a_set_is_written_whole_and_lives_an_hour():
    async def run():
        store = Store(n=2100)
        p = _provider(store, _cache())
        await _built(p)
        redis = p._children_sets().redis
        assert await redis.zcard(_key(p)) == 2101
        assert kids.SET_TTL_S - 5 <= await redis.ttl(_key(p)) <= kids.SET_TTL_S
        assert [k for k in await redis.keys("*") if ":tmp:" in k or k.endswith(":build")] == []

    asyncio.run(run())


def test_a_build_another_process_holds_is_not_run_twice():
    async def run():
        store = Store(n=2100)
        redis = _cache()
        p, q = _provider(store, redis), _provider(store, redis)
        await redis.set(f"{_key(p)}:build", "theirs", px=60000)
        await _built(q)
        assert "children.set.build" not in q.ops and await redis.exists(_key(p)) == 0
        await redis.delete(f"{_key(p)}:build")
        await _built(p)
        assert "children.set.build" in p.ops and await redis.exists(_key(p)) == 1

    asyncio.run(run())


def test_builds_run_one_per_container_and_a_few_at_once():
    async def run():
        sets = kids.ChildrenSets(redis=None)
        gate, ran = asyncio.Event(), []

        def _build(name):
            async def _go():
                ran.append(name)
                await gate.wait()
            return _go

        assert sets.start_build("a", _build("a")) is True
        assert sets.start_build("a", _build("a again")) is False      # its own is running
        assert sets.start_build("b", _build("b")) is True
        assert sets.start_build("c", _build("c")) is False            # BUILDS_AT_ONCE
        await asyncio.sleep(0)
        gate.set()
        await sets.settle()
        assert ran == ["a", "b"] and sets.start_build("a", _build("a later")) is True
        await sets.settle()

    asyncio.run(run())


# --- Members and bounds ------------------------------------------------------------------------ #

def test_members_list_only_children_a_set_can_page_as_the_store_does():
    assert kids.members_of([["u:1", "b", ["T"], 1], ["u:2", "a", ["T"], 1]]) == ["b\x00u:1\x00T", "a\x00u:2\x00T"]
    for bad in ([["u:1", None, ["T"], 1]], [["u:1", "", ["T"], 1]], [["u:1", 3, ["T"], 1]],
                [["u:1", "a\x00", ["T"], 1]], [["u:1", "a", ["T"], 2]], [["u:1", "a", ["T", "V"], 1]],
                [["u:1", "a", [], 1]], [["u:1", "a", ["T"], 1], ["u:1", "b", ["T"], 1]], [[None, "a", ["T"], 1]],
                [["u:\x00", "a", ["T"], 1]], [["u:1", "a"]], [["u:1", "a", ["my-label"], 1]]):
        assert kids.members_of(bad) is None, bad
    assert kids.members_of([]) == []


def test_the_header_sorts_first_and_reads_back():
    h = kids.Header(gen="123", covered=True, parent="urn:with|bars")
    assert kids.Header.parse(h.member()) == h
    assert h.member() < "\x01" and h.member() < " "
    assert kids.Header.parse("a\x00u\x00T") is None and kids.Header.parse(None) is None
    assert kids.Header.parse("\x00v0|1|1|p") is None
    assert kids.gen_text(5) == "5" and kids.gen_text(5.0) == "5" and kids.gen_text(None) is None
    assert kids.gen_text(True) is None


ENDS = ["", " 1", " 10", "\x01", "~"]


def test_a_cursors_bound_reads_past_it_exactly_as_the_store_does():
    """Against Redis's own order: for any cursor, the members past its bound are the children whose
    (name, urn) the store would list after it."""
    async def run():
        rnd = random.Random(9)
        redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        pairs = {(rnd.choice(WORDS) + rnd.choice(ENDS), f"u:{rnd.randrange(60)}") for _ in range(400)}
        await redis.zadd("k", {f"{n}\x00{u}\x00T": 0 for n, u in pairs})
        order = sorted(pairs)
        assert [tuple(m.split("\x00")[:2]) for m in await redis.zrange("k", 0, -1)] == order
        for name, urn in rnd.sample(order, 60) + [("x", "u:5"), ("Billing 3", None), ("\x01", None)]:
            got = [tuple(m.split("\x00")[:2]) for m in await redis.zrangebylex("k", kids.after(name, urn), "+")]
            want = [q for q in order if (q > (name, urn) if urn else q[0] > name)]
            assert got == want, (name, urn)

    asyncio.run(run())


def test_keys_name_the_graph_the_epoch_and_the_container():
    a = kids.set_key("h:1:g", "e1", "urn:p")
    assert a.startswith("h:1:g:kids:v1:e1:") and a != kids.set_key("h:1:g", "e2", "urn:p")
    assert a != kids.set_key("h:1:g", "e1", "urn:q") and a != kids.set_key("h:2:g", "e1", "urn:p")
