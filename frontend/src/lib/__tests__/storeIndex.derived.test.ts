/**
 * Indexes grown from one version of a store array to the next answer exactly as indexes built
 * whole — for every version, the old ones too, however the versions were made and in whatever
 * order they are asked — and an index handed out never changes. What a landing touched, asked
 * from a mark of where the arrays stood, is everything a node's test could read differently.
 */
import fc from 'fast-check'
import { describe, expect, it } from 'vitest'
import type { LineageEdge, LineageNode } from '@/store/canvas'
import { isContainmentEdgeType, normalizeEdgeType } from '@/store/schema'
import {
  childrenOf, containmentIndexOf, edgeIndexOf, edgesDerived, heldEdgeIdsOf, heldNodeIdsOf, nodeIndexOf, nodesDerived, PassingNodes,
} from '../storeIndex'

const node = (id: string, urn?: string, label?: string, more: Record<string, unknown> = {}) =>
  ({ id, type: 'generic', position: { x: 0, y: 0 }, data: { urn, label, ...more } }) as unknown as LineageNode
const edge = (id: string, source: string, target: string, edgeType: string) =>
  ({ id, source, target, data: { edgeType } }) as LineageEdge
/** A node filled in where it stands: its name (0), whether a reveal alone brought it (1), or whether
 *  it is a ghost (2). */
const filled = (n: LineageNode, how = 0) => ({
  ...n,
  data: how === 1 ? { ...n.data, viaReveal: !n.data?.viaReveal }
    : how === 2 ? { ...n.data, type: n.data?.type === 'ghost' ? undefined : 'ghost' }
      : { ...n.data, label: `${n.id} (filled in)` },
}) as LineageNode

/** The indexes as they were always built: the reference. */
function wholeNodes(nodes: readonly LineageNode[]) {
  const built = new Map<string, LineageNode>()
  for (const n of nodes) {
    built.set(n.id, n)
    const urn = n.data?.urn as string | undefined
    if (urn && urn !== n.id && !built.has(urn)) built.set(urn, n)
  }
  return built
}
/** Each parent holds a child once, by its first edge to it; an entity that holds itself is its own
 *  child, but that edge never places it. */
function wholeTree(edges: readonly LineageEdge[], containmentTypes: readonly string[]) {
  const parentEdgeOf = new Map<string, LineageEdge>()
  const kids = new Map<string, string[]>()
  const pairs = new Set<string>()
  for (const e of edges) {
    if (!e.source || !e.target || !isContainmentEdgeType(normalizeEdgeType(e), [...containmentTypes])) continue
    const pair = `${e.source}\u0000${e.target}`
    if (pairs.has(pair)) continue
    pairs.add(pair)
    if (e.source !== e.target && !parentEdgeOf.has(e.target)) parentEdgeOf.set(e.target, e)
    const held = kids.get(e.source)
    if (held) held.push(e.target)
    else kids.set(e.source, [e.target])
  }
  return { parentEdgeOf, childrenOf: kids }
}

const TYPES = [['CONTAINS'], ['contains', 'BELONGS_TO']]
const EDGE_TYPES = ['CONTAINS', 'contains', 'BELONGS_TO', 'FLOWS_TO']

interface Version { nodes: LineageNode[]; edges: LineageEdge[] }

/** Every answer a version's indexes give, to compare with the reference and with themselves later. */
function answers(v: Version, keys: readonly string[]) {
  const nodes = nodeIndexOf(v.nodes)
  const held = heldNodeIdsOf(v.nodes)
  const edges = edgeIndexOf(v.edges)
  const heldEdges = heldEdgeIdsOf(v.edges)
  const trees = TYPES.map((types) => containmentIndexOf(v.edges, types))
  return {
    nodes: keys.map((k) => [nodes.get(k), nodes.has(k)]),
    nodeList: [...nodes],
    nodeCount: nodes.size,
    held: keys.map((k) => held.has(k)),
    heldList: [...held],
    heldCount: held.size,
    edges: keys.map((k) => [edges.get(k), edges.has(k)]),
    edgeCount: edges.size,
    heldEdges: keys.map((k) => heldEdges.has(k)),
    heldEdgeCount: heldEdges.size,
    trees: trees.map((t) => ({
      parents: keys.map((k) => [t.parentEdgeOf.get(k), t.parentEdgeOf.has(k)]),
      parentCount: t.parentEdgeOf.size,
      parentList: [...t.parentEdgeOf.keys()],
      children: keys.map((k) => [t.childrenOf.get(k), t.childrenOf.has(k), childrenOf(t, k)]),
      childList: [...t.childrenOf],
    })),
  }
}

/** What the reference answers. */
function expected(v: Version, keys: readonly string[]) {
  const nodes = wholeNodes(v.nodes)
  const held = new Set(v.nodes.map((n) => n.id))
  const edges = new Map(v.edges.map((e) => [e.id, e]))
  const heldEdges = new Set(v.edges.map((e) => e.id))
  const trees = TYPES.map((types) => wholeTree(v.edges, types))
  return {
    nodes: keys.map((k) => [nodes.get(k), nodes.has(k)]),
    nodeList: [...nodes],
    nodeCount: nodes.size,
    held: keys.map((k) => held.has(k)),
    heldList: [...held],
    heldCount: held.size,
    edges: keys.map((k) => [edges.get(k), edges.has(k)]),
    edgeCount: edges.size,
    heldEdges: keys.map((k) => heldEdges.has(k)),
    heldEdgeCount: heldEdges.size,
    trees: trees.map((t) => ({
      parents: keys.map((k) => [t.parentEdgeOf.get(k), t.parentEdgeOf.has(k)]),
      parentCount: t.parentEdgeOf.size,
      parentList: [...t.parentEdgeOf.keys()],
      children: keys.map((k) => [t.childrenOf.get(k), t.childrenOf.has(k), t.childrenOf.get(k) ?? []]),
      childList: [...t.childrenOf],
    })),
  }
}

/** How a version is made from the last (or an older one), as the store makes them. */
const step = fc.oneof(
  // A landing: new nodes (urns: none, their own id, a shared alias, another node's id, an id still
  // to come, another node's urn; some a reveal alone brought, some ghosts), new edges (to and from
  // nodes, aliases and ids still to come), some nodes filled in where they stand.
  { weight: 6, arbitrary: fc.record({
    kind: fc.constant('land' as const),
    nodes: fc.array(fc.tuple(fc.nat(5), fc.nat(40), fc.nat(3)), { maxLength: 8 }),
    edges: fc.array(fc.tuple(fc.nat(60), fc.nat(60), fc.nat(EDGE_TYPES.length - 1)), { maxLength: 10 }),
    fill: fc.array(fc.tuple(fc.nat(60), fc.nat(2)), { maxLength: 3 }),
    ask: fc.nat(3),
  }) },
  // A node filled in whose urn changed; an id added twice; nodes and edges removed; edges removed
  // alone; a version made from an older one.
  { weight: 1, arbitrary: fc.record({ kind: fc.constant('urn' as const), at: fc.nat(60) }) },
  { weight: 1, arbitrary: fc.record({ kind: fc.constant('again' as const), at: fc.nat(60) }) },
  { weight: 1, arbitrary: fc.record({ kind: fc.constant('drop' as const), at: fc.nat(60) }) },
  { weight: 1, arbitrary: fc.record({ kind: fc.constant('unlink' as const), at: fc.nat(60) }) },
  { weight: 1, arbitrary: fc.record({ kind: fc.constant('fork' as const), back: fc.nat(4), at: fc.nat(60) }) },
)

type Step = typeof step extends fc.Arbitrary<infer T> ? T : never

function play(steps: readonly Step[]) {
  let fresh = 0
  const versions: Version[] = [{ nodes: [], edges: [] }]
  const keys = new Set<string>(['x', 'u0', 'u1', 'u2'])
  const asked: Array<{ at: number; keys: string[]; seen: ReturnType<typeof answers> }> = []
  const pick = <T,>(list: readonly T[], n: number) => list[n % list.length]
  const newNode = (urnKind: number, n: number, flag: number, have: readonly LineageNode[]) => {
    const id = `n${fresh++}`
    const urn = urnKind === 0 ? undefined
      : urnKind === 1 ? id
        : urnKind === 2 ? `u${n % 3}`
          : urnKind === 3 && have.length > 0 ? pick(have, n).id
            : urnKind === 4 ? `n${fresh + (n % 4)}`
              : have.length > 0 ? (pick(have, n).data?.urn as string | undefined) : undefined
    keys.add(id)
    if (urn) keys.add(urn)
    return node(id, urn, undefined, flag === 1 ? { viaReveal: true } : flag === 2 ? { type: 'ghost' } : {})
  }
  const ends = (have: readonly LineageNode[]) => ['', 'x', 'u0', 'u1', 'u2', `n${fresh}`, `n${fresh + 2}`, ...have.map((n) => n.id)]
  const land = (base: Version, s: { nodes: Array<[number, number, number]>; edges: Array<[number, number, number]>; fill: Array<[number, number]> }) => {
    const fills = new Map<number, LineageNode>()
    if (base.nodes.length > 0) for (const [f, how] of s.fill) fills.set(f % base.nodes.length, filled(base.nodes[f % base.nodes.length], how))
    const added: LineageNode[] = []
    for (const [kind, n, flag] of s.nodes) added.push(newNode(kind, n, flag, [...base.nodes, ...added]))
    let nodes = base.nodes
    if (fills.size > 0 || added.length > 0) {
      nodes = base.nodes.concat(added)
      for (const [i, n] of fills) nodes[i] = n
      nodesDerived(nodes, base.nodes, fills.keys())
    }
    const all = ends(nodes)
    const newEdges = s.edges.map(([a, b, t]) => {
      const id = `e${fresh++}`
      keys.add(id)
      return edge(id, pick(all, a), pick(all, b), EDGE_TYPES[t])
    })
    let edges = base.edges
    if (newEdges.length > 0) {
      edges = base.edges.concat(newEdges)
      edgesDerived(edges, base.edges)
    }
    return { nodes, edges }
  }
  for (const s of steps) {
    const last = versions[versions.length - 1]
    let next: Version
    if (s.kind === 'land') next = land(last, s)
    else if (s.kind === 'urn') {
      if (last.nodes.length === 0) continue
      const i = s.at % last.nodes.length
      const nodes = last.nodes.slice()
      nodes[i] = node(last.nodes[i].id, `w${fresh++}`)
      keys.add(nodes[i].data.urn)
      nodesDerived(nodes, last.nodes, [i])
      next = { nodes, edges: last.edges }
    } else if (s.kind === 'again') {
      if (last.nodes.length === 0) continue
      const nodes = last.nodes.concat([node(pick(last.nodes, s.at).id, undefined, 'again')])
      nodesDerived(nodes, last.nodes)
      next = { nodes, edges: last.edges.concat([edge(`e${fresh++}`, pick(last.nodes, s.at).id, 'x', 'CONTAINS')]) }
      edgesDerived(next.edges, last.edges)
    } else if (s.kind === 'drop') {
      next = { nodes: last.nodes.filter((_, i) => i % 7 !== s.at % 7), edges: last.edges.filter((_, i) => i % 5 !== s.at % 5) }
    } else if (s.kind === 'unlink') {
      next = { nodes: last.nodes, edges: last.edges.filter((_, i) => i % 3 !== s.at % 3) }
    } else {
      const base = versions[Math.max(0, versions.length - 1 - s.back)]
      next = land(base, { nodes: [[s.at % 6, s.at, s.at % 4]], edges: [[s.at, s.at + 1, s.at % EDGE_TYPES.length]], fill: [[s.at, s.at % 3]] })
    }
    versions.push(next)
    // Asked as it is made, or not: what is asked first is what later versions grow from.
    if (s.kind !== 'land' || s.ask === 0) continue
    if (s.ask === 1) nodeIndexOf(next.nodes)
    else if (s.ask === 2) containmentIndexOf(next.edges, TYPES[0])
    else asked.push({ at: versions.length - 1, keys: [...keys], seen: answers(next, [...keys]) })
  }
  return { versions, keys: [...keys], asked }
}

describe('indexes grown from version to version', () => {
  it('answer as indexes built whole, for every version, however made and asked', () => {
    fc.assert(fc.property(fc.array(step, { minLength: 1, maxLength: 14 }), fc.boolean(), (steps, newestFirst) => {
      const { versions, keys, asked } = play(steps)
      // What was handed out never changed, whatever came after.
      for (const { at, keys: then, seen } of asked) expect(answers(versions[at], then)).toEqual(seen)
      const order = versions.map((_, i) => i)
      if (newestFirst) order.reverse()
      for (const i of order) expect(answers(versions[i], keys)).toEqual(expected(versions[i], keys))
    }), { numRuns: 300 })
  })
})

const fullBuilds = () =>
  (window as unknown as { __gxProbe: { read(): { counts: Record<string, number> } } }).__gxProbe.read().counts['index.full'] ?? 0

/** A store-made landing: `added` nodes after the last, and edges. */
function landed(v: Version, added: LineageNode[], edges: LineageEdge[], fill: Map<number, LineageNode> = new Map()): Version {
  const nodes = v.nodes.concat(added)
  for (const [i, n] of fill) nodes[i] = n
  nodesDerived(nodes, v.nodes, fill.keys())
  const allEdges = v.edges.concat(edges)
  edgesDerived(allEdges, v.edges)
  return { nodes, edges: allEdges }
}

const askAll = (v: Version) => {
  nodeIndexOf(v.nodes)
  heldNodeIdsOf(v.nodes).has('')
  edgeIndexOf(v.edges)
  heldEdgeIdsOf(v.edges).has('')
  return containmentIndexOf(v.edges, ['CONTAINS'])
}

function estate(size: number): Version {
  const nodes = Array.from({ length: size }, (_, i) => node(`n${i}`, i % 3 === 0 ? `urn:${i}` : undefined))
  const edges = Array.from({ length: size - 1 }, (_, i) => edge(`c${i}`, `n${Math.floor(i / 10)}`, `n${i + 1}`, 'CONTAINS'))
  return { nodes, edges }
}

describe('a landing', () => {
  it('grows the indexes by what it brings, building none of them whole', () => {
    let v = estate(1000)
    askAll(v)
    const before = fullBuilds()
    for (let k = 0; k < 5; k++) {
      const added = Array.from({ length: 10 }, (_, i) => node(`m${k}:${i}`))
      v = landed(v, added, added.map((n) => edge(`c:${n.id}`, 'n7', n.id, 'CONTAINS')), new Map([[k, filled(v.nodes[k])]]))
      askAll(v)
    }
    expect(fullBuilds()).toBe(before)
    expect(childrenOf(containmentIndexOf(v.edges, ['CONTAINS']), 'n7')).toHaveLength(10 + 50)
  })

  it('leaves what an older version answers as it was', () => {
    const v0 = estate(100)
    const c0 = askAll(v0)
    const kids0 = childrenOf(c0, 'n7')
    const v1 = landed(v0, [node('new')], [edge('c:new', 'n7', 'new', 'CONTAINS')])
    const c1 = askAll(v1)
    expect(heldNodeIdsOf(v0.nodes).has('new')).toBe(false)
    expect(heldEdgeIdsOf(v0.edges).has('c:new')).toBe(false)
    expect(nodeIndexOf(v0.nodes).get('new')).toBeUndefined()
    expect(c0.parentEdgeOf.get('new')).toBeUndefined()
    expect(childrenOf(c0, 'n7')).toBe(kids0)
    expect(kids0).not.toContain('new')
    expect(childrenOf(c1, 'n7')).toEqual([...kids0, 'new'])
    expect(c1.parentEdgeOf.get('new')?.id).toBe('c:new')
  })

  it('keeps the children array of a parent that gained none', () => {
    const v0 = estate(100)
    const kids0 = childrenOf(askAll(v0), 'n3')
    const v1 = landed(v0, [node('new')], [edge('c:new', 'n7', 'new', 'CONTAINS')])
    expect(childrenOf(askAll(v1), 'n3')).toBe(kids0)
  })

  it('reads a node filled in where it stands from the new version, and the old one from the old', () => {
    const v0 = estate(100)
    askAll(v0)
    const before = fullBuilds()
    const v1 = landed(v0, [], [], new Map([[3, filled(v0.nodes[3])]]))
    expect(nodeIndexOf(v1.nodes).get('n3')).toBe(v1.nodes[3])
    expect(nodeIndexOf(v1.nodes).get('urn:3')).toBe(v1.nodes[3])
    expect(nodeIndexOf(v0.nodes).get('n3')).toBe(v0.nodes[3])
    expect(fullBuilds()).toBe(before)
  })

  it('is indexed whole when a filled-in node changed its urn, or brought an id held already', () => {
    const v0 = estate(100)
    askAll(v0)
    const renamed = landed(v0, [], [], new Map([[3, node('n3', 'urn:other')]]))
    const before = fullBuilds()
    expect(nodeIndexOf(renamed.nodes).get('urn:other')).toBe(renamed.nodes[3])
    expect(nodeIndexOf(renamed.nodes).has('urn:3')).toBe(false)
    expect(nodeIndexOf(v0.nodes).get('urn:3')).toBe(v0.nodes[3])
    expect(fullBuilds()).toBe(before + 1)
    const twice = landed(v0, [node('n5', undefined, 'again')], [])
    expect(nodeIndexOf(twice.nodes).get('n5')).toBe(twice.nodes[100])
    expect(heldNodeIdsOf(twice.nodes).size).toBe(100)
    expect(nodeIndexOf(v0.nodes).get('n5')).toBe(v0.nodes[5])
    expect(fullBuilds()).toBe(before + 2)
  })
})

/** The board's test for the top of the board: no ghost, not brought by a reveal alone unless
 *  kept, and no loaded first parent. */
const atTop = (parentEdgeOf: ReadonlyMap<string, LineageEdge>, nodes: ReadonlyMap<string, LineageNode>, kept: ReadonlySet<string>) =>
  (n: LineageNode) => {
    if (n.data?.type === 'ghost' || (n.data?.viaReveal === true && !kept.has(n.id))) return false
    const parent = parentEdgeOf.get(n.id)
    return !parent || !nodes.has(parent.source)
  }

describe('what passes a test, followed from one landing to the next', () => {
  it('is what testing every node gives, for every version, however made and asked', () => {
    fc.assert(fc.property(fc.array(step, { minLength: 1, maxLength: 14 }), fc.array(fc.nat(9), { minLength: 1, maxLength: 16 }), (steps, asks) => {
      const { versions } = play(steps)
      const passing = new PassingNodes()
      let kept: ReadonlySet<string> = new Set()
      versions.forEach((latest, i) => {
        const ask = asks[i % asks.length]
        // Not asked (so the next ask spans several landings), an older version asked, what is kept
        // changed, the other containment types.
        if (ask === 0) return
        const v = ask === 1 ? versions[Math.max(0, i - 2)] : latest
        if (ask === 2) kept = new Set([...kept, ...v.nodes.slice(0, 3).map((n) => n.id)])
        const types = TYPES[ask === 3 ? 1 : 0]
        const containment = containmentIndexOf(v.edges, types)
        const got = passing.of(v.nodes, containment, atTop(containment.parentEdgeOf, nodeIndexOf(v.nodes), kept), kept)
        const want = new Set(v.nodes.filter(atTop(wholeTree(v.edges, types).parentEdgeOf, wholeNodes(v.nodes), kept)).map((n) => n.id))
        expect(new Set(got.ids)).toEqual(want)
        if (!got.since) return
        // Everything that came or went was tested again.
        for (const id of want) if (!got.since.before.has(id)) expect(got.since.touched.has(id)).toBe(true)
        for (const id of got.since.before) if (!want.has(id)) expect(got.since.touched.has(id)).toBe(true)
      })
    }), { numRuns: 400 })
  })

  it('tests again only what a landing touched, and keeps its set while nothing came or went', () => {
    let v = estate(1000)
    const passing = new PassingNodes()
    const kept = new Set<string>()
    let tested = 0
    const ask = () => {
      const containment = containmentIndexOf(v.edges, ['CONTAINS'])
      const test = atTop(containment.parentEdgeOf, nodeIndexOf(v.nodes), kept)
      return passing.of(v.nodes, containment, (n) => {
        tested++
        return test(n)
      }, kept)
    }
    const first = ask()
    expect(tested).toBe(1000)
    expect([...first.ids]).toEqual(['n0'])
    expect(first.since).toBeNull()

    tested = 0
    v = landed(v, [node('inside')], [edge('c:inside', 'n7', 'inside', 'CONTAINS')], new Map([[3, filled(v.nodes[3])]]))
    const second = ask()
    expect(tested).toBe(2)
    expect(second.ids).toBe(first.ids)
    expect([...second.since!.touched].sort()).toEqual(['inside', 'n3'])

    // A child whose parent is not loaded is at the top until the parent lands.
    tested = 0
    v = landed(v, [node('top'), node('orphan')], [edge('c:orphan', 'later', 'orphan', 'CONTAINS')])
    expect([...ask().ids].sort()).toEqual(['n0', 'orphan', 'top'])
    expect(tested).toBe(2)
    tested = 0
    v = landed(v, [node('later')], [])
    expect([...ask().ids].sort()).toEqual(['later', 'n0', 'top'])
    expect(tested).toBe(2)
  })

  it('tests every node again after any other write, or when what else it reads changed', () => {
    let v = estate(100)
    const passing = new PassingNodes()
    let tested = 0
    const ask = (also: unknown = null) => {
      const containment = containmentIndexOf(v.edges, ['CONTAINS'])
      return passing.of(v.nodes, containment, (n) => {
        tested++
        return !containment.parentEdgeOf.has(n.id)
      }, also)
    }
    ask()
    tested = 0
    v = { nodes: v.nodes.filter((n) => n.id !== 'n50'), edges: v.edges }
    expect(ask().since).toBeNull()
    expect(tested).toBe(99)
    tested = 0
    expect(ask('another').since).toBeNull()
    expect(tested).toBe(99)
  })
})
