/**
 * The trace dock at the board's foot while a trace is open: the Context View's `TraceBottomDock`
 * in its native mode — what was traced and how far it reaches, the sides and depth read, back,
 * forward and Recent, the starting points, Share, and Export and save. Everything it changes goes
 * through the board's trace session, so the view's history records it.
 */
import { useMemo } from 'react'
import type { GraphDataProvider } from '@/providers/GraphDataProvider'
import type { HierarchyNode } from '@/types/hierarchy'
import { useUnifiedTrace, type TraceHistoryEntry } from '@/hooks/useUnifiedTrace'
import { nativeDockTrace } from '@/hooks/lib/nativeDockTrace'
import { TraceBottomDock } from '../../trace/TraceBottomDock'
import type { GranularityOption } from '../../trace/TraceDockControls'
import type { BoardTraceApi } from './useBoardTrace'
import type { BoardTraceSession } from './useBoardTraceSession'

/** No granularity to choose: the board's trace reads what its walk holds. */
const NO_GRANULARITY: GranularityOption[] = []

export interface BoardTraceDockProps {
  trace: BoardTraceApi
  session: BoardTraceSession
  provider: GraphDataProvider | null
  /** The view's lineage relationship types, and the colour the board draws each in. */
  lineageTypes: string[]
  colorOf: (type: string) => string
  /** Opened up (its tabs), or just its title bar. */
  expanded: boolean
  onToggleExpanded: () => void
  onExit: () => void
  /** A new trace from this entity. */
  onTraceFrom: (urn: string) => void
  onOpenDetails: (urnOrId: string) => void
}

export function BoardTraceDock({
  trace, session, provider, lineageTypes, colorOf, expanded, onToggleExpanded, onExit, onTraceFrom, onOpenDetails,
}: BoardTraceDockProps) {
  // The dormant legacy hook: every field of the dock's trace the native walk does not override.
  const legacy = useUnifiedTrace({ provider })
  const { walk, sides } = trace
  const model = walk.walkEntry?.model ?? null
  const focus = walk.tracedUrns[0]
  const { setSide, setDepth, clearHistory, dock } = session
  const { recent, jumpTo, seeds } = dock

  const history = useMemo<TraceHistoryEntry[]>(() => recent.map((e) => ({
    focusId: e.focusId,
    focusUrn: e.urn,
    label: e.label,
    timestamp: e.timestamp,
    config: { ...legacy.config, upstreamDepth: e.depthUp, downstreamDepth: e.depthDown },
  })), [recent, legacy.config])
  const reach = useMemo(() => {
    let up = 0
    let down = 0
    for (const n of model?.nodes ?? []) {
      if (model?.upstreamUrns.has(n.urn)) up++
      else if (model?.downstreamUrns.has(n.urn)) down++
    }
    return { up, down }
  }, [model])
  const dockTrace = useMemo(() => (!focus || !model ? legacy : nativeDockTrace({
    base: legacy,
    focusId: focus,
    model,
    walk,
    upstreamCount: reach.up,
    downstreamCount: reach.down,
    showUpstream: sides.showUpstream,
    showDownstream: sides.showDownstream,
    setShowUpstream: (show) => setSide('up', show),
    setShowDownstream: (show) => setSide('down', show),
    depthUp: sides.depthUp,
    depthDown: sides.depthDown,
    setDepths: (up, down) => {
      if (up !== undefined) setDepth('upstream', up)
      if (down !== undefined) setDepth('downstream', down)
    },
    history,
    jumpToHistoryEntry: (entry) => jumpTo(entry.focusUrn, entry.timestamp),
    clearHistory,
  })), [focus, model, legacy, walk, reach, sides, setSide, setDepth, history, jumpTo, clearHistory])
  /** What the dock names the starting points by: the board's names, the walk's types. */
  const displayMap = useMemo(() => {
    const map = new Map<string, HierarchyNode>()
    for (const s of seeds) {
      // The dock reads a name, a type and a urn; the rest of a hierarchy node it never touches.
      map.set(s.urn, { id: s.urn, urn: s.urn, name: s.label, typeId: s.typeId ?? '', data: {}, children: [], depth: 0, tags: [] } as unknown as HierarchyNode)
    }
    return map
  }, [seeds])

  return (
    <TraceBottomDock
      trace={dockTrace}
      displayMap={displayMap}
      availableEdgeTypes={lineageTypes}
      granularityOptions={NO_GRANULARITY}
      resolveEdgeColor={colorOf}
      expanded={expanded}
      onToggleExpanded={onToggleExpanded}
      onExit={onExit}
      onJumpToUrn={onTraceFrom}
      onHistoryBack={session.back}
      onHistoryForward={session.forward}
      canHistoryBack={session.canBack}
      canHistoryForward={session.canForward}
      nativeMode
      share={dock.share}
      focusLabel={dock.focusLabel}
      seeds={seeds}
      onRemoveSeed={session.removeSeed}
      onOpenDetails={onOpenDetails}
      outsideView={dock.outsideView}
      keep={dock.keep}
      sinceSaved={dock.sinceSaved}
    />
  )
}
