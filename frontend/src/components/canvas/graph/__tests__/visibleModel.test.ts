/**
 * What the board shows: the top level first, an open container's window of children with a
 * "+N more" tile for the rest, leaf children as rows, skeletons while a first page loads.
 */
import { describe, expect, it } from 'vitest'

import { TOP, moreTileId, skeletonId, type VisibleEntity } from '../model/types'
import { contains, estate, node, tree, type Estate } from './fixtures'

const entity = (t: ReturnType<typeof tree>, id: string) => t.items.get(id) as VisibleEntity

describe('the board’s visible tree', () => {
  it('starts from the entities nothing loaded contains, in natural name order', () => {
    const est = { nodes: [node('b', 'domain', 'Domain 10', 2), node('a', 'domain', 'Domain 2', 2), node('x', 'system', 'Sys', 1)], edges: [contains('a', 'x')] }
    const t = tree(est)
    expect(t.roots).toEqual(['a', 'b'])            // "Domain 2" before "Domain 10"; x is inside a
    expect(entity(t, 'a')).toMatchObject({ display: 'card', expanded: false, isContainer: true, childCount: 2 })
  })

  it('shows an open container’s first window of children, then a tile for the rest', () => {
    const est = estate(1, 20)
    const t = tree(est, { expanded: new Set(['d0']), windows: {} })
    const kids = t.children.get('d0')!
    expect(kids).toHaveLength(13)                  // 12 systems + the more tile
    expect(kids[12]).toBe(moreTileId('d0'))
    expect(t.items.get(moreTileId('d0'))).toMatchObject({ kind: 'more', hidden: 8, ownerId: 'd0' })
    expect(entity(t, 'd0')).toMatchObject({ display: 'frame', hiddenChildren: 8 })
  })

  it('shows more of a container when its window grows', () => {
    const est = estate(1, 20)
    const t = tree(est, { expanded: new Set(['d0']), windows: { d0: 36 } })
    expect(t.children.get('d0')).toHaveLength(20)
    expect(t.items.has(moreTileId('d0'))).toBe(false)
  })

  it('lists a container’s leaf children as rows inside its card', () => {
    const est = estate(1, 3)
    const table = 'd0.s0.a0.t0'
    const t = tree(est, { expanded: new Set(['d0', 'd0.s0', 'd0.s0.a0', table]) })
    expect(entity(t, table)).toMatchObject({ display: 'rows', rows: [`${table}.c0`, `${table}.c1`, `${table}.c2`] })
    expect(t.items.get(`${table}.c1`)).toMatchObject({ kind: 'row', parentId: table, index: 1 })
    expect(t.children.has(table)).toBe(false)
  })

  it('knows a table opens as rows before its columns land — from the ontology', () => {
    const est = { nodes: [node('t', 'table', 'orders', 40)], edges: [] }
    const t = tree(est, { expanded: new Set(['t']), loading: new Set(['t']), pagerHasMore: () => undefined })
    expect(entity(t, 't')).toMatchObject({ display: 'rows', loading: true, rows: [] })
  })

  it('answers an open container at once with skeletons until its first page lands', () => {
    const est = { nodes: [node('d', 'domain', 'Finance', 9)], edges: [] }
    const t = tree(est, { expanded: new Set(['d']), loading: new Set(['d']), pagerHasMore: () => undefined })
    expect(t.children.get('d')!.slice(0, 2)).toEqual([skeletonId('d', 0), skeletonId('d', 1)])
    expect(t.children.get('d')!.filter((id) => id.startsWith('skeleton:'))).toHaveLength(6)
  })

  it('says an open container holds nothing once the server says so', () => {
    const est = { nodes: [node('d', 'domain', 'Empty', null)], edges: [] }
    const t = tree(est, { expanded: new Set(['d']), pagerHasMore: () => false })
    expect(entity(t, 'd')).toMatchObject({ display: 'frame', empty: true, hiddenChildren: 0 })
    expect(t.children.get('d')).toEqual([])
  })

  it('offers a chevron for an unknown count when the type holds others, and none for a leaf', () => {
    const est = { nodes: [node('s', 'system', 'Ledger', null), node('c', 'column', 'id', null)], edges: [] }
    const t = tree(est)
    expect(entity(t, 's').isContainer).toBe(true)
    expect(entity(t, 'c').isContainer).toBe(false)
  })

  it('puts a drilled-into container’s children at the top of the board', () => {
    const est = estate(2, 3)
    const t = tree(est, { scopeRootId: 'd1' })
    expect(t.roots).toEqual(['d1.s0', 'd1.s1', 'd1.s2'])
  })

  it('survives a containment cycle', () => {
    const est = { nodes: [node('a', 'container', 'A', 1), node('b', 'container', 'B', 1)], edges: [contains('a', 'b'), contains('b', 'a')] }
    const t = tree(est, { expanded: new Set(['a', 'b']), scopeRootId: 'a' })
    expect(t.roots).toEqual(['b'])
  })

  it('adds a tile at the top of the board for top-level entities not loaded yet', () => {
    const est = estate(2, 1)
    const t = tree(est, { topMore: { hidden: 140 } })
    expect(t.roots.at(-1)).toBe(moreTileId(null))
    expect(t.items.get(moreTileId(null))).toMatchObject({ hidden: 140, ownerId: null })
  })

  describe('islands', () => {
    it('merges a container holding only one open container into its island', () => {
      const t = tree(estate(1, 1), { expanded: new Set(['d0', 'd0.s0']) })
      expect(entity(t, 'd0')).toMatchObject({ passThrough: true, level: 1 })
      expect(entity(t, 'd0.s0')).toMatchObject({ passThrough: false, chain: ['d0'], level: 1 })
    })

    it('chains every container that holds only the next', () => {
      const t = tree(estate(1, 1), { expanded: new Set(['d0', 'd0.s0', 'd0.s0.a0']) })
      expect(entity(t, 'd0').passThrough).toBe(true)
      expect(entity(t, 'd0.s0').passThrough).toBe(true)
      expect(entity(t, 'd0.s0.a0')).toMatchObject({ chain: ['d0', 'd0.s0'], level: 1 })
    })

    it('merges nothing when the one child is closed, or more is hidden', () => {
      expect(entity(tree(estate(1, 1), { expanded: new Set(['d0']) }), 'd0').passThrough).toBe(false)
      const windowed = tree(estate(1, 3), { expanded: new Set(['d0', 'd0.s0']), windows: { d0: 1 } })
      expect(entity(windowed, 'd0')).toMatchObject({ passThrough: false, hiddenChildren: 2 })
    })

    it('counts levels in islands drawn, so a merged chain takes one', () => {
      const t = tree(estate(1, 2), { expanded: new Set(['d0', 'd0.s0', 'd0.s0.a0']) })
      expect([entity(t, 'd0').level, entity(t, 'd0.s0').level, entity(t, 'd0.s0.a0').level]).toEqual([1, 2, 3])
      expect(entity(t, 'd0.s1').level).toBe(0)
      const chained = tree(estate(1, 1), { expanded: new Set(['d0', 'd0.s0', 'd0.s0.a0']) })
      expect(entity(chained, 'd0.s0.a0').level).toBe(1)
    })

    it('counts from the container focused inside', () => {
      const t = tree(estate(1, 2), { expanded: new Set(['d0.s0', 'd0.s0.a0']), scopeRootId: 'd0' })
      expect([entity(t, 'd0.s0').level, entity(t, 'd0.s0.a0').level]).toEqual([1, 2])
    })
  })

  it('says a window is at its cap when Show more could add none', () => {
    const est = estate(1, 5)
    const capped = tree(est, { expanded: new Set(['d0']), windows: { d0: 3 }, windowMax: { frame: 3, rows: 3 } })
    expect(entity(capped, 'd0').capped).toBe(true)
    expect(capped.items.get(moreTileId('d0'))).toMatchObject({ capped: true, shown: 3, hidden: 2 })
    const room = tree(est, { expanded: new Set(['d0']), windows: { d0: 3 }, windowMax: { frame: 4, rows: 4 } })
    expect(entity(room, 'd0').capped).toBe(false)
    const all = tree(est, { expanded: new Set(['d0']), windows: { d0: 5 }, windowMax: { frame: 5, rows: 5 } })
    expect(entity(all, 'd0').capped).toBe(false)
  })
})

describe('children a reveal keeps beside a window', () => {
  /** d0's 20 systems, every one brought by a page, plus `extra` brought by a reveal alone. */
  const revealed = (extra: string[]): Estate => {
    const est = estate(1, 20)
    for (const id of extra) {
      est.nodes.push({ ...node(id, 'system', id, 0), data: { ...node(id, 'system', id, 0).data, viaReveal: true } } as typeof est.nodes[number])
      est.edges.push(contains('d0', id))
    }
    return est
  }
  const kept = (pairs: Array<[string, string]>) => {
    const map = new Map<string, Set<string>>()
    for (const [c, id] of pairs) map.set(c, new Set([...(map.get(c) ?? []), id]))
    return map
  }

  it('draws a kept child past the window beside it, in order, and counts it as shown', () => {
    const t = tree(estate(1, 20), { expanded: new Set(['d0']), kept: kept([['d0', 'd0.s17']]) })
    const kids = t.children.get('d0')!
    expect(kids).toHaveLength(14)                  // the window's 12, the kept one, the tile
    expect(kids[12]).toBe('d0.s17')
    expect(t.items.get(moreTileId('d0'))).toMatchObject({ hidden: 7 })
  })

  it('never draws a child only a reveal brought unless it is kept — warming a hit up shifts no window', () => {
    // "d0.a" sorts before every other system: drawn, it would push the 12th out of the window.
    const est = revealed(['d0.a'])
    const before = tree(estate(1, 20), { expanded: new Set(['d0']) }).children.get('d0')
    expect(tree(est, { expanded: new Set(['d0']) }).children.get('d0')).toEqual(before)
    const t = tree(est, { expanded: new Set(['d0']), kept: kept([['d0', 'd0.a']]) })
    // Kept, it is drawn — beside the window, which still takes the first 12 pages brought.
    expect(t.children.get('d0')!.slice(0, 13)).toEqual(['d0.a', ...before!.slice(0, 12)])
  })

  it('opens a container as a frame or rows by what pages brought — not by the one step a reveal keeps', () => {
    // A domain no page has opened, keeping a column a reveal went to: a domain holds systems.
    const est = { nodes: [node('d', 'domain', 'Finance', 400)], edges: [contains('d', 'col')] }
    est.nodes.push({ ...node('col', 'column', 'id', 0), data: { ...node('col', 'column', 'id', 0).data, viaReveal: true } } as typeof est.nodes[number])
    const t = tree(est, { expanded: new Set(['d']), pagerHasMore: () => undefined, kept: kept([['d', 'col']]) })
    expect(entity(t, 'd')).toMatchObject({ display: 'frame', hiddenChildren: 399 })
    expect(t.children.get('d')).toEqual(['col', moreTileId('d')])
  })

  it('draws a root only a reveal brought at the top only when kept there', () => {
    const est = estate(2, 1)
    const stray = { ...node('d9', 'domain', 'Zeta', 3), data: { ...node('d9', 'domain', 'Zeta', 3).data, viaReveal: true } } as typeof est.nodes[number]
    est.nodes.push(stray)
    expect(tree(est).roots).toEqual(['d0', 'd1'])
    expect(tree(est, { kept: kept([[TOP, 'd9']]) }).roots).toEqual(['d0', 'd1', 'd9'])
  })

  it('keeps beside a drilled-into container’s children what a reveal brought there', () => {
    const est = revealed(['d0.zz'])
    expect(tree(est, { scopeRootId: 'd0' }).roots).not.toContain('d0.zz')
    expect(tree(est, { scopeRootId: 'd0', kept: kept([['d0', 'd0.zz']]) }).roots).toContain('d0.zz')
  })
})


describe('a filter — the search’s Show only and Hide', () => {
  /** One domain holding `n` systems (s0…), each holding applications not loaded. */
  const flat = (n: number): Estate => ({
    nodes: [node('d', 'domain', 'Finance', n), ...Array.from({ length: n }, (_, i) => node(`s${i}`, 'system', `s${i}`, 3))],
    edges: Array.from({ length: n }, (_, i) => contains('d', `s${i}`)),
  })
  /** Lets the domain and its even systems through. */
  const even = (id: string) => !id.startsWith('s') || Number(id.slice(1)) % 2 === 0

  it('takes an open container’s window from what it lets through, and tells what it left out', () => {
    const t = tree(flat(20), { expanded: new Set(['d']), windows: { d: 4 }, filter: even })
    expect(t.children.get('d')).toEqual(['s0', 's2', 's4', 's6', moreTileId('d')])
    expect(entity(t, 'd')).toMatchObject({ display: 'frame', loadedChildren: 20, hiddenChildren: 16, filteredOut: 10 })
    // The tile stands for the 16 not drawn; the filter left out 10 of them — Show more brings 6.
    expect(t.items.get(moreTileId('d'))).toMatchObject({ hidden: 16, left: 10 })
    // No filter, no trace of one.
    const plain = tree(flat(20), { expanded: new Set(['d']) })
    expect(entity(plain, 'd')).not.toHaveProperty('filteredOut')
    expect(plain.items.get(moreTileId('d'))).not.toHaveProperty('left')
    expect(plain).not.toHaveProperty('leftOut')
  })

  it('keeps a tile for what it left out alone, so a container leaving something out is never merged', () => {
    const t = tree(flat(20), { expanded: new Set(['d']), filter: even })
    expect(t.children.get('d')).toHaveLength(11)    // the ten let through, and the tile
    expect(t.items.get(moreTileId('d'))).toMatchObject({ hidden: 10, left: 10 })
    const chain = tree(estate(1, 2), { expanded: new Set(['d0', 'd0.s0']), filter: (id) => id !== 'd0.s1' })
    expect(chain.children.get('d0')).toEqual(['d0.s0', moreTileId('d0')])
    expect(entity(chain, 'd0')).toMatchObject({ passThrough: false, hiddenChildren: 1, filteredOut: 1 })
  })

  it('never turns a frame into rows, nor a container it empties into one with nothing loaded', () => {
    // Every system left out: still a frame holding 20 — no skeletons, no first page asked again.
    const t = tree(flat(20), { expanded: new Set(['d']), filter: (id) => id === 'd' })
    expect(entity(t, 'd')).toMatchObject({ display: 'frame', loadedChildren: 20, empty: false, hiddenChildren: 20, filteredOut: 20 })
    expect(t.children.get('d')).toEqual([moreTileId('d')])
    // A table whose columns are all left out: still a rows card, listing none.
    const table = 'd0.s0.a0.t0'
    const rows = tree(estate(1, 3), { expanded: new Set(['d0', 'd0.s0', 'd0.s0.a0', table]), filter: (id) => !id.startsWith(`${table}.`) })
    expect(entity(rows, table)).toMatchObject({ display: 'rows', rows: [], loadedChildren: 3, hiddenChildren: 3, filteredOut: 3, empty: false })
  })

  it('draws what a reveal keeps beside the window, whatever the filter says', () => {
    const t = tree(flat(20), { expanded: new Set(['d']), windows: { d: 2 }, filter: even, kept: new Map([['d', new Set(['s7'])]]) })
    expect(t.children.get('d')).toEqual(['s0', 's2', 's7', moreTileId('d')])
    expect(t.items.get(moreTileId('d'))).toMatchObject({ hidden: 17, left: 9 })
  })

  it('is at its cap only while more it lets through is left', () => {
    const cap = { windows: { d: 3 }, windowMax: { frame: 3, rows: 3 }, expanded: new Set(['d']) }
    // Three let through, all three shown: all that is left is what the filter left out.
    const all = tree(flat(5), { ...cap, filter: (id) => id !== 's1' && id !== 's3' })
    expect(entity(all, 'd')).toMatchObject({ capped: false, hiddenChildren: 2, filteredOut: 2 })
    // Four let through, three shown: one more past the cap.
    const capped = tree(flat(5), { ...cap, filter: (id) => id !== 's1' })
    expect(entity(capped, 'd')).toMatchObject({ capped: true, hiddenChildren: 2, filteredOut: 1 })
  })

  it('filters the top of the board too, and asks nothing of a closed card’s children', () => {
    const asked: Array<[string, string | null]> = []
    const t = tree(estate(3, 1), { filter: (id, container) => { asked.push([id, container]); return id !== 'd1' } })
    expect(t.roots).toEqual(['d0', 'd2', moreTileId(null)])
    expect(t.items.get(moreTileId(null))).toMatchObject({ kind: 'more', ownerId: null, hidden: 1, left: 1 })
    expect([...t.leftOut!]).toEqual(['d1'])
    expect(asked).toEqual([['d0', null], ['d1', null], ['d2', null]])
  })

  it('keeps at the top what a reveal keeps there, and cannot say how many not loaded would pass', () => {
    const t = tree(estate(3, 1), { filter: (id) => id === 'd0', kept: new Map([[TOP, new Set(['d2'])]]), topMore: { hidden: 140 } })
    expect(t.roots).toEqual(['d0', 'd2', moreTileId(null)])
    expect(t.items.get(moreTileId(null))).toMatchObject({ hidden: null, left: 1 })
  })
})
