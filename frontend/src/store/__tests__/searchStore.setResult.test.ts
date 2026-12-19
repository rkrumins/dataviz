import { describe, it, expect, beforeEach } from 'vitest'

import { MATCHED_EDGES_CAP, type MatchedEdge, useSearchStore } from '../searchStore'


beforeEach(() => {
    useSearchStore.getState().clear()
})


describe('searchStore.setResult — ancestorCounts (server-exact) vs path rollup', () => {
    it('a server bucket overrides the page-derived rollup for that ancestor', () => {
        useSearchStore.getState().setResult({
            viewId: 'view-1',
            matchUrns: ['hit-1'],
            // A single hit's path rollup would only credit ancestor 'A'
            // with 1 match — the server's exact aggregation says 7.
            ancestorPaths: [
                {
                    path: [{ urn: 'A', displayName: 'A', entityType: 'domain' }],
                    leafEntityType: 'dataset',
                },
            ],
            ancestorCounts: [
                { urn: 'A', count: 7, breakdown: new Map([['dataset', 7]]) },
            ],
            queryHash: 'q1',
        })
        const s = useSearchStore.getState()
        expect(s.ancestorMatchCounts.get('A')).toBe(7)
        expect(s.ancestorMatchTypeBreakdowns.get('A')?.get('dataset')).toBe(7)
    })

    it('an ancestor the server sent no bucket for keeps its rollup count', () => {
        useSearchStore.getState().setResult({
            viewId: 'view-1',
            matchUrns: ['hit-1'],
            // The hit's path credits its parent 'A' AND its grandparent 'P'.
            ancestorPaths: [
                {
                    path: [
                        { urn: 'P', displayName: 'P', entityType: 'domain' },
                        { urn: 'A', displayName: 'A', entityType: 'table' },
                    ],
                    leafEntityType: 'column',
                },
            ],
            // The aggregation groups by immediate parent, so only 'A'
            // comes back with a bucket.
            ancestorCounts: [
                { urn: 'A', count: 7, breakdown: new Map([['column', 7]]) },
            ],
            queryHash: 'q3',
        })
        const s = useSearchStore.getState()
        expect(s.ancestorMatchCounts.get('A')).toBe(7)
        expect(s.ancestorMatchTypeBreakdowns.get('A')?.get('column')).toBe(7)
        // 'P' has no bucket, so it keeps what this page proved — otherwise
        // Isolate/Hide would drop a container that demonstrably has matches
        // under it.
        expect(s.ancestorMatchCounts.get('P')).toBe(1)
        expect(s.ancestorMatchTypeBreakdowns.get('P')?.get('column')).toBe(1)
    })

    it('drops the rollup breakdown of an ancestor the server counted', () => {
        useSearchStore.getState().setResult({
            viewId: 'view-1',
            matchUrns: ['hit-1'],
            ancestorPaths: [
                {
                    path: [{ urn: 'A', displayName: 'A', entityType: 'table' }],
                    leafEntityType: 'column',
                },
            ],
            // The request asks for no sub-aggregation, so a bucket arrives
            // with an exact count and no composition.
            ancestorCounts: [{ urn: 'A', count: 42 }],
            queryHash: 'q4',
        })
        const s = useSearchStore.getState()
        expect(s.ancestorMatchCounts.get('A')).toBe(42)
        // Keeping the page's `{column: 1}` here would put a breakdown
        // summing to 1 under a badge reading "42 matches inside this
        // subtree". A count with no composition is the honest answer.
        expect(s.ancestorMatchTypeBreakdowns.get('A')).toBeUndefined()
    })

    it('falls back to the page-derived rollup when ancestorCounts is omitted', () => {
        useSearchStore.getState().setResult({
            viewId: 'view-1',
            matchUrns: ['hit-1'],
            ancestorPaths: [
                {
                    path: [{ urn: 'A', displayName: 'A', entityType: 'domain' }],
                    leafEntityType: 'dataset',
                },
            ],
            queryHash: 'q1',
        })
        const s = useSearchStore.getState()
        expect(s.ancestorMatchCounts.get('A')).toBe(1)
        expect(s.ancestorMatchTypeBreakdowns.get('A')?.get('dataset')).toBe(1)
    })

    it('an ancestorCounts entry with no breakdown yields no breakdown entry', () => {
        useSearchStore.getState().setResult({
            viewId: 'view-1',
            matchUrns: ['hit-1'],
            ancestorCounts: [{ urn: 'B', count: 3 }],
            queryHash: 'q2',
        })
        const s = useSearchStore.getState()
        expect(s.ancestorMatchCounts.get('B')).toBe(3)
        expect(s.ancestorMatchTypeBreakdowns.has('B')).toBe(false)
    })
})


describe('searchStore — pendingSearchSeed removed', () => {
    it('has no pendingSearchSeed / setPendingSearchSeed / consumePendingSearchSeed', () => {
        const s = useSearchStore.getState() as unknown as Record<string, unknown>
        expect('pendingSearchSeed' in s).toBe(false)
        expect('setPendingSearchSeed' in s).toBe(false)
        expect('consumePendingSearchSeed' in s).toBe(false)
    })
})


// ---------------------------------------------------------------------------
// Keeping the user's place while pages land
// ---------------------------------------------------------------------------

/**
 * "Load all" walks the cursor to the end and republishes the merged match
 * set after EVERY page. Clearing the focused match on each of those wiped
 * the row the user had just picked — reported as results "jumping away, as
 * if they disappear". A continuation is not a new query, and `queryHash`
 * is what tells the two apart.
 */
describe('searchStore.setResult — the focused match survives pagination', () => {
    const publish = (matchUrns: string[], queryHash: string) =>
        useSearchStore.getState().setResult({
            viewId: 'view-1',
            matchUrns,
            ancestorPaths: [],
            ancestorCounts: undefined,
            queryHash,
        })

    it('keeps the focused match when a later page extends the same query', () => {
        publish(['a', 'b', 'c'], 'q1')
        useSearchStore.getState().setFocusedMatchIndex(1) // 'b'

        publish(['a', 'b', 'c', 'd', 'e'], 'q1')

        const s = useSearchStore.getState()
        expect(s.orderedMatchUrns[s.focusedMatchIndex!]).toBe('b')
    })

    it('follows the focused URN when the page changes its position', () => {
        publish(['a', 'b'], 'q1')
        useSearchStore.getState().setFocusedMatchIndex(1) // 'b'

        // A continuation whose ordering puts new urns ahead of 'b'.
        publish(['x', 'y', 'a', 'b'], 'q1')

        const s = useSearchStore.getState()
        expect(s.orderedMatchUrns[s.focusedMatchIndex!]).toBe('b')
    })

    it('drops the focus when a NEW query replaces the results', () => {
        publish(['a', 'b', 'c'], 'q1')
        useSearchStore.getState().setFocusedMatchIndex(1)

        publish(['p', 'q'], 'q2')

        expect(useSearchStore.getState().focusedMatchIndex).toBeNull()
    })

    it('drops the focus when the focused match is no longer in the results', () => {
        publish(['a', 'b', 'c'], 'q1')
        useSearchStore.getState().setFocusedMatchIndex(1) // 'b'

        publish(['a', 'c'], 'q1')

        expect(useSearchStore.getState().focusedMatchIndex).toBeNull()
    })

    it('leaves an unfocused list unfocused', () => {
        publish(['a', 'b'], 'q1')
        publish(['a', 'b', 'c'], 'q1')

        expect(useSearchStore.getState().focusedMatchIndex).toBeNull()
    })
})


describe('searchStore — a Connections search steps through its edges', () => {
    function publish(keys: string[], queryHash = 'q') {
        useSearchStore.getState().setResult({
            viewId: 'view-1', matchUrns: ['a', 'b', 'c'], edgeKeys: keys, queryHash,
        })
    }

    it('walks the edges, not the ends', () => {
        publish(['a→b', 'a→c'])
        const store = useSearchStore.getState()
        store.stepFocus('next')
        store.stepFocus('next')
        const s = useSearchStore.getState()
        expect(s.focusedMatchIndex).toBe(1)
        expect(s.orderedEdgeKeys[s.focusedMatchIndex!]).toBe('a→c')
        // Wraps after the second edge, though three ends are highlighted.
        s.stepFocus('next')
        expect(useSearchStore.getState().focusedMatchIndex).toBe(0)
    })

    it('keeps the focused edge across a later page of the same search', () => {
        publish(['a→b', 'a→c'])
        useSearchStore.getState().setFocusedMatchIndex(1)
        publish(['x→a', 'a→b', 'a→c'])
        expect(useSearchStore.getState().focusedMatchIndex).toBe(2)
    })

    it('an entity search after it steps through matches again', () => {
        publish(['a→b'])
        useSearchStore.getState().setResult({ viewId: 'view-1', matchUrns: ['a', 'b'], queryHash: 'q2' })
        expect(useSearchStore.getState().orderedEdgeKeys).toEqual([])
        useSearchStore.getState().stepFocus('next')
        useSearchStore.getState().stepFocus('next')
        expect(useSearchStore.getState().focusedMatchIndex).toBe(1)
    })
})


describe("searchStore — a Connections search's edges, for the canvas", () => {
    const matched = (i: number): MatchedEdge => ({
        key: `k${i}`, id: `e${i}`, source: 'a', target: `b${i}`, edgeType: 'T', sourceChain: [], targetChain: [],
    })

    it('keeps the first edges loaded, as many as the canvas lights, and whether all are', () => {
        const edges = Array.from({ length: MATCHED_EDGES_CAP + 5 }, (_, i) => matched(i))
        useSearchStore.getState().setResult({
            viewId: 'view-1', matchUrns: ['a'], matchedEdges: edges, matchedEdgesComplete: false, queryHash: 'q',
        })
        const s = useSearchStore.getState()
        expect(s.matchedEdges).toHaveLength(MATCHED_EDGES_CAP)
        expect(s.matchedEdges[0].key).toBe('k0')
        expect(s.matchedEdgesComplete).toBe(false)
    })

    it('holds none for an entity search, or once cleared', () => {
        useSearchStore.getState().setResult({ viewId: 'view-1', matchUrns: ['a'], matchedEdges: [matched(1)], queryHash: 'q' })
        useSearchStore.getState().setResult({ viewId: 'view-1', matchUrns: ['a'], queryHash: 'q2' })
        expect(useSearchStore.getState().matchedEdges).toEqual([])
        expect(useSearchStore.getState().matchedEdgesComplete).toBe(true)

        useSearchStore.getState().setResult({ viewId: 'view-1', matchUrns: ['a'], matchedEdges: [matched(1)], queryHash: 'q' })
        useSearchStore.getState().clear()
        expect(useSearchStore.getState().matchedEdges).toEqual([])
    })
})


describe('searchStore.addMatches — matches found outside the pages', () => {
    it('marks them beside the page’s, keeps the counts, and goes with the next result', () => {
        const s = () => useSearchStore.getState()
        s().setResult({
            viewId: 'view-1', matchUrns: ['hit-1'],
            ancestorCounts: [{ urn: 'A', count: 3, breakdown: new Map([['table', 3]]) }], queryHash: 'q1',
        })
        const counts = s().ancestorMatchCounts
        s().addMatches(['hit-2', 'hit-1', 'hit-3'])
        expect([...s().matchUrnSet]).toEqual(['hit-1', 'hit-2', 'hit-3'])
        expect(s().orderedMatchUrns).toEqual(['hit-1', 'hit-2', 'hit-3'])
        expect(s().ancestorMatchCounts).toBe(counts)
        // Nothing new: nothing changes.
        const before = s().matchUrnSet
        s().addMatches(['hit-2'])
        expect(s().matchUrnSet).toBe(before)
        s().setResult({ viewId: 'view-1', matchUrns: ['hit-9'], queryHash: 'q2' })
        expect([...s().matchUrnSet]).toEqual(['hit-9'])
    })
})
