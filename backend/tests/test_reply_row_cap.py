"""The server's row cap (R6.3f). FalkorDB cuts a reply at ``RESULTSET_SIZE`` rows and drops the rest
with no error and no marker. The provider reads the cap when it connects, with the node's other
limits; a reply exactly that long is counted each time and logged once per statement kind a while;
and a children batch cuts its statements so that each reply fits under the cap in force, where it
is below the 10,000 rows a board statement keeps to."""
import asyncio
import logging
import types

import pytest

from backend.app.providers import falkordb_provider as fp
from backend.app.providers import shard_capacity as sc
from backend.app.providers.falkordb_provider import FalkorDBProvider, _batch_groups
from backend.app.providers.graph_generation import GraphRebuildWatch
from backend.common.interfaces.provider import ChildrenBatchParent
from backend.tests.test_children_lineage_typed import _ops, _reader

COUNTER = "falkordb_replies_at_row_cap_total"


def _run(coro):
    return asyncio.run(coro)


class _Conn:
    """A standalone node whose ``GRAPH.CONFIG GET`` answers ``answer``, or raises it."""

    def __init__(self, answer):
        self.answer = answer
        self.asked = []
        self.connection_pool = types.SimpleNamespace(connection_kwargs={"host": "10.0.0.1", "port": 6379})

    async def execute_command(self, *args, **kw):
        self.asked.append(args)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.mark.parametrize("answer, cap", [
    (["RESULTSET_SIZE", 10000], 10_000),
    ([b"RESULTSET_SIZE", b"2"], 2),
    (["RESULTSET_SIZE", -1], None),                     # uncapped: the server's default
    (RuntimeError("unknown command 'GRAPH.CONFIG'"), None),
])
def test_the_cap_is_read_from_the_node_and_uncapped_or_unreadable_reads_as_none(answer, cap):
    conn = _Conn(answer)
    db = types.SimpleNamespace(connection=conn)
    assert _run(sc.read_resultset_size(db, mode=None, graph_key="g", timeout=1)) == cap
    assert conn.asked == [("GRAPH.CONFIG", "GET", "RESULTSET_SIZE")]
    assert _run(sc.read_resultset_size(types.SimpleNamespace(), mode=None, graph_key="g", timeout=1)) is None


def test_the_provider_reads_the_cap_when_it_connects_with_the_nodes_other_limits(monkeypatch):
    async def reading(db, **kw):
        return types.SimpleNamespace(endpoint="10.0.0.1:6379", timeout_max_ms=None, query_mem_capacity=None,
                                     thread_count=None, timeout_default_ms=None, graph_module_version=None)

    asked = []

    async def cap(db, **kw):
        asked.append(kw["graph_key"])
        return 2_500

    monkeypatch.setattr(sc, "read_shard_memory", reading)
    monkeypatch.setattr(sc, "read_resultset_size", cap)
    p = FalkorDBProvider(host="10.0.0.1", graph_name="g")
    p._db = types.SimpleNamespace(connection=None)       # connected: the limits are read

    async def drive():
        p._seed_server_limits()
        await p._server_limits_task

    _run(drive())
    assert asked == ["g"]
    assert p.server_resultset_size() == 2_500
    assert p.server_limits_for("10.0.0.1:6379")["resultset_size"] == 2_500


def test_the_lowest_cap_read_on_any_node_is_the_one_in_force():
    p = FalkorDBProvider(host="x", graph_name="g")
    assert p.server_resultset_size() is None and p._board_row_cap() == fp._BOARD_ROW_CAP
    p.note_server_limits("a:1", resultset_size=50_000)
    assert p.server_resultset_size() == 50_000
    assert p._board_row_cap() == fp._BOARD_ROW_CAP          # a board statement keeps to its own
    p.note_server_limits("b:1", resultset_size=2_000)
    assert p.server_resultset_size() == 2_000 and p._board_row_cap() == 2_000
    p.note_server_limits("b:1", resultset_size=None)        # a value not read never overwrites one
    p.note_server_limits("unknown", resultset_size=5)       # nor counts for a node not named
    assert p.server_resultset_size() == 2_000


def test_a_batchs_groups_are_cut_by_the_cap_in_force():
    asks = [{"urn": f"p{i}", "skip": 0} for i in range(60)]
    assert [len(g) for _, g in _batch_groups(asks, 100, 2_000)] == [19, 19, 19, 3]   # 101 rows a page
    assert [len(g) for _, g in _batch_groups(asks, 100, 50)] == [1] * 60    # a page a statement, at least
    # Below the cap, never at it: a reply that reaches the cap is one the server cut.
    assert [len(g) for _, g in _batch_groups(asks[:4], 100, 202)] == [1, 1, 1, 1]
    assert [len(g) for _, g in _batch_groups(asks[:4], 100, 203)] == [2, 2]


def test_a_batch_on_a_server_with_a_lower_cap_reads_in_statements_that_fit_under_it():
    p = _reader()
    p.note_server_limits("x:6379", resultset_size=250)      # two pages of 101 rows a reply
    _run(p.get_children_batch([ChildrenBatchParent(urn=f"p{i}", offset=0) for i in range(5)], ["HAS"], ["FLOWS"]))
    groups = [[q["urn"] for q in params["parents"]] for _, params in _ops(p, "children.batch") if "parents" in params]
    assert groups == [["p0", "p1"], ["p2", "p3"], ["p4"]]


class _Graph:
    """A graph whose every reply holds ``rows`` rows."""

    def __init__(self, rows):
        self.rows = rows

    async def ro_query(self, cypher, params=None, timeout=None):
        return types.SimpleNamespace(result_set=[[i] for i in range(self.rows)])

    query = ro_query


def _answering(rows, monkeypatch):
    """A provider over a graph that answers ``rows`` rows, and the counters it bumps."""
    p = FalkorDBProvider(host="x", graph_name="capped")

    async def _connected():
        return None

    async def _no_generation(_name):     # no job-bus Redis to wait out
        return None

    p._ensure_connected = _connected
    p._graph = _Graph(rows)
    p._rebuild_watch = GraphRebuildWatch(reader=_no_generation)
    counted = []
    from backend.app.jobs import metrics
    monkeypatch.setattr(metrics, "increment", lambda name, value=1.0, **labels: counted.append((name, labels)))
    return p, counted


def _cap_lines(caplog):
    return [r.getMessage() for r in caplog.records if "reply at the row cap" in r.getMessage()]


def test_a_reply_exactly_at_the_cap_is_counted_each_time_and_logged_once_per_op(caplog, monkeypatch):
    p, counted = _answering(3, monkeypatch)
    p.note_server_limits("x:6379", resultset_size=3)
    with caplog.at_level(logging.WARNING):
        for _ in range(3):
            _run(p._ro_query("MATCH (n) RETURN n", op="nodes.top"))
        _run(p._ro_query("MATCH (n) RETURN n", op="children.page"))
        _run(p._query("MATCH (n) SET n.x = 1 RETURN n"))
    assert counted == [(COUNTER, {"op": "nodes.top"})] * 3 + [
        (COUNTER, {"op": "children.page"}), (COUNTER, {"op": "write"})]
    lines = _cap_lines(caplog)
    assert len(lines) == 3, lines
    assert "graph=capped op=nodes.top rows=3" in lines[0]
    assert "op=children.page" in lines[1] and "op=write" in lines[2]


def test_a_reply_at_the_cap_is_logged_again_once_the_while_has_passed(caplog, monkeypatch):
    p, counted = _answering(3, monkeypatch)
    p.note_server_limits("x:6379", resultset_size=3)
    with caplog.at_level(logging.WARNING):
        _run(p._ro_query("MATCH (n) RETURN n", op="nodes.top"))
        p._row_cap_logged["nodes.top"] -= fp._ROW_CAP_LOG_EVERY_S
        _run(p._ro_query("MATCH (n) RETURN n", op="nodes.top"))
    assert len(_cap_lines(caplog)) == 2 and len(counted) == 2


@pytest.mark.parametrize("rows, cap", [(2, 3), (0, 3), (3, None)])
def test_a_shorter_reply_or_no_cap_known_counts_nothing(rows, cap, caplog, monkeypatch):
    p, counted = _answering(rows, monkeypatch)
    if cap:
        p.note_server_limits("x:6379", resultset_size=cap)
    with caplog.at_level(logging.WARNING):
        _run(p._ro_query("MATCH (n) RETURN n", op="nodes.top"))
    assert counted == [] and _cap_lines(caplog) == []
