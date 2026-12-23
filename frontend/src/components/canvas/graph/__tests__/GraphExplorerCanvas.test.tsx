/**
 * The new Graph canvas, mounted for real over the harness's generated estate: it starts from the
 * top level; a chevron opens its entity in place, fetching its first page once, its children drawn
 * inside it; a second press closes it; Close all goes back to the top level; Tree draws structure
 * lines; nothing the reader does writes the canvas store's nodes; and the lineage between what it
 * shows is drawn — sources first — and opens in the relationship drawer. Going to an entity draws
 * it, wherever it is; the selection's trail shows where it sits.
 */
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { ReactFlowProvider } from '@xyflow/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { GraphExplorerCanvas } from '../GraphExplorerCanvas'
import { childrenOf, DEFAULT_SHAPE, defaultEstate, ESTATE_TYPES, estateProvider, nameOf, nodeOf, topLevel, type HarnessReport } from '@/harness/graphFixtures'
import { estateSearch } from '@/harness/graphSearch'
import { RemoteGraphProvider } from '@/providers/RemoteGraphProvider'
import { useSearchStore } from '@/store/searchStore'
import { currentScope } from '@/components/canvas/search/searchRequest'
import { WORDS_BY_CONTAINS_NOTE } from '@/components/canvas/search/session/quickPredicate'
import { ProviderOverride } from '@/providers/GraphProviderContext'
import { toCanvasNode } from '@/lib/canvasNodeMapper'
import { useCanvasStore, type LineageEdge } from '@/store/canvas'
import { revealNodeOnCanvas } from '@/store/canvasReveal'
import { invalidateAggregatedEdges } from '@/hooks/useAggregatedLineage'
import { useSchemaStore } from '@/store/schema'
import { useBranchStore } from '@/store/branchStore'
import { DEFAULT_FEATURES, useFeaturesStore } from '@/store/features'
import { usePersonaStore } from '@/store/persona'
import { usePreferencesStore } from '@/store/preferences'
import { useExplorerTopLevelFeed } from '@/store/graphExplorer'
import { installJsdomLayout } from '@/test/canvasHarness'
import type { GraphArrangement } from '@/types/schema'

const shape = { ...DEFAULT_SHAPE, domains: 3 }
let report: HarnessReport
let restoreFetch = () => {}
// The search pipeline asks only the live API: the provider a search test mounts passes for it. A
// search walks the estate breadth first, at most this many entities: enough for what a test looks
// for, and no more — its walk is most of what a search test costs (200,000 took over 15 s on CI).
let searching: unknown = null
const SEARCH_BUDGET = 20_000
/** An estate as deep as `shape` that a search walks whole (16,671 entities): for a hit behind a "+N more". */
const SEARCH_SHAPE = { ...DEFAULT_SHAPE, domains: 1, systems: 2, applications: 2, containers: 2, nested: 2, hugeTables: DEFAULT_SHAPE.tables }
const plainInstanceOf = Function.prototype[Symbol.hasInstance]
Object.defineProperty(RemoteGraphProvider, Symbol.hasInstance, {
  value: (o: unknown) => (searching !== null && o === searching) || plainInstanceOf.call(RemoteGraphProvider, o),
  configurable: true,
})

function seed(viewDefault?: GraphArrangement, estate = shape) {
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
        layout: { type: 'graph', ...(viewDefault ? { graphArrangement: viewDefault } : {}) }, filters: {}, entityOverrides: {}, isDefault: true,
      }],
    },
  } as never)
  const store = useCanvasStore.getState()
  store.forceCloseDrawer()
  store.clearSelection()
  store.setGraph(topLevel(estate).map((id) => toCanvasNode(nodeOf(id, estate))), [] as LineageEdge[])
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

async function mount(viewDefault?: GraphArrangement, { search = false, estate = shape, before }: {
  search?: boolean; estate?: typeof shape
  /** Changes the provider makes before the board first asks it anything. */
  before?: (provider: ReturnType<typeof estateProvider>) => void
} = {}) {
  installJsdomLayout()
  stubFetch()
  seed(viewDefault, estate)
  report = { childPages: 0, topLevelPages: 0, rollupAsks: 0, edgeAsks: 0, inFlight: 0, maxInFlight: 0 }
  const provider = estateProvider(estate, 0, report)
  before?.(provider)
  searching = null
  if (search) {
    Object.assign(provider, { searchAdvanced: estateSearch(defaultEstate(estate), SEARCH_BUDGET) })
    searching = provider
  }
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
  return provider
}

const nodeEl = (id: string) => document.querySelector<HTMLElement>(`.react-flow__node[data-id="${id}"]`)
const cameraNow = () => document.querySelector<HTMLElement>('.react-flow__viewport')!.style.transform
const xOf = (id: string) => Number(/translate\(([-\d.]+)px/.exec(nodeEl(id)!.style.transform)?.[1])
const chevronOf = (id: string) => nodeEl(id)!.querySelector<HTMLButtonElement>('.gx-chevron')!

beforeEach(() => {
  vi.useRealTimers()
  // Each test opens the board afresh: no arrangement saved by the one before.
  localStorage.clear()
})
afterEach(() => {
  restoreFetch()
  usePreferencesStore.setState({ boardLineMode: 'stubs' })
  useSearchStore.getState().clear()
  searching = null
})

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
    expect(screen.getByRole('button', { name: 'Close Finance, 8 systems' })).toBeInTheDocument()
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
    // A summary card, its row of systems below it — six, the rest in a deck.
    expect(nodeEl('d:0')!.querySelector('.gx-summary')).not.toBeNull()
    expect(document.querySelectorAll('.react-flow__node[data-id^="d:0/s:"]')).toHaveLength(6)
    expect(nodeEl('deck:d:0')).not.toBeNull()
    expect(chevronOf('d:0')).toHaveAttribute('aria-expanded', 'true')
  }, 20000)

  it('draws the lineage between what it shows, sources first, and opens a line in the drawer', async () => {
    usePreferencesStore.setState({ boardLineMode: 'auto' })
    await mount()
    // Finance feeds Sales, Sales feeds Marketing (the estate's tiers).
    await waitFor(() => expect(document.querySelectorAll('.gx-lines .gx-line')).toHaveLength(2), { timeout: 5000 })
    expect(report.rollupAsks).toBeGreaterThan(0)
    // Once its lineage lands, the top level reads in its direction (by name before that).
    await waitFor(() => {
      expect(xOf('d:0')).toBeLessThan(xOf('d:1'))
      expect(xOf('d:1')).toBeLessThan(xOf('d:2'))
    }, { timeout: 5000 })
    expect(nodeEl('d:1')!.querySelectorAll('.nx-lineage-port')).toHaveLength(2)   // in and out
    const hit = document.querySelector<SVGPathElement>('.gx-line[data-line-id="d:0>d:1"] .gx-line__hit')!
    await act(async () => { fireEvent.click(hit) })
    expect(useCanvasStore.getState().drawerEdge).toMatchObject({ kind: 'connection', source: 'd:0', target: 'd:1' })
  }, 20000)

  it('a line crossing an open container’s header yields it the pointer: its pill closes it, and no drawer opens', async () => {
    usePreferencesStore.setState({ boardLineMode: 'auto' })
    await mount()
    await act(async () => { fireEvent.click(chevronOf('d:1')) })
    await waitFor(() => expect(nodeEl('d:1/s:0')).not.toBeNull())
    await waitFor(() => expect(document.querySelector('.gx-lines .gx-line__hit')).not.toBeNull(), { timeout: 5000 })
    const board = screen.getByTestId('graph-board')
    const hit = document.querySelector<SVGPathElement>('.gx-lines .gx-line__hit')!
    const pill = chevronOf('d:1')
    const island = nodeEl('d:1')!.querySelector('.gx-frame')!
    // Where the line passes over Sales' header, its pill lies beneath (jsdom has no layout).
    const doc = document as unknown as { elementsFromPoint?: (x: number, y: number) => Element[] }
    doc.elementsFromPoint = () => [hit, pill, pill.closest('.gx-frame__header')!, island]
    try {
      fireEvent.pointerOver(hit)
      expect(board).toHaveAttribute('data-gx-yield')        // no line is hit while on the pill
      fireEvent.pointerOver(pill)
      expect(board).toHaveAttribute('data-gx-yield')
      fireEvent.pointerOver(island)                          // into the island's body: lines again
      expect(board).not.toHaveAttribute('data-gx-yield')
      // A click the line takes all the same (a touch gives no hover) is the pill's: Sales closes.
      await act(async () => { fireEvent.click(hit) })
      expect(chevronOf('d:1')).toHaveAttribute('aria-expanded', 'false')
      expect(useCanvasStore.getState().drawerEdge).toBeNull()
    } finally {
      delete doc.elementsFromPoint
    }
  }, 20000)

  it('comes back as the reader left it, loading what they had open', async () => {
    await mount()
    await act(async () => { fireEvent.click(chevronOf('d:0')) })
    await waitFor(() => expect(nodeEl('d:0/s:0')).not.toBeNull())
    cleanup()                                    // leave the view: the board saves on the way out
    await mount()
    await waitFor(() => expect(nodeEl('d:0/s:0')).not.toBeNull())
    expect(chevronOf('d:0')).toHaveAttribute('aria-expanded', 'true')
  }, 20000)

  it('opens on the view’s default when the reader has not arranged it, and goes back to it', async () => {
    await mount({ v: 1, arrangement: 'nested', expanded: ['d:1'], scope: [], windows: {} })
    await waitFor(() => expect(nodeEl('d:1/s:0')).not.toBeNull())
    await act(async () => { fireEvent.click(chevronOf('d:1')) })
    await waitFor(() => expect(nodeEl('d:1/s:0')).toBeNull())
    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: /Arrange/ }))
    await user.click(await screen.findByText('Back to the view’s default'))
    await waitFor(() => expect(nodeEl('d:1/s:0')).not.toBeNull())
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

  it('goes to an entity no page has loaded, five levels down: opens the way and draws it — not the thirty before it', async () => {
    await mount()
    const zone = 'd:0/s:0/a:0/c:0/n:0'
    const target = childrenOf(zone, shape)[30]
    await act(async () => { revealNodeOnCanvas(target) })
    await waitFor(() => expect(nodeEl(target)).not.toBeNull(), { timeout: 8000 })
    for (const id of ['d:0', 'd:0/s:0', 'd:0/s:0/a:0', 'd:0/s:0/a:0/c:0', zone]) expect(chevronOf(id)).toHaveAttribute('aria-expanded', 'true')
    // Its path alone, loaded in one go: no container's page, and beside each window only the step.
    expect(report.childPages).toBe(0)
    expect(document.querySelectorAll(`.react-flow__node[data-id^="${zone}/t:"]`)).toHaveLength(1)
    expect(nodeEl(`more:${zone}`)).not.toBeNull()
    expect(document.querySelectorAll('.react-flow__node[data-id^="d:0/s:"]:not([data-id*="/a:"])')).toHaveLength(1)
    // Nothing on the way is drawn at the top of the board.
    expect(document.querySelectorAll('.react-flow__node:not([data-id*="/"]):not([data-id^="more:"])')).toHaveLength(3)
  }, 20000)

  it('goes to an entity behind a window its pages brought: widens the window that left it out', async () => {
    await mount()
    const path = ['d:0', 'd:0/s:0', 'd:0/s:0/a:0', 'd:0/s:0/a:0/c:0', 'd:0/s:0/a:0/c:0/n:0']
    for (const [i, id] of path.entries()) {
      await act(async () => { fireEvent.click(chevronOf(id)) })
      const next = path[i + 1]
      if (next) await waitFor(() => expect(nodeEl(next)).not.toBeNull(), { timeout: 8000 })
    }
    const zone = path.at(-1)!
    await waitFor(() => expect(document.querySelectorAll(`.react-flow__node[data-id^="${zone}/t:"]`)).toHaveLength(12), { timeout: 8000 })
    const target = childrenOf(zone, shape)[30]
    await act(async () => { revealNodeOnCanvas(target) })
    await waitFor(() => expect(nodeEl(target)).not.toBeNull(), { timeout: 8000 })
    // Widened a Show more at a time, to the first window that holds it: 12 → 36.
    expect(document.querySelectorAll(`.react-flow__node[data-id^="${zone}/t:"]`)).toHaveLength(36)
    expect(nodeEl(`more:${zone}`)).not.toBeNull()
  }, 20000)

  // d:0's first page waits until the test lets it land — a change to the board no one asked for —
  // while the reader goes to an entity in d:1, below it.
  async function goWhileAPageWaits() {
    const provider = await mount()
    let land = () => {}
    const pageOf = provider.getChildrenWithEdges.bind(provider)
    provider.getChildrenWithEdges = ((urn: string, opts?: never) => urn === 'd:0'
      ? new Promise((resolve) => { land = () => resolve(pageOf(urn, opts)) })
      : pageOf(urn, opts)) as typeof provider.getChildrenWithEdges
    await act(async () => { fireEvent.click(chevronOf('d:0')) })
    const target = 'd:1/s:0'
    await act(async () => { revealNodeOnCanvas(target) })
    await waitFor(() => expect(nodeEl(target)).not.toBeNull(), { timeout: 8000 })
    await act(async () => { await new Promise((r) => setTimeout(r, 600)) })   // the camera arrives
    const landAndWait = async () => {
      const before = nodeEl(target)!.style.transform
      await act(async () => { land() })
      await waitFor(() => expect(nodeEl(target)!.style.transform).not.toBe(before), { timeout: 4000 })
      await act(async () => { await new Promise((r) => setTimeout(r, 600)) })
    }
    return { landAndWait }
  }

  it('keeps an entity just gone to in view when a page lands and moves it', async () => {
    const { landAndWait } = await goWhileAPageWaits()
    const there = cameraNow()
    await landAndWait()
    expect(cameraNow()).not.toBe(there)
  }, 20000)

  it('lets the camera go once the reader acts: a page landing after Fit does not pull it back', async () => {
    const { landAndWait } = await goWhileAPageWaits()
    await userEvent.setup().click(screen.getByRole('button', { name: 'Fit the board' }))
    await act(async () => { await new Promise((r) => setTimeout(r, 500)) })
    const fitted = cameraNow()
    await landAndWait()
    expect(cameraNow()).toBe(fitted)
  }, 20000)

  it('is not framed again when its lineage lands once the reader has acted', async () => {
    // The first lineage waits until the test lets it land; the reader zooms in meanwhile. (Asked
    // afresh: earlier tests leave the same roll-ups cached.)
    let held: Array<() => void> | null = []
    await mount(undefined, {
      before: (provider) => {
        invalidateAggregatedEdges()
        const ask = provider.getAggregatedEdges.bind(provider)
        provider.getAggregatedEdges = ((q: never) => held
          ? new Promise((resolve) => { held!.push(() => resolve(ask(q))) })
          : ask(q)) as typeof provider.getAggregatedEdges
      },
    })
    await waitFor(() => expect(held!.length).toBeGreaterThan(0))
    await userEvent.setup().click(screen.getByRole('button', { name: 'Zoom in' }))
    await act(async () => { await new Promise((r) => setTimeout(r, 500)) })
    const zoomed = cameraNow()
    await act(async () => {
      const waiting = held!
      held = null
      waiting.forEach((go) => go())
    })
    // Past the wait before the board would frame itself again, and that frame's glide.
    await act(async () => { await new Promise((r) => setTimeout(r, 900)) })
    expect(cameraNow()).toBe(zoomed)
  }, 20000)

  it('searches the whole graph from the toolbar: marks what matches, counts what a closed card holds, goes to a hit however deep', async () => {
    await mount(undefined, { search: true })
    // Every search made while the board is on screen reaches as deep as it drills (none after).
    expect(currentScope('v1').maxDepth).toBe(64)
    const name = nameOf(childrenOf('d:0/s:0/a:0/c:0/n:0', shape)[30])
    const box = screen.getByRole('combobox', { name: 'Search this view' })
    await act(async () => {
      box.focus()
      fireEvent.change(box, { target: { value: name } })
    })
    // The answer: a closed domain holding matches says how many; what holds none steps back.
    await waitFor(() => expect(useSearchStore.getState().matchUrnSet.size).toBeGreaterThan(0), { timeout: 8000 })
    expect(document.querySelector('[data-testid="graph-board"]')).toHaveAttribute('data-gx-search', 'on')
    await waitFor(() => expect(nodeEl('d:0')!.querySelector('.gx-card')).toHaveClass('gx-has-match'))
    expect(nodeEl('d:0')!.querySelector('.gx-match-badge')).not.toBeNull()
    // A hit from the box's list goes there: its path alone, the hit marked. (The list's first is the
    // server's first; names repeat across containers.)
    const first = (await estateSearch(defaultEstate(shape), SEARCH_BUDGET)({ predicate: { kind: 'text', value: name, match: 'substring' }, options: { pageSize: 50 } } as never)).hits![0].node.urn
    expect(first.split('/')).toHaveLength(6)
    const option = (await screen.findAllByRole('option', { name: new RegExp(name) }))[0]
    await act(async () => { fireEvent.click(option) })
    await waitFor(() => expect(nodeEl(first)).not.toBeNull(), { timeout: 8000 })
    expect(nodeEl(first)!.querySelector('.gx-card')).toHaveClass('gx-match')
    expect(report.childPages).toBe(0)
    cleanup()
    expect('maxDepth' in currentScope('v1')).toBe(false)
  }, 20000)

  it('searches names by their words, the structure as the server does, and shows every reader how to search otherwise', async () => {
    usePersonaStore.setState({ mode: 'business' })
    await mount(undefined, { search: true })
    const asked = vi.spyOn(searching as { searchAdvanced: (q: unknown) => Promise<unknown> }, 'searchAdvanced')
    // The board's default, said on its chips: names, by their words.
    expect(screen.getByRole('button', { name: 'Look in: Name' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Match: Words' })).toBeInTheDocument()
    await act(async () => { fireEvent.click(chevronOf('d:0')) })
    await waitFor(() => expect(nodeEl('d:0/s:1')).not.toBeNull())
    expect(nameOf('d:0/s:1')).toBe('General Ledger')
    const box = screen.getByRole('combobox', { name: 'Search this view' })
    await act(async () => {
      box.focus()
      fireEvent.change(box, { target: { value: 'led gen' } })
    })
    await waitFor(() => expect(asked).toHaveBeenCalled(), { timeout: 8000 })
    type Leaf = { kind: string; children?: Leaf[] }
    const leafOf = (p: Leaf): Leaf | undefined => p.kind === 'text' ? p : p.children?.map(leafOf).find(Boolean)
    const { predicate } = asked.mock.calls[0][0] as { predicate: Leaf }
    expect(leafOf(predicate)).toEqual({ kind: 'text', target: 'name', value: 'led gen', match: 'fulltext' })
    // The structure lists what is loaded by the same words: "led gen" is in no name whole.
    const panel = screen.getByRole('complementary', { name: 'Structure' })
    await waitFor(() => expect(within(panel).queryAllByRole('treeitem').filter((el) => !el.dataset.found).map((el) => el.dataset.row))
      .toEqual(['d:0', 'd:0/s:1']))
  }, 20000)

  it('on a graph whose names are not kept as words, says so on Match, and the structure lists what the server found', async () => {
    await mount(undefined, { search: true })
    // The server there: each word anywhere in a name (one word: Contains), and a note saying so.
    const provider = searching as { searchAdvanced: (q: unknown) => Promise<Record<string, unknown>> }
    const answer = provider.searchAdvanced
    provider.searchAdvanced = async (q) => ({
      ...(await answer(JSON.parse(JSON.stringify(q).replace('"match":"fulltext"', '"match":"substring"')))),
      scopeDiagnostics: { notes: [WORDS_BY_CONTAINS_NOTE] },
    })
    await act(async () => { fireEvent.click(chevronOf('d:0')) })
    await waitFor(() => expect(nodeEl('d:0/s:1')).not.toBeNull())
    const box = screen.getByRole('combobox', { name: 'Search this view' })
    await act(async () => {
      box.focus()
      fireEvent.change(box, { target: { value: 'edger' } })
    })
    const match = screen.getByRole('button', { name: 'Match: Words' })
    await waitFor(() => expect(match.querySelector('[data-testid="setting-note-dot"]')).not.toBeNull(), { timeout: 8000 })
    // "General Ledger" holds "edger", though no word of it starts so: found, and listed.
    const panel = screen.getByRole('complementary', { name: 'Structure' })
    await waitFor(() => expect(within(panel).queryAllByRole('treeitem').filter((el) => !el.dataset.found).map((el) => el.dataset.row))
      .toEqual(['d:0', 'd:0/s:1']))
  }, 20000)

  it('says what a "+N more" hides of a search, shows those matches on request, and finds in what it stands for', async () => {
    await mount(undefined, { search: true, estate: SEARCH_SHAPE })
    const path = ['d:0', 'd:0/s:0', 'd:0/s:0/a:0', 'd:0/s:0/a:0/c:0', 'd:0/s:0/a:0/c:0/n:0']
    for (const [i, id] of path.entries()) {
      await act(async () => { fireEvent.click(chevronOf(id)) })
      const next = path[i + 1]
      if (next) await waitFor(() => expect(nodeEl(next)).not.toBeNull(), { timeout: 8000 })
    }
    const zone = path.at(-1)!
    await waitFor(() => expect(nodeEl(`more:${zone}`)).not.toBeNull(), { timeout: 8000 })
    // A table behind the zone's "+N more" (its window takes the first 12 by name): the last by name.
    const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' })
    const target = [...childrenOf(zone, SEARCH_SHAPE)].sort((a, b) => collator.compare(nameOf(a), nameOf(b))).at(-1)!
    expect(nodeEl(target)).toBeNull()
    const box = screen.getByRole('combobox', { name: 'Search this view' })
    await act(async () => {
      box.focus()
      fireEvent.change(box, { target: { value: nameOf(target) } })
    })
    const chip = await waitFor(() => {
      const el = nodeEl(`more:${zone}`)!.querySelector<HTMLButtonElement>('.gx-more__matches')
      expect(el).not.toBeNull()
      return el!
    }, { timeout: 8000 })
    expect(nodeEl(`more:${zone}`)!.querySelector('[data-matches]')).not.toBeNull()
    // Shown on request: the matches among its own children, kept beside the window.
    await act(async () => { fireEvent.click(chip) })
    await waitFor(() => expect(nodeEl(target)).not.toBeNull(), { timeout: 8000 })
    expect(nodeEl(target)!.querySelector('.gx-card')).toHaveClass('gx-match')
    // Find in these: the box, scoped to the container the tile stands for.
    await act(async () => { fireEvent.click(nodeEl(`more:${zone}`)!.querySelector('.gx-more__find')!) })
    // The box says what it is scoped inside (a card's hidden description may also say "1 match inside").
    await waitFor(() => expect(screen.getByText(/^inside /i)).toBeInTheDocument())
  }, 30000)

  it('names where the selection sits, and pointing at a step lights that island', async () => {
    await mount()
    await act(async () => { fireEvent.click(chevronOf('d:0')) })
    await waitFor(() => expect(nodeEl('d:0/s:0')).not.toBeNull())
    await act(async () => { useCanvasStore.getState().selectNode('d:0/s:0') })
    const trail = await screen.findByRole('navigation', { name: 'Where the selection is' })
    const island = () => nodeEl('d:0')!.querySelector('.gx-island')!
    // The island the selection sits in rings its tab.
    expect(island()).toHaveClass('gx-on-path')
    const finance = within(trail).getByRole('button', { name: /Finance/ })
    fireEvent.pointerEnter(finance)
    expect(island()).toHaveClass('gx-here')
    fireEvent.pointerLeave(finance)
    expect(island()).toHaveClass('gx-on-path')
    // A step goes there, and selects it.
    await act(async () => { fireEvent.click(finance) })
    expect(useCanvasStore.getState().selectedNodeIds).toEqual(['d:0'])
  }, 20000)

  it('lists what is loaded beside the board: its chevron opens there, a click goes there, a search keeps what matches', async () => {
    await mount()
    const panel = screen.getByRole('complementary', { name: 'Structure' })
    const items = () => within(panel).queryAllByRole('treeitem')
    expect(items()).toHaveLength(3)
    // One open set: the panel's chevron opens the card on the board.
    await act(async () => { fireEvent.click(within(panel).getByRole('treeitem', { name: /Finance/ }).querySelector('.gx-nav-chevron')!) })
    await waitFor(() => expect(nodeEl('d:0/s:0')).not.toBeNull())
    expect(chevronOf('d:0')).toHaveAttribute('aria-expanded', 'true')
    await waitFor(() => expect(items().length).toBe(3 + shape.systems))
    // A click selects it and goes there.
    const system = items()[1]
    await act(async () => { fireEvent.click(system) })
    expect(useCanvasStore.getState().selectedNodeIds).toEqual([system.getAttribute('data-row')])
    // A search keeps what matches and the containers above it.
    fireEvent.change(within(panel).getByRole('searchbox', { name: 'Find in what’s loaded' }), { target: { value: 'payments' } })
    await waitFor(() => expect(items().length).toBeLessThan(3 + shape.systems))
    const kept = items().map((el) => el.getAttribute('data-row'))
    expect(kept[0]).toBe('d:0')
    expect(kept.slice(1).every((id) => id!.startsWith('d:0/'))).toBe(true)
    // How many of what is loaded match it.
    expect(panel.querySelector('p[aria-live]')).toHaveTextContent(/\d+ loaded/)
  }, 20000)

  it('finds in the whole graph from the structure: what is not loaded lists below what is, a click goes there', async () => {
    await mount(undefined, { search: true })
    const panel = screen.getByRole('complementary', { name: 'Structure' })
    const target = childrenOf('d:1/s:2/a:3/c:0/n:1', shape)[7]
    fireEvent.change(within(panel).getByRole('searchbox', { name: 'Find in what’s loaded' }), { target: { value: nameOf(target) } })
    // One search: the board's box holds the same words.
    expect(screen.getByRole('combobox', { name: 'Search this view' })).toHaveValue(nameOf(target))
    const row = await waitFor(() => {
      const el = panel.querySelector<HTMLElement>('[data-found]')
      expect(el).not.toBeNull()
      return el!
    }, { timeout: 8000 })
    const hit = row.getAttribute('data-found')!
    expect(useCanvasStore.getState()._nodeIndex.has(hit)).toBe(false)
    expect(within(panel).getByText(/Found elsewhere/)).toBeInTheDocument()
    // Its name, and where it sits.
    expect(row).toHaveTextContent('›')
    expect(panel.querySelector('p[aria-live]')).toHaveTextContent(/in the graph/)
    await act(async () => { fireEvent.click(row) })
    await waitFor(() => expect(nodeEl(hit)).not.toBeNull(), { timeout: 8000 })
    expect(report.childPages).toBe(0)
  }, 30000)

  it('browses every type from the structure: counts from the server, a type’s entities page by page, a click goes there', async () => {
    await mount()
    const panel = screen.getByRole('complementary', { name: 'Structure' })
    await act(async () => { fireEvent.mouseDown(within(panel).getByRole('tab', { name: /Types/ })) })
    const types = await within(panel).findByRole('list', { name: 'Entity types' })
    const tables = types.querySelector<HTMLElement>('[data-type="table"]')!
    expect(tables).toHaveTextContent('Tables')
    const counts = defaultEstate(shape).typeCounts!()
    await waitFor(() => expect(tables).toHaveTextContent(counts.table.toLocaleString()))
    await act(async () => { fireEvent.click(tables) })
    // Its first page, from the server.
    const list = await within(panel).findByRole('list', { name: 'Tables' })
    await waitFor(() => expect(within(list).getAllByRole('listitem').length).toBeGreaterThan(0), { timeout: 8000 })
    // A find box over them, answered by the server.
    const first = within(list).getAllByRole('listitem')[0]
    const urn = first.getAttribute('data-entity')!
    fireEvent.change(within(panel).getByRole('searchbox', { name: 'Find in Tables' }), { target: { value: nameOf(urn) } })
    await waitFor(() => expect(within(list).getAllByRole('listitem').every((el) => el.textContent?.includes(nameOf(urn)))).toBe(true), { timeout: 8000 })
    // A click goes there on the board, however deep.
    await act(async () => { fireEvent.click(within(list).getAllByRole('listitem').find((el) => el.getAttribute('data-entity') === urn)!) })
    await waitFor(() => expect(nodeEl(urn)).not.toBeNull(), { timeout: 8000 })
  }, 30000)

  it('folds a row’s other cards into a deck in the Tree, and gives one back from its list', async () => {
    await mount()
    await act(async () => { fireEvent.click(screen.getByRole('radio', { name: 'Tree' })) })
    await act(async () => { fireEvent.click(chevronOf('d:0')) })
    await waitFor(() => expect(nodeEl('deck:d:0')).not.toBeNull())
    // Once the row's lineage has landed: the Tree may re-sort the row once as it does, and with it
    // what the deck holds. (Waited for outside `act`, which would hold back the renders that get there.)
    await waitFor(async () => {
      expect(await (window as unknown as { __gxSettled: () => Promise<boolean> }).__gxSettled()).toBe(true)
    }, { timeout: 25_000 })
    const user = userEvent.setup()
    await user.click(nodeEl('deck:d:0')!.querySelector('.gx-deck')!)
    const list = await screen.findByRole('listbox', { name: /More systems/ })
    const rows = within(list).getAllByRole('option')
    expect(rows).toHaveLength(2)
    const pick = rows[0].getAttribute('data-deck-row')!
    // What the board draws, as the list was read.
    const drawn = [...document.querySelectorAll('.react-flow__node')].map((n) => n.getAttribute('data-id'))
    expect(drawn).not.toContain(pick)
    await user.click(rows[0])
    await waitFor(() => expect(nodeEl(pick)).not.toBeNull())
    expect(useCanvasStore.getState().selectedNodeIds).toEqual([pick])
  }, 20000)
})
