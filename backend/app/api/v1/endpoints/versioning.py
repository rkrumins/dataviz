"""HTTP API for the versioned graph store — the ONLY path between the frontend
and Postgres (plan §1, §13).  The browser never connects to Postgres (or
FalkorDB) directly; it speaks to this router, which delegates to
:class:`GraphVersioningService`, the sole owner of the ``graphver`` store.

Boundary policy
---------------
* **Workspace-scoped.** Mounted at ``/{ws_id}/versioning`` like the rest of the
  data plane (``graph.py``).  Every ``graph_id`` is verified to belong to
  ``{ws_id}`` (:func:`graph_in_workspace`) so a valid permission in one workspace
  can't reach another tenant's graph by guessing an id.
* **Authenticated + RBAC.** A versioned graph is 1:1 with a data source, so the
  operations reuse the existing data-source permissions:
    - reads  → ``workspace:datasource:read``
    - writes → ``workspace:datasource:manage``
  Forking, and deleting or restoring a fork, need ``manage``; opening a PR needs only
  ``read`` (anyone who can see a fork may propose its changes); **merging** a PR into
  the base needs ``manage`` on the base's workspace — the governance gate (plan §12.5).
* **Typed contract.** camelCase request/response models; domain errors map to
  HTTP (merge conflict / integrity → 409 with the conflict set; unknown id → 404).
"""
from __future__ import annotations

import asyncio
import csv
import dataclasses
import inspect
import io
import json
import logging
import os
from contextlib import contextmanager
from datetime import datetime
from typing import Annotated, Any, Dict, Iterable, List, Literal, Optional, Union

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Path, Query, Request, Response, status
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StringConstraints, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.raw_path_route import RawPathSegmentRoute
from backend.common import ancestry_columns
from backend.common.models.property_job import PropertyJobOp
from backend.common.models.search import Predicate
from backend.common.property_patch import InvalidPatch, normalize_update
from backend.common.service_accounts import is_service_account
from backend.app.services.versioning.entity_audit import (
    HISTORY_DEFAULT_LIMIT, HISTORY_MAX_LIMIT, InvalidCursor, entity_history_page, entity_revision,
    entity_summary)
from backend.app.api.v1.feature_gate import require_feature
from backend.app.api.v1.capability_gate import require_ds_read_or_view
from backend.app.api.v1.versioning_gate import (SyncOverrides, fork_write_gate, require_forks_enabled,
                                                require_publish, require_publish_for_main,
                                                sync_override_gate)
from backend.app.auth import api_key_auth, api_key_errors
from backend.app.auth.dependencies import get_current_user, get_permission_claims, requires
from backend.app.common.bulkhead import Bulkhead, Busy
from backend.app.db.engine import get_db_session
from backend.app.db.repositories import (api_key_repo, data_source_repo, group_repo, notification_repo,
                                         provider_repo, service_account_repo, user_repo)
from backend.app.db.repositories.view_repo import resolve_user_ids
from backend.auth_service.interface import User
from backend.app.services.graph_cache import CacheScope, get_graph_cache
# Blank-model provisioning lives with the rest of managed-source provisioning.
from backend.app.services.managed_sources import (
    _graph_name_availability,
    assert_provider_usable,
    claim_graph_name,
    create_managed_data_source,
    drop_managed_data_source,
    register_aggregation,
    same_server_providers,
)
from backend.app.services import permission_service, playground_policy
from backend.app.services.feature_flags import FeatureDisabledError
from backend.app.services.permission_service import PermissionClaims, has_permission
from backend.app.services.projection_target import repair_projection_target
from backend.app.services.versioning import config as vconfig
from backend.app.services.versioning.cache_manager import acquire_lease, release_lease
from backend.app.services.versioning.change_index import ChangeOrigin
from backend.app.services.versioning.errors import (HTTP_MAPPED, DraftNotReadable, IneligibleMember,
                                                   IneligibleOwner, PublishRequired, ReviewRequired,
                                                   SelfMerge, ServiceAccountMember)
from backend.app.services.versioning.messaging import nudge_projection
from backend.app.services.versioning import update_progress
from backend.app.services.versioning.service import (
    AccessDenied,
    ApprovalRequired,
    ThreadsOpen,
    ChangeListTooLarge,
    ConcurrencyError,
    DiffTooLarge,
    GraphVersioningService,
    MergeConflict,
    NotUpToDate,
    OntologyViolation,
    PullRequestExists,
    Viewer,
)

logger = logging.getLogger(__name__)

# Matched on the RAW path so an encoded '/' stays inside its parameter — entity ids
# carry URNs with paths (`…bucket/key…`, and edge ids built from two of them), which
# the decoded path would split into a 404 (see RawPathSegmentRoute).
router = APIRouter(route_class=RawPathSegmentRoute)


# ── Admin feature flags (Admin → Features) ────────────────────────────────────
#
# `graphExportEnabled` closes a real hole. An admin could turn OFF "Export layers"
# (`semanticLayerExportEnabled`), watch the page go green, and believe their lineage could not
# leave the product — while the graph DATA itself walked out through the export job and its
# download, which no flag covered. Locking the schema and leaving the data open is the kind of
# gap that only looks safe.
#
# The DOWNLOAD carries the gate as well as the job. Gating creation alone would stop new exports
# while an already-queued one stayed collectable: the file leaves anyway, and the admin thinks
# they shut the door.
_GATE_GRAPH_EXPORT = require_feature("graphExportEnabled")

# `blankModelsEnabled` is the provenance switch. A hand-drawn model looks exactly like a discovered
# one on the canvas, and once it's in the estate nobody downstream can tell which is which. Until
# now the only way to forbid it was to turn version control off entirely — which also took drafts,
# reviews and history with it, so nobody ever did.
_GATE_BLANK_MODELS = require_feature("blankModelsEnabled")

# Permission constants (a graph is a data source — reuse its perms).
_READ = "workspace:datasource:read"
_MANAGE = "workspace:datasource:manage"
# Advancing main (publish, merge, revert, restore, sync) also needs publish. No API key holds it: a
# key publishes a draft or merges its review where its owner does (``require_publish``).
_PUBLISH = "workspace:datasource:publish"


async def viewer_ctx(
    ws_id: str,
    user: User = Depends(get_current_user),
    claims: PermissionClaims = Depends(get_permission_claims),
) -> Viewer:
    """Who is asking, for scoping draft/PR reads: the caller's id + whether they hold
    ``datasource:manage`` and ``datasource:read`` in this workspace (read opens public drafts;
    neither opens a private one). Cheap — claims come from the token; no DB hit. Teams aren't read
    here: the service looks them up when a team's row could decide (``_load_actor_groups``).
    Endpoints still keep their ``requires(_READ)`` gate for the baseline."""
    return Viewer(actor=user.id, can_manage=has_permission(claims, _MANAGE, workspace_id=ws_id),
                  can_read=has_permission(claims, _READ, workspace_id=ws_id))


# --------------------------------------------------------------------------- #
# Service + tenant-isolation dependencies                                      #
# --------------------------------------------------------------------------- #
_service = GraphVersioningService()


def get_versioning_service() -> GraphVersioningService:
    """Injectable service handle (overridable in tests)."""
    return _service


_ie_service = None


def get_import_export_service():
    """Injectable Import/Export service (reuses the versioning singleton; overridable in tests)."""
    global _ie_service
    if _ie_service is None:
        from backend.app.services.versioning.import_export.service import ImportExportService
        _ie_service = ImportExportService(
            versioning=_service, scope_resolver=_resolve_export_view_scope,
            ontology_resolver=_resolve_ontology_types,
            layout_writer=_write_view_import_assignments,
            publish_hook=_publish_from_job, replace_scope_resolver=_view_export_scope,
            identity_resolver=_resolve_node_identity_for_import, fork_hook=_fork_from_job,
            save_hook=_save_from_job, property_targets=_property_targets_from_job,
            property_write_context=_property_write_context,
            property_draft_matches=_property_draft_matches_from_job)
    return _ie_service


_read_factory = None  # lazily built FalkorDB read-client factory (name -> graph)


def get_falkor_read_factory():
    """FalkorDB graph factory for the hot traversal path AND the interactive projector
    (overridable in tests; returns ``None`` → reads fall back to Postgres). Contract:
    ``(name, provider_id=None) -> graph | awaitable`` — registry-backed, so each graph
    routes to its data source's pinned FalkorDB instance, env instance as fallback."""
    global _read_factory
    if _read_factory is None:
        try:
            from backend.app.providers.falkor_graph_registry import make_registry_graph_factory
            _read_factory = make_registry_graph_factory()
        except Exception:   # pragma: no cover - infra
            try:
                from backend.app.services.versioning.projection import make_falkor_graph_factory
                _read_factory = make_falkor_graph_factory()
                logger.warning("registry graph factory unavailable — using env FalkorDB instance")
            except Exception as exc:
                logger.warning("FalkorDB read factory unavailable, reads use Postgres: %s", exc)
                _read_factory = False   # sentinel: tried and failed
    return _read_factory or None


_projector = None  # lazily built FalkorDB projector for synchronous read-your-writes projection
_SYNC_PROJECTION_TIMEOUT_SECS = 10.0


def _get_projector():
    """Projector for synchronous projection after an interactive write, built once over the SAME
    cached FalkorDB pool as the read path. ``None`` when FalkorDB is unavailable → the caller defers
    to the async worker + Postgres read fallback."""
    global _projector
    if _projector is None:
        factory = get_falkor_read_factory()
        if factory is None:
            return None
        from backend.app.services.versioning.projection import FalkorProjector
        from backend.app.services.projection_target import (
            make_rollup_rebuild_hook, after_projection,
            resolve_aggregation_edge_types, resolve_containment_edge_types,
        )

        def _agg_service():
            # Lazy app.state lookup (deferred import — main imports this module at startup).
            try:
                from backend.app.main import app as _app
                return getattr(_app.state, "aggregation_service", None)
            except Exception:                            # pragma: no cover - import shape
                return None

        # edge_types_resolver: the interactive post-merge projection is usually the FIRST (and,
        # once it advances the watermark, the ONLY) pass over a merge's window — without it the
        # merged lineage would never reach the :AGGREGATED rollups. on_rollups_stale: an
        # interactive FULL seed (e.g. after a repin) wipes the rollups with the graph, and the
        # async worker won't re-walk it once the watermark advances — queue the rebuild here too.
        _projector = FalkorProjector(
            factory, edge_types_resolver=resolve_aggregation_edge_types,
            on_rollups_stale=make_rollup_rebuild_hook(_agg_service),
            on_projected=after_projection,
            containment_resolver=resolve_containment_edge_types)
    return _projector


async def _repair_projection_target(graph_id: str) -> Optional[str]:
    """Ensure a graph projects into the data source's REAL FalkorDB graph (the one the canvas reads),
    not an orphan ``gv_<id>``. This lives at the app layer because only here can we read the data
    source's ``graph_name`` (the graphver store may be a separate DB). Self-heals graphs created
    before the name was injected. Returns a now-orphaned ``gv_*`` name to drop (else ``None``).
    Never raises — projection proceeds regardless. The async worker self-heals via the same shared
    resolver, injected into its projector (``FalkorProjector(target_resolver=...)``)."""
    return await repair_projection_target(get_versioning_service(), graph_id)


async def project_now(graph_id: str) -> None:
    """Refresh a graph's FalkorDB cache up to its committed head, run IN-PROCESS as a FastAPI
    background task right after a main-advancing write — so the cache catches up promptly without
    depending on a separate projection worker (the original "merge has no effect" cause). NEVER
    raises (the Postgres commit already landed). On any failure (FalkorDB down/slow/apply error) or
    when FalkorDB is unconfigured, defer to the async worker via ``nudge_projection``; the
    watermark-gated Postgres read fallback (and the "refreshing" badge) cover the brief window.
    Then ``main``'s newest revisions are kept as their own changes, which History's looks at them
    and compares of them are composed from (``change_sets.py``)."""
    try:
        await _project_now(graph_id)
    finally:
        try:
            await get_versioning_service().keep_recent_revisions(graph_id)
        except Exception:  # noqa: BLE001 — kept when first asked for instead
            logger.warning("keeping the newest revisions of %s failed", graph_id, exc_info=True)


async def _project_now(graph_id: str) -> None:
    orphan = await _repair_projection_target(graph_id)   # pin projection to the real graph (self-heal)
    proj = _get_projector()
    if proj is None:
        await nudge_projection(graph_id)
        return
    try:
        # The old gv_* copy is unused once the pin moved off it — reclaim its RAM now, whether
        # the pass runs here or in the worker: the repair hands it back only once, and the
        # worker's own repair finds the pin already moved.
        if orphan:
            try:
                # Route the GRAPH.DELETE to the graph's PINNED instance. Without the
                # provider_id the factory falls back to the env-default instance —
                # the delete would miss the orphan (leaking its RAM) and, worse,
                # could delete a same-named graph that exists over there.
                wm = await get_versioning_service().projection_watermark(graph_id)
                await proj.drop_graph(orphan, wm.get("falkor_provider"))
            except Exception as exc:
                logger.warning("could not drop orphan projection graph %s: %s", orphan, exc)
        if not await proj.fits_inline(graph_id):
            # Too large to finish inside the request: the worker projects it.
            await nudge_projection(graph_id)
            return
        await asyncio.wait_for(proj.project_graph(graph_id, respect_backoff=True),
                               _SYNC_PROJECTION_TIMEOUT_SECS)
    except Exception as exc:
        logger.warning("synchronous projection for %s failed; deferring to async worker: %s", graph_id, exc)
        await nudge_projection(graph_id)


# Per-graph in-process guard for EXPLICIT rebuilds: a full reseed is a long-running background
# task; a second concurrent one for the same graph is redundant load and would race the first's
# clean wipe. Check + add have no await between them, so they're atomic on the event loop.
_rebuild_inflight: set = set()


async def rebuild_now(graph_id: str) -> None:
    """Run an operator-requested FULL rebuild in-process, with a budget a real reseed can
    actually finish under (`REBUILD_SYNC_TIMEOUT_SECS`, default 15 min) — unlike `project_now`,
    whose 10s ceiling exists to keep post-write catch-ups snappy but cancels any non-trivial
    full reseed. NEVER raises: on failure/timeout `project_graph`'s own handler has already
    reset status→idle and recorded `last_error`, which the watermark endpoint now surfaces —
    the Data health UI converges to a terminal failed state instead of spinning forever. An
    evicted graph's rebuild is a request for its load (residency, doc 17)."""
    if graph_id in _rebuild_inflight:
        return
    _rebuild_inflight.add(graph_id)
    try:
        proj = _get_projector()
        if proj is None:
            await nudge_projection(graph_id)             # worker deployments pick it up
            return
        result = await asyncio.wait_for(
            proj.project_graph(graph_id), vconfig.REBUILD_SYNC_TIMEOUT_SECS)
        if result.get("skipped") in ("in-flight", "superseded"):
            # Another pass held the graph, or overtook this one: the rebuild still has to run.
            await nudge_projection(graph_id)
        elif result.get("skipped") in ("evicted", "waiting_capacity"):
            from backend.app.services.versioning.residency import request_load
            await request_load(graph_id)
    except (Exception, asyncio.CancelledError) as exc:
        # `except Exception` alone would let the wait_for timeout (CancelledError, a
        # BaseException) escape into the BackgroundTasks runner unlogged — the old
        # silent-death mode of the 10s path. status/last_error are already reset by
        # project_graph's handler; here we only log and hand off to the async worker.
        logger.warning("explicit rebuild for %s did not complete: %s", graph_id, exc)
        try:
            await nudge_projection(graph_id)
        except Exception:                                # pragma: no cover - infra
            pass
    finally:
        _rebuild_inflight.discard(graph_id)


async def _bump_main_cache(graph_id: str) -> None:
    """Invalidate the canvas read-cache for a graph's MAIN after a main-advancing write, so a merged
    change (a delete included) shows immediately instead of being served stale from Redis for the
    cache TTL. Main reads are cached under branch="" (fresh hot path) and branch=main_id (stale
    Postgres fallback), so we bump both. Awaited (not backgrounded) so the client's next read can't
    race ahead of the invalidation. Never raises — invalidation must not fail the user's write."""
    try:
        svc = get_versioning_service()
        meta = await svc.get_graph(graph_id)
        ws = str(meta.get("workspace_id") or "") if meta else ""
        if not ws:
            return
        ds = str(meta.get("data_source_id") or "")
        main_id = await svc.main_branch_id(graph_id)
        cache = get_graph_cache()
        await cache.bump_generation(CacheScope(ws, ds, ""))
        await cache.bump_generation(CacheScope(ws, ds, main_id))
    except Exception as exc:
        logger.warning("read-cache invalidation for %s skipped: %s", graph_id, exc)


async def _touch_views_data_updated(graph_id: str, actor: str) -> None:
    """Stamp ``data_updated_at``/``data_updated_by`` on every live view that reads the graph's
    data source after a main-advancing write (publish / MR merge / fork-PR merge / revert), so
    Explorer's "last updated" reflects DATA changes, not just settings edits
    (``view_repo.touch_views_data_updated``, which an external graph's reconcile sweep calls
    too); awaited inline like ``_bump_main_cache``. Best-effort by contract — the graphver
    commit already landed and the management DB may be a separate instance (no 2PC), so a
    failure here logs and never fails the user's write; the staleness self-corrects on the next
    publish. Interactive main write-throughs (``/graph/changes`` on main) are deliberately
    excluded — the canvas requires a draft, so every user-visible data change reaches one of the
    four call sites."""
    try:
        svc = get_versioning_service()
        meta = await svc.get_graph(graph_id)
        ds = str(meta.get("data_source_id") or "") if meta else ""
        if not ds:
            return
        from backend.app.db.engine import get_async_session
        from backend.app.db.repositories import view_repo
        async with get_async_session() as session:
            await view_repo.touch_views_data_updated(session, ds, actor, changes={"graphId": graph_id})
            await session.commit()
    except Exception as exc:
        logger.warning("view data-freshness stamp for %s skipped: %s", graph_id, exc)


async def _ensure_view_layout_overlay(view_id: Optional[str], branch_id: Optional[str]) -> None:
    """Snapshot a view's published base layout into its branch overlay when a draft is opened
    FOR that view — the fork-point base for the eventual 3-way layout promote (BSL Phase 6). On
    first open the overlay's effective layout EQUALS the base, so nothing changes for readers
    until the draft edits it. Idempotent: resuming an existing draft returns the existing row
    (no duplicate, base not re-snapshotted).

    Best-effort by contract, mirroring ``_touch_views_data_updated``: a draft opened off any
    particular view (``view_id`` absent) creates no overlay, and overlay bookkeeping — including
    ``ensure_overlay`` raising on a since-deleted view — must NEVER fail the user's draft open
    (the write path lazily ensures the overlay on first edit as the fallback)."""
    if not view_id or not branch_id:
        return
    try:
        from backend.app.db.engine import get_async_session
        from backend.app.db.repositories import view_repo
        async with get_async_session() as session:
            await view_repo.ensure_overlay(session, view_id, branch_id)
            await session.commit()
    except Exception as exc:
        logger.warning("layout overlay ensure for view %s / branch %s skipped: %s",
                       view_id, branch_id, exc)


async def _drop_view_layout_overlays(branch_id: Optional[str]) -> None:
    """Discard a branch's layout overlays when its draft is abandoned — layout edits vanish with
    the draft (Git-like), so a later draft on the same view forks from the published base again.
    Best-effort, mirroring ``_touch_views_data_updated``."""
    if not branch_id:
        return
    try:
        from backend.app.db.engine import get_async_session
        from backend.app.db.repositories import view_repo
        async with get_async_session() as session:
            await view_repo.drop_overlays_for_branch(session, branch_id)
            await session.commit()
    except Exception as exc:
        logger.warning("layout overlay drop for branch %s skipped: %s", branch_id, exc)


async def _promote_view_layout_overlay(branch_id: Optional[str], actor: str) -> None:
    """Fold a draft's layout overlay into the published base on publish / MR merge — the layer &
    assignment CREATES, UPDATES and DELETES the draft made are 3-way-merged (vs the fork-point base)
    into ``views.config`` so the published version reflects them, then the overlay is deleted. Runs
    AFTER the graphver commit lands; best-effort by contract (mirroring ``_touch_views_data_updated``:
    the management DB may be separate, no 2PC), so a failure logs and never fails the user's merge —
    the overlay simply stays until a later publish retries."""
    if not branch_id:
        return
    try:
        from backend.app.db.engine import get_async_session
        from backend.app.db.repositories import view_repo
        async with get_async_session() as session:
            await view_repo.promote_overlays_for_branch(session, branch_id, actor=actor)
            await session.commit()
    except Exception as exc:
        logger.warning("layout overlay promote for branch %s skipped: %s", branch_id, exc)


async def graph_in_workspace(
    ws_id: str,
    graph_id: str,
    request: Request,
    svc: GraphVersioningService = Depends(get_versioning_service),
) -> dict:
    """Resolve a graph and assert it lives in ``ws_id`` — 404 (not 403) on a
    cross-tenant miss so graph existence doesn't leak across workspaces.

    A graph in the trash is gone too: deleting its data source hides it from every read at
    once, and one being purged is coming apart row by row.

    An API key must also cover the data source behind the graph. A change to a fork needs forks
    on (``fork_write_gate``)."""
    meta = await svc.get_graph(graph_id)
    if meta is None or meta.get("deleted_at") or meta["workspace_id"] != ws_id:
        raise HTTPException(status_code=404, detail="graph not found in workspace")
    await api_key_auth.hold_to_data_source(request, meta.get("data_source_id"), ws_id)
    if meta.get("fork_parent_graph_id"):
        await fork_write_gate(request)
    return meta


async def pr_in_workspace(
    ws_id: str,
    pr_id: str,
    request: Request,
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
) -> dict:
    """Resolve a PR and assert its **base** graph lives in ``ws_id`` (the merge is governed by the
    base owner's workspace) AND that the caller may see it: its author, an assigned reviewer, or,
    for a draft's review, whoever may read the draft; a fork's PR, a manager. Anyone else gets 404
    (don't leak that the PR exists). An API key must also cover the base graph's data source. A
    change to a fork's review, or to a review into a fork, needs forks on (``fork_write_gate``)."""
    pr = await svc.get_pr(pr_id)
    if pr is None:
        raise HTTPException(status_code=404, detail="pull request not found")
    base = await svc.get_graph(str(pr["target_graph_id"]))
    if base is None or base.get("deleted_at") or base["workspace_id"] != ws_id:
        raise HTTPException(status_code=404, detail="pull request not found in workspace")
    if not await _sees_pr(svc, pr, viewer):
        raise HTTPException(status_code=404, detail="pull request not found in workspace")
    await api_key_auth.hold_to_data_source(request, base.get("data_source_id"), ws_id)
    from_fork = not (pr.get("source_graph_id") and pr["source_graph_id"] == pr.get("target_graph_id"))
    if from_fork or base.get("fork_parent_graph_id"):
        await fork_write_gate(request)
    return pr


async def _sees_pr(svc: GraphVersioningService, pr: dict, viewer: Viewer) -> bool:
    """:meth:`GraphVersioningService._pulls_filtered`'s rule for one PR."""
    if pr.get("actor") == viewer.actor or viewer.actor in (pr.get("reviewers") or []):
        return True
    if not (pr.get("source_graph_id") and pr["source_graph_id"] == pr.get("target_graph_id")):
        return viewer.can_manage
    try:
        await svc.assert_branch_readable(graph_id=str(pr["target_graph_id"]),
                                         branch_id=str(pr["source_branch_id"]), viewer=viewer)
    except (AccessDenied, ValueError):
        return False
    return True


async def view_in_workspace(
    ws_id: str,
    view_id: str,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> dict:
    """Resolve a view (management DB) and assert it lives in ``ws_id`` — 404 on a cross-tenant
    miss. Views live in the management store, not the versioning store, so this is a separate
    lookup (no cross-store join); it returns the view's ``data_source_id`` for PR scoping. An API
    key must also cover that data source: the PRs listed are the source's."""
    from backend.app.db.models import ViewORM
    v = await session.get(ViewORM, view_id)
    if v is None or v.workspace_id != ws_id:
        raise HTTPException(status_code=404, detail="view not found in workspace")
    await api_key_auth.hold_to_data_source(request, v.data_source_id, ws_id)
    return {"view_id": v.id, "data_source_id": v.data_source_id, "workspace_id": v.workspace_id}


@contextmanager
def _domain_errors():
    """Translate service domain exceptions into HTTP responses."""
    try:
        yield
    except HTTP_MAPPED as exc:       # first: BranchNotOpen is a ValueError, answered 404 below
        raise HTTPException(status_code=exc.status_code, detail=exc.detail, headers=exc.headers)
    except MergeConflict as exc:
        raise HTTPException(status_code=409, detail={
            "type": "merge_conflict", "conflicts": exc.conflicts,
            **({"seeds": exc.seeds} if exc.seeds else {}),
        })
    except OntologyViolation as exc:
        raise HTTPException(status_code=422, detail={"type": "ontology_violation", "violations": exc.violations})
    except DraftNotReadable:         # before AccessDenied: a 404, as for a branch that doesn't exist
        raise HTTPException(status_code=404, detail="unknown branch")
    except AccessDenied as exc:
        raise HTTPException(status_code=403, detail={"type": "access_denied", "message": str(exc)})
    except ApprovalRequired as exc:
        said = (f"This review needs approval from everyone asked before it merges: {exc.have} of "
                f"{exc.required} have approved." if exc.pending else
                f"This review needs {exc.required} approval{'s' if exc.required != 1 else ''} before it "
                f"merges; it has {exc.have}.")
        if exc.stale:
            said += (f" {len(exc.stale)} approved an earlier version and "
                     f"{'is' if len(exc.stale) == 1 else 'are'} asked again.")
        raise HTTPException(status_code=409, detail={"type": "approval_required", "pending": exc.pending,
                                                     "stale": exc.stale, "required": exc.required,
                                                     "have": exc.have, "message": said})
    except ThreadsOpen as exc:
        raise HTTPException(status_code=409, detail={
            "type": "threads_open", "open": exc.count,
            "message": f"{exc.count} open thread(s): resolve them before this review merges"})
    except NotUpToDate as exc:
        raise HTTPException(status_code=409, detail={
            "type": "not_up_to_date", "branchId": exc.branch_id, "behindBy": exc.behind_by,
            "reason": exc.reason, "message": str(exc)})
    except PullRequestExists as exc:
        # Carries the EXISTING prId so the client can route the user to the review that already
        # covers this branch, rather than dead-ending them on "no".
        raise HTTPException(status_code=409, detail={
            "type": "pull_request_exists", "prId": exc.pr_id, "branchId": exc.branch_id,
            "title": exc.title, "message": str(exc)})
    except ConcurrencyError as exc:
        raise HTTPException(status_code=409, detail={"type": "integrity", "message": str(exc)})
    except DiffTooLarge as exc:
        raise HTTPException(status_code=409, detail={
            "type": "too_large_for_tree", "changed": exc.changed, "limit": exc.limit,
            # A fork's review lists its changes as a window of the fork's main.
            **({"list": exc.listing} if exc.listing else {}),
            "message": str(exc)})
    except FeatureDisabledError as exc:   # as main.py answers it, so a queued publish keeps it too
        raise HTTPException(status_code=403, detail={
            "type": "feature_disabled", "feature": exc.feature, "message": exc.message})
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


async def _live_containment_types(
    session: AsyncSession, workspace_id: Optional[str], data_source_id: Optional[str],
) -> List[str]:
    """The CURRENT ontology's containment edge types (live, never a stored snapshot, never
    hardcoded), driving the delete cascade on the provider-independent versioning write
    paths (checkpoint/sync). Resolved straight from the ontology service (management DB) —
    no provider needed, so it keeps the versioning store provider-independent. Best-effort:
    [] on failure, so the cascade still cleans the node + its own edges. A list of their names
    that also says which point child -> parent, as the ontology declares (``ContainmentTypes``):
    the write path judges each link's parent and child by it."""
    try:
        from backend.app.ontology.adapters.sqlalchemy_repo import SQLAlchemyOntologyRepository
        from backend.app.ontology.service import LocalOntologyService
        from backend.app.services.view_placement import ContainmentTypes, containment_from_ontology
        ont = LocalOntologyService(SQLAlchemyOntologyRepository(session))
        resolved = await ont.resolve(workspace_id=workspace_id, data_source_id=data_source_id)
        return ContainmentTypes(getattr(resolved, "containment_edge_types", None) or [],
                                containment_from_ontology(resolved))
    except Exception:
        logger.exception("containment-type resolution failed (ws=%s ds=%s)", workspace_id, data_source_id)
        return []


async def _live_containment_map(
    session: AsyncSession, workspace_id: Optional[str], data_source_id: Optional[str],
) -> Dict[str, bool]:
    """The CURRENT ontology's containment edge types WITH their direction (``{TYPE: child is
    source}``), for the placement contract's view-scoped import roots. Best-effort like
    :func:`_live_containment_types`: {} on failure."""
    try:
        from backend.app.ontology.adapters.sqlalchemy_repo import SQLAlchemyOntologyRepository
        from backend.app.ontology.service import LocalOntologyService
        from backend.app.services.view_placement import containment_from_ontology
        ont = LocalOntologyService(SQLAlchemyOntologyRepository(session))
        resolved = await ont.resolve(workspace_id=workspace_id, data_source_id=data_source_id)
        return containment_from_ontology(resolved)
    except Exception:
        logger.exception("containment-direction resolution failed (ws=%s ds=%s)", workspace_id, data_source_id)
        return {}


async def _pr_containment_types(svc, session, ws_id, pr) -> List[str]:
    """Containment edge types for a PR's hierarchical diff, resolved from the **base** graph's
    data source (the side the merge lands on)."""
    base = await svc.get_graph(str(pr["target_graph_id"]))
    return await _live_containment_types(session, ws_id, base.get("data_source_id") if base else None)


async def _live_ontology_rules(
    session: AsyncSession, workspace_id: Optional[str], data_source_id: Optional[str],
    *, fail_closed: bool = False,
):
    """The CURRENT assigned ontology's rich rules (``OntologyRules``) for the commit-boundary
    gate, or ``None`` when the data source has no *explicitly assigned* ontology — the
    system-default/introspection fallback layers must NOT retroactively gate legacy graphs
    that never opted into an ontology. Mirrors :func:`_live_containment_types` (live, never a
    stored snapshot). Best-effort ``None`` on failure — unless ``fail_closed`` (blank graphs
    are contractually strict; a write that can't resolve its rules must not slip through)."""
    if not data_source_id:
        return None
    try:
        from backend.app.db.repositories.data_source_repo import get_data_source_orm
        from backend.app.ontology.adapters.sqlalchemy_repo import SQLAlchemyOntologyRepository
        from backend.app.ontology.rules import resolved_ontology_to_rules
        from backend.app.ontology.service import LocalOntologyService
        ds = await get_data_source_orm(session, data_source_id)
        if ds is None or not ds.ontology_id:
            if fail_closed:
                raise HTTPException(status_code=422, detail={
                    "type": "ontology_required",
                    "message": "This graph is ontology-governed but its data source has no "
                               "assigned ontology; assign one to resume editing."})
            return None
        ont = LocalOntologyService(SQLAlchemyOntologyRepository(session))
        resolved = await ont.resolve(workspace_id=workspace_id, data_source_id=data_source_id)
        return resolved_ontology_to_rules(resolved)
    except HTTPException:
        raise
    except Exception:
        logger.exception("ontology-rules resolution failed (ws=%s ds=%s)", workspace_id, data_source_id)
        if fail_closed:
            raise HTTPException(status_code=503, detail={
                "type": "ontology_unavailable",
                "message": "The ontology for this graph could not be resolved; writes are "
                           "blocked until it is available again."})
        return None


async def _pr_ontology_rules(svc, session, ws_id, pr):
    """Rich rules for a merge request, resolved from the **base** graph's data source
    (the side the merge lands on) — same scoping as :func:`_pr_containment_types`."""
    base = await svc.get_graph(str(pr["target_graph_id"]))
    return await _rules_for_meta(session, ws_id, base)


async def _rules_for_meta(session: AsyncSession, ws_id: str, meta: Optional[dict]):
    """Rules for a graph's data source from its ``graph_in_workspace`` meta;
    ``kind == 'blank'`` graphs fail closed (they are contractually ontology-governed),
    others degrade to ``None`` (legacy behavior)."""
    if not meta:
        return None
    return await _live_ontology_rules(
        session, ws_id, meta.get("data_source_id"),
        fail_closed=(meta.get("kind") == "blank"))


async def _node_identity_for_meta(session: AsyncSession, meta: Optional[dict]):
    """The resolved node-identity mapping of a graph's data source (from its ``graph_in_workspace``
    meta), for the writes that keep each node's own name and identity properties in step
    (``node_identity.bind_node_write``). Best-effort: ``None`` — nothing bound, as before binding
    existed — when it can't be read."""
    ds_id = (meta or {}).get("data_source_id")
    if not ds_id:
        return None
    try:
        from backend.app.services.node_identity import load_node_identity
        return await load_node_identity(session, ds_id)
    except Exception:
        # Says what failed, not which source: the id traces back to the request (log injection).
        logger.exception("node-identity resolution failed: nothing is bound")
        return None


# --------------------------------------------------------------------------- #
# Models (camelCase wire, snake_case Python — matches the app convention)       #
# --------------------------------------------------------------------------- #
class _ApiModel(BaseModel):
    model_config = ConfigDict(populate_by_name=True)


class CreateGraphRequest(_ApiModel):
    data_source_id: str = Field(alias="dataSourceId")
    workspace_id: str = Field(alias="workspaceId")
    kind: str = "manual"
    base_ontology_id: Optional[str] = Field(default=None, alias="baseOntologyId")
    tenant_id: Optional[str] = Field(default=None, alias="tenantId")
    # Inline ontology vocabulary {entityTypes, edgeTypes} + strict|permissive.
    ontology_spec: Optional[dict] = Field(default=None, alias="ontologySpec")
    ontology_enforcement: Optional[str] = Field(default=None, alias="ontologyEnforcement")


class OpenDraftRequest(_ApiModel):
    name: Optional[str] = None
    originating_view_id: Optional[str] = Field(default=None, alias="originatingViewId")
    # Deprecated: a draft is shared by adding members. Kept so older clients still open one; it
    # opens a private draft unless ``visibility`` says otherwise.
    shared: bool = False
    # Omitted: the data source's policy decides (``drafts_policy``).
    visibility: Optional[Literal["public", "private"]] = None


class BranchMemberRequest(_ApiModel):
    subject_type: Literal["user", "group"] = Field(alias="subjectType")
    subject_id: str = Field(alias="subjectId")
    role: Literal["viewer", "editor", "maintainer"]


class UpdateBranchRequest(_ApiModel):
    """Patch a draft's metadata. Omitted fields are left unchanged; ``""`` clears name/description.
    ``isShared`` is refused (422): a draft is shared through its members, and its level changes
    through its own route."""
    name: Optional[str] = None
    description: Optional[str] = None
    is_shared: Optional[bool] = Field(default=None, alias="isShared")


class StageOp(_ApiModel):
    op: str = Field(description="create | update | delete")
    entity_kind: str = Field(alias="entityKind", description="node | edge")
    entity_id: Optional[str] = Field(default=None, alias="entityId")
    payload: Optional[dict] = None
    ref: Optional[str] = None
    change_reason: Optional[str] = Field(default=None, alias="changeReason")
    unset_properties: Optional[List[str]] = Field(
        default=None, alias="unsetProperties",
        description="update only: property names to remove (an update merges properties key by key).")


def _stage_ops(ops: List[StageOp]) -> List[dict]:
    """Staged ops as the service takes them: an update's ``unsetProperties`` becomes the one
    internal removal form (``property_patch``). A contradictory patch is a 422."""
    out = []
    for op in ops:
        staged = op.model_dump(exclude_none=True)
        unset = staged.pop("unset_properties", None)
        try:
            if unset and staged.get("op") != "update":
                raise InvalidPatch(f"unsetProperties applies to an update, not a {staged.get('op')}")
            if unset:
                staged["payload"] = normalize_update(staged.get("payload"), unset)
        except InvalidPatch as exc:
            raise HTTPException(status_code=422, detail={"type": "invalid_patch", "message": str(exc)})
        out.append(staged)
    return out


class StageRequest(_ApiModel):
    ops: List[StageOp]


class CheckpointRequest(_ApiModel):
    message: Optional[str] = None
    resolutions: Optional[Dict[str, Optional[dict]]] = None


class PublishRequest(_ApiModel):
    message: str
    resolutions: Optional[Dict[str, Optional[dict]]] = None


class RevertRequest(_ApiModel):
    message: Optional[str] = None


class RestorePreviewResponse(_ApiModel):
    """Exact impact of restoring main to a commit (same compute as the write) — or, past
    ``_RESTORE_PREVIEW_MAX_TOUCHED`` entities, ``approximate`` with ``touchedEstimate`` and zero
    per-kind counts (the dialog then says "roughly N items")."""
    commits_undone: int = Field(alias="commitsUndone")
    nodes: Dict[str, int]
    edges: Dict[str, int]
    approximate: bool = False
    touched_estimate: Optional[int] = Field(default=None, alias="touchedEstimate")


class RebaseRequest(_ApiModel):
    resolutions: Optional[Dict[str, Optional[dict]]] = None


class MergePrRequest(_ApiModel):
    message: str
    resolutions: Optional[Dict[str, Optional[dict]]] = None
    # A draft's review: ``accepted`` merges only its accepted changes, and the draft keeps the rest.
    mode: Literal["all", "accepted"] = "all"
    # With ``accepted``: also discard the rejected changes from the draft (one restore commit), so
    # what stays on it is what nobody decided yet.
    discard_rejected: bool = Field(default=False, alias="discardRejected")


class ApproveRequest(_ApiModel):
    # The source head the reviewer saw: 409 head_moved when the draft has moved on since.
    expected_head_commit_id: Optional[str] = Field(default=None, alias="expectedHeadCommitId")


class CreateGraphResponse(_ApiModel):
    graph_id: str = Field(alias="graphId")
    main_branch_id: str = Field(alias="mainBranchId")
    genesis_commit_id: str = Field(alias="genesisCommitId")


class CreateBlankGraphRequest(_ApiModel):
    """Self-service blank lineage model: one call provisions the manual data source,
    the genesis-only versioned graph (strict, ontology-governed), and registers it
    with aggregation. ``graphName`` is the user-chosen PHYSICAL FalkorDB key the
    model lives under (validated: slug rules, reserved prefixes, per-provider
    uniqueness); omitted → a collision-proof ``blank_<ds_id>`` is minted."""
    name: str = Field(min_length=1, max_length=200)
    description: Optional[str] = None
    provider_id: str = Field(alias="providerId")
    ontology_id: str = Field(alias="ontologyId")
    graph_name: Optional[str] = Field(default=None, alias="graphName", max_length=64)


class GraphNameCheckResponse(_ApiModel):
    available: bool
    normalized: str
    reason: Optional[str] = None
    #: A free name when this one is taken (e.g. "data_lineage" -> "data_lineage_2").
    #: Advisory: provisioning re-checks under the advisory lock and is the authority.
    suggestion: Optional[str] = None


class BlankGraphResponse(_ApiModel):
    data_source_id: str = Field(alias="dataSourceId")
    graph_id: str = Field(alias="graphId")
    main_branch_id: str = Field(alias="mainBranchId")
    graph_name: str = Field(alias="graphName")
    label: str


class ResolveRequest(_ApiModel):
    data_source_id: str = Field(alias="dataSourceId")
    originating_view_id: Optional[str] = Field(default=None, alias="originatingViewId")


class DraftRefModel(_ApiModel):
    branch_id: str = Field(alias="branchId")
    head_commit_id: Optional[str] = Field(default=None, alias="headCommitId")
    base_commit_seq: Optional[int] = Field(default=None, alias="baseCommitSeq")
    originating_view_id: Optional[str] = Field(default=None, alias="originatingViewId")


class ResolveResponse(_ApiModel):
    graph_id: str = Field(alias="graphId")
    main_branch_id: str = Field(alias="mainBranchId")
    main_head_commit_seq: int = Field(alias="mainHeadCommitSeq")
    my_draft: Optional[DraftRefModel] = Field(default=None, alias="myDraft")
    # manual | authoritative | hybrid | blank — lets the UI distinguish a genesis-only
    # BLANK model (guided empty canvas) from a not-yet-seeded graph (bootstrap CTA).
    kind: str = "manual"
    # The in-flight (or failed) "enable version control" job, when the graph is still at
    # genesis — so a reload lands back on live progress instead of the enable CTA.
    bootstrap: Optional[dict] = None
    # live | frozen (editing paused), and the rev a freeze or unfreeze compares against.
    lifecycle_state: str = Field(default="live", alias="lifecycleState")
    lifecycle_rev: int = Field(default=0, alias="lifecycleRev")


class LifecycleRequest(_ApiModel):
    expected_rev: int = Field(alias="expectedRev", ge=0)


class LifecycleResponse(_ApiModel):
    graph_id: str = Field(alias="graphId")
    state: str
    rev: int


class GraphResponse(_ApiModel):
    graph_id: str = Field(alias="graphId")
    workspace_id: str = Field(alias="workspaceId")
    tenant_id: Optional[str] = Field(default=None, alias="tenantId")
    kind: str
    base_ontology_id: Optional[str] = Field(default=None, alias="baseOntologyId")
    fork_parent_graph_id: Optional[str] = Field(default=None, alias="forkParentGraphId")
    fork_base_commit_seq: Optional[int] = Field(default=None, alias="forkBaseCommitSeq")
    main_head_commit_seq: int = Field(alias="mainHeadCommitSeq")
    created_by: Optional[str] = Field(default=None, alias="createdBy")
    created_at: str = Field(alias="createdAt")
    # id → display name for every actor id this item references (see _attach_user_names).
    user_names: Dict[str, str] = Field(default_factory=dict, alias="userNames")


class BranchResponse(_ApiModel):
    branch_id: str = Field(alias="branchId")
    kind: str
    name: Optional[str] = None
    description: Optional[str] = None
    owner: Optional[str] = None
    is_shared: bool = Field(default=False, alias="isShared")
    status: str
    base_commit_seq: Optional[int] = Field(default=None, alias="baseCommitSeq")
    head_commit_id: Optional[str] = Field(default=None, alias="headCommitId")
    originating_view_id: Optional[str] = Field(default=None, alias="originatingViewId")
    created_by: Optional[str] = Field(default=None, alias="createdBy")
    created_at: str = Field(alias="createdAt")
    updated_at: str = Field(alias="updatedAt")
    # id → display name for every actor id this item references (see _attach_user_names).
    user_names: Dict[str, str] = Field(default_factory=dict, alias="userNames")
    # The caller's role on the draft (the list sets it): 'owner', a member role, or null.
    my_role: Optional[str] = Field(default=None, alias="myRole")
    # public | private: who reads and writes it (``main`` is public).
    visibility: str = "private"
    # What the caller may do with it (the list and the branch read set it): {canRead, canWrite,
    # canManage, canPublish}. A client renders this rather than working it out. ``canPublish``:
    # whether they may advance main here — publish, or as the graph's Playground maker.
    access: Optional[Dict[str, bool]] = None
    # The branch read only: who committed to it, most commits first, then the latest (50 at most).
    contributors: Optional[List[str]] = None
    # A closed draft whose changes were removed after the retention window: since when. Its record
    # still reads; a read of its changes is 410 ``draft_pruned``.
    pruned_at: Optional[str] = Field(default=None, alias="prunedAt")


class OpenDraftResponse(_ApiModel):
    branch_id: str = Field(alias="branchId")


class StageResponse(_ApiModel):
    assigned: Dict[str, str]
    count: int


class CheckpointResponse(_ApiModel):
    commit_id: Optional[str] = Field(default=None, alias="commitId")
    staged_changes: bool = Field(alias="stagedChanges")


class CommitResponse(_ApiModel):
    commit_id: str = Field(alias="commitId")


class PublishResponse(CommitResponse):
    """A publish, or a review's merge, done inside the request, and what it did to ``main``
    (``outcome``):

    * ``published``: it landed as ``commitId``, and ``revisionId`` is the revision of ``main`` that
      holds it (what ``asOfSeq`` reads ``main`` as of);
    * ``unchanged``: ``main`` held what it carried already, so nothing was committed and ``main``
      did not move. ``commitId`` is ``main``'s head, the commit that already holds it (not one
      this made: read ``outcome`` before reverting it), and ``revisionId`` its revision.

    One too large for a request answers 202 instead — ``{jobId, graphId, status, statusUrl}`` —
    and its job (``statusUrl``, :class:`PublishJobResponse`) says the same once ``completed``."""
    commit_id: Optional[str] = Field(default=None, alias="commitId")
    revision_id: Optional[int] = Field(default=None, alias="revisionId")
    status: str = "completed"
    outcome: str = "published"


class _JobAnswer(_ApiModel):
    """A job run instead of a request: poll until it's done. ``error`` is ``{status, detail}``, the
    answer the route gives when it runs inside the request."""
    job_id: str = Field(alias="jobId")
    graph_id: str = Field(alias="graphId")
    status: str
    commit_id: Optional[str] = Field(default=None, alias="commitId")
    revision_id: Optional[int] = Field(default=None, alias="revisionId")
    error: Optional[dict] = None


class PublishJobResponse(_JobAnswer):
    """A large draft's publish (or review merge), or a fork review's merge, run as a job. Once
    ``completed``, what it did to ``main`` (``outcome``), as :class:`PublishResponse` says it:
    ``published`` as ``commitId``, held by revision ``revisionId``; or ``unchanged`` — nothing was
    committed, and ``commitId`` and ``revisionId`` are ``main``'s head, which holds it already.
    ``outcome`` is null until then."""
    outcome: Optional[str] = None


class UpdateJobResponse(_JobAnswer):
    """A fork's Update from parent run as a job: what ``POST …/update-from-parent`` says once it
    has run (``commitId``, ``parentSeq``, ``wrote``, ``upToDate``), or its refusal (``error``)."""
    parent_seq: Optional[int] = Field(default=None, alias="parentSeq")
    wrote: Optional[int] = None
    up_to_date: Optional[bool] = Field(default=None, alias="upToDate")


class RevisionModel(_ApiModel):
    """The main commit a side of the watermark is at — so "version #12" names a real revision."""
    commit_id: str = Field(alias="commitId")
    created_at: Optional[str] = Field(default=None, alias="createdAt")
    actor: Optional[str] = None
    message: Optional[str] = None


class ReadRouteModel(_ApiModel):
    """Which store serves reads (ContextEngine.for_workspace's rule): main from FalkorDB while the
    projection holds the head, else Postgres; a draft is always its overlay on whatever serves main."""
    main: Literal["falkordb", "postgres"]
    drafts: Literal["overlay"] = "overlay"


class HelpersModel(_ApiModel):
    """The board's stored helpers on a graph's key (child and parent counts, a name's words)."""
    # Whether reads of the key take them: its stamp of this version, ready and clean for the
    # ontology's containment types, and GRAPH_HELPERS_READS on (``board_helpers.helpers_ready``).
    # Never on a key that is not the platform's, nor when the key could not be read.
    ready: bool = False
    # The helpers' version the stamp records; null with no stamp.
    version: Optional[int] = None


class WatermarkModel(_ApiModel):
    committed: int       # main_head_commit_seq
    projected: int       # projection_state.projected_commit_seq
    fresh: bool          # projected >= committed
    # The version reads of main show: `committed` while fresh; while the graph catches up or
    # rebuilds, the version it last finished writing, served complete until the new one is in;
    # null when reads go to Postgres (nothing written yet, or out of FalkorDB). Set on GET
    # …/watermark and on neighbors reads.
    served: Optional[int] = None
    served_revision: Optional[RevisionModel] = Field(default=None, alias="servedRevision")
    # Set on GET …/watermark (and the rebuild response); the slim watermark on state and
    # neighbors reads leaves it null — those carry their own `source`.
    read_route: Optional[ReadRouteModel] = Field(default=None, alias="readRoute")
    # Projection lifecycle: idle | projecting | rebuilding | evicted | reseeding (an operator reset
    # it; a reseed is queued). Only projecting/rebuilding mean the cache is ACTIVELY catching
    # up — the "refreshing…" badge keys off this, not bare staleness
    # (an idle-but-behind graph just means no FalkorDB worker is running; reads use Postgres).
    status: str = "idle"
    # Failure surface + live progress for the Data health tab: `target` is the seq the projection
    # is catching up TO; `last_error` is why the last pass stopped (idle && !fresh && last_error =
    # a failed rebuild, not a pending one); progress_* report an in-flight full reseed.
    target: int = 0
    last_error: Optional[str] = Field(default=None, alias="lastError")
    last_projected_at: Optional[str] = Field(default=None, alias="lastProjectedAt")
    progress_done: Optional[int] = Field(default=None, alias="progressDone")
    progress_total: Optional[int] = Field(default=None, alias="progressTotal")
    # The main revision each side is at: the system of record's head, and what the graph holds.
    committed_revision: Optional[RevisionModel] = Field(default=None, alias="committedRevision")
    projected_revision: Optional[RevisionModel] = Field(default=None, alias="projectedRevision")
    # Where the projection lives (doc 14 LifecycleSnapshot.projection): its FalkorDB key, the
    # provider hosting it (null = the default instance) and whether the platform minted the key
    # (`owned`) or it is the customer's own graph. Then the fencing epoch, the poll's backoff, and
    # the reason of the last liveness reset (a key that lost what the watermark said it held).
    projection_key: Optional[str] = Field(default=None, alias="projectionKey")
    provider_id: Optional[str] = Field(default=None, alias="providerId")
    provider_name: Optional[str] = Field(default=None, alias="providerName")
    owned: bool = False
    epoch: int = 0
    failed_attempts: int = Field(default=0, alias="failedAttempts")
    next_retry_at: Optional[str] = Field(default=None, alias="nextRetryAt")
    liveness_error: Optional[str] = Field(default=None, alias="livenessError")
    # A customer's own graph (`owned` false) may hold what history doesn't — another writer kept
    # writing to it. Kept, not deleted: `{at, nodes, edges, via}` (`via`: the projector's count,
    # `verify`, or a change notification), null when there is none. Bring it into history with
    # POST /graph/resync.
    external_drift: Optional[Dict[str, Any]] = Field(default=None, alias="externalDrift")
    # Entities a projection pass could not write on their own, even one at a time after its
    # retries, held so the rest of the window published: `{count, entities: [{statement,
    # entityKind, entityKey, error, attempts, firstAt, lastAt}]}` (the oldest 20). Each later pass
    # retries them first; while any are held the graph publishes unverified. Null when none.
    quarantine: Optional[Dict[str, Any]] = None
    # A fork has no projection: the root graph whose store it reads through, whose watermark this
    # is (no key of its own). Null for a graph that is no fork.
    reads_through: Optional[str] = Field(default=None, alias="readsThrough")
    # A fork's: "overlay", its changes laid over that store, or "postgres" past the ceiling
    # (GRAPHVER_FORK_REWIND_MAX), when readRoute.main says Postgres too. Null for a graph that is
    # no fork.
    reads_from: Optional[Literal["overlay", "postgres"]] = Field(default=None, alias="readsFrom")
    # Residency (doc 17): the class a system admin set (always | standard | coldline; null for a
    # fork, which has none) and whether the key is in FalkorDB — for a fork, its root's, through
    # which it reads: resident | evicted | rehydrating (being loaded, or its key written from
    # nothing) | waiting_capacity (its master has no room for it yet); null with no key. Then why it was evicted, when a person last read it and its
    # measured size; while it is being loaded, since when (a load has no timeout).
    residency: Optional[str] = "standard"
    residency_state: Optional[str] = Field(default="resident", alias="residencyState")
    evicted_reason: Optional[str] = Field(default=None, alias="evictedReason")
    last_read_at: Optional[datetime] = Field(default=None, alias="lastReadAt")
    size_bytes: Optional[int] = Field(default=None, alias="sizeBytes")
    rehydrating_since: Optional[datetime] = Field(default=None, alias="rehydratingSince")
    # What readers of main get while a newer version lands, the mode in force: latest (always the
    # newest published version, from Postgres until FalkorDB holds it), in_place (the version
    # FalkorDB last finished, while the next is written into it) or beside (exactly that version,
    # while the next is built in a second key, then one switch). Then the mode chosen
    # (readModeDeclared) and where (readModeSource: graph, workspace, platform, env or default),
    # and why the mode in force differs (readModeWhy, each {code, text, fix}): beside updates in
    # place while New-version builds are off (builds_off) or on a connected graph
    # (connected_graph). A fork's are its root's.
    read_mode: str = Field(default="latest", alias="readMode")
    read_mode_declared: Optional[str] = Field(default=None, alias="readModeDeclared")
    read_mode_source: str = Field(default="platform", alias="readModeSource")
    read_mode_why: List[Dict[str, Any]] = Field(default_factory=list, alias="readModeWhy")
    # The version rows of a window written a page at a time, in flight: null when none is.
    window_rows: Optional[int] = Field(default=None, alias="windowRows")
    # A new version built beside the serving key (read mode beside), while one is: null when none
    # is. The serving key keeps serving ``served`` whole meanwhile.
    candidate: Optional["BuildModel"] = None
    # How far the update in flight is and the time it has left (GET …/watermark), null while none
    # is (``update_progress``). A fork's is its root's.
    progress: Optional["UpdateProgressModel"] = None
    # The board's stored helpers on the key (GET …/watermark): whether reads take them now. Null
    # for a fork, which reads its root's (see the root's watermark), and elsewhere.
    helpers: Optional[HelpersModel] = None


class BuildModel(_ApiModel):
    """A new version of a graph built beside the key that serves it (read mode beside)."""
    id: Optional[str] = None
    # queued (waiting for room), copying, seeding (written from Postgres instead of copied),
    # catching_up or switching.
    step: Optional[str] = None
    # Why it was asked for: window, a publish larger than New-version builds' buildAboveRows;
    # rebuild, a rebuild of the key; move, a move to another key or provider (target).
    reason: Optional[str] = None
    # copy: the serving key copied, then the commits since written into the copy. reseed: its key
    # written from Postgres on the node with most room, the serving key's summaries carried over.
    mode: Optional[str] = None
    # A move's: the key and provider it goes to ({providerId, key}); null for any other build.
    target: Optional[Dict[str, Optional[str]]] = None
    # Who asked for the rebuild it makes (operator, or drift or failures: the projector on its
    # own); null when it makes none. A move asked during a rebuild, or rebuilt during, makes one.
    rebuild: Optional[str] = None
    # The version the build's key holds whole: null until it is written.
    seq: Optional[int] = None
    attempts: int = 0
    error: Optional[str] = None
    # Why a queued build waits (room: no room for a copy yet), else null.
    waiting: Optional[str] = None
    since: Optional[str] = None
    # The version rows of the change it builds.
    rows: Optional[int] = None
    # How far a seed or a catch-up has written ({done, total}), while it does.
    progress: Optional[Dict[str, int]] = None


class UpdateProgressModel(_ApiModel):
    """How far the update in flight is, as the projector last published it (``update_progress``):
    its phase; the rows done of its total, where the phase counts them (a copy counts none: both
    null); their rate, smoothed, and the time left, derived when it is read, both null while the
    rate is too young to trust or rows have stopped landing; when it started and when this was
    published; and the version it writes (``targetVersion``: the number readers know it by)."""
    phase: Literal["updating", "building", "switching", "loading", "seeding"]
    done: Optional[int] = None
    total: Optional[int] = None
    unit: str = "rows"
    rate_per_sec: Optional[float] = Field(default=None, alias="ratePerSec")
    eta_secs: Optional[int] = Field(default=None, alias="etaSecs")
    started_at: Optional[str] = Field(default=None, alias="startedAt")
    updated_at: Optional[str] = Field(default=None, alias="updatedAt")
    target_seq: Optional[int] = Field(default=None, alias="targetSeq")
    target_version: Optional[int] = Field(default=None, alias="targetVersion")


WatermarkModel.model_rebuild()


class SavedSinceModel(_ApiModel):
    """What others committed to a draft since the head a client last saw."""
    commits: int
    changes: int
    by: List[str]                      # most commits first, then the latest
    capped: bool                       # more than the newest ones read: at least this many


class BranchFreshnessModel(_ApiModel):
    """Live collaboration signal: has main advanced under this draft (must it pull before publishing)?
    And who else is saving into it."""
    behind: bool
    behind_by: int = Field(alias="behindBy")
    # Of those commits, how many people made. Only they make pulling a must before publishing:
    # automation that touched none of the draft's entities is published past (doc 19 §3.5).
    behind_by_people: int = Field(default=0, alias="behindByPeople")
    pull_required: bool = Field(default=False, alias="pullRequired")
    # Why it must pull: ``people`` (someone changed main), ``overlap`` (automation changed what the
    # draft changes), ``size`` (too big to publish behind). None: it publishes as it is.
    pull_reason: Optional[Literal["people", "overlap", "size"]] = Field(default=None, alias="pullReason")
    main_head_commit_seq: int = Field(alias="mainHeadCommitSeq")
    base_commit_seq: int = Field(alias="baseCommitSeq")
    status: str
    # The branch's own latest commit: sent back as ``sinceSeq`` on the next poll.
    head_commit_seq: int = Field(default=0, alias="headCommitSeq")
    visibility: Optional[str] = None
    access: Optional[Dict[str, bool]] = None
    saved_since: Optional[SavedSinceModel] = Field(default=None, alias="savedSince")
    user_names: Dict[str, str] = Field(default_factory=dict, alias="userNames")
    # Where the canvas reads the draft from: laid over published (``overlay``), or past
    # GRAPHVER_DRAFT_OVERLAY_MAX, from Postgres a page at a time (``postgres``). None for main.
    reads_from: Optional[Literal["overlay", "postgres"]] = Field(default=None, alias="readsFrom")


class RebuildResponse(_ApiModel):
    started: bool                                        # a fresh full replay was requested
    already_running: bool = Field(alias="alreadyRunning")  # a projection/rebuild was in flight (no-op)
    # Built beside the serving key (read mode beside): readers keep the version they have until
    # the new key is checked and switched to; watermark.candidate follows it.
    beside: bool = False
    watermark: WatermarkModel


class ReconcileRequest(_ApiModel):
    deep: bool = False           # also field-compare every cached node (full scan), not just id-sets


class DriftNodeSample(_ApiModel):
    entity_id: str = Field(alias="entityId")
    urn: Optional[str] = None
    display_name: Optional[str] = Field(default=None, alias="displayName")


class DriftMismatch(_ApiModel):
    entity_id: str = Field(alias="entityId")
    field: str
    pg: Any = None
    falkor: Any = None


class DriftReportModel(_ApiModel):
    """The reconciler's drift report — the contract the Data Health UI (PR-B3) reads. Mirrors
    :class:`~backend.app.services.versioning.reconcile.DriftReport` field-for-field (camelCase)."""
    graph_id: str = Field(alias="graphId")
    falkor_graph_name: Optional[str] = Field(default=None, alias="falkorGraphName")
    committed_seq: int = Field(alias="committedSeq")
    projected_seq: int = Field(alias="projectedSeq")
    status: str
    fresh: bool
    pg_nodes: int = Field(alias="pgNodes")
    pg_edges: int = Field(alias="pgEdges")
    falkor_nodes: int = Field(alias="falkorNodes")
    falkor_edges: int = Field(alias="falkorEdges")
    missing_nodes: List[DriftNodeSample] = Field(default_factory=list, alias="missingNodes")
    extra_nodes: List[DriftNodeSample] = Field(default_factory=list, alias="extraNodes")
    missing_edges: List[str] = Field(default_factory=list, alias="missingEdges")
    extra_edges: List[str] = Field(default_factory=list, alias="extraEdges")
    mismatched: List[DriftMismatch] = Field(default_factory=list)
    edge_mismatched: List[DriftMismatch] = Field(default_factory=list, alias="edgeMismatched")
    truncated: bool = False
    in_sync: bool = Field(alias="inSync")
    checked_at: str = Field(alias="checkedAt")
    duration_ms: int = Field(alias="durationMs")
    skipped_reason: Optional[str] = Field(default=None, alias="skippedReason")
    # Rollup health: {"status": "ok" | "missing" | "untrusted", "aggregated", "stubs"}.
    # "missing"/"untrusted" → "Rebuild fast read layer" hands them to the aggregation job.
    rollups: Optional[Dict[str, Any]] = None


class StateResponse(_ApiModel):
    nodes: Dict[str, dict]
    edges: Dict[str, dict]
    watermark: Optional[WatermarkModel] = None


class GraphReadResponse(_ApiModel):
    source: str                       # "falkordb" | "postgres"
    watermark: WatermarkModel
    nodes: List[dict]
    edges: List[dict]


class MergePreviewResponse(_ApiModel):
    clean: bool
    conflicts: List[dict]
    changes: Dict[str, int]


class IncomingModel(_ApiModel):
    """What a pull brought in from ``main`` — the upstream commits folded into the draft and their
    NET effect on state. `branchId` + `fromSeq`/`toSeq` fully identify the window, so the client
    fetches the full field-level diff from `/diff-window` without needing any state of its own
    (`commit_seq` is per-branch, so the seqs are meaningless without the branch they belong to)."""
    branch_id: Optional[str] = Field(default=None, alias="branchId")
    commit_ids: List[str] = Field(default_factory=list, alias="commitIds")
    commit_count: int = Field(default=0, alias="commitCount")
    contributors: List[str] = Field(default_factory=list)
    stats: Dict[str, int] = Field(default_factory=dict)
    from_seq: int = Field(default=0, alias="fromSeq")
    to_seq: int = Field(default=0, alias="toSeq")


class RebaseResponse(_ApiModel):
    """The result of pulling latest into a draft.

    `changes` and `incoming` are DIFFERENT THINGS and were previously conflated (only the former
    existed): `changes` is how YOUR OWN edits had to be rewritten to sit on the new base — usually
    nothing — while `incoming` is what actually arrived from Published. Reporting only `changes`
    is why a pull could never tell the user what it had pulled."""
    clean: bool
    conflicts: List[dict] = Field(default_factory=list)
    # On conflict: the draft's own value of each conflicting entity, to resolve from.
    seeds: Dict[str, Optional[dict]] = Field(default_factory=dict)
    changes: Dict[str, int] = Field(default_factory=dict)
    incoming: Optional[IncomingModel] = None
    base_commit_seq: Optional[int] = Field(default=None, alias="baseCommitSeq")
    already_up_to_date: bool = Field(default=False, alias="alreadyUpToDate")


class EntityHistoryResponse(_ApiModel):
    entity_id: str = Field(alias="entityId")
    kind: Optional[str] = None
    versions: List[dict]
    # id → display name for every version's actor (see _attach_user_names).
    user_names: Dict[str, str] = Field(default_factory=dict, alias="userNames")
    has_more: bool = Field(default=False, alias="hasMore")
    # Cursor for the next (older) page; pass it back as `before`.
    next_before: Optional[str] = Field(default=None, alias="nextBefore")


class EntityRevisionResponse(_ApiModel):
    """One revision of an entity, under its history row's names, with the entity as that revision
    left it (see entity_audit.entity_revision)."""
    id: str
    commit_id: str
    commit_seq: int
    branch_id: str
    op: str
    actor: Optional[str] = None
    change_reason: Optional[str] = None
    created_at: str
    commit_kind: Optional[str] = None
    commit_message: Optional[str] = None
    on_draft: bool = False
    # {kind, version, node|edge}, as the summary's `value`; a deletion's is {kind, version: null, deleted: true}.
    value: Optional[Dict[str, Any]] = None
    # A deletion's: the entity just before it was deleted (same shape as `value`), when on record.
    last_value: Optional[Dict[str, Any]] = None
    user_names: Dict[str, str] = Field(default_factory=dict, alias="userNames")


class EntitySummaryResponse(_ApiModel):
    """Who created an entity and who last changed it, on the line being read (see entity_audit)."""
    entity_id: str = Field(alias="entityId")
    kind: str
    exists: bool
    version: Optional[str] = None
    inherited: bool = False
    created: Optional[dict] = None
    updated: Optional[dict] = None
    revisions: Dict[str, int] = Field(default_factory=dict)
    changed_on_main_since_branch: bool = Field(default=False, alias="changedOnMainSinceBranch")
    base_commit_seq: Optional[int] = Field(default=None, alias="baseCommitSeq")
    value: Optional[dict] = None
    user_names: Dict[str, str] = Field(default_factory=dict, alias="userNames")


class CommitLogEntry(_ApiModel):
    """One commit as the log returns it, under the stored row's own (snake_case) names —
    ``GraphVersioningService._commit_meta``."""
    commit_id: str
    commit_seq: int                        # per branch; on main, the graph's revision number
    parent_commit_id: Optional[str] = None
    kind: str                              # genesis|import|sync|edit|checkpoint|squash_publish|revert|restore|pull
    message: Optional[str] = None
    actor: Optional[str] = None            # a user id, or a system actor such as "system"
    contributors: Optional[List[str]] = None
    source_branch_id: Optional[str] = None
    source_commit_count: Optional[int] = None
    originating_view_id: Optional[str] = None
    merkle_root: Optional[str] = None      # may be filled in after the commit lands
    stats: Optional[Dict[str, Any]] = None  # shape varies by kind
    created_at: str
    # Who made it, and how (``provenance``): human | service | system; the API key it came through,
    # and the request; ``automation`` — a service account, the platform, or any API key.
    actor_kind: Optional[str] = None
    api_key_id: Optional[str] = None
    correlation_id: Optional[str] = None
    automation: bool = False
    change_reason: Optional[str] = None    # a sync's source, an import's reason
    # A published revision's draft: its name, and what it says of itself (a promotion's origin).
    source_draft_name: Optional[str] = None
    source_draft_note: Optional[str] = None


class CommitLogResponse(_ApiModel):
    commits: List[CommitLogEntry]
    # ONE wrapper-level map covering every commit's actor + contributors (this
    # response wraps a list, so the map hangs here rather than per commit dict).
    user_names: Dict[str, str] = Field(default_factory=dict, alias="userNames")
    # The name of each API key the page's commits came through, by id.
    api_key_names: Dict[str, str] = Field(default_factory=dict, alias="apiKeyNames")
    has_more: bool = Field(default=False, alias="hasMore")
    # The oldest ``commit_seq`` on the page while one branch's log has more; pass it back as
    # ``before``. Null for a view's raw history, which spans branches.
    next_before: Optional[int] = Field(default=None, alias="nextBefore")


class DiffResponse(_ApiModel):
    added: List[str]
    removed: List[str]
    modified: Dict[str, dict]


class DiffEntry(_ApiModel):
    """One changed entity with whole-payload before/after — the canvas overlay
    renders added/removed entities in full (a removed node becomes a ghost), so
    ids alone (``DiffResponse``) are not enough."""
    entity_id: str = Field(alias="entityId")
    kind: str                              # "node" | "edge"
    before: Optional[dict] = None
    after: Optional[dict] = None
    # As the canvas names it: a node by its urn, an edge's ends by their nodes' urns. An imported
    # node's entity id is not its urn; the slim diff fills these, the full-payload one may not.
    urn: Optional[str] = None
    source_urn: Optional[str] = Field(default=None, alias="sourceUrn")
    target_urn: Optional[str] = Field(default=None, alias="targetUrn")


class DiffVsMainResponse(_ApiModel):
    added: List[DiffEntry]
    removed: List[DiffEntry]
    modified: List[DiffEntry]
    # ``payloads=changes`` of a draft past ``GRAPHVER_DIFF_TREE_MAX_CHANGES``: how many it changed,
    # the lists empty (its change list lists them).
    too_large: Optional[Dict[str, int]] = Field(default=None, alias="tooLarge")


class DiffTreeNode(_ApiModel):
    """One row in the hierarchical diff — a ``container`` (expandable, nests changed
    descendants), a ``bucket`` (a type/edgeType grouping of parent-less changes), or a
    ``leaf`` (a single changed entity with whole-payload before/after). ``childTotal`` > 0
    marks an expandable row (load via the children endpoint); ``counts`` is the rolled-up
    add/modify/remove tally for a group, or the single op for a leaf."""
    key: str                                              # entityId (container/leaf) or bucket key
    kind: str                                             # container | bucket | leaf
    entity_kind: str = Field(default="node", alias="entityKind")  # node | edge (relationship)
    label: str
    entity_type: Optional[str] = Field(default=None, alias="entityType")
    status: Optional[str] = None                          # added | modified | removed | unchanged
    counts: Dict[str, int]
    child_total: int = Field(alias="childTotal")
    deleted: bool = False
    before: Optional[dict] = None
    after: Optional[dict] = None


class DiffSummaryResponse(_ApiModel):
    """Top of the hierarchical diff: the capped top-level groups, the total group count, the
    global add/modify/remove counts (equal to the flat diff's), and an entityType impact
    rollup (``{"Table": 17, "Column": 40, ...}``) for the summary header."""
    groups: List[DiffTreeNode]
    group_total: int = Field(alias="groupTotal")
    counts: Dict[str, int]
    # Split of the global tally so the UI shows both dimensions: entities (nodes) vs relationships
    # (non-containment edges). ``impact`` is the entityType rollup for the entity summary line.
    entity_counts: Dict[str, int] = Field(default_factory=dict, alias="entityCounts")
    edge_counts: Dict[str, int] = Field(default_factory=dict, alias="edgeCounts")
    impact: Dict[str, int]
    # ``{changed, limit}`` when the draft changes more entities than the tree lays out: counts
    # only, no groups, and its children route answers 409 ``too_large_for_tree``.
    too_large: Optional[Dict[str, int]] = Field(default=None, alias="tooLarge")


class DiffChildrenResponse(_ApiModel):
    entries: List[DiffTreeNode]
    total: int


# A change list (/graphs/{gid}/diff/*): a draft's changes, or main's between two revisions,
# classified once and paged (services/versioning/change_index.py).
class ChangeCounts(_ApiModel):
    added: int = 0
    modified: int = 0
    removed: int = 0


class ChangeTypeCount(ChangeCounts):
    kind: str                       # node | edge | structure
    type: Optional[str] = None


class ChangeWindowEnd(_ApiModel):
    seq: int
    commit_id: str = Field(alias="commitId")
    kind: str
    message: Optional[str] = None
    actor: Optional[str] = None
    created_at: Optional[str] = Field(default=None, alias="createdAt")


class ChangeWindow(_ApiModel):
    commit_count: int = Field(alias="commitCount")
    contributors: List[str] = Field(default_factory=list)
    contributor_count: int = Field(0, alias="contributorCount")
    first_at: Optional[str] = Field(default=None, alias="firstAt")
    last_at: Optional[str] = Field(default=None, alias="lastAt")
    from_: Optional[ChangeWindowEnd] = Field(default=None, alias="from")
    to: Optional[ChangeWindowEnd] = None


class ChangeSummaryResponse(_ApiModel):
    origin: Dict[str, Any]
    counts: ChangeCounts
    entity_counts: Optional[ChangeCounts] = Field(default=None, alias="entityCounts")
    edge_counts: Optional[ChangeCounts] = Field(default=None, alias="edgeCounts")
    structure_counts: Optional[ChangeCounts] = Field(default=None, alias="structureCounts")
    impact: Dict[str, int] = Field(default_factory=dict)
    by_type: List[ChangeTypeCount] = Field(default_factory=list, alias="byType")
    total: int
    listed: int
    approximate: bool = False
    too_large: Optional[Dict[str, int]] = Field(default=None, alias="tooLarge")
    window: Optional[ChangeWindow] = None
    user_names: Dict[str, str] = Field(default_factory=dict, alias="userNames")


class ChangeRow(_ApiModel):
    entity_id: str = Field(alias="entityId")
    kind: str
    status: str
    type: Optional[str] = None
    structural: bool = False
    display_name: Optional[str] = Field(default=None, alias="displayName")
    qualified_name: Optional[str] = Field(default=None, alias="qualifiedName")
    urn: Optional[str] = None
    source_entity_id: Optional[str] = Field(default=None, alias="sourceEntityId")
    target_entity_id: Optional[str] = Field(default=None, alias="targetEntityId")
    source_name: Optional[str] = Field(default=None, alias="sourceName")
    target_name: Optional[str] = Field(default=None, alias="targetName")
    # With ``summary=true``: what the change did — counts, and its first few fields before and after.
    fields: Optional[Dict[str, Any]] = None
    # With ``paths=true``: its containers' names, top down.
    path: Optional[List[str]] = None


class ChangeEntriesResponse(_ApiModel):
    entries: List[ChangeRow]
    # None: a draft too large to hold, narrowed by text — only reading its changes counts them.
    total: Optional[int] = None
    offset: int
    limit: int
    has_more: bool = Field(alias="hasMore")
    too_large: Optional[Dict[str, int]] = Field(default=None, alias="tooLarge")
    # A draft too large to hold is listed in the order its changes are kept ("saved"): the next
    # page is asked for by ``cursor``, not by offset.
    cursor: Optional[str] = None
    order: Optional[Literal["saved"]] = None


class ChangeEntryResponse(_ApiModel):
    entity_id: str = Field(alias="entityId")
    kind: str
    status: str
    before: Optional[dict] = None
    after: Optional[dict] = None


class ChangeIndexResponse(_ApiModel):
    origin: Dict[str, Any]
    # [entityId, "n", status, type] for a node; [entityId, "e", status, type, source, target]
    # for an edge; status is a(dded) | m(odified) | r(emoved).
    entries: List[List[Any]]
    total: int
    truncated: bool


class HistoryDay(_ApiModel):
    day: str
    count: int
    first_seq: int = Field(alias="firstSeq")
    last_seq: int = Field(alias="lastSeq")


class HistoryMonth(_ApiModel):
    month: str
    count: int
    first_seq: int = Field(alias="firstSeq")
    last_seq: int = Field(alias="lastSeq")
    last_at: Optional[str] = Field(default=None, alias="lastAt")
    days: List[HistoryDay]


class RevisionResponse(_ApiModel):
    """One revision of ``main``, and what opening the graph as it was then takes."""
    commit: CommitLogEntry
    user_names: Dict[str, str] = Field(default_factory=dict, alias="userNames")
    head_seq: int = Field(alias="headSeq")
    # The entities main changed since, counted no further than past ``limit``.
    changed_since: int = Field(alias="changedSince")
    limit: int
    # Whether the canvas can read the graph as it was then (``?asOfSeq``); if not, why:
    # ``too_far`` (more than ``limit`` changes since) or ``fork``.
    openable: bool
    reason: Optional[str] = None


class HistoryMonthsResponse(_ApiModel):
    head_seq: int = Field(alias="headSeq")
    tz: str
    months: List[HistoryMonth]


class ViewPrCountResponse(_ApiModel):
    from_view: int = Field(alias="fromView")
    on_data_source: int = Field(alias="onDataSource")


class CreateForkRequest(_ApiModel):
    """``name`` (1–80 characters once trimmed) names the fork's data source, labelled
    ``"<parent label> · <name>"``; without it, ``Fork`` and the end of its id."""
    name: Optional[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1,
                                                    max_length=80)]] = None


class ForkResponse(_ApiModel):
    graph_id: str = Field(alias="graphId")
    data_source_id: str = Field(alias="dataSourceId")
    main_branch_id: str = Field(alias="mainBranchId")
    fork_base_commit_seq: int = Field(alias="forkBaseCommitSeq")


class ForkSummaryResponse(GraphResponse):
    """One of a graph's forks, live or in the trash (``deletedAt`` set), with its data source and
    that source's label. ``purging``: its purge is queued, so it can no longer be restored;
    ``purgeAfter``: the end of its undo window.

    A live one says how far it is from this graph: ``ahead``, the entities it changed since its
    last merged review (or its fork point); ``behind``, those this graph changed that it has not
    taken in; ``updateRecommended``, past ``GRAPHVER_FORK_REWIND_WARN`` of those, or past the
    ceiling its reads go to Postgres (``readsFrom``: ``overlay`` | ``postgres``). The counts stop at
    ``GRAPHVER_FORK_REWIND_MAX`` (``countsCapped``: one is at least that). Null on a trashed one.
    ``canPublish``: whether the reader may advance the live one's main — update it from this graph
    (:func:`_may_publish`: with publish, or as its Playground maker)."""
    data_source_id: Optional[str] = Field(default=None, alias="dataSourceId")
    label: Optional[str] = None
    deleted_at: Optional[str] = Field(default=None, alias="deletedAt")
    deleted_by: Optional[str] = Field(default=None, alias="deletedBy")
    purging: bool = False
    purge_after: Optional[str] = Field(default=None, alias="purgeAfter")
    ahead: Optional[int] = None
    behind: Optional[int] = None
    update_recommended: Optional[bool] = Field(default=None, alias="updateRecommended")
    reads_from: Optional[Literal["overlay", "postgres"]] = Field(default=None, alias="readsFrom")
    counts_capped: Optional[bool] = Field(default=None, alias="countsCapped")
    can_publish: Optional[bool] = Field(default=None, alias="canPublish")


class UpdateFromParentRequest(_ApiModel):
    resolutions: Optional[Dict[str, Optional[dict]]] = None


class UpdateFromParentResponse(_ApiModel):
    """An Update from parent that ran inside the request: its ``sync_parent`` commit, the parent's
    head the fork now reads (``parentSeq``) and the rows it wrote. ``upToDate``: there was nothing to
    take — no commit, and ``parentSeq`` is the head the fork reads already."""
    commit_id: Optional[str] = Field(default=None, alias="commitId")
    parent_seq: int = Field(alias="parentSeq")
    wrote: int
    up_to_date: bool = Field(alias="upToDate")


class OpenPrRequest(_ApiModel):
    title: Optional[str] = None
    description: Optional[str] = None
    reviewers: Optional[List[str]] = None


class OpenMrRequest(_ApiModel):
    title: Optional[str] = None
    description: Optional[str] = None
    reviewers: Optional[List[str]] = None
    #: Groups asked to review it (``GET /reviewer-groups``): any member answers for one.
    reviewer_groups: Optional[List[str]] = Field(default=None, alias="reviewerGroups")


class UpdatePrRequest(_ApiModel):
    """Edit a PR's title/description/reviewers. A field left unset is untouched."""
    title: Optional[str] = None
    description: Optional[str] = None
    reviewers: Optional[List[str]] = None


class ReviewersRequest(_ApiModel):
    """Who reviews a review: the people and the groups asked. Each list replaces its kind; one left
    unset is untouched."""
    users: Optional[List[str]] = None
    groups: Optional[List[str]] = None


class ReRequestRequest(_ApiModel):
    """People and groups already asked, to ask again."""
    users: List[str] = Field(default_factory=list)
    groups: List[str] = Field(default_factory=list)


class ReviewerGroup(_ApiModel):
    group_id: str = Field(alias="groupId")
    name: str
    description: Optional[str] = None
    member_count: int = Field(alias="memberCount")


class ReviewEventResponse(_ApiModel):
    """One thing that happened on a review: ``opened``, ``requested`` / ``unrequested`` /
    ``re_requested`` (``subjects``: who), ``reviewed`` (``verdict``, ``body``: its summary,
    ``headCommitId``: what it was of, ``groups``: the groups an approval answers for, ``tally``:
    what the reviewer did), ``withdrew`` (``verdict``: the one taken back), ``merged``, ``closed``."""
    kind: str
    actor: Optional[str] = None
    at: Optional[str] = None
    verdict: Optional[str] = None
    body: Optional[str] = None
    head_commit_id: Optional[str] = Field(default=None, alias="headCommitId")
    subjects: List[Dict[str, Any]] = Field(default_factory=list)
    groups: List[str] = Field(default_factory=list)
    tally: Optional[Dict[str, Any]] = None


class ReviewEventsResponse(_ApiModel):
    events: List[ReviewEventResponse]
    user_names: Dict[str, str] = Field(default_factory=dict, alias="userNames")
    group_names: Dict[str, str] = Field(default_factory=dict, alias="groupNames")


class ReviewerCandidate(_ApiModel):
    user_id: str = Field(alias="userId")
    display_name: Optional[str] = Field(default=None, alias="displayName")
    email: Optional[str] = None


class OpenPrResponse(_ApiModel):
    pr_id: str = Field(alias="prId")


class PrResponse(_ApiModel):
    pr_id: str = Field(alias="prId")
    graph_id: str = Field(alias="graphId")
    source_branch_id: str = Field(alias="sourceBranchId")
    # The source draft's owner (only on GET /…/{pr_id}, for the review drawer), and its name and
    # note (what it says of itself, a promotion's origin among them) on every read.
    source_branch_owner: Optional[str] = Field(default=None, alias="sourceBranchOwner")
    source_branch_name: Optional[str] = Field(default=None, alias="sourceBranchName")
    source_branch_note: Optional[str] = Field(default=None, alias="sourceBranchNote")
    # The source's head now: approve sends it back as expectedHeadCommitId (409 head_moved if it moved).
    head_commit_id: Optional[str] = Field(default=None, alias="headCommitId")
    originating_view_id: Optional[str] = Field(default=None, alias="originatingViewId")
    target_graph_id: str = Field(alias="targetGraphId")
    target_branch: str = Field(alias="targetBranch")
    base_commit_seq: Optional[int] = Field(default=None, alias="baseCommitSeq")
    # Draft MR only: lags the target's main head; ``pullRequired`` when people's commits are among
    # those, and it must pull latest before it can merge (automation alone is merged past).
    behind: Optional[bool] = None
    behind_by: Optional[int] = Field(default=None, alias="behindBy")
    behind_by_people: Optional[int] = Field(default=None, alias="behindByPeople")
    pull_required: Optional[bool] = Field(default=None, alias="pullRequired")
    status: str
    title: Optional[str] = None
    description: Optional[str] = None
    conflicts: Optional[List[dict]] = None
    resulting_commit_id: Optional[str] = Field(default=None, alias="resultingCommitId", description=(
        "The commit a merged review landed as on main; null for one merged with no change (its "
        "merge answered outcome unchanged)"))
    # The single-PR read only: a merged draft review's commit on main, by seq. Its change list is
    # main between ``resultingCommitSeq - 1`` and it.
    resulting_commit_seq: Optional[int] = Field(default=None, alias="resultingCommitSeq")
    reviewers: Optional[List[str]] = None
    approved_by: Optional[List[str]] = Field(default=None, alias="approvedBy")
    # Reviewers whose approval went stale (a content commit since): they must approve again.
    stale_approved_by: Optional[List[str]] = Field(default=None, alias="staleApprovedBy")
    approval_status: Optional[str] = Field(default=None, alias="approvalStatus")
    # A reviewer sent it back for changes, while that holds: {by, at, reason, headCommitId}. It
    # merges once the draft changes, or once they withdraw it.
    changes_requested: Optional[Dict[str, Any]] = Field(default=None, alias="changesRequested")
    checks_status: Optional[dict] = Field(default=None, alias="checksStatus")
    actor: Optional[str] = None                                       # who raised it
    created_at: str = Field(alias="createdAt")                        # when raised
    updated_at: str = Field(alias="updatedAt")
    merged_at: Optional[str] = Field(default=None, alias="mergedAt")  # when + who merged
    merged_by: Optional[str] = Field(default=None, alias="mergedBy")
    # HOW it was merged: "review" (through this PR) or "direct_publish" (a manager published the
    # source branch straight to main, which lands the same changes and so resolves this PR). The UI
    # says so plainly rather than passing a bypassed review off as a reviewed merge.
    merged_via: Optional[str] = Field(default=None, alias="mergedVia")
    closed_at: Optional[str] = Field(default=None, alias="closedAt")  # when + who closed
    closed_by: Optional[str] = Field(default=None, alias="closedBy")
    # id → display name for every actor id this item references (see _attach_user_names).
    user_names: Dict[str, str] = Field(default_factory=dict, alias="userNames")
    # Single-PR reads only: whether the reader may approve it and merge it, and why not
    # (``_viewer_can``). What it still waits for — approvals, a pull of latest — is above.
    viewer_can: Optional[Dict[str, Any]] = Field(default=None, alias="viewerCan")
    # Where the review stands under its data source's rule (``_review_out``): ``requiredApprovals``,
    # ``approvals {required, have, satisfied}``, each subject asked with its state
    # (``reviewers``), every request for changes and whether it holds, open threads and whether
    # they hold the merge; on the single-PR read, ``you``: where the reader stands.
    review: Optional[Dict[str, Any]] = None
    # The review inbox's rows: whether something someone else did on it is unread to the reader,
    # when anything last happened on it, and the data source it merges into.
    unread: Optional[bool] = None
    last_activity_at: Optional[str] = Field(default=None, alias="lastActivityAt")
    target_data_source_id: Optional[str] = Field(default=None, alias="targetDataSourceId")


# --------------------------------------------------------------------------- #
# Actor-name resolution (endpoint-layer only)                                  #
# --------------------------------------------------------------------------- #
# The graphver store records actors as raw user ids; a SEPARATE management DB
# owns the ``users`` table (they may be different databases in prod), so ids are
# resolved to names HERE — one batched, deduped lookup per request over the
# request's management session — never as a cross-store join inside the service.
_ACTOR_ID_FIELDS = (
    "owner", "created_by", "actor", "merged_by", "closed_by", "source_branch_owner", "deleted_by",
)
_ACTOR_ID_LIST_FIELDS = ("contributors", "reviewers", "approved_by", "stale_approved_by")


def _collect_actor_ids(item: dict) -> set:
    """Every user id an item references, across its scalar (owner/actor/mergedBy/…)
    and list (contributors/reviewers/approvedBy) actor fields."""
    ids: set = set()
    for f in _ACTOR_ID_FIELDS:
        v = item.get(f)
        if v:
            ids.add(v)
    for f in _ACTOR_ID_LIST_FIELDS:
        for v in item.get(f) or ():
            if v:
                ids.add(v)
    sent_back = item.get("changes_requested")              # a review sent back: by whom
    if isinstance(sent_back, dict) and sent_back.get("by"):
        ids.add(sent_back["by"])
    review = item.get("review")                            # who is asked, who answered, who asked for changes
    if isinstance(review, dict):
        for r in review.get("reviewers") or ():
            ids.update(v for v in ((r["id"] if r.get("type") == "user" else None), r.get("by")) if v)
        ids.update(c["by"] for c in review.get("changeRequests") or () if c.get("by"))
    return ids


async def _review_out(svc: GraphVersioningService, session: AsyncSession, items: List[dict],
                      rule=None) -> None:
    """Judge each review's approvals under its data source's rule (``drafts_policy``): the service
    reads them under the built-in one (everyone asked). Sets ``review.requiredApprovals``,
    ``review.approvals``, whether threads hold, ``approval_status``, and approved ⇄ mergeable.
    ``rule``: known already (the routes that read the policy); else read once per data source. An
    item with no ``review`` is left as it is."""
    from backend.app.services.versioning import review_state

    await _name_groups(session, items)
    by_graph: Dict[str, Any] = {}
    for it in items:
        review = it.get("review")
        if not isinstance(review, dict):
            continue
        r = rule
        if r is None:
            g = str(it["target_graph_id"])
            if g not in by_graph:
                by_graph[g] = (await _pr_policy(svc, session, it)).rule
            r = by_graph[g]
        live = it.get("status") not in ("merged", "closed")
        verdict = review_state.apply_rule(review.get("reviewers") or [], len(it.get("approved_by") or []), r)
        review["requiredApprovals"] = r.required_approvals
        review["approvals"] = {k: verdict[k] for k in ("required", "have", "satisfied")}
        review.setdefault("threads", {})["holdMerge"] = r.threads_hold
        if live:
            it["approval_status"] = verdict["status"]
            it["status"] = review_state.shown_status(it["status"], verdict["status"])


async def _name_groups(session: AsyncSession, items: List[dict]) -> None:
    """Each group a review asks gets its ``name`` (one read for every item); a deleted group keeps
    its id."""
    from backend.app.db.models import GroupORM
    asked = [r for it in items if isinstance(it.get("review"), dict)
             for r in it["review"].get("reviewers") or () if r.get("type") == "group"]
    if not asked:
        return
    try:
        names = dict((await session.execute(select(GroupORM.id, GroupORM.name).where(
            GroupORM.id.in_(sorted({r["id"] for r in asked})), GroupORM.deleted_at.is_(None)))).all())
    except Exception:  # noqa: BLE001 — a name is a nicety: the id stands in
        logger.warning("could not name the groups asked to review", exc_info=True)
        return
    for r in asked:
        if r["id"] in names:
            r["name"] = names[r["id"]]


async def _your_groups(viewer: str, items: Iterable[dict]) -> tuple:
    """The reader's groups, for :func:`_you` — looked up only when one of ``items`` asks a group
    (none when they can't be read: they are then asked only as themselves)."""
    if not any(r.get("type") == "group" for it in items if isinstance(it.get("review"), dict)
               for r in it["review"].get("reviewers") or ()):
        return ()
    from backend.app.services.versioning.service import GroupsUnavailable, _load_actor_groups
    try:
        return await _load_actor_groups(viewer)
    except GroupsUnavailable:
        return ()


def _you(pr: dict, viewer: str, groups: Iterable[str] = ()) -> None:
    """Where the reader stands on a review (``review.you``): whether they are asked — themselves,
    or through one of ``groups`` — whether it waits on them — asked, live, not theirs, and not yet
    reviewed as the draft is now, or a group of theirs no member has answered for since it was
    asked — whether the draft changed since their latest review, and that review's verdict."""
    review = pr.get("review")
    if not isinstance(review, dict):
        return
    groups = set(groups)
    asked = [r for r in review.get("reviewers") or ()
             if (r.get("type") == "user" and r.get("id") == viewer) or (r.get("type") == "group" and r.get("id") in groups)]
    waiting = [r for r in asked if r.get("type") == "user" or not (
        r.get("state") == "approved" and (r.get("at") or "") >= (r.get("requestedAt") or ""))]
    mine = next((r for r in review.get("reviews") or () if r.get("by") == viewer), None)
    live = pr.get("status") not in ("merged", "closed")
    answered = not waiting or (mine is not None and mine.get("current") and all(
        (mine.get("at") or "") >= (r.get("requestedAt") or "") for r in waiting))
    review["you"] = {
        "requested": bool(asked),
        "needsReview": bool(asked and live and pr.get("actor") != viewer and not answered),
        "updatedSinceReviewed": bool(mine is not None and not mine.get("current")),
        "verdict": mine.get("verdict") if mine else None,
        "reviewedAt": mine.get("at") if mine else None,
    }


async def _attach_user_names(
    session: AsyncSession, items: List[dict], *, wrapper: Optional[dict] = None,
) -> None:
    """Resolve the actor ids carried by ``items`` to display names and hang the
    result under ``user_names`` (wire ``userNames``): once on ``wrapper`` for the
    list-wrapping ``CommitLogResponse``, else per item for wrapper-less lists
    (branches, PRs). ONE batched lookup resolves every id across all items;
    ids that don't resolve are simply absent from the map(s)."""
    all_ids: set = set()
    for it in items:
        all_ids |= _collect_actor_ids(it)
    resolved = await resolve_user_ids(session, all_ids) if all_ids else {}
    names = {uid: disp for uid, (disp, _email) in resolved.items() if disp}
    if wrapper is not None:
        wrapper["user_names"] = names
        return
    for it in items:
        it["user_names"] = {uid: names[uid] for uid in _collect_actor_ids(it) if uid in names}


# --------------------------------------------------------------------------- #
# Graph lifecycle                                                              #
# --------------------------------------------------------------------------- #
@router.post("/graphs", response_model=CreateGraphResponse, status_code=status.HTTP_201_CREATED)
async def create_graph(
    ws_id: str,
    body: CreateGraphRequest,
    request: Request,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    if body.workspace_id != ws_id:
        raise HTTPException(status_code=400, detail="workspaceId must match the path workspace")
    # The pin decides which FalkorDB graph the projector writes, so it is the data source's own
    # graph and provider, never the caller's choice. The data source must be this workspace's,
    # and an API key must cover it (an id in the body is invisible to requires()'s key scope).
    # The projector writes only FalkorDB, so a source on any other provider is refused (422).
    from backend.app.api.v1.endpoints.graph import _assert_copyable, _data_source_in_workspace
    ds = await _data_source_in_workspace(session, body.data_source_id, ws_id)
    await api_key_auth.hold_to_data_source(request, body.data_source_id, ws_id)
    await _assert_copyable(session, ds.provider_id)
    # Another versioned graph may hold the key through any provider on the same server.
    aliases = await same_server_providers(session, ds.provider_id)
    try:
        return await svc.create_graph(
            data_source_id=body.data_source_id, workspace_id=ws_id, kind=body.kind,
            base_ontology_id=body.base_ontology_id, tenant_id=body.tenant_id, actor=user.id,
            falkor_graph_name=ds.graph_name, falkor_provider=ds.provider_id,
            provider_aliases=aliases,
            ontology_spec=body.ontology_spec, ontology_enforcement=body.ontology_enforcement,
        )
    except (ConcurrencyError, IntegrityError) as exc:
        # A key another versioned graph projects into: the claim's refusal, or uq_ps_key when a
        # concurrent claim won. Enabling version control onto it answers the same.
        if isinstance(exc, IntegrityError) and "uq_ps_key" not in str(exc):
            raise
        raise HTTPException(status_code=409, detail={
            "type": "graph_key_in_use",
            "message": "another versioned data source already projects into this FalkorDB graph",
        }) from None


@router.get("/blank-graphs/name-check", response_model=GraphNameCheckResponse)
async def check_blank_graph_name(
    ws_id: str,
    provider_id: str = Query(..., alias="providerId"),
    graph_name: str = Query(..., alias="graphName"),
    _user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    session: AsyncSession = Depends(get_db_session),
):
    """Live availability check for the wizard's graph-name field (same rules the
    provisioning endpoint enforces authoritatively). A taken name comes back with a
    free alternative so the wizard can auto-uniquify instead of asking the user to
    invent one."""
    return await _graph_name_availability(session, provider_id, graph_name, suggest=True)


@router.post("/blank-graphs", response_model=BlankGraphResponse,
             status_code=status.HTTP_201_CREATED,
             dependencies=[Depends(_GATE_BLANK_MODELS)])
async def create_blank_graph(
    ws_id: str,
    body: CreateBlankGraphRequest,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
    claims: Optional[PermissionClaims] = Depends(get_permission_claims),
):
    """Provision a blank, self-service lineage model in one call:

    1. a **manual data source** on the chosen FalkorDB provider — no catalog item, the
       assigned ontology bound, and a minted collision-proof ``graph_name``
       (``blank_<ds_id>``; a full projection seed wipes its named graph, so the physical
       key is never user-supplied);
    2. the **genesis-only versioned graph** (``kind="blank"``, strict enforcement) pinned
       to that name + provider — Postgres is the source of truth from the first edit;
    3. best-effort **aggregation registration** so readiness reporting and the
       publish→rollup pipeline are live from day one.

    Management and graphver may be separate DBs (no 2PC): the data source commits first
    and is compensated away if graph creation fails."""
    from backend.app.db.repositories import ontology_definition_repo

    # 0) In the Playground: on its own sandbox provider, within the person's quota.
    from backend.app.services import playground_policy
    await playground_policy.assert_blank_graph(session, ws_id, body.provider_id, user.id)
    # ... and only on a semantic layer on offer to the caller there: approved for everyone, a
    # starter, a sample's, their own or one shared with them. The Playground's own starts check
    # it before they call in, and pass no claims.
    if isinstance(claims, PermissionClaims) and await playground_policy.playground_of(session, ws_id):
        from backend.app.services import playground_layers
        await playground_layers.assert_offered(session, claims, user.id, body.ontology_id)

    # 1) Provider must exist, be active, FalkorDB (Neo4j later), workspace-permitted and
    #    REACHABLE — a model is worthless if its backing store is down.
    await assert_provider_usable(session, ws_id, body.provider_id)

    # 2) Ontology must exist and be published — blank models are ontology-governed.
    ont = await ontology_definition_repo.get_ontology(session, body.ontology_id)
    if ont is None or getattr(ont, "deleted_at", None):
        raise HTTPException(status_code=404, detail="unknown ontology")
    if not ont.is_published:
        raise HTTPException(status_code=422, detail={
            "type": "ontology_not_published",
            "message": "Blank models must be built on a published ontology."})

    # 3) Manual data source. The physical graph name is the user's choice when given
    #    (validated + serialized under a per-(provider,name) advisory lock so two
    #    concurrent provisions can't race past the cross-workspace uniqueness check
    #    the DB constraint doesn't cover); otherwise a collision-proof
    #    ``blank_<ds_id>`` is minted.
    user_graph_name: Optional[str] = None
    if body.graph_name:
        user_graph_name = await claim_graph_name(session, body.provider_id, body.graph_name)
    # In the Playground every thing is identified by ``id``, kept equal to its urn on each write: a
    # field of every type of its data models (``playground_policy.IDENTITY_PROPERTY``).
    in_playground = await playground_policy.playground_of(session, ws_id) is not None
    ds_id, graph_name = await create_managed_data_source(
        session, ws_id, provider_id=body.provider_id, ontology_id=body.ontology_id,
        label=body.name, actor=user.id, graph_name=user_graph_name, description=body.description,
        identity_property=playground_policy.IDENTITY_PROPERTY if in_playground else None)

    # 4) Genesis-only versioned graph pinned to the minted name + provider.
    try:
        created = await svc.create_graph(
            data_source_id=ds_id, workspace_id=ws_id, kind="blank", actor=user.id,
            base_ontology_id=body.ontology_id, falkor_graph_name=graph_name,
            falkor_provider=body.provider_id,
            provider_aliases=await same_server_providers(session, body.provider_id),
            ontology_enforcement="strict",
            # A blank model HAS no source — WE mint its FalkorDB graph (`blank_<ds>`), so it is
            # ours to reclaim. This is the only user-facing case where a purge may drop the key.
            owns_falkor_graph=True)
    except Exception:
        logger.exception("blank-graph creation failed for ds=%s; compensating", ds_id)
        await drop_managed_data_source(session, ds_id)  # compensate: remove the orphan ds
        raise HTTPException(status_code=502, detail={
            "type": "provisioning_failed",
            "message": "The model's version store could not be created; nothing was kept."})

    # 5) Aggregation registration (best-effort, never fails provisioning). The run
    #    is theirs on the job row; the model they created is their one activity
    #    event, recorded below.
    from backend.app.common import activity_context
    from backend.app.services.activity import recorder

    person = activity_context.current_provenance()
    # Read now: a failed trigger rolls this session back, expiring the row.
    target = recorder.data_source_target(await data_source_repo.get_data_source_orm(session, ds_id))
    await register_aggregation(
        session, ds_id, f"blank-provision:{created['graph_id']}",
        provenance=person.without_recording() if person else None)

    # After the trigger, which starts its own transaction on this session.
    # Best-effort: the model already exists in the version store.
    await recorder.record_for_request(
        session, "workspace.versioning.blank_created", **target,
        details={"graphId": created["graph_id"], "ontologyId": body.ontology_id},
        best_effort=True,
    )

    return {"data_source_id": ds_id, "graph_id": created["graph_id"],
            "main_branch_id": created["main_branch_id"], "graph_name": graph_name,
            "label": body.name}


@router.get("/graphs/{graph_id}", response_model=GraphResponse)
async def get_graph(
    ws_id: str, graph_id: str,
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    meta: dict = Depends(graph_in_workspace),
):
    return meta


@router.get("/graphs/{graph_id}/branches", response_model=List[BranchResponse])
async def list_branches(
    ws_id: str, graph_id: str,
    response: Response,
    limit: int = Query(100, ge=1, le=500),
    cursor: Optional[str] = Query(None),
    branch_status: List[Literal["open", "publishing", "merged", "abandoned", "all"]] = Query(
        ["open", "publishing"], alias="status"),
    view_id: Optional[str] = Query(None, alias="viewId"),
    scope: Literal["all", "mine", "shared", "public"] = Query("all"),
    visibility: Optional[Literal["public", "private"]] = Query(None),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    claims: PermissionClaims = Depends(get_permission_claims),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Branches on the graph — graph-wide (every view) by default; ``viewId`` narrows to
    that view's own branches (the Data-Source rollup stays the default, unfiltered).
    ``status`` (repeatable; default open + publishing) filters by status. ``scope`` keeps the
    caller's own drafts (``mine``), the drafts shared with them (``shared``) or the public ones
    (``public``), and ``visibility`` one level; either leaves ``main`` out. ``main`` comes
    first, then drafts newest first; ``X-Next-Cursor`` is set when another page follows."""
    try:
        branches, next_cursor = await svc.list_branches(
            graph_id=graph_id, limit=limit, cursor=cursor, viewer=viewer,
            originating_view_id=view_id, status=branch_status, scope=scope, visibility=visibility)
    except ValueError:
        raise HTTPException(status_code=422, detail="malformed cursor")
    if next_cursor is not None:
        response.headers["X-Next-Cursor"] = next_cursor
    await _attach_user_names(session, branches)
    await _with_can_publish(session, ws_id, _meta, viewer.actor, claims, branches)
    return branches


@router.get("/resolve", response_model=ResolveResponse)
async def resolve_graph_get(
    ws_id: str,
    data_source_id: str = Query(..., alias="dataSourceId"),
    view_id: Optional[str] = Query(None, alias="viewId"),
    # Membership OR view capability: the read-only canvas boot needs
    # branch resolution, and ``viewId`` is already a first-class param
    # here (branch-per-view). The only versioning endpoint open to
    # capability callers — history/diff surfaces stay membership-only.
    user: User = Depends(require_ds_read_or_view),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Resolve (workspace, dataSource) → versioned graph + the caller's open draft, if
    any, scoped to ``viewId`` when given (branch-per-view). Read-only: never opens a
    draft. 404 when no versioned graph backs the source."""
    res = await svc.resolve_graph(
        data_source_id=data_source_id, actor=user.id, workspace_id=ws_id,
        open_draft_if_absent=False, originating_view_id=view_id,
    )
    if res is None:
        raise HTTPException(status_code=404, detail="no versioned graph for data source")
    return await _with_bootstrap(res, data_source_id, ws_id, session)


async def _with_bootstrap(res: dict, data_source_id: str, ws_id: str,
                          session: AsyncSession) -> dict:
    """Attach the enablement job when the graph is still at genesis — the only window in
    which one can exist, so the lookup costs nothing on a live graph.

    Every state in which the graph is NOT live yet, ``needs_decision`` included: a pause can last
    days, and without the job the UI reads the genesis-parked graph as versioned (exports its
    empty main, edits into a 409). The job is the status poll's seed, so it carries what the
    status route adds — who else reads the graph a collapse would change."""
    if int(res.get("main_head_commit_seq") or 0) > 1:
        return res
    from backend.app.services.versioning.bootstrap_worker import bootstrap_status
    job = await bootstrap_status(data_source_id=data_source_id, workspace_id=ws_id)
    if job is None or job.get("status") not in ("pending", "running", "needs_decision", "failed"):
        return res
    if job.get("duplicates"):
        from backend.app.services.managed_sources import shared_with
        ds = await data_source_repo.get_data_source_orm(session, data_source_id)
        if ds is not None:
            job["duplicates"].update(await shared_with(session, ds))
    return {**res, "bootstrap": job}


@router.post("/resolve", response_model=ResolveResponse)
async def resolve_graph_open(
    ws_id: str, body: ResolveRequest,
    request: Request,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    claims: PermissionClaims = Depends(get_permission_claims),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Resolve and ensure the caller has an open draft to edit on (opens one if none, at the level
    its data source's policy starts a draft at). None opens on a fork while forks are off, nor, in
    the Playground, on a graph the caller didn't make (403 ``playground_not_yours``).

    An API key must cover the data source (an id in the body is invisible to ``requires()``'s key
    scope), and a draft it opens for a view is for a view of this workspace it may edit."""
    await api_key_auth.hold_to_data_source(request, body.data_source_id, ws_id)
    if claims.key_scope is not None:
        await _check_import_view(session, ws_id, body.originating_view_id, user, claims)
    if body.data_source_id.startswith("dsfork_"):
        await require_forks_enabled()
    await playground_policy.assert_graph_maker(session, ws_id, body.data_source_id, user.id, claims)
    res = await svc.resolve_graph(
        data_source_id=body.data_source_id, actor=user.id, workspace_id=ws_id,
        open_draft_if_absent=True, originating_view_id=body.originating_view_id,
        draft_visibility=await draft_level(session, body.data_source_id),
    )
    if res is None:
        raise HTTPException(status_code=404, detail="no versioned graph for data source")
    draft = res.get("my_draft")
    await _ensure_view_layout_overlay(
        body.originating_view_id, draft.get("branch_id") if draft else None)
    return res


# --------------------------------------------------------------------------- #
# Draft editing                                                                #
# --------------------------------------------------------------------------- #
# What a draft's people are told, by kind: title (``{name}``: the draft's) and body.
_DRAFT_NEWS = {
    "draft.sent_for_review": ('"{name}" is up for review', "A draft you worked on is waiting for approval."),
    "draft.published": ('"{name}" was published',
                        "The changes in a draft you worked on are in the published version now."),
    "draft.discarded": ('"{name}" was discarded',
                        "A draft you worked on was abandoned. Its changes weren't published."),
    "draft.made_private": ('"{name}" was made private',
                           "You no longer have access to it. Anything you had staged in it was saved "
                           "first, under your name."),
    "draft.transferred": ('You own "{name}" now', "A draft was handed to you."),
    "draft.returned": ('Part of "{name}" was published',
                       "What its review accepted is in the published version now. The rest is still on "
                       "the draft, ready for another review."),
    "review.changes_requested": ('"{name}" was sent back for changes',
                                 "A reviewer asked for changes before it is published. Open the review to "
                                 "see what they rejected, and why."),
}


async def _tell_draft_people(session: AsyncSession, svc: GraphVersioningService, kind: str, *,
                             ws_id: str, meta: dict, graph_id: str, branch_id: str, actor: str,
                             to: Optional[str] = None, pr_id: Optional[str] = None,
                             skip: Iterable[str] = ()) -> set:
    """Tell a draft's people (``draft_people``) what became of it, in their Inbox: its readers;
    for ``draft.made_private`` the ones who read it no longer; else just ``to``. Never its actor,
    nor anyone in ``skip`` (told of it another way), and not again while an earlier notice of it is
    unread. Returns who was meant to hear it. Best-effort: failing to tell anyone never fails the
    change."""
    recipients: set = set()
    try:
        people = await svc.draft_people(graph_id=graph_id, branch_id=branch_id)
        if to is not None:
            recipients = {to}
        elif kind == "draft.made_private":
            recipients = set(people["people"]) - set(people["readers"])
        else:
            recipients = set(people["readers"])
        recipients -= set(skip)
        view = people["originating_view_id"]
        if pr_id:
            link = f"/workspaces/{ws_id}/reviews/{pr_id}"
        elif kind == "draft.made_private":
            link = None                                  # nowhere they can go
        elif view:
            link = f"/views/{view}" + (f"?branch={branch_id}" if kind == "draft.transferred" else "")
        else:
            link = f"/workspaces/{ws_id}?ds={meta.get('data_source_id')}&dstab=versioning"
        title, body = _DRAFT_NEWS[kind]
        await notification_repo.notify(
            session, user_ids=recipients, kind=kind, title=title.format(name=people["name"] or "Untitled draft"),
            body=body, link=link, actor_id=actor, resource_type="branch", resource_id=branch_id,
            dedupe_unread=True)
    except Exception:  # noqa: BLE001 — telling people never fails the change it tells of
        logger.warning("could not tell the people of draft %s (%s)", branch_id, kind, exc_info=True)
    return recipients


_REVIEW_NEWS = {
    "review.requested": ('You were asked to review "{name}"',
                         "Look through its changes, then approve it, ask for changes, or comment."),
    "review.approved": ('"{name}" was approved', "A reviewer approved it."),
    "review.commented": ('A reviewer commented on "{name}"', None),
    "review.merged": ('"{name}" was merged', "Its changes are in the published version now."),
    "review.closed": ('"{name}" was closed', "It was closed without being merged."),
}


def _review_authors(pr: dict) -> set:
    """Whoever opened a review, and its draft's owner."""
    return {x for x in (pr.get("actor"), pr.get("source_branch_owner")) if x}


def _review_people(pr: dict) -> set:
    """The people a review asks, and everyone who gave it a verdict or a comment."""
    review = pr.get("review") or {}
    asked = {r["id"] for r in review.get("reviewers") or () if r.get("type") == "user"}
    return asked | set(pr.get("reviewers") or ()) | {r["by"] for r in review.get("reviews") or () if r.get("by")}


async def _tell_review_people(session: AsyncSession, kind: str, *, ws_id: str, pr: dict, actor: str,
                              to: Iterable[str], body: Optional[str] = None) -> None:
    """Tell ``to`` what happened to a review, in their Inbox, linking to its page: never its actor,
    and not again while an earlier notice of the same kind on it is unread (``resource_type``
    ``review``, which opening the review marks read). Best-effort: never fails the change."""
    try:
        title, default = _REVIEW_NEWS[kind]
        name = (pr.get("title") or "").strip() or "Untitled review"
        await notification_repo.notify(
            session, user_ids=set(to), kind=kind, title=title.format(name=name),
            body=(body or "").strip()[:280] or default, link=f"/workspaces/{ws_id}/reviews/{pr['pr_id']}",
            actor_id=actor, resource_type="review", resource_id=pr["pr_id"], dedupe_unread=True)
    except Exception:  # noqa: BLE001 — telling people never fails the change it tells of
        logger.warning("could not tell the people of review %s (%s)", pr.get("pr_id"), kind, exc_info=True)


async def _group_people(session: AsyncSession, groups: Iterable[str], cap: int = 200) -> set:
    """The members of ``groups``, to tell what is asked of their group: the first ``cap`` of them."""
    from backend.app.db.repositories import group_repo
    people: set = set()
    for g in groups:
        people.update(m.user_id for m in await group_repo.list_group_members(session, g))
        if len(people) >= cap:
            return set(sorted(people)[:cap])
    return people


async def _drafts_policy_of(session: AsyncSession, data_source_id: Optional[str]):
    """The drafts and reviews policy ``data_source_id`` works under (``drafts_policy``). A graph
    whose data source row is gone follows the platform's policy."""
    from backend.app.services import drafts_policy
    if data_source_id:
        try:
            return await drafts_policy.load(session, data_source_id)
        except LookupError:
            pass
    return await drafts_policy.effective()


async def _pr_policy(svc: GraphVersioningService, session: AsyncSession, pr: dict):
    """The policy of the data source a review merges into."""
    target = await svc.get_graph(str(pr["target_graph_id"]))
    return await _drafts_policy_of(session, (target or {}).get("data_source_id"))


async def _playground_maker(session: AsyncSession, ws_id: str, data_source_id: Optional[str],
                            user_id: str, claims: PermissionClaims) -> bool:
    """Whether the caller made ``data_source_id`` in the Playground (or is an admin there), and so
    finishes their own work on it without publish (``playground_policy.is_playground_maker``).
    Nothing is read outside the Playground."""
    from backend.app.db.models import WorkspaceDataSourceORM
    if claims.key_scope is not None or not data_source_id \
            or await playground_policy.playground_of(session, ws_id) is None:
        return False
    return await playground_policy.is_playground_maker(
        session, await session.get(WorkspaceDataSourceORM, data_source_id), user_id, claims)


async def _playground_maker_of_graph(svc: GraphVersioningService, session: AsyncSession, ws_id: str,
                                     graph_id: Optional[str], user_id: str,
                                     claims: PermissionClaims) -> bool:
    """:func:`_playground_maker` of a graph of ``ws_id``: of its data source."""
    if claims.key_scope is not None or not graph_id \
            or await playground_policy.playground_of(session, ws_id) is None:
        return False
    meta = await svc.get_graph(str(graph_id))
    return bool(meta) and meta.get("workspace_id") == ws_id and await _playground_maker(
        session, ws_id, meta.get("data_source_id"), user_id, claims)


async def _may_publish(session: AsyncSession, ws_id: str, data_source_id: Optional[str], user_id: str,
                       claims: PermissionClaims) -> bool:
    """Whether the caller may advance main here — publish a draft, merge its review: with publish
    (an API key: its owner's), or as the data source's Playground maker."""
    key = claims.key_scope
    if key.owner_publishes(ws_id) if key is not None else has_permission(claims, _PUBLISH, workspace_id=ws_id):
        return True
    return await _playground_maker(session, ws_id, data_source_id, user_id, claims)


async def _with_can_publish(session: AsyncSession, ws_id: str, meta: Optional[dict], user_id: str,
                            claims: PermissionClaims, branches: Iterable[dict]) -> None:
    """``access.canPublish`` on each branch that says what its reader may do with it: whether they
    may advance main (:func:`_may_publish`), one answer for the graph."""
    accesses = [b["access"] for b in branches if b.get("access") is not None]
    if accesses:
        can = await _may_publish(session, ws_id, (meta or {}).get("data_source_id"), user_id, claims)
        for access in accesses:
            access["canPublish"] = can


async def require_publish_or_maker(
    request: Request,
    user: User = Depends(get_current_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """``require_publish`` — or, in the Playground, the maker of the graph it publishes into (the
    route's own graph; a review's target, a draft's or a fork's), who finishes their own work
    without publish. Anyone else is refused as ``require_publish`` refuses them."""
    ws_id = request.path_params["ws_id"]
    if claims.key_scope is None and not has_permission(claims, _PUBLISH, workspace_id=ws_id):
        graph_id = request.path_params.get("graph_id")
        if graph_id is None and await playground_policy.playground_of(session, ws_id) is not None:
            pr = await svc.get_pr(request.path_params["pr_id"]) or {}
            graph_id = pr.get("target_graph_id")                             # the main it advances
        if await _playground_maker_of_graph(svc, session, ws_id, graph_id, user.id, claims):
            return user
    return await require_publish(request, user, claims, session)


require_publish_or_maker.gate_label = require_publish.gate_label + "; in the Playground, the graph's maker"


async def draft_level(session: AsyncSession, data_source_id: Optional[str],
                      asked: Optional[str] = None) -> str:
    """The level a new draft of ``data_source_id`` starts at: ``asked``, else its policy's default
    (``drafts_policy``). A level the policy rules out is a 409 ``private_drafts_disabled`` or
    ``public_drafts_disabled``. A graph whose data source row is gone follows the built-in policy."""
    policy = await _drafts_policy_of(session, data_source_id)
    level = asked or policy.default_visibility
    if not policy.allows(level):
        raise HTTPException(status_code=409, detail={
            "type": f"{level}_drafts_disabled",
            "message": f"This data source doesn't allow {level} drafts: start a "
                       f"{policy.default_visibility} one."})
    return level


@router.post("/graphs/{graph_id}/branches", response_model=OpenDraftResponse, status_code=201)
async def open_draft(
    ws_id: str, graph_id: str, body: OpenDraftRequest,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    claims: PermissionClaims = Depends(get_permission_claims),
    _meta: dict = Depends(graph_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Open a draft at ``visibility``, else at the level its data source's policy starts one. The
    deprecated ``shared`` asks for a private draft, as it always opened one only its people see.
    In the Playground, only on a graph the caller made (403 ``playground_not_yours``)."""
    await playground_policy.assert_graph_maker(session, ws_id, _meta.get("data_source_id"), user.id, claims)
    asked = body.visibility or ("private" if body.shared else None)
    level = await draft_level(session, _meta.get("data_source_id"), asked)
    with _domain_errors():
        branch_id = await svc.open_draft(
            graph_id=graph_id, owner=user.id, name=body.name,
            originating_view_id=body.originating_view_id, visibility=level,
        )
    await _ensure_view_layout_overlay(body.originating_view_id, branch_id)
    return {"branch_id": branch_id}


@router.get("/graphs/{graph_id}/branches/{branch_id}", response_model=BranchResponse)
async def get_branch(
    ws_id: str, graph_id: str, branch_id: str,
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    claims: PermissionClaims = Depends(get_permission_claims),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """One branch as the list shows it: its level, the caller's role on it and what they may do
    with it. 404 for a draft the caller may not read, as for one that doesn't exist."""
    with _domain_errors():
        branch = await svc.get_branch(graph_id=graph_id, branch_id=branch_id, viewer=viewer)
    await _attach_user_names(session, [branch])
    await _with_can_publish(session, ws_id, _meta, viewer.actor, claims, [branch])
    return branch


@router.get("/graphs/{graph_id}/branches/{branch_id}/members")
async def list_branch_members(
    ws_id: str, graph_id: str, branch_id: str,
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    session: AsyncSession = Depends(get_db_session),
    svc: GraphVersioningService = Depends(get_versioning_service),
):
    await _assert_draft_visible(svc, graph_id, branch_id, viewer)
    with _domain_errors():
        members = await svc.list_branch_members(graph_id=graph_id, branch_id=branch_id)
        my_role = await svc.my_branch_role(graph_id=graph_id, branch_id=branch_id, actor=viewer.actor)
    users = await resolve_user_ids(session, {m["subjectId"] for m in members if m["subjectType"] == "user"})
    groups = {}
    for gid in {m["subjectId"] for m in members if m["subjectType"] == "group"}:
        group = await group_repo.get_group_by_id(session, gid)
        groups[gid] = group.name if group else None
    for m in members:
        m["name"] = (users.get(m["subjectId"], (None, None))[0] if m["subjectType"] == "user"
                     else groups[m["subjectId"]])
    return {"members": members, "myRole": my_role}


async def _assert_member_eligible(session: AsyncSession, ws_id: str, subject_type: str,
                                  subject_id: str, role: str) -> None:
    """Who is added to a draft must exist and, as a user, read the workspace's data sources (and
    edit them, for editor or maintainer). A group is checked only to exist: its members are
    checked at write time, by the routes' own permission gate."""
    if subject_type == "group":
        if await group_repo.get_group_by_id(session, subject_id) is None:
            raise IneligibleMember(subject_id, "unknown_group")
        return
    if await user_repo.get_user_by_id(session, subject_id) is None:
        raise IneligibleMember(subject_id, "unknown_user")
    claims = await permission_service.resolve(session, subject_id)
    if not has_permission(claims, _READ, workspace_id=ws_id):
        raise IneligibleMember(subject_id, "no_read")
    if role != "viewer" and not has_permission(claims, _MANAGE, workspace_id=ws_id):
        raise IneligibleMember(subject_id, "no_manage")


@router.post("/graphs/{graph_id}/branches/{branch_id}/members")
async def add_branch_member(
    ws_id: str, graph_id: str, branch_id: str, body: BranchMemberRequest,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    session: AsyncSession = Depends(get_db_session),
    svc: GraphVersioningService = Depends(get_versioning_service),
):
    with _domain_errors():
        # Adding a member and changing its role are this one route.
        if body.subject_type == "user" and is_service_account(body.subject_id):
            raise ServiceAccountMember(body.subject_id)     # before anything is read
        return await svc.add_branch_member(
            graph_id=graph_id, branch_id=branch_id, subject_type=body.subject_type,
            subject_id=body.subject_id, role=body.role, actor=user.id,
            check_eligible=lambda: _assert_member_eligible(
                session, ws_id, body.subject_type, body.subject_id, body.role),
            **await _settle_as_checkpoint(session, ws_id, _meta),
        )


@router.delete("/graphs/{graph_id}/branches/{branch_id}/members/{subject_type}/{subject_id}")
async def remove_branch_member(
    ws_id: str, graph_id: str, branch_id: str, subject_type: str, subject_id: str,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Remove a member: whoever loses write access with them has what they staged committed
    first, under their own name (409 ``staged_changes_unsaved`` when it clashes with the draft)."""
    with _domain_errors():
        await svc.remove_branch_member(
            graph_id=graph_id, branch_id=branch_id, subject_type=subject_type,
            subject_id=subject_id, actor=user.id, **await _settle_as_checkpoint(session, ws_id, _meta),
        )
    return {"removed": True}


async def _owners_who_left(session: AsyncSession, ws_id: str, owners) -> set:
    """Which of ``owners`` have left the workspace: their account is gone, deleted or not active,
    or they no longer read its data sources."""
    owners = list(dict.fromkeys(o for o in owners if o))
    idents = await user_repo.get_identities_by_ids(session, owners)
    left = set()
    for owner in owners:
        ident = idents.get(owner)
        if ident is None or ident["deleted"] or ident["status"] != "active" or not has_permission(
                await permission_service.resolve(session, owner), _READ, workspace_id=ws_id):
            left.add(owner)
    return left


async def _assert_owner_eligible(session: AsyncSession, ws_id: str, user_id: str) -> None:
    """Who a draft is handed to: an active person who changes this workspace's data sources."""
    if is_service_account(user_id):
        raise IneligibleOwner(user_id, "service_account")
    user = await user_repo.get_user_by_id(session, user_id)
    if user is None:
        raise IneligibleOwner(user_id, "unknown_user")
    if user.status != "active":
        raise IneligibleOwner(user_id, "inactive")
    if not has_permission(await permission_service.resolve(session, user_id), _MANAGE, workspace_id=ws_id):
        raise IneligibleOwner(user_id, "no_manage")


class TransferDraftRequest(_ApiModel):
    to: str
    # The previous owner stays on as a maintainer; false: they keep nothing.
    keep_previous: bool = Field(default=True, alias="keepPrevious")


@router.post("/graphs/{graph_id}/branches/{branch_id}/transfer", response_model=BranchResponse)
async def transfer_draft(
    ws_id: str, graph_id: str, branch_id: str, body: TransferDraftRequest,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    claims: PermissionClaims = Depends(get_permission_claims),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Hand a draft to someone else: its owner does, at any time; a workspace admin does once its
    owner has left the workspace. It goes to an active person who changes the workspace's data
    sources (422 ``ineligible_owner``). The previous owner stays on as a maintainer unless
    ``keepPrevious`` is false; then, if that takes their write access, what they staged is
    committed first, under their name (409 ``staged_changes_unsaved`` when it clashes)."""
    admin = has_permission(claims, "workspace:admin", workspace_id=ws_id)

    async def owner_left(owner: str) -> bool:
        return owner in await _owners_who_left(session, ws_id, [owner])

    with _domain_errors():
        branch = await svc.transfer_branch(
            graph_id=graph_id, branch_id=branch_id, to=body.to, actor=user.id,
            keep_previous=body.keep_previous, owner_left=owner_left if admin else None,
            check_eligible=lambda: _assert_owner_eligible(session, ws_id, body.to),
            **await _settle_as_checkpoint(session, ws_id, _meta))
    previous = branch.pop("previous_owner")
    if branch["owner"] != previous:
        from backend.app.api.v1.endpoints.graph import _record_versioning
        await _record_versioning(session, "workspace.versioning.draft_transferred",
                                 _meta.get("data_source_id"), {"graphId": graph_id, "branchId": branch_id,
                                                               "from": previous, "to": branch["owner"]})
        await _tell_draft_people(session, svc, "draft.transferred", ws_id=ws_id, meta=_meta,
                                 graph_id=graph_id, branch_id=branch_id, actor=user.id, to=branch["owner"])
    await _attach_user_names(session, [branch])
    return branch


async def _settle_as_checkpoint(session: AsyncSession, ws_id: str, meta: dict) -> dict:
    """What a checkpoint is checked against (containment, ontology rules, node identity), for the
    commits that save someone's staged edits before they lose write access."""
    return {"containment_edge_types": await _live_containment_types(session, ws_id, meta.get("data_source_id")),
            "ontology_rules": await _rules_for_meta(session, ws_id, meta),
            "node_identity": await _node_identity_for_meta(session, meta)}


class DraftLevelRequest(_ApiModel):
    visibility: Literal["public", "private"]


class DraftLevelImpactResponse(_ApiModel):
    visibility: str
    # Who the change takes write access from, with edits staged: committed under their names first.
    saved: List[Dict[str, Any]]
    user_names: Dict[str, str] = Field(default_factory=dict, alias="userNames")


@router.post("/graphs/{graph_id}/branches/{branch_id}/visibility", response_model=BranchResponse)
async def set_draft_visibility(
    ws_id: str, graph_id: str, branch_id: str, body: DraftLevelRequest,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Make a draft public or private (its owner or a maintainer), within its data source's policy
    (409 ``private_drafts_disabled`` / ``public_drafts_disabled``). Made private, the writers it
    loses have what they staged committed first, under their own names; edits that clash with the
    draft leave it as it was (409 ``staged_changes_unsaved``, naming whose)."""
    await draft_level(session, _meta.get("data_source_id"), body.visibility)
    with _domain_errors():
        before = (await svc.get_branch(graph_id=graph_id, branch_id=branch_id, viewer=viewer))["visibility"]
        branch = await svc.set_visibility(
            graph_id=graph_id, branch_id=branch_id, visibility=body.visibility, actor=user.id,
            **await _settle_as_checkpoint(session, ws_id, _meta))
    if branch["visibility"] != before:
        from backend.app.api.v1.endpoints.graph import _record_versioning
        await _record_versioning(session, "workspace.versioning.draft_visibility_changed",
                                 _meta.get("data_source_id"), {"graphId": graph_id, "branchId": branch_id,
                                                               "from": before, "to": branch["visibility"]})
    if (before, branch["visibility"]) == ("public", "private"):
        await _tell_draft_people(session, svc, "draft.made_private", ws_id=ws_id, meta=_meta,
                                 graph_id=graph_id, branch_id=branch_id, actor=user.id)
    await _attach_user_names(session, [branch])
    return branch


@router.get("/graphs/{graph_id}/branches/{branch_id}/visibility-impact", response_model=DraftLevelImpactResponse)
async def draft_visibility_impact(
    ws_id: str, graph_id: str, branch_id: str,
    visibility: Literal["public", "private"] = Query(...),
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """What making the draft ``visibility`` would do, for its owner or a maintainer to see first:
    whose staged edits are committed under their names before it changes, and how many."""
    with _domain_errors():
        impact = await svc.visibility_impact(graph_id=graph_id, branch_id=branch_id,
                                             visibility=visibility, actor=user.id)
    resolved = await resolve_user_ids(session, {s["actor"] for s in impact["saved"]}) if impact["saved"] else {}
    return {**impact, "user_names": {uid: disp for uid, (disp, _email) in resolved.items() if disp}}


@router.post("/graphs/{graph_id}/branches/{branch_id}/changes", response_model=StageResponse)
async def stage_changes(
    ws_id: str, graph_id: str, branch_id: str, body: StageRequest,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    claims: PermissionClaims = Depends(get_permission_claims),
    _meta: dict = Depends(graph_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Stage changes on a draft. In the Playground, only on a graph the caller made (403
    ``playground_not_yours``)."""
    await playground_policy.assert_graph_maker(session, ws_id, _meta.get("data_source_id"), user.id, claims)
    rules = await _rules_for_meta(session, ws_id, _meta)
    ops = _stage_ops(body.ops)
    with _domain_errors():
        assigned = await svc.stage_changes(
            graph_id=graph_id, branch_id=branch_id, actor=user.id,
            ops=ops,
            ontology_rules=rules,
        )
    return {"assigned": assigned, "count": len(body.ops)}


@router.post("/graphs/{graph_id}/branches/{branch_id}/commit", response_model=CheckpointResponse)
async def checkpoint(
    ws_id: str, graph_id: str, branch_id: str, body: CheckpointRequest,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    cset = await _live_containment_types(session, ws_id, _meta.get("data_source_id"))
    rules = await _rules_for_meta(session, ws_id, _meta)
    identity = await _node_identity_for_meta(session, _meta)
    with _domain_errors():
        commit_id = await svc.checkpoint(
            graph_id=graph_id, branch_id=branch_id, actor=user.id, message=body.message,
            resolutions=body.resolutions, containment_edge_types=cset,
            ontology_rules=rules, node_identity=identity,
        )
    return {"commit_id": commit_id, "staged_changes": commit_id is not None}


@router.get("/graphs/{graph_id}/branches/{branch_id}/merge-preview", response_model=MergePreviewResponse)
async def merge_preview(
    ws_id: str, graph_id: str, branch_id: str,
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
):
    # The draft must be this graph's, and the caller's to read: a preview
    # shows what it would change.
    await _assert_line_readable(svc, graph_id, branch_id, viewer)
    with _domain_errors():
        return await svc.preview_merge(graph_id=graph_id, branch_id=branch_id)


@router.get("/graphs/{graph_id}/branches/{branch_id}/view-changes")
async def branch_view_changes(
    ws_id: str, graph_id: str, branch_id: str,
    user: User = Depends(requires(_READ, workspace="ws_id")),
    claims: PermissionClaims = Depends(get_permission_claims),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """What this draft changes in views, beside its graph changes: the views it creates (imports
    waiting to go live) and updates (imports staged in it, and layer edits). They go live when the
    draft is published, so a draft with nothing else is still worth publishing. Views the caller
    can't read are counted (``hidden``), never shown."""
    from backend.app.api.v1.endpoints.views import _viewer_context
    from backend.app.auth.dependencies import rbac_flag
    from backend.app.db.models import ViewORM
    from backend.app.services import draft_views, view_access

    await _assert_line_readable(svc, graph_id, branch_id, viewer)
    changes = [c for c in await draft_views.changes_on(session, branch_id) if c["workspaceId"] == ws_id]
    visible = changes
    if rbac_flag("RBAC_ENFORCE_VIEWS") and changes:
        ctx = await _viewer_context(session, user, claims)
        visible = []
        for change in changes:
            row = await session.get(ViewORM, change["viewId"])
            if row is not None and await view_access.can_read_view(session, ctx, row):
                visible.append(change)
    names = await resolve_user_ids(session, {c["stagedBy"] for c in visible if c.get("stagedBy")})
    for change in visible:
        change["stagedByName"] = names.get(change.get("stagedBy") or "", (None, None))[0]
    return {"branchId": branch_id, "views": visible, "hidden": len(changes) - len(visible)}


@router.post("/graphs/{graph_id}/branches/{branch_id}/publish", response_model=PublishResponse)
async def publish(
    ws_id: str, graph_id: str, branch_id: str, body: PublishRequest,
    background: BackgroundTasks,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    _publisher: User = Depends(require_publish_or_maker),
    _meta: dict = Depends(graph_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
    ie=Depends(get_import_export_service),
):
    """Publish a draft. One that changes more than ``SYNC_PUBLISH_MAX_CHANGES`` entities is
    published by a job instead: 202 with the job to poll (``GET …/publish-jobs/{jobId}``). Where
    the data source's policy says nobody merges their own changes, 409 ``review_required``. An API
    key publishes where the person or service account it belongs to may (``require_publish``); in
    the Playground, the graph's maker publishes without publish (``require_publish_or_maker``)."""
    policy = await _drafts_policy_of(session, _meta.get("data_source_id"))
    if await svc.branch_change_count(graph_id=graph_id, branch_id=branch_id) > vconfig.SYNC_PUBLISH_MAX_CHANGES:
        with _domain_errors():                   # queuing takes the draft: closed → 409, unknown → 404
            if not policy.self_merge:            # refused now, rather than by the job
                raise ReviewRequired(branch_id)
            return await _queue_publish(ie, workspace_id=ws_id, meta=_meta, graph_id=graph_id,
                                        branch_id=branch_id, actor=user.id, body=body)
    cset = await _live_containment_types(session, ws_id, _meta.get("data_source_id"))
    rules = await _rules_for_meta(session, ws_id, _meta)
    identity = await _node_identity_for_meta(session, _meta)
    with _domain_errors():
        commit_id = await svc.publish(
            graph_id=graph_id, branch_id=branch_id, actor=user.id,
            message=body.message, resolutions=body.resolutions,
            containment_edge_types=cset, ontology_rules=rules, node_identity=identity,
            self_merge=policy.self_merge,
        )
    await _bump_main_cache(graph_id)             # main advanced — invalidate stale canvas reads now
    await _touch_views_data_updated(graph_id, user.id)   # views' "data updated" freshness
    await _promote_view_layout_overlay(branch_id, user.id)   # fold the draft's layer/assignment edits into the published view
    await _tell_draft_people(session, svc, "draft.published", ws_id=ws_id, meta=_meta, graph_id=graph_id,
                             branch_id=branch_id, actor=user.id)
    background.add_task(project_now, graph_id)   # refresh FalkorDB in-process after commit (async); read-fallback + badge cover the window
    return await _publish_answer(svc, graph_id, commit_id)


async def _publish_answer(svc: GraphVersioningService, graph_id: str, commit_id: Optional[str],
                          at_revision: Optional[int] = None) -> Dict[str, Any]:
    """What a publish or merge that answered ``commit_id`` did to ``main``, as every route and job
    says it (:class:`PublishResponse`): ``outcome`` ``published``, as ``commit_id``; or
    ``unchanged`` — nothing was committed — as ``main``'s head; and, either way, the revision of
    ``main`` that holds it. ``at_revision``: the revision an answer recorded when it ran, for
    one read later. A graph gone meanwhile has no commit or revision to say."""
    return await svc.publish_outcome(graph_id=graph_id, commit_id=commit_id, at_revision=at_revision) or {
        "outcome": "published" if commit_id else "unchanged", "commit_id": commit_id or None,
        "revision_id": None}


def _job_summary(answer: Dict[str, Any]) -> Dict[str, Any]:
    """:func:`_publish_answer` as a publish or merge job records it on its summary."""
    return {"commitId": answer["commit_id"], "revisionId": answer["revision_id"],
            "outcome": answer["outcome"]}


def _publish_job_url(workspace_id: str, graph_id: str, job_id: str) -> str:
    """Where a queued publish or merge is followed (``GET …/publish-jobs/{jobId}``)."""
    return f"/api/v1/{workspace_id}/versioning/graphs/{graph_id}/publish-jobs/{job_id}"


async def _queue_publish(ie, *, workspace_id, meta, graph_id, branch_id, actor, body,
                         merge_request_id=None) -> JSONResponse:
    job = await ie.create_publish_job(
        workspace_id=workspace_id, data_source_id=(meta or {}).get("data_source_id"),
        graph_id=graph_id, branch_id=branch_id, actor=actor, message=body.message,
        resolutions=body.resolutions, merge_request_id=merge_request_id)
    started = await ie.start_publish(job["job_id"])
    return JSONResponse(status_code=202, content={
        "jobId": job["job_id"], "graphId": graph_id, "status": started,
        "statusUrl": _publish_job_url(workspace_id, graph_id, job["job_id"])})


async def _queue_fork_merge(ie, *, workspace_id, pr_id, actor, body) -> JSONResponse:
    job = await ie.create_fork_merge_job(workspace_id=workspace_id, pr_id=pr_id, actor=actor,
                                         message=body.message)
    started = await ie.start_fork_job(job["job_id"])
    return JSONResponse(status_code=202, content={
        "jobId": job["job_id"], "graphId": job["graph_id"], "status": started,
        "statusUrl": _publish_job_url(workspace_id, job["graph_id"], job["job_id"])})


_JOB_REFUSAL_MAX_VIOLATIONS = 100


def _bounded_refusal(detail):
    """A refusal as a job keeps it. A large draft can break the ontology on every entity it changes
    (200k violations, 60 MB on the job and to the client, which shows the first two), and a large
    Update from parent conflict on as many, each with the fork's own value of its entity: keep a
    hundred — of conflicts, with the seeds of their entities — and how many there were."""
    violations = detail.get("violations") if isinstance(detail, dict) else None
    if violations and len(violations) > _JOB_REFUSAL_MAX_VIOLATIONS:
        return {**detail, "violations": violations[:_JOB_REFUSAL_MAX_VIOLATIONS], "total": len(violations)}
    conflicts = detail.get("conflicts") if isinstance(detail, dict) else None
    if conflicts and len(conflicts) > _JOB_REFUSAL_MAX_VIOLATIONS:
        kept = conflicts[:_JOB_REFUSAL_MAX_VIOLATIONS]
        ids = {c.get("entity_id") for c in kept}
        return {**detail, "conflicts": kept, "total": len(conflicts),
                "seeds": {eid: v for eid, v in (detail.get("seeds") or {}).items() if eid in ids}}
    return detail


async def _publish_from_job(job: dict) -> dict:
    """Run a queued publish — or the merge of a draft's review — as the route runs one inside the
    request: the target's live ontology, a refusal as the HTTP answer the route gives, then what a
    publish sets off. It runs on the versioning worker's transfer lane, so the projection is left to
    the projection lane (``nudge_projection``) rather than run here.

    ``mergedCommitId`` says the draft is merged already — by an earlier attempt at the job, whose
    worker died or was taken over before it finished the job: then nothing is published, and only
    what a publish sets off runs again (each step is idempotent)."""
    from backend.app.db.engine import get_async_session
    svc = get_versioning_service()
    graph_id, branch_id, actor = job["graphId"], job["branchId"], job["actor"]
    commit_id = job.get("mergedCommitId")
    if commit_id is None:
        try:
            with _domain_errors():
                meta = await svc.get_graph(graph_id)
                if meta is None:                        # trashed, or being purged, since queued
                    raise HTTPException(status_code=404, detail="graph not found")
                if meta.get("fork_parent_graph_id"):    # forks turned off since it was queued
                    await require_forks_enabled()
                async with get_async_session() as session:
                    cset = await _live_containment_types(session, job["workspaceId"], (meta or {}).get("data_source_id"))
                    rules = await _rules_for_meta(session, job["workspaceId"], meta)
                    identity = await _node_identity_for_meta(session, meta)
                    # As it is now: a rule tightened since the job was queued holds.
                    policy = await _drafts_policy_of(session, (meta or {}).get("data_source_id"))
                    # An import publishing itself was allowed to when it was asked for, perhaps
                    # hours ago: its owner must still hold publish (an API key's too), or still be
                    # the graph's Playground maker.
                    if job.get("autoPublish") and not await _may_publish(
                            session, job["workspaceId"], (meta or {}).get("data_source_id"), actor,
                            await permission_service.resolve(session, actor)):
                        raise PublishRequired(_AUTO_PUBLISH_NEEDS)
                if job.get("mergeRequestId"):
                    commit_id = await svc.merge_mr(
                        mr_id=job["mergeRequestId"], actor=actor, message=job["message"],
                        resolutions=job.get("resolutions"), containment_edge_types=cset, ontology_rules=rules,
                        queued=True, node_identity=identity, self_merge=policy.self_merge, rule=policy.rule)
                else:
                    commit_id = await svc.publish(
                        graph_id=graph_id, branch_id=branch_id, actor=actor, message=job["message"],
                        resolutions=job.get("resolutions"), containment_edge_types=cset, ontology_rules=rules,
                        queued=True, node_identity=identity, self_merge=policy.self_merge)
        except HTTPException as exc:
            return {"error": {"status": exc.status_code, "detail": _bounded_refusal(exc.detail)}}
    await _bump_main_cache(graph_id)
    await _touch_views_data_updated(graph_id, actor)
    await _promote_view_layout_overlay(branch_id, actor)
    await nudge_projection(graph_id)
    async with get_async_session() as session:
        await _tell_draft_people(session, svc, "draft.published", ws_id=job["workspaceId"],
                                 meta=await svc.get_graph(graph_id) or {}, graph_id=graph_id,
                                 branch_id=branch_id, actor=actor)
    # As it is when the job ends: a draft that changed nothing committed nothing, and main's head holds it.
    return _job_summary(await _publish_answer(svc, graph_id, commit_id))


@router.get("/graphs/{graph_id}/publish-jobs/{job_id}", response_model=PublishJobResponse)
async def get_publish_job(
    ws_id: str, graph_id: str, job_id: str,
    _user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    ie=Depends(get_import_export_service),
):
    """Where a large draft's publish (or review merge) is, or a fork review's merge (its parent's
    job): pending, running, completed with what it did to ``main`` (``outcome``: ``published`` as
    its commit, or ``unchanged``, nothing committed) and the revision of ``main`` that holds it, or
    failed with the answer a publish inside the request would have given."""
    answer = _job_answer(await ie.get_job(job_id), job_id, graph_id, ("publish", "fork_merge"),
                         "publish job not found", "publishing failed")
    summary = answer.pop("summary")
    if answer["status"] == "completed":
        # Recorded when the job ended. A job that ended before it recorded its outcome is read from
        # its commit — one that isn't on main (none, or its draft's own head) committed nothing,
        # and names the commit at the revision it recorded, or main's head — and keeps the revision
        # it recorded.
        if summary.get("outcome") is None:
            answer.update(await _publish_answer(svc, graph_id, answer["commit_id"],
                                                at_revision=summary.get("revisionId")))
        else:
            answer["outcome"], answer["commit_id"] = summary["outcome"], answer["commit_id"] or None
        if summary.get("revisionId") is not None:
            answer["revision_id"] = summary["revisionId"]
    return answer


@router.get("/graphs/{graph_id}/update-jobs/{job_id}", response_model=UpdateJobResponse)
async def get_update_job(
    ws_id: str, graph_id: str, job_id: str,
    _user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    ie=Depends(get_import_export_service),
):
    """Where a fork's Update from parent run as a job is (``graph_id``: the fork): pending,
    running, completed with what the update did, or failed with the answer the route would have
    given inside the request (its conflicts)."""
    answer = _job_answer(await ie.get_job(job_id), job_id, graph_id, ("fork_update",),
                         "update job not found", "the update failed")
    summary = answer.pop("summary")
    return {**answer, "parent_seq": summary.get("parentSeq"), "wrote": summary.get("wrote"),
            "up_to_date": summary.get("upToDate")}


def _job_answer(job: Optional[dict], job_id: str, graph_id: str, types: tuple, missing: str,
                died: str) -> dict:
    """A job run instead of a request, as its route answers it: 404 ``missing`` unless it is one of
    ``types`` on ``graph_id``; a job that died rather than refused says ``died``."""
    if job is None or job["jobType"] not in types or job["graphId"] != graph_id:
        raise HTTPException(status_code=404, detail=missing)
    summary = job.get("summary") or {}
    error = summary.get("error")
    if job["status"] == "failed" and error is None:          # died rather than refused
        error = {"status": 500, "detail": job.get("errorMessage") or died}
    return {"job_id": job_id, "graph_id": graph_id, "status": job["status"],
            "commit_id": summary.get("commitId"), "error": error, "summary": summary}


@router.post("/graphs/{graph_id}/branches/{branch_id}/abandon", response_model=BranchResponse)
async def abandon_draft(
    ws_id: str, graph_id: str, branch_id: str,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    with _domain_errors():
        result = await svc.abandon_draft(graph_id=graph_id, branch_id=branch_id, actor=user.id)
    await _drop_view_layout_overlays(branch_id)   # layout edits vanish with the draft (Git-like)
    told = await _tell_draft_people(session, svc, "draft.discarded", ws_id=ws_id, meta=_meta, graph_id=graph_id,
                                    branch_id=branch_id, actor=user.id)
    if result.get("closed_review_id"):                      # its review closed with it
        closed = await svc.get_pr(result["closed_review_id"])
        if closed:
            await _tell_review_people(session, "review.closed", ws_id=ws_id, pr=closed, actor=user.id,
                                      to=_review_people(closed) - told)
    return result


@router.patch("/graphs/{graph_id}/branches/{branch_id}", response_model=BranchResponse)
async def update_branch(
    ws_id: str, graph_id: str, branch_id: str, body: UpdateBranchRequest,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
):
    """Edit a draft's name / description (owner or maintainer). ``isShared`` is 422: a draft is
    shared by adding members, and its level changes through ``…/visibility``."""
    if body.is_shared is not None:
        raise HTTPException(status_code=422, detail={
            "type": "is_shared_retired",
            "message": "A draft is shared by adding members, and made public or private with "
                       "POST …/visibility."})
    with _domain_errors():
        return await svc.update_branch(
            graph_id=graph_id, branch_id=branch_id, actor=user.id,
            name=body.name, description=body.description,
        )


@router.post("/graphs/{graph_id}/branches/{branch_id}/rebase", response_model=RebaseResponse)
async def rebase_draft(
    ws_id: str, graph_id: str, branch_id: str, body: RebaseRequest,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
):
    """Pull the latest ``main`` into a draft ("update branch"). Returns ``{clean, conflicts, changes,
    incoming, baseCommitSeq, alreadyUpToDate}``; on ``clean: false`` the client resolves the conflicts
    and resubmits with ``resolutions``.

    NOTE this route had NO response_model, so it returned the service's raw snake_case dict — while
    the client typed the fields as camelCase. `baseCommitSeq` and `alreadyUpToDate` were therefore
    always `undefined` on the client, which is why "Pull latest" claimed it had pulled changes even
    when the draft was already up to date. The model puts the wire back on the camelCase contract
    every other route here follows."""
    with _domain_errors():
        res = await svc.rebase_draft(
            graph_id=graph_id, branch_id=branch_id, actor=user.id, resolutions=body.resolutions,
        )
    if res["clean"] and not res.get("already_up_to_date"):
        # The pull rewrote the draft: invalidate its read-cache, as /graph/changes does, so the
        # canvas's next read shows main's changes instead of the pre-pull state for the cache TTL.
        await get_graph_cache().bump_generation(
            CacheScope(workspace_id=ws_id, data_source_id=str(_meta.get("data_source_id") or ""),
                       branch_id=branch_id)
        )
    return res


@router.get("/graphs/{graph_id}/watermark", response_model=WatermarkModel)
async def get_watermark(
    ws_id: str, graph_id: str,
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Projection freshness for ``main`` — drives the "refreshing…" badge cheaply (no state materialised).
    404 for a fork whose parent's graph is gone. With the update in flight's progress: one Redis
    read, only while one may be (``update_progress.for_watermark``)."""
    try:
        wm = await svc.projection_watermark(graph_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    wm["progress"] = await update_progress.for_watermark(graph_id, wm)
    wm["helpers"] = await _helpers_state(svc, graph_id, wm)
    return await _watermark_model(session, wm)


#: How long the watermark waits for a key's helper stamp and its graph's containment types
#: before it answers without them.
_HELPERS_READ_S = 1.0


async def _helpers_state(svc: GraphVersioningService, graph_id: str,
                         wm: dict) -> Optional[Dict[str, Any]]:
    """The board's helpers on the graph's key as its reads take them (``helpers_ready``), from
    the key's stamp (read-only: a key that is not there is never made) and the ontology's
    containment types. Not ready on a key that is not the platform's (only its own are kept, and
    it is never read), or when either could not be read in time. None for a fork."""
    if wm.get("reads_through"):
        return None
    off = {"ready": False, "version": None}
    name = wm.get("falkor_graph_name")
    if not (wm.get("owns_falkor_graph") and name):
        return off
    factory = get_falkor_read_factory()
    if factory is None:
        return off
    from backend.app.services import projection_target
    from backend.app.services.versioning.board_helpers import helpers_ready
    from backend.app.services.versioning.helpers_keeper import read_stamp

    async def read():
        client = factory(name, wm.get("falkor_provider"))
        if inspect.isawaitable(client):
            client = await client
        return (await read_stamp(client),
                await projection_target.resolve_containment_edge_types(svc, graph_id))

    try:
        stamp, types = await asyncio.wait_for(read(), timeout=_HELPERS_READ_S)
    except Exception as exc:                             # an answer without them, never a failure
        # Says what failed, not which graph: the id came in on the request (log injection).
        logger.debug("watermark: board helpers not read: %s", exc)
        return off
    return {"ready": types is not None and helpers_ready(stamp, types),
            "version": None if stamp is None else stamp.version}


@router.get("/graphs/{graph_id}/branches/{branch_id}/freshness", response_model=BranchFreshnessModel)
async def get_branch_freshness(
    ws_id: str, graph_id: str, branch_id: str,
    since_seq: Optional[int] = Query(None, alias="sinceSeq", ge=0,
                                     description="the headCommitSeq of the last poll"),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    claims: PermissionClaims = Depends(get_permission_claims),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Live "is this draft behind main?" signal — O(1), safe to poll frequently while editing so a
    branch owner learns RIGHT AWAY (not at merge) that a teammate published and they must pull.
    Also the draft's own head, level and what the caller may do with it; with ``sinceSeq``, what
    others committed to it since, and who (``savedSince``). A draft the caller may no longer read
    is a 404."""
    await _assert_draft_visible(svc, graph_id, branch_id, viewer)
    with _domain_errors():
        f = await svc.branch_freshness(graph_id=graph_id, branch_id=branch_id, since_seq=since_seq,
                                       viewer=viewer)
    await _with_can_publish(session, ws_id, _meta, viewer.actor, claims, [f])
    names = {}
    if f["saved_since"] and f["saved_since"]["by"]:
        resolved = await resolve_user_ids(session, set(f["saved_since"]["by"]))
        names = {uid: disp for uid, (disp, _email) in resolved.items() if disp}
    return BranchFreshnessModel(behind=f["behind"], behind_by=f["behind_by"],
                                behind_by_people=f["behind_by_people"],
                                pull_required=f["pull_required"], pull_reason=f["pull_reason"],
                                main_head_commit_seq=f["main_head_commit_seq"],
                                base_commit_seq=f["base_commit_seq"], status=f["status"],
                                head_commit_seq=f["head_commit_seq"], visibility=f["visibility"],
                                access=f["access"], saved_since=f["saved_since"], user_names=names,
                                reads_from=f["reads_from"])


async def _watermark_model(session: AsyncSession, wm: dict) -> WatermarkModel:
    # The provider's display name lives in the management DB, not the graphver store.
    provider = (await provider_repo.get_provider_orm(session, wm["falkor_provider"])
                if wm.get("falkor_provider") else None)
    return WatermarkModel(committed=wm["committed"], projected=wm["projected"],
                          fresh=wm["fresh"], status=wm["status"],
                          served=wm.get("served"),
                          served_revision=_revision_model(wm.get("served_revision")),
                          read_route=ReadRouteModel(**wm["read_route"]),
                          target=wm.get("target", 0),
                          last_error=wm.get("last_error"),
                          last_projected_at=wm.get("last_projected_at"),
                          progress_done=wm.get("progress_done"),
                          progress_total=wm.get("progress_total"),
                          committed_revision=_revision_model(wm.get("committed_revision")),
                          projected_revision=_revision_model(wm.get("projected_revision")),
                          projection_key=wm.get("falkor_graph_name"),
                          provider_id=wm.get("falkor_provider"),
                          provider_name=provider.name if provider is not None else None,
                          owned=wm.get("owns_falkor_graph", False),
                          epoch=wm.get("epoch", 0),
                          failed_attempts=wm.get("failed_attempts", 0),
                          next_retry_at=wm.get("next_retry_at"),
                          liveness_error=wm.get("liveness_error"),
                          external_drift=wm.get("external_drift"),
                          quarantine=wm.get("quarantine"),
                          reads_through=wm.get("reads_through"),
                          reads_from=wm.get("reads_from"),
                          residency=wm.get("residency", "standard"),
                          residency_state=wm.get("residency_state", "resident"),
                          evicted_reason=wm.get("evicted_reason"),
                          last_read_at=wm.get("last_read_at"),
                          size_bytes=wm.get("size_bytes"),
                          rehydrating_since=wm.get("rehydrating_since"),
                          read_mode=wm.get("read_mode", "latest"),
                          read_mode_declared=wm.get("read_mode_declared"),
                          read_mode_source=wm.get("read_mode_source", "platform"),
                          read_mode_why=wm.get("read_mode_why") or [],
                          window_rows=wm.get("window_rows"),
                          candidate=(BuildModel(**wm["candidate"]) if wm.get("candidate")
                                     else None),
                          progress=(UpdateProgressModel(**wm["progress"]) if wm.get("progress")
                                    else None),
                          helpers=(HelpersModel(**wm["helpers"]) if wm.get("helpers")
                                   else None))


def _revision_model(rev: Optional[dict]) -> Optional[RevisionModel]:
    return None if not rev else RevisionModel(
        commit_id=rev["commit_id"], created_at=rev.get("created_at"),
        actor=rev.get("actor"), message=rev.get("message"),
    )


@router.post("/graphs/{graph_id}/projection/rebuild", response_model=RebuildResponse)
async def rebuild_projection(
    ws_id: str, graph_id: str,
    background: BackgroundTasks,
    _user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Force a full replay of committed ``main`` from Postgres (the SoR) into the graph's FalkorDB
    cache — the "rebuild the cache" operator action. Pins an unpinned graph to its data source's
    real graph first; 409 if there is still no FalkorDB target (nothing to rebuild). Idempotent: a
    projection/rebuild already in flight returns ``started=false``/``alreadyRunning=true`` untouched.
    A rebuild it starts replays main from the start: it clears the pass cursor a rebuild that
    stopped part-way and then failed left in the key (best effort, when this process reaches
    FalkorDB). The catch-up runs in-process as a background task (same path publish/merge use)
    and is scheduled ALWAYS — even when ``started=false`` — so a stranded 'projecting'/'rebuilding'
    status on a worker-less deployment self-heals (``project_now`` is an idempotent catch-up, a
    no-op when the cache is already fresh).

    A graph that reads ``beside`` may have its rebuild built beside its key (``beside``: true): a
    new key seeded from Postgres while its readers keep the version they have, then switched to.
    The serving key, its cursor included, is left as it is, and the projection worker builds it
    (nudged), within its own limit on builds at once."""
    await _repair_projection_target(graph_id)            # self-heal: pin an unpinned graph when possible
    try:
        wm = await svc.projection_watermark(graph_id)
    except ValueError as exc:                            # a fork whose parent's graph is gone
        raise HTTPException(status_code=404, detail=str(exc))
    name = wm.get("falkor_graph_name")
    # No real target — NULL or the synthetic ``gv_<id>`` placeholder nothing reads (mirrors the
    # projector's unpinned skip). Nothing is cached, so there is nothing to rebuild.
    if not name or name == f"gv_{graph_id}":
        raise HTTPException(status_code=409, detail="no FalkorDB projection target for this graph")
    try:
        started = await svc.request_projection_rebuild(graph_id)
    except ConcurrencyError as exc:            # enabling version control hasn't finished
        raise HTTPException(status_code=409, detail={"type": "bootstrapping", "message": str(exc)})
    wm = await svc.projection_watermark(graph_id)
    building = wm.get("candidate") or {}
    # Built beside the serving key, or by a move that rebuilds too: nothing here touches the key
    # that serves, and the worker takes the build on.
    beside = building.get("reason") == "rebuild" or bool(building.get("rebuild"))
    proj = _get_projector() if started and not beside else None
    if proj is not None:
        # The rebuild replays main from the start: a pass that stopped part-way and then failed
        # left its cursor in the key, which the rebuild's first pass would otherwise resume.
        await proj.forget_cursor(graph_id)
    if beside:
        # A build's steps are the projection worker's (within buildConcurrency), never this
        # process's: a nudge, and the poll takes it up whatever the nudge's fate.
        background.add_task(nudge_projection, graph_id)
    else:
        # Schedule the catch-up unconditionally: even on the already-in-flight (started=False)
        # path, rebuild_now is an idempotent catch-up (and self-deduplicates per graph), so a
        # status stranded by a lost worker self-heals. Unlike project_now's 10s interactive
        # ceiling, the rebuild budget (REBUILD_SYNC_TIMEOUT_SECS) lets a real full reseed finish.
        background.add_task(rebuild_now, graph_id)
    return RebuildResponse(started=started, already_running=not started, beside=beside,
                           watermark=await _watermark_model(session, wm))


# Per-graph in-process guard: a reconcile is a request-scoped full scan; a second concurrent one
# for the same graph is redundant load, so it 409s rather than double-scanning. Check + add have no
# await between them, so they're atomic on the event loop (no lock needed).
_reconcile_inflight: set = set()


@router.post("/graphs/{graph_id}/projection/reconcile", response_model=DriftReportModel)
async def reconcile_projection(
    ws_id: str, graph_id: str, body: ReconcileRequest,
    _user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
):
    """Validate that ALL committed ``main`` in Postgres is present in the FalkorDB cache — a
    streamed, full-coverage drift report (counts + id-set diff, plus a deep field check when
    ``deep=true``). Request-scoped (no job infra); a concurrent reconcile for the same graph 409s."""
    if graph_id in _reconcile_inflight:
        raise HTTPException(status_code=409, detail="reconcile already running")
    _reconcile_inflight.add(graph_id)
    try:
        from backend.app.services.versioning import db as vdb
        from backend.app.services.versioning.reconcile import ProjectionReconciler
        # Reconcile against the SAME FalkorDB graphs the reader reads (the projector builds its own
        # client from this very factory), over the graphver session scope.
        reconciler = ProjectionReconciler(vdb.graphver_session, get_falkor_read_factory())
        try:
            report = await reconciler.reconcile(graph_id, deep=body.deep)
        except Exception as exc:
            # The reconcile scans the FalkorDB read layer directly; a connection/query failure there
            # is an availability blip, not a server bug — surface a clean 503 so the Data Health UI
            # says "try again shortly" instead of showing a raw 500.
            logger.warning("reconcile scan failed for %s: %s", graph_id, exc)
            raise HTTPException(
                status_code=503, detail="fast read layer is unreachable — try again shortly")
    finally:
        _reconcile_inflight.discard(graph_id)
    return DriftReportModel.model_validate(dataclasses.asdict(report))


async def _set_frozen(svc, session: AsyncSession, meta: dict, graph_id: str, expected_rev: int,
                      frozen: bool) -> dict:
    with _domain_errors():
        res = await svc.set_frozen(graph_id=graph_id, frozen=frozen, expected_rev=expected_rev)
    if res["changed"]:              # a repeat changes nothing, so it records nothing
        from backend.app.api.v1.endpoints.graph import _record_versioning
        await _record_versioning(
            session, "workspace.versioning.frozen" if frozen else "workspace.versioning.unfrozen",
            meta["data_source_id"], {"graphId": graph_id, "rev": res["rev"]})
    return res


@router.post("/graphs/{graph_id}/lifecycle/freeze", response_model=LifecycleResponse)
async def freeze_graph(
    ws_id: str, graph_id: str, body: LifecycleRequest,
    _user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    _publisher: User = Depends(require_publish_or_maker),
    meta: dict = Depends(graph_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Pause editing: every content write to the graph answers 409 ``graph_not_writable`` until
    it is unfrozen; reads, exports and projection go on. ``expectedRev`` is the ``lifecycleRev``
    the caller saw (409 ``version_conflict`` when it moved); freezing a frozen graph is a no-op.
    Open while version control is turned off, so a safety freeze always works."""
    return await _set_frozen(svc, session, meta, graph_id, body.expected_rev, frozen=True)


@router.post("/graphs/{graph_id}/lifecycle/unfreeze", response_model=LifecycleResponse)
async def unfreeze_graph(
    ws_id: str, graph_id: str, body: LifecycleRequest,
    _user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    _publisher: User = Depends(require_publish_or_maker),
    meta: dict = Depends(graph_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Resume editing of a frozen graph; as :func:`freeze_graph` otherwise."""
    return await _set_frozen(svc, session, meta, graph_id, body.expected_rev, frozen=False)


@router.post("/graphs/{graph_id}/commits/{commit_id}/revert", response_model=CommitResponse)
async def revert_commit(
    ws_id: str, graph_id: str, commit_id: str, body: RevertRequest,
    background: BackgroundTasks,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),   # writing main is privileged
    _publisher: User = Depends(require_publish_or_maker),
    _meta: dict = Depends(graph_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
):
    with _domain_errors():
        new_commit_id = await svc.revert_commit(
            graph_id=graph_id, commit_id=commit_id, actor=user.id, message=body.message,
        )
    await _bump_main_cache(graph_id)             # main advanced — invalidate stale canvas reads now
    await _touch_views_data_updated(graph_id, user.id)   # views' "data updated" freshness
    background.add_task(project_now, graph_id)   # refresh FalkorDB in-process after commit (async); read-fallback + badge cover the window
    return {"commit_id": new_commit_id}


@router.post("/graphs/{graph_id}/commits/{commit_id}/restore", response_model=CommitResponse)
async def restore_to_commit(
    ws_id: str, graph_id: str, commit_id: str, body: RevertRequest,
    background: BackgroundTasks,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),   # writing main is privileged
    _publisher: User = Depends(require_publish_or_maker),
    _meta: dict = Depends(graph_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
):
    """Reset main to its state at ``commit_id`` as ONE new ``restore`` commit
    (point-in-time rollback). Unlike revert, a restore overrides everything after
    the target by definition — no conflict path. Empty ``commitId`` no-op returns
    ``""``. Flag-gated like every versioning write (router-level gate)."""
    with _domain_errors():
        new_commit_id = await svc.restore_to_commit(
            graph_id=graph_id, commit_id=commit_id, actor=user.id, message=body.message,
        )
    await _bump_main_cache(graph_id)             # main advanced — invalidate stale canvas reads now
    await _touch_views_data_updated(graph_id, user.id)   # views' "data updated" freshness
    background.add_task(project_now, graph_id)   # refresh FalkorDB in-process after commit (async)
    return {"commit_id": new_commit_id}


@router.get("/graphs/{graph_id}/commits/{commit_id}/restore-preview",
            response_model=RestorePreviewResponse)
async def get_restore_preview(
    ws_id: str, graph_id: str, commit_id: str,
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
):
    """Exact impact a restore to ``commit_id`` would have (per-kind create/update/
    delete counts + how many commits roll back) — powers the confirm dialog.
    Same bounded compute as the write, nothing persisted."""
    with _domain_errors():
        return await svc.restore_preview(graph_id=graph_id, commit_id=commit_id)


# --------------------------------------------------------------------------- #
# Reads / audit                                                                #
# --------------------------------------------------------------------------- #
@router.get("/graphs/{graph_id}/branches/{branch_id}/state", response_model=StateResponse)
async def get_state(
    ws_id: str, graph_id: str, branch_id: str,
    as_of_seq: Optional[int] = Query(None, ge=0, alias="asOfSeq"),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
):
    with _domain_errors():
        state = await svc.materialize_state(graph_id=graph_id, branch_id=branch_id, as_of_seq=as_of_seq, viewer=viewer)
    wm = await svc.projection_watermark(graph_id)
    return {"nodes": state["nodes"], "edges": state["edges"],
            "watermark": {"committed": wm["committed"], "projected": wm["projected"], "fresh": wm["fresh"]}}


@router.get("/graphs/{graph_id}/commits/{commit_id}/state", response_model=StateResponse)
async def get_commit_state(
    ws_id: str, graph_id: str, commit_id: str,
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
):
    """Full graph state as of a specific commit (time-travel by commit id)."""
    with _domain_errors():
        state = await svc.state_at_commit(graph_id=graph_id, commit_id=commit_id, viewer=viewer)
    wm = await svc.projection_watermark(graph_id)
    return {"nodes": state["nodes"], "edges": state["edges"],
            "watermark": {"committed": wm["committed"], "projected": wm["projected"], "fresh": wm["fresh"]}}


async def _assert_line_readable(svc, graph_id: str, branch_id: Optional[str], viewer: Viewer) -> None:
    """A draft named by ``branchId`` must be the graph's and the caller's to read (404 either way)."""
    if branch_id:
        await _assert_draft_visible(svc, graph_id, branch_id, viewer)


async def _assert_draft_visible(svc, graph_id: str, branch_id: str, viewer: Viewer) -> None:
    """READ_DRAFT (doc 13): a draft the caller can't read is a 404, the same as a branch that
    doesn't exist, so its existence doesn't leak."""
    with _domain_errors():
        await svc.assert_branch_readable(graph_id=graph_id, branch_id=branch_id, viewer=viewer)


@router.get("/graphs/{graph_id}/entities/{entity_id}/history", response_model=EntityHistoryResponse)
async def get_entity_history(
    ws_id: str, graph_id: str, entity_id: str,
    branch_id: Optional[str] = Query(None, alias="branchId",
                                     description="the draft being viewed — its own revisions join main's"),
    scope: str = Query("all", pattern="^(all|draft|published)$"),
    limit: int = Query(HISTORY_DEFAULT_LIMIT, ge=1, le=HISTORY_MAX_LIMIT),
    before: Optional[str] = Query(None, description="`nextBefore` of the previous page"),
    include: Optional[str] = Query(None, pattern="^payload$", description="`payload`: each revision's full value"),
    kind: Optional[str] = Query(None, pattern="^(node|edge)$"),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """An entity's revisions, newest first, a page at a time — ``main``'s and those of the draft
    being viewed, never another user's. Each says what it changed, property by property."""
    await _assert_line_readable(svc, graph_id, branch_id, viewer)
    with _domain_errors():
        entity_id = await svc.entity_id_named(graph_id=graph_id, branch_id=branch_id, name=entity_id, kind=kind)
        try:
            page = await entity_history_page(
                svc, graph_id=graph_id, entity_id=entity_id, branch_id=branch_id, scope=scope,
                limit=limit, before=before, include_payload=include == "payload", kind=kind)
        except InvalidCursor as exc:       # a ValueError, which would otherwise read as a 404
            raise HTTPException(status_code=422, detail={"type": "invalid_cursor", "message": str(exc)})
    payload = {"entity_id": entity_id, "kind": page.get("kind"), "versions": page["versions"],
               "has_more": page["hasMore"], "next_before": page["nextBefore"]}
    await _attach_user_names(session, page["versions"], wrapper=payload)
    return payload


@router.get("/graphs/{graph_id}/entities/{entity_id}/revisions/{version_id}",
            response_model=EntityRevisionResponse)
async def get_entity_revision(
    ws_id: str, graph_id: str, entity_id: str, version_id: str,
    branch_id: Optional[str] = Query(None, alias="branchId",
                                     description="the draft being viewed — its own revisions join main's"),
    kind: Optional[str] = Query(None, pattern="^(node|edge)$"),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """One revision of an entity — a row of its history, by its ``id`` — with the entity as that
    revision left it, in the shape the summary's ``include=value`` has; a deletion also carries what
    it removed (``last_value``). **404** for a revision that isn't this entity's on ``main`` or the
    draft being viewed."""
    await _assert_line_readable(svc, graph_id, branch_id, viewer)
    with _domain_errors():
        entity_id = await svc.entity_id_named(graph_id=graph_id, branch_id=branch_id, name=entity_id, kind=kind)
        revision = await entity_revision(svc, graph_id=graph_id, entity_id=entity_id,
                                         version_id=version_id, branch_id=branch_id, kind=kind)
    if revision is None:
        raise HTTPException(status_code=404, detail=f"no revision {version_id} of this entity on this line")
    await _attach_user_names(session, [revision], wrapper=revision)
    return revision


@router.get("/graphs/{graph_id}/entities/{entity_id}/summary", response_model=EntitySummaryResponse)
async def get_entity_summary(
    ws_id: str, graph_id: str, entity_id: str,
    branch_id: Optional[str] = Query(None, alias="branchId"),
    kind: Optional[str] = Query(None, pattern="^(node|edge)$"),
    include: Optional[str] = Query(None, pattern="^value$", description="`value`: the entity and its token"),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Who created the entity and who last changed it, as the line being read has it (a draft
    sees ``main`` at its branch point), its revision counts and — ``include=value`` — its value
    and optimistic-concurrency token. Bounded: a few index lookups, never the whole history."""
    await _assert_line_readable(svc, graph_id, branch_id, viewer)
    with _domain_errors():
        entity_id = await svc.entity_id_named(graph_id=graph_id, branch_id=branch_id, name=entity_id, kind=kind)
        summary = await entity_summary(svc, graph_id=graph_id, entity_id=entity_id, branch_id=branch_id,
                                       kind=kind, include_value=include == "value")
    await _attach_user_names(session, [e for e in (summary["created"], summary["updated"]) if e],
                             wrapper=summary)
    return summary


@router.get("/graphs/{graph_id}/commits", response_model=CommitLogResponse)
async def get_commit_log(
    ws_id: str, graph_id: str,
    branch_id: Optional[str] = Query(None, alias="branchId"),
    originating_view_id: Optional[str] = Query(None, alias="originatingViewId"),
    published_only: bool = Query(False, alias="publishedOnly"),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    before: Optional[int] = Query(None, ge=0, description="Only commits whose `commit_seq` is "
                                  "lower — the previous page's `nextBefore`"),
    after: Optional[int] = Query(None, ge=0, description="Only commits whose `commit_seq` is "
                                 "higher — the newest one you already have"),
    origin: Optional[Literal["people", "automation"]] = Query(None, description=(
        "`people`: commits a person made by hand. `automation`: commits a service account or "
        "the platform made, or that came through an API key. Every commit when unset.")),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Commit log for a branch (default ``main``), or — with ``originatingViewId`` — one
    view's history. ``publishedOnly=true`` returns the view's PUBLISHED (main) timeline
    (its squash-publishes + shared graph-level events), each drillable via the ``/squashed``
    endpoint; without it, every raw draft commit attributed to the view across branches.

    Newest first. ``before``/``after`` bound ``commit_seq`` (exclusive), so a walk through one
    branch's log with ``before=nextBefore`` neither skips nor repeats a commit while new ones
    land, and ``after`` fetches only what is new since the last one you stored."""
    one_branch = originating_view_id is None or published_only
    if before is not None or after is not None:
        if offset:
            raise HTTPException(status_code=400, detail="Page by before/after or by offset, not both")
        if not one_branch:
            raise HTTPException(
                status_code=400,
                detail="before/after page one branch's log; a view's raw history spans branches, "
                       "so page it by offset")
    with _domain_errors():
        commits, has_more = await svc.commit_log_page(
            graph_id=graph_id, branch_id=branch_id, originating_view_id=originating_view_id,
            published_only=published_only, limit=limit, offset=offset, before=before,
            after=after, viewer=viewer, origin=origin)
    next_before = commits[-1]["commit_seq"] if has_more and one_branch and commits else None
    payload = {"commits": commits, "has_more": has_more, "next_before": next_before,
               "api_key_names": await api_key_repo.names_by_ids(
                   session, (c.get("api_key_id") for c in commits))}
    await _attach_user_names(session, commits, wrapper=payload)
    return payload


@router.get("/graphs/{graph_id}/commits/{commit_id}/squashed", response_model=CommitLogResponse)
async def get_squashed_commits(
    ws_id: str, graph_id: str, commit_id: str,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """The raw draft commits squashed into a publish/merge commit — the drill-down behind
    the "merged N commits" affordance. Empty for a non-squash commit."""
    with _domain_errors():
        commits = await svc.squashed_commits(
            graph_id=graph_id, commit_id=commit_id, limit=limit + 1, offset=offset)
    payload = {"commits": commits[:limit], "has_more": len(commits) > limit}
    payload["api_key_names"] = await api_key_repo.names_by_ids(
        session, (c.get("api_key_id") for c in payload["commits"]))
    await _attach_user_names(session, payload["commits"], wrapper=payload)
    return payload


@router.get("/graphs/{graph_id}/branches/{branch_id}/diff", response_model=DiffResponse)
async def get_diff(
    ws_id: str, graph_id: str, branch_id: str,
    from_seq: int = Query(..., ge=0, alias="fromSeq"),
    to_seq: int = Query(..., ge=0, alias="toSeq"),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
):
    with _domain_errors():
        return await svc.diff_commits(graph_id=graph_id, branch_id=branch_id,
                                      from_seq=from_seq, to_seq=to_seq, viewer=viewer)


@router.get("/graphs/{graph_id}/branches/{branch_id}/diff-window",
            response_model=DiffVsMainResponse)
async def get_diff_window(
    ws_id: str, graph_id: str, branch_id: str,
    from_seq: int = Query(..., ge=0, alias="fromSeq"),
    to_seq: int = Query(..., ge=0, alias="toSeq"),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
):
    """A branch's changes between two seqs with WHOLE-PAYLOAD before/after — the shape the Changes
    panel renders. `/diff` answers the same question id-keyed, which can count the changes but not
    show them (no payloads ⇒ the UI can only print raw URNs). Used for "what came in when I pulled":
    the window is main between the draft's old and new base, and the pull commit records both seqs."""
    with _domain_errors():
        return await svc.diff_window(graph_id=graph_id, branch_id=branch_id,
                                     from_seq=from_seq, to_seq=to_seq, viewer=viewer)


@router.get("/graphs/{graph_id}/branches/{branch_id}/diff-vs-main", response_model=DiffVsMainResponse)
async def get_diff_vs_main(
    ws_id: str, graph_id: str, branch_id: str,
    payloads: Literal["all", "changes"] = Query(
        "all", description="`changes`: a modified entity by id and kind alone, without its "
                           "before/after payloads — enough to count changes and ring nodes."),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
):
    """Net diff of a draft against its base (``main`` at the branch point), returned
    as whole node/edge payloads with before/after — the shape the canvas diff overlay
    and Changes panel consume directly, without client-side state joins."""
    with _domain_errors():
        return await svc.diff_branch_vs_base(graph_id=graph_id, branch_id=branch_id, viewer=viewer,
                                             payloads=payloads)


@router.get("/graphs/{graph_id}/branches/{branch_id}/diff-vs-main/summary",
            response_model=DiffSummaryResponse)
async def get_diff_vs_main_summary(
    ws_id: str, graph_id: str, branch_id: str,
    limit: int = Query(200, ge=1, le=1000),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Hierarchical (containment-tree) summary of a draft's changes for the canvas Changes
    panel — top-level groups + global counts + entityType impact rollup."""
    cset = await _live_containment_types(session, ws_id, _meta.get("data_source_id"))
    with _domain_errors():
        return await svc.diff_branch_summary(
            graph_id=graph_id, branch_id=branch_id, containment_edge_types=cset, limit=limit, viewer=viewer)


@router.get("/graphs/{graph_id}/branches/{branch_id}/diff-vs-main/children",
            response_model=DiffChildrenResponse)
async def get_diff_vs_main_children(
    ws_id: str, graph_id: str, branch_id: str,
    container_key: str = Query(..., alias="containerKey"),
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """One group's direct children in a draft's hierarchical diff (lazy-load)."""
    cset = await _live_containment_types(session, ws_id, _meta.get("data_source_id"))
    with _domain_errors():
        return await svc.diff_branch_children(
            graph_id=graph_id, branch_id=branch_id, container_key=container_key,
            containment_edge_types=cset, limit=limit, offset=offset, viewer=viewer)


@router.get("/graphs/{graph_id}/commits/{commit_id}/diff/summary",
            response_model=DiffSummaryResponse)
async def get_commit_diff_summary(
    ws_id: str, graph_id: str, commit_id: str,
    limit: int = Query(200, ge=1, le=1000),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Hierarchical summary of one commit's changes — the History tab's drill-down."""
    cset = await _live_containment_types(session, ws_id, _meta.get("data_source_id"))
    with _domain_errors():
        return await svc.diff_commit_summary(
            graph_id=graph_id, commit_id=commit_id, containment_edge_types=cset, limit=limit, viewer=viewer)


@router.get("/graphs/{graph_id}/commits/{commit_id}/diff/children",
            response_model=DiffChildrenResponse)
async def get_commit_diff_children(
    ws_id: str, graph_id: str, commit_id: str,
    container_key: str = Query(..., alias="containerKey"),
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """One group's direct children in a commit's hierarchical diff (lazy-load)."""
    cset = await _live_containment_types(session, ws_id, _meta.get("data_source_id"))
    with _domain_errors():
        return await svc.diff_commit_children(
            graph_id=graph_id, commit_id=commit_id, container_key=container_key,
            containment_edge_types=cset, limit=limit, offset=offset, viewer=viewer)


# --------------------------------------------------------------------------- #
# Change lists at any size: a draft's changes, or main's between two revisions  #
# --------------------------------------------------------------------------- #
_ChangeKind = Literal["node", "edge", "structure"]
_CHANGE_STATUSES = frozenset({"added", "modified", "removed"})


def _change_origin(branch_id: Optional[str], from_seq: Optional[int],
                   to_seq: Optional[int]) -> ChangeOrigin:
    """Whose changes a list is of: a draft (``branchId``), or ``main`` between two of its
    revisions (``fromSeq`` exclusive, ``toSeq`` inclusive) — one of them, never both."""
    window = from_seq is not None or to_seq is not None
    if (branch_id is None) == (not window):
        raise HTTPException(status_code=422, detail=(
            "Name a draft (branchId), or two revisions of main (fromSeq and toSeq) — one of them"))
    if window:
        if from_seq is None or to_seq is None or from_seq >= to_seq:
            raise HTTPException(status_code=422, detail="fromSeq must be lower than toSeq")
        return ChangeOrigin(from_seq=from_seq, to_seq=to_seq)
    return ChangeOrigin(branch_id=branch_id)


def _change_statuses(raw: Optional[str]) -> tuple:
    statuses = tuple(s for s in (p.strip() for p in (raw or "").split(",")) if s)
    unknown = [s for s in statuses if s not in _CHANGE_STATUSES]
    if unknown:
        raise HTTPException(status_code=422, detail=(
            f"status takes added, modified and removed, comma-separated; not {', '.join(unknown)}"))
    return statuses


_ORIGIN_DOC = {
    "branch_id": "A draft: its changes against main where it branched off.",
    "from_seq": "Main between two revisions: the earlier one's commit_seq (not included).",
    "to_seq": "Main between two revisions: the later one's commit_seq (included).",
}


@router.get("/graphs/{graph_id}/diff/summary", response_model=ChangeSummaryResponse)
async def get_change_summary(
    ws_id: str, graph_id: str,
    branch_id: Optional[str] = Query(None, alias="branchId", description=_ORIGIN_DOC["branch_id"]),
    from_seq: Optional[int] = Query(None, alias="fromSeq", ge=0, description=_ORIGIN_DOC["from_seq"]),
    to_seq: Optional[int] = Query(None, alias="toSeq", ge=1, description=_ORIGIN_DOC["to_seq"]),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """What a draft changes, or what changed on main between two revisions — one revision is
    ``fromSeq=K-1&toSeq=K`` — counted by kind (entities, relationships, structure), status and
    type. Read from the same index ``/diff/entries`` pages through, so the two agree. Past
    ``GRAPHVER_CHANGE_LIST_MAX`` changes it is counted and not listed (``tooLarge``); a window
    that large is counted from what its revisions recorded (``approximate`` over several)."""
    origin = _change_origin(branch_id, from_seq, to_seq)
    cset = await _live_containment_types(session, ws_id, _meta.get("data_source_id"))
    with _domain_errors():
        summary = await svc.change_summary(graph_id=graph_id, origin=origin,
                                           containment_edge_types=cset, viewer=viewer)
    window = summary.get("window") or {}
    people = set(window.get("contributors") or ())
    people |= {end["actor"] for end in (window.get("from"), window.get("to")) if end and end.get("actor")}
    resolved = await resolve_user_ids(session, people) if people else {}
    return {**summary, "userNames": {uid: disp for uid, (disp, _email) in resolved.items() if disp}}


@router.get("/graphs/{graph_id}/diff/entries", response_model=ChangeEntriesResponse)
async def get_change_entries(
    ws_id: str, graph_id: str,
    branch_id: Optional[str] = Query(None, alias="branchId", description=_ORIGIN_DOC["branch_id"]),
    from_seq: Optional[int] = Query(None, alias="fromSeq", ge=0, description=_ORIGIN_DOC["from_seq"]),
    to_seq: Optional[int] = Query(None, alias="toSeq", ge=1, description=_ORIGIN_DOC["to_seq"]),
    kind: Optional[_ChangeKind] = Query(None, description="node, edge (a relationship) or "
                                        "structure (a containment link)"),
    status: Optional[str] = Query(None, description="added, modified, removed; comma-separated"),
    entity_type: Optional[str] = Query(None, alias="type", max_length=256),
    q: Optional[str] = Query(None, max_length=200, description="Text in a name, qualified name, "
                             "urn, type or id; any case"),
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    cursor: Optional[str] = Query(None, max_length=200, description="A draft too large to hold: "
                                  "where the page before stopped (its ``cursor``)"),
    summary: bool = Query(False, description="Each row also says what it changed (at most 200 rows a page)"),
    paths: bool = Query(False, description="Each row also says where it sits: its containers, top down"),
    under: Optional[str] = Query(None, max_length=600, description="Only the changes beneath this "
                                 "container, at any depth, in the Changes tree's order: an entity "
                                 "id, an urn or gv:<id>. Not for a list too large to hold (409)"),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """A page of a change list, in a fixed order: entities, then relationships, then
    structure; by type, then name. ``offset`` counts into the filtered list, which holds still
    for its key (a draft's head, or two revisions), so paging neither skips nor repeats. No
    payloads: open one row with ``/diff/entries/{entityId}``. ``summary=true``: each row also
    says what it changed — counts and its first few fields, before and after (``fields``).

    A draft past ``GRAPHVER_CHANGE_LIST_MAX`` changes is listed in the order its changes are kept
    (``order: "saved"``): each page says where the next begins (``cursor``), and may hold fewer
    rows than asked for, or none, while ``hasMore``. ``total`` is the number its filter keeps, or
    null when it narrows by text."""
    origin = _change_origin(branch_id, from_seq, to_seq)
    statuses = _change_statuses(status)
    cset = await _live_containment_types(session, ws_id, _meta.get("data_source_id"))
    with _domain_errors():
        try:
            return await svc.change_entries(
                graph_id=graph_id, origin=origin, containment_edge_types=cset, viewer=viewer,
                kind=kind, statuses=statuses, type_=entity_type, q=q, offset=offset,
                limit=min(limit, _SUMMARY_PAGE_MAX) if summary or paths else limit, summary=summary, paths=paths,
                cursor=cursor, under=under)
        except ChangeListTooLarge as exc:     # ``under`` on a list too large to hold
            raise HTTPException(status_code=409, detail={"type": "too_large_to_list", **exc.too_large})


# A page of change rows that each say what they changed reads both sides of every row: at most this many.
_SUMMARY_PAGE_MAX = 200

# Two change-list exports at once per process: each holds a read of the index and, property by
# property, a page of values at a time while it streams.
_CHANGE_EXPORTS = Bulkhead("change list exports", 2, wait_seconds=10.0, retry_after_seconds=30)


@router.get("/graphs/{graph_id}/diff/export.csv", response_class=StreamingResponse)
async def export_change_list(
    ws_id: str, graph_id: str,
    branch_id: Optional[str] = Query(None, alias="branchId", description=_ORIGIN_DOC["branch_id"]),
    from_seq: Optional[int] = Query(None, alias="fromSeq", ge=0, description=_ORIGIN_DOC["from_seq"]),
    to_seq: Optional[int] = Query(None, alias="toSeq", ge=1, description=_ORIGIN_DOC["to_seq"]),
    kind: Optional[_ChangeKind] = Query(None),
    status: Optional[str] = Query(None, description="added, modified, removed; comma-separated"),
    entity_type: Optional[str] = Query(None, alias="type", max_length=256),
    q: Optional[str] = Query(None, max_length=200),
    detail: Literal["changes", "properties"] = Query(
        "changes", description="One row per change, or one per changed field and property"),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """A change list as CSV — the same origin, filters and order as ``/diff/entries`` — streamed
    a page of 1,000 changes at a time, so 100,000 changes export as they are read. ``detail=
    properties`` writes one row per changed field and property, named as the app names them.
    Cells are defused against spreadsheet formulas. Past ``GRAPHVER_CHANGE_LIST_MAX`` changes a
    draft's list comes in the order its changes are kept; main's between two revisions is counted,
    not listed: 409 ``too_large_to_list``."""
    from backend.app.services.versioning import change_csv

    origin = _change_origin(branch_id, from_seq, to_seq)
    statuses = _change_statuses(status)
    if _CHANGE_EXPORTS.full:
        raise Busy(_CHANGE_EXPORTS.kind, _CHANGE_EXPORTS.retry_after_seconds)
    cset = await _live_containment_types(session, ws_id, _meta.get("data_source_id"))
    rows = svc.change_export_rows(graph_id=graph_id, origin=origin, containment_edge_types=cset,
                                  viewer=viewer, kind=kind, statuses=statuses, type_=entity_type,
                                  q=q, detail=detail)
    # The first page is read before a byte is sent, so a refusal is an answer, not a cut file.
    with _domain_errors():
        try:
            first = await rows.__anext__()
        except StopAsyncIteration:
            first = []
        except ChangeListTooLarge as exc:
            raise HTTPException(status_code=409, detail={"type": "too_large_to_list", **exc.too_large})

    def _csv(lines) -> str:
        buf = io.StringIO()
        csv.writer(buf).writerows(lines)
        return buf.getvalue()

    async def _stream():
        async with _CHANGE_EXPORTS.slot():
            columns = change_csv.FIELD_COLUMNS if detail == "properties" else change_csv.CHANGE_COLUMNS
            # A BOM, so a spreadsheet reads the names as UTF-8.
            yield "\ufeff" + _csv([columns]) + _csv(first)
            async for chunk in rows:
                yield _csv(chunk)

    name = change_csv.filename(dataclasses.asdict(origin), detail)
    return StreamingResponse(_stream(), media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/graphs/{graph_id}/diff/entries/{entity_id}", response_model=ChangeEntryResponse)
async def get_change_entry(
    ws_id: str, graph_id: str, entity_id: str,
    branch_id: Optional[str] = Query(None, alias="branchId", description=_ORIGIN_DOC["branch_id"]),
    from_seq: Optional[int] = Query(None, alias="fromSeq", ge=0, description=_ORIGIN_DOC["from_seq"]),
    to_seq: Optional[int] = Query(None, alias="toSeq", ge=1, description=_ORIGIN_DOC["to_seq"]),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
):
    """One entity's value before and after, for the same origin as its list — the row a
    person opened."""
    origin = _change_origin(branch_id, from_seq, to_seq)
    with _domain_errors():
        entity_id = await svc.entity_id_named(graph_id=graph_id, branch_id=origin.branch_id, name=entity_id)
        return await svc.change_entry(graph_id=graph_id, origin=origin, entity_id=entity_id,
                                      viewer=viewer)


@router.get("/graphs/{graph_id}/diff/index", response_model=ChangeIndexResponse)
async def get_change_index(
    ws_id: str, graph_id: str,
    branch_id: Optional[str] = Query(None, alias="branchId", description=_ORIGIN_DOC["branch_id"]),
    from_seq: Optional[int] = Query(None, alias="fromSeq", ge=0, description=_ORIGIN_DOC["from_seq"]),
    to_seq: Optional[int] = Query(None, alias="toSeq", ge=1, description=_ORIGIN_DOC["to_seq"]),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Every change of an origin as a short array, without names or payloads — what the canvas
    marks entities by and finds a draft's new entities and their parents from: about 70 bytes a
    change, where the full diff was a kilobyte or more. ``truncated`` past
    ``GRAPHVER_CHANGE_LIST_MAX``, with no entries."""
    origin = _change_origin(branch_id, from_seq, to_seq)
    cset = await _live_containment_types(session, ws_id, _meta.get("data_source_id"))
    with _domain_errors():
        return await svc.change_index_compact(graph_id=graph_id, origin=origin,
                                              containment_edge_types=cset, viewer=viewer)


class ChangeStatusesRequest(_ApiModel):
    branch_id: str = Field(alias="branchId", max_length=200)
    urns: List[str] = Field(max_length=2000, description=(
        "Up to 2,000 nodes, as the canvas names them: a urn, or gv:<entity id> for one with none"))


@router.post("/graphs/{graph_id}/diff/statuses", response_model=ChangeIndexResponse)
async def get_change_statuses(
    ws_id: str, graph_id: str, body: ChangeStatusesRequest,
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """What a draft did to the nodes named, in ``/diff/index``'s entries — for a draft whose
    index is ``truncated`` (past ``GRAPHVER_CHANGE_LIST_MAX``), so the canvas can still mark the
    nodes it has loaded. Costs what the nodes named do, whatever the draft's size; a node the
    draft left as it was has no entry. Always ``truncated``: it lists the nodes named, not the
    draft's changes."""
    cset = await _live_containment_types(session, ws_id, _meta.get("data_source_id"))
    with _domain_errors():
        return await svc.change_statuses(graph_id=graph_id, branch_id=body.branch_id,
                                         urns=body.urns, containment_edge_types=cset, viewer=viewer)


class ChangesInsideResponse(_ApiModel):
    # name -> [added, modified, removed]: a draft's changes beneath that container, at any depth.
    inside: Dict[str, List[int]]
    steppable: bool


@router.post("/graphs/{graph_id}/diff/inside", response_model=ChangesInsideResponse)
async def get_changes_inside(
    ws_id: str, graph_id: str, body: ChangeStatusesRequest,
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """How many of a draft's changes sit beneath each container named — ``[added, modified,
    removed]`` at any depth, as the Changes tree counts them — so a canvas can say what a row it
    has not opened holds. Only containers with any are listed. At any size: a draft past
    ``GRAPHVER_CHANGE_LIST_MAX`` is counted a page at a time, once per version of it.
    ``steppable``: whether ``/diff/entries?under=`` can list them (only for a listed draft).
    503 ``change_list_busy`` while the counts are being made; ask again."""
    cset = await _live_containment_types(session, ws_id, _meta.get("data_source_id"))
    with _domain_errors():
        return await svc.changes_inside(graph_id=graph_id, branch_id=body.branch_id,
                                        names=body.urns, containment_edge_types=cset, viewer=viewer)


@router.get("/graphs/{graph_id}/history/months", response_model=HistoryMonthsResponse)
async def get_history_months(
    ws_id: str, graph_id: str,
    tz: str = Query("UTC", max_length=64, description="An IANA time zone, e.g. Europe/Berlin: "
                    "the days and months revisions are counted in"),
    originating_view_id: Optional[str] = Query(None, alias="originatingViewId",
                                               description="Count what this view's history lists"),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
):
    """Main's revisions by month and day in the reader's time zone: how many, the first and last
    of each. A month's ``lastSeq`` is the graph as it was at that month's end."""
    with _domain_errors():
        return await svc.history_months(graph_id=graph_id, tz=tz,
                                        originating_view_id=originating_view_id)


@router.get("/graphs/{graph_id}/revisions/{seq}", response_model=RevisionResponse)
async def get_revision(
    ws_id: str, graph_id: str, seq: int = Path(..., ge=0),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Revision ``seq`` of ``main`` — its commit — and what opening the graph as it was then
    takes: how many entities main changed since (counted no further than past
    ``GRAPHVER_REVISION_REWIND_MAX``) and whether the canvas can read it (``openable``; ``reason``
    ``too_far`` or ``fork`` when not). The count is kept per revision and head. **404** for a seq
    that isn't a revision of ``main``."""
    with _domain_errors():
        try:
            plan = await svc.revision_read_plan(graph_id, seq)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        commits, _more = await svc.commit_log_page(graph_id=graph_id, limit=1, before=seq + 1,
                                                   viewer=viewer)
    if not commits or commits[0]["commit_seq"] != seq:
        raise HTTPException(status_code=404, detail=f"no revision {seq} on this graph's main")
    reason = "fork" if plan["fork"] else "too_far" if plan["too_far"] else None
    payload = {"commit": commits[0], "head_seq": plan["head"], "changed_since": plan["changed"],
               "limit": vconfig.REVISION_REWIND_MAX, "openable": reason is None, "reason": reason}
    await _attach_user_names(session, commits, wrapper=payload)
    return payload


@router.get("/graphs/{graph_id}/graph/neighbors", response_model=GraphReadResponse)
async def graph_neighbors(
    ws_id: str, graph_id: str,
    urn: str = Query(..., description="seed node urn"),
    branch_id: Optional[str] = Query(None, alias="branchId"),
    as_of_seq: Optional[int] = Query(None, ge=0, alias="asOfSeq"),
    depth: int = Query(1, ge=1, le=20),
    direction: str = Query("both", pattern="^(out|in|both)$"),
    edge_types: Optional[str] = Query(None, alias="edgeTypes", description="comma-separated"),
    limit: int = Query(500, ge=1, le=5000),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
    read_factory=Depends(get_falkor_read_factory),
):
    """Bounded neighborhood of a node — FalkorDB-first only for `main`@head (when the
    projection is caught up); drafts and as-of reads are served from Postgres. Every
    response carries the freshness watermark."""
    if branch_id:
        await _assert_draft_visible(svc, graph_id, branch_id, viewer)
    ets = [e for e in edge_types.split(",") if e] if edge_types else None
    return await _serve_neighbors(
        svc, read_factory, graph_id, urn=urn, depth=depth,
        direction=direction, edge_types=ets, limit=limit,
        branch_id=branch_id, as_of_seq=as_of_seq, fork=bool(_meta.get("fork_parent_graph_id")),
    )


async def _serve_neighbors(svc, read_factory, graph_id, *, urn, depth, direction,
                           edge_types, limit, branch_id=None, as_of_seq=None, fork=False):
    wm = await svc.projection_watermark(graph_id)
    wm_out = {"committed": wm["committed"], "projected": wm["projected"], "fresh": wm["fresh"],
              "served": wm["served"]}
    # FalkorDB projection is main@head only; drafts / as-of reads must use Postgres, and so does a
    # fork, which has no projection of its own (it reads through its parent's, with its changes).
    is_head_main = as_of_seq is None and not fork and (
        branch_id is None or branch_id == await svc.main_branch_id(graph_id))
    # The key serves main at the version it holds (serving_seq): the head, or the version it last
    # published while it catches up or rebuilds. At 0 it holds nothing to read.
    can_falkor = bool(
        is_head_main and read_factory is not None and wm["falkor_graph_name"] and wm["served"]
    )
    if can_falkor:
        await acquire_lease(graph_id)            # pin so an eviction sweep can't drop it mid-read
        try:
            # Factory contract is (name, provider_id=None); registry-backed factories
            # resolve the provider row asynchronously.
            graph = read_factory(wm["falkor_graph_name"], wm.get("falkor_provider"))
            if inspect.isawaitable(graph):
                graph = await graph
            result = await _falkor_neighbors(
                graph, urn=urn, depth=depth,
                direction=direction, edge_types=edge_types, limit=limit,
            )
            return {"source": "falkordb", "watermark": wm_out, **result}
        except Exception as exc:
            logger.warning("FalkorDB neighbors read failed for %s, PG fallback: %s", graph_id, exc)
        finally:
            await release_lease(graph_id)
    result = await svc.neighbors_from_state(
        graph_id=graph_id, urn=urn, branch_id=branch_id, as_of_seq=as_of_seq,
        depth=depth, direction=direction, edge_types=edge_types, limit=limit,
    )
    return {"source": "postgres", "watermark": wm_out, **result}


async def _falkor_neighbors(graph, *, urn, depth, direction, edge_types, limit):
    """Bounded neighborhood from the FalkorDB projection (validated against a real
    FalkorDB in the P6 integration tests)."""
    from backend.app.providers.falkordb_provider import _edge_from_row, _node_from_props
    d = int(depth)
    # Both statements below are pure MATCH/RETURN, so they go as GRAPH.RO_QUERY:
    # a master running with ``min-replicas-to-write`` refuses every write-flagged
    # command while it is short of in-sync replicas, and GRAPH.QUERY is
    # write-flagged whatever the Cypher says. It is the same node either way —
    # no GRAPH.* command is in redis-py's read table, so nothing is routed to a
    # replica. A client without ``ro_query`` (a test fake) behaves as before.
    read = getattr(graph, "ro_query", None) or graph.query
    pat = {"out": f"(s)-[r*1..{d}]->(n)", "in": f"(s)<-[r*1..{d}]-(n)"}.get(direction, f"(s)-[r*1..{d}]-(n)")
    params = {"urn": urn, "limit": int(limit)}
    where = ""
    if edge_types:
        where = "WHERE ALL(rel IN r WHERE type(rel) IN $ets) "
        params["ets"] = list(edge_types)
    cypher = (
        f"MATCH (s {{urn:$urn}}) OPTIONAL MATCH {pat} {where}"
        f"WITH s, collect(DISTINCT n) AS ns "          # collect() drops nulls
        f"UNWIND ([s] + ns) AS x RETURN DISTINCT x LIMIT $limit"
    )
    res = await asyncio.wait_for(read(cypher, params=params), timeout=10.0)
    nodes, node_urns = [], set()
    for row in (getattr(res, "result_set", None) or []):
        props = dict(row[0].properties)
        # entityType lives on the FalkorDB LABEL, not as a property (the projector and
        # save_custom_graph both write it label-only). Recover it from the label exactly as
        # _extract_node_from_result does, else it collapses to "unknown" and the frontend can
        # neither resolve the type nor apply containment rules.
        labels = getattr(row[0], "labels", None) or []
        gn = _node_from_props(props, labels[0] if labels else None)
        if gn is not None:
            nodes.append(gn.model_dump(by_alias=True))
            if props.get("urn"):
                node_urns.add(props["urn"])
    edges = []
    if node_urns:
        er = await asyncio.wait_for(read(
            "MATCH (a)-[r]->(b) WHERE a.urn IN $urns AND b.urn IN $urns "
            "RETURN a.urn, b.urn, type(r), r", params={"urns": list(node_urns)}), timeout=10.0)
        for row in (getattr(er, "result_set", None) or []):
            edges.append(_edge_from_row(row[0], row[1], row[2], dict(row[3].properties)).model_dump(by_alias=True))
    return {"nodes": nodes, "edges": edges}


class BulkIngestResponse(_ApiModel):
    commit_id: Optional[str] = None
    commit_seq: Optional[int] = None
    ingested: int = 0
    nodes: int = 0
    edges: int = 0
    rejected: List[dict] = []
    idempotent_replay: bool = False


class SyncResponse(_ApiModel):
    commit_id: Optional[str] = None
    commit_seq: Optional[int] = None
    applied: int = 0
    rejected: List[dict] = []
    idempotent_replay: bool = False
    overrides: List[str] = []


@router.post("/graphs/{graph_id}/bulk-ingest", response_model=BulkIngestResponse)
async def bulk_ingest(
    ws_id: str, graph_id: str,
    request: Request,
    background: BackgroundTasks,
    idempotency_key: Optional[str] = Query(None, alias="idempotencyKey"),
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    claims: PermissionClaims = Depends(get_permission_claims),
    _meta: dict = Depends(graph_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Day-0 / large-delta import: POST an ndjson body (one node/edge per line) →
    one ``import`` commit. Invalid lines are reported, not fatal. Idempotent on
    ``idempotencyKey``. New entities take ids as an import mints them: a ``urn:uuid`` the row
    brings, else one derived from its urn or its own id. (Raw body streams; the object-store upload-URL flow for
    very large loads plugs in here.) It writes main, so it needs publish: a key, its owner's; in the
    Playground, the graph's maker loads it without."""
    try:
        require_publish_for_main(claims, ws_id)
    except PublishRequired:
        if not await _playground_maker(session, ws_id, _meta.get("data_source_id"), user.id, claims):
            raise
    rows: List[dict] = []
    content = await request.body()
    for line in content.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            rows.append({"kind": "__malformed__"})        # rejected by the service
    with _domain_errors():
        report = await svc.bulk_ingest(
            graph_id=graph_id, rows=rows, actor=user.id, idempotency_key=idempotency_key,
            standard_ids=True,
        )
    if report.get("commit_id"):
        background.add_task(nudge_projection, graph_id)
    return report


@router.post("/graphs/{graph_id}/sync", response_model=SyncResponse)
async def sync_ingest(
    ws_id: str, graph_id: str,
    request: Request,
    background: BackgroundTasks,
    idempotency_key: Optional[str] = Query(None, alias="idempotencyKey"),
    strategy: str = Query("merge", pattern="^(merge|external_wins)$"),
    source: str = Query("external"),
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    _publisher: User = Depends(require_publish_or_maker),
    overrides: SyncOverrides = Depends(sync_override_gate),
    _meta: dict = Depends(graph_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Re-sync an authoritative external snapshot (ndjson, one node/edge per line) into
    ``main`` as a single ``sync`` commit via 3-way merge: user edits to untouched fields
    survive; a field both sides changed conflicts (409) under ``strategy=merge`` or takes
    the external value under ``strategy=external_wins``. A node the snapshot drops cascades
    to its containment subtree (ontology-driven). Idempotent on ``idempotencyKey``. 409
    ``curation_at_risk`` / ``mass_delete_blocked`` unless a workspace admin passes ``force`` /
    ``allowMassDelete``. It advances main, so it needs publish: an API key, its owner's
    (``require_publish``), or in the Playground the graph's maker (``require_publish_or_maker``);
    no key passes the overrides, which need a workspace admin."""
    rows: List[dict] = []
    content = await request.body()
    for line in content.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            rows.append({"kind": "__malformed__"})        # rejected by the service
    cset = await _live_containment_types(session, ws_id, _meta.get("data_source_id"))
    with _domain_errors():
        report = await svc.sync_ingest(
            graph_id=graph_id, rows=rows, actor=user.id, source=source,
            idempotency_key=idempotency_key, strategy=strategy, containment_edge_types=cset,
            allow_curation_risk=overrides.force, allow_mass_delete=overrides.allow_mass_delete,
            standard_ids=True,
        )
    if report.get("commit_id"):
        background.add_task(nudge_projection, graph_id)
    return report


# --------------------------------------------------------------------------- #
# Bulk import / export (per data source / view) — plan Phases 1, 6, 7          #
# Backend-driven + automation-friendly: the same endpoints power the UI and a  #
# scripted client. Independent of the aggregation/ingestion worker.            #
# --------------------------------------------------------------------------- #


async def _resolve_export_view_scope(workspace_id, data_source_id, view_id, branch_id=None):
    """Resolve a view's ENTITY SET for a **view-scoped export**, from the authoritative source:
    the view's stored ``config`` reference-layout ``assignments`` map (canonical, up-converted from
    legacy per-layer ``entityAssignments`` by ``parse_reference_layout``) — the explicit
    physical-entity → logical-layer placements. A Context View places a top-level entity into a
    layer with ``inheritsChildren`` so the whole subtree belongs to the view — so the scope is the
    assigned URNs + their containment descendants (expanded in the worker, which has the graph).
    Returns a scope dict, or ``None`` (fail-open → whole data source) when the view has no explicit
    assignments (or is missing/malformed). Runs in the worker's background context, so it opens its
    own management-DB session."""
    if not (workspace_id and view_id):
        return None
    try:
        return await _view_export_scope(workspace_id, data_source_id, view_id, branch_id)
    except Exception:
        logger.exception("view-scope resolution failed for export (view=%s)", view_id)
        return None


async def _view_export_scope(workspace_id, data_source_id, view_id, branch_id=None):
    """:func:`_resolve_export_view_scope`'s work, raising on failure instead of failing open."""
    from backend.app.db.engine import get_async_session
    from backend.app.db.models import ViewORM
    from backend.app.db.repositories.view_repo import effective_view_config
    async with get_async_session() as session:
        view = await session.get(ViewORM, view_id)
        if view is None:
            return None
        # Branch-effective export scope: a draft export scopes to the draft's
        # own layer assignments (base ⊕ overlay); no branch/overlay → base. A view
        # made from a query places its members too, kept in a table of their own.
        from backend.app.db.repositories import view_members_repo

        config = await view_members_repo.with_members(
            session, view.id, await effective_view_config(session, view, branch_id))
        cont = await _live_containment_types(session, workspace_id, data_source_id)
    return export_scope_of(config, cont)


def export_scope_of(config, containment_types: List[str]) -> Optional[Dict[str, Any]]:
    """The export scope a view's design gives — its stored ``config``, or a sealed version's
    definition (a view package's data follows the version it holds): the placed URNs, those whose
    containment descendants come too, and the containment types to follow. ``None`` when it places
    nothing. Pure (walks the whole design: a caller on the event loop runs it in a thread)."""
    from backend.app.services.layout_config import parse_reference_layout
    layout = parse_reference_layout(config)
    # An assignment with a ``layerId`` is a real placement; ``logicalNodeId``-only ones are UI
    # pseudo-nodes, not graph entities (harmlessly skipped — they won't match a node urn).
    assigned = [u for u, a in layout.assignments.items() if a.get("layerId")]
    inherit = [u for u, a in layout.assignments.items() if a.get("inheritsChildren", True)]
    if not assigned:
        return None             # nothing explicitly scoped → a view export takes the whole DS
    return {"assigned_urns": assigned, "inherit_urns": inherit, "containment_types": containment_types}


async def _resolve_ontology_types(workspace_id, data_source_id):
    """The CURRENT ontology's valid node + edge types for the **per-row import gate** — read live
    from the management DB, never a stored snapshot. Returns ``{node_types, edge_types}``, or
    ``None`` when the ontology defines no types (no gate). A read that fails raises, so the import
    waits it out and a template goes without it (``ImportExportService.run_import``,
    ``contract_context``): it reads the assigned ontology itself and merges it as
    ``LocalOntologyService.resolve`` does, which takes a failed read for "none assigned". Runs in
    the worker's background context, so it opens its own session."""
    from backend.app.db.engine import get_async_session
    from backend.app.ontology.adapters.sqlalchemy_repo import SQLAlchemyOntologyRepository
    from backend.app.ontology.resolver import resolve_ontology
    assigned = None
    if workspace_id:
        async with get_async_session() as session:
            assigned = await SQLAlchemyOntologyRepository(session).get_for_data_source(
                workspace_id, data_source_id)
    return import_contract_of(resolve_ontology(system_default=None, assigned=assigned))


def import_contract_of(resolved) -> Optional[dict]:
    """A resolved ontology as the import reads it: ``{node_types, edge_types, ...}``, or ``None``
    when it defines no types. The graph's import gate and template, and a Playground model's
    template, all read it this way."""
    from backend.app.services.view_placement import ContainmentTypes, containment_from_ontology
    node_types = list(getattr(resolved, "entity_type_definitions", {}) or {})
    edge_types = list(getattr(resolved, "relationship_type_definitions", {}) or {})
    edge_types += list(getattr(resolved, "containment_edge_types", []) or [])
    edge_types += list(getattr(resolved, "lineage_edge_types", []) or [])
    if not node_types and not edge_types:
        return None
    # The fields each type matches imports by, and those it keeps unique (a team's own keys).
    defs = getattr(resolved, "entity_type_definitions", {}) or {}
    flagged = lambda flag: {t: [f.id for f in getattr(d, "fields", []) or [] if getattr(f, flag, False)]
                            for t, d in defs.items()}
    # And, for the import template and the record schema (import_export/contract.py), every
    # field of each type and the types each relationship may join (none: any).
    fields = {t: [{"id": f.id, "name": getattr(f, "name", None) or f.id,
                   "type": getattr(f, "type", None), "required": bool(getattr(f, "required", False)),
                   "key": bool(getattr(f, "reconciliation_key", False)),
                   "unique": bool(getattr(f, "unique", False))}
                  for f in getattr(d, "fields", []) or []]
              for t, d in defs.items()}
    rels = getattr(resolved, "relationship_type_definitions", {}) or {}
    edge_ends = {t: {"source": list(getattr(d, "source_types", None) or []),
                     "target": list(getattr(d, "target_types", None) or [])}
                 for t, d in rels.items()}
    # Every field of each relationship type, typing its edge rows' properties as an entity type's
    # type a node row's. Never a key or unique: an edge is found by its ends and its type, and no
    # publish holds a relationship's value unique.
    edge_fields = {t: [{"id": f.id, "name": getattr(f, "name", None) or f.id,
                        "type": getattr(f, "type", None), "required": bool(getattr(f, "required", False))}
                       for f in getattr(d, "fields", []) or []]
                   for t, d in rels.items()}
    return {"node_types": node_types, "edge_types": edge_types,
            # What a row's _op=delete takes with it: the node's containment subtree; and where a
            # containment row places its child, by each type's direction.
            "containment": ContainmentTypes(getattr(resolved, "containment_edge_types", []) or [],
                                            containment_from_ontology(resolved)),
            "keys": {t: fs for t, fs in flagged("reconciliation_key").items() if fs},
            "unique": {t: fs for t, fs in flagged("unique").items() if fs},
            "fields": {t: fs for t, fs in fields.items() if fs}, "edge_ends": edge_ends,
            "edge_fields": {t: fs for t, fs in edge_fields.items() if fs}}


async def _resolve_node_identity_for_import(workspace_id, data_source_id):
    """The data source's resolved node-identity mapping for an import's writes (see
    :func:`_node_identity_for_meta`); ``None`` when it defines none. Runs in the worker's background
    context, so it opens its own session. A mapping that can't be read raises, never reads as none:
    an import that matched by urn alone because its identifier property was unknown would create
    the nodes it should have found."""
    from backend.app.db.engine import get_async_session
    try:
        async with get_async_session() as session:
            return await _node_identity_for_meta(session, {"data_source_id": data_source_id})
    except Exception:
        logger.exception("node-identity resolution failed for an import (ds=%s)", data_source_id)
        raise


async def _write_view_import_assignments(ws, ds, view_id, branch_id, created_nodes, batch_edges,
                                         replace: bool = False):
    """Layout-writer hook (injected into ImportExportService): after a view-scoped import creates new
    top-level entities, add canonical ``assignments`` entries (``assignedBy: 'import'``) to the
    **draft's** copy of the view's reference-layout (its overlay, made from Published when it has
    none) so a **curated** view renders them in the draft at once, and publishing promotes them with
    the draft's other layout edits — never to Published before review. Reads the view as the draft
    has it, merges ONLY the new roots (never overwriting an existing urn's entry, preserving every
    other layout key), and writes via ``view_repo.update_overlay_layout`` in one update. Does NOT touch
    ``entityScope`` (sticky-scope). In an 'all' (open) view, an Add-more import pins only a root the
    view doesn't already show by its stamp or a layer's rule; a ``replace`` import pins every root,
    since a view's pins are the scope its next Replace deletes in (and its export takes). Runs in the
    worker's background context, so it opens its own management-DB session.
    Returns ``{added: N}``; the service isolates any error onto the job summary."""
    from backend.app.db.engine import get_async_session
    from backend.app.db.models import ViewORM
    from backend.app.db.repositories import view_repo
    from backend.app.services.versioning.import_export.import_worker import (
        compute_import_root_assignments, contract_import_root_assignments)
    from backend.app.services.view_placement import PlacementSpec, contract_enabled
    from backend.common.models.management import ViewLayoutUpdateRequest

    async with get_async_session() as session:
        view = await session.get(ViewORM, view_id)
        if view is None:
            return {"added": 0}
        config = await view_repo.effective_view_config(session, view, branch_id)
        raw = (config.get("layout") or {}).get("referenceLayout")
        if not isinstance(raw, dict):
            raw = config.get("referenceLayout")        # legacy top-level spelling
        if not isinstance(raw, dict) or not raw.get("layers"):
            return {"added": 0}                          # no layers → nowhere to place the roots
        existing = raw.get("assignments") if isinstance(raw.get("assignments"), dict) else {}
        if await contract_enabled(session):
            new_entries = contract_import_root_assignments(
                created_nodes, batch_edges, PlacementSpec.from_config(config),
                await _live_containment_map(session, ws, ds), raw.get("layers"), existing)
        else:
            cont = await _live_containment_types(session, ws, ds)
            new_entries = compute_import_root_assignments(
                created_nodes, batch_edges, cont, raw.get("layers"), existing,
                spec=None if replace else PlacementSpec.from_config(config))
        if not new_entries:
            return {"added": 0}
        merged = {**existing, **new_entries}
        # Rewrite the whole referenceLayout (update_view_layout replaces it wholesale) — preserve its
        # layers + every other key (displayRules, …), only extending the assignments map.
        new_ref = {**raw, "layers": raw.get("layers"), "assignments": merged}
        await view_repo.update_overlay_layout(
            session, view_id, branch_id, ViewLayoutUpdateRequest(reference_layout=new_ref))
    return {"added": len(new_entries)}


def _callers_key(user: User, key: Optional[str]) -> Optional[str]:
    """An ``idempotencyKey`` as stored: its sender's, so two callers who choose the same key never
    share a job, and one never learns of the other's."""
    return f"{user.id}:{key}" if key else None


async def _job_for_key(ie, graph_id: str, key: Optional[str], job_type: str) -> Optional[dict]:
    """The job this caller's key already started on the graph, or ``None``. A key that started the
    other kind of job names a different request: 409."""
    job = await ie.find_job(graph_id=graph_id, idempotency_key=key) if key else None
    if job is not None and job.get("jobType") != job_type:
        raise HTTPException(status_code=409, detail={
            "type": "idempotency_key_reused",
            "message": "This idempotencyKey started another kind of job on this graph. Send a new one."})
    return job


def _never_started(job: dict) -> bool:
    """Created, but never queued: the request that created it failed before it could start it."""
    return job.get("status") == "pending" and job.get("phase") is None


def _never_arrived(job: dict) -> bool:
    """An import whose file never arrived (its request broke off, or the reaper failed it)."""
    return (job.get("status") == "failed" and job.get("phase") is None
            and job.get("errorMessage") == vconfig.JOB_NEVER_QUEUED)


async def _check_import_view(session, ws_id: str, view_id: Optional[str], user, claims) -> None:
    """An import that names a view places the entities it creates in that view's layout
    (``_write_view_import_assignments``) — a write to the view. So the view must be one of this
    workspace's, not deleted, and editable by the caller. The name alone used to be enough: the
    worker rewrote the layout of whatever view it was given, on the strength of
    ``datasource:manage`` in the import's own workspace."""
    if not view_id:
        return
    from backend.app.api.v1.endpoints.views import _viewer_context
    from backend.app.auth.dependencies import rbac_flag
    from backend.app.db.models import ViewORM
    from backend.app.services import view_access

    view = await session.get(ViewORM, view_id)
    if view is None or view.deleted_at is not None or view.workspace_id != ws_id:
        raise HTTPException(status_code=404, detail="view not found in workspace")
    if rbac_flag("RBAC_ENFORCE_VIEWS"):
        ctx = await _viewer_context(session, user, claims)
        if not await view_access.can_edit_view(session, ctx, view):
            raise HTTPException(status_code=403, detail="Missing permission: workspace:view:edit")


async def _may_auto_publish(session, claims: PermissionClaims, ws_id: str, meta: dict,
                            branch_id: Optional[str], user_id: str) -> None:
    """An import that publishes itself (``autoPublish``) is held to what its publish will be held
    to, before anything is created or stored: the caller holds publish (an API key: its owner,
    403 ``publish_required``; in the Playground, the graph's maker needs none), and the data
    source's policy lets them merge their own changes (409 ``review_required``). It opens a draft of
    its own, so it publishes nobody else's: 422 with ``branchId``. The publish job checks again when
    it runs."""
    if branch_id:
        raise HTTPException(status_code=422, detail={
            "type": "auto_publish_needs_own_draft",
            "message": "An import that publishes itself opens a draft of its own: leave out branchId, "
                       "or leave out autoPublish and publish that draft yourself."})
    try:
        require_publish_for_main(claims, ws_id)
    except PublishRequired:
        if not await _playground_maker(session, ws_id, meta.get("data_source_id"), user_id, claims):
            raise PublishRequired(_AUTO_PUBLISH_NEEDS) from None
    if not (await _drafts_policy_of(session, meta.get("data_source_id"))).self_merge:
        raise ReviewRequired(None)


_AUTO_PUBLISH_NEEDS = ("an import that publishes itself needs publish permission (for an API key, "
                       "its owner's); leave out autoPublish to import into a draft for review")


_AUTO_PUBLISH = Query(False, alias="autoPublish", description=(
    "Publish the import's draft once it has finished, with every row applied or no more refused "
    "than maxRefusedRows allows. The job's ``summary.publish`` says how: queued (``jobId``); then "
    "published (``commitId``, ``revisionId``), unchanged (nothing to commit; ``commitId`` and "
    "``revisionId`` are main's head), or skipped (``reason``; the draft waits for review). Needs "
    "publish (for an API key, its owner's) and a data source whose policy lets you merge your own "
    "changes. The import opens a draft of its own, so not with ``branchId``."))


class CreateImportResponse(_ApiModel):
    jobId: str
    branchId: str
    sourceUri: str
    status: str


_IDENTIFIER = Query(None, description=(
    "What the file's rows find their entities by: entity_id (an entity id of the graph, else the "
    "urn, the identifier property, a field its type matches imports by, then a unique "
    "qualifiedName), urn (an entity id, else the urn only), prop.<name> (an entity id, else the "
    "value of the property <name>, such as prop.external_id; an edge's ends by source.<name> and "
    "target.<name>) or prop.<name>,urn (the property, then the urn: a row or an edge end without "
    "it, or whose value no node holds yet, by its urn, and a node found so takes the value). Left "
    "out, the graph's default applies (GET …/import-settings). An entity's id never changes, "
    "whichever it is"))


_ALLOW_MASS_DELETE = Query(False, alias="allowMassDelete", description=(
    "A replace: delete what the file leaves out even past the replace guard, which refuses a "
    "replace that would delete most of a scope and create most of it again (a file whose rows name "
    "their entities by another key; what it creates counts the rows it refused that matched "
    "nothing, summary.replaceGuard.refusedUnmatched), and read the whole file even when its first "
    "node rows find almost nothing, past the early stop (identifier_matched_nothing)"))


_MAX_REFUSED_ROWS = Query(None, alias="maxRefusedRows", max_length=16, description=(
    "How many of the file's rows may be refused before the import holds: 0 (none: the default, "
    "unless the graph's import settings say otherwise), a count such as 100, a share "
    "of the file's rows such as 0.5%, or -1 (any). Past it, a replace deletes nothing and fails "
    "(rows_refused), and autoPublish leaves the draft for review. Within it, the import goes on "
    "without them, and a replace keeps what a refused row still names (a refused delete row, only "
    "what it matched). Every import reports its refused rows, with why, in summary.refused"))


_REPLACE_SCOPE = Query(None, alias="replaceScope", pattern="^(all|keyed)$", description=(
    "A replace: what it may delete. all (the default): anything in its scope the file leaves out. "
    "keyed: by identifier=prop.<name> (or prop.<name>,urn), only the nodes that hold that property, "
    "and the edges between two of them, that the file leaves out — a node made in the app or by "
    "another source, which never had the property, is left alone, with its edges, but for an edge "
    "to a node the replace deletes, which goes with that node (summary.edgesCascaded). By the urn "
    "or an entity id every node holds its key, so keyed is all"))


_RECONCILE_MODE = Query("upsert", alias="reconcileMode", pattern="^(upsert|replace)$", description=(
    "upsert (the default) writes what the file names. replace also deletes what it leaves out of "
    "its scope (the graph, or viewId's view; with replaceScope=keyed, only what holds the "
    "property), held by the replace guard"))


def _with_replace_scope(settings: dict, requested: Optional[str]) -> dict:
    """The job's settings, with what its replace may delete (``replaceScope``) when it is keyed."""
    return {**settings, "replaceScope": "keyed"} if requested == "keyed" else settings


def _with_refused_budget(settings: dict, requested: Optional[str]) -> dict:
    """The job's settings, with how many refused rows it allows (``maxRefusedRows``): the request's,
    checked (422, saying what it may be), else its graph's (:func:`_import_settings_for`). A job
    keeps it, resumed or not."""
    from backend.app.services.versioning.import_export.import_worker import refused_budget
    if not isinstance(requested, str):    # called directly, an unsent parameter is its Query
        return settings
    try:
        return {**settings, "maxRefusedRows": refused_budget(requested)}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail={"type": "invalid_max_refused_rows",
                                                     "message": str(exc)})


async def _identity_property_of(session: AsyncSession, row) -> Optional[str]:
    """The property data source ``row`` identifies its nodes by, kept equal to the urn
    (``node_identity.identity_property``), as an import's worker reads it: ``prop.<it>`` is matched
    as the urn. None for none."""
    from backend.app.services.node_identity import identity_property
    if row is None:
        return None
    return identity_property(await _node_identity_for_meta(session, {"data_source_id": row.id}))


async def _import_settings_for(session: AsyncSession, data_source_id: Optional[str],
                               requested: Optional[str], *, fork: bool = False) -> tuple:
    """``(identifier, settings)``: what an import into the data source's graph (``fork``: a fork's)
    runs under, from the settings store (``services.import_settings``). The identifier is the
    request's, checked (422 with the grammar), else the graph's, else its workspace's, else the
    platform's; on a fork, a property default is ``entity_id`` but for its identifier property.
    The settings are what its job keeps: where the identifier came from, the replace guard's switch
    and limits with where each came from, the refused rows it allows, and how many properties its
    graph may match by, and the most rows its file may hold (``maxRows``: the Playground's
    ``maxImportRows`` in the Playground, else ``IMPORT_MAX_ROWS``; 0, no limit). In the Playground,
    every node row must give its identifier (``identityRequired``, ``resolve.resolve_rows``)."""
    from backend.app.db.models import WorkspaceDataSourceORM
    from backend.app.services import fork_sources, import_settings
    from backend.app.services.versioning.import_export import identifier as identifiers
    row = (await session.get(WorkspaceDataSourceORM, data_source_id)
           if data_source_id and session is not None else None)     # a direct caller may hold none
    identity = await _identity_property_of(session, row) if fork else None
    root = await fork_sources.governing_row(session, row) if row is not None else None
    try:
        identifier, settings = await import_settings.for_import(
            row.workspace_id if row is not None else None, data_source_id, requested,
            root_id=root.id if root is not row else None, fork=fork, identity_property=identity)
    except identifiers.IdentifierError as exc:
        raise HTTPException(status_code=422, detail={"type": "invalid_identifier",
                                                     "message": str(exc)})
    limit = await playground_policy.import_row_limit(session, row.workspace_id) if row is not None else None
    required = row is not None and await playground_policy.playground_of(session, row.workspace_id) is not None
    return identifier, {**settings, "maxRows": vconfig.IMPORT_MAX_ROWS if limit is None else limit,
                        **({"identityRequired": True} if required else {})}


@router.post("/graphs/{graph_id}/imports", response_model=CreateImportResponse, status_code=202)
async def create_import(
    ws_id: str, graph_id: str,
    request: Request,
    format: str = Query("ndjson"),
    reconcile_mode: str = _RECONCILE_MODE,
    branch_id: Optional[str] = Query(None, alias="branchId"),
    view_id: Optional[str] = Query(None, alias="viewId"),
    idempotency_key: Optional[str] = Query(None, alias="idempotencyKey", description=(
        "Makes the request safe to send again: the same key, from the same caller, answers "
        "with the job it started")),
    auto_publish: bool = _AUTO_PUBLISH,
    identifier: Optional[str] = _IDENTIFIER,
    allow_mass_delete: bool = _ALLOW_MASS_DELETE,
    max_refused_rows: Optional[str] = _MAX_REFUSED_ROWS,
    replace_scope: Optional[str] = _REPLACE_SCOPE,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    claims: PermissionClaims = Depends(get_permission_claims),
    meta: dict = Depends(graph_in_workspace),
    ie=Depends(get_import_export_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Create a bulk import: open/append the user's working **draft**, stream the uploaded file to
    the object store, and dispatch the worker. The file is the raw request body (ndjson/csv/…);
    params are query args, so a client can drive the whole thing with one authenticated ``curl``.
    Review + publish/PR happen through the existing draft endpoints — the import itself never
    writes to ``main`` — unless ``autoPublish`` asks it to publish its draft once it has finished.
    ``branchId`` stacks onto an existing draft (repeat imports, like manual edits)."""
    from backend.app.services.versioning.import_export.formats import get_adapter
    _refuse_a_form(request)
    digest = _body_digest(request)
    try:
        get_adapter(format)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    identifier, settings = await _import_settings_for(session, meta.get("data_source_id"), identifier,
                                                      fork=bool(meta.get("fork_parent_graph_id")))
    settings = _with_replace_scope(_with_refused_budget(settings, max_refused_rows), replace_scope)
    if session is not None:                                         # a direct caller may hold none
        await playground_policy.assert_graph_maker(session, ws_id, meta.get("data_source_id"), user.id, claims)
    await _check_import_view(session, ws_id, view_id, user, claims)
    if auto_publish:
        await _may_auto_publish(session, claims, ws_id, meta, branch_id, user.id)
    key = _callers_key(user, idempotency_key)
    job = await _job_for_key(ie, graph_id, key, "ingest")
    if job is None:
        try:
            with _domain_errors():
                created = await ie.create_import_job(
                    workspace_id=ws_id, data_source_id=meta.get("data_source_id"), graph_id=graph_id,
                    actor=user.id, import_format=format, provider_id=meta.get("provider_id"),
                    branch_id=branch_id, reconcile_mode=reconcile_mode, scope_view_id=view_id,
                    idempotency_key=key, auto_publish=auto_publish, identifier=identifier,
                    allow_mass_delete=allow_mass_delete is True, import_settings=settings,
                    draft_visibility=(
                        await draft_level(session, meta.get("data_source_id")) if branch_id is None else None))
        except IntegrityError:
            # A request with the same key got there first: answer with its job.
            job = await _job_for_key(ie, graph_id, key, "ingest")
            if job is None:
                raise
        else:
            return await _store_and_start(ie, session, request, created["job_id"], created["branch_id"],
                                          created["source_uri"], format, digest)
    if _never_arrived(job):
        # Its request broke off before storing the file: this one's file is taken, once the job is
        # taken back under the rules a new import meets (the view it places into included).
        await _check_import_view(session, ws_id, job.get("scopeViewId"), user, claims)
        with _domain_errors():
            if await ie.reclaim_import(job["jobId"], actor=user.id, workspace_id=ws_id):
                return await _store_and_start(ie, session, request, job["jobId"], job["branchId"],
                                              job["sourceUri"], format, digest)
        job = await ie.find_job(graph_id=graph_id, idempotency_key=key)     # another request took it back
    # Still storing its file, queued, running or finished: answered as it is.
    return {"jobId": job["jobId"], "branchId": job["branchId"], "sourceUri": job["sourceUri"],
            "status": job["status"]}


async def _store_and_start(ie, session: AsyncSession, request: Request, job_id: str, branch_id: str,
                           source_uri: str, fmt: str, digest: Optional[tuple] = None) -> dict:
    """Store the request's body as import ``job_id``'s file and queue it. A request that breaks off
    first fails the job there and then (:func:`_abandon_unqueued`): its draft takes the next import
    now, and the same key sent again takes the job back. A body past what one import of ``fmt`` can
    be is refused (413) as soon as it passes it, and one that doesn't hash to its ``digest`` (422)
    once it is in: neither is queued.

    The file can take minutes to arrive, so the request's checks end their transaction first (they
    only read): its connection goes back to the pool rather than being held for as long as the
    file takes. And it is one of the ``_IMPORT_BODIES`` this process takes in at once."""
    from backend.app.services.versioning.import_export import uploads
    try:
        if session is not None:          # a direct caller may hold none
            await session.commit()
        async with _IMPORT_BODIES.slot():
            with _upload_errors():
                await ie.store.put_stream(source_uri,
                                          uploads.checked(uploads.within_limit(request.stream(), fmt), digest))
        status = await ie.start_import(job_id)
    except BaseException:
        await _abandon_unqueued(ie, job_id)
        raise
    return {"jobId": job_id, "branchId": branch_id, "sourceUri": source_uri, "status": status}


async def _abandon_unqueued(ie, job_id: str) -> None:
    """Fail an import whose request broke off before it was queued (the client went away, the
    request timed out), so its draft takes the next import now. Shielded, to land while the request
    is cancelled; a failure is only logged, as the reaper fails the job within the hour."""
    try:
        await asyncio.shield(ie.abandon_unqueued(job_id))
    except Exception:  # noqa: BLE001 — the request's own error is the one to raise
        logger.exception("import job %s was left pending", job_id)


# Resumable uploads: a file of up to IMPORT_MAX_BYTES arrives in parts, then becomes an import
# (import_export/uploads.py). The single-request POST /imports above stays for scripts.

#: How many import files — sent whole, or as an upload's parts — this process takes in at once.
#: Each holds little memory (a chunk, or one part on its way to a bucket), but writes to the object
#: store as fast as it arrives, and one sent whole holds its slot for as long as it takes to arrive.
#: A burst of them gets this share, and can't take the store's (or the database's, when it is the
#: store) bandwidth from everything else. One beyond it waits briefly, then is told to retry (429,
#: Retry-After) before any of its body is read.
_IMPORT_BODIES = Bulkhead("import uploads", int(os.getenv("IMPORT_UPLOAD_CONCURRENCY", "8")),
                          wait_seconds=30.0, retry_after_seconds=15)

class CreateUploadRequest(_ApiModel):
    fileName: str = Field(..., max_length=500)
    size: int = Field(..., gt=0)
    format: str = Field("ndjson", max_length=16)
    #: The part size the client will send, when not the server's own (16 MiB).
    partBytes: Optional[int] = None


@contextmanager
def _upload_errors():
    from backend.app.services.versioning.import_export.uploads import UploadError
    try:
        yield
    except UploadError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))


def _upload_view(record: dict, received: List[int]) -> dict:
    from backend.app.services.versioning.import_export import uploads
    return {"uploadId": record["uploadId"], "fileName": record["fileName"], "size": record["size"],
            "format": record["format"], "partBytes": record["partBytes"], "parts": record["parts"],
            "received": received, "jobId": record.get("jobId"),
            "expiresAt": uploads.expires_at(record).isoformat()}


async def _load_upload(ie, ws_id: str, graph_id: str, meta: dict, upload_id: str, user: User) -> dict:
    from backend.app.services.versioning.import_export import uploads
    with _upload_errors():
        return await uploads.load(ie.store, workspace_id=ws_id, data_source_id=meta.get("data_source_id"),
                                  graph_id=graph_id, upload_id=upload_id, owner=user.id)


def _refuse_a_form(request: Request) -> None:
    """A file sent as a form would be read with the form's own lines in it: say how to send it."""
    from backend.app.services.versioning.import_export import uploads
    if uploads.is_form(request.headers.get("content-type")):
        raise HTTPException(status_code=415, detail=uploads.FORM_REFUSED)


def _body_digest(request: Request) -> Optional[tuple]:
    """What the request's ``Content-Digest`` (RFC 9530) says its body hashes to, checked as it
    arrives; one that can't be read or checked is refused before anything is made."""
    from backend.app.services.versioning.import_export import uploads
    with _upload_errors():
        return uploads.content_digest(request.headers.get("content-digest"))


async def _upload_description(request: Request) -> CreateUploadRequest:
    """The JSON body that starts an upload, read no further than a description can be."""
    from fastapi.exceptions import RequestValidationError
    from pydantic import ValidationError

    from backend.app.services.versioning.import_export import uploads
    raw = b""
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > uploads.DESCRIPTION_MAX_BYTES:
            raise HTTPException(status_code=413, detail=uploads.DESCRIPTION_TOO_LARGE)
    try:
        return CreateUploadRequest.model_validate_json(raw)
    except ValidationError as exc:
        raise RequestValidationError([{**e, "loc": ("body", *e["loc"])} for e in exc.errors(include_url=False)])


@router.post("/graphs/{graph_id}/imports/uploads", status_code=201, openapi_extra={"requestBody": {
    "required": True, "content": {
        "application/json": {"schema": CreateUploadRequest.model_json_schema()},
        "application/octet-stream": {"schema": {"type": "string", "format": "binary"}}}}})
async def create_import_upload(
    ws_id: str, graph_id: str, request: Request,
    file_name: Optional[str] = Query(None, alias="fileName", max_length=500,
                                     description="With the file as the body: its name"),
    fmt: str = Query("ndjson", alias="format", max_length=16,
                     description="With the file as the body: its format, as POST …/imports takes it"),
    part_bytes: Optional[int] = Query(None, alias="partBytes",
                                      description="With the file as the body: the size of its parts"),
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    meta: dict = Depends(graph_in_workspace),
    ie=Depends(get_import_export_service),
):
    """Start a resumable upload of a file to import. The body is either:

    * **the upload's description**, as JSON (``{"fileName", "size", "format", "partBytes"}``): how
      the file is to be split, and the parts follow (``PUT …/parts/{n}``, up to the whole file to
      part 0). A client that splits files its own way says its part size (``partBytes``).
    * **the file itself**, sent as anything but JSON (``application/octet-stream``, ``text/csv``…),
      with its Content-Length or streamed without one, and ``fileName``, ``format`` and
      ``partBytes`` as query parameters. It is stored as the upload's parts as it arrives, one chunk
      held at a time, and the answer has every part received. The upload exists once the whole
      body is in: one that breaks off leaves none.

    Either way ``…/complete`` imports it. A file too large for its format is refused (413): one that
    says its size, before any of it is read; a streamed one, as soon as it passes the limit."""
    from backend.app.services.versioning.import_export import uploads
    from backend.app.services.versioning.import_export.formats import get_adapter
    as_file = not uploads.sent_as_json(request.headers.get("content-type"))
    if as_file:
        _refuse_a_form(request)
        digest = _body_digest(request)
        name = file_name or f"upload.{fmt.lower()}"
    else:
        body = await _upload_description(request)
        name, size, fmt, part_bytes = body.fileName, body.size, body.format, body.partBytes
    try:
        get_adapter(fmt)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    where = {"workspace_id": ws_id, "data_source_id": meta.get("data_source_id"), "graph_id": graph_id,
             "owner": user.id, "file_name": name, "fmt": fmt.lower(), "part_bytes": part_bytes}
    with _upload_errors():
        if not as_file:
            return _upload_view(await uploads.create(ie.store, size=size, **where), [])
        declared = request.headers.get("content-length")
        async with _IMPORT_BODIES.slot():
            record = await uploads.create_from_body(
                ie.store, request.stream(), declared=int(declared) if declared and declared.isdigit() else None,
                digest=digest, **where)
    return _upload_view(record, list(range(record["parts"])))


@router.get("/graphs/{graph_id}/imports/uploads/{upload_id}")
async def get_import_upload(
    ws_id: str, graph_id: str, upload_id: str,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    meta: dict = Depends(graph_in_workspace),
    ie=Depends(get_import_export_service),
):
    """Which of the upload's parts arrived whole: what to send again to resume it."""
    from backend.app.services.versioning.import_export import uploads
    record = await _load_upload(ie, ws_id, graph_id, meta, upload_id, user)
    return _upload_view(record, await uploads.received(ie.store, record))


@router.put("/graphs/{graph_id}/imports/uploads/{upload_id}/parts/{part}")
async def put_import_upload_part(
    ws_id: str, graph_id: str, upload_id: str, part: int, request: Request,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    meta: dict = Depends(graph_in_workspace),
    ie=Depends(get_import_export_service),
):
    """One part of the file, the raw request body — or a run of parts from it, up to the whole file
    to part 0, cut into its parts as it arrives (``lastPart`` says how far it went). Sending a part
    again replaces it — until the upload is completed: what is imported is what was there then. A
    body whose Content-Length doesn't end where a part does is refused before any of it is read."""
    from backend.app.services.versioning.import_export import uploads
    _refuse_a_form(request)
    digest = _body_digest(request)
    record = await _load_upload(ie, ws_id, graph_id, meta, upload_id, user)
    if record.get("jobId"):
        raise HTTPException(status_code=409, detail="This upload is complete. Upload the file again to change it.")
    declared = request.headers.get("content-length")
    with _upload_errors():
        async with _IMPORT_BODIES.slot():
            size = await uploads.put_part(ie.store, record, part, request.stream(), digest=digest,
                                          declared=int(declared) if declared and declared.isdigit() else None)
    return {"part": part, "size": size, "lastPart": (part * record["partBytes"] + size - 1) // record["partBytes"]}


@router.post("/graphs/{graph_id}/imports/uploads/{upload_id}/complete", response_model=CreateImportResponse,
             status_code=202)
async def complete_import_upload(
    ws_id: str, graph_id: str, upload_id: str,
    reconcile_mode: str = _RECONCILE_MODE,
    branch_id: Optional[str] = Query(None, alias="branchId"),
    view_id: Optional[str] = Query(None, alias="viewId"),
    auto_publish: bool = _AUTO_PUBLISH,
    identifier: Optional[str] = _IDENTIFIER,
    allow_mass_delete: bool = _ALLOW_MASS_DELETE,
    max_refused_rows: Optional[str] = _MAX_REFUSED_ROWS,
    replace_scope: Optional[str] = _REPLACE_SCOPE,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    claims: PermissionClaims = Depends(get_permission_claims),
    meta: dict = Depends(graph_in_workspace),
    ie=Depends(get_import_export_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Import the uploaded file, once every part is in: as ``POST /imports`` does with a request
    body. An upload is imported once, however often it is completed: asking again — at the same
    time, or after an answer that was lost — answers with that import, and one whose completion
    broke off before it was queued is queued now."""
    from backend.app.services.versioning.import_export import uploads
    identifier, settings = await _import_settings_for(session, meta.get("data_source_id"), identifier,
                                                      fork=bool(meta.get("fork_parent_graph_id")))
    settings = _with_replace_scope(_with_refused_budget(settings, max_refused_rows), replace_scope)
    record = await _load_upload(ie, ws_id, graph_id, meta, upload_id, user)
    await playground_policy.assert_graph_maker(session, ws_id, meta.get("data_source_id"), user.id, claims)
    await _check_import_view(session, ws_id, view_id, user, claims)
    if auto_publish:
        await _may_auto_publish(session, claims, ws_id, meta, branch_id, user.id)
    key = f"upload:{upload_id}"
    job = await ie.get_job(record["jobId"]) if record.get("jobId") else None
    if job is None:
        missing = record["parts"] - len(await uploads.received(ie.store, record))
        if missing:
            raise HTTPException(status_code=409, detail=f"{missing} of the file's {record['parts']} parts haven't "
                                                        "arrived yet. Send them, then complete the upload.")
        try:
            with _domain_errors():
                created = await ie.create_import_job(
                    workspace_id=ws_id, data_source_id=meta.get("data_source_id"), graph_id=graph_id,
                    actor=user.id, import_format=record["format"], provider_id=meta.get("provider_id"),
                    source_uri=uploads.record_key(record), branch_id=branch_id, reconcile_mode=reconcile_mode,
                    scope_view_id=view_id, idempotency_key=key, auto_publish=auto_publish,
                    identifier=identifier, allow_mass_delete=allow_mass_delete is True,
                    import_settings=settings, draft_visibility=(
                        await draft_level(session, meta.get("data_source_id")) if branch_id is None else None))
        except IntegrityError:
            # A completion sent at the same time got there first: answer with its import.
            job = await _job_for_key(ie, graph_id, key, "ingest")
            if job is None:
                raise
        else:
            return await _start_upload_import(ie, record, created["job_id"], created["branch_id"])
    if _never_arrived(job):
        # Its completion broke off before the import was queued: taken back, under the rules a new
        # import meets, and queued now.
        with _domain_errors():
            if await ie.reclaim_import(job["jobId"], actor=user.id, workspace_id=ws_id):
                return await _start_upload_import(ie, record, job["jobId"], job["branchId"])
        job = await ie.get_job(job["jobId"]) or job                  # another completion took it back
    if record.get("jobId") != job["jobId"]:     # the completion that made it broke off before saving it
        await uploads.save(ie.store, {**record, "jobId": job["jobId"], "branchId": job["branchId"]})
    return {"jobId": job["jobId"], "branchId": job["branchId"], "sourceUri": uploads.record_key(record),
            "status": job["status"]}


async def _start_upload_import(ie, record: dict, job_id: str, branch_id: str) -> dict:
    """Record import ``job_id`` on its upload, then queue it. A completion that breaks off before
    the job is queued fails it there and then (:func:`_abandon_unqueued`): completing the upload
    again takes it back."""
    from backend.app.services.versioning.import_export import uploads
    try:
        await uploads.save(ie.store, {**record, "jobId": job_id, "branchId": branch_id})
        status = await ie.start_import(job_id)
    except BaseException:
        await _abandon_unqueued(ie, job_id)
        raise
    return {"jobId": job_id, "branchId": branch_id, "sourceUri": uploads.record_key(record), "status": status}


@router.get("/graphs/{graph_id}/imports")
async def list_imports(
    ws_id: str, graph_id: str,
    branch_id: Optional[str] = Query(None, alias="branchId", description="only the imports into this draft"),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
    ie=Depends(get_import_export_service),
):
    """Import job history for this graph/data source (the per-view/data-source surface), or for one
    of its drafts, without the imports into drafts the caller can't read. Each says how far it got
    (``phase``, ``progress``, ``processed``/``total``, ``stale``, ``queuedAhead``)."""
    readable: Dict[Optional[str], bool] = {}            # one check per draft, not per job
    jobs = []
    for job in await ie.list_jobs(graph_id=graph_id, job_type="ingest", branch_id=branch_id):
        if job.get("branchId") not in readable:
            readable[job.get("branchId")] = await _import_visible(svc, graph_id, job, viewer)
        if readable[job.get("branchId")]:
            jobs.append(job)
    return jobs


@router.get("/imports")
async def list_running_imports(
    ws_id: str, request: Request,
    graph_id: Optional[str] = Query(None, alias="graphId", description="only the imports into this graph"),
    branch_id: Optional[str] = Query(None, alias="branchId", description="only the imports into this draft"),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
    ie=Depends(get_import_export_service),
    session: AsyncSession = Depends(get_db_session),
):
    """The imports queued or running in this workspace — into ``graphId``, or into draft
    ``branchId``, when given — oldest first, so an import can be followed from anywhere in the app
    once its dialog has closed. Each says its graph, data source and draft (``branchName``), the
    view to open it in (``viewId``), how far it has got (``phase``, ``progress``,
    ``processed``/``total``, ``stale``, ``queuedAhead``) and who started it (``startedBy``,
    ``startedByName``).

    Left out, as the graph's own routes would refuse them: imports into a graph in the trash or
    outside the API key's data sources, and into a draft the caller can't read."""
    key = await api_key_auth.acting(request)
    graphs: Dict[str, bool] = {}
    readable: Dict[tuple, bool] = {}                    # one check per draft, not per job
    jobs = []
    for job in await ie.running_imports(workspace_id=ws_id, graph_id=graph_id, branch_id=branch_id):
        gid = job["graphId"]
        if gid not in graphs:
            meta = await svc.get_graph(gid)
            graphs[gid] = bool(meta and not meta.get("deleted_at") and meta["workspace_id"] == ws_id and (
                key is None or key.claims.key_scope.selects_data_source(meta.get("data_source_id"), ws_id)))
        draft = (gid, job.get("branchId"))
        if graphs[gid] and draft not in readable:
            readable[draft] = await _import_visible(svc, gid, job, viewer)
        if graphs[gid] and readable[draft]:
            jobs.append(job)
    starters = {j["startedBy"] for j in jobs if j.get("startedBy")}
    names = await resolve_user_ids(session, starters) if starters else {}
    for j in jobs:
        j["startedByName"] = names[j["startedBy"]][0] if j.get("startedBy") in names else None
    return jobs


async def _import_visible(svc, graph_id: str, job: Dict[str, Any], viewer: Viewer) -> bool:
    """Whether the caller may see an import job: not one into a draft they can't read."""
    if not job.get("branchId"):
        return True
    try:
        await _assert_draft_visible(svc, graph_id, job["branchId"], viewer)
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
        return False
    return True


# NOTE: declared before `/imports/{job_id}` so the literal path wins over the path param.
@router.get("/graphs/{graph_id}/imports/template")
async def import_template(
    ws_id: str, graph_id: str,
    format: str = Query("csv"),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    ie=Depends(get_import_export_service),
):
    """The import template, built from the data source's ontology: every column a file of this
    data source can carry, a worked row of each entity type and an edge of each relationship
    type; a workbook says what each column means on its Columns sheet. Small and synchronous —
    returned as a direct file download."""
    from fastapi.responses import Response
    from backend.app.services.versioning.import_export.formats import get_adapter
    from backend.app.services.versioning.import_export.stream import MEDIA_TYPES
    try:
        get_adapter(format)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    format = format.lower()
    with _domain_errors():
        ontology, identity = await ie.contract_context(ws_id, _meta.get("data_source_id"))
        data = await ie.build_template(export_format=format, ontology=ontology,
                                       identity_property=identity)
    return Response(content=data, media_type=MEDIA_TYPES.get(format, "application/octet-stream"),
                    headers={"Content-Disposition": f'attachment; filename="import-template.{format}"'})


# Declared before `/imports/{job_id}` too.
@router.get("/graphs/{graph_id}/imports/schema")
async def import_schema(
    ws_id: str, graph_id: str, request: Request,
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    meta: dict = Depends(graph_in_workspace),
    ie=Depends(get_import_export_service),
):
    """The JSON Schema (draft 2020-12) of one record of this data source's import and export
    files — the published record format (``backend/common/schema/import-record.v1.json``) narrowed
    to its entity and edge types and its typed properties — for a connector to check what it
    writes. ``X-Schema-Version`` is the format's version; ``If-None-Match`` with its ``ETag``
    answers 304 while it is unchanged."""
    import hashlib
    from backend.app.services.versioning.import_export import contract
    with _domain_errors():
        ontology, _identity = await ie.contract_context(ws_id, meta.get("data_source_id"))
    body = json.dumps(contract.json_schema(ontology), indent=2, sort_keys=True, ensure_ascii=False)
    tag = f'W/"{hashlib.sha256(body.encode()).hexdigest()[:16]}"'
    headers = {"ETag": tag, "X-Schema-Version": str(contract.FORMAT_VERSION),
               "Cache-Control": "private, max-age=300"}
    if request.headers.get("if-none-match") == tag:
        return Response(status_code=304, headers=headers)
    return Response(content=body, media_type="application/schema+json", headers=headers)


#: The largest body a dry run reads (``POST …/imports/validate``): a larger file is imported into
#: a draft, which is itself a dry run until it is published.
_VALIDATE_MAX_BYTES = 8 * 1024 * 1024


@router.post("/graphs/{graph_id}/imports/validate")
async def validate_import(
    ws_id: str, graph_id: str, request: Request,
    format: str = Query("ndjson"),
    branch_id: Optional[str] = Query(None, alias="branchId"),
    identifier: Optional[str] = _IDENTIFIER,
    reconcile_mode: str = Query("upsert", alias="reconcileMode", pattern="^(upsert|replace)$"),
    replace_scope: str = Query("all", alias="replaceScope", pattern="^(all|keyed)$"),
    view_id: Optional[str] = Query(None, alias="viewId", max_length=128),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    viewer: Viewer = Depends(viewer_ctx),
    meta: dict = Depends(graph_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    ie=Depends(get_import_export_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Check a file as an import would read it, without importing it: every row parsed and
    resolved against ``main`` (or the draft ``branchId``) — what it would create, update, leave
    unchanged or delete, the ids new nodes would take, and why a row would be refused — and
    nothing written, no draft opened, no job made. The body is the file (up to 8 MiB and
    ``IMPORT_COMMIT_WINDOW`` rows; **413** past either). **422** when the file can't be read. A
    strict graph's write gate, which runs at commit, can still refuse a row that passes here.
    ``reconcileMode``, ``replaceScope`` and ``viewId`` are the import's own: with ``replace``, what
    it would remove for leaving it out is counted and named (``removals``) too."""
    from backend.app.services.versioning.import_export.formats import get_adapter
    from backend.app.services.versioning.import_export import keys as matching
    from backend.app.services.versioning.import_export.service import (
        DryRunTooLarge, IdentityUnavailable,
    )
    try:
        get_adapter(format)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    identifier, settings = await _import_settings_for(session, meta.get("data_source_id"), identifier,
                                                      fork=bool(meta.get("fork_parent_graph_id")))
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > _VALIDATE_MAX_BYTES:
            raise HTTPException(status_code=413, detail={
                "type": "too_large", "message": "A dry run checks up to 8 MiB: import a larger "
                "file into a draft and read its preview."})
    if branch_id:
        with _domain_errors():
            await svc.assert_branch_readable(graph_id=graph_id, branch_id=branch_id, viewer=viewer)
    try:                                       # the draft is checked above: what is left is the file
        checked = await ie.validate_import(
            graph_id=graph_id, workspace_id=ws_id, data_source_id=meta.get("data_source_id"),
            branch_id=branch_id, data=bytes(body), import_format=format.lower(),
            identifier=identifier, identity_required=bool(settings.get("identityRequired")),
            reconcile_mode=reconcile_mode, replace_scope=replace_scope, view_id=view_id)
        return {**checked, "identifierSource": settings["identifierSource"]}
    except DryRunTooLarge as exc:
        raise HTTPException(status_code=413, detail={"type": "too_large", "message": str(exc)})
    except IdentityUnavailable as exc:
        raise HTTPException(status_code=503, headers={"Retry-After": "15"},
                            detail={"type": "identity_unavailable", "message": str(exc)})
    except matching.NotIndexed as exc:
        raise HTTPException(status_code=409, detail={"type": "identifier_not_indexed",
                                                     "message": str(exc)})
    except matching.NotOnAFork as exc:
        raise HTTPException(status_code=422, detail={"type": exc.code, "message": str(exc)})
    except ValueError as exc:
        raise HTTPException(status_code=422, detail={"type": "invalid_file", "message": str(exc)})


# --------------------------------------------------------------------------- #
# Import settings                                                              #
# --------------------------------------------------------------------------- #
_Fraction = Union[Annotated[float, Field(ge=0, le=1)], Literal["inherit"]]


class ImportSettingsChange(_ApiModel):
    """A graph's own import settings, on a write (``services.import_settings``): a field left out
    stays as it is, and ``"inherit"`` clears it, so the platform's holds."""
    identifier: Optional[str] = Field(default=None, description=(
        "What its imports' rows find their entities by when an import names no identifier: "
        "entity_id, urn, prop.<name> or prop.<name>,urn (the property, then the urn)"))
    replace_min_live: Optional[Union[Annotated[int, Field(ge=0)], Literal["inherit"]]] = Field(
        default=None, alias="replaceMinLive")
    replace_delete_fraction: Optional[_Fraction] = Field(default=None, alias="replaceDeleteFraction")
    replace_create_fraction: Optional[_Fraction] = Field(default=None, alias="replaceCreateFraction")
    replace_min_match_fraction: Optional[_Fraction] = Field(default=None, alias="replaceMinMatchFraction")


class ImportSettingsResponse(_ApiModel):
    data_source_id: Optional[str] = Field(alias="dataSourceId")
    overrides: Dict[str, Any]
    platform: Dict[str, Any]
    effective: Dict[str, Any]
    replace_guard: bool = Field(alias="replaceGuard")
    follows_parent: bool = Field(alias="followsParent")
    matching_properties: List[Dict[str, Any]] = Field(alias="matchingProperties")
    max_matching_properties: int = Field(alias="maxMatchingProperties")


async def _settings_row(session: AsyncSession, meta: dict):
    from backend.app.db.models import WorkspaceDataSourceORM
    ds_id = meta.get("data_source_id")
    return await session.get(WorkspaceDataSourceORM, ds_id) if ds_id else None


async def _import_settings_view(session: AsyncSession, row, graph_id: str, *,
                                fork: bool = False) -> dict:
    """The graph's import settings from the settings store: its own (a fork's: its root's, which
    it follows), the platform's, and what holds for it."""
    from backend.app.services import fork_sources, import_settings
    from backend.app.services.settings import effective as settings
    from backend.app.services.versioning.import_export import keys as matching
    identity = await _identity_property_of(session, row) if fork else None
    root = await fork_sources.governing_row(session, row) if row is not None else None
    ws_id = row.workspace_id if row is not None else None
    root_id = root.id if root is not row else None
    effective = await import_settings.effective(ws_id, row.id if row is not None else None,
                                                root_id=root_id, fork=fork,
                                                identity_property=identity)
    return {"dataSourceId": row.id if row is not None else None,
            "overrides": (await import_settings.own(session, root.id) if root is not None
                          else import_settings.settings_of(None)),
            "platform": import_settings.platform(), "effective": effective,
            "replaceGuard": settings.value(
                "imports.replaceGuard", workspace_id=ws_id, graph_id=row.id if row is not None else None,
                graph_facts={"fork_of": root_id} if root_id else None),
            "followsParent": bool(row is not None and row.fork_of_data_source_id),
            "matchingProperties": await matching.listed(graph_id),
            "maxMatchingProperties": settings.value("imports.maxMatchingProperties")}


def _superseded_by(successor: str):
    """A dependency for an old settings route: its answer says it is deprecated
    (``Deprecation: true``) and names the settings API route that replaces it (a ``Link`` with
    ``rel="successor-version"``), with this request's own ids put into it where the paths share
    them. The old routes keep working for one more release
    (``docs/guide/VERSIONED_GRAPH_SETTINGS.md``, "If you used the old endpoints")."""
    class _Kept(dict):
        def __missing__(self, key: str) -> str:
            return "{" + key + "}"

    def mark(request: Request, response: Response) -> None:
        response.headers["Deprecation"] = "true"
        response.headers["Link"] = (f'<{successor.format_map(_Kept(request.path_params))}>; '
                                    'rel="successor-version"')

    return mark


@router.get("/graphs/{graph_id}/import-settings", response_model=ImportSettingsResponse,
             deprecated=True, dependencies=[Depends(_superseded_by("/api/v1/{ws_id}/versioning/graphs/{graph_id}/settings"))])
async def get_import_settings(
    ws_id: str, graph_id: str,
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    meta: dict = Depends(graph_in_workspace),
    session: AsyncSession = Depends(get_db_session),
):
    """What this graph's imports run under when they name nothing else: what their rows find their
    entities by (``identifier``) and the replace guard's limits — the graph's own (``overrides``;
    null where it sets none), the platform's, and what holds (``effective``, with where each came
    from; on a fork, ``entity_id`` from ``fork`` for a property default it can't match by) — and the
    properties its imports match by, with how far each one's index is caught up."""
    return await _import_settings_view(session, await _settings_row(session, meta), graph_id,
                                       fork=bool(meta.get("fork_parent_graph_id")))


@router.put("/graphs/{graph_id}/import-settings", response_model=ImportSettingsResponse,
             deprecated=True, dependencies=[Depends(_superseded_by("/api/v1/{ws_id}/versioning/graphs/{graph_id}/settings"))])
async def put_import_settings(
    ws_id: str, graph_id: str, body: ImportSettingsChange,
    _user: User = Depends(requires("workspace:admin", workspace="ws_id")),
    claims: PermissionClaims = Depends(get_permission_claims),
    meta: dict = Depends(graph_in_workspace),
    session: AsyncSession = Depends(get_db_session),
):
    """Set this graph's import settings (workspace admins), field by field; ``"inherit"`` goes back
    to the workspace's or the platform's. An import that names its own identifier still uses it,
    and one already made keeps the settings it was made with. A fork's are its parent's (409
    ``fork_settings_follow_parent``). A change is saved through the settings store and recorded in
    the activity log."""
    from backend.app.services import fork_sources, import_settings
    from backend.app.services.activity import recorder
    from backend.app.services.settings import legacy
    from backend.app.services.versioning.import_export import identifier as identifiers
    row = await _settings_row(session, meta)
    if row is None:
        raise HTTPException(status_code=409, detail={
            "type": "no_data_source", "message": "This graph has no data source to keep its import "
            "settings on: its imports run under the platform's."})
    changes = import_settings.changes_from(body)
    if changes.get("identifier", "inherit") != "inherit":
        try:
            changes["identifier"] = identifiers.parse(changes["identifier"])
        except identifiers.IdentifierError as exc:
            raise HTTPException(status_code=422, detail={"type": "invalid_identifier",
                                                         "message": str(exc)})
        if changes["identifier"] is None:
            raise HTTPException(status_code=422, detail={
                "type": "invalid_identifier", "message": f"{identifiers._GRAMMAR}, or inherit"})
    if row.fork_of_data_source_id:
        governing = fork_sources.governing(row)
        import_settings.apply(row, changes)
        await fork_sources.follow_parent(session, row, governing)
    else:
        field_of = {key: api for _column, api, key in import_settings.FIELDS}

        async def record(s: AsyncSession, change_set) -> None:
            await recorder.record_for_request(
                s, "workspace.versioning.import_settings_updated", **recorder.data_source_target(row),
                details={"from": {field_of[a.key]: a.before_value for a in change_set.applied},
                         "to": {field_of[a.key]: a.after_value for a in change_set.applied}})

        # Written through to the old columns of the data source and of its forks.
        with _settings_refusals():
            await legacy.save(session, "graph", row.id, {
                key: None if changes[api] == "inherit" else changes[api]
                for _column, api, key in import_settings.FIELDS if api in changes},
                actor=_user.id, record=record, check=_settings_check(claims, ws_id))
    return await _import_settings_view(session, row, graph_id,
                                       fork=bool(meta.get("fork_parent_graph_id")))


class ResolveIdentitiesRequest(_ApiModel):
    identifier: str = Field(description=(
        "entity_id, urn, prop.<name> or prop.<name>,urn (the property, then the urn), as on an "
        "import"))
    values: List[str] = Field(max_length=10000, description="Up to 10,000 values to look up")


@router.post("/graphs/{graph_id}/identities/resolve")
async def resolve_identities(
    ws_id: str, graph_id: str, body: ResolveIdentitiesRequest,
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    meta: dict = Depends(graph_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """What each value names on the published graph, as an import naming ``identifier`` finds a
    row's entity — without importing anything: ``{identifier, results: [{value, status,
    entityId, entityIds?}]}``, ``status`` ``found``, ``none`` or ``duplicate`` (two live nodes hold
    it: ``entityIds``). For clients of the writes that name entities by id (``POST
    /graph/changes``, a draft's changes) that know them by an id of their own system. With
    ``prop.<name>,urn``, a value no node holds as ``<name>`` is looked up as a urn. The data
    source's identifier property (with ``,urn`` or not) holds the urn, and is looked up as ``urn``.
    **422** for an identifier it may not name; **409 ``identifier_not_indexed``** for
    ``prop.<name>`` or ``prop.<name>,urn`` before an import has built that property's index."""
    from backend.app.services.versioning.import_export import identifier as identifiers
    from backend.app.services.versioning.import_export import keys as matching
    try:
        identifier = identifiers.parse(body.identifier)
    except identifiers.IdentifierError as exc:
        raise HTTPException(status_code=422, detail={"type": "invalid_identifier", "message": str(exc)})
    if identifier is None:
        raise HTTPException(status_code=422, detail={
            "type": "invalid_identifier", "message": identifiers._GRAMMAR})
    identity = await _node_identity_for_meta(session, meta)
    if identity is not None and identifiers.property_of(identifier) == identity.identity_property:
        identifier = "urn"                       # that property holds the urn, as on an import
    try:
        results = await svc.resolve_identities(graph_id=graph_id, identifier=identifier,
                                               values=body.values)
    except matching.NotIndexed as exc:
        raise HTTPException(status_code=409, detail={"type": "identifier_not_indexed", "message": str(exc)})
    except matching.NotOnAFork as exc:
        raise HTTPException(status_code=422, detail={"type": exc.code, "message": str(exc)})
    return {"identifier": identifier, "results": results}


@router.get("/graphs/{graph_id}/imports/{job_id}")
async def get_import(
    ws_id: str, graph_id: str, job_id: str,
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
    ie=Depends(get_import_export_service),
):
    """An import job: its ``status``, where it has got (``phase``, ``progress``,
    ``processed``/``total``) and its ``summary``:

    * the tallies: how many rows were ``new``, ``updated``, ``unchanged``, ``deleted`` (with what a
      replace deleted because no row named it) or ``invalid`` (refused), and ``skipped``: records
      that are neither a node nor an edge;
    * ``refused``: ``{total, byCode, byKind, rows, fixes, hints}`` — the refused rows by reason and
      by kind of row, the first 20 (``rows``: ``rowIndex``, ``at``, ``kind``, ``label``, ``code``,
      ``reason``), what to do about each reason, and ``hints.by_urn``: how many of them
      ``identifier=prop.<name>,urn`` would find by their urn;
    * ``edgesCascaded``: the edges a replace's deleted nodes took with them;
    * ``replaceGuard``: a replace's verdict — ``{state, live, deletes, creates, limits, sources}``,
      with ``refusedUnmatched`` (refused rows that matched nothing, counted with what it creates)
      and ``scope`` (``keyed``);
    * ``publish``: how an ``autoPublish`` went — ``{state, jobId, commitId, revisionId, reason,
      refusedRows, pulls}``: ``queued``, then ``published``, ``unchanged`` (``commitId`` and
      ``revisionId`` are main's head) or ``skipped``;
    * ``failure``: a failed job's ``{code, action, phase, reason}``.

    404 for a job of another graph, or one the caller may not read."""
    job = await ie.get_job(job_id)
    if job is None or job.get("graphId") != graph_id or not await _import_visible(svc, graph_id, job, viewer):
        raise HTTPException(status_code=404, detail="import job not found")
    return job


@router.get("/graphs/{graph_id}/imports/{job_id}/preview")
async def get_import_preview(
    ws_id: str, graph_id: str, job_id: str,
    refused: bool = Query(False, description=(
        "Only the rows the import refused, each with its code, reason and what to do (fix)")),
    after: Optional[int] = Query(None, ge=-1, description=(
        "A rowIndex: the rows after it, to page on (the answer's nextAfter)")),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
    ie=Depends(get_import_export_service),
):
    """Summary counts + a bounded sample of resolved rows. The full field-level diff is the
    draft-vs-main diff served by the existing versioning endpoints. ``refused=true`` lists only the
    rows the import refused, each with why and what to do, a page at a time (``after``)."""
    preview = await ie.get_preview(job_id, refused=refused, after=after)
    if (preview is None or preview["job"].get("graphId") != graph_id
            or not await _import_visible(svc, graph_id, preview["job"], viewer)):
        raise HTTPException(status_code=404, detail="import job not found")
    return preview


class CreateExportResponse(_ApiModel):
    jobId: str
    resultUri: str
    status: str


class ExportSelectionBody(_ApiModel):
    """The entities an export holds, sent in the body when there are too many for a URL: entity
    ids, URNs, or ``gv:<entity id>`` (as the canvas names a node without a URN)."""
    ids: List[str] = Field(default_factory=list, max_length=50_000)


@router.post("/graphs/{graph_id}/exports", response_model=CreateExportResponse, status_code=202,
             dependencies=[Depends(_GATE_GRAPH_EXPORT)])
async def create_export(
    ws_id: str, graph_id: str,
    format: str = Query("ndjson"),
    as_of_seq: Optional[int] = Query(None, alias="asOfSeq"),
    view_id: Optional[str] = Query(None, alias="viewId"),
    branch_id: Optional[str] = Query(None, alias="branchId", description="Export this working branch's composed state (main + committed + draft); default = published main"),
    props: Optional[str] = Query(None, description="Comma-separated property names to add as empty columns to fill"),
    ids: Optional[str] = Query(None, description="Comma-separated entity_id/urn set — export only these entities"),
    types: Optional[str] = Query(None, description="Comma-separated entity types — export only these"),
    with_children: bool = Query(False, alias="withChildren", description=(
        "With ``ids``: every entity inside them (down containment edges) comes too")),
    idempotency_key: Optional[str] = Query(None, alias="idempotencyKey", description=(
        "Makes the request safe to send again: the same key, from the same caller, answers "
        "with the job it started")),
    filename: Optional[str] = Query(None, description="The download's name, without its extension"),
    with_path: bool = Query(False, alias="withPath", description=ancestry_columns.WITH_PATH),
    selection: Optional[ExportSelectionBody] = None,
    user: User = Depends(requires(_READ, workspace="ws_id")),
    claims: PermissionClaims = Depends(get_permission_claims),
    viewer: Viewer = Depends(viewer_ctx),
    meta: dict = Depends(graph_in_workspace),
    session: AsyncSession = Depends(get_db_session),
    svc: GraphVersioningService = Depends(get_versioning_service),
    ie=Depends(get_import_export_service),
):
    """Export the graph (or an as-of snapshot, E5) to a downloadable, re-importable artifact.
    A whole-data-source export doubles as a backup. Async: dispatches the worker, poll status.
    The same records as ``/exports/stream``, written by the workers and stored, so the download
    that follows resumes: how the Export dialog exports a data source with version control."""
    from backend.app.api.v1.endpoints.graph_export import download_name
    from backend.app.services.versioning.import_export.formats import get_adapter
    try:
        get_adapter(format)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    _split = lambda v: [x.strip() for x in (v or "").split(",") if x.strip()]  # noqa: E731
    await _check_export_access(ws_id, graph_id, meta, branch_id=branch_id, view_id=view_id, viewer=viewer,
                               user=user, claims=claims, session=session, svc=svc)
    select_ids = _split(ids) + (selection.ids if selection else [])
    # The containment the export follows from the selection, and that says where each entity
    # sits, resolved now: the job walks it.
    live_containment = (await _live_containment_map(session, ws_id, meta.get("data_source_id"))
                        if (with_children and select_ids) or with_path else None)
    containment = live_containment if with_children and select_ids else None
    key = _callers_key(user, idempotency_key)
    job = await _job_for_key(ie, graph_id, key, "export")
    if job is None:
        try:
            with _domain_errors():
                created = await ie.create_export_job(
                    workspace_id=ws_id, data_source_id=meta.get("data_source_id"), graph_id=graph_id,
                    actor=user.id, export_format=format, as_of_seq=as_of_seq, scope_view_id=view_id,
                    branch_id=branch_id, provider_id=meta.get("provider_id"), extra_props=_split(props),
                    select_ids=select_ids, select_types=_split(types), select_children=containment,
                    idempotency_key=key, file_name=download_name(filename, format) if filename else None,
                    with_path=live_containment if with_path else None)
        except IntegrityError:
            # A request with the same key got there first: answer with its job.
            job = await _job_for_key(ie, graph_id, key, "export")
            if job is None:
                raise
        else:
            job = {"jobId": created["job_id"], "resultUri": created["result_uri"],
                   "status": "pending", "phase": None}
    status = job["status"]
    if _never_started(job):
        status = await ie.start_export(job["jobId"])
    return {"jobId": job["jobId"], "resultUri": job["resultUri"], "status": status}


# Streamed exports. The export dialog asks for a plan (what the export holds, so an empty one is
# never downloaded), then the browser downloads the stream itself: nothing is stored, any pod
# serves it, and memory stays flat at any size (import_export/stream.py).

def _split_list(value: Optional[str]) -> List[str]:
    return [x.strip() for x in (value or "").split(",") if x.strip()]


async def _check_export_access(
    ws_id: str, graph_id: str, meta: dict, *, branch_id: Optional[str], view_id: Optional[str],
    viewer: Viewer, user: User, claims: PermissionClaims, session: AsyncSession, svc: GraphVersioningService,
) -> None:
    """What every export checks before it reads: a draft only its readers export (someone else's
    private draft is 404), and a view only one the caller can read, of this data source (404)."""
    from backend.app.api.v1.endpoints.view_guards import readable_view

    if branch_id:
        with _domain_errors():
            await svc.assert_branch_readable(graph_id=graph_id, branch_id=branch_id, viewer=viewer,
                                             changes=True)
    if view_id:
        row = await readable_view(session, view_id, user, claims)
        if row.workspace_id != ws_id or row.data_source_id != meta.get("data_source_id"):
            raise HTTPException(status_code=404, detail=f"View '{view_id}' not found")
        from backend.app.services.search_views import is_subset
        if is_subset(json.loads(row.config or "{}")):
            # A subset view places nothing, so a view-scoped data export of it would be
            # the whole data source. Its matches are exported from its search.
            raise HTTPException(status_code=422, detail={
                "reason": "subset_view",
                "message": "A subset view's matches are exported from its search: use Export on "
                           "one of its layers."})


async def _export_selection(
    ws_id: str, graph_id: str, meta: dict, *, branch_id: Optional[str], as_of_seq: Optional[int],
    view_id: Optional[str], ids: List[str], types: Optional[str], viewer: Viewer, user: User,
    claims: PermissionClaims, session: AsyncSession, svc: GraphVersioningService,
    budget_s: Optional[float] = None, with_children: bool = False,
):
    """The snapshot an export reads and the selection it keeps, with what the view contributed.
    ``with_children``: the entities inside ``ids`` (down containment edges) are kept too.
    Given ``budget_s`` (a plan's), a view whose entities take longer than that to find, or a
    selection whose children do, leaves the selection ``None``, and what it holds unknown."""
    from backend.app.services.versioning.import_export import stream
    from backend.app.services.versioning.import_export.snapshot import open_snapshot

    await _check_export_access(ws_id, graph_id, meta, branch_id=branch_id, view_id=view_id, viewer=viewer,
                               user=user, claims=claims, session=session, svc=svc)
    try:
        snap = await open_snapshot(graph_id=graph_id, branch_id=branch_id, as_of_seq=as_of_seq)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    keep, view = None, None
    if view_id:
        scope = await _view_export_scope(ws_id, meta.get("data_source_id"), view_id, branch_id)
        view = {"viewId": view_id, "placements": 0, "found": 0, "entities": None}
        if scope:
            found = await stream.view_entities(snap, scope, budget_s=budget_s)
            if found is None:
                view.update(placements=len(set(scope["assigned_urns"])), found=None)
                return snap, None, view
            keep = found["keep"]
            view.update(placements=found["placed"], found=found["found"], entities=len(keep))
    if with_children and ids:
        containment = await _live_containment_map(session, ws_id, meta.get("data_source_id"))
        expanded = await stream.with_children(snap, ids, containment, budget_s=budget_s)
        if expanded is None:
            return snap, None, view
        ids = list(expanded)
    selection = stream.Selection.of(keep=keep, ids=ids, types=_split_list(types))
    return snap, selection, view


@router.get("/graphs/{graph_id}/exports/plan", dependencies=[Depends(_GATE_GRAPH_EXPORT)])
async def plan_export(
    ws_id: str, graph_id: str,
    format: str = Query("ndjson"),
    as_of_seq: Optional[int] = Query(None, alias="asOfSeq"),
    view_id: Optional[str] = Query(None, alias="viewId"),
    branch_id: Optional[str] = Query(None, alias="branchId"),
    ids: Optional[str] = Query(None),
    types: Optional[str] = Query(None),
    with_children: bool = Query(False, alias="withChildren"),
    user: User = Depends(requires(_READ, workspace="ws_id")),
    claims: PermissionClaims = Depends(get_permission_claims),
    viewer: Viewer = Depends(viewer_ctx),
    meta: dict = Depends(graph_in_workspace),
    session: AsyncSession = Depends(get_db_session),
    svc: GraphVersioningService = Depends(get_versioning_service),
):
    """What an export would hold, before anything is downloaded: node and edge counts (``None``
    when too large to count quickly), whether it is empty, what the view contributed, and whether
    the format can hold it (an Excel sheet stops at 1,048,575 rows). Answered within
    ``GRAPH_EXPORT_PLAN_BUDGET_SECS`` whatever the graph's size, history or shape (a fork, a draft,
    a past revision, a view): finding the view's entities and counting share it, and what isn't
    known by then is ``None``."""
    return await _plan_export(
        ws_id, graph_id, meta, format=format, as_of_seq=as_of_seq, view_id=view_id,
        branch_id=branch_id, ids=_split_list(ids), types=types, with_children=with_children,
        viewer=viewer, user=user, claims=claims, session=session, svc=svc)


@router.post("/graphs/{graph_id}/exports/plan", dependencies=[Depends(_GATE_GRAPH_EXPORT)])
async def plan_export_of_selection(
    ws_id: str, graph_id: str,
    selection: ExportSelectionBody,
    format: str = Query("ndjson"),
    as_of_seq: Optional[int] = Query(None, alias="asOfSeq"),
    view_id: Optional[str] = Query(None, alias="viewId"),
    branch_id: Optional[str] = Query(None, alias="branchId"),
    ids: Optional[str] = Query(None),
    types: Optional[str] = Query(None),
    with_children: bool = Query(False, alias="withChildren"),
    user: User = Depends(requires(_READ, workspace="ws_id")),
    claims: PermissionClaims = Depends(get_permission_claims),
    viewer: Viewer = Depends(viewer_ctx),
    meta: dict = Depends(graph_in_workspace),
    session: AsyncSession = Depends(get_db_session),
    svc: GraphVersioningService = Depends(get_versioning_service),
):
    """:func:`plan_export` for a selection sent in the body (``ids`` with those in the query):
    one with more entities than a URL holds."""
    return await _plan_export(
        ws_id, graph_id, meta, format=format, as_of_seq=as_of_seq, view_id=view_id,
        branch_id=branch_id, ids=_split_list(ids) + selection.ids, types=types,
        with_children=with_children, viewer=viewer, user=user, claims=claims, session=session,
        svc=svc)


async def _plan_export(
    ws_id: str, graph_id: str, meta: dict, *, format: str, as_of_seq: Optional[int],
    view_id: Optional[str], branch_id: Optional[str], ids: List[str], types: Optional[str],
    with_children: bool, viewer: Viewer, user: User, claims: PermissionClaims,
    session: AsyncSession, svc: GraphVersioningService,
) -> Dict[str, Any]:
    """The answer of :func:`plan_export` and :func:`plan_export_of_selection`."""
    from backend.app.api.v1.endpoints.graph_export import excel_limit, export_format
    from backend.app.services.versioning.import_export import stream
    fmt = export_format(format)
    clock = asyncio.get_running_loop().time
    until = clock() + stream.PLAN_BUDGET_S
    snap, selection, view = await _export_selection(
        ws_id, graph_id, meta, branch_id=branch_id, as_of_seq=as_of_seq, view_id=view_id, ids=ids,
        types=types, viewer=viewer, user=user, claims=claims, session=session, svc=svc,
        budget_s=stream.PLAN_BUDGET_S, with_children=with_children)
    counts = ({"nodes": None, "edges": None, "exact": False, "seen": 0} if selection is None
              else await stream.count(snap, selection, budget_s=until - clock()))
    if counts["exact"]:
        empty = counts["nodes"] + counts["edges"] == 0
    else:
        empty = False if counts.get("seen") else None           # unknown: nothing seen yet
    return {"format": fmt, "nodes": counts["nodes"], "edges": counts["edges"], "exact": counts["exact"],
            "empty": empty, "asOfSeq": snap.as_of_seq, "branchId": snap.branch_id, "view": view,
            "formatLimit": excel_limit(fmt, counts), "maxBytes": stream.MAX_BYTES}


@router.get("/graphs/{graph_id}/exports/stream", dependencies=[Depends(_GATE_GRAPH_EXPORT)])
async def stream_export(
    ws_id: str, graph_id: str,
    format: str = Query("ndjson"),
    as_of_seq: Optional[int] = Query(None, alias="asOfSeq"),
    view_id: Optional[str] = Query(None, alias="viewId"),
    branch_id: Optional[str] = Query(None, alias="branchId"),
    props: Optional[str] = Query(None, description="Comma-separated property names to add as empty columns to fill"),
    ids: Optional[str] = Query(None),
    types: Optional[str] = Query(None),
    with_children: bool = Query(False, alias="withChildren"),
    filename: Optional[str] = Query(None, description="The download's name, without its extension"),
    with_path: bool = Query(False, alias="withPath", description=ancestry_columns.WITH_PATH),
    user: User = Depends(requires(_READ, workspace="ws_id")),
    claims: PermissionClaims = Depends(get_permission_claims),
    viewer: Viewer = Depends(viewer_ctx),
    meta: dict = Depends(graph_in_workspace),
    # Closed before the body streams: a long download holds no database connection.
    session: AsyncSession = Depends(get_db_session, scope="function"),
    svc: GraphVersioningService = Depends(get_versioning_service),
):
    """Download an export as it is produced: the same records as the export job, streamed from
    one pinned snapshot, in flat memory at any size. A plain GET so the browser downloads it
    natively. Exports take turns (``GRAPH_EXPORT_CONCURRENCY`` per server): one waits for a turn,
    and gets 429 with ``Retry-After`` if none frees up in time."""
    from backend.app.api.v1.endpoints.graph_export import (
        ExportStreamResponse, export_format, take_turn, xlsx_columns,
    )
    from backend.app.services.versioning.import_export import stream
    fmt = export_format(format)
    snap, selection, _view = await _export_selection(
        ws_id, graph_id, meta, branch_id=branch_id, as_of_seq=as_of_seq, view_id=view_id,
        ids=_split_list(ids), types=types, viewer=viewer, user=user, claims=claims, session=session,
        svc=svc, with_children=with_children)
    selection.history = fmt in stream.PRIOR_FORMATS     # so the file merges wherever it's imported
    place = (stream.Placer(snap, await _live_containment_map(session, ws_id, meta.get("data_source_id")))
             if with_path else None)
    turn = await take_turn()
    try:
        columns = await xlsx_columns(stream.record_pages(snap, selection), fmt, _split_list(props),
                                     placed=with_path)
    except BaseException:
        stream.slots.release(turn)
        raise
    return ExportStreamResponse(
        stream.write_export(lambda placed=True: stream.record_pages(snap, selection, place=place if placed else None),
                            fmt=fmt, columns=columns, props=_split_list(props), placed=with_path),
        turn=turn, fmt=fmt,
        filename=filename or f"{meta.get('data_source_id') or graph_id}-export",
        headers={"X-Export-As-Of": "" if snap.as_of_seq is None else str(snap.as_of_seq)})


async def _may_read_export(ws_id: str, graph_id: str, meta: dict, job: Dict[str, Any], **caller) -> bool:
    """Whether the caller may read an export job: what creating it checked, asked again, since
    access changes. An export of a draft is its readers' only, and one of a view its readers'."""
    try:
        await _check_export_access(ws_id, graph_id, meta, branch_id=job.get("branchId"),
                                   view_id=job.get("scopeViewId"), **caller)
    except HTTPException as exc:
        if exc.status_code in (403, 404):
            return False
        raise
    return True


async def _readable_export(ws_id: str, graph_id: str, job_id: str, meta: dict, ie, **caller) -> Dict[str, Any]:
    """This graph's export job ``job_id``, when the caller may read it; else 404, as for none."""
    job = await ie.get_job(job_id)
    if (job is None or job.get("graphId") != graph_id or job.get("jobType") != "export"
            or not await _may_read_export(ws_id, graph_id, meta, job, **caller)):
        raise HTTPException(status_code=404, detail="export not found")
    return job


@router.get("/graphs/{graph_id}/exports")
async def list_exports(
    ws_id: str, graph_id: str,
    user: User = Depends(requires(_READ, workspace="ws_id")),
    claims: PermissionClaims = Depends(get_permission_claims),
    viewer: Viewer = Depends(viewer_ctx),
    meta: dict = Depends(graph_in_workspace),
    session: AsyncSession = Depends(get_db_session),
    svc: GraphVersioningService = Depends(get_versioning_service),
    ie=Depends(get_import_export_service),
):
    """The graph's export jobs the caller may read, newest first."""
    caller = dict(viewer=viewer, user=user, claims=claims, session=session, svc=svc)
    readable: Dict[tuple, bool] = {}                    # one check per draft and view, not per job
    jobs = []
    for job in await ie.list_jobs(graph_id=graph_id, job_type="export"):
        key = (job.get("branchId"), job.get("scopeViewId"))
        if key not in readable:
            readable[key] = await _may_read_export(ws_id, graph_id, meta, job, **caller)
        if readable[key]:
            jobs.append(job)
    return jobs


@router.get("/graphs/{graph_id}/exports/{job_id}")
async def get_export(
    ws_id: str, graph_id: str, job_id: str,
    user: User = Depends(requires(_READ, workspace="ws_id")),
    claims: PermissionClaims = Depends(get_permission_claims),
    viewer: Viewer = Depends(viewer_ctx),
    meta: dict = Depends(graph_in_workspace),
    session: AsyncSession = Depends(get_db_session),
    svc: GraphVersioningService = Depends(get_versioning_service),
    ie=Depends(get_import_export_service),
):
    """An export job: its status, its place in the queue, and how far it has got while it runs
    (``summary``: this pass's nodes and edges, the passes so far, the bytes written). A finished
    one says whether its file is still ``kept`` to download (the store sweeps it after a day)."""
    job = await _readable_export(ws_id, graph_id, job_id, meta, ie, viewer=viewer, user=user, claims=claims,
                                 session=session, svc=svc)
    if job.get("status") == "completed" and job.get("resultUri"):
        job["kept"] = (await ie.store.stat(job["resultUri"])).exists
    return job


@router.get("/graphs/{graph_id}/exports/{job_id}/download",
            dependencies=[Depends(_GATE_GRAPH_EXPORT)])
async def download_export(
    ws_id: str, graph_id: str, job_id: str, request: Request,
    user: User = Depends(requires(_READ, workspace="ws_id")),
    claims: PermissionClaims = Depends(get_permission_claims),
    viewer: Viewer = Depends(viewer_ctx),
    meta: dict = Depends(graph_in_workspace),
    # Closed before the body streams: a download that takes hours holds no database connection.
    session: AsyncSession = Depends(get_db_session, scope="function"),
    svc: GraphVersioningService = Depends(get_versioning_service),
    ie=Depends(get_import_export_service),
):
    """A finished export's file, as a download that resumes: ``Range`` asks for the part a broken
    download lacks, and ``If-Range`` gets the whole file instead should it no longer be the one
    that part came from."""
    from datetime import datetime, timezone
    from email.utils import format_datetime

    from backend.app.api.v1.endpoints.graph_export import stored_download

    job = await _readable_export(ws_id, graph_id, job_id, meta, ie, viewer=viewer, user=user, claims=claims,
                                 session=session, svc=svc)
    if job.get("status") != "completed":
        raise HTTPException(status_code=409, detail={"type": "not_ready", "status": job.get("status")})
    stat = await ie.store.stat(job["resultUri"])
    if not stat.exists:
        raise HTTPException(status_code=404, detail="This export is no longer kept. Export again.")
    fmt = job.get("importFormat") or "ndjson"
    filename = job.get("fileName") or f"export-{job_id}.{fmt}"
    modified = (format_datetime(datetime.fromisoformat(job["completedAt"]).astimezone(timezone.utc), usegmt=True)
                if job.get("completedAt") else None)
    return await stored_download(
        ie.store, job["resultUri"], size=stat.size, etag=f'"{job_id}-{stat.size}"', modified=modified,
        filename=filename, media_type="application/zip" if filename.endswith(".zip") else "application/octet-stream",
        range_header=request.headers.get("range"), if_range=request.headers.get("if-range"))


@router.post("/graphs/{graph_id}/exports/{job_id}/cancel")
async def cancel_export(
    ws_id: str, graph_id: str, job_id: str,
    user: User = Depends(requires(_READ, workspace="ws_id")),
    claims: PermissionClaims = Depends(get_permission_claims),
    viewer: Viewer = Depends(viewer_ctx),
    meta: dict = Depends(graph_in_workspace),
    session: AsyncSession = Depends(get_db_session),
    svc: GraphVersioningService = Depends(get_versioning_service),
    ie=Depends(get_import_export_service),
):
    """Stop an export that hasn't ended: one started by mistake, or no longer wanted. Its creator
    stops it, or a manager (403 for anyone else). A queued one never starts; a running one stops
    within seconds, and the part of its file written so far is removed. One that already ended is
    left as it is. Answers with the job, as ``GET`` does, so the caller sees where it ended."""
    await _readable_export(ws_id, graph_id, job_id, meta, ie, viewer=viewer, user=user, claims=claims,
                           session=session, svc=svc)
    with _domain_errors():
        await ie.cancel_export(job_id, viewer=viewer)
    return await ie.get_job(job_id)


# --------------------------------------------------------------------------- #
# Forking + pull requests                                                      #
# --------------------------------------------------------------------------- #
@router.post("/graphs/{graph_id}/forks", response_model=ForkResponse, status_code=201)
async def fork_graph(
    ws_id: str, graph_id: str,
    body: Optional[CreateForkRequest] = None,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    meta: dict = Depends(graph_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Fork a graph: a new versioned graph whose ``main`` starts as this one's, and a data source
    of its own (``dataSourceId``) in this workspace, with this graph's data source's governing
    settings. Management and graphver are separate databases (no 2PC), so the order is the
    blank model's: what would refuse the fork is checked first, the data source commits, the
    fork is made, and a fork that could not be made takes its data source with it. While forks
    are off, none is made."""
    from backend.app.services.fork_sources import fork_row
    from backend.app.services.versioning.ids import prefixed_id

    await require_forks_enabled()
    with _domain_errors():
        await svc.fork_preflight(parent_graph_id=graph_id, workspace_id=ws_id)
    # FOR SHARE until the row commits: a move of the parent finishes first, and is seen.
    parent = await data_source_repo.get_data_source_orm(session, meta["data_source_id"], lock="share")
    if parent is None or parent.workspace_id != ws_id:
        raise HTTPException(status_code=404, detail="data source not found in workspace")
    ds_id = prefixed_id("dsfork")
    name = body.name if body is not None and body.name else f"Fork {ds_id[-6:]}"
    session.add(fork_row(parent, ds_id=ds_id, name=name, parent_graph_id=graph_id, actor=user.id))
    await session.commit()
    try:
        with _domain_errors():
            fork = await svc.fork_graph(
                parent_graph_id=graph_id, workspace_id=ws_id, actor=user.id,
                tenant_id=meta.get("tenant_id"), data_source_id=ds_id,
            )
    except Exception:
        await drop_managed_data_source(session, ds_id)   # never a data source without its fork
        raise
    await _record_fork_event(session, "created", ws_id, fork["graph_id"], graph_id)
    return fork


@router.get("/graphs/{graph_id}/forks", response_model=List[ForkSummaryResponse])
async def list_forks(
    ws_id: str, graph_id: str,
    limit: int = Query(100, ge=1, le=500),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    claims: PermissionClaims = Depends(get_permission_claims),
    _meta: dict = Depends(graph_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """The graph's direct forks, newest first, those in the trash included, each with the label
    of its data source and, a live one, whether the reader may advance it (``canPublish``)."""
    from sqlalchemy import select

    from backend.app.db.models import WorkspaceDataSourceORM

    forks = await svc.list_forks(graph_id=graph_id, workspace_id=ws_id, limit=limit)
    ids = [f["data_source_id"] for f in forks]
    labels = dict((await session.execute(
        select(WorkspaceDataSourceORM.id, WorkspaceDataSourceORM.label)
        .where(WorkspaceDataSourceORM.id.in_(ids)))).all()) if ids else {}
    for f in forks:
        f["label"] = labels.get(f["data_source_id"])
        if not f.get("deleted_at"):
            f["can_publish"] = await _may_publish(session, ws_id, f["data_source_id"], _user.id, claims)
    await _attach_user_names(session, forks)
    return forks


async def _record_fork_event(session: AsyncSession, verb: str, ws_id: str, graph_id: str,
                             parent_id: str, **details) -> None:
    # After the graphver commit: best-effort, the fork has already moved.
    from backend.app.services.activity import recorder

    await recorder.record_for_request(
        session, f"workspace.versioning.fork_{verb}", workspace_id=ws_id,
        target_type="versioned_graph", target_id=graph_id,
        details={"forkParentGraphId": parent_id, **details}, best_effort=True)


@router.delete("/graphs/{graph_id}", status_code=204)
async def delete_fork(
    ws_id: str, graph_id: str,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Move a fork to the trash, restorable until its purge is queued, and its data source with
    it, after the graph. Only a fork: a data source's graph goes with its data source (409
    ``not_a_fork``)."""
    from backend.app.services.fork_sources import trash_row

    with _domain_errors():
        parent_id = await svc.delete_fork(graph_id=graph_id, workspace_id=ws_id, actor=user.id)
    await trash_row(session, _meta["data_source_id"], user.id)
    await _record_fork_event(session, "deleted", ws_id, graph_id, parent_id)


@router.post("/graphs/{graph_id}/restore", status_code=204)
async def restore_fork(
    ws_id: str, graph_id: str,
    # No graph_in_workspace: it hides the trash. The service scopes the fork to ws_id.
    _user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Bring a trashed fork back, and its data source with it, after the graph. A fork that is not
    in the trash is left as it is."""
    from backend.app.services.fork_sources import restore_row

    with _domain_errors():
        parent_id = await svc.restore_fork(graph_id=graph_id, workspace_id=ws_id)
    meta = await svc.get_graph(graph_id)
    if meta is not None:
        await restore_row(session, meta["data_source_id"])
    if parent_id is not None:
        await _record_fork_event(session, "restored", ws_id, graph_id, parent_id)


@router.post("/graphs/{graph_id}/update-from-parent", response_model=UpdateFromParentResponse,
             responses={202: {"description": "Queued as a job: ``{jobId, graphId, status}``"}})
async def update_from_parent(
    ws_id: str, graph_id: str, body: Optional[UpdateFromParentRequest] = None,
    # It writes the fork's main, as a publish does.
    user: User = Depends(require_publish_or_maker),
    _meta: dict = Depends(graph_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
    ie=Depends(get_import_export_service),
):
    """Take the parent's changes into this fork (its ``graph_id``): one ``sync_parent`` commit,
    and the fork reads the parent at its head from there on. 409 ``fork_update_conflicts`` names
    what both changed (``conflicts``, and ``seeds``: the fork's own values to resolve from), and
    what the update would break of the fork's hierarchy (``kind: structure``); send it again with
    ``resolutions``, for those only (422 ``resolutions_without_conflict``). What it
    writes is judged by the fork's ontology, as every write is (422 ``ontology_violation``). 409
    ``not_a_fork`` for a graph with no parent. One that would
    merge, or delete in its cascades, more than ``SYNC_PUBLISH_MAX_CHANGES`` entities runs as a job
    pinned to the parent's head now: 202 with the job to poll (``GET …/update-jobs/{jobId}``), one
    at a time per fork (409 ``job_active``)."""
    resolutions = body.resolutions if body is not None else None
    cset = await _live_containment_types(session, ws_id, _meta.get("data_source_id"))
    with _domain_errors():
        size = await svc.fork_update_size(fork_graph_id=graph_id, containment_edge_types=cset)
    parent_id = _meta["fork_parent_graph_id"]
    label = await _data_source_label(session, await svc.get_graph(parent_id))
    if size["changes"] > vconfig.SYNC_PUBLISH_MAX_CHANGES:
        with _domain_errors():
            job = await ie.create_fork_update_job(
                workspace_id=ws_id, data_source_id=_meta.get("data_source_id"), graph_id=graph_id,
                actor=user.id, parent_seq=size["parent_seq"], resolutions=resolutions,
                parent_label=label)
        started = await ie.start_fork_job(job["job_id"])
        await _record_fork_event(session, "updated", ws_id, graph_id, parent_id,
                                 parentSeq=size["parent_seq"], jobId=job["job_id"])
        return JSONResponse(status_code=202, content={"jobId": job["job_id"], "graphId": graph_id,
                                                      "status": started})
    rules = await _rules_for_meta(session, ws_id, _meta)
    with _domain_errors():
        # To the parent's head it was sized at: a publish of the parent since is the next update's.
        out = await svc.update_fork_from_parent(
            fork_graph_id=graph_id, actor=user.id, resolutions=resolutions, parent_label=label,
            parent_seq=size["parent_seq"], containment_edge_types=cset, ontology_rules=rules)
    if not out["up_to_date"]:
        await _fork_updated(graph_id, user.id)
        await _record_fork_event(session, "updated", ws_id, graph_id, parent_id,
                                 parentSeq=out["parent_seq"], wrote=out["wrote"])
    return out


async def _data_source_label(session: AsyncSession, meta: Optional[dict]) -> Optional[str]:
    """The label of a graph's data source (``meta``, as ``get_graph`` gives it), or None."""
    from backend.app.db.models import WorkspaceDataSourceORM

    ds_id = (meta or {}).get("data_source_id")
    row = await session.get(WorkspaceDataSourceORM, ds_id) if ds_id else None
    return row.label if row is not None else None


async def _fork_updated(graph_id: str, actor: str) -> None:
    """What an Update from parent that wrote a commit sets off: the fork's canvas reads and its
    views' "data updated" (a fork has no projection of its own to nudge)."""
    await _bump_main_cache(graph_id)
    await _touch_views_data_updated(graph_id, actor)


async def _fork_from_job(job: dict) -> dict:
    """Run a fork's queued job as the route runs it inside the request — a refusal as the HTTP answer
    the route gives — then what it sets off, on every attempt that is not refused. On the versioning
    worker's transfer lane, so a merged
    parent's projection is left to the projection lane (``nudge_projection``); a draft's follow-ups
    have no part in it."""
    if job["jobType"] == "fork_merge":
        return await _fork_merge_from_job(job)
    from backend.app.db.engine import get_async_session
    svc = get_versioning_service()
    try:
        with _domain_errors():
            meta = await svc.get_graph(job["graphId"])
            if meta is None:                            # trashed, or being purged, since queued
                raise HTTPException(status_code=404, detail="graph not found")
            await require_forks_enabled()               # forks turned off since it was queued
            async with get_async_session() as session:
                cset = await _live_containment_types(session, job["workspaceId"], meta.get("data_source_id"))
                rules = await _rules_for_meta(session, job["workspaceId"], meta)
            out = await svc.update_fork_from_parent(
                fork_graph_id=job["graphId"], actor=job["actor"], resolutions=job.get("resolutions"),
                parent_seq=job["parentSeq"], parent_label=job.get("parentLabel"),
                containment_edge_types=cset, ontology_rules=rules)
    except HTTPException as exc:
        return {"error": {"status": exc.status_code, "detail": _bounded_refusal(exc.detail)}}
    # Up to date too: an earlier attempt may have landed the update and died before this ran.
    await _fork_updated(job["graphId"], job["actor"])
    return {"commitId": out["commit_id"], "parentSeq": out["parent_seq"], "wrote": out["wrote"],
            "upToDate": out["up_to_date"]}


async def _fork_merge_from_job(job: dict) -> dict:
    """A fork review's queued merge, of the head it pinned, by the parent's live rules. A review
    already merged — by an earlier attempt at the job, whose worker died before it finished the job —
    answers with that merge, and only what a merge sets off runs again."""
    from backend.app.db.engine import get_async_session
    svc = get_versioning_service()
    graph_id, actor = job["graphId"], job["actor"]
    pr = await svc.get_pr(job["prId"])
    if pr is not None and pr["status"] == "merged":
        commit_id = pr["resulting_commit_id"] or ""
    else:
        try:
            with _domain_errors():
                meta = await svc.get_graph(graph_id)
                if meta is None:                        # trashed, or being purged, since queued
                    raise HTTPException(status_code=404, detail="graph not found")
                await require_forks_enabled()           # forks turned off since it was queued
                async with get_async_session() as session:
                    cset = await _live_containment_types(session, job["workspaceId"], meta.get("data_source_id"))
                    rules = await _rules_for_meta(session, job["workspaceId"], meta)
                    policy = await _drafts_policy_of(session, meta.get("data_source_id"))
                commit_id = await svc.merge_pr(
                    pr_id=job["prId"], actor=actor, message=job["message"], pinned_seq=job["pinnedSeq"],
                    queued=True, containment_edge_types=cset, ontology_rules=rules,
                    self_merge=policy.self_merge, rule=policy.rule)
        except HTTPException as exc:
            return {"error": {"status": exc.status_code, "detail": _bounded_refusal(exc.detail)}}
    await _bump_main_cache(graph_id)
    await _touch_views_data_updated(graph_id, actor)
    await nudge_projection(graph_id)
    return _job_summary(await _publish_answer(svc, graph_id, commit_id))


@router.post("/graphs/{graph_id}/pulls", response_model=OpenPrResponse, status_code=201)
async def open_pull_request(
    ws_id: str, graph_id: str,
    request: Request,
    body: Optional[OpenPrRequest] = None,
    user: User = Depends(requires(_READ, workspace="ws_id")),       # read can propose
    _meta: dict = Depends(graph_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    # A fork's pull request lands in its parent: an API key must cover the
    # parent's data source too, not only the fork's.
    parent_id = _meta.get("fork_parent_graph_id")
    if parent_id:
        parent = await svc.get_graph(parent_id)
        if parent is None:                              # the parent is trashed, or purging
            raise HTTPException(status_code=404, detail="parent graph not found")
        await api_key_auth.hold_to_data_source(
            request, parent.get("data_source_id"), parent.get("workspace_id"),
        )
    with _domain_errors():
        pr_id = await svc.open_pr(
            source_graph_id=graph_id, actor=user.id,
            title=body.title if body else None,
            description=body.description if body else None,
            reviewers=body.reviewers if body else None,
        )
    pr = await svc.get_pr(pr_id) or {"pr_id": pr_id}
    await _tell_review_people(session, "review.requested", ws_id=ws_id, pr=pr, actor=user.id,
                              to=pr.get("reviewers") or ())
    return {"pr_id": pr_id}


@router.get("/graphs/{graph_id}/pulls", response_model=List[PrResponse])
async def list_pull_requests(
    ws_id: str, graph_id: str,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    view_id: Optional[str] = Query(None, alias="viewId"),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """PRs targeting the graph — graph-wide (every view) by default; ``viewId`` narrows to
    PRs raised from that view's drafts (the Data-Source rollup stays the default, unfiltered)."""
    prs = await svc.list_pulls(
        target_graph_id=graph_id, limit=limit, offset=offset, viewer=viewer,
        originating_view_id=view_id)
    await _review_out(svc, session, prs)
    await _attach_user_names(session, prs)
    return prs


@router.get("/pulls/{pr_id}", response_model=PrResponse)
async def get_pull_request(
    ws_id: str, pr_id: str,
    user: User = Depends(requires(_READ, workspace="ws_id")),
    pr: dict = Depends(pr_in_workspace),
    claims: PermissionClaims = Depends(get_permission_claims),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    await _review_out(svc, session, [pr])
    _you(pr, user.id, await _your_groups(user.id, [pr]))
    await _attach_user_names(session, [pr])
    pr["viewer_can"] = await _viewer_can(svc, session, pr, user.id, claims, ws_id)
    return pr


@router.patch("/pulls/{pr_id}", response_model=PrResponse)
async def update_pull_request(
    ws_id: str, pr_id: str, body: UpdatePrRequest,
    _user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    _pr: dict = Depends(pr_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Edit a PR's title/description/reviewers (review metadata)."""
    policy = await _pr_policy(svc, session, _pr)
    with _domain_errors():
        meta = await svc.update_pr(pr_id=pr_id, title=body.title, description=body.description,
                                   reviewers=body.reviewers, actor=_user.id, rule=policy.rule)
    if body.reviewers is not None:
        await _tell_review_people(session, "review.requested", ws_id=ws_id, pr=meta, actor=_user.id,
                                  to=set(body.reviewers) - set(_pr.get("reviewers") or ()))
    await _review_out(svc, session, [meta], policy.rule)
    return meta


@router.get("/pulls/{pr_id}/preview", response_model=MergePreviewResponse)
async def preview_pull_request(
    ws_id: str, pr_id: str,
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _pr: dict = Depends(pr_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
):
    with _domain_errors():
        return await svc.preview_pr(pr_id=pr_id)


@router.get("/pulls/{pr_id}/diff", response_model=DiffVsMainResponse)
async def diff_pull_request(
    ws_id: str, pr_id: str,
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _pr: dict = Depends(pr_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
):
    """Itemised Files Changed for a PR (same computation as ``/preview``, reshaped)."""
    with _domain_errors():
        return await svc.diff_pr(pr_id=pr_id)


@router.get("/pulls/{pr_id}/diff/summary", response_model=DiffSummaryResponse)
async def diff_pull_request_summary(
    ws_id: str, pr_id: str,
    limit: int = Query(200, ge=1, le=1000),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    pr: dict = Depends(pr_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Hierarchical Files Changed for a PR (containment-tree summary)."""
    cset = await _pr_containment_types(svc, session, ws_id, pr)
    with _domain_errors():
        return await svc.diff_pr_summary(pr_id=pr_id, containment_edge_types=cset, limit=limit)


@router.get("/pulls/{pr_id}/diff/children", response_model=DiffChildrenResponse)
async def diff_pull_request_children(
    ws_id: str, pr_id: str,
    container_key: str = Query(..., alias="containerKey"),
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    pr: dict = Depends(pr_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """One group's direct children in a PR's hierarchical diff (lazy-load)."""
    cset = await _pr_containment_types(svc, session, ws_id, pr)
    with _domain_errors():
        return await svc.diff_pr_children(
            pr_id=pr_id, container_key=container_key,
            containment_edge_types=cset, limit=limit, offset=offset)


async def _not_their_own(session: AsyncSession, pr: dict, approver_id: str) -> None:
    """Nobody approves what they opened, or what their draft proposes, through a service account
    they manage or made a key for: the approval would be of their own work (``self_review``, as
    for an author). A key outlives its maker's seat, so leaving the account changes nothing."""
    for principal in dict.fromkeys((pr.get("actor"), pr.get("source_branch_owner"))):
        if is_service_account(principal) and (
                await service_account_repo.is_manager(session, principal, approver_id)
                or await service_account_repo.made_a_key(session, principal, approver_id)):
            raise HTTPException(status_code=403, detail={
                "type": "access_denied", "code": "self_review", "prId": pr.get("pr_id"),
                "message": "You manage the service account that opened this, or made a key for it, "
                           "so someone else approves it",
            })


def _first_refusal(*refusals) -> Optional[str]:
    """The code of the first ``(applies, code)`` refusal that applies, in the order given."""
    return next((code for applies, code in refusals if applies), None)


async def _viewer_can(svc: GraphVersioningService, session: AsyncSession, pr: dict, viewer: str,
                      claims: PermissionClaims, ws_id: str) -> dict:
    """Whether ``viewer`` may approve a review and merge it, with the code a refusal would carry
    (``None`` where they may), decided as the approve and merge routes decide: a settled review
    takes neither; approving needs a person with manage; merging needs manage and publish (or, in
    the Playground, making the graph); and the data source's policy may leave both to someone
    other than whoever opened it."""
    settled = pr.get("status") if pr.get("status") in ("merged", "closed") else None
    policy = await _pr_policy(svc, session, pr)
    opened = pr.get("actor") == viewer
    manages = has_permission(claims, _MANAGE, workspace_id=ws_id)
    approve = _first_refusal(
        (settled is not None, settled),
        (is_service_account(viewer), "person_required"),
        (not manages, "manage_required"),
        (opened and not policy.self_approval, "self_review"))
    if approve is None:
        try:
            await _not_their_own(session, pr, viewer)
        except HTTPException:
            approve = "self_review"
    # A key holds no publish of its own: it merges a draft's review where its owner may publish.
    key = claims.key_scope
    publishes = (key.owner_publishes(ws_id) if key is not None
                 and pr.get("source_graph_id") == pr.get("target_graph_id")
                 else has_permission(claims, _PUBLISH, workspace_id=ws_id))
    # In the Playground, the maker of the graph a review merges into merges it without publish
    # (``require_publish_or_maker``), a draft's review or a fork's.
    publishes = publishes or await _playground_maker_of_graph(svc, session, ws_id, pr.get("target_graph_id"),
                                                              viewer, claims)
    merge = _first_refusal(
        (settled is not None, settled),
        (not manages, "manage_required"),
        (not publishes, "publish_required"),
        (opened and not policy.self_merge, "self_merge"))
    # Anyone who sees a review may discuss it — a person, not a key; someone who manages the data
    # source may also remove what others wrote.
    comment = _first_refusal((is_service_account(viewer), "person_required"))
    # Accepting or rejecting its changes one by one is reviewing it: whoever may approve it, on a
    # draft's review (a fork's merges its committed history whole).
    decide = _first_refusal((pr.get("source_graph_id") != pr.get("target_graph_id"), "fork_review")) or approve
    review = pr.get("review") if isinstance(pr.get("review"), dict) else {}
    holds_verdict = viewer in (pr.get("approved_by") or []) or viewer in (pr.get("stale_approved_by") or []) \
        or any(c.get("by") == viewer for c in review.get("changeRequests") or ())
    return {"approve": approve is None, "merge": merge is None,
            "approveReason": approve, "mergeReason": merge,
            "comment": comment is None, "commentReason": comment, "moderate": manages,
            "decide": decide is None, "decideReason": decide,
            # Asking for changes is deciding them: a draft's review, by whoever may approve it.
            "requestChanges": decide is None, "requestChangesReason": decide,
            "editReviewers": manages and settled is None,
            "withdraw": settled is None and holds_verdict}


@router.post("/pulls/{pr_id}/approve", response_model=PrResponse)
async def approve_pull_request(
    ws_id: str, pr_id: str,
    body: Optional[ApproveRequest] = None,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),     # a manager approves
    _pr: dict = Depends(pr_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    await _not_their_own(session, _pr, user.id)
    policy = await _pr_policy(svc, session, _pr)
    with _domain_errors():
        meta = await svc.approve_pr(pr_id=pr_id, actor=user.id,
                                    expected_head_commit_id=body.expected_head_commit_id if body else None,
                                    self_approval=policy.self_approval, rule=policy.rule)
    await _tell_review_people(session, "review.approved", ws_id=ws_id, pr=meta, actor=user.id,
                              to=_review_authors(meta))
    await _review_out(svc, session, [meta], policy.rule)
    return meta


@router.post("/pulls/{pr_id}/close", response_model=PrResponse)
async def close_pull_request(
    ws_id: str, pr_id: str,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),     # a manager rejects/closes
    _pr: dict = Depends(pr_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    with _domain_errors():
        meta = await svc.close_pr(pr_id=pr_id, actor=user.id)
    await _tell_review_people(session, "review.closed", ws_id=ws_id, pr=meta, actor=user.id,
                              to=_review_people(meta) | _review_authors(meta))
    await _review_out(svc, session, [meta])
    return meta


@router.post("/pulls/{pr_id}/merge", response_model=PublishResponse)
async def merge_pull_request(
    ws_id: str, pr_id: str, body: MergePrRequest,
    background: BackgroundTasks,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),     # only manage may merge into base
    _publisher: User = Depends(require_publish_or_maker),
    _pr: dict = Depends(pr_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
    ie=Depends(get_import_export_service),
):
    """Merge a fork's review into its parent. Only up to date with the parent: 409
    ``not_up_to_date`` (``reason: parent_moved``, ``behind``) until the fork has taken its parent's
    changes (Update from parent). One that changes more than ``SYNC_PUBLISH_MAX_CHANGES`` entities
    is merged by a job instead: 202 with the job to poll, the review ``merging`` until it ends."""
    target = await svc.get_graph(str(_pr["target_graph_id"]))     # judged by the TARGET's ontology
    policy = await _drafts_policy_of(session, (target or {}).get("data_source_id"))
    with _domain_errors():
        if await svc.fork_merge_size(pr_id=pr_id) > vconfig.SYNC_PUBLISH_MAX_CHANGES:
            if not policy.self_merge and user.id == _pr.get("actor"):   # refused now, not by the job
                raise SelfMerge(pr_id)
            return await _queue_fork_merge(ie, workspace_id=ws_id, pr_id=pr_id, actor=user.id,
                                           body=body)
    cset = await _live_containment_types(session, ws_id, (target or {}).get("data_source_id"))
    rules = await _rules_for_meta(session, ws_id, target)
    with _domain_errors():
        commit_id = await svc.merge_pr(
            pr_id=pr_id, actor=user.id, message=body.message, resolutions=body.resolutions,
            containment_edge_types=cset, ontology_rules=rules, self_merge=policy.self_merge,
            rule=policy.rule,
        )
    await _bump_main_cache(str(_pr["target_graph_id"]))            # base advanced — invalidate stale canvas reads now
    await _touch_views_data_updated(str(_pr["target_graph_id"]), user.id)   # views' "data updated" freshness
    background.add_task(project_now, str(_pr["target_graph_id"]))   # base graph advanced; refresh FalkorDB in-process (async)
    return await _publish_answer(svc, str(_pr["target_graph_id"]), commit_id)


# --------------------------------------------------------------------------- #
# Draft -> main merge requests (reviewed publish)                              #
# --------------------------------------------------------------------------- #
@router.get("/reviewers", response_model=List[ReviewerCandidate])
async def list_reviewer_candidates(
    ws_id: str,
    data_source_id: Optional[str] = Query(None, alias="dataSourceId"),
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    session: AsyncSession = Depends(get_db_session),
):
    """Who the caller can ask to review: the workspace's active members, bound directly or
    through a group, whose role here grants manage (approve needs it; workspace admin implies
    it). The caller, who opens the review, too, unless the policy — of ``dataSourceId``, else the
    workspace's — says someone else approves. Never a service account, which never reviews."""
    from backend.app.db.repositories import group_repo, user_repo
    from backend.app.services import drafts_policy
    ws = await _policy_workspace(session, ws_id)
    ds = await _policy_source(session, ws_id, data_source_id) if data_source_id else None
    ids: set = set()
    for b in await _reviewing_bindings(session, ws_id):
        if b.subject_type == "user":
            ids.add(b.subject_id)
        elif b.subject_type == "group":
            ids.update(m.user_id for m in await group_repo.list_group_members(session, b.subject_id))
    policy = (await drafts_policy.load(session, ds.id) if ds is not None
              else await drafts_policy.effective(ws_id, kind=ws.kind))
    if not policy.self_approval:
        ids.discard(user.id)
    idents = await user_repo.get_identities_by_ids(session, sorted(ids))
    people = [{"user_id": uid, "display_name": i["name"] or None, "email": i["email"]}
              for uid, i in idents.items()
              if i["status"] == "active" and not i["deleted"] and not is_service_account(uid)]
    return sorted(people, key=lambda p: (p["display_name"] or p["user_id"]).lower())


async def _reviewing_bindings(session: AsyncSession, ws_id: str) -> list:
    """The workspace's role bindings that let their subjects review: manage (approve needs it), or
    workspace admin, which implies it."""
    from backend.app.db.repositories import binding_repo, permission_repo
    bindings = await binding_repo.list_for_scope(session, scope_type="workspace", scope_id=ws_id)
    role_perms = await permission_repo.get_role_permissions_for_roles(
        session, sorted({b.role_name for b in bindings}))
    return [b for b in bindings if {_MANAGE, "workspace:admin"} & set(role_perms.get(b.role_name, ()))]


async def _reviewer_groups(session: AsyncSession, ws_id: str) -> List[dict]:
    """The groups that can be asked to review here: bound to the workspace with a role that reviews."""
    from backend.app.db.models import GroupORM
    from backend.app.db.repositories import group_repo
    ids = sorted({b.subject_id for b in await _reviewing_bindings(session, ws_id) if b.subject_type == "group"})
    if not ids:
        return []
    groups = (await session.execute(select(GroupORM).where(
        GroupORM.id.in_(ids), GroupORM.deleted_at.is_(None)).order_by(GroupORM.name))).scalars().all()
    counts = await group_repo.count_members_batch(session, [g.id for g in groups])
    return [{"group_id": g.id, "name": g.name, "description": g.description,
             "member_count": counts.get(g.id, 0)} for g in groups]


async def _known_groups(session: AsyncSession, ws_id: str, groups: List[str]) -> None:
    """422 ``unknown_group`` unless each of ``groups`` may be asked to review here."""
    if not groups:
        return
    known = {g["group_id"] for g in await _reviewer_groups(session, ws_id)}
    unknown = [g for g in groups if g not in known]
    if unknown:
        raise HTTPException(status_code=422, detail={
            "type": "unknown_group", "groups": unknown,
            "message": "Only a group that may review here can be asked: "
                       "it is bound to this workspace with a role that manages its data."})


@router.get("/reviewer-groups", response_model=List[ReviewerGroup])
async def list_reviewer_groups(
    ws_id: str,
    _user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    session: AsyncSession = Depends(get_db_session),
):
    """The groups the caller can ask to review: bound to the workspace with a role that grants
    manage (or workspace admin), with how many people are in each. Any member's approval answers
    for their group."""
    return await _reviewer_groups(session, ws_id)


@router.post("/graphs/{graph_id}/branches/{branch_id}/merge-requests",
             response_model=OpenPrResponse, status_code=201)
async def open_merge_request(
    ws_id: str, graph_id: str, branch_id: str,
    body: Optional[OpenMrRequest] = None,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),     # the draft owner raises the MR
    _meta: dict = Depends(graph_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Raise a formal merge request from a per-user draft to its graph's ``main``."""
    groups = list(dict.fromkeys(body.reviewer_groups or ())) if body else []
    await _known_groups(session, ws_id, groups)
    with _domain_errors():
        pr_id = await svc.open_draft_mr(
            graph_id=graph_id, branch_id=branch_id, actor=user.id,
            title=body.title if body else None,
            description=body.description if body else None,
            reviewers=body.reviewers if body else None,
            reviewer_groups=groups,
        )
    pr = await svc.get_pr(pr_id) or {"pr_id": pr_id}
    asked = set(pr.get("reviewers") or ())
    await _tell_asked(session, ws_id=ws_id, pr=pr, actor=user.id,
                      subjects=[("user", u) for u in asked] + [("group", g) for g in groups])
    asked |= await _group_people(session, groups)
    await _tell_draft_people(session, svc, "draft.sent_for_review", ws_id=ws_id, meta=_meta,
                             graph_id=graph_id, branch_id=branch_id, actor=user.id, pr_id=pr_id, skip=asked)
    return {"pr_id": pr_id}


@router.get("/graphs/{graph_id}/merge-requests", response_model=List[PrResponse])
async def list_merge_requests(
    ws_id: str, graph_id: str,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """All merge requests targeting this graph's ``main`` (draft MRs + incoming fork PRs)."""
    prs = await svc.list_pulls(target_graph_id=graph_id, limit=limit, offset=offset, viewer=viewer)
    await _review_out(svc, session, prs)
    await _attach_user_names(session, prs)
    return prs


# --------------------------------------------------------------------------- #
# View- and data-source-scoped PR access (the canvas review layer)             #
# --------------------------------------------------------------------------- #
@router.get("/views/{view_id}/pull-requests", response_model=List[PrResponse])
async def list_view_pull_requests(
    ws_id: str, view_id: str,
    pr_status: Optional[str] = Query(None, alias="status"),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _view: dict = Depends(view_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """PRs raised from this view (matched via the source branch's ``originating_view_id``)."""
    prs = await svc.list_pulls(
        originating_view_id=view_id, status=pr_status, limit=limit, offset=offset, viewer=viewer)
    await _review_out(svc, session, prs)
    await _attach_user_names(session, prs)
    return prs


@router.get("/views/{view_id}/pull-requests/count", response_model=ViewPrCountResponse)
async def count_view_pull_requests(
    ws_id: str, view_id: str,
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    view: dict = Depends(view_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
):
    """Active-PR counts for the view's indicator: ``fromView`` (raised from this view) and
    ``onDataSource`` (against the view's whole data source) — both excluding merged/closed."""
    from_view = await svc.count_pulls(originating_view_id=view_id, active_only=True, viewer=viewer)
    on_ds = 0
    ds = view.get("data_source_id")
    if ds:
        on_ds = await svc.count_pulls(data_source_id=ds, active_only=True, viewer=viewer)
    return {"fromView": from_view, "onDataSource": on_ds}


# --------------------------------------------------------------------------- #
# Drafts and reviews policy                                                    #
# --------------------------------------------------------------------------- #
class DraftsPolicySettings(_ApiModel):
    """One level's own drafts and reviews settings, on a write: a field left out stays as it is,
    and ``"inherit"`` clears it, so the next level's holds (``drafts_policy``)."""
    default_visibility: Optional[Literal["public", "private", "inherit"]] = Field(
        default=None, alias="defaultVisibility")
    levels: Optional[Literal["any", "public_only", "private_only", "inherit"]] = None
    self_approval: Optional[Union[bool, Literal["inherit"]]] = Field(default=None, alias="selfApproval")
    self_merge: Optional[Union[bool, Literal["inherit"]]] = Field(default=None, alias="selfMerge")
    # StrictInt: ``true`` is not 1 approval.
    required_approvals: Optional[Union[Annotated[StrictInt, Field(ge=0, le=10)], Literal["inherit"]]] = Field(
        default=None, alias="requiredApprovals")
    threads_hold: Optional[Union[bool, Literal["inherit"]]] = Field(default=None, alias="threadsHold")


class EffectiveDraftsPolicyModel(_ApiModel):
    default_visibility: str = Field(alias="defaultVisibility")
    levels: str
    self_approval: bool = Field(alias="selfApproval")
    self_merge: bool = Field(alias="selfMerge")
    required_approvals: int = Field(default=0, alias="requiredApprovals")
    threads_hold: bool = Field(default=False, alias="threadsHold")
    sources: Dict[str, str]


class WorkspaceDraftsPolicyResponse(_ApiModel):
    settings: Dict[str, Any]
    effective: EffectiveDraftsPolicyModel


class DataSourceDraftsPolicyResponse(_ApiModel):
    overrides: Dict[str, Any]
    workspace: Dict[str, Any]
    effective: EffectiveDraftsPolicyModel


async def _policy_workspace(session: AsyncSession, ws_id: str):
    from backend.app.db.models import WorkspaceORM
    ws = await session.get(WorkspaceORM, ws_id)
    if ws is None or ws.deleted_at is not None:
        raise HTTPException(status_code=404, detail="workspace not found")
    return ws


async def _policy_source(session: AsyncSession, ws_id: str, data_source_id: str):
    from backend.app.db.models import WorkspaceDataSourceORM
    ds = await session.get(WorkspaceDataSourceORM, data_source_id)
    if ds is None or ds.workspace_id != ws_id or ds.deleted_at is not None:
        raise HTTPException(status_code=404, detail="data source not found in workspace")
    return ds


@contextmanager
def _settings_refusals():
    """A save an old settings endpoint makes through the settings store, refused as the settings
    API refuses it: 403 for a value the caller may not set, 422 for one outside the platform's
    limits or otherwise invalid. Nothing is saved."""
    from backend.app.services.settings import service as settings_service, validate

    try:
        yield
    except validate.SettingNotPermitted as exc:
        raise HTTPException(status_code=403, detail={
            "type": exc.code, "message": str(exc), "denied": exc.denied}) from exc
    except settings_service.InvalidSettings as exc:
        raise HTTPException(status_code=422, detail={
            "type": exc.code, "message": str(exc), "errors": exc.errors}) from exc


def _settings_check(claims: PermissionClaims, ws_id: str):
    """The check an old settings endpoint's save runs: the caller's, as the settings API checks a
    PATCH (``settings.service.checker``)."""
    from backend.app.services.settings import service as settings_service

    return settings_service.checker(settings_service.editor_of(claims, ws_id), ws_id)


async def _record_policy_change(session: AsyncSession, scope: str, before: dict, after: dict,
                                **target) -> None:
    """A real change, once, with what it was and what it became: in the same transaction as the
    change, since both are in this database."""
    from backend.app.services.activity import recorder
    await recorder.record_for_request(
        session, "workspace.versioning.drafts_policy_updated", **target,
        details={"scope": scope, "from": before, "to": after})


class OwnerLeftDraft(_ApiModel):
    graph_id: str = Field(alias="graphId")
    branch_id: str = Field(alias="branchId")
    data_source_id: Optional[str] = Field(default=None, alias="dataSourceId")
    name: Optional[str] = None
    owner: str
    visibility: str
    status: str
    updated_at: str = Field(alias="updatedAt")
    user_names: Dict[str, str] = Field(default_factory=dict, alias="userNames")


@router.get("/drafts/owner-left", response_model=List[OwnerLeftDraft])
async def list_drafts_whose_owner_left(
    ws_id: str,
    limit: int = Query(200, ge=1, le=1000),
    _admin: User = Depends(requires("workspace:admin", workspace="ws_id")),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """The workspace's open drafts whose owner has left it (their account is gone or not active,
    or they no longer read its data sources), for a workspace admin to hand on: where each is, its
    name, owner, level and status — never what it holds. The latest changed first."""
    left = await _owners_who_left(session, ws_id, await svc.draft_owners(workspace_id=ws_id))
    drafts = await svc.drafts_owned_by(workspace_id=ws_id, owners=sorted(left), limit=limit)
    await _attach_user_names(session, drafts)
    return drafts


@router.get("/drafts-policy", response_model=WorkspaceDraftsPolicyResponse,
             deprecated=True, dependencies=[Depends(_superseded_by("/api/v1/{ws_id}/versioning/settings"))])
async def get_workspace_drafts_policy(
    ws_id: str,
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    session: AsyncSession = Depends(get_db_session),
):
    """The workspace's own drafts and reviews settings, and the policy its data sources start
    from: the level a new draft starts at, the levels it may have, and whether a review's opener
    may approve and merge it."""
    await _policy_workspace(session, ws_id)
    return await _workspace_policy(session, ws_id)


async def _workspace_policy(session: AsyncSession, ws_id: str) -> dict:
    from backend.app.db.models import WorkspaceORM
    from backend.app.services import drafts_policy
    ws = await session.get(WorkspaceORM, ws_id)
    return {"settings": await drafts_policy.own(session, "workspace", ws_id),
            "effective": (await drafts_policy.effective(ws_id, kind=getattr(ws, "kind", None))).as_dict()}


@router.put("/drafts-policy", response_model=WorkspaceDraftsPolicyResponse,
             deprecated=True, dependencies=[Depends(_superseded_by("/api/v1/{ws_id}/versioning/settings"))])
async def put_workspace_drafts_policy(
    ws_id: str, body: DraftsPolicySettings,
    _user: User = Depends(requires("workspace:admin", workspace="ws_id")),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
):
    """Set the workspace's drafts and reviews policy (workspace admins). A data source's own
    override still wins. A change is saved through the settings store and recorded in the
    activity log; drafts already open keep their level."""
    from backend.app.services import drafts_policy
    ws = await _policy_workspace(session, ws_id)

    async def record(s: AsyncSession, before: dict, after: dict) -> None:
        await _record_policy_change(s, "workspace", before, after, workspace_id=ws_id,
                                    target_type="workspace", target_id=ws_id, target_label=ws.name)

    with _settings_refusals():
        await drafts_policy.save(session, "workspace", ws_id, drafts_policy.changes_from(body),
                                 actor=_user.id, record=record,
                                 check=_settings_check(claims, ws_id))
    return await _workspace_policy(session, ws_id)


async def _source_policy(session: AsyncSession, ws_id: str, ds) -> dict:
    """A data source's own settings (a fork's: its root's, which it follows), its workspace's, and
    what holds for it."""
    from backend.app.services import drafts_policy, fork_sources
    root = await fork_sources.governing_row(session, ds)
    return {"overrides": await drafts_policy.own(session, "graph", root.id),
            "workspace": await drafts_policy.own(session, "workspace", ws_id),
            "effective": (await drafts_policy.load(session, ds.id)).as_dict()}


@router.get("/data-sources/{data_source_id}/drafts-policy", response_model=DataSourceDraftsPolicyResponse,
             deprecated=True, dependencies=[Depends(_superseded_by("/api/v1/{ws_id}/versioning/graphs/{graph_id}/settings"))])
async def get_data_source_drafts_policy(
    ws_id: str, data_source_id: str,
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    session: AsyncSession = Depends(get_db_session),
):
    """A data source's drafts and reviews policy: its own overrides, its workspace's settings, and
    what holds for it, with the level each field came from."""
    ds = await _policy_source(session, ws_id, data_source_id)
    await _policy_workspace(session, ws_id)
    return await _source_policy(session, ws_id, ds)


@router.put("/data-sources/{data_source_id}/drafts-policy", response_model=DataSourceDraftsPolicyResponse,
             deprecated=True, dependencies=[Depends(_superseded_by("/api/v1/{ws_id}/versioning/graphs/{graph_id}/settings"))])
async def put_data_source_drafts_policy(
    ws_id: str, data_source_id: str, body: DraftsPolicySettings,
    _user: User = Depends(requires("workspace:admin", workspace="ws_id")),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
):
    """Override the workspace's drafts and reviews policy for one data source (workspace admins),
    field by field; ``"inherit"`` goes back to the workspace's. A change is saved through the
    settings store and recorded once."""
    from backend.app.services import drafts_policy, fork_sources
    from backend.app.services.activity import recorder
    ds = await _policy_source(session, ws_id, data_source_id)
    await _policy_workspace(session, ws_id)
    changes = drafts_policy.changes_from(body)
    if ds.fork_of_data_source_id:
        # A fork's policy is its parent's: 409 for a change of it.
        governing = fork_sources.governing(ds)
        drafts_policy.apply(ds, changes)
        await fork_sources.follow_parent(session, ds, governing)
    else:
        async def record(s: AsyncSession, before: dict, after: dict) -> None:
            await _record_policy_change(s, "data_source", before, after,
                                        **recorder.data_source_target(ds))

        # Written through to the old columns of the data source and of its forks.
        with _settings_refusals():
            await drafts_policy.save(session, "graph", ds.id, changes, actor=_user.id,
                                     record=record, check=_settings_check(claims, ws_id))
    return await _source_policy(session, ws_id, ds)


@router.get("/data-sources/{data_source_id}/pull-requests", response_model=List[PrResponse])
async def list_data_source_pull_requests(
    ws_id: str, data_source_id: str,
    pr_status: Optional[str] = Query(None, alias="status"),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """All PRs against a data source (every view on it). ``status=open`` lists every PR not yet
    merged or closed (the review inbox). Tenant-isolated: the data source's graph must live in
    ``ws_id``."""
    g = await svc.get_graph_by_data_source(data_source_id)
    if g is None or g["workspace_id"] != ws_id:
        raise HTTPException(status_code=404, detail="data source not found in workspace")
    prs = await svc.list_pulls(
        data_source_id=data_source_id, status=pr_status, limit=limit, offset=offset, viewer=viewer)
    await _review_out(svc, session, prs)
    await _attach_user_names(session, prs)
    return prs


# --------------------------------------------------------------------------- #
# The review inbox: a workspace's reviews in the queues the reader works by    #
# --------------------------------------------------------------------------- #
InboxQueue = Literal["needs_review", "waiting", "sent_back", "ready", "open", "done"]


class ReviewInboxCountsResponse(_ApiModel):
    #: Reviews in each queue, and how many of them are unread.
    counts: Dict[str, int]
    unread: Dict[str, int]
    #: More live reviews than the inbox reads at once: the oldest are left out.
    capped: bool


class ReviewInboxResponse(ReviewInboxCountsResponse):
    queue: str
    items: List[PrResponse]
    total: int


async def _inbox(svc: GraphVersioningService, session: AsyncSession, ws_id: str, viewer: Viewer,
                 rules: Dict[Optional[str], Any], **kw) -> dict:
    async def rule_of(ds: Optional[str]):
        if ds not in rules:
            rules[ds] = (await _drafts_policy_of(session, ds)).rule
        return rules[ds]
    with _domain_errors():
        return await svc.review_inbox(workspace_id=ws_id, viewer=viewer, rule_of=rule_of, **kw)


@router.get("/review-inbox", response_model=ReviewInboxResponse)
async def review_inbox(
    ws_id: str,
    queue: InboxQueue = Query("needs_review"),
    q: Optional[str] = Query(None, max_length=200),
    data_source_id: Optional[str] = Query(None, alias="dataSourceId", max_length=200),
    author: Optional[str] = Query(None, max_length=200),
    sort: Literal["activity", "created"] = Query("activity"),
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    user: User = Depends(requires(_READ, workspace="ws_id")),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """The workspace's reviews the reader may see, in the queues they work by: ``needs_review``
    (asked of them, and not reviewed as it is now), their own — ``waiting``, ``sent_back``,
    ``ready`` — ``open`` (every live review) and ``done`` (merged or closed). Each queue's count and
    unread count; a page of the one asked for, filtered by ``q``, ``dataSourceId`` and ``author``,
    by last activity or by when it was opened."""
    rules: Dict[Optional[str], Any] = {}
    out = await _inbox(svc, session, ws_id, viewer, rules, queue=queue, q=q, data_source_id=data_source_id,
                       author=author, sort=sort, limit=limit, offset=offset)
    mine = await _your_groups(user.id, out["items"])
    for it in out["items"]:
        ds = it.get("target_data_source_id")
        if ds not in rules:
            rules[ds] = (await _drafts_policy_of(session, ds)).rule
        await _review_out(svc, session, [it], rules[ds])
        _you(it, user.id, mine)
    await _attach_user_names(session, out["items"])
    return out


@router.get("/review-inbox/counts", response_model=ReviewInboxCountsResponse)
async def review_inbox_counts(
    ws_id: str,
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Each queue's count and unread count, no rows: what the Reviews badge shows."""
    return await _inbox(svc, session, ws_id, viewer, {}, limit=0)


@router.post("/merge-requests/{pr_id}/seen", status_code=204)
@router.post("/pulls/{pr_id}/seen", status_code=204)
async def mark_review_seen(
    ws_id: str, pr_id: str,
    user: User = Depends(requires(_READ, workspace="ws_id")),
    _pr: dict = Depends(pr_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """The reader looked at a review: what others did on it until now is read — in the inbox, and
    their notifications of it."""
    with _domain_errors():
        await svc.mark_review_seen(pr_id=pr_id, user_id=user.id)
    await notification_repo.mark_read_for_resource(session, user.id, resource_type="review", resource_id=pr_id)
    return Response(status_code=204)


@router.get("/merge-requests/{pr_id}", response_model=PrResponse)
async def get_merge_request(
    ws_id: str, pr_id: str,
    user: User = Depends(requires(_READ, workspace="ws_id")),
    pr: dict = Depends(pr_in_workspace),
    claims: PermissionClaims = Depends(get_permission_claims),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    await _review_out(svc, session, [pr])
    _you(pr, user.id, await _your_groups(user.id, [pr]))
    await _attach_user_names(session, [pr])
    pr["viewer_can"] = await _viewer_can(svc, session, pr, user.id, claims, ws_id)
    return pr


@router.patch("/merge-requests/{pr_id}", response_model=PrResponse)
async def update_merge_request(
    ws_id: str, pr_id: str, body: UpdatePrRequest,
    _user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    _pr: dict = Depends(pr_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Edit a merge request's title/description/reviewers (review metadata)."""
    policy = await _pr_policy(svc, session, _pr)
    with _domain_errors():
        meta = await svc.update_pr(pr_id=pr_id, title=body.title, description=body.description,
                                   reviewers=body.reviewers, actor=_user.id, rule=policy.rule)
    if body.reviewers is not None:
        await _tell_review_people(session, "review.requested", ws_id=ws_id, pr=meta, actor=_user.id,
                                  to=set(body.reviewers) - set(_pr.get("reviewers") or ()))
    await _review_out(svc, session, [meta], policy.rule)
    return meta


def _asked(pr: dict) -> set:
    """Who a review asks, as ``(type, id)``."""
    review = pr.get("review") if isinstance(pr.get("review"), dict) else {}
    return {(r["type"], r["id"]) for r in review.get("reviewers") or ()} | {
        ("user", u) for u in pr.get("reviewers") or ()}


async def _tell_asked(session: AsyncSession, *, ws_id: str, pr: dict, actor: str,
                      subjects: Iterable[tuple]) -> None:
    """Tell the people asked to review, and the members of the groups asked (``review.requested``)."""
    subjects = list(subjects)
    people = {i for t, i in subjects if t == "user"}
    people |= await _group_people(session, [i for t, i in subjects if t == "group"])
    if people:
        await _tell_review_people(session, "review.requested", ws_id=ws_id, pr=pr, actor=actor, to=people)


@router.put("/merge-requests/{pr_id}/reviewers", response_model=PrResponse)
@router.put("/pulls/{pr_id}/reviewers", response_model=PrResponse)
async def set_reviewers(
    ws_id: str, pr_id: str, body: ReviewersRequest,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    _pr: dict = Depends(pr_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Who reviews a review: the people and groups asked. Those newly asked are told; a group's
    members are (``review.requested``). A group asked must be one that may review here
    (``GET /reviewer-groups``), unless it was asked already: 422 ``unknown_group``."""
    before = _asked(_pr)
    await _known_groups(session, ws_id, [g for g in dict.fromkeys(body.groups or ()) if ("group", g) not in before])
    policy = await _pr_policy(svc, session, _pr)
    with _domain_errors():
        meta = await svc.update_pr(pr_id=pr_id, reviewers=body.users, reviewer_groups=body.groups,
                                   actor=user.id, rule=policy.rule)
    await _tell_asked(session, ws_id=ws_id, pr=meta, actor=user.id, subjects=_asked(meta) - before)
    await _attach_user_names(session, [meta])
    await _review_out(svc, session, [meta], policy.rule)
    return meta


@router.post("/merge-requests/{pr_id}/reviewers/re-request", response_model=PrResponse)
@router.post("/pulls/{pr_id}/reviewers/re-request", response_model=PrResponse)
async def re_request_reviewers(
    ws_id: str, pr_id: str, body: ReRequestRequest,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    _pr: dict = Depends(pr_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Ask people and groups already asked to review again: the review is back in their queue
    until they review it again, and they are told (a group's members are)."""
    policy = await _pr_policy(svc, session, _pr)
    with _domain_errors():
        meta = await svc.re_request(pr_id=pr_id, users=body.users, groups=body.groups, actor=user.id)
    await _tell_asked(session, ws_id=ws_id, pr=meta, actor=user.id,
                      subjects=[("user", u) for u in body.users] + [("group", g) for g in body.groups])
    await _attach_user_names(session, [meta])
    await _review_out(svc, session, [meta], policy.rule)
    return meta


@router.get("/merge-requests/{pr_id}/events", response_model=ReviewEventsResponse)
@router.get("/pulls/{pr_id}/events", response_model=ReviewEventsResponse)
async def list_review_events(
    ws_id: str, pr_id: str,
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _pr: dict = Depends(pr_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """A review's history, oldest first, with the names of the people and groups in it."""
    from backend.app.db.models import GroupORM
    with _domain_errors():
        events = await svc.review_events(pr_id=pr_id)
    people = {e["actor"] for e in events if e.get("actor")} | {
        x["id"] for e in events for x in e.get("subjects") or () if x.get("type") == "user"}
    groups = {x["id"] for e in events for x in e.get("subjects") or () if x.get("type") == "group"} | {
        g for e in events for g in e.get("groups") or ()}
    resolved = await resolve_user_ids(session, people) if people else {}
    group_names = dict((await session.execute(select(GroupORM.id, GroupORM.name).where(
        GroupORM.id.in_(sorted(groups))))).all()) if groups else {}
    return {"events": events, "user_names": {u: d for u, (d, _e) in resolved.items() if d},
            "group_names": group_names}


@router.get("/merge-requests/{pr_id}/preview", response_model=MergePreviewResponse)
async def preview_merge_request_endpoint(
    ws_id: str, pr_id: str,
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _pr: dict = Depends(pr_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
):
    with _domain_errors():
        return await svc.preview_mr(mr_id=pr_id)


@router.get("/merge-requests/{pr_id}/diff", response_model=DiffVsMainResponse)
async def diff_merge_request(
    ws_id: str, pr_id: str,
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _pr: dict = Depends(pr_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
):
    """Itemised Files Changed for a merge request (same computation as ``/preview``)."""
    with _domain_errors():
        return await svc.diff_pr(pr_id=pr_id)


@router.get("/merge-requests/{pr_id}/diff/summary", response_model=DiffSummaryResponse)
async def diff_merge_request_summary(
    ws_id: str, pr_id: str,
    limit: int = Query(200, ge=1, le=1000),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    pr: dict = Depends(pr_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Hierarchical Files Changed for a merge request — containment-tree summary (top-level
    groups + global counts + entityType impact). Children load via ``/diff/children``."""
    cset = await _pr_containment_types(svc, session, ws_id, pr)
    with _domain_errors():
        return await svc.diff_pr_summary(pr_id=pr_id, containment_edge_types=cset, limit=limit)


@router.get("/merge-requests/{pr_id}/diff/children", response_model=DiffChildrenResponse)
async def diff_merge_request_children(
    ws_id: str, pr_id: str,
    container_key: str = Query(..., alias="containerKey"),
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    pr: dict = Depends(pr_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """One group's direct children in a merge request's hierarchical diff (lazy-load)."""
    cset = await _pr_containment_types(svc, session, ws_id, pr)
    with _domain_errors():
        return await svc.diff_pr_children(
            pr_id=pr_id, container_key=container_key,
            containment_edge_types=cset, limit=limit, offset=offset)


@router.post("/merge-requests/{pr_id}/approve", response_model=PrResponse)
async def approve_merge_request(
    ws_id: str, pr_id: str,
    body: Optional[ApproveRequest] = None,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    _pr: dict = Depends(pr_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    await _not_their_own(session, _pr, user.id)
    policy = await _pr_policy(svc, session, _pr)
    with _domain_errors():
        meta = await svc.approve_pr(pr_id=pr_id, actor=user.id,
                                    expected_head_commit_id=body.expected_head_commit_id if body else None,
                                    self_approval=policy.self_approval, rule=policy.rule)
    await _tell_review_people(session, "review.approved", ws_id=ws_id, pr=meta, actor=user.id,
                              to=_review_authors(meta))
    await _review_out(svc, session, [meta], policy.rule)
    return meta


@router.post("/merge-requests/{pr_id}/close", response_model=PrResponse)
async def close_merge_request(
    ws_id: str, pr_id: str,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    _pr: dict = Depends(pr_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    with _domain_errors():
        meta = await svc.close_pr(pr_id=pr_id, actor=user.id)
    await _tell_review_people(session, "review.closed", ws_id=ws_id, pr=meta, actor=user.id,
                              to=_review_people(meta) | _review_authors(meta))
    await _review_out(svc, session, [meta])
    return meta


class RequestChangesRequest(_ApiModel):
    reason: Optional[str] = Field(default=None, max_length=2000)
    # The source head the reviewer saw: 409 head_moved when the draft has moved on since.
    expected_head_commit_id: Optional[str] = Field(default=None, alias="expectedHeadCommitId")


@router.post("/merge-requests/{pr_id}/request-changes", response_model=PrResponse)
async def request_changes_on_merge_request(
    ws_id: str, pr_id: str, body: RequestChangesRequest,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    claims: PermissionClaims = Depends(get_permission_claims),
    _pr: dict = Depends(pr_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Send a draft's review back to its author: it does not merge until the draft changes, or
    until this reviewer withdraws the request (``DELETE``). Whoever may decide its changes may; the
    draft's people are told, with a link to the review."""
    can = await _viewer_can(svc, session, _pr, user.id, claims, ws_id)
    if not can["decide"]:
        raise HTTPException(status_code=403, detail={"type": can["decideReason"] or "forbidden",
                                                     "message": "You can't send this review back."})
    policy = await _pr_policy(svc, session, _pr)
    with _domain_errors():
        meta = await svc.request_changes(pr_id=pr_id, actor=user.id, reason=body.reason,
                                         expected_head_commit_id=body.expected_head_commit_id, rule=policy.rule)
    await _review_out(svc, session, [meta], policy.rule)
    target = str(_pr["target_graph_id"])
    await _tell_draft_people(session, svc, "review.changes_requested", ws_id=ws_id,
                             meta=await svc.get_graph(target) or {}, graph_id=target,
                             branch_id=str(_pr["source_branch_id"]), actor=user.id, pr_id=pr_id)
    return meta


@router.delete("/merge-requests/{pr_id}/request-changes", response_model=PrResponse)
async def withdraw_changes_request(
    ws_id: str, pr_id: str,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    _pr: dict = Depends(pr_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Withdraw a request for changes: the reviewer who made it."""
    policy = await _pr_policy(svc, session, _pr)
    with _domain_errors():
        meta = await svc.withdraw_changes_request(pr_id=pr_id, actor=user.id, rule=policy.rule)
    await _review_out(svc, session, [meta], policy.rule)
    return meta


class SubmitReviewRequest(_ApiModel):
    verdict: Literal["approve", "request_changes", "comment"]
    # The summary: what the reviewer thinks, beside the changes they accepted, rejected and discussed.
    body: Optional[str] = Field(default=None, max_length=10_000)
    # The source head the reviewer saw: 409 head_moved when the draft has moved on since.
    expected_head_commit_id: Optional[str] = Field(default=None, alias="expectedHeadCommitId")


_VERDICT_NEEDS = {"approve": ("approve", "approveReason"),
                  "request_changes": ("requestChanges", "requestChangesReason"),
                  "comment": ("comment", "commentReason")}


@router.post("/merge-requests/{pr_id}/reviews", response_model=PrResponse)
@router.post("/pulls/{pr_id}/reviews", response_model=PrResponse)
async def submit_review(
    ws_id: str, pr_id: str, body: SubmitReviewRequest,
    user: User = Depends(requires(_READ, workspace="ws_id")),
    claims: PermissionClaims = Depends(get_permission_claims),
    _pr: dict = Depends(pr_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Give your review: a verdict — ``approve``, ``request_changes`` (a draft's review goes back
    to its author until the draft changes) or ``comment`` (feedback, with a summary) — and a summary.
    It replaces your earlier verdict. Each verdict needs what its own action does (``viewerCan``):
    approving, a manager who may approve it; asking for changes, whoever may decide its changes;
    commenting, a person. Asking for changes tells the draft's people."""
    can = await _viewer_can(svc, session, _pr, user.id, claims, ws_id)
    allowed, reason = _VERDICT_NEEDS[body.verdict]
    if not can[allowed]:
        raise HTTPException(status_code=403, detail={"type": can[reason] or "forbidden",
                                                     "message": "You can't give this verdict on this review."})
    if body.verdict == "comment" and not (body.body or "").strip():
        raise HTTPException(status_code=422, detail={"type": "summary_required",
                                                     "message": "Say what your comment is."})
    if body.verdict == "approve":
        await _not_their_own(session, _pr, user.id)
    policy = await _pr_policy(svc, session, _pr)
    with _domain_errors():
        meta = await svc.submit_review(pr_id=pr_id, actor=user.id, verdict=body.verdict, body=body.body,
                                       expected_head_commit_id=body.expected_head_commit_id,
                                       self_approval=policy.self_approval, rule=policy.rule)
    if body.verdict in ("approve", "comment"):
        await _tell_review_people(session, f"review.{'approved' if body.verdict == 'approve' else 'commented'}",
                                  ws_id=ws_id, pr=meta, actor=user.id, to=_review_authors(meta), body=body.body)
    if body.verdict == "request_changes":
        target = str(_pr["target_graph_id"])
        await _tell_draft_people(session, svc, "review.changes_requested", ws_id=ws_id,
                                 meta=await svc.get_graph(target) or {}, graph_id=target,
                                 branch_id=str(_pr["source_branch_id"]), actor=user.id, pr_id=pr_id)
    await _review_out(svc, session, [meta], policy.rule)
    _you(meta, user.id, await _your_groups(user.id, [meta]))
    return meta


@router.delete("/merge-requests/{pr_id}/reviews/mine", response_model=PrResponse)
@router.delete("/pulls/{pr_id}/reviews/mine", response_model=PrResponse)
async def withdraw_my_review(
    ws_id: str, pr_id: str,
    user: User = Depends(requires(_READ, workspace="ws_id")),
    _pr: dict = Depends(pr_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Take back your verdict — your approval, or your request for changes."""
    policy = await _pr_policy(svc, session, _pr)
    with _domain_errors():
        meta = await svc.withdraw_review(pr_id=pr_id, actor=user.id, rule=policy.rule)
    await _review_out(svc, session, [meta], policy.rule)
    _you(meta, user.id, await _your_groups(user.id, [meta]))
    return meta


@router.post("/merge-requests/{pr_id}/discard-rejected")
async def discard_rejected_changes(
    ws_id: str, pr_id: str,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    _pr: dict = Depends(pr_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Discard what a draft's review rejected from the draft, as one restore commit — its author
    taking the review's answer — and with it what holds those changes together (``implied``)."""
    if _pr.get("source_graph_id") != _pr.get("target_graph_id"):
        raise HTTPException(status_code=422, detail={"type": "fork_review", "message": "A fork's review has no rejected changes to discard."})
    cset = await _pr_containment_types(svc, session, ws_id, _pr)
    with _tree_errors():
        return await svc.discard_rejected(pr_id=pr_id, actor=user.id, containment_edge_types=cset)


@router.post("/merge-requests/{pr_id}/merge", response_model=PublishResponse)
async def merge_merge_request(
    ws_id: str, pr_id: str, body: MergePrRequest,
    background: BackgroundTasks,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    _publisher: User = Depends(require_publish_or_maker),
    claims: PermissionClaims = Depends(get_permission_claims),
    _pr: dict = Depends(pr_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
    ie=Depends(get_import_export_service),
):
    """Merge a merge request. A draft that changes more than ``SYNC_PUBLISH_MAX_CHANGES``
    entities is merged by a job instead: 202 with the job to poll, as for publish; so is a fork's
    review that does (``…/pulls/{id}/merge``), which merges only up to date with its parent. An API
    key merges a draft's review where its owner may publish (``require_publish``), never a fork's;
    in the Playground, the graph's maker merges without publish (``require_publish_or_maker``)."""
    target, source = str(_pr["target_graph_id"]), _pr.get("source_branch_id")
    if claims.key_scope is not None and _pr.get("source_graph_id") != target:     # a fork's review
        raise api_key_errors.key_forbidden(
            "api_key_not_allowed", "A fork's review cannot be merged with an API key.")
    policy = await _pr_policy(svc, session, _pr)
    partial = body.mode == "accepted"
    if source and not partial and await svc.branch_change_count(
            graph_id=target, branch_id=str(source)) > vconfig.SYNC_PUBLISH_MAX_CHANGES:
        with _domain_errors():
            await svc.refuse_if_rejected(pr_id=pr_id)       # refused now, not by the job
            if not policy.self_merge and user.id == _pr.get("actor"):   # refused now, not by the job
                raise SelfMerge(pr_id)
            return await _queue_publish(ie, workspace_id=ws_id, meta=await svc.get_graph(target),
                                        graph_id=target, branch_id=str(source), actor=user.id,
                                        body=body, merge_request_id=pr_id)
    if _pr.get("source_graph_id") != target:                             # a fork's review
        with _domain_errors():
            if await svc.fork_merge_size(pr_id=pr_id) > vconfig.SYNC_PUBLISH_MAX_CHANGES:
                if not policy.self_merge and user.id == _pr.get("actor"):
                    raise SelfMerge(pr_id)
                return await _queue_fork_merge(ie, workspace_id=ws_id, pr_id=pr_id, actor=user.id,
                                               body=body)
    cset = await _pr_containment_types(svc, session, ws_id, _pr)
    rules = await _pr_ontology_rules(svc, session, ws_id, _pr)
    identity = await _node_identity_for_meta(session, await svc.get_graph(target))
    with _domain_errors():
        commit_id = await svc.merge_mr(
            mr_id=pr_id, actor=user.id, message=body.message, resolutions=body.resolutions,
            containment_edge_types=cset, ontology_rules=rules, node_identity=identity,
            self_merge=policy.self_merge, mode=body.mode, rule=policy.rule,
        )
    await _bump_main_cache(str(_pr["target_graph_id"]))            # target advanced — invalidate stale canvas reads now
    await _touch_views_data_updated(str(_pr["target_graph_id"]), user.id)   # views' "data updated" freshness
    _src_branch = _pr.get("source_branch_id")
    if partial and ((await svc.get_pr(pr_id)) or {}).get("merged_via") == "review_partial":
        # Merged in part: the draft stays open with the rest — its views and layout go live with
        # its last part, and its people hear it is back for another review. Asked to, what was
        # rejected leaves the draft too (best-effort: the merge stands either way).
        if body.discard_rejected:
            try:
                await svc.discard_rejected(pr_id=pr_id, actor=user.id, containment_edge_types=cset)
            except Exception:  # noqa: BLE001 — the merge landed; the rejected changes stay on the draft
                logger.warning("discarding the rejected changes of %s failed", pr_id, exc_info=True)
        await _tell_draft_people(session, svc, "draft.returned", ws_id=ws_id,
                                 meta=await svc.get_graph(target) or {}, graph_id=target,
                                 branch_id=str(_src_branch), actor=user.id, pr_id=pr_id)
        background.add_task(project_now, target)
        return await _publish_answer(svc, target, commit_id)
    # The merged draft — fold its layout overlay into the published view
    await _promote_view_layout_overlay(str(_src_branch) if _src_branch else None, user.id)
    told: set = set()
    if _src_branch and _pr.get("source_graph_id") == target:                 # a draft's, not a fork's
        told = await _tell_draft_people(session, svc, "draft.published", ws_id=ws_id,
                                        meta=await svc.get_graph(target) or {}, graph_id=target,
                                        branch_id=str(_src_branch), actor=user.id)
    merged = await svc.get_pr(pr_id)
    if merged:
        await _tell_review_people(session, "review.merged", ws_id=ws_id, pr=merged, actor=user.id,
                                  to=_review_people(merged) - told)
    background.add_task(project_now, str(_pr["target_graph_id"]))   # target graph advanced; refresh FalkorDB in-process (async)
    return await _publish_answer(svc, target, commit_id)


# --------------------------------------------------------------------------- #
# A review's discussion: threads on a change (or one field of it), or on the  #
# review as a whole — replies, resolve, people mentioned                       #
# --------------------------------------------------------------------------- #
class PostCommentRequest(_ApiModel):
    body: str = Field(max_length=10_000)
    entity_id: Optional[str] = Field(default=None, alias="entityId", max_length=512)
    path: Optional[str] = Field(default=None, max_length=512)
    thread_id: Optional[str] = Field(default=None, alias="threadId", max_length=64)
    mentions: List[str] = Field(default_factory=list, max_length=20)


class EditCommentRequest(_ApiModel):
    body: str = Field(max_length=10_000)


def get_review_comments():
    from backend.app.services.versioning.review_comments import ReviewComments
    return ReviewComments()


@contextmanager
def _comment_errors():
    from backend.app.services.versioning.review_comments import CommentRefused, NotYours
    try:
        yield
    except NotYours as exc:
        raise HTTPException(status_code=403, detail={"type": "not_yours", "message": str(exc)})
    except CommentRefused as exc:
        raise HTTPException(status_code=422, detail={"type": "comment_refused", "message": str(exc)})


async def _named(session: AsyncSession, items: List[dict]) -> Dict[str, str]:
    """Authors and mentioned people by name, for a page of threads."""
    ids = {i["author"] for i in items} | {m for i in items for m in i.get("mentions") or ()}
    ids |= {r["author"] for i in items for r in i.get("replies") or ()}
    ids |= {i["resolvedBy"] for i in items if i.get("resolvedBy")}
    resolved = await resolve_user_ids(session, ids) if ids else {}
    return {uid: disp for uid, (disp, _email) in resolved.items() if disp}


async def _workspace_people(session: AsyncSession, ws_id: str) -> List[dict]:
    """Who can be mentioned: the workspace's active people, bound directly or through a group."""
    from backend.app.db.repositories import binding_repo, group_repo, user_repo
    ids: set = set()
    for b in await binding_repo.list_for_scope(session, scope_type="workspace", scope_id=ws_id):
        if b.subject_type == "user":
            ids.add(b.subject_id)
        elif b.subject_type == "group":
            ids.update(m.user_id for m in await group_repo.list_group_members(session, b.subject_id))
    idents = await user_repo.get_identities_by_ids(session, sorted(ids))
    people = [{"user_id": uid, "display_name": i["name"] or None, "email": i["email"]}
              for uid, i in idents.items()
              if i["status"] == "active" and not i["deleted"] and not is_service_account(uid)]
    return sorted(people, key=lambda p: (p["display_name"] or p["user_id"]).lower())


@router.get("/merge-requests/{pr_id}/comments")
async def list_review_comments(
    ws_id: str, pr_id: str,
    entity_id: Optional[str] = Query(None, alias="entityId", max_length=512),
    general: bool = Query(False, description="Only threads on the review as a whole"),
    thread_id: Optional[str] = Query(None, alias="threadId", max_length=64),
    state: Literal["open", "resolved", "all"] = Query("all"),
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _pr: dict = Depends(pr_in_workspace),
    comments=Depends(get_review_comments),
    session: AsyncSession = Depends(get_db_session),
):
    """A review's threads, newest first, each with its replies in order — on one change, on the
    review as a whole, or all; ``outdated`` where the change was edited since."""
    with _comment_errors():
        page = await comments.threads(pr_id=pr_id, entity_id=entity_id, general=general, thread_id=thread_id,
                                      state=state, offset=offset, limit=limit)
    return {**page, "userNames": await _named(session, page["threads"])}


@router.get("/merge-requests/{pr_id}/comments/counts")
async def count_review_comments(
    ws_id: str, pr_id: str,
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _pr: dict = Depends(pr_in_workspace),
    comments=Depends(get_review_comments),
):
    """Threads per change (open and in all) and on the review — what a change list badges."""
    return await comments.counts(pr_id=pr_id)


@router.get("/merge-requests/{pr_id}/comments/people", response_model=List[ReviewerCandidate])
async def review_comment_people(
    ws_id: str, pr_id: str,
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _pr: dict = Depends(pr_in_workspace),
    session: AsyncSession = Depends(get_db_session),
):
    """Who can be mentioned in this review's discussion."""
    return await _workspace_people(session, ws_id)


@router.post("/merge-requests/{pr_id}/comments", status_code=201)
async def post_review_comment(
    ws_id: str, pr_id: str, body: PostCommentRequest,
    user: User = Depends(requires(_READ, workspace="ws_id")),
    pr: dict = Depends(pr_in_workspace),
    comments=Depends(get_review_comments),
    session: AsyncSession = Depends(get_db_session),
):
    """A new thread — on a change (``entityId``), one field or property of it (``path``), or the
    review — or a reply (``threadId``). People mentioned are told, and so are the thread's people
    and whoever opened the review."""
    from backend.app.db.repositories import notification_repo
    from backend.app.services.versioning.review_comments import mention_candidates_filter
    if is_service_account(user.id):
        raise HTTPException(status_code=403, detail={"type": "person_required",
                                                     "message": "A key does not take part in a review's discussion."})
    allowed = [p["user_id"] for p in await _workspace_people(session, ws_id)] if body.mentions else []
    with _comment_errors():
        posted = await comments.post(pr_id=pr_id, actor=user.id, body=body.body, entity_id=body.entity_id,
                                     path=body.path, thread_id=body.thread_id,
                                     mentions=mention_candidates_filter(body.mentions, allowed))
    title = pr.get("title") or "a review"
    link = f"/workspaces/{ws_id}/reviews/{pr_id}?thread={posted.comment['threadId']}"
    excerpt = posted.comment["body"][:240]
    try:
        if posted.mentioned:
            await notification_repo.notify(session, user_ids=posted.mentioned, kind="review.mention",
                                           title=f"You were mentioned on “{title}”", body=excerpt, link=link,
                                           actor_id=user.id, resource_type="review", resource_id=pr_id)
        if posted.told:
            await notification_repo.notify(
                session, user_ids=posted.told, kind="review.reply" if body.thread_id else "review.comment",
                title=(f"A reply on “{title}”" if body.thread_id else f"A comment on “{title}”"),
                body=excerpt, link=link, actor_id=user.id, resource_type="review", resource_id=pr_id)
    except Exception:  # noqa: BLE001 — telling people never fails the comment it tells of
        logger.warning("could not tell the people of review %s about a comment", pr_id, exc_info=True)
    return {**posted.comment, "userNames": await _named(session, [posted.comment])}


@router.patch("/merge-requests/{pr_id}/comments/{comment_id}")
async def edit_review_comment(
    ws_id: str, pr_id: str, comment_id: str, body: EditCommentRequest,
    user: User = Depends(requires(_READ, workspace="ws_id")),
    _pr: dict = Depends(pr_in_workspace),
    comments=Depends(get_review_comments),
):
    """Edit one's own comment."""
    with _comment_errors():
        return await comments.edit(pr_id=pr_id, comment_id=comment_id, actor=user.id, body=body.body)


@router.delete("/merge-requests/{pr_id}/comments/{comment_id}", status_code=204)
async def delete_review_comment(
    ws_id: str, pr_id: str, comment_id: str,
    user: User = Depends(requires(_READ, workspace="ws_id")),
    _pr: dict = Depends(pr_in_workspace),
    claims: PermissionClaims = Depends(get_permission_claims),
    comments=Depends(get_review_comments),
):
    """Delete a comment — one's own, or anyone's for someone who manages the data source. Its
    place in the thread stays, marked deleted."""
    with _comment_errors():
        await comments.delete(pr_id=pr_id, comment_id=comment_id, actor=user.id,
                              may_moderate=has_permission(claims, _MANAGE, workspace_id=ws_id))
    return Response(status_code=204)


@router.post("/merge-requests/{pr_id}/comments/{thread_id}/{action}")
async def resolve_review_thread(
    ws_id: str, pr_id: str, thread_id: str, action: Literal["resolve", "reopen"],
    user: User = Depends(requires(_READ, workspace="ws_id")),
    _pr: dict = Depends(pr_in_workspace),
    comments=Depends(get_review_comments),
):
    """Resolve a thread, or reopen it."""
    if is_service_account(user.id):
        raise HTTPException(status_code=403, detail={"type": "person_required", "message": "A person resolves a thread."})
    with _comment_errors():
        return await comments.resolve(pr_id=pr_id, thread_id=thread_id, actor=user.id, resolved=action == "resolve")


# --------------------------------------------------------------------------- #
# A draft's review decided change by change — accept, reject (with why) — and  #
# merged in part: what is accepted lands, the draft keeps the rest             #
# --------------------------------------------------------------------------- #
class DecisionFilter(_ApiModel):
    kind: Optional[_ChangeKind] = None
    statuses: List[Literal["added", "modified", "removed"]] = Field(default_factory=list)
    type: Optional[str] = Field(default=None, max_length=256)
    q: Optional[str] = Field(default=None, max_length=200)
    decision: Optional[Literal["undecided", "accepted", "rejected", "stale"]] = None


class DecideRequest(_ApiModel):
    verdict: Optional[Literal["accepted", "rejected"]] = None
    entity_ids: Optional[List[str]] = Field(default=None, alias="entityIds", max_length=1000)
    filter: Optional[DecisionFilter] = None
    reason: Optional[str] = Field(default=None, max_length=2000)
    expected_head_commit_id: Optional[str] = Field(default=None, alias="expectedHeadCommitId")
    dry_run: bool = Field(default=False, alias="dryRun")
    force: bool = False


@router.put("/merge-requests/{pr_id}/decisions")
async def decide_review_changes(
    ws_id: str, pr_id: str, body: DecideRequest,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    claims: PermissionClaims = Depends(get_permission_claims),
    pr: dict = Depends(pr_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Accept or reject changes of a draft's review — ``entityIds``, or every change ``filter``
    lists — or clear their decision (``verdict`` null). What they need is decided with them and
    named in ``implied``; reversing a decision on one of those is 409 ``decision_conflict`` unless
    ``force``. ``dryRun`` answers what it would decide. 409 ``head_moved`` when the draft moved on
    from ``expectedHeadCommitId``."""
    if (body.entity_ids is None) == (body.filter is None):
        raise HTTPException(status_code=422, detail="Name the changes (entityIds) or a filter, not both.")
    can = await _viewer_can(svc, session, pr, user.id, claims, ws_id)
    if not can["decide"]:
        raise HTTPException(status_code=403, detail={"type": can["decideReason"] or "forbidden",
                                                     "message": "You can't decide this review's changes."})
    cset = await _pr_containment_types(svc, session, ws_id, pr)
    f = body.filter
    with _domain_errors():
        return await svc.decide_changes(
            pr_id=pr_id, actor=user.id, verdict=body.verdict, containment_edge_types=cset,
            entity_ids=body.entity_ids,
            filter=None if f is None else {"kind": f.kind, "statuses": f.statuses, "type": f.type, "q": f.q,
                                           "decision": f.decision},
            reason=body.reason, expected_head_commit_id=body.expected_head_commit_id,
            dry_run=body.dry_run, force=body.force)


@router.get("/merge-requests/{pr_id}/decisions/summary")
async def review_decision_summary(
    ws_id: str, pr_id: str,
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    pr: dict = Depends(pr_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Where a draft's review stands, change by change: accepted, rejected, undecided, changed
    since decided — and what *Merge accepted* still needs (``missing``)."""
    cset = await _pr_containment_types(svc, session, ws_id, pr)
    with _domain_errors():
        return await svc.review_decision_summary(pr_id=pr_id, containment_edge_types=cset)


@router.get("/merge-requests/{pr_id}/changes")
async def review_changes(
    ws_id: str, pr_id: str,
    decision: Optional[Literal["undecided", "accepted", "rejected", "stale"]] = Query(None),
    kind: Optional[_ChangeKind] = Query(None),
    status: Optional[str] = Query(None, description="added, modified, removed; comma-separated"),
    entity_type: Optional[str] = Query(None, alias="type", max_length=256),
    q: Optional[str] = Query(None, max_length=200),
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    summary: bool = Query(False, description="Each row also says what it changed (at most 200 rows a page)"),
    paths: bool = Query(False, description="Each row also says where it sits: its containers, top down"),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    pr: dict = Depends(pr_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """A page of a draft review's change list (as ``/graphs/{id}/diff/entries``), each change
    with its decision, narrowed by ``decision`` too; ``summary=true`` as there."""
    cset = await _pr_containment_types(svc, session, ws_id, pr)
    with _domain_errors():
        return await svc.review_change_entries(
            pr_id=pr_id, containment_edge_types=cset, decision=decision, kind=kind,
            statuses=_change_statuses(status), type_=entity_type, q=q, offset=offset,
            limit=min(limit, _SUMMARY_PAGE_MAX) if summary or paths else limit, summary=summary, paths=paths)


# --------------------------------------------------------------------------- #
# A draft save too large for one request: its ops sent in parts (the import   #
# upload), then written as ONE commit by the transfer lane                     #
# --------------------------------------------------------------------------- #
#: The most ops one save takes, however it is sent: one commit holds them all.
SAVE_MAX_OPS = int(os.getenv("GRAPHVER_SAVE_MAX_OPS", "200000"))


async def _save_from_job(job: dict, ops: list) -> dict:
    """Write a save sent in parts exactly as ``POST /graph/changes`` writes one: its ops resolved
    under its Idempotency-Key (the ids a retry of it would mint, in one request or in parts), the
    data source's live rules, ONE commit (``graph._apply_resolved_save``); a refusal comes back as
    the HTTP answer the route gives."""
    from pydantic import ValidationError
    from backend.app.api.v1.endpoints import graph as graph_ep
    from backend.app.db.engine import get_async_session
    from backend.app.services.graph_cache import CacheScope
    from backend.common.property_patch import InvalidPatch
    svc = get_versioning_service()
    gid, bid, actor, key, ws = job["graphId"], job["branchId"], job["actor"], job["key"], job["workspaceId"]
    try:
        with _domain_errors():
            meta = await svc.get_graph(gid)
            if meta is None:
                raise HTTPException(status_code=404, detail="graph not found")
            if meta.get("fork_parent_graph_id"):
                await require_forks_enabled()
            if len(ops) > SAVE_MAX_OPS:
                raise HTTPException(status_code=413, detail={
                    "type": "too_many_changes", "message": f"A save holds up to {SAVE_MAX_OPS:,} changes. "
                    "Save part of them, then the rest."})
            try:
                typed = [graph_ep.GraphChangeOp.model_validate(o) for o in ops]
                resolved, assigned = graph_ep._resolve_change_ops(
                    typed, *graph_ep._replay_minters(f"{gid}/{bid}/{actor}", key), by_ref=True)
            except (ValidationError, InvalidPatch) as exc:
                raise HTTPException(status_code=422, detail={"type": "invalid_patch", "message": str(exc)[:500]})
            if not resolved:
                return {"commitId": None, "assigned": assigned}
            async with get_async_session() as session:
                cset = await _live_containment_types(session, ws, meta.get("data_source_id"))
                rules = await _rules_for_meta(session, ws, meta)
                identity = await _node_identity_for_meta(session, meta)
            return await graph_ep._apply_resolved_save(
                svc, graph_id=gid, branch_id=bid, actor=actor, ops=resolved, assigned=assigned,
                message=job.get("message"), idempotency_key=key, containment_edge_types=cset,
                ontology_rules=rules, node_identity=identity,
                cache_scope=CacheScope(workspace_id=ws, data_source_id=meta.get("data_source_id"), branch_id=bid))
    except HTTPException as exc:
        return {"error": {"status": exc.status_code, "detail": _bounded_refusal(exc.detail)}}


class SaveInPartsRequest(_ApiModel):
    upload_id: str = Field(alias="uploadId", max_length=64)
    message: Optional[str] = Field(default=None, max_length=2000)


class SaveJobResponse(_ApiModel):
    job_id: str = Field(alias="jobId")
    status: str
    phase: Optional[str] = None
    error: Optional[Dict[str, Any]] = None
    result: Optional[Dict[str, Any]] = None


def _save_job_view(row: dict, result: Optional[dict] = None) -> dict:
    summary = row.get("summary") or {}
    error = summary.get("error") if row["status"] == "failed" else None
    if row["status"] == "failed" and error is None:      # failed outside the save (the worker, say)
        error = {"status": 500, "detail": {"type": "save_failed",
                                           "message": row.get("errorMessage") or "The save failed. Send it again."}}
    return {"jobId": row["jobId"], "status": row["status"], "phase": row.get("phase"), "error": error,
            "result": result}


@router.post("/graphs/{graph_id}/branches/{branch_id}/saves", status_code=202, response_model=SaveJobResponse,
             dependencies=[Depends(require_feature("editModeEnabled"))])
async def save_in_parts(
    ws_id: str, graph_id: str, branch_id: str, body: SaveInPartsRequest,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128),
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    meta: dict = Depends(graph_in_workspace),
    ie=Depends(get_import_export_service),
):
    """Save a draft batch too large for one ``POST /graph/changes``: its ops (that route's, one
    JSON object a line) were sent as an upload (``…/imports/uploads``, format ``ndjson``), and this
    queues them to be written as ONE commit — 202 with the job to follow (``…/save-jobs/{jobId}``),
    whose result is the route's answer. The Idempotency-Key is the save's own: the same key never
    queues it twice, and a save first tried in one request lands once."""
    from backend.app.services.versioning.import_export import uploads
    record = await _load_upload(ie, ws_id, graph_id, meta, body.upload_id, user)
    with _upload_errors():
        missing = record["parts"] - len(await uploads.received(ie.store, record))
        if missing:
            raise HTTPException(status_code=409, detail={
                "type": "parts_missing", "message": f"{missing} of the save's {record['parts']} parts haven't arrived."})
        job = await ie.create_save_job(
            workspace_id=ws_id, data_source_id=meta.get("data_source_id"), graph_id=graph_id, branch_id=branch_id,
            actor=user.id, record=record, message=body.message, key=idempotency_key)
    row = await ie.get_job(job["job_id"])
    result = await ie.save_result(job["job_id"]) if row and row["status"] == "completed" else None
    return _save_job_view(row or {"jobId": job["job_id"], "status": job["status"]}, result)


@router.get("/graphs/{graph_id}/save-jobs/{job_id}", response_model=SaveJobResponse)
async def get_save_job(
    ws_id: str, graph_id: str, job_id: str,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    ie=Depends(get_import_export_service),
):
    """A save sent in parts: queued, running, or — done — its answer as ``POST /graph/changes``
    gives it (``result``), or its refusal (``error``: that route's status and detail)."""
    row = await ie.get_job(job_id)
    if row is None or row.get("graphId") != graph_id or row.get("jobType") != "save" \
            or await ie.save_job_actor(job_id) != user.id:
        raise HTTPException(status_code=404, detail="save not found")
    result = await ie.save_result(job_id) if row["status"] == "completed" else None
    return _save_job_view(row, result)


# --------------------------------------------------------------------------- #
# A bulk property edit of a draft: one operation over many entities, as a job #
# on the transfer lane (import_export.property_job)                            #
# --------------------------------------------------------------------------- #
#: A property name within this many of FalkorDB's ceiling is refused: a graph that reaches it
#: takes no new name ever again, and can only be recreated.
_PROPERTY_NAME_MARGIN = 256


async def _property_targets_from_job(job: dict):
    """The urns a bulk property job's search target matches — for an edge job (a Connections
    search) each edge's ``edgeId`` — an export of the search, run here as
    ``POST /search/exports`` runs it (and not behind that route's ``graphExportEnabled``), read
    back from its file. The view is held to the job's own — still in its workspace and data source
    (a view gone or moved is not found, and the job fails) — and its scope is the search's own
    resolver's, which never widens a view to the data source. The export's download token is
    signed with a key of this run's own (a worker holds no API key), and read back here. Followed
    a few seconds a request, so a search matching more than ``PROPERTY_JOB_MAX_TARGETS`` stops
    the job (``too_many_targets``) once its export has written that many, not once it is whole."""
    import secrets
    from backend.app.api.v1.endpoints import graph as graph_ep
    from backend.app.db.engine import get_async_session
    from backend.app.services.advanced_search_service import AdvancedSearchService, ValidationError
    from backend.app.services.deep_search import SearchRunContext
    from backend.app.services.search_downloads import read_download_token
    from backend.app.services.versioning.import_export.property_job import (
        PropertyJobStopped, too_many_targets,
    )
    from backend.app.services.view_transfer.sources import engine_for
    from backend.common.models.search import SearchExportRequest

    target, ws, ds, bid = job["target"], job["workspaceId"], job["dataSourceId"], job["branchId"]
    actor, view_id, signing_key = job["actor"], target["viewId"], secrets.token_urlsafe(32)
    field = "edgeId" if job.get("entityKind") == "edge" else "urn"
    async with get_async_session() as session:
        engine = await engine_for(session, ws, ds, branch_id=bid, actor=actor)

        async def can_read(view) -> bool:
            return (view.id == view_id and view.workspace_id == ws
                    and view.data_source_id in (None, ds))

        search = AdvancedSearchService(engine, session=session, workspace_id=ws, data_source_id=ds,
                                       branch_id=bid, can_read_view=can_read)
        request = SearchExportRequest.model_validate({
            "scope": {"viewId": view_id, "scopeMode": target["scopeMode"]},
            "predicate": target["predicate"], "format": "ndjson", "waitMs": 5000})
        cap = vconfig.PROPERTY_JOB_MAX_TARGETS
        try:
            while True:
                result = await search.export(request, principal=actor, signing_key=signing_key,
                                             run_context=SearchRunContext(
                                                 data_version=await graph_ep._search_data_version(engine),
                                                 admit=graph_ep._statement_admission(engine)))
                await session.commit()                  # no transaction held between requests
                if result.rows > cap:
                    raise too_many_targets(cap)
                if result.status == "complete":
                    break
                request = request.model_copy(update={"session_id": result.session_id})
        except (ValidationError, graph_ep.CompileError) as exc:
            raise PropertyJobStopped(f"The search this job edits couldn't run: {exc}", "search_refused") from exc
        if not result.session_id:                       # nothing in the view to search
            return
        vouched = read_download_token(result.download_token or "", actor, [signing_key])
        opened = await search.open_export(result.session_id, vouched[1]) if vouched else None
        if opened is None:
            raise RuntimeError("the search's matches were gone before they could be read")
        _answer, body = opened
        buf = b""
        async for chunk in body:
            buf += chunk
            *lines, buf = buf.split(b"\n")
            for line in lines:
                urn = json.loads(line).get(field) if line.strip() else None
                if urn:
                    yield urn
        if buf.strip() and (urn := json.loads(buf).get(field)):
            yield urn


async def _property_draft_matches_from_job(job: dict) -> dict:
    """The entities a bulk property job's draft created or changed that its search target matches
    there (``draft_search.draft_matches``; for an edge job, the relationships a Connections search
    matches, ``edge_draft_matches``) — judged as the search's rule membership on the draft, the
    view held to the job's own and its scope resolved as the job's export resolves it."""
    from backend.app.api.v1.endpoints import graph as graph_ep
    from backend.app.db.engine import get_async_session
    from backend.app.providers.draft_search import draft_matches, edge_draft_matches
    from backend.app.services.advanced_search_service import AdvancedSearchService
    from backend.app.services.deep_search import SearchRunContext
    from backend.app.services.view_transfer.sources import engine_for

    target, ws, ds, bid = job["target"], job["workspaceId"], job["dataSourceId"], job["branchId"]
    async with get_async_session() as session:
        engine = await engine_for(session, ws, ds, branch_id=bid, actor=job["actor"])

        async def can_read(view) -> bool:
            return (view.id == target["viewId"] and view.workspace_id == ws
                    and view.data_source_id in (None, ds))

        search = AdvancedSearchService(engine, session=session, workspace_id=ws, data_source_id=ds,
                                       branch_id=bid, can_read_view=can_read)
        context = SearchRunContext(data_version=await graph_ep._search_data_version(engine),
                                   admit=graph_ep._statement_admission(engine))

        async def judge(request):
            try:
                return await search.membership(request, run_context=context)
            finally:
                await session.commit()                  # no transaction held between requests

        matches = edge_draft_matches if job.get("entityKind") == "edge" else draft_matches
        return await matches(engine.provider, {"viewId": target["viewId"], "scopeMode": target["scopeMode"]},
                             target["predicate"], judge)


async def _property_write_context(job: dict) -> dict:
    """What a bulk property job's windows are written with, as ``POST /graph/changes`` writes a
    save (``_save_from_job``): the data source's live rules and containment types, and its node
    identity."""
    from backend.app.db.engine import get_async_session
    meta = await get_versioning_service().get_graph(job["graphId"])
    async with get_async_session() as session:
        return {"ontology_rules": await _rules_for_meta(session, job["workspaceId"], meta),
                "containment": await _live_containment_types(session, job["workspaceId"],
                                                             (meta or {}).get("data_source_id")),
                "node_identity": await _node_identity_for_meta(session, meta)}


class PropertyJobTarget(_ApiModel):
    """Entities named by id (urns, or ``gv:<entity id>``), relationships named by id (``edgeIds``:
    an edge's own, or ``source|TYPE|target`` as a Connections search names one without), or every
    entity a search predicate matches in a view (``scopeMode`` ``view``, or ``data_source`` for
    the whole data source) — every relationship, for a Connections search."""
    ids: Optional[List[Annotated[str, StringConstraints(min_length=1, max_length=2048)]]] = Field(
        default=None, min_length=1)
    edge_ids: Optional[List[Annotated[str, StringConstraints(min_length=1, max_length=4352)]]] = Field(
        default=None, alias="edgeIds", min_length=1)
    view_id: Optional[str] = Field(default=None, alias="viewId", min_length=1, max_length=128)
    predicate: Optional[Predicate] = None
    scope_mode: Literal["view", "data_source", "visible"] = Field(default="view", alias="scopeMode")

    @model_validator(mode="after")
    def _one(self):
        if sum(x is not None for x in (self.ids, self.edge_ids, self.predicate)) != 1:
            raise ValueError("a target is `ids`, `edgeIds`, or a `viewId` with a `predicate`")
        if self.predicate is not None and not self.view_id:
            raise ValueError("a predicate target needs `viewId`")
        return self

    @property
    def named(self) -> Optional[List[str]]:
        """The ids it names — entities' or relationships' — or None for a search."""
        return self.ids if self.ids is not None else self.edge_ids

    @property
    def entity_kind(self) -> str:
        """``edge`` for relationships — named by id, or a Connections search's — else ``node``."""
        from backend.common.models.search import EdgesPredicate, unwrap_edges
        if self.edge_ids is not None or isinstance(unwrap_edges(self.predicate), EdgesPredicate):
            return "edge"
        return "node"

    def wire(self) -> Dict[str, Any]:
        if self.named is not None:
            return {"ids": self.named}
        return {"viewId": self.view_id, "scopeMode": self.scope_mode,
                "predicate": self.predicate.model_dump(mode="json", by_alias=True)}


class PropertyJobRequest(_ApiModel):
    op: PropertyJobOp
    target: PropertyJobTarget
    message: Optional[str] = Field(default=None, max_length=2000)


def _check_property_job(op: PropertyJobOp, target: PropertyJobTarget, rules) -> Optional[tuple]:
    """Why a bulk property job can't be made as asked — ``(status, code, message)`` — or None.
    ``rules``: the data source's ``OntologyRules``, when it has them."""
    from backend.app.providers.falkordb_provider import _RESERVED_NODE_KEYS
    from backend.common.edge_properties import EDGE_NATIVE_KEYS
    edges = target.entity_kind == "edge"
    for name in (op.key, op.to if op.kind in ("rename", "copy") else None):
        if name in (EDGE_NATIVE_KEYS if edges else _RESERVED_NODE_KEYS):
            return 422, "reserved_key", (f"{name} is kept by the platform, not a property: it can't be "
                                         "edited in bulk.")
    if op.kind in ("rename", "copy") and op.to == op.key:
        return 422, "same_key", f"A {op.kind} writes to another key than {op.key}."
    if target.named is not None and len(target.named) > vconfig.PROPERTY_JOB_MAX_IDS:
        return 422, "too_many_ids", (f"A job names up to {vconfig.PROPERTY_JOB_MAX_IDS:,} "
                                     f"{'relationships' if edges else 'entities'} by id; "
                                     "target the rest by a search instead.")
    if target.predicate is not None:
        if target.scope_mode == "visible":
            return 422, "visible_scope", ("A job edits what a search matches in the view or the data "
                                          "source, not only what is on the canvas: use scopeMode view.")
    field = {"set": op.key, "fillEmpty": op.key, "copy": op.to}.get(op.kind)
    many = target.predicate is not None or len(set(target.named or ())) > 1
    # A unique field is an entity type's: a relationship's properties have none.
    if field and many and not edges and rules is not None and any(
            field in rule.unique_fields for rule in rules.entity_types.values()):
        return 422, "unique_field", (f"{field} must be unique for its entity type, so it can't be given "
                                     "one value on several entities at once.")
    # A merge of two or more values into one on a unique field gives entities one value. (A normalize
    # or a replace may too — what it collapses is only known from the data, and publishing the
    # draft refuses the values that collide.)
    if op.kind == "mapValues" and many and not edges and rules is not None and any(
            op.key in rule.unique_fields for rule in rules.entity_types.values()):
        into = [json.dumps([m["toKind"], m["to"]]) for m in (e.wire() for e in op.map or ())]
        if len(set(into)) < len(into):
            return 422, "unique_field", (f"{op.key} must be unique for its entity type, so different "
                                         "values can't be merged into one.")
    return None


def _property_job_warnings(op: PropertyJobOp, rules, *, edges: bool = False) -> List[Dict[str, str]]:
    """What a bulk property job would leave that publishing its draft refuses — a value its field
    doesn't allow or isn't of its type, a required field removed — per entity type that defines
    the key, or for a job over relationships (``edges``) per relationship type, named as the
    ontology spells it: ``[{code, entityType, field, message}]``. Said before it runs, never
    refused: the job writes the draft all the same, and the publish is the gate
    (``FieldViolation``)."""
    if rules is None:
        return []
    from backend.app.services.versioning.ontology import JUDGED_TYPES, allowed_phrase, field_value_problem
    out: List[Dict[str, str]] = []

    def warn(code: str, etype: str, key: str, message: str) -> None:
        out.append({"code": code, "entityType": etype, "field": key, "message": message})

    types = ([(rules.edge_type_canonical.get(t, t), r) for t, r in rules.edge_types.items()] if edges
             else list(rules.entity_types.items()))
    for etype, rule in sorted(types, key=lambda t: t[0]):
        one = f"{etype} relationship" if edges else etype
        f = rule.fields.get(op.key)
        if f is not None and op.kind in ("set", "fillEmpty"):
            problem = field_value_problem(f, op.value)
            if problem:
                warn(problem[0], etype, op.key, f"On {etype}: {problem[1]} A {one} given it can't be "
                                                "published until it holds a value the field allows.")
            elif f.required and op.value in (None, "", []):
                warn("field_required", etype, op.key, f"{f.name} is required on {etype}: a {one} it is "
                                                      "emptied on can't be published until it has one again.")
        if f is not None and f.required and op.kind in ("remove", "rename"):
            warn("field_required", etype, op.key, f"{f.name} is required on {etype}: a {one} it is "
                                                  f"{'removed' if op.kind == 'remove' else 'renamed away'} from "
                                                  "can't be published until it has one again.")
        to = rule.fields.get(op.to) if op.kind in ("rename", "copy") and op.to else None
        if to is not None and (to.allowed or to.type in JUDGED_TYPES):
            held = f"one of {allowed_phrase(to.allowed)}" if to.allowed else f"of type {to.type}"
            warn("field_checked", etype, op.to, f"{op.to} is a field of {etype} that must be {held}: a value "
                                                f"{'renamed' if op.kind == 'rename' else 'copied'} into it that "
                                                f"isn't stops that {'relationship' if edges else 'entity'} being "
                                                "published until it is changed.")
    return out


async def _property_job_view_readable(session: AsyncSession, ws_id: str, meta: dict, view_id: str,
                                      user: User, claims: PermissionClaims) -> bool:
    """The view a search target names: in this workspace, on this graph's data source, not
    deleted, and readable by the caller."""
    from backend.app.db.models import ViewORM
    from backend.app.services import view_access
    view = await session.get(ViewORM, view_id)
    if (view is None or view.workspace_id != ws_id or view.deleted_at is not None
            or view.data_source_id not in (None, meta.get("data_source_id"))):
        return False
    viewer = await view_access.ViewerContext.build(session, user=user, claims=claims)
    return await view_access.can_read_view(session, viewer, view)


async def _property_refusal(session: AsyncSession, ws_id: str, meta: dict, body: PropertyJobRequest,
                            user: User, claims: PermissionClaims) -> Optional[tuple]:
    """:func:`_check_property_job`, then a search target's view (404 ``view_not_found``)."""
    refusal = _check_property_job(body.op, body.target, await _rules_for_meta(session, ws_id, meta))
    if refusal is None and body.target.view_id is not None and not await _property_job_view_readable(
            session, ws_id, meta, body.target.view_id, user, claims):
        refusal = 404, "view_not_found", "The view this search runs in isn't there, or you can't read it."
    return refusal


async def _property_name_budget(session: AsyncSession, ws_id: str, meta: dict,
                                op: PropertyJobOp) -> dict:
    """Whether the key the op writes fits the graph's property names. FalkorDB numbers each name a
    graph ever held and never frees one: a new name past the native budget is stored raw (it
    works, searched more slowly), and within ``_PROPERTY_NAME_MARGIN`` of the ceiling it is refused
    — at the ceiling a graph takes no new name ever again. Unknown (``null``) on a store that won't
    say, which never refuses. A draft's names register when it is published: this protects that.
    Items and relationships draw on the one map, so a relationship key is judged as an item's is."""
    from backend.app.providers.falkordb_materialize import _ATTRIBUTE_NAME_LIMIT
    name = {"set": op.key, "fillEmpty": op.key, "rename": op.to, "copy": op.to}.get(op.kind)
    out = {"registered": None, "nativeBudget": None, "ceiling": _ATTRIBUTE_NAME_LIMIT,
           "isNew": None if name else False, "verdict": "ok"}
    try:
        from backend.app.providers.falkordb_provider import _native_property_budget
        from backend.app.services.view_transfer.sources import engine_for
        provider = (await engine_for(session, ws_id, meta.get("data_source_id"))).provider
        while getattr(provider, "_inner", None) is not None:          # a write-through wrapper
            provider = provider._inner
        if not hasattr(provider, "_registered_property_names"):
            return out
        out["nativeBudget"] = _native_property_budget()
        out["registered"] = registered = await provider.property_key_count()
        if name and registered is not None:
            out["isNew"] = is_new = name not in await provider._registered_property_names(fresh=False)
            if is_new and registered >= _ATTRIBUTE_NAME_LIMIT - _PROPERTY_NAME_MARGIN:
                out["verdict"] = "refused"
            elif is_new and registered >= out["nativeBudget"]:
                out["verdict"] = "raw"
    except Exception as exc:  # noqa: BLE001 — unknown, which never refuses
        logger.warning("property name budget unavailable for a bulk property job: %s", type(exc).__name__)
    return out


def _property_ceiling(budget: dict) -> tuple:
    return 409, "property_name_ceiling", (
        f"This graph has {budget['registered']:,} of the {budget['ceiling']:,} property names it can "
        "ever hold, too near the limit for a new one. Use a key it already has.")


def _refusal_detail(refusal: tuple) -> Dict[str, str]:
    _status, code, message = refusal
    return {"type": code, "code": code, "message": message}


@contextmanager
def _property_job_errors():
    """:func:`_domain_errors`, each refusal also naming its ``code`` (its ``type``, unless it has one)."""
    try:
        with _domain_errors():
            yield
    except HTTPException as exc:
        if isinstance(exc.detail, dict) and "type" in exc.detail and "code" not in exc.detail:
            exc.detail = {**exc.detail, "code": exc.detail["type"]}
        raise


async def _readable_property_job(svc: GraphVersioningService, ie, graph_id: str, job_id: str,
                                 viewer: Viewer) -> dict:
    """A bulk property job of this graph: its creator's, or anyone's who reads its draft."""
    job = await ie.get_property_job(job_id)
    if job is None or job["graphId"] != graph_id:
        raise HTTPException(status_code=404, detail="property job not found")
    if job["createdBy"] != viewer.actor:
        try:
            await svc.assert_branch_readable(graph_id=graph_id, branch_id=job["branchId"], viewer=viewer)
        except (AccessDenied, ValueError):
            raise HTTPException(status_code=404, detail="property job not found") from None
    return job


@router.post("/graphs/{graph_id}/branches/{branch_id}/property-jobs/preview")
async def preview_property_job(
    ws_id: str, graph_id: str, branch_id: str, body: PropertyJobRequest,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    claims: PermissionClaims = Depends(get_permission_claims),
    viewer: Viewer = Depends(viewer_ctx),
    meta: dict = Depends(graph_in_workspace),
    session: AsyncSession = Depends(get_db_session),
    svc: GraphVersioningService = Depends(get_versioning_service),
    ie=Depends(get_import_export_service),
):
    """What a bulk property job would meet, nothing written: why it would be refused
    (``refusal``: ``{code, message}``, or null), whether its key fits the graph's property names
    (``nameBudget``), the import or bulk property job already running on the draft
    (``activeJobId``), for an id target what its ids find in the draft as it stands
    (``counts``: ``matched``, ``haveKey``, ``haveTo``, ``missing``, exactly how many it would change,
    ``wouldChange``, and for a ``convert`` how many hold a value that doesn't, ``unconvertible``;
    for relationships also ``derived``, the roll-ups among them, which are never edited), and what
    it would leave that publishing the draft refuses (``warnings``: ``[{code, entityType, field,
    message}]`` — the fields' rules; never a refusal)."""
    main = branch_id == "main"
    if not main:
        with _property_job_errors():
            await svc.assert_branch_readable(graph_id=graph_id, branch_id=branch_id, viewer=viewer)
            main = branch_id == await svc.main_branch_id(graph_id)
    refusal = ((409, "main_write_forbidden", "Bulk edits go to a draft; main changes only by publishing it.")
               if main else await _property_refusal(session, ws_id, meta, body, user, claims))
    edges = body.target.entity_kind == "edge"
    budget = await _property_name_budget(session, ws_id, meta, body.op)
    if refusal is None and budget["verdict"] == "refused":
        refusal = _property_ceiling(budget)
    counts = None
    named = body.target.named
    if named is not None and not main and len(named) <= vconfig.PROPERTY_JOB_MAX_IDS:
        counts = await ie.preview_property_counts(graph_id=graph_id, branch_id=branch_id,
                                                  op=body.op.wire(), ids=named,
                                                  entity_kind=body.target.entity_kind)
    # The fields' rules: the entity types', or for relationships the relationship types'.
    warnings = ([] if main
                else _property_job_warnings(body.op, await _rules_for_meta(session, ws_id, meta), edges=edges))
    return {"refusal": {"code": refusal[1], "message": refusal[2]} if refusal else None,
            "nameBudget": budget, "activeJobId": None if main else await ie.active_draft_job(branch_id),
            "counts": counts, "warnings": warnings}


async def _property_sample_matches(session: AsyncSession, ws_id: str, data_source_id: Optional[str],
                                   branch_id: str, actor: str, target: PropertyJobTarget, limit: int) -> List[str]:
    """The first ``limit`` matches of a search target — urns, or for a Connections search each
    edge's ``id`` — one page of the search as ``POST /search/advanced`` runs it, on the draft's
    engine, in the target's view (held to it, as a job's search is). 422 ``search_refused`` when
    the search can't run as asked."""
    from backend.app.api.v1.endpoints import graph as graph_ep
    from backend.app.services.advanced_search_service import AdvancedSearchService, ValidationError
    from backend.app.services.deep_search import SearchRunContext, get_deep_search_settings
    from backend.app.services.view_transfer.sources import engine_for
    from backend.common.models.search import SearchQuery

    edges = target.entity_kind == "edge"
    engine = await engine_for(session, ws_id, data_source_id, branch_id=branch_id, actor=actor)

    async def can_read(view) -> bool:
        return (view.id == target.view_id and view.workspace_id == ws_id
                and view.data_source_id in (None, data_source_id))

    search = AdvancedSearchService(engine, session=session, workspace_id=ws_id, data_source_id=data_source_id,
                                   branch_id=branch_id, can_read_view=can_read)
    # A Connections search answers a page of edges; any other, a page of hits.
    options = {"pageSize": limit} if edges else {
        "results": "hits", "pageSize": limit, "includeAncestorPath": False, "highlights": False}
    query = SearchQuery.model_validate({
        "predicate": target.predicate.model_dump(mode="json", by_alias=True),
        "scope": {"viewId": target.view_id, "scopeMode": target.scope_mode}, "options": options})
    try:
        if get_deep_search_settings().engine == "v2":
            page, _scope = await search.search(query, run_context=SearchRunContext(
                data_version=await graph_ep._search_data_version(engine),
                admit=graph_ep._statement_admission(engine)))
        else:
            page, _scope = await graph_ep._bounded_compute(engine, lambda: search.search(query))()
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=_refusal_detail(
            (422, "search_refused", f"The search couldn't run: {exc}"))) from exc
    except NotImplementedError as exc:
        raise graph_ep._map_not_implemented(engine, exc) from exc
    if edges:
        return [e.id for e in page.edges or []][:limit]
    return [h.node.urn for h in page.hits or [] if h.node.urn][:limit]


@router.post("/graphs/{graph_id}/branches/{branch_id}/property-jobs/preview/sample")
async def preview_property_job_sample(
    ws_id: str, graph_id: str, branch_id: str, body: PropertyJobRequest,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    claims: PermissionClaims = Depends(get_permission_claims),
    viewer: Viewer = Depends(viewer_ctx),
    meta: dict = Depends(graph_in_workspace),
    session: AsyncSession = Depends(get_db_session),
    svc: GraphVersioningService = Depends(get_versioning_service),
):
    """A few of the entities a bulk property job would reach, each before and after it, nothing
    written — apart from the preview, so a check never waits on it. ``rows``: at most
    ``SAMPLE_ROWS`` (8), each ``{id, urn?, name, type, before?, to?, after?, outcome, reason?}``
    (``property_job.sample_row``: a value left out where none is held; ``outcome`` ``change``,
    ``unchanged`` or ``skip``, with its ``reason``); ``truncated``: it reaches more. For an id
    target, its first ids, read on the draft; for a search, its first page of matches on the
    draft's engine, each checked again on the draft's values as a window checks it. 409
    ``main_write_forbidden`` on main; 404 ``view_not_found`` for a search's view the caller can't
    read; 422 ``search_refused`` when the search can't run as asked (501 where the store has no
    search)."""
    from backend.app.services.versioning.import_export import property_job as pj

    main = branch_id == "main"
    if not main:
        with _property_job_errors():
            await svc.assert_branch_readable(graph_id=graph_id, branch_id=branch_id, viewer=viewer)
            main = branch_id == await svc.main_branch_id(graph_id)
    if main:
        raise HTTPException(status_code=409, detail=_refusal_detail(
            (409, "main_write_forbidden", "Bulk edits go to a draft; main changes only by publishing it.")))
    target, recheck = body.target, None
    if target.named is not None:
        keys = list(dict.fromkeys(target.named))
    else:
        if not await _property_job_view_readable(session, ws_id, meta, target.view_id, user, claims):
            raise HTTPException(status_code=404, detail=_refusal_detail(
                (404, "view_not_found", "The view this search runs in isn't there, or you can't read it.")))
        keys = await _property_sample_matches(session, ws_id, meta.get("data_source_id"), branch_id, user.id,
                                              target, pj.SAMPLE_ROWS + 1)
        recheck = (pj.edge_recheck if target.entity_kind == "edge" else pj.predicate_recheck)(
            target.predicate.model_dump(mode="json", by_alias=True))
    rows = await pj.read_sample(graph_id, branch_id, body.op.wire(), keys[:pj.SAMPLE_ROWS],
                                entity_kind=target.entity_kind, recheck=recheck)
    return {"rows": rows, "truncated": len(keys) > pj.SAMPLE_ROWS}


class PropertyValuesRequest(_ApiModel):
    key: str = Field(min_length=1, max_length=128)
    target: PropertyJobTarget


@router.post("/graphs/{graph_id}/branches/{branch_id}/property-jobs/preview/values")
async def preview_property_job_values(
    ws_id: str, graph_id: str, branch_id: str, body: PropertyValuesRequest,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    claims: PermissionClaims = Depends(get_permission_claims),
    viewer: Viewer = Depends(viewer_ctx),
    meta: dict = Depends(graph_in_workspace),
    session: AsyncSession = Depends(get_db_session),
    svc: GraphVersioningService = Depends(get_versioning_service),
):
    """The values ``key`` holds on the relationships a bulk job's target reaches, nothing written —
    what a clean-up previews for relationships, as a view's catalog lists an entity's values (no
    catalog counts a relationship's): its first ``VALUES_READ`` (400) named relationships, or a
    Connections search's first page of them, read on the draft as a window reads them. ``property``:
    as a catalog lists one (``key``, ``count``, ``kinds``, ``byEntityType`` — by relationship type —
    and every value with how many hold it, ``values``), or null when none holds it; ``read``: how
    many relationships were read (never a roll-up); ``truncated``: it reaches more. 422
    ``entity_target`` for entities, whose values the view's catalog lists; otherwise refused as
    ``…/preview/sample`` is."""
    from backend.app.services.versioning.import_export import property_job as pj

    target = body.target
    if target.entity_kind != "edge":
        raise HTTPException(status_code=422, detail=_refusal_detail(
            (422, "entity_target", "An entity's values are the view's property catalog's.")))
    main = branch_id == "main"
    if not main:
        with _property_job_errors():
            await svc.assert_branch_readable(graph_id=graph_id, branch_id=branch_id, viewer=viewer)
            main = branch_id == await svc.main_branch_id(graph_id)
    if main:
        raise HTTPException(status_code=409, detail=_refusal_detail(
            (409, "main_write_forbidden", "Bulk edits go to a draft; main changes only by publishing it.")))
    if target.named is not None:
        keys = list(dict.fromkeys(target.named))
    else:
        if not await _property_job_view_readable(session, ws_id, meta, target.view_id, user, claims):
            raise HTTPException(status_code=404, detail=_refusal_detail(
                (404, "view_not_found", "The view this search runs in isn't there, or you can't read it.")))
        keys = await _property_sample_matches(session, ws_id, meta.get("data_source_id"), branch_id, user.id,
                                              target, pj.VALUES_READ + 1)
    truncated = len(keys) > pj.VALUES_READ
    values = await pj.read_edge_values(graph_id, branch_id, body.key, keys[:pj.VALUES_READ],
                                       complete=not truncated)
    return {**values, "truncated": truncated}


@router.post("/graphs/{graph_id}/branches/{branch_id}/property-jobs", status_code=202,
             dependencies=[Depends(require_feature("editModeEnabled"))])
async def create_property_job(
    ws_id: str, graph_id: str, branch_id: str, body: PropertyJobRequest,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128),
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    claims: PermissionClaims = Depends(get_permission_claims),
    meta: dict = Depends(graph_in_workspace),
    session: AsyncSession = Depends(get_db_session),
    ie=Depends(get_import_export_service),
):
    """Edit one property of many entities of a draft, as a job (202, with the job to follow at
    ``…/property-jobs/{jobId}``): ``set``, ``fillEmpty``, ``remove``, ``rename`` or ``copy`` a key,
    or clean up the values it holds (``replace``, ``normalize``, ``mapValues``, ``convert``),
    over up to 20,000 entities named by id, or over everything a search matches in a view (or its
    whole data source) — or the same over relationships (``edgeIds``, or a Connections search).
    Written a window of 10,000 entities at a time, each window one commit on the draft, never on
    main. The same Idempotency-Key answers with the same job. 409 ``job_active``
    while an import or another bulk property job runs on the draft, ``property_name_ceiling``
    when the graph can't take the key's name, ``main_write_forbidden`` for main; 422 for a job
    that can't be made as asked (its ``code`` says why), 404 ``view_not_found``."""
    if branch_id == "main":
        raise HTTPException(status_code=409, detail=_refusal_detail(
            (409, "main_write_forbidden", "Bulk edits go to a draft; main changes only by publishing it.")))
    existing = await ie.find_property_job(graph_id=graph_id, branch_id=branch_id, actor=user.id,
                                          key=idempotency_key)
    if existing is None:
        refusal = await _property_refusal(session, ws_id, meta, body, user, claims)
        if refusal is None:
            budget = await _property_name_budget(session, ws_id, meta, body.op)
            refusal = _property_ceiling(budget) if budget["verdict"] == "refused" else None
        if refusal is not None:
            raise HTTPException(status_code=refusal[0], detail=_refusal_detail(refusal))
        with _property_job_errors():
            existing = (await ie.create_property_job(
                workspace_id=ws_id, data_source_id=meta.get("data_source_id"), graph_id=graph_id,
                branch_id=branch_id, actor=user.id, op=body.op.wire(), target=body.target.wire(),
                message=body.message, key=idempotency_key, entity_kind=body.target.entity_kind))["job_id"]
    return await ie.get_property_job(existing)


@router.get("/graphs/{graph_id}/property-jobs/{job_id}")
async def get_property_job(
    ws_id: str, graph_id: str, job_id: str,
    _user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    viewer: Viewer = Depends(viewer_ctx),
    _meta: dict = Depends(graph_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    ie=Depends(get_import_export_service),
):
    """A bulk property job: where it has got (``phase``, ``progress`` 0..1, ``processed`` of
    ``total``), and what it did (``summary``) — or why it stopped (``error``)."""
    return await _readable_property_job(svc, ie, graph_id, job_id, viewer)


@router.post("/graphs/{graph_id}/property-jobs/{job_id}/cancel")
async def cancel_property_job(
    ws_id: str, graph_id: str, job_id: str,
    _user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    viewer: Viewer = Depends(viewer_ctx),
    _meta: dict = Depends(graph_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    ie=Depends(get_import_export_service),
):
    """Stop a bulk property job that hasn't ended. A queued one never starts; a running one stops
    after the window it is writing, and the windows it wrote stay on the draft (its summary says
    so). One that already ended is left as it is. Answers with the job."""
    await _readable_property_job(svc, ie, graph_id, job_id, viewer)
    with _property_job_errors():
        await ie.cancel_property_job(job_id, actor=viewer.actor)
    return await ie.get_property_job(job_id)


@router.post("/graphs/{graph_id}/property-jobs/{job_id}/undo", status_code=202,
             dependencies=[Depends(require_feature("editModeEnabled"))])
async def undo_property_job(
    ws_id: str, graph_id: str, job_id: str,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128),
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    viewer: Viewer = Depends(viewer_ctx),
    meta: dict = Depends(graph_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    ie=Depends(get_import_export_service),
):
    """Undo a bulk property job that has ended (202, with the undo — itself a job to follow at
    ``…/property-jobs/{jobId}``): on its draft, each entity its windows wrote is put back as it was
    before them, from the draft's history, where it still holds what the job wrote; one changed
    since is left as it is and listed (``changed_since``). A cancelled or failed job's windows are
    undone too. The same Idempotency-Key answers with the same undo. 409 ``job_active`` while an
    import or a bulk property job (this one included) runs on the draft, ``branch_closed``,
    ``job_published`` once a publish took any of it to main, ``already_undone`` (its ``jobId``:
    the undo); 422 ``nothing_to_undo`` for a job that wrote nothing, ``undo_of_undo``."""
    source = await _readable_property_job(svc, ie, graph_id, job_id, viewer)
    with _property_job_errors():
        created = await ie.create_undo_job(
            workspace_id=ws_id, data_source_id=meta.get("data_source_id"), graph_id=graph_id,
            job_id=source["jobId"], actor=user.id, key=idempotency_key)
    return await ie.get_property_job(created["job_id"])


@router.get("/graphs/{graph_id}/property-jobs/{job_id}/refused")
async def property_job_refused(
    ws_id: str, graph_id: str, job_id: str,
    format: Literal["csv"] = Query("csv"),
    _user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    viewer: Viewer = Depends(viewer_ctx),
    _meta: dict = Depends(graph_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    ie=Depends(get_import_export_service),
):
    """Every entity a bulk property job did not write as asked, and why — ``missing``,
    ``deleted_in_draft``, ``conflict``, ``unconvertible``, ``write_refused`` — as CSV: urn, entityId,
    reason, detail."""
    await _readable_property_job(svc, ie, graph_id, job_id, viewer)
    return StreamingResponse(await ie.property_refused_rows(job_id), media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="refused-{job_id}.csv"',
                                      "Cache-Control": "no-store"})


#: Relationships one read names: what the relationship drawer compares and edits at once.
_EDGE_READ_MAX = 1000


class EdgeReadRef(_ApiModel):
    """A relationship by its id — and, for one the canvas names by another id (a trace's), its
    ends (urns) and type."""
    id: str = Field(min_length=1, max_length=4352)
    source: Optional[str] = Field(default=None, max_length=2048)
    target: Optional[str] = Field(default=None, max_length=2048)
    edge_type: Optional[str] = Field(default=None, alias="edgeType", max_length=256)


class EdgeReadRequest(_ApiModel):
    refs: List[EdgeReadRef] = Field(min_length=1, max_length=_EDGE_READ_MAX)


@router.post("/graphs/{graph_id}/edges/read")
async def read_edges(
    ws_id: str, graph_id: str, body: EdgeReadRequest,
    branch_id: Optional[str] = Query(None, alias="branchId"),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
    ie=Depends(get_import_export_service),
):
    """Up to 1,000 relationships as the line being read has them (a draft: main where it began,
    then its own changes) — each one's entity id, type, ends, properties and token (``version``,
    the ``baseVersion`` an edit of it is sent with) — and the refs that name none: ``deleted`` in
    the draft, or ``missing``. What the relationship drawer compares several relationships by."""
    branch_id = None if branch_id == "main" else branch_id
    await _assert_line_readable(svc, graph_id, branch_id, viewer)
    with _domain_errors():
        return await ie.read_edges(graph_id=graph_id, branch_id=branch_id,
                                   refs=[r.model_dump(by_alias=True) for r in body.refs])


# --------------------------------------------------------------------------- #
# Changes top-down: the containment tree they sit in, a level at a time      #
# --------------------------------------------------------------------------- #
@contextmanager
def _tree_errors():
    with _domain_errors():
        try:
            yield
        except ChangeListTooLarge as exc:
            raise HTTPException(status_code=409, detail={"type": "too_large_to_list", **exc.too_large})


@router.get("/graphs/{graph_id}/diff/tree")
async def get_change_tree_level(
    ws_id: str, graph_id: str,
    branch_id: Optional[str] = Query(None, alias="branchId", description=_ORIGIN_DOC["branch_id"]),
    from_seq: Optional[int] = Query(None, alias="fromSeq", ge=0, description=_ORIGIN_DOC["from_seq"]),
    to_seq: Optional[int] = Query(None, alias="toSeq", ge=1, description=_ORIGIN_DOC["to_seq"]),
    parent: Optional[str] = Query(None, max_length=512, description="The container to list; the top when none"),
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=_SUMMARY_PAGE_MAX),
    summary: bool = Query(False),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """One level of a change list top-down: what sits directly in ``parent`` — each change, or
    a container no change touched — most-changed first, with how many changes are under each, a
    page at a time. Built once per version of the change list, without payloads."""
    origin = _change_origin(branch_id, from_seq, to_seq)
    cset = await _live_containment_types(session, ws_id, _meta.get("data_source_id"))
    with _tree_errors():
        return await svc.change_tree_level(graph_id=graph_id, origin=origin, containment_edge_types=cset,
                                           parent=parent, viewer=viewer, offset=offset, limit=limit,
                                           summary=summary)


@router.get("/graphs/{graph_id}/diff/tree/path")
async def get_change_tree_path(
    ws_id: str, graph_id: str,
    entity_id: str = Query(..., alias="entityId", max_length=512),
    branch_id: Optional[str] = Query(None, alias="branchId", description=_ORIGIN_DOC["branch_id"]),
    from_seq: Optional[int] = Query(None, alias="fromSeq", ge=0, description=_ORIGIN_DOC["from_seq"]),
    to_seq: Optional[int] = Query(None, alias="toSeq", ge=1, description=_ORIGIN_DOC["to_seq"]),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Where a change sits, its containers from the top down — what a search result reveals."""
    origin = _change_origin(branch_id, from_seq, to_seq)
    cset = await _live_containment_types(session, ws_id, _meta.get("data_source_id"))
    with _tree_errors():
        return await svc.change_tree_path(graph_id=graph_id, origin=origin, containment_edge_types=cset,
                                          entity_id=entity_id, viewer=viewer)


@router.get("/merge-requests/{pr_id}/tree")
async def get_review_change_tree_level(
    ws_id: str, pr_id: str,
    parent: Optional[str] = Query(None, max_length=512),
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=_SUMMARY_PAGE_MAX),
    summary: bool = Query(False),
    _user: User = Depends(requires(_READ, workspace="ws_id")),
    pr: dict = Depends(pr_in_workspace),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """A draft review's changes top-down (as ``/graphs/{id}/diff/tree``), each change with its
    decision."""
    if pr.get("source_graph_id") != pr.get("target_graph_id"):
        raise HTTPException(status_code=422, detail={"type": "fork_review", "message": "A fork's review is laid out as its own tree."})
    cset = await _pr_containment_types(svc, session, ws_id, pr)
    with _tree_errors():
        return await svc.change_tree_level(
            graph_id=str(pr["target_graph_id"]), origin=ChangeOrigin(branch_id=str(pr["source_branch_id"])),
            containment_edge_types=cset, parent=parent, offset=offset, limit=limit, summary=summary,
            decisions_for=pr_id)


# --------------------------------------------------------------------------- #
# A draft's saved changes discarded: each back to where the draft began       #
# --------------------------------------------------------------------------- #
class RestoreFilter(_ApiModel):
    kind: Optional[_ChangeKind] = None
    statuses: List[Literal["added", "modified", "removed"]] = Field(default_factory=list)
    type: Optional[str] = Field(default=None, max_length=256)
    q: Optional[str] = Field(default=None, max_length=200)


class RestoreChangesRequest(_ApiModel):
    entity_ids: Optional[List[str]] = Field(default=None, alias="entityIds", max_length=1000)
    filter: Optional[RestoreFilter] = None
    expected_head_commit_id: Optional[str] = Field(default=None, alias="expectedHeadCommitId")
    dry_run: bool = Field(default=False, alias="dryRun")
    message: Optional[str] = Field(default=None, max_length=2000)


@router.post("/graphs/{graph_id}/branches/{branch_id}/restore", dependencies=[Depends(require_feature("editModeEnabled"))])
async def restore_draft_changes(
    ws_id: str, graph_id: str, branch_id: str, body: RestoreChangesRequest,
    user: User = Depends(requires(_MANAGE, workspace="ws_id")),
    _meta: dict = Depends(graph_in_workspace),
    viewer: Viewer = Depends(viewer_ctx),
    svc: GraphVersioningService = Depends(get_versioning_service),
    session: AsyncSession = Depends(get_db_session),
):
    """Discard saved changes from a draft — ``entityIds``, or every change ``filter`` lists — as
    one ``restore`` commit that puts each back where the draft began; what holds a change together
    goes with it, named in ``implied``. ``dryRun`` answers what it would discard. 409 ``draft_moved``
    when the draft moved on from ``expectedHeadCommitId``."""
    if (body.entity_ids is None) == (body.filter is None):
        raise HTTPException(status_code=422, detail="Name the changes (entityIds) or a filter, not both.")
    cset = await _live_containment_types(session, ws_id, _meta.get("data_source_id"))
    f = body.filter
    with _tree_errors():
        return await svc.restore_draft_changes(
            graph_id=graph_id, branch_id=branch_id, actor=user.id, containment_edge_types=cset,
            entity_ids=body.entity_ids,
            filter=None if f is None else {"kind": f.kind, "statuses": f.statuses, "type": f.type, "q": f.q},
            expected_head_commit_id=body.expected_head_commit_id, dry_run=body.dry_run,
            message=body.message, viewer=viewer)
