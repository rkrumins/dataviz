/**
 * The board from far away: a block per top-level entity (Islands), per lane (Tree), per column
 * (Flow) — each covering what it stands for, with the entities in it and the relationships inside
 * it, into it and out of it.
 */
import { describe, expect, it } from 'vitest'
import { layoutNested, layoutTree } from '../layout/board'
import { layoutFlow, FlowMemory } from '../layout/flow'
import { boardTokens } from '../layout/tokens'
import type { BoardLine } from '../model/lines'
import { LABEL, overviewBlocks, placeLabels, type OverviewBlock } from '../model/overview'
import { estate, tree } from './fixtures'

const t = boardTokens('comfortable')
const line = (s: string, d: string, weight = 1): BoardLine => ({
  id: `${s}>${d}`, source: { node: s, slot: '' }, target: { node: d, slot: '' }, sourceEntity: s, targetEntity: d,
  weight, types: [], members: [], rollup: false, partial: false, kind: 'lineage',
})
const inside = (outer: { x: number; y: number; w: number; h: number }, inner: { x: number; y: number; w: number; h: number }) =>
  inner.x >= outer.x - 0.5 && inner.y >= outer.y - 0.5 && inner.x + inner.w <= outer.x + outer.w + 0.5 && inner.y + inner.h <= outer.y + outer.h + 0.5

describe('the board from far away', () => {
  const vt = tree(estate(3, 3), { expanded: new Set(['d0']) })

  it('Islands: a block per top-level entity, its island or card, counting what is in it', () => {
    const layout = layoutNested({ tree: vt, tokens: t, direction: 'LR' })
    const lines = [line('d0.s0', 'd0.s1', 2), line('d0.s1', 'd1', 3), line('d2', 'd0.s2', 1)]
    const blocks = overviewBlocks({ arrangement: 'nested', tree: vt, layout, lines })
    expect(blocks.map((b) => b.entity)).toEqual(['d0', 'd1', 'd2'])
    const d0 = blocks[0]
    expect(d0.box).toEqual(layout.absolute.get('d0'))
    expect(d0).toMatchObject({ entities: 4, inside: 2, out: 3, in: 1 })
    expect(blocks[1]).toMatchObject({ entities: 1, in: 3, out: 0 })
  })

  it('Tree: a block per lane, spanning its cards, named for it', () => {
    const layout = layoutTree({ tree: vt, tokens: t, direction: 'TB' })
    const blocks = overviewBlocks({ arrangement: 'tree', tree: vt, layout, lines: [], laneTitle: (d) => ['Domains', 'Systems'][d] })
    expect(blocks.map((b) => b.title)).toEqual(['Domains', 'Systems'])
    expect(blocks[1].entities).toBe(3)
    for (const id of ['d0.s0', 'd0.s1', 'd0.s2']) expect(inside(blocks[1].box, layout.absolute.get(id)!)).toBe(true)
  })

  it('Flow: a block per column, and one for the cards no lineage links', () => {
    const layout = layoutFlow({ tree: vt, tokens: t, edges: [{ source: 'd0.s0', target: 'd1' }], memory: new FlowMemory(), settled: true })
    const blocks = overviewBlocks({
      arrangement: 'flow', tree: vt, layout, lines: [line('d0.s0', 'd1')],
      columnTitle: (i, n) => (i < 0 ? 'Unlinked' : i === 0 ? 'Sources' : i === n - 1 ? 'Consumers' : `Stage ${i + 1}`),
    })
    expect(blocks.map((b) => b.title)).toEqual(['Sources', 'Consumers', 'Unlinked'])
    expect(blocks[0]).toMatchObject({ entities: 1, out: 1 })
    expect(blocks[2].entities).toBe(3)
  })
})

describe('labels on the map', () => {
  const block = (id: string, x: number, y: number, w: number, h: number): OverviewBlock => ({ id, box: { x, y, w, h }, entities: 1, inside: 0, in: 0, out: 0 })

  it('labels the biggest blocks first, never two labels over each other', () => {
    const blocks = [block('small', 0, 0, 400, 300), block('big', 100, 0, 3000, 2000), block('far', 5000, 0, 400, 300)]
    const placed = placeLabels(blocks, 0.1)
    expect(placed.has('big')).toBe(true)
    expect(placed.has('small')).toBe(false)
    expect(placed.has('far')).toBe(true)
  })

  it('gives none to a block too small to see', () => {
    expect(placeLabels([block('dot', 0, 0, 100, 30)], 0.1).size).toBe(0)
    // A long, thin band (a level of the Tree) still carries its label.
    expect(placeLabels([block('lane', 0, 0, 5000, 80)], 0.1).size).toBe(1)
    expect(LABEL.h).toBeGreaterThan(0)
  })
})
