/**
 * A search answered by name while the graph loads.
 *
 * While FalkorDB loads a published graph (or can't serve the one a large
 * draft is over), the server answers the search box's own search from the
 * names Postgres holds: a page of hits, complete, whose count is a floor
 * no larger than the hits it has sent, with a note saying what isn't
 * searched. The panel shows the hits, "at least" and the note, and asks
 * for no counts of those matches: counts wait for FalkorDB (they answer 503
 * while it catches up, and the panel asks again), so a count of the matches
 * would spin until the graph has loaded.
 */
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { ProviderOverride } from '@/providers/GraphProviderContext'
import { RemoteGraphProvider } from '@/providers/RemoteGraphProvider'
import type { PanelView } from '@/hooks/useAdvancedSearch'
import { stubAdvanced } from '@/test/stubSearchSession'

import { SearchMapPanel } from '../SearchMapPanel'


const NOTE = 'While this graph loads, search finds names that start with your text, and exact '
    + 'names. Matches inside names, descriptions and properties come back once it has loaded.'

const HITS = [
    {
        node: { urn: 'a', displayName: 'orders', entityType: 'table', properties: {} },
        ancestorPath: [{ urn: 's', displayName: 'sales', entityType: 'schema' }],
    },
    {
        node: { urn: 'b', displayName: 'Orders archive', entityType: 'table', properties: {} },
        ancestorPath: [],
    },
]

function byName(more: Record<string, unknown> = {}): PanelView {
    return {
        kind: 'results',
        query: {
            predicate: { kind: 'text', target: 'any', value: 'orders', match: 'substring' },
            scope: { viewId: 'view-1' },
            options: { aggregations: [{ by: 'ancestor', maxBuckets: 20000 }] },
        },
        result: {
            hits: HITS, status: 'complete', countStatus: 'lowerBound', candidateCount: HITS.length,
            truncated: false, deadlineExceeded: false, cacheHit: false, elapsedMs: 4,
            scopeDiagnostics: { notes: [NOTE], effectiveRootUrns: [], effectiveMaxDepth: 12 },
            ...more,
        },
        elapsedMs: 4,
    } as unknown as PanelView
}

function renderPanel(view: PanelView) {
    const provider = Object.create(RemoteGraphProvider.prototype) as RemoteGraphProvider
    const searchCounts = vi.fn(() => new Promise(() => {}))
    Object.assign(provider, { searchCounts })
    render(
        <ProviderOverride value={{
            provider, isLoading: false, error: null, scopeKind: 'ready',
            workspaceId: 'ws', dataSourceId: null,
            providerReady: true, providerVersion: 1,
        } as never}>
            <SearchMapPanel open onClose={vi.fn()} viewId="view-1" session={stubAdvanced({ view })} />
        </ProviderOverride>,
        { wrapper: MemoryRouter },
    )
    return { searchCounts }
}


describe('SearchMapPanel — a search answered by name while the graph loads', () => {
    afterEach(() => { vi.useRealTimers() })

    it('shows the hits, "at least", and the note saying what isn\'t searched', () => {
        renderPanel(byName())

        expect(screen.getByText('orders')).toBeInTheDocument()
        expect(screen.getByText('Orders archive')).toBeInTheDocument()
        expect(screen.getByText('at least')).toBeInTheDocument()
        expect(screen.getByRole('status')).toHaveTextContent(NOTE)
    })

    it('asks for no counts of its matches, which would wait for the graph to load', () => {
        vi.useFakeTimers()
        const { searchCounts } = renderPanel(byName())

        vi.advanceTimersByTime(5000)
        // The recipes' counts are asked for whatever the results; a count of
        // the matches (by type) carries the search's own text.
        const counted = searchCounts.mock.calls.flatMap(
            (call: unknown[]) => (call[0] as { items: { predicate: unknown }[] }).items)
        expect(JSON.stringify(counted)).not.toContain('"orders"')
    })

    it('offers the next page when there is one', () => {
        renderPanel(byName({ cursor: 'next' }))

        expect(screen.getByRole('button', { name: /load more/i })).toBeInTheDocument()
    })
})
