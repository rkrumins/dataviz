/**
 * The board's geometry, checked — the no-overlap gate every settled board must pass, shared by the
 * unit tests and the harness (`window.__gxCheck()`). Pure.
 *
 * - no two siblings overlap (all cards, when nothing nests: Tree and Flow);
 * - every child sits inside what holds it;
 * - no node id is drawn twice;
 * - no two siblings share a spot;
 * - with the layout's boxes given, every node is drawn exactly where the layout put it (a stale
 *   node object would not be).
 *
 * Overlaps are found by a sort and sweep — O(n log n) plus what it finds — so a board of thousands
 * checks in a few milliseconds.
 */
export interface GeoNode { id: string; parent: string | null; x: number; y: number; w: number; h: number }
export type GeoProblemKind = 'duplicate' | 'overlap' | 'outside' | 'spot' | 'drift'
export interface GeoProblem { kind: GeoProblemKind; ids: string[] }

export interface GeoOptions {
  /** Siblings are the nodes one container holds (Islands); else every node is every other's sibling. */
  nested: boolean
  /** Where the layout put each node, in board coordinates: a drawn node anywhere else drifted. */
  expected?: ReadonlyMap<string, { x: number; y: number; w: number; h: number }>
  /** At most this many problems are listed (the count is always exact). */
  limit?: number
}

/** Below this, two edges touching is not an overlap (sub-pixel rounding). */
const EPS = 0.5

export function geometryCheck(nodes: readonly GeoNode[], opts: GeoOptions): { count: number; problems: GeoProblem[] } {
  const limit = opts.limit ?? 20
  const problems: GeoProblem[] = []
  let count = 0
  const report = (kind: GeoProblemKind, ids: string[]) => {
    count += 1
    if (problems.length < limit) problems.push({ kind, ids })
  }

  const byId = new Map<string, GeoNode>()
  for (const n of nodes) {
    if (byId.has(n.id)) report('duplicate', [n.id])
    else byId.set(n.id, n)
  }

  const groups = new Map<string, GeoNode[]>()
  for (const n of byId.values()) {
    const key = opts.nested ? n.parent ?? '' : ''
    const g = groups.get(key)
    if (g) g.push(n)
    else groups.set(key, [n])
  }
  for (const group of groups.values()) {
    group.sort((a, b) => a.x - b.x || a.y - b.y)
    const spots = new Set<string>()
    for (let i = 0; i < group.length; i++) {
      const a = group[i]
      const spot = `${Math.round(a.x)},${Math.round(a.y)}`
      if (spots.has(spot)) report('spot', [a.id])
      spots.add(spot)
      for (let j = i + 1; j < group.length && group[j].x < a.x + a.w - EPS; j++) {
        const b = group[j]
        if (a.y < b.y + b.h - EPS && b.y < a.y + a.h - EPS) report('overlap', [a.id, b.id])
      }
    }
  }

  for (const n of byId.values()) {
    if (!n.parent) continue
    const p = byId.get(n.parent)
    if (!p) continue
    if (n.x < p.x - EPS || n.y < p.y - EPS || n.x + n.w > p.x + p.w + EPS || n.y + n.h > p.y + p.h + EPS) report('outside', [n.id, p.id])
  }

  if (opts.expected) {
    for (const n of byId.values()) {
      const e = opts.expected.get(n.id)
      if (!e) continue
      if (Math.abs(n.x - e.x) > EPS || Math.abs(n.y - e.y) > EPS || Math.abs(n.w - e.w) > EPS || Math.abs(n.h - e.h) > EPS) report('drift', [n.id])
    }
  }
  return { count, problems }
}
