/**
 * A trace on the board — the gate: a trace is a second frame, never a write. From the press of T
 * the board is locked (nothing opens, nothing is edited) while the walk runs; it draws in Flow's
 * hop columns, upstream left of what was traced and downstream right; opening a card or changing
 * the depth touches only the trace (no page asked, no closure asked again); and leaving it (Esc)
 * gives the board back exactly: no canvas-store write of its nodes or edges, no explorer write, the
 * same cards, the reader's selection and camera.
 *
 * And what outlives one trace (the trace's session): each trace of the view is kept in its history
 * with its depth and what was open, to go back and forward through or pick up again; a link opens
 * one for someone else; a trace kept in this browser opens again — none of it a store write.
 */
import 'fake-indexeddb/auto'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { ReactFlowProvider, useStoreApi } from '@xyflow/react'
import { useEffect } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { GraphExplorerCanvas } from '../GraphExplorerCanvas'
import { DEFAULT_SHAPE, ESTATE_TYPES, estateProvider, nameOf as estateName, nodeOf, topLevel, type HarnessReport } from '@/harness/graphFixtures'
import { currentTraceEntry, hydrateTraceHistory } from '@/hooks/lib/traceHistoryStack'
import { buildTraceShareLink, decodeTraceShare } from '@/hooks/lib/traceShareCodec'
import { ProviderOverride } from '@/providers/GraphProviderContext'
import { toCanvasNode } from '@/lib/canvasNodeMapper'
import { useCanvasStore, type LineageEdge } from '@/store/canvas'
import { revealNodeOnCanvas } from '@/store/canvasReveal'
import { useNotificationStore } from '@/components/ui/notifications'
import { useSchemaStore } from '@/store/schema'
import { useBranchStore } from '@/store/branchStore'
import { DEFAULT_FEATURES, useFeaturesStore } from '@/store/features'
import { usePersonaStore } from '@/store/persona'
import { useExplorerTopLevelFeed } from '@/store/graphExplorer'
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

/** How many times the board has asked React Flow to fit its view, from when it was last zeroed: each
 *  `fitView` queues one, whichever instance asks. */
const fits = { count: 0 }
function FitCounter() {
  const store = useStoreApi()
  useEffect(() => store.subscribe((s, prev) => { if (s.fitViewQueued && !prev.fitViewQueued) fits.count++ }), [store])
  return null
}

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

async function mount(latency = 0) {
  installJsdomLayout()
  stubFetch()
  seed()
  made.explorers.length = 0
  report = { childPages: 0, topLevelPages: 0, rollupAsks: 0, edgeAsks: 0, inFlight: 0, maxInFlight: 0, trace: [] }
  const provider = estateProvider(shape, latency, report)
  render(
    <MemoryRouter>
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <ProviderOverride value={{
          provider, isLoading: false, error: null, scopeKind: 'ready',
          workspaceId: 'ws', dataSourceId: null, providerReady: true, providerVersion: 1,
        } as never}>
          <ReactFlowProvider>
            <div style={{ width: 1400, height: 900 }}><GraphExplorerCanvas /></div>
            <FitCounter />
          </ReactFlowProvider>
        </ProviderOverride>
      </QueryClientProvider>
    </MemoryRouter>,
  )
  await waitFor(() => expect(nodeEl('d:0')).not.toBeNull())
  return provider
}

const nodeEl = (id: string) => document.querySelector<HTMLElement>(`.react-flow__node[data-id="${id}"]`)
const xOf = (id: string) => Number(/translate\(([-\d.]+)px/.exec(nodeEl(id)!.style.transform)?.[1])

beforeEach(() => { vi.useRealTimers(); localStorage.clear() })
afterEach(() => {
  restoreFetch()
  window.history.replaceState(null, '', '/')
})

const cameraNow = () => document.querySelector<HTMLElement>('.react-flow__viewport')!.style.transform
/** The camera once the board holds still. It frames itself when first drawn, and once more after its
 *  lineage lands, gliding there: read mid-glide, the camera is neither where the board comes to rest
 *  nor what a trace begun then gives back. */
async function stillCamera(): Promise<string> {
  await waitFor(() => expect((window as unknown as { __gxLineageSettled?: boolean }).__gxLineageSettled).toBe(true), { timeout: 8000 })
  let last = cameraNow()
  for (let i = 0; i < 15; i++) {
    await act(async () => { await new Promise((r) => setTimeout(r, 400)) })
    const now = cameraNow()
    if (now === last) return now
    last = now
  }
  return last
}
const chevronOf = (id: string) => nodeEl(id)!.querySelector<HTMLButtonElement>('.gx-chevron')!
const drawnIds = () => [...document.querySelectorAll<HTMLElement>('.react-flow__node')].map((el) => el.dataset.id!).sort()
const closures = () => report.trace!.filter((c) => c.method === 'traceClosure').length
const press = (key: string) => act(async () => { fireEvent.keyDown(document.body, { key }) })
/** Until nothing the board asked for is still on its way. */
const settled = () => waitFor(() => expect(report.inFlight).toBe(0), { timeout: 5000 })

/** Fed from two Finance columns, feeding one in Marketing (the estate's tiers). */
const FOCUS = 'd:1/s:0/a:1/c:0/n:0/t:0/col:0'
const FOCUS_TABLE = 'd:1/s:0/a:1/c:0/n:0/t:0'
const UP = ['d:0/s:0/a:4/c:0/n:0/t:0', 'd:0/s:6/a:0/c:0/n:0/t:0']
const DOWN = 'd:2/s:0/a:0/c:0/n:0/t:0'

/** Every replacement of the canvas store's nodes or edges, from now. */
function storeWrites() {
  const writes = { nodes: 0, edges: 0 }
  const stop = useCanvasStore.subscribe((s, prev) => {
    if (s.nodes !== prev.nodes) writes.nodes++
    if (s.edges !== prev.edges) writes.edges++
  })
  return { writes, stop }
}

describe('a trace on the board', () => {
  it('draws upstream left of what was traced and downstream right, touches only itself, and gives the board back exactly', async () => {
    await mount()
    // The reader's board: an open domain, a selection, a camera.
    await act(async () => { fireEvent.click(chevronOf('d:0')) })
    await waitFor(() => expect(nodeEl('d:0/s:0')).not.toBeNull())
    await settled()
    await act(async () => { useCanvasStore.getState().selectNode(FOCUS) })
    const camera = await stillCamera()
    const explorer = explorerOf()
    const before = explorer.getState()
    let explorerWrites = 0
    const stopExplorer = explorer.subscribe(() => { explorerWrites++ })
    const { writes, stop } = storeWrites()
    const board = drawnIds()

    await press('t')
    await waitFor(() => expect(document.querySelector(`[data-row-id="${FOCUS}"][data-trace-role="focus"]`)).not.toBeNull(), { timeout: 8000 })
    // Hop columns: the focus's table in the middle, what feeds it left, what it feeds right.
    for (const up of UP) expect(xOf(up)).toBeLessThan(xOf(FOCUS_TABLE))
    expect(xOf(DOWN)).toBeGreaterThan(xOf(FOCUS_TABLE))
    const head = (hop: number) => document.querySelector<HTMLElement>(`[data-flow-column][data-hop="${hop}"]`)?.textContent
    expect(head(-1)).toMatch(/^1 up/)
    expect(head(0)).toMatch(/^Focus/)
    expect(head(1)).toMatch(/^1 down/)
    // Each card wears its part: what holds the focus, what feeds it, what it feeds.
    expect(nodeEl(DOWN)!.querySelector('[data-trace-role]')).toHaveAttribute('data-trace-role', 'host')
    expect(nodeEl(DOWN)!.querySelector('.gx-meta')).toHaveTextContent('1 on this lineage')
    // Nothing of the board's own is drawn meanwhile, and the camera frames the trace.
    expect(nodeEl('d:0')).toBeNull()
    await waitFor(() => expect(cameraNow()).not.toBe(camera))
    // The reader picks what they read in it.
    await act(async () => { fireEvent.click(nodeEl(DOWN)!.querySelector('.gx-card')!) })
    expect(useCanvasStore.getState().selectedNodeIds).toEqual([DOWN])

    // Opening a card in the trace asks for no page: the trace holds what it shows.
    const pages = report.childPages
    await act(async () => { fireEvent.click(chevronOf(DOWN)) })
    await waitFor(() => expect(document.querySelector(`[data-row-id="${DOWN}/col:0"]`)).toHaveAttribute('data-trace-role', 'down'))
    expect(report.childPages).toBe(pages)

    // Changing the depth narrows what the walk already holds: nothing is asked again.
    const asked = closures()
    const user = (await import('@testing-library/user-event')).default.setup()
    await user.click(screen.getByTitle(/^Trace depth/))
    const settings = await screen.findByRole('dialog', { name: 'Trace settings' })
    await user.click(within(settings).getByRole('button', { name: 'Decrease upstream depth' }))
    await waitFor(() => expect(document.querySelector('[data-flow-column][data-hop="-1"]')).toBeNull())
    expect(closures()).toBe(asked)
    for (const up of UP) expect(nodeEl(up)).toBeNull()

    // Esc closes what is open over the board first; then it leaves the trace.
    await press('Escape')
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Trace settings' })).toBeNull())
    if (document.querySelector('[data-trace-role]')) await press('Escape')
    await waitFor(() => expect(document.querySelector('[data-trace-role]')).toBeNull())
    await waitFor(() => expect(drawnIds()).toEqual(board))
    expect(chevronOf('d:0')).toHaveAttribute('aria-expanded', 'true')
    expect(useCanvasStore.getState().selectedNodeIds).toEqual([FOCUS])
    await waitFor(() => expect(cameraNow()).toBe(camera), { timeout: 3000 })
    stop(); stopExplorer()
    expect(writes).toEqual({ nodes: 0, edges: 0 })
    expect(explorerWrites).toBe(0)
    expect(explorer.getState()).toBe(before)
  }, 40000)

  it('has the camera from the press of T: a frame still due as the lineage lands comes neither in the trace nor after it', async () => {
    await mount()
    await act(async () => { useCanvasStore.getState().selectNode(FOCUS) })
    // The board frames itself once more a moment after its lineage first lands. A trace begun in
    // that moment has the camera: nothing frames the trace over its own aim, nor the board over the
    // camera given back on the way out.
    await waitFor(() => expect((window as unknown as { __gxLineageSettled?: boolean }).__gxLineageSettled).toBe(true), { timeout: 8000, interval: 5 })
    const camera = cameraNow()
    fits.count = 0
    await press('t')
    await waitFor(() => expect(document.querySelector(`[data-row-id="${FOCUS}"][data-trace-role="focus"]`)).not.toBeNull(), { timeout: 8000 })
    await act(async () => { await new Promise((r) => setTimeout(r, 600)) })
    expect(fits.count).toBe(0)
    await leave()
    await waitFor(() => expect(cameraNow()).toBe(camera), { timeout: 3000 })
    await act(async () => { await new Promise((r) => setTimeout(r, 600)) })
    expect(cameraNow()).toBe(camera)
    expect(fits.count).toBe(0)
  }, 40000)

  it('locks the board from the press of T: nothing opens while the walk runs, and the trace offers nothing that edits or leaves it', async () => {
    await mount(250)
    await settled()
    await act(async () => { useCanvasStore.getState().selectNode(FOCUS) })
    await press('t')
    // Walking: the board is still drawn, and read-only.
    await act(async () => { fireEvent.click(chevronOf('d:0')) })
    expect(report.childPages).toBe(0)
    expect(chevronOf('d:0')).toHaveAttribute('aria-expanded', 'false')
    await waitFor(() => expect(document.querySelector('[data-trace-role="focus"]')).not.toBeNull(), { timeout: 8000 })
    // Laid out the trace's way only.
    expect(screen.getByRole('radio', { name: 'Flow' })).toBeChecked()
    expect(screen.getByRole('radio', { name: 'Islands' })).toBeDisabled()
    expect(screen.queryByRole('button', { name: /Arrange/ })).toBeNull()
    // Its menu traces and leaves; it edits nothing and focuses inside nothing.
    await act(async () => { fireEvent.contextMenu(nodeEl(DOWN)!.querySelector('.gx-card')!) })
    const menu = await screen.findByText('Exit trace')
    expect(screen.getByText('Trace from here')).toBeInTheDocument()
    expect(screen.queryByText(/Focus inside/)).toBeNull()
    expect(screen.queryByText(/^Delete/)).toBeNull()
    await act(async () => { fireEvent.click(menu) })
    await waitFor(() => expect(document.querySelector('[data-trace-role]')).toBeNull())
    expect(nodeEl('d:0')).not.toBeNull()
  }, 40000)

  it('goes to an entity inside the trace by opening the way to it, and says when one is not on the lineage', async () => {
    await mount()
    await settled()
    await act(async () => { useCanvasStore.getState().selectNode(FOCUS) })
    await press('t')
    await waitFor(() => expect(document.querySelector('[data-trace-role="focus"]')).not.toBeNull(), { timeout: 8000 })
    const { writes, stop } = storeWrites()
    // A column of a closed partner: its table opens in the trace, the column drawn as its row.
    const column = `${DOWN}/col:0`
    expect(document.querySelector(`[data-row-id="${column}"]`)).toBeNull()
    await act(async () => { revealNodeOnCanvas(column) })
    await waitFor(() => expect(document.querySelector(`[data-row-id="${column}"]`)).not.toBeNull(), { timeout: 5000 })
    expect(chevronOf(DOWN)).toHaveAttribute('aria-expanded', 'true')
    // An entity the lineage does not run through: the trace stays as it is, and says so.
    await act(async () => { revealNodeOnCanvas('d:2/s:5') })
    await waitFor(() => expect(useNotificationStore.getState().notifications.map((n) => n.message)).toContainEqual(expect.stringMatching(/isn’t on this lineage/)))
    expect(document.querySelector('[data-trace-role="focus"]')).not.toBeNull()
    stop()
    expect(writes).toEqual({ nodes: 0, edges: 0 })
  }, 40000)
})

/** This view's trace history, as kept in the browser (the reader is signed out: "anon"). */
const storedHistory = () => hydrateTraceHistory(localStorage.getItem('nx:trace-history:v1:anon:v1'))
/** Trace one entity as a reader would — select it, press T — and wait until it is drawn. */
async function traceFrom(id: string) {
  await act(async () => { useCanvasStore.getState().selectNode(id) })
  await press('t')
  await waitFor(() => expect(document.querySelector(`[data-row-id="${id}"][data-trace-role="focus"]`)).not.toBeNull(), { timeout: 8000 })
}
const focusIs = (id: string) => expect(nodeEl(id)?.querySelector('[data-trace-role]')).toHaveAttribute('data-trace-role', 'focus')
const leave = async () => {
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Exit trace' })) })
  await waitFor(() => expect(document.querySelector('[data-trace-role]')).toBeNull())
}

describe('the trace’s session', () => {
  it('names what was traced in its dock, whose Exit gives the board back exactly', async () => {
    await mount()
    await settled()
    await act(async () => { useCanvasStore.getState().selectNode(FOCUS) })
    const camera = await stillCamera()
    const board = drawnIds()
    const { writes, stop } = storeWrites()
    // Selected already (selecting it again would clear it): T traces it.
    await press('t')
    await waitFor(() => expect(document.querySelector(`[data-row-id="${FOCUS}"][data-trace-role="focus"]`)).not.toBeNull(), { timeout: 8000 })
    expect(await screen.findByLabelText(`Trace controls for ${estateName(FOCUS)}`)).toBeInTheDocument()
    await leave()
    expect(screen.queryByLabelText(/^Trace controls for/)).toBeNull()
    await waitFor(() => expect(drawnIds()).toEqual(board))
    expect(useCanvasStore.getState().selectedNodeIds).toEqual([FOCUS])
    await waitFor(() => expect(cameraNow()).toBe(camera), { timeout: 3000 })
    stop()
    expect(writes).toEqual({ nodes: 0, edges: 0 })
  }, 40000)

  it('keeps each trace in the view’s history, with its depth and what was open, to go back to or pick up again', async () => {
    await mount()
    await settled()
    await traceFrom(FOCUS)
    expect(currentTraceEntry(storedHistory())).toMatchObject({ urn: FOCUS })
    const depthUp = currentTraceEntry(storedHistory())!.view.depthUp
    // A narrower depth upstream, and a card opened: written to that trace's entry.
    const user = (await import('@testing-library/user-event')).default.setup()
    await user.click(screen.getByTitle(/^Trace depth/))
    const settings = await screen.findByRole('dialog', { name: 'Trace settings' })
    await user.click(within(settings).getByRole('button', { name: 'Decrease upstream depth' }))
    await waitFor(() => expect(currentTraceEntry(storedHistory())!.view.depthUp).toBe(depthUp - 1))
    await press('Escape')
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Trace settings' })).toBeNull())
    await act(async () => { fireEvent.click(chevronOf(DOWN)) })
    await waitFor(() => expect(currentTraceEntry(storedHistory())!.view.traceExpansion).toContain(DOWN))

    // A trace from another entity: a second entry.
    await act(async () => { fireEvent.contextMenu(nodeEl(DOWN)!.querySelector('.gx-card')!) })
    const traceHere = await screen.findByText('Trace from here')
    await act(async () => { fireEvent.click(traceHere) })
    await waitFor(() => focusIs(DOWN), { timeout: 8000 })
    expect(storedHistory().entries.map((e) => e.urn)).toEqual([FOCUS, DOWN])

    // Back: the first trace as it was left — upstream narrowed away, the card open.
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Previous trace' })) })
    await waitFor(() => expect(document.querySelector(`[data-row-id="${FOCUS}"][data-trace-role="focus"]`)).not.toBeNull(), { timeout: 8000 })
    await waitFor(() => expect(chevronOf(DOWN)).toHaveAttribute('aria-expanded', 'true'))
    for (const up of UP) expect(nodeEl(up)).toBeNull()
    // Forward: the second again.
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Next trace' })) })
    await waitFor(() => focusIs(DOWN), { timeout: 8000 })

    // Left, and picked up again from the list under Trace (newest first).
    await leave()
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Trace history' })) })
    const launcher = await screen.findByRole('menu', { name: 'Trace history' })
    const rows = [...launcher.querySelectorAll<HTMLButtonElement>('[data-history-resume]')]
    expect(rows).toHaveLength(2)
    await waitFor(() => expect(rows[1]).toHaveTextContent(estateName(FOCUS)))
    await act(async () => { fireEvent.click(rows[1]!) })
    await waitFor(() => expect(document.querySelector(`[data-row-id="${FOCUS}"][data-trace-role="focus"]`)).not.toBeNull(), { timeout: 8000 })
    await waitFor(() => expect(chevronOf(DOWN)).toHaveAttribute('aria-expanded', 'true'))
    for (const up of UP) expect(nodeEl(up)).toBeNull()
  }, 60000)

  it('copies a link that holds the trace on screen as it is', async () => {
    const writeText = vi.fn(async (_url: string) => {})
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    await mount()
    await settled()
    await traceFrom(FOCUS)
    await act(async () => { fireEvent.click(chevronOf(DOWN)) })
    await waitFor(() => expect(chevronOf(DOWN)).toHaveAttribute('aria-expanded', 'true'))
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Share this trace' })) })
    const share = await screen.findByRole('dialog', { name: 'Share this trace' })
    await act(async () => { fireEvent.click(within(share).getByText('Copy link')) })
    await waitFor(() => expect(writeText).toHaveBeenCalledTimes(1))
    const shared = decodeTraceShare(new URL(writeText.mock.calls[0]![0]).searchParams.get('trace')!)
    expect(shared).toMatchObject({ urn: FOCUS, up: true, down: true })
    expect(shared!.open).toContain(DOWN)
  }, 40000)

  it('opens a shared trace once, as the board opens, writing nothing — and frames the board on the way out', async () => {
    const { url } = buildTraceShareLink({
      urn: FOCUS, label: estateName(FOCUS), up: true, down: true, depthUp: 1, depthDown: 1, open: [DOWN],
    }, 'http://localhost/')
    window.history.replaceState(null, '', new URL(url).search)
    await mount(250)
    const { writes, stop } = storeWrites()
    await waitFor(() => expect(document.querySelector(`[data-row-id="${FOCUS}"][data-trace-role="focus"]`)).not.toBeNull(), { timeout: 8000 })
    // Consumed: a reload does not open it again.
    expect(window.location.search).not.toContain('trace=')
    // As it was shared: the card that was open, open; and the first entry of the history.
    await waitFor(() => expect(chevronOf(DOWN)).toHaveAttribute('aria-expanded', 'true'))
    expect(currentTraceEntry(storedHistory())).toMatchObject({ urn: FOCUS })
    await settled()
    stop()
    expect(writes).toEqual({ nodes: 0, edges: 0 })
    // The board was never framed before the trace: leaving frames it, rather than leaving the
    // camera on the trace.
    await new Promise((resolve) => setTimeout(resolve, 600))
    const traced = cameraNow()
    await press('Escape')
    await waitFor(() => expect(nodeEl('d:0')).not.toBeNull())
    await waitFor(() => expect(cameraNow()).not.toBe(traced), { timeout: 3000 })
  }, 40000)

  it('keeps a trace in this browser, and opens it again from the list under Trace', async () => {
    await mount()
    await settled()
    await traceFrom(FOCUS)
    const keep = screen.getByRole('button', { name: 'Export and save this trace' })
    await waitFor(() => expect(keep).toBeEnabled())
    await act(async () => { fireEvent.click(keep) })
    const panel = screen.getByRole('dialog', { name: 'Export and save this trace' })
    await act(async () => { fireEvent.click(panel.querySelector<HTMLButtonElement>('[data-keep="save"]')!) })
    await waitFor(() => expect(panel.querySelector('[data-saved-trace]')).toBeTruthy())
    await leave()
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Trace history' })) })
    const launcher = await screen.findByRole('menu', { name: 'Trace history' })
    const kept = await within(launcher).findByRole('region', { name: 'Saved traces' })
    await act(async () => { fireEvent.click(kept.querySelector<HTMLButtonElement>('[data-saved-open]')!) })
    await waitFor(() => expect(document.querySelector(`[data-row-id="${FOCUS}"][data-trace-role="focus"]`)).not.toBeNull(), { timeout: 8000 })
    // The same trace again: its entry in the history, not a second one.
    expect(storedHistory().entries.map((e) => e.urn)).toEqual([FOCUS])
  }, 40000)
})

describe('the Focus Lens on the board', () => {
  /** What the focus feeds: a column of a Marketing table. */
  const PARTNER = `${DOWN}/col:0`
  const lensOpen = () => screen.queryByRole('dialog', { name: /^Connections of / })
  const lens = () => screen.findByRole('dialog', { name: /^Connections of / }, { timeout: 5000 })
  /** An entity's card in the Lens's own graph. */
  async function inLens(dialog: HTMLElement, urn: string) {
    const find = () => dialog.querySelector<HTMLElement>(`.react-flow__node[data-id="n:${CSS.escape(urn)}"]`)
    await waitFor(() => expect(find()).not.toBeNull(), { timeout: 8000 })
    return find()!
  }
  /** Walk the Lens on to an entity it draws: a double-click makes it the Lens's subject. */
  async function walkTo(dialog: HTMLElement, urn: string) {
    const card = await inLens(dialog, urn)
    await act(async () => { fireEvent.doubleClick(within(card).getAllByText(estateName(urn))[0]) })
    await within(dialog).findByRole('button', { name: 'Copy path' })
  }

  it('opens on the entity selected (F), and from a card’s menu (Focus Connections)', async () => {
    await mount()
    await settled()
    await act(async () => { useCanvasStore.getState().selectNode('d:1') })
    await press('f')
    expect(await lens()).toHaveAttribute('aria-label', `Connections of ${estateName('d:1')}`)
    await act(async () => { fireEvent.click(within(await lens()).getByRole('button', { name: 'Close' })) })
    await waitFor(() => expect(lensOpen()).toBeNull())
    await act(async () => { fireEvent.contextMenu(nodeEl('d:2')!.querySelector('.gx-card')!) })
    await act(async () => { fireEvent.click(await screen.findByText('Focus Connections')) })
    expect(await lens()).toHaveAttribute('aria-label', `Connections of ${estateName('d:2')}`)
  }, 30000)

  it('shows the path walked in it on the board: each drawn, framed together, where the walk ended selected', async () => {
    await mount()
    await settled()
    // Neither is loaded: the board loads the way to each and opens it.
    expect(document.querySelector(`[data-row-id="${FOCUS}"]`)).toBeNull()
    await act(async () => { useCanvasStore.getState().selectNode(FOCUS) })
    await press('f')
    const dialog = await lens()
    await walkTo(dialog, PARTNER)
    const camera = cameraNow()
    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: 'Show on canvas' })) })
    await waitFor(() => expect(lensOpen()).toBeNull())
    await waitFor(() => {
      expect(document.querySelector(`[data-row-id="${FOCUS}"]`)).not.toBeNull()
      expect(document.querySelector(`[data-row-id="${PARTNER}"]`)).not.toBeNull()
    }, { timeout: 8000 })
    expect(useCanvasStore.getState().selectedNodeIds).toEqual([PARTNER])
    await waitFor(() => expect(cameraNow()).not.toBe(camera), { timeout: 3000 })
  }, 30000)

  it('traces on the board from what is picked in it', async () => {
    await mount()
    await settled()
    await act(async () => { useCanvasStore.getState().selectNode(FOCUS) })
    await press('f')
    const dialog = await lens()
    // The table holding what the focus feeds: a click picks it, and the bar naming it offers Trace
    // (beside Reveal on canvas). A column inside it is picked in its table, without that bar.
    const card = await inLens(dialog, DOWN)
    await act(async () => { fireEvent.click(within(card).getAllByText(estateName(DOWN))[0]) })
    const picked = (await within(dialog).findByRole('button', { name: 'Reveal on canvas' })).parentElement!
    await act(async () => { fireEvent.click(within(picked).getByRole('button', { name: 'Trace' })) })
    await waitFor(() => focusIs(DOWN), { timeout: 8000 })
    expect(lensOpen()).toBeNull()
  }, 30000)

  it('opens in a trace, but offers no Show on canvas there: drawing would load into the trace', async () => {
    await mount()
    await settled()
    await traceFrom(FOCUS)
    const { writes, stop } = storeWrites()
    await press('f')
    const dialog = await lens()
    await walkTo(dialog, PARTNER)
    expect(within(dialog).queryByRole('button', { name: 'Show on canvas' })).toBeNull()
    stop()
    expect(writes).toEqual({ nodes: 0, edges: 0 })
  }, 30000)
})
