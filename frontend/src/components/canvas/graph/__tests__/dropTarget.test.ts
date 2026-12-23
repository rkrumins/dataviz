import { describe, expect, it } from 'vitest'
import type { MoveVerdict } from '@/components/canvas/context-view/useReparentNode'
import { gripHint, resolveDropTarget, type DropHit } from '../edit/dropTarget'

// What each board node stands for: entities themselves, tiles their container, chips nothing.
const STANDS: Record<string, string | null> = {
  a: 'a', b: 'b', moved: 'moved',
  'more:a': 'a', 'more:__top__': null, 'skeleton:b:0': 'b', 'deck:a': 'a', 'deck:__top__': null,
}
const standsFor = (id: string) => (id in STANDS ? STANDS[id] : undefined)
const at = (hits: DropHit[], scopeRoot: string | null = null) =>
  resolveDropTarget(hits, { dragged: 'moved', scopeRoot, standsFor })

const node = (id: string): DropHit => ({ kind: 'node', id })
const LINE: DropHit = { kind: 'through' }
const PANE: DropHit = { kind: 'pane' }
const OTHER: DropHit = { kind: 'other' }

describe('resolveDropTarget', () => {
  it('lands on the topmost entity under the pointer', () => {
    expect(at([node('a'), node('b'), PANE])).toEqual({ kind: 'entity', id: 'a' })
  })

  it('sees through lines, other layers, and the card being moved', () => {
    expect(at([LINE, node('moved'), LINE, node('b'), PANE])).toEqual({ kind: 'entity', id: 'b' })
  })

  it('takes a tile, a skeleton or a deck for the container it belongs to', () => {
    expect(at([node('more:a')])).toEqual({ kind: 'entity', id: 'a' })
    expect(at([node('skeleton:b:0')])).toEqual({ kind: 'entity', id: 'b' })
    expect(at([node('deck:a')])).toEqual({ kind: 'entity', id: 'a' })
  })

  it('takes the empty board, and the top level’s tiles, for the top — or the container the board is focused inside', () => {
    expect(at([PANE])).toEqual({ kind: 'top' })
    expect(at([node('more:__top__')])).toEqual({ kind: 'top' })
    expect(at([node('deck:__top__')])).toEqual({ kind: 'top' })
    expect(at([PANE], 'a')).toEqual({ kind: 'entity', id: 'a' })
    expect(at([node('more:__top__')], 'a')).toEqual({ kind: 'entity', id: 'a' })
  })

  it('lands nowhere on an edge chip, on the board’s own controls, or off the board', () => {
    expect(at([node('stub:in:x'), PANE])).toBeNull()
    expect(at([OTHER, node('a'), PANE])).toBeNull()
    expect(at([])).toBeNull()
    expect(at([node('moved')])).toBeNull()
  })
})

describe('gripHint', () => {
  const DATA: MoveVerdict = { kind: 'data', edgeType: 'CONTAINS' }
  const NONE: MoveVerdict = { kind: 'none' }
  const REFUSED: MoveVerdict = { kind: 'blocked', hint: 'A Table holds nothing', message: '…', tone: 'error' }
  const ctx = (over: Partial<Parameters<typeof gripHint>[1]> = {}) => ({
    isDeleted: () => false,
    verdict: () => DATA,
    topVerdict: () => DATA,
    nameOf: (id: string) => id.toUpperCase(),
    ...over,
  })

  it('says a move inside a container, naming it, changes the data', () => {
    expect(gripHint({ kind: 'entity', id: 'a' }, ctx())).toEqual({ kind: 'data', title: 'Move inside A', detail: 'changes the data' })
  })

  it('says a move to the top level changes the data', () => {
    expect(gripHint({ kind: 'top' }, ctx())).toEqual({ kind: 'data', title: 'Move to the top level', detail: 'changes the data' })
  })

  it('says why, where a move is refused', () => {
    expect(gripHint({ kind: 'entity', id: 'a' }, ctx({ verdict: () => REFUSED }))).toEqual({ kind: 'blocked', title: 'A Table holds nothing' })
    expect(gripHint({ kind: 'top' }, ctx({ topVerdict: () => REFUSED }))).toEqual({ kind: 'blocked', title: 'A Table holds nothing' })
    expect(gripHint({ kind: 'entity', id: 'a' }, ctx({ isDeleted: (id) => id === 'a' }))).toEqual({ kind: 'blocked', title: 'Deleted in this draft' })
  })

  it('says nothing where a drop would leave it as it is, or lands nowhere', () => {
    expect(gripHint({ kind: 'entity', id: 'a' }, ctx({ verdict: () => NONE }))).toBeNull()
    expect(gripHint({ kind: 'top' }, ctx({ topVerdict: () => NONE }))).toBeNull()
    expect(gripHint(null, ctx())).toBeNull()
  })
})
