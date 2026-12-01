/**
 * Laying out the board. Pure, synchronous and deterministic: the same visible tree, sizes and
 * links give the same positions, and nothing is measured from the DOM.
 *
 * NESTED: bottom-up. A closed entity is a card; an open one is a frame sized to hold its children,
 * which are placed inside it (positions relative to the frame, as React Flow's sub-flows want);
 * an open one whose children are all leaves is a card listing them as rows.
 *
 * TREE: top down, in lanes. Every entity is a card (or a rows card), siblings in their lineage's
 * order, sources first. An open one with something under it stands in its parent's row, what it holds hanging beneath it, and it is centred over
 * that; its other siblings stack in columns of up to `STACK_MAX` on a spine. Every card of one depth
 * sits in that depth's lane, as tall as the tallest thing in it — so below an open card its lane is
 * empty, and the line down to what it holds crosses nothing.
 *
 * Each container's arrangement is cached on what decides it (its children, their sizes, the links
 * between them, the cards moved by hand, the direction and the geometry), so opening one container
 * re-arranges only the containers that hold it.
 *
 * Cards moved by hand (pins, nested only) keep their place inside what holds them; the rest keep
 * their arranged place unless a moved card is in the way, then step down past it — nothing ever
 * overlaps, and a frame grows to hold what was moved.
 */
import type { FlowDirection, VisibleEntity, VisibleTree } from '../model/types'
import { pinKey, type Pins } from '../state/explorerStore'
import { arrange, type Arranged, type Point, type Size } from './arrange'
import { orderChildren, type ChildOrder, type SiblingEdge } from './order'
import { frameChrome, tokensKey, type BoardTokens } from './tokens'

export interface Box { x: number; y: number; w: number; h: number }

export interface BoardLayout {
  /** Every drawn item that is a node on the board (not rows) → its box, relative to the frame it
   *  sits in (nested) or to the board. */
  boxes: Map<string, Box>
  /** How long laying out took (ms) — the harness holds it to a budget. */
  elapsedMs?: number
  /** The same boxes in board coordinates. */
  absolute: Map<string, Box>
  /** The board's extent. */
  width: number
  height: number
  /** Tree: what hangs from each open card (null: the top of the board), and each depth's lane. */
  segments?: ReadonlyMap<string | null, readonly TreeSegment[]>
  lanes?: readonly TreeLane[]
  /** Tree: each open card's span — the width of what hangs from it (lines pass beside it). */
  extents?: ReadonlyMap<string, { x0: number; x1: number }>
}

/** Tree: a parent's children in order — an open child stands alone, its subtree beneath it; each
 *  run of the others stacks into columns of up to STACK_MAX on a spine. */
export type TreeSegment =
  | { kind: 'branch'; id: string }
  | { kind: 'stack'; columns: readonly (readonly string[])[] }

/** Tree: the band every card of one depth sits in. */
export interface TreeLane { depth: number; y: number; h: number }

export interface LayoutOptions {
  tree: VisibleTree
  tokens: BoardTokens
  direction: FlowDirection
  /** The lineage to order a container's children by (null = the top of the board). */
  siblingEdges?: (containerId: string | null, kids: readonly string[]) => readonly SiblingEdge[]
  /** Kept across layouts: what each container was arranged from, and how. */
  cache?: LayoutCache
  /** Cards moved by hand: where each sits inside what holds it (`pinKey`), in its content's
   *  coordinates (nested only). */
  pins?: Pins
  /** Focused inside a container: the container the top of the board stands in (for its pins). */
  scopeRootId?: string | null
}

/** Tree: the most cards a stack holds in one column, the space between them, and how far right
 *  of its spine they sit. */
export const STACK_MAX = 4
export const STACK_GAP = 10
export const STACK_INSET = 16
const NO_EDGES: readonly SiblingEdge[] = []

interface CacheEntry { key: string; positions: Map<string, Point>; width: number; height: number }
export type LayoutCache = Map<string, CacheEntry>
export const newLayoutCache = (): LayoutCache => new Map()

/** A rows card's height: its header, its rows (or skeleton rows while it loads), and a footer
 *  when it holds more than it lists or could not load. */
export function rowsCardHeight(entity: VisibleEntity, t: BoardTokens): number {
  const rows = entity.rows.length > 0 ? entity.rows.length : entity.loading ? 3 : entity.failed || entity.empty ? 1 : 0
  const footer = entity.hiddenChildren == null || entity.hiddenChildren > 0 || entity.failed ? t.rowsFooter : 0
  return t.cardH + rows * t.rowH + footer + 6
}

const edgeKey = (edges: readonly SiblingEdge[]) =>
  edges.map((e) => `${e.source}>${e.target}`).sort().join(',')

interface Placed { x: number; y: number; w: number; h: number }
const clash = (a: Placed, b: Placed, gap: number) =>
  a.x < b.x + b.w + gap && b.x < a.x + a.w + gap && a.y < b.y + b.h + gap && b.y < a.y + a.h + gap

/** Moved cards where they were put (never above or left of the content; the most recently moved
 *  first, so it wins a clash); every other card where it was arranged — each stepping down past
 *  whatever is in its way. */
export function applyPins(
  arranged: Arranged,
  kids: readonly string[],
  pinOf: (id: string) => Point | undefined,
  sizeOf: (id: string) => Size,
  gap: number,
  /** How recently a card was moved (higher: more recently). */
  recency: (id: string) => number = () => 0,
): Arranged {
  if (!kids.some((k) => pinOf(k))) return arranged
  const placed: Placed[] = []
  const positions = new Map<string, Point>()
  const settle = (box: Placed) => {
    for (let moved = true; moved;) {
      moved = false
      for (const o of placed) {
        if (clash(box, o, gap)) { box = { ...box, y: o.y + o.h + gap }; moved = true }
      }
    }
    placed.push(box)
    return box
  }
  for (const k of kids.filter((id) => pinOf(id)).sort((a, b) => recency(b) - recency(a))) {
    const p = pinOf(k)!
    const s = sizeOf(k)
    const box = settle({ x: Math.max(0, p.x), y: Math.max(0, p.y), w: s.w, h: s.h })
    positions.set(k, { x: box.x, y: box.y })
  }
  for (const k of kids) {
    if (pinOf(k)) continue
    const a = arranged.positions.get(k)!
    const s = sizeOf(k)
    const box = settle({ x: a.x, y: a.y, w: s.w, h: s.h })
    positions.set(k, { x: box.x, y: box.y })
  }
  let width = 0
  let height = 0
  for (const b of placed) {
    width = Math.max(width, b.x + b.w)
    height = Math.max(height, b.y + b.h)
  }
  return { positions, width, height }
}

function cached(
  cache: LayoutCache | undefined,
  containerId: string,
  key: string,
  compute: () => { positions: Map<string, Point>; width: number; height: number },
) {
  const hit = cache?.get(containerId)
  if (hit && hit.key === key) return hit
  const fresh = { key, ...compute() }
  cache?.set(containerId, fresh)
  return fresh
}

export function layoutNested(opts: LayoutOptions): BoardLayout {
  const { tree, tokens: t, direction, siblingEdges, cache, pins, scopeRootId } = opts
  const pinRank = new Map(Object.keys(pins ?? {}).map((key, i) => [key, i]))
  const tk = tokensKey(t)
  const boxes = new Map<string, Box>()
  const sizes = new Map<string, Size>()
  const card: Size = { w: t.cardW, h: t.cardH }
  const gaps = { flow: t.gapFlow, cross: t.gapCross, component: t.gapComponent }

  const sizeOf = (id: string): Size => {
    const known = sizes.get(id)
    if (known) return known
    const item = tree.items.get(id)
    let size: Size = card
    if (item?.kind === 'more') size = { w: t.cardW, h: t.moreH }
    else if (item?.kind === 'entity') {
      if (item.display === 'rows') size = { w: t.cardW, h: rowsCardHeight(item, t) }
      else if (item.display === 'frame') size = frameSize(id)
    }
    sizes.set(id, size)
    return size
  }

  /** Arrange a container's children; returns their positions (relative to its content origin). */
  const arrangeChildren = (containerId: string | null, kids: readonly string[]) => {
    const edges = siblingEdges?.(containerId, kids) ?? NO_EDGES
    const kidSizes = kids.map((k) => { const s = sizeOf(k); return `${k}:${s.w}x${s.h}` }).join('|')
    const holder = containerId ?? scopeRootId ?? null
    // What a pass-through holds is its island: moved by hand, the island moves the whole chain.
    const container = containerId ? tree.items.get(containerId) : undefined
    const pinned = container?.kind === 'entity' && container.passThrough ? undefined : pins
    const pinOf = (k: string) => pinned?.[pinKey(holder, k)]
    const moved = kids.map((k) => { const p = pinOf(k); return p ? `${k}@${p.x},${p.y}` : '' }).join('|')
    const key = `${direction}|${tk}|${kidSizes}|${edgeKey(edges)}|${moved}`
    return cached(cache, containerId ?? '__top__', key, () => {
      const order: ChildOrder = orderChildren(kids, edges)
      return applyPins(arrange(order, sizeOf, direction, gaps, card), kids, pinOf, sizeOf, t.gapCross,
        (k) => pinRank.get(pinKey(holder, k)) ?? -1)
    })
  }

  const frameSize = (id: string): Size => {
    const kids = tree.children.get(id) ?? []
    const { header, pad } = frameChrome(tree.items.get(id) as VisibleEntity, t)
    if (kids.length === 0) {
      // Open and nothing drawn inside: room for one line saying so (empty, or failed).
      return { w: t.cardW + 2 * pad, h: header + t.cardH + 2 * pad }
    }
    const arranged = arrangeChildren(id, kids)
    for (const k of kids) {
      const p = arranged.positions.get(k)!
      const s = sizeOf(k)
      boxes.set(k, { x: pad + p.x, y: header + pad + p.y, w: s.w, h: s.h })
    }
    return {
      w: Math.max(t.cardW + 2 * pad, arranged.width + 2 * pad),
      h: header + arranged.height + 2 * pad,
    }
  }

  const top = arrangeChildren(null, tree.roots)
  for (const id of tree.roots) {
    const p = top.positions.get(id)!
    const s = sizeOf(id)
    boxes.set(id, { x: p.x, y: p.y, w: s.w, h: s.h })
  }

  // Board coordinates: each box plus the boxes that hold it.
  const absolute = new Map<string, Box>()
  const toAbsolute = (id: string, ox: number, oy: number) => {
    const b = boxes.get(id)
    if (!b) return
    const abs = { x: ox + b.x, y: oy + b.y, w: b.w, h: b.h }
    absolute.set(id, abs)
    for (const k of tree.children.get(id) ?? []) toAbsolute(k, abs.x, abs.y)
  }
  for (const id of tree.roots) toAbsolute(id, 0, 0)
  pruneCache(cache, tree)
  return { boxes, absolute, width: top.width, height: top.height }
}

export function layoutTree(opts: LayoutOptions): BoardLayout {
  const { tree, tokens: t } = opts
  const boxes = new Map<string, Box>()
  const card: Size = { w: t.cardW, h: t.cardH }
  const sizeOf = (id: string): Size => {
    const item = tree.items.get(id)
    if (item?.kind === 'more') return { w: t.cardW, h: t.moreH }
    if (item?.kind === 'entity' && item.display === 'rows') return { w: t.cardW, h: rowsCardHeight(item, t) }
    return card
  }
  const kidsOf = (id: string) => tree.children.get(id) ?? []
  // An open card with something drawn under it hangs its subtree; anything else stacks.
  const hangs = (id: string) => tree.items.get(id)?.kind === 'entity' && kidsOf(id).length > 0

  // A parent's children in their lineage's order, sources first (as in Islands, and held there by
  // the same order memory); its "+N more" tile and skeletons last.
  const orderedKids = (parent: string | null): string[] => {
    const kids = parent == null ? tree.roots : kidsOf(parent)
    const order = orderChildren(kids, opts.siblingEdges?.(parent, kids) ?? NO_EDGES)
    const all = [...order.components.flat(2), ...order.isolated]
    const isEntity = (id: string) => tree.items.get(id)?.kind === 'entity'
    return [...all.filter(isEntity), ...all.filter((id) => !isEntity(id))]
  }

  const segmentsMemo = new Map<string | null, TreeSegment[]>()
  const segmentsOf = (parent: string | null): TreeSegment[] => {
    const known = segmentsMemo.get(parent)
    if (known) return known
    const out: TreeSegment[] = []
    let run: string[] = []
    const flush = () => {
      if (run.length === 0) return
      const columns: string[][] = []
      for (let i = 0; i < run.length; i += STACK_MAX) columns.push(run.slice(i, i + STACK_MAX))
      out.push({ kind: 'stack', columns })
      run = []
    }
    for (const id of orderedKids(parent)) {
      if (hangs(id)) { flush(); out.push({ kind: 'branch', id }) } else run.push(id)
    }
    flush()
    segmentsMemo.set(parent, out)
    return out
  }

  const columnW = (column: readonly string[]) => STACK_INSET + Math.max(...column.map((id) => sizeOf(id).w))
  const columnH = (column: readonly string[]) => column.reduce((sum, id) => sum + sizeOf(id).h, 0) + (column.length - 1) * STACK_GAP
  const segmentGap = t.gapCross * 2
  const widths = new Map<string, number>()
  const segmentW = (seg: TreeSegment): number => {
    if (seg.kind === 'branch') return subtreeW(seg.id)
    return seg.columns.reduce((sum, c) => sum + columnW(c), 0) + (seg.columns.length - 1) * t.gapCross
  }
  const rowW = (segs: readonly TreeSegment[]) =>
    segs.reduce((sum, seg) => sum + segmentW(seg), 0) + Math.max(0, segs.length - 1) * segmentGap
  function subtreeW(id: string): number {
    const known = widths.get(id)
    if (known !== undefined) return known
    const w = Math.max(sizeOf(id).w, rowW(segmentsOf(id)))
    widths.set(id, w)
    return w
  }

  // Each depth's lane is as tall as the tallest thing in it: a hanging card, or a stack.
  const laneH: number[] = []
  const measure = (segs: readonly TreeSegment[], depth: number) => {
    for (const seg of segs) {
      const h = seg.kind === 'branch' ? sizeOf(seg.id).h : Math.max(...seg.columns.map(columnH))
      laneH[depth] = Math.max(laneH[depth] ?? 0, h)
      if (seg.kind === 'branch') measure(segmentsOf(seg.id), depth + 1)
    }
  }
  const rootSegs = segmentsOf(null)
  measure(rootSegs, 0)
  const laneY: number[] = []
  for (let d = 0; d < laneH.length; d++) laneY[d] = d === 0 ? 0 : laneY[d - 1] + laneH[d - 1] + t.levelGap

  // Top down: each card centred over what hangs from it.
  const extents = new Map<string, { x0: number; x1: number }>()
  const place = (segs: readonly TreeSegment[], depth: number, x0: number) => {
    let x = x0
    for (const seg of segs) {
      const w = segmentW(seg)
      if (seg.kind === 'branch') {
        const s = sizeOf(seg.id)
        boxes.set(seg.id, { x: x + (w - s.w) / 2, y: laneY[depth], w: s.w, h: s.h })
        extents.set(seg.id, { x0: x, x1: x + w })
        const kids = segmentsOf(seg.id)
        place(kids, depth + 1, x + (w - rowW(kids)) / 2)
      } else {
        let cx = x
        for (const column of seg.columns) {
          let y = laneY[depth]
          for (const id of column) {
            const s = sizeOf(id)
            boxes.set(id, { x: cx + STACK_INSET, y, w: s.w, h: s.h })
            y += s.h + STACK_GAP
          }
          cx += columnW(column) + t.gapCross
        }
      }
      x += w + segmentGap
    }
  }
  place(rootSegs, 0, 0)

  const lanes: TreeLane[] = laneH.map((h, depth) => ({ depth, y: laneY[depth], h }))
  const last = lanes.at(-1)
  return {
    boxes,
    absolute: boxes,
    width: rowW(rootSegs),
    height: last ? last.y + last.h : 0,
    segments: segmentsMemo,
    lanes,
    extents,
  }
}

/** Forget containers no longer on the board, so the cache never outgrows it. */
function pruneCache(cache: LayoutCache | undefined, tree: VisibleTree) {
  if (!cache || cache.size <= tree.children.size + 1) return
  for (const key of cache.keys()) {
    if (key !== '__top__' && !tree.children.has(key)) cache.delete(key)
  }
}

/** Lay out the board in its arrangement, timing it. */
export function layoutBoard(arrangement: 'nested' | 'tree', opts: LayoutOptions): BoardLayout {
  const started = performance.now()
  const layout = arrangement === 'nested' ? layoutNested(opts) : layoutTree(opts)
  layout.elapsedMs = performance.now() - started
  return layout
}
