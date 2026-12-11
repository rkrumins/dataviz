/**
 * What the board shows: the top level first, an open container's window of children with a
 * "+N more" tile for the rest, leaf children as rows, skeletons while a first page loads.
 */
import fc from 'fast-check'
import { describe, expect, it, vi } from 'vitest'

import { nodeIndexOf } from '@/lib/storeIndex'
import type { LineageEdge, LineageNode } from '@/store/canvas'
import { rowsCardHeight } from '../layout/board'
import { boardTokens } from '../layout/tokens'
import { TOP, moreTileId, skeletonId, type VisibleEntity } from '../model/types'
import { NAME_ORDER } from '../model/serverOrder'
import { stableOrder } from '../model/visibleModel'
import { contains, estate, landed, node, released, tree, type Estate } from './fixtures'

const entity = (t: ReturnType<typeof tree>, id: string) => t.items.get(id) as VisibleEntity

describe('the board’s visible tree', () => {
  it('starts from the entities nothing loaded contains, in the server’s order', () => {
    const est = { nodes: [node('b', 'domain', 'Domain 10', 2), node('a', 'domain', 'Domain 2', 2), node('x', 'system', 'Sys', 1)], edges: [contains('a', 'x')] }
    const t = tree(est)
    expect(t.roots).toEqual(['b', 'a'])            // "Domain 10" before "Domain 2", as it pages; x is inside a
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
    const t = tree(estate(1, 20), { expanded: new Set(['d0']), kept: kept([['d0', 'd0.s7']]) })
    const kids = t.children.get('d0')!
    expect(kids).toHaveLength(14)                  // the window's 12 (s0, s1, s10…s19), the kept one, the tile
    expect(kids[12]).toBe('d0.s7')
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
    expect(tree(est, { kept: kept([[TOP, 'd9']]) }).roots).toEqual(['d9', 'd0', 'd1'])   // "Zeta": capitals first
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
    expect(t.children.get('d')).toEqual(['s0', 's10', 's12', 's14', moreTileId('d')])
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
    expect(t.children.get('d')).toEqual(['s0', 's10', 's7', moreTileId('d')])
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

describe('a column filter — Filter columns on a table', () => {
  /** A table holding 150 columns: the first `paged` brought by pages (every fifth named for
   *  customers), and the `found` its filter's ask brought — which only a reveal could bring. */
  const columns = (paged: number, found: Array<[string, string]> = []): Estate => {
    const nodes = [node('t', 'table', 'orders', 150)]
    const edges = []
    for (let i = 0; i < paged; i++) {
      nodes.push(node(`t.c${i}`, 'column', i % 5 === 0 ? `customer_${i}` : `col_${i}`, 0))
      edges.push(contains('t', `t.c${i}`))
    }
    for (const [id, label] of found) {
      nodes.push({ ...node(id, 'column', label, 0), data: { ...node(id, 'column', label, 0).data, viaReveal: true } } as LineageNode)
      edges.push(contains('t', id))
    }
    return { nodes, edges }
  }
  const FOUND: Array<[string, string]> = [['t.f0', 'account_customer'], ['t.f1', 'zz_customer']]
  /** Narrowed to "customer": the table's rows whose name holds it, and what the server found. */
  const narrowedTo = (est: Estate, found: ReadonlySet<string>, over: Partial<Parameters<typeof tree>[1]> = {}) => {
    const labels = new Map(est.nodes.map((n) => [n.id, String(n.data.label)]))
    return tree(est, {
      expanded: new Set(['t']), pagerHasMore: () => true,
      narrowed: new Map([['t', { found, matches: (id: string) => labels.get(id)!.includes('customer') }]]),
      ...over,
    })
  }

  it('draws what the server found beside the paged rows that match, each taking a place in the window', () => {
    const est = columns(40, FOUND)
    const t = narrowedTo(est, new Set(['t.f0', 't.f1']))
    // Eight of the forty paged match, and the two found: ten, in name order.
    expect(entity(t, 't')).toMatchObject({ display: 'rows', narrowed: 'partial', loadedChildren: 42, filteredOut: 32, hiddenChildren: 140 })
    expect(entity(t, 't').rows).toEqual(['t.f0', 't.c0', 't.c10', 't.c15', 't.c20', 't.c25', 't.c30', 't.c35', 't.c5', 't.f1'])
    // A window of four takes the first four that pass, found or paged.
    const small = narrowedTo(est, new Set(['t.f0', 't.f1']), { windows: { t: 4 } })
    expect(entity(small, 't').rows).toEqual(['t.f0', 't.c0', 't.c10', 't.c15'])
    expect(entity(small, 't')).toMatchObject({ hiddenChildren: 146 })
  })

  it('lets through, of what matches, only what the search lets through too', () => {
    const est = columns(40, FOUND)
    // The search leaves out the second found column and every paged column ending in 0.
    const t = narrowedTo(est, new Set(['t.f0', 't.f1']), { filter: (id) => id !== 't.f1' && !/^t\.c\d*0$/.test(id) })
    expect(entity(t, 't').rows).toEqual(['t.f0', 't.c15', 't.c25', 't.c35', 't.c5'])
    expect(entity(t, 't')).toMatchObject({ narrowed: 'partial', filteredOut: 37, hiddenChildren: 145 })
  })

  it('leaves the rest of the board as it is: the top still counts what is not loaded', () => {
    // Narrowed by a column filter alone, the top of the board is not filtered: its tile keeps the
    // count of what the feed has not brought (a filter there could not say how many would pass).
    const t = narrowedTo(columns(40), new Set(), { topMore: { hidden: 140 } })
    expect(t.items.get(moreTileId(null))).toMatchObject({ kind: 'more', hidden: 140 })
    expect(t.items.get(moreTileId(null))).not.toHaveProperty('left')
    expect(t).not.toHaveProperty('leftOut')
  })

  it('draws a found column only while its table is narrowed — cleared, the table is as it was', () => {
    const est = columns(40, FOUND)
    const plain = tree(est, { expanded: new Set(['t']), pagerHasMore: () => true })
    const before = tree(columns(40), { expanded: new Set(['t']), pagerHasMore: () => true })
    expect(entity(plain, 't').rows).toEqual(entity(before, 't').rows)
    expect(entity(plain, 't')).not.toHaveProperty('narrowed')
  })

  it('takes what the server finds next, though the table’s columns are the same list', () => {
    // The order of a table's columns is kept per list: a new answer must not be read from it.
    const est = columns(40, FOUND)
    expect(entity(narrowedTo(est, new Set(['t.f0'])), 't').rows).not.toContain('t.f1')
    expect(entity(narrowedTo(est, new Set(['t.f0', 't.f1'])), 't').rows).toContain('t.f1')
    expect(entity(narrowedTo(est, new Set(['t.f0'])), 't').rows).not.toContain('t.f1')
  })

  it('says whether every match is known: every column loaded, or some still on the server', () => {
    const est = columns(40)
    expect(entity(narrowedTo(est, new Set(), { pagerHasMore: () => false }), 't').narrowed).toBe('complete')
    expect(entity(narrowedTo(est, new Set(), { pagerHasMore: () => true }), 't').narrowed).toBe('partial')
    // No page read yet: unknown, so not every match is known.
    expect(entity(narrowedTo(est, new Set(), { pagerHasMore: () => undefined }), 't').narrowed).toBe('partial')
    // Closed, it lists nothing: nothing to narrow.
    expect(entity(narrowedTo(est, new Set(), { expanded: new Set() }), 't')).not.toHaveProperty('narrowed')
  })

  it('keeps a table nothing in matches a rows card, one row high to say so', () => {
    const est = columns(40)
    const t = tree(est, {
      expanded: new Set(['t']), pagerHasMore: () => false,
      narrowed: new Map([['t', { found: new Set<string>(), matches: () => false }]]),
    })
    const table = entity(t, 't')
    expect(table).toMatchObject({ display: 'rows', rows: [], narrowed: 'complete', empty: false, filteredOut: 40, hiddenChildren: 150 })
    const tokens = boardTokens('comfortable')
    expect(rowsCardHeight(table, tokens)).toBe(tokens.cardH + tokens.rowH + tokens.rowsFooter + 6)
    // Not narrowed, a table with nothing to list has no row for it.
    expect(rowsCardHeight({ ...table, narrowed: undefined }, tokens)).toBe(tokens.cardH + tokens.rowsFooter + 6)
  })
})

describe('a container’s order, kept from one change to the next', () => {
  const opened = (est: Estate) => tree(est, { expanded: new Set(['d0']), windows: { d0: 36 } }).children.get('d0')

  it('is not sorted again for a page landing elsewhere', () => {
    const est = estate(2, 20)
    const before = opened(est)
    const compares = vi.spyOn(NAME_ORDER, 'compare')
    try {
      const after = opened(landed(est, [node('d1.sX', 'system')], [contains('d1', 'd1.sX')]))
      expect(after).toEqual(before)
      // The two domains at the top are compared; d0's twenty systems are not.
      expect(compares.mock.calls.length).toBeLessThan(5)
    } finally {
      compares.mockRestore()
    }
  })

  it('follows a child’s name filled in', () => {
    const est = estate(1, 20)
    expect(opened(est)![0]).toBe('d0.s0')
    const nodes = est.nodes.slice()
    const at = nodes.findIndex((n) => n.id === 'd0.s0')
    nodes[at] = node('d0.s0', 'system', 'zz last')
    const kids = opened({ nodes, edges: est.edges })!
    expect(kids[kids.length - 1]).toBe('d0.s0')
  })

  it('keeps no version of the store alive once pages have landed since', async () => {
    // d0 is opened once, then closed: its order is kept for when it opens again, but not the store
    // it was sorted in.
    let v = estate(3, 3)
    opened(v)
    const first = new WeakRef(v.nodes)
    for (let i = 0; i < 5; i++) {
      v = landed(v, [node(`x${i}`, 'domain')], [])
      tree(v)
    }
    expect(await released(first)).toBe(true)
  })
})

describe('the top of the board, followed from one landing to the next', () => {
  const LABELS = [undefined, 'Alpha', 'alpha', 'beta', 'item 2', 'item 10', 'Émile', '']
  const top = (id: string, label: string | undefined, urn: string, more: Record<string, unknown> = {}) =>
    ({ id, type: 'gx', position: { x: 0, y: 0 }, data: { label, urn, type: 'domain', ...more } }) as unknown as LineageNode
  /** A node filled in where it stands: its name (0), whether a reveal alone brought it (1), or
   *  whether it is a ghost (2). */
  const refill = (n: LineageNode, how: number, label: number) => ({
    ...n,
    data: how === 1 ? { ...n.data, viaReveal: !n.data?.viaReveal }
      : how === 2 ? { ...n.data, type: n.data?.type === 'ghost' ? 'domain' : 'ghost' }
        : { ...n.data, label: LABELS[label] },
  }) as LineageNode

  /** Every node tested with indexes built whole, and sorted: what the top of the board is. */
  const reference = (v: Estate, kept: ReadonlySet<string>) => {
    const index = new Map<string, LineageNode>()
    for (const n of v.nodes) {
      index.set(n.id, n)
      const urn = n.data?.urn as string | undefined
      if (urn && urn !== n.id && !index.has(urn)) index.set(urn, n)
    }
    // Placed by its first containment edge from another entity: one that holds itself is not its
    // own parent (R7.1).
    const parentOf = new Map<string, string>()
    for (const e of v.edges) if (e.source !== e.target && !parentOf.has(e.target)) parentOf.set(e.target, e.source)
    const ids = new Set<string>()
    for (const n of v.nodes) {
      if (n.id.startsWith('logical:') || n.data?.type === 'ghost' || (n.data?.viaReveal === true && !kept.has(n.id))) continue
      const parent = parentOf.get(n.id)
      if (parent === undefined || !index.has(parent)) ids.add(n.id)
    }
    return stableOrder([...ids], index)
  }

  const step = fc.oneof(
    // A landing: entities (named alike, apart only by case or number, or not at all; some brought
    // by a reveal alone, ghosts, logical groups; urns their own, shared, or an id still to come),
    // containment to and from them, loaded parents, parents not loaded yet and aliases, and some
    // entities filled in where they stand.
    { weight: 6, arbitrary: fc.record({
      kind: fc.constant('land' as const),
      nodes: fc.array(fc.tuple(fc.nat(LABELS.length - 1), fc.nat(4), fc.nat(2)), { maxLength: 6 }),
      edges: fc.array(fc.tuple(fc.nat(40), fc.nat(40)), { maxLength: 6 }),
      fill: fc.array(fc.tuple(fc.nat(40), fc.nat(2), fc.nat(LABELS.length - 1)), { maxLength: 3 }),
    }) },
    // What a reveal keeps at the top changed; entities and containment removed; an older version
    // drawn again; another board drawn in between.
    { weight: 1, arbitrary: fc.record({ kind: fc.constant('keep' as const), at: fc.nat(40) }) },
    { weight: 1, arbitrary: fc.record({ kind: fc.constant('rewrite' as const), at: fc.nat(40) }) },
    { weight: 1, arbitrary: fc.record({ kind: fc.constant('older' as const), back: fc.nat(3) }) },
    { weight: 1, arbitrary: fc.record({ kind: fc.constant('elsewhere' as const) }) },
  )

  it('is the top found and sorted whole, however the board got there', () => {
    fc.assert(fc.property(fc.array(step, { minLength: 1, maxLength: 16 }), (steps) => {
      let fresh = 0
      let v: Estate = { nodes: [], edges: [] }
      const versions = [v]
      let kept: ReadonlySet<string> = new Set()
      for (const s of steps) {
        let drawn = v
        if (s.kind === 'land') {
          const fill = new Map<number, LineageNode>()
          if (v.nodes.length > 0) for (const [i, how, label] of s.fill) fill.set(i % v.nodes.length, refill(v.nodes[i % v.nodes.length], how, label))
          const added = s.nodes.map(([label, flag, urnKind]) => {
            const id = `${flag === 3 ? 'logical:' : ''}t${fresh++}`
            const urn = urnKind === 0 ? `t${fresh + 1}` : urnKind === 1 ? 'p0' : id
            return top(id, LABELS[label], urn, flag === 1 ? { viaReveal: true } : flag === 2 ? { type: 'ghost' } : {})
          })
          const ends = ['x', 'p0', `t${fresh}`, `t${fresh + 1}`, ...v.nodes.map((n) => n.id), ...added.map((n) => n.id)]
          const edges = s.edges.map(([a, b]) =>
            ({ id: `c${fresh++}`, source: ends[a % ends.length], target: ends[b % ends.length], data: { edgeType: 'CONTAINS' } }) as LineageEdge)
          drawn = v = landed(v, added, edges, fill)
          versions.push(v)
        } else if (s.kind === 'keep') {
          kept = new Set(v.nodes.filter((_, i) => i % 3 === s.at % 3).map((n) => n.id))
        } else if (s.kind === 'rewrite') {
          drawn = v = { nodes: v.nodes.filter((_, i) => i !== s.at % Math.max(1, v.nodes.length)), edges: v.edges.filter((_, i) => i % 4 !== s.at % 4) }
          versions.push(v)
        } else if (s.kind === 'older') {
          drawn = versions[Math.max(0, versions.length - 1 - s.back)]
        } else {
          tree(estate(2, 1))
          continue
        }
        expect(tree(drawn, { kept: new Map([[TOP, kept]]) }).roots).toEqual(reference(drawn, kept))
      }
    }), { numRuns: 400 })
  })

  it('places a landing’s own entities in its order, comparing a handful of names', () => {
    const est = estate(300, 1)
    const before = tree(est).roots
    expect(before).toHaveLength(300)
    const next = landed(est, [node('d150x', 'domain'), node('d7.s9', 'system')], [contains('d7', 'd7.s9')])
    const compares = vi.spyOn(NAME_ORDER, 'compare')
    let roots: readonly string[]
    try {
      roots = tree(next).roots
      expect(compares.mock.calls.length).toBeLessThan(25)
    } finally {
      compares.mockRestore()
    }
    expect(roots).toEqual(stableOrder([...before, 'd150x'], nodeIndexOf(next.nodes)))
  })
})
