/**
 * The Types tab's counts: counted live by the server where it can — in a draft with its own
 * changes on top, shown "≈" where some of them can't be accounted exactly — else the server's
 * statistics, as before.
 */
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ProviderOverride } from '@/providers/GraphProviderContext'
import type { GraphDataProvider, GraphSchemaStats, TypeCounts } from '@/providers/GraphDataProvider'
import { useSchemaStore } from '@/store/schema'
import { TypesPanel } from '../navigator/TypesPanel'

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
