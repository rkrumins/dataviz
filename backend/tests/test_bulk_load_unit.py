"""The bulk loader's wire format and property shaping (``bulk_load.py``).

``GRAPH.BULK`` reads raw bytes: a wrong type byte, width or terminator corrupts the whole key or
shifts every later value, so the encoding is pinned here byte by byte. The live tests
(``integration/test_bulk_load_live.py``) check the same encoding against FalkorDB itself.
"""
import struct

import pytest

from backend.app.services.versioning import bulk_load
from backend.app.services.versioning.bulk_load import (LoadRefused, edge_props, encode_value,
                                                       node_props, token)


def _q(type_byte: int, v: int) -> bytes:
    return bytes([type_byte]) + struct.pack("<q", v)


def test_scalars_encode_as_falkordb_reads_them():
    assert encode_value(None) == b"\x00"
    assert encode_value(True) == b"\x01\x01"
    assert encode_value(False) == b"\x01\x00"
    assert encode_value(1.5) == b"\x02" + struct.pack("<d", 1.5)
    assert encode_value("ab") == b"\x03ab\x00"
    assert encode_value("") == b"\x03\x00"
    assert encode_value(7) == _q(4, 7)
    assert encode_value(-7) == _q(4, -7)


def test_strings_are_utf8():
    assert encode_value("é→") == b"\x03" + "é→".encode("utf-8") + b"\x00"


def test_integers_outside_int64_are_clamped_as_cypher_stores_them():
    assert encode_value(2 ** 70) == _q(4, 2 ** 63 - 1)
    assert encode_value(-(2 ** 70)) == _q(4, -(2 ** 63))
    assert encode_value(2 ** 63 - 1) == _q(4, 2 ** 63 - 1)


def test_bool_is_not_read_as_an_integer():
    # bool is an int subclass: True must stay a bool, not become the integer 1.
    assert encode_value(True)[0] == 1


def test_arrays_carry_their_length_then_each_value():
    assert encode_value([1, "a", None, [True]]) == (
        _q(5, 4) + _q(4, 1) + b"\x03a\x00" + b"\x00" + _q(5, 1) + b"\x01\x01")
    assert encode_value(()) == _q(5, 0)


def test_a_map_has_no_form():
    with pytest.raises(LoadRefused):
        encode_value({"a": 1})
    with pytest.raises(LoadRefused):
        encode_value([{"a": 1}])


def test_a_token_is_its_name_its_keys_then_its_rows():
    assert token("Table", ("a", "b"), [b"x", b"yz"]) == (
        b"Table\x00" + struct.pack("<I", 2) + b"a\x00b\x00" + b"xyz")
    assert token("R", (), []) == b"R\x00" + struct.pack("<I", 0)


def test_node_props_are_what_the_merge_leaves_on_a_new_node():
    item = {"urn": "u1", "entityId": "e1", "displayName": "D", "qualifiedName": "",
            "description": None, "tags": "[]", "layerAssignment": "", "childCount": 0,
            "sourceSystem": "", "lastSyncedAt": "", "propertiesRaw": None, "level": None,
            "searchableText": "d", "gvHash": "h", "nativeProps": {"owner": "x", "displayName": "N"}}
    props = node_props(item)
    # Nulls set nothing; native properties land over the fields (n += nativeProps).
    assert props == {"urn": "u1", "entityId": "e1", "displayName": "N", "qualifiedName": "",
                     "tags": "[]", "layerAssignment": "", "childCount": 0, "sourceSystem": "",
                     "lastSyncedAt": "", "searchableText": "d", "gvHash": "h", "owner": "x"}


def test_edge_props_are_what_the_merge_leaves_on_a_new_relationship():
    item = {"eid": "r1", "conf": None, "props": "{}", "gvHash": "h", "nativeProps": {"w": 2}}
    assert edge_props(item) == {"id": "r1", "properties": "{}", "gvHash": "h", "w": 2}


def test_methods_are_the_settings_values():
    assert bulk_load.METHODS == ("bulk_then_cypher", "bulk", "cypher", "merge")
