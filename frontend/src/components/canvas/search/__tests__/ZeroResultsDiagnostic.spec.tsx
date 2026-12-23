/**
 * Zero results, in the user's words.
 *
 * The card used to open on ontology diagnostics — edge-type flags,
 * root-URN clamps, compiled Cypher. All true, none of it actionable by
 * the person who typed a word and got nothing. The lead now says what
 * was looked for and offers the ways to match it that find more; the
 * engine-level causes move under "Technical details".
 */
import { render, screen, fireEvent } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import type { QuickMatch } from '@/components/canvas/search/session/quickPredicate'
import { ProviderOverride } from '@/providers/GraphProviderContext'
import { RemoteGraphProvider } from '@/providers/RemoteGraphProvider'
import type { SearchQuery, SearchResultPage } from '@/types/search'

import { ZeroResultsDiagnostic } from '../ZeroResultsDiagnostic'


const EMPTY: SearchResultPage = {
    hits: [], candidateCount: 0, truncated: false,
    deadlineExceeded: false, cacheHit: false, elapsedMs: 3,
} as SearchResultPage

const QUERY = {
    predicate: {
        kind: 'text', target: 'any', match: 'substring', value: 'custmer',
    },
    options: {},
} as unknown as SearchQuery

function renderCard(onSwitchMatch?: (m: QuickMatch) => void, result: SearchResultPage = EMPTY,
    query: SearchQuery = QUERY) {
    const provider = Object.create(RemoteGraphProvider.prototype) as RemoteGraphProvider
    render(
        <ProviderOverride value={{
            provider, isLoading: false, error: null, scopeKind: 'ready',
            workspaceId: 'ws', dataSourceId: null,
            providerReady: true, providerVersion: 1,
        } as never}>
            <ZeroResultsDiagnostic
                result={result}
                query={query}
                viewId="view-1"
                onSwitchMatch={onSwitchMatch}
            />
        </ProviderOverride>,
    )
}


describe('ZeroResultsDiagnostic', () => {
    it('leads with what was searched for, in business language', () => {
        renderCard()

        expect(screen.getByText(/Nothing in this view contains/)).toBeInTheDocument()
        expect(screen.getByText(/custmer/)).toBeInTheDocument()
    })

    it('offers the ways to match that find more, one click each — never a narrower one', () => {
        const onSwitchMatch = vi.fn()
        renderCard(onSwitchMatch, EMPTY, { ...QUERY, predicate: { ...QUERY.predicate, match: 'exact' } } as SearchQuery)

        expect(screen.getByText(/Nothing in this view is exactly/)).toBeInTheDocument()
        fireEvent.click(screen.getByRole('button', { name: 'Starts with' }))
        expect(onSwitchMatch).toHaveBeenCalledWith('prefix')
        expect(screen.getByRole('button', { name: 'Contains' })).toBeInTheDocument()
    })

    it('offers no other match when the word was already matched anywhere', () => {
        renderCard(vi.fn())

        expect(screen.queryByRole('button', { name: 'Starts with' })).not.toBeInTheDocument()
        expect(screen.queryByRole('button', { name: 'Is exactly' })).not.toBeInTheDocument()
    })

    it('keeps the engine-level causes behind Technical details', () => {
        renderCard()

        expect(screen.getByRole('button', { name: /Technical details/ }))
            .toHaveAttribute('aria-expanded', 'false')
        expect(screen.queryByText(/No node matched your conditions/))
            .not.toBeInTheDocument()

        fireEvent.click(screen.getByRole('button', { name: /Technical details/ }))

        expect(screen.getByText(/No node matched your conditions/)).toBeInTheDocument()
    })
})


describe('ZeroResultsDiagnostic — a search by words', () => {
    function byWords(value: string): SearchQuery {
        return { ...QUERY, predicate: { kind: 'text', target: 'name', match: 'fulltext', value } } as SearchQuery
    }

    it('says what it looked for, and offers Contains for one word', () => {
        const onSwitchMatch = vi.fn()
        renderCard(onSwitchMatch, EMPTY, byWords('ledg'))

        expect(screen.getByText(/Nothing in this view has words starting with/)).toBeInTheDocument()
        fireEvent.click(screen.getByRole('button', { name: 'Contains' }))
        expect(onSwitchMatch).toHaveBeenCalledWith('substring')
    })

    // Each word is looked for on its own; Contains would look for the text whole,
    // which finds something else, not more.
    it('offers several words no other match', () => {
        renderCard(vi.fn(), EMPTY, byWords('ledg ent'))

        expect(screen.getByText(/Nothing in this view has words starting with/)).toBeInTheDocument()
        expect(screen.queryByRole('button', { name: 'Contains' })).not.toBeInTheDocument()
    })
})


describe('ZeroResultsDiagnostic — a search that ran out of time', () => {
    it('says it timed out instead of claiming nothing matched', () => {
        renderCard(undefined, { ...EMPTY, deadlineExceeded: true } as SearchResultPage)
        expect(screen.getByText(/timed out before it found anything/)).toBeInTheDocument()
        expect(screen.queryByText(/Nothing in this view/)).not.toBeInTheDocument()
    })
})


describe('ZeroResultsDiagnostic — a name that names nothing', () => {
    it('says which name path named no entity, and how paths are spelled', () => {
        renderCard(undefined, { ...EMPTY, scopeDiagnostics: {
            effectiveRootUrns: [], droppedRootUrns: [], lineageEdgeTypes: ['FLOWS_TO'],
            containmentEdgeTypes: ['CONTAINS'], effectiveEntityTypes: [], effectiveMaxDepth: 12, notes: [],
            resolvedRefs: [{ at: '$.refs[0]', ref: 'Contry / UK', count: 0, ambiguous: false }],
        } } as unknown as SearchResultPage)
        expect(screen.getByText(/“Contry \/ UK” names no/)).toBeInTheDocument()
    })
})
