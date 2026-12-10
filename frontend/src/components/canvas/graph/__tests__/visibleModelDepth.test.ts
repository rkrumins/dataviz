/**
 * How deep the board opens (R7.2): no container is drawn open 64 levels or more below the focus.
 * There a container is drawn closed and too deep (Focus inside opens it), so everything that walks
 * what is drawn — the model's passes, both layouts — goes no deeper, however deep the loaded graph.
 */
import { describe, expect, it } from 'vitest'
import { layoutNested, layoutTree } from '../layout/board'
import { boardTokens } from '../layout/tokens'
import { DEPTH_MAX, type VisibleEntity, type VisibleTree } from '../model/types'
import { chain, contains, node, tree, type Estate } from './fixtures'

const allOpen = (est: Estate) => new Set(est.nodes.map((n) => n.id))
const entities = (vt: VisibleTree) => [...vt.items.values()].filter((i): i is VisibleEntity => i.kind === 'entity')
/** Every entity drawn: its depth, whether drawn open, and whether too deep to open here. */
const shape = (vt: VisibleTree) => entities(vt).map((e) => [e.id, e.depth, e.expanded, !!e.tooDeep])
/** No open frame at or past the cap; nothing drawn past it. */
function heldTo(vt: VisibleTree, cap: number) {
  for (const item of vt.items.values()) expect(item.depth).toBeLessThanOrEqual(cap)
  for (const e of entities(vt)) if (e.expanded) expect(e.depth).toBeLessThan(cap)
}

describe('how deep the board opens', () => {
  it('draws a chain of 20,000 open containers to 64 levels below the focus, and lays it out', () => {
    const est = chain(20_000)
    const vt = tree(est, { expanded: allOpen(est) })
    expect(DEPTH_MAX).toBe(64)
    expect(entities(vt)).toHaveLength(DEPTH_MAX + 1)
    expect(vt.items.get(`c${DEPTH_MAX}`)).toMatchObject({ depth: DEPTH_MAX, expanded: false, display: 'card', isContainer: true, tooDeep: true })
    expect(vt.items.has(`c${DEPTH_MAX + 1}`)).toBe(false)
    heldTo(vt, DEPTH_MAX)
    // Both layouts walk it once per drawn level.
    const t = boardTokens('comfortable')
    expect(layoutNested({ tree: vt, tokens: t, direction: 'LR' }).absolute.has(`c${DEPTH_MAX}`)).toBe(true)
    expect(layoutTree({ tree: vt, tokens: t, direction: 'TB' }).absolute.has(`c${DEPTH_MAX}`)).toBe(true)
  })

  it('draws a container at the cap closed and too deep, opened or not, and nothing inside it', () => {
    const est = chain(10)
    expect(shape(tree(est, { expanded: allOpen(est), depthMax: 3 }))).toEqual([
      ['c0', 0, true, false], ['c1', 1, true, false], ['c2', 2, true, false], ['c3', 3, false, true],
    ])
    expect(shape(tree(est, { expanded: new Set(['c0', 'c1', 'c2']), depthMax: 3 })).at(-1)).toEqual(['c3', 3, false, true])
    // One holding nothing has nothing to open (x keeps c2 a frame: with leaves alone it lists rows).
    const short = chain(4)
    short.nodes.push(node('x', 'container', 'x', 1))
    short.edges.push(contains('c2', 'x'))
    const vt = tree(short, { expanded: allOpen(short), depthMax: 3 })
    expect(vt.items.get('c3')).toMatchObject({ kind: 'entity', depth: 3, isContainer: false })
    expect((vt.items.get('c3') as VisibleEntity).tooDeep).toBeUndefined()
    expect(vt.items.get('x')).toMatchObject({ depth: 3, expanded: false, tooDeep: true })
  })

  it('counts levels from the focus', () => {
    const est = chain(10)
    const vt = tree(est, { expanded: allOpen(est), depthMax: 3, scopeRootId: 'c4' })
    expect(shape(vt)).toEqual([['c5', 0, true, false], ['c6', 1, true, false], ['c7', 2, true, false], ['c8', 3, false, true]])
  })

  it('opens nothing at or past the cap through a shortcut to a deep member', () => {
    // r holds c5 too: c5 is drawn under r, and the levels count from there.
    const est = chain(10)
    est.nodes.push(node('r', 'container', 'r', 1))
    est.edges.push(contains('r', 'c5'))
    const vt = tree(est, { expanded: allOpen(est), depthMax: 3 })
    heldTo(vt, 3)
    expect(shape(vt)).toEqual([
      ['c0', 0, true, false], ['c1', 1, true, false], ['c2', 2, true, false], ['c3', 3, false, true],
      ['r', 0, true, false], ['c5', 1, true, false], ['c6', 2, true, false], ['c7', 3, false, true],
    ])
  })

  it('closes a container placed at the cap that a shorter way reached first', () => {
    // a holds x as well, but x's own parent is b1 (its first containment edge): x is drawn under
    // b1, a level deeper than where the board first came to it, and x1 lands at the cap.
    const est: Estate = { nodes: [], edges: [] }
    for (const id of ['a', 'b', 'b1', 'x', 'x1', 'x2', 'x3']) est.nodes.push(node(id, 'container', id, id === 'x3' ? 0 : 1))
    est.edges.push(contains('b', 'b1'), contains('b1', 'x'), contains('a', 'x'), contains('x', 'x1'), contains('x1', 'x2'), contains('x2', 'x3'))
    const vt = tree(est, { expanded: allOpen(est), depthMax: 3 })
    heldTo(vt, 3)
    expect(vt.items.get('alias:a:x')).toMatchObject({ kind: 'alias', of: 'x', owner: 'b1' })
    expect(shape(vt)).toEqual([
      ['a', 0, true, false], ['b', 0, true, false], ['b1', 1, true, false], ['x', 2, true, false], ['x1', 3, false, true],
    ])
  })

  it('draws a child its own parent can’t, at the cap, in another parent that opens', () => {
    // r holds a, a holds b, b holds c, and r holds c too: the walk reaches c by that shortcut, but c is
    // drawn under b, at the cap — closed. c holds x (x's first containment edge), and a holds x too.
    const est: Estate = { nodes: [], edges: [] }
    for (const id of ['r', 'a', 'b', 'c', 'x']) est.nodes.push(node(id, 'container', id, id === 'x' ? 0 : 1))
    est.edges.push(contains('r', 'a'), contains('a', 'b'), contains('b', 'c'), contains('c', 'x'), contains('r', 'c'), contains('a', 'x'))
    const vt = tree(est, { expanded: allOpen(est), depthMax: 3 })
    heldTo(vt, 3)
    expect(shape(vt)).toEqual([
      ['r', 0, true, false], ['a', 1, true, false], ['b', 2, true, false], ['c', 3, false, true], ['x', 2, false, false],
    ])
    expect([...vt.items.values()].filter((i) => i.kind === 'alias').map((i) => i.id)).toEqual(['alias:r:c'])
  })
})
