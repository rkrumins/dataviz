/**
 * A draft too large to list is listed all the same: a page at a time in the order it was saved, each
 * next page from the last one's cursor; with no tree and no discarding (both need the whole list),
 * and its export kept. Searched by text, it says how many it has found so far while it looks on.
 * A window of main past the cap still says it is too large to list.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ChangeListOrigin, ChangeListRow, ChangeListSummary } from '@/services/versioningApiService'

vi.mock('@tanstack/react-virtual', () => ({
  useVirtualizer: (opts: { count: number; getItemKey?: (i: number) => string | number }) => ({
    getVirtualItems: () => Array.from({ length: opts.count }, (_, index) => ({
      index, key: opts.getItemKey ? opts.getItemKey(index) : index, start: index * 54, size: 54,
    })),
    getTotalSize: () => opts.count * 54,
    measureElement: () => undefined,
    scrollToIndex: () => undefined,
  }),
}))
const api = vi.hoisted(() => ({ getChangeEntries: vi.fn(), getChangeEntry: vi.fn(), restoreDraftChanges: vi.fn() }))
vi.mock('@/services/versioningApiService', async (orig) => ({
  ...(await orig<typeof import('@/services/versioningApiService')>()),
  ...api,
}))
vi.mock('@/components/ui/notifications', () => ({ useAppNotifications: () => ({ notify: vi.fn() }) }))

import { ChangeList } from '../ChangeList'

const NONE = { added: 0, modified: 0, removed: 0 }
const tooLarge = { changed: 300_000, limit: 250_000 }
const summary = (origin: ChangeListOrigin): ChangeListSummary => ({
  origin, counts: { ...NONE, added: 300_000 }, entityCounts: { ...NONE, added: 300_000 },
  edgeCounts: NONE, structureCounts: NONE, impact: { Table: 300_000 },
  byType: [{ kind: 'node', type: 'Table', added: 300_000, modified: 0, removed: 0 }],
  total: 300_000, listed: 0, approximate: false, tooLarge, window: null,
})
const row = (entityId: string, name: string): ChangeListRow => ({
  entityId, kind: 'node', status: 'added', type: 'Table', structural: false, displayName: name,
})
const page = (entries: ChangeListRow[], cursor: string | null, total: number | null = 300_000) => ({
  entries, total, offset: 0, limit: 100, hasMore: cursor !== null, cursor, order: 'saved' as const, tooLarge,
})

beforeEach(() => {
  Object.values(api).forEach((f) => f.mockReset())
})

function renderList(origin: ChangeListOrigin = { branchId: 'br_1' }) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<QueryClientProvider client={qc}>
    <ChangeList wsId="ws1" graphId="g1" origin={origin} summary={summary(origin)} restore={{ branchId: 'br_1' }} />
  </QueryClientProvider>)
}

describe('ChangeList — a draft too large to list', () => {
  it('pages through it from each page’s cursor, in saved order, with no tree or discarding', async () => {
    api.getChangeEntries
      .mockResolvedValueOnce(page([row('T1', 'Orders'), row('T2', 'Sales')], 'T2'))
      .mockResolvedValueOnce(page([row('T3', 'Refunds')], null))
    renderList()
    expect(await screen.findByText('Refunds')).toBeInTheDocument()
    expect(api.getChangeEntries.mock.calls.map((c) => c[4])).toEqual([{ offset: 0 }, { cursor: 'T2' }])
    expect(screen.getByText(/300,000 entities/)).toBeInTheDocument()
    expect(screen.getByText(/in the order they were saved/)).toBeInTheDocument()
    expect(screen.queryByText(/more than a list here shows/)).toBeNull()
    expect(screen.queryByRole('radio', { name: /Hierarchy/ })).toBeNull()
    expect(screen.queryByRole('button', { name: /^Discard the change to/ })).toBeNull()
  })

  it('searched by text, says what it has found so far while it looks on', async () => {
    let finish: (v: unknown) => void = () => {}
    api.getChangeEntries
      .mockResolvedValueOnce(page([row('T1', 'Orders')], null))         // the list, unsearched
      .mockResolvedValueOnce(page([], 'T50000', null))                    // a stretch with no match
      .mockResolvedValueOnce(page([row('T50001', 'Orders EU')], 'T60000', null))
      .mockReturnValueOnce(new Promise((resolve) => { finish = resolve }))
    renderList()
    await screen.findByText('Orders')
    fireEvent.change(screen.getByPlaceholderText('Search by name, urn or type…'), { target: { value: 'orders' } })
    expect(await screen.findByText(/1 matching so far · searching…/)).toBeInTheDocument()
    finish(page([], null, null))
    await waitFor(() => expect(screen.getByText(/1 matching so far/)).not.toHaveTextContent('searching'))
    expect(api.getChangeEntries.mock.calls.slice(1).map((c) => [c[3].q, c[4]])).toEqual([
      ['orders', { offset: 0 }], ['orders', { cursor: 'T50000' }], ['orders', { cursor: 'T60000' }],
    ])
  })

  it('a window of main past the cap is still too large to list', async () => {
    renderList({ fromSeq: 1, toSeq: 9 })
    expect(await screen.findByText(/more than a list here shows/)).toBeInTheDocument()
    expect(api.getChangeEntries).not.toHaveBeenCalled()
  })
})
