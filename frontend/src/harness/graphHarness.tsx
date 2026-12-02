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
import { NotificationStack } from '../components/ui/notifications'
import { toCanvasNode } from '../lib/canvasNodeMapper'
import { ProviderOverride } from '../providers/GraphProviderContext'
import { useBranchStore } from '../store/branchStore'
import { useCanvasStore, type LineageEdge } from '../store/canvas'
import { DEFAULT_FEATURES, useFeaturesStore } from '../store/features'
import { useExplorerTopLevelFeed } from '../store/graphExplorer'
import { usePersonaStore } from '../store/persona'
import { usePreferencesStore, type CanvasDensity, type LineageRenderMode } from '../store/preferences'
import { revealNodeOnCanvas } from '../store/canvasReveal'
import { useSchemaStore } from '../store/schema'
import { appLinks, DEFAULT_SHAPE, defaultEstate, ESTATE_PEOPLE, LINK_TYPES, modelProvider, type EstateShape, type HarnessReport } from './graphFixtures'
import { scaleEstate } from './graphScaleFixtures'
import { estateSearch } from './graphSearch'
import { RemoteGraphProvider } from '../providers/RemoteGraphProvider'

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
  /** The estate itself, for the scale fixtures to find their way (a chain, a wide container). */
  estate,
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
    return url.includes('/versioning/resolve') ? json({ graphId: 'g1', mainBranchId: 'main', mainHeadCommitSeq: 1 }) : json({ detail: 'not found' }, 404)
  }
  return json(url.includes('/library') ? { viewId: 'harness-view', displayRules: [], savedQueries: [], canEdit: true } : {})
}) as typeof globalThis.fetch

usePersonaStore.setState({ mode: persona })
useFeaturesStore.setState({ values: { ...DEFAULT_FEATURES, graphExplorerEnabled: true } } as never)
useBranchStore.setState({ workspaceId: null, dataSourceId: null, viewId: null, currentBranchId: null } as never)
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
    ].map((r) => ({
      id: r.id, name: r.name, sourceTypes: [], targetTypes: [],
      visual: { strokeColor: r.color, strokeWidth: 1.5, strokeStyle: 'solid', animated: false, animationSpeed: 'normal', arrowType: 'arrow', curveType: 'bezier' },
      bidirectional: 'bidirectional' in r ? r.bidirectional : false, showLabel: false,
      isContainment: 'containment' in r, isLineage: 'lineage' in r,
    })),
    globalVisuals: {},
    containmentEdgeTypes: ['CONTAINS'], lineageEdgeTypes: ['FLOWS_TO'],
    rootEntityTypes: ['domain'], defaultViewId: 'harness-view',
    views: [{
      id: 'harness-view', name: 'Enterprise estate', workspaceId: 'harness-ws',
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
store.setHydrationStatus('ready')
useExplorerTopLevelFeed.getState().set({
  viewId: 'harness-view',
  cursor: firstPage.length < top.length ? estate.nameOf(firstPage[firstPage.length - 1]) : null,
  hasMore: firstPage.length < top.length,
  total: top.length,
  loading: false,
})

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
          <div style={{ height: '100vh', width: '100vw' }} className="bg-canvas">
            <GraphExplorerCanvas />
          </div>
        </ReactFlowProvider>
        <NotificationStack />
      </ProviderOverride>
    </QueryClientProvider>
  </MemoryRouter>,
)
