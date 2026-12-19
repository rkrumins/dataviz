/**
 * The structure navigator's rows: the whole loaded graph as one flat list — every top-level
 * entity, and below each open container everything it has loaded (a window is the board's, not the
 * list's), by name, then a row for what it has not loaded yet. Each row says where its entity is on
 * the board: drawn, behind its container's "+N more", a step of the focus, or outside it.
 *
 * A search keeps the rows whose names hold it (or, as the board's box searches, whose words start
 * with its words) and the containers above them, opened. Pure.
 */
import { wordsMatcher } from '@/lib/nameWords'
import type { ContainmentIndex } from '@/lib/storeIndex'
import type { LineageNode } from '@/store/canvas'
import { DEPTH_MAX, type VisibleTree } from '../model/types'
import { PassingInOrder, isDrawable, isRevealOnly, sameNodes, serialOf, stableOrder } from '../model/visibleModel'

/** Where a row's entity is: drawn on the board; behind its open container's "+N more"; a container
 *  the board is focused inside; outside what the board is focused inside. */
export type RowPlace = 'board' | 'hidden' | 'scope' | 'outside'

export interface EntityRow {
  kind: 'entity'
  id: string
  depth: number
  /** Open on the board — or a container the board is focused inside. */
  open: boolean
  isContainer: boolean
  /** How many it holds, by the server's count; null when unknown. */
  count: number | null
  place: RowPlace
  /** Its place among its siblings listed, from 1, and how many they are. */
  posInSet: number
  setSize: number
  /** The containers above it, outermost first. */
  ancestors: readonly string[]
  /** A search is on, and its name holds it. */
  match: boolean
  /** A container as many levels below the focus as the board opens (`depthMax`), or more: listed
   *  closed — Focus inside opens it. Absent: not that deep, or nothing to open. */
  tooDeep?: boolean
}

/** What an open container has not loaded yet. */
export interface MoreRow {
  kind: 'more'
  /** `more:{parentId}`. */
  id: string
  parentId: string
  depth: number
  /** How many; null when unknown but more exist. */
  remaining: number | null
  ancestors: readonly string[]
}

/** An entity a second container holds, where it is listed again: a row saying where its own row
 *  is, with nothing below it. */
export interface AliasRow {
  kind: 'alias'
  /** `alias:{parentId}:{entityId}` (`__top__` for the top level). */
  id: string
  /** The entity it stands for. */
  of: string
  /** Where that entity's own row is: the container it is listed under (null: the top level). */
  owner: string | null
  depth: number
  posInSet: number
  setSize: number
  ancestors: readonly string[]
  /** Where a containment loop closes: the entity is above this row, and holds it. */
  loop?: true
}

export type NavRow = EntityRow | MoreRow | AliasRow

export interface NavigatorInput {
  nodes: readonly LineageNode[]
  nodeIndex: ReadonlyMap<string, LineageNode>
  containment: ContainmentIndex
  /** What the board has open. */
  expanded: ReadonlySet<string>
  /** Where the board is focused, outermost first. */
  scope: readonly string[]
  /** What the board draws. */
  visible: VisibleTree
  canContain: (typeId: string) => readonly string[]
  pagerHasMore: (id: string) => boolean | undefined
  /** An entity's name as the reader sees it (what a search matches). */
  nameOf: (id: string) => string
  /** Search: blank for none. */
  query?: string
  /** Search by the words of names, as the board's box does: every word typed starts a word of the
   *  name (`start`), or is somewhere in it (`anywhere`: how the server answered, on a graph whose
   *  names aren't kept as words yet). Otherwise a name holds the text. */
  words?: 'start' | 'anywhere'
  /** How many levels below the focus the list opens, as the board does. Absent: `DEPTH_MAX`. */
  depthMax?: number
}

export interface Navigator {
  rows: NavRow[]
  /** Search: how many entities' names hold it (0 with no search). */
  matches: number
}

/** The most matches a search lists (its count still says how many there are). */
export const SEARCH_MAX = 500

const NO_ANCESTORS: readonly string[] = []
const NO_KIDS: readonly string[] = []

// What is loaded changes far less often than what is open, and a landing changes little of it. A
// container's drawable children are put in order only while it is open, and kept per list of
// loaded children (the containment index's, the same array until what it holds changes) while each
// child's node is the same; the top level is followed from one landing to the next. Opening,
// closing, panning or a page landing elsewhere sorts nothing again.
const KIDS = new WeakMap<readonly string[], {
  /** The node index it was last read with (`serialOf`). */
  serial: number
  /** The node of each child in the list, when it was sorted. */
  nodes: readonly (LineageNode | undefined)[]
  kids: readonly string[]
}>()
const TOP_LEVEL = new PassingInOrder()

function sortedKids(raw: readonly string[], nodeIndex: ReadonlyMap<string, LineageNode>, serial: number): readonly string[] {
  if (raw.length === 0) return NO_KIDS
  const hit = KIDS.get(raw)
  if (hit && (hit.serial === serial || sameNodes(raw, hit.nodes, nodeIndex))) {
    hit.serial = serial
    return hit.kids
  }
  const kids = stableOrder(raw.filter((k) => isDrawable(k, nodeIndex.get(k))), nodeIndex)
  KIDS.set(raw, { serial, nodes: raw.map((k) => nodeIndex.get(k)), kids })
  return kids
}

function topLevel(nodes: readonly LineageNode[], containment: ContainmentIndex, nodeIndex: ReadonlyMap<string, LineageNode>): readonly string[] {
  return TOP_LEVEL.of(nodes, containment, nodeIndex, (n) => {
    if (!isDrawable(n.id, n)) return false
    const p = containment.parentEdgeOf.get(n.id)?.source
    return !p || !nodeIndex.has(p)
  })
}

export function navigatorRows(input: NavigatorInput): Navigator {
  const { nodes, nodeIndex, containment, expanded, scope, visible, canContain, pagerHasMore, nameOf, depthMax = DEPTH_MAX } = input
  const query = (input.query ?? '').trim().toLowerCase()
  // By words, the text as typed: its capitals split words (`custOrd`), as the server reads it.
  const holds = input.words
    ? wordsMatcher(input.query, input.words === 'anywhere')
    : (name: string) => name.toLowerCase().includes(query)
  const parentOf = (id: string) => {
    const p = containment.parentEdgeOf.get(id)?.source
    return p && nodeIndex.has(p) ? p : undefined
  }
  // What only a reveal brought (a search hit warmed up, the way to one) is listed once the board
  // draws it — so warming a hit up never shifts the list.
  const listedHere = (id: string) => !isRevealOnly(nodeIndex.get(id)) || visible.items.has(id)
  const drawable = (id: string) => isDrawable(id, nodeIndex.get(id))
  const serial = serialOf(nodeIndex)

  // Search: what matches, and every container above it — opened.
  let keep: Set<string> | null = null
  let matched: Set<string> | null = null
  let matches = 0
  if (query) {
    keep = new Set()
    matched = new Set()
    for (const n of nodes) {
      if (!isDrawable(n.id, n) || !listedHere(n.id) || !holds(nameOf(n.id))) continue
      matches++
      if (matched.size >= SEARCH_MAX) continue
      matched.add(n.id)
      const seen = new Set<string>()
      for (let id: string | undefined = n.id; id && !seen.has(id) && !keep.has(id); id = parentOf(id)) {
        seen.add(id)
        keep.add(id)
      }
    }
  }

  const steps = new Set(scope)
  const scopeRoot = scope.length > 0 ? scope[scope.length - 1] : null
  // The list opens as deep as the board does below the focus: the focus's steps come first.
  const openAbove = scope.length + depthMax
  const rows: NavRow[] = []
  const visiting = new Set<string>()

  // An entity two containers hold is listed once, with what it holds: where the board draws it (the
  // scope's steps on its path) — in a search, or where the board draws it nowhere, where the list
  // first comes to it. In each other place, a row says where it is.
  const stepAt = new Map(scope.map((id, i) => [id, i] as const))
  const rowIn = new Map<string, string | null>()
  const ownerOf = (id: string): string | null | undefined => {
    if (keep) return undefined
    const step = stepAt.get(id)
    if (step !== undefined) return step > 0 ? scope[step - 1] : undefined
    const item = visible.items.get(id)
    return item && item.kind !== 'alias' ? item.parentId ?? scopeRoot : undefined
  }

  const visit = (ids: readonly string[], depth: number, ancestors: readonly string[], inScope: boolean) => {
    const listed = ids.filter((id) => (!keep || keep.has(id)) && listedHere(id))
    listed.forEach((id, i) => {
      const node = nodeIndex.get(id)
      if (!node) return
      const at = ancestors.length > 0 ? ancestors[ancestors.length - 1] : null
      if (visiting.has(id)) {
        // Above this row, and holding it (a containment loop): a row naming where its own row is.
        rows.push({ kind: 'alias', id: `alias:${at ?? '__top__'}:${id}`, of: id, owner: rowIn.get(id) ?? null, depth, posInSet: i + 1, setSize: listed.length, ancestors, loop: true })
        return
      }
      const listedIn = rowIn.get(id)
      const owner = listedIn !== undefined ? listedIn : ownerOf(id)
      if (owner !== undefined && owner !== at) {
        rows.push({ kind: 'alias', id: `alias:${at ?? '__top__'}:${id}`, of: id, owner, depth, posInSet: i + 1, setSize: listed.length, ancestors })
        return
      }
      rowIn.set(id, at)
      // A closed container is asked whether it holds any: only an open one's are put in order.
      const raw = containment.childrenOf.get(id) ?? NO_KIDS
      const c = node.data?.childCount
      const count = typeof c === 'number' && Number.isFinite(c) ? c : null
      const isContainer = raw.some(drawable) || (count == null ? canContain(String(node.data?.type ?? '')).length > 0 : count > 0)
      const tooDeep = isContainer && depth >= openAbove
      const open = isContainer && !tooDeep && (keep ? raw.some((k) => keep!.has(k) && drawable(k)) : expanded.has(id) || steps.has(id))
      const place: RowPlace = steps.has(id) ? 'scope'
        : visible.items.has(id) ? 'board'
        : inScope ? 'hidden' : 'outside'
      rows.push({
        kind: 'entity', id, depth, open, isContainer, count, place,
        posInSet: i + 1, setSize: listed.length, ancestors, match: matched?.has(id) ?? false,
        ...(tooDeep ? { tooDeep: true } : {}),
      })
      if (!open) return
      const all = sortedKids(raw, nodeIndex, serial)
      const kids = all.some((k) => !listedHere(k)) ? all.filter(listedHere) : all
      visiting.add(id)
      const below = ancestors.length === 0 ? [id] : [...ancestors, id]
      visit(kids, depth + 1, below, inScope || id === scopeRoot)
      visiting.delete(id)
      if (keep) return
      const remaining = count != null ? Math.max(0, count - kids.length) : pagerHasMore(id) ? null : 0
      if (remaining === null || remaining > 0) {
        rows.push({ kind: 'more', id: `more:${id}`, parentId: id, depth: depth + 1, remaining, ancestors: below })
      }
    })
  }

  // The focus's first step leads to it: held by an entity loaded too (a loop), it is listed at the
  // top all the same.
  const tops = topLevel(nodes, containment, nodeIndex)
  const first = scope[0]
  visit(first !== undefined && nodeIndex.has(first) && !tops.includes(first) ? [first, ...tops] : tops, 0, NO_ANCESTORS, scope.length === 0)
  return { rows, matches }
}
