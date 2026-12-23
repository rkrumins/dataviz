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
 *
 * Trace (T, Shift+double-click, the menus, the drawer, the tool row): a second frame, drawn from
 * the trace's walk in place of the board's own (trace/useBoardTrace.ts) — in Flow's hop columns,
 * upstream on the left, downstream on the right. It never writes the canvas store or the explorer
 * store, and the board's own memos keep their objects meanwhile: leaving it (Esc) puts the board
 * back exactly as it was, its camera and selection included. From the press of Trace the board
 * takes no edits and loads nothing of its own.
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react'
import type { Edge, NodeMouseHandler, ReactFlowInstance } from '@xyflow/react'
import { Loader2 } from 'lucide-react'
import { cn } from '@/lib/utils'
import { isApplePlatform } from '@/lib/platform'
import { PassingNodes, childrenOf, containmentIndexOf, nodeIndexOf } from '@/lib/storeIndex'
import { toCanvasEdge, toCanvasNode } from '@/lib/canvasNodeMapper'
import { targetFromLine } from '@/lib/drawerEdgeTarget'
import { generateColorFromType } from '@/lib/type-visuals'
import { getEdgeTypeDefinition } from '@/utils/edgeTypeUtils'
import { useAggregatedEdgesCacheVersion, useAggregatedLineage } from '@/hooks/useAggregatedLineage'
import { useGraphHydration } from '@/hooks/useGraphHydration'
import { useHolderRollups } from '@/hooks/useHolderRollups'
import { useFailoverRetry } from '@/hooks/useFailoverRetry'
import { useProjectionCatchUp } from '@/hooks/useProjectionCatchUp'
import { useSourceChangedRefresh } from '@/hooks/useSourceChangedRefresh'
import { useViewLibrary } from '@/hooks/useViewLibrary'
import { useDisplayRuleEngine } from '@/hooks/useDisplayRuleEngine'
import { useDisplayRuleMatchStore } from '@/store/displayRuleMatchStore'
import { useCanvasInteractions } from '@/hooks/useCanvasInteractions'
import { useCanvasKeyboard } from '@/hooks/useCanvasKeyboard'
import {
  useViewContainmentEdgeTypes, useViewEntityTypeHierarchyMap, useViewEntityTypes, useViewIsContainmentEdge,
  useViewLineageEdgeTypes, useViewRelationshipTypes, useViewSchemaIsReady,
} from '@/hooks/useViewSchema'
import { useGraphProvider } from '@/providers/GraphProviderContext'
import type { AggregatedEdgeInfo } from '@/providers/GraphDataProvider'
import { isSelectableNode, useCanvasStore, type LineageEdge, type LineageNode } from '@/store/canvas'
import { useConnectionVisibility } from '@/store/connectionVisibility'
import { useCanvasReveal } from '@/store/canvasReveal'
import { EXPLORER_TOP_LEVEL_PAGE, useExplorerTopLevelFeed } from '@/store/graphExplorer'
import { usePersonaMode } from '@/store/persona'
import { resolveEntityName } from '@/lib/entityDisplayName'
import { usePreferencesStore } from '@/store/preferences'
import { useFeature } from '@/store/features'
import { normalizeEdgeType, useActiveView, useSchemaStore } from '@/store/schema'
import { useAuthStore, usePermission } from '@/store/auth'
import { useBranchStore, useEffectiveBranchId, useIsDraftMode } from '@/store/branchStore'
import { useStagedChangesStore, type StagedChangeType } from '@/store/stagedChangesStore'
import { useLibraryCanEdit } from '@/store/viewLibraryStore'
import { updateViewArrangement, viewToViewConfig } from '@/services/viewApiService'
import type { GraphArrangement } from '@/types/schema'
import { remapIdSet } from '@/features/versioning/canvas/useDraftSave'
import { useBranchFreshness, useDraftChangedTotal, useResolveGraph } from '@/features/versioning/hooks/useVersioning'
import { useChangesInside } from '@/features/versioning/hooks/useChangesInside'
import { ensureDraftOpen } from '@/features/versioning/model/ensureDraftOpen'
import { useAppNotifications } from '@/components/ui/notifications'
import { EntityDrawer } from '@/components/panels/entity/EntityDrawer'
import { RelationshipDrawer } from '@/components/panels/RelationshipDrawer'
import { CanvasToolRow, type LensOpener } from '../CanvasToolRow'
import { CanvasContextMenu, type ContextMenuAction, type ContextMenuTarget } from '../CanvasContextMenu'
import { CanvasDisplayMenu } from '../context-view/header/DisplayMenu'
import { edgeDashArray } from '../context-view/edgeDash'
import { isPausedOn, pausedMenuActions, useExpandBelow } from '../context-view/useExpandBelow'
import { CHILDREN_PAGE_SIZE } from '@/config/pagination'
import { BuilderEmptyState } from '../create/BuilderEmptyState'
import { BlankCanvasEmptyState } from '../context-view/BlankCanvasEmptyState'
import { FirstStepsChecklist } from '../context-view/FirstStepsChecklist'
import { HierarchyBuilderPanel } from '../create/HierarchyBuilderPanel'
import { useHierarchyBuilderStore } from '../create/hierarchyBuilderStore'
import { BuildPanel } from '../create/buildmode/BuildPanel'
import { CommandPalette } from '../CommandPalette'
import { InlineNodeEditor } from '../InlineNodeEditor'
import { CreateLinkPopover } from '../edge-create/CreateLinkPopover'
import { useCreateLinkStore } from '../edge-create/createLinkStore'
import { DuplicateDialog } from '../context-view/DuplicateDialog'
import { MoveParentDialog } from '../context-view/MoveParentDialog'
import { SelectionBar } from '../context-view/SelectionBar'
import { dataTagText } from '../context-view/changeKind'
import { useAskAboutNode } from '@/features/discussions/useAskAboutNode'
import { useOpensDetailsOnSelect } from '@/store/detailsOnSelect'
import { Kbd } from '@/components/ui/Kbd'
import { isTempUrn } from '../context-view/assignmentMutations'
import { ChangeNavigator } from '../context-view/ChangeNavigator'
import { StagedChangesPanel } from '../context-view/StagedChangesPanel'
import { BoardActionsContext, BoardTokensContext, BoardWritableContext, type BoardActions } from './boardContext'
import { ArrangeMenu } from './chrome/ArrangeMenu'
import { BoardLead } from './chrome/BoardLead'
import { BoardDock } from './chrome/BoardDock'
import { BoardLegend, type LegendRow } from './chrome/BoardLegend'
import { BoardMap } from './chrome/BoardMap'
import { BoardPath } from './chrome/BoardPath'
import { BoardShortcuts, ShortcutsButton } from './chrome/BoardShortcuts'
import { BoardTrail } from './chrome/BoardTrail'
import { FlowHeaders } from './chrome/FlowHeaders'
import { OverviewLayer } from './chrome/OverviewLayer'
import { LaneLabels, type NamedLane } from './chrome/LaneLabels'
import { ZoomPill } from './chrome/ZoomPill'
import { GraphBoard } from './GraphBoard'
import type { TreeRouting } from './lines/geometry'
import type { LineLayerProps, LineLook } from './lines/LineLayer'
import { RuleLookMemory } from './lines/ruleLooks'
import type { StructureLayerProps } from './lines/StructureLayer'
import { easeOut, fitBoard, Glide, MORPH_MS, reducedMotion, TWEEN_MS } from './motion'
import { layoutBoard, newLayoutCache, type BoardLayout, type Box } from './layout/board'
import { flowColumnTitle, flowEdges, flowItems, FlowMemory, layoutFlow, traceColumnTitle, type FlowLayout } from './layout/flow'
import type { SiblingEdge } from './layout/order'
import { OrderMemory } from './layout/orderMemory'
import { boardTokens, frameChrome } from './layout/tokens'
import {
  boundaryStubs, fanSlots, FOLD, foldIntoDecks, foldStubs, LINEAGE_KEY, lineFrontier, LineMemory, linkTypesOf, portCounts, presentLines, RelationshipSplit, siblingLinks, TOP,
  type BoardLine, type PortCounts,
} from './model/lines'
import { crossings } from './model/figures'
import { overviewBlocks, type OverviewBlock } from './model/overview'
import { nudgeCamera, planIsDone, revealCamera, revealPlan } from './model/reveal'
import { BoardCursor, BoardCursorContext } from './state/boardCursor'
import { BoardTabStop } from './a11y/BoardTabStop'
import { BoardAnnouncer } from './state/boardAnnouncer'
import { BoardStatus } from './a11y/BoardStatus'
import { readingOrder, type ReadingOrder } from './a11y/readingOrder'
import { useBoardKeys } from './a11y/useBoardKeys'
import { moreTileId, type VisibleTree } from './model/types'
import { buildVisibleTree, isDrawable, isRevealOnly, stableOrder } from './model/visibleModel'
import { loadedPath, useBoardReveal } from './useBoardReveal'
import { useBoardDraft } from './edit/useBoardDraft'
import { useBoardMoveHost } from './edit/useBoardMoveHost'
import { useBoardDeletes } from './edit/useBoardDeletes'
import { useBoardDuplicate } from './edit/useBoardDuplicate'
import { useBoardRename } from './edit/useBoardRename'
import { remapHeld } from './edit/remapHeld'
import { useGripMove } from './edit/useGripMove'
import { GripGhost } from './edit/GripGhost'
import { BoardBulkLinks, BoardConnect, type BoardConnectApi } from './edit/BoardConnect'
import { useBulkLinkStore } from '../context-view/bulkLinkStore'
import { PropertyManagerDrawer } from '../property-manager/PropertyManagerDrawer'
import { PropertyOpHost } from '../property-manager/PropertyOpHost'
import { searchPreset } from '../property-manager/op/opModel'
import { usePropertyJobsStore } from '@/store/propertyJobsStore'
import { useCanvasPropertyJobs } from '@/features/versioning/canvas/useCanvasPropertyJobs'
import { CHANGES_MAX, changedAncestors, changeMarks } from './model/changes'
import { BoardChanges, BoardChangesContext } from './state/boardChanges'
import { MAX_TRACE_SEEDS, traceSeedAddition } from '@/hooks/useCanvasTraceWalk'
import { traceSeedKey } from '@/hooks/lib/traceHistoryStack'
import type { LineageRenderMode } from '@/store/preferences'
import { TraceWalkIndicator } from '../context-view/TraceWalkIndicator'
import { CanvasStatusStack } from '../context-view/CanvasStatusStack'
import { CanvasDataBanners } from '../context-view/CanvasDataBanners'
import { useCanvasProviderPill } from '../canvasProviderPill'
import { compareSelectionAction, menuSelection } from '../selectionMenu'
import { BoardTrace, BoardTraceContext, type TraceMark } from './state/boardTrace'
import { useBoardTrace, type TraceDirection } from './trace/useBoardTrace'
import { useBoardTraceSession } from './trace/useBoardTraceSession'
import { BoardTraceDock } from './trace/BoardTraceDock'
import { useViewExecutionContext } from '@/providers/ViewExecutionContext'
import { LANDED_NOWHERE, type RevealOutcome, type RevealSearchHit } from '@/hooks/useRevealSearchHit'
import type { RevealOutcome as StepOutcome } from '@/hooks/useRevealNode'
import { HeaderSearch } from '@/components/canvas/context-view/header/HeaderSearch'
import { SearchMapPanel } from '@/components/canvas/search/SearchMapPanel'
import { ViewRowSearchContext, ViewSearchSessionContext } from '@/components/canvas/search/session/ViewSearchSessionContext'
import { DEFAULT_QUICK, WORDS_BY_CONTAINS_NOTE, type QuickQuery } from '@/components/canvas/search/session/quickPredicate'
import { useViewSearchSessionController, type ViewSearchSession } from '@/components/canvas/search/session/useViewSearchSessionController'
import { useSearchStore } from '@/store/searchStore'
import type { AncestorRef } from '@/types/search'
import type { LayerAssignmentEntry, ViewLayerConfig } from '@/types/schema'
import { BoardMatches, BoardMatchesContext, hiddenMatches } from './state/boardMatches'
import { ASK_MS, ColumnFilters, ColumnFiltersContext, FOUND_MAX } from './state/columnFilters'
import { setScopeCondition, type ScopeCondition } from '@/components/canvas/search/panel/predicateComposition'
import { containerUrnOf, searchesAdvanced } from '@/hooks/useAdvancedSearch'
import type { GraphNode } from '@/providers/GraphDataProvider'
import { StructurePanel, type NavigatorSearch, type StructurePanelProps } from './navigator/StructurePanel'
import { BoardFocus, BoardFocusContext } from './state/boardFocus'
import { BoardPorts, BoardPortsContext } from './state/boardPorts'
import { BoardView, BoardViewContext } from './state/boardView'
import { arrangementOf, forgetMine, readMine, sameBoard, sanitizeArrangement, withoutStaged, writeMine, type Camera } from './state/arrangement'
import { createExplorerStore, directionOf, ExplorerStoreContext, KEPT_PER_CONTAINER, keptIndex, nextWindow, pinKey, WINDOW, useExplorer, useExplorerApi } from './state/explorerStore'
import { NODE_TYPE, newFlowCache, STUBS_PER_SIDE, toFlowNodes, toStubNodes, Z, type BoardNode } from './toFlow'
import { geometryCheck, glideCrossings } from './layout/geometryCheck'
import { useStableCallback, useStableHandlers } from './useStableCallback'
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
/** The board's box finds entities by the words of their names (R6.6): every word typed starts a
 *  word of the name. Descriptions and properties are a Look in away (everything, by Contains). */
const BOARD_QUICK: QuickQuery = { ...DEFAULT_QUICK, lookIn: 'name', match: 'fulltext' }
const NO_MATCHES: ReadonlyMap<string, number> = new Map()
/** The most hits not loaded the navigator lists (the results beside the board list them all). */
const NAV_FOUND_MAX = 500
const NO_LINKS: readonly SiblingEdge[] = []
const NO_PORTS: ReadonlyMap<string, PortCounts> = new Map()
const NO_MARKS: ReadonlyMap<string, TraceMark> = new Map()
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
const NO_EDGES: readonly LineageEdge[] = []
/** The changes that are an entity's own (made, renamed, edited, deleted, moved): the ones a
 *  container holding it says "changed inside" for. */
const ENTITY_CHANGES: ReadonlySet<StagedChangeType> = new Set(['create_entity', 'rename_entity', 'update_entity', 'delete_entity', 'move_entity'])
/** A staged entity, named for a notice that it cannot be asked about yet. */
const stagedNotice = (name: string, then: string) => `${name} is new in this draft — save it first, then ${then}.`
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
/** The most the board draws — cards, aliases, tiles and skeletons (a table's rows cost nothing).
 *  Room goes to the top of the board, then to open containers in the order they were opened; one
 *  past it draws what fits and a tile saying the board is full. Open level, Show more and Load more
 *  take only what is left. */
const DRAW_MAX = 4_000
/** What the board says when a step would take room it does not have. */
const BOARD_FULL = 'The board is full — focus inside, or close something'
/** How deep its searches reach below the view's roots: the board drills in as deep as the data
 *  goes, past the view's stored depth (a display default of the older canvases), which the server
 *  holds to when a canvas does not ask. */
const SEARCH_MAX_DEPTH = 64
/** Going to an entity gives the board this long to draw it before focusing inside what holds it,
 *  and the camera stays on it this long after (while what was opened settles), unless the reader
 *  moves it. */
const REVEAL_GIVE_UP_MS = 2000
const REVEAL_FOLLOW_MS = 3000
/** The most entities the board draws together for the Focus Lens's Show on canvas: as many as one
 *  container keeps beside its window, so drawing one never puts back another. */
const SHOW_MAX = KEPT_PER_CONTAINER
/** The most entities gone to under Show only or Hide that stay drawn, whatever the filter says (the
 *  oldest go first). */
const REVEALED_MAX = 2 * SHOW_MAX
/** The search's Show only or Hide stands: a mode that leaves out, and matches to go by. */
const isFiltering = (s: { canvasFilterMode: string; matchUrnSet: ReadonlySet<string> }) =>
  s.canvasFilterMode !== 'highlight' && s.matchUrnSet.size > 0

/** An entity the board is going to: the path it was asked along (else as loaded), and who waits to
 *  hear where the reader landed. */
interface PendingReveal {
  id: string
  path?: readonly string[]
  landed?: (outcome: RevealOutcome) => void
}

/** What an entity is called on the board, for a note about where a reveal landed. */
const nameOf = (node: LineageNode | undefined, id: string) => String(node?.data?.label ?? id)
/** The arrangements by the names the board's switch gives them. */
const ARRANGEMENT_NAMES = { nested: 'Islands', flow: 'Flow', tree: 'Tree' } as const

// ── The functions the board reads while it renders ───────────────
// Each is made here, outside any render, from what it reads: memoised across renders, a function
// made in a render would keep that render alive — and, through what that render memoised, every
// render before it (useStableCallback.ts). Handlers are stable callbacks instead.
type Containment = ReturnType<typeof containmentIndexOf>
type EntityTypes = ReturnType<typeof useViewEntityTypes>
type TypeLook = { color: string; strokeStyle: 'solid' | 'dashed' | 'dotted'; label: string; oneWay: boolean }
const containsIn = (hierarchy: ReturnType<typeof useViewEntityTypeHierarchyMap>) => (t: string) => hierarchy[t]?.canContain ?? []
const entityIn = (nodeIndex: ReadonlyMap<string, LineageNode>, walked: ReadonlyMap<string, LineageNode>) =>
  (id: string) => nodeIndex.get(id) ?? walked.get(id)
const walkedIn = (walked: ReadonlyMap<string, LineageNode>) => (id: string) => walked.get(id) ?? null
const hasMoreIn = (exhausted: ReadonlyMap<string, number>, paging: ReturnType<typeof useCanvasStore.getState>['childPaging']) => (id: string) => {
  if (exhausted.has(id) || isTempUrn(id)) return false
  return paging[id]?.hasMore
}
const parentIn = (containment: Containment) => (id: string) => containment.parentEdgeOf.get(id)?.source
const siblingEdgesIn = (memory: OrderMemory, links: ReadonlyMap<string, readonly SiblingEdge[]>, settled: boolean) =>
  (container: string | null, kids: readonly string[]) => memory.edgesFor(container ?? TOP, kids, links.get(container ?? TOP) ?? NO_LINKS, settled)
const typeColorIn = (entityOf: (id: string) => LineageNode | undefined, entityTypes: EntityTypes) => (id: string) => {
  const type = String(entityOf(id)?.data?.type ?? '')
  return entityTypes.find((et) => et.id === type)?.visual?.color ?? generateColorFromType(type)
}
const branchColorIn = (tree: VisibleTree, typeColorOf: (id: string) => string) => (id: string) => {
  const item = tree.items.get(id)
  return typeColorOf(item?.kind === 'alias' ? item.of : id)
}
const overviewColorIn = (typeColorOf: (id: string) => string) =>
  (b: OverviewBlock) => (b.entity ? typeColorOf(b.entity) : 'rgb(var(--nx-accent-lineage-rgb))')
const mapColorIn = (entityTypes: EntityTypes, entityOf: (id: string) => LineageNode | undefined) => {
  const byType = new Map(entityTypes.map((et) => [et.id, et.visual?.color]))
  return (n: BoardNode) => {
    if (n.data.kind !== 'entity') return 'rgb(148 163 184 / 0.5)'
    const type = String(entityOf(n.id)?.data?.type ?? '')
    return byType.get(type) ?? generateColorFromType(type)
  }
}
const edgeColorIn = (relationshipTypes: ReturnType<typeof useViewRelationshipTypes>, containmentTypes: string[]) =>
  (type: string) => getEdgeTypeDefinition(type, relationshipTypes, containmentTypes).color
const lookIn = (typeLooks: ReadonlyMap<string, TypeLook>) => (line: BoardLine): LineLook => {
  const def = typeLooks.get(line.types[0] ?? 'AGGREGATED')
  const color = def?.color ?? 'rgb(148 163 184)'
  if (line.kind === 'link') return { color, dash: LINK_DASH, arrow: def?.oneWay ?? true, label: def?.label }
  return { color, dash: edgeDashArray(line.rollup, def?.strokeStyle) }
}
/** Where the reader is: as loaded — a tile or a skeleton, the container it stands in; in a trace, as
 *  the trace holds them. */
const focusParentIn = (containment: Containment, visible: VisibleTree, traceParentOf: ((id: string) => string | undefined) | undefined) =>
  (id: string) => (traceParentOf
    ? visible.items.get(id)?.parentId ?? traceParentOf(id)
    : containment.parentEdgeOf.get(id)?.source ?? visible.items.get(id)?.parentId ?? undefined)
/** Tree: the lane an item is drawn in — a deck sits in the lane below the card its row hangs from. */
const laneDepthIn = (layout: BoardLayout, visible: VisibleTree) => (id: string) => {
  const deck = layout.decks?.get(id)
  if (!deck) return visible.items.get(id)?.depth
  return deck.parent ? (visible.items.get(deck.parent)?.depth ?? -1) + 1 : 0
}
/** Show only: the matches and what holds them; Hide: all but the matches — and, either way, what is
 *  drawn all the same (`always`). */
const filterIn = (mode: string, always: ReadonlySet<string>, matches: ReadonlySet<string>, below: ReadonlyMap<string, number>) =>
  mode === 'isolate'
    ? (id: string) => always.has(id) || matches.has(id) || (below.get(id) ?? 0) > 0
    : (id: string) => always.has(id) || !matches.has(id)
/** A narrowed table's row: its name, as this view shows it, holds what was typed. */
const nameHasIn = (nodeIndex: ReadonlyMap<string, LineageNode>, persona: ReturnType<typeof usePersonaMode>, q: string) =>
  (k: string) => resolveEntityName(nodeIndex.get(k)?.data, persona, k).toLowerCase().includes(q)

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
  // How the view's load ended (CanvasRouter's, mirrored here): a load that failed or is still
  // warming is the router's overlay to tell, never an empty board.
  const hydrationStatus = useCanvasStore((s) => s.hydrationStatus)
  const selectNode = useCanvasStore((s) => s.selectNode)
  const clearSelection = useCanvasStore((s) => s.clearSelection)
  const drawerEdge = useCanvasStore((s) => s.drawerEdge)
  const nodeDrawerOpen = useCanvasStore((s) => !!s.drawerNodeId || !!s.drawerNodeIds)
  // Whether a click opens an entity's details (the persona's answer, or the reader's preference).
  const opensDetails = useOpensDetailsOnSelect()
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
  const hydration = useGraphHydration({ extraEdgeTypes: linkTypes, primeWhenAsked: true })
  const { cancelChildLoad, loadingNodes, failedNodes, exhaustedParents } = hydration
  // An entity staged in a draft (`urn:staged:…`) is not on the server: nothing is asked of it, and
  // a staged container opens to what was staged inside it.
  const { loadChildren: loadFromServer, loadChildrenBatch: loadBatchFromServer } = hydration
  const loadChildren = useStableCallback<typeof loadFromServer>(
    (id, options) => (isTempUrn(id) ? Promise.resolve(undefined) : loadFromServer(id, options)))
  const loadChildrenBatch = useStableCallback<typeof loadBatchFromServer>((ids, options) => {
    const real = ids.filter((id) => !isTempUrn(id))
    return real.length > 0 ? loadBatchFromServer(real, options) : Promise.resolve()
  })
  const feed = useExplorerTopLevelFeed()

  // ── A trace: a second frame, drawn in place of the board's own ──
  // `tracing`: a trace holds the board, from the press of Trace — the board takes no edits and
  // loads nothing of its own. `traceOn`: its walk holds what was traced, and the board draws it;
  // until then the board stays as it is.
  const trace = useBoardTrace(provider, { drawMax: DRAW_MAX })
  const tracing = trace.walk.isTracing
  const traceOn = trace.drawn
  const traceTree = trace.tree
  const traceHops = trace.hops
  const traceEntities = trace.entities
  /** The lock handlers read: set the moment Trace is pressed (before the walk's first render),
   *  cleared on the way out. */
  const tracingRef = useRef(false)
  useLayoutEffect(() => { tracingRef.current = tracing }, [tracing])
  const traceRef = useRef(trace)
  useLayoutEffect(() => { traceRef.current = trace })

  const nodeIndex = useMemo(() => nodeIndexOf(nodes), [nodes])
  const containment = useMemo(() => containmentIndexOf(edges, containmentTypes), [edges, containmentTypes])
  const canContain = useMemo(() => containsIn(hierarchy), [hierarchy])
  /** An entity the board draws: as loaded, else as a trace walked it (a trace never loads what
   *  it reaches into the canvas store). */
  const entityOf = useMemo(() => entityIn(nodeIndex, traceEntities), [nodeIndex, traceEntities])
  const pagerHasMore = useMemo(() => hasMoreIn(exhaustedParents, childPaging), [exhaustedParents, childPaging])

  // ── What the board shows ───────────────────────────────────────
  // Followed from one landing to the next: a landing's own entities, and those it gave a parent,
  // are counted again, not every loaded one.
  const [topLevel] = useState(() => new PassingNodes())
  const topLevelIds = useMemo(
    () => topLevel.of(nodes, containment, (node) => !containment.parentEdgeOf.has(node.id) && !isRevealOnly(node)).ids,
    [topLevel, nodes, containment])
  const topLevelCount = topLevelIds.size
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
  const liveSelection = useCanvasStore((s) => s.selectedNodeIds)
  // A trace's selection is its own: the board's rows keep the one it was left with.
  const [heldSelection, setHeldSelection] = useState<readonly string[] | null>(null)
  const selectedForRows = heldSelection ?? liveSelection
  // ── The search's Show only and Hide ─────────────────────────────
  const matchSet = useSearchStore((s) => s.matchUrnSet)
  const matchesBelow = useSearchStore((s) => s.ancestorMatchCounts)
  const filterMode = useSearchStore((s) => s.canvasFilterMode)
  const filtering = isFiltering({ canvasFilterMode: filterMode, matchUrnSet: matchSet })
  /** What go-tos and Show on canvas asked for while a filter stood: drawn all the same, until the
   *  filter is put away. */
  const [revealed, setRevealed] = useState<readonly string[]>(NO_IDS)
  const keepRevealed = useCallback((ids: readonly string[]) => {
    if (isFiltering(useSearchStore.getState())) setRevealed((cur) => [...new Set([...cur, ...ids])].slice(-REVEALED_MAX))
  }, [])
  useEffect(() => useSearchStore.subscribe((state) => {
    if (!isFiltering(state)) setRevealed((cur) => (cur.length === 0 ? cur : NO_IDS))
  }), [])
  // Show only draws the matches and what holds them; Hide draws all but the matches. Drawn all the
  // same, with what holds them: the selection, what a reveal keeps beside a window or asked for.
  const boardFilter = useMemo(() => {
    if (!filtering) return undefined
    const always = new Set<string>()
    const keep = (id: string) => {
      for (let p: string | undefined = id; p !== undefined && !always.has(p); p = containment.parentEdgeOf.get(p)?.source) always.add(p)
    }
    for (const id of selectedForRows) keep(id)
    for (const ids of keptMap.values()) for (const id of ids) keep(id)
    for (const id of revealed) keep(id)
    return filterIn(filterMode, always, matchSet, matchesBelow)
  }, [filtering, filterMode, matchSet, matchesBelow, selectedForRows, keptMap, revealed, containment])
  // ── Filter columns: a table's rows narrowed by name, on its card (this board's, never saved) ──
  const [columnFilters] = useState(() => new ColumnFilters())
  const columnsNarrowed = useSyncExternalStore(columnFilters.subscribe, columnFilters.all)
  const persona = usePersonaMode()
  // A narrowed table's rows: those whose name (as this view shows it) holds what was typed, and
  // the columns the server found for it — then, as everywhere, what the search lets through.
  const narrowed = useMemo(() => (columnsNarrowed.size === 0 ? undefined
    : new Map([...columnsNarrowed].map(([id, f]) => [id, {
      found: f.found?.urns ?? EMPTY_SET,
      matches: nameHasIn(nodeIndex, persona, f.query.toLowerCase()),
    }] as const))), [columnsNarrowed, nodeIndex, persona])
  const browseVisible = useMemo(() => probe.time('board.visible', () => buildVisibleTree({
    nodes, nodeIndex, containment, expanded, windows,
    loading: loadingNodes ?? EMPTY_SET, failed: failedNodes ?? EMPTY_SET, pagerHasMore,
    scopeRootId, canContain, frameWindow: WINDOW.frame, rowsWindow: WINDOW.rows, topMore,
    windowMax: WINDOW_MAX, kept: keptMap, filter: boardFilter, narrowed, drawMax: DRAW_MAX,
  })), [nodes, nodeIndex, containment, expanded, windows, loadingNodes, failedNodes, pagerHasMore, scopeRootId, canContain, topMore, keptMap, boardFilter, narrowed])
  // For the scale harness: a page landing takes no container's room. Between two boards the reader
  // changed nothing on, a container whose room fell while its own ask did not counts in
  // `budget.taken`.
  const budgetSeen = useRef<{ budget: VisibleTree['budget']; on: readonly unknown[] } | null>(null)
  useEffect(() => {
    if (!PROBES) return
    const on = [expanded, windows, scopeRootId, keptMap, boardFilter]
    const prev = budgetSeen.current
    const now = browseVisible.budget
    budgetSeen.current = { budget: now, on }
    if (now) probe.set('budget.room', now.room)
    if (!prev?.budget || !now || prev.on.some((v, i) => v !== on[i])) return
    let taken = 0
    for (const [id, g] of now.grants) {
      const was = prev.budget.grants.get(id)
      if (was && g.got < was.got && g.want >= was.want) taken++
    }
    if (taken > 0) probe.count('budget.taken', taken)
  }, [browseVisible, expanded, windows, scopeRootId, keptMap, boardFilter])
  // The lineage of what the board draws, read once it is drawn: of a page whose window draws 12,
  // the 12, and the rest as Show more draws them; of a page a hover warms, none.
  const { primeRows } = hydration
  useEffect(() => { primeRows(browseVisible.items.keys()) }, [browseVisible, primeRows])
  // In a trace, the trace's frame; the board's own is kept as it is, to come back to. What follows
  // from it (lines, layout, nodes) is the browse board's own wherever it would change the board.
  const visible = traceTree ?? browseVisible

  // ── Lineage ────────────────────────────────────────────────────
  const isContainment = useViewIsContainmentEdge()
  // Lineage (rolled up across levels) and links (the view's other types, drawn as loaded).
  const [split] = useState(() => new RelationshipSplit())
  const { relationships, linkEdges } = useMemo(() => split.of(edges, isContainment, linkTypes), [split, edges, isContainment, linkTypes])
  // The top level as loaded, whatever it holds — followed from one landing to the next.
  const [unplaced] = useState(() => new PassingNodes())
  // Focused inside a container, the rest of the graph as loaded: the entities beside the scope and
  // beside each container above it (the top level's included).
  const boundary = useMemo(() => {
    if (scope.length === 0) return NO_IDS
    const inPath = new Set(scope)
    const out: string[] = []
    const add = (ids: Iterable<string>) => {
      for (const id of ids) if (!inPath.has(id) && isDrawable(id, nodeIndex.get(id))) out.push(id)
    }
    // Nearest first — the siblings of each container on the path, innermost out — then the top
    // level, so a full top level never crowds out what lies right beside the scope.
    for (const id of [...scope.slice(0, -1)].reverse()) add(childrenOf(containment, id))
    add(unplaced.of(nodes, containment, (n) => !containment.parentEdgeOf.has(n.id)).ids)
    return [...new Set(out)].slice(0, MAX_BOUNDARY)
  }, [unplaced, scope, nodes, containment, nodeIndex])
  const frontier = useMemo(() => ({ ...lineFrontier(browseVisible), boundary }), [browseVisible, boundary])
  // What the server is asked about: never an entity staged in a draft, which it does not hold.
  const askFrontier = useMemo(() => ({
    rows: frontier.rows.filter((id) => !isTempUrn(id)),
    holders: frontier.holders.filter((id) => !isTempUrn(id)),
    boundary: boundary.filter((id) => !isTempUrn(id)),
  }), [frontier, boundary])
  const {
    aggregatedEdges,
    fetchAggregated,
    // What the roll-ups say of themselves: the board's data banners (CanvasDataBanners).
    truncated: aggregationTruncated,
    staleReason: aggregationStaleReason,
    degradedDetail: aggregationDegradedDetail,
    error: aggregationError,
    retryAggregated,
  } = useAggregatedLineage({ granularity: null })
  const { holderEdges, fetchHolders } = useHolderRollups(null)
  const lineageVersion = useAggregatedEdgesCacheVersion(provider?.scopeKey)
  // Asked once the board holds still; `answered` names the board whose lineage has landed.
  const askKey = `${lineageVersion}|${askFrontier.rows.join(',')}|${askFrontier.holders.join(',')}|${askFrontier.boundary.join(',')}`
  const [answered, setAnswered] = useState<string | null>(null)
  const asking = useRef<string | null>(null)
  const cells = useMemo(() => {
    const out: AggregatedEdgeInfo[] = []
    for (const s of aggregatedEdges.values()) if (s.state === 'collapsed') out.push(s.aggregated)
    for (const [id, c] of holderEdges) if (!aggregatedEdges.has(id)) out.push(c)
    return out
  }, [aggregatedEdges, holderEdges])
  const parentOf = useMemo(() => parentIn(containment), [containment])
  // The draft's staged edits. Lineage relationships deleted (or turned around) in it are gone from
  // the store, but the server's roll-ups count them until it is saved.
  const stagedList = useStagedChangesStore((s) => s.changes)
  const stagedDeletes = useMemo(() => {
    const out: LineageEdge[] = []
    const linked = new Set(linkTypes)
    for (const c of stagedList) {
      if (c.type !== 'delete_edge' && c.type !== 'reverse_edge') continue
      const edge = (c.before as { edge?: LineageEdge } | undefined)?.edge
      const type = edge && normalizeEdgeType(edge)
      if (edge && type && !isContainment(type) && !linked.has(type)) out.push(edge)
    }
    return out.length > 0 ? out : NO_EDGES
  }, [stagedList, isContainment, linkTypes])
  // Remembered between changes: lines that come out the same keep their objects, and a projection
  // that comes out the same is the last one — nothing drawn from it draws again.
  const [lineMemory] = useState(() => new LineMemory())
  const browseProjection = useMemo(() => {
    probe.set('lines.input', relationships.length)
    probe.set('lines.cells', cells.length)
    return probe.time('board.lines', () => lineMemory.project({ tree: browseVisible, parentOf, relationships, cells, frontier, links: linkEdges, stagedDeletes }))
  }, [lineMemory, browseVisible, parentOf, relationships, cells, frontier, linkEdges, stagedDeletes])
  // Where the draft's changes sit: a closed card holding one says "changed inside", and so does a
  // "+N more" (or a rows card's footer) whose window leaves one out. The staged edits and the
  // changes saved on the draft — of the latter, those loaded (whichever of the two is fewer to look
  // through), and the children a saved change gave a loaded container that the board has not loaded.
  const changeSet = useBranchStore((s) => (s.committedDiffHidden ? null : s.activeChangeSet))
  const changedAbove = useMemo(() => {
    const ids: string[] = []
    for (const c of stagedList) if (ENTITY_CHANGES.has(c.type)) ids.push(c.targetUrn ?? c.targetId)
    const byId = changeSet?.byEntityId
    if (byId && byId.size <= containment.parentEdgeOf.size) {
      for (const [id, c] of byId) if (c.kind === 'node' && containment.parentEdgeOf.has(id)) ids.push(id)
    } else if (byId) {
      for (const id of containment.parentEdgeOf.keys()) if (byId.get(id)?.kind === 'node') ids.push(id)
    }
    const gained = new Map<string, string>()
    for (const c of changeSet?.changes ?? []) {
      if (ids.length + gained.size >= CHANGES_MAX) break
      if (c.kind !== 'edge' || c.status !== 'added' || !c.sourceUrn || !c.targetUrn) continue
      if (containment.parentEdgeOf.has(c.targetUrn) || !isContainment(String(c.after?.edgeType ?? c.after?.type ?? ''))) continue
      gained.set(c.targetUrn, c.sourceUrn)
    }
    if (gained.size === 0) return changedAncestors(ids, parentOf)
    return changedAncestors([...ids, ...gained.keys()], (id) => gained.get(id) ?? parentOf(id))
  }, [stagedList, changeSet, containment, parentOf, isContainment])
  // The staged edits alone: the server's count of what a closed card holds (below) is of the changes
  // saved on the draft, so a card holding a staged one still says "changed inside" beside it.
  const stagedAbove = useMemo(() => {
    const ids: string[] = []
    for (const c of stagedList) if (ENTITY_CHANGES.has(c.type)) ids.push(c.targetUrn ?? c.targetId)
    return changedAncestors(ids, parentOf)
  }, [stagedList, parentOf])
  const [boardChanges] = useState(() => new BoardChanges())
  useEffect(() => {
    // A trace draws a frame of its own: nothing in it says "changed inside".
    if (traceOn) boardChanges.set(EMPTY_SET, EMPTY_SET)
    else {
      const { inside, behind } = changeMarks(browseVisible, changedAbove)
      boardChanges.set(inside, behind, changeMarks(browseVisible, stagedAbove).inside)
    }
  }, [boardChanges, browseVisible, changedAbove, stagedAbove, traceOn])
  // A trace's lines are its wires, where their ends are drawn.
  const projection = trace.lines ?? browseProjection
  // The top level arrives without relationships (its pages carry entities alone): the links between
  // its loaded entities are read once, when it holds still. Pages below bring their own. Followed
  // from one landing to the next, as the count above.
  const [topLinked] = useState(() => new PassingNodes())
  const topIds = useMemo(
    () => topLinked.of(nodes, containment, (n) => !containment.parentEdgeOf.has(n.id) && isDrawable(n.id, n) && !isTempUrn(n.id)).ids,
    [topLinked, nodes, containment])
  const topKey = useMemo(() => [...topIds].join('\u0000'), [topIds])
  useEffect(() => {
    if (!provider || linkTypes.length === 0 || topIds.size < 2 || tracing) return
    let cancelled = false
    const timer = setTimeout(() => {
      provider.getEdgesBetween([...topIds].slice(0, TOP_LINKS_MAX), linkTypes, TOP_LINKS_LIMIT)
        .then((found) => { if (!cancelled && found.length > 0) useCanvasStore.getState().addGraph([], found.map(toCanvasEdge)) })
        .catch((e) => console.warn('[graph] links between the top level could not be read', e))
    }, LINEAGE_SETTLE_MS)
    return () => { cancelled = true; clearTimeout(timer) }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- topKey: the top level's ids, by value
  }, [provider, linkTypes, topKey, tracing])
  // The legend's filter, per person and view: lineage shown or hidden whole, each link type alone.
  const visibility = useConnectionVisibility(activeView?.id ?? '')
  const hiddenTypes = visibility.hiddenTypes
  // The edge chips past what a side holds fold into one, their lines kept.
  const browseFolding = useMemo(() => foldStubs(browseProjection.lines, STUBS_PER_SIDE), [browseProjection])
  const traceFolding = useMemo(() => (trace.lines ? foldStubs(trace.lines.lines, STUBS_PER_SIDE) : null), [trace.lines])
  const folding = traceFolding ?? browseFolding
  // A trace is lineage: the legend's filter is the board's own.
  const shownHidden: ReadonlySet<string> = traceOn ? EMPTY_SET : hiddenTypes
  const drawn = useMemo(() => [
    ...(shownHidden.has(LINEAGE_KEY) ? [] : folding.lines),
    ...projection.links.filter((l) => !shownHidden.has(l.types[0])),
  ], [projection, folding, shownHidden])
  // Each drawn end's ports — and, per open container, the flows crossing its edge (a summary card's
  // figures), under `crossing:{id}`.
  const ports = useMemo(() => {
    if (shownHidden.has(LINEAGE_KEY)) return NO_PORTS
    const out = new Map(portCounts(projection))
    for (const [id, c] of crossings(drawn, (n) => visible.items.get(n)?.parentId)) {
      out.set(`crossing:${id}`, { in: c.in, out: c.out, beyondIn: 0, beyondOut: 0 })
    }
    return out
  }, [projection, shownHidden, drawn, visible])
  // A container's children read in their lineage's direction, and keep that order once it settles.
  const links = useMemo(() => siblingLinks(browseProjection.lines, browseVisible), [browseProjection, browseVisible])
  const [orderMemory] = useState(() => new OrderMemory())
  // Bumped by Tidy up: containers re-sort by their lineage as it is now.
  const [tidyEpoch, setTidyEpoch] = useState(0)
  const lineageSettled = answered === askKey
  const siblingEdges = useMemo(
    () => siblingEdgesIn(orderMemory, links, lineageSettled),
    // eslint-disable-next-line react-hooks/exhaustive-deps -- tidyEpoch: a Tidy up re-orders by the lineage the memory forgot
    [orderMemory, links, lineageSettled, tidyEpoch])
  const pins = useExplorer((s) => s.pins.nested)

  const density = usePreferencesStore((s) => s.canvasDensity) ?? 'comfortable'
  const showIds = usePreferencesStore((s) => s.showCanvasEntityIds) ?? true
  const showMinimap = usePreferencesStore((s) => s.showMinimap)
  const showGrid = usePreferencesStore((s) => s.showGrid)
  const idLine = persona === 'technical' && showIds
  const flowTokens = useMemo(() => boardTokens(density, { idLine, pathLine: true }), [density, idLine])
  const restTokens = useMemo(() => boardTokens(density, { idLine, pathLine: false }), [density, idLine])
  const browseTokens = arrangement === 'flow' ? flowTokens : restTokens
  // A trace is drawn in Flow, whatever the board's arrangement.
  const tokens = traceOn ? flowTokens : browseTokens
  const shownArrangement = traceOn ? 'flow' : arrangement

  // Flow: every card in one lineage layering, held in place while its lineage lands.
  const [flowMemory] = useState(() => new FlowMemory())
  const flowLinks = useMemo(() => {
    if (arrangement !== 'flow') return NO_LINKS
    const { items } = flowItems(browseVisible)
    return orderMemory.edgesFor(FLOW_KEY, items, flowEdges(browseProjection.lines, new Set(items)), lineageSettled)
  }, [arrangement, browseVisible, browseProjection, orderMemory, lineageSettled])

  // Tree: what a row's deck never folds away — the selection, and the cards the reader took out of
  // a deck (for this visit).
  const [unfolded, setUnfolded] = useState<ReadonlySet<string>>(EMPTY_SET)
  const featured = useMemo(
    () => (arrangement === 'tree' ? new Set([...selectedForRows, ...unfolded]) : EMPTY_SET),
    [arrangement, selectedForRows, unfolded])
  const [layoutCache] = useState(newLayoutCache)
  const browseLayout = useMemo<BoardLayout & Partial<Pick<FlowLayout, 'groups' | 'columns' | 'grid'>>>(
    () => probe.time('board.layout', () => arrangement === 'flow'
      ? layoutFlow({ tree: browseVisible, tokens: browseTokens, edges: flowLinks, memory: flowMemory, settled: lineageSettled })
      : layoutBoard(arrangement, {
        tree: browseVisible, tokens: browseTokens, direction, siblingEdges, pins, scopeRootId,
        cache: arrangement === 'nested' ? layoutCache : undefined,
        featured,
      })),
    [arrangement, browseVisible, browseTokens, direction, siblingEdges, pins, scopeRootId, layoutCache, flowLinks, flowMemory, lineageSettled, featured])
  // A trace in Flow's hop columns: upstream on the left, the focus in the middle, downstream on the
  // right. The Flow memory is neither read nor written: the board's own places stay its own.
  const traceLayout = useMemo(() => {
    if (!traceTree || !traceHops) return null
    const tree = traceTree
    const hops = traceHops
    return probe.time('board.layout', () => layoutFlow({
      tree, tokens: flowTokens, edges: NO_LINKS, memory: flowMemory, settled: true, columnOf: (id) => hops.get(id) ?? 0,
    }))
  }, [traceTree, traceHops, flowTokens, flowMemory])
  const layout: BoardLayout & Partial<Pick<FlowLayout, 'groups' | 'columns' | 'grid'>> = traceLayout ?? browseLayout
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
    () => boundaryStubs(browseFolding.lines).map((st) => (st.entity === FOLD ? { ...st, folded: browseFolding.folded.get(st.side) } : st)),
    [browseFolding])
  const browseFlowNodes = useMemo(() => {
    const board = probe.time('board.toFlow', () => toFlowNodes(browseVisible, browseLayout, arrangement, direction, flowCache))
    probe.set('board.nodes', board.length)
    return stubs.length === 0 ? board : [...board, ...toStubNodes(stubs, browseLayout, browseTokens)]
  }, [browseVisible, browseLayout, arrangement, direction, flowCache, stubs, browseTokens])
  // The trace's nodes, from a cache of their own: the board's stay as they are.
  const [traceFlowCache] = useState(newFlowCache)
  const traceNodes = useMemo(() => {
    if (!traceTree || !traceLayout) return null
    const board = probe.time('board.toFlow', () => toFlowNodes(traceTree, traceLayout, 'flow', direction, traceFlowCache))
    probe.set('board.nodes', board.length)
    return board
  }, [traceTree, traceLayout, direction, traceFlowCache])
  const flowNodes = traceNodes ?? browseFlowNodes
  // An entity's type colour (the tree's branches shade from a parent's to its child's).
  const typeColorOf = useMemo(() => typeColorIn(entityOf, entityTypes), [entityOf, entityTypes])
  // The tree's branches and lanes, each lane named for the type most of its cards are. A branch
  // into an alias takes the colour of the entity it stands for.
  const structure = useMemo<StructureLayerProps | undefined>(() => (
    shownArrangement === 'tree' && layout.rows && layout.lanes
      ? { rows: layout.rows, lanes: layout.lanes, levelGap: tokens.levelGap, foldedTo: layout.foldedTo, colorOf: branchColorIn(visible, typeColorOf) }
      : undefined
  ), [shownArrangement, layout, tokens, visible, typeColorOf])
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
  // An entity's grip pressed: set once the gesture exists (below, with the draft).
  const gripStart = useRef<BoardActions['grip']>(() => {})
  // A link drawn from an entity: its handle, C, "Connect To…" (edit/BoardConnect.tsx, below).
  const connectApi = useRef<BoardConnectApi | null>(null)

  // What handlers read: always the latest, never a re-created callback.
  const latest = useRef({ visible, layout, containment, nodeIndex, topLevelIds, loadingNodes, pagerHasMore, loadChildren, cancelChildLoad, askFrontier })
  useLayoutEffect(() => {
    latest.current = { visible, layout, containment, nodeIndex, topLevelIds, loadingNodes, pagerHasMore, loadChildren, cancelChildLoad, askFrontier }
  })

  // Ask about the board's lineage once it holds still: the roll-ups among its frontier (the pair
  // ledger asks only what changed), and of the frontier and the holders with the holders (so two
  // "+N more" tiles meet) and with what lies outside the scope.
  useEffect(() => {
    const { askFrontier: f } = latest.current
    if (f.rows.length === 0 || tracing) return
    const timer = setTimeout(() => {
      asking.current = askKey
      void Promise.allSettled([
        fetchAggregated(f.rows, f.rows),
        fetchHolders([...f.rows, ...f.holders], [...f.holders, ...f.boundary]),
      ])
        .then(() => { if (asking.current === askKey) setAnswered(askKey) })
    }, LINEAGE_SETTLE_MS)
    return () => clearTimeout(timer)
  }, [askKey, fetchAggregated, fetchHolders, tracing])

  // ── How lines are drawn ────────────────────────────────────────
  const renderMode = usePreferencesStore((s) => s.boardLineMode)
  const setBoardLineMode = usePreferencesStore((s) => s.setBoardLineMode)
  const lineBudget = usePreferencesStore((s) => s.autoStubThreshold)
  const lineWeight = usePreferencesStore((s) => s.lineWeight)
  const lineMotion = usePreferencesStore((s) => s.lineageMotion)
  const showDirection = usePreferencesStore((s) => s.showEdgeDirection)
  const frostedCards = usePreferencesStore((s) => s.frostedCards) ?? false
  const selectedIds = useCanvasStore((s) => s.selectedNodeIds)
  // ── What the board says: its status region (BoardAnnouncer) ────
  const [announcer] = useState(() => new BoardAnnouncer())
  const say = announcer.say
  /** An entity's name as the board has it loaded — or the trace has it. */
  const nameAt = useStableCallback((id: string) => nameOf(latest.current.nodeIndex.get(id) ?? traceRef.current.entities.get(id), id))
  // A selection of several, said as it changes ("3 selected"); one card's is read with the card. The
  // count last said is kept, so the selection a trace gives back on its way out is not said again.
  const heardSelection = useRef(selectedIds.length)
  useEffect(() => {
    const n = selectedIds.length
    const was = heardSelection.current
    heardSelection.current = n
    if (n === was || tracingRef.current) return
    if (n >= 2) say(`${n.toLocaleString()} selected`)
    else if (n === 0 && was >= 2) say('Nothing selected')
  }, [selectedIds.length, say])
  // Tree: a line to a card a row folded away meets its deck.
  const onBoard = useMemo(() => (layout.foldedTo ? foldIntoDecks(drawn, layout.foldedTo) : drawn), [drawn, layout])
  // A trace's lines are what it shows: drawn at rest, whatever the board does with its own.
  const lineMode: LineageRenderMode = traceOn ? (renderMode === 'raw' ? 'raw' : 'auto') : renderMode
  const presented = useMemo(
    () => presentLines(onBoard, lineMode, lineBudget, selectedIds),
    [onBoard, lineMode, lineBudget, selectedIds])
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
  const look = useMemo(() => lookIn(typeLooks), [typeLooks])
  // The lines the view's relationship display rules paint, and how — for the relationships each
  // line stands for. Not in a trace, whose lines stand for no relationships of their own (as the
  // Context View); a trace's cards keep theirs.
  const ruleMeta = useDisplayRuleMatchStore((s) => s.ruleMeta)
  const ruleEdgeMatches = useDisplayRuleMatchStore((s) => s.matchEdgesByRule)
  const [ruleLookMemory] = useState(() => new RuleLookMemory())
  const ruleLooks = useMemo(
    () => (traceOn ? undefined : ruleLookMemory.looks(ruleMeta, ruleEdgeMatches, onBoard)),
    [traceOn, ruleLookMemory, ruleMeta, ruleEdgeMatches, onBoard])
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
    arrangement: shownArrangement, tree: visible, layout, lines: onBoard,
    laneTitle: (depth) => namedLanes.find((l) => l.depth === depth)?.label ?? `Level ${depth + 1}`,
    // A trace's columns are its hops.
    columnTitle: traceOn
      ? (index, count) => (index < 0 ? flowColumnTitle(index, count) : traceColumnTitle(layout.columns?.[index]?.hop ?? 0))
      : flowColumnTitle,
  }), [shownArrangement, visible, layout, onBoard, namedLanes, traceOn])
  const overviewColor = useMemo(() => overviewColorIn(typeColorOf), [typeColorOf])
  // A click on a line opens what it stands for, resolved now: a line's id does not outlive the next
  // open or close.
  const onLineClick = useCallback((line: BoardLine) => {
    const { edges: storeEdges, openEdgeDrawer } = useCanvasStore.getState()
    openEdgeDrawer(targetFromLine({
      id: line.id, source: line.sourceEntity, target: line.targetEntity, types: line.types, edgeCount: line.weight,
      data: { members: line.members },
    }, (id) => storeEdges.find((e) => e.id === id)))
  }, [])
  /** Opens the board's context menu (the interactions' — set below, once they exist). */
  const openContextMenu = useRef<(event: React.MouseEvent, target: ContextMenuTarget) => void>(() => {})
  /** The line right-clicked: its menu offers Details, and — for a line that is one relationship —
   *  Delete and Reverse. Kept as right-clicked: a line's id does not outlive the next open or close. */
  const [menuLine, setMenuLine] = useState<BoardLine | null>(null)
  /** The entity "Move to another parent…" was chosen for (its dialog is open). */
  const [moveParentFor, setMoveParentFor] = useState<string | null>(null)
  /** Link to… is open: its popover is mounted only then (closed, it read the whole store on every
   *  landing). */
  const linkOpen = useCreateLinkStore((s) => s.isOpen)
  const askOpen = moveParentFor != null || linkOpen
  const onLineContextMenu = useCallback((line: BoardLine, event: React.MouseEvent) => {
    setMenuLine(line)
    openContextMenu.current(event, { type: 'edge', id: line.id, source: line.sourceEntity, target: line.targetEntity })
  }, [])
  // Tree: lines between its lanes, or back along one, run through the gaps between lanes.
  const treeRouting = useMemo<TreeRouting | undefined>(() => (
    shownArrangement === 'tree' && layout.lanes
      ? {
        lanes: layout.lanes,
        extents: layout.extents,
        depthOf: laneDepthIn(layout, visible),
      }
      : undefined
  ), [shownArrangement, layout, visible])
  // Calm at rest. Islands and Tree: a line between siblings — in one island, along one row (forward:
  // a line back along a row takes the gaps between lanes) — reads as usual; any other line leaves
  // its island or its row and crosses the board, so at rest it stays quiet (faint, thin) and never
  // reads as the board's structure. Pointed at or selected, every line is drawn in full. (Flow's
  // lines are its story: none is quiet.)
  const quietLines = useMemo<ReadonlySet<string> | undefined>(() => {
    if (shownArrangement === 'flow') return undefined
    const holderOf = (node: string) => layout.decks?.get(node)?.parent ?? visible.items.get(node)?.parentId ?? null
    const xOf = (node: string) => layout.absolute.get(node)?.x ?? 0
    const back = (l: BoardLine) => shownArrangement === 'tree' && xOf(l.target.node) <= xOf(l.source.node)
    const picked = new Set(selectedIds)
    return new Set(presented.shown
      .filter((l) => (holderOf(l.source.node) !== holderOf(l.target.node) || back(l))
        && !picked.has(l.sourceEntity) && !picked.has(l.targetEntity))
      .map((l) => l.id))
  }, [shownArrangement, presented, layout, visible, selectedIds])
  const lineLayer = useMemo<LineLayerProps>(() => ({
    shown: presented.shown,
    quiet: quietLines,
    fan: lineMode === 'click' || !presented.budgeted ? null : lineBudget,
    look,
    weight: lineWeight,
    showDirection,
    moveAtRest: lineMotion === 'all',
    slots,
    tree: treeRouting,
    rules: ruleLooks,
    onLineClick,
    onLineContextMenu,
  }), [presented, quietLines, lineMode, lineBudget, look, lineWeight, showDirection, lineMotion, slots, treeRouting, ruleLooks, onLineClick, onLineContextMenu])

  // What lights when the reader points: every line, the selection, the reader's motion.
  const [focus] = useState(() => new BoardFocus())
  useEffect(() => { focus.setLines(onBoard) }, [focus, onBoard])
  // Where the keyboard is: the card Tab lands on, the card with its focus (a11y/useBoardKeys.ts).
  const [cursor] = useState(() => new BoardCursor())
  /** Where focus is as the reader acts — or nothing, when it is the navigator's, which keeps its own
   *  (the page, the board, its chrome and a menu it opened all hand it on). */
  const focusFrom = useStableCallback((): Element | null => {
    const el = document.activeElement ?? document.body
    return el.closest('[data-panel="graph-navigator"]') ? null : el
  })
  /** After an action the reader took, focus goes on to `id` once it is drawn — but not from the
   *  navigator, nor once the reader has taken focus elsewhere (BoardTabStop). `from`: where focus
   *  was when they acted (an action that lands later passes what it found then). */
  const focusAfter = useStableCallback((id: string | null | undefined, from: Element | null = focusFrom()) => {
    if (id && from) cursor.focus(id, from)
  })
  /** When the board's own camera move lands (a trace's way back): until then, the keeper of focus
   *  reaches no card against it (BoardTabStop). */
  const ownMoveLands = useRef(0)
  const ownMoveLeft = useStableCallback(() => ownMoveLands.current - performance.now())
  /** The card a dialog was asked for (Move to another parent…, Link to…): once it closes, and gave
   *  focus back to nothing — what opened it (a menu item, the card's own tools) went with the card's
   *  focus — the card has it back. */
  const askedFor = useRef<string | null>(null)
  useEffect(() => {
    if (askOpen) return
    const id = askedFor.current
    askedFor.current = null
    if (!id) return
    // After the dialog's own return of focus, a tick after it closes.
    const t = setTimeout(() => {
      const now = document.activeElement
      if (!now || now === document.body) focusAfter(id, document.body)
    }, 0)
    return () => clearTimeout(t)
  }, [askOpen, focusAfter])
  const [boardPorts] = useState(() => new BoardPorts())
  useEffect(() => { boardPorts.set(ports) }, [boardPorts, ports])
  useEffect(() => { focus.select(selectedIds) }, [focus, selectedIds])
  // What holds what, for where the reader is.
  const traceParentOf = trace.frame?.parentOf
  const focusParentOf = useMemo(() => focusParentIn(containment, visible, traceParentOf), [containment, visible, traceParentOf])
  useEffect(() => { focus.setParents(focusParentOf) }, [focus, focusParentOf])
  useEffect(() => { focus.configure(lineMotion, lineMode !== 'click') }, [focus, lineMotion, lineMode])
  // What each card reads of a trace: whether one holds the board, the card's part in it, and the
  // entities its walk brought. Only cards whose mark changes re-render.
  const [boardTrace] = useState(() => new BoardTrace())
  useEffect(() => {
    const view = trace.view
    if (!view || !traceTree || !traceHops) { boardTrace.set(tracing, NO_MARKS, traceEntities); return }
    const marks = new Map<string, TraceMark>()
    for (const lane of view.lanes) {
      for (const [id, card] of lane.cards) {
        if (!traceTree.items.has(id)) continue
        marks.set(id, { role: card.role, hop: traceHops.get(id) ?? 0, onLineage: card.onLineage, ...(card.approx != null ? { approx: card.approx } : {}) })
      }
    }
    boardTrace.set(tracing, marks, traceEntities)
  }, [boardTrace, tracing, trace.view, traceTree, traceHops, traceEntities])
  // For the harness's hover budget: the focus store, to count what a hover notifies.
  useEffect(() => {
    if (PROBES) (window as unknown as { __gxFocus?: BoardFocus }).__gxFocus = focus
  }, [focus])

  // ── The camera ─────────────────────────────────────────────────
  const [rf, setRf] = useState<ReactFlowInstance<BoardNode, Edge> | null>(null)
  // The board's glides: React Flow has each change's final places at once; the glide, where each
  // moved card is drawn on its way there.
  const [glide] = useState(() => new Glide())
  /** Going inside a container: the camera dives into it, then the board focuses there (`goTo`). */
  const diving = useRef(false)
  /** The camera is moving (a fit, a follow, a hand), or the board's second framing is due
   *  (`reframed`): either way it is not where it will come to rest. */
  const cameraMoving = useRef(false)
  const reframeDue = useRef(false)
  // For the scale harness (scripts/graph-scale.mjs): the no-overlap gate over what the board draws
  // (and, settled, that React Flow draws exactly where the layout put it), a sampler for glides,
  // a promise that the board has settled — no page in flight, no glide, no dive into a container
  // under way, lineage landed — and one that its camera has come to rest.
  useEffect(() => {
    if (!PROBES || !rf) return
    const w = window as unknown as Record<string, unknown>
    const drawn = () => {
      const nested = explorer.getState().arrangement === 'nested'
      const now = glide.current()
      const gliding = new Set<string>()
      return {
        nested,
        gliding,
        nodes: rf.getNodes().map((n) => {
          const parent = nested ? n.parentId ?? null : null
          // How React Flow stacks it, and whether it is an open frame (toFlow's rule).
          const internal = rf.getInternalNode(n.id)
          const stack = { z: internal?.internals.z, frame: nested && n.data.kind === 'entity' && n.data.entity.display === 'frame' }
          // Mid-glide, a moved card is where the glide draws it: React Flow has it where it goes.
          const b = now?.at(n.id)
          if (b) {
            gliding.add(n.id)
            return { id: n.id, parent, x: b.x, y: b.y, w: b.w, h: b.h, ...stack }
          }
          const at = internal?.internals.positionAbsolute ?? n.position
          return { id: n.id, parent, x: at.x, y: at.y, w: n.width ?? 0, h: n.height ?? 0, ...stack }
        }),
      }
    }
    const gliding = () => glide.active
    // A top-level page in flight counts: until it lands, the lineage it will ask for is not asked.
    const settledNow = () => w.__gxLineageSettled === true && (latest.current.loadingNodes?.size ?? 0) === 0
      && !useExplorerTopLevelFeed.getState().loading && !gliding() && !diving.current
    w.__gxCheck = () => {
      const { nested, nodes } = drawn()
      return geometryCheck(nodes, { nested, expected: settledNow() ? latest.current.layout.absolute : undefined, layers: { frames: Z.structure, cards: Z.card } })
    }
    // Over a glide: the most problems the gate finds in a frame, and the most crossings between a
    // gliding card and a still one (R7.8: recorded, not gated).
    w.__gxSample = (ms: number) => new Promise((resolve) => {
      let frames = 0
      let worst = 0
      let crossings = 0
      const until = performance.now() + ms
      const tick = () => {
        const { nested, nodes, gliding } = drawn()
        worst = Math.max(worst, geometryCheck(nodes, { nested }).count)
        if (gliding.size > 0) crossings = Math.max(crossings, glideCrossings(nodes, gliding))
        frames += 1
        if (performance.now() < until) requestAnimationFrame(tick)
        else resolve({ frames, worst, crossings })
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
    // The camera at rest, with no framing due: what the harness waits for before it moves the camera
    // itself (a settled board can still be framed once more when its lineage lands). Apart from
    // settling, so the timings the budgets hold stay the board's own work.
    w.__gxCameraStill = (timeoutMs = 5_000) => new Promise((resolve) => {
      const until = performance.now() + timeoutMs
      let calm = 0
      const poll = () => {
        calm = !cameraMoving.current && !reframeDue.current ? calm + 1 : 0
        if (calm >= 2) resolve(true)
        else if (performance.now() > until) resolve(false)
        else setTimeout(poll, 50)
      }
      poll()
    })
    // Containers' first pages, through the loader Open level uses, without opening them (as a
    // hover's prefetch loads): how scale-100k gets to 100,000 loaded.
    w.__gxLoad = (ids: readonly string[]) => loadChildrenBatch(ids)
    // Where each card is drawn now, by id (graph-shot's morph fixture follows a glide by it).
    w.__gxDrawn = () => Object.fromEntries(drawn().nodes.map((n) => [n.id, [n.x, n.y]]))
  }, [rf, explorer, loadChildrenBatch, glide])
  // Opening or closing a card keeps it still on screen: the camera follows it by however far the
  // layout moved it, in the same glide (in Flow, an open container is where its first card is) —
  // on the cards' own curve, in a straight line, so it never drifts against them. A switch of
  // arrangement keeps one card still the same way, through the longer morph.
  const anchor = useRef<{ id: string; before: Box; morph?: boolean } | null>(null)
  // Going to an entity (below): the one asked for, until the board draws it — and once there, the
  // camera keeps it where it put it while the board settles around it.
  const pendingReveal = useRef<PendingReveal | null>(null)
  const following = useRef<{ id: string; box: Box; zoom: number; until: number } | null>(null)
  // In a trace, what was traced holds still the same way while the walk's waves add hops beside
  // it — unless a card the reader opened or closed is the one held.
  const traceHeld = useRef<{ id: string; box: Box } | null>(null)
  /** Where the camera is gliding to (a trace's framing): a move during the glide starts from
   *  there, not from wherever the glide has got to. */
  const cameraAim = useRef<{ at: Camera; until: number } | null>(null)
  const tracedUrn = traceOn ? trace.walk.tracedUrn : null
  useLayoutEffect(() => {
    const held = traceHeld.current
    const focusBox = tracedUrn ? boxOf(layout, visible, tracedUrn) : undefined
    traceHeld.current = tracedUrn && focusBox ? { id: tracedUrn, box: focusBox } : null
    const a: { id: string; before: Box; morph?: boolean } | null = anchor.current
      ?? (held && held.id === tracedUrn ? { id: held.id, before: held.box } : null)
    if (!a || !rf) return
    anchor.current = null
    const after = boxOf(layout, visible, a.id)
    if (!after) return
    const dx = after.x - a.before.x
    const dy = after.y - a.before.y
    if (dx === 0 && dy === 0) return
    const aim = cameraAim.current && performance.now() < cameraAim.current.until ? cameraAim.current : null
    const vp = aim?.at ?? rf.getViewport()
    const duration = reducedMotion() ? 0 : a.morph ? MORPH_MS : TWEEN_MS
    const next = { x: vp.x - dx * vp.zoom, y: vp.y - dy * vp.zoom, zoom: vp.zoom }
    if (aim) cameraAim.current = { at: next, until: Math.max(aim.until, performance.now() + duration) }
    void rf.setViewport(next, { duration, ease: easeOut, interpolate: 'linear' })
  }, [layout, visible, rf, tracedUrn])
  // A trace is framed once, when it is first drawn: what was traced and the hops either side of it.
  const frameTrace = useRef(false)
  /** Where focus was as the reader asked for a trace: once the trace is drawn, focus goes on to what
   *  was traced (`focusAfter`). Undefined: no trace asked for, since. */
  const traceFocusFrom = useRef<Element | null | undefined>(undefined)
  useEffect(() => {
    if (!frameTrace.current || !rf || !traceLayout || !traceHops || !traceTree) return
    frameTrace.current = false
    // What was traced takes focus (if the reader asked for the trace from where focus is the board's
    // to move on): its card — or, opened in the trace (Flow draws it as its cards), the first of them.
    const from = traceFocusFrom.current
    traceFocusFrom.current = undefined
    if (from !== undefined) {
      const traced = traceRef.current.walk.tracedUrn
      const drawn = (id: string) => traceLayout.absolute.has(id) && traceTree.items.get(id)?.kind === 'entity'
      const y = (id: string) => traceLayout.absolute.get(id)!.y
      focusAfter(traced && drawn(traced) ? traced
        : [...traceHops].filter(([id, hop]) => hop === 0 && drawn(id)).map(([id]) => id).sort((a, b) => y(a) - y(b))[0], from)
    }
    const near = [...traceLayout.absolute].filter(([id]) => Math.abs(traceHops.get(id) ?? 0) <= 1).map(([, b]) => b)
    const boxes = near.length > 0 ? near : [...traceLayout.absolute.values()]
    if (boxes.length === 0) return
    let x0 = Infinity
    let y0 = Infinity
    let x1 = -Infinity
    let y1 = -Infinity
    for (const b of boxes) {
      x0 = Math.min(x0, b.x)
      y0 = Math.min(y0, b.y)
      x1 = Math.max(x1, b.x + b.w)
      y1 = Math.max(y1, b.y + b.h)
    }
    const el = document.querySelector('[data-testid="graph-board"]')?.getBoundingClientRect()
    const w = el?.width ?? 0
    const h = el?.height ?? 0
    const cam = revealCamera({ x: x0, y: y0, w: x1 - x0, h: y1 - y0 }, { w, h, zoom: 1.1 })
    // Taller than the view: level with what was traced, not the top of its columns.
    const focus = traceRef.current.walk.tracedUrn ? boxOf(traceLayout, traceTree, traceRef.current.walk.tracedUrn) : undefined
    const cy = focus && (y1 - y0) * cam.zoom > h * 0.9 ? focus.y + focus.h / 2 : cam.y
    const at = { x: w / 2 - cam.x * cam.zoom, y: h / 2 - cy * cam.zoom, zoom: cam.zoom }
    const duration = reducedMotion() ? 0 : MORPH_MS
    cameraAim.current = { at, until: performance.now() + duration }
    void rf.setViewport(at, { duration, ease: easeOut, interpolate: 'linear' })
  }, [rf, traceLayout, traceHops, traceTree, focusAfter])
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
    reframeDue.current = true
    // After the re-sort's glide, so the frame is the board's final shape.
    const timer = setTimeout(() => {
      reframeDue.current = false
      if (!cameraTouched.current) void rf.fitView({ padding: 0.12, maxZoom: 1.1, duration: reducedMotion() ? 0 : 300 })
    }, TWEEN_MS + 40)
    return () => {
      clearTimeout(timer)
      reframeDue.current = false
    }
  }, [lineageSettled, rf])
  /** The reader acted — a press or a key anywhere on the board: an entity just gone to stops
   *  pulling the camera back to it, and the board is not framed again when its lineage lands. */
  const letGo = useCallback(() => {
    following.current = null
    cameraTouched.current = true
  }, [])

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
  const loadInView = useStableCallback(() => {
    const L = latest.current
    const board = document.querySelector('[data-testid="graph-board"]')?.getBoundingClientRect()
    if (!rf || !board || restoring.current || tracingRef.current) return
    const { x, y, zoom } = rf.getViewport()
    const margin = 200 / zoom
    const view = { x0: -x / zoom - margin, y0: -y / zoom - margin, x1: (board.width - x) / zoom + margin, y1: (board.height - y) / zoom + margin }
    const pending: string[] = []
    for (const item of L.visible.items.values()) {
      if (item.kind !== 'entity' || !item.expanded || item.loadedChildren > 0 || item.childCount === 0) continue
      // One the board has no room for draws nothing yet: its page waits until it has some.
      if (item.loading || item.failed || item.empty || item.cutTo === 0 || L.loadingNodes.has(item.id)) continue
      const b = L.layout.absolute.get(item.id)
      if (!b || b.x > view.x1 || b.x + b.w < view.x0 || b.y > view.y1 || b.y + b.h < view.y0) continue
      pending.push(item.id)
      if (pending.length >= RESTORE_BATCH) break
    }
    if (pending.length > 0) void loadChildrenBatch(pending)
  })
  // What is in view, for the structure navigator's bars: the entities and rows on screen, and the
  // containers they are drawn in — published whenever the camera rests and when the board changes.
  const [boardView] = useState(() => new BoardView())
  const publishInView = useStableCallback(() => {
    const L = latest.current
    const board = document.querySelector('[data-testid="graph-board"]')?.getBoundingClientRect()
    if (!rf || !board || tracingRef.current) return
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
  })
  // With rf: the board's instance arrives a render late, and both read it.
  useEffect(() => {
    const timer = setTimeout(() => { loadInView(); publishInView() }, LINEAGE_SETTLE_MS)
    return () => clearTimeout(timer)
  }, [visible, layout, rf, loadInView, publishInView])

  const onMoveEnd = useStableCallback((event: MouseEvent | TouchEvent | null, viewport: Camera) => {
    cameraMoving.current = false
    // A trace's camera is its own: the board's is kept to come back to.
    if (tracingRef.current) return
    camera.current = viewport
    if (event) saveSoon.current?.()
    loadInView()
    publishInView()
  })

  // A restored board's open containers load their first pages, level by level, until what it
  // has open is drawn (or the budget is spent); then opening is the reader's again.
  useEffect(() => {
    if (!restoring.current || tracing) return
    const pending: string[] = []
    for (const item of browseVisible.items.values()) {
      if (item.kind !== 'entity' || !item.expanded || item.loadedChildren > 0) continue
      // One the board has no room for loads once it has (in view, as the reader closes something).
      if (item.loading || item.failed || item.empty || item.childCount === 0 || item.cutTo === 0) continue
      pending.push(item.id)
      if (pending.length >= RESTORE_BATCH) break
    }
    if (pending.length > 0 && restoreBudget.current > 0) {
      restoreBudget.current -= pending.length
      void loadChildrenBatch(pending)
    } else if (hydrationPhase === 'complete' && (loadingNodes?.size ?? 0) === 0) {
      restoring.current = false
    }
  }, [browseVisible, loadChildrenBatch, hydrationPhase, loadingNodes, tracing])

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
  const setDefault = useStableCallback(async (next: GraphArrangement | null) => {
    if (!viewId) return
    setSavingDefault(true)
    try {
      const saved = await updateViewArrangement(viewId, next && withoutStaged(next))
      useSchemaStore.getState().addOrUpdateView(viewToViewConfig(saved))
      notify('success', next ? 'Saved as this view’s default arrangement.' : 'Cleared this view’s default arrangement.')
    } catch (e) {
      notify('error', `Couldn’t save the view’s default: ${(e as Error).message}`)
    } finally {
      setSavingDefault(false)
    }
  })
  const resetToDefault = useStableCallback(() => {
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
  })
  const saveDefaultWhyNot = !canEditView ? 'Only people who can edit this view set its default'
    : inDraft ? 'Set on the published view: a draft changes the graph, not this'
    : null

  // ── Actions ────────────────────────────────────────────────────
  const loadMoreTopLevel = useStableCallback(async () => {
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
  })

  // ── Arranging by hand ──────────────────────────────────────────
  // A card let go is kept where it was put, inside what holds it (in its content's coordinates).
  const onNodeDrop = useStableCallback((id: string, at: { x: number; y: number }) => {
    if (tracingRef.current) return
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
  })
  /** Cards moved by hand back in line, and the order back to the lineage as it is now — in one
   *  container, or across the board. */
  const tidy = useStableCallback((containerId?: string) => {
    const all = Object.keys(explorer.getState().pins.nested)
    explorer.getState().unpin(containerId ? all.filter((k) => k.startsWith(`${containerId}>`)) : all)
    orderMemory.forget(containerId ? [containerId] : undefined)
    setTidyEpoch((n) => n + 1)
  })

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
  const goTo = useStableCallback((path: readonly string[], opts: {
    diveInto?: string
    pulse?: string
    /** Focus goes on to this, drawn in the new scope. */
    focusOn?: string
    /** Backing out: focus goes on to the container left (or, past one that won't be drawn closed,
     *  the deepest that will be). */
    focusLeft?: boolean
  } = {}) => {
    if (tracingRef.current) return
    const L = latest.current
    const box = opts.diveInto ? L.layout.absolute.get(opts.diveInto) : undefined
    const before = explorer.getState().scope
    const cameFrom = before.at(-1)
    const from = opts.focusOn || opts.focusLeft ? focusFrom() : null
    const apply = () => {
      diving.current = false
      explorer.getState().setScope(path)
      const root = path.at(-1)
      if (root && childrenOf(latest.current.containment, root).length === 0) void latest.current.loadChildren(root)
      pendingFrame.current = { pulse: opts.pulse ?? (cameFrom && !path.includes(cameFrom) ? cameFrom : undefined) }
      if (root !== cameFrom) say(root ? `Now inside ${nameAt(root)}` : 'Now at the top level')
      if (opts.focusOn) focusAfter(opts.focusOn, from)
      else if (opts.focusLeft && cameFrom && !path.includes(cameFrom)) {
        // The steps backed out of: the first is drawn in the new scope, each after it only while what
        // holds it is open.
        const left = before.slice(path.length)
        const open = explorer.getState().expanded
        let to = left[0]
        for (let i = 1; i < left.length && open.has(left[i - 1]); i++) to = left[i]
        focusAfter(to, from)
      }
    }
    // The new board is framed once more when its lineage lands, unless the reader moves first.
    reframed.current = false
    cameraTouched.current = false
    following.current = null
    if (rf && box && !reducedMotion()) {
      diving.current = true
      void rf.fitBounds({ x: box.x, y: box.y, width: box.w, height: Math.min(box.h, 400) }, { padding: 0.2, duration: 220 })
      setTimeout(apply, 220)
    } else {
      apply()
    }
  })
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
    if (scope.length === 0 || tracing) return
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
  }, [scope, nodeIndex, containment, loadingNodes, failedNodes, pagerHasMore, loadChildren, explorer, tracing])

  // ── Go there: draw an entity, then bring it into view ──────────
  // Back out of the scope as far as needed, open what is closed on the way, widen a window that
  // leaves it out (or, past a window's cap, focus inside) — a step at a time, as each change is
  // drawn — then bring it into view and pulse it. If the board has not drawn it in a while, it
  // focuses inside what holds it.
  /** Where an entity is drawn: its box — a row's strip of its card — or, in Flow, an open
   *  container's cards together. */
  const revealBoxOf = useStableCallback((id: string): Box | undefined => {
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
  })
  /** One step of the way to drawing an entity: out of the scope as far as needed, open what is
   *  closed on the way, widen a window that leaves it out (or keep it beside the window). */
  const drawToward = useStableCallback((id: string, path: readonly string[] | undefined) => {
    const L = latest.current
    // Tree: folded into its row's deck — taken out of it.
    if (L.layout.foldedTo?.has(id)) {
      setUnfolded((cur) => new Set([...cur, id]))
      return
    }
    const s = explorer.getState()
    const keptHere = keptIndex(s.kept)
    const plan = revealPlan(id, {
      path: path ?? pathTo(id),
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
        // Short of room, it draws what the board had room for: a step past that is kept beside it.
        if (item.cutTo != null) return { window: item.cutTo, step: 1, max: item.cutTo }
        const rows = item.display === 'rows'
        return {
          window: s.windows[id] ?? (rows ? WINDOW.rows : WINDOW.frame),
          step: rows ? WINDOW.rowsStep : WINDOW.frameStep,
          max: rows ? WINDOW.rowsMax : WINDOW.frameMax,
          free: rows,
        }
      },
      room: L.visible.budget?.room,
      revealOnly: (id) => isRevealOnly(L.nodeIndex.get(id)),
      kept: (container, id) => !!keptHere.get(container ?? TOP)?.has(id),
      // As the board's top: not an entity held by one loaded too (a containment loop).
      atTop: (id) => { const p = L.containment.parentEdgeOf.get(id)?.source; return p === undefined || !L.nodeIndex.has(p) },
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
  })
  const advanceReveal = useStableCallback(() => {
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
      pending.landed?.({ landedOn: 'hit', urn: pending.id, displayName: nameOf(latest.current.nodeIndex.get(pending.id) ?? traceRef.current.entities.get(pending.id), pending.id) })
      return
    }
    // In a trace, what the trace opened is all the way there is.
    if (tracingRef.current) return
    drawToward(pending.id, pending.path)
  })
  // Each change the board draws may be the one that draws it.
  useEffect(() => { advanceReveal() }, [visible, layout, rf, advanceReveal])
  /** Entities the board is drawing together (the Focus Lens's Show on canvas), and the end of the
   *  wait for them. */
  const pendingShow = useRef<{ ids: readonly string[]; paths: ReadonlyMap<string, readonly string[]>; done: (current?: boolean) => void } | null>(null)
  const advanceShow = useStableCallback(() => {
    const show = pendingShow.current
    if (!show) return
    const undrawn = show.ids.filter((id) => !revealBoxOf(id))
    if (undrawn.length === 0) { show.done(); return }
    for (const id of undrawn) drawToward(id, show.paths.get(id))
  })
  useEffect(() => { advanceShow() }, [visible, layout, advanceShow])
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
  const goThere = useStableCallback((id: string, path?: readonly string[]): Promise<RevealOutcome> => new Promise((resolve) => {
    // A reveal asked before this one landed lands nowhere now.
    pendingReveal.current?.landed?.(LANDED_NOWHERE)
    // Under Show only or Hide, what the reader goes to is drawn all the same (a trace's own aside).
    if (!tracingRef.current) keepRevealed([id])
    // Where it landed, said: the entity and what holds it (in a trace, the entity alone).
    const landed = (outcome: RevealOutcome) => {
      if (outcome.landedOn === 'hit' && outcome.urn) {
        const at = nameAt(outcome.urn)
        const parent = tracingRef.current ? undefined : latest.current.containment.parentEdgeOf.get(outcome.urn)?.source
        say(tracingRef.current ? `Now at ${at}` : parent ? `Now at ${at}, in ${nameAt(parent)}` : `Now at ${at}, at the top level`)
      }
      resolve(outcome)
    }
    const pending: PendingReveal = { id, path, landed }
    pendingReveal.current = pending
    // The reader asked for the camera: the board is not framed over it when its lineage lands.
    cameraTouched.current = true
    advanceReveal()
    setTimeout(() => {
      if (pendingReveal.current !== pending) return
      pendingReveal.current = null
      const L = latest.current
      // Still not drawn: focused inside what holds it, it is — if the board can draw it at all
      // (a trace never focuses inside).
      if (!tracingRef.current && isDrawable(id, L.nodeIndex.get(id))) {
        goTo(path ?? pathTo(id), { pulse: id })
        landed({ landedOn: 'hit', urn: id, displayName: nameOf(L.nodeIndex.get(id), id) })
        return
      }
      const deepest = [...(path ?? pathTo(id))].reverse().find((step) => revealBoxOf(step))
      landed(deepest ? { landedOn: 'ancestor', urn: deepest, displayName: nameOf(L.nodeIndex.get(deepest), deepest) } : LANDED_NOWHERE)
    }, REVEAL_GIVE_UP_MS)
  }))
  // ── Trace: in and out ──────────────────────────────────────────
  /** The board as the reader left it for a trace — its camera and selection — put back on exit. */
  const browseSnap = useRef<{ camera: Camera | null; nodes: string[]; edges: string[]; active: string | null } | null>(null)
  /** Stops Open level (defined below). */
  const cancelOpenLevel = useRef<() => void>(() => {})
  /** The trace dock opened up (its tabs), or just its title bar. */
  const [dockExpanded, setDockExpanded] = useState(false)
  /** Writes what the reader has open in the trace to its history entry (the session's, below). */
  const flushTrace = useRef<() => void>(() => {})
  /** Every way into a trace comes here — a new one, one from the history, a link, a kept one. The
   *  board locks at once — before the walk's first render — and what it had in flight is dropped,
   *  so nothing lands behind the trace; then `then` runs. */
  const enterTrace = useStableCallback((then: () => void) => {
    // Focus goes on to the trace from wherever it was — the navigator too, which gives way to it.
    const from = document.activeElement ?? document.body
    // A trace closes the drawer: a drawer move, held — whole — while it has edits not staged yet.
    useCanvasStore.getState().requestDrawerMove(() => {
      const store = useCanvasStore.getState()
      store.closeNodeDrawer()
      if (!tracingRef.current) {
        // A board not framed yet (a trace a link opened as the view opened) goes back to where it
        // would have opened: its saved place, else framed on the way out.
        const camera = framed.current ? rf?.getViewport() : start?.viewport
        browseSnap.current = { camera: camera ?? null, nodes: store.selectedNodeIds, edges: store.selectedEdgeIds, active: cursor.active }
        setHeldSelection(store.selectedNodeIds)
      }
      traceFocusFrom.current = from
      tracingRef.current = true
      cancelOpenLevel.current()
      const L = latest.current
      for (const id of [...L.loadingNodes]) L.cancelChildLoad(id)
      pendingReveal.current?.landed?.(LANDED_NOWHERE)
      pendingReveal.current = null
      pendingShow.current?.done(false)
      anchor.current = null
      pendingFrame.current = null
      following.current = null
      // The reader has the camera now: the board is not framed again when its lineage lands — nor by
      // a frame already due, which would land in the trace or over the camera given back after it.
      reframed.current = true
      cameraTouched.current = true
      frameTrace.current = true
      then()
    })
  })
  /** Back to the board as it was: its frame (never touched), its camera and its selection. */
  const exitTrace = useStableCallback((): boolean => {
    if (!tracingRef.current) return false
    // What the reader has open, written to the trace's entry before the trace goes.
    flushTrace.current()
    tracingRef.current = false
    pendingReveal.current?.landed?.(LANDED_NOWHERE)
    pendingReveal.current = null
    anchor.current = null
    following.current = null
    frameTrace.current = false
    cameraAim.current = null
    traceFocusFrom.current = undefined
    traceRef.current.exit()
    // The next trace's dock opens as its title bar.
    setDockExpanded(false)
    useCanvasStore.getState().closeNodeDrawer()
    const snap = browseSnap.current
    browseSnap.current = null
    setHeldSelection(null)
    if (snap) {
      // Put back as it was, opening nothing — the reader's own selection, not one to say again.
      heardSelection.current = snap.nodes.length
      useCanvasStore.setState({ selectedNodeIds: snap.nodes, selectedEdgeIds: snap.edges })
      if (snap.camera && rf) {
        const duration = reducedMotion() ? 0 : MORPH_MS
        ownMoveLands.current = performance.now() + duration
        void rf.setViewport(snap.camera, { duration, ease: easeOut, interpolate: 'linear' })
      }
      // A board never framed before the trace is framed once it is drawn again.
      else pendingFrame.current = {}
      // Focus goes back to the card it was on before the trace.
      focusAfter(snap.active)
    }
    say('Left the trace')
    return true
  })
  // ── The trace's session: its history in this view, links, kept traces and the dock ──
  const atRevision = useViewExecutionContext()?.asOfSeq != null
  // The view's display rules: which entities (and relationships) each tags, asked of the server for
  // what the board has loaded. Rules match through search, which reads the graph as it is now: off
  // at a past revision (as the Context View).
  useDisplayRuleEngine(atRevision ? null : viewId, { lines: true })
  /** The board's name for an entity it has loaded, as the board is when asked. */
  const boardName = useCallback((urn: string) => {
    const label = latest.current.nodeIndex.get(urn)?.data?.label
    return typeof label === 'string' && label ? label : undefined
  }, [])
  const traceSession = useBoardTraceSession(trace, {
    provider,
    userId: userId ?? 'anon',
    viewId: activeView?.id ?? null,
    viewName: activeView?.name ?? null,
    dataSourceId: activeView?.dataSourceId ?? null,
    atRevision,
    enter: enterTrace,
    leave: exitTrace,
    nameOf: boardName,
  })
  const { start: startSession, open: openInTrace, toggle: toggleInTrace, setDepth: setTraceDepth, addSeeds, removeSeed } = traceSession
  useLayoutEffect(() => { flushTrace.current = traceSession.flush }, [traceSession.flush])
  /** Trace these entities (the first `MAX_TRACE_SEEDS`), looking `direction`'s way. */
  const startTrace = useStableCallback((ids: readonly string[], direction: TraceDirection = 'both') => {
    const all = [...new Set(ids)]
    // An entity staged in a draft has no lineage on the server yet.
    const picked = all.filter((id) => !isTempUrn(id))
    if (picked.length < all.length) {
      notify('info', all.length === 1
        ? stagedNotice(nameOf(latest.current.nodeIndex.get(all[0]), all[0]), 'trace it')
        : `${(all.length - picked.length).toLocaleString()} of these are new in this draft — save them first to trace them.`)
    }
    if (picked.length === 0) return
    const L = latest.current
    const urnOf = (id: string) => String((L.nodeIndex.get(id) ?? traceRef.current.entities.get(id))?.data?.urn ?? id)
    const seeds = picked.slice(0, MAX_TRACE_SEEDS)
    startSession(seeds.map(urnOf), direction, () => {
      say(seeds.length === 1 ? `Tracing ${nameAt(seeds[0])}` : `Tracing ${seeds.length.toLocaleString()} entities`)
      if (picked.length > MAX_TRACE_SEEDS) {
        notify('warning', `Tracing the first ${MAX_TRACE_SEEDS} of ${picked.length.toLocaleString()} selected entities.`)
      }
    })
  })
  /** Go to an entity in the trace on screen: open the way to it in the trace and bring it into
   *  view — or say it is not on this lineage. */
  const traceReveal = useStableCallback((id: string): Promise<RevealOutcome> => {
    const t = traceRef.current
    if (!t.drawn) return Promise.resolve(LANDED_NOWHERE)
    if (openInTrace(id)) return goThere(id)
    notify('info', `${nameOf(latest.current.nodeIndex.get(id) ?? t.entities.get(id), id)} isn’t on this lineage.`)
    return Promise.resolve(LANDED_NOWHERE)
  })

  // The drawer's Locate, a search hit's "Show on canvas", the trail and the toolbar's reveal all
  // come here — for an entity loaded or not, however deep (`useBoardReveal`). In a trace, within
  // the trace: the board's own reveal would load and open its way there.
  const { revealPath, prefetch: prefetchPath, prepare: prepareShown, loadChildrenFound } = useBoardReveal({ provider, containmentTypes, lineageTypes, goThere })
  const reveal = useStableCallback((id: string) => (tracingRef.current ? traceReveal(id)
    // An entity staged in a draft: the server knows no way to it — the board's own store does.
    : isTempUrn(id) ? goThere(id, loadedPath(id, containmentTypes) ?? undefined)
    : revealPath(id)))
  useCanvasReveal(reveal)
  /** The change navigator's reveal: whether its step was drawn (else it says the entity isn't here). */
  const revealStep = useStableCallback(async (id: string): Promise<StepOutcome> => {
    const landed = await reveal(id)
    return landed.landedOn === 'hit' && landed.urn ? 'revealed' : 'unavailable'
  })

  // ── Search: one session for the toolbar's box, the results rail and the board's marks ──
  // A hit groups under the type of the top-level entity it sits in (one pseudo-layer per type),
  // then under that entity — the results rail's own grouping — and goes there by its path.
  const typeLayers = useMemo<ViewLayerConfig[]>(() => entityTypes.map((t, order) => ({
    id: `type:${t.id}`, name: t.pluralName || t.name, color: t.visual?.color, icon: t.visual?.icon, entityTypes: [t.id], order,
  })), [entityTypes])
  const revealHit = useStableCallback<RevealSearchHit>(
    (urn, path) => (tracingRef.current ? traceReveal(urn) : revealPath(urn, path)))
  const prefetchHit = useStableCallback(
    (urn: string, path: AncestorRef[]) => (tracingRef.current ? Promise.resolve() : prefetchPath(urn, path)))
  // Every search made while the board is on screen (the session's, its panel's counts and
  // compiled query) reaches as deep as the board drills — set before any of them runs.
  useLayoutEffect(() => {
    const { setScopeMaxDepth } = useSearchStore.getState()
    setScopeMaxDepth(SEARCH_MAX_DEPTH)
    return () => setScopeMaxDepth(null)
  }, [])
  // The containers whose match counts the board needs: the top of the board and the children of
  // every open container, drawn or behind a window — Show only tests them all. Bounded by what is
  // open, not by what is loaded. Opening or closing names a new set; a landing asks this one again.
  const searchContainers = useCallback(() => {
    const { containment: tree, nodeIndex: byId, topLevelIds: top } = latest.current
    const urns = new Set<string>()
    const add = (id: string) => {
      const node = byId.get(id)
      const urn = node && containerUrnOf(node)
      if (urn) urns.add(urn)
    }
    for (const id of scopeRootId ? childrenOf(tree, scopeRootId) : top) add(id)
    for (const id of expanded) for (const child of childrenOf(tree, id)) add(child)
    return [...urns]
  }, [expanded, scopeRootId])
  const search = useViewSearchSessionController({
    viewId: activeView?.id ?? '', layers: typeLayers, assignments: NO_ASSIGNMENTS, placementSpec: null, curated: false,
    revealHit, prefetchHit, containerUrns: searchContainers, defaultQuick: BOARD_QUICK,
  })
  const searchRef = useRef<ViewSearchSession>(search)
  useEffect(() => { searchRef.current = search })
  // The matches behind each "+N more" and in each deck: counted once per search answer and board.
  const [boardMatches] = useState(() => new BoardMatches())
  useEffect(() => {
    // Hide offers none: the matches are what it leaves out.
    boardMatches.set(matchSet.size === 0 || (filterMode === 'hide' && !traceTree) ? NO_MATCHES
      : hiddenMatches(visible, { has: (id) => matchSet.has(id), below: (id) => matchesBelow.get(id) ?? 0 }, layout.decks))
  }, [boardMatches, visible, layout, matchSet, matchesBelow, filterMode, traceTree])
  // A tile's "✦ N matches": the standing search, asked again for that container's own children
  // (a private ask — the board's highlights stay the search's), and up to 24 kept beside its window.
  const showMatchesIn = useStableCallback(async (owner: string) => {
    const view = searchRef.current.advanced.view
    if (view.kind !== 'results' || !searchesAdvanced(provider)) return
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
  })
  // Filter columns: once a table's filter settles, the columns that match and no page has brought
  // yet are asked of the server — never in a trace, nor when the table's columns are all loaded.
  const columnAsks = useRef(new Map<string, string>())
  useEffect(() => {
    // An ask holds for its table's filter as it stands: one cleared or changed is asked afresh.
    for (const [id, q] of columnAsks.current) if (columnsNarrowed.get(id)?.query !== q) columnAsks.current.delete(id)
    if (tracing) return
    const timers: ReturnType<typeof setTimeout>[] = []
    for (const [id, f] of columnsNarrowed) {
      if (f.found || columnAsks.current.get(id) === f.query || isTempUrn(id) || pagerHasMore(id) === false) continue
      timers.push(setTimeout(() => {
        if (tracingRef.current) return
        columnAsks.current.set(id, f.query)
        void (async () => {
          try {
            const page = await provider.getChildrenWithEdges(id, {
              searchQuery: f.query, limit: FOUND_MAX, includeLineageEdges: false,
              ...(containmentTypes.length > 0 ? { edgeTypes: [...containmentTypes] } : {}),
            })
            const found = page.children.filter((n) => n.urn !== id)
            await loadChildrenFound(id, found)
            columnFilters.found(id, f.query, found.map((n) => n.urn), page.hasMore)
          } catch (e) {
            // What is loaded is filtered all the same; the footer says there may be more.
            columnFilters.found(id, f.query, [], true)
            notify('error', `Couldn’t look for matching columns: ${e instanceof Error ? e.message : String(e)}`)
          }
        })()
      }, ASK_MS))
    }
    return () => { for (const t of timers) clearTimeout(t) }
  }, [columnsNarrowed, columnFilters, tracing, pagerHasMore, provider, containmentTypes, loadChildrenFound, notify])
  /** Bring these entities into view together, as far as they are drawn: false when none is. */
  const frameDrawn = useStableCallback((urns: readonly string[]): boolean => {
    if (!rf) return false
    const boxes = urns.map((u) => revealBoxOf(u)).filter((b): b is Box => !!b)
    if (boxes.length === 0) return false
    const x = Math.min(...boxes.map((b) => b.x))
    const y = Math.min(...boxes.map((b) => b.y))
    const w = Math.max(...boxes.map((b) => b.x + b.w)) - x
    const h = Math.max(...boxes.map((b) => b.y + b.h)) - y
    cameraTouched.current = true
    void rf.fitBounds({ x, y, width: w, height: h }, { padding: 0.18, duration: reducedMotion() ? 0 : 320 })
    return true
  })
  // "Frame matches": the matches the board draws, in view (the rest show as counts on the cards and
  // tiles that hold them).
  const frameMatches = useStableCallback((urns: string[]) => {
    if (rf && !frameDrawn(urns)) notify('info', 'None of these matches is drawn yet — pick one to go to it.')
  })
  /** The Focus Lens's Show on canvas: draw what was walked (the last `SHOW_MAX` walked to), each
   *  one's way opened as going to it opens it, then frame them together and select where the walk
   *  ended. */
  const showOnBoard = useStableCallback(async (ids: readonly string[]) => {
    // Newest first, each once: where the walk ended leads.
    const picked = [...new Set([...ids].reverse())].slice(0, SHOW_MAX)
    const focus = picked[0]
    if (!focus || tracingRef.current) return
    const paths = await prepareShown(picked)
    if (tracingRef.current) return
    keepRevealed(picked)
    const { selectedNodeIds, selectNode: select } = useCanvasStore.getState()
    // Selecting the one selection again would clear it.
    if (paths.has(focus) && !(selectedNodeIds.length === 1 && selectedNodeIds[0] === focus)) select(focus)
    const current = await new Promise<boolean>((resolve) => {
      // A show asked before this one gives way to it.
      pendingShow.current?.done(false)
      let timer = 0
      const done = (current = true) => {
        window.clearTimeout(timer)
        if (pendingShow.current?.done === done) pendingShow.current = null
        resolve(current)
      }
      timer = window.setTimeout(() => done(), REVEAL_GIVE_UP_MS)
      pendingShow.current = { ids: [...paths.keys()], paths, done }
      advanceShow()
    })
    // Given way to another show, or to a trace.
    if (!current) return
    const drawn = picked.filter((id) => revealBoxOf(id))
    // An earlier go-to's camera no longer follows its entity: this frames them all.
    following.current = null
    if (!frameDrawn(drawn)) {
      notify('warning', 'None of these could be shown on the board.')
      return
    }
    useCanvasStore.getState().pulseNode(focus)
    if (drawn.length < picked.length) {
      notify('warning', `${(picked.length - drawn.length).toLocaleString()} of ${picked.length.toLocaleString()} couldn’t be shown on the board.`)
    }
  })

  // One object for the board's life, so a card never holds the render it was handed it in.
  const actions = useStableHandlers<BoardActions>({
    toggle: (id) => {
      // In a trace, a card opens and closes in the trace alone — once the trace is drawn.
      if (tracingRef.current && !traceRef.current.drawn) return
      const L = latest.current
      // Too deep to open here: it opens where the board is focused inside it.
      const item = L.visible.items.get(id)
      if (!tracingRef.current && item?.kind === 'entity' && item.tooDeep) { actions.focusInside(id); return }
      const before = boxOf(L.layout, L.visible, id)
      if (before) anchor.current = { id, before }
      following.current = null
      // Said: opened, with how many it holds where that is known (in a trace, on the lineage) — or closed.
      const opened = () => {
        const count = item?.kind === 'entity' ? item.childCount : null
        say(count != null ? `${nameAt(id)} opened, ${count.toLocaleString()} inside` : `${nameAt(id)} opened`)
      }
      if (tracingRef.current) {
        const wasOpen = item?.kind === 'entity' && item.expanded
        toggleInTrace(id)
        if (wasOpen) say(`${nameAt(id)} closed`)
        else opened()
        return
      }
      const open = explorer.getState().toggle(id)
      if (open) {
        if (childrenOf(L.containment, id).length === 0) void L.loadChildren(id)
        opened()
      } else {
        L.cancelChildLoad(id)
        say(`${nameAt(id)} closed`)
      }
    },
    showMore: (ownerId) => {
      // In a trace, the trace's own windows.
      if (tracingRef.current) {
        traceRef.current.showMore(ownerId)
        say(ownerId == null ? 'Showing more at the top level' : `Showing more in ${nameAt(ownerId)}`)
        return
      }
      const L = latest.current
      const room = L.visible.budget?.room ?? Infinity
      if (ownerId == null) {
        const root = explorer.getState().scope.at(-1)
        const top = L.visible.items.get(moreTileId(null))
        // The board is full: what it has no room for at the top is a search away.
        if (top?.kind === 'more' && top.full) {
          const session = searchRef.current
          if (root) session.setScope({ insideUrn: root, label: nameOf(L.nodeIndex.get(root), root) })
          else session.clearScope()
          requestAnimationFrame(() => session.inputRef.current?.focus())
          return
        }
        // What lands at the top takes room before any container does: only what is left.
        const page = root ? CHILDREN_PAGE_SIZE : EXPLORER_TOP_LEVEL_PAGE
        if (Math.min(page, top?.kind === 'more' ? top.hidden ?? page : page) > room) {
          notify('info', BOARD_FULL)
          return
        }
        if (root) void L.loadChildren(root)
        else void loadMoreTopLevel()
        say(root ? `Showing more in ${nameAt(root)}` : 'Showing more at the top level')
        return
      }
      const item = L.visible.items.get(ownerId)
      const display = item?.kind === 'entity' && item.display === 'rows' ? 'rows' : 'frame'
      // What a filter left out is no part of the window: past what passes, the next page is asked.
      const left = item?.kind === 'entity' ? item.filteredOut ?? 0 : 0
      const loaded = left > 0 && item?.kind === 'entity' ? item.loadedChildren - left : childrenOf(L.containment, ownerId).length
      // A frame shows more in room the board has left (a table's rows take none).
      if (display === 'frame' && item?.kind === 'entity') {
        const from = explorer.getState().windows[ownerId] ?? WINDOW.frame
        const to = nextWindow(explorer.getState().windows[ownerId], 'frame', loaded)
        const total = item.childCount != null ? Math.max(item.childCount, item.loadedChildren) : null
        if ((total == null ? to - from : Math.min(to, total) - Math.min(from, total)) > room) {
          notify('info', BOARD_FULL)
          return
        }
      }
      const next = explorer.getState().showMore(ownerId, display, loaded)
      if (next > loaded && L.pagerHasMore(ownerId) !== false) void L.loadChildren(ownerId)
      const total = item?.kind === 'entity' && item.childCount != null ? Math.max(item.childCount, item.loadedChildren) : null
      say(total != null
        ? `Showing ${Math.min(next, total).toLocaleString()} of ${total.toLocaleString()} in ${nameAt(ownerId)}`
        : `Showing ${next.toLocaleString()} in ${nameAt(ownerId)}`)
    },
    openDetails: (id) => {
      useCanvasStore.getState().selectNode(id)
      useCanvasStore.getState().openNodeDrawer(id)
    },
    retry: (id) => { if (!tracingRef.current) void latest.current.loadChildren(id) },
    prefetch: (id) => {
      const L = latest.current
      // A hover warms a closed card's first page while nothing else loads and the board has room
      // to draw it.
      if (tracingRef.current || L.loadingNodes.size > 0 || (L.visible.budget?.room ?? 0) <= 0
        || childrenOf(L.containment, id).length > 0) return
      void L.loadChildren(id)
    },
    focusInside: (id) => goTo([...pathTo(id), id], { diveInto: id }),
    // A boundary chip's entity: focus goes on to it.
    reach: (id) => goTo(pathTo(id), { pulse: id, focusOn: id }),
    openMenu: (id, event) => openMenu.current(id, event),
    grip: (id, event) => gripStart.current(id, event),
    connect: (id, at) => connectApi.current?.begin(id, at),
    // The grip and the link handle pressed from the keyboard: what the menu's Move to another
    // parent… and Link to… ask.
    moveTo: (id) => {
      if (!canWrite()) return
      askedFor.current = id
      setMoveParentFor(id)
    },
    linkTo: (id, at) => {
      if (!canWrite()) return
      askedFor.current = id
      useCreateLinkStore.getState().open({ sourceUrn: String(latest.current.nodeIndex.get(id)?.data?.urn ?? id), anchor: at })
    },
    // An alias or loop tile, the selection trail (the navigator's own keeps its focus): focus goes
    // on to the entity, once it is drawn there.
    reveal: (id) => {
      const from = focusFrom()
      void reveal(id).then((landed) => { if (landed.landedOn === 'hit') focusAfter(id, from) })
    },
    unfold: (id, openIt) => {
      if (tracingRef.current) return
      const from = focusFrom()
      setUnfolded((cur) => (cur.has(id) ? cur : new Set([...cur, id])))
      const { selectedNodeIds, selectNode: select } = useCanvasStore.getState()
      if (selectedNodeIds.length !== 1 || selectedNodeIds[0] !== id) select(id)
      if (openIt && !explorer.getState().expanded.has(id)) explorer.getState().toggle(id)
      if (openIt && childrenOf(latest.current.containment, id).length === 0) void latest.current.loadChildren(id)
      // The card picked from a deck takes focus, there in the row.
      void reveal(id).then((landed) => { if (landed.landedOn === 'hit') focusAfter(id, from) })
    },
    searchInside: (id) => {
      if (tracingRef.current) return
      if (isTempUrn(id)) {
        notify('info', stagedNotice(nameOf(latest.current.nodeIndex.get(id), id), 'search inside it'))
        return
      }
      const session = searchRef.current
      session.setScope({ insideUrn: id, label: nameOf(latest.current.nodeIndex.get(id), id) })
      requestAnimationFrame(() => session.inputRef.current?.focus())
    },
    showMatches: (id) => { if (!tracingRef.current && !isTempUrn(id)) void showMatchesIn(id) },
    filterColumns: (id) => { if (!tracingRef.current) columnFilters.edit(id) },
    trace: (id) => startTrace([id]),
  })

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
  const goToStep = useStableCallback((id: string) => {
    const { selectedNodeIds, selectNode: select } = useCanvasStore.getState()
    if (selectedNodeIds.length !== 1 || selectedNodeIds[0] !== id) select(id)
    actions.reveal(id)
  })

  // ── The structure navigator ────────────────────────────────────
  const showNavigator = usePreferencesStore((s) => s.showGraphNavigator) ?? true
  const setShowNavigator = usePreferencesStore((s) => s.setShowGraphNavigator)
  const navigatorWidth = usePreferencesStore((s) => s.graphNavigatorWidth) ?? 288
  const setNavigatorWidth = usePreferencesStore((s) => s.setGraphNavigatorWidth)
  const navInput = useMemo<StructurePanelProps['input']>(
    () => ({ nodes, nodeIndex, containment, expanded, scope, visible: browseVisible, canContain, pagerHasMore }),
    [nodes, nodeIndex, containment, expanded, scope, browseVisible, canContain, pagerHasMore])
  const onNavLoadMore = useStableCallback((id: string) => { void loadChildren(id) })
  // The board's search, shared with the navigator's find box: what it found that the navigator does
  // not list (not loaded, or only warmed up by a reveal) lists below it, a click away on the board.
  const { advanced: searchRun, quick: searchQuick, setQuick: setSearchQuick, resultMatchesQuick } = search
  const onNavQuery = useStableCallback<NavigatorSearch['onQuery']>((text) => setSearchQuick({ text }))
  const onNavGo = useStableCallback<NavigatorSearch['onGo']>((hit) => { void revealPath(hit.urn, hit.path) })
  const onNavWarm = useStableCallback<NavigatorSearch['onWarm']>((hit) => { void prefetchPath(hit.urn, hit.path) })
  const navSearch = useMemo<NavigatorSearch>(() => {
    const view = searchRun.view
    const hits = view.kind === 'results' && resultMatchesQuick ? view.result.hits ?? [] : []
    const listed = (urn: string) => {
      const node = nodeIndex.get(urn)
      return !!node && (!isRevealOnly(node) || browseVisible.items.has(urn))
    }
    // By words, as the server answered: each word anywhere in a name where the graph's names aren't
    // kept as words yet (its reply says so), so what it found loaded is listed here too.
    const anywhere = view.kind === 'results' && resultMatchesQuick
      && (view.result.scopeDiagnostics?.notes ?? []).includes(WORDS_BY_CONTAINS_NOTE)
    return {
      query: searchQuick.text,
      words: searchQuick.match !== 'fulltext' ? undefined : anywhere ? 'anywhere' : 'start',
      onQuery: onNavQuery,
      found: hits.filter((h) => !listed(h.node.urn)).slice(0, NAV_FOUND_MAX).map((h) => ({
        urn: h.node.urn, name: h.node.displayName || h.node.urn, entityType: h.node.entityType, path: h.ancestorPath ?? [],
      })),
      total: view.kind === 'results' && resultMatchesQuick ? view.result.totalCount ?? null : null,
      running: view.kind === 'running',
      onGo: onNavGo,
      onWarm: onNavWarm,
    }
  }, [searchRun.view, resultMatchesQuick, searchQuick.text, searchQuick.match, nodeIndex, browseVisible, onNavQuery, onNavGo, onNavWarm])


  // ── Open levels ────────────────────────────────────────────────
  const childCountOf = (id: string) => {
    const c = nodeIndex.get(id)?.data?.childCount
    return typeof c === 'number' ? c : undefined
  }
  // What the board draws too deep to open is closed to Open level too — and what is open inside
  // it is not walked: it opens nothing there.
  const tooDeepHere = (id: string) => {
    const item = browseVisible.items.get(id)
    return item?.kind === 'entity' && !!item.tooDeep
  }
  const expandBelow = useExpandBelow({
    expanded,
    childrenOf: (id) => tooDeepHere(id) ? NO_IDS : childrenOf(containment, id),
    isContainer: (id) => {
      const item = browseVisible.items.get(id)
      return item?.kind === 'entity' ? item.isContainer && !item.tooDeep : false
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
    // What the board has left to hand out (held for pages on their way, not only what is drawn).
    drawRoom: () => latest.current.visible.budget?.room ?? 0,
    // An opened container takes its window of children and its tile — a table's rows, nothing.
    drawCost: (id) => {
      const item = latest.current.visible.items.get(id)
      if (item?.kind === 'entity' && !item.deep) return 0
      const window = explorer.getState().windows[id] ?? WINDOW.frame
      return Math.min(window, childCountOf(id) ?? window) + 1
    },
  })
  const rootEntities = useMemo(() => browseVisible.roots.filter((id) => browseVisible.items.get(id)?.kind === 'entity'), [browseVisible])
  useLayoutEffect(() => { cancelOpenLevel.current = expandBelow.cancel })
  const expandLevels = expandBelow.expand
  const onNavOpenLevel = useStableCallback((id: string) => expandLevels([id], false))

  // ── Selection, menus, keys ─────────────────────────────────────
  const [multiSelectArmed, setMultiSelectArmed] = useState(false)
  /** Opens the tool row's Focus Lens on an entity. */
  const lensOpener = useRef<LensOpener>(null)
  /** The Focus Lens on an entity — not one staged in a draft, which the server does not hold. */
  const openLens = useStableCallback((id: string) => {
    if (isTempUrn(id)) notify('info', stagedNotice(nameOf(latest.current.nodeIndex.get(id), id), 'open it in the Lens'))
    else lensOpener.current?.open(id)
  })
  // A save gave the entities it made their real ids: the board follows them — what is open, its
  // windows and scope, cards moved by hand, kept and unfolded children, the selection and the
  // drawer — so it stays as it was.
  const remapEntityIds = useStableCallback((ids: ReadonlyMap<string, string>) => {
    explorer.getState().remap(ids)
    setUnfolded((prev) => remapIdSet(prev as Set<string>, ids))
    const held = remapHeld(useCanvasStore.getState(), ids)
    if (Object.keys(held).length > 0) useCanvasStore.setState(held)
  })
  const draft = useBoardDraft({ tracingRef, tracing, scopeKey: provider?.scopeKey, remapEntityIds })
  const { canEditGraph, canWrite } = draft
  // A blank (hand-built) model opens on the Context View's "Start building" while it is empty, and
  // shows its first steps in its draft. The resolve is the versioning bar's (one query).
  const resolved = useResolveGraph(draft.scopeWsId ?? undefined, draft.dataSourceId, draft.viewId)
  const isBlankModel = resolved.data?.kind === 'blank'
  // How many changes the draft holds, known at once at any size (the slim diff the versioning bar
  // reads; one query). Review & Save and the change navigator go by it while a large draft's
  // breakdown by type is still being counted, or if that count failed — as the Context View's do.
  const draftTotal = useDraftChangedTotal(draft.scopeWsId ?? undefined, draft.graphId, draft.branchId).total ?? 0
  // On a draft, how many saved changes each closed card holds, at any depth: the server's count, as
  // the Context View's folded rows say it. Asked about the closed containers drawn — so the asks
  // follow what is drawn, never what is loaded — each once per version of the draft. A person's
  // switch (Display); not in a trace, at a past revision, or while the saved changes are hidden.
  const showChangesInside = usePreferencesStore((s) => s.showChangesInside) ?? true
  const savedChangesHidden = useBranchStore((s) => s.committedDiffHidden)
  const versioningOn = useFeature('versioningEnabled')
  const draftFreshness = useBranchFreshness(draft.scopeWsId ?? undefined, draft.graphId, draft.branchId)
  const insideContainers = useMemo(() => {
    const names: string[] = []
    for (const item of browseVisible.items.values()) {
      if (item.kind !== 'entity' || !item.isContainer || item.expanded || item.childCount === 0) continue
      names.push(nodeIndex.get(item.id)?.data?.urn ?? item.id)
    }
    return names
  }, [browseVisible, nodeIndex])
  useChangesInside(draft.scopeWsId ?? undefined, draft.graphId, draft.branchId, {
    enabled: draft.isDraft && versioningOn && showChangesInside && !savedChangesHidden && !atRevision && !traceOn,
    version: draftFreshness.data?.headCommitSeq,
    containers: insideContainers,
  })
  const canManage = usePermission('workspace:datasource:manage', draft.scopeWsId ?? undefined)
  // A move made below the board (the drawer's "Choose a new parent…") asks the board.
  useBoardMoveHost({
    tracingRef,
    isDraft: draft.isDraft,
    editModeEnabled: draft.editModeEnabled,
    canEditGraph,
    isDrawn: (id) => latest.current.visible.items.has(id),
    moved: (childId) => { void reveal(childId) },
    reach: draft.reach,
  })
  // The grip: an entity dragged by it moves inside what it is dropped on — a change to the data.
  // A tile, a skeleton or a deck stands for its container (the top level's for the top), an alias
  // for the entity it stands for; an edge chip, for nothing.
  const grip = useGripMove({
    canWrite,
    scopeRoot: () => explorer.getState().scope.at(-1) ?? null,
    standsFor: (nodeId) => {
      const { visible: tree, layout: at } = latest.current
      const item = tree.items.get(nodeId)
      if (item?.kind === 'entity') return item.id
      if (item?.kind === 'more') return item.ownerId
      if (item?.kind === 'skeleton') return item.parentId
      if (item?.kind === 'alias') return item.of
      const deck = at.decks?.get(nodeId)
      return deck ? deck.parent : undefined
    },
    nameOf: (id) => resolveEntityName(latest.current.nodeIndex.get(id)?.data, persona, id),
    camera: () => rf,
    onTake: () => focus.point(null),
  })
  useLayoutEffect(() => { gripStart.current = grip.start })
  // The board stops taking edits (a trace begins, the draft closes): what the grip holds is put down.
  const cancelGrip = grip.cancel
  useEffect(() => { if (!canEditGraph || tracing) cancelGrip() }, [canEditGraph, tracing, cancelGrip])
  // ── The top of the board: the Context View's status stack ────────
  // The banners' conditions are acted on here, as the Context View does: a source change refreshes
  // the roll-ups once its rebuild lands, a failover asks again on its own, and a source behind its
  // history is asked how far.
  useSourceChangedRefresh(draft.dataSourceId, aggregationStaleReason)
  useFailoverRetry(aggregationStaleReason, provider?.scopeKey)
  const projectionCatchUp = useProjectionCatchUp(draft.dataSourceId, aggregationStaleReason)
  // A load that came back short, over data the board keeps (CanvasRouter holds its retry).
  const providerPill = useCanvasProviderPill()
  const edgeFetchFailures = useCanvasStore((s) => s.edgeFetchFailures)
  const edgesTruncated = useCanvasStore((s) => s.edgesTruncated)
  const storeSubsetIssue = useCanvasStore((s) => s.subsetIssue)
  const searchViewsOn = useFeature('searchViewsEnabled')
  // Where the connect pill goes: BoardConnect owns its state, the stack's activity lane its place.
  const [connectSlot, setConnectSlot] = useState<HTMLDivElement | null>(null)
  // Drawing links (edit/BoardConnect.tsx) marks the board itself while a connection is in hand.
  const bodyRef = useRef<HTMLDivElement>(null)
  const boardEl = useCallback(() => bodyRef.current?.querySelector<HTMLElement>('.gx-board') ?? null, [])

  // ── The keyboard ────────────────────────────────────────────────
  // The order ↑ and ↓ read the board in: made when a key asks for it (never on a click's path) and
  // kept while the board draws the same.
  const keyboard = useRef({ flowNodes, flow: shownArrangement === 'flow' })
  useLayoutEffect(() => { keyboard.current = { flowNodes, flow: shownArrangement === 'flow' } })
  const orderMade = useRef<{ layout: unknown; nodes: unknown; order: ReadingOrder } | null>(null)
  const readingOrderNow = useStableCallback((): ReadingOrder => {
    const { layout: L, visible: V } = latest.current
    const { flowNodes: nodes, flow } = keyboard.current
    const made = orderMade.current
    if (made && made.layout === L && made.nodes === nodes) return made.order
    const stubs = nodes.flatMap((n) => (n.data.kind === 'stub' ? [{ id: n.id, side: n.data.side, y: n.position.y }] : []))
    const order = readingOrder({ tree: V, absolute: L.absolute, decks: L.decks, stubs, flow })
    orderMade.current = { layout: L, nodes, order }
    return order
  })
  /** Where a card, tile or edge chip is drawn on the board. */
  const stopBox = useStableCallback((id: string): Box | undefined => {
    const own = latest.current.layout.absolute.get(id)
    if (own) return own
    const chip = keyboard.current.flowNodes.find((n) => n.id === id && n.data.kind === 'stub')
    return chip && chip.width != null && chip.height != null ? { x: chip.position.x, y: chip.position.y, w: chip.width, h: chip.height } : undefined
  })
  /** An overview block gone to: focus goes on to what it stands for — else the first card in it. */
  const overviewWent = useStableCallback((block: OverviewBlock) => {
    const item = block.entity ? latest.current.visible.items.get(block.entity) : undefined
    const own = item?.kind === 'entity' && !(item.passThrough && item.display === 'frame') ? block.entity : undefined
    const b = block.box
    const inBlock = (id: string) => {
      const at = stopBox(id)
      if (!at) return false
      const x = at.x + at.w / 2
      const y = at.y + at.h / 2
      return x >= b.x && x <= b.x + b.w && y >= b.y && y <= b.y + b.h
    }
    focusAfter(own ?? readingOrderNow().ids.find(inBlock))
  })
  // A card off screen: the camera's least move brings it on — for a key, and for the keeper when the
  // board narrows beside the card with focus (BoardTabStop).
  const reachCard = useStableCallback((id: string) => {
    const board = boardEl()
    const box = stopBox(id)
    if (!rf || !board || !box) return
    // The board's size as React Flow measures it (its layout box, not its transformed rect).
    const w = board.offsetWidth
    const h = board.offsetHeight
    if (w === 0 || h === 0) return
    const view = rf.getViewport()
    const to = nudgeCamera(box, { ...view, w, h })
    if (to) void rf.setViewport({ ...to, zoom: view.zoom }, { duration: reducedMotion() ? 0 : 200 })
  })
  const boardKeys = useBoardKeys({
    cursor,
    order: readingOrderNow,
    item: (id) => latest.current.visible.items.get(id),
    flow: () => keyboard.current.flow,
    toggle: (id) => actions.toggle(id),
    reach: reachCard,
    pick: (id) => {
      // Picking the other side of a bulk link: Space adds a card to it (or takes it off), as a click.
      const bulk = useBulkLinkStore.getState()
      if (bulk.surface && bulk.pickingOnCanvas) {
        if (isSelectableNode(id) && !useCanvasStore.getState().selectedNodeIds.includes(id)) bulk.togglePicked(id)
        return
      }
      selectNode(id, true)
    },
    // Shift+F10, or the menu key: the card's menu, where a right-click near its top-left would open it.
    menu: (id, el) => {
      const r = el.getBoundingClientRect()
      const at = { clientX: r.left + Math.min(16, r.width / 2), clientY: r.top + Math.min(36, r.height) }
      openMenu.current(id, { ...at, preventDefault: () => {}, stopPropagation: () => {} } as unknown as React.MouseEvent)
    },
  })
  const tabStopBoard = useStableCallback(() => ({ tree: latest.current.visible, boxOf: stopBox }))
  // The card Tab lands on, while focus is elsewhere: the one selected last, if drawn — else the
  // one it was, if drawn — else the first the board reads.
  useEffect(() => {
    if (boardEl()?.contains(document.activeElement)) return
    const drawn = (id: string | null): id is string => id != null && stopBox(id) != null
    const last = selectedIds.length > 0 ? selectedIds[selectedIds.length - 1] : null
    if (drawn(last)) cursor.setActive(last)
    else if (!drawn(cursor.active)) cursor.setActive(readingOrderNow().ids[0] ?? null)
  }, [selectedIds, layout, flowNodes, cursor, boardEl, stopBox, readingOrderNow])
  const dropHover = useCallback(() => focus.point(null), [focus])
  // Bulk property changes: written to the draft open here by a job on the server while the board
  // takes edits, and followed to the end (the board re-read once one lands).
  const [propertyManagerOpen, setPropertyManagerOpen] = useState(false)
  const propertyGraphWrite = useCanvasPropertyJobs({
    wsId: draft.scopeWsId, graphId: draft.graphId, branchId: draft.branchId, writable: canEditGraph && !tracing,
  })
  const bulkLinkSurface = useBulkLinkStore((s) => s.surface)
  // The right rail: making entities takes it (an explicit act), so the builder is never hidden
  // behind a drawer left open; a trace takes no edits, and the drawers have it back meanwhile.
  const builderMounted = useHierarchyBuilderStore((s) => s.isOpen && s.surface === 'rail')
  const builderOpen = useHierarchyBuilderStore((s) => s.isOpen && s.surface === 'rail' && !s.suspended)
  const buildOpen = useHierarchyBuilderStore((s) => s.isOpen && s.surface === 'build')
  const drawersShown = (!builderOpen && !buildOpen) || tracing
  /** What the builder staged appears inside its parent at once, beside the parent's window. */
  const onEntityStaged = useCallback((tempUrn: string, parentUrn?: string) => {
    if (tracingRef.current) return
    if (parentUrn) explorer.getState().open([...pathTo(parentUrn), parentUrn])
    explorer.getState().keep([[parentUrn ?? null, tempUrn]])
  }, [explorer, pathTo])
  /** N, the palette and a blank model's "Add your first entity" open the builder — only where the
   *  board may write (on Published it would open a draft). The board's other empty state opens it
   *  itself, starting a draft from Published, as on the other canvases. */
  const openBuilder = useStableCallback((typeId?: string) => {
    if (canWrite()) useHierarchyBuilderStore.getState().open(typeId ? { initialTypeId: typeId } : undefined)
  })
  const nameNow = useCallback((id: string) => nameOf(latest.current.nodeIndex.get(id), id), [])
  /** An entity the board can edit: one the store holds (not a "+N more", a stub, or one only a
   *  trace walked to). */
  const isEntity = useCallback((id: string) => latest.current.nodeIndex.has(id), [])
  // Duplicate: the copy beside its original, as the builder's entities are.
  const placeCopy = useStableCallback((originalId: string, copyId: string) => onEntityStaged(copyId, parentOf(originalId)))
  const dup = useBoardDuplicate({ placeCopy, nameOf: nameNow })
  // Esc leaves a trace — once a popover open over the board has had it. Review & Save closes on
  // its own Esc, before anything on the board.
  const exitTraceOnEsc = () => {
    if (useStagedChangesStore.getState().isReviewPanelOpen) return true
    if (!tracingRef.current) return false
    if (document.querySelector('[role="dialog"]')) return true
    return exitTrace()
  }
  // Then Esc closes the drawer (the entity's, or the relationship's), then puts the search away — as
  // the Context View's. A dialog open over the board has its own Esc first.
  const closeDrawerOnEsc = () => {
    const { drawerNodeId, drawerNodeIds, drawerEdge: edgeOpen } = useCanvasStore.getState()
    if (!drawerNodeId && !drawerNodeIds && !edgeOpen) return false
    if (document.querySelector('[role="dialog"]')) return true
    // A drawer move: held, whole, while the drawer has edits not staged yet.
    useCanvasStore.getState().requestDrawerMove(() => {
      useCanvasStore.getState().closeNodeDrawer()
      clearSelection()
    })
    return true
  }
  const clearSearchOnEsc = () => {
    const session = searchRef.current
    if (session.panelOpen || useSearchStore.getState().matchUrnSet.size === 0) return false
    if (document.querySelector('[role="dialog"]')) return true
    session.clearQuery()
    return true
  }
  const interactions = useCanvasInteractions({
    selectableIds: () => (rf?.getNodes() ?? []).filter((n) => n.type === NODE_TYPE.entity).map((n) => n.id),
    onExitTrace: exitTraceOnEsc,
    onCloseEntityDrawer: closeDrawerOnEsc,
    onClearSearch: clearSearchOnEsc,
    duplicateSubtree: dup.duplicateSubtree,
    onNodeDuplicated: (originalId, copyId) => dup.revealCopy(originalId, copyId),
    onDuplicateWithOptions: (id) => { if (canWrite()) dup.setDuplicateFor(id) },
    // C: a link from the one entity selected — else the Connect tool, on or off.
    onConnectMode: (id) => connectApi.current?.arm(id),
    onConnectTool: () => connectApi.current?.toggleTool(),
    // Renamed, a card can sort past its container's window: it stays drawn, beside it.
    onInlineEditSave: (id) => explorer.getState().keep([[latest.current.containment.parentEdgeOf.get(id)?.source ?? null, id]]),
  })
  // Delete from data: the menu's and the Delete key's, with a notice that offers Undo.
  const deletes = useBoardDeletes({
    stageDeletes: interactions.stageDeletes,
    canWrite,
    tracing,
    isDraft: draft.isDraft,
    editModeEnabled: draft.editModeEnabled,
    canEditGraph,
    canEnterEdit: !!draft.graphId && !atRevision,
    isEntity,
    nameOf: nameNow,
    reach: draft.reach,
  })
  useLayoutEffect(() => { openContextMenu.current = interactions.openContextMenu })
  /** A right-click on the board's empty space: create here (inside what the board is focused on),
   *  select all. */
  const onPaneContextMenu = useCallback((event: MouseEvent | React.MouseEvent) => {
    openContextMenu.current(event as React.MouseEvent, { type: 'canvas', position: { x: event.clientX, y: event.clientY } })
  }, [])
  /** The pane menu's "Create entity here": inside the container the board is focused on. */
  const createHere = () => {
    if (!canWrite()) return
    const root = scopeRootId ? latest.current.nodeIndex.get(scopeRootId) : undefined
    useHierarchyBuilderStore.getState().open(root ? { parentUrn: String(root.data?.urn ?? root.id) } : undefined)
  }
  // Rename: F2 and the card's menu.
  const startRename = useBoardRename({ canWrite, entityOf: (id) => latest.current.nodeIndex.get(id), reveal, startInlineEdit: interactions.startInlineEdit })
  /** Where focus was as a rename began (F2: on the card, or in the navigator's list). */
  const renameFrom = useRef<Element | null>(null)
  const renameInPlace = useStableCallback((id: string) => {
    renameFrom.current = document.activeElement
    void startRename(id)
  })
  // The box closed, and focus fell with it (the reader didn't take it elsewhere): back where it was
  // as the rename began, else (a menu's item, gone) to the card renamed.
  const editing = interactions.state.inlineEdit.nodeId
  const wasEditing = useRef<string | null>(null)
  useEffect(() => {
    const was = wasEditing.current
    wasEditing.current = editing
    if (editing || !was) return
    const from = renameFrom.current
    renameFrom.current = null
    if (document.activeElement && document.activeElement !== document.body) return
    if (from instanceof HTMLElement && from !== document.body && from.isConnected) from.focus()
    else focusAfter(was, document.body)
  }, [editing, focusAfter])
  // Keys that change data ask the board when pressed: nothing where it takes no edits (Published,
  // no edit mode, a draft read-only for the reader) — nor from the press of T, in a trace.
  const keys = interactions.keyboardHandlers
  const writeKey = (fn: () => void) => () => { if (canWrite()) fn() }
  // The board's keys, listed (`?`): while the list is open the board's keys are off, so its Esc
  // closes the list and nothing else.
  const [shortcutsOpen, setShortcutsOpen] = useState(false)
  useCanvasKeyboard({
    enabled: !shortcutsOpen,
    handlers: {
      ...keys,
      // The builder is not drawn in a trace: Esc passes it by there (it is back once the trace ends).
      onCancel: () => {
        const { inlineEdit, commandPalette, contextMenu } = interactions.state
        if (tracingRef.current && useHierarchyBuilderStore.getState().isOpen
          && !inlineEdit.nodeId && !commandPalette.isOpen && !contextMenu.isOpen && exitTraceOnEsc()) return
        keys.onCancel()
      },
      onDelete: writeKey(() => {
        deletes.deleteFromData(useCanvasStore.getState().selectedNodeIds)
        clearSelection()
      }),
      // F2: rename the one entity selected, in place.
      onRename: writeKey(() => {
        const selected = useCanvasStore.getState().selectedNodeIds
        if (selected.length === 1) renameInPlace(selected[0])
      }),
      onDuplicate: writeKey(keys.onDuplicate),
      onDuplicateWithOptions: writeKey(keys.onDuplicateWithOptions),
      onCreate: () => openBuilder(),
      onConnectMode: writeKey(keys.onConnectMode),
      // T: trace what is selected — all of it, up to the trace's cap.
      onTrace: () => startTrace(useCanvasStore.getState().selectedNodeIds),
      // F: the Focus Lens on the one entity selected (as the toolbar's Lens).
      onFocusLens: () => {
        const selected = useCanvasStore.getState().selectedNodeIds
        if (selected.length === 1) openLens(selected[0])
      },
      // `/` and ⌘⇧F: the search box, and the results beside the board.
      onFocusSearch: () => searchRef.current.inputRef.current?.focus(),
      onToggleSearchPanel: () => searchRef.current.togglePanel(),
      // ⌘0 fits the board, as its zoom pill does; ⌘1–3 zoom to 50%, 75% and 100%. The reader has the
      // camera then: the board is not framed again when its lineage lands.
      onFitView: () => {
        letGo()
        if (rf) void fitBoard(rf)
      },
      onZoomPreset: (level) => {
        letGo()
        void rf?.zoomTo([0.5, 0.75, 1][level - 1], { duration: reducedMotion() ? 0 : 200 })
      },
      // ?: the board's keys — in place of the app's Help, which the list leads to.
      onShowShortcuts: () => setShortcutsOpen(true),
    },
  })
  // ⌘I folds or opens the trace's dock, as the Context View's (a key the shared hook leaves alone).
  useEffect(() => {
    if (!tracing) return
    const onKey = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null
      if (target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.isContentEditable)) return
      if ((e.metaKey || e.ctrlKey) && !e.shiftKey && e.key.toLowerCase() === 'i') {
        e.preventDefault()
        setDockExpanded((v) => !v)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [tracing])

  const onNodeClick: NodeMouseHandler<BoardNode> = useStableCallback((event, node) => {
    if (node.type !== NODE_TYPE.entity) return
    // A Mac Ctrl-click is the secondary click: the context menu answers it.
    if (isApplePlatform() && event.ctrlKey && !event.metaKey) return
    const rowEl = (event.target as HTMLElement).closest<HTMLElement>('[data-row-id]')
    const id = rowEl?.dataset.rowId ?? node.id
    // Picking the other side of a bulk link: a click adds a card to it (or takes it off), and the
    // selection stays.
    const bulk = useBulkLinkStore.getState()
    if (bulk.surface && bulk.pickingOnCanvas) {
      if (isSelectableNode(id) && !useCanvasStore.getState().selectedNodeIds.includes(id)) bulk.togglePicked(id)
      return
    }
    selectNode(id, multiSelectArmed || event.metaKey || event.ctrlKey || event.shiftKey)
  })

  const onNodeDoubleClick: NodeMouseHandler<BoardNode> = useStableCallback((event, node) => {
    if (node.type !== NODE_TYPE.entity || node.data.kind !== 'entity') return
    // Shift + double-click traces it (on a table's row, that column).
    if (event.shiftKey) {
      const rowEl = (event.target as HTMLElement).closest<HTMLElement>('[data-row-id]')
      startTrace([rowEl?.dataset.rowId ?? node.id])
      return
    }
    // A frame opens and closes from its header; a double-click in its body is a click on what is
    // inside, or on nothing.
    if (node.data.entity.display === 'frame' && node.data.arrangement === 'nested'
      && !(event.target as HTMLElement).closest('.gx-frame__header')) return
    if (node.data.entity.isContainer) actions.toggle(node.id)
  })

  useLayoutEffect(() => {
    openMenu.current = (id, event) => {
      event.preventDefault()
      interactions.openContextMenu(event, { type: 'node', id, data: (latest.current.nodeIndex.get(id) ?? traceRef.current.entities.get(id))?.data })
    }
  })

  const onNodeContextMenu: NodeMouseHandler<BoardNode> = useStableCallback((event, node) => {
    if (node.type !== NODE_TYPE.entity) return
    event.preventDefault()
    const rowEl = (event.target as HTMLElement).closest<HTMLElement>('[data-row-id]')
    const id = rowEl?.dataset.rowId ?? node.id
    interactions.openContextMenu(event as unknown as React.MouseEvent, { type: 'node', id, data: entityOf(id)?.data })
  })

  const menuTarget = interactions.state.contextMenu.target
  const menuActions = useMemo<ContextMenuAction[]>(() => {
    if (menuTarget?.type !== 'node') return []
    const close = interactions.closeContextMenu
    // Rename leads, for every entity the board may edit — a table's column too.
    const rename: ContextMenuAction[] = canEditGraph && !tracing && nodeIndex.has(menuTarget.id)
      ? [{ id: 'gx-rename', label: 'Rename', icon: 'PencilLine', shortcut: 'F2', dividerAfter: true, onClick: () => { close(); renameInPlace(menuTarget.id) } }]
      : []
    const item = visible.items.get(menuTarget.id)
    if (item?.kind !== 'entity' || !item.isContainer) return rename
    // In a trace: open or close it in the trace — nothing that changes the board's own.
    if (tracing) {
      return [item.expanded
        ? { id: 'gx-close', label: 'Close', icon: 'ChevronsUp', onClick: () => { close(); actions.toggle(item.id) } }
        : { id: 'gx-open', label: 'Open', icon: 'ChevronsDown', onClick: () => { close(); actions.toggle(item.id) } }]
    }
    // Every tool the card shows when pointed at is here too, for the keyboard: Search inside with them.
    const searchItem = {
      id: 'gx-search-inside', label: 'Search inside', icon: 'Search',
      onClick: () => { close(); actions.searchInside(item.id) },
    } satisfies ContextMenuAction
    // Too deep to open here: it opens where the board is focused inside it.
    if (item.tooDeep) {
      return [...rename, { id: 'gx-focus', label: 'Focus inside to open', icon: 'Focus', onClick: () => { close(); actions.focusInside(item.id) } }, searchItem]
    }
    const canFocus = item.deep
    const canTidy = item.expanded && arrangement === 'nested'
    const focusItem = {
      id: 'gx-focus', label: 'Focus inside', icon: 'Focus',
      onClick: () => { close(); actions.focusInside(item.id) },
    } satisfies ContextMenuAction
    const tidyItem = {
      id: 'gx-tidy', label: 'Tidy up inside', icon: 'Sparkles', dividerAfter: true,
      onClick: () => { close(); tidy(item.id) },
    } satisfies ContextMenuAction
    // Open level — while a run is going, the way to stop it; paused on this container, its choices.
    // A run paused elsewhere leaves these as they are: opening here starts afresh.
    const paused = isPausedOn(expandBelow.paused, [item.id]) ? expandBelow.paused : null
    const stop = () => { close(); expandBelow.cancel() }
    const levels: ContextMenuAction[] = expandBelow.running && !expandBelow.paused
      ? [{ id: 'gx-open-stop', label: 'Stop opening', icon: 'CircleStop', onClick: stop }]
      : paused
        ? pausedMenuActions(paused, (how) => { close(); expandBelow.resume(how) }, stop)
        : [
          { id: 'gx-open-level', label: 'Open the next level inside', icon: 'ListTree', onClick: () => { close(); expandBelow.expand([item.id], false) } },
          { id: 'gx-open-all', label: 'Open every level inside', icon: 'ArrowDownToLine', onClick: () => { close(); expandBelow.expand([item.id], true) } },
        ]
    const items: ContextMenuAction[] = [
      item.expanded
        ? { id: 'gx-close', label: 'Close', icon: 'ChevronsUp', onClick: () => { close(); actions.toggle(item.id) } }
        : { id: 'gx-open', label: 'Open', icon: 'ChevronsDown', onClick: () => { close(); actions.toggle(item.id) } },
      ...(item.expanded && item.display === 'rows'
        ? [{ id: 'gx-filter-columns', label: 'Filter columns…', icon: 'ListFilter' as const, onClick: () => { close(); actions.filterColumns(item.id) } }]
        : []),
      ...levels,
      ...(canFocus ? [focusItem] : []),
      { ...searchItem, dividerAfter: !canTidy },
      ...(canTidy ? [tidyItem] : []),
    ]
    return [...rename, ...items]
  }, [menuTarget, visible, interactions.closeContextMenu, actions, expandBelow, arrangement, tidy, tracing, canEditGraph, nodeIndex, renameInPlace])
  // A selection right-clicked: what its entities share, side by side (and, in a draft, edited).
  const selectionMenuActions = useMemo<ContextMenuAction[]>(() => {
    if (tracing || menuTarget?.type !== 'node') return []
    const ids = menuSelection(menuTarget.id, selectedIds).filter((id) => nodeIndex.has(id))
    return ids.length > 1 ? [compareSelectionAction(ids, interactions.closeContextMenu)] : []
  }, [tracing, menuTarget, selectedIds, nodeIndex, interactions.closeContextMenu])
  // A trace card's own actions, at the top of its menu: trace again from here, add it to this
  // trace, or take a starting point out — for the selection the card is part of.
  const tracedUrns = trace.walk.tracedUrns
  const traceMenuActions = useMemo<ContextMenuAction[]>(() => {
    if (!tracing || menuTarget?.type !== 'node') return []
    const ids = menuSelection(menuTarget.id, selectedIds)
    const several = ids.length > 1
    const urnOf = (id: string) => String(entityOf(id)?.data?.urn ?? id)
    const add = traceSeedAddition(tracedUrns, ids.map(urnOf))
    const urn = urnOf(menuTarget.id)
    // Taking out the only starting point would be leaving the trace: the menu's footer is that.
    const removable = !several && tracedUrns.length > 1 && tracedUrns.includes(urn)
    return [
      { id: 'trace-from-here', label: several ? `Trace these ${ids.length.toLocaleString()}` : 'Trace from here', icon: 'GitBranch', onClick: () => startTrace(ids) },
      ...(add.urns.length > 0 ? [{
        id: 'trace-add',
        label: add.urns.length > 1 ? `Add these ${add.urns.length.toLocaleString()} to this trace` : 'Add to this trace',
        icon: 'ListPlus' as const,
        disabled: !!add.blocked,
        hint: add.blocked ?? undefined,
        onClick: () => { if (!add.blocked) addSeeds(add.urns) },
      }] : []),
      ...(removable ? [{ id: 'trace-remove', label: 'Remove from this trace', icon: 'ListMinus' as const, onClick: () => removeSeed(urn) }] : []),
    ]
  }, [tracing, menuTarget, selectedIds, entityOf, tracedUrns, addSeeds, removeSeed, startTrace])
  // The drawer's Root cause, Impact and Full trace; and what it shows of an entity only a trace
  // brought.
  const traceUp = useCallback((id: string) => startTrace([id], 'up'), [startTrace])
  const traceDown = useCallback((id: string) => startTrace([id], 'down'), [startTrace])
  const traceFull = useCallback((id: string) => startTrace([id]), [startTrace])
  const resolveTraceNode = useMemo(() => walkedIn(traceEntities), [traceEntities])
  // "Ask about this": the questions drawer, asking about the entity (absent where questions are off).
  const askAboutNode = useAskAboutNode(resolveTraceNode)
  const edgeColorOf = useMemo(() => edgeColorIn(relationshipTypes, containmentTypes), [relationshipTypes, containmentTypes])

  // ── Morphing between arrangements ──────────────────────────────
  /** The card the camera keeps still through a switch of arrangement: the selection when it is in
   *  view, else the card nearest the middle of the view. A card, not an open container: a card is
   *  a card in every arrangement. */
  const morphAnchor = useStableCallback((): string | null => {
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
  })

  // ── Map colours ────────────────────────────────────────────────
  const colorOf = useMemo(() => mapColorIn(entityTypes, entityOf), [entityTypes, entityOf])

  if (!isSchemaReady) {
    return (
      <div className="w-full h-full flex items-center justify-center bg-canvas">
        <span className="flex items-center gap-3 text-sm text-ink-muted">
          <Loader2 className="w-5 h-5 animate-spin text-accent-lineage" /> Loading the semantic layer…
        </span>
      </div>
    )
  }

  // Empty once a load has come back with nothing — not while it loads, and never under the
  // router's overlay for a load that failed.
  const isEmpty = nodes.length === 0 && hydrationPhase === 'complete' && hydrationStatus === 'ready'
  const relationshipOpen = !!drawerEdge && !nodeDrawerOpen
  // The board takes edits: a draft the reader may write, with no trace holding it.
  const editable = canEditGraph && !tracing
  // One held entity gets the bar only where a click does not open its details (the CV's rule).
  const offerDetails = !opensDetails && selectedIds.length === 1 && !nodeDrawerOpen
  // A line that is one relationship, not a roll-up, can also go, or turn round, from its menu.
  const singleLine = menuLine && menuLine.members.length === 1 && !menuLine.rollup ? menuLine.members[0] : null
  // The board's providers hold the whole canvas: its chrome (the trail, the navigator) reads where the
  // reader is and asks the board to go places, as its cards do.
  return (
    <BoardTokensContext.Provider value={tokens}>
    <BoardActionsContext.Provider value={actions}>
    <BoardFocusContext.Provider value={focus}>
    <BoardCursorContext.Provider value={cursor}>
    <BoardPortsContext.Provider value={boardPorts}>
    <BoardViewContext.Provider value={boardView}>
    <BoardMatchesContext.Provider value={boardMatches}>
    <ColumnFiltersContext.Provider value={columnFilters}>
    <BoardTraceContext.Provider value={boardTrace}>
    <BoardChangesContext.Provider value={boardChanges}>
    <BoardWritableContext.Provider value={editable}>
    <ViewSearchSessionContext.Provider value={search}>
    <ViewRowSearchContext.Provider value={search.rowSearch}>
    {/* Whatever the reader does next is theirs: an entity just gone to stops pulling the camera
        back to it, and the board is not framed again when its lineage lands (the zoom pill, a
        drag, the toolbar, a chevron — not only a pan or a zoom of the board). */}
    <div className={cn('w-full h-full relative flex flex-col', className)}
      onPointerDownCapture={letGo} onKeyDownCapture={letGo}>
      {/* What the board's actions changed, said to a screen reader: the same region in and out of a
          trace. */}
      <BoardStatus announcer={announcer} />
      <CanvasToolRow
        lead={(
          <BoardLead
            navigator={{ open: showNavigator, onToggle: () => setShowNavigator(!showNavigator) }}
            path={<BoardPath scope={scope} onGo={(depth) => goTo(scope.slice(0, depth), { focusLeft: true })} />}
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
              say(`Arranged as ${ARRANGEMENT_NAMES[a]}`)
            }}
            onOpenLevel={() => expandBelow.expand(rootEntities, false)}
            onCloseAll={() => {
              expandBelow.cancel()
              for (const id of expanded) cancelChildLoad(id)
              explorer.getState().closeAll()
            }}
            canOpen={rootEntities.length > 0}
            canClose={expanded.size > 0}
            // Paused at a checkpoint, it is not busy: Open level starts afresh (the menu and the
            // notice resume the paused run).
            busy={expandBelow.running && !expandBelow.paused}
            tracing={tracing}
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
              onFit: () => void fitBoard(rf),
            } : undefined}
            mapAndGrid
            lines={{ mode: renderMode, onMode: setBoardLineMode }}
            board
          />
        )}
        // The legend's lineage row: hidden, the board draws no lineage (a trace still draws its own).
        showLineageFlow={!hiddenTypes.has(LINEAGE_KEY)}
        onToggleLineageFlow={() => visibility.toggle(LINEAGE_KEY)}
        traceActive={tracing}
        onStartTrace={(id) => startTrace([id])}
        onExitTrace={exitTrace}
        trace={{
          seedCount: selectedIds.length,
          onStart: () => startTrace(useCanvasStore.getState().selectedNodeIds),
          depth: traceOn ? { upstream: trace.sides.depthUp, downstream: trace.sides.depthDown, onChange: setTraceDepth } : undefined,
          history: traceSession.launcher,
          saved: traceSession.saved,
        }}
        multiSelectArmed={multiSelectArmed}
        onToggleMultiSelect={() => setMultiSelectArmed((v) => !v)}
        propertyManagerOpen={propertyManagerOpen}
        onTogglePropertyManager={viewId ? () => setPropertyManagerOpen((v) => !v) : undefined}
        onRevealOnCanvas={(id) => void reveal(id)}
        // The Lens's Trace traces from what was picked in it; its Show on canvas draws what was
        // walked — not while a trace holds the board (it would load into it).
        lens={{ onTrace: (id) => startTrace([id]), onShowPath: tracing ? undefined : (ids) => void showOnBoard(ids) }}
        lensRef={lensOpener}
        draftTotal={draftTotal}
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
          // Change what the search found, in bulk — the matches, or what was picked among them.
          onEditMatches={editable ? (query, count) => usePropertyJobsStore.getState().requestOp({
            target: searchPreset(query.predicate, query.scope?.scopeMode === 'data_source' ? 'data_source' : 'view', count ?? undefined),
          }) : undefined}
          onEditPicked={editable
            ? (urns) => usePropertyJobsStore.getState().requestOp({ target: { kind: 'selection', ids: urns } })
            : undefined}
          onEditPickedEdges={editable
            ? (ids) => usePropertyJobsStore.getState().requestOp({ target: { kind: 'relationships', ids } })
            : undefined}
        />
        {showNavigator && !tracing && (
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
        <div ref={bodyRef} data-canvas-body data-frosted-cards={frostedCards || undefined} className="relative flex-1 min-w-0 flex flex-col">
          {/* The top of the board — the Context View's one status stack: the data banners, then what
              the board is showing (a load that came back short), in flow; what it is doing floats
              just below, over the board: the trace's walk, a link being drawn, then where the
              selection sits — so neither pill ever covers the trail. */}
          <CanvasStatusStack
            notices={providerPill}
            activity={<>
              {/* The trace, narrated while its walk runs: Cancel leaves it, Continue lifts the memory
                  checkpoint, Try again asks again for what failed. */}
              {tracing && trace.walk.progress && (
                <TraceWalkIndicator
                  key={traceSeedKey(tracedUrns)}
                  phase={trace.walk.progress.phase}
                  nodes={trace.walk.progress.nodes}
                  flows={trace.walk.progress.flows}
                  requests={trace.walk.progress.requests}
                  pending={trace.walk.progress.pending}
                  error={trace.walk.progress.error}
                  upCount={trace.view?.counts.up ?? 0}
                  downCount={trace.view?.counts.down ?? 0}
                  onCancel={exitTrace}
                  onContinue={trace.walk.continuePastCheckpoint}
                  onRetry={trace.walk.retryWalk}
                />
              )}
              {/* The connect pill, put here by BoardConnect. */}
              <div ref={setConnectSlot} className="contents" />
              {trail.length > 0 && !tracing && <BoardTrail steps={trail} onGo={goToStep} />}
            </>}
          >
            <CanvasDataBanners
              aggregationTruncated={aggregationTruncated}
              aggregationStaleReason={aggregationStaleReason}
              aggregationDegradedDetail={aggregationDegradedDetail}
              aggregationError={aggregationError}
              retryAggregated={retryAggregated}
              projectionCatchUp={projectionCatchUp}
              edgeFetchFailures={edgeFetchFailures}
              edgesTruncated={edgesTruncated}
              retryEdges={hydration.retryEdges}
              scopeWsId={draft.scopeWsId}
              dataSourceId={draft.dataSourceId}
              noContainmentTypes={isSchemaReady && containmentTypes.length === 0 && edges.length > 0}
              // A subset view whose matches can't be listed says why.
              subsetIssue={activeView?.search ? (searchViewsOn ? storeSubsetIssue : 'off') : null}
            />
          </CanvasStatusStack>
          {/* The board, under the stack: a banner pushes it down rather than covering it. */}
          <div className="relative flex-1 min-h-0">
            <GraphBoard
              nodes={flowNodes}
              lines={lineLayer}
              structure={structure}
              onInit={setRf}
              onNodeClick={onNodeClick}
              onNodeDoubleClick={onNodeDoubleClick}
              onNodeContextMenu={onNodeContextMenu}
              onPaneClick={clearSelection}
              onPaneContextMenu={onPaneContextMenu}
              onMoveStart={(event) => {
                cameraMoving.current = true
                if (!event) return
                cameraTouched.current = true
                following.current = null
              }}
              onMoveEnd={onMoveEnd}
              onNodeDrop={onNodeDrop}
              showGrid={showGrid}
              morphKey={traceOn ? 'trace' : arrangement}
              glide={glide}
              keys={boardKeys}
            >
              <BoardTabStop board={tabStopBoard} reach={reachCard} moving={ownMoveLeft} onGaveUp={(id) => say(`Couldn’t bring ${nameAt(id)} into view — focus is on the board`)} />
              {namedLanes.length > 0 && <LaneLabels lanes={namedLanes} />}
              {shownArrangement === 'flow' && layout.columns && <FlowHeaders columns={layout.columns} grid={layout.grid} />}
              <OverviewLayer blocks={overview} colorOf={overviewColor} onWent={overviewWent} />
              <ZoomPill>
                {!traceOn && (
                  <BoardLegend
                    rows={legendRows}
                    hidden={hiddenTypes}
                    onToggle={visibility.toggle}
                    onSolo={(key) => visibility.solo(key, legendRows.map((r) => r.key))}
                    onShowAll={visibility.showAll}
                  />
                )}
                <ShortcutsButton onOpen={() => setShortcutsOpen(true)} />
              </ZoomPill>
              {/* Bottom right: the tab's memory, what this view has loaded, a blank model's first
                  steps in its draft, then the map. */}
              <BoardDock dataSourceId={draft.dataSourceId}>
                {isBlankModel && draft.isDraft && draft.graphId && (
                  <FirstStepsChecklist
                    graphId={draft.graphId}
                    mainHeadSeq={resolved.data?.mainHeadCommitSeq ?? 0}
                    className="static z-auto pointer-events-auto"
                  />
                )}
                {showMinimap && <BoardMap nodes={flowNodes} colorOf={colorOf} />}
              </BoardDock>
            </GraphBoard>
            {isEmpty && (isBlankModel ? (
              <BlankCanvasEmptyState
                modelName={activeView?.name ?? null}
                isDraft={draft.isDraft}
                canManage={canManage}
                onAddEntity={() => openBuilder()}
                onStartBuilding={() => { void ensureDraftOpen() }}
              />
            ) : <BuilderEmptyState />)}
          </div>
          {/* The trace's dock: its reach, sides and depth, history, link, keep and export. */}
          {tracing && (
            <BoardTraceDock
              trace={trace}
              session={traceSession}
              provider={provider}
              lineageTypes={lineageTypes}
              colorOf={edgeColorOf}
              expanded={dockExpanded}
              onToggleExpanded={() => setDockExpanded((v) => !v)}
              onExit={exitTrace}
              onTraceFrom={(urn) => startTrace([urn])}
              // An entity only the walk holds opens too: the drawer resolves it through `resolveTraceNode`.
              onOpenDetails={(ref) => useCanvasStore.getState().openNodeDrawer(ref)}
            />
          )}
          {/* What is held, and what to do with all of it (outside a trace, whose dock reads it; the
              Link panel takes its place while open). */}
          {!tracing && bulkLinkSurface !== 'panel' && (
            <SelectionBar
              nodeIds={selectedIds}
              labelFor={(id) => nameOf(nodeIndex.get(id), id)}
              onRemove={(id) => selectNode(id, true)}
              onClear={clearSelection}
              onTrace={() => startTrace(selectedIds)}
              onOpenLens={selectedIds.length === 1 ? () => openLens(selectedIds[0]) : undefined}
              onOpenDetails={offerDetails ? () => useCanvasStore.getState().openNodeDrawer(selectedIds[0]) : undefined}
              onOpenShared={selectedIds.length > 1 ? () => useCanvasStore.getState().openNodesDrawer(selectedIds) : undefined}
              sharedEditable={editable}
              onLink={editable ? () => useBulkLinkStore.getState().openPanel() : undefined}
              placementClassName="left-4 bottom-16 right-[calc(1rem_+_var(--board-dock-width,0px))]"
              hint={<><Kbd shortcut="mod" /> click adds one<span className="mx-0.5 text-ink-muted/60" aria-hidden>·</span><Kbd shortcut="shift" /> drag selects a box</>}
            />
          )}
          {/* Drawing links: the band, the reminder, the type picker — and linking a selection. */}
          <BoardConnect
            apiRef={connectApi}
            writable={editable}
            canWrite={canWrite}
            board={boardEl}
            onEngage={dropHover}
            stageEdgeCreate={interactions.stageEdgeCreate}
            nameOf={nameNow}
            pillSlot={connectSlot}
          />
          <BoardBulkLinks
            writable={editable}
            canWrite={canWrite}
            selection={selectedIds}
            nameOf={nameNow}
            stageEdgeCreateMany={interactions.stageEdgeCreateMany}
          />
        </div>
        {builderMounted && !tracing && (
          <HierarchyBuilderPanel onClose={() => useHierarchyBuilderStore.getState().close()} onEntityStaged={onEntityStaged} />
        )}
        {buildOpen && !tracing && <BuildPanel onClose={() => useHierarchyBuilderStore.getState().close()} />}
        {drawersShown && <EntityDrawer
          canEdit={canEditGraph && !tracing}
          writesLocked={tracing}
          onFocusNode={(id) => reveal(id)}
          onLocateMany={(ids) => void showOnBoard(ids)}
          resolveNode={resolveTraceNode}
          onTraceUp={traceUp}
          onTraceDown={traceDown}
          onFullTrace={traceFull}
        />}
        {drawersShown && relationshipOpen && (
          <RelationshipDrawer
            canEdit={canEditGraph && !tracing}
            writesLocked={tracing}
            onFocusNode={(id) => reveal(id)}
            onLocateMany={(ids) => void showOnBoard(ids)}
            onDeleteEdge={canEditGraph && !tracing ? interactions.deleteEdge : undefined}
            onReverseEdge={canEditGraph && !tracing ? interactions.reverseEdge : undefined}
          />
        )}
        {/* Property Manager: the view's display rules, and its properties to change in bulk. */}
        {viewId && (
          <PropertyManagerDrawer
            viewId={viewId}
            open={propertyManagerOpen}
            onClose={() => setPropertyManagerOpen(false)}
            knownEntityTypes={entityTypes.map((t) => t.id)}
            onSearchPredicate={(p) => {
              useSearchStore.getState().requestSearchRun(p, 'property-manager')
              search.openPanel()
            }}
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
        customActions={selectionMenuActions}
        viewOnly={!editable}
        onTraceNode={tracing ? undefined : (id) => startTrace(menuSelection(id, selectedIds))}
        onFocusConnections={openLens}
        onAskAboutNode={askAboutNode}
        trace={tracing ? { actions: traceMenuActions, editingPaused: canEditGraph, onExit: exitTrace } : undefined}
        // Edits — only where the board takes them (a draft the reader may write, no trace); each
        // asks the board again when chosen.
        onCreateChild={editable ? (id) => { if (canWrite()) interactions.createChild(id) } : undefined}
        onConnect={editable ? (id) => { if (canWrite()) connectApi.current?.arm(id, interactions.state.contextMenu.position) } : undefined}
        onLinkNode={editable ? (id) => {
          if (!canWrite()) return
          askedFor.current = id
          useCreateLinkStore.getState().open({
            sourceUrn: String(latest.current.nodeIndex.get(id)?.data?.urn ?? id),
            anchor: interactions.state.contextMenu.position,
          })
        } : undefined}
        onDuplicateWithOptions={editable ? (id) => { if (canWrite()) dup.setDuplicateFor(id) } : undefined}
        onMoveToParent={editable && menuTarget?.type === 'node' && nodeIndex.has(menuTarget.id)
          ? (id) => { if (canWrite()) { askedFor.current = id; setMoveParentFor(id) } } : undefined}
        moveToParentHint={dataTagText(draft.reach)}
        deleteFromData={deletes.menuItem}
        // A line: what it stands for; a line that is one relationship can also go, or turn round.
        onEditEdge={() => { if (menuLine) onLineClick(menuLine) }}
        onDeleteEdge={editable && singleLine ? () => { if (canWrite()) interactions.deleteEdge(singleLine.id) } : undefined}
        onReverseEdge={editable && singleLine ? () => { if (canWrite()) interactions.reverseEdge(singleLine.id) } : undefined}
        // The empty board: make an entity there (inside what the board is focused on), or select all.
        onCreateNode={editable ? createHere : undefined}
        createNodeInside={scopeRootId ? nameOf(nodeIndex.get(scopeRootId), scopeRootId) : undefined}
        onSelectAll={interactions.selectAll}
        menuRole
      />
      {/* Rename in place (F2, or the card's menu): the save stages the new name. */}
      <InlineNodeEditor
        nodeId={interactions.state.inlineEdit.nodeId}
        value={interactions.state.inlineEdit.value}
        position={interactions.state.inlineEdit.position}
        onSave={interactions.saveInlineEdit}
        onCancel={interactions.cancelInlineEdit}
      />
      {/* Duplicate… — what comes with the copy, counted before anything is staged. */}
      {dup.duplicateFor && editable && (
        <DuplicateDialog
          nodeId={dup.duplicateFor}
          prepare={dup.prepareDuplicate}
          commit={dup.commitDuplicate}
          onDone={(originalId, copyId, counts) => {
            selectNode(copyId)
            const relationships = counts.internal + counts.incoming + counts.outgoing
            dup.revealCopy(originalId, copyId, [
              `${counts.entities.toLocaleString()} ${counts.entities === 1 ? 'entity' : 'entities'}`,
              relationships > 0 ? `${relationships.toLocaleString()} ${relationships === 1 ? 'relationship' : 'relationships'}` : null,
            ].filter(Boolean).join(' and '))
          }}
          onClose={() => dup.setDuplicateFor(null)}
        />
      )}
      {/* Move to another parent… — a data change, chosen in a dialog (the board is its host). */}
      <MoveParentDialog nodeId={editable ? moveParentFor : null} reach={draft.reach} onClose={() => setMoveParentFor(null)} />
      {/* Link to… — finds the other end by name. */}
      {linkOpen && <CreateLinkPopover onCreateLink={(s, t, e) => (canWrite() ? interactions.stageEdgeCreate(s, t, e) : null)} />}
      <PropertyOpHost
        viewId={viewId ?? ''}
        graphWrite={propertyGraphWrite}
        blocked={tracing && canEditGraph ? 'A trace is read-only — leave it to change properties.' : null}
        knownEntityTypes={entityTypes.map((t) => t.id)}
        onOpenManager={() => setPropertyManagerOpen(true)}
      />
      {/* Steps through what changed, on the board, when Review & Save or the version bar starts it. */}
      <ChangeNavigator reveal={revealStep} savedTotal={draftTotal} />
      {/* Review & Save: the draft's staged edits, saved as one commit. Not while a trace holds the
          board — a save re-keys what it draws. */}
      <StagedChangesPanel
        wsId={draft.scopeWsId} graphId={draft.graphId} dataSourceId={draft.dataSourceId} viewId={draft.viewId}
        reach={draft.reach} draftTotal={draftTotal}
        onReveal={(id) => {
          useCanvasStore.getState().openNodeDrawer(id)
          void reveal(id)
        }}
        onConfirm={() => {
          if (!tracingRef.current) return draft.save()
          notify('info', 'Leave the trace first — saving changes what the board draws.')
          return false
        }}
      />
      <GripGhost store={grip.store} />
      <BoardShortcuts open={shortcutsOpen} onClose={() => setShortcutsOpen(false)} writable={editable} />
      {/* Mounted only while open, as the link popover. */}
      {interactions.state.commandPalette.isOpen && (
        <CommandPalette
          isOpen
          onClose={interactions.closeCommandPalette}
          onCreateEntity={canEditGraph && !tracing ? (typeId) => {
            interactions.closeCommandPalette()
            openBuilder(typeId)
          } : undefined}
          onSelectEntity={(id) => {
            selectNode(id)
            void reveal(id)
          }}
        />
      )}
    </div>
    </ViewRowSearchContext.Provider>
    </ViewSearchSessionContext.Provider>
    </BoardWritableContext.Provider>
    </BoardChangesContext.Provider>
    </BoardTraceContext.Provider>
    </ColumnFiltersContext.Provider>
    </BoardMatchesContext.Provider>
    </BoardViewContext.Provider>
    </BoardPortsContext.Provider>
    </BoardCursorContext.Provider>
    </BoardFocusContext.Provider>
    </BoardActionsContext.Provider>
    </BoardTokensContext.Provider>
  )
}

export default GraphExplorerCanvas
