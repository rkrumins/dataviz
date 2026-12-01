import { describe, expect, it } from 'vitest'
import { anchorOf, roundedPath, treeRoute } from '../lines/geometry'
import { boardTokens } from '../layout/tokens'
import type { VisibleEntity } from '../model/types'
import type { BoardNode } from '../toFlow'

const t = boardTokens('comfortable')
const box = { x: 100, y: 50, w: 600, h: 400 }

function frame(over: Partial<VisibleEntity>): BoardNode {
  const entity = {
    kind: 'entity', id: 'f', parentId: null, depth: 0, display: 'frame', expanded: true, isContainer: true, deep: true,
    childCount: 3, loadedChildren: 3, rows: [], hiddenChildren: 0, loading: false, failed: false, empty: false,
    passThrough: false, chain: [], level: 1, ...over,
  } as VisibleEntity
  return { id: 'f', position: { x: 0, y: 0 }, data: { kind: 'entity', entity, arrangement: 'nested', direction: 'LR' } } as BoardNode
}

describe('where a line meets an open container', () => {
  it('an island: at its tab', () => {
    expect(anchorOf({ node: 'f', slot: '' }, 'in', frame({ level: 1 }), box, t)).toEqual({ x: 100, y: 50 + t.islandTab / 2 })
  })

  it('a section: at its title row', () => {
    expect(anchorOf({ node: 'f', slot: '' }, 'out', frame({ level: 3 }), box, t)).toEqual({ x: 700, y: 50 + t.sectionTitle / 2 })
  })

  it('a pass-through: at its island’s tab, which names it', () => {
    expect(anchorOf({ node: 'f', slot: '' }, 'in', frame({ passThrough: true, level: 1 }), box, t)).toEqual({ x: 100, y: 50 + t.islandTab / 2 })
  })
})

describe('Tree lines', () => {
  const lanes = [{ depth: 0, y: 0, h: 100 }, { depth: 1, y: 144, h: 300 }, { depth: 2, y: 488, h: 100 }]
  const routing = { lanes, depthOf: () => 0 }
  const card = (x: number, y: number) => ({ x, y, w: 264, h: 76 })
  const out = (b: { x: number; y: number; w: number; h: number }) => ({ x: b.x + b.w, y: b.y + b.h / 2 })
  const into = (b: { x: number; y: number; w: number; h: number }) => ({ x: b.x, y: b.y + b.h / 2 })

  it('curves forward within a lane', () => {
    const a = card(0, 144)
    const b = card(600, 144)
    expect(treeRoute(out(a), into(b), { lane: 1, box: a }, { lane: 1, box: b }, routing).route).toBeUndefined()
  })

  it('runs a backward line within a lane through the gap below it', () => {
    const a = card(600, 144)
    const b = card(0, 144)
    const g = treeRoute(out(a), into(b), { lane: 1, box: a }, { lane: 1, box: b }, routing)
    expect(g.route).toBe('gutter')
    expect(g.label.y).toBe(144 + 300 + 6)
    expect(g.d).toContain(`${600 + 264 + 6}`)
    expect(g.d).toContain(`${0 - 18}`)
  })

  it('runs a line between lanes just above the deeper lane, beside an open end’s whole span', () => {
    const a = card(300, 0)
    const b = card(0, 488)
    const g = treeRoute(out(a), into(b), { lane: 0, box: a, span: { x0: 100, x1: 900 } }, { lane: 2, box: b }, routing)
    expect(g.label.y).toBe(488 - 6)
    expect(g.d).toContain(`M 564 38 L ${900 + 6 - 8}`)
  })

  it('staggers parallel routes', () => {
    const a = card(600, 144)
    const b = card(0, 144)
    const first = treeRoute(out(a), into(b), { lane: 1, box: a }, { lane: 1, box: b }, routing, 0)
    const second = treeRoute(out(a), into(b), { lane: 1, box: a }, { lane: 1, box: b }, routing, 1)
    expect(second.label.y).toBeGreaterThan(first.label.y)
  })
})

describe('roundedPath', () => {
  it('rounds each corner, never past half a leg', () => {
    expect(roundedPath([{ x: 0, y: 0 }, { x: 10, y: 0 }, { x: 10, y: 100 }], 8)).toBe('M 0 0 L 5 0 Q 10 0 10 5 L 10 100')
  })
})
