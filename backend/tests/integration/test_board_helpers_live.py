"""The board's stored helpers, kept by the projector's own statements, against a live FalkorDB.

Random windows go through the projector's real write paths on a scratch key, with the helpers on:
nodes made, renamed and sent again; containment of two types (one spelled in lower case) and
lineage made, sent again, and deleted by entity id (a window), by key (the heal reconcile) and by
internal id, anchored and loose (a full replay); nodes deleted by urn (a window), by internal id
(a full replay) and by urn and entity id (the tombstone sweep), a node with its child in one
batch, rows repeated; nodes re-keyed and re-typed in place; a hub's relationships deleted a page
at a time before it; a window applied twice; a held statement replayed; parallel copies, a
shared child, two containment types between the same two nodes, cycles and self-loops among
them. After each window:
- every node's ``gxCc`` and ``gxPc`` equal a recount of its children and parents: each node a
  containment relationship joins it to, once however many do;
- a node that predates the helpers holds none of the counts, whatever was written around it;
- every parent whose list of children changed (a child added or removed, renamed, re-keyed or
  re-typed) has moved on a generation;
- every node written holds its name's words.
The same churn runs again (a quarter of its windows) with every read of what an entity holds
failing, so every node and relationship goes through the write that reports what it still
holds and is written again.

Run:  RUN_FALKOR_LIVE=1 FALKORDB_HOST=localhost FALKORDB_PORT=6379 \\
      python -m pytest tests/integration/test_board_helpers_live.py -q
``HELPERS_CHURN_WINDOWS`` (default 2,000) and ``HELPERS_CHURN_SEED`` set the run; a failure
names its seed and window.
"""
from __future__ import annotations

import asyncio
import os
import random
import uuid
from types import SimpleNamespace

import pytest

from backend.app.services.versioning import config
from backend.app.services.versioning import projection as P
from backend.app.services.versioning.board_helpers import HELPERS, Helpers
from backend.common.derived_artifacts import HELPER_META_LABEL
from backend.common.name_words import words_field

pytestmark = [
    pytest.mark.skipif(
        os.getenv("RUN_FALKOR_LIVE") != "1",
        reason="Set RUN_FALKOR_LIVE=1 (with FalkorDB reachable) to run the helpers' churn.",
    ),
]

WINDOWS = int(os.getenv("HELPERS_CHURN_WINDOWS", "2000"))
SEED = int(os.getenv("HELPERS_CHURN_SEED") or random.randrange(1, 10**9))
CONTAINS, SCHEMA, FLOWS = "CONTAINS", "has_schema", "FLOWS_TO"
H = Helpers.of([CONTAINS, SCHEMA])
LABELS = ("Domain", "System", "Table")
NAMES = ("ledger_entries", "Orders", "customerAccounts", "HTTPLogs2", "dim_date", "x", "", "Café")
#: Nodes the window keeps the key near: enough for hubs, shared children and cycles.
SIZE = 40


def _db():
    from falkordb.asyncio import FalkorDB

    return FalkorDB(host=os.getenv("FALKORDB_HOST", "localhost"),
                    port=int(os.getenv("FALKORDB_PORT", "6379")))


class _Session:
    """What ``_quarantine`` and ``_retry_quarantined`` ask of Postgres: the rows held, here."""

    def __init__(self):
        self.held = []

    def __call__(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, stmt, rows=None):
        if rows is not None:
            self.held.extend(SimpleNamespace(**row) for row in rows)
        held = self.held
        return SimpleNamespace(first=lambda: None, rowcount=0,
                               scalars=lambda: SimpleNamespace(all=lambda: list(held)))


class _Key:
    """The scratch key and what the windows know of it: each node's entity id, urn, label and
    name (``old:`` ids predate the helpers), and each relationship the projector made, by its
    type and ends."""

    def __init__(self, g, proj: P.FalkorProjector, rng: random.Random):
        self.g, self.proj, self.rng = g, proj, rng
        self.nodes = {}          # eid -> {"urn", "label", "name"}
        self.edges = {}          # (type, src eid, tgt eid) -> edge eid
        self.made = 0
        self.last = None         # the _apply arguments of the op just before, to send again

    def _eid(self, prefix="e"):
        self.made += 1
        return f"{prefix}{self.made}"

    async def q(self, cypher, params=None):
        return (await self.g.query(cypher, params or {})).result_set

    async def start(self):
        """A stamp, and nodes and containment that predate the helpers: written without them."""
        await self.q(f"CREATE (:{HELPER_META_LABEL} {{gxDirty: false}})")
        for _ in range(6):
            eid = self._eid("old:")
            node = {"urn": f"urn:{eid}", "label": self.rng.choice(LABELS),
                    "name": self.rng.choice(NAMES)}
            self.nodes[eid] = node
            await self.q(f"CREATE (:{node['label']} {{urn: $u, entityId: $e, displayName: $d}})",
                         {"u": node["urn"], "e": eid, "d": node["name"]})
        olds = list(self.nodes)
        for a, b in zip(olds, olds[1:]):
            await self._raw_edge(CONTAINS, a, b)

    async def _raw_edge(self, rel, a, b):
        """A relationship the projector did not make: a predating one, or a parallel copy of one
        it made, which a backfill counts as no other child."""
        na, nb = self.nodes[a], self.nodes[b]
        await self.q(f"MATCH (x:{na['label']} {{urn: $a}}), (y:{nb['label']} {{urn: $b}}) "
                     f"CREATE (x)-[:{rel} {{id: $i}}]->(y)",
                     {"a": na["urn"], "b": nb["urn"], "i": self._eid("raw")})

    # --- The ops, each through the projector's own path ----------------------------------- #

    async def apply(self, ups=(), eups=(), ndel=(), edel=()):
        self.last = (list(ups), list(eups), list(ndel), list(edel))
        await self.proj._apply(self.g, *self.last, owned=True)

    async def upsert_nodes(self):
        ups = []
        for _ in range(self.rng.randint(0, 4) if len(self.nodes) < SIZE else 0):
            eid = self._eid()
            self.nodes[eid] = {"urn": f"urn:{eid}", "label": self.rng.choice(LABELS),
                               "name": self.rng.choice(NAMES)}
            ups.append(eid)
        for eid in self.rng.sample(sorted(self.nodes), min(len(self.nodes), 3)):
            if self.rng.random() < 0.6:
                self.nodes[eid]["name"] = self.rng.choice(NAMES)       # renamed, or sent again
            ups.append(eid)
        await self.apply(ups=[(e, self.nodes[e]["urn"],
                               {"entityType": self.nodes[e]["label"],
                                "displayName": self.nodes[e]["name"]}) for e in ups])

    def _edge_up(self, key):
        rel, a, b = key
        na, nb = self.nodes[a], self.nodes[b]
        return (self.edges[key], na["urn"], nb["urn"], {"edgeType": rel}, na["label"], nb["label"])

    async def upsert_edges(self):
        keys = []
        ids = sorted(self.nodes)
        for _ in range(self.rng.randint(1, 6)):
            a = self.rng.choice(ids)
            b = a if self.rng.random() < 0.05 else self.rng.choice(ids)     # a self-loop
            key = (self.rng.choice((CONTAINS, CONTAINS, SCHEMA, FLOWS)), a, b)
            self.edges.setdefault(key, self._eid())
            keys.append(key)
        if self.edges and self.rng.random() < 0.5:
            keys.append(self.rng.choice(sorted(self.edges)))               # sent again
        await self.apply(eups=[self._edge_up(k) for k in keys + keys[:1]])  # a row repeated

    def _pick_edges(self, n):
        return self.rng.sample(sorted(self.edges), min(n, len(self.edges)))

    async def delete_edges(self):
        keys = self._pick_edges(self.rng.randint(1, 3))
        rows = [{"eid": self.edges[k], "src": self.nodes[k[1]]["urn"], "tgt": self.nodes[k[2]]["urn"],
                 "rel": k[0], "slb": self.nodes[k[1]]["label"], "tlb": self.nodes[k[2]]["label"]}
                for k in keys]
        for k in keys:
            del self.edges[k]
        await self.apply(edel=rows + rows[:1])

    async def delete_edges_by_key(self):
        """The heal reconcile's: every copy of a type between two ends, parallel copies too."""
        keys = self._pick_edges(self.rng.randint(1, 2))
        for k in keys:
            del self.edges[k]
        await self.proj._delete_edges_by_key(self.g, [
            (self.nodes[a]["label"], self.nodes[a]["urn"], rel, self.nodes[b]["label"],
             self.nodes[b]["urn"]) for rel, a, b in keys])

    async def delete_edges_by_internal_id(self):
        """A full replay's: by the internal ids a page of the key's relationships read, found
        between their ends where they have labels, by id alone where they have none."""
        rows = await self.q("MATCH (a)-[r]->(b) RETURN id(r), labels(a), a.urn, type(r), "
                            "labels(b), b.urn, r.id")
        if not rows:
            return
        picked = self.rng.sample(rows, min(len(rows), self.rng.randint(1, 4)))
        anchored, loose = {}, []
        for rid, la, su, rel, lb, tu, eid in picked:
            self._forget_edge(rel, su, tu, eid)
            if self.rng.random() < 0.5:
                anchored.setdefault((la[0], rel, lb[0]), []).append(
                    {"src": su, "tgt": tu, "rid": rid})
            else:
                loose.append(rid)
        for (la, rel, lb), items in anchored.items():
            await self.proj._laddered(self.g, "edge_delete_id",
                                      P._delete_edge_ids_cypher(f"`{rel}`", la, lb, H), items)
        await self.proj._laddered(self.g, "edge_delete_id", P._delete_loose_edges_cypher(H),
                                  loose + loose[:1], param="ids")

    def _forget_edge(self, rel, su, tu, eid):
        for key, known in list(self.edges.items()):
            if known == eid and key[0] == rel:
                del self.edges[key]

    def _drop_nodes(self, eids):
        for e in eids:
            self.nodes.pop(e, None)
        for key in [k for k in self.edges if k[1] in eids or k[2] in eids]:
            del self.edges[key]

    def _with_child(self, n):
        """``n`` nodes, a parent and one of its children among them when the key has one."""
        picked = self.rng.sample(sorted(self.nodes), min(n, len(self.nodes)))
        kids = [b for (rel, a, b) in self.edges if rel != FLOWS and a == picked[0] and b != a]
        return picked + kids[:1]

    async def delete_nodes(self):
        eids = list(dict.fromkeys(self._with_child(self.rng.randint(1, 2))))
        rows = [(self.nodes[e]["urn"], self.nodes[e]["label"]) for e in eids]
        self._drop_nodes(eids)
        await self.apply(ndel=rows + rows[:1])

    async def delete_nodes_by_internal_id(self):
        eids = list(dict.fromkeys(self._with_child(self.rng.randint(1, 2))))
        ids = [r[0] for r in await self.q("MATCH (n) WHERE n.entityId IN $e RETURN id(n)",
                                          {"e": eids})]
        self._drop_nodes(eids)
        await self.proj._delete_nodes_by_id(self.g, ids + ids[:1])

    async def delete_nodes_by_pair(self):
        """The tombstone sweep's: by urn and entity id; one whose entity id differs is kept."""
        eids = self._with_child(1)
        label = self.nodes[eids[0]]["label"]
        eids = [e for e in eids if self.nodes[e]["label"] == label]
        pairs = [{"urn": self.nodes[e]["urn"], "eid": e} for e in eids]
        kept = self.rng.choice(sorted(self.nodes))
        if self.nodes[kept]["label"] == label and kept not in eids:
            pairs.append({"urn": self.nodes[kept]["urn"], "eid": "someone else"})
        self._drop_nodes(eids)
        await self.proj._laddered(self.g, "node_delete_pair",
                                  P._delete_nodes_by_pair_cypher(label, H), pairs, param="pairs")

    async def rekey(self):
        eid = self.rng.choice(sorted(self.nodes))
        node = self.nodes[eid]
        old, node["urn"] = node["urn"], f"urn:{self._eid('k')}"
        await self.proj._rekey_in_place(self.g, [(old, node["urn"], node["label"])])

    async def relabel(self):
        eid = self.rng.choice(sorted(self.nodes))
        node = self.nodes[eid]
        old, node["label"] = node["label"], self.rng.choice([x for x in LABELS if x != node["label"]])
        await self.proj._relabel_in_place(self.g, [(node["urn"], old, node["label"])])

    async def delete_hub(self):
        """A hub whose delete times out: its relationships a page at a time, then the node."""
        rows = await self.q("MATCH (n)-[r]-() WHERE n.entityId IS NOT NULL "
                            "RETURN n.entityId, count(r) ORDER BY count(r) DESC LIMIT 1")
        if not rows:
            return
        eid = rows[0][0]
        node = self.nodes[eid]
        label = node["label"]
        delete = self.proj._hub_safe_delete(self.g, f"MATCH (n:{label} {{urn: $u}})",
                                            P._delete_nodes_cypher(label, H), "urns")
        self._drop_nodes([eid])
        deleted = await delete(node["urn"], TimeoutError("a hub"))
        assert deleted

    async def parallel_copy(self):
        keys = [k for k in self.edges if k[0] != FLOWS]
        if keys:
            rel, a, b = self.rng.choice(sorted(keys))
            await self._raw_edge(rel, a, b)

    async def apply_again(self, last):
        """The window just applied, sent again (a pass cut short): nothing counts twice. Only
        right after it: a re-key in between would make its node again under the old urn."""
        if last is not None:
            await self.proj._apply(self.g, *last, owned=True)

    async def replay_held(self):
        """A new containment held by the pass, then replayed by the next."""
        ids = sorted(self.nodes)
        key = (CONTAINS, self.rng.choice(ids), self.rng.choice(ids))
        if key in self.edges:
            return
        self.edges[key] = self._eid()
        eid, su, tu, p, sl, tl = self._edge_up(key)
        item = {**P._edge_item(eid, su, tu, p), "gvHash": 0, "rel": CONTAINS}
        session = _Session()
        self.proj._session = session
        held = P._PASS_HELD.set(P._Held("g"))
        try:
            cypher = P._edge_merge_cypher(CONTAINS, sl, tl, helpers=H)
            assert await self.proj._quarantine("edge_merge", cypher, {"batch": [item]}, "held")
            P._PASS_HELD.set(None)
            await self.proj._retry_quarantined(self.g, "g", full_seed=False)
        finally:
            P._PASS_HELD.reset(held)
        assert session.held[0].params["gxv"] == H.digest

    OPS = ("upsert_nodes", "upsert_nodes", "upsert_edges", "upsert_edges", "upsert_edges",
           "delete_edges", "delete_edges_by_key", "delete_edges_by_internal_id", "delete_nodes",
           "delete_nodes_by_internal_id", "delete_nodes_by_pair", "rekey", "relabel",
           "delete_hub", "parallel_copy", "apply_again", "replay_held")

    async def window(self):
        ops = [self.rng.choice(self.OPS) for _ in range(self.rng.randint(1, 3))]
        for op in ops:
            last, self.last = self.last, None
            if not self.nodes:
                await self.upsert_nodes()
            elif op == "apply_again":
                await self.apply_again(last)
            else:
                await getattr(self, op)()
        return ops


async def _snapshot(key: _Key):
    """Each node, by internal id and entity id: its helpers, name, its children (each once, with
    its urn, labels and name, however many containment relationships reach it) and how many
    parents it has."""
    rows = await key.q(
        f"MATCH (n) WHERE NOT n:{HELPER_META_LABEL} "
        f"OPTIONAL MATCH (n)-[o]->(c) WHERE toUpper(type(o)) IN {H.types} "
        "WITH n, collect(DISTINCT CASE WHEN o IS NULL THEN NULL "
        "ELSE [id(c), c.urn, labels(c), c.displayName] END) AS kids "
        f"OPTIONAL MATCH (p)-[i]->(n) WHERE toUpper(type(i)) IN {H.types} "
        "RETURN id(n), n.entityId, n.displayName, n.gxCc, n.gxPc, n.gxGen, n.gxAlt, kids, "
        "count(DISTINCT p)")
    return {(nid, eid): SimpleNamespace(name=name, cc=cc, pc=pc, gen=gen, alt=alt,
                                        kids=sorted(map(repr, kids)), parents=parents)
            for nid, eid, name, cc, pc, gen, alt, kids, parents in rows}


def _check(before, after, where):
    for (nid, eid), n in after.items():
        if str(eid).startswith("old:"):
            assert (n.cc, n.pc, n.gen) == (None, None, None), (where, eid, "predates them")
            assert n.alt in (None, words_field(n.name)), (where, eid, n.name, n.alt)
            continue
        assert (n.cc, n.pc) == (len(n.kids), n.parents), (where, eid, n.cc, n.pc, n.kids)
        assert isinstance(n.gen, int), (where, eid, n.gen)
        assert n.alt == words_field(n.name), (where, eid, n.name, n.alt)
        was = before.get((nid, eid))
        if was is not None and was.kids != n.kids:
            assert n.gen != was.gen, (where, eid, "its children changed", was.kids, n.kids)


async def _churn(windows: int = WINDOWS):
    g = _db().select_graph(f"gvt_helpers_{uuid.uuid4().hex[:8]}")
    rng = random.Random(SEED)
    key = _Key(g, P.FalkorProjector(lambda *a, **k: g), rng)
    HELPERS.set(H)
    try:
        await key.start()
        for w in range(windows):
            before = await _snapshot(key)
            ops = await key.window()
            _check(before, await _snapshot(key), f"seed {SEED}, window {w}: {ops}")
        dirty = await key.q(f"MATCH (m:{HELPER_META_LABEL}) RETURN m.gxDirty")
        assert dirty == [[False]], "nothing here may doubt the helpers"
    finally:
        await g.delete()


def test_the_helpers_follow_every_write_the_projector_makes(monkeypatch):
    monkeypatch.setattr(P, "_HUB_PAGE", 2)
    monkeypatch.setattr(config, "PROJECTION_QUARANTINE", True)
    asyncio.run(_churn())


class _TimesOut:
    """A graph client whose every query times out."""

    async def query(self, *_a, **_k):
        raise TimeoutError("timed out, for the test")

    ro_query = query


def test_the_helpers_follow_writes_whose_reads_failed(monkeypatch):
    """Each entity whose read of what it holds fails (here, every one) is written by a statement
    that reports what it still holds, then written again with that removed: those writes keep
    the helpers as every other write does."""
    real, failed, times_out = P.FalkorProjector._laddered, [], _TimesOut()

    async def laddered(self, client, kind, cypher, rows, **kwargs):
        if kind in ("node_keys", "edge_keys"):
            failed.append(kind)
            client = times_out
        return await real(self, client, kind, cypher, rows, **kwargs)

    async def no_wait(_s):
        return None

    monkeypatch.setattr(P.FalkorProjector, "_laddered", laddered)
    monkeypatch.setattr(P, "_sleep", no_wait)
    monkeypatch.setattr(config, "PROJECTION_FLOOR_RETRIES", 0)
    monkeypatch.setattr(P, "_HUB_PAGE", 2)
    monkeypatch.setattr(config, "PROJECTION_QUARANTINE", True)
    asyncio.run(_churn(max(1, WINDOWS // 4)))
    assert {"node_keys", "edge_keys"} <= set(failed), "no read was made to fail"


def test_a_statement_held_without_the_helpers_doubts_them_when_replayed(monkeypatch):
    """Held before the deploy (or by a pass that kept none), its text keeps no counts: replayed
    by a pass that keeps them, it marks the stamp dirty before it lands."""
    monkeypatch.setattr(config, "PROJECTION_QUARANTINE", True)

    async def run():
        g = _db().select_graph(f"gvt_helpers_{uuid.uuid4().hex[:8]}")
        proj, session = P.FalkorProjector(lambda *a, **k: g), _Session()
        proj._session = session
        try:
            await g.query(f"CREATE (:{HELPER_META_LABEL} {{gxDirty: false}})")
            HELPERS.set(H)
            await proj._apply(g, [(e, f"urn:{e}", {"entityType": "Table", "displayName": e})
                                  for e in ("p", "c")], [], [], [], owned=True)
            held = P._PASS_HELD.set(P._Held("g"))
            HELPERS.set(None)                                  # the pass that held it kept none
            item = {**P._edge_item("r1", "urn:p", "urn:c", {"edgeType": CONTAINS}),
                    "gvHash": 0, "rel": CONTAINS}
            assert await proj._quarantine("edge_merge",
                                          P._edge_merge_cypher(CONTAINS, "Table", "Table"),
                                          {"batch": [item]}, "held")
            P._PASS_HELD.reset(held)
            HELPERS.set(H)                                     # replayed by one that keeps them
            await proj._retry_quarantined(g, "g", full_seed=False)
            rows = (await g.query(f"MATCH (m:{HELPER_META_LABEL}) RETURN m.gxDirty")).result_set
            assert rows == [[True]]
            landed = (await g.query("MATCH (:Table {urn: 'urn:p'})-[r:CONTAINS]->"
                                    "(:Table {urn: 'urn:c'}) RETURN count(r)")).result_set
            assert landed == [[1]]
        finally:
            await g.delete()

    asyncio.run(run())
