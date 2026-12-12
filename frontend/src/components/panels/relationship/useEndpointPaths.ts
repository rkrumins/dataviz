/**
 * Where each end of a relationship sits in the data: its ancestors, ROOT FIRST ([] = top level).
 *
 * A saved entity's are asked of the data source (usePlacementAncestry: batched, draft-aware through
 * the provider). One still staged — a temp urn no server knows — climbs the canvas's own containment
 * links to its first saved ancestor, whose path the data source gives. An absent id is not known
 * yet: show "…", never a wrong path. null: the data source doesn't hold it now (deleted) — say
 * nothing of where it sits. Pass a memoised `ids` array.
 *
 * Where the reader has turned paths off (Display › Relationships; `where` names which switch), nothing
 * is asked and every end is null: each surface leaves its path out.
 */
import { useMemo } from 'react'
import { useCanvasStore, type LineageEdge, type LineageNode } from '@/store/canvas'
import { usePersonaStore } from '@/store/persona'
import { isContainmentEdgeType, normalizeEdgeType } from '@/store/schema'
import { useViewContainmentEdgeTypes } from '@/hooks/useViewSchema'
import { useAncestry } from '@/hooks/usePlacementAncestry'
import { useEndPathsShown } from '@/hooks/useEndPathsShown'
import { resolveEntityName } from '@/lib/entityDisplayName'
import { isTempUrn } from '@/components/canvas/context-view/assignmentMutations'
import type { AncestorRef } from '@/types/search'

/** End id → its ancestors (root first), null where it isn't in the graph now; absent while unknown. */
export type EndPaths = ReadonlyMap<string, readonly AncestorRef[] | null>

const NO_EDGES: LineageEdge[] = []
const NO_IDS: string[] = []
const NO_NODES: LineageNode[] = []

/** A staged end's climb: the staged ancestors above it (root first), and the saved one they hang
 *  from — null when the climb reached the top. */
interface Climb { saved: string | null; staged: AncestorRef[] }

export function useEndpointPaths(ids: readonly string[], where: 'lists' | 'hover' = 'lists'): EndPaths {
  const shown = useEndPathsShown(where)
  const containmentTypes = useViewContainmentEdgeTypes()
  const mode = usePersonaStore((s) => s.mode)
  const anyStaged = shown && ids.some(isTempUrn)
  // Read only while a staged end is shown: otherwise no canvas change re-renders the caller.
  const edges = useCanvasStore((s) => (anyStaged ? s.edges : NO_EDGES))
  const nodes = useCanvasStore((s) => (anyStaged ? s.nodes : NO_NODES))

  const climbs = useMemo(() => {
    const out = new Map<string, Climb>()
    if (!anyStaged) return out
    const parentOf = new Map<string, string>()
    for (const e of edges) if (isContainmentEdgeType(normalizeEdgeType(e), containmentTypes)) parentOf.set(e.target, e.source)
    const nodeById = new Map(nodes.map((n) => [n.id, n]))
    const ref = (id: string): AncestorRef => {
      const n = nodeById.get(id)
      return { urn: id, displayName: n ? resolveEntityName(n.data, mode, id) : id, entityType: (n?.data.type as string) ?? '' }
    }
    for (const id of ids) {
      if (!isTempUrn(id)) continue
      const staged: AncestorRef[] = []
      const seen = new Set([id])
      let up = parentOf.get(id)
      while (up !== undefined && isTempUrn(up) && !seen.has(up)) {
        seen.add(up)
        staged.unshift(ref(up))
        up = parentOf.get(up)
      }
      out.set(id, { saved: up !== undefined && !seen.has(up) ? up : null, staged })
    }
    return out
  }, [anyStaged, edges, nodes, ids, containmentTypes, mode])

  const asked = useMemo(() => [...new Set([
    ...ids.filter((id) => !isTempUrn(id)),
    ...[...climbs.values()].flatMap((c) => (c.saved ? [c.saved] : [])),
  ])], [ids, climbs])
  const known = useAncestry(shown ? asked : NO_IDS)

  return useMemo(() => {
    const out = new Map<string, readonly AncestorRef[] | null>()
    if (!shown) {
      for (const id of ids) out.set(id, null)
      return out
    }
    for (const id of ids) {
      const climb = climbs.get(id)
      if (!climb) {
        if (known.has(id)) out.set(id, known.get(id)!)
        continue
      }
      if (climb.saved === null) { out.set(id, climb.staged); continue }
      if (!known.has(climb.saved)) continue
      // A saved container the data source no longer holds: the path starts at it.
      const above = known.get(climb.saved) ?? []
      const node = nodes.find((n) => n.id === climb.saved)
      const saved: AncestorRef = {
        urn: climb.saved,
        displayName: node ? resolveEntityName(node.data, mode, climb.saved) : climb.saved,
        entityType: (node?.data.type as string) ?? '',
      }
      out.set(id, [...above, saved, ...climb.staged])
    }
    return out
  }, [shown, ids, climbs, known, nodes, mode])
}
