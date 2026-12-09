/**
 * A trace on the board: a second frame, drawn from the trace's view (`hooks/lib/traceViewModel.ts`)
 * in place of the board's own. It is never written into the canvas store or the explorer store,
 * so leaving the trace puts the board back exactly as it was. Pure.
 *
 * The trace's cards become the visible model's input — one lane, every chain under its highest
 * walked ancestor — its wires the board's lines (`model/lines.ts` `traceLines`), and each card's
 * signed hop its column in Flow (`layout/flow.ts` `columnOf`): upstream on the left, the focus in
 * the middle, downstream on the right.
 */
import type { TraceCard, TraceLane, TraceView } from '@/hooks/lib/traceViewModel'
import type { ContainmentIndex } from '@/lib/storeIndex'
import type { LineageEdge, LineageNode } from '@/store/canvas'
import type { ViewLayerConfig } from '@/types/schema'
import { endPlacer, traceLines, type LineProjection } from '../model/lines'
import { serverOrder } from '../model/serverOrder'
import { moreTileId, type VisibleTree } from '../model/types'
import { stableOrder, type VisibleModelInput } from '../model/visibleModel'
import { WINDOW } from '../state/explorerStore'

/** The one lane of a trace on the board. No layer of it places anything, so every chain falls to
 *  it at its highest walked ancestor (`hooks/lib/resolveRootLayer.ts`'s fallback): nothing is ever
 *  outside the board's view. */
export const TRACE_LAYER_ID = '__gx_trace__'
export const TRACE_LAYERS: ViewLayerConfig[] = [{ id: TRACE_LAYER_ID, name: 'Trace', entityTypes: [], order: 0 }]
export const TRACE_PLACEMENT = { unassignedFallbackLayerId: TRACE_LAYER_ID } as const

/** The top of the trace's board: the container its roots are drawn as the children of. */
const TRACE_ROOT = '__gx_trace_top__'
/** Roots drawn at the top, at most: the nearest to the focus first. */
export const TRACE_TOP = 200
/** At or beyond this depth a direction is unlimited (as `traceViewModel`'s). */
const UNLIMITED_DEPTH = 25

export interface TraceFrameOptions {
  /** What the trace has open (`useTraceOverlay`'s `traceExpansion`). */
  expanded: ReadonlySet<string>
  /** The trace's own windows: Show more inside a trace never widens the board's. */
  windows: Readonly<Record<string, number>>
  /** The entities traced: their containers stay open whatever the budget, and the windows on the
   *  way to them open as far as them. */
  seeds: readonly string[]
  /** The most cards drawn: past it, the deepest open containers close (their cards stay drawn). */
  drawMax: number
  canContain: (typeId: string) => readonly string[]
  /** Roots drawn at the top (default `TRACE_TOP`). */
  top?: number
}

export interface TraceFrame {
  input: VisibleModelInput
  /** A card's container on the trace's board. */
  parentOf: (id: string) => string | undefined
  /** The trace's roots in the order its top draws them (the first `top`, then its "+N more"). */
  roots: readonly string[]
  /** Open containers the budget closed. */
  closed: number
}

const ORIGIN = { x: 0, y: 0 }
const NONE: ReadonlySet<string> = new Set()
const NO_PAGES = () => false

/** Each card as the board's node, kept per walk node while it holds as many on the lineage. */
const NODES = new WeakMap<object, { kids: number; node: LineageNode }>()
const nodeOf = (card: TraceCard, kids: number): LineageNode => {
  const hit = NODES.get(card.data)
  if (hit && hit.kids === kids && hit.node.id === card.id) return hit.node
  // A card's count is of its children ON THE LINEAGE: a trace pages nothing, so its "+N more"
  // stands only for those its window leaves out.
  const node = {
    id: card.id, type: 'generic', position: ORIGIN,
    data: { ...card.data, urn: card.urn, label: card.label, type: card.type, childCount: kids },
  } as LineageNode
  NODES.set(card.data, { kids, node })
  return node
}

/** The nearest hop anything inside each card reaches (the card itself included), either way. */
function nearestInside(lane: TraceLane): Map<string, number> {
  const nearest = new Map<string, number>()
  const visit = (id: string, path: Set<string>): number => {
    const known = nearest.get(id)
    if (known !== undefined) return known
    if (path.has(id)) return Infinity                     // a containment cycle
    path.add(id)
    let best = lane.cards.get(id)?.hop ?? Infinity
    for (const kid of lane.childrenOf.get(id) ?? []) best = Math.min(best, visit(kid, path))
    path.delete(id)
    nearest.set(id, best)
    return best
  }
  for (const id of lane.cards.keys()) visit(id, new Set())
  return nearest
}

/** The board's input for a trace: its cards, what it has open (within the drawing budget), its own
 *  windows, and the top of its board — the roots nearest the focus, the rest behind a "+N more". */
export function traceFrame(view: TraceView, opts: TraceFrameOptions): TraceFrame {
  const { windows, seeds, drawMax, canContain, top = TRACE_TOP } = opts
  const nodes: LineageNode[] = []
  const nodeIndex = new Map<string, LineageNode>()
  const childrenOf = new Map<string, string[]>()
  const parentEdgeOf = new Map<string, LineageEdge>()
  const parents = new Map<string, string>()
  const kidsOf = (id: string) => childrenOf.get(id) ?? []

  const roots: TraceCard[] = []
  const nearest = new Map<string, number>()
  for (const lane of view.lanes) {
    for (const [id, near] of nearestInside(lane)) nearest.set(id, near)
    for (const card of lane.cards.values()) {
      const kids = lane.childrenOf.get(card.id) ?? []
      const node = nodeOf(card, kids.length)
      nodes.push(node)
      nodeIndex.set(card.id, node)
      if (kids.length > 0) childrenOf.set(card.id, kids)
      if (card.parentId !== null) {
        parents.set(card.id, card.parentId)
        parentEdgeOf.set(card.id, { id: `contains:${card.parentId}>${card.id}`, source: card.parentId, target: card.id } as LineageEdge)
      }
    }
    for (const root of lane.roots) roots.push(root)   // a lane can hold more than a spread takes
  }
  const nearer = (a: TraceCard, b: TraceCard) =>
    (nearest.get(a.id) ?? Infinity) - (nearest.get(b.id) ?? Infinity) || serverOrder(a.label, a.id, b.label, b.id)
  const ordered = roots.length > top ? [...roots].sort(nearer) : roots
  const shownRoots = ordered.slice(0, top)
  childrenOf.set(TRACE_ROOT, shownRoots.map((r) => r.id))
  nodeIndex.set(TRACE_ROOT, { id: TRACE_ROOT, type: 'generic', position: ORIGIN, data: { urn: TRACE_ROOT, label: '', type: '' } } as LineageNode)

  // THE BUDGET: level by level from the top, a container stays open while what it draws fits —
  // so past it the deepest close first, nearest the focus kept longest — and the seeds' own
  // containers always stay open, so what was traced is on screen.
  const keep = new Set<string>()
  for (const seed of seeds) {
    for (let id: string | undefined = seed; id !== undefined && !keep.has(id); id = parents.get(id)) keep.add(id)
  }
  const isRows = (id: string) => kidsOf(id).every((k) => kidsOf(k).length === 0)
  // What was traced is always drawn: each window on the way to a seed opens as far as it.
  const shownWindows: Record<string, number> = { ...windows }
  for (const seed of seeds) {
    const seen = new Set([seed])
    for (let kid = seed, p = parents.get(seed); p !== undefined && !seen.has(p); kid = p, p = parents.get(p)) {
      seen.add(p)
      const rows = isRows(p)
      const at = stableOrder(kidsOf(p), nodeIndex).indexOf(kid)
      if (at >= (shownWindows[p] ?? (rows ? WINDOW.rows : WINDOW.frame))) {
        shownWindows[p] = Math.min(rows ? WINDOW.rowsMax : WINDOW.frameMax, at + 1)
      }
    }
  }
  const expanded = new Set<string>()
  let closed = 0
  let drawn = shownRoots.length + (roots.length > shownRoots.length ? 1 : 0)
  let level = shownRoots.map((r) => r.id)
  const placed = new Set(level)
  while (level.length > 0) {
    const open = level.filter((id) => opts.expanded.has(id) && kidsOf(id).length > 0)
    open.sort((a, b) => Number(keep.has(b)) - Number(keep.has(a)) || (nearest.get(a) ?? Infinity) - (nearest.get(b) ?? Infinity))
    const next: string[] = []
    for (const id of open) {
      const kids = kidsOf(id)
      const window = shownWindows[id] ?? (isRows(id) ? WINDOW.rows : WINDOW.frame)
      const shown = Math.min(window, kids.length)
      const cost = shown + (kids.length > shown ? 1 : 0)
      if (!keep.has(id) && drawn + cost > drawMax) { closed += 1; continue }
      expanded.add(id)
      drawn += cost
      // As the board draws them: the window's first, in its order.
      for (const kid of stableOrder(kids, nodeIndex).slice(0, shown)) {
        if (placed.has(kid)) continue                     // a containment cycle
        placed.add(kid)
        next.push(kid)
      }
    }
    level = next
  }

  const containment: ContainmentIndex = { parentEdgeOf, childrenOf }
  return {
    input: {
      nodes, nodeIndex, containment, expanded, windows: shownWindows,
      loading: NONE, failed: NONE, pagerHasMore: NO_PAGES,
      scopeRootId: TRACE_ROOT, canContain,
      frameWindow: WINDOW.frame, rowsWindow: WINDOW.rows,
      windowMax: { frame: WINDOW.frameMax, rows: WINDOW.rowsMax },
      ...(roots.length > shownRoots.length ? { topMore: { hidden: roots.length - shownRoots.length } } : {}),
    },
    parentOf: (id) => parents.get(id),
    roots: ordered.map((r) => r.id),
    closed,
  }
}

/** The trace's lines on its board: its wires where their ends are drawn — a root its top leaves
 *  out on the top's "+N more". */
export function traceFrameLines(view: TraceView, tree: VisibleTree, parentOf: (id: string) => string | undefined, previous?: LineProjection): LineProjection {
  const placer = endPlacer(tree, parentOf)
  const topTile = moreTileId(null)
  return traceLines({
    wires: view.wires,
    placer,
    ...(tree.items.has(topTile) ? { fallback: placer.endAt(topTile, '') } : {}),
    previous,
  })
}

/** The trace's lines, remembered from one frame to the next: lines that come out the same keep
 *  their objects, and lines that all come out the same are the last projection. */
export class TraceLineMemory {
  private last: LineProjection | undefined
  project(view: TraceView, tree: VisibleTree, parentOf: (id: string) => string | undefined): LineProjection {
    this.last = traceFrameLines(view, tree, parentOf, this.last)
    return this.last
  }
  forget() { this.last = undefined }
}

/** Which way the trace looks, and how far. */
export interface TraceSides {
  showUpstream: boolean
  showDownstream: boolean
  depthUp: number
  depthDown: number
}

/** Each drawn card's signed hop: its column on the trace's board. A card stands for everything
 *  inside it, so it sits at the nearest hop reached inside it — by the Lens's rule
 *  (`context-view/lens/focus-layout.ts` `signedHop`): downstream wins a tie, upstream is negative,
 *  the focus side (and what holds it) is 0. Only a side the trace shows counts, within its depth.
 *  A "+N more" takes the nearest hop among the cards it stands for. */
export function cardHops(view: TraceView, tree: VisibleTree, sides: TraceSides): Map<string, number> {
  const within = (hop: number | null, depth: number) => hop !== null && (depth >= UNLIMITED_DEPTH || hop <= depth)
  const near = new Map<string, { up: number | null; down: number | null }>()
  const childrenOf = new Map<string, readonly string[]>()
  const cards = new Map<string, TraceCard>()
  for (const lane of view.lanes) {
    for (const [id, kids] of lane.childrenOf) childrenOf.set(id, kids)
    for (const [id, card] of lane.cards) cards.set(id, card)
  }
  const min = (a: number | null, b: number | null) => (a === null ? b : b === null ? a : Math.min(a, b))
  const hopsOf = (id: string, path: Set<string> = new Set()): { up: number | null; down: number | null } => {
    const known = near.get(id)
    if (known) return known
    const card = cards.get(id)
    let up = card && sides.showUpstream && within(card.hopUp, sides.depthUp) ? card.hopUp : null
    let down = card && sides.showDownstream && within(card.hopDown, sides.depthDown) ? card.hopDown : null
    if (card?.role === 'focus') { up = 0; down = 0 }
    if (!path.has(id)) {
      path.add(id)
      for (const kid of childrenOf.get(id) ?? []) {
        const inside = hopsOf(kid, path)
        up = min(up, inside.up)
        down = min(down, inside.down)
      }
      path.delete(id)
    }
    const out = { up, down }
    near.set(id, out)
    return out
  }
  const signed = ({ up, down }: { up: number | null; down: number | null }) =>
    down !== null && (up === null || down <= up) ? down : up !== null ? -up : 0

  const roots = view.lanes.flatMap((lane) => lane.roots.map((r) => r.id))
  const hops = new Map<string, number>()
  for (const [id, item] of tree.items) {
    if (item.kind === 'entity') hops.set(id, signed(hopsOf(id)))
    else if (item.kind === 'more') {
      const drawn = new Set(item.ownerId === null ? tree.roots : tree.children.get(item.ownerId) ?? [])
      const left = (item.ownerId === null ? roots : childrenOf.get(item.ownerId) ?? []).filter((k) => !drawn.has(k))
      let up: number | null = null
      let down: number | null = null
      for (const kid of left) {
        const inside = hopsOf(kid)
        up = min(up, inside.up)
        down = min(down, inside.down)
      }
      hops.set(id, signed({ up, down }))
    }
  }
  return hops
}
