import { useState, useCallback, useRef, useEffect, useMemo } from 'react'
import { CREATED_ROOTS_LOADED, PINS_LOADED, useCanvasStore, type ChildPageLanding, type ChildPageState, type LineageEdge, type LineageNode, type TypeFeedState } from '@/store/canvas'
import { featureEnabled, useFeature } from '@/store/features'
import { EXPLORER_TOP_LEVEL_PAGE, GRAPH_EXPLORER_FEATURE, opensGraphCanvas, useBoardOptedOut, useExplorerTopLevelFeed } from '@/store/graphExplorer'
import type { ViewFeedPage } from '@/types/searchView'
import { httpStatusOf } from '@/services/graphRequestFailure'
import { probe } from '@/lib/probes'
import { primeLineageFor } from '@/lib/primeLineageFor'
import { childrenOf, containmentIndexOf, nodeIndexOf } from '@/lib/storeIndex'
import { useGraphProvider, useGraphProviderContext } from '@/providers/GraphProviderContext'
import { useViewExecutionContext } from '@/providers/ViewExecutionContext'
import {
    useActiveView,
    isContainmentEdgeType,
    normalizeEdgeType,
} from '@/store/schema'
import {
    useViewContainmentEdgeTypes,
    useViewLineageEdgeTypes,
    useViewRootEntityTypes,
    useViewEntityTypes,
    useViewSchemaIsReady,
} from '@/hooks/useViewSchema'
import type { GraphNode, GraphEdge, EntityTypeDefinition, GraphDataProvider, NodeQuery, NodePage } from '@/providers/GraphDataProvider'
import type { ViewLayerConfig } from '@/types/schema'
import { caseFold } from '@/features/ontology/lib/caseFold'
import { BoundedQueue, mapWithConcurrency } from '@/lib/concurrency'
import {
    classifyGraphFailure, isFailoverFailure, isRetryableGraphFailure, MAX_READ_RETRIES, retryDelayMs,
} from '@/services/graphRequestFailure'
import { toCanvasNode, toCanvasEdge, withFeedLayer } from '@/lib/canvasNodeMapper'
import { useBranchCreatedDelta, committedCreatesOf, committedCreatedChildUrns } from '@/hooks/useBranchCreatedDelta'
import { useIsDraftMode, useBranchStore } from '@/store/branchStore'
import { useCanvasBranchId } from '@/hooks/useCanvasBranchId'
import { normalizeReferenceLayout, deriveEntityScope } from '@/utils/referenceLayout'
import { isTempUrn } from '@/components/canvas/context-view/assignmentMutations'
import { CHILDREN_PAGE_SIZE } from '@/config/pagination'
import { POLLING_INTERVALS, PROVIDER_RETRY_MAX_ATTEMPTS, withJitter } from '@/config/polling'
import { resetCircuitBreakers } from '@/services/circuitBreaker'
import { useProviderHealthStore } from '@/store/providerHealth'

// ─── Constants ──────────────────────────────────────────────────────────────

/** Page size for loading entities BY TYPE. An open ('all') view loads the
 *  first page of each type its layers claim on arrival and the rest as that type's
 *  column scrolls (`loadMoreFeeds`) — a page size, not a ceiling. */
const PER_TYPE_LIMIT = 200

/** How many type pages one "load more" may read to find a row not held yet. */
const FEED_WALK_MAX_PAGES = 5

/** Where a type feed stands after `page` — the SERVER's position: a client
 *  count of the rows returned is wrong under a draft overlay (see NodePage).
 *  The server counts a feed with its first page; later pages keep `total`. */
/** The feed key of a subset view's layer. */
export const subsetFeedKey = (layerId: string) => `layer:${layerId}`

/** How long a subset layer's page lets the server scan before it answers with what
 *  it has found so far (the first page, and each continuation of a running one). */
const SUBSET_WAIT_MS = 2500

/** Following a running scan: a round that moves nothing on (the server's scan
 *  slots were all busy, or the scan is slow) waits before the next — this long,
 *  doubling up to the most — so a cold feed read by hundreds is not asked in a
 *  loop. Jittered, so those readers don't ask in step. */
export const SUBSET_FOLLOW_MIN_MS = 1000
export const SUBSET_FOLLOW_MAX_MS = 8000

/** Where a subset view's layer stands after a page of its matches. */
export function subsetFeedAfter(layerId: string, page: ViewFeedPage, source?: 'members'): TypeFeedState {
    const running = page.status === 'running' && !!page.sessionId
    return {
        entityTypes: [],
        offset: page.delivered,
        hasMore: running || !!page.cursor,
        total: page.totalCount ?? null,
        search: {
            layerId,
            cursor: page.cursor ?? null,
            sessionId: running ? (page.sessionId ?? null) : null,
            status: page.status,
            countStatus: page.countStatus,
            stale: page.stale,
            asOf: page.asOf ?? null,
            capped: page.capped,
            delivered: page.delivered,
            ...(source ? { source } : {}),
        },
    }
}

/** A subset view whose base view is gone answers 409 `base_missing`. */
function isBaseMissing(err: unknown): boolean {
    const detail = (err as { detail?: { reason?: unknown } } | null)?.detail
    return httpStatusOf(err) === 409 && !!detail && typeof detail === 'object' && detail.reason === 'base_missing'
}

export function feedAfter(entityTypes: string[], page: NodePage, offset = 0, total?: number | null): TypeFeedState {
    // "More" from a page that did not move the position can make no progress.
    return { entityTypes, offset: page.nextOffset, hasMore: page.hasMore && page.nextOffset > offset, total: page.totalCount ?? total }
}

/** Where a child pager stands after a page read at `offset` — the SERVER's next
 *  position (an older server without `nextOffset` falls back to counting). A page
 *  that says "more" without moving the position can make no progress, so it
 *  ends the sequence rather than asking for the same page forever. */
export function pagerAfter(
    page: { children: GraphNode[]; hasMore: boolean; nextOffset?: number | null },
    offset: number, direction: 'asc' | 'desc', childCount: number, lastUrn: string | null = null,
): ChildPageState {
    const next = page.nextOffset ?? offset + page.children.length
    return {
        offset: next,
        hasMore: page.hasMore && next > offset,
        direction,
        lastUrn: page.children.length > 0 ? page.children[page.children.length - 1].urn : lastUrn,
        childCount,
    }
}

// Where this parent's pager resumes — read from the store AT THE MOMENT
// it is asked (null = nothing to fetch). A live pager — same order, same
// childCount, its last child still in the store — resumes where the SERVER
// said the next page starts, and it alone says when the parent is
// exhausted. Anything else (first expand, a graph replaced under it, the
// other sort order) starts at the TOP: the children already held are not
// necessarily the first ones in this order — a prefetch in the other
// direction, children placed by hand — so starting after "however many are
// held" skipped the rest for good. Rows already held are skipped as they
// come back.
function childPagerAt(
    parentId: string, direction: 'asc' | 'desc', containmentEdgeTypes: string[],
): { parentNode: LineageNode; childCount: number; at: ChildPageState } | null {
    const { nodes, edges, _nodeIndex, childPaging } = useCanvasStore.getState()
    // Read through the indexes built once per array (`lib/storeIndex.ts`): asked once per page of
    // every parent, a scan of the whole store each time grew with everything loaded.
    const held = nodeIndexOf(nodes)
    const parentNode = held.get(parentId)
    if (!parentNode || parentNode.id !== parentId) return null
    const nodeData = parentNode.data as { childCount?: number | null; metadata?: { childCount?: number | null } }
    // UNKNOWN IS NOT ZERO.
    //
    // `childCount` is deliberately null on any read path that cannot count
    // containment edges live — `/ancestors` is one, and it is exactly the
    // path a deep reveal seeds its chain from. Folding that null into 0
    // meant every such ancestor was treated as childless and its page was
    // never fetched: the reveal stopped partway, the target never landed,
    // and the container rendered with no children and no way to open it.
    //
    // Only a counted zero means "nothing to load". Unknown means "ask".
    const rawChildCount = nodeData.childCount ?? nodeData.metadata?.childCount
    if (rawChildCount === 0) return null
    const childCount = typeof rawChildCount === 'number' ? rawChildCount : Number.POSITIVE_INFINITY
    const live = childPaging[parentId]
    const resumable = !!live && live.direction === direction && live.childCount === childCount
        && (live.lastUrn === null || _nodeIndex.has(live.lastUrn))
    if (resumable) return live.hasMore ? { parentNode, childCount, at: live } : null
    // Count loaded SAVED children via containment edges (ontology-driven). Optimistic, unsaved
    // children aren't part of the backend's `childCount` and have no server page — counting them
    // would trip the "all loaded" short-circuit; nor is a child primed out of band by a search
    // reveal (`viaReveal`), which no page loaded.
    const containment = containmentIndexOf(edges, containmentEdgeTypes)
    let currentChildrenCount = 0
    for (const kid of childrenOf(containment, parentId)) {
        const child = held.get(kid)
        if (!child || child.id !== kid) continue
        if (child.data?.isPending === 'create' || child.data?.viaReveal) continue
        // The edge placing it here, when it is the one the index kept; a child with a second parent
        // is looked for among this parent's edges.
        const placing = containment.parentEdgeOf.get(kid)
        const edge = placing?.source === parentId ? placing : edges.find((e) => e.source === parentId && e.target === kid)
        if (edge?.data?.isPending === 'create') continue
        currentChildrenCount += 1
    }
    // If we have all children, don't refetch
    if (currentChildrenCount >= childCount && childCount > 0) return null
    return { parentNode, childCount, at: { offset: 0, hasMore: true, direction, lastUrn: null, childCount } }
}

type ChildPage = Awaited<ReturnType<GraphDataProvider['getChildrenWithEdges']>>

/** What a child page of `parentId` (read as `urn`) brings that the store does
 *  not hold yet; `progressed` when anything; the rows it delivered again. */
function pageRows(parentId: string, urn: string, result: ChildPage) {
    const { _nodeIndex: held, _edgeIndex: heldEdges } = useCanvasStore.getState()
    const nodesToAdd: LineageNode[] = []
    const newIds = new Set<string>()
    const reDelivered: string[] = []
    for (const child of result.children) {
        if (held.has(child.urn)) reDelivered.push(child.urn)
        else if (!newIds.has(child.urn)) {
            nodesToAdd.push(toCanvasNode(child))
            newIds.add(child.urn)
        }
    }

    // A sibling edge whose far end is not loaded yet is held back —
    // it comes again with that sibling's own page — so nothing is
    // lost. A roll-up cell is dropped: asked untyped, the server
    // reads the lineage types its ontology resolves, which can
    // include :AGGREGATED.
    const isLoaded = (u: string) => u === parentId || u === urn || held.has(u) || newIds.has(u)
    const edgesToAdd = [
        ...result.containmentEdges,
        ...result.lineageEdges.filter(e => !isAggregatedEdge(e) && isLoaded(e.sourceUrn) && isLoaded(e.targetUrn)),
    ].map(e => toCanvasEdge(e))
    const progressed = nodesToAdd.length > 0 || edgesToAdd.some(e => !heldEdges.has(e.id))
    return { nodesToAdd, edgesToAdd, progressed, reDelivered }
}

/** A revealed child a page actually delivered is now a normal loaded child —
 *  clear the flag. */
function clearViaReveal(reDelivered: string[]) {
    if (reDelivered.length === 0) return
    const wanted = new Set(reDelivered)
    const { nodes: now, updateNode } = useCanvasStore.getState()
    for (const n of now) {
        if (wanted.has(n.id) && n.data?.viaReveal) updateNode(n.id, { viaReveal: false })
    }
}

/**
 * Cap on parallel `loadChildren` calls in flight. A user clicking "expand
 * all" on a 200-node hierarchy must not fan out 200 simultaneous network
 * requests — that is the primary cause of 300–400% FalkorDB CPU spikes
 * documented in docs/audits/. 6 matches a browser's HTTP/1.1 connection
 * cap; tune via VITE_CHILD_LOAD_CONCURRENCY if needed.
 */
/** Page size for top-level (root) entity loading — roots page exactly
 *  like node children so no layer size silently caps the canvas. */
const ROOT_PAGE_SIZE = 200

export { urnSetKey } from '@/hooks/useBranchCreatedDelta'

const CHILD_LOAD_CONCURRENCY = (() => {
    const fromEnv = Number(import.meta.env?.VITE_CHILD_LOAD_CONCURRENCY)
    return Number.isFinite(fromEnv) && fromEnv >= 1 ? fromEnv : 6
})()

/** The longest a landed child page waits for others to land with it (see the
 *  landing buffer in useGraphHydration). */
export const LANDING_WINDOW_MS = 100

/** Parents one `getChildrenBatch` request asks for: the server's limit. */
export const CHILDREN_BATCH_MAX = 50

/** Landed rows whose lineage is read per call, and calls at once, once the
 *  loads that brought them have settled (see `primeSettled`). */
const PRIME_CHUNK = 500
const PRIME_CONCURRENCY = 2

/** What waits in useGraphHydration's landing buffer to commit as one update. */
interface Landings {
    pages: Array<ChildPageLanding & { generation: number; signal: AbortSignal }>
    /** Flows read for rows already landed, and the rows they were read for. */
    flows: Array<{ edges: LineageEdge[]; rows: ReadonlySet<string>; generation: number; partial: { in: string[]; out: string[] } }>
    /** Containers whose load starts (true) or ends (false): the last word wins. */
    loading: Map<string, boolean>
    /** Callers waiting for their page to be in the store. */
    waiters: Array<() => void>
    timer: ReturnType<typeof setTimeout> | null
}

const noLandings = (): Landings => ({ pages: [], flows: [], loading: new Map(), waiters: [], timer: null })

/**
 * Cap on parallel node batches during the INITIAL load of a view. A curated
 * view loads its assigned entities 100 URNs per request; a 2,000-entity view
 * used to fire all 20 at once, and the backend — which admits ~8 concurrent
 * calls per data source and sheds the rest with 429 — bounced the tail of
 * the view's own burst. Four keeps the browser's per-host connection budget
 * free for the edge fetch and the rest of the app, and is friendlier to slow
 * links than 20 simultaneous uploads of URN lists. Tune via
 * VITE_HYDRATION_CONCURRENCY.
 */
const HYDRATION_CONCURRENCY = (() => {
    const fromEnv = Number(import.meta.env?.VITE_HYDRATION_CONCURRENCY)
    return Number.isFinite(fromEnv) && fromEnv >= 1 ? fromEnv : 4
})()

/**
 * Ask `/canvas/bootstrap` for a root page instead of making the three calls
 * (`getNodes`, `getEdgesBetween`, and the aggregated read behind them)
 * separately. On by default; set `VITE_CANVAS_BOOTSTRAP=0` to go back.
 *
 * The three fire together and queue on the browser's six HTTP/1.1
 * connections, so over real network RTT what one request saves is the
 * queueing, not the query time — the backend runs the same engine methods in
 * two concurrent waves. A flag and not a rewrite: the fallback below is the
 * old path unchanged, so a regression is a config flip rather than a revert.
 */
const USE_CANVAS_BOOTSTRAP = import.meta.env?.VITE_CANVAS_BOOTSTRAP !== '0'

// ─── Interfaces ─────────────────────────────────────────────────────────────

interface LoadChildrenOptions {
    /** Server-side sort direction for the child page (default 'asc').
     *  All pages of one parent must load under ONE direction — the canvas
     *  drops partially-loaded children when a layer's direction flips. */
    sortDirection?: 'asc' | 'desc'
}

/**
 * What one child page actually delivered. Returned by `loadChildren` so the
 * CALLER can decide whether to say something about it and in what words — the
 * hook itself stays silent, because GraphCanvas and HierarchyCanvas share it
 * and neither announces a load. Only ContextViewCanvas's two user-initiated
 * call sites (expand, "Load N more") speak.
 */
export interface ChildLoadSummary {
    /** The container's display name — the subject of the message. */
    parentLabel: string
    /** The container's entity type id. */
    parentType?: string
    /** Children this page returned. Zero = nothing more to load. */
    arrived: number
    /** Children already loaded before this page — 0 means this was page 1. */
    offset: number
    /** The container's declared total, when it has one. */
    total?: number
    /** Distinct entity types among this page's children — one means the message can use its schema noun. */
    childTypes: string[]
}

export type HydrationPhase = 'idle' | 'roots' | 'edges' | 'children' | 'complete'

/**
 * Authoritative hydration state machine. ALL terminal canvas UI (empty state,
 * provider overlay, success notifications) derives from this single value so the
 * "genuinely empty" and "failed/loading" cases can never be confused — not
 * even transiently during an auto-retry. Transitions:
 *   loading → ready        (a fetch SUCCEEDED — canvas renders; empty-state
 *                           only if it returned 0 nodes)
 *   loading → warming      (provider is loading its dataset — friendly overlay)
 *   loading → slow         (a request was too slow, was shed, or hit a
 *                           transient gateway problem — the provider is
 *                           reachable; calm overlay, keep retrying)
 *   loading → unavailable  (the backend CONFIRMED the provider is unreachable
 *                           — overlay)
 *   loading → error        (code threw while the load ran — a UI library
 *                           reading a property of undefined, a body that was
 *                           not JSON. A bug, named as such: never rendered as
 *                           an outage, never counted by the breaker, retried
 *                           at the same calm cadence as `slow`)
 *   loading → session      (a 401 / CSRF 403 survived the fetch layer's own
 *                           refresh-or-heal and replay — the sign-in needs
 *                           reconnecting, not the provider. Calm overlay
 *                           offering a page reload, which re-runs /auth/me
 *                           (healing CSRF) or lands on /login; keeps retrying
 *                           meanwhile in case the session recovers elsewhere)
 *   warming/slow/unavailable/error/session → ready  (a retry succeeded)
 * A retry NEVER leaves a failed state until it actually succeeds, so the
 * overlay stays put and "Start building" can't flash between attempts.
 *
 * `slow` exists because the canvas used to read every failure that was not a
 * warming provider as an outage: a 504 from a slow query, a 429 from the
 * backend shedding the view's own burst, a client-side timeout on a slow
 * link — all rendered "Graph service is unavailable" over a FalkorDB that was
 * serving fine.
 *
 * `session` exists because `slow` then swallowed auth failures too: with every
 * graph request of an SSO user failing 401 / 403 `csrf_failed`, each view sat
 * on "Taking a little longer than usual" forever — a problem one reload fixes,
 * reported as a slow graph the user could only wait on.
 */
export type HydrationStatus = 'loading' | 'ready' | 'warming' | 'slow' | 'unavailable' | 'error' | 'session'

/** The five ways a load can end without data. See {@link HydrationStatus}. */
export type HydrationFailure = 'warming' | 'slow' | 'unavailable' | 'error' | 'session'

/** Thrown by the reference-view load when the view SHOULD have entities
 *  (has assignments / branch-created delta) but every fetch failed — so the
 *  canvas surfaces the failure instead of a false "empty / Start building". */
class HydrationLoadError extends Error {
    constructor(public kind: HydrationFailure) {
        super(
            kind === 'warming' ? 'PROVIDER_LOADING'
                : kind === 'unavailable' ? 'provider-unavailable'
                : kind === 'error' ? 'application-error'
                : kind === 'session' ? 'session-unrecoverable'
                : 'provider-slow',
        )
        this.name = 'HydrationLoadError'
    }
}

/** Map a rejected load to the state the canvas should show. Anything the
 *  shared classification calls transient (a slow, shed or gateway failure)
 *  is `slow`; only a backend-confirmed outage is `unavailable`; an auth
 *  failure the fetch layer could not repair is `session`; an engine error
 *  thrown by code is `error`, never any of those. */
export function toHydrationFailure(err: unknown): HydrationFailure {
    if (err instanceof HydrationLoadError) return err.kind
    const kind = classifyGraphFailure(err)
    return kind === 'transient' ? 'slow' : kind
}

const FAILURE_SEVERITY: Record<HydrationFailure, number> = { slow: 0, error: 1, warming: 2, unavailable: 3, session: 4 }

/** The state for a load whose batches failed in more than one way: a broken
 *  session outranks everything — it fails every batch, not some, and it is
 *  the only state the user can act on (a reload), so it must not hide behind
 *  an outage they can only wait out. Then a confirmed outage outranks a
 *  warming provider, which outranks a thrown error, which outranks slowness. */
export function worstHydrationFailure(errors: readonly unknown[]): HydrationFailure {
    let worst: HydrationFailure = 'slow'
    for (const err of errors) {
        const kind = toHydrationFailure(err)
        if (FAILURE_SEVERITY[kind] > FAILURE_SEVERITY[worst]) worst = kind
    }
    return worst
}

/** A node being replaced retries on the same fast cadence as a store that is
 *  starting up — both are seconds, not an outage — so both are `warming`. But
 *  they are different events and the person watching should be told which:
 *  "starting up" for a cold store, "reconnecting" for a node rotating under a
 *  graph that was already up. Same status, different words. */
const HYDRATION_FAILOVER_MESSAGE =
    'Reconnecting to the graph store — the node holding this graph is restarting.'

const HYDRATION_FAILURE_MESSAGE: Record<HydrationFailure, string> = {
    warming: 'Your graph is starting up…',
    slow: 'Your graph is taking longer than usual to load. Retrying automatically…',
    unavailable: 'The graph provider for this view is unavailable. Your data is safe — this view will load automatically once the provider is back.',
    error: 'This view hit an error while loading. Your data is safe — retrying automatically; a refresh usually clears it.',
    session: 'Your session needs to reconnect before this view can load. Retrying automatically — reloading the page reconnects it straight away.',
}

/** The copy for a failure, given what actually caused it. Only `warming`
 *  splits by cause; every other state reads the same whatever threw. */
function hydrationMessage(failure: HydrationFailure, cause: unknown): string {
    if (failure !== 'warming') return HYDRATION_FAILURE_MESSAGE[failure]
    const causes = Array.isArray(cause) ? cause : [cause]
    return causes.some(isFailoverFailure)
        ? HYDRATION_FAILOVER_MESSAGE
        : HYDRATION_FAILURE_MESSAGE.warming
}

/** True for the states in which a load ended without (complete) data.
 *  `session` is one on purpose: the retry loop and the visibility /
 *  provider-health re-triggers key off this, so a session repaired elsewhere
 *  (another tab's refresh) fills the view in without the user reloading. */
export function isHydrationFailure(status: HydrationStatus): status is HydrationFailure {
    return status === 'warming' || status === 'slow' || status === 'unavailable' || status === 'error' || status === 'session'
}

/** The view's lineage types less the stored :AGGREGATED cells: the rows on
 *  screen get their roll-ups from /edges/aggregated, never from a read of
 *  their flows. */
function lineageOnly(lineageEdgeTypes: string[]): string[] {
    return lineageEdgeTypes.filter(t => t.toUpperCase() !== 'AGGREGATED')
}

/** The types /edges/between is asked for: containment and lineage, never the
 *  stored :AGGREGATED cells (see the reference hydration's edge fetch).
 *  Untyped only while the view has not declared both kinds. */
function betweenEdgeTypes(containmentEdgeTypes: string[], lineageEdgeTypes: string[]): string[] | undefined {
    const lineage = lineageOnly(lineageEdgeTypes)
    return containmentEdgeTypes.length > 0 && lineage.length > 0
        ? [...containmentEdgeTypes, ...lineage]
        : undefined
}

/** A stored roll-up cell, which an untyped read can still bring. */
function isAggregatedEdge(e: GraphEdge): boolean {
    return String(e.edgeType ?? '').toUpperCase() === 'AGGREGATED'
}

export interface UseGraphHydrationResult {
    /** Load children for a node (empty string = load roots). */
    loadChildren: (parentId: string, options?: LoadChildrenOptions) => Promise<ChildLoadSummary | undefined>
    /** The next page of many parents, up to CHILDREN_BATCH_MAX to a request —
     *  one queue slot and one landing for each request. Settles once their pages
     *  are in the store. */
    loadChildrenBatch: (parentIds: readonly string[], options?: LoadChildrenOptions) => Promise<void>
    /**
     * Cancel a pending or in-flight `loadChildren` for the given parent.
     * Queued tasks are dropped silently; in-flight network requests
     * complete but their results are NOT committed to the canvas store.
     * Call this when the user collapses a node mid-load so a slow
     * response doesn't repopulate a collapsed subtree.
     */
    cancelChildLoad: (parentId: string) => void
    /** True when any loading operation is in progress. */
    isLoading: boolean
    /** Set of node IDs currently being loaded. */
    loadingNodes: Set<string>
    /** Set of node IDs that failed to load. */
    failedNodes: Set<string>
    /** Load the next page of top-level (root) entities. */
    loadMoreRoots: () => Promise<void> | void
    /** Count of root entities loaded so far. */
    rootsLoaded: number
    /** Heuristic: the last root page was full, so more likely exist. */
    rootsHaveMore: boolean
    /** Parents the server says have no further pages, each with the childCount
     *  that was said against: honour it only while the parent still has that. */
    exhaustedParents: Map<string, number>
    /** Next page of each named entity feed that has more (a column's end; a
     *  Hierarchy/Graph "more" control). */
    loadMoreFeeds: (feedKeys: string[]) => Promise<void>
    /** With `primeWhenAsked`: reads the lineage of these rows, among those landed and not read yet,
     *  once the loads under way settle. */
    primeRows: (ids: Iterable<string>) => void
    /** Current phase of initial hydration (only meaningful when hydrate=true). */
    hydrationPhase: HydrationPhase
    /** Error message if hydration failed (e.g. provider unavailable/warming). */
    hydrationError: string | null
    /** Authoritative terminal state. Drives the canvas overlay/empty-state so a
     *  failed/warming/loading load is never rendered as an empty graph. */
    hydrationStatus: HydrationStatus
    /** Explicit user-triggered retry for a warming/unavailable provider. */
    retryHydration: () => void
    /** Refetch the edges among the loaded nodes, once (the edge banner's Retry). */
    retryEdges: () => Promise<void>
    /** A partial load has used its fast attempts and stopped retrying on its
     *  own; retryHydration (the pill's Retry) starts it again. */
    autoRetryStopped: boolean
}

/** What a partial curated load already has, for a retry of the SAME load:
 *  the URNs whose batch answered and the nodes they brought. */
interface HydrationCarry {
    key: string
    answered: Set<string>
    nodes: GraphNode[]
}

interface UseGraphHydrationOptions {
    /**
     * When true, runs the initial hydration effect that loads root nodes + edges
     * on mount / view change. Only ONE component should set this to true
     * (CanvasRouter). All other consumers should leave it false (default) and
     * only use loadChildren.
     */
    hydrate?: boolean
    /**
     * Relationship types to load with every child page and its priming beside the view's lineage
     * — the new Graph board's other relationship types. None by default: every other caller asks
     * exactly as before.
     */
    extraEdgeTypes?: readonly string[]
    /**
     * When true, a landed row's lineage to the rest of the canvas is read only once `primeRows`
     * names it — the new Graph board names the rows it draws, so of a page of 100 whose window
     * draws 12, the 12 are read. Without it every landed row is read once its loads settle.
     */
    primeWhenAsked?: boolean
}

// ─── Conversion Utilities (exported for reuse) ──────────────────────────────

/**
 * Convert a backend GraphNode to a canvas LineageNode.
 *
 * Explicit field-by-field map (no `...n` spread) so the canvas store doesn't
 * carry both `displayName` AND `label`, both `entityType` AND `type`, etc.
 * Values pass through verbatim — including empty strings — to preserve
 * wire fidelity. Callers that need a "treat empty as absent" rule should
 * apply it at the consumer, not here.
 */
// Moved to '@/lib/canvasNodeMapper' (pure module) so mapping-only consumers
// don't inherit this hook's heavy transitive imports; re-exported here to
// keep the existing import surface intact.
export { toCanvasNode, toCanvasEdge }

/**
 * PURE: the closed-scope by-URN load set for a reference/Context Model view.
 *
 * A closed-scope view (persisted `entityAssignments`) loads ONLY `assignedUrns`
 * by default — an entity created in the active branch's draft has no persisted
 * assignment yet, so it would never be fetched (never rendered). In a DRAFT,
 * union the branch-created delta (`useBranchCreatedDelta`) into the load set so
 * those entities fetch too. Outside a draft (main/published) — or with an empty
 * delta — the set is unchanged: assigned-only. This is the mandatory regression
 * guard: a view with NO branch-created entities loads EXACTLY as before.
 */
export function closedScopeLoadUrns(
    assignedUrns: Set<string>,
    delta: Set<string>,
    isDraft: boolean,
): string[] {
    if (!isDraft || delta.size === 0) return [...assignedUrns]
    return [...new Set([...assignedUrns, ...delta])]
}

/** The feed key of a column's pins that didn't load with the view. */
export const pinsFeedKey = (layerId: string) => `pins:${layerId}`

/**
 * PURE: which of a view's pins load with it (`now`, at most `size` but for the anchors), and which
 * wait for their column's Load more (`later`, by layer, in order).
 *
 * The anchors come first: an anchored column draws its anchor's children. Then a pin of each
 * column in turn, in layer order, so every column gets some — pins placed by hand before those an
 * import placed. A pin to a column the layout no longer lists comes after those it lists.
 */
export function pinsPage(
    layout: { layers: ViewLayerConfig[]; assignments: Record<string, { layerId?: string; assignedBy?: string } | undefined> },
    size: number,
): { now: string[]; later: Map<string, string[]> } {
    const anchors = new Set(layout.layers.map(l => l?.anchorUrn).filter((u): u is string => !!u))
    const queues = new Map<string, { hand: string[]; imported: string[] }>(
        layout.layers.filter(l => !!l?.id).map(l => [l.id, { hand: [], imported: [] }]))
    const now: string[] = []
    for (const [urn, entry] of Object.entries(layout.assignments)) {
        const layerId = entry?.layerId
        if (!layerId) continue
        if (anchors.has(urn)) { now.push(urn); continue }
        let queue = queues.get(layerId)
        if (!queue) queues.set(layerId, (queue = { hand: [], imported: [] }))
        ;(entry.assignedBy === 'import' ? queue.imported : queue.hand).push(urn)
    }
    const lists = [...queues].map(([layerId, q]) => ({ layerId, urns: [...q.hand, ...q.imported], taken: 0 }))
    for (let i = 0; now.length < size; i++) {
        const turn = lists.filter(l => i < l.urns.length)
        if (turn.length === 0) break
        for (const list of turn) {
            if (now.length >= size) break
            now.push(list.urns[i])
            list.taken = i + 1
        }
    }
    const later = new Map<string, string[]>()
    for (const list of lists) {
        if (list.taken < list.urns.length) later.set(list.layerId, list.urns.slice(list.taken))
    }
    return { now, later }
}

/** The types ONE layer claims by rule, as written: `layer.entityTypes` and its
 *  rules' `entityTypes`. Shared with the canvas's per-column paging so what a
 *  view loads and what a column pages can never disagree. */
export function layerClaimedTypes(layer: ViewLayerConfig): string[] {
    return [...(layer.entityTypes ?? []), ...(layer.rules ?? []).flatMap(r => r.entityTypes ?? [])]
}

/**
 * The entity types an OPEN reference view loads by type (Rules + assignments):
 * every type a layer claims by rule (layerClaimedTypes), in the spelling the
 * view's ontology declares (matched case-insensitively; the provider widens a
 * declared type to the graph's observed spellings). A type the ontology does not
 * declare is never loaded, nor is a type no layer claims. Empty means the view
 * loads by its placements alone.
 */
export function claimedFeedTypes(layers: ViewLayerConfig[], schemaEntityTypes: EntityTypeDefinition[]): string[] {
    const declared = new Map(schemaEntityTypes.map(et => [caseFold(et.id), et.id]))
    return [...new Set(layers.flatMap(layerClaimedTypes).flatMap(t => declared.get(caseFold(String(t))) ?? []))]
}

// ─── The Hook ───────────────────────────────────────────────────────────────

export function useGraphHydration(options?: UseGraphHydrationOptions): UseGraphHydrationResult {
    const enableHydration = options?.hydrate ?? false

    const provider = useGraphProvider()
    const { providerVersion, workspaceId: providerWsId, dataSourceId: providerDsId } = useGraphProviderContext()
    // A past revision: a subset view's layers are a search's matches, which reads the graph as it is.
    const atRevision = (useViewExecutionContext()?.asOfSeq ?? null) != null

    // Force the client-side circuit breakers closed so a re-attempt actually
    // probes the provider. Without this, an OPEN breaker (it opens for ~15s
    // after failures, longer with a Retry-After) makes every retry throw
    // "circuit open" WITHOUT a network call — which is exactly why clicking
    // "Retry now" did nothing until a full page refresh (which builds a fresh
    // provider + breaker). Same singletons the provider uses. Resets EVERY
    // endpoint class for this scope, not just 'default': hydration also
    // fetches through 'children' (/edges/between, /children-with-edges), and
    // a stale open breaker on that class would fast-fail the recovery retry.
    const forceReprobe = useCallback(() => {
        resetCircuitBreakers(providerWsId ?? undefined, providerDsId ?? undefined)
    }, [providerWsId, providerDsId])
    const containmentEdgeTypes = useViewContainmentEdgeTypes()
    const lineageEdgeTypes = useViewLineageEdgeTypes()
    // By value: a new array of the same types asks the same.
    const extraKey = (options?.extraEdgeTypes ?? []).join('\u0000')
    // eslint-disable-next-line react-hooks/exhaustive-deps -- keyed on the types' joined names
    const extraEdgeTypes = useMemo(() => [...(options?.extraEdgeTypes ?? [])], [extraKey])
    /** What a child page and its priming ask for beside containment: the view's lineage and the
     *  extra types. Untyped, as before, when the view declares no lineage (everything comes). */
    const pageEdgeTypes = useMemo(() => {
        const lineage = lineageOnly(lineageEdgeTypes)
        return lineage.length > 0 ? [...lineage, ...extraEdgeTypes] : undefined
    }, [lineageEdgeTypes, extraEdgeTypes])
    const rootEntityTypes = useViewRootEntityTypes()
    const schemaEntityTypes = useViewEntityTypes()
    const isSchemaReady = useViewSchemaIsReady()
    const activeView = useActiveView()
    // Whether the store holds the layout of the branch the canvas reads. A config is Published's
    // until the canvas reads the draft's copy of it (ContextViewCanvas.rereadBranchView), which
    // writes the layout and `layoutBranchId` together: loading before that drew Published's
    // placements under the draft's name, and nothing loaded the draft's when they arrived. A
    // gesture changes the layout but not the marker, so it never reloads.
    const layoutRead = (activeView?.layoutBranchId ?? null) === useCanvasBranchId(activeView)
    // Branch-created delta: URNs created in the active branch's draft (see
    // useBranchCreatedDelta.ts). Unioned into the by-URN load set below (either
    // scope), ONLY in a draft, so freshly-created entities fetch even before
    // they land in the view's persisted `entityAssignments`.
    const branchCreatedDelta = useBranchCreatedDelta()
    const isDraft = useIsDraftMode()
    // The COMMITTED-in-branch half of the delta comes from `activeChangeSet`,
    // which is fetched asynchronously (CanvasVersioningBar's diff-vs-main query)
    // and is still null on the render where this hook's mount effect first
    // fires — so a real page reload would otherwise permanently miss
    // previously-committed created entities (the closure below never re-runs).
    // Re-derive a content-stable key from JUST the committed portion (sorted,
    // joined) and use it as an extra effect dependency so hydration re-runs
    // once when that async diff resolves. Deliberately NOT keyed on the
    // live-staged portion: a staged (unsaved) create is already rendered
    // optimistically (`isPending: 'create'` in the canvas store, see
    // loadChildren above) and re-hydrating would clear+refetch the whole
    // canvas, wiping that not-yet-saved node (it doesn't exist server-side
    // yet, so the refetch wouldn't bring it back).
    const activeChangeSet = useBranchStore((s) => s.activeChangeSet)
    // Not for a change set made of what a draft too large to list did to the nodes already loaded:
    // each answer about newly loaded nodes finds creates that are drawn already, and reloading for
    // them loaded new ones to ask about — a canvas cleared and loaded again for as long as the draft
    // had new entities to find.
    const committedDeltaKey = useMemo(
        () => (isDraft && !activeChangeSet?.visibleOnly ? committedCreatesOf(activeChangeSet).key : ''),
        [isDraft, activeChangeSet],
    )
    // Content-stable keys for the hydration effect deps: the schema store
    // rebuilds these arrays on every reload (token refresh, permission poll
    // tick), and an identity-churned-but-identical array re-triggers the
    // effect — whose cleanup resets initializedKeyRef, re-running the full
    // clear + chunked getNodes/getEdgesBetween burst. Keying on content
    // means only a REAL type-set change re-hydrates. Accepted tradeoff: a
    // schema edit that changes only hierarchy metadata (not the id set)
    // won't re-hydrate — real ontology swaps change providerVersion or the
    // id set. The effect body still reads the closure arrays; their content
    // matches the key by construction.
    const rootTypesKey = useMemo(() => [...rootEntityTypes].sort().join('|'), [rootEntityTypes])
    const schemaTypesKey = useMemo(
        () => schemaEntityTypes.map(et => et.id).sort().join('|'),
        [schemaEntityTypes],
    )
    // The types an open reference view claims (claimedFeedTypes), keyed on content.
    // Not a hydration dep: a type a rule edit newly claims is paged in place (see the
    // effect after loadMoreFeeds), and a dropped claim loads nothing.
    const activeLayout = activeView?.layout
    const claimedTypesKey = useMemo(() => {
        const layout = normalizeReferenceLayout(activeLayout?.referenceLayout)
        // Curated never feeds by type; nor does a subset view, whose layers list its search's matches.
        if (activeLayout?.type !== 'reference' || activeView?.search
            || deriveEntityScope(activeView?.content, layout) === 'curated') return ''
        return claimedFeedTypes(layout.layers, schemaEntityTypes).join('|')
    }, [activeLayout, activeView?.content, activeView?.search, schemaEntityTypes])
    // A subset view's search, and how many times someone has asked its layers for
    // answers on the current data: either re-reads the layers.
    const subsetNonce = useCanvasStore(s => s.subsetRefreshNonce)
    // A view made from a query re-reads its member feeds the same way, after an
    // update swaps in its new members (useRefreshOnOpen bumps the nonce).
    const subsetKey = activeView?.search ? `|subset:${JSON.stringify(activeView.search)}#${subsetNonce}`
        : activeView?.membership ? `|members#${subsetNonce}` : ''
    // The new Graph canvas (preview) starts from the top level alone; read reactively, so switching
    // it re-runs the load for an open view.
    const graphExplorerOn = useFeature(GRAPH_EXPLORER_FEATURE)
    // Unless the reader sent this view back to the current Graph canvas: it loads as that one does.
    const boardOptedOut = useBoardOptedOut(activeView?.id)
    const lastSubsetNonceRef = useRef(0)
    // The view a subset feed's next page is asked for, read when the page is
    // fetched (after commit), so it is set in an effect, not during render.
    const activeViewIdRef = useRef<string | null>(null)
    useEffect(() => { activeViewIdRef.current = activeView?.id ?? null }, [activeView?.id])

    const [loadingNodes, setLoadingNodes] = useState<Set<string>>(new Set())
    const [failedNodes, setFailedNodes] = useState<Set<string>>(new Set())
    const [hydrationPhase, setHydrationPhase] = useState<HydrationPhase>('idle')
    // hydrationError is the human message for the overlay; hydrationStatus is the
    // authoritative state that ALL terminal UI derives from (see HydrationStatus).
    const [hydrationError, setHydrationError] = useState<string | null>(null)
    const [hydrationStatus, setHydrationStatus] = useState<HydrationStatus>('loading')
    // Bumped to re-run the hydration effect for a bounded/persistent auto-retry
    // while the provider is warming up / down (see the retry effect below).
    const [retryEpoch, setRetryEpoch] = useState(0)
    const retryCountRef = useRef(0)
    // Set when a partial load has used its fast attempts (see markPartial).
    const [autoRetryStopped, setAutoRetryStopped] = useState(false)
    // A partial load's progress (HydrationCarry): its retry asks only for the rest.
    const carryRef = useRef<HydrationCarry | null>(null)
    // Last (provider, view) key the retry budget was reset for — so a genuinely
    // NEW view starts fresh at 'loading' with a full retry budget, while a retry
    // of the SAME view keeps counting.
    const lastInitKeyRef = useRef<string | null>(null)
    // The (provider, view) key of the last load that settled 'ready' — so work keyed
    // on "this view is loaded" never acts on a status left over from the previous view.
    const readyKeyRef = useRef<string | null>(null)

    // Prevent infinite retries when API returns [] for roots
    const rootsAttemptedForRef = useRef<string | null>(null)

    // ── Root pagination ──────────────────────────────────────────────
    // Layer roots page in ROOT_PAGE_SIZE batches, exactly like node
    // children — the previous single fetch of 200 was the last silent
    // cap on the canvas ("never lose data" invariant). Offset tracked
    // in a ref (read at click time); count mirrored to state for the
    // status chip; have-more uses the full-page heuristic shared with
    // the truncation banners.
    const rootsLoadedRef = useRef(0)
    const [rootsLoaded, setRootsLoaded] = useState(0)
    const [rootsHaveMore, setRootsHaveMore] = useState(false)

    // Track (provider, viewId) so reference views reload when the active view changes.
    const initializedKeyRef = useRef<string | null>(null)

    // Bounded queue for child-load tasks. Caps parallel `loadChildren`
    // calls at CHILD_LOAD_CONCURRENCY and exposes per-key cancellation
    // (used by the canvas when a user collapses a node mid-load).
    const queueRef = useRef<BoundedQueue>(new BoundedQueue(CHILD_LOAD_CONCURRENCY))

    // ── Child pages land together ────────────────────────────────────
    // Every store update re-renders the whole canvas, and with thousands of
    // rows that render costs more than the page did. Opening a level of 100
    // containers landed 100 pages one render each: the main thread fell behind
    // the network (a level it could serve in 2 s took 10) and scrolling
    // stuttered until the last page was in. So a landed page waits, at most
    // LANDING_WINDOW_MS, for the pages landing with it, and they commit as ONE
    // update, together with their containers' loading state, so no container
    // reads as loaded before its rows are in the store. When nothing else is
    // on its way the buffer lands at once: a single expand waits for nothing.
    //
    // The window stretches to twice what the last landing took to render, so
    // landing holds at most a third of the main thread: with 10,000 rows one
    // render of the canvas outlasts a fixed window, and renders back to back
    // left scrolling no frames at all.
    const landingRef = useRef<Landings>(noLandings())
    const landingCostRef = useRef(0)
    const flushLandingsRef = useRef<() => void>(() => {})
    const scheduleLanding = useCallback(() => {
        const l = landingRef.current
        l.timer ??= setTimeout(() => flushLandingsRef.current(), Math.max(LANDING_WINDOW_MS, 2 * landingCostRef.current))
    }, [])
    /** A container's load has started: said at once when nothing waits to land,
     *  else with the next landing, so a load that starts as another lands (the
     *  queue moving on) costs no render of its own. */
    const markLoading = useCallback((ids: readonly string[]) => {
        const l = landingRef.current
        if (l.timer === null) setLoadingNodes(prev => new Set([...prev, ...ids]))
        else for (const id of ids) l.loading.set(id, true)
    }, [])

    // The landed rows' lineage to the REST of the canvas. The server answers a
    // child page with cross-child lineage only — edges between the children it
    // returned, deliberately, to keep that query O(pageSize²) — so a row from
    // "Load 13 more" arrived with no flow to anything already on screen.
    //
    // Read once the loads that brought the rows have settled, PRIME_CONCURRENCY
    // reads at a time, rather than one chain of reads per page as it lands:
    // opening a level of 100 containers started 100 such chains at once, each
    // competing with the pages themselves for the browser's six connections.
    // Its flows land like a page does. A failure costs those rows their flows,
    // not the page.
    //
    // With `primeWhenAsked` a landed row waits, by its graph's generation, until
    // `primeRows` names it: the Graph board reads the lineage of what it draws,
    // and of the rest of a page once Show more draws it.
    const primeWhenAsked = options?.primeWhenAsked ?? false
    const unprimedRef = useRef<{ generation: number; ids: string[]; waiting: Set<string>; running: boolean }>({ generation: -1, ids: [], waiting: new Set(), running: false })
    const primeTypes = pageEdgeTypes ?? lineageEdgeTypes
    const primeWithRef = useRef({ provider, lineageEdgeTypes: primeTypes, containmentEdgeTypes })
    useEffect(() => { primeWithRef.current = { provider, lineageEdgeTypes: primeTypes, containmentEdgeTypes } })
    const primeSettled = useCallback(() => {
        const u = unprimedRef.current
        if (u.running || u.ids.length === 0) return
        u.running = true
        void (async () => {
            try {
                while (u.ids.length > 0) {
                    const { generation, ids } = u
                    u.ids = []
                    const { provider: from, lineageEdgeTypes: lineage, containmentEdgeTypes: containment } = primeWithRef.current
                    const chunks: string[][] = []
                    for (let i = 0; i < ids.length; i += PRIME_CHUNK) chunks.push(ids.slice(i, i + PRIME_CHUNK))
                    let left = chunks.length
                    await mapWithConcurrency(chunks, PRIME_CONCURRENCY, async (rows) => {
                        try {
                            probe.count('prime.rows', rows.length)
                            const { edges, partial } = await primeLineageFor(from, rows, lineage, containment)
                            landingRef.current.flows.push({ edges, rows: new Set(rows), generation, partial })
                        } catch (e) {
                            console.warn('[children] lineage priming failed', e)
                        }
                        // The last read, with nothing else on its way, lands at once.
                        if (--left === 0 && u.ids.length === 0 && queueRef.current.size() === 0) flushLandingsRef.current()
                        else scheduleLanding()
                    })
                }
            } finally {
                u.running = false
            }
        })()
    }, [scheduleLanding])

    const flushLandings = useCallback(() => {
        const l = landingRef.current
        if (l.timer !== null) clearTimeout(l.timer)
        landingRef.current = noLandings()
        // The render this update causes runs before the next task.
        const began = performance.now()
        setTimeout(() => { landingCostRef.current = performance.now() - began }, 0)
        const store = useCanvasStore.getState()
        const generation = store.graphGeneration
        // A page whose load was cancelled meanwhile (a collapse), or read for a
        // graph since replaced, does not land.
        const pages = l.pages.filter(p => !p.signal.aborted && p.generation === generation)
        // A flow keeps only while its end among the rows it was read for is
        // still held (a sort flip refetches the page, a collapse prunes it).
        const flows = l.flows.filter(f => f.generation === generation)
        const flowEdges = flows.flatMap(f => f.edges.filter(e =>
            [e.source, e.target].every(end => !f.rows.has(end) || store._nodeIndex.has(end))))
        if (pages.length > 0 || flowEdges.length > 0) store.addChildPages(pages, flowEdges)
        // Rows whose read came back at its cap: more flows than arrived.
        if (flows.length > 0) store.markLineagePartial({
            in: flows.flatMap(f => f.partial.in), out: flows.flatMap(f => f.partial.out),
        })
        if (l.loading.size > 0) setLoadingNodes(prev => {
            const next = new Set(prev)
            l.loading.forEach((on, id) => { if (on) next.add(id); else next.delete(id) })
            return next
        })
        const u = unprimedRef.current
        if (u.generation !== generation) Object.assign(u, { generation, ids: [], waiting: new Set() })
        for (const p of pages) for (const n of p.nodes) {
            if (primeWhenAsked) u.waiting.add(n.id)
            else u.ids.push(n.id)
        }
        if (queueRef.current.size() === 0) primeSettled()
        for (const resolve of l.waiters) resolve()
    }, [primeSettled, primeWhenAsked])
    useEffect(() => { flushLandingsRef.current = flushLandings })

    const primeRows = useCallback((ids: Iterable<string>) => {
        const u = unprimedRef.current
        // Rows still waiting from a graph since replaced are not read: the new graph's first
        // landing drops them.
        if (u.waiting.size === 0 || u.generation !== useCanvasStore.getState().graphGeneration) return
        const before = u.ids.length
        for (const id of ids) if (u.waiting.delete(id)) u.ids.push(id)
        if (u.ids.length > before && queueRef.current.size() === 0) primeSettled()
    }, [primeSettled])

    // Parents a batch is reading, each with its own stop (cancelChildLoad), the
    // batch's queue key, and when the batch has landed.
    const batchedRef = useRef(new Map<string, { stop: AbortController; key: string; done: Promise<void> }>())
    const batchSeqRef = useRef(0)

    // Reset when provider changes (e.g. workspace/datasource switch)
    useEffect(() => {
        rootsAttemptedForRef.current = null
        // (Root pagination STATE resets in the root-load branch itself —
        // setState here would run synchronously inside this effect.)
        rootsLoadedRef.current = 0
        // Also reset the hydration guard so re-hydration happens on provider change
        initializedKeyRef.current = null
        // Cancel everything queued under the previous provider
        queueRef.current.cancelAll()
    }, [provider])

    // ─── Initial Hydration Effect (only when hydrate=true) ──────────────
    //
    // This effect ONLY fires in CanvasRouter. Individual canvas components
    // (HierarchyCanvas, ContextViewCanvas, etc.) call useGraphHydration()
    // without { hydrate: true }, so they skip this entirely and only use
    // loadChildren.

    useEffect(() => {
        if (!enableHydration) return
        // Inside ViewExecutionProvider, isSchemaReady is always true because
        // the provider gates children behind schema readiness. Outside (legacy),
        // it reflects the global schema loading state.
        if (!isSchemaReady) return

        const layoutType = activeView?.layout.type ?? 'graph'
        const isReferenceView = layoutType === 'reference'

        // Key on providerVersion + view ID + layout type. The provider IS the
        // scope (its wsId/dsId are fixed at construction), so we don't need to
        // include workspace/datasource IDs in the key — changing the view's
        // scope changes the provider, which changes providerVersion.
        // A subset view also re-reads its layers when its search changes or someone asks
        // for answers on the current data (subsetRefreshNonce).
        const isExplorerView = graphExplorerOn && !boardOptedOut && opensGraphCanvas(layoutType)
        const initKey = `${providerVersion}:${activeView?.id ?? 'default'}:${layoutType}${subsetKey}${isExplorerView ? '|explorer' : ''}`

        if (initializedKeyRef.current === initKey) return
        if (isReferenceView && !layoutRead) {
            // The branch's layout isn't read yet: what the store holds is another branch's (on a
            // fresh open, Published's). Show the load, and load when it arrives. After the key
            // check: a config replaced under a load already done must not undo it.
            readyKeyRef.current = null
            if (lastInitKeyRef.current !== initKey) useCanvasStore.getState().setGraph([], [])
            setHydrationStatus('loading')
            setHydrationError(null)
            setHydrationPhase('roots')
            return
        }
        initializedKeyRef.current = initKey
        // Not ready until this run settles: a 'ready' left from the run before must
        // not let the claimed-feed effect seed feeds this run is about to write.
        readyKeyRef.current = null

        // A genuinely NEW view (new initKey) resets the retry budget.
        const isFreshView = lastInitKeyRef.current !== initKey
        if (isFreshView) {
            lastInitKeyRef.current = initKey
            retryCountRef.current = 0
        }
        // Keyed on the other deps too, so only a retry reuses a partial load's
        // progress: a save or a schema change reloads in full.
        const carryKey = `${initKey}|${rootTypesKey}|${schemaTypesKey}|${committedDeltaKey}`
        const carry = !isFreshView && carryRef.current?.key === carryKey ? carryRef.current : null
        carryRef.current = null
        // Any ACTIVE load — a fresh view OR a re-fetch of the same view (deps
        // churned) — must show 'loading', NOT 'ready'. Otherwise the canvas is
        // cleared (setGraph([],[]) below) while status is still 'ready' from the
        // previous success, and the empty-state gate (status==='ready' &&
        // nodes===0) flashes "Start building" in the reload gap. A RETRY of a
        // FAILED load is the one exception: keep the warming/unavailable overlay
        // (retryCountRef>0 marks it) so it doesn't blink either. So the empty
        // state is reachable ONLY from a SETTLED successful load (markReady).
        const isRetry = retryCountRef.current > 0
        if (!isRetry) {
            setHydrationStatus('loading')
            setHydrationError(null)
        }

        // Mark this view as (re)loading synchronously, before the async fetch.
        // Otherwise a stale 'complete' from the previous view lingers through
        // the switch, and anything gated on "hydration finished" (the ghost
        // shimmer, the staged-draft restore) would fire against the
        // about-to-be-cleared canvas.
        setHydrationPhase('roots')

        const { setGraph } = useCanvasStore.getState()

        // The single SUCCESS terminal: a fetch returned (with data or genuinely
        // empty). Clears any error and moves to 'ready' — the ONLY state in
        // which the canvas may show "Start building". Called from every
        // successful path so no success can leave a stale error/overlay up.
        const markReady = () => {
            readyKeyRef.current = initKey
            setHydrationError(null)
            setHydrationStatus('ready')
            setHydrationPhase('complete')
            setAutoRetryStopped(false)
        }

        // A load that rendered SOME of the view but not all of it: the nodes
        // that arrived stay on screen, the status records why the rest did
        // not, and the retry loop asks again for the remainder. Not 'ready'
        // — 'ready' means complete — and not the blocking overlay either: the
        // canvas has data, so CanvasRouter shows a pill over it instead.
        // Past its fast attempts it stops asking on its own: the pill offers
        // Retry, and re-running the view every minute re-fetched its heaviest
        // read, /edges/between, forever. Warming is the backend saying "retry
        // later", so that keeps going.
        const markPartial = (failure: HydrationFailure, cause?: unknown) => {
            setHydrationStatus(failure)
            setHydrationError(hydrationMessage(failure, cause))
            setHydrationPhase('complete')
            setAutoRetryStopped(failure !== 'warming' && retryCountRef.current >= PROVIDER_RETRY_MAX_ATTEMPTS)
        }

        // Clear the canvas ONLY for a genuinely new view. A reload of the SAME
        // view — a retry after a failed or partial load, a schema-deps churn —
        // keeps what is on screen until the new load lands (`setGraph` below
        // replaces atomically), so a slow provider never wipes a canvas the
        // user is reading; the overlay/pill say a refresh is in progress. The
        // empty-state gate is status==='ready' && nodes===0, so kept nodes can
        // never leak into "Start building". Do NOT clear hydrationError/status
        // on a RETRY either — that's what caused the overlay to blink to "Start
        // building" between attempts; a retry only clears them by SUCCEEDING
        // (markReady) below.
        if (isFreshView) setGraph([], [])
        // How this load writes the graph. A genuinely NEW view replaces the canvas. A re-run of the
        // SAME view — after a save changed the draft's diff, a retry, an ontology refresh — MERGES:
        // replacing threw away every child page the user had expanded, so saved children vanished
        // after each save until their parent was collapsed and re-opened. (Unsaved work survives
        // either way: every graph write overlays the pending edits, see stagedOverlay.)
        const writeGraph = isFreshView
            ? setGraph
            : (n: LineageNode[], e: LineageEdge[]) => useCanvasStore.getState().addGraph(n, e)
        // Fresh attempt → fresh integrity state; failures from the previous
        // attempt would otherwise keep the incomplete-canvas banner/pill up
        // after a clean reload.
        useCanvasStore.getState().clearEdgeFetchFailures()
        useCanvasStore.getState().setEdgesTruncated(false)
        useCanvasStore.getState().clearNodeFetchFailures()
        useCanvasStore.getState().setCreatedRootsNotLoaded(0)
        useCanvasStore.getState().setPlacementsNotFound(null)
        useCanvasStore.getState().setSubsetIssue(null)
        // A refresh asks each layer for an answer on the current data, not a recent one.
        const refreshSubset = subsetNonce > 0 && subsetNonce !== lastSubsetNonceRef.current
        lastSubsetNonceRef.current = subsetNonce

        const controller = new AbortController()

        const hydrate = async () => {
            try {
                if (isReferenceView) {
                    // ── Reference / Context View ────────────────────────
                    // Rules + assignments: load every entity PLACED in this view (by URN)
                    // and, in an OPEN view, every entity of the types its layers claim by
                    // rule. A type no layer claims never loads.

                    // Collect all assigned root URNs from the canonical assignment map.
                    const normLayout = normalizeReferenceLayout(activeView?.layout?.referenceLayout)
                    const assignedUrns = new Set<string>()
                    for (const [urn, entry] of Object.entries(normLayout.assignments)) {
                        if (entry?.layerId) assignedUrns.add(urn)
                    }

                    // A CURATED view loads strictly by its placements (∪ this branch's created
                    // roots). An OPEN ('all') view also loads, by type, the types its layers
                    // claim by rule — resolved against the view's ontology (claimedFeedTypes) —
                    // so assignments only PLACE entities into layers, never hide them. An open
                    // view whose layers claim no type loads by placement, exactly as curated.
                    // Gating on the SCOPE — not merely "has any assignment" — is what stops an
                    // open view that happens to carry a few assignments from collapsing to just
                    // those (the entities-vanish bug). Aligns hydration with useLayerAssignment's
                    // deriveEntityScope gate.
                    const feedTypes = claimedFeedTypes(normLayout.layers, schemaEntityTypes)
                    const loadByUrn = feedTypes.length === 0
                        || deriveEntityScope(activeView?.content, normLayout) === 'curated'

                    setHydrationPhase('roots')

                    let allNodes: GraphNode[] = []
                    // Count of branch-created URNs unioned into the assigned set below
                    // (0 outside a draft / with an empty delta) — logging only.
                    let deltaLoadedCount = 0
                    // Every placement loads by URN, in EITHER scope — UNIONED (in a draft) with
                    // the entities this branch created, which have no persisted assignment yet.
                    // Children the branch created are reached through their parents (see
                    // committedCreatedChildUrns); only its new ROOTS load flat. Empty delta /
                    // non-draft ⇒ assigned-only.
                    const createdChildren = committedCreatedChildUrns(activeChangeSet, containmentEdgeTypes)
                    // A page of them: the rest are counted, and listed in the draft's Changes. An
                    // open view's type feeds page them in as well, so only a curated view leaves
                    // the rest undrawn.
                    const createdRootsAll = isDraft
                        ? [...branchCreatedDelta].filter((u) => !createdChildren.has(u) && !assignedUrns.has(u))
                        : []
                    const createdRoots = new Set(createdRootsAll.slice(0, CREATED_ROOTS_LOADED))
                    useCanvasStore.getState().setCreatedRootsNotLoaded(
                        loadByUrn ? createdRootsAll.length - createdRoots.size : 0)
                    // A page of the placements, too: the rest wait for their column's Load more
                    // (a feed per column, seeded below).
                    const pins = pinsPage(normLayout, PINS_LOADED)
                    const pinsNow = new Set(pins.now)
                    const urnArray = closedScopeLoadUrns(pinsNow, createdRoots, isDraft)
                    deltaLoadedCount = urnArray.length - pinsNow.size

                    // Track every node fetch that FAILED (vs legitimately returned
                    // []). A failed batch is tolerated when others succeeded, but
                    // must not silently turn a TOTAL failure into "empty graph"
                    // — that's what rendered a warming provider as "Start building".
                    // Batches run through a small pool (HYDRATION_CONCURRENCY), not
                    // all at once: the backend sheds the tail of an oversized burst
                    // with 429, and a shed batch is a failed batch.
                    const batchErrors: unknown[] = []
                    // Assigned entities inside the batches that failed — what a
                    // partial load is missing, by count, for the pill.
                    let missingEntities = 0
                    // Their URNs: whether those exist is unknown, so they are never reported
                    // as placements that point at nothing.
                    const failedUrns = new Set<string>()
                    const loadNodeBatches = async (queries: NodeQuery[]): Promise<GraphNode[]> => {
                        const settled = await mapWithConcurrency(
                            queries, HYDRATION_CONCURRENCY, q => provider.getNodes(q),
                        )
                        const loaded: GraphNode[] = []
                        settled.forEach((outcome, i) => {
                            if (outcome.status === 'fulfilled') {
                                loaded.push(...outcome.value)
                            } else {
                                batchErrors.push(outcome.reason)
                                missingEntities += queries[i].urns?.length ?? 0
                                for (const urn of queries[i].urns ?? []) failedUrns.add(String(urn))
                            }
                        })
                        return loaded
                    }
                    const totalFailure = () => new HydrationLoadError(worstHydrationFailure(batchErrors))
                    // Where each open-scope type feed stands after its first page —
                    // seeded once the graph is set (setGraph clears feeds).
                    const typeFeedSeeds: Array<[string, TypeFeedState]> = []
                    // This attempt's progress, kept for a retry if it ends partial.
                    let nextCarry: HydrationCarry | null = null

                    const subsetSearch = activeView?.search
                    if (subsetSearch) {
                        // ── A subset view: each layer lists its search's matches ──
                        // Paged by the server from the view's stored search — never by
                        // type, which would list every entity of the layer's types. With
                        // the preview off it lists nothing and says why.
                        const viewFeed = provider.viewFeedPage?.bind(provider)
                        if (atRevision) {
                            useCanvasStore.getState().setSubsetIssue('revision')
                        } else if (!featureEnabled('searchViewsEnabled') || !viewFeed || !activeView?.id) {
                            useCanvasStore.getState().setSubsetIssue(
                                featureEnabled('searchViewsEnabled') ? 'unsupported' : 'off')
                        } else {
                            const viewId = activeView.id
                            const layerIds = normLayout.layers
                                .map(l => l?.id).filter((id): id is string => typeof id === 'string' && !!id)
                            const settled = await mapWithConcurrency(layerIds, HYDRATION_CONCURRENCY, layerId => viewFeed(
                                viewId, { layerId, waitMs: SUBSET_WAIT_MS, ...(refreshSubset ? { refresh: true } : {}) }))
                            if (controller.signal.aborted) return
                            const seen = new Set<string>()
                            settled.forEach((outcome, i) => {
                                if (outcome.status !== 'fulfilled') {
                                    if (isBaseMissing(outcome.reason)) useCanvasStore.getState().setSubsetIssue('base_missing')
                                    else batchErrors.push(outcome.reason)
                                    return
                                }
                                for (const node of outcome.value.nodes) {
                                    if (seen.has(node.urn)) continue
                                    seen.add(node.urn)
                                    allNodes.push(withFeedLayer(node, layerIds[i]))
                                }
                                typeFeedSeeds.push([subsetFeedKey(layerIds[i]), subsetFeedAfter(layerIds[i], outcome.value)])
                            })
                        }
                    } else if (activeView?.membership && provider.viewMembersPage && activeView?.id && !atRevision) {
                        // ── A view made from a query: each layer lists its members ──
                        // Paged by the server from the view's member table, in name
                        // order — a view of a quarter of a million members opens on a
                        // page a layer, never on every URN. What people placed by hand
                        // (Always include) is still in the layout, and loads by URN. Not
                        // behind the preview switch: off, a view keeps the members it last had.
                        const membersPage = provider.viewMembersPage.bind(provider)
                        const viewId = activeView.id
                        const layerIds = normLayout.layers
                            .map(l => l?.id).filter((id): id is string => typeof id === 'string' && !!id)
                        const settled = await mapWithConcurrency(layerIds, HYDRATION_CONCURRENCY,
                            layerId => membersPage(viewId, { layerId }))
                        if (controller.signal.aborted) return
                        const seen = new Set<string>()
                        settled.forEach((outcome, i) => {
                            if (outcome.status !== 'fulfilled') { batchErrors.push(outcome.reason); return }
                            for (const node of outcome.value.nodes) {
                                if (seen.has(node.urn)) continue
                                seen.add(node.urn)
                                allNodes.push(withFeedLayer(node, layerIds[i]))
                            }
                            typeFeedSeeds.push([subsetFeedKey(layerIds[i]),
                                subsetFeedAfter(layerIds[i], outcome.value, 'members')])
                        })
                        const placedByHand = urnArray.filter(u => !seen.has(u))
                        if (placedByHand.length > 0) {
                            const batches: string[][] = []
                            for (let i = 0; i < placedByHand.length; i += 100) batches.push(placedByHand.slice(i, i + 100))
                            const placed = await loadNodeBatches(batches.map(batch => ({ urns: batch, limit: batch.length })))
                            if (controller.signal.aborted) return
                            allNodes = [...allNodes, ...placed]
                        }
                    } else if (loadByUrn) {
                        // ── Assignment-driven loading (by placement) ──
                        // Load the specific entities assigned to layers by URN
                        // (∪ the branch's created roots, see urnArray above).
                        const urnBatches: string[][] = []
                        // A retry of a partial load asks only for what has not answered.
                        const toAsk = carry ? urnArray.filter(u => !carry.answered.has(u)) : urnArray
                        // Batch URNs to avoid overly large queries
                        for (let i = 0; i < toAsk.length; i += 100) {
                            urnBatches.push(toAsk.slice(i, i + 100))
                        }

                        allNodes = [
                            ...(carry?.nodes ?? []),
                            ...await loadNodeBatches(
                                urnBatches.map(batch => ({ urns: batch as any[], limit: batch.length })),
                            ),
                        ]
                        if (controller.signal.aborted) return
                        nextCarry = {
                            key: carryKey,
                            answered: new Set([...(carry?.answered ?? []), ...toAsk.filter(u => !failedUrns.has(u))]),
                            // A copy: the anchored columns' pages are pushed onto allNodes below.
                            nodes: [...allNodes],
                        }

                        // Children are NOT prefetched. Top-level assigned entities
                        // render collapsed; expanding a parent fires the lazy loader
                        // (loadChildren below) for its first CHILDREN_PAGE_SIZE page,
                        // and the LoadMoreItem row pages through the rest on click.
                    } else {
                        // ── Type-based loading (open scope) ──
                        // Each claimed type is its own lossless feed: its first page lands
                        // here and the rest as its column scrolls (loadMoreFeeds).
                        // PER_TYPE_LIMIT is a page size, not a ceiling.
                        const loadTypePages = async (types: string[]): Promise<GraphNode[]> => {
                            const settled = await mapWithConcurrency(
                                types, HYDRATION_CONCURRENCY,
                                et => provider.getNodesPage({ entityTypes: [et], limit: PER_TYPE_LIMIT }),
                            )
                            const out: GraphNode[] = []
                            settled.forEach((outcome, i) => {
                                if (outcome.status !== 'fulfilled') {
                                    batchErrors.push(outcome.reason)
                                    return
                                }
                                out.push(...outcome.value.nodes)
                                typeFeedSeeds.push([types[i], feedAfter([types[i]], outcome.value)])
                            })
                            return out
                        }

                        allNodes = await loadTypePages(feedTypes)
                        if (controller.signal.aborted) return

                        // Explicit placements load by URN in EVERY scope. Type pages
                        // are ordered by name, so an entity placed by hand — or a
                        // column's anchor — can sort far past the first page and would
                        // otherwise never be fetched: its column would come up empty.
                        const loadedUrns = new Set(allNodes.map(n => n.urn))
                        const unplaced = urnArray.filter(u => !loadedUrns.has(u))
                        if (unplaced.length > 0) {
                            const batches: string[][] = []
                            for (let i = 0; i < unplaced.length; i += 100) batches.push(unplaced.slice(i, i + 100))
                            const placed = await loadNodeBatches(
                                batches.map(batch => ({ urns: batch, limit: batch.length })),
                            )
                            if (controller.signal.aborted) return
                            allNodes = [...allNodes, ...placed]
                        }
                    }

                    // Placements the graph was asked for and didn't return: a view brought in
                    // from another environment keeps these, marked not found (the canvas shows
                    // them; see CanvasStatusChips). Either scope asks for every placement by URN
                    // that nothing else brought, so what isn't here now was looked for and absent.
                    // Those still waiting for their column's Load more haven't been looked for.
                    if (activeView?.id) {
                        const returned = new Set(allNodes.map(n => n.urn))
                        useCanvasStore.getState().setPlacementsNotFound({
                            viewId: activeView.id,
                            urns: [...pinsNow].filter(u => !returned.has(u) && !failedUrns.has(u) && !isTempUrn(u)),
                        })
                    }
                    // A subset view's layers are its search's matches: it loads no pins by URN.
                    if (!subsetSearch) {
                        for (const [layerId, urns] of pins.later) {
                            typeFeedSeeds.push([pinsFeedKey(layerId), {
                                entityTypes: [], offset: 0, hasMore: true, total: urns.length, pins: { layerId, urns },
                            }])
                        }
                    }

                    // ── Anchored columns ──────────────────────────────
                    // A column anchored to an entity renders that entity's
                    // CHILDREN as its rows. Curated hydration loads assigned
                    // URNs and deliberately does not prefetch children, so
                    // without this the column comes up empty until someone
                    // expands the anchor — which an anchored column never draws.
                    // Fetched per anchor (not per column) so two columns on the
                    // same entity cost one request.
                    // ONE page per anchor, whatever its size. The column draws
                    // these as its rows and carries its own "Load more" for the
                    // rest, so a 5000-child container costs the same first page
                    // as a 5-child one and the user pulls what they need.
                    const declaredAnchors = new Set(
                        normLayout.layers.map(l => l.anchorUrn).filter((u): u is string => !!u),
                    )
                    const anchorUrns = allNodes
                        .filter(n => declaredAnchors.has(n.urn) && (n.childCount ?? 0) > 0)
                        .map(n => n.urn)
                    // Where each anchor's first page leaves its pager — seeded once
                    // the graph is set (setGraph clears pagers), so the column's
                    // first scroll continues at page 2 instead of re-fetching page 1.
                    const anchorPagers: Array<[string, ChildPageState]> = []
                    // The prefetch's containment edges go into the FIRST graph write:
                    // without them an anchored column can't see its children until
                    // the edge fetch lands, and shows a "load more" row meanwhile.
                    const anchorEdges: GraphEdge[] = []
                    if (anchorUrns.length > 0) {
                        const loaded = new Set(allNodes.map(n => n.urn))
                        const countOf = new Map(allNodes.map(n => [n.urn, n.childCount ?? 0]))
                        const settled = await mapWithConcurrency(
                            anchorUrns, HYDRATION_CONCURRENCY,
                            urn => provider.getChildrenWithEdges(urn, {
                                edgeTypes: containmentEdgeTypes.length > 0 ? containmentEdgeTypes : undefined,
                                limit: CHILDREN_PAGE_SIZE,
                                // Edges among everything loaded are fetched below.
                                includeLineageEdges: false,
                            }),
                        )
                        if (controller.signal.aborted) return
                        settled.forEach((outcome, i) => {
                            if (outcome.status !== 'fulfilled') {
                                // Left to the COLUMN, not the view: with no pager
                                // seeded, its load-more row asks for the first page
                                // again when it comes into view, and says so with a
                                // Retry if that fails too. As a view-level failure
                                // it re-ran every query and replaced the whole graph
                                // on each retry — forever, for a failure that stays.
                                console.warn(
                                    `[useGraphHydration] children of anchored column ${anchorUrns[i]} failed to load — the column retries them`,
                                    outcome.reason,
                                )
                                return
                            }
                            const page = outcome.value
                            for (const child of page.children) {
                                if (loaded.has(child.urn)) continue
                                loaded.add(child.urn)
                                allNodes.push(child)
                            }
                            anchorEdges.push(...page.containmentEdges)
                            if (page.children.length > 0) {
                                anchorPagers.push([anchorUrns[i], pagerAfter(page, 0, 'asc', countOf.get(anchorUrns[i]) ?? 0)])
                            }
                        })
                    }

                    if (allNodes.length === 0) {
                        // Distinguish "failed to load" from "genuinely empty" by the
                        // ONLY reliable signal: did a fetch error? A healthy provider
                        // returns [] with no error for a truly empty view; a
                        // down/warming/overloaded provider throws. If ANY fetch errored
                        // we must surface the failure (overlay + auto-retry) — never a
                        // false "No entities yet / Start building" over data that may
                        // exist. (Assignments/draft-state are NOT part of this decision
                        // — a Published view with no assignments still must not lie
                        // "empty" when the provider is down.)
                        if (batchErrors.length > 0) throw totalFailure()
                        // Empty claimed types are still fed (and exhausted): the
                        // claimed-feed effect must find them answered.
                        useCanvasStore.getState().seedPositions({}, Object.fromEntries(typeFeedSeeds))
                        markReady()   // empty view — terminal, not a stall
                        return
                    }
                    const partial = batchErrors.length > 0
                    if (partial) {
                        // Partial: render what arrived rather than nothing, but
                        // never pretend it is complete — the store records the
                        // gap for the pill, the status stays failed so the retry
                        // loop keeps going, and the first error is logged so the
                        // gap is diagnosable.
                        useCanvasStore.getState().noteNodeFetchFailure(batchErrors.length, missingEntities)
                        console.warn(
                            `[useGraphHydration] ${batchErrors.length} node batch(es) failed after retries — rendering the ${allNodes.length} entities that loaded; retrying for the rest`,
                            batchErrors[0],
                        )
                    }

                    // Show nodes immediately, then fetch edges
                    writeGraph(
                        allNodes.map(n => toCanvasNode(n)),
                        anchorEdges.map(e => toCanvasEdge(e)),
                    )
                    // setGraph clears pagers and feeds; both writes re-seed them —
                    // in ONE store update (56 separate ones were 56 full renders).
                    const seedAnchorPagers = () => {
                        useCanvasStore.getState().seedPositions(
                            Object.fromEntries(anchorPagers), Object.fromEntries(typeFeedSeeds),
                        )
                    }
                    seedAnchorPagers()

                    // Fetch edges between all loaded nodes. Pass the backend
                    // hard maximum so the user's assigned set is never
                    // truncated at the 50k default on large graphs.
                    //
                    // Containment and lineage only, never the stored :AGGREGATED
                    // cells: the rows on screen get their roll-ups from
                    // /edges/aggregated, and a cell here names containers nobody
                    // drew — an anchored column's own anchor among them, which
                    // became a stub on that column's rows. Untyped only while the
                    // view has not declared both kinds, and a cell that arrives
                    // anyway is dropped below.
                    setHydrationPhase('edges')
                    const allUrns = allNodes.map(n => n.urn)
                    const allEdges = await provider.getEdgesBetween(
                        allUrns, betweenEdgeTypes(containmentEdgeTypes, lineageEdgeTypes), 200_000,
                    ).catch((err: unknown) => {
                        // Nodes still render (graceful), but record the
                        // failure so the canvas can say edges are missing.
                        useCanvasStore.getState().noteEdgeFetchFailure(err instanceof Error ? err.message : undefined)
                        return [] as GraphEdge[]
                    })
                    if (controller.signal.aborted) return
                    // /edges/between returns a bare list with no truncated
                    // flag — a result exactly at the request limit almost
                    // certainly hit the server-side cap. (A response header
                    // would be lost on GraphCache hits, so this length
                    // heuristic is the compatible signal.)
                    if (allEdges.length >= 200_000) {
                        useCanvasStore.getState().setEdgesTruncated(true)
                    }

                    // Replace with complete dataset atomically
                    writeGraph(
                        allNodes.map(n => toCanvasNode(n)),
                        allEdges
                            .filter(e => !isAggregatedEdge(e))
                            .map(e => toCanvasEdge(e)),
                    )
                    seedAnchorPagers()

                    console.log(`[useGraphHydration] Reference view: loaded ${allNodes.length} nodes (${assignedUrns.size} assigned, ${deltaLoadedCount} branch-created), ${allEdges.length} edges`)
                    if (partial) {
                        carryRef.current = nextCarry
                        markPartial(worstHydrationFailure(batchErrors), batchErrors)
                        return
                    }
                } else if (isExplorerView) {
                    // ── The new Graph canvas (preview) ──────────────────
                    // The top level alone — every entity nothing contains, of any
                    // type, with its child count — and nothing beneath it: the canvas
                    // opens containers as the reader asks, and pages on from here.
                    setHydrationPhase('roots')
                    const page = containmentEdgeTypes.length > 0
                        ? await provider.getTopLevelNodes({ limit: EXPLORER_TOP_LEVEL_PAGE, includeChildCount: true })
                        // No containment declared: nothing contains anything, so every entity
                        // is top level (the structural read refuses an ontology without it).
                        : await provider.getNodesPage({ entityTypes: schemaEntityTypes.map(et => et.id), limit: EXPLORER_TOP_LEVEL_PAGE })
                            .then(p => ({ nodes: p.nodes, hasMore: p.hasMore, nextCursor: null, totalCount: p.totalCount ?? null }))
                    if (controller.signal.aborted) return
                    writeGraph(page.nodes.map(n => toCanvasNode(n)), [])
                    useExplorerTopLevelFeed.getState().set({
                        viewId: activeView?.id ?? null,
                        cursor: page.nextCursor ?? null,
                        hasMore: page.hasMore && page.nextCursor != null,
                        total: page.totalCount ?? null,
                        loading: false,
                    })
                } else {
                    // ── Hierarchy / Graph view ──────────────────────────
                    // Mirrors old App.tsx behavior: load roots, then first-level
                    // children for each root, then all edges between them.
                    // This ensures HierarchyCanvas has containment edges to
                    // build its tree immediately.
                    const typesToLoad = rootEntityTypes.length > 0
                        ? rootEntityTypes
                        : schemaEntityTypes.map(et => et.id)

                    if (typesToLoad.length === 0) {
                        markReady()   // nothing to load — terminal
                        return
                    }

                    // Step 1: Fetch root nodes — the first page of the ROOTS feed.
                    // A "more" control continues it (loadMoreFeeds); PER_TYPE_LIMIT
                    // is a page size, not a ceiling.
                    setHydrationPhase('roots')
                    const rootPage = await provider.getNodesPage({
                        entityTypes: typesToLoad,
                        limit: PER_TYPE_LIMIT,
                    })
                    const rootNodes = rootPage.nodes
                    if (controller.signal.aborted) return
                    if (rootNodes.length === 0) {
                        markReady()   // empty graph — terminal, not a stall
                        return
                    }

                    // Where the feeds and each root's child pager stand after this
                    // load; setGraph clears both, so every graph write re-seeds them.
                    const feedSeeds: Array<[string, TypeFeedState]> = [
                        ['__roots__', feedAfter(typesToLoad, rootPage)],
                    ]
                    const pagerSeeds: Array<[string, ChildPageState]> = []
                    // ONE store update however many roots and feeds there are.
                    const seedPositions = () => {
                        useCanvasStore.getState().seedPositions(
                            Object.fromEntries(pagerSeeds), Object.fromEntries(feedSeeds),
                        )
                    }

                    // Show roots immediately
                    writeGraph(
                        rootNodes.map(n => toCanvasNode(n, { randomPosition: true })),
                        [],
                    )
                    seedPositions()

                    // Step 2: the first page of each root's children. Bounded: one
                    // request per root fired all at once is a burst the backend sheds
                    // with 429s. Paged: each root's pager continues at page 2 when it
                    // is expanded. Honest: a failed page is COUNTED, never read as "no
                    // children" (expanding that root still loads them).
                    setHydrationPhase('children')
                    const parents = rootNodes.filter(r => (r.childCount ?? 1) > 0)
                    const settledChildren = await mapWithConcurrency(
                        parents, HYDRATION_CONCURRENCY,
                        root => provider.getChildrenWithEdges(root.urn, {
                            edgeTypes: containmentEdgeTypes.length > 0 ? containmentEdgeTypes : undefined,
                            limit: CHILDREN_PAGE_SIZE,
                            // Edges among everything loaded are fetched in step 4.
                            includeLineageEdges: false,
                        }),
                    )
                    if (controller.signal.aborted) return
                    const allChildren: GraphNode[] = []
                    let failedPages = 0
                    settledChildren.forEach((outcome, i) => {
                        if (outcome.status !== 'fulfilled') {
                            failedPages += 1
                            return
                        }
                        const page = outcome.value
                        allChildren.push(...page.children)
                        if (page.children.length > 0) {
                            pagerSeeds.push([parents[i].urn, pagerAfter(page, 0, 'asc', parents[i].childCount ?? 0)])
                        }
                    })
                    if (failedPages > 0) {
                        useCanvasStore.getState().noteNodeFetchFailure(failedPages, 0)
                        console.warn(
                            `[useGraphHydration] first children page failed for ${failedPages} of ${parents.length} roots — expanding them retries`,
                        )
                    }

                    // Step 3: Fetch orphaned nodes of child types (nodes without
                    // a parent in our root set, e.g. dataPlatforms without a domain)
                    // — the first page of the ORPHANS feed.
                    const entityTypeHierarchy = schemaEntityTypes
                    const childTypes = new Set<string>()
                    for (const rootType of typesToLoad) {
                        const et = entityTypeHierarchy.find(e => e.id === rootType)
                        et?.hierarchy?.canContain?.forEach((t: string) => childTypes.add(t))
                    }

                    let orphanNodes: GraphNode[] = []
                    if (childTypes.size > 0) {
                        const orphanTypes = [...childTypes]
                        let childTypeNodes: GraphNode[] = []
                        try {
                            const orphanPage = await provider.getNodesPage({
                                entityTypes: orphanTypes,
                                limit: PER_TYPE_LIMIT,
                            })
                            childTypeNodes = orphanPage.nodes
                            feedSeeds.push(['__orphans__', feedAfter(orphanTypes, orphanPage)])
                        } catch (err) {
                            useCanvasStore.getState().noteNodeFetchFailure(1, 0)
                            console.warn('[useGraphHydration] orphan page failed to load', err)
                        }
                        if (controller.signal.aborted) return

                        // Filter out nodes we already have
                        const knownUrns = new Set([
                            ...rootNodes.map(n => n.urn),
                            ...allChildren.map(n => n.urn),
                        ])
                        orphanNodes = childTypeNodes.filter(n => !knownUrns.has(n.urn))
                    }

                    // Deduplicate all nodes
                    const nodeMap = new Map<string, GraphNode>()
                    for (const n of [...rootNodes, ...allChildren, ...orphanNodes]) {
                        nodeMap.set(n.urn, n)
                    }
                    const uniqueNodes = Array.from(nodeMap.values())

                    // Step 4: Fetch edges between ALL loaded nodes
                    setHydrationPhase('edges')
                    const allUrns = uniqueNodes.map(n => n.urn)
                    const allEdges = await provider.getEdgesBetween(allUrns).catch((err: unknown) => {
                        useCanvasStore.getState().noteEdgeFetchFailure(err instanceof Error ? err.message : undefined)
                        return [] as GraphEdge[]
                    })
                    if (controller.signal.aborted) return
                    if (allEdges.length >= 50_000) {
                        useCanvasStore.getState().setEdgesTruncated(true)
                    }

                    console.log(`[useGraphHydration] Loaded ${uniqueNodes.length} nodes (${rootNodes.length} roots, ${allChildren.length} children, ${orphanNodes.length} orphans), ${allEdges.length} edges`)

                    writeGraph(
                        uniqueNodes.map(n => toCanvasNode(n, { randomPosition: true })),
                        allEdges.map(e => toCanvasEdge(e)),
                    )
                    seedPositions()
                }

                markReady()
            } catch (err) {
                if (!controller.signal.aborted) {
                    // "Warming" = the provider is loading its dataset (restart);
                    // "slow" = a request was too slow / shed / hit a transient
                    // gateway problem — both auto-retried with a friendly
                    // tone. "Session" = a 401 / CSRF 403 the fetch layer
                    // already failed to repair. Only a backend-CONFIRMED
                    // outage (503 PROVIDER_UNAVAILABLE, or no backend at all)
                    // is "unavailable"; a 504, 429, 502, 401 or client
                    // timeout never is — see services/graphRequestFailure.
                    const failure = toHydrationFailure(err)
                    if (failure === 'unavailable') {
                        console.error('[useGraphHydration] Hydration failed — provider unavailable:', err)
                    } else if (failure === 'error') {
                        // A bug, not the provider: logged at error level with
                        // its stack so it is found, and named as such in the
                        // UI so nobody chases the graph service for it.
                        console.error('[useGraphHydration] Hydration failed — code threw during the load (not a provider problem):', err)
                    } else {
                        console.warn(`[useGraphHydration] Hydration deferred (${failure}) — retrying:`, err)
                    }
                    // Single failure terminal: set the authoritative status. The
                    // overlay + auto-retry derive from this; it stays until a retry
                    // SUCCEEDS (markReady), so "Start building" can't flash between
                    // attempts. Phase → complete so the loading ghosts stop.
                    setHydrationStatus(failure)
                    setHydrationError(hydrationMessage(failure, err))
                    setHydrationPhase('complete')
                    setAutoRetryStopped(false)
                }
            }
        }

        hydrate()
        return () => {
            controller.abort()
            // Reset the guard so the next effect run (same initKey, new deps snapshot)
            // can re-start hydration. Without this, a mid-flight abort (e.g. background
            // schema refresh changing rootEntityTypes) leaves initializedKeyRef permanently
            // set to initKey, causing the subsequent run to return early and the canvas
            // to stay empty — most visible on cross-workspace view navigation.
            if (initializedKeyRef.current === initKey) {
                initializedKeyRef.current = null
            }
        }
    // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [enableHydration, provider, providerVersion, activeView?.id, activeView?.layout.type, rootTypesKey, schemaTypesKey, isSchemaReady, committedDeltaKey, retryEpoch, subsetKey, atRevision, graphExplorerOn, boardOptedOut, layoutRead])

    // Explicit, user-triggered retry (the overlay's "Retry" button, or when a
    // background tab is brought back to the foreground). Re-arms a fresh round
    // of auto-retries. Kept stable so the overlay button identity doesn't churn.
    const retryHydration = useCallback(() => {
        forceReprobe()                     // close the breaker so this actually hits the network
        retryCountRef.current = 0
        setAutoRetryStopped(false)
        initializedKeyRef.current = null
        setRetryEpoch(e => e + 1)
    }, [forceReprobe])

    // The edge banner's Retry. The banner reports a failed EDGE read, so this
    // asks /edges/between once, over what is loaded, with the hydration's
    // typed request: not a re-run of the view, which re-fetched every node
    // batch and anchored page as well.
    const retryEdges = useCallback(async () => {
        const store = useCanvasStore.getState()
        const urns = store.nodes.map(n => n.id).filter(id => !id.startsWith('logical:'))
        store.clearEdgeFetchFailures()
        if (urns.length < 2) return
        try {
            const edges = await provider.getEdgesBetween(
                urns, betweenEdgeTypes(containmentEdgeTypes, lineageEdgeTypes), 200_000,
            )
            useCanvasStore.getState().addGraph([], edges.filter(e => !isAggregatedEdge(e)).map(e => toCanvasEdge(e)))
            if (edges.length >= 200_000) useCanvasStore.getState().setEdgesTruncated(true)
        } catch (err) {
            useCanvasStore.getState().noteEdgeFetchFailure(err instanceof Error ? err.message : undefined)
        }
    }, [provider, containmentEdgeTypes, lineageEdgeTypes])

    // Auto-retry while the provider is warming/slow/unavailable — but SCALE-SAFELY:
    //  • a configurable, deliberately-unhurried interval (POLLING_INTERVALS.
    //    providerRetry, default 10s), NOT a tight 2-3s loop that would multiply
    //    load across every affected user with no faster recovery;
    //  • JITTERED, so 100s of users hitting the same outage don't retry in
    //    lockstep (thundering herd);
    //  • NEVER stops. 'warming' means the backend answered 503 + Retry-After
    //    ("I exist, I'm loading the dataset") — a pod rotation + AOF replay
    //    legitimately takes minutes, so warming polls stay on the fast
    //    cadence indefinitely. 'unavailable' (hard down) and 'slow' (a heavy
    //    view timing out, a shed burst) get PROVIDER_RETRY_MAX_ATTEMPTS fast
    //    attempts, then degrade to the slow background cadence
    //    (providerRetrySlow, default 60s) — a completed node rotation must
    //    self-heal without a user click or page reload, and a persistently
    //    slow view must not re-run its heavy query every 10s forever;
    //  • except a PARTIAL load: the canvas has data and a pill with Retry, so
    //    after its fast attempts it stops (markPartial sets autoRetryStopped).
    //    Tab focus, a health recovery and Retry start it again;
    //  • PAUSED entirely while the tab is hidden (no background-tab hammering).
    // A retry NEVER clears the status/overlay — only a SUCCESSFUL load
    // (markReady) flips to 'ready', so the overlay can't blink to "Start
    // building" between attempts. retryEpoch is a dep so this re-evaluates after
    // each attempt and schedules the next while still failed.
    useEffect(() => {
        if (!enableHydration) return
        if (!isHydrationFailure(hydrationStatus)) {
            retryCountRef.current = 0
            return
        }
        if (autoRetryStopped) return
        if (typeof document !== 'undefined' && document.hidden) return
        const exhausted = hydrationStatus !== 'warming'
            && retryCountRef.current >= PROVIDER_RETRY_MAX_ATTEMPTS
        const attempt = retryCountRef.current + 1
        const delay = withJitter(exhausted
            ? POLLING_INTERVALS.providerRetrySlow
            : POLLING_INTERVALS.providerRetry)
        const t = setTimeout(() => {
            forceReprobe()                     // close the breaker so the retry actually probes
            retryCountRef.current = attempt
            initializedKeyRef.current = null   // re-arm the hydration effect
            setRetryEpoch(e => e + 1)          // re-run; status/overlay stay until success
        }, delay)
        return () => clearTimeout(t)
    }, [enableHydration, hydrationStatus, retryEpoch, forceReprobe, autoRetryStopped])

    // Resume retrying the moment a hidden tab returns to the foreground (the
    // auto-retry above pauses while hidden), so a user coming back to a warming
    // canvas gets an immediate attempt instead of waiting out the interval.
    useEffect(() => {
        if (!enableHydration || typeof document === 'undefined') return
        const onVisible = () => {
            if (document.hidden) return
            if (isHydrationFailure(useCanvasStore.getState().hydrationStatus)) retryHydration()
        }
        document.addEventListener('visibilitychange', onVisible)
        return () => document.removeEventListener('visibilitychange', onVisible)
    }, [enableHydration, retryHydration])

    // Re-hydrate the moment the provider-health store flips unhealthy→healthy
    // for THIS provider scope. That store learns of recovery independently of
    // this hook's retry loop (the 60s /health/providers poll, plus sub-second
    // via the X-Provider-Health header on any successful request), so a
    // completed node rotation re-hydrates the canvas immediately instead of
    // riding out the slow retry cadence. Complementary to the loop above:
    // the loop is the floor when no health signal arrives at all.
    useEffect(() => {
        if (!enableHydration || !providerWsId || !providerDsId) return
        const key = `${providerWsId}:${providerDsId}`
        let prev = useProviderHealthStore.getState().providers.get(key)?.status
        return useProviderHealthStore.subscribe((state) => {
            const curr = state.providers.get(key)?.status
            const was = prev
            prev = curr
            if (was === 'unhealthy' && curr === 'healthy') {
                if (isHydrationFailure(useCanvasStore.getState().hydrationStatus)) retryHydration()
            }
        })
    }, [enableHydration, providerWsId, providerDsId, retryHydration])

    // ─── Root loading (paged) ───────────────────────────────────────────

    // One page of top-level entities at `offset`. Shared by the initial
    // hydration (offset 0) and loadMoreRoots. Runs through the bounded
    // queue (key 'ROOT' — duplicate submissions collapse to the in-flight
    // promise) so it shares the concurrency budget with child loads.
    const submitRootPage = useCallback((offset: number) => {
        const typesToLoad = rootEntityTypes
        if (typesToLoad.length === 0) return
        return queueRef.current.submit('ROOT', async (signal) => {
            setLoadingNodes(prev => new Set(prev).add('ROOT'))
            try {
                // What is already painted. The edges leg has always covered
                // new ∪ existing, whichever path fetches it.
                const existingUrns = useCanvasStore.getState().nodes.map(n => n.id)

                let roots: GraphNode[] | null = null
                let backendEdges: GraphEdge[] | null = null

                // One request for the page, its edges and its aggregated
                // lineage — see USE_CANVAS_BOOTSTRAP. Any failure falls
                // through to the three calls below rather than surfacing:
                // the batched endpoint is an optimisation, never a new way
                // for a canvas to fail to open.
                if (USE_CANVAS_BOOTSTRAP && provider.canvasBootstrap) {
                    try {
                        const batched = await provider.canvasBootstrap({
                            rootQuery: {
                                entityTypes: typesToLoad as string[],
                                limit: ROOT_PAGE_SIZE,
                                offset,
                            },
                            visibleUrns: existingUrns,
                        })
                        if (signal.aborted) return
                        roots = batched.roots.nodes
                        backendEdges = batched.edges
                    } catch (err) {
                        console.warn(
                            '[useGraphHydration] canvas/bootstrap failed; '
                            + 'falling back to the per-purpose calls', err,
                        )
                    }
                    if (signal.aborted) return
                }

                if (roots === null) {
                    roots = await provider.getNodes({
                        entityTypes: typesToLoad as any[],
                        limit: ROOT_PAGE_SIZE,
                        offset,
                    })
                }
                if (signal.aborted) return

                // Full page ⇒ more likely exist beyond it (same heuristic
                // as the edge-truncation banners); short page ⇒ exhausted.
                rootsLoadedRef.current = offset + roots.length
                setRootsLoaded(rootsLoadedRef.current)
                setRootsHaveMore(roots.length >= ROOT_PAGE_SIZE)

                if (roots.length > 0) {
                    const nodesToAdd = roots.map(root => toCanvasNode(root))

                    if (backendEdges === null) {
                        const allUrns = [...new Set([...roots.map(r => r.urn), ...existingUrns])]
                        backendEdges = await provider.getEdgesBetween(allUrns).catch((err: unknown) => {
                            useCanvasStore.getState().noteEdgeFetchFailure(err instanceof Error ? err.message : undefined)
                            return [] as GraphEdge[]
                        })
                    }
                    if (signal.aborted) return

                    useCanvasStore.getState().addGraph(nodesToAdd, backendEdges.map(e => toCanvasEdge(e)))
                }
            } catch (err) {
                console.error('[useGraphHydration] Failed to load roots page', err)
            } finally {
                setLoadingNodes(prev => {
                    const next = new Set(prev)
                    next.delete('ROOT')
                    return next
                })
            }
        })
    }, [provider, rootEntityTypes])

    /** Load the next ROOT_PAGE_SIZE top-level entities (status chip). */
    const loadMoreRoots = useCallback(() => {
        if (loadingNodes.has('ROOT')) return
        return submitRootPage(rootsLoadedRef.current)
    }, [loadingNodes, submitRootPage])

    /**
     * The next page of each feed in `feedKeys` that has more — what a column
     * asks for as its end nears, or a Hierarchy/Graph "more" control. One
     * queued task per feed (key `TYPE:<feedKey>`, so a repeat while in flight
     * collapses onto it).
     *
     * Edges cost what the PAGE costs, never what is loaded: the page's incoming
     * containment (≤ one parent per row — what places a row under its parent),
     * lineage touching the page, and containment to already-loaded ORPHANS of a
     * type this page's type can contain (a child type paged before its
     * parent's). An edge is kept only once both ends are loaded.
     */
    const loadMoreFeeds = useCallback(async (feedKeys: string[]) => {
        /** A page's edges: its incoming containment, lineage touching it, and containment
         *  to loaded orphans of a type ``entityTypes`` can contain — each kept once both
         *  ends are loaded. Null: a new graph was set meanwhile. */
        const edgesForPage = async (
            pageUrns: string[], entityTypes: string[], stale: () => boolean,
        ): Promise<GraphEdge[] | null> => {
            const before = useCanvasStore.getState()
            const childTypes = new Set(entityTypes.flatMap(t =>
                schemaEntityTypes.find(e => e.id === t)?.hierarchy?.canContain ?? []))
            let orphans: string[] = []
            if (childTypes.size > 0 && containmentEdgeTypes.length > 0) {
                const parented = new Set<string>()
                for (const e of before.edges) {
                    if (isContainmentEdgeType(normalizeEdgeType(e), containmentEdgeTypes)) parented.add(e.target)
                }
                orphans = before.nodes
                    .filter(n => childTypes.has(n.data.type) && !parented.has(n.id))
                    .map(n => n.id)
            }
            const noteFailure = (err: unknown): GraphEdge[] => {
                useCanvasStore.getState().noteEdgeFetchFailure(err instanceof Error ? err.message : undefined)
                return []
            }
            // Lineage out of and into the page as two ANCHORED reads: the
            // one-query `anyUrns` form has no index-friendly shape and scans
            // every lineage edge of the graph for each page. Flows only,
            // never the stored :AGGREGATED cells, as /edges/between.
            const none = Promise.resolve([] as GraphEdge[])
            const lineage = lineageOnly(lineageEdgeTypes)
            const [incoming, lineageOut, lineageIn, adopted] = pageUrns.length === 0 ? [[], [], [], []] : await Promise.all([
                containmentEdgeTypes.length > 0
                    ? provider.getEdges({ targetUrns: pageUrns, edgeTypes: containmentEdgeTypes, limit: pageUrns.length * 4 + 100 }).catch(noteFailure)
                    : none,
                lineage.length > 0
                    ? provider.getEdges({ sourceUrns: pageUrns, edgeTypes: lineage, limit: 200_000 }).catch(noteFailure)
                    : none,
                lineage.length > 0
                    ? provider.getEdges({ targetUrns: pageUrns, edgeTypes: lineage, limit: 200_000 }).catch(noteFailure)
                    : none,
                orphans.length > 0
                    ? provider.getEdgesBetween([...pageUrns, ...orphans], containmentEdgeTypes).catch(noteFailure)
                    : none,
            ])
            if (stale()) return null
            const held = useCanvasStore.getState()._nodeIndex
            const onPage = new Set(pageUrns)
            const isLoaded = (u: string) => held.has(u) || onPage.has(u)
            return [...incoming, ...lineageOut, ...lineageIn, ...adopted]
                .filter(e => !isAggregatedEdge(e) && isLoaded(e.sourceUrn) && isLoaded(e.targetUrn))
        }
        const feeds = useCanvasStore.getState().typeFeeds
        const due = [...new Set(feedKeys)].filter(k => feeds[k]?.hasMore)
        await Promise.all(due.map(feedKey => {
            const key = `TYPE:${feedKey}`
            return queueRef.current.submit(key, async (signal) => {
                const feed = useCanvasStore.getState().typeFeeds[feedKey]
                if (!feed?.hasMore) return
                setFailedNodes(prev => { const next = new Set(prev); next.delete(key); return next })
                setLoadingNodes(prev => new Set(prev).add(key))
                const generation = useCanvasStore.getState().graphGeneration
                // A new graph was set while the page was in flight: it belongs to the old one.
                const stale = () => signal.aborted || useCanvasStore.getState().graphGeneration !== generation
                try {
                    if (feed.pins) {
                        // A column's pins that didn't load with the view: the next PINS_LOADED of
                        // them, by URN — less any held already (a type page, a reveal brought it).
                        const { urns } = feed.pins
                        const end = Math.min(urns.length, feed.offset + PINS_LOADED)
                        const heldBefore = useCanvasStore.getState()._nodeIndex
                        const ask = urns.slice(feed.offset, end).filter(u => !heldBefore.has(u))
                        const batches: string[][] = []
                        for (let i = 0; i < ask.length; i += 100) batches.push(ask.slice(i, i + 100))
                        const settled = await mapWithConcurrency(batches, HYDRATION_CONCURRENCY,
                            batch => provider.getNodes({ urns: batch, limit: batch.length }))
                        if (stale()) return
                        const page = settled.flatMap(o => (o.status === 'fulfilled' ? o.value : []))
                        const pageUrns = page.map(n => n.urn)
                        const edges = await edgesForPage(pageUrns, [], stale)
                        if (edges === null) return
                        const store = useCanvasStore.getState()
                        const seen = new Set<string>()
                        const fresh = page.filter(n => !store._nodeIndex.has(n.urn) && !seen.has(n.urn) && !!seen.add(n.urn))
                        const nodes = fresh.map(n => toCanvasNode(n))
                        const pageEdges = edges.map(e => toCanvasEdge(e))
                        const failed = settled.find((o): o is PromiseRejectedResult => o.status === 'rejected')
                        if (failed || (store.typeFeeds[feedKey]?.offset ?? feed.offset) !== feed.offset) {
                            // What answered lands; the position stands — a Retry asks again for
                            // what didn't (or another instance of this hook moved it on meanwhile).
                            store.addGraph(nodes, pageEdges)
                            if (failed) throw failed.reason
                            return
                        }
                        store.addFeedPage(feedKey, { ...feed, offset: end, hasMore: end < urns.length }, nodes, pageEdges)
                        // Asked for and not returned: placements that point at nothing.
                        const returned = new Set(pageUrns)
                        const gone = ask.filter(u => !returned.has(u) && !isTempUrn(u))
                        const viewId = activeViewIdRef.current
                        if (gone.length > 0 && viewId) {
                            const before = useCanvasStore.getState().placementsNotFound
                            useCanvasStore.getState().setPlacementsNotFound({
                                viewId, urns: [...(before?.viewId === viewId ? before.urns : []), ...gone],
                            })
                        }
                        return
                    }
                    if (feed.search) {
                        // A subset view's layer: its next page of matches, or more of a
                        // scan still running — the server's search, never a type's page.
                        // A view made from a query: its next page of members.
                        const viewFeed = provider.viewFeedPage?.bind(provider)
                        const membersPage = provider.viewMembersPage?.bind(provider)
                        const viewId = activeViewIdRef.current
                        const s = feed.search
                        if (!viewId || !(s.source === 'members' ? membersPage : viewFeed)) return
                        const result = s.source === 'members'
                            ? await membersPage!(viewId, { layerId: s.layerId, ...(s.cursor ? { cursor: s.cursor } : {}) })
                            : await viewFeed!(viewId, s.status === 'running' && s.sessionId
                                ? { layerId: s.layerId, sessionId: s.sessionId, waitMs: SUBSET_WAIT_MS }
                                : { layerId: s.layerId, ...(s.cursor ? { cursor: s.cursor } : {}), waitMs: SUBSET_WAIT_MS })
                        if (stale()) return
                        const pageUrns = result.nodes.map(n => n.urn)
                        const edges = await edgesForPage(pageUrns, [], stale)
                        if (edges === null) return
                        const held = useCanvasStore.getState()._nodeIndex
                        const fresh = result.nodes.filter((n, i) => !held.has(n.urn) && pageUrns.indexOf(n.urn) === i)
                        const store = useCanvasStore.getState()
                        const now = store.typeFeeds[feedKey]?.search
                        if (now && (now.delivered !== s.delivered || now.sessionId !== s.sessionId)) {
                            // Another instance moved this layer on meanwhile: the rows land, its position stands.
                            store.addGraph(fresh.map(n => toCanvasNode(withFeedLayer(n, s.layerId))),
                                edges.map(e => toCanvasEdge(e)))
                            return
                        }
                        store.addFeedPage(feedKey, subsetFeedAfter(s.layerId, result, s.source),
                            fresh.map(n => toCanvasNode(withFeedLayer(n, s.layerId))), edges.map(e => toCanvasEdge(e)))
                        return
                    }
                    // One ask makes progress or proves there is none: a page whose
                    // rows are all held already would otherwise look like a click
                    // that did nothing. Bounded, as a feed can be long.
                    let readAt = feed.offset
                    let total = feed.total
                    for (let walk = 0; walk < FEED_WALK_MAX_PAGES; walk++) {
                        const result = await provider.getNodesPage({
                            entityTypes: feed.entityTypes,
                            limit: PER_TYPE_LIMIT,
                            offset: readAt,
                        })
                        if (stale()) return
                        const page = result.nodes
                        const pageUrns = page.map(n => n.urn)
                        const edges = await edgesForPage(pageUrns, feed.entityTypes, stale)
                        if (edges === null) return
                        const held = useCanvasStore.getState()._nodeIndex
                        const fresh = page.filter((n, i) => !held.has(n.urn) && pageUrns.indexOf(n.urn) === i)
                        // ONE store update: nodes, edges and the feed's position —
                        // unless another instance of this hook moved the feed on
                        // meanwhile: then the rows land and its position stands.
                        const next = feedAfter(feed.entityTypes, result, readAt, total)
                        total = next.total
                        const store = useCanvasStore.getState()
                        if ((store.typeFeeds[feedKey]?.offset ?? readAt) !== readAt) {
                            store.addGraph(fresh.map(n => toCanvasNode(n)), edges.map(e => toCanvasEdge(e)))
                            break
                        }
                        store.addFeedPage(feedKey, next, fresh.map(n => toCanvasNode(n)), edges.map(e => toCanvasEdge(e)))
                        if (fresh.length > 0 || !next.hasMore) break
                        readAt = next.offset
                    }
                } catch (err) {
                    console.error(`[useGraphHydration] Failed to load more of feed ${feedKey}`, err)
                    setFailedNodes(prev => new Set(prev).add(key))
                    if (feed.search && isRetryableGraphFailure(err)) {
                        // Shed or busy past its retries: a followed layer is asked again
                        // after the server's Retry-After, not left at "so far" until
                        // someone clicks Retry.
                        setTimeout(() => setFailedNodes(prev => {
                            const next = new Set(prev); next.delete(key); return next
                        }), retryDelayMs(err, MAX_READ_RETRIES))
                    }
                } finally {
                    setLoadingNodes(prev => { const next = new Set(prev); next.delete(key); return next })
                }
            })
        }))
    }, [provider, containmentEdgeTypes, lineageEdgeTypes, schemaEntityTypes])

    // A type a rule edit claims on a loaded open view gets a feed of its own, at
    // its start: the column's feed row then pages it in through the column's own
    // instance (its loading / Retry state, its queue) rather than a re-run of the
    // whole view. Only the hydrating instance seeds.
    useEffect(() => {
        if (!enableHydration || hydrationStatus !== 'ready' || !claimedTypesKey) return
        if (readyKeyRef.current !== `${providerVersion}:${activeView?.id ?? 'default'}:reference`) return
        const feeds = useCanvasStore.getState().typeFeeds
        const unfed = claimedTypesKey.split('|').filter(t => !feeds[t])
        if (unfed.length === 0) return
        useCanvasStore.getState().seedPositions({}, Object.fromEntries(
            unfed.map(t => [t, { entityTypes: [t], offset: 0, hasMore: true }])))
    }, [enableHydration, hydrationStatus, claimedTypesKey, providerVersion, activeView?.id])

    // A subset view's layer whose scan is still running is followed to the end — its
    // count reads "so far" until then. Paced by the server while the scan moves on:
    // each ask waits on it up to SUBSET_WAIT_MS. A round that moves nothing on waits
    // before the next (SUBSET_FOLLOW_MIN_MS, doubling), and a tab out of sight asks
    // nothing until it is seen again. Only the hydrating instance follows; a layer
    // whose last ask failed waits for its Retry.
    const runningSubsetKeys = useCanvasStore(s => Object.entries(s.typeFeeds)
        .filter(([, f]) => f.search?.status === 'running' && !!f.search.sessionId)
        .map(([k]) => k).sort().join('|'))
    const [subsetRound, setSubsetRound] = useState(0)
    const followIdleRef = useRef(0)
    useEffect(() => {
        if (!runningSubsetKeys) followIdleRef.current = 0
        if (!enableHydration || hydrationStatus !== 'ready' || !runningSubsetKeys) return
        const keys = runningSubsetKeys.split('|').filter(k => !failedNodes.has(`TYPE:${k}`))
        if (!keys.length) return
        let cancelled = false
        let timer: ReturnType<typeof setTimeout> | undefined
        let onShow: (() => void) | undefined
        // Where the followed layers stand: a round that leaves it unchanged moved nothing on.
        const standing = () => keys.map(k => {
            const f = useCanvasStore.getState().typeFeeds[k]
            return `${f?.search?.delivered ?? 0}/${f?.total ?? ''}/${f?.search?.status ?? ''}`
        }).join('|')
        const ask = () => {
            if (cancelled) return
            if (document.visibilityState === 'hidden') {
                onShow = () => {
                    if (document.visibilityState !== 'visible') return
                    document.removeEventListener('visibilitychange', onShow!)
                    onShow = undefined
                    ask()
                }
                document.addEventListener('visibilitychange', onShow)
                return
            }
            const before = standing()
            // Each round ends when its asks answer; the next starts from there.
            void loadMoreFeeds(keys).then(() => {
                if (cancelled) return
                followIdleRef.current = standing() === before ? followIdleRef.current + 1 : 0
                setSubsetRound(r => r + 1)
            })
        }
        const idle = followIdleRef.current
        if (idle === 0) ask()
        else timer = setTimeout(ask, withJitter(Math.min(SUBSET_FOLLOW_MAX_MS, SUBSET_FOLLOW_MIN_MS * 2 ** (idle - 1))))
        return () => {
            cancelled = true
            if (timer) clearTimeout(timer)
            if (onShow) document.removeEventListener('visibilitychange', onShow)
        }
    }, [enableHydration, hydrationStatus, runningSubsetKeys, failedNodes, loadMoreFeeds, subsetRound])

    // ─── loadChildren ───────────────────────────────────────────────────

    const loadChildren = useCallback(async (parentId: string, options?: LoadChildrenOptions) => {
        // ── Handle root loading (empty parentId) ────────────────────
        if (!parentId) {
            if (loadingNodes.has('ROOT')) return
            if (!isSchemaReady) return
            if (rootEntityTypes.length === 0) return

            const key = `all:${rootEntityTypes.join(',')}`
            if (rootsAttemptedForRef.current === key) return
            rootsAttemptedForRef.current = key
            rootsLoadedRef.current = 0
            setRootsLoaded(0)
            setRootsHaveMore(false)

            await submitRootPage(0)
            return
        }

        // ── Handle child loading (specific parentId) ────────────────
        // Note: BoundedQueue collapses duplicate keys to the in-flight
        // promise, so a redundant click while loading is a no-op without
        // the explicit guard below. The guard remains as a fast-path.
        if (loadingNodes.has(parentId)) return
        // A batch is reading this parent's page: that read is this one.
        const batched = batchedRef.current.get(parentId)
        if (batched) {
            await batched.done
            return
        }
        const direction = options?.sortDirection ?? 'asc'
        const resumeFor = () => childPagerAt(parentId, direction, containmentEdgeTypes)
        // Fast exit before queueing; the task asks again when it actually runs.
        if (!resumeFor()) return

        let summary: ChildLoadSummary | undefined
        await queueRef.current.submit(parentId, async (signal) => {
            // Read the graph generation BEFORE the position: a load that waited in
            // the queue while the graph was replaced must page the NEW graph from
            // the new graph's position — never carry the old one in.
            const generation = useCanvasStore.getState().graphGeneration
            const start = resumeFor()
            if (!start) return
            const { parentNode, childCount } = start
            setFailedNodes(prev => { if (!prev.has(parentId)) return prev; const next = new Set(prev); next.delete(parentId); return next })
            markLoading([parentId])
            const stale = () => signal.aborted || useCanvasStore.getState().graphGeneration !== generation
            /** Land a page (nodes, edges, position) with those landing beside it,
             *  as ONE store update (see the landing buffer). */
            const commit = (pos: ChildPageState, nodesToAdd: LineageNode[], edgesToAdd: LineageEdge[]) => {
                landingRef.current.pages.push({ parentId, page: pos, nodes: nodesToAdd, edges: edgesToAdd, generation, signal })
                scheduleLanding()
            }
            let pos = start.at
            // A position reached by pages that brought nothing new is committed ONCE,
            // not per page: every store update re-renders the whole canvas.
            let uncommitted = false
            try {
                const urn = (parentNode.data.urn as string) || parentId
                const fetchTypes = containmentEdgeTypes.length > 0 ? containmentEdgeTypes : undefined
                let added = 0

                // One call makes progress or proves there is none. A page whose
                // rows are already held (search reveals, a restart from the top)
                // brings nothing new; stopping there would leave the "load more"
                // row where it was — a silent stall. Bounded by the pages this
                // parent can have; with its count unknown there is no such bound,
                // so it walks as far as a feed does (a server that ignores the
                // offset would otherwise be asked for the same page forever). The
                // ground covered is kept, so the next ask carries on from there.
                const maxPages = Number.isFinite(childCount)
                    ? Math.ceil(childCount / CHILDREN_PAGE_SIZE) + 2
                    : FEED_WALK_MAX_PAGES
                for (let page = 0; page < maxPages; page++) {
                    const offset = pos.offset
                    // Single round-trip: children + containment edges + lineage edges
                    const result = await provider.getChildrenWithEdges(urn, {
                        edgeTypes: fetchTypes,
                        lineageEdgeTypes: pageEdgeTypes,
                        limit: CHILDREN_PAGE_SIZE,
                        // By POSITION, the next one taken from the server: works on
                        // every provider and every naming scheme (no name-based
                        // cursor that a missing displayName or a draft breaks).
                        offset,
                        includeLineageEdges: true,
                        // Cross-page sibling lineage arrives WITH each page — cost
                        // proportional to the page, where the old supplement
                        // re-sent every loaded sibling (quadratic per parent).
                        lineageScope: 'siblings',
                        sortDirection: options?.sortDirection,
                    })

                    // User collapsed mid-load, or a new graph was set while this
                    // page was in flight: the page belongs to the OLD graph. Landing
                    // it would adopt a position the new graph never earned.
                    if (stale()) return

                    const { nodesToAdd, edgesToAdd, progressed, reDelivered } = pageRows(parentId, urn, result)
                    pos = pagerAfter(result, offset, direction, childCount, pos.lastUrn)
                    if (progressed || !pos.hasMore) {
                        commit(pos, nodesToAdd, edgesToAdd)
                        uncommitted = false
                    } else {
                        uncommitted = true
                    }
                    added += nodesToAdd.length
                    // (Its rows' lineage to the rest of the canvas is read once
                    // they land: see primeSettled.)

                    clearViaReveal(reDelivered)

                    // The facts about this page, for whoever asked for it. Set
                    // only on a page that actually completed — an aborted or
                    // failed load has nothing true to say.
                    summary = {
                        // `|| urn`, not `?? ''`: a container whose backend
                        // displayName is "" would otherwise be announced as
                        // " · 5 datasets" — a message with no subject.
                        parentLabel: String(parentNode.data.label || urn),
                        parentType: parentNode.data.type as string | undefined,
                        arrived: result.children.length,
                        offset,
                        total: childCount,
                        childTypes: [...new Set(result.children.map(c => c.entityType).filter(Boolean))],
                    }
                    if (nodesToAdd.length > 0 || !pos.hasMore) break
                }

                if (added > 0) console.log(`[useGraphHydration] Loaded ${added} children for ${parentId}`)
            } catch (err) {
                console.error(`[useGraphHydration] Failed to load children for ${parentId}`, err)
                setFailedNodes(prev => new Set(prev).add(parentId))
            } finally {
                // Keep the ground covered, so the next ask resumes past it.
                if (uncommitted && !stale()) commit(pos, [], [])
                // No longer loading once the page is in the store, not before.
                landingRef.current.loading.set(parentId, false)
                scheduleLanding()
            }
        })
        // Nothing else on its way: land now, not at the end of the window.
        // Otherwise this load's page (or the one it joined) is in the store
        // once the landing holding it commits.
        if (queueRef.current.size() === 0) flushLandings()
        else if (landingRef.current.loading.get(parentId) === false) {
            await new Promise<void>(resolve => landingRef.current.waiters.push(resolve))
        }
        // Undefined when the queue collapsed this call onto an in-flight one
        // with the same key (the task never ran), and when the load aborted
        // or failed — in every one of those cases there is nothing to report.
        return summary
    }, [provider, containmentEdgeTypes, pageEdgeTypes, rootEntityTypes, schemaEntityTypes, isSchemaReady, loadingNodes, submitRootPage, markLoading, scheduleLanding, flushLandings])

    // ─── loadChildrenBatch ──────────────────────────────────────────────

    /**
     * The next page of many parents at once (`getChildrenBatch`), up to
     * CHILDREN_BATCH_MAX to a request: one queue slot, one request and one
     * landing for each, where `loadChildren` takes a slot, a request and a
     * render per parent — what opening a level of a hundred small containers
     * cost. A parent already loading, or with nothing to fetch, is left alone.
     * A parent whose page brought nothing new walks on by itself
     * (`loadChildren`), as every parent does when the provider has no batch
     * or the server has no batch route.
     */
    const loadChildrenBatch = useCallback(async (parentIds: readonly string[], options?: LoadChildrenOptions) => {
        const direction = options?.sortDirection ?? 'asc'
        const ids = [...new Set(parentIds)].filter(id => id && !loadingNodes.has(id) && !batchedRef.current.has(id)
            && childPagerAt(id, direction, containmentEdgeTypes))
        if (ids.length === 0) return
        if (!provider.getChildrenBatch) {
            await Promise.all(ids.map(id => loadChildren(id, options)))
            return
        }
        const alone: string[] = []
        const groups: string[][] = []
        for (let i = 0; i < ids.length; i += CHILDREN_BATCH_MAX) groups.push(ids.slice(i, i + CHILDREN_BATCH_MAX))
        await Promise.all(groups.map(async (group) => {
            const key = `batch:${++batchSeqRef.current}`
            const stops = new Map(group.map(id => [id, new AbortController()]))
            let release!: () => void
            const done = new Promise<void>(resolve => { release = resolve })
            for (const id of group) batchedRef.current.set(id, { stop: stops.get(id)!, key, done })
            try {
                await queueRef.current.submit(key, async (signal) => {
                    const generation = useCanvasStore.getState().graphGeneration
                    const asks = group.flatMap(id => {
                        if (stops.get(id)!.signal.aborted) return []
                        const start = childPagerAt(id, direction, containmentEdgeTypes)
                        return start ? [{ id, urn: (start.parentNode.data.urn as string) || id, ...start }] : []
                    })
                    if (asks.length === 0) return
                    const asked = asks.map(a => a.id)
                    setFailedNodes(prev => asked.some(id => prev.has(id)) ? new Set([...prev].filter(id => !asked.includes(id))) : prev)
                    markLoading(asked)
                    try {
                        const pages = await provider.getChildrenBatch!(asks.map(a => ({ urn: a.urn, offset: a.at.offset })), {
                            edgeTypes: containmentEdgeTypes.length > 0 ? containmentEdgeTypes : undefined,
                            lineageEdgeTypes: pageEdgeTypes,
                            limit: CHILDREN_PAGE_SIZE,
                            includeLineageEdges: true,
                            lineageScope: 'siblings',
                            sortDirection: options?.sortDirection,
                        })
                        if (pages === null) {
                            alone.push(...asked)
                            return
                        }
                        if (signal.aborted || useCanvasStore.getState().graphGeneration !== generation) return
                        for (const a of asks) {
                            const stop = stops.get(a.id)!.signal
                            if (stop.aborted) continue
                            // An unknown parent has an empty page.
                            const result = pages[a.urn] ?? { children: [], containmentEdges: [], lineageEdges: [], totalChildren: 0, hasMore: false }
                            const { nodesToAdd, edgesToAdd, reDelivered } = pageRows(a.id, a.urn, result)
                            const pos = pagerAfter(result, a.at.offset, direction, a.childCount, a.at.lastUrn)
                            landingRef.current.pages.push({ parentId: a.id, page: pos, nodes: nodesToAdd, edges: edgesToAdd, generation, signal: stop })
                            clearViaReveal(reDelivered)
                            if (nodesToAdd.length === 0 && pos.hasMore) alone.push(a.id)
                        }
                    } catch (err) {
                        console.error(`[useGraphHydration] Failed to load children for ${asked.length} parents`, err)
                        setFailedNodes(prev => new Set([...prev, ...asked]))
                    } finally {
                        for (const id of asked) landingRef.current.loading.set(id, false)
                        scheduleLanding()
                    }
                })
                if (queueRef.current.size() === 0) flushLandings()
                else if (group.some(id => landingRef.current.loading.get(id) === false)) {
                    await new Promise<void>(resolve => landingRef.current.waiters.push(resolve))
                }
            } finally {
                for (const id of group) if (batchedRef.current.get(id)?.key === key) batchedRef.current.delete(id)
                release()
            }
        }))
        await Promise.all(alone.map(id => loadChildren(id, options)))
    }, [provider, containmentEdgeTypes, pageEdgeTypes, loadingNodes, loadChildren, markLoading, scheduleLanding, flushLandings])

    /**
     * Cancel a queued or in-flight load for `parentId`. Aborts the
     * task's signal so the result is not committed; the network request
     * itself may still complete (provider methods don't accept a signal
     * yet) but its data is discarded. Safe to call when the parent is
     * not loading — no-op in that case.
     */
    // Parents the server said are exhausted, with the childCount that verdict was
    // given against — a consumer honours it only while the parent's childCount is
    // still that, so children that appear later are never hidden. From the store,
    // so every instance of this hook agrees.
    const childPaging = useCanvasStore(s => s.childPaging)
    const exhaustedParents = useMemo(
        () => new Map(Object.entries(childPaging).filter(([, p]) => !p.hasMore).map(([id, p]) => [id, p.childCount])),
        [childPaging],
    )

    const cancelChildLoad = useCallback((parentId: string) => {
        queueRef.current.cancel(parentId)
        // A parent in a batch stops alone; the batch once none of its parents is left.
        const batched = batchedRef.current.get(parentId)
        if (batched) {
            batched.stop.abort()
            batchedRef.current.delete(parentId)
            if (![...batchedRef.current.values()].some(b => b.key === batched.key)) queueRef.current.cancel(batched.key)
        }
        // A page that has landed but not yet committed is dropped with it.
        const l = landingRef.current
        l.pages = l.pages.filter(p => p.parentId !== parentId)
    }, [])

    return {
        loadChildren,
        loadChildrenBatch,
        cancelChildLoad,
        isLoading: loadingNodes.size > 0,
        loadingNodes,
        failedNodes,
        hydrationPhase,
        hydrationError,
        hydrationStatus,
        /** Explicit user retry (overlay "Retry" button). Re-arms a fresh round
         *  of bounded auto-retries. */
        retryHydration,
        retryEdges,
        autoRetryStopped,
        loadMoreRoots,
        rootsLoaded,
        rootsHaveMore,
        exhaustedParents,
        loadMoreFeeds,
        primeRows,
    }
}
