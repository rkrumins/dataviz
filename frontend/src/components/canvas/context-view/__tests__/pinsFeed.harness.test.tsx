/**
 * A column's pins that didn't load with the view, on the REAL Context View canvas: the column
 * counts them in its total, and its Load more brings them in.
 *
 * A view loads PINS_LOADED of its pins (useGraphHydration's pinsPage); the rest wait in a feed per
 * column (`pins:<layerId>`). A hand-picked column says how many it holds of how many, and offers
 * Load more until every one has loaded. A column that also loads by type keeps its type totals,
 * which count its pins of those types already.
 */
import { act, fireEvent, within } from '@testing-library/react'
import { beforeEach, describe, expect, it } from 'vitest'
import { renderCanvasWithTrace, type TraceCanvasHarness } from '@/test/canvasHarness'
import { useCanvasStore, type TypeFeedState } from '@/store/canvas'
import { usePersonaStore } from '@/store/persona'
import type { LensWalkModel, LensWalkNode } from '@/components/canvas/context-view/lens/closure-adapter'
import type { ViewLayerConfig } from '@/types/schema'
import type { GraphDataProvider, GraphNode } from '@/providers/GraphDataProvider'

const wn = (urn: string): LensWalkNode => ({
  id: urn, type: 'default', position: { x: 0, y: 0 },
  data: { urn, label: urn, type: 'domain', childCount: 0 }, urn, displayName: urn, entityType: 'domain',
}) as unknown as LensWalkNode
const gn = (urn: string): GraphNode => ({ urn, displayName: urn, entityType: 'domain', childCount: 0, properties: {} }) as unknown as GraphNode

/** Two hand-picked Domains loaded with the view, and two more the import pinned after them. */
function estate() {
  const model: LensWalkModel = {
    focusUrn: 'Sales', nodes: [wn('Sales'), wn('Ops')], lineageEdges: [], containmentEdges: [],
    upstreamUrns: new Set(), downstreamUrns: new Set(), frontierUp: [], frontierDown: [],
    truncated: false, truncationReason: null, seedTruncated: false, seedCursor: null,
  }
  const layers: ViewLayerConfig[] = [{ id: 'picked', name: 'Picked', order: 0, entityTypes: [] }]
  const assignments = {
    Sales: { layerId: 'picked' }, Ops: { layerId: 'picked' },
    Later1: { layerId: 'picked', assignedBy: 'import' }, Later2: { layerId: 'picked', assignedBy: 'import' },
  }
  return { model, layers, assignments }
}

/** The graph holds the pins the view left for later, as well as those it loaded. */
const holdingLater = (p: GraphDataProvider): GraphDataProvider => ({
  ...p,
  getNodes: async (q) => [...(await p.getNodes(q)), ...(q?.urns ?? []).filter((u) => u.startsWith('Later')).map(gn)],
}) as GraphDataProvider

const PENDING: TypeFeedState = { entityTypes: [], offset: 0, hasMore: true, total: 2, pins: { layerId: 'picked', urns: ['Later1', 'Later2'] } }

const column = () => document.querySelector<HTMLElement>('[data-layer-id="picked"].group\\/column')!
const pill = () => within(column()).getByTitle(/in this layer/)
const loadMore = () => within(column()).queryByRole('button', { name: 'Load more' })

async function openWithPending(): Promise<TraceCanvasHarness> {
  const h = await renderCanvasWithTrace(estate(), { focus: 'Sales', deferTrace: true, wrapProvider: holdingLater })
  act(() => { useCanvasStore.getState().setTypeFeed('pins:picked', PENDING) })
  await h.settle()
  return h
}

beforeEach(() => {
  usePersonaStore.setState({ mode: 'technical' })
})

describe("a column's pins that didn't load with the view", () => {
  it('are counted in its total, with Load more', async () => {
    await openWithPending()
    expect(pill().textContent).toBe('2/4')
    expect(loadMore()).toBeInTheDocument()
  }, 30000)

  it('Load more brings them in, and then there is nothing more to load', async () => {
    const h = await openWithPending()
    await act(async () => { fireEvent.click(loadMore()!) })
    await h.settle()
    expect(document.getElementById('layer-node-Later1')).not.toBeNull()
    expect(document.getElementById('layer-node-Later2')).not.toBeNull()
    expect(pill().textContent).toBe('4/4')
    expect(loadMore()).toBeNull()
  }, 30000)
})
