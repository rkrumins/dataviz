/**
 * Saving the board: an arrangement read back from anywhere is sanitised to what the server holds a
 * view's default to; the board saves as an arrangement and comes back as the same board; and each
 * reader's own is kept in their browser for their last 40 views.
 */
import { beforeEach, describe, expect, it } from 'vitest'

import type { GraphArrangement } from '@/types/schema'
import { arrangementOf, forgetMine, readMine, sameBoard, sanitizeArrangement, withoutStaged, writeMine } from '../state/arrangement'
import { KEPT_MAX, KEPT_PER_CONTAINER, WINDOW, createExplorerStore, keptIndex, nextWindow } from '../state/explorerStore'
import { TOP } from '../model/types'

const A: GraphArrangement = {
  v: 1, arrangement: 'tree', directions: { nested: 'LR', tree: 'TB' },
  expanded: ['d:0', 'd:0/s:1'], scope: ['d:0'], windows: { 'd:0': 36 },
  pins: { nested: { 'd:0>d:0/s:1': { x: 40, y: 12 } } },
  viewport: { x: -10, y: 20, zoom: 0.8 },
}

describe('reading an arrangement back', () => {
  it('keeps a good one as it is', () => {
    expect(sanitizeArrangement(A)).toEqual(A)
  })

  it('keeps Flow, without a direction or cards placed by hand of its own', () => {
    const got = sanitizeArrangement({ ...A, arrangement: 'flow', directions: { flow: 'LR' }, pins: { flow: { 'a>b': { x: 0, y: 0 } } } })
    expect(got).toMatchObject({ arrangement: 'flow', directions: {}, pins: {} })
  })

  it('is none for what is not one', () => {
    for (const raw of [null, 'x', 42, [], { v: 2 }, { arrangement: 'nested' }]) expect(sanitizeArrangement(raw)).toBeNull()
  })

  it('drops what it can not hold rather than failing the board', () => {
    const got = sanitizeArrangement({
      v: 1, arrangement: 'grid', directions: { nested: 'RL', tree: 'TB' },
      expanded: ['d:0', '', 7, 'd:0'], scope: 'd:0', windows: { 'd:0': 0, 'd:1': 24, 'd:2': Infinity, 'd:3': 5000 },
      pins: { nested: { a: { x: 1, y: Number.NaN }, b: { x: 2, y: 3 } }, sideways: { c: { x: 0, y: 0 } } },
      viewport: { x: 0, y: 0, zoom: 40 },
    })
    expect(got).toEqual({
      v: 1, arrangement: 'nested', directions: { tree: 'TB' },
      expanded: ['d:0'], scope: [], windows: { 'd:1': 24, 'd:3': 200 }, pins: { nested: { b: { x: 2, y: 3 } } },
    })
  })

  it('keeps the most recent five thousand of a list', () => {
    const many = Array.from({ length: 5003 }, (_, i) => `n:${i}`)
    const got = sanitizeArrangement({ ...A, expanded: many })!
    expect(got.expanded).toHaveLength(5000)
    expect(got.expanded[0]).toBe('n:3')
  })
})

describe('the board as an arrangement', () => {
  it('saves the board and comes back as the same board', () => {
    const store = createExplorerStore(A)
    const saved = arrangementOf(store.getState(), { x: 1, y: 2, zoom: 1 })
    expect(saved.viewport).toEqual({ x: 1, y: 2, zoom: 1 })
    expect(sameBoard(saved, A)).toBe(true)
    expect(sameBoard(arrangementOf(createExplorerStore(saved).getState()), A)).toBe(true)
  })

  it('is another board when anything the reader did differs — not when only the camera moved', () => {
    expect(sameBoard(A, { ...A, viewport: { x: 0, y: 0, zoom: 1 }, savedAt: 'later' })).toBe(true)
    expect(sameBoard(A, { ...A, expanded: [...A.expanded].reverse() })).toBe(true)
    expect(sameBoard(A, { ...A, expanded: ['d:0'] })).toBe(false)
    expect(sameBoard(A, { ...A, arrangement: 'nested' })).toBe(false)
    expect(sameBoard(A, { ...A, pins: {} })).toBe(false)
  })
})

describe('widening a window', () => {
  it('Show more grows a window by a step from where it stands (the default when unset), never past the cap', () => {
    expect(nextWindow(undefined, 'frame', 300)).toBe(WINDOW.frame + WINDOW.frameStep)
    expect(nextWindow(undefined, 'rows', 300)).toBe(WINDOW.rows + WINDOW.rowsStep)
    expect(nextWindow(190, 'frame', 300)).toBe(WINDOW.frameMax)
    expect(nextWindow(90, 'rows', 300)).toBe(WINDOW.rowsMax)
    // The store's Show more is this, written to the store.
    const store = createExplorerStore()
    expect(store.getState().showMore('c', 'rows', 40)).toBe(nextWindow(undefined, 'rows', 40))
    expect(store.getState().windows.c).toBe(nextWindow(undefined, 'rows', 40))
  })

  it('shows at least as many as asked, never fewer than it did, and says nothing when nothing grows', () => {
    const store = createExplorerStore()
    store.getState().showMore('c', 'frame', 300)
    let notified = 0
    store.subscribe(() => { notified++ })
    store.getState().widen({ c: 20, d: 60 })
    expect(store.getState().windows).toEqual({ c: 36, d: 60 })
    store.getState().widen({ c: 30, d: 60 })
    expect(notified).toBe(1)
  })
})

describe('children kept beside a window', () => {
  it('keeps each once, newest last, the top of the board under its own key — and says nothing when nothing changes', () => {
    const store = createExplorerStore()
    store.getState().keep([['c', 'x'], [null, 'r']])
    store.getState().keep([['c', 'y']])
    let notified = 0
    store.subscribe(() => { notified++ })
    store.getState().keep([['c', 'x']])
    expect(notified).toBe(0)
    expect(store.getState().kept).toEqual([['c', 'x'], [TOP, 'r'], ['c', 'y']])
    expect(keptIndex(store.getState().kept).get('c')).toEqual(new Set(['x', 'y']))
  })

  it('keeps at most so many per container and in all, letting the oldest go', () => {
    const store = createExplorerStore()
    store.getState().keep(Array.from({ length: KEPT_PER_CONTAINER + 5 }, (_, i) => ['c', `k${i}`] as const))
    const inC = store.getState().kept.filter(([c]) => c === 'c').map(([, id]) => id)
    expect(inC).toHaveLength(KEPT_PER_CONTAINER)
    expect(inC[0]).toBe('k5')
    store.getState().keep(Array.from({ length: KEPT_MAX }, (_, i) => [`p${i}`, 'k'] as const))
    expect(store.getState().kept).toHaveLength(KEPT_MAX)
    expect(store.getState().kept.some(([c]) => c === 'c')).toBe(false)
  })

  it('is not saved with the board', () => {
    const store = createExplorerStore()
    store.getState().keep([['c', 'x']])
    expect(JSON.stringify(arrangementOf(store.getState()))).not.toContain('"x"')
  })
})

describe('each reader’s own', () => {
  beforeEach(() => localStorage.clear())

  it('is kept per reader and per view', () => {
    writeMine('u1', 'v1', A)
    expect(readMine('u1', 'v1')).toEqual(A)
    expect(readMine('u2', 'v1')).toBeNull()
    expect(readMine('u1', 'v2')).toBeNull()
    forgetMine('u1', 'v1')
    expect(readMine('u1', 'v1')).toBeNull()
  })

  it('forgets the oldest view past the last forty', () => {
    for (let i = 0; i < 42; i++) writeMine('u1', `v${i}`, A)
    expect(readMine('u1', 'v0')).toBeNull()
    expect(readMine('u1', 'v1')).toBeNull()
    expect(readMine('u1', 'v2')).toEqual(A)
    writeMine('u1', 'v2', A)               // arranged again: the most recent
    for (let i = 42; i < 81; i++) writeMine('u1', `v${i}`, A)
    expect(readMine('u1', 'v2')).toEqual(A)
    expect(readMine('u1', 'v3')).toBeNull()
  })

  it('reads a damaged copy as none', () => {
    localStorage.setItem('nx:graph-arrangement:v1:u1:v1', '{not json')
    expect(readMine('u1', 'v1')).toBeNull()
  })
})

describe('a view’s default never names what a draft made', () => {
  const T = 'urn:staged:system:new_1'
  it('leaves the draft’s new entities out of every part', () => {
    const a: GraphArrangement = {
      v: 1, arrangement: 'nested', expanded: ['d:0', T], scope: ['d:0', T, 'd:0/x'],
      windows: { 'd:0': 36, [T]: 24 },
      pins: { nested: { [`d:0>${T}`]: { x: 1, y: 2 }, 'd:0>d:0/s:1': { x: 3, y: 4 } }, tree: { [`${T}>c`]: { x: 5, y: 6 } } },
    }
    expect(withoutStaged(a)).toEqual({
      v: 1, arrangement: 'nested', expanded: ['d:0'], scope: ['d:0'],
      windows: { 'd:0': 36 },
      pins: { nested: { 'd:0>d:0/s:1': { x: 3, y: 4 } }, tree: {} },
    })
  })

  it('keeps a board with nothing staged as it is', () => {
    expect(withoutStaged(A)).toEqual(A)
  })
})
