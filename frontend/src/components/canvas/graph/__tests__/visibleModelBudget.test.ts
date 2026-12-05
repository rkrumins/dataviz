/**
 * The board draws no more than it has room for: the top of the board first, in reading order, then
 * each open container in the order it was opened — never before the containers it is drawn in. A
 * container short of room draws what fits of its window and a tile that says the board is full;
 * opening one takes only what is left, and a page landing takes room from no other container.
 */
import fc from 'fast-check'
import { describe, expect, it } from 'vitest'

import { containmentIndexOf } from '@/lib/storeIndex'
import { endPlacer, lineFrontier } from '../model/lines'
import { TOP, aliasId, moreTileId, skeletonId, type VisibleEntity, type VisibleMore, type VisibleTree } from '../model/types'
import { contains, estate, node, tree, type Estate } from './fixtures'

const entity = (vt: VisibleTree, id: string) => vt.items.get(id) as VisibleEntity
const tile = (vt: VisibleTree, owner: string | null) => vt.items.get(moreTileId(owner)) as VisibleMore | undefined
/** What React Flow would be handed: every item but a table's rows. */
const drawn = (vt: VisibleTree) => [...vt.items.values()].filter((i) => i.kind !== 'row').length

describe('the top of the board', () => {
  it('takes room first, in reading order; what is past it the top’s tile stands for, lines and all', () => {
    const est = estate(5, 2)
    const vt = tree(est, { drawMax: 4 })
    expect(vt.roots).toEqual(['d0', 'd1', 'd2', moreTileId(null)])
    expect(tile(vt, null)).toEqual({ kind: 'more', id: moreTileId(null), parentId: null, ownerId: null, depth: 0, hidden: 2, full: true })
    expect(vt.leftOut).toEqual(new Set(['d3', 'd4']))
    expect(vt.budget).toEqual({ room: 0, grants: new Map() })
    // Their flows end at the tile, and are asked as the cards they would be.
    const containment = containmentIndexOf(est.edges, ['CONTAINS'])
    const placer = endPlacer(vt, (id) => containment.parentEdgeOf.get(id)?.source)
    expect(placer.keyOf(placer.placeOf('d4.s1.a0')!)).toBe(moreTileId(null))
    expect(lineFrontier(vt).rows).toEqual(expect.arrayContaining(['d3', 'd4']))
  })

  it('draws what a reveal kept there whatever room is left', () => {
    const vt = tree(estate(5, 2), { drawMax: 4, kept: new Map([[TOP, new Set(['d4'])]]) })
    expect(vt.roots).toEqual(['d0', 'd1', 'd2', 'd4', moreTileId(null)])
    expect(tile(vt, null)).toMatchObject({ hidden: 1, full: true })
  })

  it('counts what it could not draw with what is not loaded yet — unknown under a filter', () => {
    const est = estate(5, 2)
    expect(tile(tree(est, { drawMax: 4, topMore: { hidden: 10 } }), null)).toMatchObject({ hidden: 12, full: true })
    expect(tile(tree(est, { drawMax: 4, topMore: { hidden: null } }), null)).toMatchObject({ hidden: null, full: true })
    expect(tile(tree(est, { drawMax: 4, topMore: { hidden: 10 }, filter: () => true }), null)).toMatchObject({ hidden: null, full: true })
  })
})

describe('open containers', () => {
  // Two domains of four systems: each wants four places, and has no tile to draw.
  const EST = estate(2, 4)
  // The top's tile, the two domains, then room for one domain's four and two of the other's.
  const DRAW_MAX = 1 + 2 + 4 + 2

  it('take room in the order they were opened: the last short of it draws what fits and a full tile', () => {
    const vt = tree(EST, { expanded: new Set(['d1', 'd0']), drawMax: DRAW_MAX })
    expect(vt.children.get('d1')).toEqual(['d1.s0', 'd1.s1', 'd1.s2', 'd1.s3'])
    expect(vt.children.get('d0')).toEqual(['d0.s0', moreTileId('d0')])
    expect(entity(vt, 'd0')).toMatchObject({ capped: true, cutTo: 1, hiddenChildren: 3 })
    expect(entity(vt, 'd1')).toMatchObject({ capped: false, hiddenChildren: 0 })
    expect(entity(vt, 'd1')).not.toHaveProperty('cutTo')
    expect(tile(vt, 'd0')).toMatchObject({ hidden: 3, capped: true, shown: 1, full: true })
    expect(vt.budget).toEqual({ room: 0, grants: new Map([['d1', { want: 4, got: 4 }], ['d0', { want: 4, got: 2 }]]) })
    // The other way round, the other is short.
    const other = tree(EST, { expanded: new Set(['d0', 'd1']), drawMax: DRAW_MAX })
    expect(other.children.get('d0')).toHaveLength(4)
    expect(other.children.get('d1')).toEqual(['d1.s0', moreTileId('d1')])
  })

  it('never take room before a container they are drawn in, however early they were opened', () => {
    // d0.s0 was opened first, but waits for d0 — and is the one short of room.
    const vt = tree(EST, { expanded: new Set(['d0.s0', 'd1', 'd0']), drawMax: 3 + 4 + 4 + 2 })
    expect([...vt.budget!.grants.keys()]).toEqual(['d1', 'd0', 'd0.s0'])
    expect(entity(vt, 'd0.s0')).toMatchObject({ cutTo: 1 })
    expect(vt.children.get('d0.s0')).toEqual(['d0.s0.a0', moreTileId('d0.s0')])
  })

  it('opened on a full board, one draws its tile and nothing else — and nothing drawn moves', () => {
    const before = tree(EST, { expanded: new Set(['d0', 'd1']), drawMax: 3 + 4 + 4 })
    expect(before.budget!.room).toBe(0)
    const after = tree(EST, { expanded: new Set(['d0', 'd1', 'd0.s1']), drawMax: 3 + 4 + 4 })
    expect(after.children.get('d0.s1')).toEqual([moreTileId('d0.s1')])
    expect(tile(after, 'd0.s1')).toMatchObject({ hidden: 4, capped: true, shown: 0, full: true })
    expect(entity(after, 'd0.s1')).toMatchObject({ expanded: true, cutTo: 0 })
    for (const [id, item] of before.items) if (id !== 'd0.s1') expect(after.items.get(id)).toEqual(item)
    for (const [id, kids] of before.children) expect(after.children.get(id)).toEqual(kids)
  })

  it('draws no skeletons past the room: with none, only its tile', () => {
    // A domain said to hold six, none loaded yet.
    const est: Estate = { nodes: [node('d', 'domain', 'D', 6)], edges: [] }
    const loading = { expanded: new Set(['d']), pagerHasMore: () => undefined, loading: new Set(['d']) }
    expect(tree(est, loading).children.get('d')).toHaveLength(6 + 1)
    // Room for three: two skeletons and the tile.
    const short = tree(est, { ...loading, drawMax: 1 + 1 + 3 })
    expect(short.children.get('d')).toEqual([skeletonId('d', 0), skeletonId('d', 1), moreTileId('d')])
    expect(tile(short, 'd')).toMatchObject({ hidden: 6, shown: 0, full: true })
    // No room: the tile alone — and with no count, it stands for what is not known yet.
    expect(tree(est, { ...loading, drawMax: 2 }).children.get('d')).toEqual([moreTileId('d')])
    const unknown: Estate = { nodes: [node('d', 'domain', 'D', null)], edges: [] }
    const none = tree(unknown, { ...loading, drawMax: 2 })
    expect(none.children.get('d')).toEqual([moreTileId('d')])
    expect(tile(none, 'd')).toMatchObject({ hidden: null, full: true })
  })

  it('draws what a reveal kept beside what fits, past the room', () => {
    const est = estate(1, 4)
    const vt = tree(est, { expanded: new Set(['d0']), kept: new Map([['d0', new Set(['d0.s3'])]]), drawMax: 3 })
    expect(vt.children.get('d0')).toEqual(['d0.s3', moreTileId('d0')])
    expect(tile(vt, 'd0')).toMatchObject({ hidden: 3, shown: 1, full: true })
  })

  it('lists a table’s rows at no cost', () => {
    const est = estate(1, 4)
    const path = ['d0', 'd0.s0', 'd0.s0.a0', 'd0.s0.a0.t0']
    const vt = tree(est, { expanded: new Set(path), drawMax: 1 + 1 + 4 + 4 + 4 })
    expect(vt.budget).toMatchObject({ room: 0 })
    expect(vt.budget!.grants.has('d0.s0.a0.t0')).toBe(false)
    expect(entity(vt, 'd0.s0.a0.t0')).toMatchObject({ display: 'rows', rows: ['d0.s0.a0.t0.c0', 'd0.s0.a0.t0.c1', 'd0.s0.a0.t0.c2', 'd0.s0.a0.t0.c3'] })
    expect(entity(vt, 'd0.s0.a0')).not.toHaveProperty('cutTo')
  })

  it('a child two would draw is drawn by the one with room for it — no alias where the other has none', () => {
    // a's parent edge names s0, but s0 opened last, with no room left.
    const est: Estate = {
      nodes: [node('d', 'domain', 'D', 2), node('s0', 'system', 'S0', 1), node('s1', 'system', 'S1', 1), node('a', 'application', 'A', 1)],
      edges: [contains('d', 's0'), contains('d', 's1'), contains('s0', 'a'), contains('s1', 'a')],
    }
    const open = { expanded: new Set(['d', 's1', 's0']) }
    expect(entity(tree(est, open), 'a').parentId).toBe('s0')
    const vt = tree(est, { ...open, drawMax: 1 + 1 + 2 + 1 })
    expect(entity(vt, 'a').parentId).toBe('s1')
    expect(vt.children.get('s1')).toEqual(['a'])
    expect(vt.children.get('s0')).toEqual([moreTileId('s0')])
    expect(vt.items.has(aliasId('s0', 'a'))).toBe(false)
    expect(vt.items.has(aliasId('s1', 'a'))).toBe(false)
  })
})

describe('at random', () => {
  const EST = estate(3, 3)
  const parentOf = new Map(EST.edges.map((e) => [e.target, e.source]))
  const containers = EST.nodes.filter((n) => (n.data.childCount ?? 0) > 0).map((n) => n.id)
  const isUnder = (id: string, above: string) => {
    for (let p = parentOf.get(id); p; p = parentOf.get(p)) if (p === above) return true
    return false
  }
  /** The estate with what these containers hold not loaded yet. */
  const unloaded = (gone: readonly string[]): Estate => {
    const out = new Set(EST.nodes.filter((n) => gone.some((g) => isUnder(n.id, g))).map((n) => n.id))
    return { nodes: EST.nodes.filter((n) => !out.has(n.id)), edges: EST.edges.filter((e) => !out.has(e.target)) }
  }
  // Containers opened with the way to them, in any order.
  const openWay = fc.subarray(containers, { maxLength: 16 }).chain((ids) => {
    const open = new Set<string>()
    for (const id of ids) for (let p: string | undefined = id; p; p = parentOf.get(p)) open.add(p)
    return fc.shuffledSubarray([...open], { minLength: open.size, maxLength: open.size })
  })
  const windows = fc.dictionary(fc.constantFrom(...containers), fc.integer({ min: 1, max: 5 }), { maxKeys: 6 })
  const base = { frameWindow: 2, rowsWindow: 2 }

  it('draws no more than the room, but for one tile per container opened with none — nothing loaded or not', () => {
    fc.assert(fc.property(
      openWay, windows, fc.subarray(containers, { maxLength: 4 }), fc.integer({ min: 1, max: 40 }),
      (open, win, gone, drawMax) => {
        const vt = tree(unloaded(gone), {
          ...base, expanded: new Set(open), windows: win, drawMax,
          pagerHasMore: (id) => (gone.includes(id) ? undefined : false), loading: new Set(gone),
        })
        const tilesPast = [...vt.budget!.grants].filter(([id, g]) => g.got === 0 && vt.items.has(moreTileId(id))).length
        expect(drawn(vt)).toBeLessThanOrEqual(drawMax + tilesPast)
      },
    ), { numRuns: 200 })
  })

  it('with room for all, draws exactly the board it would with no budget', () => {
    fc.assert(fc.property(
      openWay, windows, fc.subarray(containers, { maxLength: 4 }),
      (open, win, gone) => {
        const over = {
          ...base, expanded: new Set(open), windows: win,
          pagerHasMore: (id: string) => (gone.includes(id) ? undefined : false), loading: new Set(gone),
        }
        const { budget, ...rest } = tree(unloaded(gone), { ...over, drawMax: 1e9 })
        expect(budget).toBeDefined()
        expect(rest).toEqual(tree(unloaded(gone), over))
      },
    ), { numRuns: 150 })
  })

  it('opening a container changes no other container’s room', () => {
    fc.assert(fc.property(
      openWay, windows, fc.integer({ min: 1, max: 40 }), fc.nat(),
      (open, win, drawMax, pick) => {
        const before = tree(EST, { ...base, expanded: new Set(open), windows: win, drawMax })
        // A container drawn closed — nothing inside it open — opened now.
        const closed = [...before.items.values()].filter((i) => i.kind === 'entity' && i.isContainer && !i.expanded)
        if (closed.length === 0) return
        const x = closed[pick % closed.length].id
        const after = tree(EST, { ...base, expanded: new Set([...open, x]), windows: win, drawMax })
        for (const [id, g] of before.budget!.grants) expect(after.budget!.grants.get(id)).toEqual(g)
        expect(after.budget!.room).toBe(before.budget!.room - (after.budget!.grants.get(x)?.got ?? 0))
      },
    ), { numRuns: 150 })
  })

  it('a page landing takes room from no other container', () => {
    fc.assert(fc.property(
      openWay, windows, fc.integer({ min: 1, max: 40 }), fc.nat(),
      (open, win, drawMax, pick) => {
        // An open container nothing inside which is open: its page lands.
        const landing = open.filter((id) => !open.some((o) => isUnder(o, id)))
        if (landing.length === 0) return
        const l = landing[pick % landing.length]
        const over = { ...base, expanded: new Set(open), windows: win, drawMax }
        const before = tree(unloaded([l]), { ...over, pagerHasMore: (id) => (id === l ? undefined : false), loading: new Set([l]) })
        const after = tree(EST, over)
        for (const [id, g] of before.budget!.grants) {
          if (id !== l) expect(after.budget!.grants.get(id)!.got).toBeGreaterThanOrEqual(g.got)
        }
      },
    ), { numRuns: 150 })
  })
})
