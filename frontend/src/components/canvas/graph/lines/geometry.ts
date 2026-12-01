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
  }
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
