/**
 * The search matches the board hides: behind a "+N more" tile, the matches below its container
 * less those its drawn children account for; behind a table's footer, its rows' matches not shown;
 * in a Tree deck, what is folded into it and the "+N more" it stands for.
 */
import { describe, expect, it } from 'vitest'

import { hiddenMatches, type MatchCounts } from '../state/boardMatches'
import { moreTileId } from '../model/types'
import { contains, estate, node, tree } from './fixtures'

function counts(matches: string[], below: Record<string, number>): MatchCounts {
  const set = new Set(matches)
  return { has: (id) => set.has(id), below: (id) => below[id] ?? 0 }
}

describe('matches the board hides', () => {
  it('behind a tile: the matches below its container, less the drawn matches and those below drawn cards', () => {
    const t = tree(estate(1, 20), { expanded: new Set(['d0']) })
    // 9 matches below d0: one drawn system, 3 below a drawn closed system, 5 behind the tile.
    const hidden = hiddenMatches(t, counts(['d0.s1'], { d0: 9, 'd0.s4': 3 }))
    expect(hidden.get(moreTileId('d0'))).toBe(5)
  })

  it('behind a table’s footer: its matching columns past its rows', () => {
    const est = estate(1, 20)
    const table = 'd0.s0.a0.t0'
    const t = tree(est, { expanded: new Set(['d0', 'd0.s0', 'd0.s0.a0', table]) })
    const hidden = hiddenMatches(t, counts([`${table}.c1`, `${table}.c15`, `${table}.c19`], { [table]: 3 }))
    expect(hidden.get(moreTileId(table))).toBe(2)
  })

  it('nothing for a container whose matches are all drawn, or with no search', () => {
    const t = tree(estate(1, 20), { expanded: new Set(['d0']) })
    expect(hiddenMatches(t, counts(['d0.s1'], { d0: 1 })).size).toBe(0)
    expect(hiddenMatches(t, counts([], {})).size).toBe(0)
  })

  it('in a deck: what is folded into it and the "+N more" it stands for', () => {
    const est = { nodes: [node('p', 'domain', 'P', 5), ...['a', 'b', 'c'].map((id) => node(id, 'system', id, 4))], edges: ['a', 'b', 'c'].map((id) => contains('p', id)) }
    const t = tree(est, { expanded: new Set(['p']), pagerHasMore: () => true })
    const decks = new Map([['deck:p', { parent: 'p', folded: ['b', 'c'] }]])
    // 7 below p: a (1), b's 2, c itself, and 3 never loaded.
    const hidden = hiddenMatches(t, counts(['a', 'c'], { p: 7, b: 2 }), decks)
    expect(hidden.get(moreTileId('p'))).toBe(3)
    expect(hidden.get('deck:p')).toBe(3 + 3)
  })
})
