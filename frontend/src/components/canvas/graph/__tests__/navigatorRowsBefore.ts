/**
 * The navigator's rows as `navigatorRows` listed them before they followed landings (R5.7b) —
 * kept, unchanged, as the oracle: for any loaded graph, the two must agree exactly.
 */
import type { ContainmentIndex } from '@/lib/storeIndex'
import type { LineageNode } from '@/store/canvas'
import { isDrawable, isRevealOnly, stableOrder } from '../model/visibleModel'
import { SEARCH_MAX, type Navigator, type NavigatorInput, type NavRow, type RowPlace } from '../navigator/navigatorRows'

const NO_ANCESTORS: readonly string[] = []
const NO_KIDS: readonly string[] = []

// What is loaded changes far less often than what is open: a container's drawable children in
// order, and the top level, are kept per loaded graph (per node index and containment index — both
// new objects when anything loads), so opening, closing or panning reuses them.
const kidsCache = new WeakMap<ReadonlyMap<string, LineageNode>, WeakMap<readonly string[], readonly string[]>>()
const rootsCache = new WeakMap<ReadonlyMap<string, LineageNode>, WeakMap<ContainmentIndex, readonly string[]>>()

function sortedKids(id: string, containment: ContainmentIndex, nodeIndex: ReadonlyMap<string, LineageNode>): readonly string[] {
  const raw = containment.childrenOf.get(id)
  if (!raw || raw.length === 0) return NO_KIDS
  let byIndex = kidsCache.get(nodeIndex)
  if (!byIndex) kidsCache.set(nodeIndex, (byIndex = new WeakMap()))
  let kids = byIndex.get(raw)
  if (!kids) byIndex.set(raw, (kids = stableOrder(raw.filter((k) => isDrawable(k, nodeIndex.get(k))), nodeIndex)))
  return kids
}

function topLevel(nodes: readonly LineageNode[], containment: ContainmentIndex, nodeIndex: ReadonlyMap<string, LineageNode>): readonly string[] {
  let byContainment = rootsCache.get(nodeIndex)
  if (!byContainment) rootsCache.set(nodeIndex, (byContainment = new WeakMap()))
  let roots = byContainment.get(containment)
  if (!roots) {
    const top = nodes.filter((n) => {
      if (!isDrawable(n.id, n)) return false
      const p = containment.parentEdgeOf.get(n.id)?.source
      return !p || !nodeIndex.has(p)
    }).map((n) => n.id)
    byContainment.set(containment, (roots = stableOrder(top, nodeIndex)))
  }
  return roots
}

export function navigatorRowsBefore(input: NavigatorInput): Navigator {
  const { nodes, nodeIndex, containment, expanded, scope, visible, canContain, pagerHasMore, nameOf } = input
  const query = (input.query ?? '').trim().toLowerCase()
  const parentOf = (id: string) => {
    const p = containment.parentEdgeOf.get(id)?.source
    return p && nodeIndex.has(p) ? p : undefined
  }
  // What only a reveal brought (a search hit warmed up, the way to one) is listed once the board
  // draws it — so warming a hit up never shifts the list.
  const listedHere = (id: string) => !isRevealOnly(nodeIndex.get(id)) || visible.items.has(id)

  // Search: what matches, and every container above it — opened.
  let keep: Set<string> | null = null
  let matched: Set<string> | null = null
  let matches = 0
  if (query) {
    keep = new Set()
    matched = new Set()
    for (const n of nodes) {
      if (!isDrawable(n.id, n) || !listedHere(n.id) || !nameOf(n.id).toLowerCase().includes(query)) continue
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
  const rows: NavRow[] = []
  const visiting = new Set<string>()

  const visit = (ids: readonly string[], depth: number, ancestors: readonly string[], inScope: boolean) => {
    const listed = ids.filter((id) => (!keep || keep.has(id)) && listedHere(id))
    listed.forEach((id, i) => {
      const node = nodeIndex.get(id)
      if (!node || visiting.has(id)) return
      const all = sortedKids(id, containment, nodeIndex)
      const c = node.data?.childCount
      const count = typeof c === 'number' && Number.isFinite(c) ? c : null
      const isContainer = all.length > 0 || (count == null ? canContain(String(node.data?.type ?? '')).length > 0 : count > 0)
      const open = isContainer && (keep ? all.some((k) => keep!.has(k)) : expanded.has(id) || steps.has(id))
      const place: RowPlace = steps.has(id) ? 'scope'
        : visible.items.has(id) ? 'board'
        : inScope ? 'hidden' : 'outside'
      rows.push({
        kind: 'entity', id, depth, open, isContainer, count, place,
        posInSet: i + 1, setSize: listed.length, ancestors, match: matched?.has(id) ?? false,
      })
      if (!open) return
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

  visit(topLevel(nodes, containment, nodeIndex), 0, NO_ANCESTORS, scope.length === 0)
  return { rows, matches }
}
