/**
 * FLOW: lineage first. No container is drawn — an open one gives way to what it draws — and every
 * card on the board sits in one lineage layering: columns left to right, sources first, consumers
 * after. Within a column a container's cards stay together (each card names its containers on its
 * path chip, so a run needs no label); cards no lineage links sit in a grid below. Pure.
 *
 * Lineage lands after cards do. Until it has, every card holds its place from the last settled
 * layout — or takes a sibling's, or the place of the container it came out of (opening), or of the
 * first card that went into it (closing) — so nothing moves twice; once it settles, one fresh
 * layering, one glide.
 */
import type { BoardLine } from '../model/lines'
import type { VisibleTree } from '../model/types'
import type { Size } from './arrange'
import { rowsCardHeight, type BoardLayout, type Box } from './board'
import { orderChildren, type SiblingEdge } from './order'
import type { BoardTokens } from './tokens'

/** Between the cards of one container in a column, and between two containers' runs. */
export const RUN_GAP = 8
export const GROUP_GAP = 24
/** The most columns the grid of unlinked cards takes, and the room above it for its header. */
const GRID_MAX = 6
const GRID_HEAD = 56

export interface FlowItems {
  /** Every card Flow draws, in pre-order: closed cards, rows cards, "+N more" tiles, and open
   *  containers with nothing drawn inside yet (loading, empty, failed). */
  items: string[]
  /** Each card's run: the open container it is drawn out of (null: the top of the board). */
  groupOf: Map<string, string | null>
}

export function flowItems(tree: VisibleTree): FlowItems {
  const items: string[] = []
  const groupOf = new Map<string, string | null>()
  const visit = (id: string, group: string | null) => {
    const item = tree.items.get(id)
    // Flow draws no containers: a child two of them hold is drawn once, with its path — never an
    // alias.
    if (!item || item.kind === 'row' || item.kind === 'skeleton' || item.kind === 'alias') return
    const kids = tree.children.get(id) ?? []
    // An open container gives way to what it draws — once it draws an entity, not just skeletons.
    if (item.kind === 'entity' && kids.some((k) => tree.items.get(k)?.kind === 'entity')) {
      for (const k of kids) visit(k, id)
      return
    }
    items.push(id)
    groupOf.set(id, group)
  }
  for (const id of tree.roots) visit(id, null)
  return { items, groupOf }
}

/** The lineage between Flow's cards: one link per pair of cards a line joins, as heavy as its
 *  lines. */
export function flowEdges(lines: readonly BoardLine[], items: ReadonlySet<string>): SiblingEdge[] {
  const byPair = new Map<string, SiblingEdge>()
  for (const l of lines) {
    const s = l.source.node
    const t = l.target.node
    if (s === t || !items.has(s) || !items.has(t)) continue
    const key = `${s}>${t}`
    byPair.set(key, { source: s, target: t, weight: (byPair.get(key)?.weight ?? 0) + l.weight })
  }
  return [...byPair.values()]
}

/** Where a card sat: its column (negative: a column of the unlinked grid), its height in it, and
 *  the open containers it was drawn out of. */
interface Place { column: number; y: number; path: readonly string[] }

/** The last settled layout's places, kept between layouts. */
export class FlowMemory {
  private places = new Map<string, Place>()
  get size() { return this.places.size }
  get(id: string): Place | undefined { return this.places.get(id) }
  entries(): IterableIterator<[string, Place]> { return this.places.entries() }
  remember(places: ReadonlyMap<string, Place>) { this.places = new Map(places) }
  forget() { this.places.clear() }
}

export interface FlowOptions {
  tree: VisibleTree
  tokens: BoardTokens
  /** The lineage between the cards (`flowEdges`), as the board's order memory hands it on. */
  edges: readonly SiblingEdge[]
  memory: FlowMemory
  /** The board's lineage has landed. */
  settled: boolean
  /** A trace's columns: each card's signed hop (upstream negative, the focus 0, downstream
   *  positive). Given, the cards stand in their hops' columns, nearest upstream on the left — no
   *  layering and no grid, and the memory is neither read nor written: a trace never moves the
   *  places the board keeps for itself. */
  columnOf?: (id: string) => number
}

/** What a Flow column is called: where the lineage starts, each stage after it, where it ends —
 *  `index` -1: the grid of the cards no lineage links. */
export function flowColumnTitle(index: number, columns: number): string {
  if (index < 0) return 'No lineage on the board'
  if (columns === 1) return 'Lineage'
  if (index === 0) return 'Sources'
  if (index === columns - 1) return 'Consumers'
  return `Stage ${index + 1}`
}

/** What a trace's hop column is called: the focus, or how far upstream or downstream it is. */
export function traceColumnTitle(hop: number): string {
  return hop === 0 ? 'Focus' : hop < 0 ? `${-hop} up` : `${hop} down`
}

/** A column of Flow (or its grid of the unlinked): where it stands and how many cards it holds — in
 *  a trace, at which hop. */
export interface FlowColumnBox { x: number; w: number; count: number; hop?: number }

export interface FlowLayout extends BoardLayout {
  /** Each card's run (`FlowItems.groupOf`). */
  groups: ReadonlyMap<string, string | null>
  /** The lineage's columns, left to right — sources first. */
  columns: FlowColumnBox[]
  /** The grid of cards no lineage links, below the columns (and where it starts). */
  grid?: FlowColumnBox & { y: number }
}

export function layoutFlow({ tree, tokens: t, edges, memory, settled, columnOf }: FlowOptions): FlowLayout {
  const started = performance.now()
  const { items, groupOf } = flowItems(tree)
  const sizeOf = (id: string): Size => {
    const item = tree.items.get(id)
    if (item?.kind === 'more') return { w: t.cardW, h: t.moreH }
    if (item?.kind === 'entity' && item.display === 'rows') return { w: t.cardW, h: rowsCardHeight(item, t) }
    return { w: t.cardW, h: t.cardH }
  }
  const pathOf = (id: string): string[] => {
    const path: string[] = []
    for (let p = tree.items.get(id)?.parentId ?? null; p != null; p = tree.items.get(p)?.parentId ?? null) path.unshift(p)
    return path
  }

  const hops = columnOf ? byHop(items, groupOf, columnOf, tree) : null
  const { columns, grid } = hops
    ?? (!settled && memory.size > 0 ? held(items, groupOf, pathOf, memory) : layered(items, groupOf, edges, tree))

  const boxes = new Map<string, Box>()
  const places = new Map<string, Place>()
  const columnBoxes: FlowColumnBox[] = []
  let x = 0
  let blockH = 0
  columns.forEach((column, c) => {
    columnBoxes.push({ x, w: t.cardW, count: column.length, ...(hops ? { hop: hops.hops[c] } : {}) })
    let y = 0
    column.forEach((id, i) => {
      if (i > 0) y += groupOf.get(id) === groupOf.get(column[i - 1]) ? RUN_GAP : GROUP_GAP
      const s = sizeOf(id)
      boxes.set(id, { x, y, w: s.w, h: s.h })
      places.set(id, { column: c, y, path: pathOf(id) })
      y += s.h
    })
    blockH = Math.max(blockH, y)
    x += t.cardW + t.gapFlow
  })
  const blockW = columns.length > 0 ? x - t.gapFlow : 0

  // The unlinked, below: filled column by column, so a container's cards stay one under another.
  // Room above the grid for its header (chrome/FlowHeaders.tsx).
  const top = columns.length > 0 ? blockH + t.gapComponent * 2 + GRID_HEAD : 0
  let gridW = 0
  let gridH = 0
  grid.forEach((column, g) => {
    const gx = g * (t.cardW + t.gapCross * 2)
    let y = top
    column.forEach((id, i) => {
      if (i > 0) y += groupOf.get(id) === groupOf.get(column[i - 1]) ? RUN_GAP : GROUP_GAP
      const s = sizeOf(id)
      boxes.set(id, { x: gx, y, w: s.w, h: s.h })
      places.set(id, { column: -1 - g, y: y - top, path: pathOf(id) })
      y += s.h
    })
    gridW = gx + t.cardW
    gridH = Math.max(gridH, y)
  })

  if (settled && !hops) memory.remember(places)
  const unlinked = grid.reduce((sum, column) => sum + column.length, 0)
  return {
    boxes,
    absolute: boxes,
    width: Math.max(blockW, gridW),
    height: Math.max(blockH, gridH),
    groups: groupOf,
    columns: columnBoxes,
    ...(unlinked > 0 ? { grid: { x: 0, y: top, w: gridW, count: unlinked } } : {}),
    elapsedMs: performance.now() - started,
  }
}

/** A fresh layering: the lineage's layers as columns (every linked group's layer c in column c),
 *  each container's cards kept together in a column, the unlinked in a grid. */
function layered(items: readonly string[], groupOf: ReadonlyMap<string, string | null>, edges: readonly SiblingEdge[], tree: VisibleTree) {
  const order = orderChildren(items, edges)
  const depth = Math.max(0, ...order.components.map((c) => c.length))
  const columns: string[][] = Array.from({ length: depth }, () => [])
  for (const component of order.components) component.forEach((layer, c) => columns[c].push(...layer))
  return {
    columns: columns.map((column) => runsTogether(column, groupOf, tree)),
    grid: gridOf(order.isolated, columns.length),
  }
}

/** A trace's hop columns, left to right: each column's cards in board order, each container's
 *  cards together. */
function byHop(items: readonly string[], groupOf: ReadonlyMap<string, string | null>, columnOf: (id: string) => number, tree: VisibleTree) {
  const buckets = new Map<number, string[]>()
  for (const id of items) {
    const hop = columnOf(id)
    const bucket = buckets.get(hop)
    if (bucket) bucket.push(id)
    else buckets.set(hop, [id])
  }
  const hops = [...buckets.keys()].sort((a, b) => a - b)
  return { columns: hops.map((hop) => runsTogether(buckets.get(hop)!, groupOf, tree)), grid: [] as string[][], hops }
}

/** A column with each container's cards together: runs in the order of their cards' mean place,
 *  cards in their own order, a "+N more" last in its run. */
function runsTogether(column: readonly string[], groupOf: ReadonlyMap<string, string | null>, tree: VisibleTree): string[] {
  const at = new Map(column.map((id, i) => [id, i]))
  const runs = new Map<string | null, string[]>()
  for (const id of column) {
    const g = groupOf.get(id) ?? null
    const run = runs.get(g)
    if (run) run.push(id)
    else runs.set(g, [id])
  }
  const mean = (run: readonly string[]) => run.reduce((sum, id) => sum + at.get(id)!, 0) / run.length
  const isMore = (id: string) => tree.items.get(id)?.kind === 'more'
  return [...runs.values()]
    .sort((a, b) => mean(a) - mean(b) || at.get(a[0])! - at.get(b[0])!)
    .flatMap((run) => [...run.filter((id) => !isMore(id)), ...run.filter(isMore)])
}

/** The unlinked cards as grid columns, filled top to bottom then left to right. */
function gridOf(cards: readonly string[], lineageColumns: number): string[][] {
  if (cards.length === 0) return []
  const n = Math.min(GRID_MAX, Math.max(1, lineageColumns), cards.length)
  const rows = Math.ceil(cards.length / n)
  const out: string[][] = []
  for (let i = 0; i < cards.length; i += rows) out.push(cards.slice(i, i + rows))
  return out
}

/** While lineage lands: every card where it was — or beside a sibling that was, or where the
 *  container it came out of was, or where the first card that went into it was. New cards with
 *  none of those go to the grid. */
function held(
  items: readonly string[],
  groupOf: ReadonlyMap<string, string | null>,
  pathOf: (id: string) => string[],
  memory: FlowMemory,
) {
  const order = new Map(items.map((id, i) => [id, i]))
  const placeOf = (id: string): { column: number; y: number } | undefined => {
    const own = memory.get(id)
    if (own) return own
    const group = groupOf.get(id) ?? null
    for (const other of items) {
      if (other === id || (groupOf.get(other) ?? null) !== group) continue
      const p = memory.get(other)
      if (p) return { column: p.column, y: p.y + 0.5 }
    }
    // Opened: where the container it came out of was a card.
    const path = pathOf(id)
    for (let i = path.length - 1; i >= 0; i--) {
      const p = memory.get(path[i])
      if (p) return { column: p.column, y: p.y + 0.25 }
    }
    // Closed: where the first card drawn out of it was.
    let first: Place | undefined
    for (const [, p] of memory.entries()) {
      if (p.path.includes(id) && (!first || p.column < first.column || (p.column === first.column && p.y < first.y))) first = p
    }
    return first
  }
  const byColumn = new Map<number, { id: string; y: number }[]>()
  const fresh: string[] = []
  for (const id of items) {
    const p = placeOf(id)
    if (!p) { fresh.push(id); continue }
    const list = byColumn.get(p.column) ?? []
    list.push({ id, y: p.y })
    byColumn.set(p.column, list)
  }
  const sorted = (column: number) => (byColumn.get(column) ?? [])
    .sort((a, b) => a.y - b.y || order.get(a.id)! - order.get(b.id)!)
    .map((e) => e.id)
  const lineage = [...byColumn.keys()].filter((c) => c >= 0)
  const gridKeys = [...byColumn.keys()].filter((c) => c < 0).sort((a, b) => b - a)
  const columns = Array.from({ length: lineage.length ? Math.max(...lineage) + 1 : 0 }, (_, c) => sorted(c))
  const grid = gridKeys.map(sorted)
  if (fresh.length > 0) {
    if (grid.length > 0) grid[grid.length - 1].push(...fresh)
    else grid.push(fresh)
  }
  return { columns: columns.filter((c) => c.length > 0), grid }
}
