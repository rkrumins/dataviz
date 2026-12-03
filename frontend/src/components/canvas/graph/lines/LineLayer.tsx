/**
 * The board's lines — lineage, and the view's other relationships (links) — in one SVG in the
 * viewport, above the open frames and below the cards,
 * drawn from the layout's boxes — so a line meets exactly the row, header or tile it belongs to,
 * follows a box while it glides, and costs no measuring.
 *
 * At rest it draws the lines Edge density presents; pointing at an entity draws the rest of its
 * lines over them (in On hover, and past Adaptive's budget). Each line reads its own light, so
 * pointing re-renders only the lines it lights or stops lighting; the others step back through
 * one attribute on the layer (`data-gx-focus`), written straight to the DOM.
 */
import { memo, useDeferredValue, useLayoutEffect, useMemo, useRef } from 'react'
import { ViewportPortal } from '@xyflow/react'
import { cn } from '@/lib/utils'
import type { LineWeight } from '@/store/preferences'
import { lineDash, nextRenderTier } from '../../context-view/lineDensity'
import { lineStrokeWidth } from '../../context-view/lineWeight'
import { useBoardTokens } from '../boardContext'
import type { Box } from '../layout/board'
import { byStrength, type BoardLine } from '../model/lines'
import { useBoardFocus, useLineLight, usePointedEntity } from '../state/boardFocus'
import { Z, type BoardNode } from '../toFlow'
import { beneathLine } from './beneathLine'
import { absoluteBoxes, anchorOf, baseWidth, DASH_BUDGET, dashFor, formatCount, lineGeometry, treeRoute, type LineGeometry, type TreeRouting } from './geometry'

/** How a line looks at rest: its main type's colour and its dash — and, for a link, whether it
 *  has a direction (an arrow) and its type's name (on its badge when lit). */
export interface LineLook { color: string; dash: string; arrow?: boolean; label?: string }

/** How far apart parallel lines between the same two ends are drawn (px per fan slot). */
const FAN = 6

/** Marching dashes on a moving line (`.gx-line__flow` in board.css): its keyframes march one
 *  period, so a line too long for them does not march. */
const FLOW_PERIOD = 12

export interface LineLayerProps {
  /** Drawn at rest. */
  shown: readonly BoardLine[]
  /** Pointing at an entity draws up to this many more of its lines; null: none. */
  fan: number | null
  look: (line: BoardLine) => LineLook
  weight: LineWeight
  showDirection: boolean
  /** Lines at rest move too (Line motion › All, on a sparse board). */
  moveAtRest: boolean
  /** Parallel lines between the same two ends, each line's slot to the side (`fanSlots`). */
  slots?: ReadonlyMap<string, number>
  /** Tree: lines route through the gaps between its lanes. */
  tree?: TreeRouting
  /** Lines drawn quietly at rest — faint, thin, no arrow — and in full when lit. */
  quiet?: ReadonlySet<string>
  onLineClick?: (line: BoardLine) => void
  /** A right-click on a line: its menu. */
  onLineContextMenu?: (line: BoardLine, event: React.MouseEvent) => void
}

type Geometry = (line: BoardLine) => LineGeometry | null

export function LineLayer({ nodes, shown: latest, fan, look, weight, showDirection, moveAtRest, slots, tree, quiet, onLineClick, onLineContextMenu }: LineLayerProps & { nodes: readonly BoardNode[] }) {
  const t = useBoardTokens()
  // A new set of lines draws in a pass of its own, after the cards: opening a container answers
  // first, its lineage a moment later. (Lines already drawn follow their boxes in the same frame.)
  const shown = useDeferredValue(latest)
  const geometry = useMemo<Geometry>(() => {
    const boxes = absoluteBoxes(nodes)
    const byId = new Map(nodes.map((n) => [n.id, n]))
    const at = (id: string): [BoardNode, Box] | null => {
      const n = byId.get(id)
      const b = boxes.get(id)
      return n && b ? [n, b] : null
    }
    return (line) => {
      const s = at(line.source.node)
      const e = at(line.target.node)
      if (!s || !e) return null
      const same = line.source.node === line.target.node
      const from = anchorOf(line.source, 'out', s[0], s[1], t)
      const to = anchorOf(line.target, same ? 'out' : 'in', e[0], e[1], t)
      // A line beside others between the same two ends sits its slot to the side, within what
      // it meets (a row, a footer, a card).
      const slot = slots?.get(line.id) ?? 0
      if (slot !== 0) {
        const room = (end: BoardLine['source'], box: Box) =>
          (end.slot.startsWith('row:') ? t.rowH : end.slot === 'more' ? t.rowsFooter : Math.min(box.h, t.cardH)) / 2 - 4
        const shift = (r: number) => Math.max(-r, Math.min(r, slot * FAN))
        from.y += shift(room(line.source, s[1]))
        to.y += shift(room(line.target, e[1]))
      }
      if (tree && !same) {
        const ls = tree.depthOf(line.source.node)
        const lt = tree.depthOf(line.target.node)
        if (ls != null && lt != null) {
          return treeRoute(from, to,
            { lane: ls, box: s[1], span: tree.extents?.get(line.source.node) },
            { lane: lt, box: e[1], span: tree.extents?.get(line.target.node) },
            tree, slot)
        }
      }
      return lineGeometry(from, to, same)
    }
  }, [nodes, t, slots, tree])
  // Roll-ups draw dashed only where a dash can be read: on a sparse board, or lit.
  const sparse = nextRenderTier(shown.length, 'premium') === 'premium'
  const shownIds = useMemo(() => new Set(shown.map((l) => l.id)), [shown])
  const common = { look, weight, showDirection, sparse, onLineClick, onLineContextMenu }
  const focus = useBoardFocus()
  const svg = useRef<SVGSVGElement>(null)
  useLayoutEffect(() => {
    const apply = () => svg.current?.toggleAttribute('data-gx-focus', focus.dimming())
    apply()
    return focus.subscribe(apply)
  }, [focus])
  return (
    <ViewportPortal>
      <svg ref={svg} className="gx-lines" style={{ zIndex: Z.line }} width={1} height={1} aria-hidden>
        {shown.map((line) => {
          const g = geometry(line)
          return g && <LinePath key={line.id} line={line} {...flat(g)} moveAtRest={moveAtRest && sparse} quiet={quiet?.has(line.id)} {...common} />
        })}
        {fan != null && <HoverFan geometry={geometry} shownIds={shownIds} budget={fan} {...common} />}
      </svg>
    </ViewportPortal>
  )
}

/** A line's geometry as plain values, so a line whose path did not change does not re-render. */
const flat = (g: LineGeometry) => ({ d: g.d, arrow: g.arrow, labelX: g.label.x, labelY: g.label.y, route: g.route, length: g.length })

interface PathProps {
  line: BoardLine
  d: string
  arrow: string
  labelX: number
  labelY: number
  route?: 'gutter'
  /** Roughly how long it is (`LineGeometry.length`): how many dashes it would take. */
  length: number
  look: (line: BoardLine) => LineLook
  weight: LineWeight
  showDirection: boolean
  sparse: boolean
  moveAtRest?: boolean
  /** Faint at rest (see `LineLayerProps.quiet`). */
  quiet?: boolean
  onLineClick?: (line: BoardLine) => void
  onLineContextMenu?: (line: BoardLine, event: React.MouseEvent) => void
}

/** The rest of the pointed-at entity's lines: those not drawn at rest, strongest first. */
function HoverFan({ geometry, shownIds, budget, ...common }: Omit<PathProps, 'line' | 'd' | 'arrow' | 'labelX' | 'labelY' | 'route' | 'length'> & { geometry: Geometry; shownIds: ReadonlySet<string>; budget: number }) {
  const focus = useBoardFocus()
  const pointed = usePointedEntity()
  if (!pointed) return null
  const extra = focus.linesOf(pointed).filter((l) => !shownIds.has(l.id)).sort(byStrength).slice(0, budget)
  return (
    <g className="gx-lines__fan">
      {extra.map((line) => {
        const g = geometry(line)
        return g && <LinePath key={line.id} line={line} {...flat(g)} {...common} />
      })}
    </g>
  )
}

/** A relationship new in the draft: the canvases' "added" green. */
const NEW_LINE = 'rgb(16 185 129)'

const LinePath = memo(function LinePath({ line, d, arrow, labelX, labelY, route, length, look, weight, showDirection, sparse, moveAtRest, quiet, onLineClick, onLineContextMenu }: PathProps) {
  const light = useLineLight(line.id)
  const lit = light !== ''
  const dir = light.replace('+', '')
  const link = line.kind === 'link'
  // A link never moves (it carries no flow) and keeps its type's colour when lit; a line too long
  // for its dashes does not march.
  const moving = !link && (light.endsWith('+') || (!lit && !!moveAtRest)) && length / FLOW_PERIOD <= DASH_BUDGET
  const rest = look(line)
  // A relationship drawn in this draft reads new (green) until it is pointed at.
  const added = line.members.some((m) => m.data?.isPending === 'create')
  const color = added && !lit ? NEW_LINE
    : link ? rest.color
    : dir === 'in' ? 'rgb(var(--nx-lineage-in-rgb))'
    : dir === 'out' || dir === 'on' ? 'rgb(var(--nx-lineage-out-rgb))'
    : rest.color
  const hush = quiet && !lit
  const width = hush ? 1 : lineStrokeWidth(baseWidth(line.weight), lit ? 'highlighted' : 'idle', weight)
  const opacity = lit ? 0.95 : hush ? 0.18 : line.partial ? 0.35 : link ? 0.55 : line.rollup ? 0.5 : 0.65
  // Hushed, a lineage line is a plain hairline: a dash's texture would still draw the eye.
  const dash = dashFor(link ? rest.dash : hush ? 'none' : lineDash({ isGhost: line.rollup, dashArray: rest.dash }, lit || sparse), length)
  const badge = link ? `${rest.label ?? line.types[0]}${line.weight > 1 ? ` · ${formatCount(line.weight)}` : ''}` : formatCount(line.weight)
  return (
    <g className={cn('gx-line', lit && 'gx-lit')} data-line-id={line.id} data-line-kind={line.kind} data-line-type={link ? line.types[0] : undefined} data-route={route} data-line-change={added ? 'added' : undefined}>
      <path d={d} fill="none" stroke={color} strokeWidth={width} strokeOpacity={opacity} strokeLinecap="round" strokeDasharray={dash === 'none' ? undefined : dash} />
      {moving && <path d={d} className="gx-line__flow" fill="none" stroke={color} strokeWidth={Math.max(1.5, width * 0.8)} />}
      {showDirection && rest.arrow !== false && !hush && <path d={arrow} fill={color} fillOpacity={opacity} />}
      {lit && (link || line.weight > 1) && <CountBadge x={labelX} y={labelY} text={badge} color={color} />}
      <path
        d={d}
        className="gx-line__hit nopan"
        fill="none"
        stroke="transparent"
        strokeWidth={12}
        onClick={onLineClick ? (e) => {
          e.stopPropagation()
          // Where it crosses a header or a control, the click is theirs — as a hover would have made
          // it (GraphBoard); a touch, or a line that glided under a still pointer, gives no hover.
          const beneath = beneathLine(e.clientX, e.clientY)
          if (beneath) beneath.click()
          else onLineClick(line)
        } : undefined}
        onContextMenu={onLineContextMenu ? (e) => { e.stopPropagation(); onLineContextMenu(line, e) } : undefined}
      />
    </g>
  )
})

function CountBadge({ x, y, text, color }: { x: number; y: number; text: string; color: string }) {
  const w = 10 + text.length * 6
  return (
    <g className="gx-line__count" transform={`translate(${x} ${y})`}>
      <rect x={-w / 2} y={-9} width={w} height={18} rx={9} fill="var(--nx-bg-elevated)" stroke={color} strokeWidth={1} />
      <text textAnchor="middle" dominantBaseline="central" fontSize={10.5} fontWeight={600} fill={color}>{text}</text>
    </g>
  )
}
