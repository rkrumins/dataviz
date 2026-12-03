/**
 * Where a draft's changes sit on the board: every container above a change, with the child on the
 * way down to it; what a closed card and a "+N more" say of them.
 */
import { describe, expect, it } from 'vitest'

import { changedAncestors, changeMarks } from '../model/changes'
import type { VisibleEntity, VisibleItem, VisibleTree } from '../model/types'

const parents: Record<string, string> = { b: 'a', c: 'b', d: 'b', e: 'a', x: 'y', y: 'x' }
const parentOf = (id: string) => parents[id]

describe('changedAncestors', () => {
  it('walks up to the root, with the child on the way down', () => {
    const got = changedAncestors(['c'], parentOf)
    expect(got).toEqual(new Map([['b', new Set(['c'])], ['a', new Set(['b'])]]))
  })

  it('lists each child once, however many changes lie below it', () => {
    const got = changedAncestors(['c', 'd', 'e'], parentOf)
    expect(got.get('b')).toEqual(new Set(['c', 'd']))
    expect(got.get('a')).toEqual(new Set(['b', 'e']))
  })

  it('ends at a cycle', () => {
    expect(changedAncestors(['x'], parentOf)).toEqual(new Map([['y', new Set(['x'])]]))
  })

  it('walks up only the first changes past the cap', () => {
    expect(changedAncestors(['c', 'e'], parentOf, 1).get('a')).toEqual(new Set(['b']))
  })

  it('stops 64 steps up', () => {
    const chain = (id: string) => (Number(id) < 100 ? String(Number(id) + 1) : undefined)
    expect(changedAncestors(['0'], chain).size).toBe(64)
  })
})

const entity = (id: string, expanded: boolean): VisibleEntity => ({
  kind: 'entity', id, parentId: null, depth: 0, display: expanded ? 'frame' : 'card', expanded, isContainer: true, deep: true,
  childCount: 2, loadedChildren: 2, rows: [], hiddenChildren: 0, loading: false, failed: false, empty: false,
  passThrough: false, chain: [], level: expanded ? 1 : 0, capped: false,
})
const treeOf = (...items: VisibleItem[]): VisibleTree => ({ roots: [], items: new Map(items.map((i) => [i.id, i])), children: new Map() })

describe('changeMarks', () => {
  const changed = changedAncestors(['c', 'e'], parentOf)

  it('marks a closed card holding a change', () => {
    expect(changeMarks(treeOf(entity('a', false)), changed)).toEqual({ inside: new Set(['a']), behind: new Set() })
  })

  it('marks an open container whose window leaves a changed child out', () => {
    // a is open and draws e, but not b (behind its window).
    const got = changeMarks(treeOf(entity('a', true), entity('e', false)), changed)
    expect(got.behind).toEqual(new Set(['a']))
  })

  it('says nothing for an open container drawing every changed child', () => {
    const got = changeMarks(treeOf(entity('a', true), entity('b', false), entity('e', false)), changed)
    expect(got).toEqual({ inside: new Set(['b']), behind: new Set() })
  })

  it('says nothing for a container not drawn', () => {
    expect(changeMarks(treeOf(), changed)).toEqual({ inside: new Set(), behind: new Set() })
  })
})
