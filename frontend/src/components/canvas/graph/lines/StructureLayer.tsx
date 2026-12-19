/**
 * The tree's structure, drawn in one SVG in the viewport (under the lineage lines and the cards):
 * a faint band behind every other depth's lane, and the branches — one curve from each open card
 * to each card in the row below it, shading from the parent's type colour to the child's, fuller
 * into an open child, dashed into a deck (lines/connectors.ts). It follows React Flow's nodes as
 * React Flow commits them; while cards glide, the branches that meet them bend on the glide's
 * clock, written straight to the DOM (no render per frame), and are written back where React drew
 * them when it is over. Where the reader is lights its route down from the top, and the branches of
 * what hangs below it.
 */
import { memo, useDeferredValue, useId, useLayoutEffect, useMemo, useRef } from 'react'
import { useStore, type ReactFlowState } from '@xyflow/react'
import type { Box, TreeChild, TreeLane } from '../layout/board'
import type { Glide, GlideFrame } from '../motion'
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

/** What a glide bends the branches from: the tree's shape, the boxes as React Flow has them, and
 *  what is lit. */
interface TreeBoxes {
  rows: StructureLayerProps['rows']
  boxes: ReadonlyMap<string, Box>
  path: readonly string[]
  foldedTo?: ReadonlyMap<string, string>
}

/** The branches (and gradients, and lit route) that meet a gliding card, bent to where the glide
 *  has it on this frame. */
function paintBranches(svg: SVGSVGElement | null, f: GlideFrame, { rows, boxes, path, foldedTo }: TreeBoxes) {
  if (!svg) return
  const boxOf = (id: string) => f.at(id) ?? boxes.get(id)
  const moved = treeBranches(rows, boxOf).filter((b) => f.ids.has(b.parent) || f.ids.has(b.child))
  const routeMoves = path.some((id) => f.ids.has(id))
  if (moved.length === 0 && !routeMoves) return
  const parts = new Map<string, Element[]>()
  const route: Element[] = []
  for (const part of svg.querySelectorAll('[data-branch],[data-grad],[data-lit-branch],[data-route]')) {
    const id = part.getAttribute('data-branch') ?? part.getAttribute('data-grad') ?? part.getAttribute('data-lit-branch')
    if (id === null) route.push(part)
    else parts.set(id, [...(parts.get(id) ?? []), part])
  }
  for (const b of moved) {
    for (const part of parts.get(b.id) ?? []) {
      if (part.tagName === 'linearGradient') {
        part.setAttribute('x1', String(b.from.x))
        part.setAttribute('y1', String(b.from.y))
        part.setAttribute('x2', String(b.to.x))
        part.setAttribute('y2', String(b.to.y))
      } else part.setAttribute('d', b.d)
    }
  }
  if (routeMoves && route.length > 0) {
    const d = pathConnector(rows, boxOf, path, foldedTo)
    if (d) for (const part of route) part.setAttribute('d', d)
  }
}

const committed = (s: ReactFlowState) => s.nodes as BoardNode[]

export const StructureLayer = memo(function StructureLayer({ glide, rows: latest, lanes, levelGap, foldedTo, colorOf }: StructureLayerProps & { glide: Glide }) {
  // A new shape of the tree draws its branches in a pass of its own, after the cards: opening a
  // level answers first. (Branches already drawn follow their boxes in the same frame.)
  const rows = useDeferredValue(latest)
  const nodes = useStore(committed)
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
  // While cards glide, the branches into them (and the lit route) bend on each of the glide's
  // frames — and when it is over, they are written where React drew them.
  const svg = useRef<SVGSVGElement>(null)
  const live = useRef<TreeBoxes>({ rows, boxes, path, foldedTo })
  useLayoutEffect(() => {
    live.current = { rows, boxes, path, foldedTo }
    // Drawn anew mid-glide: where the glide has their cards now.
    const now = glide.current()
    if (now) paintBranches(svg.current, now, live.current)
  })
  useLayoutEffect(() => glide.paint((f) => paintBranches(svg.current, f, live.current)), [glide])
  // Gradient ids, unique to this board (useId's colons are not welcome in a url()).
  const base = `gx-br${useId().replace(/[^a-zA-Z0-9]/g, '')}`
  return (
    <ViewportPortal>
      <svg ref={svg} className="gx-structure" style={{ zIndex: Z.structure }} width={1} height={1} aria-hidden>
        <defs>
          {branches.map((b, i) => (
            <linearGradient key={b.id} id={`${base}-${i}`} data-grad={b.id} gradientUnits="userSpaceOnUse" x1={b.from.x} y1={b.from.y} x2={b.to.x} y2={b.to.y}>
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
        {lit?.below.map((b) => <path key={`glow:${b.id}`} className="gx-structure__glow" data-lit-branch={b.id} d={b.d} />)}
        {lit?.route && <path className="gx-structure__glow" data-route="glow" d={lit.route} />}
        {lit?.below.map((b) => <path key={b.id} className="gx-structure__lit" data-lit-branch={b.id} d={b.d} />)}
        {lit?.route && <path className="gx-structure__lit" data-route="path" d={lit.route} />}
      </svg>
    </ViewportPortal>
  )
})
