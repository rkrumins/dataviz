/**
 * The Graph canvas keeps an entity inside its parent when the graph is
 * rewritten under it. A draft save replaces the store's edges wholesale (the
 * saved entity's temporary id becomes its real one) with no more edges than
 * before; the containment maps assumed edges are only ever appended, so the
 * saved child lost its parent and was drawn on its own at the top level.
 */
import { act, render, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { ReactFlowProvider } from '@xyflow/react'
import { describe, expect, it } from 'vitest'

import { GraphCanvas } from '../GraphCanvas'
import { ProviderOverride } from '@/providers/GraphProviderContext'
import { toCanvasNode } from '@/lib/canvasNodeMapper'
import { useCanvasStore, type LineageEdge } from '@/store/canvas'
import { useSchemaStore } from '@/store/schema'
import { installJsdomLayout } from '@/test/canvasHarness'
import type { GraphDataProvider, GraphNode } from '@/providers/GraphDataProvider'

const wire = (urn: string, entityType: string): GraphNode =>
  ({ urn, displayName: urn, entityType, childCount: entityType === 'schema' ? 1 : 0, properties: {} }) as unknown as GraphNode
const contains = (parent: string, child: string): LineageEdge =>
  ({ id: `c:${parent}>${child}`, source: parent, target: child, data: { edgeType: 'CONTAINS', relationship: 'CONTAINS' } }) as LineageEdge

const provider = {
  scopeKey: 'containment',
  getChildren: async () => [],
  getChildrenWithEdges: async () => ({ children: [], containmentEdges: [], lineageEdges: [], totalChildren: 0, hasMore: false, nextCursor: null }),
  getNodes: async () => [],
  getEdges: async () => [],
  getEdgesBetween: async () => [],
  getParent: async () => null,
  getAggregatedEdges: async () => ({ aggregatedEdges: [], totalSourceEdges: 0 }),
} as unknown as GraphDataProvider

const type = (id: string, canContain: string[]) => ({
  id, name: id, pluralName: `${id}s`, description: '', fields: [],
  visual: { icon: 'Box', color: '#6366f1', shape: 'rounded', size: 'md', borderStyle: 'solid', showInMinimap: true },
  hierarchy: { level: 0, canContain, canBeContainedBy: [], defaultExpanded: false, rollUpFields: [] },
  behavior: { selectable: true, draggable: true, expandable: true, traceable: false, clickAction: 'select', doubleClickAction: 'expand' },
})

const card = (id: string) => document.querySelector(`.react-flow__node[data-id="${id}"]`)

describe('GraphCanvas — containment survives a rewrite of the graph', () => {
  it('keeps a saved child inside its collapsed parent', async () => {
    installJsdomLayout()
    useSchemaStore.setState({
      activeViewId: 'v1',
      schema: {
        id: 's', name: 's', version: '1',
        entityTypes: [type('schema', ['table']), type('table', [])],
        relationshipTypes: [], globalVisuals: {},
        containmentEdgeTypes: ['CONTAINS'], lineageEdgeTypes: ['TRANSFORMS'],
        rootEntityTypes: [], defaultViewId: 'v1',
        views: [{
          id: 'v1', name: 'View', workspaceId: 'ws', dataSourceId: 'ds',
          content: { visibleEntityTypes: [], visibleRelationshipTypes: [], defaultDepth: 3, maxDepth: 10, rootEntityTypes: [] },
          layout: { type: 'graph' }, filters: {}, entityOverrides: {}, isDefault: true,
        }],
      },
    } as never)
    const store = useCanvasStore.getState()
    store.setGraph(
      [toCanvasNode(wire('sales', 'schema')), toCanvasNode(wire('tmp-orders', 'table'))],
      [contains('sales', 'tmp-orders')],
    )
    store.setHydrationPhase('complete')

    render(
      <MemoryRouter>
        <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
          <ProviderOverride value={{
            provider, isLoading: false, error: null, scopeKind: 'ready',
            workspaceId: 'ws', dataSourceId: 'ds', providerReady: true, providerVersion: 1,
          } as never}>
            <ReactFlowProvider>
              <GraphCanvas />
            </ReactFlowProvider>
          </ProviderOverride>
        </QueryClientProvider>
      </MemoryRouter>,
    )
    await waitFor(() => { if (!card('sales')) throw new Error('no cards yet') }, { timeout: 4000 })
    expect(card('tmp-orders')).toBeNull()

    // The save: the child's temporary id becomes its real one — the same number of edges.
    act(() => {
      useCanvasStore.getState().setNodesAndEdges(
        [toCanvasNode(wire('sales', 'schema')), toCanvasNode(wire('orders', 'table'))],
        [contains('sales', 'orders')],
      )
    })
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 50)) })

    expect(card('sales')).not.toBeNull()
    expect(card('orders')).toBeNull()
  }, 20000)
})
