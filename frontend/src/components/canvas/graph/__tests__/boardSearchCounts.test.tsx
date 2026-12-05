/**
 * The search's match counts the board asks, R5.9: once a search has finished with a full ancestor
 * facet, the counts it left out are asked for the containers the board draws or tests — the top
 * level and the children of every open container, drawn or behind a window — not for every loaded
 * one: a closed card's page a hover warmed is not asked until the card opens.
 */
import 'fake-indexeddb/auto'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { SearchQuery, SearchResultPage } from '@/types/search'
import { calls, chevronOf, mount, resetBoard, settled } from './boardEditKit'

beforeEach(() => {
  vi.useRealTimers()
  localStorage.clear()
})
afterEach(resetBoard)

/** Domains of 40 systems, each holding applications: a domain's first page brings all 40. */
const WIDE = { domains: 2, systems: 40, applications: 2, containers: 1, nested: 1, tables: 1, columns: 1, hugeEvery: 1_000_000 }

/** The server's answer: one hit, and an ancestor facet as full as asked (so the counts it left out
 *  are read from the search's session). */
async function searchAdvanced(query: SearchQuery): Promise<SearchResultPage> {
  const specs = query.options?.aggregations ?? []
  return {
    hits: [{
      node: { urn: 'd:0/s:0', displayName: 'System 0', entityType: 'system', properties: {} },
      ancestorPath: [{ urn: 'd:0', displayName: 'Domain 0', entityType: 'domain' }],
    }],
    aggregates: specs.map((spec) => (spec.by !== 'ancestor' ? [] : Array.from({ length: spec.maxBuckets ?? 50 }, (_, i) => ({
      ancestorUrn: `elsewhere:${i}`, ancestorDisplayName: '', ancestorEntityType: 'domain',
      ancestorDepthFromScopeRoot: 0, matchCount: 1, sampleHits: [],
    })))),
    status: 'complete', sessionId: 'sid-1', candidateCount: 1, totalCount: 1,
    truncated: false, deadlineExceeded: false, cacheHit: false, elapsedMs: 1,
  } as SearchResultPage
}
async function searchAncestorCounts(body: { urns: string[] }) {
  return { status: 'complete', counts: Object.fromEntries(body.urns.map((u) => [u, { count: 1 }])) }
}

/** Every container whose count the board asked, in the order asked. */
const asked = () => calls.filter((c) => c.method === 'searchAncestorCounts')
  .flatMap((c) => (JSON.parse(c.args)[0] as { urns: string[] }).urns)
/** Every container whose children the board asked for. */
const paged = () => calls.filter((c) => c.method === 'getChildrenWithEdges').map((c) => JSON.parse(c.args)[0] as string)
const systemsOf = (domain: string) => Array.from({ length: WIDE.systems }, (_, i) => `${domain}/s:${i}`)

describe('the match counts the board asks', () => {
  it('are of the top level and what open containers hold, drawn or not; a warmed page waits until it opens', async () => {
    await mount({ draft: false, more: WIDE, answer: () => ({ searchAdvanced, searchAncestorCounts }) })
    // Opened: its first page brings all 40 (its window draws the first 12 by name).
    await act(async () => { fireEvent.click(chevronOf('d:0')) })
    await waitFor(() => expect(paged()).toContain('d:0'))
    await settled()
    // A hover warms d:1's first page: loaded, d:1 still closed.
    await act(async () => { fireEvent.pointerEnter(chevronOf('d:1')) })
    await waitFor(() => expect(paged()).toContain('d:1'))
    await settled()

    const box = screen.getByRole('combobox', { name: 'Search this view' })
    await act(async () => {
      box.focus()
      fireEvent.change(box, { target: { value: 'System' } })
    })
    // The top level, and all 40 of d:0's systems (12 drawn, 28 behind its window) — none of d:1's.
    await waitFor(() => expect(new Set(asked())).toEqual(new Set(['d:0', 'd:1', ...systemsOf('d:0')])), { timeout: 8000 })
    expect(asked()).toHaveLength(2 + WIDE.systems)

    // Opened, d:1's systems are asked: a set grown with no page landing.
    const pages = paged().length
    await act(async () => { fireEvent.click(chevronOf('d:1')) })
    await waitFor(() => expect(new Set(asked())).toEqual(new Set(['d:0', 'd:1', ...systemsOf('d:0'), ...systemsOf('d:1')])))
    expect(asked()).toHaveLength(2 + 2 * WIDE.systems)
    expect(paged()).toHaveLength(pages)
  }, 30000)
})
