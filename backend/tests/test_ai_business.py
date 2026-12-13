"""The questions a business person asks — what am I looking at, can I trust
it, how is it calculated, where do I find it — answered on three kinds of
graph by the same code: a data lake, the Playground's retail pipeline, and an
order-to-cash process map (``ai_graph_fake``). Each answer reads what a part
of the graph *does* (defines, owns, checks, times, calculates), never what a
type is called, and says what is not recorded.
"""
from __future__ import annotations

import json

import httpx
import pytest

from backend.ai_service.agent import roles
from backend.tests.ai_graph_fake import DATA_LAKE, ORDER_TO_CASH, RETAIL, Graph, GraphPlatform, node, rel
from backend.tests.test_ai_agent import CONTEXT, VIEW, chat, context_card, data_tool, of, world  # noqa: F401 — world is a fixture


async def ask(world, graph: Graph, *calls, headers: dict | None = None) -> list:
    world.platform = GraphPlatform(graph)
    world.app.state.platform_transport = httpx.MockTransport(world.platform)
    world.model = world.script([[call] for call in calls] + ["Done."])
    return await chat(world.app, {"message": "a question", "persona": "data", "context": CONTEXT},
                      headers=headers)


def card(events: list, kind: str) -> dict:
    return next(b["data"] for b in of(events, "block") if b["type"] == kind)


def signals(profile: dict) -> dict:
    return {s["key"]: s["state"] for s in profile["signals"]}


def names(items) -> list:
    return [(i.get("entity") or i)["name"] for i in items]


# ── Roles: the same parts under any name ───────────────────────────────

@pytest.mark.parametrize("relationship,role", [
    ({"id": "DEFINED_BY", "name": "Defined by", "to": ["glossaryTerm"]}, "meaning"),
    # Its own name wins over the types it joins: a glossary term's domain is belonging, not meaning.
    ({"id": "BELONGS_TO", "name": "Belongs to", "from": ["glossaryTerm"], "to": ["domain"]}, "belongs_to"),
    ({"id": "GOVERNED_BY", "name": "Governed by", "to": ["policy"]}, "meaning"),
    ({"id": "PERFORMED_BY", "name": "Performed by", "to": ["role"]}, "owned_by"),
    ({"id": "RUNS_IN", "name": "Runs in", "description": "The system a step uses"}, "uses"),
    ({"id": "VALIDATED_BY", "name": "Validated by"}, "checked_by"),
    ({"id": "TAGGED_WITH", "name": "Tagged with"}, "classified_as"),
    ({"id": "RELATES_TO", "name": "Relates to"}, "linked"),
])
def test_a_link_is_read_by_what_it_does(relationship, role):
    assert roles.link_role(relationship) == role


@pytest.mark.parametrize("key,role", [
    ("transformLogic", "logic"), ("formula", "logic"), ("approval_rule", "logic"),
    ("sla_minutes", "timebound"), ("target_hours", "timebound"), ("payment_terms_days", "timebound"),
    ("schedule", "schedule"), ("test_type", "check"), ("owner", "owner"), ("team", "owner"),
    ("distribution", "audience"), ("lastSyncedAt", "synced"), ("platform", None), ("retry_count", None),
])
def test_a_property_is_read_by_what_it_records(key, role):
    assert roles.property_role(key) == role


# ── What am I looking at? ──────────────────────────────────────────────

async def test_the_retail_overview_follows_its_pipeline(world):
    overview = card(await ask(world, RETAIL, ("explain_view", {})), "overview")
    assert [[t["label"] for t in s["types"]] for s in overview["stages"]] == [
        ["Source systems"], ["Ingestion jobs"], ["Warehouse tables"], ["Transformations"], ["Dashboards"]]
    assert overview["ends"]["total"] == 6 and {i["type"] for i in overview["ends"]["items"]} == {"dashboard"}
    assert overview["starts"]["total"] == 6
    assert overview["busiest"][0]["name"] == "stg_orders"
    owned = next(c for c in overview["coverage"] if c["key"] == "owned")
    assert (owned["count"], owned["of"]) == (60, 60)
    assert "Nothing here records quality checks." in overview["gaps"]
    assert "Nothing here records how values are calculated." in overview["gaps"]


async def test_the_process_overview_reads_roles_policies_and_systems(world):
    overview = card(await ask(world, ORDER_TO_CASH, ("explain_view", {})), "overview")
    assert [[t["label"] for t in s["types"]] for s in overview["stages"]] == [["Steps"], ["KPIs"]]
    assert names(overview["starts"]["items"]) == ["Receive order"]
    assert names(overview["ends"]["items"]) == ["Days sales outstanding"]
    assert {(d["role"], d["relationship"]) for d in overview["describes"]} == {
        ("owned_by", "Performed by"), ("meaning", "Governed by"), ("uses", "Runs in")}
    assert overview["records"] == {"owners": True, "checks": False, "logic": True, "timing": True, "meaning": True}


async def test_a_check_pointing_at_a_table_does_not_make_it_an_end(world):
    """dbt's tests point at the table they test: the table is not where flow ends."""
    overview = card(await ask(world, DATA_LAKE, ("explain_view", {})), "overview")
    ends = names(overview["ends"]["items"])
    assert {"Revenue & Orders Dashboard", "Weekly finance report"} <= set(ends) and "fct_orders" not in ends
    assert "not_null_fct_orders_net_revenue" not in names(overview["starts"]["items"])
    # Columns and jobs feed each other; the flow is read from where it begins.
    assert [t["label"] for t in overview["stages"][0]["types"]] == ["Columns"]
    checked = next(c for c in overview["coverage"] if c["key"] == "checked")
    assert checked["count"] == 1 and checked["note"] == "1 checks"


async def test_an_overview_is_read_once_for_a_while(world):
    await ask(world, RETAIL, ("explain_view", {}))
    counted = [c for c in world.platform.calls if c[1].endswith("/search/counts")]
    world.script([[("explain_view", {})], "Done."])
    events = await chat(world.app, {"message": "again", "persona": "data", "context": CONTEXT})
    assert card(events, "overview")["ends"]["total"] == 6
    assert [c for c in world.platform.calls if c[1].endswith("/search/counts")] == counted


async def test_a_graph_without_flow_falls_back_to_its_hierarchy_and_says_so(world):
    glossary = Graph(
        key="glossary", semantic_layer="Glossary", view={"name": "Business glossary"},
        types={"domain": ("Domain", "Domains", ""), "glossaryTerm": ("Term", "Terms", "")},
        relationships={"HAS_TERM": rel("containment", "Has term"), "SEE_ALSO": rel("other", "See also")},
        nodes=[node("urn:d", "domain", "Finance"), node("urn:t1", "glossaryTerm", "Net Revenue", "After refunds."),
               node("urn:t2", "glossaryTerm", "Gross Revenue")],
        edges=[("urn:d", "HAS_TERM", "urn:t1", None), ("urn:d", "HAS_TERM", "urn:t2", None),
               ("urn:t1", "SEE_ALSO", "urn:t2", None)])
    events = await ask(world, glossary, ("explain_view", {}), ("explain_derivation", {"name": "Net Revenue"}))
    overview = card(events, "overview")
    assert overview["stages"] == [] and overview["starts"] is None
    assert any("flow" in gap for gap in overview["gaps"])
    failed = json.loads(world.model.requests[2]["messages"][-1]["content"])
    assert "recorded as flow" in failed["error"]


# ── Tell me about X / can I trust X? ───────────────────────────────────

async def test_a_profile_says_where_a_definition_attaches(world):
    table = card(await ask(world, DATA_LAKE, ("profile_entity", {"name": "fct_orders"})), "profile")
    assert [(m["entity"]["name"], m["via"]) for m in table["meaning"]] == [("Net Revenue", "inside")]
    assert signals(table)["defined"] == "partly"
    column = card(await ask(world, DATA_LAKE, ("profile_entity", {"name": "fct_orders/net_revenue"})), "profile")
    assert signals(column)["defined"] == "yes"
    # Its owner is recorded on the table it sits in.
    assert column["owners"][0] == {"owner": "analytics-team", "property": "owner", "on": "fct_orders"}


async def test_a_term_is_profiled_as_a_definition_without_walking_lineage(world):
    term = card(await ask(world, DATA_LAKE, ("profile_entity", {"name": "Net Revenue"})), "profile")
    assert names(term["referencedBy"]) == ["net_revenue"] and term["meaning"] == []
    assert names(term["belongsTo"]) == ["Finance"]
    assert set(signals(term)) == {"documented", "owned"}       # no "undefined", no flow, no schedule
    assert not [c for c in world.platform.calls if c[1].endswith("/trace/closure")]


async def test_checks_are_found_on_it_and_on_what_feeds_it(world):
    table = card(await ask(world, DATA_LAKE, ("profile_entity", {"name": "fct_orders"})), "profile")
    assert [(c["entity"]["name"], c["detail"]) for c in table["checks"]["onIt"]] == [
        ("not_null_fct_orders_net_revenue", "not_null · error")]
    assert signals(table)["checked"] == "yes"
    # The dashboard reads columns of the tested table: the check is on what feeds it.
    dashboard = card(await ask(world, DATA_LAKE, ("profile_entity", {"name": "Revenue & Orders Dashboard"})),
                     "profile")
    assert dashboard["checks"]["onIt"] == [] and dashboard["checks"]["upstream"] == 1
    assert signals(dashboard)["checked"] == "partly"
    assert {"certified": "yes", "owned": "yes", "timed": "yes", "flow": "yes"}.items() <= signals(dashboard).items()
    assert names(dashboard["upstream"]["items"])[:2] == ["amount", "order_id"]
    timing = dashboard["timing"][0]
    assert (timing["entity"]["name"], timing["human"]) == ("dbt_fct_orders", "daily at 02:00 UTC")


async def test_a_process_step_is_profiled_by_its_role_policy_and_targets(world):
    step = card(await ask(world, ORDER_TO_CASH, ("profile_entity", {"name": "Credit check"})), "profile")
    assert step["owners"] == [{"owner": "Credit control", "property": None, "relationship": "Performed by",
                               "on": None}]
    assert names(step["meaning"]) == ["Credit policy"]
    assert {(f["key"], f["role"]) for f in step["facts"]} == {("approval_rule", "logic")}
    assert step["timing"][0]["key"] == "target_hours" and step["timing"][0]["value"] == "24"
    assert names(step["downstream"]["items"]) == ["Days sales outstanding"]
    assert "checked" not in signals(step)       # this graph records no checks: not a "no"


async def test_an_ambiguous_name_is_asked_about(world):
    events = await ask(world, DATA_LAKE, ("profile_entity", {"name": "customer_id"}))
    assert of(events, "clarify") and not [b for b in of(events, "block") if b["type"] == "profile"]


async def test_profile_walks_are_bounded(world):
    await ask(world, RETAIL, ("profile_entity", {"name": "fct_orders"}))
    walks = [c[2] for c in world.platform.calls if c[1].endswith("/trace/closure")]
    assert {w["direction"] for w in walks} == {"upstream", "downstream"}
    assert all(w["maxNodes"] == 500 and max(w["upstreamDepth"], w["downstreamDepth"]) == 6 for w in walks)


# ── How is X calculated? ───────────────────────────────────────────────

async def test_a_calculation_leads_with_the_inputs_its_logic_names(world):
    derivation = card(await ask(world, DATA_LAKE, ("explain_derivation", {"name": "net_revenue"})), "derivation")
    assert derivation["hasLogic"] and derivation["shownOn"] is None
    assert {f["key"] for f in derivation["formula"]} == {"transformLogic", "aggregationLogic"}
    assert names(derivation["sources"])[:2] == ["amount", "refund_amount"]
    last = derivation["paths"][0]["steps"][-1]
    assert last["via"] == {"type": "TRANSFORMS", "detail": "amount - refund_amount"}
    assert names(derivation["definition"]) == ["Net Revenue"]


async def test_a_measure_with_no_flow_is_followed_through_what_shows_it(world):
    derivation = card(await ask(world, RETAIL, ("explain_derivation", {"name": "Revenue"})), "derivation")
    assert derivation["shownOn"]["name"] == "Executive sales overview" and derivation["hasLogic"] is False
    assert {"Shopify store", "Square POS"} <= set(names(derivation["sources"]))
    assert any("No calculation is recorded" in n for n in derivation["notes"])


async def test_a_kpi_formula_is_its_calculation(world):
    derivation = card(await ask(world, ORDER_TO_CASH, ("explain_derivation", {"name": "Days sales outstanding"})),
                      "derivation")
    assert derivation["formula"] == [{"key": "formula", "value": "(accounts receivable / credit sales) × days in period"}]
    steps = derivation["paths"][0]["steps"]
    assert steps[0]["entity"]["name"] == "Receive order"
    assert any(l["key"] == "approval_rule" for s in steps for l in s.get("logic") or [])


# ── Where do I find X? ─────────────────────────────────────────────────

async def test_find_puts_what_people_use_first_and_says_why(world):
    results = card(await ask(world, DATA_LAKE, ("find_assets", {"what": "revenue", "synonyms": ["sales"]})),
                   "results")
    by_name = {i["name"]: i for i in results["items"]}
    assert [i["name"] for i in results["items"] if i["group"] == "ready"] == [
        "Revenue & Orders Dashboard", "Weekly finance report"]
    assert by_name["Revenue & Orders Dashboard"]["certified"] is True
    assert by_name["Weekly finance report"]["why"] == "Description mentions “revenue”"
    assert by_name["Finance"]["why"] == "Linked to something named like “revenue”"
    assert by_name["orders"]["why"] == "Its owner mentions “sales”"
    assert results["items"][-1]["name"] == "not_null_fct_orders_net_revenue"     # a check comes last
    assert results["groups"][0] == {"key": "ready", "label": "Ready to use", "count": 2}
    assert results["terms"] == ["revenue", "sales"]


async def test_a_measure_inside_a_dashboard_is_ready_to_use(world):
    results = card(await ask(world, RETAIL, ("find_assets", {"what": "gross margin"})), "results")
    assert results["items"][0]["name"] == "Gross margin %" and results["items"][0]["group"] == "ready"


async def test_a_view_only_reader_is_searched_and_profiled_inside_the_view(world):
    await ask(world, RETAIL, ("find_assets", {"what": "revenue"}), ("profile_entity", {"name": "fct_orders"}),
              headers={"X-AI-Reach": "view"})
    scopes = {c[2]["scope"]["scopeMode"] for c in world.platform.calls
              if c[1].endswith(("/search/advanced", "/search/counts"))}
    assert scopes == {"view"}


async def test_the_context_card_says_what_the_graph_records(world):
    # The panel offers "Can I trust …?" only where something records owners or checks.
    for graph, expected in ((DATA_LAKE, {"owners": True, "checks": True, "logic": True}),
                            (ORDER_TO_CASH, {"owners": True, "logic": True})):
        world.platform = GraphPlatform(graph)
        world.app.state.platform_transport = httpx.MockTransport(world.platform)
        response = await context_card(world.app, viewId=VIEW)
        assert response.status_code == 200, response.text
        records = response.json()["records"]
        assert {k: records[k] for k in expected} == expected, (graph.key, records)


# ── For other teams' agents ────────────────────────────────────────────

async def test_the_data_mcp_answers_business_questions_with_the_cards(world):
    world.platform = GraphPlatform(ORDER_TO_CASH)
    world.app.state.platform_transport = httpx.MockTransport(world.platform)
    world.script([])
    overview = (await data_tool(world.app, "explain_view", {"viewId": VIEW}))["structuredContent"]
    assert names(overview["ends"]["items"]) == ["Days sales outstanding"]
    profile = (await data_tool(world.app, "profile_entity", {"viewId": VIEW, "name": "Credit check"}))
    assert profile["structuredContent"]["owners"][0]["owner"] == "Credit control"
    found = (await data_tool(world.app, "find_assets", {"viewId": VIEW, "what": "payment"}))["structuredContent"]
    assert found["items"][0]["why"].startswith("Name matches")
