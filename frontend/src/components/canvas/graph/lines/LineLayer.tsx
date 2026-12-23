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
 *
 * A line a display rule paints (`rules`: the relationships it stands for that a rule matches,
 * `ruleLines.ts`) wears the rule's colour, width and dash, reads at rest, and names the rules by
 * their colours when lit. Each line is handed its own look, so a rule's answer landing re-renders
 * only the lines it paints.
 *
 * Its boxes are React Flow's nodes as React Flow commits them, so a line moves in the commit its
 * cards do. While cards glide, the lines that meet them follow on the glide's clock, written straight
 * to the DOM (no render per frame), and are written back where React drew them when it is over.
 */
import { memo, useDeferredValue, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useStore, type ReactFlowState } from '@xyflow/react'
import { cn } from '@/lib/utils'
import type { LineWeight } from '@/store/preferences'
import { lineDash, nextRenderTier } from '../../context-view/lineDensity'
import { lineStrokeWidth } from '../../context-view/lineWeight'
import { dashArrayOf, type RuleLineLook } from '../../ruleLines'
import { useBoardTokens } from '../boardContext'
import type { Box } from '../layout/board'
import type { BoardTokens } from '../layout/tokens'
import { byStrength, type BoardLine } from '../model/lines'
import type { Glide, GlideFrame } from '../motion'
import { useBoardFocus, useLineLight, usePointedEntity } from '../state/boardFocus'
import { Z, type BoardNode } from '../toFlow'
import { ViewportPortal } from '../ViewportPortal'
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
  /** The lines display rules paint, by id, and how. */
  rules?: ReadonlyMap<string, RuleLineLook>
  onLineClick?: (line: BoardLine) => void
  /** A right-click on a line: its menu. */
  onLineContextMenu?: (line: BoardLine, event: React.MouseEvent) => void
}

type Geometry = (line: BoardLine) => LineGeometry | null

/** Where the lines run, each node's box from `boxOf` — each line worked out once (a line's object
 *  stays the same while it does: LineMemory), however often the layer renders over the same boxes. */
function geometryOver(
  byId: ReadonlyMap<string, BoardNode>,
  boxOf: (id: string) => Box | undefined,
  t: BoardTokens,
  slots: ReadonlyMap<string, number> | undefined,
  tree: TreeRouting | undefined,
): Geometry {
  const at = (id: string): [BoardNode, Box] | null => {
    const n = byId.get(id)
    const b = boxOf(id)
    return n && b ? [n, b] : null
  }
  const known = new WeakMap<BoardLine, LineGeometry | null>()
  const run: Geometry = (line) => {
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
  return (line) => {
    let g = known.get(line)
    if (g === undefined) known.set(line, (g = run(line)))
    return g
  }
}

/** The lines drawn, by id, where a glide finds them; and how a line says it is drawn (and gone). */
interface DrawnLines {
  readonly lines: Map<string, { line: BoardLine; el: SVGGElement }>
  readonly drawn: (line: BoardLine, el: SVGGElement) => () => void
}

/** What a glide draws the lines from: the boxes as React Flow has them, and how lines run. */
interface LineBoxes {
  byId: ReadonlyMap<string, BoardNode>
  boxes: ReadonlyMap<string, Box>
  t: BoardTokens
  slots?: ReadonlyMap<string, number>
  tree?: TreeRouting
}

/** A line's paths, arrow and badges, written where `g` runs — as LinePath draws them. */
function drawLine(el: SVGGElement, g: LineGeometry) {
  for (const part of el.children) {
    const c = part.classList
    if (c.contains('gx-line__arrow')) part.setAttribute('d', g.arrow)
    else if (c.contains('gx-line__count') || c.contains('gx-line__rules')) part.setAttribute('transform', `translate(${g.label.x} ${g.label.y})`)
    // The line, its marching dashes, its hit stroke.
    else if (part.tagName === 'path') part.setAttribute('d', g.d)
  }
}

/** The lines that meet a gliding box, drawn where the glide has their ends on this frame. */
function paintLines(f: GlideFrame, { lines }: DrawnLines, { byId, boxes, t, slots, tree }: LineBoxes) {
  let geometry: Geometry | null = null
  for (const { line, el } of lines.values()) {
    if (!f.ids.has(line.source.node) && !f.ids.has(line.target.node)) continue
    geometry ??= geometryOver(byId, (id) => f.at(id) ?? boxes.get(id), t, slots, tree)
    const g = geometry(line)
    if (g) drawLine(el, g)
  }
}

const committed = (s: ReactFlowState) => s.nodes as BoardNode[]

export function LineLayer({ glide, shown: latest, fan, look, weight, showDirection, moveAtRest, slots, tree, quiet, rules, onLineClick, onLineContextMenu }: LineLayerProps & { glide: Glide }) {
  const t = useBoardTokens()
  const nodes = useStore(committed)
  // A new set of lines draws in a pass of its own, after the cards: opening a container answers
  // first, its lineage a moment later. (Lines already drawn follow their boxes in the same frame.)
  const shown = useDeferredValue(latest)
  const boxes = useMemo(() => absoluteBoxes(nodes), [nodes])
  const byId = useMemo(() => new Map(nodes.map((n) => [n.id, n])), [nodes])
  const geometry = useMemo(() => geometryOver(byId, (id) => boxes.get(id), t, slots, tree), [byId, boxes, t, slots, tree])
  // While cards glide, the lines that meet them follow on each of the glide's frames — and when it
  // is over, they are written where React drew them.
  const [drawn] = useState<DrawnLines>(() => {
    const lines = new Map<string, { line: BoardLine; el: SVGGElement }>()
    return {
      lines,
      drawn: (line, el) => {
        lines.set(line.id, { line, el })
        return () => { if (lines.get(line.id)?.el === el) lines.delete(line.id) }
      },
    }
  })
  const live = useRef<LineBoxes>({ byId, boxes, t, slots, tree })
  useLayoutEffect(() => {
    live.current = { byId, boxes, t, slots, tree }
    // Drawn anew mid-glide: where the glide has their ends now.
    const now = glide.current()
    if (now) paintLines(now, drawn, live.current)
  })
  useLayoutEffect(() => glide.paint((f) => paintLines(f, drawn, live.current)), [glide, drawn])
  // Roll-ups draw dashed only where a dash can be read: on a sparse board, or lit.
  const sparse = nextRenderTier(shown.length, 'premium') === 'premium'
  const shownIds = useMemo(() => new Set(shown.map((l) => l.id)), [shown])
  const common = { look, weight, showDirection, sparse, drawn: drawn.drawn, onLineClick, onLineContextMenu }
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
          return g && <LinePath key={line.id} line={line} {...flat(g)} moveAtRest={moveAtRest && sparse} quiet={quiet?.has(line.id)} rule={rules?.get(line.id)} {...common} />
        })}
        {fan != null && <HoverFan geometry={geometry} shownIds={shownIds} budget={fan} rules={rules} {...common} />}
      </svg>
    </ViewportPortal>
  )
}

/** A line's geometry as plain values, so a line whose path did not change does not re-render. */
const flat = (g: LineGeometry) => ({ d: g.d, arrow: g.arrow, labelX: g.label.x, labelY: g.label.y, route: g.route, length: g.length })

interface PathProps {
  line: BoardLine
  /** Says the line is drawn, there — so a glide finds it. */
  drawn: DrawnLines['drawn']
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
  /** A display rule paints it (see `LineLayerProps.rules`). */
  rule?: RuleLineLook
  onLineClick?: (line: BoardLine) => void
  onLineContextMenu?: (line: BoardLine, event: React.MouseEvent) => void
}

/** The rest of the pointed-at entity's lines: those not drawn at rest, strongest first. */
function HoverFan({ geometry, shownIds, budget, rules, ...common }: Omit<PathProps, 'line' | 'd' | 'arrow' | 'labelX' | 'labelY' | 'route' | 'length' | 'rule'> & { geometry: Geometry; shownIds: ReadonlySet<string>; budget: number; rules?: ReadonlyMap<string, RuleLineLook> }) {
  const focus = useBoardFocus()
  const pointed = usePointedEntity()
  if (!pointed) return null
  const extra = focus.linesOf(pointed).filter((l) => !shownIds.has(l.id)).sort(byStrength).slice(0, budget)
  return (
    <g className="gx-lines__fan">
      {extra.map((line) => {
        const g = geometry(line)
        return g && <LinePath key={line.id} line={line} {...flat(g)} rule={rules?.get(line.id)} {...common} />
      })}
    </g>
  )
}

/** A relationship new in the draft: the canvases' "added" green. */
const NEW_LINE = 'rgb(16 185 129)'

const LinePath = memo(function LinePath({ line, drawn, d, arrow, labelX, labelY, route, length, look, weight, showDirection, sparse, moveAtRest, quiet, rule, onLineClick, onLineContextMenu }: PathProps) {
  const light = useLineLight(line.id)
  const lit = light !== ''
  const dir = light.replace('+', '')
  const link = line.kind === 'link'
  // A link never moves (it carries no flow) and keeps its type's colour when lit; a line too long
  // for its dashes does not march.
  const moving = !link && (light.endsWith('+') || (!lit && !!moveAtRest)) && length / FLOW_PERIOD <= DASH_BUDGET
  const rest = look(line)
  // A relationship drawn in this draft reads new (green) until it is pointed at — a change outranks
  // a rule; a rule's line keeps its colour lit too (as the Context View's).
  const added = line.members.some((m) => m.data?.isPending === 'create')
  const color = added && !lit ? NEW_LINE
    : rule ? rule.color
    : link ? rest.color
    : dir === 'in' ? 'rgb(var(--nx-lineage-in-rgb))'
    : dir === 'out' || dir === 'on' ? 'rgb(var(--nx-lineage-out-rgb))'
    : rest.color
  // A rule's line reads at rest: never hushed, never fainter than 0.85.
  const hush = quiet && !lit && !rule
  const width = hush ? 1 : lineStrokeWidth(rule ? rule.width : baseWidth(line.weight), lit ? 'highlighted' : 'idle', weight)
  const resting = lit ? 0.95 : hush ? 0.18 : line.partial ? 0.35 : link ? 0.55 : line.rollup ? 0.5 : 0.65
  const opacity = rule ? Math.max(resting, lit ? 0.95 : 0.85) : resting
  // Hushed, a lineage line is a plain hairline: a dash's texture would still draw the eye.
  const dash = dashFor(rule ? dashArrayOf(rule.dash, width) ?? 'none'
    : link ? rest.dash : hush ? 'none' : lineDash({ isGhost: line.rollup, dashArray: rest.dash }, lit || sparse), length)
  const badge = link ? `${rest.label ?? line.types[0]}${line.weight > 1 ? ` · ${formatCount(line.weight)}` : ''}` : formatCount(line.weight)
  return (
    <g ref={(el) => (el ? drawn(line, el) : undefined)} className={cn('gx-line', lit && 'gx-lit')} data-line-id={line.id} data-line-kind={line.kind} data-line-type={link ? line.types[0] : undefined} data-route={route} data-line-change={added ? 'added' : undefined} data-line-rule={rule?.color}>
      <path d={d} fill="none" stroke={color} strokeWidth={width} strokeOpacity={opacity} strokeLinecap="round" strokeDasharray={dash === 'none' ? undefined : dash} />
      {moving && <path d={d} className="gx-line__flow" fill="none" stroke={color} strokeWidth={Math.max(1.5, width * 0.8)} />}
      {showDirection && rest.arrow !== false && !hush && <path className="gx-line__arrow" d={arrow} fill={color} fillOpacity={opacity} />}
      {lit && (link || line.weight > 1) && <CountBadge x={labelX} y={labelY} text={badge} color={color} />}
      {lit && rule && rule.chips.length > 0 && <RuleDots x={labelX} y={labelY} chips={rule.chips} beside={link || line.weight > 1 ? badgeWidth(badge) / 2 : 0} />}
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

const badgeWidth = (text: string) => 10 + text.length * 6

function CountBadge({ x, y, text, color }: { x: number; y: number; text: string; color: string }) {
  const w = badgeWidth(text)
  return (
    <g className="gx-line__count" transform={`translate(${x} ${y})`}>
      <rect x={-w / 2} y={-9} width={w} height={18} rx={9} fill="var(--nx-bg-elevated)" stroke={color} strokeWidth={1} />
      <text textAnchor="middle" dominantBaseline="central" fontSize={10.5} fontWeight={600} fill={color}>{text}</text>
    </g>
  )
}

/** The rules that paint a lit line, as dots in their colours beside its count badge (or where its
 *  badge would be) — each named by its tooltip. */
function RuleDots({ x, y, chips, beside }: { x: number; y: number; chips: RuleLineLook['chips']; beside: number }) {
  const shown = chips.slice(0, 4)
  const left = beside > 0 ? beside + 7 : -((shown.length - 1) * 9) / 2
  return (
    <g className="gx-line__rules" transform={`translate(${x} ${y})`} data-testid="line-rule-dots">
      {shown.map((tag, i) => (
        <circle key={tag.id} cx={left + i * 9} cy={0} r={3.5} fill={tag.color} stroke="var(--nx-bg-elevated)" strokeWidth={1.5}>
          <title>{tag.name}</title>
        </circle>
      ))}
    </g>
  )
}
