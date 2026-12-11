import { useEffect, useMemo, useRef, useState } from 'react'
import * as api from '@/services/versioningApiService'
import { useCanvasStore } from '@/store/canvas'

/**
 * What a draft too large to list did to the nodes the canvas has loaded — shaped like its change
 * index (`truncated`), so `fromChangeIndex` rings them as it rings a listed draft's. Its index holds
 * no entries past `GRAPHVER_CHANGE_LIST_MAX`, so the server is asked about the nodes loaded instead,
 * in chunks, about each node once; a draft that moved on (`version`) is asked about again, its rings
 * kept until the answers replace them. A node that failed to be asked about is asked again when the
 * canvas next loads nodes. Null while not `enabled`.
 */
export function useVisibleChangeStatuses(
  wsId: string | undefined, graphId: string | null | undefined, branchId: string | null | undefined,
  { enabled, version }: { enabled: boolean; version?: number | null },
): api.ChangeListIndex | null {
  const nodes = useCanvasStore((s) => s.nodes)
  const scope = enabled && wsId && graphId && branchId ? `${wsId}|${graphId}|${branchId}` : null
  // By the canvas's name for each node (its urn, or gv:<id>): what the draft did to it. Absent:
  // unchanged, or not asked about yet.
  const [found, setFound] = useState<{ scope: string; byName: ReadonlyMap<string, api.ChangeIndexEntry> } | null>(null)
  // The names asked about for this draft at this version.
  const asked = useRef<{ scope: string | null; version: unknown; names: Set<string> }>(
    { scope: null, version: null, names: new Set() })

  useEffect(() => {
    if (!scope) return
    if (asked.current.scope !== scope || asked.current.version !== version) {
      asked.current = { scope, version, names: new Set() }
    }
    const round = asked.current
    const fresh: string[] = []
    for (const n of nodes) {
      const name = n.data?.urn || n.id
      if (name && !round.names.has(name)) { round.names.add(name); fresh.push(name) }
    }
    for (let i = 0; i < fresh.length; i += api.CHANGE_STATUSES_MAX) {
      const chunk = fresh.slice(i, i + api.CHANGE_STATUSES_MAX)
      api.getChangeStatuses(wsId!, graphId!, branchId!, chunk).then((res) => {
        if (asked.current !== round) return
        setFound((prev) => {
          const byName = new Map(prev?.scope === scope ? prev.byName : [])
          for (const name of chunk) byName.delete(name)
          for (const e of res.entries) byName.set(e[1] === 'n' ? e[4] ?? e[0] : e[0], e)
          return { scope, byName }
        })
      }, () => {
        if (asked.current === round) for (const name of chunk) round.names.delete(name)
      })
    }
  }, [scope, version, nodes, wsId, graphId, branchId])

  return useMemo(() => {
    if (!scope) return null
    const entries = found?.scope === scope ? [...found.byName.values()] : []
    return { origin: { branchId }, entries, total: entries.length, truncated: true }
  }, [scope, found, branchId])
}
