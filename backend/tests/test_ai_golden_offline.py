"""The golden questions, offline: every case in ``ai_service/evals/golden_data_lake.json``
runs through the real agent loop, its tools and the eval's own judge, with a
scripted model making the calls a good model would and a fake platform shaped
like the data-lake seed.

This does not measure a model — ``python -m backend.ai_service.evals`` against a
live service does that. It catches the pipeline drifting from what the golden
questions expect: a tool renamed or reshaped, a card that stops being emitted,
an impact report that loses its consumers or paths, the judge and the cards
disagreeing. A new golden case needs a script here, or this fails.
"""
from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import unquote

import httpx
import pytest

from backend.ai_service.evals.__main__ import DEFAULT_CASES, judge
from backend.tests.test_ai_agent import (  # noqa: F401 — world is a fixture
    COL, COL2, CONTEXT, DASH, DIM, JOB, NODES, SCHEMA_URN, TABLE, FakePlatform, chat, node, world,
)

CASES = json.loads(Path(DEFAULT_CASES).read_text())["cases"]

# The data-lake seed's names (backend/scripts/seed_data_lake.py), around the
# customers → dim_customer → dashboard chain the other agent tests use.
ORDERS = "urn:li:dataset:orders"
ORDERS_JOB = "urn:li:dataJob:dbt_fct_orders"
FCT = "urn:li:dataset:fct_orders"
REVENUE = "urn:li:dashboard:revenue_orders"
RPT = "urn:li:dataset:rpt_customer_360"

LAKE = {
    **NODES,
    DASH: node(DASH, "Customer 360 Dashboard", "dashboard", owner="bi-team"),
    ORDERS: node(ORDERS, "orders", "dataset", owner="sales-eng"),
    ORDERS_JOB: node(ORDERS_JOB, "dbt_fct_orders", "dataJob", schedule_interval="0 2 * * *"),
    FCT: node(FCT, "fct_orders", "dataset", owner="analytics-team"),
    REVENUE: node(REVENUE, "Revenue & Orders Dashboard", "dashboard", owner="finance-bi"),
    RPT: node(RPT, "rpt_customer_360", "dataset", owner="analytics-team"),
}


def _edge(i: int, source: str, target: str, type_: str = "TRANSFORMS") -> dict:
    return {"id": f"e{i}", "sourceUrn": source, "targetUrn": target, "edgeType": type_}


# (urn, direction) → the lineage the platform returns.
WALKS = {
    (COL, "downstream"): [_edge(1, COL, JOB, "CONSUMES"), _edge(2, JOB, COL2), _edge(3, COL2, DASH, "CONSUMES")],
    (ORDERS, "downstream"): [_edge(4, ORDERS, ORDERS_JOB, "CONSUMES"), _edge(5, ORDERS_JOB, FCT),
                             _edge(6, FCT, REVENUE, "CONSUMES")],
    (RPT, "upstream"): [_edge(7, TABLE, JOB, "CONSUMES"), _edge(8, JOB, DIM), _edge(9, DIM, RPT)],
}
NAMES = {"first_name": COL, "orders": ORDERS, "rpt_customer_360": RPT}


class LakePlatform(FakePlatform):
    """FakePlatform, answering lineage, lookups and view search for the golden names."""

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/graph/trace/closure"):
            body = json.loads(request.content)
            self.calls.append((request.method, path, body))
            urn, direction = body["urn"], body["direction"]
            edges = WALKS.get((urn, direction), [])
            reached = [e["targetUrn"] if direction == "downstream" else e["sourceUrn"] for e in edges]
            return httpx.Response(200, json={
                "nodes": [LAKE[u] for u in {urn, *reached}],
                "edges": edges, "containmentEdges": [],
                "downstreamUrns": reached if direction == "downstream" else [],
                "upstreamUrns": reached if direction == "upstream" else [],
                "focus": {"urn": urn}, "effectiveLevel": 0, "truncated": False,
                "frontierDown": [], "frontierUp": [],
            })
        if path.endswith("/graph/search/resolve"):
            body = json.loads(request.content)
            results = []
            for ref in body["refs"]:
                urn = NAMES.get(([p for p in ref.get("path", []) if p != "**"] or [""])[-1])
                results.append({"count": 1, "matches": [{
                    "urn": urn, "displayName": LAKE[urn]["displayName"], "entityType": LAKE[urn]["entityType"],
                    "ancestorPath": [{"urn": SCHEMA_URN, "displayName": "crm", "entityType": "container"}],
                }]} if urn else {"count": 0, "matches": []})
            return httpx.Response(200, json={"results": results})
        if "/graph/nodes/" in path and path.endswith("/ancestors"):
            urn = unquote(path.split("/nodes/", 1)[1].rsplit("/ancestors", 1)[0])
            chain = [LAKE[TABLE], LAKE[SCHEMA_URN]] if urn == COL else [LAKE[SCHEMA_URN]]
            return httpx.Response(200, json=chain)
        if "/graph/nodes/" in path:
            return httpx.Response(200, json=LAKE[unquote(path.split("/nodes/", 1)[1])])
        if path == "/api/v1/views/" and "customer" in request.url.params.get("search", ""):
            return httpx.Response(200, json={"items": [{
                "id": "view_c360", "name": "Customer 360", "description": "Customer data from CRM to BI",
                "workspaceName": "Data", "dataSourceName": "Data lake"}], "hasMore": False})
        return super().__call__(request)


DASHBOARD_FEEDERS = {"kind": "group", "op": "and", "children": [
    {"kind": "entityType", "op": "in", "values": ["dataset"]},
    {"kind": "related", "axis": "downstream", "maxHops": 3,
     "where": {"kind": "entityType", "op": "in", "values": ["dashboard"]}}]}

# What a good model does for each golden question: its tool calls, then its words.
SCRIPTS = {
    "impact-column-drop": [
        [("analyze_impact", {"name": "customers/first_name", "change": "drop"})],
        "Dropping first_name breaks the Customer 360 Dashboard, through dbt_dim_customer.",
    ],
    "downstream-consumers": [
        [("trace_lineage", {"name": "orders", "direction": "downstream"})],
        "orders feeds fct_orders and the Revenue & Orders Dashboard.",
    ],
    "provenance": [
        [("trace_lineage", {"name": "rpt_customer_360", "direction": "upstream"})],
        "rpt_customer_360 is built from dim_customer, which dbt_dim_customer makes from customers.",
    ],
    "pii-asks-or-confirms": [
        [("resolve_concept", {"concept": "PII", "appliesTo": "schemaField"})],
    ],
    "pii-tables-updated": [
        [("resolve_concept", {"concept": "PII", "appliesTo": "dataset"})],
    ],
    "views-by-topic": [
        [("find_views", {"query": "customers", "synonyms": ["customer", "client"]})],
        "Yes — Customer 360.",
    ],
    "write-a-search": [
        [("show_query", {"predicate": DASHBOARD_FEEDERS,
                         "explanation": "Datasets with a dashboard up to three steps downstream."})],
        "Here is the search; open it in Advanced Search to run it.",
    ],
    "help-share": [
        [("search_docs", {"query": "share a view with a colleague"})],
        "Open Share in the view's header and add them [1].",
    ],
    "help-unknown": [
        [("search_docs", {"query": "flux capacitor"})],
        "The docs do not cover a flux capacitor, so I can't say how to configure one.",
    ],
}


def test_every_golden_case_has_a_script():
    assert {c["id"] for c in CASES} == set(SCRIPTS)


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
async def test_a_golden_case_passes_the_judge(world, case):
    world.platform = LakePlatform()
    world.app.state.platform_transport = httpx.MockTransport(world.platform)
    world.script(SCRIPTS[case["id"]])
    # As the eval runs it: the data persona, in a view over the seed.
    persona = case.get("persona", "data")
    events = await chat(world.app, {"message": case["question"], "persona": persona,
                                    "context": CONTEXT if persona == "data" else {}})
    assert judge(case, events) == []
