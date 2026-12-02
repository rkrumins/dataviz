import fc from 'fast-check'
import { describe, expect, it } from 'vitest'
import { flowItems, FlowMemory, layoutFlow, traceColumnTitle, type FlowLayout } from '../layout/flow'
import type { SiblingEdge } from '../layout/order'
import { boardTokens } from '../layout/tokens'
import { moreTileId, type VisibleTree } from '../model/types'
import { estate, tree, type Estate } from './fixtures'

const t = boardTokens('comfortable', { pathLine: true })

const flow = (vt: VisibleTree, edges: readonly SiblingEdge[] = [], memory = new FlowMemory(), settled = true) =>
  layoutFlow({ tree: vt, tokens: t, edges, memory, settled })

const overlaps = (a: { x: number; y: number; w: number; h: number }, b: typeof a) =>
  a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h

/** Its cards grouped by column (x), each top to bottom. */
function columnsOf(layout: FlowLayout): string[][] {
  const byX = new Map<number, string[]>()
  for (const [id, b] of [...layout.absolute].sort((a, b) => a[1].y - b[1].y)) {
    byX.set(b.x, [...(byX.get(b.x) ?? []), id])
  }
  return [...byX.entries()].sort((a, b) => a[0] - b[0]).map(([, ids]) => ids)
}

describe('which cards Flow draws', () => {
  it('draws what an open container holds in its place, and never the container', () => {
    const vt = tree(estate(1, 2), { expanded: new Set(['d0', 'd0.s0']) })
    const { items, groupOf } = flowItems(vt)
    expect(items).toEqual(['d0.s0.a0', 'd0.s0.a1', 'd0.s1'])
    expect(groupOf.get('d0.s0.a0')).toBe('d0.s0')
    expect(groupOf.get('d0.s1')).toBe('d0')
  })

  it('keeps a container that draws nothing yet as a card: loading, empty or failed', () => {
    const est = estate(1, 2)
    const loading = tree({ nodes: est.nodes.filter((n) => !n.id.includes('.')), edges: [] }, { expanded: new Set(['d0']), loading: new Set(['d0']) })
    expect(flowItems(loading).items).toEqual(['d0'])
  })

  it('draws a container’s "+N more" in its run', () => {
    const vt = tree(estate(1, 3), { expanded: new Set(['d0']), windows: { d0: 2 } })
    const { items, groupOf } = flowItems(vt)
    expect(items).toEqual(['d0.s0', 'd0.s1', moreTileId('d0')])
    expect(groupOf.get(moreTileId('d0'))).toBe('d0')
  })
})

/** The estate's systems linked in a chain across domains: d0.s0 → d1.s0 → d2.s0 …, and within a
 *  domain s0 → s1. */
function chain(est: Estate): SiblingEdge[] {
  const systems = est.nodes.map((n) => n.id).filter((id) => /^d\d+\.s\d+$/.test(id))
  const edges: SiblingEdge[] = []
  for (const s of systems) {
    const [d, i] = s.slice(1).split('.s').map(Number)
    if (systems.includes(`d${d + 1}.s${i}`)) edges.push({ source: s, target: `d${d + 1}.s${i}` })
    if (systems.includes(`d${d}.s${i + 1}`)) edges.push({ source: s, target: `d${d}.s${i + 1}` })
  }
  return edges
}

describe('Flow’s layering', () => {
  const EST = estate(4, 3)
  const domains = ['d0', 'd1', 'd2', 'd3']
  const openSet = fc.subarray(domains, { minLength: 1 }).map((ids) => new Set(ids))

  it('never overlaps two cards, and reads every acyclic line left to right', () => {
    fc.assert(fc.property(openSet, (expanded) => {
      const vt = tree(EST, { expanded })
      const layout = flow(vt, chain(EST))
      const all = [...layout.absolute.entries()]
      for (let i = 0; i < all.length; i++) {
        for (let j = i + 1; j < all.length; j++) expect(overlaps(all[i][1], all[j][1]), `${all[i][0]} / ${all[j][0]}`).toBe(false)
      }
      for (const e of chain(EST)) {
        const s = layout.absolute.get(e.source)
        const tt = layout.absolute.get(e.target)
        if (s && tt) expect(s.x).toBeLessThan(tt.x)
      }
    }), { numRuns: 30 })
  })

  it('is the same whatever order the store holds things in', () => {
    const vt = tree(EST, { expanded: new Set(domains) })
    const shuffled = tree({ nodes: [...EST.nodes].reverse(), edges: [...EST.edges].reverse() }, { expanded: new Set(domains) })
    expect([...flow(shuffled, chain(EST)).absolute].sort()).toEqual([...flow(vt, chain(EST)).absolute].sort())
  })

  it('keeps each container’s cards together in a column', () => {
    const vt = tree(EST, { expanded: new Set(domains) })
    const layout = flow(vt, chain(EST))
    for (const column of columnsOf(layout)) {
      const runs = column.map((id) => layout.groups.get(id))
      const seen = new Set<string | null | undefined>()
      runs.forEach((g, i) => {
        if (i > 0 && g !== runs[i - 1]) expect(seen.has(g), `${g} split in ${column.join(',')}`).toBe(false)
        seen.add(g)
      })
    }
  })

  it('puts the cards no lineage links below the rest', () => {
    const vt = tree(EST, { expanded: new Set(['d0']) })
    const edges = [{ source: 'd0.s0', target: 'd1' }]
    const layout = flow(vt, edges)
    const linkedBottom = Math.max(...['d0.s0', 'd1'].map((id) => layout.absolute.get(id)!.y + layout.absolute.get(id)!.h))
    for (const id of ['d0.s1', 'd0.s2', 'd2', 'd3']) expect(layout.absolute.get(id)!.y).toBeGreaterThan(linkedBottom)
  })
})

describe('Flow while lineage lands', () => {
  const EST = estate(3, 3)
  const edges = [{ source: 'd0', target: 'd1' }, { source: 'd1', target: 'd2' }]

  it('opens a container where it was: what it holds takes its column', () => {
    const memory = new FlowMemory()
    const closed = flow(tree(EST), edges, memory, true)
    const was = closed.absolute.get('d1')!
    const opened = flow(tree(EST, { expanded: new Set(['d1']) }), edges, memory, false)
    for (const kid of ['d1.s0', 'd1.s1', 'd1.s2']) expect(opened.absolute.get(kid)!.x).toBe(was.x)
    expect(opened.absolute.get('d0')!.x).toBe(closed.absolute.get('d0')!.x)
    expect(opened.absolute.get('d2')!.x).toBe(closed.absolute.get('d2')!.x)
  })

  it('closes a container to where the first card drawn out of it was', () => {
    const memory = new FlowMemory()
    const open = flow(tree(EST, { expanded: new Set(['d1']) }), [{ source: 'd0', target: 'd1.s0' }, { source: 'd1.s2', target: 'd2' }], memory, true)
    const first = ['d1.s0', 'd1.s1', 'd1.s2'].map((id) => open.absolute.get(id)!).sort((a, b) => a.x - b.x || a.y - b.y)[0]
    const closed = flow(tree(EST), edges, memory, false)
    expect(closed.absolute.get('d1')!.x).toBe(first.x)
  })

  it('lays out afresh once lineage has landed', () => {
    const memory = new FlowMemory()
    flow(tree(EST), [], memory, true)
    const settled = flow(tree(EST), edges, memory, true)
    expect(settled.absolute.get('d0')!.x).toBeLessThan(settled.absolute.get('d1')!.x)
  })
})

describe('Flow at scale', () => {
  it('lays out 1,500 cards and 3,000 lines in time', () => {
    const est = estate(15, 10)
    const expanded = new Set(est.nodes.filter((n) => /^d\d+$/.test(n.id) || /^d\d+\.s\d+$/.test(n.id)).map((n) => n.id))
    const vt = tree(est, { expanded, frameWindow: 200 })
    const items = flowItems(vt).items
    expect(items.length).toBeGreaterThanOrEqual(1500)
    const edges: SiblingEdge[] = []
    for (let i = 0; i < 3000; i++) {
      const a = items[(i * 7919) % items.length]
      const b = items[(i * 104729 + 13) % items.length]
      if (a !== b) edges.push({ source: a, target: b })
    }
    const started = performance.now()
    flow(vt, edges)
    expect(performance.now() - started).toBeLessThan(250) // the harness holds it to 20 ms
  })
})

describe('a trace’s hop columns', () => {
  const hopsOf = (hops: Record<string, number>) => (id: string) => hops[id] ?? 0

  it('stands each card in its hop’s column, left to right, and keeps no place of the board’s', () => {
    const vt = tree(estate(1, 3), { expanded: new Set(['d0']) })
    const memory = new FlowMemory()
    const layout = layoutFlow({ tree: vt, tokens: t, edges: [], memory, settled: true, columnOf: hopsOf({ 'd0.s0': 1, 'd0.s1': -1, 'd0.s2': 0 }) })
    expect(columnsOf(layout)).toEqual([['d0.s1'], ['d0.s2'], ['d0.s0']])
    expect(layout.columns.map((c) => c.hop)).toEqual([-1, 0, 1])
    expect(layout.grid).toBeUndefined()
    expect(memory.size).toBe(0)
  })

  it('keeps each container’s cards together in a column', () => {
    const vt = tree(estate(2, 3), { expanded: new Set(['d0', 'd1']) })
    const layout = layoutFlow({
      tree: vt, tokens: t, edges: [], memory: new FlowMemory(), settled: true,
      columnOf: hopsOf({ 'd0.s0': 1, 'd1.s0': 1, 'd0.s1': 1, 'd1.s1': 1 }),
    })
    expect(columnsOf(layout)[1]).toEqual(['d0.s0', 'd0.s1', 'd1.s0', 'd1.s1'])
  })

  it('names each column by its hop', () => {
    expect([-2, -1, 0, 1, 3].map(traceColumnTitle)).toEqual(['2 up', '1 up', 'Focus', '1 down', '3 down'])
  })
})
