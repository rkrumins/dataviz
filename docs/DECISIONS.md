# Architectural Decision Records (ADRs)

*For architects, tech leads and engineers about to change how the system is built.*

This page records why {brand} is shaped the way it is: for each decision, the problem it answered, what was chosen, and what it costs. Read it before you change one of these choices, so you know what you are trading away.

**How to read an ADR:** each record states the **Context** (the problem), the **Decision**, the **Reasoning**, the **Trade-offs** (`+` benefit / `-` cost), and any **Alternatives considered**. Jump to the [Decision Summary](#decision-summary) table for the full index at a glance.

> **Note:** ADRs are historical records, not living docs. A **Superseded** ADR (e.g. [ADR-002](#adr-002-dual-fastapi-services)) is kept for context even though its decision was later reversed — always check the **Status** line before treating an ADR as current. Where the code has moved on from a record without a new ADR, the Status line says what changed and when the record was corrected.

ADR-023 to ADR-026 were written after the fact, on 2026-10-10, for decisions the code shows were made but never recorded. Each is dated from the earliest evidence in the repository.

---

## ADR-001: Three-Entity Model (Provider + Ontology + Workspace)

**Status:** Accepted
**Date:** 2025 Q4
**Context:** The original system used a single "connection" concept that coupled infrastructure (host/port), semantics (schema), and operational context (team/project) together. This made it impossible to reuse a single database connection across teams or version semantic schemas independently.

**Decision:** Split into three orthogonal entities:

```mermaid
graph LR
    Provider["Provider<br/>(Infrastructure)"]
    Ontology["Ontology<br/>(Semantics)"]
    Workspace["Workspace<br/>(Context)"]
    DS["DataSource<br/>(Binding)"]

    Provider --> DS
    Ontology --> DS
    Workspace --> DS

```

| Entity | Responsibility | Reuse Pattern |
|--------|---------------|---------------|
| Provider | Connection params, credentials, host/port | One FalkorDB cluster serves N workspaces |
| Ontology | Entity types, relationship types, hierarchy, visual config | One ontology version assigned to M data sources |
| Workspace | Team/project operational context | Contains N data sources, each binding Provider + Ontology |
| DataSource | The binding within a workspace | Unique per (workspace, provider, graph_name) |

**Reasoning:**
- Providers are infrastructure-level: same cluster can host many graphs
- Ontologies are semantic: teams may share the same schema or customize independently
- Workspaces are organizational: different teams get isolated views
- Separation enables independent versioning, permissioning, and lifecycle management

**Trade-offs:**
- (+) Flexible multi-tenancy
- (+) Independent ontology versioning without affecting infrastructure
- (+) Provider reuse without credential duplication
- (-) More tables and relationships to manage
- (-) Migration complexity from legacy connection model
- (-) Steeper learning curve for new developers

**Alternatives considered:**
- Single "connection" entity (original approach) -- too coupled, couldn't version schemas
- Two-entity model (Provider + Workspace) -- semantics still coupled to workspace

---

## ADR-002: Dual FastAPI Services

**Status:** Superseded by [ADR-018](#adr-018-retire-the-graph-service) (2026-07) — the standalone `graph-service` was retired and pre-registration connectivity testing now runs in-process in the Visualization Service (`POST /api/v1/admin/providers/test-connection`). Retained here for historical context.
**Date:** 2025 Q4
**Context:** Users need to test database connectivity before registering a provider. This testing should not require database access or authentication.

**Decision:** Run two independent FastAPI services:

| Service | Port | Stateful | DB Access | Auth |
|---------|------|----------|-----------|------|
| Visualization Service | 8000 | Yes | Yes (management DB) | JWT required |
| Graph Service | 8001 | No | No | None |

**Reasoning:**
- Graph Service is stateless: accepts credentials in request body, tests connectivity, returns result
- No management DB dependency means it can be scaled independently
- Pre-registration UX: users test connection before committing to provider creation
- Separation of concerns: discovery vs. operation

**Trade-offs:**
- (+) Graph Service can scale independently without DB bottleneck
- (+) Clean pre-registration UX flow
- (-) Developers must run two services locally
- (-) Shared provider instantiation code duplicated across services
- (-) Additional operational complexity (two Docker containers, two health checks)

**Alternatives considered:**
- Single service with unauthenticated endpoint -- mixes auth concerns
- WebSocket-based testing -- unnecessary complexity for simple ping tests

---

## ADR-003: Ontology-Driven Edge Classification

**Status:** Accepted
**Date:** 2025 Q4
**Context:** Early versions hardcoded edge type classification (e.g., `CONTAINS` = containment, `TRANSFORMS` = lineage). This broke when connecting to external systems with different naming conventions.

**Decision:** Edge classification comes entirely from the resolved ontology, not hardcoded values.

```mermaid
graph TB
    Ontology["ResolvedOntology"]
    RDef["relationship_type_definitions"]
    IsC["is_containment: true"]
    IsL["is_lineage: true"]
    CE["ContextEngine"]

    Ontology --> RDef
    RDef --> IsC
    RDef --> IsL
    IsC -->|"Hierarchy queries"| CE
    IsL -->|"Lineage queries"| CE

```

**Reasoning:**
- External systems (DataHub, Neo4j) use different edge type names
- Ontology source mappings translate external types to {brand} types
- Classification is per-ontology, not global -- different workspaces can classify edges differently
- Granularity aggregation uses hierarchy levels from ontology, not hardcoded entity types

**Trade-offs:**
- (+) Works with any graph backend without code changes
- (+) Users can customize classification per workspace
- (-) More complex resolution logic (three-layer merge)
- (-) Harder to reason about without ontology context

---

## ADR-004: Immutable Published Ontologies

**Status:** Accepted
**Date:** 2025 Q4
**Context:** Users accidentally modified ontology definitions that were in use by active workspaces, causing rendering breaks and data inconsistencies.

**Decision:** Published ontologies are **immutable**. Updates require cloning to a new draft version.

```mermaid
stateDiagram-v2
    [*] --> Draft: Create (v1)
    Draft --> Published: Publish
    Published --> Draft: Clone (v2)
    Draft --> Published: Publish
```

**Reasoning:**
- Prevents accidental breaking changes to active workspaces
- Enables rollback by re-assigning a previous version
- Impact analysis compares draft to published before allowing publish
- Evolution policy (`reject`, `deprecate`, `migrate`) gates breaking changes

**Trade-offs:**
- (+) Safe schema evolution
- (+) Audit trail of ontology changes
- (+) Rollback capability
- (-) Version proliferation over time (need cleanup tooling)
- (-) Users must explicitly clone/publish, more steps than direct edit

---

## ADR-005: ProviderRegistry Singleton with Lazy Initialization

**Status:** Accepted — implemented today by `ProviderManager` (`backend/app/providers/manager.py`, singleton `provider_manager`); `ProviderRegistry` (`backend/app/registry/provider_registry.py`) remains only as a deprecated alias. The cache is still per process and keyed by `(provider_id, graph_name)`; it is now bounded (`PROVIDER_CACHE_MAX`, default 256, and an idle reaper, `PROVIDER_CACHE_IDLE_TTL_SECS`, default 900), and a provider edit is broadcast over Redis (channel `provider.control`) so other processes drop their copies. Record updated 2026-10-10.
**Date:** 2025 Q4
**Context:** Graph database connections are expensive to establish (connection pools, TLS handshakes). Creating a new connection per request is unacceptable.

**Decision:** Module-level singleton `ProviderRegistry` with lazy initialization and async-safe caching keyed by `(provider_id, graph_name)`.

**Reasoning:**
- Lazy init: providers are only connected when first requested
- Cache key is (provider_id, graph_name) -- same provider with different graphs gets different instances
- Per-key async locks prevent thundering herd on first access
- Eviction API for config changes: `evict_provider()`, `evict_workspace()`, `evict_all()`

**Trade-offs:**
- (+) Connection reuse across requests
- (+) Prevents redundant connection establishment
- (-) Each Uvicorn worker gets its own cache (no cross-process sharing)
- (-) Stale cache if provider config changes in another worker
- (-) Memory leak potential if providers fail and aren't cleaned up

**Future consideration:** Redis-backed shared cache for multi-worker deployments.

---

## ADR-006: SQLite for Development, PostgreSQL for Production

**Status:** Superseded by [ADR-025](#adr-025-postgresql-only-management-database-schema-owned-by-an-upgrade-job) — the SQLite branch was removed. The management database is PostgreSQL in every environment, and a non-`postgresql+asyncpg://` URL is rejected at startup (`backend/app/db/engine.py`). Retained here for historical context.
**Date:** 2025 Q4
**Context:** Need zero-setup development experience while maintaining production-grade database support.

**Decision:** SQLAlchemy 2.0 async ORM supports both backends via `MANAGEMENT_DB_URL` env var. SQLite is the default (falls back to file-based `nexus_core.db`).

**Reasoning:**
- SQLite: zero setup, file-based, ideal for laptop development
- PostgreSQL: concurrent writes, scalable, production-ready
- Single ORM abstraction means code works identically on both
- JSON columns stored as TEXT for SQLite compatibility

**Trade-offs:**
- (+) Frictionless development setup
- (+) Same ORM code for both backends
- (-) SQLite limitations: no concurrent writers, no connection pooling, no replication
- (-) JSON stored as TEXT (no native JSONB queries in SQLite)
- (-) Must test on both backends to ensure compatibility

**Risk:** SQLite in production would cause data corruption under load. Mitigated by requiring `MANAGEMENT_DB_URL` in production environments.

---

## ADR-007: Zustand over Redux for Frontend State

**Status:** Accepted
**Date:** 2025 Q3
**Context:** Redux was considered but deemed too verbose for the application's state management needs.

**Decision:** Use Zustand with localStorage persistence middleware.

**Reasoning:**
- Simpler API: no action types, reducers, or middleware configuration
- Built-in `persist` middleware for localStorage sync
- `partialize` controls exactly what gets persisted
- Selector hooks for granular re-render optimization
- Smaller bundle size

**Trade-offs:**
- (+) Less boilerplate, faster development
- (+) Easy persistence configuration
- (-) Smaller community and middleware ecosystem
- (-) No built-in devtools (though zustand devtools middleware exists)
- (-) Cross-store coordination requires manual wiring

---

## ADR-008: Fernet for Credential Encryption

**Status:** Accepted
**Date:** 2025 Q4
**Context:** Provider credentials (database passwords, API tokens) must be encrypted at rest in the management database.

**Decision:** Use Fernet symmetric encryption from Python's `cryptography` library. Key provided via `CREDENTIAL_ENCRYPTION_KEY` env var.

**Reasoning:**
- Fernet provides authenticated encryption (AES-128-CBC + HMAC)
- Single key management (symmetric)
- Encrypted blob is a URL-safe base64 string, easy to store in TEXT columns
- Decryption is only performed in ProviderRegistry when instantiating a provider

**Trade-offs:**
- (+) Simple key management (one env var)
- (+) Authenticated encryption prevents tampering
- (+) Compatible with any storage backend
- (-) Key rotation requires re-encrypting all stored credentials
- (-) Falls back to plaintext if key not set (development convenience, production risk)

---

## ADR-009: Schema-Driven Frontend Rendering

**Status:** Accepted
**Date:** 2025 Q4
**Context:** The original frontend had separate React components for each entity type (DatasetNode, ColumnNode, etc.), creating tight coupling between frontend and backend schema.

**Decision:** Single `GenericNode` component renders all entity types. Visual properties come from ontology definitions via `useSchemaStore`.

```mermaid
graph LR
    Ontology["Ontology<br/>entity_type_definitions"]
    Schema["useSchemaStore<br/>Visual config cache"]
    Node["GenericNode<br/>Renders any entity"]

    Ontology -->|"icon, color, shape"| Schema
    Schema -->|"lookup by entityType"| Node

```

**Reasoning:**
- Adding new entity types requires only ontology configuration, no frontend code
- Consistent rendering behavior across all entity types
- Frontend stays decoupled from backend schema evolution

**Trade-offs:**
- (+) Zero frontend code changes for new entity types
- (+) Ontology controls visual presentation
- (-) Less fine-grained customization per entity type
- (-) More complex rendering logic in single component

---

## ADR-010: ELK Layout in Web Worker

**Status:** Superseded in code — record corrected 2026-10-10. Layout does not run in a Web Worker. `useElkLayout` (`frontend/src/hooks/useElkLayout.ts`) runs the bundled ELK build (`elkjs/lib/elk.bundled.js`) on the main thread, because ELK's worker build needs a module format Vite's ESM bundling does not load. The call is asynchronous (Promise-based) and debounced, but it shares the UI thread; `elk-layout.worker.ts` does not exist. When the worker was dropped is not recorded. The rest of this record describes the original intent.
**Date:** 2025 Q4
**Context:** Graph layout computation (ELK algorithm) blocks the UI thread for 100-500ms on large graphs, causing visible jank.

**Decision:** Run ELK layout in a dedicated Web Worker (`elk-layout.worker.ts`).

**Reasoning:**
- Layout computation is CPU-intensive and deterministic
- Web Worker runs on a separate thread, keeping UI responsive
- Signature-based skip: if node/edge IDs haven't changed, skip re-layout
- Viewport stabilization anchors to focus node during expansion

**Trade-offs:**
- (+) Zero UI jank during layout
- (+) Can handle larger graphs without freezing
- (-) Worker setup complexity and message serialization overhead
- (-) Harder to debug (no direct DOM access, separate console)
- (-) Asynchronous layout means brief moment where nodes are unpositioned

---

## ADR-011: Workspace-Scoped API Paths

**Status:** Accepted
**Date:** 2026 Q1
**Context:** The original API used query parameters for context: `?connectionId=`. This was error-prone and didn't enforce workspace isolation.

**Decision:** Graph API routes include workspace ID in the path: `/api/v1/{ws_id}/graph/...`

**Reasoning:**
- Path-based routing enforces workspace context at the URL level
- Easier to implement per-workspace access control
- RESTful resource hierarchy: workspace > graph > operation
- Legacy `?connectionId=` still supported for backward compatibility

**Trade-offs:**
- (+) Clear resource hierarchy
- (+) Easy to add middleware-level workspace authorization
- (+) Self-documenting URLs
- (-) Dual code path during migration from legacy query-param style
- (-) Longer URLs

---

## ADR-012: Transactional Outbox for User Events

**Status:** Accepted
**Date:** 2026 Q1
**Context:** User creation and approval events need to be reliably communicated to other parts of the system (notifications, audit). Direct service-to-service calls within a transaction are fragile.

**Decision:** Use the Transactional Outbox pattern. Events are written to `outbox_events` table in the same transaction as the user mutation.

**Reasoning:**
- Atomic: event is guaranteed to be written if user is created
- Decoupled: consumers read events asynchronously
- Idempotent: event ID serves as deduplication key
- Future-proof: when User Service is extracted, outbox publishes to message bus

**Trade-offs:**
- (+) Guaranteed event delivery (same-transaction write)
- (+) Clean domain boundary
- (+) Idempotent consumption
- (-) Additional table and processing logic
- (-) Events are eventually consistent (not real-time)
- (-) Must handle duplicate delivery (at-least-once semantics)

---

## ADR-013: CatalogItem Abstraction Layer

**Status:** Accepted
**Date:** 2026 Q1
**Context:** WorkspaceDataSource directly referenced providers, making it hard to manage physical assets as governed data products. There was no permission control at the asset level -- any workspace could bind to any provider graph if it knew the graph name.

**Decision:** Introduce a `CatalogItem` entity between Provider and DataSource. CatalogItems abstract physical provider graphs into managed products with `(provider_id, source_identifier)` uniqueness.

```mermaid
graph LR
    Provider["Provider<br/>(Infrastructure)"]
    Catalog["CatalogItem<br/>(Managed Asset)"]
    DS["DataSource<br/>(Workspace Binding)"]

    Provider --> Catalog
    Catalog --> DS

```

| Field | Purpose |
|-------|---------|
| `source_identifier` | Physical graph name on the provider |
| `permitted_workspaces` | JSON list of workspace IDs; `["*"]` = all |
| `status` | `active` / `archived` / `deprecated` lifecycle |

**Reasoning:**
- Physical assets need governance boundaries independent of workspace bindings
- Permission control (`permitted_workspaces`) gates which workspaces can consume an asset
- Impact analysis before deletion: cascading deletes on `provider_id` FK propagate cleanly
- Unique constraint on `(provider_id, source_identifier)` prevents duplicate registrations

**Trade-offs:**
- (+) Permission-controlled asset access at the catalog level
- (+) Impact analysis before deletion (which workspaces are affected?)
- (+) Clean governance boundaries between infrastructure and consumption
- (-) Additional entity and joins in queries
- (-) Migration complexity for existing data sources without catalog items
- (-) `catalog_item_id` on DataSource is nullable during transition period

**Alternatives considered:**
- Adding permission fields directly to WorkspaceDataSource -- doesn't solve the shared-asset problem
- Provider-level permissions only -- too coarse, can't control per-graph access

---

## ADR-014: Asset Onboarding Wizard

**Status:** Accepted — the wizard has since gained a **Schema Review** step, so it now runs Workspace → Aggregation → Semantic Layer → Schema Review → Review (`frontend/src/components/admin/AssetOnboardingWizard/AssetOnboardingWizard.tsx`). Record updated 2026-10-10.
**Date:** 2026 Q1
**Context:** Setting up providers, catalog items, workspaces, data sources, and ontologies required navigating multiple admin screens with no guidance on correct ordering. New admins frequently misconfigured data sources or skipped ontology assignment entirely.

**Decision:** 4-step guided wizard triggered after catalog item registration:

| Step | Name | Purpose |
|------|------|---------|
| 1 | Workspace Allocation | Assign each catalog item to a workspace (existing or new) |
| 2 | Aggregation Strategy | Choose projection mode (`in_source` or `dedicated`) |
| 3 | Semantic Layer | Select or auto-suggest ontology per data source |
| 4 | Review & Confirm | Summary of all bindings before committing |

**Reasoning:**
- Mirrors the existing `ViewWizard` architecture: centralized `formData`, `canProceed` via `useMemo`, spring animations, `AnimatePresence` step transitions, `previousSteps` stack
- Reduces time-to-first-value by guiding admins through the correct ordering
- Each step validates before allowing progression (e.g., workspace must be selected before aggregation)
- Ontology auto-suggestion via coverage stats reduces guesswork

**Trade-offs:**
- (+) Reduces time-to-first-value for new admins
- (+) Enforces correct setup ordering
- (+) Consistent UX pattern with existing ViewWizard
- (-) Power users may find the wizard slower than direct admin panel configuration
- (-) Additional frontend component complexity (4 step sub-components)
- (-) Wizard state management adds to bundle size

**Alternatives considered:**
- Documentation-only approach -- doesn't prevent misconfiguration
- Single-page form -- too overwhelming with all options visible simultaneously

---

## ADR-015: Projection Modes (in_source vs dedicated)

**Status:** Accepted
**Date:** 2026 Q1
**Context:** Aggregated lineage edges (`AGGREGATED` type) materialized in the source graph polluted the original data, making it difficult to distinguish provider data from computed artifacts.

**Decision:** Two projection modes on WorkspaceDataSource:

| Mode | Behavior | Use Case |
|------|----------|----------|
| `in_source` | Aggregated edges written to source graph (default) | Simple setups, single-consumer graphs |
| `dedicated` | Separate projection graph per data source | Multi-consumer graphs, source data integrity required |

**Reasoning:**
- `in_source` is simpler and sufficient for most single-workspace-per-graph setups
- `dedicated` mode stores the projection graph name in `dedicated_graph_name` column
- Mode is set per-data-source, allowing mixed strategies within a workspace
- `None` (null) inherits from provider-level default, avoiding repetitive configuration

**Trade-offs:**
- (+) Preserves source data integrity when needed
- (+) Per-data-source granularity allows mixed strategies
- (+) Default `in_source` keeps simple cases simple
- (-) `dedicated` mode requires additional graph management and storage
- (-) Two code paths for edge materialization
- (-) Cleanup of dedicated graphs on data source deletion

**Alternatives considered:**
- Global projection mode per workspace -- too coarse when workspace has mixed needs
- Always-separate projection -- unnecessary overhead for simple setups

---

## ADR-016: Ontology Audit Trail

**Status:** Accepted
**Date:** 2026 Q1
**Context:** No visibility into who changed ontology definitions, when, or why. Debugging ontology-related issues required git blame on the management DB or manual inspection of backup snapshots.

**Decision:** Immutable `ontology_audit_log` table recording all lifecycle events with actor, version, summary, and JSON changes diff.

| Column | Purpose |
|--------|---------|
| `action` | One of: `created`, `updated`, `published`, `deleted`, `restored`, `cloned` |
| `actor` | User who performed the action |
| `version` | Ontology version at time of action |
| `summary` | Human-readable description |
| `changes` | JSON diff of added/removed types and changed fields |

**Reasoning:**
- Immutable rows (insert-only) ensure audit integrity
- `schema_id` groups events across ontology versions for cross-version queries
- `CheckConstraint` on `action` enforces valid event types at the database level
- Composite index on `(actor, action, created_at)` supports compliance queries
- Separate indexes on `ontology_id` and `schema_id` for fast per-ontology and per-schema lookups

**Trade-offs:**
- (+) Full audit trail for compliance and debugging
- (+) Immutable rows prevent tampering
- (+) Rich indexing for fast queries
- (-) Storage grows with every ontology edit (no retention policy yet)
- (-) JSON `changes` column stored as TEXT (no native JSONB queries in SQLite)
- (-) No automated alerting on audit events (future enhancement)

**Alternatives considered:**
- Application-level logging only -- not queryable, no structured diff
- Database triggers -- less portable across SQLite/PostgreSQL

---

## ADR-017: Aggregation state-sync via a control-plane consumer group

**Status:** Accepted
**Date:** 2026-07
**Context:** Aggregation status events (`job.completed`, `purge.completed`, `state.updated`, …) are mirrored into `public.workspace_data_sources.aggregation_status` so the viz-service's own endpoints (workspace detail, onboarding wizard) have fresh data. This ran as a **Redis Pub/Sub** listener started **inside every viz-service (web) replica**. Pub/Sub fans every message out to every subscriber, so N web replicas each received every event and independently ran the same `UPDATE workspace_data_sources` + cache invalidation — N redundant writes per event and row-lock contention that grows with replica count. It also violated the stateless-web-tier mandate (a background loop in the request process).

**Decision:** Move the sync to a **Redis Stream** (`aggregation.events.stream`) consumed by a single **consumer group** (`viz-state-sync`) hosted in the **aggregation control plane**, not the web tier and not the (busy) worker.

**Reasoning:**
- A stream + consumer group delivers each event to **exactly one** consumer across the fleet, regardless of replica count — the N-redundant-writes problem disappears structurally.
- Handlers are idempotent (`UPDATE … status='ready'`, cache `DEL`) so at-least-once delivery with `XAUTOCLAIM` PEL crash-recovery is safe.
- The consumer lives in the control plane because it is lightweight I/O (a small `UPDATE` + cache `DEL` per event) and the control plane already owns aggregation state — co-locating it there adds **no new deployable or failure domain**. A dedicated "event-relay" process was considered and rejected as over-decomposition for a featherweight, backstopped projection.
- The web tier's listener code is **removed** (not merely gated) so it cannot re-host the loop by config accident. Safe because whenever the listener ran (`REDIS_URL` set), execution was always on the worker fleet — no topology runs jobs in-process *and* has a bus.

**Trade-offs:**
- (+) Exactly-once projection at any replica count; web tier truly stateless.
- (+) Streams survive a down consumer (redelivered on restart) — Pub/Sub silently dropped events a down subscriber missed.
- (-) `workspace_data_sources.aggregation_status` is a denormalized **hint**; a rare cross-consumer reorder can leave it briefly stale. Mitigated: the authoritative source is the control-plane readiness endpoint, which self-corrects on the next read.

**Alternatives considered:**
- Keep Pub/Sub but de-dup with a lock — still every-replica delivery + a new lock; no gain.
- Host the consumer in the aggregation-worker — rejected: heavy MERGE jobs there could starve the projection.
- Dedicated event-relay deployment — rejected as over-decoupling (a new pod + failure domain for a trivial workload).

---

## ADR-018: Retire the graph-service

**Status:** Accepted
**Date:** 2026-07
**Context:** `graph-service` (`:8001`) was a standalone process whose only job was provider connectivity/probe testing. It was built and deployed but **never invoked** — the onboarding wizard calls viz-service's own `/admin/providers/test-connection`, which is already bulkheaded.

**Decision:** Delete the `graph-service` HTTP layer (`backend/graph/main.py`, `api/`, `Dockerfile.graph`) and every deployment reference (compose, nginx, vite proxy, k8s base + overlays + NetworkPolicies). **Keep** `backend/graph/adapters/` — the live Neo4j/DataHub/Spanner provider adapters viz-service imports. Also delete the dead `backend/stats_service/` skeleton (superseded by `backend/insights_service/`).

**Reasoning:** A separate always-on service to move a bounded, low-volume, already-bulkheaded async probe off the web tier was not worth the operational surface + network hop. Bulkheads (provider preflight, circuit breakers, the dedicated probe DB pool) already deliver the resilience it would have provided.

**Trade-offs:**
- (+) One fewer deployable, image, and failure domain to operate.
- (+) Removes a confusing "deployed but dead" service from the estate.
- (-) If per-connection SSRF hardening is ever needed, a probe gateway would have to be reintroduced (bulkheads, not a gateway, are the current answer).

---

## ADR-019: Internal service auth on the aggregation control plane

**Status:** Accepted — amended since: with `ENV` set to `prod` or `production`, the control plane refuses to start without `AGGREGATION_INTERNAL_TOKEN` (`assert_auth_mode_allowed` in `backend/app/services/aggregation/internal_auth.py`); in other environments the token stays opt-in and its absence is logged at startup. Record updated 2026-10-10.
**Date:** 2026-07
**Context:** The control plane (`:8091`) exposes job trigger/cancel/**delete**/**purge**/settings with **no authentication** — the viz-service is the authenticated edge; the control plane is internal. Anything that could reach `:8091` (a compromised pod, a NetworkPolicy misconfig, lateral movement) could drive a destructive, multi-tenant API. NetworkPolicies help, but on GKE Standard they are **opt-in** (Dataplane V2 / Calico) and a common misconfiguration.

**Decision:** Add a shared-secret bearer token (`AGGREGATION_INTERNAL_TOKEN`) enforced by a global FastAPI dependency on every route except `/health` + docs; the three internal callers (viz-service proxy, insights post-purge trigger, system-status probe) attach it. **Opt-in by design:** when the token is unset the dependency is a complete no-op and clients send no header, so a stack with no token configured keeps working (loud startup warning). Compose defaults it empty; k8s supplies it via `app-secrets` with `optional: true` so a missing key never blocks startup.

**Reasoning:** Defense-in-depth *behind* NetworkPolicies, portable across clusters regardless of CNI enforcement, at near-zero cost (no new process). Enterprise security reviews expect service-to-service auth for a destructive API — "internal-only" is not an accepted compensating control.

**Also decided (descoped):** WS2.3 originally planned to split the control plane's scheduler/reconciler/recovery/state-sync loops into a **separate process**. Investigation showed all four are clean async I/O (bounded cadence, per-item timeouts, advisory-lock / consumer-group HA) with no CPU-bound section, so co-hosting is correct and a separate process would be over-decoupling. **Not done, deliberately.**

**Trade-offs:**
- (+) Destructive control surface is authenticated, not just network-segmented.
- (+) Zero-friction dev (unset = disabled); enforced in prod by config.
- (-) A shared secret to manage/rotate; a token mismatch is a new (visible, fast) failure mode.

---

## ADR-020: Dedicated Redis decoupled from FalkorDB by construction

**Status:** Accepted — amended by [ADR-022](#adr-022-central-role-keyed-redis-config-cachestreams-independent): a deployed role must resolve the `STREAMS` endpoint at startup, but the `CACHE` role may now be configured per provider, so the startup check (`_assert_redis_roles_configured` in `backend/app/providers/manager.py`) resolves and logs it rather than requiring it. With no cache configured anywhere, the cache is off; it is still never placed on FalkorDB. Record updated 2026-10-10.
**Date:** 2026-07
**Context:** FalkorDB is a Redis-module process. The provider's ancestor/URN/stats **cache** could be built **on the FalkorDB instance itself**: `build_cache_client`, when no dedicated `CACHE_REDIS_URL` was set, mirrored the FalkorDB topology onto the graph nodes. That coupling meant a FalkorDB outage would also wipe the cache, and cache traffic would contend with graph queries on FalkorDB's single-threaded process.

**Decision:** FalkorDB hosts **only** the graph (`GRAPH.QUERY` + dedicated-mode `{graph}_proj` graphs). All operational Redis (streams, pub/sub, locks, rate-limit, revocation, caches) lives on the **dedicated Redis**. `build_cache_client` now returns `None` (cache **disabled**, best-effort) without a dedicated endpoint — it **never** co-locates on FalkorDB. Deployed roles (`web`/`worker`/`controlplane`) **fail fast at startup** if `CACHE_REDIS_URL` is unset (enforced by per-role `resolve_redis_config` validation at startup — see ADR-022); dev degrades gracefully.

**Reasoning:** Decoupling must be a code guarantee, not a convention that depends on remembering an env var. FalkorDB Cluster/Sentinel support is unaffected — only the *cache* client changed; the graph connection path (`build_graph_client` + the standalone/sentinel/cluster factory) is untouched.

**Trade-offs:**
- (+) A FalkorDB restart/OOM can never touch the operational Redis layer; the cache even survives to serve last-known-good.
- (+) Structural guarantee + startup tripwire (no silent cache-off in prod).
- (-) Deployed roles now *require* `CACHE_REDIS_URL` (already set across compose + k8s).

See [DATA_ARCHITECTURE.md → Redis Topology & Decoupling](DATA_ARCHITECTURE.md#redis-topology--decoupling) for the full use-case map and the "when to split the cache Redis" runbook.

---

## ADR-021: Build the FalkorDB client ourselves (never `FalkorDB.__init__`)

**Status:** Accepted
**Date:** 2026-07
**Context:** Proving Redis Cluster compatibility end-to-end surfaced two defects, both caused by letting the `falkordb` library construct our client from a `ConnectionPool`.

1. **A blocking connect — in every mode, including standalone (production's default).** `FalkorDB.__init__` sniffs the topology with `falkordb.asyncio.cluster.Is_Cluster()`, which opens a **synchronous** redis client and issues `INFO`. That is blocking socket I/O executed **on the event loop**. Against a hung/blackholed node it froze the whole process for **26s** (measured), and `asyncio.wait_for` could not interrupt it — a blocked loop never fires its own timer — so it defeated every timeout guard in `_run_guarded`. This is a **third, independent mechanism** behind "one unreachable provider freezes the app", alongside the in-process-projector event-loop wedge and DB-session-pool starvation.
2. **Cluster silently ran on library defaults.** In cluster mode the pool was handed to `Cluster_Conn`, which rebuilds a `RedisCluster` forwarding only host/port/auth/retry — **dropping** `socket_timeout` and `socket_connect_timeout` (→ redis-py's 5s), `max_connections` (→ **100 per node**, 10× our cap, per shard), `health_check_interval` (→ **0**: the idle-socket check OFF, the exact stale-socket-after-failover trap the sentinel branch documents) and `ssl` (→ **False**, so a TLS pool silently became a **plaintext** data plane). It also popped host/port off our pool destructively, leaving it pointing at `localhost:6379`.

**Decision:** We already know the topology from `cfg.mode`, so the library's sniff is both dangerous and pointless. `build_graph_client` / `build_node_client` construct the async client **explicitly** per mode (`Redis` / Sentinel master / `RedisCluster` with our full pool kwargs + TLS) and bind the FalkorDB facade to it via `falkordb_over()` — the `FalkorDB` class's entire state is three attributes (`connection`, `flushdb`, `execute_command`); everything else derives from `connection`.

**Reasoning:** The topology is operator config, not something to discover at runtime over a socket. Owning construction makes every topology honour the *same* connection tuning, and removes an entire class of coupling to library internals (the `Cluster_Conn` destructive-pop workarounds are gone).

**Trade-offs:**
- (+) Connect no longer blocks the event loop: 26,044ms stall → **6–10ms**. An unreachable node now surfaces at the bounded async ping.
- (+) Cluster honours our timeouts, pool cap, health check and TLS.
- (+) Retires two workarounds (`falkordb_client_preserving_pool`; "username/password must always be present", which violated the learned-no-auth credential-stripping invariant).
- (+) Teardown now closes the client, not just the pinned pool — cluster's per-node pools previously leaked.
- (−) We depend on `FalkorDB`'s three-attribute shape. A regression test constructs a tripwire `FalkorDB` that raises if `__init__` is ever called from the connect path, so a library change or a reintroduced call fails loudly.

**Verified live** on a 3-master FalkorDB cluster and a Sentinel quorum — see [FALKORDB_DEPLOYMENT.md → Topology support matrix](FALKORDB_DEPLOYMENT.md#topology-support-matrix-verified-live).

---

## ADR-022: Central role-keyed Redis config (cache/streams independent)

**Status:** Accepted
**Date:** 2026-07
**Context:** Non-graph Redis (the coordination bus, the provider cache, token revocation, the health probes) was constructed at **12 separate call sites**, and only **two** of them went through a shared builder. `REDIS_PASSWORD` / `REDIS_TLS_*` were honoured by the job bus but silently **ignored** by token revocation, the health probes, and the provider cache — each built a raw, unauthenticated client of its own. Turning on AUTH authenticated the bus while **breaking auth on every request** the moment revocation or the cache tried to connect.

**Decision:** One resolver + one factory — `resolve_redis_config` / `build_redis_client` in `backend/common/adapters/redis_endpoint.py`. Every non-graph Redis client is built there, with no other construction path. Two **independent** roles, `STREAMS` (the coordination bus) and `CACHE`, each get their own host, ACL/requirepass credential, and TLS/mTLS PKI — **no cross-role inheritance, and nothing inherited from FalkorDB** (ADR-020 remains in force: FalkorDB hosts only the graph).

Config surface per role `R ∈ {STREAMS, CACHE}`:
- `REDIS_{R}_HOST/_PORT/_DB/_USERNAME/_PASSWORD/_PASSWORD_FILE`
- `REDIS_{R}_TLS_ENABLED/_TLS_CA_CERTS/_TLS_CERTFILE/_TLS_KEYFILE/_TLS_CERT_REQS/_TLS_CHECK_HOSTNAME`
- `REDIS_{R}_SENTINEL_MASTER/_NODES/_USERNAME/_PASSWORD/_PASSWORD_FILE/_AUTH_ENABLED`
- `REDIS_{R}_MAX_CONNECTIONS/_SOCKET_TIMEOUT/_SOCKET_CONNECT_TIMEOUT/_HEALTH_CHECK_INTERVAL`

Secrets resolve from `*_PASSWORD` (env / `secretKeyRef`) or `*_PASSWORD_FILE` (a mounted file, which wins when both are set, and is rotatable without a redeploy; a missing or empty file is a hard startup error). A password is never logged, never returned by an API, and never embedded in a URL.

Legacy back-compat is **role-scoped, not global**: `REDIS_URL` (+ `REDIS_USERNAME`/`_PASSWORD`/`_TLS_*`) maps to `STREAMS` only; `CACHE_REDIS_URL` maps to `CACHE` only; role-prefixed vars win when both are set. Dev/staging stay zero-config on the legacy vars.

**Cluster is rejected for both `STREAMS` and `CACHE`** (`RedisConfigurationError` at startup) for three concrete reasons: `graph_cache` does cross-slot `SCAN` + variadic `DEL`; the job broker pipelines `XADD` to two un-tagged (cross-slot) keys; and both roles use a non-zero DB index, while Cluster only ever supports DB 0. Redis **Cluster remains fully supported for FalkorDB** — a separate role, untouched by this ADR (see ADR-020, ADR-021).

**Per-provider dedicated cache:** a provider's `extra_config.cacheConnection` (non-secret: mode/host/port/db/tls) plus encrypted `credentials` (`cache_username`/`cache_password`/`cache_sentinel_*`) define a whole-endpoint `CACHE` override that **never inherits** the global cache's password or CA. Leaving "dedicated cache" unchecked in the provider wizard means the provider uses the **global** `REDIS_CACHE_*` role.

**Three security fixes landed alongside the resolver:**
1. Sentinel credentials moved out of the plaintext `extra_config` column into the Fernet-encrypted blob.
2. `redact_extra_config` masks secrets (recursive, case-insensitive, including URL userinfo) on every Provider/DataSource API response.
3. A `credentials` update now **merges** into the existing blob (it previously replaced it wholesale, silently wiping untouched secrets); an explicit `credentialsClear` opts into deletion.

Admin visibility: `GET /admin/redis/config` (resolved config + per-field provenance, never a password), `POST /admin/redis/{role}/test`, and the **Admin › System › Redis** page.

**Reasoning:** The root cause was structural, not a missing feature — a shared builder already existed but wasn't mandatory, so a 13th call site could bypass it without anything failing loudly. Making the factory the *only* construction path removes that failure mode entirely. Independent roles with independent credentials and PKI (no inheritance, not even from FalkorDB) means a leaked or rotated cache credential can never authenticate against the bus and vice versa — the exact "AUTH applied to one thing, not another" shape of bug that motivated this ADR.

**Trade-offs:**
- (+) A single code path honours `REDIS_PASSWORD`/`REDIS_TLS_*` everywhere; the "AUTH breaks half the app" class of bug is now structurally impossible.
- (+) Per-role rotation: a leaked cache password can be rotated without touching the bus, and `*_PASSWORD_FILE` allows rotation without a redeploy.
- (+) Cluster's three concrete blockers are enforced at startup, not discovered in production under cross-slot traffic.
- (-) Two roles to provision, monitor, and rotate instead of one; a deployment that genuinely wants a single instance still configures two role-prefixed var sets pointing at it (this is exactly what dev/staging do — see [DATA_ARCHITECTURE.md → Redis Topology & Decoupling](DATA_ARCHITECTURE.md#redis-topology--decoupling)).
- (-) The per-provider `cacheConnection` override still shallow-merges onto the provider's top-level `extra_config` (`_merge_extra_config`); secret/cluster smuggling is blocked by validation on both sides, but the override *precedence* itself remains a known limitation.

**Verified live** on the standalone/Sentinel × auth-on/off × streams/cache/dedicated-cache matrix, and on a two-instance auth+TLS harness where streams and cache have different passwords and different CAs (`deploy/topologies/docker-compose.redis-split-auth-tls.yml`).

---

## ADR-023: PostgreSQL as the version store, FalkorDB as a rebuildable read cache

**Status:** Accepted
**Date:** 2026-06 (the `graphver` schema migration, `20260601_1200_graphver_schema`, is dated 2026-06-01; version control shipped in release 0.2.0 on 2026-07-19). Recorded 2026-10-10.
**Context:** Graph version control — drafts, review and merge, publish, revert ("Undo this change") and restore ("Restore to this point") — needs transactional writes, an append-only history and point-in-time reads. Graph databases are excellent at traversal but weaker at exactly those guarantees. At the same time, the canvas, trace and aggregation paths already read FalkorDB and had to stay fast.

**Decision:** Split truth from the read model.

```mermaid
flowchart LR
    API["API: /versioning and /graph routers"]
    PG[("PostgreSQL graphver schema<br/>append-only versions + commits")]
    VW["Versioning worker"]
    FDB[("FalkorDB<br/>projection of main")]

    API -->|"commits"| PG
    PG --> VW
    VW -->|"projects; can rebuild in full"| FDB
    API -->|"reads"| FDB
    API -->|"draft and as-of reads"| PG
```

- PostgreSQL holds the truth: the `graphver` schema keeps an append-only log of per-entity versions and commits, with a small mutable head pointer (`entity_heads`).
- FalkorDB holds a projection of the published `main` branch. The versioning worker (`python -m backend.app.services.versioning`) builds it and can drop and rebuild it in full from PostgreSQL.
- A draft is `main` plus a sparse delta, composed from PostgreSQL; publishing squashes it into one commit on `main`.
- The browser never touches the store. Every read and write goes through the API's `/{ws_id}/versioning` and `/{ws_id}/graph` routers (draft editing adds `?branchId=`).
- `GRAPHVER_DB_URL` can put the store on its own PostgreSQL; unset, it shares `MANAGEMENT_DB_URL`.

**Reasoning:**
- Correctness and durability live in an append-only relational log; the graph database is a fast, disposable read model.
- Append-only versions give full history and audit for free, and make point-in-time reconstruction a range scan.
- Composing a draft as `main` plus a delta reuses `main`'s caches and rollups and costs `O(delta)`.

**Trade-offs:**
- (+) The read cache can be lost or corrupted and rebuilt from PostgreSQL.
- (+) History, audit and restore come from the data model, not from extra machinery.
- (-) Two stores to keep consistent. The projection trails a commit briefly; reads are routed per request to the freshest correct source (a PostgreSQL composition while the projection catches up).
- (-) The version tables grow with every commit; retention is on the roadmap.
- (-) The projection targets FalkorDB; version control beyond FalkorDB is on the roadmap ([Versioning: Scale, Limits & Roadmap](/docs/versioning-scale-and-roadmap)).

**Alternatives considered** (for drafts):
- Materialising a FalkorDB graph per draft — rejected: it duplicates `main` per draft and cannot reuse its rollups.
- Recomputing rollups per read — rejected: the cost lands on every request.

Full design: [Versioning: Overview & Architecture](/docs/versioning-overview).

---

## ADR-024: Cookie sessions with CSRF double-submit, not bearer tokens

**Status:** Accepted — amended by [ADR-027](#adr-027-personal-api-keys-scoped-per-resource): a script may now authenticate with an API key instead of a cookie session.
**Date:** 2026 Q2 — in place by June 2026 (the exact switch date is not recorded); hardened in July 2026 by a refresh-rotation grace window (migration dated 2026-07-28) and allow-by-record refresh tokens (migration dated 2026-07-30). Recorded 2026-10-10.
**Context:** The single-page app used to keep its JWT, and an "is signed in" flag, in `localStorage`. A token in web storage can be read by any script that runs on the page, and a client-side flag cannot be trusted to guard a route. The app also had to support single sign-on, where the identity provider hands the session back through a browser redirect.

**Decision:** The session lives in cookies, and no token is ever exposed to JavaScript.

| Cookie | Holds | Readable by scripts |
|---|---|---|
| `nx_access` | the access JWT | No (`HttpOnly`) |
| `nx_refresh` | the refresh JWT, sent only to `/api/v1/auth/refresh` | No (`HttpOnly`) |
| `nx_csrf` | the CSRF token | Yes, so the app can echo it |
| `nx_access_exp` | when `nx_access` expires | Yes, so the app can renew before expiry |

- Cookies are `Secure` and `SameSite=Lax` by default; with `AUTH_ENVIRONMENT_ID` set, every cookie name carries that suffix so two deployments in one browser cannot overwrite each other.
- Every state-changing request (`POST`, `PUT`, `PATCH`, `DELETE`) must send the `nx_csrf` value in an `X-CSRF-Token` header (double-submit). The token is bound by HMAC to the session id, and the request's `Origin` (or `Referer`) must be the app's own origin or a configured CORS origin.
- The access token carries the user and global permission claims; per-workspace grants are kept server-side in the session store, keyed by the session id.
- Refresh tokens rotate on use and are refused unless an active `refresh_tokens` row allows them; presenting a consumed one revokes its whole family, except within a short grace window (`REFRESH_ROTATION_GRACE_SECONDS`, default 30) that absorbs two tabs refreshing at once.
- The app asks the server who is signed in (`GET /api/v1/auth/me`) instead of trusting stored state, and its shared request wrapper (`frontend/src/services/fetchWithTimeout.ts`) sends credentials, adds the CSRF header and renews the session.

**Reasoning:**
- `HttpOnly` keeps tokens out of reach of page scripts; the server is the only authority on whether a session is valid.
- Cookies make cross-site request forgery possible, so the double-submit token, its binding to the session, and the origin check close that door for writes.
- A short-lived access token plus server-side revocation, idle and absolute session ceilings keep a stolen or demoted session's window small.

**Trade-offs:**
- (+) Tokens never sit in web storage; sign-out and revocation are enforced by the server.
- (+) SSO hand-offs set the same cookies as a password sign-in.
- (-) Every write must carry the CSRF header — scripts and integrations included.
- (-) Non-browser clients must keep a cookie jar; there are no API tokens or service accounts yet.
- (-) Two deployments open in one browser need different `AUTH_ENVIRONMENT_ID` values.

**Alternatives considered:**
- A bearer token in `localStorage` — the previous design; readable by any script on the page.
- A bearer token in `sessionStorage` — proposed in the sign-up service plan; tab-scoped, but still readable by scripts.

Details: [Multi-Environment Sessions](/docs/multi-environment-sessions), [SSO](/docs/sso) and the [Security Overview](/docs/security-overview).

---

## ADR-025: PostgreSQL-only management database, schema owned by an upgrade job

**Status:** Accepted — supersedes [ADR-006](#adr-006-sqlite-for-development-postgresql-for-production).
**Date:** 2026 Q2–Q3, in steps: the Alembic baseline (`0001_baseline`) is dated 2026-04-16; until at least June 2026 the API applied migrations as it booted; the `synodic-upgrade` job owned them by the end of July 2026. Recorded 2026-10-10.
**Context:** Two database dialects (SQLite for laptops, PostgreSQL for production) meant every query and migration had to work on both, which taxed the concurrency work, the schema namespaces and migration discipline. Applying migrations from the API's own startup also tied every schema change to the web tier's boot.

**Decision:**
- PostgreSQL 16+ through asyncpg in every environment. A `MANAGEMENT_DB_URL` that does not start with `postgresql+asyncpg://` is rejected at startup.
- Alembic revisions in `backend/alembic/versions/` are the schema's source of truth. Only the `synodic-upgrade` job applies them (`python -m backend.scripts.upgrade upgrade`, image `backend/Dockerfile.upgrade`), under a PostgreSQL advisory lock. On an empty database it builds the schema at head from `0001_baseline`, seeds the RBAC reference rows and stamps head, instead of replaying every revision.
- The API never migrates. Its startup (`init_db()` in `backend/app/db/engine.py`) checks that `alembic_version` matches every head: with no schema it starts in degraded mode, and a mismatch is logged loudly and reported by `/health/ready`.
- Docker Compose runs `upgrade` as a one-shot service that every backend service waits for; the Helm chart runs it as a pre-install/pre-upgrade hook, and each backend pod waits for it in a `wait-for-schema` init container (`upgrade check --wait`).

**Reasoning:** One dialect removes the cost of keeping two in step and lets the schema use what PostgreSQL offers — JSONB, partial unique indexes and partitioned tables, which the versioning store and the property side index rely on. One owner of schema changes, under one lock, means a migration runs once, before any backend process starts, and a failure fails a job rather than the API.

**Trade-offs:**
- (+) One database to test, tune and back up.
- (+) Schema changes are explicit, ordered and run once.
- (-) A laptop needs PostgreSQL; `./dev.sh infra` starts it in Docker.
- (-) Every deploy path must run the job, with the release's own image, before the new backend starts — see [Migrations](/docs/migrations).
- (-) The aggregation control plane and worker still run an idempotent `create_all(checkfirst=True)` for their own `aggregation` tables at boot, as a safety net for start-order races (`backend/app/services/aggregation/db_init.py`).

**Alternatives considered:**
- Keeping SQLite for development ([ADR-006](#adr-006-sqlite-for-development-postgresql-for-production)).
- Running migrations from the API's startup — the earlier behaviour.
- Running them from the aggregation control plane — an earlier plan (`migration_runner.py`, since removed) that the upgrade job replaced.

---

## ADR-026: Property storage in a PostgreSQL side index

**Status:** Accepted, partly built. Phase 1 slice A — the `propidx` schema (Alembic `20260916_1000_property_index`) and its client `PostgresPropertyIndex` (`backend/app/providers/property_index.py`) — has shipped, but nothing on a request path uses it yet. Phase 1 slices B and C are paused until the property-name counts on other sources show they are needed. Until then a native property budget (`FALKORDB_NATIVE_PROPERTY_BUDGET`, default 50,000) and a reservation of the platform's own property names keep a graph off FalkorDB's ceiling. Recorded 2026-10-10.
**Date:** 2026-09-14
**Context:** FalkorDB numbers every distinct property name in a graph with a 16-bit id and never frees one: a graph holds at most 65,534 names. The writers stored every key of a node's property bag as a native attribute, so a source whose records carry tens of thousands of distinct keys can fill the table. After that the graph refuses every new name — no rollup writes, no new indexes — and only recreating the graph frees ids.

**Decision (design "E+"):** keep a constant set of attribute names in the graph and move the long tail to PostgreSQL.
- The graph keeps topology and a fixed set of names: the platform's reserved keys, the source's identity and name properties, rollup metadata and the edge fields.
- Each node's complete user property bag goes to PostgreSQL (`propidx.node_props`, one LIST partition per physical graph, with an expression GIN index over a case-folded copy), and unchanged to `n.propertiesRaw` as the copy the Properties panel shows.
- Predicates, sort, distinct values and key discovery on any key are answered in PostgreSQL and enter FalkorDB as per-label URN index seeks.
- Writes go to PostgreSQL first and the graph second.

**Reasoning:** Of four designs weighed at 1M nodes × 200 properties × 100k distinct keys, the side index removes the ceiling (about 25 attribute names regardless of the data), keeps every capability, lets a graph already at the ceiling get search back with zero graph writes, and costs the least FalkorDB memory.

**Trade-offs:**
- (+) No cap, budget or declaration decides which keys are stored or searchable.
- (+) A graph at the ceiling can be migrated in place.
- (-) PostgreSQL becomes a hard dependency for predicates on undeclared keys and for every write under the new layout.
- (-) A long-tail predicate enters the graph as an anchor set or a post-filter, not as one query plan.
- (-) Two copies of the bag (three for versioned sources), with a write-ordering contract and a drift sweep to maintain.

**Alternatives considered:** declared fields plus a flat key/value array in the graph; an entity-attribute-value tier in the graph; one map-typed property (not buildable — FalkorDB cannot store maps).

Full design record: [Property storage](/docs/property-storage).

---

## ADR-027: Personal API keys scoped per resource

**Status:** Accepted — amends [ADR-024](#adr-024-cookie-sessions-with-csrf-double-submit-not-bearer-tokens) for clients that are not a browser; extended by [ADR-028](#adr-028-service-accounts-answer-to-their-managers).
**Date:** 2026-10-12
**Context:** A script could only sign in with a password and keep a cookie session (ADR-024). Most people sign in through an identity provider and have no password, so they could not automate at all; those who could handed a script their whole account, revocable only by changing the password. Access is also not only per workspace: a workspace viewer can be an editor of one view through a grant, so a token scoped by workspace role alone would either grant too much or shut that person out of the view they edit.

**Decision:**
- **Personal API keys that act as their owner.** The token is `nxpat_`, 32 random base62 characters and a CRC32 checksum (`nxsat_` is reserved for service accounts). Only its SHA-256 is stored; it is shown once and accepted only in `Authorization: Bearer`.
- **A permission profile applied to a resource selection**, the shape of GitHub's fine-grained tokens: views none, read or read & write (plus publish), data none, read or read & write; over everything the owner can reach, or chosen workspaces, views and data sources. On any resource the key may do what its owner may do there now, narrowed by both. Claims are built per workspace with no global permission (`resolve_for_api_key`), and the selection rides on the claims (`KeyScope`), so the view evaluator's identity paths — creator, grant, enterprise tier — are honoured and narrowed alike.
- **A deny-by-default surface**, keyed by endpoint rather than path (`api_key_surface.SURFACE`): the data plane only, a resource level for every route, and a reviewed snapshot. A request naming a workspace, view or data source outside the selection is refused at the boundary, and again where the platform resolves each reference — the capability gate and the versioning graph and request lookups.
- **Checked with its owner on every request.** Revocation, expiry and suspension take effect at once. The keys of an owner who signs in through an identity provider pause when that person has not signed in there within a window (30 days by default), so a leaver's keys stop without provisioning. So do those of an owner with no way to sign in: no identity, and no password — or password sign-in switched off, since an emergency window closes (read from the cached sign-in posture, within 30 seconds). A break-glass (system) account's keys stop while it is one, and it makes none. Claims are cached per key for 30 seconds, with one resolution in flight per key; a role the owner loses reaches their keys within that window.
- **No cookies beside a key.** The CSRF middleware removes cookies from a request that carries a key, and keeps only the Origin check.
- **Minting needs a fresh sign-in:** the password, or the identity provider the session came from (a signed `idp` claim) vouching for the person now. A provider that signs someone back in silently from a session it still holds proves nothing about who is at the keyboard, so OIDC and SAML must have dated a sign-in in the last 15 minutes (`auth_time_proven`, signed into both session tokens and carried through rotation; a portal's mapped `auth_time` never counts). An Enterprise gateway is asked, on the request, whether the company session behind it is live, and mints nothing if it does not answer; one only the browser reaches vouches by a sign-in through it in the last 15 minutes. Portal connections, which can do neither, are refused unless an administrator accepts a round trip instead (`apiKeySsoRoundTripStepUp`, off by default). Each mint records how it was confirmed.
- **A whole lifecycle, one status.** Keys can be previewed before they exist (validated exactly as creating one is), renamed, rotated once (a key in its grace period cannot be rotated again), renewed after they expire (no grace, and counted against the limit like a new key) and revoked by their owner, an administrator with a note, or whoever holds them. The status a key shows is computed once in SQL (`api_key_repo.status_expr`) in the order a request is refused, so the administrators' filters and counts agree with every badge.
- **Usage counted without a write per request.** Each process counts its keys' requests in memory and adds them to `api_key_usage` (key, day) every 30 seconds with an incrementing upsert, and once more at shutdown.
- **Principal-agnostic machinery.** A key belongs to a principal (`api_keys.user_id`) and records its `kind` and `created_by`; scope, fence, claims, audit, inventory and the self endpoints never assume the principal is a person. A service account will be a non-human principal with ordinary role bindings, whose keys stay valid while it is enabled and has an active manager.

**Reasoning:** A key narrower than its owner and re-evaluated against the owner's live access is the least privilege that still lets anyone automate, people who only sign in through an identity provider included. Re-evaluating on every request, rather than freezing permissions when the key is made, means access taken from a person is taken from every key they hold, with no bookkeeping on the key. Keying the surface on endpoints survives FastAPI's lazy router inclusion, and failing closed on unregistered routes means no new route becomes callable with a key by accident.

**Trade-offs:**
- (+) People who sign in through an identity provider can automate, and integrations no longer hold passwords.
- (+) One revocable, expiring, audited credential per integration; every change it makes is recorded as its owner and marked with the key.
- (+) Service accounts become a new kind of principal with its own lifecycle rule, not a new authorization model.
- (-) A key stops when its owner leaves, by design; an integration that must outlive a person waits for service accounts.
- (-) A database read for the key and its owner on every request, and up to 30 seconds for a role change to reach a cached key.
- (-) People who sign in through a portal connection cannot make keys until an administrator accepts the weaker round trip; a gateway that cannot be reached stops people making keys through it until it answers.
- (-) Usage counts are best-effort: a process that dies loses at most its last half minute.
- (-) Every route keys should call needs a registry entry and a reviewed snapshot change.
- (-) Data sources have no grants of their own yet, so a key's data access follows workspace roles, or reads through a view.

**Alternatives considered:**
- Freezing the owner's permissions into the key when it is made — keeps access the owner has since lost.
- Scoping by workspace role only — cannot express "the one view I was granted".
- OAuth 2.0 client credentials with short-lived tokens — needs a token endpoint and a client registry before anyone can automate, and per-resource scope all the same; the bearer format leaves room for it later.
- Service accounts first — needs an ownership and management model for non-human principals before anyone could automate; they are built on this instead.

Details: [API Keys](/guide/api-keys), the [Security Overview](/docs/security-overview#api-keys) and [RBAC](/docs/rbac#api-keys).

---

## ADR-028: Service accounts answer to their managers

**Status:** Accepted — extends [ADR-027](#adr-027-personal-api-keys-scoped-per-resource). Record updated 2026-10-25: an account's managers now run it — everything but giving it roles — an administrator's disable holds it until an administrator enables it, and appointing a manager, or adding someone to a managing team, may give them only what they hold already or what the appointer could grant, in place of being able to grant each of its roles and of the team gate's `system:service-accounts:manage`. Also: each workspace gives it access as it gives a person — its admins and stewards add it, or approve a request its managers make — never through a team or the identity provider. And it can be deleted: its keys stop at once, it can be restored as it was for 30 days, and then the hourly pass purges it.
**Date:** 2026-10-23
**Context:** Every API key acted as a person (ADR-027), so an integration ran as whoever set it up: its keys paused at the end of that person's sign-in window and stopped when they were suspended, and the integration stopped with them. A team running a scheduled job needs a principal that outlives any one of its members — without becoming a credential nobody answers for, which is what a shared "robot" person account turns into.

**Decision:**
- **A principal that never signs in.** A service account is a `users` row whose id starts `svc_`, with an unroutable `<id>@service-account.invalid` address and no usable password. Everything keyed on a user — role bindings, claims, the key machinery, audit, inventory, `/api-keys/self` — works unchanged, and the prefix lets pure code tell it apart. Every sign-in path refuses it (the session backstop in `_mint_recorded_refresh`), an identity provider cannot link to it, and it is left out of people lists, pickers, the directory, analytics and inboxes. The routes about a person answer `404` for one.
- **Its own roles, and only those.** It holds the workspace roles each workspace gives it, as it gives a person — any that neither administers a workspace nor lets people in — never a platform role or a team's roles: `permission_service.resolve` keeps only its direct workspace bindings, whatever else a row might say, and drops from them what `is_requestable` refuses, so a role later widened to administer brings it none of that. Nothing else is shared with it — a view, a template or a draft answer `409` — a view it made is its own only while it holds a role in that view's workspace, and in a workspace whose identity provider decides access its role is not an exception and doesn't end unless given until a date: the provider doesn't know the account, so the role is the workspace admins' decision, and stewards give it none there.
- **Managers answer for it.** One or more people or teams (`service_account_managers`, exactly one of `user_id` or `group_id`). A manager — or a member of a managing team — may make, rotate, rename and revoke its keys, confirming it is them as for their own; a key records them as its maker and acts as the account. Appointing a manager delegates the account's access: they may do whatever it can, even where they cannot, so appointing one — or handing an account over — may give them only what they hold already or what the appointer could grant them there (`can_grant`); a team holds what its own roles give every member. Whoever controls a managing team's membership controls that too, so adding someone to such a team is held to the same rule — an access-request approval never adds anyone — and its managers are told; a team the identity provider keeps follows the provider. Its managers run the account itself: they rename and describe it, disable and enable it, appoint and remove managers (never the last), and take its roles away. Holders of `system:users:manage` may act for any account without managing it, and its managers are told. It neither reviews nor approves a pull request, nor does anyone approve one opened through an account they manage — its managers would be approving through it. What is said to it (`notify`) reaches its direct managers and, about a key, the key's maker while they can act for it; failing those, up to 25 members of its managing teams, the most recently active first; and while nobody can act for it, its administrators — naming it.
- **Keys work while it is enabled and someone in good standing manages it.** A person is in good standing when the rule a personal key applies to its owner passes (`person_refusal`): active, not break-glass, and able to sign in now. A team is, when it is live and one of its members is. The request path reads one stored fact, `service_accounts.unmanaged_since`, set when the account is first found with no such manager — and refuses a key whose account row is missing: the routes that change who manages an account recompute it at once, and the hourly API key housekeeping sweep catches what changes with time alone. A route's recomputation locks the accounts' rows first, in one order, before it reads who manages them, so two at once can't leave a managed account marked unmanaged; the sweep locks only the accounts whose standing it is about to change, a batch at a time, skipping any a request holds, and reads them again once locked. The sweep checks standing first, each of its steps committed and counted on its own (`api_key_housekeeping_steps_total`), so a failing reminder can't stop the check that pauses keys. Keys keep working for a grace period after that (`serviceAccountUnmanagedGrace`, 14 days by default), then answer `401 api_key_unmanaged`, shown as paused, until a manager is appointed. A disabled or deleted account's keys answer `api_key_owner_inactive`.
- **Leaving is planned for.** The users page's suspend dialog lists every account a person's leaving touches — the seats they hold themselves, which it hands to a successor first; those they manage through a team, which keeps its seat; and those they made a key for that still works — and offers to revoke the keys they made, which they may have kept (`POST /admin/users/{id}/api-keys/revoke-made`). Whenever someone who made keys that still work stops answering for an account, those who still answer are told. When an account loses its last manager, every super and org admin is told once — in one notice when more than five go at once — and reminded three days before its keys pause, again if the grace period moves the day. The admin list marks accounts that depend on a single person.
- **Deleted, then purged.** Deleting an account sets `users.deleted_at`, which the key check already refuses, and withdraws its open requests; nothing else changes, so restoring it within 30 days brings back its keys, roles and managers. Then the hourly pass purges it (`service_accounts.purged_at`): its keys revoked, its role bindings and manager seats removed, its rows kept so the activity log still names it. Its managers delete and restore it, as they disable and enable it.
- **Administered apart from people.** `system:service-accounts:manage`, granted to super and org admins, creates accounts, appoints managers and grants roles, and holds an account it disabled or deleted so that its managers can't enable or restore it — deleting never lets go of a hold, and an administrator's restoring it does only when it comes back enabled. It makes no keys itself: an administrator who wants one must first appoint themselves a manager, which the activity log records.

**Reasoning:** Building the account on the existing principal model means every control on keys — scope, fence, claims, audit, rate limits — applies to it with no new path to get wrong. Tying its keys to living management rather than to a creator is what makes it outlive people without becoming ownerless: a team synced from the identity provider keeps it managed as people come and go, and the grace period turns the one failure left — a leaver nobody handed over — into an alert with time to act rather than a stopped integration. Keeping the request path to one stored column keeps a key check one cheap query.

**Trade-offs:**
- (+) An integration's key no longer depends on one person's employment.
- (+) No new authorization model: a service account is a principal with bindings, and its keys are ADR-027 keys.
- (+) Nobody needs to remember an account: losing its last manager is noticed, announced and bounded in time.
- (-) A managing team's members can all act as the account; the team's membership is part of the account's security, which is why adding to it is held to the rule for appointing a manager.
- (-) Standing is recomputed on change and hourly, so a lapse that comes with time alone — and a manager signing in again after one — takes up to an hour to reach the keys.
- (-) Good standing is defined twice, in Python for a key's owner and in SQL for managers; a parity test across the full matrix of facts keeps them equal.
- (-) A purged account's rows are kept for good, so the activity log can name it; only its keys, roles and managers go.

**Alternatives considered:**
- A robot person account shared by a team — a password or identity nobody owns, and no record of who acted.
- Keys that never pause for want of a manager — an integration nobody answers for keeps its access indefinitely.
- Requiring two managers — burdens every account to guard against a case the grace period and alerts already cover.
- Reassigning a leaver's accounts automatically — guesses at a successor nobody chose.
- OAuth client credentials — still available later; the bearer format leaves room, and an account would be its client.

Details: [Service Accounts](/guide/service-accounts), [API Keys](/guide/api-keys), the [Security Overview](/docs/security-overview#api-keys) and [RBAC](/docs/rbac).

---

## ADR-029: Who may create a service account is a policy, and it ships closed

**Status:** Accepted — extends [ADR-028](#adr-028-service-accounts-answer-to-their-managers).
**Date:** 2026-10-26
**Context:** Only the administrators of service accounts — super and org admins — could create one, so every integration in every workspace waited on that one team. Once a workspace could give an account access as it gives a person (ADR-028's record), creating the account was the last step that needed them. Opening it has a cost an enterprise's security team should weigh: an account's keys outlive the person who made them, and accounts pile up.

**Decision:**
- **A policy, set in the app.** The administrators of service accounts (`system:service-accounts:manage`) choose who else may create one for themselves: nobody (`central`), anyone who lets people into a workspace — its admins and stewards (`granters`) — or any active person (`everyone`). It is kept on the one `platform_settings` row (`sa_who_may_create`, `sa_per_person_limit`, `sa_require_team_manager`) and changed with `PUT /api/v1/admin/service-accounts/policy`, which the activity log records (`platform.service_account_policy.updated`). Unset is `central`, so upgrading changes nothing.
- **Creating one gives it nothing.** `POST /api/v1/me/service-accounts` makes an account with no roles: its access comes from each workspace, as before. Its creator manages it, or names a team they are in, which keeps it managed as people come and go — and the policy may ask for a team.
- **A limit per person.** Each may have created up to `sa_per_person_limit` live accounts (10 unless set), counted by `service_accounts.created_by`; a deleted one no longer counts. The administrators of service accounts aren't limited. Two requests at once can't both pass the limit: each holds an advisory lock for its creator while it counts.
- **Its own route, not the platform settings route or a feature switch.** The platform settings route takes `system:admin`, which only super admins hold, and feature switches cover the whole deployment, edited by super admins alone. The policy belongs to the people who look after service accounts, org admins among them.

**Reasoning:** The account model already makes creation safe to open: an account holds only what workspaces give it, and appointing a manager can give nobody more than the appointer could grant. What remains is a judgement each enterprise makes — whether its people should hold credentials that outlive them — so it is a setting, closed until someone opens it, rather than a default this product chooses for them.

**Trade-offs:**
- (+) The central team stops being a queue for every integration, once it chooses to.
- (+) Shipping closed means an upgrade never changes who may create credentials.
- (-) The limit is a guardrail, not a boundary: restoring a deleted account isn't refused for it.
- (-) Opened, creation means more accounts to look after; the inventory's filters, deleting and the hourly standing check keep that in hand.

**Alternatives considered:**
- Opening creation to everyone by default — what self-service asked for; left to each enterprise instead.
- Approving each new account — rejected: an account gets no access when it is created, so approving that would add a queue and no safety. The approval that matters is each workspace's.
- A feature switch — rejected: switches are the super admins', and this is the org admins' call too.

Details: [Service Accounts](/guide/service-accounts#who-else-may-create-one).

---

## ADR-030: A service account may read every workspace, and do nothing else across them

**Status:** Accepted — extends [ADR-028](#adr-028-service-accounts-answer-to-their-managers).
**Date:** 2026-10-26
**Context:** A service account held only the roles each workspace gave it, and any platform role attached to one was dropped. An integration that reads across the whole tenancy — a catalogue export, a lineage crawler — needed a role in every workspace, and another each time a workspace was created. People have Org Auditor for this, but it also reads the audit log, every role binding and the analytics, which no integration needs.

**Decision:**
- **One platform role, `org_reader`.** It carries `system:org-viewer` alone: every workspace's views, data sources, semantic layers, catalog and providers, read only, in workspaces created later too. Fresh installs seed it; migration `20261026_1200_sa_org_read` adds it to an existing database.
- **An allow-list, where there was a ban.** An account's claims keep, of whatever platform roles are attached to it, only the permissions in `SERVICE_ACCOUNT_GLOBAL_PERMISSIONS` (`backend/common/service_accounts.py`) — today `system:org-viewer` — as they keep no workspace permission that administers a workspace or lets people in.
- **Who gives it, and who takes it away.** An administrator of service accounts who reads every workspace themselves — an org admin or a super admin — with `PUT /api/v1/admin/service-accounts/{id}/org-read`. Its managers can take it away, as can the administrators (`DELETE`). The activity log records both (`identity.service_account.org_read_granted` and `…org_read_revoked`).
- **Appointing a manager counts it.** Whoever manages an account can act as it, so an appointment that would give someone read access to every workspace is refused unless they read every workspace already, or the appointer could give the account that access. The same applies to handing accounts over and to joining a team that manages them.
- **Keys narrow it.** A key reaches other workspaces through it only as far as its own selection and profile allow, and only to read.

**Reasoning:** Reading across the tenancy is the one cross-workspace need integrations commonly have. Administering across workspaces is not, and each workspace should go on deciding who changes its data. One permission on an allow-list keeps the fence explicit: widening it takes one entry, and an ADR saying why.

**Trade-offs:**
- (+) A tenancy-wide reader needs one grant rather than one per workspace, and it reaches new workspaces as they are created.
- (+) No workspace's admins can grant it, so it stays the decision of the people who look after service accounts.
- (-) Workspaces don't consent to it one by one — as they don't to an Org Auditor.
- (-) A workspace's removal preview lists only the roles held in that workspace. Read access to every workspace is for the administrators of service accounts, or the account's managers, to take away.

**Alternatives considered:**
- Reusing `org_auditor` — rejected: it also reads the audit log, every binding and the analytics.
- A role in each workspace — what was possible before. It misses every workspace created later.
- Letting a workspace's admins grant it — rejected: it reaches workspaces they don't run.

Details: [Service Accounts](/guide/service-accounts#reading-every-workspace).

---

## ADR-031: The AI service is a separate process behind the web tier

**Status:** Accepted
**Date:** 2026-11-21
**Context:** People wanted to ask about their lineage in plain language — "what breaks if `first_name` is dropped", "which tables hold PII", "how do I share a view" — and other teams wanted their agents to read the product's knowledge. Answering needs a model the deployment chooses, reached over the network with the enterprise's own sign-in, and turns that stream for a minute or more. [ADR-018](#adr-018-retire-the-graph-service) retired a separate service that was not worth its operating cost, and [ADR-019](#adr-019-internal-service-auth-on-the-aggregation-control-plane) declined to split the control plane's loops for the same reason, so a new process has to earn its place.

**Decision:**
- **A separate service, `ai-service`** (`backend/ai_service`, `python -m backend.ai_service`, port 8093, `SYNODIC_ROLE=ai`), with its own image (`backend/Dockerfile.ai`).
- **The web tier stays the only edge.** viz-service serves `/api/v1/ai/*` (`endpoints/ai.py`): it authenticates the person, checks **AI assistant** (`aiAssistantEnabled`, a security switch that ships off) and `workspace:ai:use` (or `system:admin` for administration), rate-limits turns per person, records the question in the activity log (never its text), and forwards — streams included — with a shared token (`AI_INTERNAL_TOKEN`, required in production, as ADR-019's is).
- **No data access of its own.** Every read of views, schema, search and lineage goes back through the platform API with a read-only delegation (ADR-032). The service owns only its `ai_*` tables (connections, settings, conversations, concept mappings, usage, knowledge sources) and the vector store (ADR-033).
- **Structured over free-form.** The model answers through the platform's validated `SearchQuery` predicates and bounded trace reads, plus deterministic playbooks (impact, provenance, view discovery, concept resolution). Model-written Cypher is checked by the native-query guard and handed to the person to run; the service never runs it.
- **Providers are data.** A connection is a kind, a base URL, a sign-in method (none, API key, bearer, basic, OAuth client credentials, or a token minted from a username and password) and models per role. The first kind is OpenAI-compatible, which covers OpenAI, Azure OpenAI, vLLM, Ollama, LiteLLM and most gateways. Every outbound call goes through the shared network guard (`backend/common/netguard.py`): private hosts only through `AI_EGRESS_ALLOWED_HOSTS`, never loopback or link-local, https in production, no redirects.

**Reasoning:** Four things are different about this work. It holds a connection open for a minute while a model answers. It calls endpoints on the internet or a corporate gateway, which nothing else in the product does, so egress can be opened for this pod alone (the Helm chart denies egress by default). It holds credentials for those endpoints. And when a model is slow or down, nothing else should notice. A separate process gives each of those its own boundary. Keeping the web tier as the edge means authentication, RBAC, CSRF and the audit trail stay in one place, and sending every read back through the platform means there is no second implementation of "what may this person see" to drift.

**Trade-offs:**
- (+) Model outages, slow streams and egress are contained in one pod; the canvas never waits on them.
- (+) The assistant can see exactly what the person can, by construction, and nothing it is told can make it write.
- (+) A new provider is a new adapter beside `openai_compatible`; a new tool reads a platform route that already exists.
- (-) One more image, Deployment and shared secret to operate.
- (-) Every answer costs extra HTTP hops to the platform API.
- (-) The MCP server implements the protocol's tools subset itself rather than through the SDK, whose current major version is still settling; adopting the SDK later is a contained change.

**Alternatives considered:**
- Running the assistant inside viz-service — rejected: long streams and outbound calls on the web tier, credentials for model endpoints in every web pod, and a model outage felt by everyone.
- Giving the AI service its own database and graph access — rejected: a second authorisation model, guaranteed to drift from the first.
- Letting the model write and run Cypher — rejected: native queries read the whole data source, past every view's boundary, and are a person's own act ([Native queries](/docs/native-queries)).

Details: [AI Service](/docs/services-ai), [AI Assistant](/guide/ai-assistant).

---

## ADR-032: Read-only delegations for the AI service

**Status:** Accepted — extends [ADR-027](#adr-027-personal-api-keys-scoped-per-resource).
**Date:** 2026-11-21
**Context:** The AI service reads the platform on a person's behalf (ADR-031), but no on-behalf-of credential existed: the control plane trusts its caller and checks nothing itself, and forwarding the person's cookies would hand the AI service everything the session can do — writes included.

**Decision:**
- **A delegation token per request.** viz-service mints `nxdlg_<JWT>` (HS256 under `AI_DELEGATION_SIGNING_KEY`, or a key derived from `JWT_SECRET_KEY` with a fixed label; its own audience and type, so neither kind of token passes for the other). It carries the person, the session it came from, the conversation, and a **read-only scope**: views `read`, data `read`, and the workspaces, views and data sources the request is narrowed to. It lives one turn (240 s by default, never more than 600).
- **Held as an API key is.** `api_key_auth` takes the same path for it: the endpoint surface (`api_key_surface`, deny by default), the resource fence, and claims built by `resolve_for_api_key` from the person's live access, narrowed to the scope. It is refused on any request that would change something, on routes off the surface (native queries among them), on the AI routes themselves, once its session is revoked, and whenever **AI assistant** is off — so switching it off stops tokens already in flight.
- **Never wider than the key it came with.** A request made with an API key (the MCP endpoints) gets a delegation intersected with that key's scope.
- **A view read through a share** *(amended 2026-11-21)*. A person who reads a view without a role in its workspace, and holds `workspace:ai:use` somewhere, gets a delegation narrowed to that view alone — never its data source — and the AI service names the view on every read, so the data plane's view capability decides what it reaches. The resource fence reads a view that names no data source as its workspace's primary, as the capability gate does.
- **Attribution.** What a delegated request does is the person's; the activity context names the API key a request came through, if any. A delegation's own id is never recorded as a key, and never counted as key usage.

**Reasoning:** Reusing the key machinery gives the delegation every control keys already have, with their tests, instead of a second set. A per-request, short-lived token bounds what a leaked one is worth to minutes, and read-only by construction means a prompt injection hidden in a dataset description can ask for anything and receive, at most, an answer.

**Trade-offs:**
- (+) No new authorisation model; the surface snapshot shows exactly what the assistant can call.
- (+) Revocation, suspension and role changes reach the assistant as they reach the person.
- (-) Claims are resolved per delegated request (cached per key elsewhere; delegations are short-lived and not cached).
- (-) A route the assistant needs must be on the key surface — a reviewed change, as for keys.

Details: [RBAC](/docs/rbac#the-ai-assistant), [AI Service](/docs/services-ai#identity-and-access).

---

## ADR-033: Semantic matching on pgvector, behind a store port, as derived data

**Status:** Accepted
**Date:** 2026-11-21
**Context:** "Do we have views about supply-chain failures?" and "how do I share a view?" need matching by meaning, not by keyword, and the product's Help persona needs retrieval over its own documentation. Entity-level semantic search over million-node graphs follows later. The choice of store had to be extensible, scalable, resilient and fast.

**Decision:**
- **pgvector on its own instance** (`vectordb`, `AI_VECTOR_DB_URL`), behind a `VectorStore` port (`backend/ai_service/knowledge/store.py`). Evaluated against pgvector in the management database (couples index builds and memory to it), FalkorDB's vector index (lost on every projection rebuild under ADR-023, FalkorDB-only, competes with traversal for memory) and a dedicated engine (one more stateful system to run). A dedicated engine becomes a second adapter if the entity index passes about 50M vectors.
- **Derived data, owned by the AI service.** Every collection is rebuilt from its source, so the store is a cache, like FalkorDB under ADR-023. The AI service creates its schema idempotently at start; the upgrade job (ADR-025) owns the management database, not this one.
- **Versioned collections, blue/green.** A collection version is tied to an embedding model, dimension and chunker; each version has its own partial HNSW index over `halfvec`. Syncs reuse the active version and re-embed only chunks whose content hash changed; a new model builds a new version beside the old and switches in one statement.
- **Hybrid retrieval, verified as the person.** Dense and lexical results are fused by reciprocal rank; lexical BM25 alone when the store or the embedding model is unavailable. A view the store suggests is opened as the person before it is shown — the store is never an access path.
- **Phase 1 collections:** `docs` (the documentation and user guide, built from `docs/` with the in-app reader's anchors) and `views` (every non-private view a read-only service account lists, re-synced every five minutes and reconciled daily). Entity embeddings come next and are selective: documentable types (datasets, dashboards, jobs, domains, glossary terms) by default, columns reached through containment from table hits, more types opted in per data source with the cost shown first.
- **Knowledge over MCP, both ways.** The product's knowledge is served by the AI service's knowledge MCP server, which the Help persona reads through as an external agent would; administrators can add MCP servers other teams host as further sources, labelled and treated as untrusted.

**Trade-offs:**
- (+) Standard Postgres operations; managed offerings with pgvector exist on every cloud.
- (+) A model change never leaves queries on a half-built index.
- (+) Losing the store loses quality, not answers: retrieval falls back to lexical.
- (-) Another stateful service in the deployment (or a managed database to provision).
- (-) Private views are found by keyword only — they are never embedded.

Details: [AI Service](/docs/services-ai#semantic-matching-and-knowledge).

---

## ADR-034: Answers outlive the connection, tracked in the management database

**Status:** Accepted
**Date:** 2026-12-13
**Context:** An answer used to be tied to the request that asked for it. A dropped connection — a laptop sleeping, a proxy timing out, a network blip — cancelled the answer, lost what it had said and still spent the tokens. A per-process counter enforced the per-person concurrent-answer limit, so each replica added to the limit. Stop could only work by dropping the connection.

**Decision:**
- **Turns run detached from the request.** The replica that receives the question holds the turn. Its events are numbered (SSE `id:`) and kept in memory until two minutes after it ends, so a reader who reconnects there is sent what it missed, then follows live.
- **One row per running answer in `ai_turns`, in the management database.** The row holds who the answer is for, which replica runs it, a heartbeat, and a snapshot of what it has said, saved about once a second.
  - A reader who reconnects to another replica follows the snapshots.
  - Stop sets a flag on the row, which the running replica reads on its next heartbeat.
  - A row whose heartbeat stopped for 30 seconds is settled as interrupted, saving its snapshot as the answer.
- **The concurrent limit counts rows**, under a per-person `pg_advisory_xact_lock`. It is checked in the transaction that saves the question, so two questions at once can't both pass it, and a refused question saves nothing.
- **Tokens are counted per model call**, so a failed, timed-out or stopped answer still counts against the budget. The daily total is one upsert.

Considered and not chosen:
- **Redis Streams.** The AI service has no Redis access or configuration, and it would be a new dependency only for this.
- **Pinning each conversation to a replica.** That needs sticky routing at the edge, and loses the answer when that replica goes.
- **Saving every event as a row.** That means hundreds of writes per answer, where a snapshot each second is enough for a reader elsewhere.

**Trade-offs:**
- (+) A dropped connection costs nothing. Stop and the limit work across replicas.
- (+) No new infrastructure: one small table and one write per running answer per second.
- (-) A reader on another replica gets the answer a second at a time rather than word by word.
- (-) If a replica dies mid-answer, the answer is cut short, though not lost: the last snapshot is kept, up to a second behind.

Details: [AI Service](/docs/services-ai#the-agent).

---

## Decision Summary

| # | Decision | Status | Risk Level |
|---|----------|--------|------------|
| 001 | Three-entity model (evolved to four with CatalogItem — see ADR-013) | Accepted | Low |
| 002 | Dual FastAPI services | Superseded (ADR-018) | — |
| 003 | Ontology-driven edge classification | Accepted | Low |
| 004 | Immutable published ontologies | Accepted | Low |
| 005 | ProviderRegistry singleton (now `ProviderManager`) | Accepted | Medium (scaling) |
| 006 | SQLite dev / PostgreSQL prod | Superseded (ADR-025) | — |
| 007 | Zustand over Redux | Accepted | Low |
| 008 | Fernet credential encryption | Accepted | Medium (key mgmt) |
| 009 | Schema-driven frontend rendering | Accepted | Low |
| 010 | ELK layout in Web Worker | Superseded in code (layout runs on the main thread) | — |
| 011 | Workspace-scoped API paths | Accepted | Low |
| 012 | Transactional outbox | Accepted | Low |
| 013 | CatalogItem abstraction layer | Accepted | Medium (migration) |
| 014 | Asset onboarding wizard | Accepted | Low |
| 015 | Projection modes (in_source/dedicated) | Accepted | Medium (complexity) |
| 016 | Ontology audit trail | Accepted | Low |
| 017 | State-sync via control-plane consumer group (off the web tier) | Accepted | Low |
| 018 | Retire the dead graph-service | Accepted | Low |
| 019 | Control-plane internal auth (loop-split descoped) | Accepted (amended: required in production) | Low |
| 020 | Dedicated Redis decoupled from FalkorDB by construction | Accepted (amended by ADR-022) | Low |
| 021 | Build the FalkorDB client ourselves (never `FalkorDB.__init__`) | Accepted | Low |
| 022 | Central role-keyed Redis config (cache/streams independent) | Accepted | Low |
| 023 | PostgreSQL version store, FalkorDB rebuildable read cache | Accepted | Medium (two stores) |
| 024 | Cookie sessions with CSRF double-submit | Accepted (amended by ADR-027) | Low |
| 025 | PostgreSQL-only management DB, schema owned by an upgrade job | Accepted | Low |
| 026 | Property storage in a PostgreSQL side index | Accepted, partly built (slice A only) | Medium (not wired in) |
| 027 | Personal API keys scoped per resource | Accepted (extended by ADR-028) | Medium (surface registry upkeep) |
| 028 | Service accounts answer to their managers | Accepted (extended by ADR-029 and ADR-030) | Medium (team membership is part of an account's security) |
| 029 | Who may create a service account is a policy, shipped closed | Accepted | Low |
| 030 | A service account may read every workspace, and do nothing else across them | Accepted | Medium (reach across every workspace) |
| 031 | The AI service is a separate process behind the web tier | Accepted | Medium (a new service and egress) |
| 032 | Read-only delegations for the AI service | Accepted | Low (key machinery reused) |
| 033 | Semantic matching on pgvector, behind a store port, as derived data | Accepted | Low (rebuildable) |
| 034 | Answers outlive the connection, tracked in the management database | Accepted | Low |

---

## See also

- [Architecture](/docs/architecture) — where these decisions show up in the running system
- [Data Architecture](/docs/data-architecture) — the stores, schemas and Redis roles behind ADR-017 to ADR-022 and ADR-025
- [Versioning: Overview & Architecture](/docs/versioning-overview) — the full design behind ADR-023
- [Security Overview](/docs/security-overview) — the controls ADR-024, ADR-027 and ADR-028 are part of
- [Property storage](/docs/property-storage) — the design record behind ADR-026
- [Migrations](/docs/migrations) — how the upgrade job in ADR-025 builds and changes the schema
- [Services Overview](/docs/services-overview) — the process roles referenced by ADR-017 and ADR-019
