/**
 * A small synthetic estate for the board's pure tests: nodes and containment edges as the canvas
 * store holds them, and the ontology's `canContain`.
 */
import { containmentIndexOf, nodeIndexOf } from '@/lib/storeIndex'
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

export interface Estate { nodes: LineageNode[]; edges: LineageEdge[] }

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
