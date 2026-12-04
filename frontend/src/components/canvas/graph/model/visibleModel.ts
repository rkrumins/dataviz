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
 * sections).
 */
import type { ContainmentIndex } from '@/lib/storeIndex'
import type { LineageNode } from '@/store/canvas'
import {
  TOP, moreTileId, skeletonId,
  type EntityDisplay, type VisibleEntity, type VisibleItem, type VisibleTree,
} from './types'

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
}

/** A table's columns narrowed by name: whether a column matches, and the columns the server found
 *  for the filter that no page brought — drawn while the table is narrowed, taking places in the
 *  window as paged rows do (they match as the server reads names). */
export interface ColumnNarrowing {
  matches: (id: string) => boolean
  found: ReadonlySet<string>
}

/** Natural order ("table_2" before "table_10"), case-insensitive. */
const COLLATOR = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' })

function labelOf(node: LineageNode | undefined, id: string): string {
  return ((node?.data?.label as string | undefined) ?? id) || id
}

/** Children in a stable order: by name, then id — never the order pages or a draft overlay landed
 *  them in, so a reload or a save never reshuffles a container. */
export function stableOrder(ids: readonly string[], nodeIndex: ReadonlyMap<string, LineageNode>): string[] {
  return [...ids].sort((a, b) => {
    const byName = COLLATOR.compare(labelOf(nodeIndex.get(a), a), labelOf(nodeIndex.get(b), b))
    return byName !== 0 ? byName : a < b ? -1 : a > b ? 1 : 0
  })
}

const NO_CHAIN: readonly string[] = []

/** An open container's children in order, kept per list of loaded children (the containment
 *  index's, the same array until what it holds changes) while what is loaded and what it keeps are
 *  the same — opening, closing, Show more or a glide re-sort nothing (a container of 100,000 used
 *  to be sorted whole on every change of the board). */
const SORTED = new WeakMap<readonly string[], { nodeIndex: ReadonlyMap<string, LineageNode>; kept: ReadonlySet<string> | undefined; found: ReadonlySet<string> | undefined; sorted: string[] }>()
/** The top of the board in order, per loaded graph (its nodes array, its containment, what is kept
 *  at the top). */
const TOP_ORDER = new WeakMap<readonly LineageNode[], { containment: ContainmentIndex; kept: ReadonlySet<string> | undefined; order: string[] }>()

/** An open container drawing what it holds inside it (not a rows card). */
const isOpenFrame = (item: VisibleItem | undefined): item is VisibleEntity =>
  item?.kind === 'entity' && item.display === 'frame' && item.expanded

/** Drawn on the board: a loaded entity, not a logical group or a ghost. */
export const isDrawable = (id: string, node: LineageNode | undefined) =>
  !!node && !id.startsWith('logical:') && node.data?.type !== 'ghost'

/** Brought by a reveal (or a search hit warmed up), not by a page: no window counts it. */
export const isRevealOnly = (node: LineageNode | undefined) => node?.data?.viaReveal === true

export function buildVisibleTree(input: VisibleModelInput): VisibleTree {
  const {
    nodes, nodeIndex, containment, expanded, windows, loading, failed, pagerHasMore,
    scopeRootId, canContain, frameWindow, rowsWindow, skeletonMax = 6, topMore, windowMax, kept, filter, narrowed,
  } = input
  const items = new Map<string, VisibleItem>()
  const children = new Map<string, string[]>()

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
    if (hit && hit.nodeIndex === nodeIndex && hit.kept === keptHere && hit.found === foundHere) return hit.sorted
    const sorted = stableOrder(loaded, nodeIndex)
    SORTED.set(raw, { nodeIndex, kept: keptHere, found: foundHere, sorted })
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

  const visiting = new Set<string>()

  const place = (id: string, parentId: string | null, depth: number): void => {
    const node = nodeIndex.get(id)
    if (!node || visiting.has(id)) return
    visiting.add(id)
    const loadedKids = kidsOf(id)
    const count = childCountOf(node)
    const isContainer = loadedKids.length > 0 || (count == null ? typeHolds(node) : count > 0)
    const open = isContainer && expanded.has(id)
    // In order only where it shows them: a closed card needs how many, not which first.
    const kids = open ? sortedKids(id, loadedKids) : loadedKids
    const isLoading = loading.has(id)
    const isFailed = failed.has(id)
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
    const filteredOut = kids.length - passing.length
    let paged = 0
    // The window takes the first children pages (or a column filter's ask) brought; what is kept is
    // drawn beside it, in order.
    const shown = !open ? [] : !keptHere && !foundHere ? passing.slice(0, window)
      : passing.filter((k) => ((!isRevealOnly(nodeIndex.get(k)) || !!foundHere?.has(k)) && paged++ < window) || !!keptHere?.has(k))
    const total = count != null ? Math.max(count, kids.length) : null
    // No page read yet and nothing counted: a container a reveal went through holds more than the
    // step it keeps, as far as anyone knows.
    const moreOnServer = pagerHasMore(id) ?? (total != null ? total > kids.length : !!keptHere)
    const hidden = !open ? 0
      : total != null ? total - shown.length
      : kids.length - shown.length > 0 ? kids.length - shown.length
      : moreOnServer ? null : 0
    const entity: VisibleEntity = {
      kind: 'entity', id, parentId, depth, display, expanded: open, isContainer, deep: isContainer && !leavesOnly,
      childCount: count, loadedChildren: kids.length,
      rows: display === 'rows' ? shown : [],
      hiddenChildren: hidden, loading: isLoading, failed: isFailed,
      empty: open && kids.length === 0 && !isLoading && !isFailed && (count === 0 || pagerHasMore(id) === false),
      passThrough: false, chain: NO_CHAIN, level: 0,
      // Capped only with more that passes left: what a filter left out, Focus inside leaves out too.
      capped: open && windowMax != null && window >= windowMax[display === 'rows' ? 'rows' : 'frame'] && (hidden == null || hidden > filteredOut),
      ...(filteredOut > 0 ? { filteredOut } : {}),
      ...(narrow ? { narrowed: pagerHasMore(id) === false ? 'complete' as const : 'partial' as const } : {}),
    }
    items.set(id, entity)

    if (open && display === 'rows') {
      shown.forEach((rowId, index) => {
        items.set(rowId, { kind: 'row', id: rowId, parentId: id, depth: depth + 1, index })
      })
    } else if (open) {
      const drawn: string[] = []
      for (const kid of shown) {
        place(kid, id, depth + 1)
        // Placed here — not an entity already on the path to it (a containment cycle).
        if (items.get(kid)?.parentId === id) drawn.push(kid)
      }
      if (kids.length === 0 && (isLoading || (!isFailed && pagerHasMore(id) === undefined && (count ?? 1) > 0))) {
        const n = Math.max(1, Math.min(skeletonMax, window, count ?? 3))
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
      const top: string[] = []
      for (const n of nodes) {
        if (!isDrawable(n.id, n) || (isRevealOnly(n) && !keptTop?.has(n.id))) continue
        const parentEdge = containment.parentEdgeOf.get(n.id)
        if (!parentEdge || !nodeIndex.has(parentEdge.source)) top.push(n.id)
      }
      rootIds = stableOrder(top, nodeIndex)
      TOP_ORDER.set(nodes, { containment, kept: keptTop, order: rootIds })
    }
  }
  const roots: string[] = []
  // The top of the board is filtered as a container's children are; what a reveal keeps there passes.
  const keptAtTop = kept?.get(scopeRootId && nodeIndex.has(scopeRootId) ? scopeRootId : TOP)
  const leftOut = new Set<string>()
  for (const id of rootIds) {
    if (filter && !keptAtTop?.has(id) && !filter(id, null)) { leftOut.add(id); continue }
    place(id, null, 0)
    if (items.has(id)) roots.push(id)
  }
  for (const id of roots) if (isOpenFrame(items.get(id))) finish(id, NO_CHAIN, 1)
  const notLoaded = topMore != null && (topMore.hidden == null || topMore.hidden > 0)
  if (notLoaded || leftOut.size > 0) {
    const mid = moreTileId(null)
    // Filtered, how many of those not loaded would pass is not known.
    const hidden = notLoaded ? (filter ? null : topMore!.hidden) : leftOut.size
    items.set(mid, { kind: 'more', id: mid, parentId: null, ownerId: null, depth: 0, hidden, ...(leftOut.size > 0 ? { left: leftOut.size } : {}) })
    roots.push(mid)
  }
  return { roots, items, children, ...(leftOut.size > 0 ? { leftOut } : {}) }
}
