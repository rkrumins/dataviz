/**
 * The Types tab's counts: counted live by the server where it can — in a draft with its own
 * changes on top, shown "≈" where some of them can't be accounted exactly — else the server's
 * statistics, as before. And a large type's entities: listed in the order the server keeps them,
 * a cursor a page, unless searched — by name where the server can't, and the list says which.
 */
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ProviderOverride } from '@/providers/GraphProviderContext'
import type { GraphDataProvider, GraphNode, GraphSchemaStats, NodePage, NodeQuery, TypeCounts } from '@/providers/GraphDataProvider'
import { useSchemaStore } from '@/store/schema'
import { TypesPanel } from '../navigator/TypesPanel'

// Every row of a type's list drawn: jsdom lays nothing out, so the virtual list would draw none.
vi.mock('@tanstack/react-virtual', () => ({
  useVirtualizer: (opts: { count: number }) => ({
    getVirtualItems: () => Array.from({ length: opts.count }, (_, index) => ({ index, key: index, start: index * 32, size: 32 })),
    getTotalSize: () => opts.count * 32,
  }),
}))

const STATS: GraphSchemaStats = {
  totalNodes: 12, totalEdges: 0, edgeTypeStats: [], tagStats: [],
  entityTypeStats: [{ id: 'table', name: 'table', count: 12, sampleNames: [] }],
}

/** A provider that counts live (`live`, or throws it), or can't (`undefined`), with its statistics. */
function provider(live?: TypeCounts | Error) {
  return {
    scopeKey: 'ws:ds:main:v',
    getSchemaStats: vi.fn(async () => STATS),
    ...(live === undefined ? {} : {
      getTypeCounts: vi.fn(async () => { if (live instanceof Error) throw live; return live }),
    }),
    getNodesPage: vi.fn(async () => ({ nodes: [], hasMore: false, nextOffset: 0, totalCount: null })),
  } as unknown as GraphDataProvider & { getSchemaStats: ReturnType<typeof vi.fn> }
}

/** The tab over `p`: its one type's row, once counted. */
async function tableRow(p: GraphDataProvider) {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ProviderOverride value={{ provider: p, isLoading: false, error: null, scopeKind: 'ready' } as never}>
        <TypesPanel />
      </ProviderOverride>
    </QueryClientProvider>,
  )
  const row = await screen.findByRole('listitem')
  await waitFor(() => expect(row.querySelector('[aria-label="Counting"]')).toBeNull())
  return row
}

beforeEach(() => {
  useSchemaStore.setState({
    schema: {
      id: 's', name: 's', version: '1', relationshipTypes: [], globalVisuals: {}, views: [],
      containmentEdgeTypes: ['CONTAINS'], lineageEdgeTypes: [], rootEntityTypes: [],
      entityTypes: [{ id: 'table', name: 'Table', pluralName: 'Tables', description: '', fields: [] }],
    },
  } as never)
})
afterEach(cleanup)

describe('TypesPanel counts', () => {
  it('shows the live count where the server has one, and asks nothing of the statistics', async () => {
    const p = provider({ counts: { table: 40 }, approximate: false })
    expect(await tableRow(p)).toHaveTextContent(/Tables\s*40$/)
    expect(p.getSchemaStats).not.toHaveBeenCalled()
  })

  it.each([
    ['the server can’t count cheaply', { counts: null, approximate: false }],
    ['the live count fails', new Error('busy')],
    ['the provider has no live count', undefined],
  ])('shows the statistics where %s', async (_, live) => {
    const p = provider(live as TypeCounts | Error | undefined)
    expect(await tableRow(p)).toHaveTextContent(/Tables\s*12$/)
  })

  it('marks counts that may be off, in the list and in the open type', async () => {
    const row = await tableRow(provider({ counts: { table: 1240 }, approximate: true }))
    expect(row).toHaveTextContent('≈1,240')
    await act(async () => { fireEvent.click(row) })
    expect(document.querySelector('[data-type-open="table"]')).toHaveTextContent('≈1,240')
  })
})

/** A provider whose type counts `total` tables, answering each page ask with the next of `pages`. */
function paged(total: number, pages: Partial<NodePage>[]) {
  const asked: NodeQuery[] = []
  const p = {
    scopeKey: 'ws:ds:main:v',
    getSchemaStats: vi.fn(async () => STATS),
    getTypeCounts: vi.fn(async () => ({ counts: { table: total }, approximate: false })),
    getNodesPage: vi.fn(async (q: NodeQuery) => {
      asked.push(q)
      return { nodes: [], hasMore: false, nextOffset: 0, ...pages[Math.min(asked.length, pages.length) - 1] }
    }),
  } as unknown as GraphDataProvider
  return { p, asked }
}

const tables = (from: number, n: number) =>
  Array.from({ length: n }, (_, k) => ({ urn: `t:${from + k}`, displayName: `t${from + k}`, entityType: 'table' })) as unknown as GraphNode[]

/** The tab over `p`, its tables opened: their list. */
async function openTables(p: GraphDataProvider) {
  const row = await tableRow(p)
  await act(async () => { fireEvent.click(row) })
  return screen.findByRole('list', { name: 'Tables' })
}

const shown = (list: HTMLElement) => within(list).queryAllByRole('listitem').map((el) => el.getAttribute('data-entity'))

describe('TypesPanel, a large type', () => {
  it('lists one of 25,000 or more as the server keeps it, a cursor a page, and says so', async () => {
    const { p, asked } = paged(40_000, [
      { nodes: tables(0, 2), hasMore: true, nextOffset: 2, nextCursor: 'c1', order: 'stored', totalCount: 40_000 },
      { nodes: tables(2, 2), hasMore: false, nextOffset: 4, nextCursor: null, order: 'stored' },
    ])
    const list = await openTables(p)
    await waitFor(() => expect(shown(list)).toEqual(['t:0', 't:1']))
    expect(asked).toEqual([{ entityTypes: ['table'], order: 'stored', offset: 0, limit: 50 }])
    expect(document.querySelector('[data-type-order="stored"]')).not.toBeNull()
    await act(async () => { fireEvent.click(within(list).getByRole('button', { name: 'Load more' })) })
    await waitFor(() => expect(shown(list)).toEqual(['t:0', 't:1', 't:2', 't:3']))
    expect(asked[1]).toEqual({ entityTypes: ['table'], order: 'stored', cursor: 'c1', offset: 2, limit: 50 })
  })

  it('finds one by name, and lists a smaller type by name', async () => {
    const big = paged(40_000, [{ nodes: tables(0, 2), hasMore: true, nextOffset: 2, nextCursor: 'c1', order: 'stored' }])
    await openTables(big.p)
    await waitFor(() => expect(big.asked).toHaveLength(1))
    fireEvent.change(screen.getByRole('searchbox', { name: 'Find in Tables' }), { target: { value: 't1' } })
    await waitFor(() => expect(big.asked.at(-1)).toEqual({ entityTypes: ['table'], searchQuery: 't1', offset: 0, limit: 50 }))
    cleanup()
    const small = paged(24_999, [{ nodes: tables(0, 2), hasMore: false, nextOffset: 2 }])
    const list = await openTables(small.p)
    await waitFor(() => expect(shown(list)).toEqual(['t:0', 't:1']))
    expect(small.asked).toEqual([{ entityTypes: ['table'], offset: 0, limit: 50 }])
    expect(document.querySelector('[data-type-order]')).toBeNull()
  })

  it('starts the list again when a page comes back by name (a draft’s first change since)', async () => {
    const { p, asked } = paged(40_000, [
      { nodes: tables(0, 2), hasMore: true, nextOffset: 2, nextCursor: 'c1', order: 'stored' },
      { nodes: tables(100, 2), hasMore: true, nextOffset: 4, order: 'name' },
      { nodes: tables(200, 2), hasMore: false, nextOffset: 2, order: 'name' },
    ])
    const list = await openTables(p)
    await waitFor(() => expect(shown(list)).toEqual(['t:0', 't:1']))
    await act(async () => { fireEvent.click(within(list).getByRole('button', { name: 'Load more' })) })
    await waitFor(() => expect(shown(list)).toEqual(['t:200', 't:201']))
    expect(asked.map((q) => q.offset)).toEqual([0, 2, 0])
    expect(document.querySelector('[data-type-order]')).toBeNull()
  })
})
