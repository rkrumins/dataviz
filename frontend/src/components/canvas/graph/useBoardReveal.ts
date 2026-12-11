/**
 * Going to any entity on the board — a search hit, the drawer's Locate, a step of the trail — loaded
 * or not, however deep, and saying where the reader landed.
 *
 * 1. Its path: as given (a search hit carries its ancestors), else walked through what is loaded
 *    when that reaches a root a page brought, else asked of the server (`getAncestors`, nearest
 *    first). Never past a cycle, at most 64 deep.
 * 2. The path, loaded in ONE store update: the entities missing along it (marked `viaReveal` — no
 *    page brought them, so no window counts them and the board draws them only where a reveal keeps
 *    them) with the containment edges between them, so nothing on it is ever drawn as a stray root;
 *    and the entity's own lineage.
 * 3. The board draws it (`goThere`): opens the way down, keeps beside each container's window the
 *    step it would not show, and brings it into view — or, short of it, the deepest step it drew.
 *
 * Warming a hit up (`prefetch`, as a search row rests under the pointer) loads its path the same
 * way, without its lineage: nothing on the board changes until the reveal is asked for. Several
 * entities to draw together (`prepare`, the Focus Lens's Show on canvas) load the same way too,
 * all of them in one store update.
 */
import { useCallback, useLayoutEffect, useRef } from 'react'

import { LANDED_NOWHERE, type RevealOutcome } from '@/hooks/useRevealSearchHit'
import { toCanvasEdge, toCanvasNode } from '@/lib/canvasNodeMapper'
import { primeLineageFor } from '@/lib/primeLineageFor'
import { containmentIndexOf, nodeIndexOf } from '@/lib/storeIndex'
import type { GraphDataProvider, GraphNode } from '@/providers/GraphDataProvider'
import { useCanvasStore, type LineageEdge, type LineageNode } from '@/store/canvas'
import type { AncestorRef } from '@/types/search'

/** The deepest path a reveal follows. */
export const REVEAL_MAX_DEPTH = 64

export interface BoardRevealDeps {
  provider: GraphDataProvider | null
  containmentTypes: readonly string[]
  lineageTypes: readonly string[]
  /** Draw it (its path loaded) and bring it into view: where the reader landed. */
  goThere: (id: string, path: readonly string[]) => Promise<RevealOutcome>
}

/** An entity to load, with the way to it (outermost first) and what the server sent of it. */
interface Target {
  urn: string
  path: readonly string[]
  sent: readonly GraphNode[]
}

export interface BoardReveal {
  /** Go to an entity; `ancestorPath`, outermost first, when the caller knows it (a search hit). */
  revealPath: (urn: string, ancestorPath?: readonly AncestorRef[]) => Promise<RevealOutcome>
  /** Load an entity's path ahead of a reveal not asked for yet. */
  prefetch: (urn: string, ancestorPath?: readonly AncestorRef[]) => Promise<void>
  /** Load entities, the way to each and their lineage in one store update, without going there:
   *  the path of each that came — for the board to draw them together. */
  prepare: (urns: readonly string[]) => Promise<Map<string, string[]>>
  /** Load some of a container's children a search found (as the search sent them) with the
   *  containment edges placing them in it — one store update — for the board to keep. */
  loadChildrenFound: (container: string, found: readonly GraphNode[]) => Promise<void>
}

/** The containers above an entity as loaded, outermost first — when the walk ends at a root a page
 *  brought (else the store does not know the whole way, and null). */
export function loadedPath(urn: string, containmentTypes: readonly string[]): string[] | null {
  const { nodes, edges } = useCanvasStore.getState()
  const held = nodeIndexOf(nodes)
  if (!held.has(urn)) return null
  const parents = containmentIndexOf(edges, containmentTypes).parentEdgeOf
  const up: string[] = []
  const seen = new Set([urn])
  let top = urn
  for (let p = parents.get(urn)?.source; p && !seen.has(p) && up.length < REVEAL_MAX_DEPTH; p = parents.get(p)?.source) {
    if (!held.has(p)) return null
    seen.add(p)
    up.unshift(p)
    top = p
  }
  return held.get(top)?.data?.viaReveal ? null : up
}

/** Whether the store holds an entity, every container on its path, and the containment edge of each
 *  step down it — nothing for a reveal to load but lineage. */
export function pathHeld(urn: string, path: readonly string[], containmentTypes: readonly string[]): boolean {
  const { nodes, edges } = useCanvasStore.getState()
  const held = nodeIndexOf(nodes)
  const all = [...path, urn]
  if (!all.every((u) => held.has(u))) return false
  const index = containmentIndexOf(edges, containmentTypes)
  for (let i = 1; i < all.length; i++) {
    if (index.parentEdgeOf.get(all[i])?.source === all[i - 1]) continue
    if (!(index.childrenOf.get(all[i - 1]) ?? []).includes(all[i])) return false
  }
  return true
}

/** A path as given or as the server answered: each once, never the entity itself, at most 64. */
function cleanPath(urn: string, path: readonly string[]): string[] {
  const seen = new Set([urn])
  const out: string[] = []
  for (const u of path) {
    if (!u || seen.has(u)) continue
    seen.add(u)
    out.push(u)
  }
  return out.slice(-REVEAL_MAX_DEPTH)
}

export function useBoardReveal({ provider, containmentTypes, lineageTypes, goThere }: BoardRevealDeps): BoardReveal {
  // What the callbacks read when they run (their identities stay put across renders).
  const deps = useRef({ provider, containmentTypes, lineageTypes, goThere })
  useLayoutEffect(() => { deps.current = { provider, containmentTypes, lineageTypes, goThere } })

  /** The containers above an entity, outermost first, with whatever the server sent of them. */
  const pathOf = useCallback(async (urn: string, given?: readonly AncestorRef[]): Promise<{ path: string[]; sent: GraphNode[] }> => {
    const { provider: p, containmentTypes: types } = deps.current
    if (given && given.length > 0) return { path: cleanPath(urn, given.map((a) => a.urn)), sent: [] }
    const loaded = loadedPath(urn, types)
    if (loaded) return { path: loaded, sent: [] }
    if (!p) return { path: [], sent: [] }
    try {
      // Nearest first.
      const ancestors = await p.getAncestors(urn)
      return { path: cleanPath(urn, ancestors.map((a) => a.urn).reverse()), sent: ancestors }
    } catch (e) {
      console.warn('[board reveal] ancestors failed for', urn, e)
      return { path: [], sent: [] }
    }
  }, [])

  /** Load the entities missing along each path and the containment edges between them — and, for a
   *  reveal, the entities' lineage — in one store update. */
  const load = useCallback(async (targets: readonly Target[], withLineage: boolean) => {
    const { provider: p, containmentTypes: types, lineageTypes: lineage } = deps.current
    if (!p || targets.length === 0) return
    const all = [...new Set(targets.flatMap((t) => [...t.path, t.urn]))]
    const held = useCanvasStore.getState()._nodeIndex
    const given = new Map(targets.flatMap((t) => t.sent.map((n) => [n.urn, n] as const)))
    const missing = all.filter((u) => !held.has(u) && !given.has(u))
    // The edges on every reveal whose path is not whole in the store — a path whose entities came
    // with an earlier reveal that lost its edges gets them back.
    const needEdges = targets.some((t) => t.path.length > 0 && !pathHeld(t.urn, t.path, types))
    const [fetched, between, flows] = await Promise.allSettled([
      missing.length > 0 ? p.getNodes({ urns: missing, limit: missing.length }) : Promise.resolve([] as GraphNode[]),
      needEdges ? p.getEdgesBetween(all, types.length > 0 ? [...types] : undefined) : Promise.resolve([]),
      withLineage ? primeLineageFor(p, targets.map((t) => t.urn), lineage, types) : Promise.resolve(null),
    ])
    const store = useCanvasStore.getState()
    const nodes: LineageNode[] = []
    const add = (n: GraphNode) => {
      if (store._nodeIndex.has(n.urn) || !all.includes(n.urn)) return
      const node = toCanvasNode(n)
      nodes.push({ ...node, data: { ...node.data, viaReveal: true } })
    }
    given.forEach(add)
    if (fetched.status === 'fulfilled') fetched.value.forEach(add)
    else console.warn('[board reveal] path entities failed for', targets.map((t) => t.urn), fetched.reason)
    const edges: LineageEdge[] = []
    // One by one: an answer can hold more than a spread takes.
    if (between.status === 'fulfilled') {
      for (const e of between.value) edges.push(toCanvasEdge(e))
    } else store.noteEdgeFetchFailure(between.reason instanceof Error ? between.reason.message : undefined)
    if (flows.status === 'fulfilled' && flows.value) {
      for (const e of flows.value.edges) edges.push(e)
    }
    if (nodes.length > 0 || edges.length > 0) store.addGraph(nodes, edges)
    if (flows.status === 'fulfilled' && flows.value) store.markLineagePartial(flows.value.partial)
  }, [])

  const revealPath = useCallback(async (urn: string, ancestorPath?: readonly AncestorRef[]): Promise<RevealOutcome> => {
    const { path, sent } = await pathOf(urn, ancestorPath)
    await load([{ urn, path, sent }], true)
    const held = useCanvasStore.getState()._nodeIndex
    if (held.has(urn)) return deps.current.goThere(urn, path)
    // The entity itself never came: as far down its path as the board can go.
    for (let i = path.length - 1; i >= 0; i--) {
      if (!held.has(path[i])) continue
      const landed = await deps.current.goThere(path[i], path.slice(0, i))
      return landed.urn ? { ...landed, landedOn: 'ancestor' } : landed
    }
    return LANDED_NOWHERE
  }, [pathOf, load])

  const prefetch = useCallback(async (urn: string, ancestorPath?: readonly AncestorRef[]) => {
    const types = deps.current.containmentTypes
    // Nothing to warm: the whole way is held already.
    if (ancestorPath && ancestorPath.length > 0 ? pathHeld(urn, cleanPath(urn, ancestorPath.map((a) => a.urn)), types) : loadedPath(urn, types)) return
    const { path, sent } = await pathOf(urn, ancestorPath)
    await load([{ urn, path, sent }], false)
  }, [pathOf, load])

  const prepare = useCallback(async (urns: readonly string[]) => {
    const targets = await Promise.all(urns.map(async (urn) => ({ urn, ...(await pathOf(urn)) })))
    await load(targets, true)
    const held = useCanvasStore.getState()._nodeIndex
    return new Map(targets.filter((t) => held.has(t.urn)).map((t) => [t.urn, t.path]))
  }, [pathOf, load])

  const loadChildrenFound = useCallback(async (container: string, found: readonly GraphNode[]) => {
    const { provider: p, containmentTypes: types } = deps.current
    if (!p || found.length === 0) return
    const urns = [container, ...found.map((n) => n.urn)]
    let edges: LineageEdge[] = []
    try {
      edges = (await p.getEdgesBetween(urns, types.length > 0 ? [...types] : undefined)).map((e) => toCanvasEdge(e))
    } catch (e) {
      useCanvasStore.getState().noteEdgeFetchFailure(e instanceof Error ? e.message : undefined)
    }
    const store = useCanvasStore.getState()
    const nodes = found.filter((n) => !store._nodeIndex.has(n.urn)).map((n) => {
      const node = toCanvasNode(n)
      return { ...node, data: { ...node.data, viaReveal: true } }
    })
    if (nodes.length > 0 || edges.length > 0) store.addGraph(nodes, edges)
  }, [])

  return { revealPath, prefetch, prepare, loadChildrenFound }
}
