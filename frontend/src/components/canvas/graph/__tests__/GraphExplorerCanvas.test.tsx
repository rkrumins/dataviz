/**
 * The new Graph canvas, mounted for real over the harness's generated estate: it starts from the
 * top level; a chevron opens its entity in place, fetching its first page once, its children drawn
 * inside it; a second press closes it; Close all goes back to the top level; Tree draws structure
 * lines; and nothing the reader does writes the canvas store's nodes.
 */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { ReactFlowProvider } from '@xyflow/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { GraphExplorerCanvas } from '../GraphExplorerCanvas'
import { DEFAULT_SHAPE, ESTATE_TYPES, estateProvider, nodeOf, topLevel, type HarnessReport } from '@/harness/graphFixtures'
import { ProviderOverride } from '@/providers/GraphProviderContext'
import { toCanvasNode } from '@/lib/canvasNodeMapper'
import { useCanvasStore, type LineageEdge } from '@/store/canvas'
import { useSchemaStore } from '@/store/schema'
import { useBranchStore } from '@/store/branchStore'
import { DEFAULT_FEATURES, useFeaturesStore } from '@/store/features'
import { usePersonaStore } from '@/store/persona'
import { useExplorerTopLevelFeed } from '@/store/graphExplorer'
import { installJsdomLayout } from '@/test/canvasHarness'

const shape = { ...DEFAULT_SHAPE, domains: 3 }
let report: HarnessReport
let restoreFetch = () => {}

function seed() {
  usePersonaStore.setState({ mode: 'technical' })
  useFeaturesStore.setState({ values: { ...DEFAULT_FEATURES, graphExplorerEnabled: true } } as never)
  useBranchStore.setState({ workspaceId: null, dataSourceId: null, viewId: null, currentBranchId: null } as never)
  useSchemaStore.setState({
    activeViewId: 'v1',
    schema: {
      id: 's', name: 's', version: '1',
      entityTypes: ESTATE_TYPES.map((t, level) => ({
        id: t.id, name: t.name, pluralName: t.plural, description: '', fields: [],
        visual: { icon: t.icon, color: t.color, shape: 'rounded', size: 'md', borderStyle: 'solid', showInMinimap: true },
        hierarchy: { level, canContain: [...t.holds], canBeContainedBy: [], defaultExpanded: false, rollUpFields: [] },
        behavior: { selectable: true, draggable: true, expandable: t.holds.length > 0, traceable: true, clickAction: 'select', doubleClickAction: 'expand' },
      })),
      relationshipTypes: [], globalVisuals: {},
      containmentEdgeTypes: ['CONTAINS'], lineageEdgeTypes: ['FLOWS_TO'],
      rootEntityTypes: ['domain'], defaultViewId: 'v1',
      views: [{
        id: 'v1', name: 'Estate', workspaceId: 'ws',
        content: { visibleEntityTypes: [], visibleRelationshipTypes: [], defaultDepth: 3, maxDepth: 10, rootEntityTypes: [] },
        layout: { type: 'graph' }, filters: {}, entityOverrides: {}, isDefault: true,
      }],
    },
  } as never)
  const store = useCanvasStore.getState()
  store.forceCloseDrawer()
  store.clearSelection()
  store.setGraph(topLevel(shape).map((id) => toCanvasNode(nodeOf(id, shape))), [] as LineageEdge[])
  store.setHydrationPhase('complete')
  useExplorerTopLevelFeed.getState().reset('v1')
}

function stubFetch() {
  const original = globalThis.fetch
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
    const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })
    if (url.includes('/versioning/')) return url.includes('/versioning/resolve') ? json({ graphId: 'g1', mainBranchId: 'main', mainHeadCommitSeq: 1 }) : json({}, 404)
    return json(url.includes('/library') ? { viewId: 'v1', displayRules: [], savedQueries: [], canEdit: true } : {})
  }) as typeof globalThis.fetch
  restoreFetch = () => { globalThis.fetch = original }
}

async function mount() {
  installJsdomLayout()
  stubFetch()
  seed()
  report = { childPages: 0, topLevelPages: 0, inFlight: 0, maxInFlight: 0 }
  const provider = estateProvider(shape, 0, report)
  render(
    <MemoryRouter>
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <ProviderOverride value={{
          provider, isLoading: false, error: null, scopeKind: 'ready',
          workspaceId: 'ws', dataSourceId: null, providerReady: true, providerVersion: 1,
        } as never}>
          <ReactFlowProvider>
            <div style={{ width: 1400, height: 900 }}><GraphExplorerCanvas /></div>
          </ReactFlowProvider>
        </ProviderOverride>
      </QueryClientProvider>
    </MemoryRouter>,
  )
  await waitFor(() => expect(nodeEl('d:0')).not.toBeNull())
}

const nodeEl = (id: string) => document.querySelector<HTMLElement>(`.react-flow__node[data-id="${id}"]`)
const chevronOf = (id: string) => nodeEl(id)!.querySelector<HTMLButtonElement>('.gx-chevron')!

beforeEach(() => vi.useRealTimers())
afterEach(() => restoreFetch())

describe('GraphExplorerCanvas', () => {
  it('starts from the top level alone', async () => {
    await mount()
    expect(document.querySelectorAll('.react-flow__node')).toHaveLength(3)
    expect(chevronOf('d:0')).toHaveAttribute('aria-expanded', 'false')
    expect(report.childPages).toBe(0)
  }, 20000)

  it('opens an entity in place: its first page fetched once, its children inside it', async () => {
    await mount()
    await act(async () => { fireEvent.click(chevronOf('d:0')) })
    await waitFor(() => expect(nodeEl('d:0/s:0')).not.toBeNull())
    expect(chevronOf('d:0')).toHaveAttribute('aria-expanded', 'true')
    expect(report.childPages).toBe(1)
    // Drawn inside the frame: React Flow sub-flow children.
    expect(document.querySelectorAll('.react-flow__node').length).toBe(3 + shape.systems)
    expect(screen.getByRole('button', { name: 'Close Finance' })).toBeInTheDocument()
  }, 20000)

  it('closes what it opened, and goes back to the top level from Close all', async () => {
    await mount()
    await act(async () => { fireEvent.click(chevronOf('d:0')) })
    await waitFor(() => expect(nodeEl('d:0/s:0')).not.toBeNull())
    await act(async () => { fireEvent.click(chevronOf('d:0')) })
    await waitFor(() => expect(nodeEl('d:0/s:0')).toBeNull())
    await act(async () => { fireEvent.click(chevronOf('d:1')) })
    await waitFor(() => expect(nodeEl('d:1/s:0')).not.toBeNull())
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: /Close all/ })) })
    await waitFor(() => expect(document.querySelectorAll('.react-flow__node')).toHaveLength(3))
  }, 20000)

  it('hangs what is open below its card in the Tree arrangement, keeping it open', async () => {
    // (Its structure lines need measured handles, which jsdom has none of: the harness draws them.)
    await mount()
    await act(async () => { fireEvent.click(chevronOf('d:0')) })
    await waitFor(() => expect(nodeEl('d:0/s:0')).not.toBeNull())
    expect(nodeEl('d:0')!.querySelector('.gx-frame')).not.toBeNull()
    await act(async () => { fireEvent.click(screen.getByRole('radio', { name: 'Tree' })) })
    await waitFor(() => expect(nodeEl('d:0')!.querySelector('.gx-frame')).toBeNull())
    expect(nodeEl('d:0')!.querySelector('.gx-card')).not.toBeNull()
    expect(nodeEl('d:0/s:0')).not.toBeNull()
    expect(chevronOf('d:0')).toHaveAttribute('aria-expanded', 'true')
  }, 20000)

  it('never writes the canvas store’s nodes for what the reader opens', async () => {
    await mount()
    await act(async () => { fireEvent.click(chevronOf('d:0')) })
    await waitFor(() => expect(nodeEl('d:0/s:0')).not.toBeNull())
    const loaded = useCanvasStore.getState().nodes
    await act(async () => { fireEvent.click(chevronOf('d:0')) })
    // Closing changed the board, not what is loaded.
    expect(useCanvasStore.getState().nodes).toBe(loaded)
  }, 20000)
})
