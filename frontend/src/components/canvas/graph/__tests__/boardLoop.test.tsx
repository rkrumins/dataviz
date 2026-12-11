/**
 * Going to an entity inside a containment loop (R7.4). No member of a loop is drawn at the board's
 * top — each is held by one loaded too — so a reveal whose way starts in a loop focuses inside its
 * first step at once, rather than waiting out the two seconds before a reveal gives up; and the
 * member met again on the way down is drawn as a loop tile.
 */
import 'fake-indexeddb/auto'
import { act, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { useCanvasStore } from '@/store/canvas'
import { revealNodeOnCanvas } from '@/store/canvasReveal'
import { aliasId } from '../model/types'
import type { ExplorerStore } from '../state/explorerStore'
import { mount, nodeEl, openDomain, resetBoard } from './boardEditKit'

const made = vi.hoisted(() => ({ explorers: [] as unknown[] }))
vi.mock('../state/explorerStore', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../state/explorerStore')>()
  return {
    ...actual,
    createExplorerStore: (...args: Parameters<typeof actual.createExplorerStore>) => {
      const store = actual.createExplorerStore(...args)
      made.explorers.push(store)
      return store
    },
  }
})
/** The explorer store the board on screen reads: the first made. */
const explorerOf = () => made.explorers[0] as ExplorerStore

beforeEach(() => {
  vi.useRealTimers()
  localStorage.clear()
  made.explorers.length = 0
})
afterEach(resetBoard)

describe('going to an entity inside a containment loop', () => {
  it('focuses inside the loop at once, and draws the member met again as a loop tile', async () => {
    await mount({ draft: false })
    await openDomain('d:0')
    // d:0's first system holds d:0 as well: d:0 ⇄ d:0/s:0, and neither is at the top any more.
    const holds = useCanvasStore.getState().edges.find((e) => e.source === 'd:0' && e.target === 'd:0/s:0')!
    await act(async () => {
      useCanvasStore.getState().addGraph([], [{ ...holds, id: 'loop:d:0/s:0>d:0', source: 'd:0/s:0', target: 'd:0' }])
    })
    await waitFor(() => expect(nodeEl('d:0')).toBeNull())

    await act(async () => { revealNodeOnCanvas('d:0/s:1') })
    await waitFor(() => expect(nodeEl('d:0/s:1')).not.toBeNull(), { timeout: 4000 })
    // Inside the loop's first step — not the whole way, where the reveal's give-up would focus.
    expect(explorerOf().getState().scope).toEqual(['d:0/s:0'])
    expect(nodeEl(aliasId('d:0', 'd:0/s:0'))?.querySelector('[data-alias-loop]')).not.toBeNull()
  }, 20000)
})
