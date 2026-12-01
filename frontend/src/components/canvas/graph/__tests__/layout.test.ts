/**
 * The board's layout holds its invariants for any estate and any set of open containers:
 * deterministic whatever order the store holds things in, no two siblings overlap, every child
 * sits inside its frame's padding, and opening one container re-arranges only the containers that
 * hold it — everything before it in its own container stays exactly where it was.
 */
import fc from 'fast-check'
import { describe, expect, it } from 'vitest'

import { layoutNested, layoutTree, newLayoutCache, STACK_GAP, STACK_INSET, type Box, type BoardLayout } from '../layout/board'
import { orderChildren } from '../layout/order'
import { boardTokens, frameChrome } from '../layout/tokens'
import type { VisibleEntity, VisibleTree } from '../model/types'
import { estate, tree, type Estate } from './fixtures'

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

  it('leaves everything before an opened card in its container exactly where it was', () => {
    const est = estate(1, 9)
    const vt1 = tree(est, { expanded: new Set(['d0']) })
    const a = layoutNested({ tree: vt1, tokens: t, direction: 'LR' })
    const vt2 = tree(est, { expanded: new Set(['d0', 'd0.s4']) })
    const b = layoutNested({ tree: vt2, tokens: t, direction: 'LR' })
    // Lanes fill round-robin: s4 sits in some lane; the lanes before it, and what sits above it in
    // its own lane, keep their places.
    const kids = vt1.children.get('d0')!.filter((k) => k.startsWith('d0.'))
    const opened = b.boxes.get('d0.s4')!
    for (const k of kids) {
      const p = a.boxes.get(k)!
      const q = b.boxes.get(k)!
      if (p.x < opened.x || (p.x === opened.x && p.y < opened.y)) expect(q).toEqual(p)
    }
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

describe('tree layout', () => {
  const stackedIn = (layout: BoardLayout) => {
    const out = new Set<string>()
    for (const segs of layout.segments!.values()) {
      for (const seg of segs) if (seg.kind === 'stack') for (const column of seg.columns) for (const id of column) out.add(id)
    }
    return out
  }

  it('centres every open card over what hangs from it, and keeps every card in its depth’s lane', () => {
    fc.assert(fc.property(openSet(EST), (expanded) => {
      const vt = tree(EST, { expanded })
      const layout = layoutTree({ tree: vt, tokens: t, direction: 'TB' })
      const stacked = stackedIn(layout)
      const box = (id: string) => layout.absolute.get(id)!
      // A stacked card's column starts at its spine, left of the card.
      const left = (id: string) => box(id).x - (stacked.has(id) ? STACK_INSET : 0)
      const below = (id: string): string[] => (vt.children.get(id) ?? []).flatMap((k) => [k, ...below(k)])
      for (const [parent, kids] of vt.children) {
        if (kids.length === 0) continue
        const all = below(parent)
        const l = Math.min(...all.map(left))
        const r = Math.max(...all.map((id) => box(id).x + box(id).w))
        expect(Math.abs(box(parent).x + box(parent).w / 2 - (l + r) / 2)).toBeLessThan(1)
      }
      for (const [id, item] of vt.items) {
        if (item.kind === 'row') continue
        const lane = layout.lanes![item.depth]
        expect(box(id).y).toBeGreaterThanOrEqual(lane.y)
        expect(box(id).y + box(id).h).toBeLessThanOrEqual(lane.y + lane.h + 0.001)
      }
    }), { numRuns: 60 })
  })

  it('stacks a card’s closed children in columns of four', () => {
    const vt = tree(estate(1, 14), { expanded: new Set(['d0']), frameWindow: 200 })
    const layout = layoutTree({ tree: vt, tokens: t, direction: 'TB' })
    const segs = layout.segments!.get('d0')!
    expect(segs).toHaveLength(1)
    const seg = segs[0]
    expect(seg.kind === 'stack' && seg.columns.map((c) => c.length)).toEqual([4, 4, 4, 2])
    if (seg.kind !== 'stack') return
    for (const column of seg.columns) {
      const xs = new Set(column.map((id) => layout.absolute.get(id)!.x))
      expect(xs.size).toBe(1)
      column.slice(1).forEach((id, i) => {
        const above = layout.absolute.get(column[i])!
        expect(layout.absolute.get(id)!.y).toBe(above.y + above.h + STACK_GAP)
      })
    }
  })

  it('stands an open child in its parent’s row, what it holds hanging below it', () => {
    const vt = tree(estate(1, 3), { expanded: new Set(['d0', 'd0.s1']) })
    const layout = layoutTree({ tree: vt, tokens: t, direction: 'TB' })
    expect(layout.segments!.get('d0')!.map((g) => g.kind === 'branch' ? g.id : g.columns.flat())).toEqual([['d0.s0'], 'd0.s1', ['d0.s2']])
    expect(layout.absolute.get('d0.s1.a0')!.y).toBe(layout.lanes![2].y)
  })

  it('lays out the top of the board the same way, without wrapping it into bands', () => {
    const vt = tree(estate(9, 2), { expanded: new Set(['d4']) })
    const layout = layoutTree({ tree: vt, tokens: t, direction: 'TB' })
    expect(layout.segments!.get(null)!.map((g) => g.kind === 'branch' ? g.id : g.columns.map((c) => c.length))).toEqual([[4], 'd4', [4]])
    expect(layout.absolute.get('d4')!.y).toBe(0)
  })

  it('never overlaps two cards, and hangs every child below its parent', () => {
    fc.assert(fc.property(openSet(EST), (expanded) => {
      const vt = tree(EST, { expanded })
      const layout = layoutTree({ tree: vt, tokens: t, direction: 'TB' })
      const all = [...layout.absolute.entries()]
      for (let i = 0; i < all.length; i++) {
        for (let j = i + 1; j < all.length; j++) {
          if (overlaps(all[i][1], all[j][1])) throw new Error(`${all[i][0]} overlaps ${all[j][0]}`)
        }
      }
      for (const [parent, kids] of vt.children) {
        const p = layout.absolute.get(parent)!
        for (const k of kids) expect(layout.absolute.get(k)!.y).toBeGreaterThanOrEqual(p.y + p.h + t.levelGap)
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
  it('puts a parent’s children in their lineage’s order, sources first, its tile last', () => {
    const vt = tree(estate(1, 3), { expanded: new Set(['d0']), windows: { d0: 3 } })
    const edges = [{ source: 'd0.s2', target: 'd0.s0' }]
    const layout = layoutTree({ tree: vt, tokens: t, direction: 'TB', siblingEdges: () => edges })
    const ids = layout.segments!.get('d0')!.flatMap((g) => (g.kind === 'branch' ? [g.id] : g.columns.flat()))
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
