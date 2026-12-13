"""A platform over any small graph, for the assistant's tests.

:class:`GraphPlatform` answers the graph reads the assistant makes — schema,
introspection, catalogue, search, counts, name resolution, nodes, ancestors
and lineage walks — for a :class:`Graph` given as nodes, edges and a semantic
layer. Search, counts and resolution go through the platform's own in-memory
evaluator (``StubDeepSearchProvider`` over ``common.predicate_eval``), so a
predicate means here what it means on the real platform. Everything else
(views, workspaces, branding) is :class:`FakePlatform`'s.

Three graphs of different kinds, so an answer that only works on one kind
fails here:

* :data:`DATA_LAKE` — a slice of the data-lake seed: columns, jobs, a quality
  test, glossary terms and a domain, column logic, schedules and an SLA;
* :data:`RETAIL` — the Playground's retail pipeline sample, as it ships;
* :data:`ORDER_TO_CASH` — a process map: steps handing off to each other,
  roles that perform them, a policy that governs one, time targets and an
  approval rule, and a KPI with its formula.
"""
from __future__ import annotations

import json
from collections import Counter, deque
from dataclasses import dataclass, field
from typing import Any, Optional
from urllib.parse import unquote

import httpx

from backend.app.providers.falkordb_provider import _compute_searchable_text
from backend.app.services import playground_samples
from backend.common.models.search import NodeRef, SearchQuery, SearchScope
from backend.graph.adapters.stub_deep_search import StubDeepSearchProvider
from backend.tests.test_ai_agent import DS, VIEW, WS, FakePlatform

_TOP_LEVEL = ("urn", "entityType", "displayName", "description", "tags")


def node(urn: str, type_: str, name: str, description: Optional[str] = None, *,
         tags: tuple = (), **props: Any) -> dict:
    """A node as the platform's node API answers it."""
    return {"urn": urn, "entityType": type_, "displayName": name, "description": description,
            "properties": props, "tags": list(tags)}


def rel(kind: str, name: str, description: str = "", *, any_source: bool = False) -> dict:
    """A relationship type: ``kind`` is containment, lineage or other.
    ``any_source`` lists no source types, as a layer does for a link any type may make."""
    return {"kind": kind, "name": name, "description": description, "any_source": any_source}


@dataclass
class Graph:
    key: str
    semantic_layer: str
    view: dict
    #: type id → (name, plural, description)
    types: dict
    #: relationship id → :func:`rel`
    relationships: dict
    nodes: list
    #: (source urn, relationship id, target urn, edge properties)
    edges: list
    by_urn: dict = field(init=False)

    def __post_init__(self) -> None:
        self.by_urn = {n["urn"]: n for n in self.nodes}

    def urn(self, name: str) -> str:
        """The urn of the one node called *name*."""
        found = [n["urn"] for n in self.nodes if n["displayName"] == name]
        assert len(found) == 1, (name, found)
        return found[0]

    def of_kind(self, kind: str) -> set:
        return {r for r, d in self.relationships.items() if d["kind"] == kind}


#: The platform's answer when a shared view's reader searches along relationships.
SHARED_LINK_RELATIONSHIPS = "This link can't follow lineage or relationships: they lead outside its view."


def follows_relationships(predicate: dict) -> bool:
    """Whether a condition walks the graph's edges, as the platform reads it."""
    if predicate.get("kind") in ("path", "withinHops", "related", "edges"):
        return True
    return predicate.get("kind") == "group" and any(follows_relationships(c) for c in predicate.get("children") or [])


class GraphPlatform(FakePlatform):
    """:class:`FakePlatform`, with the graph reads answered from *graph*.
    *shared*: the reader was granted the view alone, so searches may not
    follow relationships (the platform refuses them, as it does a share link).
    *unlisted*: types a search never returns, though conditions still see them,
    as the platform does for types outside the view's hierarchy."""

    def __init__(self, graph: Graph, *, shared: bool = False, unlisted: tuple = ()) -> None:
        super().__init__()
        self.graph = graph
        self.shared = shared
        self.unlisted = set(unlisted)
        contains, lineage = graph.of_kind("containment"), graph.of_kind("lineage")
        self.edges = [{"source": s, "type": t, "target": d, **(p or {})} for s, t, d, p in graph.edges]
        self.stub = StubDeepSearchProvider(
            nodes=[self._flat(n) for n in graph.nodes], edges=self.edges,
            containment_edge_types=sorted(contains), lineage_edge_types=sorted(lineage))
        self.parent = {e["target"]: e["source"] for e in self.edges if e["type"] in contains}
        self.lineage = [e for e in self.edges if e["type"] in lineage]

    @staticmethod
    def _flat(n: dict) -> dict:
        """A node as the in-memory evaluator reads it: its properties at the top,
        and the text a search of ``any`` reads, built as the platform builds it."""
        return {**n["properties"], **{k: n[k] for k in _TOP_LEVEL if n.get(k) is not None},
                "searchableText": _compute_searchable_text(n["displayName"], None, n.get("description"),
                                                           n["properties"], tags=n["tags"])}

    def _chain(self, urn: str) -> list[str]:
        out, at = [], urn
        while at in self.parent and len(out) < 20:
            at = self.parent[at]
            out.append(at)
        return out

    def _ref(self, urn: str) -> dict:
        n = self.graph.by_urn[urn]
        return {"urn": urn, "displayName": n["displayName"], "entityType": n["entityType"]}

    def _scope(self, scope: dict) -> SearchScope:
        return SearchScope.model_validate({"viewId": scope.get("viewId") or VIEW,
                                           "scopeMode": scope.get("scopeMode") or "view"})

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content) if request.content else None
        g = self.graph
        graph_path = path.removeprefix(f"/api/v1/{WS}/graph")
        if path == f"/api/v1/views/{VIEW}":
            self.calls.append((request.method, path, body))
            return httpx.Response(200, json={
                "id": VIEW, "workspaceId": WS, "dataSourceId": DS, "workspaceName": "Data",
                "dataSourceName": g.view.get("dataSource", g.semantic_layer), "layoutType": "reference",
                "name": g.view["name"], "description": g.view.get("description"),
                "config": {"layout": {"type": "reference", "referenceLayout": {"layers": [
                    {"id": f"l{i}", "name": name, "order": i, "entityTypes": types}
                    for i, (name, types) in enumerate(g.view.get("layers") or [])]}}}})
        if path == "/api/v1/admin/ontologies/onto_1":
            return httpx.Response(200, json={"id": "onto_1", "name": g.semantic_layer})
        if graph_path == path:
            return super().__call__(request)
        self.calls.append((request.method, path, body))
        if graph_path == "/metadata/schema":
            return httpx.Response(200, json={"data": self._schema()})
        if graph_path == "/introspection":
            types = Counter(n["entityType"] for n in g.nodes)
            edges = Counter(e["type"] for e in self.edges)
            return httpx.Response(200, json={"data": {
                "totalNodes": len(g.nodes), "totalEdges": len(self.edges),
                "entityTypeStats": [{"id": t, "name": t, "count": c} for t, c in types.items()],
                "edgeTypeStats": [{"id": t, "name": t, "count": c} for t, c in edges.items()],
            }, "meta": {"status": "fresh"}})
        if graph_path == "/search/catalog":
            return httpx.Response(200, json=self._catalog())
        if graph_path == "/search/counts":
            return httpx.Response(200, json={"counts": {
                item["id"]: {"count": None, "status": "complete", "error": SHARED_LINK_RELATIONSHIPS}
                if self.shared and follows_relationships(item["predicate"]) else
                {"count": self._count(item["predicate"], body["scope"]), "status": "complete"}
                for item in body["items"]}})
        if graph_path == "/search/advanced":
            if self.shared and follows_relationships(body["predicate"]):
                return httpx.Response(403, json={"detail": SHARED_LINK_RELATIONSHIPS})
            return httpx.Response(200, json=self._search(body))
        if graph_path == "/search/resolve":
            return httpx.Response(200, json=self._resolve(body))
        if graph_path.startswith("/nodes/") and graph_path.endswith("/ancestors"):
            urn = unquote(graph_path[len("/nodes/"):-len("/ancestors")])
            return httpx.Response(200, json=[g.by_urn[u] for u in self._chain(urn)])
        if graph_path.startswith("/nodes/"):
            urn = unquote(graph_path[len("/nodes/"):])
            if urn not in g.by_urn:
                return httpx.Response(404, json={"detail": "not found"})
            return httpx.Response(200, json=g.by_urn[urn])
        if graph_path == "/trace/closure":
            return httpx.Response(200, json=self._closure(body))
        return httpx.Response(404, json={"detail": {"error": "not_found", "message": path}})

    # ── reads ──────────────────────────────────────────────────────────

    def _schema(self) -> dict:
        g = self.graph
        ends: dict[str, tuple[set, set]] = {r: (set(), set()) for r in g.relationships}
        for e in self.edges:
            ends[e["type"]][0].add(g.by_urn[e["source"]]["entityType"])
            ends[e["type"]][1].add(g.by_urn[e["target"]]["entityType"])
        return {
            "entityTypes": [{"id": t, "name": name, "pluralName": plural, "description": description}
                            for t, (name, plural, description) in g.types.items()],
            "relationshipTypes": [{
                "id": r, "name": d["name"], "description": d["description"],
                "isContainment": d["kind"] == "containment", "isLineage": d["kind"] == "lineage",
                "sourceTypes": [] if d.get("any_source") else sorted(ends[r][0]),
                "targetTypes": sorted(ends[r][1]),
            } for r, d in g.relationships.items()],
            "containmentEdgeTypes": sorted(g.of_kind("containment")),
            "lineageEdgeTypes": sorted(g.of_kind("lineage")),
        }

    def _catalog(self) -> dict:
        g = self.graph
        keys: dict[str, Counter] = {}
        values: dict[str, Counter] = {}
        for n in g.nodes:
            props = {**n["properties"], **({"description": n["description"]} if n.get("description") else {})}
            for k, v in props.items():
                if v in (None, ""):
                    continue
                keys.setdefault(k, Counter())[n["entityType"]] += 1
                values.setdefault(k, Counter())[json.dumps(v)] += 1
        tags = Counter(t for n in g.nodes for t in n["tags"])
        return {
            "sessionId": "c1", "status": "complete", "entities": len(g.nodes),
            "entityTypes": [{"type": t, "count": c} for t, c in Counter(n["entityType"] for n in g.nodes).items()],
            "properties": [{"key": k, "count": sum(by.values()), "byEntityType": dict(by),
                            "kinds": {"String": sum(by.values())},
                            "values": [{"value": json.loads(v), "kind": "String", "count": c}
                                       for v, c in values[k].most_common(10)]}
                           for k, by in keys.items()],
            "tags": [{"tag": t, "count": c} for t, c in tags.items()],
        }

    def _query(self, predicate: dict, scope: dict, size: int = 50) -> SearchQuery:
        return SearchQuery.model_validate({"predicate": predicate, "scope": self._scope(scope).model_dump(
            by_alias=True, exclude_none=True), "options": {"results": "hits", "pageSize": min(size, 500)}})

    def _matches(self, predicate: dict, scope: dict) -> list[str]:
        from backend.common.predicate_eval import matches

        query = self._query(predicate, scope)
        return [n["urn"] for n in self.stub._nodes if matches(n, query.predicate, self.stub)]

    def _count(self, predicate: dict, scope: dict) -> int:
        return len(self._matches(predicate, scope))

    def _search(self, body: dict) -> dict:
        g = self.graph
        options = body.get("options") or {}
        urns = [u for u in self._matches(body["predicate"], body["scope"])
                if g.by_urn[u]["entityType"] not in self.unlisted]
        hits = [{"node": g.by_urn[u], "score": 1.0,
                 "ancestorPath": [self._ref(a) for a in reversed(self._chain(u))]}
                for u in urns[: options.get("pageSize", 50)]]
        aggregates = []
        for spec in options.get("aggregations") or []:
            if spec.get("by") == "entityType":
                counted = Counter(g.by_urn[u]["entityType"] for u in urns)
            elif spec.get("by") == "parent":
                counted = Counter(self.parent[u] for u in urns if u in self.parent)
            else:
                continue
            aggregates.append([{"ancestorUrn": k, "ancestorDisplayName": k, "ancestorEntityType": "",
                                "ancestorDepthFromScopeRoot": 0, "matchCount": c}
                               for k, c in counted.most_common(spec.get("maxBuckets"))])
        return {"totalCount": len(urns), "countStatus": "exact", "status": "complete", "hits": hits,
                "aggregates": aggregates, "elapsedMs": 1}

    def _resolve(self, body: dict) -> dict:
        """As ``deep_search_resolve_refs`` names them (its reference semantics),
        over the whole graph."""
        everything = {n["urn"] for n in self.stub._nodes}
        results = []
        for raw in body["refs"]:
            urns = sorted(self.stub._named(NodeRef.model_validate(raw), everything))
            results.append({"count": len(urns), "matches": [self.stub._entity(u, True) for u in urns[:10]]})
        return {"results": results}

    def _closure(self, body: dict) -> dict:
        """A lineage walk at the finest grain, from the entity and what is
        inside it, as ``/trace/closure`` answers one."""
        g = self.graph
        urn, direction = body["urn"], body["direction"]
        depth = body["downstreamDepth"] if direction == "downstream" else body["upstreamDepth"]
        inside = {urn} | {u for u in g.by_urn if urn in self._chain(u)}
        step: dict[str, list[dict]] = {}
        for e in self.lineage:
            a, b = (e["source"], e["target"]) if direction == "downstream" else (e["target"], e["source"])
            step.setdefault(a, []).append((b, e))
        seen, edges, queue = set(inside), [], deque((u, 0) for u in sorted(inside))
        while queue:
            at, hops = queue.popleft()
            if hops >= depth:
                continue
            for nxt, e in step.get(at, []):
                edges.append({"id": f"{e['source']}->{e['target']}", "sourceUrn": e["source"],
                              "targetUrn": e["target"], "edgeType": e["type"],
                              "properties": {k: v for k, v in e.items() if k not in ("source", "target", "type")}})
                if nxt not in seen and len(seen) < body.get("maxNodes", 1000):
                    seen.add(nxt)
                    queue.append((nxt, hops + 1))
        reached = sorted(seen - inside)
        shown = set(seen) | {a for u in seen for a in self._chain(u)}
        contains = [{"id": f"c:{u}", "sourceUrn": self.parent[u], "targetUrn": u, "edgeType": "CONTAINS"}
                    for u in sorted(shown) if u in self.parent and self.parent[u] in shown]
        return {"nodes": [g.by_urn[u] for u in sorted(shown)], "edges": edges, "containmentEdges": contains,
                "downstreamUrns": reached if direction == "downstream" else [],
                "upstreamUrns": reached if direction == "upstream" else [],
                "focus": {"urn": urn}, "effectiveLevel": 0, "truncated": False,
                "frontierDown": [], "frontierUp": []}


# ── A slice of the data-lake seed ───────────────────────────────────────

def _lake() -> Graph:
    L = "urn:li:"
    col = lambda t, c, **kw: node(f"{L}schemaField:{t}.{c}", "schemaField", c, **kw)  # noqa: E731
    nodes = [
        node(f"{L}container:crm", "container", "crm", "Customer and order records from the CRM."),
        node(f"{L}container:analytics", "container", "analytics", "Modelled tables for reporting."),
        node(f"{L}dataset:customers", "dataset", "customers", "One row per customer.", owner="crm-team"),
        node(f"{L}dataset:orders", "dataset", "orders", "One row per order.", owner="sales-eng"),
        node(f"{L}dataset:fct_orders", "dataset", "fct_orders", "Orders with revenue, one row per order.",
             tags=("certified",), owner="analytics-team"),
        node(f"{L}dataset:dim_customer", "dataset", "dim_customer", None, owner="analytics-team"),
        col("customers", "customer_id", dataType="varchar"),
        col("customers", "first_name", tags=("pii",), dataType="varchar"),
        col("orders", "order_id", dataType="varchar"),
        col("orders", "amount", description="Order value before refunds.", dataType="decimal"),
        col("orders", "refund_amount", dataType="decimal"),
        col("fct_orders", "net_revenue", description="Revenue after refunds.", dataType="decimal",
            transformLogic="amount - coalesce(refund_amount, 0)", aggregationLogic="SUM by order_date"),
        col("fct_orders", "order_count", dataType="int", aggregationLogic="count(distinct order_id)"),
        col("fct_orders", "customer_id", dataType="varchar"),
        col("dim_customer", "full_name", dataType="varchar", transformLogic="concat(first_name, ' ', last_name)"),
        node(f"{L}dataJob:dbt_fct_orders", "dataJob", "dbt_fct_orders", "Builds fct_orders each night.",
             schedule="0 2 * * *", sla_minutes=60, materialization="table"),
        node(f"{L}dataJob:dbt_dim_customer", "dataJob", "dbt_dim_customer", None, schedule="0 4 * * *"),
        node(f"{L}dataJob:test_not_null_net_revenue", "dataJob", "not_null_fct_orders_net_revenue",
             "net_revenue is never empty.", test_type="not_null", severity="error"),
        node(f"{L}dashboard:revenue", "dashboard", "Revenue & Orders Dashboard",
             "Daily revenue and orders for finance.", tags=("certified",), owner="finance-bi"),
        node(f"{L}report:weekly_finance", "report", "Weekly finance report", "Revenue for the leadership team.",
             schedule="weekly", distribution="finance leadership"),
        node(f"{L}glossaryTerm:net_revenue", "glossaryTerm", "Net Revenue",
             "Sales after discounts and refunds, recognised on the order date."),
        node(f"{L}glossaryTerm:customer", "glossaryTerm", "Customer", "A person or company that has ordered."),
        node(f"{L}domain:finance", "domain", "Finance", "Money in and out."),
    ]
    u = lambda kind, name: f"{L}{kind}:{name}"  # noqa: E731
    c = lambda t, n: f"{L}schemaField:{t}.{n}"  # noqa: E731
    edges = [
        (u("container", "crm"), "CONTAINS", u("dataset", "customers"), None),
        (u("container", "crm"), "CONTAINS", u("dataset", "orders"), None),
        (u("container", "analytics"), "CONTAINS", u("dataset", "fct_orders"), None),
        (u("container", "analytics"), "CONTAINS", u("dataset", "dim_customer"), None),
        *[(u("dataset", t), "CONTAINS", c(t, n), None) for t, n in (
            ("customers", "customer_id"), ("customers", "first_name"), ("orders", "order_id"),
            ("orders", "amount"), ("orders", "refund_amount"), ("fct_orders", "net_revenue"),
            ("fct_orders", "order_count"), ("fct_orders", "customer_id"), ("dim_customer", "full_name"))],
        (c("orders", "amount"), "CONSUMES", u("dataJob", "dbt_fct_orders"), None),
        (c("orders", "refund_amount"), "CONSUMES", u("dataJob", "dbt_fct_orders"), None),
        (c("orders", "order_id"), "CONSUMES", u("dataJob", "dbt_fct_orders"), None),
        (u("dataJob", "dbt_fct_orders"), "TRANSFORMS", c("fct_orders", "net_revenue"),
         {"transform_expression": "amount - refund_amount"}),
        (u("dataJob", "dbt_fct_orders"), "TRANSFORMS", c("fct_orders", "order_count"), None),
        (c("customers", "first_name"), "CONSUMES", u("dataJob", "dbt_dim_customer"), None),
        (u("dataJob", "dbt_dim_customer"), "TRANSFORMS", c("dim_customer", "full_name"), None),
        (u("dataJob", "test_not_null_net_revenue"), "CONSUMES", u("dataset", "fct_orders"), None),
        (c("fct_orders", "net_revenue"), "CONSUMES", u("dashboard", "revenue"), None),
        (c("fct_orders", "order_count"), "CONSUMES", u("dashboard", "revenue"), None),
        (c("fct_orders", "net_revenue"), "CONSUMES", u("report", "weekly_finance"), None),
        (c("fct_orders", "net_revenue"), "DEFINED_BY", u("glossaryTerm", "net_revenue"), None),
        (c("customers", "customer_id"), "DEFINED_BY", u("glossaryTerm", "customer"), None),
        (u("glossaryTerm", "net_revenue"), "BELONGS_TO", u("domain", "finance"), None),
    ]
    return Graph(
        key="data_lake", semantic_layer="Lineage core",
        view={"name": "Revenue lineage", "description": "From CRM orders to the finance dashboards.",
              "dataSource": "Data lake",
              "layers": [("Sources", ["container"]), ("Tables", ["dataset", "schemaField"]),
                         ("Jobs", ["dataJob"]), ("BI", ["dashboard", "report"])]},
        types={"container": ("Schema", "Schemas", "A schema."), "dataset": ("Dataset", "Datasets", "A table."),
               "schemaField": ("Column", "Columns", "A column."), "dataJob": ("Job", "Jobs", "A job."),
               "dashboard": ("Dashboard", "Dashboards", ""), "report": ("Report", "Reports", ""),
               "glossaryTerm": ("Glossary term", "Glossary terms", "A business term."),
               "domain": ("Domain", "Domains", "A business domain.")},
        relationships={
            "CONTAINS": rel("containment", "Contains"),
            "TRANSFORMS": rel("lineage", "Transforms", "One column computed from another"),
            "CONSUMES": rel("lineage", "Consumes"),
            "DEFINED_BY": rel("other", "Defined by", "A column's business definition"),
            "BELONGS_TO": rel("other", "Belongs to", "A term's domain"),
        },
        nodes=nodes, edges=edges)


# ── The Playground's retail pipeline, as it ships ───────────────────────

def _sample(sample_id: str) -> Graph:
    sample = playground_samples.get(sample_id)
    nodes, edges = [], []
    for row in playground_samples.rows(sample):
        if row["kind"] == "node":
            nodes.append(node(row["urn"], row["entityType"], row["displayName"], row["description"],
                              tags=tuple(row["tags"]), **row["properties"]))
        else:
            edges.append((row["source"], row["edgeType"], row["target"], None))
    return Graph(
        key=sample_id, semantic_layer=sample.title,
        view={"name": sample.view_name, "description": sample.description, "dataSource": sample.title},
        types={t: (e.name, e.plural, e.description) for t, e in sample.entity_types.items()},
        relationships={r: rel("containment" if d.containment else "lineage", d.name, d.description)
                       for r, d in sample.relationship_types.items()},
        nodes=nodes, edges=edges)


# ── An order-to-cash process map ────────────────────────────────────────

def _order_to_cash() -> Graph:
    P = "urn:process:o2c:"
    step = lambda key, name, description, **kw: node(P + key, "processStep", name, description, **kw)  # noqa: E731
    nodes = [
        node(P + "o2c", "process", "Order to cash", "From a customer's order to the cash in the bank."),
        step("receive_order", "Receive order", "Sales enters the customer's order.", target_hours=4),
        step("credit_check", "Credit check", "Finance checks the customer can pay.",
             approval_rule="Orders above 10,000 need a finance manager's approval", target_hours=24),
        step("fulfil", "Fulfil order", "The warehouse picks, packs and ships.", target_hours=48),
        step("invoice", "Send invoice", "Billing invoices the customer on shipment.", target_hours=24),
        step("collect", "Collect payment", "The customer pays within the agreed terms.", payment_terms_days=30),
        step("apply_cash", "Apply cash", "Accounts receivable matches the payment to the invoice.",
             target_hours=24),
        node(P + "dso", "kpi", "Days sales outstanding", "How long, on average, customers take to pay.",
             tags=("board",), formula="(accounts receivable / credit sales) × days in period"),
        node(P + "role_sales", "role", "Sales operations", "Takes and enters orders."),
        node(P + "role_finance", "role", "Credit control", "Approves credit and chases payment."),
        node(P + "role_billing", "role", "Billing team", "Raises invoices."),
        node(P + "policy_credit", "policy", "Credit policy", "Who may buy on credit, and up to how much."),
        node(P + "sys_erp", "system", "SAP S/4HANA", "The ERP the steps run in."),
    ]
    edges = [
        *[(P + "o2c", "HAS_STEP", P + k, None)
          for k in ("receive_order", "credit_check", "fulfil", "invoice", "collect", "apply_cash")],
        (P + "receive_order", "NEXT", P + "credit_check", None),
        (P + "credit_check", "NEXT", P + "fulfil", {"condition": "credit approved"}),
        (P + "fulfil", "NEXT", P + "invoice", None),
        (P + "invoice", "NEXT", P + "collect", None),
        (P + "collect", "NEXT", P + "apply_cash", None),
        (P + "apply_cash", "MEASURED_IN", P + "dso", None),
        (P + "invoice", "MEASURED_IN", P + "dso", None),
        (P + "receive_order", "PERFORMED_BY", P + "role_sales", None),
        (P + "credit_check", "PERFORMED_BY", P + "role_finance", None),
        (P + "collect", "PERFORMED_BY", P + "role_finance", None),
        (P + "invoice", "PERFORMED_BY", P + "role_billing", None),
        (P + "credit_check", "GOVERNED_BY", P + "policy_credit", None),
        (P + "invoice", "RUNS_IN", P + "sys_erp", None),
        (P + "apply_cash", "RUNS_IN", P + "sys_erp", None),
    ]
    return Graph(
        key="order_to_cash", semantic_layer="Business processes",
        view={"name": "Order to cash", "description": "How an order becomes cash.", "dataSource": "Process maps"},
        types={"process": ("Process", "Processes", "An end-to-end business process."),
               "processStep": ("Step", "Steps", "One step of a process."),
               "kpi": ("KPI", "KPIs", "A measure the business watches."),
               "role": ("Role", "Roles", "Who does the work."),
               "policy": ("Policy", "Policies", "A rule the business follows."),
               "system": ("System", "Systems", "Software a step runs in.")},
        relationships={
            "HAS_STEP": rel("containment", "Has step"),
            "NEXT": rel("lineage", "Next", "Hands off to the next step"),
            "MEASURED_IN": rel("lineage", "Measured in", "A step's outcome feeds a KPI"),
            "PERFORMED_BY": rel("other", "Performed by", "Who carries out the step"),
            "GOVERNED_BY": rel("other", "Governed by", "The policy a step follows"),
            "RUNS_IN": rel("other", "Runs in", "The system a step uses"),
        },
        nodes=nodes, edges=edges)


DATA_LAKE = _lake()
RETAIL = _sample("retail-pipeline")
ORDER_TO_CASH = _order_to_cash()
GRAPHS = {g.key: g for g in (DATA_LAKE, RETAIL, ORDER_TO_CASH)}
