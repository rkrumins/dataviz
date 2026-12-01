/**
 * What crosses an open container's edge on the board: the lineage with one end inside it and the
 * other outside it — flowing in to what it holds, and out of it — counted in flows. It is what a
 * summary card says about its lineage ("120 in · 340 out"), whatever is drawn inside it. Pure.
 */
import type { BoardLine } from './lines'

export interface Crossing { in: number; out: number }

/** Per open container (`holderOf` walks up what holds a drawn end), the flows crossing its edge. */
export function crossings(lines: readonly BoardLine[], holderOf: (id: string) => string | null | undefined): Map<string, Crossing> {
  const out = new Map<string, Crossing>()
  const above = (node: string): Set<string> => {
    const up = new Set<string>()
    for (let p = holderOf(node); p != null && !up.has(p) && up.size < 64; p = holderOf(p)) up.add(p)
    return up
  }
  const add = (id: string, side: keyof Crossing, n: number) => {
    const c = out.get(id) ?? { in: 0, out: 0 }
    c[side] += n
    out.set(id, c)
  }
  for (const l of lines) {
    if (l.kind !== 'lineage') continue
    const from = above(l.source.node)
    const to = above(l.target.node)
    for (const id of from) if (!to.has(id)) add(id, 'out', l.weight)
    for (const id of to) if (!from.has(id)) add(id, 'in', l.weight)
  }
  return out
}
