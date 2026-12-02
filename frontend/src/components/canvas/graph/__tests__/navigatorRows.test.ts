/**
 * The structure navigator's rows: the whole loaded graph by name, each open container's loaded
 * children whatever its window, a row for what it has not loaded, where each is on the board — and
 * a search keeping its matches and the containers above them.
 */
import { describe, expect, it } from 'vitest'
import { containmentIndexOf, nodeIndexOf } from '@/lib/storeIndex'
import { navigatorRows, type EntityRow, type NavigatorInput } from '../navigator/navigatorRows'
import { CAN_CONTAIN, estate, tree, type Estate } from './fixtures'

function input(est: Estate, over: Partial<NavigatorInput> & { windows?: Record<string, number>; scopeRootId?: string } = {}): NavigatorInput {
  const expanded = over.expanded ?? new Set<string>()
  const { windows, scopeRootId, ...rest } = over
  return {
    nodes: est.nodes,
    nodeIndex: nodeIndexOf(est.nodes),
    containment: containmentIndexOf(est.edges, ['CONTAINS']),
    expanded,
    scope: [],
    visible: tree(est, { expanded, windows: windows ?? {}, scopeRootId: scopeRootId ?? null }),
    canContain: (t) => CAN_CONTAIN[t] ?? [],
    pagerHasMore: () => false,
    nameOf: (id) => id,
    ...rest,
  }
}

const ids = (rows: ReturnType<typeof navigatorRows>['rows']) => rows.map((r) => r.id)
const entity = (rows: ReturnType<typeof navigatorRows>['rows'], id: string) => rows.find((r) => r.id === id) as EntityRow

describe('the navigator’s rows', () => {
  const EST = estate(2, 3)

  it('lists the top level, and below each open container all it has loaded, by name', () => {
    const { rows } = navigatorRows(input(EST, { expanded: new Set(['d0', 'd0.s1']) }))
    expect(ids(rows)).toEqual(['d0', 'd0.s0', 'd0.s1', 'd0.s1.a0', 'd0.s1.a1', 'd0.s1.a2', 'd0.s2', 'd1'])
    expect(entity(rows, 'd0.s1')).toMatchObject({ depth: 1, open: true, isContainer: true, posInSet: 2, setSize: 3, ancestors: ['d0'] })
    expect(entity(rows, 'd0.s1.a2').ancestors).toEqual(['d0', 'd0.s1'])
  })

  it('lists what a window leaves out, as behind it — and the rest of the board as drawn', () => {
    const { rows } = navigatorRows(input(EST, { expanded: new Set(['d0']), windows: { d0: 2 } }))
    expect(entity(rows, 'd0.s0').place).toBe('board')
    expect(entity(rows, 'd0.s2').place).toBe('hidden')
  })

  it('says what is outside where the board is focused, and the steps of the focus are open', () => {
    const { rows } = navigatorRows(input(EST, { scope: ['d0', 'd0.s1'], scopeRootId: 'd0.s1' }))
    expect(entity(rows, 'd0')).toMatchObject({ place: 'scope', open: true })
    expect(entity(rows, 'd0.s1')).toMatchObject({ place: 'scope', open: true })
    expect(entity(rows, 'd0.s1.a0').place).toBe('board')
    expect(entity(rows, 'd0.s0').place).toBe('outside')
    expect(entity(rows, 'd1').place).toBe('outside')
  })

  it('ends an open container with what it has not loaded', () => {
    const partial = { nodes: EST.nodes.filter((n) => n.id !== 'd0.s2'), edges: EST.edges.filter((e) => e.target !== 'd0.s2') }
    const { rows } = navigatorRows(input(partial, { expanded: new Set(['d0']) }))
    expect(rows[3]).toMatchObject({ kind: 'more', parentId: 'd0', remaining: 1, depth: 1 })
    const unknown = navigatorRows(input({ ...partial, nodes: partial.nodes.map((n) => (n.id === 'd0' ? { ...n, data: { ...n.data, childCount: undefined } } : n)) }, {
      expanded: new Set(['d0']), pagerHasMore: (id) => id === 'd0',
    }))
    expect(unknown.rows[3]).toMatchObject({ kind: 'more', remaining: null })
  })

  it('keeps a search’s matches and the containers above them, opened — and nothing else', () => {
    const nav = navigatorRows(input(EST, { query: ' S1.A2.T1.C0 ' }))
    expect(nav.matches).toBe(2)
    expect(ids(nav.rows)).toEqual([
      'd0', 'd0.s1', 'd0.s1.a2', 'd0.s1.a2.t1', 'd0.s1.a2.t1.c0',
      'd1', 'd1.s1', 'd1.s1.a2', 'd1.s1.a2.t1', 'd1.s1.a2.t1.c0',
    ])
    expect(entity(nav.rows, 'd0.s1.a2.t1.c0').match).toBe(true)
    expect(entity(nav.rows, 'd0.s1')).toMatchObject({ open: true, match: false, posInSet: 1, setSize: 1 })
  })

  it('lists 5,000 rows in time — and faster again once it knows what is loaded', () => {
    // The best of three, each first look over an estate of its own: a busy machine (the whole
    // suite at once) slows one look, not all three.
    const timed = (run: () => void) => {
      const started = performance.now()
      run()
      return performance.now() - started
    }
    let cold = Infinity
    let warm = Infinity
    for (let i = 0; i < 3; i++) {
      const big = estate(5, 10)
      const expanded = new Set(big.nodes.filter((n) => !/\.t\d+$/.test(n.id) && !/\.c\d+$/.test(n.id)).map((n) => n.id))
      const at = input(big, { expanded })
      cold = Math.min(cold, timed(() => expect(navigatorRows(at).rows.length).toBeGreaterThanOrEqual(5000)))
      // Closing one application: what is loaded did not change.
      const closed = new Set(expanded)
      closed.delete('d0.s0.a0')
      warm = Math.min(warm, timed(() => navigatorRows({ ...at, expanded: closed })))
    }
    expect(cold).toBeLessThan(80) // 55,555 loaded: the first look, cold
    expect(warm).toBeLessThan(15)
  })
})
