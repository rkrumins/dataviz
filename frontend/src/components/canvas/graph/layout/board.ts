/**
 * Laying out the board. Pure, synchronous and deterministic: the same visible tree, sizes and
 * links give the same positions, and nothing is measured from the DOM.
 *
 * NESTED (Islands): bottom-up. A closed entity is a card; an open one is a frame sized to hold its
 * children, which are placed inside it (positions relative to the frame, as React Flow's sub-flows
 * want); an open one whose children are all leaves is a card listing them as rows. Each container
 * reads as an outline: its closed children in their lineage's order, and below them what is open
 * in it, each a band as wide as the container — then, top down, each band as wide as what holds it.
 *
 * TREE: an org chart, top down, in lanes. What an open entity holds hangs in one row beneath it,
 * centred under it, in its lineage's order, sources first: every open child (a summary card, with
 * its own row beneath it), and closed ones up to a few — with something open in the row, the ones
 * nearest it — while the rest fold into one deck at the row's end, with what the window leaves
 * out. What the reader selected or asked to see is never folded. Rows pack as a tidy tree — a
 * subtree as close to its neighbour as their outlines allow at every depth — so a closed card sits
 * right beside an open one. Every card of one depth sits in that depth's lane, as tall as the
 * tallest card in it. With nothing open, the top of the board is a grid: the estate at a glance.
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
import { arrangeOutline, type Arranged, type Outlined, type Point, type Size } from './arrange'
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
  /** Tree: the row hanging below each open card (null: the top of the board); each row's deck;
   *  the deck each folded card is in; and each depth's lane. */
  rows?: ReadonlyMap<string | null, readonly TreeChild[]>
  decks?: ReadonlyMap<string, TreeDeck>
  foldedTo?: ReadonlyMap<string, string>
  lanes?: readonly TreeLane[]
  /** Tree: each open card's span — the width of what hangs from it (lines pass beside it). */
  extents?: ReadonlyMap<string, { x0: number; x1: number }>
}

/** Tree: one place in the row below an open card — an open child with its own row beneath it
 *  ('branch'), a closed card ('card'), or the deck the rest fold into ('deck'). */
export interface TreeChild { id: string; kind: 'branch' | 'card' | 'deck' }

/** Tree: what a row folds away — the loaded children it does not show, and how many more its window
 *  leaves out (null: unknown, more exist). Capped: the window shows all it may (`shown`). `left`:
 *  children a filter left out, which Load more never brings (not counted in `hidden`). `full`: the
 *  board had no room for them. */
export interface TreeDeck {
  id: string
  parent: string | null
  folded: readonly string[]
  hidden: number | null
  capped: boolean
  shown?: number
  left?: number
  full?: boolean
}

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
  /** Tree: entities never folded into a deck (the selection, what the reader asked to see). */
  featured?: ReadonlySet<string>
}

/** Tree: the closed children a row shows with nothing open in it (at the top of the board, and
 *  below), and beside what is open in it — the ones nearest it; the rest fold into the row's deck.
 *  With nothing open at all, the top of the board is a grid this many wide: the estate at a
 *  glance. */
export const ROOT_MAX = 12
export const ROW_MAX = 6
export const DECK_AFTER = 2
export const ROOT_GRID = 6
/** The id of the deck in the row below a card (null: the top of the board). */
export const deckId = (parent: string | null) => `deck:${parent ?? '__top__'}`
const NO_EDGES: readonly SiblingEdge[] = []
const NO_FEATURED: ReadonlySet<string> = new Set()

interface CacheEntry extends Outlined { key: string }
export type LayoutCache = Map<string, CacheEntry>
export const newLayoutCache = (): LayoutCache => new Map()

/** A rows card's height: its header, its rows (or skeleton rows while it loads; one row saying it
 *  is empty, or that no column matches its filter), and a footer when it holds more than it lists
 *  or could not load. */
export function rowsCardHeight(entity: VisibleEntity, t: BoardTokens): number {
  const rows = entity.rows.length > 0 ? entity.rows.length : entity.loading ? 3 : entity.failed || entity.empty || entity.narrowed ? 1 : 0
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
  compute: () => Outlined,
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

  // What is open in a container sits below what is closed in it: a table listing its columns at
  // its own width, an open container (a band) as wide as the container.
  const opened = (id: string) => {
    const item = tree.items.get(id)
    if (item?.kind !== 'entity') return null
    return item.display === 'frame' ? 'band' as const : item.display === 'rows' ? 'rows' as const : null
  }

  /** Arrange a container's children; returns their positions (relative to its content origin). */
  const arrangeChildren = (containerId: string | null, kids: readonly string[]) => {
    const edges = siblingEdges?.(containerId, kids) ?? NO_EDGES
    const kidSizes = kids.map((k) => { const s = sizeOf(k); return `${k}:${s.w}x${s.h}${opened(k)?.[0] ?? ''}` }).join('|')
    const holder = containerId ?? scopeRootId ?? null
    // What a pass-through holds is its island: moved by hand, the island moves the whole chain.
    const container = containerId ? tree.items.get(containerId) : undefined
    const pinned = container?.kind === 'entity' && container.passThrough ? undefined : pins
    const pinOf = (k: string) => pinned?.[pinKey(holder, k)]
    const moved = kids.map((k) => { const p = pinOf(k); return p ? `${k}@${p.x},${p.y}` : '' }).join('|')
    const key = `${direction}|${tk}|${kidSizes}|${edgeKey(edges)}|${moved}`
    return cached(cache, containerId ?? '__top__', key, () => {
      const order: ChildOrder = orderChildren(kids, edges)
      const outline = arrangeOutline(order, sizeOf, direction, gaps, card, opened)
      // Moved by hand: each child keeps its own width — nothing stretches over a card put there.
      if (!kids.some((k) => pinOf(k))) return outline
      return {
        ...applyPins(outline, kids, pinOf, sizeOf, t.gapCross, (k) => pinRank.get(pinKey(holder, k)) ?? -1),
        stretch: new Map(),
        edge: [],
      }
    })
  }
  /** Per container, the bands reaching its right edge (they grow as it does). */
  const edgeOf = new Map<string, readonly string[]>()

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
      boxes.set(k, { x: pad + p.x, y: header + pad + p.y, w: arranged.stretch.get(k) ?? s.w, h: s.h })
    }
    edgeOf.set(id, arranged.edge)
    return {
      w: Math.max(t.cardW + 2 * pad, arranged.width + 2 * pad),
      h: header + arranged.height + 2 * pad,
    }
  }

  const top = arrangeChildren(null, tree.roots)
  for (const id of tree.roots) {
    const p = top.positions.get(id)!
    const s = sizeOf(id)
    boxes.set(id, { x: p.x, y: p.y, w: top.stretch.get(id) ?? s.w, h: s.h })
  }
  // Top down: a band made wider than it needs widens the bands reaching its own right edge.
  const widen = (id: string) => {
    const grew = boxes.get(id)!.w - sizeOf(id).w
    for (const k of grew > 0 ? edgeOf.get(id) ?? [] : []) {
      const b = boxes.get(k)!
      boxes.set(k, { ...b, w: b.w + grew })
    }
    for (const k of tree.children.get(id) ?? []) if (opened(k) === 'band') widen(k)
  }
  for (const id of tree.roots) if (opened(id) === 'band') widen(id)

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
  const featured = opts.featured ?? NO_FEATURED
  const boxes = new Map<string, Box>()
  const entityOf = (id: string) => {
    const item = tree.items.get(id)
    return item?.kind === 'entity' ? item : undefined
  }
  const isOpen = (id: string) => entityOf(id)?.expanded === true
  // An open container drawing what it holds below it: a summary card.
  const isHero = (id: string) => {
    const e = entityOf(id)
    return !!e && e.expanded && e.display === 'frame'
  }
  const sizeOf = (id: string): Size => {
    const item = tree.items.get(id)
    if (item?.kind === 'entity' && item.display === 'rows') return { w: t.cardW, h: rowsCardHeight(item, t) }
    if (isHero(id)) return { w: t.heroW, h: t.heroH }
    return { w: t.cardW, h: t.cardH }
  }
  const kidsOf = (id: string) => tree.children.get(id) ?? []
  // An open card with something drawn under it hangs its row.
  const hangs = (id: string) => !!entityOf(id) && kidsOf(id).length > 0

  // A parent's children in their lineage's order, sources first (as in Islands, and held there by
  // the same order memory); its skeletons and "+N more" last.
  const orderedKids = (parent: string | null): string[] => {
    const kids = parent == null ? tree.roots : kidsOf(parent)
    const order = orderChildren(kids, opts.siblingEdges?.(parent, kids) ?? NO_EDGES)
    const all = [...order.components.flat(2), ...order.isolated]
    return [...all.filter((id) => !!entityOf(id)), ...all.filter((id) => !entityOf(id))]
  }

  const decks = new Map<string, TreeDeck>()
  const foldedTo = new Map<string, string>()
  const rows = new Map<string | null, TreeChild[]>()
  const rowOf = (parent: string | null): TreeChild[] => {
    const known = rows.get(parent)
    if (known) return known
    const kids = orderedKids(parent)
    const opened = kids.filter(isOpen)
    const closed = kids.filter((id) => !!entityOf(id) && !isOpen(id))
    const limit = opened.length > 0 ? DECK_AFTER : parent == null ? ROOT_MAX : ROW_MAX
    let shown: Set<string>
    if (closed.length <= limit) shown = new Set(closed)
    else if (opened.length === 0) shown = new Set(closed.slice(0, limit))
    else {
      // Beside what is open: the closed ones nearest it in the row.
      const at = new Map(kids.map((id, i) => [id, i]))
      const away = (id: string) => Math.min(...opened.map((o) => Math.abs(at.get(id)! - at.get(o)!)))
      shown = new Set([...closed].sort((a, b) => away(a) - away(b) || at.get(a)! - at.get(b)!).slice(0, limit))
    }
    for (const id of closed) if (featured.has(id)) shown.add(id)
    const folded = closed.filter((id) => !shown.has(id))
    const more = kids.map((id) => tree.items.get(id)).find((item) => item?.kind === 'more')
    const row: TreeChild[] = []
    for (const id of kids) {
      const kind = tree.items.get(id)?.kind
      // A child another container draws says so in a card of its own; it never folds away.
      if (kind === 'skeleton' || kind === 'alias') row.push({ id, kind: 'card' })
      else if (kind !== 'entity') continue
      else if (hangs(id)) row.push({ id, kind: 'branch' })
      else if (isOpen(id) || shown.has(id)) row.push({ id, kind: 'card' })
    }
    if (folded.length > 0 || (more?.kind === 'more' && (more.hidden == null || more.hidden > 0))) {
      const id = deckId(parent)
      const m = more?.kind === 'more' ? more : undefined
      const left = m?.left ?? 0
      decks.set(id, {
        id, parent, folded, hidden: !m ? 0 : m.hidden == null ? null : m.hidden - left, capped: !!m?.capped,
        ...(m?.shown != null ? { shown: m.shown } : {}), ...(left > 0 ? { left } : {}), ...(m?.full ? { full: true } : {}),
      })
      for (const f of folded) foldedTo.set(f, id)
      row.push({ id, kind: 'deck' })
    }
    rows.set(parent, row)
    return row
  }

  const gap = t.gapCross * 2
  const top = rowOf(null)
  // Nothing open: the top of the board as a grid — the estate at a glance.
  if (top.length > ROOT_GRID && top.every((c) => c.kind !== 'branch')) {
    const columns = Math.min(ROOT_GRID, top.length)
    const rowsOf = Math.ceil(top.length / columns)
    // As wide as the widest: an open card with nothing below it is a summary card.
    const cellW = Math.max(...top.map((c) => sizeOf(c.id).w))
    const cell = Math.max(...top.map((c) => sizeOf(c.id).h))
    top.forEach((c, i) => {
      const s = sizeOf(c.id)
      boxes.set(c.id, { x: (i % columns) * (cellW + gap), y: Math.floor(i / columns) * (cell + gap), w: s.w, h: s.h })
    })
    const height = rowsOf * cell + (rowsOf - 1) * gap
    return {
      boxes, absolute: boxes, width: columns * cellW + (columns - 1) * gap, height,
      rows, decks, foldedTo, lanes: [{ depth: 0, y: 0, h: height }], extents: new Map(),
    }
  }

  // A tidy tree. Each subtree's shape: where its cards sit (x, from its own card's left), and its
  // contour — its left and right edge at each depth below it. A row packs its children left to
  // right, each as close to the ones before it as their contours allow at every depth — so a closed
  // card sits right beside an open one, whatever hangs below that — and its card is centred over
  // the row.
  interface Shape { at: Map<string, number>; contour: { l: number; r: number }[] }
  const shapes = new Map<string, Shape>()
  const pack = (row: readonly TreeChild[]): Shape & { span: { l: number; r: number } } => {
    const at = new Map<string, number>()
    const acc: { l: number; r: number }[] = []
    let spanL = 0
    let spanR = 0
    row.forEach((c, i) => {
      const shape = shapeOf(c)
      let offset = 0
      if (i > 0) {
        offset = acc[0].r + gap - shape.contour[0].l
        for (let d = 1; d < Math.min(acc.length, shape.contour.length); d++) offset = Math.max(offset, acc[d].r + gap - shape.contour[d].l)
      }
      for (const [id, x] of shape.at) at.set(id, x + offset)
      shape.contour.forEach((k, d) => {
        acc[d] = acc[d] ? { l: Math.min(acc[d].l, k.l + offset), r: Math.max(acc[d].r, k.r + offset) } : { l: k.l + offset, r: k.r + offset }
      })
      if (i === 0) spanL = offset
      spanR = offset + sizeOf(c.id).w
    })
    return { at, contour: acc, span: { l: spanL, r: spanR } }
  }
  function shapeOf(c: TreeChild): Shape {
    const known = shapes.get(c.id)
    if (known) return known
    const s = sizeOf(c.id)
    let shape: Shape
    if (c.kind !== 'branch') {
      shape = { at: new Map([[c.id, 0]]), contour: [{ l: 0, r: s.w }] }
    } else {
      const kids = pack(rowOf(c.id))
      const x = (kids.span.l + kids.span.r) / 2 - s.w / 2
      const at = new Map([[c.id, 0]])
      for (const [id, kx] of kids.at) at.set(id, kx - x)
      shape = { at, contour: [{ l: 0, r: s.w }, ...kids.contour.map((k) => ({ l: k.l - x, r: k.r - x }))] }
    }
    shapes.set(c.id, shape)
    return shape
  }

  // Each depth's lane is as tall as the tallest card in it.
  const laneH: number[] = []
  const depthOf = new Map<string, number>()
  const measure = (row: readonly TreeChild[], depth: number) => {
    for (const c of row) {
      depthOf.set(c.id, depth)
      laneH[depth] = Math.max(laneH[depth] ?? 0, sizeOf(c.id).h)
      if (c.kind === 'branch') measure(rowOf(c.id), depth + 1)
    }
  }
  measure(top, 0)
  const laneY: number[] = []
  for (let d = 0; d < laneH.length; d++) laneY[d] = d === 0 ? 0 : laneY[d - 1] + laneH[d - 1] + t.levelGap

  const board = pack(top)
  const minX = board.contour.length > 0 ? Math.min(...board.contour.map((k) => k.l)) : 0
  const maxX = board.contour.length > 0 ? Math.max(...board.contour.map((k) => k.r)) : 0
  for (const [id, x] of board.at) {
    const s = sizeOf(id)
    boxes.set(id, { x: x - minX, y: laneY[depthOf.get(id) ?? 0], w: s.w, h: s.h })
  }
  // Each open card's span: the width of what hangs below it (lines pass beside it).
  const extents = new Map<string, { x0: number; x1: number }>()
  for (const [id, shape] of shapes) {
    const b = boxes.get(id)
    if (shape.contour.length < 2 || !b) continue
    extents.set(id, { x0: b.x + Math.min(...shape.contour.map((k) => k.l)), x1: b.x + Math.max(...shape.contour.map((k) => k.r)) })
  }

  const lanes: TreeLane[] = laneH.map((h, depth) => ({ depth, y: laneY[depth], h }))
  const last = lanes.at(-1)
  return {
    boxes,
    absolute: boxes,
    width: maxX - minX,
    height: last ? last.y + last.h : 0,
    rows,
    decks,
    foldedTo,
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
