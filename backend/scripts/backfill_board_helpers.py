"""Write the board's stored helpers whole on one graph's key, now (R6.2).

The projection lane's keeper does this by itself (``versioning/helpers_keeper.py``): it looks every
``GRAPHVER_HELPERS_SCAN_SECS`` for keys the platform owns whose helpers readers may not trust. This
runs the same for one graph, at once, waiting for nothing but the graph's own projection lock:
after a manual repair, or to see a backfill through.

Usage:
    python -m backend.scripts.backfill_board_helpers --graph-id <graph id>

Prints what became of it: ``trusted`` (they held up against a recount: nothing to do),
``ready`` (written whole), or why not (``not owned``: a customer's graph, whose key keeps no
helpers; ``unresolved``: its ontology could not be read;
``busy``, ``gone``, ``changed`` or ``unsettled``). Exits 1 unless the helpers are ready.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))


async def _run(graph_id: str) -> str:
    from backend.app.services.projection_target import resolve_containment_edge_types
    from backend.app.services.versioning.helpers_keeper import HelpersKeeper
    from backend.app.services.versioning.projection import (
        FalkorProjector, make_falkor_graph_factory,
    )

    try:
        from backend.app.providers.falkor_graph_registry import make_registry_graph_factory
        factory = make_registry_graph_factory()
    except Exception:                                   # pragma: no cover - infra
        factory = make_falkor_graph_factory()
    projector = FalkorProjector(factory, containment_resolver=resolve_containment_edge_types)
    return await HelpersKeeper(projector).keep(graph_id)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--graph-id", required=True, help="the versioned graph whose key to write")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    outcome = asyncio.run(_run(args.graph_id))
    print(outcome)
    return 0 if outcome in ("ready", "trusted") else 1


if __name__ == "__main__":
    sys.exit(main())
