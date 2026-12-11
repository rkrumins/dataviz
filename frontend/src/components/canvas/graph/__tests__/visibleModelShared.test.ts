/**
 * A child two open containers would draw is drawn once — by the container that owns it — and as an
 * alias in each other: no id is drawn twice, in any arrangement, and with nothing shared the board
 * is exactly the one it always was.
 */
import fc from 'fast-check'
import { describe, expect, it } from 'vitest'

import { FlowMemory, flowItems, layoutFlow } from '../layout/flow'
import { geometryCheck, type GeoNode } from '../layout/geometryCheck'
import { layoutNested, layoutTree, type BoardLayout } from '../layout/board'
import { boardTokens } from '../layout/tokens'
import { aliasId, type VisibleAlias, type VisibleEntity, type VisibleTree } from '../model/types'
import { newFlowCache, toFlowNodes } from '../toFlow'
import { contains, containsAgain, estate, input, node, tree, type Estate } from './fixtures'
import { buildVisibleTreeBefore } from './visibleModelBefore'

const t = boardTokens('comfortable')
const entity = (vt: VisibleTree, id: string) => vt.items.get(id) as VisibleEntity
const aliases = (vt: VisibleTree) => [...vt.items.values()].filter((i): i is VisibleAlias => i.kind === 'alias')

/** A domain holding two systems that both hold one application (which holds something: a frame
 *  draws it as a card). Of its two edges, the first names its parent. */
function diamond(first: 's0' | 's1'): Estate {
  const second = first === 's0' ? 's1' : 's0'
  return {
    nodes: [node('d', 'domain', 'D', 2), node('s0', 'system', 'S0', 1), node('s1', 'system', 'S1', 1), node('a', 'application', 'A', 1)],
    edges: [contains('d', 's0'), contains('d', 's1'), contains(first, 'a'), contains(second, 'a')],
  }
}

/** Every id the board draws as a node, as toFlow hands them to React Flow. */
const drawnIds = (vt: VisibleTree, layout: BoardLayout, arrangement: 'nested' | 'tree') =>
  toFlowNodes(vt, layout, arrangement, 'LR', newFlowCache()).map((n) => n.id)

describe('a child two open containers would draw', () => {
  it('is drawn once, in the container its parent edge names; the other draws an alias in its place', () => {
    const vt = tree(diamond('s0'), { expanded: new Set(['d', 's0', 's1']) })
    expect(entity(vt, 'a')).toMatchObject({ kind: 'entity', parentId: 's0' })
    expect(vt.children.get('s0')).toEqual(['a'])
    expect(vt.children.get('s1')).toEqual([aliasId('s1', 'a')])
    expect(vt.items.get(aliasId('s1', 'a'))).toEqual({ kind: 'alias', id: aliasId('s1', 'a'), parentId: 's1', depth: 2, of: 'a', owner: 's0' })
    // Shown either way: neither window hides it.
    expect(entity(vt, 's1')).toMatchObject({ hiddenChildren: 0, passThrough: false })
  })

  it('stays where its parent edge names, whichever other container opens before it in reading order', () => {
    const vt = tree(diamond('s1'), { expanded: new Set(['d', 's0', 's1']) })
    expect(entity(vt, 'a').parentId).toBe('s1')
    expect(vt.children.get('s0')).toEqual([aliasId('s0', 'a')])
    expect(aliases(vt).map((x) => x.owner)).toEqual(['s1'])
  })

  it('is the first open container’s in reading order while the one its parent edge names draws it not', () => {
    const est: Estate = {
      nodes: [node('d', 'domain', 'D', 3), node('s0', 'system', 'S0', 1), node('s1', 'system', 'S1', 1), node('s2', 'system', 'S2', 1), node('a', 'application', 'A', 1)],
      edges: [contains('d', 's0'), contains('d', 's1'), contains('d', 's2'), contains('s2', 'a'), contains('s1', 'a'), contains('s0', 'a')],
    }
    // s2 (its parent edge's) is closed: s0 comes first.
    const vt = tree(est, { expanded: new Set(['d', 's0', 's1']) })
    expect(entity(vt, 'a').parentId).toBe('s0')
    expect(vt.children.get('s1')).toEqual([aliasId('s1', 'a')])
    // Open s2 as well: the child moves to it, and both others draw aliases.
    const opened = tree(est, { expanded: new Set(['d', 's0', 's1', 's2']) })
    expect(entity(opened, 'a').parentId).toBe('s2')
    expect(aliases(opened).map((x) => x.parentId).sort()).toEqual(['s0', 's1'])
  })

  it('draws nothing where only one container would draw it — however many parents it has', () => {
    const vt = tree(diamond('s0'), { expanded: new Set(['d', 's1']) })
    expect(entity(vt, 'a').parentId).toBe('s1')
    expect(aliases(vt)).toEqual([])
  })

  it('stays at the top of the board when an open container holds it too', () => {
    // r's parent edge names a container not loaded: r is at the top — and in d.
    const est: Estate = {
      nodes: [node('d', 'domain', 'D', 1), node('r', 'system', 'R', 1)],
      edges: [contains('x', 'r'), contains('d', 'r')],
    }
    const vt = tree(est, { expanded: new Set(['d']) })
    expect(vt.roots).toEqual(['d', 'r'])
    expect(entity(vt, 'r').parentId).toBeNull()
    expect(vt.items.get(aliasId('d', 'r'))).toMatchObject({ kind: 'alias', of: 'r', owner: null })
  })

  it('stays at the top of a container focused inside, whichever parent its edge names', () => {
    const est: Estate = {
      nodes: [node('f', 'container', 'F', 2), node('k1', 'container', 'K1', 1), node('k2', 'container', 'K2', 1)],
      edges: [contains('f', 'k1'), contains('k1', 'k2'), contains('f', 'k2')],
    }
    const vt = tree(est, { scopeRootId: 'f', expanded: new Set(['k1']) })
    expect(vt.roots).toEqual(['k1', 'k2'])
    expect(entity(vt, 'k2').parentId).toBeNull()
    expect(vt.children.get('k1')).toEqual([aliasId('k1', 'k2')])
  })

  describe('rows count', () => {
    // An application holding a table and a column; the table holds the column too.
    const mixed = (first: 'a' | 't'): Estate => ({
      nodes: [node('a', 'application', 'A', 2), node('t', 'table', 'T', 1), node('c', 'column', 'C', 0)],
      edges: [contains('a', 't'), contains(first, 'c'), contains(first === 'a' ? 't' : 'a', 'c')],
    })

    it('a column its table owns stays a row there; the container drawing it as a card draws an alias', () => {
      const vt = tree(mixed('t'), { expanded: new Set(['a', 't']) })
      expect(vt.items.get('c')).toMatchObject({ kind: 'row', parentId: 't', index: 0 })
      expect(entity(vt, 't').rows).toEqual(['c'])
      expect(vt.children.get('a')).toEqual([aliasId('a', 'c'), 't'])
    })

    it('a column a container owns is its card; its table lists it all the same, as one item', () => {
      const vt = tree(mixed('a'), { expanded: new Set(['a', 't']) })
      expect(vt.items.get('c')).toMatchObject({ kind: 'entity', parentId: 'a' })
      expect(entity(vt, 't').rows).toEqual(['c'])
      expect(vt.children.get('a')).toEqual(['c', 't'])
      expect(aliases(vt)).toEqual([])
    })

    it('a column two tables list is one row, its owner’s', () => {
      const est: Estate = {
        nodes: [node('a', 'application', 'A', 2), node('t0', 'table', 'T0', 1), node('t1', 'table', 'T1', 1), node('c', 'column', 'C', 0)],
        edges: [contains('a', 't0'), contains('a', 't1'), contains('t1', 'c'), contains('t0', 'c')],
      }
      const vt = tree(est, { expanded: new Set(['a', 't0', 't1']) })
      expect(vt.items.get('c')).toMatchObject({ kind: 'row', parentId: 't1' })
      expect(entity(vt, 't0').rows).toEqual(['c'])
      expect(aliases(vt)).toEqual([])
    })
  })

  describe('cycles', () => {
    it('an ancestor met again is a loop tile: it names the entity, and where that is drawn', () => {
      const est: Estate = {
        nodes: [node('r', 'container', 'R', 1), node('a', 'container', 'A', 1), node('b', 'container', 'B', 1)],
        edges: [contains('r', 'a'), contains('a', 'b'), contains('b', 'a')],
      }
      const vt = tree(est, { expanded: new Set(['r', 'a', 'b']) })
      expect(vt.children.get('b')).toEqual([aliasId('b', 'a')])
      expect(vt.items.get(aliasId('b', 'a'))).toEqual({ kind: 'alias', id: aliasId('b', 'a'), parentId: 'b', depth: 3, of: 'a', owner: 'r', loop: true })
      expect(entity(vt, 'a').parentId).toBe('r')
    })

    it('focused inside a loop, the focus is a loop tile where it is met again — never drawn inside itself', () => {
      // a and b hold each other, and nothing else holds either.
      const est: Estate = {
        nodes: [node('a', 'container', 'A', 1), node('b', 'container', 'B', 1)],
        edges: [contains('a', 'b'), contains('b', 'a')],
      }
      const vt = tree(est, { expanded: new Set(['a', 'b']), scopeRootId: 'a' })
      expect(vt.roots).toEqual(['b'])
      expect(vt.children.get('b')).toEqual([aliasId('b', 'a')])
      expect(vt.items.get(aliasId('b', 'a'))).toMatchObject({ kind: 'alias', of: 'a', owner: null, loop: true, depth: 1 })
      expect([...vt.items.values()].filter((i) => i.kind === 'entity').map((i) => i.id)).toEqual(['b'])
    })

    it('focused inside an entity that holds itself, it is a loop tile at the top of its board — never drawn there', () => {
      const est: Estate = {
        nodes: [node('x', 'container', 'X', 2), node('k', 'container', 'K', 0)],
        edges: [contains('x', 'k'), contains('x', 'x')],
      }
      const loop = { kind: 'alias', id: aliasId('x', 'x'), parentId: null, depth: 0, of: 'x', owner: null, loop: true }
      for (const drawMax of [undefined, 10]) {
        const vt = tree(est, { expanded: new Set(['x']), scopeRootId: 'x', drawMax })
        expect(vt.items.has('x')).toBe(false)
        expect(vt.roots).toEqual(['k', aliasId('x', 'x')])
        expect(vt.items.get(aliasId('x', 'x'))).toEqual(loop)
      }
    })

    it('an entity that holds itself is its own loop tile', () => {
      const est: Estate = { nodes: [node('x', 'container', 'X', 1)], edges: [contains('x', 'x')] }
      const vt = tree(est, { expanded: new Set(['x']) })
      expect(vt.roots).toEqual(['x'])
      expect(entity(vt, 'x')).toMatchObject({ display: 'frame', hiddenChildren: 0, passThrough: false })
      expect(vt.children.get('x')).toEqual([aliasId('x', 'x')])
      expect(vt.items.get(aliasId('x', 'x'))).toMatchObject({ kind: 'alias', of: 'x', owner: null, loop: true, depth: 1 })
    })

    it('a loop the store’s first edge enters from inside is drawn all the same, from where the walk first reached it', () => {
      // r holds a, a and b hold each other, and s holds b too. The store's first edge to a is b's, so
      // a's parent is b, and b's is a: owned by each other, neither would be drawn.
      const est: Estate = {
        nodes: [node('r', 'container', 'R', 1), node('s', 'container', 'S', 1), node('a', 'container', 'A', 1), node('b', 'container', 'B', 1)],
        edges: [contains('b', 'a'), contains('r', 'a'), contains('a', 'b'), contains('s', 'b')],
      }
      const vt = tree(est, { expanded: new Set(['r', 's', 'a', 'b']) })
      expect(entity(vt, 'a').parentId).toBe('r')
      expect(entity(vt, 'b').parentId).toBe('a')
      expect(vt.children.get('b')).toEqual([aliasId('b', 'a')])
      expect(vt.items.get(aliasId('b', 'a'))).toMatchObject({ kind: 'alias', of: 'a', owner: 'r', loop: true })
      expect(vt.children.get('s')).toEqual([aliasId('s', 'b')])
      expect(vt.items.get(aliasId('s', 'b'))).toMatchObject({ kind: 'alias', of: 'b', owner: 'a' })
    })

    it('a cycle through two parents draws each entity once', () => {
      // r1 holds x, x and y hold each other, and r2 holds y — y's edge names r2.
      const est: Estate = {
        nodes: [node('r1', 'container', 'R1', 1), node('r2', 'container', 'R2', 1), node('x', 'container', 'X', 1), node('y', 'container', 'Y', 1)],
        edges: [contains('r1', 'x'), contains('r2', 'y'), contains('x', 'y'), contains('y', 'x')],
      }
      const vt = tree(est, { expanded: new Set(['r1', 'r2', 'x', 'y']) })
      expect(entity(vt, 'x').parentId).toBe('r1')
      expect(entity(vt, 'y').parentId).toBe('r2')
      expect(vt.children.get('x')).toEqual([aliasId('x', 'y')])
      expect(vt.children.get('y')).toEqual([aliasId('y', 'x')])
    })
  })
})

describe('with nothing shared, the board is the one it always was', () => {
  const EST = estate(3, 4)
  const containers = EST.nodes.filter((n) => (n.data.childCount ?? 0) > 0).map((n) => n.id)

  it('the same items, in the same order, for any open set and windows', () => {
    fc.assert(fc.property(
      fc.subarray(containers, { maxLength: 30 }),
      fc.dictionary(fc.constantFrom(...containers), fc.integer({ min: 0, max: 6 }), { maxKeys: 6 }),
      fc.option(fc.constantFrom(...containers), { nil: null }),
      (open, windows, scopeRootId) => {
        const over = { expanded: new Set(open), windows, scopeRootId, frameWindow: 3, rowsWindow: 2 }
        const now = tree(EST, over)
        const before = buildVisibleTreeBefore(input(EST, over))
        expect([...now.items.keys()]).toEqual([...before.items.keys()])
        expect(now).toEqual(before)
      },
    ), { numRuns: 100 })
  })

  it('and through a containment cycle, but for the loop tile where the cycle closes', () => {
    const est: Estate = {
      nodes: [node('r', 'container', 'R', 1), node('a', 'container', 'A', 1), node('b', 'container', 'B', 2), node('c', 'container', 'C', 0)],
      edges: [contains('r', 'a'), contains('a', 'b'), contains('b', 'a'), contains('b', 'c')],
    }
    const over = { expanded: new Set(['r', 'a', 'b']) }
    const before = buildVisibleTreeBefore(input(est, over))
    // Before, b drew nothing for a, while counting it among what it shows.
    expect(before.children.get('b')).toEqual(['c'])
    const loop = aliasId('b', 'a')
    const items = new Map(before.items).set(loop, { kind: 'alias', id: loop, parentId: 'b', depth: 3, of: 'a', owner: 'r', loop: true })
    const children = new Map(before.children).set('b', [loop, 'c'])
    expect(tree(est, over)).toEqual({ ...before, items, children })
  })
})

describe('a child its parent holds twice', () => {
  it('is drawn once, and the board holds in every arrangement', () => {
    // CONTAINS and contains between the same two entities: one child, as the server counts it.
    const est: Estate = {
      nodes: [node('d', 'domain', 'D', 2), node('s0', 'system', 'S0', 1), node('s1', 'system', 'S1', 0), node('a', 'application', 'A', 0)],
      edges: [contains('d', 's0'), contains('d', 's1'), containsAgain('d', 's0'), contains('s0', 'a'), containsAgain('s0', 'a')],
    }
    const vt = tree(est, { expanded: new Set(['d', 's0']) })
    expect(vt.children.get('d')).toEqual(['s0', 's1'])
    expect(entity(vt, 'd')).toMatchObject({ hiddenChildren: 0 })
    expect(aliases(vt)).toEqual([])
    for (const arrangement of ['nested', 'tree'] as const) {
      const layout = arrangement === 'nested'
        ? layoutNested({ tree: vt, tokens: t, direction: 'LR' })
        : layoutTree({ tree: vt, tokens: t, direction: 'TB' })
      const ids = drawnIds(vt, layout, arrangement)
      expect(new Set(ids).size).toBe(ids.length)
      const geo: GeoNode[] = ids.map((id) => ({ id, parent: arrangement === 'nested' ? vt.items.get(id)?.parentId ?? null : null, ...layout.absolute.get(id)! }))
      expect(geometryCheck(geo, { nested: arrangement === 'nested' }).problems).toEqual([])
    }
  })
})

describe('shared children, at random', () => {
  // The estate, with extra containment edges from containers to entities a level below elsewhere —
  // and a few anywhere, cycles among them.
  const BASE = estate(3, 3)
  const byLevel = (letter: string) => BASE.nodes.filter((n) => n.data.type?.toString().startsWith(letter)).map((n) => n.id)
  const containers = BASE.nodes.filter((n) => (n.data.childCount ?? 0) > 0).map((n) => n.id)
  const below: Record<string, string[]> = {
    domain: byLevel('s'), system: byLevel('a'), application: byLevel('t'), table: byLevel('c'),
  }
  const extraEdge = fc.oneof(
    { weight: 4, arbitrary: fc.constantFrom(...containers).chain((p) => {
      const type = String(BASE.nodes.find((n) => n.id === p)!.data.type)
      return fc.constantFrom(...below[type]).map((k) => [p, k] as const)
    }) },
    { weight: 1, arbitrary: fc.tuple(fc.constantFrom(...containers), fc.constantFrom(...containers)) },
  )
  const sharedEstate = fc.array(extraEdge, { maxLength: 12 }).map((extra): Estate => {
    // A second parent, or the same parent again under another spelling of the type.
    const pairs = new Set(BASE.edges.map((e) => `${e.source}>${e.target}`))
    const doubled = new Set<string>()
    const edges = [...BASE.edges]
    for (const [p, k] of extra) {
      const pair = `${p}>${k}`
      if (p === k || doubled.has(pair)) continue
      if (pairs.has(pair)) {
        doubled.add(pair)
        edges.push(containsAgain(p, k))
      } else {
        pairs.add(pair)
        edges.push(contains(p, k))
      }
    }
    return { nodes: BASE.nodes, edges }
  })

  // Containers opened with the way to them, so what they hold is drawn.
  const parentOf = new Map(BASE.edges.map((e) => [e.target, e.source]))
  const openWay = fc.subarray(containers, { maxLength: 14 }).map((ids) => {
    const open = new Set<string>()
    for (const id of ids) for (let p: string | undefined = id; p; p = parentOf.get(p)) open.add(p)
    return [...open]
  })

  it('draws every id once, every alias for an entity drawn where it says, and nothing overlaps — room or none', () => {
    fc.assert(fc.property(
      sharedEstate,
      openWay,
      fc.boolean(),
      fc.option(fc.integer({ min: 1, max: 60 }), { nil: undefined }),
      (est, open, edgesFirst, drawMax) => {
        // The order edges land in names each child's parent: either way, the board holds.
        const ordered = edgesFirst ? est : { nodes: est.nodes, edges: [...est.edges].reverse() }
        const vt = tree(ordered, { expanded: new Set(open), frameWindow: 4, rowsWindow: 3, drawMax })
        for (const a of aliases(vt)) {
          const real = vt.items.get(a.of)
          expect(real && real.kind !== 'alias').toBe(true)
          expect(real!.parentId).toBe(a.owner)
          expect(a.parentId).not.toBe(a.owner)
        }
        for (const arrangement of ['nested', 'tree'] as const) {
          const layout = arrangement === 'nested'
            ? layoutNested({ tree: vt, tokens: t, direction: 'LR' })
            : layoutTree({ tree: vt, tokens: t, direction: 'TB' })
          const ids = drawnIds(vt, layout, arrangement)
          expect(new Set(ids).size).toBe(ids.length)
          const geo: GeoNode[] = ids.map((id) => ({ id, parent: arrangement === 'nested' ? vt.items.get(id)?.parentId ?? null : null, ...layout.absolute.get(id)! }))
          expect(geometryCheck(geo, { nested: arrangement === 'nested' }).problems).toEqual([])
        }
        // Flow draws no alias: each entity once, with its path.
        const { items } = flowItems(vt)
        expect(new Set(items).size).toBe(items.length)
        expect(items.some((id) => vt.items.get(id)?.kind === 'alias')).toBe(false)
        const flow = layoutFlow({ tree: vt, tokens: t, edges: [], memory: new FlowMemory(), settled: true })
        const flowIds = toFlowNodes(vt, flow, 'flow', 'LR', newFlowCache()).map((n) => n.id)
        expect(new Set(flowIds).size).toBe(flowIds.length)
      },
    ), { numRuns: 120 })
  })
})
