/**
 * Laying out the board. Pure, synchronous and deterministic: the same visible tree, sizes and
 * links give the same positions, and nothing is measured from the DOM.
 *
 * NESTED: bottom-up. A closed entity is a card; an open one is a frame sized to hold its children,
 * which are placed inside it (positions relative to the frame, as React Flow's sub-flows want);
 * an open one whose children are all leaves is a card listing them as rows.
 *
 * TREE: a tidy tree. Every entity is a card (or a rows card); an open one's children sit in a row
 * below it — wrapping past `TREE_WRAP` — centred under it, joined by structure lines.
 *
 * Each container's arrangement is cached on what decides it (its children, their sizes, the links
 * between them, the direction and the geometry), so opening one container re-arranges only the
 * containers that hold it.
 */
import type { FlowDirection, VisibleEntity, VisibleItem, VisibleTree } from '../model/types'
import { arrange, type Point, type Size } from './arrange'
import { orderChildren, type ChildOrder, type SiblingEdge } from './order'
import { tokensKey, type BoardTokens } from './tokens'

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
}

export interface LayoutOptions {
  tree: VisibleTree
  tokens: BoardTokens
  direction: FlowDirection
  /** The lineage to order a container's children by (null = the top of the board). */
  siblingEdges?: (containerId: string | null, kids: readonly string[]) => readonly SiblingEdge[]
  /** Kept across layouts: what each container was arranged from, and how. */
  cache?: LayoutCache
}

/** Children per row under an open card in the tree arrangement. */
export const TREE_WRAP = 8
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
  const { tree, tokens: t, direction, siblingEdges, cache } = opts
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
    const key = `${direction}|${tk}|${kidSizes}|${edgeKey(edges)}`
    return cached(cache, containerId ?? '__top__', key, () => {
      const order: ChildOrder = orderChildren(kids, edges)
      return arrange(order, sizeOf, direction, gaps, card)
    })
  }

  const frameSize = (id: string): Size => {
    const kids = tree.children.get(id) ?? []
    if (kids.length === 0) {
      // Open and nothing drawn inside: room for one line saying so (empty, or failed).
      return { w: t.cardW + 2 * t.framePad, h: t.frameHeader + t.cardH + 2 * t.framePad }
    }
    const arranged = arrangeChildren(id, kids)
    for (const k of kids) {
      const p = arranged.positions.get(k)!
      const s = sizeOf(k)
      boxes.set(k, { x: t.framePad + p.x, y: t.frameHeader + t.framePad + p.y, w: s.w, h: s.h })
    }
    return {
      w: Math.max(t.cardW + 2 * t.framePad, arranged.width + 2 * t.framePad),
      h: t.frameHeader + arranged.height + 2 * t.framePad,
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
  const { tree, tokens: t, direction } = opts
  const lr = direction === 'LR'
  const boxes = new Map<string, Box>()
  const card: Size = { w: t.cardW, h: t.cardH }

  const nodeSize = (item: VisibleItem | undefined): Size => {
    if (item?.kind === 'more') return { w: t.cardW, h: t.moreH }
    if (item?.kind === 'entity' && item.display === 'rows') return { w: t.cardW, h: rowsCardHeight(item, t) }
    return card
  }
  // Along the axis children hang from their parent (down for TB, right for LR) and across it.
  const along = (s: Size) => (lr ? s.w : s.h)
  const across = (s: Size) => (lr ? s.h : s.w)

  interface Extent { across: number; along: number }
  const extents = new Map<string, Extent>()
  const rowsOf = (kids: readonly string[]) => {
    const rows: string[][] = []
    for (let i = 0; i < kids.length; i += TREE_WRAP) rows.push(kids.slice(i, i + TREE_WRAP))
    return rows
  }
  const measure = (id: string): Extent => {
    const own = nodeSize(tree.items.get(id))
    const kids = tree.children.get(id) ?? []
    if (kids.length === 0) {
      const e = { across: across(own), along: along(own) }
      extents.set(id, e)
      return e
    }
    let blockAcross = 0
    let blockAlong = 0
    for (const row of rowsOf(kids)) {
      const ex = row.map(measure)
      blockAcross = Math.max(blockAcross, ex.reduce((s, e) => s + e.across, 0) + t.gapCross * 2 * (row.length - 1))
      blockAlong += Math.max(...ex.map((e) => e.along)) + t.levelGap
    }
    const e = { across: Math.max(across(own), blockAcross), along: along(own) + t.levelGap + blockAlong - t.levelGap }
    extents.set(id, e)
    return e
  }
  const placeAt = (id: string, a: number, b: number) => {
    // a: across-axis start of this subtree's extent; b: along-axis start.
    const own = nodeSize(tree.items.get(id))
    const ext = extents.get(id)!
    const nodeAcross = a + (ext.across - across(own)) / 2
    boxes.set(id, lr ? { x: b, y: nodeAcross, w: own.w, h: own.h } : { x: nodeAcross, y: b, w: own.w, h: own.h })
    const kids = tree.children.get(id) ?? []
    let rowAlong = b + along(own) + t.levelGap
    for (const row of rowsOf(kids)) {
      const width = row.reduce((s, k) => s + extents.get(k)!.across, 0) + t.gapCross * 2 * (row.length - 1)
      let cursor = a + (ext.across - width) / 2
      for (const k of row) {
        placeAt(k, cursor, rowAlong)
        cursor += extents.get(k)!.across + t.gapCross * 2
      }
      rowAlong += Math.max(...row.map((k) => extents.get(k)!.along)) + t.levelGap
    }
  }

  // The top of the board: subtrees side by side, wrapping into bands no wider than the widest
  // subtree (or a roughly square board, when they are all small) — a wide open subtree gets a band
  // to itself rather than stretching one with every closed card beside it.
  const roots = tree.roots
  roots.forEach(measure)
  const gap = t.gapComponent * 2
  const widest = Math.max(0, ...roots.map((id) => extents.get(id)!.across))
  const area = roots.reduce((sum, id) => sum + extents.get(id)!.across * extents.get(id)!.along, 0)
  const bandMax = Math.max(widest, Math.sqrt(area * 1.6))
  const bands: string[][] = []
  let used = 0
  for (const id of roots) {
    const w = extents.get(id)!.across
    if (bands.length === 0 || (used > 0 && used + gap + w > bandMax)) { bands.push([]); used = 0 }
    bands[bands.length - 1].push(id)
    used += (used > 0 ? gap : 0) + w
  }
  let bandAlong = 0
  let width = 0
  let height = 0
  for (const band of bands) {
    let cursor = 0
    for (const id of band) {
      placeAt(id, cursor, bandAlong)
      cursor += extents.get(id)!.across + gap
    }
    const bandAlongExtent = Math.max(...band.map((id) => extents.get(id)!.along))
    const bandAcross = cursor - gap
    if (lr) { height = Math.max(height, bandAcross); width = bandAlong + bandAlongExtent }
    else { width = Math.max(width, bandAcross); height = bandAlong + bandAlongExtent }
    bandAlong += bandAlongExtent + t.levelGap * 2
  }
  return { boxes, absolute: boxes, width, height }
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
