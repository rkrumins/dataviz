/**
 * What the board shows, from what is loaded and what the reader opened. Pure.
 *
 * The top of the board holds every loaded entity nothing loaded contains (or, drilled in, the
 * scope's children). An open container shows a window of its children — the first N in a stable
 * order — and a "+N more" tile for the rest. Its children are drawn inside it (a frame), unless
 * they are all leaves: then it is one card listing them as rows (a table and its columns).
 * Opening a container before its first page lands shows skeleton cards, so the board answers the
 * click at once. An open container holding nothing but one open container is drawn as one island
 * with it (a pass-through), and each open container knows its level of nesting (islands, then
 * sections). A child two open containers would draw is drawn once, by the one that owns it, and
 * as an alias in the other.
 */
import { PassingNodes, type ContainmentIndex } from '@/lib/storeIndex'
import type { LineageNode } from '@/store/canvas'
import {
  DEPTH_MAX, TOP, aliasId, moreTileId, skeletonId,
  type DrawBudget, type EntityDisplay, type VisibleEntity, type VisibleItem, type VisibleTree,
} from './types'
import { serverOrder } from './serverOrder'

export interface VisibleModelInput {
  /** Every loaded node, in store order. */
  nodes: readonly LineageNode[]
  /** id → node (`nodeIndexOf`). */
  nodeIndex: ReadonlyMap<string, LineageNode>
  /** The loaded containment tree (`containmentIndexOf`). */
  containment: ContainmentIndex
  expanded: ReadonlySet<string>
  /** Per container, how many of its children to show; absent = the default window. */
  windows: Readonly<Record<string, number>>
  /** Containers with a page in flight. */
  loading: ReadonlySet<string>
  /** Containers whose last page failed. */
  failed: ReadonlySet<string>
  /** Per container, whether the server has more pages (the store's child pagers). */
  pagerHasMore: (id: string) => boolean | undefined
  /** Drilled into this container: its children are the top of the board. */
  scopeRootId: string | null
  /** The types an entity type may hold (the ontology's `canContain`). */
  canContain: (typeId: string) => readonly string[]
  /** Children shown before a "+N more" tile: in a frame, and as rows. */
  frameWindow: number
  rowsWindow: number
  /** Skeleton cards while a frame's first page loads, at most. */
  skeletonMax?: number
  /** The most children a window may show, in a frame and as rows (Show more adds none past it). */
  windowMax?: { frame: number; rows: number }
  /** Entities at the top of the board not loaded yet (the feed has more; drilled in, the scope's
   *  children not loaded): a tile at the top of the board stands for them. Null count = unknown.
   *  Absent = none. */
  topMore?: { hidden: number | null }
  /** Per container (`TOP`: the top of the board), children drawn beside its window — a reveal's way
   *  down. A child only a reveal brought (no page) is drawn only when kept: warming a search hit up
   *  never shifts a window. */
  kept?: ReadonlyMap<string, ReadonlySet<string>>
  /** What a filter lets the board draw (the search's Show only and Hide): asked of an open
   *  container's children after their order and before its window, and of the top of the board's
   *  (container null). A child kept beside a window always passes. Rows or frame, what is loaded,
   *  empty and skeletons still come from every child: a filter never turns a frame into rows, nor
   *  a container whose loaded children all fail it into one that loads its first page again. */
  filter?: (id: string, container: string | null) => boolean
  /** Per table a column filter narrows (Filter columns): its columns pass while they match it, and
   *  then `filter`. Apart from `filter`, so a column filter leaves the rest of the board, its top
   *  included, as it is. A narrowed table with nothing that passes says so in a row of its own. */
  narrowed?: ReadonlyMap<string, ColumnNarrowing>
  /** The most the board draws — cards, aliases, tiles and skeletons; a table's rows cost nothing.
   *  Room goes to the top of the board first, in reading order, then to each drawn open container
   *  in the order it was opened (`expanded`'s), never before the containers it is drawn in: its
   *  window (no more than it holds) and its tile — known before any page lands, so a landing never
   *  moves room from one container to another, and opening one takes only what is left. A container
   *  past the room draws what fits of its window, or only its tile, which says the board is full.
   *  Children kept beside a window are drawn past it. Absent: no limit. */
  drawMax?: number
  /** How many levels below the top of the board (or the container focused inside) a container may
   *  be drawn open: one that deep is drawn closed and too deep (`VisibleEntity.tooDeep`). Absent:
   *  `DEPTH_MAX`. */
  depthMax?: number
}

/** A table's columns narrowed by name: whether a column matches, and the columns the server found
 *  for the filter that no page brought — drawn while the table is narrowed, taking places in the
 *  window as paged rows do (they match as the server reads names). */
export interface ColumnNarrowing {
  matches: (id: string) => boolean
  found: ReadonlySet<string>
}

/** An entity's name as the server sorts on it: the data's name, whichever the persona shows. */
const nameOf = (node: LineageNode | undefined): string | undefined => node?.data?.label as string | undefined

/** Children in a stable order, the server's (`serverOrder`: by name, code point by code point, then
 *  id) — never the order pages or a draft overlay landed them in, so a reload or a save never
 *  reshuffles a container, and a window is a prefix of the server's pages. */
export function stableOrder(ids: readonly string[], nodeIndex: ReadonlyMap<string, LineageNode>): string[] {
  return [...ids].sort(byName(nodeIndex))
}

const byName = (nodeIndex: ReadonlyMap<string, LineageNode>) => (a: string, b: string) =>
  serverOrder(nameOf(nodeIndex.get(a)), a, nameOf(nodeIndex.get(b)), b)

const NO_CHAIN: readonly string[] = []

/** An open container's children in order, kept per list of loaded children (the containment
 *  index's, the same array until what it holds changes) while each child's node and what it keeps
 *  are the same — opening, closing, Show more, a glide or a page landing elsewhere re-sort nothing
 *  (a container of 100,000 used to be sorted whole on every change of the board), and a child's
 *  name filled in re-sorts its container. */
const SORTED = new WeakMap<readonly string[], {
  /** The node index it was last read with (`serialOf`). */
  serial: number
  /** The node of each child in the list, when it was sorted. */
  nodes: readonly (LineageNode | undefined)[]
  kept: ReadonlySet<string> | undefined
  found: ReadonlySet<string> | undefined
  sorted: string[]
}>()

/** Whether each id's node is still the one remembered for it. */
export const sameNodes = (ids: readonly string[], nodes: readonly (LineageNode | undefined)[], nodeIndex: ReadonlyMap<string, LineageNode>) => {
  for (let i = 0; i < ids.length; i++) if (nodeIndex.get(ids[i]) !== nodes[i]) return false
  return true
}
/** A number for each node index, never given twice: how a cache knows an index again without
 *  keeping it — an index keeps its version's nodes alive, and a container closed long ago would
 *  keep the version it was last drawn in. */
const SERIALS = new WeakMap<ReadonlyMap<string, LineageNode>, number>()
let lastSerial = 0
export function serialOf(nodeIndex: ReadonlyMap<string, LineageNode>): number {
  let serial = SERIALS.get(nodeIndex)
  if (serial === undefined) SERIALS.set(nodeIndex, (serial = ++lastSerial))
  return serial
}
/** The top of the board in order, per loaded graph (its nodes array, its containment, what is kept
 *  at the top). */
const TOP_ORDER = new WeakMap<readonly LineageNode[], { containment: ContainmentIndex; kept: ReadonlySet<string> | undefined; order: string[] }>()

/** `order` — the sorted `before` — with the ids a landing touched placed again: taken out, and
 *  those at the top now put back where they sort. The same array when none was or is at the top. */
function placedAgain(
  order: string[],
  { before, touched }: { before: ReadonlySet<string>; touched: ReadonlySet<string> },
  ids: ReadonlySet<string>,
  nodeIndex: ReadonlyMap<string, LineageNode>,
): string[] {
  const back = stableOrder([...touched].filter((id) => ids.has(id)), nodeIndex)
  let out = false
  for (const id of touched) if (before.has(id)) { out = true; break }
  if (back.length === 0 && !out) return order
  const rest = out ? order.filter((id) => !touched.has(id)) : order
  const compare = byName(nodeIndex)
  const placed: string[] = []
  let i = 0
  for (const id of back) {
    // The first of the rest, from here on, that sorts after it.
    let lo = i
    let hi = rest.length
    while (lo < hi) {
      const mid = (lo + hi) >>> 1
      if (compare(rest[mid], id) < 0) lo = mid + 1
      else hi = mid
    }
    for (; i < lo; i++) placed.push(rest[i])
    placed.push(id)
  }
  for (; i < rest.length; i++) placed.push(rest[i])
  return placed
}

/**
 * The entities that pass a test, in order (`stableOrder`), followed from one landing to the next: a
 * landing's own entities, and those it gave a parent or a loaded parent, are tested and placed
 * again — not every loaded one tested and sorted. `also` is anything else the test reads.
 */
export class PassingInOrder {
  private readonly passing = new PassingNodes()
  private sorted: { ids: ReadonlySet<string>; order: string[] } | null = null

  of(
    nodes: readonly LineageNode[],
    containment: ContainmentIndex,
    nodeIndex: ReadonlyMap<string, LineageNode>,
    test: (node: LineageNode) => boolean,
    also: unknown = null,
  ): string[] {
    const { ids, since } = this.passing.of(nodes, containment, test, also)
    const last = this.sorted
    const order = since && last?.ids === since.before
      ? placedAgain(last.order, since, ids, nodeIndex)
      : stableOrder([...ids], nodeIndex)
    this.sorted = { ids, order }
    return order
  }
}

/** The top of the board, followed from one landing to the next. */
const TOP_PASSING = new PassingInOrder()

/** An open container drawing what it holds inside it (not a rows card). */
const isOpenFrame = (item: VisibleItem | undefined): item is VisibleEntity =>
  item?.kind === 'entity' && item.display === 'frame' && item.expanded

/** Drawn on the board: a loaded entity, not a logical group or a ghost. */
export const isDrawable = (id: string, node: LineageNode | undefined) =>
  !!node && !id.startsWith('logical:') && node.data?.type !== 'ghost'

/** Brought by a reveal (or a search hit warmed up), not by a page: no window counts it. */
export const isRevealOnly = (node: LineageNode | undefined) => node?.data?.viaReveal === true

/** What an entity would draw, worked out once per board: the walk that finds who draws each child
 *  reads it, then `place`. */
interface Want {
  count: number | null
  isContainer: boolean
  open: boolean
  /** Its loaded children — in order where it is open. */
  kids: string[]
  leavesOnly: boolean
  display: EntityDisplay
  window: number
  keptHere: ReadonlySet<string> | undefined
  narrow: ColumnNarrowing | undefined
  /** Loaded children a filter left out. */
  filteredOut: number
  /** What the filters let through, in order: its window takes from these. */
  passing: string[]
  /** The children it draws, in order: its window of what the filters let through, and what is
   *  kept beside it. */
  shown: string[]
}

/** The first `window` of what passes (those a page brought, or the server found for a column
 *  filter), and what is kept beside them, in order. */
function windowOf(passing: readonly string[], window: number, nodeIndex: ReadonlyMap<string, LineageNode>,
  keptHere: ReadonlySet<string> | undefined, foundHere: ReadonlySet<string> | undefined): string[] {
  if (!keptHere && !foundHere) return passing.slice(0, window)
  let paged = 0
  return passing.filter((k) => ((!isRevealOnly(nodeIndex.get(k)) || !!foundHere?.has(k)) && paged++ < window) || !!keptHere?.has(k))
}

/** Open containers waiting for room, the first opened first: a binary heap on their opening order. */
function openingQueue(rank: ReadonlyMap<string, number>) {
  const heap: string[] = []
  const before = (a: string, b: string) => rank.get(a)! < rank.get(b)!
  return {
    get size() { return heap.length },
    push(id: string) {
      heap.push(id)
      for (let i = heap.length - 1; i > 0;) {
        const p = (i - 1) >> 1
        if (!before(heap[i], heap[p])) break
        ;[heap[i], heap[p]] = [heap[p], heap[i]]
        i = p
      }
    },
    pop(): string {
      const first = heap[0]
      const last = heap.pop()!
      if (heap.length > 0) {
        heap[0] = last
        for (let i = 0; ;) {
          const a = 2 * i + 1
          let m = i
          if (a < heap.length && before(heap[a], heap[m])) m = a
          if (a + 1 < heap.length && before(heap[a + 1], heap[m])) m = a + 1
          if (m === i) break
          ;[heap[i], heap[m]] = [heap[m], heap[i]]
          i = m
        }
      }
      return first
    },
  }
}

export function buildVisibleTree(input: VisibleModelInput): VisibleTree {
  const {
    nodes, nodeIndex, containment, expanded, windows, loading, failed, pagerHasMore,
    scopeRootId, canContain, frameWindow, rowsWindow, skeletonMax = 6, topMore, windowMax, kept, filter, narrowed, drawMax,
    depthMax = DEPTH_MAX,
  } = input
  const items = new Map<string, VisibleItem>()
  const children = new Map<string, string[]>()
  const serial = serialOf(nodeIndex)

  const kidsOf = (id: string): string[] => {
    const keptHere = kept?.get(id)
    const foundHere = narrowed?.get(id)?.found
    return (containment.childrenOf.get(id) ?? []).filter((k) => {
      const node = nodeIndex.get(k)
      return isDrawable(k, node) && (!isRevealOnly(node) || !!keptHere?.has(k) || !!foundHere?.has(k))
    })
  }
  const sortedKids = (id: string, loaded: string[]): string[] => {
    const raw = containment.childrenOf.get(id)
    if (!raw) return stableOrder(loaded, nodeIndex)
    const keptHere = kept?.get(id)
    const foundHere = narrowed?.get(id)?.found
    const hit = SORTED.get(raw)
    if (hit && hit.kept === keptHere && hit.found === foundHere && (hit.serial === serial || sameNodes(raw, hit.nodes, nodeIndex))) {
      hit.serial = serial
      return hit.sorted
    }
    const sorted = stableOrder(loaded, nodeIndex)
    SORTED.set(raw, { serial, nodes: raw.map((k) => nodeIndex.get(k)), kept: keptHere, found: foundHere, sorted })
    return sorted
  }

  const childCountOf = (node: LineageNode): number | null => {
    const c = node.data?.childCount
    return typeof c === 'number' && Number.isFinite(c) ? c : null
  }
  const typeHolds = (node: LineageNode) => canContain(String(node.data?.type ?? '')).length > 0
  /** A leaf: the server says nothing is inside, or (count unknown) its type holds nothing. */
  const isLeaf = (id: string): boolean => {
    const node = nodeIndex.get(id)
    if (!node) return true
    if (kidsOf(id).length > 0) return false
    const count = childCountOf(node)
    return count == null ? !typeHolds(node) : count === 0
  }
  /** An open container lists its children as rows when they are all leaves — known from the
   *  loaded ones, or before any land, from its type: every type it holds holds nothing. */
  const opensAsRows = (node: LineageNode, kids: readonly string[]): boolean => {
    if (kids.length > 0) return kids.every(isLeaf)
    const holds = canContain(String(node.data?.type ?? ''))
    return holds.length > 0 && holds.every((t) => canContain(t).length === 0)
  }

  const wants = new Map<string, Want>()
  /** What a container would draw — `shut`: as if closed, where it is too deep to open. */
  const wantOf = (id: string, node: LineageNode, shut = false): Want => {
    const known = shut ? undefined : wants.get(id)
    if (known) return known
    const loadedKids = kidsOf(id)
    const count = childCountOf(node)
    const isContainer = loadedKids.length > 0 || (count == null ? typeHolds(node) : count > 0)
    const open = isContainer && !shut && expanded.has(id)
    // In order only where it shows them: a closed card needs how many, not which first.
    const kids = open ? sortedKids(id, loadedKids) : loadedKids
    // Told by what pages brought: one child a reveal keeps says too little (a folder of a hundred
    // thousand would open as a table's rows because the step kept in it is a table).
    const leavesOnly = opensAsRows(node, kept?.has(id) || narrowed?.has(id) ? kids.filter((k) => !isRevealOnly(nodeIndex.get(k))) : kids)
    const display: EntityDisplay = !open ? 'card' : leavesOnly ? 'rows' : 'frame'
    const window = Math.max(0, windows[id] ?? (display === 'rows' ? rowsWindow : frameWindow))
    const keptHere = kept?.get(id)
    const narrow = open ? narrowed?.get(id) : undefined
    const foundHere = narrow?.found
    // What the filters let through, in order: the window takes from these. A narrowed table's
    // columns pass when they match it (or the server found them), and then the board's filter.
    const passing = open && (filter || narrow)
      ? kids.filter((k) => !!keptHere?.has(k)
        || ((!narrow || narrow.found.has(k) || narrow.matches(k)) && (!filter || filter(k, id))))
      : kids
    // The window takes the first children pages (or a column filter's ask) brought; what is kept is
    // drawn beside it, in order.
    const shown = !open ? [] : windowOf(passing, window, nodeIndex, keptHere, foundHere)
    const want: Want = { count, isContainer, open, kids, leavesOnly, display, window, keptHere, narrow, filteredOut: kids.length - passing.length, passing, shown }
    if (!shut) wants.set(id, want)
    return want
  }

  /** The entities on the way to the one walked or placed — the focus first: met again (a cycle),
   *  one is a loop tile where it closes, never drawn inside itself. */
  const visiting = new Set<string>()
  if (scopeRootId && nodeIndex.has(scopeRootId)) visiting.add(scopeRootId)

  // ── Pass 1: who draws each child ───────────────────────────────────────────
  // A child two open containers would draw (it has two parents, or one of them is the top of the
  // board) is drawn once, by the one that owns it: the parent `parentEdgeOf` names, when that one
  // would draw it — the parent a reveal, the trail and the filters follow, so opening another never
  // moves it — else the first in reading order, the top of the board first. Rows count: a leaf
  // listed in a table and drawn as a card elsewhere is listed there all the same, but it is one
  // item, its owner's. Every other open container draws an alias in its place.
  /** Child → the container that draws it (`TOP`: the top of the board). */
  const ownerOf = new Map<string, string>()
  /** Child → every container that would draw it, in reading order, where two would. */
  let shared: Map<string, string[]> | undefined
  const claim = (kid: string, by: string) => {
    const first = ownerOf.get(kid)
    if (first === undefined) { ownerOf.set(kid, by); return }
    if (first === by) return
    shared ??= new Map()
    const all = shared.get(kid)
    if (!all) shared.set(kid, [first, by])
    else if (!all.includes(by)) all.push(by)
  }
  /** The fewest levels the walk came to each entity by. */
  const walkedAt = new Map<string, number>()
  /** As `place` walks the board: each open container once — again when a shorter way comes to it,
   *  so whatever `place` draws above the cap was walked — never into one on the way to it (nor
   *  into the focus, at the top of its own board when it holds itself), and never into one at the
   *  cap. */
  const walk = (id: string, depth: number): void => {
    const node = nodeIndex.get(id)
    const before = walkedAt.get(id)
    if (!node || visiting.has(id) || (before !== undefined && before <= depth)) return
    walkedAt.set(id, depth)
    if (depth >= depthMax) return
    const want = wantOf(id, node)
    if (!want.open) return
    visiting.add(id)
    for (const kid of want.shown) {
      if (visiting.has(kid)) continue
      claim(kid, id)
      if (want.display === 'frame') walk(kid, depth + 1)
    }
    visiting.delete(id)
  }

  /** Per open container the board had no room for all its window: how much of it, and what it
   *  draws. */
  let cut: Map<string, { to: number; list: string[] }> | undefined
  /** Roots the board had no room for: the top's tile stands for them. */
  let cutRoots: Set<string> | undefined

  // ── Pass 2: place what is drawn ────────────────────────────────────────────
  const place = (id: string, parentId: string | null, depth: number): void => {
    const node = nodeIndex.get(id)
    if (!node || visiting.has(id)) return
    visiting.add(id)
    // At the cap a container is drawn closed, whatever was opened — also one the walk came to by a
    // shorter way than the one it is drawn on (its owner sits deeper). Focus inside opens it.
    const tooDeep = depth >= depthMax
    const want = wantOf(id, node, tooDeep)
    const { count, isContainer, open, kids, leavesOnly, display, window, keptHere, narrow, filteredOut } = want
    const short = open ? cut?.get(id) : undefined
    const shown = short?.list ?? want.shown
    const isLoading = loading.has(id)
    const isFailed = failed.has(id)
    const total = count != null ? Math.max(count, kids.length) : null
    // No page read yet and nothing counted: a container a reveal went through holds more than the
    // step it keeps, as far as anyone knows.
    const moreOnServer = pagerHasMore(id) ?? (total != null ? total > kids.length : !!keptHere)
    // Skeleton cards stand for a frame's first page while it loads.
    const skeletons = open && display === 'frame' && kids.length === 0
      && (isLoading || (!isFailed && pagerHasMore(id) === undefined && (count ?? 1) > 0))
    const hidden = !open ? 0
      : total != null ? total - shown.length
      : kids.length - shown.length > 0 ? kids.length - shown.length
      // Short of room before its first page lands: what it holds is behind its tile.
      : moreOnServer || (short && skeletons) ? null : 0
    // Short of room, with more that passes left out than a filter would.
    const full = !!short && (hidden == null || hidden > filteredOut)
    const entity: VisibleEntity = {
      kind: 'entity', id, parentId, depth, display, expanded: open, isContainer, deep: isContainer && !leavesOnly,
      childCount: count, loadedChildren: kids.length,
      rows: display === 'rows' ? shown : [],
      hiddenChildren: hidden, loading: isLoading, failed: isFailed,
      empty: open && kids.length === 0 && !isLoading && !isFailed && (count === 0 || pagerHasMore(id) === false),
      passThrough: false, chain: NO_CHAIN, level: 0,
      // Capped only with more that passes left: what a filter left out, Focus inside leaves out too.
      // Short of room on the board, Show more can add none either.
      capped: full || (open && windowMax != null && window >= windowMax[display === 'rows' ? 'rows' : 'frame'] && (hidden == null || hidden > filteredOut)),
      ...(full ? { cutTo: short!.to } : {}),
      ...(filteredOut > 0 ? { filteredOut } : {}),
      ...(narrow ? { narrowed: pagerHasMore(id) === false ? 'complete' as const : 'partial' as const } : {}),
      ...(tooDeep && isContainer ? { tooDeep: true } : {}),
    }
    items.set(id, entity)

    if (open && display === 'rows') {
      shown.forEach((rowId, index) => {
        // A leaf another container owns stays listed here; its one item is that container's.
        const owner = ownerOf.get(rowId)
        if (owner === undefined || owner === id) items.set(rowId, { kind: 'row', id: rowId, parentId: id, depth: depth + 1, index })
      })
    } else if (open) {
      const drawn: string[] = []
      for (const kid of shown) {
        const alias = aliasId(id, kid)
        if (visiting.has(kid)) {
          // On the way here (a containment cycle): a tile that says it holds this, and where it is
          // drawn (the focus is drawn nowhere).
          items.set(alias, { kind: 'alias', id: alias, parentId: id, depth: depth + 1, of: kid, owner: items.get(kid)?.parentId ?? null, loop: true })
          drawn.push(alias)
          continue
        }
        const owner = ownerOf.get(kid)
        if (owner === undefined || owner === id) {
          place(kid, id, depth + 1)
          if (items.get(kid)?.parentId === id) drawn.push(kid)
        } else {
          // Drawn where it is owned: here, a card that says so.
          items.set(alias, { kind: 'alias', id: alias, parentId: id, depth: depth + 1, of: kid, owner: owner === TOP ? null : owner })
          drawn.push(alias)
        }
      }
      if (skeletons) {
        // No more than the board has room for (with none, only its tile).
        const n = short ? Math.min(skeletonMax, short.to, count ?? 3) : Math.max(1, Math.min(skeletonMax, window, count ?? 3))
        for (let i = 0; i < n; i++) {
          const sid = skeletonId(id, i)
          items.set(sid, { kind: 'skeleton', id: sid, parentId: id, depth: depth + 1, index: i })
          drawn.push(sid)
        }
      }
      if (hidden == null || hidden > 0) {
        const mid = moreTileId(id)
        items.set(mid, {
          kind: 'more', id: mid, parentId: id, ownerId: id, depth: depth + 1, hidden,
          ...(entity.capped ? { capped: true, shown: shown.length } : {}),
          ...(filteredOut > 0 ? { left: filteredOut } : {}),
          ...(full ? { full: true } : {}),
        })
        drawn.push(mid)
      }
      children.set(id, drawn)
      const only = drawn.length === 1 ? items.get(drawn[0]) : undefined
      entity.passThrough = display === 'frame' && hidden === 0 && isOpenFrame(only)
    }
    visiting.delete(id)
  }

  /** Each open container's level, and each island's chain of pass-throughs — top down. */
  const finish = (id: string, chain: readonly string[], level: number): void => {
    const entity = items.get(id) as VisibleEntity
    if (entity.passThrough) {
      const inner = children.get(id)![0]
      finish(inner, [...chain, id], level)
      entity.level = (items.get(inner) as VisibleEntity).level
      return
    }
    entity.chain = chain.length > 0 ? chain : NO_CHAIN
    entity.level = level
    for (const kid of children.get(id) ?? []) if (isOpenFrame(items.get(kid))) finish(kid, NO_CHAIN, level + 1)
  }

  let rootIds: string[]
  if (scopeRootId && nodeIndex.has(scopeRootId)) {
    rootIds = sortedKids(scopeRootId, kidsOf(scopeRootId))
  } else {
    const keptTop = kept?.get(TOP)
    // The same loaded graph, the same top: found and sorted once (it was sorted whole on every
    // change of the board, a thousand roots and more at every open and close).
    const hit = TOP_ORDER.get(nodes)
    if (hit && hit.containment === containment && hit.kept === keptTop) rootIds = hit.order
    else {
      const atTop = (n: LineageNode) => {
        if (!isDrawable(n.id, n) || (isRevealOnly(n) && !keptTop?.has(n.id))) return false
        const parentEdge = containment.parentEdgeOf.get(n.id)
        return !parentEdge || !nodeIndex.has(parentEdge.source)
      }
      rootIds = TOP_PASSING.of(nodes, containment, nodeIndex, atTop, keptTop)
      TOP_ORDER.set(nodes, { containment, kept: keptTop, order: rootIds })
    }
  }
  // The top of the board is filtered as a container's children are; what a reveal keeps there passes.
  const keptAtTop = kept?.get(scopeRootId && nodeIndex.has(scopeRootId) ? scopeRootId : TOP)
  const leftOut = new Set<string>()
  const tops: string[] = []
  for (const id of rootIds) {
    if (filter && !keptAtTop?.has(id) && !filter(id, null)) leftOut.add(id)
    else tops.push(id)
  }
  for (const id of tops) claim(id, TOP)
  for (const id of tops) walk(id, 0)

  // ── The budget: how much of what each would draw the board has room for ────
  let budget: DrawBudget | undefined
  /** Whether a container (`TOP`: the top of the board) draws a child it would, within its room. */
  let draws: ((by: string, kid: string) => boolean) | undefined
  if (drawMax != null) {
    // The top's tile is held back: it may be drawn whatever else is.
    let room = Math.max(0, drawMax - 1)
    // The top of the board first, in reading order; what a reveal keeps there costs nothing.
    for (const id of tops) {
      if (keptAtTop?.has(id)) continue
      if (room > 0) room--
      else (cutRoots ??= new Set()).add(id)
    }
    // Then each drawn open container, in the order it was opened — once a container drawing it has
    // had its room, so never before the containers it is drawn in.
    const rank = new Map<string, number>()
    for (const id of expanded) rank.set(id, rank.size)
    const queue = openingQueue(rank)
    const reached = new Set<string>()
    const reach = (id: string) => {
      if (reached.has(id)) return
      reached.add(id)
      // A table's rows cost nothing: only frames wait for room.
      if (wants.get(id)?.display === 'frame') queue.push(id)
    }
    for (const id of tops) if (!cutRoots?.has(id)) reach(id)
    const grants = new Map<string, { want: number; got: number }>()
    while (queue.size > 0) {
      const id = queue.pop()
      const want = wants.get(id)!
      // Its window, no more than it holds, and its tile when it may draw one — more than its window,
      // a count not known, a filter, or children still to land (beside their skeletons): set before
      // any page lands, so a landing takes room from no other container (it may give one back).
      const total = want.count != null ? Math.max(want.count, want.kids.length) : null
      const ask = (total != null ? Math.min(want.window, total) : want.window)
        + (total == null || total > want.window || want.kids.length < total || filter ? 1 : 0)
      const got = Math.min(ask, room)
      room -= got
      grants.set(id, { want: ask, got })
      let list = want.shown
      if (got < ask) {
        // What fits, its tile taking a place (with no room at all, its tile is drawn all the same);
        // what is kept is drawn beside it.
        const to = Math.max(0, got - 1)
        list = windowOf(want.passing, to, nodeIndex, want.keptHere, want.narrow?.found)
        ;(cut ??= new Map()).set(id, { to, list })
      }
      for (const kid of list) if (ownerOf.get(kid) === id || shared?.get(kid)?.includes(id)) reach(kid)
    }
    budget = { room, grants }
    draws = (by, kid) => by === TOP ? !cutRoots?.has(kid)
      : reached.has(by) && (cut?.get(by)?.list ?? wants.get(by)!.shown).includes(kid)
  }

  // Who draws a child two would: the top of the board keeps what is at it; else the parent
  // `parentEdgeOf` names, else the first in reading order — of those with room for it.
  for (const [kid, by] of shared ?? []) {
    const drawing = draws ? by.filter((c) => draws!(c, kid)) : by
    if (drawing.length === 0) continue
    if (drawing[0] === TOP) { ownerOf.set(kid, TOP); continue }
    const primary = containment.parentEdgeOf.get(kid)?.source
    ownerOf.set(kid, primary !== undefined && drawing.includes(primary) ? primary : drawing[0])
  }
  // A child is drawn by its owner only where that owner is drawn, and open: above the cap. Two ways
  // that fails: a loop of containment the store's first edge enters from inside (that edge names
  // the parent) leaves its members owned by each other; and an owner the walk reached by a shortcut
  // can be drawn, by its own owner, at the cap — closed. Where so, the child is drawn by a parent
  // that is drawn and open without it — the one `parentEdgeOf` names if it can, else the first in
  // reading order — the one the walk reached first mended first.
  if (shared) {
    /** How deep an entity is drawn, its owners leading to the top of the board, each with room for
     *  the next and open above the cap: null where they don't. */
    let placedAt = new Map<string, number | null>()
    const depthOf = (id: string): number | null => {
      const way: string[] = []
      const onWay = new Set<string>()
      let holder: number | null
      for (let at = id; ;) {
        const known = placedAt.get(at)
        if (known !== undefined) {
          if (way.length === 0) return known
          holder = known
          break
        }
        if (onWay.has(at)) { holder = null; break }
        way.push(at)
        onWay.add(at)
        const by = ownerOf.get(at)
        if (by === undefined || (draws && !draws(by, at))) { holder = null; break }
        if (by === TOP) { holder = -1; break }
        at = by
      }
      // Down the way, each a level below what holds it — if that opens.
      for (let i = way.length - 1; i >= 0; i--) {
        holder = holder === null || holder >= depthMax ? null : holder + 1
        placedAt.set(way[i], holder)
      }
      return holder
    }
    const opens = (c: string) => {
      if (c === TOP) return true
      const d = depthOf(c)
      return d !== null && d < depthMax
    }
    // Mended one at a time until none is left that can be; each mends what hangs from it.
    for (let again = true; again;) {
      again = false
      for (const kid of ownerOf.keys()) {
        const by = shared.get(kid)
        if (!by || depthOf(kid) !== null) continue
        const drawing = draws ? by.filter((c) => draws!(c, kid)) : by
        const primary = containment.parentEdgeOf.get(kid)?.source
        const pick = [...(primary !== undefined && drawing.includes(primary) ? [primary] : []), ...drawing].find(opens)
        if (pick === undefined) continue
        ownerOf.set(kid, pick)
        placedAt = new Map()
        again = true
      }
    }
  }
  const roots: string[] = []
  for (const id of tops) {
    if (cutRoots?.has(id)) continue
    if (visiting.has(id)) {
      // The focus holds itself: met again at the top of its own board, a loop tile.
      const alias = aliasId(id, id)
      items.set(alias, { kind: 'alias', id: alias, parentId: null, depth: 0, of: id, owner: null, loop: true })
      roots.push(alias)
      continue
    }
    place(id, null, 0)
    if (items.has(id)) roots.push(id)
  }
  for (const id of roots) if (isOpenFrame(items.get(id))) finish(id, NO_CHAIN, 1)
  const notLoaded = topMore != null && (topMore.hidden == null || topMore.hidden > 0)
  const cutAtTop = cutRoots?.size ?? 0
  if (notLoaded || leftOut.size > 0 || cutAtTop > 0) {
    const mid = moreTileId(null)
    // Filtered, how many of those not loaded would pass is not known.
    const hidden = notLoaded ? (filter || topMore!.hidden == null ? null : topMore!.hidden + cutAtTop) : leftOut.size + cutAtTop
    items.set(mid, {
      kind: 'more', id: mid, parentId: null, ownerId: null, depth: 0, hidden,
      ...(leftOut.size > 0 ? { left: leftOut.size } : {}),
      ...(cutAtTop > 0 ? { full: true } : {}),
    })
    roots.push(mid)
  }
  // Roots short of room no other container draws: their lines end at the top's tile.
  for (const id of cutRoots ?? []) if (!items.has(id)) leftOut.add(id)
  return { roots, items, children, ...(leftOut.size > 0 ? { leftOut } : {}), ...(budget ? { budget } : {}) }
}
