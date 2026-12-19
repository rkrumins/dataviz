import { useEffect, useRef } from 'react'
import { create } from 'zustand'
import * as api from '@/services/versioningApiService'
import { useCanvasStore } from '@/store/canvas'
import { changeListRetry, changeListRetryDelay } from './useVersioning'

/** By the canvas's name for each container (its urn, or `gv:<id>`): `[added, modified, removed]`. */
export type InsideCounts = readonly [number, number, number]

interface ChangesInsideState {
  /** The draft (and its version) the counts are of. */
  scope: string | null
  byName: ReadonlyMap<string, InsideCounts>
  /** Whether the changes beneath one can be stepped through (`under`): false past the list's cap. */
  steppable: boolean
}

const EMPTY: ReadonlyMap<string, InsideCounts> = new Map()

/** How many of the open draft's saved changes sit beneath each loaded container: what a row the
 *  reader has not opened says it holds. Filled by {@link useChangesInside}; rows read their own. */
export const useChangesInsideStore = create<ChangesInsideState>(() => ({ scope: null, byName: EMPTY, steppable: false }))

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms))

/**
 * Keeps {@link useChangesInsideStore} for the draft open on the canvas: the server is asked about the
 * containers the canvas has loaded (a node that may hold others: its child count unknown or above
 * zero), in chunks, each once per version of the draft (`version`) — asked again when the draft moves
 * on, its counts kept until the answers replace them. While the counts are being made (503) a chunk
 * is asked again, within the change list's budget; one the server couldn't make is left unasked
 * until the canvas next loads nodes. Clears the store while not `enabled`, and asks no more once
 * the canvas closes.
 *
 * `containers`, when given, are the containers to ask about instead (the canvas's names for them):
 * a canvas that knows which it draws asks about those alone, and the store's nodes are never read.
 */
export function useChangesInside(
  wsId: string | undefined, graphId: string | null | undefined, branchId: string | null | undefined,
  { enabled, version, containers }: { enabled: boolean; version?: number | null; containers?: readonly string[] },
): void {
  const nodes = useCanvasStore((s) => (containers ? null : s.nodes))
  const scope = enabled && wsId && graphId && branchId ? `${wsId}|${graphId}|${branchId}` : null
  // The names asked about for this draft at this version.
  const asked = useRef<{ scope: string; version: unknown; names: Set<string> } | null>(null)

  useEffect(() => {
    if (!scope) {
      asked.current = null
      if (useChangesInsideStore.getState().scope !== null) {
        useChangesInsideStore.setState({ scope: null, byName: EMPTY, steppable: false })
      }
      return
    }
    if (!asked.current || asked.current.scope !== scope || asked.current.version !== version) {
      asked.current = { scope, version, names: new Set() }
      if (useChangesInsideStore.getState().scope !== scope) {
        useChangesInsideStore.setState({ scope, byName: EMPTY, steppable: false })
      }
    }
    const mine = asked.current
    const fresh: string[] = []
    if (containers) {
      for (const name of containers) if (name && !mine.names.has(name)) { mine.names.add(name); fresh.push(name) }
    } else {
      for (const n of nodes ?? []) {
        const data = n.data as { urn?: string; childCount?: number | null; metadata?: { childCount?: number | null } } | undefined
        const count = data?.childCount ?? data?.metadata?.childCount
        if (count === 0) continue
        const name = data?.urn || n.id
        if (name && !mine.names.has(name)) { mine.names.add(name); fresh.push(name) }
      }
    }
    for (let i = 0; i < fresh.length; i += api.CHANGE_STATUSES_MAX) {
      const chunk = fresh.slice(i, i + api.CHANGE_STATUSES_MAX)
      void ask(() => api.getChangesInside(wsId!, graphId!, branchId!, chunk), () => asked.current !== mine).then((res) => {
        if (asked.current !== mine || !res) return
        const prev = useChangesInsideStore.getState()
        const byName = new Map(prev.scope === scope ? prev.byName : [])
        for (const name of chunk) byName.delete(name)
        for (const [name, counts] of Object.entries(res.inside)) byName.set(name, counts)
        useChangesInsideStore.setState({ scope, byName, steppable: res.steppable })
      }, () => {
        if (asked.current === mine) for (const name of chunk) mine.names.delete(name)
      })
    }
  }, [scope, version, nodes, containers, wsId, graphId, branchId])
  // A canvas that closes asks no more, and an answer still on its way writes nothing: by then the
  // store may hold the next canvas's counts.
  useEffect(() => () => { asked.current = null }, [])
}

/** One chunk's answer, asked again while the server is still making the counts — as a change
 *  list is ({@link changeListRetry}) — unless the canvas has moved on (`gone`): then undefined. */
async function ask<T>(call: () => Promise<T>, gone: () => boolean): Promise<T | undefined> {
  const began = Date.now()
  for (let attempt = 0; ; attempt++) {
    try {
      return await call()
    } catch (err) {
      if (err && typeof err === 'object') (err as { fetchBegan?: number }).fetchBegan = began
      if (gone()) return undefined
      if (!changeListRetry(attempt, err)) throw err
      await sleep(changeListRetryDelay(attempt))
      if (gone()) return undefined
    }
  }
}
