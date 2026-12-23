import { describe, expect, it } from 'vitest'
import { anchorOf, DASH_BUDGET, dashFor, roundedPath, treeRoute } from '../lines/geometry'
import { rowsCardHeight } from '../layout/board'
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

describe('where a line meets a table’s column', () => {
  const rows = ['t/c0', 't/c1', 't/c2', 't/c3', 't/c4']
  const table = frame({ id: 't', display: 'rows', rows, childCount: 40, loadedChildren: 40, hiddenChildren: 35 })

  it('at the middle of its row, as tall as the card lays it out — the Technical view’s identifier lines too', () => {
    for (const tokens of [t, boardTokens('comfortable', { idLine: true }), boardTokens('compact', { idLine: true }), boardTokens('minimal', { idLine: true })]) {
      const at = { x: 0, y: 0, w: tokens.cardW, h: rowsCardHeight(table.data.kind === 'entity' ? table.data.entity : (undefined as never), tokens) }
      const ys = rows.map((id) => anchorOf({ node: 't', slot: `row:${id}` }, 'in', table, at, tokens).y)
      const footer = anchorOf({ node: 't', slot: 'more' }, 'in', table, at, tokens).y
      rows.forEach((_, i) => {
        // Inside its own row's band, in its middle.
        expect(ys[i]).toBe(tokens.cardH + i * tokens.rowH + tokens.rowH / 2)
      })
      // The last row ends where the footer begins, and the footer's own end sits in the footer.
      expect(ys[rows.length - 1] + tokens.rowH / 2).toBeLessThanOrEqual(at.h - tokens.rowsFooter)
      expect(footer).toBe(at.h - tokens.rowsFooter / 2)
    }
    // An identifier below the name moves each row down by an identifier line per row above it.
    const plain = anchorOf({ node: 't', slot: 'row:t/c2' }, 'in', table, box, t).y
    const ids = boardTokens('comfortable', { idLine: true })
    expect(anchorOf({ node: 't', slot: 'row:t/c2' }, 'in', table, box, ids).y - plain).toBe((ids.cardH - t.cardH) + 2.5 * (ids.rowH - t.rowH))
  })
})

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

describe('a line\'s dashes', () => {
  const count = (dash: string, length: number) => length / dash.split(' ').map(Number).reduce((a, b) => a + b, 0)

  it('keeps its pattern while the line is short enough for it', () => {
    expect(dashFor('6 4', 300)).toBe('6 4')
    expect(dashFor('2,2', 100)).toBe('2,2')
    expect(dashFor('none', 10_000)).toBe('none')
  })

  it('stretches it past the budget, never adding dashes: dotted stays dotted, only wider apart', () => {
    for (const [dash, length] of [['6 4', 5_000], ['1 5', 2_400], ['2,2', 40_000]] as const) {
      const stretched = dashFor(dash, length)
      expect(stretched).not.toBe('none')
      expect(count(stretched, length)).toBeLessThanOrEqual(DASH_BUDGET + 0.5)
      const [on, off] = stretched.split(' ').map(Number)
      const [a, b] = dash.split(/[\s,]+/).map(Number)
      expect(on / off).toBeCloseTo(a / b, 1)
    }
  })
})
