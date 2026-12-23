"""The Types tab's counts, read live (R6.3e). FalkorDB counts each label without a scan; a draft (a
fork, a revision) puts its own changes on top of its base's counts; ``GET /types/counts`` serves
them, and says null where the provider can't count cheaply, so the client reads the statistics as
before; and the statistics' tag count comes back as one row, whatever the graph's size."""
import asyncio
import types

import pytest
from httpx import AsyncClient

from backend.app.providers import draft_overlay_provider as dop
from backend.app.providers.draft_overlay_provider import DraftOverlayProvider
from backend.app.providers.falkordb_provider import FalkorDBProvider
from backend.app.services.context_engine import ContextEngine
from backend.common.models.graph import TypeCounts


def _run(coro):
    return asyncio.run(coro)


async def _connected():
    return None


# ── FalkorDB ─────────────────────────────────────────────────────────────────────────────────

def _falkor(labels, counts):
    """A provider over a graph holding ``labels`` (the catalogue), ``counts`` entities each, and
    the statements it was asked."""
    p = FalkorDBProvider(host="x", graph_name="g")
    asked = []

    async def tolerant(cypher, params=None, *, timeout=None, op=None):
        asked.append(cypher)
        if cypher.startswith("CALL db.labels()"):
            return types.SimpleNamespace(result_set=[[label] for label in labels])
        return types.SimpleNamespace(result_set=[[counts.get(cypher.split("`")[1], 0)]])

    p._ensure_connected = _connected
    p._ro_query_tolerant = tolerant
    return p, asked


def test_falkordb_counts_each_label_without_a_scan_leaving_out_its_own_labels_and_the_empty():
    p, asked = _falkor(["Domain", "Table", "_GVHelperMeta", "Ghost"],
                       {"Domain": 3, "Table": 40, "_GVHelperMeta": 1})
    assert _run(p.count_entity_types()) == TypeCounts(counts={"Domain": 3, "Table": 40})
    # Each count in the bare form FalkorDB answers from its label matrix: nothing projected beside
    # it, which would make it a scan. The projector's own label is never asked.
    assert sorted(asked[1:]) == ["MATCH (n:`Domain`) RETURN count(n)",
                                 "MATCH (n:`Ghost`) RETURN count(n)",
                                 "MATCH (n:`Table`) RETURN count(n)"]


def test_falkordb_counts_an_empty_graph_as_no_types():
    p, _ = _falkor([], {})
    assert _run(p.count_entity_types()) == TypeCounts(counts={})


# ── a draft over main ────────────────────────────────────────────────────────────────────────

class _Main:
    """Main's counts, and the type each entity it holds is (an urn it can't look up is left out
    of its answer: unknown, not absent)."""

    def __init__(self, counts, held=None, approximate=False, unknown=()):
        self.counts, self.held, self.approximate, self.unknown = counts, held or {}, approximate, set(unknown)
        self.looked_up = []

    def set_containment_edge_types(self, *a, **k):
        pass

    async def count_entity_types(self):
        return None if self.counts is None else TypeCounts(counts=dict(self.counts),
                                                           approximate=self.approximate)

    async def resolve_identities(self, urns):
        self.looked_up.append(sorted(urns))
        return {u: ({"type": self.held[u], "name": u} if u in self.held else None)
                for u in urns if u not in self.unknown}


class _Svc:
    def __init__(self, delta):
        self._delta = delta
        self._version = object()                 # each stub is its own draft: no shared cached delta

    async def overlay_version(self, *, graph_id, branch_id):
        return (self._version,)

    async def branch_overlay_delta(self, *, graph_id, branch_id):
        return self._delta

    async def overlay_payloads(self, *, graph_id, branch_id, entity_ids):
        return []


def _draft(main, *, new=(), changed=(), removed=()):
    """A draft over ``main`` that creates ``new`` and changes ``changed`` ((urn, type) each), and
    removes ``removed``."""
    delta = {
        "nodesUpsert": [{"urn": u, "entityType": t, "displayName": u} for u, t in (*new, *changed)],
        "nodesNew": [u for u, _ in new],
        "nodesRemove": [{"urn": u, "entityId": f"e-{u}"} for u in removed],
        "edgesUpsert": [], "edgesRemove": [],
    }
    return DraftOverlayProvider(main, svc=_Svc(delta), graph_id="g", branch_id="d")


def test_a_draft_without_changes_counts_as_main_does():
    main = _Main({"system": 5, "table": 40})
    assert _run(_draft(main).count_entity_types()) == TypeCounts(counts={"system": 5, "table": 40})
    assert main.looked_up == []


def test_a_draft_counts_what_it_created_under_its_type_and_what_it_removed_off_its_type_in_main():
    main = _Main({"system": 5, "table": 40, "column": 1}, held={"t1": "table", "t2": "table", "c1": "column"})
    got = _run(_draft(main, new=[("s9", "system"), ("v1", "view")],
                      removed=["t1", "t2", "c1", "gone"]).count_entity_types())
    # The column type's last entity went: the type is left out, as main leaves out an empty one.
    assert got == TypeCounts(counts={"system": 6, "table": 38, "view": 1})
    assert main.looked_up == [["c1", "gone", "t1", "t2"]]


def test_a_draft_that_changes_an_entity_main_holds_counts_approximately():
    # It may have retyped it: counted where main holds it, as a type's pages list it.
    main = _Main({"system": 5, "table": 40})
    got = _run(_draft(main, new=[("s9", "system")], changed=[("t1", "view")]).count_entity_types())
    assert got == TypeCounts(counts={"system": 6, "table": 40}, approximate=True)


def test_removals_past_the_bound_are_not_looked_up_and_the_counts_say_so(monkeypatch):
    monkeypatch.setattr(dop, "_COUNT_REMOVED_MAX", 2)
    main = _Main({"table": 40}, held={"t1": "table", "t2": "table", "t3": "table"})
    got = _run(_draft(main, removed=["t1", "t2", "t3"]).count_entity_types())
    assert got == TypeCounts(counts={"table": 40}, approximate=True)
    assert main.looked_up == []


def test_a_removal_main_could_not_look_up_makes_the_counts_approximate():
    main = _Main({"table": 40}, held={"t1": "table", "t2": "table"}, unknown={"t2"})
    got = _run(_draft(main, removed=["t1", "t2"]).count_entity_types())
    assert got == TypeCounts(counts={"table": 39}, approximate=True)


def test_a_fork_counted_approximately_stays_approximate_under_its_draft():
    main = _Main({"system": 5}, approximate=True)
    assert _run(_draft(main, new=[("s9", "system")]).count_entity_types()) == TypeCounts(
        counts={"system": 6}, approximate=True)


def test_a_draft_over_a_main_that_cant_count_cheaply_says_none():
    class _Postgres(_Main):
        count_entity_types = None
    assert _run(_draft(_Main(None), new=[("s9", "system")]).count_entity_types()) is None
    assert _run(_draft(_Postgres({}), new=[("s9", "system")]).count_entity_types()) is None


# ── the engine, and GET /types/counts ────────────────────────────────────────────────────────

def test_the_engine_answers_none_where_its_provider_cant_count_cheaply():
    class _Counting:
        async def count_entity_types(self):
            return TypeCounts(counts={"table": 2})

    assert _run(ContextEngine(provider=_Counting()).count_entity_types()) == TypeCounts(counts={"table": 2})
    assert _run(ContextEngine(provider=object()).count_entity_types()) is None


class _Engine:
    def __init__(self):
        self.answer = None
        self.provider = None

    async def count_entity_types(self):
        return self.answer


@pytest.fixture
async def counts_client(test_client: AsyncClient):
    from backend.app.main import app
    from backend.app.api.v1.endpoints.graph import get_context_engine

    engine = _Engine()

    async def _override():
        return engine

    app.dependency_overrides[get_context_engine] = _override
    yield test_client, engine
    app.dependency_overrides.pop(get_context_engine, None)


async def test_the_endpoint_serves_the_counts(counts_client):
    client, engine = counts_client
    engine.answer = TypeCounts(counts={"table": 40, "system": 6}, approximate=True)
    resp = await client.get("/api/v1/test-ws/graph/types/counts")
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"counts": {"table": 40, "system": 6}, "approximate": True}


async def test_the_endpoint_says_null_where_the_provider_cant_count_cheaply(counts_client):
    client, _ = counts_client
    resp = await client.get("/api/v1/test-ws/graph/types/counts")
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"counts": None, "approximate": False}


# ── the statistics' tags ─────────────────────────────────────────────────────────────────────

def test_the_statistics_count_tags_from_one_row_of_groups():
    p = FalkorDBProvider(host="x", graph_name="g")
    p._ensure_connected = _connected
    p._SCHEMA_CACHE_TTL = 0
    asked = []

    async def ro(cypher, params=None, timeout=None, op=None):
        asked.append(cypher)
        if "labels(n)[0]" in cypher:
            return types.SimpleNamespace(result_set=[["Table", 17, ["a"]]])
        if "collect([t, c])" in cypher:
            # One row: each stored tag list once, with how many entities carry it.
            return types.SimpleNamespace(result_set=[[[['["pii", "gold"]', 10], ['["gold"]', 5],
                                                       ['not json', 2]]]])
        return types.SimpleNamespace(result_set=[])

    p._ro_query = ro
    stats = _run(p.get_schema_stats(bypass_cache=True))
    assert {t.tag: t.count for t in stats.tag_stats} == {"pii": 10, "gold": 15}
    tag_query = next(c for c in asked if "n.tags" in c)
    assert "count(*)" in tag_query and "RETURN collect(" in tag_query
