/**
 * The board's geometry, checked — the no-overlap gate every settled board must pass, shared by the
 * unit tests and the harness (`window.__gxCheck()`). Pure.
 *
 * - no two siblings overlap (all cards, when nothing nests: Tree and Flow);
 * - every child sits inside what holds it;
 * - no node id is drawn twice;
 * - no two siblings share a spot;
 * - with the layout's boxes given, every node is drawn exactly where the layout put it (a stale
 *   node object would not be);
 * - with the board's layers given, every open frame stacks under the lines and everything else at
 *   the cards' level or above (R7.3).
 *
 * Overlaps are found by a sort and sweep — O(n log n) plus what it finds — so a board of thousands
 * checks in a few milliseconds.
 */
export interface GeoNode {
  id: string; parent: string | null; x: number; y: number; w: number; h: number
  /** How the board stacks it (React Flow's z), and whether it is an open frame: checked against
   *  `layers` when both are given. */
  z?: number; frame?: boolean
}
export type GeoProblemKind = 'duplicate' | 'overlap' | 'outside' | 'spot' | 'drift' | 'stack'
export interface GeoProblem { kind: GeoProblemKind; ids: string[] }

export interface GeoOptions {
  /** Siblings are the nodes one container holds (Islands); else every node is every other's sibling. */
  nested: boolean
  /** Where the layout put each node, in board coordinates: a drawn node anywhere else drifted. */
  expected?: ReadonlyMap<string, { x: number; y: number; w: number; h: number }>
  /** The board's layers: every open frame stacks below `frames` (the lines run over it), and
   *  everything else at `cards` or above. */
  layers?: { frames: number; cards: number }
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

  if (opts.layers) {
    const { frames, cards } = opts.layers
    for (const n of byId.values()) {
      if (n.z === undefined) continue
      if (n.frame ? n.z >= frames : n.z < cards) report('stack', [n.id])
    }
  }
  return { count, problems }
}

/** Mid-glide: how many pairs of a gliding box and a still one cross, neither holding the other.
 *  Few boxes glide at once (the 150 nearest the view, `glideSet`), so each is held against every
 *  still one. */
export function glideCrossings(nodes: readonly GeoNode[], gliding: ReadonlySet<string>): number {
  const byId = new Map(nodes.map((n) => [n.id, n]))
  const holds = (outer: string, inner: GeoNode): boolean => {
    for (let at = inner.parent; at != null; at = byId.get(at)?.parent ?? null) if (at === outer) return true
    return false
  }
  let count = 0
  for (const a of nodes) {
    if (!gliding.has(a.id)) continue
    for (const b of nodes) {
      if (gliding.has(b.id)) continue
      const cross = a.x < b.x + b.w - EPS && b.x < a.x + a.w - EPS && a.y < b.y + b.h - EPS && b.y < a.y + a.h - EPS
      if (cross && !holds(a.id, b) && !holds(b.id, a)) count += 1
    }
  }
  return count
}
