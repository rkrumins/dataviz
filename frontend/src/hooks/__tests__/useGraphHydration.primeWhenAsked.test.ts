/**
 * The lineage of landed rows, read only for the rows asked for (`primeWhenAsked`).
 *
 * A child page's rows have their lineage to the rest of the canvas read once the loads that brought
 * them settle (see `primeSettled`): every row of every page. The Graph board draws a window of a
 * container's children — 12 of a page of 100 — and a page a hover warms draws none: it names the
 * rows it draws (`primeRows`), and only those are read, each once. Without the option, every landed
 * row is read, as before.
 */
import { act, renderHook, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const ANCHOR = 'urn:e:anchor'
const kid = (i: number) => `urn:e:k${String(i).padStart(3, '0')}`

const { mockProvider } = vi.hoisted(() => ({
  mockProvider: {
    getNodes: vi.fn(async () => [] as unknown[]),
    getEdgesBetween: vi.fn(async () => [] as unknown[]),
    getChildren: vi.fn(async () => []),
    getChildrenWithEdges: vi.fn(),
    getEdges: vi.fn<(q: { sourceUrns?: string[]; targetUrns?: string[] }) => Promise<unknown[]>>(async () => []),
  },
}))

vi.mock('@/providers/GraphProviderContext', () => ({
  useGraphProvider: () => mockProvider,
  useGraphProviderContext: () => ({ providerVersion: 1 }),
}))
vi.mock('@/hooks/useViewSchema', () => ({
  useViewContainmentEdgeTypes: () => ['CONTAINS'],
  useViewLineageEdgeTypes: () => ['FLOWS_TO'],
  useViewRootEntityTypes: () => ['domain'],
  useViewEntityTypes: () => [
    { id: 'domain', hierarchy: { canBeContainedBy: [], canContain: ['system'] } },
    { id: 'system', hierarchy: { canBeContainedBy: ['domain'], canContain: [] } },
  ],
  useViewSchemaIsReady: () => true,
}))
vi.mock('@/store/schema', () => ({
  useActiveView: () => ({
    id: 'v-prime',
    layout: {
      type: 'reference',
      referenceLayout: {
        layers: [{ id: 'L1', name: 'Anchor', anchorUrn: ANCHOR }],
        assignments: { [ANCHOR]: { layerId: 'L1' } },
      },
    },
    content: { visibleEntityTypes: ['domain', 'system'], entityScope: 'curated' },
  }),
  isContainmentEdgeType: (edgeType: string, types: string[]) =>
    types.some((t) => t.toUpperCase() === edgeType.toUpperCase()),
  normalizeEdgeType: (e: { data?: { edgeType?: string } }) => (e.data?.edgeType || '').toUpperCase(),
}))

import { useGraphHydration } from '../useGraphHydration'
import { useCanvasStore } from '@/store/canvas'

function page(from: number, count: number, total: number) {
  const idx = Array.from({ length: count }, (_, k) => from + k)
  const last = idx[idx.length - 1]
  const hasMore = last < total - 1
  return {
    children: idx.map(i => ({ urn: kid(i), entityType: 'system', displayName: `k${i}` })),
    containmentEdges: idx.map(i => ({ id: `c${i}`, sourceUrn: ANCHOR, targetUrn: kid(i), edgeType: 'CONTAINS' })),
    lineageEdges: [],
    totalChildren: total,
    hasMore,
    nextCursor: hasMore ? `after:${last}` : null,
  }
}

/** The rows whose lineage was read, per read (out and in). */
const primed = () => (mockProvider.getEdges.mock.calls as unknown as Array<[{ sourceUrns?: string[]; targetUrns?: string[] }]>)
  .map(([q]) => q.sourceUrns ?? q.targetUrns ?? [])
/** Page two of the anchor: its 50 rows. */
const PAGE_TWO = Array.from({ length: 50 }, (_, k) => kid(100 + k))

/** Mounts the canvas's hydration (the anchor's first page), then a second caller that loads page
 *  two of the anchor — reading nothing for what came before. */
async function pageTwoLanded(options?: { primeWhenAsked?: boolean }) {
  const root = renderHook(() => useGraphHydration({ hydrate: true }))
  await waitFor(() => expect(root.result.current.hydrationStatus).toBe('ready'))
  await new Promise(r => setTimeout(r, 0))
  mockProvider.getEdges.mockClear()
  const canvas = renderHook(() => useGraphHydration(options))
  await act(async () => { await canvas.result.current.loadChildren(ANCHOR) })
  expect(useCanvasStore.getState()._nodeIndex.has(PAGE_TWO[0])).toBe(true)
  return canvas
}

/** What a read started now has had time to ask. */
const settle = () => act(async () => { await new Promise(r => setTimeout(r, 20)) })

describe('the lineage of landed rows, read for the rows asked for', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useCanvasStore.getState().setGraph([], [])
    mockProvider.getNodes.mockImplementation(async () => [
      { urn: ANCHOR, entityType: 'domain', displayName: 'Anchor', childCount: 150 },
    ])
    mockProvider.getChildrenWithEdges.mockImplementation(async (_u: string, o: { offset?: number }) => {
      const from = o.offset ?? 0
      return page(from, Math.min(100, 150 - from), 150)
    })
  })

  it('reads every landed row without the option, as before', async () => {
    await pageTwoLanded()
    // Each row read once out and once in (25 rows to a read).
    await waitFor(() => expect(primed().flat()).toHaveLength(2 * PAGE_TWO.length))
    expect(primed().flat().sort()).toEqual([...PAGE_TWO, ...PAGE_TWO].sort())
  })

  it('reads none of a landed page until its rows are asked for, then only those, each once', async () => {
    const canvas = await pageTwoLanded({ primeWhenAsked: true })
    await settle()
    expect(primed()).toEqual([])

    // Two of its rows drawn, and one the canvas never loaded.
    act(() => canvas.result.current.primeRows([PAGE_TWO[0], PAGE_TWO[1], 'urn:e:elsewhere']))
    await waitFor(() => expect(primed().length).toBe(2))
    expect(primed()).toEqual([[PAGE_TWO[0], PAGE_TWO[1]], [PAGE_TWO[0], PAGE_TWO[1]]])

    // Asked again with the next ones: only what was not read yet.
    act(() => canvas.result.current.primeRows(PAGE_TWO.slice(0, 4)))
    await waitFor(() => expect(primed().length).toBe(4))
    expect(primed().slice(2)).toEqual([[PAGE_TWO[2], PAGE_TWO[3]], [PAGE_TWO[2], PAGE_TWO[3]]])
    act(() => canvas.result.current.primeRows(PAGE_TWO.slice(0, 4)))
    await settle()
    expect(primed().length).toBe(4)
  })

  it('forgets the rows waiting once the graph is replaced', async () => {
    const canvas = await pageTwoLanded({ primeWhenAsked: true })
    act(() => { useCanvasStore.getState().setGraph([], []) })
    act(() => canvas.result.current.primeRows(PAGE_TWO))
    await settle()
    expect(primed()).toEqual([])
  })
})
