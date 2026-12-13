/**
 * ContextViewCanvas - Enterprise-grade Context View with User-Defined Layers
 *
 * Displays entities in a horizontal left-to-right flow with:
 * - User-defined layer columns (Source → Staging → Refinery → Report)
 * - Collapsible containers within each layer
 * - Entities flow from left (sources) to right (consumers)
 * - Configurable layer definitions via schema
 * - Lineage flow overlay support
 * - Backend-persisted blueprints (Save / Load / Quick Start Templates)
 *
 * Orchestrator component — delegates layer assignment, edge projection,
 * highlight state, and rendering to extracted hooks and components.
 */

import React, { useState, useMemo, useCallback, useRef, useEffect, useContext } from 'react'
import { AnimatePresence, motion, useReducedMotionConfig } from 'framer-motion'
import { cn, generateId } from '@/lib/utils'
import {
  useSchemaStore,
  normalizeEdgeType,
  useEdgeTypeMetadataMap,
} from '@/store/schema'
import {
  useViewContainmentEdgeTypes,
  useViewLineageEdgeTypes,
  useViewIsContainmentEdge,
  useViewRelationshipTypes,
  useViewEntityTypes,
  useViewRootEntityTypes,
  useViewEntityTypeHierarchyMap,
} from '@/hooks/useViewSchema'
import { isSelectableNode, useCanvasStore, useCanvasVersion, type LineageEdge, type LineageNode } from '@/store/canvas'
import { useInstanceAssignments, useReferenceModelStore } from '@/store/referenceModelStore'
import { registerLayoutWriter, registerMoveHost } from '@/store/canvasLayoutBridge'
import { registerCanvasActions } from '@/store/canvasActionsBridge'
import { useAssistantStore } from '@/features/ai-assistant/store/assistantStore'
import { useSearchSchema } from '@/hooks/useSearchSchema'
import { decodePredicate } from '@/utils/predicateCodec'
import { decodeSearchParam } from '@/lib/viewShareLink'
import { MOVE_NOTICE_MS, discardAction, useReparentNode } from './useReparentNode'
import { useWorkspacesStore } from '@/store/workspaces'
import { useWorkspaceViewCounts } from '@/features/ontology/hooks/useWorkspaceViewCounts'
import { columnChoices, dataNoticeTail, dataTagText, moveFooter, reachNote, viewNotice, type DataReach } from './changeKind'
import { MoveParentDialog } from './MoveParentDialog'
import { MapColumnDialog, type MapCandidate } from './MapColumnDialog'
import { DeleteColumnDialog, type DeleteColumnPlan } from './DeleteColumnDialog'
import {
  columnAfter, fateLines, fateOf, groupsLine, namesOf, outermostOf, placedLine, type PlacementAfter,
} from './columnDelete'
import type { DeleteImpact } from '@/services/versioningApiService'
import { columnKind, mapOffer, type MapOffer } from './columnKind'
import { nodeIndexOf } from '@/lib/storeIndex'
import { registerLayoutSaveFlusher } from '@/lib/pendingLayoutSave'
import { usePreferencesStore } from '@/store/preferences'
import { usePersonaMode, usePersonaStore } from '@/store/persona'
import { useOpensDetailsOnSelect } from '@/store/detailsOnSelect'
import { useFeature } from '@/store/features'
import { NarrowChip } from '@/features/narrow/NarrowChip'
import { NarrowComposer } from '@/features/narrow/NarrowComposer'
import { useAskAboutNode } from '@/features/discussions/useAskAboutNode'
import { PRESETS as NARROW_PRESETS, seedsLabel as narrowSeedsLabel, specFor, specKey, type PresetId } from '@/features/narrow/model'
import { canShareNarrow, decodeNarrowShare, narrowLink } from '@/features/narrow/narrowShareCodec'
import { useNarrowStore, type NarrowDraft } from '@/features/narrow/narrowStore'
import { narrowErrorText } from '@/features/narrow/useNarrowResolve'
import { SaveAsView } from '@/features/search-views/SaveAsView'
import { SubsetIssueBanner } from '@/features/search-views/SubsetIssueBanner'
import { UpdateSubsetSearchDialog } from '@/features/search-views/UpdateSubsetSearchDialog'
import { getSearchStatus, putSearch, SEARCH_VIEW_QUERY_KEY } from '@/services/searchViewsApi'
import type { SearchViewStatus } from '@/types/searchView'
import { memberActionsFor } from '@/features/live-views/model'
import { getMembershipStatus, memberOps, MEMBERSHIP_QUERY_KEY } from '@/services/liveViewsApi'
import type { MemberOps, MembershipExpand, MembershipSpec } from '@/types/membership'
import type { Predicate, SearchQuery } from '@/types/search'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useBranchStore, useGraphId } from '@/store/branchStore'
import { Link, useNavigate } from 'react-router-dom'
import { usePermission, useAuthStore } from '@/store/auth'
import { graphStoreLimitsPath } from '@/components/admin/shared/aggregationKnobs'
import { canvasScopeWorkspaceId } from '@/lib/canvasScope'
import { useCanvasBranchId } from '@/hooks/useCanvasBranchId'
import { remapIdSet, useDraftSave, useStagedUndoShortcuts } from '@/features/versioning/canvas/useDraftSave'
import { VERSIONING_KEYS, useResolveGraph } from '@/features/versioning/hooks/useVersioning'
import { useActiveDraftAccess } from '@/features/versioning/hooks/useActiveDraftAccess'
import { VIEW_ONLY_DRAFT } from '@/features/versioning/hooks/useEntityEditing'
import { useViewExecutionContext } from '@/providers/ViewExecutionContext'
import { deriveViewCapabilities } from '@/lib/viewAccess'
import { edgeTypeCopy, relationshipLabel } from '@/lib/relationshipLabel'
import { connectedEdgeTypes, deriveConnectableEdges } from '@/services/ontologyPreflightService'
import { useGraphProvider } from '@/providers'
import type { AggregatedEdgeInfo, GraphNode, TraceV2Result, UnplacedTopLevelResult } from '@/providers/GraphDataProvider'
import { RemoteGraphProvider } from '@/providers/RemoteGraphProvider'
import { claimedFeedTypes, layerClaimedTypes, pinsFeedKey, subsetFeedKey, useGraphHydration } from '@/hooks/useGraphHydration'
import { toCanvasNode } from '@/lib/canvasNodeMapper'
import { ENTITY_COLUMNS_MAX } from '@/components/views/ViewWizard/useTopLevelEntities'
import { placedOfTypes, rootTypesToCheck } from './unplacedRoots'
import { Crosshair, X, History, Workflow, ChevronUp, ChevronDown, Sparkles } from 'lucide-react'
import { LayerStrip } from './LayerStrip'
import { CanvasEdgeFades } from './CanvasEdgeFades'
import { SelectionBar } from './SelectionBar'
import { LayerSettingsPanel } from './LayerSettingsPanel'
import { useRevealNode, type RevealOptions } from '@/hooks/useRevealNode'
import { useCanvasReveal } from '@/store/canvasReveal'
import { ChangeNavigator } from './ChangeNavigator'
import { useLocateManyOnCanvas } from '@/hooks/useLocateManyOnCanvas'
import { useRevealPartners, REVEAL_PARTNERS_CAP } from '@/hooks/useRevealPartners'
import { primeLineageFor } from '@/lib/primeLineageFor'
import { lookupRetryDelayMs } from '@/config/polling'
import { shouldAutoLoadFirstPage } from './autoLoadFirstPage'
import { feedRemainder } from './feedRemainder'
import {
  childLoadMessage, connectionsLoadedMessage, layersPlacedMessage, loadingChildrenMessage,
  openedViewMessage, openingViewMessage,
} from './loadMessages'
import { useExternalDegrees } from '@/hooks/useExternalDegrees'
import { containmentUpPath, useAncestorChains } from '@/hooks/useAncestorChains'
import { useHolderRollups } from '@/hooks/useHolderRollups'
import { useContainerRollups } from '@/hooks/useContainerRollups'
import { usePlacementAncestry } from '@/hooks/usePlacementAncestry'
import { usePlacementChains } from '@/hooks/usePlacementChains'
import {
  compilePlacementSpec, factsFromCanvasData, factsFromGraphNode, isMember, place, suggestPlacement,
  type CompiledPlacementSpec, type PlacementFacts,
} from '@/lib/placement/placement'
import { buildWizardPlacement } from '@/components/views/ViewWizard/effectivePlacement'
import { primeRevealSpine } from '@/lib/primeRevealSpine'
import { rememberUrnLabels } from '@/lib/urnLabels'
import { buildPlacements, type PlacementInfo } from './placement'
import type { PlacedReason } from './FlatTreeItem'
import {
  useRevealSearchHit, usePrefetchSearchHitSpine, canvasDisplayName, LANDED_NOWHERE,
  type RevealSearchHit,
} from '@/hooks/useRevealSearchHit'
import { useMatchUrnSet, useSearchStore, type MatchedEdge } from '@/store/searchStore'
import { useAggregatedLineage, useAggregatedEdgesCacheVersion } from '@/hooks/useAggregatedLineage'
import { renderedAggregationTargets, unparentedRows } from './aggregationTargets'
import { EdgeDetailPanel, generateEdgeTypeFilters } from '../../panels/EdgeDetailPanel'
import { EntityDrawer } from '../../panels/entity/EntityDrawer'
import { RelationshipDrawer } from '../../panels/RelationshipDrawer'
import { lineForTarget, targetFromLine, targetFromMembers, type DrawnLine } from '@/lib/drawerEdgeTarget'
import { HierarchyBuilderPanel } from '../create/HierarchyBuilderPanel'
import { useHierarchyBuilderStore } from '../create/hierarchyBuilderStore'
import {
  childTypesLookup, resolveCreationScope, SCOPE_CHOICE_LIMIT, type CreationScope, type ScopeNode,
} from '../create/resolveCreationScope'
import { resolveEntityName, type EntityNameFields } from '@/lib/entityDisplayName'
import { BuildPanel, type ContractRowLayer } from '../create/buildmode/BuildPanel'
import { buildTypeLayerMap, buildTypeLayerMapFromContract, resolveRowLayer } from '../create/buildmode/resolveRowLayer'
import { ConnectionsPanel } from './connections/ConnectionsPanel'
import { DataLoadsPanel } from './DataLoadsPanel'
import { MemoryGauge } from './MemoryGauge'
import { BulkLinkPanel } from './BulkLinkPanel'
import { BulkLinkCard } from './BulkLinkCard'
import { BulkLinkMarks } from './BulkLinkMarks'
import { useBulkLinkStore } from './bulkLinkStore'
import { dropVerdict, type LinkPair } from '@/lib/bulkLinks'
import { buildConnectionModel } from './connections/connectionModel'
import { useConnectionVisibility } from '@/store/connectionVisibility'
import { useBandReservation, useViewportReservation } from './useBandReservation'

import { buildTraceLaneIndex, isReverseTraceWire } from '@/hooks/lib/traceWireDirection'
import { useUnifiedTrace, type UseUnifiedTraceResult, type TraceResult } from '@/hooks/useUnifiedTrace'
import { useEdgeDetailPanel, useEdgeTypeFilters } from '@/hooks/useEdgeFilters'
import { getEdgeTypeDefinition, getEdgeTypeFromSchema, type EdgeTypeDefinition } from '@/utils/edgeTypeUtils'

// UX-first interaction components
import { CanvasContextMenu, type ContextMenuAction, type EntityExit, type MoveChoices } from '../CanvasContextMenu'
import { compareSelectionAction, menuSelection } from '../selectionMenu'
import { InlineNodeEditor } from '../InlineNodeEditor'
import { CommandPalette, type CommandItem } from '../CommandPalette'
import { useEdgeConnect } from '../edge-create/useEdgeConnect'
import { ConnectionDragLayer } from '../edge-create/ConnectionDragLayer'
import { ConnectModePill } from '../edge-create/ConnectModePill'
import { EdgeTypePickerPopover } from '../edge-create/EdgeTypePickerPopover'
import { CreateLinkPopover } from '../edge-create/CreateLinkPopover'
import { useCreateLinkStore } from '../edge-create/createLinkStore'
import { ensureDraftOpen } from '@/features/versioning/model/ensureDraftOpen'
import { BlankCanvasEmptyState } from './BlankCanvasEmptyState'
import { FirstStepsChecklist } from './FirstStepsChecklist'
import { useCanvasInteractions } from '@/hooks/useCanvasInteractions'
import { useCanvasKeyboard } from '@/hooks/useCanvasKeyboard'
import { copyPlacements, useDuplicateSubtree } from '@/hooks/useDuplicateSubtree'
import { DuplicateDialog } from './DuplicateDialog'

import type { ViewLayerConfig, LayerNodeSortAlgo, LayerNodeSortMode } from '@/types/schema'

// Extracted types, constants, hooks, and components
import { defaultReferenceModelLayers } from './constants'
import { useLayerAssignment } from '@/hooks/useLayerAssignment'
import { useDeletionGhosts } from '@/features/versioning/canvas/useDeletionGhosts'
import { useContainmentHierarchy } from '@/hooks/useContainmentHierarchy'
import { useEdgeProjection } from '@/hooks/useEdgeProjection'
import { useHighlightState } from '@/hooks/useHighlightState'
import { useTraceFilteredHierarchy } from '@/hooks/useTraceFilteredHierarchy'
import { computeTraceMergeSpine } from '@/hooks/lib/traceMergeSpine'
import { LayerColumn } from './LayerColumn'
import { SORT_MODE_LABELS } from './LayerSortMenu'
import { CanvasStatusChips } from './CanvasStatusChips'
import { CanvasStatusStack } from './CanvasStatusStack'
import { selectableIdsInLayer } from './layerSelection'
import { isPausedOn, nextLevel, outermost, pausedMenuActions, useExpandBelow, type ExpandTree } from './useExpandBelow'
import { CHILDREN_PAGE_SIZE } from '@/config/pagination'
import { useCanvasProviderPill } from '../canvasProviderPill'
import { computeFitZoom, COLUMN_GAP_PX } from './fitZoom'
import { useLayerFold } from './useLayerFold'
import { useColumnsOutOfSight } from './useColumnsOutOfSight'
import { keepClearOfDrawer, shiftToClear } from './drawerClearance'
import { LineageLens, type LensWalkSeed } from './LineageLens'
import {
  EMPTY_LENS_HISTORY,
  lensFocalOf,
  lensPush,
  lensBackward,
  lensForwardStep,
  lensJump,
  type LensHistory,
} from './lens/lensHistory'
import { decodeLensShare } from './lens/shareCodec'
import { useLensWalk } from '@/hooks/useLensWalk'
import { selectionMembers, selectionFocusUrn, unionWalkModels, withSelectionFocus, type LensWalkModel } from './lens/closure-adapter'
import { MAX_TRACE_SEEDS, traceSeedAddition, useCanvasTraceWalk } from '@/hooks/useCanvasTraceWalk'
import { useTraceOverlay, type TraceOverlay } from '@/hooks/useTraceOverlay'
import { lanesToRenderTrees } from '@/hooks/lib/traceViewModel'
import { useBranchCreatedDelta } from '@/hooks/useBranchCreatedDelta'
import {
  emptyTraceHistory,
  pushTraceFocal,
  updateCurrentTraceView,
  updateCurrentTraceSeeds,
  traceEntrySeeds,
  traceSeedKey,
  traceHistoryBack,
  traceHistoryForward,
  traceHistoryJump,
  currentTraceEntry,
  serializeTraceHistory,
  hydrateTraceHistory,
  type TraceHistoryStack,
  type TraceHistoryEntryRecord,
} from '@/hooks/lib/traceHistoryStack'
import { FULL_WALK_INITIAL_DEPTH } from '@/hooks/useLensWalk'
import { useResolvedNames } from '@/hooks/useResolvedNames'
import { buildTraceShareLink, decodeTraceShare } from '@/hooks/lib/traceShareCodec'
import type { TraceShareSummary } from '@/components/canvas/trace/TraceSharePopover'
import type { TraceKeepActions } from '@/components/canvas/trace/TraceKeepMenu'
import { ExportLineageDialog } from '@/components/canvas/trace/ExportLineageDialog'
import type { SavedTraceItem, SavedTracesSectionProps } from '@/components/canvas/trace/SavedTracesSection'
import {
  countTraceRows,
  traceCsvLines,
  traceExportEdges,
  traceExportFilename,
  traceExportRows,
  traceJsonParts,
  traceMembershipSpec,
  type TraceExportEdge,
  type TraceExportMeta,
  type TraceExportRow,
} from '@/hooks/lib/traceExport'
import { diffSinceSaved, findSavedTrace, savedTraceKey, type SavedTrace } from '@/hooks/lib/savedTraces'
import { useSavedTraces } from '@/hooks/useSavedTraces'
import { csvLine, downloadCsv } from '@/lib/csv'
import { triggerBrowserDownload } from '@/services/importExportApiService'

/** The native canvas trace has no per-edge drilldowns — the closure walk
 *  model is complete at leaf grain. One shared empty map keeps the trace
 *  filter's memo quiet. */
const EMPTY_DRILLDOWNS: Map<string, TraceV2Result> = new Map()
/** The native trace draws through the overlay, never through the browse
 *  hierarchy filter — so the filter is fed nothing and stays pass-through. */
const EMPTY_TRACE_NODES: ReadonlySet<string> = new Set<string>()
/** "Nothing hidden" for the edge projection while the OVERLAY draws: a
 *  trace's hidden types are its own, ephemeral set — never browse's. */
const EMPTY_TYPE_SET: ReadonlySet<string> = new Set<string>()

/** The hops a new trace opens on: the reader's default (preferences), within the hops the walk
 *  holds. */
function openingTraceDepth(): { up: number; down: number } {
  const depth = usePreferencesStore.getState().defaultTraceDepth
    ?? usePreferencesStore.getInitialState().defaultTraceDepth
  const within = (n: number) => (Number.isFinite(n) ? Math.max(0, Math.min(FULL_WALK_INITIAL_DEPTH, Math.round(n))) : 1)
  return { up: within(depth.up), down: within(depth.down) }
}

/**
 * ONE ontology lookup for the Flows panel's rows, the overlay's colour
 * and the overlay's dash, CACHED PER TYPE. Each lookup builds a fresh
 * definition and allocates an icon element, and the overlay asks for one PER
 * EDGE on every compute pass — a pass that re-runs on hover. An estate has a
 * handful of types, so one Map answers all of it. Built at module scope, so
 * the cache is created with the resolver and dropped with it: the caller
 * re-makes one exactly when the ontology it reads changes.
 */
function makeConnectionTypeResolver(
  relationshipTypes: Parameters<typeof getEdgeTypeDefinition>[1],
  containmentEdgeTypes: Parameters<typeof getEdgeTypeDefinition>[2],
  ontologyMetadata: { edgeTypeMetadata: Record<string, unknown> },
): (edgeType: string) => EdgeTypeDefinition {
  const cache = new Map<string, EdgeTypeDefinition>()
  return (edgeType: string): EdgeTypeDefinition => {
    const cached = cache.get(edgeType)
    if (cached) return cached
    const def = getEdgeTypeDefinition(
      edgeType,
      relationshipTypes,
      containmentEdgeTypes,
      ontologyMetadata ? { edgeTypeMetadata: ontologyMetadata.edgeTypeMetadata } : undefined
    )
    // getEdgeTypeDefinition FABRICATES a description when the ontology has
    // none — "Edge type: Flows To", "Data flow relationship: Flows To",
    // "Parent-child containment relationship". The panel prints its
    // description line only when it is non-empty, so hand it the schema's own
    // words or nothing at all, never a sentence nobody wrote. (The view's
    // edgeTypeMetadata carries no prose — only isContainment / isLineage /
    // direction / category — so there is nothing else to fall back to.)
    // A system type whose wording this app owns is the one exception: its
    // copy is a deliberate replacement for the ontology's engineer-speak, so
    // it outranks the schema rather than being overwritten by it.
    const description = edgeTypeCopy(edgeType)?.description
      ?? (getEdgeTypeFromSchema(edgeType, relationshipTypes)?.description || '')
    const resolved = { ...def, description }
    cache.set(edgeType, resolved)
    return resolved
  }
}

/** Fed to the edge projection while the OVERLAY is drawing: the trace's wires
 *  come from its own ledger, so the browse lineage has nothing to say and
 *  projecting it only produces noise (see the call site). */
const EMPTY_EDGES: unknown[] = []
/** No cards — a stable value, so a callback keyed on it isn't remade every render. */
const EMPTY_IDS: string[] = []
const EMPTY_AGG_EDGES: Map<string, unknown> = new Map()
const NO_HOLDER_EDGES: ReadonlyMap<string, AggregatedEdgeInfo> = new Map()
const NO_MATCHED_EDGES: readonly MatchedEdge[] = []
/** The most lines a Connections search lights while the canvas draws a
 *  budget (On Hover, Adaptive): a budget of its own, apart from the hover's
 *  and the ambient one. The overlay's measure pass costs ~9 ms a frame at
 *  3,490 lines (LineageFlowOverlay); 1,000 lit lines stay well inside one. */
const SEARCH_LINE_CAP = 1000
/** Module constant, not an inline `?? []`. `LayerColumn` is `React.memo`'d, and
 *  a fresh array literal per render defeated that memo for every EMPTY column —
 *  so the columns with nothing in them re-rendered on every canvas render. */
/** A trace's expansion fetches nothing: nothing is ever loading. */
const EMPTY_LOADING: ReadonlySet<string> = new Set<string>()
const EMPTY_LAYER_NODES: HierarchyNode[] = []
/** The right-click Narrow entries' icons, one per reach. */
const NARROW_PRESET_ICONS: Record<PresetId, ContextMenuAction['icon']> = {
  just: 'Crosshair',
  'one-level': 'ListTree',
  'two-levels': 'FolderTree',
  neighbours: 'ArrowLeftRight',
  upstream: 'ArrowUpLeft',
  downstream: 'ArrowDownRight',
}
const NO_URNS: readonly string[] = []
// The placement preview's inputs while nothing is about to change: it then runs on nothing.
const NO_NODES: LineageNode[] = []
const NO_LAYERS: ViewLayerConfig[] = []
const NO_PLACED = new Map<string, { layerId: string }>()
const NO_ASSIGNMENTS: NormalizedReferenceLayout['assignments'] = {}

/** Flag-on write policy for a NEW root entity (One Placement Contract): the layer to pin it to with
 *  an explicit entry, or undefined when none is needed — an open view whose contract already places
 *  it in the chosen column. A curated view always pins. */
function contractPin(
  spec: CompiledPlacementSpec, facts: PlacementFacts, chosenLayerId: string | null | undefined, defaultLayerId: string | undefined,
): string | undefined {
  const suggested = suggestPlacement(spec, facts, { chosenLayerId, defaultLayerId })
  return suggested.pin ? suggested.layerId ?? undefined : undefined
}
/** A Build row's facts for the contract: one builder for Apply (onRowStaged) and its preview. */
function buildRowFacts(row: Parameters<ContractRowLayer>[0], urn: string): PlacementFacts {
  return factsFromCanvasData({ type: row.typeId, label: row.name, classifications: row.tags, properties: row.properties }, urn)
}
/** Trailing edge for recording the reader's expansion into the history
 *  entry. One reveal opens a whole chain and one drill peels a level per
 *  click; without this each of those rewrites the entry (and its
 *  localStorage line) several times over for a single gesture. */
const TRACE_EXPANSION_RECORD_MS = 250
/** The longest the aggregated fetch waits for child loads to settle after
 *  the rows it is for changed. */
const AGGREGATION_SETTLE_CEILING_MS = 2000
import { useLensChildren } from '@/hooks/useLensChildren'
import { aggregateFlowRibbons } from './flowRibbons'
import type { ColumnGeometryApi } from './types'
import { useAnchorRailStore } from '@/store/anchorRail'
import type { HierarchyNode } from '@/types/hierarchy'
import { StartEditingDialog } from './StartEditingDialog'
import { AddLayerColumn } from './AddLayerColumn'
import * as layerOps from './layerMutations'
import * as assignmentOps from './assignmentMutations'
import { generateKeyBetween } from '@/utils/orderKeys'
import { normalizeReferenceLayout, deriveEntityScope, scopeForPersist, type NormalizedReferenceLayout } from '@/utils/referenceLayout'
import { LineageFlowOverlay, EXTREMITY_EDGE_GUTTER_PX } from './LineageFlowOverlay'
import { bySignificance } from './lineDensity'
import { buildNodePorts, columnEndLayer, partialLines, portTotals, unloadedColumnLines, unplacedLines } from './lineagePorts'
import { PortHoverTip } from './PortHoverTip'
import { LineageGuide } from './LineageGuide'
import { zoomScalesPercentages } from '@/lib/cssZoom'
import { GhostLineageOverlay } from './GhostLineageOverlay'
import { ContextViewHeader } from './ContextViewHeader'
import { resetAllCircuitBreakers } from '@/services/circuitBreaker'
import { deleteView, getView, updateView, updateViewLayout, viewToViewConfig } from '@/services/viewApiService'
import { useSourceChangedRefresh } from '@/hooks/useSourceChangedRefresh'
import { useFailoverRetry } from '@/hooks/useFailoverRetry'
import { StaleDataBanner } from '@/components/insights/StaleDataBanner'
import { useProjectionCatchUp, catchUpMessage } from '@/hooks/useProjectionCatchUp'
import { SearchMapPanel } from '../search/SearchMapPanel'
import {
    ViewRowSearchContext,
    ViewSearchSessionContext,
} from '../search/session/ViewSearchSessionContext'
import {
  useViewSearchSessionController,
  type ViewSearchSession,
} from '../search/session/useViewSearchSessionController'
import { questionsFromHere } from '../search/session/queryFromHere'
import { PropertyManagerDrawer } from '../property-manager/PropertyManagerDrawer'
import { PropertyOpHost } from '../property-manager/PropertyOpHost'
import { MAX_CONTAINERS, searchPreset, type TargetPreset } from '../property-manager/op/opModel'
import { useCanvasPropertyJobs } from '@/features/versioning/canvas/useCanvasPropertyJobs'
import { usePropertyJobsStore } from '@/store/propertyJobsStore'
import { OrphansDrawer } from './OrphansDrawer'
import { useDisplayRuleEngine } from '@/hooks/useDisplayRuleEngine'
import { useDisplayRuleMatchStore } from '@/store/displayRuleMatchStore'
import { memberRuleLooks, type MemberLine } from '../ruleLines'
import { useViewLibrary } from '@/hooks/useViewLibrary'
import { useLoadingNotification, useAppNotifications, useNotificationStore } from '@/components/ui/notifications'
import { Kbd } from '@/components/ui/Kbd'
import { useStagedChangesStore, type StagedChange } from '@/store/stagedChangesStore'
import { StagedChangesPanel } from './StagedChangesPanel'
import { ImportDialog } from '@/features/import-export/ImportDialog'
import { reviewImportedChanges } from '@/features/import-export/reviewImportedChanges'
import { ExportDialog } from '@/features/import-export/ExportDialog'
import type { ImportSummary } from '@/services/importExportApiService'
import { ExportViewDialog } from '@/features/view-transfer/ExportViewDialog'
import { SaveAsTemplateDialog } from '@/components/templates/SaveAsTemplateDialog'
import { useLayoutTemplatesEnabled } from '@/hooks/useLayoutTemplates'
import { fallbackNameFromUrn } from '@/components/views/ViewWizard/useWizardEntityIndex'
import { ViewEditorContext } from '@/components/layout/viewEditorContext'
import { invalidateAggregatedEdges } from '@/hooks/useAggregatedLineage'
import { releaseProviderCaches } from '@/providers/providerPool'
import { TraceBottomDock } from '../trace/TraceBottomDock'
import type { TraceSeed } from '../trace/TraceSeedsPopover'
import { TraceWalkIndicator } from './TraceWalkIndicator'

// Re-export for backward compatibility
export { defaultReferenceModelLayers } from './constants'

export interface ContextViewCanvasProps {
  className?: string
  layers?: ViewLayerConfig[]
  showLineageFlow?: boolean
}

/**
 * Containment descendants of `rootId` (via `parentMap`) that carry their OWN explicit assignment entry.
 * Assigning a parent clears these so they inherit the parent's new layer (the hard-inherit rule).
 */
function explicitDescendants(
  rootId: string,
  parentMap: Map<string, string>,
  assignments: NormalizedReferenceLayout['assignments'],
): string[] {
  const childMap = new Map<string, string[]>()
  parentMap.forEach((parent, child) => {
    const list = childMap.get(parent) ?? []
    list.push(child)
    childMap.set(parent, list)
  })
  const out: string[] = []
  const queue = [...(childMap.get(rootId) ?? [])]
  const seen = new Set<string>()
  while (queue.length > 0) {
    const id = queue.shift()!
    if (seen.has(id)) continue
    seen.add(id)
    if (assignments[id]) out.push(id)
    queue.push(...(childMap.get(id) ?? []))
  }
  return out
}

/** An entity by the name the reader sees it by, at the moment it is said. */
const shownName = (data: EntityNameFields | null | undefined, fallback: string) =>
  resolveEntityName(data, usePersonaStore.getState().mode, fallback)

/** The entity the canvas holds as `urn`, by the name the reader sees it by — now. */
const nameNow = (urn: string) => shownName(nodeIndexOf(useCanvasStore.getState().nodes).get(urn)?.data, urn)

const LAYER_PALETTE = ['#6366f1', '#8b5cf6', '#ec4899', '#f59e0b', '#10b981', '#06b6d4', '#ef4444', '#84cc16']
/** A new column's colour at `at` (in `ordered`, display order): one its neighbours don't already
 *  wear, so it reads as its own. */
function freshLayerColor(ordered: readonly ViewLayerConfig[], at: number): string {
  const neighbours = new Set([ordered[at - 1]?.color, ordered[at]?.color].filter(Boolean).map((c) => String(c).toLowerCase()))
  const start = ordered.length % LAYER_PALETTE.length
  return LAYER_PALETTE.map((_, i) => LAYER_PALETTE[(start + i) % LAYER_PALETTE.length]).find((c) => !neighbours.has(c)) ?? LAYER_PALETTE[start]
}

/** A column's name as it shows: its entity's, while it follows it (ViewLayerConfig.nameFromAnchor). */
const columnName = (layer: ViewLayerConfig) => (layer.nameFromAnchor && layer.anchorUrn ? nameNow(layer.anchorUrn) : layer.name)

/** What adding top-level entities says: "3 Domains", "5 top-level entities". */
function rootsWhat(found: { byType: ReadonlyArray<{ one: string; many: string }> }, n: number): string {
  return found.byType.length === 1
    ? `${n.toLocaleString()} ${n === 1 ? found.byType[0].one : found.byType[0].many}`
    : `${n.toLocaleString()} top-level ${n === 1 ? 'entity' : 'entities'}`
}

/** The entity a column is mapped to, when a complete load found it gone from this source — now. */
function goneAnchorOf(layer: ViewLayerConfig): string | null {
  const { hydrationStatus, nodes } = useCanvasStore.getState()
  return layer.anchorUrn && hydrationStatus === 'ready' && !nodeIndexOf(nodes).get(layer.anchorUrn) ? layer.anchorUrn : null
}

/** What a placement said besides where it went: the columns mapped to it that let go of it. */
function letGo(before: NormalizedReferenceLayout, after: NormalizedReferenceLayout): string {
  return before.layers
    .filter((l) => l.anchorUrn && !after.layers.find((a) => a.id === l.id)?.anchorUrn)
    .map((l) => ` The ${columnName(l)} column is no longer mapped to it.`)
    .join('')
}

/** The rendered-tree context used to resolve custom-order reordering. */
interface ReorderTreeContext {
  displayMap: Map<string, HierarchyNode>
  parentMap: Map<string, string>
  nodesByLayer: Map<string, HierarchyNode[]>
  nodeLayerMap: Map<string, string>
}

/**
 * The sibling set a node belongs to for custom-order reordering, in current
 * visual order, plus the layer that set lives in. A node with a containment
 * parent in the SAME layer is a child — its siblings are that parent's
 * rendered children; otherwise it is a visual root — its siblings are the
 * layer's roots. Logical wrappers are excluded (not orderable). Returns null
 * when the node resolves to no layer.
 */
function siblingContext(
  nodeId: string,
  ctx: ReorderTreeContext,
): { siblings: string[]; layerId: string } | null {
  const layerId = ctx.nodeLayerMap.get(nodeId)
  if (!layerId) return null
  const parentId = ctx.parentMap.get(nodeId)
  if (parentId && ctx.nodeLayerMap.get(parentId) === layerId) {
    const parent = ctx.displayMap.get(parentId)
    if (parent) {
      return { siblings: parent.children.filter(c => !c.isLogical).map(c => c.id), layerId }
    }
  }
  return {
    siblings: (ctx.nodesByLayer.get(layerId) ?? []).filter(n => !n.isLogical).map(n => n.id),
    layerId,
  }
}

/** The bottom-centre slot of the frame pill and the framed chrome: on top of
 *  the stack below it — the dock, the layer strip, the selection bar — never
 *  under any of them. */
const FRAME_SLOT_BOTTOM = 'calc(var(--trace-dock-height, 0px) + var(--layer-strip-height, 0px) + max(0.75rem, var(--selection-bar-height, 0px)))'
/** The slot's band: what is in it, and its 0.75rem lift off the chrome below. */
const reserveFrameSlot = (el: HTMLElement) => el.offsetHeight + 12

/** `gap-1.5` on the dock column below — the space between two stacked headers. */
const DOCK_GAP_PX = 6

/**
 * The dock's collapsed footprint: every panel's header row plus the gaps
 * between them. An opened body is a transient overlay above that band, so it
 * is not measured — but a SECOND collapsed panel is, or the stack's own header
 * sits over the bottom row of every column.
 */
const measureLegendHeader = (el: HTMLElement): number => {
  const headers = [...el.querySelectorAll<HTMLElement>('[data-dock-header]')]
  if (headers.length === 0) return 0
  return headers.reduce((sum, h) => sum + h.offsetHeight, 0) + (headers.length - 1) * DOCK_GAP_PX
}

/**
 * A node's painted ROW, by id. A folded layer carries an anchor with the
 * same `layer-node-<id>` for every row that has a line into it (LayerColumn's
 * fold anchors) — a point on a spine, which nobody can see or click — so an
 * anchor is not a located row.
 */
function paintedRow(nodeId: string): HTMLElement | null {
  const el = document.getElementById(`layer-node-${nodeId}`)
  return el && !el.hasAttribute('data-fold-anchor') ? el : null
}


/** Give the right rail to a panel of the canvas's own (a layer's settings) in
 *  place of the drawers there — once an unsaved edit in
 *  one of them is settled, as any move of the drawer waits for. */
function takeRail(open: () => void) {
  useCanvasStore.getState().requestDrawerMove(() => {
    useCanvasStore.getState().closeNodeDrawer()
    open()
  })
}

/** Take a link's one-time parameter out of the address, so a refresh or a copied URL stays clean. */
function dropViewParam(name: string) {
  const params = new URLSearchParams(window.location.search)
  if (!params.has(name)) return
  params.delete(name)
  const qs = params.toString()
  window.history.replaceState(null, '', `${window.location.pathname}${qs ? `?${qs}` : ''}${window.location.hash}`)
}

/**
 * A `?search=` link's query, handed on once the search schema has validated it — or null, when
 * it is not JSON, not a query, or there is no schema to check it against. Rendered only while
 * there is such a link, so a view opened without one asks for no schema.
 */
function SearchLinkOpener({ json, onOpen }: { json: string | null; onOpen: (predicate: Predicate | null) => void }) {
  const { schema, isReady, error, versionMismatch } = useSearchSchema()
  const done = useRef(false)
  useEffect(() => {
    if (done.current) return
    if (json === null || error || versionMismatch) {
      done.current = true
      onOpen(null)
      return
    }
    if (!isReady) return
    done.current = true
    try {
      onOpen(decodePredicate(json, schema))
    } catch {
      onOpen(null)
    }
  }, [json, schema, isReady, error, versionMismatch, onOpen])
  return null
}

export function ContextViewCanvas({
  className,
  layers = defaultReferenceModelLayers,
  showLineageFlow: initialShowLineageFlow = true
}: ContextViewCanvasProps) {
  const nodes = useCanvasStore((s) => s.nodes)
  const edges = useCanvasStore((s) => s.edges)
  const addNodes = useCanvasStore((s) => s.addNodes)
  const addEdges = useCanvasStore((s) => s.addEdges)
  const setVisibleEdges = useCanvasStore((s) => s.setVisibleEdges)
  const removeStoreEdges = useCanvasStore((s) => s.removeEdges)
  const removeStoreNodes = useCanvasStore((s) => s.removeNodes)
  const selectNode = useCanvasStore((s) => s.selectNode)
  const setSelection = useCanvasStore((s) => s.setSelection)
  // Until the reader chooses, the dock follows the view: the Business view
  // starts it minimized, so the columns have the room.
  const personaMode = usePersonaMode()
  const canvasDockMinimized = usePreferencesStore((s) => s.canvasDockMinimized) ?? personaMode === 'business'
  const setCanvasDockMinimized = usePreferencesStore((s) => s.setCanvasDockMinimized)
  const multiSelectArmed = useCanvasStore((s) => s.multiSelectArmed)
  const setMultiSelectArmed = useCanvasStore((s) => s.setMultiSelectArmed)
  const selectedNodeIds = useCanvasStore((s) => s.selectedNodeIds)
  const selectedNodeId = selectedNodeIds[0] ?? null
  // Set form for the columns, which ask "is this row selected?" per row.
  const selectedNodeIdSet = useMemo(() => new Set(selectedNodeIds), [selectedNodeIds])
  const drawerNodeId = useCanvasStore((s) => s.drawerNodeId)
  // The entity drawer is open on one entity, or on several compared as one.
  const drawerNodeIds = useCanvasStore((s) => s.drawerNodeIds)
  const entityDrawerOpen = !!drawerNodeId || !!drawerNodeIds
  const drawerEdge = useCanvasStore((s) => s.drawerEdge)
  const closeNodeDrawer = useCanvasStore((s) => s.closeNodeDrawer)
  const edgeFetchFailures = useCanvasStore((s) => s.edgeFetchFailures)
  const edgesTruncated = useCanvasStore((s) => s.edgesTruncated)
  const schema = useSchemaStore((s) => s.schema)
  const activeView = useSchemaStore((s) => s.getActiveView())
  // Flows panel: which flow types this user has hidden, per
  // view. Kept in localStorage keyed by view id, never in the view itself.
  const connectionsViewId = activeView?.id ?? ''
  const connectionVisibility = useConnectionVisibility(connectionsViewId)
  const provider = useGraphProvider()
  const containmentEdgeTypes = useViewContainmentEdgeTypes()
  const lineageEdgeTypes = useViewLineageEdgeTypes()
  const isContainmentEdge = useViewIsContainmentEdge()
  const edgeTypeMetadata = useEdgeTypeMetadataMap()

  // Lineage rendering preferences — drive the Stubs/Auto/Raw mode and the
  // auto-mode size cutover. Read with separate selectors so unrelated
  // preference changes don't re-render.
  const lineageRenderMode = usePreferencesStore((s) => s.lineageRenderMode)
  const setLineageRenderMode = usePreferencesStore((s) => s.setLineageRenderMode)
  const autoStubThreshold = usePreferencesStore((s) => s.autoStubThreshold)

  // Canvas display settings — driven by the header's DisplaySettingsPopover.
  // `?? default` guards users whose persisted preferences predate these
  // fields: zustand's shallow-merge hydration can surface them as
  // undefined for that cohort until the next setter fires.
  const canvasZoom = usePreferencesStore((s) => s.canvasZoom) ?? 1
  const setCanvasZoom = usePreferencesStore((s) => s.setCanvasZoom)
  // Missing-link alerts are optional: Views are subsets of a Data Source,
  // so links to out-of-view entities can be expected rather than a problem.
  const showMissingConnectionIndicators = usePreferencesStore((s) => s.showMissingConnectionIndicators) ?? true
  const showFlowRibbons = usePreferencesStore((s) => s.showFlowRibbons) ?? false
  // Which lineage lines move, and whether cards are frosted — Display ›
  // Lineage › Appearance. Calm mode (MotionConfig 'always') and the system's
  // reduce-motion setting both read as "reduce" here, and then no line moves.
  const lineageMotionPref = usePreferencesStore((s) => s.lineageMotion) ?? 'focus'
  const reduceMotion = useReducedMotionConfig() ?? false
  const lineageMotion = reduceMotion ? 'off' : lineageMotionPref
  const frostedCards = usePreferencesStore((s) => s.frostedCards) ?? false
  const canvasDensity = usePreferencesStore((s) => s.canvasDensity) ?? 'spacious'
  const setCanvasDensity = usePreferencesStore((s) => s.setCanvasDensity)
  const showCanvasTypeBadge = usePreferencesStore((s) => s.showCanvasTypeBadge) ?? true
  const toggleCanvasTypeBadge = usePreferencesStore((s) => s.toggleCanvasTypeBadge)
  const subtleCanvasTreeLines = usePreferencesStore((s) => s.subtleCanvasTreeLines) ?? false
  const toggleSubtleCanvasTreeLines = usePreferencesStore((s) => s.toggleSubtleCanvasTreeLines)
  const resetCanvasDisplaySettings = usePreferencesStore((s) => s.resetCanvasDisplaySettings)

  // URN resolver for trace
  const urnResolver = useCallback((nodeId: string) => {
    const node = nodes.find(n => n.id === nodeId)
    return (node?.data?.urn as string) || nodeId
  }, [nodes])

  // Unified Trace System - replaces local trace state
  const trace = useUnifiedTrace({
    provider,
    urnResolver,
    onTraceComplete: async (result) => {
      console.log('[ReferenceModelCanvas] Trace complete:', result.traceNodes.size, 'nodes')

      // Auto-enable lineage flow so edges are visible
      setShowLineageFlow(true)

      // Merge trace result into the canvas store using a spine-based strategy
      // (see frontend/src/hooks/lib/traceMergeSpine.ts).
      //
      // Why not "all" or "nothing":
      //   - Blanket-merging every node the backend returned re-parents existing
      //     canvas nodes under alien ancestors (e.g. Snowflake stealing
      //     REPORTING) via useLayerAssignment's "children inherit parent's
      //     layer" HARD RULE — destroys legitimate placements.
      //   - Blanket-dropping every ancestor (the previous approach) leaves new
      //     lineage participants floating with no path to a layer root, so
      //     useLayerAssignment marks them unassigned and useEdgeProjection
      //     silently drops their edges (the "trace returns nodes but UI shows
      //     no lineage" bug).
      //
      // The spine helper returns the minimum ancestor chain needed to route
      // each new participant up to a node the canvas already places. We merge
      // participants + spine and let useLayerAssignment's natural priority
      // chain (explicit → instance → view config → rules → inheritance)
      // decide where each node lands. Participants whose chain never reaches
      // a known anchor AND whose entity type/rules don't claim them in this
      // view fall out of `nodesByLayer` and don't render — the same outcome
      // as browse mode. We intentionally drop the previous "stamp the focus
      // layer as a fallback" behaviour: it pulled in entities (e.g. a
      // `Web Analytics` layer node that has no view assignment) and parked
      // them in the focus's column, falsely implying they belonged to that
      // layer. Losing the lineage involving truly unassigned nodes is the
      // correct trade-off — the user can place those nodes in a layer to
      // surface them.
      if (result.lineageResult) {
        const lr = result.lineageResult

        const participantUrns = new Set<string>()
        result.traceNodes.forEach(u => participantUrns.add(u))
        lr.upstreamUrns.forEach(u => participantUrns.add(u))
        lr.downstreamUrns.forEach(u => participantUrns.add(u))

        const knownAssignedUrns = new Set<string>(displayMap.keys())
        const { spineUrns } = computeTraceMergeSpine({
          participantUrns,
          containmentEdges: result.containmentEdges ?? [],
          knownAssignedUrns,
        })

        const shouldMergeNode = (urn: string): boolean =>
          (participantUrns.has(urn) || spineUrns.has(urn)) && !knownAssignedUrns.has(urn)

        // Only trace nodes that arrived with real, renderable data may
        // become canvas nodes. A spine ancestor (e.g. a Container whose
        // child Table was the only thing assigned) that the backend
        // returned without node data must NOT get a containment edge —
        // a dangling edge to it renders as a blank/phantom box.
        const hydratedTraceUrns = new Set<string>(
          lr.nodes
            .filter(gn => gn.urn && (gn.displayName ?? '').trim().length > 0)
            .map(gn => gn.urn)
        )

        const newCanvasNodes = lr.nodes
          .filter(gn => shouldMergeNode(gn.urn) && hydratedTraceUrns.has(gn.urn))
          .map(gn => {
            const metadata: Record<string, unknown> = {
              ...gn.properties,
              childCount: gn.childCount,
              sourceSystem: gn.sourceSystem,
            }
            return {
              id: gn.urn,
              type: 'default' as const,
              position: { x: 0, y: 0 },
              data: {
                label: gn.displayName,
                urn: gn.urn,
                type: gn.entityType,
                classifications: gn.tags ?? [],
                metadata,
              },
            }
          })
        if (newCanvasNodes.length > 0) {
          addNodes(newCanvasNodes as any[])
        }

        // Lineage edges: both endpoints must be either newly-merged or
        // already on the canvas. Drops only the rare edge whose endpoint
        // is an ancestor the spine excluded — those dangle.
        const isResolvableEndpoint = (urn: string): boolean =>
          (shouldMergeNode(urn) && hydratedTraceUrns.has(urn)) || knownAssignedUrns.has(urn)
        const newCanvasEdges = lr.edges
          .filter(ge => isResolvableEndpoint(ge.sourceUrn) && isResolvableEndpoint(ge.targetUrn))
          .map(ge => ({
            id: ge.id,
            source: ge.sourceUrn,
            target: ge.targetUrn,
            data: {
              edgeType: ge.edgeType,
              relationship: ge.edgeType,
              confidence: ge.confidence,
            },
          }))
        if (newCanvasEdges.length > 0) {
          addEdges(newCanvasEdges as any[])
          trace.recordAddedEdgeIds(newCanvasEdges.map(e => e.id))
        }

        // Containment edges: only when the TARGET (child) is a newly-merged
        // node. Never add an edge whose target is already on the canvas —
        // that would re-parent an existing node under an alien ancestor and
        // collapse its layer assignment via the HARD RULE.
        const newContainmentEdges = (result.containmentEdges ?? [])
          .filter(ge => shouldMergeNode(ge.targetUrn) && isResolvableEndpoint(ge.sourceUrn))
          .map(ge => ({
            id: ge.id,
            source: ge.sourceUrn,
            target: ge.targetUrn,
            data: {
              edgeType: ge.edgeType,
              relationship: ge.edgeType,
              confidence: ge.confidence,
            },
          }))
        if (newContainmentEdges.length > 0) {
          addEdges(newContainmentEdges as any[])
          trace.recordAddedEdgeIds(newContainmentEdges.map(e => e.id))
        }

        // Auto-expand only the focus's containment chain. Expanding every
        // participant's container would unfold the entire layered canvas for
        // a hub focus (a Campaigns object with 216 downstream participants
        // would expand 17 entity types × 4 layers worth of containers,
        // rendering tens of thousands of edges on initial trace). Leaving
        // other participants rolled up means the user sees AGGREGATED
        // edges between containers; expanding a container drills via
        // autoDrillOnExpand to reveal its lineage participants on demand.
        const nodesToExpand = new Set(expandedNodes)
        const allCurrentEdges = [...edges, ...newCanvasEdges, ...newContainmentEdges]
        const traceParentMap = new Map<string, string>()
        allCurrentEdges.forEach(e => {
          if (isContainmentEdge(normalizeEdgeType(e))) {
            traceParentMap.set(e.target ?? (e as any).targetUrn, e.source ?? (e as any).sourceUrn)
          }
        })

        if (result.focusId) {
          let curr = traceParentMap.get(result.focusId)
          while (curr) {
            if (nodesToExpand.has(curr)) break  // already on the walk
            nodesToExpand.add(curr)
            curr = traceParentMap.get(curr)
          }
        }

        setExpandedNodes(nodesToExpand)
      }
    }
  })

  // Forward-declared ref to the smart-level trace handler — defined further
  // down where granularityOptions is in scope. Used by hooks that fire
  // before that declaration (useCanvasInteractions options) so the
  // closure dereferences lazily.
  const startTraceRef = useRef<(nodeId: string | readonly string[]) => void>(() => {})
  const toggleTraceRef = useRef<(nodeId: string) => void>(() => {})

  // Exit-trace cleanup. Purges the edges the trace merged into the canvas
  // store so the ambient edge mesh doesn't permanently inherit them.
  const exitTrace = useCallback(() => {
    if (!trace.isTracing) return false
    const idsToRemove = Array.from(trace.addedEdgeIds)
    trace.clearTrace()
    if (idsToRemove.length > 0) removeStoreEdges(idsToRemove)
    trace.resetAddedEdgeIds()
    setExpandedNodes(new Set())
    // Clear breakers on exit-trace so a trace 504 that opened the 'trace'
    // breaker can't linger and block a re-trace. Browse breakers are now
    // isolated per endpoint class, so this is belt-and-suspenders; it also
    // resets any half-open flap. (Scope-less: the per-scope vars are
    // declared later in render order — a deliberate rare user action can
    // safely reset all scopes' breakers, which re-open on the next failure.)
    resetAllCircuitBreakers()
    return true
  }, [trace, removeStoreEdges])

  // UX-first Canvas Interactions (context menu, inline edit, quick create, command palette)
  // Forward ref so the keyboard 'C' handler (wired into useCanvasInteractions
  // before useEdgeConnect exists) can arm connect-mode on the selected node.
  const edgeConnectRef = useRef<{
    armConnect: (id: string, at?: { x: number; y: number }) => void
    toggleTool: () => void
  } | null>(null)

  // Forward ref to the TRACE OVERLAY (declared far below, after the layer
  // assignment it reads). Every interaction that would write the canvas —
  // expand, reveal, edit, reorder, connect — consults it: while a trace is
  // on, the canvas is a read-only projection of the walk model.
  const overlayRef = useRef<TraceOverlay | null>(null)
  /** A trace SESSION is open — true from the instant Trace is pressed, which
   *  is earlier than `overlay.active` (that waits for a model holding the
   *  focus, so the canvas can keep showing browse while the walk runs). */
  const traceSessionRef = useRef(false)

  /**
   * THE WRITE LOCK. A trace refuses canvas writes for its WHOLE life, not
   * just while the overlay is drawing. The walk in between is precisely when
   * a stray expand, reveal, search or edit would land in the store — the
   * reader is still looking at browse, so the affordances still look live —
   * and exiting the trace would then restore a canvas that never existed.
   *
   * Deliberately WIDER than `overlay.active`: that one answers "is a trace
   * on screen right now" and drives RENDERING; this one answers "may the
   * canvas be written" and drives every guard.
   */
  const traceWriteLocked = useCallback(
    () => traceSessionRef.current || overlayRef.current?.active === true,
    [],
  )
  /** Same predicate, reachable from the handlers wired ABOVE it (the keyboard
   *  config among them). Set once and never reassigned — `traceWriteLocked`
   *  has empty deps, so it is stable for the component's life. */
  const traceWriteLockedRef = useRef(traceWriteLocked)

  // Forward refs to values declared far below in render order: the hydration
  // cancellers (so `beginTrace` can drop in-flight child pages) and the live
  // on-screen node map (so the edge drill resolves against what is drawn).
  const childLoadRef = useRef<{ cancel: (id: string) => void; loadingNodes: ReadonlySet<string> } | null>(null)
  const renderMapRef = useRef<Map<string, HierarchyNode>>(new Map())
  // Every node drawn as a row of its own (`drawnRows`, below). A reveal asks
  // this, not renderMap, which also holds the nodes folded inside closed rows.
  const drawnRowsRef = useRef<ReadonlySet<string>>(new Set())
  const isDrawnRow = useCallback((id: string) => drawnRowsRef.current.has(id), [])

  // Forward-ref for the duplicate-subtree layer wiring. onNodesCopied /
  // onNodeDuplicated fire from useDuplicateSubtree / useCanvasInteractions,
  // both wired BEFORE nodeLayerMap / sortedLayers / assignEntityToLayer /
  // parentMap exist in render order (mirrors startTraceRef). Keep a ref whose
  // .current is refreshed once those are computed (below) and read it lazily
  // inside the callbacks so they always see live layer state.
  const duplicateWiringRef = useRef<{
    nodeLayerMap: Map<string, string>
    sortedLayers: ViewLayerConfig[]
    assignEntityToLayer: (entityId: string, layerId: string) => { success: boolean }
    parentMap: Map<string, string>
    promotedAnchors: ReadonlyMap<string, string>
    setExpandedNodes: React.Dispatch<React.SetStateAction<Set<string>>>
    currentLayout: () => NormalizedReferenceLayout
    persistReferenceLayout: (next: NormalizedReferenceLayout) => void
  } | null>(null)

  // Duplicate a node's whole subtree as freshly-staged copies. onNodesCopied
  // places a copy in a column only where its original sits apart from its
  // parent (copyPlacements): a top-level original, or one split out into
  // another column. Every other copy follows its copied parent by containment,
  // as the create flow's children do (onEntityStaged): a placed child loaded
  // flat as a top-level row of its column on the reload after Save. Writes
  // BOTH the canonical view-config entry (keyed by the copy's temp urn,
  // remapped to its real urn on save — same as a create) and the optimistic
  // session assignment.
  // Duplicate… — the dialog's entity (null when closed).
  const [duplicateFor, setDuplicateFor] = useState<string | null>(null)
  // After a copy is staged (⌘D or Duplicate…): reveal it beside the original —
  // expand the original's parent (shows the new sibling) and the copy (shows its
  // just-staged children) — and say what was made, with Undo. Undo discards the
  // root create, which cascades to everything staged under and onto it.
  const revealCopy = (originalId: string, rootCopyUrn: string, summary?: string) => {
    const wiring = duplicateWiringRef.current
    if (wiring) {
      const parentId = wiring.parentMap.get(originalId)
      wiring.setExpandedNodes((prev) => {
        const next = new Set(prev)
        if (parentId) next.add(parentId)
        next.add(rootCopyUrn)
        return next
      })
    }
    const original = useCanvasStore.getState().nodes.find((x) => x.id === originalId)
    const name = (original?.data?.label as string) || originalId
    useNotificationStore.getState().add({
      type: 'success',
      message: summary ? `Duplicated “${name}” — ${summary}.` : `Duplicated “${name}” with everything inside it.`,
      action: {
        label: 'Undo',
        onClick: () => {
          const staged = useStagedChangesStore.getState()
          const change = staged.getChangesForTarget(rootCopyUrn).find((c) => c.type === 'create_entity')
          if (change) staged.discard(change.id)
        },
      },
      durationMs: 8000,
    })
  }

  const { duplicateSubtree, prepareDuplicate, commitDuplicate } = useDuplicateSubtree({
    // The copies that need a column of their own, placed in one layout write.
    onNodesCopied: (copies) => {
      const wiring = duplicateWiringRef.current
      if (!wiring) return
      const byLayer = copyPlacements(copies, wiring.nodeLayerMap, wiring.parentMap, wiring.promotedAnchors, wiring.sortedLayers[0]?.id)
      if (byLayer.size === 0) return
      let layout = wiring.currentLayout()
      for (const [layer, urns] of byLayer) {
        for (const urn of urns) wiring.assignEntityToLayer(urn, layer)
        layout = assignmentOps.assignEntities(layout, urns, layer)
      }
      wiring.persistReferenceLayout(layout)
    },
  })

  // What ⌘A and "Select everything" select: every entity the layers show, as
  // their filters leave them — not every node the store holds (a loaded
  // container's insides in a view that places them nowhere, say). Filled in
  // once the layers exist, below.
  const selectableEverythingRef = useRef<() => readonly string[]>(() => useCanvasStore.getState().nodes.map((n) => n.id))
  // N: adds where the selection's layer would (see openCreation, below).
  const createFromKeyRef = useRef<() => void>(() => useHierarchyBuilderStore.getState().open())
  const interactions = useCanvasInteractions({
    onCreate: () => createFromKeyRef.current(),
    selectableIds: () => selectableEverythingRef.current(),
    onTraceNode: (nodeId) => startTraceRef.current(nodeId),
    // A new entity is one to fill in: its details open, whatever a click does.
    onNodeCreated: (nodeId) => { selectNode(nodeId); useCanvasStore.getState().openNodeDrawer(nodeId) },
    duplicateSubtree,
    // Reveal the copy and offer Undo. Mirrors GraphCanvas's onNodeDuplicated,
    // using this file's parentMap / setExpandedNodes (via the forward-ref).
    onNodeDuplicated: (originalId, rootCopyUrn) => revealCopy(originalId, rootCopyUrn),
    onDuplicateWithOptions: (nodeId) => {
      // A copy is staged straight into the draft — never while a trace holds the canvas.
      if (traceWriteLockedRef.current()) return
      setDuplicateFor(nodeId)
    },
    onConnectMode: (nodeId) => {
      // Draft-gated on the SCOPED isDraft: on Published (or a draft open on a different data
      // source) the connect shortcut is inert — managers enter edit via the header's Edit button.
      if (!isDraft) return
      // …and trace-gated, because arming leads to the picker, which stages a
      // create_edge straight into the canvas store. The 'C' key reaches this
      // with no affordance to withdraw, so the refusal has to live here.
      if (traceWriteLockedRef.current()) return
      edgeConnectRef.current?.armConnect(nodeId)
    },
    onConnectTool: () => {
      // Same gates as arming: a draft, and never while a trace holds the canvas.
      if (!isDraft) return
      if (traceWriteLockedRef.current()) return
      edgeConnectRef.current?.toggleTool()
    },
    layers: layers,
    onMoveToLayer: (_nodeId, _layerId) => {
      // Implementation handled by the existing moveToLayer function
    },
    onCloseEdgePanel: () => {
      // The Explorer is only on screen when neither drawer is.
      if (isEdgePanelOpen && !entityDrawerOpen && !drawerEdge) { closeEdgePanel(); return true }
      return false
    },
    onCloseEntityDrawer: () => {
      // Held while a save or a publish from it runs.
      if (isStagedPanelOpen) { if (useStagedChangesStore.getState().applyStatus !== 'applying') closeStagedChangesPanel(); return true }
      if (entityDrawerOpen || drawerEdge) {
        // One move: with unsaved edits in the drawer, neither happens until the reader decides.
        useCanvasStore.getState().requestDrawerMove(() => { closeNodeDrawer(); clearSelection() })
        return true
      }
      return false
    },
    // ESC exits an active trace before any other panel close — gives the
    // user a single, predictable escape from a busy trace view.
    onExitTrace: exitTrace,
    // …and, with nothing else open, puts away a search still shaping the
    // canvas. Not while its panel is open: that is something else open.
    onClearSearch: () => {
      const session = searchRef.current
      if (!session || session.panelOpen || useSearchStore.getState().matchUrnSet.size === 0) return false
      session.clearQuery()
      return true
    },
  })

  // Edge authoring: drag-handle + connect-mode → ontology-filtered picker →
  // stage a RAW create_edge. Only offered in draft (authoring) mode.
  // A card that is part of a multi-selection drags the whole selection, and
  // one card dropped on a selected card links into the whole selection —
  // both open the bulk card at the drop (BulkLinkCard).
  // Click-to-connect (no hold needed) arms the same machine: the toolbar's
  // Connect tool, a click on a row's handle, 'C', or "Connect To…".
  const edgeConnect = useEdgeConnect({
    onConnect: (sourceUrn, targetUrn, edgeType, how) => {
      const stagedEdgeId = interactions.stageEdgeCreate(sourceUrn, targetUrn, edgeType)
      // Made without asking (the only relationship that fits): say which, with a way back.
      if (!stagedEdgeId || !how?.auto) return
      const labelOf = (id: string) => {
        const n = useCanvasStore.getState().nodes.find((x) => x.id === id || (x.data?.urn as string) === id)
        return (n?.data?.label as string) || id
      }
      useNotificationStore.getState().add({
        type: 'success',
        message: `Linked ${labelOf(sourceUrn)} → ${labelOf(targetUrn)} · ${relationshipLabel(edgeType)}`,
        action: {
          label: 'Undo',
          onClick: () => {
            const staged = useStagedChangesStore.getState()
            const change = staged.getChangesForTarget(stagedEdgeId)[0]
            if (change) staged.discard(change.id)
          },
        },
        durationMs: 8000,
      })
    },
    groupOf: (id) => {
      const sel = useCanvasStore.getState().selectedNodeIds.filter(isSelectableNode)
      return sel.length > 1 && sel.includes(id) ? sel : null
    },
    onBulkDrop: ({ direction, picked, at }) =>
      useBulkLinkStore.getState().openCard({ direction, picked, anchor: at }),
    // Exactly one relationship fits → link at once. The same reading the picker
    // makes (its schema, minus relationships these two already share), so
    // "linked without asking" is only ever what the picker would have offered alone.
    singleTypeFor: (sourceUrn, targetUrn) => {
      const schemaNow = useSchemaStore.getState().schema
      const { nodes: storeNodes, edges: storeEdges } = useCanvasStore.getState()
      const typeOf = (id: string) => {
        const n = storeNodes.find((x) => x.id === id || (x.data?.urn as string) === id)
        return (n?.data?.type as string) || null
      }
      const already = connectedEdgeTypes(storeEdges, sourceUrn, targetUrn)
      const fits = deriveConnectableEdges(
        typeOf(sourceUrn), typeOf(targetUrn),
        schemaNow?.relationshipTypes ?? [], schemaNow?.containmentEdgeTypes ?? [], schemaNow?.entityTypes ?? [],
      ).filter((o) => o.allowed && !already.has(o.edgeType.toUpperCase()))
      return fits.length === 1 ? fits[0].edgeType : null
    },
    // Several targets picked with ⌘/Ctrl-click: they become the selection, and
    // the bulk card links the source into each — judged pair by pair.
    onMultiTarget: ({ sourceId, targets, at }) => {
      useCanvasStore.getState().setSelection(targets)
      useBulkLinkStore.getState().openCard({ direction: 'feeds-selection', picked: [sourceId], anchor: at })
    },
  })
  edgeConnectRef.current = edgeConnect

  // Aggregated lineage for progressive edge disclosure
  const {
    aggregatedEdges,
    fetchAggregated,
    clearCache: clearAggregationCache,
    isLoading: isLoadingAggregatedEdges,
    granularity: lineageGranularity,
    setGranularity: setLineageGranularity,
    truncated: aggregationTruncated,
    staleReason: aggregationStaleReason,
    degradedDetail: aggregationDegradedDetail,
    error: aggregationError,
    loadMoreDetail: loadMoreAggregatedDetail,
    purgeEdgesIncidentToUrns: purgeAggregatedEdgesIncidentToUrns,
    retryAggregated,
  } = useAggregatedLineage({ granularity: null })
  // Beside the rows' own roll-ups: theirs with the rows the view holds but
  // has not loaded (see the aggregated fetch below).
  const { holderEdges, fetchHolders } = useHolderRollups(lineageGranularity)
  // And a selected collapsed container's, all of them (see the selection
  // effects below).
  const { containerEdges, containerPartial, containerRead, fetchContainerRollups } = useContainerRollups(lineageGranularity)
  // Cache-epoch: part of the fetch-dedupe key so invalidations refetch even
  // when the visible container set (and so the URN key) hasn't changed. Scoped
  // to this canvas's provider, so an invalidation aimed at one graph (a node
  // holding it failing over) does not refetch every other mounted canvas's
  // aggregated edges — the app's most expensive endpoint, and a POST, so no
  // client cache absorbs the repeat.
  const aggregatedCacheVersion = useAggregatedEdgesCacheVersion(provider?.scopeKey)

  // Instance-level assignments from store (user drag-and-drop)
  const instanceAssignments = useInstanceAssignments()
  const effectiveAssignments = useReferenceModelStore(s => s.effectiveAssignments)
  const computeAssignments = useReferenceModelStore(s => s.computeAssignments)
  const assignmentStatus = useReferenceModelStore(s => s.assignmentStatus)
  const resetAssignmentStatus = useReferenceModelStore(s => s.resetAssignmentStatus)
  const setLayers = useReferenceModelStore(s => s.setLayers)
  const storeLayers = useReferenceModelStore(s => s.layers)
  const assignEntityToLayer = useReferenceModelStore(s => s.assignEntityToLayer)
  const remapEntityIds = useReferenceModelStore(s => s.remapEntityIds)
  const activeWorkspaceId = useWorkspacesStore(s => s.activeWorkspaceId)

  // View/Edit mode gates — Published is strictly read-only for everyone;
  // "edit mode" IS having a draft open (no separate flag). `isDraft` is
  // scoped to the active view's data source (unlike the unscoped store
  // `isDraftMode()`) so the header never claims Edit for a draft that
  // belongs to a different data source.
  const dataSourceId = activeView?.dataSourceId ?? null
  // The canvas-versioning scope is the VIEW's own workspace — the same source
  // CanvasVersioningBar / branchStore.setResolved use. The global workspaces-store
  // selection can lag or diverge (deep links, workspace switching), and when it does
  // the strict scope guard in useEffectiveBranchId returned null → isDraft false →
  // the whole Edit cluster went invisible. See canvasScopeWorkspaceId.
  const scopeWsId = canvasScopeWorkspaceId(activeView?.workspaceId, activeWorkspaceId)
  // Branch-per-view: also scope by the active view's id, so `isDraft` never reflects a
  // draft belonging to a DIFFERENT view on the same data source (branchStore is a single
  // global store — without this, a view switch could keep reading the prior view's gate).
  const effectiveBranchId = useCanvasBranchId(activeView)
  const isDraft = !!effectiveBranchId
  // editModeEnabled IS that separate flag: an independent admin switch that also 403s every
  // graph mutation route server-side (nodes/create, edges, /changes — graph.py's require_edit_mode),
  // so node/edge mutation affordances need isDraft AND this, even though layer/view-config actions
  // (which never touch those routes) still only need isDraft.
  const editModeEnabled = useFeature('editModeEnabled')
  const versioningEnabled = useFeature('versioningEnabled')
  // One Placement Contract (Admin → Features, experimental). On: every placement surface on this
  // canvas reads ONE spec compiled from the rendered layers (placementSpec below), and the backend
  // compute is never asked. Read up here: the compute and auto-scroll effects run before that spec.
  const placementContractOn = useFeature('placementContractEnabled')
  // Reconstruct committed-draft deletions as read-only rose "ghost" nodes (from the draft-vs-main
  // diff) so a deletion stays visible in red until merged — surviving refresh. Draft-only.
  useDeletionGhosts(isDraft)
  const canManage = usePermission('workspace:datasource:manage', scopeWsId ?? undefined)
  const graphId = useGraphId()
  // And the draft must be the caller's to write: someone else's, or one made private under them,
  // opens read-only rather than taking edits its save would refuse.
  const { canWrite: draftWritable } = useActiveDraftAccess(
    scopeWsId ?? undefined, graphId, activeView?.id ?? null, effectiveBranchId)
  const canEditGraph = isDraft && editModeEnabled && draftWritable
  // Capability context: readOnly means the data plane rejects every write
  // for this caller (shared/enterprise view opened without membership).
  const viewExecCtx = useViewExecutionContext()
  const readOnly = viewExecCtx?.readOnly ?? false
  // A past revision is read-only too, but keeps the versioning bar: it is the way back.
  const atRevision = (viewExecCtx?.asOfSeq ?? null) != null
  const canEnterEdit = !!graphId && !readOnly && !atRevision
  // The branch switcher moved down here out of CanvasVersioningBar, into the slot
  // the duplicated title block used to occupy. It must appear on exactly the terms
  // the bar did — CanvasRouter mounts that bar only when versioning is on, the view
  // has a workspace, and the session can write — or the control would surface on a
  // canvas that previously had no versioning chrome at all.
  const branchWorkspaceId = versioningEnabled && !readOnly ? scopeWsId : null
  // Blank (hand-built) models drive the guided empty state + first-steps
  // companion; react-query dedupes this against CanvasVersioningBar's resolve.
  // Threading the view id keeps every resolve consumer on ONE cache entry per
  // scope AND carries the capability context for non-members.
  const resolveQ = useResolveGraph(scopeWsId ?? undefined, dataSourceId, activeView?.id ?? null)
  const exportDataSourceName = useWorkspacesStore(s => s.workspaces
    .find(w => w.id === scopeWsId)?.dataSources?.find(d => d.id === dataSourceId)?.label)
  // Who a data change made here reaches: the other views on this data source — those the reader can
  // see (the count says no more than it knows), following once the draft is published.
  const viewCounts = useWorkspaceViewCounts().counts
  const sourceViews = dataSourceId ? viewCounts.byDataSource?.[dataSourceId] ?? 0 : 0
  const dataReach: DataReach = {
    otherViews: Math.max(0, sourceViews - 1),
    source: exportDataSourceName,
    sourceId: dataSourceId ?? undefined,
    inDraft: isDraft,
  }
  const isBlankModel = resolveQ.data?.kind === 'blank'
  const mainHeadSeq = resolveQ.data?.mainHeadCommitSeq ?? 0

  // View-level rights for the title menu — deliberately independent of the
  // canvas Edit cluster (view metadata is not graph data). The server's
  // access envelope is authoritative when present (it is computed by the
  // same evaluator that enforces every request); the claim-derived legacy
  // inputs below only cover responses that predate it.
  const currentUserId = useAuthStore(s => s.user?.id) ?? null
  const isViewCreator = !!activeView?.createdBy && activeView.createdBy === currentUserId
  const canEditPerm = usePermission('workspace:view:edit', scopeWsId ?? undefined)
  const canAdminPerm = usePermission('workspace:admin', scopeWsId ?? undefined)
  const canPublishPerm = usePermission('workspace:view:publish', scopeWsId ?? undefined)
  const viewCaps = deriveViewCapabilities(viewExecCtx?.access ?? null, {
    isCreator: isViewCreator,
    canEditPerm,
    canAdminPerm,
    canPublishPerm,
  })
  // Who may change this view's layout — the server's own check (PUT /views/{id}/layout:
  // can_edit_view, plus write access to the draft it lands on). A layout gesture is offered only
  // when this holds, so nothing is changed on screen that its save would drop.
  const layoutWritable = viewCaps.canEdit && !viewCaps.readOnlyData && (!isDraft || draftWritable)
  const layoutDraft = isDraft && layoutWritable
  // In a draft this person can't change the layout in, the column menu and settings say why.
  const layoutLockedReason = isDraft && !layoutWritable
    ? (draftWritable ? 'Only editors of this view can change its columns.' : VIEW_ONLY_DRAFT)
    : undefined
  // The Import / Export menu's "This view": moving the view itself between environments. Updating
  // it from a file opens the View wizard's Import journey on it, for someone who may edit it.
  // Saving its layers as a template is open to anyone reading it: the layout is what they see.
  const viewEditor = useContext(ViewEditorContext)
  const activeViewId = activeView?.id ?? null
  const templatesOn = useLayoutTemplatesEnabled()
  const thisView = useMemo(() => activeViewId ? {
    onExport: () => setViewExport('view'),
    onExportWithData: () => setViewExport('data'),
    onUpdateFromFile: viewCaps.canEdit && viewEditor
      ? () => viewEditor.openViewEditor(undefined, { journey: 'import', importIntoViewId: activeViewId })
      : undefined,
    onSaveAsTemplate: templatesOn ? () => setSavingAsTemplate(true) : undefined,
  } : undefined, [activeViewId, viewCaps.canEdit, viewEditor, templatesOn])
  // Keyboard shortcuts. Published is read-only, so its mutating shortcuts — Delete, ⌘D (duplicate),
  // and N (create) — are neutralised there with no-ops. A bare `undefined` on onDelete would fall
  // through to useCanvasKeyboard's built-in node-removal, so it must be an explicit no-op.
  // (The context-menu mutation entry points are draft-gated separately.)
  // Fit-to-width / lens handlers are defined further down (they need
  // sortedLayers / lens state); ref indirection avoids the TDZ.
  const fitToWidthRef = useRef<(() => void) | null>(null)
  const focusLensRef = useRef<(() => void) | null>(null)
  const searchRef = useRef<ViewSearchSession | null>(null)
  const zoomShortcutHandlers = useMemo(() => ({
    onFitView: () => fitToWidthRef.current?.(),
    onZoomPreset: (level: 1 | 2 | 3) => setCanvasZoom([0.5, 0.75, 1][level - 1]),
    onFocusLens: () => focusLensRef.current?.(),
    // Both reach the session through a ref for the same reason the two
    // above do: it is defined further down, and this object is built
    // before it exists.
    onFocusSearch: () => searchRef.current?.inputRef.current?.focus(),
    onToggleSearchPanel: () => searchRef.current?.togglePanel(),
  }), [setCanvasZoom])
  // T traces the WHOLE selection, as one combined trace. The shared
  // interactions hook traces a lone entity, which is all the other canvases
  // can draw, so this canvas answers the key itself. Logical groups have no
  // urn to walk and never seed a trace.
  const onTraceSelection = () => {
    const selection = useCanvasStore.getState().selectedNodeIds.filter(isSelectableNode)
    if (selection.length > 0) startTraceRef.current(selection)
  }
  useCanvasKeyboard({
    enabled: true,
    handlers: isDraft
      ? { ...interactions.keyboardHandlers, ...zoomShortcutHandlers, onTrace: onTraceSelection }
      : { ...interactions.keyboardHandlers, ...zoomShortcutHandlers, onTrace: onTraceSelection, onDelete: () => {}, onDuplicate: () => {}, onDuplicateWithOptions: () => {}, onCreate: () => {} },
  })

  // ─── Canonical reference-layout persistence ─────────────────────────────────────────────────────
  // Every layer/assignment gesture writes ONE store: the active view's `referenceLayout`.
  // persistReferenceLayout updates the schema-store view SYNCHRONOUSLY (immediate canvas re-render —
  // useLayerAssignment reads the canonical `assignments`) and arms a debounced durable
  // PUT /views/{id}/layout. Reads go through the LIVE view (getActiveView) + normalizeReferenceLayout so
  // rapid successive writes (e.g. a build batch's per-row assigns) accumulate instead of clobbering, and
  // every saved config is canonical-clean (entityAssignments stripped, exact-urn rules converted).
  // This REPLACES the prior syncStatus→saveToBackend blueprint-autosync effect (the reference-model
  // store no longer persists layers/assignments — Task 5 demotes it to a render cache).
  const layoutSaveTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const pendingLayoutSave = useRef<
    {
      viewId: string
      referenceLayout: NormalizedReferenceLayout
      entityScope: 'all' | 'curated'
      // The draft branch the edit was made on (null on Published/main). Routes the
      // durable PUT to the branch's layout overlay so a draft edit never mutates the
      // published base — see updateViewLayout / the backend ?branchId routing.
      branchId: string | null
    } | null
  >(null)
  // Sync indicator DERIVED from the canvas debounce (replaces the deleted store syncStatus): 'saving'
  // from the moment a save is armed until the durable PUT settles, 'error' when it did not land,
  // else 'idle'. The header subline shows a small spinner while 'saving' and the "Sync issue —
  // retry" control on 'error'.
  const [layoutSyncStatus, setLayoutSyncStatus] = useState<'idle' | 'saving' | 'error'>('idle')
  // Which attempt owns the slot. A PUT slower than the 1500ms debounce leaves two saves in flight,
  // and the loser must not speak for the canvas: an older one that rejects AFTER a later one settled
  // is stale — its work rides in that newer payload.
  const layoutSaveSeq = useRef(0)
  // The autosave's own notifier, declared beside the save it reports on (the canvas already takes
  // this hook more than once; `notify` is stable, which the effects below depend on). The header's
  // retry sits in a subline the user may never look at — a lost layout edit has to say so.
  const { notify: notifyLayoutSave } = useAppNotifications()
  // A gesture made before this branch's layout was read: shown, never saved (persistReferenceLayout),
  // and said so when the read replaces it.
  const heldEdit = useRef(false)
  // The view and branch whose layout the last read applied (rereadBranchView), so the re-read
  // doesn't run again when its own write marks the layout read.
  const layoutReadFor = useRef<string | null>(null)

  const doLayoutSave = useCallback(async () => {
    if (layoutSaveTimer.current) { clearTimeout(layoutSaveTimer.current); layoutSaveTimer.current = null }
    const pending = pendingLayoutSave.current
    if (!pending) { setLayoutSyncStatus('idle'); return }
    pendingLayoutSave.current = null
    const seq = ++layoutSaveSeq.current
    setLayoutSyncStatus('saving')   // also covers a retry, which starts from 'error'
    try {
      await updateViewLayout(pending.viewId, {
        referenceLayout: pending.referenceLayout,
        entityScope: pending.entityScope,
      }, pending.branchId ?? undefined)
      setLayoutSyncStatus('idle')
    } catch (err) {
      // NOT swallowed. Layer create/rename/reorder and entity placement are durable work that
      // only travels this path, and UnsavedWorkGuard cannot see any of it (it keys off staged
      // changes; none of these are staged).
      // The edit stays PENDING: the branch-switch effect guards its re-fetch with this exact ref,
      // so clearing it let the server's stale layout overwrite the user's edits. Restored only if
      // no newer edit claimed the single slot while this one was in flight.
      console.error('[ContextViewCanvas] layout save failed', err)
      // Only the NEWEST attempt owns the slot and the indicator. A save that started later has
      // already carried this one's work (the payload is the whole layout); restoring the older one
      // would report a failure over an edit that saved, and retrying it would revert the newer edit.
      if (seq !== layoutSaveSeq.current) return
      if (!pendingLayoutSave.current) pendingLayoutSave.current = pending
      setLayoutSyncStatus('error')   // what the header's "Sync issue — retry" waits for
      notifyLayoutSave('error', "Couldn't save the canvas layout — your edits are still here. "
        + 'Retry from the sync note beside the view name.')
    }
  }, [notifyLayoutSave])

  /** Arm (or re-arm) the debounced durable save and show the 'saving' indicator.
   *  Gated on canEdit — the VIEW-config capability, not the graph-data one:
   *  layout persistence is PUT /views/{id}/layout (can_edit_view), which an
   *  editor-grantee passes even while their graph data stays read-only
   *  (canEdit: true, dataAccess: 'readonly'). One choke point instead of
   *  guarding every gesture that feeds it. */
  const armLayoutSave = useCallback(() => {
    if (!viewCaps.canEdit) return
    setLayoutSyncStatus('saving')
    if (layoutSaveTimer.current) clearTimeout(layoutSaveTimer.current)
    layoutSaveTimer.current = setTimeout(() => { void doLayoutSave() }, 1500)
  }, [doLayoutSave, viewCaps.canEdit])

  /** Flush any pending debounced layout save NOW (no-op if none pending). Used by the Save button. */
  const flushLayoutSave = useCallback(async () => { await doLayoutSave() }, [doLayoutSave])
  // …and by the Edit view wizard, which reads the layout from the server as it opens.
  useEffect(() => registerLayoutSaveFlusher(flushLayoutSave), [flushLayoutSave])

  // On unmount, clear the debounce timer AND flush any armed save so a layout edit
  // made just before navigating away (still inside the 1500ms window) is persisted
  // to its branch's overlay — the single-slot pending payload carries its branchId,
  // so a best-effort flush here can't leak to the wrong branch (doLayoutSave clears
  // the timer + captures the pending synchronously before its first await).
  useEffect(() => () => {
    if (layoutSaveTimer.current) { clearTimeout(layoutSaveTimer.current); layoutSaveTimer.current = null }
    if (pendingLayoutSave.current) void doLayoutSave()
  }, [doLayoutSave])

  // ─── Branch-aware re-read (BSL Phase 4) ─────────────────────────────────────────────────────────
  // Re-fetch the BRANCH-EFFECTIVE view (base ⊕ the branch's layout overlay for a draft; base for
  // Published / other branches — the backend ?branchId routing) and apply its layout + entityScope so
  // the canvas repopulates for the branch. This is the READ side that pairs with the Phase-3 WRITE
  // routing: a draft SEES its own overlay, while switching Published↔draft↔draft reloads the correct
  // layout instead of showing the last branch's. Also run after an import, which writes the imported
  // entities' placements into the draft's overlay server-side (see refreshAfterImport).
  // The layout it applies carries `layoutBranchId`: the canvas's load waits for the branch's own.
  // Resolves false when the read failed.
  const rereadBranchView = useCallback(async (viewId: string, cancelled: () => boolean = () => false) => {
    // FLUSH-ON-SWITCH: the single-slot pendingLayoutSave still holds the PREVIOUS branch's edit (its
    // payload carries that branch's id). Persist it BEFORE the re-fetch so switching branches within
    // the debounce window never drops it (the slot would otherwise be overwritten by the next edit).
    if (pendingLayoutSave.current) await flushLayoutSave()
    if (cancelled()) return true
    let full
    try {
      full = await getView(viewId, effectiveBranchId ?? undefined)
    } catch (err) {
      console.error('[ContextViewCanvas] branch-effective view re-fetch failed', err)
      return false
    }
    if (cancelled()) return true
    // A local edit for THIS branch landed after we started (a new save is armed) → don't clobber the
    // optimistic layout. Branch-aware, not presence-based: a pending edit belonging to a DIFFERENT
    // branch has no claim here (its payload carries the branch it must go back to), and blocking on
    // it left the previous branch's columns on screen under this branch's name — then wrote them
    // over this branch's overlay on the next gesture.
    // (Such a save is armed only once this branch's layout is read — persistReferenceLayout.)
    if (pendingLayoutSave.current?.branchId === effectiveBranchId) return true
    const view = useSchemaStore.getState().getActiveView()
    if (!view || view.id !== viewId) return true   // the active view switched under us
    const nextRef = full.config?.layout?.referenceLayout
    const layoutBranchId = effectiveBranchId ?? null
    // Skip if the branch-effective layout equals what the store already has (no render thrash), but
    // still say whose it is.
    const currentNorm = normalizeReferenceLayout(view.layout?.referenceLayout)
    const nextNorm = normalizeReferenceLayout(nextRef)
    if (JSON.stringify(currentNorm) === JSON.stringify(nextNorm)) {
      if ((view.layoutBranchId ?? null) !== layoutBranchId) useSchemaStore.getState().updateView(viewId, { layoutBranchId })
    } else {
      const nextScope = full.config?.content?.entityScope
      useSchemaStore.getState().updateView(viewId, {
        layout: { ...(view.layout ?? {}), referenceLayout: nextRef },
        content: { ...view.content, entityScope: nextScope ?? view.content?.entityScope },
        layoutBranchId,
      })
      if (heldEdit.current) {
        notifyLayoutSave('error', "This draft's layers were still loading, so your change wasn't saved. Make it again.")
      }
    }
    heldEdit.current = false
    layoutReadFor.current = `${viewId}|${layoutBranchId ?? ''}`
    return true
  }, [effectiveBranchId, flushLayoutSave, notifyLayoutSave])

  // When the active view or its effective branch changes, re-read the branch-effective view; also
  // when the store's config was replaced by one that isn't this branch's (navigation, the views
  // list). The canvas's load waits for it, so a failed read is tried again, backing off.
  const layoutStale = (activeView?.layoutBranchId ?? null) !== (effectiveBranchId ?? null)
  useEffect(() => {
    const viewId = activeView?.id
    if (!viewId) return
    if (!layoutStale && layoutReadFor.current === `${viewId}|${effectiveBranchId ?? ''}`) return   // just read
    let cancelled = false
    void (async () => {
      for (let attempt = 0; !(await rereadBranchView(viewId, () => cancelled)); attempt++) {
        if (cancelled) return
        if (attempt === 0) notifyLayoutSave('error', "Couldn't read this view's layers. Trying again…")
        await new Promise((resolve) => setTimeout(resolve, Math.min(30_000, 1_000 * 2 ** attempt)))
        if (cancelled) return
      }
    })()
    return () => { cancelled = true }
  }, [activeView?.id, effectiveBranchId, rereadBranchView, layoutStale])

  /** The active view's CURRENT canonical layout, read LIVE so successive writes accumulate. Falls back
   *  to the default columns when the view has none, matching the prior `currentLayers()` behaviour. */
  const currentLayout = useCallback((): NormalizedReferenceLayout => {
    const view = useSchemaStore.getState().getActiveView()
    const norm = normalizeReferenceLayout(view?.layout?.referenceLayout)
    return {
      layers: norm.layers.length > 0 ? norm.layers : defaultReferenceModelLayers,
      assignments: norm.assignments,
      ...(norm.defaultNodeSortMode ? { defaultNodeSortMode: norm.defaultNodeSortMode } : {}),
    }
  }, [])

  const persistReferenceLayout = useCallback((next: NormalizedReferenceLayout) => {
    const view = useSchemaStore.getState().getActiveView()
    if (!view?.id) return
    // Pin the scope from the PRE-gesture state so a canvas gesture NEVER flips a view's scope
    // implicitly: an open view stays 'all' (assigns render via the canonical map, not the scope),
    // a curated view stays 'curated'. `view` here is pre-write, so its layout is the pre-gesture one.
    const entityScope = scopeForPersist(view.content, view.layout?.referenceLayout)
    // Canonical-clean: layers + assignments (+ the defaultNodeSortMode side-field, which must ride the
    // wholesale write or it would be wiped by every gesture). Mirror the pinned scope into
    // content.entityScope locally so it's explicit for the NEXT gesture (the durable updateViewLayout
    // writes it too). A gesture that leaves the side-field out keeps the view's: only setting the
    // view default changes it, so no gesture can drop it by building its own layout.
    const defaultNodeSortMode = 'defaultNodeSortMode' in next
      ? next.defaultNodeSortMode
      : view.layout?.referenceLayout?.defaultNodeSortMode
    const referenceLayout = {
      layers: next.layers,
      assignments: next.assignments,
      ...(defaultNodeSortMode ? { defaultNodeSortMode } : {}),
    }
    useSchemaStore.getState().updateView(view.id, {
      layout: { ...(view.layout ?? {}), referenceLayout },
      content: { ...view.content, entityScope },
    })
    // Arm the debounced durable save — for whoever may change the view's layout (gestures are
    // offered only to them; a placement made alongside a data edit stays on screen until reload).
    if (!layoutWritable) return
    // This branch's layout isn't read yet (a draft just opened or switched to), so the gesture was
    // made on another branch's, and the save replaces the draft's whole layout. Hold it: the read
    // replaces it, and says so (rereadBranchView).
    if ((view.layoutBranchId ?? null) !== (effectiveBranchId ?? null)) { heldEdit.current = true; return }
    // A view that follows another keeps no layers of its own — they are that view's, served on
    // every read — so only where people put things in it is saved.
    const follows = view.membership?.layout?.kind === 'follow'
    pendingLayoutSave.current = {
      viewId: view.id, referenceLayout: follows ? { ...referenceLayout, layers: [] } : referenceLayout,
      entityScope, branchId: effectiveBranchId,
    }
    armLayoutSave()
  }, [layoutWritable, armLayoutSave, effectiveBranchId])

  // Hooks rendered below the canvas (a move from the drawer or a tree row) write layout through this.
  useEffect(
    () => registerLayoutWriter({ current: currentLayout, persist: persistReferenceLayout }),
    [currentLayout, persistReferenceLayout],
  )

  // Step 1: Sync view layers to store when activeView changes
  useEffect(() => {
    if (!activeView) return

    const viewLayers = activeView.layout?.referenceLayout?.layers
    if (!viewLayers || viewLayers.length === 0) return

    // Only sync if layers have changed (avoid unnecessary updates)
    const layersChanged =
      storeLayers.length !== viewLayers.length ||
      storeLayers.some((layer, idx) => {
        const viewLayer = viewLayers[idx]
        return !viewLayer ||
          layer.id !== viewLayer.id ||
          JSON.stringify(layer.entityAssignments) !== JSON.stringify(viewLayer.entityAssignments)
      })

    if (layersChanged) {
      setLayers(viewLayers)
    }
  }, [activeView?.id, activeView?.layout?.referenceLayout?.layers, setLayers, storeLayers])

  // Step 2: Load assignments from backend when layers are synced and nodes are available
  // Uses a ref to track what we've computed for, preventing cascading re-fetches.
  const assignmentComputedRef = useRef<string | null>(null)

  // Reset the assignment guard when the active view changes so recomputation
  // always happens for the new view (even if layer IDs happen to match).
  const assignmentRetriesRef = useRef(0)
  useEffect(() => {
    assignmentComputedRef.current = null
    assignmentRetriesRef.current = 0
  }, [activeView?.id])

  useEffect(() => {
    // Flag-on: the contract places everything locally — no compute, and no latch to clear later.
    if (placementContractOn) return
    if (nodes.length === 0 || !provider || storeLayers.length === 0) return
    if (assignmentStatus !== 'idle') return

    // Include activeView ID so switching between views with identical layer IDs
    // still triggers recomputation.
    const layerFingerprint = `${activeView?.id ?? ''}:${storeLayers.map(l => l.id).join(',')}`

    // Only compute once per unique view+layer configuration
    if (assignmentComputedRef.current === layerFingerprint) return
    assignmentComputedRef.current = layerFingerprint

    // Thread the active view's canonical placements + scope into the compute request (read LIVE,
    // same as persistReferenceLayout). The store no longer owns these; the adapter in
    // buildAssignmentRequest fills the backend EntityAssignmentConfig fields.
    const view = useSchemaStore.getState().getActiveView()
    const norm = normalizeReferenceLayout(view?.layout?.referenceLayout)
    // Scope the assignment compute to the loaded view (top-level nodes now,
    // plus whatever the user has lazily expanded). The backend reads exactly
    // this set — never the whole graph — so million-node graphs stay fast and
    // no rendered entity is dropped by a truncating cap.
    const loadedUrns = nodes
      .map(n => (n.data?.urn as string) || n.id)
      .filter(Boolean)
    computeAssignments(provider, {
      assignments: norm.assignments,
      entityScope: deriveEntityScope(view?.content, norm),
      entityIds: loadedUrns,
    })
  }, [nodes.length, provider, computeAssignments, assignmentStatus, storeLayers, activeView?.id, placementContractOn])

  // Bounded recovery: the 'error' state is otherwise terminal (the compute
  // effect above only fires from 'idle', and the fingerprint ref stays
  // latched), so a transient failure — a backend blip, a request that timed
  // out and then recovered — left the canvas unable to place entities until
  // a full view switch. Retry with backoff a few times, then stop: a
  // genuinely-down backend must not be hammered forever. On success the
  // counter resets so a later, unrelated failure gets its own budget.
  useEffect(() => {
    if (assignmentStatus === 'success') { assignmentRetriesRef.current = 0; return }
    if (assignmentStatus !== 'error') return
    if (assignmentRetriesRef.current >= 3) return
    const attempt = assignmentRetriesRef.current + 1
    const delay = Math.min(1000 * 2 ** attempt, 8000) // 2s, 4s, 8s
    const t = setTimeout(() => {
      assignmentRetriesRef.current = attempt
      assignmentComputedRef.current = null   // clear the fingerprint latch
      resetAssignmentStatus()                // 'error' -> 'idle' re-arms the compute effect
    }, delay)
    return () => clearTimeout(t)
  }, [assignmentStatus, resetAssignmentStatus])

  // Entity creation. Every entry point (layer "add" buttons, per-row
  // add-child, right-click create, palette, 'N' key) opens the shared
  // Hierarchy Builder; its store centralizes scope + the ensureDraftOpen
  // guard. Subscribed via selectors so unrelated store writes don't re-render.
  // `surface` distinguishes the 400px rail from the wider Build Mode panel —
  // only one of the two (never both) mounts at a time.
  const builderMounted = useHierarchyBuilderStore(s => s.isOpen && s.surface === 'rail')
  // The builder holds the rail unless it stepped aside for an entity's details (it stays mounted, hidden).
  const builderOpen = useHierarchyBuilderStore(s => s.isOpen && s.surface === 'rail' && !s.suspended)
  const buildOpen = useHierarchyBuilderStore(s => s.isOpen && s.surface === 'build')
  const builderLayerId = useHierarchyBuilderStore(s => s.layerId)
  const builderParentUrn = useHierarchyBuilderStore(s => s.parentUrn)

  const handleAssignToLayer = useCallback((entityId: string, layerId: string) => {
    // Drop-to-assign is a layout WRITE; a trace is read-only. (The columns
    // also render the overlay's lanes, so the drop target isn't the browse
    // tree the assignment would be recorded against.)
    if (traceWriteLocked()) return
    const before = currentLayout()
    // Live containment map (from useContainmentHierarchy, exposed via the forward-ref set during render).
    const parentMap = duplicateWiringRef.current?.parentMap ?? new Map<string, string>()

    const isEntity = (n: LineageNode) => n.id === entityId || (n.data?.urn as string) === entityId
    // The store too: a node loaded a moment ago (Place in layer) is not in the render-time ref yet.
    const entity = nodesRef.current.find(isEntity) ?? useCanvasStore.getState().nodes.find(isEntity)
    const entityName = (entity?.data?.label as string) ?? entityId
    const prevLayerId = before.assignments[entityId]?.layerId
    const prevLayer = before.layers.find(l => l.id === prevLayerId)
    const targetLayer = before.layers.find(l => l.id === layerId)

    // Descendants with their own explicit entries are cleared so they inherit the parent's new layer.
    const clearDescendants = explicitDescendants(entityId, parentMap, before.assignments)
    // A drop into a custom-sorted layer lands at the true BOTTOM of the manual
    // arrangement: first seed any UNKEYED explicit roots of the target layer
    // from its current visual order (else they'd render below the appended
    // entry in the alpha tail), then mint a key after the layer's largest.
    let base = before
    let orderKey: string | undefined
    if (before.layers.find(l => l.id === layerId)?.nodeSortMode === 'custom') {
      const targetRoots = (nodesByLayerRef.current.get(layerId) ?? [])
        .map(n => n.id)
        .filter(id => !id.startsWith('logical:'))
      base = layerOps.setLayerNodeSortMode(before, layerId, 'custom', targetRoots)
      try {
        orderKey = generateKeyBetween(assignmentOps.lastOrderKeyInLayer(base, layerId), null)
      } catch { /* malformed keys — fall back to the unkeyed alpha tail */ }
    }
    // A column mapped to it lets go of it in the same change: it is shown here now.
    const after = layerOps.unmapMovedAnchors(before,
      assignmentOps.assignEntities(base, [entityId], layerId, { clearDescendants, orderKey }))
    // What this drop changed — and only that comes back on discard (an edit made since stays).
    const touch = layerOps.touchedBy(before, after)
    const was = layerOps.layoutPart(before, touch)
    const now = layerOps.layoutPart(after, touch)
    persistReferenceLayout(after)
    // A session-created/duplicated ROOT carries a stale reference-model-store instanceAssignment (from
    // the create/duplicate path) that wins at top priority in useLayerAssignment and would shadow this
    // canonical move until reload. Clear it so the canonical value renders immediately (on discard the
    // move's staged `discard` hook restores the pre-move canonical layout via persistReferenceLayout —
    // there is no node-property fallback anymore, that was removed in Phase 3b).
    useReferenceModelStore.getState().removeEntityAssignment(entityId)

    // Surface it in Review & Save as a VIEW-LAYOUT change: no graph op, undoable via discard/reapply.
    const id = useStagedChangesStore.getState().stageOrReplace(
      (c) => c.type === 'assign_layer' && c.targetId === entityId,
      {
        type: 'assign_layer',
        targetId: entityId,
        targetUrn: (entity?.data?.urn as string) ?? entityId,
        before: { layerId: prevLayerId, layerName: prevLayer?.name },
        after: { layerId, layerName: targetLayer?.name },
        summary: `Move '${entityName}' → ${targetLayer?.name ?? 'layer'}`,
        discard: () => persistReferenceLayout(layerOps.restoreLayoutPart(currentLayout(), was)),
        reapply: () => persistReferenceLayout(layerOps.restoreLayoutPart(currentLayout(), now)),
      },
    )
    useNotificationStore.getState().add({
      type: 'success',
      message: viewNotice(`${shownName(entity?.data, entityName)} now shows in ${targetLayer?.name ?? 'that layer'}.${letGo(before, after)}`, clearDescendants.length),
      action: discardAction(id),
      durationMs: MOVE_NOTICE_MS,
    })
  }, [currentLayout, persistReferenceLayout, traceWriteLocked])

  // Expanded nodes state (for hierarchy expansion, not trace)
  const [expandedNodes, setExpandedNodes] = useState<Set<string>>(new Set())
  // What the reader last saw open, for the chevron's handler to decide
  // expand-or-collapse from (see toggleNode). Assigned after commit:
  // a click only ever lands on a committed row.
  const expandedNodesRef = useRef(expandedNodes)
  useEffect(() => { expandedNodesRef.current = expandedNodes }, [expandedNodes])

  // Per-view expanded state: save/restore on view switch to prevent stale data
  const expandedByViewRef = useRef<Map<string, Set<string>>>(new Map())
  const prevViewIdRef = useRef<string | null>(null)

  useEffect(() => {
    const currentViewId = activeView?.id ?? null
    // Save current expanded state for the previous view
    if (prevViewIdRef.current && prevViewIdRef.current !== currentViewId) {
      expandedByViewRef.current.set(prevViewIdRef.current, new Set(expandedNodes))
    }
    // Restore or reset for the new view
    if (currentViewId !== prevViewIdRef.current) {
      const restored = expandedByViewRef.current.get(currentViewId ?? '') ?? new Set<string>()
      setExpandedNodes(restored)
      // Reset aggregation cache so stale data doesn't bleed into the new view
      prevAggregationKeyRef.current = ''
      clearAggregationCache()
    }
    prevViewIdRef.current = currentViewId
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeView?.id])

  const relationshipTypes = useViewRelationshipTypes()

  // Property Manager — right-side drawer to browse properties + author
  // display-rule tags. The engine recomputes which nodes each enabled
  // rule matches and publishes them so FlatTreeItem can render chips.
  const [propertyManagerOpen, setPropertyManagerOpen] = useState(false)
  // Orphaned entities (Display menu → Advanced): a power-user panel, closed by default.
  const [orphansOpen, setOrphansOpen] = useState(false)
  // Display rules match through search, which reads the graph as it is now: off at a past revision.
  // Those that style relationships paint the lines this canvas draws (`ruleLooks` below).
  useDisplayRuleEngine(atRevision ? null : activeView?.id ?? null, { lines: true })
  // The view's display rules (the draft's own, on a draft) and saved queries, from its library.
  useViewLibrary(activeView?.id ?? null, effectiveBranchId)

  // Granularity options for the lineage aggregation selector — driven by the
  // active ontology's entity types, sorted coarsest-first (lowest level first).
  // Filtered to types that are valid lineage anchors (behavior.traceable=true)
  // — matches the trace v2 contract where only traceable entities can be the
  // level a trace runs at. Tags / glossary terms are excluded.
  const schemaEntityTypes = useViewEntityTypes()

  // Entity types the ontology INTROSPECTED from the graph include labels that
  // FalkorDB still lists after their last node is gone — `db.labels()` keeps a
  // label in the schema forever. `SentinelMarker`, left behind by a test, is
  // one: zero nodes, `hierarchy.level: 0`, `traceable: true`. The real level-0
  // type here (`domain`) is `traceable: false`, so the zombie won the
  // coarsest-first sort below and was sent as the granularity on EVERY
  // aggregated-edge request, app-wide.
  //
  // A level nothing is filed under is not a granularity. Require the type to
  // be present on the canvas: a type with no entities cannot be a meaningful
  // aggregation level, and this holds for any future zombie without anyone
  // having to notice it.
  const presentEntityTypes = useMemo(() => {
    const present = new Set<string>()
    for (const n of nodes) {
      const t = n.data?.type as string | undefined
      if (t) present.add(t)
    }
    return present
  }, [nodes])

  const granularityOptions = useMemo(
    () => schemaEntityTypes
      .filter(et => et.hierarchy?.level !== undefined)
      .filter(et => et.behavior?.traceable !== false)
      .filter(et => presentEntityTypes.size === 0 || presentEntityTypes.has(et.id))
      .map(et => ({ id: et.id, name: et.name, level: et.hierarchy.level })),
    [schemaEntityTypes, presentEntityTypes]
  )

  // Auto-select the coarsest (lowest-level) granularity once options are
  // available. The toolbar no longer exposes a "no aggregation" option, so
  // null is not a valid resting state.
  useEffect(() => {
    if (lineageGranularity == null && granularityOptions.length > 0) {
      const coarsest = [...granularityOptions].sort((a, b) => a.level - b.level)[0]
      setLineageGranularity(coarsest.id)
    }
  }, [lineageGranularity, granularityOptions, setLineageGranularity])

  // Handle right click - now uses unified CanvasContextMenu
  const handleContextMenu = useCallback((e: React.MouseEvent, nodeId: string) => {
    e.preventDefault()
    e.stopPropagation()
    // During a trace too: the menu then reads only, leads with the trace's
    // own actions, and says why there is nothing to edit (CanvasContextMenu's
    // `trace`). Every write it could offer is gated on `canvasWritable`. A card
    // the walk found and the browse store never loaded is found on the board
    // the columns are drawing — the trace's lanes while one is on.
    const node = nodes.find(n => n.id === nodeId)
    interactions.openContextMenu(e, {
      type: 'node',
      id: nodeId,
      data: (node?.data ?? renderMapRef.current.get(nodeId)?.data ?? {}) as Record<string, unknown>,
    })
  }, [nodes, interactions])



  // Edge details
  const { isOpen: isEdgePanelOpen, close: closeEdgePanel } = useEdgeDetailPanel()
  const { filters: edgeFilters, toggle: toggleEdgeFilter } = useEdgeTypeFilters()
  const ontologyMetadata = useMemo(() => ({ edgeTypeMetadata }), [edgeTypeMetadata])
  const selectEdge = useCanvasStore((s) => s.selectEdge)

  // Generate dynamic edge filters from actual edges and schema
  const dynamicEdgeFilters = useMemo(() => {
    if (edges.length === 0) return edgeFilters
    return generateEdgeTypeFilters(
      edges,
      relationshipTypes,
      containmentEdgeTypes,
      ontologyMetadata
    )
  }, [edges, relationshipTypes, containmentEdgeTypes, ontologyMetadata, edgeFilters])

  // Schema-driven edge type resolver — one lookup, three readers: the
  // Connections panel (label, description, colour, stroke style), the
  // overlay's colour, and the overlay's dash.
  // Resolves edge type → definition from backend schema, falling back to defaults
  const resolveConnectionType = useMemo(
    () => makeConnectionTypeResolver(relationshipTypes, containmentEdgeTypes, ontologyMetadata),
    [relationshipTypes, containmentEdgeTypes, ontologyMetadata]
  )

  const resolveEdgeColor = useCallback((edgeType: string) => {
    return resolveConnectionType(edgeType).color
  }, [resolveConnectionType])

  const resolveEdgeStrokeStyle = useCallback((edgeType: string) => {
    return resolveConnectionType(edgeType).strokeStyle
  }, [resolveConnectionType])

  // Double-click handler: inline edit (default) or trace (shift+double-click)
  const handleDoubleClick = useCallback(async (nodeId: string, event?: React.MouseEvent) => {
    // A trace is a read-only projection: no inline edit. Shift+double-click
    // still traces — from this card, as a new trace with the one on screen a
    // Back away in the dock.
    if (traceWriteLocked()) {
      if (event?.shiftKey) toggleTraceRef.current(nodeId)
      return
    }

    // UX-first: Double-click = inline edit (modern approach)
    // Use Shift+Double-click for trace (power user feature)
    //
    if (event && !event.shiftKey) {
      // The rename this opens stages `rename_entity` → POST /graph/changes, which the server
      // refuses when editing is off. Don't start an edit that cannot be saved: the user would
      // type a new name, press enter, and get a 403 they cannot attribute to a setting.
      //
      // Returning here rather than falling through matters. The fall-through leads to TRACE, so
      // without it a plain double-click would silently become a trace gesture the moment an admin
      // turned editing off — repurposing an input nobody asked us to repurpose.
      if (!canEditGraph) return

      // Find the node element to get its position
      const element = document.getElementById(`layer-node-${nodeId}`)
      if (element) {
        const rect = element.getBoundingClientRect()
        const targetNode = nodes.find(n => n.id === nodeId)
        // The rename edits the name the row shows: in the Business view, the business label
        // when the entity has one.
        const businessLabel = targetNode?.data?.businessLabel
        const field = personaMode === 'business' && businessLabel?.trim() ? 'businessLabel' : 'label'
        interactions.startInlineEdit(
          nodeId,
          (field === 'businessLabel' ? businessLabel : targetNode?.data?.label as string) || nodeId,
          { x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 },
          field,
        )
        return
      }
    }

    // TRACE: open the Lineage Lens on this node with the full walk on.
    toggleTraceRef.current(nodeId)
  }, [nodes, interactions, canEditGraph, traceWriteLocked, personaMode])


  // Lineage flow toggle
  const [showLineageFlow, setShowLineageFlow] = useState(initialShowLineageFlow)

  // Edge direction toggle — controls arrowheads + animated mid-edge chevron.
  // A preference, so it is remembered like every other Display switch.
  const showEdgeDirection = usePreferencesStore((s) => s.showEdgeDirection) ?? true
  const toggleEdgeDirection = usePreferencesStore((s) => s.toggleEdgeDirection)

  // Trace bottom dock — expanded vs compact. Lifted to the canvas so a
  // global Cmd/Ctrl+I shortcut can toggle it from anywhere.
  const [dockExpanded, setDockExpanded] = useState(false)
  // The dock's collapse/shortcut effects live further down, after the
  // native trace session (`traceActive`) they key on is declared.

  // Sync ontology-derived lineage edge types into trace config so the trace
  // backend traverses TRANSFORMS, AGGREGATED, and any other ontology-classified
  // lineage edges — not just AGGREGATED. (Issue #3)
  useEffect(() => {
    if (lineageEdgeTypes.length > 0) {
      trace.setConfig({ lineageEdgeTypes })
    }
  }, [lineageEdgeTypes, trace.setConfig])

  // Trace entry points start the NATIVE canvas trace — see `canvasTrace`
  // below, where the forward-declared refs are wired. The smart-level
  // /trace/v2 wrappers that lived here are gone with them.

  // Staged changes — review-before-save layer for all canvas edits
  // Counts, not the lists: the whole canvas re-rendered on every staged edit. The save reads the
  // list when it runs.
  const stagedCount = useStagedChangesStore(s => s.changes.length)
  const stagedRedoCount = useStagedChangesStore(s => s.redoStack.length)
  const stagedPastCount = useStagedChangesStore(s => s.past.length)
  // What the draft already holds (saved edits, imports): Review & Save can publish it.
  const draftChangeCount = useBranchStore(s => s.activeChangeSet
    ? s.activeChangeSet.counts.added + s.activeChangeSet.counts.modified + s.activeChangeSet.counts.removed : 0)
  // Nothing is undone under a save in flight (the ⌘Z handler below holds the same rule).
  const stagedSaving = useStagedChangesStore(s => s.applyStatus === 'applying')
  const isStagedPanelOpen = useStagedChangesStore(s => s.isReviewPanelOpen)
  const openStagedChangesPanel = useStagedChangesStore(s => s.openReviewPanel)
  const closeStagedChangesPanel = useStagedChangesStore(s => s.closeReviewPanel)
  const [showImportDialog, setShowImportDialog] = useState(false)
  // The graph's types, which a simple file's types are matched to (and the ones it lacks named).
  const importTypes = useMemo(() => schema ? {
    entity: schema.entityTypes.map(t => ({ id: t.id, name: t.name })),
    relationship: schema.relationshipTypes.map(t => ({ id: t.id, name: t.name })),
  } : undefined, [schema])
  const [showExportDialog, setShowExportDialog] = useState(false)
  // The view itself, exported for another environment: its design alone, or with its data.
  const [viewExport, setViewExport] = useState<'view' | 'data' | null>(null)
  const [savingAsTemplate, setSavingAsTemplate] = useState(false)
  const [showStartEditing, setShowStartEditing] = useState(false)
  // An import commits to the draft server-side; we refresh only when the user LEAVES the import
  // dialog (re-hydrating mid-dialog unmounts it and hides the preview).
  const importedRef = useRef(false)
  // What the import did, said once its changes are on the canvas.
  const importedSummaryRef = useRef<ImportSummary | null>(null)
  const { notify: notifyImport } = useAppNotifications()
  const queryClient = useQueryClient()
  // Refresh the canvas + versioning surfaces after an import — but only on dialog exit, and only if
  // an import happened (re-hydrating while the dialog is open unmounts its preview). In order: the
  // draft's view first — the import placed its entities in the draft's layout overlay, and a canvas
  // re-read against the old layout leaves them unplaced (a curated view never shows them) — then the
  // cached answers the providers hold for the draft before the import, then the draft epoch, which
  // re-keys every draft read and remounts the canvas.
  const refreshAfterImport = useCallback(async (announce = true) => {
    if (!importedRef.current) return
    importedRef.current = false
    const summary = importedSummaryRef.current
    importedSummaryRef.current = null
    const viewId = useSchemaStore.getState().getActiveView()?.id
    if (viewId) await rereadBranchView(viewId)
    queryClient.invalidateQueries({ queryKey: VERSIONING_KEYS.all })
    invalidateAggregatedEdges()
    releaseProviderCaches()
    useBranchStore.getState().bumpDraftEpoch()
    // What the import changed is shown on the canvas — ringed entities, haloed links — even if the
    // reader had hidden the draft's saved changes before.
    useBranchStore.getState().setCommittedDiffHidden(false)
    const n = summary ? summary.new + summary.updated + summary.deleted : 0
    if (announce && summary && n > 0) {
      const parts = [
        summary.new && `${summary.new.toLocaleString()} added`,
        summary.updated && `${summary.updated.toLocaleString()} updated`,
        summary.deleted && `${summary.deleted.toLocaleString()} removed`,
      ].filter(Boolean).join(', ')
      notifyImport('success', `Imported into your draft: ${parts}. They’re highlighted on the canvas.`,
        { label: 'Review changes', onClick: () => useStagedChangesStore.getState().openReviewPanel('saved') })
    }
  }, [queryClient, rereadBranchView, notifyImport])
  // ADD MORE DATA (`?import=1`, from a Playground graph's card or the end of "New data source from
  // a file"): once the graph is known, the import opens in a draft — the open one, or one opened
  // now — after a pending layout edit is saved, as the header's Import does. The dialog reads the
  // draft from the branch store as it renders, so it opens only once the draft is switched to.
  const [initialImport] = useState(() => new URLSearchParams(window.location.search).get('import') === '1')
  const importAsked = useRef(false)
  useEffect(() => {
    if (!initialImport || importAsked.current || !graphId || !scopeWsId) return
    importAsked.current = true
    const forget = () => {
      const params = new URLSearchParams(window.location.search)
      params.delete('import')
      const qs = params.toString()
      window.history.replaceState(null, '', `${window.location.pathname}${qs ? `?${qs}` : ''}${window.location.hash}`)
    }
    void (async () => {
      const draft = useBranchStore.getState().isDraftMode() || !!(await ensureDraftOpen())
      if (!draft) {
        // A past revision says so itself (ensureDraftOpen); anything else is said here.
        if (!useBranchStore.getState().revision) {
          notifyImport('warning', versioningEnabled
            ? 'Adding data opens a draft of this graph, and none could be opened: you may not be allowed to change it.'
            : 'Adding data needs version control, which is turned off here.')
        }
        forget()
        return
      }
      await flushLayoutSave()
      setShowImportDialog(true)
      forget()
    })()
  }, [initialImport, graphId, scopeWsId, versioningEnabled, flushLayoutSave, notifyImport])
  // After a publish/merge, `main@head` moves and the FalkorDB projection (which the canvas +
  // Properties panel read) catches up ASYNCHRONOUSLY, serving the version it last finished until
  // then. The view page re-hydrates when it finishes, for every viewer and canvas
  // (useRefreshWhenGraphUpdated).
  const undoStagedChange = useStagedChangesStore(s => s.undo)
  const redoStagedChange = useStagedChangesStore(s => s.redo)

  // Keyboard shortcuts for Undo/Redo — works anywhere on the canvas, but only in draft (edit)
  // mode: Published is read-only, so there are no staged changes to undo/redo.
  useStagedUndoShortcuts(isDraft)

  // Ref to trigger edge redraw from child components
  const triggerEdgeRedrawRef = useRef<(() => void) | null>(null)

  // Horizontal scroll container — used by the drawer-aware autoscroll effect
  // below to keep the selected column in the un-occluded region whenever a
  // side panel (EntityDrawer / EdgeDetailPanel) is open.
  const horizontalScrollRef = useRef<HTMLDivElement | null>(null)
  // The bottom-right dock reserves the band it floats in — the collapsed
  // headers only, so opening a panel does not shove the columns up.
  const edgeLegendRef = useRef<HTMLDivElement>(null)
  // The variable keeps its name; what it measures is now the whole dock stack
  // — Data loads' header plus Connections' (CanvasStatusChips and the columns
  // read it by that name).
  useBandReservation(edgeLegendRef, '--edge-legend-height', measureLegendHeader)
  // ...and the dock's FULL height to the document, so the app's notification stack
  // (bottom-right, z-80) starts above it instead of covering its headers and
  // eating the clicks that collapse them.
  useViewportReservation(edgeLegendRef, '--canvas-dock-height')
  const lastAutoScrolledForSelectionRef = useRef<string | null>(null)
  // Flag-on: each entity's RENDERED column, for the auto-scroll below (filled once useLayerAssignment
  // has run, further down).
  const renderedLayerRef = useRef<ReadonlyMap<string, string>>(new Map())

  // Zoom changes move every node card, but nothing else forces the edge
  // overlay to recompute geometry. Double-rAF so the transform commits
  // before the redraw reads fresh rects.
  useEffect(() => {
    const raf = requestAnimationFrame(() => {
      requestAnimationFrame(() => triggerEdgeRedrawRef.current?.())
    })
    return () => cancelAnimationFrame(raf)
  }, [canvasZoom])

  // Zoom-out mounts ~1/zoom more rows per column (the wrapper's layout
  // pre-compensation enlarges the scroll viewport in layout px), so the
  // extra coverage comes from the larger window — overscan can shrink to
  // keep total mounted rows bounded.
  const effectiveOverscan = useMemo(
    () => Math.min(15, Math.max(5, Math.round(15 * canvasZoom))),
    [canvasZoom],
  )

  // Drawer-aware horizontal autoscroll: when a side panel opens (EntityDrawer
  // for selected nodes or EdgeDetailPanel for selected edges) the right edge
  // of the canvas is reserved via padding, but a node already sitting on the
  // far right would still be visually clipped. This effect smoothly slides the
  // selected node's column into the un-occluded region. One-shot per
  // selection so the user retains scroll control afterwards (mirrors the
  // trace-focus auto-scroll guard in LayerColumn).
  useEffect(() => {
    const drawerOpen = !!selectedNodeId
    if (!drawerOpen && !isEdgePanelOpen) {
      lastAutoScrolledForSelectionRef.current = null
      return
    }
    if (!selectedNodeId) return
    // A MULTI-selection is never auto-scrolled. This slides ONE node's column
    // into view, and the "one" is whichever happens to be first — so picking a
    // second entity in another column yanked the viewport off the rows the
    // user was still choosing from. Building a selection across columns is
    // exactly when the ground must stay put.
    if (selectedNodeIds.length > 1) return
    // Once per selection — and once more when its details open after the
    // click (on demand), since the drawer then covers part of the canvas.
    const scrollKey = `${selectedNodeId}:${drawerNodeId === selectedNodeId ? 'details' : ''}`
    if (lastAutoScrolledForSelectionRef.current === scrollKey) return

    const layerId = effectiveAssignments.get(selectedNodeId)?.layerId
    if (!layerId && !placementContractOn) return

    // Defer two frames: first to let React commit the padding change, second
    // to let layout settle so getBoundingClientRect reads the new geometry.
    let cancelRaf2: number | null = null
    let settleTimer: ReturnType<typeof setTimeout> | null = null
    const raf1 = requestAnimationFrame(() => {
      cancelRaf2 = requestAnimationFrame(() => {
        const container = horizontalScrollRef.current
        if (!container) return
        // Flag-on: the column it is drawn in — read now, after this commit's effects filled the ref.
        const columnId = placementContractOn ? renderedLayerRef.current.get(selectedNodeId) : layerId
        if (!columnId) return
        const column = container.querySelector(
          `[data-layer-id="${CSS.escape(columnId)}"]`,
        ) as HTMLElement | null
        if (!column) return

        // Read actual rendered panel widths (responsive clamp() values) so the
        // math doesn't over- or under-shift on different viewport sizes.
        const drawerEl = document.querySelector('[data-panel="entity-drawer"]') as HTMLElement | null
        const edgePanelEl = document.querySelector('[data-panel="edge-detail-panel"]') as HTMLElement | null
        const reservedRight = drawerEl?.offsetWidth ?? edgePanelEl?.offsetWidth ?? 0

        const cRect = container.getBoundingClientRect()
        const colRect = column.getBoundingClientRect()
        const margin = 24

        const viewportLeft = cRect.left
        const viewportRight = cRect.right - reservedRight

        let delta = 0
        if (colRect.right > viewportRight) {
          delta = colRect.right - viewportRight + margin
        } else if (colRect.left < viewportLeft) {
          delta = colRect.left - viewportLeft - margin
        }

        if (delta !== 0) {
          container.scrollTo({
            left: container.scrollLeft + delta,
            behavior: 'smooth',
          })
          // Lineage edges measure node positions from the DOM; redraw once the
          // smooth scroll has settled so trace edges follow the column.
          settleTimer = setTimeout(() => triggerEdgeRedrawRef.current?.(), 350)
        }
        lastAutoScrolledForSelectionRef.current = scrollKey
      })
    })
    return () => {
      cancelAnimationFrame(raf1)
      if (cancelRaf2 != null) cancelAnimationFrame(cancelRaf2)
      // The settle-redraw timer outlived this cleanup, so a rapid selection
      // change left redraws queued against a scroll that had been superseded.
      if (settleTimer != null) clearTimeout(settleTimer)
    }
  }, [selectedNodeId, selectedNodeIds.length, isEdgePanelOpen, effectiveAssignments, placementContractOn, drawerNodeId])

  const handleLayerScroll = useCallback(() => {
    if (triggerEdgeRedrawRef.current) {
      triggerEdgeRedrawRef.current()
    }
  }, [])

  // Callback for animation completion to trigger edge redraw
  const handleAnimationComplete = useCallback(() => {
    // Small delay to ensure DOM is fully updated after animation
    requestAnimationFrame(() => {
      if (triggerEdgeRedrawRef.current) {
        triggerEdgeRedrawRef.current()
      }
    })
  }, [])

  // Sort layers by order
  const activeLayers = useMemo(() => {
    if (layers && layers !== defaultReferenceModelLayers && layers.length > 0) return layers
    if (activeView?.layout?.referenceLayout?.layers?.length) return activeView.layout.referenceLayout.layers
    return defaultReferenceModelLayers
  }, [layers, activeView])

  const sortedLayers = useMemo(() =>
    [...activeLayers].sort((a, b) => a.order - b.order),
    [activeLayers]
  )

  // Flag-on: the One Placement Contract's spec — the view's full config with the RENDERED layers,
  // which may come from the layers prop or the defaults rather than the view itself.
  const placementSpec = useMemo(() => (placementContractOn
    ? compilePlacementSpec({
      content: activeView?.content,
      layout: { referenceLayout: { ...activeView?.layout?.referenceLayout, layers: activeLayers } },
    })
    : null), [placementContractOn, activeView?.content, activeView?.layout?.referenceLayout, activeLayers])

  // Monotonic version counter — replaces brittle fingerprint sampling.
  // Incremented automatically by canvas store middleware on every node/edge mutation.
  const canvasVersion = useCanvasVersion()
  const nodeEdgeFingerprint = `${activeView?.id ?? ''}:${canvasVersion}`

  // Build containment hierarchy using shared hook (incremental updates).
  const { nodeMap, childMap, parentMap } = useContainmentHierarchy({
    nodes, edges, isContainmentEdge, fingerprint: nodeEdgeFingerprint,
  })

  // Flag-on, and only while some valid entry cascades: a loaded node with no loaded parent and no
  // valid entry of its own asks for its containment chain, so a hand placement on an ancestor the
  // canvas never loaded still reaches it. Not a pending create: no server knows its temp urn.
  const placementChainUrns = useMemo(() => {
    if (!placementSpec?.hasCascadingExplicit) return NO_URNS
    const out: string[] = []
    for (const n of nodes) {
      const parent = parentMap.get(n.id)
      if (parent !== undefined && nodeMap.has(parent)) continue
      const own = placementSpec.explicit.get(n.id)
      if (own && placementSpec.layerIds.has(own.layerId)) continue
      if (!n.id.startsWith('logical:') && !assignmentOps.isTempUrn(n.id)) out.push(n.id)
    }
    return out
  }, [placementSpec, nodes, parentMap, nodeMap])
  const placementChains = usePlacementChains(placementChainUrns)

  /**
   * How much of each ANCHORED column is still unloaded. The column draws the
   * anchor's children as its rows, so the anchor row that normally carries
   * "Load more" is not on screen — the column gets one instead, and it routes
   * into the very same paged `loadChildren(anchorUrn)`.
   *
   * Counted from the containment map rather than the column's row count, so a
   * child the user moved elsewhere still counts as loaded and the row does not
   * offer a page that will never arrive.
   */
  // Read from the store here, not from useGraphHydration below — this memo is
  // declared first. The server's "no more pages" beats the count — while the
  // anchor still has the childCount it was said against.
  const childPaging = useCanvasStore(s => s.childPaging)
  const anchorMoreByLayer = useMemo(() => {
    const out = new Map<string, { anchorUrn: string; remaining: number }>()
    for (const layer of sortedLayers) {
      if (!layer.anchorUrn) continue
      const anchor = nodeMap.get(layer.anchorUrn)
      if (!anchor) continue
      const total = Number((anchor.data as Record<string, unknown> | undefined)?.childCount ?? 0) || 0
      const pager = childPaging[layer.anchorUrn]
      if (pager && !pager.hasMore && pager.childCount === total) continue
      const loaded = (childMap.get(layer.anchorUrn) ?? []).length
      if (total > loaded) {
        out.set(layer.id, { anchorUrn: layer.anchorUrn, remaining: total - loaded })
      }
    }
    return out
  }, [sortedLayers, nodeMap, childMap, childPaging])


  // Track previous aggregation target fingerprint to avoid redundant fetches
  const prevAggregationKeyRef = useRef<string>('')
  // When the first change the aggregated fetch has not yet run for arrived.
  const aggregationPendingSinceRef = useRef<number | null>(null)

  // The latest nodes, for callbacks that must not depend on `nodes`
  const nodesRef = useRef(nodes)
  nodesRef.current = nodes

  // === Extracted Hooks ===

  // Canonical reference layout (assignments + scope) for THIS view — the authoritative render source
  // (replaces the reference-model store's per-layer entityAssignments). Memoized on the raw config so
  // the assignment resolver only recomputes on a real layout change.
  const activeReferenceLayout = useMemo(
    () => normalizeReferenceLayout(activeView?.layout?.referenceLayout),
    [activeView?.layout?.referenceLayout],
  )
  const activeEntityScope = useMemo(
    () => deriveEntityScope(activeView?.content, activeReferenceLayout),
    [activeView?.content, activeReferenceLayout],
  )

  // The reveal walk, handed to the search session below so the header's
  // "Top matches" list can put a hit on the canvas without going through
  // the results panel.
  //
  // A STABLE WRAPPER over a ref rather than the walk itself: the walk is
  // built far below this line because it needs the hydration loader and
  // the scroll helper, and neither exists yet here. Hoisting them would
  // mean hoisting a third of this component above the session, and a
  // session input that changed identity per render would churn every
  // consumer of the search context. The warm-up has no such problem —
  // the provider is resolved at the top of the file.
  const revealSearchHitRef = useRef<RevealSearchHit | null>(null)
  const revealHitForSearch = useCallback<RevealSearchHit>(async (urn, ancestorPath) => {
    // No walk wired yet (first render) is a reveal that opened nothing,
    // and the box says so rather than swallowing the click.
    return (await revealSearchHitRef.current?.(urn, ancestorPath)) ?? LANDED_NOWHERE
  }, [])
  const prefetchSpine = usePrefetchSearchHitSpine(provider)
  // A warm-up is still a write. While a trace owns the canvas the store is
  // read-only (`traceWriteLocked`), and a spine primed behind the overlay
  // would surface the moment the trace closed — nodes nobody expanded.
  const prefetchSearchHitSpine = useCallback<typeof prefetchSpine>(async (urn, ancestorPath) => {
    if (traceWriteLocked()) return
    await prefetchSpine(urn, ancestorPath)
  }, [prefetchSpine, traceWriteLocked])

  // The canvas's ONE search session: the header box, the layer columns and
  // the results panel all read it back off the context below, so they can
  // no longer disagree about what was searched. Both inputs are memoised
  // upstream — a per-render layout or layer array would churn the session
  // and, through it, every consumer of that context.
  const search = useViewSearchSessionController({
    viewId: activeView?.id ?? '',
    layers: sortedLayers,
    assignments: activeReferenceLayout.assignments,
    placementSpec,
    curated: activeEntityScope === 'curated',
    revealHit: revealHitForSearch,
    prefetchHit: prefetchSearchHitSpine,
  })
  // Search, from the command palette: a question in plain words, or the
  // panel opened out into Search Studio.
  const { closeCommandPalette } = interactions
  const { openPanel: openSearchPanel } = search
  const assistantEnabled = useFeature('aiAssistantEnabled')
  const searchCommands = useMemo<CommandItem[]>(() => [
    // The AI assistant, about this view — only while it is switched on.
    ...(assistantEnabled ? [{
      id: 'ai:chat',
      label: 'Chat about this view',
      description: 'Ask the assistant about what this view holds — answers show their evidence',
      icon: 'Bot' as const,
      category: 'action' as const,
      keywords: ['ai', 'assistant', 'chat', 'ask', 'question', 'impact', 'lineage'],
      onSelect: () => {
        closeCommandPalette()
        useAssistantStore.getState().openAssistant({ persona: 'data' })
      },
    }] : []),
    {
      id: 'search:ask',
      label: 'Ask about this view',
      description: 'A question in plain words — see what it reads as before it runs',
      icon: 'Sparkles',
      category: 'action',
      keywords: ['search', 'find', 'query', 'question'],
      onSelect: () => {
        closeCommandPalette()
        openSearchPanel()
        useSearchStore.getState().requestAskFocus()
      },
    },
    {
      id: 'search:studio',
      label: 'Open Search Studio',
      description: 'The search opened out over the canvas, with room to work',
      icon: 'Maximize2',
      category: 'action',
      keywords: ['search', 'expand', 'table', 'results', 'recipes'],
      onSelect: () => {
        closeCommandPalette()
        openSearchPanel()
        useSearchStore.getState().setStudioOpen(true)
      },
    },
  ], [closeCommandPalette, openSearchPanel, assistantEnabled])
  // Side panels (EntityDrawer, EdgeDetailPanel, Advanced Search, the
  // hierarchy builder/build rails) are OVERLAYS that reserve canvas space
  // via padding — a change that does NOT resize the observed node cards,
  // so the overlay's ResizeObserver never fires. Without an explicit
  // nudge the lineage marks stay anchored to their pre-panel positions,
  // stranding ghost stubs/edges over empty canvas when a panel opens,
  // closes, or the tree is expanded/collapsed while one is open. Force a
  // redraw on every panel transition, with trailing settle passes so the
  // marks land on the post-animation geometry (panels slide ~300–400ms).
  useEffect(() => {
    const raf = requestAnimationFrame(() =>
      requestAnimationFrame(() => triggerEdgeRedrawRef.current?.()),
    )
    const t1 = setTimeout(() => triggerEdgeRedrawRef.current?.(), 250)
    const t2 = setTimeout(() => triggerEdgeRedrawRef.current?.(), 480)
    return () => { cancelAnimationFrame(raf); clearTimeout(t1); clearTimeout(t2) }
  }, [drawerNodeId, drawerNodeIds, drawerEdge, selectedNodeId, isEdgePanelOpen, search.panelOpen, builderOpen, buildOpen])

  // A relationship the drawer shows was resolved from THIS view's lines. Leaving
  // the view (or this canvas) closes it, trail and all, rather than carrying a
  // snapshot of lines that are no longer drawn into another view.
  useEffect(() => () => {
    const s = useCanvasStore.getState()
    if (s.drawerEdge || s.drawerHistory.entries.some(e => e.kind === 'edge')) s.forceCloseDrawer()
  }, [activeView?.id])

  // ─── Node sort modes ────────────────────────────────────────────────────────
  // Persisted state: view-wide `defaultNodeSortMode` + per-layer `nodeSortMode`
  // overrides (both in referenceLayout). Viewer state: DEVICE-LOCAL per-view
  // overrides in the preferences store, so a read-only viewer's re-sort
  // survives reload without ever writing to the shared view.
  const viewDefaultSortMode = activeReferenceLayout.defaultNodeSortMode ?? 'alpha-asc'
  const activeViewIdForSort = activeView?.id ?? ''
  const persistedSortOverrides = usePreferencesStore(
    (s) => s.viewSortOverrides[activeViewIdForSort],
  )
  const sortOverrides = useMemo<ReadonlyMap<string, LayerNodeSortAlgo>>(
    () => new Map(Object.entries(persistedSortOverrides ?? {})),
    [persistedSortOverrides],
  )
  // Node-ordering kill switch (Admin → Features): hides the sort menu and
  // disables reordering; persisted orders still RENDER (read-only safety).
  const nodeSortingEnabled = useFeature('nodeSortingEnabled')

  // Fit-to-width: intrinsic width from state (scrollWidth lies under the
  // 100/zoom% compensation). Every column counts as open: Fit is the way
  // back to seeing every layer at full width, so what happens to be folded
  // right now does not shrink the run it fits.
  const handleFitToWidth = useCallback(() => {
    const viewport = horizontalScrollRef.current?.clientWidth ?? 0
    setCanvasZoom(computeFitZoom(sortedLayers.length, 0, viewport))
    horizontalScrollRef.current?.scrollTo({ left: 0, behavior: 'smooth' })
  }, [setCanvasZoom, sortedLayers.length])

  useEffect(() => { fitToWidthRef.current = handleFitToWidth }, [handleFitToWidth])

  // A subset view's rows are drawn in the layer whose feed listed them: the server
  // placed them there (as the view's base places them, or by type). Never this
  // canvas's own type rules, nor a loaded container's column. Placed where a
  // session's drags would be, which win at any depth; a subset view has none.
  const subsetView = !!activeView?.search
  // A view made from a query lists its members the same way: each layer pages
  // them from the server's member table, placed where the server placed them.
  // Whatever the preview switch says: switched off, a list view keeps the members it last had.
  const membersFed = !!activeView?.membership && !atRevision
  const fedView = subsetView || membersFed
  // A view made from a query that FOLLOWS another (layout `follow`): a subset of it, its
  // layers that view's as they change there, each member where that view places it — or
  // where someone put it in this view. Like a subset view, nothing is added, built, grouped
  // or reordered in it.
  const followsBase = activeView?.membership?.layout?.kind === 'follow'
  const serverPlaced = subsetView || followsBase
  // Its matches drawn inside the containers its base draws them in: the reader's choice.
  const showWhereTheySit = usePreferencesStore((s) => s.showWhereTheySit) ?? true
  const feedPlacements = useMemo(() => {
    if (!fedView) return null
    const placed = new Map<string, { layerId: string }>()
    for (const n of nodes) {
      if (n.data?.feedLayerId) placed.set(n.id, { layerId: n.data.feedLayerId })
    }
    return placed
  }, [fedView, nodes])

  // Layer assignment: rules, nodesByLayer, displayFlat, displayMap, urnToIdMap, nodeLayerMap
  const { nodesByLayer, displayFlat, displayMap, urnToIdMap, nodeLayerMap, nodeGroupMap, unassignedNodes, promotedAnchors, contractPlacements } = useLayerAssignment({
    nodes, sortedLayers, nodeEdgeFingerprint,
    instanceAssignments: feedPlacements ?? instanceAssignments, effectiveAssignments,
    nodeMap, childMap, parentMap,
    assignments: activeReferenceLayout.assignments,
    entityScope: activeEntityScope,
    defaultNodeSortMode: activeReferenceLayout.defaultNodeSortMode,
    sortOverrides,
    placementSpec,
    placementChains,
    whereTheySit: fedView && showWhereTheySit,
  })
  useEffect(() => { renderedLayerRef.current = nodeLayerMap }, [nodeLayerMap])

  // A move made below the canvas (a row's drop, an anchored column's, the drawer's picker) asks
  // through the move host: the same gates as the menus, what this view draws, and to open the new
  // parent once moved. Registered once; it answers for the latest render through this ref.
  const moveStateRef = useRef({ isDraft, editModeEnabled, draftWritable, serverPlaced, promotedAnchors, sortedLayers, parentMap, dataReach })
  useEffect(() => {
    moveStateRef.current = { isDraft, editModeEnabled, draftWritable, serverPlaced, promotedAnchors, sortedLayers, parentMap, dataReach }
  })
  useEffect(() => registerMoveHost({
    blocked: () => {
      const s = moveStateRef.current
      if (traceWriteLocked()) {
        return { hint: 'A trace is read-only', message: 'A trace is read-only — leave it to move an entity to a different parent.' }
      }
      if (!s.isDraft) return { hint: 'Open a draft to move it', message: 'Switch to a draft to move an entity to a different parent.' }
      if (!s.editModeEnabled) {
        return { hint: 'Editing is turned off', message: 'Editing is turned off for this workspace, so entities can’t be moved. An administrator can turn it back on.' }
      }
      if (!s.draftWritable) {
        return { hint: 'This draft is read-only for you', message: 'This draft is read-only for you — open a draft of your own to move entities.' }
      }
      if (s.serverPlaced) {
        return { hint: 'This view places its own entities', message: 'This view places its entities for you — move them in the view it comes from.' }
      }
      return null
    },
    columnOf: (id) => renderedLayerRef.current.get(id),
    isDrawn: (id) => renderedLayerRef.current.has(id) || moveStateRef.current.promotedAnchors.has(id)
      || moveStateRef.current.sortedLayers.some((l) => l.anchorUrn === id),
    moved: (_childId, parentId) => {
      if (!parentId) return
      // The new parent and the way down to it: the moved entity stays in sight.
      const up = moveStateRef.current.parentMap
      setExpandedNodes((prev) => {
        const next = new Set(prev)
        const seen = new Set<string>()
        for (let at: string | undefined = parentId; at && !seen.has(at); at = up.get(at)) {
          seen.add(at)
          next.add(at)
        }
        return next.size === prev.size ? prev : next
      })
    },
    reach: () => moveStateRef.current.dataReach,
  }), [traceWriteLocked])

  // The orphans panel's "where": the column an entity is drawn in, else where this view would put
  // it — flag on, by the canvas's own spec; off, by the wizard's resolver (its explicit entry, then
  // an open view's rules).
  const orphanPlacer = useMemo(() => (placementSpec ? null
    : buildWizardPlacement(sortedLayers, activeReferenceLayout.assignments, activeEntityScope)),
  [placementSpec, sortedLayers, activeReferenceLayout.assignments, activeEntityScope])
  const orphanLayerOf = useCallback((node: GraphNode) => {
    const drawn = nodeLayerMap.get(urnToIdMap.get(node.urn) ?? node.urn)
    if (drawn) return { layerId: drawn, drawn: true }
    if (placementSpec) {
      const placed = place(placementSpec, node.urn, factsFromGraphNode(node), [])
      return { layerId: isMember(placed) ? placed.layerId ?? undefined : undefined, drawn: false }
    }
    return { layerId: orphanPlacer?.({ urn: node.urn, type: node.entityType }).layerId, drawn: false }
  }, [nodeLayerMap, urnToIdMap, placementSpec, orphanPlacer])

  // An entity PLACED in one column while its parent sits in another (view arrangement only — the
  // data is unchanged): it carries its full path in the data, so it reads as a deliberate placement
  // rather than a stray duplicate. The path's unloaded top is asked of the server once.
  const placementInputs = useMemo(() => {
    const layerName = new Map(sortedLayers.map(l => [l.id, l.name]))
    return {
      parentMap,
      nodeLayerMap,
      facts: (id: string) => {
        const d = nodeMap.get(id)?.data as Record<string, unknown> | undefined
        return d ? { name: String(d.label ?? id), type: String(d.type ?? '') } : undefined
      },
      layerName: (id: string) => layerName.get(id) ?? 'another layer',
      groupOf: (id: string) => nodeGroupMap.get(id),
    }
  }, [parentMap, nodeLayerMap, nodeGroupMap, nodeMap, sortedLayers])
  const placementTops = useMemo(
    () => buildPlacements({ ...placementInputs, ancestry: new Map() }).unknownTops,
    [placementInputs],
  )
  const placementAncestry = usePlacementAncestry(placementTops)
  const placementResult = useMemo(
    () => buildPlacements({ ...placementInputs, ancestry: placementAncestry }),
    [placementInputs, placementAncestry],
  )
  // Flag-on: each says WHY it is apart from its parent — placed by hand, by its own stamp, by a
  // layer rule, inherited from another parent, or caught by the fallback layer.
  const placedApart = useMemo(() => {
    if (!contractPlacements) return placementResult.placements
    const out = new Map<string, PlacementInfo & { reason?: PlacedReason }>()
    placementResult.placements.forEach((info, id) => {
      const source = contractPlacements.get(id)?.source
      const reason: PlacedReason | undefined = source === 'rule' ? 'rule'
        : source === 'stamped' ? 'stamp' : source === 'explicit' ? 'hand'
        : source === 'inherited' || source === 'fallback' ? source : undefined
      out.set(id, reason ? { ...info, reason } : info)
    })
    return out
  }, [placementResult, contractPlacements])
  const placedOut = placementResult.placedOut

  // Live per-layer visual roots for custom-order seeding (ref, not a dep, so the
  // sort handlers keep a stable identity and LayerColumn's memo holds).
  const nodesByLayerRef = useRef(nodesByLayer)
  nodesByLayerRef.current = nodesByLayer

  // A logical group opens when it first appears.
  //
  // Grouping makes `logical:<id>` the ROOT of its members in that layer, and
  // a collapsed root anchors everything beneath it to itself — so lineage
  // between two members of a CLOSED group has no line to draw, and the
  // canvas showed a group card with no lineage at all. Grouping related
  // entities together is the whole reason to build a group, so the default
  // has to be open: a group the user assembled should show what is in it.
  //
  // Once per group id, tracked in a ref, so a deliberate collapse afterwards
  // stays collapsed instead of springing open on the next render.
  const autoOpenedGroupsRef = useRef<Set<string>>(new Set())
  useEffect(() => {
    const unopened: string[] = []
    const open = (id: string) => {
      if (autoOpenedGroupsRef.current.has(id)) return
      autoOpenedGroupsRef.current.add(id)
      unopened.push(id)
    }
    nodesByLayer.forEach((roots) => {
      for (const root of roots) {
        if (root.isLogical) open(root.id)
      }
    })
    // A subset view's containers, at any depth: drawn to show where its matches
    // sit, so open, like a group, until collapsed.
    if (fedView) {
      const stack = [...nodesByLayer.values()].flat()
      while (stack.length > 0) {
        const node = stack.pop()!
        if (node.data.context) open(node.id)
        stack.push(...node.children)
      }
    }
    if (unopened.length === 0) return
    setExpandedNodes((prev) => {
      const next = new Set(prev)
      for (const id of unopened) next.add(id)
      return next
    })
  }, [nodesByLayer, fedView])

  // Live context for resolving a parent's effective child-sort direction inside
  // stable callbacks (refs so loadChildrenSorted keeps ONE identity — a dep on
  // nodeLayerMap would re-mint it every canvas mutation and bust LayerColumn's memo).
  const sortDirectionCtxRef = useRef({
    nodeLayerMap, layers: sortedLayers, overrides: sortOverrides, dflt: viewDefaultSortMode,
  })
  sortDirectionCtxRef.current = {
    nodeLayerMap, layers: sortedLayers, overrides: sortOverrides, dflt: viewDefaultSortMode,
  }

  // Live rendered-tree context for custom-order reordering (refs so the
  // reorder handlers keep ONE identity — LayerColumn is React.memo'd).
  const reorderTreeRef = useRef<ReorderTreeContext>({ displayMap, parentMap, nodesByLayer, nodeLayerMap })
  reorderTreeRef.current = { displayMap, parentMap, nodesByLayer, nodeLayerMap }

  // Refresh the duplicate-subtree wiring ref now that its deps exist (see the
  // ref declaration near the interactions call). Read lazily by onNodesCopied /
  // onNodeDuplicated so each duplicate action sees live layer state.
  duplicateWiringRef.current = {
    nodeLayerMap, sortedLayers, assignEntityToLayer, parentMap, promotedAnchors, setExpandedNodes, currentLayout, persistReferenceLayout,
  }

  // ── NATIVE canvas trace — Trace = the canvas shows the whole flow ──
  // upfront (Lens = interactive investigation; the two coexist). Every
  // trace affordance starts this session; the walk engine fetches to the
  // ends and the OVERLAY (below) draws the result. Nothing is merged into
  // the canvas store, so leaving a trace restores the canvas for free.
  const canvasTrace = useCanvasTraceWalk(provider)
  // Every seed of a bulk trace, as canvas node ids — all of them read as
  // focus nodes, and their number is what tells a column not to centre.
  const traceFocusIdSet = useMemo(
    () => new Set(canvasTrace.tracedUrns.map((u) => urnToIdMap.get(u) ?? u)),
    [canvasTrace.tracedUrns, urnToIdMap],
  )
  const traceActive = canvasTrace.isTracing
  // RENDER-TIME twin of `traceWriteLocked()`, which reads refs and so must not
  // be called during render. `overlay.active` implies `traceActive`, so the
  // session flag alone is the whole window — including the walk, when the
  // columns still show browse and every authoring affordance on them still
  // looks (and, ungated, still is) live.
  const canvasWritable = canEditGraph && !traceActive

  // ── What the canvas WOULD draw, with a layout about to change ──────────────────────────────────
  // A column about to be deleted (Delete layer…'s dialog), or entities about to lose their placement
  // (the entity menu's "Remove from this view"): the canvas's own placement, run on the layout as it
  // would be — so what the dialog or the menu says happens is what the canvas then draws, by parent,
  // type, scope and session drag alike. With nothing about to change it runs on nothing.
  const [deleteColumnFor, setDeleteColumnFor] = useState<string | null>(null)
  const sessionPlaced = feedPlacements ?? instanceAssignments
  // What "Remove from this view" would take out: the entity right-clicked, or the selection it is part of.
  // Keyed by the ids themselves, so the preview runs once per opening, not once per render.
  const menuTarget = interactions.state.contextMenu.isOpen ? interactions.state.contextMenu.target : null
  const removalKey = menuTarget?.type === 'node' && layoutDraft && !traceActive && !serverPlaced
    ? menuSelection(menuTarget.id, selectedNodeIds).filter((id) => displayMap.has(id) && !displayMap.get(id)!.isLogical).join('\n')
    : ''
  const removalIds = useMemo(() => (removalKey ? removalKey.split('\n') : NO_URNS), [removalKey])
  const placementPreview = useMemo(() => {
    const now: NormalizedReferenceLayout = { layers: activeLayers, assignments: activeReferenceLayout.assignments }
    if (deleteColumnFor) {
      return { layout: layerOps.deleteColumn(now, deleteColumnFor), drops: (_id: string, layerId: string) => layerId === deleteColumnFor }
    }
    // Only a placement can be taken away: with none among them, the canvas as it is answers.
    const placed = removalIds.filter((id) => now.assignments[id] || sessionPlaced.has(id))
    if (placed.length === 0) return null
    const out = new Set(placed)
    return { layout: assignmentOps.unassignEntities(now, placed), drops: (id: string) => out.has(id) }
  }, [deleteColumnFor, removalIds, activeLayers, activeReferenceLayout.assignments, sessionPlaced])
  const previewInputs = useMemo(() => {
    if (!placementPreview) return null
    const keep = <T extends { layerId: string }>(placed: ReadonlyMap<string, T>) =>
      new Map([...placed].filter(([id, a]) => !placementPreview.drops(id, a.layerId)))
    return {
      layers: [...placementPreview.layout.layers].sort((a, b) => a.order - b.order),
      session: keep(sessionPlaced),
      backend: keep(effectiveAssignments),
      spec: placementContractOn
        ? compilePlacementSpec({ content: { ...activeView?.content, entityScope: activeEntityScope }, layout: { referenceLayout: placementPreview.layout } })
        : null,
    }
  }, [placementPreview, sessionPlaced, effectiveAssignments, placementContractOn, activeView?.content, activeEntityScope])
  const placedAfter = useLayerAssignment({
    nodes: previewInputs ? nodes : NO_NODES,
    sortedLayers: previewInputs?.layers ?? NO_LAYERS,
    nodeEdgeFingerprint: previewInputs ? nodeEdgeFingerprint : '',
    instanceAssignments: previewInputs?.session ?? NO_PLACED,
    effectiveAssignments: previewInputs?.backend ?? NO_PLACED,
    nodeMap, childMap, parentMap,
    assignments: placementPreview?.layout.assignments ?? NO_ASSIGNMENTS,
    entityScope: activeEntityScope,
    defaultNodeSortMode: activeReferenceLayout.defaultNodeSortMode,
    placementSpec: previewInputs?.spec ?? null,
    placementChains,
  })
  // Connect mode only makes sense on a writable canvas: leaving the draft or
  // starting a trace ends it, rather than leaving a tool on that can't link.
  const connectEngaged = edgeConnect.state.tool || edgeConnect.state.mode === 'armed'
  const setConnectTool = edgeConnect.setTool
  useEffect(() => {
    if (connectEngaged && !canvasWritable) setConnectTool(false)
  }, [connectEngaged, canvasWritable, setConnectTool])
  // Bulk links: the Link panel, the card a drag drops, picking on the canvas.
  const bulkLinkSurface = useBulkLinkStore((s) => s.surface)
  const bulkLinkPicked = useBulkLinkStore((s) => s.picked)
  const bulkLinkDirection = useBulkLinkStore((s) => s.direction)
  const bulkLinkPickingOnCanvas = useBulkLinkStore((s) => s.pickingOnCanvas)
  // The selection a bulk action reads — trace included: a logical group has
  // no urn to walk, so a lone one must not light up Trace.
  const bulkSelection = useMemo(() => selectedNodeIds.filter(isSelectableNode), [selectedNodeIds])
  // Where a click doesn't open an entity's details, the selection bar offers
  // them for one held entity while the drawer is closed.
  const opensDetailsOnSelect = useOpensDetailsOnSelect()
  const offerDetails = !opensDetailsOnSelect && bulkSelection.length === 1 && !entityDrawerOpen && !drawerEdge
  // One layer's settings (LayerSettingsPanel), in the same rail. An entity's or a
  // relationship's own details take the rail back — adjusted while rendering, not
  // in an effect: the two never paint together.
  const [layerSettingsFor, setLayerSettingsFor] = useState<string | null>(null)
  if (layerSettingsFor && (entityDrawerOpen || drawerEdge)) setLayerSettingsFor(null)

  // Several held entities, read — and in a draft edited — as one, in the entity
  // drawer: as selected when it opened.
  const openShared = () => useCanvasStore.getState().openNodesDrawer(bulkSelection)
  const bulkSelectionCount = bulkSelection.length
  // The server refuses trace requests when this is off; the header hides its
  // Trace and Focus for it, and the SelectionBar follows suit.
  // …and a trace reads the graph as it is now: off over a past revision too.
  const traceEnabled = useFeature('traceEnabled') && !atRevision
  // Closes itself when the canvas or the selection stops allowing it.
  useEffect(() => {
    if (bulkLinkSurface && (!canvasWritable || bulkSelectionCount < 2)) useBulkLinkStore.getState().close()
  }, [bulkLinkSurface, canvasWritable, bulkSelectionCount])
  useEffect(() => () => useBulkLinkStore.getState().close(), [])
  // While picking on the canvas, a click adds a card to the other side (or
  // takes it off) instead of changing the selection.
  const handleRowSelect = useCallback((id: string, multi?: boolean) => {
    const bulk = useBulkLinkStore.getState()
    if (bulk.surface && bulk.pickingOnCanvas) {
      if (isSelectableNode(id) && !useCanvasStore.getState().selectedNodeIds.includes(id)) bulk.togglePicked(id)
      return
    }
    selectNode(id, multi)
  }, [selectNode])
  const stageBulkLinks = useCallback((pairs: LinkPair[], edgeType: string) => {
    // Judged by the view's own ontology — the one the preview used.
    const outcome = interactions.stageEdgeCreateMany(pairs, edgeType, {
      relationshipTypes,
      containmentEdgeTypes,
      entityTypes: schemaEntityTypes,
    })
    if (outcome.staged > 0) {
      useNotificationStore.getState().add({
        type: 'success',
        message: `Added ${outcome.staged.toLocaleString()} ${outcome.staged === 1 ? 'link' : 'links'} to your draft — save when you're done.`,
      })
    }
    return outcome
  }, [interactions, relationshipTypes, containmentEdgeTypes, schemaEntityTypes])
  // Mid-drag, what dropping on the card under the pointer would do. Recomputed
  // per card hovered, never per pointer move.
  const dragHoverId = edgeConnect.state.mode === 'dragging' ? edgeConnect.state.hoverId : null
  const dragSourceIds = edgeConnect.state.sourceIds
  const dragHint = useMemo(() => {
    if (!dragHoverId || dragSourceIds.length === 0) return null
    const typeOf = new Map<string, string>()
    for (const n of useCanvasStore.getState().nodes) {
      const t = n.data?.type as string | undefined
      if (t) typeOf.set(n.id, t)
    }
    const sel = useCanvasStore.getState().selectedNodeIds.filter(isSelectableNode)
    // One card onto a selected card links it into the whole selection.
    const targets = dragSourceIds.length === 1 && sel.length > 1 && sel.includes(dragHoverId) && !sel.includes(dragSourceIds[0])
      ? sel
      : [dragHoverId]
    return dropVerdict(dragSourceIds, targets, {
      typeOf: (id) => typeOf.get(id) ?? null,
      relationshipTypes,
      containmentEdgeTypes,
      entityTypes: schemaEntityTypes,
      existingEdges: useCanvasStore.getState().edges,
    })
  }, [dragHoverId, dragSourceIds, relationshipTypes, containmentEdgeTypes, schemaEntityTypes])
  // Armed (click-to-connect): the same verdict, asked by the overlay once per
  // card hovered — the pointer itself never passes through the canvas's state.
  const armedSourceIds = edgeConnect.state.mode === 'armed' ? edgeConnect.state.sourceIds : EMPTY_IDS
  const connectHintFor = useCallback((hoverId: string) => {
    if (armedSourceIds.length === 0) return null
    const typeOf = new Map<string, string>()
    for (const n of useCanvasStore.getState().nodes) {
      const t = n.data?.type as string | undefined
      if (t) typeOf.set(n.id, t)
    }
    const sel = useCanvasStore.getState().selectedNodeIds.filter(isSelectableNode)
    const targets = armedSourceIds.length === 1 && sel.length > 1 && sel.includes(hoverId) && !sel.includes(armedSourceIds[0])
      ? sel
      : [hoverId]
    return dropVerdict(armedSourceIds, targets, {
      typeOf: (id) => typeOf.get(id) ?? null,
      relationshipTypes,
      containmentEdgeTypes,
      entityTypes: schemaEntityTypes,
      existingEdges: useCanvasStore.getState().edges,
    })
  }, [armedSourceIds, relationshipTypes, containmentEdgeTypes, schemaEntityTypes])
  const traceModel = canvasTrace.walkEntry?.model ?? null
  // A SHARED TRACE (`?trace=…`) — decoded once during the first render, so
  // the trace opens on the shared picture with no un-restored flash, and so
  // every piece of state below can simply START there rather than being set
  // into place by an effect. A malformed token decodes to null and the view
  // opens normally: a link arrives from outside and must never be able to
  // break the canvas.
  const [initialTraceShare] = useState(() => {
    // A trace reads the graph as it is now: a link's is not opened over a past revision.
    const raw = atRevision ? null : new URLSearchParams(window.location.search).get('trace')
    return raw ? decodeTraceShare(raw) : null
  })
  // Direction visibility — the dock's upstream/downstream toggles. Reset
  // on every trace start so a new trace always opens with the whole flow;
  // a shared link starts on the sides its sender was reading.
  const [traceShowUpstream, setTraceShowUpstream] = useState(initialTraceShare?.up ?? true)
  const [traceShowDownstream, setTraceShowDownstream] = useState(initialTraceShare?.down ?? true)
  // Hop-depth limits — VIEW-side (the walk fetched everything; ≥ the
  // walk's own fetch depth means unlimited). Reset on trace start, to the
  // reader's default (My preferences, or the depth control's "Make this my
  // default"); a shared link opens on its sender's.
  const [traceDepthUp, setTraceDepthUp] = useState(
    () => initialTraceShare?.depthUp ?? openingTraceDepth().up)
  const [traceDepthDown, setTraceDepthDown] = useState(
    () => initialTraceShare?.depthDown ?? openingTraceDepth().down)

  // THE TRACE OVERLAY. Everything a trace draws — lanes, cards, counts,
  // wires — is a pure function of (walk model, this view's placement,
  // the reader's own expansion). The placement chain is the SAME one
  // useLayerAssignment resolves the browse canvas with, so an overlay card
  // anchors exactly where the canvas behind it would place the same node.
  const branchCreatedUrns = useBranchCreatedDelta()
  const viewIsCurated = activeEntityScope === 'curated'
  const overlayPlacement = useMemo(() => ({
    backendAssignments: new Map(
      [...effectiveAssignments].map(([nodeId, a]) => [nodeId, a.layerId] as const),
    ),
    unassignedFallbackLayerId: viewIsCurated
      ? undefined
      : sortedLayers.find(l => l.showUnassigned === true)?.id,
    branchCreatedUrns,
    ...(placementSpec ? { spec: placementSpec } : {}),
  }), [effectiveAssignments, viewIsCurated, sortedLayers, branchCreatedUrns, placementSpec])
  const overlay = useTraceOverlay({
    model: traceModel,
    focusUrn: canvasTrace.tracedUrn,
    // A combined trace draws every seed as a focus, keyed by the first.
    focusUrns: canvasTrace.tracedUrns,
    layers: sortedLayers,
    assignments: activeReferenceLayout.assignments,
    viewIsCurated,
    showUpstream: traceShowUpstream,
    showDownstream: traceShowDownstream,
    depthUp: traceDepthUp,
    depthDown: traceDepthDown,
    placement: overlayPlacement,
  })
  // Read by the interaction callbacks (toggle, reveal, the write guards),
  // which must keep ONE identity — the overlay object is re-made every
  // render, so depending on it would re-mint them and bust LayerColumn's
  // memo. Assigned in an effect, not during render: those callbacks only
  // ever fire after commit, and a render-time ref write blocks the compiler
  // from preserving the surrounding memoization.
  const canvasTraceRef = useRef(canvasTrace)
  // The live trace VIEW, for the debounced history writer: a timer closure
  // captured when the reader opened a card would otherwise record whatever
  // was true 250 ms ago.
  const traceViewParamsRef = useRef({
    showUpstream: traceShowUpstream, showDownstream: traceShowDownstream,
    depthUp: traceDepthUp, depthDown: traceDepthDown,
  })
  useEffect(() => {
    overlayRef.current = overlay
    canvasTraceRef.current = canvasTrace
    traceViewParamsRef.current = {
      showUpstream: traceShowUpstream, showDownstream: traceShowDownstream,
      depthUp: traceDepthUp, depthDown: traceDepthDown,
    }
    // Keeps the lock honest in both directions — notably it CLEARS on exit,
    // and it re-arms for a trace started anywhere other than `beginTrace`.
    traceSessionRef.current = canvasTrace.isTracing
  })

  // ── Trace history — browser-style back/forward over this user's traces
  // in THIS view, persisted to localStorage (per user, per view; capped).
  // Entries record the focal AND how it was viewed (direction + depths),
  // so back restores the trace as the user left it. Session cache makes
  // restores instant while the canvas stays mounted; across sessions a
  // restore refetches like any trace.
  const authUserId = useAuthStore((s) => s.user?.id ?? 'anon')
  const traceHistoryKey = `nx:trace-history:v1:${authUserId}:${activeView?.id ?? 'no-view'}`
  const [traceHistory, setTraceHistory] = useState<TraceHistoryStack>(() => {
    const stored = hydrateTraceHistory(typeof localStorage === 'undefined' ? null : localStorage.getItem(traceHistoryKey))
    // The shared trace joins the recipient's own history, so it survives the
    // param strip below: after a reload it is one click away in the launcher
    // rather than gone with the URL.
    return initialTraceShare
      ? pushTraceFocal(stored, {
          urn: initialTraceShare.urn,
          ...(initialTraceShare.v === 2 ? { urns: initialTraceShare.urns } : {}),
          focusId: initialTraceShare.urn,
          view: {
            showUpstream: initialTraceShare.up,
            showDownstream: initialTraceShare.down,
            depthUp: initialTraceShare.depthUp,
            depthDown: initialTraceShare.depthDown,
            traceExpansion: initialTraceShare.open,
          },
          timestamp: Date.now(),
        })
      : stored
  })
  // Re-hydrate when the user/view (and so the key) changes.
  const traceHistoryKeyRef = useRef(traceHistoryKey)
  useEffect(() => {
    if (traceHistoryKeyRef.current === traceHistoryKey) return
    traceHistoryKeyRef.current = traceHistoryKey
    setTraceHistory(hydrateTraceHistory(localStorage.getItem(traceHistoryKey)))
  }, [traceHistoryKey])
  // Persist on every change (last-write-wins across tabs — history is a
  // convenience, never a source of truth).
  useEffect(() => {
    try {
      localStorage.setItem(traceHistoryKeyRef.current, serializeTraceHistory(traceHistory))
    } catch { /* storage full/blocked — history stays in-memory */ }
  }, [traceHistory])
  // The pending expansion record (see `recordTraceExpansionSoon` below).
  // Declared up here because every path that CHANGES THE FOCAL has to cancel
  // it first: a flush scheduled by the trace being left would otherwise land
  // on the entry being opened.
  const expansionRecordRef = useRef<{ timer: ReturnType<typeof setTimeout>; forFocus: string } | null>(null)
  const cancelExpansionRecord = useCallback(() => {
    if (expansionRecordRef.current) clearTimeout(expansionRecordRef.current.timer)
    expansionRecordRef.current = null
  }, [])

  // Every view-param change while tracing is recorded on the CURRENT
  // history entry, so back/forward restore the trace as it was left.
  // Called from the setters' own event paths (never an effect).
  // Reads the live view off refs rather than deps, which is what lets it be
  // called from a TIMER (the expansion recorder below) and keeps it out of
  // the dock adapter's dependency list.
  const recordTraceView = useCallback((partial: Partial<{ showUpstream: boolean; showDownstream: boolean; depthUp: number; depthDown: number }>) => {
    const live = traceViewParamsRef.current
    setTraceHistory(h => {
      const cur = currentTraceEntry(h)
      // The SAME trace is the same seed set: a combined trace sharing its
      // first seed with this entry is a different trace.
      if (!cur || traceSeedKey(traceEntrySeeds(cur)) !== traceSeedKey(canvasTraceRef.current.tracedUrns)) return h
      return updateCurrentTraceView(h, {
        showUpstream: partial.showUpstream ?? live.showUpstream,
        showDownstream: partial.showDownstream ?? live.showDownstream,
        depthUp: partial.depthUp ?? live.depthUp,
        depthDown: partial.depthDown ?? live.depthDown,
        // The picture, always — `updateCurrentTraceView` REPLACES the view,
        // so omitting it would erase the reader's expansion every time they
        // touched a direction arrow.
        traceExpansion: [...(overlayRef.current?.traceExpansion ?? [])],
      })
    })
  }, [])

  // Write a pending record NOW. Every navigation calls this first: the timer
  // is 250 ms behind the click and the reader is faster than that, so a card
  // opened just before Back would otherwise be dropped on the floor. Only
  // for the focus it was scheduled for — the record describes THAT trace.
  const flushExpansionRecord = useCallback(() => {
    const pending = expansionRecordRef.current
    cancelExpansionRecord()
    if (pending && traceSeedKey(canvasTraceRef.current.tracedUrns) === pending.forFocus) recordTraceView({})
  }, [cancelExpansionRecord, recordTraceView])

  // Low-level entry shared by fresh traces and history restores. A trace
  // with the flow overlay off is a contradiction — tracing IS asking to
  // see the flow — and entering one collapses the sticky drawer once, so
  // the flow opens unobstructed (clicking a node re-opens it as usual).
  const beginTrace = useCallback((urn: string | readonly string[]) => {
    setShowLineageFlow(true)
    useCanvasStore.getState().closeNodeDrawer()
    // Lock writes NOW, not on the next commit: the reader can click a browse
    // chevron between pressing Trace and the walk's first wave.
    traceSessionRef.current = true
    // Drop every child page still in flight. It was requested for the browse
    // canvas, and letting it resolve mid-trace would addGraph into the store
    // behind the overlay — a write the trace cannot undo on exit.
    const hydration = childLoadRef.current
    if (hydration) {
      for (const id of hydration.loadingNodes) {
        hydration.cancel(id)
      }
    }
    canvasTrace.start(urn)
  }, [canvasTrace])
  // The overlay's seed is keyed by the PRIMARY seed, so that dropping a seed
  // keeps the reader's picture (`removeTraceSeed`). A different seed SET on
  // the same primary is a different trace, though, and opens as one — not
  // with whatever the last trace had open or shut.
  const reseedForSeedSet = useCallback((urns: readonly string[]) => {
    const onScreen = canvasTraceRef.current.tracedUrns
    if (onScreen[0] === urns[0] && traceSeedKey(onScreen) !== traceSeedKey(urns)) overlayRef.current?.exit()
  }, [])

  // `direction` presets the VIEW (the dock's ↑/⇅/↓ mode — Root Cause /
  // Impact / Full Lineage); the walk itself always fetches both ways, so
  // switching mode afterwards is instant. Re-tracing the SAME node with
  // a different direction just flips the view — the walk cache stays,
  // and the history records ONE entry per focal (the flip updates it).
  const startCanvasTrace = useCallback((
    nodeId: string | readonly string[],
    direction: 'up' | 'down' | 'both' = 'both',
    // Hops to show the way(s) traced; the reader's default when not given (the assistant's ask).
    depth?: number,
  ) => {
    // A trace takes the canvas over and closes the drawer: a drawer move, held — whole — while
    // the drawer has edits not staged yet.
    useCanvasStore.getState().requestDrawerMove(() => {
      // A bulk trace walks every selected entity and the overlay draws their
      // UNION. The history entry and the "already tracing this" check are
      // about that whole SEED SET; re-centring follows the FIRST seed — which
      // for an ordinary one-entity trace is the only one, and nothing changes.
      const selected = typeof nodeId === 'string' ? [nodeId] : [...nodeId]
      if (selected.length === 0) return
      // The walk takes the first MAX_TRACE_SEEDS; say so rather than let the
      // rest silently fall off the picture.
      const nodeIds = selected.slice(0, MAX_TRACE_SEEDS)
      if (selected.length > nodeIds.length) {
        useNotificationStore.getState().add({
          type: 'warning',
          message: `Tracing the first ${MAX_TRACE_SEEDS} of ${selected.length.toLocaleString()} selected entities.`,
        })
      }
      const urns = nodeIds.map(id => displayMap.get(id)?.urn ?? id)
      const urn = urns[0]!
      const hops = depth === undefined ? null : Math.max(0, Math.min(FULL_WALK_INITIAL_DEPTH, Math.round(depth)))
      const view = {
        showUpstream: direction !== 'down',
        showDownstream: direction !== 'up',
        depthUp: hops !== null && direction !== 'down' ? hops : openingTraceDepth().up,
        depthDown: hops !== null && direction !== 'up' ? hops : openingTraceDepth().down,
        // Re-pressing Trace on the focal already on screen does NOT re-seed the
        // overlay, so recording an empty picture here would leave the entry
        // describing a trace nobody is looking at. A genuinely new focal has no
        // picture yet: empty means "as it opens", and the seed decides.
        traceExpansion: traceSeedKey(canvasTraceRef.current.tracedUrns) === traceSeedKey(urns)
          ? [...(overlayRef.current?.traceExpansion ?? [])]
          : [],
      }
      setTraceShowUpstream(view.showUpstream)
      setTraceShowDownstream(view.showDownstream)
      setTraceDepthUp(view.depthUp)
      setTraceDepthDown(view.depthDown)
      // Same reason as `traceHistoryGo`: the entry being left keeps its picture.
      flushExpansionRecord()
      setTraceHistory(h => pushTraceFocal(h, {
        urn, ...(urns.length > 1 ? { urns } : {}), focusId: nodeIds[0]!, view, timestamp: Date.now(),
      }))
      reseedForSeedSet(urns)
      beginTrace(urns)
    })
  }, [displayMap, beginTrace, flushExpansionRecord, reseedForSeedSet])

  // History restore: the entry's own view params, no push (back/forward
  // move the cursor, they never rewrite the trail).
  const restoreTraceEntry = useCallback((entry: TraceHistoryEntryRecord) => {
    // Its one caller, `traceHistoryGo`, has already flushed any pending
    // record onto the entry being LEFT — which is why nothing is cancelled
    // here: a bare cancel would drop the reader's picture instead of keeping
    // it, and the flush leaves nothing armed to land on this entry.
    setTraceShowUpstream(entry.view.showUpstream)
    setTraceShowDownstream(entry.view.showDownstream)
    // ONE DEPTH RULE, even for history written under the old 100-hop control.
    setTraceDepthUp(Math.min(entry.view.depthUp, FULL_WALK_INITIAL_DEPTH))
    setTraceDepthDown(Math.min(entry.view.depthDown, FULL_WALK_INITIAL_DEPTH))
    // Before the restore below, which a re-seed would otherwise wipe.
    reseedForSeedSet(traceEntrySeeds(entry))
    // THE PICTURE, not just the focus. Empty means "as the trace opened", so
    // the overlay's own seed is the right answer and restoring nothing is how
    // it gets to run — see traceHistoryStack's note on the empty expansion.
    if (entry.view.traceExpansion.length > 0) {
      overlayRef.current?.restoreExpansion(entry.urn, entry.view.traceExpansion)
    }
    // A combined entry re-traces its whole seed set.
    beginTrace(traceEntrySeeds(entry))
  }, [beginTrace, reseedForSeedSet])
  // OPENING A SHARED TRACE. Everything the link carries is already in place
  // — the direction, the depths and the history entry all START there — so
  // what is left is to actually run it, once, and to restore the picture the
  // sender had open. The overlay owns expansion, so this cannot be a state
  // initializer like the rest.
  const sharedTraceStarted = useRef(false)
  useEffect(() => {
    if (!initialTraceShare || sharedTraceStarted.current) return
    sharedTraceStarted.current = true
    if (initialTraceShare.open.length > 0) {
      overlayRef.current?.restoreExpansion(initialTraceShare.urn, initialTraceShare.open)
    }
    // A combined link traces its whole seed set.
    beginTrace(traceEntrySeeds(initialTraceShare))
  }, [initialTraceShare, beginTrace])

  const traceHistoryGo = useCallback((next: TraceHistoryStack) => {
    if (next === traceHistory) return
    // A toggle inside the debounce window belongs to the entry the reader is
    // LEAVING, so it is written while the cursor is still on it and only then
    // does the cursor move. TWO QUEUED UPDATERS, applied in order: the cursor
    // move has to ride on the recorded stack, because `next` was computed
    // from the pre-flush one and setting it as a value would discard the
    // record it never saw.
    flushExpansionRecord()
    setTraceHistory(h => traceHistoryJump(h, next.cursor))
    const entry = currentTraceEntry(next)
    if (entry) restoreTraceEntry(entry)
  }, [traceHistory, restoreTraceEntry, flushExpansionRecord])
  const traceBack = useCallback(() => traceHistoryGo(traceHistoryBack(traceHistory)), [traceHistoryGo, traceHistory])
  const traceForward = useCallback(() => traceHistoryGo(traceHistoryForward(traceHistory)), [traceHistoryGo, traceHistory])

  // WHAT THE READER HAS OPEN, on a trailing edge. The timer reads the
  // expansion at FIRE time, so it records where the reader ended up rather
  // than every level they passed through on the way.
  const recordTraceExpansionSoon = useCallback(() => {
    // Keyed on the seed SET, like the history entry it writes to.
    const forFocus = traceSeedKey(canvasTraceRef.current.tracedUrns)
    if (!forFocus) return
    cancelExpansionRecord()
    expansionRecordRef.current = {
      forFocus,
      timer: setTimeout(() => {
        expansionRecordRef.current = null
        // Back pressed between the toggle and the flush: the picture on
        // screen now belongs to the entry the reader moved TO, and writing
        // it here would overwrite the one they just came back to.
        if (traceSeedKey(canvasTraceRef.current.tracedUrns) === forFocus) recordTraceView({})
      }, TRACE_EXPANSION_RECORD_MS),
    }
  }, [cancelExpansionRecord, recordTraceView])
  useEffect(() => cancelExpansionRecord, [cancelExpansionRecord])
  // Stable identity (refs, not deps) so the ESC listener below attaches
  // once per trace rather than once per render.
  const exitCanvasTrace = useCallback(() => {
    overlayRef.current?.exit()
    canvasTraceRef.current.exit()
    resetAllCircuitBreakers()
  }, [])
  // DROP ONE SEED of a combined trace. Narrowing is not a new trace: no
  // re-walk (the other seeds' walks are in hand), and the history entry on
  // screen is rewritten in place — after the reader's pending picture has
  // been recorded against the seed set it was taken of. The last seed out is
  // leaving the trace.
  const removeTraceSeed = useCallback((urn: string) => {
    const seeds = canvasTraceRef.current.tracedUrns
    const remaining = seeds.filter(u => u !== urn)
    if (remaining.length === seeds.length) return
    if (remaining.length === 0) { exitCanvasTrace(); return }
    flushExpansionRecord()
    const onScreen = traceSeedKey(seeds)
    setTraceHistory(h => {
      const cur = currentTraceEntry(h)
      return cur && traceSeedKey(traceEntrySeeds(cur)) === onScreen
        ? updateCurrentTraceSeeds(h, remaining, u => urnToIdMap.get(u) ?? u)
        : h
    })
    canvasTraceRef.current.removeSeed(urn)
  }, [exitCanvasTrace, flushExpansionRecord, urnToIdMap])
  // ADD SEEDS to the trace on screen — removeTraceSeed's other half. Not a new
  // trace either: the seeds already walked stay in hand and only the new ones
  // are walked, the picture stays, and the history entry on screen is
  // rewritten in place rather than pushed (Back still returns to the trace
  // before this one). Capped at MAX_TRACE_SEEDS by the caller, which says so.
  const addTraceSeeds = useCallback((urns: readonly string[]) => {
    const seeds = canvasTraceRef.current.tracedUrns
    const next = [...seeds, ...urns.filter(u => !seeds.includes(u))].slice(0, MAX_TRACE_SEEDS)
    if (next.length === seeds.length || seeds.length === 0) return
    flushExpansionRecord()
    const onScreen = traceSeedKey(seeds)
    setTraceHistory(h => {
      const cur = currentTraceEntry(h)
      return cur && traceSeedKey(traceEntrySeeds(cur)) === onScreen
        ? updateCurrentTraceSeeds(h, next, u => urnToIdMap.get(u) ?? u)
        : h
    })
    canvasTraceRef.current.start(next)
  }, [flushExpansionRecord, urnToIdMap])
  /** What adding these entities to the trace on screen would add — the ones it
   *  does not start from already — and, when they don't all fit, why not. */
  const traceAddition = useCallback(
    (ids: readonly string[]) => traceSeedAddition(canvasTrace.tracedUrns, ids.map(id => displayMap.get(id)?.urn ?? id)),
    [canvasTrace.tracedUrns, displayMap],
  )
  // Forward-declared refs, for hooks that fire earlier in render order.
  // Assigned in an effect (not render) — the interaction callbacks that
  // read them only fire after commit, and a render-time ref write blocks
  // the compiler from preserving the surrounding memoization.
  useEffect(() => {
    startTraceRef.current = startCanvasTrace
    toggleTraceRef.current = startCanvasTrace
  }, [startCanvasTrace])
  // What the canvas renders while a trace is on: the overlay's lanes, as
  // the HierarchyNode trees LayerColumn already knows how to draw. The
  // lanes hold ONLY the visible tree (a closed card emits no children), so
  // this is the whole picture — no filtering step downstream.
  //
  // Direction toggles and hop-depth limits narrow WHAT RENDERS, never what
  // was walked: they are inputs to the view model, so "2 up / 3 down"
  // answers instantly with no refetch.
  const traceRender = useMemo(
    () => (overlay.view ? lanesToRenderTrees(overlay.view.lanes) : null),
    [overlay.view],
  )

  // WHAT THE CANVAS IS DRAWING THAT THE STORE DOES NOT HOLD. The walk's
  // nodes are canvas-shaped already (`toCanvasNode`), they are simply not in
  // the store — by design, so leaving a trace costs nothing. The entity
  // drawer asks the store first and this second, which is what lets a reader
  // click any partner card and read what it is.
  const traceNodeIndex = useMemo(() => {
    if (!traceModel) return null
    const index = new Map<string, LineageNode>()
    for (const node of traceModel.nodes) index.set(node.id, node)
    return index
  }, [traceModel])
  const resolveTraceNode = useCallback(
    (id: string): LineageNode | null => traceNodeIndex?.get(id) ?? null,
    [traceNodeIndex],
  )

  // Expansion in trace mode is the OVERLAY's, never the canvas's — which
  // is why exiting restores the reader's own browse expansion for free.
  const expandedForRender = traceRender
    ? (overlay.traceExpansion as Set<string>)
    : expandedNodes

  // The flow-direction picture for LineageFlowOverlay — the SAME styling
  // contract the legacy trace drove (cyan upstream, amber downstream,
  // focus glow, non-participants dimmed), synthesized from the walk model.
  const nativeTraceResult = useMemo(() => {
    if (!overlay.active || !traceModel) return null
    const toIds = (urns: ReadonlySet<string>) => {
      const s = new Set<string>()
      for (const u of urns) s.add(urnToIdMap.get(u) ?? u)
      return s
    }
    return {
      upstreamNodes: toIds(traceModel.upstreamUrns),
      downstreamNodes: toIds(traceModel.downstreamUrns),
      focusId: canvasTrace.tracedUrn ? (urnToIdMap.get(canvasTrace.tracedUrn) ?? canvasTrace.tracedUrn) : null,
      // Every seed's wires read as focus wires, not just the first's.
      focusIds: traceFocusIdSet,
    }
  }, [overlay.active, traceModel, canvasTrace.tracedUrn, urnToIdMap, traceFocusIdSet])

  const traceParticipants = useMemo(() => {
    const upstream: Array<{ urn: string; label: string }> = []
    const downstream: Array<{ urn: string; label: string }> = []
    if (traceActive && traceModel) {
      for (const n of traceModel.nodes) {
        const entry = { urn: n.urn, label: n.displayName ?? n.urn }
        if (traceModel.upstreamUrns.has(n.urn)) upstream.push(entry)
        else if (traceModel.downstreamUrns.has(n.urn)) downstream.push(entry)
      }
    }
    return { upstream, downstream }
  }, [traceActive, traceModel])

  // The REAL TraceBottomDock, driven by the native walk: an adapter shaped
  // as UseUnifiedTraceResult. The dormant legacy hook supplies every field
  // the dock family may touch; the native walk overrides the live ones.
  // Notably: "Reduce depth & retrace" (the truncation notice's action)
  // maps to continuing the walk — the closure engine's equivalent.
  const tracedNodeId = canvasTrace.tracedUrn
    ? (urnToIdMap.get(canvasTrace.tracedUrn) ?? canvasTrace.tracedUrn)
    : null
  // A HISTORY OUTLIVES THE PAGE, so it cannot be labelled from what the page
  // has loaded (2026-08-22). After a reload the canvas holds its lane roots
  // and nothing else, and the launcher read URN tails —
  // `intermediate_t2_17d10688` — that turned into names later, if and when
  // the reader happened to expand the container each entity lives in. What
  // the canvas cannot name, the data source answers: one batched lookup for
  // the unnamed urns, each asked at most once.
  const unnamedHistoryUrns = useMemo(() => (
    traceHistory.entries
      .filter(e => !(displayMap.get(urnToIdMap.get(e.urn) ?? e.focusId)?.name || displayMap.get(e.focusId)?.name))
      .map(e => e.urn)
  ), [traceHistory, displayMap, urnToIdMap])
  const historyNames = useResolvedNames(unnamedHistoryUrns, provider)
  /** One name per entry: the canvas first (it is already showing that name),
   *  the data source for everything else, and the urn tail only when neither
   *  has anything. Both the launcher and the dock's Recent list read it. */
  const historyLabels = useMemo(() => new Map<string, string>(
    traceHistory.entries.map(entry => [
      entry.urn,
      displayMap.get(urnToIdMap.get(entry.urn) ?? entry.focusId)?.name
        || displayMap.get(entry.focusId)?.name
        || historyNames.get(entry.urn)
        || entry.urn.split(/[:/]/).pop()
        || entry.urn,
    ]),
  ), [traceHistory, displayMap, urnToIdMap, historyNames])
  /** A combined entry is named by its first seed and how many ride with it —
   *  it restores all of them, and must not read as the first one alone. */
  const historyEntryLabel = useCallback((e: TraceHistoryEntryRecord) => {
    const name = historyLabels.get(e.urn) ?? e.urn
    const seeds = traceEntrySeeds(e).length
    return seeds > 1 ? `${name} + ${seeds - 1} more` : name
  }, [historyLabels])
  // Launcher entries for the header's "pick up where you left off"
  // panel: resolved labels, direction mode, STACK index (newest first).
  const headerTraceHistory = useMemo(() => (
    traceHistory.entries.map((e, i) => ({
      index: i,
      label: historyEntryLabel(e),
      mode: (e.view.showUpstream && e.view.showDownstream ? 'both' : e.view.showUpstream ? 'up' : 'down') as 'up' | 'down' | 'both',
      timestamp: e.timestamp,
      shareable: true,
    })).reverse()
  ), [traceHistory, historyEntryLabel])
  // PICKING AN ENTRY IS NOT BACK/FORWARD. `traceHistoryGo` is the cursor
  // walk, where "the cursor is already there" rightly means there is nothing
  // to do — but a click on a row is a request to be looking at that trace,
  // and after a reload the cursor sits on the newest entry with no trace on
  // screen at all. That row did nothing when clicked; it is the likeliest
  // row in the list.
  const resumeTraceHistory = useCallback((index: number) => {
    const entry = traceHistory.entries[index]
    if (!entry) return
    flushExpansionRecord()
    setTraceHistory(h => traceHistoryJump(h, index))
    restoreTraceEntry(entry)
  }, [traceHistory, flushExpansionRecord, restoreTraceEntry])
  // A ROW OF THE LAUNCHER IS A FINDING TOO, so it can be handed over without
  // being opened first. Built on the click that asks for one — encoding all
  // fifty tokens on every render would be work nobody asked for. The depth
  // clamp is `restoreTraceEntry`'s own ONE DEPTH RULE: an entry written under
  // the old 100-hop control would otherwise encode a depth the decoder is
  // right to refuse, and the link would quietly do nothing.
  const traceHistoryLink = useCallback((index: number): string | null => {
    const entry = traceHistory.entries[index]
    if (!entry) return null
    return buildTraceShareLink({
      urn: entry.urn,
      urns: traceEntrySeeds(entry),
      label: historyLabels.get(entry.urn),
      up: entry.view.showUpstream,
      down: entry.view.showDownstream,
      depthUp: Math.min(entry.view.depthUp, FULL_WALK_INITIAL_DEPTH),
      depthDown: Math.min(entry.view.depthDown, FULL_WALK_INITIAL_DEPTH),
      open: entry.view.traceExpansion,
    }, window.location.href).url
  }, [traceHistory, historyLabels])
  const clearTraceHistory = useCallback(() => setTraceHistory(emptyTraceHistory()), [])

  // Legacy-shaped history entries for the dock's Recent popover.
  const dockHistoryEntries = useMemo(() => [...traceHistory.entries].reverse().map(e => ({
    focusId: e.focusId,
    focusUrn: e.urn,
    // Same name the launcher shows, resolved the same way — the dock's
    // Recent list printed the whole urn when the canvas could not name it.
    label: historyEntryLabel(e),
    timestamp: e.timestamp,
    config: { ...trace.config, upstreamDepth: e.view.depthUp, downstreamDepth: e.view.depthDown },
  })), [traceHistory, trace.config, historyEntryLabel])
  // THE TRACED ENTITY'S NAME, resolved once for everything that says it.
  // The canvas can only name what it has loaded, and a trace opened from a
  // shared link is routinely on something the recipient has never expanded —
  // so the walk model answers next, then the link's own label (all anyone
  // has during the seconds the walk is out), then the urn tail.
  // Every seed of a combined trace is named the same way, for the dock's list.
  const traceSeeds = useMemo<TraceSeed[]>(() => canvasTrace.tracedUrns.map((urn) => {
    const node = displayMap.get(urnToIdMap.get(urn) ?? urn)
    const walked = traceNodeIndex?.get(urn)?.data as { label?: string; type?: string } | undefined
    return {
      urn,
      label: node?.name
        || walked?.label
        || (initialTraceShare?.urn === urn ? initialTraceShare.label : undefined)
        || urn.split(/[:/]/).pop()
        || urn,
      typeId: node?.typeId || walked?.type || undefined,
    }
  }), [canvasTrace.tracedUrns, displayMap, urnToIdMap, traceNodeIndex, initialTraceShare])
  // A COMBINED trace has no one name: it is "N entities".
  const combinedTrace = traceSeeds.length > 1
  const tracedLabel = combinedTrace ? `${traceSeeds.length} entities` : (traceSeeds[0]?.label ?? null)

  // WHAT THE SHARE CONTROL OFFERS. Built from what is on screen right now:
  // the focus and its name, the sides being read, the hop limits, and the
  // cards that are open. `buildLink` is called on click, so the link is
  // always the trace as it stands rather than as it stood when the popover
  // opened. `lens` is dropped from the URL — one link, one thing to open.
  // A combined trace carries every seed, so the recipient traces the whole
  // picture; the label travels for the first seed, which the link opens on.
  const traceShare = useMemo<TraceShareSummary | undefined>(() => {
    const urn = canvasTrace.tracedUrn
    if (!traceActive || !urn || !tracedLabel) return undefined
    const urns = canvasTrace.tracedUrns
    const open = [...(overlay.traceExpansion ?? [])] as string[]
    return {
      label: tracedLabel,
      direction: traceShowUpstream && traceShowDownstream ? 'both' : traceShowUpstream ? 'up' : 'down',
      depthUp: traceDepthUp,
      depthDown: traceDepthDown,
      openCards: open.length,
      buildLink: (includePicture: boolean) => buildTraceShareLink({
        urn,
        urns,
        label: traceSeeds[0]?.label,
        up: traceShowUpstream,
        down: traceShowDownstream,
        depthUp: traceDepthUp,
        depthDown: traceDepthDown,
        open: includePicture ? open : [],
      }, window.location.href),
    }
  }, [traceActive, canvasTrace.tracedUrn, canvasTrace.tracedUrns, tracedLabel, traceSeeds, overlay.traceExpansion, traceShowUpstream, traceShowDownstream, traceDepthUp, traceDepthDown])

  // ── EXPORT & SAVE (2026-11-18) ─────────────────────────────────────
  // The trace as a file, exactly as the dock shows it (`traceExport`), and
  // as a copy kept in this browser with what it found (`useSavedTraces`).
  // Rows are built on the click that asks for them, never per render: a
  // twenty-seed trace is tens of thousands of rows.
  const { notify: notifyTraceKeep } = useAppNotifications()
  const savedTraces = useSavedTraces(authUserId, activeView?.id ?? 'no-view')
  const traceLayerName = useCallback(
    (layerId: string) => sortedLayers.find(l => l.id === layerId)?.name ?? layerId,
    [sortedLayers],
  )
  const tracePhase = canvasTrace.progress?.phase ?? null
  const traceWalking = !traceModel || tracePhase === 'loading' || tracePhase === 'seeding' || tracePhase === 'walking'
  const tracePartial = !!traceModel && (traceModel.truncated || tracePhase === 'checkpoint' || tracePhase === 'error')
  const buildTraceFile = useCallback((): { rows: TraceExportRow[]; edges: TraceExportEdge[]; meta: TraceExportMeta } | null => {
    const view = overlay.view
    if (!view || !traceModel) return null
    const seeds = canvasTrace.tracedUrns
    const seedModels = new Map<string, LensWalkModel>()
    for (const u of seeds) {
      const m = canvasTrace.seedModelOf(u)
      if (m) seedModels.set(u, m)
    }
    const rows = traceExportRows({
      view, model: traceModel, seeds, showUpstream: traceShowUpstream, showDownstream: traceShowDownstream,
      layerName: traceLayerName, seedModels,
    })
    return {
      rows,
      edges: traceExportEdges(traceModel, rows),
      meta: {
        view: { id: activeView?.id ?? null, name: activeView?.name ?? null },
        dataSourceId,
        generatedAt: new Date().toISOString(),
        seeds: traceSeeds.map(t => ({ urn: t.urn, label: t.label })),
        direction: traceShowUpstream && traceShowDownstream ? 'both' : traceShowUpstream ? 'up' : 'down',
        depthUp: traceDepthUp,
        depthDown: traceDepthDown,
        walkPhase: tracePhase,
        truncated: tracePartial,
        outsideView: view.outsideView,
      },
    }
  }, [overlay.view, traceModel, canvasTrace, traceShowUpstream, traceShowDownstream, traceLayerName, activeView?.id, activeView?.name, dataSourceId, traceSeeds, traceDepthUp, traceDepthDown, tracePhase, tracePartial])
  const downloadTraceJson = useCallback((label: string, meta: TraceExportMeta, rows: readonly TraceExportRow[], edges: readonly TraceExportEdge[]) => {
    const spec = traceMembershipSpec({
      urns: meta.seeds.map(t => t.urn),
      showUpstream: meta.direction !== 'down', showDownstream: meta.direction !== 'up',
      depthUp: meta.depthUp, depthDown: meta.depthDown,
    })
    const url = URL.createObjectURL(new Blob(traceJsonParts(meta, spec, rows, edges), { type: 'application/json' }))
    triggerBrowserDownload(url, traceExportFilename(label, 'json'))
    setTimeout(() => URL.revokeObjectURL(url), 60_000)
  }, [])
  /** The trace on screen as a history entry — what a saved trace re-runs. */
  const currentTraceRecipe = useCallback((): TraceHistoryEntryRecord | null => {
    const urns = canvasTrace.tracedUrns
    if (!urns[0] || !tracedNodeId) return null
    return {
      urn: urns[0],
      ...(urns.length > 1 ? { urns: [...urns] } : {}),
      focusId: tracedNodeId,
      view: {
        showUpstream: traceShowUpstream,
        showDownstream: traceShowDownstream,
        depthUp: traceDepthUp,
        depthDown: traceDepthDown,
        traceExpansion: [...(overlay.traceExpansion ?? [])].sort(),
      },
      timestamp: Date.now(),
    }
  }, [canvasTrace.tracedUrns, tracedNodeId, traceShowUpstream, traceShowDownstream, traceDepthUp, traceDepthDown, overlay.traceExpansion])
  const savedForTrace = traceActive ? findSavedTrace(savedTraces.list, canvasTrace.tracedUrns) : undefined
  // OPENED FROM A SAVED COPY: once the walk settles, what moved since. The
  // saved urns are read once per opening — the snapshot is not re-read per render.
  const [openedFromSaved, setOpenedFromSaved] = useState<{ id: string; key: string; urns: Set<string> | null } | null>(null)
  const openSavedTrace = useCallback((t: SavedTrace) => {
    flushExpansionRecord()
    setTraceHistory(h => pushTraceFocal(h, { ...t.recipe, timestamp: Date.now() }))
    restoreTraceEntry(t.recipe)
    setOpenedFromSaved({ id: t.id, key: savedTraceKey(t), urns: null })
    if (t.hasResults) {
      void savedTraces.results(t.id).then((r) => {
        if (r) setOpenedFromSaved(o => (o?.id === t.id ? { ...o, urns: new Set(r.rows.map(row => row.urn)) } : o))
      })
    }
  }, [flushExpansionRecord, restoreTraceEntry, savedTraces])
  const traceSeedSetKey = traceSeedKey(canvasTrace.tracedUrns)
  const sinceSaved = useMemo(() => {
    if (!openedFromSaved?.urns || openedFromSaved.key !== traceSeedSetKey) return null
    if (traceWalking || tracePhase === 'error') return null
    const file = buildTraceFile()
    if (!file) return null
    const { added, removed } = diffSinceSaved(openedFromSaved.urns, file.rows.map(r => r.urn))
    const byUrn = new Map(file.rows.map(r => [r.urn, r]))
    return {
      added: added.length,
      removed: removed.length,
      onExport: () => {
        const lines = [csvLine(['change', 'urn', 'name', 'type', 'role', 'hops'])]
        for (const u of added) { const r = byUrn.get(u); lines.push(csvLine(['new', u, r?.name, r?.type, r?.role, r?.hops])) }
        for (const u of removed) lines.push(csvLine(['gone', u]))
        downloadCsv(traceExportFilename(`${tracedLabel ?? 'trace'} changes`, 'csv'), lines)
      },
    }
  }, [openedFromSaved, traceSeedSetKey, traceWalking, tracePhase, buildTraceFile, tracedLabel])
  const openSavedById = useCallback((id: string) => {
    const t = savedTraces.list.find(x => x.id === id)
    if (t) openSavedTrace(t)
  }, [savedTraces.list, openSavedTrace])
  const savedList = useMemo<SavedTracesSectionProps>(() => {
    const byId = new Map(savedTraces.list.map(t => [t.id, t]))
    const activeKey = traceActive ? traceSeedSetKey : null
    const items: SavedTraceItem[] = savedTraces.list.map(t => ({
      id: t.id,
      name: t.name,
      savedAt: t.savedAt,
      seeds: traceEntrySeeds(t.recipe).length,
      mode: t.recipe.view.showUpstream && t.recipe.view.showDownstream ? 'both' : t.recipe.view.showUpstream ? 'up' : 'down',
      rows: t.counts.nodes,
      hasResults: t.hasResults,
      partial: t.partial,
      active: savedTraceKey(t) === activeKey,
    }))
    return {
      items,
      persistent: savedTraces.persistent,
      onOpen: openSavedById,
      onExport: (id, format) => {
        const t = byId.get(id)
        if (!t) return
        void savedTraces.results(id).then((r) => {
          if (!r) { notifyTraceKeep('warning', 'The saved results of this trace are no longer in this browser.'); return }
          if (format === 'csv') { downloadCsv(traceExportFilename(t.name, 'csv', new Date(t.savedAt)), traceCsvLines(r.rows)); return }
          const seeds = traceEntrySeeds(t.recipe)
          downloadTraceJson(t.name, {
            view: { id: activeView?.id ?? null, name: activeView?.name ?? null },
            dataSourceId,
            generatedAt: new Date(t.savedAt).toISOString(),
            seeds: seeds.map((urn, n) => ({ urn, label: t.seedLabels[n] ?? urn })),
            direction: t.recipe.view.showUpstream && t.recipe.view.showDownstream ? 'both' : t.recipe.view.showUpstream ? 'up' : 'down',
            depthUp: t.recipe.view.depthUp,
            depthDown: t.recipe.view.depthDown,
            walkPhase: t.partial ? 'checkpoint' : 'done',
            truncated: t.partial,
            outsideView: 0,
          }, r.rows, r.edges)
        })
      },
      onCopyLink: (id) => {
        const t = byId.get(id)
        if (!t) return null
        return buildTraceShareLink({
          urn: t.recipe.urn,
          urns: traceEntrySeeds(t.recipe),
          label: t.seedLabels[0],
          up: t.recipe.view.showUpstream,
          down: t.recipe.view.showDownstream,
          depthUp: Math.min(t.recipe.view.depthUp, FULL_WALK_INITIAL_DEPTH),
          depthDown: Math.min(t.recipe.view.depthDown, FULL_WALK_INITIAL_DEPTH),
          open: t.recipe.view.traceExpansion,
        }, window.location.href).url
      },
      onRename: savedTraces.rename,
      onRemove: savedTraces.remove,
    }
  }, [savedTraces, traceActive, traceSeedSetKey, openSavedById, notifyTraceKeep, downloadTraceJson, activeView?.id, activeView?.name, dataSourceId])
  const traceKeep = useMemo<TraceKeepActions | undefined>(() => {
    if (!traceActive || !traceModel) return undefined
    const label = tracedLabel ?? 'trace'
    return {
      rowCount: overlay.view
        ? countTraceRows(overlay.view, canvasTrace.tracedUrns, traceShowUpstream, traceShowDownstream)
        : 0,
      walking: traceWalking,
      partial: tracePartial,
      outsideView: overlay.view?.outsideView ?? 0,
      exportCsv: () => {
        const file = buildTraceFile()
        if (file) downloadCsv(traceExportFilename(label, 'csv'), traceCsvLines(file.rows))
      },
      exportJson: () => {
        const file = buildTraceFile()
        if (file) downloadTraceJson(label, file.meta, file.rows, file.edges)
      },
      saved: !!savedForTrace,
      save: async () => {
        const file = buildTraceFile()
        const recipe = currentTraceRecipe()
        if (!file || !recipe) return null
        const { note } = await savedTraces.save({
          name: savedForTrace?.name ?? label,
          recipe,
          seedLabels: traceSeeds.map(t => t.label),
          rows: file.rows,
          edges: file.edges,
          counts: {
            nodes: file.rows.length,
            upstream: file.rows.filter(r => r.role === 'upstream' || r.role === 'both').length,
            downstream: file.rows.filter(r => r.role === 'downstream' || r.role === 'both').length,
            edges: file.edges.length,
          },
          partial: tracePartial,
        })
        return note
      },
      savedList,
    }
  }, [traceActive, traceModel, tracedLabel, overlay.view, canvasTrace.tracedUrns, traceShowUpstream, traceShowDownstream, traceWalking, tracePartial, buildTraceFile, downloadTraceJson, savedForTrace, currentTraceRecipe, savedTraces, traceSeeds, savedList])

  const dockTrace = useMemo<UseUnifiedTraceResult>(() => {
    if (!traceActive || !traceModel || !tracedNodeId) return trace
    const result: TraceResult = {
      focusId: tracedNodeId,
      // What the WALK brought back — the dock's truncation notice asks
      // "how big is this trace", not "how much is on screen".
      traceNodes: new Set(traceModel.nodes.map(n => n.urn)),
      upstreamNodes: new Set(traceModel.upstreamUrns),
      downstreamNodes: new Set(traceModel.downstreamUrns),
      traceEdges: new Set(traceModel.lineageEdges.map(e => e.id ?? `${e.sourceUrn}>${e.targetUrn}`)),
      lineageResult: null,
      isInherited: false,
      // Partiality is DERIVED from the model (what is still owed), never a
      // budget park — there is no budget. The dock's truncation notice
      // therefore only speaks for a walk that genuinely lost something
      // (a failed step) or is parked at the memory checkpoint. NOT the
      // model's own `truncated`: that is true whenever anything is still
      // owed, so the strip said "a step failed at the data source" all
      // through every normal walk.
      truncated: tracePhase === 'checkpoint' || tracePhase === 'error',
      truncationReason: canvasTrace.progress?.phase === 'checkpoint'
        ? 'checkpoint'
        : (canvasTrace.progress?.phase === 'error' ? (canvasTrace.progress.error ?? 'timeout') : (traceModel.truncationReason ?? undefined)),
    }
    return {
      ...trace,
      isTracing: true,
      focusId: tracedNodeId,
      result,
      error: canvasTrace.walkEntry?.status === 'error' ? canvasTrace.walkEntry.error : null,
      isLoading: canvasTrace.walkEntry?.status === 'loading'
        || canvasTrace.progress?.phase === 'seeding' || canvasTrace.progress?.phase === 'walking',
      upstreamCount: traceParticipants.upstream.length,
      downstreamCount: traceParticipants.downstream.length,
      showUpstream: traceShowUpstream,
      showDownstream: traceShowDownstream,
      setShowUpstream: (show) => { setTraceShowUpstream(show); recordTraceView({ showUpstream: show }) },
      setShowDownstream: (show) => { setTraceShowDownstream(show); recordTraceView({ showDownstream: show }) },
      // Depth is a VIEW limit on the walked flow: it re-projects instantly,
      // it is clamped to the walk's own ceiling (one depth rule), and it
      // NEVER reaches the legacy hook — `trace.setConfig` would queue a
      // refetch of a flow this session already holds in full. Every other
      // field on TraceConfig parameterises that same request, which is why
      // the dock withdraws those controls in `nativeMode`; a stray one must
      // die here rather than quietly become a network call.
      config: { ...trace.config, upstreamDepth: traceDepthUp, downstreamDepth: traceDepthDown },
      setConfig: (cfg) => {
        const depthUp = cfg.upstreamDepth === undefined
          ? undefined : Math.min(cfg.upstreamDepth, FULL_WALK_INITIAL_DEPTH)
        const depthDown = cfg.downstreamDepth === undefined
          ? undefined : Math.min(cfg.downstreamDepth, FULL_WALK_INITIAL_DEPTH)
        if (depthUp === undefined && depthDown === undefined) return
        if (depthUp !== undefined) setTraceDepthUp(depthUp)
        if (depthDown !== undefined) setTraceDepthDown(depthDown)
        recordTraceView({ depthUp, depthDown })
      },
      // History — the dock's Recent popover + back/forward, fed from the
      // per-view stack (newest first for the list).
      traceHistory: dockHistoryEntries,
      jumpToHistoryEntry: async (entry) => {
        const idx = traceHistory.entries.findIndex(e => e.urn === entry.focusUrn && e.timestamp === entry.timestamp)
        if (idx >= 0) traceHistoryGo(traceHistoryJump(traceHistory, idx))
      },
      clearTraceHistory: () => setTraceHistory(emptyTraceHistory()),
      statistics: {
        ...trace.statistics,
        totalNodes: traceModel.nodes.length,
        totalEdges: traceModel.lineageEdges.length,
        upstreamCount: traceParticipants.upstream.length,
        downstreamCount: traceParticipants.downstream.length,
      },
      // RETRACE IS NOT A VIEW ACTION. Direction and depth are scope on a flow
      // already in hand, so the "apply" the dock fires after one of them has
      // nothing to do and must stay a no-op — re-walking on every arrow is
      // exactly the refetch storm the native engine exists to end. What
      // retrace still MEANS is "this walk did not finish": re-kick a failed
      // initial fetch, or grant the budget / clear the failures for a walk
      // that stopped short of exhaustion.
      retrace: async () => {
        if (canvasTrace.walkEntry?.status === 'error') { canvasTrace.retryWalk(); return }
        const phase = canvasTrace.progress?.phase
        if (phase === 'checkpoint') canvasTrace.continuePastCheckpoint()
        else if (phase === 'error') canvasTrace.retryWalk()
      },
    }
  }, [traceActive, traceModel, tracedNodeId, trace, canvasTrace, tracePhase, traceParticipants, traceShowUpstream, traceShowDownstream, traceDepthUp, traceDepthDown, dockHistoryEntries, traceHistory, traceHistoryGo, recordTraceView])

  // Auto-collapse the dock when trace exits so a stale open state doesn't
  // immediately reappear next time the user starts a trace.
  useEffect(() => {
    if (!traceActive && dockExpanded) setDockExpanded(false)
  }, [traceActive, dockExpanded])
  // Trace-mode keys: ESC leaves the trace, Cmd/Ctrl+I toggles the dock.
  useEffect(() => {
    if (!traceActive) return
    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement | null
      if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) return
      if (e.key === 'Escape') {
        // Escape is layered. A popover open over the dock (the depth
        // settings, an edge-type menu) owns the first press — it is what the
        // reader is looking at, and taking the whole trace down instead is a
        // destructive answer to "close this". Let it consume that press; the
        // next one, with nothing open, leaves the trace.
        //
        // Deliberately NOT keyed on `e.defaultPrevented`: useCanvasKeyboard
        // preventDefaults EVERY Escape for its clear-selection handler, so
        // that flag is always true here and would retire the exit entirely.
        // The open dialog is the real signal, and it is precise — the
        // popovers unmount on close, leaving nothing behind to match. The
        // context menu, which opens during a trace too, is the same case.
        if (document.querySelector('[role="dialog"], [data-canvas-context-menu]')) return
        e.preventDefault()
        exitCanvasTrace()
        return
      }
      const isMod = e.metaKey || e.ctrlKey
      if (!isMod || e.shiftKey) return
      if (e.key.toLowerCase() === 'i') {
        e.preventDefault()
        setDockExpanded(v => !v)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [traceActive, exitCanvasTrace])

  // Trace filter — retained for the LEGACY (useUnifiedTrace) drilldown
  // path only. The native trace no longer filters the browse hierarchy: the
  // overlay's lanes ARE the picture, already scoped, so `isTracing: false`
  // keeps this a pass-through and `contextSet` stays empty.
  const {
    contextSet: traceContextSet,
  } = useTraceFilteredHierarchy({
    nodesByLayer, displayFlat, displayMap,
    isTracing: false,
    traceNodes: EMPTY_TRACE_NODES,
    drilldowns: EMPTY_DRILLDOWNS,
    parentMap,
    childMap,
    expandedNodes,
  })

  // TRACE MODE swaps the whole render source for the overlay's lanes;
  // browse renders exactly as before.
  const renderByLayer = traceRender?.byLayer ?? nodesByLayer
  const renderFlat = traceRender?.flat ?? displayFlat
  const renderMap = traceRender?.map ?? displayMap
  // The rows the columns draw: each column's roots and, below an open row,
  // its children — LayerColumn's flat tree, without the column chrome.
  const drawnRows = useMemo(() => {
    const rows = new Set<string>()
    const stack = [...renderByLayer.values()].flat()
    while (stack.length > 0) {
      const node = stack.pop()!
      rows.add(node.id)
      if (expandedForRender.has(node.id)) stack.push(...node.children)
    }
    return rows
  }, [renderByLayer, expandedForRender])


  // Suppress parent AGGREGATED edges whose drill currently has at least one
  // finer-level edge visible. Without this the canvas renders the same
  // lineage twice — once at the parent level (e.g. Dataset↔Dataset AGG) and
  // once at the child level (Column↔Column). Keying on the URN pair lets
  // useEdgeProjection skip both Section A (`aggregatedEdges`-derived) and
  // Section B (canvas-store) AGG edges in one pass. Restoration is
  // automatic: when either endpoint collapses, no drilled edge has both
  // endpoints in renderMap, the key drops out of the set, and the AGG edge
  // re-appears next render.
  const suppressedAggEdgeKeys = useMemo(() => {
    const keys = new Set<string>()
    if (!trace.isTracing) return keys
    trace.drilldowns.forEach((result, key) => {
      const at = key.indexOf('@')
      const pair = at >= 0 ? key.slice(0, at) : key
      const arrow = pair.indexOf('->')
      if (arrow < 0) return
      const s = pair.slice(0, arrow)
      const t = pair.slice(arrow + 2)
      const anyVisible = result.edges.some(
        e => renderMap.has(e.sourceUrn) && renderMap.has(e.targetUrn),
      )
      if (anyVisible) keys.add(`${s}->${t}`)
    })
    return keys
  }, [trace.isTracing, trace.drilldowns, renderMap])


  // What the session's last run matched, straight from the store.
  // Subscribed once so a re-render fires only when the set's identity
  // changes, and handed to LayerColumn as-is: a canvas node's id IS its
  // URN (`lib/canvasNodeMapper`), and a Set keeps the per-row membership
  // test O(1) for a search that matched thousands of nodes.
  const advancedMatchUrns = useMatchUrnSet()
  // A Connections search's matched edges, for the lines that draw them
  // (useEdgeProjection, section D).
  const searchViewId = useSearchStore((s) => s.viewId)
  const matchedEdges = useSearchStore((s) => s.matchedEdges)
  const matchedEdgesComplete = useSearchStore((s) => s.matchedEdgesComplete)

  // Action: Move entity to layer (updated for unified context menu)
  // Stages a `move_to_layer` change instead of immediately persisting via
  // updateView — the actual schema mutation happens during applyAll.
  // Right-click "move to layer": same canonical write path as handleAssignToLayer (persist the view's
  // referenceLayout.assignments; NO graph op). Kept as its own `move_to_layer` staged type for the
  // review panel, with identical persist/discard/reapply semantics.
  const moveToLayer = useCallback((nodeId: string, layerId: string) => {
    const entity = displayMap.get(nodeId)
    if (!entity) return
    if (entity.isLogical) {
      console.warn('Moving logical nodes not yet supported via context menu')
      return
    }

    const before = currentLayout()
    const targetLayer = before.layers.find(l => l.id === layerId)
    const prevLayerId = before.assignments[entity.urn]?.layerId
    const clearDescendants = explicitDescendants(entity.urn, parentMap, before.assignments)
    const after = layerOps.unmapMovedAnchors(before, assignmentOps.assignEntities(before, [entity.urn], layerId, { clearDescendants }))
    const touch = layerOps.touchedBy(before, after)
    const was = layerOps.layoutPart(before, touch)
    const now = layerOps.layoutPart(after, touch)
    persistReferenceLayout(after)
    // Clear any stale store instanceAssignment so the canonical move renders immediately (see handleAssignToLayer).
    useReferenceModelStore.getState().removeEntityAssignment(entity.urn)

    const id = useStagedChangesStore.getState().stageOrReplace(
      (c) => (c.type === 'move_to_layer' || c.type === 'assign_layer') && c.targetId === nodeId,
      {
        type: 'move_to_layer',
        targetId: nodeId,
        targetUrn: entity.urn,
        before: { layerId: prevLayerId, layerName: before.layers.find(l => l.id === prevLayerId)?.name },
        after: { layerId, layerName: targetLayer?.name },
        summary: `Move '${entity.name}' → ${targetLayer?.name ?? layerId}`,
        discard: () => persistReferenceLayout(layerOps.restoreLayoutPart(currentLayout(), was)),
        reapply: () => persistReferenceLayout(layerOps.restoreLayoutPart(currentLayout(), now)),
      },
    )
    useNotificationStore.getState().add({
      type: 'success',
      message: viewNotice(`${shownName(nodeMap.get(nodeId)?.data, entity.name)} now shows in ${targetLayer?.name ?? layerId}.${letGo(before, after)}`, clearDescendants.length),
      action: discardAction(id),
      durationMs: MOVE_NOTICE_MS,
    })

    interactions.closeContextMenu()
  }, [displayMap, nodeMap, parentMap, currentLayout, persistReferenceLayout, interactions])

  // Stage a view-layout change so it (a) shows in Review & Save under "View layout", (b) is undoable via
  // the shared Undo/Redo (undo runs `discard` → persistReferenceLayout(before)), while staying DECOUPLED
  // from the data source — `layer_config` has no apply hook, so it never becomes a graph op
  // (stagedChangesToOps ignores it). persistReferenceLayout already ran, so the column is live. Discard
  // and reapply put back only what THIS change touched, into the layout as it is then — restoring the
  // whole layout from before it also took back every layer change made since (a later column reorder).
  const stageLayerChange = useCallback((
    targetId: string,
    before: NormalizedReferenceLayout,
    after: NormalizedReferenceLayout,
    action: 'add' | 'rename' | 'recolor' | 'edit' | 'delete' | 'reorder' | 'sort' | 'move',
    summary: string,
  ) => {
    const touch = layerOps.layerChangeTouch(before, after)
    const was = layerOps.layerChangePart(before, touch)
    const now = layerOps.layerChangePart(after, touch)
    useStagedChangesStore.getState().stage({
      type: 'layer_config',
      targetId,
      before: { layers: before.layers },
      after: { layers: after.layers, action },
      summary,
      discard: () => persistReferenceLayout(layerOps.restoreLayerChange(currentLayout(), was)),
      reapply: () => persistReferenceLayout(layerOps.restoreLayerChange(currentLayout(), now)),
    })
  }, [currentLayout, persistReferenceLayout])

  // Add a layer — at the end (the Add layer tile), or at `at` in display order (Insert layer
  // left / right, the gutter "+"). Returns its id, so the caller can open its name.
  const addLayer = useCallback((name: string, opts?: { at?: number }): string => {
    const before = currentLayout()
    const id = `layer-${Date.now()}`
    // Display order, whatever order the stored array happens to be in.
    const ordered = [...before.layers].sort((a, b) => a.order - b.order)
    const at = opts?.at == null ? ordered.length : Math.max(0, Math.min(opts.at, ordered.length))
    const fresh = { id, name, description: '', icon: 'Layers', color: freshLayerColor(ordered, at), entityTypes: [], order: at }
    // Appending keeps the stored array exactly as it was; inserting works in display order.
    const layers = opts?.at == null
      ? layerOps.appendLayer(before.layers, fresh)
      : layerOps.insertLayer(ordered, fresh, at)
    const after = { ...before, layers }
    persistReferenceLayout(after)
    stageLayerChange(`layer:${id}`, before, after, 'add',
      opts?.at == null ? `Added layer “${name}”` : `Inserted layer “${name}”`)
    return id
  }, [currentLayout, persistReferenceLayout, stageLayerChange])

  // A layer just inserted: its column fades in, and its name opens for editing at once.
  const [newLayerId, setNewLayerId] = useState<string | null>(null)
  const [renameRequest, setRenameRequest] = useState<{ layerId: string; nonce: number } | null>(null)
  const requestLayerRename = useCallback((layerId: string) => {
    setRenameRequest((r) => ({ layerId, nonce: (r?.nonce ?? 0) + 1 }))
  }, [])
  // New group, asked for from the layer menu: the column opens the group's name.
  const [newGroupRequest, setNewGroupRequest] = useState<{ layerId: string; nonce: number } | null>(null)
  const requestNewGroup = useCallback((layerId: string) => {
    setNewGroupRequest((r) => ({ layerId, nonce: (r?.nonce ?? 0) + 1 }))
  }, [])
  const insertLayerAt = useCallback((index: number) => {
    if (traceWriteLockedRef.current()) return
    const taken = new Set(currentLayout().layers.map((l) => l.name.toLowerCase()))
    let name = 'New layer'
    for (let n = 2; taken.has(name.toLowerCase()); n++) name = `New layer ${n}`
    const id = addLayer(name, { at: index })
    setNewLayerId(id)
    requestLayerRename(id)
    // Bring it into view once it has rendered — it may sit anywhere in a wide canvas.
    requestAnimationFrame(() => {
      document.querySelector(`[data-layer-id="${id}"]`)?.scrollIntoView({ behavior: 'smooth', inline: 'nearest', block: 'nearest' })
    })
  }, [addLayer, currentLayout, requestLayerRename])
  const insertLayerBeside = useCallback((layerId: string, side: 'left' | 'right') => {
    const ordered = [...currentLayout().layers].sort((a, b) => a.order - b.order)
    const index = ordered.findIndex((l) => l.id === layerId)
    if (index >= 0) insertLayerAt(side === 'left' ? index : index + 1)
  }, [currentLayout, insertLayerAt])
  const insertLayerBefore = useCallback((layerId: string) => insertLayerBeside(layerId, 'left'), [insertLayerBeside])

  const recolorLayer = useCallback((id: string, color: string) => {
    const before = currentLayout()
    const target = before.layers.find((l) => l.id === id)
    const layers = layerOps.recolorLayer(before.layers, id, color)
    if (!target || layers === before.layers) return
    const after = { ...before, layers }
    persistReferenceLayout(after)
    stageLayerChange(`layer:${id}`, before, after, 'recolor', `Recoloured layer “${target.name}”`)
  }, [currentLayout, persistReferenceLayout, stageLayerChange])

  // Several of a layer's fields at once — its settings panel's Stage.
  const editLayer = useCallback((id: string, patch: layerOps.LayerPatch) => {
    const before = currentLayout()
    const target = before.layers.find((l) => l.id === id)
    const layers = layerOps.updateLayer(before.layers, id, patch)
    if (!target || layers === before.layers) return
    const after = { ...before, layers }
    persistReferenceLayout(after)
    stageLayerChange(`layer:${id}`, before, after, 'edit', `Edited layer “${target.name}”`)
  }, [currentLayout, persistReferenceLayout, stageLayerChange])

  // ── Groups: view-only containers inside a layer (the wizard's logicalNodes), managed here ──────
  // Staged exactly like a layer change — reviewable under "View layout", undoable, never a graph op.
  const layerNameOf = useCallback((layout: NormalizedReferenceLayout, layerId: string) =>
    layout.layers.find((l) => l.id === layerId)?.name ?? 'layer', [])

  // A group operation that would put two same-named groups side by side is refused (the shared ops
  // return their input); say which name, and where, so the user knows what to rename.
  const refuseNameClash = useCallback((layout: NormalizedReferenceLayout, layerId: string, parentId: string | null, name: string) => {
    const where = parentId
      ? `in “${layerOps.listGroups(layout.layers, layerId).find(g => g.id === parentId)?.path ?? 'that group'}”`
      : `at the top of ${layerNameOf(layout, layerId)}`
    notifyLayoutSave('error', `There's already a group called “${name.trim()}” ${where}. Rename one of them first.`)
  }, [layerNameOf, notifyLayoutSave])

  // Open a group and every group above it, so what just landed in it is on screen.
  const revealGroup = useCallback((layers: NormalizedReferenceLayout['layers'], layerId: string, groupId: string) => {
    const chain: string[] = []
    let at: string | null | undefined = groupId
    while (at && !chain.includes(at)) { chain.push(at); at = layerOps.parentGroupOf(layers, layerId, at) }
    setExpandedNodes(prev => {
      const next = new Set(prev)
      chain.forEach(g => next.add(`logical:${g}`))
      return next
    })
  }, [])

  const createGroup = useCallback((layerId: string, name: string, parentGroupId?: string) => {
    const trimmed = name.trim()
    if (!trimmed) return
    const before = currentLayout()
    const id = `grp-${Date.now().toString(36)}`
    const after = { ...before, layers: layerOps.addGroup(before.layers, layerId, { id, name: trimmed, type: 'group' }, parentGroupId) }
    if (after.layers === before.layers) { refuseNameClash(before, layerId, parentGroupId ?? null, trimmed); return }
    persistReferenceLayout(after)
    if (parentGroupId) revealGroup(after.layers, layerId, parentGroupId)
    stageLayerChange(`group:${id}`, before, after, 'add', `Added group “${trimmed}” in ${layerNameOf(before, layerId)}`)
  }, [currentLayout, persistReferenceLayout, stageLayerChange, layerNameOf, revealGroup, refuseNameClash])

  const renameGroupInLayer = useCallback((layerId: string, groupId: string, name: string) => {
    const trimmed = name.trim()
    const before = currentLayout()
    const after = { ...before, layers: layerOps.renameGroup(before.layers, layerId, groupId, trimmed) }
    if (!trimmed) return
    if (after.layers === before.layers) {
      refuseNameClash(before, layerId, layerOps.parentGroupOf(before.layers, layerId, groupId) ?? null, trimmed)
      return
    }
    if (JSON.stringify(after.layers) === JSON.stringify(before.layers)) return
    persistReferenceLayout(after)
    stageLayerChange(`group:${groupId}`, before, after, 'rename', `Renamed group to “${trimmed}”`)
  }, [currentLayout, persistReferenceLayout, stageLayerChange, refuseNameClash])

  const deleteGroupInLayer = useCallback((layerId: string, groupId: string, groupName: string) => {
    const before = currentLayout()
    const removed = layerOps.groupSubtreeIds(before.layers, layerId, groupId)
    // Members stay in the column, ungrouped — nothing leaves the view, and the data is untouched.
    const after = assignmentOps.releaseGroupMembers(
      { ...before, layers: layerOps.removeGroup(before.layers, layerId, groupId) }, removed)
    persistReferenceLayout(after)
    stageLayerChange(`group:${groupId}`, before, after, 'delete', `Deleted group “${groupName}” (its entities stay in ${layerNameOf(before, layerId)})`)
  }, [currentLayout, persistReferenceLayout, stageLayerChange, layerNameOf])

  // Move a group — nest it inside another group, or send it to the top of a layer (null) — in its
  // own layer or ANOTHER one. Across layers everything in it goes along: its sub-groups and every
  // entity placed in any of them (their placements follow to the new column).
  const moveGroupInLayer = useCallback((fromLayerId: string, groupId: string, toLayerId: string, newParentId: string | null) => {
    const before = currentLayout()
    const after = layerOps.moveGroupToLayer(before, fromLayerId, groupId, toLayerId, newParentId)
    if (after === before) {
      const moving = layerOps.listGroups(before.layers, fromLayerId).find(g => g.id === groupId)
      if (moving && layerOps.groupNameClash(before.layers, toLayerId, newParentId, [moving.name], [groupId])) {
        refuseNameClash(before, toLayerId, newParentId, moving.name)
      }
      return
    }
    // A member dragged to a column earlier in this session carries that column in the session
    // record, which outranks the layout — it would stay behind. The layout is the truth now.
    for (const [urn, entry] of Object.entries(after.assignments)) {
      if (entry !== before.assignments[urn]) useReferenceModelStore.getState().removeEntityAssignment(urn)
    }
    if (newParentId) revealGroup(after.layers, toLayerId, newParentId)
    const name = layerOps.listGroups(before.layers, fromLayerId).find(g => g.id === groupId)?.name ?? 'group'
    const across = fromLayerId !== toLayerId
    const target = newParentId
      ? `into “${layerOps.listGroups(after.layers, toLayerId).find(g => g.id === newParentId)?.path ?? 'group'}”${across ? ` in ${layerNameOf(before, toLayerId)}` : ''}`
      : across ? `to ${layerNameOf(before, toLayerId)}` : `to the top of ${layerNameOf(before, toLayerId)}`
    persistReferenceLayout(after)
    stageLayerChange(`group:${groupId}`, before, after, 'move', `Moved group “${name}” ${target}`)
  }, [currentLayout, persistReferenceLayout, stageLayerChange, layerNameOf, revealGroup, refuseNameClash])

  // Review & Save words a placement from where its group is NOW: the group may have been renamed,
  // or moved (with its members) to another layer, since the placement was staged.
  const describeStagedChange = useCallback((c: StagedChange): string | undefined => {
    if (c.type !== 'assign_layer') return undefined
    const after = c.after as { logicalNodeId?: string; entityName?: string } | undefined
    if (!after?.logicalNodeId || !after.entityName) return undefined
    for (const l of sortedLayers) {
      const g = layerOps.listGroups([l], l.id).find(x => x.id === after.logicalNodeId)
      if (g) return `Place '${after.entityName}' in group “${g.path}” (${l.name})`
    }
    return undefined
  }, [sortedLayers])

  // Where a group can move: every layer, with the groups in it.
  const groupDestinations = useMemo(() => sortedLayers.map((l) => ({
    layerId: l.id, layerName: l.name, groups: layerOps.listGroups([l], l.id),
  })), [sortedLayers])

  // Move everything in one group (its entities and sub-groups) into another; the emptied group stays.
  const moveGroupContentsInLayer = useCallback((layerId: string, fromId: string, toId: string) => {
    const before = currentLayout()
    const clash = layerOps.groupNameClash(before.layers, layerId, toId, layerOps.childGroupNames(before.layers, layerId, fromId))
    if (clash) { refuseNameClash(before, layerId, toId, clash); return }
    const layers = layerOps.moveGroupContents(before.layers, layerId, fromId, toId)
    const after = assignmentOps.reassignGroupMembers({ ...before, layers }, [fromId], toId)
    if (after.layers === before.layers && after.assignments === before.assignments) return
    const names = layerOps.listGroups(before.layers, layerId)
    persistReferenceLayout(after)
    stageLayerChange(`group:${fromId}`, before, after, 'move',
      `Moved the contents of “${names.find(g => g.id === fromId)?.name}” into “${names.find(g => g.id === toId)?.path}”`)
  }, [currentLayout, persistReferenceLayout, stageLayerChange, refuseNameClash])

  // Ungroup (dismantle): the group goes; its sub-groups and entities move up one level — into its
  // parent group, or back to the layer.
  const ungroupInLayer = useCallback((layerId: string, groupId: string, groupName: string) => {
    const before = currentLayout()
    const parent = layerOps.parentGroupOf(before.layers, layerId, groupId) ?? null
    const clash = layerOps.groupNameClash(before.layers, layerId, parent, layerOps.childGroupNames(before.layers, layerId, groupId), [groupId])
    if (clash) { refuseNameClash(before, layerId, parent, clash); return }
    const after = assignmentOps.reassignGroupMembers(
      { ...before, layers: layerOps.ungroup(before.layers, layerId, groupId) }, [groupId], parent)
    persistReferenceLayout(after)
    const where = parent ? `“${layerOps.listGroups(before.layers, layerId).find(g => g.id === parent)?.name}”` : layerNameOf(before, layerId)
    stageLayerChange(`group:${groupId}`, before, after, 'delete', `Ungrouped “${groupName}” — its contents moved up to ${where}`)
  }, [currentLayout, persistReferenceLayout, stageLayerChange, layerNameOf, refuseNameClash])

  // Drop an entity onto a group: PLACE it there (view only; its place in the data is unchanged).
  const placeInGroup = useCallback((entityId: string, layerId: string, groupId: string, groupName: string) => {
    if (traceWriteLocked()) return
    const before = currentLayout()
    const entity = nodesRef.current.find(n => n.id === entityId || (n.data?.urn as string) === entityId)
    const key = (entity?.data?.urn as string) ?? entityId
    const name = (entity?.data?.label as string) ?? key
    const after = layerOps.unmapMovedAnchors(before, assignmentOps.assignEntities(before, [key], layerId, { logicalNodeId: groupId }))
    const touch = layerOps.touchedBy(before, after)
    const was = layerOps.layoutPart(before, touch)
    const now = layerOps.layoutPart(after, touch)
    persistReferenceLayout(after)
    revealGroup(after.layers, layerId, groupId)
    useReferenceModelStore.getState().removeEntityAssignment(key)
    const id = useStagedChangesStore.getState().stageOrReplace(
      (c) => (c.type === 'assign_layer' || c.type === 'move_to_layer') && c.targetId === key,
      {
        type: 'assign_layer',
        targetId: key,
        targetUrn: key,
        before: { layerId: before.assignments[key]?.layerId },
        after: { layerId, logicalNodeId: groupId, entityName: name },
        summary: `Place '${name}' in group “${groupName}” (${layerNameOf(before, layerId)})`,
        discard: () => persistReferenceLayout(layerOps.restoreLayoutPart(currentLayout(), was)),
        reapply: () => persistReferenceLayout(layerOps.restoreLayoutPart(currentLayout(), now)),
      },
    )
    useNotificationStore.getState().add({
      type: 'success',
      message: viewNotice(`${shownName(entity?.data, name)} now shows in the group “${groupName}” in ${layerNameOf(before, layerId)}.${letGo(before, after)}`),
      action: discardAction(id),
      durationMs: MOVE_NOTICE_MS,
    })
  }, [currentLayout, persistReferenceLayout, traceWriteLocked, layerNameOf, revealGroup])

  // Authored column width — part of the view definition (ships to every
  // viewer of the published view). Not staged as a reviewable change:
  // width is presentation, not model semantics; it rides the normal
  // layout save. Fires once per drag (pointerup), never per move.
  const resizeLayer = useCallback((id: string, width: number | null) => {
    const before = currentLayout()
    persistReferenceLayout({ ...before, layers: layerOps.setLayerWidth(before.layers, id, width ?? undefined) })
  }, [currentLayout, persistReferenceLayout])

  const renameLayer = useCallback((id: string, name: string) => {
    const trimmed = name.trim()
    const before = currentLayout()
    const old = before.layers.find((l) => l.id === id)
    // Its own name, kept, also stops a column following its entity's.
    if (!trimmed || !old || (old.name === trimmed && !old.nameFromAnchor)) return
    const after = { ...before, layers: layerOps.renameLayer(before.layers, id, trimmed) }
    persistReferenceLayout(after)
    stageLayerChange(`layer:${id}`, before, after, 'rename', `Renamed layer “${old.name}” → “${trimmed}”`)
  }, [currentLayout, persistReferenceLayout, stageLayerChange])

  // Delete a column — a view change: the layer, its groups and every placement in it go; what it
  // showed then shows where its parent or a type column puts it, or leaves the view (the dialog
  // said which). Staged as ONE change carrying just the part of the layout it touched, so its Undo
  // puts the column back where it stood, with its placements, and keeps every later edit.
  const removeColumn = useCallback((id: string): string | undefined => {
    const before = currentLayout()
    const target = before.layers.find((l) => l.id === id)
    if (!target) return undefined
    const after = layerOps.deleteColumn(before, id)
    const touch = layerOps.touchedBy(before, after)
    const was = layerOps.layoutPart(before, touch)
    const now = layerOps.layoutPart(after, touch)
    persistReferenceLayout(after)
    // A session record of where an entity was dragged outranks the layout: one naming this column
    // would keep its entity there, in a column that is gone.
    const session = useReferenceModelStore.getState()
    for (const [urn, a] of session.instanceAssignments) if (a.layerId === id || touch.urns.includes(urn)) session.removeEntityAssignment(urn)
    return useStagedChangesStore.getState().stage({
      type: 'layer_config',
      targetId: `layer:${id}`,
      before: { part: was },
      after: { part: now, action: 'delete' },
      summary: `Deleted layer “${columnName(target)}”`,
      discard: () => persistReferenceLayout(layerOps.restoreLayoutPart(currentLayout(), was)),
      reapply: () => persistReferenceLayout(layerOps.restoreLayoutPart(currentLayout(), now)),
    })
  }, [currentLayout, persistReferenceLayout])

  // Reorder a layer column (drag). Assignments key off layer id, so nodes and their edges move with the
  // column for free.
  const reorderLayer = useCallback((draggedId: string, targetId: string) => {
    const before = currentLayout()
    const dragged = before.layers.find((l) => l.id === draggedId)
    const layers = layerOps.reorderLayer(before.layers, draggedId, targetId)
    if (!dragged || layers === before.layers) return
    const after = { ...before, layers }
    persistReferenceLayout(after)
    stageLayerChange(`layer:${draggedId}`, before, after, 'reorder', `Reordered layer “${dragged.name}”`)
  }, [currentLayout, persistReferenceLayout, stageLayerChange])

  // ── Mapping a column to an entity ─────────────────────────────────────────────────────────────
  // A MAPPED column is a top-level entity: its rows are what is inside it (columnKind.ts). Mapping
  // is a view change — the layer's anchor and the entity's placement in it, together (layerMutations
  // `mapLayerToEntity` / `unmapLayer`) — staged as ONE change carrying exactly the part of the layout
  // it touched: its Undo (and Redo) puts back that part alone, a later edit stays, and the same
  // part takes it back after a reload (useStagedDraftPersistence) or with a discarded create it
  // names (stagedChangesStore).
  const stageMapping = useCallback((
    targetId: string, before: NormalizedReferenceLayout, after: NormalizedReferenceLayout,
    action: 'map' | 'unmap' | 'own-column' | 'clean-up' | 'add-columns' | 'add-to-column', summary: string,
    /** What else its Undo (and Redo) does on the canvas, after (before) the layout. */
    also?: { discard: () => void; reapply: () => void },
  ): string => {
    const touch = layerOps.touchedBy(before, after)
    const was = layerOps.layoutPart(before, touch)
    const now = layerOps.layoutPart(after, touch)
    persistReferenceLayout(after)
    // A session record of where an entity was dragged outranks the layout; the layout is the truth now.
    for (const urn of touch.urns) useReferenceModelStore.getState().removeEntityAssignment(urn)
    return useStagedChangesStore.getState().stage({
      type: 'layer_config',
      targetId,
      before: { part: was },
      after: { part: now, action },
      summary,
      discard: () => { persistReferenceLayout(layerOps.restoreLayoutPart(currentLayout(), was)); also?.discard() },
      reapply: () => { also?.reapply(); persistReferenceLayout(layerOps.restoreLayoutPart(currentLayout(), now)) },
    })
  }, [currentLayout, persistReferenceLayout])

  // What the mapping gestures read at the moment they run (a ref: their identities stay put, and
  // with them LayerColumn's memo).
  const mapStateRef = useRef({ nodeLayerMap, parentMap })
  useEffect(() => { mapStateRef.current = { nodeLayerMap, parentMap } })
  /** What is inside `urn` that holds it to the column it is in now (a custom order's placements) —
   *  it goes with `urn` to the column mapped to it. */
  const heldWith = useCallback((urn: string, layout: NormalizedReferenceLayout, into: string): string[] => {
    const from = mapStateRef.current.nodeLayerMap.get(urn) ?? layout.assignments[urn]?.layerId
    if (!from || from === into) return []
    return explicitDescendants(urn, mapStateRef.current.parentMap, layout.assignments).filter((d) => layout.assignments[d]?.layerId === from)
  }, [])

  /** Map a column to an entity — or to another one. */
  const mapColumn = useCallback((layerId: string, urn: string) => {
    if (traceWriteLockedRef.current()) return
    const before = currentLayout()
    const layer = before.layers.find((l) => l.id === layerId)
    if (!layer) return
    const name = nameNow(urn)
    const after = layerOps.mapLayerToEntity(before, layerId, urn, { name, clearDescendants: heldWith(urn, before, layerId) })
    if (after === before) return
    const column = columnName(layer)
    // The entity it was mapped to keeps its placement in it: drawn there now, as a row.
    const was = layer.anchorUrn && layer.anchorUrn !== urn && after.assignments[layer.anchorUrn]?.layerId === layerId ? layer.anchorUrn : null
    const id = stageMapping(`layer:${layerId}`, before, after, 'map', `Mapped “${column}” to ${name}`)
    useNotificationStore.getState().add({
      type: 'success',
      message: viewNotice(`Mapped “${column}” to ${name} — its rows are what’s inside ${name}.${was ? ` ${nameNow(was)} stays in it as a row.` : ''}`),
      action: discardAction(id),
      durationMs: MOVE_NOTICE_MS,
    })
  }, [currentLayout, stageMapping, heldWith])

  /** Show the entity a column is mapped to as a row in it again. */
  const unmapColumn = useCallback((layerId: string) => {
    if (traceWriteLockedRef.current()) return
    const before = currentLayout()
    const layer = before.layers.find((l) => l.id === layerId)
    if (!layer?.anchorUrn) return
    // Its entity gone, there is no row to show: the column keeps the name it has, hand-picked now.
    if (goneAnchorOf(layer)) {
      const id = stageMapping(`layer:${layerId}`, before, layerOps.unmapLayer(before, layerId), 'unmap', `Made “${layer.name}” a hand-picked column`)
      useNotificationStore.getState().add({
        type: 'success',
        message: viewNotice(`“${layer.name}” is a hand-picked column now.`),
        action: discardAction(id),
        durationMs: MOVE_NOTICE_MS,
      })
      return
    }
    const name = nameNow(layer.anchorUrn)
    const after = layerOps.unmapLayer(before, layerId, { name })
    const id = stageMapping(`layer:${layerId}`, before, after, 'unmap', `Showed ${name} as a row in “${columnName(layer)}”`)
    useNotificationStore.getState().add({
      type: 'success',
      message: viewNotice(`${name} shows as a row now — the column is no longer mapped to it.`),
      action: discardAction(id),
      durationMs: MOVE_NOTICE_MS,
    })
  }, [currentLayout, stageMapping])

  /** A top-level entity's own column, mapped to it, right after the column it is drawn in. */
  const giveOwnColumn = useCallback((urn: string) => {
    if (traceWriteLockedRef.current()) return
    const before = currentLayout()
    const ordered = [...before.layers].sort((a, b) => a.order - b.order)
    const index = ordered.findIndex((l) => l.id === mapStateRef.current.nodeLayerMap.get(urn))
    if (index < 0) return
    const name = nameNow(urn)
    const id = `layer-${Date.now()}`
    // Named by nobody: it takes the entity's name, and follows it.
    const fresh = { id, name: '', description: '', icon: 'Layers', color: freshLayerColor(ordered, index + 1), entityTypes: [], order: index + 1 }
    const withColumn = { ...before, layers: layerOps.insertLayer(ordered, fresh, index + 1) }
    const after = layerOps.mapLayerToEntity(withColumn, id, urn, { name, clearDescendants: heldWith(urn, before, id) })
    const changeId = stageMapping(`layer:${id}`, before, after, 'own-column', `Gave ${name} its own column`)
    setNewLayerId(id)
    useNotificationStore.getState().add({
      type: 'success',
      message: viewNotice(`${name} has its own column now, next to ${columnName(ordered[index])}.`),
      action: discardAction(changeId),
      durationMs: MOVE_NOTICE_MS,
    })
    requestAnimationFrame(() => {
      document.querySelector(`[data-layer-id="${id}"]`)?.scrollIntoView({ behavior: 'smooth', inline: 'nearest', block: 'nearest' })
    })
  }, [currentLayout, stageMapping, heldWith])

  const sortModeLabel = (mode: LayerNodeSortMode) => SORT_MODE_LABELS[mode] ?? mode

  // Set a layer's node sort mode. Draft → persisted on the layer config (staged, undoable).
  // Read-only → device-local override (algorithmic modes only; the menu disables Custom there).
  const handleSetLayerSortMode = useCallback((layerId: string, mode: LayerNodeSortMode | null) => {
    const viewId = useSchemaStore.getState().getActiveView()?.id ?? ''
    if (!layoutDraft) {
      if (mode === 'custom' || !viewId) return
      usePreferencesStore.getState().setViewSortOverride(viewId, layerId, mode)
      return
    }
    // Draft: drop any device-local override so the persisted mode is what renders.
    if (viewId) usePreferencesStore.getState().setViewSortOverride(viewId, layerId, null)
    const before = currentLayout()
    const layer = before.layers.find(l => l.id === layerId)
    if (!layer) return
    // Custom seeds orderKeys from the column's CURRENT visual order (full, un-traced roots).
    const seedOrder = mode === 'custom'
      ? (nodesByLayerRef.current.get(layerId) ?? []).map(n => n.id)
      : undefined
    const after = layerOps.setLayerNodeSortMode(before, layerId, mode, seedOrder)
    if (after === before) return
    persistReferenceLayout(after)
    // First-use guidance: entering custom mode changes an invisible property
    // (rows become drag-reorderable) — say so, once per user.
    if (mode === 'custom') {
      const prefs = usePreferencesStore.getState()
      if (!prefs.onboardingCompletedSteps.includes('custom-order-toast')) {
        prefs.completeOnboardingStep('custom-order-toast')
        useNotificationStore.getState().add({
          type: 'info',
          message: `Custom order — drag cards to arrange “${layer.name}”`,
        })
      }
    }
    const label = mode === null
      ? `View default (${sortModeLabel(before.defaultNodeSortMode ?? 'alpha-asc')})`
      : mode === 'custom' ? 'Custom order' : sortModeLabel(mode)
    stageLayerChange(`layer-sort:${layerId}`, before, after, 'sort', `Sort “${layer.name}”: ${label}`)
  }, [layoutDraft, currentLayout, persistReferenceLayout, stageLayerChange])

  // "Apply to all layers": promote this column's asc/desc mode to the view default and
  // clear other columns' asc/desc overrides (custom layers keep their arrangement).
  const handleApplySortToView = useCallback((layerId: string) => {
    const before = currentLayout()
    const layer = before.layers.find(l => l.id === layerId)
    if (!layer) return
    const effective = layer.nodeSortMode ?? before.defaultNodeSortMode ?? 'alpha-asc'
    if (effective === 'custom') return
    const after = layerOps.setViewDefaultSortMode(before, effective)
    const viewId = useSchemaStore.getState().getActiveView()?.id
    if (viewId) usePreferencesStore.getState().clearViewSortOverrides(viewId)
    persistReferenceLayout(after)
    stageLayerChange('view-sort', before, after, 'sort', `Default sort: ${sortModeLabel(effective)} (all layers)`)
  }, [currentLayout, persistReferenceLayout, stageLayerChange])

  // "Reset custom order": discard the layer's manual arrangement — every
  // orderKey plus the mode override — falling back to the view default.
  // Staged + undoable like every other layout gesture.
  const handleResetCustomOrder = useCallback((layerId: string) => {
    if (!layoutDraft) return
    const before = currentLayout()
    const layer = before.layers.find(l => l.id === layerId)
    if (!layer) return
    const after = layerOps.clearLayerOrderKeys(before, layerId)
    if (after === before) return
    persistReferenceLayout(after)
    stageLayerChange(`layer-sort:${layerId}`, before, after, 'sort', `Reset custom order in “${layer.name}”`)
  }, [layoutDraft, currentLayout, persistReferenceLayout, stageLayerChange])

  // Drag-reorder — the top/bottom drop bands. Works in ANY draft column: a
  // manual reorder AUTO-ADOPTS custom order (the layer flips to 'custom' and
  // seeds its current visual order), so the user never has to pick a sort mode
  // first. Custom order is HIERARCHICAL: the target's sibling set is its
  // parent's children (a child drop) or the layer's roots (a root drop); the
  // set is seeded so every neighbor has an orderKey, then a fractional key is
  // minted between the drop-position neighbors — key order always matches the
  // current visual order. A cross-set drop is a safe no-op; the MIDDLE band
  // still reparents (nest into a node).
  // Custom order arranges a row among its own siblings; any other row has nothing to be arranged
  // among there, so the row offers it the move it would make instead.
  const reorderAccepts = useCallback((draggedId: string, targetId: string) =>
    !!siblingContext(targetId, reorderTreeRef.current)?.siblings.includes(draggedId), [])

  const handleReorderNode = useCallback((draggedId: string, targetId: string, position: 'before' | 'after') => {
    if (traceWriteLocked()) return                  // read-only while tracing
    if (draggedId === targetId) return
    const before = currentLayout()
    const ctx = siblingContext(targetId, reorderTreeRef.current)
    if (!ctx) return
    const { siblings, layerId } = ctx
    const layer = before.layers.find(l => l.id === layerId)
    if (!layer) return
    if (!siblings.includes(draggedId)) return // cross-set drop — not a reorder
    // Inside a member a view made from a query holds whole, its contents come
    // with it and keep their own order: keying them would pin each one as
    // always included. Move the member itself instead.
    const parentId = reorderTreeRef.current.parentMap.get(targetId)
    const parentUrn = parentId
      ? ((nodesRef.current.find(n => n.id === parentId)?.data?.urn as string | undefined) ?? parentId)
      : undefined
    const parentEntry = parentUrn ? before.assignments[parentUrn] : undefined
    if (parentEntry?.assignedBy === 'query' && parentEntry.inheritsChildren) {
      notifyLayoutSave('info', 'Everything inside comes with it as a whole, in its own order — move what it sits in instead.')
      return
    }

    // Multi-select: dragging a node that is part of the current selection moves
    // EVERY selected sibling as one contiguous block, preserving its visual
    // order. A lone drag is a block of one.
    const selectedIds = useCanvasStore.getState().selectedNodeIds
    const block = selectedIds.includes(draggedId) && selectedIds.length > 1
      ? siblings.filter(id => id === draggedId || selectedIds.includes(id))
      : [draggedId]
    if (block.includes(targetId)) return // dropping into (or onto) the block itself

    // Auto-adopt custom order on the first manual reorder of a non-custom
    // layer (seed the roots from their current visual order so nothing jumps),
    // then seed the target sibling set so every neighbor carries an orderKey.
    let layout = before
    if (layer.nodeSortMode !== 'custom') {
      const rootIds = (nodesByLayerRef.current.get(layerId) ?? [])
        .filter(n => !n.isLogical).map(n => n.id)
      layout = layerOps.setLayerNodeSortMode(layout, layerId, 'custom', rootIds)
    }
    layout = assignmentOps.ensureSiblingOrderKeys(layout, layerId, siblings)

    const blockSet = new Set(block)
    const order = siblings.filter(id => !blockSet.has(id))
    const targetIdx = order.indexOf(targetId)
    if (targetIdx < 0) return
    const insertIdx = position === 'before' ? targetIdx : targetIdx + 1
    // keysForInsertion walks outward past any still-unkeyed neighbors and
    // returns null on malformed keys (refuse rather than corrupt the order).
    const newKeys = assignmentOps.keysForInsertion(layout, layerId, order, insertIdx, block.length)
    if (newKeys === null) return
    let after = layout
    block.forEach((memberId, i) => {
      after = assignmentOps.setAssignmentOrderKey(after, memberId, newKeys[i])
    })
    if (after === before) return
    persistReferenceLayout(after)

    const newKey = newKeys[0]
    const node = nodesRef.current.find(n => n.id === draggedId || (n.data?.urn as string) === draggedId)
    const name = block.length > 1
      ? `${block.length} nodes`
      : ((node?.data?.label as string) ?? draggedId)
    // Undo baseline: a REPEAT drag of the same node must still restore the
    // truly-original arrangement (incl. un-doing the first drag's lazy
    // seeding), so reuse the pre-change layout captured by the FIRST staged
    // reorder of this node rather than this drag's already-seeded `before`.
    const existing = useStagedChangesStore.getState().changes.find(
      (c) => c.type === 'reorder_nodes' && c.targetId === draggedId,
    )
    const baseline = ((existing?.before as { layout?: NormalizedReferenceLayout } | undefined)?.layout) ?? before
    // Undo/redo put back only what the reorder touched (the order keys, the column's sort mode), into
    // the layout as it is then — never the whole earlier layout, which took back later column edits.
    const touch = layerOps.layerChangeTouch(baseline, after)
    const was = layerOps.layerChangePart(baseline, touch)
    const now = layerOps.layerChangePart(after, touch)
    useStagedChangesStore.getState().stageOrReplace(
      (c) => c.type === 'reorder_nodes' && c.targetId === draggedId,
      {
        type: 'reorder_nodes',
        targetId: draggedId,
        targetUrn: (node?.data?.urn as string) ?? draggedId,
        before: { orderKey: baseline.assignments[draggedId]?.orderKey ?? null, layout: baseline },
        after: { orderKey: newKey, layerId },
        summary: `Reordered '${name}' in ${layer.name}`,
        discard: () => persistReferenceLayout(layerOps.restoreLayerChange(currentLayout(), was)),
        reapply: () => persistReferenceLayout(layerOps.restoreLayerChange(currentLayout(), now)),
      },
    )
  }, [currentLayout, persistReferenceLayout, traceWriteLocked, notifyLayoutSave])

  // Keyboard-and-mouse reorder nudge — the a11y sibling of the drag bands
  // (native HTML5 DnD is mouse-only). Resolves the node's sibling set (roots
  // OR children) and delegates to handleReorderNode. Stable identity.
  const nudgeReorder = useCallback((nodeId: string, dir: 'up' | 'down' | 'top' | 'bottom') => {
    if (traceWriteLocked()) return                  // read-only while tracing
    const ctx = siblingContext(nodeId, reorderTreeRef.current)
    if (!ctx) return
    const { siblings } = ctx
    const idx = siblings.indexOf(nodeId)
    if (idx < 0) return
    if (dir === 'up' && idx > 0) handleReorderNode(nodeId, siblings[idx - 1], 'before')
    else if (dir === 'down' && idx < siblings.length - 1) handleReorderNode(nodeId, siblings[idx + 1], 'after')
    else if (dir === 'top' && idx > 0) handleReorderNode(nodeId, siblings[0], 'before')
    else if (dir === 'bottom' && idx < siblings.length - 1) handleReorderNode(nodeId, siblings[siblings.length - 1], 'after')
  }, [handleReorderNode, traceWriteLocked])

  // Context-menu "Move up / down / to top / to bottom" for any node of a draft
  // layer (roots and children alike — the nudge resolves the right sibling set
  // and auto-adopts custom order, matching the drag bands). Needs >1 sibling to
  // be meaningful.
  const reorderMenuActions = useMemo<ContextMenuAction[]>(() => {
    const target = interactions.state.contextMenu.target
    if (!nodeSortingEnabled || !isDraft || traceActive || !target || target.type !== 'node') return []
    const ctx = siblingContext(target.id, { displayMap, parentMap, nodesByLayer, nodeLayerMap })
    if (!ctx || ctx.siblings.length < 2) return []
    const idx = ctx.siblings.indexOf(target.id)
    if (idx < 0) return []
    const last = ctx.siblings.length - 1
    const nid = target.id
    const act = (id: string, label: string, icon: string, dir: 'up' | 'down' | 'top' | 'bottom', disabled: boolean, shortcut?: string): ContextMenuAction => ({
      id, label, icon: icon as ContextMenuAction['icon'], shortcut, disabled,
      onClick: () => { nudgeReorder(nid, dir); interactions.closeContextMenu() },
    })
    return [
      act('reorder-top', 'Move to top', 'ArrowUpToLine', 'top', idx === 0),
      act('reorder-up', 'Move up', 'ArrowUp', 'up', idx === 0, '⌥↑'),
      act('reorder-down', 'Move down', 'ArrowDown', 'down', idx === last, '⌥↓'),
      act('reorder-bottom', 'Move to bottom', 'ArrowDownToLine', 'bottom', idx === last),
    ]
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [interactions.state.contextMenu.target, nodeSortingEnabled, isDraft, traceActive, displayMap, parentMap, nodeLayerMap, nodesByLayer, nudgeReorder])

  // Right-click questions about a node — or about the selection it is part
  // of — each opening the search panel on its query (queryFromHere). A
  // shared link's session may only search inside its view.
  const queryMenuActions = useMemo<ContextMenuAction[]>(() => {
    const target = interactions.state.contextMenu.target
    if (!target || target.type !== 'node' || !isSelectableNode(target.id)) return []
    const selection = selectedNodeIds.filter(isSelectableNode)
    const urns = selection.length > 1 && selection.includes(target.id) ? selection : [target.id]
    // Entities holding others: their lineage questions take in what is inside.
    const containers = new Set(urns.filter((urn) => Number(displayMap.get(urn)?.data?.childCount ?? 0) > 0))
    // The AI assistant's questions about it, while the assistant is on: what it is and whether to
    // trust it, and what breaks if it changes.
    const askAssistant: ContextMenuAction[] = assistantEnabled ? [
      { id: 'ai-trust', prompt: 'Tell me about this. Can I trust it?' },
      { id: 'ai-what-breaks', prompt: 'What breaks if this changes?' },
    ].map(({ id, prompt }) => ({
      id, label: prompt, icon: 'Bot' as const,
      onClick: () => {
        interactions.closeContextMenu()
        useAssistantStore.getState().openAssistant({
          persona: 'data',
          context: { focusUrn: urns[0], focusName: canvasDisplayName(urns[0]), prompt },
        })
      },
    })) : []
    return [...askAssistant, ...questionsFromHere(urns, { readOnly, containers }).map((q) => ({
      id: `query-${q.id}`, label: q.label, icon: q.icon as ContextMenuAction['icon'],
      onClick: () => {
        // Named before the query is committed, so its sentence and chips
        // say what each entity is called rather than its URN.
        rememberUrnLabels(urns.map((urn) => ({ urn, displayName: canvasDisplayName(urn) }))
          .filter((e) => e.displayName !== e.urn))
        const store = useSearchStore.getState()
        if (q.refine) {
          store.commitDraft(q.predicate, 'right-click')
          search.refine()
        } else {
          store.requestSearchRun(q.predicate, 'right-click')
          search.openPanel()
        }
        interactions.closeContextMenu()
      },
    }))]
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [interactions.state.contextMenu.target, selectedNodeIds, readOnly, search.refine, search.openPanel, displayMap, assistantEnabled])

  // Handler for adding child entities
  const handleAddChildEntity = useCallback((parentId: string) => {
    // The builder store's open() runs the ensureDraftOpen guard itself.
    useHierarchyBuilderStore.getState().open({ parentUrn: parentId })
  }, [])

  // Stable per-layer create/build/context-menu handlers — LayerColumn is
  // React.memo'd, so these must keep ONE identity (an inline arrow at the
  // render site re-renders every column on every canvas render).
  //
  // Every way of adding from a layer — its "+", its menu's Add entity and Build, Create Entity Here,
  // the blank model's hero, N on something in it — and the palette's Create <Type> asks
  // resolveCreationScope where the new entity goes: inside the node a layer is mapped to, inside
  // the selection, at the top level, or "where?" for a type that needs a parent. It reads what the
  // canvas holds at the moment of asking, through `creationScopeRef` (filled in below, once those
  // maps exist), so these handlers keep one identity.
  const creationScopeRef = useRef<(layerId: string | null, typeId?: string) => CreationScope | null>(() => null)
  const openCreation = useCallback((layerId: string | null, opts: { surface?: 'rail' | 'build'; typeId?: string } = {}) => {
    const scope = creationScopeRef.current(layerId, opts.typeId)
    useHierarchyBuilderStore.getState().open({
      surface: opts.surface,
      layerId: layerId ?? undefined,
      initialTypeId: (scope?.preferredTypeId ?? opts.typeId) ?? undefined,
      ...(scope && {
        parentUrn: scope.parentUrn ?? undefined,
        askParent: scope.askParent,
        choices: scope.choices,
        topLevelTypeId: scope.topLevelTypeId ?? undefined,
      }),
    })
  }, [])
  const openBuilderForLayer = useCallback((layerId: string) => openCreation(layerId), [openCreation])
  const openBuildForLayer = useCallback((layerId: string) => openCreation(layerId, { surface: 'build' }), [openCreation])
  const handleLayerContextMenuOpen = useCallback((e: React.MouseEvent, layerId: string) => {
    // During a trace too: what it offers that writes (Create Entity Here) is
    // gated on `canvasWritable`, and the rest only reads.
    interactions.openContextMenu(e, {
      type: 'canvas',
      position: { x: e.clientX, y: e.clientY },
      layerId,
    })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [interactions.openContextMenu])

  // Toggle node expansion with Lazy Loading
  const { loadChildren, loadChildrenBatch, cancelChildLoad, loadingNodes, failedNodes, retryEdges, loadMoreRoots, rootsLoaded, rootsHaveMore, exhaustedParents, loadMoreFeeds } = useGraphHydration()

  // Direction-aware child loading: a parent's children load server-sorted per
  // its layer's effective asc/desc (custom layers order ROOTS by orderKey;
  // their children still load asc). Resolved via refs so this wrapper keeps
  // one identity for LayerColumn's memo.
  const layerSortDirectionFor = useCallback((nodeId: string): 'asc' | 'desc' => {
    const ctx = sortDirectionCtxRef.current
    const layerId = ctx.nodeLayerMap.get(nodeId)
    if (!layerId) return 'asc'
    const layer = ctx.layers.find(l => l.id === layerId)
    const mode = ctx.overrides.get(layerId) ?? layer?.nodeSortMode ?? ctx.dflt
    return mode === 'alpha-desc' ? 'desc' : 'asc'
  }, [])
  const loadChildrenSorted = useCallback(
    (parentId: string) => loadChildren(parentId, { sortDirection: layerSortDirectionFor(parentId) }),
    [loadChildren, layerSortDirectionFor],
  )
  // The same for many parents at once: one batch per direction.
  const loadChildrenBatchSorted = useCallback((parentIds: readonly string[]) => {
    const desc = parentIds.filter(id => layerSortDirectionFor(id) === 'desc')
    const asc = parentIds.filter(id => layerSortDirectionFor(id) !== 'desc')
    return Promise.all([
      asc.length > 0 ? loadChildrenBatch(asc, { sortDirection: 'asc' }) : undefined,
      desc.length > 0 ? loadChildrenBatch(desc, { sortDirection: 'desc' }) : undefined,
    ])
  }, [loadChildrenBatch, layerSortDirectionFor])

  /**
   * The same load, but it says what it did — "Snowflake · 5 datasets", named
   * from the summary `loadChildren` hands back.
   *
   * Only the two loads the USER asked for come through here: opening a
   * container and "Load N more". Every other caller of `loadChildrenSorted`
   * stays silent — the auto-first-page effect, a search reveal walking a hit's
   * ancestors, the column's paging sentinel. None of those is something the
   * user did, and announcing them is the noise this replaces.
   *
   * Keyed per container, so two containers opened at once are two named
   * messages rather than one that outlives the other.
   */
  const { notify: notifyChildLoad, showLoading: showChildLoad, hideLoading: hideChildLoad } = useAppNotifications()
  const announceChildLoad = useCallback(async (parentId: string) => {
    const key = `ctx-children:${parentId}`
    // Read at click time rather than through a dependency: `displayMap`
    // changes with every graph write, and this callback is handed to
    // LayerColumn's memo.
    // `|| parentId`, not `?? ''`: a container whose backend displayName is ""
    // would otherwise give "Loading …", a message with no subject at all.
    const label = String(useCanvasStore.getState().nodes.find(n => n.id === parentId)?.data?.label || parentId)
    showChildLoad(key, loadingChildrenMessage(label))
    try {
      const summary = await loadChildrenSorted(parentId)
      // Undefined when nothing ran (already fully loaded, or collapsed onto an
      // in-flight load) or when the load failed — nothing true to report.
      if (summary) notifyChildLoad('success', childLoadMessage(summary, schema?.entityTypes))
    } finally {
      hideChildLoad(key)
    }
  }, [loadChildrenSorted, schema, showChildLoad, hideChildLoad, notifyChildLoad])

  // "Load N more" from a column. In trace mode the walk model IS the set of
  // children that carry lineage, so there is nothing more to fetch — and a
  // fetch would write the store the overlay deliberately leaves alone.
  //
  // `auto` = LoadMoreItem's one-page-ahead sentinel, which pages because the
  // row drifted into view. Nobody asked for it, so it loads without a word.
  const loadMoreChildren = useCallback(async (parentId: string, auto?: boolean) => {
    if (traceWriteLocked()) return
    await (auto ? loadChildrenSorted(parentId) : announceChildLoad(parentId))
  }, [announceChildLoad, loadChildrenSorted, traceWriteLocked])

  // Same for another page of ROOTS — reachable from the status chip and from
  // scrolling a column to its end, neither of which means "grow the browse
  // canvas" while the columns are showing a trace.
  const loadMoreRootsGuarded = useCallback(() => {
    if (traceWriteLocked()) return
    void loadMoreRoots()
  }, [loadMoreRoots, traceWriteLocked])

  // ── Open-scope type feeds, per column ─────────────────────────────
  // A column pages the feeds of the types it holds by rule; a feed no layer
  // claims any more (left behind by an edited rule) pages nowhere. Matched
  // case-insensitively: a rule and a feed can spell a type differently
  // (observed vs declared), and a missed match is a column that silently
  // never loads more.
  const typeFeeds = useCanvasStore(s => s.typeFeeds)
  // A subset view's layer pages its own feed (`layer:<id>`): its search's matches.
  // A column's pins that didn't load with the view are a feed of their own (`pins:<id>`), last.
  const feedTypesByLayer = useMemo(() => {
    const out = new Map<string, string[]>()
    const withPins = (layerId: string, keys: string[]) => {
      const all = typeFeeds[pinsFeedKey(layerId)] ? [...keys, pinsFeedKey(layerId)] : keys
      if (all.length > 0) out.set(layerId, all)
    }
    if (fedView) {
      for (const layer of sortedLayers) {
        const key = subsetFeedKey(layer.id)
        withPins(layer.id, typeFeeds[key] ? [key] : [])
      }
      return out
    }
    const feedTypes = Object.keys(typeFeeds)
    if (feedTypes.length === 0) return out
    const byFold = new Map(feedTypes.map(t => [t.toLowerCase(), t]))
    for (const layer of sortedLayers) {
      withPins(layer.id, [...new Set(layerClaimedTypes(layer)
        .map(t => byFold.get(String(t).toLowerCase()))
        .filter((t): t is string => !!t))])
    }
    return out
  }, [typeFeeds, sortedLayers, fedView])
  // A subset view's layers: what each has listed, of how many, and as of when.
  const subsetFeedByLayer = useMemo(() => {
    const out = new Map<string, NonNullable<React.ComponentProps<typeof LayerColumn>['subsetFeed']>>()
    if (!fedView) return out
    for (const layer of sortedLayers) {
      const feed = typeFeeds[subsetFeedKey(layer.id)]
      if (feed?.search) {
        const { delivered, status, countStatus, stale, asOf, capped } = feed.search
        out.set(layer.id, { delivered, total: feed.total ?? null, status, countStatus, stale, asOf, capped })
      }
    }
    return out
  }, [fedView, sortedLayers, typeFeeds])
  // Loaded entities per type, folded as the feeds are matched: what a type's
  // server total has already delivered, wherever its rows are drawn.
  const loadedByType = useMemo(() => {
    const out = new Map<string, number>()
    for (const n of nodes) {
      const t = String(n.data?.type ?? '').toLowerCase()
      if (t) out.set(t, (out.get(t) ?? 0) + 1)
    }
    return out
  }, [nodes])
  const feedMoreByLayer = useMemo(() => {
    const out = new Map<string, { loading: boolean; failed: boolean; remaining: number | null; types: string[] }>()
    for (const [layerId, types] of feedTypesByLayer) {
      // A subset layer offers its next page; a scan still running is followed on its own.
      const open = types.filter(t => typeFeeds[t]?.hasMore && typeFeeds[t]?.search?.status !== 'running')
      if (open.length === 0) continue
      const keys = open.map(t => `TYPE:${t}`)
      const feedSearch = typeFeeds[types[0]]?.search
      const byType = types.filter(t => !typeFeeds[t]?.pins)
      const pins = typeFeeds[pinsFeedKey(layerId)]
      out.set(layerId, {
        loading: keys.some(k => loadingNodes.has(k)),
        failed: keys.some(k => failedNodes.has(k)),
        remaining: feedSearch
          ? (feedSearch.countStatus === 'exact' && typeFeeds[types[0]].total != null
            ? Math.max(0, (typeFeeds[types[0]].total ?? 0) - feedSearch.delivered) : null)
          // A column that loads by type: its types' totals count its pins of those types already.
          : byType.length > 0 ? feedRemainder(byType, typeFeeds, loadedByType)
          : pins?.hasMore ? Math.max(0, (pins.total ?? 0) - pins.offset) : 0,
        types: feedSearch ? [] : open.filter(t => !typeFeeds[t]?.pins),
      })
    }
    return out
  }, [feedTypesByLayer, typeFeeds, loadingNodes, failedNodes, loadedByType])
  const onFeedMore = useCallback((layerId: string) => {
    if (traceWriteLocked()) return
    const types = feedTypesByLayer.get(layerId)
    if (types && types.length > 0) void loadMoreFeeds(types)
  }, [feedTypesByLayer, loadMoreFeeds, traceWriteLocked])

  // Arming a connection is the first step of staging an edge: the next click
  // resolves a target, the picker opens, and confirming writes a create_edge
  // into the store. One choke point for both entry points (the 'C' key and
  // the drawer's "Link to…"), so neither can start the flow while locked.
  const armConnectGuarded = useCallback((nodeId: string, at?: { x: number; y: number }) => {
    if (traceWriteLocked()) return
    edgeConnectRef.current?.armConnect(nodeId, at)
  }, [traceWriteLocked])

  // Fill the forward refs declared at the top of the component. In an effect,
  // not during render: the callbacks that read them (beginTrace, the edge
  // drill) only ever fire after commit.
  useEffect(() => {
    childLoadRef.current = { cancel: cancelChildLoad, loadingNodes }
    renderMapRef.current = renderMap
    drawnRowsRef.current = drawnRows
    // The keyboard handlers are assembled before the session exists, so
    // they reach it the same way they reach fit-to-width.
    searchRef.current = search
  })

  // Whether "Expand next level" / "All levels" is running (useExpandBelow, below).
  const expandRunningRef = useRef<() => boolean>(() => false)

  // Fetch aggregated edges when the set of COLLAPSED visible containers changes.
  // (Expanded nodes are excluded: their children are already visible and stand in
  // for them, so including both ends would double-count the same TRANSFORMS edges
  // at two hierarchy levels.) The set is read off the rendered tree
  // (renderedAggregationTargets): an anchored column's rows are targets, and its
  // anchor, which is the column rather than a row, never is.
  //
  // Two gates keep this off the hot path. `/edges/aggregated` is the most
  // expensive endpoint we have — it is the tightest fair-share bucket on the
  // backend (5 rps) — and the aggregation target set changes with EVERY page of
  // children that lands. Without the quiescence gate, draining a large container
  // one page at a time produced one aggregated fan-out per page.
  //
  //   1. Wait while any child load is in flight. The tree is mid-flight;
  //      whatever we computed now would be superseded the moment the page lands.
  //      `loadingNodes` is in the dep array, so settling re-runs the effect.
  //      But never past AGGREGATION_SETTLE_CEILING_MS after the change: one
  //      slow page, or columns paging as the reader scrolls, held back the
  //      roll-ups of every other row for as long as it lasted. The fetch
  //      asks only about the rows that changed, so going early is cheap.
  //   2. Debounce, so expanding a spine (several parents loading back-to-back)
  //      collapses into a single fetch once the dust settles.
  //
  // GATED ON !trace.isTracing: skeleton-first /trace v2 returns AGGREGATED
  // edges at the trace's effective level, so the parallel /aggregated-lineage
  // fetch is redundant + racy when a trace is active. In browse mode the
  // hook fires as before.
  //
  // Beside the rows, their roll-ups with the HOLDERS (useHolderRollups): each
  // anchor with rows past its loaded page, and each open container with
  // children not loaded yet, counted from the store, so a child drawn in
  // another column is loaded all the same. They hold rows that are in the
  // view, and the rows' lineage into them draws nothing else. On a draft or
  // a branch too: an answer cut short there costs only the holders' own
  // request, which asks again on its own clock, never the rows' lines.
  //
  // While a level (or every level) is opening, it waits for the level to land
  // with no ceiling: the ceiling is for a slow page or a column paging as the
  // reader scrolls, and mid-level it asked for rows a moment from changing.
  useEffect(() => {
    if (!showLineageFlow || nodes.length === 0) return
    if (traceActive) return
    if (expandRunningRef.current() && loadingNodes.size > 0) return
    // Wait for the tree to settle (re-runs when loadingNodes empties), but
    // not past the ceiling.
    const now = Date.now()
    aggregationPendingSinceRef.current ??= now
    const untilCeiling = Math.max(0, aggregationPendingSinceRef.current + AGGREGATION_SETTLE_CEILING_MS - now)
    const delay = loadingNodes.size > 0 ? untilCeiling : Math.min(300, untilCeiling)

    const fetchDebounced = setTimeout(() => {
      aggregationPendingSinceRef.current = null
      const aggregationTargets = renderedAggregationTargets(nodesByLayer, expandedNodes)
      const holders = new Set<string>()
      anchorMoreByLayer.forEach(({ anchorUrn }) => holders.add(anchorUrn))
      expandedNodes.forEach(id => {
        const node = displayMap.get(id)
        if (!node || node.isLogical) return
        const total = Number(node.data?.childCount ?? 0) || 0
        const pager = childPaging[id]
        if (pager && !pager.hasMore && pager.childCount === total) return
        if (total > (childMap.get(id) ?? []).length) holders.add(node.urn || id)
      })
      const aggregationHolders = [...holders].sort()

      // Only fetch if the target set actually changed
      const aggregationKey = `${aggregatedCacheVersion}:${lineageGranularity}:` + aggregationTargets.sort().join(',')
        + `|${aggregationHolders.join(',')}`
      if (aggregationKey === prevAggregationKeyRef.current) return
      prevAggregationKeyRef.current = aggregationKey

      if (aggregationTargets.length > 0) {
        fetchAggregated(aggregationTargets, aggregationTargets)
        void fetchHolders(aggregationTargets, aggregationHolders)
      }
    }, delay)

    return () => clearTimeout(fetchDebounced)
  }, [showLineageFlow, nodesByLayer, fetchAggregated, nodes.length, expandedNodes, traceActive, aggregatedCacheVersion, loadingNodes, lineageGranularity, fetchHolders, anchorMoreByLayer, displayMap, childMap, childPaging])

  // Source-changed self-refresh: while the aggregated overlay is flagged
  // `source_changed`, poll readiness and invalidate the aggregated cache once
  // the rebuild completes so the "recomputing" banner self-clears. See
  // hooks/useSourceChangedRefresh.
  useSourceChangedRefresh(dataSourceId, aggregationStaleReason)
  // A loss under the graph store's per-query pressure has its own banner
  // (below) and is never an integrity reason: the projector is not behind.
  const readPressure = aggregationStaleReason === 'query_memory' || aggregationStaleReason === 'timeout'
    ? aggregationStaleReason : null
  const isSystemAdmin = usePermission('system:admin')

  // The graph store node holding this graph is being replaced (a pod
  // rotation, a promotion). Unlike every other stale reason this one clears
  // itself in seconds, so the board keeps the rollups it has, says what is
  // happening, and asks again on its own — no Retry button, and none of the
  // 30s "Circuit open" wall this used to be.
  const reconnecting = aggregationStaleReason === 'failing_over'
  useFailoverRetry(aggregationStaleReason, provider?.scopeKey)

  // Connections-still-catching-up: when the rollup layer answers SHORT, ask
  // readiness whether this source is actually behind, and if it is, say so on
  // the board. The silent version of this condition — cards drawn with the
  // wires between them simply missing — is what cost a day of debugging.
  // Rarely-changing by construction (it only moves when a source wedges or
  // recovers), so it is safe at this component's top level; it is read by JSX
  // only and is in no memo's dependency array.
  const projectionCatchUp = useProjectionCatchUp(dataSourceId, aggregationStaleReason)
  // A load that came back short, said in this canvas's own status stack.
  const providerPill = useCanvasProviderPill()
  // The summaries — the connections between collapsed items — the answer
  // lacks, when the source is not simply behind (the banner above says that
  // better): 'missing' when the source has none, or only ones an older
  // version built; 'partial' when a read could not finish them (a branch's
  // derived roll-ups hit their scope or hop bound, or part of the read
  // failed). Neither is a cap the reader can narrow their way out of.
  const summariesGap = projectionCatchUp.catchingUp ? null
    : aggregationStaleReason === 'unmaterialized' || aggregationStaleReason === 'legacy_cells' ? 'missing'
      : aggregationStaleReason === 'derive_scope_cap' || aggregationStaleReason === 'derive_hop_bound'
        || aggregationStaleReason === 'degraded' ? 'partial'
        : null

  // A node can become expanded WITHOUT going through the toggle handler that
  // loads its first page — the per-view expanded-state restore above replays a
  // saved expansion set onto a freshly-hydrated canvas that only has roots. Such
  // a node would otherwise render as an expanded container with nothing under it
  // but a "Load more" row, which reads as a bug.
  //
  // So: any expanded node with a childCount but zero loaded children gets its
  // FIRST page automatically. Pages 2+ stay explicit (that's the Load-more row).
  //
  // This cannot become a pump. `autoLoadedFirstPageRef` records every node we
  // have already auto-loaded and we never revisit one, so even a node whose
  // fetch returns nothing (childCount disagreeing with reality) is attempted
  // exactly once. Without that ref the "zero children loaded" condition would
  // stay true forever and re-fire on every render — the same shape as the
  // sentinel bug this change removes.
  const autoLoadedFirstPageRef = useRef<Set<string>>(new Set())
  useEffect(() => {
    if (traceActive) return
    if (expandedNodes.size === 0) return

    for (const nodeId of expandedNodes) {
      // In-flight state stays here; the RULE lives in `shouldAutoLoadFirstPage`
      // so it can be read and tested without mounting this component.
      if (loadingNodes.has(nodeId)) continue
      if (failedNodes.has(nodeId)) continue
      if (!shouldAutoLoadFirstPage({
        nodeId,
        displayMap,
        childMap,
        autoLoaded: autoLoadedFirstPageRef.current,
      })) continue

      autoLoadedFirstPageRef.current.add(nodeId)
      void loadChildrenSorted(nodeId)
    }
  }, [expandedNodes, displayMap, childMap, loadingNodes, failedNodes, loadChildrenSorted, traceActive])

  // Direction-flip refetch policy: when a layer's effective asc/desc flips,
  // pages already loaded for PARTIALLY-loaded parents in that layer were
  // fetched under the old direction — re-sorting them client-side would show
  // the wrong window (the alphabetical head relabeled as the tail). Drop those
  // loaded subtrees (sparing unsaved optimistic creates) so the auto-load
  // effect above refetches page 1 under the new direction; FULLY-loaded
  // parents keep their rows and simply re-sort in useLayerAssignment.
  const prevLayerDirectionsRef = useRef<Map<string, 'asc' | 'desc'>>(new Map())
  useEffect(() => {
    const dirByLayer = new Map<string, 'asc' | 'desc'>()
    sortedLayers.forEach(l => {
      const mode = sortOverrides.get(l.id) ?? l.nodeSortMode ?? viewDefaultSortMode
      dirByLayer.set(l.id, mode === 'alpha-desc' ? 'desc' : 'asc')
    })
    // A trace never writes the canvas. Leave `prevLayerDirectionsRef` alone
    // so the flip stays PENDING and is applied on the first browse render
    // after exit (traceActive is in the dep list below).
    if (traceActive) return
    const prev = prevLayerDirectionsRef.current
    prevLayerDirectionsRef.current = dirByLayer
    const flipped = new Set(
      [...dirByLayer].filter(([id, d]) => prev.has(id) && prev.get(id) !== d).map(([id]) => id),
    )
    if (flipped.size === 0) return

    const dropIds = new Set<string>()
    const refetchParents: string[] = []
    for (const [nodeId, layerId] of nodeLayerMap) {
      if (!flipped.has(layerId) || !expandedNodes.has(nodeId)) continue
      const kids = childMap.get(nodeId) ?? []
      if (kids.length === 0) continue
      const childCount = (displayMap.get(nodeId)?.data?.childCount as number) ?? 0
      if (childCount > 0 && kids.length >= childCount) continue // fully loaded — exact client re-sort
      refetchParents.push(nodeId)
      const stack = [...kids]
      while (stack.length > 0) {
        const id = stack.pop()!
        if ((displayMap.get(id)?.data as Record<string, unknown> | undefined)?.isPending === 'create') continue
        dropIds.add(id)
        for (const childId of childMap.get(id) ?? []) stack.push(childId)
      }
    }
    if (dropIds.size === 0) return
    useCanvasStore.getState().removeNodes([...dropIds])
    // Re-arm the auto-loader for the affected parents so their first page
    // refetches immediately under the new direction.
    for (const parentId of refetchParents) autoLoadedFirstPageRef.current.delete(parentId)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sortedLayers, sortOverrides, viewDefaultSortMode, traceActive])

  // Registry of per-column imperative geometry APIs, keyed by layer id.
  // Identity-stable Map (state initializer, never re-set) — columns
  // register/unregister via effect; the edge overlay reads it
  // imperatively (pass-through detection, badge partner positions) so
  // no React state churn is involved.
  const [columnGeometryRegistry] = useState(() => new Map<string, ColumnGeometryApi>())

  // Reveal-into-view: the LayerColumn that owns the hit URN uses its
  // virtualizer's scrollToIndex (DOM scrollIntoView can't work — rows
  // below the overscan window aren't in the DOM at all). We signal via
  // a pulse-counter object so re-revealing the same URN still scrolls.
  const [revealTarget, setRevealTarget] = useState<{ id: string; pulse: number } | null>(null)
  const revealPulseRef = useRef(0)
  const scrollHitIntoView = useCallback((nodeId: string) => {
    revealPulseRef.current += 1
    setRevealTarget({ id: nodeId, pulse: revealPulseRef.current })
  }, [])

  // THE DRAWER MUST NOT HIDE ITS OWN SUBJECT (2026-08-22). It is a flex
  // sibling, not a floating panel: opening it takes 420-560 px off the
  // board's width and the columns do not move, so the card that was just
  // clicked — usually the rightmost thing on screen — ends up outside the
  // visible box ("the drawer overflows the node"). Once the drawer's spring
  // has settled, nudge the board by the LEAST that clears the row; the
  // container's `scroll-smooth` makes that a glide, and a row already in
  // view costs nothing. The reader's own scroll position is otherwise left
  // exactly where they put it.
  useEffect(() => {
    const container = horizontalScrollRef.current
    if (!drawerNodeId || !container) return
    let frame = 0
    let width = -1
    let still = 0
    let frames = 0
    const whenSettled = () => {
      const now = container.clientWidth
      still = now === width ? still + 1 : 0
      width = now
      frames += 1
      // Three identical frames means the width has stopped moving — which is
      // true immediately when the drawer merely swapped entities and never
      // resized. The frame cap keeps a window being dragged from holding
      // this open indefinitely.
      if (still < 3 && frames < 60) { frame = requestAnimationFrame(whenSettled); return }
      const row = document.getElementById(`layer-node-${drawerNodeId}`)
      if (!row) return                       // off-window: the reveal paths own that
      const shift = shiftToClear(row.getBoundingClientRect(), container.getBoundingClientRect())
      if (shift !== 0) container.scrollLeft += shift
    }
    frame = requestAnimationFrame(whenSettled)
    return () => cancelAnimationFrame(frame)
  }, [drawerNodeId])

  // F9 — REVEAL WHILE TRACING opens the OVERLAY's chain. The browse reveal
  // below walks `parentMap` and lazy-LOADS whichever ancestors the store is
  // missing; both are canvas writes a trace must not make. The overlay
  // already holds every card the trace can show, so the chain is a lookup
  // and opening it is a re-projection. Returns true when it handled the
  // reveal — including for a urn the trace does not hold at all, which is
  // "not on this lineage", not an invitation to go fetch it.
  const expandTraceChain = useCallback((nodeId: string): boolean => {
    const o = overlayRef.current
    if (!o?.active) return false
    const chain = o.revealPath(nodeId)
    if (chain.length > 0) o.expandPath(chain)
    recordTraceExpansionSoon()
    return true
  }, [recordTraceExpansionSoon])

  // Reveal-and-focus: clicking a neighbor in the drawer's Lineage section
  // expands collapsed ancestors (lazy-loading from the backend if needed),
  // then scrolls the now-visible target into view.
  // See [useRevealNode](../../../hooks/useRevealNode.ts).
  //
  // T24 F5 — `focus` used to scrollIntoView a plain
  // `document.getElementById` lookup, which returns null for any row the
  // virtualizer has not rendered (below the overscan window) — an
  // off-window "Reveal on canvas" click silently did nothing.
  // `scrollHitIntoView` is the same virtualizer-aware pulse
  // `revealSearchHit` already used, below.
  const revealAndFocus = useRevealNode({
    parentMap,
    setExpandedNodes,
    loadChildren: loadChildrenSorted,
    provider,
    focus: scrollHitIntoView,
    // Drawn, not merely loaded: the drawer hears 'unavailable' for an entity
    // the store holds and no column draws.
    isRendered: isDrawnRow,
  })
  // The partner reveal, built far below with the chains it reads.
  const revealPartnersRef = useRef<ReturnType<typeof useRevealPartners> | null>(null)
  const revealOnCanvas = useCallback(async (nodeId: string, revealOpts?: RevealOptions) => {
    if (traceWriteLocked()) {
      // Drawing: open the overlay's own chain. Still walking: there is
      // nothing to reveal yet, and the browse reveal would lazy-LOAD the
      // ancestors it is missing straight into the store.
      if (expandTraceChain(nodeId) && !revealOpts?.skipFocus) scrollHitIntoView(nodeId)
      return
    }
    // A row of an anchored column past its loaded page is in the view, and
    // the walk below cannot reach it: loading the anchor's children resumes
    // its pager at the NEXT page. Its path can, as selecting a card brings
    // its partners in. Anything else takes the walk, which then only
    // focuses a row this brought in.
    if (!isDrawnRow(nodeId)) await revealPartnersRef.current?.([nodeId], { anchoredOnly: true })
    return revealAndFocus(nodeId, revealOpts)
  }, [expandTraceChain, scrollHitIntoView, revealAndFocus, traceWriteLocked, isDrawnRow])
  // "Show on canvas" from a question: the same reveal, rows not drawn yet included.
  useCanvasReveal(revealOnCanvas)

  // Multi-locate (T24 F5): reveal each target (expanding collapsed
  // ancestors), then walk each one through the SAME virtualizer-aware
  // pulse `scrollHitIntoView` uses for a single hit — the old approach
  // queried the DOM for the whole set up front, which only ever found
  // whatever ALREADY happened to be rendered, so a target below the
  // overscan window silently never arrived, with zero feedback that
  // anything had failed. Extracted to `useLocateManyOnCanvas` (own file,
  // own tests) for the same reason `useRevealNode`/`useRevealSearchHit`
  // are hooks rather than inline closures here: this component has no
  // test harness of its own to reach the logic through.
  const locateManyOnCanvas = useLocateManyOnCanvas({
    revealAndFocus: revealOnCanvas,
    scrollHitIntoView,
    // A target in a folded layer is not located until its layer opens —
    // which its reveal pulse does (useLayerFold).
    getElementById: paintedRow,
    getScrollContainer: () => horizontalScrollRef.current,
    notify: (type, message) => { useNotificationStore.getState().add({ type, message }) },
  })

  // Reveal callback for advanced-search hits and pin clicks. Walks the
  // ancestor chain, expanding each step so the deep hit becomes
  // reachable; falls back to deepest-reachable on partial load. Shared
  // by SearchMapPanel (hit rows + bucket actions) and SearchPinOverlay
  // (W3). Uses `useRevealSearchHit` (renamed from the original Advanced
  // Search `useRevealNode` during the resilience-hardening integration to
  // coexist with the entity-drawer reveal hook above).
  // A level the walk opened AND furnished with its spine child is accounted
  // for: nothing may page it afterwards. Stable identity — the ref is the
  // state, so this callback never needs to change.
  const markFirstPageHandled = useCallback((nodeId: string) => {
    autoLoadedFirstPageRef.current.add(nodeId)
  }, [])
  const revealSearchHitBrowse = useRevealSearchHit({
    setExpandedNodes,
    provider,
    scrollIntoView: scrollHitIntoView,
    markFirstPageHandled,
  })
  const revealSearchHit = useCallback<RevealSearchHit>(async (urn, ancestorPath) => {
    if (traceWriteLocked()) {
      // Drawing: the overlay opens its own chain. Still walking: there is
      // nothing on screen to land on yet, and saying so beats a click
      // that looks like it did nothing.
      if (!expandTraceChain(urn)) return LANDED_NOWHERE
      scrollHitIntoView(urn)
      return { landedOn: 'hit', urn, displayName: canvasDisplayName(urn) }
    }
    return revealSearchHitBrowse(urn, ancestorPath)
  }, [expandTraceChain, scrollHitIntoView, revealSearchHitBrowse, traceWriteLocked])

  // Place in layer, from the orphans panel. Load the entity first so the staged change can name
  // it (assigning does not load anything), then pin it, then show it where it now sits.
  const placeOrphan = useCallback(async (urn: string, layerId: string) => {
    await primeRevealSpine(provider, [urn], [])
    handleAssignToLayer(urn, layerId)
    await revealSearchHit(urn, [])
  }, [provider, handleAssignToLayer, revealSearchHit])

  const { returnToParent, reparent, verdict } = useReparentNode()
  // A placed entity's path → its parent in the data, opened and scrolled to (the reveal walk expands
  // each ancestor on the way, exactly as for a search hit).
  const revealPlacementParent = useCallback((placement: PlacementInfo) => {
    const parent = placement.path[placement.path.length - 1]
    if (parent) void revealSearchHit(parent.urn, placement.path.slice(0, -1))
  }, [revealSearchHit])

  // Close the loop on the wrapper the search session was handed above.
  // The trace-aware `revealSearchHit`, not the bare browse walk: a reveal
  // fired while a trace is on screen must go through the same write lock
  // every other reveal does.
  useEffect(() => { revealSearchHitRef.current = revealSearchHit })

  // "Frame matches" — scroll the horizontal canvas container so the first
  // match-bearing node is centered. This is a viewport-not-zoom action since
  // the context view is a horizontal layered layout (no React Flow zoom).
  //
  // Framing NEVER expands. It used to: when no match was rendered it dumped
  // every match URN *and* every ancestor URN into `expandedNodes` in one go.
  // On a 600-match result that pre-marked the entire containment closure as
  // expanded, so each child that subsequently arrived was already flagged for
  // expansion and immediately requested its own children — a breadth-first
  // auto-expansion of the whole matched subtree, one page per round-trip.
  //
  // Matches under collapsed ancestors are surfaced by the count badges on those
  // ancestors instead. To actually walk to one, the user picks a match and uses
  // "Show on canvas" (`revealSearchHit`), which expands a single ancestor spine.
  const handleFrameMatches = useCallback(async (urns: string[]) => {
    if (urns.length === 0) return
    const container = horizontalScrollRef.current
    if (!container) return

    // Scroll to the first match — or, failing that, the first match-BEARING
    // ancestor, which is the row carrying the "N inside" badge. Either way we
    // only ever target something already on screen.
    for (const urn of urns) {
      // The DOM ids are keyed by canvas node id which may equal the URN
      // or be a derived id. Search both.
      const el =
        document.getElementById(`layer-node-${urn}`) ??
        document.querySelector<HTMLElement>(`[id^="layer-node-"][data-urn="${CSS.escape(urn)}"]`)
      // In a folded layer: the reveal pulse opens the layer and scrolls its
      // column to the row, which scrolling to the spine could not.
      if (el?.hasAttribute('data-fold-anchor')) {
        scrollHitIntoView(el.id.slice('layer-node-'.length))
        return
      }
      if (el) {
        el.scrollIntoView({ behavior: 'smooth', block: 'center', inline: 'center' })
        return
      }
    }
  }, [scrollHitIntoView])

  // Hydration phase mirrored into the canvas store by CanvasRouter — drives
  // the ghost-card stack in empty layers and the GhostLineageOverlay.
  // Anything-not-complete counts as hydrating so that:
  //   1. On the first paint (before CanvasRouter's effect has mirrored the
  //      real 'roots'/'edges' phase) we still show ghosts, not "No entities
  //      yet". The default store value is 'idle' which is NOT 'complete' —
  //      so ghosts win the race.
  //   2. As nodes stream in per-layer, layers that already have nodes show
  //      real cards while still-empty layers keep their ghosts until phase
  //      flips to 'complete'. (Per-layer empty check is applied at the prop
  //      site below.) The previous `nodes.length === 0` global gate killed
  //      ghosts in empty layers the moment any one layer received a node.
  const hydrationPhase = useCanvasStore((s) => s.hydrationPhase)
  const hydrationStatus = useCanvasStore((s) => s.hydrationStatus)
  const hydrationFailed = hydrationStatus === 'warming' || hydrationStatus === 'slow' || hydrationStatus === 'unavailable' || hydrationStatus === 'error' || hydrationStatus === 'session'

  /**
   * Why an anchored column can show nothing. Both cases otherwise render as an
   * ordinary empty column — "No assigned entities yet" — which is a lie here:
   * the column was built around an entity, and the reason it is empty has
   * nothing to do with assignment.
   *
   *   missing   — the entity is gone from the graph (deleted at source). Only
   *               diagnosed once hydration is READY; an absence mid-load is
   *               just an absence mid-load.
   *   duplicate — another column is already anchored to it. Placement resolves
   *               the anchor to ONE layer, so this column can never fill, and
   *               no amount of waiting or dragging will change that.
   */
  const anchorIssueByLayer = useMemo(() => {
    const out = new Map<string, 'missing' | 'duplicate'>()
    const owner = new Map<string, string>()
    const assignments = activeReferenceLayout.assignments
    for (const layer of sortedLayers) {
      const urn = layer.anchorUrn
      if (!urn) continue
      if (!nodeMap.get(urn)) {
        if (hydrationStatus === 'ready') out.set(layer.id, 'missing')
        continue
      }
      // The layer the anchor's own assignment names is the one that fills;
      // failing that, the first anchored column in reading order.
      if (!owner.has(urn)) owner.set(urn, assignments[urn]?.layerId ?? layer.id)
      if (owner.get(urn) !== layer.id) out.set(layer.id, 'duplicate')
    }
    return out
  }, [sortedLayers, nodeMap, hydrationStatus, activeReferenceLayout])
  const isHydratingInitial = hydrationPhase !== 'complete'
  // A column of types that also holds entities of other types placed there by hand says how many.
  const handPlacedByLayer = useMemo(() => {
    const out = new Map<string, number>()
    const byId = new Map(sortedLayers.map((l) => [l.id, l]))
    for (const [urn, a] of Object.entries(activeReferenceLayout.assignments)) {
      const types = byId.get(a.layerId)?.entityTypes ?? []
      const type = nodeMap.get(urn)?.data?.type
      if (types.length > 0 && typeof type === 'string' && !types.includes(type)) out.set(a.layerId, (out.get(a.layerId) ?? 0) + 1)
    }
    return out
  }, [sortedLayers, activeReferenceLayout.assignments, nodeMap])

  // What resolveCreationScope reads — see openCreation. All lookups but `parentsFor`, which scans
  // the canvas once, and only for a type that needs a parent.
  const creationRootTypes = useViewRootEntityTypes()
  const creationHierarchyMap = useViewEntityTypeHierarchyMap()
  const creationChildTypes = useMemo(
    () => childTypesLookup(schemaEntityTypes, creationRootTypes, creationHierarchyMap, relationshipTypes, containmentEdgeTypes),
    [schemaEntityTypes, creationRootTypes, creationHierarchyMap, relationshipTypes, containmentEdgeTypes],
  )
  const scopeNodeOf = useCallback((idOrUrn: string): ScopeNode | undefined => {
    const n = nodeMap.get(idOrUrn) ?? nodeMap.get(urnToIdMap.get(idOrUrn) ?? '')
    const typeId = n?.data?.type as string | undefined
    return n && typeId && n.data?.isPending !== 'delete' ? { urn: (n.data?.urn as string) || n.id, typeId } : undefined
  }, [nodeMap, urnToIdMap])
  const resolveScopeFor = useCallback((layerId: string | null, typeId?: string): CreationScope => {
    const layer = layerId ? sortedLayers.find((l) => l.id === layerId) : undefined
    // The layer's own top-level entities, a group's members among them.
    const layerRoots: ScopeNode[] = []
    const walk = (rows: readonly HierarchyNode[] | undefined) => {
      for (const r of rows ?? []) {
        if (layerRoots.length >= SCOPE_CHOICE_LIMIT) return
        if (r.isLogical) { walk(r.children); continue }
        const typeId = (r.data?.type as string) || r.entityTypeOption
        if (typeId) layerRoots.push({ urn: r.urn || r.id, typeId })
      }
    }
    if (layer) walk(nodesByLayer.get(layer.id))
    const { selectedNodeIds, nodes: canvasNodes } = useCanvasStore.getState()
    return resolveCreationScope(layer, {
      typeId,
      selectionId: selectedNodeIds.length === 1 ? selectedNodeIds[0] : null,
      anchorIssue: layer ? anchorIssueByLayer.get(layer.id) : undefined,
      node: scopeNodeOf,
      layerOf: (id) => nodeLayerMap.get(id) ?? nodeLayerMap.get(urnToIdMap.get(id) ?? ''),
      layerRoots,
      childTypes: creationChildTypes,
      // What the canvas shows (a row in some column, or a column's own entity) that can hold the
      // type, up to what is offered, by name.
      parentsFor: (t) => {
        const columns = new Set(sortedLayers.filter((l) => l.anchorUrn && !anchorIssueByLayer.has(l.id)).map((l) => l.anchorUrn!))
        const out: Array<ScopeNode & { name: string }> = []
        for (const n of canvasNodes) {
          if (out.length >= SCOPE_CHOICE_LIMIT) break
          const nt = n.data?.type as string | undefined
          const urn = (n.data?.urn as string) || n.id
          if (!nt || n.data?.isPending === 'delete' || !(nodeLayerMap.has(n.id) || columns.has(urn))) continue
          if (creationChildTypes(nt).includes(t)) out.push({ urn, typeId: nt, name: resolveEntityName(n.data, personaMode, n.id) })
        }
        return out.sort((a, b) => a.name.localeCompare(b.name)).map(({ urn, typeId }) => ({ urn, typeId }))
      },
      lastTypeIn: useHierarchyBuilderStore.getState().lastTypeIn,
    })
  }, [sortedLayers, nodesByLayer, anchorIssueByLayer, scopeNodeOf, nodeLayerMap, urnToIdMap, creationChildTypes, personaMode])
  // N: in the selection's layer when it is in one; otherwise the top level, as it always was.
  const createFromKey = useCallback(() => {
    const { selectedNodeIds } = useCanvasStore.getState()
    const layerId = selectedNodeIds.length === 1 ? nodeLayerMap.get(selectedNodeIds[0]) : undefined
    if (layerId) openCreation(layerId)
    else useHierarchyBuilderStore.getState().open()
  }, [nodeLayerMap, openCreation])
  useEffect(() => {
    creationScopeRef.current = resolveScopeFor
    createFromKeyRef.current = createFromKey
  }, [resolveScopeFor, createFromKey])
  // A column mapped to a node adds inside it: what its "+" and menu say.
  const addInsideNameByLayer = useMemo(() => {
    const out = new Map<string, string>()
    for (const layer of sortedLayers) {
      if (!layer.anchorUrn || anchorIssueByLayer.has(layer.id)) continue
      const n = nodeMap.get(layer.anchorUrn) ?? nodeMap.get(urnToIdMap.get(layer.anchorUrn) ?? '')
      const typeId = n?.data?.type as string | undefined
      if (!n || !typeId || creationChildTypes(typeId).length === 0) continue
      out.set(layer.id, resolveEntityName(n.data, personaMode, n.id))
    }
    return out
  }, [sortedLayers, anchorIssueByLayer, nodeMap, urnToIdMap, creationChildTypes, personaMode])

  // A column named after its entity shows the entity's live name, in the reader's view, until
  // someone names the column (ViewLayerConfig.nameFromAnchor) — on every surface that names it.
  // Keyed on the names themselves, so a node update elsewhere changes nothing here.
  const anchorNamesKey = sortedLayers.map((l) => {
    if (!l.nameFromAnchor || !l.anchorUrn || anchorIssueByLayer.has(l.id)) return ''
    const n = nodeMap.get(l.anchorUrn) ?? nodeMap.get(urnToIdMap.get(l.anchorUrn) ?? '')
    return n ? resolveEntityName(n.data, personaMode, l.name) : ''
  }).join('\u0000')
  const shownLayers = useMemo(() => {
    const names = anchorNamesKey.split('\u0000')
    const out = sortedLayers.map((l, i) => (names[i] && names[i] !== l.name ? { ...l, name: names[i] } : l))
    return out.some((l, i) => l !== sortedLayers[i]) ? out : sortedLayers
  }, [sortedLayers, anchorNamesKey])
  // Layer Strip chips — stable identity so the strip's scroll-measure
  // effect doesn't re-attach on unrelated canvas re-renders.
  const stripLayers = useMemo(
    () => shownLayers.map(l => ({ id: l.id, name: l.name, color: l.color || '#6366f1' })),
    [shownLayers],
  )

  // What mapping each column to an entity offers (columnKind.ts `mapOffer`) — in a draft that changes
  // its layers (as the layer menu's edits: no trace, and not a view whose layers or placements come
  // from elsewhere).
  const mappingEditable = layoutDraft && !traceActive && !serverPlaced
  const [mapDialogFor, setMapDialogFor] = useState<string | null>(null)
  // Keyed on the offers themselves: they change with a column's kind or contents, not per node.
  const mapOffersKey = mappingEditable ? JSON.stringify(sortedLayers.map((layer) => {
    const issue = anchorIssueByLayer.get(layer.id)
    const resolved = !!layer.anchorUrn && !!(nodeMap.get(layer.anchorUrn) ?? nodeMap.get(urnToIdMap.get(layer.anchorUrn) ?? ''))
    const roots = (nodesByLayer.get(layer.id) ?? []).filter((n) => !n.isLogical).length
    return [layer.id, mapOffer(layer, { kind: columnKind(layer, { resolved, issue }), roots })]
  })) : '[]'
  const mapOffers = useMemo(() => new Map((JSON.parse(mapOffersKey) as Array<[string, MapOffer | null]>)
    .filter((entry): entry is [string, MapOffer] => !!entry[1])), [mapOffersKey])

  // The picker's choices: every top-level entity the view holds, the column's own first.
  const mapCandidates = useMemo((): MapCandidate[] => {
    const layer = mapDialogFor ? sortedLayers.find((l) => l.id === mapDialogFor) : undefined
    if (!layer) return []
    const columnNames = new Map(shownLayers.map((l) => [l.id, l.name]))
    const ownColumn = new Map(shownLayers.filter((l) => l.anchorUrn && !anchorIssueByLayer.has(l.id)).map((l) => [l.anchorUrn!, l]))
    const typeName = (id: unknown) => schemaEntityTypes.find((t) => t.id === id)?.name ?? (typeof id === 'string' ? id : '')
    const out: Array<MapCandidate & { here: boolean }> = []
    for (const n of nodes) {
      if (n.id.startsWith('logical:') || parentMap.has(n.id) || n.data?.isPending === 'delete') continue
      const urn = (n.data?.urn as string) || n.id
      if (urn === layer.anchorUrn) continue
      const own = ownColumn.get(urn)
      const at = nodeLayerMap.get(n.id)
      const where = own ? `Has its own column — moves here from “${own.name}”`
        : at === layer.id ? 'In this column'
          : at ? `In ${columnNames.get(at) ?? 'another column'}` : 'Not shown in this view yet'
      out.push({ id: urn, name: resolveEntityName(n.data, personaMode, n.id), type: typeName(n.data?.type), where, here: at === layer.id })
    }
    return out
      .sort((a, b) => Number(b.here) - Number(a.here) || a.name.localeCompare(b.name))
      .map(({ here: _here, ...c }) => c)
  }, [mapDialogFor, sortedLayers, shownLayers, anchorIssueByLayer, schemaEntityTypes, nodes, parentMap, nodeLayerMap, personaMode])
  const mapDialogColumn = useMemo(() => {
    const layer = mapDialogFor ? shownLayers.find((l) => l.id === mapDialogFor) : undefined
    return layer ? { name: layer.name, mapped: !!layer.anchorUrn } : null
  }, [mapDialogFor, shownLayers])

  // "Give ‹it› its own column", from a top-level entity's row — drawn in a column, not its own.
  const ownColumnFor = useCallback((nodeId: string) => {
    if (!mappingEditable || nodeId.startsWith('logical:') || parentMap.has(nodeId)) return null
    const node = nodeMap.get(nodeId)
    const from = nodeLayerMap.get(nodeId)
    if (!node || node.data?.isPending === 'delete' || !from) return null
    if (sortedLayers.some((l) => l.id === from && l.anchorUrn === nodeId)) return null
    return { name: resolveEntityName(node.data, personaMode, nodeId), onGive: () => giveOwnColumn(nodeId) }
  }, [mappingEditable, parentMap, nodeMap, nodeLayerMap, sortedLayers, personaMode, giveOwnColumn])

  // The first entity added to an EMPTY hand-picked column may BE the column — offered, one click,
  // never done for the reader. A batch adds several at once: offered only when, once it has
  // settled, this one entity is all the column holds.
  const offerColumnFor = useCallback((urn: string, layerId: string) => {
    const layer = currentLayout().layers.find((l) => l.id === layerId)
    if (!mappingEditable || !layer || layer.anchorUrn || (layer.entityTypes?.length ?? 0) > 0 || (layer.rules?.length ?? 0) > 0
      || (layer.logicalNodes?.length ?? 0) > 0 || (nodesByLayerRef.current.get(layerId)?.length ?? 0) > 0) return
    queueMicrotask(() => {
      const placed = Object.entries(currentLayout().assignments).filter(([, a]) => a.layerId === layerId)
      if (placed.length !== 1 || placed[0][0] !== urn) return
      const name = nameNow(urn)
      const column = columnName(layer)
      useNotificationStore.getState().add({
        type: 'success',
        message: `Added ${name} to ${column} — the column can be ${name} itself, showing what’s inside it.`,
        detail: viewNotice('').trim(),
        action: {
          label: `Make this column ${name}`,
          onClick: () => {
            // Only while it is still all the column holds: mapping a column of several is never offered.
            const others = (nodesByLayerRef.current.get(layerId) ?? []).filter((n) => n.id !== urn)
            if (others.length > 0) {
              useNotificationStore.getState().add({
                type: 'info',
                message: `${column} holds more than ${name} now — mapping isn’t offered for a column of several entities.`,
              })
              return
            }
            mapColumn(layerId, urn)
          },
        },
        // The other answer, said as plainly: nothing changes.
        secondaryAction: { label: 'Keep it a row', onClick: () => {} },
        durationMs: MOVE_NOTICE_MS,
      })
    })
  }, [mappingEditable, currentLayout, mapColumn])

  // Move to Layer, guided: each column, with what choosing it changes for the entity right-clicked
  // — a column mapped to an entity offers a move inside it (the data) beside showing it there (the
  // view). The mapped entity is the one the column's header resolves (loaded, not missing, not
  // another column's), by the name the reader sees.
  const moveChoices = (nodeId: string): MoveChoices | null => {
    const entity = displayMap.get(nodeId)
    if (!entity || entity.isLogical) return null
    return {
      name: resolveEntityName(nodeMap.get(nodeId)?.data, personaMode, entity.name),
      reach: dataReach,
      footer: moveFooter(dataReach),
      choices: columnChoices(shownLayers, {
        entityId: nodeId,
        shownIn: nodeLayerMap.get(nodeId),
        anchorOf: (layer) => {
          if (!layer.anchorUrn || anchorIssueByLayer.has(layer.id)) return undefined
          const n = nodeMap.get(layer.anchorUrn) ?? nodeMap.get(urnToIdMap.get(layer.anchorUrn) ?? '')
          return n ? { id: n.id, name: resolveEntityName(n.data, personaMode, n.id) } : undefined
        },
        verdict: (parentId) => verdict(nodeId, parentId),
      }),
    }
  }
  // Move to another parent… — the dialog's entity (null when closed).
  const [moveParentFor, setMoveParentFor] = useState<string | null>(null)

  // Floating loading notifications — keep the full set so every long-running operation
  // is explicitly announced. Wording is centralised here.
  // Two phase-explicit notifications ('ctx-hydrating-entities' / 'ctx-hydrating-edges')
  // duplicate the global 'hydration' notification from CanvasRouter intentionally: the
  // global one has a single key that recycles between phases, so users with the
  // canvas focused want a sticky in-context indicator that the entities AND
  // edges loads both happened — even if hydration is fast.
  //
  // Every success message is a FUNCTION, evaluated at the loading→done
  // transition: it reports what the load produced, and the counts only exist
  // once it has. Read from the store rather than a render-scope value where
  // the phase is what publishes the result — `nodes`/`edges` are authoritative
  // the moment the phase leaves the roots/children pair / 'edges'.
  //
  // Expanding a container is NOT here: `isLoadingChildren` was
  // `loadingNodes.size > 0`, a global "≥1 container busy" boolean that could
  // never name which one. That message moved to `announceChildLoad`, at the
  // two call sites where the container is known.
  //
  // 'roots' AND 'children' — the entities load can span both phases, and only the
  // transition out of the pair is behind `setGraph`. The hierarchy/graph load runs
  // roots first, then 'children' (useGraphHydration), and commits its nodes after
  // the second fetch.
  // Gating on 'roots' alone put the falling edge at the roots→children hop —
  // before the write, on a store that hydration had just emptied — so every
  // such view was announced as "· 0 items".
  useLoadingNotification(
    'ctx-hydrating-entities',
    hydrationPhase === 'roots' || hydrationPhase === 'children',
    openingViewMessage(activeView?.name),
    () => openedViewMessage(activeView?.name, useCanvasStore.getState().nodes.length),
    hydrationFailed,
  )
  useLoadingNotification(
    'ctx-hydrating-edges',
    hydrationPhase === 'edges',
    'Loading relationships…',
    () => connectionsLoadedMessage(useCanvasStore.getState().edges.length),
    hydrationFailed,
  )
  useLoadingNotification(
    'ctx-assignments',
    assignmentStatus === 'loading',
    'Arranging layers…',
    () => layersPlacedMessage(effectiveAssignments.size, storeLayers.length, unassignedNodes.length),
    // An errored pass leaves `effectiveAssignments` at its previous value —
    // an empty Map on a first load — so without this a provider blip reports
    // the green "Placed 0 items across 6 layers", once per bounded retry.
    // A view whose members the server places (a subset, a view made from a query)
    // places none here, so it reports none: its layers say what they hold.
    assignmentStatus === 'error' || fedView,
  )
  // A spinner while it works, and NOTHING in the record afterwards. Summarising
  // is a consequence of expanding something, not a thing the user did: it
  // re-runs on every expand and collapse, so announcing it put a system line
  // between every two of the user's own — and interleaved like that the panel's
  // fold could never collapse them. The count belongs to the Flows panel
  // directly below, which is where a reader can act on it. Only non-loading
  // notifications are recorded, so passing no success message keeps the log to
  // what the user actually did.
  useLoadingNotification('ctx-agg-edges', isLoadingAggregatedEdges, 'Summarising flows…')

  // Warn the user once when any child fetch fails — gives them an explicit
  // signal beyond the inline error rows inside the affected parent's subtree.
  const { notify } = useAppNotifications()

  // BULK PROPERTY CHANGES — written to the draft open here by a job on the server, while the canvas
  // can write to it; followed to the end, the canvas re-read once one lands (useCanvasPropertyJobs).
  const propertyGraphWrite = useCanvasPropertyJobs({ wsId: scopeWsId, graphId, branchId: effectiveBranchId, writable: canvasWritable })
  const propertyLayers = useMemo(() => storeLayers.map((l) => ({ id: l.id, name: l.name })), [storeLayers])
  const lastFailedCountRef = useRef(0)
  useEffect(() => {
    const count = failedNodes?.size ?? 0
    if (count > lastFailedCountRef.current) {
      notify('warning', count === 1 ? '1 item failed to load' : `${count} items failed to load`)
    }
    lastFailedCountRef.current = count
  }, [failedNodes, notify])

  // ── NARROW (features/narrow) — the canvas shows chosen entities and what
  // they reach: what is inside them, their sources and consumers, and what is
  // inside those, resolved on the server and shared by everyone asking the same
  // thing. A preview switch (`viewMembershipEnabled`); nothing is saved.
  // Narrowing reads the graph as it is now: off over a past revision.
  const narrowEnabled = useFeature('viewMembershipEnabled') && !atRevision
  const narrowViewId = activeView?.id ?? null
  const narrowComposer = useNarrowStore((s) => s.composer)
  const narrowApplied = useNarrowStore((s) => (s.viewId === narrowViewId ? s.applied : null))
  const narrowDraftFor = useCallback((urns: string[], expand?: Partial<MembershipExpand>): NarrowDraft => {
    const seedNames = Object.fromEntries(urns.map((u) => [u, canvasDisplayName(u)]))
    return { spec: specFor({ urns }, expand), seedsLabel: narrowSeedsLabel(urns, (u) => seedNames[u]), seedNames }
  }, [])
  const openNarrow = useCallback((draft: NarrowDraft) => {
    if (narrowViewId) useNarrowStore.getState().openComposer(narrowViewId, draft)
  }, [narrowViewId])
  // Apply without the composer (a preset from the right-click menu, a shared
  // link, Try again): resolve, then narrow — or say why not.
  const narrowNow = useCallback(async (draft: NarrowDraft) => {
    if (!narrowViewId || !provider.resolveMembers) return
    try {
      const result = await provider.resolveMembers(narrowViewId, { spec: draft.spec })
      if (result.counts.total === 0) {
        notify('warning', 'Nothing to narrow to — none of the starting points exist any more.')
        return
      }
      useNarrowStore.getState().apply(narrowViewId, draft, result)
    } catch (err) {
      notify('error', narrowErrorText(err))
    }
  }, [narrowViewId, provider, notify])
  const clearNarrow = useCallback(() => useNarrowStore.getState().clear(), [])
  // One narrowing per view: leaving the view (or this canvas) puts it away.
  useEffect(() => () => useNarrowStore.getState().clear(), [narrowViewId])
  // A SHARED NARROWING (`?narrow=…`): decoded once, applied once the preview is
  // known to be on, and the param stripped so a refresh or a copied URL stays
  // clean. A malformed token decodes to null and the view opens normally.
  const [initialNarrowShare] = useState(() => {
    // Narrowing reads the graph as it is now: not over a past revision.
    const raw = atRevision ? null : new URLSearchParams(window.location.search).get('narrow')
    return raw ? decodeNarrowShare(raw) : null
  })
  const narrowShareUsed = useRef(false)
  useEffect(() => {
    if (!initialNarrowShare || narrowShareUsed.current || !narrowEnabled || !narrowViewId) return
    narrowShareUsed.current = true
    const params = new URLSearchParams(window.location.search)
    params.delete('narrow')
    const qs = params.toString()
    window.history.replaceState(null, '', `${window.location.pathname}${qs ? `?${qs}` : ''}${window.location.hash}`)
    void narrowNow({ spec: initialNarrowShare.spec, seedsLabel: initialNarrowShare.label ?? 'the shared starting points' })
  }, [initialNarrowShare, narrowEnabled, narrowViewId, narrowNow])
  // A property changed on every match of a search — the exact match set, every page — on the draft.
  const editFromSearch = useCallback((query: SearchQuery, count: number | null) => {
    usePropertyJobsStore.getState().requestOp({
      // A Connections search's relationships, or any other search's matches.
      target: searchPreset(query.predicate, query.scope?.scopeMode === 'data_source' ? 'data_source' : 'view', count ?? undefined),
    })
  }, [])
  const narrowFromSearch = useCallback((query: SearchQuery) => {
    openNarrow({
      spec: specFor({ query: query.predicate }, {}, query.scope?.scopeMode === 'data_source' ? 'dataSource' : 'view'),
      seedsLabel: 'the matches of your search',
    })
  }, [openNarrow])
  const narrowLayers = useMemo(
    () => sortedLayers.map((l) => ({ id: l.id, name: l.name, color: l.color ?? '#94a3b8' })),
    [sortedLayers],
  )
  const narrowLayerOf = useCallback(
    (urn: string) => nodeLayerMap.get(urnToIdMap.get(urn) ?? urn),
    [nodeLayerMap, urnToIdMap],
  )
  // SAVE AS VIEW (features/live-views) — a narrowing kept as a view of its own,
  // on the same data. Offered to whoever may create views in this workspace.
  const canCreateViews = usePermission('workspace:view:create', scopeWsId ?? undefined)
  const canSaveAsView = narrowEnabled && canCreateViews && !!narrowViewId && !!scopeWsId
  const [saveAsDraft, setSaveAsDraft] = useState<NarrowDraft | null>(null)
  const navigateTo = useNavigate()
  const onViewSaved = useCallback((view: { id: string; name: string }) => {
    setSaveAsDraft(null)
    const from = narrowViewId
    navigateTo(`/views/${view.id}`)
    notify('success', `Saved “${view.name}” as a view`, {
      label: 'Undo',
      onClick: () => {
        void deleteView(view.id)
          .then(() => { if (from) navigateTo(`/views/${from}`) })
          .catch(() => notify('error', 'Couldn’t undo — the view is still saved. Delete it from its page.'))
      },
    }, 8000)
  }, [narrowViewId, navigateTo, notify, setSaveAsDraft])
  // A TRACE kept as a view: everything it reaches — these seeds with everything
  // inside them, this far each way, on the sides being read — resolved by the server, so the view holds
  // the whole answer, not only what this board could place.
  const traceSaveAsView = useMemo(() => {
    if (!canSaveAsView || !traceActive || canvasTrace.tracedUrns.length === 0) return undefined
    return () => setSaveAsDraft({
      spec: traceMembershipSpec({
        urns: canvasTrace.tracedUrns,
        showUpstream: traceShowUpstream, showDownstream: traceShowDownstream,
        depthUp: traceDepthUp, depthDown: traceDepthDown,
      }),
      seedsLabel: tracedLabel ?? 'the traced entities',
      seedNames: Object.fromEntries(traceSeeds.map(t => [t.urn, t.label])),
      origin: 'trace',
    })
  }, [canSaveAsView, traceActive, canvasTrace.tracedUrns, traceShowUpstream, traceShowDownstream, traceDepthUp, traceDepthDown, tracedLabel, traceSeeds])
  // EVERYTHING IT REACHES — the complete trace, worked out by the server (a
  // member set), for when the browser holds only part of it or the reader
  // wants what this view cannot place as well.
  const graphExportEnabled = useFeature('graphExportEnabled')
  // Entities picked on the canvas, exported with everything inside them to edit offline and import
  // back: a data source with version control only, as only one of those takes the file back.
  const [exportSelection, setExportSelection] = useState<string[] | null>(null)
  const versionControlled = !!resolveQ.data && !resolveQ.data.bootstrap && !!resolveQ.data.graphId
  const exportWithChildren = graphExportEnabled && versionControlled
    ? (ids: string[]) => setExportSelection(ids.filter(isSelectableNode)) : undefined
  /** Whether a selection is exactly what is traced (a trace starts from its selection). */
  const selectionIsTraced = (ids: readonly string[]) => {
    const traced = new Set(canvasTrace.tracedUrns)
    return ids.length === traced.size && ids.every((id) => traced.has(displayMap.get(id)?.urn ?? id))
  }
  const [lineageExport, setLineageExport] = useState<{ spec: MembershipSpec; seedsLabel: string } | null>(null)
  const traceExportEverything = useMemo(() => {
    if (!graphExportEnabled || !(provider instanceof RemoteGraphProvider) || !traceActive) return undefined
    return () => setLineageExport({
      // A file lists what is inside the seeds, row by row, as the dock's own does.
      spec: traceMembershipSpec({
        urns: canvasTrace.tracedUrns,
        showUpstream: traceShowUpstream, showDownstream: traceShowDownstream,
        depthUp: traceDepthUp, depthDown: traceDepthDown, listInside: true,
      }),
      seedsLabel: tracedLabel ?? 'the traced entities',
    })
  }, [graphExportEnabled, provider, traceActive, canvasTrace.tracedUrns, traceShowUpstream, traceShowDownstream, traceDepthUp, traceDepthDown, tracedLabel])
  const traceKeepActions = useMemo(
    () => (traceKeep
      ? { ...traceKeep, saveAsView: traceSaveAsView, exportEverything: traceExportEverything }
      : traceKeep),
    [traceKeep, traceSaveAsView, traceExportEverything],
  )

  // SUBSET VIEWS (features/search-views) — a search's matches kept as a view of
  // their own; in a subset view, its layers list them. A preview switch
  // (`searchViewsEnabled`). The server places its matches — where its base places
  // them while it follows it, by type in a layout of its own — so no entity is
  // placed by hand, grouped or reordered in it, and while it follows its base its
  // layers are the base's, changed there.
  const searchViewsOn = useFeature('searchViewsEnabled')
  // Its layers are another view's, changed there: a subset following its base, or a view
  // made from a query that follows one.
  const subsetFollows = activeView?.search?.layout === 'inherit' || followsBase
  const subsetIssue = useCanvasStore((s) => s.subsetIssue)
  const canSaveSearchAsView = searchViewsOn && canCreateViews && !!narrowViewId && !!scopeWsId
  const { data: subsetStatus } = useQuery({
    queryKey: [SEARCH_VIEW_QUERY_KEY, narrowViewId],
    queryFn: () => getSearchStatus(narrowViewId!),
    enabled: searchViewsOn && subsetView && !!narrowViewId,
    staleTime: 15_000,
  })
  // A view made from a query that follows another: what it follows (its chip reads the same).
  const membershipOn = useFeature('viewMembershipEnabled')
  const { data: followStatus } = useQuery({
    queryKey: [MEMBERSHIP_QUERY_KEY, narrowViewId],
    queryFn: () => getMembershipStatus(narrowViewId!),
    enabled: membershipOn && followsBase && !!narrowViewId,
    staleTime: 15_000,
  })
  // WHAT A VIEW SAVED FROM HERE WOULD FOLLOW, as a subset: this view; or, in a view that
  // follows one already, the view it follows — never a chain. A view with a layout of its
  // own made from a search or a query has none to follow.
  const followTarget = useMemo((): { viewId: string; viewName: string } | { reason: string } | undefined => {
    if (!activeView || !narrowViewId) return undefined
    const follows = activeView.membership?.layout
    if (follows?.kind === 'follow' && follows.sourceViewId) {
      return { viewId: follows.sourceViewId, viewName: followStatus?.follows?.name ?? 'the view it follows' }
    }
    const search = activeView.search
    if (search?.layout === 'inherit' && search.readIn) {
      return { viewId: search.readIn, viewName: subsetStatus?.base?.name ?? 'the view it follows' }
    }
    if (search) return { reason: 'This subset has layers of its own, so there are none to follow' }
    if (activeView.membership) return { reason: 'This view is made from a query, so there are no layers of its own to follow' }
    return { viewId: narrowViewId, viewName: activeView.name ?? 'this view' }
  }, [activeView, narrowViewId, followStatus, subsetStatus])
  const [saveSearch, setSaveSearch] = useState<{ query: SearchQuery } | null>(null)
  const searchInLayer = useCallback((layerId: string) => {
    // In a subset view the server reads a layer filter as the layer's types, inside the view's search.
    useSearchStore.getState().requestSearchRun({ kind: 'layer', layerAssignment: layerId } as Predicate, 'header')
    search.openPanel()
  }, [search])
  // EDITING A SUBSET'S SEARCH (`?editSubset=<id>`, from its header chip): the search
  // opens here — where its matches are looked for — with the subset's search in it,
  // and the results' save becomes "Update …".
  const [editingSubset, setEditingSubset] = useState<{ viewId: string; name: string; status: SearchViewStatus } | null>(null)
  const [updateSubsetQuery, setUpdateSubsetQuery] = useState<SearchQuery | null>(null)
  const [initialEditSubset] = useState(() => new URLSearchParams(window.location.search).get('editSubset'))
  const editSubsetUsed = useRef(false)
  useEffect(() => {
    if (!initialEditSubset || editSubsetUsed.current || !searchViewsOn || !narrowViewId) return
    editSubsetUsed.current = true
    const params = new URLSearchParams(window.location.search)
    params.delete('editSubset')
    const qs = params.toString()
    window.history.replaceState(null, '', `${window.location.pathname}${qs ? `?${qs}` : ''}${window.location.hash}`)
    void Promise.all([getSearchStatus(initialEditSubset), getView(initialEditSubset)])
      .then(([status, subset]) => {
        setEditingSubset({ viewId: initialEditSubset, name: subset.name, status })
        if (status.definition.within === 'dataSource') useSearchStore.getState().setScopeMode('data_source')
        useSearchStore.getState().requestSearchRun(status.definition.predicate, 'header')
        search.openPanel()
      })
      .catch((err) => notify('error', narrowErrorText(err)))
  }, [initialEditSubset, searchViewsOn, narrowViewId, search, notify])

  // ─── THE AI ASSISTANT'S WAY IN (store/canvasActionsBridge) ──────────────────
  // What the assistant may ask of this canvas — reveal, locate, trace, search, the Cypher console —
  // and what the canvas is looking at. The handlers read the latest of everything through a ref,
  // so the registration itself only changes with the view.
  const assistantBridge = useRef({
    revealOnCanvas, locateManyOnCanvas, startCanvasTrace, search, activeView, bulkSelection, drawerNodeId,
    selectedNodeId, displayMap, urnToIdMap, scopeWsId, dataSourceId,
  })
  useEffect(() => {
    assistantBridge.current = {
      revealOnCanvas, locateManyOnCanvas, startCanvasTrace, search, activeView, bulkSelection, drawerNodeId,
      selectedNodeId, displayMap, urnToIdMap, scopeWsId, dataSourceId,
    }
  })
  const bridgeViewId = activeView?.id ?? null
  // What the assistant lit on this canvas ("show me those"): node ids, lit through the same path
  // as a click's highlight, which wins over it while there is one. It belongs to the view it was
  // lit on, so another view starts dark.
  const [assistantHighlight, setAssistantHighlight] = useState<{ viewId: string; ids: Set<string>; label?: string } | null>(null)
  if (assistantHighlight && assistantHighlight.viewId !== bridgeViewId) setAssistantHighlight(null)
  useEffect(() => {
    if (!bridgeViewId) return
    const live = () => assistantBridge.current
    const idOf = (urn: string) => live().urnToIdMap.get(urn) ?? urn
    return registerCanvasActions({
      viewId: bridgeViewId,
      highlight: (urns, opts) => {
        const ids = urns.map(idOf)
        setAssistantHighlight(ids.length ? { viewId: bridgeViewId, ids: new Set(ids), label: opts?.label } : null)
        if (ids.length) return live().locateManyOnCanvas(ids)
      },
      clearHighlight: () => setAssistantHighlight(null),
      reveal: (urn) => live().revealOnCanvas(idOf(urn)),
      locateMany: (urns) => live().locateManyOnCanvas(urns.map(idOf)),
      startTrace: (urns, opts) => live().startCanvasTrace(
        urns.map(idOf),
        opts?.direction === 'upstream' ? 'up' : opts?.direction === 'downstream' ? 'down' : 'both',
        opts?.depth,
      ),
      runSearch: (predicate) => {
        useSearchStore.getState().requestSearchRun(predicate, 'ai')
        live().search.openPanel()
      },
      openCypher: (cypher) => {
        useSearchStore.getState().requestNativeQuery(cypher)
        live().search.refine()
      },
      getContext: () => {
        const c = live()
        const urnOf = (id: string) => c.displayMap.get(id)?.urn ?? id
        const focusId = c.drawerNodeId ?? c.selectedNodeId
        return {
          viewId: bridgeViewId,
          viewName: c.activeView?.name,
          workspaceId: c.scopeWsId ?? undefined,
          dataSourceId: c.dataSourceId,
          selectedUrns: c.bulkSelection.map(urnOf),
          focusUrn: focusId ? urnOf(focusId) : null,
          focusName: focusId ? c.displayMap.get(focusId)?.name : undefined,
        }
      },
    })
  }, [bridgeViewId])

  // `?focus=<urn>` — a link that opens on an entity (the assistant's, when this canvas wasn't
  // the one open). Read on the first render, as `?trace=` is; revealed once the canvas has drawn,
  // then stripped. One the view doesn't hold is simply not revealed.
  const [initialFocus] = useState(() => new URLSearchParams(window.location.search).get('focus'))
  const focusLinkUsed = useRef(false)
  useEffect(() => {
    if (!initialFocus || focusLinkUsed.current || isHydratingInitial) return
    focusLinkUsed.current = true
    dropViewParam('focus')
    void revealOnCanvas(urnToIdMap.get(initialFocus) ?? initialFocus)
  }, [initialFocus, isHydratingInitial, revealOnCanvas, urnToIdMap])

  // `?search=<base64url JSON>` — a link that opens Advanced Search with a query in it. Never
  // trusted: it runs only once the search schema has validated it (SearchLinkOpener, below).
  const [searchLink, setSearchLink] = useState(() => {
    const raw = new URLSearchParams(window.location.search).get('search')
    return raw === null ? undefined : decodeSearchParam(raw)
  })
  const openSearchLink = useCallback((predicate: Predicate | null) => {
    dropViewParam('search')
    setSearchLink(undefined)
    if (!predicate) {
      notify('warning', 'The search in that link couldn’t be read, so the view opened without it.')
      return
    }
    useSearchStore.getState().requestSearchRun(predicate, 'ai')
    search.openPanel()
  }, [notify, search])
  const onSaveMatchesAsView = useCallback((query: SearchQuery) => {
    if (editingSubset) setUpdateSubsetQuery(query)
    else setSaveSearch({ query })
  }, [editingSubset, setSaveSearch, setUpdateSubsetQuery])
  const updateSubsetSearch = useCallback(async (query: SearchQuery) => {
    if (!editingSubset) return
    const { viewId, name, status } = editingSubset
    const next = await putSearch(viewId, { ifDefinitionHash: status.definitionHash, predicate: query.predicate })
    setUpdateSubsetQuery(null)
    setEditingSubset(null)
    navigateTo(`/views/${viewId}`)
    notify('success', `Updated “${name}” — it shows the new search’s matches`, {
      label: 'Undo',
      onClick: () => {
        void putSearch(viewId, { ifDefinitionHash: next.definitionHash, predicate: status.definition.predicate })
          .catch((err) => notify('error', narrowErrorText(err)))
      },
    }, 8000)
  }, [editingSubset, navigateTo, notify, setEditingSubset, setUpdateSubsetQuery])

  // MEMBERS (features/live-views) — in a view made from a query, an editor keeps
  // an entity out whatever the query finds, always includes one, or hands one
  // back to the query. They change what the view is made of, so they apply to the
  // published view at once (never through a draft), each with an Undo.
  const membersEditable = narrowEnabled && !!activeView?.membership && viewCaps.canEdit && !isDraft && !traceActive
  const applyMemberOps = useCallback(async (ops: MemberOps): Promise<boolean> => {
    if (!narrowViewId) return false
    try {
      const out = await memberOps(narrowViewId, ops)
      useSchemaStore.getState().addOrUpdateView(viewToViewConfig(out.view))
      return true
    } catch (err) {
      notify('error', narrowErrorText(err))
      return false
    }
  }, [narrowViewId, notify])
  const memberMenuActions = useMemo<ContextMenuAction[]>(() => {
    const target = interactions.state.contextMenu.target
    if (!membersEditable || !target || target.type !== 'node') return []
    const urn = (displayMap.get(target.id)?.data?.urn as string | undefined) ?? target.id
    // What people placed is in the layout; a member the query found is a row of the
    // member feed, in the layer the server placed it in.
    const feedLayer = displayMap.get(target.id)?.data?.feedLayerId as string | undefined
    const entry = currentLayout().assignments[urn] ?? (feedLayer ? { assignedBy: 'query', layerId: feedLayer } : undefined)
    if (!entry) return []
    const name = canvasDisplayName(urn)
    const run = (ops: MemberOps, done: string, undo: MemberOps) => () => {
      interactions.closeContextMenu()
      void applyMemberOps(ops).then((ok) => {
        if (!ok) return
        notify('success', done, {
          label: 'Undo',
          onClick: () => { void applyMemberOps(undo).then((back) => { if (back) notify('info', 'Undone') }) },
        }, 8000)
      })
    }
    const actions = memberActionsFor(entry).map((action): ContextMenuAction => {
      if (action === 'exclude') {
        return { id: 'member-exclude', label: 'Keep out of this view', icon: 'EyeOff',
          onClick: run({ exclude: [urn] }, `“${name}” is kept out of this view, whatever its query finds`, { unexclude: [urn] }) }
      }
      if (action === 'include') {
        return { id: 'member-include', label: 'Always include', icon: 'Pin',
          onClick: run({ include: [{ urn, layerId: entry.layerId }] }, `“${name}” is always included`, { uninclude: [urn] }) }
      }
      return { id: 'member-uninclude', label: 'Stop always including', icon: 'PinOff',
        onClick: run({ uninclude: [urn] }, `“${name}” follows the query again`, { include: [{ urn, layerId: entry.layerId }] }) }
    })
    if (actions.length) actions[actions.length - 1] = { ...actions[actions.length - 1], dividerAfter: true }
    return actions
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [interactions.state.contextMenu.target, membersEditable, displayMap, applyMemberOps, notify])
  // PROPERTIES from a right-click: compare a selection in the entity drawer; change a property on a
  // container's children, or on everything inside it — however many, on the draft.
  const propertyMenuActions = useMemo<ContextMenuAction[]>(() => {
    const target = interactions.state.contextMenu.target
    if (!target || target.type !== 'node' || !isSelectableNode(target.id)) return []
    const ids = menuSelection(target.id, selectedNodeIds)
    const actions: ContextMenuAction[] = []
    if (ids.length > 1) actions.push(compareSelectionAction(ids, interactions.closeContextMenu))
    const containers = canvasWritable
      ? ids.filter((id) => Number(displayMap.get(id)?.data?.childCount ?? 0) > 0).slice(0, MAX_CONTAINERS) : []
    if (containers.length > 0) {
      const urns = containers.map((id) => (displayMap.get(id)?.data?.urn as string | undefined) ?? id)
      const label = urns.length === 1 ? canvasDisplayName(urns[0]!) : `${urns.length} containers`
      const ask = (target: TargetPreset) => () => { interactions.closeContextMenu(); usePropertyJobsStore.getState().requestOp({ target }) }
      actions.push(
        { id: 'properties-children', label: `Change properties of ${urns.length === 1 ? 'its' : 'their'} children…`, icon: 'ListTree',
          onClick: ask({ kind: 'children', urns, label }) },
        { id: 'properties-inside', label: 'Change properties of everything inside…', icon: 'FolderTree',
          onClick: ask({ kind: 'inside', urns, label, includeSelf: false }) },
      )
    }
    if (actions.length) actions[actions.length - 1] = { ...actions[actions.length - 1], dividerAfter: true }
    return actions
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [interactions.state.contextMenu.target, selectedNodeIds, canvasWritable, displayMap])
  const nodeCustomActions = useMemo(() => [...propertyMenuActions, ...memberMenuActions, ...reorderMenuActions],
    [propertyMenuActions, memberMenuActions, reorderMenuActions])
  // A trace card's own actions, at the top of its menu: start the trace again
  // from here (Back in the dock returns to this one), add it to this trace,
  // or take a starting point out. For the selection the card is part of.
  const traceMenuActions = useMemo<ContextMenuAction[]>(() => {
    const target = interactions.state.contextMenu.target
    if (!traceActive || !target || target.type !== 'node' || !isSelectableNode(target.id)) return []
    const ids = menuSelection(target.id, selectedNodeIds)
    const several = ids.length > 1
    const add = traceAddition(ids)
    const urn = displayMap.get(target.id)?.urn ?? target.id
    // Taking out the only starting point would be leaving the trace — the
    // menu's footer is that.
    const removable = !several && canvasTrace.tracedUrns.length > 1 && canvasTrace.tracedUrns.includes(urn)
    return [
      {
        id: 'trace-from-here',
        label: several ? `Trace these ${ids.length.toLocaleString()}` : 'Trace from here',
        icon: 'GitBranch',
        onClick: () => startCanvasTrace(ids),
      },
      ...(add.urns.length > 0 ? [{
        id: 'trace-add',
        label: add.urns.length > 1 ? `Add these ${add.urns.length.toLocaleString()} to this trace` : 'Add to this trace',
        icon: 'ListPlus' as const,
        disabled: !!add.blocked,
        hint: add.blocked ?? undefined,
        onClick: () => { if (!add.blocked) addTraceSeeds(add.urns) },
      }] : []),
      ...(removable ? [{ id: 'trace-remove', label: 'Remove from this trace', icon: 'ListMinus' as const, onClick: () => removeTraceSeed(urn) }] : []),
    ]
  }, [interactions.state.contextMenu.target, traceActive, selectedNodeIds, startCanvasTrace, traceAddition, addTraceSeeds,
    displayMap, canvasTrace.tracedUrns, removeTraceSeed])
  // What the selection adds to the trace on screen (the trace's selection bar).
  const selectionTraceAddition = useMemo(
    () => (traceActive ? traceAddition(bulkSelection) : null),
    [traceActive, traceAddition, bulkSelection],
  )

  // Right-click → Narrow to this: one entry per reach, applied at once; or
  // choose in the composer. The selection the entity is part of narrows together.
  const narrowMenuActions = useMemo<ContextMenuAction[]>(() => {
    const target = interactions.state.contextMenu.target
    if (!narrowEnabled || !target || target.type !== 'node' || !isSelectableNode(target.id)) return []
    const selection = selectedNodeIds.filter(isSelectableNode)
    const urns = selection.length > 1 && selection.includes(target.id) ? selection : [target.id]
    const close = interactions.closeContextMenu
    return [
      ...NARROW_PRESETS.map((p, i): ContextMenuAction => ({
        id: `narrow-${p.id}`,
        label: p.label,
        icon: NARROW_PRESET_ICONS[p.id],
        disabled: p.lineage && !traceEnabled,
        dividerAfter: i === NARROW_PRESETS.length - 1,
        onClick: () => { close(); void narrowNow(narrowDraftFor(urns, p.expand)) },
      })),
      {
        id: 'narrow-choose',
        label: 'Choose how far…',
        icon: 'SlidersHorizontal',
        onClick: () => { close(); openNarrow(narrowDraftFor(urns)) },
      },
    ]
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [interactions.state.contextMenu.target, selectedNodeIds, narrowEnabled, traceEnabled, narrowDraftFor, narrowNow, openNarrow])

  // View/Edit mode transitions (header Edit / Done). Entering edit =
  // opening/resuming a draft; the versioning bar tints amber and the header
  // morphs — that IS the success feedback, so no notification on the happy path.
  // Entering Edit no longer silently resumes/creates a draft. The user explicitly continues an
  // existing draft OR names a new branch in StartEditingDialog (which then switchToDrafts). The
  // shared `ensureDraftOpen` stays the path for the OTHER authoring entry points (create-link,
  // hierarchy builder, blank-model auto-draft) so this deliberate choice is only for the Edit button.
  const handleEnterEdit = useCallback(() => setShowStartEditing(true), [])

  // Review & Save's save — the one every canvas runs (useDraftSave), with what this canvas keeps
  // besides the graph: the view's layout.
  const saveToDraft = useDraftSave({
    wsId: scopeWsId,
    viewId: activeView?.id ?? null,
    // Re-key every new entity's layer assignment temp→real, so a node created in a
    // layer keeps its layer column after Save. Re-keys BOTH the canonical view-config
    // entry (assignEntities/onEntityStaged wrote it at create time, keyed by the temp
    // urn) and the session store mirror — all of a save's creates at once: one layout
    // write, which also drops a placement still on a temp urn (a create staged, then
    // discarded before this Save — see assignmentMutations).
    remapEntityIds: (ids) => {
      remapEntityIds(ids)
      // A column mapped to a new entity follows it to its urn too; one still mapped to a temp urn
      // names a create discarded before this Save.
      persistReferenceLayout(layerOps.pruneTempAnchors(layerOps.remapLayerAnchors(assignmentOps.pruneTempAssignments(
        assignmentOps.remapAssignmentUrns(currentLayout(), ids)), ids)))
      // An entity open before the save stays open after it: its expanded state was
      // keyed by the temp urn, so a saved parent came back collapsed ("my children
      // vanished").
      setExpandedNodes(prev => remapIdSet(prev, ids))
    },
    // A save that created nothing still drops any placement keyed by a temp urn — a create
    // that was staged (writing its placement) then discarded before this Save.
    pruneTempAssignments: () => {
      persistReferenceLayout(layerOps.pruneTempAnchors(assignmentOps.pruneTempAssignments(currentLayout())))
    },
    flushLayoutSave,
    onOpenDraft: canManage && versioningEnabled && canEnterEdit && editModeEnabled ? handleEnterEdit : undefined,
  })

  // Done: switching branches reloads the canvas, which would silently drop
  // staged edits — so route the user through the review panel instead.
  const handleExitEdit = useCallback(() => {
    if (stagedCount > 0) {
      openStagedChangesPanel()
      notify('warning', 'Review your pending edits — save or discard them before leaving the draft.')
      return
    }
    useBranchStore.getState().switchToMain()
  }, [stagedCount, openStagedChangesPanel, notify])

  // Tracks nodes currently being fetched — prevents duplicate fetches on rapid clicks.
  // A ref (not state) because we need synchronous reads inside the toggle callback.
  const pendingLoadRef = useRef<Set<string>>(new Set())

  // Merge a drill-down result into the canvas store: adds new nodes/edges
  // (idempotent — addNodes/addEdges merge by ID), then auto-expands every
  // containment ancestor so the new finer-level nodes are revealed within
  // their hosts. Used by both manual edge double-click and auto-drill on
  // node expansion.
  const mergeDrilldownIntoCanvas = useCallback((expanded: TraceV2Result) => {
    // Same spine strategy as onTraceComplete — see the comment there for the
    // full rationale. Drilldowns rarely include alien ancestors (the server
    // returns lineage between two already-visible subtrees), but applying the
    // same filter keeps the two merge paths consistent and protects against
    // the Snowflake-style re-parenting if the server response widens.
    const participantUrns = new Set<string>()
    expanded.nodes.forEach(n => participantUrns.add(n.urn))
    expanded.upstreamUrns.forEach(u => participantUrns.add(u))
    expanded.downstreamUrns.forEach(u => participantUrns.add(u))

    const knownAssignedUrns = new Set<string>(displayMap.keys())
    const { spineUrns } = computeTraceMergeSpine({
      participantUrns,
      containmentEdges: expanded.containmentEdges ?? [],
      knownAssignedUrns,
    })

    // No assignmentHint stamp on unreachable roots — see the matching
    // comment block in `onTraceComplete`. Drilldown participants with no
    // legitimate view assignment (themselves or via an ancestor) drop out
    // of `nodesByLayer` rather than being parked in the anchor's column.
    const shouldMergeNode = (urn: string): boolean =>
      (participantUrns.has(urn) || spineUrns.has(urn)) && !knownAssignedUrns.has(urn)
    const isResolvableEndpoint = (urn: string): boolean =>
      shouldMergeNode(urn) || knownAssignedUrns.has(urn)

    const newCanvasNodes = expanded.nodes
      .filter(gn => shouldMergeNode(gn.urn))
      .map(gn => {
        const metadata: Record<string, unknown> = {
          ...gn.properties,
          childCount: gn.childCount,
          sourceSystem: gn.sourceSystem,
        }
        return {
          id: gn.urn,
          type: 'default' as const,
          position: { x: 0, y: 0 },
          data: {
            label: gn.displayName,
            urn: gn.urn,
            type: gn.entityType,
            classifications: gn.tags ?? [],
            metadata,
          },
        }
      })
    if (newCanvasNodes.length > 0) addNodes(newCanvasNodes as any[])

    const newCanvasEdges = expanded.edges
      .filter(ge => isResolvableEndpoint(ge.sourceUrn) && isResolvableEndpoint(ge.targetUrn))
      .map(ge => ({
        id: ge.id,
        source: ge.sourceUrn,
        target: ge.targetUrn,
        data: {
          edgeType: ge.edgeType,
          relationship: ge.edgeType,
          confidence: ge.confidence,
        },
      }))
    if (newCanvasEdges.length > 0) {
      addEdges(newCanvasEdges as any[])
      trace.recordAddedEdgeIds(newCanvasEdges.map(e => e.id))
    }

    // Containment edges: only when target is newly-merged. Never re-parent
    // existing canvas nodes (the HARD RULE would steal their layer).
    const newContainmentCanvasEdges = (expanded.containmentEdges ?? [])
      .filter(ge => shouldMergeNode(ge.targetUrn) && isResolvableEndpoint(ge.sourceUrn))
      .map(ge => ({
        id: ge.id,
        source: ge.sourceUrn,
        target: ge.targetUrn,
        data: {
          edgeType: ge.edgeType,
          relationship: ge.edgeType,
          confidence: ge.confidence,
        },
      }))
    if (newContainmentCanvasEdges.length > 0) {
      addEdges(newContainmentCanvasEdges as any[])
      trace.recordAddedEdgeIds(newContainmentCanvasEdges.map(e => e.id))
    }

    const drillContainmentMap = new Map<string, string>()
    expanded.containmentEdges?.forEach(ce => {
      drillContainmentMap.set(ce.targetUrn, ce.sourceUrn)
    })
    setExpandedNodes(prev => {
      const next = new Set(prev)
      expanded.nodes.forEach(n => {
        let p = drillContainmentMap.get(n.urn) ?? parentMap.get(n.urn)
        while (p) {
          next.add(p)
          p = drillContainmentMap.get(p) ?? parentMap.get(p)
        }
      })
      return next
    })
  }, [addNodes, addEdges, parentMap, displayMap, trace])

  // Entity-type → hierarchy.level lookup for auto-drill. The drill-down
  // RPC takes the *current* level and returns one level finer; we derive
  // the current level from the expanded node's entity type via the schema.
  const entityTypeLevels = useMemo(() => {
    const map = new Map<string, number>()
    schemaEntityTypes.forEach(et => {
      if (typeof et.hierarchy?.level === 'number') map.set(et.id, et.hierarchy.level)
    })
    return map
  }, [schemaEntityTypes])

  // Auto-drill on expand: when a traced node is expanded, drill into every
  // AGGREGATED edge incident to it. Each drill returns the next-finer level
  // of nodes/edges between this node's subtree and the peer's subtree;
  // mergeDrilldownIntoCanvas merges them, and `useTraceFilteredHierarchy`
  // (which reads `trace.drilldowns`) reveals them in the canvas — recursively
  // at any depth.
  //
  // Single batched call: previously this fired one /trace/expand request per
  // incident aggregated edge (concurrency-6 worker pool). A hub node with
  // 30 edges produced 30 HTTP requests. Now we collect every pair into one
  // /trace/expand-batch call; the server fans out internally and returns a
  // single merged result. The drilldowns cache still keys per (s, t, lvl)
  // so re-expanding a previously-drilled node remains a no-op.
  const autoDrillOnExpand = useCallback(async (nodeId: string) => {
    if (!trace.isTracing) return
    const node = nodes.find(n => n.id === nodeId)
    if (!node) return
    const nodeUrn = (node.data?.urn as string) ?? nodeId
    const entityType = (node.data?.type as string) ?? ''
    const currentLevel = entityTypeLevels.get(entityType)
    if (currentLevel === undefined) return  // not a leveled entity (logical/tag/etc)

    // Find AGGREGATED edges incident to this node (canvas-store edges already
    // carry the trace result's edges via the post-trace merge).
    const incidentEdges = edges.filter(e => {
      const isAgg = String(((e as any).data?.edgeType) ?? '').toUpperCase() === 'AGGREGATED'
      if (!isAgg) return false
      const s = (e as any).source ?? (e as any).sourceUrn
      const t = (e as any).target ?? (e as any).targetUrn
      return s === nodeUrn || t === nodeUrn
    })
    if (incidentEdges.length === 0) return

    const pairs = incidentEdges.map(edge => ({
      sourceUrn: (edge as any).source ?? (edge as any).sourceUrn,
      targetUrn: (edge as any).target ?? (edge as any).targetUrn,
      currentLevel,
    })).filter(p => p.sourceUrn && p.targetUrn)
    if (pairs.length === 0) return

    const merged = await trace.expandAggregatedEdgesBatch(pairs)
    if (merged) mergeDrilldownIntoCanvas(merged)
  }, [trace, nodes, edges, entityTypeLevels, mergeDrilldownIntoCanvas])

  // WHAT A COLLAPSE FREES — moved here from toggleNode, and taking several rows
  // at once, so "Collapse everything inside" prunes in ONE store write however
  // many rows it closes. Each row is judged on its own: one whose subtree
  // carries unsaved work keeps it, the rest are pruned.
  //
  // Collapse: drop every edge with an endpoint inside the collapsed
  // subtree (the node itself + all descendants). Re-expanding
  // refetches the dropped edges via `loadChildren` / drill paths so
  // the store stays clean across many expand/collapse cycles.
  //
  // Trace-mode exemption: edges merged by `/trace/v2` or
  // `autoDrillOnExpand` are tracked in
  // `useUnifiedTrace.addedEdgeIds`. We preserve the ENTIRE set —
  // both the lineage edges and the containment edges. Two reasons:
  //
  //  1. Lineage edges have no re-add path on re-expand. Neither
  //     `loadChildren` nor `autoDrillOnExpand` refetches the
  //     original `/trace/v2` lineage — it was a one-shot result.
  //     Dropping it permanently kills the trace mesh until the
  //     user re-runs the trace.
  //
  //  2. Containment edges are needed to keep the projection chain
  //     intact. `useEdgeProjection`'s `ancestorMap` walks the
  //     containment hierarchy (via `parentMap` from
  //     `useContainmentHierarchy`) to roll a drilled child's
  //     lineage edges up to its visible ancestor after collapse.
  //     If we drop the drilled containment edges, the child node
  //     stays in `canvas.nodes` but loses its parent entry — its
  //     preserved lineage edges become unprojectable, and the
  //     user sees "the ancestor lineage going into my focus node
  //     vanished".
  //
  // Trade-off: preserving trace containment means
  // `loadChildren`'s cache check (`currentChildrenCount >=
  // childCount` in `useGraphHydration.ts`) short-circuits on
  // re-expand, so browse-mode lineage between sibling children at
  // deeper levels is not re-fetched. In trace mode this is
  // acceptable — those edges are gated by
  // `useEdgeProjection`'s trace context anyway (both endpoints
  // must be in the trace context) and trace-relevant cross-edges
  // are already in `addedEdgeIds` and preserved here.
  //
  // Browse-mode collapse (no trace active) is unchanged:
  // `preserveEdgeIds === undefined` so every edge in the subtree
  // is dropped, and the next `loadChildren` re-fetches everything
  // from scratch.
  // IMPORTANT: do NOT add ``nodeId`` itself to ``subtreeIds`` —
  // only its descendants. ``removeEdgesByNodeIds`` drops every
  // edge where source OR target is in the set, so including
  // ``nodeId`` purges the parent's containment edge to
  // ``nodeId`` as well. That orphans the just-collapsed node
  // from ``useContainmentHierarchy``: the LayerColumn stops
  // rendering it (the row vanishes) AND the parent's
  // ``children.length`` drops below ``childCount`` so the
  // virtualized tree spawns a stale "↓ load N more" pill. The
  // bug only surfaced once ``useRevealSearchHit`` started
  // priming deep entities that weren't in the initial page; the
  // collapse flow was previously masked because the missing
  // child was re-fetched via the normal page-load path anyway.
  // The walk still seeds from ``nodeId`` so its descendants get
  // enumerated; we just skip adding ``nodeId`` to the removal
  // set itself.
  //
  // Only what the node DRAWS goes. A descendant drawn somewhere else — a
  // child placed in another column or group, or the anchor of another
  // column, with everything under it — is its own column's row, not
  // this one's, and stays with its lines.
  const pruneCollapsed = useCallback((nodeIds: readonly string[]) => {
    // Each subtree node, to the collapsed row it belongs to.
    const ownerOf = new Map<string, number>()
    nodeIds.forEach((nodeId, row) => {
      const drawnHere = new Set<string>()
      const drawnStack = [...(displayMap.get(nodeId)?.children ?? [])]
      while (drawnStack.length > 0) {
        const child = drawnStack.pop()!
        drawnHere.add(child.id)
        drawnStack.push(...child.children)
      }
      const drawnElsewhere = (id: string) => (displayMap.has(id) && !drawnHere.has(id))
        || promotedAnchors.has((nodeMap.get(id)?.data?.urn as string | undefined) ?? id)
      const stack: string[] = [nodeId]
      while (stack.length > 0) {
        const id = stack.pop()!
        const children = childMap.get(id)
        if (!children) continue
        for (const cid of children) {
          if (drawnElsewhere(cid)) continue
          if (!ownerOf.has(cid)) { ownerOf.set(cid, row); stack.push(cid) }
        }
      }
    })

    // Browse-mode collapse must PRUNE the subtree's descendant NODES, not
    // just their containment edges. Dropping only edges leaves each
    // descendant in `canvas.nodes` with no incoming containment edge; in a
    // rule / entity-type-scoped Context View, `useLayerAssignment` then
    // re-homes that edge-less node to its type column as a VISUAL ROOT
    // (the root priority chain resolves it by entity type), and
    // `useContainmentHierarchy` reports it parentless — so children and
    // grandchildren float up as root-level siblings and the tree scrambles.
    // Physically removing the descendants keeps collapse a true
    // subtree-hide; re-expand refetches them via `loadChildren` (the
    // backend returns each node with a correct `childCount`, including
    // draft-created intermediates, so deeper drilling still works).
    //
    // Falls back to edge-only cleanup when:
    //   • a trace is active — trace-merged edges have no re-add path and
    //     `useTraceFilteredHierarchy` already hides non-context orphans, so
    //     the existing preserve-edges behaviour is retained; or
    //   • the subtree carries UNSAVED work. Pruning + refetch would make
    //     in-progress authoring vanish from the canvas. Unsaved work has three
    //     representations in this app, so the guard checks all three:
    //       (1) a subtree NODE with an isPending overlay (create/modify/delete);
    //       (2) a pending containment EDGE incident to the subtree — a
    //           reparented / "Move to…" node is a SAVED, markerless node whose
    //           pending marker lives on the NEW edge (useReparentNode.
    //           restageContainment); pruning the node would drop it from the
    //           canvas until a manual re-expand; and
    //       (3) a staged property edit (rename/update) in stagedChangesStore
    //           targeting a subtree node — these carry NO canvas marker at all.
    //     `removeEdgesByNodeIds` already preserves unsaved edges in that fallback.
    // One pass over each of the three, whatever the number of rows.
    const { nodes: storeNodes, edges: storeEdges } = useCanvasStore.getState()
    const unsaved = new Set<number>()
    const urnOwner = new Map<string, number>()
    for (const n of storeNodes) {
      const row = ownerOf.get(n.id)
      if (row === undefined) continue
      urnOwner.set((n.data?.urn as string | undefined) ?? n.id, row)
      if (n.data?.isPending) unsaved.add(row)
    }
    for (const e of storeEdges) {
      if (!e.data?.isPending) continue
      for (const end of [e.source, e.target]) {
        const row = ownerOf.get(end)
        if (row !== undefined) unsaved.add(row)
      }
    }
    for (const c of useStagedChangesStore.getState().changes) {
      const row = ownerOf.get(c.targetId) ?? (c.targetUrn ? urnOwner.get(c.targetUrn) : undefined)
      if (row !== undefined) unsaved.add(row)
    }
    const prunable = traceActive ? [] : [...ownerOf].filter(([, row]) => !unsaved.has(row)).map(([id]) => id)

    if (prunable.length > 0) {
      // Atomic node + incident-edge removal.
      removeStoreNodes(prunable)
      // Drop the pruned descendants from `expandedNodes` so a re-expand
      // starts from a clean single level instead of resurrecting stale
      // expansion state that points at nodes no longer in the store.
      setExpandedNodes((prev) => {
        const next = new Set(prev)
        for (const id of prunable) next.delete(id)
        return next
      })
    }
    // else — the subtree carries UNSAVED work: leave it FULLY intact in the
    // store (no node or edge removal). The visual collapse is driven by
    // `expandedNodes` alone, so the rows are hidden regardless; keeping every
    // containment edge means no SAVED descendant is orphaned. Dropping the
    // saved edges here (the old `removeEdgesByNodeIds` fallback) is exactly
    // what re-homed those descendants as root-level siblings — the
    // expand/collapse "scramble" that recurs whenever the subtree mixes saved
    // nodes with new/renamed (pending) ones. Re-expand re-renders straight from
    // the intact store (loadChildren short-circuits on the already-satisfied
    // childCount, nothing duplicates), and every in-progress create / rename /
    // reparent survives.

    // Synchronous companion: drop matching entries in the aggregated-edge
    // map too. Otherwise stale child-level aggregated edges linger for up
    // to 500 ms (until the debounced fetchAggregated refreshes), producing
    // a flicker after collapse. Resolve subtree URNs from displayMap so
    // we don't depend on id == urn invariants.
    const subtreeUrns = new Set<string>()
    for (const id of ownerOf.keys()) {
      const u = (displayMap.get(id)?.data?.urn as string | undefined) ?? id
      if (u) subtreeUrns.add(u)
    }
    if (subtreeUrns.size > 0) purgeAggregatedEdgesIncidentToUrns(subtreeUrns)
  }, [displayMap, childMap, removeStoreNodes, purgeAggregatedEdgesIncidentToUrns, traceActive, promotedAnchors, nodeMap])

  const toggleNode = useCallback(async (nodeId: string) => {
    // TRACE MODE: expansion belongs to the overlay. Opening a card is a
    // re-projection of the walk model the session already holds — no fetch,
    // no store write, and nothing to undo when the trace ends.
    if (overlayRef.current?.active) {
      overlayRef.current.toggle(nodeId)
      recordTraceExpansionSoon()
      return
    }
    // Still walking: the columns are showing BROWSE and its chevrons look
    // live, but expanding one would fetch children into the store with
    // nothing to undo it when the trace exits. A no-op, never a fall-through.
    if (traceWriteLocked()) return

    const node = displayMap.get(nodeId)

    if (node?.isLogical) {
      setExpandedNodes((prev) => {
        const next = new Set(prev)
        if (next.has(nodeId)) next.delete(nodeId)
        else next.add(nodeId)
        return next
      })
      return
    }

    // A child load for this node is already in flight (expand started by an
    // earlier click). Ignore repeat clicks until it settles: without this,
    // an impatient second click would read committed state as expanded,
    // collapse the node, and cancelChildLoad() the in-flight fetch — forcing
    // a third click to actually load. The loading spinner provides feedback
    // meanwhile; collapse works normally once the load completes (finally
    // clears pendingLoadRef).
    if (pendingLoadRef.current.has(nodeId)) return

    // Decide from what the reader clicked on: the committed expansion. Not
    // from inside the updater — React runs an updater at once only when
    // nothing else is queued for this component, so on a busy canvas (a
    // store write, a page landing) it waited for the next render, this read
    // "was collapsed", and a collapse ran the expand path: the row closed but
    // nothing it drew was pruned, and its load in flight was not cancelled.
    const wasExpanded = expandedNodesRef.current.has(nodeId)
    setExpandedNodes((prev) => {
      const next = new Set(prev)
      if (wasExpanded) next.delete(nodeId)
      else next.add(nodeId)
      return next
    })

    // Trigger fetch only when expanding, and only once per node (guard against rapid clicks).
    if (!wasExpanded && !pendingLoadRef.current.has(nodeId)) {
      pendingLoadRef.current.add(nodeId)
      try {
        // Browse path: loadChildren fetches the children + their lineage
        // edges (via getChildrenWithEdges with includeLineageEdges:true).
        // Trace path: also batch-drill the AGGREGATED edges incident to
        // this node so the server returns the next-finer level of trace
        // edges between this node's subtree and its peers' subtrees. The
        // density-tier renderer now absorbs the result; the historical
        // reason this was disabled (canvas overload) no longer applies.
        await announceChildLoad(nodeId)
        if (trace.isTracing) {
          // Fire-and-forget: drill runs in the background and merges into
          // the canvas as it returns. No await — the children are already
          // visible from loadChildren above.
          void autoDrillOnExpand(nodeId)
        }
      } finally {
        pendingLoadRef.current.delete(nodeId)
      }
    } else if (wasExpanded) {
      // User collapsed — drop any pending/in-flight child load so a
      // slow response doesn't repopulate a now-collapsed subtree.
      cancelChildLoad(nodeId)
      // …and free what it drew.
      pruneCollapsed([nodeId])
    }
  }, [displayMap, announceChildLoad, cancelChildLoad, trace.isTracing, autoDrillOnExpand, traceWriteLocked, recordTraceExpansionSoon, pruneCollapsed])




  // ── OPEN WHAT IS INSIDE, a level at a time (useExpandBelow) ──────────────
  // From an entity's menu, the selection bar, and ⇧→ / ⇧← on a row. One
  // expansion update per level, each container's first page through the
  // loader the chevron uses; every level only when the reader switches it on.
  // During a trace the run walks the overlay's cards instead — it opens only
  // what the trace holds, and fetches nothing.
  const expandDepthMode = usePreferencesStore((s) => s.expandDepthMode) ?? 'level'
  const setExpandDepthMode = usePreferencesStore((s) => s.setExpandDepthMode)
  const traceTree = useMemo(() => {
    const kids = new Map<string, string[]>()
    const parents = new Map<string, string>()
    for (const lane of overlay.view?.lanes ?? []) {
      for (const [urn, card] of lane.cards) {
        const held = (lane.childrenOf.get(urn) ?? []).flatMap((kid) => {
          const child = lane.cards.get(kid)
          return child ? [child.id] : []
        })
        kids.set(card.id, held)
        for (const kid of held) parents.set(kid, card.id)
      }
    }
    return { kids, parents }
  }, [overlay.view])
  const browseTree = useMemo<ExpandTree>(() => ({
    expanded: expandedNodes,
    childrenOf: (id) => displayMap.get(id)?.children.map((c) => c.id) ?? [],
    isContainer: (id) => {
      const row = displayMap.get(id)
      return !!row && (row.children.length > 0 || Number(row.data?.childCount ?? 0) > 0)
    },
  }), [expandedNodes, displayMap])
  const traceExpandTree = useMemo<ExpandTree>(() => ({
    expanded: overlay.traceExpansion,
    childrenOf: (id) => traceTree.kids.get(id) ?? [],
    isContainer: (id) => (traceTree.kids.get(id)?.length ?? 0) > 0,
  }), [overlay.traceExpansion, traceTree])
  const expandTree = overlay.active ? traceExpandTree : browseTree
  const rowLabel = useCallback((id: string) => renderMap.get(id)?.name || id, [renderMap])
  const {
    expand: runExpand, cancel: cancelExpand, resume: resumeExpand, running: expanding, paused: expandPaused, isRunning: isExpandRunning,
  } = useExpandBelow(overlay.active ? {
    ...traceExpandTree,
    parentOf: (id) => traceTree.parents.get(id),
    open: (ids) => { overlayRef.current?.expandPath(ids); recordTraceExpansionSoon() },
    loading: EMPTY_LOADING,
    loadedCount: () => useCanvasStore.getState().nodes.length,
    labelOf: rowLabel,
  } : {
    ...browseTree,
    parentOf: (id) => parentMap.get(id),
    // One update for the level. The first pages are asked for below, so the
    // auto-first-page effect is told they are in hand.
    open: (ids) => setExpandedNodes((prev) => {
      const next = new Set(prev)
      for (const id of ids) next.add(id)
      return next
    }),
    loadFirstPage: (id) => {
      markFirstPageHandled(id)
      return loadChildrenSorted(id)
    },
    // A level's small containers (their whole first page fits one page) come
    // in batches, one request and one canvas update for up to 50 of them; a
    // larger one pages on its own, as its column's Load more does.
    loadFirstPages: (ids) => {
      for (const id of ids) markFirstPageHandled(id)
      const small = new Set(ids.filter(id => Number(displayMap.get(id)?.data?.childCount ?? Infinity) <= CHILDREN_PAGE_SIZE))
      return Promise.allSettled([
        loadChildrenBatchSorted([...small]),
        ...ids.filter(id => !small.has(id)).map(id => loadChildrenSorted(id)),
      ])
    },
    cancelLoad: cancelChildLoad,
    loading: loadingNodes,
    loadedCount: () => useCanvasStore.getState().nodes.length,
    firstPageSize: (id) => Math.min(Number(displayMap.get(id)?.data?.childCount ?? 0), CHILDREN_PAGE_SIZE),
    labelOf: rowLabel,
  })
  // While the walk runs and nothing is drawn yet, there is nothing to open:
  // the columns still show browse, and opening it would write the store.
  const expandOffered = !traceActive || overlay.active
  useEffect(() => { expandRunningRef.current = isExpandRunning }, [isExpandRunning])
  // A run walks the tree it began on. Starting a trace, its cards arriving, or leaving it ends
  // one — a run paused over browse rows has nothing to go on with over a trace's cards.
  const expandTreeKind = !traceActive ? 'browse' : overlay.active ? 'trace' : 'walk'
  const expandTreeKindRef = useRef(expandTreeKind)
  useEffect(() => {
    if (expandTreeKindRef.current === expandTreeKind) return
    expandTreeKindRef.current = expandTreeKind
    cancelExpand()
  }, [expandTreeKind, cancelExpand])
  const expandRows = useCallback((ids: readonly string[]) => {
    if (expandOffered) runExpand(ids, expandDepthMode === 'all')
  }, [expandOffered, runExpand, expandDepthMode])
  // The open rows beneath `ids`, and the outermost of them (each row's nearest
  // open ancestor below the root is the root itself, or none).
  const openBeneath = useCallback((ids: readonly string[]) => {
    const below: string[] = []
    const outer: string[] = []
    const seen = new Set<string>()
    const stack = ids.flatMap((id) => expandTree.childrenOf(id).map((kid) => ({ id: kid, underOpen: false })))
    while (stack.length > 0) {
      const { id, underOpen } = stack.pop()!
      if (seen.has(id)) continue
      seen.add(id)
      const open = expandTree.expanded.has(id)
      if (open) {
        below.push(id)
        if (!underOpen) outer.push(id)
      }
      for (const kid of expandTree.childrenOf(id)) stack.push({ id: kid, underOpen: underOpen || open })
    }
    return { below, outer }
  }, [expandTree])
  // What Collapse closes for these rows. COLLAPSE EVERYTHING INSIDE: the roots
  // stay open on their first level and every row beneath them closes. With
  // nothing open beneath — straight after one "Expand next level" — it closes
  // the roots themselves instead ("Collapse"), so the way back from the last
  // step is always offered.
  const collapseTargets = useCallback((ids: readonly string[]) => {
    const roots = outermost(ids, overlay.active ? (id) => traceTree.parents.get(id) : (id) => parentMap.get(id))
    const { below, outer } = openBeneath(roots)
    if (below.length > 0) return { below, outer, self: false }
    const open = roots.filter((id) => expandTree.expanded.has(id))
    return { below: open, outer: open, self: open.length > 0 }
  }, [overlay.active, traceTree, parentMap, openBeneath, expandTree])
  // ...and what those rows drew is freed (pruneCollapsed), in one store write.
  const collapseInside = useCallback((ids: readonly string[]) => {
    if (overlayRef.current?.active) {
      const { below } = collapseTargets(ids)
      for (const id of below) overlayRef.current.toggle(id)
      if (below.length > 0) recordTraceExpansionSoon()
      return
    }
    if (traceWriteLocked()) return
    if (expanding) cancelExpand()
    const { below, outer } = collapseTargets(ids)
    if (below.length === 0) return
    for (const id of below) if (loadingNodes.has(id)) cancelChildLoad(id)
    setExpandedNodes((prev) => {
      const next = new Set(prev)
      for (const id of below) next.delete(id)
      return next
    })
    pruneCollapsed(outer)
  }, [collapseTargets, recordTraceExpansionSoon, traceWriteLocked, expanding, cancelExpand, loadingNodes, cancelChildLoad, pruneCollapsed])
  /** What Expand and Collapse would do for these rows, for the menu and the bar. */
  const expandChoices = useCallback((ids: readonly string[]) => {
    const roots = outermost(ids, overlay.active ? (id) => traceTree.parents.get(id) : (id) => parentMap.get(id))
    const collapse = collapseTargets(roots)
    return {
      canExpand: nextLevel(roots, expandTree).ids.length > 0,
      canCollapse: collapse.below.length > 0,
      collapseLabel: collapse.self ? 'Collapse' : 'Collapse everything inside',
      // The run paused at a checkpoint is the one these rows started.
      paused: isPausedOn(expandPaused, roots) ? expandPaused : null,
    }
  }, [overlay.active, traceTree, parentMap, expandTree, collapseTargets, expandPaused])
  // ⇧→ / ⇧← on a focused row. One identity for LayerColumn's memo.
  const expandRowsRef = useRef(expandRows)
  const collapseInsideRef = useRef(collapseInside)
  useEffect(() => {
    expandRowsRef.current = expandRows
    collapseInsideRef.current = collapseInside
  }, [expandRows, collapseInside])
  const expandRowBelow = useCallback((id: string) => expandRowsRef.current([id]), [])
  const collapseRowInside = useCallback((id: string) => collapseInsideRef.current([id]), [])
  // The menu's rows, for the entity right-clicked or the selection it is part
  // of: Expand (with its All levels switch), Collapse everything inside — or,
  // while a run is going, the way to stop it; paused, on the rows it started
  // from, its choices. Elsewhere a paused run leaves the menu as it was: the
  // canvas is not busy, and an Expand there replaces it.
  const expandMenuActions = useMemo<ContextMenuAction[]>(() => {
    const { target, isOpen } = interactions.state.contextMenu
    // Only while the menu is open: its target outlives it, and this walks the
    // open tree beneath — on every page that lands during a run, otherwise.
    if (!isOpen || !expandOffered || !target || target.type !== 'node') return []
    const ids = menuSelection(target.id, selectedNodeIds)
    if (expanding && !expandPaused) {
      return [{ id: 'expand-stop', label: 'Stop opening', icon: 'CircleStop', onClick: cancelExpand }]
    }
    const { canExpand, canCollapse, collapseLabel, paused } = expandChoices(ids)
    if (paused) return pausedMenuActions(paused, resumeExpand, cancelExpand)
    const all = expandDepthMode === 'all'
    return [
      ...(canExpand ? [{
        id: 'expand-below',
        label: all ? 'Expand all levels' : 'Expand next level',
        icon: all ? 'ChevronsDown' as const : 'ChevronDown' as const,
        shortcut: '⇧→',
        toggle: { label: 'All levels', checked: all, onChange: (on: boolean) => setExpandDepthMode(on ? 'all' : 'level') },
        onClick: () => expandRows(ids),
      }] : []),
      ...(canCollapse ? [{
        id: 'collapse-inside',
        label: collapseLabel,
        icon: 'ChevronsUp' as const,
        shortcut: '⇧←',
        onClick: () => collapseInside(ids),
      }] : []),
    ]
  }, [interactions.state.contextMenu, expandOffered, selectedNodeIds, expanding, expandPaused, cancelExpand, resumeExpand,
    expandChoices, expandDepthMode, setExpandDepthMode, expandRows, collapseInside])
  // The selection bar's: the same, for every entity held.
  const selectionExpand = useMemo(() => {
    if (!expandOffered || bulkSelection.length === 0) return undefined
    const { canExpand, canCollapse, collapseLabel, paused } = expandChoices(bulkSelection)
    const going = expanding && !expandPaused
    if (!canExpand && !canCollapse && !going && !paused) return undefined
    return {
      collapseLabel,
      allLevels: expandDepthMode === 'all',
      onToggleAllLevels: () => setExpandDepthMode(expandDepthMode === 'all' ? 'level' : 'all'),
      onExpand: canExpand ? () => expandRows(bulkSelection) : undefined,
      onCollapse: canCollapse ? () => collapseInside(bulkSelection) : undefined,
      running: going,
      paused: paused ? { ...paused, onResume: resumeExpand } : undefined,
      onCancel: cancelExpand,
    }
  }, [expandOffered, bulkSelection, expandChoices, expanding, expandPaused, expandDepthMode, setExpandDepthMode, expandRows,
    collapseInside, cancelExpand, resumeExpand])

  // `traceContextSet` now comes directly from useTraceFilteredHierarchy above
  // (single source of truth for both filtering and edge projection).

  // NO hover state here. What a hover changes — lit and dimmed rows and
  // lines, a hovered entity's own lines in On Hover / Adaptive, an open
  // container's lines it stood aside for, the Anchor Rail — is the overlay's
  // to draw (hoverSpotlight.ts). As canvas state, every row the pointer
  // crossed re-rendered this component, every column and every row:
  // 100–180 ms of main thread each (measured 2026-09-21).

  // Layer-index map: nodeId → layer ordinal (Source=0, Staging=1, …).
  // Drives reverse-flow detection — projected edges where target.layerIdx <
  // source.layerIdx get `isReverseFlow:true` so the renderer can route them
  // through the dedicated lane below the columns. Lazily-cheap: O(N) once
  // per layer assignment change.
  const nodeLayerIndexMap = useMemo(() => {
    const layerOrdinal = new Map<string, number>()
    sortedLayers.forEach((l, i) => layerOrdinal.set(l.id, i))
    const byNode = new Map<string, number>()
    nodeLayerMap.forEach((layerId, nodeId) => {
      const idx = layerOrdinal.get(layerId)
      if (typeof idx === 'number') byNode.set(nodeId, idx)
    })
    return byNode
  }, [sortedLayers, nodeLayerMap])

  // Edge projection — BROWSE only. In trace mode the overlay's own wire
  // ledger has already decided the grain (see traceWireLedger), so the
  // projection would be re-deciding it from a store that holds none of the
  // trace's lineage anyway.
  // WHILE THE OVERLAY DRAWS, give the projection nothing. Its output is
  // already discarded (the wires come from the trace's own ledger), but it
  // was being handed the BROWSE lineage against the TRACE's node map — so
  // every browse edge with an endpoint outside the trace picture resolved to
  // nothing and was counted as "hidden", inflating the missing-connections
  // chip on every real trace and firing the projection's console.warn. It
  // also spent an O(E) pass per render to produce that.
  //
  // Keyed on `overlay.active`, not `traceActive`: during the walk the canvas
  // is still showing BROWSE and must keep its wires and its honest count.
  // Where the lineage endpoints the canvas does not draw live, so their lines
  // roll up to a container on screen, or into the column they belong to,
  // rather than read as leaving the view. Always on: it is how the canvas
  // tells in-view from outside. Browse only, as the projection below.
  // Drawn rows with no loaded parent are asked too: a row placed in another
  // column than the closed row above it must not be counted twice. So are
  // anchors with no loaded parent: a cell to what holds one counts its
  // column's flows too.
  const unparented = useMemo(() => unparentedRows(nodesByLayer, parentMap, promotedAnchors),
    [nodesByLayer, parentMap, promotedAnchors])
  // A selected container's own roll-ups (useContainerRollups) are placed as
  // a holder's are: their far ends get chains, and the projection keeps of
  // each only what the rows it reaches do not carry.
  const chainedCells = useMemo(() => containerEdges.size === 0 ? aggregatedEdges
    : new Map<string, { aggregated: AggregatedEdgeInfo }>([
      ...[...containerEdges].map(([id, aggregated]) => [id, { aggregated }] as const),
      ...aggregatedEdges,
    ]), [aggregatedEdges, containerEdges])
  const extraCells = useMemo(() => containerEdges.size === 0 ? holderEdges
    : new Map([...containerEdges, ...holderEdges]), [holderEdges, containerEdges])
  const ancestorChains = useAncestorChains(showLineageFlow && !overlay.active, isContainmentEdge,
    renderMap, promotedAnchors, chainedCells, unparented)
  // A Connections search's matches: this view's only, and none while the
  // overlay draws a trace, whose wires come from its own ledger. An end the
  // canvas has not loaded is filed by the containers the search answered
  // with, as useAncestorChains files lineage's.
  const searchEdges = !overlay.active && searchViewId === connectionsViewId ? matchedEdges : NO_MATCHED_EDGES
  const projectionChains = useMemo(() => {
    if (!ancestorChains || searchEdges.length === 0) return ancestorChains
    const chains = new Map(ancestorChains)
    for (const m of searchEdges) {
      if (m.sourceChain.length > 0 && !chains.has(m.source)) chains.set(m.source, m.sourceChain)
      if (m.targetChain.length > 0 && !chains.has(m.target)) chains.set(m.target, m.targetChain)
    }
    return chains
  }, [ancestorChains, searchEdges])
  const { visibleLineageEdges: browseVisibleLineageEdges, unresolvedEdgeCount, offCanvasByNode } = useEdgeProjection({
    edges: overlay.active ? (EMPTY_EDGES as typeof edges) : edges,
    aggregatedEdges: overlay.active ? (EMPTY_AGG_EDGES as typeof aggregatedEdges) : aggregatedEdges,
    nodesByLayer: renderByLayer, expandedNodes,
    displayFlat: renderFlat, displayMap: renderMap, urnToIdMap,
    showLineageFlow, isTracing: overlay.active,
    traceContextSet, isContainmentEdge,
    suppressedAggEdgeKeys,
    // Delegation reads the containment parents to tell when an open
    // container's line is covered by its children's lines.
    browseBundleParentMap: parentMap,
    nodeLayerIndexMap,
    // Hiding a type is real: the projection drops those relationships per
    // group member. While the OVERLAY draws it is already fed EMPTY_EDGES,
    // and the trace's own hidden set is ephemeral, so browse's persisted
    // set has no say there.
    hiddenEdgeTypes: overlay.active ? EMPTY_TYPE_SET : connectionVisibility.hiddenTypes,
    ancestorChains: projectionChains,
    // An anchor is drawn as its column: lineage naming it is in the view.
    promotedAnchors,
    holderEdges: overlay.active ? NO_HOLDER_EDGES : extraCells,
    // A view open to its whole data source holds every partner somewhere.
    openScope: activeEntityScope === 'all',
    searchEdges,
  })

  // A TRACE'S HIDDEN TYPES ARE ITS OWN. A trace is a transient investigation
  // and must not permanently reshape browse, so this set is ephemeral state
  // here and the persisted browse set is neither read nor written while the
  // overlay draws. Keyed on `overlay.active` (the same signal the projection
  // uses): during the WALK the board is still browse, so browse's own set is
  // still the one in force. Reset as the trace ends or the focus changes —
  // React's "adjusting state when a prop changes", not an effect, which
  // would draw one committed frame under the previous trace's set.
  const [traceHiddenTypes, setTraceHiddenTypes] = useState<ReadonlySet<string>>(EMPTY_TYPE_SET)
  const [traceHiddenScope, setTraceHiddenScope] = useState({ tracing: overlay.active, focus: canvasTrace.tracedUrn })
  if (traceHiddenScope.tracing !== overlay.active || traceHiddenScope.focus !== canvasTrace.tracedUrn) {
    setTraceHiddenScope({ tracing: overlay.active, focus: canvasTrace.tracedUrn })
    setTraceHiddenTypes(EMPTY_TYPE_SET)
  }

  // ONE CONTROL FOR BROWSE AND TRACE, two places to put the answer. While
  // the overlay draws, every toggle lands in the ephemeral set above and
  // NEVER in the persisted store — the routing is what makes that
  // impossible, not a guard inside the store.
  const { toggle: toggleBrowseType, solo: soloBrowseType, showAll: showAllBrowseTypes } = connectionVisibility
  const toggleConnectionType = useCallback((type: string) => {
    if (!overlay.active) { toggleBrowseType(type); return }
    const key = type.toUpperCase()
    setTraceHiddenTypes(prev => {
      const next = new Set(prev)
      if (!next.delete(key)) next.add(key)
      return next.size === 0 ? EMPTY_TYPE_SET : next
    })
  }, [overlay.active, toggleBrowseType])

  const soloConnectionType = useCallback((type: string, allTypes: string[]) => {
    if (!overlay.active) { soloBrowseType(type, allTypes); return }
    // Same semantics as the store's: hide every type the panel knows about
    // except this one, which over a single type hides nothing.
    const key = type.toUpperCase()
    const rest = [...new Set(allTypes.map(t => t.toUpperCase()))].filter(t => t !== key)
    setTraceHiddenTypes(rest.length === 0 ? EMPTY_TYPE_SET : new Set(rest))
  }, [overlay.active, soloBrowseType])

  const showAllConnectionTypes = useCallback(() => {
    if (!overlay.active) { showAllBrowseTypes(); return }
    setTraceHiddenTypes(EMPTY_TYPE_SET)
  }, [overlay.active, showAllBrowseTypes])

  // WHICH WAY A TRACE WIRE RUNS is a question about the TRACE's board, and
  // the trace's board is its lanes — a card the walk brought in is in none
  // of the browse layers, so `nodeLayerIndexMap` answers "nothing" for it
  // (see traceWireDirection for what that cost). Lanes arrive in the view's
  // own layer order.
  const traceLanes = overlay.view?.lanes
  const traceLaneIndex = useMemo(() => buildTraceLaneIndex(traceLanes), [traceLanes])

  // THE TRACE'S OWN WIRES: one line per flow, at the one grain the reader's
  // expansion has earned. Endpoints are card ids (a Context View node id IS
  // its urn), which is what LineageFlowOverlay anchors on.
  const visibleLineageEdges = useMemo(() => {
    if (!overlay.active || !overlay.view) return browseVisibleLineageEdges
    // HIDING A TYPE MID-TRACE IS A WIRE FILTER, NOT A RE-TRACE: the native
    // walk takes no edge-type argument, so re-running it would change
    // nothing. A wire survives when it carries a type nobody hid — or no
    // type at all, which is not something we can filter on. Its count is a
    // WEIGHT, not a member list, so a mixed wire keeps its full count and
    // only loses the hidden type from its row.
    return overlay.view.wires
      .filter(w => traceHiddenTypes.size === 0 || w.types.length === 0
        || w.types.some(t => !traceHiddenTypes.has(t.toUpperCase())))
      .map(w => ({
        id: w.id,
        source: w.source,
        target: w.target,
        edgeCount: w.edgeCount,
        isBundled: w.isBundled,
        kind: w.kind,
        types: w.types.filter(t => !traceHiddenTypes.has(t.toUpperCase())),
        // A rollup or residual wire IS a summary and must draw dashed.
        isGhost: w.kind !== 'raw',
        // Both ends must be placed before a wire is called reverse: the flag
        // re-routes the line through the overlay's back-arc and lands in the
        // panel's `←` column, so an unplaced endpoint must read as "unknown",
        // never as Source.
        isReverseFlow: isReverseTraceWire(w, traceLaneIndex),
      }))
  }, [overlay.active, overlay.view, browseVisibleLineageEdges, traceHiddenTypes, traceLaneIndex])

  // The line the relationship drawer is open on, as it is drawn now. While the drawer is open it
  // stays drawn (whatever the density mode), glowing, and clear of the drawer — the reader sees
  // what they are reading about. Nothing else dims for it: the rest of the lineage stays in view.
  const openLine = useMemo(
    () => (drawerEdge ? lineForTarget(drawerEdge, visibleLineageEdges) : null),
    [drawerEdge, visibleLineageEdges],
  )
  const openLineEnds = openLine ? `${openLine.source}\n${openLine.target}` : null
  useEffect(() => {
    const container = horizontalScrollRef.current
    if (!openLineEnds || !container) return
    return keepClearOfDrawer(container, openLineEnds.split('\n'))
  }, [openLineEnds])
  // Its two ends, marked on their cards as the drawer names them (From / To) — the click on the
  // line took the selection, and nothing dims for it.
  const openLineTwoWay = !!openLine?.isBidirectional
  const lineEnds = useMemo(() => {
    if (!openLineEnds) return null
    const [from, to] = openLineEnds.split('\n')
    return { from, to, twoWay: openLineTwoWay }
  }, [openLineEnds, openLineTwoWay])

  // Publish the projected lineage edge set to the canvas store so panels
  // outside the canvas (EntityDrawer's Lineage section) can mirror exactly
  // what the user sees. THIS IS A LEGAL WRITE DURING A TRACE: `visibleEdges`
  // is the "what is on screen right now" mirror, not graph content — the
  // no-writes invariant covers `nodes`/`edges`, the things exiting a trace
  // has to restore. During a trace this correctly publishes the overlay's
  // own wires, so the drawer agrees with the canvas. `visibleLineageEdges` already excludes containment
  // and rolls leaf-level edges up to visible ancestors. Dedup by
  // id-fingerprint — upstream memos can return a new array reference even
  // when content is identical, and a naive ref-based dep would cause repeated
  // store writes feeding back into a render loop.
  const visibleLineageEdgesFingerprint = useMemo(
    () => visibleLineageEdges.map((e: { id: string }) => e.id).join('|'),
    [visibleLineageEdges],
  )
  const visibleLineageEdgesRef = useRef(visibleLineageEdges)
  visibleLineageEdgesRef.current = visibleLineageEdges
  useEffect(() => {
    setVisibleEdges(visibleLineageEdgesRef.current as LineageEdge[])
    // No cleanup-reset: avoids a second store write per cycle. Stale data
    // on unmount gets overwritten by the next canvas mount; the consumer
    // (LineageNeighbors) falls back to raw `edges` when empty.
  }, [visibleLineageEdgesFingerprint, setVisibleEdges])

  // The lines the canvas can draw. A line that stands aside for its
  // children's finer ones (`isDelegated`) draws only while one of its ends is
  // hovered, from the hover pool, so it takes no slot in a budget, adds to no
  // count, and makes no ribbon or Flows row of its own.
  const drawableLineageEdges = useMemo(
    () => visibleLineageEdges.filter(e => !e.isDelegated),
    [visibleLineageEdges],
  )
  // The lines a Connections search lights: those that draw one of its matches.
  const searchLines = useMemo(
    () => drawableLineageEdges.filter(e => e.searchMatches > 0),
    [drawableLineageEdges],
  )

  // Render-mode resolution: `raw` shows every projected edge; `stubs`
  // suppresses ambient edges in favour of per-node indicators (hover /
  // selection materializes); `click` is `stubs` with the selection alone
  // materializing (no hover pool, no hover spotlight); `auto` renders everything below
  // `autoStubThreshold` and switches to a BUDGETED presentation above it.
  // A trace bypasses it: the walk already bounds its lines and every trace
  // wire draws. Display › Edge Density says so.
  const isStubsMode = useMemo(() => {
    // Trace mode: the flow IS the point, and the walk budget already
    // bounds the edge count — every trace wire draws, no stub culling.
    if (overlay.active) return false
    if (lineageRenderMode === 'raw') return false
    if (lineageRenderMode === 'stubs' || lineageRenderMode === 'click') return true
    return drawableLineageEdges.length > autoStubThreshold
  }, [overlay.active, lineageRenderMode, drawableLineageEdges.length, autoStubThreshold])

  // The ambient budget ranks by `bySignificance` (lineDensity.ts): how many
  // lines a line replaces, never the weight it stands for.

  // Adaptive ambient budget. Above the threshold, "Adaptive" adapts
  // instead of cliffing (old behavior: all ambient edges vanished at
  // once) or dumping (interim behavior: a 40k-path hairball): the
  // STRONGEST flows render ambiently up to the budget, and the long
  // tail is declared — per-node in/out indicators carry presence +
  // counts, and a status chip reports "showing N strongest of M" with
  // escalation to All Edges. Nothing is lost silently; the canvas stays
  // readable; SVG path count stays bounded regardless of graph size.
  const rankedAmbientEdges = useMemo(() => {
    if (!isStubsMode || lineageRenderMode !== 'auto') return null
    return [...drawableLineageEdges].sort(bySignificance).slice(0, autoStubThreshold)
  }, [isStubsMode, lineageRenderMode, drawableLineageEdges, autoStubThreshold])

  // Effective edge set passed to the renderer, plus the shown/total
  // bookkeeping the status chips surface. Focus (every selected entity /
  // trace anchor) materializes incident edges in every stub-y mode, but a hub's fan is
  // ALSO capped at the strongest `autoStubThreshold` — 650 curves at once is
  // noise; the Lineage Lens enumerates the full fan properly and the chip
  // points there. A HOVERED entity's lines follow the same rule, drawn by
  // the overlay from `hoverPool` so a hover never re-renders the canvas.
  const basePresentation = useMemo(() => {
    if (!isStubsMode) {
      return { edges: visibleLineageEdges, ambientShown: 0, ambientTotal: 0, focusShown: 0, focusTotal: 0 }
    }
    const ambient = rankedAmbientEdges ?? []
    const ambientTotal = lineageRenderMode === 'auto' ? drawableLineageEdges.length : 0
    const focusIds = new Set<string>(selectedNodeIds)
    // Every seed of a combined trace anchors its lines, not just the first.
    if (overlay.active) for (const id of traceFocusIdSet) focusIds.add(id)
    if (focusIds.size === 0) {
      return { edges: ambient, ambientShown: ambient.length, ambientTotal, focusShown: 0, focusTotal: 0 }
    }
    const focusAll = drawableLineageEdges.filter(e =>
      focusIds.has(e.source) || focusIds.has(e.target)
    )
    const focus = focusAll.length > autoStubThreshold
      ? [...focusAll].sort(bySignificance).slice(0, autoStubThreshold)
      : focusAll
    if (ambient.length === 0) {
      return { edges: focus, ambientShown: 0, ambientTotal, focusShown: focus.length, focusTotal: focusAll.length }
    }
    const focusIdsSet = new Set(focus.map(e => e.id))
    return {
      edges: [...focus, ...ambient.filter(e => !focusIdsSet.has(e.id))],
      ambientShown: ambient.length,
      ambientTotal,
      focusShown: focus.length,
      focusTotal: focusAll.length,
    }
  }, [isStubsMode, lineageRenderMode, rankedAmbientEdges, visibleLineageEdges, drawableLineageEdges, autoStubThreshold, selectedNodeIds, overlay.active, traceFocusIdSet])
  // A search's lit lines, on top: in All Edges every one is drawn already; in
  // a budget, the lines with the most matches up to SEARCH_LINE_CAP, and how
  // many it lit in all.
  const edgePresentation = useMemo(() => {
    const searchTotal = searchLines.length
    if (!isStubsMode || searchTotal === 0) return { ...basePresentation, searchShown: searchTotal, searchTotal }
    const lit = searchTotal > SEARCH_LINE_CAP
      ? [...searchLines].sort((a, b) => b.searchMatches - a.searchMatches || bySignificance(a, b)).slice(0, SEARCH_LINE_CAP)
      : searchLines
    const drawn = new Set(basePresentation.edges.map(e => e.id))
    return {
      ...basePresentation,
      edges: [...basePresentation.edges, ...lit.filter(e => !drawn.has(e.id))],
      searchShown: lit.length,
      searchTotal,
    }
  }, [basePresentation, searchLines, isStubsMode])
  // The open line is drawn whatever the mode would otherwise show.
  const effectiveLineageEdges = useMemo(() => (
    openLine && !edgePresentation.edges.some(e => e.id === openLine.id)
      ? [...edgePresentation.edges, openLine]
      : edgePresentation.edges
  ), [edgePresentation.edges, openLine])

  // ── Fold distant layers (useLayerFold, layerFold.ts) ────────────────────
  // The layer each RENDERED row lives in: the browse map, or in trace mode
  // the lanes' own — a trace draws cards the browse tree does not hold.
  const renderLayerOf = useMemo(() => {
    if (!traceRender) return nodeLayerMap
    const map = new Map<string, string>()
    traceRender.byLayer.forEach((roots, layerId) => {
      const stack = [...roots]
      while (stack.length > 0) {
        const node = stack.pop()!
        map.set(node.id, layerId)
        stack.push(...node.children)
      }
    })
    return map
  }, [traceRender, nodeLayerMap])
  // Folding is offered only while `canvasLayerFoldEnabled` is on, and even
  // then each reader opts in (`canvasFoldLayers`, off by default).
  const layerFoldOffered = useFeature('canvasLayerFoldEnabled')
  const foldLayersEnabled = usePreferencesStore((s) => s.canvasFoldLayers)
  const setFoldLayersEnabled = usePreferencesStore((s) => s.setCanvasFoldLayers)
  const layerFold = useLayerFold({
    layers: sortedLayers,
    scrollRef: horizontalScrollRef,
    zoom: canvasZoom,
    // The wrapper's two edge gutters and, in draft, the add-layer column
    // (`w-64`) with the gap before it.
    reservedWidth: 2 * EXTREMITY_EDGE_GUTTER_PX + (isDraft ? COLUMN_GAP_PX + 256 : 0),
    enabled: layerFoldOffered && foldLayersEnabled,
    layerOf: (nodeId) => renderLayerOf.get(nodeId),
    revealTarget,
    selectedNodeId: selectedNodeIds.length === 1 ? selectedNodeId : null,
  })

  // ── The layer menu: right-click a column header or a Layer Strip pill ──────────────────────────
  // Every layout edit it offers is a staged layer change (reviewable, undoable); outside a draft it
  // offers what a reader can do (fold) and the way into a draft.
  const layerEditsAllowed = layoutDraft && !traceActive
  const openLayerMenu = useCallback((e: React.MouseEvent, layerId: string) => {
    interactions.openContextMenu(e, { type: 'layer', layerId })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [interactions.openContextMenu])
  // ── Delete layer…: what happens to what the column shows, said first (DeleteColumnDialog) ────────
  // Where each entity goes without it is read off the placement preview above, run on the layout
  // with the column gone. Deleting them from the data too needs a draft that takes data edits.
  const deleteColumnPlan = useMemo((): (DeleteColumnPlan & { gone: string[]; targets: string[] }) | null => {
    const layer = deleteColumnFor ? sortedLayers.find((l) => l.id === deleteColumnFor) : undefined
    if (!layer) return null
    const nameOf = (id: string) => resolveEntityName(nodeMap.get(id)?.data, personaMode, id)
    const columnOf = (layerId: string) => { const l = sortedLayers.find((x) => x.id === layerId); return l ? columnName(l) : layerId }
    const shownIn = (id: string) => nodeLayerMap.get(id) ?? promotedAnchors.get(id)
    // What it shows at its top level, through its groups. A column that IS an entity stands for it.
    const anchor = layer.anchorUrn && nodeMap.has(layer.anchorUrn) ? layer.anchorUrn : undefined
    const roots: string[] = []
    const walk = (list: readonly HierarchyNode[]) => list.forEach((n) => (n.isLogical ? walk(n.children) : roots.push(n.id)))
    walk(nodesByLayer.get(layer.id) ?? [])
    const items = anchor ? [anchor, ...roots.filter((id) => id !== anchor && parentMap.get(id) !== anchor)] : roots
    const after: PlacementAfter = { layerOf: placedAfter.nodeLayerMap, promoted: placedAfter.promotedAnchors }
    const holdsType = (layerId: string, id: string) =>
      (sortedLayers.find((l) => l.id === layerId)?.entityTypes ?? []).includes(String(nodeMap.get(id)?.data?.type ?? ''))
    const fates = items.map((id) => ({ id, fate: fateOf(id, after, (x) => parentMap.get(x), holdsType) }))
    // Its entity's own placement is the mapping, not a hand placement — even when that entity is gone.
    const placed = Object.entries(activeReferenceLayout.assignments).filter(([urn, a]) => a.layerId === layer.id && urn !== layer.anchorUrn).length
    const groups = layerOps.listGroups(sortedLayers, layer.id).map((g) => g.name)
    const targets = anchor ? [anchor] : outermostOf(items, (x) => parentMap.get(x))
    const fresh = targets.filter(assignmentOps.isTempUrn)
    // What is loaded inside them: counted for the new ones (no impact read knows them), and named
    // where another column draws it — it goes too.
    let freshInside = 0
    const also: Array<{ name: string; column: string }> = []
    const seen = new Set(targets)
    for (const target of targets) {
      const stack = [target]
      while (stack.length > 0) {
        const id = stack.pop()!
        for (const child of childMap.get(id) ?? []) {
          if (seen.has(child)) continue
          seen.add(child)
          stack.push(child)
          if (assignmentOps.isTempUrn(target)) freshInside++
          const at = shownIn(child)
          if (at && at !== layer.id && at !== shownIn(id)) also.push({ name: nameOf(child), column: columnOf(at) })
        }
      }
    }
    const blocked = !editModeEnabled ? 'Editing is turned off for this workspace, so nothing can be deleted from the data.'
      : !draftWritable ? 'This draft is read-only for you, so nothing can be deleted from the data.'
        : targets.length === 0 ? 'Nothing it shows is loaded, so nothing here can be deleted from the data.' : undefined
    return {
      layerId: layer.id,
      name: columnName(layer),
      mapped: anchor ? nameOf(anchor) : undefined,
      count: items.length,
      empty: items.length === 0 && placed === 0,
      keep: [...fateLines(fates, nameOf, columnOf), ...placedLine(placed), ...groupsLine(groups)],
      data: blocked ? { blocked } : { saved: targets.filter((t) => !assignmentOps.isTempUrn(t)), fresh: { count: fresh.length, inside: freshInside }, also },
      gone: fates.filter((f) => f.fate.kind === 'gone').map((f) => nameOf(f.id)),
      targets,
    }
  }, [deleteColumnFor, sortedLayers, nodeMap, personaMode, nodeLayerMap, promotedAnchors, nodesByLayer, parentMap, childMap,
    placedAfter, activeReferenceLayout.assignments, editModeEnabled, draftWritable])

  /** Delete entities from the data, staged as ONE action: a saved one's delete (carrying its impact,
   *  when already read), a new one's create discarded instead — and `along`, staged with them. One
   *  Undo takes it all back, the new ones included. */
  const stageDataDeletes = useCallback((ids: readonly string[], impacts?: ReadonlyMap<string, DeleteImpact>, along?: () => string | undefined) => {
    const store = useStagedChangesStore.getState()
    const createOf = new Map<string, string>()
    for (const c of store.changes) if (c.type === 'create_entity') createOf.set(c.targetId, c.id)
    const creates = ids.flatMap((id) => (createOf.has(id) ? [createOf.get(id)!] : []))
    const staged: string[] = []
    const step = store.asOneStep(() => {
      if (creates.length > 0) store.discardMany(creates, { undoable: true })
      staged.push(...interactions.stageDeletes(ids.filter((id) => !createOf.has(id)), impacts))
      const more = along?.()
      if (more) staged.push(more)
    })
    return { step, staged }
  }, [interactions])

  const confirmRemoveColumn = useCallback(() => {
    const plan = deleteColumnPlan
    const id = plan && removeColumn(plan.layerId)
    if (!plan || !id) return
    const gone = plan.gone.length > 0 ? ` ${namesOf(plan.gone)} ${plan.gone.length === 1 ? 'is' : 'are'} no longer in this view.` : ''
    useNotificationStore.getState().add({
      type: 'success', message: viewNotice(`Removed the ${plan.name} column.${gone}`), action: discardAction(id), durationMs: MOVE_NOTICE_MS,
    })
  }, [deleteColumnPlan, removeColumn])

  // A plain function: the dialog keeps no memo for it to break, and the reach is per render.
  const confirmDeleteColumnData = (impacts: ReadonlyMap<string, DeleteImpact>) => {
    const plan = deleteColumnPlan
    if (!plan) return
    // Its entities first: a new one's discarded create takes back a mapping to it, and only then
    // does the column go — so nothing brings the column back but this action's own Undo.
    const { step, staged } = stageDataDeletes(plan.targets, impacts, () => removeColumn(plan.layerId))
    const n = plan.targets.length
    const what = plan.mapped ?? `its ${n.toLocaleString()} ${n === 1 ? 'entity' : 'entities'}`
    useNotificationStore.getState().add({
      type: 'success',
      message: `Removed the ${plan.name} column and staged deleting ${what}, with everything inside ${plan.mapped || n === 1 ? 'it' : 'them'}. ${dataNoticeTail(dataReach)}`,
      detail: reachNote(dataReach, personaMode),
      action: discardAction(staged, step),
      secondaryAction: { label: 'Review & Save', onClick: () => useStagedChangesStore.getState().openReviewPanel() },
      durationMs: MOVE_NOTICE_MS,
    })
  }

  // ── An entity's two ways out, from its menu ─────────────────────────────────────────────────────
  // Out of this view (a view change: its placement goes), or out of the data (a data change: its
  // delete staged) — for it, or the selection it is part of, with one notice. Only a real removal is
  // offered as one: where its parent or a column's type would show it all the same, the menu says so.
  const typeName = (type: string) => schema?.entityTypes?.find((t) => t.id.toLowerCase() === type.toLowerCase())?.name ?? type
  const shownBecause = (id: string, after: PlacementAfter): string => {
    const to = columnAfter(id, after)
    const parent = parentMap.get(id)
    if (parent && to && columnAfter(parent, after) === to) return `Shown because it’s inside ${shownName(nodeMap.get(parent)?.data, parent)}`
    const layer = sortedLayers.find((l) => l.id === to)
    const type = String(nodeMap.get(id)?.data?.type ?? '')
    if (layer && (layer.entityTypes ?? []).includes(type)) return `Shown because ${columnName(layer)} holds every ${typeName(type)}`
    return `Shown because this view places it in ${layer ? columnName(layer) : 'a column'}`
  }
  const removeEntitiesFromView = (ids: readonly string[], stays: readonly string[]) => {
    const before = currentLayout()
    const after = assignmentOps.unassignEntities(before, ids.filter((id) => before.assignments[id]))
    persistReferenceLayout(after)
    for (const id of ids) useReferenceModelStore.getState().removeEntityAssignment(id)
    const at = Date.now()
    // One change per entity, each taking back only its own placement — staged together: one Undo.
    const changes = ids.filter((id) => before.assignments[id]).map((id): StagedChange => {
      const touch = { layerIds: [], urns: [id] }
      const was = layerOps.layoutPart(before, touch)
      const now = layerOps.layoutPart(after, touch)
      return {
        id: generateId('staged'), timestamp: at, type: 'layer_config', targetId: id, targetUrn: id,
        before: { part: was }, after: { part: now, action: 'remove' },
        summary: `Remove '${nameNow(id)}' from this view`,
        discard: () => persistReferenceLayout(layerOps.restoreLayoutPart(currentLayout(), was)),
        reapply: () => persistReferenceLayout(layerOps.restoreLayoutPart(currentLayout(), now)),
      }
    })
    useStagedChangesStore.getState().stageMany(changes)
    const done = ids.length === 1 ? `${nameNow(ids[0])} is no longer in this view.` : `${ids.length.toLocaleString()} entities are no longer in this view.`
    const kept = stays.length === 0 ? ''
      : ` ${namesOf(stays.map(nameNow))} still ${stays.length === 1 ? 'shows' : 'show'}, where this view puts ${stays.length === 1 ? 'it' : 'them'}.`
    useNotificationStore.getState().add({
      type: 'success', message: viewNotice(`${done}${kept}`), action: discardAction(changes.map((c) => c.id)), durationMs: MOVE_NOTICE_MS,
    })
  }
  const removeFromView = (nodeId: string): EntityExit | null => {
    if (traceActive || serverPlaced || nodeId.startsWith('logical:')) return null
    if (!isDraft) return canEnterEdit ? { label: 'Remove from this view', blocked: 'Start editing to change this view', onSelect: () => {} } : null
    const ids = removalIds.includes(nodeId) ? removalIds : [nodeId]
    const after: PlacementAfter = placementPreview
      ? { layerOf: placedAfter.nodeLayerMap, promoted: placedAfter.promotedAnchors }
      : { layerOf: nodeLayerMap, promoted: promotedAnchors }
    const out = ids.filter((id) => !columnAfter(id, after))
    const label = ids.length > 1 ? `Remove ${ids.length.toLocaleString()} from this view` : 'Remove from this view'
    if (out.length === 0) {
      return { label, blocked: ids.length === 1 ? shownBecause(ids[0], after) : 'Each is shown by its parent or a column’s type', onSelect: () => {} }
    }
    return { label, onSelect: () => removeEntitiesFromView(out, ids.filter((id) => !out.includes(id))) }
  }
  const deleteEntitiesFromData = (ids: readonly string[]) => {
    // Named before: a new one's discarded create takes it off the canvas.
    const one = ids.length === 1 ? nameNow(ids[0]) : undefined
    const { step, staged } = stageDataDeletes(ids)
    const discarded = staged.length === 0
    useNotificationStore.getState().add({
      type: 'success',
      message: discarded
        ? one ? `${one} was new in this draft — it’s discarded.` : `${ids.length.toLocaleString()} entities new in this draft are discarded.`
        : `${one ?? `${ids.length.toLocaleString()} entities`} will be deleted from the data, with everything inside ${one ? 'it' : 'them'}. ${dataNoticeTail(dataReach)}`,
      detail: discarded ? undefined : reachNote(dataReach, personaMode),
      action: discardAction(staged, step),
      ...(discarded ? {} : { secondaryAction: { label: 'Review & Save', onClick: () => useStagedChangesStore.getState().openReviewPanel() } }),
      durationMs: MOVE_NOTICE_MS,
    })
  }
  const deleteFromData = (nodeId: string): EntityExit | null => {
    if (traceActive || nodeId.startsWith('logical:')) return null
    const ids = menuSelection(nodeId, selectedNodeIds).filter((id) => nodeMap.has(id) && !id.startsWith('logical:'))
    const label = ids.length > 1 ? `Delete ${ids.length.toLocaleString()} from data` : 'Delete from data'
    const blocked = !isDraft ? (canEnterEdit ? 'Start editing to change the data' : null)
      : !editModeEnabled ? 'Editing is turned off'
        : !draftWritable ? 'This draft is read-only for you' : undefined
    if (blocked === null) return null
    return { label, blocked, reach: dataReach, onSelect: () => deleteEntitiesFromData(ids) }
  }
  // SELECT ALL IN A LAYER — one rule (layerSelection.ts) behind the layer's
  // menu, an empty column's menu and ⌘A in a column: what the layer shows, as
  // the search and the narrowing leave it (not a narrowing during a trace,
  // which draws its own picture). Read when asked, so nothing subscribes.
  const selectableInLayer = useCallback((layerId: string) => {
    const searched = useSearchStore.getState()
    return selectableIdsInLayer(layerId, renderByLayer, {
      search: { mode: searched.canvasFilterMode, matches: searched.matchUrnSet, spine: searched.ancestorMatchCounts },
      narrow: overlay.active ? null : narrowApplied?.visibility ?? null,
      selected: new Set(useCanvasStore.getState().selectedNodeIds),
    })
  }, [renderByLayer, overlay.active, narrowApplied])
  const selectableInLayerRef = useRef(selectableInLayer)
  useEffect(() => {
    selectableInLayerRef.current = selectableInLayer
    selectableEverythingRef.current = () => sortedLayers.flatMap((layer) => selectableInLayer(layer.id))
  }, [selectableInLayer, sortedLayers])
  // ⌘A in a column. One identity for LayerColumn's memo.
  const selectAllInLayer = useCallback((layerId: string) => {
    const ids = selectableInLayerRef.current(layerId)
    if (ids.length > 0) setSelection(ids)
  }, [setSelection])
  const contextTarget = interactions.state.contextMenu.target
  const menuLayerId = contextTarget?.type === 'layer' ? contextTarget.layerId : null
  // An empty column right-clicked: its own layer's "Select all", beside everything.
  const canvasMenuLayer = contextTarget?.type === 'canvas' && contextTarget.layerId
    ? sortedLayers.find((l) => l.id === contextTarget.layerId) ?? null
    : null
  const canvasMenuSelectLayer = useMemo(() => {
    if (!canvasMenuLayer) return null
    const ids = selectableInLayer(canvasMenuLayer.id)
    return { name: canvasMenuLayer.name, count: ids.length, onSelect: () => setSelection(ids) }
  }, [canvasMenuLayer, selectableInLayer, setSelection])
  const layerMenu = useMemo(() => {
    if (!menuLayerId) return null
    const index = sortedLayers.findIndex((l) => l.id === menuLayerId)
    const layer = sortedLayers[index]
    if (!layer) return null
    const neighbour = (dir: -1 | 1) => sortedLayers[index + dir]
    const selectable = selectableInLayer(layer.id)
    const offer = mapOffers.get(layer.id)
    const anchorName = layer.anchorUrn ? nameNow(layer.anchorUrn) : undefined
    return {
      name: shownLayers[index]?.name ?? layer.name,
      color: layer.color ?? '#6366f1',
      index,
      count: sortedLayers.length,
      folded: layerFold.folded.has(layer.id),
      // A subset that follows its base takes its layers from there, as the header says:
      // nothing here would save (the server refuses it).
      canEdit: layerEditsAllowed && !subsetFollows,
      onInsert: (side: 'left' | 'right') => insertLayerBeside(layer.id, side),
      onRename: () => requestLayerRename(layer.id),
      onRecolor: (color: string) => recolorLayer(layer.id, color),
      // A move is a reorder onto the neighbour: right lands after it, left before it.
      onMove: (dir: -1 | 1) => { const n = neighbour(dir); if (n) reorderLayer(layer.id, n.id) },
      onToggleFold: layerFoldOffered && foldLayersEnabled
        ? () => layerFold.setLayerFolded(layer.id, !layerFold.folded.has(layer.id))
        : undefined,
      onDelete: () => setDeleteColumnFor(layer.id),
      onStartEditing: !isDraft && canEnterEdit ? handleEnterEdit : undefined,
      lockedReason: layoutLockedReason,
      onOpenSettings: () => takeRail(() => setLayerSettingsFor(layer.id)),
      // The header's own actions, in both views: the Business header keeps to the essentials,
      // and a column too narrow for its tray of icons folds them into this menu (its ⋯).
      onAddEntity: canEditGraph && !serverPlaced ? () => openBuilderForLayer(layer.id) : undefined,
      addInside: addInsideNameByLayer.get(layer.id),
      onNewGroup: layoutDraft && !traceActive && !serverPlaced ? () => requestNewGroup(layer.id) : undefined,
      onBuild: canEditGraph && !serverPlaced ? () => openBuildForLayer(layer.id) : undefined,
      // Everything the view places in this layer, found as search's Layer filter finds it.
      onNarrow: narrowEnabled
        ? () => openNarrow({
          spec: specFor({ query: { kind: 'layer', layerAssignment: layer.id } as SearchQuery['predicate'] }),
          seedsLabel: `everything in ${layer.name}`,
        })
        : undefined,
      // A property changed on every entity the view places in it — however many — on the draft.
      onEditProperties: canvasWritable
        ? () => usePropertyJobsStore.getState().requestOp({ target: { kind: 'layer', layerId: layer.id, name: layer.name } })
        : undefined,
      // Everything the layer shows, in one selection — then the selection bar's bulk actions.
      selectAll: { count: selectable.length, onSelect: () => setSelection(selectable) },
      // Mapping it to an entity, a view change — or why not.
      mapping: !offer ? undefined : offer.kind === 'refused' ? { refused: offer.reason } : {
        onMap: () => setMapDialogFor(layer.id),
        mapped: !!layer.anchorUrn,
        unmap: offer.kind === 'mapped' && offer.canUnmap && anchorName
          ? { name: anchorName, onUnmap: () => unmapColumn(layer.id) } : undefined,
      },
    }
  }, [menuLayerId, sortedLayers, layerFold, layerEditsAllowed, subsetFollows, insertLayerBeside, requestLayerRename,
    recolorLayer, reorderLayer, layerFoldOffered, foldLayersEnabled, isDraft, layoutDraft, layoutLockedReason,
    canEnterEdit, handleEnterEdit, narrowEnabled, openNarrow, canEditGraph, subsetView,
    openBuilderForLayer, openBuildForLayer, traceActive, requestNewGroup, setLayerSettingsFor, canvasWritable,
    selectableInLayer, setSelection, addInsideNameByLayer, shownLayers, mapOffers, unmapColumn])

  // What each folded layer holds of the lineage on screen:
  //   * `ports` — its rows with a line to an OPEN layer, which LayerColumn
  //     anchors and pins: these lines are drawn, onto the spine;
  //   * `undrawn` — lines to another folded layer, or inside this one. Not
  //     drawn (LineageFlowOverlay: a line between two spines is a tangle),
  //     but still counted on the spine — a folded layer whose only lineage
  //     runs to other folded layers must not read as having none.
  const foldLineage = useMemo(() => {
    const ports = new Map<string, Map<string, { in: number; out: number }>>()
    const undrawn = new Map<string, number>()
    if (layerFold.folded.size === 0) return { ports, undrawn }
    const land = (layerId: string, nodeId: string, side: 'in' | 'out') => {
      let layerPorts = ports.get(layerId)
      if (!layerPorts) { layerPorts = new Map(); ports.set(layerId, layerPorts) }
      const port = layerPorts.get(nodeId) ?? { in: 0, out: 0 }
      port[side] += 1
      layerPorts.set(nodeId, port)
    }
    for (const edge of effectiveLineageEdges) {
      // Drawn by the overlay as nothing (a finer edge stands in for it).
      if (edge.isDelegated) continue
      const sourceLayer = renderLayerOf.get(edge.source)
      const targetLayer = renderLayerOf.get(edge.target)
      if (!sourceLayer || !targetLayer) continue
      const sourceFolded = layerFold.folded.has(sourceLayer)
      const targetFolded = layerFold.folded.has(targetLayer)
      if (sourceFolded && targetFolded) {
        undrawn.set(sourceLayer, (undrawn.get(sourceLayer) ?? 0) + 1)
        if (targetLayer !== sourceLayer) undrawn.set(targetLayer, (undrawn.get(targetLayer) ?? 0) + 1)
      } else if (sourceFolded) land(sourceLayer, edge.source, 'out')
      else if (targetFolded) land(targetLayer, edge.target, 'in')
    }
    return { ports, undrawn }
  }, [layerFold.folded, effectiveLineageEdges, renderLayerOf])

  // Which layers are folded, as one value — every column re-measures its box
  // when it changes (LayerColumn's `layoutDependency`).
  const foldEpoch = useMemo(
    () => [...layerFold.folded].sort().join(','),
    [layerFold.folded],
  )

  // A portal chip names the layer its lineage leads into.
  const layerNameById = useMemo(
    () => new Map(sortedLayers.map(layer => [layer.id, layer.name])),
    [sortedLayers],
  )

  // Selecting a card draws its lines, and a line needs a row at its far end.
  // A partner that is a row of an anchored column past its loaded page — or,
  // in a view open to its whole data source, past its type column's page —
  // is in the view (the card's port says so) but has none, so selecting the
  // card brings those partners in along their paths (useRevealPartners),
  // quietly: there is nothing to announce, the lines just draw. With several cards
  // selected, the partners of each, taken in turn so one card cannot use up
  // the rest's share, strongest first where a container's own roll-ups say
  // how many flows each stands for. At most REVEAL_PARTNERS_CAP per
  // selection, whether they are placed at once or later, as their chains
  // arrive (`partnersAskedRef` keeps count); never while a trace holds the
  // canvas. A partner is done with once it has landed; one that missed (a
  // read shed, a timeout) is asked once more, after lookupRetryDelayMs, and
  // then left for the next selection.
  const revealPartners = useRevealPartners({
    provider,
    setExpandedNodes,
    markFirstPageHandled,
    chainOf: (urn) => ancestorChains?.get(urn),
    isVisible: isDrawnRow,
    isAnchor: (urn) => promotedAnchors.has(urn),
    openScope: activeEntityScope === 'all',
    containmentEdgeTypes,
    lineageEdgeTypes,
  })
  useEffect(() => { revealPartnersRef.current = revealPartners })
  // Per selection: the partners done with, out now, and missed once (held
  // back until their wait is up).
  const partnersAskedRef = useRef({
    selection: '', asked: new Set<string>(), out: new Set<string>(), waiting: new Set<string>(), missedOnce: new Set<string>(),
  })
  const [partnerRetryDue, setPartnerRetryDue] = useState(0)
  const partnerTimersRef = useRef(new Set<ReturnType<typeof setTimeout>>())
  useEffect(() => {
    const timers = partnerTimersRef.current
    return () => timers.forEach(clearTimeout)
  }, [])
  useEffect(() => {
    const selection = selectedNodeIds.join('\n')
    if (partnersAskedRef.current.selection !== selection) {
      partnersAskedRef.current = { selection, asked: new Set(), out: new Set(), waiting: new Set(), missedOnce: new Set() }
    }
    const round = partnersAskedRef.current
    const { asked, out, waiting } = round
    if (selectedNodeIds.length === 0 || traceWriteLocked()) return
    const strength = new Map<string, number>()
    containerEdges.forEach(c => {
      for (const end of [c.sourceUrn, c.targetUrn]) strength.set(end, Math.max(strength.get(end) ?? 0, c.edgeCount))
    })
    const each = selectedNodeIds.map(id => {
      const lineage = offCanvasByNode.get(id)
      return [...(lineage?.columns.values() ?? [])]
        .flatMap(flows => [...flows.inPartners, ...flows.outPartners])
        .concat([...(lineage?.unknownPartners ?? [])])
        .sort((a, b) => (strength.get(b) ?? 0) - (strength.get(a) ?? 0))
    })
    const batch = new Set<string>()
    const held = (partner: string) => asked.has(partner) || out.has(partner) || waiting.has(partner)
    const room = () => asked.size + out.size + waiting.size + batch.size < REVEAL_PARTNERS_CAP
    for (let i = 0; room() && each.some(partners => i < partners.length); i++) {
      for (const partners of each) {
        if (i < partners.length && room() && !held(partners[i])) batch.add(partners[i])
      }
    }
    if (batch.size === 0) return
    batch.forEach(partner => out.add(partner))
    void revealPartners([...batch])
      .catch(() => ({ landed: [] as string[], missed: [...batch] }))
      .then(({ landed, missed }) => {
        batch.forEach(partner => out.delete(partner))
        landed.forEach(partner => asked.add(partner))
        const again = missed.filter(partner => !round.missedOnce.has(partner))
        missed.forEach(partner => { if (round.missedOnce.has(partner)) asked.add(partner) })
        if (again.length === 0) return
        again.forEach(partner => { round.missedOnce.add(partner); waiting.add(partner) })
        const timer = setTimeout(() => {
          partnerTimersRef.current.delete(timer)
          again.forEach(partner => waiting.delete(partner))
          setPartnerRetryDue(n => n + 1)
        }, lookupRetryDelayMs(1))
        partnerTimersRef.current.add(timer)
      })
  }, [selectedNodeIds, offCanvasByNode, revealPartners, traceWriteLocked, containerEdges, partnerRetryDue])

  // What each closed logical group on the canvas stands for: its members,
  // through the groups nested in it, each to the group's row. A group is no
  // entity and has no flows of its own, so selecting one acts through them:
  // its leaf members are read (below), its container members asked for
  // their roll-ups (the container effect further down).
  const closedGroupOf = useMemo(() => {
    const rowOf = new Map<string, string>()
    for (const id of drawnRows) {
      const group = renderMap.get(id)
      if (!group?.isLogical || expandedForRender.has(id)) continue
      const stack = [...group.children]
      while (stack.length > 0) {
        const member = stack.pop()!
        if (member.isLogical) stack.push(...member.children)
        else rowOf.set(member.id, id)
      }
    }
    return rowOf
  }, [drawnRows, renderMap, expandedForRender])

  // A leaf row the view opened with never read its own flows: a first page
  // arrives with the view, and only a page loaded through loadChildren reads
  // them (useGraphHydration). The store then holds none of its flows to rows
  // past another column's page, and selecting it had no partner to bring
  // in. Selecting a leaf, or a closed group holding it, reads them, once per
  // graph: their far ends get their places (useAncestorChains), and the
  // effect above brings in the rows among them. A container's lineage is its
  // descendants', not its own flows, so a container is not read here.
  //
  // A leaf is read once its read has landed, and keeps the flows it landed:
  // one a collapse since pruned is read again. A read that failed is asked
  // again when the leaf is selected again, not while it stays selected.
  // `turn` counts selections; a failed read notes the one it failed in.
  const primedOnSelectRef = useRef({
    generation: -1, selection: '', turn: 0,
    read: new Map<string, string[]>(), reading: new Set<string>(), failed: new Map<string, number>(),
  })
  useEffect(() => {
    if (traceWriteLocked()) return
    const { graphGeneration } = useCanvasStore.getState()
    const selection = selectedNodeIds.join('\n')
    if (primedOnSelectRef.current.generation !== graphGeneration) {
      primedOnSelectRef.current = { generation: graphGeneration, selection, turn: 0, read: new Map(), reading: new Set(), failed: new Map() }
    }
    const round = primedOnSelectRef.current
    if (round.selection !== selection) { round.selection = selection; round.turn += 1 }
    const { read, reading, failed } = round
    const edgeIndex = useCanvasStore.getState()._edgeIndex
    const selected = new Set(selectedNodeIds)
    const members = [...closedGroupOf].filter(([, row]) => selected.has(row)).map(([member]) => member)
    const leaves = [...selectedNodeIds.filter(id => drawnRows.has(id)), ...members].filter(id => {
      const node = displayMap.get(id)
      return !reading.has(id) && failed.get(id) !== round.turn
        && !read.get(id)?.every(e => edgeIndex.has(e))
        && !!node && !id.startsWith('logical:')
        && node.children.length === 0 && !(Number(node.data?.childCount) > 0)
    }).slice(0, REVEAL_PARTNERS_CAP)
    if (leaves.length === 0) return
    leaves.forEach(id => reading.add(id))
    const asked = new Set(leaves)
    const turn = round.turn
    const missed = (ids: readonly string[]) => ids.forEach(id => failed.set(id, turn))
    void primeLineageFor(provider, leaves, lineageEdgeTypes, containmentEdgeTypes)
      .then(({ edges: flows, partial, failed: lost }) => {
        // Not for a graph since replaced, nor on a row removed meanwhile.
        const store = useCanvasStore.getState()
        if (store.graphGeneration !== graphGeneration) return
        const kept = flows.filter(e =>
          [e.source, e.target].every(end => !asked.has(end) || store._nodeIndex.has(end)))
        if (kept.length > 0) store.addGraph([], kept)
        store.markLineagePartial(partial)
        const landed = useCanvasStore.getState()._edgeIndex
        const notRead = new Set(lost)
        missed(lost)
        for (const id of leaves) {
          if (!notRead.has(id)) read.set(id, kept.filter(e => (e.source === id || e.target === id) && landed.has(e.id)).map(e => e.id))
        }
      })
      .catch(e => {
        missed(leaves)
        console.warn('[select] lineage priming failed', e)
      })
      .finally(() => leaves.forEach(id => reading.delete(id)))
  }, [selectedNodeIds, closedGroupOf, displayMap, drawnRows, provider, lineageEdgeTypes, containmentEdgeTypes, traceWriteLocked])

  // The panel lists every line the canvas can draw — not the budgeted
  // subset the overlay is handed, which in On Hover is empty until something
  // is hovered — minus lines that stand aside for finer ones. Hovering or
  // pinning a row draws its lines from the hover pool (LineageFlowOverlay).
  const connectionModel = useMemo(
    () => buildConnectionModel(drawableLineageEdges),
    [drawableLineageEdges]
  )

  // Flow ribbons — macro volume per (layer → layer) pair, aggregated over
  // EVERY drawable line (not just the budgeted subset) so the bands show
  // the true totals the budget summarizes. Only in Adaptive's summarized
  // state; user-toggleable.
  const flowRibbons = useMemo(() => {
    if (!showFlowRibbons || !isStubsMode || lineageRenderMode !== 'auto') return undefined
    const ribbons = aggregateFlowRibbons(
      drawableLineageEdges,
      nodeLayerMap,
      sortedLayers.map(l => l.id),
    )
    return ribbons.length > 0 ? ribbons : undefined
  }, [showFlowRibbons, isStubsMode, lineageRenderMode, drawableLineageEdges, nodeLayerMap, sortedLayers])

  // Edges whose drill-down is in flight — match by `${sourceUrn}->${targetUrn}`
  // against `trace.expandingPairs`. The renderer pulses these so the
  // canvas never appears frozen during the /trace/expand round-trip.
  const expandingEdgeIds = useMemo(() => {
    if (trace.expandingPairs.size === 0) return undefined
    const ids = new Set<string>()
    const resolveUrn = (id: string | undefined | null): string | undefined => {
      if (!id) return undefined
      const node = displayMap.get(id)
      return (node?.urn as string | undefined) ?? id
    }
    for (const e of effectiveLineageEdges) {
      const sUrn = resolveUrn((e as { source?: string; sourceUrn?: string }).source ?? (e as { sourceUrn?: string }).sourceUrn)
      const tUrn = resolveUrn((e as { target?: string; targetUrn?: string }).target ?? (e as { targetUrn?: string }).targetUrn)
      if (sUrn && tUrn && trace.expandingPairs.has(`${sUrn}->${tUrn}`)) {
        ids.add(e.id)
      }
    }
    return ids
  }, [trace.expandingPairs, effectiveLineageEdges, displayMap])

  // ── Total lineage per entity — "no lineage" vs "lineage elsewhere".
  // Degrees over the whole graph, fetched per hydration settle for every
  // view: each card's lineage ports read them (lineagePorts.ts), so a card
  // whose lineage no line shows yet still shows it. Absent totals mean
  // UNKNOWN, never a false "no lineage" claim. A card whose count FAILED
  // says so on its ports until the hook's retry counts it.
  const { totals: externalDegrees, failed: degreeFailures, uncountable } = useExternalDegrees(showLineageFlow)
  // What the ports read (portTotals): a container's roll-up cells only while
  // it is closed, and a closed logical group's members summed.
  const { totals: lineagePortTotals, failed: lineagePortUnknown } = useMemo(() =>
    portTotals([...renderByLayer.values()].flat(), externalDegrees, degreeFailures,
      id => expandedForRender.has(id)),
  [renderByLayer, externalDegrees, degreeFailures, expandedForRender])

  // Per-node lineage counts. Drives the in/out indicators on each entity
  // card — computed in EVERY render mode so a node always communicates
  // "has lineage in/out" vs "has none" (full ribbons in stubs mode, a
  // quiet tab otherwise; see LineageFlowOverlay). Counts come from every
  // drawable line (not the hover-filtered slice) so the markers
  // reflect the entity's true lineage volume regardless of which edges
  // happen to be materialized for the current hover.
  // Where each card's lines plug in, by side and direction — its lineage
  // ports (lineagePorts.ts). Which side marks what is the reader's setting
  // (lineagePortSides): incoming left and outgoing right, the default, or
  // where the lines attach — the columns' left-to-right order, exactly as
  // lineRoute.ts attaches the lines themselves. Lineage into an anchored
  // column's rows that are not drawn is in the view too: it plugs in as a
  // line to that column (unloadedColumnLines). Lineage whose far end has no
  // known place yet (unplacedLines), or read only in part (partialLines: a
  // row's flows, or a selected container's roll-ups, or a closed
  // container's not read yet), is held: solid on the conventional side,
  // never hollow. Browse only, as the stubs are — a trace's wires are its
  // own, and so are its columns: its lanes (traceLaneIndex). The browse
  // layers hold none of the cards a walk brought in; read against them,
  // every trace wire took incoming left, outgoing right, whatever the
  // setting.
  const lineagePartial = useCanvasStore((s) => s.lineagePartial)
  const lineagePortSides = usePreferencesStore((s) => s.lineagePortSides) ?? 'direction'
  const nodePorts = useMemo(() => {
    const layerOrdinal = new Map(sortedLayers.map((l, i) => [l.id, i]))
    // A closed group's member holds it on the group's row.
    const heldOn = (ids: ReadonlySet<string>) => new Set([...ids].map(id => closedGroupOf.get(id) ?? id))
    // A closed container with no flow of its own one way, whose roll-up
    // cells say it has lineage that way, is held until its own roll-ups
    // that way are read: flows placed outside before then may be only some.
    const unread = { in: new Set<string>(), out: new Set<string>() }
    lineagePortTotals.forEach((t, id) => {
      if (id.startsWith('logical:')) return
      if (t.in === 0 && (t.rollupIn ?? 0) > 0 && !containerRead.in.has(id)) unread.in.add(id)
      if (t.out === 0 && (t.rollupOut ?? 0) > 0 && !containerRead.out.has(id)) unread.out.add(id)
    })
    return buildNodePorts(
      overlay.active ? visibleLineageEdges
        : [...visibleLineageEdges, ...unloadedColumnLines(offCanvasByNode), ...unplacedLines(offCanvasByNode),
          ...partialLines(lineagePartial), ...partialLines({ in: heldOn(containerPartial.in), out: heldOn(containerPartial.out) }),
          ...partialLines({ in: heldOn(unread.in), out: heldOn(unread.out) })],
      overlay.active ? (id) => traceLaneIndex.get(id)
        : (id) => nodeLayerIndexMap.get(id) ?? layerOrdinal.get(columnEndLayer(id) ?? ''),
      lineagePortSides,
    )
  }, [visibleLineageEdges, overlay.active, offCanvasByNode, lineagePartial, containerPartial, containerRead, lineagePortTotals,
    closedGroupOf, nodeLayerIndexMap, sortedLayers, lineagePortSides, traceLaneIndex])

  const nodeStubCounts = useMemo(() => {
    const counts = new Map<string, { in: number; out: number }>()
    for (const e of drawableLineageEdges) {
      const s = counts.get(e.source) ?? { in: 0, out: 0 }
      s.out++
      counts.set(e.source, s)
      const t = counts.get(e.target) ?? { in: 0, out: 0 }
      t.in++
      counts.set(e.target, t)
    }
    return counts
  }, [drawableLineageEdges])

  // The entities with the most lineage on the canvas — the Adaptive guide
  // names them, each one click from all of its lines. Only while Adaptive is
  // drawing a subset: that is when "which ones matter?" needs answering.
  const lineageHubs = useMemo(() => {
    if (edgePresentation.ambientTotal <= edgePresentation.ambientShown) return []
    const ranked: Array<{ id: string; lines: number }> = []
    nodeStubCounts.forEach((c, id) => {
      if (renderMap.has(id)) ranked.push({ id, lines: c.in + c.out })
    })
    ranked.sort((a, b) => b.lines - a.lines || (a.id < b.id ? -1 : 1))
    const colorOf = new Map(sortedLayers.map(l => [l.id, l.color]))
    return ranked.slice(0, 4).map(({ id, lines }) => {
      const node = renderMap.get(id)
      const layerId = renderLayerOf.get(id)
      return { id, lines, data: node?.data, name: node?.name, layerColor: layerId ? colorOf.get(layerId) : undefined }
    })
  }, [edgePresentation.ambientTotal, edgePresentation.ambientShown, nodeStubCounts, renderMap, renderLayerOf, sortedLayers])
  const focusHub = useCallback((id: string) => {
    selectNode(id)
    scrollHitIntoView(id)
  }, [selectNode, scrollHitIntoView])

  // ── Canvas status chips: loaded-but-hidden data surfaced to the user ──
  const openNodeDrawer = useCanvasStore((s) => s.openNodeDrawer)
  // Placements that point at nothing here (recorded by the load: see useGraphHydration). Only
  // what the load asked for and didn't get, still placed, and still absent: an entity that has
  // arrived since (a draft's deleted-entity ghost, an expanded child) is not reported. Never a temp
  // urn (a save drops a discarded create's), nor a column's own entity: that column says so itself.
  const placementsCheck = useCanvasStore((s) => s.placementsNotFound)
  const notFoundPlacements = useMemo(() => {
    if (!placementsCheck || placementsCheck.viewId !== activeViewId || hydrationStatus !== 'ready' || traceActive) return []
    const assignments = activeReferenceLayout.assignments
    const layerNames = new Map(sortedLayers.map((l) => [l.id, l.name]))
    const anchors = new Set(sortedLayers.map((l) => l.anchorUrn).filter(Boolean))
    return placementsCheck.urns
      .filter((urn) => assignments[urn]?.layerId && !nodeMap.get(urn) && !assignmentOps.isTempUrn(urn) && !anchors.has(urn))
      .map((urn) => ({ urn, label: fallbackNameFromUrn(urn), layerName: layerNames.get(assignments[urn].layerId) }))
  }, [placementsCheck, activeViewId, hydrationStatus, traceActive, activeReferenceLayout, sortedLayers, nodeMap])
  // Outside a draft, a repair offers the way into one — to someone who can open it.
  const openDraftOffer = !isDraft && canManage && versioningEnabled && canEnterEdit && editModeEnabled ? handleEnterEdit : undefined
  // Clean them up: their placements go, as ONE change — its Undo puts back only them.
  const cleanUpNotFound = useCallback(() => {
    if (traceWriteLockedRef.current()) return
    const before = currentLayout()
    const urns = notFoundPlacements.map((p) => p.urn).filter((urn) => before.assignments[urn])
    if (urns.length === 0) return
    const what = `${urns.length.toLocaleString()} ${urns.length === 1 ? 'placement that pointed at an entity' : 'placements that pointed at entities'} no longer in this source`
    const id = stageMapping('view:placements-not-found', before, assignmentOps.unassignEntities(before, urns), 'clean-up', `Removed ${what}`)
    useNotificationStore.getState().add({
      type: 'success',
      message: viewNotice(`Removed ${what}.`),
      action: discardAction(id),
      durationMs: MOVE_NOTICE_MS,
    })
  }, [notFoundPlacements, currentLayout, stageMapping])
  // A column whose entity is gone says so in its own body — and here, while that body can't be
  // seen: folded, or scrolled out of sight. "Show" brings it into view.
  const goneColumnIds = useMemo(
    () => (traceActive ? [] : sortedLayers.filter((l) => anchorIssueByLayer.get(l.id) === 'missing').map((l) => l.id)),
    [traceActive, sortedLayers, anchorIssueByLayer],
  )
  const goneOutOfSight = useColumnsOutOfSight(horizontalScrollRef, goneColumnIds)
  const goneColumns = useMemo(() => {
    const names = new Map(shownLayers.map((l) => [l.id, l.name]))
    return goneColumnIds
      .filter((id) => layerFold.folded.has(id) || goneOutOfSight.has(id))
      .map((id) => ({ id, name: names.get(id) ?? id }))
  }, [goneColumnIds, goneOutOfSight, layerFold.folded, shownLayers])
  const { folded: foldedLayers, focusLayer } = layerFold
  const showColumn = useCallback((layerId: string) => {
    if (foldedLayers.has(layerId)) focusLayer(layerId)
    horizontalScrollRef.current?.querySelector(`[data-layer-id="${CSS.escape(layerId)}"]`)
      ?.scrollIntoView({ behavior: 'smooth', inline: 'center', block: 'nearest' })
  }, [foldedLayers, focusLayer])

  // ── Top-level entities this view doesn't place (UnplacedRootsChip) ──
  // ONE read per load — keyed on the load's own record (placementsCheck), so no render, edit or
  // poll asks again — of the root types the view is about, sending what it places of them. An open
  // view's type layers load their types anyway: those are never asked about. A view placed by the
  // server (a subset, one that follows another) has nothing of its own to add them to.
  // Only a view meant to show everything (coverage 'complete') is offered them. A specialised one —
  // some domains, one domain, part of one — never is, so nothing is asked. A view that says neither
  // (every view made before views said) is read for only by someone who can edit it, and only to
  // ask, once, whether to keep it complete (below); a reader is never asked or offered anything.
  const coverage = activeView?.coverage
  const rootsRead = coverage === 'complete' || (coverage === undefined && viewCaps.canEdit)
  // Pins still to load (a column's Load more) have no type here yet, so the read would count them as
  // not placed: it waits until every one has loaded.
  const pinsPending = useMemo(() => Object.values(typeFeeds).some((f) => !!f.pins && f.hasMore), [typeFeeds])
  const rootsAsk = useMemo(() => {
    if (!rootsRead || !placementsCheck || placementsCheck.viewId !== activeViewId || hydrationStatus !== 'ready' || serverPlaced || pinsPending) return null
    const assignments = activeReferenceLayout.assignments
    const typeOf = (urn: string) => nodeMap.get(urn)?.data?.type as string | undefined
    const entityTypes = rootTypesToCheck({
      rootTypes: creationRootTypes,
      layers: sortedLayers,
      placedTypes: Object.keys(assignments).map(typeOf).filter((t): t is string => !!t),
      fedTypes: activeEntityScope === 'curated' ? [] : claimedFeedTypes(sortedLayers, schemaEntityTypes),
    })
    if (entityTypes.length === 0) return null
    return { token: placementsCheck, entityTypes, placedUrns: placedOfTypes(assignments, typeOf, entityTypes) }
  }, [rootsRead, placementsCheck, activeViewId, hydrationStatus, serverPlaced, pinsPending, activeReferenceLayout, nodeMap, creationRootTypes, sortedLayers, activeEntityScope, schemaEntityTypes])
  const rootsAskRef = useRef(rootsAsk)
  useEffect(() => { rootsAskRef.current = rootsAsk })
  const [unplaced, setUnplaced] = useState<{ token: object; result: UnplacedTopLevelResult } | null>(null)
  const rootsToken = rootsAsk ? rootsAsk.token : null
  useEffect(() => {
    const ask = rootsAskRef.current
    if (!rootsToken || !ask || !provider.getUnplacedTopLevel) return
    const controller = new AbortController()
    provider.getUnplacedTopLevel(
      { entityTypes: ask.entityTypes, placedUrns: ask.placedUrns, limit: ENTITY_COLUMNS_MAX },
      { signal: controller.signal },
    ).then((result) => {
      if (!controller.signal.aborted) setUnplaced({ token: rootsToken, result })
    }).catch((err) => {
      // A check that could not run says nothing: it is an offer, never a verdict.
      if (!controller.signal.aborted) console.warn('[ContextViewCanvas] the unplaced top-level check failed', err)
    })
    return () => controller.abort()
  }, [rootsToken, provider])
  const dismissedRoots = usePreferencesStore((s) => (activeViewId ? s.unplacedRootsDismissed[activeViewId] : undefined))
  // What it found, less what has been placed since — said once the load is complete, outside a trace.
  // Offered to a complete view only: a view that never said is not offered what it leaves out.
  const rootsFound = useMemo(() => {
    if (coverage !== 'complete' || !unplaced || unplaced.token !== placementsCheck || hydrationStatus !== 'ready' || traceActive || serverPlaced) return null
    if (dismissedRoots === unplaced.result.totalCount) return null
    const assignments = activeReferenceLayout.assignments
    const anchors = new Set(sortedLayers.map((l) => l.anchorUrn).filter(Boolean))
    const placedNow = (urn: string) => !!assignments[urn]?.layerId || anchors.has(urn)
    const counts = { ...unplaced.result.byType }
    for (const n of unplaced.result.nodes) if (placedNow(n.urn)) counts[n.entityType] = (counts[n.entityType] ?? 1) - 1
    const typeDef = (id: string) => schemaEntityTypes.find((t) => t.id === id)
    const byType = Object.entries(counts).filter(([, n]) => n > 0).map(([type, count]) => ({
      type, count, one: typeDef(type)?.name ?? type, many: typeDef(type)?.pluralName ?? `${typeDef(type)?.name ?? type}s`,
    }))
    if (byType.length === 0) return null
    const nodes = unplaced.result.nodes.filter((n) => !placedNow(n.urn))
    return { byType, atLeast: !unplaced.result.complete, nodes, total: unplaced.result.totalCount }
  }, [coverage, unplaced, placementsCheck, hydrationStatus, traceActive, serverPlaced, dismissedRoots, activeReferenceLayout, sortedLayers, schemaEntityTypes])
  // The columns they can be placed in: any that isn't an entity's own, those for their types first.
  const rootsColumns = useMemo(() => {
    if (!rootsFound) return []
    const types = new Set(rootsFound.byType.map((t) => t.type.toLowerCase()))
    const open = shownLayers.filter((l) => !l.anchorUrn)
    const forThem = (l: ViewLayerConfig) => (l.entityTypes ?? []).some((t) => types.has(String(t).toLowerCase()))
    return [...open.filter(forThem), ...open.filter((l) => !forThem(l))].map((l) => ({ id: l.id, name: l.name }))
  }, [rootsFound, shownLayers])
  /** Add them to the canvas, and take them off again with the change's Undo when nothing holds them. */
  const stageRoots = useCallback((
    nodesToAdd: GraphNode[], before: NormalizedReferenceLayout, after: NormalizedReferenceLayout,
    action: 'add-columns' | 'add-to-column', summary: string,
  ) => {
    const add = () => useCanvasStore.getState().addGraph(nodesToAdd.map((n) => toCanvasNode(n)), [])
    add()
    return stageMapping('view:unplaced-roots', before, after, action, summary, {
      discard: () => {
        const placed = currentLayout().assignments
        for (const n of nodesToAdd) if (!placed[n.urn]) useCanvasStore.getState().removeNode(n.urn)
      },
      reapply: add,
    })
  }, [stageMapping, currentLayout])
  const addRootsAsColumns = useCallback(() => {
    if (!rootsFound || traceWriteLockedRef.current()) return
    const before = currentLayout()
    let after = before
    rootsFound.nodes.forEach((n, i) => {
      const ordered = [...after.layers].sort((a, b) => a.order - b.order)
      const id = `layer-${Date.now()}-${i}`
      // Named by nobody: each takes its entity's name, and follows it.
      const fresh = { id, name: '', description: '', icon: 'Layers', color: freshLayerColor(ordered, ordered.length), entityTypes: [], order: ordered.length }
      after = layerOps.mapLayerToEntity({ ...after, layers: layerOps.appendLayer(after.layers, fresh) }, id, n.urn, { name: n.displayName || n.urn })
    })
    const what = rootsWhat(rootsFound, rootsFound.nodes.length)
    const id = stageRoots(rootsFound.nodes, before, after, 'add-columns', `Added ${what} as columns`)
    // Each column is what is inside its entity: its first page, as a load gives a mapped column.
    void loadChildrenBatch(rootsFound.nodes.filter((n) => (n.childCount ?? 0) > 0).map((n) => n.urn))
    useNotificationStore.getState().add({
      type: 'success',
      message: viewNotice(`Added ${what} as columns — each shows what’s inside it.`),
      action: discardAction(id),
      durationMs: MOVE_NOTICE_MS,
    })
  }, [rootsFound, currentLayout, stageRoots, loadChildrenBatch])
  const addRootsToColumn = useCallback((layerId: string) => {
    if (!rootsFound || traceWriteLockedRef.current()) return
    const before = currentLayout()
    const layer = before.layers.find((l) => l.id === layerId)
    if (!layer) return
    const what = rootsWhat(rootsFound, rootsFound.nodes.length)
    const after = assignmentOps.assignEntities(before, rootsFound.nodes.map((n) => n.urn), layerId)
    const id = stageRoots(rootsFound.nodes, before, after, 'add-to-column', `Added ${what} to “${columnName(layer)}”`)
    useNotificationStore.getState().add({
      type: 'success',
      message: viewNotice(`Added ${what} to “${columnName(layer)}”.`),
      action: discardAction(id),
      durationMs: MOVE_NOTICE_MS,
    })
  }, [rootsFound, currentLayout, stageRoots])
  const notNowRoots = useCallback(() => {
    if (activeViewId && unplaced) usePreferencesStore.getState().dismissUnplacedRoots(activeViewId, unplaced.result.totalCount)
  }, [activeViewId, unplaced])
  const unplacedRoots = useMemo(() => {
    if (!rootsFound) return null
    // Outside a draft it says so only to someone who can open one.
    const editable = layerEditsAllowed && !subsetFollows
    if (!editable && !openDraftOffer) return null
    const typeName = (id: string) => rootsFound.byType.find((t) => t.type === id)?.one ?? id
    return {
      byType: rootsFound.byType,
      atLeast: rootsFound.atLeast,
      listed: rootsFound.nodes.map((n) => ({ urn: n.urn, name: n.displayName || n.urn, typeName: typeName(n.entityType) })),
      columns: editable ? rootsColumns : undefined,
      onAddAsColumns: editable ? addRootsAsColumns : undefined,
      onAddToColumn: editable && rootsColumns.length > 0 ? addRootsToColumn : undefined,
      onOpenDraft: editable ? undefined : openDraftOffer,
      onNotNow: notNowRoots,
    }
  }, [rootsFound, layerEditsAllowed, subsetFollows, openDraftOffer, rootsColumns, addRootsAsColumns, addRootsToColumn, notNowRoots])
  // ── Keep this view complete? (KeepCompleteChip) ──
  // A view that never said, whose read found none it doesn't place: it holds every top-level entity
  // of its types today. Whether on purpose can't be told from that, so its editor is asked, in the
  // offer's place — once in this browser: marked when it is shown, answered or not, and never asked
  // here again. It stays for as long as the page is open, so what was asked when it opened decides.
  // Nothing is written to the view until an answer is chosen. A read that found some it doesn't
  // place says nothing: such a view is a lens, specialised.
  const [askedBefore] = useState(() => usePreferencesStore.getState().viewCoverageAsked)
  const [answering, setAnswering] = useState<string | null>(null)
  // None left out, counted as the offer counts them: a column's own entity is shown by its column
  // even when it is held as the column's anchor alone.
  const holdsEveryRoot = useMemo(() => {
    if (!unplaced || unplaced.token !== placementsCheck) return false
    const anchors = new Set(sortedLayers.map((l) => l.anchorUrn).filter(Boolean))
    const assignments = activeReferenceLayout.assignments
    const shownNow = unplaced.result.nodes.filter((n) => !!assignments[n.urn]?.layerId || anchors.has(n.urn)).length
    return unplaced.result.totalCount - shownNow === 0
  }, [unplaced, placementsCheck, sortedLayers, activeReferenceLayout])
  const askCoverage = coverage === undefined && viewCaps.canEdit && !!activeViewId && !askedBefore[activeViewId]
    && answering !== activeViewId && holdsEveryRoot
    && hydrationStatus === 'ready' && !traceActive && !serverPlaced
  useEffect(() => {
    if (askCoverage && activeViewId && !usePreferencesStore.getState().viewCoverageAsked[activeViewId]) {
      usePreferencesStore.getState().markViewCoverageAsked(activeViewId)
    }
  }, [askCoverage, activeViewId])
  // Saved on the view on its own (its settings, not its layout: never a draft's change).
  const answerCoverage = useCallback((next: 'complete' | 'specialised') => {
    if (!activeViewId) return
    setAnswering(activeViewId)
    updateView(activeViewId, { coverage: next })
      .then(() => useSchemaStore.getState().updateView(activeViewId, { coverage: next }))
      .catch((err) => {
        notify('error', `Couldn’t save that: ${err instanceof Error ? err.message : 'the view could not be saved'}`)
      })
      // Saved, the view says; not saved, the question is back, to answer again.
      .finally(() => setAnswering(null))
  }, [activeViewId, notify])
  const keepComplete = useMemo(() => (askCoverage ? {
    sourceName: exportDataSourceName,
    onKeep: () => answerCoverage('complete'),
    onOnlyHere: () => answerCoverage('specialised'),
  } : null), [askCoverage, exportDataSourceName, answerCoverage])
  const unassignedEntities = useMemo(() =>
    unassignedNodes.map((n) => ({
      id: n.id,
      label: (n.data?.label ?? n.data?.businessLabel ?? n.id) as string,
      type: n.data?.type as string | undefined,
    })), [unassignedNodes])
  // Truncated aggregated expansions: summed shown/total across all expanded
  // bundles whose detail was capped, plus a load-more that pages each one.
  const aggDetailStatus = useMemo(() => {
    let shown = 0
    let total = 0
    const truncatedIds: string[] = []
    aggregatedEdges.forEach((state, id) => {
      if (state.state === 'expanded' && state.detailTruncated) {
        shown += state.detailedEdges.length
        total += state.detailTotal ?? state.detailedEdges.length
        truncatedIds.push(id)
      }
    })
    return { shown, total, truncatedIds }
  }, [aggregatedEdges])
  const handleLoadMoreAggDetail = useCallback(() => {
    aggDetailStatus.truncatedIds.forEach(id => { void loadMoreAggregatedDetail(id) })
  }, [aggDetailStatus.truncatedIds, loadMoreAggregatedDetail])

  // ── Lineage Lens — ego-graph overlay (focus history; empty = closed).
  // Browser-style back/forward: moving the cursor never drops entries;
  // focusing a NEW node truncates the forward side first (the same
  // invariant as the staged-changes undo/redo).
  // Shared exploration links (?lens=…): decoded ONCE during the first
  // render so the lens opens directly on the shared picture (no
  // un-restored flash); the param strip and mode apply — external-
  // system updates — happen in the mount effect below. Malformed
  // tokens decode to null and the canvas opens normally.
  const [initialLensShare] = useState(() => {
    // A link that carries both opens the TRACE: it is the more specific
    // state, and two overlays racing each other on arrival is nobody's
    // intent. The lens token is dropped with the param strip below.
    if (initialTraceShare || atRevision) return null
    const raw = new URLSearchParams(window.location.search).get('lens')
    return raw ? decodeLensShare(raw) : null
  })
  const [lensHistory, setLensHistory] = useState<LensHistory>(() => (
    initialLensShare
      ? { entries: initialLensShare.entries, cursor: initialLensShare.cursor }
      : EMPTY_LENS_HISTORY
  ))
  // Trace = the Lens walked to the ends: every trace affordance opens
  // the lens with the full walk ON; ordinary lens entries keep the
  // classic one-hop ⊕ walk. The legacy /trace/v2 machinery below stays
  // wired but is no longer reachable from this canvas's entry points.
  const [lensFullWalk, setLensFullWalk] = useState(false)
  const openLensAt = useCallback((nodeId: string, fullWalk: boolean) => {
    setLensFullWalk(fullWalk)
    setLensHistory({ entries: [nodeId], cursor: 0 })
  }, [])
  const openLens = useCallback((nodeId: string) => openLensAt(nodeId, false), [openLensAt])
  /** Open the Lens on whatever is selected: the entity itself when one is
   *  held, or a synthetic focus CONTAINING them when several are. */
  const openLensForSelection = useCallback((ids: readonly string[]) => {
    if (ids.length === 0) return
    if (ids.length === 1) { openLens(ids[0]!) ; return }
    openLens(selectionFocusUrn(ids.map(id => displayMap.get(id)?.urn ?? id)))
  }, [openLens, displayMap])
  const lensRecenter = useCallback((nodeId: string) => setLensHistory(h => lensPush(h, nodeId)), [])
  const lensBack = useCallback(() => setLensHistory(lensBackward), [])
  const lensForward = useCallback(() => setLensHistory(lensForwardStep), [])
  // Path-trail jump: move the cursor to hop i without dropping the trail.
  const lensJumpTo = useCallback((index: number) => setLensHistory(h => lensJump(h, index)), [])
  const lensClose = useCallback(() => setLensHistory(EMPTY_LENS_HISTORY), [])
  // The lens reads ONE thing: the accumulated walk model for whichever
  // focal it is on. Server-lazy — one closure fetch on open, then a
  // further hop per ⊕ — cached per focal for the whole lens session, so
  // stepping Back is instant. Lens-local: never written to the canvas
  // store.
  const lensFocal = lensFocalOf(lensHistory)
  // The focus's name as THIS canvas knows it, for the lens's first paint:
  // until its model lands the lens can only derive a label from the URN,
  // and the capsule that says "Mapping the lineage of …" is the first
  // thing the reader sees (2026-08-22). One scan per focus change.
  const lensLabelHintFor = useCallback((urn: string): string | null => {
    const data = nodes.find(n => n.id === urn)?.data as { label?: string } | undefined
    return data?.label ?? null
  }, [nodes])
  const userLensInitialDepth = usePreferencesStore((s) => s.lensInitialDepth)
  // A share v2/v3 link's `depth` overrides the pref for exactly the
  // RESTORED focal's initial fetch: useLensWalk's own cache guard
  // (`startedRef`) means this can only ever matter for that ONE fetch —
  // once it has fired (or for any other focal), the user's own
  // preference is what's in effect, so this never becomes a silent,
  // permanent override for the rest of the session.
  const lensInitialDepth = initialLensShare && (initialLensShare.v === 2 || initialLensShare.v === 3) && lensFocal === initialLensShare.entries[initialLensShare.cursor]
    ? initialLensShare.depth
    : userLensInitialDepth
  // A selection focal is synthetic — there is nothing at that urn to walk.
  // Its MEMBERS are what the server is asked about; the union of their walks
  // then gets the synthetic focus spliced in below.
  const lensMembers = useMemo(() => selectionMembers(lensFocal), [lensFocal])
  const lensSeeds = useMemo(
    () => lensMembers ?? (lensFocal ? [lensFocal] : []),
    [lensMembers, lensFocal],
  )
  const lensWalk = useLensWalk(lensSeeds, provider, lensInitialDepth, lensFullWalk)
  // Trace and the Focus Lens walk the PUBLISHED graph, even in a draft: the server applies this
  // draft's saved deletions to the result, but it cannot walk links that only the draft has, so new
  // entities and new links (and anything reached only through them) are missing until the draft is
  // published — and unsaved edits never reach the server at all. Said once per draft, when a walk
  // first opens there, so a missing new entity doesn't read as lost data.
  const walkScopeNotedRef = useRef<Set<string>>(new Set())
  useEffect(() => {
    if (!effectiveBranchId || !(traceActive || lensFocal)) return
    if (walkScopeNotedRef.current.has(effectiveBranchId)) return
    walkScopeNotedRef.current.add(effectiveBranchId)
    notify('info', `${traceActive ? 'Trace' : 'The Focus Lens'} shows the published graph. New items and links in this draft appear here once it's published.`)
  }, [effectiveBranchId, traceActive, lensFocal, notify])
  // The rest of a restored exploration — applied once, inside the lens,
  // to the same focal the depth override above targets.
  const lensWalkSeed = useMemo<LensWalkSeed | null>(() => {
    if (!initialLensShare || (initialLensShare.v !== 2 && initialLensShare.v !== 3)) return null
    const { entries, cursor, direction, revealed, opened, collapsed, frameAll, framePages, frameQueries } = initialLensShare
    // T23 — a v2 link predates placements/condensed-open; the graceful
    // degrade is the same shape a fresh focal opens with (nothing
    // placed, everything condensed). T28 R3 — a v3 link's own
    // `railWindow` field still decodes (old links keep restoring) but is
    // no longer read into the seed — the window it named is gone.
    const { pinned, condensedOpen } = initialLensShare.v === 3
      ? initialLensShare
      : { pinned: [], condensedOpen: [] }
    return { nodeId: entries[cursor], direction, revealed, opened, collapsed, frameAll, framePages, frameQueries, pinned, condensedOpen }
  }, [initialLensShare])
  // "What is really inside this entity" — membership, which the lineage
  // walk structurally cannot answer (it only ever knows the
  // participants). A separate, separately-paged fetch for that reason.
  const lensChildren = useLensChildren(lensFocal, provider)
  // PERF: both hooks return a fresh object literal every render while
  // the methods inside are stable useCallbacks. Depending on the OBJECT
  // made each handler below new on every render, which changed the
  // Lens's card context identity — and both card memo comparators start
  // with `a.ctx === b.ctx &&`, so the content comparison was never
  // reached and every card re-rendered on every canvas tick. It also
  // churned the deps of the in-frame search debounce, which could keep
  // the 300ms timer resetting forever. Depend on the methods.
  const { extend: lensExtend, page: lensPage, retry: lensRetryWalk, pageSeeds: lensPageSeeds } = lensWalk
  const lensWalkApi = useMemo(
    () => ({ extend: lensExtend, page: lensPage, retry: lensRetryWalk, pageSeeds: lensPageSeeds }),
    [lensExtend, lensPage, lensRetryWalk, lensPageSeeds],
  )
  const { walkFor: lensWalkFor } = lensWalk
  const lensWalkEntry = useMemo(() => {
    if (!lensFocal) return null
    if (!lensMembers) return lensWalkFor(lensFocal)
    // Several entities: union their walks, then give the result a synthetic
    // focus that CONTAINS them, so the lens measures hops from the selection
    // exactly as it measures them from a container's contents.
    const entries = lensMembers.map(lensWalkFor).filter((e): e is NonNullable<typeof e> => e !== null)
    if (entries.length === 0) return null
    const model = unionWalkModels(entries.map((e) => e.model))
    if (!model) return null
    // The card's own header already reads SELECTION, so the name is just the
    // count. "3 selected entities" wrapped to "3 selectedentities" in the card.
    const label = `${lensMembers.length} entities`
    return {
      model: withSelectionFocus(model, lensMembers, label),
      status: entries.some((e) => e.status === 'loading')
        ? 'loading' as const
        : entries.some((e) => e.status === 'error')
          ? 'error' as const
          : 'done' as const,
      error: entries.find((e) => e.error)?.error ?? null,
      extendStatus: new Map(entries.flatMap((e) => [...e.extendStatus])),
      depth: Math.max(...entries.map((e) => e.depth)),
    }
  }, [lensFocal, lensMembers, lensWalkFor])
  const { loadAllChildren: loadLensAllChildren, loadChildrenOf: loadLensChildrenOf } = lensChildren
  useEffect(() => {
    focusLensRef.current = () => {
      // F, like T, takes the whole selection: several entities open the Lens
      // on all of them, as the header's Focus Lens does.
      if (bulkSelection.length > 1) { openLensForSelection(bulkSelection); return }
      const target = selectedNodeId ?? drawerNodeId
      if (target) setLensHistory({ entries: [target], cursor: 0 })
    }
  }, [selectedNodeId, drawerNodeId, bulkSelection, openLensForSelection])
  // Finish consuming the share link: strip the param, so refreshes and
  // copied URLs stay clean. The link's `mode` field is no longer applied
  // — the Lens has one body since 2026-08-23, and a link written when it
  // had two must not put a reader into a body that no longer exists.
  useEffect(() => {
    const params = new URLSearchParams(window.location.search)
    if (!params.has('lens') && !params.has('trace')) return
    params.delete('lens')
    params.delete('trace')
    const qs = params.toString()
    window.history.replaceState(null, '', `${window.location.pathname}${qs ? `?${qs}` : ''}${window.location.hash}`)
  }, [initialLensShare, initialTraceShare])

  // ── Anchor Rail — the selected node's off-screen partners docked as
  // proxy chips in their owning columns. The overlay computes the
  // payload (it owns visibility truth) and pushes it here only on real
  // content change; columns render the chips; next frame the overlay
  // anchors the focus edges to the chip rects. Chip click reuses the
  // reveal mechanism (per-partner Frame); the "+N more" overflow routes
  // to the Lens — the full, searchable list.
  // Selecting a collapsed container draws its lines. Its lineage is its
  // rows', and the canvas asks for roll-ups only among the rows it draws and
  // those it holds past a page: one whose partners are rows past another
  // column's page that no holder cell names, or rows inside a closed row,
  // had lineage and no line. So for a selected container drawn closed, with
  // lineage one way that its drawn lines do not account for — none drawn,
  // flows into a column that names no row, lineage held, or more of its own
  // flows counted than drawn — the canvas asks for all of its roll-ups that
  // way (useContainerRollups). The projection places their far ends, and the
  // partner reveal above brings in the rows of other columns among them.
  // On a reader that cannot count (a branch), nothing says a container has
  // lineage, and selecting it is how to find out: it asks both ways. A
  // closed group selected asks for its container members, each on its own
  // counts: their lines are the group's. Each way of each container once per
  // selection; one opened, or gone, takes its cells. Never while a trace
  // holds the canvas. A cell to what the
  // container holds or what holds it, as far as the canvas knows (loaded
  // containment, chains it has), is dropped before its end is asked about.
  const containerAskedRef = useRef<{ selection: string; asked: Set<string> }>({ selection: '', asked: new Set() })
  const containmentRef = useRef({ parentMap, ancestorChains })
  useEffect(() => { containmentRef.current = { parentMap, ancestorChains } })
  // Where an Anchor Rail entry's partner sits (LayerColumn). Read through the
  // ref, so its identity never changes and the memoised columns never
  // re-render for it.
  const railPathOf = useCallback((id: string) => {
    const { parentMap: parents, ancestorChains: chains } = containmentRef.current
    return containmentUpPath(id, parents, chains)
  }, [])
  useEffect(() => {
    const selection = selectedNodeIds.join('\n')
    if (containerAskedRef.current.selection !== selection) {
      containerAskedRef.current = { selection, asked: new Set() }
    }
    const { asked } = containerAskedRef.current
    const closedContainer = (id: string) => {
      const node = displayMap.get(id)
      return !!node && !expandedNodes.has(id) && !id.startsWith('logical:')
        && (node.children.length > 0 || Number(node.data?.childCount) > 0)
    }
    // Drawn closed, or folded into a closed group on the canvas.
    const heldClosed = (id: string) => closedContainer(id) && (drawnRows.has(id) || closedGroupOf.has(id))
    const asks = { out: [] as string[], in: [] as string[] }
    const picked = new Set(selectedNodeIds)
    const selected = traceWriteLocked() ? [] : [
      ...selectedNodeIds.filter(id => drawnRows.has(id) && closedContainer(id)),
      ...[...closedGroupOf].filter(([member, row]) => picked.has(row) && closedContainer(member)).map(([member]) => member),
    ]
    if (selected.length > 0) {
      // The flows each card's drawn lines stand for, per way.
      const drawn = { in: new Map<string, number>(), out: new Map<string, number>() }
      const add = (way: 'in' | 'out', id: string, n: number) => drawn[way].set(id, (drawn[way].get(id) ?? 0) + n)
      for (const e of drawableLineageEdges) {
        const n = Number(e.edgeCount) || 1
        add('out', e.source, n)
        add('in', e.target, n)
        if (e.isBidirectional) { add('in', e.source, n); add('out', e.target, n) }
      }
      for (const id of selected) {
        const urn = displayMap.get(id)?.urn || id
        const total = lineagePortTotals.get(id)
        const ports = nodePorts.get(id)
        const outside = offCanvasByNode.get(id)
        for (const way of ['out', 'in'] as const) {
          const evidence = (total?.[way] ?? 0) + ((way === 'in' ? total?.rollupIn : total?.rollupOut) ?? 0)
            + (ports ? ports.left[way] + ports.right[way] + ports.held[way] : 0) + (outside?.[way] ?? 0)
          const drawnFlows = drawn[way].get(id) ?? 0
          const undrawn = drawnFlows === 0 ? evidence > 0 || uncountable
            : [...(outside?.columns.values() ?? [])].some(flows => flows[way] > 0)
              || (ports?.held[way] ?? 0) > 0 || (total?.[way] ?? 0) > drawnFlows
          const key = `${way}\n${urn}`
          if (!undrawn || asked.has(key)) continue
          asked.add(key)
          asks[way].push(urn)
        }
      }
    }
    const inside = (container: string, far: string) => {
      const { parentMap: parents, ancestorChains: chains } = containmentRef.current
      const up = (end: string) => containmentUpPath(end, parents, chains)
      return up(far).includes(container) || up(container).includes(far)
    }
    void fetchContainerRollups(asks, urn => heldClosed(urnToIdMap.get(urn) ?? urn), inside)
  }, [selectedNodeIds, displayMap, drawnRows, expandedNodes, closedGroupOf, drawableLineageEdges, lineagePortTotals, nodePorts,
    offCanvasByNode, uncountable, urnToIdMap, fetchContainerRollups, traceWriteLocked])

  // The curated "outside this view" cue on each card, and the selected
  // card's chip: the flows the projection PLACED outside the view
  // (offCanvasByNode), never a total less the edges loaded — a partner past
  // a page, or inside the card, is not loaded and is in the view.
  const showExternalCue = activeEntityScope === 'curated' && showMissingConnectionIndicators
  const selectedExternalLineage = useMemo(() => {
    const outside = showExternalCue && selectedNodeId ? offCanvasByNode.get(selectedNodeId) : undefined
    return outside && outside.in + outside.out > 0 ? { in: outside.in, out: outside.out } : null
  }, [showExternalCue, selectedNodeId, offCanvasByNode])

  // ── External lineage PREVIEW (feature-flagged) — the guided
  // click-through: list ONE node's out-of-scope partners on demand
  // (bounded: one name lookup) and show them in the Lens, badged.
  // Nothing enters the canvas store — a preview must never mutate a
  // curated view's scope.
  const externalLineagePreview = usePreferencesStore((s) => s.externalLineagePreview)
  const [externalPreview, setExternalPreview] = useState<{
    nodeId: string
    loading: boolean
    records: Array<{ urn: string; label: string; direction: 'in' | 'out'; edgeType: string }>
  } | null>(null)
  const handlePreviewExternal = useCallback(async (target?: string) => {
    const urn = target ?? selectedNodeId
    if (!urn) return
    setExternalPreview({ nodeId: urn, loading: true, records: [] })
    openLens(urn)
    try {
      // The partners are the far ends the projection placed outside, not
      // the node's own edges read again: a row of an anchored column past
      // its loaded page is not loaded, and is in the view; a partner with no
      // place yet is not listed either; and a closed container's partners
      // are its rows', which only its roll-ups name.
      const outside = offCanvasByNode.get(urn)
      const partners = new Map<string, 'in' | 'out'>()
      outside?.outPartners.forEach(p => partners.set(p, 'out'))
      outside?.inPartners.forEach(p => { if (!partners.has(p)) partners.set(p, 'in') })
      // The badge is the type of the node's own flow to a partner, from one
      // pass over the store; a partner only a roll-up names has none.
      const edgeTypes = new Map<string, string>()
      for (const e of useCanvasStore.getState().edges) {
        const way = e.source === urn ? 'out' : e.target === urn ? 'in' : undefined
        const p = way === 'out' ? e.target : e.source
        if (!way || partners.get(p) !== way || edgeTypes.has(p)) continue
        const type = normalizeEdgeType(e)
        if (!isContainmentEdge(type) && type !== 'AGGREGATED' && !e.data?.isAggregated) edgeTypes.set(p, type)
      }
      const partnerUrns = [...partners.keys()].slice(0, 100)
      const named = partnerUrns.length > 0
        ? await provider.getNodes({ urns: partnerUrns, limit: partnerUrns.length })
        : []
      const labelByUrn = new Map(named.map(n => [n.urn, n.displayName]))
      setExternalPreview({
        nodeId: urn,
        loading: false,
        records: partnerUrns.map(p => ({
          urn: p,
          label: labelByUrn.get(p) || p.split(':').pop() || p,
          direction: partners.get(p)!,
          edgeType: edgeTypes.get(p) ?? '',
        })),
      })
    } catch {
      // Preview is advisory — fail closed to "no preview", never block the lens.
      setExternalPreview({ nodeId: urn, loading: false, records: [] })
    }
  }, [selectedNodeId, provider, openLens, offCanvasByNode, isContainmentEdge])

  // A stub's click. Its lineage leaves the view, so there is nothing to bring
  // in: the Focus Lens on its row shows where it goes — with the external
  // preview's partners badged, when that is on. Declared below both, which a
  // callback naming them must be.
  const openOffCanvasInLens = useCallback((nodeId: string) => {
    if (externalLineagePreview) void handlePreviewExternal(nodeId)
    else openLens(nodeId)
  }, [externalLineagePreview, handlePreviewExternal, openLens])

  // The Anchor Rail — the focused entity's off-screen partners as chips in
  // their columns — is decided by the overlay (the selection at once, a
  // hovered entity after a dwell) and read by each column from its store.
  const handleProxyMore = useCallback(() => {
    const target = useAnchorRailStore.getState().focusId ?? selectedNodeId
    if (target) openLens(target)
  }, [selectedNodeId, openLens])

  // ── Frame pill — offer to frame off-screen 1-hop neighbors on select ──
  // Never auto-scrolls: business users hate surprise camera moves. The
  // pill appears only when a meaningful share of the selection's
  // neighborhood is outside the viewport, and dismisses on deselect.
  const [framePill, setFramePill] = useState<{ nodeId: string; neighborIds: string[]; offCount: number } | null>(null)

  // ── Framed-mode chrome — explicit exit for the framed state ──────────
  // Clicking "Frame" reveals + centers the selection's neighborhood, and
  // the focus dimming makes the canvas read as a MODE — but the only way
  // out was the undiscoverable Esc. This context drives a persistent
  // pill that names the state, offers an explicit "Exit frame" (which
  // mirrors Esc exactly: clear the selection), and shows the Esc hint so
  // the shortcut becomes learnable. Dismissed automatically when the
  // framed selection changes or clears.
  const [framedContext, setFramedContext] = useState<{ nodeId: string; count: number } | null>(null)
  const framedShown = !!framedContext && selectedNodeId === framedContext.nodeId
  // Their slot, stacked on the chrome below it (FRAME_SLOT_BOTTOM), reserves
  // its band while either shows.
  const frameSlotRef = useRef<HTMLDivElement>(null)
  useBandReservation(frameSlotRef, '--frame-slot-height', reserveFrameSlot, !!framePill || framedShown)
  useEffect(() => {
    if (!framedContext) return
    if (selectedNodeId === framedContext.nodeId) return
    // rAF-deferred like the framePill effect — keeps the reset out of the
    // synchronous render/effect path (react-hooks/set-state-in-effect).
    const raf = requestAnimationFrame(() => setFramedContext(null))
    return () => cancelAnimationFrame(raf)
  }, [selectedNodeId, framedContext])
  const exitFrame = useCallback(() => {
    useCanvasStore.getState().clearSelection()
    setFramedContext(null)
  }, [])
  useEffect(() => {
    // rAF defers both the DOM measurement (post-paint rects) and the
    // state write off the effect's synchronous path. Deps use the STABLE
    // edge fingerprint (+ ref read) — the projected array's identity
    // churns per hover via delegation stamping, and re-measuring a hub
    // node's whole fan on every hover flick would jank. Measurement is
    // sampled: past the cap the neighborhood is off-screen-heavy by
    // construction, and the pill's decision doesn't need exact counts.
    const MEASURE_CAP = 300
    const raf = requestAnimationFrame(() => {
      if (!selectedNodeId) { setFramePill(null); return }
      const neighborIds = new Set<string>()
      for (const e of visibleLineageEdgesRef.current) {
        if (e.source === selectedNodeId && e.target !== selectedNodeId) neighborIds.add(e.target)
        else if (e.target === selectedNodeId && e.source !== selectedNodeId) neighborIds.add(e.source)
      }
      if (neighborIds.size === 0) { setFramePill(null); return }
      const box = horizontalScrollRef.current?.getBoundingClientRect()
      const ids = [...neighborIds]
      const sample = ids.slice(0, MEASURE_CAP)
      let off = 0
      for (const id of sample) {
        const el = document.getElementById(`layer-node-${id}`)
        if (!el || !box) { off++; continue }
        const r = el.getBoundingClientRect()
        if (r.bottom < box.top || r.top > box.bottom || r.right < box.left || r.left > box.right) off++
      }
      setFramePill(off / sample.length > 0.3 ? { nodeId: selectedNodeId, neighborIds: ids, offCount: off } : null)
    })
    return () => cancelAnimationFrame(raf)
  }, [selectedNodeId, visibleLineageEdgesFingerprint])

  // Highlight state: connected nodes/edges for selected node. With several
  // selected, `selectionLineage` is the SelectionBar's "↑ N in · ↓ M out",
  // counted off the same lines.
  const { highlightState, isHighlightActive: isClickHighlightActive, selectionLineage } = useHighlightState({
    selectedNodeId, selectedNodeIds, visibleLineageEdges: effectiveLineageEdges,
    isTracing: traceActive, displayMap, childMap,
  })

  // The HOVER highlight (lighter, deferring to this one) is the overlay's,
  // applied to the DOM — see hoverSpotlight.ts.
  const assistantLit = !isClickHighlightActive && assistantHighlight !== null
  const isHighlightActive = isClickHighlightActive || assistantLit
  const mergedHighlightNodes = assistantLit ? assistantHighlight.ids : highlightState.nodes
  const mergedHighlightEdges = highlightState.edges

  // The Connections panel's highlight is a deliberate gesture on the panel,
  // so while it is active it wins over hover/click — on the OVERLAY only.
  // It carries edge ids and no nodes; routed to the columns as well, an
  // active highlight with an empty node set would dim every card.
  const [connectionHighlight, setConnectionHighlight] = useState<ReadonlySet<string> | null>(null)
  // A highlight must not outlive the board it pointed at: switching view, and
  // crossing into or out of a trace, replace every edge id under it.
  // Reconciled as the change ARRIVES — React's "adjusting state when a prop
  // changes", the same idiom the panel uses, not an effect, which would paint
  // the stale highlight for one committed frame first.
  // Keyed on `overlay.active`, the same signal the panel drops its own pin
  // on: clearing on `traceActive` instead left the pinned ROW lit for the
  // whole walk with nothing lit on the board to match it. NOT keyed on the
  // traced urn: a re-focus inside a trace keeps the panel's pin, which
  // re-emits against the new model, so clearing here would only blank the
  // board for a frame.
  const [highlightScope, setHighlightScope] = useState({ viewId: connectionsViewId, tracing: overlay.active })
  if (highlightScope.viewId !== connectionsViewId || highlightScope.tracing !== overlay.active) {
    setHighlightScope({ viewId: connectionsViewId, tracing: overlay.active })
    setConnectionHighlight(null)
  }
  // A Connections search lights its lines third: after the Connections
  // panel's highlight and a selection's. Its view only, and never during a
  // trace — `searchEdges` holds none there.
  const searchLineIds = useMemo(() => new Set<string>(searchLines.map(e => e.id)), [searchLines])
  const searchLit = !connectionHighlight && !isHighlightActive && searchLineIds.size > 0
  const overlayHighlightEdges = useMemo(
    () => (connectionHighlight ? new Set(connectionHighlight) : searchLit ? searchLineIds : mergedHighlightEdges),
    [connectionHighlight, searchLit, searchLineIds, mergedHighlightEdges]
  )
  // The lines the view's relationship display rules paint, and how (ruleLines.ts): a line is
  // painted for any relationship it stands for that a rule matches. Not in a trace, whose wires
  // stand for no relationships of their own.
  const ruleMeta = useDisplayRuleMatchStore((s) => s.ruleMeta)
  const ruleEdgeMatches = useDisplayRuleMatchStore((s) => s.matchEdgesByRule)
  const ruleLooks = useMemo(() => (overlay.active ? undefined
    : memberRuleLooks(ruleMeta, ruleEdgeMatches, browseVisibleLineageEdges as MemberLine[])),
  [overlay.active, ruleMeta, ruleEdgeMatches, browseVisibleLineageEdges])

  // A lit line's badge: how many matches it draws, at least, while pages of
  // them remain.
  const searchCountLabels = useMemo(() => (searchLit
    ? new Map(searchLines.map(e => [e.id as string, `${e.searchMatches}${matchedEdgesComplete ? '' : '+'}`]))
    : undefined), [searchLit, searchLines, matchedEdgesComplete])

  const clearSelection = useCanvasStore((s) => s.clearSelection)

  // A click on a line opens what it stands for in the relationship drawer —
  // resolved NOW, against the lines as drawn, because a line's id does not
  // outlive the next expand, drill or filter.
  const handleEdgeClick = useCallback((lineId: string) => {
    const line = visibleLineageEdges.find(e => e.id === lineId)
    if (!line) return
    const { edges: storeEdges, openEdgeDrawer } = useCanvasStore.getState()
    selectEdge(lineId)
    openEdgeDrawer(targetFromLine(line as DrawnLine, (id) => storeEdges.find(e => e.id === id)))
  }, [visibleLineageEdges, selectEdge])

  // Drill-down: double-click an AGGREGATED edge to fetch finer-level lineage
  // between the two ancestors and merge it into the canvas. The trace store
  // tracks each drilldown by `${sourceUrn}->${targetUrn}@${atLevel}` so collapse
  // can revert. Single-click opens the relationship drawer (handleEdgeClick).
  const handleEdgeDoubleClick = useCallback(async (edgeId: string) => {
    // Resolve the bundle from the projected edges first — bundle ids look
    // like `bundle-${sourceId}->${targetId}` and are not in the canvas
    // store. Falling back to the store lookup keeps the legacy AGGREGATED
    // drill path working when callers pass a raw store edge id.
    const bundle = visibleLineageEdges.find(e => e.id === edgeId)
    const storeEdge = edges.find(e => e.id === edgeId)

    // ── Path 1: browse-mode bundle drill ─────────────────────────────────
    //
    // Iterative reveal: expand whichever endpoint has unrevealed children
    // (priority: source first, then target if source had nothing to expand).
    // Each double-click peels one layer; the projection re-bundles at the
    // next-finer level, so the user can keep drilling. Works in BOTH
    // browse and trace mode for client-side bundles — the trace AGGREGATED
    // server drill (Path 2) only kicks in when the bundle itself is the
    // server-returned AGG edge.
    if (bundle && bundle.isBundled) {
      const isServerAgg = bundle.isAggregated  // backed by server AGGREGATED edge
      if (!isServerAgg || !trace.isTracing) {
        // Resolve against what is ON SCREEN: during a trace the rows and the
        // expansion are the overlay's, so reading displayMap/expandedNodes
        // would test the browse tree behind it and peel the wrong layer (or
        // decide there is nothing to peel).
        const onScreen = overlayRef.current?.active ? renderMapRef.current : displayMap
        const openNow: ReadonlySet<string> = overlayRef.current?.active
          ? overlayRef.current.traceExpansion
          : expandedNodes
        const trySource = onScreen.get(bundle.source)
        const tryTarget = onScreen.get(bundle.target)
        const sourceHasChildren = !!trySource && !openNow.has(bundle.source)
          && (((trySource.data?.childCount as number) ?? trySource.children?.length ?? 0) > 0)
        const targetHasChildren = !!tryTarget && !openNow.has(bundle.target)
          && (((tryTarget.data?.childCount as number) ?? tryTarget.children?.length ?? 0) > 0)
        if (sourceHasChildren || targetHasChildren) {
          // The two clicks of this double-click opened the drawer on the line
          // being drilled. The drill replaces that line — don't leave its drawer behind.
          const open = useCanvasStore.getState().drawerEdge
          if (open && (open.kind === 'connection' ? open.id : open.lineId) === edgeId) {
            useCanvasStore.getState().closeNodeDrawer()
          }
        }
        if (sourceHasChildren) await toggleNode(bundle.source)
        if (targetHasChildren) await toggleNode(bundle.target)
        // If neither side had unrevealed children, fall through and let the
        // server-AGG drill (Path 2) try below — for nested trace structures
        // the same bundle can be both client-collapsed AND a server AGG
        // edge underneath. No-op if not in trace mode / not aggregated.
        if (sourceHasChildren || targetHasChildren) return
      }
    }

    // ── Path 2: server AGGREGATED drill (trace mode only) ────────────────
    if (!trace.isTracing) return
    const edgeForDrill: any = storeEdge ?? bundle
    if (!edgeForDrill) return
    const isAggregated =
      String((edgeForDrill?.data?.edgeType) ?? '').toUpperCase() === 'AGGREGATED'
      || edgeForDrill?.isAggregated
    if (!isAggregated) return

    // The server drill needs URNs, not visible node IDs. For server-edge
    // ids the source/target are already URNs; for projected bundles the
    // source/target are node IDs that we resolve through displayMap.
    const resolveUrn = (id: string): string | undefined => {
      if (!id) return undefined
      const node = displayMap.get(id)
      return (node?.urn as string | undefined) ?? id
    }
    const sourceUrn = resolveUrn(edgeForDrill.source ?? edgeForDrill.sourceUrn)
    const targetUrn = resolveUrn(edgeForDrill.target ?? edgeForDrill.targetUrn)
    if (!sourceUrn || !targetUrn) return

    const currentLevel = trace.result?.effectiveLevel ?? 0
    const expanded = await trace.expandAggregatedEdge(sourceUrn, targetUrn, currentLevel)
    if (expanded) mergeDrilldownIntoCanvas(expanded)
  }, [trace, edges, visibleLineageEdges, displayMap, expandedNodes, toggleNode, mergeDrilldownIntoCanvas])

  // Background click handler to clear selection/highlight
  const handleBackgroundClick = useCallback((e: React.MouseEvent) => {
    // Skip if clicking on an interactive element (tree items, edges, search boxes, etc.)
    if ((e.target as HTMLElement).closest('[data-canvas-interactive]')) return
    clearSelection()
  }, [clearSelection])

  // Build Mode's target layer for this session — same 3-tier resolution as
  // the rail's onEntityStaged: the creation layer → else the root parent's
  // layer → else the first layer. Fixed for the whole batch (Build's
  // parentUrn/layerId don't change mid-Apply, unlike the rail's per-row live
  // retarget). Passed to BuildPanel's placement hint and used by onRowStaged
  // below to write both the canonical view-config entry and the optimistic
  // session assignEntityToLayer.
  const buildLayerId = builderLayerId
    ?? (builderParentUrn ? nodeLayerMap.get(builderParentUrn) : undefined)
    ?? sortedLayers[0]?.id
  // Auto-by-type placement: each Build row lands in the column configured for
  // ITS type (falling back to buildLayerId). Derived from the view's own layer
  // config — ontology-agnostic.
  // Flag-on: the column the contract picks for each type a rule names.
  const buildTypeLayerMapMemo = useMemo(
    () => (placementSpec ? buildTypeLayerMapFromContract(placementSpec) : buildTypeLayerMap(sortedLayers)),
    [placementSpec, sortedLayers])
  // Flag-on: the layer onRowStaged's contract call puts a top-level row in, pinned or not, for the
  // Grid's Layer cell and the Paste preview. Before Apply a row has no urn, so a urnPattern rule is
  // matched against an empty one there.
  const buildContractRowLayer = useMemo<ContractRowLayer | undefined>(() => (placementSpec
    ? row => suggestPlacement(placementSpec, buildRowFacts(row, ''),
      { chosenLayerId: row.layerId, defaultLayerId: buildLayerId }).layerId ?? undefined
    : undefined), [placementSpec, buildLayerId])

  // The drawers are memoised: what this canvas hands them must keep its identity across renders.
  const drawerTraceUp = useCallback((nodeId: string) => startCanvasTrace(nodeId, 'up'), [startCanvasTrace])
  const drawerTraceDown = useCallback((nodeId: string) => startCanvasTrace(nodeId, 'down'), [startCanvasTrace])
  const drawerFullTrace = useCallback((nodeId: string) => startCanvasTrace(nodeId, 'both'), [startCanvasTrace])
  const drawerLocateMany = useCallback((ids: string[]) => { void locateManyOnCanvas(ids) }, [locateManyOnCanvas])
  // An Anchor Rail entry for several entities in one card: open the card
  // down to each (every reveal pulses), then scroll to the first — the rest
  // sit beside it. Not locateManyOnCanvas: it scrolls only to rows missing
  // from the DOM, and these land mounted in the overscan, just out of view.
  const railRevealMany = useCallback((ids: string[]) => {
    void Promise.allSettled(ids.slice(1).map(id => revealOnCanvas(id, { skipFocus: true })))
      .then(() => revealOnCanvas(ids[0]))
  }, [revealOnCanvas])
  const drawerStartEditing = canManage && versioningEnabled && canEnterEdit && editModeEnabled && !traceActive ? handleEnterEdit : undefined

  return (
    <div
      data-trace-active={traceActive ? 'true' : 'false'}
      className={cn("h-full w-full flex flex-col overflow-hidden bg-gradient-to-br from-canvas via-canvas to-canvas-elevated/30", className)}
    >
      {/* One session for the whole canvas — the header box and the results
          panel read it from here. The columns read the narrow slice
          nested inside it: the session changes identity on every
          character typed in the header, and a column that re-rendered on
          that rebuilt its whole flat tree per keystroke. */}
      <ViewSearchSessionContext.Provider value={search}>
      <ViewRowSearchContext.Provider value={search.rowSearch}>
      {/* Row layout: [left rail SearchMapPanel] + canvas column + [right-rail panels].
          When a panel opens it joins the row as a flex sibling so the entire
          canvas (header + body) shrinks horizontally rather than being
          overlaid.

          Left rail: Advanced Search (independent slot — coexists with any
          right-rail panel, so the user can keep refining their query while
          inspecting a hit in the entity drawer).
          Right rail: mutually exclusive — selection > edge-panel > creation. */}
      <div className="flex-1 flex flex-row min-h-0 overflow-hidden">
      {/* SearchMapPanel is internally AnimatePresence-gated on `open` —
          wrapping it in another AnimatePresence + conditional double-gates
          the exit (the unmount races the inner exit animation and can
          strand it). Render persistently; it owns its own presence. */}
      <SearchMapPanel
        open={search.panelOpen}
        onClose={search.closePanel}
        viewId={activeView?.id ?? ''}
        session={search.advanced}
        onClear={search.clearQuery}
        onRevealNode={revealSearchHit}
        onFrameMatches={handleFrameMatches}
        onNarrowMatches={narrowEnabled ? narrowFromSearch : undefined}
        onEditMatches={canvasWritable ? editFromSearch : undefined}
        onEditPicked={canvasWritable
          ? (urns) => usePropertyJobsStore.getState().requestOp({ target: { kind: 'selection', ids: urns } })
          : undefined}
        onEditPickedEdges={canvasWritable
          ? (ids) => usePropertyJobsStore.getState().requestOp({ target: { kind: 'relationships', ids } })
          : undefined}
        onComparePickedEdges={(members) => useCanvasStore.getState().openEdgeDrawer(targetFromMembers(members))}
        onSaveMatchesAsView={(canSaveSearchAsView || editingSubset) ? onSaveMatchesAsView : undefined}
        saveMatchesLabel={editingSubset ? `Update “${editingSubset.name}”…` : undefined}
      />
      <div className="flex-1 min-w-0 flex flex-col overflow-hidden relative">
      <ContextViewHeader
        showLineageFlow={showLineageFlow}
        onToggleLineageFlow={() => setShowLineageFlow(!showLineageFlow)}
        showEdgeDirection={showEdgeDirection}
        onToggleEdgeDirection={toggleEdgeDirection}
        lineageRenderMode={lineageRenderMode}
        onSetLineageRenderMode={setLineageRenderMode}
        traceActive={traceActive}
        canTrace={bulkSelectionCount > 0}
        traceSeedCount={bulkSelectionCount}
        canOpenLens={selectedNodeIds.length > 0}
        multiSelectArmed={multiSelectArmed}
        onToggleMultiSelect={() => setMultiSelectArmed(!multiSelectArmed)}
        onStartTrace={() => { if (bulkSelectionCount > 0) startCanvasTrace(bulkSelection) }}
        onExitTrace={exitCanvasTrace}
        lineageReady={hydrationPhase === 'complete'}
        traceUpstreamDepth={traceDepthUp}
        traceDownstreamDepth={traceDepthDown}
        traceHistory={headerTraceHistory}
        onResumeTraceHistory={resumeTraceHistory}
        onClearTraceHistory={clearTraceHistory}
        onCopyTraceHistoryLink={traceHistoryLink}
        savedTraces={savedList}
        onOpenLens={() => openLensForSelection(selectedNodeIds)}
        onSetTraceDepth={(dir, value) => {
          // A VIEW limit on the already-walked flow — applies instantly,
          // no refetch (the walk holds the whole flow in memory).
          if (dir === 'upstream') setTraceDepthUp(value)
          else setTraceDepthDown(value)
          recordTraceView(dir === 'upstream' ? { depthUp: value } : { depthDown: value })
        }}
        onTogglePropertyManager={() => setPropertyManagerOpen((open) => !open)}
        propertyManagerOpen={propertyManagerOpen}
        branchWorkspaceId={branchWorkspaceId}
        branchDataSourceId={dataSourceId}
        syncStatus={layoutSyncStatus}
        onRetrySync={() => { void flushLayoutSave() }}
        isDraft={isDraft}
        canManage={canManage}
        canEnterEdit={canEnterEdit}
        onEnterEdit={handleEnterEdit}
        onExitEdit={handleExitEdit}
        pendingChangeCount={stagedCount}
        draftChangeCount={draftChangeCount}
        onOpenStagedChanges={openStagedChangesPanel}
        // A pending layout edit is saved first: the import writes its placements into the same
        // overlay, and the debounced save landing after it would put the old layout back over them.
        onImport={() => { void flushLayoutSave().then(() => setShowImportDialog(true)) }}
        onExport={() => setShowExportDialog(true)}
        thisView={thisView}
        canUndo={!stagedSaving && (stagedCount > 0 || stagedPastCount > 0)}
        canRedo={!stagedSaving && stagedRedoCount > 0}
        onUndo={undoStagedChange}
        onRedo={redoStagedChange}
        connectToolOn={edgeConnect.state.tool}
        onToggleConnectTool={canvasWritable ? edgeConnect.toggleTool : undefined}
        canvasZoom={canvasZoom}
        onSetCanvasZoom={setCanvasZoom}
        onFitToWidth={handleFitToWidth}
        onOpenOrphans={() => setOrphansOpen(true)}
        canvasDensity={canvasDensity}
        onSetCanvasDensity={setCanvasDensity}
        showCanvasTypeBadge={showCanvasTypeBadge}
        onToggleCanvasTypeBadge={toggleCanvasTypeBadge}
        subtleCanvasTreeLines={subtleCanvasTreeLines}
        onToggleSubtleCanvasTreeLines={toggleSubtleCanvasTreeLines}
        onResetCanvasDisplaySettings={resetCanvasDisplaySettings}
      />

      <div data-canvas-body className="flex-1 w-full h-full relative overflow-hidden bg-canvas flex flex-col">
        {/* Trace UI lives in TraceBottomDock at the bottom of canvas-body.
            EntityDrawer keeps the right rail. Both surfaces are independent.
            NO AnimatePresence: the dock has no exit animation to wait for
            (see TraceBottomDock), so wrapping it would only keep it mounted
            after the trace ends. It unmounts with `traceActive`. */}
        {traceActive && (
            <TraceBottomDock
              trace={dockTrace}
              displayMap={displayMap}
              availableEdgeTypes={lineageEdgeTypes}
              granularityOptions={granularityOptions}
              resolveEdgeColor={resolveEdgeColor}
              expanded={dockExpanded}
              onToggleExpanded={() => setDockExpanded(v => !v)}
              onExit={exitCanvasTrace}
              onJumpToUrn={(urn) => {
                const id = urnToIdMap.get(urn) ?? urn
                startCanvasTrace(id)
              }}
              onHistoryBack={traceBack}
              onHistoryForward={traceForward}
              canHistoryBack={traceHistory.cursor > 0}
              canHistoryForward={traceHistory.cursor < traceHistory.entries.length - 1}
              nativeMode={traceActive}
              share={traceShare}
              focusLabel={tracedLabel ?? undefined}
              seeds={traceSeeds}
              onRemoveSeed={removeTraceSeed}
              // An entity only the walk holds opens too: the drawer resolves
              // it through `resolveTraceNode`.
              onOpenDetails={(ref) => useCanvasStore.getState().openNodeDrawer(urnToIdMap.get(ref) ?? ref)}
              outsideView={overlay.view?.outsideView ?? 0}
              keep={traceKeepActions}
              sinceSaved={sinceSaved}
            />
        )}

        {/* THE TOP OF THE CANVAS — one status stack (CanvasStatusStack): the
            banners, then what the canvas is showing, in flow; what it is doing
            floats just below. Each lane most important first. Everything here
            used to place itself, and any two of them could cover each other or
            slide under the columns. */}
        <CanvasStatusStack
          notices={<>
            {/* A load that came back short, over data still on screen —
                from CanvasRouter, which holds its retry. First: it is about
                everything else on the board. */}
            {providerPill}

            {/* Narrowed — the canvas shows part of the view, and says so for as
                long as it does, connecting included: the canvas is still
                narrowed then. Not during a trace, which draws its own picture
                rather than the narrowed one. */}
            {narrowEnabled && narrowApplied && !traceActive && narrowViewId && (
              <NarrowChip
                applied={narrowApplied}
                onEdit={() => openNarrow({ spec: narrowApplied.spec, seedsLabel: narrowApplied.seedsLabel, seedNames: narrowApplied.seedNames })}
                onClear={clearNarrow}
                link={canShareNarrow(narrowApplied.spec) ? () => narrowLink(narrowApplied.spec, narrowApplied.seedsLabel) : undefined}
                onRetry={() => { void narrowNow(narrowApplied) }}
                onSaveAsView={canSaveAsView
                  ? () => setSaveAsDraft({ spec: narrowApplied.spec, seedsLabel: narrowApplied.seedsLabel, seedNames: narrowApplied.seedNames })
                  : undefined}
              />
            )}
          </>}
          activity={<>
            {/* THE CAPSULE — the board narrates while the trace computes (D4).
                Visible from the FIRST click: the session opens instantly but the
                overlay only draws once the model holds the focus, and the walk
                then runs hands-free for as long as the flow is wide. Pointer
                events only on its own buttons (the board underneath stays
                interactive), and — like the dock — no AnimatePresence: it
                unmounts with the trace. Keyed on the focus so a new trace
                re-arms the finished beat. */}
            {traceActive && canvasTrace.progress && (
              <TraceWalkIndicator
                key={traceSeedKey(canvasTrace.tracedUrns)}
                // A combined trace is known before anything lands: say what it is.
                subject={combinedTrace ? tracedLabel ?? undefined : undefined}
                phase={canvasTrace.progress.phase}
                nodes={canvasTrace.progress.nodes}
                flows={canvasTrace.progress.flows}
                requests={canvasTrace.progress.requests}
                pending={canvasTrace.progress.pending}
                error={canvasTrace.progress.error}
                upCount={overlay.view?.counts.up ?? 0}
                downCount={overlay.view?.counts.down ?? 0}
                onCancel={exitCanvasTrace}
                onContinue={canvasTrace.continuePastCheckpoint}
                onRetry={canvasTrace.retryWalk}
              />
            )}

            {/* Connect mode — what a click-to-connect is waiting for, and the way
                out. Never beside the trace capsule: a trace makes the canvas
                read-only. */}
            {canvasWritable && (edgeConnect.state.mode === 'armed' || (edgeConnect.state.mode === 'idle' && edgeConnect.state.tool)) && (
              <ConnectModePill
                phase={edgeConnect.state.mode === 'armed' ? 'armed' : 'tool'}
                sourceLabel={(() => {
                  const id = edgeConnect.state.sourceId
                  if (!id) return null
                  const n = nodes.find((x) => x.id === id || (x.data?.urn as string) === id)
                  return (n?.data?.label as string) || null
                })()}
                sourceCount={edgeConnect.state.sourceIds.length}
                targetCount={edgeConnect.state.targets.length}
                nudge={edgeConnect.state.nudge}
                tool={edgeConnect.state.tool}
                onLinkTargets={() => edgeConnect.commitTargets()}
                onClearTargets={edgeConnect.clearTargets}
                onCancel={edgeConnect.cancel}
                onExitTool={() => edgeConnect.setTool(false)}
                onSearchTarget={() => {
                  // The keyboard path: the same link, its target chosen from a searchable list.
                  const id = edgeConnect.state.sourceId
                  if (!id) return
                  const n = nodes.find((x) => x.id === id || (x.data?.urn as string) === id)
                  edgeConnect.cancel()
                  useCreateLinkStore.getState().open({
                    sourceUrn: (n?.data?.urn as string) || id,
                    anchor: { x: Math.round(window.innerWidth / 2) - 150, y: 140 },
                  })
                }}
              />
            )}
          </>}
        >
        {/* Connections-still-catching-up banner — THE EXPLANATION THAT WAS
            MISSING. When a source's read cache trails its published history,
            main reads fall back to the version log and the connections
            between items largely stop being drawn. Before this, that looked
            exactly like a correct, nearly-empty answer: cards on the board,
            no wires, nothing said. It sits ABOVE the truncation banner and
            suppresses that banner's "narrow the selection" advice, which is
            wrong here — narrowing the selection cannot recover connections
            the source is not serving yet. Plain language only: no
            "projection", "watermark", "commit seq" or "rollup" on the board.
            In normal flow inside [data-canvas-body], like every banner here,
            so the columns are pushed down rather than covered — it reserves
            no floating band and needs no --*-height. */}
        {projectionCatchUp.catchingUp && (
          <div
            data-canvas-interactive
            data-testid="lineage-catching-up"
            role="status"
            className="mx-4 mt-2 px-3 py-2 rounded-md bg-amber-500/10 border border-amber-500/40 text-amber-700 dark:text-amber-400 text-xs flex items-start gap-2"
          >
            <span className="font-medium shrink-0">Connections are still catching up.</span>
            <span>{catchUpMessage(projectionCatchUp.commitsBehind)}</span>
          </div>
        )}
        {/* Summaries banner — ONE, and plain: the lines between collapsed
            items come from summaries the source builds, and without them a
            collapsed item shows no line and nothing says why. Opening an
            item is what the reader can do; building them is the source's
            job, so there is no button. */}
        {summariesGap && (
          <div
            data-canvas-interactive
            data-testid="canvas-summaries-banner"
            role="status"
            className="mx-4 mt-2 px-3 py-2 rounded-md bg-amber-500/10 border border-amber-500/40 text-amber-700 dark:text-amber-400 text-xs flex items-center gap-2"
          >
            {summariesGap === 'missing'
              ? 'Connections between collapsed items haven’t been summarised for this source yet — open an item to see the connections inside it.'
              : 'Some connections between collapsed items could not be summarised — open an item to see them.'}
          </div>
        )}
        {/* Aggregation truncation banner — backend signal that the visible
            edge set was capped. The "computing" and "last computed Xh ago"
            banners were removed: the materialization-triggered flag was
            sticky after first paint and the staleness banner fired even
            for fresh aggregations. Trust the data already on canvas. Only
            for a cap on the answer's size: an answer short for a reason the
            banners above name is not helped by narrowing. */}
        {((aggregationTruncated && !projectionCatchUp.catchingUp && !readPressure && !summariesGap) || edgesTruncated) && (
          <div
            data-canvas-interactive
            className="mx-4 mt-2 px-3 py-2 rounded-md bg-amber-500/10 border border-amber-500/40 text-amber-700 text-xs flex items-center gap-2"
          >
            <span className="font-medium">Showing the largest relationships — narrow the selection to see more.</span>
          </div>
        )}
        {/* Read-pressure banner — the graph store refused part of this read
            at its per-query memory ceiling or time limit, after the read
            narrowed its pages and batches as far as it goes. What it could
            read is on the canvas; the fix is the selection, or the node's
            limits, which a system administrator can adjust in place. */}
        {readPressure && (
          <div
            data-canvas-interactive
            data-testid="canvas-read-pressure-banner"
            className="mx-4 mt-2 px-3 py-2 rounded-md bg-amber-500/10 border border-amber-500/40 text-amber-700 text-xs flex items-center gap-2"
          >
            <span className="font-medium">
              {readPressure === 'query_memory'
                ? 'The graph store refused part of this read at its per-query memory limit'
                : 'The graph store timed out on part of this read'}
              {' — showing what it could read after narrowing.'}
            </span>
            <span>
              {readPressure === 'query_memory'
                ? 'Narrow the selection, or raise the per-query limit on the store.'
                : 'Narrow the selection, or raise the query time cap on the store.'}
            </span>
            {isSystemAdmin && aggregationDegradedDetail?.endpoint && (
              <Link
                to={graphStoreLimitsPath(aggregationDegradedDetail.endpoint)}
                data-testid="canvas-read-pressure-link"
                className="ml-auto px-2 py-0.5 rounded-md border border-amber-500/40 font-semibold hover:bg-amber-500/10 transition-colors whitespace-nowrap"
              >
                Adjust graph store limits
              </Link>
            )}
          </div>
        )}
        {/* Reconnecting banner — the node holding this graph is restarting or
            failing over. Everything on screen is the last good answer and a
            fresh one is already on its way. */}
        {reconnecting && (
          <div
            data-canvas-interactive
            data-testid="canvas-provider-reconnecting-banner"
            className="mx-4 mt-2 px-3 py-2 rounded-md bg-blue-500/10 border border-blue-500/40 text-blue-700 text-xs flex items-center gap-2"
          >
            <span className="font-medium">
              Reconnecting to the graph store — the node holding this graph is restarting.
            </span>
            <span>Showing the last answer; retrying automatically.</span>
          </div>
        )}
        {/* Served from the last-known-good copy. The header already arrives —
            ``X-Cache-Status: stale-fallback`` into useCacheStalenessStore —
            but nothing on the canvas subscribed to it, so a saved graph the
            backend keeps for a DAY was drawn with no indication at all. The
            pill says how long there has been no fresh answer; the copy is
            careful that this is the outage's age, not the drawing's. */}
        {!reconnecting && (
          <StaleDataBanner
            workspaceId={scopeWsId ?? undefined}
            dataSourceId={dataSourceId ?? undefined}
            subject="this canvas"
            className="mx-4 mt-2"
          />
        )}
        {/* Stale-source banner — a source-data change queued/ran a rebuild; the
            canvas keeps serving the previous rollup (stale-while-revalidate)
            and self-clears when the rebuild's epoch flip triggers a refetch. */}
        {aggregationStaleReason === 'source_changed' && (
          <div
            data-canvas-interactive
            className="mx-4 mt-2 px-3 py-2 rounded-md bg-blue-500/10 border border-blue-500/40 text-blue-700 text-xs flex items-center gap-2"
          >
            <span className="font-medium">Source data changed — lineage is being recomputed. Showing the previous rollup.</span>
          </div>
        )}
        {/* Edge-fetch integrity banner — an edge query failed and was
            swallowed to keep nodes rendering; the canvas may be missing
            relationships. That fetch is the RAW one, structural edges
            included, so the banner uses the covering word rather than
            "flows". Retry refetches the edges among what is loaded, and
            the roll-ups still missing only when those are what failed —
            which is only once their own retries have run out. */}
        {(edgeFetchFailures > 0 || aggregationError) && (
          <div
            data-canvas-interactive
            className="mx-4 mt-2 px-3 py-2 rounded-md bg-amber-500/10 border border-amber-500/40 text-amber-700 text-xs flex items-center gap-2"
          >
            <span className="font-medium">Some relationships could not be loaded — the canvas may be incomplete.</span>
            <button
              className="ml-auto px-2 py-0.5 rounded-md border border-amber-500/40 font-semibold hover:bg-amber-500/10 transition-colors"
              onClick={() => {
                if (aggregationError) void retryAggregated()
                if (edgeFetchFailures > 0) void retryEdges()
              }}
            >
              Retry
            </button>
          </div>
        )}
        {/* Warning: missing ontology configuration */}
        {schema && containmentEdgeTypes.length === 0 && edges.length > 0 && (
          <div className="mx-4 mt-2 px-3 py-2 rounded-md bg-amber-50 dark:bg-amber-950/30 border border-amber-200 dark:border-amber-800 text-amber-700 dark:text-amber-400 text-xs flex items-center gap-2">
            <span className="font-medium">No containment types configured.</span>
            <span className="text-amber-600 dark:text-amber-500">Hierarchy is disabled — all nodes appear flat. Configure your ontology to enable parent-child nesting.</span>
          </div>
        )}
        {/* A subset view whose matches can't be listed says why, above its columns. */}
        <SubsetIssueBanner issue={subsetView ? (searchViewsOn ? subsetIssue : 'off')
          // A view that follows another shows that view's layers: none at all means it is gone.
          : followsBase && sortedLayers.length === 0 ? 'base_missing' : null} />
        </CanvasStatusStack>

        {/* Bulk import — uploads a file onto the current draft (server-side), then
             hands off to the Changes tab where the added/updated/deleted entities are
             reviewed and published just like manual edits. */}
        {showImportDialog && graphId && scopeWsId && (
          <ImportDialog
            wsId={scopeWsId}
            graphId={graphId}
            branchId={useBranchStore.getState().currentBranchId ?? undefined}
            viewId={activeView?.id}
            types={importTypes}
            onClose={() => { setShowImportDialog(false); void refreshAfterImport() }}
            onReviewChanges={(draftId) => {
              setShowImportDialog(false)
              reviewImportedChanges(draftId, activeView?.id)
              void refreshAfterImport(false)
            }}
            onImported={(summary) => {
              // The import committed to the draft server-side. DON'T refresh the canvas now — that
              // would re-hydrate behind the open dialog and unmount its preview. Just remember an
              // import happened; refreshAfterImport() runs when the user closes / reviews.
              importedRef.current = true
              importedSummaryRef.current = summary
            }}
          />
        )}
        {/* Export works in view and edit mode alike, with or without version control: a source
             without it (or still being put under it) exports its live graph, a cold copy. */}
        {(showExportDialog || !!exportSelection?.length) && scopeWsId && dataSourceId && !resolveQ.isLoading && (
          <ExportDialog
            wsId={scopeWsId}
            dataSourceId={dataSourceId}
            graphId={resolveQ.data && !resolveQ.data.bootstrap ? resolveQ.data.graphId : null}
            dataSourceName={exportDataSourceName}
            viewId={activeView?.id}
            viewName={activeView?.name}
            branchId={effectiveBranchId ?? undefined}
            // At a past revision, exporting exports the graph as it was then: what is on screen.
            asOfSeq={viewExecCtx?.asOfSeq ?? null}
            selected={exportSelection ?? undefined}
            onClose={() => { setShowExportDialog(false); setExportSelection(null) }}
          />
        )}
        {viewExport && activeView && (
          <ExportViewDialog
            views={[{ id: activeView.id, name: activeView.name }]}
            initialContent={viewExport}
            onClose={() => setViewExport(null)}
          />
        )}
        {savingAsTemplate && activeView && (
          <SaveAsTemplateDialog
            sourceName={activeView.name}
            description={activeView.description}
            layers={sortedLayers}
            onClose={() => setSavingAsTemplate(false)}
          />
        )}
        {/* Start editing — the deliberate branch chooser that replaces the silent draft resume/create. */}
        {showStartEditing && graphId && scopeWsId && (
          <StartEditingDialog
            wsId={scopeWsId}
            graphId={graphId}
            viewId={activeView?.id ?? null}
            dataSourceId={dataSourceId}
            onClose={() => setShowStartEditing(false)}
          />
        )}
        {/* Save Confirmation Modal — opens when the user clicks Save Blueprint
             or the pending-changes badge. Single source of truth for reviewing
             and confirming a batch of staged edits before they hit the backend. */}
        {/* Steps through changed entities on the canvas, when something starts it. */}
        <ChangeNavigator reveal={revealOnCanvas} />
        <StagedChangesPanel describe={describeStagedChange} reach={dataReach}
          wsId={scopeWsId} graphId={graphId} dataSourceId={dataSourceId} viewId={activeView?.id ?? null}
          onReveal={(id) => {
            useCanvasStore.getState().openNodeDrawer(id)
            void revealOnCanvas(id)
          }}
          // True once the changes are written: the panel then closes (Save to draft) or goes on to
          // Publish. Every other way out leaves it open.
          onConfirm={saveToDraft} />

        {/* The bottom-right dock — Data loads above Connections, one stack. Docked
            in the reserved band, never over rows: it publishes its collapsed
            (headers) height as --edge-legend-height and the columns area pads
            for it; opening a panel grows upward as a transient overlay. The
            column is bottom-anchored, so the two panels can never cover each
            other however either one opens. Right-rail panels are flex
            siblings, so the canvas itself shrinks when one opens.
            Lifts above TraceBottomDock via --trace-dock-height.
            Both bodies open (40vh + 45vh + ~244px of chrome) is TALLER than
            the canvas body, which is `overflow-hidden` — so the column caps
            itself and scrolls. Uncapped, the overflow is clipped off the top
            and takes the Data loads header with it: the one control that closes
            Data loads, unreachable. The cap excludes the bottom offset, or a
            raised dock overflows the top by exactly the trace dock's height. */}
        {/* What the canvas is holding, and what the actions will do with it.
            Hidden during a trace: the trace dock is then the thing being read,
            and the selection has already been spent on it (but for Export…,
            below). */}
        {!traceActive && bulkLinkSurface !== 'panel' && (
          <SelectionBar
            nodeIds={bulkSelection}
            labelFor={(id) => displayMap.get(id)?.name || id}
            onRemove={(id) => selectNode(id, true)}
            onClear={clearSelection}
            onTrace={traceEnabled ? () => startCanvasTrace(bulkSelection) : undefined}
            onOpenLens={traceEnabled ? () => openLensForSelection(bulkSelection) : undefined}
            onLink={canvasWritable ? () => useBulkLinkStore.getState().openPanel() : undefined}
            onNarrow={narrowEnabled ? () => openNarrow(narrowDraftFor(bulkSelection)) : undefined}
            lineage={selectionLineage}
            onOpenDetails={offerDetails ? () => useCanvasStore.getState().openNodeDrawer(bulkSelection[0]) : undefined}
            onOpenShared={bulkSelection.length > 1 ? openShared : undefined}
            sharedEditable={canvasWritable && !traceActive}
            // The question carries the selection (the canvas bridge's context); an empty context
            // brings the page back into it if the reader had set it aside.
            onAsk={assistantEnabled ? () => useAssistantStore.getState().openAssistant({ persona: 'data', context: {} }) : undefined}
            onExport={exportWithChildren ? () => exportWithChildren(bulkSelection) : undefined}
            expand={selectionExpand}
          />
        )}
        {/* During a trace the selection is something to trace FROM: start again from it, or add
            it to the trace on screen — and read it (Details) or export it, which only read, so the
            trace's write lock doesn't apply. Only once the reader selects something other than
            what is traced: the selection a trace starts from is the trace's own, and the dock
            already reads it, its focus chip opening the details — a bar repeating that would
            only take height from the columns. The same actions lead a trace card's context menu. */}
        {traceActive && bulkSelection.length > 0 && !selectionIsTraced(bulkSelection) && (
          <SelectionBar
            nodeIds={bulkSelection}
            labelFor={(id) => displayMap.get(id)?.name
              || (traceNodeIndex?.get(id)?.data as { label?: string } | undefined)?.label || id}
            onRemove={(id) => selectNode(id, true)}
            onClear={clearSelection}
            onTraceFrom={() => startCanvasTrace(bulkSelection)}
            onAddToTrace={selectionTraceAddition && selectionTraceAddition.urns.length > 0
              ? () => addTraceSeeds(selectionTraceAddition.urns)
              : undefined}
            addToTraceBlocked={selectionTraceAddition?.blocked}
            onOpenDetails={offerDetails ? () => useCanvasStore.getState().openNodeDrawer(bulkSelection[0]) : undefined}
            onExport={exportWithChildren ? () => exportWithChildren(bulkSelection) : undefined}
            expand={selectionExpand}
            hint={<><Kbd shortcut="shift" /> double-click a card to trace from it</>}
            offerForOne
          />
        )}
        {/* Link the selection to other entities in one go — a draft being
            edited only, like every other write. Closes itself when the
            selection or the canvas stops allowing it. */}
        {bulkLinkSurface === 'panel' && canvasWritable && bulkSelectionCount > 1 && (
          <BulkLinkPanel
            selection={bulkSelection}
            labelFor={(id) => displayMap.get(id)?.name || id}
            onCreate={stageBulkLinks}
            onClose={() => useBulkLinkStore.getState().close()}
          />
        )}
        {bulkLinkSurface === 'card' && canvasWritable && bulkSelectionCount > 1 && (
          <BulkLinkCard
            selection={bulkSelection}
            labelFor={(id) => displayMap.get(id)?.name || id}
            onCreate={stageBulkLinks}
            onClose={() => useBulkLinkStore.getState().close()}
          />
        )}
        <BulkLinkMarks
          picked={bulkLinkSurface ? bulkLinkPicked : []}
          pickedRole={bulkLinkDirection === 'selection-feeds' ? 'Target' : 'Source'}
          hover={dragHoverId && dragHint ? { id: dragHoverId, level: dragHint.level } : null}
        />

        <div
          ref={edgeLegendRef}
          // z-40, the floating-chrome tier (trace dock, lens pills): the
          // columns area is `relative z-30` and later in the DOM, so at
          // z-30 the opened panel body painted UNDER the rows it overlaps.
          // w-80 = 320px, a NotificationCard's exact width. Data loads is the
          // record of the very messages that just flew past in this corner, so
          // the two surfaces line up as one column — and at 256px a message
          // that fit on one line as a notification wrapped onto two here.
          className="absolute z-40 w-80 pointer-events-auto flex flex-col gap-1.5 overflow-y-auto overscroll-contain transition-all duration-300 ease-out"
          style={{
            bottom: 'calc(0.5rem + var(--trace-dock-height, 0px))',
            right: '1rem',
            maxHeight: 'calc(100% - 1rem - var(--trace-dock-height, 0px))',
          }}
        >
          {/* The tab's memory — shows itself once it is heavy, or always
              when the reader asks (Display options). */}
          <MemoryGauge />
          {/* Minimized: one slim strip instead of two headers, so the
              columns get their width and height back. Both counts stay
              readable — minimizing must not hide what the panels were
              telling you, only how much room they take to tell it. */}
          {canvasDockMinimized ? (
            <button
              type="button"
              // The whole dock's footprint while minimized: the band reserves it.
              data-dock-header
              onClick={() => setCanvasDockMinimized(false)}
              className="self-end flex items-center gap-2 px-2.5 py-1.5 rounded-xl bg-canvas-elevated border border-glass-border shadow-lg text-[11.5px] text-ink-muted hover:text-ink transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent-lineage/40"
              title="Show Data loads and Flows"
            >
              <History className="w-3.5 h-3.5 text-accent-lineage" />
              <span>Data loads</span>
              <span className="w-px h-3 bg-glass-border" />
              <Workflow className="w-3.5 h-3.5 text-accent-lineage" />
              <span className="tabular-nums">{connectionModel.relationships.toLocaleString()}</span>
              <ChevronUp className="w-3.5 h-3.5" />
            </button>
          ) : (
          <>
          <button
            type="button"
            onClick={() => setCanvasDockMinimized(true)}
            className="self-end -mb-0.5 flex items-center gap-1 px-2 py-1 rounded-lg bg-canvas-elevated border border-glass-border shadow text-[11px] text-ink-muted hover:text-ink transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent-lineage/40"
            title="Minimize Data loads and Flows"
          >
            <ChevronDown className="w-3.5 h-3.5" />
            Minimize
          </button>
          <DataLoadsPanel dataSourceId={dataSourceId} />
          <ConnectionsPanel
            key={connectionsViewId}
            model={connectionModel}
            hiddenTypes={overlay.active ? traceHiddenTypes : connectionVisibility.hiddenTypes}
            resolveType={resolveConnectionType}
            lineageOn={showLineageFlow}
            traceMode={overlay.active}
            onToggleType={toggleConnectionType}
            onSoloType={soloConnectionType}
            onShowAll={showAllConnectionTypes}
            onHighlight={setConnectionHighlight}
          />
          </>
          )}
        </div>

        {/* Status chips — loaded-but-hidden data (unresolved edges,
            unassigned entities, truncated aggregated detail). The canvas
            never hides lineage silently. */}
        <CanvasStatusChips
          rootsLoaded={rootsLoaded}
          rootsHaveMore={rootsHaveMore}
          onLoadMoreRoots={loadMoreRootsGuarded}
          // During a trace the external-scope chip speaks browse-view
          // language that contradicts the trace picture (and its counts
          // live in the trace dock) — suppressed until exit.
          // Withheld for a multi-selection: it is computed for ONE entity
          // (the first), and a chip that says "Selected:" while several are
          // held would be reporting one entity's lineage as the group's.
          selectedExternal={traceActive || selectedNodeIds.length > 1 ? null : selectedExternalLineage}
          onPreviewExternal={externalLineagePreview ? () => { void handlePreviewExternal() } : undefined}
          // The chip counts BROWSE connections the canvas could not place. A
          // drawing trace has none to report (see the projection call site);
          // during the walk the browse picture — and its count — still stand.
          unresolvedEdgeCount={!overlay.active && showMissingConnectionIndicators ? unresolvedEdgeCount : 0}
          unassignedEntities={unassignedEntities}
          notFoundPlacements={notFoundPlacements}
          // A repair is a layout change: offered in a draft, and outside one the way into a draft.
          onCleanUpNotFound={layerEditsAllowed && !subsetFollows ? cleanUpNotFound : undefined}
          onOpenDraft={openDraftOffer}
          goneColumns={goneColumns}
          onShowColumn={showColumn}
          unplacedRoots={unplacedRoots}
          keepComplete={keepComplete}
          onOpenEntity={openNodeDrawer}
          aggDetailShown={aggDetailStatus.shown}
          aggDetailTotal={aggDetailStatus.total}
          onLoadMoreDetail={handleLoadMoreAggDetail}
          viewScope={activeEntityScope}
          canEdit={canEditGraph}
          focusShown={edgePresentation.focusShown}
          focusTotal={edgePresentation.focusTotal}
          searchShown={edgePresentation.searchShown}
          searchTotal={edgePresentation.searchTotal}
          onOpenFocusLens={() => {
            const target = selectedNodeId ?? document.documentElement.dataset.hoveredNode ?? drawerNodeId
            if (target) openLens(target)
          }}
        />

        {/* The bottom-centre slot: the frame pill, and the framed chrome it
            morphs into. It floats over the columns' foot, so it reserves its
            band as the chrome under it does, and a column's last rows — and
            its "↓ N more" — stay clear of it. */}
        <div
          ref={frameSlotRef}
          className="absolute left-1/2 -translate-x-1/2 z-40 flex flex-col items-center gap-2 pointer-events-none"
          style={{ bottom: FRAME_SLOT_BOTTOM }}
        >
        {/* What the assistant lit, and the way to put it out. */}
        <AnimatePresence>
          {assistantHighlight && (
            <motion.div
              key="assistant-highlight"
              initial={{ opacity: 0, y: 8 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: 8 }}
              transition={{ duration: 0.18 }}
              role="status"
              className="flex items-center gap-2 px-3 py-1.5 rounded-full backdrop-blur-md border border-accent-lineage/30 shadow-lg bg-canvas-elevated/90 text-[11px] text-ink-muted pointer-events-auto"
              data-canvas-interactive
            >
              <Sparkles className="w-3 h-3 text-accent-lineage" aria-hidden />
              <span>
                Highlighted by the assistant
                {assistantHighlight.label ? <>: <span className="font-medium text-ink">{assistantHighlight.label}</span></> : null}
                {' · '}<span className="tabular-nums">{assistantHighlight.ids.size}</span>
              </span>
              <button
                type="button"
                className="px-2 py-0.5 rounded-full font-semibold text-accent-lineage hover:bg-accent-lineage/10 transition-colors"
                onClick={() => setAssistantHighlight(null)}
              >
                Clear
              </button>
            </motion.div>
          )}
        </AnimatePresence>
        {/* Frame pill — selection has off-screen neighbors; offer to frame
            them (never auto-scroll) or open the lens. */}
        <AnimatePresence>
          {framePill && (
            <motion.div
              key={`frame-pill-${framePill.nodeId}`}
              initial={{ opacity: 0, y: 8 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: 8 }}
              transition={{ duration: 0.18 }}
              className="flex items-center gap-2 px-3 py-1.5 rounded-full backdrop-blur-md border border-white/10 shadow-lg bg-canvas-elevated/90 text-[11px] text-ink-muted pointer-events-auto"
              data-canvas-interactive
            >
              <span className="tabular-nums font-medium text-ink">{framePill.offCount}</span>
              {/* neighborIds is a Set of NODE IDS: this counts entities,
                  which is neither a flow nor a line. */}
              <span>entit{framePill.offCount === 1 ? 'y' : 'ies'} off-screen</span>
              <button
                type="button"
                className="px-2 py-0.5 rounded-full font-semibold text-accent-lineage hover:bg-accent-lineage/10 transition-colors"
                onClick={() => {
                  setFramedContext({ nodeId: framePill.nodeId, count: framePill.neighborIds.length })
                  void locateManyOnCanvas(framePill.neighborIds)
                  setFramePill(null)
                }}
              >
                Frame
              </button>
              <button
                type="button"
                className="px-2 py-0.5 rounded-full font-semibold text-accent-lineage hover:bg-accent-lineage/10 transition-colors"
                onClick={() => { openLens(framePill.nodeId); setFramePill(null) }}
              >
                Open lens
              </button>
            </motion.div>
          )}
        </AnimatePresence>

        {/* Framed-mode chrome — persistent while the framed selection is
            active. Names the state, provides the explicit exit the offer
            pill (above) morphs into, and teaches the Esc shortcut. Same
            bottom-center slot as the offer for spatial continuity. */}
        <AnimatePresence>
          {framedShown && framedContext && (
            <motion.div
              key="framed-chrome"
              initial={{ opacity: 0, y: 8, scale: 0.98 }}
              animate={{ opacity: 1, y: 0, scale: 1 }}
              exit={{ opacity: 0, y: 8, scale: 0.98 }}
              transition={{ duration: 0.18 }}
              className="flex items-center gap-2.5 pl-3 pr-1.5 py-1.5 rounded-full backdrop-blur-md border border-accent-lineage/25 shadow-lg shadow-accent-lineage/10 bg-canvas-elevated/95 text-[11px] text-ink-muted pointer-events-auto"
              data-canvas-interactive
            >
              <Crosshair className="w-3.5 h-3.5 flex-shrink-0 text-accent-lineage" />
              <span className="min-w-0 max-w-[280px] truncate">
                Framing{' '}
                <span className="font-semibold text-ink">
                  {nodeMap.get(framedContext.nodeId)?.data.label ?? framedContext.nodeId}
                </span>
                {' '}· <span className="tabular-nums">{framedContext.count}</span>{' '}
                entit{framedContext.count === 1 ? 'y' : 'ies'}
              </span>
              <kbd className="flex-shrink-0 px-1.5 py-0.5 rounded-md border border-white/10 bg-white/[0.04] text-[9.5px] font-semibold uppercase tracking-wide text-ink-muted/70">
                Esc
              </kbd>
              <button
                type="button"
                onClick={exitFrame}
                className="flex-shrink-0 flex items-center gap-1 px-2.5 py-1 rounded-full font-semibold bg-accent-lineage/15 text-accent-lineage hover:bg-accent-lineage/25 active:scale-95 transition-all"
              >
                <X className="w-3 h-3" />
                Exit frame
              </button>
            </motion.div>
          )}
        </AnimatePresence>
        </div>

        {/* Layer Strip — docked horizontal navigator: you-are-here chips
            per layer, click-to-jump, add-layer (draft) and Fit. Frame-
            anchored (never in scroll content). */}
        {/* Hidden while tracing: the trace dock owns the bottom, and
            layer navigation is what the trace filter already did. */}
        {!traceActive && (
          <LayerStrip
            layers={stripLayers}
            scrollRef={horizontalScrollRef}
            // "+" routes to the existing AddLayerColumn at the canvas end —
            // one deliberate creation flow (name input there), not a
            // second create path.
            onAddLayer={layoutDraft ? () => {
              const el = horizontalScrollRef.current
              el?.scrollTo({ left: el.scrollWidth, behavior: 'smooth' })
            } : undefined}
            onFit={handleFitToWidth}
            onLayerContextMenu={openLayerMenu}
            fold={layerFold.active ? {
              openIds: layerFold.openIds,
              focusLayer: layerFold.focusLayer,
              step: layerFold.step,
              canStep: layerFold.canStep,
            } : undefined}
            foldToggle={layerFoldOffered && layerFold.overflows ? {
              enabled: foldLayersEnabled,
              onToggle: () => setFoldLayersEnabled(!foldLayersEnabled),
            } : undefined}
            // Adaptive drawing a subset: what is drawn, the most-connected
            // entities, and the way to all of them — in the canvas's own bar.
            trailing={edgePresentation.ambientTotal > edgePresentation.ambientShown && edgePresentation.ambientShown > 0 ? (
              <LineageGuide
                shown={edgePresentation.ambientShown}
                total={edgePresentation.ambientTotal}
                hubs={lineageHubs}
                onFocusHub={focusHub}
                onShowAll={() => setLineageRenderMode('raw')}
              />
            ) : undefined}
          />
        )}

        {/* Lineage Lens — ego-graph overlay (portal to body). */}
        <LineageLens
          history={lensHistory}
          walk={lensWalkEntry}
          walkApi={lensWalkApi}
          walkSeed={lensWalkSeed}
          childrenAll={lensChildren.allResults}
          childrenAllStatus={lensChildren.allStatus}
          onLoadChildrenOf={loadLensChildrenOf}
          onLoadAllChildren={loadLensAllChildren}
          externalPreview={externalPreview && lensFocalOf(lensHistory) === externalPreview.nodeId ? externalPreview : null}
          onRecenter={lensRecenter}
          onBack={lensBack}
          onForward={lensForward}
          onJumpTo={lensJumpTo}
          onShowPathOnCanvas={(ids) => {
            // Presenting a walk IS a frame action — same chrome, same exit.
            const focal = ids[ids.length - 1]
            if (focal) {
              const { selectedNodeIds, selectNode } = useCanvasStore.getState()
              if (!(selectedNodeIds.length === 1 && selectedNodeIds[0] === focal)) selectNode(focal)
              setFramedContext({ nodeId: focal, count: ids.length - 1 })
            }
            void locateManyOnCanvas(ids)
          }}
          onClose={lensClose}
          onRevealOnCanvas={revealOnCanvas}
          onOpenDetails={openNodeDrawer}
          onLocateAll={(ids) => {
            // "Reveal all on canvas" IS a frame action — land the user in
            // the same framed-mode chrome as the Frame pill so the state
            // is named and has an explicit exit. Select the focal node so
            // the canvas focus matches what the lens was showing (guarded:
            // selectNode toggles OFF when re-selecting the current
            // selection).
            const focal = lensFocalOf(lensHistory)
            if (focal) {
              const { selectedNodeIds, selectNode } = useCanvasStore.getState()
              if (!(selectedNodeIds.length === 1 && selectedNodeIds[0] === focal)) selectNode(focal)
              setFramedContext({ nodeId: focal, count: ids.length })
            }
            void locateManyOnCanvas(ids)
          }}
          fullWalkEnabled={lensFullWalk}
          walkProgress={lensFocal ? lensWalk.walkProgressFor(lensFocal) : null}
          labelHintFor={lensLabelHintFor}
          onFullWalkToggle={setLensFullWalk}
          onWalkContinue={() => { if (lensFocal) lensWalk.continuePastCheckpoint(lensFocal) }}
          onWalkRetry={() => { if (lensFocal) lensWalk.retryWalk(lensFocal) }}
        />

        {/* Blank (hand-built) model guidance — the full-canvas hero on a truly
            empty model, and the first-steps companion while building. Both are
            scoped to kind === 'blank' so every other view is untouched.
            Gated on hydrationStatus === 'ready': the "Start building" hero shows
            ONLY after a load actually SUCCEEDED and returned zero nodes — never
            while loading, warming, or unavailable (those show the overlay), so a
            failed/slow load can't masquerade as an empty model. */}
        {isBlankModel && hydrationStatus === 'ready' && nodes.length === 0 && (
          <BlankCanvasEmptyState
            modelName={activeView?.name ?? null}
            isDraft={isDraft}
            canManage={canManage}
            onAddEntity={() => openCreation(sortedLayers[0]?.id ?? null)}
            onStartBuilding={() => { void ensureDraftOpen() }}
          />
        )}
        {isBlankModel && isDraft && graphId && (
          <FirstStepsChecklist graphId={graphId} mainHeadSeq={mainHeadSeq} />
        )}


        {/* Layer Columns. The wrapper exists so the edge fades can be
            anchored to the SCROLLER's box rather than to canvas-body,
            whose in-flow banners would otherwise offset them. */}
        <div className="relative flex-1 min-h-0 flex flex-col">
        <div
          ref={horizontalScrollRef}
          // `custom-scrollbar`: an author-styled scrollbar is a CLASSIC one
          // in both Chromium and WebKit — always drawn, and claiming its own
          // strip of layout rather than floating over the last row. The macOS
          // overlay bar it replaces fades out entirely when idle, which left
          // the sideways run of the canvas with no affordance at all. The
          // strip it claims (11px in Chromium, which honours
          // `scrollbar-width: thin` over the rule's 6px) comes out of
          // clientHeight, so a percentage-height child inside already stops
          // above it and the columns still end at the visible edge.
          className="flex-1 min-h-0 overflow-auto relative scroll-smooth custom-scrollbar"
          // Row cards read this for their surface (`.nx-row-card`, globals.css).
          data-frosted-cards={frostedCards || undefined}
          onClick={handleBackgroundClick}
          // Reserve the bottom band the floating chrome occupies (trace
          // dock, layer strip, edge legend, selection bar) so a column's last
          // row can always scroll clear of it — and be clicked. The variables
          // are published by the chrome itself and are 0 when it is not
          // rendered. The selection bar floats ABOVE the layer strip, and the
          // frame slot above both, so the three stack; the legend sits beside
          // them, on the dock.
          style={{ paddingBottom: 'calc(var(--trace-dock-height, 0px) + max(var(--edge-legend-height, 0px), var(--layer-strip-height, 0px) + var(--selection-bar-height, 0px) + var(--frame-slot-height, 0px)))' }}
        >
          {/* Lineage Flow Overlay - Render BEFORE columns to be behind them
              (z-index managed in component to 0, cols should be higher).
              Flow is the master switch — Trace mode respects it so the user
              can dial back ambient edge noise while keeping trace highlights
              on the nodes and trace panels open. */}
          {showLineageFlow && (
            <LineageFlowOverlay
              nodes={renderFlat}
              edges={effectiveLineageEdges}
              expandedNodes={expandedForRender}
              onEdgeClick={handleEdgeClick}
              openLineId={openLine?.id ?? null}
              triggerRedrawRef={triggerEdgeRedrawRef}
              isTracing={overlay.active}
              traceResult={overlay.active ? nativeTraceResult : trace.result}
              highlightedEdges={overlayHighlightEdges}
              isHighlightActive={connectionHighlight !== null || isHighlightActive || searchLit}
              countLabels={searchCountLabels}
              ruleLooks={ruleLooks}
              resolveEdgeColor={resolveEdgeColor}
              resolveEdgeStrokeStyle={resolveEdgeStrokeStyle}
              onEdgeDoubleClick={handleEdgeDoubleClick}
              showDirection={showEdgeDirection}
              portSides={lineagePortSides}
              motion={lineageMotion}
              expandingEdgeIds={expandingEdgeIds}
              geometryRegistry={columnGeometryRegistry}
              onRevealNode={scrollHitIntoView}
              flowRibbons={flowRibbons}
              // With nothing selected, the open line stands in for the selection on the rail: an
              // end scrolled away docks it, so it stays drawn — and only it docks.
              focusNodeId={selectedNodeId ?? lineEnds?.from ?? null}
              railLineId={selectedNodeId ? null : openLine?.id ?? null}
              childMap={childMap}
              // On Hover / Adaptive draw a hovered entity's lines from here.
              // On Click draws nothing for a hover: only the selection's
              // lines, which the focus path above already holds.
              hoverPool={isStubsMode && !overlay.active && lineageRenderMode !== 'click' ? visibleLineageEdges : undefined}
              hoverBudget={autoStubThreshold}
              // A trace bypasses the density, this included.
              hoverLines={overlay.active || lineageRenderMode !== 'click'}
              // A stub is a missing-link alert: lineage that leaves the view.
              // It follows the alerts switch, as the chip and the cue do.
              offCanvasLineage={overlay.active || !showMissingConnectionIndicators ? undefined : offCanvasByNode}
              // Opening the Lens writes nothing to the canvas, so the click is
              // safe to offer throughout.
              onOpenOffCanvas={openOffCanvasInLens}
              layerNames={layerNameById}
            />
          )}

          {/* What a lineage port means, on hover — one tip for every port. */}
          <PortHoverTip scrollerRef={horizontalScrollRef} />

          {/* In-progress edge while dragging a connection (shares the overlay
              coordinate space — absolute sibling inside the scroll container). */}
          <ConnectionDragLayer
            sourceIds={edgeConnect.state.mode === 'dragging' || edgeConnect.state.mode === 'armed' ? edgeConnect.state.sourceIds : EMPTY_IDS}
            pointer={edgeConnect.state.pointer}
            hint={dragHint}
            live={edgeConnect.state.mode === 'armed'
              ? 'armed'
              : edgeConnect.state.mode === 'idle' && edgeConnect.state.tool ? 'tool' : null}
            hintFor={connectHintFor}
            targetIds={edgeConnect.state.targets}
          />

          {/* Ghost-edge overlay — dashed pulsing connectors between ghost
              cards in adjacent layers during initial hydration. Anchored
              to the actual ghost-card DOM rects (via [data-canvas-ghost]),
              so the lines land in the same vertical band where real edges
              will appear once hydration completes. Unmounts the moment any
              real node arrives (isHydratingInitial flips false). */}
          <AnimatePresence>
            {isHydratingInitial && (
              <motion.div
                key="ghost-lineage-overlay"
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                exit={{ opacity: 0 }}
                transition={{ duration: 0.25 }}
                className="absolute inset-0 pointer-events-none"
                style={{ zIndex: 1 }}
              >
                <GhostLineageOverlay layers={sortedLayers} containerRef={horizontalScrollRef} />
              </motion.div>
            )}
          </AnimatePresence>


          {/*
            z-canvas (30) + pointer-events-none on the columns wrapper:
            - z-canvas puts the columns ABOVE the hit-test layer (z-20 in
              LineageFlowOverlay), so node cards win pointer events when the
              cursor is over them — even when an edge stroke passes
              geometrically over the same pixel.
            - pointer-events-none on the wrapper itself means the wrapper
              doesn't capture clicks in the inter-column gaps; events fall
              through to the hit layer below for edge interaction. The child
              LayerColumn / FlatTreeItem elements default to pointer-events:
              auto and continue to receive their own hover/click events.
          */}
          {/* Left/right gutters inside the scroll content so edges that bow
              into the leftmost column or leave the rightmost column aren't
              clipped by the overflow-auto scroll container. The width is
              derived from LineageFlowOverlay's same-column lane math
              (EXTREMITY_EDGE_GUTTER_PX) so the two stay in sync. The overlay
              SVG spans the full viewport, so insetting the columns keeps
              those curves within the visible box at the scroll extremes. */}
          {/* Two neighbouring spines (folded layers) sit SPINE_GAP_PX apart,
              not a column gap: no line runs between them, so the room a
              line needs to curve would only push layers off screen. */}
          <div
            className="flex h-full min-h-0 relative z-canvas gap-12 pointer-events-none [&>[data-folded]+[data-folded]]:-ml-[42px]"
            style={{
              paddingLeft: EXTREMITY_EDGE_GUTTER_PX,
              paddingRight: EXTREMITY_EDGE_GUTTER_PX,
              // Canvas zoom — CSS `zoom` (NOT transform: scale). zoom is a
              // LAYOUT-affecting scale, so the wrapper lays out at exactly
              // 100% of the scroll container and the scrollable area always
              // equals the visible content. A transform here left a
              // layout-sized ghost scroll region (transforms never affect
              // layout), letting users scroll far past the canvas into
              // emptiness — and wheel scrolls chained into that ghost area
              // instead of the columns' internal lists.
              //
              // How to size it depends on the browser (lib/cssZoom.ts):
              // legacy zoom scales percentages too, so the size is undone by
              // the zoom (100/zoom%); standardised zoom — Chromium since 128,
              // Firefox — scales only absolute lengths, and undoing it there
              // left the columns at 1/zoom of the canvas's height over dead
              // space (62.5% at 160%).
              //
              // The height is the container's CONTENT box, undone by the
              // zoom the same way the width is. A percentage already
              // resolves against that box, which excludes BOTH the
              // reserved padding band below and the classic scrollbar's
              // strip — measured in Chromium: scroller offsetHeight 583,
              // clientHeight 572, padding-bottom 86, and a 100%-tall
              // child paints 486 with its bottom exactly on the band.
              // Subtracting the scrollbar as well (this once did) left
              // every column, its bottom periphery scrim and its
              // end-of-list sentinel 11px short of the visible edge.
              zoom: canvasZoom !== 1 ? canvasZoom : undefined,
              width: canvasZoom !== 1 && zoomScalesPercentages() ? `${100 / canvasZoom}%` : undefined,
              height: zoomScalesPercentages() ? `calc(100% / ${canvasZoom})` : '100%',
            }}
          >
            {shownLayers.map((layer) => (
              <LayerColumn
                key={layer.id}
                layer={layer}
                nodes={renderByLayer.get(layer.id) ?? EMPTY_LAYER_NODES}
                anchorMore={anchorMoreByLayer.get(layer.id)}
                anchorIssue={anchorIssueByLayer.get(layer.id)}
                handPlaced={handPlacedByLayer.get(layer.id)}
                mapOffer={mapOffers.get(layer.id)}
                onMapLayer={setMapDialogFor}
                onUnmapLayer={unmapColumn}
                schema={schema}
                // An empty column means something different in each: in a Context View the
                // entities exist and just aren't assigned here; in a blank model nothing has
                // been created at all. The column says whichever is true.
                isBlankModel={isBlankModel}
                selectedNodeId={selectedNodeId}
                expandedNodes={expandedForRender}
                searchResults={advancedMatchUrns}
                onSelect={bulkLinkPickingOnCanvas ? handleRowSelect : selectNode}
                onSelectRange={setSelection}
                onSelectAllInLayer={selectAllInLayer}
                selectedNodeIds={selectedNodeIdSet}
                onToggle={toggleNode}
                onExpandBelow={expandOffered ? expandRowBelow : undefined}
                onCollapseInside={expandOffered ? collapseRowInside : undefined}
                onContextMenu={handleContextMenu}
                onDoubleClick={handleDoubleClick}
                // Create affordances render only in draft (edit) mode —
                // Published shows zero mutation entry points for anyone.
                onAddChild={canvasWritable && !serverPlaced ? handleAddChildEntity : undefined}
                onAddToLayer={canEditGraph && !serverPlaced ? openBuilderForLayer : undefined}
                addInsideName={addInsideNameByLayer.get(layer.id)}
                onBuildToLayer={canEditGraph && !serverPlaced ? openBuildForLayer : undefined}
                onBeginConnect={canvasWritable ? edgeConnect.beginDrag : undefined}
                onLayerContextMenu={handleLayerContextMenuOpen}
                traceFocusId={traceActive && canvasTrace.tracedUrn
                  ? (urnToIdMap.get(canvasTrace.tracedUrn) ?? canvasTrace.tracedUrn)
                  : trace.focusId}
                traceFocusIds={traceFocusIdSet}
                traceNodes={trace.visibleTraceNodes}
                traceContextSet={traceContextSet}
                isTracing={overlay.active}
                highlightedNodes={mergedHighlightNodes}
                isHighlightActive={isHighlightActive}
                onAnimationComplete={handleAnimationComplete}
                onLoadMore={loadMoreChildren}
                // The row box's inline hit rows are pointers into the
                // result set, so a click has to walk the ancestors open —
                // the same reveal the results panel uses.
                onRevealSearchHit={revealSearchHit}
                loadingNodes={loadingNodes}
                failedNodes={failedNodes}
                exhaustedParents={exhaustedParents}
                loadedChildren={childMap}
                placedApart={placedApart}
                placedOut={placedOut}
                onRevealPlacement={revealPlacementParent}
                onReturnPlacement={returnToParent}
                onCreateGroup={layoutDraft && !traceActive && !serverPlaced ? createGroup : undefined}
                onRenameGroup={layoutDraft && !traceActive && !serverPlaced ? renameGroupInLayer : undefined}
                onDeleteGroup={layoutDraft && !traceActive && !serverPlaced ? deleteGroupInLayer : undefined}
                onPlaceInGroup={layoutDraft && !traceActive && !serverPlaced ? placeInGroup : undefined}
                onMoveGroup={layoutDraft && !traceActive && !serverPlaced ? moveGroupInLayer : undefined}
                groupDestinations={groupDestinations}
                onMoveGroupContents={layoutDraft && !traceActive && !serverPlaced ? moveGroupContentsInLayer : undefined}
                onUngroup={layoutDraft && !traceActive && !serverPlaced ? ungroupInLayer : undefined}
                feedMore={feedMoreByLayer.get(layer.id)}
                onFeedMore={onFeedMore}
                subsetFeed={subsetFeedByLayer.get(layer.id)}
                emptyText={subsetView ? 'No matches' : undefined}
                onSearchInLayer={subsetView ? searchInLayer : undefined}
                onScroll={handleLayerScroll}
                // A subset of a search's matches is placed by the search alone; in a view that
                // follows another, people may put a member in another of its layers — on the
                // published view: a draft's layout of one keeps no placements yet.
                onAssignToLayer={subsetView || (followsBase && isDraft) || !layoutWritable ? undefined : handleAssignToLayer}
                // Draft-only layer management (create lives in AddLayerColumn; these are per-column).
                // A subset that follows its base takes its layers from there.
                onRenameLayer={layoutDraft && !subsetFollows ? renameLayer : undefined}
                onDeleteLayer={layoutDraft && !subsetFollows ? setDeleteColumnFor : undefined}
                onDeleteWithUndo={layoutDraft && !subsetFollows ? setDeleteColumnFor : undefined}
                onReorderLayer={layoutDraft && !subsetFollows ? reorderLayer : undefined}
                // The layer menu (right-click the header), and inserting a layer right here.
                onHeaderContextMenu={openLayerMenu}
                layerMenuOpen={interactions.state.contextMenu.isOpen && menuLayerId === layer.id}
                onInsertLayerBefore={layerEditsAllowed && !subsetFollows ? insertLayerBefore : undefined}
                renameNonce={renameRequest?.layerId === layer.id ? renameRequest.nonce : 0}
                newGroupNonce={newGroupRequest?.layerId === layer.id ? newGroupRequest.nonce : 0}
                isNew={newLayerId === layer.id}
                // Node sorting — the menu is available to everyone (viewers get a
                // device-local override); persisted actions are draft-gated
                // inside; the whole surface sits behind the nodeSortingEnabled
                // kill switch (persisted orders still RENDER when it's off).
                sortMode={sortOverrides.get(layer.id) ?? layer.nodeSortMode ?? viewDefaultSortMode}
                sortIsOverride={sortOverrides.has(layer.id) || layer.nodeSortMode != null}
                viewDefaultSortMode={viewDefaultSortMode}
                canPersistSort={layoutDraft}
                onSetSortMode={nodeSortingEnabled ? handleSetLayerSortMode : undefined}
                onApplySortToView={nodeSortingEnabled ? handleApplySortToView : undefined}
                onResetCustomOrder={nodeSortingEnabled && layer.nodeSortMode === 'custom' ? handleResetCustomOrder : undefined}
                // Reorder bands are live in ANY draft column — a manual drag
                // auto-adopts custom order, so the user never has to switch
                // sort mode first. Off during trace (the tree is filtered there,
                // so neighbor keys wouldn't match what's shown).
                reorderEnabled={nodeSortingEnabled && layoutDraft && !traceActive && !serverPlaced}
                onReorderDrop={handleReorderNode}
                reorderAccepts={reorderAccepts}
                onReorderNudge={nudgeReorder}
                // A move is a data change: the same gates as the menus that change the data.
                moveEnabled={canvasWritable && !serverPlaced}
                isHydratingInitial={isHydratingInitial}
                revealTarget={revealTarget}
                geometryRegistry={columnGeometryRegistry}
                overscan={effectiveOverscan}
                lineageCounts={nodeStubCounts}
                externalCue={showExternalCue ? offCanvasByNode : undefined}
                lineageTotals={lineagePortTotals}
                lineageUnknown={lineagePortUnknown}
                lineageOutside={offCanvasByNode}
                lineagePorts={nodePorts}
                showLineageIndicators={showLineageFlow}
                showDensityGutter={isStubsMode && showLineageFlow && lineageRenderMode === 'auto'}
                onProxyReveal={revealOnCanvas}
                onProxyRevealMany={railRevealMany}
                railPathOf={railPathOf}
                lineEnds={lineEnds}
                resolveNode={resolveTraceNode}
                onProxyMore={handleProxyMore}
                onEndReached={rootsHaveMore ? loadMoreRootsGuarded : undefined}
                onResizeLayer={layoutDraft ? resizeLayer : undefined}
                isFolded={layerFold.folded.has(layer.id)}
                spineWidth={layerFold.spineWidth}
                foldEpoch={foldEpoch}
                foldPorts={foldLineage.ports.get(layer.id)}
                foldUndrawnLines={foldLineage.undrawn.get(layer.id)}
                onFoldChange={layerFold.setLayerFolded}
              />
            ))}
            {/* Draft-only: create your own layers (columns) to organise nodes into. */}
            {layoutDraft && !subsetFollows && <AddLayerColumn onAdd={addLayer} />}
          </div>


        </div>
        {/* "There is more this way" — a fade on whichever side still has
            content. Pure decoration: pointer-events-none, and painted
            under the layer strip and the bottom-right dock, which are
            later siblings of this wrapper. */}
        <CanvasEdgeFades scrollRef={horizontalScrollRef} />
        </div>
      </div>
      </div>{/* end canvas column */}

      {/* Right-rail panels — flex siblings of the canvas column.
          Mutual exclusion: selection > edge-panel > creation. Only one
          is mounted at a time. Advanced Search lives on the LEFT rail
          (see above) so it always coexists with whichever right-rail
          panel is active — clicking "Reveal" on a search hit selects
          a node and opens the entity drawer without losing the
          results list. */}
      <AnimatePresence>
        {/* Creation takes the rail when active (it's an explicit action), so it
            is never hidden behind a drawer the user happened to leave open. */}
        {builderMounted && (
          <HierarchyBuilderPanel
            key="hierarchy-builder-panel"
            onClose={() => useHierarchyBuilderStore.getState().close()}
            onEntityStaged={(tempUrn, parentUrn) => {
              // Only a TOP-LEVEL entity is pinned to a layer (the creation column, else the
              // first): it has nothing to inherit from. A child is never pinned — it follows its
              // parent's layer by containment inheritance. Pinning a child to the column the panel
              // was opened from split it out of its parent whenever that column differed (an
              // orphan-looking root), and kept it there after it was moved. The pin writes the
              // canonical view-config entry (keyed by the temp urn, remapped on save) plus the
              // optimistic session assignment.
              // Flag-on: pinned only when the view is curated or the contract would place it elsewhere.
              // One exception for a child: added from a column that holds its type (an App from the
              // Apps column) under a parent drawn in another column, it is that column's by its own
              // rule — pinned there, it lands where the reader added it rather than in the parent's.
              const created = useCanvasStore.getState().nodes.find(n => n.id === tempUrn)
              const createdType = typeof created?.data?.type === 'string' ? created.data.type : ''
              const fromLayer = builderLayerId ? sortedLayers.find(l => l.id === builderLayerId) : undefined
              const parentLayer = parentUrn ? renderedLayerRef.current.get(urnToIdMap.get(parentUrn) ?? parentUrn) : undefined
              const holdsItsType = !!fromLayer && !!createdType && (fromLayer.entityTypes ?? []).includes(createdType)
              const layer = parentUrn
                ? (holdsItsType && parentLayer !== fromLayer!.id ? fromLayer!.id : undefined)
                : placementSpec
                ? contractPin(placementSpec,
                  factsFromCanvasData(useCanvasStore.getState().nodes.find(n => n.id === tempUrn)?.data, tempUrn),
                  builderLayerId, sortedLayers[0]?.id)
                : (builderLayerId ?? sortedLayers[0]?.id)
              if (layer) {
                assignEntityToLayer(tempUrn, layer)
                persistReferenceLayout(assignmentOps.assignEntities(currentLayout(), [tempUrn], layer))
                // The first entity in an empty hand-picked column may be the column itself: asked.
                if (!parentUrn && layer === builderLayerId) offerColumnFor(tempUrn, layer)
              }
              if (parentUrn) {
                setExpandedNodes(prev => new Set([...prev, parentUrn]))
              }
            }}
          />
        )}
        {buildOpen && (
          <BuildPanel
            key="build-panel"
            onClose={() => useHierarchyBuilderStore.getState().close()}
            layerId={buildLayerId}
            typeLayerMap={buildTypeLayerMapMemo}
            contractRowLayer={buildContractRowLayer}
            onRowStaged={(row, urn, hasParent) => {
              // A top-level row is placed auto-by-type; a row with a parent follows its parent (see
              // onEntityStaged) unless the user chose its layer explicitly. Writes the canonical
              // view-config entry (keyed by the row's temp urn, remapped to its real urn on save)
              // plus the optimistic session assignment for immediate display.
              // Flag-on: the contract's write policy covers roots only; a parented row's own choice
              // is always written, or a hand-placed parent would draw it in the parent's column.
              const layer = hasParent && !row.layerId
                ? undefined
                : placementSpec && !hasParent
                  ? contractPin(placementSpec, buildRowFacts(row, urn), row.layerId, buildLayerId)
                  : resolveRowLayer(row, { typeLayerMap: buildTypeLayerMapMemo, fallbackLayerId: buildLayerId })
              if (layer) {
                assignEntityToLayer(urn, layer)
                persistReferenceLayout(assignmentOps.assignEntities(currentLayout(), [urn], layer))
              }
            }}
          />
        )}
        {!builderOpen && !buildOpen && entityDrawerOpen && (
          <EntityDrawer
            key="entity-drawer"
            // Edits are draft-only, and a trace is read-only for its whole life.
            canEdit={canvasWritable}
            onStartEditing={drawerStartEditing}
            writesLocked={traceActive}
            resolveNode={resolveTraceNode}
            onFocusConnections={openLens}
            onTraceUp={drawerTraceUp}
            onTraceDown={drawerTraceDown}
            onFullTrace={drawerFullTrace}
            onFocusNode={revealOnCanvas}
            onRevealPath={revealSearchHit}
            onLocateMany={drawerLocateMany}
          />
        )}
        {!builderOpen && !buildOpen && !entityDrawerOpen && drawerEdge && (
          <RelationshipDrawer
            key="relationship-drawer"
            // Edits are draft-only, and a trace is read-only for its whole life.
            canEdit={canvasWritable}
            writesLocked={traceActive}
            resolveNode={resolveTraceNode}
            onFocusNode={revealOnCanvas}
            onLocateMany={drawerLocateMany}
            onDeleteEdge={canvasWritable ? interactions.deleteEdge : undefined}
            onReverseEdge={canvasWritable ? interactions.reverseEdge : undefined}
            onStartEditing={drawerStartEditing}
          />
        )}
        {!builderOpen && !buildOpen && !entityDrawerOpen && !drawerEdge && layerSettingsFor
          && sortedLayers.some((l) => l.id === layerSettingsFor) && (
          <LayerSettingsPanel
            // Afresh when a draft starts or ends: its fields are that layout's.
            key={`layer-settings-${layerSettingsFor}-${layerEditsAllowed && !subsetFollows}`}
            layer={sortedLayers.find((l) => l.id === layerSettingsFor)!}
            // A layer's settings are the view's layout: a draft's, never during a trace.
            canEdit={layerEditsAllowed && !subsetFollows}
            lockedReason={layoutLockedReason}
            onSave={(patch) => editLayer(layerSettingsFor, patch)}
            onDelete={layoutDraft && !subsetFollows ? () => { setLayerSettingsFor(null); setDeleteColumnFor(layerSettingsFor) } : undefined}
            onStartEditing={!isDraft && canEnterEdit ? handleEnterEdit : undefined}
            onClose={() => setLayerSettingsFor(null)}
          />
        )}
        {!builderOpen && !buildOpen && !entityDrawerOpen && !drawerEdge && !layerSettingsFor && isEdgePanelOpen && (
          <EdgeDetailPanel
            key="edge-detail-panel"
            isOpen={isEdgePanelOpen}
            canEdit={canvasWritable}
            onClose={closeEdgePanel}
            edgeFilters={dynamicEdgeFilters}
            onToggleFilter={toggleEdgeFilter}
          />
        )}
      </AnimatePresence>
      {/* A `?search=` link opens Advanced Search with its query, once the canvas has drawn. */}
      {searchLink !== undefined && !isHydratingInitial && (
        <SearchLinkOpener json={searchLink} onOpen={openSearchLink} />
      )}
      {/* Property Manager — independent right-rail panel. Unlike the
          selection-driven panels above it isn't mutually exclusive: it
          sits to the right of whichever inspector is open so the user
          can author display rules while a node is selected. It is
          persistently mounted and internally AnimatePresence-gated on
          `open`, so it lives OUTSIDE the exit-managed block above —
          nesting a second presence context there can strand its exit. */}
      <PropertyManagerDrawer
        viewId={activeView?.id ?? ''}
        open={propertyManagerOpen}
        onClose={() => setPropertyManagerOpen(false)}
        knownEntityTypes={activeView?.content.visibleEntityTypes ?? []}
        knownLayers={storeLayers.map((l) => l.name)}
        onSearchPredicate={(p) => {
          useSearchStore.getState().requestSearchRun(p, 'property-manager')
          search.openPanel()
        }}
      />
      <PropertyOpHost
        viewId={activeView?.id ?? ''}
        graphWrite={propertyGraphWrite}
        knownEntityTypes={activeView?.content.visibleEntityTypes ?? []}
        layers={propertyLayers}
        onOpenManager={() => setPropertyManagerOpen(true)}
      />
      {/* Orphaned entities — independent like the Property Manager; fetches nothing while closed. */}
      <OrphansDrawer
        open={orphansOpen}
        onClose={() => setOrphansOpen(false)}
        provider={provider}
        layers={sortedLayers}
        layerOf={orphanLayerOf}
        onReveal={(urn) => { void revealSearchHit(urn, []) }}
        // A layer pin is a view-layout write: draft-only like the canvas's other layout writes,
        // and never during a trace.
        onPlace={isDraft && !traceActive ? (urn, layerId) => { void placeOrphan(urn, layerId) } : undefined}
      />
      </div>{/* end flex-row wrapper */}

      {/* === UX-FIRST INTERACTION COMPONENTS === */}

      {/* Modern Context Menu - Full CRUD operations. Every mutation affordance is gated on
          `canvasWritable` — a draft being edited, and no trace: Published is strictly read-only,
          and a trace is for its whole life — so there the menu offers only the read affordances
          (details, trace, focus, copy URN, select), and during a trace leads with the trace's own
          and says why nothing else is offered. */}
      <CanvasContextMenu
        isOpen={interactions.state.contextMenu.isOpen}
        position={interactions.state.contextMenu.position}
        target={interactions.state.contextMenu.target}
        onClose={interactions.closeContextMenu}
        onEditNode={interactions.editNode}
        viewOnly={!canvasWritable}
        expandActions={expandMenuActions}
        trace={traceActive
          ? { actions: traceMenuActions, editingPaused: canEditGraph, onExit: exitCanvasTrace }
          : undefined}
        onDuplicateNode={canvasWritable ? interactions.duplicateNode : undefined}
        onDuplicateWithOptions={canvasWritable ? (id) => setDuplicateFor(id) : undefined}
        removeFromView={removeFromView}
        deleteFromData={deleteFromData}
        onCreateChild={canvasWritable ? interactions.createChild : undefined}
        onConnect={canvasWritable ? (id) => armConnectGuarded(id, interactions.state.contextMenu.position) : undefined}
        onLinkNode={canvasWritable ? (id) => {
          const node = nodes.find(n => n.id === id || (n.data?.urn as string) === id)
          useCreateLinkStore.getState().open({
            sourceUrn: (node?.data?.urn as string) || id,
            anchor: interactions.state.contextMenu.position,
          })
        } : undefined}
        // During a trace, "Trace from here" leads the menu instead (`trace`).
        onTraceNode={traceActive ? undefined : (id) => startCanvasTrace(id)}
        onFocusConnections={openLens}
        onAskAboutNode={useAskAboutNode(resolveTraceNode)}
        onExportNode={exportWithChildren ? (id) => {
          // The selection it is part of, or the entity right-clicked alone.
          const selection = selectedNodeIds.filter(isSelectableNode)
          exportWithChildren(selection.length > 1 && selection.includes(id) ? selection : [id])
        } : undefined}
        // A card the walk found is not in the store `copyUrn` reads: it is on the board.
        onCopyUrn={(id) => {
          const urn = resolveTraceNode(id)?.data?.urn
          if (urn) void navigator.clipboard.writeText(urn)
          else void interactions.copyUrn(id)
        }}
        onEditEdge={canvasWritable ? interactions.editEdge : undefined}
        onDeleteEdge={canvasWritable ? interactions.deleteEdge : undefined}
        onReverseEdge={canvasWritable ? interactions.reverseEdge : undefined}
        onCreateNode={canvasWritable ? (_pos, layerId) => {
          // Right-clicked an empty layer column → scope the new node to that
          // layer so it lands there (and is assigned on stage, see onEntityStaged).
          openCreation(layerId ?? null)
        } : undefined}
        createNodeInside={contextTarget?.type === 'canvas' && contextTarget.layerId
          ? addInsideNameByLayer.get(contextTarget.layerId) : undefined}
        onSelectAll={interactions.selectAll}
        selectLayer={canvasMenuSelectLayer}
        moveChoices={sortedLayers.length > 0 ? moveChoices : undefined}
        onMoveToLayer={layerEditsAllowed ? (nodeId, layerId) => moveToLayer(nodeId, layerId) : undefined}
        onMoveInside={(nodeId, parentId) => reparent(nodeId, parentId)}
        ownColumnFor={ownColumnFor}
        // A data edit: offered where the canvas takes them (as a drop's move is), for an entity.
        onMoveToParent={canvasWritable && !serverPlaced && contextTarget?.type === 'node' && !contextTarget.id.startsWith('logical:')
          ? setMoveParentFor : undefined}
        moveToParentHint={dataTagText(dataReach)}
        customActions={nodeCustomActions}
        queryActions={queryMenuActions}
        narrowActions={narrowMenuActions}
        layerMenu={layerMenu}
      />

      {/* Inline Node Editor - Double-click to edit names */}
      <InlineNodeEditor
        nodeId={interactions.state.inlineEdit.nodeId}
        value={interactions.state.inlineEdit.value}
        position={interactions.state.inlineEdit.position}
        onSave={interactions.saveInlineEdit}
        onCancel={interactions.cancelInlineEdit}
      />

      {/* Quick create now lives in the Hierarchy Builder right rail
          (opened via useHierarchyBuilderStore). */}

      {/* Command Palette - Press Cmd+Shift+P */}
      <CommandPalette
        isOpen={interactions.state.commandPalette.isOpen}
        onClose={interactions.closeCommandPalette}
        commands={searchCommands}
        onCreateEntity={canEditGraph ? (typeId) => {
          interactions.closeCommandPalette()
          // A top-level type at the top level, as before; any other inside the selection when it
          // can hold one, else wherever the user picks.
          openCreation(null, { typeId })
        } : undefined}
        onSelectEntity={(entityId) => selectNode(entityId)}
      />

      {/* Edge-type picker — appears at the drop point once a connection
          resolves a (source, target). Offers only ontology-allowed raw
          lineage types (never AGGREGATED). */}
      {edgeConnect.state.mode === 'picking'
        && edgeConnect.state.sourceId
        && edgeConnect.state.targetId
        && edgeConnect.state.pickerPos && (
        <EdgeTypePickerPopover
          sourceId={edgeConnect.state.sourceId}
          targetId={edgeConnect.state.targetId}
          position={edgeConnect.state.pickerPos}
          onPick={edgeConnect.confirm}
          onCancel={edgeConnect.cancel}
        />
      )}

      {/* Move to another parent… — what a move changes, said before a parent is picked. */}
      <MoveParentDialog nodeId={moveParentFor} reach={dataReach} onClose={() => setMoveParentFor(null)} />

      {/* Map this column to… — what mapping means, said before an entity is picked. */}
      <MapColumnDialog
        column={mapDialogColumn}
        candidates={mapCandidates}
        onPick={(urn) => { if (mapDialogFor) mapColumn(mapDialogFor, urn) }}
        onClose={() => setMapDialogFor(null)}
      />

      {/* Delete layer… — what happens to what the column shows, said before anything does. */}
      <DeleteColumnDialog
        plan={deleteColumnPlan}
        reach={dataReach}
        onRemove={confirmRemoveColumn}
        onDeleteData={confirmDeleteColumnData}
        onClose={() => setDeleteColumnFor(null)}
      />

      {/* Duplicate… — what comes with the copy, counted before anything is staged. */}
      {duplicateFor && canvasWritable && (
        <DuplicateDialog
          nodeId={duplicateFor}
          prepare={prepareDuplicate}
          commit={commitDuplicate}
          onDone={(originalId, rootCopyUrn, counts) => {
            selectNode(rootCopyUrn)
            const relationships = counts.internal + counts.incoming + counts.outgoing
            revealCopy(originalId, rootCopyUrn, [
              `${counts.entities.toLocaleString()} ${counts.entities === 1 ? 'entity' : 'entities'}`,
              relationships > 0 ? `${relationships.toLocaleString()} ${relationships === 1 ? 'relationship' : 'relationships'}` : null,
            ].filter(Boolean).join(' and '))
          }}
          onClose={() => setDuplicateFor(null)}
        />
      )}

      {/* Narrow… — choose what the canvas shows, previewed before it is applied.
          Keyed on the draft, so a new one opens fresh. */}
      {narrowEnabled && narrowComposer && narrowViewId && (
        <NarrowComposer
          key={specKey(narrowComposer.spec)}
          viewId={narrowViewId}
          draft={narrowComposer}
          lineageEnabled={traceEnabled}
          layers={narrowLayers}
          layerOf={narrowLayerOf}
          onApply={(draft, result) => useNarrowStore.getState().apply(narrowViewId, draft, result)}
          onClose={() => useNarrowStore.getState().closeComposer()}
          onSaveAsView={canSaveAsView
            ? (draft) => { useNarrowStore.getState().closeComposer(); setSaveAsDraft(draft) }
            : undefined}
        />
      )}

      {/* Save as view — one sheet. A narrowing is kept live where a live view can keep
          what it reaches, else as a list of its members; the sheet switches between them. */}
      {lineageExport && (
        <ExportLineageDialog
          viewId={activeView?.id ?? null}
          spec={lineageExport.spec}
          seedsLabel={lineageExport.seedsLabel}
          onClose={() => setLineageExport(null)}
        />
      )}
      {canSaveAsView && saveAsDraft && narrowViewId && scopeWsId && (
        <SaveAsView
          source={{ kind: 'narrowing', draft: saveAsDraft }}
          viewId={narrowViewId}
          viewName={activeView?.name ?? 'this view'}
          workspaceId={scopeWsId}
          dataSourceId={dataSourceId}
          boardLayers={sortedLayers}
          boardConfig={activeView ? { layout: activeView.layout } : null}
          follow={followTarget}
          canKeepLive={searchViewsOn}
          canKeepList
          onClose={() => setSaveAsDraft(null)}
          onSaved={onViewSaved}
        />
      )}

      {/* Save as view — a search's matches, kept live; Narrow first for more reach. */}
      {canSaveSearchAsView && saveSearch && narrowViewId && scopeWsId && (
        <SaveAsView
          source={{ kind: 'search', predicate: saveSearch.query.predicate }}
          viewId={narrowViewId}
          viewName={activeView?.name ?? 'this view'}
          workspaceId={scopeWsId}
          dataSourceId={dataSourceId}
          boardLayers={sortedLayers}
          boardConfig={activeView ? { layout: activeView.layout } : null}
          subset={activeView?.search ? { definition: activeView.search, baseName: subsetStatus?.base?.name ?? null } : null}
          canKeepLive
          canKeepList={narrowEnabled}
          onNarrowInstead={narrowEnabled
            ? () => { const query = saveSearch.query; setSaveSearch(null); narrowFromSearch(query) }
            : undefined}
          onClose={() => setSaveSearch(null)}
          onSaved={(view) => { setSaveSearch(null); onViewSaved(view) }}
        />
      )}
      {editingSubset && updateSubsetQuery && (
        <UpdateSubsetSearchDialog
          subsetName={editingSubset.name}
          status={editingSubset.status}
          predicate={updateSubsetQuery.predicate}
          countIn={editingSubset.status.definition.within === 'dataSource' ? editingSubset.viewId : (narrowViewId ?? editingSubset.viewId)}
          onCancel={() => setUpdateSubsetQuery(null)}
          onUpdate={() => updateSubsetSearch(updateSubsetQuery)}
        />
      )}

      {/* Click-based "Link to…" flow — the discoverable sibling of the drag
          connect above. Mounted once, outside the mutually-exclusive right-rail
          block so it floats over whatever panel is open. */}
      <CreateLinkPopover onCreateLink={(s, t, e) => interactions.stageEdgeCreate(s, t, e)} />

      </ViewRowSearchContext.Provider>
      </ViewSearchSessionContext.Provider>
    </div>
  )
}
