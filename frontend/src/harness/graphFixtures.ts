/**
 * A synthetic enterprise for the Graph canvas harness, generated from the URN on demand — nothing
 * is materialised, so it can hold millions of entities:
 *
 *   domain → system → application → container → container → table → column
 *
 * An id spells its path (`d:3/s:2/a:1/c:0/n:2/t:17/col:4`); every child list, count and name is a
 * pure function of it. A few containers are huge (to exercise paging), and the counts are exact,
 * so the canvas can say "12 of 340".
 *
 * Lineage is defined between applications and carried column to column (see `appLinks`), so the
 * roll-up between any two entities is counted, never enumerated.
 */
import type { GraphDataProvider, GraphEdge, GraphNode, TraceClosureRequest } from '../providers/GraphDataProvider'
import { serverOrder } from '../components/canvas/graph/model/serverOrder'
import { estateClosure } from './graphTrace'

export interface EstateShape {
  domains: number
  systems: number
  applications: number
  containers: number
  nested: number
  tables: number
  columns: number
  /** One nested container in this many is huge: this many tables. */
  hugeEvery: number
  hugeTables: number
  /** 1: each system after a domain's first also holds the first application of the system before
   *  it, which then has two parents. */
  shared: number
}

export const DEFAULT_SHAPE: EstateShape = {
  domains: 12, systems: 8, applications: 6, containers: 5, nested: 4, tables: 40, columns: 25,
  hugeEvery: 13, hugeTables: 1200, shared: 0,
}

const DOMAINS = ['Finance', 'Sales', 'Marketing', 'Risk', 'Operations', 'People', 'Product', 'Supply Chain', 'Customer', 'Data Platform', 'Security', 'Legal', 'Treasury', 'Procurement', 'Analytics', 'Compliance']
const SYSTEMS = ['Payments Hub', 'General Ledger', 'CRM', 'Billing', 'Order Management', 'Pricing Engine', 'Campaigns', 'Identity', 'Data Lake', 'Reporting', 'Forecasting', 'Inventory', 'Claims', 'Onboarding', 'Settlements', 'Collections']
const APPS = ['api', 'ingest', 'transform', 'scoring', 'reconcile', 'export', 'portal', 'events', 'batch', 'stream', 'audit', 'notify']
const ENGINES = ['postgres', 'snowflake', 'bigquery', 'oracle', 'kafka', 's3']
const ZONES = ['raw', 'staging', 'curated', 'mart', 'archive', 'sandbox']
const TABLES = ['orders', 'customers', 'payments', 'invoices', 'accounts', 'transactions', 'products', 'shipments', 'returns', 'balances', 'positions', 'events', 'sessions', 'contracts', 'ledger_entries', 'fx_rates', 'refunds', 'subscriptions', 'leads', 'opportunities']
const COLUMNS = ['id', 'created_at', 'updated_at', 'amount', 'currency', 'status', 'customer_id', 'account_id', 'region', 'channel', 'quantity', 'unit_price', 'tax', 'discount', 'source_system', 'batch_id', 'is_active', 'valid_from', 'valid_to', 'owner', 'description', 'category', 'score', 'risk_band', 'country']

export type Level = 'domain' | 'system' | 'application' | 'container' | 'nested' | 'table' | 'column'
const LEVELS: Level[] = ['domain', 'system', 'application', 'container', 'nested', 'table', 'column']
const PREFIX: Record<Level, string> = { domain: 'd', system: 's', application: 'a', container: 'c', nested: 'n', table: 't', column: 'col' }
/** The entity type each level is (both container levels are containers). */
export const TYPE_OF: Record<Level, string> = {
  domain: 'domain', system: 'system', application: 'application', container: 'container', nested: 'container', table: 'table', column: 'column',
}

export function hash(s: string): number {
  let h = 2166136261
  for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 16777619) }
  return h >>> 0
}

const parse = (urn: string) => urn.split('/').map((seg) => Number(seg.split(':')[1]))

export function levelOf(urn: string): Level {
  return LEVELS[urn.split('/').length - 1]
}

export function parentOf(urn: string): string | null {
  const i = urn.lastIndexOf('/')
  return i < 0 ? null : urn.slice(0, i)
}

export function childCountOf(urn: string, shape: EstateShape): number {
  switch (levelOf(urn)) {
    case 'domain': return shape.systems
    case 'system': return shape.applications + (heldToo(urn, shape) ? 1 : 0)
    case 'application': return shape.containers
    case 'container': return shape.nested
    case 'nested': return hash(urn) % shape.hugeEvery === 0 ? shape.hugeTables : shape.tables
    case 'table': return shape.columns
    default: return 0
  }
}

export function nameOf(urn: string): string {
  const path = parse(urn)
  const i = path[path.length - 1]
  const h = hash(urn)
  switch (levelOf(urn)) {
    case 'domain': return DOMAINS[i % DOMAINS.length] + (i >= DOMAINS.length ? ` ${Math.floor(i / DOMAINS.length) + 1}` : '')
    case 'system': return SYSTEMS[(i + path[0] * 3) % SYSTEMS.length] + (i >= SYSTEMS.length ? ` ${i}` : '')
    case 'application': return `${SYSTEMS[(path[1] + path[0] * 3) % SYSTEMS.length].toLowerCase().replace(/\s+/g, '-')}-${APPS[(i + h) % APPS.length]}`
    case 'container': return `${ENGINES[(h >>> 3) % ENGINES.length]}-${['prod', 'analytics', 'shared', 'dr', 'dev'][i % 5]}`
    case 'nested': return `${ZONES[(i + (h >>> 5)) % ZONES.length]}_${i}`
    case 'table': return `${TABLES[(i + (h >>> 7)) % TABLES.length]}${i >= TABLES.length ? `_${Math.floor(i / TABLES.length)}` : ''}`
    default: return COLUMNS[i % COLUMNS.length] + (i >= COLUMNS.length ? `_${Math.floor(i / COLUMNS.length)}` : '')
  }
}

// ── Facts ───────────────────────────────────────────────────────────────
//
// What the real seeds put on entities (`searchFixtures.ts` is the model), so the board's cards show
// real-shaped facts: where an entity lives (`sourceSystem`: a container's engine, and everything in
// it), tags on about one table in three, an owner on applications and most tables (a person, or a
// team as a name), and a column's data type and whether it holds personal data.

/** The people owners name, as the directory answers for them (`/api/v1/directory/people`). */
export const ESTATE_PEOPLE = [
  { id: 'usr_ada', displayName: 'Ada Lovelace', email: 'ada@example.com', deleted: false, hasImage: false },
  { id: 'usr_grace', displayName: 'Grace Hopper', email: 'grace@example.com', deleted: false, hasImage: false },
  { id: 'usr_alan', displayName: 'Alan Turing', email: 'alan@example.com', deleted: false, hasImage: false },
]
const OWNERS = ['usr_ada', 'data-platform', 'usr_grace', 'finance-data', 'usr_alan', 'analytics-eng']
const TAG_SETS = [['pii'], ['certified'], ['gold', 'certified'], ['pii', 'gold', 'finance']]
const SOURCES: Record<string, string> = {
  postgres: 'PostgreSQL', snowflake: 'Snowflake', bigquery: 'BigQuery', oracle: 'Oracle', kafka: 'Kafka', s3: 'Amazon S3',
}
const COLUMN_TYPES: Record<string, string> = {
  id: 'bigint', created_at: 'timestamp', updated_at: 'timestamp_ntz', amount: 'decimal(15,2)', currency: 'char(3)',
  status: 'varchar(32)', customer_id: 'bigint', account_id: 'bigint', region: 'varchar(64)', channel: 'varchar(32)',
  quantity: 'int', unit_price: 'decimal(12,4)', tax: 'decimal(12,2)', discount: 'decimal(5,2)', source_system: 'string',
  batch_id: 'uuid', is_active: 'boolean', valid_from: 'date', valid_to: 'date', owner: 'varchar(128)',
  description: 'text', category: 'array<string>', score: 'double', risk_band: 'varchar(8)', country: 'char(2)',
}
const PERSONAL = new Set(['customer_id', 'owner'])

/** The engine a container runs on — and everything inside it. */
function sourceOf(urn: string): string | undefined {
  const parts = urn.split('/')
  if (parts.length < 4) return undefined
  const container = parts.slice(0, 4).join('/')
  return SOURCES[ENGINES[(hash(container) >>> 3) % ENGINES.length]]
}

function factsOf(urn: string, level: Level): Record<string, unknown> {
  const h = hash(urn)
  switch (level) {
    case 'application':
      return { properties: { level, owner: OWNERS[(h >>> 6) % OWNERS.length] } }
    case 'container':
    case 'nested':
      return { sourceSystem: sourceOf(urn), properties: { level } }
    case 'table':
      return {
        sourceSystem: sourceOf(urn),
        ...(h % 3 === 0 ? { tags: TAG_SETS[(h >>> 4) % TAG_SETS.length] } : {}),
        properties: { level, ...(h % 3 !== 1 ? { owner: OWNERS[(h >>> 6) % OWNERS.length] } : {}) },
      }
    case 'column': {
      const base = COLUMNS[parse(urn).at(-1)! % COLUMNS.length]
      return { properties: { level, dataType: COLUMN_TYPES[base] ?? 'string', nullable: base !== 'id', isPii: PERSONAL.has(base) } }
    }
    default:
      return { properties: { level } }
  }
}

export function nodeOf(urn: string, shape: EstateShape): GraphNode {
  const level = levelOf(urn)
  return {
    urn,
    displayName: nameOf(urn),
    entityType: TYPE_OF[level],
    childCount: childCountOf(urn, shape),
    ...factsOf(urn, level),
  } as unknown as GraphNode
}

/** What a system holds besides its own (`shared`): the first application of the system before it
 *  in its domain. */
function heldToo(urn: string, shape: EstateShape): string | null {
  if (!shape.shared || levelOf(urn) !== 'system') return null
  const [d, s] = parse(urn)
  return s > 0 ? `d:${d}/s:${s - 1}/a:0` : null
}

/** Every container holding an entity, its own first (`shared`: a first application is also held by
 *  the next system in its domain). */
function parentsOf(urn: string, shape: EstateShape): string[] {
  const p = parentOf(urn)
  if (!p) return []
  if (!shape.shared || levelOf(urn) !== 'application' || !urn.endsWith('/a:0')) return [p]
  const [d, s] = parse(urn)
  return s + 1 < shape.systems ? [p, `d:${d}/s:${s + 1}`] : [p]
}

const childLists = new WeakMap<EstateShape, Map<string, string[]>>()
/** A container's children, in the server's order (by name, then id) — sorted once per container. */
export function childrenOf(urn: string, shape: EstateShape): string[] {
  let lists = childLists.get(shape)
  if (!lists) childLists.set(shape, (lists = new Map()))
  const known = lists.get(urn)
  if (known) return known
  const held = heldToo(urn, shape)
  const n = childCountOf(urn, shape) - (held ? 1 : 0)
  const prefix = PREFIX[LEVELS[urn.split('/').length]]
  const ids = Array.from({ length: n }, (_, i) => `${urn}/${prefix}:${i}`)
  if (held) ids.push(held)
  const sorted = ids.sort((a, b) => serverOrder(nameOf(a), a, nameOf(b), b))
  lists.set(urn, sorted)
  return sorted
}

export function topLevel(shape: EstateShape): string[] {
  return Array.from({ length: shape.domains }, (_, i) => `d:${i}`)
    .sort((a, b) => serverOrder(nameOf(a), a, nameOf(b), b))
}

// ── Lineage ─────────────────────────────────────────────────────────────
//
// Domains sit in four tiers (sources → consumers: domain index mod 4). Each application feeds an
// application in a domain of the next tier; some systems hand on to the next system in their
// domain, and some applications to the next application in their system. A link carries FLOW_TABLES × FLOW_COLUMNS
// column flows: the first tables of its first container's first zone, column for column, into the
// same tables and columns of the application it feeds.

export const FLOW_TYPE = 'FLOWS_TO'
const FLOW_TABLES = 5
const FLOW_COLUMNS = 5
const TIERS = 4

const appUrn = (d: number, s: number, a: number) => `d:${d}/s:${s}/a:${a}`

/** Lineage runs between the first systems of each domain and their first applications (all of
 *  them in the default estate) — so an estate of hundreds of systems of hundreds of applications
 *  each costs no more to answer a roll-up for than the default one. */
const LINKED = { systems: 8, applications: 6 }
const linked = (shape: EstateShape) => ({
  systems: Math.min(shape.systems, LINKED.systems),
  applications: Math.min(shape.applications, LINKED.applications),
})

/** The applications an application feeds. */
export function appLinks(app: string, shape: EstateShape): string[] {
  const [d, s, a] = parse(app)
  const span = linked(shape)
  if (s >= span.systems || a >= span.applications) return []
  const h = hash(app)
  const out = new Set<string>()
  const tier = d % TIERS
  if (tier < TIERS - 1) {
    const peers = Math.ceil((shape.domains - tier - 1) / TIERS)
    const td = tier + 1 + TIERS * ((h >>> 4) % Math.max(1, peers))
    if (td < shape.domains) out.add(appUrn(td, (h >>> 8) % span.systems, (h >>> 12) % span.applications))
  }
  // One system in three hands on to the next through its first application; one application in
  // three to the next in its system.
  if (a === 0 && hash(`d:${d}/s:${s}`) % 3 === 0 && s + 1 < span.systems) out.add(appUrn(d, s + 1, (h >>> 16) % span.applications))
  if ((h >>> 5) % 3 === 0 && a + 1 < span.applications) out.add(appUrn(d, s, a + 1))
  return [...out]
}

const reverseLinks = new WeakMap<EstateShape, Map<string, string[]>>()
/** The applications that feed an application. */
function appSources(app: string, shape: EstateShape): string[] {
  let index = reverseLinks.get(shape)
  if (!index) {
    index = new Map()
    const span = linked(shape)
    for (let d = 0; d < shape.domains; d++) {
      for (let s = 0; s < span.systems; s++) {
        for (let a = 0; a < span.applications; a++) {
          const src = appUrn(d, s, a)
          for (const t of appLinks(src, shape)) index.set(t, [...(index.get(t) ?? []), src])
        }
      }
    }
    reverseLinks.set(shape, index)
  }
  return index.get(app) ?? []
}

/** The applications an entity's flows start or end in: those under it, or the one above it. */
function appsOf(urn: string, shape: EstateShape): string[] {
  const path = urn.split('/')
  if (path.length >= 3) return [path.slice(0, 3).join('/')]
  // Only the applications that carry lineage (`LINKED`).
  const span = linked(shape)
  const out: string[] = []
  const systems = path.length === 2 ? [Number(path[1].split(':')[1])].filter((s) => s < span.systems) : Array.from({ length: span.systems }, (_, i) => i)
  const d = parse(urn)[0]
  for (const s of systems) for (let a = 0; a < span.applications; a++) out.push(appUrn(d, s, a))
  return out
}

/** Which of an application's flows an entity holds: all of them, those of one table (and one
 *  column), or none. */
function flowSpan(urn: string, app: string): { t?: number; m?: number } | null {
  if (urn === app || app.startsWith(`${urn}/`)) return {}
  if (!urn.startsWith(`${app}/`)) return null
  const [c, n, t, m] = parse(urn.slice(app.length + 1))
  if (c !== 0 || (n !== undefined && n !== 0)) return null
  if (t === undefined) return {}
  if (t >= FLOW_TABLES) return null
  if (m === undefined) return { t }
  return m < FLOW_COLUMNS ? { t, m } : null
}

/** How many column flows of one link run from what `source` spans to what `target` spans. */
function shared(a: { t?: number; m?: number }, b: { t?: number; m?: number }): number {
  if (a.t !== undefined && b.t !== undefined && a.t !== b.t) return 0
  if (a.m !== undefined && b.m !== undefined && a.m !== b.m) return 0
  return (a.t ?? b.t) !== undefined ? ((a.m ?? b.m) !== undefined ? 1 : FLOW_COLUMNS) : ((a.m ?? b.m) !== undefined ? FLOW_TABLES : FLOW_TABLES * FLOW_COLUMNS)
}

/** The roll-ups between every source and every target with flows between them. */
export function rollups(sources: readonly string[], targets: readonly string[], shape: EstateShape): Array<{ s: string; t: string; n: number }> {
  // Targets by the application they sit under, and those at or above an application.
  const under = new Map<string, string[]>()
  const above = new Set<string>()
  for (const t of targets) {
    if (t.split('/').length > 3) {
      const app = t.split('/').slice(0, 3).join('/')
      under.set(app, [...(under.get(app) ?? []), t])
    } else above.add(t)
  }
  const out = new Map<string, { s: string; t: string; n: number }>()
  for (const s of sources) {
    for (const app of appsOf(s, shape)) {
      const from = flowSpan(s, app)
      if (!from) continue
      for (const to of appLinks(app, shape)) {
        const path = to.split('/')
        const candidates = [...(under.get(to) ?? []), ...[1, 2, 3].map((k) => path.slice(0, k).join('/')).filter((p) => above.has(p))]
        for (const t of candidates) {
          if (t === s) continue
          const span = flowSpan(t, to)
          const n = span ? shared(from, span) : 0
          if (n === 0) continue
          const key = `${s}>${t}`
          const known = out.get(key)
          out.set(key, { s, t, n: (known?.n ?? 0) + n })
        }
      }
    }
  }
  return [...out.values()]
}

/** The columns at or under an entity that lineage runs through: in each application it spans that
 *  feeds or is fed, the flow-bearing columns of the tables it spans (`flowSpan`). */
function flowLeaves(urn: string, shape: EstateShape): string[] {
  const out: string[] = []
  const all = (n: number) => Array.from({ length: n }, (_, i) => i)
  for (const app of appsOf(urn, shape)) {
    const span = flowSpan(urn, app)
    if (!span || (appLinks(app, shape).length === 0 && appSources(app, shape).length === 0)) continue
    for (const t of span.t !== undefined ? [span.t] : all(FLOW_TABLES)) {
      for (const m of span.m !== undefined ? [span.m] : all(FLOW_COLUMNS)) out.push(`${app}/c:0/n:0/t:${t}/col:${m}`)
    }
  }
  return out
}

/** The column flows into and out of a table's columns, as a page of them carries them. */
function columnFlows(columns: readonly string[], shape: EstateShape): GraphEdge[] {
  const edges: GraphEdge[] = []
  const edge = (s: string, t: string) =>
    ({ id: `flow:${s}>${t}`, sourceUrn: s, targetUrn: t, edgeType: FLOW_TYPE, confidence: 1 }) as unknown as GraphEdge
  for (const col of columns) {
    const path = col.split('/')
    if (path.length !== 7) continue
    const app = path.slice(0, 3).join('/')
    const rest = path.slice(3).join('/')
    if (!flowSpan(col, app)) continue
    for (const to of appLinks(app, shape)) edges.push(edge(col, `${to}/${rest}`))
    for (const from of appSources(app, shape)) edges.push(edge(`${from}/${rest}`, col))
  }
  return edges
}

const containmentEdge = (parent: string, child: string): GraphEdge =>
  ({ id: `contains:${parent}>${child}`, sourceUrn: parent, targetUrn: child, edgeType: 'CONTAINS' }) as unknown as GraphEdge

export interface HarnessReport {
  /** Every provider call, oldest first (when the harness keeps a trace): the backend benchmark
   *  replays it. */
  trace?: Array<{ method: string; at: number; args: unknown }>
  childPages: number
  topLevelPages: number
  /** Roll-up requests (`getAggregatedEdges`). */
  rollupAsks: number
  /** Edge reads (`getEdges`, `getEdgesBetween`): links. */
  edgeAsks: number
  inFlight: number
  maxInFlight: number
  /** When kept: when each answer was worked out, `[start, end]` in `performance.now()` — so a
   *  long task can be told for the estate's (a server's) or the board's. */
  work?: Array<[number, number]>
}

/** The in-memory provider the canvas reads the estate through. */
// ── Links: the estate's other relationship types ────────────────────────
//
// Beside lineage, three kinds of relationship, each between neighbours so either end can list
// them: a domain SHARES_WITH the next domain (one in three), an application USES the next
// application in its system (one in three), a table REFERENCES the next table in its container
// (one in two). Pages carry those among their children; the edge reads answer them by type.

export const LINK_TYPES = [
  { id: 'SHARES_WITH', name: 'Shares with', color: '#f59e0b', bidirectional: true },
  { id: 'USES', name: 'Uses', color: '#ec4899', bidirectional: false },
  { id: 'REFERENCES', name: 'References', color: '#0ea5e9', bidirectional: false },
] as const

function siblingAt(urn: string, delta: number): string | null {
  const parts = urn.split('/')
  const [prefix, n] = parts[parts.length - 1].split(':')
  const i = Number(n) + delta
  return i < 0 ? null : [...parts.slice(0, -1), `${prefix}:${i}`].join('/')
}

/** The link `urn` starts, if any: to its next sibling, by its level's type and odds. */
function linkFrom(urn: string, shape: EstateShape): GraphEdge | null {
  const level = levelOf(urn)
  const type = level === 'domain' ? 'SHARES_WITH' : level === 'application' ? 'USES' : level === 'table' ? 'REFERENCES' : null
  if (!type || hash(`${urn}#${type}`) % (type === 'REFERENCES' ? 2 : 3) !== 0) return null
  const next = siblingAt(urn, 1)
  const parent = parentOf(urn)
  const count = parent ? childCountOf(parent, shape) : shape.domains
  if (!next || Number(next.split(':').pop()) >= count) return null
  return { id: `link:${type}:${urn}>${next}`, sourceUrn: urn, targetUrn: next, edgeType: type, confidence: 1 } as unknown as GraphEdge
}

/** Every link touching `urn`: the one it starts, and the one its previous sibling starts to it. */
export function linksOf(urn: string, shape: EstateShape): GraphEdge[] {
  const out: GraphEdge[] = []
  const own = linkFrom(urn, shape)
  if (own) out.push(own)
  const prev = siblingAt(urn, -1)
  const into = prev ? linkFrom(prev, shape) : null
  if (into) out.push(into)
  return out
}

const typed = (edges: GraphEdge[], types?: readonly string[]) =>
  !types || types.length === 0 ? edges : edges.filter((e) => types.includes((e as unknown as { edgeType: string }).edgeType))

/** An entity type of a synthetic estate (the harness declares them as the view's ontology). */
export interface EstateType { id: string; name: string; plural: string; icon: string; color: string; holds: readonly string[] }

/** A synthetic estate the provider reads: everything a function of an entity's URN. */
export interface EstateModel {
  types: readonly EstateType[]
  containment: string
  /** The top of the estate, in the server's order. */
  topLevel(): string[]
  /** What an entity holds, in the server's order. */
  childrenOf(urn: string): string[]
  parentOf(urn: string): string | null
  /** Every container holding an entity, the primary first (absent: `parentOf` alone). */
  parentsOf?(urn: string): string[]
  nameOf(urn: string): string
  nodeOf(urn: string): GraphNode
  /** The lineage and links a page of these children carries (of these edge types, when given). */
  pageEdges(kids: readonly string[], edgeTypes?: readonly string[]): GraphEdge[]
  /** What tracing an entity walks from: the entities at or under it its lineage runs through
   *  (absent: the estate is not traced — the walk says so). */
  flowLeaves?(urn: string): string[]
  /** The links (relationships other than lineage) touching an entity. */
  linksOf(urn: string): GraphEdge[]
  /** The lineage between every source and every target, rolled up. */
  rollups(sources: readonly string[], targets: readonly string[]): Array<{ s: string; t: string; n: number }>
  /** About how many entities the estate holds (generated, never held). */
  total(): number
  /** How many of each entity type it holds (the server's statistics). */
  typeCounts?(): Record<string, number>
  /** Forget what it has worked out (child lists and the like), so the heap holds only the board. */
  dropCaches?(): void
}

/** The default estate as a model (domain → system → application → container → container → table
 *  → column). */
export function defaultEstate(shape: EstateShape): EstateModel {
  return {
    types: ESTATE_TYPES,
    containment: 'CONTAINS',
    topLevel: () => topLevel(shape),
    childrenOf: (urn) => childrenOf(urn, shape),
    parentOf,
    ...(shape.shared ? { parentsOf: (urn: string) => parentsOf(urn, shape) } : {}),
    nameOf,
    nodeOf: (urn) => nodeOf(urn, shape),
    dropCaches: () => { childLists.delete(shape); reverseLinks.delete(shape) },
    pageEdges: (kids, edgeTypes) => {
      const links = typed(kids.flatMap((k) => linksOf(k, shape)), edgeTypes as string[] | undefined)
        .filter((e, i, arr) => arr.findIndex((o) => o.id === e.id) === i)
      return [...columnFlows(kids, shape), ...links]
    },
    linksOf: (urn) => linksOf(urn, shape),
    flowLeaves: (urn) => flowLeaves(urn, shape),
    rollups: (sources, targets) => rollups(sources, targets, shape),
    total: () => {
      const s = shape
      const perNested = s.tables * (1 + s.columns)
      return s.domains * (1 + s.systems * (1 + s.applications * (1 + s.containers * (1 + s.nested * (1 + perNested)))))
    },
    typeCounts: () => {
      const s = shape
      const containers = s.domains * s.systems * s.applications * s.containers
      // Tables: each nested container's own count (a few are huge).
      let tables = 0
      for (let d = 0; d < s.domains; d++) for (let y = 0; y < s.systems; y++) for (let a = 0; a < s.applications; a++) {
        for (let c = 0; c < s.containers; c++) for (let n = 0; n < s.nested; n++) tables += childCountOf(`d:${d}/s:${y}/a:${a}/c:${c}/n:${n}`, s)
      }
      return {
        domain: s.domains, system: s.domains * s.systems, application: s.domains * s.systems * s.applications,
        container: containers + containers * s.nested, table: tables, column: tables * s.columns,
      }
    },
  }
}

export function estateProvider(shape: EstateShape, latencyMs: number, report: HarnessReport): GraphDataProvider {
  return modelProvider(defaultEstate(shape), latencyMs, report)
}

/** The most entities a walk for one page of a type visits (a generated estate is never held). */
const TYPE_WALK_BUDGET = 300_000

/** A page of one type's entities (optionally those whose names hold `search`), depth first from
 *  the top of the estate — the server's `/nodes/page`, by walking (its first entities are a few
 *  levels away, never past a whole level of containers): bounded, and giving the page its turn
 *  every 30 ms. The first page says how many the type holds. */
async function entitiesOfType(model: EstateModel, types: readonly string[], search: string | undefined, offset: number, limit: number) {
  const wanted = new Set(types)
  // Only into what can hold one, however deep (a table's columns are never walked for tables).
  const reach = new Set<string>()
  for (let grew = true; grew;) {
    grew = false
    for (const t of model.types) {
      if (!reach.has(t.id) && t.holds.some((h) => wanted.has(h) || reach.has(h))) { reach.add(t.id); grew = true }
    }
  }
  const needle = search?.trim().toLowerCase() ?? ''
  const found: GraphNode[] = []
  const stack = [...model.topLevel()].reverse()
  let seen = 0
  let skipped = 0
  let more = false
  let visited = 0
  let slice = performance.now()
  while (stack.length > 0 && visited++ < TYPE_WALK_BUDGET) {
    if (performance.now() - slice > 30) {
      await new Promise((r) => setTimeout(r, 0))
      slice = performance.now()
    }
    const urn = stack.pop()!
    const node = model.nodeOf(urn)
    if (wanted.has(node.entityType) && (!needle || (node.displayName ?? '').toLowerCase().includes(needle))) {
      seen++
      if (skipped < offset) skipped++
      else if (found.length < limit) found.push(node)
      else { more = true; break }
    }
    if (!reach.has(node.entityType)) continue
    const kids = model.childrenOf(urn)
    for (let k = kids.length - 1; k >= 0; k--) stack.push(kids[k])
  }
  const counts = model.typeCounts?.()
  return {
    nodes: found,
    hasMore: more,
    nextOffset: offset + found.length,
    totalCount: offset === 0 && !needle && counts ? types.reduce((n, t) => n + (counts[t] ?? 0), 0) : offset === 0 && !more ? seen : null,
  }
}

/** Most provider calls a trace keeps (the newest win). */
const TRACE_MAX = 50_000
const WORK_MAX = 20_000

/** The in-memory provider the canvas reads an estate through — with each call's latency, and a
 *  trace of every call (`report.trace`) the backend benchmark can replay. */
export function modelProvider(model: EstateModel, latencyMs: number, report: HarnessReport): GraphDataProvider {
  const wait = () => (latencyMs > 0 ? new Promise((r) => setTimeout(r, latencyMs)) : Promise.resolve())
  const track = async <T,>(method: string, args: unknown, work: () => T): Promise<T> => {
    report.inFlight += 1
    report.maxInFlight = Math.max(report.maxInFlight, report.inFlight)
    if (report.trace) {
      report.trace.push({ method, at: Math.round(performance.now()), args })
      if (report.trace.length > TRACE_MAX) report.trace.splice(0, report.trace.length - TRACE_MAX)
    }
    try {
      await wait()
      const started = performance.now()
      const out = work()
      if (report.work) {
        report.work.push([started, performance.now()])
        if (report.work.length > WORK_MAX) report.work.splice(0, report.work.length - WORK_MAX)
      }
      // A server works its answer out off the page's thread; across the round trip the answer
      // reaches the board in a task of its own, so the estate's work never counts as the board's.
      if (latencyMs > 0) await new Promise((r) => setTimeout(r, 0))
      return out
    } finally { report.inFlight -= 1 }
  }
  const page = (urn: string, opts?: { offset?: number; limit?: number; lineageEdgeTypes?: string[]; searchQuery?: string }) => {
    // A search narrows the children before they are paged, as the server's does: names holding
    // the words, case-insensitive.
    const q = opts?.searchQuery?.trim().toLowerCase()
    const all = q ? model.childrenOf(urn).filter((k) => model.nameOf(k).toLowerCase().includes(q)) : model.childrenOf(urn)
    const offset = opts?.offset ?? 0
    const kids = all.slice(offset, offset + (opts?.limit ?? 100))
    const next = offset + kids.length
    return {
      children: kids.map((k) => model.nodeOf(k)),
      containmentEdges: kids.map((k) => containmentEdge(urn, k)),
      lineageEdges: model.pageEdges(kids, opts?.lineageEdgeTypes),
      totalChildren: all.length,
      hasMore: next < all.length,
      nextOffset: next < all.length ? next : null,
      nextCursor: null,
    }
  }
  const ancestors = (urn: string) => {
    const out: GraphNode[] = []
    const seen = new Set<string>([urn])
    for (let p = model.parentOf(urn); p && !seen.has(p); p = model.parentOf(p)) {
      seen.add(p)
      out.push(model.nodeOf(p))
    }
    return out
  }
  return {
    scopeKey: 'graph-harness',
    getTopLevelNodes: (q: { cursor?: string | null; limit?: number }) => track('getTopLevelNodes', { cursor: q.cursor ?? null, limit: q.limit }, () => {
      report.topLevelPages += 1
      const all = model.topLevel()
      const start = q.cursor ? all.findIndex((id) => model.nameOf(id) === q.cursor) + 1 : 0
      const ids = all.slice(start, start + (q.limit ?? 200))
      const hasMore = start + ids.length < all.length
      return {
        nodes: ids.map((id) => model.nodeOf(id)),
        totalCount: all.length,
        hasMore,
        nextCursor: hasMore ? model.nameOf(ids[ids.length - 1]) : null,
        rootTypeCount: ids.length,
        orphanCount: 0,
      }
    }),
    // As the server counts each type live: the estate's own counts, where it keeps them.
    getTypeCounts: () => track('getTypeCounts', {}, () => ({ counts: model.typeCounts?.() ?? null, approximate: false })),
    getSchemaStats: () => track('getSchemaStats', {}, () => {
      const counts = model.typeCounts?.() ?? {}
      return {
        totalNodes: model.total(), totalEdges: 0, edgeTypeStats: [], tagStats: [],
        entityTypeStats: model.types.map((t) => ({ id: t.id, name: t.name, count: counts[t.id] ?? 0, icon: t.icon, color: t.color, sampleNames: [] })),
      }
    }),
    getNodesPage: (q?: { entityTypes?: string[]; searchQuery?: string; offset?: number; limit?: number }) => (q?.entityTypes?.length
      // A type's entities, as /nodes/page pages them (a bounded walk, giving the page its turn).
      ? track('getNodesPage', { types: q.entityTypes, offset: q.offset ?? 0 }, () => entitiesOfType(model, q.entityTypes!, q.searchQuery, q.offset ?? 0, q.limit ?? 50))
      : track('getNodesPage', {}, () => {
      const all = model.topLevel()
      return { nodes: all.map((id) => model.nodeOf(id)), hasMore: false, nextOffset: all.length }
    })),
    getChildren: (urn: string) => track('getChildren', { urn }, () => model.childrenOf(urn).map((k) => model.nodeOf(k))),
    getChildrenWithEdges: (urn: string, opts?: { offset?: number; limit?: number; lineageEdgeTypes?: string[]; searchQuery?: string }) => track('getChildrenWithEdges', { urn, offset: opts?.offset ?? 0, limit: opts?.limit, ...(opts?.searchQuery ? { searchQuery: opts.searchQuery } : {}) }, () => {
      report.childPages += 1
      return page(urn, opts)
    }),
    getChildrenBatch: (parents: Array<{ urn: string; offset?: number }>, opts?: { limit?: number; lineageEdgeTypes?: string[] }) => track('getChildrenBatch', { parents, limit: opts?.limit }, () => {
      report.childPages += parents.length
      return Object.fromEntries(parents.map((p) => [p.urn, page(p.urn, { offset: p.offset, limit: opts?.limit, lineageEdgeTypes: opts?.lineageEdgeTypes })]))
    }),
    getNodes: (q?: { urns?: string[] }) => track('getNodes', { urns: q?.urns?.length ?? 0 }, () => (q?.urns ?? []).map((u) => model.nodeOf(u))),
    getParent: (urn: string) => track('getParent', { urn }, () => { const p = model.parentOf(urn); return p ? model.nodeOf(p) : null }),
    getAncestors: (urn: string) => track('getAncestors', { urn }, () => ancestors(urn)),
    getAncestorChains: (urns: string[]) => track('getAncestorChains', { urns: urns.length }, () => ({
      chains: Object.fromEntries(urns.map((u) => [u, ancestors(u).map((a) => a.urn)])),
    })),
    // Links only: lineage arrives with pages and roll-ups.
    getEdges: (q?: { sourceUrns?: string[]; targetUrns?: string[]; anyUrns?: string[]; edgeTypes?: string[]; limit?: number }) => track('getEdges', { urns: (q?.sourceUrns?.length ?? 0) + (q?.targetUrns?.length ?? 0) + (q?.anyUrns?.length ?? 0), limit: q?.limit }, () => {
      report.edgeAsks += 1
      const urns = [...(q?.sourceUrns ?? []), ...(q?.targetUrns ?? []), ...(q?.anyUrns ?? [])]
      const found = new Map<string, GraphEdge>()
      for (const u of urns) for (const e of typed(model.linksOf(u), q?.edgeTypes)) {
        const { sourceUrn, targetUrn } = e as unknown as { sourceUrn: string; targetUrn: string }
        if (q?.sourceUrns && !q.sourceUrns.includes(sourceUrn)) continue
        if (q?.targetUrns && !q.targetUrns.includes(targetUrn)) continue
        found.set(e.id, e)
      }
      return [...found.values()].slice(0, q?.limit ?? 500)
    }),
    getEdgesBetween: (urns: string[], edgeTypes?: string[], limit?: number) => track('getEdgesBetween', { urns: urns.length, types: edgeTypes, limit }, () => {
      report.edgeAsks += 1
      const set = new Set(urns)
      const found = new Map<string, GraphEdge>()
      // Containment between them, when asked for (a reveal attaching each step of its path).
      if (!edgeTypes || edgeTypes.length === 0 || edgeTypes.includes(model.containment)) {
        for (const u of urns) {
          for (const p of model.parentsOf?.(u) ?? [model.parentOf(u)]) {
            if (!p || !set.has(p)) continue
            const e = containmentEdge(p, u)
            found.set(e.id, e)
          }
        }
      }
      for (const u of urns) for (const e of typed(model.linksOf(u), edgeTypes)) {
        const { sourceUrn, targetUrn } = e as unknown as { sourceUrn: string; targetUrn: string }
        if (set.has(sourceUrn) && set.has(targetUrn)) found.set(e.id, e)
      }
      return [...found.values()].slice(0, limit ?? 50_000)
    }),
    getAggregatedEdges: (q: { sourceUrns: string[]; targetUrns?: string[] }) => track('getAggregatedEdges', { sources: q.sourceUrns.length, targets: q.targetUrns?.length ?? 0 }, () => {
      report.rollupAsks += 1
      const cells = model.rollups(q.sourceUrns, q.targetUrns ?? [])
      return {
        aggregatedEdges: cells.map((c) => ({
          id: `agg-${c.s}-${c.t}`, sourceUrn: c.s, targetUrn: c.t, edgeCount: c.n,
          edgeTypes: [FLOW_TYPE], confidence: 1, sourceEdgeIds: [],
        })),
        totalSourceEdges: cells.reduce((sum, c) => sum + c.n, 0),
      }
    }),
    getNodeDegrees: () => track('getNodeDegrees', {}, () => ({})),
    ...(model.flowLeaves ? {
      traceClosure: (req: TraceClosureRequest) => track('traceClosure', {
        urn: req.urn, seeds: req.seedUrns?.length ?? 0, direction: req.direction, grain: req.grain, maxNodes: req.maxNodes,
      }, () => estateClosure(model, req, [FLOW_TYPE])),
    } : {}),
  } as unknown as GraphDataProvider
}

/** The ontology the estate is shaped by. */
export const ESTATE_TYPES: readonly EstateType[] = [
  { id: 'domain', name: 'Domain', plural: 'Domains', icon: 'Globe', color: '#6366f1', holds: ['system'] },
  { id: 'system', name: 'System', plural: 'Systems', icon: 'Server', color: '#0ea5e9', holds: ['application'] },
  { id: 'application', name: 'Application', plural: 'Applications', icon: 'AppWindow', color: '#14b8a6', holds: ['container'] },
  { id: 'container', name: 'Container', plural: 'Containers', icon: 'Database', color: '#f59e0b', holds: ['container', 'table'] },
  { id: 'table', name: 'Table', plural: 'Tables', icon: 'Table2', color: '#10b981', holds: ['column'] },
  { id: 'column', name: 'Column', plural: 'Columns', icon: 'Columns3', color: '#a855f7', holds: [] },
] as const
