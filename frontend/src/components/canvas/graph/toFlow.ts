/**
 * The board as React Flow nodes. Pure, and identity-keeping: a node whose item and box
 * are unchanged is the SAME object as last time, so React Flow re-renders only what changed — an
 * expand touches the opened frame and what it moved, never the whole board.
 *
 * Stacking (`zIndexMode="manual"`; the board's line layers and its nodes share one stacking
 * context): open frames by depth, then the tree's structure lines, lineage lines and their labels,
 * then cards, then the overview — lines run over frame backgrounds and under cards. React Flow
 * stacks a node at least one above what holds it, so a frame stacks at its depth: every other layer
 * sits above the deepest frame the board opens (R7.2 opens none `DEPTH_MAX` levels below the focus).
 */
import type { Node } from '@xyflow/react'
import type { BoardLayout, Box } from './layout/board'
import type { BoardTokens } from './layout/tokens'
import type { BoundaryStub } from './model/lines'
import type { Arrangement, FlowDirection, VisibleEntity, VisibleItem, VisibleTree } from './model/types'
import { descIdOf, nameIdOf } from './a11y/ids'

export const Z = { structure: 115, line: 120, label: 122, lineEmphasis: 125, card: 130, map: 140 } as const

export interface EntityNodeData extends Record<string, unknown> {
  kind: 'entity'
  entity: VisibleEntity
  arrangement: Arrangement
  direction: FlowDirection
  /** Flow: the open containers it is drawn out of, outermost first (its path chip). */
  path?: readonly string[]
}
export interface MoreNodeData extends Record<string, unknown> {
  kind: 'more'
  ownerId: string | null
  hidden: number | null
  depth: number
  /** Its container shows all a window may: how many it shows (the tile offers Focus inside). */
  shown?: number
  /** Of `hidden`, how many a filter left out (`VisibleMore.left`). */
  left?: number
  /** The board had no room for them (`VisibleMore.full`). */
  full?: boolean
}
export interface SkeletonNodeData extends Record<string, unknown> {
  kind: 'skeleton'
  index: number
}
/** A child another container draws (`VisibleAlias`): a card saying where it is. */
export interface AliasNodeData extends Record<string, unknown> {
  kind: 'alias'
  of: string
  owner: string | null
  /** A loop tile (`VisibleAlias.loop`). */
  loop?: true
}
/** A chip at the board's edge: lineage with an entity outside the scope. */
export interface StubNodeData extends Record<string, unknown> {
  kind: 'stub'
  side: 'in' | 'out'
  entity: string
  weight: number
  /** The fold chip: how many chips past what a side holds it stands for. */
  folded?: number
}
/** Tree: the closed children a row folds away (`TreeDeck`). */
export interface DeckNodeData extends Record<string, unknown> {
  kind: 'deck'
  /** The card the row hangs below (null: the top of the board). */
  parentId: string | null
  folded: readonly string[]
  hidden: number | null
  capped: boolean
  shown?: number
  /** Children a filter left out, beside `hidden` (`TreeDeck.left`). */
  left?: number
  /** The board had no room for what it stands for (`TreeDeck.full`). */
  full?: boolean
}
export type BoardNodeData = EntityNodeData | MoreNodeData | SkeletonNodeData | AliasNodeData | StubNodeData | DeckNodeData
export type BoardNode = Node<BoardNodeData>

export const NODE_TYPE = { entity: 'gxEntity', more: 'gxMore', skeleton: 'gxSkeleton', alias: 'gxAlias', stub: 'gxStub', deck: 'gxDeck' } as const

/** A board node draws from its id and data alone — never from where React Flow says it is — so a
 *  box gliding to its new place re-renders nothing inside it. */
export const sameBoardNode = (a: { id: string; data: BoardNodeData }, b: { id: string; data: BoardNodeData }) =>
  a.id === b.id && a.data === b.data

interface Cached<T> { key: string; value: T }
export interface FlowCache {
  /** A node, and what its data was made from: a box that only moved keeps its data object, so
   *  the card inside it does not re-render (`sameBoardNode`). */
  nodes: Map<string, Cached<BoardNode> & { dataKey: string }>
}
export const newFlowCache = (): FlowCache => ({ nodes: new Map() })

const boxKey = (b: Box) => `${b.x},${b.y},${b.w},${b.h}`

function itemKey(item: VisibleItem): string {
  switch (item.kind) {
    case 'entity':
      return [
        'e', item.display, item.expanded, item.isContainer, item.deep, item.childCount, item.loadedChildren,
        item.rows.join(','), item.hiddenChildren, item.loading, item.failed, item.empty, item.depth,
        item.passThrough, item.chain.join(','), item.level, item.capped, item.filteredOut ?? 0, item.narrowed ?? '',
        item.cutTo ?? '', item.tooDeep ? 1 : 0,
      ].join('|')
    case 'more': return `m|${item.hidden}|${item.depth}|${item.ownerId}|${item.shown ?? ''}|${item.left ?? 0}|${item.full ? 1 : 0}`
    case 'skeleton': return `s|${item.index}`
    case 'alias': return `a|${item.of}|${item.owner ?? ''}|${item.depth}|${item.loop ? 1 : 0}`
    default: return 'r'
  }
}

/** What a node says to a screen reader: an entity is named and described by its own render
 *  (`CardA11y`), a tile by its button; a skeleton, and a pass-through that draws nothing, are hidden
 *  and no tab stop. Made only of what the node's key holds, so it never goes stale. A card or tile
 *  takes focus (from a key, or a click) but is out of the tab order: the board's one tab stop is
 *  written on its element (a11y/BoardTabStop.tsx), which this −1 never undoes, being the same
 *  every render. */
function a11yOf(item: VisibleItem, id: string, isFrame: boolean): Pick<BoardNode, 'ariaRole' | 'focusable' | 'domAttributes'> {
  if (item.kind === 'skeleton' || (isFrame && item.kind === 'entity' && item.passThrough)) {
    return { focusable: false, domAttributes: { 'aria-hidden': true } }
  }
  if (item.kind === 'entity') {
    return {
      ariaRole: 'group',
      domAttributes: {
        'aria-roledescription': item.isContainer ? 'container' : 'card',
        'aria-labelledby': nameIdOf(id),
        'aria-describedby': descIdOf(id),
        tabIndex: -1,
        // The card's element is its menu's trigger: a menu opened on it (Shift+F10, a right-click)
        // takes the keyboard in, and gives it back when it closes (CanvasContextMenu).
        'data-canvas-menu-trigger': '',
      } as BoardNode['domAttributes'],
    }
  }
  return { ariaRole: 'group', domAttributes: TILE_A11Y(id) }
}
/** A tile: named by its button; React Flow's "node" and its key hints say nothing true of it. */
const TILE_A11Y = (id: string) => ({ 'aria-roledescription': undefined, 'aria-describedby': undefined, 'aria-labelledby': nameIdOf(id), tabIndex: -1 })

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

  const pathOf = (id: string): string[] | undefined => {
    const path: string[] = []
    for (let p = tree.items.get(id)?.parentId ?? null; p != null; p = tree.items.get(p)?.parentId ?? null) path.unshift(p)
    return path.length > 0 ? path : undefined
  }
  const visit = (id: string) => {
    const item = tree.items.get(id)
    if (!item || item.kind === 'row') return
    const box = (nested ? layout.boxes : layout.absolute).get(id)
    // Flow draws no container: what an open one draws stands in its place.
    if (!box) { for (const kid of tree.children.get(id) ?? []) visit(kid); return }
    const parentId = nested && item.parentId ? item.parentId : undefined
    const isFrame = nested && item.kind === 'entity' && item.display === 'frame'
    const path = arrangement === 'flow' && item.kind === 'entity' ? pathOf(id) : undefined
    const dataKey = `${itemKey(item)}|${arrangement}|${direction}|${path?.join(',') ?? ''}`
    const key = `${dataKey}|${boxKey(box)}|${parentId ?? ''}`
    let entry = cache.nodes.get(id)
    if (!entry || entry.key !== key) {
      const data: BoardNodeData = entry && entry.dataKey === dataKey ? entry.value.data
        : item.kind === 'entity'
          ? { kind: 'entity', entity: item, arrangement, direction, ...(path ? { path } : {}) }
          : item.kind === 'more'
            ? { kind: 'more', ownerId: item.ownerId, hidden: item.hidden, depth: item.depth, ...(item.capped ? { shown: item.shown } : {}), ...(item.left ? { left: item.left } : {}), ...(item.full ? { full: true } : {}) }
            : item.kind === 'alias'
              ? { kind: 'alias', of: item.of, owner: item.owner, ...(item.loop ? { loop: true as const } : {}) }
              : { kind: 'skeleton', index: item.index }
      const node: BoardNode = {
        id,
        type: NODE_TYPE[item.kind],
        position: { x: box.x, y: box.y },
        width: box.w,
        height: box.h,
        // Its size is the layout's, never measured: told, React Flow keeps what it knew of the node
        // when the node changes (else a changed node is drawn off screen until measured again, and
        // a glide re-creates every moving one each frame).
        measured: { width: box.w, height: box.h },
        ...(parentId ? { parentId } : {}),
        zIndex: isFrame ? item.depth : Z.card,
        // A card rises above its neighbours while pointed at, so its hover tools (on its top edge)
        // are never under the card above (board.css). Never a frame: it would cover what it holds.
        ...(item.kind === 'entity' && !isFrame ? { className: 'gx-n-card' } : {}),
        // Moved by hand in Nested: a card anywhere, a frame by its header — its body is the board
        // around what it holds, and pans.
        draggable: nested && item.kind === 'entity',
        ...(isFrame ? { dragHandle: '.gx-frame__header' } : {}),
        connectable: false,
        selectable: item.kind === 'entity',
        ...a11yOf(item, id, isFrame),
        data,
      }
      entry = { key, dataKey, value: node }
      cache.nodes.set(id, entry)
    }
    out.push(entry.value)
    seen.add(id)
    if (arrangement === 'flow') return
    for (const kid of tree.children.get(id) ?? []) visit(kid)
  }
  for (const id of tree.roots) visit(id)
  // Tree: each row's deck.
  for (const deck of layout.decks?.values() ?? []) {
    const box = layout.absolute.get(deck.id)
    if (!box) continue
    const dataKey = `k|${deck.parent ?? ''}|${deck.folded.join(',')}|${deck.hidden}|${deck.capped}|${deck.shown ?? ''}|${deck.left ?? 0}|${deck.full ? 1 : 0}`
    const key = `${dataKey}|${boxKey(box)}`
    let entry = cache.nodes.get(deck.id)
    if (!entry || entry.key !== key) {
      const data: BoardNodeData = entry && entry.dataKey === dataKey ? entry.value.data
        : { kind: 'deck', parentId: deck.parent, folded: deck.folded, hidden: deck.hidden, capped: deck.capped, ...(deck.shown != null ? { shown: deck.shown } : {}), ...(deck.left ? { left: deck.left } : {}), ...(deck.full ? { full: true } : {}) }
      entry = {
        key,
        dataKey,
        value: {
          id: deck.id, type: NODE_TYPE.deck, position: { x: box.x, y: box.y }, width: box.w, height: box.h, measured: { width: box.w, height: box.h },
          zIndex: Z.card, className: 'gx-n-card', draggable: false, connectable: false, selectable: false,
          ariaRole: 'group', domAttributes: TILE_A11Y(deck.id), data,
        },
      }
      cache.nodes.set(deck.id, entry)
    }
    out.push(entry.value)
    seen.add(deck.id)
  }
  for (const id of cache.nodes.keys()) if (!seen.has(id)) cache.nodes.delete(id)
  return out
}

/** Chips at most, per side of the board: the heaviest. */
export const STUBS_PER_SIDE = 24
const STUB_GAP = 12

/** The board's edge chips (`boundaryStubs`), in a column on each side of it: flows in on the
 *  left, flows out on the right, heaviest first, centred on the board. */
export function toStubNodes(stubs: readonly BoundaryStub[], layout: BoardLayout, t: BoardTokens): BoardNode[] {
  const w = t.cardW - 24
  const h = t.moreH
  const out: BoardNode[] = []
  for (const side of ['in', 'out'] as const) {
    const list = stubs.filter((s) => s.side === side).slice(0, STUBS_PER_SIDE)
    const total = list.length * h + Math.max(0, list.length - 1) * STUB_GAP
    const x = side === 'in' ? -(w + t.gapFlow) : layout.width + t.gapFlow
    let y = Math.max(0, (layout.height - total) / 2)
    for (const s of list) {
      out.push({
        id: s.id, type: NODE_TYPE.stub, position: { x, y }, width: w, height: h, measured: { width: w, height: h },
        zIndex: Z.card, draggable: false, connectable: false, selectable: false,
        // A fold chip has no button: its words are its data's.
        ariaRole: 'group',
        ...(s.folded
          ? { ariaLabel: `${s.folded} more beside the board, ${s.weight} ${s.weight === 1 ? 'flow' : 'flows'} ${side}`, domAttributes: { 'aria-roledescription': undefined, 'aria-describedby': undefined, tabIndex: -1 } }
          : { domAttributes: TILE_A11Y(s.id) }),
        data: { kind: 'stub', side, entity: s.entity, weight: s.weight, ...(s.folded ? { folded: s.folded } : {}) },
      })
      y += h + STUB_GAP
    }
  }
  return out
}
