/**
 * The board as React Flow nodes and edges. Pure, and identity-keeping: a node whose item and box
 * are unchanged is the SAME object as last time, so React Flow re-renders only what changed — an
 * expand touches the opened frame and what it moved, never the whole board.
 *
 * Stacking (`zIndexMode="manual"`; edges and nodes share one stacking context): open frames by
 * depth, then structure lines, lineage lines and their labels, then cards — lines run over frame
 * backgrounds and under cards.
 */
import type { Edge, Node } from '@xyflow/react'
import type { BoardLayout, Box } from './layout/board'
import type { Arrangement, FlowDirection, VisibleEntity, VisibleItem, VisibleTree } from './model/types'

export const Z = { structure: 15, line: 20, label: 22, lineEmphasis: 25, card: 30 } as const

export interface EntityNodeData extends Record<string, unknown> {
  kind: 'entity'
  entity: VisibleEntity
  arrangement: Arrangement
  direction: FlowDirection
}
export interface MoreNodeData extends Record<string, unknown> {
  kind: 'more'
  ownerId: string | null
  hidden: number | null
  depth: number
}
export interface SkeletonNodeData extends Record<string, unknown> {
  kind: 'skeleton'
  index: number
}
export type BoardNodeData = EntityNodeData | MoreNodeData | SkeletonNodeData
export type BoardNode = Node<BoardNodeData>

export const NODE_TYPE = { entity: 'gxEntity', more: 'gxMore', skeleton: 'gxSkeleton' } as const

/** A board node draws from its id and data alone — never from where React Flow says it is — so a
 *  box gliding to its new place re-renders nothing inside it. */
export const sameBoardNode = (a: { id: string; data: BoardNodeData }, b: { id: string; data: BoardNodeData }) =>
  a.id === b.id && a.data === b.data
export const EDGE_TYPE = { structure: 'gxStructure' } as const

interface Cached<T> { key: string; value: T }
export interface FlowCache {
  /** A node, and what its data was made from: a box that only moved keeps its data object, so
   *  the card inside it does not re-render (`sameBoardNode`). */
  nodes: Map<string, Cached<BoardNode> & { dataKey: string }>
  edges: Map<string, Cached<Edge>>
}
export const newFlowCache = (): FlowCache => ({ nodes: new Map(), edges: new Map() })

const boxKey = (b: Box) => `${b.x},${b.y},${b.w},${b.h}`

function itemKey(item: VisibleItem): string {
  switch (item.kind) {
    case 'entity':
      return [
        'e', item.display, item.expanded, item.isContainer, item.childCount, item.loadedChildren,
        item.rows.join(','), item.hiddenChildren, item.loading, item.failed, item.empty, item.depth,
      ].join('|')
    case 'more': return `m|${item.hidden}|${item.depth}|${item.ownerId}`
    case 'skeleton': return `s|${item.index}`
    default: return 'r'
  }
}

export function toFlowNodes(
  tree: VisibleTree,
  layout: BoardLayout,
  arrangement: Arrangement,
  direction: FlowDirection,
  cache: FlowCache,
): BoardNode[] {
  const nested = arrangement === 'nested'
  const out: BoardNode[] = []
  const seen = new Set<string>()

  const visit = (id: string) => {
    const item = tree.items.get(id)
    const box = (nested ? layout.boxes : layout.absolute).get(id)
    if (!item || !box || item.kind === 'row') return
    const parentId = nested && item.parentId ? item.parentId : undefined
    const isFrame = nested && item.kind === 'entity' && item.display === 'frame'
    const dataKey = `${itemKey(item)}|${arrangement}|${direction}`
    const key = `${dataKey}|${boxKey(box)}|${parentId ?? ''}`
    let entry = cache.nodes.get(id)
    if (!entry || entry.key !== key) {
      const data: BoardNodeData = entry && entry.dataKey === dataKey ? entry.value.data
        : item.kind === 'entity'
          ? { kind: 'entity', entity: item, arrangement, direction }
          : item.kind === 'more'
            ? { kind: 'more', ownerId: item.ownerId, hidden: item.hidden, depth: item.depth }
            : { kind: 'skeleton', index: item.index }
      const node: BoardNode = {
        id,
        type: item.kind === 'entity' ? NODE_TYPE.entity : item.kind === 'more' ? NODE_TYPE.more : NODE_TYPE.skeleton,
        position: { x: box.x, y: box.y },
        width: box.w,
        height: box.h,
        ...(parentId ? { parentId } : {}),
        zIndex: isFrame ? item.depth : Z.card,
        draggable: false,
        connectable: false,
        selectable: item.kind === 'entity',
        data,
      }
      entry = { key, dataKey, value: node }
      cache.nodes.set(id, entry)
    }
    out.push(entry.value)
    seen.add(id)
    for (const kid of tree.children.get(id) ?? []) visit(kid)
  }
  for (const id of tree.roots) visit(id)
  for (const id of cache.nodes.keys()) if (!seen.has(id)) cache.nodes.delete(id)
  return out
}

/** The tree arrangement's structure lines: each open card to what it holds. */
export function toStructureEdges(tree: VisibleTree, arrangement: Arrangement, cache: FlowCache): Edge[] {
  if (arrangement !== 'tree') { cache.edges.clear(); return [] }
  const out: Edge[] = []
  const seen = new Set<string>()
  for (const [parent, kids] of tree.children) {
    for (const kid of kids) {
      const id = `s:${parent}>${kid}`
      let entry = cache.edges.get(id)
      if (!entry) {
        entry = {
          key: id,
          value: {
            id, source: parent, target: kid, sourceHandle: 'struct-out', targetHandle: 'struct-in',
            type: EDGE_TYPE.structure, zIndex: Z.structure, selectable: false, focusable: false,
          },
        }
        cache.edges.set(id, entry)
      }
      out.push(entry.value)
      seen.add(id)
    }
  }
  for (const id of cache.edges.keys()) if (!seen.has(id)) cache.edges.delete(id)
  return out
}
