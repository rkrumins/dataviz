"""FalkorDB projection worker e2e — needs Postgres.

There's no FalkorDB socket here, so we inject a fake graph client that
*interprets* the exact (reader-compatible) Cypher the worker emits — urn-keyed
nodes labelled by entityType, edges typed by edgeType — over an in-memory
node/edge map.  That proves the real projection logic end-to-end on Postgres:
the projected graph (by stable entityId) equals ``materialize_state(main)``,
incremental advance + deletes apply, re-running a window is idempotent (crash
recovery), and a fork projects its copy-on-write composition into its own graph.
The live socket is covered by the real-FalkorDB module (CI / ``dev.sh infra``).
"""
import asyncio
import os
import re

import pytest

from backend.app.services.versioning import db, models
from backend.app.services.versioning.models import ProjectionStateORM
from backend.app.services.versioning.projection import FalkorProjector
from backend.app.services.versioning.reconcile import (
    _SCAN_EDGES,
    _SCAN_NODES,
)
from backend.app.services.versioning.service import GraphVersioningService
from backend.common.derived_artifacts import HELPER_META_MARK_DIRTY


class _Result:
    """Minimal FalkorDB query result (only ``.result_set`` is read by the projector)."""

    def __init__(self, result_set):
        self.result_set = result_set


class FakeGraph:
    """Interprets the projector's reader-compatible Cypher into an in-memory graph."""

    def __init__(self):
        self.nodes: dict = {}   # urn -> item dict (carries entityId)
        self.edges: dict = {}   # eid -> {src, tgt, ...}
        self._ids: dict = {}    # urn -> internal node id (FalkorDB's id(n)), never reused
        self._property_keys: set = set()   # db.propertyKeys() — registered, never freed
        self._next_id = 0
        self._rel_ids: dict = {}   # relationship id -> internal id (FalkorDB's id(r)), never reused
        self.proj_meta: dict = {}  # the pass marker (_GVProjMeta) — kept apart, never counted
        self.swept_seq = None      # the tombstone sweep's watermark on that marker
        self.cursor = None         # a long pass's resume point on that marker

    async def query(self, cypher: str, params: dict = None):
        params = params or {}
        # Connectivity probe the non-destructive rebuild issues BEFORE the full-seed drop
        # (a trivial read that never touches the graph); a reachable instance answers it.
        if cypher == "RETURN 1":
            return _Result([[1]])
        # A customer graph with no recorded spelling is read for it (``reconcile.graph_spelling``):
        # each label and relationship type it holds. One spelling of each, so nothing is probed.
        if cypher == "CALL db.labels()":
            return _Result([[lb] for lb in sorted({n.get("_label") for n in self.nodes.values()})])
        if cypher == "CALL db.relationshipTypes()":
            return _Result([[t] for t in sorted({e.get("type") for e in self.edges.values()})])
        # Projection verify (Part 1E) — mirrors `reconcile.falkor_counts`: exclude the
        # rollup-derived artifacts (the :AGGREGATED layer and the DERIVED_LABELS markers)
        # the same way FalkorDB's WHERE does.
        #
        # EVALUATED, never string-matched. A literal `cypher == "…"` here is a booby trap:
        # `falkor_counts` grew two more DERIVED_LABELS into its WHERE clause, this fake
        # stopped recognising the query, and `_verify_and_heal` catches ANY count failure
        # as "verify skipped -> publish". Four e2e tests that exist to prove the projector
        # HOLDS BACK on a mismatch were therefore testing nothing, in the exact machinery
        # that wedged a projection for 14 hours. Parse the exclusions out of the clause so
        # the fake tracks the real cypher instead of a snapshot of it.
        m = re.fullmatch(
            r"MATCH \(n\)(?: WHERE (.+?))? RETURN count\(n\) AS c", cypher.strip()
        )
        if m:
            excluded = set(re.findall(r"NOT '([^']+)' IN labels\(n\)", m.group(1) or ""))
            if m.group(1) and not excluded:
                raise AssertionError(
                    f"node-count WHERE clause is no longer label exclusions: {cypher!r}"
                )
            return _Result([[sum(1 for n in self.nodes.values()
                                 if n.get("_label") not in excluded)]])
        m = re.fullmatch(
            r"MATCH \(\)-\[r\]->\(\)(?: WHERE (.+?))? RETURN count\(r\) AS c", cypher.strip()
        )
        if m:
            excluded = set(re.findall(r"type\(r\) <> '([^']+)'", m.group(1) or ""))
            if m.group(1) and not excluded:
                raise AssertionError(
                    f"edge-count WHERE clause is no longer type exclusions: {cypher!r}"
                )
            return _Result([[sum(1 for e in self.edges.values()
                                 if e.get("type") not in excluded)]])
        # The constant-time counts (``reconcile.falkor_counts`` on a key the projector owns): one
        # label's nodes, one type's relationships, and the internal-id high-water mark.
        m = re.fullmatch(r"MATCH \(n:`([^`]+)`\) RETURN count\(n\) AS c", cypher.strip())
        if m:
            # (The pass marker is kept apart from ``nodes``, so neither count sees it.)
            return _Result([[sum(1 for n in self.nodes.values() if n.get("_label") == m.group(1))]])
        m = re.fullmatch(r"MATCH \(\)-\[r:`([^`]+)`\]->\(\) RETURN count\(r\) AS c", cypher.strip())
        if m:
            return _Result([[sum(1 for e in self.edges.values() if e.get("type") == m.group(1))]])
        if cypher == "MATCH (n) RETURN max(id(n)) AS c":
            ids = [self._id_of(u) for u in self.nodes]
            return _Result([[max(ids) if ids else None]])
        # A customer key's counts, a window of internal node ids at a time (``_paged_counts``).
        if cypher.startswith("MATCH (n) WHERE id(n) >= $lo AND id(n) < $hi AND n.urn IS NOT NULL") \
                and cypher.endswith("RETURN count(n) AS c"):
            excluded = set(re.findall(r"NOT '([^']+)' IN labels\(n\)", cypher))
            return _Result([[sum(1 for u, n in self.nodes.items()
                                 if params["lo"] <= self._id_of(u) < params["hi"]
                                 and n.get("_label") not in excluded and u)]])
        if cypher.startswith("MATCH (a)-[r]->(b) WHERE id(a) >= $lo AND id(a) < $hi AND type(r) <>") \
                and cypher.endswith("RETURN count(DISTINCT [a.urn, type(r), b.urn]) AS c"):
            excluded = set(re.findall(r"type\(r\) <> '([^']+)'", cypher))
            return _Result([[len({(e["src"], e["type"], e["tgt"]) for e in self.edges.values()
                                  if e.get("type") not in excluded and e["src"] in self.nodes
                                  and params["lo"] <= self._id_of(e["src"]) < params["hi"]})]])
        # The same count for a graph the projector does not own (``owned=False``): DISTINCT
        # (source urn, type, target urn) triples between urn-bearing endpoints. Every node here
        # carries a urn (it is keyed by one), so only the type exclusions are evaluated.
        m = re.fullmatch(
            r"MATCH \(a\)-\[r\]->\(b\) WHERE (.+?) RETURN count\(DISTINCT \[a\.urn, type\(r\), "
            r"b\.urn\]\) AS c", cypher.strip()
        )
        if m:
            excluded = set(re.findall(r"type\(r\) <> '([^']+)'", m.group(1)))
            return _Result([[len({(e["src"], e["type"], e["tgt"]) for e in self.edges.values()
                                  if e.get("type") not in excluded})]])
        # Content-verify scans (reconciler primitives the full-seed verify now runs): the sorted
        # id-set streams + the deep urn fetch, over the same in-memory graph. entityId IS NOT NULL
        # / rollup exclusion mirror the real scan's guards.
        if cypher == _SCAN_NODES:
            # RETURN n.entityId, n.urn, n.displayName, labels(n) — the scan now carries the deep fields
            rows = sorted(([n["entityId"], n.get("urn"), n.get("displayName"), [n.get("_label")]]
                           for n in self.nodes.values()
                           if n.get("_label") != "_GVRollupMeta" and n.get("entityId") is not None),
                          key=lambda r: r[0])
            return _Result(rows[params["s"]: params["s"] + params["l"]])
        if cypher == _SCAN_EDGES:
            # RETURN toString(r.id), type(r), properties(r) (r.id == eid; parallel edges already
            # collapsed to one entry in self.edges by the MERGE interpreter above)
            rows = sorted(([eid, e.get("type"), {**(e.get("native") or {}), **{k: v for k, v in (
                               ("id", eid), ("confidence", e.get("conf")),
                               ("properties", e.get("props")), ("gvHash", e.get("gvHash")))
                               if v is not None}}]
                           for eid, e in self.edges.items()
                           if e.get("type") != "AGGREGATED" and eid is not None),
                          key=lambda r: r[0])
            return _Result(rows[params["s"]: params["s"] + params["l"]])
        # The native-property budget and the platform's property-name reserve that every
        # node pass runs first (``_registered_property_names`` /
        # ``reserve_platform_property_names``): names registered so far, and the
        # create-then-delete carrier that registers the platform's own.
        if cypher == "CALL db.propertyKeys() YIELD propertyKey RETURN propertyKey":
            return _Result([[k] for k in sorted(self._property_keys)])
        if cypher == "CREATE (r:_PropReserve) SET r += $names":
            self._property_keys.update(params["names"])
            return None
        if cypher == "MATCH (r:_PropReserve) DELETE r":
            return None
        # In-place reconcile scans (``FalkorProjector._scan_projection``): the internal-id
        # high-water mark, then node and edge pages by internal-id range.
        if cypher == "MATCH (n) RETURN max(id(n))":
            ids = [self._id_of(u) for u in self.nodes]
            return _Result([[max(ids) if ids else None]])
        if cypher.startswith("MATCH (n) WHERE id(n) >= $lo AND id(n) < $hi RETURN"):
            return _Result([[self._id_of(u), [n.get("_label")], u, n.get("gvHash")]
                            for u, n in self.nodes.items()
                            if params["lo"] <= self._id_of(u) < params["hi"]])
        # The paged reconcile's reads and deletes (``FalkorProjector._reconcile_streamed``): a page
        # of relationships with their own ids, deletes by internal id, and lookups by key.
        if cypher.startswith("MATCH (a)-[r]->(b) WHERE id(a) >= $lo AND id(a) < $hi") \
                and "RETURN id(r), labels(a)" in cypher:
            # A slice of a page: in internal id order, after ``$after``, at most ``$k``.
            rows = sorted([[self._rel_id(eid), [self.nodes[e["src"]].get("_label")], e["src"],
                            e["type"], [self.nodes[e["tgt"]].get("_label")], e["tgt"], eid]
                           for eid, e in self.edges.items()
                           if e["src"] in self.nodes and e["tgt"] in self.nodes
                           and e["type"] != "AGGREGATED"
                           and params["lo"] <= self._id_of(e["src"]) < params["hi"]
                           and self._rel_id(eid) > params.get("after", -1)])
            return _Result(rows[:params["k"]] if "k" in params else rows)
        if cypher == "UNWIND $ids AS i MATCH ()-[r]->() WHERE id(r) = i DELETE r":
            for eid in [k for k in self.edges if self._rel_id(k) in params["ids"]]:
                self.edges.pop(eid, None)
            return None
        # The same, matched from the source by urn (``_reconcile_streamed``).
        if cypher.startswith("UNWIND $batch AS it MATCH (a:") and cypher.endswith(
                "WHERE id(r) = it.rid DELETE r"):
            for it in params["batch"]:
                for eid in [k for k, e in self.edges.items() if self._rel_id(k) == it["rid"]
                            and e["src"] == it["src"] and e["tgt"] == it["tgt"]]:
                    self.edges.pop(eid, None)
            return None
        if cypher == "UNWIND $ids AS i MATCH (n) WHERE id(n) = i DETACH DELETE n":
            for u in [u for u in self.nodes if self._id_of(u) in params["ids"]]:
                self._drop_node(u)
            return None
        if cypher.startswith("UNWIND $urns AS u MATCH (n:") and cypher.endswith("RETURN u, n.gvHash"):
            label = cypher.split("MATCH (n:", 1)[1].split(" {urn:", 1)[0]
            return _Result([[u, self.nodes[u].get("gvHash")] for u in params["urns"]
                            if u in self.nodes and self.nodes[u].get("_label") == label])
        if cypher.startswith("UNWIND $batch AS it MATCH (a:") and cypher.endswith(
                "RETURN it.src, it.tgt, r.gvHash"):
            slb = cypher.split("MATCH (a:", 1)[1].split(" {urn:", 1)[0]
            rel = cypher.split("-[r:", 1)[1].split("]->", 1)[0]
            tlb = cypher.split("MATCH (b:", 1)[1].split(" {urn:", 1)[0]
            return _Result([[it["src"], it["tgt"], e.get("gvHash")] for it in params["batch"]
                            for e in self.edges.values()
                            if e["src"] == it["src"] and e["tgt"] == it["tgt"] and e["type"] == rel
                            and (self.nodes.get(e["src"]) or {}).get("_label") == slb
                            and (self.nodes.get(e["tgt"]) or {}).get("_label") == tlb])
        if cypher.startswith("MATCH (a)-[r]->(b) WHERE id(a) >= $lo AND id(a) < $hi"):
            return _Result([[self._id_of(e["src"]), e["type"], self._id_of(e["tgt"]), e.get("gvHash")]
                            for e in self.edges.values()
                            if e["src"] in self.nodes and e["tgt"] in self.nodes
                            and e["type"] != "AGGREGATED"
                            and params["lo"] <= self._id_of(e["src"]) < params["hi"]])
        # The edge merge's removed-property read: the keys each relationship holds, its envelope
        # and its native properties.
        if cypher.startswith("UNWIND $batch AS it MATCH (a:") and cypher.endswith(
                "RETURN it.src, it.tgt, keys(r)"):
            rel = cypher.split("-[r:", 1)[1].split("]->", 1)[0]
            return _Result([[it["src"], it["tgt"],
                             ["id", "properties", "gvHash", *(e.get("native") or {})]]
                            for it in params["batch"] for e in self.edges.values()
                            if e["src"] == it["src"] and e["tgt"] == it["tgt"] and e["type"] == rel])
        # The node merge's removed-property read: the keys each node still holds.
        if cypher.startswith("UNWIND $urns AS u MATCH (n:") and "RETURN u, keys(n)" in cypher:
            return _Result([[u, [k for k in self.nodes[u] if not k.startswith("_")],
                             self.nodes[u].get("urnSource"), self.nodes[u].get("nameSource")]
                            for u in params["urns"] if u in self.nodes])
        # A retype, in place: the node keeps its edges.
        if cypher.startswith("UNWIND $urns AS u MATCH (n:") and " SET n:" in cypher and " REMOVE n:" in cypher:
            new = cypher.split(" SET n:", 1)[1].split(" REMOVE", 1)[0]
            for u in params["urns"]:
                if u in self.nodes:
                    self.nodes[u]["_label"] = new
            return None
        # Node upsert: UNWIND $batch AS item MERGE (n:{label} {urn: item.urn}) SET ... REMOVE ...
        if cypher.startswith("UNWIND $batch AS item MERGE (n:"):
            label = cypher[len("UNWIND $batch AS item MERGE (n:"):].split(" {urn:", 1)[0]
            for it in params["batch"]:
                self._id_of(it["urn"])
                self.nodes[it["urn"]] = {**it, "_label": label}
            return None
        # Edge upsert (LABEL-ANCHORED): UNWIND $batch AS item MATCH (a:{slb} {urn: item.src})
        #   MATCH (b:{tlb} {urn: item.tgt}) MERGE (a)-[r:{rel}]->(b) SET ...
        if cypher.startswith("UNWIND $batch AS item MATCH (a:") and "MERGE (a)-[r:" in cypher:
            slb = cypher.split("MATCH (a:", 1)[1].split(" {urn:", 1)[0]
            tlb = cypher.split("MATCH (b:", 1)[1].split(" {urn:", 1)[0]
            rel = cypher.split("MERGE (a)-[r:", 1)[1].split("]->", 1)[0]
            for it in params["batch"]:
                a, b = self.nodes.get(it["src"]), self.nodes.get(it["tgt"])
                # Label-anchored MATCH: BOTH endpoints must exist WITH the anchored label, else the
                # row binds nothing and the edge is silently not created (models the real drop).
                if a and b and a.get("_label") == slb and b.get("_label") == tlb:
                    # id-less MERGE collapses parallel edges: FalkorDB keys a relationship on the
                    # (src, type, tgt) TRIPLE, so N edges sharing a triple become ONE (r.id = last
                    # writer). Drop any existing same-triple edge before (re-)adding — a no-op for a
                    # graph with no parallel edges, faithful for one that has them.
                    native: dict = {}
                    for _k in [k for k, e in self.edges.items()
                               if e["src"] == it["src"] and e["tgt"] == it["tgt"] and e["type"] == rel]:
                        native.update(self.edges.pop(_k, None).get("native") or {})
                    # ``SET r += item.gone`` (nulls remove), then ``SET r += item.nativeProps``.
                    for k in it.get("gone") or {}:
                        native.pop(k, None)
                    native.update(it.get("nativeProps") or {})
                    self.edges[it["eid"]] = {"src": it["src"], "tgt": it["tgt"], "type": rel,
                                             "props": it.get("props"), "conf": it.get("conf"),
                                             "gvHash": it.get("gvHash"), "native": native}
            return None
        # Reconcile's edge delete by triple (no id): MATCH (a:{slb} {urn: item.src})
        #   MATCH (b:{tlb} {urn: item.tgt}) MATCH (a)-[r:{rel}]->(b) DELETE r
        if cypher.startswith("UNWIND $batch AS item MATCH (a:") and cypher.endswith("DELETE r") \
                and "{id: item.eid}" not in cypher:
            rel = cypher.split("-[r:", 1)[1].split("]->", 1)[0]
            for it in params["batch"]:
                for _k in [k for k, e in self.edges.items()
                           if e["src"] == it["src"] and e["tgt"] == it["tgt"] and e["type"] == rel]:
                    self.edges.pop(_k, None)
            return None
        # Typed + anchored edge delete: ...-[r:{rel} {id: item.eid}]->... DELETE r
        if "DELETE r" in cypher and "$batch" in cypher and "{id: item.eid}" in cypher:
            for it in params["batch"]:
                self.edges.pop(it["eid"], None)
            return None
        # Node delete by (label, urn): UNWIND $urns AS u MATCH (n:{label} {urn: u}) DETACH DELETE n
        if cypher.startswith("UNWIND $urns AS u MATCH (n:") and "DETACH DELETE n" in cypher:
            for u in params["urns"]:
                self._drop_node(u)
            return None
        # Heal-path node delete confirming entityId: UNWIND $pairs AS p MATCH (n:{label} {urn: p.urn})
        #   WHERE n.entityId = p.eid DETACH DELETE n
        if cypher.startswith("UNWIND $pairs AS p MATCH (n:") and "DETACH DELETE n" in cypher:
            for p in params["pairs"]:
                n = self.nodes.get(p["urn"])
                if n is not None and n.get("entityId") == p["eid"]:
                    self._drop_node(p["urn"])
            return None
        # The pass marker every publishing pass writes last (``projection._write_marker``).
        if cypher == "MERGE (m:_GVProjMeta {id: 'meta'}) SET m.seq = $seq, m.epoch = $epoch":
            self.proj_meta = dict(params)
            return None
        if cypher == ("MATCH (m:_GVProjMeta) RETURN m.pFrom, m.pTo, m.pStep, m.pAfter, "
                      "m.pStructural, m.pDropped, m.pDone, m.pStartedAt, m.pRate"):
            c = self.cursor
            return _Result([[c["from"], c["to"], c["step"], c["after"], c["structural"],
                             c["dropped"], c["done"], c["startedAt"], c["rate"]]] if c else [])
        if cypher.startswith("MERGE (m:_GVProjMeta {id: 'meta'}) SET m.pFrom = $from"):
            self.cursor = dict(params)
            return None
        if cypher == ("MATCH (m:_GVProjMeta) REMOVE m.pFrom, m.pTo, m.pStep, m.pAfter, "
                      "m.pStructural, m.pDropped, m.pDone, m.pStartedAt, m.pRate"):
            self.cursor = None
            return None
        if cypher == "MATCH (m:_GVProjMeta) RETURN m.sweptSeq":
            return _Result([[self.swept_seq]] if self.swept_seq is not None else [])
        if cypher == "MERGE (m:_GVProjMeta {id: 'meta'}) SET m.sweptSeq = $seq":
            self.swept_seq = params["seq"]
            return None
        # The Graph board's helper stamp, marked dirty before a pass writes a key the platform
        # owns (``projection._doubt_helpers``): this fake holds no stamp, so it matches nothing.
        if cypher == HELPER_META_MARK_DIRTY:
            return None
        # A node whose urn changed, moved to the new urn in place (``_rekey_in_place``).
        if cypher.startswith("UNWIND $batch AS it MATCH (n:") and cypher.endswith(
                "WITH n, it, m WHERE m IS NULL SET n.urn = it.new"):
            label = cypher.split("MATCH (n:", 1)[1].split(" {urn:", 1)[0]
            for it in params["batch"]:
                n = self.nodes.get(it["old"])
                if n is None or n.get("_label") != label or it["new"] in self.nodes:
                    continue
                self.nodes[it["new"]] = {**self.nodes.pop(it["old"]), "urn": it["new"]}
                self._ids[it["new"]] = self._ids.pop(it["old"])
                for e in self.edges.values():
                    e["src"] = it["new"] if e["src"] == it["old"] else e["src"]
                    e["tgt"] = it["new"] if e["tgt"] == it["old"] else e["tgt"]
            return None
        # The summary cells on a re-keyed or retyped node, keyed or stamped again
        # (``_aggkey_restamp``, ``_level_restamp``): this fake holds no summary cells.
        if (cypher.startswith("UNWIND $urns AS u MATCH (") and "[r:AGGREGATED]" in cypher
                and any(f"SET r.{k} = " in cypher for k in ("aggKey", "sourceLevel", "targetLevel"))):
            return None
        raise AssertionError(f"unexpected cypher emitted: {cypher!r}")

    def _rel_id(self, eid: str) -> int:
        """FalkorDB's internal id for a relationship — minted on first sight, never reused."""
        if eid not in self._rel_ids:
            self._rel_ids[eid] = len(self._rel_ids)
        return self._rel_ids[eid]

    def _id_of(self, urn: str) -> int:
        """FalkorDB's internal id for a node — minted on first sight, never reused."""
        if urn not in self._ids:
            self._ids[urn] = self._next_id
            self._next_id += 1
        return self._ids[urn]

    def _drop_node(self, urn: str) -> None:
        self.nodes.pop(urn, None)
        self._ids.pop(urn, None)
        for k in [k for k, e in self.edges.items() if e["src"] == urn or e["tgt"] == urn]:
            self.edges.pop(k, None)

    async def delete(self):
        """GRAPH.DELETE — drops the whole graph key (used by the clean-rebuild seed)."""
        self.nodes.clear()
        self.edges.clear()
        self._ids.clear()
        self.proj_meta = {}
        self.swept_seq = None
        self.cursor = None

    def entity_ids(self) -> set:
        return {n["entityId"] for n in self.nodes.values()}

    def node(self, entity_id: str) -> dict:
        return next(n for n in self.nodes.values() if n["entityId"] == entity_id)


class FakeFalkor:
    def __init__(self):
        self.graphs: dict = {}

    def __call__(self, name: str, provider_id=None) -> FakeGraph:
        return self.graphs.setdefault(name, FakeGraph())


async def _edit_publish(svc, graph_id, actor, ops, msg):
    d = await svc.open_draft(graph_id=graph_id, owner=actor)
    await svc.stage_changes(graph_id=graph_id, branch_id=d, actor=actor, ops=ops)
    await svc.checkpoint(graph_id=graph_id, branch_id=d, actor=actor)
    await svc.publish(graph_id=graph_id, branch_id=d, actor=actor, message=msg)


async def _watermark(graph_id: str) -> int:
    async with db.graphver_session() as s:
        ps = await s.get(ProjectionStateORM, graph_id)
        return ps.projected_commit_seq


async def _graph_name(graph_id: str) -> str:
    async with db.graphver_session() as s:
        ps = await s.get(ProjectionStateORM, graph_id)
        return ps.falkor_graph_name or FalkorProjector.default_graph_name(graph_id)


async def _assert_matches_main(svc, fake: FakeFalkor, graph_id: str) -> FakeGraph:
    """Projected FalkorDB graph (by entityId) == PG-materialized main state."""
    g = fake.graphs[await _graph_name(graph_id)]
    mid = await svc.main_branch_id(graph_id)
    st = await svc.materialize_state(graph_id=graph_id, branch_id=mid)
    assert g.entity_ids() == set(st["nodes"]), (g.entity_ids(), set(st["nodes"]))
    assert set(g.edges) == set(st["edges"]), (set(g.edges), set(st["edges"]))
    return g


def _node(displayName, props=None, etype="Dataset"):
    p = {"displayName": displayName, "entityType": etype}
    if props is not None:
        p["properties"] = props
    return p


def _edge(src, tgt, etype="FLOWS_TO"):
    return {"edgeType": etype, "sourceEntityId": src, "targetEntityId": tgt}


async def _run() -> None:
    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    fake = FakeFalkor()
    proj = FalkorProjector(graph_client_factory=fake, batch_size=2)   # tiny batch → UNWIND chunking

    # ── seed + first projection (pinned target: unpinned graphs are no longer projected) ──
    first_name = "gvt_" + os.urandom(3).hex()
    G = await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws1",
                               actor="alice", falkor_graph_name=first_name, owns_falkor_graph=True)
    gid = G["graph_id"]
    await _edit_publish(svc, gid, "alice", [
        {"op": "create", "entity_kind": "node", "entity_id": "A",
         "payload": _node("Alpha", {"owner": "team-a", "meta": {"k": 1}})},
        {"op": "create", "entity_kind": "node", "entity_id": "B", "payload": _node("Beta")},
        {"op": "create", "entity_kind": "edge", "entity_id": "E1", "payload": _edge("A", "B")},
    ], "seed")
    r = await proj.project_graph(gid)
    assert r["projected"] == 2 and not r["noop"], r
    g = await _assert_matches_main(svc, fake, gid)
    assert g.entity_ids() == {"A", "B"} and set(g.edges) == {"E1"}
    a = g.node("A")
    assert a["displayName"] == "Alpha"
    assert a["nativeProps"] == {"owner": "team-a"}           # scalar user prop → native
    assert a["propertiesRaw"] == '{"meta": {"k": 1}}'        # nested user prop → JSON residual
    assert g.nodes[a["urn"]]                                  # node is keyed by urn (gv:A here)
    assert a["urn"] == "gv:A"                                 # no urn in payload → stable fallback
    assert await _watermark(gid) == 2

    # ── idempotent no-op when caught up ──────────────────────────────────
    assert (await proj.project_graph(gid))["noop"] is True

    # ── incremental: update A, add C + edge A->C ─────────────────────────
    await _edit_publish(svc, gid, "alice", [
        {"op": "update", "entity_kind": "node", "entity_id": "A", "payload": _node("Alpha2")},
        {"op": "create", "entity_kind": "node", "entity_id": "C", "payload": _node("Gamma")},
        {"op": "create", "entity_kind": "edge", "entity_id": "E2", "payload": _edge("A", "C")},
    ], "grow")
    assert (await proj.project_graph(gid))["projected"] == 3
    g = await _assert_matches_main(svc, fake, gid)
    assert g.entity_ids() == {"A", "B", "C"} and set(g.edges) == {"E1", "E2"}
    assert g.node("A")["displayName"] == "Alpha2"

    # ── deletes: drop E1 then B ──────────────────────────────────────────
    await _edit_publish(svc, gid, "alice", [
        {"op": "delete", "entity_kind": "edge", "entity_id": "E1", "payload": None},
        {"op": "delete", "entity_kind": "node", "entity_id": "B", "payload": None},
    ], "prune")
    assert (await proj.project_graph(gid))["projected"] == 4
    g = await _assert_matches_main(svc, fake, gid)
    assert g.entity_ids() == {"A", "C"} and set(g.edges) == {"E2"}

    # ── crash recovery: rewind the watermark, re-apply window — idempotent ─
    async with db.graphver_session() as s:
        ps = await s.get(ProjectionStateORM, gid)
        ps.projected_commit_seq = 3                  # apply landed but watermark write was "lost"
    assert (await proj.project_graph(gid))["projected"] == 4
    g = await _assert_matches_main(svc, fake, gid)
    assert g.entity_ids() == {"A", "C"} and set(g.edges) == {"E2"}   # converged, no dup/loss

    # ── a fork has no graph of its own: it reads through its parent's, and is never projected ───
    F = await svc.fork_graph(parent_graph_id=gid, workspace_id="ws1", actor="bob")
    fr = await proj.project_graph(F["graph_id"])
    assert fr["noop"] and fr["skipped"] == "fork"
    assert await _graph_name(F["graph_id"]) == FalkorProjector.default_graph_name(F["graph_id"])
    assert FalkorProjector.default_graph_name(F["graph_id"]) not in fake.graphs

    # ── self-healing re-point: ensure_projection_target re-points a graph still on the gv_<id>
    # placeholder to the data source's real graph and resets the watermark; the next projection
    # REBUILDS that graph clean — a stale row main no longer has must be gone (the additive seed
    # alone would leave it: the reported "deletes still show on Main").
    placeholder = FalkorProjector.default_graph_name(gid)
    async with db.graphver_session() as s:
        (await s.get(ProjectionStateORM, gid)).falkor_graph_name = placeholder
    real_name = "real_ds_graph_" + os.urandom(3).hex()      # one versioned graph per key (uq_ps_key)
    fake(real_name).nodes["gv:STALE"] = {"urn": "gv:STALE", "entityId": "STALE", "displayName": "stale"}
    old = await svc.ensure_projection_target(graph_id=gid, falkor_graph_name=real_name)
    assert old == placeholder, old                                     # returns the now-orphaned name to drop
    assert await _graph_name(gid) == real_name                         # re-pointed to the real graph
    assert await _watermark(gid) == 0                                  # reset → next projection is a full reseed
    assert (await proj.project_graph(gid))["projected"] == 4
    rg = fake.graphs[real_name]
    assert "STALE" not in rg.entity_ids(), rg.entity_ids()             # clean rebuild dropped the stale node
    assert rg.entity_ids() == {"A", "C"} and set(rg.edges) == {"E2"}   # == materialized main
    assert (await proj.project_graph(gid))["noop"] is True             # caught up; no churn on the next call

    # a pinned graph is never re-pointed: its key changes only through move_projection.
    async with db.graphver_session() as s:
        epoch = (await s.get(ProjectionStateORM, gid)).epoch
    other = "other_" + os.urandom(3).hex()
    assert await svc.ensure_projection_target(graph_id=gid, falkor_graph_name=other) is None
    async with db.graphver_session() as s:
        ps = await s.get(ProjectionStateORM, gid)
        assert (ps.falkor_graph_name, ps.epoch) == (real_name, epoch)

    # a fork is left untouched — it has no graph of its own (no re-point, returns None).
    assert await svc.ensure_projection_target(graph_id=F["graph_id"], falkor_graph_name=real_name) is None
    assert await _graph_name(F["graph_id"]) == FalkorProjector.default_graph_name(F["graph_id"])

    await db.dispose_engine()


@pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres to run")
def test_versioning_projection_e2e():
    asyncio.run(_run())


async def _run_target_resolver() -> None:
    """B1: a worker-driven projection self-heals its target via the injected ``target_resolver``.

    A graph projected before its real FalkorDB name was injected lives in an orphan ``gv_<id>`` that
    the canvas never reads, so merged main never surfaces ("merge reverts to old state"). The async
    worker has no access to the app-layer ``project_now`` repair, so its projector is given a
    ``target_resolver`` (mirrors ``FalkorProjector(target_resolver=repair_projection_target)``): every
    ``project_graph`` re-points to the real graph, rebuilds there, and drops the orphan."""
    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    fake = FakeFalkor()

    G = await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws1", actor="alice")
    gid = G["graph_id"]
    await _edit_publish(svc, gid, "alice", [
        {"op": "create", "entity_kind": "node", "entity_id": "A", "payload": _node("Alpha")},
        {"op": "create", "entity_kind": "node", "entity_id": "B", "payload": _node("Beta")},
    ], "seed")

    # Pre-B1 legacy state: the row was once pinned to (and projected into) its orphan gv_<id>.
    # A resolver-less projection NO LONGER creates that state — unpinned graphs are skipped
    # outright (nothing reads a synthetic gv_ key) — so first pin the new invariant, then
    # simulate the legacy row by pinning the orphan name explicitly.
    orphan_name = FalkorProjector.default_graph_name(gid)
    r0 = await FalkorProjector(graph_client_factory=fake, batch_size=2).project_graph(gid)
    assert r0["noop"] and r0.get("skipped") == "unpinned", r0
    assert fake.graphs.get(orphan_name) is None                      # no orphan key was created
    await svc.ensure_projection_target(graph_id=gid, falkor_graph_name=orphan_name)

    # The worker's projector carries a target_resolver pinning the data source's REAL graph.
    real_name = "real_ds_graph_b1_" + os.urandom(3).hex()

    async def resolver(s, graph_id):                 # same contract as repair_projection_target(svc, gid)
        return await s.ensure_projection_target(graph_id=graph_id, falkor_graph_name=real_name)

    worker_proj = FalkorProjector(graph_client_factory=fake, batch_size=2, target_resolver=resolver)
    await _edit_publish(svc, gid, "alice",
                        [{"op": "create", "entity_kind": "node", "entity_id": "C", "payload": _node("Gamma")}],
                        "grow")

    r = await worker_proj.project_graph(gid)
    assert not r["noop"], r
    assert await _graph_name(gid) == real_name                       # self-healed: re-pointed to the real graph
    assert fake.graphs[real_name].entity_ids() == {"A", "B", "C"}    # full rebuild == materialized main
    assert fake(orphan_name).entity_ids() == set()                   # orphan dropped (RAM reclaimed)
    assert (await worker_proj.project_graph(gid))["noop"] is True    # caught up; idempotent

    await db.dispose_engine()


@pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres to run")
def test_versioning_projection_target_resolver_e2e():
    asyncio.run(_run_target_resolver())


# ── Non-destructive rebuild: probe before the full-seed drop; abort on a drop failure ──────────
#
# A full seed DROPs the FalkorDB graph key and re-MERGEs it from Postgres. If the resolved client
# is unreachable/misrouted, nothing may be written and the existing cache must survive; and a full
# replay never drops the graph at all. These fakes make the probe fail on demand, and make any
# drop fail loudly so a test proves it never happened.

class _ProbeFailGraph(FakeGraph):
    """A reachable-check that fails: the connectivity probe (``RETURN 1``) raises, as an
    unreachable/misrouted instance would. ``delete`` records whether it was ever called."""

    def __init__(self):
        super().__init__()
        self.delete_called = False

    async def query(self, cypher: str, params: dict = None):
        if cypher == "RETURN 1":
            raise ConnectionError("Connection refused")
        return await super().query(cypher, params)

    async def delete(self):
        self.delete_called = True
        await super().delete()


class _DropFailGraph(FakeGraph):
    """Reachable (the probe answers) but ``delete`` raises the injected error. ``apply_ran``
    flips on the first MERGE/DELETE apply query, so a test can assert the MERGE never ran."""

    def __init__(self, drop_exc: Exception):
        super().__init__()
        self._drop_exc = drop_exc
        self.apply_ran = False

    async def query(self, cypher: str, params: dict = None):
        if cypher.startswith("UNWIND") and re.search(r"\b(MERGE|DELETE|SET|CREATE)\b", cypher):
            self.apply_ran = True                        # a write, not an UNWIND that only reads
        return await super().query(cypher, params)

    async def delete(self):
        raise self._drop_exc


async def _seed_pinned_graph(svc, name: str) -> str:
    """Create + publish a two-node graph pinned to ``name`` (a real FalkorDB target), left at
    watermark 0 so the next ``project_graph`` takes the full-seed (drop-then-reseed) path. The
    platform owns the key: a key it did not mint starts parked, and is never full-replayed over."""
    G = await svc.create_graph(data_source_id="ds_" + os.urandom(4).hex(), workspace_id="ws1",
                               actor="alice", falkor_graph_name=name, owns_falkor_graph=True)
    gid = G["graph_id"]
    await _edit_publish(svc, gid, "alice", [
        {"op": "create", "entity_kind": "node", "entity_id": "A", "payload": _node("Alpha")},
        {"op": "create", "entity_kind": "node", "entity_id": "B", "payload": _node("Beta")},
    ], "seed")
    return gid


async def _projection_state(gid: str):
    async with db.graphver_session() as s:
        ps = await s.get(ProjectionStateORM, gid)
        return ps.status, ps.last_error, ps.projected_commit_seq


async def _run_probe_fails_no_drop() -> None:
    """Unreachable target: ``project_graph`` RAISES before any drop — nothing dropped, the
    existing cache survives untouched, the watermark does not advance, ``last_error`` is set."""
    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    fake = FakeFalkor()
    name = "gvt_" + os.urandom(3).hex()
    g = _ProbeFailGraph()
    g.nodes["gv:OLD"] = {"urn": "gv:OLD", "entityId": "OLD", "_label": "Dataset", "displayName": "old"}
    fake.graphs[name] = g
    gid = await _seed_pinned_graph(svc, name)

    proj = FalkorProjector(graph_client_factory=fake, batch_size=2)
    raised = False
    try:
        await proj.project_graph(gid)
    except ConnectionError:
        raised = True
    assert raised, "project_graph must RAISE when the connectivity probe fails"
    assert not g.delete_called, "the graph key must NOT be dropped when the probe fails"
    assert "OLD" in g.entity_ids(), "the existing read cache must be left intact"

    status, last_error, projected = await _projection_state(gid)
    assert status == "idle", status                  # outer handler reset the 'rebuilding' row
    assert last_error, "last_error must record the surfaced failure"
    assert projected == 0, projected                 # watermark did NOT advance
    await db.dispose_engine()


async def _run_full_seed_never_drops() -> None:
    """A full replay reconciles IN PLACE: it never drops the graph key (dropping renumbered every
    label / type / property id under every long-lived reader and took the indexes and rollups
    with it), yet the cache still ends up equal to committed main — content main does not hold
    is removed by the reconcile's diff, not by a wipe."""
    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    fake = FakeFalkor()
    name = "gvt_" + os.urandom(3).hex()
    g = _DropFailGraph(AssertionError("a full replay must never drop the graph"))
    g.nodes["gv:OLD"] = {"urn": "gv:OLD", "entityId": "OLD", "_label": "Dataset", "displayName": "old"}
    fake.graphs[name] = g
    gid = await _seed_pinned_graph(svc, name)

    proj = FalkorProjector(graph_client_factory=fake, batch_size=2)
    r = await proj.project_graph(gid)
    assert not r["noop"] and r["projected"] == 2, r
    assert g.entity_ids() == {"A", "B"}, g.entity_ids()   # OLD reconciled away, A/B written
    status, last_error, projected = await _projection_state(gid)
    assert status == "idle" and projected == 2 and not last_error, (status, projected, last_error)

    # Nothing differs any more, so a second full replay writes nothing at all.
    assert await svc.request_projection_rebuild(gid) is True
    g.apply_ran = False
    r = await proj.project_graph(gid)
    assert r["projected"] == 2 and r["applied"] == 0, r
    assert not g.apply_ran, "an up-to-date cache must not be rewritten"
    await db.dispose_engine()


async def _run_first_seed_into_a_fresh_key() -> None:
    """A never-projected graph (no key yet) is the same code path: the diff is "everything"."""
    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    fake = FakeFalkor()
    name = "gvt_" + os.urandom(3).hex()
    g = _DropFailGraph(AssertionError("a first seed must never drop the graph"))
    fake.graphs[name] = g
    gid = await _seed_pinned_graph(svc, name)

    proj = FalkorProjector(graph_client_factory=fake, batch_size=2)
    r = await proj.project_graph(gid)
    assert not r["noop"], r
    assert g.apply_ran, "the fresh-graph seed must write committed main"
    assert g.entity_ids() == {"A", "B"}, g.entity_ids()
    status, _, projected = await _projection_state(gid)
    assert status == "idle" and projected == 2, (status, projected)
    await db.dispose_engine()


async def _run_healthy_full_seed() -> None:
    """A healthy client full-seeds exactly as today: the probe answers, the drop clears, the
    MERGE lands committed main. (The broad seed/incremental/reseed path is covered by _run.)"""
    await models.create_schema_and_partitions()
    svc = GraphVersioningService()
    fake = FakeFalkor()
    name = "gvt_" + os.urandom(3).hex()
    gid = await _seed_pinned_graph(svc, name)

    proj = FalkorProjector(graph_client_factory=fake, batch_size=2)
    r = await proj.project_graph(gid)
    assert not r["noop"] and r["projected"] == 2, r
    assert fake.graphs[name].entity_ids() == {"A", "B"}
    status, _, projected = await _projection_state(gid)
    assert status == "idle" and projected == 2, (status, projected)
    await db.dispose_engine()


@pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres to run")
def test_versioning_projection_probe_fails_no_drop_e2e():
    asyncio.run(_run_probe_fails_no_drop())


@pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres to run")
def test_versioning_projection_full_seed_never_drops_e2e():
    asyncio.run(_run_full_seed_never_drops())


@pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres to run")
def test_versioning_projection_first_seed_into_a_fresh_key_e2e():
    asyncio.run(_run_first_seed_into_a_fresh_key())


@pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"), reason="set GRAPHVER_E2E=1 + a live Postgres to run")
def test_versioning_projection_healthy_full_seed_e2e():
    asyncio.run(_run_healthy_full_seed())


if __name__ == "__main__":
    asyncio.run(_run())
    asyncio.run(_run_probe_fails_no_drop())
    asyncio.run(_run_full_seed_never_drops())
    asyncio.run(_run_first_seed_into_a_fresh_key())
    asyncio.run(_run_healthy_full_seed())
    print("versioning FalkorDB projection e2e: OK")
