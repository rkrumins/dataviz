"""The model side at scale: the queue for model slots, transport retries,
failover to the fallback connection and the breaker, the fast connection,
conversation summaries, and what an answer records about how it went.

The real chat routes and loop, the fake platform and an in-memory database
(``world`` from test_ai_agent). The model is a ``MockTransport`` that routes
by host, so a primary and a backup endpoint can fail separately.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import select

from backend.ai_service import connections, db as ai_db, settings_store
from backend.ai_service.agent import loop as agent_loop
from backend.ai_service.llm import failover, gate
from backend.ai_service.llm.types import LlmError
from backend.ai_service.models import (
    AiConversationORM, AiLlmConnectionORM, AiMessageORM, AiUsageDailyORM,
)
from backend.tests.test_ai_agent import CONTEXT, HEADERS, ScriptedModel, chat, of, world  # noqa: F401 — world is a fixture

ADMIN = {**HEADERS, "X-AI-Admin": "1"}
PRIMARY, BACKUP = "llm.example", "backup.example"
UNAVAILABLE = "The AI service is unavailable right now. Try again shortly."


@pytest.fixture(autouse=True)
def fresh_gate_and_breakers():
    gate.reset_for_tests()
    failover.reset_breakers()
    yield
    gate.reset_for_tests()
    failover.reset_breakers()


def client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://ai", timeout=30)


class Hosts:
    """Each host gets its own handler; ``seen`` counts the calls each got."""

    def __init__(self, **handlers) -> None:
        self.handlers = handlers
        self.seen: dict[str, int] = {}
        self.headers: list[httpx.Headers] = []

    def __call__(self, request: httpx.Request):
        host = request.url.host
        self.seen[host] = self.seen.get(host, 0) + 1
        self.headers.append(request.headers)
        return self.handlers[host.split(".")[0]](request)


def route(hosts: Hosts) -> Hosts:
    connections.registry.transport = httpx.MockTransport(hosts)
    connections.registry._built.clear()
    return hosts


async def add_backup(*, fallback: bool = True, fast: bool = False) -> None:
    async with ai_db.session_scope() as session:
        session.add(AiLlmConnectionORM(id="llm_2", name="Backup", kind="openai_compatible",
                                       base_url=f"https://{BACKUP}/v1", auth_type="none",
                                       models=json.dumps({"chat": "backup-1", "fast": "backup-fast"}),
                                       created_at="x", updated_at="x"))
        row = await session.get(AiLlmConnectionORM, "llm_1")
        row.options = json.dumps({"maxRetries": 0})
        changes = {}
        if fallback:
            changes["fallbackConnectionId"] = "llm_2"
        if fast:
            changes["fastConnectionId"] = "llm_2"
        await settings_store.save(session, changes, user_id="admin")
    connections.registry._built.clear()


def down(status: int = 503):
    return lambda request: httpx.Response(status, json={"error": {"message": "down"}})


# ── The queue for model slots ────────────────────────────────────────────


async def test_a_call_waits_its_turn_and_is_told_its_place():
    g = gate.ModelGate(1, 5)
    told: list[int] = []
    holding, release = asyncio.Event(), asyncio.Event()

    async def first():
        async with g.slot():
            holding.set()
            await release.wait()

    async def second():
        gate.on_queued.set(told.append)
        async with g.slot():
            return "went"

    a = asyncio.create_task(first())
    await holding.wait()
    b = asyncio.create_task(second())
    await asyncio.sleep(0.01)
    assert told == [1] and g.waiting == 1
    release.set()
    assert await b == "went"
    await a
    assert told == [1, 0] and g.waiting == 0


async def test_a_call_that_waits_too_long_is_busy():
    g = gate.ModelGate(1, 0.05)
    async with g.slot():
        with pytest.raises(LlmError) as caught:
            async with g.slot():
                pass
    assert caught.value.code == "busy" and g.waiting == 0
    async with g.slot():  # the slot it never got was not taken from anyone
        pass


async def test_a_turn_shows_its_place_in_line_and_ends_busy(world):
    world.script(["Never reached."])
    gate.reset_for_tests(1, 0.05)
    async with gate.gate().slot():
        events = await chat(world.app, {"message": "How many datasets?", "context": CONTEXT})
    assert of(events, "queued") == [{"position": 1}]
    assert of(events, "error")[0]["code"] == "busy"
    assert of(events, "error")[0]["message"].startswith("Many questions are being answered right now")


# ── Transport retries ────────────────────────────────────────────────────


async def test_an_unreachable_endpoint_is_tried_again_before_the_answer_starts(world):
    model = ScriptedModel(["Here you go."])
    failures = [httpx.ConnectError("refused")]

    def primary(request):
        if failures:
            raise failures.pop()
        return model(request)

    hosts = route(Hosts(llm=primary))
    events = await chat(world.app, {"message": "hello", "context": CONTEXT})
    assert of(events, "done") == [{"status": "ok"}]
    assert "".join(e["delta"] for e in of(events, "text")) == "Here you go."
    assert hosts.seen[PRIMARY] == 2


class _Breaks(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b'data: {"choices":[{"delta":{"content":"Half an "}}]}\n\n'
        raise httpx.ReadError("connection reset")


async def test_a_connection_that_breaks_mid_answer_is_unavailable_not_internal(world):
    await add_backup()
    hosts = route(Hosts(llm=lambda r: httpx.Response(200, stream=_Breaks(),
                                                     headers={"content-type": "text/event-stream"}),
                        backup=ScriptedModel(["Not asked."])))
    events = await chat(world.app, {"message": "hello", "context": CONTEXT})
    assert of(events, "error")[0]["message"] == UNAVAILABLE
    assert BACKUP not in hosts.seen  # it had started answering, so it is not retried elsewhere


# ── Failover and the breaker ─────────────────────────────────────────────


async def test_the_fallback_answers_when_the_primary_is_down(world):
    await add_backup()
    hosts = route(Hosts(llm=down(), backup=ScriptedModel(["From the backup."])))
    events = await chat(world.app, {"message": "hello", "context": CONTEXT})
    assert of(events, "done") == [{"status": "ok"}]
    notices = [b["data"] for b in of(events, "block") if b["type"] == "notice"]
    assert notices == [{"tone": "warning", "text": "Fake didn't answer, so this answer comes from Backup."}]
    assert hosts.seen == {PRIMARY: 1, BACKUP: 1}
    async with ai_db.session_scope() as session:
        answer = (await session.execute(select(AiMessageORM).where(AiMessageORM.role == "assistant"))).scalar_one()
    assert answer.served_by == "Backup"


async def test_the_breaker_skips_a_failing_primary(world):
    await add_backup()
    hosts = route(Hosts(llm=down(), backup=ScriptedModel(["One.", "Two.", "Three.", "Four."])))
    for _ in range(failover.BREAKER_FAILURES):
        await chat(world.app, {"message": "hello", "context": CONTEXT})
    assert hosts.seen[PRIMARY] == failover.BREAKER_FAILURES
    events = await chat(world.app, {"message": "hello", "context": CONTEXT})
    assert of(events, "done") == [{"status": "ok"}]
    assert hosts.seen[PRIMARY] == failover.BREAKER_FAILURES  # open: not asked again
    assert hosts.seen[BACKUP] == failover.BREAKER_FAILURES + 1


async def test_a_rejected_request_or_sign_in_does_not_fail_over(world):
    await add_backup()
    for status, message in ((400, "The AI service could not answer that."),
                            (401, "The AI connection's sign-in was refused. An administrator needs to check it.")):
        hosts = route(Hosts(llm=down(status), backup=ScriptedModel(["Not asked."])))
        events = await chat(world.app, {"message": "hello", "context": CONTEXT})
        assert of(events, "error")[0]["message"] == message
        assert BACKUP not in hosts.seen


async def test_with_no_fallback_a_down_primary_is_an_error(world):
    async with ai_db.session_scope() as session:
        (await session.get(AiLlmConnectionORM, "llm_1")).options = json.dumps({"maxRetries": 0})
    connections.registry._built.clear()
    route(Hosts(llm=down()))
    events = await chat(world.app, {"message": "hello", "context": CONTEXT})
    assert of(events, "error")[0] == {"code": "llm_error", "message": UNAVAILABLE}


# ── The fast connection ──────────────────────────────────────────────────


DRAFT = {"predicate": {"kind": "entityType", "op": "in", "values": ["dataset"]},
         "explanation": "All tables.", "assumptions": []}


async def test_drafting_uses_the_fast_connection_and_counts_its_tokens(world):
    await add_backup(fallback=False, fast=True)
    fast = ScriptedModel([DRAFT])
    hosts = route(Hosts(llm=ScriptedModel([]), backup=fast))
    async with client(world.app) as c:
        response = await c.post("/query/draft", headers=HEADERS, json={
            "question": "all tables", "mode": "search", "context": CONTEXT})
    assert response.status_code == 200, response.text
    assert hosts.seen == {BACKUP: 1} and fast.requests[0]["model"] == "backup-fast"
    async with ai_db.session_scope() as session:
        day = (await session.execute(select(AiUsageDailyORM))).scalar_one()
    assert (day.requests, day.input_tokens, day.output_tokens) == (1, 10, 5)


async def test_drafting_stops_when_the_budget_is_spent(world):
    world.script([DRAFT])
    async with ai_db.session_scope() as session:
        await settings_store.save(session, {"limits": {"dailyTokensPerUser": 1000}}, user_id="admin")
        session.add(AiUsageDailyORM(user_id="user_1", day=datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                                    requests=3, input_tokens=900, output_tokens=200))
    async with client(world.app) as c:
        response = await c.post("/query/draft", headers=HEADERS, json={
            "question": "all tables", "mode": "search", "context": CONTEXT})
    assert response.status_code == 429
    assert response.json()["detail"]["code"] == "budget_exhausted"


# ── Conversation summaries ───────────────────────────────────────────────


async def _long_conversation(n: int) -> list[str]:
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    async with ai_db.session_scope() as session:
        session.add(AiConversationORM(id="conv_long", user_id="user_1", message_count=n))
        ids = []
        for i in range(n):
            ids.append(f"msg_{i:02d}")
            session.add(AiMessageORM(id=ids[-1], conversation_id="conv_long", user_id="user_1",
                                     role="user" if i % 2 == 0 else "assistant",
                                     content=f"message {i}", blocks="[]", status="ok",
                                     created_at=(start + timedelta(minutes=i)).isoformat()))
    return ids


async def test_a_long_conversation_is_summarised_and_history_keeps_the_latest(world):
    model = world.script(["They looked at customers and its PII columns (r1)."])
    ids = await _long_conversation(14)
    await agent_loop.summarise("conv_long", "user_1")
    told = model.requests[0]["messages"][1]["content"]
    assert "USER: message 0" in told and "message 7" in told and "message 8" not in told
    async with ai_db.session_scope() as session:
        conversation = await session.get(AiConversationORM, "conv_long")
        assert conversation.summary.startswith("They looked at customers")
        assert conversation.summary_through == (await session.get(AiMessageORM, ids[7])).created_at
        history = await agent_loop._history(session, conversation)
        day = (await session.execute(select(AiUsageDailyORM))).scalar_one()
    assert history[0].role == "system" and "PII columns (r1)" in history[0].content
    assert [m.content for m in history[1:]] == [f"message {i}" for i in range(8, 14)]
    assert (day.requests, day.input_tokens, day.output_tokens) == (0, 10, 5)  # nobody asked it


async def test_a_short_conversation_or_a_failed_summary_leaves_history_alone(world):
    model = world.script(["Not asked."])
    await _long_conversation(12)
    await agent_loop.summarise("conv_long", "user_1")
    assert model.requests == []
    await _long_conversation_more(3)
    route(Hosts(llm=down(400)))
    await agent_loop.summarise("conv_long", "user_1")
    async with ai_db.session_scope() as session:
        conversation = await session.get(AiConversationORM, "conv_long")
        assert conversation.summary is None
        history = await agent_loop._history(session, conversation)
    assert [m.content for m in history] == [f"message {i}" for i in range(5, 15)]


async def _long_conversation_more(n: int) -> None:
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    async with ai_db.session_scope() as session:
        for i in range(12, 12 + n):
            session.add(AiMessageORM(id=f"msg_{i:02d}", conversation_id="conv_long", user_id="user_1",
                                     role="user" if i % 2 == 0 else "assistant",
                                     content=f"message {i}", blocks="[]", status="ok",
                                     created_at=(start + timedelta(minutes=i)).isoformat()))


# ── What an answer records ───────────────────────────────────────────────


class CachingModel(ScriptedModel):
    """Reports some of the prompt as served from the endpoint's cache."""

    def __call__(self, request: httpx.Request) -> httpx.Response:
        response = super().__call__(request)
        text = response.content.decode().replace(
            '"usage": {"prompt_tokens": 100, "completion_tokens": 20}',
            '"usage": {"prompt_tokens": 100, "completion_tokens": 20, '
            '"prompt_tokens_details": {"cached_tokens": 64}}')
        return httpx.Response(200, content=text.encode(), headers={"content-type": "text/event-stream"})


async def test_an_answer_records_cache_hits_timings_and_who_served_it(world):
    hosts = route(Hosts(llm=CachingModel([
        [("search", {"predicate": {"kind": "tag", "op": "has", "values": ["pii"]}})],
        "There are 312.",
    ])))
    events = await chat(world.app, {"message": "Which columns are PII?", "context": CONTEXT},
                        headers={"X-Request-ID": "req-abc.123"})
    assert of(events, "done") == [{"status": "ok"}]
    finished = [s for s in of(events, "step") if s["status"] == "done"]
    assert finished and all(isinstance(s.get("durationMs"), int) for s in finished)
    assert all(h.get("x-request-id") == "req-abc.123" for h in hosts.headers)
    async with ai_db.session_scope() as session:
        answer = (await session.execute(select(AiMessageORM).where(AiMessageORM.role == "assistant"))).scalar_one()
        day = (await session.execute(select(AiUsageDailyORM))).scalar_one()
    assert answer.cached_input_tokens == 128 and day.cached_input_tokens == 128
    assert answer.first_token_ms is not None and answer.first_token_ms >= 0
    assert answer.served_by == "Fake"


async def test_admin_usage_reports_performance_and_feedback_by_day(world):
    world.script(["One.", "Two."])
    for _ in range(2):
        await chat(world.app, {"message": "hello", "context": CONTEXT})
    async with ai_db.session_scope() as session:
        first = (await session.execute(select(AiMessageORM).where(AiMessageORM.role == "assistant")
                                       .order_by(AiMessageORM.created_at))).scalars().first()
        first.feedback = -1
    async with client(world.app) as c:
        response = await c.get("/admin/usage", headers=ADMIN)
    assert response.status_code == 200, response.text
    body = response.json()
    perf = body["performance"]
    assert perf["answers"] == 2 and perf["errorRate"] == 0.0 and perf["stoppedRate"] == 0.0
    assert perf["byConnection"] == [{"name": "Fake", "answers": 2}]
    assert perf["firstWordMs"]["p50"] is not None and perf["totalMs"]["p95"] is not None
    assert body["feedbackByDay"][0]["down"] == 1 and body["feedbackByDay"][0]["up"] == 0


# ── The fallback setting ─────────────────────────────────────────────────


async def test_the_fallback_must_name_a_connection_and_keeps_it_from_deletion(world):
    await add_backup(fallback=False)
    async with client(world.app) as c:
        bad = await c.patch("/admin/settings", headers=ADMIN, json={"fallbackConnectionId": "llm_nope"})
        assert bad.status_code == 422
        good = await c.patch("/admin/settings", headers=ADMIN, json={"fallbackConnectionId": "llm_2"})
        assert good.status_code == 200 and good.json()["fallbackConnectionId"] == "llm_2"
        held = await c.delete("/admin/connections/llm_2", headers=ADMIN)
        assert held.status_code == 409
        await c.patch("/admin/settings", headers=ADMIN, json={"fallbackConnectionId": None})
        assert (await c.delete("/admin/connections/llm_2", headers=ADMIN)).status_code == 204
