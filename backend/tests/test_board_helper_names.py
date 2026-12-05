"""The board's stored helpers (``gxCc``, ``gxPc``, ``gxGen``, ``gxAlt``) are the platform's
bookkeeping wherever a node's keys are read, and their stamp is one of its derived labels.

Each list below is its own copy for a reason (a literal the front end parses, a module the
versioning package may not import from), so this test is what keeps them one: a name missing from
any of them leaks the helpers into Properties, a change's rows, a source's copy, or an identity
merge — or lets the projector's keep-set strip them on the next upsert."""
from backend.app.providers import falkordb_provider as F
from backend.app.services import identity_duplicates
from backend.app.services.versioning import change_csv, entity_serde, projection
from backend.common.derived_artifacts import (
    DERIVED_LABELS,
    HELPER_META_ATTRIBUTE_NAMES,
    HELPER_META_LABEL,
    HELPER_NODE_KEYS,
    is_derived_label,
)

HELPERS = {"gxCc": 3, "gxPc": 1, "gxGen": 912_004, "gxAlt": "ledger entries"}


def test_the_helper_keys_are_bookkeeping_in_every_list():
    keys = set(HELPER_NODE_KEYS)
    assert keys == set(HELPERS)
    assert keys <= F._RESERVED_NODE_KEYS
    assert keys <= projection._projector_owned_property_names()     # never stripped by an upsert
    assert keys <= change_csv._NOISE
    assert keys <= entity_serde.SOURCE_DERIVED_NODE_KEYS
    assert keys <= identity_duplicates._NOT_CARRIED


def test_the_writers_stake_the_helpers_names_before_any_data():
    names = F.platform_property_names()
    assert set(HELPER_NODE_KEYS) <= names
    assert set(HELPER_META_ATTRIBUTE_NAMES) <= names


def test_the_stamp_is_a_derived_label():
    assert HELPER_META_LABEL in DERIVED_LABELS
    assert is_derived_label(HELPER_META_LABEL)


def test_a_read_node_never_shows_its_helpers_as_properties():
    node = F._node_from_props({"urn": "urn:t", "displayName": "ledger_entries", "owner": "ana",
                               **HELPERS}, "Table")
    assert node.properties.get("owner") == "ana"
    assert not set(HELPERS) & set(node.properties)


def test_a_sources_copy_leaves_its_helpers_out():
    """A key the platform once owned carries them; the copy is the source's data, and the
    projector writes the helpers again."""
    payload = entity_serde.source_node_payload(
        {"urn": "urn:t", "displayName": "ledger_entries", "owner": "ana", **HELPERS}, "Table")
    props = payload.get("properties") or {}
    assert props.get("owner") == "ana"
    assert not {k for k in props if k in HELPERS or k.removeprefix("__src.") in HELPERS}
