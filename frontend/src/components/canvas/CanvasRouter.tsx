/**
 * CanvasRouter - Thin routing shell that switches between canvas types
 *
 * Renders the appropriate canvas component based on the view's layout type:
 * - 'graph' → GraphCanvas (unified React Flow graph, replaces LineageCanvas)
 * - 'hierarchy' | 'tree' → HierarchyCanvas (Hierarchy-style nested view)
 * - 'reference' → ReferenceModelCanvas (context view)
 * - 'layered-lineage' → GraphCanvas (unified React Flow graph, replaces LayeredLineageCanvas)
 * With the `graphExplorerEnabled` preview on, the views GraphCanvas takes open on the new Graph
 * canvas (graph/GraphExplorerCanvas) instead — loaded only then, and wrapped in its own error
 * boundary. A reader it fell over on can open the view on the current canvas for the visit.
 *
 * All data loading is handled by useGraphHydration (called here and in canvas components).
 */

import { Suspense, useMemo, useEffect, useRef } from 'react'
import { ReactFlowProvider } from '@xyflow/react'
import { motion, AnimatePresence } from 'framer-motion'
import { AlertTriangle, Loader2, RefreshCw } from 'lucide-react'
import { useSchemaStore } from '@/store/schema'
import { useGraphProviderContext } from '@/providers/GraphProviderContext'
import { useViewExecutionContext } from '@/providers/ViewExecutionContext'
import { ErrorBoundary } from '@/components/ErrorBoundary'
import { useGraphHydration } from '@/hooks/useGraphHydration'
import { useLoadingNotification, useNotificationStore } from '@/components/ui/notifications'
import { useCanvasStore } from '@/store/canvas'
import { useTraceStore } from '@/hooks/useUnifiedTrace'
import { useBranchStore } from '@/store/branchStore'
import { useReferenceModelStore } from '@/store/referenceModelStore'
import { useFeature } from '@/store/features'
import { useStagedChangesStore } from '@/store/stagedChangesStore'
import { CanvasVersioningBar } from '@/features/versioning/components/CanvasVersioningBar'
import { useStagedDraftPersistence } from '@/features/canvas-drafts/useStagedDraftPersistence'
import { RestoredDraftBanner } from '@/features/canvas-drafts/RestoredDraftBanner'
import { CanvasProviderStateOverlay, CanvasProviderStatePill } from './CanvasProviderStateOverlay'
import { CanvasProviderPillSlot } from './canvasProviderPill'
import { isHydrationFailure } from '@/hooks/useGraphHydration'
import { useAutoDraftForBlankModel } from '@/features/versioning/model/useAutoDraftForBlankModel'
import { GraphCanvas } from './GraphCanvas'
import { HierarchyCanvas } from './HierarchyCanvas'
import { ReferenceModelCanvas } from './ReferenceModelCanvas'
import { GRAPH_EXPLORER_FEATURE, opensGraphCanvas, useBoardOptedOut } from '@/store/graphExplorer'
import { lazyWithRetry } from '@/lib/lazyWithRetry'
import { BoardErrorBoundary, BoardOptOutNotice } from './graph/BoardErrorBoundary'
import { cn } from '@/lib/utils'
import { viewTypeLabel } from '@/lib/domainLabels'

// The new Graph canvas (preview): its own chunk, fetched only where the preview is on. Retried
// if it fails to arrive, then the page reloaded once (a deploy replaced it). The router draws it
// without props, the shape the retrying loader takes.
const GraphExplorerCanvas = lazyWithRetry(() => import('./graph/GraphExplorerCanvas').then(({ default: Board }) => ({
  default: function NewGraphCanvas() { return <Board /> },
})))

interface CanvasRouterProps {
  className?: string
  /** Override the layout type used for canvas selection.
   *
   * ViewPage passes this directly from useViewNavigation() so the correct
   * canvas renders even when the schema store's activeViewId races with
   * loadFromBackend during a cross-workspace scope transition.
   * Without this prop, CanvasRouter falls back to getActiveView()?.layout.type
   * which may be undefined if loadFromBackend hasn't re-set activeViewId yet.
   */
  layoutType?: string
}

export function CanvasRouter({ className, layoutType: layoutTypeProp }: CanvasRouterProps) {
  const activeView = useSchemaStore((s) => s.getActiveView())
  const versioningEnabled = useFeature('versioningEnabled')
  const graphExplorerOn = useFeature(GRAPH_EXPLORER_FEATURE)
  // A view the new Graph canvas fell over on, sent back to the current one for this visit.
  const boardOptedOut = useBoardOptedOut(activeView?.id)
  // Read-only capability sessions get no versioning chrome — drafts,
  // branch switching, and publish are all writes the backend would 403.
  const viewExecCtx = useViewExecutionContext()
  const { providerVersion } = useGraphProviderContext()
  // Prefer the prop (from navigation pipeline) over the store lookup.
  // This avoids the race where loadFromBackend resets activeViewId to null
  // during a cross-workspace transition, causing a 'graph' fallback.
  const layoutType = layoutTypeProp ?? activeView?.layout.type ?? 'graph'

  // Single source of truth for initial graph data loading.
  // Only CanvasRouter passes hydrate=true — canvas components use the hook
  // without hydration (loadChildren/searchChildren only).
  const { hydrationStatus, hydrationPhase, retryHydration, autoRetryStopped, isLoading: isHydrating } = useGraphHydration({ hydrate: true })
  const isInitialLoad = isHydrating && hydrationPhase !== 'complete'
  // The three ways a load ends without (complete) data. Each auto-retries
  // (a partial load only for its fast attempts, then the pill's Retry asks
  // again); what the user SEES depends on whether the canvas has
  // anything on it: an empty canvas gets the state card, a canvas with
  // data — a partial load, or a refresh of a view already open — keeps its
  // nodes interactive under a small pill. Never dim data the user has.
  const failedState = isHydrationFailure(hydrationStatus) ? hydrationStatus : null
  const hydrationFailed = failedState !== null
  const hasNodes = useCanvasStore((s) => s.nodes.length > 0)
  const nodeFetchFailures = useCanvasStore((s) => s.nodeFetchFailures)
  const missingEntityCount = useCanvasStore((s) => s.missingEntityCount)
  useLoadingNotification(
    'hydration',
    isInitialLoad && hydrationStatus === 'loading',
    hydrationPhase === 'roots' ? 'Opening this view…' : hydrationPhase === 'edges' ? 'Loading connections…' : 'Preparing view',
    'View ready',
    // Never announce "View ready" when the load ended warming/slow/unavailable.
    hydrationFailed,
  )

  // Mirror hydration phase + status into the canvas store so downstream
  // components (ContextViewCanvas empty-state/notifications, LayerColumn ghost cards,
  // GhostLineageOverlay) derive their UI from ONE authoritative source and
  // never render a failed/loading load as an empty graph.
  const setHydrationPhase = useCanvasStore((s) => s.setHydrationPhase)
  useEffect(() => {
    setHydrationPhase(hydrationPhase)
  }, [hydrationPhase, setHydrationPhase])

  const setHydrationStatus = useCanvasStore((s) => s.setHydrationStatus)
  useEffect(() => {
    setHydrationStatus(hydrationStatus)
  }, [hydrationStatus, setHydrationStatus])

  // Clear trace state when the active view changes. The trace store is an
  // app-singleton; without this, a trace started in view A leaks into view
  // B (different data, different URNs) and the dock stays open against an
  // unrelated canvas. Stale trace-added edges in the canvas store are
  // wiped naturally by view B's hydration cycle, so only the trace state
  // needs explicit cleanup here.
  // Also clears on branch switch: a draft and main are different graph states, so a
  // trace started on one must not bleed onto the other (the canvas rehydrates from the
  // branch-scoped provider when currentBranchId changes — see ViewExecutionContext).
  const activeViewId = activeView?.id
  const currentBranchId = useBranchStore((s) => s.currentBranchId)
  // A past revision is another graph state again: the graph as it was then.
  const asOfSeq = viewExecCtx?.asOfSeq ?? null
  useEffect(() => {
    const { clearTrace, resetAddedEdgeIds } = useTraceStore.getState()
    clearTrace()
    resetAddedEdgeIds()
    // Same reasoning for the notification message log the status chips surface: it is
    // an app singleton, so without this the messages raised while view A was
    // open would be listed as view B's. In memory only — no persistence, so a
    // refresh starts clean too.
    useNotificationStore.getState().clearHistory()
  }, [activeViewId, currentBranchId, asOfSeq])
  // Layer assignments are computed per graph state, and the store holding them is an app singleton
  // whose latch would keep the graph as it is on the graph as it was (and back): asked again.
  const assignedAtRef = useRef(asOfSeq)
  useEffect(() => {
    if (assignedAtRef.current === asOfSeq) return
    assignedAtRef.current = asOfSeq
    useReferenceModelStore.getState().resetAssignmentStatus()
  }, [asOfSeq])

  // Scope staged changes to the active (workspace, data source, branch). Staged edits belong to
  // ONE branch — a draft is isolated until merged — so switching branches must PARK the current
  // branch's staged edits and load the target branch's slice (empty for a fresh branch). Without
  // this the staged store is a global singleton, so a delete staged on branch "123" bleeds onto
  // branch "456"/"789"'s canvas + containment tree (which read the staged store), making it look
  // like an unmerged change leaked across branches. (Symmetric to the trace clear above; the
  // canvas itself rehydrates from the branch-scoped provider via ViewExecutionContext.)
  const scopeWs = useBranchStore((s) => s.workspaceId)
  const scopeDs = useBranchStore((s) => s.dataSourceId)
  const stagedScopeKey = `${scopeWs ?? ''}::${scopeDs ?? ''}::${currentBranchId ?? 'main'}`
  useEffect(() => {
    useStagedChangesStore.getState().setScope(stagedScopeKey)
  }, [stagedScopeKey])

  // Persist unsaved staged work to localStorage under the same scope key so a
  // refresh restores it (with a banner) instead of losing it. Only meaningful
  // in a draft (staged edits require an open branch); on 'main' the snapshot
  // stays empty. See features/canvas-drafts/.
  const { restoredCount, dismissRestored, discardAllStaged } = useStagedDraftPersistence(
    currentBranchId ? stagedScopeKey : null,
    currentBranchId,
    hydrationPhase === 'complete',
  )

  // A draft rewritten behind the canvas (an import, others' saves taken in) remounts the canvas —
  // `draftEpoch` is in its key — so its expansion, auto-load and assignment latches start over
  // against what the draft holds now. The assignment status lives in a store a remount leaves
  // alone: back to idle with it, or the fresh canvas never places what the rewrite brought in.
  const draftEpoch = useBranchStore((s) => s.draftEpoch)
  useEffect(() => {
    useReferenceModelStore.getState().resetAssignmentStatus()
  }, [draftEpoch])

  // A brand-new blank model opens ready to build: auto-open (or resume) the
  // caller's draft once per graph per session. No-op for every other graph kind.
  useAutoDraftForBlankModel(activeView?.workspaceId ?? null, activeView?.dataSourceId ?? null, activeView?.id ?? null)

  // Memoize canvas selection based on view layout type
  const CanvasComponent = useMemo(() => {
    const graphCanvas = graphExplorerOn && !boardOptedOut ? GraphExplorerCanvas : GraphCanvas
    if (layoutType === 'layered-lineage') return graphCanvas
    if (layoutType === 'reference') return ReferenceModelCanvas

    switch (layoutType) {
      case 'hierarchy':
      case 'tree':
        return HierarchyCanvas
      case 'graph':
      default:
        return graphCanvas
    }
  }, [layoutType, graphExplorerOn, boardOptedOut])

  // What a load that ended short says over a canvas that keeps its data. The
  // Context View and the Graph board show it in their own status stacks, below
  // their toolbars and with their other notices — floated over the whole
  // canvas, as it is for the others, it landed on that toolbar's search and
  // menu buttons.
  const providerPill = failedState && hasNodes ? (
    <CanvasProviderStatePill
      state={failedState}
      partial={nodeFetchFailures > 0}
      missingEntities={missingEntityCount}
      retrying={!autoRetryStopped}
      onRetry={retryHydration}
    />
  ) : null
  const pillInCanvas = CanvasComponent === ReferenceModelCanvas || CanvasComponent === GraphExplorerCanvas

  // Keyed by the revision: the graph as it was is a canvas of its own, so nothing a canvas
  // remembers of what it drew (expansions, rollups asked, assignments) carries over between it
  // and the graph as it is. And by `draftEpoch`: a draft rewritten behind the canvas (an import,
  // others' saves) starts it over too.
  const canvas = <CanvasComponent key={`${asOfSeq == null ? 'now' : `rev${asOfSeq}`}|${draftEpoch}`} />

  return (
    <ErrorBoundary
      resetKeys={[activeView?.id, providerVersion]}
      fallback={(error, reset) => <CanvasError error={error} onRetry={reset} />}
    >
    <ReactFlowProvider>
    <div className={cn("relative w-full h-full flex flex-col", className)}>
      {/* The "you're behind Published" banner lives INSIDE CanvasVersioningBar (PullBeforeMergeBanner),
          which now reads the same polled freshness signal BranchBehindBanner used to own. There were
          two banners saying the same thing — one polled and thin, one derived and rich — and both
          could render at once for the same draft. */}
      {versioningEnabled && activeView?.workspaceId && !viewExecCtx?.readOnly && (
        <CanvasVersioningBar
          workspaceId={activeView.workspaceId}
          dataSourceId={activeView.dataSourceId ?? null}
          // The Context View hosts the branch switcher in its own toolbar — the slot
          // freed by removing the title it duplicated from the page header. Every
          // other canvas has no such slot, so the bar keeps the switcher for them.
          showBranchSwitcher={CanvasComponent !== ReferenceModelCanvas}
        />
      )}
      <RestoredDraftBanner
        count={restoredCount}
        onDiscard={discardAllStaged}
        onDismiss={dismissRestored}
        className="mx-4 mt-2"
      />
      {boardOptedOut && graphExplorerOn && activeView && opensGraphCanvas(layoutType) && (
        <BoardOptOutNotice viewId={activeView.id} className="mx-4 mt-2" />
      )}
      <div className="relative flex-1 min-h-0">
        <CanvasProviderPillSlot value={pillInCanvas ? providerPill : null}>
        <AnimatePresence>
          <motion.div
            key={layoutType}
            // The new Graph canvas fades in without the scale: its cards' handles are measured as
            // they mount, and mid-scale they would be measured short.
            initial={{ opacity: 0, scale: CanvasComponent === GraphExplorerCanvas ? 1 : 0.95 }}
            animate={{ opacity: 1, scale: 1 }}
            exit={{ opacity: 0, scale: 0.95 }}
            className="absolute inset-0"
          >
            <Suspense fallback={<CanvasLoader />}>
              {/* The new Graph canvas falls over on its own: the bars above it stay up. */}
              {CanvasComponent === GraphExplorerCanvas ? (
                <BoardErrorBoundary viewId={activeView?.id ?? null} boardKey={canvas.key ?? undefined}>
                  {canvas}
                </BoardErrorBoundary>
              ) : canvas}
            </Suspense>
          </motion.div>
        </AnimatePresence>
        </CanvasProviderPillSlot>

        {failedState && !hasNodes && (
          <CanvasProviderStateOverlay
            state={failedState}
            onRetry={retryHydration}
          />
        )}
        {providerPill && !pillInCanvas && (
          <div className="pointer-events-none absolute top-4 left-1/2 z-status -translate-x-1/2">
            {providerPill}
          </div>
        )}

        {/* Not over the Hierarchy: its own toolbar starts here, with Expand. Nor over the Graph
            board, whose toolbar starts here too. */}
        {activeView && CanvasComponent !== HierarchyCanvas && CanvasComponent !== GraphExplorerCanvas
          && layoutType !== 'graph' && layoutType !== 'reference' && (
          <div className="absolute top-4 left-4 z-10 pointer-events-none">
            <ViewBadge
              name={activeView.name}
              layoutType={layoutType}
              entityCount={activeView.content.visibleEntityTypes.length}
            />
          </div>
        )}
      </div>
    </div>
    </ReactFlowProvider>
    </ErrorBoundary>
  )
}

function CanvasError({ error, onRetry }: { error: Error; onRetry: () => void }) {
  return (
    <div className="w-full h-full flex overflow-y-auto bg-canvas p-6">
      <div className="m-auto flex flex-col items-center gap-4 max-w-md text-center">
        <div className="w-12 h-12 rounded-full bg-red-100 dark:bg-red-950/40 flex items-center justify-center">
          <AlertTriangle className="w-6 h-6 text-red-500" />
        </div>
        <h3 className="text-lg font-semibold text-ink">This view encountered an error</h3>
        <p className="text-sm text-ink-muted">{error.message}</p>
        <button
          onClick={onRetry}
          className="flex items-center gap-2 px-4 py-2 rounded-lg bg-accent-lineage text-white text-sm font-medium hover:bg-accent-lineage/90 transition-colors"
        >
          <RefreshCw className="w-4 h-4" />
          Retry
        </button>
      </div>
    </div>
  )
}

function CanvasLoader() {
  return (
    <div className="w-full h-full flex items-center justify-center bg-canvas">
      <div className="flex flex-col items-center gap-3">
        <Loader2 className="w-8 h-8 animate-spin text-accent-lineage" />
        <span className="text-sm text-ink-muted">Loading view...</span>
      </div>
    </div>
  )
}

interface ViewBadgeProps {
  name: string
  layoutType: string
  entityCount: number
}

function ViewBadge({ name, layoutType, entityCount }: ViewBadgeProps) {
  return (
    <div className="flex items-center gap-2">
      <div className="glass-panel-subtle rounded-lg px-3 py-1.5 flex items-center gap-2">
        <span className="text-sm font-medium text-ink">{name}</span>
        <span className="px-1.5 py-0.5 rounded text-2xs font-medium bg-accent-lineage/10 text-accent-lineage">
          {viewTypeLabel(layoutType)}
        </span>
        <span className="text-2xs text-ink-muted">
          {entityCount} types
        </span>
      </div>
    </div>
  )
}

export default CanvasRouter
