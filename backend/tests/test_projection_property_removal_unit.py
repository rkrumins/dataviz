"""The projector removes a deleted property from its FalkorDB node — whatever the property is called.

``n += nativeProps`` only ever adds, so the projector first reads the keys each node holds and
nulls the ones the committed payload no longer has. It kept the platform's WHOLE attribute
catalogue off that list — rollup and ``_AggMeta`` names included, which never live on an entity
node — so a user property called ``weight``, ``id`` or ``confidence`` outlived its deletion; and
when the catalogue could not be resolved it removed nothing at all.
"""
import copy

import pytest

from backend.app.providers.falkordb_provider import _RESERVED_NODE_KEYS
from backend.app.services.versioning import projection
from backend.app.services.versioning.projection import FalkorProjector, _projector_owned_property_names


class _Client:
    """Answers the removal read with the keys (and identity stamps) of the nodes it holds."""

    def __init__(self, nodes):
        self.nodes = nodes
        self.queries = []

    async def query(self, cypher, params=None, **_):
        self.queries.append(cypher)
        rows = [[u, list(self.nodes[u]), self.nodes[u].get("urnSource"), self.nodes[u].get("nameSource")]
                for u in params["urns"] if u in self.nodes]
        return type("R", (), {"result_set": rows})()


def _item(urn, **native):
    return {"urn": urn, "nativeProps": native}


def test_keep_is_the_reserved_node_keys_and_never_empty():
    keep = _projector_owned_property_names()
    assert keep == set(_RESERVED_NODE_KEYS)
    assert {"urn", "gvHash", "urnSource", "nameSource", "propertiesRaw"} <= keep
    assert not {"weight", "id", "confidence", "seq", "aggKey"} & keep


@pytest.mark.asyncio
async def test_platform_named_user_properties_are_removed_when_deleted():
    client = _Client({"u1": {"urn": "u1", "displayName": "A", "gvHash": 1, "weight": 3, "id": "x",
                             "confidence": 0.5, "owner": "o"}})
    chunk = [_item("u1", owner="o")]
    await FalkorProjector.__new__(FalkorProjector)._mark_removed_properties(
        client, "Dataset", chunk, _projector_owned_property_names())
    assert chunk[0]["gone"] == {"weight": None, "id": None, "confidence": None}


@pytest.mark.asyncio
async def test_a_nodes_identity_property_is_kept():
    """A source whose identity column is ``extId`` stamped ``urnSource='extId'``: keep it."""
    client = _Client({"u1": {"urn": "u1", "urnSource": "extId", "extId": "E-1",
                             "nameSource": "label", "label": "Nice", "stale": 1}})
    chunk = [_item("u1")]
    await FalkorProjector.__new__(FalkorProjector)._mark_removed_properties(
        client, "Dataset", chunk, _projector_owned_property_names())
    assert chunk[0]["gone"] == {"stale": None}


@pytest.mark.asyncio
async def test_a_new_node_has_nothing_to_remove():
    client = _Client({})
    chunk = [_item("new", a=1)]
    await FalkorProjector.__new__(FalkorProjector)._mark_removed_properties(
        client, "Dataset", chunk, _projector_owned_property_names())
    assert chunk[0]["gone"] == {}


def _bare():
    return FalkorProjector.__new__(FalkorProjector)


@pytest.mark.asyncio
async def test_with_the_names_before_only_a_node_that_may_lose_one_is_read():
    """``before``: the names each node may hold. Every one written again natively, or the
    platform's: nothing to strip, nothing read. One that is not: read, and stripped as ever."""
    client = _Client({"same": {"urn": "same", "owner": "o", "rev": 1},
                      "lost": {"urn": "lost", "owner": "o", "rev": 1, "old": 2},
                      "blob": {"urn": "blob", "owner": "o", "rev": 1}})
    chunk = [_item("same", owner="o", rev=2), _item("lost", owner="o", rev=2),
             _item("blob", owner="o")]
    for item in chunk:
        item["entityId"] = item["urn"]
    before = {"same": {"owner", "rev", "urn"}, "lost": {"owner", "rev", "old"},
              "blob": {"owner", "rev"}}
    await _bare()._mark_removed_properties(client, "Dataset", chunk,
                                           _projector_owned_property_names(), before=before)
    assert [c["gone"] for c in chunk] == [{}, {"old": None}, {"rev": None}]
    assert len(client.queries) == 1                       # one read, of the two that may lose one


@pytest.mark.asyncio
async def test_with_nothing_to_lose_in_a_chunk_nothing_is_read():
    client = _Client({"a": {"urn": "a", "stray": 1}})
    chunk = [{"urn": "a", "entityId": "a", "nativeProps": {"x": 1}}, {"urn": "b", "entityId": "b",
                                                                       "nativeProps": None}]
    await _bare()._mark_removed_properties(client, "Dataset", chunk,
                                           _projector_owned_property_names(),
                                           before={"a": {"x"}})
    assert [c["gone"] for c in chunk] == [{}, {}] and client.queries == []


class _EdgeClient:
    def __init__(self, rels):
        self.rels = rels
        self.queries = []

    async def query(self, cypher, params=None, **_):
        self.queries.append(params["batch"])
        rows = [[it["src"], it["tgt"], list(self.rels[(it["src"], it["tgt"])])]
                for it in params["batch"] if (it["src"], it["tgt"]) in self.rels]
        return type("R", (), {"result_set": rows})()


@pytest.mark.asyncio
async def test_with_the_names_before_only_an_edge_that_may_lose_one_is_read():
    client = _EdgeClient({("a", "b"): {"id": "e1", "gvHash": 1, "w": 1},
                          ("b", "c"): {"id": "e2", "gvHash": 1, "w": 1, "old": 2}})
    chunk = [{"eid": "e1", "src": "a", "tgt": "b", "nativeProps": {"w": 2}},
             {"eid": "e2", "src": "b", "tgt": "c", "nativeProps": {"w": 2}}]
    await _bare()._mark_removed_edge_properties(client, "FLOWS_TO", "Dataset", "Dataset", chunk,
                                                before={"e1": {"w", "id"}, "e2": {"w", "old"}})
    assert [c["gone"] for c in chunk] == [{}, {"old": None}]
    assert client.queries == [[{"src": "b", "tgt": "c"}]]


class _Reporting:
    """A key whose reads of what an entity holds time out for ``unreadable`` (urns, and
    ``(src, tgt)`` pairs), and whose writes that report (``AS residue``) answer with what ``left``
    says each still holds once written, as FalkorDB would. Every edge merge lands."""

    def __init__(self, left, unreadable=()):
        self.left, self.unreadable = left, set(unreadable)
        self.calls = []

    async def query(self, cypher, params=None, **_):
        self.calls.append((cypher, copy.deepcopy(params)))     # as sent: a client renders them
        params = params or {}
        if "RETURN u, keys(n)" in cypher or "RETURN it.src, it.tgt, keys(r)" in cypher:
            asked = params.get("urns") or [(r["src"], r["tgt"]) for r in params["batch"]]
            if self.unreadable & set(asked):
                raise TimeoutError("Query timed out")
            return type("R", (), {"result_set": []})()
        batch = params.get("batch") or []
        rows = []
        if "AS residue" in cypher and "MERGE (n:" in cypher:
            rows = [[i["urn"], self.left[i["urn"]]] for i in batch if i["urn"] in self.left]
        elif "AS residue" in cypher:
            rows = [[len(batch), [[i["eid"], self.left[i["eid"]]] for i in batch
                                  if i["eid"] in self.left]]]
        elif "count(DISTINCT item.eid)" in cypher:
            rows = [[len(batch)]]
        return type("R", (), {"result_set": rows})()

    def merges(self, pattern):
        return [(c, [(i.get("urn") or i["eid"], i["gone"]) for i in p["batch"]])
                for c, p in self.calls if pattern in c and "MERGE" in c]


_NODES = [(e, f"urn:{e}", {"urn": f"urn:{e}", "entityType": "Table", "properties": {"x": 1}})
          for e in ("A", "B")]
_EDGES = [(e, s, t, {"edgeType": "FLOWS", "properties": {"w": 1}}, "Table", "Table")
          for e, s, t in (("E", "urn:A", "urn:B"), ("F", "urn:B", "urn:A"))]
_UNREADABLE = {"urn:A", ("urn:A", "urn:B")}


def _projector():
    return FalkorProjector(graph_client_factory=lambda name, provider_id=None: None, batch_size=10)


@pytest.fixture
def _no_waits(monkeypatch):
    async def no_wait(_s):
        return None

    monkeypatch.setattr(projection, "_sleep", no_wait)
    monkeypatch.setattr(projection.config, "PROJECTION_FLOOR_RETRIES", 0)


@pytest.mark.asyncio
async def test_what_a_failed_read_left_its_write_finds_and_removes(_no_waits):
    """On a key the platform owns, a node or relationship whose read timed out at its floor keeps
    what it lost, so its write also reports what it holds that it shouldn't, and it is written
    again with that removed. The others are written as ever, reporting nothing, and the second
    write counts nothing again."""
    client = _Reporting({"urn:A": ["lost"], "urn:B": ["unseen"], "E": ["old", "older"],
                         "F": ["unseen"]}, _UNREADABLE)
    assert await _projector()._apply(client, _NODES, _EDGES, [], []) == 0
    assert client.merges("MERGE (n:Table") == [
        (projection._node_merge_cypher("Table"), [("urn:B", {})]),
        (projection._node_merge_cypher("Table", report=True), [("urn:A", {})]),
        (projection._node_merge_cypher("Table"), [("urn:A", {"lost": None})])]
    plain = projection._edge_merge_cypher("FLOWS", "Table", "Table")
    assert client.merges(":FLOWS") == [
        (plain, [("F", {})]),
        (projection._edge_merge_cypher("FLOWS", "Table", "Table", report=True), [("E", {})]),
        (plain, [("E", {"old": None, "older": None})])]


@pytest.mark.asyncio
async def test_on_a_customers_key_a_failed_read_reports_nothing(_no_waits):
    """A customer's key strips only what history held (``prior``): what else its graph holds is
    theirs, so a write whose read failed reports nothing, and nothing is written twice."""
    client = _Reporting({"urn:A": ["theirs"], "E": ["theirs"]}, _UNREADABLE)
    names = {"A": {"x"}, "B": {"x"}, "E": {"w"}, "F": {"w"}}
    await _projector()._apply(client, _NODES, _EDGES, [], [], owned=False, prior=names)
    assert not [c for c, _p in client.calls if "AS residue" in c]
    assert [len(client.merges("MERGE (n:Table")), len(client.merges(":FLOWS"))] == [1, 1]


@pytest.mark.asyncio
async def test_with_the_boards_helpers_a_failed_reads_writes_keep_them(_no_waits):
    """On a key whose board helpers the pass keeps (``board_helpers``), the writes a failed read
    brings keep them as every other write does: the node written to report and written again
    keeps its counts, its name's words and its parents' generations, and a containment
    relationship written to report is counted where it is made."""
    from backend.app.services.versioning.board_helpers import HELPERS, Helpers

    helpers = Helpers.of(["CONTAINS"])
    edges = [(e, s, t, {"edgeType": "CONTAINS", "properties": {"w": 1}}, "Table", "Table")
             for e, s, t in (("E", "urn:A", "urn:B"), ("F", "urn:B", "urn:A"))]
    client = _Reporting({"urn:A": ["lost"], "E": ["old"]}, _UNREADABLE)
    token = HELPERS.set(helpers)
    try:
        assert await _projector()._apply(client, _NODES, edges, [], []) == 0
    finally:
        HELPERS.reset(token)
    assert [c for c, _ in client.merges("MERGE (n:Table")] == [
        projection._node_merge_cypher("Table", helpers),
        projection._node_merge_cypher("Table", helpers, report=True),
        projection._node_merge_cypher("Table", helpers)]
    plain = projection._edge_merge_cypher("CONTAINS", "Table", "Table", helpers=helpers)
    assert [c for c, _ in client.merges(":CONTAINS")] == [
        plain,
        projection._edge_merge_cypher("CONTAINS", "Table", "Table", helpers=helpers, report=True),
        plain]
    written = [i for c, p in client.calls if "MERGE (n:Table" in c for i in p["batch"]]
    assert len(written) == 3 and all("gxAlt" in i for i in written)
