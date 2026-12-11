/**
 * Placing one container's children, given their sizes. Pure.
 *
 * Islands reads each container as an outline (`arrangeOutline`): what is closed in it at a glance,
 * then what the reader opened in it below — each open container a band as wide as what holds it.
 *
 * What is closed: linked siblings as layered columns in the reading direction (sources first), the
 * rest in lanes filled in turn, in their stable order. Left to right, on shelves as wide as what is
 * open below (up to `SHELF_LANES` cards across); top to bottom, each linked group beside the last
 * and the lanes after them, written along a MAIN axis (the reading direction) and a CROSS axis.
 * Lanes and layers are top-aligned, so a card that grows pushes only what comes after it.
 */
import type { FlowDirection } from '../model/types'
import type { ChildOrder } from './order'

export interface Size { w: number; h: number }
export interface Point { x: number; y: number }

export interface ArrangeGaps {
  flow: number
  cross: number
  component: number
}

export interface Arranged {
  positions: Map<string, Point>
  width: number
  height: number
}

/** Top to bottom: rows for n unlinked children, a block about `aspect` times wider than tall. */
function laneCount(n: number, item: Size, aspect = 1.6): number {
  if (n <= 1) return 1
  return Math.max(1, Math.min(n, Math.ceil(Math.sqrt((n * item.w) / (aspect * item.h))), 12))
}

/** What is closed in a container (`skip`: what is open in it, placed apart — the children after it
 *  move up a place). Left to right, on shelves of `width`; top to bottom, each linked group in its
 *  layers (rows, sources at the top) beside the last, then the unlinked in rows filled in turn. */
function arrange(
  order: ChildOrder,
  sizeOf: (id: string) => Size,
  direction: FlowDirection,
  gaps: ArrangeGaps,
  /** Size of a typical child, for choosing lanes (a closed card). */
  typical: Size,
  skip: ((id: string) => boolean) | undefined,
  width: number,
): Arranged {
  if (direction === 'LR') return arrangeShelves(order, sizeOf, gaps, skip, width)
  const keep = (ids: readonly string[]) => (skip ? ids.filter((id) => !skip(id)) : ids)
  const positions = new Map<string, Point>()
  let x = 0
  let height = 0
  /** Rows of cards from `x` down, `gap` apart; how wide they are. */
  const rows = (lines: readonly (readonly string[])[], gap: number): number => {
    let y = 0
    let w = 0
    for (const line of lines) {
      if (line.length === 0) continue
      let lx = x
      for (const id of line) {
        positions.set(id, { x: lx, y })
        lx += sizeOf(id).w + gaps.cross
      }
      w = Math.max(w, lx - gaps.cross - x)
      y += Math.max(...line.map((id) => sizeOf(id).h)) + gap
    }
    height = Math.max(height, y - gap)
    return w
  }
  for (const group of order.components) {
    const layers = group.map(keep).filter((layer) => layer.length > 0)
    if (layers.length > 0) x += rows(layers, gaps.flow) + gaps.component
  }
  const rest = keep(order.isolated)
  if (rest.length > 0) {
    const k = laneCount(rest.length, typical)
    const lanes: string[][] = Array.from({ length: k }, () => [])
    rest.forEach((id, i) => lanes[i % k].push(id))
    x += rows(lanes, gaps.component) + gaps.component
  }
  return { positions, width: Math.max(0, x - gaps.component), height }
}

/** Unlinked closed children, side by side, on an outline's shelves: the estate at a glance in a row
 *  or two above what is open, never a tall column beside nothing. */
export const SHELF_LANES = 6

/** Left to right, as shelves of at most `width` (a block wider than that has a shelf of its own):
 *  each linked group in its layers, then the unlinked in up to `SHELF_LANES` lanes, filled in turn
 *  in reading order — a child that opens leaves no gap: the ones after it move up a place. */
function arrangeShelves(
  order: ChildOrder,
  sizeOf: (id: string) => Size,
  gaps: ArrangeGaps,
  skip: ((id: string) => boolean) | undefined,
  width: number,
): Arranged {
  const keep = (ids: readonly string[]) => (skip ? ids.filter((id) => !skip(id)) : ids)
  interface Block { w: number; h: number; at: Map<string, Point> }
  const blocks: Block[] = []
  const columns = (cols: readonly (readonly string[])[], gap: number): Block | null => {
    const at = new Map<string, Point>()
    let x = 0
    let h = 0
    for (const col of cols) {
      if (col.length === 0) continue
      let y = 0
      for (const id of col) {
        at.set(id, { x, y })
        y += sizeOf(id).h + gaps.cross
      }
      h = Math.max(h, y - gaps.cross)
      x += Math.max(...col.map((id) => sizeOf(id).w)) + gap
    }
    return at.size > 0 ? { w: x - gap, h, at } : null
  }
  for (const group of order.components) {
    const block = columns(group.map(keep), gaps.flow)
    if (block) blocks.push(block)
  }
  const rest = keep(order.isolated)
  const k = Math.max(1, Math.min(rest.length, SHELF_LANES))
  const lanes: string[][] = Array.from({ length: k }, () => [])
  rest.forEach((id, i) => lanes[i % k].push(id))
  const unlinked = columns(lanes, gaps.component)
  if (unlinked) blocks.push(unlinked)

  const positions = new Map<string, Point>()
  let x = 0
  let y = 0
  let shelfH = 0
  let right = 0
  for (const b of blocks) {
    if (x > 0 && x + b.w > width) {
      y += shelfH + gaps.component
      x = 0
      shelfH = 0
    }
    for (const [id, p] of b.at) positions.set(id, { x: x + p.x, y: y + p.y })
    x += b.w + gaps.component
    right = Math.max(right, x - gaps.component)
    shelfH = Math.max(shelfH, b.h)
  }
  return { positions, width: right, height: blocks.length > 0 ? y + shelfH : 0 }
}

export interface Outlined extends Arranged {
  /** Each band's width: its column's, or — in the last column — to the content's right edge. */
  stretch: Map<string, number>
  /** The bands that reach the content's right edge: as what holds them grows wider, so do they. */
  edge: string[]
}

/** About how much wider than tall the open bands sit, together. */
const BAND_ASPECT = 1.6

/**
 * A container's children as an outline: its closed children (cards and the "+N more" tile)
 * arranged as `arrange` does, then what is open in it, in
 * reading order: the tables listing their columns (`opened`: 'rows'), side by side on shelves;
 * then the open containers (`opened`: 'band'), one under another, or in a few columns when there
 * are many (about `BAND_ASPECT` wide together, and at least as many as fill the width of the cards
 * above), each column filled in turn — a band that grows pushes only what is below it in its
 * column. Each band is as wide as its column; the last column's reach the content's right edge.
 */
export function arrangeOutline(
  order: ChildOrder,
  sizeOf: (id: string) => Size,
  direction: FlowDirection,
  gaps: ArrangeGaps,
  typical: Size,
  opened: (id: string) => 'band' | 'rows' | null,
): Outlined {
  const reading = [...order.components.flat(2), ...order.isolated]
  const bands = reading.filter((id) => opened(id) === 'band')
  const tables = reading.filter((id) => opened(id) === 'rows')
  const sizes = bands.map(sizeOf)
  const widest = Math.max(0, ...sizes.map((s) => s.w))
  // What is closed packs as wide as what is open below it — at least a shelf of cards.
  const shelf = Math.max(widest, SHELF_LANES * typical.w + (SHELF_LANES - 1) * gaps.component)
  const isOpen = (id: string) => opened(id) !== null
  const block = arrange(order, sizeOf, direction, gaps, typical, bands.length + tables.length > 0 ? isOpen : undefined, shelf)
  if (bands.length + tables.length === 0) return { ...block, stretch: new Map(), edge: [] }

  // The open tables: side by side below the closed cards, top-aligned, a shelf at a time.
  const positions = new Map(block.positions)
  let y = block.height > 0 ? block.height + gaps.component : 0
  let right = block.width
  if (tables.length > 0) {
    let x = 0
    let shelfH = 0
    for (const id of tables) {
      const s = sizeOf(id)
      if (x > 0 && x + s.w > shelf) {
        y += shelfH + gaps.component
        x = 0
        shelfH = 0
      }
      positions.set(id, { x, y })
      x += s.w + gaps.cross
      right = Math.max(right, x - gaps.cross)
      shelfH = Math.max(shelfH, s.h)
    }
    y += shelfH + gaps.component
  }
  if (bands.length === 0) return { positions, width: right, height: y - gaps.component, stretch: new Map(), edge: [] }

  const avg = {
    w: sizes.reduce((sum, s) => sum + s.w, 0) / sizes.length,
    h: sizes.reduce((sum, s) => sum + s.h, 0) / sizes.length,
  }
  const k = Math.max(1, Math.min(
    bands.length,
    Math.max(
      Math.round(Math.sqrt((BAND_ASPECT * bands.length * avg.h) / avg.w)),
      Math.floor((block.width + gaps.component) / (widest + gaps.component)),
    ),
  ))
  const columns: string[][] = Array.from({ length: k }, () => [])
  bands.forEach((id, i) => columns[i % k].push(id))
  const columnW = columns.map((col) => Math.max(...col.map((id) => sizeOf(id).w)))

  const top = y
  let x = 0
  let bottom = top
  const columnX: number[] = []
  columns.forEach((col, c) => {
    columnX.push(x)
    let y = top
    for (const id of col) {
      positions.set(id, { x, y })
      y += sizeOf(id).h + gaps.component
    }
    bottom = Math.max(bottom, y - gaps.component)
    x += columnW[c] + gaps.component
  })
  const width = Math.max(right, x - gaps.component)
  const stretch = new Map<string, number>()
  columns.forEach((col, c) => {
    const w = c === k - 1 ? width - columnX[c] : columnW[c]
    for (const id of col) stretch.set(id, w)
  })
  return { positions, width, height: bottom, stretch, edge: columns[k - 1] }
}
