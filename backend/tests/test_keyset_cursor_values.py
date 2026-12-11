"""A page at a cursor compares the name and identity taken as values, never the node's own name:
a range on that is answered from the name's range index (every indexed label has one,
``index_policy``), and FalkorDB 4.18 answers a string range there wrongly — repeating names before
the cursor and dropping names after it (``integration/test_keyset_pages_live.py``). The top level
and a layer's pages, in every form each sends."""
import asyncio
import re

import pytest

from backend.app.providers.falkordb_provider import FalkorDBProvider, _encode_keyset_cursor
from backend.app.services.versioning.board_helpers import STAMP_READ

#: A range on a node's own name: what its range index would answer.
NAME_RANGE = re.compile(r"\b[a-z]+\.displayName\s*[<>]")
VALUES = "WITH n, n.displayName AS name, n.urn AS u WHERE "


class _Result:
    result_set = []


def _provider(vocabulary=None):
    """A provider whose reads answer nothing and are kept in ``sent``; ``vocabulary`` the labels
    ``ensure_indices`` indexed (a layer's pages read their union)."""
    p = FalkorDBProvider(host="x", graph_name="keyset-values")

    async def _noop():
        return None

    async def _ro(cypher, params=None, timeout=None, op=None):
        if cypher != STAMP_READ:        # the board helpers' stamp: none here
            p.sent.append(cypher)
        return _Result()

    p._ensure_connected = _noop
    p._ro_query = _ro
    p.sent = []
    p.set_containment_edge_types(["HAS"], from_ontology=True)
    p._indexed_entity_type_ids = vocabulary
    return p


def _cursor(direction, legacy=False):
    return "n0" if legacy else _encode_keyset_cursor("n0", "u0", direction)


def _compared(direction, legacy=False):
    cmp = "<" if direction == "desc" else ">"
    return (f"{VALUES}name {cmp} $cursorName" if legacy
            else f"{VALUES}(name {cmp} $cursorName OR (name = $cursorName AND u {cmp} $cursorUrn))")


CASES = [("asc", False), ("desc", False), ("asc", True)]


@pytest.mark.parametrize("types", [None, ["Tbl", "Col"]], ids=["every node", "named types"])
@pytest.mark.parametrize("direction,legacy", CASES, ids=["asc", "desc", "legacy"])
@pytest.mark.parametrize("counted", [True, False], ids=["counted", "uncounted"])
def test_the_top_level_at_a_cursor_compares_values(types, direction, legacy, counted):
    p = _provider()
    asyncio.run(p.get_top_level_or_orphan_nodes(entity_types=types, cursor=_cursor(direction, legacy),
                                                sort_direction=direction, include_child_count=counted,
                                                search_query="x"))
    page, count = p.sent
    assert not NAME_RANGE.search(page), page
    assert page.count(_compared(direction, legacy)) == (len(types) if types else 1), page
    assert "AS name" not in count and "cursorName" not in count, count


@pytest.mark.parametrize("vocabulary", [None, ["Tbl", "Col"]], ids=["every node", "indexed labels"])
@pytest.mark.parametrize("direction,legacy", CASES, ids=["asc", "desc", "legacy"])
def test_a_layer_at_a_cursor_compares_values(vocabulary, direction, legacy):
    p = _provider(vocabulary)
    asyncio.run(p.get_nodes_by_layer("L1", cursor=_cursor(direction, legacy), sort_direction=direction))
    (page,) = p.sent
    assert not NAME_RANGE.search(page), page
    assert page.count(f"WHERE n.layerAssignment = $lid {_compared(direction, legacy)}") == (
        len(vocabulary) if vocabulary else 1), page


def test_a_first_page_is_read_as_before():
    p = _provider(["Tbl"])
    asyncio.run(p.get_top_level_or_orphan_nodes(entity_types=["Tbl"]))
    asyncio.run(p.get_nodes_by_layer("L1"))
    assert p.sent and all("AS name" not in q for q in p.sent), p.sent
