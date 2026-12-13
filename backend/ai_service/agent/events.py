"""What a turn tells the person as it happens: the event stream (contract v1).

A turn writes events to a :class:`Turn`; the chat route reads them as
server-sent events. The same object keeps what the stored answer needs —
the text, blocks, steps, follow-ups — so what was streamed and what is saved
cannot differ.

Every event is numbered (the SSE ``id:`` line) and kept, so a reader who
lost the stream can reconnect and be sent what it missed (``listen(after)``),
and a reader on another replica can be sent the turn so far
(``snapshot()``, the ``snapshot`` event).
"""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Optional

CONTRACT_VERSION = 1


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def sse(event: str, data: Any, seq: Optional[int] = None) -> bytes:
    payload = json.dumps(data, separators=(",", ":"), default=str)
    number = f"id: {seq}\n" if seq is not None else ""
    return f"event: {event}\ndata: {payload}\n{number}\n".encode("utf-8")


KEEPALIVE = b": keep-alive\n\n"


@dataclass
class Turn:
    """One answer being made."""

    conversation_id: str
    message_id: str
    persona: str
    user_message_id: Optional[str] = None
    seq: int = 0
    #: Every event sent, numbered — replayed to a reader who reconnects.
    log: list[tuple[int, bytes]] = field(default_factory=list)
    listeners: list["asyncio.Queue[Optional[bytes]]"] = field(default_factory=list)
    text: list[str] = field(default_factory=list)
    blocks: list[dict] = field(default_factory=list)
    steps: dict[str, dict] = field(default_factory=dict)
    actions: list[dict] = field(default_factory=list)
    followups: list[str] = field(default_factory=list)
    status: str = "ok"
    failure: Optional[dict] = None
    closed: bool = False
    started: float = field(default_factory=time.monotonic)
    #: When the first words were sent (monotonic), for time-to-first-word.
    first_text_at: Optional[float] = None
    _step_started: dict[str, float] = field(default_factory=dict)

    def _emit(self, event: str, data: Any) -> None:
        if self.closed:
            return
        self.seq += 1
        frame = sse(event, data, self.seq)
        self.log.append((self.seq, frame))
        for queue in self.listeners:
            queue.put_nowait(frame)

    def listen(self, after: int = 0) -> "asyncio.Queue[Optional[bytes]]":
        """A reader: every event after ``after``, then each new one; None at the end."""
        queue: asyncio.Queue[Optional[bytes]] = asyncio.Queue()
        for seq, frame in self.log:
            if seq > after:
                queue.put_nowait(frame)
        if self.closed:
            queue.put_nowait(None)
        else:
            self.listeners.append(queue)
        return queue

    def unlisten(self, queue: "asyncio.Queue[Optional[bytes]]") -> None:
        if queue in self.listeners:
            self.listeners.remove(queue)

    def snapshot(self) -> dict:
        """The turn so far, as one event: what a reader elsewhere is sent."""
        return {
            "seq": self.seq, "conversationId": self.conversation_id, "messageId": self.message_id,
            "userMessageId": self.user_message_id, "persona": self.persona, "text": self.content,
            "blocks": self.blocks, "steps": list(self.steps.values()), "actions": self.actions,
            "followups": self.followups, "status": self.status, "error": self.failure,
            "closed": self.closed,
        }

    def meta(self, **extra: Any) -> None:
        self._emit("meta", {
            "conversationId": self.conversation_id, "messageId": self.message_id,
            "persona": self.persona, "contractVersion": CONTRACT_VERSION, **extra,
        })

    def step(self, label: str, *, status: str = "running", detail: Optional[str] = None,
             step_id: Optional[str] = None) -> str:
        sid = step_id or new_id("step")
        record = {"id": sid, "label": label, "status": status}
        if detail:
            record["detail"] = detail
        self.steps[sid] = record
        self._step_started[sid] = time.monotonic()
        self._emit("step", record)
        return sid

    def finish_step(self, step_id: str, *, status: str = "done", detail: Optional[str] = None,
                    label: Optional[str] = None) -> None:
        record = dict(self.steps.get(step_id) or {"id": step_id, "label": label or ""})
        record["status"] = status
        if label:
            record["label"] = label
        if detail:
            record["detail"] = detail
        began = self._step_started.pop(step_id, None)
        if began is not None:
            record["durationMs"] = int((time.monotonic() - began) * 1000)
        self.steps[step_id] = record
        self._emit("step", record)

    def say(self, delta: str) -> None:
        if delta:
            if self.first_text_at is None:
                self.first_text_at = time.monotonic()
            self.text.append(delta)
            self._emit("text", {"delta": delta})

    def queued(self, position: int) -> None:
        """Waiting for a model slot, ``position`` in line; 0 when it goes."""
        self._emit("queued", {"position": position})

    @property
    def first_token_ms(self) -> Optional[int]:
        return None if self.first_text_at is None else int((self.first_text_at - self.started) * 1000)

    def block(self, kind: str, data: dict) -> str:
        bid = new_id("blk")
        record = {"id": bid, "type": kind, "data": data}
        self.blocks.append(record)
        self._emit("block", record)
        return bid

    def notice(self, text: str, *, tone: str = "info") -> None:
        self.block("notice", {"tone": tone, "text": text})

    def clarify(self, payload: dict) -> None:
        self.status = "clarify"
        self.blocks.append({"id": payload["id"], "type": "clarify", "data": {**payload, "answered": False}})
        self._emit("clarify", payload)

    def add_actions(self, actions: list[dict]) -> None:
        fresh = [a for a in actions if a]
        if fresh:
            self.actions.extend(fresh)
            self._emit("actions", fresh)

    def add_followups(self, followups: list[str]) -> None:
        for question in followups:
            question = (question or "").strip()
            if question and question not in self.followups and len(self.followups) < 4:
                self.followups.append(question)

    def usage(self, input_tokens: int, output_tokens: int, model: str) -> None:
        self._emit("usage", {"inputTokens": input_tokens, "outputTokens": output_tokens,
                             "model": model})

    def error(self, code: str, message: str) -> None:
        self.status = "error"
        self.failure = {"code": code, "message": message}
        self._emit("error", self.failure)

    def stopped(self) -> None:
        """The person stopped it: what it said so far stands."""
        self.status = "stopped"

    def close(self) -> None:
        if self.closed:
            return
        if self.followups:
            self._emit("followups", self.followups)
        self._emit("done", {"status": self.status})
        self.closed = True
        for queue in self.listeners:
            queue.put_nowait(None)
        self.listeners.clear()

    @property
    def content(self) -> str:
        return "".join(self.text)
