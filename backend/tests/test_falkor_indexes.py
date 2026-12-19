"""``ensure_urn_indexes`` — the per-label urn indexes on keys the versioning layer writes; and
the words' full-text index the board's word search reads (R6.6)."""
import asyncio
import logging
import re

import pytest

from backend.app.services.versioning.falkor_indexes import (
    ensure_indexes, ensure_urn_indexes, ensure_words_indexes, index_ddl, urn_index_ddl,
    wait_for_indexes, words_index_ddl, words_indexes,
)


class _Res:
    def __init__(self, rows):
        self.result_set = rows


class _Client:
    """Records statements; reports each created index under construction for ``building`` polls."""

    def __init__(self, building=0, refuse=None, prop="urn"):
        self.statements = []
        self.prop = prop
        self.created = set()
        self.building = building
        self.refuse = refuse or set()

    async def query(self, cypher, params=None, timeout=None):
        self.statements.append(cypher)
        if cypher.startswith("CREATE INDEX"):
            label = cypher.split(":")[1].split(")")[0]
            if label in self.refuse:
                raise RuntimeError("Invalid label")
            if label in self.created:
                raise RuntimeError(f"Attribute '{self.prop}' is already indexed")
            self.created.add(label)
            return _Res([])
        state = "UNDER CONSTRUCTION" if self.building > 0 else "OPERATIONAL"
        self.building -= 1
        return _Res([[lbl, [self.prop], ["RANGE"], "english", [], "NODE", state] for lbl in sorted(self.created)])

    async def ro_query(self, cypher, params=None, timeout=None):
        return await self.query(cypher, params, timeout)


def test_ddl_is_one_statement_per_sanitised_label():
    assert urn_index_ddl(["dataset", "data-set", "dataset", "", "chart"]) == [
        "CREATE INDEX FOR (n:dataset) ON (n.urn)",
        "CREATE INDEX FOR (n:data_set) ON (n.urn)",
        "CREATE INDEX FOR (n:chart) ON (n.urn)",
    ]


def test_existing_indexes_are_success_and_wait_polls_until_operational(monkeypatch):
    from backend.app.services.versioning import falkor_indexes

    monkeypatch.setattr(falkor_indexes, "_INDEX_POLL_SECS", 0)
    client = _Client(building=2)
    client.created.add("dataset")
    asyncio.run(ensure_urn_indexes(client, ["dataset", "chart"], wait=True))
    assert client.created == {"dataset", "chart"}
    assert client.statements.count("CALL db.indexes()") == 3      # two "building" polls, then ready


def test_a_refused_statement_is_skipped_unless_strict():
    client = _Client(refuse={"bad"})
    asyncio.run(ensure_urn_indexes(client, ["bad", "chart"]))
    assert client.created == {"chart"}
    with pytest.raises(RuntimeError):
        asyncio.run(ensure_urn_indexes(_Client(refuse={"bad"}), ["bad"], strict=True))


def test_any_property_is_one_statement_per_sanitised_label():
    assert index_ddl(["dataset", "data-set", "dataset"], "gxPc") == [
        "CREATE INDEX FOR (n:dataset) ON (n.gxPc)",
        "CREATE INDEX FOR (n:data_set) ON (n.gxPc)",
    ]


def test_the_wait_reads_the_property_it_was_asked_for(monkeypatch):
    from backend.app.services.versioning import falkor_indexes

    monkeypatch.setattr(falkor_indexes, "_INDEX_POLL_SECS", 0)
    client = _Client(building=1, prop="gxPc")
    asyncio.run(ensure_indexes(client, ["dataset"], "gxPc", wait=True))
    assert client.statements == ["CREATE INDEX FOR (n:dataset) ON (n.gxPc)",
                                 "CALL db.indexes()", "CALL db.indexes()"]
    # A urn index listed is not the gxPc index: still waited on, until the wait gives up.
    urn_only = _Client(prop="urn")
    urn_only.created.add("dataset")
    assert asyncio.run(wait_for_indexes(urn_only, ["dataset"], "gxPc", wait_secs=0)) == {"dataset"}


def test_the_wait_never_makes_a_key_that_is_not_there():
    class _Gone:
        sent = []

        async def ro_query(self, cypher, params=None, timeout=None):
            self.sent.append(("ro", cypher))
            raise RuntimeError("Invalid graph operation on empty key")

        async def query(self, cypher, params=None, timeout=None):
            self.sent.append(("w", cypher))
            raise AssertionError("GRAPH.QUERY would make the key")

    gone = _Gone()
    assert asyncio.run(wait_for_indexes(gone, ["dataset"], "gxPc")) == {"dataset"}
    assert gone.sent == [("ro", "CALL db.indexes()")]


# --- the words' full-text index (R6.6) ---------------------------------------------------------- #

_TEXT = {"gxPc": "RANGE", "gxAlt": "FULLTEXT"}
_BUILDING = "[Indexing] 0/1: UNDER CONSTRUCTION"


def _row(label, kinds, status="OPERATIONAL", stopwords=()):
    """A ``CALL db.indexes()`` row as FalkorDB 4.18.3 and 4.22.6 both list one, read from each
    (its info map cut short): label, fields, each field's kinds, each field's options, language,
    stop words, entity type, status, info."""
    return [label, list(kinds), {f: [k] for f, k in kinds.items()}, {f: {} for f in kinds},
            "english", list(stopwords), "NODE", status,
            {"gcPolicy": 0, "lang": "english", "fields": [{"path": "gxAlt", "name": "gxAlt"}]}]


def test_the_words_index_statement():
    assert words_index_ddl("Dataset") == (
        "CALL db.idx.fulltext.createNodeIndex('Dataset', {field: 'gxAlt', nostem: true})")
    assert words_index_ddl("data-set") == (
        "CALL db.idx.fulltext.createNodeIndex('data_set', {field: 'gxAlt', nostem: true})")


@pytest.mark.parametrize("rows, found", [
    ([_row("Dataset", _TEXT)], {"Dataset": (True, True)}),
    ([_row("Dataset", {"gxPc": "RANGE", "urn": "RANGE"})], {}),
    ([_row("Dataset", {"gxAlt": "RANGE"})], {}),
    ([_row("Dataset", _TEXT, stopwords=["the", "of"])], {"Dataset": (True, False)}),
    ([_row("Table", _TEXT, _BUILDING), _row("Table", {"gxPc": "RANGE"})],
     {"Table": (False, True)}),
    ([_row("Table", _TEXT, _BUILDING), _row("Table", _TEXT)], {"Table": (True, True)}),
    ([_row("Table", _TEXT), _row("Table", _TEXT, _BUILDING)], {"Table": (True, True)}),
    ([None, [], [None, "Dataset"], _row("Column", _TEXT)], {"Column": (True, True)}),
], ids=["built", "range indexes only", "a range index on the words", "stop words",
        "made, building beside the one serving", "built again, served meanwhile",
        "built again, listed the other way", "empty cells"])
def test_the_words_indexes_are_read_from_the_catalogue(rows, found):
    assert words_indexes(rows) == found


class _TextClient:
    """A key's catalogue for the words' index: labels with it built (``have``) or still being
    built (``building``), each statement recorded, refusals by label."""

    def __init__(self, have=(), building=(), refuse=None):
        self.have, self.building = set(have), set(building)
        self.refuse = dict(refuse or {})
        self.sent = []

    async def query(self, cypher, params=None, timeout=None):
        self.sent.append(("w", cypher))
        label = re.search(r"createNodeIndex\('(\w+)'", cypher).group(1)
        if label in self.refuse:
            raise RuntimeError(self.refuse[label])
        self.have.add(label)
        return _Res([])

    async def ro_query(self, cypher, params=None, timeout=None):
        self.sent.append(("ro", cypher))
        assert cypher == "CALL db.indexes()"
        return _Res([_row(lbl, _TEXT, _BUILDING if lbl in self.building else "OPERATIONAL")
                     for lbl in sorted(self.have | self.building)])


def test_the_words_index_is_made_on_each_label_without_one(caplog):
    client = _TextClient(have={"Table"}, building={"Column"},
                         refuse={"Bad": "boom", "Raced": "Attribute 'gxAlt' is already indexed"})
    labels = ["Dataset", "Table", "Column", "data-set", "Dataset", "Bad", "Raced", ""]
    with caplog.at_level(logging.WARNING, logger="backend.app.services.versioning"):
        made = asyncio.run(ensure_words_indexes(client, labels))
    # A label with one (built or building) is left; a refusal is logged, "already indexed" not.
    assert made == ["Dataset", "data_set"]
    assert client.sent == [("ro", "CALL db.indexes()"),
                           *[("w", words_index_ddl(lbl))
                             for lbl in ("Dataset", "data_set", "Bad", "Raced")]]
    assert "words' full-text index not made on Bad: boom" in caplog.text
    assert "Raced" not in caplog.text


def test_no_labels_read_nothing():
    client = _TextClient()
    assert asyncio.run(ensure_words_indexes(client, [])) == []
    assert asyncio.run(ensure_words_indexes(client, [""])) == []
    assert client.sent == []
