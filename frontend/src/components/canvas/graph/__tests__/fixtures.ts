/**
 * A small synthetic estate for the board's pure tests: nodes and containment edges as the canvas
 * store holds them, and the ontology's `canContain` — and whether a version of it is let go.
 */
import { setFlagsFromString } from 'node:v8'
import { runInNewContext } from 'node:vm'
import { containmentIndexOf, edgesDerived, nodeIndexOf, nodesDerived } from '@/lib/storeIndex'
import type { LineageEdge, LineageNode } from '@/store/canvas'
import { buildVisibleTree, type VisibleModelInput } from '../model/visibleModel'

export const CAN_CONTAIN: Record<string, string[]> = {
  domain: ['system'],
  system: ['application'],
  application: ['container'],
  container: ['container', 'table'],
  table: ['column'],
  column: [],
}

export function node(id: string, type: string, label = id, childCount: number | null = null): LineageNode {
  return { id, type: 'gx', position: { x: 0, y: 0 }, data: { label, urn: id, type, childCount: childCount ?? undefined } } as LineageNode
}

export function contains(parent: string, child: string): LineageEdge {
  return { id: `c:${parent}>${child}`, source: parent, target: child, data: { edgeType: 'CONTAINS' } } as LineageEdge
}

/** A second containment edge between the same two entities, under another spelling of the type: the
 *  same child, held twice. */
export function containsAgain(parent: string, child: string): LineageEdge {
  return { id: `c2:${parent}>${child}`, source: parent, target: child, data: { edgeType: 'contains' } } as LineageEdge
}

export interface Estate { nodes: LineageNode[]; edges: LineageEdge[] }

/** `c0 ⊃ c1 ⊃ … ⊃ c{n-1}`: containers each holding the next, every count known. */
export function chain(n: number, prefix = 'c'): Estate {
  const nodes: LineageNode[] = []
  const edges: LineageEdge[] = []
  for (let i = 0; i < n; i++) {
    nodes.push(node(`${prefix}${i}`, 'container', `${prefix}${i}`, i < n - 1 ? 1 : 0))
    if (i > 0) edges.push(contains(`${prefix}${i - 1}`, `${prefix}${i}`))
  }
  return { nodes, edges }
}

/** domain d{i} → system s → application a → table t → column c, `fan` children each, every count
 *  known. */
export function estate(domains: number, fan: number): Estate {
  const nodes: LineageNode[] = []
  const edges: LineageEdge[] = []
  const levels = ['domain', 'system', 'application', 'table', 'column']
  const grow = (id: string, level: number) => {
    const isLeaf = level === levels.length - 1
    nodes.push(node(id, levels[level], id, isLeaf ? 0 : fan))
    if (isLeaf) return
    for (let i = 0; i < fan; i++) {
      const kid = `${id}.${levels[level + 1][0]}${i}`
      edges.push(contains(id, kid))
      grow(kid, level + 1)
    }
  }
  for (let d = 0; d < domains; d++) grow(`d${d}`, 0)
  return { nodes, edges }
}

/** A page landing as the store lands one: appended, some nodes filled in where they stand, and
 *  told to the indexes. */
export function landed(est: Estate, nodes: LineageNode[], edges: LineageEdge[], fill = new Map<number, LineageNode>()): Estate {
  const next = { nodes: est.nodes.concat(nodes), edges: est.edges.concat(edges) }
  for (const [i, n] of fill) next.nodes[i] = n
  nodesDerived(next.nodes, est.nodes, fill.keys())
  edgesDerived(next.edges, est.edges)
  return next
}

export function input(est: Estate, over: Partial<VisibleModelInput> = {}): VisibleModelInput {
  return {
    nodes: est.nodes,
    nodeIndex: nodeIndexOf(est.nodes),
    containment: containmentIndexOf(est.edges, ['CONTAINS']),
    expanded: new Set(),
    windows: {},
    loading: new Set(),
    failed: new Set(),
    pagerHasMore: () => false,
    scopeRootId: null,
    canContain: (t) => CAN_CONTAIN[t] ?? [],
    frameWindow: 12,
    rowsWindow: 12,
    ...over,
  }
}

export const tree = (est: Estate, over: Partial<VisibleModelInput> = {}) => buildVisibleTree(input(est, over))

/** Whether nothing holds what `ref` points at any more, once collected in full (the tests run in
 *  Node, which collects on demand when asked to expose it). */
export async function released(ref: WeakRef<object>): Promise<boolean> {
  setFlagsFromString('--expose-gc')
  const gc = runInNewContext('gc') as () => void
  // A WeakRef keeps its target until the task that made or read it ends: collect after each.
  for (let i = 0; i < 4 && ref.deref() !== undefined; i++) {
    await new Promise((done) => setTimeout(done, 0))
    gc()
  }
  return ref.deref() === undefined
}
