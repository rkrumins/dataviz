"""Each exported row carries its entity's earlier versions (``priorVersions``), so the file merges
wherever it is imported:

  - newest first: the entity's own newest versions, then its versions at the view's earlier
    packages that aren't among them, then its first; never the version it is exported at, never twice;
  - in NDJSON, JSON and Excel (a hidden, locked column), never in CSV, which reads none;
  - an Excel or CSV cell holding the list as JSON is read back as the list.
"""
from __future__ import annotations

import io
import json
import zipfile

import pytest

from backend.app.services.versioning.import_export import stream
from backend.app.services.versioning.import_export.formats import get_adapter
from backend.app.services.versioning.import_export.rowmodel import column_order, normalize
from backend.tests.test_export_native_lines import _Snap, edge, node


class _History(_Snap):
    """A snapshot whose entities have the versions ``history`` gives: ``{eid: ([newest…], first)}``."""

    def __init__(self, nodes, edges, history, page_size=2):
        super().__init__(nodes, edges, page_size)
        self._history = history
        self.asked = []

    async def recent_versions(self, kind, entity_ids, limit):
        ids = list(entity_ids)
        self.asked.append((kind, ids, limit))
        return {e: self._history[e] for e in ids if e in self._history}


def _snap():
    return _History(
        [node("a", {"urn": "urn:a", "entityType": "Table", "displayName": "a"}),
         node("b", {"urn": "urn:b", "entityType": "Table", "displayName": "b"})],
        [edge("e", "a", "b")],
        # Each one's version now is h_<id> (node()/edge()): it is never among its priors.
        {"a": (["h_a", "a2", "a1"], "a0"),
         "b": (["h_b"], "h_b"),                    # one version: nothing earlier
         "e": (["h_e", "e1"], "e1")})              # its first is among its newest: once


async def _records(snap, sel):
    return [r async for page in stream.record_pages(snap, sel) for r in page]


async def test_a_row_carries_its_newest_versions_then_its_packages_then_its_first():
    sel = stream.Selection.of()
    sel.history = True
    sel.priors = {"a": ["a2", "p9"], "e": ["e0"]}              # what the view's earlier packages held
    by = {r["entity_id"]: r for r in await _records(_snap(), sel)}
    assert by["a"]["priorVersions"] == ["a2", "a1", "p9", "a0"]
    assert "priorVersions" not in by["b"]
    assert by["e"]["priorVersions"] == ["e1", "e0"]
    assert all(r["baseVersion"] not in r.get("priorVersions", ()) for r in by.values())


async def test_without_history_a_row_carries_only_its_packages_and_nothing_is_read():
    snap = _snap()
    sel = stream.Selection.of()
    sel.priors = {"a": ["p9"]}
    by = {r["entity_id"]: r for r in await _records(snap, sel)}
    assert by["a"]["priorVersions"] == ["p9"] and "priorVersions" not in by["e"]
    assert snap.asked == []
    assert all("priorVersions" not in r for r in await _records(_snap(), stream.Selection.of()))


async def test_each_page_asks_for_its_own_entities_and_the_set_limit():
    snap = _snap()
    sel = stream.Selection.of()
    sel.history = True
    await _records(snap, sel)
    assert snap.asked == [("node", ["a", "b"], stream.PRIOR_VERSIONS), ("edge", ["e"], stream.PRIOR_VERSIONS)]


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
    assert by["a"]["priorVersions"] == ["a2", "a1", "a0"] and by["e"]["priorVersions"] == ["e1"]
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


def test_the_column_follows_base_version_only_when_a_row_carries_it():
    cols = column_order([{"kind": "node", "entity_id": "a", "baseVersion": "h", "priorVersions": ["x"]}])
    assert cols[cols.index("baseVersion") + 1] == "priorVersions"
    assert "priorVersions" not in column_order([{"kind": "node", "entity_id": "a", "baseVersion": "h"}])
