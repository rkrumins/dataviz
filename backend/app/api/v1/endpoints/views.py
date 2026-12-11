"""
View endpoints (top-level, cross-workspace).

Views are visual renderings of context models (or ad-hoc graphs).
Mounted at /api/v1/views

View-sharing rework (2026-07-31): every route enforces the
visibility-first evaluator (``backend.app.services.view_access``) —
private = creator + grants + workspace admins; workspace = members;
enterprise = any signed-in user. List/aggregate reads are scoped in
SQL via ``readable_views_clause`` (correct pagination, no
post-filtering); transitions to/from ``enterprise`` require
``workspace:view:publish``. The kill-switch ``RBAC_ENFORCE_VIEWS=false``
reverts scoping to legacy behaviour (auth requirements stay).
"""
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from typing import List, Optional
from fastapi import APIRouter, Body, Depends, HTTPException, Path, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.v1.endpoints.versioning import get_versioning_service
from backend.app.api.v1.feature_gate import (
    ensure_view_mode_allowed,
    feature_disabled,
    require_feature,
    resolve_enterprise_view_policy,
)
from backend.app.api.v1.versioning_gate import require_branch_scope
from backend.app.api.v1.view_filter_query import ViewFilterQuery, _instant, view_filter_query
from backend.app.api.v1.view_read_scope import (
    read_scope as _read_scope,
    readable_clause as _readable_clause,
    viewer_context as _viewer_context,
)
from backend.app.auth import api_key_errors
from backend.app.auth.dependencies import (
    get_current_user,
    get_optional_user,
    get_permission_claims,
    rbac_flag,
    requires,
)
from backend.app.common.single_flight import normalised_principal, read_views_sf
from backend.app.db.engine import get_db_session
from backend.app.db.models import ContextModelORM, ProviderORM, ViewORM
from backend.app.db.repositories import data_source_repo, grant_repo, view_repo
from backend.app.db.repositories import notification_repo, view_activity_repo
from backend.app.providers.manager import provider_manager as provider_registry  # alias during migration
from backend.app.services.context_engine import ContextEngine
from backend.app.services.permission_service import PermissionClaims, has_permission
from backend.app.services import playground_policy, template_access, view_access, view_library, view_source_kinds
from backend.app.services.versioning.db import graphver_session
from backend.app.services.versioning.models import BranchORM
from backend.app.services.versioning.service import GraphVersioningService
from backend.auth_service.interface import User
from backend.common.models.view_library import (
    DisplayRule,
    ImportStrategy,
    LibraryImportResult,
    LibraryOrder,
    LibraryPack,
    OtherViewQuery,
    OtherViewReusableChange,
    ReusableChange,
    ReusableChangeInput,
    SavedQuery,
    SavedQueryInput,
    ViewLibrary,
)
from backend.common.models.management import (
    ViewAccessInfo,
    ViewAudience,
    ViewPublishRequest,
    ViewCreateRequest,
    ViewTemplateVersionRequest,
    ViewUpdateRequest,
    ViewLayoutUpdateRequest,
    ViewArrangementUpdateRequest,
    ViewResponse,
    ViewListResponse,
    ViewFacetsResponse,
    ViewCatalogStats,
    ViewCountResponse,
    ViewScopeCountsResponse,
    ViewHistogramBucket,
    ViewHistogramResponse,
)

logger = logging.getLogger(__name__)
router = APIRouter()


async def _load_view_orm(
    session: AsyncSession, view_id: str, *, include_deleted: bool = False,
) -> ViewORM:
    """Fetch the raw ORM row (the access predicates need it).

    The endpoint then calls ``view_repo.get_view_enriched`` to return
    the response shape — kept separate so the access check happens
    against the authoritative row and not a lossy DTO projection.

    Soft-deleted rows are invisible by default; only the restore flow
    passes ``include_deleted=True``.
    """
    from sqlalchemy import select
    query = select(ViewORM).where(ViewORM.id == view_id)
    if not include_deleted:
        query = query.where(ViewORM.deleted_at.is_(None))
    row = await session.execute(query)
    view = row.scalar_one_or_none()
    if view is None:
        raise HTTPException(status_code=404, detail=f"View '{view_id}' not found")
    return view


def _category_filters(
    category: Optional[str],
    scope: Optional[view_access.ViewReadScope],
    user: Optional[User],
):
    """Translate the Explorer's ``category`` param into repo kwargs.

    ``shared-with-me`` = views reachable through an explicit grant
    (direct or via group), excluding the caller's own — a real answer,
    not the old visibility-tier approximation the frontend faked.
    Unknown categories are ignored (the other pills are plain filters
    the frontend already expresses via existing params).
    """
    if category != "shared-with-me":
        return None, None
    if scope is None:
        # Kill-switch path has no grant index — return nothing rather
        # than everything.
        return [], None
    return list(scope.granted_view_ids), user.id if user else None


_SOURCE_KIND_UNAVAILABLE = (
    "We can't tell which data sources are versioned right now, so the "
    "Versioned/External filter can't be applied. Try again in a minute, "
    "or remove that filter."
)


async def _source_kind_filter_sets(
    session: AsyncSession, f: ViewFilterQuery,
) -> Optional[view_source_kinds.SourceKindSets]:
    """What the Versioned/External filter needs; None when not filtering by it.

    Unlike annotation, required: a filter we cannot apply would return the
    unfiltered catalog dressed as the answer, so that is a 503.
    """
    if not f.source_kind:
        return None
    try:
        return await view_source_kinds.load_sets(session, required=True)
    except view_source_kinds.SourceKindUnavailable:
        raise HTTPException(status_code=503, detail=_SOURCE_KIND_UNAVAILABLE)


async def _annotate_source_kinds(
    session: AsyncSession,
    views: List[ViewResponse],
    sets: Optional[view_source_kinds.SourceKindSets] = None,
) -> None:
    """Stamp ``sourceKind`` on views, leaving it None (unknown) when the lookup
    fails — the versioning store being down must never fail a view read.

    Without ``sets`` (the request is not filtering by kind), only the workspace
    defaults these views read are loaded: none at all when each names its own
    source.
    """
    if sets is None:
        sets = await view_source_kinds.load_sets(
            session, required=False,
            workspace_ids={v.workspace_id for v in views if not v.data_source_id},
        )
    if sets is None:
        return
    for view in views:
        view.source_kind = sets.kind_for(view.data_source_id, view.workspace_id)


# Suppress the "imported but unused" hint while os is referenced via
# rbac_flag. The flag wrapper itself reads os.environ.
_ = os

# Fallback user_id when no auth token is present (backward compatibility).
_ANONYMOUS_USER = "anonymous"


async def _playground_owner_only(session: AsyncSession, view_id: str, user, claims: PermissionClaims) -> None:
    """In the Playground a view is changed or deleted only by the person who made it (or an
    admin) — whatever RBAC_ENFORCE_VIEWS says, since its members all hold view:edit."""
    row = (await session.execute(
        select(ViewORM.workspace_id, ViewORM.created_by).where(ViewORM.id == view_id)
    )).first()
    if row is not None:
        await playground_policy.assert_owner(
            session, row.workspace_id, row.created_by, getattr(user, "id", None), claims,
        )


def _user_id(user) -> str:
    """Extract user_id from the optional user dependency, or fall back to anonymous."""
    return user.id if user else _ANONYMOUS_USER


def _flight_principal(user, claims: PermissionClaims) -> str:
    """Who a coalesced read is for. An API key sees less than the person who
    owns it, so a request made with the key and one made by its owner must
    never be merged into one result — in either direction."""
    principal = normalised_principal(_user_id(user))
    key = claims.key_scope
    return f"{principal}#{key.key_id}" if key is not None else principal


def _view_update_changes(old, req) -> dict:
    """Field-level diff between a view and an update request, for the activity
    log. Only human-meaningful top-level fields; ``config`` (filters/layers) is
    flagged as changed, not deep-diffed."""
    ch: dict = {}
    if req.name is not None and req.name != old.name:
        ch["name"] = {"from": old.name, "to": req.name}
    if req.description is not None and (req.description or None) != (old.description or None):
        ch["description"] = {"from": old.description, "to": req.description}
    if req.view_type is not None and req.view_type != old.view_type:
        ch["viewType"] = {"from": old.view_type, "to": req.view_type}
    # visibility is deliberately absent: the generic PUT rejects it, so
    # only the dedicated endpoint can log a visibility_changed entry.
    if req.tags is not None and sorted(req.tags or []) != sorted(old.tags or []):
        ch["tags"] = {"from": old.tags, "to": req.tags}
    if req.is_pinned is not None and req.is_pinned != old.is_pinned:
        ch["pinned"] = {"from": old.is_pinned, "to": req.is_pinned}
    if req.config is not None:
        ch["content"] = True
    return ch


def _update_summary(changes: dict) -> str:
    """Human one-liner for an 'updated' activity entry from its diff."""
    if "name" in changes:
        return f'Renamed to "{changes["name"]["to"]}"'
    parts = []
    if "viewType" in changes:
        parts.append("layout")
    if "description" in changes:
        parts.append("description")
    if "tags" in changes:
        parts.append("tags")
    if "content" in changes:
        parts.append("content")
    if "pinned" in changes:
        parts.append("pinned" if changes["pinned"]["to"] else "unpinned")
    return "Edited " + ", ".join(parts) if parts else "Edited settings"


async def _compute_ontology_digest(
    session: AsyncSession,
    workspace_id: Optional[str],
    data_source_id: Optional[str],
) -> Optional[str]:
    """Resolve the active ontology for a view's scope and return its digest.

    Best-effort: if the engine can't be built (no workspace, provider down,
    unresolvable ontology), returns None so the caller stores NULL — the
    wizard treats NULL as "drift check unavailable" and just skips the
    banner. Drift detection is a UX feature, never a save blocker.
    """
    if not workspace_id:
        return None
    try:
        engine = await ContextEngine.for_workspace(
            workspace_id, provider_registry, session, data_source_id=data_source_id,
        )
        return await engine.get_ontology_digest()
    except Exception as exc:
        logger.warning(
            "Ontology digest computation failed for ws=%s ds=%s: %s",
            workspace_id, data_source_id, exc,
        )
        return None


def _clear_publish_request(view_orm: ViewORM) -> None:
    """Drop a pending publication request (approved, denied, or withdrawn).

    Not an edit of the view, so ``updated_at`` stays as it was (assigned its own
    column, the column's ``onupdate`` does not fire): the Explorer sorts and
    filters on it, and answering a request is not a change to what the view shows."""
    view_orm.publish_requested_by = None
    view_orm.publish_requested_at = None
    view_orm.publish_request_note = None
    view_orm.updated_at = ViewORM.updated_at


async def _enriched_or_404(
    session: AsyncSession, view_id: str, user: User,
) -> ViewResponse:
    """Re-read a view for the response after a mutation."""
    view = await view_repo.get_view_enriched(session, view_id, user_id=_user_id(user))
    if not view:
        raise HTTPException(status_code=404, detail=f"View '{view_id}' not found")
    return view


async def _record_break_glass_read(
    session: AsyncSession,
    ctx: view_access.ViewerContext,
    view_orm: ViewORM,
    user: User,
) -> None:
    """Note when an admin opens a PRIVATE view that isn't theirs.

    Platform admins can read every view — that reach is deliberate and
    stays (support, governance, incident response). What it shouldn't
    also be is invisible: a private view carries the expectation that
    nobody else looks, so when someone does, its owner can see that on
    the view's own timeline. Only break-glass reads qualify — the
    creator reading their own view, or anyone reading a workspace or
    enterprise view, is just reading.
    """
    if user is None or (view_orm.visibility or "private") != "private":
        return
    if view_orm.created_by == user.id:
        return
    # Reach the owner did NOT grant: a global admin short-circuit rather
    # than workspace-admin standing or an explicit share.
    from backend.app.services.permission_service import has_permission
    if not has_permission(ctx.claims, "system:admin"):
        return
    # One entry per admin per view per hour. The client re-reads a view
    # on every open and React Query refetches on top of that; without a
    # window the owner's timeline would be buried under one person's
    # single visit.
    from backend.app.db.models import ViewActivityLogORM
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    recent = await session.execute(
        select(ViewActivityLogORM.id)
        .where(
            ViewActivityLogORM.view_id == view_orm.id,
            ViewActivityLogORM.action == "admin_viewed",
            ViewActivityLogORM.actor == user.id,
            ViewActivityLogORM.created_at >= cutoff,
        )
        .limit(1)
    )
    if recent.first() is not None:
        return
    await view_activity_repo.record_view_activity(
        session, view_id=view_orm.id, workspace_id=view_orm.workspace_id,
        action="admin_viewed", actor=user.id,
        summary="Opened by a platform administrator",
    )


async def _publish_policy(session: AsyncSession, workspace_id: str) -> str:
    """The workspace's publication policy ('open' | 'request')."""
    from backend.app.db.models import WorkspaceORM
    row = await session.get(WorkspaceORM, workspace_id)
    return (getattr(row, "publish_policy", None) or "open") if row else "open"


async def _source_is_restricted(
    session: AsyncSession, workspace_id: str, data_source_id: Optional[str],
) -> bool:
    """Is the source behind this view marked restricted?

    Publishing exposes read-only access to the whole source, so a
    restricted one requires the publish permission even where the
    workspace has opened publishing to its members. Views with no
    explicit source resolve to the workspace primary — the same source
    they would actually read.
    """
    from backend.app.services.fork_sources import governing_row

    ds = None
    if data_source_id:
        ds = await data_source_repo.get_data_source_orm(session, data_source_id)
    if ds is None:
        ds = await data_source_repo.get_primary_data_source(session, workspace_id)
    ds = await governing_row(session, ds)          # a fork is restricted as its parent is
    return bool(getattr(ds, "is_restricted", False)) if ds else False



@router.get("/popular", response_model=List[ViewResponse])
async def list_popular_views(
    limit: int = Query(20, le=100),
    user: User = Depends(get_current_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
):
    """List the most-favourited views readable by the caller.

    Single-flight wrapped: when N concurrent callers hit this with the
    same (principal, limit) pair the leader runs the query and the
    others receive the same result. Most-favourited views are a
    homepage-style render that frequently sees burst traffic from
    every Explorer tab opening at once; this kills the thundering
    herd against the views + favourites tables.
    """
    clause, _scope = await _readable_clause(session, user, claims)
    principal = _flight_principal(user, claims)
    key = ("popular", principal, limit)

    async def _popular() -> List[ViewResponse]:
        views = await view_repo.list_popular_views(
            session, limit=limit, user_id=_user_id(user), readable=clause,
        )
        await _annotate_source_kinds(session, views)
        return views

    return await read_views_sf.run(key, _popular)


@router.get("/audience", response_model=ViewAudience)
async def get_workspace_audience(
    workspaceId: str = Query(..., description="Workspace the view would live in"),
    user: User = Depends(get_current_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
) -> ViewAudience:
    """How many people each visibility tier would reach, for a workspace.

    The single-view read already carries this, but the View wizard asks
    the question before any view exists — and the sharer cannot count it
    in the browser, because the workspace list they hold is scoped to
    their own memberships and carries no member counts at all.

    Requires membership of the workspace being asked about: the size of
    a workspace you cannot see is not yours to know, and this would
    otherwise enumerate the shape of the estate for anyone signed in.
    """
    if rbac_flag("RBAC_ENFORCE_VIEWS") and not has_permission(
        claims, "workspace:view:read", workspace_id=workspaceId,
    ):
        raise HTTPException(status_code=404, detail="Workspace not found")
    return ViewAudience(
        workspaceMemberCount=await notification_repo.workspace_member_count(
            session, workspaceId,
        ),
        explicitGrantCount=0,
        platformUserCount=await notification_repo.platform_user_count(session),
    )


async def _facet_source_kind_sets(
    session: AsyncSession, f: ViewFilterQuery, fields: tuple,
) -> Optional[view_source_kinds.SourceKindSets]:
    """The classification the requested facets need, if any.

    Filtering by kind needs it for every facet but ``sourceKinds`` (which
    leaves its own filter out), so then it is required, as for the list.
    Otherwise only the ``sourceKinds`` counts and each data source's ``kind``
    use it, and both read as unknown while it is unavailable.
    """
    if f.source_kind and set(fields) - {"sourceKinds"}:
        return await _source_kind_filter_sets(session, f)
    if {"sourceKinds", "dataSources"} & set(fields):
        return await view_source_kinds.load_sets(session, required=False)
    return None


@router.get("/facets", response_model=ViewFacetsResponse)
async def get_view_facets(
    f: ViewFilterQuery = Depends(view_filter_query),
    fields: Optional[List[str]] = Query(
        None,
        description=(
            "Facets to compute (repeatable): " + ", ".join(view_repo.FACET_FIELDS)
            + ". All when absent; the others come back empty (sourceKinds null)."
        ),
    ),
    user: User = Depends(get_current_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
) -> ViewFacetsResponse:
    """Filter menus for the views the caller can read: each facet's values and
    how many views each would leave.

    Takes the list's filters. Each facet is counted under all of them except
    its own, so a count is the list's ``total`` were that option chosen
    instead. Built from the authoritative set of values rather than the
    currently-loaded page (which would miss tags/creators beyond the first
    page at scale). Scoped per principal — an unscoped facet aggregate leaks
    private views' tags and creator identities, which is how this endpoint
    shipped originally.

    Single-flight wrapped: the response depends on who asks and on every
    filter and field asked for, so the key holds all of them.
    """
    unknown = set(fields or ()) - set(view_repo.FACET_FIELDS)
    if unknown:
        raise HTTPException(
            status_code=422,
            detail=f"fields must be any of: {', '.join(view_repo.FACET_FIELDS)}",
        )
    wanted = tuple(sorted(set(fields or view_repo.FACET_FIELDS)))
    clause, scope = await _readable_clause(session, user, claims)
    ids_in, created_by_not = _category_filters(f.category, scope, user)
    principal = _flight_principal(user, claims)

    async def _facets() -> ViewFacetsResponse:
        return await view_repo.get_view_facets(
            session,
            fields=wanted,
            **f.repo_kwargs(),
            source_kind_sets=await _facet_source_kind_sets(session, f, wanted),
            created_by_not=created_by_not,
            ids_in=ids_in,
            user_id=_user_id(user),
            readable=clause,
        )

    return await read_views_sf.run(
        ("facets", principal, f.cache_key(), wanted), _facets,
    )


@router.get("/stats", response_model=ViewCatalogStats)
async def get_view_stats(
    f: ViewFilterQuery = Depends(view_filter_query),
    recent_since: Optional[str] = Query(
        None,
        alias="recentSince",
        description=(
            "Where ``recentlyAdded`` starts counting: an ISO date or date-time. "
            "Seven days ago when absent. The Explorer sends the cutoff its Recent "
            "list uses, so the tile counts exactly that list."
        ),
    ),
    user: User = Depends(get_current_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
) -> ViewCatalogStats:
    """Aggregate counts for the Explorer stats bar, scoped to the same
    filters the list endpoint accepts — including the caller's read
    reach, so the numbers always describe the population the list
    would actually return.
    """
    clause, scope = await _readable_clause(session, user, claims)
    ids_in, created_by_not = _category_filters(f.category, scope, user)
    sets = await _source_kind_filter_sets(session, f)
    return await view_repo.get_view_stats(
        session,
        **f.repo_kwargs(),
        source_kind_sets=sets,
        created_by_not=created_by_not,
        ids_in=ids_in,
        user_id=_user_id(user),
        readable=clause,
        recent_since=_instant(recent_since, "recentSince"),
    )


# Declared before ``/{view_id}``, which would otherwise take "count" for an id.
@router.get("/count", response_model=ViewCountResponse)
async def count_views(
    f: ViewFilterQuery = Depends(view_filter_query),
    user: User = Depends(get_current_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
) -> ViewCountResponse:
    """How many views the list's filters leave — its ``total``, from the same
    count, without loading and enriching a page of rows."""
    clause, scope = await _readable_clause(session, user, claims)
    ids_in, created_by_not = _category_filters(f.category, scope, user)
    total = await view_repo.count_views(
        session,
        **f.repo_kwargs(),
        source_kind_sets=await _source_kind_filter_sets(session, f),
        created_by_not=created_by_not,
        ids_in=ids_in,
        user_id=_user_id(user),
        readable=clause,
    )
    return ViewCountResponse(total=total)


# Declared before ``/{view_id}``, like ``/count``.
@router.get("/counts", response_model=ViewScopeCountsResponse)
async def count_views_by_scope(
    workspace_ids: Optional[List[str]] = Query(
        None, alias="workspaceIds", description="Count only the views in these workspaces (repeatable).",
    ),
    data_source_ids: Optional[List[str]] = Query(
        None, alias="dataSourceIds", description="Count only the views on these data sources (repeatable).",
    ),
    user: User = Depends(get_current_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
) -> ViewScopeCountsResponse:
    """How many views the caller can read — in all, per workspace and per data
    source — for the "N views" pills, which counted a page of the list and so
    stopped at its size. Counted as the Explorer counts, through the same read
    rule, in one statement."""
    clause, _scope = await _readable_clause(session, user, claims)
    total, by_ws, by_ds = await view_repo.count_views_by_scope(
        session, readable=clause, workspace_ids=workspace_ids, data_source_ids=data_source_ids,
    )
    return ViewScopeCountsResponse(total=total, byWorkspace=by_ws, byDataSource=by_ds)


_HISTOGRAM_FIELDS = ("created", "updated")
_HISTOGRAM_GRAINS = ("hour", "10min")
# Bounds the response however busy the catalog is: even at ten minutes, 400
# days is at most 57,600 buckets.
_HISTOGRAM_MAX_SPAN = timedelta(days=400)


def _window_bound(value: str, name: str) -> str:
    """A window end in the stored timestamps' shape (``_instant``). An empty value,
    which a filter reads as "not set", is an error here: a window needs both ends."""
    bound = _instant(value, name)
    if bound is None:
        raise HTTPException(status_code=422, detail=f"{name} must be an ISO date or date-time")
    return bound


# Declared before ``/{view_id}``, like ``/count``. Not single-flighted: the key
# would hold the caller, every filter and the window — which follows the
# reader's own midnights — so concurrent requests would almost never share one,
# and the work is one GROUP BY over the filtered views in one window.
@router.get("/histogram", response_model=ViewHistogramResponse)
async def get_view_histogram(
    field: str = Query(..., description="created | updated (the later of a settings edit and a data publish)."),
    after: str = Query(..., description="Window start, inclusive: ISO date (midnight UTC) or date-time."),
    before: str = Query(..., description="Window end, exclusive; at most 400 days after ``after``."),
    grain: str = Query("hour", description="Bucket size: hour | 10min (UTC)."),
    f: ViewFilterQuery = Depends(view_filter_query),
    user: User = Depends(get_current_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
) -> ViewHistogramResponse:
    """How many views were created, or last changed, in each UTC hour (or ten
    minutes) of ``[after, before)`` — among exactly the views ``/views/count``
    counts for the same filters, which apply too (ANDed).

    UTC because the server cuts its stored timestamps as text; the client folds
    the buckets into its reader's local days, which hour buckets land on exactly
    in every whole-hour time zone and ten-minute ones in the half-hour zones.
    """
    if field not in _HISTOGRAM_FIELDS:
        raise HTTPException(status_code=422, detail="field must be one of: created, updated")
    if grain not in _HISTOGRAM_GRAINS:
        raise HTTPException(status_code=422, detail="grain must be one of: hour, 10min")
    start, end = _window_bound(after, "after"), _window_bound(before, "before")
    span = datetime.fromisoformat(end) - datetime.fromisoformat(start)
    if span <= timedelta(0):
        raise HTTPException(status_code=422, detail="after must be earlier than before")
    if span > _HISTOGRAM_MAX_SPAN:
        raise HTTPException(
            status_code=422, detail="after and before can be at most 400 days apart",
        )
    clause, scope = await _readable_clause(session, user, claims)
    ids_in, created_by_not = _category_filters(f.category, scope, user)
    rows = await view_repo.view_histogram(
        session,
        field=field,
        grain=grain,
        after=start,
        before=end,
        **f.repo_kwargs(),
        source_kind_sets=await _source_kind_filter_sets(session, f),
        created_by_not=created_by_not,
        ids_in=ids_in,
        user_id=_user_id(user),
        readable=clause,
    )
    return ViewHistogramResponse(
        field=field,
        grain=grain,
        after=start,
        before=end,
        total=sum(n for _, n in rows),
        buckets=[ViewHistogramBucket(t=t, n=n) for t, n in rows],
    )


@router.get("/", response_model=ViewListResponse)
async def list_views(
    f: ViewFilterQuery = Depends(view_filter_query),
    sort: Optional[str] = Query(
        None,
        description=(
            "Server-side ordering key: recently-modified (default; the later of a "
            "settings edit and a data publish), modified-asc, updated, updated-asc "
            "(settings edits alone), data-newest, data-oldest, newest, oldest, az, za "
            "(ignoring case), popular, likes-asc, type-az, type-za, owner-az, "
            "owner-za, most-opened. Ordering runs across the whole result set so it "
            "stays correct with infinite scroll."
        ),
    ),
    limit: int = Query(50, le=200),
    offset: int = Query(0, ge=0),
    include: List[str] = Query(
        default_factory=list,
        description=(
            "Optional embedded resources. ``include=popular`` folds the "
            "Explorer's trending strip into this response (under "
            "``popular``) so the page only makes one request instead of "
            "two."
        ),
    ),
    popular_limit: int = Query(
        10,
        le=100,
        alias="popularLimit",
        description="Cap on the embedded popular list when include=popular.",
    ),
    user: User = Depends(get_current_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
) -> ViewListResponse:
    """List accessible views as a paginated envelope.

    Returns ``{ items, total, hasMore, nextOffset }``. ``total`` is the
    authoritative count of matches so callers never have to infer "is
    there another page?" from array length. Access control runs inside
    the SQL (``readable_views_clause``), so the numbers are exact —
    the previous Python post-filter made ``total`` overcount and pages
    come back short.

    Filter params (single/multi pairs — the multi-value param wins when both are sent):
    - ``workspaceId`` / ``workspaceIds``
    - ``visibility`` / ``visibilityIn``
    - ``viewType`` / ``viewTypes``
    - ``createdBy`` / ``createdByIn``

    Additional filters:
    - ``createdAfter`` / ``createdBefore`` — ISO date or date-time (a bare
      date is midnight UTC; no offset means UTC); after is inclusive,
      before exclusive. Anything else is a 422.
    - ``updatedAfter`` / ``updatedBefore`` — the same, on when the view last
      changed: the later of its last settings/layout edit and its last data
      publish.
    - ``contributorIn`` (repeatable, at most 50) — views these people created
      or last edited; ``contributorRole=created|edited|published`` narrows it
      to one role (published = last published the data behind the view).
      ANDed with ``createdBy``.
    - ``sourceKind=versioned|external`` — by the view's data source, else its
      workspace's default; a view with neither is in neither. 503 while the
      versioned set cannot be read.
    - ``tags`` — OR semantics across the supplied tags.
    - ``attentionOnly`` — stale (>90d), inactive workspace/source, or
      broken data source reference. Mirrors the frontend health model
      so pagination stays accurate on large catalogs.
    - ``category=shared-with-me`` — explicit-grant shares only.

    Every item (and ``popular``) carries ``sourceKind``; null when unknown.
    """
    clause, scope = await _readable_clause(session, user, claims)
    ids_in, created_by_not = _category_filters(f.category, scope, user)
    sets = await _source_kind_filter_sets(session, f)
    response = await view_repo.list_views_filtered(
        session,
        **f.repo_kwargs(),
        source_kind_sets=sets,
        created_by_not=created_by_not,
        ids_in=ids_in,
        sort=sort,
        limit=limit,
        offset=offset,
        user_id=_user_id(user),
        readable=clause,
    )

    # Optional ?include=popular: fold the trending strip into the same
    # response so the Explorer only makes one round-trip instead of two.
    # Scoped by the same readable clause as the main list.
    if "popular" in include:
        response.popular = await view_repo.list_popular_views(
            session, limit=popular_limit, user_id=_user_id(user),
            readable=clause,
        )

    await _annotate_source_kinds(session, response.items + (response.popular or []), sets)
    return response


async def authorize_view_create(
    claims: PermissionClaims,
    session: AsyncSession,
    *,
    workspace_id: str,
    data_source_id: Optional[str],
    visibility: Optional[str],
) -> None:
    """Refuse a new view the caller may not create. Every way a view is born goes through
    here (``POST /views`` and the import), so the rules cannot drift between them.

    ``workspace:view:create`` in the target workspace; creating straight to ``enterprise``
    additionally needs ``workspace:view:publish`` (the same gate as the visibility endpoint —
    a birth certificate is not a bypass).
    """
    if visibility is not None and visibility not in (
        "private", "workspace", "enterprise",
    ):
        # Validate before the DB CHECK constraint turns this into a 500.
        raise HTTPException(
            status_code=422,
            detail="visibility must be one of: private, workspace, enterprise",
        )
    await playground_policy.assert_visibility(session, workspace_id, visibility)

    key = claims.key_scope
    if key is not None:
        # A new view lands in a workspace, not in any view or data source the
        # key may have been limited to, so creating one needs the whole
        # workspace in reach. Creating it straight onto the enterprise tier
        # needs the key's own publish: in an open workspace the rules below
        # let any creator publish at birth, and a key minted to build views
        # was not minted to share them with everyone.
        if not (
            key.allows("workspace:view:create")
            and key.selects_workspace(workspace_id)
        ):
            raise api_key_errors.out_of_scope(
                "This API key cannot create views in this workspace.",
            )
        if visibility == "enterprise" and not key.allows("workspace:view:publish"):
            raise api_key_errors.key_forbidden(
                "api_key_cannot_publish",
                "This API key was not given permission to publish views.",
            )

    if rbac_flag("RBAC_ENFORCE_VIEWS"):
        from backend.app.services.permission_service import has_permission
        if not has_permission(
            claims, "workspace:view:create", workspace_id=workspace_id,
        ):
            raise HTTPException(
                status_code=403,
                detail="Missing permission: workspace:view:create",
            )
        if visibility == "enterprise":
            # The platform ceiling binds everyone, including the people who
            # hold the publish permission — a limit only non-admins obey is
            # not a limit. Below it, an 'open' workspace lets any creator
            # publish, unless the source itself is restricted.
            platform = await resolve_enterprise_view_policy(session)
            if platform == "off":
                raise feature_disabled("enterpriseViewPolicy")
            has_perm = view_access.can_publish_in_workspace(claims, workspace_id)
            if not has_perm:
                open_ws = await _publish_policy(session, workspace_id) == "open"
                restricted = await _source_is_restricted(
                    session, workspace_id, data_source_id,
                )
                if platform == "request" or not open_ws or restricted:
                    raise HTTPException(
                        status_code=403,
                        detail="Missing permission: workspace:view:publish",
                    )

    # The source it reads must be live and in this workspace — and stay there until the view
    # is saved: a move of the source either waits for the view and takes it along, or has
    # finished, and the view is refused rather than stranded in the workspace the source left.
    if data_source_id is not None and not await data_source_repo.hold_in_workspace(
        session, data_source_id, workspace_id,
    ):
        raise HTTPException(
            status_code=422, detail="That data source isn't part of this workspace.",
        )


async def _template_version(
    session: AsyncSession, template_id: Optional[str], version: Optional[int],
) -> Optional[int]:
    """The version of ``template_id`` a view's layers match: the one the client
    applied, when that version exists, else the current one. None without a
    template."""
    template = await session.get(ContextModelORM, template_id) if template_id else None
    if template is None:
        return None
    return version if version is not None and 1 <= version <= template.version else template.version


@router.post("/", response_model=ViewResponse, status_code=201)
async def create_view(
    req: ViewCreateRequest = Body(...),
    user=Depends(get_optional_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
):
    """Create a new view. workspaceId is required.

    Captures the current ontology digest on the new row so later edits
    can detect ontology drift. Records created_by as the authenticated
    user's ID so views can be filtered by creator in the Explorer.

    Authorization: requires ``workspace:view:create`` in the target
    workspace; creating straight to ``enterprise`` additionally
    requires ``workspace:view:publish`` (the same gate as the
    visibility endpoint — a birth certificate is not a bypass).
    """
    await authorize_view_create(
        claims, session, workspace_id=req.workspace_id,
        data_source_id=req.data_source_id, visibility=req.visibility,
    )
    # What a view is made from — a query's members (``membership``), a search
    # (``search``) — is the server's to write, checked by the routes that make
    # such views: a client's copy here would be stored unchecked.
    if isinstance(req.config, dict):
        req.config.pop("membership", None)
        req.config.pop("search", None)

    # Admin → Features → View modes. The admin picks which layouts this deployment offers; the
    # wizard hides the rest. Enforced here too, because a hidden button is not a rule.
    await ensure_view_mode_allowed(req.view_type, session)

    # A new layer rule that can never match is refused while the placement
    # contract is on (no-op when off). Checked here too: the wizard seeds its
    # rules through create, then re-sends them unchanged through PUT /layout.
    try:
        await view_repo.check_layer_rules(
            session, view_repo._base_reference_layout(req.config or {}), {},
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))

    # The layout template it was built from, kept only when it is one the
    # creator can use: a stale or foreign id would name a template they can't
    # see (and fail the foreign key).
    if req.context_model_id:
        req.context_model_id = await template_access.usable_template_id(
            session, user=user, claims=claims, template_id=req.context_model_id,
        )
    req.context_model_version = await _template_version(
        session, req.context_model_id, req.context_model_version,
    )

    digest = await _compute_ontology_digest(
        session, req.workspace_id, req.data_source_id,
    )
    view = await view_repo.create_view(
        session, req, ontology_digest=digest, user_id=_user_id(user),
    )
    await view_activity_repo.record_view_activity(
        session, view_id=view.id, workspace_id=view.workspace_id,
        action="created", actor=_user_id(user), summary=f'Created "{view.name}"',
    )
    return view


@router.get("/{view_id}", response_model=ViewResponse)
async def get_view(
    view_id: str = Path(...),
    branch_id: Optional[str] = Query(None, alias="branchId"),
    user=Depends(get_optional_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
    svc: GraphVersioningService = Depends(get_versioning_service),
):
    """Get a single view by ID, enriched with workspace context and favourite data.

    ``branchId`` (a draft ref) projects the branch-effective config — base ⊕ the
    branch's layout overlay — so a draft sees its own layer/scope edits; published
    and other branches see the base. Absent (or no overlay) → base, unchanged.

    The response carries everything a caller needs to boot the canvas
    WITHOUT workspace membership: the ``access`` capability envelope,
    the resolved data source (workspace primary when the view stores
    NULL), and its ``providerId``."""
    view_orm = await _load_view_orm(session, view_id)
    ctx = await _viewer_context(session, user, claims)
    if rbac_flag("RBAC_ENFORCE_VIEWS"):
        if not await view_access.can_read_view(session, ctx, view_orm):
            # 404 (not 403) so view existence stays private from
            # users with no access path.
            raise HTTPException(status_code=404, detail=f"View '{view_id}' not found")
    await require_branch_scope(session, svc, view_orm, branch_id,
                               actor=_user_id(user), claims=claims, write=False)

    await _record_break_glass_read(session, ctx, view_orm, user)

    view = await view_repo.get_view_enriched(
        session, view_id, user_id=_user_id(user), branch_id=branch_id,
    )
    if not view:
        raise HTTPException(status_code=404, detail=f"View '{view_id}' not found")

    # Resolve the effective data source so the frontend never needs the
    # (membership-gated) workspace list to find it.
    if view_orm.data_source_id:
        ds = await data_source_repo.get_data_source_orm(
            session, view_orm.data_source_id,
        )
    else:
        ds = await data_source_repo.get_primary_data_source(
            session, view_orm.workspace_id,
        )
        if ds is not None:
            view.data_source_id = ds.id
            view.data_source_name = ds.label or view.data_source_name
            view.data_source_classification = ds.classification
            view.data_source_trust_status = ds.trust_status
    if ds is not None:
        view.provider_id = ds.provider_id
    # Classified by the source just resolved (its own, else the workspace default).
    await _annotate_source_kinds(session, [view])

    view.audience = ViewAudience(
        workspaceMemberCount=await notification_repo.workspace_member_count(
            session, view_orm.workspace_id,
        ),
        explicitGrantCount=len(await grant_repo.list_grants_for_resource(
            session, resource_type="view", resource_id=view_id,
        )),
        platformUserCount=await notification_repo.platform_user_count(session),
    )
    view.access = ViewAccessInfo(**await view_access.compute_access_envelope(
        session, ctx, view_orm,
        workspace_policy=await _publish_policy(session, view_orm.workspace_id),
        source_restricted=await _source_is_restricted(
            session, view_orm.workspace_id, view_orm.data_source_id,
        ),
        # Nothing in the Playground goes out to everyone: for its views the tier isn't there.
        platform_policy=("off" if await playground_policy.playground_of(session, view_orm.workspace_id)
                         else await resolve_enterprise_view_policy(session)),
    ))
    if view.access.can_query_data_source and ds is not None:
        view.access.native_query_engine = await _native_query_engine(session, ds.provider_id)
    return view


async def _native_query_engine(session: AsyncSession, provider_id: Optional[str]) -> Optional[str]:
    """The engine a native query on a source of this provider runs on, if any."""
    if not provider_id:
        return None
    provider = await session.get(ProviderORM, provider_id)
    engine = provider.provider_type if provider is not None else None
    return engine if engine in ("falkordb", "neo4j") else None


@router.put("/{view_id}", response_model=ViewResponse)
async def update_view(
    view_id: str = Path(...),
    req: ViewUpdateRequest = Body(...),
    user=Depends(get_optional_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
):
    """Update an existing view.

    Refreshes the stored ontology digest to the CURRENT ontology state so
    subsequent edits will flag drift only for changes that happen after
    this save — every explicit save resets the drift baseline.

    ``visibility`` is NOT accepted here: it is a security field with its
    own authorization (publish gate) on ``PUT /views/{id}/visibility``.
    Rejecting loudly beats silently ignoring — an old client must never
    believe it changed sharing state when it didn't.
    """
    await _playground_owner_only(session, view_id, user, claims)
    if req.visibility is not None:
        raise HTTPException(
            status_code=422,
            detail=(
                "visibility cannot be changed here; "
                "use PUT /views/{view_id}/visibility"
            ),
        )

    existing = await view_repo.get_view(session, view_id)
    if not existing:
        raise HTTPException(status_code=404, detail=f"View '{view_id}' not found")

    if rbac_flag("RBAC_ENFORCE_VIEWS"):
        view_orm = await _load_view_orm(session, view_id)
        ctx = await _viewer_context(session, user, claims)
        if not await view_access.can_edit_view(session, ctx, view_orm):
            raise HTTPException(
                status_code=403,
                detail="Missing permission: workspace:view:edit",
            )

    # Only when the type CHANGES. Withdrawing a layout stops NEW work in it; a view already
    # built in that layout must stay editable, or "existing views keep working" — which is what
    # the admin is told — would be false the moment they renamed one.
    if req.view_type is not None and req.view_type != existing.view_type:
        await ensure_view_mode_allowed(req.view_type, session)

    # As on create: only a layout template the editor can use is recorded;
    # any other id leaves the view's provenance as it was.
    switching = bool(req.context_model_id) and req.context_model_id != existing.context_model_id
    if switching:
        req.context_model_id = await template_access.usable_template_id(
            session, user=user, claims=claims, template_id=req.context_model_id,
        )
        if req.context_model_id is None:
            req.context_model_version = None  # refused: provenance stays as it was
    # The version belongs to whichever template the view ends up naming.
    if req.context_model_version is not None or (switching and req.context_model_id):
        req.context_model_version = await _template_version(
            session, req.context_model_id or existing.context_model_id, req.context_model_version,
        )

    # Layer rules are not checked here: this route never writes the layout or scope (the
    # stored ones are kept, view_repo._keep_config_layout). They are checked where they are
    # authored, create and PUT /layout.
    digest = await _compute_ontology_digest(
        session, existing.workspace_id, existing.data_source_id,
    )
    view = await view_repo.update_view(
        session, view_id, req, ontology_digest=digest, user_id=_user_id(user),
    )
    if not view:
        raise HTTPException(status_code=404, detail=f"View '{view_id}' not found")
    changes = _view_update_changes(existing, req)
    if changes:
        await view_activity_repo.record_view_activity(
            session, view_id=view.id, workspace_id=view.workspace_id,
            action="updated", actor=_user_id(user),
            summary=_update_summary(changes), changes=changes,
        )
    return view


@router.put(
    "/{view_id}/template-version", response_model=ViewResponse,
    dependencies=[Depends(require_feature("layoutTemplatesEnabled"))],
)
async def set_view_template_version(
    view_id: str = Path(...),
    req: ViewTemplateVersionRequest = Body(...),
    user=Depends(get_optional_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
):
    """Record the version of its layout template a view's layers now match —
    after applying that version's changes, or choosing to keep the view's own.
    It is what the next update is measured against; the view itself is not
    edited."""
    existing = await view_repo.get_view(session, view_id)
    if not existing:
        raise HTTPException(status_code=404, detail=f"View '{view_id}' not found")
    if rbac_flag("RBAC_ENFORCE_VIEWS"):
        view_orm = await _load_view_orm(session, view_id)
        ctx = await _viewer_context(session, user, claims)
        if not await view_access.can_edit_view(session, ctx, view_orm):
            raise HTTPException(status_code=403, detail="Missing permission: workspace:view:edit")
    template = (
        await session.get(ContextModelORM, existing.context_model_id)
        if existing.context_model_id else None
    )
    if template is None:
        raise HTTPException(status_code=422, detail="This view was not built from a layout template.")
    if req.version > template.version:
        raise HTTPException(
            status_code=422, detail=f"The template has no version {req.version} yet.",
        )
    return await view_repo.set_context_model_version(
        session, view_id, req.version, user_id=_user_id(user),
    )


@router.put("/{view_id}/layout", response_model=ViewResponse)
async def update_view_layout(
    view_id: str = Path(...),
    req: ViewLayoutUpdateRequest = Body(...),
    branch_id: Optional[str] = Query(None, alias="branchId"),
    user=Depends(get_optional_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
    svc: GraphVersioningService = Depends(get_versioning_service),
):
    """Update a view's layer layout (layers + assignments) in isolation.

    Layout-only: does not touch name/description/content (other than
    entityScope)/filters/or any other config key — see
    ``view_repo.update_view_layout`` for the merge + validation logic.

    ``branchId`` — when a draft branch is editing, the frontend threads its
    active branch id here so the write lands on that branch's
    ``view_layout_overlays`` row instead of the published ``views.config``.
    This keeps a draft's layer/assignment edits from leaking to Published (or
    other branches) until the draft is promoted. Omitted (base/published edit)
    → the published row is updated in place, exactly as before.
    """
    await _playground_owner_only(session, view_id, user, claims)
    existing = await view_repo.get_view(session, view_id)
    if not existing:
        raise HTTPException(status_code=404, detail=f"View '{view_id}' not found")

    if rbac_flag("RBAC_ENFORCE_VIEWS"):
        view_orm = await _load_view_orm(session, view_id)
        ctx = await _viewer_context(session, user, claims)
        if not await view_access.can_edit_view(session, ctx, view_orm):
            raise HTTPException(
                status_code=403,
                detail="Missing permission: workspace:view:edit",
            )
    if branch_id:
        await require_branch_scope(session, svc, await _load_view_orm(session, view_id), branch_id,
                                   actor=_user_id(user), claims=claims, write=True)

    try:
        if branch_id:
            view = await view_repo.update_overlay_layout(
                session, view_id, branch_id, req,
            )
        else:
            view = await view_repo.update_view_layout(
                session, view_id, req, user_id=_user_id(user),
            )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    if not view:
        raise HTTPException(status_code=404, detail=f"View '{view_id}' not found")
    # A wizard save asks for its result to be recorded as a version, in this same
    # transaction. A draft write never is: the draft isn't the view yet, and its design
    # becomes a version when the draft is promoted.
    if req.checkpoint is not None and not branch_id:
        from backend.app.db.repositories import view_version_repo
        view_orm = await _load_view_orm(session, view_id)
        await view_version_repo.checkpoint(
            session, view_orm, source=req.checkpoint.source,
            actor=_user_id(user), message=req.checkpoint.message,
        )
    return view


@router.put(
    "/{view_id}/arrangement", response_model=ViewResponse,
    dependencies=[Depends(require_feature("graphExplorerEnabled"))],
)
async def update_view_arrangement(
    view_id: str = Path(...),
    req: ViewArrangementUpdateRequest = Body(...),
    user=Depends(get_optional_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
):
    """Set a Graph view's default arrangement on the new Graph canvas — what a reader who has
    not arranged it themselves first sees: what is open, how it is drawn, the cards moved by
    hand — or clear it (``arrangement: null``). Written on the published view only (a draft
    changes the graph, not this), and nothing else of the view's config changes."""
    await _playground_owner_only(session, view_id, user, claims)
    existing = await view_repo.get_view(session, view_id)
    if not existing:
        raise HTTPException(status_code=404, detail=f"View '{view_id}' not found")
    if rbac_flag("RBAC_ENFORCE_VIEWS"):
        view_orm = await _load_view_orm(session, view_id)
        ctx = await _viewer_context(session, user, claims)
        if not await view_access.can_edit_view(session, ctx, view_orm):
            raise HTTPException(status_code=403, detail="Missing permission: workspace:view:edit")
    arrangement = req.arrangement.model_dump(mode="json", by_alias=True, exclude_none=True) if req.arrangement else None
    view = await view_repo.update_view_arrangement(session, view_id, arrangement, user_id=_user_id(user))
    if not view:
        raise HTTPException(status_code=404, detail=f"View '{view_id}' not found")
    await view_activity_repo.record_view_activity(
        session, view_id=view_id, workspace_id=existing.workspace_id, action="updated", actor=_user_id(user),
        summary="Set its default arrangement on the Graph canvas" if arrangement else "Cleared its default arrangement on the Graph canvas",
        changes={"graphArrangement": "set" if arrangement else "cleared"},
    )
    return view


@router.delete("/{view_id}", status_code=204)
async def delete_view(
    view_id: str = Path(...),
    permanent: bool = Query(False),
    user=Depends(get_optional_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
):
    """Delete a view. Soft-deletes by default; pass ?permanent=true to remove from DB.

    Soft-delete: creator OR ``workspace:view:delete``.
    Hard-delete: ``workspace:admin`` only (per the action matrix).
    """
    await _playground_owner_only(session, view_id, user, claims)
    if rbac_flag("RBAC_ENFORCE_VIEWS"):
        # "Delete forever" targets views that are ALREADY in the trash —
        # the live-only default would 404 before the authz check runs.
        view_orm = await _load_view_orm(
            session, view_id, include_deleted=permanent,
        )
        ctx = await _viewer_context(session, user, claims)
        if permanent:
            allowed = view_access.can_hard_delete_view(ctx, view_orm)
            need = "workspace:admin"
        else:
            allowed = view_access.can_delete_view(ctx, view_orm)
            need = "workspace:view:delete"
        if not allowed:
            raise HTTPException(status_code=403, detail=f"Missing permission: {need}")

    existing = await view_repo.get_view(session, view_id)
    if permanent:
        # Destroying is the trash's button, never a shortcut past it: a view still
        # live (one left selected from another list, say) is refused, not destroyed.
        row = (await session.execute(
            select(ViewORM.deleted_at).where(ViewORM.id == view_id)
        )).first()
        if row is not None and row.deleted_at is None:
            raise HTTPException(
                status_code=409,
                detail="This view isn't in the trash. Move it to the trash first, then delete it forever.",
            )
        deleted = await view_repo.permanently_delete_view(session, view_id)
    else:
        deleted = await view_repo.delete_view(session, view_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"View '{view_id}' not found")
    # Soft-delete only: a hard-deleted view has no timeline to show anyway.
    if not permanent and existing:
        await view_activity_repo.record_view_activity(
            session, view_id=view_id, workspace_id=existing.workspace_id,
            action="deleted", actor=_user_id(user), summary=f'Deleted "{existing.name}"',
        )


@router.post("/{view_id}/restore", response_model=ViewResponse)
async def restore_view(
    view_id: str = Path(...),
    user=Depends(get_optional_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
):
    """Restore a soft-deleted view (workspace admin only)."""
    if rbac_flag("RBAC_ENFORCE_VIEWS"):
        view_orm = await _load_view_orm(session, view_id, include_deleted=True)
        ctx = await _viewer_context(session, user, claims)
        if not view_access.can_restore_view(ctx, view_orm):
            raise HTTPException(
                status_code=403,
                detail="Missing permission: workspace:admin",
            )

    restored = await view_repo.restore_view(session, view_id)
    if not restored:
        raise HTTPException(status_code=404, detail=f"View '{view_id}' not found or not deleted")
    view = await view_repo.get_view_enriched(session, view_id, user_id=_user_id(user))
    await view_activity_repo.record_view_activity(
        session, view_id=view_id, workspace_id=view.workspace_id if view else None,
        action="restored", actor=_user_id(user),
        summary=f'Restored "{view.name}"' if view else "Restored",
    )
    return view


_WAITING_IN_DRAFT = ("This view is waiting in a draft. It goes live, with the visibility chosen when "
                     "it was imported, when the draft is published.")


async def _refuse_while_in_draft(session: AsyncSession, view_id: str) -> None:
    """A view staged in a draft stays private until the draft goes live, and then takes the
    visibility chosen at import; its sharing tier can't be changed or requested meanwhile
    (explicit grants still can, to show it to the draft's reviewers)."""
    from sqlalchemy import select
    staged = (await session.execute(
        select(ViewORM.draft_branch_id).where(ViewORM.id == view_id)
    )).scalar_one_or_none()
    if staged:
        raise HTTPException(status_code=409, detail=_WAITING_IN_DRAFT)


@router.put("/{view_id}/visibility", response_model=ViewResponse)
async def update_view_visibility(
    view_id: str = Path(...),
    visibility: str = Body(..., embed=True),
    user=Depends(get_optional_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
):
    """Change the visibility of a view (private | workspace | enterprise).

    Base rule: creator or workspace admin. Any transition to or from
    ``enterprise`` additionally requires ``workspace:view:publish`` —
    publishing exposes the view and read-only access to its data source
    to every signed-in user, which is a governance act, not an edit.
    """
    if visibility not in ("private", "workspace", "enterprise"):
        raise HTTPException(status_code=422, detail="visibility must be one of: private, workspace, enterprise")
    await _refuse_while_in_draft(session, view_id)
    target = (await session.execute(select(ViewORM.workspace_id).where(ViewORM.id == view_id))).scalar_one_or_none()
    await playground_policy.assert_visibility(session, target, visibility)

    if rbac_flag("RBAC_ENFORCE_VIEWS"):
        view_orm = await _load_view_orm(session, view_id)
        ctx = await _viewer_context(session, user, claims)
        if not view_access.can_change_visibility(ctx, view_orm, to=visibility):
            raise HTTPException(
                status_code=403,
                detail="Only the creator or a workspace admin can change visibility",
            )
        publishing = view_orm.visibility != "enterprise" and visibility == "enterprise"
        unpublishing = view_orm.visibility == "enterprise" and visibility != "enterprise"
        if publishing:
            platform = await resolve_enterprise_view_policy(session)
            if platform == "off":
                raise feature_disabled("enterpriseViewPolicy")
            policy = await _publish_policy(session, view_orm.workspace_id)
            restricted = await _source_is_restricted(
                session, view_orm.workspace_id, view_orm.data_source_id,
            )
            if not view_access.can_publish_under_policy(
                ctx, view_orm, policy=policy, source_restricted=restricted,
                platform_policy=platform,
            ):
                raise HTTPException(
                    status_code=403,
                    detail="Missing permission: workspace:view:publish",
                )
        elif unpublishing:
            # Same standing as publishing, minus the platform ceiling —
            # otherwise a deployment switching to 'off' would strand every
            # view it had already published, with nobody able to close them.
            if not view_access.can_unpublish(
                ctx, view_orm,
                policy=await _publish_policy(session, view_orm.workspace_id),
                source_restricted=await _source_is_restricted(
                    session, view_orm.workspace_id, view_orm.data_source_id,
                ),
            ):
                raise HTTPException(
                    status_code=403,
                    detail="Missing permission: workspace:view:publish",
                )

    existing = await view_repo.get_view(session, view_id)
    view = await view_repo.update_visibility(
        session, view_id, visibility, user_id=_user_id(user),
    )
    if not view:
        raise HTTPException(status_code=404, detail=f"View '{view_id}' not found")
    if existing and existing.visibility != visibility:
        await view_activity_repo.record_view_activity(
            session, view_id=view_id, workspace_id=view.workspace_id,
            action="visibility_changed", actor=_user_id(user),
            summary=f"Visibility {existing.visibility} → {visibility}",
            changes={"visibility": {"from": existing.visibility, "to": visibility}},
        )
        # Publishing is open by default, so the control is after the fact
        # rather than before it: whoever governs this workspace hears
        # about it and can unpublish. Silence would make "open" mean
        # "unsupervised".
        if visibility == "enterprise":
            await notification_repo.notify(
                session,
                user_ids=await notification_repo.users_who_can(
                    session,
                    workspace_id=view.workspace_id,
                    permission="workspace:view:publish",
                ),
                kind="view.published",
                title=f'"{view.name}" was published to everyone',
                body="Anyone signed in can now open it. You can unpublish it from the workspace's Views tab.",
                link=f"/views/{view_id}",
                actor_id=_user_id(user),
                resource_type="view",
                resource_id=view_id,
            )
    return view



# ── Publication requests ─────────────────────────────────────────────
#
# ``workspace:view:publish`` is the right gate for exposing a view (and
# read-only access to its data source) to the whole platform. But a
# permission with no path around it is a dead end, and the product
# intent is the opposite: any member should be able to share their work
# with the wider world. So a member who cannot publish can ASK, in one
# click, and whoever holds the permission answers. Workspaces that
# don't want the ceremony set ``publish_policy='open'`` and members
# publish directly.

@router.post("/{view_id}/publish-request", response_model=ViewResponse)
async def request_publication(
    view_id: str = Path(...),
    note: Optional[str] = Body(None, embed=True),
    user: User = Depends(get_current_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
):
    """Ask for this view to be published platform-wide.

    Open to whoever owns the view's sharing settings (creator or
    workspace admin) — the same bar as changing visibility, since this
    is the one visibility they cannot set themselves. Asking grants
    nothing; it queues the question for a publish-permission holder.
    """
    view_orm = await _load_view_orm(session, view_id)
    ctx = await _viewer_context(session, user, claims)
    if rbac_flag("RBAC_ENFORCE_VIEWS") and not view_access.can_request_publish(ctx, view_orm):
        raise HTTPException(
            status_code=403,
            detail="Only the view's owner or a workspace admin can request publication",
        )
    if view_orm.visibility == "enterprise":
        raise HTTPException(status_code=409, detail="This view is already published")
    if view_orm.draft_branch_id:
        raise HTTPException(status_code=409, detail=_WAITING_IN_DRAFT)
    await playground_policy.assert_visibility(session, view_orm.workspace_id, "enterprise")

    view_orm.publish_requested_by = user.id
    view_orm.publish_requested_at = datetime.now(timezone.utc).isoformat()
    view_orm.publish_request_note = (note or "").strip() or None
    view_orm.updated_at = ViewORM.updated_at      # asking is not an edit (_clear_publish_request)
    await session.flush()
    await view_activity_repo.record_view_activity(
        session, view_id=view_id, workspace_id=view_orm.workspace_id,
        action="publish_requested", actor=user.id,
        summary="Requested publication to everyone",
        changes={"note": view_orm.publish_request_note},
    )
    # A queue nobody is told about is not a queue.
    await notification_repo.notify(
        session,
        user_ids=await notification_repo.users_who_can(
            session,
            workspace_id=view_orm.workspace_id,
            permission="workspace:view:publish",
        ),
        kind="view.publish_requested",
        title=f'Publication requested: "{view_orm.name}"',
        body=view_orm.publish_request_note
             or "Someone asked to publish this view to everyone.",
        link=f"/views/{view_id}",
        actor_id=user.id,
        resource_type="view",
        resource_id=view_id,
    )
    return await _enriched_or_404(session, view_id, user)


@router.delete("/{view_id}/publish-request", status_code=204)
async def withdraw_publication_request(
    view_id: str = Path(...),
    user: User = Depends(get_current_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
):
    """Withdraw a pending request — the requester, or anyone who could
    have answered it."""
    view_orm = await _load_view_orm(session, view_id)
    ctx = await _viewer_context(session, user, claims)
    if rbac_flag("RBAC_ENFORCE_VIEWS") and not view_access.can_withdraw_publish_request(ctx, view_orm):
        raise HTTPException(status_code=403, detail="Not your request to withdraw")
    _clear_publish_request(view_orm)
    await session.flush()


@router.post("/{view_id}/publish-request/approve", response_model=ViewResponse)
async def approve_publication(
    view_id: str = Path(...),
    user: User = Depends(get_current_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
):
    """Approve a pending request: the view goes enterprise.

    Recorded as ``visibility_changed`` — the approval's whole point is
    the transition, and the timeline should say what happened, not how
    it was authorised (the request's own entry already says that).
    """
    view_orm = await _load_view_orm(session, view_id)
    ctx = await _viewer_context(session, user, claims)
    if rbac_flag("RBAC_ENFORCE_VIEWS") and not view_access.can_answer_publish_request(ctx, view_orm):
        raise HTTPException(
            status_code=403,
            detail="Missing permission: workspace:view:publish",
        )
    if not view_orm.publish_requested_at:
        raise HTTPException(status_code=409, detail="No pending publication request")

    if await resolve_enterprise_view_policy(session) == "off":
        # The queue can outlive the setting: a request filed while the
        # tier was available must not become a way around its withdrawal.
        raise feature_disabled("enterpriseViewPolicy")
    await playground_policy.assert_visibility(session, view_orm.workspace_id, "enterprise")

    previous = view_orm.visibility
    requester = view_orm.publish_requested_by
    _clear_publish_request(view_orm)
    view_orm.visibility = "enterprise"
    view_orm.updated_by = user.id
    # The visibility change is a settings edit, stamped as update_visibility stamps one.
    view_orm.updated_at = datetime.now(timezone.utc).isoformat()
    await session.flush()
    await view_activity_repo.record_view_activity(
        session, view_id=view_id, workspace_id=view_orm.workspace_id,
        action="visibility_changed", actor=user.id,
        summary=f"Published to everyone (requested by {requester or 'unknown'})",
        changes={
            "visibility": {"from": previous, "to": "enterprise"},
            "approvedRequestFrom": requester,
        },
    )
    await notification_repo.notify(
        session,
        user_ids=[requester] if requester else [],
        kind="view.publish_approved",
        title=f'"{view_orm.name}" is now published',
        body="Your request was approved — anyone signed in can open this view.",
        link=f"/views/{view_id}",
        actor_id=user.id,
        resource_type="view",
        resource_id=view_id,
    )
    return await _enriched_or_404(session, view_id, user)


@router.post("/{view_id}/publish-request/deny", response_model=ViewResponse)
async def deny_publication(
    view_id: str = Path(...),
    reason: Optional[str] = Body(None, embed=True),
    user: User = Depends(get_current_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
):
    """Decline a pending request. The view keeps its current visibility;
    the reason lands on the view's timeline so the asker learns why."""
    view_orm = await _load_view_orm(session, view_id)
    ctx = await _viewer_context(session, user, claims)
    if rbac_flag("RBAC_ENFORCE_VIEWS") and not view_access.can_answer_publish_request(ctx, view_orm):
        raise HTTPException(
            status_code=403,
            detail="Missing permission: workspace:view:publish",
        )
    if not view_orm.publish_requested_at:
        raise HTTPException(status_code=409, detail="No pending publication request")

    requester = view_orm.publish_requested_by
    _clear_publish_request(view_orm)
    await session.flush()
    await view_activity_repo.record_view_activity(
        session, view_id=view_id, workspace_id=view_orm.workspace_id,
        action="publish_denied", actor=user.id,
        summary=(reason or "").strip() or "Publication request declined",
        changes={"requestedBy": requester, "reason": (reason or "").strip() or None},
    )
    await notification_repo.notify(
        session,
        user_ids=[requester] if requester else [],
        kind="view.publish_denied",
        title=f'Publication declined: "{view_orm.name}"',
        body=(reason or "").strip()
             or "Your request to publish this view was declined.",
        link=f"/views/{view_id}",
        actor_id=user.id,
        resource_type="view",
        resource_id=view_id,
    )
    return await _enriched_or_404(session, view_id, user)

@router.post("/{view_id}/favourite", status_code=201)
async def favourite_view(
    view_id: str = Path(...),
    user: User = Depends(get_current_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
):
    """Favourite a view for the current user. Gated by view-read access
    (this endpoint previously had no check at all — anyone who knew an
    id could favourite it and write to its activity log)."""
    view_orm = await _load_view_orm(session, view_id)
    if rbac_flag("RBAC_ENFORCE_VIEWS"):
        ctx = await _viewer_context(session, user, claims)
        if not await view_access.can_read_view(session, ctx, view_orm):
            raise HTTPException(
                status_code=404, detail=f"View '{view_id}' not found",
            )
    created = await view_repo.favourite_view(session, view_id, _user_id(user))
    if created:
        await view_activity_repo.record_view_activity(
            session, view_id=view_id, workspace_id=view_orm.workspace_id,
            action="favourited", actor=_user_id(user), summary="Favourited",
        )
    return {"favourited": True, "created": created}


@router.delete("/{view_id}/favourite", status_code=204)
async def unfavourite_view(
    view_id: str = Path(...),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Remove favourite for the current user. No read check — removing
    your own bookmark must keep working after access is revoked, and a
    404 here only ever reflects the caller's own rows."""
    removed = await view_repo.unfavourite_view(session, view_id, _user_id(user))
    if not removed:
        raise HTTPException(status_code=404, detail="Favourite not found")
    view = await view_repo.get_view(session, view_id)
    if view:
        await view_activity_repo.record_view_activity(
            session, view_id=view_id, workspace_id=view.workspace_id,
            action="unfavourited", actor=_user_id(user), summary="Unfavourited",
        )


@router.get("/{view_id}/activity", response_model=List[view_activity_repo.ViewActivityEntry])
async def get_view_activity(
    view_id: str = Path(...),
    action: Optional[str] = Query(None),
    limit: int = Query(50, le=200),
    offset: int = Query(0, ge=0),
    user=Depends(get_optional_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
):
    """Per-view activity timeline, newest first. Gated by view-read access —
    whoever can see the view can see how it changed. Legacy views with no
    recorded activity get a synthesized 'created' anchor from their stamps."""
    if rbac_flag("RBAC_ENFORCE_VIEWS"):
        view_orm = await _load_view_orm(session, view_id)
        ctx = await _viewer_context(session, user, claims)
        if not await view_access.can_read_view(session, ctx, view_orm):
            raise HTTPException(status_code=404, detail=f"View '{view_id}' not found")
    return await view_activity_repo.get_view_activity(
        session, view_id, action=action, limit=limit, offset=offset,
    )


@router.get(
    "/workspace/{workspace_id}/activity",
    response_model=List[view_activity_repo.ViewActivityEntry],
)
async def get_workspace_view_activity(
    workspace_id: str = Path(...),
    limit: int = Query(30, le=100),
    offset: int = Query(0, ge=0),
    user=Depends(get_optional_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
):
    """Recent activity across all of a workspace's views (each entry carries the
    view name). Powers the governance-tab feed. Gated by workspace view-read."""
    if rbac_flag("RBAC_ENFORCE_VIEWS"):
        from backend.app.services.permission_service import has_permission
        if not has_permission(claims, "workspace:view:read", workspace_id=workspace_id):
            raise HTTPException(status_code=403, detail="Missing permission: workspace:view:read")
    return await view_activity_repo.get_workspace_activity(
        session, workspace_id, limit=limit, offset=offset,
    )


@router.get("/me/feed", response_model=List[view_activity_repo.ViewActivityEntry])
async def list_my_activity_feed(
    limit: int = Query(15, le=50),
    user=Depends(get_optional_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
):
    """Recent activity across every view the CURRENT USER can see — the
    dashboard's "What changed" feed.

    Path is ``/me/feed`` rather than ``/me/activity`` on purpose: the latter
    would bind ``/{view_id}/activity`` with view_id="me".

    The read scope is pushed into SQL (``readable_views_clause``), so the
    LIMIT applies to the caller's readable feed — the old over-fetch+trim
    starved users whose readable views were sparse relative to global
    activity.
    """
    clause, _scope = await _readable_clause(session, user, claims)
    if clause is None:
        # Kill-switch path: legacy unscoped feed.
        pairs = await view_activity_repo.get_recent_activity(session, limit=limit)
        return [entry for entry, _ in pairs][:limit]
    pairs = await view_activity_repo.get_recent_activity(
        session, limit=limit, readable=clause,
    )
    return [entry for entry, _ in pairs]


class MyDraftEntry(BaseModel):
    """One piece of the caller's unfinished work."""

    model_config = ConfigDict(populate_by_name=True)

    draft_id: str = Field(alias="draftId")
    graph_id: str = Field(alias="graphId")
    view_id: str = Field(alias="viewId")
    view_name: str = Field(alias="viewName")
    view_type: Optional[str] = Field(default=None, alias="viewType")
    workspace_id: Optional[str] = Field(default=None, alias="workspaceId")
    name: Optional[str] = None
    created_at: str = Field(alias="createdAt")
    updated_at: str = Field(alias="updatedAt")


async def _open_drafts_for(owner: str, limit: int) -> List[BranchORM]:
    """The caller's OPEN drafts, newest-touched first.

    Seam on purpose: ``graphver`` is a separate schema (and, in some
    deployments, a separate database) with **no cross-schema FKs to public** —
    ``originating_view_id`` is a logical reference, not a join key. So the branch
    read happens here, against the graphver session, and the endpoint stitches
    the view titles from the app DB. Tests stub this one function, because the
    SQLite test harness never creates the graphver tables.
    """
    async with graphver_session() as s:
        rows = (
            await s.execute(
                select(BranchORM)
                .where(
                    BranchORM.owner == owner,
                    BranchORM.status == "open",
                    BranchORM.kind.in_(("draft", "fork_draft")),
                    BranchORM.originating_view_id.is_not(None),
                )
                .order_by(BranchORM.updated_at.desc())
                .limit(limit)
            )
        ).scalars().all()
    return list(rows)


@router.get("/me/drafts", response_model=List[MyDraftEntry])
async def list_my_drafts(
    limit: int = Query(6, le=25),
    user=Depends(get_optional_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
):
    """The caller's unpublished drafts — "pick up where you left off".

    Until now this work was invisible the moment you navigated away from the view
    you were editing: every branch endpoint is scoped to a single graph, so
    nothing could answer "what have I left unfinished?". Drafts then rot quietly
    and resurface as somebody else's merge conflict.

    Only drafts the caller OWNS, and only those still readable: a draft whose view
    was deleted, or which the caller can no longer read, drops out rather than
    rendering a dead link.
    """
    owner = _user_id(user)
    if not owner or owner == "anonymous":
        return []

    # Over-fetch: some drafts will be dropped by the deleted/RBAC filters below.
    drafts = await _open_drafts_for(owner, limit * 3)
    if not drafts:
        return []

    view_ids = [d.originating_view_id for d in drafts if d.originating_view_id]
    rows = (
        await session.execute(
            select(ViewORM).where(
                ViewORM.id.in_(view_ids),
                ViewORM.deleted_at.is_(None),
            )
        )
    ).scalars().all()
    by_id = {v.id: v for v in rows}

    ctx = await _viewer_context(session, user, claims)
    enforce = rbac_flag("RBAC_ENFORCE_VIEWS")

    out: List[MyDraftEntry] = []
    for d in drafts:
        if len(out) >= limit:
            break
        view = by_id.get(d.originating_view_id)
        if view is None:
            continue  # view deleted since the draft was opened
        if enforce and not await view_access.can_read_view(session, ctx, view):
            continue
        out.append(
            MyDraftEntry(
                draftId=d.id,
                graphId=d.graph_id,
                viewId=view.id,
                viewName=view.name,
                viewType=view.view_type,
                workspaceId=view.workspace_id,
                name=d.name,
                createdAt=d.created_at,
                updatedAt=d.updated_at,
            )
        )
    return out


@router.get("/me/recent", response_model=List[view_repo.RecentViewEntry])
async def list_my_recent_views(
    limit: int = Query(5, le=20),
    user: User = Depends(get_current_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
):
    """The signed-in user's recently visited views — "Continue where you left off".

    Server-side and per-user, so it follows them across devices/browsers and is
    joined against the LIVE views (never a stale name, deleted views drop out).
    Also scoped by the caller's CURRENT read reach — a visit row is
    history, not a capability, so a view that went private drops out.
    """
    clause, _scope = await _readable_clause(session, user, claims)
    return await view_repo.list_recent_views(
        session, _user_id(user), limit=limit, readable=clause,
    )


@router.post("/{view_id}/visit", status_code=204)
async def record_visit(
    view_id: str = Path(...),
    user=Depends(get_optional_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
):
    """Record that the current user opened this view (drives the recents strip)."""
    if rbac_flag("RBAC_ENFORCE_VIEWS"):
        view_orm = await _load_view_orm(session, view_id)
        ctx = await _viewer_context(session, user, claims)
        if not await view_access.can_read_view(session, ctx, view_orm):
            raise HTTPException(status_code=404, detail=f"View '{view_id}' not found")
    await view_repo.record_view_visit(session, view_id, _user_id(user))


# ---------------------------------------------------------------------------
# The view's library: display rules, saved queries and reusable changes, and the pack
# ---------------------------------------------------------------------------

async def _library_view(
    session: AsyncSession, view_id: str, user, claims: PermissionClaims,
    *, edit: bool,
) -> tuple[ViewORM, bool]:
    """The view, if the caller may read it (404 otherwise, as ``get_view``),
    and whether they may edit it — a write refuses with 403 when they may
    not. With ``RBAC_ENFORCE_VIEWS`` off, anyone may do both, as for the
    view's layout."""
    view_orm = await _load_view_orm(session, view_id)
    if not rbac_flag("RBAC_ENFORCE_VIEWS"):
        return view_orm, True
    ctx = await _viewer_context(session, user, claims)
    if not await view_access.can_read_view(session, ctx, view_orm):
        raise HTTPException(status_code=404, detail=f"View '{view_id}' not found")
    can_edit = await view_access.can_edit_view(session, ctx, view_orm)
    if edit and not can_edit:
        raise HTTPException(status_code=403, detail="Missing permission: workspace:view:edit")
    return view_orm, can_edit


def _library_refusal(exc: view_library.LibraryError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail=exc.detail)


@router.get("/{view_id}/library", response_model=ViewLibrary)
async def get_view_library(
    view_id: str = Path(...),
    branch_id: Optional[str] = Query(None, alias="branchId"),
    user=Depends(get_optional_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
    svc: GraphVersioningService = Depends(get_versioning_service),
):
    """The view's display rules — a draft's own on ``branchId`` once it has
    changed its layout, else the published ones — and its saved queries,
    with whether the caller may change them."""
    view_orm, can_edit = await _library_view(session, view_id, user, claims, edit=False)
    await require_branch_scope(session, svc, view_orm, branch_id,
                               actor=_user_id(user), claims=claims, write=False)
    return await view_library.read_library(session, view_orm, branch_id, can_edit=can_edit)


@router.get("/{view_id}/library/from-other-views", response_model=List[OtherViewQuery])
async def list_queries_from_other_views(
    view_id: str = Path(...),
    user=Depends(get_optional_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
):
    """The queries saved on the workspace's other views the caller may open
    — those over this view's data source first — to load into this view,
    copy into its library, or make a display rule of. Not open to API keys:
    it reaches past the one view a key names."""
    view_orm, _ = await _library_view(session, view_id, user, claims, edit=False)
    clause, _scope = await _readable_clause(session, user, claims)
    return await view_library.read_queries_elsewhere(session, view_orm, clause)


@router.put("/{view_id}/library/rules/{rule_id}", response_model=List[dict])
async def put_view_rule(
    view_id: str = Path(...),
    rule_id: str = Path(..., min_length=1, max_length=128),
    rule: DisplayRule = Body(...),
    branch_id: Optional[str] = Query(None, alias="branchId"),
    user=Depends(get_optional_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
    svc: GraphVersioningService = Depends(get_versioning_service),
):
    """Add a display rule, or replace the one with this id where it stands.
    Only this rule is written: rules others changed meanwhile are kept.
    Returns the view's rules."""
    view_orm, _ = await _library_view(session, view_id, user, claims, edit=True)
    await require_branch_scope(session, svc, view_orm, branch_id,
                               actor=_user_id(user), claims=claims, write=True)
    try:
        return await view_library.put_rule(
            session, view_id, branch_id, rule.model_copy(update={"id": rule_id}),
        )
    except view_library.LibraryError as exc:
        raise _library_refusal(exc)


@router.delete("/{view_id}/library/rules/{rule_id}", response_model=List[dict])
async def delete_view_rule(
    view_id: str = Path(...),
    rule_id: str = Path(...),
    branch_id: Optional[str] = Query(None, alias="branchId"),
    user=Depends(get_optional_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
    svc: GraphVersioningService = Depends(get_versioning_service),
):
    """Remove a display rule (no error when it is already gone). Returns the
    view's rules."""
    view_orm, _ = await _library_view(session, view_id, user, claims, edit=True)
    await require_branch_scope(session, svc, view_orm, branch_id,
                               actor=_user_id(user), claims=claims, write=True)
    try:
        return await view_library.delete_rule(session, view_id, branch_id, rule_id)
    except view_library.LibraryError as exc:
        raise _library_refusal(exc)


@router.put("/{view_id}/library/rules", response_model=List[dict])
async def order_view_rules(
    view_id: str = Path(...),
    order: LibraryOrder = Body(...),
    branch_id: Optional[str] = Query(None, alias="branchId"),
    user=Depends(get_optional_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
    svc: GraphVersioningService = Depends(get_versioning_service),
):
    """Put the view's display rules in the order ``ids`` names them; rules
    it leaves out (added meanwhile) follow, in their order. Returns the
    view's rules."""
    view_orm, _ = await _library_view(session, view_id, user, claims, edit=True)
    await require_branch_scope(session, svc, view_orm, branch_id,
                               actor=_user_id(user), claims=claims, write=True)
    try:
        return await view_library.order_rules(session, view_id, branch_id, order.ids)
    except view_library.LibraryError as exc:
        raise _library_refusal(exc)


@router.put("/{view_id}/library/queries/{query_id}", response_model=SavedQuery)
async def put_view_query(
    view_id: str = Path(...),
    query_id: str = Path(..., min_length=1, max_length=128),
    body: SavedQueryInput = Body(...),
    user=Depends(get_optional_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
):
    """Save a query in the view's library under this id — a new one, or a
    new name, description or search for one it has. Saved queries belong
    to the view, whichever branch is open."""
    await _library_view(session, view_id, user, claims, edit=True)
    try:
        return await view_library.put_query(
            session, view_id, query_id, body, actor=_user_id(user),
        )
    except view_library.LibraryError as exc:
        raise _library_refusal(exc)


@router.delete("/{view_id}/library/queries/{query_id}", status_code=204)
async def delete_view_query(
    view_id: str = Path(...),
    query_id: str = Path(...),
    user=Depends(get_optional_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
):
    """Remove a saved query (no error when it is already gone)."""
    await _library_view(session, view_id, user, claims, edit=True)
    await view_library.delete_query(session, view_id, query_id)


@router.put("/{view_id}/library/queries", response_model=List[SavedQuery])
async def order_view_queries(
    view_id: str = Path(...),
    order: LibraryOrder = Body(...),
    user=Depends(get_optional_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
):
    """Put the view's saved queries in the order ``ids`` names them; any it
    leaves out follow. Returns the view's saved queries."""
    await _library_view(session, view_id, user, claims, edit=True)
    await view_library.order_queries(session, view_id, order.ids)
    return await view_library.read_queries(session, view_id)


@router.get("/{view_id}/library/reusable-changes/from-other-views", response_model=List[OtherViewReusableChange])
async def list_reusable_changes_from_other_views(
    view_id: str = Path(...),
    user=Depends(get_optional_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
):
    """The reusable changes saved on the workspace's other views the caller
    may open — those over this view's data source first — to run in this
    view. Not open to API keys: it reaches past the one view a key names."""
    view_orm, _ = await _library_view(session, view_id, user, claims, edit=False)
    clause, _scope = await _readable_clause(session, user, claims)
    return await view_library.read_reusable_changes_elsewhere(session, view_orm, clause)


@router.put("/{view_id}/library/reusable-changes/{change_id}", response_model=ReusableChange)
async def put_view_reusable_change(
    view_id: str = Path(...),
    change_id: str = Path(..., min_length=1, max_length=128),
    body: ReusableChangeInput = Body(...),
    user=Depends(get_optional_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
):
    """Save a reusable change in the view's library under this id — a new
    one, or a new name, description, operation or target for one it has. Its
    target is the whole view, a key, a layer by name or a predicate, never
    ids. Reusable changes belong to the view, whichever branch is open."""
    await _library_view(session, view_id, user, claims, edit=True)
    try:
        return await view_library.put_reusable_change(
            session, view_id, change_id, body, actor=_user_id(user),
        )
    except view_library.LibraryError as exc:
        raise _library_refusal(exc)


@router.delete("/{view_id}/library/reusable-changes/{change_id}", status_code=204)
async def delete_view_reusable_change(
    view_id: str = Path(...),
    change_id: str = Path(...),
    user=Depends(get_optional_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
):
    """Remove a reusable change (no error when it is already gone)."""
    await _library_view(session, view_id, user, claims, edit=True)
    await view_library.delete_reusable_change(session, view_id, change_id)


@router.put("/{view_id}/library/reusable-changes", response_model=List[ReusableChange])
async def order_view_reusable_changes(
    view_id: str = Path(...),
    order: LibraryOrder = Body(...),
    user=Depends(get_optional_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
):
    """Put the view's reusable changes in the order ``ids`` names them; any
    it leaves out follow. Returns the view's reusable changes."""
    await _library_view(session, view_id, user, claims, edit=True)
    await view_library.order_reusable_changes(session, view_id, order.ids)
    return await view_library.read_reusable_changes(session, view_id)


@router.get("/{view_id}/library/export")
async def export_view_library(
    view_id: str = Path(...),
    branch_id: Optional[str] = Query(None, alias="branchId"),
    user=Depends(get_optional_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
    svc: GraphVersioningService = Depends(get_versioning_service),
):
    """The view's display rules and saved queries as a pack — a JSON file to
    import into another view. Anyone who can open the view can export it."""
    view_orm, _ = await _library_view(session, view_id, user, claims, edit=False)
    await require_branch_scope(session, svc, view_orm, branch_id,
                               actor=_user_id(user), claims=claims, write=False)
    pack = await view_library.export_pack(session, view_orm, branch_id)
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", view_orm.name or "").strip("-.") or "view"
    return JSONResponse(
        content=pack.model_dump(by_alias=True, mode="json", exclude_none=True),
        headers={"Content-Disposition": f'attachment; filename="{stem[:80]}.library.json"'},
    )


@router.post("/{view_id}/library/import", response_model=LibraryImportResult)
async def import_view_library(
    view_id: str = Path(...),
    pack: LibraryPack = Body(...),
    strategy: ImportStrategy = Query("merge"),
    dry_run: bool = Query(True, alias="dryRun"),
    branch_id: Optional[str] = Query(None, alias="branchId"),
    user=Depends(get_optional_user),
    claims: PermissionClaims = Depends(get_permission_claims),
    session: AsyncSession = Depends(get_db_session),
    svc: GraphVersioningService = Depends(get_versioning_service),
):
    """What importing a pack would do, item by item (``dryRun``, the
    default) — or do it. ``merge`` adds what the view doesn't have, ``copy``
    adds everything, ``replace`` removes the view's rules and queries first.
    Every item is checked as its kind is when saved; one that fails is
    refused, and the rest still import."""
    view_orm, can_edit = await _library_view(session, view_id, user, claims, edit=True)
    await require_branch_scope(session, svc, view_orm, branch_id,
                               actor=_user_id(user), claims=claims, write=not dry_run)
    try:
        return await view_library.import_pack(
            session, view_orm, branch_id, pack, strategy=strategy, dry_run=dry_run,
            actor=_user_id(user), can_edit=can_edit,
        )
    except view_library.LibraryError as exc:
        raise _library_refusal(exc)
