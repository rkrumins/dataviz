import { create } from 'zustand'
import type { Node, Edge, Viewport } from '@xyflow/react'
import type { HydrationPhase, HydrationStatus } from '@/hooks/useGraphHydration'
import { useStagedChangesStore } from './stagedChangesStore'
import { opensDetailsOnSelect } from './detailsOnSelect'
import { gatheringNodeUpdates, registerNodeUpdateWriter } from './nodeUpdateBatch'
import { filterIncomingEdges, overlayOnReplace } from './stagedOverlay'
import { toCanvasEdge, toCanvasNode } from '@/lib/canvasNodeMapper'
import { probe } from '@/lib/probes'
import type { GraphEdge, GraphNode } from '@/providers/GraphDataProvider'

export interface LineageNode extends Node {
  data: {
    label: string
    businessLabel?: string
    /** The entity's description (mapped from GraphNode.description in toCanvasNode). */
    description?: string
    urn: string
    type: string // Allow any entity type
    lensId?: string
    classifications?: string[]
    /** The entity's own persisted layer (Context View). Reload placement reads
     *  this; set on create and on a layer move. See toCanvasNode. */
    layerAssignment?: string
    confidence?: number
    metadata?: Record<string, unknown>
    /** Editable property bag (the canvas convention; see toCanvasNode). */
    properties?: Record<string, unknown>
    /** OCC token (content hash) the node was read at — echoed as baseVersion on an edit. */
    version?: string
    // Hierarchy
    childIds?: string[]
    parentId?: string
    isExpanded?: boolean
    childCount?: number
    // Roll-up data
    _collapsedChildCount?: number
    _rollupData?: Record<string, unknown>
    /** Pending change marker — drives the visual badge on the canvas. */
    isPending?: 'create' | 'delete' | 'modify'
    /** Reconstructed committed-deletion node (draft-vs-main). Read-only; rendered as a rose ghost
     *  until the draft is merged or the deletion is restored. See features/versioning/canvas/deletionGhosts. */
    isGhost?: boolean
    /** Primed out of band by a search reveal (`useRevealSearchHit`) rather than
     *  delivered by a child page. `loadChildren` excludes these from its page
     *  offset and clears the flag once a real page delivers the child. */
    viaReveal?: boolean
    /** Where a subset view's match sits: its containers, root first, as its feed
     *  delivered them — named under its row, or drawn around it, never loaded. */
    ancestorPath?: Array<{ urn: string; displayName: string; entityType?: string }>
    /** How many of its nearest containers share its layer: drawn around it. */
    inLayer?: number
    /** The layer of a subset view whose feed listed it: its row is drawn there, where
     *  the server placed it. */
    feedLayerId?: string
  }
}

export interface LineageEdge extends Edge {
  data?: {
    confidence?: number
    edgeType?: string
    relationship?: string
    animated?: boolean
    label?: string
    // For aggregated edges
    isAggregated?: boolean
    sourceEdgeCount?: number
    sourceEdges?: string[]
    /** OCC token (content hash) the edge was read at — echoed as baseVersion on an edit. */
    version?: string
    /** Pending change marker — an unsaved (optimistic) edge has no server re-fetch path. */
    isPending?: 'create' | 'delete' | 'modify'
  }
}

/** One relationship a drawn line stands for, with its ORIGINAL endpoints (a
 *  rolled-up line is drawn between ancestors of the real ones). */
export interface EdgeMemberRef {
  id: string
  source: string
  target: string
  edgeType: string
  /** A materialized AGGREGATED roll-up, not an authored relationship. */
  rollup: boolean
}

/** What the relationship drawer shows: one relationship, or a drawn line that
 *  stands for several (a connection). `lineId` is the line it was opened from,
 *  so the canvas can mark it. */
export type DrawerEdgeTarget =
  | { kind: 'relationship'; id: string; source: string; target: string; edgeType: string; lineId?: string }
  | {
      kind: 'connection'
      /** The drawn line's id. */
      id: string
      source: string
      target: string
      types: string[]
      /** How many flows the line stands for — its drawn weight, not a member count. */
      weight: number
      bidirectional?: boolean
      /** The line carries no member list (a trace summary wire, a roll-up line). */
      summaryOnly?: boolean
      members: EdgeMemberRef[]
    }
  /** Several relationships, compared and edited as one — a snapshot of the ones it was opened on.
   *  `id` stands for exactly those (`targetFromMembers`); `lineId`, the line they came from. */
  | { kind: 'relationships'; id: string; members: EdgeMemberRef[]; lineId?: string }

export type DrawerEntry =
  | { kind: 'node'; id: string }
  | { kind: 'edge'; target: DrawerEdgeTarget }
  /** Several entities, compared and edited as one — a snapshot of the ids it was opened on. */
  | { kind: 'nodes'; ids: readonly string[] }

/**
 * Where one parent's child pager stands: `offset` is where the next page starts
 * and `hasMore` whether there is one — both as the SERVER said on the last page,
 * never a client count (a draft overlay adds and drops rows around each page).
 * `direction` is the order the offsets are in: a different order restarts at 0.
 * `lastUrn` is the last child delivered: if it is no longer in the store, the
 * graph was replaced under the pager and it restarts. So does a pager whose
 * parent's `childCount` has since changed — a "no more" verdict must not outlive
 * children that appeared later.
 */
export interface ChildPageState {
  offset: number
  hasMore: boolean
  direction: 'asc' | 'desc'
  lastUrn: string | null
  childCount: number
}

/** One child page to land with `addChildPages`. */
export interface ChildPageLanding {
  parentId: string
  page: ChildPageState
  nodes: LineageNode[]
  edges: LineageEdge[]
}

/**
 * Where one feed of entities-by-type stands: the entity types it queries, where
 * its next page starts and whether there is one — as the server said (see
 * ChildPageState). An open Context View keeps one feed per type its layers claim; the
 * Hierarchy and Graph views keep a roots feed and an orphans feed.
 */
export interface TypeFeedState {
  entityTypes: string[]
  offset: number
  hasMore: boolean
  /** How many entities the feed's types hold, as the server counted them with
   *  its first page. null/absent = it did not say. */
  total?: number | null
  /** A subset view's layer (key `layer:<id>`): its matches, paged by the server's
   *  search of the view's own stored query — never by type. */
  search?: SearchFeedState
}

/** Where one layer of a subset view stands, as its last page said. */
export interface SearchFeedState {
  layerId: string
  /** The next page; null at the end, or past the rows the canvas lists. */
  cursor: string | null
  /** A scan still running: continued with this until its count is exact. */
  sessionId: string | null
  status: 'complete' | 'running'
  countStatus: 'exact' | 'lowerBound'
  /** A recent answer, read before the data last changed. */
  stale: boolean
  asOf: string | null
  /** More matches than the canvas lists. */
  capped: boolean
  /** Rows listed so far. */
  delivered: number
  /** Which server feed lists it: the view's stored search (absent), or — a view
   *  made from a query — its members, read from the server's member table. */
  source?: 'members'
}

/** New roots a draft created that a curated view loads by URN: a page of them. They have no
 *  placement to page by yet, and an import of 100,000 is listed in the draft's Changes; the canvas
 *  says how many more there are (`createdRootsNotLoaded`). */
export const CREATED_ROOTS_LOADED = 200

interface CanvasState {
  // Nodes and Edges
  nodes: LineageNode[]
  edges: LineageEdge[]
  _nodeIndex: Set<string>
  _edgeIndex: Set<string>
  /** Bumped by every setGraph. A page fetched before a new graph was set belongs
   *  to the OLD graph: a pager compares it and drops the page instead of landing
   *  it on the new graph and adopting a position it never earned. */
  graphGeneration: number
  /** Child pagers by parent id — one source of truth for every
   *  useGraphHydration instance (hydration seeds anchors; the canvas pages on
   *  scroll/expand). Cleared by setGraph. Never persisted. */
  childPaging: Record<string, ChildPageState>
  setChildPage: (parentId: string, page: ChildPageState) => void
  /** Land child pages — their nodes, their edges AND each pager's new position —
   *  as ONE store update: every update re-renders the whole canvas, so pages that
   *  land together cost one render, not one each. A pager another reader has
   *  already taken further (same order, same count) keeps its position; the
   *  page's rows still land. `edges` beside them land in the same update. */
  addChildPages: (pages: readonly ChildPageLanding[], edges?: readonly LineageEdge[]) => void
  /** Entity feeds by key (a type id in an open Context View; '__roots__' /
   *  '__orphans__' in the Hierarchy and Graph views). Cleared by setGraph.
   *  Never persisted. */
  typeFeeds: Record<string, TypeFeedState>
  setTypeFeed: (feedKey: string, feed: TypeFeedState) => void
  /** Land one feed page (nodes, edges, feed position) as ONE store update. */
  addFeedPage: (feedKey: string, feed: TypeFeedState, nodes: LineageNode[], edges: LineageEdge[]) => void
  /** Seed many pager and feed positions as ONE store update — every store update
   *  re-renders the whole canvas, so seeding 56 anchors one by one was 56 renders. */
  seedPositions: (childPages: Record<string, ChildPageState>, typeFeeds: Record<string, TypeFeedState>) => void
  /** Monotonic counter — incremented on every node/edge mutation. */
  _version: number
  setNodes: (nodes: LineageNode[]) => void
  setEdges: (edges: LineageEdge[]) => void
  /** `setNodes` and `setEdges` as ONE write, for a caller that rebuilt both (a save's reconcile).
   *  Not a new graph, as `setGraph` is: no overlay, and pagers and feeds carry on. */
  setNodesAndEdges: (nodes: LineageNode[], edges: LineageEdge[]) => void
  addNodes: (nodes: LineageNode[]) => void
  addEdges: (edges: LineageEdge[]) => void
  /** Atomic set of both nodes and edges (1 re-render, prevents flash-of-no-edges) */
  setGraph: (nodes: LineageNode[], edges: LineageEdge[]) => void
  /** Atomic add of both nodes and edges with dedup (1 re-render) */
  addGraph: (nodes: LineageNode[], edges: LineageEdge[]) => void

  // Visible edges — the projected + aggregated lineage edge set currently
  // rendered on the canvas. Published by whichever canvas component owns
  // edge projection (ContextViewCanvas via useEdgeProjection; GraphCanvas via
  // its allVisibleEdges memo). Read by panels that need to mirror what the
  // user actually sees on canvas (e.g. EntityDrawer's Lineage section),
  // which raw `edges` alone cannot represent because raw edges live at
  // leaf level while the canvas shows them rolled up to visible ancestors
  // and merged with backend-aggregated edges. Empty when no canvas is
  // mounted — readers must fall back to `edges`.
  visibleEdges: LineageEdge[]
  setVisibleEdges: (edges: LineageEdge[]) => void

  // Edge-fetch integrity — records swallowed edge-fetch failures so the
  // canvas can tell the user the graph may be incomplete instead of
  // silently rendering nodes with missing edges. Cleared on retry /
  // successful rehydration.
  edgeFetchFailures: number
  lastEdgeError: string | null
  noteEdgeFetchFailure: (message?: string) => void
  clearEdgeFetchFailures: () => void
  /** True when a raw edge fetch returned exactly its request limit — the
   *  result was almost certainly truncated server-side. */
  edgesTruncated: boolean
  setEdgesTruncated: (edgesTruncated: boolean) => void
  /** Rows whose lineage was read only in part, by direction: priming them
   *  came back at its cap (primeLineageFor), so the flows past it are
   *  unknown and their ports never claim that lineage only leaves the view.
   *  Cleared by setGraph. */
  lineagePartial: { in: ReadonlySet<string>; out: ReadonlySet<string> }
  markLineagePartial: (partial: { in: readonly string[]; out: readonly string[] }) => void

  // Node-fetch integrity — some batches of the initial load failed after
  // their retries while others succeeded. The canvas renders what arrived
  // and SAYS so (and keeps retrying), rather than a silently incomplete
  // view. `missingEntityCount` is the number of assigned entities in the
  // failed batches (0 when the failed batches were type-shaped, whose
  // size is unknown until they load).
  nodeFetchFailures: number
  missingEntityCount: number
  noteNodeFetchFailure: (batches: number, entities: number) => void
  clearNodeFetchFailures: () => void
  /** New entities a draft created at the top of a curated view that the canvas did not load: it
   *  loads a page of them (they have no placement to page by yet); the draft's Changes lists all. */
  createdRootsNotLoaded: number
  setCreatedRootsNotLoaded: (n: number) => void

  // Placements that point at nothing: assigned entities the load ASKED FOR, by URN, and the
  // graph didn't return (failed batches are left out, since those are unknown rather than
  // absent). A view brought in from another environment keeps these, marked not found.
  // `null` = not checked yet.
  placementsNotFound: { viewId: string; urns: string[] } | null
  setPlacementsNotFound: (found: { viewId: string; urns: string[] } | null) => void
  /** Why a subset view's layers list no matches: the preview is off, this data
   *  source can't list them, or the view's base view is gone. */
  subsetIssue: 'off' | 'unsupported' | 'base_missing' | 'revision' | null
  setSubsetIssue: (issue: 'off' | 'unsupported' | 'base_missing' | 'revision' | null) => void
  /** Bumped to ask a subset view's layers for answers on the current data. */
  subsetRefreshNonce: number
  refreshSubsetFeeds: () => void

  // One-shot pulse highlight — populated after a "jump to node" reveal so
  // the user sees a visible confirmation of where they landed. A Set
  // because multi-locate flows fire multiple pulses concurrently; using
  // a single id would let the latest call overwrite earlier ones and
  // only the last node would visibly pulse. Each entry auto-clears
  // after the animation duration (~900ms). Read by node components
  // (GenericNode, FlatTreeItem) via `pulseNodeIds.has(id)` to apply the
  // `lineage-pulse` class.
  pulseNodeIds: Set<string>
  pulseNode: (id: string) => void

  // Selection
  selectedNodeIds: string[]
  selectedEdgeIds: string[]
  selectNode: (id: string, multi?: boolean) => void
  /** Replace the whole node selection — what a shift-range and every bulk
   *  action need. Logical groupings are filtered out: a group is a visual
   *  container, not an entity, and bulk actions have nothing to walk from. */
  setSelection: (ids: string[]) => void
  /**
   * Multi-select armed from the UI. Cmd/Ctrl-click is the shortcut for it,
   * but a modifier nobody is told about is not a feature — with this on, a
   * plain click adds to the selection instead of replacing it.
   */
  multiSelectArmed: boolean
  setMultiSelectArmed: (armed: boolean) => void
  selectEdge: (id: string, multi?: boolean) => void
  clearSelection: () => void
  /** Last selectNode() call. `drawerNodeId` is sticky, so click observers (the
   * Hierarchy Builder's canvas navigation) need this monotonic seq to see a
   * fresh click on the SAME node. Bumped by every selectNode — never by
   * clearSelection (a background deselect is not a click). */
  lastNodeClick: { nodeId: string | null; seq: number }

  // Sticky entity drawer — which entity the drawer currently shows.
  // Decoupled from selection so background clicks / selection changes
  // don't close it; only an explicit close (X) does.
  drawerNodeId: string | null
  openNodeDrawer: (id: string) => void
  /**
   * The entities the drawer compares instead of one (exclusive with `drawerNodeId` and
   * `drawerEdge`). A SNAPSHOT of the ids it was opened on: clicking around the canvas while it is
   * open never changes what an edit made there would touch.
   */
  drawerNodeIds: readonly string[] | null
  /** Open the drawer on several entities; one opens the plain drawer on it. A move like any other. */
  openNodesDrawer: (ids: readonly string[]) => void
  /** Closes THE drawer — whichever of node or relationship it shows — and its trail. */
  closeNodeDrawer: () => void
  /**
   * The relationship the drawer shows instead of a node (the two are exclusive).
   * A SNAPSHOT taken when the line was clicked, not a line id: drawn-line ids are
   * rebuilt on every expand, drill and filter, so an id would stop resolving the
   * moment the reader followed the relationship anywhere.
   */
  drawerEdge: DrawerEdgeTarget | null
  openEdgeDrawer: (target: DrawerEdgeTarget, opts?: { edit?: boolean }) => void
  /** Set by an "edit this relationship" entry point; the drawer takes it once. */
  drawerEdgeEditRequest: boolean
  consumeDrawerEdgeEditRequest: () => boolean
  /**
   * The drawer's own back/forward trail. Following lineage from the drawer —
   * a consumer, then its consumer, then back — is a WALK, and a walk you
   * cannot retrace is one people stop taking. `cursor` indexes `entries`;
   * -1 is an empty trail.
   */
  drawerHistory: { entries: DrawerEntry[]; cursor: number }
  drawerBack: () => void
  drawerForward: () => void
  /**
   * The drawer on screen has edits it has not staged (it says so via `setDrawerDirty`). While
   * it does, any move of the drawer — to another entity or relationship, along its trail, or
   * shut — is HELD rather than carried out (`pendingDrawerMove`), whole: a click on another
   * node neither swaps the drawer nor selects the node until the reader chooses. The drawer
   * shows the choice; `resolveDrawerMove` settles it.
   */
  drawerDirty: boolean
  setDrawerDirty: (dirty: boolean) => void
  pendingDrawerMove: DrawerMove | null
  /** Run a multi-step move (open + reveal, a trace, the builder) now — or hold all of it. */
  requestDrawerMove: (move: () => void) => void
  /** `proceed`: the edits were discarded or staged, replay the held move. `keep`: drop it. */
  resolveDrawerMove: (choice: 'proceed' | 'keep') => void
  /** Close the drawer whatever it holds — for a canvas or view that is going away. */
  forceCloseDrawer: () => void

  // Viewport
  viewport: Viewport
  setViewport: (viewport: Viewport) => void

  // Loading State
  isLoading: boolean
  loadingRegions: Set<string>
  setLoading: (loading: boolean) => void
  addLoadingRegion: (region: string) => void
  removeLoadingRegion: (region: string) => void

  // Hydration phase — mirrored from useGraphHydration({hydrate:true}) in
  // CanvasRouter so downstream canvas components can drive ghost-loading UI
  // without each owning their own hydration hook.
  hydrationPhase: HydrationPhase
  setHydrationPhase: (phase: HydrationPhase) => void
  /** Authoritative hydration status, mirrored from CanvasRouter so downstream
   *  canvas components (empty-state, notifications, ghosts) derive their UI from ONE
   *  source and never render a failed/loading load as an empty graph. */
  hydrationStatus: HydrationStatus
  setHydrationStatus: (status: HydrationStatus) => void

  // Active Lens
  activeLensId: string | null
  setActiveLens: (lensId: string | null) => void

  // Trace State
  traceOrigin: string | null
  traceDirection: 'upstream' | 'downstream' | 'both'
  traceDepth: number
  setTraceOrigin: (nodeId: string | null) => void
  setTraceDirection: (direction: 'upstream' | 'downstream' | 'both') => void
  setTraceDepth: (depth: number) => void

  // Cache
  cachedRegions: Map<string, LineageNode[]>
  cacheRegion: (key: string, nodes: LineageNode[]) => void
  getCachedRegion: (key: string) => LineageNode[] | undefined
  clearCache: () => void

  // Editing Mode
  isEditing: boolean
  setEditing: (isEditing: boolean) => void

  // Node/Edge CRUD (Manual)
  updateNode: (id: string, data: Partial<LineageNode['data']>) => void
  /** `updateNode` for many nodes, in one write. */
  updateNodes: (updates: ReadonlyMap<string, Partial<LineageNode['data']>>) => void
  /** Replace the server-owned fields (name, description, properties, `version`, …) of the nodes
   *  the canvas holds with the server's — after a save, so the canvas shows exactly what was
   *  stored and the next edit's token is current. Client state (position, pending flags) and the
   *  reader-stamped `childCount` stay, unless the server sends one. One store write. */
  applyServerNodes: (nodes: readonly GraphNode[]) => void
  /** The same for edges: `version`, confidence and the roll-up flags. */
  applyServerEdges: (edges: readonly GraphEdge[]) => void
  /** A save's `versions` — the token of every entity it wrote, where `applyServerNodes`/`Edges`
   *  get only the ones it answered in full — onto each the canvas holds. One write. */
  applyServerVersions: (versions: Readonly<Record<string, string | null>>) => void
  removeNode: (id: string) => void
  removeEdge: (id: string) => void
  removeNodes: (ids: string[]) => void
  removeEdges: (ids: string[]) => void
  /**
   * Remove every edge whose source OR target is in the supplied set of
   * node ids. Used on subtree collapse to drop edges that only existed
   * because that subtree was expanded — without this, edges accumulate
   * monotonically across expand/collapse cycles.
   *
   * Note: this removes edges between the collapsed subtree and *visible*
   * peers too. That matches the intent — those edges represented the
   * subtree's relationships at its expanded granularity. Re-expanding
   * refetches them via loadChildren/drill paths.
   *
   * ``preserveEdgeIds`` (optional) — edges whose ids are in this set
   * survive the collapse even when their endpoint lies inside
   * ``nodeIds``. Used by the trace flow: trace lineage edges merged
   * via ``/trace/v2`` have no re-add path on re-expand
   * (``autoDrillOnExpand`` only drills aggregated edges, not the
   * original trace lineage). Passing the lineage subset of
   * ``useUnifiedTrace.addedEdgeIds`` keeps those edges in the store
   * across expand/collapse cycles so the user can drill in/out
   * without losing the lineage they were tracing.
   */
  removeEdgesByNodeIds: (
    nodeIds: Iterable<string>,
    preserveEdgeIds?: ReadonlySet<string>,
  ) => void
}

import { persist, createJSONStorage } from 'zustand/middleware'
import type { StateCreator } from 'zustand'

/**
 * Middleware: auto-increment `_version` whenever nodes or edges change.
 * Replaces brittle fingerprint sampling with a monotonic counter.
 */
const withVersion: (
  config: StateCreator<CanvasState, [], []>,
) => StateCreator<CanvasState, [], []> =
  (config) => (rawSet, get, api) => {
    const wrappedSet: typeof rawSet = (...args: any[]) => {
      const [partial, replace] = args
      const update: Record<string, unknown> =
        typeof partial === 'function' ? partial(get()) : partial
      const touchesGraph = 'nodes' in update || 'edges' in update
        || '_nodeIndex' in update || '_edgeIndex' in update
      if (touchesGraph) {
        return (rawSet as any)(
          { ...update, _version: get()._version + 1 } as Partial<CanvasState>,
          replace,
        )
      }
      return (rawSet as any)(partial, replace)
    }
    return config(wrappedSet, get, api)
  }

/** The graph after adding `newNodes`/`newEdges` (deduped by id), or null when
 *  nothing changed. Shared by addGraph and the page-landing actions, so a page
 *  that brings a node the store already holds fills in what that copy is
 *  missing (see enrichNode) exactly as addGraph does. */
function mergeGraph(
  state: CanvasState, newNodes: LineageNode[], newEdges: LineageEdge[],
): Pick<CanvasState, 'nodes' | 'edges' | '_nodeIndex' | '_edgeIndex'> | null {
  return probe.time('store.merge', () => mergeGraphNow(state, newNodes, newEdges))
}

function mergeGraphNow(
  state: CanvasState, newNodes: LineageNode[], newEdges: LineageEdge[],
): Pick<CanvasState, 'nodes' | 'edges' | '_nodeIndex' | '_edgeIndex'> | null {
  // Unique against the store AND within the batch: a page read from two sides
  // (lineage out of and into it) brings an edge inside the page twice.
  const batchNodes = new Set<string>()
  const batchEdges = new Set<string>()
  const uniqueNodes: LineageNode[] = []
  const dupes = new Map<string, LineageNode>()
  for (const n of newNodes) {
    if (state._nodeIndex.has(n.id)) dupes.set(n.id, n)
    else if (!batchNodes.has(n.id)) {
      batchNodes.add(n.id)
      uniqueNodes.push(n)
    }
  }
  // A page never brings back a relationship the user's pending edits removed (see stagedOverlay).
  const uniqueEdges = filterIncomingEdges(newEdges, useStagedChangesStore.getState().changes)
    .filter((e) => !state._edgeIndex.has(e.id) && !batchEdges.has(e.id) && !!batchEdges.add(e.id))
  const enriched = dupes.size > 0 ? enrichAll(state.nodes, dupes) : null
  if (uniqueNodes.length === 0 && uniqueEdges.length === 0 && !enriched) return null
  const nodeIndex = uniqueNodes.length > 0 ? new Set(state._nodeIndex) : state._nodeIndex
  const edgeIndex = uniqueEdges.length > 0 ? new Set(state._edgeIndex) : state._edgeIndex
  batchNodes.forEach((id) => nodeIndex.add(id))
  batchEdges.forEach((id) => edgeIndex.add(id))
  return {
    // An array nothing was added to or filled in stays the same array: everything indexed by it
    // (`lib/storeIndex.ts`) holds, and what reads only nodes does not re-render for an edge.
    nodes: uniqueNodes.length > 0 ? [...(enriched ?? state.nodes), ...uniqueNodes] : enriched ?? state.nodes,
    edges: uniqueEdges.length > 0 ? [...state.edges, ...uniqueEdges] : state.edges,
    _nodeIndex: nodeIndex,
    _edgeIndex: edgeIndex,
  }
}

/** A drawer move held while the drawer has unsaved edits: every store call that moved it in one
 *  tick (a click selects AND opens; a trail step moves AND selects), replayed in order. */
export interface DrawerMove {
  steps: Array<() => void>
}

/** Moves replayed from a settled prompt, and nested moves of a replay, pass the gate. */
let drawerGateBypass = 0
/** Calls held within one tick join one move; a later one replaces it (the latest wins). */
let drawerMoveBatchOpen = false

/** Trail entries kept — a long walk forgets its oldest steps, not the recent ones. */
export const DRAWER_TRAIL_MAX = 50

export const useCanvasStore = create<CanvasState>()(
  persist(
    withVersion(
    (set, get) => {
    /** Hold `replay` instead of running the move it stands for — when it `moves` the drawer
     *  and the drawer has unsaved edits. Returns whether it was held. */
    const holdDrawerMove = (moves: boolean, replay: () => void): boolean => {
      const s = get()
      if (!moves || !s.drawerDirty || drawerGateBypass > 0) return false
      const pending = s.pendingDrawerMove
      set({ pendingDrawerMove: { steps: pending && drawerMoveBatchOpen ? [...pending.steps, replay] : [replay] } })
      if (!drawerMoveBatchOpen) {
        drawerMoveBatchOpen = true
        queueMicrotask(() => { drawerMoveBatchOpen = false })
      }
      return true
    }
    return ({
      // Nodes and Edges
      nodes: [],
      edges: [],
      _nodeIndex: new Set(),
      _edgeIndex: new Set(),
      _version: 0,
      setNodes: (nodes) => set({ nodes, _nodeIndex: new Set(nodes.map((n) => n.id)) }),
      setEdges: (edges) => set({ edges, _edgeIndex: new Set(edges.map((e) => e.id)) }),
      setNodesAndEdges: (nodes, edges) => set({
        nodes, edges, _nodeIndex: new Set(nodes.map((n) => n.id)), _edgeIndex: new Set(edges.map((e) => e.id)),
      }),
      visibleEdges: [],
      setVisibleEdges: (visibleEdges) => set({ visibleEdges }),

      edgeFetchFailures: 0,
      lastEdgeError: null,
      noteEdgeFetchFailure: (message) => set((state) => ({
        edgeFetchFailures: state.edgeFetchFailures + 1,
        lastEdgeError: message ?? state.lastEdgeError,
      })),
      clearEdgeFetchFailures: () => set({ edgeFetchFailures: 0, lastEdgeError: null }),
      edgesTruncated: false,
      setEdgesTruncated: (edgesTruncated) => set({ edgesTruncated }),
      lineagePartial: { in: new Set(), out: new Set() },
      markLineagePartial: (partial) => {
        // Nothing to mark is no update: every update re-renders the canvas.
        if (partial.in.length === 0 && partial.out.length === 0) return
        set((state) => ({
          lineagePartial: {
            in: partial.in.length > 0 ? new Set([...state.lineagePartial.in, ...partial.in]) : state.lineagePartial.in,
            out: partial.out.length > 0 ? new Set([...state.lineagePartial.out, ...partial.out]) : state.lineagePartial.out,
          },
        }))
      },
      nodeFetchFailures: 0,
      missingEntityCount: 0,
      noteNodeFetchFailure: (batches, entities) => set({
        nodeFetchFailures: batches,
        missingEntityCount: entities,
      }),
      clearNodeFetchFailures: () => set({ nodeFetchFailures: 0, missingEntityCount: 0 }),
      createdRootsNotLoaded: 0,
      setCreatedRootsNotLoaded: (createdRootsNotLoaded) => set((s) =>
        (s.createdRootsNotLoaded === createdRootsNotLoaded ? s : { createdRootsNotLoaded })),
      placementsNotFound: null,
      setPlacementsNotFound: (placementsNotFound) => set({ placementsNotFound }),
      subsetIssue: null,
      setSubsetIssue: (subsetIssue) => set({ subsetIssue }),
      subsetRefreshNonce: 0,
      refreshSubsetFeeds: () => set((s) => ({ subsetRefreshNonce: s.subsetRefreshNonce + 1 })),
      pulseNodeIds: new Set(),
      pulseNode: (id) => {
        // Add to the pulsing set; each id auto-clears after the
        // animation duration. Using a Set lets multi-locate fire many
        // pulses in parallel without overwriting each other.
        set((state) => {
          if (state.pulseNodeIds.has(id)) return state // already pulsing
          const next = new Set(state.pulseNodeIds)
          next.add(id)
          return { pulseNodeIds: next }
        })
        setTimeout(() => {
          set((state) => {
            if (!state.pulseNodeIds.has(id)) return state
            const next = new Set(state.pulseNodeIds)
            next.delete(id)
            return { pulseNodeIds: next }
          })
        }, 900)
      },
      addNodes: (newNodes) => set((state) => {
        const existingIds = state._nodeIndex
        const uniqueNodes: LineageNode[] = []
        const dupes = new Map<string, LineageNode>()
        for (const n of newNodes) {
          if (existingIds.has(n.id)) dupes.set(n.id, n)
          else uniqueNodes.push(n)
        }
        const enriched = dupes.size > 0 ? enrichAll(state.nodes, dupes) : null
        if (uniqueNodes.length === 0 && !enriched) return state
        const nextIndex = uniqueNodes.length > 0 ? new Set(existingIds) : existingIds
        uniqueNodes.forEach((n) => nextIndex.add(n.id))
        return { nodes: [...(enriched ?? state.nodes), ...uniqueNodes], _nodeIndex: nextIndex }
      }),
      addEdges: (newEdges) => set((state) => {
        const existingIds = state._edgeIndex
        const uniqueEdges = newEdges.filter((e) => !existingIds.has(e.id))
        if (uniqueEdges.length === 0) return state // No-op: prevent unnecessary re-render
        const nextIndex = new Set(existingIds)
        uniqueEdges.forEach((e) => nextIndex.add(e.id))
        return { edges: [...state.edges, ...uniqueEdges], _edgeIndex: nextIndex }
      }),
      setGraph: (serverNodes, serverEdges) => set((state) => {
        // The server's view ⊕ the user's pending edits — a reload never wipes unsaved work.
        const { nodes, edges } = overlayOnReplace(
          { nodes: serverNodes, edges: serverEdges },
          { nodes: state.nodes, edges: state.edges },
          useStagedChangesStore.getState().changes,
        )
        // Dedup by id to prevent React duplicate-key warnings when callers
        // pass arrays with overlapping entries (e.g. assigned + child nodes).
        const seenNodes = new Set<string>()
        const dedupedNodes: LineageNode[] = []
        for (const n of nodes) {
          if (!seenNodes.has(n.id)) {
            seenNodes.add(n.id)
            dedupedNodes.push(n)
          }
        }
        const seenEdges = new Set<string>()
        const dedupedEdges: LineageEdge[] = []
        for (const e of edges) {
          if (!seenEdges.has(e.id)) {
            seenEdges.add(e.id)
            dedupedEdges.push(e)
          }
        }
        return {
          nodes: dedupedNodes,
          edges: dedupedEdges,
          _nodeIndex: seenNodes,
          _edgeIndex: seenEdges,
          // A new graph invalidates every pager and feed position — and every
          // page still in flight for the old one.
          graphGeneration: state.graphGeneration + 1,
          childPaging: {},
          typeFeeds: {},
          lineagePartial: { in: new Set(), out: new Set() },
        }
      }),

      graphGeneration: 0,
      childPaging: {},
      setChildPage: (parentId, page) => set((state) => ({
        childPaging: { ...state.childPaging, [parentId]: page },
      })),
      addChildPages: (pages, extraEdges = []) => set((state) => {
        const childPaging = { ...state.childPaging }
        for (const { parentId, page } of pages) {
          const cur = childPaging[parentId]
          const further = !!cur && cur.direction === page.direction && cur.childCount === page.childCount
            && cur.offset > page.offset
          if (!further) childPaging[parentId] = page
        }
        return {
          ...(mergeGraph(state, pages.flatMap((p) => p.nodes), [...pages.flatMap((p) => p.edges), ...extraEdges]) ?? {}),
          childPaging,
        }
      }),
      typeFeeds: {},
      setTypeFeed: (feedKey, feed) => set((state) => ({
        typeFeeds: { ...state.typeFeeds, [feedKey]: feed },
      })),
      addFeedPage: (feedKey, feed, newNodes, newEdges) => set((state) => ({
        ...(mergeGraph(state, newNodes, newEdges) ?? {}),
        typeFeeds: { ...state.typeFeeds, [feedKey]: feed },
      })),
      seedPositions: (childPages, typeFeeds) => set((state) => ({
        childPaging: { ...state.childPaging, ...childPages },
        typeFeeds: { ...state.typeFeeds, ...typeFeeds },
      })),
      addGraph: (newNodes, newEdges) => set((state) => mergeGraph(state, newNodes, newEdges) ?? state),

      // Selection
      selectedNodeIds: [],
      selectedEdgeIds: [],
      selectNode: (id, multi = false) => {
        const s = get()
        // A single real entity opens its details where this view opens them on
        // a click (detailsOnSelect.ts); details already open follow the
        // selection, the way an inspector does. Only a click that moves an
        // open drawer is held by the unsaved-edit gate.
        const opens = !multi && !id.startsWith('logical:')
          && (opensDetailsOnSelect() || !!s.drawerNodeId || !!s.drawerEdge || !!s.drawerNodeIds)
        const swapsDrawer = opens && (s.drawerNodeId !== id || !!s.drawerEdge || !!s.drawerNodeIds)
        if (holdDrawerMove(swapsDrawer, () => get().selectNode(id, multi))) return
        set((state) => ({
        selectedNodeIds: multi
          // A logical grouping is a container, not an entity — it can be
          // clicked, but it never joins a selection a bulk action reads.
          ? isSelectableNode(id)
            ? state.selectedNodeIds.includes(id)
              ? state.selectedNodeIds.filter((nid) => nid !== id)
              : [...state.selectedNodeIds, id]
            : state.selectedNodeIds
          : state.selectedNodeIds.length === 1 && state.selectedNodeIds[0] === id
            ? [] // Toggle off: clicking the already-selected node deselects it
            : [id],
        selectedEdgeIds: multi ? state.selectedEdgeIds : [],
        // Every selectNode is a click — recorded even when the sticky drawer
        // id below doesn't change (same-node re-click).
        lastNodeClick: { nodeId: id, seq: state.lastNodeClick.seq + 1 },
        // Single-select of a real entity opens (or swaps) the sticky drawer.
        // Toggle-off keeps it open — only the X button closes it. Logical
        // groupings and multi-select never touch the drawer.
        // A single-select click opens the drawer on that entity, so it is a
        // move like any other — otherwise Back would skip the steps taken on
        // the canvas. A multi-selection never touches the drawer, so it is
        // not a move; nor is a click in a view whose details open on demand
        // while they are closed.
        ...(opens
          ? { drawerNodeId: id, drawerNodeIds: null, drawerEdge: null, drawerHistory: pushDrawerHistory(state.drawerHistory, { kind: 'node', id }) }
          : {}),
        }))
      },
      selectEdge: (id, multi = false) => {
        if (holdDrawerMove(!!get().drawerNodeId || !!get().drawerNodeIds, () => get().selectEdge(id, multi))) return
        set((state) => ({
        selectedEdgeIds: multi
          ? state.selectedEdgeIds.includes(id)
            ? state.selectedEdgeIds.filter((eid) => eid !== id)
            : [...state.selectedEdgeIds, id]
          : [id],
        selectedNodeIds: multi ? state.selectedNodeIds : [],
        // Mutual exclusion: selecting an edge swaps the right rail to the
        // edge drawer.
        drawerNodeId: null,
        drawerNodeIds: null,
        }))
      },
      setSelection: (ids) => {
        const next = [...new Set(ids.filter(isSelectableNode))]
        const s = get()
        const opens = next.length === 1 && (opensDetailsOnSelect() || !!s.drawerNodeId || !!s.drawerEdge || !!s.drawerNodeIds)
        const swapsDrawer = opens && (s.drawerNodeId !== next[0] || !!s.drawerEdge || !!s.drawerNodeIds)
        if (holdDrawerMove(swapsDrawer, () => get().setSelection(ids))) return
        set(() => ({
          selectedNodeIds: next,
          // Node and edge selections are mutually exclusive, as in selectNode.
          selectedEdgeIds: [],
          // One node set this way reads as a plain click and opens the sticky
          // drawer (where clicks do, or it is open already); a set of several
          // must not, because the drawer shows ONE entity and a selection of
          // five is not one entity.
          ...(opens ? { drawerNodeId: next[0], drawerNodeIds: null, drawerEdge: null } : {}),
        }))
      },
      multiSelectArmed: false,
      setMultiSelectArmed: (multiSelectArmed) => set({ multiSelectArmed }),
      clearSelection: () => set({ selectedNodeIds: [], selectedEdgeIds: [], multiSelectArmed: false }),
      lastNodeClick: { nodeId: null, seq: 0 },

      // Sticky entity drawer
      drawerNodeId: null,
      drawerNodeIds: null,
      drawerEdge: null,
      drawerEdgeEditRequest: false,
      drawerHistory: { entries: [], cursor: -1 },
      openNodeDrawer: (id) => {
        const s = get()
        if (holdDrawerMove(s.drawerNodeId !== id || !!s.drawerEdge || !!s.drawerNodeIds, () => get().openNodeDrawer(id))) return
        set((state) => ({
          drawerNodeId: id,
          drawerNodeIds: null,
          drawerEdge: null,
          drawerHistory: pushDrawerHistory(state.drawerHistory, { kind: 'node', id }),
        }))
      },
      openNodesDrawer: (ids) => {
        const next = [...new Set(ids.filter(isSelectableNode))]
        if (next.length === 0) return
        if (next.length === 1) {
          get().openNodeDrawer(next[0]!)
          return
        }
        const s = get()
        const same = !!s.drawerNodeIds && sameIds(s.drawerNodeIds, next)
        if (holdDrawerMove(!same, () => get().openNodesDrawer(next))) return
        set((state) => ({
          drawerNodeIds: next,
          drawerNodeId: null,
          drawerEdge: null,
          drawerEdgeEditRequest: false,
          drawerHistory: pushDrawerHistory(state.drawerHistory, { kind: 'nodes', ids: next }),
        }))
      },
      openEdgeDrawer: (target, opts) => {
        const s = get()
        const same = !s.drawerNodeId && !s.drawerNodeIds && !!s.drawerEdge && sameDrawerEntry({ kind: 'edge', target: s.drawerEdge }, { kind: 'edge', target })
        if (holdDrawerMove(!same, () => get().openEdgeDrawer(target, opts))) return
        set((state) => ({
          drawerEdge: target,
          drawerNodeId: null,
          drawerNodeIds: null,
          drawerEdgeEditRequest: opts?.edit === true,
          drawerHistory: pushDrawerHistory(state.drawerHistory, { kind: 'edge', target }),
        }))
      },
      consumeDrawerEdgeEditRequest: () => {
        const requested = get().drawerEdgeEditRequest
        if (requested) set({ drawerEdgeEditRequest: false })
        return requested
      },
      closeNodeDrawer: () => {
        const s = get()
        if (holdDrawerMove(!!s.drawerNodeId || !!s.drawerEdge || !!s.drawerNodeIds, () => get().closeNodeDrawer())) return
        set({
          drawerNodeId: null,
          drawerNodeIds: null,
          drawerEdge: null,
          drawerEdgeEditRequest: false,
          drawerHistory: { entries: [], cursor: -1 },
        })
      },
      drawerBack: () => {
        if (holdDrawerMove(get().drawerHistory.cursor > 0, () => get().drawerBack())) return
        set((state) => {
          const cursor = state.drawerHistory.cursor - 1
          if (cursor < 0) return {}
          return {
            ...showDrawerEntry(state.drawerHistory.entries[cursor]!),
            drawerHistory: { ...state.drawerHistory, cursor },
          }
        })
      },
      drawerForward: () => {
        const h = get().drawerHistory
        if (holdDrawerMove(h.cursor < h.entries.length - 1, () => get().drawerForward())) return
        set((state) => {
          const cursor = state.drawerHistory.cursor + 1
          if (cursor >= state.drawerHistory.entries.length) return {}
          return {
            ...showDrawerEntry(state.drawerHistory.entries[cursor]!),
            drawerHistory: { ...state.drawerHistory, cursor },
          }
        })
      },
      drawerDirty: false,
      pendingDrawerMove: null,
      setDrawerDirty: (dirty) => {
        if (get().drawerDirty === dirty) return
        // A drawer that has nothing to lose (staged, discarded, gone) leaves nothing to ask about.
        set(dirty ? { drawerDirty: true } : { drawerDirty: false, pendingDrawerMove: null })
      },
      requestDrawerMove: (move) => {
        if (!holdDrawerMove(true, move)) move()
      },
      resolveDrawerMove: (choice) => {
        const pending = get().pendingDrawerMove
        set(choice === 'proceed' ? { pendingDrawerMove: null, drawerDirty: false } : { pendingDrawerMove: null })
        if (choice !== 'proceed' || !pending) return
        drawerGateBypass++
        try {
          pending.steps.forEach((step) => step())
        } finally {
          drawerGateBypass--
        }
      },
      forceCloseDrawer: () => set({
        drawerDirty: false,
        pendingDrawerMove: null,
        drawerNodeId: null,
        drawerNodeIds: null,
        drawerEdge: null,
        drawerEdgeEditRequest: false,
        drawerHistory: { entries: [], cursor: -1 },
      }),

      // Viewport
      viewport: { x: 0, y: 0, zoom: 1 },
      setViewport: (viewport) => set({ viewport }),

      // Loading
      isLoading: false,
      loadingRegions: new Set(),
      hydrationPhase: 'idle',
      setHydrationPhase: (hydrationPhase) => set({ hydrationPhase }),
      hydrationStatus: 'loading',
      setHydrationStatus: (hydrationStatus) => set({ hydrationStatus }),
      setLoading: (isLoading) => set({ isLoading }),
      addLoadingRegion: (region) => set((state) => {
        const newRegions = new Set(state.loadingRegions)
        newRegions.add(region)
        return { loadingRegions: newRegions, isLoading: true }
      }),
      removeLoadingRegion: (region) => set((state) => {
        const newRegions = new Set(state.loadingRegions)
        newRegions.delete(region)
        return {
          loadingRegions: newRegions,
          isLoading: newRegions.size > 0
        }
      }),

      // Active Lens
      activeLensId: null,
      setActiveLens: (activeLensId) => set({ activeLensId }),

      // Trace
      traceOrigin: null,
      traceDirection: 'both',
      traceDepth: 10,
      setTraceOrigin: (traceOrigin) => set({ traceOrigin }),
      setTraceDirection: (traceDirection) => set({ traceDirection }),
      setTraceDepth: (traceDepth) => set({ traceDepth }),

      // Cache
      cachedRegions: new Map(),
      cacheRegion: (key, nodes) => set((state) => {
        const newCache = new Map(state.cachedRegions)
        newCache.set(key, nodes)
        return { cachedRegions: newCache }
      }),
      getCachedRegion: (key) => get().cachedRegions.get(key),
      clearCache: () => set({ cachedRegions: new Map() }),

      // Editing Mode
      isEditing: false,
      setEditing: (isEditing) => set({ isEditing }),

      // Node/Edge CRUD (Manual)
      updateNode: (id, data) => {
        // Inside a batch (an Undo of many edits), gathered and written once.
        const batch = gatheringNodeUpdates()
        if (batch) { batch.set(id, { ...batch.get(id), ...data }); return }
        set((state) => ({
          nodes: state.nodes.map((n) =>
            n.id === id ? { ...n, data: { ...n.data, ...data } } : n
          )
        }))
      },
      updateNodes: (updates) => set((state) => {
        if (updates.size === 0) return state
        return {
          nodes: state.nodes.map((n) => {
            const data = updates.get(n.id)
            return data ? { ...n, data: { ...n.data, ...data } } : n
          }),
        }
      }),
      applyServerNodes: (fresh) => set((state) => {
        if (fresh.length === 0) return state
        const byUrn = new Map(fresh.map((g) => [g.urn, g]))
        let changed = false
        const nodes = state.nodes.map((n) => {
          const g = byUrn.get(n.id) ?? byUrn.get(n.data.urn as string)
          if (!g) return n
          changed = true
          const { childCount, ...server } = toCanvasNode(g).data
          return { ...n, data: { ...n.data, ...server, ...(g.childCount != null ? { childCount } : {}) } }
        })
        return changed ? { nodes } : state
      }),
      applyServerEdges: (fresh) => set((state) => {
        if (fresh.length === 0) return state
        const byId = new Map(fresh.map((g) => [g.id, g]))
        let changed = false
        const edges = state.edges.map((e) => {
          // An edge written as `edge:X` (its id was also an item's) is the one the canvas reads as `X`.
          const g = byId.get(e.id) ?? byId.get(`edge:${e.id}`)
          if (!g) return e
          changed = true
          return { ...e, data: { ...e.data, ...toCanvasEdge(g).data } }
        })
        return changed ? { edges } : state
      }),
      applyServerVersions: (versions) => {
        const byId = new Map(Object.entries(versions))
        if (byId.size === 0) return
        // `null`: no token to hold — leaving the old one would conflict the next edit with this save.
        const tokenOf = (...ids: string[]) => {
          for (const id of ids) if (byId.has(id)) return { version: byId.get(id) ?? undefined }
          return null
        }
        // Read, then write only what changed: a set that hands the state back still counts as a
        // graph write here (withVersion), and re-renders everything that reads `_version`.
        const state = get()
        let nodesChanged = false
        const nodes = state.nodes.map((n) => {
          const t = tokenOf(n.id, n.data.urn)
          if (!t || t.version === n.data.version) return n
          nodesChanged = true
          return { ...n, data: { ...n.data, version: t.version } }
        })
        let edgesChanged = false
        const edges = state.edges.map((e) => {
          const t = tokenOf(e.id, `edge:${e.id}`)
          if (!t || t.version === e.data?.version) return e
          edgesChanged = true
          return { ...e, data: { ...e.data, version: t.version } }
        })
        if (!nodesChanged && !edgesChanged) return
        set({ ...(nodesChanged ? { nodes } : {}), ...(edgesChanged ? { edges } : {}) })
      },
      removeNode: (id) => set((state) => {
        const nextNodeIndex = new Set(state._nodeIndex)
        nextNodeIndex.delete(id)
        const remainingEdges = state.edges.filter((e) => e.source !== id && e.target !== id)
        const nextEdgeIndex = new Set(remainingEdges.map((e) => e.id))
        return {
          nodes: state.nodes.filter((n) => n.id !== id),
          edges: remainingEdges,
          _nodeIndex: nextNodeIndex,
          _edgeIndex: nextEdgeIndex,
        }
      }),
      removeNodes: (ids) => set((state) => {
        if (ids.length === 0) return state
        const idSet = new Set(ids)
        const nextNodeIndex = new Set(state._nodeIndex)
        ids.forEach(id => nextNodeIndex.delete(id))
        const remainingEdges = state.edges.filter((e) => !idSet.has(e.source) && !idSet.has(e.target))
        const nextEdgeIndex = new Set(remainingEdges.map((e) => e.id))
        return {
          nodes: state.nodes.filter((n) => !idSet.has(n.id)),
          edges: remainingEdges,
          _nodeIndex: nextNodeIndex,
          _edgeIndex: nextEdgeIndex,
        }
      }),
      removeEdge: (id) => set((state) => {
        const nextEdgeIndex = new Set(state._edgeIndex)
        nextEdgeIndex.delete(id)
        return {
          edges: state.edges.filter((e) => e.id !== id),
          _edgeIndex: nextEdgeIndex,
        }
      }),
      removeEdges: (ids) => set((state) => {
        if (ids.length === 0) return state
        const idSet = new Set(ids)
        const nextEdgeIndex = new Set(state._edgeIndex)
        ids.forEach(id => nextEdgeIndex.delete(id))
        return {
          edges: state.edges.filter((e) => !idSet.has(e.id)),
          _edgeIndex: nextEdgeIndex,
        }
      }),
      removeEdgesByNodeIds: (nodeIds, preserveEdgeIds) => set((state) => {
        const nodeIdSet = nodeIds instanceof Set ? nodeIds : new Set(nodeIds)
        if (nodeIdSet.size === 0) return state
        // Unsaved (optimistic) nodes have no server record, so an edge attached to one
        // has NO re-fetch path. The collapse cleanup drops subtree edges expecting
        // `loadChildren` to re-fetch them on re-expand — true for saved data, but an
        // unsaved child's containment edge would be lost forever, flattening the
        // hierarchy. Collapse is a visibility op; it must never destroy unsaved work.
        const pendingNodeIds = new Set<string>()
        for (const n of state.nodes) {
          if (n.data?.isPending === 'create') pendingNodeIds.add(n.id)
        }
        const nextEdgeIndex = new Set(state._edgeIndex)
        const remainingEdges: LineageEdge[] = []
        for (const e of state.edges) {
          const touchesSubtree = nodeIdSet.has(e.source) || nodeIdSet.has(e.target)
          // Edges in `preserveEdgeIds` survive the collapse even when an
          // endpoint is inside the subtree — see the type definition
          // for the trace-mode rationale.
          const isPreserved = preserveEdgeIds?.has(e.id) === true
          // An optimistic edge — itself pending, or touching an unsaved node — can't
          // be re-fetched, so it is preserved unconditionally.
          const isUnsaved =
            e.data?.isPending === 'create' ||
            pendingNodeIds.has(e.source) ||
            pendingNodeIds.has(e.target)
          if (touchesSubtree && !isPreserved && !isUnsaved) {
            nextEdgeIndex.delete(e.id)
          } else {
            remainingEdges.push(e)
          }
        }
        if (remainingEdges.length === state.edges.length) return state
        return { edges: remainingEdges, _edgeIndex: nextEdgeIndex }
      }),
    })
    }),
    {
      name: 'canvas-storage',
      storage: createJSONStorage(() => localStorage),
      partialize: (state) => ({
        viewport: state.viewport,
        activeLensId: state.activeLensId,
      }),
    }
  )
)

// A burst of hooks (an Undo of a bulk edit) writes its node updates here, once.
registerNodeUpdateWriter((updates) => useCanvasStore.getState().updateNodes(updates as ReadonlyMap<string, Partial<LineageNode['data']>>))

/**
 * Fill in what the store is MISSING about a node it already holds.
 *
 * `addNodes`/`addGraph` keep the first version of an id they are given, which
 * is right for position and for anything the user has since edited — but it
 * also meant a node first seen in a LEAN shape could never be completed. The
 * ancestors `/ancestors` returns carry `childCount: null`, so a container
 * first met that way kept no child count for the rest of the session: no `+N`
 * badge, no chevron, no way to open it. That is a container losing its
 * containment tree, and no amount of re-fetching fixed it.
 *
 * Fill-only, never overwrite: a value the store already has wins, so a richer
 * earlier read, a live edit and a node's position are all safe. Returns the
 * SAME object when nothing was missing, so React sees no change.
 */
function enrichNode(existing: LineageNode, incoming: LineageNode): LineageNode {
  const from = incoming.data as Record<string, unknown> | undefined
  if (!from) return existing
  const have = existing.data as unknown as Record<string, unknown>
  let filled: Record<string, unknown> | null = null
  for (const key in from) {
    const v = from[key]
    if (v === undefined || v === null) continue
    if (have[key] !== undefined && have[key] !== null) continue
    filled ??= { ...have }
    filled[key] = v
  }
  return filled ? ({ ...existing, data: filled } as LineageNode) : existing
}

/** Each held node's position in a `nodes` array, built once per array (the store replaces the
 *  array on every change, so a different array is a different key). */
const POSITIONS = new WeakMap<readonly LineageNode[], Map<string, number>>()

function positionsOf(nodes: readonly LineageNode[]): Map<string, number> {
  let at = POSITIONS.get(nodes)
  if (!at) {
    at = new Map()
    for (let i = 0; i < nodes.length; i++) at.set(nodes[i].id, i)
    POSITIONS.set(nodes, at)
  }
  return at
}

/**
 * Fill whatever the incoming duplicates can complete, each found by its
 * position. Returns null when nothing changed — the caller then keeps the
 * existing array and React re-renders nothing. The copy is made only when
 * something did change, and keeps every position (so it shares the map).
 */
function enrichAll(
  nodes: LineageNode[],
  dupes: Map<string, LineageNode>,
): LineageNode[] | null {
  const at = positionsOf(nodes)
  let next: LineageNode[] | null = null
  for (const [id, incoming] of dupes) {
    const i = at.get(id)
    if (i === undefined || nodes[i]?.id !== id) continue
    const merged = enrichNode(nodes[i], incoming)
    if (merged === nodes[i]) continue
    next ??= nodes.slice()
    next[i] = merged
  }
  if (next) POSITIONS.set(next, at)
  return next
}

/** Record a drawer move. A move from the middle of the trail drops whatever
 *  was ahead of it, the way every back/forward history does; re-opening the
 *  entity already shown is not a move. */
function pushDrawerHistory(
  history: { entries: DrawerEntry[]; cursor: number },
  entry: DrawerEntry,
): { entries: DrawerEntry[]; cursor: number } {
  if (sameDrawerEntry(history.entries[history.cursor], entry)) return history
  const entries = [...history.entries.slice(0, history.cursor + 1), entry].slice(-DRAWER_TRAIL_MAX)
  return { entries, cursor: entries.length - 1 }
}

const sameIds = (a: readonly string[], b: readonly string[]): boolean =>
  a.length === b.length && a.every((id, i) => id === b[i])

const sameDrawerEntry = (a: DrawerEntry | undefined, b: DrawerEntry): boolean => {
  if (!a || a.kind !== b.kind) return false
  if (a.kind === 'node') return a.id === (b as typeof a).id
  if (a.kind === 'nodes') return sameIds(a.ids, (b as typeof a).ids)
  const t = (b as typeof a).target
  return a.target.kind === t.kind && a.target.id === t.id
}

/** What the drawer shows for a trail entry — one entity, several, or a relationship; only one. */
function showDrawerEntry(e: DrawerEntry): Pick<CanvasState, 'drawerNodeId' | 'drawerNodeIds' | 'drawerEdge' | 'drawerEdgeEditRequest'> {
  if (e.kind === 'node') return { drawerNodeId: e.id, drawerNodeIds: null, drawerEdge: null, drawerEdgeEditRequest: false }
  if (e.kind === 'nodes') return { drawerNodeId: null, drawerNodeIds: e.ids, drawerEdge: null, drawerEdgeEditRequest: false }
  return { drawerNodeId: null, drawerNodeIds: null, drawerEdge: e.target, drawerEdgeEditRequest: false }
}

/** A logical grouping (`logical:<id>`) is a visual container the view config
 *  declares, not an entity in the graph. It has no urn to trace, expand or
 *  link, so it never belongs in a selection that bulk actions read. */
export const isSelectableNode = (id: string): boolean => !id.startsWith('logical:')

// Selector hooks
export const useNodes = () => useCanvasStore((s) => s.nodes)
export const useEdges = () => useCanvasStore((s) => s.edges)
export const useSelectedNodes = () => useCanvasStore((s) => s.selectedNodeIds)
export const useIsLoading = () => useCanvasStore((s) => s.isLoading)
export const useCanvasVersion = () => useCanvasStore((s) => s._version)

