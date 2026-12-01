/**
 * Lineage on the board: each flow lands on what is drawn for its ends — a card, a row, an open
 * container's "+N more" tile — one line per pair of drawn ends; a holder's roll-ups keep only the
 * flows into its children not loaded yet; the budget draws what each Edge density mode says.
 */
import { describe, expect, it } from 'vitest'

import { containmentIndexOf } from '@/lib/storeIndex'
import type { AggregatedEdgeInfo } from '@/providers/GraphDataProvider'
import type { LineageEdge } from '@/store/canvas'
import { OrderMemory } from '../layout/orderMemory'
import { boundaryStubs, fanSlots, foldIntoDecks, foldStubs, lineFrontier, linkTypesOf, presentLines, projectLines, siblingLinks, TOP, type BoardLine } from '../model/lines'
import { moreTileId } from '../model/types'
import { isDrawable } from '../model/visibleModel'
import { estate, node, tree, type Estate } from './fixtures'

const cell = (s: string, t: string, n: number, types = ['TRANSFORMS']): AggregatedEdgeInfo =>
  ({ id: `agg-${s}-${t}`, sourceUrn: s, targetUrn: t, edgeCount: n, edgeTypes: types, confidence: 1, sourceEdgeIds: [] })
const flow = (s: string, t: string, type = 'TRANSFORMS'): LineageEdge =>
  ({ id: `e:${s}>${t}`, source: s, target: t, data: { edgeType: type } }) as LineageEdge

function board(est: Estate, expanded: string[], cells: AggregatedEdgeInfo[] = [], flows: LineageEdge[] = [], windows: Record<string, number> = {}) {
  const t = tree(est, { expanded: new Set(expanded), windows })
  const containment = containmentIndexOf(est.edges, ['CONTAINS'])
  const byId = new Map(est.nodes.map((n) => [n.id, n]))
  const frontier = lineFrontier(t, (id) => (containment.childrenOf.get(id) ?? []).filter((k) => isDrawable(k, byId.get(k))))
  const projection = projectLines({
    tree: t,
    parentOf: (id) => containment.parentEdgeOf.get(id)?.source,
    relationships: flows,
    cells,
    frontier,
  })
  const line = (id: string) => projection.lines.find((l) => l.id === id)
  return { t, frontier, projection, line }
}

describe('the lineage frontier', () => {
  it('is the closed cards, the rows, and the loaded children an open window leaves out', () => {
    const est = estate(2, 14)
    const b = board(est, ['d0'])
    expect(b.frontier.rows).toContain('d1')
    expect(b.frontier.rows).toContain('d0.s0')
    expect(b.frontier.rows).toContain('d0.s13')          // loaded, past the window of 12
    expect(b.frontier.rows).not.toContain('d0')           // open: its children stand for it
    expect(b.frontier.holders).toEqual([])                 // every child loaded
  })

  it('names the open containers with children not loaded yet as holders', () => {
    const est = estate(1, 3)
    est.nodes = est.nodes.map((n) => (n.id === 'd0' ? node('d0', 'domain', 'd0', 40) : n))
    expect(board(est, ['d0']).frontier.holders).toEqual(['d0'])
  })
})

describe('lines on the board', () => {
  it('draws a roll-up between two closed cards', () => {
    const b = board(estate(2, 2), [], [cell('d0', 'd1', 40)])
    expect(b.projection.lines).toHaveLength(1)
    expect(b.line('d0>d1')).toMatchObject({ weight: 40, rollup: true, partial: false, sourceEntity: 'd0', targetEntity: 'd1' })
  })

  it('hands an opened card’s lines to its children, ignoring the roll-ups it had closed', () => {
    const b = board(estate(2, 3), ['d0'], [cell('d0', 'd1', 40), cell('d0.s0', 'd1', 10), cell('d0.s1', 'd1', 30)])
    expect(b.projection.lines.map((l) => l.id)).toEqual(['d0.s0>d1', 'd0.s1>d1'])
    expect(b.line('d0.s1>d1')!.weight).toBe(30)
  })

  it('lands a loaded relationship on a row, and on the closed card holding its other end', () => {
    const est = estate(2, 2)
    const col = 'd0.s0.a0.t0.c0'
    const b = board(est, ['d0', 'd0.s0', 'd0.s0.a0', 'd0.s0.a0.t0'], [], [flow(col, 'd1.s1.a0.t1.c1')])
    const line = b.line(`d0.s0.a0.t0#row:${col}>d1`)!
    expect(line).toMatchObject({ weight: 1, rollup: false, sourceEntity: col, targetEntity: 'd1' })
    expect(line.members.map((m) => m.id)).toEqual([`e:${col}>d1.s1.a0.t1.c1`])
  })

  it('counts a flow whose other end is not on the board at the end that is', () => {
    const b = board(estate(1, 2), [], [], [flow('d0.s0', 'elsewhere')])
    expect(b.projection.lines).toEqual([])
    expect(b.projection.outside.get('d0')).toEqual({ in: 0, out: 1 })
  })

  it('draws nothing for a flow inside one card', () => {
    const b = board(estate(1, 2), [], [], [flow('d0.s0', 'd0.s1')])
    expect(b.projection.lines).toEqual([])
    expect(b.projection.outside.size).toBe(0)
  })

  it('lands what an open window leaves out on its "+N more" tile', () => {
    const b = board(estate(2, 14), ['d0'], [cell('d0.s13', 'd1', 5), cell('d0.s0', 'd1', 2)])
    expect(b.line(`${moreTileId('d0')}>d1`)).toMatchObject({ weight: 5, partial: true, sourceEntity: 'd0' })
    expect(b.line('d0.s0>d1')).toMatchObject({ weight: 2, partial: false })
  })

  it('lands a rows card’s rows past its window on its footer', () => {
    const est = estate(2, 14)
    const table = 'd0.s0.a0.t0'
    const b = board(est, ['d0', 'd0.s0', 'd0.s0.a0', table], [cell(`${table}.c13`, 'd1', 3)])
    expect(b.line(`${table}#more>d1`)).toMatchObject({ weight: 3, partial: true, sourceEntity: table })
  })

  it('keeps of a holder’s roll-ups only the flows into its children not loaded yet', () => {
    const est = estate(2, 14)
    est.nodes = est.nodes.map((n) => (n.id === 'd0' ? node('d0', 'domain', 'd0', 30) : n))
    // d0 → d1: 100 flows in all; 10 from the shown s0, 5 from the loaded-but-hidden s13, and the
    // rest from the 16 systems not loaded.
    const b = board(est, ['d0'], [cell('d0', 'd1', 100), cell('d0.s0', 'd1', 10), cell('d0.s13', 'd1', 5)])
    expect(b.line('d0.s0>d1')!.weight).toBe(10)
    expect(b.line(`${moreTileId('d0')}>d1`)!.weight).toBe(90)   // 5 hidden + 85 not loaded
  })

  it('draws no line between a holder and an entity inside it', () => {
    const est = estate(2, 3)
    est.nodes = est.nodes.map((n) => (n.id === 'd0' ? node('d0', 'domain', 'd0', 30) : n))
    const b = board(est, ['d0'], [cell('d0.s0', 'd0', 7)])
    expect(b.projection.lines).toEqual([])
  })

  it('merges a pair’s relationships and roll-ups into one line, at the larger count', () => {
    const est = estate(2, 2)
    const open = ['d0', 'd0.s0', 'd0.s0.a0', 'd0.s0.a0.t0', 'd1', 'd1.s0', 'd1.s0.a0', 'd1.s0.a0.t0']
    const a = 'd0.s0.a0.t0.c0'
    const z = 'd1.s0.a0.t0.c1'
    const b = board(est, open, [cell(a, z, 1)], [flow(a, z)])
    const line = b.line(`d0.s0.a0.t0#row:${a}>d1.s0.a0.t0#row:${z}`)!
    expect(line).toMatchObject({ weight: 1, rollup: false })
    expect(line.members).toHaveLength(1)
  })

  it('is the same board whatever order its inputs arrive in', () => {
    const est = estate(3, 3)
    const cells = [cell('d0', 'd1', 4), cell('d1', 'd2', 6), cell('d2', 'd0', 1)]
    const one = board(est, [], cells).projection.lines
    const two = board(est, [], [...cells].reverse()).projection.lines
    expect(two).toEqual(one)
  })
})

const line = (id: string, weight: number, s: string, t: string): BoardLine => ({
  id, source: { node: s, slot: '' }, target: { node: t, slot: '' }, sourceEntity: s, targetEntity: t,
  weight, types: [], members: [], rollup: true, partial: false, kind: 'lineage',
})

describe('the line budget', () => {
  const lines = [line('a>b', 5, 'a', 'b'), line('b>c', 50, 'b', 'c'), line('c>d', 1, 'c', 'd')]

  it('draws every line in All edges, and in Adaptive up to its budget', () => {
    expect(presentLines(lines, 'raw', 1, []).shown).toHaveLength(3)
    expect(presentLines(lines, 'auto', 3, [])).toEqual({ shown: lines, budgeted: false })
  })

  it('draws the strongest past Adaptive’s budget, and the selection’s', () => {
    const p = presentLines(lines, 'auto', 1, ['d'])
    expect(p.budgeted).toBe(true)
    expect(p.shown.map((l) => l.id)).toEqual(['b>c', 'c>d'])
  })

  it('draws only the selection’s lines in On hover and On click', () => {
    expect(presentLines(lines, 'stubs', 500, []).shown).toEqual([])
    expect(presentLines(lines, 'click', 500, ['b']).shown.map((l) => l.id)).toEqual(['a>b', 'b>c'])
  })
})

describe('lineage between siblings', () => {
  it('projects a line up to the two children of the container holding both ends', () => {
    const est = estate(2, 3)
    const b = board(est, ['d0', 'd0.s0', 'd0.s1'], [cell('d0.s0.a0', 'd0.s1.a2', 3), cell('d0.s2', 'd1', 2)])
    const links = siblingLinks(b.projection.lines, b.t)
    expect(links.get('d0')).toEqual([{ source: 'd0.s0', target: 'd0.s1', weight: 3 }])
    expect(links.get(TOP)).toEqual([{ source: 'd0', target: 'd1', weight: 2 }])
  })

  it('orders nothing by a line to a "+N more" tile', () => {
    const b = board(estate(1, 14), ['d0'], [cell('d0.s13', 'd0.s0', 2)])
    expect(siblingLinks(b.projection.lines, b.t).size).toBe(0)
  })
})

describe('the order a container keeps', () => {
  const ab = [{ source: 'a', target: 'b' }]
  const ba = [{ source: 'b', target: 'a' }]

  it('follows its lineage until the lineage settles, then holds until its children change', () => {
    const memory = new OrderMemory()
    expect(memory.edgesFor('c', ['a', 'b'], [], false)).toEqual([])
    expect(memory.edgesFor('c', ['a', 'b'], ab, true)).toBe(ab)       // settles on the lineage that landed
    expect(memory.edgesFor('c', ['a', 'b'], ba, false)).toBe(ab)      // later lineage reshuffles nothing
    expect(memory.edgesFor('c', ['a', 'b', 'x'], ba, false)).toBe(ba) // new children: follows again
  })
})

describe('lineage leaving a scope', () => {
  function scoped(est: Estate, scope: string, boundary: string[], cells: AggregatedEdgeInfo[], flows: LineageEdge[] = []) {
    const t = tree(est, { scopeRootId: scope })
    const containment = containmentIndexOf(est.edges, ['CONTAINS'])
    const byId = new Map(est.nodes.map((n) => [n.id, n]))
    const frontier = lineFrontier(t, (id) => (containment.childrenOf.get(id) ?? []).filter((k) => isDrawable(k, byId.get(k))))
    return projectLines({
      tree: t, parentOf: (id) => containment.parentEdgeOf.get(id)?.source,
      relationships: flows, cells, frontier: { ...frontier, boundary },
    })
  }

  it('lands on a chip per entity outside: flows in on the left, flows out on the right', () => {
    const p = scoped(estate(3, 2), 'd0', ['d1', 'd2'], [cell('d1', 'd0.s0', 7), cell('d0.s1', 'd2', 4), cell('d1', 'd2', 9)])
    expect(p.lines.map((l) => l.id)).toEqual(['d0.s1>stub:out:d2', 'stub:in:d1>d0.s0'])
    expect(boundaryStubs(p.lines)).toEqual([
      { id: 'stub:in:d1', side: 'in', entity: 'd1', weight: 7 },
      { id: 'stub:out:d2', side: 'out', entity: 'd2', weight: 4 },
    ])
  })

  it('takes a loaded relationship whose far end is outside to the chip above it', () => {
    const p = scoped(estate(2, 2), 'd0', ['d1'], [], [flow('d0.s0', 'd1.s1.a0')])
    expect(p.lines).toHaveLength(1)
    expect(p.lines[0]).toMatchObject({ id: 'd0.s0>stub:out:d1', targetEntity: 'd1', weight: 1 })
  })
})

describe('links — the view’s other relationships', () => {
  const est = estate(2, 3)
  const link = (s: string, t: string, type: string, n = 0): LineageEdge =>
    ({ id: `l:${s}>${t}:${type}:${n}`, source: s, target: t, data: { edgeType: type } }) as LineageEdge
  const project = (expanded: string[], links: LineageEdge[], flows: LineageEdge[] = []) => {
    const t = tree(est, { expanded: new Set(expanded) })
    const containment = containmentIndexOf(est.edges, ['CONTAINS'])
    const byId = new Map(est.nodes.map((n) => [n.id, n]))
    return projectLines({
      tree: t,
      parentOf: (id) => containment.parentEdgeOf.get(id)?.source,
      relationships: flows,
      cells: [],
      frontier: lineFrontier(t, (id) => (containment.childrenOf.get(id) ?? []).filter((k) => isDrawable(k, byId.get(k)))),
      links,
    })
  }

  it('draws one line per pair of drawn ends per type, never merged with lineage', () => {
    const p = project(['d0', 'd1'], [link('d0.s0', 'd1.s0', 'USES'), link('d0.s0', 'd1.s0', 'USES', 1), link('d0.s0', 'd1.s0', 'OWNS')], [flow('d0.s0', 'd1.s0')])
    expect(p.lines.map((l) => [l.id, l.kind])).toEqual([['d0.s0>d1.s0', 'lineage']])
    expect(p.links.map((l) => [l.id, l.weight, l.kind])).toEqual([['d0.s0>d1.s0>OWNS', 1, 'link'], ['d0.s0>d1.s0>USES', 2, 'link']])
  })

  it('lands each end on the nearest card drawn for it', () => {
    const p = project([], [link('d0.s0.a1', 'd1.s2', 'USES')])
    expect(p.links.map((l) => l.id)).toEqual(['d0>d1>USES'])
  })

  it('draws nothing for a link within one card, or with an end nothing stands for', () => {
    expect(project([], [link('d0.s0', 'd0.s1', 'USES')]).links).toEqual([])
    expect(project([], [link('d0.s0', 'elsewhere', 'USES')]).links).toEqual([])
  })

  it('fans parallel lines apart: lineage in the middle, each link type a slot to a side', () => {
    const p = project(['d0', 'd1'], [link('d0.s0', 'd1.s0', 'USES'), link('d0.s0', 'd1.s0', 'OWNS')], [flow('d0.s0', 'd1.s0')])
    const slots = fanSlots([...p.lines, ...p.links])
    expect(slots.get('d0.s0>d1.s0')).toBeUndefined()
    expect([slots.get('d0.s0>d1.s0>OWNS'), slots.get('d0.s0>d1.s0>USES')]).toEqual([1, -1])
    // Shuffled, the same slots.
    expect(fanSlots([...p.links].reverse().concat(p.lines))).toEqual(slots)
  })

  it('chooses the view’s other types: those it shows, else every declared one, less lineage and containment', () => {
    expect(linkTypesOf(['uses', 'flows_to', 'CONTAINS'], ['X'], ['FLOWS_TO'], ['CONTAINS'])).toEqual(['USES'])
    expect(linkTypesOf([], ['owns', 'USES', 'AGGREGATED', 'FLOWS_TO'], ['FLOWS_TO'], ['CONTAINS'])).toEqual(['OWNS', 'USES'])
  })
})

describe('folding the board’s edge chips', () => {
  const stubLine = (i: number, side: 'in' | 'out', w: number): BoardLine => {
    const stub = { node: `stub:${side}:x${i}`, slot: '' }
    const card = { node: 'card', slot: '' }
    return {
      id: side === 'in' ? `${stub.node}>card` : `card>${stub.node}`,
      source: side === 'in' ? stub : card, target: side === 'in' ? card : stub,
      sourceEntity: side === 'in' ? `x${i}` : 'card', targetEntity: side === 'in' ? 'card' : `x${i}`,
      weight: w, types: ['FLOWS_TO'], members: [], rollup: false, partial: false, kind: 'lineage',
    }
  }

  it('keeps every chip when a side holds them all', () => {
    const lines = [1, 2, 3].map((i) => stubLine(i, 'in', i))
    const { lines: out, folded } = foldStubs(lines, 3)
    expect(folded.size).toBe(0)
    expect(out).toHaveLength(3)
  })

  it('folds the lightest chips past what a side holds into one, their flows kept and merged per card', () => {
    const lines = [5, 4, 3, 2, 1].map((w, i) => stubLine(i, 'in', w))
    const { lines: out, folded } = foldStubs(lines, 3)
    expect(folded.get('in')).toBe(3)
    expect(out.map((l) => [l.source.node, l.weight])).toEqual([
      ['stub:in:__more__', 6], ['stub:in:x0', 5], ['stub:in:x1', 4],
    ].sort((a, b) => (`${a[0]}>card` < `${b[0]}>card` ? -1 : 1)))
    expect(out.reduce((sum, l) => sum + l.weight, 0)).toBe(15)
  })
})

describe('lines meeting a deck', () => {
  const end = (node: string, slot = '') => ({ node, slot })
  const lineOf = (s: string, t: string, kind: 'lineage' | 'link' = 'lineage', weight = 1): BoardLine => ({
    id: `${s}>${t}`, source: end(s), target: end(t), sourceEntity: s, targetEntity: t,
    weight, types: kind === 'link' ? ['USES'] : [], members: [], rollup: false, partial: false, kind,
  })
  const foldedTo = new Map([['b', 'deck:p'], ['c', 'deck:p']])

  it('moves an end on a folded card to its deck, merged per pair, and keeps whom it stands for', () => {
    const out = foldIntoDecks([lineOf('a', 'b', 'lineage', 2), lineOf('a', 'c', 'lineage', 3), lineOf('a', 'd')], foldedTo)
    const deck = out.find((l) => l.target.node === 'deck:p')!
    expect(deck.weight).toBe(5)
    expect(deck.partial).toBe(true)
    expect(out.find((l) => l.target.node === 'd')).toBeDefined()
    expect(out).toHaveLength(2)
  })

  it('drops a line between two cards of one deck, and keeps links apart per type', () => {
    expect(foldIntoDecks([lineOf('b', 'c')], foldedTo)).toHaveLength(0)
    const links = foldIntoDecks([lineOf('a', 'b', 'link'), lineOf('a', 'c', 'link'), lineOf('a', 'b')], foldedTo)
    expect(links.map((l) => l.kind).sort()).toEqual(['lineage', 'link'])
  })

  it('leaves the lines alone when nothing is folded', () => {
    const lines = [lineOf('a', 'b')]
    expect(foldIntoDecks(lines, new Map())).toBe(lines)
  })
})
