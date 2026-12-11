/**
 * Where the keyboard is on the board: the card Tab lands on (`active`, the board's one tab stop),
 * the card or tile holding keyboard focus (`keyed`), and a card asked to take focus once it is
 * drawn (`want`) — kept outside the node data, so a key press re-renders the two cards whose tab
 * stop moved and no node is rebuilt (BoardFocus's pattern).
 */
import { createContext, useContext, useSyncExternalStore } from 'react'

export interface FocusWish {
  id: string
  /** Taken at: a wish too old to keep is given up (BoardTabStop). */
  at: number
  /** Where focus was when an action the reader took asked for this (`focusAfter`): the card takes
   *  focus only while focus is there still, on the board, or fallen to the page — never from where
   *  the reader has taken it since. None: the board's own keys asked, and it is always taken. */
  from?: Element
}

export class BoardCursor {
  /** The card or tile Tab lands on. */
  active: string | null = null
  /** The card or tile holding keyboard focus. */
  keyed: string | null = null
  want: FocusWish | null = null
  /** The card the board holds focus for while it isn't drawn (a pan culled it): drawn again, it
   *  has focus back. Read by BoardTabStop alone; never rendered. */
  holding: string | null = null
  private readonly listeners = new Set<() => void>()

  subscribe = (listener: () => void) => {
    this.listeners.add(listener)
    return () => { this.listeners.delete(listener) }
  }
  private emit() { for (const l of this.listeners) l() }

  setActive(id: string | null) {
    if (this.active === id) return
    this.active = id
    this.emit()
  }
  setKeyed(id: string | null) {
    if (this.keyed === id) return
    this.keyed = id
    this.emit()
  }
  /** Focus `id` once it is drawn: the tab stop moves there at once. `from`: see `FocusWish`. */
  focus(id: string, from?: Element) {
    this.active = id
    this.want = { id, at: performance.now(), from }
    this.emit()
  }
  /** The wish is met, or given up (nothing renders it: no one is told). */
  settle() {
    this.want = null
  }
  /** Hold focus on the board for `id` until it is drawn again (or stop holding: null). Silent. */
  hold(id: string | null) {
    this.holding = id
  }
}

export const BoardCursorContext = createContext<BoardCursor | null>(null)
const NO_CURSOR = new BoardCursor()

export function useBoardCursor(): BoardCursor {
  return useContext(BoardCursorContext) ?? NO_CURSOR
}

/** `id` is the board's tab stop: its own controls take Tab only then (CardTabContext). */
export const TAB_STOP = 1
/** `id` holds keyboard focus: its tools show, as for the pointer (CardKeyedContext). */
export const KEY_FOCUS = 2

/** Where the keyboard stands on `id` — `TAB_STOP` and `KEY_FOCUS` — in one read, so a card
 *  listens to the cursor once for both. */
export function useCursorOn(id: string): number {
  const cursor = useBoardCursor()
  return useSyncExternalStore(
    cursor.subscribe,
    () => (cursor.active === id ? TAB_STOP : 0) | (cursor.keyed === id ? KEY_FOCUS : 0),
    () => 0,
  )
}

/** A card's own controls (its pill, its tools, a tile's buttons): in the tab order on the board's
 *  tab stop alone, so Tab goes from the card to its controls and out of the board. */
export const CardTabContext = createContext<0 | -1>(-1)
export const useCardTab = () => useContext(CardTabContext)

/** Whether this card holds keyboard focus — it, or one of its own controls. */
export const CardKeyedContext = createContext(false)
export const useCardKeyed = () => useContext(CardKeyedContext)
