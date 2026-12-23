"""The order the server pages entities in, held to the vectors the board's sort is held to
(``tests/fixtures/server_order_vectors.json``; the board's ``model/serverOrder.ts``): FalkorDB's
``ORDER BY displayName, urn`` and the provider's ``_keyset_sort`` over a page compare names code
point by code point, then urns, and put an entity with no name last. The board keeps this order so
a container's window is a prefix of the pages it asked for."""
import json
import random
from pathlib import Path
from types import SimpleNamespace

from backend.app.providers.falkordb_provider import _keyset_sort

ORDER = json.loads((Path(__file__).parent / "fixtures" / "server_order_vectors.json")
                   .read_text(encoding="utf-8"))["order"]


def test_the_provider_sorts_the_vectors_as_they_stand():
    entities = [SimpleNamespace(urn=e["urn"], display_name=e["name"]) for e in ORDER]
    for seed in range(20):
        shuffled = entities[:]
        random.Random(seed).shuffle(shuffled)
        assert [e.urn for e in _keyset_sort(shuffled, "asc")] == [e["urn"] for e in ORDER]


def test_the_vectors_hold_what_the_board_must_get_right():
    names = [e["name"] for e in ORDER]
    at = names.index
    assert at("Account") < at("Accounts") < at("account")         # capitals first; a name before
    assert at("T10") < at("t2") and at("a10") < at("a2")          # what it starts; digits one by one
    assert at("e") < at("é") < at("f") < at("z") < at("é")   # no folding, no normalising
    assert at("x") < at("x￿") < at("x\U0001f600")      # past U+FFFF after U+E000-U+FFFF,
    assert "x" < "x\U0001f600"                              # as Python compares; UTF-16 units
    assert "x\U0001f600".encode("utf-16-be") < "x".encode("utf-16-be")   # (JavaScript's) would not
    same = [e["urn"] for e in ORDER if e["name"] == "same"]
    assert same == sorted(same) and same[0].endswith("")    # one name: by urn, as code points
    assert all(e["name"] is None for e in ORDER[-3:]) and ORDER[-3]["urn"] == "urn:a:none"
    assert len({e["urn"] for e in ORDER}) == len(ORDER)
