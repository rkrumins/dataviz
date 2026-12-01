import { describe, expect, it } from 'vitest'
import { layoutTree } from '../layout/board'
import { boardTokens } from '../layout/tokens'
import { treeConnectors } from '../lines/connectors'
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
