/**
 * Lookups over the canvas store's node and edge arrays.
 *
 * A panel that needs one node used to subscribe to ALL nodes and `find` it: every store write
 * that touched `nodes` (a pulse, a hover flag, an unrelated page of children) re-rendered it and
 * re-scanned the array. Keyed by the array itself in a `WeakMap` — the store replaces the array
 * on every change — these indexes are made at most once per version and shared by every reader,
 * and a selector that returns `nodeIndexOf(s.nodes).get(id)` returns the SAME object until that
 * node changes, so its component re-renders only then. (The `lens/model-cache.ts` pattern: no
 * invalidation to get wrong, a different array is a different key.)
 *
 * Built whole for every version, they cost what is loaded on every landing. But a landing appends
 * to the arrays, and fills in nodes where they stand, so every id keeps its position from one
 * version to the next: what the indexes know — each id's position, each child's first containment
 * edge, each parent's children — is kept once for such a run of versions and grown by what each
 * version adds, and each version's index reads it only below that version's length. Making one
 * costs what the landing brought, and an index handed out never changes. The store says when it
 * made an array that way (`nodesDerived`, `edgesDerived`); any other array is indexed whole (the
 * `index.full` count).
 *
 * What a landing added can be asked too, by what follows the store from one version to the next:
 * a mark of where the arrays stood (`storeMark`, `edgesMark`), then what was touched or added since
 * (`touchedSince`, `edgesAddedSince`, and `PassingNodes` over them).
 */
import { probe } from '@/lib/probes'
import type { LineageEdge, LineageNode } from '@/store/canvas'
import { isContainmentEdgeType, normalizeEdgeType } from '@/store/schema'

/** What a run of versions of one store array knows. Each version reads it below its own length. */
interface Facts {
  /** id → its position (the last one, where an array indexed whole holds an id twice). */
  pos: Map<string, number>
  /** Nodes: a urn that is not its node's id → the first position that claimed it while nothing
   *  answered to it yet. An id answers first. */
  alias: Map<string, number>
  /** Positions that repeat an id (only an array indexed whole can hold any). */
  repeats: number
  /** The latest version: the only one the run grows from (none once it cannot grow). */
  tip: readonly unknown[] | null
  /** Edges: what each set of containment types makes of them. */
  trees: Map<string, Tree>
  /** What a mark holds of the run: nothing it would keep alive. */
  run: object
  /** Each version made from the one before, by its place in the run (`SEQ`): the positions it
   *  filled in. */
  fills: (readonly number[])[]
}

/** The loaded containment tree of a run of edge arrays, for one set of containment types. A parent
 *  holds a child once, by its first edge to it (two containment types between the same two entities
 *  are one child, as the server counts them), and an entity that holds itself is its own child but
 *  never placed by that edge. */
interface Tree {
  /** How many of the run's edges it has read. */
  read: number
  /** child → the position of the first containment edge to it from another entity. */
  first: Map<string, number>
  /** Those positions, rising: how many children a version places. */
  firstAt: number[]
  /** parent → its children in edge order — a new array whenever more arrive, so one handed out
   *  never changes — and the position of each one's edge. */
  kids: Map<string, { ids: readonly string[]; at: number[] }>
  /** child → the parents that hold it besides the one its first edge names (itself, when it holds
   *  itself): only such children are here. */
  others: Map<string, Set<string>>
}

const NODE_FACTS = new WeakMap<readonly LineageNode[], Facts>()
const EDGE_FACTS = new WeakMap<readonly LineageEdge[], Facts>()
/** Each indexed array's place in its run: 0 for the one indexed whole, one more for each made from
 *  the one before. */
const SEQ = new WeakMap<readonly unknown[], number>()
const NONE: readonly number[] = []

function placeNode(f: Facts, n: LineageNode, i: number): void {
  if (f.pos.has(n.id)) f.repeats++
  f.pos.set(n.id, i)
  const urn = n.data?.urn as string | undefined
  if (urn && urn !== n.id && !f.pos.has(urn) && !f.alias.has(urn)) f.alias.set(urn, i)
}

function placeEdge(f: Facts, e: LineageEdge, i: number): void {
  if (f.pos.has(e.id)) f.repeats++
  f.pos.set(e.id, i)
}

function factsOf<T>(known: WeakMap<readonly T[], Facts>, list: readonly T[], place: (f: Facts, x: T, i: number) => void): Facts {
  let f = known.get(list)
  if (!f) {
    if (list.length > 0) probe.count('index.full')
    f = { pos: new Map(), alias: new Map(), repeats: 0, tip: list, trees: new Map(), run: {}, fills: [] }
    for (let i = 0; i < list.length; i++) place(f, list[i], i)
    known.set(list, f)
    SEQ.set(list, 0)
  }
  return f
}

const nodeFacts = (nodes: readonly LineageNode[]) => factsOf(NODE_FACTS, nodes, placeNode)
const edgeFacts = (edges: readonly LineageEdge[]) => factsOf(EDGE_FACTS, edges, placeEdge)

/** Grow the run by what `next` holds past `start`. An id met again stops the run: what was placed
 *  for this version lies past every indexed version's length, so nothing reads it. */
function grow<T extends { id: string }>(f: Facts, next: readonly T[], start: number, place: (f: Facts, x: T, i: number) => void): boolean {
  for (let i = start; i < next.length; i++) {
    if (f.pos.has(next[i].id)) {
      f.tip = null
      return false
    }
    place(f, next[i], i)
  }
  f.tip = next
  return true
}

/**
 * The store made `next` from `from`: the same nodes where they stood — those at `replaced` filled
 * in, keeping their id and urn — and more after them. `next`'s indexes then grow from `from`'s by
 * what was added. Anything else (`from` not indexed, or grown already; an id or a urn changed; an
 * id added twice) leaves `next` to be indexed whole, as any other array.
 */
export function nodesDerived(next: readonly LineageNode[], from: readonly LineageNode[], replaced: Iterable<number> = []): void {
  const f = NODE_FACTS.get(from)
  if (!f || f.tip !== from || NODE_FACTS.has(next) || next.length < from.length) return
  const filled = [...replaced]
  for (const i of filled) if (next[i].id !== from[i].id || next[i].data?.urn !== from[i].data?.urn) return
  if (!grow(f, next, from.length, placeNode)) return
  NODE_FACTS.set(next, f)
  SEQ.set(next, f.fills.push(filled.length > 0 ? filled : NONE))
}

/** The store made `next` by adding edges after `from`'s: as `nodesDerived`. */
export function edgesDerived(next: readonly LineageEdge[], from: readonly LineageEdge[]): void {
  const f = EDGE_FACTS.get(from)
  if (!f || f.tip !== from || EDGE_FACTS.has(next) || next.length < from.length) return
  if (!grow(f, next, from.length, placeEdge)) return
  EDGE_FACTS.set(next, f)
  SEQ.set(next, f.fills.push(NONE))
}

/** Where a key stands in a version `length` long. */
function positionIn(f: Facts, key: string, length: number): number | undefined {
  const p = f.pos.get(key)
  if (p !== undefined && p < length) return p
  const a = f.alias.size > 0 ? f.alias.get(key) : undefined
  return a !== undefined && a < length ? a : undefined
}

/** How many of `rising` lie below `bound`. */
function countBelow(rising: readonly number[], bound: number): number {
  let hi = rising.length
  if (hi === 0 || rising[hi - 1] < bound) return hi
  let lo = 0
  while (lo < hi) {
    const mid = (lo + hi) >>> 1
    if (rising[mid] < bound) lo = mid + 1
    else hi = mid
  }
  return lo
}

/** A read-only map whose lookups read what a run of versions knows, and whose listing (rare) is
 *  the whole map of its own version, built on first use as it always was. */
abstract class View<K, V> implements ReadonlyMap<K, V> {
  private listed: Map<K, V> | undefined
  abstract get(key: K): V | undefined
  abstract has(key: K): boolean
  protected abstract build(): Map<K, V>
  private whole(): Map<K, V> {
    return (this.listed ??= this.build())
  }
  get size(): number {
    return this.whole().size
  }
  forEach(fn: (value: V, key: K, map: ReadonlyMap<K, V>) => void, thisArg?: unknown): void {
    this.whole().forEach((value, key) => fn.call(thisArg, value, key, this))
  }
  entries() {
    return this.whole().entries()
  }
  keys() {
    return this.whole().keys()
  }
  values() {
    return this.whole().values()
  }
  [Symbol.iterator]() {
    return this.whole()[Symbol.iterator]()
  }
}

/** id → entry in one version (nodes: and a urn that differs from its id → its node). */
class ById<T> extends View<string, T> {
  constructor(
    private readonly list: readonly T[],
    private readonly facts: Facts,
    private readonly all: (list: readonly T[]) => Map<string, T>,
  ) {
    super()
  }
  get(key: string): T | undefined {
    const i = positionIn(this.facts, key, this.list.length)
    return i === undefined ? undefined : this.list[i]
  }
  has(key: string): boolean {
    return positionIn(this.facts, key, this.list.length) !== undefined
  }
  protected build(): Map<string, T> {
    return this.all(this.list)
  }
}

/** The ids a version holds, as a set: the store's `_nodeIndex` and `_edgeIndex`. What it knows is
 *  read when first asked, so the store's write costs nothing. */
class HeldIds implements ReadonlySet<string> {
  private facts: Facts | undefined
  private listed: Set<string> | undefined
  constructor(
    private readonly list: readonly { id: string }[],
    private readonly factsOfList: () => Facts,
  ) {}
  has(id: string): boolean {
    const p = (this.facts ??= this.factsOfList()).pos.get(id)
    return p !== undefined && p < this.list.length
  }
  get size(): number {
    return this.list.length - (this.facts ??= this.factsOfList()).repeats
  }
  private whole(): Set<string> {
    return (this.listed ??= new Set(this.list.map((x) => x.id)))
  }
  forEach(fn: (value: string, value2: string, set: ReadonlySet<string>) => void, thisArg?: unknown): void {
    this.whole().forEach((id) => fn.call(thisArg, id, id, this))
  }
  entries() {
    return this.whole().entries()
  }
  keys() {
    return this.whole().keys()
  }
  values() {
    return this.whole().values()
  }
  [Symbol.iterator]() {
    return this.whole()[Symbol.iterator]()
  }
}

const HELD_NODES = new WeakMap<readonly LineageNode[], ReadonlySet<string>>()
const HELD_EDGES = new WeakMap<readonly LineageEdge[], ReadonlySet<string>>()

/** The ids of `nodes`, as a set. */
export function heldNodeIdsOf(nodes: readonly LineageNode[]): ReadonlySet<string> {
  let held = HELD_NODES.get(nodes)
  if (!held) HELD_NODES.set(nodes, (held = new HeldIds(nodes, () => nodeFacts(nodes))))
  return held
}

/** The ids of `edges`, as a set. */
export function heldEdgeIdsOf(edges: readonly LineageEdge[]): ReadonlySet<string> {
  let held = HELD_EDGES.get(edges)
  if (!held) HELD_EDGES.set(edges, (held = new HeldIds(edges, () => edgeFacts(edges))))
  return held
}

/** Where the node with this id stands in `nodes`. */
export function nodePositionOf(nodes: readonly LineageNode[], id: string): number | undefined {
  const p = nodeFacts(nodes).pos.get(id)
  return p !== undefined && p < nodes.length ? p : undefined
}

const NODE_INDEX = new WeakMap<readonly LineageNode[], ReadonlyMap<string, LineageNode>>()
const EDGE_INDEX = new WeakMap<readonly LineageEdge[], ReadonlyMap<string, LineageEdge>>()
const CONTAINMENT_INDEX = new WeakMap<readonly LineageEdge[], Map<string, ContainmentIndex>>()
/** What a containment index was made of. */
const CONTAINMENT_OF = new WeakMap<ContainmentIndex, { edges: readonly LineageEdge[]; key: string; tree: Tree }>()

/** The node index as it was always built — what listing one reads. */
function allNodes(nodes: readonly LineageNode[]): Map<string, LineageNode> {
  const built = new Map<string, LineageNode>()
  for (const n of nodes) {
    built.set(n.id, n)
    const urn = n.data?.urn as string | undefined
    if (urn && urn !== n.id && !built.has(urn)) built.set(urn, n)
  }
  return built
}

const allEdges = (edges: readonly LineageEdge[]) => new Map(edges.map((e) => [e.id, e]))

/** id → node; a node whose urn differs from its id answers to both. */
export function nodeIndexOf(nodes: readonly LineageNode[]): ReadonlyMap<string, LineageNode> {
  let index = NODE_INDEX.get(nodes)
  if (!index) {
    probe.count('index.nodes')
    index = probe.time('index.nodes', () => new ById(nodes, nodeFacts(nodes), allNodes))
    NODE_INDEX.set(nodes, index)
  }
  return index
}

/** id → edge. */
export function edgeIndexOf(edges: readonly LineageEdge[]): ReadonlyMap<string, LineageEdge> {
  let index = EDGE_INDEX.get(edges)
  if (!index) {
    index = new ById(edges, edgeFacts(edges), allEdges)
    EDGE_INDEX.set(edges, index)
  }
  return index
}

export interface ContainmentIndex {
  /** child id → the containment edge that places it. */
  parentEdgeOf: ReadonlyMap<string, LineageEdge>
  /** parent id → its loaded children's ids. */
  childrenOf: ReadonlyMap<string, readonly string[]>
}

const EMPTY_CHILDREN: readonly string[] = []

/** Read the run's edges the tree has not read yet, from a version that holds them. An edge between
 *  two entities already joined is skipped: the first one holds, so every version, reading only what
 *  lies below its length, reads what a version of its own length read whole would. */
function readTree(tree: Tree, edges: readonly LineageEdge[], containmentTypes: readonly string[]): void {
  const types = [...containmentTypes]
  const grown = new Map<string, string[]>()
  for (let i = tree.read; i < edges.length; i++) {
    const e = edges[i]
    if (!e.source || !e.target || !isContainmentEdgeType(normalizeEdgeType(e), types)) continue
    const placed = e.source === e.target ? undefined : tree.first.get(e.target)
    if (placed === undefined && e.source !== e.target) {
      tree.first.set(e.target, i)
      tree.firstAt.push(i)
    } else {
      if (placed !== undefined && edges[placed].source === e.source) continue
      let also = tree.others.get(e.target)
      if (also?.has(e.source)) continue
      if (!also) tree.others.set(e.target, (also = new Set()))
      also.add(e.source)
    }
    let kids = tree.kids.get(e.source)
    if (!kids) tree.kids.set(e.source, (kids = { ids: EMPTY_CHILDREN, at: [] }))
    kids.at.push(i)
    const more = grown.get(e.source)
    if (more) more.push(e.target)
    else grown.set(e.source, [e.target])
  }
  for (const [parent, more] of grown) {
    const kids = tree.kids.get(parent)!
    kids.ids = kids.ids.length === 0 ? more : kids.ids.concat(more)
  }
  tree.read = edges.length
}

/** child → the edge that places it, in one version: its first containment edge there from another
 *  entity. */
class ParentEdges extends View<string, LineageEdge> {
  constructor(
    private readonly edges: readonly LineageEdge[],
    private readonly tree: Tree,
  ) {
    super()
  }
  get(child: string): LineageEdge | undefined {
    const p = this.tree.first.get(child)
    return p !== undefined && p < this.edges.length ? this.edges[p] : undefined
  }
  has(child: string): boolean {
    const p = this.tree.first.get(child)
    return p !== undefined && p < this.edges.length
  }
  override get size(): number {
    return countBelow(this.tree.firstAt, this.edges.length)
  }
  protected build(): Map<string, LineageEdge> {
    const all = new Map<string, LineageEdge>()
    for (const [child, p] of this.tree.first) {
      if (p >= this.edges.length) break
      all.set(child, this.edges[p])
    }
    return all
  }
}

/** parent → its children in one version: those whose edge it holds. A parent is answered with
 *  the same array every time it is asked. */
class Children extends View<string, readonly string[]> {
  private readonly answered = new Map<string, readonly string[] | null>()
  constructor(
    private readonly length: number,
    private readonly tree: Tree,
  ) {
    super()
  }
  get(parent: string): readonly string[] | undefined {
    let held = this.answered.get(parent)
    if (held === undefined) {
      const kids = this.tree.kids.get(parent)
      const n = kids ? countBelow(kids.at, this.length) : 0
      held = !kids || n === 0 ? null : n === kids.at.length ? kids.ids : kids.ids.slice(0, n)
      this.answered.set(parent, held)
    }
    return held ?? undefined
  }
  has(parent: string): boolean {
    return this.get(parent) !== undefined
  }
  protected build(): Map<string, readonly string[]> {
    const all = new Map<string, readonly string[]>()
    for (const parent of this.tree.kids.keys()) {
      const held = this.get(parent)
      if (held) all.set(parent, held)
    }
    return all
  }
}

/** The loaded containment tree, for one set of containment edge types. */
export function containmentIndexOf(edges: readonly LineageEdge[], containmentTypes: readonly string[]): ContainmentIndex {
  const key = [...containmentTypes].map((t) => t.toUpperCase()).sort().join('|')
  let byTypes = CONTAINMENT_INDEX.get(edges)
  if (!byTypes) {
    byTypes = new Map()
    CONTAINMENT_INDEX.set(edges, byTypes)
  }
  let index = byTypes.get(key)
  if (!index) {
    probe.count('index.containment')
    index = probe.time('index.containment', () => {
      const facts = edgeFacts(edges)
      let tree = facts.trees.get(key)
      if (!tree) {
        if (edges.length > 0) probe.count('index.full')
        facts.trees.set(key, (tree = { read: 0, first: new Map(), firstAt: [], kids: new Map(), others: new Map() }))
      }
      if (tree.read < edges.length) readTree(tree, edges, containmentTypes)
      const made = { parentEdgeOf: new ParentEdges(edges, tree), childrenOf: new Children(edges.length, tree) }
      CONTAINMENT_OF.set(made, { edges, key, tree })
      return made
    })
    byTypes.set(key, index)
  }
  return index
}

/** A node's loaded children (empty when none are loaded). */
export function childrenOf(index: ContainmentIndex, id: string): readonly string[] {
  return index.childrenOf.get(id) ?? EMPTY_CHILDREN
}

/** Where an array stood in its run: what a reader keeps to ask later what was added since. It
 *  holds no array or index, so it keeps nothing alive. */
export interface Mark {
  readonly run: object
  readonly seq: number
  readonly length: number
}

/** Where `list` stands in the run `f` knows it by. */
const markOf = (f: Facts, list: readonly unknown[]): Mark => ({ run: f.run, seq: SEQ.get(list)!, length: list.length })

/** The positions filled in since `mark` to make `list` (everything from `mark.length` on was
 *  added), or null when `list` was not made from the marked array that way. */
function filledSince<T>(known: WeakMap<readonly T[], Facts>, mark: Mark, list: readonly T[]): readonly number[] | null {
  const f = known.get(list)
  const seq = SEQ.get(list)
  if (!f || f.run !== mark.run || seq === undefined || seq < mark.seq) return null
  return seq === mark.seq ? NONE : f.fills.slice(mark.seq, seq).flat()
}

/** Where `edges` stands (indexed, when it was not). */
export const edgesMark = (edges: readonly LineageEdge[]): Mark => markOf(edgeFacts(edges), edges)

/** The edges added since `mark` to make `edges`, or null when it was made some other way. */
export function edgesAddedSince(mark: Mark, edges: readonly LineageEdge[]): readonly LineageEdge[] | null {
  return filledSince(EDGE_FACTS, mark, edges) ? edges.slice(mark.length) : null
}

/** Where the nodes and a containment index's edges stood. */
export interface StoreMark {
  readonly nodes: Mark
  readonly edges: Mark
  readonly key: string
}

/** Where `nodes` (indexed, when they were not) and `containment` stand, when the containment index
 *  was made here. */
export function storeMark(nodes: readonly LineageNode[], containment: ContainmentIndex): StoreMark | null {
  const made = CONTAINMENT_OF.get(containment)
  return made ? { nodes: markOf(nodeFacts(nodes), nodes), edges: markOf(edgeFacts(made.edges), made.edges), key: made.key } : null
}

/**
 * The nodes a landing since `mark` may have changed for anything read off a node, its first
 * parent and whether that parent is loaded: the nodes it added or filled in, the children it gave a
 * first parent, and the children of the nodes it added (by id, and by a urn that differs). Null
 * when `nodes` or `containment` were made some other way, or the nodes hold an id twice — then
 * every node may have changed. An id can come more than once.
 */
export function touchedSince(mark: StoreMark, nodes: readonly LineageNode[], containment: ContainmentIndex): string[] | null {
  const made = CONTAINMENT_OF.get(containment)
  const filled = filledSince(NODE_FACTS, mark.nodes, nodes)
  if (!made || made.key !== mark.key || !filled || NODE_FACTS.get(nodes)!.repeats > 0) return null
  if (!filledSince(EDGE_FACTS, mark.edges, made.edges)) return null
  const touched: string[] = []
  const add = (ids: readonly string[]) => { for (const id of ids) touched.push(id) }
  for (const i of filled) touched.push(nodes[i].id)
  for (let i = mark.nodes.length; i < nodes.length; i++) {
    const n = nodes[i]
    touched.push(n.id)
    add(childrenOf(containment, n.id))
    const urn = n.data?.urn as string | undefined
    if (urn && urn !== n.id) add(childrenOf(containment, urn))
  }
  const { firstAt } = made.tree
  for (let k = countBelow(firstAt, mark.edges.length); k < firstAt.length && firstAt[k] < made.edges.length; k++) {
    touched.push(made.edges[firstAt[k]].target)
  }
  return touched
}

/**
 * The ids of the nodes that pass a test, kept from one call to the next: after a landing, only the
 * nodes it touched (`touchedSince`) are tested again. The test reads the node and the indexes it is
 * given with; `also` is anything else it reads, and when that changes every node is tested again.
 */
export class PassingNodes {
  private last: { mark: StoreMark; also: unknown; ids: ReadonlySet<string> } | null = null

  /** The ids that pass, and — when only what a landing touched was tested again — the previous
   *  call's ids and the ids tested again (the same set while none changed). */
  of(
    nodes: readonly LineageNode[],
    containment: ContainmentIndex,
    test: (node: LineageNode) => boolean,
    also: unknown = null,
  ): { ids: ReadonlySet<string>; since: { before: ReadonlySet<string>; touched: ReadonlySet<string> } | null } {
    const last = this.last
    const mark = storeMark(nodes, containment)
    const landed = last && mark && last.also === also ? touchedSince(last.mark, nodes, containment) : null
    let ids: ReadonlySet<string>
    let since: { before: ReadonlySet<string>; touched: ReadonlySet<string> } | null = null
    if (!last || !landed) {
      const passing = new Set<string>()
      for (const n of nodes) if (test(n)) passing.add(n.id)
      ids = passing
    } else {
      const touched = new Set(landed)
      let next: Set<string> | null = null
      for (const id of touched) {
        const at = nodePositionOf(nodes, id)
        const passes = at !== undefined && test(nodes[at])
        if (passes === last.ids.has(id)) continue
        next ??= new Set(last.ids)
        if (passes) next.add(id)
        else next.delete(id)
      }
      ids = next ?? last.ids
      since = { before: last.ids, touched }
    }
    this.last = mark ? { mark, also, ids } : null
    return { ids, since }
  }
}
