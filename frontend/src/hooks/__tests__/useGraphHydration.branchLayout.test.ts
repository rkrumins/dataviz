/**
 * `useGraphHydration` — a draft's canvas loads the DRAFT's placements, whichever way it opens.
 *
 * The view config in the schema store is Published's until the canvas reads the draft's copy
 * (`rereadBranchView`), which writes the draft's layout and `layoutBranchId` together. Loading
 * before that drew Published's placements under the draft's name: on a fresh open of a draft
 * nothing loaded the draft's afterwards, and on a switch it depended on what re-ran the load.
 *
 * Pinned here:
 *  - a fresh open of a draft loads nothing until the draft's layout is in the store, then
 *    exactly its placements;
 *  - a switch from Published waits the same way;
 *  - a gesture (the layout changes, the marker doesn't) re-fetches nothing.
 */
import { renderHook, waitFor, act } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'

const { mockProvider, EMPTY, state, publishedView, draftView } = vi.hoisted(() => {
  const EMPTY: never[] = []
  const LAYERS = [{ id: 'l1', name: 'Domains', order: 0 }]
  const viewOf = (urn: string, layoutBranchId?: string) => ({
    id: 'v1',
    workspaceId: 'ws1',
    dataSourceId: 'ds1',
    layout: { type: 'reference', referenceLayout: { layers: LAYERS, assignments: { [urn]: { layerId: 'l1' } } } },
    content: { visibleEntityTypes: EMPTY, entityScope: 'curated' },
    ...(layoutBranchId !== undefined ? { layoutBranchId } : {}),
  })
  const publishedView = viewOf('urn:published')
  const draftView = viewOf('urn:draft', 'd1')
  return {
    mockProvider: {
      getNodes: vi.fn(async (opts: { urns?: string[] }) =>
        (opts.urns ?? []).map(urn => ({ urn, entityType: 'thing', displayName: urn, properties: {} }))),
      getEdgesBetween: vi.fn(async () => []),
      getChildren: vi.fn(async () => []),
    },
    EMPTY,
    state: { view: publishedView as Record<string, unknown>, providerVersion: 1 },
    publishedView,
    draftView,
  }
})

vi.mock('@/providers/GraphProviderContext', () => ({
  useGraphProvider: () => mockProvider,
  useGraphProviderContext: () => ({ providerVersion: state.providerVersion }),
}))
vi.mock('@/hooks/useViewSchema', () => ({
  useViewContainmentEdgeTypes: () => EMPTY,
  useViewLineageEdgeTypes: () => EMPTY,
  useViewRootEntityTypes: () => EMPTY,
  useViewEntityTypes: () => EMPTY,
  useViewSchemaIsReady: () => true,
}))
vi.mock('@/store/schema', () => ({
  useActiveView: () => state.view,
  isContainmentEdgeType: () => false,
  normalizeEdgeType: (t: string) => t,
}))

import { useGraphHydration } from '../useGraphHydration'
import { useBranchStore } from '@/store/branchStore'
import { useStagedChangesStore } from '@/store/stagedChangesStore'

const urnsAskedFor = () =>
  mockProvider.getNodes.mock.calls.map((call) => ((call[0] as { urns?: string[] }).urns ?? []).slice().sort())

/** The branch store as the canvas scopes it to view v1. */
function onBranch(currentBranchId: string | null) {
  useBranchStore.setState({
    currentBranchId, mainBranchId: 'main1', activeChangeSet: null,
    workspaceId: 'ws1', dataSourceId: 'ds1', viewId: 'v1',
  } as never)
}

const settle = () => new Promise((resolve) => setTimeout(resolve, 50))

describe('useGraphHydration — waits for the branch\'s own layout', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useStagedChangesStore.setState({ changes: [], _scopeKey: null, _byScope: {} } as never)
    state.view = publishedView
    state.providerVersion = 1
  })

  it('a fresh open of a draft loads nothing until the draft\'s layout is read, then its placements', async () => {
    onBranch('d1')
    const { rerender } = renderHook(() => useGraphHydration({ hydrate: true }))

    await settle()
    expect(urnsAskedFor()).toEqual([])          // Published's placements are not the draft's

    act(() => { state.view = draftView })
    rerender()

    await waitFor(() => expect(urnsAskedFor()).toEqual([['urn:draft']]))
  })

  it('a switch from Published waits for the draft\'s layout the same way', async () => {
    onBranch(null)
    const { rerender } = renderHook(() => useGraphHydration({ hydrate: true }))
    await waitFor(() => expect(urnsAskedFor()).toEqual([['urn:published']]))

    act(() => { onBranch('d1'); state.providerVersion = 2 })
    rerender()
    await settle()
    expect(urnsAskedFor()).toEqual([['urn:published']])   // nothing asked for under the draft yet

    act(() => { state.view = draftView })
    rerender()
    await waitFor(() => expect(urnsAskedFor()).toEqual([['urn:published'], ['urn:draft']]))
  })

  it('a gesture on the draft\'s layout fetches nothing again', async () => {
    onBranch('d1')
    state.view = draftView
    const { rerender } = renderHook(() => useGraphHydration({ hydrate: true }))
    await waitFor(() => expect(urnsAskedFor()).toEqual([['urn:draft']]))

    act(() => {
      state.view = {
        ...draftView,
        layout: { type: 'reference', referenceLayout: {
          layers: [{ id: 'l1', name: 'Domains', order: 0 }],
          assignments: { 'urn:draft': { layerId: 'l1' }, 'urn:dragged': { layerId: 'l1' } },
        } },
      }
    })
    rerender()
    await settle()
    expect(urnsAskedFor()).toEqual([['urn:draft']])
  })
})
