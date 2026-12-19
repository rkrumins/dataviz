/**
 * What crosses an open container's edge: flows with one end inside it and the other outside, in
 * and out — never a flow inside it, and never a link.
 */
import { describe, expect, it } from 'vitest'
import type { BoardLine } from '../model/lines'
import { crossings } from '../model/figures'

// d ⊃ s ⊃ {a, b}; e is elsewhere.
const HOLDER: Record<string, string> = { s: 'd', a: 's', b: 's' }
const holderOf = (id: string) => HOLDER[id] ?? null
const line = (s: string, t: string, weight = 1, kind: BoardLine['kind'] = 'lineage'): BoardLine => ({
  id: `${s}>${t}`, source: { node: s, slot: '' }, target: { node: t, slot: '' }, sourceEntity: s, targetEntity: t,
  weight, types: [], members: [], rollup: false, partial: false, kind,
})

describe('what crosses a container’s edge', () => {
  it('counts the flows out of what it holds and into it, at every level above', () => {
    const c = crossings([line('a', 'e', 3), line('e', 'b', 2)], holderOf)
    expect(c.get('s')).toEqual({ in: 2, out: 3 })
    expect(c.get('d')).toEqual({ in: 2, out: 3 })
  })

  it('never counts a flow that stays inside it, nor a link', () => {
    const c = crossings([line('a', 'b', 5), line('a', 'e', 1, 'link')], holderOf)
    expect(c.get('s')).toBeUndefined()
    expect(c.get('d')).toBeUndefined()
  })
})
