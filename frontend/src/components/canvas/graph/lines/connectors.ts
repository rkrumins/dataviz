/**
 * The tree's branches: from the foot of each open card, one smooth curve to the head of each card
 * in the row below it — an open child, a closed one, or the deck the rest fold into — from what the
 * tree layout says hangs where (`TreeChild` rows) and where the boxes are now, so the branches
 * follow cards as they glide. Pure.
 *
 * Where the reader is lights one route over them: the branches from the top of the board down to
 * it, card by card (`pathConnector`) — into the deck it is folded in, when it is — and the
 * branches of everything that hangs below it (`subtreeParents`).
 */
import type { Box, TreeChild } from '../layout/board'
import type { Point } from './geometry'

export interface Branch {
  /** `parent>child`. */
  id: string
  parent: string
  child: string
  kind: TreeChild['kind']
  d: string
  /** Where it leaves its parent and reaches its child. */
  from: Point
  to: Point
}

type Rows = ReadonlyMap<string | null, readonly TreeChild[]>

const f = (n: number) => Math.round(n * 10) / 10

/** A branch: straight down out of the parent, easing across, straight down into the child. */
export function branchPath(from: Point, to: Point): string {
  const mid = (from.y + to.y) / 2
  return `M ${f(from.x)} ${f(from.y)} C ${f(from.x)} ${f(mid)} ${f(to.x)} ${f(mid)} ${f(to.x)} ${f(to.y)}`
}

const footOf = (b: Box): Point => ({ x: b.x + b.w / 2, y: b.y + b.h })
const headOf = (b: Box): Point => ({ x: b.x + b.w / 2, y: b.y })

export function treeBranches(rows: Rows, boxOf: (id: string) => Box | undefined): Branch[] {
  const out: Branch[] = []
  for (const [parent, row] of rows) {
    if (parent == null) continue
    const p = boxOf(parent)
    if (!p) continue
    const from = footOf(p)
    for (const c of row) {
      const b = boxOf(c.id)
      if (!b) continue
      const to = headOf(b)
      out.push({ id: `${parent}>${c.id}`, parent, child: c.id, kind: c.kind, d: branchPath(from, to), from, to })
    }
  }
  return out
}

/** The route down to where the reader is: for each open card on its path (outermost first, the
 *  last entry where the reader is), the branch to the next card on the way — or to the deck it is
 *  folded in. Null when no step of it is drawn. */
export function pathConnector(
  rows: Rows,
  boxOf: (id: string) => Box | undefined,
  path: readonly string[],
  foldedTo?: ReadonlyMap<string, string>,
): string | null {
  const parts: string[] = []
  for (let i = 0; i + 1 < path.length; i++) {
    const row = rows.get(path[i])
    const p = row && boxOf(path[i])
    if (!row || !p) continue
    const next = foldedTo?.get(path[i + 1]) ?? path[i + 1]
    const b = row.some((c) => c.id === next) ? boxOf(next) : undefined
    if (b) parts.push(branchPath(footOf(p), headOf(b)))
  }
  return parts.length > 0 ? parts.join(' ') : null
}

/** The open cards whose branches hang below `root`, it among them: what lights with it. */
export function subtreeParents(rows: Rows, root: string): Set<string> {
  const out = new Set<string>()
  const visit = (id: string) => {
    const row = rows.get(id)
    if (!row || out.has(id)) return
    out.add(id)
    for (const c of row) if (c.kind === 'branch') visit(c.id)
  }
  visit(root)
  return out
}
