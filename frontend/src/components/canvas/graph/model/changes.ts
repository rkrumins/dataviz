/**
 * Where a draft's changes sit on the board: every container above a changed entity (as loaded),
 * with the child on the way down to it — so a closed card can say something inside it changed, and
 * an open one whose window leaves the changed child out can say so on its "+N more".
 */
import type { VisibleTree } from './types'

/** The most changed entities walked up; past it, the rest still mark their own cards. */
export const CHANGES_MAX = 5_000
/** The deepest walk up. */
const DEPTH_MAX = 64

/** Per container, its children on the way down to a change (a changed entity itself, when it is a
 *  direct child). Each walk ends at a root, a cycle or 64 steps up, or where an earlier one went. */
export function changedAncestors(
  ids: Iterable<string>,
  parentOf: (id: string) => string | undefined,
  cap = CHANGES_MAX,
): Map<string, Set<string>> {
  const out = new Map<string, Set<string>>()
  let walked = 0
  for (const id of ids) {
    if (walked++ >= cap) break
    const seen = new Set([id])
    let child = id
    for (let p = parentOf(child), depth = 0; p && !seen.has(p) && depth < DEPTH_MAX; p = parentOf(child), depth++) {
      seen.add(p)
      const kids = out.get(p)
      if (kids?.has(child)) break
      if (kids) kids.add(child)
      else out.set(p, new Set([child]))
      child = p
    }
  }
  return out
}

/** What the board says of them: the closed cards holding a change (`inside`), and the open
 *  containers whose window leaves a changed child out (`behind`: their "+N more", or a rows card's
 *  footer). A container not drawn says nothing — the drawn one above it does. */
export function changeMarks(
  tree: VisibleTree,
  changed: ReadonlyMap<string, ReadonlySet<string>>,
): { inside: Set<string>; behind: Set<string> } {
  const inside = new Set<string>()
  const behind = new Set<string>()
  for (const [id, kids] of changed) {
    const item = tree.items.get(id)
    if (item?.kind !== 'entity') continue
    if (!item.expanded) inside.add(id)
    else for (const kid of kids) if (!tree.items.has(kid)) { behind.add(id); break }
  }
  return { inside, behind }
}
