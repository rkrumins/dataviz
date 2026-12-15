"""Per-commit hierarchical diff (the History tab drill-down) — Postgres.

Each commit's drill-down reuses the same containment-tree engine as the draft/PR diff, scoped to
exactly the rows that commit wrote. This pins the load-bearing invariant — a commit's hierarchical
summary's GLOBAL counts equal the flat ``diff_commits`` tally for the same window — across create /
edit / delete / genesis commits, plus correct nesting and a draft commit (whose 'before' is the
composed base, not empty).
"""
import asyncio
import os

import pytest

from backend.app.services.versioning import db, models
from backend.app.services.versioning.service import GraphVersioningService

CONT = ["CONTAINS"]


ENDS = ("sourceName", "targetName", "sourceType", "targetType")


def _n(eid, name=None, etype="Table"):
    return {"op": "create", "entity_kind": "node", "entity_id": eid,
            "payload": {"urn": eid, "entityType": etype, "displayName": name or eid}}


def _u(eid, name, etype="Column"):
    return {"op": "update", "entity_kind": "node", "entity_id": eid,
            "payload": {"urn": eid, "entityType": etype, "displayName": name}}


def _e(eid, s, t):
    return {"op": "create", "entity_kind": "edge", "entity_id": eid,
            "payload": {"edgeType": "CONTAINS", "sourceEntityId": s, "targetEntityId": t}}


def _flat_counts(flat):
    return {"added": len(flat["added"]), "modified": len(flat["modified"]), "removed": len(flat["removed"])}


def _grp(summary):
    return {g["key"]: g for g in summary["groups"]}


async def _run() -> None:
    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    G = await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws1", actor="u")
    gid, main = G["graph_id"], G["main_branch_id"]

    # A sequence of distinct main commits: seed, add, edit, delete.
    c_seed = await svc.apply_ops(graph_id=gid, actor="u", message="seed", containment_edge_types=CONT, ops=[
        _n("DOM", "Domain", etype="Dataset"), _n("T1", "t1"),
        _n("C1", "c1", etype="Column"), _n("C2", "c2", etype="Column"),
        _e("e_d1", "DOM", "T1"), _e("e_t1c1", "T1", "C1"), _e("e_t1c2", "T1", "C2"),
    ])
    c_add = await svc.apply_ops(graph_id=gid, actor="u", message="add T2+C3", containment_edge_types=CONT, ops=[
        _n("T2", "t2"), _e("e_d2", "DOM", "T2"),
        _n("C3", "c3", etype="Column"), _e("e_t1c3", "T1", "C3"),
    ])
    c_edit = await svc.apply_ops(graph_id=gid, actor="u", message="rename C1", containment_edge_types=CONT,
                                 ops=[_u("C1", "c1_renamed")])
    c_del = await svc.apply_ops(graph_id=gid, actor="u", message="drop C2", containment_edge_types=CONT,
                                ops=[{"op": "delete", "entity_kind": "node", "entity_id": "C2", "payload": None}])

    seq = {m["commit_id"]: m["commit_seq"] for m in await svc.commit_log(graph_id=gid, branch_id=main, limit=100)}

    # INVARIANT: every commit's hierarchical summary global counts == the flat diff_commits tally.
    for cid in (c for c in (c_seed, c_add, c_edit, c_del) if c):
        s = seq[cid]
        flat = await svc.diff_commits(graph_id=gid, branch_id=main, from_seq=s - 1, to_seq=s)
        summ = await svc.diff_commit_summary(graph_id=gid, commit_id=cid, containment_edge_types=CONT)
        assert summ["counts"] == _flat_counts(flat), (cid, summ["counts"], _flat_counts(flat))

    # ---- structural: the add commit nests the new entities under their real containers ----
    add = await svc.diff_commit_summary(graph_id=gid, commit_id=c_add, containment_edge_types=CONT)
    assert "DOM" in _grp(add), _grp(add)                          # unchanged ancestor as a group
    dom_kids = {e["key"]: e for e in (await svc.diff_commit_children(
        graph_id=gid, commit_id=c_add, container_key="DOM", containment_edge_types=CONT))["entries"]}
    assert dom_kids["T2"]["status"] == "added"                   # new table nests under DOM
    assert dom_kids["T1"]["kind"] == "container"                 # existing table carries the new column
    t1_kids = {e["key"]: e for e in (await svc.diff_commit_children(
        graph_id=gid, commit_id=c_add, container_key="T1", containment_edge_types=CONT))["entries"]}
    assert t1_kids["C3"]["status"] == "added", t1_kids

    # ---- structural: edit of an existing column nests under its (unchanged) table via as-of skeleton ----
    edit = await svc.diff_commit_summary(graph_id=gid, commit_id=c_edit, containment_edge_types=CONT)
    assert "DOM" in _grp(edit) and _grp(edit)["DOM"]["counts"]["modified"] == 1, _grp(edit)
    e_t1 = {e["key"]: e for e in (await svc.diff_commit_children(
        graph_id=gid, commit_id=c_edit, container_key="T1", containment_edge_types=CONT))["entries"]}
    assert e_t1["C1"]["status"] == "modified" and e_t1["C1"]["after"]["displayName"] == "c1_renamed"

    # ---- structural: delete shows the removed column (rose) under its surviving table, and the
    # table under its domain — the whole chain, as an added or edited column's. ----
    dele = await svc.diff_commit_summary(graph_id=gid, commit_id=c_del, containment_edge_types=CONT)
    assert "DOM" in _grp(dele) and _grp(dele)["DOM"]["counts"]["removed"] >= 1, _grp(dele)
    d_dom = {e["key"]: e for e in (await svc.diff_commit_children(
        graph_id=gid, commit_id=c_del, container_key="DOM", containment_edge_types=CONT))["entries"]}
    assert d_dom["T1"]["kind"] == "container" and d_dom["T1"]["status"] == "unchanged", d_dom
    d_t1 = {e["key"]: e for e in (await svc.diff_commit_children(
        graph_id=gid, commit_id=c_del, container_key="T1", containment_edge_types=CONT))["entries"]}
    assert d_t1["C2"]["status"] == "removed" and d_t1["C2"]["deleted"] is True

    # ---- node vs EDGE split: a relationship (non-containment) edge change is surfaced on its own
    # (a lone one by name, like any single-member group), tagged entityKind="edge", labeled
    # "source → target", and counted under edgeCounts (not entityCounts). Containment edges stay
    # structural/suppressed. ----
    c_lin = await svc.apply_ops(graph_id=gid, actor="u", message="link T1->T2", containment_edge_types=CONT,
                                ops=[{"op": "create", "entity_kind": "edge", "entity_id": "lin1",
                                      "payload": {"edgeType": "LINEAGE", "sourceEntityId": "T1", "targetEntityId": "T2"}}])
    lin = await svc.diff_commit_summary(graph_id=gid, commit_id=c_lin, containment_edge_types=CONT)
    assert lin["edgeCounts"]["added"] == 1, lin["edgeCounts"]                 # relationship counted as an edge
    assert sum(lin["entityCounts"].values()) == 0, lin["entityCounts"]        # …not as an entity
    lgrp = _grp(lin)
    assert lgrp["lin1"]["entityKind"] == "edge" and "→" in lgrp["lin1"]["label"], lgrp
    # …and says where each of its ends sits, top down.
    assert (lgrp["lin1"]["sourcePath"], lgrp["lin1"]["targetPath"]) == (["Domain"], ["Domain"]), lgrp["lin1"]
    # …and names each end, with its type: not read back out of its label.
    assert {k: lgrp["lin1"][k] for k in ENDS} == {
        "sourceName": "t1", "targetName": "t2", "sourceType": "Table", "targetType": "Table"}, lgrp["lin1"]

    # ---- a DRAFT commit: the invariant holds for drafts too, and the head skeleton nests the
    # change under its base-resident container. An EDIT of a base-inherited entity reads as
    # "modified" against its true base value (the per-commit/flat diff resolve 'before' from
    # main@base_commit_seq — a base entity has no row on the draft before this commit). ----
    d = await svc.open_draft(graph_id=gid, owner="u2")
    c_draft = await svc.apply_ops(graph_id=gid, branch_id=d, actor="u2", message="draft edit C3",
                                  containment_edge_types=CONT, ops=[_u("C3", "c3_draft")])
    dseq = {m["commit_id"]: m["commit_seq"] for m in await svc.commit_log(graph_id=gid, branch_id=d)}[c_draft]
    flat_d = await svc.diff_commits(graph_id=gid, branch_id=d, from_seq=dseq - 1, to_seq=dseq)
    dsum = await svc.diff_commit_summary(graph_id=gid, commit_id=c_draft, containment_edge_types=CONT)
    assert dsum["counts"] == _flat_counts(flat_d), (dsum["counts"], _flat_counts(flat_d))   # invariant
    dd = {e["key"]: e for e in (await svc.diff_commit_children(
        graph_id=gid, commit_id=c_draft, container_key="T1", containment_edge_types=CONT))["entries"]}
    assert dd["C3"]["status"] == "modified" and dd["C3"]["key"] == "C3", dd                 # not "added"
    assert dd["C3"]["before"]["displayName"] == "c3" and dd["C3"]["after"]["displayName"] == "c3_draft", dd
    # A draft commit's relationship names its ends and where each sits — the ends unchanged, the
    # containers above them climbed for that alone.
    c_dlin = await svc.apply_ops(graph_id=gid, branch_id=d, actor="u2", message="draft link C1->T2",
                                 containment_edge_types=CONT,
                                 ops=[{"op": "create", "entity_kind": "edge", "entity_id": "lin2",
                                       "payload": {"edgeType": "LINEAGE", "sourceEntityId": "C1", "targetEntityId": "T2"}}])
    dl = _grp(await svc.diff_commit_summary(graph_id=gid, commit_id=c_dlin, containment_edge_types=CONT))
    assert dl["lin2"]["label"] == "c1_renamed → t2", dl["lin2"]
    assert (dl["lin2"]["sourcePath"], dl["lin2"]["targetPath"]) == (["Domain", "t1"], ["Domain"]), dl["lin2"]
    assert {k: dl["lin2"][k] for k in ENDS} == {
        "sourceName": "c1_renamed", "targetName": "t2", "sourceType": "Column", "targetType": "Table"}, dl["lin2"]

    # ---- a DRAFT DELETE of a base-inherited node must show as REMOVED, not an empty diff. This is
    # the reported bug: 'before' was read only from the draft branch, so a base entity's delete
    # collapsed to None→None, net_delta dropped it, and the per-commit diff rendered empty ("No
    # changes in this commit") despite a real −N stats badge. 'before' now comes from the base. ----
    d2 = await svc.open_draft(graph_id=gid, owner="u3")
    c_drop = await svc.apply_ops(graph_id=gid, branch_id=d2, actor="u3", message="draft drop T2",
                                 containment_edge_types=CONT,
                                 ops=[{"op": "delete", "entity_kind": "node", "entity_id": "T2", "payload": None}])
    drop_seq = {m["commit_id"]: m["commit_seq"] for m in await svc.commit_log(graph_id=gid, branch_id=d2)}[c_drop]
    flat_drop = await svc.diff_commits(graph_id=gid, branch_id=d2, from_seq=drop_seq - 1, to_seq=drop_seq)
    drop_sum = await svc.diff_commit_summary(graph_id=gid, commit_id=c_drop, containment_edge_types=CONT)
    assert drop_sum["counts"] == _flat_counts(flat_drop), (drop_sum["counts"], _flat_counts(flat_drop))  # invariant
    assert drop_sum["groups"], "draft delete of a base entity must not render an empty diff"
    assert drop_sum["counts"]["removed"] >= 1, drop_sum["counts"]
    drop_kids = {e["key"]: e for e in (await svc.diff_commit_children(
        graph_id=gid, commit_id=c_drop, container_key="DOM", containment_edge_types=CONT))["entries"]}
    assert drop_kids["T2"]["status"] == "removed" and drop_kids["T2"]["deleted"] is True, drop_kids

    # unknown commit → domain error (404 at the endpoint)
    try:
        await svc.diff_commit_summary(graph_id=gid, commit_id="cmt_nope", containment_edge_types=CONT)
        assert False, "expected ValueError for unknown commit"
    except ValueError:
        pass

    await db.dispose_engine()


def _kids(rows):
    return {e["key"]: e for e in rows["entries"]}


async def _run_merged() -> None:
    """A draft's own commits keep showing what they changed after the draft is merged, and after it
    pulls. Each commit's 'before' is the value its rows replaced — not Published at the draft's
    base, which a merge moves to the merge itself (so every change read as no change) and a pull
    moves past the commit."""
    from backend.app.services.versioning.change_index import stat_changes

    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    G = await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws1", actor="u")
    gid = G["graph_id"]
    await svc.apply_ops(graph_id=gid, actor="u", message="seed", containment_edge_types=CONT, ops=[
        _n("DOM", "Domain", etype="Dataset"), _n("T1", "t1"),
        _n("C1", "c1", etype="Column"), _n("C2", "c2", etype="Column"), _n("T9", "t9"),
        _e("e_d1", "DOM", "T1"), _e("e_t1c1", "T1", "C1"), _e("e_t1c2", "T1", "C2"),
    ])

    def on(branch, owner):
        return lambda message, ops: svc.apply_ops(graph_id=gid, branch_id=branch, actor=owner, message=message,
                                                  containment_edge_types=CONT, ops=ops)

    d = await svc.open_draft(graph_id=gid, owner="u2")
    apply = on(d, "u2")
    c_edit = await apply("rename C1", [_u("C1", "c1_renamed")])
    c_new = await apply("add T2", [_n("T2", "t2")])
    c_link = await apply("file T2 under the domain", [_e("e_d2", "DOM", "T2")])
    c_drop = await apply("drop C2", [{"op": "delete", "entity_kind": "node", "entity_id": "C2", "payload": None}])
    # Someone else publishes meanwhile; the draft pulls it in, then is merged.
    o = await svc.open_draft(graph_id=gid, owner="u3")
    await on(o, "u3")("rename T1", [_u("T1", "t1_main", etype="Table")])
    await svc.publish(graph_id=gid, branch_id=o, actor="u3", message="rename T1", containment_edge_types=CONT)
    pulled = await svc.rebase_draft(graph_id=gid, branch_id=d, actor="u2")
    assert pulled.get("clean", True), pulled
    squash = await svc.publish(graph_id=gid, branch_id=d, actor="u2", message="ship", containment_edge_types=CONT)

    merged = {c["commit_id"]: c for c in await svc.squashed_commits(graph_id=gid, commit_id=squash)}
    assert {c_edit, c_new, c_link, c_drop} <= merged.keys(), merged.keys()
    # Every merged commit lists what its counts say it changed: none reads "No changes".
    wrong = []
    for cid, c in merged.items():
        summ = await svc.diff_commit_summary(graph_id=gid, commit_id=cid, containment_edge_types=CONT)
        create, update, delete = stat_changes(c["stats"])
        if summ["counts"] != {"added": create, "modified": update, "removed": delete} or not summ["groups"]:
            wrong.append((c["kind"], c["message"], summ["counts"], len(summ["groups"]), c["stats"]))
    assert not wrong, wrong

    # The edit reads against what it replaced, nested where it sits.
    assert "DOM" in _grp(await svc.diff_commit_summary(graph_id=gid, commit_id=c_edit, containment_edge_types=CONT))
    e_t1 = _kids(await svc.diff_commit_children(graph_id=gid, commit_id=c_edit, container_key="T1",
                                                containment_edge_types=CONT))
    assert e_t1["C1"]["status"] == "modified", e_t1
    assert (e_t1["C1"]["before"]["displayName"], e_t1["C1"]["after"]["displayName"]) == ("c1", "c1_renamed"), e_t1["C1"]
    # A create is new, a delete removed — not "unchanged" against Published after the merge.
    n_dom = _kids(await svc.diff_commit_children(graph_id=gid, commit_id=c_new, container_key="DOM",
                                                 containment_edge_types=CONT))
    assert n_dom["T2"]["status"] == "added", n_dom
    d_t1 = _kids(await svc.diff_commit_children(graph_id=gid, commit_id=c_drop, container_key="T1",
                                                containment_edge_types=CONT))
    assert d_t1["C2"]["status"] == "removed" and d_t1["C2"]["before"]["displayName"] == "c2", d_t1
    # A commit of links alone shows the links it added.
    link = await svc.diff_commit_summary(graph_id=gid, commit_id=c_link, containment_edge_types=CONT)
    assert _grp(link)["e_d2"]["status"] == "added" and _grp(link)["e_d2"]["label"] == "Domain → t2", link["groups"]
    # The pull shows what it brought in from Published.
    pull = next(c for c in merged.values() if c["kind"] == "pull")
    p_dom = _kids(await svc.diff_commit_children(graph_id=gid, commit_id=pull["commit_id"], container_key="DOM",
                                                 containment_edge_types=CONT))
    assert p_dom["T1"]["status"] == "modified", p_dom

    # An open draft that has pulled since its edit: the edit still reads against the value it
    # replaced, not Published after the pull (which also changed the entity, another field).
    d3 = await svc.open_draft(graph_id=gid, owner="u4")
    c3 = await on(d3, "u4")("rename C1 again", [_u("C1", "c1_d3")])
    o2 = await svc.open_draft(graph_id=gid, owner="u5")
    await on(o2, "u5")("describe C1", [{"op": "update", "entity_kind": "node", "entity_id": "C1", "payload": {
        "urn": "C1", "entityType": "Column", "displayName": "c1_renamed", "description": "from Published"}}])
    await svc.publish(graph_id=gid, branch_id=o2, actor="u5", message="describe C1", containment_edge_types=CONT)
    assert (await svc.rebase_draft(graph_id=gid, branch_id=d3, actor="u4")).get("clean", True)
    k3 = _kids(await svc.diff_commit_children(graph_id=gid, commit_id=c3, container_key="T1",
                                              containment_edge_types=CONT))
    assert k3["C1"]["before"] == {"urn": "C1", "entityType": "Column", "displayName": "c1_renamed"}, k3["C1"]
    seq3 = {m["commit_id"]: m["commit_seq"] for m in await svc.commit_log(graph_id=gid, branch_id=d3)}[c3]
    flat3 = await svc.diff_commits(graph_id=gid, branch_id=d3, from_seq=seq3 - 1, to_seq=seq3)
    assert set(flat3["modified"]["C1"]) == {"displayName"}, flat3["modified"]

    # A revision of Published that only files a table under the domain lists that link.
    c_file = await svc.apply_ops(graph_id=gid, actor="u", message="file T9", containment_edge_types=CONT,
                                 ops=[_e("e_d9", "DOM", "T9")])
    filed = _grp(await svc.diff_commit_summary(graph_id=gid, commit_id=c_file, containment_edge_types=CONT))
    assert filed["e_d9"]["status"] == "added" and filed["e_d9"]["label"] == "Domain → t9", filed

    await db.dispose_engine()


@pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres to run")
def test_versioning_commit_diff_e2e():
    asyncio.run(_run())


@pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres to run")
def test_merged_and_pulled_draft_commits_show_their_changes():
    asyncio.run(_run_merged())


if __name__ == "__main__":
    asyncio.run(_run())
    asyncio.run(_run_merged())
    print("versioning per-commit hierarchical diff e2e: OK")
