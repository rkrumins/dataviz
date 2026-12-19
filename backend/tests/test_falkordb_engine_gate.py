"""Which graph module a FalkorDB node runs, and whether the board may seek its top level in an
index there (R6.3h).

FalkorDB before 4.22.3 drops a range index's entries of 0 when it builds the index again from an
RDB (FalkorDB #3512), so a top level sought by ``n.gxPc = 0`` came back empty after a restart. The
version comes from ``INFO modules`` in whatever shape the client hands back; only a known one in
4.22.3 up to the 6.x line (which still drops them) is trusted. The provider reads it from the
master as it connects, waits for that read before its first top level, forgets it on a failover
and reads the new master's; every top level read walking parents on a trusted key is counted, and
logged at most once every ten minutes.
"""
import asyncio
import logging
import types

import pytest
from redis._parsers.helpers import parse_info

from backend.app.providers import shard_capacity
from backend.app.providers.falkordb_connection import FalkorDBConnConfig
from backend.app.providers.falkordb_engine import graph_module_version, keeps_index_zeros, version_name
from backend.app.providers.falkordb_provider import FalkorDBProvider

#: Each version and whether its indexes keep their zeros through a reload.
VERSIONS = {41803: False, 41811: False, 42006: False, 42201: False, 42203: True, 42206: True,
            60201: False, None: False}
COUNTER = "falkordb_roots_read_live_total"


def _text(version, graph_first=True):
    lines = ["module:name=vectorset,ver=1,api=1,filters=0,usedby=[],using=[],"
             "options=[handle-io-errors|handle-repl-async-load]"]
    if version is not None:
        graph = (f"module:name=graph,ver={version},api=1,filters=0,usedby=[],using=[],"
                 "options=[handle-io-errors]")
        lines.insert(0 if graph_first else 1, graph)
    return "# Modules\r\n" + "\r\n".join(lines) + "\r\n"


@pytest.mark.parametrize("version", list(VERSIONS))
def test_every_shape_of_an_info_reply_names_the_graph_modules_version(version):
    """Raw text holds a ``module:`` line per module, so a plain ``key:value`` parse keeps only the
    last; redis-py makes them a list; a cluster call wraps a reply in its node's name."""
    parsed = parse_info(_text(version))
    for reply in (_text(version), _text(version, graph_first=False), _text(version).encode(),
                  parsed, {"10.0.0.7:6379": parsed}, {"used_memory": 1, **parsed}):
        assert graph_module_version(reply) == version, reply


@pytest.mark.parametrize("version, keeps", list(VERSIONS.items()))
def test_only_a_known_version_from_4_22_3_below_the_6_line_keeps_index_zeros(version, keeps):
    assert keeps_index_zeros(version) is keeps


@pytest.mark.parametrize("reply", [None, "", "# Modules\r\n", {}, {"used_memory": 1}, {"modules": []},
                                   {"modules": "junk"}, {"a": {"modules": []}, "b": {"modules": []}},
                                   "module:name=graph,ver=x\r\n", ["module:name=graph,ver=42206"]])
def test_a_reply_that_names_no_graph_module_names_no_version(reply):
    assert graph_module_version(reply) is None
    assert not keeps_index_zeros(graph_module_version(reply))


def test_a_version_is_named_as_its_release():
    assert [version_name(v) for v in (41803, 42206, 60201, None)] == ["4.18.3", "4.22.6", "6.2.1", "unknown"]


def test_a_shard_reading_carries_the_version():
    class _Conn:
        connection_pool = types.SimpleNamespace(connection_kwargs={"host": "falkor", "port": 6379})

        async def info(self, *sections):
            assert "modules" in sections, sections
            return {"used_memory": 100, "maxmemory": 1000, **parse_info(_text(42206))}

    reading = asyncio.run(shard_capacity.read_shard_memory(
        types.SimpleNamespace(connection=_Conn()), mode="standalone", graph_key="g", timeout=1,
        include_config=False))
    assert (reading.source, reading.graph_module_version) == ("measured", 42206)


# ── the provider ────────────────────────────────────────────────────────────────────────────

class _Reads:
    """``read_shard_memory`` standing in for the master's: each call answers the next version,
    once its ``release`` (if any) is set."""

    def __init__(self, *versions, held=False):
        self.versions, self.held, self.calls = list(versions), held, 0
        self.release = [asyncio.Event() for _ in versions]

    async def __call__(self, db, *, mode, graph_key, timeout, **kw):
        i, self.calls = self.calls, self.calls + 1
        if self.held:
            await self.release[i].wait()
        return shard_capacity.ShardMemory("falkor:6379", 1, 2, None, 0.0, "measured",
                                          graph_module_version=self.versions[i])


def _provider(monkeypatch, reads):
    async def _no_cap(*a, **kw):
        return None

    monkeypatch.setattr(shard_capacity, "read_shard_memory", reads)
    monkeypatch.setattr(shard_capacity, "read_resultset_size", _no_cap)
    p = FalkorDBProvider(host="falkor", graph_name="g")
    p._conn_cfg = FalkorDBConnConfig(mode="standalone", host="falkor")
    p._db = types.SimpleNamespace(connection=None, select_graph=lambda name: object())
    return p


@pytest.mark.parametrize("version, keeps", list(VERSIONS.items()))
def test_the_master_is_read_as_the_provider_connects(monkeypatch, version, keeps):
    async def run():
        p = _provider(monkeypatch, _Reads(version))
        p._seed_server_limits()
        await p._server_limits_task
        return p._graph_module_version, await p._roots_by_index()

    assert asyncio.run(run()) == (version, keeps)


def test_the_first_top_level_waits_for_that_read(monkeypatch):
    """A provider's first read follows its connect at once: without the wait it would walk every
    node, at seconds on a large key, while the version is a round trip away."""
    async def run():
        reads = _Reads(42206, held=True)
        p = _provider(monkeypatch, reads)
        p._seed_server_limits()
        asked = asyncio.ensure_future(p._roots_by_index())
        await asyncio.sleep(0.05)
        waiting = not asked.done()
        reads.release[0].set()
        return waiting, await asked

    assert asyncio.run(run()) == (True, True)


def test_a_read_that_never_answers_is_waited_for_no_longer_than_it_may_take(monkeypatch):
    monkeypatch.setenv("FALKORDB_INIT_TIMEOUT", "0.05")

    async def run():
        p = _provider(monkeypatch, _Reads(42206, held=True))
        p._seed_server_limits()
        started = asyncio.get_running_loop().time()
        by_index = await p._roots_by_index()
        return by_index, asyncio.get_running_loop().time() - started

    by_index, waited = asyncio.run(run())
    assert not by_index and waited < 1.0


def _rebuilt(monkeypatch):
    from backend.app.providers import falkordb_connection

    async def _build(cfg, *, graph_name, pool_kwargs):
        return types.SimpleNamespace(connection=None, select_graph=lambda name: object()), None

    async def _close(db, pool):
        return None

    monkeypatch.setattr(falkordb_connection, "build_graph_client", _build)
    monkeypatch.setattr(falkordb_connection, "aclose_graph_client", _close)


def test_a_failover_forgets_the_old_masters_version_and_reads_the_new_ones(monkeypatch):
    _rebuilt(monkeypatch)

    async def run():
        p = _provider(monkeypatch, _Reads(41803, 42206))
        p._seed_server_limits()
        await asyncio.wait_for(p._server_limits_task, 5)
        before = (p._graph_module_version, await p._roots_by_index())
        await p._rebuild_graph_client_for_failover(p._conn_generation)
        forgotten = p._graph_module_version
        return before, forgotten, await p._roots_by_index(), p._graph_module_version

    assert asyncio.run(run()) == ((41803, False), None, True, 42206)


def test_a_read_the_failover_overtook_does_not_name_the_new_master(monkeypatch):
    """The old master's answer lands after the new one's: it is dropped."""
    _rebuilt(monkeypatch)

    async def run():
        reads = _Reads(42206, 41803, held=True)
        p = _provider(monkeypatch, reads)
        p._seed_server_limits()
        old = p._server_limits_task
        await asyncio.sleep(0)
        await p._rebuild_graph_client_for_failover(p._conn_generation)
        reads.release[1].set()
        await asyncio.wait_for(p._server_limits_task, 5)     # the new master: 4.18.3
        reads.release[0].set()
        await asyncio.wait_for(old, 5)                       # the old one's 4.22.6 lands last
        return p._graph_module_version, await p._roots_by_index()

    assert asyncio.run(run()) == (41803, False)


def test_a_top_level_read_walking_parents_is_counted_each_time_and_logged_every_ten_minutes(
        monkeypatch, caplog):
    from backend.app.jobs import metrics
    from backend.app.providers import falkordb_provider

    counted = []
    monkeypatch.setattr(metrics, "increment", lambda name, value=1.0, **labels: counted.append((name, labels)))
    clock = [1000.0]
    monkeypatch.setattr(falkordb_provider.time, "monotonic", lambda: clock[0])
    p = FalkorDBProvider(host="falkor", graph_name="g")
    with caplog.at_level(logging.WARNING, logger="backend.app.providers.falkordb_provider"):
        p._note_roots_read_live()                        # nothing read yet
        p._graph_module_version = 41803
        clock[0] += 599
        p._note_roots_read_live()
        clock[0] += 2
        p._note_roots_read_live()
    assert counted == [(COUNTER, {"reason": "unknown"}), (COUNTER, {"reason": "unverified"}),
                       (COUNTER, {"reason": "unverified"})]
    logged = [r.getMessage() for r in caplog.records if COUNTER in r.getMessage()]
    assert len(logged) == 2, logged
    assert "could not be read" in logged[0] and "runs FalkorDB 4.18.3" in logged[1], logged
    assert all("Upgrade FalkorDB to 4.22.6" in m for m in logged)
