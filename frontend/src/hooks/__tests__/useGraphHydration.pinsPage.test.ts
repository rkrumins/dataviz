/**
 * A view's pins load a page at a time.
 *
 * Every pin in a view's layout used to load with the view, 100 to a request: an import that
 * pinned 180,000 new roots made each open of the view send 1,800 requests before it drew. A view
 * now loads PINS_LOADED of them; the rest wait for their column's Load more.
 *
 * Pinned here:
 *  - which load with the view: anchors first (an anchored column draws its anchor's children),
 *    then each column's pins in turn, so every column gets some, with pins placed by hand before
 *    those an import placed;
 *  - the rest are a feed per column (`pins:<layerId>`), never reported as not found until asked;
 *  - Load more asks for that column's next pins, reports those the graph no longer holds, and a
 *    failed batch shows Retry and asks again only for what didn't land;
 *  - an open view never asks again for a pin its type page brought.
 */
import { act, renderHook, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const { mockProvider, view, CONTAINS, NONE, DOMAIN_TYPES, ROOTS } = vi.hoisted(() => ({
  mockProvider: {
    getNodes: vi.fn(),
    getNodesPage: vi.fn(),
    getEdges: vi.fn(async () => []),
    getEdgesBetween: vi.fn(async () => []),
    getChildren: vi.fn(async () => []),
    getChildrenWithEdges: vi.fn(async () => ({
      children: [], containmentEdges: [], lineageEdges: [], totalChildren: 0, hasMore: false, nextOffset: 0,
    })),
  },
  view: { current: null as unknown },
  CONTAINS: ['CONTAINS'],
  NONE: [] as string[],
  DOMAIN_TYPES: [{ id: 'domain', hierarchy: { canBeContainedBy: [], canContain: [] } }],
  ROOTS: ['domain'],
}))

vi.mock('@/providers/GraphProviderContext', () => ({
  useGraphProvider: () => mockProvider,
  useGraphProviderContext: () => ({ providerVersion: 1 }),
}))
vi.mock('@/hooks/useViewSchema', () => ({
  useViewContainmentEdgeTypes: () => CONTAINS,
  useViewLineageEdgeTypes: () => NONE,
  useViewRootEntityTypes: () => ROOTS,
  useViewEntityTypes: () => DOMAIN_TYPES,
  useViewSchemaIsReady: () => true,
}))
vi.mock('@/store/schema', () => ({
  useActiveView: () => view.current,
  isContainmentEdgeType: (edgeType: string, types: string[]) =>
    types.some((t) => t.toUpperCase() === edgeType.toUpperCase()),
  normalizeEdgeType: (e: { data?: { edgeType?: string } }) => (e.data?.edgeType || '').toUpperCase(),
}))
vi.mock('@/config/polling', () => ({
  POLLING_INTERVALS: { providerRetry: 10, providerRetrySlow: 20 },
  PROVIDER_RETRY_MAX_ATTEMPTS: 1,
  withJitter: (ms: number) => ms,
}))

import { pinsPage, useGraphHydration } from '../useGraphHydration'
import { PINS_LOADED, useCanvasStore } from '@/store/canvas'
import { normalizeReferenceLayout } from '@/utils/referenceLayout'

const imported = (i: number) => `urn:i:${String(i).padStart(4, '0')}`
const IMPORTED = 2150
/** The import's pins left for later: 2,156 pins, less the 2,000 loaded with the view. */
const LATER = 156
const ANCHOR = 'urn:anchor'
const HAND = ['urn:h:1', 'urn:h:2', 'urn:h:3']
const PICKED = ['urn:p:1', 'urn:p:2']

/** A view: an anchored column, a column an import filled (its three hand pins placed after the
 *  import's), and a hand-picked column. 2,156 pins in all. */
function pinnedView(entityScope: 'curated' | 'all') {
  const assignments: Record<string, { layerId: string; assignedBy?: string }> = { [ANCHOR]: { layerId: 'L0' } }
  for (let i = 0; i < IMPORTED; i++) assignments[imported(i)] = { layerId: 'L1', assignedBy: 'import' }
  for (const u of HAND) assignments[u] = { layerId: 'L1', assignedBy: 'user' }
  for (const u of PICKED) assignments[u] = { layerId: 'L2' }
  return {
    id: 'v1',
    layout: {
      type: 'reference',
      referenceLayout: {
        layers: [
          { id: 'L0', name: 'Anchored', order: 0, entityTypes: [], anchorUrn: ANCHOR },
          { id: 'L1', name: 'Imported', order: 1, entityTypes: entityScope === 'all' ? ['domain'] : [] },
          { id: 'L2', name: 'Picked', order: 2, entityTypes: [] },
        ],
        assignments,
      },
    },
    content: { visibleEntityTypes: ['domain'], entityScope },
  }
}

const node = (urn: string) => ({ urn, entityType: 'domain', displayName: urn, childCount: 0, properties: {} })
/** The graph holds every pin but those listed. */
function serveUrns(missing: Set<string> = new Set()) {
  mockProvider.getNodes.mockImplementation(async (q: { urns?: string[] }) =>
    (q.urns ?? []).filter((u) => !missing.has(u)).map(node))
}
const asked = (from = 0) => (mockProvider.getNodes.mock.calls.slice(from) as unknown as Array<[{ urns?: string[] }]>)
  .flatMap(([q]) => q.urns ?? [])
const held = () => new Set(useCanvasStore.getState().nodes.map((n) => n.id))

async function hydrate() {
  const hydrating = renderHook(() => useGraphHydration({ hydrate: true }))
  await waitFor(() => expect(hydrating.result.current.hydrationStatus).toBe('ready'))
  return renderHook(() => useGraphHydration())   // the canvas's own instance, as in the app
}

describe('pinsPage', () => {
  const layout = (assignments: Record<string, { layerId: string; assignedBy?: 'user' | 'import' }>) => normalizeReferenceLayout({
    layers: [
      { id: 'A', name: 'A', order: 0, entityTypes: [], anchorUrn: 'anchor' },
      { id: 'B', name: 'B', order: 1, entityTypes: [] },
      { id: 'C', name: 'C', order: 2, entityTypes: [] },
    ],
    assignments,
  })

  it('takes the anchors first, then a pin of each column in turn, by hand before by import', () => {
    const { now, later } = pinsPage(layout({
      b1: { layerId: 'B', assignedBy: 'import' }, b2: { layerId: 'B', assignedBy: 'import' },
      bh: { layerId: 'B', assignedBy: 'user' }, c1: { layerId: 'C' }, c2: { layerId: 'C' },
      anchor: { layerId: 'A' },
    }), 4)
    expect(now).toEqual(['anchor', 'bh', 'c1', 'b1'])
    expect(Object.fromEntries(later)).toEqual({ B: ['b2'], C: ['c2'] })
  })

  it('takes every pin when they fit, leaving nothing for later', () => {
    const { now, later } = pinsPage(layout({ b1: { layerId: 'B' }, c1: { layerId: 'C' } }), 10)
    expect(now).toEqual(['b1', 'c1'])
    expect(later.size).toBe(0)
  })

  it('loads a pin to a column the layout no longer lists, after the columns it lists', () => {
    const { now } = pinsPage(layout({ x1: { layerId: 'gone' }, b1: { layerId: 'B' } }), 10)
    expect(now).toEqual(['b1', 'x1'])
  })
})

describe('a view loads a page of its pins', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useCanvasStore.getState().setGraph([], [])
    useCanvasStore.getState().setPlacementsNotFound(null)
    serveUrns()
  })

  it(`asks for ${PINS_LOADED} of its 2,156 pins: the anchor and the hand pins among them`, async () => {
    view.current = pinnedView('curated')
    await hydrate()
    const first = asked()
    expect(first).toHaveLength(PINS_LOADED)
    expect(new Set(first).size).toBe(PINS_LOADED)
    expect(first[0]).toBe(ANCHOR)
    expect(first).toEqual(expect.arrayContaining([...HAND, ...PICKED]))
    expect(useCanvasStore.getState().typeFeeds['pins:L1']).toMatchObject({ offset: 0, hasMore: true, total: LATER })
    expect(useCanvasStore.getState().typeFeeds['pins:L2']).toBeUndefined()
  })

  it('reports none of the pins it has not asked for yet as not found', async () => {
    view.current = pinnedView('curated')
    await hydrate()
    expect(useCanvasStore.getState().placementsNotFound).toEqual({ viewId: 'v1', urns: [] })
  })

  it("Load more asks for that column's next pins, and reports those the graph no longer holds", async () => {
    view.current = pinnedView('curated')
    serveUrns(new Set([imported(IMPORTED - 1)]))
    const canvas = await hydrate()
    const before = mockProvider.getNodes.mock.calls.length
    await act(async () => { await canvas.result.current.loadMoreFeeds(['pins:L1']) })
    const next = asked(before)
    expect(next).toHaveLength(LATER)
    expect(next).toContain(imported(IMPORTED - 1))
    expect(held().size).toBe(2156 - 1)
    expect(useCanvasStore.getState().typeFeeds['pins:L1']).toMatchObject({ offset: LATER, hasMore: false })
    expect(useCanvasStore.getState().placementsNotFound).toEqual({ viewId: 'v1', urns: [imported(IMPORTED - 1)] })
  })

  it('a failed batch offers Retry, and the retry asks only for what did not land', async () => {
    view.current = pinnedView('curated')
    const canvas = await hydrate()
    const before = mockProvider.getNodes.mock.calls.length
    let failed = false
    mockProvider.getNodes.mockImplementation(async (q: { urns?: string[] }) => {
      // The second batch of the column's next pins fails, once.
      if (!failed && q.urns?.includes(imported(IMPORTED - 1))) { failed = true; throw new Error('503') }
      return (q.urns ?? []).map(node)
    })
    await act(async () => { await canvas.result.current.loadMoreFeeds(['pins:L1']) })
    expect(canvas.result.current.failedNodes.has('TYPE:pins:L1')).toBe(true)
    expect(useCanvasStore.getState().typeFeeds['pins:L1']).toMatchObject({ offset: 0, hasMore: true })
    expect(held().size).toBe(PINS_LOADED + 100)   // the batch that answered landed

    const retryFrom = mockProvider.getNodes.mock.calls.length
    await act(async () => { await canvas.result.current.loadMoreFeeds(['pins:L1']) })
    expect(asked(retryFrom)).toHaveLength(56)
    expect(asked(before)).toHaveLength(LATER + 56)
    expect(canvas.result.current.failedNodes.has('TYPE:pins:L1')).toBe(false)
    expect(held().size).toBe(2156)
    expect(useCanvasStore.getState().typeFeeds['pins:L1'].hasMore).toBe(false)
  })

  it('an open view never asks again for a pin its type page brought', async () => {
    view.current = pinnedView('all')
    // The server's Domains: the first 200 pins, then the 156 the view leaves for later.
    const order = [...Array.from({ length: 200 }, (_, i) => imported(i)),
      ...Array.from({ length: LATER }, (_, i) => imported(IMPORTED - LATER + i))]
    mockProvider.getNodesPage.mockImplementation(async (q: { offset?: number; limit?: number }) => {
      const start = q.offset ?? 0
      const rows = order.slice(start, start + (q.limit ?? 200))
      return { nodes: rows.map(node), hasMore: start + rows.length < order.length, nextOffset: start + rows.length,
        totalCount: start === 0 ? order.length : null }
    })
    const canvas = await hydrate()
    const first = asked()
    expect(first).not.toContain(imported(0))                // its type page brought it
    expect(first).toHaveLength(PINS_LOADED - 200)

    await act(async () => { await canvas.result.current.loadMoreFeeds(['domain']) })   // brings the 156
    const before = mockProvider.getNodes.mock.calls.length
    await act(async () => { await canvas.result.current.loadMoreFeeds(['pins:L1']) })
    expect(asked(before)).toEqual([])   // every one is held
    expect(useCanvasStore.getState().typeFeeds['pins:L1'].hasMore).toBe(false)
  })
})
