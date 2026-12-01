/**
 * Placing one container's children, given their sizes. Pure.
 *
 * Linked siblings go first, as layered columns in the reading direction (each group its own block,
 * stacked); the rest follow as lanes filled in stable round-robin, so a child that grows (opens)
 * pushes only what comes after it in its lane, and the lanes after it — never reshuffles the
 * container. Lanes and layers are top-aligned for the same reason.
 *
 * Written along a MAIN axis (the reading direction: x for left-to-right, y for top-to-bottom) and
 * a CROSS axis, so both directions are one algorithm.
 */
import type { FlowDirection } from '../model/types'
import type { ChildOrder } from './order'

export interface Size { w: number; h: number }
export interface Point { x: number; y: number }

export interface ArrangeGaps {
  flow: number
  cross: number
  component: number
}

export interface Arranged {
  positions: Map<string, Point>
  width: number
  height: number
}

/** Lanes for n unlinked children: a block about `aspect` times wider than tall. */
export function laneCount(n: number, item: Size, direction: FlowDirection, aspect = 1.6): number {
  if (n <= 1) return 1
  // Lanes run along the main axis, children stack across it.
  const k = direction === 'LR'
    ? Math.sqrt((aspect * n * item.h) / item.w)
    : Math.sqrt((n * item.w) / (aspect * item.h))
  return Math.max(1, Math.min(n, Math.ceil(k), 12))
}

export function arrange(
  order: ChildOrder,
  sizeOf: (id: string) => Size,
  direction: FlowDirection,
  gaps: ArrangeGaps,
  /** Size of a typical child, for choosing lanes (a closed card). */
  typical: Size,
): Arranged {
  const lr = direction === 'LR'
  const main = (s: Size) => (lr ? s.w : s.h)
  const cross = (s: Size) => (lr ? s.h : s.w)
  const at = (m: number, c: number): Point => (lr ? { x: m, y: c } : { x: c, y: m })
  const positions = new Map<string, Point>()
  let crossCursor = 0
  let mainExtent = 0

  // Linked groups: layers along the main axis, members stacked across it.
  for (const layers of order.components) {
    let m = 0
    let groupCross = 0
    for (const layer of layers) {
      const layerMain = Math.max(...layer.map((id) => main(sizeOf(id))))
      let c = crossCursor
      for (const id of layer) {
        positions.set(id, at(m, c))
        c += cross(sizeOf(id)) + gaps.cross
      }
      groupCross = Math.max(groupCross, c - gaps.cross - crossCursor)
      m += layerMain + gaps.flow
    }
    mainExtent = Math.max(mainExtent, m - gaps.flow)
    crossCursor += groupCross + gaps.component
  }

  // Unlinked: lanes along the main axis, round-robin in stable order.
  const rest = order.isolated
  if (rest.length > 0) {
    const k = laneCount(rest.length, typical, direction)
    const lanes: string[][] = Array.from({ length: k }, () => [])
    rest.forEach((id, i) => lanes[i % k].push(id))
    let m = 0
    let blockCross = 0
    for (const lane of lanes) {
      if (lane.length === 0) continue
      const laneMain = Math.max(...lane.map((id) => main(sizeOf(id))))
      let c = crossCursor
      for (const id of lane) {
        positions.set(id, at(m, c))
        c += cross(sizeOf(id)) + gaps.cross
      }
      blockCross = Math.max(blockCross, c - gaps.cross - crossCursor)
      m += laneMain + gaps.component
    }
    mainExtent = Math.max(mainExtent, m - gaps.component)
    crossCursor += blockCross + gaps.component
  }

  const crossExtent = Math.max(0, crossCursor - gaps.component)
  return lr
    ? { positions, width: mainExtent, height: crossExtent }
    : { positions, width: crossExtent, height: mainExtent }
}
