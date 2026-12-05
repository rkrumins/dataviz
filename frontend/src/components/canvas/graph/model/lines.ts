/**
 * Lineage on the board: which drawn card, row or "+N more" tile each flow lands on, one line per
 * pair of drawn ends. Pure.
 *
 * Flows come from two places, as on the Context View:
 *  - RELATIONSHIPS loaded with the entities (the store's lineage edges): one flow each.
 *  - ROLL-UPS: for each pair of FRONTIER entities — those that stand for everything under them on
 *    the board: a closed card, a row — how many flows run between their subtrees (the pair
 *    ledger, `useAggregatedLineage`). And their roll-ups with each HOLDER — an open container that
 *    draws less than it holds: children its window leaves out, or not loaded yet
 *    (`useHolderRollups`) — and the holders' with one another, of which a line keeps only what the
 *    entities drawn under the holder do not carry: the flows into the children it does not draw,
 *    on its "+N more". So what the frontier asks about grows with what is drawn, never with what
 *    is loaded.
 *
 * An end lands on what is drawn for it: itself (a card, an open container's header, a row), else
 * the nearest drawn container above it — a closed card stands for everything inside it; an open
 * one whose window leaves the end out, its "+N more" tile (a rows card: its footer). An end with
 * nothing drawn above it is off the board: counted at the other end, never drawn.
 *
 * Roll-ups are asked about the frontier only, so an open container has none of its own — its
 * children carry its flows, one level down. A roll-up between an entity and one it holds is the
 * entity summarised against itself, and draws nothing.
 *
 * Focused inside a container, the rest of the graph is the BOUNDARY: the entities beside the
 * scope and beside each container above it, each standing for everything under it. Lineage
 * between the board and one of them lands on a chip at the board's edge (`stubTileId`): flows in
 * from it on the left, flows out to it on the right.
 */
import type { TraceWire } from '@/hooks/lib/traceWireLedger'
import { edgesAddedSince, edgesMark, type Mark } from '@/lib/storeIndex'
import type { AggregatedEdgeInfo } from '@/providers/GraphDataProvider'
import type { LineageEdge } from '@/store/canvas'
import { normalizeEdgeType } from '@/store/schema'
import type { SiblingEdge } from '../layout/order'
import { TOP, moreTileId, stubTileId, type VisibleEntity, type VisibleItem, type VisibleTree } from './types'

/** Where a line meets the board. */
export interface LineEnd {
  /** The node it is drawn to: a card, an open container, a rows card or a "+N more" tile. */
  node: string
  /** Where on it: '' its own ports; `row:<id>` a row of a rows card; 'more' a rows card's footer. */
  slot: string
}

export interface BoardLine {
  /** `${source}>${target}` by `endKey`: one line per pair of drawn ends and direction. */
  id: string
  source: LineEnd
  target: LineEnd
  /** The entities its ends stand for — a row, a card, the container a "+N more" end is of. */
  sourceEntity: string
  targetEntity: string
  /** How many flows it stands for. */
  weight: number
  /** Its flows' types, the heaviest first. */
  types: string[]
  /** The loaded relationships it carries. */
  members: LineageEdge[]
  /** It stands for more flows than the loaded relationships it carries: a roll-up. */
  rollup: boolean
  /** An end stands for children the board does not show ("+N more"). */
  partial: boolean
  /** Lineage (flows: merged per pair, rolled up), or a link — another relationship type of the
   *  view: one line per pair of drawn ends per type, never rolled up. */
  kind: 'lineage' | 'link'
}

export interface LineFrontier {
  /** Entities that stand for everything under them, in board order. */
  rows: string[]
  /** Open containers that draw less than they hold. */
  holders: string[]
  /** Focused inside a container: what lies outside the scope (see above). */
  boundary?: readonly string[]
}

export interface LineInput {
  tree: VisibleTree
  /** An entity's loaded container. */
  parentOf: (id: string) => string | undefined
  /** The loaded lineage relationships (the store's edges that are not containment). */
  relationships: readonly LineageEdge[]
  /** Roll-ups among the frontier, and of the frontier with its holders. */
  cells: Iterable<AggregatedEdgeInfo>
  frontier: LineFrontier
  /** The view's other relationships loaded with the entities (links): drawn per type. */
  links?: readonly LineageEdge[]
  /** Lineage relationships deleted in the draft: gone from the store, but counted by the server's
   *  roll-ups until the draft is saved — each comes off its pair's roll-up. */
  stagedDeletes?: readonly LineageEdge[]
  /** The board's last projection: a line that comes out the same is that line, and a projection
   *  that comes out the same is that projection — so nothing drawn from them draws again. */
  previous?: LineProjection
}

export interface LineProjection {
  /** By id. */
  lines: BoardLine[]
  /** The links: one per pair of drawn ends per type (`kind: 'link'`). */
  links: BoardLine[]
  /** Per drawn end (`endKey`), flows to and from entities with nothing drawn for them. */
  outside: ReadonlyMap<string, { in: number; out: number }>
}

export const endKey = (end: LineEnd) => (end.slot ? `${end.node}#${end.slot}` : end.node)
export const rowSlot = (rowId: string) => `row:${rowId}`

/** What an end of the board stands for, on the frontier: closed cards and rows — and the open
 *  containers that draw less than they hold (children past the window, or not loaded yet), whose
 *  "+N more" stands for the rest. */
export function lineFrontier(tree: VisibleTree): LineFrontier {
  const rows: string[] = []
  const holders: string[] = []
  for (const item of tree.items.values()) {
    if (item.kind === 'row') rows.push(item.id)
    else if (item.kind === 'entity') {
      if (!item.expanded) rows.push(item.id)
      else if (item.hiddenChildren !== 0) holders.push(item.id)
    }
  }
  // Left out of the top of the board by a filter, or for want of room: asked as the closed cards they
  // would be — their flows end at the top's tile. A filter hides cards, never flows.
  for (const id of tree.leftOut ?? []) rows.push(id)
  return { rows, holders }
}

interface Acc {
  source: LineEnd
  target: LineEnd
  raw: number
  rolled: number
  types: Map<string, number>
  members: LineageEdge[]
  rollupMember: boolean
}

/** Where entities land on one drawn board — for any source of lines (the loaded relationships and
 *  roll-ups here, a trace's wires). */
export interface EndPlacer {
  /** The end at a node's slot: one object per key, so flows gather by identity. */
  endAt: (node: string, slot: string) => LineEnd
  keyOf: (end: LineEnd) => string
  /** An open container's end for what it does not draw. */
  moreEnd: (entity: VisibleEntity) => LineEnd
  /** Where an entity lands: itself when drawn, else the nearest drawn container above it; null off
   *  the board. */
  placeOf: (id: string) => LineEnd | null
  /** The entity an end stands for. */
  entityOf: (end: LineEnd) => string
  /** An end that stands for children the board does not show. */
  isMore: (end: LineEnd) => boolean
}

export function endPlacer(tree: VisibleTree, parentOf: (id: string) => string | undefined): EndPlacer {
  const items = tree.items

  // Each end is one object, known by its key: flows gather by identity, and no string is built per
  // relationship — at a hundred thousand loaded, they are most of the work.
  const interned = new Map<string, LineEnd>()
  const keys = new Map<LineEnd, string>()
  const endAt = (node: string, slot: string): LineEnd => {
    const key = slot ? `${node}#${slot}` : node
    let end = interned.get(key)
    if (!end) {
      end = { node, slot }
      interned.set(key, end)
      keys.set(end, key)
    }
    return end
  }
  const keyOf = (end: LineEnd) => keys.get(end)!

  /** An open container's end for what it does not draw. */
  const moreEnd = (entity: VisibleEntity): LineEnd => {
    if (entity.display === 'rows') {
      const footer = entity.hiddenChildren == null || entity.hiddenChildren > 0
      return endAt(entity.id, footer ? 'more' : '')
    }
    const tile = moreTileId(entity.id)
    return items.has(tile) ? endAt(tile, '') : endAt(entity.id, '')
  }
  /** What a drawn item stands for to what lies under it. */
  const endFor = (id: string, item: VisibleItem): LineEnd | null =>
    item.kind === 'row' ? endAt(item.parentId, rowSlot(id))
      : item.kind === 'entity' ? (item.expanded ? moreEnd(item) : endAt(id, ''))
      : null

  // An entity lands on itself when drawn (its card, header or row), else on the nearest drawn
  // container above it — and so does every entity on the way up, which is remembered with it. One
  // left out of the top of the board (or under one) lands on the top's tile.
  const leftOut = tree.leftOut
  const topEnd = leftOut && items.has(moreTileId(null)) ? endAt(moreTileId(null), '') : null
  const placed = new Map<string, LineEnd | null>()
  const placeOf = (id: string): LineEnd | null => {
    const known = placed.get(id)
    if (known !== undefined) return known
    const own = items.get(id)
    if (own) {
      const end = own.kind === 'row' ? endAt(own.parentId, rowSlot(id)) : own.kind === 'entity' ? endAt(id, '') : null
      placed.set(id, end)
      return end
    }
    const path = [id]
    const seen = new Set(path)
    let end: LineEnd | null = topEnd && leftOut!.has(id) ? topEnd : null
    for (let p = end ? undefined : parentOf(id); p !== undefined && !seen.has(p); p = parentOf(p)) {
      const above = items.get(p)
      if (above) { end = endFor(p, above); break }
      const hit = placed.get(p)
      if (hit !== undefined) { end = hit; break }
      if (topEnd && leftOut!.has(p)) { end = topEnd; break }
      seen.add(p)
      path.push(p)
    }
    for (const q of path) placed.set(q, end)
    return end
  }

  const entityOf = (end: LineEnd): string => {
    if (isStub(end)) return end.node.slice(end.node.indexOf(':', 5) + 1)
    if (end.slot.startsWith('row:')) return end.slot.slice(4)
    const item = items.get(end.node)
    return item?.kind === 'more' && item.ownerId != null ? item.ownerId : end.node
  }
  const isMore = (end: LineEnd) => end.slot === 'more' || items.get(end.node)?.kind === 'more'

  return { endAt, keyOf, moreEnd, placeOf, entityOf, isMore }
}

const isStub = (end: LineEnd) => end.node.startsWith('stub:')

export function projectLines({ tree, parentOf, relationships, cells, frontier, links = [], stagedDeletes = [], previous }: LineInput): LineProjection {
  const items = tree.items
  const { endAt, keyOf, moreEnd, placeOf, entityOf, isMore } = endPlacer(tree, parentOf)

  const ancestry = new Map<string, readonly string[]>()
  const ancestors = (id: string): readonly string[] => {
    const known = ancestry.get(id)
    if (known) return known
    const out: string[] = []
    const seen = new Set([id])
    for (let p = parentOf(id); p !== undefined && !seen.has(p); p = parentOf(p)) {
      seen.add(p)
      out.push(p)
    }
    ancestry.set(id, out)
    return out
  }

  const boundary = new Set(frontier.boundary ?? [])
  // The boundary entity standing for one outside the scope: it, or the one above it.
  const owners = new Map<string, string | null>()
  const ownerOf = (id: string): string | null => {
    const path: string[] = []
    const seen = new Set<string>()
    let owner: string | null = null
    for (let u: string | undefined = id; u !== undefined && !seen.has(u); u = parentOf(u)) {
      if (boundary.has(u)) { owner = u; break }
      const hit = owners.get(u)
      if (hit !== undefined) { owner = hit; break }
      seen.add(u)
      path.push(u)
    }
    for (const q of path) owners.set(q, owner)
    return owner
  }
  /** The chip standing for an entity outside the scope. */
  const stubOf = (id: string, side: 'in' | 'out'): LineEnd | null => {
    if (boundary.size === 0) return null
    const owner = ownerOf(id)
    return owner === null ? null : endAt(stubTileId(side, owner), '')
  }

  const acc = new Map<LineEnd, Map<LineEnd, Acc>>()
  const accOf = (s: LineEnd, t: LineEnd): Acc => {
    let from = acc.get(s)
    if (!from) acc.set(s, (from = new Map()))
    let a = from.get(t)
    if (!a) from.set(t, (a = { source: s, target: t, raw: 0, rolled: 0, types: new Map(), members: [], rollupMember: false }))
    return a
  }
  const addType = (a: Acc, type: string, weight: number) => a.types.set(type, (a.types.get(type) ?? 0) + weight)

  const outside = new Map<string, { in: number; out: number }>()
  const bumpOutside = (end: LineEnd, dir: 'in' | 'out', weight: number) => {
    const key = keyOf(end)
    const o = outside.get(key) ?? { in: 0, out: 0 }
    o[dir] += weight
    outside.set(key, o)
  }

  // The relationships loaded with the entities.
  for (const edge of relationships) {
    const type = normalizeEdgeType(edge)
    const isRollup = type === 'AGGREGATED' || !!edge.data?.isAggregated
    const weight = isRollup ? Math.max(1, Number(edge.data?.sourceEdgeCount) || 1) : 1
    const s = placeOf(edge.source) ?? stubOf(edge.source, 'in')
    const t = placeOf(edge.target) ?? stubOf(edge.target, 'out')
    if (!s && !t) continue
    if (!s || !t) { bumpOutside((s ?? t)!, s ? 'out' : 'in', weight); continue }
    if (s === t || (isStub(s) && isStub(t))) continue
    const a = accOf(s, t)
    a.raw += weight
    addType(a, type, weight)
    a.members.push(edge)
    if (isRollup) a.rollupMember = true
  }

  // The roll-ups: only those naming the board's frontier and holders as it is now — a pair left
  // over from before an open or a close is not this board's.
  const rows = new Set(frontier.rows)
  const holders = new Set(frontier.holders)
  const onBoard = (urn: string) => rows.has(urn) || holders.has(urn)
  const live: AggregatedEdgeInfo[] = []
  for (const c of cells) {
    if (c.sourceUrn === c.targetUrn) continue
    // Both ends on the board — or one on it, and the other outside the scope.
    const sIn = onBoard(c.sourceUrn)
    const tIn = onBoard(c.targetUrn)
    if (!(sIn && tIn) && !(sIn && boundary.has(c.targetUrn)) && !(tIn && boundary.has(c.sourceUrn))) continue
    // An end summarised against one it holds.
    if (ancestors(c.targetUrn).includes(c.sourceUrn) || ancestors(c.sourceUrn).includes(c.targetUrn)) continue
    live.push(c)
  }
  // A roll-up counts every flow between two subtrees, so one naming a holder counts the flows of
  // the ends drawn under it too, which carry them on lines of their own. Each keeps only its own,
  // by inclusion–exclusion over the nearest ends under its ends:
  //   w'(A, B) = w(A, B) − Σ w(a, B) − Σ w(A, b) + Σ w(a, b)
  // what is left of a holder's being the flows into the children it does not draw.
  const ends = new Set<string>()
  for (const c of live) { ends.add(c.sourceUrn); ends.add(c.targetUrn) }
  const nearest = new Map<string, string | undefined>()
  const nearestHolder = (urn: string) => {
    if (!nearest.has(urn)) nearest.set(urn, ancestors(urn).find((p) => holders.has(p) && ends.has(p)))
    return nearest.get(urn)
  }
  const pairKey = (s: string, t: string) => `${s}\u0000${t}`
  const shared = new Map<string, number>()
  const share = (s: string, t: string, w: number) => shared.set(pairKey(s, t), (shared.get(pairKey(s, t)) ?? 0) + w)
  for (const c of live) {
    const aboveS = nearestHolder(c.sourceUrn)
    const aboveT = nearestHolder(c.targetUrn)
    if (aboveT !== undefined) share(c.sourceUrn, aboveT, c.edgeCount)
    if (aboveS !== undefined) share(aboveS, c.targetUrn, c.edgeCount)
    if (aboveS !== undefined && aboveT !== undefined) share(aboveS, aboveT, -c.edgeCount)
  }
  const cellEnd = (urn: string): LineEnd | null => {
    const item = items.get(urn)
    return holders.has(urn) && item?.kind === 'entity' ? moreEnd(item) : placeOf(urn)
  }
  for (const c of live) {
    const weight = c.edgeCount - (shared.get(pairKey(c.sourceUrn, c.targetUrn)) ?? 0)
    if (weight <= 0) continue
    const s = boundary.has(c.sourceUrn) ? stubOf(c.sourceUrn, 'in') : cellEnd(c.sourceUrn)
    const t = boundary.has(c.targetUrn) ? stubOf(c.targetUrn, 'out') : cellEnd(c.targetUrn)
    if (!s || !t || s === t) continue
    const a = accOf(s, t)
    a.rolled += weight
    for (const type of c.edgeTypes.length > 0 ? c.edgeTypes : ['AGGREGATED']) addType(a, type, weight)
  }
  // A relationship deleted in the draft still counts in its pair's roll-up: taken off, so the line
  // it alone drew goes.
  for (const edge of stagedDeletes) {
    const s = placeOf(edge.source)
    const t = placeOf(edge.target)
    const a = s && t && s !== t ? acc.get(s)?.get(t) : undefined
    if (!a || a.rolled <= 0) continue
    a.rolled -= 1
    addType(a, normalizeEdgeType(edge), -1)
  }

  const linesBefore = previous && new Map(previous.lines.map((l) => [l.id, l]))
  const lines: BoardLine[] = []
  for (const from of acc.values()) {
    for (const a of from.values()) {
      if (a.raw <= 0 && a.rolled <= 0) continue
      lines.push(kept(linesBefore, {
        id: `${keyOf(a.source)}>${keyOf(a.target)}`,
        source: a.source,
        target: a.target,
        sourceEntity: entityOf(a.source),
        targetEntity: entityOf(a.target),
        weight: Math.max(a.raw, a.rolled),
        types: [...a.types.entries()].filter(([, w]) => w > 0).sort((x, y) => y[1] - x[1] || (x[0] < y[0] ? -1 : 1)).map(([type]) => type),
        members: a.members,
        rollup: a.rolled > a.raw || a.rollupMember,
        partial: isMore(a.source) || isMore(a.target),
        kind: 'lineage',
      }))
    }
  }
  lines.sort(byId)

  // Links: the view's other relationship types, one line per pair of drawn ends per type. Never
  // rolled up, never to the board's edge chips (those say "flows"); an end with nothing drawn for
  // it drops the link.
  const linkAcc = new Map<string, { source: LineEnd; target: LineEnd; type: string; members: LineageEdge[] }>()
  for (const edge of links) {
    const type = normalizeEdgeType(edge)
    const s = placeOf(edge.source)
    const t = placeOf(edge.target)
    if (!s || !t || s === t) continue
    const id = `${keyOf(s)}>${keyOf(t)}>${type}`
    const a = linkAcc.get(id)
    if (a) a.members.push(edge)
    else linkAcc.set(id, { source: s, target: t, type, members: [edge] })
  }
  const linksBefore = previous && new Map(previous.links.map((l) => [l.id, l]))
  const linkLines: BoardLine[] = [...linkAcc].map(([id, a]) => kept(linksBefore, {
    id,
    source: a.source,
    target: a.target,
    sourceEntity: entityOf(a.source),
    targetEntity: entityOf(a.target),
    weight: a.members.length,
    types: [a.type],
    members: a.members,
    rollup: false,
    partial: isMore(a.source) || isMore(a.target),
    kind: 'link' as const,
  })).sort(byId)
  if (previous && sameList(lines, previous.lines) && sameList(linkLines, previous.links) && sameOutside(outside, previous.outside)) {
    return previous
  }
  return { lines, links: linkLines, outside }
}

/** The board's projection, remembered from one change to the next: what comes out the same keeps
 *  its objects (`previous`). */
export class LineMemory {
  private last: LineProjection | undefined

  project(input: Omit<LineInput, 'previous'>): LineProjection {
    this.last = projectLines({ ...input, previous: this.last })
    return this.last
  }
}

export interface TraceLineInput {
  wires: readonly TraceWire[]
  placer: EndPlacer
  /** Where an end with nothing drawn above it lands: the top's "+N more", when the trace's top
   *  window leaves its root out. Absent: counted at the other end, never drawn. */
  fallback?: LineEnd
  /** The last projection: what comes out the same keeps its objects. */
  previous?: LineProjection
}

/** A trace's wires (`hooks/lib/traceWireLedger.ts`) on the board: each lands where its ends are
 *  drawn (`endPlacer`), one line per pair of drawn ends — a wire into a card the trace's window
 *  leaves out lands on its "+N more". The wires carry the trace's own roll-up accounting (inner
 *  first), so the board, the trace's dock and its export count the same flows: this maps them and
 *  projects nothing. A line is a roll-up when it carries a summary (a roll-up or residual wire),
 *  as the Context View dashes one. */
export function traceLines({ wires, placer, fallback, previous }: TraceLineInput): LineProjection {
  const { keyOf, placeOf, entityOf, isMore } = placer
  const acc = new Map<string, { source: LineEnd; target: LineEnd; weight: number; types: Map<string, number>; rollup: boolean }>()
  const outside = new Map<string, { in: number; out: number }>()
  for (const w of wires) {
    const s = placeOf(w.source) ?? fallback ?? null
    const t = placeOf(w.target) ?? fallback ?? null
    if (!s && !t) continue
    if (!s || !t) {
      const key = keyOf((s ?? t)!)
      const o = outside.get(key) ?? { in: 0, out: 0 }
      o[s ? 'out' : 'in'] += w.edgeCount
      outside.set(key, o)
      continue
    }
    if (s === t) continue
    const id = `${keyOf(s)}>${keyOf(t)}`
    let a = acc.get(id)
    if (!a) acc.set(id, (a = { source: s, target: t, weight: 0, types: new Map(), rollup: false }))
    a.weight += w.edgeCount
    for (const type of w.types) a.types.set(type, (a.types.get(type) ?? 0) + w.edgeCount)
    if (w.kind !== 'raw') a.rollup = true
  }
  const before = previous && new Map(previous.lines.map((l) => [l.id, l]))
  const lines = [...acc].map(([id, a]) => kept(before, {
    id,
    source: a.source,
    target: a.target,
    sourceEntity: entityOf(a.source),
    targetEntity: entityOf(a.target),
    weight: a.weight,
    types: [...a.types.entries()].sort((x, y) => y[1] - x[1] || (x[0] < y[0] ? -1 : 1)).map(([type]) => type),
    members: NO_MEMBERS,
    rollup: a.rollup,
    partial: isMore(a.source) || isMore(a.target),
    kind: 'lineage' as const,
  })).sort(byId)
  if (previous && sameList(lines, previous.lines) && previous.links.length === 0 && sameOutside(outside, previous.outside)) return previous
  return { lines, links: NO_LINES, outside }
}

const NO_MEMBERS: LineageEdge[] = []
const NO_LINES: BoardLine[] = []

/** The line as it was, when it comes out the same. */
const kept = (was: ReadonlyMap<string, BoardLine> | undefined, line: BoardLine) => {
  const old = was?.get(line.id)
  return old && sameLine(old, line) ? old : line
}
const sameList = <T,>(a: readonly T[], b: readonly T[]) => a.length === b.length && a.every((x, i) => x === b[i])
const sameEnd = (a: LineEnd, b: LineEnd) => a.node === b.node && a.slot === b.slot
const sameLine = (a: BoardLine, b: BoardLine) =>
  a.id === b.id && a.weight === b.weight && a.rollup === b.rollup && a.partial === b.partial && a.kind === b.kind
  && a.sourceEntity === b.sourceEntity && a.targetEntity === b.targetEntity
  && sameEnd(a.source, b.source) && sameEnd(a.target, b.target)
  && sameList(a.types, b.types) && sameList(a.members, b.members)
const sameOutside = (a: LineProjection['outside'], b: LineProjection['outside']) => {
  if (a.size !== b.size) return false
  for (const [key, o] of a) {
    const p = b.get(key)
    if (!p || p.in !== o.in || p.out !== o.out) return false
  }
  return true
}

const byId = (x: BoardLine, y: BoardLine) => (x.id < y.id ? -1 : x.id > y.id ? 1 : 0)

/** The filter's key for lineage: its lines merge their types, so lineage is shown or hidden whole. */
export const LINEAGE_KEY = '__LINEAGE__'

/** The view's other relationship types — what the board draws as links: the types the view shows
 *  (or, when it names none, every type declared), less containment, lineage and roll-ups. */
export function linkTypesOf(
  shown: readonly string[] | undefined,
  declared: readonly string[],
  lineage: readonly string[],
  containment: readonly string[],
): string[] {
  const not = new Set([...lineage, ...containment, 'AGGREGATED'].map((t) => t.toUpperCase()))
  const pool = shown && shown.length > 0 ? shown : declared
  return [...new Set(pool.map((t) => t.toUpperCase()))].filter((t) => !not.has(t)).sort()
}

/**
 * The loaded relationships the board draws: lineage (rolled up across levels) and links (the
 * view's other types), less containment. A landing's relationships are split and added to the last
 * split's (new arrays only for what gained any); anything else splits them all again.
 */
export class RelationshipSplit {
  private last: {
    mark: Mark
    isContainment: (type: string) => boolean
    linkTypes: readonly string[]
    relationships: LineageEdge[]
    linkEdges: LineageEdge[]
  } | null = null

  of(edges: readonly LineageEdge[], isContainment: (type: string) => boolean, linkTypes: readonly string[]) {
    const last = this.last
    const added = last && last.isContainment === isContainment && last.linkTypes === linkTypes
      ? edgesAddedSince(last.mark, edges)
      : null
    const linked = new Set(linkTypes)
    const lineage: LineageEdge[] = []
    const others: LineageEdge[] = []
    for (const e of added ?? edges) {
      const type = normalizeEdgeType(e)
      if (isContainment(type)) continue
      if (linked.has(type)) others.push(e)
      else lineage.push(e)
    }
    const relationships = !last || !added ? lineage : lineage.length > 0 ? last.relationships.concat(lineage) : last.relationships
    const linkEdges = !last || !added ? others : others.length > 0 ? last.linkEdges.concat(others) : last.linkEdges
    this.last = { mark: edgesMark(edges), isContainment, linkTypes, relationships, linkEdges }
    return { relationships, linkEdges }
  }
}

/** Parallel lines between the same two ends, spread apart: lineage in the middle, each link type
 *  a slot to either side (1, -1, 2, -2… in type order). Lines alone between their ends are left
 *  out (slot 0). Over every drawn line, so showing one never moves another. */
export function fanSlots(lines: readonly BoardLine[]): Map<string, number> {
  const pairs = new Map<string, BoardLine[]>()
  for (const l of lines) {
    const key = `${endKey(l.source)}>${endKey(l.target)}`
    const group = pairs.get(key)
    if (group) group.push(l)
    else pairs.set(key, [l])
  }
  const slots = new Map<string, number>()
  for (const group of pairs.values()) {
    if (group.length < 2) continue
    const lineage = group.some((l) => l.kind === 'lineage')
    const linked = group.filter((l) => l.kind === 'link').sort((a, b) => (a.types[0] < b.types[0] ? -1 : 1))
    linked.forEach((l, i) => {
      const n = i + (lineage ? 1 : 0)
      slots.set(l.id, n % 2 === 1 ? (n + 1) / 2 : -n / 2)
    })
  }
  return slots
}

/** A chip at the board's edge: lineage with an entity outside the scope. */
export interface BoundaryStub {
  /** Its node id (`stubTileId`). */
  id: string
  side: 'in' | 'out'
  /** The entity outside the scope it stands for (`FOLD`: the chips past what a side holds). */
  entity: string
  /** Flows between it and the board. */
  weight: number
  /** The fold chip: how many chips it stands for. */
  folded?: number
}

/** The entity a fold chip stands for: the chips past what a side of the board holds. */
export const FOLD = '__more__'

/**
 * The board's edge chips past `perSide` on a side fold into one chip on that side: the heaviest
 * `perSide - 1` keep their own, and the lines to the rest are re-pointed to the fold — merged per
 * card — never dropped. Returns the lines and, per side, how many chips folded.
 */
export function foldStubs(lines: readonly BoardLine[], perSide: number): { lines: BoardLine[]; folded: Map<'in' | 'out', number> } {
  const stubs = boundaryStubs(lines)
  const keep = new Set<string>()
  const folded = new Map<'in' | 'out', number>()
  for (const side of ['in', 'out'] as const) {
    const list = stubs.filter((st) => st.side === side)
    const kept = list.length <= perSide ? list : list.slice(0, perSide - 1)
    for (const st of kept) keep.add(st.id)
    if (kept.length < list.length) folded.set(side, list.length - kept.length)
  }
  if (folded.size === 0) return { lines: [...lines], folded }
  const fold = (end: LineEnd, side: 'in' | 'out'): LineEnd =>
    end.node.startsWith('stub:') && !keep.has(end.node) ? { node: stubTileId(side, FOLD), slot: '' } : end
  const out = new Map<string, BoardLine>()
  for (const l of lines) {
    const source = fold(l.source, 'in')
    const target = fold(l.target, 'out')
    if (source === l.source && target === l.target) { out.set(l.id, l); continue }
    const id = `${endKey(source)}>${endKey(target)}`
    const known = out.get(id)
    out.set(id, known
      ? { ...known, weight: known.weight + l.weight, members: [...known.members, ...l.members], types: [...new Set([...known.types, ...l.types])], rollup: known.rollup || l.rollup }
      : { ...l, id, source, target, sourceEntity: source === l.source ? l.sourceEntity : FOLD, targetEntity: target === l.target ? l.targetEntity : FOLD })
  }
  return { lines: [...out.values()].sort(byId), folded }
}

/** Tree: lines whose ends sit on cards a row folds into its deck meet the deck instead — merged
 *  per pair of ends (and per type, for links), a line between two cards of one deck dropped. The
 *  entities each end stands for stay as they were (a hover on a card still lights its lines). */
export function foldIntoDecks(lines: readonly BoardLine[], foldedTo: ReadonlyMap<string, string>): BoardLine[] {
  if (foldedTo.size === 0) return lines as BoardLine[]
  const move = (end: LineEnd): LineEnd => {
    const deck = foldedTo.get(end.node)
    return deck ? { node: deck, slot: '' } : end
  }
  const out = new Map<string, BoardLine>()
  for (const l of lines) {
    const source = move(l.source)
    const target = move(l.target)
    if (source === l.source && target === l.target) { out.set(l.id, l); continue }
    if (source.node === target.node) continue
    const id = `${endKey(source)}>${endKey(target)}${l.kind === 'link' ? `>${l.types[0]}` : ''}`
    const known = out.get(id)
    out.set(id, known
      ? { ...known, weight: known.weight + l.weight, members: [...known.members, ...l.members], types: [...new Set([...known.types, ...l.types])], rollup: known.rollup || l.rollup, partial: true }
      : { ...l, id, source, target, partial: true })
  }
  return [...out.values()].sort(byId)
}

/** The chips the board's lines reach, heaviest first on each side. */
export function boundaryStubs(lines: readonly BoardLine[]): BoundaryStub[] {
  const stubs = new Map<string, BoundaryStub>()
  for (const l of lines) {
    for (const [end, entity, side] of [[l.source, l.sourceEntity, 'in'], [l.target, l.targetEntity, 'out']] as const) {
      if (!end.node.startsWith('stub:')) continue
      const known = stubs.get(end.node)
      stubs.set(end.node, { id: end.node, side, entity, weight: (known?.weight ?? 0) + l.weight })
    }
  }
  return [...stubs.values()].sort((a, b) => b.weight - a.weight || (a.id < b.id ? -1 : 1))
}

/** Lineage meeting a drawn end: flows on lines of the board, and flows to entities off it. */
export interface PortCounts { in: number; out: number; beyondIn: number; beyondOut: number }

/** Each drawn end's lineage (by `endKey`), for its ports. */
export function portCounts({ lines, outside }: LineProjection): Map<string, PortCounts> {
  const ports = new Map<string, PortCounts>()
  const at = (key: string) => {
    let p = ports.get(key)
    if (!p) ports.set(key, (p = { in: 0, out: 0, beyondIn: 0, beyondOut: 0 }))
    return p
  }
  for (const l of lines) {
    at(endKey(l.source)).out += l.weight
    at(endKey(l.target)).in += l.weight
  }
  for (const [key, o] of outside) {
    const p = at(key)
    p.beyondIn += o.in
    p.beyondOut += o.out
  }
  return ports
}

/** Whether a line meets an entity: its card, frame or rows card (any of its ports), its "+N more"
 *  tile, or — a row — that row. */
export function lineTouches(line: BoardLine, id: string): boolean {
  return line.sourceEntity === id || line.targetEntity === id || line.source.node === id || line.target.node === id
}

/** Strongest first: the most flows, then the most loaded relationships, then by id. */
export function byStrength(a: BoardLine, b: BoardLine): number {
  return (b.weight - a.weight) || (b.members.length - a.members.length) || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0)
}

/** How lines are drawn at rest — the reader's Display › Edge density, shared with every canvas. */
export type LineMode = 'stubs' | 'click' | 'auto' | 'raw'

export interface PresentedLines {
  /** Drawn at rest. */
  shown: BoardLine[]
  /** Not every line is drawn at rest: the rest appear when an entity is pointed at (or, 'click',
   *  selected). */
  budgeted: boolean
}

/**
 * The lines drawn at rest:
 *  - raw: every line;
 *  - auto: every line up to `budget`, past it the strongest `budget` — and the selection's;
 *  - stubs, click: the selection's only (each card's ports say where lineage is).
 * The selection's lines are the strongest `budget` of them, at most.
 */
export function presentLines(lines: readonly BoardLine[], mode: LineMode, budget: number, focus: readonly string[]): PresentedLines {
  if (mode === 'raw' || (mode === 'auto' && lines.length <= budget)) return { shown: [...lines], budgeted: false }
  const focusLines = focus.length === 0 ? [] : lines.filter((l) => focus.some((id) => lineTouches(l, id)))
  const picked = new Set(focusLines.length > budget ? [...focusLines].sort(byStrength).slice(0, budget) : focusLines)
  if (mode === 'auto') for (const l of [...lines].sort(byStrength).slice(0, budget)) picked.add(l)
  return { shown: lines.filter((l) => picked.has(l)), budgeted: true }
}

/** The board's top level, as a container key. */
export { TOP }

/**
 * Lineage between siblings, per container (`TOP` for the top of the board): each line projected
 * up to the two children of the container that holds both its ends — what orders a container's
 * children, sources first. Lines to "+N more" tiles order nothing.
 */
export function siblingLinks(lines: readonly BoardLine[], tree: VisibleTree): Map<string, SiblingEdge[]> {
  const items = tree.items
  const up = (id: string) => items.get(id)?.parentId ?? null
  const byContainer = new Map<string, Map<string, SiblingEdge>>()
  for (const line of lines) {
    let s = line.source.node
    let t = line.target.node
    const from = items.get(s)
    const to = items.get(t)
    if (!from || !to || s === t) continue
    // Up to the children of the container holding both ends (the top's, when they share none), by
    // depth, without a path per line; an end holding the other orders nothing.
    let ds = from.depth
    let dt = to.depth
    let holds = false
    while (ds > dt && !holds) { s = up(s)!; ds--; holds = s === t }
    while (dt > ds && !holds) { t = up(t)!; dt--; holds = t === s }
    if (holds) continue
    while (up(s) !== up(t)) { s = up(s)!; t = up(t)! }
    if (items.get(s)?.kind !== 'entity' || items.get(t)?.kind !== 'entity') continue
    const container = up(s) ?? TOP
    let edges = byContainer.get(container)
    if (!edges) byContainer.set(container, (edges = new Map()))
    const key = `${s}>${t}`
    const known = edges.get(key)
    edges.set(key, { source: s, target: t, weight: (known?.weight ?? 0) + line.weight })
  }
  return new Map([...byContainer].map(([k, v]) => [k, [...v.values()]]))
}
