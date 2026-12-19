/**
 * Where a line meets the board, and the curve between its ends — from the layout's boxes and the
 * board's tokens, never measured from the DOM. Incoming lineage meets a card on its left, outgoing
 * leaves on its right; a row's at that row, an open container's at its label (tab or title), a
 * rows card's "+N more" at its footer.
 */
import { getBezierPath, Position } from '@xyflow/react'
import type { Box } from '../layout/board'
import { frameChrome, type BoardTokens } from '../layout/tokens'
import type { LineEnd } from '../model/lines'
import type { BoardNode } from '../toFlow'

export interface Point { x: number; y: number }

export interface LineGeometry {
  d: string
  /** The arrowhead at the target end. */
  arrow: string
  /** Where a label sits. */
  label: Point
  /** Tree: routed through the gap between lanes rather than curved. */
  route?: 'gutter'
  /** Roughly how long it is, in board units (never less): what its dashes cost. */
  length: number
}

/** Every node's box in board coordinates (nodes come parents first). */
export function absoluteBoxes(nodes: readonly BoardNode[]): Map<string, Box> {
  const out = new Map<string, Box>()
  for (const n of nodes) {
    const parent = n.parentId ? out.get(n.parentId) : undefined
    out.set(n.id, {
      x: n.position.x + (parent?.x ?? 0),
      y: n.position.y + (parent?.y ?? 0),
      w: n.width ?? 0,
      h: n.height ?? 0,
    })
  }
  return out
}

/** The point an end meets: its node's left edge (in) or right edge (out), at the end's height. */
export function anchorOf(end: LineEnd, side: 'in' | 'out', node: BoardNode, box: Box, t: BoardTokens): Point {
  const data = node.data
  let y = box.y + box.h / 2
  if (end.slot.startsWith('row:')) {
    const index = data.kind === 'entity' ? data.entity.rows.indexOf(end.slot.slice(4)) : -1
    y = box.y + t.cardH + Math.max(0, index) * t.rowH + t.rowH / 2
  } else if (end.slot === 'more') {
    y = box.y + box.h - t.rowsFooter / 2
  } else if (data.kind === 'entity' && data.entity.display === 'frame' && data.arrangement === 'nested') {
    // At its label: an island's tab, a section's title — a pass-through's island's tab.
    y = box.y + frameChrome(data.entity, t).label / 2
  } else if (data.kind === 'entity' && data.entity.display === 'rows') {
    y = box.y + t.cardH / 2
  }
  return { x: side === 'out' ? box.x + box.w : box.x, y }
}

const ARROW = 7

/** The curve from `s` (leaving rightward) to `t` (arriving rightward). Two ends on one node — two
 *  rows of a table — loop out through a gutter on its right and come back in. */
export function lineGeometry(s: Point, t: Point, sameNode: boolean): LineGeometry {
  if (sameNode) {
    const gutter = 28 + Math.min(40, Math.abs(t.y - s.y) / 6)
    const x = s.x + gutter
    return {
      d: `M ${s.x} ${s.y} C ${x} ${s.y}, ${x} ${t.y}, ${s.x + 1} ${t.y}`,
      arrow: `M ${s.x + ARROW} ${t.y - ARROW / 2} L ${s.x} ${t.y} L ${s.x + ARROW} ${t.y + ARROW / 2} Z`,
      label: { x: s.x + gutter * 0.75, y: (s.y + t.y) / 2 },
      length: 2 * gutter + Math.abs(t.y - s.y),
    }
  }
  const [d, labelX, labelY] = getBezierPath({
    sourceX: s.x, sourceY: s.y, sourcePosition: Position.Right,
    targetX: t.x - 1, targetY: t.y, targetPosition: Position.Left,
  })
  return {
    d,
    arrow: `M ${t.x - ARROW} ${t.y - ARROW / 2} L ${t.x} ${t.y} L ${t.x - ARROW} ${t.y + ARROW / 2} Z`,
    label: { x: labelX, y: labelY },
    // The curve never runs longer than across and along.
    length: Math.abs(t.x - s.x) + Math.abs(t.y - s.y),
  }
}

/** The dashes a line may carry. Chrome strokes, measures and rasterises a dashed line dash by
 *  dash, so a long dotted or dashed line across a big board cost hundreds of milliseconds a frame
 *  (more, its dashes marching): past the budget a pattern is stretched, never denser. */
export const DASH_BUDGET = 80
/** A dash pattern ('6 4', '2,2') stretched so a line `length` long carries at most DASH_BUDGET of
 *  its dashes: dotted or dashed still, and wider apart — as a long line, seen from far, reads. */
export function dashFor(dash: string, length: number): string {
  if (dash === 'none') return dash
  const parts = dash.split(/[\s,]+/).map(Number).filter((n) => Number.isFinite(n) && n >= 0)
  const period = parts.reduce((sum, n) => sum + n, 0)
  if (period <= 0) return 'none'
  const stretch = length / period / DASH_BUDGET
  return stretch <= 1 ? dash : parts.map((n) => Math.round(n * stretch * 10) / 10).join(' ')
}
/** How thick a line is for the flows it carries: one flow is a hairline, thousands a band. */
export function baseWidth(weight: number): number {
  return 1.5 + Math.min(2.5, Math.log10(Math.max(1, weight)) * 1.1)
}

/** "12", "1.2k", "34k". */
export function formatCount(n: number): string {
  if (n < 1000) return String(n)
  const k = n / 1000
  return k < 10 ? `${k.toFixed(1).replace(/\.0$/, '')}k` : `${Math.round(k)}k`
}

/** Tree: its lanes, the depth of each drawn end, and the span of each open card — what hangs from
 *  it — so a line passes beside it, not through it. */
export interface TreeRouting {
  lanes: readonly { depth: number; y: number; h: number }[]
  depthOf: (id: string) => number | undefined
  extents?: ReadonlyMap<string, { x0: number; x1: number }>
}

/** A path through points, its corners rounded (each by at most `r`, and never past half a leg). */
export function roundedPath(points: readonly Point[], r = 8): string {
  const pts = points.filter((p, i) => i === 0 || p.x !== points[i - 1].x || p.y !== points[i - 1].y)
  const f = (n: number) => Math.round(n * 10) / 10
  let d = `M ${f(pts[0].x)} ${f(pts[0].y)}`
  for (let i = 1; i < pts.length - 1; i++) {
    const [a, b, c] = [pts[i - 1], pts[i], pts[i + 1]]
    const into = Math.hypot(b.x - a.x, b.y - a.y)
    const out = Math.hypot(c.x - b.x, c.y - b.y)
    const k = Math.min(r, into / 2, out / 2)
    const p1 = { x: b.x - ((b.x - a.x) / into) * k, y: b.y - ((b.y - a.y) / into) * k }
    const p2 = { x: b.x + ((c.x - b.x) / out) * k, y: b.y + ((c.y - b.y) / out) * k }
    d += ` L ${f(p1.x)} ${f(p1.y)} Q ${f(b.x)} ${f(b.y)} ${f(p2.x)} ${f(p2.y)}`
  }
  const last = pts[pts.length - 1]
  return `${d} L ${f(last.x)} ${f(last.y)}`
}

interface RouteEnd { lane: number; box: Box; span?: { x0: number; x1: number } }

/**
 * A Tree line. Forward within one lane, it curves as anywhere else; any other line — backward, or
 * between lanes — runs through the empty gap between lanes: out of its source and down (or up)
 * beside it, along the gap, and into its target from beside it — never across a card. Below a
 * lane for two ends in it, just above the deeper lane for ends in two. `slot` (its fan slot)
 * staggers routes that would share a gap.
 */
export function treeRoute(s: Point, t: Point, from: RouteEnd, to: RouteEnd, routing: TreeRouting, slot = 0): LineGeometry {
  const lane = routing.lanes[Math.max(from.lane, to.lane)]
  if (!lane || (from.lane === to.lane && t.x >= s.x + 24)) return lineGeometry(s, t, false)
  const k = Math.min(2, Math.abs(slot))
  const sx = (from.span ? from.span.x1 : from.box.x + from.box.w) + 6 + 2 * k
  const tx = (to.span ? to.span.x0 : to.box.x) - 18 - 2 * k
  const gy = from.lane === to.lane ? lane.y + lane.h + 6 + 4 * k : lane.y - 6 - 4 * k
  return {
    d: roundedPath([s, { x: sx, y: s.y }, { x: sx, y: gy }, { x: tx, y: gy }, { x: tx, y: t.y }, t]),
    arrow: `M ${t.x - ARROW} ${t.y - ARROW / 2} L ${t.x} ${t.y} L ${t.x - ARROW} ${t.y + ARROW / 2} Z`,
    label: { x: (sx + tx) / 2, y: gy },
    route: 'gutter',
    length: Math.abs(sx - s.x) + Math.abs(gy - s.y) + Math.abs(tx - sx) + Math.abs(t.y - gy) + Math.abs(t.x - tx),
  }
}
