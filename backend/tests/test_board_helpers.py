"""The board's stored helpers (R6.1b): which relationships contain, the shape of every statement
the projector sends with them, the shape it sends without, and how a pass decides.

Without helpers each builder gives exactly the statement it gave before them: a customer's key,
and an owned key whose containment types could not be read, are written as they always were.
The "as before" texts below pin that. That the statements keep the counts against a real FalkorDB
is the live churn test's (``tests/integration/test_board_helpers_live.py``)."""
from __future__ import annotations

import ast
import asyncio
import contextlib
import dataclasses
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.app.services.versioning import config
from backend.app.services.versioning import projection as P
from backend.app.services.versioning import reconcile
from backend.app.services.versioning.board_helpers import (
    DOUBT_OTHER, EDGE_CREATED, HELPERS, HELPERS_VERSION, MARK_DIRTY, NODE_CREATED, STAMP_HELD_S,
    Helpers, Stamp, edge_deleted, edge_fresh, helpers_ready, hub_page_deleted, loose_deleted,
    node_released, parents_moved, spelling_key, turned,
)

H = Helpers.of(["CONTAINS", "has_schema", "contains"])
T = "['CONTAINS', 'HAS_SCHEMA']"
#: How many containment relationships join ``a`` to ``b``, read before a statement writes.
JOINING = f"size([(a)-[o]->(b) WHERE toUpper(type(o)) IN {T} | 1])"


def _released(last):
    return (f"SET a.gxGen = a.gxGen + 1, a.gxCc = a.gxCc - CASE WHEN {last} THEN 1 ELSE 0 END, "
            f"b.gxPc = b.gxPc - CASE WHEN {last} THEN 1 ELSE 0 END")


#: Relationships of any type deleted, grouped by their two nodes.
GROUPED = (f"WITH a, b, rs, size([x IN rs WHERE toUpper(type(x)) IN {T}]) AS gone, "
           f"{JOINING} AS held FOREACH (x IN rs | DELETE x) "
           f"FOREACH (_ IN CASE WHEN gone > 0 THEN [1] ELSE [] END | {_released('gone >= held')})")


# --- Which relationships contain -------------------------------------------------------------- #

def test_containment_types_are_matched_without_case_in_the_keys_spelling():
    assert H.containment == ("CONTAINS", "HAS_SCHEMA")
    assert H.contains("CONTAINS") and H.contains("`contains`") and H.contains("Has_Schema")
    assert H.contains("has-schema")             # an owned key spells it with an underscore
    assert not H.contains("FLOWS_TO")
    assert H.types == T


@pytest.mark.parametrize("t", ["contains", "HAS_COLUMN", "has-column", "Has Column", "`CONTAINS`",
                               "a.b/c", "Ünïcode_ß", "数据", "", "123", None])
def test_the_spelling_key_is_reconciles(t):
    assert spelling_key(t) == reconcile.spelling_key(t)


def test_the_digest_follows_the_types_and_the_version():
    assert H.digest == Helpers.of(["has_schema", "CONTAINS"]).digest
    assert H.digest != Helpers.of(["CONTAINS"]).digest
    assert len(H.digest) == 16 and HELPERS_VERSION == 2


# --- Without helpers: every statement as before ----------------------------------------------- #

_NODE_SET = (
    "SET n += item.gone SET n.entityId = item.entityId, n.displayName = item.displayName, "
    "n.qualifiedName = item.qualifiedName, n.description = item.description, n.tags = item.tags, "
    "n.layerAssignment = item.layerAssignment, n.childCount = item.childCount, "
    "n.sourceSystem = item.sourceSystem, n.lastSyncedAt = item.lastSyncedAt, "
    "n.propertiesRaw = item.propertiesRaw, n.level = coalesce(item.level, n.level), "
    "n.searchableText = item.searchableText, n.gvHash = item.gvHash, ")
_EDGE_SET = ("SET r += item.gone SET r.id = item.eid, r.confidence = item.conf, "
             "r.properties = item.props, r.gvHash = item.gvHash SET r += item.nativeProps "
             "RETURN count(DISTINCT item.eid)")
_BETWEEN = ("MATCH (a:Domain {urn: item.src}) MATCH (b:Table {urn: item.tgt}) "
            "WITH item, a, b MATCH (a)-[r:CONTAINS]->(b) ")

AS_BEFORE = {
    "node merge": (lambda h: P._node_merge_cypher("Table", h),
                   "UNWIND $batch AS item MERGE (n:Table {urn: item.urn}) " + _NODE_SET
                   + "n += item.nativeProps REMOVE n.properties"),
    "edge merge": (lambda h: P._edge_merge_cypher("CONTAINS", "Domain", "Table", helpers=h),
                   "UNWIND $batch AS item MATCH (a:Domain {urn: item.src}) "
                   "MATCH (b:Table {urn: item.tgt}) MERGE (a)-[r:CONTAINS]->(b) " + _EDGE_SET),
    "edge delete by id": (lambda h: P._delete_edge_ids_cypher("`CONTAINS`", "Domain", "Table", h),
                          "UNWIND $batch AS it MATCH (a:Domain {urn: it.src}) "
                          "MATCH (b:Table {urn: it.tgt}) WITH it, a, b "
                          "MATCH (a)-[r:`CONTAINS`]->(b) WHERE id(r) = it.rid DELETE r"),
    "edge delete by key": (lambda h: P._delete_edges_by_key_cypher("CONTAINS", "Domain", "Table", h),
                           "UNWIND $batch AS item " + _BETWEEN + "DELETE r"),
    "edge delete": (lambda h: P._delete_edges_cypher("CONTAINS", "Domain", "Table", h),
                    "UNWIND $batch AS item " + _BETWEEN
                    + "WHERE toString(r.id) IN [item.eid, item.pid] DELETE r"),
    "loose edge delete": (lambda h: P._delete_loose_edges_cypher(h),
                          "UNWIND $ids AS i MATCH ()-[r]->() WHERE id(r) = i DELETE r"),
    "node delete": (lambda h: P._delete_nodes_cypher("Table", h),
                    "UNWIND $urns AS u MATCH (n:Table {urn: u}) DETACH DELETE n"),
    "node delete by id": (lambda h: P._delete_nodes_by_id_cypher(h),
                          "UNWIND $ids AS i MATCH (n) WHERE id(n) = i DETACH DELETE n"),
    "node delete by pair": (lambda h: P._delete_nodes_by_pair_cypher("Table", h),
                            "UNWIND $pairs AS p MATCH (n:Table {urn: p.urn}) "
                            "WHERE n.entityId = p.eid DETACH DELETE n"),
}


@pytest.mark.parametrize("name", AS_BEFORE)
def test_without_helpers_every_statement_is_as_before(name):
    build, before = AS_BEFORE[name]
    assert build(None) == before


@pytest.mark.parametrize("build", [
    lambda h: P._edge_merge_cypher("FLOWS_TO", "Table", "Table", helpers=h),
    lambda h: P._delete_edges_cypher("FLOWS_TO", "Table", "Table", h),
    lambda h: P._delete_edges_by_key_cypher("FLOWS_TO", "Table", "Table", h),
    lambda h: P._delete_edge_ids_cypher("`FLOWS_TO`", "Table", "Table", h),
])
def test_a_relationship_that_does_not_contain_is_written_as_before(build):
    assert build(H) == build(None)


@pytest.mark.parametrize("build", [
    lambda h: P._delete_loose_edges_cypher(h),
    lambda h: P._delete_nodes_cypher("Table", h),
    lambda h: P._delete_nodes_by_id_cypher(h),
    lambda h: P._delete_nodes_by_pair_cypher("Table", h),
    lambda h: P._edge_merge_cypher("CONTAINS", "Domain", "Table", helpers=h),
])
def test_with_no_containment_types_nothing_is_counted(build):
    assert build(Helpers.of([])) == build(None)


# --- With helpers ----------------------------------------------------------------------------- #

def test_the_node_merge_starts_counts_keeps_words_and_moves_parents_on_a_rename():
    kept = P._node_merge_cypher("Table", H)
    assert kept == ("UNWIND $batch AS item MERGE (n:Table {urn: item.urn}) " + NODE_CREATED
                    + "WITH n, item, n.displayName AS was " + _NODE_SET
                    + "n.gxAlt = item.gxAlt, n += item.nativeProps REMOVE n.properties"
                    + " WITH n, was WHERE coalesce(was, '') <> coalesce(n.displayName, '') "
                    + parents_moved(H))
    assert NODE_CREATED == ("ON CREATE SET n.gxCc = 0, n.gxPc = 0, "
                            "n.gxGen = toInteger(rand() * 1000000000) ")
    assert parents_moved(H) == (f"MATCH (gp)-[gr]->(n) WHERE toUpper(type(gr)) IN {T} "
                                "SET gp.gxGen = gp.gxGen + 1")


def test_with_no_containment_types_a_node_still_starts_its_counts_and_keeps_its_words():
    kept = P._node_merge_cypher("Table", Helpers.of([]))
    assert NODE_CREATED in kept and "n.gxAlt = item.gxAlt, " in kept
    assert " AS was " not in kept and "gxGen + 1" not in kept


def test_a_containment_merge_counts_a_child_only_where_it_makes_the_first_relationship_to_it():
    kept = P._edge_merge_cypher("CONTAINS", "Domain", "Table", helpers=H)
    assert kept == ("UNWIND $batch AS item MATCH (a:Domain {urn: item.src}) "
                    "MATCH (b:Table {urn: item.tgt}) " + edge_fresh(H)
                    + "MERGE (a)-[r:CONTAINS]->(b) " + EDGE_CREATED + _EDGE_SET)
    # Whether anything joined the two yet is read before the MERGE writes: a relationship of a
    # second containment type between them gives no second child, and a re-sent row makes none.
    assert edge_fresh(H) == f"WITH item, a, b, {JOINING} = 0 AS fresh "
    assert EDGE_CREATED == ("ON CREATE SET a.gxGen = a.gxGen + 1, "
                            "a.gxCc = a.gxCc + CASE WHEN fresh THEN 1 ELSE 0 END, "
                            "b.gxPc = b.gxPc + CASE WHEN fresh THEN 1 ELSE 0 END ")
    # What ``count_landed`` reads is still the statement's one return.
    assert kept.endswith("RETURN count(DISTINCT item.eid)")
    # Another containment type, spelled as an owned key spells it.
    assert EDGE_CREATED in P._edge_merge_cypher("HAS_SCHEMA", "Table", "Schema", helpers=H)


@pytest.mark.parametrize("name", ["edge delete by id", "edge delete by key", "edge delete"])
def test_a_containment_delete_takes_each_relationship_once_and_counts_the_last_between_two(name):
    build, before = AS_BEFORE[name]
    assert build(H) == before.removesuffix("DELETE r") + edge_deleted(H)
    # Grouped by the two nodes, and how many joined them read before any is deleted.
    assert edge_deleted(H) == (
        "WITH DISTINCT a, r, b WITH a, b, collect(r) AS rs "
        f"WITH a, b, rs, {JOINING} AS held "
        f"FOREACH (x IN rs | DELETE x) {_released('size(rs) >= held')}")


def test_a_loose_delete_counts_only_the_relationships_that_contain():
    assert P._delete_loose_edges_cypher(H) == (
        "UNWIND $ids AS i MATCH (a)-[r]->(b) WHERE id(r) = i " + loose_deleted(H))
    assert loose_deleted(H) == "WITH DISTINCT a, r, b WITH a, b, collect(r) AS rs " + GROUPED


@pytest.mark.parametrize("name", ["node delete", "node delete by id", "node delete by pair"])
def test_a_node_delete_releases_its_containment_first(name):
    build, before = AS_BEFORE[name]
    assert build(H) == before.removesuffix("DETACH DELETE n") + node_released(H) + "DETACH DELETE n"
    # Each parent and child once, however many relationships join it to the node.
    assert node_released(H) == (
        f"WITH n OPTIONAL MATCH (gp)-[gr]->(n) WHERE toUpper(type(gr)) IN {T} "
        "WITH n, collect(DISTINCT gp) AS gps "
        f"OPTIONAL MATCH (n)-[gs]->(gc) WHERE toUpper(type(gs)) IN {T} "
        "WITH n, gps, collect(DISTINCT gc) AS gcs "
        "FOREACH (x IN gps | SET x.gxCc = x.gxCc - 1, x.gxGen = x.gxGen + 1) "
        "FOREACH (y IN gcs | SET y.gxPc = y.gxPc - 1) ")


def test_a_hubs_page_counts_the_last_containment_between_two():
    assert hub_page_deleted(H) == (
        "MATCH (n)-[r]-() WITH DISTINCT r LIMIT $k "
        "WITH r, startNode(r) AS a, endNode(r) AS b WITH a, b, collect(r) AS rs " + GROUPED)


# --- The pass ------------------------------------------------------------------------------- #

class _Client:
    """A FalkorDB graph handle that records what it is sent. A mark answers whether it turned a
    stamp readers trusted (``was``); with None, the key has no stamp, and it answers nothing."""

    def __init__(self, was=None):
        self.sent, self.was = [], was

    async def query(self, cypher, params=None, timeout=None):
        self.sent.append((cypher, params))
        marked = cypher in (MARK_DIRTY, DOUBT_OTHER) and self.was is not None
        return SimpleNamespace(result_set=[[self.was]] if marked else [])


def _projector(resolver=None, session=None):
    return P.FalkorProjector(lambda *a, **k: None, session_factory=session,
                             containment_resolver=resolver)


def _run(make):
    """Runs a coroutine in a context of its own, so a helper set inside it ends with it."""
    return asyncio.run(make())


async def _types(svc, graph_id):
    return ["contains", "HAS_SCHEMA"]


async def _none(svc, graph_id):
    return None


async def _empty(svc, graph_id):
    return []


async def _fails(svc, graph_id):
    raise RuntimeError("ontology service down")


def test_a_pass_keeps_the_helpers_of_the_types_its_resolver_reads(caplog):
    async def resolve(resolver):
        return await _projector(resolver)._resolve_helpers("g1")

    assert _run(lambda: resolve(None)) is None                    # a projector the app did not build
    assert _run(lambda: resolve(_types)) == H
    assert _run(lambda: resolve(_empty)) == Helpers(())          # kept, nothing counted
    assert _run(lambda: resolve(_none)) is None                  # could not be read
    with caplog.at_level(logging.WARNING):
        assert _run(lambda: resolve(_fails)) is None
    assert "without the board's helpers" in caplog.text


@pytest.mark.parametrize("resolver, helpers, whole, sent", [
    (None, None, False, []),            # a projector the app did not build touches no stamp
    (None, None, True, []),
    (_types, None, False, [(MARK_DIRTY, None)]),          # an owned key written without them
    # A window that keeps them doubts only a stamp of other ones: the ontology's containment
    # changed since it was made.
    (_types, H, False, [(DOUBT_OTHER, {"d": H.digest})]),
    (_types, H, True, [(MARK_DIRTY, None)]),              # a full replay rewrites the key whole
])
def test_a_pass_that_cannot_keep_the_helpers_marks_them_dirty(resolver, helpers, whole, sent):
    client = _Client()

    async def doubt():
        HELPERS.set(helpers)
        await _projector(resolver)._doubt_helpers(client, whole=whole)

    _run(doubt)
    assert client.sent == sent


@pytest.fixture
def bumps(monkeypatch):
    from backend.app.providers import graph_generation
    seen = []

    async def bump(name, *, reason, redis_client=None):
        seen.append((name, reason))

    monkeypatch.setattr(graph_generation, "bump_graph_generation", bump)
    return seen


@pytest.fixture
def told(monkeypatch):
    seen = []

    async def tell(self, name, graph_id, *, reason):
        seen.append((name, graph_id, reason))

    monkeypatch.setattr(P.FalkorProjector, "tell_readers", tell)
    return seen


@pytest.mark.parametrize("whole, helpers", [(True, H), (False, None), (False, H)],
                         ids=["whole", "without them", "other ones"])
@pytest.mark.parametrize("was", [True, False, None], ids=["trusted", "doubted", "no stamp"])
def test_a_mark_that_turns_a_stamp_readers_trusted_tells_them(told, whole, helpers, was):
    """A stamp readers trusted, once marked, is doubted: they are told (``tell_readers``). A stamp
    already doubted, or none, needs nothing; nor a key built beside the live one (no name), which
    no one reads before the switch — and the switch moves its generation."""
    async def doubt(name):
        HELPERS.set(helpers)
        await _projector(_types)._doubt_helpers(_Client(was), whole=whole, name=name,
                                                graph_id="g1")

    _run(lambda: doubt(None))
    assert told == []
    _run(lambda: doubt("k1"))
    assert told == ([("k1", "g1", "board helpers doubted")] if was else [])


def _rows_session(row=None, fails=None):
    """A session factory whose reads answer one graph row (workspace, data source)."""
    async def execute(stmt):
        if fails is not None:
            raise fails
        return SimpleNamespace(first=lambda: row)

    @contextlib.asynccontextmanager
    async def session():
        yield SimpleNamespace(execute=execute)

    return session


@pytest.fixture
def cache(monkeypatch):
    from backend.app.services import graph_cache
    dropped = []

    class _Cache:
        async def bump_generation(self, scope):
            dropped.append((scope.workspace_id, scope.data_source_id, scope.branch_id))

    monkeypatch.setattr(graph_cache, "get_graph_cache", lambda: _Cache())
    return dropped


def test_readers_are_told_now_and_again_once_a_stamp_they_held_has_been_read_again(
        monkeypatch, bumps, cache):
    """The graph's generation moves and every cached read of its data source is dropped — now,
    and again once STAMP_HELD_S has passed: a reader that had not heard (the job bus unread) has
    read the stamp again by then, so a page it began on the old one is not served after that."""
    slept = []

    async def sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(P, "_sleep", sleep)

    async def tell():
        await _projector(session=_rows_session(("ws1", "ds1"))).tell_readers(
            "k1", "g1", reason="board helpers drifted")
        assert cache == [("ws1", "ds1", "")] and slept == []            # now
        await asyncio.gather(*P._LATER)                                 # and later

    _run(tell)
    assert bumps == [("k1", "board helpers drifted")]
    assert cache == [("ws1", "ds1", "")] * 2 and slept == [STAMP_HELD_S + 1.0]
    assert not P._LATER


@pytest.mark.parametrize("row, scope", [
    (("ws1", "ds1"), ("ws1", "ds1", "")),
    (("ws1", None), ("ws1", "", "")),
    (None, None),                                       # the graph is gone
], ids=["a data source", "none", "no graph"])
def test_every_cached_read_of_the_graphs_data_source_is_dropped(cache, row, scope):
    _run(lambda: _projector(session=_rows_session(row)).drop_cached_reads("g1"))
    assert cache == ([scope] if scope else [])


def test_cached_reads_that_cannot_be_dropped_fail_nothing(caplog):
    with caplog.at_level(logging.WARNING, logger=P.logger.name):
        _run(lambda: _projector(session=_rows_session(fails=RuntimeError("db down")))
             .drop_cached_reads("g1"))
    assert "cached reads not dropped" in caplog.text


def test_turned_reads_what_a_mark_returns():
    assert turned(SimpleNamespace(result_set=[[True]]))
    assert not turned(SimpleNamespace(result_set=[[False]]))     # already doubted
    assert not turned(SimpleNamespace(result_set=[]))            # no stamp
    assert not turned(SimpleNamespace(result_set=[[None]]))
    assert not turned(None)


_TRUSTED = Stamp(version=HELPERS_VERSION, digest=H.digest, ready=True, dirty=False, cursor=None,
                 epoch="e1")


@pytest.mark.parametrize("stamp, types, ready", [
    (_TRUSTED, ["contains", "HAS_SCHEMA"], True),
    (_TRUSTED, ["HAS_SCHEMA", "has-schema", "Contains"], True),   # folded as Helpers.of folds them
    (_TRUSTED, ["CONTAINS"], False),                              # counts by other types
    (_TRUSTED, [], False),
    (dataclasses.replace(_TRUSTED, dirty=True), ["contains", "has_schema"], False),
    (dataclasses.replace(_TRUSTED, ready=False, cursor=40), ["contains", "has_schema"], False),
    (dataclasses.replace(_TRUSTED, version=HELPERS_VERSION + 1), ["contains", "has_schema"],
     False),
    (None, ["contains", "has_schema"], False),                     # a key with no stamp
], ids=["trusted", "folded", "other types", "no types", "dirty", "being written",
        "another version", "no stamp"])
def test_readers_take_the_helpers_only_from_a_stamp_that_trusts_them_for_their_types(
        monkeypatch, stamp, types, ready):
    monkeypatch.delenv("GRAPH_HELPERS_READS", raising=False)
    assert helpers_ready(stamp, types) is ready


@pytest.mark.parametrize("value, on", [("0", False), ("false", False), (" Off ", False),
                                       ("no", False), ("1", True), ("true", True), ("", True)])
def test_the_operators_switch_sends_every_read_live(monkeypatch, value, on):
    monkeypatch.setenv("GRAPH_HELPERS_READS", value)
    assert helpers_ready(_TRUSTED, ["contains", "has_schema"]) is on


class _Session:
    """What ``_quarantine`` and ``_retry_quarantined`` ask of a session: rows read, rows written."""

    def __init__(self, rows=()):
        self.rows, self.written = list(rows), []

    def __call__(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, stmt, rows=None):
        if rows is not None:
            self.written.extend(rows)
        found = self.rows
        return SimpleNamespace(first=lambda: None,
                               scalars=lambda: SimpleNamespace(all=lambda: found))


@pytest.mark.parametrize("helpers", [H, None])
def test_a_held_statement_carries_the_helpers_its_text_keeps(monkeypatch, helpers):
    monkeypatch.setattr(config, "PROJECTION_QUARANTINE", True)
    session = _Session()
    batch = [{"urn": "u1", "displayName": "ledger_entries"}, {"urn": "u2", "displayName": "a"}]

    async def hold():
        HELPERS.set(helpers)
        P._PASS_HELD.set(P._Held("g1"))
        return await _projector(_types, session)._quarantine(
            "node_merge", "UNWIND $batch AS item …", {"batch": batch}, "timed out")

    assert _run(hold)
    assert [row["params"] for row in session.written] == [
        {"batch": [item], **({"gxv": H.digest} if helpers else {})} for item in batch]


def _held(key, gxv=...):
    params = {"batch": [{"urn": key}]}
    if gxv is not ...:
        params["gxv"] = gxv
    return SimpleNamespace(statement="node_merge", entity_kind="node", entity_key=key,
                           cypher=f"HELD {key}", params=params, attempts=1)


@pytest.mark.parametrize("helpers, dirty_before", [
    (H, "HELD old"),        # the first row held by a pass that kept none marks it, once
    (None, None),           # a pass that keeps none marked it as it began (_doubt_helpers)
])
def test_replaying_a_statement_held_with_other_helpers_marks_them_dirty_once(helpers,
                                                                             dirty_before, told):
    rows = [_held("same", H.digest), _held("old"), _held("other", Helpers.of(["CONTAINS"]).digest)]
    client = _Client(was=True)

    async def retry():
        HELPERS.set(helpers)
        await _projector(_types, _Session(rows))._retry_quarantined(client, "g1", full_seed=False,
                                                                    name="k1")

    _run(retry)
    sent = [cypher for cypher, _ in client.sent]
    expected = ["HELD same", "HELD old", "HELD other"]
    if dirty_before:
        expected.insert(expected.index(dirty_before), MARK_DIRTY)
    assert sent == expected
    # The held text is sent with its own parameters, its helpers' digest among them (unused).
    assert client.sent[0][1] == rows[0].params
    # The mark turned a stamp readers trusted: they are told.
    assert told == ([("k1", "g1", "board helpers doubted")] if dirty_before else [])


# --- Every projector the app builds keeps them ----------------------------------------------- #

def test_every_projector_the_app_builds_is_given_the_containment_types():
    """A projector built without ``containment_resolver`` writes an owned key without the
    helpers and never marks their stamp dirty: only the hourly drift check would find it."""
    backend = Path(__file__).resolve().parents[1]
    sources = [*backend.joinpath("app").rglob("*.py"),
               backend / "scripts" / "layered_lineage_schema.py"]
    built = []
    for path in sources:
        text = path.read_text()
        if "FalkorProjector(" not in text:
            continue
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Call) and getattr(
                    node.func, "id", getattr(node.func, "attr", None)) == "FalkorProjector":
                built.append((str(path.relative_to(backend)), node.lineno,
                              {kw.arg for kw in node.keywords}))
    assert len(built) >= 4, built       # the worker (two ways in), the API, the schema script
    assert [(p, line) for p, line, kws in built if "containment_resolver" not in kws] == []
