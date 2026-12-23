import { describe, expect, it } from 'vitest'
import { layoutTree } from '../layout/board'
import { boardTokens } from '../layout/tokens'
import { pathConnector, subtreeParents, treeBranches } from '../lines/connectors'
import { estate, tree } from './fixtures'

const t = boardTokens('comfortable')

describe('the tree’s branches', () => {
  const vt = tree(estate(2, 3), { expanded: new Set(['d0', 'd0.s1']) })
  const layout = layoutTree({ tree: vt, tokens: t, direction: 'TB' })
  const boxOf = (id: string) => layout.absolute.get(id)
  const branches = treeBranches(layout.rows!, boxOf)

  it('draws one branch to every card in a row, and none to the top of the board', () => {
    expect(branches.map((b) => b.id).sort()).toEqual([
      'd0.s1>d0.s1.a0', 'd0.s1>d0.s1.a1', 'd0.s1>d0.s1.a2', 'd0>d0.s0', 'd0>d0.s1', 'd0>d0.s2',
    ])
    expect(branches.find((b) => b.id === 'd0>d0.s1')!.kind).toBe('branch')
  })

  it('runs each from its card’s foot to the head of the card below', () => {
    for (const b of branches) {
      const p = boxOf(b.parent)!
      const c = boxOf(b.child)!
      expect(b.d.startsWith(`M ${p.x + p.w / 2} ${p.y + p.h} C`)).toBe(true)
      expect(b.d.endsWith(`${c.x + c.w / 2} ${c.y}`)).toBe(true)
    }
  })
})

describe('the route down to where the reader is', () => {
  const vt = tree(estate(2, 3), { expanded: new Set(['d0', 'd0.s1', 'd0.s1.a0']) })
  const layout = layoutTree({ tree: vt, tokens: t, direction: 'TB' })
  const boxOf = (id: string) => layout.absolute.get(id)

  it('runs from each open card down to the next one on the way', () => {
    const d = pathConnector(layout.rows!, boxOf, ['d0', 'd0.s1', 'd0.s1.a0', 'd0.s1.a0.t2'])!
    const starts = [...d.matchAll(/M ([\d.-]+) ([\d.-]+)/g)].map((m) => [Number(m[1]), Number(m[2])])
    expect(starts).toEqual(['d0', 'd0.s1', 'd0.s1.a0'].map((id) => { const b = boxOf(id)!; return [b.x + b.w / 2, b.y + b.h] }))
    const leaf = boxOf('d0.s1.a0.t2')!
    expect(d.endsWith(`${leaf.x + leaf.w / 2} ${leaf.y}`)).toBe(true)
  })

  it('ends at the deck a card is folded into', () => {
    const wide = tree(estate(2, 14), { expanded: new Set(['d0']), frameWindow: 200 })
    const l = layoutTree({ tree: wide, tokens: t, direction: 'TB' })
    const folded = l.decks!.get('deck:d0')!.folded[0]
    const deck = l.absolute.get('deck:d0')!
    const d = pathConnector(l.rows!, (id) => l.absolute.get(id), ['d0', folded], l.foldedTo)!
    expect(d.endsWith(`${deck.x + deck.w / 2} ${deck.y}`)).toBe(true)
  })

  it('draws nothing for a path with no drawn step', () => {
    expect(pathConnector(layout.rows!, boxOf, ['elsewhere', 'd0'])).toBeNull()
    expect(pathConnector(layout.rows!, boxOf, ['d1'])).toBeNull()
  })

  it('lights the branches of everything that hangs below an open card', () => {
    expect([...subtreeParents(layout.rows!, 'd0')].sort()).toEqual(['d0', 'd0.s1', 'd0.s1.a0'])
    expect([...subtreeParents(layout.rows!, 'd0.s1.a0')]).toEqual(['d0.s1.a0'])
    expect(subtreeParents(layout.rows!, 'd1').size).toBe(0)
  })
})
