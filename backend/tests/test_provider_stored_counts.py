"""The provider's one rule for stored child counts (R6.3a): a read that counts children by some
relationship types takes each count from the board helpers' ``gxCc`` only while the key's stamp
trusts them for those types (``board_helpers.helpers_ready``); anything else counts them, as
before. The stamp is read once per graph generation (and again after a few seconds), one read at
a time, and a moved generation forgets it. And each read sends one statement shape or the other."""
import asyncio
import time
from types import SimpleNamespace

import pytest

from backend.app.providers import falkordb_provider
from backend.app.providers.falkordb_provider import FalkorDBProvider
from backend.app.services.versioning.board_helpers import (
    HELPERS_VERSION, STAMP_HELD_S, STAMP_READ, Helpers,
)

H = Helpers.of(["CONTAINS"])
TRUSTED = [HELPERS_VERSION, H.digest, True, False, None, "e1"]


def _provider(rows=(TRUSTED,)):
    """A provider whose reads answer ``p.rows`` (a stamp's row, or none), recording each read;
    ``p.fail`` makes them fail, ``p.moved`` makes the next look at the generation see it moved."""
    p = FalkorDBProvider(host="x", graph_name="g")
    p._redis = None
    p.set_containment_edge_types(["CONTAINS"], from_ontology=True)
    p.reads, p.rows, p.fail, p.moved, p.gate = [], list(rows), False, False, None

    async def _ro(cypher, params=None, timeout=None, op=None):
        p.reads.append(cypher)
        rows = list(p.rows)                     # what the key held when the read was served
        if p.gate is not None:
            await p.gate.wait()
        await asyncio.sleep(0)
        if p.fail:
            raise RuntimeError("the graph is busy")
        return SimpleNamespace(result_set=rows)

    async def _rebuilt(name):
        moved, p.moved = p.moved, False
        return moved

    async def _no_drift():
        return False

    p._ro_query = _ro
    p._rebuild_watch = SimpleNamespace(rebuilt=_rebuilt)
    p._id_tables_drifted = _no_drift
    return p


def _stored(p, types=("CONTAINS",)):
    return asyncio.run(p._stored_counts(list(types)))


def test_a_stamp_that_trusts_the_helpers_for_the_reads_types_lets_it_take_them():
    p = _provider()
    assert _stored(p) is True
    assert p.reads == [STAMP_READ]


@pytest.mark.parametrize("types", [["contains"], ["CONTAINS", "Contains", "contains"]])
def test_the_types_are_matched_as_the_helpers_fold_them(types):
    assert _stored(_provider(), types) is True


@pytest.mark.parametrize("why, rows, types", [
    ("no stamp", [], ["CONTAINS"]),
    ("being written", [[HELPERS_VERSION, H.digest, False, False, 7, None]], ["CONTAINS"]),
    ("doubted", [[HELPERS_VERSION, H.digest, True, True, None, "e1"]], ["CONTAINS"]),
    ("a flag never set", [[HELPERS_VERSION, H.digest, None, None, None, "e1"]], ["CONTAINS"]),
    ("other containment types", [[HELPERS_VERSION, Helpers.of(["HAS"]).digest, True, False, None, "e1"]],
     ["CONTAINS"]),
    ("another version", [[HELPERS_VERSION + 1, H.digest, True, False, None, "e1"]], ["CONTAINS"]),
    ("the read counts by more types", [TRUSTED], ["CONTAINS", "HAS_COLUMN"]),
    ("the read counts by other types", [TRUSTED], ["HAS_COLUMN"]),
])
def test_anything_else_counts_live(why, rows, types):
    assert _stored(_provider(rows), types) is False, why


def test_a_read_that_counts_by_no_type_reads_no_stamp():
    p = _provider()
    assert _stored(p, []) is False
    assert p.reads == []


def test_the_operators_switch_counts_every_read_live_without_reading_the_stamp(monkeypatch):
    monkeypatch.setenv("GRAPH_HELPERS_READS", "0")
    p = _provider()
    assert _stored(p) is False
    assert p.reads == []


@pytest.mark.parametrize("row", [[{"v": 2}, H.digest, True, False, None, "e1"],
                                 ["two", H.digest, True, False, None, "e1"]])
def test_a_stamp_that_cannot_be_understood_counts_live_and_fails_no_read(row):
    p = _provider([row])
    assert _stored(p) is False
    assert _stored(p) is False and len(p.reads) == 1    # held as no stamp, as one read

    reader = _reader(stored=False)
    reader._stored_counts = FalkorDBProvider._stored_counts.__get__(reader)
    reader._rebuild_watch, reader._id_tables_drifted = p._rebuild_watch, p._id_tables_drifted
    reader.rows = [row]

    async def _ro(cypher, params=None, timeout=None, op=None):
        reader.sent.append(cypher)
        return SimpleNamespace(result_set=list(reader.rows) if cypher == STAMP_READ else [])

    reader._ro_query = _ro
    asyncio.run(READS["the top level"](reader))
    assert any("count(DISTINCT child)" in c for c in reader.sent), reader.sent


def test_a_stamp_that_cannot_be_read_counts_live():
    p = _provider()
    p.fail = True
    assert _stored(p) is False


def test_the_stamp_is_read_once_until_it_ages():
    p = _provider()
    assert [_stored(p) for _ in range(5)] == [True] * 5
    assert len(p.reads) == 1
    p._HELPERS_STAMP_TTL_S = 0.0
    p.rows = [[HELPERS_VERSION, H.digest, True, True, None, "e1"]]
    assert _stored(p) is False
    assert len(p.reads) == 2


def test_a_moved_generation_forgets_the_stamp_at_once():
    """A doubt bumps the graph's generation (projection, helpers_keeper): readers read the stamp
    again on their next read, not when it ages."""
    p = _provider()
    assert _stored(p) is True
    p.rows = [[HELPERS_VERSION, H.digest, True, True, None, "e1"]]
    assert _stored(p) is True                       # not moved: still the stamp it read
    p.moved = True
    assert _stored(p) is False
    assert len(p.reads) == 2


def test_a_refresh_that_fails_keeps_the_stamp_this_generation_read():
    p = _provider()
    assert _stored(p) is True
    p._HELPERS_STAMP_TTL_S = 0.0
    p.fail = True
    assert _stored(p) is True                       # aged, unread: what was read still holds
    p.moved = True
    assert _stored(p) is False                      # but never past a moved generation


def test_a_stamp_is_held_no_longer_than_readers_are_told_a_doubt_again_after():
    """A doubt is told again once STAMP_HELD_S has passed (``FalkorProjector.tell_readers``): a
    page begun on a stamp held longer could be cached after that."""
    assert FalkorDBProvider._HELPERS_STAMP_TTL_S == STAMP_HELD_S


def test_a_stamp_is_held_from_when_its_read_began(monkeypatch):
    """A read that takes a while lands with its stamp already that old: a doubt it missed reaches
    the reader no later than STAMP_HELD_S after the read began."""
    now = [100.0]
    clock = SimpleNamespace(**{k: getattr(time, k) for k in dir(time) if not k.startswith("_")})
    clock.monotonic = lambda: now[0]
    monkeypatch.setattr(falkordb_provider, "time", clock)
    p = _provider()

    async def slow_read():
        p.gate = asyncio.Event()
        read = asyncio.ensure_future(p._stored_counts(["CONTAINS"]))
        while not p.reads:
            await asyncio.sleep(0)
        now[0] += STAMP_HELD_S - 1                  # most of what a stamp is held, reading it
        p.gate.set()
        answered = await read
        p.gate = None
        return answered

    assert asyncio.run(slow_read()) is True
    p.rows = [[HELPERS_VERSION, H.digest, True, True, None, "e1"]]   # doubted, the bump unheard
    now[0] += 1.5                                   # past STAMP_HELD_S since the read began
    assert _stored(p) is False
    assert len(p.reads) == 2


def test_concurrent_reads_read_the_stamp_once():
    p = _provider()

    async def many():
        return await asyncio.gather(*[p._stored_counts(["CONTAINS"]) for _ in range(20)])

    assert asyncio.run(many()) == [True] * 20
    assert p.reads == [STAMP_READ]


def test_a_stamp_read_while_the_generation_moved_is_not_kept():
    """Read before a doubt, it lands after the bump: it answers the read that asked, and the next
    read reads again."""
    p = _provider()

    async def run():
        p.gate = asyncio.Event()
        first = asyncio.ensure_future(p._stored_counts(["CONTAINS"]))
        while not p.reads:
            await asyncio.sleep(0)
        p._forget_graph_state()                     # the bump lands meanwhile
        p.rows = [[HELPERS_VERSION, H.digest, True, True, None, "e1"]]
        p.gate.set()
        answered = await first
        p.gate = None
        return answered, await p._stored_counts(["CONTAINS"])

    assert asyncio.run(run()) == (True, False)
    assert len(p.reads) == 2


# ── each read's statement ───────────────────────────────────────────────────────────────────

#: A live count: each child once, however many relationships join the two (R7.1). The forms
#: before it counted each relationship; a read on the helpers sends neither.
LIVE_COUNTS = ("count(DISTINCT child)", "count(DISTINCT gc)")
PER_RELATIONSHIP = ("count(child)", "count(gc)", "(child) | 1]")


def _reader(stored: bool):
    """A provider that records every statement, answers none of them, and is told whether its
    stamp trusts the helpers."""
    from backend.common.models.graph import ChildrenBatchParent  # noqa: F401 — the batch's type

    p = FalkorDBProvider(host="x", graph_name="g")
    p._redis = None
    p.set_containment_edge_types(["CONTAINS"], from_ontology=True)
    p.sent = []

    async def _ro(cypher, params=None, timeout=None, op=None):
        p.sent.append(cypher)
        return SimpleNamespace(result_set=[])

    async def _stored_counts(types):
        return stored

    async def _connected():
        return None

    async def _label(urn):
        return "folder"

    async def _buckets(urns):
        return [("folder", list(urns))]

    p._ro_query = _ro
    p._stored_counts = _stored_counts
    p._ensure_connected = _connected
    p._get_cached_label = _label
    p._label_buckets = _buckets
    return p


async def _get_node(p):
    await p.get_node("u:1")


async def _get_nodes_by_urn(p):
    from backend.common.models.graph import NodeQuery

    await p.get_nodes(NodeQuery(urns=["u:1", "u:2"], limit=2, include_child_count=True))


async def _get_nodes_by_type(p):
    from backend.common.models.graph import NodeQuery

    await p.get_nodes(NodeQuery(entity_types=["folder"], limit=10, include_child_count=True))


async def _get_children(p):
    await p.get_children("u:1", edge_types=["CONTAINS"])


async def _children_page(p):
    await p.get_children_with_edges("u:1", edge_types=["CONTAINS"], limit=10, include_lineage_edges=False)


async def _children_batch(p):
    from backend.common.models.graph import ChildrenBatchParent

    await p.get_children_batch([ChildrenBatchParent(urn="u:1", offset=0)], edge_types=["CONTAINS"],
                               limit=10, include_lineage_edges=False)


async def _top_level(p):
    await p.get_top_level_or_orphan_nodes(entity_types=["folder"], limit=10, include_child_count=True,
                                          known_total_count=0)


async def _nodes_batch(p):
    await p.get_nodes_batch(["u:1", "u:2"])


READS = {"get_node": _get_node, "nodes by urn": _get_nodes_by_urn, "a type's page": _get_nodes_by_type,
         "get_children": _get_children, "a children page": _children_page,
         "a children batch": _children_batch, "the top level": _top_level, "nodes batch": _nodes_batch}


@pytest.mark.parametrize("name", list(READS))
def test_a_read_the_stamp_trusts_takes_the_stored_count_and_counts_nothing(name):
    p = _reader(stored=True)
    asyncio.run(READS[name](p))
    counting = [c for c in p.sent if "childCount" in c]
    assert counting, f"{name}: sent no statement with a child count"
    for cypher in counting:
        assert ".gxCc as childCount" in cypher or ".gxCc AS childCount" in cypher, cypher
        assert not any(live in cypher for live in LIVE_COUNTS + PER_RELATIONSHIP), cypher


@pytest.mark.parametrize("name", list(READS))
def test_a_read_the_stamp_does_not_trust_counts_as_before(name):
    p = _reader(stored=False)
    asyncio.run(READS[name](p))
    counting = [c for c in p.sent if "childCount" in c]
    assert counting, f"{name}: sent no statement with a child count"
    for cypher in counting:
        assert "gxCc" not in cypher, cypher
        assert any(live in cypher for live in LIVE_COUNTS), cypher
