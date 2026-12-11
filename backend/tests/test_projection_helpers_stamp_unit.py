"""A key a newer build wrote, with the Graph board's stored helpers, is safe to project here.

Newer builds keep the board's helpers on the nodes of a key the platform owns (``gxCc``, ``gxPc``,
``gxGen``, ``gxAlt``: ``derived_artifacts.HELPER_NODE_KEYS``), with one stamp node
(``_GVHelperMeta``) that says whether readers may trust them. This build keeps none. A key such a
build wrote can come back to it (a UAT deployment going back to main, a production rollback), and
then:

* the verify must not count the stamp as an entity: one extra marks the graph unpublished, and its
  reads go to Postgres until it is rebuilt by hand (``reconcile.falkor_counts``);
* a pass must never remove the helpers as user properties its payload no longer has;
* a pass marks the stamp dirty before it writes a key the platform owns, so the newer build, back
  again, counts live and writes the helpers whole instead of trusting counts this one left stale.

Pure unit tests (fakes). ``integration/test_board_helpers_tolerated_live.py`` runs the same
against Postgres and a real FalkorDB.
"""
import asyncio
from types import SimpleNamespace

import pytest

from backend.app.services.versioning import reconcile
from backend.app.services.versioning.projection import (
    FalkorProjector,
    _projector_owned_property_names,
)
from backend.common.derived_artifacts import (
    DERIVED_LABELS,
    HELPER_META_LABEL,
    HELPER_META_MARK_DIRTY,
    HELPER_NODE_KEYS,
)
from backend.tests.test_projection_foreign_key_guard import (
    _PS,
    _projector,
    _stub_counts,
    _stub_sweep,
    _stub_window,
)


class _Counts:
    """Answers each count statement the verify sends."""

    def __init__(self, counts):
        self.counts = counts

    async def query(self, cypher, params=None, **_):
        return SimpleNamespace(result_set=[[self.counts.get(cypher, 0)]])


class _Keys:
    """Answers the removal read with the keys of the nodes it holds; records what is sent."""

    def __init__(self, nodes=None):
        self.nodes = nodes or {}
        self.sent = []

    async def query(self, cypher, params=None, **_):
        self.sent.append(cypher)
        rows = [[u, list(self.nodes[u]), None, None]
                for u in (params or {}).get("urns") or () if u in self.nodes]
        return SimpleNamespace(result_set=rows)


def test_the_verify_does_not_count_the_stamp():
    """Five nodes in the key, one of them the stamp: four entities, as Postgres holds."""
    client = _Counts({"MATCH (n) RETURN count(n) AS c": 5,
                      f"MATCH (n:`{HELPER_META_LABEL}`) RETURN count(n) AS c": 1,
                      "MATCH ()-[r]->() RETURN count(r) AS c": 3})
    assert HELPER_META_LABEL in DERIVED_LABELS
    assert asyncio.run(reconcile.falkor_counts(client)) == (4, 3)


@pytest.mark.asyncio
async def test_a_rewrite_never_removes_the_helpers():
    """The removal read finds the helpers on the node. They are the platform's, so only the user
    property the payload no longer has goes."""
    client = _Keys({"u1": {"urn": "u1", "displayName": "A", "owner": "ana", "gxCc": 3, "gxPc": 1,
                           "gxGen": 912_004, "gxAlt": "ledger entries"}})
    chunk = [{"urn": "u1", "nativeProps": {}}]
    await FalkorProjector.__new__(FalkorProjector)._mark_removed_properties(
        client, "Dataset", chunk, _projector_owned_property_names())
    assert chunk[0]["gone"] == {"owner": None}
    assert set(HELPER_NODE_KEYS) <= _projector_owned_property_names()


@pytest.mark.asyncio
async def test_the_mark_is_one_statement_that_changes_only_a_stamp():
    """Where the key holds no stamp, it matches nothing and writes nothing."""
    client = _Keys()
    await FalkorProjector.__new__(FalkorProjector)._doubt_helpers(client)
    assert client.sent == [HELPER_META_MARK_DIRTY]
    assert HELPER_META_MARK_DIRTY.startswith(f"MATCH (m:{HELPER_META_LABEL}) SET ")
    assert "m.gxDirty = true" in HELPER_META_MARK_DIRTY


def _pass(monkeypatch, *, owns):
    """One full pass into a key holding what Postgres holds; its reconcile writes nothing. The
    queries it sent, with ``<writes>`` where the reconcile's writes would go."""
    proj, _, client = _projector(ps=_PS(projected=0, target=2, owns=owns))

    async def reconcile_in_place(*a, **kw):
        client.queries.append("<writes>")
        return {"writes": 0, "rollups": "none"}

    _stub_window(monkeypatch, proj, reconcile_in_place)
    _stub_counts(monkeypatch, proj, (1, 0), (1, 0))
    _stub_sweep(monkeypatch, proj)
    out = asyncio.run(proj.project_graph("g1"))
    assert out.get("verify_error") is None and out["projected"] == 2, out
    return client.queries


def test_a_pass_on_a_key_the_platform_owns_marks_the_stamp_before_it_writes(monkeypatch):
    sent = _pass(monkeypatch, owns=True)
    assert sent.count(HELPER_META_MARK_DIRTY) == 1, sent
    assert sent.index(HELPER_META_MARK_DIRTY) < sent.index("<writes>"), sent


def test_a_pass_on_a_customers_key_sends_no_mark(monkeypatch):
    """Nothing of the platform's goes into a key it did not mint."""
    sent = _pass(monkeypatch, owns=False)
    assert "<writes>" in sent and HELPER_META_MARK_DIRTY not in sent, sent
