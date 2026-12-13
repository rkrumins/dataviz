from fastapi import APIRouter, Depends

from backend.app.api.v1.capability_gate import (
    require_ds_read_or_view,
    require_ws_read_or_view,
)
from backend.app.auth.dependencies import requires
from .revision_gate import revision_gate
from .versioning_gate import versioning_write_gate
from .endpoints import (
    metrics as metrics_endpoint,
    graph, graph_export, graph_members, graph_member_sets, graph_view_feed, graph_view_members, canvas,
    assignments, providers,
    ontologies, workspaces,
    assets, catalog, views, features, layout_templates,
    auth, users, announcements, aggregation, freshness, stats_admin,
    insights, me, system_status, redis_config, platform_settings, profiling,
    graph_store,
    groups, workspace_members, view_grants, view_versions, view_transfer, view_saved_filters,
    view_membership, search_views,
    role_bindings,
    permissions_admin, access_requests, access_reviews, rbac_search, directory, notifications,
    workspace_directory, data_source_transfers, workspace_requests, workspace_groups, data_requests,
    discussions, data_source_contacts, data_source_metadata, people,
    versioning,
    versioning_admin,
    review_center,
    playground,
    versioned_graph_settings,
    versioned_graph_health,
    graph_digest,
    admin_idp_groups,
    idp_links,
    admin_idp_providers,
    admin_user_identities,
    admin_users_lookup,
    admin_sso_config,
    me_identities,
    activity,
    audit,
    sso_activity,
    sso_failures,
    branding,
    telemetry,
    analytics,
    people_activity,
    content_insights,
    api_keys,
    service_accounts,
)
from backend.auth_service.api.router import router as auth_session_router

api_router = APIRouter()

# ── Auth & user routers ───────────────────────────────────────────────
# Two routers under /auth:
#   * auth_session_router (auth_service): /login, /logout, /refresh, /me
#     — cookie-based session lifecycle, owned by the extractable auth service.
#   * auth.router (legacy): /signup, /forgot-password, /reset-password,
#     /verify-invite — flows that don't issue session cookies. Will follow
#     into the auth service in a later move.
# Prometheus scrape, at /api/v1/metrics (this router is mounted under
# /api/v1). Point the scrape config at that path; the route itself 404s
# unless METRICS_ENABLED says otherwise (see the module).
api_router.include_router(
    metrics_endpoint.router, tags=["metrics"],
)
api_router.include_router(
    auth_session_router, prefix="/auth", tags=["auth"],
)
api_router.include_router(
    auth.router, prefix="/auth", tags=["auth"],
)
api_router.include_router(
    users.router, prefix="/users", tags=["users"],
)
# A service account is not a person: the routes about one 404 for it.
api_router.include_router(
    users.admin_router, prefix="/admin/users", tags=["admin:users"],
    dependencies=[Depends(service_accounts.people_only)],
)
# RBAC Phase 1: /me/permissions for FE permission hydration.
api_router.include_router(
    me.router, prefix="/me", tags=["me"],
)
# API keys: a person's own (browser session), a key describing or revoking
# itself, and the inventory for administrators.
api_router.include_router(
    api_keys.router, prefix="/me/api-keys", tags=["me:api-keys"],
)
api_router.include_router(
    api_keys.self_router, prefix="/api-keys", tags=["api-keys"],
)
api_router.include_router(
    api_keys.admin_router, prefix="/admin/api-keys", tags=["admin:api-keys"],
)
api_router.include_router(
    api_keys.admin_users_router, prefix="/admin/users", tags=["admin:api-keys"],
)
# Service accounts: principals that never sign in, for integrations to run as.
api_router.include_router(
    service_accounts.admin_router, prefix="/admin/service-accounts",
    tags=["admin:service-accounts"],
)
api_router.include_router(
    service_accounts.me_router, prefix="/me/service-accounts", tags=["me:service-accounts"],
)
# A service account's keys: the same routes as a person's own, for its managers.
api_router.include_router(
    api_keys.router, prefix="/me/service-accounts/{account_id}/api-keys",
    tags=["me:service-accounts"], dependencies=[Depends(api_keys.service_account_path)],
)

# ── Admin routers (workspace-centric) ───────────────────────────────
# Phase 18: router-level ``system:admin`` gates dropped from providers /
# catalog / ontologies. Each route now declares its own gate (read paths
# use ``workspace:*:read`` with ``workspace_any=True``; write paths
# escalate to ``workspace:*:manage`` or ``system:admin``). Handlers
# filter list results to what the caller's workspaces touch.
api_router.include_router(
    providers.router, prefix="/admin/providers", tags=["admin:providers"],
)
api_router.include_router(
    catalog.router, prefix="/admin/catalog", tags=["admin:catalog"],
)
api_router.include_router(
    platform_settings.router, prefix="/admin/platform",
    tags=["admin:platform"],
)
api_router.include_router(
    ontologies.router, prefix="/admin/ontologies", tags=["admin:ontologies"],
)
api_router.include_router(
    workspaces.router, prefix="/admin/workspaces", tags=["admin:workspaces"],
)
api_router.include_router(
    features.router, prefix="/admin/features", tags=["admin:features"],
    dependencies=[Depends(requires("system:admin"))],
)
# Disaster recovery and the fleet inventory of the versioned graphs' FalkorDB projections; each
# route needs system:admin.
api_router.include_router(
    versioning_admin.router, prefix="/admin/versioning", tags=["admin:versioning"],
)
# Versioned-graph settings (services/settings): the platform's values, for system admins; and the
# registry they are explained by, for anyone signed in. A workspace's and a graph's are mounted
# with the versioning router below.
api_router.include_router(
    versioned_graph_settings.platform_router, prefix="/admin/versioning/settings",
    tags=["admin:versioning"],
)
# What happened, counted where it happened (services/settings/signals.py): system admins.
api_router.include_router(
    versioned_graph_health.signals_router, prefix="/admin/versioning/signals",
    tags=["admin:versioning"],
)
api_router.include_router(
    versioned_graph_settings.schema_router, prefix="/settings/versioned-graphs",
    tags=["settings:versioned-graphs"],
)
# Public read-only flag values — the app shell needs them before/without a
# session (mirrors branding.public_router). Values only, never admin metadata.
api_router.include_router(
    features.public_router, prefix="/features", tags=["features"],
)
api_router.include_router(
    announcements.admin_router, prefix="/admin/announcements", tags=["admin:announcements"],
)
# Product telemetry — auth-required event ingest + admin read of aggregates.
api_router.include_router(
    telemetry.router, prefix="/telemetry", tags=["telemetry"],
)
api_router.include_router(
    telemetry.admin_router, prefix="/admin/telemetry", tags=["admin:telemetry"],
)

# Platform analytics — business insights (growth, engagement, per-workspace).
# Gated inside the module on system:audit:read OR system:org-admin.
api_router.include_router(
    analytics.router, prefix="/admin/analytics", tags=["admin:analytics"],
)

# People analytics — each person's activity, per workspace and per day. Its own
# access rule (services/people_scope): analytics administrators see everyone,
# workspace admins their workspace's people, everyone themselves.
api_router.include_router(
    people_activity.router, prefix="/admin/analytics/people", tags=["admin:analytics"],
)

# Usage figures ON the content, for whoever can already see it. Deliberately
# NOT under /admin and not analytics-gated: it returns counts and dates with no
# identities, scoped by the same read rule the catalogue lists with.
api_router.include_router(
    content_insights.router, prefix="/insights", tags=["insights"],
)

# ── RBAC Phase 2 admin surface ───────────────────────────────────────
# Group CRUD + membership; per-workspace member bindings; per-view
# explicit grants; and the role-binding audit endpoint. All require
# the appropriate RBAC permission via ``requires(...)``.
api_router.include_router(
    groups.router, prefix="/admin/groups", tags=["admin:rbac:groups"],
)
api_router.include_router(
    workspace_members.router,
    prefix="/admin/workspaces/{ws_id}/members",
    tags=["admin:rbac:workspace-members"],
)
# A workspace's groups: every group bound in it, and those it owns, which its
# admins manage there.
api_router.include_router(
    workspace_groups.router,
    prefix="/admin/workspaces/{ws_id}/groups",
    tags=["admin:rbac:workspace-groups"],
)
api_router.include_router(
    role_bindings.router,
    prefix="/admin/role-bindings",
    tags=["admin:rbac:audit"],
)
# Permissions catalogue + role definitions + per-user access map.
# Backs the Permissions admin page (Role matrix, By-user lens).
api_router.include_router(
    permissions_admin.router,
    prefix="/admin",
    tags=["admin:rbac:permissions"],
)
api_router.include_router(
    view_grants.router,
    prefix="/views/{view_id}/grants",
    tags=["views:grants"],
)
# The history of a view's design (not graph version control). Included before
# views.router like the grants above, so no `/{view_id}` route can capture it.
api_router.include_router(
    view_versions.router,
    prefix="/views/{view_id}/versions",
    tags=["views:versions"],
)
# Moving views between environments (export / import files). Before views.router
# for the same reason: `/views/transfer/...` must never reach a `/{view_id}` route.
api_router.include_router(
    view_transfer.router,
    prefix="/views/transfer",
    tags=["views:transfer"],
)
# A person's saved Explorer filters. Before views.router like the routes above:
# `/views/saved-filters` must never reach a `/{view_id}` route.
api_router.include_router(
    view_saved_filters.router,
    prefix="/views/saved-filters",
    tags=["views:saved-filters"],
)
# Views made from a query: `/views/from-members` and `/views/{view_id}/membership/...`.
# Before views.router for the same reason as the routes above.
api_router.include_router(
    view_membership.router,
    prefix="/views",
    tags=["views:membership"],
)
# Subset views: `/views/from-search`, `/views/{view_id}/search` and `/views/{view_id}/subsets`.
# Before views.router for the same reason.
api_router.include_router(
    search_views.router,
    prefix="/views",
    tags=["views:subsets"],
)
# The bell — every route is scoped to the calling user by construction.
api_router.include_router(
    notifications.router,
    prefix="/me/notifications",
    tags=["me:notifications"],
)
# People/group directory for share pickers — any signed-in user (the
# route itself enforces authentication; see directory.py for why it is
# deliberately not admin-gated).
api_router.include_router(
    directory.router,
    prefix="/directory",
    tags=["directory"],
)

# RBAC Phase 4.3 — self-service access requests.
# Mounted on four prefixes so the auth gate is naturally scoped: any-user
# submit, any-user "my requests", one workspace's list, and answering.
api_router.include_router(
    access_requests.public_router,
    prefix="/access-requests",
    tags=["access-requests"],
)
api_router.include_router(
    access_requests.me_router,
    prefix="/me",
    tags=["me:access-requests"],
)
api_router.include_router(
    access_requests.admin_ws_router,
    prefix="/admin/workspaces/{ws_id}/access-requests",
    tags=["admin:access-requests:inbox"],
)
api_router.include_router(
    access_requests.admin_router,
    prefix="/admin/access-requests",
    tags=["admin:access-requests"],
)
# Workspace requests — anyone asks for a workspace of their own; whoever creates
# workspaces answers. Three prefixes, like access requests: ask, "my requests",
# and answering.
api_router.include_router(
    workspace_requests.public_router,
    prefix="/workspace-requests",
    tags=["workspace-requests"],
)
api_router.include_router(
    workspace_requests.me_router,
    prefix="/me",
    tags=["me:workspace-requests"],
)
api_router.include_router(
    workspace_requests.admin_router,
    prefix="/admin/workspace-requests",
    tags=["admin:workspace-requests"],
)
# Data requests — a workspace's readers ask for data to be connected to it; the
# platform team (and the workspace's admins, or the source's named contacts) connect it. Three prefixes:
# one workspace's, "my requests", and the platform team's queue.
api_router.include_router(
    data_requests.ws_router,
    prefix="/admin/workspaces/{ws_id}/data-requests",
    tags=["admin:data-requests:workspace"],
)
api_router.include_router(
    data_requests.me_router,
    prefix="/me",
    tags=["me:data-requests"],
)
api_router.include_router(
    data_requests.admin_router,
    prefix="/admin/data-requests",
    tags=["admin:data-requests"],
)
# Questions and conversations about views and data sources, and the data contacts
# a source names to answer them.
api_router.include_router(
    discussions.router,
    prefix="/discussions",
    tags=["discussions"],
)
api_router.include_router(
    discussions.me_router,
    prefix="/me",
    tags=["me:discussions"],
)
api_router.include_router(
    people.router,
    prefix="/people",
    tags=["people"],
)
api_router.include_router(
    data_source_contacts.router,
    prefix="/admin/workspaces/{ws_id}/data-sources/{ds_id}/contacts",
    tags=["admin:data-source-contacts"],
)
# A data source's details: description, links, tags, and whether to trust it.
api_router.include_router(
    data_source_metadata.router,
    prefix="/admin/workspaces/{ws_id}/data-sources/{ds_id}/metadata",
    tags=["admin:data-source-metadata"],
)
# Access reviews — a workspace admin keeps or removes each grant.
api_router.include_router(
    access_reviews.router,
    prefix="/admin/workspaces/{ws_id}/access-reviews",
    tags=["admin:access-reviews"],
)
# Moving a data source, with its views, to another workspace — directly or
# by asking the destination. Three prefixes so the gate is naturally scoped:
# one source, one workspace's requests, and the parties answering.
api_router.include_router(
    data_source_transfers.source_router,
    prefix="/admin/workspaces/{workspace_id}/data-sources/{ds_id}",
    tags=["admin:data-source-transfers"],
)
api_router.include_router(
    data_source_transfers.workspace_router,
    prefix="/admin/workspaces/{workspace_id}/data-source-transfers",
    tags=["admin:data-source-transfers"],
)
api_router.include_router(
    data_source_transfers.admin_router,
    prefix="/admin/data-source-transfers",
    tags=["admin:data-source-transfers"],
)
# Find a workspace — any signed-in user, while the deployment's switch is
# on (the router carries the gate). Lists workspaces to ask to join.
api_router.include_router(
    workspace_directory.router,
    prefix="/workspace-directory",
    tags=["workspace-directory"],
)

# RBAC Phase 4.5 — unified RBAC search across users, groups,
# workspaces, roles, and permissions. Backs the search bar at the
# top of the Permissions admin surface.
api_router.include_router(
    rbac_search.router,
    prefix="/admin/rbac/search",
    tags=["admin:rbac:search"],
)

# RBAC Phase 7 — audit history lens. Reads outbox events with
# filter + cursor pagination. Backs the /admin/audit page.
api_router.include_router(
    audit.router,
    prefix="/admin/audit",
    tags=["admin:audit"],
)

# The activity ledger: who did what, where, when and why. The platform-wide
# lens for auditors, and one workspace's lens for its admins — the same
# handlers, with the workspace mount's scope forced server-side.
api_router.include_router(
    activity.router,
    prefix="/admin/activity",
    tags=["admin:activity"],
)
api_router.include_router(
    activity.workspace_router,
    prefix="/admin/workspaces/{ws_id}/activity",
    tags=["admin:activity:workspace"],
)
api_router.include_router(
    activity.source_router,
    prefix="/admin/workspaces/{ws_id}/data-sources/{ds_id}/activity",
    tags=["admin:activity:data-source"],
)

# Who could not sign in, why, and whether they have since — the audit
# trail's sign-in failures summarised per person for SSO diagnostics.
api_router.include_router(
    sso_failures.router,
    prefix="/admin/sso/failures",
    tags=["admin:sso:diagnostics"],
)

# Every SSO event as a row with its fields as columns, filtered in SQL.
api_router.include_router(
    sso_activity.router,
    prefix="/admin/sso/activity",
    tags=["admin:sso:diagnostics"],
)

# RBAC Phase 5 — IdP group -> RoleBinding / Group membership mapping.
# Admin manages the mapping table; the SSO login + refresh paths
# apply it via permission_service.reconcile_sso_targets.
api_router.include_router(
    admin_idp_groups.router,
    prefix="/admin/idp-group-mappings",
    tags=["admin:rbac:idp-groups"],
)
# Linking a group to the identity provider, asked for by whoever may not make the
# link (system:admin answers); and the IdP groups people's sign-ins asserted.
api_router.include_router(
    idp_links.requests_router,
    prefix="/admin/idp-link-requests",
    tags=["admin:rbac:idp-links"],
)
api_router.include_router(
    idp_links.admin_groups_router,
    prefix="/admin/idp-groups",
    tags=["admin:rbac:idp-links"],
)
api_router.include_router(
    idp_links.groups_router,
    prefix="/idp-groups",
    tags=["idp-groups"],
)

# SSO Phase 3 — IdP provider CRUD (multi-IdP DB-stored config).
api_router.include_router(
    admin_idp_providers.router,
    prefix="/admin/idp-providers",
    tags=["admin:sso:providers"],
)

# SSO Phase 3 — admin user-identity link/unlink.
api_router.include_router(
    admin_user_identities.router,
    prefix="/admin/users/{user_id}/identities",
    tags=["admin:sso:identities"],
    dependencies=[Depends(service_accounts.people_only)],
)

# SSO Phase 3 — self-service identity management.
api_router.include_router(
    me_identities.router,
    prefix="/me/identities",
    tags=["me:identities"],
)

# SSO Phase 4 — admin user lookup + free-text fan-out search.
# Mounted under /admin/users so it sits next to the existing
# admin user-management endpoints.
api_router.include_router(
    admin_users_lookup.router,
    prefix="/admin/users",
    tags=["admin:users:lookup"],
)

# SSO Phase 4 — platform SSO posture (master kill-switch + local-login
# + JIT-provisioning toggles). Singleton row in app_auth_config.
api_router.include_router(
    admin_sso_config.router,
    prefix="/admin/sso/config",
    tags=["admin:sso:config"],
)

# ── Public announcements (no auth — all users see banners) ────────────
api_router.include_router(
    announcements.router, prefix="/announcements", tags=["announcements"],
)

# ── Branding (white-label app identity) ───────────────────────────────
# Public GET — the login page, tab title and favicon need branding
# before a session exists. Admin PATCH/upload is system:admin-gated.
api_router.include_router(
    branding.public_router, prefix="/branding", tags=["branding"],
)
api_router.include_router(
    branding.admin_router, prefix="/admin/branding", tags=["admin:branding"],
)
# The AI service's edge: /api/v1/ai/... — authenticated and gated here, then
# forwarded to the AI service with a read-only delegation (ADR-031, ADR-032).
from backend.app.api.v1.endpoints import ai as _ai_endpoints  # noqa: E402
api_router.include_router(_ai_endpoints.router, prefix="/ai", tags=["ai"])

# Aggregation service: /api/v1/admin/...
# Phase 19: per-endpoint workspace-scoped gates inside the router
# (see ``aggregation.py: _require_ds_perm``). The router-level
# ``system:admin`` dependency was too coarse — workspace admins
# couldn't trigger or manage aggregation on their own data sources
# without being elevated to platform admin. Each endpoint now picks
# the right gate based on the action (manage for mutations, read for
# GETs, system:admin only for genuinely cross-workspace operations).
api_router.include_router(
    aggregation.router, prefix="/admin", tags=["admin:aggregation"],
)
# Freshness Cockpit: /api/v1/admin/freshness + /api/v1/admin/data-sources/
# {id}/freshness + .../refresh. Per-endpoint gates inside the router
# (ingestion-read for the views, _REQUIRE_DS_MANAGE for the refresh verb),
# same pattern as the aggregation router above.
api_router.include_router(
    freshness.router, prefix="/admin", tags=["admin:freshness"],
)
# Stats service: /api/v1/admin/stats-polling
api_router.include_router(
    stats_admin.router, prefix="/admin", tags=["admin:stats"],
)
# Insights service: /api/v1/admin/insights/providers/{id}/assets[/...]
# Cache-only reads for pre-registration discovery.
api_router.include_router(
    insights.router, prefix="/admin/insights", tags=["admin:insights"],
    dependencies=[Depends(requires("system:admin"))],
)
# Profiling — counts and composition over time. Its own prefix rather than
# /admin/insights: this is an Ingestion-section surface a workspace data
# source manager uses, and an /admin/ URL serving a workspace journey is a
# statement about who it is for that the permission model does not agree with.
# The router carries its own Ingestion-read gate.
api_router.include_router(
    profiling.router, prefix="/profiling", tags=["profiling"],
)
# Infrastructure status: /api/v1/admin/system/status — super-admin
# single-pane snapshot of every backing service + data-plane lag.
api_router.include_router(
    system_status.router, prefix="/admin/system", tags=["admin:system-status"],
    dependencies=[Depends(requires("system:admin"))],
)
# Redis config: /api/v1/admin/redis/config + /api/v1/admin/redis/{role}/test —
# super-admin resolved-config + connection-test surface (mirrors system_status).
api_router.include_router(
    redis_config.router, prefix="/admin/redis", tags=["admin:redis"],
    dependencies=[Depends(requires("system:admin"))],
)

# Graph store topology: /api/v1/admin/graph-store/* — every node of every
# provider's store (masters AND replicas), the graphs on each shard, and
# where one data source's graph lives. Gates are PER ROUTE: the fleet view
# is system:admin, while a single graph's placement rides the Ingestion
# read gate so a source's own page can show which node holds it.
api_router.include_router(
    graph_store.router, prefix="/admin/graph-store", tags=["admin:graph-store"],
)

# ── Top-level views (first-class, cross-workspace) ─────────────────
api_router.include_router(
    views.router, prefix="/views", tags=["views"],
)
# Layout templates — any signed-in user; what each may see and do is decided
# per template (services/template_access.py).
api_router.include_router(
    layout_templates.router, prefix="/layout-templates", tags=["layout-templates"],
)

# ── The Review Center across workspaces ─────────────────────────────
# Every review the reader may see, from every workspace they can read (or the
# ones they name) — each read with that workspace's own permissions. Mounted
# before the /{ws_id}/… routers so no workspace-scoped pattern can claim it.
api_router.include_router(
    review_center.router, prefix="/review-inbox", tags=["versioning:review-center"],
)

# ── The Playground: find it, join it, leave it; set it up (platform admin) ──
api_router.include_router(playground.router, prefix="/playground", tags=["playground"])

# ── Versioned graph editing (workspace-scoped) ───────────────────────
# The ONLY path between the frontend and the graphver Postgres store; the
# browser never touches the DB directly. Authenticated + RBAC-gated on the
# data-source permissions (a graph is 1:1 with a data source), and every
# graph id is checked to belong to {ws_id} for tenant isolation.
# versioning_write_gate: every MUTATING route 403s when the admin turns the
# ``versioningEnabled`` flag off (reads stay open — see versioning_gate.py).
api_router.include_router(
    versioning.router, prefix="/{ws_id}/versioning", tags=["versioning:workspace"],
    dependencies=[Depends(versioning_write_gate)],
)
# A workspace's and a graph's versioned-graph settings: read with the data-source read, changed by
# workspace admins within the platform's limits. Gated like the versioning router, as the drafts
# policy they hold always was.
api_router.include_router(
    versioned_graph_settings.workspace_router, prefix="/{ws_id}/versioning/settings",
    tags=["versioning:workspace"], dependencies=[Depends(versioning_write_gate)],
)
api_router.include_router(
    versioned_graph_settings.graph_router, prefix="/{ws_id}/versioning/graphs/{graph_id}/settings",
    tags=["versioning:workspace"], dependencies=[Depends(versioning_write_gate)],
)
# A graph's health, the top of its settings drawer: read with the data-source read, gated like them.
api_router.include_router(
    versioned_graph_health.health_router, prefix="/{ws_id}/versioning/graphs/{graph_id}/health",
    tags=["versioning:workspace"], dependencies=[Depends(versioning_write_gate)],
)
# What changed in a graph since you last looked, and watching it: a person's own marker and
# watches, read and kept with the data-source read, gated like the routes above.
api_router.include_router(
    graph_digest.router, prefix="/{ws_id}/versioning/graphs/{graph_id}",
    tags=["versioning:workspace"], dependencies=[Depends(versioning_write_gate)],
)

# ── Workspace-scoped data routers ───────────────────────────────────
# Workspace data plane. Every mount accepts EITHER workspace:datasource:read
# membership OR a ?viewId= capability context (caller can read that view →
# read-only reach; see capability_gate.py). Mutating routes carry their own
# workspace:datasource:manage dependency, which capability callers never pass.
#
# Graph endpoints: /api/v1/{ws_id}/graph/trace, /api/v1/{ws_id}/graph/nodes, etc.
# (api_router is already mounted at /api/v1, so prefix is just /{ws_id}/graph)
# Graph data export for a data source without version control (a version-controlled one exports
# from its version store). Mounted before the graph router so its literal paths win. Takes
# workspace:datasource:read itself: a whole data source is more than a view's reach.
api_router.include_router(
    graph_export.router, prefix="/{ws_id}/graph/export", tags=["graph:workspace"],
    dependencies=[Depends(revision_gate)],
)
# Membership (POST /{ws_id}/graph/members): a scope's seeds and reach, resolved. Behind the
# same data-source-or-view gate as every graph read.
api_router.include_router(
    graph_members.router, prefix="/{ws_id}/graph", tags=["graph:workspace"],
    dependencies=[Depends(require_ds_read_or_view), Depends(revision_gate)],
)
# Member sets (/{ws_id}/graph/member-sets): a scope resolved in full, a step at a time, then
# listed and downloaded. Behind the same gate as the membership it completes.
api_router.include_router(
    graph_member_sets.router, prefix="/{ws_id}/graph", tags=["graph:workspace"],
    dependencies=[Depends(require_ds_read_or_view), Depends(revision_gate)],
)
# A subset view's layer feed (POST /{ws_id}/graph/search/view-feed): its stored search's
# matches, page by page. Behind the same gate; the view's own search decides what matches.
api_router.include_router(
    graph_view_feed.router, prefix="/{ws_id}/graph", tags=["graph:workspace"],
    dependencies=[Depends(require_ds_read_or_view), Depends(revision_gate)],
)
# A view made from a query's layer feed (POST /{ws_id}/graph/view-members): its members from
# the member table, page by page. Behind the same gate.
api_router.include_router(
    graph_view_members.router, prefix="/{ws_id}/graph", tags=["graph:workspace"],
    dependencies=[Depends(require_ds_read_or_view), Depends(revision_gate)],
)
api_router.include_router(
    graph.router, prefix="/{ws_id}/graph", tags=["graph:workspace"],
    dependencies=[Depends(require_ds_read_or_view), Depends(revision_gate)],
)
# Assignment compute — reads graph data for one data source, so it takes
# the ds-pinned read gate (a capability viewer may compute assignments
# for the view's own source, nothing else).
api_router.include_router(
    assignments.router, prefix="/{ws_id}/graph/assignments", tags=["assignments:workspace"],
    dependencies=[Depends(require_ds_read_or_view), Depends(revision_gate)],
)
# Batched canvas contract (open/expand) — /api/v1/{ws_id}/graph/canvas/*
api_router.include_router(
    canvas.router, prefix="/{ws_id}/graph", tags=["canvas:workspace"],
    dependencies=[Depends(require_ds_read_or_view), Depends(revision_gate)],
)
# Asset endpoints: /api/v1/{ws_id}/assets/rule-sets
api_router.include_router(
    assets.router, prefix="/{ws_id}/assets", tags=["assets:workspace"],
    dependencies=[Depends(require_ws_read_or_view)],
)
