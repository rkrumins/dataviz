"""A name's words (``backend/common/name_words.py``), held to the vectors the front end's twin
(``frontend/src/lib/nameWords.ts``) is held to."""
import json
from pathlib import Path

import pytest

from backend.common.name_words import (
    name_word_spans,
    name_words,
    query_words,
    starts_words,
    words_field,
    words_refusal,
)

VECTORS = json.loads((Path(__file__).parent / "fixtures" / "name_words_vectors.json")
                     .read_text(encoding="utf-8"))
#: What a search by words finds, held to the same cases as the front end's twin (``startsWords``).
SEARCH_VECTORS = json.loads((Path(__file__).parent / "fixtures" / "name_words_search_vectors.json")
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


@pytest.mark.parametrize("case", VECTORS, ids=lambda c: repr(c["text"]))
def test_each_word_is_where_its_span_says(case):
    """A match is highlighted where the word sits: each span is one run of the text, in order,
    and lower-cased is the word."""
    text = case["text"] or ""
    spans = name_word_spans(case["text"])
    assert [text[a:b].lower() for a, b in spans] == case["words"]
    assert all(a < b <= c for (a, b), (c, _) in zip(spans, spans[1:]))


def test_a_query_is_split_as_a_name_is_each_word_once():
    assert query_words("Ledger ledger_ENTRIES") == ["ledger", "entries"]
    assert query_words("  -- ") == [] and query_words(None) == []


def test_every_word_looked_for_must_start_a_word_of_the_name():
    words = name_words("general_ledger_entries")
    assert starts_words(words, ["ledg", "ent"])
    assert starts_words(words, ["entries", "general"])           # in any order
    assert not starts_words(words, ["edger"])                    # inside a word: no
    assert not starts_words(words, ["ledger", "orders"])         # every one of them
    assert not starts_words(words, [])                           # nothing looked for: nothing


def test_words_are_looked_for_in_names_only_whatever_their_case():
    assert words_refusal("name", False) is None
    assert "names only" in words_refusal("any", False)
    assert "names only" in words_refusal(None, False)
    assert "whatever their case" in words_refusal("name", True)


@pytest.mark.parametrize("case", SEARCH_VECTORS, ids=lambda c: c["why"])
def test_a_search_by_words_finds_a_name_as_the_shared_cases_say(case):
    assert starts_words(name_words(case["name"]), query_words(case["query"])) is case["hit"]
