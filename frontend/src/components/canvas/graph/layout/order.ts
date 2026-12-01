/**
 * The order of one container's children: siblings linked by lineage read in its direction —
 * sources first, consumers after, in layers — and the rest after them in their stable order.
 * Pure and deterministic: the same children and links give the same order, whatever order they
 * arrive in.
 *
 * A small Sugiyama: break cycles (depth-first, in stable order), layer by longest path from the
 * sources, then a few barycenter sweeps to cut crossings, ties broken by the stable order.
 */

/** Lineage between two children of one container (projected up to them). */
export interface SiblingEdge {
  source: string
  target: string
  weight?: number
}

export interface ChildOrder {
  /** Linked groups, each as its layers (sources first). */
  components: string[][][]
  /** Children no lineage links to a sibling, in stable order. */
  isolated: string[]
}

const SWEEPS = 4

export function orderChildren(ids: readonly string[], edges: readonly SiblingEdge[]): ChildOrder {
  const rank = new Map<string, number>()
  ids.forEach((id, i) => rank.set(id, i))
  const byRank = (a: string, b: string) => (rank.get(a) ?? 0) - (rank.get(b) ?? 0)

  // Links among these children only, once each way.
  const out = new Map<string, Set<string>>()
  const linked = new Set<string>()
  for (const e of edges) {
    if (e.source === e.target || !rank.has(e.source) || !rank.has(e.target)) continue
    let set = out.get(e.source)
    if (!set) out.set(e.source, (set = new Set()))
    set.add(e.target)
    linked.add(e.source)
    linked.add(e.target)
  }
  const isolated = ids.filter((id) => !linked.has(id))
  if (linked.size === 0) return { components: [], isolated }

  // Connected groups, in the order of their first member.
  const parent = new Map<string, string>()
  const find = (x: string): string => {
    let r = x
    while (parent.get(r) !== r) r = parent.get(r)!
    let c = x
    while (parent.get(c) !== r) { const n = parent.get(c)!; parent.set(c, r); c = n }
    return r
  }
  for (const id of linked) parent.set(id, id)
  for (const [s, ts] of out) for (const t of ts) {
    const a = find(s), b = find(t)
    if (a !== b) { if (byRank(a, b) < 0) parent.set(b, a); else parent.set(a, b) }
  }
  const groups = new Map<string, string[]>()
  for (const id of ids) {
    if (!linked.has(id)) continue
    const root = find(id)
    const g = groups.get(root)
    if (g) g.push(id)
    else groups.set(root, [id])
  }

  const components = [...groups.values()].map((members) => layerComponent(members, out, byRank))
  return { components, isolated }
}

/** One linked group, as layers. */
function layerComponent(
  members: string[],
  out: Map<string, Set<string>>,
  byRank: (a: string, b: string) => number,
): string[][] {
  const inGroup = new Set(members)
  const succ = new Map<string, string[]>()
  for (const m of members) {
    succ.set(m, [...(out.get(m) ?? [])].filter((t) => inGroup.has(t)).sort(byRank))
  }

  // Break cycles: drop edges that close one, found depth-first in stable order.
  const state = new Map<string, 0 | 1 | 2>()   // 1 on the stack, 2 done
  const dag = new Map<string, string[]>()
  for (const m of members) dag.set(m, [])
  for (const start of members) {
    if (state.get(start)) continue
    const stack: Array<{ id: string; i: number }> = [{ id: start, i: 0 }]
    state.set(start, 1)
    while (stack.length) {
      const top = stack[stack.length - 1]
      const next = succ.get(top.id)!
      if (top.i >= next.length) { state.set(top.id, 2); stack.pop(); continue }
      const t = next[top.i++]
      const st = state.get(t) ?? 0
      if (st === 1) continue                     // back edge: drop it
      dag.get(top.id)!.push(t)
      if (st === 0) { state.set(t, 1); stack.push({ id: t, i: 0 }) }
    }
  }

  // Longest path from the sources (Kahn, stable).
  const indeg = new Map<string, number>()
  for (const m of members) indeg.set(m, 0)
  for (const [, ts] of dag) for (const t of ts) indeg.set(t, (indeg.get(t) ?? 0) + 1)
  const layerOf = new Map<string, number>()
  const queue = members.filter((m) => indeg.get(m) === 0).sort(byRank)
  for (const m of queue) layerOf.set(m, 0)
  for (let qi = 0; qi < queue.length; qi++) {
    const v = queue[qi]
    for (const t of dag.get(v)!) {
      layerOf.set(t, Math.max(layerOf.get(t) ?? 0, (layerOf.get(v) ?? 0) + 1))
      indeg.set(t, indeg.get(t)! - 1)
      if (indeg.get(t) === 0) queue.push(t)
    }
  }
  const depth = Math.max(0, ...members.map((m) => layerOf.get(m) ?? 0))
  const layers: string[][] = Array.from({ length: depth + 1 }, () => [])
  for (const m of [...members].sort(byRank)) layers[layerOf.get(m) ?? 0].push(m)

  // Crossings: barycenter sweeps, down then up.
  const preds = new Map<string, string[]>()
  for (const m of members) preds.set(m, [])
  for (const [s, ts] of dag) for (const t of ts) preds.get(t)!.push(s)
  const pos = new Map<string, number>()
  const index = (layer: readonly string[]) => layer.forEach((id, i) => pos.set(id, i))
  layers.forEach(index)
  const sortBy = (layer: string[], neighbours: (id: string) => string[]) => {
    const bary = new Map<string, number>()
    for (const id of layer) {
      const ns = neighbours(id)
      bary.set(id, ns.length ? ns.reduce((sum, n) => sum + (pos.get(n) ?? 0), 0) / ns.length : pos.get(id)!)
    }
    layer.sort((a, b) => (bary.get(a)! - bary.get(b)!) || byRank(a, b))
  }
  for (let sweep = 0; sweep < SWEEPS; sweep++) {
    if (sweep % 2 === 0) {
      // Sorting a layer moves only its own cards: only it needs indexing again.
      for (let l = 1; l < layers.length; l++) { sortBy(layers[l], (id) => preds.get(id)!); index(layers[l]) }
    } else {
      for (let l = layers.length - 2; l >= 0; l--) { sortBy(layers[l], (id) => dag.get(id)!); index(layers[l]) }
    }
  }
  return layers.filter((layer) => layer.length > 0)
}
