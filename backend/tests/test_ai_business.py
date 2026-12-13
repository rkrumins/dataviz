"""The questions a business person asks — what am I looking at, can I trust
it, how is it calculated, where do I find it — answered on three kinds of
graph by the same code: a data lake, the Playground's retail pipeline, and an
order-to-cash process map (``ai_graph_fake``). Each answer reads what a part
of the graph *does* (defines, owns, checks, times, calculates), never what a
type is called, and says what is not recorded.
"""
from __future__ import annotations

import dataclasses
import json

import httpx
import pytest

from backend.ai_service.agent import roles
from backend.tests.ai_graph_fake import (DATA_LAKE, NESTED, ORDER_TO_CASH, RETAIL, Graph, GraphPlatform,
                                        follows_relationships, node, rel, remember_kind)
from backend.tests.test_ai_agent import CONTEXT, VIEW, chat, context_card, data_tool, of, world  # noqa: F401 — world is a fixture


async def ask(world, graph: Graph, *calls, headers: dict | None = None, shared: bool = False,
              unlisted: tuple = (), searchable: bool = True, remember: bool = True) -> list:
    """*searchable*: entities carry the combined search text (a bulk load writes none);
    *remember*: a generic graph's kind property is already confirmed."""
    world.platform = GraphPlatform(graph, shared=shared, unlisted=unlisted, searchable=searchable)
    if remember:
        await remember_kind(graph)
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
    ("domain", "belongs_to"), ("subject_area", "belongs_to"), ("business_unit", "belongs_to"),
    ("department", "belongs_to"),
])
def test_a_property_is_read_by_what_it_records(key, role):
    assert roles.property_role(key) == role


@pytest.mark.parametrize("key,field,role", [
    # A key that says nothing: the name the semantic layer gives it does.
    ("f_poc", {"name": "Data steward", "type": "string"}, "owner"),
    ("f_org", {"name": "Business domain", "type": "string"}, "belongs_to"),
    ("f_expr", {"name": "Formula", "type": "markdown"}, "logic"),
    ("f_def", {"name": "Business definition", "type": "markdown"}, "meaning"),
    # Nor its name: the kind of value it holds.
    ("f_lead", {"name": "Lead", "type": "user"}, "owner"),
    ("f_rag", {"name": "RAG", "type": "status"}, "status"),
    # The key wins over the name, as it did before the semantic layer was read.
    ("sla_minutes", {"name": "Target", "type": "number"}, "timebound"),
    ("f_note", {"name": "Comment", "type": "string"}, "description"),
    ("f_zz", {"name": "Zone", "type": "string"}, None),
])
def test_a_property_is_read_by_its_semantic_layer_field(key, field, role):
    assert roles.property_role(key, field) == role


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
    # Columns sit with their tables, and the flow is read from where it begins.
    assert [t["label"] for t in overview["stages"][0]["types"]] == ["Columns", "Datasets"]
    checked = next(c for c in overview["coverage"] if c["key"] == "checked")
    assert checked["count"] == 1 and checked["note"] == "1 check"


def test_a_reading_relationship_is_backwards_only_when_its_readers_flow_nowhere_else():
    def flow(id_, from_, to):
        return {"id": id_, "name": id_.title(), "class": "lineage", "from": from_, "to": to}
    # As the seeded data lake has it: a dashboard "consumes" the table it reads.
    lake = {"relationshipTypes": [flow("CONSUMES", ["dataJob", "dashboard"], ["dataset"]),
                                  flow("PRODUCES", ["dataJob"], ["dataset"]),
                                  flow("TRANSFORMS", ["dataset"], ["dataset"])]}
    assert [r["id"] for r in roles.backwards_flow(lake)] == ["CONSUMES"]
    # "Consumes" pointing the way things move: a column into the job that feeds a table.
    forward = {"relationshipTypes": [flow("CONSUMES", ["schemaField"], ["dataJob", "dashboard"]),
                                     flow("TRANSFORMS", ["dataJob"], ["schemaField"])]}
    assert roles.backwards_flow(forward) == []


async def test_a_backwards_relationship_is_said_on_the_overview_and_the_context_card(world):
    shop = Graph(
        key="shop", semantic_layer="Shop", view={"name": "Shop"},
        types={"dataset": ("Table", "Tables", ""), "dashboard": ("Dashboard", "Dashboards", "")},
        relationships={"TRANSFORMS": rel("lineage", "Transforms"), "CONSUMES": rel("lineage", "Consumes")},
        nodes=[node("urn:raw", "dataset", "raw_orders"), node("urn:fct", "dataset", "fct_orders"),
               node("urn:dash", "dashboard", "Sales dashboard")],
        edges=[("urn:raw", "TRANSFORMS", "urn:fct", None), ("urn:dash", "CONSUMES", "urn:fct", None)])
    overview = card(await ask(world, shop, ("explain_view", {})), "overview")
    assert any(g.startswith("Consumes points from the reader to what it reads, so Dashboards") for g in overview["gaps"])
    brief = (await context_card(world.app, viewId=VIEW)).json()
    assert "flow_against" in {c["code"] for c in brief["caveats"]}

    # What a change reaches, and what uses an asset, say the dashboard may be missing.
    warned = "Dashboards read through Consumes, which points from the reader to what it reads, so they may be missing"
    report = card(await ask(world, shop, ("analyze_impact", {"urn": "urn:raw"})), "impact")
    assert any(n.startswith(warned) for n in report["notes"])
    profile = card(await ask(world, shop, ("profile_entity", {"urn": "urn:fct"})), "profile")
    assert any(m.startswith(warned) for m in profile["missing"])
    upstream = card(await ask(world, shop, ("trace_lineage", {"urn": "urn:fct", "direction": "upstream"})), "impact")
    assert any(n.endswith("so they may show here as sources.") for n in upstream["notes"])


async def test_a_graph_that_flows_the_right_way_has_no_such_note(world):
    report = card(await ask(world, RETAIL, ("analyze_impact", {"name": "stg_orders"})), "impact")
    assert not any("points from the reader" in n for n in report["notes"])


async def test_a_table_whose_columns_flow_on_is_not_where_flow_ends(world):
    """Flow often runs column to column: a table with no links of its own
    still feeds the next one through its columns."""
    lake = Graph(
        key="columns", semantic_layer="Lake", view={"name": "Lake"},
        types={"dataJob": ("Job", "Jobs", ""), "dataset": ("Table", "Tables", ""),
               "schemaField": ("Column", "Columns", ""), "dashboard": ("Dashboard", "Dashboards", "")},
        relationships={"CONTAINS": rel("containment", "Contains"), "PRODUCES": rel("lineage", "Produces"),
                       "TRANSFORMS": rel("lineage", "Transforms"), "FEEDS": rel("lineage", "Feeds")},
        nodes=[node("urn:job", "dataJob", "load_raw"), node("urn:raw", "dataset", "raw_orders"),
               node("urn:raw.a", "schemaField", "amount"), node("urn:mart", "dataset", "fct_orders"),
               node("urn:mart.a", "schemaField", "net_amount"), node("urn:dash", "dashboard", "Sales")],
        edges=[("urn:raw", "CONTAINS", "urn:raw.a", None), ("urn:mart", "CONTAINS", "urn:mart.a", None),
               ("urn:job", "PRODUCES", "urn:raw", None), ("urn:raw.a", "TRANSFORMS", "urn:mart.a", None),
               ("urn:mart", "FEEDS", "urn:dash", None)])
    overview = card(await ask(world, lake, ("explain_view", {})), "overview")
    assert names(overview["ends"]["items"]) == ["Sales"]
    assert overview["ends"]["total"] == 1
    assert names(overview["starts"]["items"]) == ["load_raw"]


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
    assert column["owners"][0] == {"owner": "analytics-team", "property": "owner", "on": "fct_orders", "label": "owner"}


async def test_a_term_is_profiled_as_a_definition_without_walking_lineage(world):
    term = card(await ask(world, DATA_LAKE, ("profile_entity", {"name": "Net Revenue"})), "profile")
    assert names(term["referencedBy"]) == ["net_revenue"] and term["meaning"] == []
    assert names(term["belongsTo"]) == ["Finance"]
    assert set(signals(term)) == {"documented", "owned"}       # no "undefined", no flow, no schedule
    assert not [c for c in world.platform.calls if c[1].endswith("/trace/closure")]


async def test_a_link_any_type_may_make_reads_the_right_way_round(world):
    # The lake's layer lists no source types for its glossary and domain links: any type may make them.
    links = {r: rel("other", d["name"], d["description"], any_source=True) if d["kind"] == "other" else d
             for r, d in DATA_LAKE.relationships.items()}
    lake = dataclasses.replace(DATA_LAKE, relationships=links)
    column = card(await ask(world, lake, ("profile_entity", {"name": "fct_orders/net_revenue"})), "profile")
    assert [(m["entity"]["name"], m["relationship"]) for m in column["meaning"]] == [("Net Revenue", "Defined by")]
    assert signals(column)["defined"] == "yes"
    term = card(await ask(world, lake, ("profile_entity", {"name": "Net Revenue"})), "profile")
    assert names(term["referencedBy"]) == ["net_revenue"] and term["meaning"] == []
    assert names(term["belongsTo"]) == ["Finance"]


async def test_a_definition_search_cannot_list_is_still_seen(world):
    # As on the live lake: terms sit outside the view's kinds, so search never returns one.
    column = card(await ask(world, DATA_LAKE, ("profile_entity", {"name": "fct_orders/net_revenue"}),
                            unlisted=("glossaryTerm", "domain")), "profile")
    assert column["meaning"] == []
    defined = next(s for s in column["signals"] if s["key"] == "defined")
    assert defined["state"] == "yes" and "can't list Glossary terms" in defined["evidence"]
    assert defined["evidence"] not in column["missing"]
    # One with no definition link is still "no".
    other = card(await ask(world, DATA_LAKE, ("profile_entity", {"name": "fct_orders/order_count"}),
                           unlisted=("glossaryTerm", "domain")), "profile")
    assert signals(other)["defined"] == "no"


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
    assert derivation["formula"] == [{"key": "formula", "label": "formula",
                                      "value": "(accounts receivable / credit sales) × days in period"}]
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


def nesting(p: dict) -> int:
    """How deep the platform reads a condition: a group, a relationship, and a
    text search of ``any`` (an OR of the fields it reads) each a level."""
    if p.get("kind") == "text":
        return 1 if p.get("target", "any") == "any" else 0
    inner = [*(p.get("children") or []), *([p["where"]] if p.get("where") else [])]
    deeper = max((nesting(c) for c in inner), default=0)
    return deeper + 1 if p.get("kind") in ("group", "related") else deeper


async def test_find_looks_for_each_word_on_its_own_bounded_by_type(world):
    """The platform refuses a search nested more than two deep — an OR of
    text searches of ``any`` is one (on the live lake) — and a view with no
    boundaries refuses a word on its own."""
    events = await ask(world, DATA_LAKE, ("find_assets", {"what": "revenue", "synonyms": ["sales", "income"]}))
    texts = [c[2]["predicate"] for c in world.platform.calls if c[1].endswith("/search/advanced")
             and "text" in json.dumps(c[2]["predicate"])]
    assert texts and max(nesting(p) for p in texts) == 2
    bounded = [p for p in texts if p.get("kind") == "group" and p["op"] == "and"]
    # A word anywhere, and in descriptions, definitions and formulas field by field, each bounded.
    assert len(bounded) == 6 and all(any(c.get("kind") == "entityType" for c in p["children"]) for p in bounded)
    found = card(events, "results")
    assert found["items"][0]["name"] == "Revenue & Orders Dashboard"
    assert found["notes"] and "one at a time" in found["notes"][0]


async def test_a_measure_inside_a_dashboard_is_ready_to_use(world):
    results = card(await ask(world, RETAIL, ("find_assets", {"what": "gross margin"})), "results")
    assert results["items"][0]["name"] == "Gross margin %" and results["items"][0]["group"] == "ready"


async def test_a_view_only_reader_is_searched_and_profiled_inside_the_view(world):
    await ask(world, RETAIL, ("find_assets", {"what": "revenue"}), ("profile_entity", {"name": "fct_orders"}),
              headers={"X-AI-Reach": "view"})
    scopes = {c[2]["scope"]["scopeMode"] for c in world.platform.calls
              if c[1].endswith(("/search/advanced", "/search/counts"))}
    assert scopes == {"view"}


async def test_a_reader_granted_the_view_alone_gets_answers_without_following_links(world):
    """The platform refuses such a reader any search along relationships: the
    answers use none, and say what they could not read (unknown, not "no")."""
    events = await ask(world, DATA_LAKE, ("explain_view", {}), ("find_assets", {"what": "revenue"}),
                       ("profile_entity", {"name": "Revenue & Orders Dashboard"}),
                       headers={"X-AI-Reach": "view"}, shared=True)
    assert not [b for b in of(events, "block") if b["type"] == "notice" and b["data"].get("tone") == "error"]
    overview = card(events, "overview")
    assert "Revenue & Orders Dashboard" in names(overview["ends"]["items"])
    found = card(events, "results")
    assert found["items"] and found["items"][0]["name"] == "Revenue & Orders Dashboard"
    profile = card(events, "profile")
    assert signals(profile)["checked"] == "unknown"
    assert any("shared with you" in m for m in profile["missing"])
    refused = [c for c in world.platform.calls if c[1].endswith("/search/advanced")
               and follows_relationships(c[2]["predicate"])]
    assert refused == []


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


# ── Every property, read by what the semantic layer calls it ───────────

async def test_a_domain_property_is_what_it_belongs_to(world):
    """The lake keeps a glossary term's domain as a property as well as a link."""
    profile = card(await ask(world, DATA_LAKE, ("profile_entity", {"name": "Net Revenue"})), "profile")
    assert [(b["label"], b["value"], b["on"]) for b in profile["belongsToValues"]] == [("domain", "Finance", None)]
    assert "domain" not in {p["key"] for p in profile["properties"]}


async def test_find_reads_formulas_without_the_combined_search_text(world):
    """A bulk load writes no combined search text, so a search of ``any`` reads
    names alone there: a phrase only in a formula is found field by field."""
    found = card(await ask(world, DATA_LAKE, ("find_assets", {"what": "coalesce"}), searchable=False), "results")
    assert [(i["name"], i["why"]) for i in found["items"]] == [("net_revenue", "Its transformLogic mentions “coalesce”")]


async def test_find_reads_descriptions_without_the_combined_search_text(world):
    found = card(await ask(world, NESTED, ("find_assets", {"what": "posting"}), searchable=False), "results")
    assert [(i["name"], i["why"]) for i in found["items"]] == [("gl_entries", "Description mentions “posting”")]


# ── A generic graph: root nodes, and nodes nested in nodes ──────────────

async def test_a_generic_graph_flows_by_kind_not_by_node(world):
    """Everything is a Node, so the semantic layer says only that a Node feeds
    a Node: which kinds feed which is read from the data, columns in their
    tables' stage, the metric in its dashboard's."""
    overview = card(await ask(world, NESTED, ("explain_view", {})), "overview")
    stages = [{t["label"] for t in s["types"]} for s in overview["stages"]]
    assert stages == [{"Tables", "Columns"}, {"Jobs", "Dashboards", "Metrics"}]
    assert [(b["type"], b["count"]) for b in overview["starts"]["byType"]] == [("Table", 1)]
    assert names(overview["starts"]["items"]) == ["gl_entries"]
    assert names(overview["ends"]["items"]) == ["Revenue dashboard"]
    checked = next(c for c in overview["coverage"] if c["key"] == "checked")
    assert checked["note"] == "1 check"           # the Test node, by its kind


async def test_checks_are_not_counted_before_they_can_be_told_apart(world):
    """Before the kind is confirmed, a Test is a Node like any other."""
    overview = card(await ask(world, NESTED, ("explain_view", {}), remember=False), "overview")
    assert "note" not in next(c for c in overview["coverage"] if c["key"] == "checked")


async def test_an_empty_description_is_no_description(world):
    """A node loaded without a description is stored with an empty one."""
    overview = card(await ask(world, NESTED, ("explain_view", {})), "overview")
    described = next(c for c in overview["coverage"] if c["key"] == "described")
    assert (described["count"], described["of"]) == (11, 23)


async def test_a_count_cut_short_reads_as_at_least(world, monkeypatch):
    """On a very large graph a count stops at its time limit: what it found is a floor."""
    answer = GraphPlatform.__call__

    def floors(self, request: httpx.Request) -> httpx.Response:
        response = answer(self, request)
        if request.url.path.endswith("/search/counts"):
            body = response.json()
            body["counts"]["described"] |= {"lowerBound": True}
            body["counts"]["owned"] |= {"status": "running", "count": 0}   # nothing found yet
            return httpx.Response(200, json=body)
        return response

    monkeypatch.setattr(GraphPlatform, "__call__", floors)
    overview = card(await ask(world, NESTED, ("explain_view", {})), "overview")
    rows = {c["key"]: c for c in overview["coverage"]}
    assert rows["described"]["atLeast"] is True and "atLeast" not in rows["checked"]
    assert rows["owned"]["count"] is None                     # not "at least 0"
    assert not any("description" in g or "owner" in g for g in overview["gaps"])  # no claim from a floor
    told = json.loads(world.model.requests[1]["messages"][-1]["content"])
    assert "Have a description: at least 11 of 23" in told["coverage"]
    assert "Have an owner: not counted in time" in told["coverage"]


async def test_a_generic_graph_without_flow_shows_how_its_kinds_nest(world):
    nesting_only = dataclasses.replace(
        NESTED, relationships={k: v for k, v in NESTED.relationships.items() if k != "FEEDS"},
        edges=[e for e in NESTED.edges if e[1] != "FEEDS"])
    overview = card(await ask(world, nesting_only, ("explain_view", {})), "overview")
    assert overview["stages"] == []
    assert overview["hierarchy"][0] == ["rootNode", "Database", "Table", "Column"]


async def test_a_generic_graph_unconfirmed_says_what_it_can(world):
    """Before anyone says which property holds the kind, Nodes are Nodes."""
    overview = card(await ask(world, NESTED, ("explain_view", {}), remember=False), "overview")
    assert overview["stages"] == []
    assert overview["hierarchy"] == [["rootNode", "node"]]


async def test_a_generic_profile_reads_its_fields_by_their_names(world):
    profile = card(await ask(world, NESTED, ("profile_entity", {"name": "net_revenue"})), "profile")
    assert profile["target"]["type"] == "Column"
    assert [(d["label"], d["value"]) for d in profile["definitions"]] == [
        ("Business definition", "Revenue after refunds, recognised in the month it is earned.")]
    assert ("Formula", "SUM(amount) - SUM(refund)") in [(f["label"], f["value"]) for f in profile["facts"]]
    # Its table's domain and steward: a column records neither itself.
    assert [(b["label"], b["value"], b["on"]) for b in profile["belongsToValues"]] == [
        ("Business domain", "Finance", "revenue_summary")]
    assert [(o["owner"], o["label"], o["on"]) for o in profile["owners"]] == [
        ("fin-analytics", "Data steward", "revenue_summary")]
    assert {k: signals(profile)[k] for k in ("defined", "owned", "checked", "timed")} == {
        "defined": "yes", "owned": "yes", "checked": "partly", "timed": "yes"}


async def test_a_generic_derivation_reads_the_formula_field(world):
    derivation = card(await ask(world, NESTED, ("explain_derivation", {"name": "Net revenue KPI"})), "derivation")
    steps = derivation["paths"][0]["steps"]
    assert [s["entity"]["name"] for s in steps][-2:] == ["net_revenue", "Net revenue KPI"]
    assert steps[-2]["logic"] == [{"key": "f_expr", "label": "Formula", "value": "SUM(amount) - SUM(refund)"}]
    assert derivation["hasLogic"] is True
