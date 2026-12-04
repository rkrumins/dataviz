/**
 * The Graph board's scale estate: about 5.3M entities and 6M relationships, generated from each
 * URN on demand — nothing is materialised until the board asks for it.
 *
 *   r:<i>                  a domain (top level)            o:<i>   a table no one contains (top level)
 *   …/f:<j>                a folder (it holds folders and tables) or a table, by the rules below
 *   …/c:<k>                a table's column
 *
 * The rules (`scaleEstateSpec.json`, read the same way by the backend's `scripts/scale_estate.py`):
 *  - `levels[d]` — an entity at depth d holds `fan` children, if `hash % 10000 < share × 10000`
 *    (a folder); otherwise it is a table. Past the levels, an entity holds children only on a
 *    chain: a depth-`levels.length` entity whose hash is a multiple of `chains.every` starts one,
 *    and each chain folder holds `chains.fan` children, the first of which carries the chain on,
 *    down to `chains.depth` — a type that contains itself, thirty levels deep.
 *  - `wide` — containers of 100,000 and 10,000 children.
 *  - `columns` — one table in `every` lists `count` columns.
 *  - `shared` — one folder in `every` at depth `shared.depth` is also held by its parent's next
 *    sibling (two parents).
 *  - `cycle` — that folder's first child holds it back (a containment cycle).
 *  - `lineage` — one table in `every` flows into one of `hubs` hub tables (the first table under
 *    each of the first domains), and one in `every` into its next sibling table.
 *
 * Roll-ups are counted from each container's own tables (not its whole subtree): enough lineage to
 * draw at every level, at a cost that never depends on how much sits below.
 */
import type { GraphEdge, GraphNode } from '../providers/GraphDataProvider'
import type { EstateModel, EstateType } from './graphFixtures'
import { hash } from './graphFixtures'
import SPEC from './scaleEstateSpec.json'

export type ScaleSpec = typeof SPEC
export const SCALE_SPEC: ScaleSpec = SPEC

export const SCALE_TYPES: readonly EstateType[] = [
  { id: 'domain', name: 'Domain', plural: 'Domains', icon: 'Globe', color: '#6366f1', holds: ['folder', 'table'] },
  { id: 'folder', name: 'Folder', plural: 'Folders', icon: 'Folder', color: '#f59e0b', holds: ['folder', 'table'] },
  { id: 'table', name: 'Table', plural: 'Tables', icon: 'Table2', color: '#10b981', holds: ['column'] },
  { id: 'column', name: 'Column', plural: 'Columns', icon: 'Columns3', color: '#a855f7', holds: [] },
]

export type ScaleKind = 'domain' | 'folder' | 'table' | 'column'
const FLOW = 'FLOWS_TO'
const COLLATOR = new Intl.Collator(undefined, { numeric: true })

// Asked of the same URNs over and over as the board pages and projects (the harness serves in the
// board's own thread: its time is the board's), so each split is kept, a bounded number of them.
const SPLIT = new Map<string, string[]>()
const segments = (urn: string): string[] => {
  let parts = SPLIT.get(urn)
  if (!parts) {
    if (SPLIT.size > 200_000) SPLIT.clear()
    SPLIT.set(urn, (parts = urn.split('/')))
  }
  return parts
}
const indexOf = (seg: string) => Number(seg.slice(seg.indexOf(':') + 1))
const parentPath = (urn: string): string | null => {
  const i = urn.lastIndexOf('/')
  return i < 0 ? null : urn.slice(0, i)
}
/** Depth below the top of the estate (a domain or an orphan is 0). */
export const depthOf = (urn: string) => segments(urn).length - 1

export function scaleEstate(spec: ScaleSpec = SCALE_SPEC): EstateModel & {
  kindOf(urn: string): ScaleKind
  parentsOf(urn: string): string[]
  hubs(): string[]
  flowsFrom(urn: string): string[]
} {
  const L = spec.levels.length
  const wide = spec.wide as Record<string, number>
  const cycleInner = `${spec.cycle}/f:0`
  const words = spec.words

  /** Whether an entity at the levels' depth starts a chain. */
  const chainStart = (urn: string) => hash(urn) % spec.chains.every === 0
  /** A folder on a chain: its depth-L ancestor starts one, and every step below it is the first. */
  const onChain = (urn: string) => {
    const segs = segments(urn)
    if (segs.length - 1 < L) return false
    if (!chainStart(segs.slice(0, L + 1).join('/'))) return false
    return segs.slice(L + 1).every((s) => s === 'f:0')
  }

  const kinds = new Map<string, ScaleKind>()
  function kindOf(urn: string): ScaleKind {
    const known = kinds.get(urn)
    if (known) return known
    const segs = segments(urn)
    const last = segs[segs.length - 1]
    let kind: ScaleKind
    if (last.startsWith('c:')) kind = 'column'
    else if (segs.length === 1) kind = urn.startsWith('o:') ? 'table' : 'domain'
    else if (urn in wide || urn === spec.cycle || urn === cycleInner) kind = 'folder'
    else {
      const d = segs.length - 1
      if (d < L) kind = hash(urn) % 10000 < spec.levels[d].share * 10000 ? 'folder' : 'table'
      else kind = onChain(urn) && d < spec.chains.depth ? 'folder' : 'table'
    }
    kinds.set(urn, kind)
    return kind
  }

  /** How many folders and tables an entity holds by the depth rules (extras aside). */
  function ruleFan(urn: string): number {
    if (urn in wide) return wide[urn]
    const kind = kindOf(urn)
    if (kind !== 'domain' && kind !== 'folder') return 0
    const d = depthOf(urn)
    if (d < L) return spec.levels[d].fan
    return onChain(urn) && d < spec.chains.depth ? spec.chains.fan : 0
  }

  const columnsOf = (urn: string): string[] =>
    hash(urn) % spec.columns.every === 0 ? Array.from({ length: spec.columns.count }, (_, k) => `${urn}/c:${k}`) : []

  const sibling = (urn: string, delta: number): string | null => {
    const parent = parentPath(urn)
    if (!parent) return null
    const segs = segments(urn)
    const i = indexOf(segs[segs.length - 1]) + delta
    if (i < 0 || i >= ruleFan(parent)) return null
    return `${parent}/f:${i}`
  }
  /** A folder also held by its parent's next sibling. */
  const isShared = (urn: string) =>
    depthOf(urn) === spec.shared.depth && kindOf(urn) === 'folder' && hash(`${urn}#shared`) % spec.shared.every === 0

  const lists = new Map<string, string[]>()
  function nameOf(urn: string): string {
    const segs = segments(urn)
    const last = segs[segs.length - 1]
    const i = indexOf(last)
    const h = hash(urn)
    if (last.startsWith('c:')) return words.columns[i % words.columns.length] + (i >= words.columns.length ? `_${Math.floor(i / words.columns.length)}` : '')
    if (segs.length === 1) {
      if (urn.startsWith('o:')) return `${words.tables[i % words.tables.length]}_orphan_${i}`
      return words.domains[i % words.domains.length] + (i >= words.domains.length ? ` ${Math.floor(i / words.domains.length) + 1}` : '')
    }
    if (kindOf(urn) === 'folder') return `${words.zones[(i + (h >>> 5)) % words.zones.length]}_${i}`
    return `${words.tables[(i + (h >>> 7)) % words.tables.length]}${i >= words.tables.length ? `_${Math.floor(i / words.tables.length)}` : ''}`
  }
  /** Sorted by name, then id — names worked out once per list (a wide container holds 100,000). */
  const sortByName = (ids: string[]): string[] => {
    const named = ids.map((id) => [nameOf(id), id] as const)
    named.sort((a, b) => COLLATOR.compare(a[0], b[0]) || (a[1] < b[1] ? -1 : a[1] > b[1] ? 1 : 0))
    return named.map(([, id]) => id)
  }

  /** What an entity holds, in the server's order (by name, then id) — sorted once. */
  function childrenOf(urn: string): string[] {
    const known = lists.get(urn)
    if (known) return known
    const kind = kindOf(urn)
    let kids: string[]
    if (kind === 'column') kids = []
    else if (kind === 'table') kids = columnsOf(urn)
    else {
      kids = Array.from({ length: ruleFan(urn) }, (_, j) => `${urn}/f:${j}`)
      // Folders its previous sibling holds and shares with it.
      const prev = kind === 'folder' ? sibling(urn, -1) : null
      if (prev && kindOf(prev) === 'folder' && depthOf(urn) + 1 === spec.shared.depth) {
        for (let j = 0; j < ruleFan(prev); j++) {
          const y = `${prev}/f:${j}`
          if (isShared(y)) kids.push(y)
        }
      }
      if (urn === cycleInner) kids.push(spec.cycle)
      kids = sortByName(kids)
    }
    lists.set(urn, kids)
    return kids
  }

  function parentsOf(urn: string): string[] {
    const primary = parentPath(urn)
    const out = primary ? [primary] : []
    if (isShared(urn)) {
      const next = sibling(primary!, 1)
      if (next && kindOf(next) === 'folder') out.push(next)
    }
    if (urn === spec.cycle) out.push(cycleInner)
    return out
  }

  // ── Lineage ───────────────────────────────────────────────────────
  let hubList: string[] | null = null
  /** The first table under each of the first domains. */
  function hubs(): string[] {
    if (hubList) return hubList
    hubList = []
    for (let k = 0; k < Math.min(spec.lineage.hubs, spec.roots); k++) {
      const root = `r:${k}`
      for (let j = 0; j < ruleFan(root); j++) {
        const t = `${root}/f:${j}`
        if (kindOf(t) === 'table') { hubList.push(t); break }
      }
    }
    return hubList
  }
  /** The tables a table flows into. */
  const flows = new Map<string, string[]>()
  function flowsFrom(urn: string): string[] {
    const known = flows.get(urn)
    if (known) return known
    if (flows.size > 200_000) flows.clear()
    const out = flowsOf(urn)
    flows.set(urn, out)
    return out
  }
  function flowsOf(urn: string): string[] {
    if (kindOf(urn) !== 'table') return []
    const out: string[] = []
    const hs = hubs()
    if (hash(`${urn}#flow`) % spec.lineage.every === 0 && hs.length > 0) {
      const hub = hs[(hash(urn) >>> 8) % hs.length]
      if (hub !== urn) out.push(hub)
    }
    if (hash(`${urn}#next`) % spec.lineage.every === 0) {
      const next = sibling(urn, 1)
      if (next && kindOf(next) === 'table') out.push(next)
    }
    return out
  }
  const flowEdge = (s: string, t: string) =>
    ({ id: `flow:${s}>${t}`, sourceUrn: s, targetUrn: t, edgeType: FLOW, confidence: 1 }) as unknown as GraphEdge

  function nodeOf(urn: string): GraphNode {
    const kind = kindOf(urn)
    const h = hash(urn)
    const facts = kind === 'table'
      ? {
        ...(h % 3 === 0 ? { tags: [['pii'], ['certified'], ['gold', 'certified']][(h >>> 4) % 3] } : {}),
        properties: { level: depthOf(urn), ...(h % 3 !== 1 ? { owner: ['usr_ada', 'data-platform', 'usr_grace', 'finance-data'][(h >>> 6) % 4] } : {}) },
      }
      : { properties: { level: depthOf(urn) } }
    return { urn, displayName: nameOf(urn), entityType: kind, childCount: childrenOf(urn).length, ...facts } as unknown as GraphNode
  }

  const top = (): string[] => {
    return sortByName([
      ...Array.from({ length: spec.roots }, (_, i) => `r:${i}`),
      ...Array.from({ length: spec.orphans }, (_, i) => `o:${i}`),
    ])
  }
  let topList: string[] | null = null

  return {
    types: SCALE_TYPES,
    containment: 'CONTAINS',
    topLevel: () => (topList ??= top()),
    childrenOf,
    parentOf: parentPath,
    parentsOf,
    nameOf,
    nodeOf,
    kindOf,
    hubs,
    flowsFrom,
    /** A page's lineage: what its tables flow into, and what flows into them from their previous
     *  sibling (the hubs' fan-in is too wide to list; it rolls up). */
    pageEdges: (kids) => {
      const edges: GraphEdge[] = []
      for (const k of kids) {
        for (const t of flowsFrom(k)) edges.push(flowEdge(k, t))
        const prev = sibling(k, -1)
        if (prev && flowsFrom(prev).includes(k)) edges.push(flowEdge(prev, k))
      }
      return edges
    },
    linksOf: () => [],
    rollups: (sources, targets) => {
      const wanted = new Set(targets)
      const out = new Map<string, { s: string; t: string; n: number }>()
      for (const s of sources) {
        // A table's own flows; a container's, from the tables it holds directly.
        const tables = kindOf(s) === 'table' ? [s] : childrenOf(s).filter((k) => kindOf(k) === 'table')
        for (const from of tables) {
          for (const to of flowsFrom(from)) {
            if (to === s || to.startsWith(`${s}/`)) continue
            for (let p: string | null = to; p != null; p = parentPath(p)) {
              // Not into what holds the source: a line to its own container means nothing.
              if (!wanted.has(p) || s.startsWith(`${p}/`)) continue
              const key = `${s}>${p}`
              out.set(key, { s, t: p, n: (out.get(key)?.n ?? 0) + 1 })
            }
          }
        }
      }
      return [...out.values()]
    },
    total: () => 5_300_000,
    dropCaches: () => { SPLIT.clear(); kinds.clear(); lists.clear(); flows.clear(); topList = null },
    // The whole estate's, as the Python port's walk counts it (`backend/scripts/scale_estate.py`).
    typeCounts: (): Record<string, number> => (spec === SCALE_SPEC ? { domain: 300, folder: 190_367, table: 4_168_694, column: 967_020 } : {}),
  }
}
