#!/usr/bin/env python3
"""Merge the duplicates a mapped node identity left behind in a data source's graph.

Background: on a data source whose node identity is mapped (to ``id``…), a node the identity
stamp had not reached carried only that property, while writes keyed nodes on ``urn``. Before
writes stamped the nodes they address, they created a COPY beside such an ORIGINAL — the
versioned path when it adopted an edge endpoint main had never recorded, and the raw
``save_custom_graph`` / ``create_node``. The copy holds the edges the platform drew; the original
keeps the source's (``backend/app/services/identity_duplicates.py``).

What is merged, per (label, identity) — and nothing else:

* exactly one ORIGINAL: the node holding the mapped property, unstamped or stamped by the
  identity stamp (``urnSource``);
* its COPIES: a ``urn`` set by a write, no ``urnSource``, and no other identity of its own.

The original is stamped, keeps its own values and takes the properties only a copy holds (never
the projector's ``gvHash``: its next full reconcile rewrites the original from history), and
takes the copies' relationships — one per edge row; none between the copies; rollup cells never,
they are rebuilt. The copies are then deleted. An identity more than one entity holds is
reported and left alone. Idempotent: a second run finds only what it left alone.

Refused: a source keyed by ``urn`` (nothing to merge), and a graph the projector owns or a
dedicated projection — a projection reconcile already collapses copies there.

Usage:
  # Dry-run (read-only; prints every group):
  python backend/scripts/merge_identity_duplicates.py --data-source-id <ds>

  # Merge, then signal the source changed (rollups rebuilt, read caches cleared):
  python backend/scripts/merge_identity_duplicates.py --data-source-id <ds> --apply
"""
import argparse
import asyncio
import os
import sys
from typing import Optional, Tuple

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from backend.app.services.identity_duplicates import (  # noqa: E402
    find_identity_duplicates,
    merge_identity_duplicates,
)


async def _projector_owns(data_source_id: str) -> bool:
    """Whether version control projects this source into a graph it owns."""
    from sqlalchemy import select

    from backend.app.services.versioning import db as gv_db
    from backend.app.services.versioning.models import GraphORM, ProjectionStateORM

    async with gv_db.graphver_session() as s:
        q = (select(ProjectionStateORM.owns_falkor_graph)
             .join(GraphORM, GraphORM.graph_id == ProjectionStateORM.graph_id)
             .where(GraphORM.data_source_id == data_source_id))
        return any(bool(v) for v in (await s.execute(q)).scalars().all())


async def _target(data_source_id: str) -> Tuple[Optional[object], str]:
    """The source's provider, under its identity — or None and why it is refused."""
    from backend.app.db.engine import get_async_session
    from backend.app.db.models import WorkspaceDataSourceORM
    from backend.app.providers.manager import provider_manager
    from backend.app.services.node_identity import load_node_identity

    async with get_async_session() as session:
        ds = await session.get(WorkspaceDataSourceORM, data_source_id)
        if ds is None:
            return None, "no such data source"
        identity = await load_node_identity(session, ds)
        if identity.is_default:
            return None, "its node identity is urn: a write never made a copy beside an entity"
        provider = await provider_manager.get_provider(ds.workspace_id, session, data_source_id)
    if not hasattr(provider, "stamp_identity_for"):
        return None, "its graph store is not FalkorDB"
    provider.set_node_identity(identity.identity_property, identity.name_property)
    if getattr(provider, "_projection_mode", None) == "dedicated" or await _projector_owns(data_source_id):
        return None, ("the projector owns its graph: a projection reconcile already collapses "
                      "copies there (POST /graphs/{id}/projection/reconcile)")
    return provider, identity.identity_property


async def run(provider, *, apply: bool) -> dict:
    """Report every group, and merge the mergeable ones when ``apply``."""
    groups = await find_identity_duplicates(provider)
    mergeable = [g for g in groups if g.reason is None]
    for g in mergeable:
        state = "stamped" if g.stamped else "unstamped"
        print(f"\n=== {g.label} {g.identity!r}: original #{g.originals[0]} ({state}) ===")
        for d in g.details:
            kind = "projector" if d.get("entityId") else "raw write"
            print(f"    copy #{d['id']} ({kind}, {d.get('name')!r}): "
                  f"{d.get('edges', 0)} relationship(s), {d.get('rollups', 0)} rollup cell(s)")
    left = [g for g in groups if g.reason is not None]
    if left:
        print("\n=== left alone ===")
        for g in left:
            print(f"    {g.label} {g.identity!r}: {g.reason}")
    summary = {"found": len(groups), "mergeable": len(mergeable), "left_alone": len(left)}
    if apply and mergeable:
        summary.update(await merge_identity_duplicates(provider, mergeable))
    return summary


async def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--data-source-id", required=True, help="the data source whose graph to merge")
    p.add_argument("--apply", action="store_true", help="merge the copies (default: dry-run)")
    args = p.parse_args()

    provider, why = await _target(args.data_source_id)
    print(f"mode: {'APPLY' if args.apply else 'DRY-RUN'}   data source: {args.data_source_id}")
    if provider is None:
        print(f"    refused: {why}")
        return
    print(f"    identity: {why}   graph: {getattr(provider, '_graph_name', '?')}")
    summary = await run(provider, apply=args.apply)
    if args.apply and summary.get("groups"):
        from backend.scripts.signal_data_changed import emit_after_load_async
        signalled = await emit_after_load_async(data_source_id=args.data_source_id,
                                                reason="identity_duplicates_merged")
        summary["rollups_rebuild_signalled"] = signalled
    print("\n=== summary ===")
    for k, v in summary.items():
        print(f"  {k}: {v}")
    try:
        from backend.app.services.versioning import db as gv_db
        await gv_db.dispose_engine()
    except Exception:                                   # noqa: BLE001 — teardown only
        pass


if __name__ == "__main__":
    asyncio.run(main())
