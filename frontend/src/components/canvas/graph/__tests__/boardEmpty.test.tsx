/**
 * The board's empty states, R4.4 — the board is empty only once the view's load came back with
 * nothing: a load that failed is the router's overlay to tell, never an empty board. A blank
 * (hand-built) model opens on the Context View's "Start building" (which opens a draft) and, in its
 * draft, on "Add your first entity" (the builder), with its first steps in the board's dock.
 */
import 'fake-indexeddb/auto'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ensureDraftOpen } from '@/features/versioning/model/ensureDraftOpen'
import { useHierarchyBuilderStore } from '@/components/canvas/create/hierarchyBuilderStore'
import { useAuthStore } from '@/store/auth'
import { mount, resetBoard, settled } from './boardEditKit'

// The real one, watched: the board's "Start building" must ask for a draft through it.
vi.mock('@/features/versioning/model/ensureDraftOpen', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/features/versioning/model/ensureDraftOpen')>()
  return { ...actual, ensureDraftOpen: vi.fn(actual.ensureDraftOpen) }
})

/** No domains: the load comes back with nothing. */
const EMPTY = { domains: 0 }
/** The server says the view's graph is a hand-built model. */
const BLANK = { kind: 'blank' }
const manager = (yes: boolean) => useAuthStore.setState({
  permissions: { sid: 't', global: [], ws: yes ? { ws: ['workspace:datasource:manage'] } : {} }, permissionsStatus: 'ready',
} as never)
const dock = () => document.querySelector<HTMLElement>('[data-board-dock]')!
/** Long enough for anything the board would draw to be drawn. */
const aMoment = () => act(async () => { await new Promise((r) => setTimeout(r, 50)) })

beforeEach(() => {
  localStorage.clear()
  manager(true)
  vi.mocked(ensureDraftOpen).mockClear()
})
afterEach(() => {
  manager(false)
  useHierarchyBuilderStore.getState().close()
  resetBoard()
})

describe('the empty board', () => {
  it('says so once the load came back with nothing', async () => {
    await mount({ draft: false, more: EMPTY })
    expect(await screen.findByRole('heading', { name: 'Start your model' })).toBeInTheDocument()
  })

  it('says nothing over a load that failed — the router’s overlay tells that', async () => {
    await mount({ draft: false, more: EMPTY, status: 'unavailable' })
    await aMoment()
    expect(screen.queryByRole('heading', { name: 'Start your model' })).toBeNull()
    expect(screen.queryByRole('heading', { name: /empty/ })).toBeNull()
  })

  it('says nothing while the load is still warming up', async () => {
    await mount({ draft: false, more: EMPTY, status: 'warming' })
    await aMoment()
    expect(screen.queryByRole('heading', { name: 'Start your model' })).toBeNull()
  })

  it('is not empty with cards on it', async () => {
    await mount({ draft: false })
    await settled()
    expect(screen.queryByRole('heading', { name: 'Start your model' })).toBeNull()
  }, 15000)
})

describe('a blank model', () => {
  it('opens on “Start building”, which asks for a draft', async () => {
    await mount({ draft: false, more: EMPTY, resolve: BLANK })
    expect(await screen.findByRole('heading', { name: 'Start building Estate' })).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'Start your model' })).toBeNull()
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: /Start building/ })) })
    expect(ensureDraftOpen).toHaveBeenCalledTimes(1)
    // Its first steps belong to its draft.
    expect(within(dock()).queryByText('First steps')).toBeNull()
  })

  it('tells a reader who may not build that it is empty, with nothing to press', async () => {
    manager(false)
    await mount({ draft: false, more: EMPTY, resolve: BLANK })
    expect(await screen.findByRole('heading', { name: 'Estate is empty' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Start building|Add your first entity/ })).toBeNull()
  })

  it('in its draft: “Add your first entity” opens the builder, and its first steps sit in the dock', async () => {
    await mount({ draft: true, more: EMPTY, resolve: BLANK })
    await screen.findByRole('heading', { name: 'Start building Estate' })
    const steps = await within(dock()).findByText('First steps')
    expect(within(dock()).getByText('0 of 4 done')).toBeInTheDocument()
    // In the dock's column, not over the map's corner.
    expect(steps.closest('.absolute')).toBeNull()
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: /Add your first entity/ })) })
    await waitFor(() => expect(useHierarchyBuilderStore.getState().isOpen).toBe(true))
  })

  it('keeps its first steps while it has cards', async () => {
    await mount({ draft: true, resolve: BLANK })
    expect(await within(dock()).findByText('First steps')).toBeInTheDocument()
    expect(within(dock()).getByText('1 of 4 done')).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: /Start building/ })).toBeNull()
  }, 15000)

  it('a model that is not blank has no first steps, in a draft too', async () => {
    await mount({ draft: true })
    await settled()
    expect(within(dock()).queryByText('First steps')).toBeNull()
  }, 15000)
})
