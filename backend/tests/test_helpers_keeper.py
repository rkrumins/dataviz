"""``helpers_keeper``: the board's helpers written whole on a key the platform owns, then trusted
(R6.2).

Pure unit tests: a fake key that answers the keeper's statements, and fake lock sessions that
model Postgres's session-level advisory locks (as ``test_projection_single_flight.py``). The live
tests prove the windows' counts against a recount on FalkorDB
(``tests/integration/test_board_helpers_backfill_live.py``).
"""
import asyncio
import contextlib
import logging
import re
from types import SimpleNamespace

import pytest

from backend.app.services.versioning import helpers_keeper as hk
from backend.app.services.versioning.board_helpers import (
    HELPERS_VERSION, MARK_DIRTY, STAMP_READ, Helpers, Stamp,
)

H = Helpers.of(["CONTAINS"])
_MISSING = "Invalid graph operation on empty key"


class _Res:
    def __init__(self, rows):
        self.result_set = rows


def _index_row(label, text=False, building=False):
    """A ``CALL db.indexes()`` row as FalkorDB 4.18.3 and 4.22.6 both list one (label, fields,
    each field's kinds, each field's options, language, stop words, entity type, status, info):
    the parent count's index, with the words' full-text index where ``text``."""
    fields = ["gxPc", "gxAlt"] if text else ["gxPc"]
    return [label, fields, {f: ["FULLTEXT" if f == "gxAlt" else "RANGE"] for f in fields},
            {f: {} for f in fields}, "english", [], "NODE",
            "[Indexing] 0/1: UNDER CONSTRUCTION" if building else "OPERATIONAL", {}]


class _Key:
    """A key as the keeper sees it: nodes by id with their names and words, the helpers they
    hold (``held``: id -> children, parents, generation; 0, 0, 1 by default) and a recount
    (``live``: id -> children, parents; 0, 0), a stamp, scripted answers for its largest id and
    for the nodes without helpers, the labels whose words' full-text index is built (``texts``),
    and a hook run before each statement (a pass between two windows)."""

    def __init__(self, ids=(), names=None, words=None, stamp=None, unkept=(0,), tops=None,
                 labels=("Dataset",), held=None, live=None, texts=()):
        self.ids = sorted(ids)
        self.names = dict(names or {})
        self.words = dict(words or {})
        self.held = dict(held or {})
        self.live = dict(live or {})
        self.drawn = []                 # the ids each drift check drew
        self.stamp = None if stamp is None else {"cursor": None, "epoch": None, **stamp}
        self.unkept = list(unkept)
        self.tops = None if tops is None else list(tops)
        self.labels = list(labels)
        self.exists = True
        self.sent = []                  # (kind, cypher, params): "ro" or "w"
        self.tried = []                 # every kind sent, the refused ones too
        self.windows = []
        self.indexed = []
        self.texts = set(texts)
        self.building = set()           # labels whose full-text index is still being built
        self.texted = []                # the labels each full-text index was made on
        self.text_fail = {}             # label -> what making its full-text index raises
        self.fail = []                  # what the next windows raise, in turn
        self.before = None

    async def ro_query(self, cypher, params=None, timeout=None):
        return self._answer("ro", cypher, params or {})

    async def query(self, cypher, params=None, timeout=None):
        return self._answer("w", cypher, params or {})

    def _next(self, script):
        return script.pop(0) if len(script) > 1 else script[0]

    def _answer(self, kind, cypher, p):
        if self.before is not None:
            self.before(self, cypher)
        self.tried.append(kind)
        if not self.exists:
            raise RuntimeError(_MISSING)
        self.sent.append((kind, cypher, p))
        s = self.stamp
        if cypher == STAMP_READ:
            return _Res([] if s is None else [[s.get("v"), s.get("d"), s.get("ready"),
                                               s.get("dirty"), s.get("cursor"), s.get("epoch")]])
        if cypher == hk._STAMP_START:
            self.stamp = {"v": p["v"], "d": p["d"], "ready": False, "dirty": False, "cursor": 0,
                          "epoch": None}
        elif cypher == hk._STAMP_CURSOR:
            s["cursor"] = p["c"]
        elif cypher == MARK_DIRTY:
            if s is None:
                return _Res([])
            was = s["ready"] is True and s["dirty"] is False
            s["dirty"] = True
            return _Res([[was]])
        elif cypher == hk._STAMP_READY:
            ok = (s is not None and s["v"] == p["v"] and s["d"] == p["d"]
                  and s["dirty"] is False and s["ready"] is False)
            if ok:
                s.update(ready=True, epoch=p["e"], cursor=None)
            return _Res([[1 if ok else 0]])
        elif cypher == hk._MAX_ID:
            top = self._next(self.tops) if self.tops else (self.ids[-1] if self.ids else None)
            return _Res([[top]])
        elif cypher == hk._UNKEPT:
            return _Res([[self._next(self.unkept)]])
        elif cypher == hk._LABELS:
            return _Res([[lbl] for lbl in [*self.labels, "_GVHelperMeta"]])
        elif cypher == hk._WORDS:
            self.words.update({r["i"]: r["w"] for r in p["rows"]})
        elif cypher.startswith("CREATE INDEX"):
            self.indexed.append(cypher)
        elif cypher == "CALL db.indexes()":
            return _Res([_index_row(lbl, lbl in self.texts | self.building, lbl in self.building)
                         for lbl in self.labels])
        elif cypher.startswith("CALL db.idx.fulltext.createNodeIndex("):
            lbl = re.search(r"createNodeIndex\('(\w+)'", cypher).group(1)
            self.texted.append(lbl)
            if lbl in self.text_fail:
                raise self.text_fail[lbl]
            self.texts.add(lbl)
        elif cypher.startswith("UNWIND $ids AS k"):
            self.drawn.append(list(p["ids"]))
            return _Res([[i, *self.held.get(i, (0, 0, 1)), self.words.get(i), self.names.get(i),
                          *self.live.get(i, (0, 0))] for i in p["ids"] if i in self.ids])
        elif cypher.startswith("MATCH (n) WHERE ID(n) >= $lo"):
            if self.fail:
                raise self.fail.pop(0)
            self.windows.append((p["lo"], p["hi"]))
            return _Res([[i, self.names.get(i), self.words.get(i)]
                         for i in self.ids if p["lo"] <= i < p["hi"]])
        else:
            raise AssertionError(f"unexpected statement: {cypher}")
        return _Res([])

    def writes(self):
        return [c for kind, c, _ in self.sent if kind == "w"]


@pytest.fixture(autouse=True)
def slept(monkeypatch):
    waits = []

    async def sleep(seconds):
        waits.append(seconds)

    monkeypatch.setattr(hk, "_sleep", sleep)
    return waits


def _run(coro):
    return asyncio.run(coro)


def _stamp(**kw):
    return {"v": HELPERS_VERSION, "d": H.digest, "ready": False, "dirty": False, **kw}


# --- backfill_key ------------------------------------------------------------------------------ #

def test_a_key_with_no_stamp_is_written_whole_then_made_ready(slept):
    names = {0: "ledger_entries", 1: "Customer", 2: None, 700: "dimDate", 1500: 42,
             2499: "fact_sales_2024"}
    key = _Key(ids=names, names=names, words={1: "customer", 700: "stale"})

    assert _run(hk.backfill_key(key, H, width=1000)) == "ready"

    assert key.windows == [(0, 1000), (1000, 2000), (2000, 3000)]
    writes = key.writes()
    assert writes[0] == hk._STAMP_START
    assert [p["c"] for _, c, p in key.sent if c == hk._STAMP_CURSOR] == [1000, 2000, 3000]
    assert key.stamp["ready"] is True and key.stamp["dirty"] is False
    assert key.stamp["cursor"] is None and key.stamp["epoch"]
    assert (key.stamp["v"], key.stamp["d"]) == (HELPERS_VERSION, H.digest)
    # Each node's words are the projector's words of its name; written only where they differ.
    assert {i: key.words.get(i) for i in names} == {
        0: "ledger entries", 1: "customer", 2: None, 700: "dim date", 1500: None,
        2499: "fact sales 2024"}
    written = [r["i"] for _, c, p in key.sent if c == hk._WORDS for r in p["rows"]]
    assert sorted(written) == [0, 700, 2499]
    # The parent count's index on the key's own labels, never the stamp's; and the full-text
    # index on their names' words, without stemming (stop words: none, FalkorDB's default).
    assert key.indexed == ["CREATE INDEX FOR (n:Dataset) ON (n.gxPc)"]
    assert [(kind, c) for kind, c, _ in key.sent if "fulltext" in c] == [
        ("w", "CALL db.idx.fulltext.createNodeIndex('Dataset', {field: 'gxAlt', nostem: true})")]
    # Reads come first: a pause after each window, never shorter than the floor.
    assert len(slept) == 3 and all(s >= hk._PAUSE_S for s in slept)


def test_a_backfill_stopped_part_way_goes_on_from_its_cursor():
    key = _Key(ids=range(0, 3000, 7), stamp=_stamp(cursor=2000))
    assert _run(hk.backfill_key(key, H, width=1000)) == "ready"
    assert key.windows == [(2000, 3000)]
    assert hk._STAMP_START not in key.writes()


def test_a_write_without_the_helpers_between_windows_starts_it_again_from_the_first_id():
    key = _Key(ids=range(0, 3000, 7))

    def pass_between(k, cypher):
        if cypher == STAMP_READ and k.windows == [(0, 1000)] and not k.stamp["dirty"] \
                and k.stamp["cursor"] == 1000:
            k.stamp["dirty"] = True        # a pass that kept none, under the lock, between two

    key.before = pass_between
    assert _run(hk.backfill_key(key, H, width=1000)) == "ready"
    assert key.windows == [(0, 1000), (0, 1000), (1000, 2000), (2000, 3000)]
    assert key.writes().count(hk._STAMP_START) == 2


def test_a_key_already_trusted_is_left_as_it_is():
    key = _Key(ids=[1, 2], stamp=_stamp(ready=True, epoch="e1"))
    assert _run(hk.backfill_key(key, H)) == "ready"
    assert key.tried == ["ro"]


@pytest.mark.parametrize("stamp", [
    _stamp(v=HELPERS_VERSION + 1, ready=True),
    _stamp(d=Helpers.of(["PARENT_OF"]).digest, ready=True),
    _stamp(ready=True, dirty=True),
    _stamp(dirty=None, cursor=900),
    _stamp(cursor=None),
], ids=["another version", "other types", "dirty", "no flag", "no cursor"])
def test_a_stamp_readers_may_not_trust_is_started_again(stamp):
    key = _Key(ids=[5, 900], stamp=stamp)
    assert _run(hk.backfill_key(key, H, width=1000)) == "ready"
    assert key.windows == [(0, 1000)]
    assert key.writes()[0] == hk._STAMP_START
    assert Stamp.of_rows([[key.stamp[k] for k in ("v", "d", "ready", "dirty", "cursor",
                                                    "epoch")]]).trusts(H)


def test_nodes_left_without_counts_are_found_after_the_last_window_and_it_starts_again():
    key = _Key(ids=[5, 900], unkept=[2, 0])
    assert _run(hk.backfill_key(key, H, width=1000)) == "ready"
    assert key.windows == [(0, 1000), (0, 1000)]
    assert key.writes().count(MARK_DIRTY) == 1
    assert key.writes().count(hk._STAMP_START) == 2


def test_a_key_that_keeps_being_written_without_them_is_left_unsettled():
    key = _Key(ids=[5], unkept=[1])
    assert _run(hk.backfill_key(key, H, width=1000)) == "unsettled"
    assert key.writes().count(hk._STAMP_START) == hk._ATTEMPTS
    assert key.stamp["ready"] is False


def test_types_changed_on_the_way_are_not_made_ready():
    key = _Key(ids=[5])

    async def current():
        return Helpers.of(["CONTAINS", "HAS_COLUMN"])

    assert _run(hk.backfill_key(key, H, current=current, width=1000)) == "changed"
    assert hk._STAMP_READY not in key.writes()
    assert key.stamp["ready"] is False


def test_made_ready_only_while_the_stamp_is_still_clean():
    key = _Key(ids=[5])

    def pass_before_ready(k, cypher):
        if cypher == hk._STAMP_READY and not getattr(k, "marked", False):
            k.marked = True
            k.stamp["dirty"] = True

    key.before = pass_before_ready
    assert _run(hk.backfill_key(key, H, width=1000)) == "ready"
    assert key.writes().count(hk._STAMP_READY) == 2          # refused once, then made
    assert key.writes().count(hk._STAMP_START) == 2


def test_a_key_that_is_not_there_is_gone_and_never_made():
    key = _Key(ids=[5])
    key.exists = False
    with pytest.raises(hk.Stop) as stop:
        _run(hk.backfill_key(key, H))
    assert stop.value.reason == "gone"
    assert "w" not in key.tried


def test_a_key_dropped_part_way_is_found_gone_before_anything_is_written_to_it():
    key = _Key(ids=range(0, 3000, 7))

    def dropped(k, cypher):
        # Between two steps: an eviction takes the projection lock, so never inside one.
        if cypher == STAMP_READ and k.windows == [(0, 1000)]:
            k.exists = False

    key.before = dropped
    with pytest.raises(hk.Stop) as stop:
        _run(hk.backfill_key(key, H, width=1000))
    assert stop.value.reason == "gone"
    assert key.tried[-1] == "ro"                             # the read under the lock found it


def test_a_key_dropped_before_the_last_count_is_gone_too():
    key = _Key(ids=[5])

    def dropped(k, cypher):
        if cypher == hk._UNKEPT:
            k.exists = False

    key.before = dropped
    with pytest.raises(hk.Stop) as stop:
        _run(hk.backfill_key(key, H, width=1000))
    assert stop.value.reason == "gone"


def test_a_window_too_big_for_the_budget_is_halved_then_grows_back():
    key = _Key(ids=range(0, 7000, 13))
    key.fail = [asyncio.TimeoutError()]
    assert _run(hk.backfill_key(key, H, width=2000)) == "ready"
    assert key.windows == [(0, 1000), (1000, 3000), (3000, 5000), (5000, 7000)]


def test_pressure_at_the_narrowest_window_and_any_other_error_go_through():
    key = _Key(ids=[5])
    key.fail = [asyncio.TimeoutError()]
    with pytest.raises(asyncio.TimeoutError):
        _run(hk.backfill_key(key, H, width=hk._MIN_WINDOW))
    key = _Key(ids=[5])
    key.fail = [RuntimeError("boom")]
    with pytest.raises(RuntimeError, match="boom"):
        _run(hk.backfill_key(key, H, width=4000))


def test_a_key_that_grew_is_written_to_its_new_end():
    key = _Key(ids=[5, 1500], tops=[999, 1999])
    assert _run(hk.backfill_key(key, H, width=1000)) == "ready"
    assert key.windows == [(0, 1000), (1000, 2000)]


def test_no_window_is_wider_than_the_rows_a_reply_may_hold():
    key = _Key(ids=[5, 15_000])
    assert _run(hk.backfill_key(key, H, width=50_000)) == "ready"
    assert key.windows == [(0, 10_000), (10_000, 20_000)]


def test_an_empty_key_is_made_ready():
    key = _Key(ids=[], labels=[])
    assert _run(hk.backfill_key(key, H)) == "ready"
    assert key.windows == [] and key.indexed == [] and key.texted == []
    assert key.stamp["ready"] is True


def test_the_window_statement():
    assert hk.window_cypher(Helpers.of(["contains", "HAS_COLUMN"])) == (
        "MATCH (n) WHERE ID(n) >= $lo AND ID(n) < $hi AND NOT '_GVRollupMeta' IN labels(n) "
        "AND NOT '_AggMeta' IN labels(n) AND NOT '_Projection' IN labels(n) "
        "AND NOT '_PropReserve' IN labels(n) AND NOT '_GVProjMeta' IN labels(n) "
        "AND NOT '_GVHelperMeta' IN labels(n) "
        "OPTIONAL MATCH (n)-[o]->(x) WHERE toUpper(type(o)) IN ['CONTAINS', 'HAS_COLUMN'] "
        "WITH n, count(DISTINCT x) AS cc "
        "OPTIONAL MATCH (y)-[i]->(n) WHERE toUpper(type(i)) IN ['CONTAINS', 'HAS_COLUMN'] "
        "WITH n, cc, count(DISTINCT y) AS pc "
        "SET n.gxCc = cc, n.gxPc = pc, "
        "n.gxGen = coalesce(n.gxGen, toInteger(rand() * 1000000000)) "
        "RETURN ID(n), n.displayName, n.gxAlt")


def test_the_stamp_is_read_as_readers_must():
    assert Stamp.of_rows([]) is None
    full = Stamp.of_rows([[HELPERS_VERSION, H.digest, True, False, None, "e1"]])
    assert full.trusts(H) and not full.trusts(Helpers.of(["PARENT_OF"]))
    assert not Stamp.of_rows([[HELPERS_VERSION, H.digest, True, None, None, "e1"]]).trusts(H)
    assert not Stamp.of_rows([[HELPERS_VERSION, H.digest, None, False, None, None]]).trusts(H)
    assert Stamp.of_rows([[HELPERS_VERSION, H.digest, False, False, 4000, None]]).cursor == 4000


# --- HelpersKeeper ----------------------------------------------------------------------------- #

class _Locks:
    """Postgres's session-level advisory locks: one holder per key, across connections."""

    def __init__(self, *held):
        self.held = {key: "someone else" for key in held}
        self.log = []


def _lock_key(clause):
    sql = str(clause.compile(compile_kwargs={"literal_binds": True}))
    kind = "lock" if "pg_try_advisory_lock" in sql else "unlock"
    return kind, re.search(r"hashtext\('([^']*)'\)", sql).group(1)


class _LockSession:
    def __init__(self, locks):
        self.locks = locks

    async def scalar(self, clause):
        kind, key = _lock_key(clause)
        assert kind == "lock", clause
        self.locks.log.append(("lock", key))
        if self.locks.held.get(key, self) is not self:
            return False
        self.locks.held[key] = self
        return True

    async def execute(self, clause):
        kind, key = _lock_key(clause)
        assert kind == "unlock", clause
        self.locks.log.append(("unlock", key))
        if self.locks.held.get(key) is self:
            del self.locks.held[key]


class _Projector:
    def __init__(self, locks, key=None, helpers=H, resolver=True):
        self._containment_resolver = (lambda svc, gid: None) if resolver else None
        self.helpers, self.key, self.locks = helpers, key, locks
        self.clients, self.told = [], []

    async def tell_readers(self, name, graph_id, *, reason):
        self.told.append((name, graph_id, reason))

    @contextlib.asynccontextmanager
    async def _session_cm(self):
        yield _LockSession(self.locks)

    def _session(self):
        return self._session_cm()

    async def _resolve_helpers(self, graph_id):
        return self.helpers

    async def _graph_client(self, name, provider=None):
        self.clients.append((name, provider))
        return self.key


def _keeper(proj, live=("k1", None, False), owned=(), stopping=lambda: False):
    keeper = hk.HelpersKeeper(proj, stopping=stopping)
    answers = list(live) if isinstance(live, list) else [live]

    async def _live(graph_id):
        return answers.pop(0) if len(answers) > 1 else answers[0]

    async def _owned():
        return list(owned)

    keeper._live = _live
    keeper._owned = _owned
    return keeper


@pytest.fixture
def bumps(monkeypatch):
    from backend.app.providers import graph_generation
    seen = []

    async def bump(name, *, reason, redis_client=None):
        seen.append((name, reason))

    monkeypatch.setattr(graph_generation, "bump_graph_generation", bump)
    return seen


def test_a_key_is_written_whole_under_the_projection_lock_and_readers_told(bumps):
    locks, key = _Locks(), _Key(ids=range(0, 2500, 9))
    keeper = _keeper(_Projector(locks, key))
    assert _run(keeper.keep("g1", "k1", None)) == "ready"
    assert bumps == [("k1", "board helpers ready")]
    # Every write was made holding the graph's projection lock, and every lock let go.
    assert locks.held == {}
    taken = [k for kind, k in locks.log if kind == "lock"]
    assert set(taken) == {"gvproj:g1"}
    assert taken.count("gvproj:g1") == [k for kind, k in locks.log if kind == "unlock"].count(
        "gvproj:g1")


_NAMES = {1: "ledger_entries", 2: None}
_WORDS = {1: hk.words_of("ledger_entries")}


def test_a_trusted_key_is_checked_against_a_recount_once_an_hour(bumps):
    locks = _Locks()
    key = _Key(ids=[1, 2], names=_NAMES, words=_WORDS, stamp=_stamp(ready=True, epoch="e"),
               texts=("Dataset",))
    proj = _Projector(locks, key)
    keeper = _keeper(proj)
    assert _run(keeper.keep("g1", "k1")) == "trusted"
    assert [sorted(ids) for ids in key.drawn] == [[0, 1, 2]]       # every id up to the largest
    assert set(key.tried) == {"ro"} and locks.log == [] and bumps == []
    assert _run(keeper.keep("g1", "k1")) == "trusted"
    assert len(key.drawn) == 1                                      # not again within the hour
    keeper._checked["g1"] -= hk._DRIFT_EVERY_S
    assert _run(keeper.keep("g1", "k1")) == "trusted"
    assert len(key.drawn) == 2 and set(key.tried) == {"ro"}
    assert key.stamp["epoch"] == "e" and proj.told == []


def _trusted(**kw):
    return _Key(ids=[1, 2], names=_NAMES, words=_WORDS, stamp=_stamp(ready=True, epoch="e"), **kw)


def _made_under_the_lock(locks):
    def check(k, cypher):
        if cypher.startswith("CALL db.idx.fulltext"):
            assert locks.held.get("gvproj:g1") not in (None, "someone else")
    return check


def test_the_words_index_is_made_under_the_lock_on_each_label_without_one(bumps):
    locks = _Locks()
    key = _Key(ids=[1, 2], labels=("Dataset", "Table", "Column"), texts=("Table",))
    key.before = _made_under_the_lock(locks)
    assert _run(_keeper(_Projector(locks, key)).keep("g1", "k1")) == "ready"
    assert key.texted == ["Dataset", "Column"]                 # never the stamp's label
    assert key.stamp["ready"] is True and locks.held == {}


@pytest.mark.parametrize("refusal, logged", [
    ("boom", True),
    ("Attribute 'gxAlt' is already indexed", False),
], ids=["refused", "made meanwhile"])
def test_a_words_index_not_made_never_holds_up_ready(caplog, refusal, logged):
    key = _Key(ids=[1])
    key.text_fail = {"Dataset": RuntimeError(refusal)}
    with caplog.at_level(logging.WARNING, logger="backend.app.services.versioning"):
        assert _run(hk.backfill_key(key, H)) == "ready"
    assert key.texted == ["Dataset"] and key.stamp["ready"] is True
    assert ("words' full-text index not made on Dataset: boom" in caplog.text) is logged


def test_a_trusted_key_gets_the_words_index_it_lacks_under_the_lock_and_stays_trusted(bumps):
    locks = _Locks()
    key = _trusted()
    key.before = _made_under_the_lock(locks)
    proj = _Projector(locks, key)
    keeper = _keeper(proj)
    assert _run(keeper.keep("g1", "k1")) == "trusted"
    assert key.texted == ["Dataset"]
    assert locks.log == [("lock", "gvproj:g1"), ("unlock", "gvproj:g1")] and locks.held == {}
    assert key.stamp["epoch"] == "e" and bumps == [] and proj.told == []
    # The next check finds it: nothing made, no lock taken.
    keeper._checked["g1"] -= hk._DRIFT_EVERY_S
    assert _run(keeper.keep("g1", "k1")) == "trusted"
    assert key.texted == ["Dataset"] and len(locks.log) == 2


def test_a_words_index_still_being_built_is_not_made_again(bumps):
    locks = _Locks()
    key = _trusted()
    key.building = {"Dataset"}
    assert _run(_keeper(_Projector(locks, key)).keep("g1", "k1")) == "trusted"
    assert key.texted == [] and locks.log == [] and set(key.tried) == {"ro"}


def test_a_trusted_key_whose_lock_is_busy_stays_trusted_until_the_next_check(monkeypatch,
                                                                            bumps):
    monkeypatch.setattr(hk, "_LOCK_WAIT_S", 0.0)
    locks = _Locks("gvproj:g1")
    key = _trusted()
    keeper = _keeper(_Projector(locks, key))
    assert _run(keeper.keep("g1", "k1")) == "trusted"
    assert key.texted == [] and "w" not in key.tried
    locks.held.clear()
    keeper._checked["g1"] -= hk._DRIFT_EVERY_S
    assert _run(keeper.keep("g1", "k1")) == "trusted"
    assert key.texted == ["Dataset"]


@pytest.mark.parametrize("kw, outcome", [
    ({"live": None}, "gone"),
    ({"live": ("k2", None, False)}, "gone"),
    ({"stopping": lambda: True}, "stopping"),
], ids=["no longer keepable", "moved", "worker stopping"])
def test_a_trusted_key_whose_words_index_may_not_be_made_now_says_why(bumps, kw, outcome):
    key = _trusted()
    assert _run(_keeper(_Projector(_Locks(), key), **kw).keep("g1", "k1")) == outcome
    assert key.texted == [] and "w" not in key.tried


@pytest.fixture
def counted(monkeypatch):
    from backend.app.jobs import metrics
    seen = []
    monkeypatch.setattr(metrics, "increment", lambda name, value=1.0, **labels: seen.append(name))
    return seen


@pytest.mark.parametrize("drift, found", [
    ({"held": {1: (2, 0, 1)}, "live": {1: (3, 0)}},
     "node 1 holds 2 children and 0 parents, a recount 3 and 0"),
    ({"held": {2: (0, 1, 1)}}, "node 2 holds 0 children and 1 parents, a recount 0 and 0"),
    ({"held": {1: (0, 0, None)}}, "node 1 holds no generation"),
    ({"words": {1: "stale"}}, "node 1 holds other words than its name's"),
    ({"words": {**_WORDS, 2: "words"}}, "node 2 holds other words than its name's"),
    ({"unkept": (4, 0)}, "4 node(s) hold none"),
], ids=["children", "parents", "generation", "words", "words of no name", "nodes without them"])
def test_helpers_that_do_not_hold_up_are_marked_readers_told_and_written_whole(
        bumps, counted, caplog, drift, found):
    locks = _Locks()
    key = _Key(ids=[1, 2], names=_NAMES, stamp=_stamp(ready=True, epoch="e"),
               **{"words": _WORDS, **drift})

    def marked_under_the_lock(k, cypher):
        if cypher == MARK_DIRTY:
            assert locks.held.get("gvproj:g1") not in (None, "someone else")

    key.before = marked_under_the_lock
    proj = _Projector(locks, key)
    keeper = _keeper(proj)
    with caplog.at_level(logging.WARNING, logger=hk.logger.name):
        assert _run(keeper.keep("g1", "k1")) == "ready"
    assert found in caplog.text and "do not hold up against a recount" in caplog.text
    assert counted == ["graphver_helpers_drift_total"]
    assert proj.told == [("k1", "g1", "board helpers drifted")]
    assert bumps == [("k1", "board helpers ready")]
    writes = key.writes()
    assert writes[:2] == [MARK_DIRTY, hk._STAMP_START]          # marked, then from the first id
    assert key.stamp["ready"] is True and key.stamp["dirty"] is False
    assert key.stamp["epoch"] not in ("e", None)
    assert locks.held == {}
    # Made ready: trusted, and not checked again within the hour.
    drawn = len(key.drawn)
    assert _run(keeper.keep("g1", "k1")) == "trusted"
    assert len(key.drawn) == drawn


def test_drift_on_a_stamp_marked_since_the_check_is_left_to_that_mark(bumps, counted):
    """A pass that marked the stamp between the check and the lock told readers itself: the
    keeper writes the helpers whole, and counts no drift of its own."""
    key = _Key(ids=[1], held={1: (5, 0, 1)}, stamp=_stamp(ready=True, epoch="e"))
    due = []

    def a_pass_marks_it(k, cypher):
        if cypher.startswith("UNWIND $ids"):
            due.append(True)
        elif cypher == STAMP_READ and due:
            due.clear()
            k.stamp["dirty"] = True

    key.before = a_pass_marks_it
    proj = _Projector(_Locks(), key)
    keeper = _keeper(proj)
    assert _run(keeper.keep("g1", "k1")) == "ready"
    assert MARK_DIRTY not in key.writes()
    assert counted == [] and proj.told == []
    assert bumps == [("k1", "board helpers ready")]


def test_drift_found_while_the_lock_is_busy_is_checked_again_at_the_next_look(monkeypatch,
                                                                              bumps, counted):
    monkeypatch.setattr(hk, "_LOCK_WAIT_S", 0.0)
    locks = _Locks("gvproj:g1")
    key = _Key(ids=[1], held={1: (5, 0, 1)}, stamp=_stamp(ready=True, epoch="e"))
    proj = _Projector(locks, key)
    keeper = _keeper(proj)
    assert _run(keeper.keep("g1", "k1")) == "busy"
    assert _run(keeper.keep("g1", "k1")) == "busy"
    assert len(key.drawn) == 2                                      # not left for an hour
    assert "w" not in key.tried and key.stamp["dirty"] is False
    assert bumps == [] and counted == [] and proj.told == []


def test_the_drift_check_draws_its_sample_from_every_id_and_only_reads():
    key = _Key(ids=range(0, 50, 5), unkept=(0,))
    assert _run(hk.check_key(key, H, sample=4)) is None
    assert len(key.drawn) == 1 and len(set(key.drawn[0])) == 4
    assert all(0 <= i <= 45 for i in key.drawn[0])
    assert set(key.tried) == {"ro"}
    assert [c for _, c, _ in key.sent][-1] == hk._UNKEPT


def test_the_drift_check_of_an_empty_key_draws_nothing():
    key = _Key(ids=[], unkept=(0,))
    assert _run(hk.check_key(key, H)) is None
    assert key.drawn == []


def test_nodes_without_helpers_are_counted_a_window_of_ids_at_a_time(slept, monkeypatch):
    """A large key read whole would hold its read for seconds: the count goes a window of ids at
    a time up to the largest, pausing between windows, and adds them up."""
    monkeypatch.setattr(hk, "_CHECK_WINDOW", 10)
    key = _Key(ids=[0, 9, 10, 25], unkept=[1, 0, 2])
    assert _run(hk._unkept(key, 25)) == 3
    assert [(p["lo"], p["hi"]) for _, c, p in key.sent if c == hk._UNKEPT] == [
        (0, 10), (10, 20), (20, 30)]
    assert len(slept) == 2 and set(key.tried) == {"ro"}
    assert _run(hk._unkept(_Key(ids=[]), -1)) == 0                  # an empty key reads nothing


def test_a_key_dropped_before_the_check_is_gone():
    key = _Key(ids=[1], stamp=_stamp(ready=True, epoch="e"))
    key.exists = False
    with pytest.raises(hk.Stop, match="gone"):
        _run(hk.check_key(key, H))


def test_the_drift_statement():
    assert hk.drift_cypher(Helpers.of(["contains", "HAS_COLUMN"])) == (
        "UNWIND $ids AS k MATCH (n) WHERE ID(n) = k AND NOT '_GVRollupMeta' IN labels(n) "
        "AND NOT '_AggMeta' IN labels(n) AND NOT '_Projection' IN labels(n) "
        "AND NOT '_PropReserve' IN labels(n) AND NOT '_GVProjMeta' IN labels(n) "
        "AND NOT '_GVHelperMeta' IN labels(n) "
        "OPTIONAL MATCH (n)-[o]->(x) WHERE toUpper(type(o)) IN ['CONTAINS', 'HAS_COLUMN'] "
        "WITH n, count(DISTINCT x) AS cc "
        "OPTIONAL MATCH (y)-[i]->(n) WHERE toUpper(type(i)) IN ['CONTAINS', 'HAS_COLUMN'] "
        "WITH n, cc, count(DISTINCT y) AS pc "
        "RETURN ID(n), n.gxCc, n.gxPc, n.gxGen, n.gxAlt, n.displayName, cc, pc")


def test_a_graph_the_keeper_may_not_write_is_left():
    locks = _Locks()
    keeper = _keeper(_Projector(locks, _Key()), live=None)
    assert _run(keeper.keep("g1")) == "not owned"
    keeper = _keeper(_Projector(locks, _Key(), helpers=None))
    assert _run(keeper.keep("g1", "k1")) == "unresolved"
    assert locks.log == []


def test_a_key_that_is_not_there_is_gone(bumps):
    key = _Key(ids=[1])
    key.exists = False
    assert _run(_keeper(_Projector(_Locks(), key)).keep("g1", "k1")) == "gone"
    assert "w" not in key.tried and bumps == []


def test_the_lock_held_by_a_pass_past_the_wait_is_busy(monkeypatch, bumps):
    monkeypatch.setattr(hk, "_LOCK_WAIT_S", 0.0)
    locks, key = _Locks("gvproj:g1"), _Key(ids=[1])
    assert _run(_keeper(_Projector(locks, key)).keep("g1", "k1")) == "busy"
    assert "w" not in key.tried
    assert locks.held == {"gvproj:g1": "someone else"}         # never taken, never let go


def test_a_graph_with_versions_to_project_lets_their_pass_go_first(slept):
    locks, key = _Locks(), _Key(ids=[1])
    keeper = _keeper(_Projector(locks, key),
                     live=[("k1", None, True), ("k1", None, True), ("k1", None, False)])
    assert _run(keeper.keep("g1", "k1")) == "ready"
    assert locks.log[:4] == [("lock", "gvproj:g1"), ("unlock", "gvproj:g1"),
                             ("lock", "gvproj:g1"), ("unlock", "gvproj:g1")]
    assert slept[:2] == [hk._LOCK_POLL_S, hk._LOCK_POLL_S]
    assert locks.held == {}


@pytest.mark.parametrize("live", [None, ("another_key", None, False), ("k1", "prov2", False)],
                         ids=["no longer keepable", "moved", "another instance"])
def test_a_graph_whose_key_is_no_longer_this_one_is_gone(live):
    locks, key = _Locks(), _Key(ids=[1])
    keeper = _keeper(_Projector(locks, key), live=live)
    assert _run(keeper.keep("g1", "k1", None)) == "gone"
    assert "w" not in key.tried
    assert locks.held == {}


def test_a_worker_stopping_stops_before_the_next_step():
    locks, key = _Locks(), _Key(ids=[1])
    keeper = _keeper(_Projector(locks, key), stopping=lambda: True)
    assert _run(keeper.keep("g1", "k1")) == "stopping"
    assert locks.log == [] and "w" not in key.tried


def test_one_run_over_the_owned_keys_on_one_worker_at_a_time(bumps):
    locks = _Locks()
    keeper = _keeper(_Projector(locks, None),
                     owned=[("g1", "k1", None), ("g2", "k2", None), ("g3", "k3", None)])
    outcomes = {"g1": "trusted", "g3": "ready"}

    async def keep(graph_id, name=None, provider=None):
        if graph_id == "g2":
            raise RuntimeError("no route to the instance")
        return outcomes[graph_id]

    keeper.keep = keep
    assert _run(keeper.run_once()) == {"g2": "failed", "g3": "ready"}
    assert locks.log == [("lock", "gvhelpers"), ("unlock", "gvhelpers")]
    assert locks.held == {}


def test_another_worker_keeping_them_ends_the_run_at_once():
    locks = _Locks("gvhelpers")
    keeper = _keeper(_Projector(locks, None), owned=[("g1", "k1", None)])

    async def keep(*_a, **_k):
        raise AssertionError("a second keeper ran")

    keeper.keep = keep
    assert _run(keeper.run_once()) == {}


def test_a_projector_given_no_containment_types_keeps_nothing():
    locks = _Locks()
    keeper = _keeper(_Projector(locks, None, resolver=False), owned=[("g1", "k1", None)])
    assert _run(keeper.run_once()) == {}
    assert locks.log == []


def test_a_stopping_worker_ends_the_run_between_graphs():
    locks, seen = _Locks(), []
    keeper = _keeper(_Projector(locks, None), owned=[("g1", "k1", None), ("g2", "k2", None)],
                     stopping=lambda: bool(seen))

    async def keep(graph_id, name=None, provider=None):
        seen.append(graph_id)
        return "ready"

    keeper.keep = keep
    assert _run(keeper.run_once()) == {"g1": "ready"}
    assert seen == ["g1"]


# --- The projection lane ----------------------------------------------------------------------- #

def _lane(monkeypatch, proj, scan_secs):
    """The projection lane with every loop but the keeper's idle."""
    from backend.app.services.versioning import config, worker

    monkeypatch.setattr(config, "HELPERS_SCAN_SECS", scan_secs)
    w = worker.ProjectionWorker(proj, lanes={"projection"})

    async def idle(*_a, **_k):
        return None

    for name in ("_reclaim_pending", "_poll_loop", "_stream_loop", "_sweep_loop", "_capacity_loop",
                 "_liveness_loop", "_retire_loop", "_tell_loop", "_heads_identity_loop"):
        monkeypatch.setattr(w, name, idle)
    monkeypatch.setattr(worker, "ensure_consumer_group", idle)
    return w


def test_the_projection_lane_runs_the_keeper_until_the_worker_stops(monkeypatch):
    looks = []

    async def run_once(self):
        looks.append(self)
        w.stop()
        return {"g1": "ready"}

    monkeypatch.setattr(hk.HelpersKeeper, "run_once", run_once)
    w = _lane(monkeypatch, SimpleNamespace(_containment_resolver=lambda svc, gid: None), 120)
    _run(asyncio.wait_for(w.run(), 5))
    assert len(looks) == 1


@pytest.mark.parametrize("scan_secs, resolver", [(0, True), (120, False)],
                         ids=["turned off", "a projector given no containment types"])
def test_the_projection_lane_runs_no_keeper(monkeypatch, scan_secs, resolver):
    looks = []

    async def run_once(self):
        looks.append(self)
        return {}

    monkeypatch.setattr(hk.HelpersKeeper, "run_once", run_once)
    proj = SimpleNamespace(_containment_resolver=(lambda svc, gid: None) if resolver else None)
    _run(asyncio.wait_for(_lane(monkeypatch, proj, scan_secs).run(), 5))
    assert looks == []
