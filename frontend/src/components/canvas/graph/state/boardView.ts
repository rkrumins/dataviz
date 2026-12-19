/**
 * What is in view on the board, published when the camera comes to rest (and when the board
 * changes) — for the chrome that marks it: the structure navigator's in-view bars. Kept outside
 * React and read per row with a primitive selector, so a pan re-renders only the rows that came
 * into view or left it.
 */
import { createContext, useContext, useSyncExternalStore } from 'react'

export class BoardView {
  private ids: ReadonlySet<string> = new Set()
  private readonly listeners = new Set<() => void>()

  subscribe = (listener: () => void) => {
    this.listeners.add(listener)
    return () => { this.listeners.delete(listener) }
  }
  has = (id: string) => this.ids.has(id)

  /** What is in view now: the entities and rows drawn there, and the containers they are in. */
  set(next: ReadonlySet<string>) {
    if (next.size === this.ids.size && [...next].every((id) => this.ids.has(id))) return
    this.ids = next
    for (const l of this.listeners) l()
  }
}

export const BoardViewContext = createContext<BoardView | null>(null)

const NO_VIEW = new BoardView()

/** Whether this entity is in view on the board. */
export function useInView(id: string): boolean {
  const view = useContext(BoardViewContext) ?? NO_VIEW
  return useSyncExternalStore(view.subscribe, () => view.has(id), () => false)
}
