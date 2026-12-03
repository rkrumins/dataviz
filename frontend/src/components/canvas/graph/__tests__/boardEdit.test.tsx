/**
 * Editing on the board, R3.1 — safe with drafts: on Published nothing edits (no builder, nothing
 * staged); in a draft N opens the builder in the board's rail; what a draft makes is drawn inside
 * its parent at once and never asked of the server (it doesn't know it yet); a trace locks edits
 * from the press of T; the command palette is on the board and takes one Esc; the draft's changes
 * wear their marks; and a save gives the new entities their real ids everywhere the board keeps
 * them — the card, the selection, the drawer, what is open — and asks for lineage again.
 */
import 'fake-indexeddb/auto'
import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { ReactFlowProvider } from '@xyflow/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { GraphExplorerCanvas } from '../GraphExplorerCanvas'
import { DEFAULT_SHAPE, ESTATE_TYPES, estateProvider, nodeOf, topLevel, type HarnessReport } from '@/harness/graphFixtures'
import { ProviderOverride } from '@/providers/GraphProviderContext'
import { toCanvasNode } from '@/lib/canvasNodeMapper'
import { useCanvasStore, type LineageEdge } from '@/store/canvas'
import { revealNodeOnCanvas } from '@/store/canvasReveal'
import { useSchemaStore } from '@/store/schema'
import { useBranchStore } from '@/store/branchStore'
import { DEFAULT_FEATURES, useFeaturesStore } from '@/store/features'
import { usePersonaStore } from '@/store/persona'
import { useExplorerTopLevelFeed } from '@/store/graphExplorer'
import { useStagedChangesStore } from '@/store/stagedChangesStore'
import { useHierarchyBuilderStore } from '@/components/canvas/create/hierarchyBuilderStore'
import { useStageEntityCreation } from '@/components/canvas/create/useStageEntityCreation'
import { installJsdomLayout } from '@/test/canvasHarness'
import type { ExplorerStore } from '../state/explorerStore'

const made = vi.hoisted(() => ({ explorers: [] as unknown[] }))
vi.mock('../state/explorerStore', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../state/explorerStore')>()
  return {
    ...actual,
    createExplorerStore: (...args: Parameters<typeof actual.createExplorerStore>) => {
      const store = actual.createExplorerStore(...args)
      made.explorers.push(store)
      return store
    },
  }
})
/** The explorer store the board on screen reads. */
const explorerOf = () => made.explorers.at(-1) as ExplorerStore

const shape = { ...DEFAULT_SHAPE, domains: 3 }
const REAL = 'urn:system:saved-1'
let report: HarnessReport
let restoreFetch = () => {}
/** The `/graph/changes` saves the board sent. */
let saves: Array<{ ops: Array<{ op: string; kind: string; ref?: string }> }> = []

function seed(draft: boolean) {
  usePersonaStore.setState({ mode: 'technical' })
  useFeaturesStore.setState({ values: { ...DEFAULT_FEATURES, graphExplorerEnabled: true, editModeEnabled: true } } as never)
  // A draft is open on this view (its workspace, data source and view), or none is: Published.
  useBranchStore.setState({
    workspaceId: draft ? 'ws' : null, dataSourceId: draft ? 'ds1' : null, viewId: draft ? 'v1' : null,
    currentBranchId: draft ? 'b1' : null, graphId: draft ? 'g1' : null,
  } as never)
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
        id: 'v1', name: 'Estate', workspaceId: 'ws', dataSourceId: 'ds1',
        content: { visibleEntityTypes: [], visibleRelationshipTypes: [], defaultDepth: 3, maxDepth: 10, rootEntityTypes: [] },
        layout: { type: 'graph' }, filters: {}, entityOverrides: {}, isDefault: true,
      }],
    },
  } as never)
  useStagedChangesStore.setState({ changes: [], redoStack: [], past: [], isReviewPanelOpen: false, applyStatus: 'idle' } as never)
  useHierarchyBuilderStore.getState().close()
  const store = useCanvasStore.getState()
  store.forceCloseDrawer()
  store.clearSelection()
  store.setGraph(topLevel(shape).map((id) => toCanvasNode(nodeOf(id, shape))), [] as LineageEdge[])
  store.setHydrationPhase('complete')
  useExplorerTopLevelFeed.getState().reset('v1')
}

function stubFetch(assigned: Record<string, string>) {
  const original = globalThis.fetch
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
    const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })
    if (url.includes('/graph/changes')) {
      saves.push(JSON.parse(String(init?.body ?? '{}')))
      return json({ commitId: 'c1', assigned })
    }
    if (url.includes('/versioning/')) return url.includes('/versioning/resolve') ? json({ graphId: 'g1', mainBranchId: 'main', mainHeadCommitSeq: 1 }) : json({}, 404)
    return json(url.includes('/library') ? { viewId: 'v1', displayRules: [], savedQueries: [], canEdit: true } : {})
  }) as typeof globalThis.fetch
  restoreFetch = () => { globalThis.fetch = original }
}

function board() {
  const provider = estateProvider(shape, 0, report)
  return (
    <MemoryRouter>
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <ProviderOverride value={{
          provider, isLoading: false, error: null, scopeKind: 'ready',
          workspaceId: 'ws', dataSourceId: 'ds1', providerReady: true, providerVersion: 1,
        } as never}>
          <ReactFlowProvider>
            <div style={{ width: 1400, height: 900 }}><GraphExplorerCanvas /></div>
          </ReactFlowProvider>
        </ProviderOverride>
      </QueryClientProvider>
    </MemoryRouter>
  )
}

async function mount({ draft, assigned = {} }: { draft: boolean; assigned?: Record<string, string> }) {
  installJsdomLayout()
  stubFetch(assigned)
  seed(draft)
  made.explorers.length = 0
  saves = []
  report = { childPages: 0, topLevelPages: 0, rollupAsks: 0, edgeAsks: 0, inFlight: 0, maxInFlight: 0, trace: [] }
  const view = render(board())
  await waitFor(() => expect(nodeEl('d:0')).not.toBeNull())
  return view
}

const nodeEl = (id: string) => document.querySelector<HTMLElement>(`.react-flow__node[data-id="${CSS.escape(id)}"]`)
const chevronOf = (id: string) => nodeEl(id)!.querySelector<HTMLButtonElement>('.gx-chevron')!
const press = (key: string, mods: { metaKey?: boolean; shiftKey?: boolean } = {}) =>
  act(async () => { fireEvent.keyDown(document.body, { key, ...mods }) })
const staged = () => useStagedChangesStore.getState().changes
/** Until nothing the board asked for is still on its way. */
const settled = () => waitFor(() => expect(report.inFlight).toBe(0), { timeout: 5000 })
/** Whether the server was ever asked about anything a draft made. */
const askedAboutStaged = () => JSON.stringify(report.trace).includes('urn:staged:')
const changeOf = (id: string) => nodeEl(id)?.querySelector('[data-gx-change]')?.getAttribute('data-gx-change') ?? null

/** Stage a new system in a domain, as the builder does. */
async function stageSystem(parentUrn: string, displayName = 'Ledger Two'): Promise<string> {
  const { result } = renderHook(() => useStageEntityCreation())
  let urn = ''
  await act(async () => { urn = result.current.stageEntity({ entityType: 'system', displayName, parentUrn }) })
  return urn
}

async function openDomain(id: string) {
  await act(async () => { fireEvent.click(chevronOf(id)) })
  await waitFor(() => expect(nodeEl(`${id}/s:0`)).not.toBeNull())
  await settled()
}

beforeEach(() => { vi.useRealTimers(); localStorage.clear() })
afterEach(() => {
  restoreFetch()
  window.history.replaceState(null, '', '/')
})

describe('editing on the board', () => {
  it('on Published, N, ⌘D and Delete do nothing: no builder, nothing staged', async () => {
    await mount({ draft: false })
    await act(async () => { useCanvasStore.getState().selectNode('d:0') })
    await press('n')
    await press('d', { metaKey: true })
    await press('Delete')
    expect(useHierarchyBuilderStore.getState().isOpen).toBe(false)
    expect(screen.queryByText('Add entities')).toBeNull()
    expect(staged()).toHaveLength(0)
    expect(nodeEl('d:0')).not.toBeNull()
  }, 20000)

  it('in a draft, N opens the builder in the board’s rail', async () => {
    await mount({ draft: true })
    await press('n')
    expect(await screen.findByText('Add entities')).toBeInTheDocument()
    expect(useHierarchyBuilderStore.getState().isOpen).toBe(true)
  }, 20000)

  it('steps the builder aside in a trace: the first Esc leaves the trace, and the builder is back', async () => {
    await mount({ draft: true })
    await settled()
    await press('n')
    expect(await screen.findByText('Add entities')).toBeInTheDocument()
    await act(async () => { useCanvasStore.getState().selectNode('d:0') })
    await press('t')
    await waitFor(() => expect(document.querySelector('[data-trace-role]')).not.toBeNull(), { timeout: 8000 })
    expect(screen.queryByText('Add entities')).toBeNull()
    await press('Escape')
    await waitFor(() => expect(document.querySelector('[data-trace-role]')).toBeNull())
    expect(await screen.findByText('Add entities')).toBeInTheDocument()
  }, 30000)

  it('draws what a draft made inside its open parent at once — and never asks the server about it', async () => {
    await mount({ draft: true })
    await openDomain('d:0')
    const urn = await stageSystem('d:0')
    await waitFor(() => expect(nodeEl(urn)).not.toBeNull())
    expect(changeOf(urn)).toBe('added:staged')

    // Opened: nothing to load — no skeletons, no page asked.
    const pages = report.childPages
    await act(async () => { fireEvent.click(chevronOf(urn)) })
    await waitFor(() => expect(chevronOf(urn)).toHaveAttribute('aria-expanded', 'true'))
    await settled()
    expect(document.querySelector('.react-flow__node .gx-skeleton')).toBeNull()
    expect(report.childPages).toBe(pages)

    // Gone to, opened a level below, warmed — still nothing asked of it.
    await act(async () => { revealNodeOnCanvas(urn) })
    await act(async () => { fireEvent.pointerEnter(chevronOf(urn)) })
    await new Promise((r) => setTimeout(r, 400))
    await settled()
    expect(askedAboutStaged()).toBe(false)
  }, 30000)

  it('restores a board holding what a draft made without asking about it', async () => {
    const first = await mount({ draft: true })
    await openDomain('d:0')
    const urn = await stageSystem('d:0')
    await waitFor(() => expect(nodeEl(urn)).not.toBeNull())
    await act(async () => { fireEvent.click(chevronOf(urn)) })
    await waitFor(() => expect(chevronOf(urn)).toHaveAttribute('aria-expanded', 'true'))
    // Leave (its arrangement is kept in this browser), and open the view again.
    first.unmount()
    report.trace!.length = 0
    render(board())
    await waitFor(() => expect(nodeEl(urn)).not.toBeNull())
    await waitFor(() => expect(chevronOf(urn)).toHaveAttribute('aria-expanded', 'true'))
    await settled()
    expect(askedAboutStaged()).toBe(false)
  }, 30000)

  it('locks edits from the press of T: a Delete in the same moment stages nothing', async () => {
    await mount({ draft: true })
    await settled()
    await act(async () => { useCanvasStore.getState().selectNode('d:0') })
    await act(async () => {
      fireEvent.keyDown(document.body, { key: 't' })
      fireEvent.keyDown(document.body, { key: 'Delete' })
    })
    expect(staged()).toHaveLength(0)
  }, 20000)

  it('opens the command palette on the board; Esc closes it first, and the next one leaves the trace', async () => {
    await mount({ draft: true })
    await settled()
    await act(async () => { useCanvasStore.getState().selectNode('d:0') })
    await press('t')
    await waitFor(() => expect(document.querySelector('[data-trace-role]')).not.toBeNull(), { timeout: 8000 })
    await press('p', { metaKey: true, shiftKey: true })
    expect(await screen.findByPlaceholderText(/Type a command or search/)).toBeInTheDocument()
    await press('Escape')
    await waitFor(() => expect(screen.queryByPlaceholderText(/Type a command or search/)).toBeNull())
    expect(document.querySelector('[data-trace-role]')).not.toBeNull()
    await press('Escape')
    await waitFor(() => expect(document.querySelector('[data-trace-role]')).toBeNull())
  }, 30000)

  it('marks the draft’s changes: new, deleted with what it holds, and "changed inside" on a closed container', async () => {
    await mount({ draft: true })
    await openDomain('d:0')
    const urn = await stageSystem('d:0')
    await waitFor(() => expect(changeOf(urn)).toBe('added:staged'))

    // Deleted from the data: marked removed, and so is what it holds.
    await act(async () => { fireEvent.click(chevronOf('d:0/s:1')) })
    await waitFor(() => expect(nodeEl('d:0/s:1/a:0')).not.toBeNull())
    await settled()
    await act(async () => { useCanvasStore.getState().selectNode('d:0/s:1') })
    await press('Delete')
    expect(staged().map((c) => c.type)).toEqual(['create_entity', 'delete_entity'])
    await waitFor(() => expect(nodeEl('d:0/s:1')!.querySelector('[data-gx-change]')).toHaveAttribute('data-gx-change', 'removed:staged'))
    await act(async () => { useCanvasStore.getState().updateNodes(new Map([['d:0/s:1/a:0', { isPending: 'delete' as const }]])) })
    await waitFor(() => expect(changeOf('d:0/s:1/a:0')).toBe('removed:staged'))

    // Closed, the domain says it holds changes; open, it doesn't (they are drawn).
    expect(nodeEl('d:0')!.querySelector('.gx-changed-inside')).toBeNull()
    await act(async () => { fireEvent.click(chevronOf('d:0')) })
    await waitFor(() => expect(nodeEl('d:0')!.querySelector('.gx-changed-inside')).not.toBeNull())
    expect(nodeEl('d:1')!.querySelector('.gx-changed-inside')).toBeNull()
  }, 30000)

  it('saves through Review & Save: the new entity takes its real id on the card, the selection, the drawer and what is open, and lineage is asked again', async () => {
    // The server's answer names the new entity by its temp urn: known once it is staged.
    const assigned: Record<string, string> = {}
    await mount({ draft: true, assigned })
    await openDomain('d:0')
    const urn = await stageSystem('d:0')
    assigned[urn] = REAL
    await waitFor(() => expect(nodeEl(urn)).not.toBeNull())
    await act(async () => { fireEvent.click(chevronOf(urn)) })
    await waitFor(() => expect(chevronOf(urn)).toHaveAttribute('aria-expanded', 'true'))
    await act(async () => {
      useCanvasStore.getState().selectNode(urn)
      useCanvasStore.getState().openNodeDrawer(urn)
    })
    await settled()
    const asks = report.rollupAsks

    await act(async () => { useStagedChangesStore.getState().openReviewPanel() })
    const save = await screen.findByRole('button', { name: /Save 1 change/ })
    await act(async () => { fireEvent.click(save) })
    await waitFor(() => expect(staged()).toHaveLength(0))
    expect(saves).toHaveLength(1)
    expect(saves[0].ops.some((op) => op.op === 'create' && op.kind === 'node')).toBe(true)

    await waitFor(() => expect(nodeEl(REAL)).not.toBeNull())
    expect(nodeEl(urn)).toBeNull()
    const canvas = useCanvasStore.getState()
    expect(canvas.selectedNodeIds).toEqual([REAL])
    expect(canvas.drawerNodeId).toBe(REAL)
    const explorer = explorerOf().getState()
    expect(explorer.expanded.has(REAL)).toBe(true)
    expect([...explorer.expanded].some((id) => id.startsWith('urn:staged:'))).toBe(false)
    await waitFor(() => expect(report.rollupAsks).toBeGreaterThan(asks), { timeout: 5000 })
  }, 30000)
})
