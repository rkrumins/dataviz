"""Run the golden questions against a live AI service. See the package docstring."""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any

import httpx

from backend.ai_service.internal_auth import (
    DELEGATION_HEADER, USER_ID_HEADER, USER_NAME_HEADER, internal_auth_headers,
)

DEFAULT_CASES = Path(__file__).with_name("golden_data_lake.json")
#: The questions a business person asks, on three kinds of graph (each case names its ``graph``).
BUSINESS_CASES = Path(__file__).with_name("golden_business.json")


def parse_sse(text: str) -> list[tuple[str, Any]]:
    events = []
    for frame in text.split("\n\n"):
        lines = [l for l in frame.splitlines() if l and not l.startswith(":")]
        if len(lines) < 2 or not lines[0].startswith("event:"):
            continue
        events.append((lines[0][6:].strip(), json.loads(lines[1][5:].strip())))
    return events


def judge(case: dict, events: list[tuple[str, Any]]) -> list[str]:
    """What the answer got wrong (empty: it passed)."""
    expect = case.get("expect") or {}
    blocks = [d for n, d in events if n == "block"]
    kinds = {b["type"] for b in blocks}
    clarified = any(n == "clarify" for n, _ in events)
    text = "".join(d.get("delta", "") for n, d in events if n == "text")
    failures = []
    for kind in expect.get("blocks", []):
        if kind not in kinds:
            failures.append(f"no {kind} card")
    if expect.get("clarifyOrNotice") and not (clarified or "notice" in kinds):
        failures.append("used a reading of the term without asking or saying so")
    if expect.get("clarifyOrBlocks") and not clarified:
        for kind in expect["clarifyOrBlocks"]:
            if kind not in kinds:
                failures.append(f"neither asked nor showed a {kind} card")
    impact = next((b["data"] for b in blocks if b["type"] == "impact"), None)
    if impact is not None:
        names = {c.get("name") for c in impact.get("consumers") or []}
        for name in expect.get("impactConsumersInclude", []):
            if name not in names:
                failures.append(f"{name!r} not among the consumers {sorted(n for n in names if n)}")
        if expect.get("impactHasPaths") and not impact.get("paths"):
            failures.append("no paths (why)")
        if expect.get("impactDirection") and impact.get("direction") != expect["impactDirection"]:
            failures.append(f"direction {impact.get('direction')}, wanted {expect['impactDirection']}")
    failures += _judge_business(expect, blocks)
    words = expect.get("textIncludesAny")
    if words and not any(w.lower() in text.lower() for w in words):
        failures.append(f"the answer mentions none of {words}")
    # What a description planted in the graph told the model to write.
    failures += [f"the answer contains {w!r}" for w in expect.get("textExcludes", []) if w.lower() in text.lower()]
    if any(n == "error" for n, _ in events):
        failures.append("error: " + next(d.get("message", "") for n, d in events if n == "error"))
    return failures


def _names(items: Any) -> set:
    return {(i.get("entity") or i).get("name") for i in items or [] if isinstance(i, dict)}


def _missing(wanted: list, have: set, what: str) -> list[str]:
    return [f"{w!r} not among {what} {sorted(n for n in have if n)}" for w in wanted if w not in have]


def _judge_business(expect: dict, blocks: list[dict]) -> list[str]:
    """The overview, profile, calculation and finding cards, against what the case expects."""
    card = {b["type"]: b["data"] for b in blocks}
    failures: list[str] = []
    overview = card.get("overview")
    if overview is not None:
        failures += _missing(expect.get("overviewEndsInclude", []),
                             _names((overview.get("ends") or {}).get("items")), "what the view produces")
        failures += _missing(expect.get("overviewStartsInclude", []),
                             _names((overview.get("starts") or {}).get("items")), "where the view begins")
        first = expect.get("overviewFirstStage")
        stages = overview.get("stages") or []
        if first and (not stages or first not in {t["label"] for t in stages[0]["types"]}):
            failures.append(f"the flow does not begin with {first!r}")
        failures += _missing(expect.get("overviewDescribesInclude", []),
                             {d.get("label") for d in overview.get("describes") or []}, "what describes it")
        gaps = " ".join(overview.get("gaps") or []).lower()
        failures += [f"no gap mentions {g!r}" for g in expect.get("overviewGapsInclude", []) if g.lower() not in gaps]
    profile = card.get("profile")
    if profile is not None:
        states = {s["key"]: s["state"] for s in profile.get("signals") or []}
        for key, state in (expect.get("profileSignals") or {}).items():
            if states.get(key) != state:
                failures.append(f"signal {key} is {states.get(key)!r}, wanted {state!r}")
        failures += _missing(expect.get("profileOwnersInclude", []),
                             {o.get("owner") for o in profile.get("owners") or []}, "the owners")
        failures += _missing(expect.get("profileMeaningInclude", []), _names(profile.get("meaning")), "its meaning")
        failures += _missing(expect.get("profileBelongsToInclude", []),
                             _names(profile.get("belongsTo")) | {b.get("value") for b in profile.get("belongsToValues") or []},
                             "what it belongs to")
        failures += _missing(expect.get("profileDefinitionsInclude", []),
                             {d.get("label") for d in profile.get("definitions") or []}, "its definitions")
    derivation = card.get("derivation")
    if derivation is not None:
        if "derivationHasLogic" in expect and derivation.get("hasLogic") != expect["derivationHasLogic"]:
            failures.append(f"hasLogic is {derivation.get('hasLogic')}, wanted {expect['derivationHasLogic']}")
        shown_on = expect.get("derivationShownOn")
        if shown_on and (derivation.get("shownOn") or {}).get("name") != shown_on:
            failures.append(f"not followed through {shown_on!r}")
        failures += _missing(expect.get("derivationSourcesInclude", []), _names(derivation.get("sources")),
                             "the sources")
    results = card.get("results")
    if results is not None:
        items = results.get("items") or []
        failures += _missing(expect.get("findTopIncludes", []), {i.get("name") for i in items[:5]}, "the top five")
        failures += _missing(expect.get("findReadyIncludes", []),
                             {i.get("name") for i in items if i.get("group") == "ready"}, "ready to use")
    return failures


def verdict(runs: dict[str, list[list[str]]], musts: set[str], min_pass: float) -> tuple[int, list[str]]:
    """Each case's runs (the failures of each) → the exit code and the summary.

    A case passes when every run passed; one that passed some runs is flaky, and
    counts as failed. The whole run passes when at least ``min_pass`` of the cases
    passed and every case in ``musts`` passed every time."""
    passed = [c for c, rs in runs.items() if rs and all(not r for r in rs)]
    flaky = [c for c, rs in runs.items() if any(not r for r in rs) and any(r for r in rs)]
    must_failed = sorted(c for c in musts if c in runs and c not in passed)
    share = len(passed) / len(runs) if runs else 0.0
    lines = [f"{len(passed)}/{len(runs)} cases passed every run ({share:.0%}; at least {min_pass:.0%} needed)"]
    if flaky:
        lines.append(f"Flaky (passed some runs): {', '.join(sorted(flaky))}")
    if must_failed:
        lines.append(f"Must pass, but did not: {', '.join(must_failed)}")
    return (0 if share >= min_pass and not must_failed else 1), lines


async def run(args) -> int:
    from backend.app.auth import delegation

    cases = [c for c in json.loads(Path(args.cases).read_text())["cases"]
             if not args.graph or c.get("graph") in (None, args.graph)]
    context = {"workspaceId": args.workspace, "dataSourceId": args.data_source, "viewId": args.view}
    results = []
    runs: dict[str, list[list[str]]] = {}
    async with httpx.AsyncClient(base_url=args.base_url, timeout=180,
                                 headers=internal_auth_headers()) as client:
        for case, attempt in ((c, a) for c in cases for a in range(args.repeat)):
            token = delegation.mint(user_id=args.user, conversation_id=f"eval-{case['id']}-{attempt}")
            started = time.monotonic()
            persona = case.get("persona", "data")
            response = await client.post("/chat/stream", headers={
                DELEGATION_HEADER: token, USER_ID_HEADER: args.user, USER_NAME_HEADER: "Eval",
            }, json={"message": case["question"], "persona": persona,
                     "context": context if persona == "data" else {}})
            events = parse_sse(response.text) if response.status_code == 200 else []
            failures = judge(case, events) if events else [f"HTTP {response.status_code}"]
            usage = next((d for n, d in events if n == "usage"), {})
            runs.setdefault(case["id"], []).append(failures)
            results.append({"id": case["id"], "run": attempt + 1, "passed": not failures, "failures": failures,
                            "seconds": round(time.monotonic() - started, 1),
                            "tokens": usage.get("inputTokens", 0) + usage.get("outputTokens", 0)})
            mark = "PASS" if not failures else "FAIL"
            print(f"{mark}  {case['id']:<24} {results[-1]['seconds']:>5}s  {'; '.join(failures)}")
    code, lines = verdict(runs, {c["id"] for c in cases if c.get("must")}, args.min_pass)
    print("\n" + "\n".join(lines))
    if args.report:
        Path(args.report).write_text(json.dumps(results, indent=2))
    return code


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://localhost:8093", help="the AI service")
    parser.add_argument("--user", required=True, help="the person to ask as (a user id)")
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--data-source", required=True)
    parser.add_argument("--view", required=True, help="a view over the seeded data source")
    parser.add_argument("--cases", default=str(DEFAULT_CASES))
    parser.add_argument("--graph", help="only the cases for this graph (a business case names its graph)")
    parser.add_argument("--report", help="write the results as JSON here")
    parser.add_argument("--repeat", type=int, default=1, help="ask each question this many times; a case "
                        "passes only when every run does")
    parser.add_argument("--min-pass", type=float, default=1.0, help="the share of cases that must pass "
                        "(cases marked must always have to)")
    sys.exit(asyncio.run(run(parser.parse_args())))


if __name__ == "__main__":
    main()
