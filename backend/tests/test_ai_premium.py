"""The richer assistant: a question edited or answered again in place, counts
as a chart, @-mentions, questions saved to a view for its readers, and impact
watches.

The real chat routes and loop, a scripted model, the fake platform and an
in-memory database (``world`` from test_ai_agent).
"""
from __future__ import annotations

import httpx
import pytest
from sqlalchemy import func, select

from backend.ai_service import db as ai_db
from backend.ai_service.agent import turns
from backend.ai_service.models import AiConversationORM, AiImpactWatchORM, AiMessageORM
from backend.tests.test_ai_agent import COL, CONTEXT, HEADERS, VIEW, WS, chat, of, world  # noqa: F401 — world is a fixture

OTHER = {**HEADERS, "X-AI-User-Id": "user_2", "X-AI-User-Name": "Bo"}


def client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://ai", timeout=30)


async def messages(conversation_id: str) -> list[tuple[str, str]]:
    async with ai_db.session_scope() as session:
        rows = (await session.execute(select(AiMessageORM).where(AiMessageORM.conversation_id == conversation_id)
                                      .order_by(AiMessageORM.created_at))).scalars().all()
    return [(m.role, m.content) for m in rows]


# ── A question asked again in place ──────────────────────────────────────


async def test_an_edited_question_replaces_it_and_everything_after(world):
    model = world.script(["First answer.", "Second answer.", "Edited answer."])
    first = await chat(world.app, {"message": "How many tables?", "context": CONTEXT})
    meta = of(first, "meta")[0]
    conversation, asked = meta["conversationId"], meta["userMessageId"]
    await chat(world.app, {"message": "And columns?", "conversationId": conversation, "context": CONTEXT})
    assert len(await messages(conversation)) == 4

    events = await chat(world.app, {"message": "How many dashboards?", "conversationId": conversation,
                                    "replaceFrom": asked, "context": CONTEXT})
    assert of(events, "done") == [{"status": "ok"}]
    assert await messages(conversation) == [("user", "How many dashboards?"), ("assistant", "Edited answer.")]
    told = [m["content"] for m in model.requests[-1]["messages"] if m["role"] in ("user", "assistant")]
    assert told == ["How many dashboards?"]  # the replaced turns are not history any more
    async with ai_db.session_scope() as session:
        assert (await session.get(AiConversationORM, conversation)).message_count == 2


async def test_only_a_question_of_your_own_conversation_can_be_replaced(world):
    world.script(["One.", "Two.", "Three."])
    first = await chat(world.app, {"message": "How many tables?", "context": CONTEXT})
    meta = of(first, "meta")[0]
    answer = meta["messageId"]
    # An answer is not a question.
    events = await chat(world.app, {"message": "x", "conversationId": meta["conversationId"],
                                    "replaceFrom": answer, "context": CONTEXT})
    assert of(events, "error")[0]["code"] == "not_found"
    # Someone else's conversation is not found at all.
    events = await chat(world.app, {"message": "x", "conversationId": meta["conversationId"],
                                    "replaceFrom": meta["userMessageId"], "context": CONTEXT},
                        headers={"X-AI-User-Id": "user_2"})
    assert of(events, "error")[0]["code"] == "not_found"
    assert len(await messages(meta["conversationId"])) == 2
    async with ai_db.session_scope() as session:  # neither refusal left a turn running
        assert not await turns.running_in(session, meta["conversationId"])


async def test_replacing_needs_a_conversation_and_a_question():
    from backend.ai_service.agent.loop import ChatRequest

    with pytest.raises(ValueError):
        ChatRequest.parse({"message": "x", "replaceFrom": "msg_1"})
    with pytest.raises(ValueError):
        ChatRequest.parse({"conversationId": "c", "replaceFrom": "msg_1",
                           "clarification": {"id": "q", "optionId": "o"}})
    assert ChatRequest.parse({"message": "x", "conversationId": "c", "replaceFrom": "msg_1"}).replace_from == "msg_1"


async def test_a_question_is_not_replaced_while_its_conversation_is_still_answering(world):
    world.script(["One."])
    first = await chat(world.app, {"message": "How many tables?", "context": CONTEXT})
    meta = of(first, "meta")[0]
    async with ai_db.session_scope() as session:
        from backend.ai_service.models import AiTurnORM

        row = await session.get(AiTurnORM, meta["turnId"])
        row.status, row.heartbeat_at = "running", turns._now()
    events = await chat(world.app, {"message": "x", "conversationId": meta["conversationId"],
                                    "replaceFrom": meta["userMessageId"], "context": CONTEXT})
    assert of(events, "error")[0]["code"] == "busy"
    assert len(await messages(meta["conversationId"])) == 2


# ── Counts as a chart ────────────────────────────────────────────────────


async def test_counts_by_container_come_back_as_a_chart(world):
    world.script([
        [("chart_counts", {"predicate": {"kind": "tag", "op": "has", "values": ["pii"]},
                           "groupBy": "container", "title": "PII columns by table"})],
        "Most PII columns are in customers.",
    ])
    events = await chat(world.app, {"message": "Where are the PII columns, by table?", "context": CONTEXT})
    charts = [b["data"] for b in of(events, "block") if b["type"] == "chart"]
    assert len(charts) == 1
    chart = charts[0]
    assert chart["title"] == "PII columns by table" and chart["groupBy"] == "container"
    assert chart["series"][0]["count"] == 214 and chart["total"] == 214 and chart["totalExact"] is True
    assert chart["other"] == 0 and chart["resultRef"] and chart["query"]["scopeMode"] == "view"
    sent = next(body for method, path, body in world.platform.calls if path.endswith("/graph/search/advanced"))
    assert sent["options"]["aggregations"] == [{"by": "parent", "maxBuckets": 12, "sampleHitsPerBucket": 0}]
    assert sent["options"]["pageSize"] == 1


async def test_a_chart_by_property_needs_its_key(world):
    model = world.script([
        [("chart_counts", {"predicate": {"kind": "tag", "op": "has", "values": ["pii"]},
                           "groupBy": "property", "title": "By owner"})],
        "I need a property.",
    ])
    events = await chat(world.app, {"message": "PII by owner", "context": CONTEXT})
    assert not [b for b in of(events, "block") if b["type"] == "chart"]
    tool_reply = next(m for m in model.requests[1]["messages"] if m["role"] == "tool")
    assert "propertyKey" in tool_reply["content"]


# ── @-mentions ───────────────────────────────────────────────────────────


async def test_what_a_question_mentions_reaches_the_model(world):
    from backend.tests.test_ai_agent import DASH

    model = world.script(["Customer 360 is a dashboard."])
    mentions = [{"kind": "entity", "id": DASH, "name": "Customer 360"},
                {"kind": "view", "id": "view_9", "name": "Finance lineage"}]
    await chat(world.app, {"message": "What is @Customer 360 and is it in @Finance lineage?",
                           "context": {**CONTEXT, "mentions": mentions}})
    card = next(m["content"] for m in model.requests[0]["messages"]
                if m["role"] == "system" and m["content"].startswith("CONTEXT"))
    assert '"mentioned"' in card and "Customer 360" in card and "bi-team" in card
    assert '"mentionedViews"' in card and "view_9" in card and "set_context" in card


async def test_mentions_are_capped(world):
    from backend.tests.test_ai_agent import NODES

    world.script(["Fine."])
    mentions = [{"kind": "entity", "id": urn, "name": n["displayName"]} for urn, n in NODES.items()]
    await chat(world.app, {"message": "Compare these", "context": {**CONTEXT, "mentions": mentions}})
    read = [p for _, p, _ in world.platform.calls if "/graph/nodes/" in p and not p.endswith("/ancestors")]
    assert len(read) == 5


# ── Questions saved to a view ────────────────────────────────────────────


def library(world, *, can_edit: bool) -> None:
    """The view's library answers whether the caller may edit the view."""
    platform = world.platform

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == f"/api/v1/views/{VIEW}/library":
            return httpx.Response(200, json={"viewId": VIEW, "canEdit": can_edit})
        return platform(request)
    world.app.state.platform_transport = httpx.MockTransport(answer)


async def test_a_saved_question_is_kept_for_the_view_and_removed_by_its_author_or_an_editor(world):
    library(world, can_edit=False)
    async with client(world.app) as c:
        saved = await c.post(f"/views/{VIEW}/questions", json={"question": "  What feeds   Customer 360? "},
                             headers=HEADERS)
        assert saved.status_code == 201
        item = saved.json()
        assert item["question"] == "What feeds Customer 360?" and item["createdByName"] == "Ada" and item["canRemove"]
        again = await c.post(f"/views/{VIEW}/questions", json={"question": "what feeds customer 360?"}, headers=HEADERS)
        assert again.json()["id"] == item["id"]  # the same question is kept once

        theirs = (await c.get(f"/views/{VIEW}/questions", headers=OTHER)).json()["items"]
        assert [q["question"] for q in theirs] == ["What feeds Customer 360?"] and not theirs[0]["canRemove"]
        refused = await c.delete(f"/views/{VIEW}/questions/{item['id']}", headers=OTHER)
        assert refused.status_code == 403

        library(world, can_edit=True)
        assert (await c.get(f"/views/{VIEW}/questions", headers=OTHER)).json()["items"][0]["canRemove"]
        assert (await c.delete(f"/views/{VIEW}/questions/{item['id']}", headers=OTHER)).status_code == 204
        assert (await c.get(f"/views/{VIEW}/questions", headers=HEADERS)).json()["items"] == []


async def test_a_view_the_caller_cannot_read_has_no_saved_questions(world):
    async with client(world.app) as c:
        assert (await c.get("/views/view_secret/questions", headers=HEADERS)).status_code == 404
        refused = await c.post("/views/view_secret/questions", json={"question": "x"}, headers=HEADERS)
        assert refused.status_code == 404


async def test_a_view_keeps_twenty_saved_questions(world):
    async with client(world.app) as c:
        for i in range(20):
            assert (await c.post(f"/views/{VIEW}/questions", json={"question": f"Q{i}"}, headers=HEADERS)).status_code == 201
        full = await c.post(f"/views/{VIEW}/questions", json={"question": "One more"}, headers=HEADERS)
        assert full.status_code == 409 and full.json()["detail"]["code"] == "limit_reached"
        assert (await c.post(f"/views/{VIEW}/questions", json={"question": ""}, headers=HEADERS)).status_code == 422


# ── Impact watches ───────────────────────────────────────────────────────


async def test_a_watch_keeps_what_depends_on_an_entity_and_says_when_it_changes(world):
    async with client(world.app) as c:
        made = await c.post("/watches", json={"viewId": VIEW, "urn": COL, "name": "first_name"}, headers=HEADERS)
        assert made.status_code == 201, made.text
        w = made.json()
        assert w["direction"] == "downstream" and w["total"] > 0 and not w["changed"]
        again = await c.post("/watches", json={"viewId": VIEW, "urn": COL}, headers=HEADERS)
        assert again.json()["id"] == w["id"]

        # Checked a moment ago: nothing is walked again.
        walks = len(world.platform.calls)
        assert (await c.post("/watches/check", headers=HEADERS)).json()["items"][0]["changed"] is False
        assert len(world.platform.calls) == walks

        # As it was six hours ago, with one consumer since gone and none of today's.
        async with ai_db.session_scope() as session:
            row = await session.get(AiImpactWatchORM, w["id"])
            row.last_checked_at, row.signature = "2000-01-01T00:00:00+00:00", "old"
            row.snapshot = '{"total": 1, "exact": true, "ends": [{"urn": "urn:gone", "name": "Old report", "type": "dashboard"}]}'
        checked = (await c.post("/watches/check", headers=HEADERS)).json()["items"][0]
        assert checked["changed"] is True
        assert [e["name"] for e in checked["changes"]["removed"]] == ["Old report"]
        assert checked["changes"]["added"] and checked["changes"]["totalBefore"] == 1

        assert (await c.post(f"/watches/{w['id']}/seen", headers=HEADERS)).json()["changed"] is False
        # Someone else's watch is not theirs to see or stop.
        assert (await c.delete(f"/watches/{w['id']}", headers=OTHER)).status_code == 404
        assert (await c.get("/watches", headers=OTHER)).json()["items"] == []
        assert (await c.delete(f"/watches/{w['id']}", headers=HEADERS)).status_code == 204


async def test_a_watch_on_something_that_cannot_be_walked_is_refused(world):
    async with client(world.app) as c:
        refused = await c.post("/watches", json={"viewId": "view_secret", "urn": COL}, headers=HEADERS)
        assert refused.status_code == 422
        assert (await c.post("/watches", json={"urn": COL}, headers=HEADERS)).status_code == 422
