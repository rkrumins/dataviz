/**
 * The search matches the board does not show — so a "+N more" tile, a table's footer and a Tree
 * deck can say how many matches lie behind them. Behind a container's tile: the matches below it
 * (the search's counts) less what its drawn children account for (each drawn match, and the matches
 * below each drawn closed card); in a deck: the matches folded into it, and below them.
 *
 * Kept outside the node data (the `BoardPorts` pattern): a search landing re-renders the tiles
 * whose count changed and no card.
 */
import { createContext, useContext, useSyncExternalStore } from 'react'
import { moreTileId, type VisibleTree } from '../model/types'

export interface MatchCounts {
  /** Whether an entity is a match. */
  has: (id: string) => boolean
  /** How many matches lie below an entity, at any depth (0 or absent: none known). */
  below: (id: string) => number
}

/** Per tile (`more:{owner}`) and deck id, the matches it hides. Pure. */
export function hiddenMatches(
  tree: VisibleTree,
  matches: MatchCounts,
  decks?: ReadonlyMap<string, { parent: string | null; folded: readonly string[] }>,
): Map<string, number> {
  const out = new Map<string, number>()
  const own = (id: string) => (matches.has(id) ? 1 : 0) + matches.below(id)
  for (const item of tree.items.values()) {
    if (item.kind !== 'entity' || !item.expanded) continue
    const total = matches.below(item.id)
    if (total <= 0) continue
    let drawn = 0
    if (item.display === 'rows') for (const row of item.rows) drawn += own(row)
    else {
      for (const kid of tree.children.get(item.id) ?? []) {
        const k = tree.items.get(kid)
        // An alias's are drawn where it is.
        if (k?.kind === 'entity') drawn += own(kid)
        else if (k?.kind === 'alias') drawn += own(k.of)
      }
    }
    const hidden = Math.max(0, total - drawn)
    if (hidden > 0) out.set(moreTileId(item.id), hidden)
  }
  if (decks) {
    for (const [id, deck] of decks) {
      let n = deck.folded.reduce((sum, f) => sum + own(f), 0)
      // A deck stands for its row's "+N more" too.
      if (deck.parent != null) n += out.get(moreTileId(deck.parent)) ?? 0
      if (n > 0) out.set(id, n)
    }
  }
  return out
}

export class BoardMatches {
  private counts: ReadonlyMap<string, number> = new Map()
  private readonly listeners = new Set<() => void>()

  subscribe = (listener: () => void) => {
    this.listeners.add(listener)
    return () => { this.listeners.delete(listener) }
  }
  get = (id: string): number => this.counts.get(id) ?? 0

  set(next: ReadonlyMap<string, number>) {
    const prev = this.counts
    if (prev.size === next.size && [...next].every(([k, v]) => prev.get(k) === v)) return
    this.counts = next
    for (const l of this.listeners) l()
  }
}

export const BoardMatchesContext = createContext<BoardMatches | null>(null)

const NONE = new BoardMatches()

/** The matches a tile or deck hides (0: none, or no search). */
export function useHiddenMatches(id: string): number {
  const store = useContext(BoardMatchesContext) ?? NONE
  return useSyncExternalStore(store.subscribe, () => store.get(id), () => 0)
}
