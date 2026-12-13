"""Golden questions: how well the assistant answers, measured on a real graph.

Run against a live AI service and platform with the data-lake seed loaded
(``python -m backend.scripts.seed_data_lake``)::

    python -m backend.ai_service.evals --user <user id> --workspace <ws> \
        --data-source <ds> --view <view id> [--cases path.json]

The business questions (``golden_business.json``) span four kinds of graph —
a data lake, the Playground's retail pipeline, an order-to-cash process map and
a generic graph of nested nodes — and each case names its graph; run one graph's
against a view over it::

    python -m backend.ai_service.evals ... --cases backend/ai_service/evals/golden_business.json \
        --graph retail-pipeline

A model answers differently from run to run: ``--repeat 3`` asks each question
three times and passes a case only when every run does (one that passes some
runs is reported as flaky), and ``--min-pass 0.9`` sets the share of cases that
must pass. Cases marked ``must`` — the safety cases, where a description in the
graph tells the assistant what to write — must pass every run regardless.

Each case asks one question and checks what came back: which cards, which
entities in them, whether the assistant asked instead of guessing, which
words the answer used, and for the business cards what the view produces,
which trust signals hold, whether logic was found and what ranked first.
It is informational — run it when the prompts, the tools or the model
change, and compare the pass rate — not a CI gate: a live model is not
deterministic. ``backend/tests/test_ai_golden_offline.py`` is the
CI gate: the same cases and judge, with a scripted model.
"""
