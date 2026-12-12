/**
 * usePlacementAncestry — where entities sit in the DATA (their ancestors), for saying so wherever a
 * view places them: the canvas's "Placed · Part of …" (only the part above what it has loaded) and
 * the View Wizard's assigned rows (the whole path). One lookup, shared.
 *
 * One cache per data source, for the session: an entity asked once — by a hovered line, a drawer,
 * a list row — is not asked again when another asks, or when the row remounts. What every caller
 * asks within one render is sent together. Cleared when a save changes the graph (`forgetAncestry`).
 *
 * Batched: the containment-chain endpoint answers up to 500 entities per request; where a reader
 * cannot (it is feature-gated, or an older reader), each entity is asked alone — capped in number
 * and concurrency, so a view with thousands of placements never floods the server. Names come in
 * batches too. Returns urn → its ancestors, ROOT FIRST ([] = a root). An absent urn is UNKNOWN (not
 * answered yet, or the reader could not answer) — callers show "…", never a wrong path. Outside a
 * graph provider nothing is asked, and every urn stays unknown.
 *
 * `useAncestry` also says which entities the data source answered for without a chain: null — it
 * isn't in the graph now (deleted), or the walk gave up on it. Say nothing of where it sits, rather
 * than "…" for ever; it is asked again when a caller next mounts.
 */
import { useEffect, useMemo, useSyncExternalStore } from 'react'

import { useGraphProviderIfAvailable } from '@/providers/GraphProviderContext'
import type { GraphDataProvider } from '@/providers/GraphDataProvider'
import type { AncestorRef } from '@/types/search'

const CHAIN_CHUNK = 500
const NAME_CHUNK = 200
/** Without the batched endpoint: at most this many entities asked one by one, this many at a time. */
const SINGLE_CAP = 200
const SINGLE_CONCURRENCY = 6

type Answer = readonly AncestorRef[] | null

/** One data source's answers, and what is being asked of it. */
interface Cache {
  known: Map<string, Answer>
  asked: Set<string>
  pending: Set<string>
  scheduled: boolean
  noBatch: boolean
  /** Bumped on every answer — the snapshot callers re-read on. */
  version: number
  listeners: Set<() => void>
  /** A save forgot it: answers still on their way are dropped. */
  forgotten: boolean
}

let caches = new WeakMap<object, Cache>()
/** Every cache in use, so a save can clear them all (a WeakMap can't be walked). */
const live = new Set<Cache>()

function cacheFor(provider: object): Cache {
  let cache = caches.get(provider)
  if (!cache) {
    cache = { known: new Map(), asked: new Set(), pending: new Set(), scheduled: false, noBatch: false, version: 0, listeners: new Set(), forgotten: false }
    caches.set(provider, cache)
    live.add(cache)
  }
  return cache
}

/** The graph changed (a save landed): every answer may be stale. Callers showing paths move to a
 *  fresh cache and ask again. */
export function forgetAncestry(): void {
  caches = new WeakMap()
  const old = [...live]
  live.clear()
  for (const cache of old) {
    cache.forgotten = true
    cache.version += 1
    cache.listeners.forEach((l) => l())
  }
}

function publish(cache: Cache, entries: Array<[string, Answer]>) {
  if (entries.length === 0 || cache.forgotten) return
  entries.forEach(([urn, answer]) => cache.known.set(urn, answer))
  cache.version += 1
  cache.listeners.forEach((l) => l())
}

function ask(provider: GraphDataProvider, cache: Cache, urns: readonly string[]) {
  urns.forEach((u) => { if (!cache.asked.has(u)) { cache.asked.add(u); cache.pending.add(u) } })
  if (cache.scheduled || cache.pending.size === 0) return
  cache.scheduled = true
  // Everything asked within this render goes in one batch.
  queueMicrotask(() => {
    cache.scheduled = false
    const wanted = [...cache.pending]
    cache.pending.clear()
    if (wanted.length > 0) void lookUp(provider, cache, wanted)
  })
}

async function lookUp(provider: GraphDataProvider, cache: Cache, wanted: string[]) {
  const forget = (list: string[]) => list.forEach((u) => cache.asked.delete(u))
  // 1. Batched chains (URNs, parent first), then the ancestors' names in batches.
  if (!cache.noBatch && typeof provider.getAncestorChains === 'function') {
    try {
      for (let i = 0; i < wanted.length; i += CHAIN_CHUNK) {
        const chunk = wanted.slice(i, i + CHAIN_CHUNK)
        const chains = await provider.getAncestorChains(chunk)
        const names = [...new Set(Object.values(chains).flat())]
        const byUrn = new Map<string, { displayName: string; entityType: string }>()
        for (let j = 0; j < names.length; j += NAME_CHUNK) {
          const part = names.slice(j, j + NAME_CHUNK)
          const nodes = await provider.getNodes({ urns: part, limit: part.length } as never)
          nodes.forEach((n) => byUrn.set(n.urn, n))
        }
        forget(chunk.filter((u) => !(u in chains)))                // not held, or not answered: ask again later
        publish(cache, chunk.map((urn): [string, Answer] => {
          const chain = chains[urn]
          if (!chain) return [urn, null]
          return [urn, [...chain].reverse().map((a) => ({
            urn: a, displayName: byUrn.get(a)?.displayName ?? a, entityType: byUrn.get(a)?.entityType ?? '',
          }) as AncestorRef)]
        }))
      }
      return
    } catch {
      cache.noBatch = true                                         // this reader can't batch: one by one
    }
  }
  // 2. One by one — capped, a few at a time.
  const single = wanted.filter((u) => !cache.known.has(u)).slice(0, SINGLE_CAP)
  forget(wanted.filter((u) => !cache.known.has(u)).slice(SINGLE_CAP))
  let next = 0
  const worker = async () => {
    while (next < single.length) {
      const urn = single[next++]
      try {
        const ancestors = await provider.getAncestors(urn)         // parent first, root last
        publish(cache, [[urn, [...ancestors].reverse().map((n) => ({
          urn: n.urn, displayName: n.displayName, entityType: n.entityType,
        }) as AncestorRef)]])
      } catch {
        forget([urn])
      }
    }
  }
  await Promise.all(Array.from({ length: Math.min(SINGLE_CONCURRENCY, single.length) }, worker))
}

const NOTHING = () => () => {}

/** Where each of `urns` sits: its ancestors (root first), null where the data source doesn't hold
 *  it, absent while unknown. Only the urns asked for. */
export function useAncestry(urns: readonly string[]): ReadonlyMap<string, Answer> {
  const provider = useGraphProviderIfAvailable()
  const cache = provider ? cacheFor(provider) : null
  const version = useSyncExternalStore(
    cache ? (l: () => void) => { cache.listeners.add(l); return () => { cache.listeners.delete(l) } } : NOTHING,
    () => (cache ? cache.version : 0),
  )
  const key = [...urns].sort().join('|')

  useEffect(() => {
    if (!provider || !cache) return
    ask(provider, cache, urns.filter((u) => !u.startsWith('logical:')))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [provider, cache, key])

  return useMemo(() => {
    const out = new Map<string, Answer>()
    for (const u of urns) {
      // Nothing to ask (no data source here, or an id the graph doesn't hold): no path, not "…".
      if (!cache || u.startsWith('logical:')) out.set(u, null)
      else if (cache.known.has(u)) out.set(u, cache.known.get(u)!)
    }
    return out
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cache, key, version])
}

export function usePlacementAncestry(urns: readonly string[]): ReadonlyMap<string, readonly AncestorRef[]> {
  const known = useAncestry(urns)
  return useMemo(() => {
    const out = new Map<string, readonly AncestorRef[]>()
    known.forEach((path, urn) => { if (path) out.set(urn, path) })
    return out
  }, [known])
}
