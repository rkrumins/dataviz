import { describe, expect, it } from 'vitest'
import { layoutTree } from '../layout/board'
import { boardTokens } from '../layout/tokens'
import { pathConnector, subtreeParents, treeConnectors } from '../lines/connectors'
import { estate, tree } from './fixtures'

const t = boardTokens('comfortable')

describe('the tree’s structure lines', () => {
  const vt = tree(estate(2, 3), { expanded: new Set(['d0', 'd0.s1']) })
  const layout = layoutTree({ tree: vt, tokens: t, direction: 'TB' })
  const connectors = treeConnectors(layout.segments!, (id) => layout.absolute.get(id), t.levelGap)

  it('draws one path per open card with something under it, and none for the top of the board', () => {
    expect(connectors.map((c) => c.id).sort()).toEqual(['d0', 'd0.s1'])
  })

  it('starts each at its card’s bottom centre', () => {
    for (const c of connectors) {
      const b = layout.absolute.get(c.id)!
      expect(c.d.startsWith(`M ${b.x + b.w / 2} ${b.y + b.h} V `)).toBe(true)
    }
  })

  it('ticks into every stacked card, at its left edge', () => {
    const d0 = connectors.find((c) => c.id === 'd0.s1')!
    for (const id of vt.children.get('d0.s1')!) {
      expect(d0.d).toContain(`H ${layout.absolute.get(id)!.x}`)
    }
  })
})

describe('the route down to where the reader is', () => {
  const vt = tree(estate(2, 3), { expanded: new Set(['d0', 'd0.s1', 'd0.s1.a0']) })
  const layout = layoutTree({ tree: vt, tokens: t, direction: 'TB' })
  const boxOf = (id: string) => layout.absolute.get(id)

  it('runs from each open card down to the next one on the way, into a stacked card at its tick', () => {
    const d = pathConnector(layout.segments!, boxOf, t.levelGap, ['d0', 'd0.s1', 'd0.s1.a0', 'd0.s1.a0.t2'])!
    expect(d).not.toBeNull()
    // Three legs, each starting at its card's bottom centre.
    const starts = [...d.matchAll(/M ([\d.-]+) ([\d.-]+)/g)].map((m) => [Number(m[1]), Number(m[2])])
    expect(starts).toEqual(['d0', 'd0.s1', 'd0.s1.a0'].map((id) => { const b = boxOf(id)!; return [b.x + b.w / 2, b.y + b.h] }))
    // It ends at the stacked table's left edge.
    expect(d.trimEnd().endsWith(`L ${boxOf('d0.s1.a0.t2')!.x} ${boxOf('d0.s1.a0.t2')!.y + 16}`)).toBe(true)
  })

  it('draws nothing for a path with no drawn step', () => {
    expect(pathConnector(layout.segments!, boxOf, t.levelGap, ['elsewhere', 'd0'])).toBeNull()
    expect(pathConnector(layout.segments!, boxOf, t.levelGap, ['d1'])).toBeNull()
  })

  it('lights the lines of everything that hangs below an open card', () => {
    expect([...subtreeParents(layout.segments!, 'd0')].sort()).toEqual(['d0', 'd0.s1', 'd0.s1.a0'])
    expect([...subtreeParents(layout.segments!, 'd0.s1.a0')]).toEqual(['d0.s1.a0'])
    expect(subtreeParents(layout.segments!, 'd1').size).toBe(0)
  })
})
