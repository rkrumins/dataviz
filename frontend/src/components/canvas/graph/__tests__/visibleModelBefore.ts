/**
 * The board's visible tree as `buildVisibleTree` built it before shared children were drawn once
 * (R5.3) — kept, unchanged, as the oracle: with no child two open containers would draw, the two
 * must agree exactly, the order of `items` included.
 */
import type { ContainmentIndex } from '@/lib/storeIndex'
import type { LineageNode } from '@/store/canvas'
import { isDrawable, isRevealOnly, stableOrder, type VisibleModelInput } from '../model/visibleModel'
import {
  TOP, moreTileId, skeletonId,
  type EntityDisplay, type VisibleEntity, type VisibleItem, type VisibleTree,
} from '../model/types'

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

export function buildVisibleTreeBefore(input: VisibleModelInput): VisibleTree {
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
