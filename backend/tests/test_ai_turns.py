"""Answers that outlive the connection: numbered events, reattach, stop, the
shared concurrent limit, interrupted turns, and tokens counted however a turn ends.

The real chat routes and loop, a scripted model, the fake platform and an
in-memory database (``world`` from test_ai_agent).
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from backend.ai_service import connections, db as ai_db
from backend.ai_service.agent import loop as agent_loop
from backend.ai_service.agent import turns
from backend.ai_service.llm.types import Usage
from backend.ai_service.models import AiConversationORM, AiMessageORM, AiTurnORM, AiUsageDailyORM
from backend.tests.test_ai_agent import CONTEXT, HEADERS, ScriptedModel, chat, of, world  # noqa: F401 — world is a fixture

OTHER = {**HEADERS, "X-AI-User-Id": "user_2"}


def frames(text: str) -> list[tuple[str, Any, int | None]]:
    out = []
    for frame in text.split("\n\n"):
        fields = dict(line.split(": ", 1) for line in frame.splitlines() if line and not line.startswith(":"))
        if "event" in fields:
            out.append((fields["event"], json.loads(fields["data"]), int(fields["id"]) if "id" in fields else None))
    return out


def client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://ai", timeout=30)


class SlowModel(ScriptedModel):
    """A scripted model whose stalled replies (None) wait until ``release`` is set."""

    def __init__(self, replies: list) -> None:
        super().__init__(replies)
        self.stalled = asyncio.Event()
        self.release = asyncio.Event()

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.replies and self.replies[0] is None:
            self.replies.pop(0)
            self.stalled.set()
            await asyncio.wait_for(self.release.wait(), 10)
        return super().__call__(request)


def slow(world, replies: list) -> SlowModel:
    model = SlowModel(replies)
    connections.registry.transport = httpx.MockTransport(model)
    connections.registry._built.clear()
    return model


async def rows(model, **where) -> list:
    async with ai_db.session_scope() as session:
        query = select(model)
        for key, value in where.items():
            query = query.where(getattr(model, key) == value)
        return list((await session.execute(query)).scalars().all())


async def usage_today(user_id: str = "user_1") -> tuple[int, int, int]:
    async with ai_db.session_scope() as session:
        row = await session.get(AiUsageDailyORM, (user_id, agent_loop._today()))
        return (row.requests, row.input_tokens, row.output_tokens) if row else (0, 0, 0)


def _ago(seconds: float) -> str:
    return turns._iso(time.time() - seconds)


# ── Numbered events and reattaching ─────────────────────────────────────


async def test_every_event_is_numbered_and_the_meta_names_the_turn_and_the_question(world):
    world.script(["Hello there."])
    async with client(world.app) as c:
        response = await c.post("/chat/stream", json={"message": "hi", "persona": "data", "context": CONTEXT},
                                headers=HEADERS)
    got = frames(response.text)
    assert [seq for _, _, seq in got] == list(range(1, len(got) + 1))
    meta = got[0][1]
    assert meta["turnId"] == meta["messageId"]
    stored = await rows(AiMessageORM, conversation_id=meta["conversationId"])
    assert {m.role: m.id for m in stored} == {"user": meta["userMessageId"], "assistant": meta["messageId"]}
    [turn_row] = await rows(AiTurnORM, id=meta["turnId"])
    assert turn_row.status == "ok" and turn_row.finished_at
    assert json.loads(turn_row.snapshot)["text"] == "Hello there."


async def test_a_reader_who_reconnects_is_sent_only_what_it_missed(world):
    world.script(["Hello there."])
    async with client(world.app) as c:
        first = frames((await c.post("/chat/stream", json={"message": "hi", "context": CONTEXT},
                                     headers=HEADERS)).text)
        turn_id = first[0][1]["turnId"]
        again = await c.get(f"/chat/turns/{turn_id}/events", headers={**HEADERS, "Last-Event-ID": "2"})
    assert again.headers["content-type"].startswith("text/event-stream")
    assert frames(again.text) == first[2:]


async def test_a_reader_on_another_replica_follows_the_saved_snapshot(world):
    world.script([[("search_entities", {"title": "PII columns", "predicate": {"kind": "tag", "op": "has", "values": ["pii"]}})],
                  "There are 312 PII columns."])
    events = await chat(world.app, {"message": "pii columns", "context": CONTEXT})
    turn_id = of(events, "meta")[0]["turnId"]
    turns._live.clear()  # as another replica sees it: no events in memory, only the row
    async with client(world.app) as c:
        response = await c.get(f"/chat/turns/{turn_id}/events", headers=HEADERS)
    got = frames(response.text)
    assert [name for name, _, _ in got] == ["snapshot", "done"]
    snapshot = got[0][1]
    assert snapshot["text"] == "There are 312 PII columns."
    assert [b["type"] for b in snapshot["blocks"]] == [b["type"] for b in of(events, "block")]
    assert got[1][1] == {"status": "ok"}


async def test_another_persons_turn_cannot_be_followed_or_stopped(world):
    world.script(["Hello."])
    turn_id = of(await chat(world.app, {"message": "hi", "context": CONTEXT}), "meta")[0]["turnId"]
    async with client(world.app) as c:
        assert (await c.get(f"/chat/turns/{turn_id}/events", headers=OTHER)).status_code == 404
        assert (await c.post(f"/chat/turns/{turn_id}/cancel", headers=OTHER)).status_code == 404
        turns._live.clear()
        assert (await c.get(f"/chat/turns/{turn_id}/events", headers=OTHER)).status_code == 404
        assert (await c.post(f"/chat/turns/{turn_id}/cancel", headers=OTHER)).status_code == 404
        assert (await c.get("/chat/turns/msg_nope/events", headers=HEADERS)).status_code == 404


# ── The answer outlives its reader ──────────────────────────────────────


async def test_the_answer_is_finished_and_saved_after_the_reader_leaves(world):
    model = slow(world, [None, "Finished without you."])
    async with client(world.app) as c:
        task = asyncio.create_task(c.post("/chat/stream", json={"message": "hi", "context": CONTEXT},
                                          headers=HEADERS))
        await asyncio.wait_for(model.stalled.wait(), 5)
        [live] = turns._live.values()
        task.cancel()  # the reader goes away
        with pytest.raises(asyncio.CancelledError):
            await task
    assert live.turn.listeners == [] and not live.task.done()
    model.release.set()
    await asyncio.wait_for(live.task, 5)
    [answer] = await rows(AiMessageORM, id=live.turn.message_id)
    assert answer.content == "Finished without you." and answer.status == "ok"


# ── Stop ────────────────────────────────────────────────────────────────


async def test_stop_ends_the_answer_keeps_what_it_said_and_counts_its_tokens(world):
    model = slow(world, [[("search_entities", {"title": "PII columns", "predicate": {"kind": "tag", "op": "has", "values": ["pii"]}})], None])
    async with client(world.app) as c:
        asked = asyncio.create_task(c.post("/chat/stream", json={"message": "pii", "context": CONTEXT},
                                           headers=HEADERS))
        await asyncio.wait_for(model.stalled.wait(), 5)
        [turn_id] = list(turns._live)
        assert (await c.post(f"/chat/turns/{turn_id}/cancel", headers=HEADERS)).status_code == 202
        events = frames((await asyncio.wait_for(asked, 5)).text)
    assert events[-1][:2] == ("done", {"status": "stopped"})
    [answer] = await rows(AiMessageORM, id=turn_id)
    assert answer.status == "stopped"
    assert [b["type"] for b in json.loads(answer.blocks)] == ["results"]
    assert (await rows(AiTurnORM, id=turn_id))[0].status == "stopped"
    assert await usage_today() == (1, 100, 20)  # the first model call, before the stop


async def test_stop_asked_of_another_replica_reaches_the_turn_through_its_heartbeat(world, monkeypatch):
    monkeypatch.setattr(turns, "HEARTBEAT_SECONDS", 0.05)
    model = slow(world, [None])
    async with client(world.app) as c:
        asked = asyncio.create_task(c.post("/chat/stream", json={"message": "hi", "context": CONTEXT},
                                           headers=HEADERS))
        await asyncio.wait_for(model.stalled.wait(), 5)
        [turn_id] = list(turns._live)
        live = turns._live.pop(turn_id)  # the cancel lands on a replica that isn't running it
        assert (await c.post(f"/chat/turns/{turn_id}/cancel", headers=HEADERS)).status_code == 202
        turns._live[turn_id] = live  # …and the replica running it hears it on its next beat
        events = frames((await asyncio.wait_for(asked, 5)).text)
    assert events[-1][:2] == ("done", {"status": "stopped"})


async def test_one_heartbeat_write_a_beat_for_every_answer_on_the_replica(world, monkeypatch):
    """Two hundred answers at once were two hundred writes a second: now one a beat."""
    monkeypatch.setattr(turns, "HEARTBEAT_SECONDS", 0.05)
    writes = []
    real = turns.session_scope

    def counting():
        writes.append(1)
        return real()

    monkeypatch.setattr(turns, "session_scope", counting)
    model = slow(world, [None, None, "One.", "Two."])
    async with client(world.app) as c:
        asks = [asyncio.create_task(c.post("/chat/stream", json={"message": f"q{i}", "context": CONTEXT},
                                           headers=HEADERS)) for i in range(2)]
        for _ in range(500):                 # both answers waiting on the model
            if None not in model.replies:
                break
            await asyncio.sleep(0.01)
        writes.clear()
        await asyncio.sleep(0.5)             # about ten beats, nothing else writing
        during = len(writes)
        model.release.set()
        await asyncio.gather(*asks)
    assert 2 <= during <= 12                 # not two a beat


# ── Turns whose replica went away ───────────────────────────────────────


async def _orphan(conversation_id: str = "conv_orphan", turn_id: str = "msg_orphan") -> None:
    async with ai_db.session_scope() as session:
        session.add(AiConversationORM(id=conversation_id, user_id="user_1", persona="data", title="pii",
                                      state="{}", created_at=_ago(60), updated_at=_ago(60), message_count=1))
        session.add(AiMessageORM(id="msg_question", conversation_id=conversation_id, user_id="user_1",
                                 role="user", content="pii columns", created_at=_ago(60)))
        session.add(AiTurnORM(id=turn_id, conversation_id=conversation_id, user_id="user_1", status="running",
                              replica="gone:1", heartbeat_at=_ago(turns.STALE_SECONDS + 5),
                              snapshot=json.dumps({"seq": 7, "text": "So far: 312 PII", "blocks": [],
                                                   "steps": [{"id": "s1", "label": "Searching", "status": "done"}]}),
                              started_at=_ago(60)))


async def test_an_answer_whose_replica_went_away_is_kept_as_interrupted(world):
    await _orphan()
    async with client(world.app) as c:
        conversation = (await c.get("/conversations/conv_orphan", headers=HEADERS)).json()
    assert conversation["runningTurnId"] is None
    answer = conversation["messages"][-1]
    assert (answer["id"], answer["status"], answer["content"]) == ("msg_orphan", "interrupted", "So far: 312 PII")
    assert answer["steps"][0]["label"] == "Searching"
    [row] = await rows(AiTurnORM, id="msg_orphan")
    assert row.status == "interrupted"


async def test_following_an_interrupted_answer_says_so(world):
    await _orphan()
    async with client(world.app) as c:
        got = frames((await c.get("/chat/turns/msg_orphan/events", headers=HEADERS)).text)
    assert [name for name, _, _ in got] == ["snapshot", "error", "done"]
    assert got[1][1]["code"] == "interrupted" and got[2][1] == {"status": "error"}


async def test_a_running_answer_is_named_on_its_conversation(world):
    await _orphan()
    async with ai_db.session_scope() as session:
        (await session.get(AiTurnORM, "msg_orphan")).heartbeat_at = turns._now()
    async with client(world.app) as c:
        conversation = (await c.get("/conversations/conv_orphan", headers=HEADERS)).json()
    assert conversation["runningTurnId"] == "msg_orphan"
    assert [m["role"] for m in conversation["messages"]] == ["user"]


async def test_the_sweep_settles_stale_turns_and_forgets_old_ones(world):
    await _orphan()
    async with ai_db.session_scope() as session:
        session.add(AiTurnORM(id="msg_old", conversation_id="conv_x", user_id="user_1", status="ok",
                              heartbeat_at=_ago(7200), started_at=_ago(7200), finished_at=_ago(7200)))
    assert await turns.sweep() == 1
    assert [r.id for r in await rows(AiTurnORM)] == ["msg_orphan"]
    assert [m.status for m in await rows(AiMessageORM, id="msg_orphan")] == ["interrupted"]


# ── The concurrent limit, across replicas ───────────────────────────────


async def _running_elsewhere(n: int, heartbeat: str) -> None:
    async with ai_db.session_scope() as session:
        for i in range(n):
            session.add(AiTurnORM(id=f"msg_elsewhere_{i}", conversation_id=f"conv_e{i}", user_id="user_1",
                                  status="running", replica="other:1", heartbeat_at=heartbeat,
                                  started_at=heartbeat))


async def test_answers_running_on_other_replicas_count_toward_the_limit(world):
    await _running_elsewhere(2, turns._now())  # the default limit is 2
    world.script(["Hello."])
    events = await chat(world.app, {"message": "hi", "context": CONTEXT})
    assert of(events, "error")[0]["code"] == "busy"
    assert of(events, "meta") == []
    assert await rows(AiConversationORM) == []  # a refused question leaves nothing behind
    assert await rows(AiMessageORM) == []


async def test_a_busy_refusal_leaves_an_existing_conversation_as_it_was(world):
    world.script(["Hello."])
    conversation_id = of(await chat(world.app, {"message": "hi", "context": CONTEXT}), "meta")[0]["conversationId"]
    await _running_elsewhere(2, turns._now())
    events = await chat(world.app, {"message": "again", "conversationId": conversation_id, "context": CONTEXT})
    assert of(events, "error")[0]["code"] == "busy"
    assert len(await rows(AiMessageORM, conversation_id=conversation_id)) == 2


async def test_a_full_database_pool_reads_as_busy_not_as_a_failure(world, monkeypatch):
    """Overloaded, the service runs out of database connections: say so, as for the model."""
    from sqlalchemy.exc import TimeoutError as PoolTimeout

    async def full(*args, **kwargs):
        raise PoolTimeout("QueuePool limit of size 8 overflow 4 reached")

    monkeypatch.setattr(agent_loop, "_usage_today", full)
    world.script(["Hello."])
    events = await chat(world.app, {"message": "hi", "context": CONTEXT})
    assert of(events, "error") == [{"code": "busy", "message": agent_loop._llm_message(
        agent_loop.LlmError("busy", ""))}]


async def test_answers_whose_replica_went_away_do_not_count(world):
    await _running_elsewhere(2, _ago(turns.STALE_SECONDS + 5))
    world.script(["Hello."])
    events = await chat(world.app, {"message": "hi", "context": CONTEXT})
    assert of(events, "error") == [] and of(events, "done")[0]["status"] == "ok"


async def test_someone_elses_conversation_is_not_written_to(world):
    world.script(["Hello."])
    conversation_id = of(await chat(world.app, {"message": "hi", "context": CONTEXT}), "meta")[0]["conversationId"]
    before = await rows(AiConversationORM, id=conversation_id)
    events = await chat(world.app, {"message": "x", "conversationId": conversation_id, "context": CONTEXT},
                        headers={"X-AI-User-Id": "user_2"})
    assert of(events, "error")[0]["code"] == "not_found"
    after = await rows(AiConversationORM, id=conversation_id)
    assert (after[0].message_count, after[0].state) == (before[0].message_count, before[0].state)
    assert len(await rows(AiMessageORM, conversation_id=conversation_id)) == 2


# ── Tokens ──────────────────────────────────────────────────────────────


class FailsSecond(ScriptedModel):
    def __call__(self, request: httpx.Request) -> httpx.Response:
        if len(self.requests) == 1:
            self.requests.append({})
            return httpx.Response(400, json={"error": {"message": "context too long"}})
        return super().__call__(request)


async def test_tokens_spent_before_a_failure_are_counted(world):
    connections.registry.transport = httpx.MockTransport(
        FailsSecond([[("search_entities", {"title": "PII", "predicate": {"kind": "tag", "op": "has", "values": ["pii"]}})]]))
    connections.registry._built.clear()
    events = await chat(world.app, {"message": "pii", "context": CONTEXT})
    assert of(events, "error")[0]["code"] == "llm_error"
    assert await usage_today() == (1, 100, 20)
    assert of(events, "usage")[0]["inputTokens"] == 100


async def test_usage_is_one_upsert_that_adds_to_the_day(world):
    async with ai_db.session_scope() as session:
        await agent_loop._add_usage(session, "user_9", Usage(10, 2))
    async with ai_db.session_scope() as session:
        await agent_loop._add_usage(session, "user_9", Usage(5, 1))
    assert await usage_today("user_9") == (2, 15, 3)
    stmt = postgresql.insert(AiUsageDailyORM).values(user_id="u", day="d").on_conflict_do_update(
        index_elements=["user_id", "day"], set_={"requests": AiUsageDailyORM.requests + 1})
    assert "ON CONFLICT (user_id, day) DO UPDATE" in str(stmt.compile(dialect=postgresql.dialect()))
