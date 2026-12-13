"""xlsx adapter — round-trips the generic template through a real .xlsx workbook (Nodes + Edges
sheets), the strategic fix for flat-CSV column fragility. Kind comes from the SHEET (not a column),
identity columns are locked, and a stray value can't silently shift into _op. Needs openpyxl."""
import asyncio
import io

import openpyxl

from backend.app.services.versioning.import_export.formats import AT, get_adapter
from backend.app.services.versioning.import_export.rowmodel import cell_text


async def _one(b):
    yield b


async def _pieces(b, size):
    for i in range(0, len(b), size):
        yield b[i:i + size]


async def _run() -> None:
    ad = get_adapter("xlsx")
    records = [
        {"kind": "node", "entity_id": "n1", "urn": "urn:a", "entityType": "Table",
         "displayName": "Orders", "qualifiedName": "sales.orders", "prop.owner": "alice", "_op": ""},
        {"kind": "node", "entity_id": "n2", "urn": "urn:b", "entityType": "Column",
         "displayName": "id", "qualifiedName": "sales.orders.id", "prop.owner": "bob", "_op": ""},
        {"kind": "edge", "entity_id": "e1", "edgeType": "CONTAINS",
         "sourceQualifiedName": "sales.orders", "targetQualifiedName": "sales.orders.id",
         "source_entity_id": "n1", "target_entity_id": "n2", "_op": ""},
    ]
    cols = ["kind", "entity_id", "urn", "entityType", "displayName", "qualifiedName",
            "edgeType", "sourceQualifiedName", "targetQualifiedName", "source_entity_id",
            "target_entity_id", "prop.owner", "_op"]

    async def _recs():
        for r in records:
            yield r

    blob = b"".join([b async for b in ad.write(_recs(), columns=cols)])
    assert blob[:4] == b"PK\x03\x04", "xlsx must be a zip (PK header)"

    parsed = [r async for r in ad.parse(_one(blob))]
    nodes = [r for r in parsed if r.get("kind") == "node"]
    edges = [r for r in parsed if r.get("kind") == "edge"]
    assert len(nodes) == 2 and len(edges) == 1, (len(nodes), len(edges))
    assert nodes[0]["displayName"] == "Orders" and nodes[0]["prop.owner"] == "alice"
    assert nodes[0]["entity_id"] == "n1" and nodes[0]["urn"] == "urn:a"
    assert "edgeType" not in nodes[0], "edge-only columns must not leak into node rows"
    assert edges[0]["edgeType"] == "CONTAINS" and edges[0]["source_entity_id"] == "n1"

    # ---- list properties round-trip: a flat list in a string cell rendered by cell_text (as the
    #      writer does) parses back as the list; a bracketed non-JSON string stays a string and a
    #      typed (numeric) cell is untouched ----
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Nodes"
    ws.append(["entity_id", "prop.tags", "prop.mixed", "prop.label", "prop.count"])
    ws.append(["n1", cell_text(["a", "b"]), cell_text([1, 2.5, True, None]), cell_text("[draft]"), 3])
    out = io.BytesIO()
    wb.save(out)
    parsed = [r async for r in ad.parse(_one(out.getvalue()))]
    assert parsed == [{"entity_id": "n1", "prop.tags": ["a", "b"], "prop.mixed": [1, 2.5, True, None],
                       "prop.label": "[draft]", "prop.count": 3, "kind": "node"}], parsed

    # ---- an upload arrives in chunks: they are reassembled into the whole workbook ----
    assert [r async for r in ad.parse(_pieces(out.getvalue(), 997))] == parsed


def test_import_xlsx():
    asyncio.run(_run())


if __name__ == "__main__":
    asyncio.run(_run())
    print("import xlsx: OK")


def test_an_xlsx_round_trip_gives_every_property_back():
    """A record exported to a workbook and read back keeps every property as it was: a value a
    cell can't give back (a blank, padding, a removal token, text that reads as a list, a control
    character, a padded name) travels in properties_json, and Excel keeps numbers and booleans."""
    from backend.app.services.versioning.import_export.rowmodel import (
        column_order, denormalize_edge, denormalize_node, normalize)

    props = {"empty": "", "spaces": "  ", "padded": " x ", "token": "\\N", "listy": "[1,2]",
             "cr": "a\rb", "ctl": "a\x01b", " padded key ": "v", "my prop": "val1", "n": 5,
             "flag": True, "list": ["a", "b"], "draft": "[draft]", "naïve ü": "x"}
    records = [{"kind": "node", **denormalize_node("n1", "h1", {"urn": "urn:x", "properties": props})},
               {"kind": "edge", **denormalize_edge("e1", "h2", {"edgeType": "T", "properties": props})}]

    async def _go():
        ad = get_adapter("xlsx")

        async def _recs():
            for r in records:
                yield r

        blob = b"".join([b async for b in ad.write(_recs(), columns=column_order(records))])
        return [r async for r in ad.parse(_one(blob))]

    parsed = asyncio.run(_go())
    assert [normalize(r, r["kind"])["properties"] for r in parsed] == [props, props]


def test_a_workbook_is_read_a_page_at_a_time_off_the_event_loop(monkeypatch):
    """An import reads a workbook ``size`` rows at a time (``parse_pages``), each page in a worker
    thread: a sheet read whole on the loop held all its rows at once and stalled every other job of
    the worker for as long as openpyxl took (about 25 s for 200,000 rows). The pages hold what
    ``parse`` gives, the Nodes sheet's then the Edges sheet's, each row with its sheet's kind."""
    import threading

    from backend.app.services.versioning.import_export import xlsx_adapter

    wb = openpyxl.Workbook()
    nodes = wb.active
    nodes.title = "Nodes"
    nodes.append(["entity_id", "urn"])
    for i in range(5):
        nodes.append([f"n{i}", f"urn:{i}"])
    edges = wb.create_sheet("Edges")
    edges.append(["entity_id", "source_entity_id", "target_entity_id"])
    for i in range(3):
        edges.append([f"e{i}", f"n{i}", f"n{i + 1}"])
    out = io.BytesIO()
    wb.save(out)
    blob = out.getvalue()

    read_on = []
    take = xlsx_adapter._take

    def taking(records, size):
        read_on.append(threading.current_thread() is threading.main_thread())
        return take(records, size)
    monkeypatch.setattr(xlsx_adapter, "_take", taking)

    async def _go():
        ad = get_adapter("xlsx")
        pages = [page async for page in ad.parse_pages(_one(blob), 2, at=True)]
        return pages, [r async for r in ad.parse(_one(blob), at=True)]

    pages, whole = asyncio.run(_go())
    assert [len(p) for p in pages] == [2, 2, 1, 2, 1], "each sheet in pages of 2"
    assert [r["kind"] for p in pages for r in p] == ["node"] * 5 + ["edge"] * 3
    assert [r["entity_id"] for p in pages for r in p] == [f"n{i}" for i in range(5)] + [f"e{i}" for i in range(3)]
    assert pages[0][0][AT] == {"sheet": "Nodes", "row": 2}, "where each row is, as the sheet counts"
    assert [r for p in pages for r in p] == whole
    assert read_on and not any(read_on), "no page is read on the event loop's thread"
