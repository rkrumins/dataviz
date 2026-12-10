/**
 * What the board's cards can ask the canvas to do, and the geometry they draw to. Both are given
 * by context with stable identities, so no card re-renders because the canvas did.
 */
import { createContext, useContext, type MouseEvent, type PointerEvent } from 'react'
import { boardTokens, type BoardTokens } from './layout/tokens'

export interface BoardActions {
  /** Open or close a container. */
  toggle: (id: string) => void
  /** Show more of a container's children (null: the top of the board). */
  showMore: (ownerId: string | null) => void
  /** Open an entity's details. */
  openDetails: (id: string) => void
  /** Ask again for a page that failed. */
  retry: (id: string) => void
  /** The pointer rests on a closed container's chevron: fetch its first page ahead of the click. */
  prefetch: (id: string) => void
  /** Focus inside a container: the board becomes what it holds. */
  focusInside: (id: string) => void
  /** Go to an entity outside the scope: back out to where it is drawn. */
  reach: (id: string) => void
  /** Open an entity's menu where the pointer is (a level named in an island's tab). */
  openMenu: (id: string, event: MouseEvent) => void
  /** Go to an entity: open, widen or re-scope the board until it is drawn, then bring it into view. */
  reveal: (id: string) => void
  /** Tree: show a card its row's deck folded away (it stays shown), selected and in view — and
   *  open it. */
  unfold: (id: string, open?: boolean) => void
  /** Search what a container holds, at any depth: the search box, scoped to it. */
  searchInside: (id: string) => void
  /** The standing search's matches among a container's own children, drawn beside its window. */
  showMatches: (id: string) => void
  /** Narrow a table's rows by name: its filter box opens on its card. */
  filterColumns: (id: string) => void
  /** Trace an entity's lineage: the board becomes the trace, upstream left, downstream right. */
  trace: (id: string) => void
  /** Its grip is pressed: dragged by it, the entity moves inside another (a change to the data). */
  grip: (id: string, event: PointerEvent) => void
  /** Its link handle is pressed at a point on screen: a new link is drawn from it (a change to the
   *  data) — dragged to its target, or, a click, armed until the target is clicked. */
  connect: (id: string, at: { x: number; y: number }) => void
  /** Its grip is pressed from the keyboard: where to move it is asked (Move to another parent). */
  moveTo?: (id: string) => void
  /** Its link handle is pressed from the keyboard, at a point on screen: what to link it to is
   *  asked (Link to…). */
  linkTo?: (id: string, at: { x: number; y: number }) => void
}

const noop = () => {}
const NOOP_ACTIONS: BoardActions = { toggle: noop, showMore: noop, openDetails: noop, retry: noop, prefetch: noop, focusInside: noop, reach: noop, openMenu: noop, reveal: noop, unfold: noop, searchInside: noop, showMatches: noop, filterColumns: noop, trace: noop, grip: noop, connect: noop }

export const BoardActionsContext = createContext<BoardActions>(NOOP_ACTIONS)
export const useBoardActions = () => useContext(BoardActionsContext)

/** The board takes edits now: a draft the reader may write, with no trace holding it. */
export const BoardWritableContext = createContext(false)
export const useBoardWritable = () => useContext(BoardWritableContext)

export const BoardTokensContext = createContext<BoardTokens>(boardTokens('comfortable'))
export const useBoardTokens = () => useContext(BoardTokensContext)
