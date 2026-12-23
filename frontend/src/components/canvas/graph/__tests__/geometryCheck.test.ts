/**
 * The no-overlap gate: it finds every kind of broken board, and every board the layout makes —
 * Islands, Tree, any set of open containers, either direction — passes it.
 */
import fc from 'fast-check'
import { describe, expect, it } from 'vitest'
import { geometryCheck, glideCrossings, type GeoNode } from '../layout/geometryCheck'
import { layoutNested, layoutTree, type BoardLayout } from '../layout/board'
import { boardTokens } from '../layout/tokens'
import type { VisibleTree } from '../model/types'
import { estate, tree } from './fixtures'

const box = (id: string, x: number, y: number, w = 100, h = 50, parent: string | null = null): GeoNode => ({ id, parent, x, y, w, h })

describe('the geometry gate', () => {
  it('passes a clean board', () => {
    expect(geometryCheck([box('a', 0, 0), box('b', 120, 0), box('c', 0, 60)], { nested: true }).count).toBe(0)
  })

  it('finds overlapping siblings, children outside their frame, duplicate ids, shared spots and drift', () => {
    const kinds = (nodes: GeoNode[], expected?: Map<string, { x: number; y: number; w: number; h: number }>) =>
      geometryCheck(nodes, { nested: true, expected }).problems.map((p) => p.kind)
    expect(kinds([box('a', 0, 0), box('b', 50, 20)])).toEqual(['overlap'])
    expect(kinds([box('f', 0, 0, 200, 200), box('c', 150, 10, 100, 50, 'f')])).toEqual(['outside'])
    expect(kinds([box('a', 0, 0), box('a', 300, 0)])).toEqual(['duplicate'])
    expect(kinds([box('a', 0, 0, 0, 0), box('b', 0, 0, 0, 0)])).toEqual(['spot'])
    expect(kinds([box('a', 0, 0)], new Map([['a', { x: 4, y: 0, w: 100, h: 50 }]]))).toEqual(['drift'])
    // Touching edges is not an overlap; siblings of different frames never overlap each other.
    expect(kinds([box('a', 0, 0), box('b', 100, 0)])).toEqual([])
    expect(kinds([box('f', 0, 0, 300, 300), box('g', 400, 0, 300, 300), box('x', 10, 10, 50, 50, 'f'), box('y', 410, 10, 50, 50, 'g')])).toEqual([])
  })

  it('finds a frame stacked at or over the lines, and anything else under the cards', () => {
    const layers = { frames: 115, cards: 130 }
    const at = (id: string, i: number, z: number | undefined, frame = false): GeoNode => ({ ...box(id, i * 200, 0), z, frame })
    const kinds = (nodes: GeoNode[], withLayers = true) =>
      geometryCheck(nodes, { nested: false, ...(withLayers ? { layers } : {}) }).problems.map((p) => `${p.kind}:${p.ids.join()}`)
    expect(kinds([at('f', 0, 114, true), at('c', 1, 130), at('t', 2, 131)])).toEqual([])
    expect(kinds([at('f', 0, 115, true), at('c', 1, 129)])).toEqual(['stack:f', 'stack:c'])
    // What says nothing of its stacking is not checked; nor is anything without the layers.
    expect(kinds([at('f', 0, undefined, true), at('c', 1, undefined)])).toEqual([])
    expect(kinds([at('f', 0, 115, true), at('c', 1, 129)], false)).toEqual([])
  })

  it('checks a board of 20,000 cards in a blink', () => {
    const nodes = Array.from({ length: 20_000 }, (_, i) => box(`n${i}`, (i % 200) * 110, Math.floor(i / 200) * 60))
    const started = performance.now()
    expect(geometryCheck(nodes, { nested: false }).count).toBe(0)
    expect(performance.now() - started).toBeLessThan(200)
  })

  it('counts, mid-glide, a gliding box crossing a still one — not what holds it, nor another glider', () => {
    const nodes = [
      box('f', 0, 0, 400, 300), box('a', 20, 40, 100, 50, 'f'), box('b', 60, 60, 100, 50, 'f'),
      box('s', 500, 0), box('g', 450, 20, 100, 50), box('h', 470, 30, 100, 50),
    ]
    // a crosses b, and g and h each cross s: 3. g and h cross each other too, both gliding: not counted.
    expect(glideCrossings(nodes, new Set(['a', 'g', 'h']))).toBe(3)
    // A frame gliding over its own children, still, crosses nothing they share; nor do they cross it.
    expect(glideCrossings(nodes, new Set(['f']))).toBe(0)
    expect(glideCrossings(nodes, new Set(['b']))).toBe(1)
    expect(glideCrossings(nodes, new Set())).toBe(0)
  })
})

/** The layout's boxes as the gate reads them. */
function geoOf(vt: VisibleTree, layout: BoardLayout, nested: boolean): GeoNode[] {
  return [...layout.absolute].map(([id, b]) => ({ id, parent: nested ? vt.items.get(id)?.parentId ?? null : null, ...b }))
}

describe('every board the layout makes passes the gate', () => {
  // As the board draws them: plain, and with the Technical view's identifier lines — on its cards,
  // and on a table's rows (below the name, or beside it at minimal).
  const TOKENS = [
    boardTokens('comfortable'),
    boardTokens('comfortable', { idLine: true }),
    boardTokens('compact', { idLine: true }),
    boardTokens('minimal', { idLine: true }),
  ]
  const EST = estate(4, 5)
  const containers = EST.nodes.filter((n) => (n.data.childCount ?? 0) > 0).map((n) => n.id)

  it('Islands, any open set, either direction', () => {
    fc.assert(fc.property(fc.subarray(containers, { maxLength: 40 }), fc.constantFrom('LR' as const, 'TB' as const), fc.constantFrom(...TOKENS), (open, direction, t) => {
      const vt = tree(EST, { expanded: new Set(open) })
      const layout = layoutNested({ tree: vt, tokens: t, direction })
      expect(geometryCheck(geoOf(vt, layout, true), { nested: true }).problems).toEqual([])
    }), { numRuns: 60 })
  })

  it('Tree, any open set', () => {
    fc.assert(fc.property(fc.subarray(containers, { maxLength: 40 }), fc.constantFrom(...TOKENS), (open, t) => {
      const vt = tree(EST, { expanded: new Set(open) })
      const layout = layoutTree({ tree: vt, tokens: t, direction: 'TB' })
      expect(geometryCheck(geoOf(vt, layout, false), { nested: false }).problems).toEqual([])
    }), { numRuns: 60 })
  })
})
