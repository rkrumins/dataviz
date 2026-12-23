/**
 * The order the keyboard reads the board in: what ↓ and ↑ step through. Islands and Tree, depth
 * first — a card, then what it holds — with siblings as they are drawn, top to bottom and left to
 * right (the model's own order isn't the drawn one: an outline shelves closed children first).
 * Flow draws no containers: its cards column by column. Chips at the board's edges read first on
 * its left and last on its right. Skeletons and rows are not stops, and a pass-through (an open
 * container drawing only the one it holds) is read as what it holds.
 */
import type { Box } from '../layout/board'
import type { VisibleTree } from '../model/types'

export interface ReadingOrderInput {
  tree: VisibleTree
  /** Every box drawn, by id, in board coordinates: entities, tiles and decks. */
  absolute: ReadonlyMap<string, Box>
  /** Tree's decks, by id: what each row's deck hangs from (null: the top of the board). */
  decks?: ReadonlyMap<string, { parent: string | null }>
  /** The chips at the board's edges, by side, each at its height. */
  stubs?: ReadonlyArray<{ id: string; side: 'in' | 'out'; y: number }>
  /** Flow, or a trace drawn as Flow. */
  flow: boolean
}

export interface ReadingOrder {
  ids: readonly string[]
  /** Where each id is in `ids`. */
  at: ReadonlyMap<string, number>
  /** What holds each id, as the keyboard steps out to it: pass-throughs skipped. */
  parentOf: ReadonlyMap<string, string>
}

export function readingOrder({ tree, absolute, decks, stubs = [], flow }: ReadingOrderInput): ReadingOrder {
  const ids: string[] = []
  const parentOf = new Map<string, string>()
  const byYX = (a: string, b: string) => {
    const A = absolute.get(a)!
    const B = absolute.get(b)!
    return (A.y - B.y) || (A.x - B.x) || (a < b ? -1 : a > b ? 1 : 0)
  }
  const side = (s: 'in' | 'out') => stubs.filter((st) => st.side === s).sort((a, b) => a.y - b.y).map((st) => st.id)
  ids.push(...side('in'))
  const stop = (id: string) => {
    const item = tree.items.get(id)
    return !item || (item.kind !== 'row' && item.kind !== 'skeleton')
  }
  if (flow) {
    const drawn = [...absolute.keys()].filter((id) => stop(id))
    drawn.sort((a, b) => {
      const A = absolute.get(a)!
      const B = absolute.get(b)!
      return (A.x - B.x) || (A.y - B.y) || (a < b ? -1 : a > b ? 1 : 0)
    })
    ids.push(...drawn)
  } else {
    const decksOf = new Map<string | null, string[]>()
    for (const [id, d] of decks ?? []) {
      const list = decksOf.get(d.parent) ?? []
      list.push(id)
      decksOf.set(d.parent, list)
    }
    // Iterative, deepest first: R7.2 opens no more than 64 levels, but a stack holds whatever comes.
    const stack: Array<{ list: string[]; i: number; holder: string | null }> = []
    const push = (list: readonly string[], holder: string | null) => {
      const drawn = list.filter((id) => absolute.has(id) && stop(id))
      drawn.sort(byYX)
      stack.push({ list: drawn, i: 0, holder })
    }
    push([...tree.roots, ...(decksOf.get(null) ?? [])], null)
    while (stack.length > 0) {
      const top = stack[stack.length - 1]
      if (top.i >= top.list.length) { stack.pop(); continue }
      const id = top.list[top.i++]
      const item = tree.items.get(id)
      const through = item?.kind === 'entity' && item.passThrough && item.display === 'frame'
      if (!through) {
        ids.push(id)
        if (top.holder != null) parentOf.set(id, top.holder)
      }
      if (item?.kind === 'entity' && item.expanded && item.display !== 'rows') {
        push([...(tree.children.get(id) ?? []), ...(decksOf.get(id) ?? [])], through ? top.holder : id)
      }
    }
  }
  ids.push(...side('out'))
  return { ids, at: new Map(ids.map((id, i) => [id, i])), parentOf }
}
