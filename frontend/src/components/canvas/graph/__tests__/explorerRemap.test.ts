/**
 * A draft's save gives its new entities their real ids: everything the board keeps by id — what is
 * open, windows, the scope, cards moved by hand (both halves of their key), kept children — follows
 * them, and what holds none of them keeps its identity.
 */
import { describe, expect, it } from 'vitest'

import type { GraphArrangement } from '@/types/schema'
import { TOP } from '../model/types'
import { createExplorerStore, pinKey, remapExplorer } from '../state/explorerStore'

const T = 'urn:staged:system:new_1'
const R = 'urn:li:system:billing'
const T2 = 'urn:staged:application:new_2'
const R2 = 'urn:li:application:ledger'
const ids = new Map([[T, R], [T2, R2]])

const A: GraphArrangement = {
  v: 1, arrangement: 'nested', directions: { nested: 'LR', tree: 'TB' },
  expanded: ['d:0', T, T2], scope: ['d:0', T], windows: { 'd:0': 36, [T]: 24 },
  pins: {
    nested: { [pinKey('d:0', 'a')]: { x: 1, y: 1 }, [pinKey(T, T2)]: { x: 2, y: 2 }, [pinKey(null, T)]: { x: 3, y: 3 } },
    tree: { [pinKey('d:0', T)]: { x: 4, y: 4 } },
  },
}

describe('a save renaming the entities it created', () => {
  it('re-keys every family that holds one', () => {
    const store = createExplorerStore(A)
    store.getState().keep([[T, T2], ['d:0', 'b']])
    store.getState().remap(ids)
    const s = store.getState()
    expect([...s.expanded]).toEqual(['d:0', R, R2])
    expect(s.scope).toEqual(['d:0', R])
    expect(s.windows).toEqual({ 'd:0': 36, [R]: 24 })
    expect(s.pins.nested).toEqual({ [pinKey('d:0', 'a')]: { x: 1, y: 1 }, [pinKey(R, R2)]: { x: 2, y: 2 }, [`${TOP}>${R}`]: { x: 3, y: 3 } })
    expect(s.pins.tree).toEqual({ [pinKey('d:0', R)]: { x: 4, y: 4 } })
    expect(s.kept).toEqual([[R, R2], ['d:0', 'b']])
  })

  it('keeps the order of cards moved by hand (the newest wins a clash)', () => {
    const s = createExplorerStore(A).getState()
    const got = remapExplorer(s, ids)
    expect(Object.keys(got.pins!.nested)).toEqual([pinKey('d:0', 'a'), pinKey(R, R2), pinKey(null, R)])
  })

  it('leaves what holds none of them as it is — the same objects', () => {
    const store = createExplorerStore({ ...A, expanded: ['d:0'], scope: [], windows: { 'd:0': 36 }, pins: { nested: { 'd:0>a': { x: 1, y: 1 } } } })
    const before = store.getState()
    expect(remapExplorer(before, ids)).toEqual({})
    let writes = 0
    const off = store.subscribe(() => { writes++ })
    store.getState().remap(ids)
    off()
    expect(writes).toBe(0)
    expect(store.getState().expanded).toBe(before.expanded)
    expect(store.getState().pins).toBe(before.pins)
  })

  it('renames only the parts that hold one', () => {
    const s = createExplorerStore({ ...A, scope: [], windows: { 'd:0': 36 } }).getState()
    const got = remapExplorer(s, ids)
    expect(Object.keys(got).sort()).toEqual(['expanded', 'pins'])
  })

  it('does nothing for no ids', () => {
    expect(remapExplorer(createExplorerStore(A).getState(), new Map())).toEqual({})
  })
})
