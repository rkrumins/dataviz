"""Which FalkorDB graph module a node runs, and what the board may trust of it.

FalkorDB before 4.22.3 drops a range index's entries of 0, 0.0 and false when it builds the index
again from an RDB: on a restart, a failover, a replica's full sync, a DUMP/RESTORE or a GRAPH.COPY
(FalkorDB #3512, fixed in 4.22.3). An index seek for ``= 0`` then finds nothing until each such
node is written again, while the properties themselves are whole. The 6.x line still loses them.

``INFO modules`` names the module's version on every role (``MODULE LIST`` is admin-only on
FalkorDB Cloud): ``module:name=graph,ver=42206,...``, one ``module:`` line per loaded module.
"""
from __future__ import annotations

from typing import Any, Optional

#: The graph module versions verified to keep an index's zero entries across a reload:
#: 4.22.3 (the fix) up to, not including, the 6.x line, which still drops them. ``ver`` is
#: ``major * 10000 + minor * 100 + patch`` (4.22.6 is 42206).
KEEPS_INDEX_ZEROS = range(42203, 50000)


def _version(value: Any) -> Optional[int]:
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8", "replace")
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def graph_module_version(info: Any) -> Optional[int]:
    """The graph module's ``ver`` from an ``INFO`` reply that holds its modules section, in
    whatever shape the client hands back: redis-py's parsed dict (``modules``, a list of one dict
    per module), a ``{node: dict}`` map from a cluster call, or the raw text, whose several
    ``module:`` lines a plain ``key:value`` parse would fold into the last. None when no graph
    module is named."""
    if isinstance(info, dict):
        if "modules" not in info:
            inner = [v for v in info.values() if isinstance(v, dict)]
            return graph_module_version(inner[0]) if len(inner) == 1 else None
        modules = info["modules"] if isinstance(info["modules"], list) else []
        for module in modules:
            if isinstance(module, dict) and str(module.get("name")) == "graph":
                return _version(module.get("ver"))
        return None
    if isinstance(info, (bytes, bytearray)):
        info = info.decode("utf-8", "replace")
    if isinstance(info, str):
        for line in info.splitlines():
            if line.startswith("module:"):
                fields = dict(f.partition("=")[::2] for f in line[len("module:"):].strip().split(","))
                if fields.get("name") == "graph":
                    return _version(fields.get("ver"))
    return None


def keeps_index_zeros(version: Optional[int]) -> bool:
    """Whether an index on this graph module still holds its zero entries after a reload: only a
    known version in the verified range. An unknown one is taken to drop them."""
    return version is not None and version in KEEPS_INDEX_ZEROS


def version_name(version: Optional[int]) -> str:
    """``42206`` as ``4.22.6``; "unknown" for None."""
    if version is None:
        return "unknown"
    return f"{version // 10000}.{version // 100 % 100}.{version % 100}"
