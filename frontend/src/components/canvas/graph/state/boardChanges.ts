/**
 * Where a draft's changes sit, as the board's cards and tiles read it — kept outside the node data,
 * so a change re-renders only the cards and tiles whose answer changed (`model/changes.ts`).
 */
import { createContext, useContext, useSyncExternalStore } from 'react'

const NONE: ReadonlySet<string> = new Set()

const sameSet = (a: ReadonlySet<string>, b: ReadonlySet<string>) => a.size === b.size && [...a].every((x) => b.has(x))

export class BoardChanges {
  private inside: ReadonlySet<string> = NONE
  private behind: ReadonlySet<string> = NONE
  private staged: ReadonlySet<string> = NONE
  private readonly listeners = new Set<() => void>()

  subscribe = (listener: () => void) => {
    this.listeners.add(listener)
    return () => { this.listeners.delete(listener) }
  }
  isInside = (id: string) => this.inside.has(id)
  isBehind = (id: string) => this.behind.has(id)
  isStagedInside = (id: string) => this.staged.has(id)

  /** The closed cards holding a change, the open containers whose window hides one, and the closed
   *  cards holding a staged one (an edit not saved yet: the server's counts don't hold it). */
  set(inside: ReadonlySet<string>, behind: ReadonlySet<string>, staged: ReadonlySet<string> = NONE) {
    if (sameSet(inside, this.inside) && sameSet(behind, this.behind) && sameSet(staged, this.staged)) return
    this.inside = inside.size > 0 ? inside : NONE
    this.behind = behind.size > 0 ? behind : NONE
    this.staged = staged.size > 0 ? staged : NONE
    for (const l of this.listeners) l()
  }
}

export const BoardChangesContext = createContext<BoardChanges | null>(null)

const NO_CHANGES = new BoardChanges()
const useChangesStore = () => useContext(BoardChangesContext) ?? NO_CHANGES

/** A closed card holds a change somewhere inside it. */
export function useChangedInside(id: string | null | undefined): boolean {
  const changes = useChangesStore()
  return useSyncExternalStore(changes.subscribe, () => id != null && changes.isInside(id), () => false)
}

/** A closed card holds a staged change somewhere inside it. */
export function useStagedInside(id: string | null | undefined): boolean {
  const changes = useChangesStore()
  return useSyncExternalStore(changes.subscribe, () => id != null && changes.isStagedInside(id), () => false)
}

/** An open container's window leaves a changed child out (null: the top of the board — never). */
export function useChangeBehind(id: string | null | undefined): boolean {
  const changes = useChangesStore()
  return useSyncExternalStore(changes.subscribe, () => id != null && changes.isBehind(id), () => false)
}
