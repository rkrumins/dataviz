"""Load-test the AI assistant: N people asking at once, measured as they feel it.

Each synthetic person is a different user id with its own delegation (minted
as the web tier would, so the platform's delegation secret must be set), and
asks ``--questions`` questions one after another on the AI service directly.
Reported: answers per second, time to first word and to the whole answer
(p50, p95, max), how many waited for a model slot and how far back, and each
way an answer ended.

    python -m backend.scripts.ai_loadtest --people 10,50,100 --questions 3

Pair it with ``ai_stub_model.py`` so no tokens are spent; with ``--platform``
there, the defaults below match its fake platform. Against a real platform,
pass people who exist (``--user-prefix``) and a view they can read.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import httpx

from backend.ai_service.internal_auth import (
    DELEGATION_HEADER, USER_ID_HEADER, USER_NAME_HEADER, internal_auth_headers,
)


@dataclass
class Answer:
    ended: str = "cut_off"
    first_word: Optional[float] = None
    total: float = 0.0
    queued_at: int = 0


@dataclass
class Run:
    people: int
    answers: list[Answer] = field(default_factory=list)
    seconds: float = 0.0


def _frames(lines: list[str]):
    event = None
    for line in lines:
        if line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:") and event:
            yield event, json.loads(line[5:].strip())
            event = None


async def ask(client: httpx.AsyncClient, args, user: str, question: str) -> Answer:
    from backend.app.auth import delegation

    answer, started = Answer(), time.monotonic()
    headers = {DELEGATION_HEADER: delegation.mint(user_id=user, conversation_id=f"load-{user}"),
               USER_ID_HEADER: user, USER_NAME_HEADER: "Load test"}
    body = {"message": question, "persona": "data",
            "context": {"workspaceId": args.workspace, "dataSourceId": args.data_source, "viewId": args.view}}
    try:
        async with client.stream("POST", "/chat/stream", headers=headers, json=body) as response:
            if response.status_code != 200:
                answer.ended = f"http_{response.status_code}"
                return answer
            lines: list[str] = []
            async for line in response.aiter_lines():
                lines.append(line)
                if line:
                    continue
                for event, data in _frames(lines):
                    if event == "text" and answer.first_word is None:
                        answer.first_word = time.monotonic() - started
                    elif event == "queued" and data.get("position"):
                        answer.queued_at = max(answer.queued_at, int(data["position"]))
                    elif event == "error":
                        answer.ended = data.get("code", "error")
                    elif event == "done" and answer.ended == "cut_off":
                        answer.ended = data.get("status", "ok")
                lines = []
    except httpx.HTTPError as exc:
        answer.ended = type(exc).__name__
    answer.total = time.monotonic() - started
    return answer


async def person(client, args, n: int, out: list[Answer]) -> None:
    for i in range(args.questions):
        user = args.user_ids[n % len(args.user_ids)] if args.user_ids else f"{args.user_prefix}{n}"
        out.append(await ask(client, args, user, f"{args.question} ({i + 1})"))


async def run(args, people: int) -> Run:
    result = Run(people)
    limits = httpx.Limits(max_connections=people + 10, max_keepalive_connections=people + 10)
    async with httpx.AsyncClient(base_url=args.base_url, headers=internal_auth_headers(),
                                 timeout=args.timeout, limits=limits) as client:
        started = time.monotonic()
        await asyncio.gather(*(person(client, args, n, result.answers) for n in range(people)))
        result.seconds = time.monotonic() - started
    return result


def _pct(values: list[float], q: float) -> Optional[float]:
    if not values:
        return None
    if len(values) == 1:
        return values[0]
    return statistics.quantiles(values, n=100, method="inclusive")[int(q * 100) - 1]


def summary(r: Run) -> dict:
    firsts = [a.first_word for a in r.answers if a.first_word is not None]
    totals = [a.total for a in r.answers if a.ended == "ok"]
    ended: dict[str, int] = {}
    for a in r.answers:
        ended[a.ended] = ended.get(a.ended, 0) + 1
    queued = [a.queued_at for a in r.answers if a.queued_at]
    return {
        "people": r.people, "answers": len(r.answers), "seconds": round(r.seconds, 1),
        "answersPerSecond": round(ended.get("ok", 0) / r.seconds, 2) if r.seconds else 0,
        "firstWord": {k: None if v is None else round(v, 2) for k, v in
                      (("p50", _pct(firsts, .5)), ("p95", _pct(firsts, .95)), ("max", max(firsts, default=None)))},
        "total": {k: None if v is None else round(v, 2) for k, v in
                  (("p50", _pct(totals, .5)), ("p95", _pct(totals, .95)), ("max", max(totals, default=None)))},
        "queued": len(queued), "furthestBack": max(queued, default=0), "ended": ended,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base-url", default="http://localhost:8093", help="the AI service")
    parser.add_argument("--people", default="10,50,100", help="how many at once; a list runs each in turn")
    parser.add_argument("--questions", type=int, default=3, help="questions each person asks, one after another")
    parser.add_argument("--question", default="Which columns are PII?")
    parser.add_argument("--user-prefix", default="usr_load_")
    parser.add_argument("--users", help="a file of user ids, one a line, for people who exist on a real platform")
    parser.add_argument("--workspace", default="ws_1")
    parser.add_argument("--data-source", default="ds_1")
    parser.add_argument("--view", default="view_1")
    parser.add_argument("--timeout", type=float, default=180)
    parser.add_argument("--report", help="write the results as JSON here")
    args = parser.parse_args()
    args.user_ids = []
    if args.users:
        with open(args.users) as listed:
            args.user_ids = [u.strip() for u in listed if u.strip()]
    reports = []
    for people in (int(p) for p in args.people.split(",")):
        reports.append(summary(asyncio.run(run(args, people))))
        r = reports[-1]
        print(f"{r['people']:>4} at once  {r['answers']:>4} answers in {r['seconds']:>6}s  "
              f"{r['answersPerSecond']:>5}/s  first word p50 {r['firstWord']['p50']}s p95 {r['firstWord']['p95']}s  "
              f"whole p50 {r['total']['p50']}s p95 {r['total']['p95']}s  queued {r['queued']} "
              f"(furthest {r['furthestBack']})  {r['ended']}")
    if args.report:
        Path(args.report).write_text(json.dumps(reports, indent=2))
    sys.exit(0 if all(set(r["ended"]) <= {"ok"} for r in reports) else 1)


if __name__ == "__main__":
    main()
