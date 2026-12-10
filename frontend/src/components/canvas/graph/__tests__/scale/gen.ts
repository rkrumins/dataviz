/**
 * Estates and boards for the board's property suite at scale. fast-check draws each one's sizes, and
 * a seeded generator its details, so a run that fails replays (`GX_PROP_SEED`) and shrinks towards a
 * smaller estate.
 *
 * An estate holds what the board meets at scale:
 * - a tree of 1–12 roots, 1–5 children each, 1–4 levels deep;
 * - a chain 30 levels deep at most, three children at each level;
 * - a chain of single children, which an island's header merges;
 * - a container of 200–3,000 children;
 * - second parents, loops hung under a root, and loops nothing holds;
 * - an entity held twice by one parent, and one that holds itself;
 * - child counts known, unknown or both;
 * - containers whose pages are not all loaded, and children only a reveal brought.
 *
 * A board on it:
 * - what is open, with the way to it or without, a few levels of it, or everything; ids since gone;
 * - windows up to 400;
 * - a focus: none, a container, or a loop's member;
 * - a budget and a depth cap;
 * - kept children;
 * - pages loading or failed;
 * - pins, stale ones too.
 */
import fc from 'fast-check'
import { containmentIndexOf, nodeIndexOf, type ContainmentIndex } from '@/lib/storeIndex'
import type { LineageEdge, LineageNode } from '@/store/canvas'
import type { CanvasDensity } from '@/store/preferences'
import type { SiblingEdge } from '../../layout/order'
import { TOP } from '../../model/types'
import type { VisibleModelInput } from '../../model/visibleModel'
import { pinKey, WINDOW, type Pins } from '../../state/explorerStore'
import { CAN_CONTAIN, contains, containsAgain, node, type Estate } from '../fixtures'

/** Runs per property: `GX_PROP_RUNS` (20 on a pull request). `GX_PROP_SEED` replays a failed run. */
export const RUNS = Math.max(1, Number(process.env.GX_PROP_RUNS) || 20)
const SEED = process.env.GX_PROP_SEED
export const PROP = { numRuns: RUNS, ...(SEED ? { seed: Number(SEED) } : {}) }
/** A property's time limit, grown with its runs. */
export const timeoutFor = (msPerRun: number) => 10_000 + RUNS * msPerRun

/** A small seeded generator (mulberry32). */
export function rng(seed: number) {
  let a = seed >>> 0
  const next = () => {
    a = (a + 0x6d2b79f5) >>> 0
    let t = a
    t = Math.imul(t ^ (t >>> 15), t | 1)
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61)
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
  const int = (lo: number, hi: number) => lo + Math.floor(next() * (hi - lo + 1))
  return {
    int,
    chance: (p: number) => next() < p,
    pick: <T>(xs: readonly T[]): T => xs[int(0, xs.length - 1)],
    shuffle: <T>(xs: readonly T[]): T[] => {
      const out = [...xs]
      for (let i = out.length - 1; i > 0; i--) {
        const j = int(0, i)
        ;[out[i], out[j]] = [out[j], out[i]]
      }
      return out
    },
  }
}

// ── Estates ──────────────────────────────────────────────────────

export interface Shape {
  roots: number; fan: number; levels: number
  deep: number; single: number; wide: number
  shared: number; back: number; loops: number; doubled: number; selves: number
  counts: 'known' | 'unknown' | 'mixed'
  partial: number; reveals: number
  shuffled: boolean
  seed: number
}

// Drawn without fast-check's lean towards small values: estates at every size in every run.
export const shapes: fc.Arbitrary<Shape> = fc.noBias(fc.record({
  roots: fc.integer({ min: 1, max: 12 }),
  fan: fc.integer({ min: 1, max: 5 }),
  levels: fc.integer({ min: 1, max: 4 }),
  deep: fc.integer({ min: 0, max: 30 }),
  single: fc.integer({ min: 0, max: 8 }),
  wide: fc.oneof(fc.constant(0), fc.integer({ min: 200, max: 3000 })),
  shared: fc.integer({ min: 0, max: 8 }),
  back: fc.integer({ min: 0, max: 3 }),
  loops: fc.integer({ min: 0, max: 2 }),
  doubled: fc.integer({ min: 0, max: 6 }),
  selves: fc.integer({ min: 0, max: 3 }),
  counts: fc.constantFrom('known' as const, 'unknown' as const, 'mixed' as const),
  partial: fc.integer({ min: 0, max: 4 }),
  reveals: fc.integer({ min: 0, max: 4 }),
  shuffled: fc.boolean(),
  seed: fc.integer(),
}))

/** Estates where every entity has one parent, besides itself: no second parents, and no loop hung
 *  under a root. */
export const oneParentShapes: fc.Arbitrary<Shape> = shapes.map((s) => ({ ...s, shared: 0, back: 0 }))

/** Big estates: six roots and more, three children and more each, three levels and more. */
export const bigShapes: fc.Arbitrary<Shape> = shapes.map((s) => ({
  ...s, roots: Math.max(s.roots, 6), fan: Math.max(s.fan, 3), levels: Math.max(s.levels, 3),
}))

export interface GenEstate extends Estate {
  /** Every loaded entity its type lets hold others. */
  containers: string[]
  /** Members of loops nothing holds: never at the top, reached by focusing inside. */
  loops: string[]
  /** Per container with a page loaded, whether the server has more (the store's child pagers):
   *  absent, no page loaded. */
  pagers: ReadonlyMap<string, boolean>
  /** Every entity has one parent, besides itself. */
  oneParent: boolean
  /** A child's second parent: [that parent, the child]. */
  shared: ReadonlyArray<readonly [string, string]>
  /** Entities holding a container above them (a loop hung under a root). */
  backs: readonly string[]
  /** Children only a reveal brought: [the container, the child]. */
  reveals: ReadonlyArray<readonly [string, string]>
  /** Containers holding more on the server, none of it loaded. */
  unloaded: readonly string[]
  index: { nodes: ReadonlyMap<string, LineageNode>; containment: ContainmentIndex }
}

const NAMES = ['orders', 'Orders', 'orders_2', 'T10', 't2', 'ledger', 'Ledger entries', 'ärger', 'zeta', 'Alpha', 'alpha', '']
const LEVEL_TYPES = ['domain', 'system', 'application']
const typeAt = (depth: number) => LEVEL_TYPES[depth] ?? 'container'
const canHold = (type: string) => (CAN_CONTAIN[type] ?? []).length > 0

export function buildEstate(s: Shape): GenEstate {
  const r = rng(s.seed)
  const typeOf = new Map<string, string>()
  const placedBy = new Map<string, string>()
  const kidsOf = new Map<string, string[]>()
  const order: string[] = []
  const add = (id: string, type: string, parent: string | null) => {
    order.push(id)
    typeOf.set(id, type)
    if (parent == null) return
    placedBy.set(id, parent)
    const kids = kidsOf.get(parent)
    if (kids) kids.push(id)
    else kidsOf.set(parent, [id])
  }
  const table = (id: string, parent: string) => {
    add(id, 'table', parent)
    for (let j = 0, n = r.int(1, 5); j < n; j++) add(`${id}.c${j}`, 'column', id)
  }
  const extra: Array<[string, string, 'again' | 'more']> = []

  // The tree.
  const grow = (id: string, depth: number, left: number) => {
    for (let i = 0, n = r.int(1, s.fan); i < n; i++) {
      const kid = `${id}.${i}`
      if (left > 1) {
        add(kid, typeAt(depth + 1), id)
        grow(kid, depth + 1, left - 1)
      } else if (r.chance(0.5)) table(kid, id)
      else add(kid, typeAt(depth + 1), id)
    }
  }
  for (let i = 0; i < s.roots; i++) {
    add(`r${i}`, typeAt(0), null)
    grow(`r${i}`, 0, s.levels)
  }
  // A deep chain, three children at each level.
  if (s.deep > 0) {
    add('deep', typeAt(0), null)
    let at = 'deep'
    for (let d = 1; d <= s.deep; d++) {
      const next = `deep:${d}`
      add(next, typeAt(d), at)
      for (let j = 0; j < 2; j++) {
        if (r.chance(0.5)) table(`${at}~${j}`, at)
        else add(`${at}~${j}`, typeAt(d), at)
      }
      at = next
    }
    table(`${at}~t`, at)
  }
  // A chain of single children: one island, its header naming them all.
  if (s.single > 0) {
    add('one', typeAt(0), null)
    let at = 'one'
    for (let d = 1; d <= s.single; d++) {
      add(`one:${d}`, typeAt(d), at)
      at = `one:${d}`
    }
    for (let j = 0, n = r.int(1, 3); j < n; j++) table(`${at}~t${j}`, at)
  }
  // A wide container.
  if (s.wide > 0) {
    add('wide', typeAt(0), null)
    add('wide:big', 'container', 'wide')
    for (let i = 0; i < s.wide; i++) {
      add(`wide:big:${i}`, 'container', 'wide:big')
      if (i % 97 === 0) table(`wide:big:${i}~t`, `wide:big:${i}`)
    }
  }
  // Loops nothing holds: a holds b, and b holds a.
  const loops: string[] = []
  for (let k = 0; k < s.loops; k++) {
    const a = `loop${k}:a`
    const b = `loop${k}:b`
    add(a, 'container', null)
    add(b, 'container', a)
    extra.push([b, a, 'more'])
    table(`${b}~t`, b)
    loops.push(a, b)
  }

  const isAbove = (above: string, id: string) => {
    for (let p = placedBy.get(id); p; p = placedBy.get(p)) if (p === above) return true
    return false
  }
  const holders = order.filter((id) => canHold(typeOf.get(id)!) && !loops.includes(id))
  const placed = order.filter((id) => placedBy.has(id) && typeOf.get(id) !== 'column' && !loops.includes(id))
  const pairs = new Set<string>()
  for (const [p, c] of placedBy) pairs.add(`${p}>${c}`)
  // A second parent: a container holding what is placed elsewhere, never above it.
  const shared: Array<[string, string]> = []
  for (let i = 0; i < s.shared && holders.length > 0 && placed.length > 0; i++) {
    const x = r.pick(holders)
    const y = r.pick(placed)
    if (x === y || pairs.has(`${x}>${y}`) || isAbove(y, x)) continue
    pairs.add(`${x}>${y}`)
    extra.push([x, y, 'more'])
    shared.push([x, y])
  }
  // A loop hung under a root: an entity holding one of the containers above it.
  const backs: string[] = []
  for (let i = 0; i < s.back && holders.length > 0; i++) {
    const y = r.pick(holders)
    const above: string[] = []
    for (let p = placedBy.get(y); p; p = placedBy.get(p)) above.push(p)
    if (above.length === 0) continue
    const a = r.pick(above)
    if (pairs.has(`${y}>${a}`)) continue
    pairs.add(`${y}>${a}`)
    extra.push([y, a, 'more'])
    backs.push(y)
  }
  // The same parent and child again, under another spelling of the type; an entity holding itself.
  for (let i = 0; i < s.doubled && placed.length > 0; i++) {
    const c = r.pick(placed)
    const p = placedBy.get(c)!
    if (!extra.some(([ep, ec, how]) => ep === p && ec === c && how === 'again')) extra.push([p, c, 'again'])
  }
  for (let i = 0; i < s.selves && holders.length > 0; i++) {
    const x = r.pick(holders)
    if (pairs.has(`${x}>${x}`)) continue
    pairs.add(`${x}>${x}`)
    extra.push([x, x, 'more'])
  }

  // What each holds, by the server's count: each child once.
  const heldBy = new Map<string, Set<string>>()
  const hold = (p: string, c: string) => {
    const set = heldBy.get(p)
    if (set) set.add(c)
    else heldBy.set(p, new Set([c]))
  }
  for (const [c, p] of placedBy) hold(p, c)
  for (const [p, c] of extra) hold(p, c)

  // Pages not all loaded: a container keeps a first part of what it holds, or nothing, and the rest
  // is on the server (with all it holds in turn).
  const gone = new Set<string>()
  const dropUnder = (id: string) => {
    gone.add(id)
    for (const k of kidsOf.get(id) ?? []) if (!gone.has(k)) dropUnder(k)
  }
  const cut = new Set<string>()
  const big = holders.filter((id) => (kidsOf.get(id)?.length ?? 0) >= 2)
  for (let i = 0; i < s.partial && big.length > 0; i++) {
    const x = r.pick(big)
    if (gone.has(x)) continue
    const kids = kidsOf.get(x)!
    for (const k of kids.slice(r.chance(0.4) ? 0 : r.int(1, kids.length - 1))) dropUnder(k)
    cut.add(x)
  }

  const nodes: LineageNode[] = []
  const edges: LineageEdge[] = []
  const countOf = (id: string): number | null => {
    const n = heldBy.get(id)?.size ?? 0
    if (s.counts === 'unknown' || (s.counts === 'mixed' && r.chance(0.5))) return canHold(typeOf.get(id)!) ? null : 0
    return n
  }
  for (const id of order) {
    if (gone.has(id)) continue
    const n = node(id, typeOf.get(id)!, r.chance(0.3) ? id : r.pick(NAMES), countOf(id))
    nodes.push(n)
  }
  for (const id of order) {
    const p = placedBy.get(id)
    if (p && !gone.has(id) && !gone.has(p)) edges.push(contains(p, id))
  }
  for (const [p, c, how] of extra) {
    if (gone.has(p) || gone.has(c)) continue
    edges.push(how === 'again' ? containsAgain(p, c) : contains(p, c))
  }
  // Children only a reveal brought: loaded beside a container's pages, not by them.
  const revealed = new Set<string>()
  const reveals: Array<[string, string]> = []
  const live = holders.filter((id) => !gone.has(id))
  for (let i = 0; i < s.reveals && live.length > 0; i++) {
    const x = r.pick(live)
    const id = `${x}~rv${i}`
    const n = node(id, r.chance(0.5) ? 'table' : 'container', r.pick(NAMES), null)
    n.data.viaReveal = true
    nodes.push(n)
    edges.push(contains(x, id))
    revealed.add(x)
    reveals.push([x, id])
  }

  // The store's pagers: a container whose pages were all loaded has none left; one whose pages
  // were cut, or that a reveal reached into, has more — or none loaded yet.
  const pagers = new Map<string, boolean>()
  const unloaded: string[] = []
  for (const id of order) {
    if (gone.has(id) || !canHold(typeOf.get(id)!)) continue
    const loaded = (kidsOf.get(id) ?? []).filter((k) => !gone.has(k)).length
    const more = cut.has(id) || revealed.has(id) || [...(heldBy.get(id) ?? [])].some((k) => gone.has(k))
    if (!more) pagers.set(id, false)
    else if (loaded > 0) pagers.set(id, true)
    else unloaded.push(id)
  }

  const store = s.shuffled ? { nodes: r.shuffle(nodes), edges: r.shuffle(edges) } : { nodes, edges }
  const parents = new Map<string, Set<string>>()
  for (const e of store.edges) {
    if (e.source === e.target) continue
    const set = parents.get(e.target)
    if (set) set.add(e.source)
    else parents.set(e.target, new Set([e.source]))
  }
  return {
    ...store,
    containers: nodes.filter((n) => canHold(String(n.data.type))).map((n) => n.id),
    loops,
    pagers,
    oneParent: [...parents.values()].every((set) => set.size <= 1),
    shared: shared.filter(([x, y]) => !gone.has(x) && !gone.has(y)),
    backs: backs.filter((y) => !gone.has(y)),
    reveals,
    unloaded,
    index: { nodes: nodeIndexOf(store.nodes), containment: containmentIndexOf(store.edges, ['CONTAINS']) },
  }
}

/** The same estate, its nodes and its relationships in another order. */
export function reordered(est: GenEstate, seed: number): GenEstate {
  const r = rng(seed ^ 0x5bd1e995)
  const nodes = r.shuffle(est.nodes)
  const edges = r.shuffle(est.edges)
  return { ...est, nodes, edges, index: { nodes: nodeIndexOf(nodes), containment: containmentIndexOf(edges, ['CONTAINS']) } }
}

// ── Boards ───────────────────────────────────────────────────────

export interface BoardShape {
  open: number; way: boolean; levels: number; all: boolean; stale: number; windows: number
  scope: 'none' | 'container' | 'loop'
  topMore: boolean
  drawMax: number | undefined; depthMax: number | undefined
  kept: number; pins: number; pageState: number
  density: CanvasDensity; idLine: boolean; direction: 'LR' | 'TB'
  seed: number
}

export const boardShapes: fc.Arbitrary<BoardShape> = fc.noBias(fc.record({
  open: fc.integer({ min: 0, max: 40 }),
  way: fc.boolean(),
  // Open level, as often as not: every container this many levels down.
  levels: fc.oneof(fc.constant(0), fc.integer({ min: 1, max: 4 })),
  // Everything open, as Load everything leaves it: a board at scale, in a quarter of the runs.
  all: fc.constantFrom(false, false, false, true),
  stale: fc.integer({ min: 0, max: 3 }),
  windows: fc.integer({ min: 0, max: 6 }),
  scope: fc.constantFrom('none' as const, 'none' as const, 'container' as const, 'loop' as const),
  topMore: fc.boolean(),
  // No budget, a tight one, or a roomy one (the board's is 4,000).
  drawMax: fc.oneof(fc.constant(undefined), fc.integer({ min: 1, max: 60 }), fc.integer({ min: 61, max: 4000 })),
  // No cap (64), a shallow one, or a deep one.
  depthMax: fc.oneof(fc.constant(undefined), fc.integer({ min: 1, max: 8 }), fc.integer({ min: 9, max: 40 })),
  kept: fc.integer({ min: 0, max: 6 }),
  pins: fc.integer({ min: 0, max: 8 }),
  pageState: fc.integer({ min: 0, max: 4 }),
  density: fc.constantFrom<CanvasDensity>('minimal', 'compact', 'comfortable', 'spacious'),
  idLine: fc.boolean(),
  direction: fc.constantFrom('LR' as const, 'TB' as const),
  seed: fc.integer(),
}))

/** Boards at scale: everything open from the top, as Load everything leaves it, within the board's
 *  own budget (GraphExplorerCanvas's DRAW_MAX, 4,000) or none, and its own depth cap. */
export const bigBoardShapes: fc.Arbitrary<BoardShape> = boardShapes.map((b) => ({
  ...b, all: true, scope: 'none' as const, drawMax: b.drawMax === undefined ? undefined : 4000, depthMax: undefined,
}))

/** An estate and a board on it: half of them at scale. */
export const estatesAndBoards: fc.Arbitrary<[Shape, BoardShape]> = fc.oneof(
  fc.tuple(shapes, boardShapes),
  fc.tuple(bigShapes, bigBoardShapes),
)

export interface Board {
  expanded: Set<string>
  windows: Record<string, number>
  /** Where the board is focused, outermost first: the way to the container focused inside. */
  scope: string[]
  topMore?: { hidden: number | null }
  drawMax?: number
  depthMax?: number
  kept: Map<string, Set<string>>
  loading: Set<string>
  failed: Set<string>
  pins: Pins
  /** Tree: what never folds into a deck. */
  featured: Set<string>
  density: CanvasDensity
  idLine: boolean
  direction: 'LR' | 'TB'
  /** Lineage among a container's children, to order them by, as the board's lines would give it. */
  siblingEdges: (container: string | null, kids: readonly string[]) => readonly SiblingEdge[]
  /** Lineage among Flow's cards. */
  flowEdges: (items: readonly string[]) => SiblingEdge[]
  seed: number
}

/** The containers above an entity, outermost first, as loaded (the board's `pathTo`). */
export function pathTo(est: GenEstate, id: string): string[] {
  const up: string[] = []
  const seen = new Set([id])
  const parentOf = (x: string) => est.index.containment.parentEdgeOf.get(x)?.source
  for (let p = parentOf(id); p && !seen.has(p); p = parentOf(p)) {
    seen.add(p)
    up.unshift(p)
  }
  return up
}

const hash = (s: string) => {
  let h = 2166136261
  for (let i = 0; i < s.length; i++) h = Math.imul(h ^ s.charCodeAt(i), 16777619)
  return h >>> 0
}

/** Lineage among `ids`, the same for the same ids. */
function linksAmong(ids: readonly string[], seed: number, most: number): SiblingEdge[] {
  if (ids.length < 2) return []
  const r = rng(seed ^ hash(ids.join('|')))
  const out: SiblingEdge[] = []
  for (let i = 0, n = r.int(0, Math.min(most, ids.length)); i < n; i++) {
    const a = r.pick(ids)
    const b = r.pick(ids)
    if (a !== b) out.push({ source: a, target: b, weight: r.int(1, 9) })
  }
  return out
}

/** What an entity holds, all the way down, as loaded. */
function below(est: GenEstate, id: string): Set<string> {
  const out = new Set<string>()
  const todo = [id]
  while (todo.length > 0) {
    for (const k of est.index.containment.childrenOf.get(todo.pop()!) ?? []) {
      if (out.has(k)) continue
      out.add(k)
      todo.push(k)
    }
  }
  return out
}

export function buildBoard(est: GenEstate, b: BoardShape): Board {
  const r = rng(b.seed)
  const kidsOf = (id: string) => est.index.containment.childrenOf.get(id) ?? []

  // The focus first: what the reader opens is mostly inside it.
  let scope: string[] = []
  if (b.scope === 'container' && est.containers.length > 0) {
    const roomy = est.containers.filter((id) => kidsOf(id).length >= 2)
    const x = r.pick(roomy.length > 0 ? roomy : est.containers)
    scope = [...pathTo(est, x), x]
  } else if (b.scope === 'loop') {
    const members = est.loops.length > 0 ? est.loops : est.backs
    if (members.length > 0) {
      const x = r.pick(members)
      scope = [...pathTo(est, x), x]
    }
  }
  const focus = scope.at(-1)
  const inside = focus != null ? below(est, focus) : null
  const candidates = inside ? est.containers.filter((id) => inside.has(id)) : est.containers

  // Opened with the way to it (as a reader opens), or alone (left open when what holds it closed).
  const expanded = new Set<string>()
  const openWay = (x: string) => {
    if (r.chance(b.way ? 0.95 : 0.3)) for (const p of pathTo(est, x)) expanded.add(p)
    expanded.add(x)
  }
  for (let i = 0; i < b.open && candidates.length > 0; i++) openWay(r.pick(candidates))
  // Open level: every container within so many levels of the top of the board (or of the focus).
  const isContainer = new Set(est.containers)
  let layer = focus != null ? [...kidsOf(focus)]
    : est.nodes.filter((n) => !est.index.nodes.has(est.index.containment.parentEdgeOf.get(n.id)?.source ?? '')).map((n) => n.id)
  for (let d = 0; d < b.levels && layer.length > 0 && expanded.size < 2000; d++) {
    const next: string[] = []
    for (const id of layer) {
      if (!isContainer.has(id) || expanded.has(id)) continue
      expanded.add(id)
      for (const k of kidsOf(id)) next.push(k)
    }
    layer = next
  }
  if (b.all) for (const id of candidates) if (expanded.size < 3000) expanded.add(id)
  // Both parents of a shared child; the way into a loop hung under a root; the wide container.
  for (const [extra, child] of est.shared) {
    if (!r.chance(0.5)) continue
    openWay(extra)
    const first = est.index.containment.parentEdgeOf.get(child)?.source
    if (first) openWay(first)
  }
  for (const y of est.backs) if (r.chance(0.6)) openWay(y)
  if (est.containers.includes('wide:big') && r.chance(0.5)) openWay('wide:big')

  // Pages in flight or failed, on containers that have more on the server (opened, mostly).
  const loading = new Set<string>()
  const failed = new Set<string>()
  const waiting = [...est.unloaded, ...est.containers.filter((id) => est.pagers.get(id) === true)]
  for (let i = 0; i < b.pageState && waiting.length > 0; i++) {
    const x = r.pick(waiting)
    if (r.chance(0.8)) openWay(x)
    const roll = r.int(0, 2)
    if (roll === 0) loading.add(x)
    else if (roll === 1) failed.add(x)
  }

  // Kept beside a window: what only a reveal brought, and other children (some since gone).
  const kept = new Map<string, Set<string>>()
  const keep = (holder: string | null, child: string) => {
    const key = holder ?? TOP
    const set = kept.get(key)
    if (set) set.add(child)
    else kept.set(key, new Set([child]))
  }
  for (const [holder, child] of est.reveals) {
    if (!r.chance(0.5)) continue
    openWay(holder)
    keep(holder, child)
  }
  const opened = [...expanded]
  for (let i = 0; i < b.kept; i++) {
    const holder = r.chance(0.2) || opened.length === 0 ? null : r.pick(opened)
    const kids = holder == null ? est.nodes.filter((n) => !est.index.containment.parentEdgeOf.has(n.id)).map((n) => n.id) : kidsOf(holder)
    keep(holder, kids.length > 0 && r.chance(0.85) ? r.pick(kids) : `gone:kept${i}`)
  }

  for (let i = 0; i < b.stale; i++) expanded.add(`gone:${i}`)
  const order = r.shuffle([...expanded])

  const windows: Record<string, number> = {}
  for (let i = 0; i < b.windows && order.length > 0; i++) windows[r.pick(order)] = r.int(0, 400)
  if (expanded.has('wide:big') && r.chance(0.8)) windows['wide:big'] = r.int(100, 400)

  const pins: Record<string, { x: number; y: number }> = {}
  for (let i = 0; i < b.pins; i++) {
    const holder = r.chance(0.3) || opened.length === 0 ? null : r.pick(opened)
    const kids = holder == null ? [] : kidsOf(holder)
    const child = kids.length > 0 && r.chance(0.8) ? r.pick(kids) : `gone:pin${i}`
    pins[pinKey(holder, child)] = { x: r.int(0, 1500), y: r.int(0, 1500) }
  }

  const featured = new Set<string>()
  for (let i = 0, n = r.int(0, 3); i < n && est.nodes.length > 0; i++) featured.add(r.pick(est.nodes).id)

  return {
    expanded: new Set(order),
    windows,
    scope,
    ...(b.topMore ? { topMore: { hidden: r.chance(0.5) ? null : r.int(1, 5000) } } : {}),
    drawMax: b.drawMax,
    depthMax: b.depthMax,
    kept,
    loading,
    failed,
    pins,
    featured,
    density: b.density,
    idLine: b.idLine,
    direction: b.direction,
    siblingEdges: (_container, kids) => linksAmong(kids, b.seed, 8),
    flowEdges: (items) => linksAmong(items, b.seed, 40),
    seed: b.seed,
  }
}

/** The model's input for a board on an estate, as the board builds it. */
export function modelInput(est: GenEstate, board: Board, over: Partial<VisibleModelInput> = {}): VisibleModelInput {
  return {
    nodes: est.nodes,
    nodeIndex: est.index.nodes,
    containment: est.index.containment,
    expanded: board.expanded,
    windows: board.windows,
    loading: board.loading,
    failed: board.failed,
    pagerHasMore: (id) => est.pagers.get(id),
    scopeRootId: board.scope.at(-1) ?? null,
    canContain: (t) => CAN_CONTAIN[t] ?? [],
    frameWindow: WINDOW.frame,
    rowsWindow: WINDOW.rows,
    windowMax: { frame: WINDOW.frameMax, rows: WINDOW.rowsMax },
    ...(board.topMore ? { topMore: board.topMore } : {}),
    kept: board.kept,
    ...(board.drawMax != null ? { drawMax: board.drawMax } : {}),
    ...(board.depthMax != null ? { depthMax: board.depthMax } : {}),
    ...over,
  }
}
