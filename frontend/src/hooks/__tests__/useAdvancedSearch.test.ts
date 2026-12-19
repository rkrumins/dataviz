/**
 * useAdvancedSearch — what a run publishes to the search store.
 *
 * The contract under test is the container badge ("N matches inside"):
 * it must read the server's aggregation, which counts the WHOLE
 * candidate set, not the ancestor paths of the hits that happen to be
 * on the current page. The two are trivially told apart — one hit whose
 * path names container `A` rolls up to 1; the bucket says 42.
 *
 * The same must hold after `loadMore`: page 2 carries no aggregates
 * (the follow-up asks for rows only), so the counts have to be
 * recomputed from the MERGED result, which retains page 1's.
 */
import { renderHook, act, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'

import { RemoteGraphProvider } from '@/providers/RemoteGraphProvider'
import { recordEvent } from '@/services/telemetryService'
import { useCanvasStore, type LineageNode } from '@/store/canvas'
import { type DraftSource, useSearchStore } from '@/store/searchStore'
import type {
    Predicate,
    SearchAggregateBucket,
    SearchResultPage,
} from '@/types/search'

import { EDITOR_MODE_KEY } from '@/components/canvas/search/panel/builderMode'
import { SEARCH_OPTIONS } from '@/components/canvas/search/searchOptions'
import { buildSearchRequest } from '@/components/canvas/search/searchRequest'

import { PROGRESS_WAIT_MS, pollDelayMs, useAdvancedSearch } from '../useAdvancedSearch'

vi.mock('@/providers/GraphProviderContext', () => ({
    useGraphProvider: () => provider,
}))
vi.mock('@/services/telemetryService', () => ({ recordEvent: vi.fn() }))

const searchAdvanced = vi.fn()
const searchAncestorCounts = vi.fn()
// The live API's provider, its search calls stubbed. (The hook asks a
// provider for the calls, not its class: see "any provider that searches".)
let provider: RemoteGraphProvider

const PREDICATE: Predicate = {
    kind: 'group',
    op: 'and',
    children: [{ kind: 'text', target: 'any', match: 'substring', value: 'cust' }],
}

/** One hit inside container `A` — the single-hit rollup the aggregation
 *  has to beat. */
const HIT = {
    node: {
        urn: 'hit-1', displayName: 'customer_id',
        entityType: 'column', properties: {},
    },
    ancestorPath: [{ urn: 'A', displayName: 'A', entityType: 'table' }],
}

const BUCKET: SearchAggregateBucket = {
    ancestorUrn: 'A',
    ancestorDisplayName: 'A',
    ancestorEntityType: 'table',
    ancestorDepthFromScopeRoot: 0,
    matchCount: 42,
    sampleHits: [],
    typeCounts: { column: 42 },
}

function page(over: Partial<SearchResultPage>): SearchResultPage {
    return {
        elapsedMs: 1, candidateCount: 42, truncated: false,
        deadlineExceeded: false, cacheHit: false,
        ...over,
    } as SearchResultPage
}

/** A top-level container on the canvas: no containment edge points at
 *  it, so the old client-side hint would have called it a view root. */
function canvasNode(urn: string): LineageNode {
    return {
        id: urn,
        position: { x: 0, y: 0 },
        data: { label: urn, urn, type: 'table' },
    }
}

/** The scope the hook stamped onto the Nth request. */
function scopeOf(callIndex: number): Record<string, unknown> {
    return searchAdvanced.mock.calls[callIndex][0].scope
}

beforeEach(() => {
    searchAdvanced.mockReset()
    searchAncestorCounts.mockReset()
    useSearchStore.getState().clear()
    // `clear()` deliberately keeps the user's scope mode, so reset it here.
    useSearchStore.getState().setScopeMode('view')
    useCanvasStore.setState({ nodes: [], edges: [] })
    provider = Object.assign(
        Object.create(RemoteGraphProvider.prototype),
        { searchAdvanced, searchAncestorCounts },
    ) as RemoteGraphProvider
})


describe('useAdvancedSearch — exact ancestor counts from the aggregation', () => {
    it('publishes the bucket count, not the page-derived rollup', async () => {
        searchAdvanced.mockResolvedValue(page({
            hits: [HIT], aggregates: [[BUCKET]],
        }))

        const { result } = renderHook(() => useAdvancedSearch('view-1'))
        await act(async () => {
            await result.current.runPredicate(PREDICATE, SEARCH_OPTIONS)
        })

        const s = useSearchStore.getState()
        expect(s.ancestorMatchCounts.get('A')).toBe(42)
        expect(s.ancestorMatchTypeBreakdowns.get('A')?.get('column')).toBe(42)
    })

    it('keeps the exact count after loadMore, whose page has no aggregates', async () => {
        searchAdvanced.mockResolvedValueOnce(page({
            hits: [HIT], aggregates: [[BUCKET]], cursor: 'cursor-1',
        }))
        searchAdvanced.mockResolvedValueOnce(page({
            hits: [{
                node: {
                    urn: 'hit-2', displayName: 'customer_name',
                    entityType: 'column', properties: {},
                },
                ancestorPath: [{ urn: 'A', displayName: 'A', entityType: 'table' }],
            }],
        }))

        const { result } = renderHook(() => useAdvancedSearch('view-1'))
        await act(async () => {
            await result.current.runPredicate(PREDICATE, SEARCH_OPTIONS)
        })
        await act(async () => {
            await result.current.loadMore()
        })

        expect(searchAdvanced).toHaveBeenCalledTimes(2)
        expect(useSearchStore.getState().matchUrnSet.has('hit-2')).toBe(true)
        expect(useSearchStore.getState().ancestorMatchCounts.get('A')).toBe(42)
    })

    it('says why a later page failed, keeps the result, and clears once it loads', async () => {
        searchAdvanced.mockResolvedValueOnce(page({ hits: [HIT], cursor: 'cursor-1' }))
        searchAdvanced.mockRejectedValueOnce(new Error(
            'API Error 503: {"detail":{"code":"PROVIDER_UNAVAILABLE",'
            + '"reason":"the graph store for this provider is not answering; retrying automatically"}}'))
        searchAdvanced.mockResolvedValueOnce(page({
            hits: [{ ...HIT, node: { ...HIT.node, urn: 'hit-2' } }],
        }))

        const { result } = renderHook(() => useAdvancedSearch('view-1'))
        await act(async () => {
            await result.current.runPredicate(PREDICATE, SEARCH_OPTIONS)
        })
        expect(result.current.loadMoreError).toBeNull()
        await act(async () => {
            await result.current.loadMore()
        })
        expect(result.current.loadMoreError).toBe(
            'The graph store for this provider is not answering; retrying automatically.')
        const view = result.current.view
        expect(view.kind === 'results' && view.result.hits?.map((h) => h.node.urn)).toEqual(['hit-1'])

        await act(async () => {
            await result.current.loadMore()
        })
        expect(result.current.loadMoreError).toBeNull()
        const after = result.current.view
        expect(after.kind === 'results' && after.result.hits?.map((h) => h.node.urn))
            .toEqual(['hit-1', 'hit-2'])
    })

    it('falls back to the path rollup when the run asked for no aggregation', async () => {
        searchAdvanced.mockResolvedValue(page({ hits: [HIT] }))

        const { result } = renderHook(() => useAdvancedSearch('view-1'))
        await act(async () => {
            await result.current.runPredicate(PREDICATE, { results: 'hits' })
        })

        expect(useSearchStore.getState().ancestorMatchCounts.get('A')).toBe(1)
    })

    it('no longer treats a plain `parent` facet as ancestor counts', async () => {
        searchAdvanced.mockResolvedValue(page({
            hits: [HIT], aggregates: [[BUCKET]],
        }))

        const { result } = renderHook(() => useAdvancedSearch('view-1'))
        await act(async () => {
            await result.current.runPredicate(PREDICATE, {
                ...SEARCH_OPTIONS,
                aggregations: [{ by: 'parent', maxBuckets: 200 }],
            })
        })

        // The facet is 'parent', not 'ancestor', so the bucket's 42 is
        // ignored and the store falls back to the page-derived rollup.
        expect(useSearchStore.getState().ancestorMatchCounts.get('A')).toBe(1)
    })
})


describe('useAdvancedSearch — exact counts for every loaded container', () => {
    // A facet of at most one bucket: A (42) is listed, B is left out.
    const OPTIONS = {
        ...SEARCH_OPTIONS,
        aggregations: [{ by: 'ancestor' as const, maxBuckets: 1, sampleHitsPerBucket: 0 }],
    }

    function container(urn: string): LineageNode {
        return { ...canvasNode(urn), data: { label: urn, urn, type: 'table', childCount: 3 } }
    }

    function finished(over: Partial<SearchResultPage> = {}): SearchResultPage {
        return page({
            hits: [HIT], aggregates: [[BUCKET]], status: 'complete', sessionId: 'sid-1', ...over,
        })
    }

    function counts(entries: Record<string, number>) {
        return {
            status: 'complete',
            counts: Object.fromEntries(Object.entries(entries).map(([urn, count]) => [urn, {
                count, typeCounts: { column: count }, displayName: urn, entityType: 'table',
            }])),
        }
    }

    it('reads the containers a full facet left out from the search session', async () => {
        useCanvasStore.setState({ nodes: [container('A'), container('B'), canvasNode('leaf')] })
        searchAdvanced.mockResolvedValue(finished())
        searchAncestorCounts.mockResolvedValue(counts({ B: 7 }))

        const { result } = renderHook(() => useAdvancedSearch('view-1'))
        await act(async () => {
            await result.current.runPredicate(PREDICATE, OPTIONS)
        })

        await waitFor(() => expect(useSearchStore.getState().ancestorMatchCounts.get('B')).toBe(7))
        const [body] = searchAncestorCounts.mock.calls[0]
        // Only the containers the facet did not list — never a leaf.
        expect(body.urns).toEqual(['B'])
        expect(body.sessionId).toBe('sid-1')
        expect(body.scope.viewId).toBe('view-1')
        expect(useSearchStore.getState().ancestorMatchCounts.get('A')).toBe(42)
        expect(useSearchStore.getState().ancestorMatchTypeBreakdowns.get('B')?.get('column')).toBe(7)
    })

    it('does not ask when the facet already lists every container holding a match', async () => {
        useCanvasStore.setState({ nodes: [container('A'), container('B')] })
        searchAdvanced.mockResolvedValue(finished())

        const { result } = renderHook(() => useAdvancedSearch('view-1'))
        await act(async () => {
            await result.current.runPredicate(PREDICATE, {
                ...OPTIONS, aggregations: [{ by: 'ancestor', maxBuckets: 5 }],
            })
        })
        await new Promise((r) => setTimeout(r, 250))
        expect(searchAncestorCounts).not.toHaveBeenCalled()
    })

    it('asks about containers that load later, each once', async () => {
        useCanvasStore.setState({ nodes: [container('A'), container('B')] })
        searchAdvanced.mockResolvedValue(finished())
        searchAncestorCounts.mockImplementation(async (body: { urns: string[] }) =>
            counts(Object.fromEntries(body.urns.map((u) => [u, 3]))))

        const { result } = renderHook(() => useAdvancedSearch('view-1'))
        await act(async () => {
            await result.current.runPredicate(PREDICATE, OPTIONS)
        })
        await waitFor(() => expect(searchAncestorCounts).toHaveBeenCalledTimes(1))

        act(() => {
            useCanvasStore.setState({ nodes: [container('A'), container('B'), container('C')] })
        })
        await waitFor(() => expect(searchAncestorCounts).toHaveBeenCalledTimes(2))
        expect(searchAncestorCounts.mock.calls[1][0].urns).toEqual(['C'])
        await waitFor(() => expect(useSearchStore.getState().ancestorMatchCounts.get('C')).toBe(3))

        act(() => {
            useCanvasStore.setState({ nodes: [container('A'), container('B'), container('C')] })
        })
        await new Promise((r) => setTimeout(r, 250))
        expect(searchAncestorCounts).toHaveBeenCalledTimes(2)
    })

    it('keeps the counts it read after loadMore', async () => {
        useCanvasStore.setState({ nodes: [container('A'), container('B')] })
        searchAdvanced.mockResolvedValueOnce(finished({ cursor: 'cursor-1' }))
        searchAdvanced.mockResolvedValueOnce(page({ hits: [] }))
        searchAncestorCounts.mockResolvedValue(counts({ B: 7 }))

        const { result } = renderHook(() => useAdvancedSearch('view-1'))
        await act(async () => {
            await result.current.runPredicate(PREDICATE, OPTIONS)
        })
        await waitFor(() => expect(useSearchStore.getState().ancestorMatchCounts.get('B')).toBe(7))
        await act(async () => {
            await result.current.loadMore()
        })
        expect(useSearchStore.getState().ancestorMatchCounts.get('B')).toBe(7)
    })

    it('keeps a container count read after the page it builds on rendered', async () => {
        useCanvasStore.setState({ nodes: [container('A'), container('B')] })
        searchAdvanced.mockResolvedValueOnce(finished({ cursor: 'cursor-1' }))
        searchAdvanced.mockResolvedValueOnce(page({ hits: [] }))
        searchAncestorCounts.mockResolvedValue(counts({ B: 7 }))

        const { result } = renderHook(() => useAdvancedSearch('view-1'))
        await act(async () => {
            await result.current.runPredicate(PREDICATE, OPTIONS)
        })
        // "Load more" as the panel had it before B's count arrived: it builds
        // the next page on the result without it, and B is not asked again.
        const loadMore = result.current.loadMore
        await waitFor(() => expect(useSearchStore.getState().ancestorMatchCounts.get('B')).toBe(7))
        await act(async () => {
            await loadMore()
        })
        expect(useSearchStore.getState().ancestorMatchCounts.get('B')).toBe(7)
    })

    it('asks only the containers the canvas names, and a landing naming none new asks nothing', async () => {
        useCanvasStore.setState({ nodes: [container('A'), container('B'), container('C')] })
        searchAdvanced.mockResolvedValue(finished())
        searchAncestorCounts.mockImplementation(async (body: { urns: string[] }) =>
            counts(Object.fromEntries(body.urns.map((u) => [u, 3]))))
        const named = () => ['B']

        const { result } = renderHook(() => useAdvancedSearch('view-1', { containerUrns: named }))
        await act(async () => {
            await result.current.runPredicate(PREDICATE, OPTIONS)
        })
        await waitFor(() => expect(useSearchStore.getState().ancestorMatchCounts.get('B')).toBe(3))
        expect(searchAncestorCounts).toHaveBeenCalledTimes(1)
        expect(searchAncestorCounts.mock.calls[0][0].urns).toEqual(['B'])

        act(() => {
            useCanvasStore.setState({ nodes: [container('A'), container('B'), container('C'), container('D')] })
        })
        await new Promise((r) => setTimeout(r, 250))
        expect(searchAncestorCounts).toHaveBeenCalledTimes(1)
        expect(useSearchStore.getState().ancestorMatchCounts.has('C')).toBe(false)
    })

    it('asks the containers a new set names, with no landing', async () => {
        useCanvasStore.setState({ nodes: [container('A'), container('B'), container('C')] })
        searchAdvanced.mockResolvedValue(finished())
        searchAncestorCounts.mockImplementation(async (body: { urns: string[] }) =>
            counts(Object.fromEntries(body.urns.map((u) => [u, 3]))))

        const { result, rerender } = renderHook(
            ({ named }: { named: () => readonly string[] }) => useAdvancedSearch('view-1', { containerUrns: named }),
            { initialProps: { named: () => ['B'] } },
        )
        await act(async () => {
            await result.current.runPredicate(PREDICATE, OPTIONS)
        })
        await waitFor(() => expect(searchAncestorCounts).toHaveBeenCalledTimes(1))

        // A container opened on children already loaded: the canvas names more.
        rerender({ named: () => ['B', 'C'] })
        await waitFor(() => expect(searchAncestorCounts).toHaveBeenCalledTimes(2))
        expect(searchAncestorCounts.mock.calls[1][0].urns).toEqual(['C'])
        await waitFor(() => expect(useSearchStore.getState().ancestorMatchCounts.get('C')).toBe(3))
    })

    it('stops asking once the session has expired', async () => {
        useCanvasStore.setState({ nodes: [container('A'), container('B')] })
        searchAdvanced.mockResolvedValue(finished())
        searchAncestorCounts.mockResolvedValue({ status: 'expired', counts: {} })

        const { result } = renderHook(() => useAdvancedSearch('view-1'))
        await act(async () => {
            await result.current.runPredicate(PREDICATE, OPTIONS)
        })
        await waitFor(() => expect(searchAncestorCounts).toHaveBeenCalledTimes(1))
        act(() => {
            useCanvasStore.setState({ nodes: [container('A'), container('B')] })
        })
        await new Promise((r) => setTimeout(r, 250))
        expect(searchAncestorCounts).toHaveBeenCalledTimes(1)
        expect(useSearchStore.getState().ancestorMatchCounts.get('B')).toBeUndefined()
    })
})


describe('useAdvancedSearch — any provider that searches', () => {
    it('searches with a provider that answers the search calls, whatever its class', async () => {
        provider = { searchAdvanced, searchAncestorCounts } as unknown as RemoteGraphProvider
        searchAdvanced.mockResolvedValue(page({ hits: [HIT], aggregates: [[BUCKET]] }))

        const { result } = renderHook(() => useAdvancedSearch('view-1'))
        await act(async () => {
            await result.current.runPredicate(PREDICATE, SEARCH_OPTIONS)
        })

        expect(searchAdvanced).toHaveBeenCalledTimes(1)
        expect(result.current.view.kind).toBe('results')
        expect(useSearchStore.getState().ancestorMatchCounts.get('A')).toBe(42)
    })

    it('runs nothing on a provider that cannot search, and says so', async () => {
        provider = {} as unknown as RemoteGraphProvider

        const { result } = renderHook(() => useAdvancedSearch('view-1'))
        await act(async () => {
            await result.current.runPredicate(PREDICATE, SEARCH_OPTIONS)
        })

        expect(result.current.view.kind).toBe('error')
    })
})


describe('useAdvancedSearch — a later page', () => {
    it('names the same facets, so the session honours its cursor', async () => {
        searchAdvanced.mockResolvedValueOnce(page({
            hits: [HIT], aggregates: [[BUCKET]], cursor: 'cursor-1',
        }))
        searchAdvanced.mockResolvedValueOnce(page({ hits: [] }))

        const { result } = renderHook(() => useAdvancedSearch('view-1'))
        await act(async () => {
            await result.current.runPredicate(PREDICATE, SEARCH_OPTIONS)
        })
        await act(async () => {
            await result.current.loadMore()
        })

        // The facets are part of what the session answers: a follow-up
        // without them is "a different query", and its cursor is refused.
        const next = searchAdvanced.mock.calls[1][0].options
        expect(next.aggregations).toEqual(SEARCH_OPTIONS?.aggregations)
        expect(next.cursor).toBe('cursor-1')
        expect(next.results).toBe('hits')
    })
})


describe('useAdvancedSearch — a Connections search', () => {
    const CONNECTIONS: Predicate = {
        kind: 'edges',
        sourceWhere: { kind: 'property', key: 'first_name', op: 'eq', value: 'bob' },
        edgeTypes: ['DERIVES'],
    }

    function end(urn: string, parent: string) {
        return {
            urn, displayName: urn, entityType: 'column',
            parent: { urn: parent, displayName: parent, entityType: 'table' },
            ancestorPath: [{ urn: parent, displayName: parent, entityType: 'table' }],
        }
    }

    function edge(key: string, source: string, target: string) {
        return {
            key, id: key, edgeType: 'DERIVES', properties: {},
            source: end(source, 'A'), target: end(target, 'B'),
        }
    }

    it('asks for edges with no facets or sort, the predicate as it is', async () => {
        searchAdvanced.mockResolvedValue(page({ edges: [], totalCount: 0 }))

        const { result } = renderHook(() => useAdvancedSearch('view-1'))
        await act(async () => {
            await result.current.runPredicate(CONNECTIONS, { ...SEARCH_OPTIONS, sort: 'displayName' })
        })

        const [query] = searchAdvanced.mock.calls[0]
        expect(query.predicate).toEqual(CONNECTIONS)
        expect(query.options.results).toBe('edges')
        expect(query.options).not.toHaveProperty('aggregations')
        expect(query.options).not.toHaveProperty('sort')
        expect(query.options.pageSize).toBe(SEARCH_OPTIONS?.pageSize)
    })

    it('highlights both ends, counts each end once and steps through the edges', async () => {
        searchAdvanced.mockResolvedValue(page({
            edges: [edge('e1', 'bob', 'x'), edge('e2', 'bob', 'y')], totalCount: 2,
        }))

        const { result } = renderHook(() => useAdvancedSearch('view-1'))
        await act(async () => {
            await result.current.runPredicate(CONNECTIONS, SEARCH_OPTIONS)
        })

        const s = useSearchStore.getState()
        expect([...s.matchUrnSet].sort()).toEqual(['bob', 'x', 'y'])
        expect(s.orderedEdgeKeys).toEqual(['e1', 'e2'])
        // The edges themselves, for the canvas to light the lines that draw them.
        expect(s.matchedEdges).toEqual([
            { key: 'e1', id: 'e1', source: 'bob', target: 'x', edgeType: 'DERIVES', sourceChain: ['A'], targetChain: ['B'] },
            { key: 'e2', id: 'e2', source: 'bob', target: 'y', edgeType: 'DERIVES', sourceChain: ['A'], targetChain: ['B'] },
        ])
        expect(s.matchedEdgesComplete).toBe(true)
        // bob is the source of both edges, and counts once under A.
        expect(s.ancestorMatchCounts.get('A')).toBe(1)
        expect(s.ancestorMatchCounts.get('B')).toBe(2)
    })

    it("files each end under its containers, its parent first", async () => {
        const deep = {
            ...edge('e1', 'bob', 'x'),
            source: { ...end('bob', 'T'), ancestorPath: [
                { urn: 'DB', displayName: 'DB', entityType: 'database' },
                { urn: 'T', displayName: 'T', entityType: 'table' },
            ] },
        }
        searchAdvanced.mockResolvedValue(page({ edges: [deep], totalCount: 1 }))

        const { result } = renderHook(() => useAdvancedSearch('view-1'))
        await act(async () => {
            await result.current.runPredicate(CONNECTIONS, SEARCH_OPTIONS)
        })

        expect(useSearchStore.getState().matchedEdges[0].sourceChain).toEqual(['T', 'DB'])
    })

    it('appends a later page of edges, asking for edges again', async () => {
        searchAdvanced.mockResolvedValueOnce(page({
            edges: [edge('e1', 'bob', 'x')], totalCount: 2, cursor: 'cursor-1',
        }))
        searchAdvanced.mockResolvedValueOnce(page({ edges: [edge('e2', 'bob', 'y')], totalCount: 2 }))

        const { result } = renderHook(() => useAdvancedSearch('view-1'))
        await act(async () => {
            await result.current.runPredicate(CONNECTIONS, SEARCH_OPTIONS)
        })
        // A page of them remains.
        expect(useSearchStore.getState().matchedEdgesComplete).toBe(false)
        await act(async () => {
            await result.current.loadMore()
        })

        expect(useSearchStore.getState().matchedEdges.map((e) => e.key)).toEqual(['e1', 'e2'])
        expect(useSearchStore.getState().matchedEdgesComplete).toBe(true)
        expect(searchAdvanced.mock.calls[1][0].options.results).toBe('edges')
        const view = result.current.view
        expect(view.kind === 'results' && view.result.edges?.map((e) => e.key)).toEqual(['e1', 'e2'])
        expect(useSearchStore.getState().orderedEdgeKeys).toEqual(['e1', 'e2'])
    })
})


describe('useAdvancedSearch — the shared search options reach the wire', () => {
    it('sends the shared shape verbatim, asking for progressive answers', async () => {
        searchAdvanced.mockResolvedValue(page({ hits: [], aggregates: [[]] }))

        const { result } = renderHook(() => useAdvancedSearch('view-1'))
        await act(async () => {
            await result.current.runPredicate(PREDICATE, SEARCH_OPTIONS)
        })

        expect(searchAdvanced).toHaveBeenCalledWith(
            expect.objectContaining({ options: { ...SEARCH_OPTIONS, waitMs: PROGRESS_WAIT_MS } }),
            { signal: expect.any(AbortSignal) },
        )
        expect(SEARCH_OPTIONS).toEqual({
            results: 'both',
            pageSize: 1000,
            aggregations: [{ by: 'ancestor', maxBuckets: 20000, sampleHitsPerBucket: 0 }],
            includeAncestorPath: true,
            candidateCap: 50000,
            softDeadlineMs: 45000,
        })
    })
})


describe('useAdvancedSearch — what the stamped scope carries', () => {
    it('sends no rootUrns in view mode: the server resolves the view roots', async () => {
        // Two unparented containers — the client used to walk exactly
        // these and ship them as the scope hint.
        useCanvasStore.setState({ nodes: [canvasNode('A'), canvasNode('B')], edges: [] })
        searchAdvanced.mockResolvedValue(page({ hits: [] }))

        const { result } = renderHook(() => useAdvancedSearch('view-1'))
        await act(async () => {
            await result.current.runPredicate(PREDICATE, SEARCH_OPTIONS)
        })

        const scope = scopeOf(0)
        expect(scope.viewId).toBe('view-1')
        expect(scope.scopeMode).toBe('view')
        expect('rootUrns' in scope).toBe(false)
    })

    it('asks for no depth unless the canvas on screen does — then for that one', async () => {
        searchAdvanced.mockResolvedValue(page({ hits: [] }))
        const { result } = renderHook(() => useAdvancedSearch('view-1'))
        await act(async () => {
            await result.current.runPredicate(PREDICATE, SEARCH_OPTIONS)
        })
        expect('maxDepth' in scopeOf(0)).toBe(false)

        // The Graph board drills deeper than a view's stored depth, and asks while it is mounted.
        useSearchStore.getState().setScopeMaxDepth(64)
        try {
            await act(async () => {
                await result.current.runPredicate(PREDICATE, SEARCH_OPTIONS)
            })
            expect(scopeOf(1).maxDepth).toBe(64)
        } finally {
            useSearchStore.getState().setScopeMaxDepth(null)
        }
    })

    it('sends the canvas URNs in visible mode', async () => {
        useCanvasStore.setState({ nodes: [canvasNode('A'), canvasNode('B')], edges: [] })
        useSearchStore.getState().setScopeMode('visible')
        searchAdvanced.mockResolvedValue(page({ hits: [] }))

        const { result } = renderHook(() => useAdvancedSearch('view-1'))
        await act(async () => {
            await result.current.runPredicate(PREDICATE, SEARCH_OPTIONS)
        })

        const scope = scopeOf(0)
        expect(scope.scopeMode).toBe('visible')
        expect(scope.visibleUrns).toEqual(['A', 'B'])
        expect('rootUrns' in scope).toBe(false)
    })

    // The Cypher tab compiles ``buildSearchRequest``'s request: in every
    // scope it must be the run's own, so what the tab shows is what runs.
    it.each(['view', 'visible', 'data_source'] as const)(
        'sends what the Cypher tab compiles, in %s scope', async (mode) => {
            useCanvasStore.setState({ nodes: [canvasNode('A'), canvasNode('B')], edges: [] })
            useSearchStore.getState().setScopeMode(mode)
            searchAdvanced.mockResolvedValue(page({ hits: [] }))
            const leaf: Predicate = { kind: 'text', target: 'any', match: 'substring', value: 'cust' }

            const { result } = renderHook(() => useAdvancedSearch('view-1'))
            await act(async () => {
                await result.current.runPredicate(leaf, SEARCH_OPTIONS)
            })

            const { options, ...sent } = searchAdvanced.mock.calls[0][0]
            const { options: compiledOptions, ...compiled } = buildSearchRequest(leaf, SEARCH_OPTIONS, 'view-1')
            expect(sent).toEqual(compiled)
            // Only how long to wait for a first answer differs.
            expect(options).toEqual({ ...compiledOptions, waitMs: PROGRESS_WAIT_MS })
        },
    )
})


describe('useAdvancedSearch — a new run supersedes the one in flight', () => {
    it('aborts the first request and ignores its late answer', async () => {
        let answerFirst: (p: SearchResultPage) => void = () => {}
        searchAdvanced.mockImplementationOnce(
            () => new Promise<SearchResultPage>((resolve) => { answerFirst = resolve }),
        )
        searchAdvanced.mockResolvedValueOnce(page({
            hits: [{
                node: {
                    urn: 'hit-2', displayName: 'customer_name',
                    entityType: 'column', properties: {},
                },
            }],
        }))

        const { result } = renderHook(() => useAdvancedSearch('view-1'))
        let firstRun!: Promise<void>
        await act(async () => {
            firstRun = result.current.runPredicate(PREDICATE, SEARCH_OPTIONS)
        })

        // The request must be cancellable at all — the signal has to
        // reach the provider, not just the hook's own aborted-check.
        const firstSignal = searchAdvanced.mock.calls[0][1]?.signal as AbortSignal
        expect(firstSignal).toBeInstanceOf(AbortSignal)
        expect(firstSignal.aborted).toBe(false)

        await act(async () => {
            await result.current.runPredicate(
                { kind: 'group', op: 'and', children: [
                    { kind: 'text', target: 'any', match: 'substring', value: 'order' },
                ] },
                SEARCH_OPTIONS,
            )
        })
        expect(firstSignal.aborted).toBe(true)

        // The superseded request answers late. It owns nothing now.
        await act(async () => {
            answerFirst(page({ hits: [HIT] }))
            await firstRun
        })
        const view = result.current.view
        expect(view.kind).toBe('results')
        expect(view.kind === 'results' && view.result.hits?.[0]?.node?.urn).toBe('hit-2')
        expect(useSearchStore.getState().matchUrnSet.has('hit-1')).toBe(false)
    })
})


describe('useAdvancedSearch — a search still scanning the view', () => {
    const running = (over: Partial<SearchResultPage>) => page({
        status: 'running', sessionId: 's-1', countStatus: 'lowerBound',
        progress: { scanned: 40, total: 100, matched: 1 }, ...over,
    })

    it('shows each answer as it lands and continues the same session', async () => {
        const seen: string[][] = []
        searchAdvanced
            .mockResolvedValueOnce(running({ hits: [HIT] }))
            .mockImplementationOnce(async () => {
                seen.push([...useSearchStore.getState().matchUrnSet])
                return page({ hits: [HIT, { ...HIT, node: { ...HIT.node, urn: 'hit-2' } }],
                              status: 'complete', totalCount: 2, sessionId: 's-1' })
            })

        const { result } = renderHook(() => useAdvancedSearch('view-1'))
        await act(async () => {
            await result.current.runPredicate(PREDICATE, SEARCH_OPTIONS)
        })

        // The first, provisional answer was already on the canvas while the
        // follow-up was in flight.
        expect(seen).toEqual([['hit-1']])
        const follow = searchAdvanced.mock.calls[1][0]
        expect(follow.options.sessionId).toBe('s-1')
        expect(follow.options.waitMs).toBe(PROGRESS_WAIT_MS)
        expect(follow.predicate).toEqual(searchAdvanced.mock.calls[0][0].predicate)
        const view = result.current.view
        expect(view.kind === 'results' && view.result.totalCount).toBe(2)
        expect(result.current.runState?.status).toBe('done')
        // The query the panel keeps (for later pages) carries no session.
        expect(view.kind === 'results' && view.query.options?.sessionId).toBeFalsy()
    })

    /** What the request layer throws for an HTTP error. */
    const apiError = (status: number, code: string, retryAfterMs?: number) => Object.assign(
        new Error(`API Error ${status}: ${JSON.stringify({ detail: { code, reason: 'the graph store isn’t answering' } })}`),
        { status, code, ...(retryAfterMs !== undefined ? { retryAfterMs } : {}) },
    )

    it('rides out a graph that cannot answer, then pauses where it got to for Resume', async () => {
        vi.useFakeTimers()
        try {
            searchAdvanced
                .mockResolvedValueOnce(running({ hits: [HIT] }))
                .mockRejectedValue(apiError(503, 'PROVIDER_FAILING_OVER', 3000))
            const { result } = renderHook(() => useAdvancedSearch('view-1'))
            let run!: Promise<void>
            act(() => { run = result.current.runPredicate(PREDICATE, SEARCH_OPTIONS) })
            await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
            // A minute in, it is still asking — not "ran out of time".
            expect(result.current.view.kind === 'results' && result.current.view.halted).toBeFalsy()
            const asked = searchAdvanced.mock.calls.length
            expect(asked).toBeGreaterThan(4)
            await act(async () => { await vi.advanceTimersByTimeAsync(150_000); await run })
            const view = result.current.view
            expect(view.kind === 'results' && view.halted?.kind).toBe('interrupted')
            expect(view.kind === 'results' && view.result.hits?.length).toBe(1)
            expect(view.kind === 'results' && view.result.deadlineExceeded).toBe(false)
            expect(result.current.runState?.status).toBe('done')

            // Resume picks the same session up — nothing is read twice.
            searchAdvanced.mockReset()
            searchAdvanced.mockResolvedValueOnce(page({
                hits: [HIT], status: 'complete', totalCount: 1, sessionId: 's-1' }))
            await act(async () => { await result.current.resume() })
            expect(searchAdvanced.mock.calls[0][0].options.sessionId).toBe('s-1')
            const done = result.current.view
            expect(done.kind === 'results' && done.result.status).toBe('complete')
            expect(done.kind === 'results' && done.halted).toBeFalsy()
        } finally {
            vi.useRealTimers()
        }
    })

    it('ends at once, saying why, when the server could not finish the search', async () => {
        searchAdvanced
            .mockResolvedValueOnce(running({ hits: [HIT] }))
            .mockRejectedValueOnce(apiError(500, 'SEARCH_FAILED'))
        const { result } = renderHook(() => useAdvancedSearch('view-1'))
        await act(async () => {
            await result.current.runPredicate(PREDICATE, SEARCH_OPTIONS)
        })
        expect(searchAdvanced).toHaveBeenCalledTimes(2)
        expect(result.current.view.kind).toBe('error')
        expect(result.current.runState?.status).toBe('failed')
    })

    it('stops where it is, keeping what it found, and resumes the same session', async () => {
        searchAdvanced
            .mockResolvedValueOnce(running({ hits: [HIT] }))
            .mockImplementationOnce(() => new Promise<SearchResultPage>(() => {}))
        const { result } = renderHook(() => useAdvancedSearch('view-1'))
        await act(async () => {
            void result.current.runPredicate(PREDICATE, SEARCH_OPTIONS)
        })
        await waitFor(() => expect(searchAdvanced).toHaveBeenCalledTimes(2))
        act(() => { result.current.stop() })
        const stopped = result.current.view
        expect(stopped.kind === 'results' && stopped.halted?.kind).toBe('stopped')
        expect(stopped.kind === 'results' && stopped.result.hits?.length).toBe(1)
        expect([...useSearchStore.getState().matchUrnSet]).toEqual(['hit-1'])

        searchAdvanced.mockResolvedValueOnce(page({
            hits: [HIT], status: 'complete', totalCount: 1, sessionId: 's-1' }))
        await act(async () => { await result.current.resume() })
        expect(searchAdvanced.mock.calls[2][0].options.sessionId).toBe('s-1')
        const view = result.current.view
        expect(view.kind === 'results' && view.result.status).toBe('complete')
    })

    it('rides out a later page the graph cannot answer just now', async () => {
        vi.useFakeTimers()
        try {
            searchAdvanced
                .mockResolvedValueOnce(page({ hits: [HIT], status: 'complete', totalCount: 2,
                                              cursor: 'c-1', sessionId: 's-1' }))
                .mockRejectedValueOnce(apiError(429, 'PROVIDER_BUSY', 1000))
                .mockRejectedValueOnce(apiError(503, 'PROVIDER_UNAVAILABLE', 2000))
                .mockResolvedValueOnce(page({
                    hits: [{ ...HIT, node: { ...HIT.node, urn: 'hit-2' } }], status: 'complete' }))
            const { result } = renderHook(() => useAdvancedSearch('view-1'))
            await act(async () => {
                await result.current.runPredicate(PREDICATE, SEARCH_OPTIONS)
            })
            let more!: Promise<void>
            act(() => { more = result.current.loadMore() })
            await act(async () => { await vi.advanceTimersByTimeAsync(20_000); await more })
            const view = result.current.view
            expect(view.kind === 'results' && view.result.hits?.map((h) => h.node.urn))
                .toEqual(['hit-1', 'hit-2'])
            expect(result.current.loadMoreError).toBeNull()
        } finally {
            vi.useRealTimers()
        }
    })

    it('waits longer after each answer that brings nothing new, and a hidden tab waits most', () => {
        expect([0, 1, 2, 3, 4, 5, 9].map((idle) => pollDelayMs(idle, false)))
            .toEqual([0, 500, 1000, 2000, 4000, 5000, 5000])
        expect(pollDelayMs(0, true)).toBe(5000)
        expect(pollDelayMs(5, true)).toBe(5000)
    })

    it('stops continuing a search a newer run replaced', async () => {
        let answerFollowUp: (p: SearchResultPage) => void = () => {}
        searchAdvanced
            .mockResolvedValueOnce(running({ hits: [HIT] }))
            .mockImplementationOnce(() => new Promise<SearchResultPage>((resolve) => {
                answerFollowUp = resolve
            }))
            .mockResolvedValueOnce(page({ hits: [], status: 'complete', totalCount: 0 }))

        const { result } = renderHook(() => useAdvancedSearch('view-1'))
        let first!: Promise<void>
        await act(async () => {
            first = result.current.runPredicate(PREDICATE, SEARCH_OPTIONS)
        })
        await act(async () => {
            await result.current.runPredicate(PREDICATE, { results: 'hits' })
        })
        await act(async () => {
            answerFollowUp(running({ hits: [HIT] }))
            await first
        })
        expect(searchAdvanced).toHaveBeenCalledTimes(3)
        const view = result.current.view
        expect(view.kind === 'results' && view.result.hits).toEqual([])
    })
})


describe('useAdvancedSearch — clearOnUnmount', () => {
    it('wipes the published matches on unmount by default', async () => {
        searchAdvanced.mockResolvedValue(page({ hits: [HIT] }))

        const { result, unmount } = renderHook(() => useAdvancedSearch('view-1'))
        await act(async () => {
            await result.current.runPredicate(PREDICATE, SEARCH_OPTIONS)
        })
        expect(useSearchStore.getState().matchUrnSet.size).toBe(1)

        unmount()
        expect(useSearchStore.getState().matchUrnSet.size).toBe(0)
    })

    it('keeps them when clearOnUnmount is false', async () => {
        searchAdvanced.mockResolvedValue(page({ hits: [HIT] }))

        const { result, unmount } = renderHook(
            () => useAdvancedSearch('view-1', { clearOnUnmount: false }),
        )
        await act(async () => {
            await result.current.runPredicate(PREDICATE, SEARCH_OPTIONS)
        })

        unmount()
        expect(useSearchStore.getState().matchUrnSet.size).toBeGreaterThan(0)
        expect(useSearchStore.getState().matchUrnSet.has('hit-1')).toBe(true)
    })
})


/** A run that fails or is cancelled drops the matches it would leave on the
 *  canvas, never the query the user wrote — or their undo history. */
describe('useAdvancedSearch — a failed or cancelled run keeps the query', () => {
    it('keeps the draft and its history when the run fails', async () => {
        useSearchStore.getState().commitDraft(PREDICATE)
        searchAdvanced
            .mockResolvedValueOnce(page({ hits: [HIT] }))
            .mockRejectedValueOnce(new Error('API Error 400: {"detail":"bad"}'))

        const { result } = renderHook(() => useAdvancedSearch('view-1'))
        await act(async () => {
            await result.current.runPredicate(PREDICATE, SEARCH_OPTIONS)
        })
        expect(useSearchStore.getState().matchUrnSet.size).toBe(1)
        const history = useSearchStore.getState().historyPast

        await act(async () => {
            await result.current.runPredicate(PREDICATE, SEARCH_OPTIONS)
        })
        expect(result.current.view.kind).toBe('error')
        const state = useSearchStore.getState()
        expect(state.matchUrnSet.size).toBe(0)
        expect(state.draftPredicate).toEqual(PREDICATE)
        expect(state.historyPast).toBe(history)
    })

    it('keeps the draft when the user cancels the run', async () => {
        useSearchStore.getState().commitDraft(PREDICATE)
        searchAdvanced.mockImplementationOnce(() => new Promise<SearchResultPage>(() => {}))

        const { result } = renderHook(() => useAdvancedSearch('view-1'))
        await act(async () => {
            void result.current.runPredicate(PREDICATE, SEARCH_OPTIONS)
        })
        act(() => { result.current.cancel() })

        expect(useSearchStore.getState().draftPredicate).toEqual(PREDICATE)
        expect(result.current.runState).toBeNull()
    })
})


/** The error card's Try again: the same question, asked of the view as it
 *  is now — not the canvas the failed run saw. */
describe('useAdvancedSearch — Try again', () => {
    it('asks the failed query again, in the scope as it is now', async () => {
        useCanvasStore.setState({ nodes: [canvasNode('A')], edges: [] })
        useSearchStore.getState().setScopeMode('visible')
        searchAdvanced
            .mockRejectedValueOnce(new Error('API Error 500: {"detail":"boom"}'))
            .mockResolvedValueOnce(page({ hits: [HIT] }))
        const leaf: Predicate = { kind: 'text', target: 'any', match: 'substring', value: 'cust' }

        const { result } = renderHook(() => useAdvancedSearch('view-1'))
        await act(async () => {
            await result.current.runPredicate(leaf, SEARCH_OPTIONS)
        })
        expect(result.current.view.kind).toBe('error')

        useCanvasStore.setState({ nodes: [canvasNode('A'), canvasNode('B')], edges: [] })
        await act(async () => {
            await result.current.run()
        })

        const [first, again] = searchAdvanced.mock.calls.map((c) => c[0])
        expect(again.predicate).toEqual(first.predicate)
        expect(again.options).toEqual(first.options)
        expect(first.scope.visibleUrns).toEqual(['A'])
        expect(again.scope.visibleUrns).toEqual(['A', 'B'])
        expect(result.current.view.kind).toBe('results')
    })
})


/** What a search tells the product's telemetry when it ends: where it came
 *  from and how it ended — never what it asked. */
describe('useAdvancedSearch — how a search is measured', () => {
    const recorded = () => vi.mocked(recordEvent).mock.calls

    beforeEach(() => {
        vi.mocked(recordEvent).mockClear()
        localStorage.removeItem(EDITOR_MODE_KEY)
        useSearchStore.getState().setStudioOpen(false)
    })

    const running = (over: Partial<SearchResultPage> = {}) => page({
        status: 'running', sessionId: 's-1', progress: { scanned: 40, total: 100, matched: 1 }, ...over,
    })

    /** The draft, put in its shape by ``source``, run the way a caller runs it. */
    async function search(source?: DraftSource) {
        useSearchStore.getState().commitDraft(PREDICATE, source)
        const { result } = renderHook(() => useAdvancedSearch('view-1'))
        await act(async () => {
            await result.current.runPredicate(PREDICATE, SEARCH_OPTIONS)
        })
        return result
    }

    it('says where the search came from and that it completed', async () => {
        searchAdvanced.mockResolvedValue(page({ hits: [HIT] }))
        await search('ask')
        expect(recorded()).toEqual([['graph.search', expect.objectContaining({
            matches: 1, source: 'ask', outcome: 'complete' })]])
    })

    it('reads an edit in a builder as the editor it was made in, and notes Search Studio', async () => {
        searchAdvanced.mockResolvedValue(page({ hits: [] }))
        localStorage.setItem(EDITOR_MODE_KEY, 'code')
        useSearchStore.getState().setStudioOpen(true)
        await search()
        expect(recorded()).toEqual([['graph.search_miss', expect.objectContaining({
            matches: 0, source: 'code', outcome: 'complete', studio: true })]])
    })

    it('says "at least" when part of the view was left out', async () => {
        searchAdvanced.mockResolvedValue(page({ hits: [HIT], countStatus: 'lowerBound' }))
        await search('recipe')
        expect(recorded()[0][1]).toMatchObject({ source: 'recipe', outcome: 'atLeast' })
    })

    it('reports a stopped search with what it had found, and again, resumed, when it ends', async () => {
        searchAdvanced
            .mockResolvedValueOnce(running({ hits: [HIT] }))
            .mockImplementationOnce(() => new Promise<SearchResultPage>(() => {}))
        useSearchStore.getState().commitDraft(PREDICATE, 'header')
        const { result } = renderHook(() => useAdvancedSearch('view-1'))
        await act(async () => {
            void result.current.runPredicate(PREDICATE, SEARCH_OPTIONS)
        })
        await waitFor(() => expect(searchAdvanced).toHaveBeenCalledTimes(2))
        act(() => { result.current.stop() })
        expect(recorded()).toEqual([['graph.search', expect.objectContaining({
            matches: 1, source: 'header', outcome: 'stopped' })]])
        expect(recorded()[0][1]).not.toHaveProperty('resumed')

        searchAdvanced.mockResolvedValueOnce(page({ hits: [HIT], status: 'complete', sessionId: 's-1' }))
        await act(async () => { await result.current.resume() })
        expect(recorded()[1]).toEqual(['graph.search', expect.objectContaining({
            source: 'header', outcome: 'complete', resumed: true })])
    })

    it('reports a search the graph stayed out of reach for as interrupted', async () => {
        vi.useFakeTimers()
        try {
            searchAdvanced
                .mockResolvedValueOnce(running({ hits: [HIT] }))
                .mockRejectedValue(Object.assign(new Error('API Error 503: {}'),
                    { status: 503, code: 'PROVIDER_FAILING_OVER' }))
            useSearchStore.getState().commitDraft(PREDICATE, 'right-click')
            const { result } = renderHook(() => useAdvancedSearch('view-1'))
            let run!: Promise<void>
            act(() => { run = result.current.runPredicate(PREDICATE, SEARCH_OPTIONS) })
            await act(async () => { await vi.advanceTimersByTimeAsync(210_000); await run })
            expect(recorded()).toEqual([['graph.search', expect.objectContaining({
                matches: 1, source: 'right-click', outcome: 'interrupted' })]])
        } finally {
            vi.useRealTimers()
        }
    })

    it('reports a failure by its code, never its message', async () => {
        searchAdvanced.mockRejectedValueOnce(Object.assign(
            new Error('API Error 400: {"detail":{"code":"BAD_REQUEST","reason":"No entity named Payroll"}}'),
            { status: 400, code: 'BAD_REQUEST' }))
        await search('library')
        expect(recorded()).toEqual([['graph.search_miss', expect.objectContaining({
            matches: 0, source: 'library', outcome: 'failed', reason: 'BAD_REQUEST' })]])
        expect(JSON.stringify(recorded())).not.toContain('Payroll')
    })

    it('reports Try again as where the search first came from', async () => {
        searchAdvanced
            .mockRejectedValueOnce(Object.assign(new Error('API Error 500: {}'), { status: 500 }))
            .mockResolvedValueOnce(page({ hits: [HIT] }))
        const result = await search('results')
        // An edit since — the retry asks the failed search again, all the same.
        useSearchStore.getState().commitDraft(null)
        await act(async () => { await result.current.run() })
        expect(recorded().map(([, payload]) => payload)).toEqual([
            expect.objectContaining({ source: 'results', outcome: 'failed', reason: '500' }),
            expect.objectContaining({ source: 'results', outcome: 'complete' }),
        ])
    })
})


/**
 * The session hands this whole object to the panel and re-exposes it on a
 * context. A fresh object literal every render would make the session
 * itself a fresh object every render, and every consumer of that context
 * would re-render on any canvas state change — so the identity has to
 * track the state, not the render.
 */
describe('useAdvancedSearch — stable identity', () => {
    it('returns the same object across a re-render with unchanged state', () => {
        const { result, rerender } = renderHook(() => useAdvancedSearch('view-1'))

        const first = result.current
        rerender()

        expect(result.current).toBe(first)
    })
})
