/**
 * The trace dock (`TraceBottomDock`) driven by the native walk: an adapter shaped as
 * `UseUnifiedTraceResult`, over the dormant legacy hook. The legacy hook supplies every field the
 * dock family may touch; the native walk overrides the live ones. Notably: "Reduce depth &
 * retrace" (the truncation notice's action) maps to continuing the walk — the closure engine's
 * equivalent.
 *
 * Shared by every canvas whose trace is the native walk (the Context View, the Graph board):
 * each keeps its own direction, depth and history, and hands their setters in.
 */
import type { LensWalkModel } from '@/components/canvas/context-view/lens/closure-adapter'
import type { CanvasTraceWalk } from '../useCanvasTraceWalk'
import { FULL_WALK_INITIAL_DEPTH } from '../useLensWalk'
import type { TraceHistoryEntry, TraceResult, UseUnifiedTraceResult } from '../useUnifiedTrace'

export interface NativeDockTraceInput {
  /** The dormant legacy hook: every field the native walk does not override. */
  base: UseUnifiedTraceResult
  /** What the dock calls the trace's focus: the first seed, as the canvas knows it. */
  focusId: string
  model: LensWalkModel
  walk: Pick<CanvasTraceWalk, 'walkEntry' | 'progress' | 'retryWalk' | 'continuePastCheckpoint'>
  /** How many entities the trace reaches upstream and downstream. */
  upstreamCount: number
  downstreamCount: number
  showUpstream: boolean
  showDownstream: boolean
  setShowUpstream: (show: boolean) => void
  setShowDownstream: (show: boolean) => void
  depthUp: number
  depthDown: number
  /** New hop limits, already within the walk's own: one, the other or both. */
  setDepths: (depthUp: number | undefined, depthDown: number | undefined) => void
  /** The dock's Recent list and back / forward (newest first). */
  history: TraceHistoryEntry[]
  jumpToHistoryEntry: (entry: TraceHistoryEntry) => void
  clearHistory: () => void
}

export function nativeDockTrace(i: NativeDockTraceInput): UseUnifiedTraceResult {
  const { base: trace, model: traceModel, walk: canvasTrace } = i
  const tracePhase = canvasTrace.progress?.phase ?? null
  const result: TraceResult = {
    focusId: i.focusId,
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
    focusId: i.focusId,
    result,
    error: canvasTrace.walkEntry?.status === 'error' ? canvasTrace.walkEntry.error : null,
    isLoading: canvasTrace.walkEntry?.status === 'loading'
      || canvasTrace.progress?.phase === 'seeding' || canvasTrace.progress?.phase === 'walking',
    upstreamCount: i.upstreamCount,
    downstreamCount: i.downstreamCount,
    showUpstream: i.showUpstream,
    showDownstream: i.showDownstream,
    setShowUpstream: i.setShowUpstream,
    setShowDownstream: i.setShowDownstream,
    // Depth is a VIEW limit on the walked flow: it re-projects instantly,
    // it is clamped to the walk's own ceiling (one depth rule), and it
    // NEVER reaches the legacy hook — `trace.setConfig` would queue a
    // refetch of a flow this session already holds in full. Every other
    // field on TraceConfig parameterises that same request, which is why
    // the dock withdraws those controls in `nativeMode`; a stray one must
    // die here rather than quietly become a network call.
    config: { ...trace.config, upstreamDepth: i.depthUp, downstreamDepth: i.depthDown },
    setConfig: (cfg) => {
      const depthUp = cfg.upstreamDepth === undefined
        ? undefined : Math.min(cfg.upstreamDepth, FULL_WALK_INITIAL_DEPTH)
      const depthDown = cfg.downstreamDepth === undefined
        ? undefined : Math.min(cfg.downstreamDepth, FULL_WALK_INITIAL_DEPTH)
      if (depthUp === undefined && depthDown === undefined) return
      i.setDepths(depthUp, depthDown)
    },
    // History — the dock's Recent popover + back/forward, fed from the
    // per-view stack (newest first for the list).
    traceHistory: i.history,
    jumpToHistoryEntry: async (entry) => { i.jumpToHistoryEntry(entry) },
    clearTraceHistory: i.clearHistory,
    statistics: {
      ...trace.statistics,
      totalNodes: traceModel.nodes.length,
      totalEdges: traceModel.lineageEdges.length,
      upstreamCount: i.upstreamCount,
      downstreamCount: i.downstreamCount,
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
}
