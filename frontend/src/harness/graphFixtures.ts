/**
 * A synthetic enterprise for the Graph canvas harness, generated from the URN on demand — nothing
 * is materialised, so it can hold millions of entities:
 *
 *   domain → system → application → container → container → table → column
 *
 * An id spells its path (`d:3/s:2/a:1/c:0/n:2/t:17/col:4`); every child list, count and name is a
 * pure function of it. A few containers are huge (to exercise paging), and the counts are exact,
 * so the canvas can say "12 of 340".
 */
import type { GraphDataProvider, GraphEdge, GraphNode } from '../providers/GraphDataProvider'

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
}

export const DEFAULT_SHAPE: EstateShape = {
  domains: 12, systems: 8, applications: 6, containers: 5, nested: 4, tables: 40, columns: 25,
  hugeEvery: 13, hugeTables: 1200,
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

function hash(s: string): number {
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
    case 'system': return shape.applications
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
    case 'container': return `${ENGINES[(h >> 3) % ENGINES.length]}-${['prod', 'analytics', 'shared', 'dr', 'dev'][i % 5]}`
    case 'nested': return `${ZONES[(i + (h >> 5)) % ZONES.length]}_${i}`
    case 'table': return `${TABLES[(i + (h >> 7)) % TABLES.length]}${i >= TABLES.length ? `_${Math.floor(i / TABLES.length)}` : ''}`
    default: return COLUMNS[i % COLUMNS.length] + (i >= COLUMNS.length ? `_${Math.floor(i / COLUMNS.length)}` : '')
  }
}

export function nodeOf(urn: string, shape: EstateShape): GraphNode {
  const level = levelOf(urn)
  return {
    urn,
    displayName: nameOf(urn),
    entityType: TYPE_OF[level],
    childCount: childCountOf(urn, shape),
    properties: { level },
  } as unknown as GraphNode
}

/** A container's children, in the server's order (by name, then id). */
export function childrenOf(urn: string, shape: EstateShape): string[] {
  const n = childCountOf(urn, shape)
  const prefix = PREFIX[LEVELS[urn.split('/').length]]
  const ids = Array.from({ length: n }, (_, i) => `${urn}/${prefix}:${i}`)
  return ids.sort((a, b) => nameOf(a).localeCompare(nameOf(b), undefined, { numeric: true }) || (a < b ? -1 : 1))
}

export function topLevel(shape: EstateShape): string[] {
  return Array.from({ length: shape.domains }, (_, i) => `d:${i}`)
    .sort((a, b) => nameOf(a).localeCompare(nameOf(b), undefined, { numeric: true }))
}

const containmentEdge = (parent: string, child: string): GraphEdge =>
  ({ id: `contains:${parent}>${child}`, sourceUrn: parent, targetUrn: child, edgeType: 'CONTAINS' }) as unknown as GraphEdge

export interface HarnessReport {
  childPages: number
  topLevelPages: number
  inFlight: number
  maxInFlight: number
}

/** The in-memory provider the canvas reads the estate through. */
export function estateProvider(shape: EstateShape, latencyMs: number, report: HarnessReport): GraphDataProvider {
  const wait = () => (latencyMs > 0 ? new Promise((r) => setTimeout(r, latencyMs)) : Promise.resolve())
  const track = async <T,>(work: () => T): Promise<T> => {
    report.inFlight += 1
    report.maxInFlight = Math.max(report.maxInFlight, report.inFlight)
    try { await wait(); return work() } finally { report.inFlight -= 1 }
  }
  const page = (urn: string, opts?: { offset?: number; limit?: number }) => {
    const all = childrenOf(urn, shape)
    const offset = opts?.offset ?? 0
    const kids = all.slice(offset, offset + (opts?.limit ?? 100))
    const next = offset + kids.length
    return {
      children: kids.map((k) => nodeOf(k, shape)),
      containmentEdges: kids.map((k) => containmentEdge(urn, k)),
      lineageEdges: [] as GraphEdge[],
      totalChildren: all.length,
      hasMore: next < all.length,
      nextOffset: next < all.length ? next : null,
      nextCursor: null,
    }
  }
  const ancestors = (urn: string) => {
    const out: GraphNode[] = []
    for (let p = parentOf(urn); p; p = parentOf(p)) out.push(nodeOf(p, shape))
    return out
  }
  return {
    scopeKey: 'graph-harness',
    getTopLevelNodes: (q: { cursor?: string | null; limit?: number }) => track(() => {
      report.topLevelPages += 1
      const all = topLevel(shape)
      const start = q.cursor ? all.findIndex((id) => nameOf(id) === q.cursor) + 1 : 0
      const ids = all.slice(start, start + (q.limit ?? 200))
      const hasMore = start + ids.length < all.length
      return {
        nodes: ids.map((id) => nodeOf(id, shape)),
        totalCount: all.length,
        hasMore,
        nextCursor: hasMore ? nameOf(ids[ids.length - 1]) : null,
        rootTypeCount: ids.length,
        orphanCount: 0,
      }
    }),
    getNodesPage: () => track(() => ({ nodes: topLevel(shape).map((id) => nodeOf(id, shape)), hasMore: false, nextOffset: shape.domains })),
    getChildren: (urn: string) => track(() => childrenOf(urn, shape).map((k) => nodeOf(k, shape))),
    getChildrenWithEdges: (urn: string, opts?: { offset?: number; limit?: number }) => track(() => {
      report.childPages += 1
      return page(urn, opts)
    }),
    getChildrenBatch: (parents: Array<{ urn: string; offset?: number }>, opts?: { limit?: number }) => track(() => {
      report.childPages += parents.length
      return Object.fromEntries(parents.map((p) => [p.urn, page(p.urn, { offset: p.offset, limit: opts?.limit })]))
    }),
    getNodes: (q?: { urns?: string[] }) => track(() => (q?.urns ?? []).map((u) => nodeOf(u, shape))),
    getParent: (urn: string) => track(() => { const p = parentOf(urn); return p ? nodeOf(p, shape) : null }),
    getAncestors: (urn: string) => track(() => ancestors(urn)),
    getAncestorChains: (urns: string[]) => track(() => ({
      chains: Object.fromEntries(urns.map((u) => [u, ancestors(u).map((a) => a.urn)])),
    })),
    getEdges: () => track(() => [] as GraphEdge[]),
    getEdgesBetween: () => track(() => [] as GraphEdge[]),
    getAggregatedEdges: () => track(() => ({ aggregatedEdges: [], totalSourceEdges: 0 })),
    getNodeDegrees: () => track(() => ({})),
  } as unknown as GraphDataProvider
}

/** The ontology the estate is shaped by. */
export const ESTATE_TYPES = [
  { id: 'domain', name: 'Domain', plural: 'Domains', icon: 'Globe', color: '#6366f1', holds: ['system'] },
  { id: 'system', name: 'System', plural: 'Systems', icon: 'Server', color: '#0ea5e9', holds: ['application'] },
  { id: 'application', name: 'Application', plural: 'Applications', icon: 'AppWindow', color: '#14b8a6', holds: ['container'] },
  { id: 'container', name: 'Container', plural: 'Containers', icon: 'Database', color: '#f59e0b', holds: ['container', 'table'] },
  { id: 'table', name: 'Table', plural: 'Tables', icon: 'Table2', color: '#10b981', holds: ['column'] },
  { id: 'column', name: 'Column', plural: 'Columns', icon: 'Columns3', color: '#a855f7', holds: [] },
] as const
