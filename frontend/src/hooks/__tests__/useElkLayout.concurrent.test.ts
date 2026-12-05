/**
 * Two layouts asked for at once each come back laid out. The hook used to hand
 * the second call its own input while the first ran, so a newer visible set —
 * an expand's children, landing at the origin — was drawn unpositioned, stacked
 * on top of each other.
 */
import { act, renderHook } from '@testing-library/react'
import type { Edge, Node } from '@xyflow/react'
import { describe, expect, it } from 'vitest'

import { useElkLayout } from '../useElkLayout'

const card = (id: string): Node => ({ id, position: { x: 0, y: 0 }, data: { type: 'table' } })
const edge = (source: string, target: string): Edge => ({ id: `${source}>${target}`, source, target })

/** Distinct positions: a laid-out set never stacks two cards on one spot. */
const distinct = (nodes: Node[]) => new Set(nodes.map((n) => `${n.position.x},${n.position.y}`)).size

describe('useElkLayout — layouts asked for at once', () => {
  it('lays out every call’s nodes, never returning them unpositioned', async () => {
    const { result } = renderHook(() => useElkLayout())
    const first = ['a', 'b', 'c'].map(card)
    const second = ['a', 'b', 'c', 'd', 'e'].map(card)
    let laidOut: Node[][] = []
    await act(async () => {
      laidOut = await Promise.all([
        result.current.applyLayout(first, [edge('a', 'b'), edge('b', 'c')]),
        result.current.applyLayout(second, [edge('a', 'b'), edge('b', 'c'), edge('c', 'd'), edge('d', 'e')]),
      ])
    })
    expect(distinct(laidOut[0])).toBe(first.length)
    expect(distinct(laidOut[1])).toBe(second.length)
    expect(result.current.isLayouting).toBe(false)
  })
})
