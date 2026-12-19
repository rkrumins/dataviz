"""Guard: the FalkorDB provider reads no node by its raw ``urn``.

A data source may map node identity to another property (``id``…); a node the
aggregation's identity stamp has not reached then has no ``urn``. Every read
that addresses or returns such a node by ``{urn: $x}`` / ``x.urn`` silently
loses it — or 500s on the null end. That has recurred, read by read (the trace
closure, the canvas reads, the classic trace, browse, reveal…), so new code is
held to it here: a read goes through ``_ident_of`` / ``_ident_match`` /
``_ident_cmp`` / ``_ident_node``, which emit exactly the historical ``urn``
text for a source keyed by ``urn``.

This scans the provider's source — and search's (``falkordb_search``,
``falkordb_deep_search``, ``falkordb_placement``), which key on the identity
their request pinned (``_pinned_identity``) — for Cypher that names ``urn``
directly, and requires the functions that do to be EXACTLY the ones below,
each with its reason. A new raw read fails; so does an entry here that no
longer reads raw (remove it).
"""
import ast
import re
from pathlib import Path

import pytest

PROVIDERS = Path(__file__).resolve().parents[1] / "app" / "providers"
PROVIDER = PROVIDERS / "falkordb_provider.py"
#: Search keys every node on its request's identity: nothing in it names ``urn`` directly.
SEARCH = sorted([PROVIDERS / "falkordb_deep_search.py", PROVIDERS / "falkordb_placement.py",
                 *(PROVIDERS / "falkordb_search").glob("*.py")])

_ROLLUP = ("a rollup-cell read: the materialiser writes :AGGREGATED only between nodes it "
           "matched by urn (falkordb_materialize), so every cell end has one")
_WRITE = "a write or its index: keyed on urn by design (the identity stamp writes it)"
_STAMPED_WRITE = ("a write keyed on urn AFTER stamp_identity_for: the nodes it addresses are "
                  "stamped first, so its urn-keyed MERGE / MATCH lands on them")
_CHILDREN_SET = ("a big container's children from its set on the cache (R6.5): the set lists "
                 "children by urn, and get_children_with_edges reads one only where the source's "
                 "identity is the urn (not _identity_mapped)")

ALLOWED = {
    # The identity helpers themselves: they emit the urn form for a conforming source.
    "_ident_of": "identity helper",
    "_ident_cmp": "identity helper",
    "_ident_node": "identity helper",
    "get_children_batch": "``q.urn`` is the request row's field, compared through _ident_cmp",
    "get_aggregated_edges_between._cypher_for": _ROLLUP,
    "_mixed_depth_pairs": _ROLLUP,
    "trace_closure_coarse": _ROLLUP,
    "trace_closure_coarse._query": _ROLLUP,
    "_edge_depth_stamps": _ROLLUP,
    "_frontier_depths_from_stamps": _ROLLUP,
    "get_node_degrees": _ROLLUP + " (its raw counts go through the identity)",
    "_warmup_urn_label_cache_for_aggregation": _ROLLUP + " (its per-label pass goes through the identity)",
    "ensure_projections": _WRITE,
    "_ensure_label_urn_indexes": _WRITE,
    "save_custom_graph": _STAMPED_WRITE,
    "create_node": _STAMPED_WRITE,
    "create_edge": _STAMPED_WRITE,
    "_get_ancestor_dag_pair": _WRITE + " (feeds the rollup write hooks)",
    "on_containment_changed": _WRITE + " (cache invalidation hook)",
    "_container_generation": _CHILDREN_SET,
    "_children_set_rows": _CHILDREN_SET,
    "_start_children_set_build._build": _CHILDREN_SET,
}

_RAW_URN = re.compile(r"\{urn:\s*\$|\.urn\b")


def _raw_urn_readers(source: str) -> set:
    """Qualified names of the functions whose string literals (docstrings
    aside) name ``urn`` as a node property in Cypher — ``<module>`` for a
    module-level constant (a sort key, a column map…)."""
    found = set()

    class Visitor(ast.NodeVisitor):
        def __init__(self):
            self.stack = []

        def _function(self, node):
            self.stack.append(node.name)
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                body = body[1:]
            for child in body:
                self.visit(child)
            self.stack.pop()

        visit_FunctionDef = visit_AsyncFunctionDef = _function

        def visit_Constant(self, node):
            if isinstance(node.value, str) and _RAW_URN.search(node.value):
                found.add(".".join(self.stack) or "<module>")

    tree = ast.parse(source)
    if tree.body and isinstance(tree.body[0], ast.Expr) and isinstance(tree.body[0].value, ast.Constant):
        tree.body = tree.body[1:]                     # the module's docstring
    Visitor().visit(tree)
    return found


def test_the_provider_reads_nodes_through_their_identity():
    found = _raw_urn_readers(PROVIDER.read_text())
    new = sorted(found - ALLOWED.keys())
    stale = sorted(ALLOWED.keys() - found)
    assert not new, (
        f"{new} name `urn` directly in Cypher. Read a node through _ident_of / _ident_match / "
        "_ident_cmp / _ident_node (a mapped identity has nodes with no urn), or, if this is a "
        "rollup-cell read or a write, add it to ALLOWED with the reason.")
    assert not stale, f"{stale} no longer read `urn` directly: remove them from ALLOWED."


@pytest.mark.parametrize("module", SEARCH, ids=lambda p: p.name)
def test_search_reads_nodes_through_the_requests_identity(module):
    found = sorted(_raw_urn_readers(module.read_text()))
    assert not found, (
        f"{module.name}: {found} name `urn` directly in Cypher. Read a node through "
        "_ident_of / _ident_match / _ident_cmp on _pinned_identity() (or keys.identity_key): "
        "under a mapped identity an entity may have no urn.")


def test_the_scan_sees_raw_reads_and_ignores_docstrings():
    source = '''
def a():
    """MATCH (n {urn: $x})"""
    return "MATCH (n) WHERE n.urn IN $p"

async def b():
    return f"MATCH (n {{urn: $x}})"

def c():
    def inner():
        return "RETURN x.urn"
    return "WHERE {ident} IN $p"

def d():
    """Reads n.urn — prose only."""

KEY = "n.urn"
'''
    assert _raw_urn_readers('"""The module: n.urn in prose."""' + source) == {
        "a", "b", "c.inner", "<module>"}
