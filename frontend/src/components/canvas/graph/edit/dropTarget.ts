/**
 * Where the grip's drop lands, and what it would do. The board reads what lies under the pointer
 * (`document.elementsFromPoint`, topmost first) into hits; these rules say which entity the one
 * being moved would go inside — or the top of the board, or nowhere.
 */
import { moveHint, type DropHintSpec } from '@/components/canvas/context-view/dropKind'
import type { MoveVerdict } from '@/components/canvas/context-view/useReparentNode'

/** One thing under the pointer. */
export type DropHit =
  /** A board node (React Flow's `data-id`): a card, a frame, a table's card, a tile, a chip. */
  | { kind: 'node'; id: string }
  /** A line, or a layer drawn over the board's empty space: the drop sees through it. */
  | { kind: 'through' }
  /** The board's empty space. */
  | { kind: 'pane' }
  /** Anything else: the board's own controls over it, a panel beside it. */
  | { kind: 'other' }

export type DropTarget = { kind: 'entity'; id: string } | { kind: 'top' }

export interface DropContext {
  /** The entity being moved. */
  dragged: string
  /** The container the board is focused inside: its empty space is inside it. None: the top. */
  scopeRoot: string | null
  /** What a board node stands for: an entity, itself; a "+N more", a skeleton or a deck, the
   *  container it belongs to (null: the top of the board); undefined, nothing a move can go
   *  inside (an edge chip, for what lies outside the scope). */
  standsFor: (nodeId: string) => string | null | undefined
}

/** The first thing under the pointer a move can go inside, seeing through lines and the card
 *  being moved. */
export function resolveDropTarget(hits: Iterable<DropHit>, ctx: DropContext): DropTarget | null {
  const empty = (): DropTarget => (ctx.scopeRoot ? { kind: 'entity', id: ctx.scopeRoot } : { kind: 'top' })
  for (const hit of hits) {
    if (hit.kind === 'through') continue
    if (hit.kind === 'other') return null
    if (hit.kind === 'pane') return empty()
    if (hit.id === ctx.dragged) continue
    const at = ctx.standsFor(hit.id)
    if (at === undefined) return null
    return at === null ? empty() : { kind: 'entity', id: at }
  }
  return null
}

export interface GripHintContext {
  /** Deleted in this draft (staged, or saved on it). */
  isDeleted: (id: string) => boolean
  /** What moving the dragged entity inside `parentId` would do (`useReparentNode`). */
  verdict: (parentId: string) => MoveVerdict
  /** What moving it to the top level would do. */
  topVerdict: () => MoveVerdict
  nameOf: (id: string) => string
}

/** What a drop on `target` would do, as the chip under the pointer says it; none when it would
 *  do nothing (where it already is). */
export function gripHint(target: DropTarget | null, ctx: GripHintContext): DropHintSpec | null {
  if (!target) return null
  if (target.kind === 'top') {
    const v = ctx.topVerdict()
    if (v.kind === 'data') return { kind: 'data', title: 'Move to the top level', detail: 'changes the data' }
    return v.kind === 'blocked' ? { kind: 'blocked', title: v.hint } : null
  }
  if (ctx.isDeleted(target.id)) return { kind: 'blocked', title: 'Deleted in this draft' }
  return moveHint(ctx.verdict(target.id), ctx.nameOf(target.id))
}
