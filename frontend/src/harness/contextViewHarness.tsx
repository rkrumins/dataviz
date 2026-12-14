/**
 * Visual harness for the Context View canvas — the REAL `ContextViewCanvas`,
 * its header, columns, status stack, menus and toasts, against an in-memory
 * graph. No API, no auth. It exists because the canvas's layering cannot be
 * judged anywhere else: jsdom has no layout and no stacking, so a notice that
 * a column header paints over is "in the document" there.
 *
 *   npm run harness
 *   open http://localhost:5199/context-view-harness.html?fixture=top&theme=dark
 *
 *   fixture   `top`    every notice the top of the canvas can show at once
 *                      (`searchMode=isolate|hide` for the header search token's others)
 *             `trace`  a trace walking (its capsule), with the provider pill
 *             `tracelong` a trace whose walk lands: the Data Lake feeds 64
 *                      of 80 dashboards, so a long trace column can be
 *                      scrolled end to end with its lines on
 *             `scale`  a warehouse of `containers` schemas × `children` tables
 *                      (default 500 × 200), to expand a level at a time
 *             `create` a draft whose columns each add differently: Finance (a
 *                      column mapped to the Finance domain), Domains (several
 *                      top-level domains) and Apps (a type that needs a domain)
 *             `draft`  a draft of 31,580 saved changes over the warehouse: each folded
 *                      container says how many it holds (the counts a draft's
 *                      `/diff/inside` answers), and a click on one steps through them
 *             `rules`  the view's relationship display rules painting its
 *                      lines: Critical feed (rose, dashed) on the Data Lake's
 *                      flows, Finance owned (emerald) on one of the
 *                      Warehouse's; `select=d0` selects a dashboard, so its
 *                      lines carry the rules' chips
 *   health    with `create`: the source changed under the view — two placements point at
 *             entities it no longer holds, an Archive column's entity is gone, and three new
 *             Domains (Treasury, Legal, Research) aren't placed: the view-health chips
 *   views     with `create`: the view's data source has this many views the reader can see
 *             (so a data move names the others it reaches), and a delete's impact is read
 *             from the graph (so Delete layer… counts what deleting from the data takes)
 *   editing   with `create`: `off` — the draft takes no data edits (Editing is turned off)
 *   theme     `dark` for the dark palette
 *   persona   `business` (default `technical`)
 *   latency   ms each child page waits (default 0; `scale` defaults to 120)
 *   batch     `0` for a provider without `getChildrenBatch` (an older server)
 *   typed     a search typed in the header box is answered, by name, over the
 *             warehouse's schemas and tables and the dashboards (the search
 *             panel asks the API for more than that, so leave it shut)
 *
 * `window.__harness` reports the child-page requests the canvas made (single
 * pages, and batches of first pages) and the most it ever had in flight at
 * once — the expansion's bound, read off the real queue rather than asserted
 * about it.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MotionGlobalConfig } from 'framer-motion'
import { createRoot } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'

import '../styles/globals.css'
import { ContextViewCanvas } from '../components/canvas/context-view/ContextViewCanvas'
import { CanvasProviderStatePill } from '../components/canvas/CanvasProviderStateOverlay'
import { CanvasProviderPillSlot } from '../components/canvas/canvasProviderPill'
import { NotificationStack } from '../components/ui/notifications'
import { specFor, visibilityOf } from '../features/narrow/model'
import { useNarrowStore } from '../features/narrow/narrowStore'
import { toCanvasNode } from '../lib/canvasNodeMapper'
import { ProviderOverride } from '../providers/GraphProviderContext'
import { RemoteGraphProvider } from '../providers/RemoteGraphProvider'
import { useBranchStore } from '../store/branchStore'
import { useCanvasStore, type LineageEdge } from '../store/canvas'
import { DEFAULT_FEATURES, useFeaturesStore } from '../store/features'
import { usePersonaStore } from '../store/persona'
import { usePreferencesStore } from '../store/preferences'
import { useSchemaStore } from '../store/schema'
import { useWorkspacesStore } from '../store/workspaces'
import { useSearchStore, type CanvasFilterMode } from '../store/searchStore'
import type { GraphDataProvider, GraphNode } from '../providers/GraphDataProvider'
import type { MembershipResult } from '../types/membership'

const params = new URLSearchParams(window.location.search)
const fixture = params.get('fixture') ?? 'top'
const dark = params.get('theme') === 'dark'
const persona = params.get('persona') === 'business' ? 'business' : 'technical'
const CONTAINERS = Number(params.get('containers') ?? (fixture === 'scale' ? 500 : 12))
const CHILDREN = Number(params.get('children') ?? (fixture === 'scale' ? 200 : 8))
const LATENCY = Number(params.get('latency') ?? (fixture === 'scale' ? 120 : 0))
// `views`: the view has a data source, with this many views on it the reader can see.
const SOURCE = params.has('views') ? 'harness-ds' : null
const BATCH = params.get('batch') !== '0'

MotionGlobalConfig.skipAnimations = true
document.documentElement.classList.toggle('dark', dark)
document.body.style.margin = '0'

// ── The graph ─────────────────────────────────────────────────────────────
// Warehouse › schema_i › table_i_j › column_i_j_k, built on demand from the
// id: a 100,000-table warehouse costs nothing until a page of it is asked for.
const COLUMNS = 3
const node = (urn: string, displayName: string, entityType: string, childCount: number): GraphNode =>
  ({ urn, displayName, entityType, childCount, properties: {} }) as unknown as GraphNode
const DASHBOARDS = fixture === 'tracelong' ? 80 : 4
const DASHBOARD_NAMES = ['Revenue', 'Churn', 'Pipeline', 'Retention']
const CREATE = fixture === 'create'
// `draft`: a draft is open over the warehouse, its saved changes counted under each container.
const DRAFT = fixture === 'draft'
// `health`: the source has changed under the `create` view (see the header).
const HEALTH = CREATE && params.has('health')
const NEW_DOMAINS = HEALTH ? ['Treasury', 'Legal', 'Research'] : []
const DOMAINS = ['Finance', 'Sales', 'Marketing', 'Operations', 'People']
const APPS: Record<string, string[]> = { Finance: ['Billing', 'Ledger', 'Payroll'], Sales: ['CRM', 'Quotes'], Marketing: ['Campaigns'] }
const ROOTS: GraphNode[] = CREATE ? DOMAINS.map((d) => node(`dom:${d}`, d, 'domain', APPS[d]?.length ?? 0)) : [
  node('wh', 'Warehouse', 'warehouse', CONTAINERS),
  node('lake', 'Data Lake', 'warehouse', 4),
  ...Array.from({ length: DASHBOARDS }, (_, i) =>
    node(`d${i}`, `${DASHBOARD_NAMES[i % 4]} dashboard${i < 4 ? '' : ` ${Math.floor(i / 4) + 1}`}`, 'dashboard', 0)),
]
// In the source, not on the canvas: a curated view loads only what it places.
const UNPLACED: GraphNode[] = NEW_DOMAINS.map((d) => node(`dom:${d}`, d, 'domain', 0))
function childrenOf(urn: string): GraphNode[] {
  if (CREATE) return (APPS[urn.replace(/^dom:/, '')] ?? []).map((a) => node(`app:${a}`, a, 'app', 0))
  if (urn === 'wh') return Array.from({ length: CONTAINERS }, (_, i) => node(`s${i}`, `schema_${String(i).padStart(3, '0')}`, 'schema', CHILDREN))
  if (urn === 'lake') return Array.from({ length: 4 }, (_, i) => node(`lk${i}`, `bucket_${i}`, 'schema', 0))
  const schema = urn.match(/^s(\d+)$/)
  if (schema) return Array.from({ length: CHILDREN }, (_, j) => node(`t${schema[1]}_${j}`, `table_${schema[1]}_${String(j).padStart(3, '0')}`, 'table', COLUMNS))
  const table = urn.match(/^t(\d+)_(\d+)$/)
  if (table) return Array.from({ length: COLUMNS }, (_, k) => node(`c${table[1]}_${table[2]}_${k}`, ['id', 'amount', 'created_at'][k]!, 'column', 0))
  return []
}
function parentOf(urn: string): string | undefined {
  if (CREATE) {
    const d = Object.keys(APPS).find((k) => APPS[k].includes(urn.replace(/^app:/, '')))
    return urn.startsWith('app:') && d ? `dom:${d}` : undefined
  }
  if (/^s\d+$/.test(urn)) return 'wh'
  if (/^lk\d+$/.test(urn)) return 'lake'
  const t = urn.match(/^t(\d+)_\d+$/)
  if (t) return `s${t[1]}`
  const c = urn.match(/^c(\d+)_(\d+)_\d+$/)
  return c ? `t${c[1]}_${c[2]}` : undefined
}
function lookup(urn: string): GraphNode | undefined {
  const root = [...ROOTS, ...UNPLACED].find((r) => r.urn === urn)
  if (root) return root
  const parent = parentOf(urn)
  return parent ? childrenOf(parent).find((c) => c.urn === urn) : undefined
}

const LAYERS = CREATE ? [
  { id: 'fin', name: 'Finance', color: '#10b981', order: 0, entityTypes: [], rules: [], anchorUrn: 'dom:Finance' },
  { id: 'domains', name: 'Domains', color: '#6366f1', order: 1, entityTypes: ['domain'], rules: [] },
  { id: 'apps', name: 'Apps', color: '#f59e0b', order: 2, entityTypes: ['app'], rules: [] },
  ...(HEALTH ? [{ id: 'archive', name: 'Archive', color: '#ec4899', order: 3, entityTypes: [], rules: [], anchorUrn: 'dom:Archive', nameFromAnchor: true }] : []),
] : [
  { id: 'sources', name: 'Sources', color: '#6366f1', order: 0, entityTypes: [], rules: [] },
  { id: 'reports', name: 'Reports', color: '#f59e0b', order: 1, entityTypes: [], rules: [] },
]
const ASSIGNMENTS: Record<string, { layerId: string }> = CREATE
  ? {
    ...Object.fromEntries(DOMAINS.map((d) => [`dom:${d}`, { layerId: d === 'Finance' ? 'fin' : 'domains' }])),
    // Placed before the source changed: two entities it no longer holds, and the Archive column's own.
    ...(HEALTH ? { 'dom:Legacy': { layerId: 'domains' }, 'app:Forecasts': { layerId: 'apps' }, 'dom:Archive': { layerId: 'archive' } } : {}),
  }
  : {
    wh: { layerId: 'sources' }, lake: { layerId: 'sources' },
    ...Object.fromEntries(Array.from({ length: DASHBOARDS }, (_, i) => [`d${i}`, { layerId: 'reports' }])),
  }

// `tracelong`'s walk: the Data Lake feeds the first 64 dashboards, in the
// closure's wire shape. Every line ends on the focus, so every line moves.
// The coarse leg has no roll-ups to offer, so it answers with the focus alone.
const LONG_FED = 64
function longWalk(coarse: boolean) {
  const fed = coarse ? [] : ROOTS.filter((n) => /^d\d+$/.test(n.urn)).slice(0, LONG_FED)
  return {
    focus: { urn: 'lake', level: 0, entityType: 'warehouse' },
    nodes: [lookup('lake')!, ...fed],
    edges: fed.map((d) => ({ id: `r:lake>${d.urn}`, sourceUrn: 'lake', targetUrn: d.urn, edgeType: 'TRANSFORMS', properties: {} })),
    containmentEdges: [],
    upstreamUrns: new Set<string>(),
    downstreamUrns: new Set(fed.map((d) => d.urn)),
    effectiveLevel: 0, isInherited: false, inheritedFromUrn: null,
    truncated: false, truncationReason: null,
    frontierUp: [], frontierDown: [], seedTruncated: false,
    grain: coarse ? 'coarse' : 'fine',
  }
}
// `create`'s ontology: a Domain holds Apps and Data Platforms; an App holds Services.
const type = (id: string, name: string, icon: string, color: string, level: number, canContain: string[], canBeContainedBy: string[]) => ({
  id, name, pluralName: `${name}s`, description: '', visual: { icon, color, shape: 'rounded', size: 'md', borderStyle: 'solid', showInMinimap: true },
  fields: [], behavior: { selectable: true, draggable: true, expandable: canContain.length > 0, traceable: true, collapsible: true },
  hierarchy: { level, canContain, canBeContainedBy, defaultExpanded: false, rollUpFields: [] },
})
const ENTITY_TYPES = CREATE ? [
  type('domain', 'Domain', 'Building2', '#6366f1', 0, ['app', 'dataPlatform'], []),
  type('app', 'App', 'AppWindow', '#10b981', 1, ['service'], ['domain']),
  type('dataPlatform', 'Data Platform', 'Database', '#0ea5e9', 1, [], ['domain']),
  type('service', 'Service', 'Server', '#f59e0b', 2, [], ['app']),
] : []
const RELATIONSHIP_TYPES = CREATE ? [{
  id: 'CONTAINS', name: 'Contains', sourceTypes: [], targetTypes: [], isContainment: true, isLineage: false,
  visual: { strokeColor: '#94a3b8', strokeWidth: 1, strokeStyle: 'solid', animated: false, curveType: 'bezier' },
}] : []

// ── The network ───────────────────────────────────────────────────────────
const report = { childPages: 0, batches: 0, inFlight: 0, maxInFlight: 0 }
;(window as unknown as { __harness: typeof report }).__harness = report
const wait = (ms: number) => new Promise((r) => setTimeout(r, ms))
async function request<T>(read: () => T): Promise<T> {
  report.inFlight += 1
  report.maxInFlight = Math.max(report.maxInFlight, report.inFlight)
  try {
    if (LATENCY) await wait(LATENCY)
    return read()
  } finally {
    report.inFlight -= 1
  }
}
function pageOf(urn: string, offset = 0, limit = 100) {
  const all = childrenOf(urn)
  const page = all.slice(offset, offset + limit)
  const next = offset + page.length
  return {
    children: page,
    containmentEdges: page.map((c) => ({ id: `c:${urn}>${c.urn}`, sourceUrn: urn, targetUrn: c.urn, edgeType: 'CONTAINS' })),
    lineageEdges: [],
    totalChildren: all.length,
    hasMore: next < all.length,
    nextOffset: next < all.length ? next : null,
    nextCursor: null,
  }
}

const provider = {
  scopeKey: 'harness',
  getChildren: async (urn: string) => childrenOf(urn),
  getChildrenWithEdges: async (urn: string, opts?: { offset?: number; limit?: number }) => {
    report.childPages += 1
    return request(() => pageOf(urn, opts?.offset, opts?.limit))
  },
  ...(BATCH ? {
    getChildrenBatch: async (parents: Array<{ urn: string; offset?: number }>, opts?: { limit?: number }) => {
      report.batches += 1
      return request(() => Object.fromEntries(parents.map((p) => [p.urn, pageOf(p.urn, p.offset, opts?.limit)])))
    },
  } : {}),
  getParent: async (urn: string) => { const p = parentOf(urn); return p ? lookup(p) ?? null : null },
  // Nearest first, as the server answers: what "Show on canvas" and the change navigator open.
  getAncestors: async (urn: string) => {
    const chain: GraphNode[] = []
    for (let p = parentOf(urn); p; p = parentOf(p)) { const n = lookup(p); if (n) chain.push(n) }
    return chain
  },
  getNodes: async (q?: { urns?: string[] }) => (q?.urns ?? []).map(lookup).filter((n): n is GraphNode => !!n),
  getEdges: async () => [],
  getEdgesBetween: async (urns: string[]) => {
    const asked = new Set(urns)
    return urns.filter((u) => asked.has(parentOf(u) ?? ''))
      .map((u) => ({ id: `c:${parentOf(u)}>${u}`, sourceUrn: parentOf(u)!, targetUrn: u, edgeType: 'CONTAINS' }))
  },
  getAggregatedEdges: async () => ({ aggregatedEdges: [], totalSourceEdges: 0 }),
  getAncestorChains: async (urns: string[]) => Object.fromEntries(urns.map((u) => {
    const chain: string[] = []
    for (let p = parentOf(u); p; p = parentOf(p)) chain.push(p)
    return [u, chain]
  })),
  // `trace`: a walk that never lands, so the capsule stays up, narrating.
  // `tracelong`: one that lands at once, with the whole flow.
  traceClosure: fixture === 'tracelong'
    ? async (req?: { grain?: string }) => (req?.grain === 'coarse' ? longWalk(true) : longWalk(false))
    : () => new Promise<never>(() => {}),
  // The view-health check's one read: the source's Domains the view doesn't place.
  getUnplacedTopLevel: async (req: { entityTypes: string[]; placedUrns: string[]; limit?: number }) => {
    const nodes = [...ROOTS, ...UNPLACED].filter((n) => req.entityTypes.includes(n.entityType) && !req.placedUrns.includes(n.urn))
      .sort((a, b) => a.displayName.localeCompare(b.displayName))
    return { nodes: nodes.slice(0, req.limit ?? 50), byType: nodes.length ? { domain: nodes.length } : {}, totalCount: nodes.length, complete: true }
  },
  computeLayerAssignments: async () => ({
    assignments: new Map(Object.entries(ASSIGNMENTS).map(([entityId, a]) => [entityId, { entityId, layerId: a.layerId, isInherited: false }])),
    parentMap: new Map(),
    edges: [],
    unassignedEntityIds: [],
    stats: { totalNodes: ROOTS.length, assignedNodes: ROOTS.length, computeTimeMs: 0 },
  }),
} as unknown as GraphDataProvider

// `typed`: the header box's own search, answered by name. The session asks
// only the live API, so for this fixture the in-memory provider passes for it.
if (params.has('typed')) {
  const searchable = [...ROOTS, ...childrenOf('wh'), ...childrenOf('wh').flatMap((s) => childrenOf(s.urn))]
  const ancestry = (urn: string) => {
    const path = []
    for (let p = parentOf(urn); p; p = parentOf(p)) {
      const n = lookup(p)!
      path.unshift({ urn: n.urn, displayName: n.displayName, entityType: n.entityType })
    }
    return path
  }
  Object.assign(provider, {
    searchAdvanced: async (query: { predicate: unknown }) => {
      const text = (JSON.stringify(query.predicate).match(/"value":"([^"]*)"/)?.[1] ?? '').toLowerCase()
      const hits = searchable
        .filter((n) => text && n.displayName.toLowerCase().includes(text))
        .map((n) => ({ node: n, ancestorPath: ancestry(n.urn), highlights: [] }))
      return {
        hits, aggregates: [], truncated: false, candidateCount: hits.length, totalCount: hits.length,
        deadlineExceeded: false, elapsedMs: 4, cacheHit: false,
      }
    },
  })
  const plain = Function.prototype[Symbol.hasInstance]
  Object.defineProperty(RemoteGraphProvider, Symbol.hasInstance, {
    value: (o: unknown) => o === provider || plain.call(RemoteGraphProvider, o),
  })
}

// `rules`: lineage from the Sources into the Reports, and two rules that style relationships. The
// engine asks the server which of them each matches, and how many; here the provider answers.
const RULES = fixture === 'rules'
const RULE_LINES: LineageEdge[] = RULES ? [
  ['lake', 'd0'], ['lake', 'd1'], ['wh', 'd2'], ['wh', 'd3'], ['wh', 'd0'],
].map(([source, target]) => ({ id: `r:${source}>${target}`, source, target, data: { edgeType: 'TRANSFORMS' } }) as LineageEdge) : []
const DISPLAY_RULES = RULES ? [
  {
    id: 'critical', name: 'Critical feed', color: '#e11d48', enabled: true, target: 'relationships',
    predicate: { kind: 'edges', edgeTypes: ['TRANSFORMS'], sourceWhere: { kind: 'text', value: 'Lake', target: 'name' } },
    style: { dash: 'dashed', width: 3 }, createdAt: '2026-01-01T00:00:00Z',
  },
  {
    id: 'finance', name: 'Finance owned', color: '#059669', enabled: true, target: 'relationships',
    predicate: { kind: 'edges', edgeTypes: ['TRANSFORMS'], targetWhere: { kind: 'text', value: 'Pipeline', target: 'name' } },
    createdAt: '2026-01-02T00:00:00Z',
  },
] : []
const RULE_MATCHES: Record<string, string[]> = { critical: ['r:lake>d0', 'r:lake>d1'], finance: ['r:wh>d2'] }
if (RULES) {
  Object.assign(provider, {
    searchMembership: async (body: { items: Array<{ id: string }>; edges?: Array<{ id: string }> }) => {
      const asked = new Set((body.edges ?? []).map((e) => e.id))
      return {
        matches: {}, errors: {}, notes: [],
        edgeMatches: Object.fromEntries(body.items.map((i) => [i.id, (RULE_MATCHES[i.id] ?? []).filter((e) => asked.has(e))])),
      }
    },
    searchCounts: async (body: { items: Array<{ id: string }> }) => ({
      counts: Object.fromEntries(body.items.map((i) => [i.id, {
        count: RULE_MATCHES[i.id]?.length ?? 0, status: 'complete', sessionId: null, progress: null,
      }])),
      dataVersion: 'harness', elapsedMs: 1,
    }),
  })
  if (!params.has('typed')) {   // `typed` has made the provider pass for the live API already
    const plain = Function.prototype[Symbol.hasInstance]
    Object.defineProperty(RemoteGraphProvider, Symbol.hasInstance, {
      value: (o: unknown) => o === provider || plain.call(RemoteGraphProvider, o),
    })
  }
}

// `draft`: [new, edited, removed] saved beneath each container — schema 7 untouched, the rest
// different sizes; the warehouse holds what its schemas do.
function savedInside(urn: string): [number, number, number] | null {
  const schema = urn.match(/^s(\d+)$/)
  if (schema) {
    const i = Number(schema[1])
    if (i === 7 || i >= CONTAINERS) return null
    return [[4200, 3100, 2600, 1800, 1500, 1300, 900, 0, 700, 450, 260, 120][i % 12]!,
      [1900, 1400, 1250, 900, 820, 640, 480, 0, 330, 170, 90, 30][i % 12]!, i % 3 === 0 ? 60 + i * 4 : 0]
  }
  const table = urn.match(/^t(\d+)_(\d+)$/)
  if (table) {
    const inside = savedInside(`s${table[1]}`)
    const j = Number(table[2])
    return inside && j < 5 ? [Math.round(inside[0] / (j + 2)), Math.round(inside[1] / (j + 3)), j === 0 ? inside[2] : 0] : null
  }
  if (urn === 'wh') {
    const all = Array.from({ length: CONTAINERS }, (_, i) => savedInside(`s${i}`))
    return [0, 1, 2].map((k) => all.reduce((n, c) => n + (c?.[k] ?? 0), 0)) as [number, number, number]
  }
  return urn === 'lake' ? [0, 12, 0] : null
}
const DRAFT_TOTAL = 31_580
function draftAnswer(url: string, init?: RequestInit): unknown {
  if (url.includes('/versioning/resolve')) return { graphId: 'harness-graph', mainBranchId: 'harness-main', mainHeadCommitSeq: 9 }
  if (url.includes('/diff/inside')) {
    const urns: string[] = JSON.parse(String(init?.body ?? '{}')).urns ?? []
    const inside = Object.fromEntries(urns.flatMap((u) => { const c = savedInside(u); return c ? [[u, c]] : [] }))
    return { inside, steppable: true }
  }
  if (url.includes('/diff-vs-main')) return { added: [], removed: [], modified: [], tooLarge: { changed: DRAFT_TOTAL, limit: 20_000 } }
  if (url.includes('/freshness')) {
    return { behind: false, behindBy: 0, mainHeadCommitSeq: 9, baseCommitSeq: 9, status: 'open', headCommitSeq: 42 }
  }
  // The changes beneath a container, for the step-through: its tables, new and edited.
  const under = url.includes('/diff/entries') ? new URL(url, 'http://h').searchParams.get('under') : null
  if (under) {
    const schema = under.match(/^s(\d+)$/)?.[1] ?? '0'
    const c = savedInside(under) ?? [0, 0, 0]
    const total = c[0] + c[1]
    const entries = Array.from({ length: Math.min(100, CHILDREN) }, (_, j) => ({
      entityId: `t${schema}_${j}`, urn: `t${schema}_${j}`, kind: 'node', status: j % 3 === 1 ? 'modified' : 'added',
      type: 'table', structural: false, displayName: `table_${schema}_${String(j).padStart(3, '0')}`,
    }))
    return { entries, total, offset: 0, limit: 100, hasMore: total > entries.length }
  }
  return undefined
}

const realFetch = globalThis.fetch
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
  if (!url.includes('/api/')) return realFetch(input, init)
  // `create`: what deleting an entity takes — everything inside it, and its containment links.
  const impact = CREATE ? /\/graph\/nodes\/([^/]+)\/delete-impact/.exec(url) : null
  if (impact) {
    const root = decodeURIComponent(impact[1])
    const subtree = [root]
    for (let i = 0; i < subtree.length; i++) subtree.push(...childrenOf(subtree[i]).map((c) => c.urn))
    const body = {
      nodes: subtree.map((urn) => ({ entityId: urn, urn })),
      edges: subtree.slice(1).map((urn) => ({ entityId: `c:${parentOf(urn)}>${urn}` })),
      nodeTotal: subtree.length, edgeTotal: subtree.length - 1,
    }
    return new Response(JSON.stringify(body), { status: 200, headers: { 'content-type': 'application/json' } })
  }
  if (DRAFT && url.includes('/versioning/')) {
    const answered = draftAnswer(url, init)
    return answered === undefined
      ? new Response(JSON.stringify({ detail: 'not found' }), { status: 404, headers: { 'content-type': 'application/json' } })
      : new Response(JSON.stringify(answered), { status: 200, headers: { 'content-type': 'application/json' } })
  }
  // …of a graph that resolves, so the draft keeps it; the rest of versioning has nothing yet.
  if (CREATE && SOURCE && url.includes('/versioning/')) {
    return url.includes('/versioning/resolve')
      ? new Response(JSON.stringify({ graphId: 'harness-graph', mainBranchId: 'harness-main', mainHeadCommitSeq: 1 }),
        { status: 200, headers: { 'content-type': 'application/json' } })
      : new Response(JSON.stringify({ detail: 'not found' }), { status: 404, headers: { 'content-type': 'application/json' } })
  }
  const view = {
    id: 'harness-view',
    config: { layout: { type: 'reference', referenceLayout: { layers: LAYERS, assignments: ASSIGNMENTS } }, content: { entityScope: 'curated' } },
  }
  const counts = { total: 0, byWorkspace: {}, byDataSource: SOURCE ? { [SOURCE]: Number(params.get('views')) } : {} }
  const body = url.includes('/api/v1/views/counts')
    ? counts
    : url.includes('/api/v1/views/')
      ? (url.includes('/library') ? { viewId: view.id, displayRules: DISPLAY_RULES, savedQueries: [], canEdit: true } : view)
      : {}
  return new Response(JSON.stringify(body), { status: 200, headers: { 'content-type': 'application/json' } })
}) as typeof globalThis.fetch

// ── The stores ────────────────────────────────────────────────────────────
usePersonaStore.setState({ mode: persona })
usePreferencesStore.setState({ canvasDensity: 'comfortable' } as never)
useFeaturesStore.setState({ values: {
  ...DEFAULT_FEATURES, viewMembershipEnabled: true,
  ...(CREATE ? { editModeEnabled: params.get('editing') !== 'off', versioningEnabled: true } : {}),
  ...(DRAFT ? { editModeEnabled: true, versioningEnabled: true } : {}),
} } as never)
// `create` edits: a draft is open — of a versioned graph, with `views`, so a delete's impact is read.
useBranchStore.setState((CREATE
  ? { workspaceId: 'harness-ws', dataSourceId: SOURCE, viewId: 'harness-view', currentBranchId: 'harness-branch', ...(SOURCE ? { graphId: 'harness-graph' } : {}) }
  : DRAFT
    ? { workspaceId: 'harness-ws', dataSourceId: null, viewId: 'harness-view', currentBranchId: 'harness-branch', graphId: 'harness-graph' }
    : { workspaceId: null, dataSourceId: null, viewId: null, currentBranchId: null }) as never)
useSchemaStore.setState({
  activeViewId: 'harness-view',
  schema: {
    id: 'harness', name: 'harness', version: '1',
    entityTypes: ENTITY_TYPES, relationshipTypes: RELATIONSHIP_TYPES, globalVisuals: {},
    containmentEdgeTypes: ['CONTAINS'], lineageEdgeTypes: ['TRANSFORMS', 'AGGREGATED'],
    rootEntityTypes: CREATE ? ['domain'] : [], defaultViewId: 'harness-view',
    views: [{
      id: 'harness-view', name: 'Harness View', workspaceId: 'harness-ws', ...(SOURCE ? { dataSourceId: SOURCE } : {}),
      content: { visibleEntityTypes: [], visibleRelationshipTypes: [], defaultDepth: 3, maxDepth: 10, rootEntityTypes: [], entityScope: 'curated' },
      layout: { type: 'reference', referenceLayout: { layers: LAYERS, assignments: ASSIGNMENTS } },
      filters: {}, entityOverrides: {}, isDefault: true,
    }],
  },
} as never)
if (SOURCE) {
  useWorkspacesStore.setState({ workspaces: [{ id: 'harness-ws', name: 'Harness', dataSources: [{ id: SOURCE, label: 'Retail data pipeline' }] }] } as never)
}
const store = useCanvasStore.getState()
store.setGraph(ROOTS.map((n) => toCanvasNode(n)), RULE_LINES)
// `rules`: every line drawn at rest, so the rules' looks read without a hover.
if (RULES) usePreferencesStore.setState({ lineageRenderMode: 'raw' } as never)
store.setHydrationPhase('complete')
store.setHydrationStatus('ready')
// The view's load asked for every placement by urn: these did not come back.
if (HEALTH) store.setPlacementsNotFound({ viewId: 'harness-view', urns: ['dom:Legacy', 'app:Forecasts', 'dom:Archive'] })

if (fixture === 'top') {
  // An edge read that failed: its banner, in flow at the very top.
  useCanvasStore.setState({ edgeFetchFailures: 1 })
  // A narrowing, whose chip sat UNDER the column headers.
  const result: MembershipResult = {
    specHash: 'h', members: [{ urn: 'wh', why: ['seed'] }, { urn: 'd0', why: ['downstream'] }] as never, wholeSubtree: ['wh'], chains: {},
    counts: { seeds: 1, inside: null, upstream: 40, downstream: 0, partnerInside: 0, total: 412 },
    missingSeeds: 0, truncated: [], dataVersion: '', elapsedMs: 0,
  }
  useNarrowStore.setState({
    viewId: 'harness-view',
    applied: { spec: specFor({ urns: ['wh'] }, { children: 'all', upstream: 'all' }), seedsLabel: 'Warehouse', result, visibility: visibilityOf(result) },
  })
  // A search left on the canvas with its panel closed (`searchMode` picks how it filters).
  useSearchStore.setState({
    viewId: 'harness-view', matchUrnSet: new Set(['wh', 'd0']), orderedMatchUrns: ['wh', 'd0'],
    canvasFilterMode: (params.get('searchMode') ?? 'highlight') as CanvasFilterMode,
  } as never)
}

// The pill CanvasRouter hands a canvas that has data on it but a load that ended short.
const pill = fixture === 'top' || fixture === 'trace'
  ? <CanvasProviderStatePill state="slow" partial missingEntities={38} retrying onRetry={() => {}} />
  : null

createRoot(document.getElementById('root')!).render(
  <MemoryRouter>
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ProviderOverride value={{
        provider, isLoading: false, error: null, scopeKind: 'ready',
        workspaceId: 'harness-ws', dataSourceId: null, providerReady: true, providerVersion: 1,
      } as never}>
        <div style={{ height: '100vh', width: '100vw' }} className="bg-canvas">
          <CanvasProviderPillSlot value={pill}>
            <ContextViewCanvas />
          </CanvasProviderPillSlot>
        </div>
        <NotificationStack />
      </ProviderOverride>
    </QueryClientProvider>
  </MemoryRouter>,
)

if (RULES && params.get('select')) {
  setTimeout(() => useCanvasStore.getState().selectNode(params.get('select')!), 600)
}

if (fixture === 'trace' || fixture === 'tracelong') {
  // Select an entity and press the header's Trace, as a reader does.
  setTimeout(() => {
    useCanvasStore.getState().selectNode(fixture === 'trace' ? 'd0' : 'lake')
    setTimeout(() => {
      const button = [...document.querySelectorAll('button')].find((b) => /trace lineage/i.test(b.getAttribute('aria-label') ?? b.textContent ?? ''))
      button?.click()
    }, 300)
  }, 600)
}
