"""A stand-in AI model for load-testing the assistant without spending tokens.

An OpenAI-compatible endpoint that streams a fixed answer at a chosen pace:

    POST /v1/chat/completions   streamed or not; ``--tool-first`` makes the first
                                call of each turn ask for one ``search_entities``
                                (or the ``--tool`` named, with ``--tool-args``)
    POST /v1/embeddings         a small fixed vector per input
    POST /token                 a sign-in endpoint (``token_mint``), 300 s tokens
    GET  /stats                 calls, sign-ins, failures and the most at once

``--fail-rate`` answers that share of completion calls with a 503, to watch
retries, failover and the breaker. With ``--platform`` it also answers the
platform reads the assistant makes, from the fake platform the AI tests use
(``backend/tests/test_ai_agent.py``: workspace ``ws_1``, data source ``ds_1``,
view ``view_1``), so the AI service can be measured on its own.

    python -m backend.scripts.ai_stub_model --port 8099 --first-token 0.8 --platform

Then point a connection at ``http://<this host>:8099/v1`` (allowed through
``AI_EGRESS_ALLOWED_HOSTS``) and, with ``--platform``, ``AI_PLATFORM_API_URL``
here too. ``ai_loadtest.py`` drives it.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import random
import time

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

ANSWER = ("There are 312 columns tagged PII across 41 tables in this view. Most sit in the CRM "
          "sources and flow into the customer marts. ")


class Stats:
    def __init__(self) -> None:
        self.calls = self.streamed = self.failed = self.mints = self.embeddings = 0
        self.inflight = self.most_at_once = 0
        self.started = time.time()

    def public(self) -> dict:
        return {k: v for k, v in vars(self).items()}


def build(args) -> Starlette:
    stats = Stats()
    platform = None
    if args.platform:
        from backend.tests.test_ai_agent import FakePlatform

        platform = FakePlatform()

    async def completions(request: Request) -> Response:
        body = await request.json()
        stats.calls += 1
        if random.random() < args.fail_rate:
            stats.failed += 1
            return JSONResponse({"error": {"message": "stub: unavailable"}}, status_code=503)
        stats.inflight += 1
        stats.most_at_once = max(stats.most_at_once, stats.inflight)
        tool_turn = (args.tool_first and body.get("tools")
                     and not any(m.get("role") == "tool" for m in body.get("messages", [])))
        usage = {"prompt_tokens": 1800, "completion_tokens": 60,
                 "prompt_tokens_details": {"cached_tokens": 1200}}
        if not body.get("stream"):
            try:
                await asyncio.sleep(args.first_token + args.chunks * args.chunk_delay)
                return JSONResponse({"model": "stub", "usage": usage, "choices": [
                    {"message": {"role": "assistant", "content": json.dumps({"title": "Stub"})}}]})
            finally:
                stats.inflight -= 1
        stats.streamed += 1

        async def events():
            try:
                await asyncio.sleep(args.first_token)
                if tool_turn:
                    call = {"index": 0, "id": "call_0", "function": {"name": args.tool, "arguments": args.tool_args}}
                    yield f"data: {json.dumps({'choices': [{'delta': {'tool_calls': [call]}}]})}\n\n"
                else:
                    words = ANSWER.split(" ")
                    per = max(1, len(words) // max(1, args.chunks))
                    for i in range(0, len(words), per):
                        delta = " ".join(words[i:i + per]) + " "
                        yield f"data: {json.dumps({'choices': [{'delta': {'content': delta}}]})}\n\n"
                        await asyncio.sleep(args.chunk_delay)
                yield f"data: {json.dumps({'choices': [], 'usage': usage})}\n\n"
                yield "data: [DONE]\n\n"
            finally:
                stats.inflight -= 1

        return StreamingResponse(events(), media_type="text/event-stream")

    async def embeddings(request: Request) -> Response:
        body = await request.json()
        inputs = body.get("input") or []
        inputs = [inputs] if isinstance(inputs, str) else inputs
        stats.embeddings += len(inputs)
        return JSONResponse({"model": "stub-embed", "data": [
            {"index": i, "embedding": [((hash(t) >> s) & 255) / 255 for s in range(0, 64, 8)]}
            for i, t in enumerate(inputs)]})

    async def token(request: Request) -> Response:
        stats.mints += 1
        return JSONResponse({"access_token": f"stub-{stats.mints}", "expires_in": 300})

    async def stats_route(request: Request) -> Response:
        return JSONResponse(stats.public())

    async def platform_read(request: Request) -> Response:
        if platform is None:
            return JSONResponse({"detail": "not found"}, status_code=404)
        forwarded = httpx.Request(request.method, str(request.url), headers=request.headers,
                                  content=await request.body())
        answer = platform(forwarded)
        return Response(answer.content, status_code=answer.status_code,
                        media_type=answer.headers.get("content-type", "application/json"))

    return Starlette(routes=[
        Route("/v1/chat/completions", completions, methods=["POST"]),
        Route("/v1/embeddings", embeddings, methods=["POST"]),
        Route("/token", token, methods=["POST"]),
        Route("/stats", stats_route),
        Route("/api/{path:path}", platform_read, methods=["GET", "POST"]),
    ])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8099)
    parser.add_argument("--first-token", type=float, default=0.8, help="seconds before the first word")
    parser.add_argument("--chunks", type=int, default=20, help="pieces the answer streams in")
    parser.add_argument("--chunk-delay", type=float, default=0.05, help="seconds between pieces")
    parser.add_argument("--tool-first", action="store_true", help="each turn first asks for one tool call")
    parser.add_argument("--tool", default="search_entities", help="the tool --tool-first asks for")
    parser.add_argument("--tool-args", default=json.dumps(
        {"predicate": {"kind": "tag", "op": "has", "values": ["pii"]}, "title": "PII columns"}),
        help="its arguments, as JSON")
    parser.add_argument("--fail-rate", type=float, default=0.0, help="share of calls answered 503")
    parser.add_argument("--platform", action="store_true", help="also answer the platform's reads")
    args = parser.parse_args()
    uvicorn.run(build(args), host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
