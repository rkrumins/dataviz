/**
 * The trace on the board: what is traced (the walk, `useCanvasTraceWalk`), which way and how far
 * the reader looks, what they have open in it (`useTraceOverlay`), and what it draws — the frame
 * the board draws in place of its own, its lines, and each card's hop (its column).
 *
 * A trace is never written into the canvas store or the explorer store, so leaving it puts the
 * board back exactly as it was. Changing the depth or a side narrows what is drawn from the walk
 * already in hand: nothing is asked again.
 */
import { useCallback, useMemo, useState } from 'react'
import type { GraphDataProvider } from '@/providers/GraphDataProvider'
import { MAX_TRACE_SEEDS, useCanvasTraceWalk } from '@/hooks/useCanvasTraceWalk'
import { useTraceOverlay } from '@/hooks/useTraceOverlay'
import { openingTraceDepth } from '@/hooks/lib/traceDepth'
import { resetAllCircuitBreakers } from '@/services/circuitBreaker'
import type { LineageNode } from '@/store/canvas'
import { buildVisibleTree, stableOrder } from '../model/visibleModel'
import { nextWindow, WINDOW } from '../state/explorerStore'
import { cardHops, TRACE_LAYERS, TRACE_PLACEMENT, TRACE_TOP, traceFrame, TraceLineMemory, type TraceSides } from './traceBoard'

/** Which way a trace starts out looking: upstream (the drawer's Root cause), downstream (Impact),
 *  or both. */
export type TraceDirection = 'up' | 'down' | 'both'

/** Nothing is placed by hand: every chain falls to the trace's one lane. */
const NO_ASSIGNMENTS: Record<string, { layerId: string }> = {}
/** A trace card's count is of its children on the lineage, always known: no type is asked what
 *  it can hold. */
const HOLDS_NOTHING = (): readonly string[] => []
const NO_ENTITIES: ReadonlyMap<string, LineageNode> = new Map()

const sidesFor = (direction: TraceDirection): TraceSides => {
  const depth = openingTraceDepth()
  return { showUpstream: direction !== 'down', showDownstream: direction !== 'up', depthUp: depth.up, depthDown: depth.down }
}
const sameSeeds = (a: readonly string[], b: readonly string[]) => a.length === b.length && a.every((u, i) => u === b[i])

export function useBoardTrace(provider: GraphDataProvider | null, { drawMax }: { drawMax: number }) {
  const walk = useCanvasTraceWalk(provider, { surface: 'graph-board' })
  const [sides, setSides] = useState<TraceSides>(() => sidesFor('both'))
  const model = walk.walkEntry?.model ?? null
  const overlay = useTraceOverlay({
    model,
    focusUrn: walk.tracedUrn,
    focusUrns: walk.tracedUrns,
    layers: TRACE_LAYERS,
    assignments: NO_ASSIGNMENTS,
    viewIsCurated: false,
    showUpstream: sides.showUpstream,
    showDownstream: sides.showDownstream,
    depthUp: sides.depthUp,
    depthDown: sides.depthDown,
    placement: TRACE_PLACEMENT,
  })
  // The trace's own windows, and how many entities its top shows: Show more inside a trace never
  // widens the board's.
  const [windows, setWindows] = useState<Readonly<Record<string, number>>>({})
  const [top, setTop] = useState(TRACE_TOP)

  // Drawn once the walk holds what was traced: until then the board stays as it is.
  const view = overlay.active ? overlay.view : null
  const seeds = walk.tracedUrns
  const expansion = overlay.traceExpansion
  const frame = useMemo(
    () => (view ? traceFrame(view, { expanded: expansion, windows, seeds, drawMax, canContain: HOLDS_NOTHING, top }) : null),
    [view, expansion, windows, seeds, drawMax, top])
  const tree = useMemo(() => (frame ? buildVisibleTree(frame.input) : null), [frame])
  const [lineMemory] = useState(() => new TraceLineMemory())
  const lines = useMemo(
    () => (view && tree && frame ? lineMemory.project(view, tree, frame.parentOf) : null),
    [lineMemory, view, tree, frame])
  const hops = useMemo(() => (view && tree ? cardHops(view, tree, sides) : null), [view, tree, sides])
  // Every entity the walk brought, by id: what a card or the drawer reads when the store has none.
  const entities = useMemo(() => {
    if (!model) return NO_ENTITIES
    const index = new Map<string, LineageNode>()
    for (const node of model.nodes) index.set(node.id, node as LineageNode)
    return index
  }, [model])

  const { start: startWalk, exit: exitWalk, removeSeed, tracedUrns } = walk
  const { exit: exitOverlay, toggle, expandPath, revealPath, restoreExpansion } = overlay
  /** A trace of other starting points than the one on screen opens as one: not with what the last
   *  had open, shut or shown more of. */
  const reseed = useCallback((urns: readonly string[]) => {
    if (sameSeeds(urns, tracedUrns)) return
    if (urns[0] === tracedUrns[0]) exitOverlay()
    setWindows({})
    setTop(TRACE_TOP)
    lineMemory.forget()
  }, [tracedUrns, exitOverlay, lineMemory])
  /** Trace these entities (up to the walk's cap), looking `direction`'s way to the reader's
   *  default depth. The same entities again keep what the reader has open. */
  const start = useCallback((urns: readonly string[], direction: TraceDirection = 'both') => {
    if (urns.length === 0) return
    setSides(sidesFor(direction))
    reseed(urns)
    startWalk(urns)
  }, [reseed, startWalk])
  /** Put a trace back as it was left (history, a link, a kept trace): its starting points, the
   *  sides and depths read, and what was open — none open: as it opens. */
  const restore = useCallback((urns: readonly string[], to: TraceSides, open: readonly string[]) => {
    if (urns.length === 0) return
    setSides(to)
    // Before the picture goes back, which a re-seed would otherwise wipe.
    reseed(urns)
    if (open.length > 0) restoreExpansion(urns[0], open)
    startWalk(urns)
  }, [reseed, restoreExpansion, startWalk])
  /** Add entities to the trace on screen: only they are walked, and the picture stays. */
  const addSeeds = useCallback((urns: readonly string[]) => {
    const next = [...tracedUrns, ...urns.filter((u) => !tracedUrns.includes(u))].slice(0, MAX_TRACE_SEEDS)
    if (tracedUrns.length === 0 || next.length === tracedUrns.length) return
    startWalk(next)
  }, [tracedUrns, startWalk])
  const exit = useCallback(() => {
    exitOverlay()
    exitWalk()
    // A trace's failures (a timed-out walk) never hold the board's own requests back.
    resetAllCircuitBreakers()
    setWindows({})
    setTop(TRACE_TOP)
    lineMemory.forget()
  }, [exitOverlay, exitWalk, lineMemory])
  /** Show more of what a card holds on the lineage — or, `null`, of the trace's top. */
  const showMore = useCallback((ownerId: string | null) => {
    if (ownerId === null) { setTop((n) => n + TRACE_TOP); return }
    if (!frame || !tree) return
    const kids = frame.input.containment.childrenOf.get(ownerId) ?? []
    const item = tree.items.get(ownerId)
    const display = item?.kind === 'entity' && item.display === 'rows' ? 'rows' : 'frame'
    // From the window drawn (which opens as far as a seed inside it).
    const next = nextWindow(frame.input.windows[ownerId], display, kids.length)
    setWindows((w) => ({ ...w, [ownerId]: next }))
  }, [frame, tree])
  /** Look one way or both, as far as `depth` (`TraceDepthControl`'s values). */
  const setDepth = useCallback((dir: 'upstream' | 'downstream', depth: number) => {
    setSides((s) => (dir === 'upstream' ? { ...s, depthUp: depth } : { ...s, depthDown: depth }))
  }, [])
  /** Read one side or not (the dock's arrows). */
  const setSide = useCallback((side: 'up' | 'down', show: boolean) => {
    setSides((s) => (side === 'up' ? { ...s, showUpstream: show } : { ...s, showDownstream: show }))
  }, [])
  /** Draw a card the trace holds: open its containers in the trace, widen each window (and the
   *  top) that leaves the way to it out. False when the trace does not hold it. */
  const open = useCallback((id: string) => {
    if (!view || !frame || !view.lanes.some((lane) => lane.cards.has(id))) return false
    const above = revealPath(id)
    expandPath(above)
    const chain = [...above].reverse().concat(id)
    const { childrenOf } = frame.input.containment
    const wider: Record<string, number> = {}
    for (let i = 0; i + 1 < chain.length; i++) {
      const kids = childrenOf.get(chain[i]) ?? []
      const rows = kids.every((k) => (childrenOf.get(k)?.length ?? 0) === 0)
      const at = stableOrder(kids, frame.input.nodeIndex).indexOf(chain[i + 1])
      if (at >= (frame.input.windows[chain[i]] ?? (rows ? WINDOW.rows : WINDOW.frame))) {
        wider[chain[i]] = Math.min(rows ? WINDOW.rowsMax : WINDOW.frameMax, at + 1)
      }
    }
    if (Object.keys(wider).length > 0) setWindows((w) => ({ ...w, ...wider }))
    const rank = frame.roots.indexOf(chain[0])
    if (rank >= top) setTop(rank + 1)
    return true
  }, [view, frame, top, revealPath, expandPath])

  return {
    walk,
    sides,
    setDepth,
    setSide,
    /** What the reader has open in the trace. */
    expansion,
    /** The walk holds what was traced: the board draws the trace. */
    drawn: tree !== null,
    view,
    frame,
    tree,
    lines,
    hops,
    entities,
    start,
    restore,
    addSeeds,
    removeSeed,
    exit,
    toggle,
    showMore,
    open,
  }
}

export type BoardTraceApi = ReturnType<typeof useBoardTrace>
