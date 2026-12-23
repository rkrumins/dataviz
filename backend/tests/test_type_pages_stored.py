"""A type's pages in the order the store keeps it (R6.3e): ascending internal id from a cursor,
read a window of ids at a time, for a type too large to sort by name on every page. Asked for in
``NodeQuery.order``; where that order can't serve the query (a search, a filter, a type under two
labels, a later page without its cursor, a draft with changes, a store without it) the page is by
name and says so.

No infra: FalkorDB's statements are answered by a store held in memory. Their plans are pinned in
test_board_query_plans.py, and the pages against FalkorDB itself in
integration/test_type_pages_stored_live.py."""
import asyncio
import bisect

import pytest
from httpx import AsyncClient

from backend.app.providers import falkordb_provider as fp
from backend.app.providers.draft_overlay_provider import DraftOverlayProvider
from backend.app.providers.falkordb_provider import CursorMismatchError, FalkorDBProvider
from backend.common.models.graph import GraphNode, NodePage, NodeQuery


def _run(coro):
    return asyncio.run(coro)


class _Result:
    def __init__(self, rows):
        self.result_set = rows


class _Store:
    """Tables at the internal ids ``tables``, and nodes of other types at every other id up to
    ``top``: it answers what a stored page sends (the count, the windows, the seek past an id), and
    by-name reads with nothing. ``counted`` overrides the count, as one taken before an edit."""

    def __init__(self, tables, top, counted=None):
        self.tables, self.top, self.counted = sorted(tables), top, counted
        self.asked = []

    async def ro(self, cypher, params=None, *, timeout=None, op=None):
        params = dict(params or {})
        self.asked.append((op, cypher, params))
        if op == "nodes.count":
            held = len(self.tables) if "(n:Table)" in cypher else 0
            return _Result([[held if self.counted is None else self.counted]])
        if op == "nodes.end":
            return _Result([[params["id"] + 1]] if params["id"] < self.top else [])
        if op == "nodes.query":
            return _Result([])
        assert op == "nodes.page" and "(n:Table)" in cypher, (op, cypher)
        lo = bisect.bisect_right(self.tables, params["after"])
        hi = bisect.bisect_right(self.tables, params["upto"])
        counted = not cypher.endswith("RETURN n, ID(n)")
        return _Result([[{"urn": f"urn:t:{i}", "entityType": "Table", "displayName": f"t{i}"}, i,
                         *([i % 3] if counted else [])]
                        for i in self.tables[lo:hi][:params["need"]]])

    def sent(self, op):
        return [(c, p) for o, c, p in self.asked if o == op]

    def widths(self):
        return [p["upto"] - p["after"] for _, p in self.sent("nodes.page")]


def _falkor(tables, top, *, counted=None, stored_counts=False):
    p = FalkorDBProvider(host="x", graph_name="g")
    store = _Store(tables, top, counted)

    async def _connected():
        return None

    async def _trusted(types):
        return stored_counts

    p._ensure_connected = _connected
    p._stored_counts = _trusted
    p._ro_query = store.ro
    p._extract_node_from_result = lambda n: GraphNode(**n)
    p.set_containment_edge_types(["CONTAINS"], from_ontology=True)
    return p, store


def _page(p, cursor=None, *, limit=50, offset=0, **kw):
    return _run(p.get_nodes_page(NodeQuery(entityTypes=["Table"], order="stored", cursor=cursor,
                                           offset=offset, limit=limit, **kw)))


def _every_page(p, limit):
    pages, cursor, offset = [], None, 0
    while True:
        page = _page(p, cursor, limit=limit, offset=offset)
        pages.append(page)
        if not page.has_more:
            return pages
        cursor, offset = page.next_cursor, page.next_offset


def _ids(page):
    return [int(n.urn.rsplit(":", 1)[1]) for n in page.nodes]


# ── FalkorDB ─────────────────────────────────────────────────────────────────────────────────

def test_the_pages_list_every_entity_of_the_type_once_in_stored_order():
    # A dense run, a gap of 50,000 other nodes, then tables a thousand ids apart.
    tables = [*range(100), *range(50_100, 80_000, 997)]
    p, _ = _falkor(tables, top=90_000)
    pages = _every_page(p, limit=40)
    assert [i for page in pages for i in _ids(page)] == tables
    assert all(page.order == "stored" for page in pages)
    assert [page.total_count for page in pages] == [len(tables)] + [None] * (len(pages) - 1)
    assert [page.next_offset for page in pages] == [min(40 * k, len(tables)) for k in range(1, len(pages) + 1)]
    assert all(page.nodes for page in pages[:-1])
    assert pages[-1].next_cursor is None and all(page.next_cursor for page in pages[:-1])


def test_a_page_full_in_its_first_window_reads_one_window_and_never_seeks_the_end():
    p, store = _falkor(range(10_000), top=10_000)
    page = _page(p)
    assert _ids(page) == list(range(50)) and page.has_more and page.next_cursor == "s1.49.50"
    assert [op for op, _, _ in store.asked] == ["nodes.count", "nodes.page"]


def test_a_window_that_comes_back_short_is_read_to_its_end_and_the_next_spans_four_times_as_many():
    p, store = _falkor(range(0, 200_000, 5_000), top=200_000)
    page = _page(p, limit=10)
    assert _ids(page) == list(range(0, 50_000, 5_000))
    assert store.widths() == [4_096, 16_384, 65_536]
    # Each window but the last ended short of the page and was read to its end: the next one
    # starts where it ended. The page ends at its last table, which the next page starts after.
    assert [p["after"] for _, p in store.sent("nodes.page")] == [-1, 4_095, 20_479]
    assert page.next_cursor == "s1.45000.10"
    # The last window's rows are never sorted past the page: it asks for what the page lacks.
    assert [p["need"] for _, p in store.sent("nodes.page")] == [10, 9, 5]


def test_the_count_ends_the_list_without_reading_to_the_end_of_the_store():
    p, store = _falkor(range(10), top=5_000_000)
    page = _page(p)
    assert _ids(page) == list(range(10)) and not page.has_more and page.next_cursor is None
    assert store.widths() == [4_096] and store.sent("nodes.end") == []


def test_the_end_of_the_store_ends_a_list_its_count_says_is_longer():
    # Counted at 12 before two were removed (or listed short by one made behind the cursor):
    # the pages read on to the end of the store, and end there.
    p, store = _falkor(range(0, 100_000, 10_000), top=100_000, counted=12)
    pages = _every_page(p, limit=50)
    assert [i for page in pages for i in _ids(page)] == list(range(0, 100_000, 10_000))
    assert not pages[-1].has_more and store.sent("nodes.end")[-1][1] == {"id": 348_159}


def test_a_page_goes_back_with_what_it_has_past_its_span_and_never_empty_while_more_remain():
    # Five tables, three million other nodes, ten more tables.
    tables = [*range(5), *range(3_000_000, 3_000_010)]
    p, store = _falkor(tables, top=4_000_000)
    first = _page(p, limit=10)
    assert _ids(first) == list(range(5)) and first.has_more
    assert sum(store.widths()) >= fp._STORED_SPAN
    # The next page reads on past its span until it finds one: it doesn't come back empty.
    second = _page(p, first.next_cursor, limit=10, offset=first.next_offset)
    assert _ids(second) == list(range(3_000_000, 3_000_010)) and not second.has_more
    assert second.next_offset == 15


def test_a_type_already_listed_whole_answers_at_once():
    p, store = _falkor(range(3), top=10)
    page = _page(p, "s1.2.3", offset=3)
    assert page.nodes == [] and not page.has_more and page.total_count is None
    assert store.sent("nodes.page") == []


@pytest.mark.parametrize("trusted, include, counted", [
    (True, True, "LIMIT $need RETURN n, ID(n), n.gxCc"),
    # Each child once, however many containment relationships reach it; the rows put back in id
    # order after the count, which reorders them (R7.1).
    (False, True, "LIMIT $need OPTIONAL MATCH (n)-[:CONTAINS]->(child) WITH n, count(DISTINCT child) AS "
                  "childCount ORDER BY ID(n) RETURN n, ID(n), childCount"),
    (True, False, "LIMIT $need RETURN n, ID(n)"),
])
def test_child_counts_are_read_as_get_nodes_reads_them_after_the_limit(trusted, include, counted):
    p, store = _falkor(range(5), top=5, stored_counts=trusted)
    page = _page(p, includeChildCount=include)
    [(cypher, _)] = store.sent("nodes.page")
    assert cypher.endswith(counted)
    assert cypher.startswith("MATCH (n:Table) WHERE ID(n) > $after AND ID(n) <= $upto "
                             "WITH n ORDER BY ID(n) LIMIT $need ")
    assert [n.child_count for n in page.nodes] == ([i % 3 for i in range(5)] if include else [None] * 5)


@pytest.mark.parametrize("query", [
    dict(searchQuery="t1"),
    dict(tags=["pii"]),
    dict(offset=50),                                         # a later page without its cursor
    dict(entityTypes=["Table", "View"]),
])
def test_a_query_the_stored_order_cant_serve_is_read_by_name_and_says_so(query):
    p, store = _falkor(range(5), top=5)
    page = _run(p.get_nodes_page(NodeQuery(**{"entityTypes": ["Table"], "order": "stored", "limit": 50,
                                               **query})))
    assert page.order == "name" and page.next_cursor is None
    assert store.sent("nodes.page") == [] and store.sent("nodes.query")


def test_a_type_the_key_holds_under_two_labels_is_read_by_name():
    p, store = _falkor(range(5), top=5)
    p.set_source_type_aliases({}, {"TABLE": ["Table", "TABLE"]})
    assert _page(p).order == "name" and store.sent("nodes.page") == []


def test_a_page_asked_by_name_ignores_a_cursor():
    p, store = _falkor(range(5), top=5)
    page = _run(p.get_nodes_page(NodeQuery(entityTypes=["Table"], cursor="s1.2.3", limit=50)))
    assert page.order == "name" and store.sent("nodes.page") == []


@pytest.mark.parametrize("cursor", ["", "s1", "s1.x.0", "s2.5.0", "s1.-2.0", "s1.5.-1", "s1.05.0",
                                    "s1.5.0.1", "s1.5.0 "])
def test_a_cursor_that_cant_be_read_is_refused(cursor):
    p, _ = _falkor(range(5), top=5)
    with pytest.raises(CursorMismatchError):
        _page(p, cursor)


def test_a_cursor_says_where_the_next_page_starts():
    for after, listed in ((-1, 0), (0, 1), (123_456_789, 50)):
        assert fp._decode_stored_cursor(fp._encode_stored_cursor(after, listed)) == (after, listed)


# ── a draft over main ────────────────────────────────────────────────────────────────────────

class _Main:
    def __init__(self):
        self.asked = []

    def set_containment_edge_types(self, *a, **k):
        pass

    async def get_nodes_page(self, query):
        self.asked.append(query)
        stored = query.order == "stored"
        return NodePage(nodes=[], hasMore=True, nextOffset=(query.offset or 0) + 50,
                        order="stored" if stored else "name", nextCursor="s1.9.50" if stored else None)


class _Svc:
    def __init__(self, delta):
        self._delta, self._version = delta, object()

    async def overlay_version(self, *, graph_id, branch_id):
        return (self._version,)

    async def branch_overlay_delta(self, *, graph_id, branch_id):
        return self._delta

    async def overlay_payloads(self, *, graph_id, branch_id, entity_ids):
        return []


def _draft(main, changed):
    delta = {"nodesUpsert": [{"urn": "v1", "entityType": "View", "displayName": "v1"}] if changed else [],
             "nodesNew": ["v1"] if changed else [], "nodesRemove": [], "edgesUpsert": [], "edgesRemove": []}
    return DraftOverlayProvider(main, svc=_Svc(delta), graph_id="g", branch_id="d")


def test_a_draft_without_changes_pages_as_main_keeps_it():
    main = _Main()
    page = _run(_draft(main, changed=False).get_nodes_page(
        NodeQuery(entityTypes=["Table"], order="stored", cursor="s1.4.50", offset=50, limit=50)))
    assert page.order == "stored" and page.next_cursor == "s1.9.50"
    assert main.asked[0].order == "stored" and main.asked[0].cursor == "s1.4.50"


def test_a_draft_with_changes_reads_main_by_name_and_says_so():
    main = _Main()
    page = _run(_draft(main, changed=True).get_nodes_page(
        NodeQuery(entityTypes=["Table"], order="stored", cursor="s1.4.50", offset=50, limit=50)))
    assert page.order == "name" and page.next_cursor is None
    assert (main.asked[0].order, main.asked[0].cursor, main.asked[0].offset) == (None, None, 50)


# ── the model, and POST /nodes/page ──────────────────────────────────────────────────────────

def test_a_query_without_an_order_keys_the_cache_as_before():
    from backend.app.api.v1.endpoints.graph import _node_query_cache_params

    plain = _node_query_cache_params(NodeQuery(entityTypes=["Table"], limit=50))
    assert "order" not in plain and "cursor" not in plain
    assert _node_query_cache_params(NodeQuery(entityTypes=["Table"], limit=50, order="stored")) != plain


def test_a_page_says_it_is_by_name_unless_it_says_otherwise():
    dumped = NodePage(nodes=[], hasMore=False, nextOffset=0).model_dump(by_alias=True)
    assert dumped["order"] == "name" and dumped["nextCursor"] is None


class _Engine:
    def __init__(self):
        self.provider = None
        self.answer = None

    async def get_nodes_page(self, query):
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.fixture
async def page_client(test_client: AsyncClient):
    from backend.app.main import app
    from backend.app.api.v1.endpoints.graph import get_context_engine

    engine = _Engine()

    async def _override():
        return engine

    app.dependency_overrides[get_context_engine] = _override
    yield test_client, engine
    app.dependency_overrides.pop(get_context_engine, None)


async def test_the_endpoint_serves_a_stored_page_with_its_cursor(page_client):
    client, engine = page_client
    engine.answer = NodePage(nodes=[], hasMore=True, nextOffset=50, order="stored", nextCursor="s1.99.50")
    resp = await client.post("/api/v1/test-ws/graph/nodes/page",
                             json={"query": {"entityTypes": ["Table"], "order": "stored", "limit": 50}})
    assert resp.status_code == 200, resp.text
    assert resp.json()["order"] == "stored" and resp.json()["nextCursor"] == "s1.99.50"


async def test_the_endpoint_refuses_a_cursor_that_cant_be_read(page_client):
    client, engine = page_client
    engine.answer = CursorMismatchError("a stored-order cursor that can't be read")
    resp = await client.post("/api/v1/test-ws/graph/nodes/page",
                             json={"query": {"entityTypes": ["Table"], "order": "stored", "cursor": "x"}})
    assert resp.status_code == 400, resp.text


async def test_the_endpoint_refuses_an_order_it_doesnt_know(page_client):
    client, _ = page_client
    resp = await client.post("/api/v1/test-ws/graph/nodes/page",
                             json={"query": {"entityTypes": ["Table"], "order": "newest"}})
    assert resp.status_code == 422, resp.text
