/**
 * Lineage on the board: each flow lands on what is drawn for its ends — a card, a row, an open
 * container's "+N more" tile — one line per pair of drawn ends; a holder's roll-ups keep only the
 * flows into its children not loaded yet; the budget draws what each Edge density mode says.
 */
import fc from 'fast-check'
import { describe, expect, it } from 'vitest'

import { containmentIndexOf, edgesDerived } from '@/lib/storeIndex'
import type { AggregatedEdgeInfo } from '@/providers/GraphDataProvider'
import type { LineageEdge } from '@/store/canvas'
import { normalizeEdgeType } from '@/store/schema'
import { OrderMemory } from '../layout/orderMemory'
import {
  boundaryStubs, endPlacer, fanSlots, foldIntoDecks, foldStubs, lineFrontier, LineMemory, linkTypesOf, presentLines, projectLines,
  RelationshipSplit, siblingLinks, TOP, type BoardLine,
} from '../model/lines'
import { moreTileId, type VisibleTree } from '../model/types'
import { estate, node, tree, type Estate } from './fixtures'

const cell = (s: string, t: string, n: number, types = ['TRANSFORMS']): AggregatedEdgeInfo =>
  ({ id: `agg-${s}-${t}`, sourceUrn: s, targetUrn: t, edgeCount: n, edgeTypes: types, confidence: 1, sourceEdgeIds: [] })
const flow = (s: string, t: string, type = 'TRANSFORMS'): LineageEdge =>
  ({ id: `e:${s}>${t}`, source: s, target: t, data: { edgeType: type } }) as LineageEdge

function board(est: Estate, expanded: string[], cells: AggregatedEdgeInfo[] = [], flows: LineageEdge[] = [], windows: Record<string, number> = {}) {
  const t = tree(est, { expanded: new Set(expanded), windows })
  const containment = containmentIndexOf(est.edges, ['CONTAINS'])
  const frontier = lineFrontier(t)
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
  it('is the closed cards and the rows drawn — never the children a window leaves out', () => {
    const est = estate(2, 14)
    const b = board(est, ['d0'])
    expect(b.frontier.rows).toContain('d1')
    expect(b.frontier.rows).toContain('d0.s0')
    expect(b.frontier.rows).not.toContain('d0.s13')      // loaded, past the window of 12
    expect(b.frontier.rows).not.toContain('d0')           // open: its children stand for it
    expect(b.frontier.holders).toEqual(['d0'])             // its "+2 more" stands for the rest
  })

  it('holds nothing for an open container that draws all it holds', () => {
    expect(board(estate(1, 3), ['d0']).frontier.holders).toEqual([])
  })

  it('names the open containers with children not loaded yet as holders', () => {
    const est = estate(1, 3)
    est.nodes = est.nodes.map((n) => (n.id === 'd0' ? node('d0', 'domain', 'd0', 40) : n))
    expect(board(est, ['d0']).frontier.holders).toEqual(['d0'])
  })
})

describe('where an entity lands on the board', () => {
  it('lands on itself when drawn, else on what is drawn above it, and nowhere off the board', () => {
    const est = estate(2, 14)
    const table = 'd0.s0.a0.t0'
    const t = tree(est, { expanded: new Set(['d0', 'd0.s0', 'd0.s0.a0', table]) })
    const containment = containmentIndexOf(est.edges, ['CONTAINS'])
    const placer = endPlacer(t, (id) => containment.parentEdgeOf.get(id)?.source)
    const at = (id: string) => { const end = placer.placeOf(id); return end && placer.keyOf(end) }
    expect(at('d1')).toBe('d1')                                   // a closed card
    expect(at('d1.s3.a2')).toBe('d1')                             // inside it
    expect(at('d0.s13')).toBe(moreTileId('d0'))                   // past its container's window
    expect(at(`${table}.c3`)).toBe(`${table}#row:${table}.c3`)    // a row
    expect(at(`${table}.c13`)).toBe(`${table}#more`)              // past the rows' window
    expect(at('elsewhere')).toBeNull()
    // One object per end, standing for the entity drawn there.
    expect(placer.placeOf('d1.s3')).toBe(placer.placeOf('d1'))
    expect(placer.entityOf(placer.placeOf('d0.s13')!)).toBe('d0')
    expect(placer.isMore(placer.placeOf('d0.s13')!)).toBe(true)
    expect(placer.isMore(placer.placeOf('d1')!)).toBe(false)
  })
})

describe('lines under a filter — the search’s Show only and Hide', () => {
  const placerFor = (est: Estate, t: VisibleTree) => {
    const containment = containmentIndexOf(est.edges, ['CONTAINS'])
    const placer = endPlacer(t, (id) => containment.parentEdgeOf.get(id)?.source)
    return (id: string) => { const end = placer.placeOf(id); return end && placer.keyOf(end) }
  }

  it('lands what a filter left out of a container on its tile, the container a holder', () => {
    const est = estate(2, 3)
    const t = tree(est, { expanded: new Set(['d0']), filter: (id) => id !== 'd0.s1' })
    const at = placerFor(est, t)
    expect(at('d0.s0')).toBe('d0.s0')
    expect(at('d0.s1')).toBe(moreTileId('d0'))
    expect(at('d0.s1.a2')).toBe(moreTileId('d0'))
    expect(lineFrontier(t)).toMatchObject({ holders: ['d0'] })
  })

  it('lands a top-level entity it left out, and all inside it, on the top’s tile — asked as the card it would be', () => {
    const est = estate(3, 2)
    const t = tree(est, { filter: (id) => id !== 'd1' })
    const at = placerFor(est, t)
    expect(at('d1')).toBe(moreTileId(null))
    expect(at('d1.s0.a1')).toBe(moreTileId(null))
    expect(at('d2')).toBe('d2')
    expect(lineFrontier(t).rows).toEqual(expect.arrayContaining(['d0', 'd1', 'd2']))
  })

  it('draws their flows to the tiles: a filter hides cards, never flows', () => {
    const est = estate(3, 2)
    const t = tree(est, { expanded: new Set(['d0']), filter: (id) => id !== 'd1' && id !== 'd0.s1' })
    const containment = containmentIndexOf(est.edges, ['CONTAINS'])
    const { lines } = projectLines({
      tree: t,
      parentOf: (id) => containment.parentEdgeOf.get(id)?.source,
      relationships: [flow('d0.s1.a0', 'd2')],
      cells: [cell('d1', 'd2', 4)],
      frontier: lineFrontier(t),
    })
    // The top's tile stands for no one entity: the line names the tile.
    expect(lines.find((l) => l.id === `${moreTileId(null)}>d2`)).toMatchObject({ weight: 4, sourceEntity: moreTileId(null) })
    expect(lines.find((l) => l.id === `${moreTileId('d0')}>d2`)).toMatchObject({ weight: 1, sourceEntity: 'd0' })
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
    // d0 → d1: 7 flows; 2 of them from the drawn s0, the rest from s12 and s13 past the window.
    const b = board(estate(2, 14), ['d0'], [cell('d0', 'd1', 7), cell('d0.s0', 'd1', 2)])
    expect(b.line(`${moreTileId('d0')}>d1`)).toMatchObject({ weight: 5, partial: true, sourceEntity: 'd0' })
    expect(b.line('d0.s0>d1')).toMatchObject({ weight: 2, partial: false })
  })

  it('lands a loaded relationship of a child past the window on its "+N more" tile', () => {
    const b = board(estate(2, 14), ['d0'], [], [flow('d0.s13.a0', 'd1')])
    expect(b.line(`${moreTileId('d0')}>d1`)).toMatchObject({ weight: 1, rollup: false, sourceEntity: 'd0' })
  })

  it('draws the flows between what two windows leave out, tile to tile', () => {
    const b = board(estate(2, 14), ['d0', 'd1'], [cell('d0', 'd1', 9), cell('d0.s0', 'd1', 4)])
    expect(b.line(`${moreTileId('d0')}>${moreTileId('d1')}`)!.weight).toBe(5)
    expect(b.line(`d0.s0>${moreTileId('d1')}`)!.weight).toBe(4)
  })

  it('lands a rows card’s rows past its window on its footer', () => {
    const est = estate(2, 14)
    const table = 'd0.s0.a0.t0'
    const b = board(est, ['d0', 'd0.s0', 'd0.s0.a0', table], [cell(table, 'd1', 3)])
    expect(b.line(`${table}#more>d1`)).toMatchObject({ weight: 3, partial: true, sourceEntity: table })
  })

  it('keeps of a holder’s roll-ups only the flows into its children not loaded yet', () => {
    const est = estate(2, 14)
    est.nodes = est.nodes.map((n) => (n.id === 'd0' ? node('d0', 'domain', 'd0', 30) : n))
    // d0 → d1: 100 flows in all; 10 from the shown s0, the rest from the two loaded past the
    // window (s13's cell, left over from before, counts for nothing) and the 16 not loaded.
    const b = board(est, ['d0'], [cell('d0', 'd1', 100), cell('d0.s0', 'd1', 10), cell('d0.s13', 'd1', 5)])
    expect(b.line('d0.s0>d1')!.weight).toBe(10)
    expect(b.line(`${moreTileId('d0')}>d1`)!.weight).toBe(90)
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

describe('a relationship deleted in the draft', () => {
  const project = (est: Estate, expanded: string[], cells: AggregatedEdgeInfo[], flows: LineageEdge[], stagedDeletes: LineageEdge[]) => {
    const t = tree(est, { expanded: new Set(expanded) })
    const containment = containmentIndexOf(est.edges, ['CONTAINS'])
    return projectLines({ tree: t, parentOf: (id) => containment.parentEdgeOf.get(id)?.source, relationships: flows, cells, frontier: lineFrontier(t), stagedDeletes })
  }
  const a = 'd0.s0.a0.t0.c0'
  const z = 'd1.s0.a0.t0.c1'

  it('takes the line it alone drew off the board, though the roll-up still counts it', () => {
    // The store no longer holds it; the server's roll-up between the two cards still counts it.
    expect(project(estate(2, 2), [], [cell('d0', 'd1', 1)], [], []).lines).toHaveLength(1)
    expect(project(estate(2, 2), [], [cell('d0', 'd1', 1)], [], [flow(a, z)]).lines).toEqual([])
  })

  it('leaves a line its other flows still draw, a flow lighter', () => {
    const lines = project(estate(2, 2), [], [cell('d0', 'd1', 3, ['TRANSFORMS', 'FEEDS'])], [], [flow(a, z, 'FEEDS')]).lines
    expect(lines).toHaveLength(1)
    expect(lines[0]).toMatchObject({ id: 'd0>d1', weight: 2, rollup: true })
  })

  it('leaves the loaded relationships of its pair as they are', () => {
    const open = ['d0', 'd0.s0', 'd0.s0.a0', 'd0.s0.a0.t0', 'd1', 'd1.s0', 'd1.s0.a0', 'd1.s0.a0.t0']
    const lines = project(estate(2, 2), open, [], [flow(a, z, 'TRANSFORMS')], [flow(a, z, 'FEEDS')]).lines
    expect(lines).toHaveLength(1)
    expect(lines[0]).toMatchObject({ weight: 1, rollup: false, types: ['TRANSFORMS'] })
  })
})

describe('placing every loaded relationship', () => {
  const est = estate(3, 4)
  const ids = est.nodes.map((n) => n.id)
  const containers = est.nodes.filter((n) => (n.data.childCount ?? 0) > 0).map((n) => n.id)
  const containment = containmentIndexOf(est.edges, ['CONTAINS'])
  const parentOf = (id: string) => containment.parentEdgeOf.get(id)?.source
  /** The reference: each end walked up on its own, nothing remembered. */
  const walk = (t: VisibleTree, id: string): string | null => {
    const own = t.items.get(id)
    if (own) return own.kind === 'row' ? `${own.parentId}#row:${id}` : own.kind === 'entity' ? id : null
    const seen = new Set([id])
    let p = parentOf(id)
    while (p !== undefined && !seen.has(p)) {
      seen.add(p)
      const above = t.items.get(p)
      if (above?.kind === 'row') return `${above.parentId}#row:${p}`
      if (above && above.kind !== 'entity') return null
      if (above && !above.expanded) return p
      if (above?.display === 'rows') return above.hiddenChildren == null || above.hiddenChildren > 0 ? `${p}#more` : p
      if (above) return t.items.has(moreTileId(p)) ? moreTileId(p) : p
      p = parentOf(p)
    }
    return null
  }

  it('lands each where a walk of its own would, whatever is open and however wide', () => {
    fc.assert(fc.property(
      // Each container picked opens with every container above it, so deep levels draw.
      fc.subarray(containers, { maxLength: 12 }).map((picked) => picked.flatMap((id) => {
        const chain = [id]
        for (let p = parentOf(id); p !== undefined; p = parentOf(p)) chain.push(p)
        return chain
      })),
      fc.array(fc.tuple(fc.constantFrom(...ids), fc.constantFrom(...ids)), { maxLength: 80 }),
      fc.integer({ min: 1, max: 5 }),
      (open, pairs, window) => {
        const t = tree(est, { expanded: new Set(open), frameWindow: window, rowsWindow: window })
        const flows = pairs.map(([a, b], i) => ({ ...flow(a, b), id: `f${i}` }) as LineageEdge)
        const p = projectLines({ tree: t, parentOf, relationships: flows, cells: [], frontier: lineFrontier(t) })
        const want = new Map<string, number>()
        for (const [a, b] of pairs) {
          const s = walk(t, a)
          const e = walk(t, b)
          if (s && e && s !== e) want.set(`${s}>${e}`, (want.get(`${s}>${e}`) ?? 0) + 1)
        }
        expect(new Map(p.lines.map((l) => [l.id, l.weight]))).toEqual(want)
      }), { numRuns: 150 })
  })
})

describe('a projection remembered from one change to the next', () => {
  const est = estate(3, 3)
  const containment = containmentIndexOf(est.edges, ['CONTAINS'])
  const parentOf = (id: string) => containment.parentEdgeOf.get(id)?.source
  const project = (memory: LineMemory, expanded: string[], cells: AggregatedEdgeInfo[]) => {
    const t = tree(est, { expanded: new Set(expanded) })
    return memory.project({ tree: t, parentOf, relationships: [], cells, frontier: lineFrontier(t) })
  }

  it('is the same projection when nothing it draws changed', () => {
    const memory = new LineMemory()
    const cells = [cell('d0', 'd1', 4), cell('d1', 'd2', 6)]
    const one = project(memory, [], cells)
    expect(project(memory, [], [...cells])).toBe(one)
  })

  it('keeps the lines that came out the same, and only those', () => {
    const memory = new LineMemory()
    const one = project(memory, [], [cell('d0', 'd1', 4), cell('d1', 'd2', 6)])
    const two = project(memory, [], [cell('d0', 'd1', 4), cell('d1', 'd2', 7)])
    expect(two).not.toBe(one)
    expect(two.lines.find((l) => l.id === 'd0>d1')).toBe(one.lines.find((l) => l.id === 'd0>d1'))
    expect(two.lines.find((l) => l.id === 'd1>d2')).not.toBe(one.lines.find((l) => l.id === 'd1>d2'))
    expect(two.lines.find((l) => l.id === 'd1>d2')!.weight).toBe(7)
  })

  it('equals a projection made afresh', () => {
    const memory = new LineMemory()
    project(memory, [], [cell('d0', 'd1', 4)])
    const t = tree(est, { expanded: new Set(['d0']) })
    const cells = [cell('d0.s0', 'd1', 3), cell('d0.s2', 'd2', 1)]
    const fresh = projectLines({ tree: t, parentOf, relationships: [], cells, frontier: lineFrontier(t) })
    expect(project(memory, ['d0'], cells)).toEqual(fresh)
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
    const b = board(estate(1, 14), ['d0'], [], [flow('d0.s13', 'd0.s0')])
    expect(b.projection.lines).toHaveLength(1)
    expect(siblingLinks(b.projection.lines, b.t).size).toBe(0)
  })

  it('orders nothing by a line between an entity and one inside it', () => {
    const b = board(estate(1, 3), ['d0', 'd0.s0'], [], [flow('d0.s0', 'd0.s0.a1')])
    expect(b.line('d0.s0>d0.s0.a1')).toBeDefined()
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
    const frontier = lineFrontier(t)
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
    return projectLines({
      tree: t,
      parentOf: (id) => containment.parentEdgeOf.get(id)?.source,
      relationships: flows,
      cells: [],
      frontier: lineFrontier(t),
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

describe('lineage and links, split from the loaded relationships', () => {
  const TYPES = ['CONTAINS', 'FLOWS_TO', 'USES', 'TRANSFORMS', 'uses']
  const rel = (id: string, type: string) => ({ id, source: 'a', target: 'b', data: { edgeType: type } }) as LineageEdge
  const contains = (t: string): boolean => t === 'CONTAINS'
  /** Every relationship split again: what the board drew from. */
  const whole = (edges: readonly LineageEdge[], isContainment: (t: string) => boolean, linkTypes: readonly string[]) => {
    const linked = new Set(linkTypes)
    const relationships: LineageEdge[] = []
    const linkEdges: LineageEdge[] = []
    for (const e of edges) {
      const type = normalizeEdgeType(e)
      if (isContainment(type)) continue
      if (linked.has(type)) linkEdges.push(e)
      else relationships.push(e)
    }
    return { relationships, linkEdges }
  }
  /** A landing's relationships, appended as the store appends them. */
  const landed = (edges: LineageEdge[], more: LineageEdge[]) => {
    containmentIndexOf(edges, ['CONTAINS'])
    const next = edges.concat(more)
    edgesDerived(next, edges)
    return next
  }

  it('is every relationship split again, followed from one landing to the next', () => {
    fc.assert(fc.property(fc.array(fc.record({
      kind: fc.constantFrom('land', 'land', 'land', 'rewrite', 'containment', 'links'),
      types: fc.array(fc.nat(TYPES.length - 1), { maxLength: 5 }),
      ask: fc.nat(3),
    }), { maxLength: 14 }), (steps) => {
      const split = new RelationshipSplit()
      let edges: LineageEdge[] = []
      let isContainment: (t: string) => boolean = contains
      let linkTypes: readonly string[] = ['USES']
      let fresh = 0
      let last: ReturnType<RelationshipSplit['of']> | null = null
      // Nothing but containment since the last split.
      let same = false
      for (const s of steps) {
        if (s.kind === 'land') {
          const more = s.types.map((t) => rel(`r${fresh++}`, TYPES[t]))
          if (more.some((e) => !isContainment(normalizeEdgeType(e)))) same = false
          edges = landed(edges, more)
        } else {
          same = false
          if (s.kind === 'rewrite') edges = edges.filter((_, i) => i % 3 !== 1)
          else if (s.kind === 'containment') isContainment = isContainment === contains ? (t) => t === 'CONTAINS' || t === 'TRANSFORMS' : contains
          else linkTypes = linkTypes.length === 1 ? ['USES', 'FLOWS_TO'] : ['USES']
        }
        if (s.ask === 0) continue
        const got = split.of(edges, isContainment, linkTypes)
        expect(got).toEqual(whole(edges, isContainment, linkTypes))
        if (last && same) {
          expect(got.relationships).toBe(last.relationships)
          expect(got.linkEdges).toBe(last.linkEdges)
        }
        last = got
        same = true
      }
    }), { numRuns: 300 })
  })

  it('splits only what a landing brought, and keeps its arrays when that was containment alone', () => {
    const split = new RelationshipSplit()
    let asked = 0
    const isContainment = (t: string) => {
      asked++
      return t === 'CONTAINS'
    }
    const linkTypes = ['USES']
    let edges = landed([], Array.from({ length: 1000 }, (_, i) => rel(`r${i}`, TYPES[i % 3])))
    const first = split.of(edges, isContainment, linkTypes)
    expect(asked).toBe(1000)
    asked = 0
    edges = landed(edges, [rel('c:new', 'CONTAINS')])
    const second = split.of(edges, isContainment, linkTypes)
    expect(asked).toBe(1)
    expect(second.relationships).toBe(first.relationships)
    expect(second.linkEdges).toBe(first.linkEdges)
    asked = 0
    edges = landed(edges, [rel('f:new', 'FLOWS_TO')])
    const third = split.of(edges, isContainment, linkTypes)
    expect(asked).toBe(1)
    expect(third.relationships).toEqual([...first.relationships, edges[edges.length - 1]])
    expect(third.linkEdges).toBe(first.linkEdges)
  })
})
