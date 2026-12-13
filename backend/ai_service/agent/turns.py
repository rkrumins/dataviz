"""Answers that outlive the connection that asked for them.

A turn runs to its end whether or not anyone is still reading it; the person
can reconnect and pick it up where they were.

* Each turn being answered has a row in ``ai_turns``: who it is for, which
  replica runs it, a heartbeat, and a snapshot of what it has said so far,
  saved about once a second while it runs (:func:`beating`).
* The replica running a turn keeps its numbered events (``Turn.log``); a
  reader who reconnects there is sent what it missed, then follows live.
  A reader who reconnects anywhere else follows the row's snapshots.
* Stop works from any replica: the row's ``cancel_requested`` is picked up
  by the next heartbeat.
* A turn whose heartbeat stopped — its replica went away — is settled as
  interrupted: what it had said is saved as the answer (:func:`settle_if_stale`).
* A person's running turns are counted from these rows, across every
  replica, for the concurrent-answer limit (:func:`claim`) — under a
  per-person advisory lock on PostgreSQL, so two questions at once cannot
  both pass the count.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import AsyncIterator, Coroutine, Optional

from sqlalchemy import delete, func, select, text, update

from ..db import session_scope
from ..models import AiConversationORM, AiMessageORM, AiTurnORM
from .events import Turn

logger = logging.getLogger(__name__)

HEARTBEAT_SECONDS = 1.0
#: A running turn not heard from for this long has lost its replica.
STALE_SECONDS = 30.0
#: How long a finished turn's events stay in memory for a reader who reconnects.
KEEP_SECONDS = 120.0
#: Finished rows are removed after this long; the answer itself is in ai_messages.
KEEP_ROWS_SECONDS = 3600.0
REPLICA = f"{socket.gethostname()}:{os.getpid()}"


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


def _now() -> str:
    return _iso(time.time())


@dataclass
class Live:
    """A turn this replica is running."""

    turn: Turn
    user_id: str
    task: Optional[asyncio.Task] = None
    #: The answer being made; cancelling it stops the turn.
    work: Optional[asyncio.Future] = None
    stopping: bool = False
    ended_at: Optional[float] = None


_live: dict[str, Live] = {}


def start(turn: Turn, user_id: str, run: Coroutine) -> Live:
    """Run a turn on this replica, held here (not by the request) so it
    survives the person's connection."""
    _forget_ended()
    live = Live(turn=turn, user_id=user_id)
    _live[turn.message_id] = live
    live.task = asyncio.create_task(run)
    live.task.add_done_callback(lambda _: setattr(live, "ended_at", time.monotonic()))
    return live


def get(turn_id: str) -> Optional[Live]:
    return _live.get(turn_id)


def _forget_ended() -> None:
    cutoff = time.monotonic() - KEEP_SECONDS
    for turn_id in [k for k, v in _live.items() if v.ended_at is not None and v.ended_at < cutoff]:
        del _live[turn_id]


def set_work(turn_id: str, work: asyncio.Future) -> None:
    live = _live.get(turn_id)
    if live is not None:
        live.work = work
        if live.stopping:
            work.cancel()


def stop(turn_id: str) -> bool:
    """Stop a turn running here; False if it is not."""
    live = _live.get(turn_id)
    if live is None or live.ended_at is not None:
        return False
    live.stopping = True
    if live.work is not None:
        live.work.cancel()
    return True


def stopping(turn_id: str) -> bool:
    live = _live.get(turn_id)
    return bool(live and live.stopping)


async def running_in(session, conversation_id: str) -> bool:
    """Whether an answer is still being made in this conversation, anywhere."""
    return bool(await session.scalar(
        select(func.count()).select_from(AiTurnORM).where(
            AiTurnORM.conversation_id == conversation_id, AiTurnORM.status == "running",
            AiTurnORM.heartbeat_at > _iso(time.time() - STALE_SECONDS))))


async def claim(session, turn: Turn, user_id: str, limit: int) -> bool:
    """Record ``turn`` as running, if the person has fewer than ``limit``
    running anywhere. Same transaction as the question it answers."""
    if session.get_bind().dialect.name == "postgresql":
        await session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                              {"key": f"ai-turns:{user_id}"})
    running = await session.scalar(
        select(func.count()).select_from(AiTurnORM).where(
            AiTurnORM.user_id == user_id, AiTurnORM.status == "running",
            AiTurnORM.heartbeat_at > _iso(time.time() - STALE_SECONDS)))
    if (running or 0) >= limit:
        return False
    now = _now()
    session.add(AiTurnORM(
        id=turn.message_id, conversation_id=turn.conversation_id, user_id=user_id, status="running",
        replica=REPLICA, heartbeat_at=now, cancel_requested=False,
        snapshot=json.dumps(turn.snapshot(), default=str), started_at=now,
    ))
    return True


async def finish(session, turn: Turn) -> None:
    """The turn's final state, in the transaction that saves its answer."""
    row = await session.get(AiTurnORM, turn.message_id)
    if row is not None and row.status == "running":
        row.status = turn.status
        row.snapshot = json.dumps(turn.snapshot(), default=str)
        row.heartbeat_at = row.finished_at = _now()


#: The turns beating on this replica, and the one task that beats for all of them: one
#: write a beat for the replica, not one per answer (two hundred at once were two hundred
#: transactions a second, enough to empty the connection pool).
_beating: dict[str, Turn] = {}
_beater: Optional[asyncio.Task] = None


@asynccontextmanager
async def beating(turn: Turn) -> AsyncIterator[None]:
    """While the turn runs: save its heartbeat and snapshot, and stop it when
    asked from another replica."""
    global _beater
    _beating[turn.message_id] = turn
    if _beater is None or _beater.done() or _beater.get_loop() is not asyncio.get_running_loop():
        _beater = asyncio.create_task(_beat())
    try:
        yield
    finally:
        _beating.pop(turn.message_id, None)


async def _beat() -> None:
    """Every beat, in one transaction: each running turn's heartbeat, the
    snapshot of each that has moved on, and which were asked to stop. Ends
    when no turn is left; the next to start starts it again."""
    saved: dict[str, int] = {}
    while _beating:
        await asyncio.sleep(HEARTBEAT_SECONDS)
        live = dict(_beating)
        if not live:
            return
        moved = {i: (t.seq, json.dumps(t.snapshot(), default=str))
                 for i, t in live.items() if t.seq != saved.get(i)}
        try:
            async with session_scope() as session:
                rows = (await session.execute(
                    update(AiTurnORM)
                    .where(AiTurnORM.id.in_(list(live)), AiTurnORM.status == "running")
                    .values(heartbeat_at=_now())
                    .returning(AiTurnORM.id, AiTurnORM.cancel_requested))).all()
                for turn_id, (_, snapshot) in moved.items():
                    await session.execute(
                        update(AiTurnORM)
                        .where(AiTurnORM.id == turn_id, AiTurnORM.status == "running")
                        .values(snapshot=snapshot))
        except Exception as exc:  # noqa: BLE001 — a missed beat is not a failed answer
            logger.warning("AI turn heartbeat failed: %s", exc)
            continue
        saved = {i: seq for i, seq in {**saved, **{i: m[0] for i, m in moved.items()}}.items() if i in _beating}
        for turn_id, asked in rows:
            if asked:
                stop(turn_id)


async def settle_if_stale(session, row: AiTurnORM) -> bool:
    """A running turn whose replica stopped beating: save what it had said as
    an interrupted answer. True if this call settled it."""
    if row.status != "running" or row.heartbeat_at > _iso(time.time() - STALE_SECONDS):
        return False
    now = _now()
    claimed = await session.execute(
        update(AiTurnORM)
        .where(AiTurnORM.id == row.id, AiTurnORM.status == "running",
               AiTurnORM.heartbeat_at == row.heartbeat_at)
        .values(status="interrupted", finished_at=now)
        .execution_options(synchronize_session=False))
    if claimed.rowcount != 1:
        await session.refresh(row)
        return False
    row.status, row.finished_at = "interrupted", now
    snap = json.loads(row.snapshot or "{}")
    if await session.get(AiMessageORM, row.id) is None:
        session.add(AiMessageORM(
            id=row.id, conversation_id=row.conversation_id, user_id=row.user_id, role="assistant",
            content=snap.get("text") or "", blocks=json.dumps(snap.get("blocks") or []),
            steps=json.dumps(snap.get("steps") or []), followups=json.dumps(snap.get("followups") or []),
            status="interrupted", created_at=now,
        ))
        conversation = await session.get(AiConversationORM, row.conversation_id)
        if conversation is not None:
            conversation.message_count = (conversation.message_count or 0) + 1
            conversation.updated_at = now
    return True


async def sweep() -> int:
    """Settle turns whose replica went away; remove rows finished long ago."""
    settled = 0
    async with session_scope() as session:
        stale = (await session.execute(
            select(AiTurnORM).where(AiTurnORM.status == "running",
                                    AiTurnORM.heartbeat_at < _iso(time.time() - STALE_SECONDS))
            .limit(200))).scalars().all()
        for row in stale:
            settled += await settle_if_stale(session, row)
        await session.execute(delete(AiTurnORM).where(
            AiTurnORM.status != "running", AiTurnORM.finished_at < _iso(time.time() - KEEP_ROWS_SECONDS)))
    return settled
