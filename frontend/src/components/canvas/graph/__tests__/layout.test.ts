/**
 * The board's layout holds its invariants for any estate and any set of open containers:
 * deterministic whatever order the store holds things in, no two siblings overlap, every child
 * sits inside its frame's padding, and opening one container re-arranges only the containers that
 * hold it — everything before it in its own container stays exactly where it was.
 */
import fc from 'fast-check'
import { describe, expect, it } from 'vitest'

import { deckId, layoutNested, layoutTree, newLayoutCache, type Box, type BoardLayout } from '../layout/board'
import { SHELF_LANES } from '../layout/arrange'
import { orderChildren } from '../layout/order'
import { boardTokens, frameChrome } from '../layout/tokens'
import type { VisibleEntity, VisibleTree } from '../model/types'
import { estate, node, tree, type Estate } from './fixtures'

const t = boardTokens('comfortable')

const overlaps = (a: Box, b: Box) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h

function siblingsOverlap(vt: VisibleTree, layout: BoardLayout): string | null {
  const groups = [vt.roots, ...vt.children.values()]
  for (const group of groups) {
    for (let i = 0; i < group.length; i++) {
      for (let j = i + 1; j < group.length; j++) {
        const a = layout.absolute.get(group[i])!
        const b = layout.absolute.get(group[j])!
        if (overlaps(a, b)) return `${group[i]} overlaps ${group[j]}`
      }
    }
  }
  return null
}

/** Containers of an estate, opened in some subset. */
const containersOf = (est: Estate) => est.nodes.filter((n) => (n.data.childCount ?? 0) > 0).map((n) => n.id)

const openSet = (est: Estate) =>
  fc.subarray(containersOf(est), { maxLength: 40 }).map((ids) => new Set(ids))

const shuffled = <T,>(arr: readonly T[], seed: number) => {
  const out = [...arr]
  let s = seed || 1
  for (let i = out.length - 1; i > 0; i--) {
    s = (s * 16807) % 2147483647
    const j = s % (i + 1)
    ;[out[i], out[j]] = [out[j], out[i]]
  }
  return out
}

const EST = estate(4, 4)

describe('nested layout', () => {
  it('is deterministic whatever order the store holds nodes and edges in', () => {
    fc.assert(fc.property(openSet(EST), fc.integer({ min: 1, max: 1e6 }), (expanded, seed) => {
      const a = layoutNested({ tree: tree(EST, { expanded }), tokens: t, direction: 'LR' })
      const shuffledEst = { nodes: shuffled(EST.nodes, seed), edges: shuffled(EST.edges, seed + 7) }
      const b = layoutNested({ tree: tree(shuffledEst, { expanded }), tokens: t, direction: 'LR' })
      expect([...b.absolute.entries()].sort()).toEqual([...a.absolute.entries()].sort())
    }), { numRuns: 60 })
  })

  it('never overlaps two siblings, in either reading direction', () => {
    fc.assert(fc.property(openSet(EST), fc.constantFrom('LR' as const, 'TB' as const), (expanded, direction) => {
      const vt = tree(EST, { expanded })
      expect(siblingsOverlap(vt, layoutNested({ tree: vt, tokens: t, direction }))).toBeNull()
    }), { numRuns: 80 })
  })

  it('keeps every child inside its frame’s padding, below its header', () => {
    fc.assert(fc.property(openSet(EST), (expanded) => {
      const vt = tree(EST, { expanded })
      const layout = layoutNested({ tree: vt, tokens: t, direction: 'LR' })
      for (const [frame, kids] of vt.children) {
        const f = layout.absolute.get(frame)!
        const { header, pad } = frameChrome(vt.items.get(frame) as VisibleEntity, t)
        for (const k of kids) {
          const b = layout.absolute.get(k)!
          expect(b.x).toBeGreaterThanOrEqual(f.x + pad)
          expect(b.y).toBeGreaterThanOrEqual(f.y + header + pad)
          expect(b.x + b.w).toBeLessThanOrEqual(f.x + f.w - pad + 0.001)
          expect(b.y + b.h).toBeLessThanOrEqual(f.y + f.h - pad + 0.001)
        }
      }
    }), { numRuns: 60 })
  })

  it('re-arranges only the containers holding what was opened', () => {
    const est = estate(3, 3)
    const cache = newLayoutCache()
    const before = new Set(['d0', 'd1', 'd1.s0'])
    layoutNested({ tree: tree(est, { expanded: before }), tokens: t, direction: 'LR', cache })
    const keys = new Map([...cache].map(([id, e]) => [id, e.key]))
    layoutNested({ tree: tree(est, { expanded: new Set([...before, 'd1.s0.a1']) }), tokens: t, direction: 'LR', cache })
    const changed = [...cache].filter(([id, e]) => keys.get(id) !== e.key).map(([id]) => id).sort()
    // The new frame, the containers on its way up, and the top of the board.
    expect(changed).toEqual(['__top__', 'd1', 'd1.s0', 'd1.s0.a1'].sort())
  })

  it('opens a card below what is closed beside it, as wide as its island: only the cards after it in its lane move', () => {
    const est = estate(1, 9)
    const a = layoutNested({ tree: tree(est, { expanded: new Set(['d0']) }), tokens: t, direction: 'LR' })
    const vt = tree(est, { expanded: new Set(['d0', 'd0.s4']) })
    const b = layoutNested({ tree: vt, tokens: t, direction: 'LR' })
    const was = a.boxes.get('d0.s4')!
    const opened = b.boxes.get('d0.s4')!
    const closed = Array.from({ length: 9 }, (_, i) => `d0.s${i}`).filter((k) => k !== 'd0.s4')
    for (const k of closed) {
      const q = b.boxes.get(k)!
      expect(opened.y).toBeGreaterThanOrEqual(q.y + q.h)
    }
    const { pad } = frameChrome(vt.items.get('d0') as VisibleEntity, t)
    expect(opened.x).toBe(pad)
    expect(opened.x + opened.w).toBeCloseTo(b.boxes.get('d0')!.w - pad)
    // What comes before it keeps its place; each card after it moves up a place, into the one
    // before it: no gap is left.
    const all = Array.from({ length: 9 }, (_, i) => `d0.s${i}`)
    for (const k of closed) {
      const i = all.indexOf(k)
      expect(b.boxes.get(k)).toEqual(a.boxes.get(i < 4 ? k : all[i - 1]))
    }
    expect(was).not.toEqual(opened)
  })

  it('packs what is closed in shelves, at most six across', () => {
    const vt = tree(estate(1, 9), { expanded: new Set(['d0']) })
    const layout = layoutNested({ tree: vt, tokens: t, direction: 'LR' })
    const xs = new Set(vt.children.get('d0')!.map((k) => layout.boxes.get(k)!.x))
    expect(xs.size).toBe(SHELF_LANES)
  })

  it('stretches what is open to the width of what holds it, all the way down', () => {
    const vt = tree(estate(2, 5), { expanded: new Set(['d0', 'd0.s1', 'd0.s1.a2']) })
    const layout = layoutNested({ tree: vt, tokens: t, direction: 'LR' })
    for (const [outer, inner] of [['d0', 'd0.s1'], ['d0.s1', 'd0.s1.a2']]) {
      const { pad } = frameChrome(vt.items.get(outer) as VisibleEntity, t)
      const o = layout.absolute.get(outer)!
      const i = layout.absolute.get(inner)!
      expect(i.x).toBeCloseTo(o.x + pad)
      expect(i.x + i.w).toBeCloseTo(o.x + o.w - pad)
    }
  })

  it('sets a table listing its columns below the closed cards beside it, at its own width', () => {
    const vt = tree(estate(1, 5), { expanded: new Set(['d0', 'd0.s0', 'd0.s0.a0', 'd0.s0.a0.t1', 'd0.s0.a0.t3']) })
    const layout = layoutNested({ tree: vt, tokens: t, direction: 'LR' })
    const kids = vt.children.get('d0.s0.a0')!
    const open = ['d0.s0.a0.t1', 'd0.s0.a0.t3'].map((id) => layout.boxes.get(id)!)
    for (const k of kids.filter((id) => !['d0.s0.a0.t1', 'd0.s0.a0.t3'].includes(id))) {
      const b = layout.boxes.get(k)!
      for (const table of open) expect(table.y).toBeGreaterThanOrEqual(b.y + b.h)
    }
    for (const table of open) expect(table.w).toBe(t.cardW)
    // Side by side, top-aligned.
    expect(open[0].y).toBe(open[1].y)
    expect(open[1].x).toBeGreaterThan(open[0].x)
  })

  it('sets many small open containers side by side, in columns', () => {
    const est = estate(1, 8)
    const open = new Set(['d0', ...Array.from({ length: 8 }, (_, i) => `d0.s${i}`)])
    const layout = layoutNested({ tree: tree(est, { expanded: open, frameWindow: 2, windows: { d0: 8 } }), tokens: t, direction: 'LR' })
    const xs = new Set(Array.from({ length: 8 }, (_, i) => layout.boxes.get(`d0.s${i}`)!.x))
    expect(xs.size).toBeGreaterThan(1)
    const island = layout.boxes.get('d0')!
    expect(island.w / island.h).toBeGreaterThan(0.8)
  })

  it('lays out 1,500 cards quickly', () => {
    const est = estate(6, 6)                     // 6 + 36 + 216 + 1296 + …
    const expanded = new Set(est.nodes.filter((n) => n.id.split('.').length <= 3).map((n) => n.id))
    const vt = tree(est, { expanded, frameWindow: 200, rowsWindow: 6 })
    const started = performance.now()
    layoutNested({ tree: vt, tokens: t, direction: 'LR' })
    expect(performance.now() - started).toBeLessThan(250)   // the harness holds it to 20 ms
  })
})

describe('tree layout (an org chart)', () => {
  const rowIds = (layout: BoardLayout, parent: string | null) => layout.rows!.get(parent)!.map((c) => c.id)

  it('centres every open card over the row hanging below it, and keeps every card in its depth’s lane', () => {
    fc.assert(fc.property(openSet(EST), (expanded) => {
      const vt = tree(EST, { expanded })
      const layout = layoutTree({ tree: vt, tokens: t, direction: 'TB' })
      const box = (id: string) => layout.absolute.get(id)!
      for (const [parent, row] of layout.rows!) {
        if (parent == null || row.length === 0) continue
        const l = Math.min(...row.map((c) => box(c.id).x))
        const r = Math.max(...row.map((c) => box(c.id).x + box(c.id).w))
        expect(Math.abs(box(parent).x + box(parent).w / 2 - (l + r) / 2)).toBeLessThan(1)
      }
      const walk = (parent: string | null, depth: number) => {
        for (const c of layout.rows!.get(parent) ?? []) {
          const lane = layout.lanes![depth]
          expect(box(c.id).y).toBe(lane.y)
          expect(box(c.id).y + box(c.id).h).toBeLessThanOrEqual(lane.y + lane.h + 0.001)
          if (c.kind === 'branch') walk(c.id, depth + 1)
        }
      }
      walk(null, 0)
    }), { numRuns: 60 })
  })

  it('shows up to six closed cards in a row and folds the rest into a deck at its end', () => {
    const vt = tree(estate(1, 14), { expanded: new Set(['d0']), frameWindow: 200 })
    const layout = layoutTree({ tree: vt, tokens: t, direction: 'TB' })
    expect(layout.rows!.get('d0')!.map((c) => c.kind)).toEqual([...Array(6).fill('card'), 'deck'])
    expect(layout.decks!.get(deckId('d0'))).toMatchObject({ parent: 'd0', hidden: 0 })
    expect(layout.decks!.get(deckId('d0'))!.folded).toHaveLength(8)
    for (const id of layout.decks!.get(deckId('d0'))!.folded) {
      expect(layout.absolute.has(id)).toBe(false)
      expect(layout.foldedTo!.get(id)).toBe(deckId('d0'))
    }
  })

  it('with nothing open, lays the top of the board out as a grid six wide — twelve at most, then a deck', () => {
    const top = layoutTree({ tree: tree(estate(14, 1)), tokens: t, direction: 'TB' })
    expect(top.rows!.get(null)!.map((c) => c.kind)).toEqual([...Array(12).fill('card'), 'deck'])
    const ys = new Set([...top.absolute.values()].map((b) => b.y))
    expect(ys.size).toBe(3)
    expect(new Set([...top.absolute.values()].map((b) => b.x)).size).toBe(6)
    expect(top.lanes).toHaveLength(1)
  })

  it('in that grid, an open card with nothing under it takes a summary card’s room', () => {
    // Eight domains at the top, their counts not known, each opened and found empty: summary cards,
    // wider than closed ones, with nothing hanging below them.
    const est: Estate = { nodes: Array.from({ length: 8 }, (_, i) => node(`d${i}`, 'domain', `D${i}`)), edges: [] }
    const layout = layoutTree({ tree: tree(est, { expanded: new Set(est.nodes.map((n) => n.id)) }), tokens: t, direction: 'TB' })
    expect(layout.rows!.get(null)!.map((c) => c.kind)).toEqual(Array(8).fill('card'))
    expect(layout.absolute.get('d0')).toMatchObject({ w: t.heroW, h: t.heroH })
    const all = [...layout.absolute.entries()]
    const overlapping = all.flatMap(([a, ab], i) => all.slice(i + 1).filter(([, bb]) => overlaps(ab, bb)).map(([b]) => `${a}/${b}`))
    expect(overlapping).toEqual([])
    const right = Math.max(...all.map(([, b]) => b.x + b.w))
    expect(layout.width).toBeGreaterThanOrEqual(right)
  })

  it('beside an open child, keeps the two closed cards nearest it', () => {
    const vt = tree(estate(1, 10), { expanded: new Set(['d0', 'd0.s5']), frameWindow: 200 })
    const layout = layoutTree({ tree: vt, tokens: t, direction: 'TB' })
    expect(rowIds(layout, 'd0')).toEqual(['d0.s4', 'd0.s5', 'd0.s6', deckId('d0')])
    expect(layout.rows!.get('d0')![1].kind).toBe('branch')
  })

  it('packs a closed card right beside an open one, whatever hangs below it', () => {
    const vt = tree(estate(3, 6), { expanded: new Set(['d1', 'd1.s2', 'd1.s2.a2']), frameWindow: 200 })
    const layout = layoutTree({ tree: vt, tokens: t, direction: 'TB' })
    const [d0, d1] = ['d0', 'd1'].map((id) => layout.absolute.get(id)!)
    expect(d1.x - (d0.x + d0.w)).toBeLessThan(t.gapCross * 2 + 1)
  })

  it('never folds what is featured (the selection, what the reader took out of a deck)', () => {
    const vt = tree(estate(1, 14), { expanded: new Set(['d0']), frameWindow: 200 })
    const layout = layoutTree({ tree: vt, tokens: t, direction: 'TB', featured: new Set(['d0.s9']) })
    expect(rowIds(layout, 'd0')).toContain('d0.s9')
    expect(layout.decks!.get(deckId('d0'))!.folded).not.toContain('d0.s9')
  })

  it('folds what a window leaves out into the deck too', () => {
    const vt = tree(estate(1, 20), { expanded: new Set(['d0']) })
    const layout = layoutTree({ tree: vt, tokens: t, direction: 'TB' })
    expect(layout.decks!.get(deckId('d0'))).toMatchObject({ hidden: 8 })
    expect(layout.decks!.get(deckId('d0'))!.folded).toHaveLength(6)
    expect(layout.absolute.has('more:d0')).toBe(false)
  })

  it('gives an open entity a summary card, what it holds hanging below it', () => {
    const vt = tree(estate(1, 3), { expanded: new Set(['d0', 'd0.s1']) })
    const layout = layoutTree({ tree: vt, tokens: t, direction: 'TB' })
    expect(layout.absolute.get('d0')).toMatchObject({ w: t.heroW, h: t.heroH })
    expect(layout.rows!.get('d0')!.map((c) => [c.id, c.kind])).toEqual([['d0.s0', 'card'], ['d0.s1', 'branch'], ['d0.s2', 'card']])
    expect(layout.absolute.get('d0.s1.a0')!.y).toBe(layout.lanes![2].y)
  })

  it('never overlaps two cards, and hangs every row below its card', () => {
    fc.assert(fc.property(openSet(EST), (expanded) => {
      const vt = tree(EST, { expanded })
      const layout = layoutTree({ tree: vt, tokens: t, direction: 'TB' })
      const all = [...layout.absolute.entries()]
      for (let i = 0; i < all.length; i++) {
        for (let j = i + 1; j < all.length; j++) {
          if (overlaps(all[i][1], all[j][1])) throw new Error(`${all[i][0]} overlaps ${all[j][0]}`)
        }
      }
      for (const [parent, row] of layout.rows!) {
        if (parent == null) continue
        const p = layout.absolute.get(parent)!
        for (const c of row) expect(layout.absolute.get(c.id)!.y).toBeGreaterThanOrEqual(p.y + p.h + t.levelGap)
      }
    }), { numRuns: 60 })
  })
})

describe('child order', () => {
  it('puts sources before what they feed, and unlinked children after, in stable order', () => {
    const order = orderChildren(['a', 'b', 'c', 'd', 'e'], [{ source: 'c', target: 'a' }, { source: 'a', target: 'b' }])
    expect(order.components).toEqual([[['c'], ['a'], ['b']]])
    expect(order.isolated).toEqual(['d', 'e'])
  })

  it('breaks a cycle instead of looping', () => {
    const order = orderChildren(['a', 'b', 'c'], [
      { source: 'a', target: 'b' }, { source: 'b', target: 'c' }, { source: 'c', target: 'a' },
    ])
    expect(order.components).toHaveLength(1)
    expect(order.components[0].flat().sort()).toEqual(['a', 'b', 'c'])
  })

  it('gives the same order whatever order the links arrive in', () => {
    fc.assert(fc.property(
      fc.array(fc.tuple(fc.integer({ min: 0, max: 7 }), fc.integer({ min: 0, max: 7 })), { maxLength: 14 }),
      fc.integer({ min: 1, max: 1e6 }),
      (pairs, seed) => {
        const ids = ['a', 'b', 'c', 'd', 'e', 'f', 'g', 'h']
        const edges = pairs.map(([s, d]) => ({ source: ids[s], target: ids[d] }))
        expect(orderChildren(ids, shuffled(edges, seed))).toEqual(orderChildren(ids, edges))
      },
    ), { numRuns: 100 })
  })
})

describe('cards moved by hand', () => {
  const est = estate(1, 6)
  const vt = tree(est, { expanded: new Set(['d0']) })
  const base = layoutNested({ tree: vt, tokens: t, direction: 'LR' })
  // d0 is an island: its tab above what it holds, its pad around it.
  const { header, pad } = frameChrome(vt.items.get('d0') as VisibleEntity, t)
  const contentOf = (id: string) => {
    const b = base.boxes.get(id)!
    return { x: b.x - pad, y: b.y - header - pad }
  }

  it('keep where they were put, and nothing else lands on them', () => {
    const at = { x: 40, y: 0 }
    const layout = layoutNested({ tree: vt, tokens: t, direction: 'LR', pins: { 'd0>d0.s3': at } })
    const b = layout.boxes.get('d0.s3')!
    expect({ x: b.x - pad, y: b.y - header - pad }).toEqual(at)
    expect(siblingsOverlap(vt, layout)).toBeNull()
  })

  it('grow their frame to hold them', () => {
    const far = { x: 2000, y: 900 }
    const layout = layoutNested({ tree: vt, tokens: t, direction: 'LR', pins: { 'd0>d0.s1': far } })
    const frame = layout.boxes.get('d0')!
    const card = layout.absolute.get('d0.s1')!
    expect(frame.w).toBeGreaterThan(base.boxes.get('d0')!.w)
    expect(card.x + card.w).toBeLessThanOrEqual(frame.x + frame.w)
    expect(card.y + card.h).toBeLessThanOrEqual(frame.y + frame.h)
  })

  it('the one moved last keeps its place when two clash', () => {
    const spot = contentOf('d0.s0')
    const layout = layoutNested({ tree: vt, tokens: t, direction: 'LR', pins: { 'd0>d0.s4': spot, 'd0>d0.s5': spot } })
    const last = layout.boxes.get('d0.s5')!
    expect({ x: last.x - pad, y: last.y - header - pad }).toEqual(spot)
    expect(siblingsOverlap(vt, layout)).toBeNull()
  })

  it('keep their place across the top of the board too', () => {
    const top = tree(estate(4, 2))
    const layout = layoutNested({ tree: top, tokens: t, direction: 'LR', pins: { '__top__>d2': { x: 900, y: 10 } } })
    expect(layout.boxes.get('d2')).toMatchObject({ x: 900, y: 10 })
    expect(siblingsOverlap(top, layout)).toBeNull()
  })
})

describe('islands merged into one', () => {
  const est = estate(1, 1)
  const vt = tree(est, { expanded: new Set(['d0', 'd0.s0']) })

  it('gives a pass-through no chrome: its box is its island’s', () => {
    const layout = layoutNested({ tree: vt, tokens: t, direction: 'LR' })
    const outer = layout.absolute.get('d0')!
    const inner = layout.absolute.get('d0.s0')!
    expect(inner).toEqual(outer)
    expect(layout.boxes.get('d0.s0')).toMatchObject({ x: 0, y: 0 })
  })

  it('ignores a pin inside a pass-through: the island moves with the chain', () => {
    const layout = layoutNested({ tree: vt, tokens: t, direction: 'LR', pins: { 'd0>d0.s0': { x: 300, y: 200 } } })
    expect(layout.boxes.get('d0.s0')).toMatchObject({ x: 0, y: 0 })
  })
})


describe('tree order', () => {
  it('puts a parent’s children in their lineage’s order, sources first, its deck last', () => {
    const vt = tree(estate(1, 3), { expanded: new Set(['d0']), windows: { d0: 3 } })
    const edges = [{ source: 'd0.s2', target: 'd0.s0' }]
    const layout = layoutTree({ tree: vt, tokens: t, direction: 'TB', siblingEdges: () => edges })
    const ids = layout.rows!.get('d0')!.map((c) => c.id)
    expect(ids.indexOf('d0.s2')).toBeLessThan(ids.indexOf('d0.s0'))
  })

  it('records each open card’s span: the width of what hangs from it', () => {
    const vt = tree(estate(1, 3), { expanded: new Set(['d0', 'd0.s1']) })
    const layout = layoutTree({ tree: vt, tokens: t, direction: 'TB' })
    const span = layout.extents!.get('d0')!
    for (const id of ['d0.s0', 'd0.s1', 'd0.s2', 'd0.s1.a0']) {
      const b = layout.absolute.get(id)!
      expect(b.x).toBeGreaterThanOrEqual(span.x0)
      expect(b.x + b.w).toBeLessThanOrEqual(span.x1 + 0.001)
    }
  })
})
