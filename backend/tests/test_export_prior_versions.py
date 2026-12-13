"""Each exported row carries the earlier versions of its entity another environment can hold
(``priorVersions``), so the file merges where they came from:

  - newest first: its versions that arrived here with an import, then its versions at the view's
    earlier packages; never the version it is exported at, never twice;
  - read once per export (the graph's published imports) and once per page (what they made of its
    entities); a graph that never took an import reads nothing;
  - in NDJSON, JSON and Excel (a hidden, locked column), never in CSV, which reads none;
  - an Excel or CSV cell holding the list as JSON is read back as the list, and an import reads at
    most :data:`PRIORS_READ` of them.
"""
from __future__ import annotations

import io
import json
import zipfile

import pytest

from backend.app.services.versioning.import_export import stream
from backend.app.services.view_transfer.package import EARLIER_PACKAGES
from backend.app.services.versioning.import_export.formats import get_adapter
from backend.app.services.versioning.import_export.rowmodel import PRIORS_READ, column_order, normalize
from backend.tests.test_export_native_lines import _Snap, edge, node

_POINTS = {"br_main": [7, 3]}                      # the commits that published an import


class _Arrived(_Snap):
    """A snapshot whose published imports made the versions ``arrived`` gives, newest first."""

    def __init__(self, nodes, edges, arrived, points=_POINTS, page_size=2):
        super().__init__(nodes, edges, page_size)
        self._arrived, self._points = arrived, points
        self.points_read, self.asked = 0, []

    async def import_points(self, limit):
        self.points_read += 1
        assert limit == stream.IMPORT_POINTS
        return self._points

    async def arrived_versions(self, kind, entity_ids, points):
        ids = list(entity_ids)
        self.asked.append((kind, ids, points))
        return {e: self._arrived[e] for e in ids if e in self._arrived}


def _snap(points=_POINTS):
    return _Arrived(
        [node("a", {"urn": "urn:a", "entityType": "Table", "displayName": "a"}),
         node("b", {"urn": "urn:b", "entityType": "Table", "displayName": "b"})],
        [edge("e", "a", "b")],
        # Each one's version now is h_<id> (node()/edge()): it is never among its priors.
        {"a": ["a2", "a1"],
         "e": ["h_e", "e1"]},                     # arrived as it is now, and before
        points)


async def _records(snap, sel):
    return [r async for page in stream.record_pages(snap, sel) for r in page]


def _history():
    sel = stream.Selection.of()
    sel.history = True
    return sel


async def test_a_row_carries_what_arrived_then_its_packages():
    sel = _history()
    sel.priors = {"a": ["a1", "p9"], "e": ["e0"]}             # what the view's earlier packages held
    by = {r["entity_id"]: r for r in await _records(_snap(), sel)}
    assert by["a"]["priorVersions"] == ["a2", "a1", "p9"]
    assert "priorVersions" not in by["b"]
    assert by["e"]["priorVersions"] == ["e1", "e0"]
    assert all(r["baseVersion"] not in r.get("priorVersions", ()) for r in by.values())


async def test_the_imports_are_read_once_and_each_page_asks_for_its_own_entities():
    snap = _snap()
    await _records(snap, _history())
    assert snap.points_read == 1
    assert snap.asked == [("node", ["a", "b"], _POINTS), ("edge", ["e"], _POINTS)]


async def test_a_graph_that_never_took_an_import_reads_nothing_more():
    snap = _snap(points={})
    sel = _history()
    sel.priors = {"a": ["p9"]}
    by = {r["entity_id"]: r for r in await _records(snap, sel)}
    assert by["a"]["priorVersions"] == ["p9"] and "priorVersions" not in by["e"]
    assert snap.asked == []
    assert all("priorVersions" not in r for r in await _records(_snap(points={}), _history()))


async def test_without_history_nothing_is_read():
    snap = _snap()
    assert all("priorVersions" not in r for r in await _records(snap, stream.Selection.of()))
    assert snap.points_read == 0 and snap.asked == []


async def _file(fmt):
    sel = stream.Selection.of()
    sel.history = fmt in stream.PRIOR_FORMATS
    body = stream.write_export(lambda placed=True: stream.record_pages(_snap(), sel), fmt=fmt)
    return b"".join([chunk async for chunk in body])


async def _read(fmt, blob):
    async def body():
        yield blob
    return [normalize(r, r["kind"]) async for r in get_adapter(fmt).parse(body())]


@pytest.mark.parametrize("fmt", ["ndjson", "json", "xlsx"])
async def test_every_format_but_csv_carries_them_and_reads_them_back(fmt):
    assert fmt in stream.PRIOR_FORMATS
    by = {r["entity_id"]: r for r in await _read(fmt, await _file(fmt))}
    assert by["a"]["priorVersions"] == ["a2", "a1"] and by["e"]["priorVersions"] == ["e1"]
    assert "priorVersions" not in by["b"]


async def test_a_csv_has_no_such_column():
    blob = await _file("csv")
    assert "csv" not in stream.PRIOR_FORMATS and b"priorVersions" not in blob
    assert all("priorVersions" not in r for r in await _read("csv", blob))


async def test_a_workbook_hides_and_locks_the_column_right_after_base_version():
    book = zipfile.ZipFile(io.BytesIO(await _file("xlsx")))
    sheets = [n for n in book.namelist() if n.startswith("xl/worksheets/sheet")]
    nodes = next(book.read(n).decode() for n in sheets if ">priorVersions<" in book.read(n).decode()
                 and ">displayName<" in book.read(n).decode())
    header = nodes.split('<row r="1">', 1)[1].split("</row>", 1)[0]
    cells = [c.split("</t>", 1)[0].rsplit(">", 1)[-1] for c in header.split("<c ")[1:]]
    at = cells.index("priorVersions")
    assert cells[at - 1] == "baseVersion"
    assert f'<col min="{at + 1}" max="{at + 1}"' in nodes
    col = nodes.split(f'<col min="{at + 1}" max="{at + 1}"', 1)[1].split("/>", 1)[0]
    assert 'hidden="1"' in col
    assert 'hidden="1"' not in nodes.split(f'<col min="{at}" max="{at}"', 1)[1].split("/>", 1)[0]
    guide = next(book.read(n).decode() for n in sheets if "How to edit this workbook" in book.read(n).decode())
    assert "A hidden column, priorVersions" in guide


def test_a_cell_holding_the_list_as_json_is_read_as_the_list():
    row = normalize({"kind": "node", "urn": "urn:x", "baseVersion": "h3",
                     "priorVersions": json.dumps(["h2", "h1"])}, "node")
    assert row["priorVersions"] == ["h2", "h1"]
    assert "priorVersions" not in normalize({"kind": "node", "urn": "urn:x", "priorVersions": "h1"}, "node")


def test_an_import_reads_only_the_newest_of_an_oversized_list():
    many = [f"h{i}" for i in range(PRIORS_READ * 4)]
    row = normalize({"kind": "node", "urn": "urn:x", "baseVersion": "hx", "priorVersions": many}, "node")
    assert row["priorVersions"] == many[:PRIORS_READ]
    assert PRIORS_READ >= stream.IMPORT_POINTS + EARLIER_PACKAGES   # never fewer than an export writes


def test_the_column_follows_base_version_only_when_a_row_carries_it():
    cols = column_order([{"kind": "node", "entity_id": "a", "baseVersion": "h", "priorVersions": ["x"]}])
    assert cols[cols.index("baseVersion") + 1] == "priorVersions"
    assert "priorVersions" not in column_order([{"kind": "node", "entity_id": "a", "baseVersion": "h"}])
