/**
 * The tree arrangement's structure, drawn in one SVG in the viewport (under the lineage lines and
 * the cards): a faint band behind every other depth's lane, and one rounded path per open card to
 * what hangs from it (lines/connectors.ts). It follows the nodes as drawn — gliding ones too.
 * Where the reader is lights its route down from the top, and the lines of what hangs below it.
 */
import { memo, useMemo } from 'react'
import { ViewportPortal } from '@xyflow/react'
import type { TreeLane, TreeSegment } from '../layout/board'
import { useLitPath } from '../state/boardFocus'
import { Z, type BoardNode } from '../toFlow'
import { pathConnector, subtreeParents, treeConnectors } from './connectors'
import { absoluteBoxes } from './geometry'

/** Wide enough to read as endless across any board. */
const BAND = 200_000

export interface StructureLayerProps {
  segments: ReadonlyMap<string | null, readonly TreeSegment[]>
  lanes: readonly TreeLane[]
  levelGap: number
}

export const StructureLayer = memo(function StructureLayer({ nodes, segments, lanes, levelGap }: StructureLayerProps & { nodes: readonly BoardNode[] }) {
  const boxes = useMemo(() => absoluteBoxes(nodes), [nodes])
  const connectors = useMemo(() => treeConnectors(segments, (id) => boxes.get(id), levelGap), [segments, boxes, levelGap])
  const path = useLitPath()
  const lit = useMemo(() => {
    if (path.length === 0) return null
    const under = subtreeParents(segments, path[path.length - 1])
    return {
      route: pathConnector(segments, (id) => boxes.get(id), levelGap, path),
      below: connectors.filter((c) => under.has(c.id)),
    }
  }, [path, segments, boxes, levelGap, connectors])
  return (
    <ViewportPortal>
      <svg className="gx-structure" style={{ zIndex: Z.structure }} width={1} height={1} aria-hidden>
        {lanes.map((lane) => lane.depth % 2 === 1 && (
          <rect key={lane.depth} className="gx-lane-band" x={-BAND / 2} y={lane.y - levelGap / 2} width={BAND} height={lane.h + levelGap} />
        ))}
        {connectors.map((c) => <path key={c.id} className="gx-structure__path" d={c.d} />)}
        {/* Lit: a soft band under a darker line — a highlighter, never mistaken for a lineage line. */}
        {lit?.below.map((c) => <path key={`glow:${c.id}`} className="gx-structure__glow" d={c.d} />)}
        {lit?.route && <path className="gx-structure__glow" d={lit.route} />}
        {lit?.below.map((c) => <path key={c.id} className="gx-structure__lit" d={c.d} />)}
        {lit?.route && <path className="gx-structure__lit" data-route="path" d={lit.route} />}
      </svg>
    </ViewportPortal>
  )
})
