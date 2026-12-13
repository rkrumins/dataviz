"""Golden questions: how well the assistant answers, measured on a real graph.

Run against a live AI service and platform with the data-lake seed loaded
(``python -m backend.scripts.seed_data_lake``)::

    python -m backend.ai_service.evals --user <user id> --workspace <ws> \
        --data-source <ds> --view <view id> [--cases path.json]

The business questions (``golden_business.json``) span three kinds of graph —
a data lake, the Playground's retail pipeline, an order-to-cash process map —
and each case names its graph; run one graph's against a view over it::

    python -m backend.ai_service.evals ... --cases backend/ai_service/evals/golden_business.json \
        --graph retail-pipeline

Each case asks one question and checks what came back: which cards, which
entities in them, whether the assistant asked instead of guessing, which
words the answer used, and for the business cards what the view produces,
which trust signals hold, whether logic was found and what ranked first.
It is informational — run it when the prompts, the tools or the model
change, and compare the pass rate — not a CI gate: a live model is not
deterministic. ``backend/tests/test_ai_golden_offline.py`` is the
CI gate: the same cases and judge, with a scripted model.
"""
