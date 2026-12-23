/**
 * The board in a draft, for the editing tests (boardEdit*.test.tsx): the estate's top level on
 * screen, a draft open on its view (or Published), a `/graph/changes` stub that records each save,
 * and the helpers that drive it — keys, chevrons, what is staged, and whether the server was ever
 * asked about something the draft made. With `rules`, the view has display rules, and the server
 * says which entities and relationships each matches, and how many (boardRules.test.tsx). With no
 * domains the board opens empty; `status` is how the view's load ended, and `resolve` adds to what
 * the server says of the view's versioned graph (`kind: 'blank'`: a hand-built model).
 */
import 'fake-indexeddb/auto'
import type { ReactNode } from 'react'
import { act, fireEvent, render, renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { ReactFlowProvider } from '@xyflow/react'
import { expect } from 'vitest'

import { GraphExplorerCanvas } from '../GraphExplorerCanvas'
import { DEFAULT_SHAPE, ESTATE_TYPES, estateProvider, nodeOf, topLevel, type EstateShape, type HarnessReport } from '@/harness/graphFixtures'
import { ProviderOverride } from '@/providers/GraphProviderContext'
import { toCanvasNode } from '@/lib/canvasNodeMapper'
import { useCanvasStore, type LineageEdge } from '@/store/canvas'
import { useSchemaStore } from '@/store/schema'
import { useBranchStore } from '@/store/branchStore'
import { DEFAULT_FEATURES, useFeaturesStore } from '@/store/features'
import { usePersonaStore } from '@/store/persona'
import { useExplorerTopLevelFeed } from '@/store/graphExplorer'
import { useStagedChangesStore } from '@/store/stagedChangesStore'
import { useHierarchyBuilderStore } from '@/components/canvas/create/hierarchyBuilderStore'
import { useStageEntityCreation } from '@/components/canvas/create/useStageEntityCreation'
import { installJsdomLayout } from '@/test/canvasHarness'
import { RemoteGraphProvider } from '@/providers/RemoteGraphProvider'
import { CanvasProviderPillSlot } from '../../canvasProviderPill'
import type { DisplayRuleConfig } from '@/types/schema'
import type { HydrationStatus } from '@/hooks/useGraphHydration'

export const shape = { ...DEFAULT_SHAPE, domains: 3 }
/** The estate the board is mounted on: `shape`, or one a test asks for. */
let estate: EstateShape = shape
export const REAL = 'urn:system:saved-1'
export let report: HarnessReport
let restoreFetch = () => {}
/** The `/graph/changes` saves the board sent. */
export let saves: Array<{ ops: Array<{ op: string; kind: string; ref?: string }> }> = []

/** A view's display rules, and what the server says each matches: entities and relationships, by id. */
export interface BoardRules {
  library: DisplayRuleConfig[]
  entities?: Record<string, string[]>
  edges?: Record<string, string[]>
}
let rules: BoardRules | null = null
/** Answers that take the place of the estate's own, method by method, given the estate's
 *  (boardStatus.test.tsx: a roll-up that came back short). */
export type Answers = (estate: ReturnType<typeof estateProvider>) => Record<string, unknown>
let answers: Answers | null = null
/** What the server adds to its resolve of the view's graph (`kind: 'blank'`). */
let resolved: Record<string, unknown> = {}
/** The versioning API's other answers, by request (undefined: not found, as before). */
export type VersioningAnswers = (url: string, body: unknown) => unknown
let versioning: VersioningAnswers | null = null
const plainInstanceOf = Function.prototype[Symbol.hasInstance]

function seed(draft: boolean, edges: LineageEdge[] = [], status: HydrationStatus = 'ready') {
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
      // One containment relationship, so things can move from one parent to another.
      relationshipTypes: [{
        id: 'CONTAINS', name: 'Contains', sourceTypes: [], targetTypes: [], isContainment: true,
        visual: { strokeColor: '#94a3b8', strokeWidth: 1, strokeStyle: 'solid', animated: false, curveType: 'bezier' },
      }],
      globalVisuals: {},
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
  store.setGraph(topLevel(estate).map((id) => toCanvasNode(nodeOf(id, estate))), edges)
  store.setHydrationPhase('complete')
  // How the view's load ended — CanvasRouter's, mirrored into the store.
  store.setHydrationStatus(status)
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
    // What a delete takes with it: nothing past what the board holds.
    if (url.includes('/delete-impact')) return json({ nodes: [], edges: [], nodeTotal: 0, edgeTotal: 0 })
    const answered = url.includes('/versioning/') && versioning
      ? versioning(url, init?.body ? JSON.parse(String(init.body)) : null) : undefined
    if (answered !== undefined) return json(answered)
    if (url.includes('/versioning/')) return url.includes('/versioning/resolve') ? json({ graphId: 'g1', mainBranchId: 'main', mainHeadCommitSeq: 1, ...resolved }) : json({}, 404)
    return json(url.includes('/library') ? { viewId: 'v1', displayRules: rules?.library ?? [], savedQueries: [], canEdit: true } : {})
  }) as typeof globalThis.fetch
  restoreFetch = () => { globalThis.fetch = original }
}

/** Every call the board made of its provider, with the arguments as sent (the harness's own
 *  record keeps only counts for some). */
export let calls: Array<{ method: string; args: string }> = []
const asSent = (args: unknown[]) => {
  try { return JSON.stringify(args) } catch { return String(args) }
}
/** The provider, recording each call before it answers. */
function spied<T extends object>(provider: T): T {
  return new Proxy(provider, {
    get(target, prop, receiver) {
      const value = Reflect.get(target, prop, receiver)
      if (typeof value !== 'function') return value
      return (...args: unknown[]) => {
        calls.push({ method: String(prop), args: asSent(args) })
        return value.apply(target, args)
      }
    },
  })
}

/** The server's answers to the rule engine: which of the asked entities and relationships each
 *  rule matches, and each rule's total. */
function answeringRules<T extends object>(provider: T, given: BoardRules): T {
  return Object.assign(provider, {
    searchMembership: async (body: { items: Array<{ id: string }>; urns?: string[]; edges?: Array<{ id: string }> }) => {
      const urns = new Set(body.urns ?? [])
      const edgeIds = new Set((body.edges ?? []).map((e) => e.id))
      return {
        matches: Object.fromEntries(body.items.map((i) => [i.id, (given.entities?.[i.id] ?? []).filter((u) => urns.has(u))])),
        edgeMatches: Object.fromEntries(body.items.map((i) => [i.id, (given.edges?.[i.id] ?? []).filter((e) => edgeIds.has(e))])),
        errors: {}, notes: [],
      }
    },
    searchCounts: async (body: { items: Array<{ id: string }> }) => ({
      counts: Object.fromEntries(body.items.map((i) => [i.id, {
        count: (given.entities?.[i.id] ?? given.edges?.[i.id] ?? []).length, status: 'complete', sessionId: null, progress: null,
      }])),
      dataVersion: 'test', elapsedMs: 1,
    }),
    rulesAnswered: true,
  })
}

export function board() {
  const own = estateProvider(estate, 0, report)
  const base = answers ? Object.assign(own, answers(own)) : own
  const provider = spied(rules ? answeringRules(base, rules) : base)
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

export async function mount({ draft, assigned = {}, more, rules: given, edges, answer, pill, status, resolve, versions }: {
  draft: boolean; assigned?: Record<string, string>; more?: Partial<EstateShape>; rules?: BoardRules; edges?: LineageEdge[]
  answer?: Answers
  /** The versioning API's answers beyond the view's graph (a large draft's total, what folded
   *  containers hold). */
  versions?: VersioningAnswers
  /** What CanvasRouter hands the board to show in its status stack. */
  pill?: ReactNode
  /** How the view's load ended (ready unless said). */
  status?: HydrationStatus
  /** What the server adds to its resolve of the view's graph. */
  resolve?: Record<string, unknown>
}) {
  estate = { ...shape, ...more }
  rules = given ?? null
  answers = answer ?? null
  resolved = resolve ?? {}
  versioning = versions ?? null
  // The rule engine asks only the live API: with rules, this provider passes for it.
  if (rules) {
    Object.defineProperty(RemoteGraphProvider, Symbol.hasInstance, {
      configurable: true,
      value: (o: unknown) => !!(o && (o as { rulesAnswered?: boolean }).rulesAnswered) || plainInstanceOf.call(RemoteGraphProvider, o),
    })
  }
  installJsdomLayout()
  stubFetch(assigned)
  seed(draft, edges, status)
  saves = []
  calls = []
  report = { childPages: 0, topLevelPages: 0, rollupAsks: 0, edgeAsks: 0, inFlight: 0, maxInFlight: 0, trace: [] }
  const view = render(pill ? <CanvasProviderPillSlot value={pill}>{board()}</CanvasProviderPillSlot> : board())
  // The first card — or, with nothing at the top, the board itself.
  await waitFor(() => expect(estate.domains > 0 ? nodeEl('d:0') : document.querySelector('[data-testid="graph-board"]')).not.toBeNull())
  return view
}

export const nodeEl = (id: string) => document.querySelector<HTMLElement>(`.react-flow__node[data-id="${CSS.escape(id)}"]`)
export const chevronOf = (id: string) => nodeEl(id)!.querySelector<HTMLButtonElement>('.gx-chevron')!
export const press = (key: string, mods: { metaKey?: boolean; shiftKey?: boolean } = {}) =>
  act(async () => { fireEvent.keyDown(document.body, { key, ...mods }) })
export const staged = () => useStagedChangesStore.getState().changes
/** Until nothing the board asked for is still on its way. */
export const settled = () => waitFor(() => expect(report.inFlight).toBe(0), { timeout: 5000 })
/** Whether the server was ever asked about anything a draft made. */
export const askedAboutStaged = () =>
  JSON.stringify(report.trace).includes('urn:staged:') || calls.some((c) => c.args.includes('urn:staged:'))
export const changeOf = (id: string) => nodeEl(id)?.querySelector('[data-gx-change]')?.getAttribute('data-gx-change') ?? null

/** Stage a new system in a domain, as the builder does. */
export async function stageSystem(parentUrn: string, displayName = 'Ledger Two'): Promise<string> {
  const { result } = renderHook(() => useStageEntityCreation())
  let urn = ''
  await act(async () => { urn = result.current.stageEntity({ entityType: 'system', displayName, parentUrn }) })
  return urn
}

export async function openDomain(id: string) {
  await act(async () => { fireEvent.click(chevronOf(id)) })
  await waitFor(() => expect(nodeEl(`${id}/s:0`)).not.toBeNull())
  await settled()
}

/** After each test: the real fetch back, the live API alone passing for itself, and no query left
 *  on the page's address. */
export function resetBoard() {
  restoreFetch()
  answers = null
  versioning = null
  if (rules) {
    Object.defineProperty(RemoteGraphProvider, Symbol.hasInstance, { configurable: true, value: plainInstanceOf })
    rules = null
  }
  window.history.replaceState(null, '', '/')
}
