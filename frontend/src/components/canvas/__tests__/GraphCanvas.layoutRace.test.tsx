/**
 * A layout that finishes after a newer one started never overwrites it. When
 * an expand's children land while the previous layout is still running, the
 * older run used to resolve last and redraw the older set — the new children
 * vanished, and nothing laid them out again.
 */
import { act, render, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { ReactFlowProvider, type Node } from '@xyflow/react'
import { describe, expect, it, vi } from 'vitest'

import { GraphCanvas } from '../GraphCanvas'
import { ProviderOverride } from '@/providers/GraphProviderContext'
import { toCanvasNode } from '@/lib/canvasNodeMapper'
import { useCanvasStore } from '@/store/canvas'
import { useSchemaStore } from '@/store/schema'
import { installJsdomLayout } from '@/test/canvasHarness'
import type { GraphDataProvider, GraphNode } from '@/providers/GraphDataProvider'

/** Each layout the canvas asks for, held until the test settles it. */
const pending: Array<{ nodes: Node[]; settle: (nodes: Node[]) => void }> = []
vi.mock('@/hooks/useElkLayout', () => ({
  useElkLayout: () => ({
    applyLayout: (nodes: Node[]) => new Promise<Node[]>((resolve) => { pending.push({ nodes, settle: resolve }) }),
    isLayouting: false,
    direction: 'LR',
    toggleDirection: () => {},
  }),
}))

const wire = (urn: string): GraphNode =>
  ({ urn, displayName: urn, entityType: 'table', childCount: 0, properties: {} }) as unknown as GraphNode

const provider = {
  scopeKey: 'layout-race',
  getChildren: async () => [],
  getChildrenWithEdges: async () => ({ children: [], containmentEdges: [], lineageEdges: [], totalChildren: 0, hasMore: false, nextCursor: null }),
  getNodes: async () => [],
  getEdges: async () => [],
  getEdgesBetween: async () => [],
  getParent: async () => null,
  getAggregatedEdges: async () => ({ aggregatedEdges: [], totalSourceEdges: 0 }),
} as unknown as GraphDataProvider

const card = (id: string) => document.querySelector<HTMLElement>(`.react-flow__node[data-id="${id}"]`)
/** Lay a set out in a row, `dx` apart. */
const row = (nodes: Node[], dx: number) => nodes.map((n, i) => ({ ...n, position: { x: i * dx, y: 0 } }))

describe('GraphCanvas — layouts that finish out of order', () => {
  it('draws the newest visible set, whatever order its layouts finish in', async () => {
    installJsdomLayout()
    useSchemaStore.setState({
      activeViewId: 'v1',
      schema: {
        id: 's', name: 's', version: '1',
        entityTypes: [{
          id: 'table', name: 'Table', pluralName: 'Tables', description: '', fields: [],
          visual: { icon: 'Table', color: '#6366f1', shape: 'rounded', size: 'md', borderStyle: 'solid', showInMinimap: true },
          hierarchy: { level: 0, canContain: [], canBeContainedBy: [], defaultExpanded: false, rollUpFields: [] },
          behavior: { selectable: true, draggable: true, expandable: false, traceable: false, clickAction: 'select', doubleClickAction: 'expand' },
        }],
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
    store.setGraph([toCanvasNode(wire('orders'))], [])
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
    await waitFor(() => { if (pending.length < 1) throw new Error('no layout asked for yet') })

    // A second entity lands while the first layout still runs: a second layout starts.
    act(() => { useCanvasStore.getState().addNodes([toCanvasNode(wire('returns'))]) })
    await waitFor(() => { if (pending.length < 2) throw new Error('no second layout yet') })

    const [older, newer] = pending
    await act(async () => { newer.settle(row(newer.nodes, 400)) })
    await act(async () => { older.settle(row(older.nodes, 0)) })

    // The newer set stays drawn: both entities, laid out by the newer run.
    await waitFor(() => { if (!card('returns')) throw new Error('the newer set was overwritten') })
    expect(card('orders')).not.toBeNull()
  }, 20000)
})
