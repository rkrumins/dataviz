"""The watermark's ``helpers``: whether reads of a graph's key take the board's stored helpers
(R6.2), from the key's stamp and the ontology's containment types (``board_helpers.helpers_ready``).
"""
import asyncio
from types import SimpleNamespace

import pytest

from backend.app.api.v1.endpoints import versioning as V
from backend.app.services import projection_target
from backend.app.services.versioning.board_helpers import HELPERS_VERSION, STAMP_READ, Helpers

TYPES = ["contains", "HAS_SCHEMA"]
H = Helpers.of(TYPES)
_MISSING = "Invalid graph operation on empty key"


def _stamp_row(**kw):
    s = {"v": HELPERS_VERSION, "d": H.digest, "ready": True, "dirty": False, "cursor": None,
         "epoch": "e1", **kw}
    return [s["v"], s["d"], s["ready"], s["dirty"], s["cursor"], s["epoch"]]


class _Key:
    """A key's handle: its stamp (a row; None, no stamp), read read-only; ``missing``, no key."""

    def __init__(self, row=None, missing=False, hang=False):
        self.row, self.missing, self.hang = row, missing, hang
        self.asked = []

    async def ro_query(self, cypher, params=None, timeout=None):
        self.asked.append(("ro", cypher))
        if self.hang:
            await asyncio.sleep(10)
        if self.missing:
            raise RuntimeError(_MISSING)
        assert cypher == STAMP_READ
        return SimpleNamespace(result_set=[] if self.row is None else [self.row])

    async def query(self, cypher, params=None, timeout=None):
        raise AssertionError("the watermark wrote to a key")


class _Svc:
    def __init__(self, wm):
        self.wm = wm

    async def projection_watermark(self, graph_id):
        return dict(self.wm)


def _wm(**kw):
    return {"committed": 7, "projected": 7, "fresh": True, "status": "idle",
            "read_route": {"main": "falkordb", "drafts": "overlay"}, "falkor_provider": None,
            "falkor_graph_name": "k1", "owns_falkor_graph": True, **kw}


@pytest.fixture
def world(monkeypatch):
    """The key and the containment types the watermark reads; what it asked for."""
    state = SimpleNamespace(key=_Key(_stamp_row()), types=list(TYPES), opened=[])

    def factory(name, provider=None):
        state.opened.append((name, provider))
        return state.key

    async def types(svc, graph_id):
        return state.types

    monkeypatch.setattr(V, "get_falkor_read_factory", lambda: factory)
    monkeypatch.setattr(projection_target, "resolve_containment_edge_types", types)
    monkeypatch.delenv("GRAPH_HELPERS_READS", raising=False)
    return state


async def _helpers(wm):
    out = await V.get_watermark("ws1", "g1", _user=None, _meta={}, svc=_Svc(wm), session=None)
    return out.model_dump(by_alias=True)["helpers"]


async def test_a_key_whose_stamp_trusts_them_is_read_with_them(world):
    assert await _helpers(_wm()) == {"ready": True, "version": HELPERS_VERSION}
    assert world.opened == [("k1", None)]
    assert [kind for kind, _ in world.key.asked] == ["ro"]


@pytest.mark.parametrize("row, types", [
    (_stamp_row(dirty=True), TYPES),
    (_stamp_row(ready=False, cursor=40), TYPES),
    (_stamp_row(), ["CONTAINS"]),
    (_stamp_row(), None),
], ids=["dirty", "being written", "types changed", "types not read"])
async def test_a_key_whose_stamp_does_not_trust_them_is_read_live(world, row, types):
    world.key, world.types = _Key(row), types
    assert await _helpers(_wm()) == {"ready": False, "version": HELPERS_VERSION}


async def test_the_operators_switch_turns_them_off(world, monkeypatch):
    monkeypatch.setenv("GRAPH_HELPERS_READS", "0")
    assert await _helpers(_wm()) == {"ready": False, "version": HELPERS_VERSION}


async def test_a_key_with_no_stamp_has_no_version(world):
    world.key = _Key(None)
    assert await _helpers(_wm()) == {"ready": False, "version": None}


@pytest.mark.parametrize("wm", [_wm(owns_falkor_graph=False), _wm(falkor_graph_name=None)],
                         ids=["a customer's key", "no key"])
async def test_a_key_that_is_not_the_platforms_is_never_read(world, wm):
    assert await _helpers(wm) == {"ready": False, "version": None}
    assert world.opened == []


async def test_a_fork_reads_its_roots(world):
    assert await _helpers(_wm(reads_through="g0")) is None
    assert world.opened == []


async def test_a_key_that_is_not_there_is_never_made(world):
    world.key = _Key(missing=True)
    assert await _helpers(_wm()) == {"ready": False, "version": None}
    assert [kind for kind, _ in world.key.asked] == ["ro"]


async def test_a_key_that_does_not_answer_in_time_answers_without_them(world, monkeypatch):
    monkeypatch.setattr(V, "_HELPERS_READ_S", 0.05)
    world.key = _Key(hang=True)
    assert await _helpers(_wm()) == {"ready": False, "version": None}


async def test_no_falkordb_answers_without_them(world, monkeypatch):
    monkeypatch.setattr(V, "get_falkor_read_factory", lambda: None)
    assert await _helpers(_wm()) == {"ready": False, "version": None}
