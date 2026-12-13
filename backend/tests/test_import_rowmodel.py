"""rowmodel — the flat-column <-> normalized-row mapping that makes the template generic (no infra).

One shared column schema across xlsx/csv/ndjson: locked identity (entity_id/urn/baseVersion), core
fields per kind, dynamic ``prop.<name>`` columns + a ``properties_json`` overflow, and ``_op``.
``normalize`` turns a flat file record into the pipeline's normalized row (properties assembled,
empty cells dropped so a blank never blanks a field, tags/confidence coerced); ``denormalize_*``
does the reverse for export, spilling nested/complex property values into ``properties_json``.
Pure — runs under the per-file runner.
"""
import json

from backend.common.property_patch import PROP_DELETE

from backend.app.services.versioning.import_export.rowmodel import (
    denormalize_edge,
    denormalize_node,
    normalize,
)


def _run() -> None:
    # ---- node: prop.* + properties_json assemble; _op blank -> upsert; tags/baseVersion ----
    raw = {
        "entity_id": "ent_1", "urn": "urn:x", "entityType": "Table",
        "displayName": "Orders", "qualifiedName": "sales.orders",
        "prop.owner": "alice", "prop.pii": "true",
        "properties_json": '{"nested": {"a": 1}}',
        "tags": "a, b", "baseVersion": "h1", "_op": "",
    }
    n = normalize(raw, "node")
    assert n["kind"] == "node" and n["op"] == "upsert"
    assert n["entity_id"] == "ent_1" and n["urn"] == "urn:x" and n["entityType"] == "Table"
    assert n["displayName"] == "Orders" and n["qualifiedName"] == "sales.orders"
    assert n["properties"] == {"owner": "alice", "pii": "true", "nested": {"a": 1}}
    assert n["tags"] == ["a", "b"] and n["baseVersion"] == "h1"

    # ---- _op=delete -> op delete ----
    assert normalize({"entity_id": "e", "_op": "delete"}, "node")["op"] == "delete"

    # ---- unexpected _op -> flagged INVALID (not silently swallowed): the CSV-column-shift bug
    #      where a property value ("yeehaw") fell into the _op slot must surface, not vanish. ----
    bad = normalize({"entity_id": "e", "displayName": "1bef", "_op": "yeehaw"}, "node")
    assert bad["op"] == "invalid" and "yeehaw" in bad["op_error"]

    # ---- property DELETE tokens: a `\N` prop cell + a null in properties_json -> PROP_DELETE ----
    from backend.app.services.versioning.import_export.rowmodel import PROP_DELETE
    d = normalize({"entity_id": "e", "urn": "u", "prop.owner": "\\N", "prop.keep": "v",
                   "properties_json": '{"team": null, "count": 1}'}, "node")
    assert d["properties"]["owner"] == PROP_DELETE and d["properties"]["team"] == PROP_DELETE
    assert d["properties"]["keep"] == "v" and d["properties"]["count"] == 1

    # ---- empty cells are DROPPED (a blank never blanks a field; PATCH semantics) ----
    n2 = normalize({"entity_id": "e", "urn": "u", "displayName": "", "prop.x": ""}, "node")
    assert "displayName" not in n2 and n2["properties"] == {}

    # ---- edge: core fields + confidence coercion; new row has empty entity_id ----
    e = normalize({
        "entity_id": "", "edgeType": "LINEAGE",
        "sourceQualifiedName": "a", "targetQualifiedName": "b",
        "confidence": "0.9", "prop.k": "v", "_op": "",
    }, "edge")
    assert e["kind"] == "edge" and e["edgeType"] == "LINEAGE"
    assert e["sourceQualifiedName"] == "a" and e["targetQualifiedName"] == "b"
    assert e["confidence"] == 0.9 and e["properties"] == {"k": "v"}
    assert e["op"] == "upsert" and e.get("entity_id", "") == ""

    # ---- denormalize node: scalars -> prop.<name>, nested -> properties_json overflow ----
    rec = denormalize_node(
        "ent_1", "h1",
        {"urn": "urn:x", "entityType": "Table", "displayName": "Orders",
         "qualifiedName": "sales.orders",
         "properties": {"owner": "alice", "nested": {"a": 1}}, "tags": ["a", "b"]},
    )
    assert rec["entity_id"] == "ent_1" and rec["baseVersion"] == "h1"
    assert rec["urn"] == "urn:x" and rec["entityType"] == "Table"
    assert rec["prop.owner"] == "alice"
    assert json.loads(rec["properties_json"]) == {"nested": {"a": 1}}
    assert rec["tags"] == "a, b"

    # ---- round-trip: denormalize -> normalize reconstructs core + properties ----
    back = normalize(rec, "node")
    assert back["urn"] == "urn:x" and back["entityType"] == "Table"
    assert back["properties"] == {"owner": "alice", "nested": {"a": 1}}

    # ---- denormalize edge carries both endpoint entity_ids and qualified names ----
    erec = denormalize_edge(
        "ev_1", "h2",
        {"edgeType": "LINEAGE", "sourceEntityId": "ent_a", "targetEntityId": "ent_b",
         "confidence": 0.8, "properties": {"k": "v"}},
        source_qname="a", target_qname="b",
    )
    assert erec["entity_id"] == "ev_1" and erec["edgeType"] == "LINEAGE"
    assert erec["source_entity_id"] == "ent_a" and erec["target_entity_id"] == "ent_b"
    assert erec["sourceQualifiedName"] == "a" and erec["targetQualifiedName"] == "b"
    assert erec["prop.k"] == "v"


def test_import_rowmodel():
    _run()


def test_a_removal_token_in_a_rows_own_field_refuses_the_row():
    """``\\N`` removes a property; in a node's or an edge's own field it can only be refused,
    never stored as the text itself. A delete row with one is still a delete, and a ``prop.``
    cell's token still removes its property."""
    row = normalize({"urn": "urn:t:a", "entityType": "Table", "description": "\\N",
                     "prop.owner": "\\N", "tags": "\\N"}, "node")
    assert row["op"] == "invalid"
    assert row["op_error"].startswith("description, tags: \\N removes a property")
    assert "description" not in row and "tags" not in row
    assert normalize({"urn": "urn:t:a", "displayName": "\\N", "_op": "delete"}, "node")["op"] == "delete"
    edge = normalize({"edgeType": "\\N", "sourceUrn": "a", "targetUrn": "b"}, "edge")
    assert edge["op"] == "invalid" and edge["op_error"].startswith("edgeType:")
    kept = normalize({"urn": "urn:t:a", "entityType": "Table", "prop.owner": "\\N"}, "node")
    assert kept["op"] == "upsert" and kept["properties"]["owner"] == PROP_DELETE


if __name__ == "__main__":
    _run()
    print("import rowmodel: OK")


def test_edges_carry_their_endpoint_urns():
    """Entity ids are minted per graph; an edge exported from one environment finds its endpoints
    in another by URN, so the URNs are written on export and read back on import."""
    from backend.app.services.versioning.import_export.rowmodel import denormalize_edge, normalize

    rec = denormalize_edge("e1", "h", {"edgeType": "PRODUCES", "sourceEntityId": "a", "targetEntityId": "b"},
                           source_urn="urn:orders", target_urn="urn:revenue")
    assert (rec["sourceUrn"], rec["targetUrn"]) == ("urn:orders", "urn:revenue")
    row = normalize(rec, "edge")
    assert (row["sourceUrn"], row["targetUrn"]) == ("urn:orders", "urn:revenue")


def test_a_package_format_2_line_reads_its_stored_payload_whole():
    """A view package's format-2 line carries the stored payload as an object: it normalizes into
    the same row a flat record gives, with the properties exactly as stored (nested ones too, and
    no ``prop.*``/``properties_json`` to undo), the tags as the list they are, and an edge's ends by
    entity id (from the payload) and by URN and qualified name (beside it)."""
    from backend.app.services.versioning.import_export.rowmodel import normalize

    node = normalize({"kind": "node", "entity_id": "n1", "baseVersion": "h1", "payload": {
        "urn": "urn:orders", "entityType": "Table", "displayName": " Orders ", "tags": ["pii", "a,b"],
        "properties": {"owner": "", "schema": {"cols": [1, 2]}, "rows": 5},
    }}, "node", native=True)
    assert node == {"kind": "node", "op": "upsert", "entity_id": "n1", "baseVersion": "h1",
                    "urn": "urn:orders", "entityType": "Table", "displayName": "Orders",
                    "tags": ["pii", "a,b"],
                    "properties": {"owner": "", "schema": {"cols": [1, 2]}, "rows": 5}}

    edge = normalize({"kind": "edge", "entity_id": "e1", "baseVersion": "h2", "sourceUrn": "urn:orders",
                      "targetUrn": "urn:revenue", "sourceQualifiedName": "db.orders", "payload": {
                          "edgeType": "PRODUCES", "sourceEntityId": "n1", "targetEntityId": "n2",
                          "confidence": "0.5", "properties": {"via": "etl"}}}, "edge", native=True)
    assert edge == {"kind": "edge", "op": "upsert", "entity_id": "e1", "baseVersion": "h2",
                    "edgeType": "PRODUCES", "source_entity_id": "n1", "target_entity_id": "n2",
                    "sourceUrn": "urn:orders", "targetUrn": "urn:revenue", "sourceQualifiedName": "db.orders",
                    "confidence": 0.5, "properties": {"via": "etl"}}

    gone = normalize({"kind": "node", "entity_id": "n1", "_op": "delete", "payload": {}}, "node",
                     native=True)
    assert gone["op"] == "delete" and gone["properties"] == {}
    flat = normalize({"kind": "node", "urn": "urn:x", "payload": "not an object"}, "node", native=True)
    assert flat["urn"] == "urn:x", "only an object payload is a format-2 line"
    # Outside a package a ``payload`` column is the user's own: the record is read flat.
    plain = normalize({"kind": "node", "urn": "urn:y", "entityType": "Table",
                       "payload": {"urn": "urn:other"}}, "node")
    assert (plain["urn"], plain["entityType"]) == ("urn:y", "Table")


def test_where_a_node_sits_is_never_read_on_import():
    """An export may say where each node sits (``INFORMATIONAL_COLUMNS``): its parent and its path,
    as lists or as text cells. Importing the file back reads none of them: not a field, never a
    property, whatever the cell holds; a view package's flat lines likewise."""
    from backend.app.services.versioning.import_export.rowmodel import INFORMATIONAL_COLUMNS

    assert INFORMATIONAL_COLUMNS == ("parentUrn", "parentName", "parentType", "path", "pathUrns")
    place = {"parentUrn": "urn:db", "parentName": "Warehouse", "parentType": "Database",
             "path": ["Warehouse"], "pathUrns": ["urn:db"]}
    base = {"urn": "urn:t", "entityType": "Table", "prop.owner": "team"}
    assert normalize({**base, **place}, "node") == normalize(base, "node")
    as_text = {**place, "path": "Warehouse / gold", "pathUrns": "urn:db; urn:gold", "parentName": "\\N"}
    assert normalize({**base, **as_text}, "node") == normalize(base, "node"), \
        "a removal token there refuses nothing: the column is not the node's"
    edge = {"edgeType": "FLOWS", "sourceUrn": "a", "targetUrn": "b"}
    assert normalize({**edge, **dict.fromkeys(place, "")}, "edge") == normalize(edge, "edge")
    package_line = {"kind": "node", "entity_id": "n1", **base, **place}
    assert normalize(package_line, "node", native=True)["properties"] == {"owner": "team"}


def test_an_export_places_its_columns_after_the_node_core_only_when_it_carries_them():
    from backend.app.services.versioning.import_export.rowmodel import column_order

    plain = [{"kind": "node", "urn": "u", "prop.owner": "x"}, {"kind": "edge", "edgeType": "E"}]
    assert "parentUrn" not in column_order(plain), "a template, and an export without them"
    placed = [{**plain[0], "parentUrn": None, "parentName": None, "parentType": None, "path": [],
               "pathUrns": []}, plain[1]]
    cols = column_order(placed)
    at = cols.index("baseVersion") + 1
    assert cols[at:at + 5] == ["parentUrn", "parentName", "parentType", "path", "pathUrns"]
    assert cols.index("pathUrns") < cols.index("edgeType") < cols.index("prop.owner")


def test_every_property_an_export_writes_comes_back_as_it_was():
    """Export → import of the same record, as a flat file reads it: a value a cell can't give back
    as it was (a blank, padding, a removal token, text that looks like a list, a control
    character) travels in ``properties_json`` instead of its own column."""
    from backend.app.services.versioning.import_export.rowmodel import cell_text, parse_list_cells

    props = {"empty": "", "spaces": "  ", "padded": " x ", "token": "\\N", "null token": "\\NULL",
             "listy": "[1,2]", "cr": "a\rb", "ctl": "a\x01b", " padded key ": "v",
             "plain": "x", "n": 5, "flag": True, "list": ["a", "b"], "draft": "[draft]"}
    for kind, rec in (("node", denormalize_node("n1", "h1", {"urn": "urn:x", "properties": props})),
                      ("edge", denormalize_edge("e1", "h1", {"edgeType": "T", "properties": props}))):
        # as ndjson carries it: values typed
        assert normalize(dict(rec), kind)["properties"] == props, kind
        # as csv carries it: every cell text, read back the way the csv reader does
        text = parse_list_cells({k: cell_text(v) for k, v in rec.items()})
        got = normalize(text, kind)["properties"]
        assert {k: v for k, v in got.items() if k not in ("n", "flag")} == \
            {k: v for k, v in props.items() if k not in ("n", "flag")}, kind
        assert (got["n"], got["flag"]) == ("5", "True"), "csv carries numbers and booleans as text"

    for ordinary in ("plain", "n", "flag", "list", "draft"):
        assert f"prop.{ordinary}" in rec, f"{ordinary} keeps its own editable column"


def test_a_package_rows_prior_versions_are_kept_and_anything_else_dropped():
    row = normalize({"kind": "node", "urn": "urn:x", "baseVersion": "h3",
                     "priorVersions": ["h2", " h1 ", "", 7]}, "node")
    assert row["baseVersion"] == "h3" and row["priorVersions"] == ["h2", "h1"]
    assert "priorVersions" not in normalize({"kind": "node", "urn": "urn:x", "priorVersions": "h1"}, "node")
