/**
 * The new Graph canvas (preview) starts from the top level alone.
 *
 * With `graphExplorerEnabled` on, a Graph view's load is one structural read —
 * every entity nothing contains, of any type, with its child count — and
 * nothing beneath it: no child pages, no type-based "orphans" (entities whose
 * parent simply wasn't loaded, which drew tables beside domains), no edges
 * among them. The cursor it ends on is kept so the canvas pages on.
 *
 * With it off the load is exactly as before, and the Hierarchy never takes the
 * new path.
 */
import { act, renderHook, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const { mockProvider, view } = vi.hoisted(() => ({
  mockProvider: {
    getNodes: vi.fn(async () => []),
    getNodesPage: vi.fn(),
    getTopLevelNodes: vi.fn(),
    getEdges: vi.fn(async () => []),
    getEdgesBetween: vi.fn(async () => []),
    getChildren: vi.fn(async () => []),
    getChildrenWithEdges: vi.fn(),
  },
  view: { layout: 'graph', containment: ['CONTAINS'] },
}))

vi.mock('@/providers/GraphProviderContext', () => ({
  useGraphProvider: () => mockProvider,
  useGraphProviderContext: () => ({ providerVersion: 1 }),
}))
vi.mock('@/hooks/useViewSchema', () => ({
  useViewContainmentEdgeTypes: () => view.containment,
  useViewLineageEdgeTypes: () => ['FLOWS_TO'],
  useViewRootEntityTypes: () => ['domain'],
  useViewEntityTypes: () => [
    { id: 'domain', hierarchy: { canBeContainedBy: [], canContain: ['system'] } },
    { id: 'system', hierarchy: { canBeContainedBy: ['domain'], canContain: [] } },
  ],
  useViewSchemaIsReady: () => true,
}))
vi.mock('@/store/schema', () => ({
  useActiveView: () => ({ id: 'v-graph', layout: { type: view.layout }, content: {} }),
  isContainmentEdgeType: (edgeType: string, types: string[]) =>
    types.some((t) => t.toUpperCase() === edgeType.toUpperCase()),
  normalizeEdgeType: (e: { data?: { edgeType?: string } }) => (e.data?.edgeType || '').toUpperCase(),
}))
vi.mock('@/config/polling', () => ({
  POLLING_INTERVALS: { providerRetry: 10, providerRetrySlow: 20 },
  PROVIDER_RETRY_MAX_ATTEMPTS: 1,
  withJitter: (ms: number) => ms,
}))

import { useGraphHydration } from '../useGraphHydration'
import { useCanvasStore } from '@/store/canvas'
import { useFeaturesStore } from '@/store/features'
import { useBoardOptOut, useExplorerTopLevelFeed } from '@/store/graphExplorer'

const domain = (i: number) => ({ urn: `urn:d${i}`, entityType: 'domain', displayName: `Domain ${i}`, childCount: 6 })

function setExplorer(on: boolean) {
  useFeaturesStore.setState({ values: { ...useFeaturesStore.getState().values, graphExplorerEnabled: on } } as never)
}

describe('hydration for the new Graph canvas', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    view.layout = 'graph'
    view.containment = ['CONTAINS']
    useCanvasStore.getState().setGraph([], [])
    useExplorerTopLevelFeed.getState().reset(null)
    useBoardOptOut.setState({ views: new Set() })
    mockProvider.getTopLevelNodes.mockImplementation(async () => ({
      nodes: [domain(1), domain(2)], totalCount: 340, hasMore: true, nextCursor: 'Domain 2',
      rootTypeCount: 2, orphanCount: 0,
    }))
    mockProvider.getNodesPage.mockImplementation(async () => ({ nodes: [domain(1)], hasMore: false, nextOffset: 1 }))
    mockProvider.getChildrenWithEdges.mockImplementation(async () => ({
      children: [], containmentEdges: [], lineageEdges: [], totalChildren: 0, hasMore: false,
    }))
  })

  it('reads the top level once and nothing beneath it', async () => {
    setExplorer(true)
    const { result } = renderHook(() => useGraphHydration({ hydrate: true }))
    await waitFor(() => expect(result.current.hydrationStatus).toBe('ready'))
    expect(mockProvider.getTopLevelNodes).toHaveBeenCalledTimes(1)
    expect(mockProvider.getTopLevelNodes).toHaveBeenCalledWith({ limit: 200, includeChildCount: true })
    expect(mockProvider.getNodesPage).not.toHaveBeenCalled()
    expect(mockProvider.getChildrenWithEdges).not.toHaveBeenCalled()
    expect(mockProvider.getEdgesBetween).not.toHaveBeenCalled()
    expect(useCanvasStore.getState().nodes.map((n) => n.id)).toEqual(['urn:d1', 'urn:d2'])
    expect(useCanvasStore.getState().nodes[0].data.childCount).toBe(6)
  })

  it('keeps where the top level ends, so the canvas can page on', async () => {
    setExplorer(true)
    const { result } = renderHook(() => useGraphHydration({ hydrate: true }))
    await waitFor(() => expect(result.current.hydrationStatus).toBe('ready'))
    expect(useExplorerTopLevelFeed.getState()).toMatchObject({
      viewId: 'v-graph', cursor: 'Domain 2', hasMore: true, total: 340, loading: false,
    })
  })

  it('reads every entity as top level where the ontology declares no containment', async () => {
    setExplorer(true)
    view.containment = []
    const { result } = renderHook(() => useGraphHydration({ hydrate: true }))
    await waitFor(() => expect(result.current.hydrationStatus).toBe('ready'))
    expect(mockProvider.getTopLevelNodes).not.toHaveBeenCalled()
    expect(mockProvider.getNodesPage).toHaveBeenCalledWith({ entityTypes: ['domain', 'system'], limit: 200 })
  })

  it('loads a Graph view as before while the preview is off', async () => {
    setExplorer(false)
    const { result } = renderHook(() => useGraphHydration({ hydrate: true }))
    await waitFor(() => expect(result.current.hydrationStatus).toBe('ready'))
    expect(mockProvider.getTopLevelNodes).not.toHaveBeenCalled()
    expect(mockProvider.getNodesPage).toHaveBeenCalled()
    expect(mockProvider.getChildrenWithEdges).toHaveBeenCalled()
    expect(mockProvider.getEdgesBetween).toHaveBeenCalled()
  })

  it('loads a view sent back to the current Graph canvas as that canvas does, and again for the board', async () => {
    setExplorer(true)
    const { result } = renderHook(() => useGraphHydration({ hydrate: true }))
    await waitFor(() => expect(result.current.hydrationStatus).toBe('ready'))
    expect(mockProvider.getTopLevelNodes).toHaveBeenCalledTimes(1)
    expect(mockProvider.getNodesPage).not.toHaveBeenCalled()

    // "Open on the current Graph canvas": the current canvas's load, roots and all beneath them.
    act(() => useBoardOptOut.getState().optOut('v-graph'))
    await waitFor(() => expect(mockProvider.getNodesPage).toHaveBeenCalled())
    await waitFor(() => expect(result.current.hydrationStatus).toBe('ready'))
    expect(mockProvider.getChildrenWithEdges).toHaveBeenCalled()
    expect(mockProvider.getTopLevelNodes).toHaveBeenCalledTimes(1)

    // "Back to the new Graph canvas": the top level alone, as before.
    act(() => useBoardOptOut.getState().optIn('v-graph'))
    await waitFor(() => expect(mockProvider.getTopLevelNodes).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(result.current.hydrationStatus).toBe('ready'))
  })

  it('leaves the Hierarchy on its own load with the preview on', async () => {
    setExplorer(true)
    view.layout = 'hierarchy'
    const { result } = renderHook(() => useGraphHydration({ hydrate: true }))
    await waitFor(() => expect(result.current.hydrationStatus).toBe('ready'))
    expect(mockProvider.getTopLevelNodes).not.toHaveBeenCalled()
    expect(mockProvider.getNodesPage).toHaveBeenCalled()
  })
})
