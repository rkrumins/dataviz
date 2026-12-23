"""Pin a versioned graph's FalkorDB projection to the data source's REAL graph (the one the canvas
reads), self-healing graphs that were auto-created before that name was injected.

This lives at the app layer — NOT inside the versioning package — because it bridges two stores: the
graphver store (``projection_state``, via :class:`GraphVersioningService`) and the management DB (the
data source's ``graph_name``). The versioning package stays decoupled from the management DB; this
resolver is *injected* into the projection worker (``FalkorProjector(target_resolver=...)``) so the
async projection path self-heals exactly the way the interactive ``project_now`` path already does.
"""
from __future__ import annotations

import hashlib
import logging
from typing import List, Optional

from backend.app.db.engine import get_async_session
from backend.app.db.repositories import data_source_repo
from backend.app.services.versioning.service import GraphVersioningService

logger = logging.getLogger(__name__)


async def resolve_aggregation_edge_types(svc: GraphVersioningService, graph_id: str):
    """(containment, lineage, level_map) for the graph's data source — the ontology
    input the projector needs to maintain ``:AGGREGATED`` rollups incrementally per
    projected window. The level map lets the projector emit the same CANONICAL
    level-bridged pairs as the aggregation worker; without it the projector's full
    ancestor cross-product writes leaf/mixed cells the canonical boundary excludes,
    which the on-demand reader then double-counts. ``None`` when the ontology
    defines no lineage types, and ``UNRESOLVED`` (falsy too) on any failure: the
    projector then skips rollup maintenance for that window either way, but a
    load's summaries gate waits on a failure (``FalkorProjector.summaries_built``).

    A data source in dedicated mode answers ``(containment, lineage, {}, "dedicated")``:
    the projector maintains none of its rollups, so it needs no level map; the types only
    tell it which changes reach them, and those it hands to the aggregation job."""
    try:
        meta = await svc.get_graph(graph_id)
        if not meta or not meta.get("data_source_id"):
            return None
        # In dedicated mode the aggregation worker writes rollups to {graph_name}_proj —
        # a different graph than the projector's target — and the projector's full-seed
        # wipe doesn't touch them. Incremental maintenance would write where nothing
        # reads; leave dedicated-mode rollups entirely to the aggregation job.
        dedicated = await _projection_mode(str(meta["data_source_id"])) == "dedicated"
        resolved = await _resolved_ontology(meta)
        cont = list(getattr(resolved, "containment_edge_types", None) or [])
        lin = list(getattr(resolved, "lineage_edge_types", None) or [])
        if not lin:
            return None
        if dedicated:
            return (cont, lin, {}, "dedicated")
        try:
            from backend.app.services.ontology_levels import derive_level_map
            levels = derive_level_map(resolved)
        except Exception:
            levels = {}
        return (cont, lin, levels)
    except Exception as exc:
        from backend.app.services.versioning.projection import UNRESOLVED

        logger.warning("aggregation edge-type resolution for %s skipped: %s", graph_id, exc)
        return UNRESOLVED


async def _resolved_ontology(meta: dict):
    """The graph's data source's ontology, resolved from the ontology ASSIGNED to it — read here,
    not through LocalOntologyService.resolve, which resolves a failed read as no ontology at all
    (no lineage, no containment) where the caller must know it failed. Raises on a failed read."""
    from backend.app.ontology.adapters.sqlalchemy_repo import SQLAlchemyOntologyRepository
    from backend.app.ontology.resolver import resolve_ontology
    assigned = None
    if meta.get("workspace_id"):
        async with get_async_session() as s:
            assigned = await SQLAlchemyOntologyRepository(s).get_for_data_source(
                meta.get("workspace_id"), str(meta["data_source_id"]))
    return resolve_ontology(system_default=None, assigned=assigned)


async def resolve_containment_edge_types(svc: GraphVersioningService,
                                         graph_id: str) -> Optional[List[str]]:
    """The graph's containment relationship types, as its ontology declares them: what the
    projector keeps the board's helpers by (``versioning/board_helpers.py``), and the provider
    reads containment by. Empty when the ontology declares none; None when they could not be
    read, or the graph has no data source — its pass then writes without the helpers, and marks
    them doubtful."""
    try:
        meta = await svc.get_graph(graph_id)
        if not meta or not meta.get("data_source_id"):
            return None
        resolved = await _resolved_ontology(meta)
        return list(getattr(resolved, "containment_edge_types", None) or [])
    except Exception as exc:
        logger.warning("containment edge-type resolution for %s failed: %s", graph_id, exc)
        return None


async def _projection_mode(data_source_id: str) -> str:
    """The data source's canonical aggregation placement (in_source | dedicated)."""
    try:
        async with get_async_session() as s:
            ds = await data_source_repo.get_data_source_orm(s, data_source_id)
        return str(getattr(ds, "projection_mode", None) or "in_source")
    except Exception:                                    # pragma: no cover - schema drift
        return "in_source"


def make_rollup_rebuild_hook(get_aggregation_service):
    """Build the projector's ``on_rollups_stale`` hook: queue a scoped aggregation rebuild
    for the graph's data source when rollups can't be maintained incrementally (a full-seed
    wipe destroyed them, or a containment move exceeded the bounded-recount cap). Dedup and
    concurrency are the AggregationService's own guards (active-job conflict → benign no-op).
    ``get_aggregation_service`` is a lazy getter (app.state in direct mode). With no service
    in this process — proxy mode, the deployed web tier — the job is queued on the control
    plane over internal-auth HTTP instead: skipping it there left the 2026-09-22 heal's
    rollups unrebuilt, while the reconcile sweeper skipped the source trusting this hook.

    A data source in dedicated mode has every publish that changes its lineage or containment
    handed over here, since the projector maintains none of its rollups: its summaries are
    marked stale (``source_changed``, which the job's completion clears) and the rebuild is
    queued in dedicated mode.

    The hook answers how the ask went: ``queued``; ``active``, a job was already running;
    ``unreachable``, the service could not be asked, or failed to take it (the control plane's
    5xx); ``refused``; or None, nothing to ask for. A
    job already running may have read the graph before the change that asked, so an in-source
    ask that was ``active`` or ``unreachable`` stays owed (``note_rollup_ask``), and the
    projection worker's liveness loop asks again until one is queued. A dedicated one doesn't:
    its job compares the source's fingerprint when it ends and queues the next itself."""
    async def _hook(graph_id: str, idempotency_key: Optional[str] = None) -> Optional[str]:
        svc = GraphVersioningService()
        meta = await svc.get_graph(graph_id)
        ds_id = meta.get("data_source_id") if meta else None
        if not ds_id or meta.get("fork_parent_graph_id"):
            return None     # a fork's data source has no rollups of its own (fork_has_no_store)
        agg = get_aggregation_service()
        mode = await _projection_mode(str(ds_id))
        if mode == "dedicated":
            # Its {graph_name}_proj is behind the graph until the rebuild lands; reads say so.
            from backend.app.services.graph_cache import mark_source_stale
            await mark_source_stale(meta["workspace_id"], str(ds_id), "source_changed")
        # One job per projected commit of the key the graph is on: evict/restore churn at the
        # same commit on a key that stays collapses into it (the service's idempotent-replay
        # window; a load names its own asks), while a later change is never swallowed by an
        # earlier job that already ran — a key per GRAPH did exactly that for an hour — nor is a
        # new key (a switch to a build, a move) at the same commit answered with the job that
        # wrote the old one. The key's name goes in hashed, within the service's 255 characters.
        try:
            wm = await svc.projection_watermark(graph_id) or {}
        except Exception:                                # pragma: no cover - infra
            wm = {}
        pin = hashlib.sha1(str(wm.get("falkor_graph_name") or "").encode()).hexdigest()[:12]
        key = idempotency_key or f"gv-rollup-rebuild:{graph_id}:{wm.get('projected')}:{pin}"
        if agg is None:
            outcome = await _queue_on_control_plane(str(ds_id), key, mode)
        else:
            from backend.app.services.aggregation.schemas import AggregationTriggerRequest
            from backend.app.services.aggregation.service import ConflictError
            from backend.common.interfaces.provider import ProviderConfigurationError
            try:
                async with get_async_session() as s:
                    # idempotency_key: evict/restore churn (each restore is a full seed)
                    # collapses to one job per hour via the service's idempotent-replay window.
                    await agg.trigger(
                        str(ds_id),
                        AggregationTriggerRequest(idempotency_key=key, projection_mode=mode),
                        "api", s)
                logger.info("queued aggregation rebuild for ds=%s (rollups stale after projection)",
                            ds_id)
                outcome = "queued"
            except ConflictError:
                logger.info("rollup rebuild for ds=%s not queued yet: a job is already running",
                            ds_id)
                outcome = "active"
            except (ValueError, ProviderConfigurationError) as exc:   # misconfigured: none owed
                logger.info("rollup rebuild for ds=%s not queued: %s", ds_id, exc)
                outcome = "refused"
            except Exception as exc:                     # pragma: no cover - infra
                logger.warning("rollup rebuild for ds=%s could not be asked for: %s", ds_id, exc)
                outcome = "unreachable"
        await svc.note_rollup_ask(graph_id, None if mode == "dedicated" else outcome)
        return outcome
    return _hook


async def _queue_on_control_plane(ds_id: str, idempotency_key: str, mode: str) -> str:
    """Queue the rollup rebuild on the aggregation control plane — the same route and
    internal auth the insights purge uses for its post-purge rebuild. Never raises; answers
    ``queued``, ``active`` (409: a job is already running), ``unreachable`` (it could not be
    reached, or answered a 5xx: it failed, or is still starting) or ``refused`` (any other
    answer, logged loudly enough to act on)."""
    import os
    import httpx
    from backend.app.services.aggregation.internal_auth import internal_auth_headers

    base = os.getenv("AGGREGATION_SERVICE_URL", "http://localhost:8091")
    try:
        async with httpx.AsyncClient(
            base_url=base, timeout=httpx.Timeout(10.0, connect=3.0),
            headers=internal_auth_headers(),
        ) as client:
            resp = await client.post(
                f"/aggregation/data-sources/{ds_id}/jobs",
                params={"triggerSource": "api"},
                json={"projectionMode": mode, "idempotencyKey": idempotency_key},
            )
        if resp.status_code in (200, 201, 202):
            logger.info("queued aggregation rebuild for ds=%s on the control plane "
                        "(rollups stale after projection)", ds_id)
            return "queued"
        if resp.status_code == 409:
            logger.info("rollup rebuild for ds=%s not queued yet: a job is already active", ds_id)
            return "active"
        if resp.status_code >= 500:
            logger.warning("rollup rebuild for ds=%s not queued: the control plane answered "
                           "HTTP %s; asked again later", ds_id, resp.status_code)
            return "unreachable"
        logger.warning("rollup rebuild for ds=%s refused by the control plane (HTTP %s) — "
                       "rebuild via the aggregation UI", ds_id, resp.status_code)
        return "refused"
    except Exception as exc:                             # pragma: no cover - infra
        logger.warning("rollup rebuild for ds=%s could not reach the control plane (%s); asked "
                       "again later", ds_id, exc)
        return "unreachable"


async def _workspace_of(data_source_id: str) -> Optional[str]:
    async with get_async_session() as s:
        ds_row = await data_source_repo.get_data_source_orm(s, data_source_id)
    return getattr(ds_row, "workspace_id", None) if ds_row is not None else None


async def after_projection(data_source_id: str) -> None:
    """The projector's ``on_projected`` hook: committed main just landed in the data
    source's FalkorDB graph — by a publish, a merge, a revert, a bulk ingest, a sync, a
    rebuild or a heal; they all end here. Invalidate every cached read of it — the content
    generation, which rollup-endpoint keys embed too ("content.rollup"), so one bump covers
    the rollup cells a lineage change moves — then nudge the insights refresh, which also
    marks the materialised top-level payload dirty.

    The publish endpoints' own bump runs at COMMIT time, before the projection: a read in
    that window recomputes from the still-old graph and caches it under the new generation
    for an hour. This bump, after the data is really there, is the one that makes it right.
    Never raises."""
    try:
        ws = await _workspace_of(data_source_id)
        if ws:
            from backend.app.services.graph_cache import CacheScope, get_graph_cache
            cache = get_graph_cache()
            scope = CacheScope(str(ws), str(data_source_id), "")
            await cache.bump_generation(scope)
    except Exception as exc:                             # pragma: no cover - infra
        logger.warning("read-cache invalidation after projection of ds=%s skipped: %s",
                       data_source_id, exc)
    await nudge_stats_after_projection(data_source_id)


async def nudge_stats_after_projection(data_source_id: str) -> None:
    """The projector's ``on_projected`` hook: committed main state just
    landed in the data source's real FalkorDB graph (publish / merge /
    revert / bootstrap / resync), so nudge the insights counts poll —
    stats reflect the change within seconds instead of the idle poll
    interval. Cooldown-throttled and never raises (stats freshness is
    best-effort from the projection's perspective; the interval poll
    heals anything missed here)."""
    try:
        async with get_async_session() as s:
            ds_row = await data_source_repo.get_data_source_orm(s, data_source_id)
        if ds_row is None or not getattr(ds_row, "workspace_id", None):
            return
        if getattr(ds_row, "fork_of_data_source_id", None):
            return                                       # a fork's stats are not polled
        from backend.insights_service.enqueue import mark_stats_changed
        await mark_stats_changed(data_source_id, ds_row.workspace_id)
    except Exception as exc:                             # pragma: no cover - infra
        logger.debug("stats nudge for ds=%s skipped: %s", data_source_id, exc)


async def repair_projection_target(svc: GraphVersioningService, graph_id: str) -> Optional[str]:
    """Ensure ``graph_id`` projects into its data source's real FalkorDB graph, not an orphan
    ``gv_<id>`` that nothing reads. Returns a now-orphaned ``gv_*`` name safe to drop (else
    ``None``). Never raises — projection must proceed regardless of whether the repair succeeded.
    A key another versioned graph holds through any provider on the data source's server
    (``managed_sources.same_server_providers``) is not taken."""
    from backend.app.services.managed_sources import same_server_providers
    try:
        meta = await svc.get_graph(graph_id)
        ds_id = meta.get("data_source_id") if meta else None
        if not ds_id:
            return None
        async with get_async_session() as s:
            ds_row = await data_source_repo.get_data_source_orm(s, str(ds_id))
            if ds_row is None or not ds_row.graph_name:
                return None
            aliases = await same_server_providers(s, ds_row.provider_id)
        old = await svc.ensure_projection_target(
            graph_id=graph_id, falkor_graph_name=ds_row.graph_name, provider_aliases=aliases)
        # Only the synthetic orphan is safe to drop — never a real ds.graph_name or a fork's graph.
        if old and old != ds_row.graph_name and old.startswith("gv_"):
            return old
    except Exception as exc:
        logger.warning("projection-target repair for %s skipped: %s", graph_id, exc)
    return None
