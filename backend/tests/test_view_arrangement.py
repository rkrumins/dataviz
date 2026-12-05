"""``PUT /api/v1/views/{id}/arrangement`` — a Graph view's default arrangement on the new Graph
canvas (``graphExplorerEnabled``): written whole or cleared; refused off its switch, to a reader
who can't edit the view, and in a shape or size it can't hold; nothing else of the view changes,
and a settings save built from an older copy of the view keeps it."""
import time

import pytest
from httpx import AsyncClient

from backend.app.services import view_access
from backend.app.services.feature_flags import feature_flags

LAYERS = [{"id": "l1", "name": "Layer 1", "entityTypes": [], "order": 0}]
ARRANGEMENT = {
    "v": 1,
    "arrangement": "nested",
    "directions": {"nested": "LR", "tree": "TB"},
    "expanded": ["d:0", "d:0/s:1"],
    "scope": [],
    "windows": {"d:0": 36},
    "pins": {"nested": {"d:0>d:0/s:1": {"x": 40, "y": 12.5}}},
    "viewport": {"x": -120, "y": 40, "zoom": 0.8},
    "savedAt": "2026-12-01T09:00:00Z",
}


def flags(**values):
    feature_flags._cache = {**(feature_flags._cache or {}), **values}
    feature_flags._cache_ts = time.monotonic()


@pytest.fixture()
def on():
    flags(graphExplorerEnabled=True)
    yield
    flags(graphExplorerEnabled=False)


async def graph_view(client: AsyncClient) -> dict:
    ws = await client.post("/api/v1/admin/workspaces", json={"name": "Arrangement WS", "dataSources": []})
    assert ws.status_code == 201, ws.text
    resp = await client.post("/api/v1/views/", json={
        "name": "Estate", "workspaceId": ws.json()["id"], "viewType": "graph", "visibility": "workspace",
        "config": {"layout": {"type": "graph", "referenceLayout": {"layers": LAYERS, "assignments": {}}}},
    })
    assert resp.status_code == 201, resp.text
    return resp.json()


def put(client: AsyncClient, view_id: str, arrangement):
    return client.put(f"/api/v1/views/{view_id}/arrangement", json={"arrangement": arrangement})


async def test_it_round_trips(test_client, on):
    view = await graph_view(test_client)
    resp = await put(test_client, view["id"], ARRANGEMENT)
    assert resp.status_code == 200, resp.text
    assert resp.json()["config"]["layout"]["graphArrangement"] == ARRANGEMENT
    read = (await test_client.get(f"/api/v1/views/{view['id']}")).json()
    assert read["config"]["layout"]["graphArrangement"] == ARRANGEMENT


async def test_it_keeps_the_flow_arrangement(test_client, on):
    view = await graph_view(test_client)
    flow = {**ARRANGEMENT, "arrangement": "flow"}
    resp = await put(test_client, view["id"], flow)
    assert resp.status_code == 200, resp.text
    assert resp.json()["config"]["layout"]["graphArrangement"]["arrangement"] == "flow"


async def test_null_clears_it(test_client, on):
    view = await graph_view(test_client)
    assert (await put(test_client, view["id"], ARRANGEMENT)).status_code == 200
    resp = await put(test_client, view["id"], None)
    assert resp.status_code == 200, resp.text
    assert "graphArrangement" not in resp.json()["config"]["layout"]


async def test_nothing_else_of_the_view_changes(test_client, on):
    view = await graph_view(test_client)
    resp = await put(test_client, view["id"], ARRANGEMENT)
    body = resp.json()
    assert body["name"] == "Estate"
    assert body["config"]["layout"]["type"] == "graph"
    assert body["config"]["layout"]["referenceLayout"]["layers"][0]["id"] == "l1"


async def test_a_settings_save_from_an_older_copy_keeps_it(test_client, on):
    view = await graph_view(test_client)
    stale = view["config"]                     # read before the arrangement was set
    assert (await put(test_client, view["id"], ARRANGEMENT)).status_code == 200
    # The settings wizard rebuilds `layout` whole, from the copy it read.
    resp = await test_client.put(f"/api/v1/views/{view['id']}", json={
        "name": "Estate, renamed", "config": {**stale, "layout": {"type": "graph"}},
    })
    assert resp.status_code == 200, resp.text
    assert resp.json()["config"]["layout"]["graphArrangement"] == ARRANGEMENT
    assert resp.json()["name"] == "Estate, renamed"


async def test_it_is_refused_off_its_switch(test_client):
    flags(graphExplorerEnabled=False)
    view = await graph_view(test_client)
    resp = await put(test_client, view["id"], ARRANGEMENT)
    assert resp.status_code == 403
    assert resp.json()["detail"]["feature"] == "graphExplorerEnabled"


async def test_it_is_refused_to_a_reader_who_can_not_edit_the_view(test_client, on, monkeypatch):
    view = await graph_view(test_client)
    monkeypatch.setenv("RBAC_ENFORCE_VIEWS", "1")

    async def read_only(*_args, **_kwargs):
        return False

    monkeypatch.setattr(view_access, "can_edit_view", read_only)
    resp = await put(test_client, view["id"], ARRANGEMENT)
    assert resp.status_code == 403
    assert "workspace:view:edit" in resp.text


async def test_an_unknown_view_is_not_found(test_client, on):
    assert (await put(test_client, "no-such-view", ARRANGEMENT)).status_code == 404


@pytest.mark.parametrize("change", [
    {"arrangement": "grid"},
    {"directions": {"nested": "RL"}},
    # Flow lays itself out: it keeps no direction and no cards placed by hand.
    {"directions": {"flow": "LR"}},
    {"pins": {"flow": {"a>b": {"x": 0, "y": 0}}}},
    {"viewport": {"x": 0, "y": 0, "zoom": 9}},
    {"windows": {"d:0": 0}},
    {"expanded": [f"d:{i}" for i in range(5001)]},
    {"expanded": [""]},
    {"v": 2},
    {"somethingElse": True},
])
async def test_a_shape_it_can_not_hold_is_refused(test_client, on, change):
    view = await graph_view(test_client)
    resp = await put(test_client, view["id"], {**ARRANGEMENT, **change})
    assert resp.status_code == 422, resp.text


async def test_a_pin_off_the_board_is_refused(test_client, on):
    # A browser writes a position that ran off to infinity as null (JSON has no infinity).
    view = await graph_view(test_client)
    resp = await put(test_client, view["id"], {**ARRANGEMENT, "pins": {"nested": {"a>b": {"x": None, "y": 0}}}})
    assert resp.status_code == 422, resp.text


async def test_one_too_big_to_keep_is_refused(test_client, on):
    view = await graph_view(test_client)
    long_ids = [f"urn:li:dataset:(urn:li:dataPlatform:snowflake,estate.zone.table_{i:05d},PROD)" for i in range(4000)]
    resp = await put(test_client, view["id"], {**ARRANGEMENT, "expanded": long_ids})
    assert resp.status_code == 422
    assert "KB" in resp.text
