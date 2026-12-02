/**
 * Tracing a synthetic estate: the lineage closure of an entity, as the server's `/trace/closure`
 * answers it — walked from what the entity holds that lineage runs through (`flowLeaves`), out
 * along the estate's flows hop by hop both ways, with every entity's containers. A page stops at
 * `maxNodes`: what it reached but did not walk on from is its frontier ("cut"), and what sits at
 * the depth asked, the next hop ("depth") — the walk carries on from them (`seedUrns`), as against
 * a server. A coarse ask (the roll-up cells, Part G) is answered as a server without roll-ups
 * answers it: labelled fine, which the walk skips.
 */
import type {
  GraphEdge, LensClosureExtras, TraceClosureFrontierNode, TraceClosureRequest, TraceV2Result,
} from '@/providers/GraphDataProvider'
import type { EstateModel } from './graphFixtures'

/** The most entities a page reaches when the walk names no cap. */
const PAGE_MAX = 10_000

interface Side {
  down: boolean
  depth: number
  /** Reached on this side, the walk's starting points apart. */
  reached: Set<string>
  /** Reached and not walked on from yet. */
  layer: string[]
}

export function estateClosure(model: EstateModel, req: TraceClosureRequest, lineageTypes: readonly string[]): TraceV2Result & LensClosureExtras {
  const from = req.grain === 'coarse' ? [] : req.seedUrns ?? model.flowLeaves?.(req.urn) ?? []
  const direction = req.direction ?? 'both'
  const sideOf = (down: boolean, depth: number): Side => ({ down, depth, reached: new Set(), layer: depth > 0 ? [...from] : [] })
  const sides = [
    sideOf(false, direction === 'downstream' ? 0 : req.upstreamDepth ?? 1),
    sideOf(true, direction === 'upstream' ? 0 : req.downstreamDepth ?? 1),
  ]
  const start = new Set(from)
  const edges = new Map<string, GraphEdge>()
  const max = req.maxNodes ?? PAGE_MAX
  let count = 0
  let cut = false
  // Hop by hop, upstream then downstream, so a page cut short holds both sides.
  for (let hop = 1; !cut && sides.some((s) => s.layer.length > 0 && hop <= s.depth); hop++) {
    for (const side of sides) {
      if (cut || side.layer.length === 0 || hop > side.depth) continue
      const near = new Set(side.layer)
      const next: string[] = []
      for (const e of model.pageEdges(side.layer, lineageTypes)) {
        const { sourceUrn, targetUrn } = e as unknown as { sourceUrn: string; targetUrn: string }
        if (!near.has(side.down ? sourceUrn : targetUrn)) continue
        edges.set(e.id, e)
        const far = side.down ? targetUrn : sourceUrn
        if (start.has(far) || side.reached.has(far)) continue
        side.reached.add(far)
        next.push(far)
      }
      side.layer = next
      count += next.length
      if (count >= max) cut = true
    }
  }
  const frontier = (side: Side): TraceClosureFrontierNode[] =>
    side.layer.map((urn) => ({ urn, totalCount: null, nextCursor: null, reason: cut ? 'cut' : 'depth' }))

  // Every entity with its containers, to the top: the walk nests them.
  const shipped = new Map<string, string | null>()
  for (const urn of [req.urn, ...from, ...sides[0].reached, ...sides[1].reached]) {
    for (let u: string | null = urn; u !== null && !shipped.has(u); u = model.parentOf(u)) shipped.set(u, model.parentOf(u))
  }
  const containmentEdges: GraphEdge[] = []
  for (const [urn, parent] of shipped) {
    if (parent !== null) {
      containmentEdges.push({ id: `contains:${parent}>${urn}`, sourceUrn: parent, targetUrn: urn, edgeType: model.containment } as unknown as GraphEdge)
    }
  }
  return {
    focus: { urn: req.urn, level: 0, entityType: model.nodeOf(req.urn).entityType },
    nodes: [...shipped.keys()].map((urn) => model.nodeOf(urn)),
    edges: [...edges.values()],
    containmentEdges,
    upstreamUrns: sides[0].reached,
    downstreamUrns: sides[1].reached,
    effectiveLevel: 0,
    isInherited: false,
    inheritedFromUrn: null,
    truncated: cut,
    truncationReason: cut ? 'max_nodes' : null,
    frontierUp: frontier(sides[0]),
    frontierDown: frontier(sides[1]),
    seedTruncated: false,
    grain: 'fine',
  }
}
