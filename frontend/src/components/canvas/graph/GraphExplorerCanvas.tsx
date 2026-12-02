/**
 * The new Graph canvas (preview, `graphExplorerEnabled`).
 *
 * The board starts from the top level and opens each entity in place: what it holds is drawn
 * inside it (Nested) or hung below it on lines (Tree), a window at a time, its first page fetched
 * when it opens (or ahead of the click, while the pointer rests on its chevron). Laying out is
 * synchronous and deterministic: opening one container moves only what comes after it, and zooming
 * changes only how much each card says.
 *
 * Lineage: the relationships loaded with the entities, and the roll-ups between what the board
 * shows (asked once the board holds still: the pair ledger, and the holders' roll-ups), land on
 * the drawn card, row or "+N more" tile of each end — one line per pair (model/lines.ts), drawn
 * by the board's own line layer at Edge density's budget. A container's children read in their
 * lineage's direction, and keep that order once its lineage has settled.
 *
 * Saving: what the reader does with the board saves itself, for them, as they go (in their
 * browser); a view can carry a default arrangement for whoever has not arranged it (state/
 * arrangement.ts). Opening a view takes the reader's own, else the view's default, else the top
 * level — and loads what the restored board has open, level by level.
 *
 * Data flow: the canvas store (what is loaded) + the explorer store (what the reader opened) →
 * the visible tree → lineage → the layout → React Flow nodes and the line layer. The board never
 * writes the canvas store's nodes: it holds what is loaded, for every drawer and panel to read.
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import type { Edge, NodeMouseHandler, ReactFlowInstance } from '@xyflow/react'
import { Loader2 } from 'lucide-react'
import { cn } from '@/lib/utils'
import { isApplePlatform } from '@/lib/platform'
import { childrenOf, containmentIndexOf, nodeIndexOf } from '@/lib/storeIndex'
import { toCanvasEdge, toCanvasNode } from '@/lib/canvasNodeMapper'
import { targetFromLine } from '@/lib/drawerEdgeTarget'
import { generateColorFromType } from '@/lib/type-visuals'
import { getEdgeTypeDefinition } from '@/utils/edgeTypeUtils'
import { useAggregatedEdgesCacheVersion, useAggregatedLineage } from '@/hooks/useAggregatedLineage'
import { useGraphHydration } from '@/hooks/useGraphHydration'
import { useHolderRollups } from '@/hooks/useHolderRollups'
import { useViewLibrary } from '@/hooks/useViewLibrary'
import { useCanvasInteractions } from '@/hooks/useCanvasInteractions'
import { useCanvasKeyboard } from '@/hooks/useCanvasKeyboard'
import {
  useViewContainmentEdgeTypes, useViewEntityTypeHierarchyMap, useViewEntityTypes, useViewIsContainmentEdge,
  useViewLineageEdgeTypes, useViewRelationshipTypes, useViewSchemaIsReady,
} from '@/hooks/useViewSchema'
import { useGraphProvider } from '@/providers/GraphProviderContext'
import type { AggregatedEdgeInfo } from '@/providers/GraphDataProvider'
import { useCanvasStore, type LineageEdge, type LineageNode } from '@/store/canvas'
import { useConnectionVisibility } from '@/store/connectionVisibility'
import { useCanvasReveal } from '@/store/canvasReveal'
import { EXPLORER_TOP_LEVEL_PAGE, useExplorerTopLevelFeed } from '@/store/graphExplorer'
import { usePersonaMode } from '@/store/persona'
import { usePreferencesStore } from '@/store/preferences'
import { normalizeEdgeType, useActiveView, useSchemaStore } from '@/store/schema'
import { useAuthStore } from '@/store/auth'
import { useEffectiveBranchId, useIsDraftMode } from '@/store/branchStore'
import { useLibraryCanEdit } from '@/store/viewLibraryStore'
import { updateViewArrangement, viewToViewConfig } from '@/services/viewApiService'
import type { GraphArrangement } from '@/types/schema'
import { useCanvasEditGate } from '@/features/versioning/canvas/useDraftSave'
import { useAppNotifications } from '@/components/ui/notifications'
import { EntityDrawer } from '@/components/panels/entity/EntityDrawer'
import { RelationshipDrawer } from '@/components/panels/RelationshipDrawer'
import { CanvasToolRow } from '../CanvasToolRow'
import { CanvasContextMenu, type ContextMenuAction } from '../CanvasContextMenu'
import { CanvasDisplayMenu } from '../context-view/header/DisplayMenu'
import { edgeDashArray } from '../context-view/edgeDash'
import { useExpandBelow } from '../context-view/useExpandBelow'
import { CHILDREN_PAGE_SIZE } from '@/config/pagination'
import { BuilderEmptyState } from '../create/BuilderEmptyState'
import { BoardActionsContext, BoardTokensContext, type BoardActions } from './boardContext'
import { ArrangeMenu } from './chrome/ArrangeMenu'
import { BoardLead } from './chrome/BoardLead'
import { BoardLegend, type LegendRow } from './chrome/BoardLegend'
import { BoardMap } from './chrome/BoardMap'
import { BoardPath } from './chrome/BoardPath'
import { BoardTrail } from './chrome/BoardTrail'
import { FlowHeaders } from './chrome/FlowHeaders'
import { OverviewLayer } from './chrome/OverviewLayer'
import { LaneLabels, type NamedLane } from './chrome/LaneLabels'
import { ZoomPill } from './chrome/ZoomPill'
import { GraphBoard } from './GraphBoard'
import type { TreeRouting } from './lines/geometry'
import type { LineLayerProps, LineLook } from './lines/LineLayer'
import type { StructureLayerProps } from './lines/StructureLayer'
import { easeOut, MORPH_MS, reducedMotion, TWEEN_MS } from './motion'
import { layoutBoard, newLayoutCache, type BoardLayout, type Box } from './layout/board'
import { flowColumnTitle, flowEdges, flowItems, FlowMemory, layoutFlow, type FlowLayout } from './layout/flow'
import type { SiblingEdge } from './layout/order'
import { OrderMemory } from './layout/orderMemory'
import { boardTokens, frameChrome } from './layout/tokens'
import {
  boundaryStubs, fanSlots, FOLD, foldIntoDecks, foldStubs, LINEAGE_KEY, lineFrontier, LineMemory, linkTypesOf, portCounts, presentLines, siblingLinks, TOP,
  type BoardLine, type PortCounts,
} from './model/lines'
import { crossings } from './model/figures'
import { overviewBlocks, type OverviewBlock } from './model/overview'
import { planIsDone, revealCamera, revealPlan } from './model/reveal'
import type { VisibleTree } from './model/types'
import { buildVisibleTree, isDrawable, isRevealOnly, stableOrder } from './model/visibleModel'
import { useBoardReveal } from './useBoardReveal'
import { LANDED_NOWHERE, type RevealOutcome, type RevealSearchHit } from '@/hooks/useRevealSearchHit'
import { HeaderSearch } from '@/components/canvas/context-view/header/HeaderSearch'
import { SearchMapPanel } from '@/components/canvas/search/SearchMapPanel'
import { ViewRowSearchContext, ViewSearchSessionContext } from '@/components/canvas/search/session/ViewSearchSessionContext'
import { useViewSearchSessionController, type ViewSearchSession } from '@/components/canvas/search/session/useViewSearchSessionController'
import { useSearchStore } from '@/store/searchStore'
import type { AncestorRef } from '@/types/search'
import type { LayerAssignmentEntry, ViewLayerConfig } from '@/types/schema'
import { BoardMatches, BoardMatchesContext, hiddenMatches } from './state/boardMatches'
import { setScopeCondition, type ScopeCondition } from '@/components/canvas/search/panel/predicateComposition'
import { RemoteGraphProvider } from '@/providers/RemoteGraphProvider'
import type { GraphNode } from '@/providers/GraphDataProvider'
import { StructurePanel, type NavigatorSearch, type StructurePanelProps } from './navigator/StructurePanel'
import { BoardFocus, BoardFocusContext } from './state/boardFocus'
import { BoardPorts, BoardPortsContext } from './state/boardPorts'
import { BoardView, BoardViewContext } from './state/boardView'
import { arrangementOf, forgetMine, readMine, sameBoard, sanitizeArrangement, writeMine, type Camera } from './state/arrangement'
import { createExplorerStore, directionOf, ExplorerStoreContext, KEPT_PER_CONTAINER, keptIndex, pinKey, WINDOW, useExplorer, useExplorerApi } from './state/explorerStore'
import { NODE_TYPE, newFlowCache, STUBS_PER_SIDE, toFlowNodes, toStubNodes, type BoardNode } from './toFlow'
import { geometryCheck } from './layout/geometryCheck'
import { PROBES, probe } from '@/lib/probes'

export function GraphExplorerCanvas({ className }: { className?: string }) {
  const viewId = useActiveView()?.id ?? 'none'
  // One board per view: the router does not remount between two Graph views.
  return <ExplorerHost key={viewId} className={className} />
}

function ExplorerHost({ className }: { className?: string }) {
  const view = useActiveView()
  const userId = useAuthStore((s) => s.user?.id ?? null)
  // The reader's own arrangement of this view, else the view's default, else the top level.
  const [start] = useState(() => (view ? readMine(userId, view.id) : null) ?? sanitizeArrangement(view?.layout?.graphArrangement))
  const [store] = useState(() => createExplorerStore(start))
  return (
    <ExplorerStoreContext.Provider value={store}>
      <ExplorerCanvas className={className} start={start} userId={userId} />
    </ExplorerStoreContext.Provider>
  )
}

const EMPTY_SET: ReadonlySet<string> = new Set()
/** The board places no hit by hand: every search is the whole graph's. */
const NO_ASSIGNMENTS: Record<string, LayerAssignmentEntry> = {}
const NO_MATCHES: ReadonlyMap<string, number> = new Map()
/** The most hits not loaded the navigator lists (the results beside the board list them all). */
const NAV_FOUND_MAX = 500
const NO_LINKS: readonly SiblingEdge[] = []
const NO_PORTS: ReadonlyMap<string, PortCounts> = new Map()
const WINDOW_MAX = { frame: WINDOW.frameMax, rows: WINDOW.rowsMax }
/** A link's stroke: round dots, never mistaken for a roll-up's dashes or a dashed lineage type. */
const LINK_DASH = '1 5'
/** The order memory's key for Flow's one layering of the whole board. */
const FLOW_KEY = '__flow__'

/** Where an entity is on the board — in Flow, an open container (drawn as what it holds) is where
 *  the first card drawn out of it is. */
function boxOf(layout: BoardLayout, tree: VisibleTree, id: string): Box | undefined {
  const own = layout.absolute.get(id)
  if (own) return own
  for (const kid of tree.children.get(id) ?? []) {
    const box = boxOf(layout, tree, kid)
    if (box) return box
  }
  return undefined
}
const NO_IDS: readonly string[] = []
/** Entities outside a scope its lineage is asked about, at most. */
const MAX_BOUNDARY = 200
/** The board holds still this long before its lineage is asked about. */
const LINEAGE_SETTLE_MS = 250
/** The links read between top-level entities: of the first this many, at most this many links. */
const TOP_LINKS_MAX = 2000
const TOP_LINKS_LIMIT = 5000
/** The reader's own arrangement saves this long after they last changed the board. */
const SAVE_MS = 800
/** A restored board's open containers load this many first pages per request, and at most this
 *  many in all (past it, they open as the reader opens them). */
const RESTORE_BATCH = 50
const RESTORE_MAX = 300
/** The cards the board draws at most: Open level stops there (the rest is a Focus inside away). */
const DRAW_MAX = 4_000
/** How deep its searches reach below the view's roots: the board drills in as deep as the data
 *  goes, past the view's stored depth (a display default of the older canvases), which the server
 *  holds to when a canvas does not ask. */
const SEARCH_MAX_DEPTH = 64
/** Going to an entity gives the board this long to draw it before focusing inside what holds it,
 *  and the camera stays on it this long after (while what was opened settles), unless the reader
 *  moves it. */
const REVEAL_GIVE_UP_MS = 2000
const REVEAL_FOLLOW_MS = 3000

/** An entity the board is going to: the path it was asked along (else as loaded), and who waits to
 *  hear where the reader landed. */
interface PendingReveal {
  id: string
  path?: readonly string[]
  landed?: (outcome: RevealOutcome) => void
}

/** What an entity is called on the board, for a note about where a reveal landed. */
const nameOf = (node: LineageNode | undefined, id: string) => String(node?.data?.label ?? id)

function ExplorerCanvas({ className, start, userId }: { className?: string; start: GraphArrangement | null; userId: string | null }) {
  const isSchemaReady = useViewSchemaIsReady()
  const activeView = useActiveView()
  const provider = useGraphProvider()
  const { notify } = useAppNotifications()
  const explorer = useExplorerApi()
  const arrangement = useExplorer((s) => s.arrangement)
  const direction = useExplorer(directionOf)
  const expanded = useExplorer((s) => s.expanded)
  const windows = useExplorer((s) => s.windows)
  const scope = useExplorer((s) => s.scope)
  const kept = useExplorer((s) => s.kept)
  const keptMap = useMemo(() => keptIndex(kept), [kept])

  // ── What is loaded ──────────────────────────────────────────────
  const nodes = useCanvasStore((s) => s.nodes)
  const edges = useCanvasStore((s) => s.edges)
  const childPaging = useCanvasStore((s) => s.childPaging)
  const hydrationPhase = useCanvasStore((s) => s.hydrationPhase)
  const selectNode = useCanvasStore((s) => s.selectNode)
  const clearSelection = useCanvasStore((s) => s.clearSelection)
  const drawerEdge = useCanvasStore((s) => s.drawerEdge)
  const nodeDrawerOpen = useCanvasStore((s) => !!s.drawerNodeId || !!s.drawerNodeIds)
  const containmentTypes = useViewContainmentEdgeTypes()
  const hierarchy = useViewEntityTypeHierarchyMap()
  const entityTypes = useViewEntityTypes()
  // The view's other relationship types (links): loaded with every page beside lineage, and drawn
  // per type at whatever level is open.
  const lineageTypes = useViewLineageEdgeTypes()
  const relationshipTypes = useViewRelationshipTypes()
  const linkTypesKey = linkTypesOf(
    activeView?.content?.visibleRelationshipTypes, relationshipTypes.map((r) => r.id), lineageTypes, containmentTypes,
  ).join('\u0000')
  const linkTypes = useMemo(() => (linkTypesKey ? linkTypesKey.split('\u0000') : []), [linkTypesKey])
  const hydration = useGraphHydration({ extraEdgeTypes: linkTypes })
  const { loadChildren, loadChildrenBatch, cancelChildLoad, loadingNodes, failedNodes, exhaustedParents } = hydration
  const feed = useExplorerTopLevelFeed()

  const nodeIndex = useMemo(() => nodeIndexOf(nodes), [nodes])
  const containment = useMemo(() => containmentIndexOf(edges, containmentTypes), [edges, containmentTypes])
  const canContain = useCallback((t: string) => hierarchy[t]?.canContain ?? [], [hierarchy])
  const pagerHasMore = useCallback((id: string) => {
    if (exhaustedParents.has(id)) return false
    return childPaging[id]?.hasMore
  }, [exhaustedParents, childPaging])

  // ── What the board shows ───────────────────────────────────────
  const topLevelCount = useMemo(() => {
    let n = 0
    for (const node of nodes) if (!containment.parentEdgeOf.has(node.id) && !isRevealOnly(node)) n++
    return n
  }, [nodes, containment])
  const scopeRootId = scope.length > 0 ? scope[scope.length - 1] : null
  // What the top of the board has not loaded: the top level's next pages, or — focused inside a
  // container — its children not loaded yet.
  const scopeTotal = scopeRootId ? (nodeIndex.get(scopeRootId)?.data?.childCount as number | undefined) : undefined
  const scopeLoaded = scopeRootId ? childrenOf(containment, scopeRootId).length : 0
  const scopeMore = scopeRootId ? pagerHasMore(scopeRootId) ?? (scopeTotal != null && scopeTotal > scopeLoaded) : false
  const hasTopMore = scopeRootId ? scopeMore && scopeLoaded > 0 : feed.viewId === activeView?.id && feed.hasMore
  const topHidden = scopeRootId
    ? (scopeTotal != null ? Math.max(0, scopeTotal - scopeLoaded) || null : null)
    : feed.total != null ? Math.max(0, feed.total - topLevelCount) || null : null
  const topMore = useMemo(() => (hasTopMore ? { hidden: topHidden } : undefined), [hasTopMore, topHidden])
  const visible = useMemo(() => probe.time('board.visible', () => buildVisibleTree({
    nodes, nodeIndex, containment, expanded, windows,
    loading: loadingNodes ?? EMPTY_SET, failed: failedNodes ?? EMPTY_SET, pagerHasMore,
    scopeRootId, canContain, frameWindow: WINDOW.frame, rowsWindow: WINDOW.rows, topMore,
    windowMax: WINDOW_MAX, kept: keptMap,
  })), [nodes, nodeIndex, containment, expanded, windows, loadingNodes, failedNodes, pagerHasMore, scopeRootId, canContain, topMore, keptMap])

  // ── Lineage ────────────────────────────────────────────────────
  const isContainment = useViewIsContainmentEdge()
  // Lineage (rolled up across levels) and links (the view's other types, drawn as loaded).
  const { relationships, linkEdges } = useMemo(() => {
    const linked = new Set(linkTypes)
    const lineage: LineageEdge[] = []
    const others: LineageEdge[] = []
    for (const e of edges) {
      const type = normalizeEdgeType(e)
      if (isContainment(type)) continue
      if (linked.has(type)) others.push(e)
      else lineage.push(e)
    }
    return { relationships: lineage, linkEdges: others }
  }, [edges, isContainment, linkTypes])
  // Focused inside a container, the rest of the graph as loaded: the entities beside the scope and
  // beside each container above it (the top level's included).
  const boundary = useMemo(() => {
    if (scope.length === 0) return NO_IDS
    const inPath = new Set(scope)
    const out: string[] = []
    const add = (ids: readonly string[]) => {
      for (const id of ids) if (!inPath.has(id) && isDrawable(id, nodeIndex.get(id))) out.push(id)
    }
    // Nearest first — the siblings of each container on the path, innermost out — then the top
    // level, so a full top level never crowds out what lies right beside the scope.
    for (const id of [...scope.slice(0, -1)].reverse()) add(childrenOf(containment, id))
    add(nodes.filter((n) => !containment.parentEdgeOf.has(n.id)).map((n) => n.id))
    return [...new Set(out)].slice(0, MAX_BOUNDARY)
  }, [scope, nodes, containment, nodeIndex])
  const frontier = useMemo(() => ({ ...lineFrontier(visible), boundary }), [visible, boundary])
  const { aggregatedEdges, fetchAggregated } = useAggregatedLineage({ granularity: null })
  const { holderEdges, fetchHolders } = useHolderRollups(null)
  const lineageVersion = useAggregatedEdgesCacheVersion(provider?.scopeKey)
  // Asked once the board holds still; `answered` names the board whose lineage has landed.
  const askKey = `${lineageVersion}|${frontier.rows.join(',')}|${frontier.holders.join(',')}|${boundary.join(',')}`
  const [answered, setAnswered] = useState<string | null>(null)
  const asking = useRef<string | null>(null)
  const cells = useMemo(() => {
    const out: AggregatedEdgeInfo[] = []
    for (const s of aggregatedEdges.values()) if (s.state === 'collapsed') out.push(s.aggregated)
    for (const [id, c] of holderEdges) if (!aggregatedEdges.has(id)) out.push(c)
    return out
  }, [aggregatedEdges, holderEdges])
  const parentOf = useCallback((id: string) => containment.parentEdgeOf.get(id)?.source, [containment])
  // Remembered between changes: lines that come out the same keep their objects, and a projection
  // that comes out the same is the last one — nothing drawn from it draws again.
  const [lineMemory] = useState(() => new LineMemory())
  const projection = useMemo(() => {
    probe.set('lines.input', relationships.length)
    probe.set('lines.cells', cells.length)
    return probe.time('board.lines', () => lineMemory.project({ tree: visible, parentOf, relationships, cells, frontier, links: linkEdges }))
  }, [lineMemory, visible, parentOf, relationships, cells, frontier, linkEdges])
  // The top level arrives without relationships (its pages carry entities alone): the links between
  // its loaded entities are read once, when it holds still. Pages below bring their own.
  const topIds = useMemo(
    () => nodes.filter((n) => !containment.parentEdgeOf.has(n.id) && isDrawable(n.id, n)).map((n) => n.id),
    [nodes, containment])
  const topKey = topIds.join('\u0000')
  useEffect(() => {
    if (!provider || linkTypes.length === 0 || topIds.length < 2) return
    let cancelled = false
    const timer = setTimeout(() => {
      provider.getEdgesBetween(topIds.slice(0, TOP_LINKS_MAX), linkTypes, TOP_LINKS_LIMIT)
        .then((found) => { if (!cancelled && found.length > 0) useCanvasStore.getState().addGraph([], found.map(toCanvasEdge)) })
        .catch((e) => console.warn('[graph] links between the top level could not be read', e))
    }, LINEAGE_SETTLE_MS)
    return () => { cancelled = true; clearTimeout(timer) }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- topKey: the top level's ids, by value
  }, [provider, linkTypes, topKey])
  // The legend's filter, per person and view: lineage shown or hidden whole, each link type alone.
  const visibility = useConnectionVisibility(activeView?.id ?? '')
  const hiddenTypes = visibility.hiddenTypes
  // The edge chips past what a side holds fold into one, their lines kept.
  const folding = useMemo(() => foldStubs(projection.lines, STUBS_PER_SIDE), [projection])
  const drawn = useMemo(() => [
    ...(hiddenTypes.has(LINEAGE_KEY) ? [] : folding.lines),
    ...projection.links.filter((l) => !hiddenTypes.has(l.types[0])),
  ], [projection, folding, hiddenTypes])
  // Each drawn end's ports — and, per open container, the flows crossing its edge (a summary card's
  // figures), under `crossing:{id}`.
  const ports = useMemo(() => {
    if (hiddenTypes.has(LINEAGE_KEY)) return NO_PORTS
    const out = new Map(portCounts(projection))
    for (const [id, c] of crossings(drawn, (n) => visible.items.get(n)?.parentId)) {
      out.set(`crossing:${id}`, { in: c.in, out: c.out, beyondIn: 0, beyondOut: 0 })
    }
    return out
  }, [projection, hiddenTypes, drawn, visible])
  // A container's children read in their lineage's direction, and keep that order once it settles.
  const links = useMemo(() => siblingLinks(projection.lines, visible), [projection, visible])
  const [orderMemory] = useState(() => new OrderMemory())
  // Bumped by Tidy up: containers re-sort by their lineage as it is now.
  const [tidyEpoch, setTidyEpoch] = useState(0)
  const lineageSettled = answered === askKey
  const siblingEdges = useCallback(
    (container: string | null, kids: readonly string[]) =>
      orderMemory.edgesFor(container ?? TOP, kids, links.get(container ?? TOP) ?? NO_LINKS, lineageSettled),
    // eslint-disable-next-line react-hooks/exhaustive-deps -- tidyEpoch: a Tidy up re-orders by the lineage the memory forgot
    [orderMemory, links, lineageSettled, tidyEpoch])
  const pins = useExplorer((s) => s.pins.nested)

  const density = usePreferencesStore((s) => s.canvasDensity) ?? 'comfortable'
  const persona = usePersonaMode()
  const showIds = usePreferencesStore((s) => s.showCanvasEntityIds) ?? true
  const showMinimap = usePreferencesStore((s) => s.showMinimap)
  const showGrid = usePreferencesStore((s) => s.showGrid)
  const tokens = useMemo(
    () => boardTokens(density, { idLine: persona === 'technical' && showIds, pathLine: arrangement === 'flow' }),
    [density, persona, showIds, arrangement])

  // Flow: every card in one lineage layering, held in place while its lineage lands.
  const [flowMemory] = useState(() => new FlowMemory())
  const flowLinks = useMemo(() => {
    if (arrangement !== 'flow') return NO_LINKS
    const { items } = flowItems(visible)
    return orderMemory.edgesFor(FLOW_KEY, items, flowEdges(projection.lines, new Set(items)), lineageSettled)
  }, [arrangement, visible, projection, orderMemory, lineageSettled])

  // Tree: what a row's deck never folds away — the selection, and the cards the reader took out of
  // a deck (for this visit).
  const selectedForRows = useCanvasStore((s) => s.selectedNodeIds)
  const [unfolded, setUnfolded] = useState<ReadonlySet<string>>(EMPTY_SET)
  const featured = useMemo(
    () => (arrangement === 'tree' ? new Set([...selectedForRows, ...unfolded]) : EMPTY_SET),
    [arrangement, selectedForRows, unfolded])
  const [layoutCache] = useState(newLayoutCache)
  const layout = useMemo<BoardLayout & Partial<Pick<FlowLayout, 'groups' | 'columns' | 'grid'>>>(
    () => probe.time('board.layout', () => arrangement === 'flow'
      ? layoutFlow({ tree: visible, tokens, edges: flowLinks, memory: flowMemory, settled: lineageSettled })
      : layoutBoard(arrangement, {
        tree: visible, tokens, direction, siblingEdges, pins, scopeRootId,
        cache: arrangement === 'nested' ? layoutCache : undefined,
        featured,
      })),
    [arrangement, visible, tokens, direction, siblingEdges, pins, scopeRootId, layoutCache, flowLinks, flowMemory, lineageSettled, featured])
  // For the harness: each Flow card's run (the container it is drawn out of).
  useEffect(() => {
    if (PROBES) (window as unknown as { __gxFlow?: unknown }).__gxFlow = layout.groups && { groups: [...layout.groups] }
  }, [layout])
  // For the harness (scripts/graph-shot.mjs): how long the last layout took, and whether the
  // board's lineage has landed (a container's children re-sort once when it does).
  useEffect(() => {
    if (PROBES) (window as unknown as { __gxLayoutMs?: number }).__gxLayoutMs = layout.elapsedMs
  }, [layout])
  useEffect(() => {
    if (PROBES) (window as unknown as { __gxLineageSettled?: boolean }).__gxLineageSettled = lineageSettled
  }, [lineageSettled])

  const [flowCache] = useState(newFlowCache)
  const stubs = useMemo(
    () => boundaryStubs(folding.lines).map((st) => (st.entity === FOLD ? { ...st, folded: folding.folded.get(st.side) } : st)),
    [folding])
  const flowNodes = useMemo(() => {
    const board = probe.time('board.toFlow', () => toFlowNodes(visible, layout, arrangement, direction, flowCache))
    probe.set('board.nodes', board.length)
    return stubs.length === 0 ? board : [...board, ...toStubNodes(stubs, layout, tokens)]
  }, [visible, layout, arrangement, direction, flowCache, stubs, tokens])
  // An entity's type colour (the tree's branches shade from a parent's to its child's).
  const typeColorOf = useCallback((id: string) => {
    const type = String(nodeIndex.get(id)?.data?.type ?? '')
    return entityTypes.find((et) => et.id === type)?.visual?.color ?? generateColorFromType(type)
  }, [nodeIndex, entityTypes])
  // The tree's branches and lanes, each lane named for the type most of its cards are.
  const structure = useMemo<StructureLayerProps | undefined>(() => (
    arrangement === 'tree' && layout.rows && layout.lanes
      ? { rows: layout.rows, lanes: layout.lanes, levelGap: tokens.levelGap, foldedTo: layout.foldedTo, colorOf: typeColorOf }
      : undefined
  ), [arrangement, layout, tokens, typeColorOf])
  const namedLanes = useMemo<NamedLane[]>(() => {
    if (!structure) return []
    const byDepth = new Map<number, Map<string, number>>()
    for (const item of visible.items.values()) {
      if (item.kind !== 'entity') continue
      const type = String(nodeIndex.get(item.id)?.data?.type ?? '')
      const counts = byDepth.get(item.depth) ?? new Map<string, number>()
      counts.set(type, (counts.get(type) ?? 0) + 1)
      byDepth.set(item.depth, counts)
    }
    return structure.lanes.map((lane) => {
      const counts = [...(byDepth.get(lane.depth) ?? new Map<string, number>())]
      const type = counts.sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : 1))[0]?.[0] ?? ''
      const et = entityTypes.find((e) => e.id === type)
      return { ...lane, label: et?.pluralName ?? (et?.name ? `${et.name}s` : type) }
    })
  }, [structure, visible, nodeIndex, entityTypes])
  // For the harness: the tree's lanes and what hangs from each open card.
  useEffect(() => {
    if (PROBES) (window as unknown as { __gxTree?: unknown }).__gxTree = structure && { lanes: structure.lanes, rows: [...structure.rows], decks: [...(layout.decks?.keys() ?? [])] }
  }, [structure, layout])

  // An entity's menu, opened from somewhere other than its own node (a level named in an island's
  // tab); set once the canvas's interactions exist, below.
  const openMenu = useRef<BoardActions['openMenu']>(() => {})

  // What handlers read: always the latest, never a re-created callback.
  const latest = useRef({ visible, layout, containment, nodeIndex, loadingNodes, pagerHasMore, loadChildren, cancelChildLoad, frontier })
  useLayoutEffect(() => {
    latest.current = { visible, layout, containment, nodeIndex, loadingNodes, pagerHasMore, loadChildren, cancelChildLoad, frontier }
  })

  // Ask about the board's lineage once it holds still: the roll-ups among its frontier (the pair
  // ledger asks only what changed), and of the frontier and the holders with the holders (so two
  // "+N more" tiles meet) and with what lies outside the scope.
  useEffect(() => {
    const { frontier: f } = latest.current
    if (f.rows.length === 0) return
    const timer = setTimeout(() => {
      asking.current = askKey
      void Promise.allSettled([
        fetchAggregated(f.rows, f.rows),
        fetchHolders([...f.rows, ...f.holders], [...f.holders, ...(f.boundary ?? [])]),
      ])
        .then(() => { if (asking.current === askKey) setAnswered(askKey) })
    }, LINEAGE_SETTLE_MS)
    return () => clearTimeout(timer)
  }, [askKey, fetchAggregated, fetchHolders])

  // ── How lines are drawn ────────────────────────────────────────
  const renderMode = usePreferencesStore((s) => s.boardLineMode)
  const setBoardLineMode = usePreferencesStore((s) => s.setBoardLineMode)
  const lineBudget = usePreferencesStore((s) => s.autoStubThreshold)
  const lineWeight = usePreferencesStore((s) => s.lineWeight)
  const lineMotion = usePreferencesStore((s) => s.lineageMotion)
  const showDirection = usePreferencesStore((s) => s.showEdgeDirection)
  const selectedIds = useCanvasStore((s) => s.selectedNodeIds)
  // Tree: a line to a card a row folded away meets its deck.
  const onBoard = useMemo(() => (layout.foldedTo ? foldIntoDecks(drawn, layout.foldedTo) : drawn), [drawn, layout])
  const presented = useMemo(
    () => presentLines(onBoard, renderMode, lineBudget, selectedIds),
    [onBoard, renderMode, lineBudget, selectedIds])
  const slots = useMemo(() => fanSlots(onBoard), [onBoard])
  // A line at rest wears its main type's colour and stroke style (a roll-up's dash over it; a
  // link's dots), resolved once per type on the board.
  const lineTypes = useMemo(
    () => [...new Set([...projection.lines, ...projection.links].map((l) => l.types[0] ?? 'AGGREGATED'))].sort().join('\u0000'),
    [projection])
  const typeLooks = useMemo(() => new Map(lineTypes.split('\u0000').map((type) => {
    const def = getEdgeTypeDefinition(type, relationshipTypes, containmentTypes)
    const declared = relationshipTypes.find((r) => r.id.toUpperCase() === type)
    return [type, { color: def.color, strokeStyle: def.strokeStyle, label: declared?.name ?? def.label, oneWay: !declared?.bidirectional }] as const
  })), [lineTypes, relationshipTypes, containmentTypes])
  const look = useCallback((line: BoardLine): LineLook => {
    const def = typeLooks.get(line.types[0] ?? 'AGGREGATED')
    const color = def?.color ?? 'rgb(148 163 184)'
    if (line.kind === 'link') return { color, dash: LINK_DASH, arrow: def?.oneWay ?? true, label: def?.label }
    return { color, dash: edgeDashArray(line.rollup, def?.strokeStyle) }
  }, [typeLooks])
  // The legend: what is on the board — lineage, and each link type — whether shown or not.
  const legendRows = useMemo<LegendRow[]>(() => {
    const rows: LegendRow[] = []
    const lineageWeight = projection.lines.reduce((sum, l) => sum + l.weight, 0)
    if (lineageWeight > 0) rows.push({ key: LINEAGE_KEY, label: 'Lineage', color: 'rgb(var(--nx-accent-lineage-rgb))', dash: 'none', arrow: true, count: lineageWeight })
    const byType = new Map<string, number>()
    for (const l of projection.links) byType.set(l.types[0], (byType.get(l.types[0]) ?? 0) + l.weight)
    for (const [type, count] of [...byType].sort((a, b) => (a[0] < b[0] ? -1 : 1))) {
      const def = typeLooks.get(type)
      rows.push({ key: type, label: def?.label ?? type, color: def?.color ?? 'rgb(148 163 184)', dash: LINK_DASH, arrow: def?.oneWay ?? true, count })
    }
    return rows
  }, [projection, typeLooks])
  // The board from far away: a block per entity at the top of the board (Islands), per level (Tree),
  // per column (Flow), counting the lines drawn.
  const overview = useMemo(() => overviewBlocks({
    arrangement, tree: visible, layout, lines: onBoard,
    laneTitle: (depth) => namedLanes.find((l) => l.depth === depth)?.label ?? `Level ${depth + 1}`,
    columnTitle: flowColumnTitle,
  }), [arrangement, visible, layout, onBoard, namedLanes])
  const overviewColor = useCallback(
    (b: OverviewBlock) => (b.entity ? typeColorOf(b.entity) : 'rgb(var(--nx-accent-lineage-rgb))'),
    [typeColorOf])
  // A click on a line opens what it stands for, resolved now: a line's id does not outlive the next
  // open or close.
  const onLineClick = useCallback((line: BoardLine) => {
    const { edges: storeEdges, openEdgeDrawer } = useCanvasStore.getState()
    openEdgeDrawer(targetFromLine({
      id: line.id, source: line.sourceEntity, target: line.targetEntity, types: line.types, edgeCount: line.weight,
      data: { members: line.members },
    }, (id) => storeEdges.find((e) => e.id === id)))
  }, [])
  // Tree: lines between its lanes, or back along one, run through the gaps between lanes.
  const treeRouting = useMemo<TreeRouting | undefined>(() => (
    arrangement === 'tree' && layout.lanes
      ? {
        lanes: layout.lanes,
        extents: layout.extents,
        // A deck sits in the lane below the card its row hangs from.
        depthOf: (id) => {
          const deck = layout.decks?.get(id)
          if (!deck) return visible.items.get(id)?.depth
          return deck.parent ? (visible.items.get(deck.parent)?.depth ?? -1) + 1 : 0
        },
      }
      : undefined
  ), [arrangement, layout, visible])
  // Calm at rest. Islands and Tree: a line between siblings — in one island, along one row (forward:
  // a line back along a row takes the gaps between lanes) — reads as usual; any other line leaves
  // its island or its row and crosses the board, so at rest it stays quiet (faint, thin) and never
  // reads as the board's structure. Pointed at or selected, every line is drawn in full. (Flow's
  // lines are its story: none is quiet.)
  const quietLines = useMemo<ReadonlySet<string> | undefined>(() => {
    if (arrangement === 'flow') return undefined
    const holderOf = (node: string) => layout.decks?.get(node)?.parent ?? visible.items.get(node)?.parentId ?? null
    const xOf = (node: string) => layout.absolute.get(node)?.x ?? 0
    const back = (l: BoardLine) => arrangement === 'tree' && xOf(l.target.node) <= xOf(l.source.node)
    const picked = new Set(selectedIds)
    return new Set(presented.shown
      .filter((l) => (holderOf(l.source.node) !== holderOf(l.target.node) || back(l))
        && !picked.has(l.sourceEntity) && !picked.has(l.targetEntity))
      .map((l) => l.id))
  }, [arrangement, presented, layout, visible, selectedIds])
  const lineLayer = useMemo<LineLayerProps>(() => ({
    shown: presented.shown,
    quiet: quietLines,
    fan: renderMode === 'click' || !presented.budgeted ? null : lineBudget,
    look,
    weight: lineWeight,
    showDirection,
    moveAtRest: lineMotion === 'all',
    slots,
    tree: treeRouting,
    onLineClick,
  }), [presented, quietLines, renderMode, lineBudget, look, lineWeight, showDirection, lineMotion, slots, treeRouting, onLineClick])

  // What lights when the reader points: every line, the selection, the reader's motion.
  const [focus] = useState(() => new BoardFocus())
  useEffect(() => { focus.setLines(onBoard) }, [focus, onBoard])
  const [boardPorts] = useState(() => new BoardPorts())
  useEffect(() => { boardPorts.set(ports) }, [boardPorts, ports])
  useEffect(() => { focus.select(selectedIds) }, [focus, selectedIds])
  // What holds what, for where the reader is: as loaded — a tile or a skeleton, the container it
  // stands in.
  const focusParentOf = useCallback(
    (id: string) => containment.parentEdgeOf.get(id)?.source ?? visible.items.get(id)?.parentId ?? undefined,
    [containment, visible])
  useEffect(() => { focus.setParents(focusParentOf) }, [focus, focusParentOf])
  useEffect(() => { focus.configure(lineMotion, renderMode !== 'click') }, [focus, lineMotion, renderMode])
  // For the harness's hover budget: the focus store, to count what a hover notifies.
  useEffect(() => {
    if (PROBES) (window as unknown as { __gxFocus?: BoardFocus }).__gxFocus = focus
  }, [focus])

  // ── The camera ─────────────────────────────────────────────────
  const [rf, setRf] = useState<ReactFlowInstance<BoardNode, Edge> | null>(null)
  // For the scale harness (scripts/graph-scale.mjs): the no-overlap gate over what React Flow
  // draws (and, settled, that it draws exactly where the layout put it), a sampler for glides, and
  // a promise that the board has settled — no page in flight, no glide, lineage landed.
  useEffect(() => {
    if (!PROBES || !rf) return
    const w = window as unknown as Record<string, unknown>
    const drawn = () => {
      const nested = explorer.getState().arrangement === 'nested'
      return {
        nested,
        nodes: rf.getNodes().map((n) => {
          const at = rf.getInternalNode(n.id)?.internals.positionAbsolute ?? n.position
          return { id: n.id, parent: nested ? n.parentId ?? null : null, x: at.x, y: at.y, w: n.width ?? 0, h: n.height ?? 0 }
        }),
      }
    }
    const gliding = () => (window as unknown as { __gxProbe?: { get(k: string): unknown } }).__gxProbe?.get('glide.active') === true
    const settledNow = () => w.__gxLineageSettled === true && (latest.current.loadingNodes?.size ?? 0) === 0 && !gliding()
    w.__gxCheck = () => {
      const { nested, nodes } = drawn()
      return geometryCheck(nodes, { nested, expected: settledNow() ? latest.current.layout.absolute : undefined })
    }
    w.__gxSample = (ms: number) => new Promise((resolve) => {
      let frames = 0
      let worst = 0
      const until = performance.now() + ms
      const tick = () => {
        const { nested, nodes } = drawn()
        worst = Math.max(worst, geometryCheck(nodes, { nested }).count)
        frames += 1
        if (performance.now() < until) requestAnimationFrame(tick)
        else resolve({ frames, worst })
      }
      requestAnimationFrame(tick)
    })
    w.__gxSettled = (timeoutMs = 20_000) => new Promise((resolve) => {
      const until = performance.now() + timeoutMs
      // Settled for two checks in a row: a page can land between frames.
      let calm = 0
      const poll = () => {
        calm = settledNow() ? calm + 1 : 0
        if (calm >= 2) resolve(true)
        else if (performance.now() > until) resolve(false)
        else setTimeout(poll, 50)
      }
      poll()
    })
  }, [rf, explorer])
  // Opening or closing a card keeps it still on screen: the camera follows it by however far the
  // layout moved it, in the same glide (in Flow, an open container is where its first card is) —
  // on the cards' own curve, in a straight line, so it never drifts against them. A switch of
  // arrangement keeps one card still the same way, through the longer morph.
  const anchor = useRef<{ id: string; before: Box; morph?: boolean } | null>(null)
  // Going to an entity (below): the one asked for, until the board draws it — and once there, the
  // camera keeps it where it put it while the board settles around it.
  const pendingReveal = useRef<PendingReveal | null>(null)
  const following = useRef<{ id: string; box: Box; zoom: number; until: number } | null>(null)
  useLayoutEffect(() => {
    const a = anchor.current
    if (!a || !rf) return
    anchor.current = null
    const after = boxOf(layout, visible, a.id)
    if (!after) return
    const dx = after.x - a.before.x
    const dy = after.y - a.before.y
    if (dx === 0 && dy === 0) return
    const vp = rf.getViewport()
    void rf.setViewport(
      { x: vp.x - dx * vp.zoom, y: vp.y - dy * vp.zoom, zoom: vp.zoom },
      { duration: reducedMotion() ? 0 : a.morph ? MORPH_MS : TWEEN_MS, ease: easeOut, interpolate: 'linear' },
    )
  }, [layout, visible, rf])
  // The first board of a view is framed once — and once more when its lineage first lands and
  // re-sorts it, unless the reader has moved the camera by then. After that the camera moves only
  // when asked.
  const framed = useRef(false)
  // A restored board comes back where the reader left it, and is not framed again.
  const reframed = useRef(!!start?.viewport)
  const cameraTouched = useRef(false)
  const camera = useRef<Camera | null>(start?.viewport ?? null)
  useEffect(() => {
    if (framed.current || !rf || flowNodes.length === 0) return
    framed.current = true
    const at = start?.viewport
    requestAnimationFrame(() => { void (at ? rf.setViewport(at) : rf.fitView({ padding: 0.12, maxZoom: 1.1 })) })
  }, [rf, flowNodes.length, start])
  useEffect(() => {
    if (reframed.current || !lineageSettled || !rf || !framed.current) return
    reframed.current = true
    // After the re-sort's glide, so the frame is the board's final shape.
    const timer = setTimeout(() => {
      if (!cameraTouched.current) void rf.fitView({ padding: 0.12, maxZoom: 1.1, duration: reducedMotion() ? 0 : 300 })
    }, TWEEN_MS + 40)
    return () => clearTimeout(timer)
  }, [lineageSettled, rf])

  // ── Saving the board ───────────────────────────────────────────
  // The reader's own arrangement saves itself a moment after they last changed the board or moved
  // the camera, and at once when they leave the view or the page. A board that is just what the
  // view opens on (its default, or the top level) keeps no copy: the reader follows the view.
  const viewId = activeView?.id ?? null
  const saveSoon = useRef<(() => void) | null>(null)
  useEffect(() => {
    if (!viewId) return
    let timer: ReturnType<typeof setTimeout> | null = null
    const flush = () => {
      if (timer) clearTimeout(timer)
      timer = null
      const mine = arrangementOf(explorer.getState(), camera.current ?? undefined)
      const view = useSchemaStore.getState().schema?.views.find((v) => v.id === viewId)
      const opensOn = sanitizeArrangement(view?.layout?.graphArrangement) ?? arrangementOf(createExplorerStore().getState())
      if (sameBoard(mine, opensOn)) forgetMine(userId, viewId)
      else writeMine(userId, viewId, mine)
    }
    const schedule = () => {
      if (timer) clearTimeout(timer)
      timer = setTimeout(flush, SAVE_MS)
    }
    const leave = () => { if (timer) flush() }
    const unsubscribe = explorer.subscribe(schedule)
    saveSoon.current = schedule
    window.addEventListener('pagehide', leave)
    return () => {
      unsubscribe()
      window.removeEventListener('pagehide', leave)
      saveSoon.current = null
      leave()
    }
  }, [explorer, userId, viewId])
  const restoring = useRef(!!start && start.expanded.length > 0)
  const restoreBudget = useRef(RESTORE_MAX)
  // What is open but has nothing loaded — past the restore budget, or never asked — loads as it
  // comes into view: whenever the camera rests, and when the board changes, a batch at a time.
  const loadInView = useCallback(() => {
    const L = latest.current
    const board = document.querySelector('[data-testid="graph-board"]')?.getBoundingClientRect()
    if (!rf || !board || restoring.current) return
    const { x, y, zoom } = rf.getViewport()
    const margin = 200 / zoom
    const view = { x0: -x / zoom - margin, y0: -y / zoom - margin, x1: (board.width - x) / zoom + margin, y1: (board.height - y) / zoom + margin }
    const pending: string[] = []
    for (const item of L.visible.items.values()) {
      if (item.kind !== 'entity' || !item.expanded || item.loadedChildren > 0 || item.childCount === 0) continue
      if (item.loading || item.failed || item.empty || L.loadingNodes.has(item.id)) continue
      const b = L.layout.absolute.get(item.id)
      if (!b || b.x > view.x1 || b.x + b.w < view.x0 || b.y > view.y1 || b.y + b.h < view.y0) continue
      pending.push(item.id)
      if (pending.length >= RESTORE_BATCH) break
    }
    if (pending.length > 0) void loadChildrenBatch(pending)
  }, [rf, loadChildrenBatch])
  // What is in view, for the structure navigator's bars: the entities and rows on screen, and the
  // containers they are drawn in — published whenever the camera rests and when the board changes.
  const [boardView] = useState(() => new BoardView())
  const publishInView = useCallback(() => {
    const L = latest.current
    const board = document.querySelector('[data-testid="graph-board"]')?.getBoundingClientRect()
    if (!rf || !board) return
    const { x, y, zoom } = rf.getViewport()
    const view = { x0: -x / zoom, y0: -y / zoom, x1: (board.width - x) / zoom, y1: (board.height - y) / zoom }
    const ids = new Set<string>()
    for (const item of L.visible.items.values()) {
      if (item.kind !== 'entity' && item.kind !== 'row') continue
      const card = L.layout.absolute.get(item.kind === 'row' ? item.parentId : item.id)
      if (!card) continue
      const b = item.kind === 'row' ? { x: card.x, y: card.y + tokens.cardH + item.index * tokens.rowH, w: card.w, h: tokens.rowH } : card
      if (b.x > view.x1 || b.x + b.w < view.x0 || b.y > view.y1 || b.y + b.h < view.y0) continue
      for (let p: string | null = item.id; p && !ids.has(p); p = L.visible.items.get(p)?.parentId ?? null) ids.add(p)
    }
    boardView.set(ids)
  }, [rf, boardView, tokens])
  useEffect(() => {
    const timer = setTimeout(() => { loadInView(); publishInView() }, LINEAGE_SETTLE_MS)
    return () => clearTimeout(timer)
  }, [visible, layout, loadInView, publishInView])

  const onMoveEnd = useCallback((event: MouseEvent | TouchEvent | null, viewport: Camera) => {
    camera.current = viewport
    if (event) saveSoon.current?.()
    loadInView()
    publishInView()
  }, [loadInView, publishInView])

  // A restored board's open containers load their first pages, level by level, until what it
  // has open is drawn (or the budget is spent); then opening is the reader's again.
  useEffect(() => {
    if (!restoring.current) return
    const pending: string[] = []
    for (const item of visible.items.values()) {
      if (item.kind !== 'entity' || !item.expanded || item.loadedChildren > 0) continue
      if (item.loading || item.failed || item.childCount === 0) continue
      pending.push(item.id)
      if (pending.length >= RESTORE_BATCH) break
    }
    if (pending.length > 0 && restoreBudget.current > 0) {
      restoreBudget.current -= pending.length
      void loadChildrenBatch(pending)
    } else if (hydrationPhase === 'complete' && (loadingNodes?.size ?? 0) === 0) {
      restoring.current = false
    }
  }, [visible, loadChildrenBatch, hydrationPhase, loadingNodes])

  // ── The view's default arrangement ─────────────────────────────
  const libraryBranchId = useEffectiveBranchId(activeView?.workspaceId ?? '', activeView?.dataSourceId ?? null, viewId)
  useViewLibrary(viewId, libraryBranchId)
  const canEditView = useLibraryCanEdit()
  const inDraft = useIsDraftMode()
  const viewDefault = useMemo(() => sanitizeArrangement(activeView?.layout?.graphArrangement), [activeView])
  const board = useExplorer((s) => s)
  const atDefault = useMemo(() => (viewDefault ? sameBoard(arrangementOf(board), viewDefault)
    : board.expanded.size === 0 && board.scope.length === 0 && Object.keys(board.windows).length === 0
      && Object.keys(board.pins.nested).length === 0 && Object.keys(board.pins.tree).length === 0), [board, viewDefault])
  const [savingDefault, setSavingDefault] = useState(false)
  const setDefault = useCallback(async (next: GraphArrangement | null) => {
    if (!viewId) return
    setSavingDefault(true)
    try {
      const saved = await updateViewArrangement(viewId, next)
      useSchemaStore.getState().addOrUpdateView(viewToViewConfig(saved))
      notify('success', next ? 'Saved as this view’s default arrangement.' : 'Cleared this view’s default arrangement.')
    } catch (e) {
      notify('error', `Couldn’t save the view’s default: ${(e as Error).message}`)
    } finally {
      setSavingDefault(false)
    }
  }, [viewId, notify])
  const resetToDefault = useCallback(() => {
    if (!viewId) return
    forgetMine(userId, viewId)
    for (const id of explorer.getState().expanded) cancelChildLoad(id)
    if (viewDefault) {
      explorer.getState().restore(viewDefault)
      restoring.current = viewDefault.expanded.length > 0
      restoreBudget.current = RESTORE_MAX
    } else {
      explorer.getState().restore({ v: 1, arrangement: explorer.getState().arrangement, expanded: [], scope: [], windows: {} })
    }
    if (!rf) return
    const at = viewDefault?.viewport
    requestAnimationFrame(() => { void (at ? rf.setViewport(at, { duration: 300 }) : rf.fitView({ padding: 0.12, maxZoom: 1.1, duration: 300 })) })
  }, [viewId, userId, explorer, viewDefault, cancelChildLoad, rf])
  const saveDefaultWhyNot = !canEditView ? 'Only people who can edit this view set its default'
    : inDraft ? 'Set on the published view: a draft changes the graph, not this'
    : null

  // ── Actions ────────────────────────────────────────────────────
  const loadMoreTopLevel = useCallback(async () => {
    const f = useExplorerTopLevelFeed.getState()
    if (f.loading || !f.hasMore || !provider) return
    f.set({ loading: true })
    try {
      const page = await provider.getTopLevelNodes({ cursor: f.cursor, limit: EXPLORER_TOP_LEVEL_PAGE, includeChildCount: true })
      useCanvasStore.getState().addGraph(page.nodes.map((n) => toCanvasNode(n)), [])
      useExplorerTopLevelFeed.getState().set({ cursor: page.nextCursor ?? null, hasMore: page.hasMore && page.nextCursor != null, loading: false })
    } catch {
      useExplorerTopLevelFeed.getState().set({ loading: false })
      notify('error', 'Couldn’t load more top-level entities. Try again in a moment.')
    }
  }, [provider, notify])

  // ── Arranging by hand ──────────────────────────────────────────
  // A card let go is kept where it was put, inside what holds it (in its content's coordinates).
  const onNodeDrop = useCallback((id: string, at: { x: number; y: number }) => {
    const L = latest.current
    let item = L.visible.items.get(id)
    if (item?.kind !== 'entity') return
    // An island merged with the containers holding only it is moved by its tab: what moves is the
    // chain's outermost level, in what holds that (each pass-through holds its one child at 0,0).
    if (item.chain.length > 0) {
      const head = L.layout.boxes.get(item.chain[0])
      const headItem = L.visible.items.get(item.chain[0])
      if (!head || headItem?.kind !== 'entity') return
      at = { x: head.x + at.x, y: head.y + at.y }
      item = headItem
    }
    const parent = item.parentId ? L.visible.items.get(item.parentId) : undefined
    const chrome = parent?.kind === 'entity' ? frameChrome(parent, tokens) : { header: 0, pad: 0 }
    const holder = item.parentId ?? explorer.getState().scope.at(-1) ?? null
    explorer.getState().pin(pinKey(holder, item.id), { x: Math.round(at.x - chrome.pad), y: Math.round(at.y - chrome.header - chrome.pad) })
  }, [explorer, tokens])
  /** Cards moved by hand back in line, and the order back to the lineage as it is now — in one
   *  container, or across the board. */
  const tidy = useCallback((containerId?: string) => {
    const all = Object.keys(explorer.getState().pins.nested)
    explorer.getState().unpin(containerId ? all.filter((k) => k.startsWith(`${containerId}>`)) : all)
    orderMemory.forget(containerId ? [containerId] : undefined)
    setTidyEpoch((n) => n + 1)
  }, [explorer, orderMemory])

  // ── Focus inside: the board becomes what a container holds ─────
  // The camera dives into the container, then the board re-roots to it and frames what it holds;
  // stepping back out frames the board around the container it came out of.
  /** The containers above an entity, outermost first (as loaded). */
  const pathTo = useCallback((id: string) => {
    const up: string[] = []
    const seen = new Set([id])
    for (let p = latest.current.containment.parentEdgeOf.get(id)?.source; p && !seen.has(p); p = latest.current.containment.parentEdgeOf.get(p)?.source) {
      seen.add(p)
      up.unshift(p)
    }
    return up
  }, [])
  const pendingFrame = useRef<{ pulse?: string } | null>(null)
  const goTo = useCallback((path: readonly string[], opts: { diveInto?: string; pulse?: string } = {}) => {
    const L = latest.current
    const box = opts.diveInto ? L.layout.absolute.get(opts.diveInto) : undefined
    const cameFrom = explorer.getState().scope.at(-1)
    const apply = () => {
      explorer.getState().setScope(path)
      const root = path.at(-1)
      if (root && childrenOf(latest.current.containment, root).length === 0) void latest.current.loadChildren(root)
      pendingFrame.current = { pulse: opts.pulse ?? (cameFrom && !path.includes(cameFrom) ? cameFrom : undefined) }
    }
    // The new board is framed once more when its lineage lands, unless the reader moves first.
    reframed.current = false
    cameraTouched.current = false
    following.current = null
    if (rf && box && !reducedMotion()) {
      void rf.fitBounds({ x: box.x, y: box.y, width: box.w, height: Math.min(box.h, 400) }, { padding: 0.2, duration: 220 })
      setTimeout(apply, 220)
    } else {
      apply()
    }
  }, [explorer, rf])
  // Frame the board a new scope made (and point out the container the reader came out of).
  useEffect(() => {
    const frame = pendingFrame.current
    if (!frame || !rf) return
    pendingFrame.current = null
    requestAnimationFrame(() => {
      void rf.fitView({ padding: 0.12, maxZoom: 1.1, duration: reducedMotion() ? 0 : 320 })
      if (frame.pulse) useCanvasStore.getState().pulseNode(frame.pulse)
    })
  }, [layout, rf])
  // The path a scope names must be loaded to be drawn (a restored board's may not be): each step's
  // container pages until the next step is found — or, when it never is, the board stops at the
  // last step it could reach.
  useEffect(() => {
    if (scope.length === 0) return
    const busy = (id: string) => loadingNodes?.has(id) ?? false
    const done = (id: string) => pagerHasMore(id) === false || (failedNodes?.has(id) ?? false)
    for (let i = 0; i < scope.length; i++) {
      if (nodeIndex.has(scope[i])) continue
      const parent = i > 0 ? scope[i - 1] : null
      if (parent && busy(parent)) return
      if (!parent || done(parent)) { explorer.getState().setScope(scope.slice(0, i)); return }
      void loadChildren(parent)
      return
    }
    const root = scope[scope.length - 1]
    if (childrenOf(containment, root).length === 0 && !busy(root) && !done(root)) void loadChildren(root)
  }, [scope, nodeIndex, containment, loadingNodes, failedNodes, pagerHasMore, loadChildren, explorer])

  // ── Go there: draw an entity, then bring it into view ──────────
  // Back out of the scope as far as needed, open what is closed on the way, widen a window that
  // leaves it out (or, past a window's cap, focus inside) — a step at a time, as each change is
  // drawn — then bring it into view and pulse it. If the board has not drawn it in a while, it
  // focuses inside what holds it.
  /** Where an entity is drawn: its box — a row's strip of its card — or, in Flow, an open
   *  container's cards together. */
  const revealBoxOf = useCallback((id: string): Box | undefined => {
    const L = latest.current
    const item = L.visible.items.get(id)
    if (item?.kind === 'row') {
      const card = L.layout.absolute.get(item.parentId)
      return card && { x: card.x, y: card.y + tokens.cardH + item.index * tokens.rowH, w: card.w, h: tokens.rowH }
    }
    if (item?.kind !== 'entity') return undefined
    const own = L.layout.absolute.get(id)
    if (own) return own
    const boxes: Box[] = []
    const collect = (at: string) => {
      for (const kid of L.visible.children.get(at) ?? []) {
        const b = L.layout.absolute.get(kid)
        if (b) boxes.push(b)
        else collect(kid)
      }
    }
    collect(id)
    if (boxes.length === 0) return undefined
    const x = Math.min(...boxes.map((b) => b.x))
    const y = Math.min(...boxes.map((b) => b.y))
    return { x, y, w: Math.max(...boxes.map((b) => b.x + b.w)) - x, h: Math.max(...boxes.map((b) => b.y + b.h)) - y }
  }, [tokens])
  const advanceReveal = useCallback(() => {
    const pending = pendingReveal.current
    if (!pending || !rf) return
    const box = revealBoxOf(pending.id)
    if (box) {
      pendingReveal.current = null
      const el = document.querySelector('[data-testid="graph-board"]')?.getBoundingClientRect()
      const cam = revealCamera(box, { w: el?.width ?? 0, h: el?.height ?? 0, zoom: rf.getZoom() })
      void rf.setCenter(cam.x, cam.y, { zoom: cam.zoom, duration: reducedMotion() ? 0 : 450 })
      following.current = { id: pending.id, box, zoom: cam.zoom, until: performance.now() + REVEAL_FOLLOW_MS }
      useCanvasStore.getState().pulseNode(pending.id)
      pending.landed?.({ landedOn: 'hit', urn: pending.id, displayName: nameOf(latest.current.nodeIndex.get(pending.id), pending.id) })
      return
    }
    const L = latest.current
    // Tree: folded into its row's deck — taken out of it.
    if (L.layout.foldedTo?.has(pending.id)) {
      setUnfolded((cur) => new Set([...cur, pending.id]))
      return
    }
    const s = explorer.getState()
    const keptHere = keptIndex(s.kept)
    const plan = revealPlan(pending.id, {
      path: pending.path ?? pathTo(pending.id),
      scope: s.scope,
      expanded: s.expanded,
      // What pages brought, in the order windows take them: a step only a reveal brought is kept.
      kidsOf: (id) => stableOrder(childrenOf(L.containment, id).filter((k) => {
        const node = L.nodeIndex.get(k)
        return isDrawable(k, node) && !isRevealOnly(node)
      }), L.nodeIndex),
      windowOf: (id) => {
        const item = L.visible.items.get(id)
        if (item?.kind !== 'entity' || !item.expanded) return null
        const rows = item.display === 'rows'
        return {
          window: s.windows[id] ?? (rows ? WINDOW.rows : WINDOW.frame),
          step: rows ? WINDOW.rowsStep : WINDOW.frameStep,
          max: rows ? WINDOW.rowsMax : WINDOW.frameMax,
        }
      },
      revealOnly: (id) => isRevealOnly(L.nodeIndex.get(id)),
      kept: (container, id) => !!keptHere.get(container ?? TOP)?.has(id),
    })
    // Nothing left to change: what it waits for is loading (or never comes, and the timer gives up).
    if (planIsDone(plan, s.scope)) return
    if (plan.scope.length !== s.scope.length || plan.scope.some((id, i) => id !== s.scope[i])) s.setScope(plan.scope)
    s.keep(plan.keep)
    if (plan.open.length > 0) {
      s.open(plan.open)
      // A container opened on the way with nothing from a page shows what its first page brings —
      // unless the reveal keeps its step there, which is all the way needs.
      for (const id of plan.open) {
        if (childrenOf(L.containment, id).length === 0) void L.loadChildren(id)
      }
    }
    s.widen(plan.widen)
  }, [rf, revealBoxOf, explorer, pathTo])
  // Each change the board draws may be the one that draws it.
  useEffect(() => { advanceReveal() }, [visible, layout, advanceReveal])
  // Once there, a re-sort as its lineage lands moves it: the camera goes with it.
  useLayoutEffect(() => {
    const f = following.current
    if (!f || !rf) return
    if (performance.now() > f.until) { following.current = null; return }
    const after = revealBoxOf(f.id)
    if (!after || (after.x === f.box.x && after.y === f.box.y && after.w === f.box.w && after.h === f.box.h)) return
    const el = document.querySelector('[data-testid="graph-board"]')?.getBoundingClientRect()
    const cam = revealCamera(after, { w: el?.width ?? 0, h: el?.height ?? 0, zoom: f.zoom })
    following.current = { ...f, box: after }
    void rf.setCenter(cam.x, cam.y, { zoom: cam.zoom, duration: reducedMotion() ? 0 : TWEEN_MS })
  }, [layout, visible, rf, revealBoxOf])
  /** Draw an entity (its path loaded) and bring it into view; resolves where the reader landed. */
  const goThere = useCallback((id: string, path?: readonly string[]): Promise<RevealOutcome> => new Promise((resolve) => {
    // A reveal asked before this one landed lands nowhere now.
    pendingReveal.current?.landed?.(LANDED_NOWHERE)
    const pending: PendingReveal = { id, path, landed: resolve }
    pendingReveal.current = pending
    // The reader asked for the camera: the board is not framed over it when its lineage lands.
    cameraTouched.current = true
    advanceReveal()
    setTimeout(() => {
      if (pendingReveal.current !== pending) return
      pendingReveal.current = null
      const L = latest.current
      // Still not drawn: focused inside what holds it, it is — if the board can draw it at all.
      if (isDrawable(id, L.nodeIndex.get(id))) {
        goTo(path ?? pathTo(id), { pulse: id })
        resolve({ landedOn: 'hit', urn: id, displayName: nameOf(L.nodeIndex.get(id), id) })
        return
      }
      const deepest = [...(path ?? pathTo(id))].reverse().find((step) => revealBoxOf(step))
      resolve(deepest ? { landedOn: 'ancestor', urn: deepest, displayName: nameOf(L.nodeIndex.get(deepest), deepest) } : LANDED_NOWHERE)
    }, REVEAL_GIVE_UP_MS)
  }), [advanceReveal, goTo, pathTo, revealBoxOf])
  // The drawer's Locate, a search hit's "Show on canvas", the trail and the toolbar's reveal all
  // come here — for an entity loaded or not, however deep (`useBoardReveal`).
  const { revealPath, prefetch: prefetchPath, loadChildrenFound } = useBoardReveal({ provider, containmentTypes, lineageTypes, goThere })
  const reveal = useCallback((id: string) => revealPath(id), [revealPath])
  useCanvasReveal(reveal)

  // ── Search: one session for the toolbar's box, the results rail and the board's marks ──
  // A hit groups under the type of the top-level entity it sits in (one pseudo-layer per type),
  // then under that entity — the results rail's own grouping — and goes there by its path.
  const typeLayers = useMemo<ViewLayerConfig[]>(() => entityTypes.map((t, order) => ({
    id: `type:${t.id}`, name: t.pluralName || t.name, color: t.visual?.color, icon: t.visual?.icon, entityTypes: [t.id], order,
  })), [entityTypes])
  const revealHit = useCallback<RevealSearchHit>((urn, path) => revealPath(urn, path), [revealPath])
  const prefetchHit = useCallback((urn: string, path: AncestorRef[]) => prefetchPath(urn, path), [prefetchPath])
  // Every search made while the board is on screen (the session's, its panel's counts and
  // compiled query) reaches as deep as the board drills — set before any of them runs.
  useLayoutEffect(() => {
    const { setScopeMaxDepth } = useSearchStore.getState()
    setScopeMaxDepth(SEARCH_MAX_DEPTH)
    return () => setScopeMaxDepth(null)
  }, [])
  const search = useViewSearchSessionController({
    viewId: activeView?.id ?? '', layers: typeLayers, assignments: NO_ASSIGNMENTS, placementSpec: null, curated: false,
    revealHit, prefetchHit,
  })
  const searchRef = useRef<ViewSearchSession>(search)
  useEffect(() => { searchRef.current = search })
  // The matches behind each "+N more" and in each deck: counted once per search answer and board.
  const [boardMatches] = useState(() => new BoardMatches())
  const matchSet = useSearchStore((s) => s.matchUrnSet)
  const matchesBelow = useSearchStore((s) => s.ancestorMatchCounts)
  useEffect(() => {
    boardMatches.set(matchSet.size === 0 ? NO_MATCHES
      : hiddenMatches(visible, { has: (id) => matchSet.has(id), below: (id) => matchesBelow.get(id) ?? 0 }, layout.decks))
  }, [boardMatches, visible, layout, matchSet, matchesBelow])
  // A tile's "✦ N matches": the standing search, asked again for that container's own children
  // (a private ask — the board's highlights stay the search's), and up to 24 kept beside its window.
  const showMatchesIn = useCallback(async (owner: string) => {
    const view = searchRef.current.advanced.view
    if (view.kind !== 'results' || !(provider instanceof RemoteGraphProvider)) return
    const scope: ScopeCondition = { kind: 'descendantOf', urns: [owner], maxDepth: 1 }
    const predicate = setScopeCondition(view.query.predicate, scope)
    if (!predicate) return
    let found: GraphNode[] = []
    try {
      // A query of its own: a page of as many as a container keeps, no session, no facets.
      const page = await provider.searchAdvanced({
        ...view.query, predicate,
        options: { ...view.query.options, pageSize: KEPT_PER_CONTAINER, cursor: undefined, sessionId: undefined, aggregations: [] },
      })
      found = (page.hits ?? []).map((h) => h.node).filter((n) => n.urn !== owner).slice(0, KEPT_PER_CONTAINER)
    } catch (e) {
      notify('error', `Couldn’t find its matches: ${e instanceof Error ? e.message : String(e)}`)
      return
    }
    if (found.length === 0) {
      notify('info', 'Its matches lie deeper inside — open what it holds, or search inside it.')
      return
    }
    await loadChildrenFound(owner, found)
    // Matches, whatever page of the search's answer they would have been on.
    useSearchStore.getState().addMatches(found.map((n) => n.urn))
    const s = explorer.getState()
    s.open([owner])
    s.keep(found.map((n) => [owner, n.urn] as const))
  }, [provider, explorer, loadChildrenFound, notify])
  // "Frame matches": the matches the board draws, in view (the rest show as counts on the cards and
  // tiles that hold them).
  const frameMatches = useCallback((urns: string[]) => {
    if (!rf) return
    const boxes = urns.map((u) => revealBoxOf(u)).filter((b): b is Box => !!b)
    if (boxes.length === 0) {
      notify('info', 'None of these matches is drawn yet — pick one to go to it.')
      return
    }
    const x = Math.min(...boxes.map((b) => b.x))
    const y = Math.min(...boxes.map((b) => b.y))
    const w = Math.max(...boxes.map((b) => b.x + b.w)) - x
    const h = Math.max(...boxes.map((b) => b.y + b.h)) - y
    cameraTouched.current = true
    void rf.fitBounds({ x, y, width: w, height: h }, { padding: 0.18, duration: reducedMotion() ? 0 : 320 })
  }, [rf, revealBoxOf, notify])

  const actions = useMemo<BoardActions>(() => ({
    toggle: (id) => {
      const L = latest.current
      const before = boxOf(L.layout, L.visible, id)
      if (before) anchor.current = { id, before }
      following.current = null
      const open = explorer.getState().toggle(id)
      if (open) {
        if (childrenOf(L.containment, id).length === 0) void L.loadChildren(id)
      } else {
        L.cancelChildLoad(id)
      }
    },
    showMore: (ownerId) => {
      if (ownerId == null) {
        const root = explorer.getState().scope.at(-1)
        if (root) void latest.current.loadChildren(root)
        else void loadMoreTopLevel()
        return
      }
      const L = latest.current
      const item = L.visible.items.get(ownerId)
      const display = item?.kind === 'entity' && item.display === 'rows' ? 'rows' : 'frame'
      const loaded = childrenOf(L.containment, ownerId).length
      const next = explorer.getState().showMore(ownerId, display, loaded)
      if (next > loaded && L.pagerHasMore(ownerId) !== false) void L.loadChildren(ownerId)
    },
    openDetails: (id) => {
      useCanvasStore.getState().selectNode(id)
      useCanvasStore.getState().openNodeDrawer(id)
    },
    retry: (id) => { void latest.current.loadChildren(id) },
    prefetch: (id) => {
      const L = latest.current
      if (L.loadingNodes.size > 0 || childrenOf(L.containment, id).length > 0) return
      void L.loadChildren(id)
    },
    focusInside: (id) => goTo([...pathTo(id), id], { diveInto: id }),
    reach: (id) => goTo(pathTo(id), { pulse: id }),
    openMenu: (id, event) => openMenu.current(id, event),
    reveal: (id) => { void reveal(id) },
    unfold: (id, openIt) => {
      setUnfolded((cur) => (cur.has(id) ? cur : new Set([...cur, id])))
      const { selectedNodeIds, selectNode: select } = useCanvasStore.getState()
      if (selectedNodeIds.length !== 1 || selectedNodeIds[0] !== id) select(id)
      if (openIt && !explorer.getState().expanded.has(id)) explorer.getState().toggle(id)
      if (openIt && childrenOf(latest.current.containment, id).length === 0) void latest.current.loadChildren(id)
      void reveal(id)
    },
    searchInside: (id) => {
      const session = searchRef.current
      session.setScope({ insideUrn: id, label: nameOf(latest.current.nodeIndex.get(id), id) })
      requestAnimationFrame(() => session.inputRef.current?.focus())
    },
    showMatches: (id) => { void showMatchesIn(id) },
  }), [explorer, loadMoreTopLevel, goTo, pathTo, reveal, showMatchesIn])

  // ── The selection trail ────────────────────────────────────────
  // The containers above what the reader selected (below where the board is focused), then it.
  const selectedId = selectedIds.at(-1) ?? null
  const trail = useMemo(() => {
    if (!selectedId || !nodeIndex.has(selectedId)) return NO_IDS
    const up: string[] = []
    const seen = new Set([selectedId])
    for (let p = containment.parentEdgeOf.get(selectedId)?.source; p && !seen.has(p); p = containment.parentEdgeOf.get(p)?.source) {
      seen.add(p)
      up.unshift(p)
    }
    const inScope = scope.every((step, i) => up[i] === step)
    return [...(inScope ? up.slice(scope.length) : up), selectedId]
  }, [selectedId, nodeIndex, containment, scope])
  const goToStep = useCallback((id: string) => {
    const { selectedNodeIds, selectNode: select } = useCanvasStore.getState()
    if (selectedNodeIds.length !== 1 || selectedNodeIds[0] !== id) select(id)
    actions.reveal(id)
  }, [actions])

  // ── The structure navigator ────────────────────────────────────
  const showNavigator = usePreferencesStore((s) => s.showGraphNavigator) ?? true
  const setShowNavigator = usePreferencesStore((s) => s.setShowGraphNavigator)
  const navigatorWidth = usePreferencesStore((s) => s.graphNavigatorWidth) ?? 288
  const setNavigatorWidth = usePreferencesStore((s) => s.setGraphNavigatorWidth)
  const navInput = useMemo<StructurePanelProps['input']>(
    () => ({ nodes, nodeIndex, containment, expanded, scope, visible, canContain, pagerHasMore }),
    [nodes, nodeIndex, containment, expanded, scope, visible, canContain, pagerHasMore])
  const onNavLoadMore = useCallback((id: string) => { void loadChildren(id) }, [loadChildren])
  // The board's search, shared with the navigator's find box: what it found that the navigator does
  // not list (not loaded, or only warmed up by a reveal) lists below it, a click away on the board.
  const { advanced: searchRun, quick: searchQuick, setQuick: setSearchQuick, resultMatchesQuick } = search
  const navSearch = useMemo<NavigatorSearch>(() => {
    const view = searchRun.view
    const hits = view.kind === 'results' && resultMatchesQuick ? view.result.hits ?? [] : []
    const listed = (urn: string) => {
      const node = nodeIndex.get(urn)
      return !!node && (!isRevealOnly(node) || visible.items.has(urn))
    }
    return {
      query: searchQuick.text,
      onQuery: (text) => setSearchQuick({ text }),
      found: hits.filter((h) => !listed(h.node.urn)).slice(0, NAV_FOUND_MAX).map((h) => ({
        urn: h.node.urn, name: h.node.displayName || h.node.urn, entityType: h.node.entityType, path: h.ancestorPath ?? [],
      })),
      total: view.kind === 'results' && resultMatchesQuick ? view.result.totalCount ?? null : null,
      running: view.kind === 'running',
      onGo: (hit) => { void revealPath(hit.urn, hit.path) },
      onWarm: (hit) => { void prefetchPath(hit.urn, hit.path) },
    }
  }, [searchRun.view, resultMatchesQuick, searchQuick.text, setSearchQuick, nodeIndex, visible, revealPath, prefetchPath])


  // ── Open levels ────────────────────────────────────────────────
  const childCountOf = (id: string) => {
    const c = nodeIndex.get(id)?.data?.childCount
    return typeof c === 'number' ? c : undefined
  }
  const expandBelow = useExpandBelow({
    expanded,
    childrenOf: (id) => childrenOf(containment, id),
    isContainer: (id) => {
      const item = visible.items.get(id)
      return item?.kind === 'entity' ? item.isContainer : false
    },
    open: (ids) => explorer.getState().open(ids),
    parentOf: (id) => containment.parentEdgeOf.get(id)?.source,
    loadFirstPages: (ids) => loadChildrenBatch(ids),
    cancelLoad: cancelChildLoad,
    loading: loadingNodes ?? EMPTY_SET,
    loadedCount: () => useCanvasStore.getState().nodes.length,
    labelOf: (id) => String(nodeIndex.get(id)?.data?.label ?? id),
    // At scale: a wide level opens a checkpoint's worth at a time, nearest the reader first, and
    // never past what the board can draw.
    budgetEachLevel: true,
    firstPageSize: (id) => Math.min(CHILDREN_PAGE_SIZE, childCountOf(id) ?? CHILDREN_PAGE_SIZE),
    order: (ids) => {
      const L = latest.current
      const board = document.querySelector('[data-testid="graph-board"]')?.getBoundingClientRect()
      if (!rf || !board) return ids
      const { x, y, zoom } = rf.getViewport()
      const cx = (board.width / 2 - x) / zoom
      const cy = (board.height / 2 - y) / zoom
      const away = (id: string) => {
        const b = L.layout.absolute.get(id)
        return b ? Math.hypot(b.x + b.w / 2 - cx, b.y + b.h / 2 - cy) : Infinity
      }
      return [...ids].sort((a, b) => away(a) - away(b))
    },
    drawRoom: () => {
      let drawn = 0
      for (const item of latest.current.visible.items.values()) if (item.kind !== 'row') drawn++
      return DRAW_MAX - drawn
    },
    // An opened container draws its window of children and a "+N more".
    drawCost: (id) => Math.min(WINDOW.frame, childCountOf(id) ?? WINDOW.frame) + 1,
  })
  const rootEntities = useMemo(() => visible.roots.filter((id) => visible.items.get(id)?.kind === 'entity'), [visible])
  const expandLevels = expandBelow.expand
  const onNavOpenLevel = useCallback((id: string) => expandLevels([id], false), [expandLevels])

  // ── Selection, menus, keys ─────────────────────────────────────
  const [multiSelectArmed, setMultiSelectArmed] = useState(false)
  const { canEditGraph } = useCanvasEditGate()
  const interactions = useCanvasInteractions({
    selectableIds: () => (rf?.getNodes() ?? []).filter((n) => n.type === NODE_TYPE.entity).map((n) => n.id),
  })
  // Keys that change data do nothing where the canvas takes no edits (Published, no edit mode).
  const noop = useCallback(() => {}, [])
  useCanvasKeyboard({
    enabled: true,
    handlers: {
      ...(canEditGraph
        ? interactions.keyboardHandlers
        : { ...interactions.keyboardHandlers, onDelete: noop, onDuplicate: noop, onDuplicateWithOptions: noop }),
      // `/` and ⌘⇧F: the search box, and the results beside the board.
      onFocusSearch: () => searchRef.current.inputRef.current?.focus(),
      onToggleSearchPanel: () => searchRef.current.togglePanel(),
    },
  })

  const onNodeClick: NodeMouseHandler<BoardNode> = useCallback((event, node) => {
    if (node.type !== NODE_TYPE.entity) return
    // A Mac Ctrl-click is the secondary click: the context menu answers it.
    if (isApplePlatform() && event.ctrlKey && !event.metaKey) return
    const rowEl = (event.target as HTMLElement).closest<HTMLElement>('[data-row-id]')
    const id = rowEl?.dataset.rowId ?? node.id
    selectNode(id, multiSelectArmed || event.metaKey || event.ctrlKey || event.shiftKey)
  }, [selectNode, multiSelectArmed])

  const onNodeDoubleClick: NodeMouseHandler<BoardNode> = useCallback((event, node) => {
    if (node.type !== NODE_TYPE.entity || node.data.kind !== 'entity') return
    // A frame opens and closes from its header; a double-click in its body is a click on what is
    // inside, or on nothing.
    if (node.data.entity.display === 'frame' && node.data.arrangement === 'nested'
      && !(event.target as HTMLElement).closest('.gx-frame__header')) return
    if (node.data.entity.isContainer) actions.toggle(node.id)
  }, [actions])

  useLayoutEffect(() => {
    openMenu.current = (id, event) => {
      event.preventDefault()
      interactions.openContextMenu(event, { type: 'node', id, data: latest.current.nodeIndex.get(id)?.data })
    }
  })

  const onNodeContextMenu: NodeMouseHandler<BoardNode> = useCallback((event, node) => {
    if (node.type !== NODE_TYPE.entity) return
    event.preventDefault()
    const rowEl = (event.target as HTMLElement).closest<HTMLElement>('[data-row-id]')
    const id = rowEl?.dataset.rowId ?? node.id
    interactions.openContextMenu(event as unknown as React.MouseEvent, { type: 'node', id, data: nodeIndex.get(id)?.data })
  }, [interactions, nodeIndex])

  const menuTarget = interactions.state.contextMenu.target
  const menuActions = useMemo<ContextMenuAction[]>(() => {
    if (menuTarget?.type !== 'node') return []
    const item = visible.items.get(menuTarget.id)
    if (item?.kind !== 'entity' || !item.isContainer) return []
    const close = interactions.closeContextMenu
    const canFocus = item.deep
    const canTidy = item.expanded && arrangement === 'nested'
    const focusItem = {
      id: 'gx-focus', label: 'Focus inside', icon: 'Focus', dividerAfter: !canTidy,
      onClick: () => { close(); actions.focusInside(item.id) },
    } satisfies ContextMenuAction
    const tidyItem = {
      id: 'gx-tidy', label: 'Tidy up inside', icon: 'Sparkles', dividerAfter: true,
      onClick: () => { close(); tidy(item.id) },
    } satisfies ContextMenuAction
    const items: ContextMenuAction[] = [
      item.expanded
        ? { id: 'gx-close', label: 'Close', icon: 'ChevronsUp', onClick: () => { close(); actions.toggle(item.id) } }
        : { id: 'gx-open', label: 'Open', icon: 'ChevronsDown', onClick: () => { close(); actions.toggle(item.id) } },
      { id: 'gx-open-level', label: 'Open the next level inside', icon: 'ListTree', onClick: () => { close(); expandBelow.expand([item.id], false) } },
      {
        id: 'gx-open-all', label: 'Open every level inside', icon: 'ArrowDownToLine', dividerAfter: !canFocus && !canTidy,
        onClick: () => { close(); expandBelow.expand([item.id], true) },
      },
      ...(canFocus ? [focusItem] : []),
      ...(canTidy ? [tidyItem] : []),
    ]
    return items
  }, [menuTarget, visible, interactions.closeContextMenu, actions, expandBelow, arrangement, tidy])

  // ── Morphing between arrangements ──────────────────────────────
  /** The card the camera keeps still through a switch of arrangement: the selection when it is in
   *  view, else the card nearest the middle of the view. A card, not an open container: a card is
   *  a card in every arrangement. */
  const morphAnchor = useCallback((): string | null => {
    const board = document.querySelector('[data-testid="graph-board"]')?.getBoundingClientRect()
    if (!rf || !board) return null
    const { x, y, zoom } = rf.getViewport()
    const view = { x0: -x / zoom, y0: -y / zoom, x1: (board.width - x) / zoom, y1: (board.height - y) / zoom }
    const isCard = (id: string) => {
      const item = visible.items.get(id)
      return item?.kind === 'entity' && !(item.expanded && item.display === 'frame')
    }
    const inView = (b: Box) => b.x < view.x1 && b.x + b.w > view.x0 && b.y < view.y1 && b.y + b.h > view.y0
    const selected = useCanvasStore.getState().selectedNodeIds.at(-1)
    const at = selected && isCard(selected) ? layout.absolute.get(selected) : undefined
    if (selected && at && inView(at)) return selected
    const cx = (view.x0 + view.x1) / 2
    const cy = (view.y0 + view.y1) / 2
    let best: string | null = null
    let nearest = Infinity
    for (const [id, b] of layout.absolute) {
      if (!isCard(id) || !inView(b)) continue
      const d = Math.hypot(b.x + b.w / 2 - cx, b.y + b.h / 2 - cy)
      if (d < nearest) { nearest = d; best = id }
    }
    return best
  }, [rf, visible, layout])

  // ── Map colours ────────────────────────────────────────────────
  const colorOf = useMemo(() => {
    const byType = new Map(entityTypes.map((et) => [et.id, et.visual?.color]))
    return (n: BoardNode) => {
      if (n.data.kind !== 'entity') return 'rgb(148 163 184 / 0.5)'
      const type = String(nodeIndex.get(n.id)?.data?.type ?? '')
      return byType.get(type) ?? generateColorFromType(type)
    }
  }, [entityTypes, nodeIndex])

  if (!isSchemaReady) {
    return (
      <div className="w-full h-full flex items-center justify-center bg-canvas">
        <span className="flex items-center gap-3 text-sm text-ink-muted">
          <Loader2 className="w-5 h-5 animate-spin text-accent-lineage" /> Loading the semantic layer…
        </span>
      </div>
    )
  }

  const isEmpty = nodes.length === 0 && hydrationPhase === 'complete'
  const relationshipOpen = !!drawerEdge && !nodeDrawerOpen
  // The board's providers hold the whole canvas: its chrome (the trail, the navigator) reads where the
  // reader is and asks the board to go places, as its cards do.
  return (
    <BoardTokensContext.Provider value={tokens}>
    <BoardActionsContext.Provider value={actions}>
    <BoardFocusContext.Provider value={focus}>
    <BoardPortsContext.Provider value={boardPorts}>
    <BoardViewContext.Provider value={boardView}>
    <BoardMatchesContext.Provider value={boardMatches}>
    <ViewSearchSessionContext.Provider value={search}>
    <ViewRowSearchContext.Provider value={search.rowSearch}>
    {/* Whatever the reader does next is theirs: an entity just gone to stops pulling the camera
        back to it (the zoom pill, a drag, the toolbar — not only a pan or a zoom of the board). */}
    <div className={cn('w-full h-full relative flex flex-col', className)}
      onPointerDownCapture={() => { following.current = null }} onKeyDownCapture={() => { following.current = null }}>
      <CanvasToolRow
        lead={(
          <BoardLead
            navigator={{ open: showNavigator, onToggle: () => setShowNavigator(!showNavigator) }}
            path={<BoardPath scope={scope} onGo={(depth) => goTo(scope.slice(0, depth))} />}
            arrangement={arrangement}
            onArrangement={(a) => {
              if (a === arrangement) return
              // Flow lays out afresh each time it is chosen.
              if (a === 'flow') { flowMemory.forget(); orderMemory.forget([FLOW_KEY]) }
              // The board morphs into the new arrangement around one card that holds still.
              const still = morphAnchor()
              const before = still ? boxOf(layout, visible, still) : undefined
              anchor.current = still && before ? { id: still, before, morph: true } : null
              following.current = null
              explorer.getState().setArrangement(a)
            }}
            onOpenLevel={() => expandBelow.expand(rootEntities, false)}
            onCloseAll={() => {
              expandBelow.cancel()
              for (const id of expanded) cancelChildLoad(id)
              explorer.getState().closeAll()
            }}
            canOpen={rootEntities.length > 0}
            canClose={expanded.size > 0}
            busy={expandBelow.running}
            arrange={(
              <ArrangeMenu
                onTidy={arrangement === 'nested' ? () => tidy() : undefined}
                onSaveDefault={() => void setDefault(arrangementOf(explorer.getState(), camera.current ?? undefined))}
                saveDefaultWhyNot={saveDefaultWhyNot}
                hasDefault={!!viewDefault}
                atDefault={atDefault}
                onReset={resetToDefault}
                onClearDefault={canEditView && !inDraft ? () => void setDefault(null) : undefined}
                saving={savingDefault}
              />
            )}
          />
        )}
        search={<HeaderSearch />}
        display={(
          <CanvasDisplayMenu
            zoom={rf ? {
              onZoomIn: () => void rf.zoomIn({ duration: 200 }),
              onZoomOut: () => void rf.zoomOut({ duration: 200 }),
              onFit: () => void rf.fitView({ padding: 0.12, duration: 300 }),
            } : undefined}
            mapAndGrid
            lines={{ mode: renderMode, onMode: setBoardLineMode }}
          />
        )}
        traceActive={false}
        onStartTrace={() => notify('info', 'Trace isn’t on the new Graph canvas yet — open the Focus Lens on the entity instead.')}
        onExitTrace={() => {}}
        multiSelectArmed={multiSelectArmed}
        onToggleMultiSelect={() => setMultiSelectArmed((v) => !v)}
        propertyManagerOpen={false}
        onRevealOnCanvas={(id) => void reveal(id)}
      />
      <div className="flex-1 min-h-0 flex">
        {/* The search's results: grouped by the type of the top-level entity a hit sits in, then by
            that entity; a hit goes to it on the board, however deep. */}
        <SearchMapPanel
          open={search.panelOpen}
          onClose={search.closePanel}
          viewId={activeView?.id ?? ''}
          session={search.advanced}
          onClear={search.clearQuery}
          onRevealNode={revealHit}
          onFrameMatches={frameMatches}
        />
        {showNavigator && (
          <StructurePanel
            width={navigatorWidth}
            onWidth={setNavigatorWidth}
            onClose={() => setShowNavigator(false)}
            input={navInput}
            loading={loadingNodes ?? EMPTY_SET}
            failed={failedNodes ?? EMPTY_SET}
            selectedIds={selectedIds}
            onLoadMore={onNavLoadMore}
            onOpenLevel={onNavOpenLevel}
            search={navSearch}
          />
        )}
        {/* The board and its drawers: a drawer's widest leaves the board room, not the panel. */}
        <div className="flex-1 min-w-0 flex">
        <div className="relative flex-1 min-w-0">
          <GraphBoard
            nodes={flowNodes}
            lines={lineLayer}
            structure={structure}
            onInit={setRf}
            onNodeClick={onNodeClick}
            onNodeDoubleClick={onNodeDoubleClick}
            onNodeContextMenu={onNodeContextMenu}
            onPaneClick={clearSelection}
            onMoveStart={(event) => {
              if (!event) return
              cameraTouched.current = true
              following.current = null
            }}
            onMoveEnd={onMoveEnd}
            onNodeDrop={onNodeDrop}
            showGrid={showGrid}
            morphKey={arrangement}
          >
            {namedLanes.length > 0 && <LaneLabels lanes={namedLanes} />}
            {trail.length > 0 && <BoardTrail steps={trail} onGo={goToStep} />}
            {arrangement === 'flow' && layout.columns && <FlowHeaders columns={layout.columns} grid={layout.grid} />}
            <OverviewLayer blocks={overview} colorOf={overviewColor} />
            <ZoomPill>
              <BoardLegend
                rows={legendRows}
                hidden={hiddenTypes}
                onToggle={visibility.toggle}
                onSolo={(key) => visibility.solo(key, legendRows.map((r) => r.key))}
                onShowAll={visibility.showAll}
              />
            </ZoomPill>
            {showMinimap && <BoardMap colorOf={colorOf} />}
          </GraphBoard>
          {isEmpty && <BuilderEmptyState />}
        </div>
        <EntityDrawer canEdit={canEditGraph} onFocusNode={(id) => reveal(id)} />
        {relationshipOpen && (
          <RelationshipDrawer
            canEdit={canEditGraph}
            onFocusNode={(id) => reveal(id)}
            onDeleteEdge={canEditGraph ? interactions.deleteEdge : undefined}
            onReverseEdge={canEditGraph ? interactions.reverseEdge : undefined}
          />
        )}
        </div>
      </div>
      <CanvasContextMenu
        isOpen={interactions.state.contextMenu.isOpen}
        position={interactions.state.contextMenu.position}
        target={interactions.state.contextMenu.target}
        onClose={interactions.closeContextMenu}
        onEditNode={interactions.editNode}
        onCopyUrn={interactions.copyUrn}
        expandActions={menuActions}
        viewOnly={!canEditGraph}
      />
    </div>
    </ViewRowSearchContext.Provider>
    </ViewSearchSessionContext.Provider>
    </BoardMatchesContext.Provider>
    </BoardViewContext.Provider>
    </BoardPortsContext.Provider>
    </BoardFocusContext.Provider>
    </BoardActionsContext.Provider>
    </BoardTokensContext.Provider>
  )
}

export default GraphExplorerCanvas
