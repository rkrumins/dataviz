"""Questions saved to a view, and impact watches.

A saved question is kept on a view for everyone who can read it — only its
words. Asking it is an ordinary turn, answered with the asker's own
permissions. Anyone who can read the view may save one; the person who saved
it, or anyone who may edit the view, may remove it.

An impact watch keeps what depends on an entity (or where it comes from) as
the person last saw it. ``POST /watches/check`` walks the lineage again for a
few watches not checked lately, with that person's delegation — there are no
background credentials, so a watch never sees more than its owner could.
"""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import select

from ..agent import impact
from ..config import get_config
from ..db import get_session, session_scope
from ..internal_auth import Caller, caller
from ..mcp import data_server
from ..mcp.protocol import ToolError
from ..models import AiImpactWatchORM, AiSavedQuestionORM
from ..platform_client import PlatformClient, PlatformError
from .chat import _bad, _body

logger = logging.getLogger(__name__)
router = APIRouter()

MAX_SAVED_PER_VIEW = 20
MAX_QUESTION = 500
MAX_WATCHES = 20
#: A watch is walked again at most this often, and this many at a time.
RECHECK_AFTER = timedelta(hours=6)
CHECK_BATCH = 5
#: The ends of the line a watch keeps, to say what was added or removed.
MAX_ENDS = 50


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _not_found(what: str) -> HTTPException:
    return HTTPException(status_code=404, detail={"code": "not_found", "message": f"{what} was not found."})


def _platform(request: Request, who: Caller) -> PlatformClient:
    config = get_config()
    return PlatformClient(config.platform_api_url, who.delegation, timeout=config.platform_timeout_seconds,
                          transport=getattr(request.app.state, "platform_transport", None),
                          correlation_id=request.headers.get("x-request-id"))


async def _readable(client: PlatformClient, view_id: str) -> None:
    """The view, as the caller may read it — or not found, never saying whether it exists."""
    try:
        await client.get_view(view_id)
    except PlatformError as exc:
        if exc.status in (401, 403, 404):
            raise _not_found("That view")
        raise HTTPException(status_code=502, detail={"code": exc.code, "message": exc.message})


async def _may_edit(client: PlatformClient, view_id: str) -> bool:
    try:
        return bool((await client.view_library(view_id) or {}).get("canEdit"))
    except PlatformError:
        return False


# ── Saved questions ─────────────────────────────────────────────────────


def _saved_json(row: AiSavedQuestionORM, *, removable: bool) -> dict:
    return {"id": row.id, "question": row.question, "createdBy": row.created_by,
            "createdByName": row.created_by_name, "createdAt": row.created_at, "canRemove": removable}


@router.get("/views/{view_id}/questions")
async def list_saved(view_id: str, request: Request, who: Caller = Depends(caller), session=Depends(get_session)):
    client = _platform(request, who)
    try:
        await _readable(client, view_id)
        rows = (await session.execute(select(AiSavedQuestionORM).where(AiSavedQuestionORM.view_id == view_id)
                                      .order_by(AiSavedQuestionORM.created_at))).scalars().all()
        editor = any(r.created_by != who.user_id for r in rows) and await _may_edit(client, view_id)
    finally:
        await client.aclose()
    return {"items": [_saved_json(r, removable=editor or r.created_by == who.user_id) for r in rows]}


@router.post("/views/{view_id}/questions", status_code=201)
async def save_question(view_id: str, request: Request, who: Caller = Depends(caller),
                        session=Depends(get_session)):
    question = " ".join(str((await _body(request)).get("question") or "").split())
    if not question:
        raise _bad("Say which question to save.")
    if len(question) > MAX_QUESTION:
        raise _bad(f"A saved question is {MAX_QUESTION} characters at most.")
    client = _platform(request, who)
    try:
        await _readable(client, view_id)
    finally:
        await client.aclose()
    rows = (await session.execute(select(AiSavedQuestionORM).where(AiSavedQuestionORM.view_id == view_id))).scalars().all()
    same = next((r for r in rows if r.question.casefold() == question.casefold()), None)
    if same is not None:
        return _saved_json(same, removable=same.created_by == who.user_id)
    if len(rows) >= MAX_SAVED_PER_VIEW:
        raise HTTPException(status_code=409, detail={
            "code": "limit_reached",
            "message": f"This view has {MAX_SAVED_PER_VIEW} saved questions. Remove one to save another."})
    row = AiSavedQuestionORM(view_id=view_id, question=question, created_by=who.user_id,
                             created_by_name=who.display_name or None)
    session.add(row)
    await session.flush()
    return _saved_json(row, removable=True)


@router.delete("/views/{view_id}/questions/{question_id}", status_code=204)
async def remove_saved(view_id: str, question_id: str, request: Request, who: Caller = Depends(caller),
                       session=Depends(get_session)):
    row = await session.get(AiSavedQuestionORM, question_id)
    if row is None or row.view_id != view_id:
        raise _not_found("That question")
    client = _platform(request, who)
    try:
        await _readable(client, view_id)
        if row.created_by != who.user_id and not await _may_edit(client, view_id):
            raise HTTPException(status_code=403, detail={
                "code": "forbidden", "message": "Only who saved it, or someone who can edit the view, can remove it."})
    finally:
        await client.aclose()
    await session.delete(row)
    return Response(status_code=204)


# ── Impact watches ──────────────────────────────────────────────────────


def _watch_json(row: AiImpactWatchORM) -> dict:
    snapshot = json.loads(row.snapshot or "{}")
    return {
        "id": row.id, "viewId": row.view_id, "urn": row.target_urn, "name": row.target_name,
        "direction": row.direction, "total": snapshot.get("total"), "exact": snapshot.get("exact"),
        "changes": json.loads(row.changes) if row.changes else None,
        "changed": bool(row.changed_at and (not row.seen_at or row.seen_at < row.changed_at)),
        "error": row.error, "lastCheckedAt": row.last_checked_at, "changedAt": row.changed_at,
    }


async def _walk(request: Request, who: Caller, *, view_id: str, urn: str, direction: str) -> dict:
    """The lineage report for a watch, as the person would get it — its ends and total."""
    card = await data_server._call(
        data_server.DataCaller(user_id=who.user_id, delegation=who.delegation, view_only=who.view_only,
                               transport=getattr(request.app.state, "platform_transport", None)),
        {"viewId": view_id, "urn": urn, "direction": direction},
        data_server._reported(impact.trace_lineage),
    )
    totals = card.get("totals") or {}
    ends = sorted(({"urn": c.get("urn"), "name": c.get("name"), "type": c.get("type")}
                   for c in card.get("consumers") or [] if c.get("urn")), key=lambda c: c["urn"])[:MAX_ENDS]
    return {"total": int(totals.get("entities") or 0), "exact": bool(totals.get("exact")), "ends": ends}


def _signature(snapshot: dict) -> str:
    key = json.dumps([snapshot["total"], [e["urn"] for e in snapshot["ends"]]])
    return hashlib.sha256(key.encode()).hexdigest()[:32]


def _diff(before: dict, after: dict) -> dict:
    was = {e["urn"]: e for e in before.get("ends") or []}
    now = {e["urn"]: e for e in after.get("ends") or []}
    return {"added": [now[u] for u in now if u not in was], "removed": [was[u] for u in was if u not in now],
            "totalBefore": before.get("total"), "totalAfter": after.get("total")}


@router.get("/watches")
async def list_watches(who: Caller = Depends(caller), session=Depends(get_session)):
    rows = (await session.execute(select(AiImpactWatchORM).where(AiImpactWatchORM.user_id == who.user_id)
                                  .order_by(AiImpactWatchORM.created_at))).scalars().all()
    return {"items": [_watch_json(r) for r in rows]}


@router.post("/watches", status_code=201)
async def watch(request: Request, who: Caller = Depends(caller)):
    body = await _body(request)
    view_id, urn = str(body.get("viewId") or "")[:64], str(body.get("urn") or "")[:2048]
    name = str(body.get("name") or urn)[:200]
    direction = "upstream" if body.get("direction") == "upstream" else "downstream"
    if not view_id or not urn:
        raise _bad("Say which view and which entity to watch.")
    async with session_scope() as session:
        mine = (await session.execute(select(AiImpactWatchORM)
                                      .where(AiImpactWatchORM.user_id == who.user_id))).scalars().all()
        same = next((r for r in mine if (r.view_id, r.target_urn, r.direction) == (view_id, urn, direction)), None)
        if same is not None:
            return _watch_json(same)
        if len(mine) >= MAX_WATCHES:
            raise HTTPException(status_code=409, detail={
                "code": "limit_reached",
                "message": f"You watch {MAX_WATCHES} already. Stop watching one to add another."})
    # The walk takes seconds: no database connection is held while it runs.
    try:
        snapshot = await _walk(request, who, view_id=view_id, urn=urn, direction=direction)
    except ToolError as exc:
        raise HTTPException(status_code=422, detail={"code": "not_walkable", "message": str(exc)})
    async with session_scope() as session:
        row = AiImpactWatchORM(user_id=who.user_id, view_id=view_id, target_urn=urn, target_name=name,
                               direction=direction, signature=_signature(snapshot), snapshot=json.dumps(snapshot))
        session.add(row)
        await session.flush()
        return _watch_json(row)


async def _own_watch(session, watch_id: str, who: Caller) -> AiImpactWatchORM:
    row = await session.get(AiImpactWatchORM, watch_id)
    if row is None or row.user_id != who.user_id:
        raise _not_found("That watch")
    return row


@router.delete("/watches/{watch_id}", status_code=204)
async def unwatch(watch_id: str, who: Caller = Depends(caller), session=Depends(get_session)):
    await session.delete(await _own_watch(session, watch_id, who))
    return Response(status_code=204)


@router.post("/watches/{watch_id}/seen")
async def seen(watch_id: str, who: Caller = Depends(caller), session=Depends(get_session)):
    row = await _own_watch(session, watch_id, who)
    row.seen_at = _now()
    return _watch_json(row)


@router.post("/watches/check")
async def check(request: Request, who: Caller = Depends(caller)):
    """Walk again the few watches not checked lately; answer with every watch.

    The due ones are claimed first (their check time moved on and committed),
    so a second tab checking at the same moment walks none of them twice, and
    no database connection is held while the walks run."""
    due = (datetime.now(timezone.utc) - RECHECK_AFTER).isoformat()
    async with session_scope() as session:
        rows = (await session.execute(select(AiImpactWatchORM).where(
            AiImpactWatchORM.user_id == who.user_id, AiImpactWatchORM.last_checked_at < due,
        ).order_by(AiImpactWatchORM.last_checked_at).limit(CHECK_BATCH))).scalars().all()
        claimed = [(r.id, r.view_id, r.target_urn, r.direction) for r in rows]
        for row in rows:
            row.last_checked_at = _now()

    walked: dict[str, dict | str] = {}
    for watch_id, view_id, urn, direction in claimed:
        try:
            walked[watch_id] = await _walk(request, who, view_id=view_id, urn=urn, direction=direction)
        except ToolError as exc:
            walked[watch_id] = str(exc)[:300]

    async with session_scope() as session:
        for watch_id, result in walked.items():
            row = await session.get(AiImpactWatchORM, watch_id)
            if row is None:  # stopped watching while it was walked
                continue
            if isinstance(result, str):
                row.error = result
                continue
            row.error = None
            signature = _signature(result)
            if signature != row.signature:
                row.changes = json.dumps(_diff(json.loads(row.snapshot or "{}"), result))
                row.changed_at = _now()
                row.signature, row.snapshot = signature, json.dumps(result)
        await session.flush()
        return await list_watches(who=who, session=session)
