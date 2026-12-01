/**
 * Lineage on the board: which drawn card, row or "+N more" tile each flow lands on, one line per
 * pair of drawn ends. Pure.
 *
 * Flows come from two places, as on the Context View:
 *  - RELATIONSHIPS loaded with the entities (the store's lineage edges): one flow each.
 *  - ROLL-UPS: for each pair of FRONTIER entities — those that stand for everything under them on
 *    the board: a closed card, a row, a loaded child an open container's window leaves out — how
 *    many flows run between their subtrees (the pair ledger, `useAggregatedLineage`). And the
 *    frontier's roll-ups with each HOLDER — an open container with children not loaded yet
 *    (`useHolderRollups`) — of which a line keeps only what the entities loaded under the holder
 *    do not carry: the flows into its children not loaded yet.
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
import type { AggregatedEdgeInfo } from '@/providers/GraphDataProvider'
import type { LineageEdge } from '@/store/canvas'
import { normalizeEdgeType } from '@/store/schema'
import type { SiblingEdge } from '../layout/order'
import { moreTileId, stubTileId, type VisibleEntity, type VisibleTree } from './types'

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
  /** Open containers with children not loaded yet. */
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

/** What an end of the board stands for, on the frontier: closed cards, rows, and the loaded
 *  children each open container's window leaves out — and the open containers holding more than
 *  is loaded. `kidsOf`: an entity's loaded, drawable children. */
export function lineFrontier(tree: VisibleTree, kidsOf: (id: string) => readonly string[]): LineFrontier {
  const rows: string[] = []
  const holders: string[] = []
  for (const item of tree.items.values()) {
    if (item.kind === 'row') { rows.push(item.id); continue }
    if (item.kind !== 'entity') continue
    if (!item.expanded) { rows.push(item.id); continue }
    for (const kid of kidsOf(item.id)) if (!tree.items.has(kid)) rows.push(kid)
    if (item.childCount != null ? item.childCount > item.loadedChildren : item.hiddenChildren == null) holders.push(item.id)
  }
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

export function projectLines({ tree, parentOf, relationships, cells, frontier, links = [] }: LineInput): LineProjection {
  const items = tree.items

  /** An open container's end for what its window leaves out. */
  const moreEnd = (entity: VisibleEntity): LineEnd => {
    if (entity.display === 'rows') {
      const footer = entity.hiddenChildren == null || entity.hiddenChildren > 0
      return { node: entity.id, slot: footer ? 'more' : '' }
    }
    const tile = moreTileId(entity.id)
    return items.has(tile) ? { node: tile, slot: '' } : { node: entity.id, slot: '' }
  }

  const ancestors = (id: string): string[] => {
    const out: string[] = []
    const seen = new Set([id])
    for (let p = parentOf(id); p !== undefined && !seen.has(p); p = parentOf(p)) {
      seen.add(p)
      out.push(p)
    }
    return out
  }

  const placed = new Map<string, LineEnd | null>()
  const placeOf = (id: string): LineEnd | null => {
    const known = placed.get(id)
    if (known !== undefined) return known
    let end: LineEnd | null = null
    const own = items.get(id)
    if (own?.kind === 'row') end = { node: own.parentId, slot: rowSlot(id) }
    else if (own?.kind === 'entity') end = { node: id, slot: '' }
    else if (!own) {
      for (const p of ancestors(id)) {
        const above = items.get(p)
        if (!above) continue
        if (above.kind === 'row') end = { node: above.parentId, slot: rowSlot(p) }
        else if (above.kind === 'entity') end = above.expanded ? moreEnd(above) : { node: p, slot: '' }
        break
      }
    }
    placed.set(id, end)
    return end
  }

  const boundary = new Set(frontier.boundary ?? [])
  /** The chip standing for an entity outside the scope — it, or the boundary entity above it. */
  const stubOf = (id: string, side: 'in' | 'out'): LineEnd | null => {
    const out = [id, ...ancestors(id)].find((u) => boundary.has(u))
    return out === undefined ? null : { node: stubTileId(side, out), slot: '' }
  }

  const entityOf = (end: LineEnd): string => {
    if (end.node.startsWith('stub:')) return end.node.slice(end.node.indexOf(':', 5) + 1)
    if (end.slot.startsWith('row:')) return end.slot.slice(4)
    const item = items.get(end.node)
    return item?.kind === 'more' && item.ownerId != null ? item.ownerId : end.node
  }

  const acc = new Map<string, Acc>()
  const add = (s: LineEnd, t: LineEnd, weight: number, types: readonly string[], kind: 'raw' | 'rolled', member?: LineageEdge) => {
    const id = `${endKey(s)}>${endKey(t)}`
    let a = acc.get(id)
    if (!a) {
      a = { source: s, target: t, raw: 0, rolled: 0, types: new Map(), members: [], rollupMember: false }
      acc.set(id, a)
    }
    a[kind] += weight
    for (const type of types) a.types.set(type, (a.types.get(type) ?? 0) + weight)
    if (member) a.members.push(member)
  }

  const outside = new Map<string, { in: number; out: number }>()
  const bumpOutside = (end: LineEnd, dir: 'in' | 'out', weight: number) => {
    const key = endKey(end)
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
    if (s?.node.startsWith('stub:') && t?.node.startsWith('stub:')) continue
    if (!s || !t) { bumpOutside((s ?? t)!, s ? 'out' : 'in', weight); continue }
    if (endKey(s) === endKey(t)) continue
    add(s, t, weight, [type], 'raw', edge)
    if (isRollup) acc.get(`${endKey(s)}>${endKey(t)}`)!.rollupMember = true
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
  // the ends loaded under it too, which carry them on lines of their own. Each keeps only its own,
  // by inclusion–exclusion over the nearest ends under its ends:
  //   w'(A, B) = w(A, B) − Σ w(a, B) − Σ w(A, b) + Σ w(a, b)
  // what is left of a holder's being the flows into its children not loaded yet.
  const ends = new Set<string>()
  for (const c of live) { ends.add(c.sourceUrn); ends.add(c.targetUrn) }
  const nearestHolder = (urn: string) => ancestors(urn).find((p) => holders.has(p) && ends.has(p))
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
    if (!s || !t || endKey(s) === endKey(t)) continue
    add(s, t, weight, c.edgeTypes.length > 0 ? c.edgeTypes : ['AGGREGATED'], 'rolled')
  }

  const isMore = (end: LineEnd) => end.slot === 'more' || items.get(end.node)?.kind === 'more'
  const lines: BoardLine[] = []
  for (const [id, a] of acc) {
    lines.push({
      id,
      source: a.source,
      target: a.target,
      sourceEntity: entityOf(a.source),
      targetEntity: entityOf(a.target),
      weight: Math.max(a.raw, a.rolled),
      types: [...a.types.entries()].sort((x, y) => y[1] - x[1] || (x[0] < y[0] ? -1 : 1)).map(([type]) => type),
      members: a.members,
      rollup: a.rolled > a.raw || a.rollupMember,
      partial: isMore(a.source) || isMore(a.target),
      kind: 'lineage',
    })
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
    if (!s || !t || endKey(s) === endKey(t)) continue
    const id = `${endKey(s)}>${endKey(t)}>${type}`
    const a = linkAcc.get(id)
    if (a) a.members.push(edge)
    else linkAcc.set(id, { source: s, target: t, type, members: [edge] })
  }
  const linkLines: BoardLine[] = [...linkAcc].map(([id, a]) => ({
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
  return { lines, links: linkLines, outside }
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
export const TOP = '__top__'

/**
 * Lineage between siblings, per container (`TOP` for the top of the board): each line projected
 * up to the two children of the container that holds both its ends — what orders a container's
 * children, sources first. Lines to "+N more" tiles order nothing.
 */
export function siblingLinks(lines: readonly BoardLine[], tree: VisibleTree): Map<string, SiblingEdge[]> {
  const pathOf = (node: string): string[] => {
    const path: string[] = []
    for (let id: string | null = node; id != null && path.length < 64; id = tree.items.get(id)?.parentId ?? null) path.push(id)
    return path
  }
  const byContainer = new Map<string, Map<string, SiblingEdge>>()
  for (const line of lines) {
    const a = pathOf(line.source.node)
    const b = pathOf(line.target.node)
    const inA = new Map(a.map((id, i) => [id, i]))
    let j = 0
    while (j < b.length && !inA.has(b[j])) j++
    // The children of the common container on each side (the top's, when they share none).
    const i = j < b.length ? inA.get(b[j])! : a.length
    if (i === 0 || j === 0) continue
    const s = a[i - 1]
    const t = b[j - 1]
    if (tree.items.get(s)?.kind !== 'entity' || tree.items.get(t)?.kind !== 'entity') continue
    const container = j < b.length ? b[j] : TOP
    let edges = byContainer.get(container)
    if (!edges) byContainer.set(container, (edges = new Map()))
    const key = `${s}>${t}`
    const known = edges.get(key)
    edges.set(key, { source: s, target: t, weight: (known?.weight ?? 0) + line.weight })
  }
  return new Map([...byContainer].map(([k, v]) => [k, [...v.values()]]))
}
