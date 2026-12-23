"""Ancestor chains on the board helpers (R6.3d). Where the key's helpers are trusted, a chain is
read from the upward paths that can be the longest — those that end at the hop bound, at a root
(``gxPc = 0``) or at an entity already on the path — not from every prefix of every path. A urn
with parents none of whose paths ended so is asked again as before, never answered as a root. A
read with a clock reads as before: the helpers' stamp is a query its clock does not bound."""
import asyncio
import re
from types import SimpleNamespace

from backend.app.providers.falkordb_provider import FalkorDBProvider, _ReadPressure

KEEP = "WHERE length(path) = 16 OR a.gxPc = 0 OR a IN nodes(path)[0..length(path)] "


def _reader(parent, *, trusted=True, doubted=(), fail_again=False):
    """A provider over the single-parent containment map ``parent`` (child → parent), every urn a
    Folder, whose chain query climbs no further than its ``*1..N`` bound, as FalkorDB's. A stored
    statement also answers each urn's parent count — but no path at all for the ``doubted``, whose
    count says they have parents. Asked again, it fails when ``fail_again``. ``trusted`` is what
    ``_stored_counts`` says."""
    p = FalkorDBProvider(host="x", graph_name="g")
    p._entity_type_levels = {"Folder": 0}                  # bound: max(2, 16)
    p._redis = None
    p.set_containment_edge_types(["CONTAINS"], from_ontology=True)
    p.sent = []
    p.trust_asked = 0

    async def _stored(types):
        p.trust_asked += 1
        assert list(types) == ["CONTAINS"]
        return trusted

    async def _buckets(urns):
        return [("Folder", list(urns))]

    async def _ro(cypher, params=None, timeout=None, op=None):
        p.sent.append((cypher, list(params["urns"])))
        maximal = "gxPc" in cypher
        if not maximal and fail_again and len(p.sent) > 1:
            raise RuntimeError("asked again, and failed")
        bound = int(re.search(r"\*1\.\.(\d+)", cypher).group(1))
        rows = []
        for u in params["urns"]:
            chain, cur = [], parent.get(u)
            while cur is not None and len(chain) < bound:
                chain.append(cur)
                cur = parent.get(cur)
            if not maximal:
                rows.append([u, chain])
            else:
                rows.append([u, [], 2] if u in doubted else [u, chain, 1 if u in parent else 0])
        return SimpleNamespace(result_set=rows)

    p._stored_counts = _stored
    p._label_buckets = _buckets
    p._ro_query = _ro
    return p


def _chains(p, urns, **kw):
    return asyncio.run(p._compute_ancestor_chains_bulk_cypher(urns, **kw))


def test_trusted_helpers_read_only_the_paths_that_can_be_the_longest():
    p = _reader({"t": "f", "f": "r"})
    assert _chains(p, ["t", "r"]) == {"t": ["f", "r"], "r": []}
    (cypher, urns), = p.sent
    assert urns == ["t", "r"]
    assert f"-(a) {KEEP}WITH child.urn AS u, child.gxPc AS pc, " in cypher, cypher
    assert "WITH u, pc, collect(chain_candidate) AS candidates" in cypher
    assert cypher.endswith("RETURN u, coalesce(candidates[0], []) AS chain, pc")


def test_untrusted_helpers_read_every_path_as_before():
    p = _reader({"t": "f", "f": "r"}, trusted=False)
    assert _chains(p, ["t"]) == {"t": ["f", "r"]}
    (cypher, _), = p.sent
    assert "gxPc" not in cypher and "-(a) WITH child.urn AS u,      [n IN" in cypher, cypher
    assert cypher.endswith("RETURN u, coalesce(candidates[0], []) AS chain")


def test_a_read_with_a_clock_reads_as_before_and_asks_no_stamp():
    import time

    p = _reader({"t": "f", "f": "r"})
    assert _chains(p, ["t"], deadline=time.monotonic() + 60) == {"t": ["f", "r"]}
    assert p.trust_asked == 0
    assert all("gxPc" not in cypher for cypher, _ in p.sent)


def test_a_urn_with_parents_and_no_such_path_is_asked_again_as_before():
    """Its stored count is wrong — drift the hourly check has yet to find. Asked again without
    the helpers, and never answered as a root."""
    p = _reader({"t": "f", "f": "r"}, doubted={"t"})
    assert _chains(p, ["t", "f"]) == {"t": ["f", "r"], "f": ["r"]}
    assert [(("gxPc" in c), urns) for c, urns in p.sent] == [(True, ["t", "f"]), (False, ["t"])]


def test_a_root_is_answered_as_a_root_and_not_asked_again():
    p = _reader({"t": "r"})
    assert _chains(p, ["r"]) == {"r": []}
    assert len(p.sent) == 1


def test_a_bucket_whose_second_asking_failed_is_unknown_and_says_why():
    p = _reader({"t": "f", "f": "r"}, doubted={"t"}, fail_again=True)
    pressure = _ReadPressure()
    assert _chains(p, ["t", "f"], pressure=pressure) == {}      # unknown, never a root
    assert pressure.degraded_batches == 1


def test_a_chain_at_the_hop_bound_is_walked_on_from_its_top_the_same_way():
    parent = {f"f{i}": f"f{i - 1}" for i in range(1, 40)}
    p = _reader(parent)
    assert _chains(p, ["f39"]) == {"f39": [f"f{i}" for i in range(38, -1, -1)]}
    assert [urns for _, urns in p.sent] == [["f39"], ["f23"], ["f7"]]
    assert all(KEEP in cypher for cypher, _ in p.sent)
