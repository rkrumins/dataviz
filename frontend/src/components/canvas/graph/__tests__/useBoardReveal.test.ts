/**
 * Going to any entity on the board: its path as given, else as loaded (when that reaches a root a
 * page brought), else asked of the server; the missing entities on it and the containment edges
 * between them landed in ONE store update, with the entity's lineage; short of the entity, the
 * deepest step that came. Warming a hit up loads the same path, without lineage, and nothing at all
 * when the path is held already.
 */
import { act, renderHook } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('@/lib/queryClient', () => ({ getQueryClient: () => ({}) }))

import { useCanvasStore, type LineageEdge, type LineageNode } from '@/store/canvas'
import type { GraphDataProvider, GraphEdge, GraphNode } from '@/providers/GraphDataProvider'
import { loadedPath, pathHeld, useBoardReveal } from '../useBoardReveal'

const gn = (urn: string): GraphNode => ({ urn, entityType: 'container', displayName: urn.toUpperCase(), properties: {} }) as GraphNode
const ln = (id: string, extra: Record<string, unknown> = {}): LineageNode =>
  ({ id, position: { x: 0, y: 0 }, data: { label: id, urn: id, type: 'container', ...extra } }) as LineageNode
const ce = (s: string, t: string): LineageEdge => ({ id: `c:${s}>${t}`, source: s, target: t, data: { edgeType: 'CONTAINS' } }) as LineageEdge
const ge = (s: string, t: string, type = 'CONTAINS'): GraphEdge =>
  ({ id: `${type}:${s}>${t}`, sourceUrn: s, targetUrn: t, edgeType: type }) as unknown as GraphEdge

/** a ⊃ b ⊃ c ⊃ hit on the server; the server's lineage: hit → sink. */
const PARENT: Record<string, string> = { b: 'a', c: 'b', hit: 'c' }
function provider() {
  return {
    getAncestors: vi.fn(async (urn: string) => {
      const out: GraphNode[] = []
      for (let p = PARENT[urn]; p; p = PARENT[p]) out.push(gn(p))
      return out
    }),
    getNodes: vi.fn(async (q: { urns?: string[] }) => (q.urns ?? []).map(gn)),
    getEdgesBetween: vi.fn(async (urns: string[]) =>
      urns.filter((u) => PARENT[u] && urns.includes(PARENT[u])).map((u) => ge(PARENT[u], u))),
    getEdges: vi.fn(async (q: { sourceUrns?: string[] }) => (q.sourceUrns?.includes('hit') ? [ge('hit', 'sink', 'FLOWS_TO')] : [])),
  }
}

function mountHook(p: ReturnType<typeof provider>, goThere = vi.fn(async (id: string) => ({ landedOn: 'hit' as const, urn: id, displayName: id }))) {
  const { result } = renderHook(() => useBoardReveal({
    provider: p as unknown as GraphDataProvider, containmentTypes: ['CONTAINS'], lineageTypes: ['FLOWS_TO'], goThere,
  }))
  return { reveal: result.current, goThere }
}

beforeEach(() => {
  useCanvasStore.setState({ nodes: [], edges: [], _nodeIndex: new Set(), _edgeIndex: new Set() } as never)
})

describe('the path a reveal follows', () => {
  it('is the store’s own when it reaches a root a page brought — cycle-safe — and none otherwise', () => {
    useCanvasStore.getState().addGraph([ln('a'), ln('b'), ln('c')], [ce('a', 'b'), ce('b', 'c')])
    expect(loadedPath('c', ['CONTAINS'])).toEqual(['a', 'b'])
    expect(loadedPath('nope', ['CONTAINS'])).toBeNull()
    // The top came with a reveal: whatever is above it is not known.
    useCanvasStore.setState({ nodes: [], edges: [], _nodeIndex: new Set(), _edgeIndex: new Set() } as never)
    useCanvasStore.getState().addGraph([ln('b', { viaReveal: true }), ln('c')], [ce('b', 'c')])
    expect(loadedPath('c', ['CONTAINS'])).toBeNull()
    // A loop ends the walk.
    useCanvasStore.setState({ nodes: [], edges: [], _nodeIndex: new Set(), _edgeIndex: new Set() } as never)
    useCanvasStore.getState().addGraph([ln('x'), ln('y')], [ce('x', 'y'), ce('y', 'x')])
    expect(loadedPath('y', ['CONTAINS'])).toEqual(['x'])
  })

  it('is held when every step and the edge into it are', () => {
    useCanvasStore.getState().addGraph([ln('a'), ln('b'), ln('c')], [ce('a', 'b')])
    expect(pathHeld('b', ['a'], ['CONTAINS'])).toBe(true)
    expect(pathHeld('c', ['a', 'b'], ['CONTAINS'])).toBe(false)
  })
})

describe('going to an entity', () => {
  it('asks the server for a path nothing loaded knows, and lands it, its edges and its lineage in one update', async () => {
    const p = provider()
    const { reveal, goThere } = mountHook(p)
    const writes = vi.fn()
    const unsubscribe = useCanvasStore.subscribe((s, prev) => { if (s.nodes !== prev.nodes || s.edges !== prev.edges) writes() })
    let outcome
    await act(async () => { outcome = await reveal.revealPath('hit') })
    unsubscribe()
    expect(p.getAncestors).toHaveBeenCalledWith('hit')
    expect(writes).toHaveBeenCalledTimes(1)
    const { nodes, edges } = useCanvasStore.getState()
    expect(nodes.map((n) => n.id).sort()).toEqual(['a', 'b', 'c', 'hit'])
    expect(nodes.every((n) => n.data.viaReveal)).toBe(true)
    expect(edges.map((e) => `${e.source}>${e.target}`).sort()).toEqual(['a>b', 'b>c', 'c>hit', 'hit>sink'])
    expect(goThere).toHaveBeenCalledWith('hit', ['a', 'b', 'c'])
    expect(outcome).toEqual({ landedOn: 'hit', urn: 'hit', displayName: 'hit' })
  })

  it('takes a search hit’s path as given, and fetches only what is missing on it', async () => {
    useCanvasStore.getState().addGraph([ln('a')], [])
    const p = provider()
    const { reveal, goThere } = mountHook(p)
    await act(async () => {
      await reveal.revealPath('hit', ['a', 'b', 'c', 'hit'].slice(0, 3).map((urn) => ({ urn, displayName: urn, entityType: 'container' })))
    })
    expect(p.getAncestors).not.toHaveBeenCalled()
    expect(p.getNodes).toHaveBeenCalledWith({ urns: ['b', 'c', 'hit'], limit: 3 })
    expect(goThere).toHaveBeenCalledWith('hit', ['a', 'b', 'c'])
    // What a page brought stays a page's.
    expect(useCanvasStore.getState().nodes.find((n) => n.id === 'a')!.data.viaReveal).toBeUndefined()
  })

  it('lands on the deepest step that came when the entity itself never does', async () => {
    const p = provider()
    p.getNodes.mockImplementation(async (q: { urns?: string[] }) => (q.urns ?? []).filter((u) => u !== 'hit').map(gn))
    const goThere = vi.fn(async (id: string) => ({ landedOn: 'hit' as const, urn: id, displayName: id }))
    const { reveal } = mountHook(p, goThere)
    let outcome
    await act(async () => {
      outcome = await reveal.revealPath('hit', ['a', 'b', 'c'].map((urn) => ({ urn, displayName: urn, entityType: 'container' })))
    })
    expect(goThere).toHaveBeenCalledWith('c', ['a', 'b'])
    expect(outcome).toEqual({ landedOn: 'ancestor', urn: 'c', displayName: 'c' })
  })
})

describe('warming a hit up', () => {
  it('loads its path without its lineage — and asks nothing once the path is held', async () => {
    const p = provider()
    const { reveal } = mountHook(p)
    const path = ['a', 'b', 'c'].map((urn) => ({ urn, displayName: urn, entityType: 'container' }))
    await act(async () => { await reveal.prefetch('hit', path) })
    expect(p.getEdges).not.toHaveBeenCalled()
    expect(useCanvasStore.getState().nodes).toHaveLength(4)
    const asked = p.getNodes.mock.calls.length + p.getEdgesBetween.mock.calls.length
    await act(async () => { await reveal.prefetch('hit', path) })
    expect(p.getNodes.mock.calls.length + p.getEdgesBetween.mock.calls.length).toBe(asked)
  })
})

describe('a reveal answered by the hundred thousand', () => {
  it('lands every edge the server sends between the path’s entities', async () => {
    const p = provider()
    const plenty = Array.from({ length: 200_000 }, (_, i) => ge('a', 'c', `LINK_${i}`))
    const between = p.getEdgesBetween.getMockImplementation()!
    p.getEdgesBetween.mockImplementation(async (urns: string[]) => [...await between(urns), ...plenty])
    const { reveal, goThere } = mountHook(p)
    let outcome
    await act(async () => { outcome = await reveal.revealPath('hit') })
    expect(outcome).toEqual({ landedOn: 'hit', urn: 'hit', displayName: 'hit' })
    expect(goThere).toHaveBeenCalledWith('hit', ['a', 'b', 'c'])
    expect(useCanvasStore.getState().edges).toHaveLength(200_000 + 4)
  })
})
