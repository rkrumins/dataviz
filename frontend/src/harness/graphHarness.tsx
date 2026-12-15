/**
 * Visual harness for the new Graph canvas — the REAL `GraphExplorerCanvas`, its toolbar, drawer
 * and menus, against an in-memory enterprise of millions of entities. No API, no auth.
 *
 *   npm run harness
 *   open http://localhost:5199/graph-harness.html?theme=dark
 *
 *   domains, systems, applications, containers, nested, tables, columns — the estate's fan-out
 *   hugeEvery / hugeTables — one nested container in N holds this many tables (paging)
 *   latency   ms each read waits (default 80)
 *   theme     `dark` for the dark palette
 *   persona   `business` (default `technical`)
 *   density   minimal | compact | comfortable | spacious
 *   motion    `on` to keep animations (off by default, for stable screenshots)
 *   draft     `1`: a draft open on the view, to edit in (the editing fixtures)
 *   large     `1` (with `draft`): the draft is past the change tree's cap — its total known at once,
 *             its breakdown by type not yet counted — and the server says how many saved changes
 *             each closed container holds (the large-draft fixture)
 *   blank     `1`: the view's graph is a blank (hand-built) model, which the reader may build
 *   load      how the view's load ended (default `ready`; `unavailable`: it failed)
 *   status    `1`: the roll-ups come back short under the graph store's memory limit, and the
 *             tab's memory is pinned (the status fixture)
 *
 * `window.__harness` reports the reads the canvas made; `window.__rf` is the React Flow instance
 * (zoom, fit, read node positions) for scripts/graph-shot.mjs.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MotionGlobalConfig } from 'framer-motion'
import { useEffect } from 'react'
import { createRoot } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { ReactFlowProvider, useReactFlow } from '@xyflow/react'

import '../styles/globals.css'
import { GraphExplorerCanvas } from '../components/canvas/graph/GraphExplorerCanvas'
import { NotificationStack, useNotificationStore } from '../components/ui/notifications'
import { toCanvasNode } from '../lib/canvasNodeMapper'
import { ProviderOverride } from '../providers/GraphProviderContext'
import { useStageEntityCreation, type StageEntityInput } from '../components/canvas/create/useStageEntityCreation'
import { buildChangeSet } from '../features/versioning/model/changeModel'
import { stageNodeEdit } from '../features/versioning/model/stageNodeEdit'
import { useStagedChangesStore } from '../store/stagedChangesStore'
import { useBranchStore } from '../store/branchStore'
import { useAuthStore } from '../store/auth'
import { useCanvasStore, type LineageEdge } from '../store/canvas'
import { DEFAULT_FEATURES, useFeaturesStore } from '../store/features'
import { useExplorerTopLevelFeed } from '../store/graphExplorer'
import { usePersonaStore } from '../store/persona'
import { usePreferencesStore, type CanvasDensity, type LineageRenderMode } from '../store/preferences'
import { revealNodeOnCanvas } from '../store/canvasReveal'
import { useSchemaStore } from '../store/schema'
import { appLinks, DEFAULT_SHAPE, defaultEstate, ESTATE_PEOPLE, FLOW_TYPE, LINK_TYPES, modelProvider, type EstateShape, type HarnessReport } from './graphFixtures'
import { scaleEstate } from './graphScaleFixtures'
import { estateSearch } from './graphSearch'
import { RemoteGraphProvider } from '../providers/RemoteGraphProvider'
import type { HydrationStatus } from '../hooks/useGraphHydration'

const params = new URLSearchParams(window.location.search)
const num = (key: string, fallback: number) => (params.has(key) ? Number(params.get(key)) : fallback)
const shape: EstateShape = {
  domains: num('domains', DEFAULT_SHAPE.domains),
  systems: num('systems', DEFAULT_SHAPE.systems),
  applications: num('applications', DEFAULT_SHAPE.applications),
  containers: num('containers', DEFAULT_SHAPE.containers),
  nested: num('nested', DEFAULT_SHAPE.nested),
  tables: num('tables', DEFAULT_SHAPE.tables),
  columns: num('columns', DEFAULT_SHAPE.columns),
  hugeEvery: num('hugeEvery', DEFAULT_SHAPE.hugeEvery),
  hugeTables: num('hugeTables', DEFAULT_SHAPE.hugeTables),
  shared: num('shared', DEFAULT_SHAPE.shared),
}
const LATENCY = num('latency', 80)
const dark = params.get('theme') === 'dark'
const persona = params.get('persona') === 'business' ? 'business' : 'technical'

MotionGlobalConfig.skipAnimations = params.get('motion') !== 'on'
if (params.get('motion') !== 'on') document.documentElement.classList.add('reduce-motion')
document.documentElement.classList.toggle('dark', dark)
document.body.style.margin = '0'

// `estate=scale`: the scale estate (`scaleEstateSpec.json`, ~5.3M entities); else the default one,
// shaped by the URL.
const estate = params.get('estate') === 'scale' ? scaleEstate() : defaultEstate(shape)
// `draft=1`: a draft is open on the view, so the board takes edits.
const draft = params.get('draft') === '1'
const DRAFT = 'harness-draft'
// `large=1`: the draft has a versioned graph, past the change tree's cap.
const large = draft && params.get('large') === '1'
/** With `large=1`: what a container holds saved on the draft — added, modified, removed, at any
 *  depth. Two top-level entities in three hold some, and each shares what it holds out among its
 *  children (one in four holding none), so an opened card's children hold what it said it held. */
const insideHeld = new Map<string, [number, number, number] | null>()
const fnv = (text: string) => {
  let h = 2166136261
  for (let i = 0; i < text.length; i++) h = Math.imul(h ^ text.charCodeAt(i), 16777619) >>> 0
  return h
}
function heldInside(urn: string): [number, number, number] | null {
  if (insideHeld.has(urn)) return insideHeld.get(urn)!
  const cut = urn.lastIndexOf('/')
  let held: [number, number, number] | null
  if (cut < 0) {
    const h = fnv(urn)
    held = h % 3 === 0 ? null
      : [(h >>> 4) % 4 === 0 ? (h >>> 6) % 40 : 0, (h >>> 9) % (h % 5 === 0 ? 2400 : 90) + 1, (h >>> 14) % 6 === 0 ? (h >>> 17) % 9 + 1 : 0]
  } else {
    const parent = urn.slice(0, cut)
    const above = heldInside(parent)
    const weight = (kid: string) => fnv(kid) % 4
    const total = above ? estate.childrenOf(parent).reduce((n, kid) => n + weight(kid), 0) : 0
    const share = above && total ? above.map((n) => Math.floor(n * weight(urn) / total)) as [number, number, number] : null
    held = share?.some((n) => n > 0) ? share : null
  }
  insideHeld.set(urn, held)
  return held
}
// `blank=1`: the view's graph is a blank model — the view has a data source, so its graph is asked
// after, and the answer says `blank`.
const blank = params.get('blank') === '1'
/** The creation hook's stageEntity, from `ExposeEdits` (a hook lives in a component). */
let stageChild: ((input: StageEntityInput) => string) | null = null
/** With `draft=1`, for the editing fixtures: edits made as the board makes them — F2's rename, the
 *  builder's new entity (a delete is the Delete key's own) — and changes already saved on the draft. */
const edits = {
  rename: (id: string, label: string) => {
    const node = useCanvasStore.getState().nodes.find((n) => n.id === id)
    if (node) stageNodeEdit(id, node.data, { ...node.data, label })
  },
  addChild: (parentUrn: string, displayName: string, entityType = 'system') =>
    stageChild?.({ entityType, displayName, parentUrn }) ?? null,
  saved: (changes: Array<{ id: string; status: 'added' | 'modified' }>) =>
    useBranchStore.getState().setActiveChangeSet(buildChangeSet(changes.map(({ id, status }) => ({
      entityId: id, urn: id, kind: 'node' as const, status, label: estate.nameOf(id), origin: { source: 'branch' as const, branchId: DRAFT },
    })))),
  /** What is staged, by type. */
  staged: () => useStagedChangesStore.getState().changes.map((c) => c.type),
}
const report: HarnessReport = { childPages: 0, topLevelPages: 0, rollupAsks: 0, edgeAsks: 0, inFlight: 0, maxInFlight: 0, work: [], ...(params.has('trace') ? { trace: [] } : {}) }
;(window as unknown as { __harness: unknown }).__harness = {
  report,
  shape,
  /** For the shot script: a container's children in the server's order, and an application's
   *  downstream applications. */
  childrenOf: (urn: string) => estate.childrenOf(urn),
  appLinks: (app: string) => appLinks(app, shape),
  /** Go to an entity on the board, as the drawer's Locate does. */
  reveal: (urn: string) => revealNodeOnCanvas(urn),
  /** How much the canvas holds: loaded entities and relationships (the scale probe reads them). */
  held: () => ({ nodes: useCanvasStore.getState().nodes.length, edges: useCanvasStore.getState().edges.length }),
  /** Entities in the estate (a number: they are generated, never held). */
  total: estate.total(),
  /** Forget what the estate has worked out, so a heap reading is the board's alone. */
  dropCaches: () => estate.dropCaches?.(),
  /** The notices raised so far (on screen and gone), each with its id: ids only ever grow, so a
   *  fixture waits for the notice its own press raised. */
  notices: () => {
    const { notifications, history } = useNotificationStore.getState()
    return [...notifications, ...history].map((n) => ({ id: n.id, message: n.message }))
  },
  /** The estate itself, for the scale fixtures to find their way (a chain, a wide container). */
  estate,
  ...(draft ? edits : {}),
}
const provider = modelProvider(estate, LATENCY, report)
// The search server (`graphSearch.ts`), with the round trip's latency. The search pipeline asks only
// the live API, so this provider passes for it.
const searchEstate = estateSearch(estate)
Object.assign(provider, {
  searchAdvanced: async (query: Parameters<typeof searchEstate>[0]) => {
    if (LATENCY > 0) await new Promise((r) => setTimeout(r, LATENCY))
    return searchEstate(query)
  },
  // What the search panels ask the live API besides: nothing to report.
  discoverSearchableProperties: async () => ({ labels: {}, edges: {}, blobOnlyLabels: [], elapsedMs: 0 }),
})
// `rules=1`: the view's display rules — a tint, a dashed frame, and one that styles relationships —
// with the server's answers: which of the entities and relationships the engine asks about each one
// matches (by its place in the estate), and how many in all (fixture numbers).
const RULE_MATCH: Record<string, (id: string) => boolean> = {
  gold: (urn) => /^d:[02]$|\/s:1$|\/t:0$|\/col:1$/.test(urn),
  review: (urn) => /^d:1$|\/a:2$|\/col:3$/.test(urn),
  critical: (id) => id.startsWith('link:SHARES_WITH:') || (id.startsWith('flow:') && id.split('>')[0].endsWith('/col:0')),
}
const RULE_COUNTS: Record<string, number> = { gold: 1240, review: 860, critical: 312 }
const DISPLAY_RULES = params.get('rules') === '1' ? [
  { id: 'gold', name: 'Gold tier', color: '#d97706', style: { fill: true } },
  { id: 'review', name: 'Needs review', color: '#e11d48', style: { frame: 'dashed' } },
  { id: 'critical', name: 'Critical feed', color: '#0d9488', target: 'relationships', style: { dash: 'dashed', width: 3 } },
].map((rule, i) => ({
  enabled: true, createdAt: `2026-01-0${i + 1}T00:00:00Z`,
  predicate: rule.target ? { kind: 'edges', edgeTypes: ['SHARES_WITH', FLOW_TYPE] } : { kind: 'group', op: 'and', children: [] },
  ...rule,
})) : []
if (DISPLAY_RULES.length > 0) {
  Object.assign(provider, {
    searchMembership: async (body: { items: Array<{ id: string }>; urns?: string[]; edges?: Array<{ id: string }> }) => {
      if (LATENCY > 0) await new Promise((r) => setTimeout(r, LATENCY))
      const pick = (id: string, asked: string[]) => asked.filter((x) => RULE_MATCH[id]?.(x))
      const edges = (body.edges ?? []).map((e) => e.id)
      return {
        matches: Object.fromEntries(body.items.map((i) => [i.id, pick(i.id, body.urns ?? [])])),
        edgeMatches: Object.fromEntries(body.items.map((i) => [i.id, pick(i.id, edges)])),
        errors: {}, notes: [],
      }
    },
    searchCounts: async (body: { items: Array<{ id: string }> }) => ({
      counts: Object.fromEntries(body.items.map((i) => [i.id, { count: RULE_COUNTS[i.id] ?? 0, status: 'complete', sessionId: null, progress: null }])),
      dataVersion: 'harness', elapsedMs: 1,
    }),
  })
}
// `status=1`: every roll-up comes back cut short under the graph store's per-query memory limit
// (the banner the board's status stack shows for it).
if (params.get('status') === '1') {
  const asked = provider.getAggregatedEdges.bind(provider)
  Object.assign(provider, {
    getAggregatedEdges: async (...args: Parameters<typeof asked>) => ({
      ...(await asked(...args)),
      staleReason: 'query_memory',
      degradedDetail: { kind: 'query_memory', endpoint: 'falkordb-0:6379' },
    }),
  })
  usePreferencesStore.setState({ showMemoryUsage: true } as never)
}
const plainInstanceOf = Function.prototype[Symbol.hasInstance]
Object.defineProperty(RemoteGraphProvider, Symbol.hasInstance, {
  value: (o: unknown) => o === provider || plainInstanceOf.call(RemoteGraphProvider, o),
})

const realFetch = globalThis.fetch
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
  if (!url.includes('/api/')) return realFetch(input, init)
  const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })
  if (url.includes('/directory/people')) {
    const ids = (new URL(url, location.origin).searchParams.get('ids') ?? '').split(',')
    return json(ESTATE_PEOPLE.filter((p) => ids.includes(p.id)))
  }
  if (url.includes('/versioning/')) {
    if (large && url.includes('/diff-vs-main')) {
      return json({ added: [], removed: [], modified: [], tooLarge: { changed: 250_000, limit: 100_000 } })
    }
    if (large && url.includes('/diff/inside')) {
      const urns: string[] = JSON.parse(String(init?.body ?? '{}')).urns ?? []
      return json({ inside: Object.fromEntries(urns.flatMap((u) => { const held = heldInside(u); return held ? [[u, held]] : [] })), steppable: false })
    }
    return url.includes('/versioning/resolve')
      ? json({ graphId: 'g1', mainBranchId: 'main', mainHeadCommitSeq: 1, ...(blank ? { kind: 'blank' } : {}) })
      : json({ detail: 'not found' }, 404)
  }
  return json(url.includes('/library') ? { viewId: 'harness-view', displayRules: DISPLAY_RULES, savedQueries: [], canEdit: true } : {})
}) as typeof globalThis.fetch

usePersonaStore.setState({ mode: persona })
// A blank model's reader may build it (its "Start building").
if (blank) {
  useAuthStore.setState({
    permissions: { sid: 'harness', global: [], ws: { 'harness-ws': ['workspace:datasource:manage'] } }, permissionsStatus: 'ready',
  } as never)
}
useFeaturesStore.setState({ values: { ...DEFAULT_FEATURES, graphExplorerEnabled: true, ...(draft ? { editModeEnabled: true } : {}) } } as never)
// A draft is the view's (its workspace and id). No data source, and no versioned graph but with
// `large=1` (whose total and containers the stub above answers): the fixtures stage changes, they
// never save them.
useBranchStore.setState((draft
  ? { workspaceId: 'harness-ws', dataSourceId: null, viewId: 'harness-view', currentBranchId: DRAFT, ...(large ? { graphId: 'g1' } : {}) }
  : { workspaceId: null, dataSourceId: null, viewId: null, currentBranchId: null }) as never)
const density = params.get('density') as CanvasDensity | null
if (density) usePreferencesStore.setState({ canvasDensity: density } as never)
// Edge density: stubs (On hover), click, auto (Adaptive), raw (All edges).
const lines = params.get('lines') as LineageRenderMode | null
if (lines) usePreferencesStore.setState({ boardLineMode: lines } as never)
useSchemaStore.setState({
  activeViewId: 'harness-view',
  schema: {
    id: 'harness', name: 'harness', version: '1',
    entityTypes: estate.types.map((t, level) => ({
      id: t.id, name: t.name, pluralName: t.plural, description: '', fields: [],
      visual: { icon: t.icon, color: t.color, shape: 'rounded', size: 'md', borderStyle: 'solid', showInMinimap: true },
      hierarchy: { level, canContain: [...t.holds], canBeContainedBy: [], defaultExpanded: false, rollUpFields: [] },
      behavior: { selectable: true, draggable: true, expandable: t.holds.length > 0, traceable: true, clickAction: 'select', doubleClickAction: 'expand' },
    })),
    // Containment, lineage, and the estate's other relationship types (links). The view names none
    // of them (`visibleRelationshipTypes: []`): the board draws every declared type.
    relationshipTypes: [
      { id: 'CONTAINS', name: 'Contains', color: '#94a3b8', containment: true },
      { id: 'FLOWS_TO', name: 'Flows to', color: '#6366f1', lineage: true },
      ...LINK_TYPES,
      // In a draft, a second lineage type: a link drawn between two systems then asks which.
      ...(draft ? [{ id: 'FEEDS', name: 'Feeds', color: '#0ea5e9', lineage: true }] : []),
    ].map((r) => ({
      id: r.id, name: r.name, sourceTypes: [], targetTypes: [],
      visual: { strokeColor: r.color, strokeWidth: 1.5, strokeStyle: 'solid', animated: false, animationSpeed: 'normal', arrowType: 'arrow', curveType: 'bezier' },
      bidirectional: 'bidirectional' in r ? r.bidirectional : false, showLabel: false,
      isContainment: 'containment' in r, isLineage: 'lineage' in r,
    })),
    globalVisuals: {},
    containmentEdgeTypes: ['CONTAINS'], lineageEdgeTypes: draft ? ['FLOWS_TO', 'FEEDS'] : ['FLOWS_TO'],
    rootEntityTypes: ['domain'], defaultViewId: 'harness-view',
    views: [{
      id: 'harness-view', name: 'Enterprise estate', workspaceId: 'harness-ws', ...(blank ? { dataSourceId: 'harness-ds' } : {}),
      content: { visibleEntityTypes: [], visibleRelationshipTypes: [], defaultDepth: 3, maxDepth: 10, rootEntityTypes: [] },
      layout: { type: 'graph' }, filters: {}, entityOverrides: {}, isDefault: true,
    }],
  },
} as never)

// The first top-level page, as the shared hydration loads it.
const top = estate.topLevel()
const firstPage = top.slice(0, 200)
const store = useCanvasStore.getState()
store.setGraph(firstPage.map((id) => toCanvasNode(estate.nodeOf(id))), [] as LineageEdge[])
store.setHydrationPhase('complete')
store.setHydrationStatus((params.get('load') ?? 'ready') as HydrationStatus)
useExplorerTopLevelFeed.getState().set({
  viewId: 'harness-view',
  cursor: firstPage.length < top.length ? estate.nameOf(firstPage[firstPage.length - 1]) : null,
  hasMore: firstPage.length < top.length,
  total: top.length,
  loading: false,
})

/** `draft=1`: hands the builder's creation hook to `__harness.addChild`. */
function ExposeEdits() {
  const { stageEntity } = useStageEntityCreation()
  useEffect(() => { stageChild = stageEntity }, [stageEntity])
  return null
}

/** The React Flow instance, for the shot script. */
export function ExposeFlow() {
  const rf = useReactFlow()
  useEffect(() => { (window as unknown as { __rf: unknown }).__rf = rf }, [rf])
  return null
}

createRoot(document.getElementById('root')!).render(
  <MemoryRouter>
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ProviderOverride value={{
        provider, isLoading: false, error: null, scopeKind: 'ready',
        workspaceId: 'harness-ws', dataSourceId: null, providerReady: true, providerVersion: 1,
      } as never}>
        <ReactFlowProvider>
          <ExposeFlow />
          {draft && <ExposeEdits />}
          <div style={{ height: '100vh', width: '100vw' }} className="bg-canvas">
            <GraphExplorerCanvas />
          </div>
        </ReactFlowProvider>
        <NotificationStack />
      </ProviderOverride>
    </QueryClientProvider>
  </MemoryRouter>,
)
