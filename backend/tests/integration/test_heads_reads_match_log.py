"""Reads of current state through the heads answer as the version log does — needs Postgres.

The heads now decide what a branch holds at a seq (``_newest_rows``: an entity whose head version is
at or before the seq is that version; one changed since is probed in the log), and which entities a
urn, a qualified name or an edge's ends name (``heads_identity.py``: the heads' identity indexes,
with what a pinned layer's branch changed since its seq). Every answer must be the log's: at every
seq of main after several full-update cycles, on a draft, on a draft whose main moved on (the
correction), with the correction past its cap (the log itself), after a node is deleted and made
again, after a draft is squashed onto main a page at a time, and on a fork. Every head names its
entity's newest version on its branch. With ``GRAPHVER_HEADS_INDEX_READS=0`` the point reads ask
the log alone, so a head that is wrong changes nothing they answer.
"""
import os

import pytest
from sqlalchemy import text

from backend.app.providers.falkordb_provider import _is_native_value
from backend.app.services.versioning import config, db
from backend.app.services.versioning.import_export import snapshot as snapshots
from backend.tests.integration.test_fork_overlay_delta import _d, _fork, _run

pytestmark = [pytest.mark.integration, pytest.mark.skipif(
    not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres to run")]

N = 24


def _n(eid, urn=None, qname=None, **props):
    return {"op": "create", "entity_kind": "node", "entity_id": eid,
            "payload": {"urn": urn or f"urn:{eid}", "entityType": "Table", "displayName": eid,
                        "qualifiedName": qname or f"db.{eid.lower()}", "properties": props}}


def _e(eid, src, tgt, etype="FLOWS_TO"):
    return {"op": "create", "entity_kind": "edge", "entity_id": eid,
            "payload": {"edgeType": etype, "sourceEntityId": src, "targetEntityId": tgt}}


def _u(eid, kind="node", **payload):
    return {"op": "update", "entity_kind": kind, "entity_id": eid, "payload": payload}


async def _log_rows(gid, bid, ids, seq):
    """The log's answer, as reads gave it before the heads: each id's newest version on the branch
    at or before ``seq`` — ``{eid: (kind, op, content_hash, payload)}``."""
    out = {}
    async with db.graphver_session() as s:
        for kind, table in (("node", "node_versions"), ("edge", "edge_versions")):
            for eid, op, chash, payload in (await s.execute(text(
                    f"SELECT DISTINCT ON (entity_id) entity_id, op, content_hash, payload "
                    f"FROM graphver.{table} WHERE graph_id = :g AND branch_id = :b AND commit_seq <= :q "
                    "AND entity_id = ANY(:ids) ORDER BY entity_id, commit_seq DESC, created_at DESC"),
                    {"g": gid, "b": bid, "q": seq, "ids": list(ids)})).all():
                out[eid] = (kind, op, chash, payload)
    return out


async def _versions_between(gid, bid, ids, lo, hi):
    """Every version of ``ids`` the branch wrote after ``lo`` up to ``hi``: ``[(eid, payload)]``."""
    async with db.graphver_session() as s:
        return [tuple(r) for table in ("node_versions", "edge_versions") for r in (await s.execute(text(
            f"SELECT entity_id, payload FROM graphver.{table} WHERE graph_id = :g AND branch_id = :b "
            "AND commit_seq > :lo AND commit_seq <= :hi AND entity_id = ANY(:ids)"),
            {"g": gid, "b": bid, "lo": lo, "hi": hi, "ids": list(ids)})).all()]


def _names(payload, native=False):
    """A payload's property names (``native``: those FalkorDB stores as properties)."""
    props = (payload or {}).get("properties")
    return {k for k, v in props.items() if not native or _is_native_value(v)} if isinstance(
        props, dict) else set()


async def _cycles(svc, gid, cycles):
    """``cycles`` full-update cycles: a draft that changes every node's and every edge's property,
    published — each adding a version of every entity to the draft and to main."""
    for c in range(cycles):
        draft = await svc.open_draft(graph_id=gid, owner="alice", name=f"cycle {c}")
        await svc.apply_ops(graph_id=gid, actor="alice", message="all", branch_id=draft, ops=[
            *(_u(f"N{i}", properties={"rev": c}) for i in range(N)),
            *(_u(f"E{i}", kind="edge", properties={"rev": c}) for i in range(N - 1))])
        await svc.publish(graph_id=gid, branch_id=draft, actor="alice", message=f"cycle {c}")


async def _graph(svc):
    gid = (await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws1",
                                  actor="alice"))["graph_id"]
    await svc.apply_ops(graph_id=gid, actor="alice", message="seed", ops=[
        *(_n(f"N{i}") for i in range(N)), *(_e(f"E{i}", f"N{i}", f"N{i + 1}") for i in range(N - 1))])
    return gid


def _reads(monkeypatch, heads: bool) -> None:
    """``GRAPHVER_HEADS_INDEX_READS``: on, current state is read through the heads; off, the log."""
    monkeypatch.setenv("GRAPHVER_HEADS_INDEX_READS", "1" if heads else "0")


async def _winners(gid, bid, ids, seq):
    """An import snapshot's point read of the branch at ``seq`` (``VersionLayer.lookup``), as
    ``{eid: (live, content_hash)}``."""
    layer = snapshots.VersionLayer(gid, bid, seq)
    winners = {**await layer.lookup("node", ids), **await layer.lookup("edge", ids)}
    return {e: (w.live, w.content_hash) for e, w in winners.items()}


@pytest.mark.parametrize("heads", [True, False], ids=["heads", "log"])
def test_point_reads_are_the_logs_at_every_seq_of_main_and_on_a_draft(monkeypatch, heads):
    _reads(monkeypatch, heads)

    async def case(svc):
        gid = await _graph(svc)
        await _cycles(svc, gid, 3)
        main = await svc.main_branch_id(gid)
        await svc.apply_ops(graph_id=gid, actor="alice", message="moves", allow_main=True, branch_id=main,
                            ops=[_u("N1", urn="urn:N1b"), _u("E2", kind="edge", targetEntityId="N9"), _d("N5"),
                                 _u("N3", properties={"nested": {"a": 1}, "flat": [1, "x"], "none": None,
                                                      "mixed": [1, {"b": 2}], "empty": []})])
        ids = [f"N{i}" for i in range(N)] + [f"E{i}" for i in range(N - 1)] + ["nope"]
        head = (await svc.get_graph(gid))["main_head_commit_seq"]
        for seq in range(1, head + 1):
            want = await _log_rows(gid, main, ids, seq)
            async with db.graphver_session() as s:
                values = await svc._values_at(s, gid, main, ids, seq)
                hashes = await svc._hashes_at(s, gid, main, ids, seq)
                skeletons = await svc._skeletons_at(s, gid, main, ids, seq)
                names = await svc._property_names_at(s, gid, main, ids, seq)
                native = await svc._property_names_at(s, gid, main, ids, seq, native=True, through=head)
            assert values == {e: (None if op == "delete" else p) for e, (_k, op, _h, p) in want.items()}, seq
            assert {e: v.content_hash for e, v in hashes.items()} == {
                e: h for e, (_k, op, h, p) in want.items() if op != "delete" and p}, seq
            assert set(skeletons) == set(want), seq
            assert await _winners(gid, main, ids, seq) == {
                e: (op != "delete", h) for e, (_k, op, h, _p) in want.items()}, seq
            assert names == {e: (None if op == "delete" else _names(p)) for e, (_k, op, _h, p) in want.items()}, seq
            # Native names as of the seq, and every name any later version of main holds natively.
            expect = {e: (None if op == "delete" else _names(p, True)) for e, (_k, op, _h, p) in want.items()}
            for e, p in await _versions_between(gid, main, ids, seq, head):
                expect[e] = (expect.get(e) or set()) | _names(p, True)
            assert native == expect, seq
        assert native["N3"] >= {"flat", "empty"} and not native["N3"] & {"nested", "none", "mixed"}
        draft = await svc.open_draft(graph_id=gid, owner="alice", name="d")
        await svc.apply_ops(graph_id=gid, actor="alice", message="d", branch_id=draft,
                            ops=[_u("N2", properties={"x": 1}), _d("E3", kind="edge"), _n("Z")])
        async with db.graphver_session() as s:
            current = await svc._current_values(s, gid, draft, ids + ["Z"])
        base = await _log_rows(gid, main, ids + ["Z"], head)
        own = await _log_rows(gid, draft, ids + ["Z"], 1 << 62)
        want = {e: (None if op == "delete" else p) for e, (_k, op, _h, p) in {**base, **own}.items()}
        assert current == want
    _run(case)


async def _between(snap, sources, targets):
    """``(source, target, edgeType) -> entity_id`` for the live edges from one of ``sources`` to
    one of ``targets`` — of parallel copies, the lowest id, as ``edges_by_pairs`` answers."""
    live = await snap.lookup_live("edge", await snap.edge_ids_between(sources, targets))
    return {(w.source_id, w.target_id, w.edge_type): eid for eid, w in sorted(live.items(), reverse=True)}


async def _key_answers(snap):
    """Everything a key lookup answers on ``snap``."""
    urns = [f"urn:N{i}" for i in range(N)] + ["urn:N1b", "urn:N4b", "urn:none"]
    qnames = [f"db.n{i}" for i in range(N)]
    nodes = [f"N{i}" for i in range(N)]
    pairs = [(f"N{i}", f"N{i + 1}") for i in range(N - 1)] + [("N2", "N9"), ("N7", "N0")]
    return {
        "urn": await snap.nodes_by_urn(urns),
        "qname": await snap.nodes_by_qname(qnames),
        "between": await _between(snap, set(nodes), set(nodes)),
        "between_few": await _between(snap, {"N2", "N7"}, {"N3", "N8", "N9", "N0"}),
        "pairs": await snap.edges_by_pairs(pairs),
        "pairs_want": {k: v for k, v in (await _between(snap, set(nodes), set(nodes))).items()
                       if (k[0], k[1]) in set(pairs)},
        "incident": await snap.incident_edges({"N2", "N4", "N9"}),
        "live": set(await snap.lookup_live("node", nodes + ["Z"])) | set(
            await snap.lookup_live("edge", [f"E{i}" for i in range(N - 1)])),
    }


def test_key_lookups_through_the_heads_are_the_logs_on_main_on_a_draft_and_behind_main(monkeypatch):
    _reads(monkeypatch, True)                     # read through them, whatever runs this

    async def case(svc):
        gid = await _graph(svc)
        await _cycles(svc, gid, 3)
        main = await svc.main_branch_id(gid)
        draft = await svc.open_draft(graph_id=gid, owner="alice", name="d")
        await svc.apply_ops(graph_id=gid, actor="alice", message="d", branch_id=draft, ops=[
            _u("N4", urn="urn:N4b"), _u("E6", kind="edge", targetEntityId="N0"), _d("N11"), _n("Z")])
        # Main moves on under the draft: a urn changed, an edge re-pointed, a node deleted.
        await svc.apply_ops(graph_id=gid, actor="alice", message="main", allow_main=True, branch_id=main,
                            ops=[_u("N1", urn="urn:N1b"), _u("E2", kind="edge", targetEntityId="N9"), _d("N5")])
        for branch in (None, draft):
            keyed = await snapshots.open_snapshot(graph_id=gid, branch_id=branch)
            logged = await snapshots.open_snapshot(graph_id=gid, branch_id=branch)
            logged._keyed = False
            assert await keyed._keyed_ok()
            got, want = await _key_answers(keyed), await _key_answers(logged)
            assert got == want, branch
            assert got["pairs"] == got["pairs_want"]
        # The draft reads main at its base: the urn main gave N1 since is not N1's there, its old
        # one is; E2 still runs N2 -> N3; N5 is live.
        snap = await snapshots.open_snapshot(graph_id=gid, branch_id=draft)
        assert (await snap.nodes_by_urn(["urn:N1", "urn:N1b"])) == {"urn:N1": "N1"}
        assert ("N2", "N3", "FLOWS_TO") in await snap.edges_by_pairs([("N2", "N3"), ("N2", "N9")])
        assert "N5" in await snap.lookup_live("node", ["N5"])
        # Past the correction's cap a pinned layer is read from its log: the same answers.
        monkeypatch.setattr(snapshots, "_CORRECTION_MAX", 0)
        capped = await snapshots.open_snapshot(graph_id=gid, branch_id=draft)
        logged = await snapshots.open_snapshot(graph_id=gid, branch_id=draft)
        logged._keyed = False
        assert await _key_answers(capped) == await _key_answers(logged)
    _run(case)


def test_incident_edges_through_the_heads_are_the_logs(monkeypatch):
    _reads(monkeypatch, True)                     # read through them, whatever runs this

    async def case(svc):
        gid = await _graph(svc)
        await _cycles(svc, gid, 2)
        main = await svc.main_branch_id(gid)
        draft = await svc.open_draft(graph_id=gid, owner="alice", name="d")
        await svc.apply_ops(graph_id=gid, actor="alice", message="d", branch_id=draft, ops=[
            _u("E6", kind="edge", targetEntityId="N0"), _e("X", "N3", "N0"), _d("E8", kind="edge")])
        nodes = ["N0", "N3", "N8", "N9", "N20"]
        async with db.graphver_session() as s:                # the heads answer, not the log
            for branch in (main, draft):
                assert await svc._incident_from_heads(s, gid, branch, nodes, ("source", "target"),
                                                      None) is not None
        answers = {}
        for heads in (True, False):
            if not heads:
                async def nothing(*_a, **_k):
                    return None
                monkeypatch.setattr(type(svc), "_incident_from_heads", nothing)
            async with db.graphver_session() as s:
                answers[heads] = [
                    await svc._incident_live_edges(s, gid, branch, nodes) for branch in (main, draft)
                ] + [await svc._incident_live_edge_skeletons(s, gid, draft, nodes, sides=("target",),
                                                             edge_types={"FLOWS_TO"})]
        assert answers[True] == answers[False]
        assert "X" in answers[True][1] and "E8" not in answers[True][1] and "E8" in answers[True][0]
    _run(case)


def test_incident_reads_as_of_an_earlier_commit_are_the_logs(monkeypatch):
    """The edges touching some nodes as of an earlier commit — the live ones then, a containment
    climb then, each child's parent then — are the log's, an edge that touched them only then
    included: the heads hold where each edge points now."""
    async def case(svc):
        gid = await _graph(svc)
        main = await svc.main_branch_id(gid)
        seeded = (await svc.get_graph(gid))["main_head_commit_seq"]
        await svc.apply_ops(graph_id=gid, actor="alice", message="move", allow_main=True, branch_id=main,
                            ops=[_u("E6", kind="edge", targetEntityId="N0"), _d("E8", kind="edge"),
                                 _e("X", "N3", "N9")])
        head = (await svc.get_graph(gid))["main_head_commit_seq"]
        nodes = ["N0", "N3", "N7", "N8", "N9"]

        async def answers():
            out = []
            async with db.graphver_session() as s:
                for seq in (*range(1, head + 1), None):
                    out.append((
                        await svc._incident_live_edges(s, gid, main, nodes, as_of_seq=seq),
                        await svc._containment_parents_climb(s, gid, main, {"N7", "N9"}, {"FLOWS_TO"}, seq),
                        await svc._parents_at(s, gid, main, ["N7", "N9", "N0"], {"FLOWS_TO"}, seq)))
            return out
        heads = await answers()
        then = heads[seeded - 1]                         # as seeded: not today's
        assert "E6" in then[0] and "E8" in then[0] and "X" not in then[0] and then != heads[-1]
        assert then[2] == {"N7": "N6", "N9": "N8"} and heads[-1][2] == {"N9": "N3", "N0": "N6"}

        async def nothing(*_a, **_k):
            return None
        monkeypatch.setattr(type(svc), "_incident_from_heads", nothing)
        assert heads == await answers()
    _run(case)


async def _log_through_layers(svc, gid, bid, ids, seq):
    """:func:`_log_rows` as a fork's main reads: its own rows, then its root's, at the base the fork
    reads it at, for what it has none of."""
    async with db.graphver_session() as s:
        layers = await svc._layers(s, gid, bid, seq)
    out, rest = {}, list(ids)
    for g, b, at in layers:
        found = await _log_rows(g, b, rest, at)
        out.update(found)
        rest = [i for i in rest if i not in found]
    return out


async def _heads_off_the_log(gid):
    """The heads of ``gid`` that don't name their entity's newest version on their branch."""
    async with db.graphver_session() as s:
        return (await s.execute(text(
            "SELECT h.branch_id, h.entity_id FROM graphver.entity_heads h, LATERAL ("
            " SELECT id FROM (SELECT id, commit_seq, created_at FROM graphver.node_versions v"
            "  WHERE v.graph_id = h.graph_id AND v.branch_id = h.branch_id AND v.entity_id = h.entity_id"
            "  UNION ALL SELECT id, commit_seq, created_at FROM graphver.edge_versions v"
            "  WHERE v.graph_id = h.graph_id AND v.branch_id = h.branch_id AND v.entity_id = h.entity_id) x"
            " ORDER BY commit_seq DESC, created_at DESC LIMIT 1) newest "
            "WHERE h.graph_id = :g AND h.head_version_id <> newest.id"), {"g": gid})).all()


@pytest.mark.parametrize("heads", [True, False], ids=["heads", "log"])
def test_point_reads_are_the_logs_after_a_re_create_a_paged_squash_and_on_a_fork(monkeypatch, heads):
    """A node deleted and made again under another urn; a draft squashed onto main a page at a
    time; a fork that changed some of its root's entities, read past the root's later change. At
    every seq of the root's main and of the fork's, the point reads answer as the log does."""
    _reads(monkeypatch, heads)
    monkeypatch.setattr(config, "SQUASH_PAGED_ABOVE", 2)
    monkeypatch.setattr(config, "SQUASH_PAGE", 3)

    async def case(svc):
        gid = await _graph(svc)
        main = await svc.main_branch_id(gid)
        for message, ops in (("gone", [_d("N7")]), ("back", [_n("N7", urn="urn:N7b", qname="db.n7b")])):
            await svc.apply_ops(graph_id=gid, actor="alice", message=message, allow_main=True,
                                branch_id=main, ops=ops)
        draft = await svc.open_draft(graph_id=gid, owner="alice", name="paged")
        await svc.apply_ops(graph_id=gid, actor="alice", message="1", branch_id=draft, ops=[
            *(_u(f"N{i}", properties={"p": 1}) for i in range(8, 14)), _d("E20", kind="edge")])
        await svc.apply_ops(graph_id=gid, actor="alice", message="2", branch_id=draft,
                            ops=[_u("N8", properties={"p": 2}), _n("Y")])
        await svc.publish(graph_id=gid, branch_id=draft, actor="alice", message="paged")
        fork, fmain = await _fork(svc, gid)
        await svc.apply_ops(graph_id=fork, actor="bob", message="fork",
                            ops=[_u("N1", properties={"f": 1}), _d("N2"), _n("F")])
        await svc.apply_ops(graph_id=gid, actor="alice", message="root moves", allow_main=True,
                            branch_id=main, ops=[_u("N3", properties={"r": 1})])
        ids = [f"N{i}" for i in range(N)] + [f"E{i}" for i in range(N - 1)] + ["Y", "F", "nope"]
        for g, b in ((gid, main), (fork, fmain)):
            head = (await svc.get_graph(g))["main_head_commit_seq"]
            for seq in range(1, head + 1):
                want = await _log_through_layers(svc, g, b, ids, seq)
                async with db.graphver_session() as s:
                    values = await svc._values_at(s, g, b, ids, seq)
                    hashes = await svc._hashes_at(s, g, b, ids, seq)
                assert values == {e: (None if op == "delete" else p) for e, (_k, op, _h, p) in want.items()}, (g, seq)
                assert {e: v.content_hash for e, v in hashes.items()} == {
                    e: h for e, (_k, op, h, p) in want.items() if op != "delete" and p}, (g, seq)
                assert await _winners(g, b, ids, seq) == {
                    e: (op != "delete", h) for e, (_k, op, h, _p) in (await _log_rows(g, b, ids, seq)).items()}, (g, seq)
            assert await _heads_off_the_log(g) == [], g
        async with db.graphver_session() as s:          # the fork's main: its own, and the root's
            values = await svc._values_at(s, fork, fmain, ["N1", "N2", "N3", "N7", "F"], 1 << 62)
        assert values["N1"]["properties"] == {"f": 1} and values["N2"] is None and "r" not in (
            values["N3"].get("properties") or {}) and values["N7"]["urn"] == "urn:N7b" and "F" in values
    _run(case)


def test_with_the_switch_off_point_reads_are_the_logs_past_a_wrong_head(monkeypatch):
    """``GRAPHVER_HEADS_INDEX_READS=0`` is the way back to the log should a head be wrong: with it
    off, no point read goes through them. N2's head on main set back to its first version reads as
    that version through the heads, and as its newest from the log."""
    async def case(svc):
        gid = await _graph(svc)
        await _cycles(svc, gid, 2)
        main = await svc.main_branch_id(gid)
        head = (await svc.get_graph(gid))["main_head_commit_seq"]
        ids = ["N2", "N3", "E2", "nope"]
        want = await _log_rows(gid, main, ids, head)
        async with db.graphver_session() as s:
            await s.execute(text(
                "UPDATE graphver.entity_heads SET head_version_id = (SELECT id FROM graphver.node_versions "
                " WHERE graph_id = :g AND branch_id = :b AND entity_id = 'N2' ORDER BY commit_seq LIMIT 1) "
                "WHERE graph_id = :g AND branch_id = :b AND entity_id = 'N2'"), {"g": gid, "b": main})

        async def reads():
            async with db.graphver_session() as s:
                values = await svc._values_at(s, gid, main, ids, head)
            return values, await _winners(gid, main, ids, head)

        _reads(monkeypatch, True)
        values, winners = await reads()
        assert values["N2"] != want["N2"][3] and winners["N2"] != (True, want["N2"][2]), "read through the heads"
        _reads(monkeypatch, False)
        values, winners = await reads()
        assert values == {e: p for e, (_k, _op, _h, p) in want.items()}
        assert winners == {e: (True, h) for e, (_k, _op, h, _p) in want.items()}
    _run(case)
