/**
 * The depth cap on the board (R7.2): a container drawn at the cap is closed and says so; its pill
 * focuses inside it, which opens it there; and Open level leaves it closed, loading nothing for
 * it. The cap is made small here (the board's is 64), so the harness estate meets it at the
 * applications of an open system.
 */
import 'fake-indexeddb/auto'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { VisibleModelInput } from '../model/visibleModel'
import type { ExplorerStore } from '../state/explorerStore'
import { calls, chevronOf, mount, nodeEl, openDomain, resetBoard, settled } from './boardEditKit'

vi.mock('../model/visibleModel', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../model/visibleModel')>()
  return { ...actual, buildVisibleTree: (input: VisibleModelInput) => actual.buildVisibleTree({ ...input, depthMax: 2 }) }
})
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

const SYSTEM = 'd:0/s:0'
const APP = 'd:0/s:0/a:0'
/** Every container whose children the board asked for, by page or in a batch. */
const paged = () => new Set(calls.flatMap((c) => {
  if (c.method === 'getChildrenWithEdges') return [JSON.parse(c.args)[0] as string]
  if (c.method === 'getChildrenBatch') return (JSON.parse(c.args)[0] as Array<{ urn: string }>).map((p) => p.urn)
  return []
}))
/** d:0 and its first system open: the system's applications stand at the cap. */
async function toTheCap() {
  await mount({ draft: false })
  await openDomain('d:0')
  await act(async () => { fireEvent.click(chevronOf(SYSTEM)) })
  await waitFor(() => expect(nodeEl(APP)).not.toBeNull())
  await settled()
}

describe('a container at the depth cap', () => {
  it('is drawn closed, and its pill focuses inside it instead of opening it', async () => {
    await toTheCap()
    const pill = chevronOf(APP)
    expect(pill.getAttribute('aria-expanded')).toBe('false')
    // Named with what it does, then the count it shows.
    expect(pill.getAttribute('aria-label')).toMatch(/^Focus inside .+ to open it, \d[\d,]* \S+$/)
    await act(async () => { fireEvent.click(pill) })
    await waitFor(() => expect(explorerOf().getState().scope).toEqual(['d:0', SYSTEM, APP]))
    expect(explorerOf().getState().expanded.has(APP)).toBe(false)
  })

  it('is left closed by Open level, which loads nothing for it', async () => {
    await toTheCap()
    await act(async () => { fireEvent.contextMenu(nodeEl(SYSTEM)!) })
    await act(async () => { fireEvent.click(await screen.findByText('Open the next level inside')) })
    await settled()
    expect([...explorerOf().getState().expanded].filter((id) => id.startsWith(`${SYSTEM}/`))).toEqual([])
    expect([...paged()].filter((id) => id.startsWith(`${SYSTEM}/`))).toEqual([])
  })
})
