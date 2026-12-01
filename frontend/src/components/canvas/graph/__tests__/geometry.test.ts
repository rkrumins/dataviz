import { describe, expect, it } from 'vitest'
import { anchorOf } from '../lines/geometry'
import { boardTokens } from '../layout/tokens'
import type { VisibleEntity } from '../model/types'
import type { BoardNode } from '../toFlow'

const t = boardTokens('comfortable')
const box = { x: 100, y: 50, w: 600, h: 400 }

function frame(over: Partial<VisibleEntity>): BoardNode {
  const entity = {
    kind: 'entity', id: 'f', parentId: null, depth: 0, display: 'frame', expanded: true, isContainer: true, deep: true,
    childCount: 3, loadedChildren: 3, rows: [], hiddenChildren: 0, loading: false, failed: false, empty: false,
    passThrough: false, chain: [], level: 1, ...over,
  } as VisibleEntity
  return { id: 'f', position: { x: 0, y: 0 }, data: { kind: 'entity', entity, arrangement: 'nested', direction: 'LR' } } as BoardNode
}

describe('where a line meets an open container', () => {
  it('an island: at its tab', () => {
    expect(anchorOf({ node: 'f', slot: '' }, 'in', frame({ level: 1 }), box, t)).toEqual({ x: 100, y: 50 + t.islandTab / 2 })
  })

  it('a section: at its title row', () => {
    expect(anchorOf({ node: 'f', slot: '' }, 'out', frame({ level: 3 }), box, t)).toEqual({ x: 700, y: 50 + t.sectionTitle / 2 })
  })

  it('a pass-through: at its island’s tab, which names it', () => {
    expect(anchorOf({ node: 'f', slot: '' }, 'in', frame({ passThrough: true, level: 1 }), box, t)).toEqual({ x: 100, y: 50 + t.islandTab / 2 })
  })
})
