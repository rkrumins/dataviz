/**
 * The Graph harness's search server: `searchAdvanced` over a generated estate, by name — by its
 * words, contains, starts with, ends with or is exactly, as the box asks — over the whole estate or inside one
 * container (`descendantOf`), each hit with its ancestors (root first) and the `ancestor` facet the
 * board badges containers with.
 *
 * A generated estate is never held whole, so the search walks a bounded part of it, breadth first
 * from the top (or from the container searched inside): at most `budget` entities. Its counts are
 * what that walk found, and `truncated` says when it stopped early — as the live engine's scan does
 * when it runs out of time.
 */
import { wordsMatcher } from '@/lib/nameWords'
import type { GraphNode } from '@/providers/GraphDataProvider'
import type { SearchQuery, SearchResultPage } from '@/types/search'
import type { EstateModel } from './graphFixtures'

interface TextAsk { value: string; match: string }

/** The text condition and the containers it is clamped inside (how deep below them), wherever the
 *  predicate nests them. */
function readPredicate(p: unknown, out: { text: TextAsk | null; inside: string[]; depth: number } = { text: null, inside: [], depth: Infinity }) {
  if (!p || typeof p !== 'object') return out
  const node = p as { kind?: string; value?: unknown; match?: unknown; urns?: unknown; maxDepth?: unknown; children?: unknown[] }
  if (node.kind === 'text' && typeof node.value === 'string') out.text ??= { value: node.value, match: String(node.match ?? 'substring') }
  if (node.kind === 'descendantOf' && Array.isArray(node.urns)) {
    out.inside.push(...node.urns.filter((u): u is string => typeof u === 'string'))
    if (typeof node.maxDepth === 'number') out.depth = node.maxDepth
  }
  for (const child of node.children ?? []) readPredicate(child, out)
  return out
}

function matcher({ value, match }: TextAsk): (name: string) => boolean {
  const needle = value.trim().toLowerCase()
  switch (match) {
    // A search by words, as the server answers it on a graph whose names are kept as words.
    case 'fulltext': return wordsMatcher(value)
    case 'prefix': return (name) => name.toLowerCase().startsWith(needle)
    case 'suffix': return (name) => name.toLowerCase().endsWith(needle)
    case 'exact': return (name) => name.toLowerCase() === needle
    default: return (name) => name.toLowerCase().includes(needle)
  }
}

export function estateSearch(model: EstateModel, budget = 60_000) {
  const ancestorsOf = (urn: string): string[] => {
    const up: string[] = []
    const seen = new Set([urn])
    for (let p = model.parentOf(urn); p && !seen.has(p); p = model.parentOf(p)) {
      seen.add(p)
      up.unshift(p)
    }
    return up
  }
  const ref = (urn: string) => {
    const n = model.nodeOf(urn) as GraphNode
    return { urn, displayName: n.displayName ?? urn, entityType: n.entityType }
  }

  return async function searchAdvanced(query: SearchQuery): Promise<SearchResultPage> {
    const started = performance.now()
    const { text, inside, depth } = readPredicate(query.predicate)
    const hits: Array<{ node: GraphNode; ancestorPath: ReturnType<typeof ref>[]; highlights: [] }> = []
    const facet = new Map<string, { count: number; types: Map<string, number> }>()
    const limit = query.options?.pageSize ?? 50
    let total = 0
    let truncated = false
    if (text && text.value.trim()) {
      const matches = matcher(text)
      const queue = inside.length > 0 ? inside.flatMap((u) => model.childrenOf(u)) : model.topLevel()
      // Inside a container, how far below it each entity sits (its children are 1).
      const below = new Map<string, number>(inside.length > 0 ? queue.map((u) => [u, 1]) : [])
      let visited = 0
      let slice = performance.now()
      for (let i = 0; i < queue.length; i++) {
        if (visited++ >= budget) { truncated = true; break }
        // In the page, not on a server: the walk gives the page its turn every 30 ms.
        if (performance.now() - slice > 30) {
          await new Promise((r) => setTimeout(r, 0))
          slice = performance.now()
        }
        const urn = queue[i]
        const level = below.get(urn) ?? 0
        // No deeper than the walk can reach (or the search asks): what it will never visit is never listed.
        if (queue.length < budget && level < depth) {
          for (const kid of model.childrenOf(urn)) {
            queue.push(kid)
            if (inside.length > 0) below.set(kid, level + 1)
          }
        }
        if (!matches(model.nameOf(urn))) continue
        total++
        const up = ancestorsOf(urn)
        const node = model.nodeOf(urn)
        if (hits.length < limit) hits.push({ node, ancestorPath: up.map(ref), highlights: [] })
        for (const a of up) {
          const bucket = facet.get(a) ?? { count: 0, types: new Map<string, number>() }
          bucket.count++
          bucket.types.set(node.entityType, (bucket.types.get(node.entityType) ?? 0) + 1)
          facet.set(a, bucket)
        }
      }
    }
    const aggregates = (query.options?.aggregations ?? []).map((spec) => (spec.by !== 'ancestor' ? [] : [...facet].map(([urn, b]) => {
      const r = ref(urn)
      return {
        ancestorUrn: urn, ancestorDisplayName: r.displayName, ancestorEntityType: r.entityType,
        ancestorDepthFromScopeRoot: ancestorsOf(urn).length, matchCount: b.count,
        typeCounts: Object.fromEntries(b.types),
      }
    })))
    return {
      hits, aggregates, truncated, candidateCount: total, totalCount: total, status: 'complete',
      deadlineExceeded: false, elapsedMs: Math.round(performance.now() - started), cacheHit: false,
    } as unknown as SearchResultPage
  }
}
