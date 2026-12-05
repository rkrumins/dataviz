/**
 * The board's drawing budget, R5.4: room goes to the top of the board, then to open containers in
 * the order they were opened; one short of it draws what fits and a tile saying the board is full.
 * Show more and Load more take only what is left, a restored board loads only what has room, a
 * go-to keeps its step beside what a full container draws — and Open level, paused at a
 * checkpoint, is not busy: the lead may start afresh, and a container's menu resumes the run.
 */
import 'fake-indexeddb/auto'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { useNotificationStore } from '@/components/ui/notifications'
import { childrenOf, nameOf } from '@/harness/graphFixtures'
import { useExplorerTopLevelFeed } from '@/store/graphExplorer'
import { revealNodeOnCanvas } from '@/store/canvasReveal'
import type { VisibleModelInput } from '../model/visibleModel'
import { sanitizeArrangement, writeMine } from '../state/arrangement'
import type { ExplorerStore } from '../state/explorerStore'
import { calls, chevronOf, mount, nodeEl, resetBoard, settled, shape } from './boardEditKit'

// The board's own budget made small enough to fill here (it draws 4,000); none: the board's.
const budget = vi.hoisted(() => ({ drawMax: 0 }))
vi.mock('../model/visibleModel', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../model/visibleModel')>()
  return {
    ...actual,
    buildVisibleTree: (input: VisibleModelInput) =>
      actual.buildVisibleTree(input.drawMax != null && budget.drawMax > 0 ? { ...input, drawMax: budget.drawMax } : input),
  }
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
/** The explorer store the board on screen reads: the first made (saving makes others to compare). */
const explorerOf = () => made.explorers[0] as ExplorerStore

beforeEach(() => {
  vi.useRealTimers()
  localStorage.clear()
  useNotificationStore.setState({ notifications: [] } as never)
  budget.drawMax = 0
  made.explorers.length = 0
})
afterEach(resetBoard)

const BOARD_FULL = 'The board is full — focus inside, or close something'
/** Domains of 30 systems, each holding one of everything below. */
const WIDE = { domains: 2, systems: 30, applications: 1, containers: 1, nested: 1, tables: 1, columns: 1, hugeEvery: 1_000_000 }

const notices = () => useNotificationStore.getState().notifications.map((n) => n.message)
const ids = () => [...document.querySelectorAll<HTMLElement>('.react-flow__node')].map((n) => n.dataset.id!)
/** The children a container draws: its entities (no tile, no skeletons). */
const kidsOf = (id: string) => ids().filter((k) => k.startsWith(`${id}/`) && k.split('/').length === id.split('/').length + 1)
const tileOf = (owner: string) => nodeEl(`more:${owner}`)?.querySelector<HTMLButtonElement>('.gx-more') ?? null
const fullTile = (owner: string) => tileOf(owner)?.hasAttribute('data-full') ?? false
const open = async (id: string) => {
  await act(async () => { fireEvent.click(chevronOf(id)) })
  await settled()
}
/** Every container whose children the board asked for, by page or in a batch. */
const paged = () => new Set(calls.flatMap((c) => {
  if (c.method === 'getChildrenWithEdges') return [JSON.parse(c.args)[0] as string]
  if (c.method === 'getChildrenBatch') return (JSON.parse(c.args)[0] as Array<{ urn: string }>).map((p) => p.urn)
  return []
}))
/** Right-click a card, and the menu's rows. */
const menuOn = async (id: string) => {
  await act(async () => { fireEvent.contextMenu(nodeEl(id)!) })
  await screen.findByText('View details')
}
const choose = async (label: string) => {
  const el = await screen.findByText(label)
  await act(async () => { fireEvent.click(el) })
}

describe('the board’s drawing budget', () => {
  it('gives room in the order containers were opened: one past it draws what fits and says the board is full; Show more is refused; closing gives it back', async () => {
    // 2 at the top and the top's tile held back: 17 left.
    budget.drawMax = 20
    await mount({ draft: false, more: WIDE })
    await open('d:0')
    await waitFor(() => expect(kidsOf('d:0')).toHaveLength(12))
    expect(fullTile('d:0')).toBe(false)
    // Its window and its tile took 13: what is left fits three of the next one's and its tile.
    await open('d:1')
    await waitFor(() => expect(kidsOf('d:1')).toHaveLength(3))
    expect(fullTile('d:1')).toBe(true)
    expect(tileOf('d:1')).toHaveAccessibleName('Showing 3 of 30 — the board is full: focus inside to see them all')
    expect(nodeEl('more:d:1')).toHaveTextContent('The board is full · Focus inside')
    expect(kidsOf('d:0')).toHaveLength(12)
    // Show more where the board has no room for it: refused, said, and nothing moves.
    await act(async () => { fireEvent.click(tileOf('d:0')!) })
    expect(notices()).toContain(BOARD_FULL)
    expect(explorerOf().getState().windows['d:0']).toBeUndefined()
    expect(kidsOf('d:0')).toHaveLength(12)
    // Closing the first gives its room to the next.
    await open('d:0')
    await waitFor(() => expect(kidsOf('d:1')).toHaveLength(12))
    expect(fullTile('d:1')).toBe(false)
  }, 30000)

  it('says the board is full in the Tree’s decks and among the Flow’s cards too', async () => {
    budget.drawMax = 20
    await mount({ draft: false, more: WIDE })
    await open('d:0')
    await open('d:1')
    await waitFor(() => expect(kidsOf('d:1')).toHaveLength(3))
    await act(async () => { fireEvent.click(screen.getByRole('radio', { name: 'Tree' })) })
    await waitFor(() => expect(nodeEl('deck:d:1')).not.toBeNull())
    expect(nodeEl('deck:d:1')!.querySelector('.gx-deck')).toHaveAttribute('data-full')
    expect(nodeEl('deck:d:1')).toHaveTextContent('the board is full')
    expect(nodeEl('deck:d:0')!.querySelector('.gx-deck')).not.toHaveAttribute('data-full')
    await act(async () => { fireEvent.click(screen.getByRole('radio', { name: 'Flow' })) })
    await waitFor(() => expect(fullTile('d:1')).toBe(true))
    expect(kidsOf('d:1')).toHaveLength(3)
    expect(fullTile('d:0')).toBe(false)
  }, 30000)

  it('loads more at the top only into room the board has: past it, refused with a notice', async () => {
    // 200 drawn of 250 at the top: 29 left, short of the 50 a Load more would bring.
    budget.drawMax = 230
    await mount({ draft: false, more: { ...WIDE, domains: 200 } })
    await act(async () => { useExplorerTopLevelFeed.getState().set({ hasMore: true, total: 250, cursor: 'next' }) })
    await waitFor(() => expect(tileOf('__top__')).toHaveAccessibleName('Load more top-level entities'))
    await act(async () => { fireEvent.click(tileOf('__top__')!) })
    expect(notices()).toContain(BOARD_FULL)
    await settled()
    expect(calls.filter((c) => c.method === 'getTopLevelNodes')).toHaveLength(0)
  }, 30000)

  it('counts the top’s cards it has no room for on its tile, which opens the search', async () => {
    budget.drawMax = 150
    await mount({ draft: false, more: { ...WIDE, domains: 200 } })
    await act(async () => { useExplorerTopLevelFeed.getState().set({ hasMore: true, total: 250, cursor: 'next' }) })
    // 149 drawn: the tile stands for the 51 it had no room for and the 50 not loaded.
    await waitFor(() => expect(fullTile('__top__')).toBe(true))
    expect(ids().filter((id) => !id.includes('/') && !id.startsWith('more:'))).toHaveLength(149)
    expect(tileOf('__top__')).toHaveAccessibleName('101 top-level entities not shown — the board is full: search to find one')
    await act(async () => { fireEvent.click(tileOf('__top__')!) })
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('combobox', { name: 'Search this view' })))
    expect(calls.filter((c) => c.method === 'getTopLevelNodes')).toHaveLength(0)
  }, 30000)

  it('restores 420 open containers loading only those with room: the rest draw a tile saying the board is full', async () => {
    const domains = Array.from({ length: 20 }, (_, d) => `d:${d}`)
    const systems = domains.flatMap((d) => Array.from({ length: 20 }, (_, s) => `${d}/s:${s}`))
    writeMine(null, 'v1', sanitizeArrangement({ v: 1, expanded: [...domains, ...systems] })!)
    budget.drawMax = 60
    await mount({ draft: false, more: { ...WIDE, domains: 20, systems: 20 } })
    // 20 at the top, then 13 for each of the first three domains opened: no room for the rest.
    await waitFor(() => expect(kidsOf('d:2')).toHaveLength(12), { timeout: 10000 })
    await settled()
    expect([...paged()].sort()).toEqual(['d:0', 'd:1', 'd:2'])
    for (const d of domains.slice(3)) {
      expect(fullTile(d)).toBe(true)
      expect(kidsOf(d)).toHaveLength(0)
    }
    // Past the budget only the tiles of open containers it had no room for.
    const empty = ids().filter((id) => id.startsWith('more:') && fullTile(id.slice(5)) && kidsOf(id.slice(5)).length === 0)
    expect(ids().length).toBeLessThanOrEqual(60 + empty.length)
    expect(document.querySelectorAll('.gx-skeleton')).toHaveLength(0)
  }, 30000)

  it('keeps a go-to’s step beside what a container short of room draws, widening nothing', async () => {
    budget.drawMax = 20
    await mount({ draft: false, more: WIDE })
    await open('d:0')
    await open('d:1')
    await waitFor(() => expect(kidsOf('d:1')).toHaveLength(3))
    // The last of d:1's systems by name: past the three it has room for.
    const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' })
    const target = [...childrenOf('d:1', { ...shape, ...WIDE })].sort((a, b) => collator.compare(nameOf(a), nameOf(b))).at(-1)!
    expect(nodeEl(target)).toBeNull()
    await act(async () => { revealNodeOnCanvas(target) })
    await waitFor(() => expect(nodeEl(target)).not.toBeNull(), { timeout: 8000 })
    expect(kidsOf('d:1')).toHaveLength(4)
    expect(explorerOf().getState().windows['d:1']).toBeUndefined()
    expect(kidsOf('d:0')).toHaveLength(12)
  }, 30000)
})

describe('Open level at a checkpoint', () => {
  it('is not busy while paused, and a container’s menu offers the paused run’s choices where Open level was', async () => {
    // 30 systems of 100 applications: the first 20 opened make a checkpoint's 2,000.
    await mount({ draft: false, more: { ...WIDE, domains: 1, applications: 100 } })
    await open('d:0')
    // Open level opens what is drawn: all thirty.
    await act(async () => { fireEvent.click(tileOf('d:0')!) })
    await waitFor(() => expect(kidsOf('d:0')).toHaveLength(30))
    await menuOn('d:0')
    await choose('Open the next level inside')
    await waitFor(() => expect(useNotificationStore.getState().notifications.some((n) => (n as { paused?: boolean }).paused)).toBe(true), { timeout: 15000 })
    const opened = () => [...explorerOf().getState().expanded].filter((id) => id.startsWith('d:0/s:')).length
    expect(opened()).toBe(20)
    expect(screen.getByRole('button', { name: /Open level/ })).toBeEnabled()
    // The menu offers the paused run's choices where Open level was.
    await menuOn('d:0')
    expect(screen.getByText('Load 2,000 more')).toBeInTheDocument()
    expect(screen.getByText('Stop here')).toBeInTheDocument()
    expect(screen.queryByText('Open the next level inside')).toBeNull()
    await choose('Load 2,000 more')
    await waitFor(() => expect(opened()).toBe(30), { timeout: 15000 })
    await settled()
    await menuOn('d:0')
    expect(screen.getByText('Open the next level inside')).toBeInTheDocument()
  }, 60000)
})
