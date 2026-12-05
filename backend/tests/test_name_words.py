"""A name's words (``backend/common/name_words.py``), held to the vectors the front end's twin
(``frontend/src/lib/nameWords.ts``) is held to."""
import json
from pathlib import Path

import pytest

from backend.common.name_words import name_words, words_field

VECTORS = json.loads((Path(__file__).parent / "fixtures" / "name_words_vectors.json")
                     .read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", VECTORS, ids=lambda c: repr(c["text"]))
def test_words_and_field_match_the_shared_vectors(case):
    assert name_words(case["text"]) == case["words"]
    assert words_field(case["text"]) == case["field"]


def test_the_vectors_cover_what_the_splitter_promises():
    texts = {c["text"] for c in VECTORS}
    for needed in ("ledger_entries", "createdAt", "HTTPServer", "customerID2024", "T10",
                   "café_au_lait", "数据表Table", "📦 shipments", "orders\U0001D400Q", "", None):
        assert needed in texts


def test_the_field_keeps_each_word_once_in_order():
    assert words_field("dim_customer_dim") == "dim customer"
    assert name_words("dim_customer_dim") == ["dim", "customer", "dim"]
