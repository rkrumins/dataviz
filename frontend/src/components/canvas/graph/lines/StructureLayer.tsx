/**
 * The tree's structure, drawn in one SVG in the viewport (under the lineage lines and the cards):
 * a faint band behind every other depth's lane, and the branches — one curve from each open card
 * to each card in the row below it, shading from the parent's type colour to the child's, fuller
 * into an open child, dashed into a deck (lines/connectors.ts). It follows the nodes as drawn —
 * gliding ones too. Where the reader is lights its route down from the top, and the branches of
 * what hangs below it.
 */
import { memo, useDeferredValue, useId, useMemo } from 'react'
import type { TreeChild, TreeLane } from '../layout/board'
import { useLitPath } from '../state/boardFocus'
import { Z, type BoardNode } from '../toFlow'
import { ViewportPortal } from '../ViewportPortal'
import { pathConnector, subtreeParents, treeBranches } from './connectors'
import { absoluteBoxes } from './geometry'

/** Wide enough to read as endless across any board. */
const BAND = 200_000

export interface StructureLayerProps {
  rows: ReadonlyMap<string | null, readonly TreeChild[]>
  lanes: readonly TreeLane[]
  levelGap: number
  /** The deck each folded card is in. */
  foldedTo?: ReadonlyMap<string, string>
  /** An entity's type colour. */
  colorOf: (id: string) => string
}

export const StructureLayer = memo(function StructureLayer({ nodes, rows: latest, lanes, levelGap, foldedTo, colorOf }: StructureLayerProps & { nodes: readonly BoardNode[] }) {
  // A new shape of the tree draws its branches in a pass of its own, after the cards: opening a
  // level answers first. (Branches already drawn follow their gliding boxes in the same frame.)
  const rows = useDeferredValue(latest)
  const boxes = useMemo(() => absoluteBoxes(nodes), [nodes])
  const branches = useMemo(() => treeBranches(rows, (id) => boxes.get(id)), [rows, boxes])
  const path = useLitPath()
  const lit = useMemo(() => {
    if (path.length === 0) return null
    const under = subtreeParents(rows, path[path.length - 1])
    return {
      route: pathConnector(rows, (id) => boxes.get(id), path, foldedTo),
      below: branches.filter((b) => under.has(b.parent)),
    }
  }, [path, rows, boxes, foldedTo, branches])
  // Gradient ids, unique to this board (useId's colons are not welcome in a url()).
  const base = `gx-br${useId().replace(/[^a-zA-Z0-9]/g, '')}`
  return (
    <ViewportPortal>
      <svg className="gx-structure" style={{ zIndex: Z.structure }} width={1} height={1} aria-hidden>
        <defs>
          {branches.map((b, i) => (
            <linearGradient key={b.id} id={`${base}-${i}`} gradientUnits="userSpaceOnUse" x1={b.from.x} y1={b.from.y} x2={b.to.x} y2={b.to.y}>
              <stop offset="0" stopColor={colorOf(b.parent)} />
              <stop offset="1" stopColor={colorOf(b.kind === 'deck' ? b.parent : b.child)} />
            </linearGradient>
          ))}
        </defs>
        {lanes.map((lane) => lane.depth % 2 === 1 && (
          <rect key={lane.depth} className="gx-lane-band" x={-BAND / 2} y={lane.y - levelGap / 2} width={BAND} height={lane.h + levelGap} />
        ))}
        {branches.map((b, i) => (
          <path key={b.id} className={`gx-branch gx-branch--${b.kind}`} d={b.d} stroke={`url(#${base}-${i})`} data-branch={b.id} />
        ))}
        {/* Lit: a soft band under a darker line — a highlighter, never mistaken for a lineage line. */}
        {lit?.below.map((b) => <path key={`glow:${b.id}`} className="gx-structure__glow" d={b.d} />)}
        {lit?.route && <path className="gx-structure__glow" d={lit.route} />}
        {lit?.below.map((b) => <path key={b.id} className="gx-structure__lit" d={b.d} />)}
        {lit?.route && <path className="gx-structure__lit" data-route="path" d={lit.route} />}
      </svg>
    </ViewportPortal>
  )
})
