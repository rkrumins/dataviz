/**
 * The tree's structure lines: one path per open card, from what the tree layout says hangs from
 * it (`TreeSegment`s) and where the boxes are now — so the lines follow cards as they glide.
 *
 * From the card's bottom a trunk drops to a bus just above its children's lane; from the bus a line
 * drops to each open child's top, and to the head of each stack's spine, which runs down beside
 * the stacked cards with a tick into each (near a card's top, clear of the lineage knob at its
 * middle). Corners are rounded. Pure.
 */
import { STACK_INSET, type Box, type TreeSegment } from '../layout/board'

export interface Connector { id: string; d: string }

/** Corner radius. */
const R = 10
/** How far right of a stack column's left edge its spine runs, and how far below a card's top its
 *  tick meets it. */
const SPINE_X = 6
const TICK_Y = 16

const f = (n: number) => Math.round(n * 10) / 10

interface Drop {
  x: number
  /** The top of what it drops to. */
  top: number
  /** A stack column's ticks: the height of each, and the card's left edge it runs to. */
  ticks?: { y: number; to: number }[]
}

export function treeConnectors(
  segments: ReadonlyMap<string | null, readonly TreeSegment[]>,
  boxOf: (id: string) => Box | undefined,
  levelGap: number,
): Connector[] {
  const out: Connector[] = []
  for (const [parent, segs] of segments) {
    if (parent == null || segs.length === 0) continue
    const p = boxOf(parent)
    if (!p) continue
    const drops: Drop[] = []
    for (const seg of segs) {
      if (seg.kind === 'branch') {
        const b = boxOf(seg.id)
        if (b) drops.push({ x: b.x + b.w / 2, top: b.y })
        continue
      }
      for (const column of seg.columns) {
        const boxes = column.map(boxOf).filter((b): b is Box => !!b)
        if (boxes.length === 0) continue
        drops.push({
          x: boxes[0].x - STACK_INSET + SPINE_X,
          top: boxes[0].y,
          ticks: boxes.map((b) => ({ y: b.y + TICK_Y, to: b.x })),
        })
      }
    }
    if (drops.length === 0) continue
    const trunkX = p.x + p.w / 2
    const busY = Math.min(...drops.map((d) => d.top)) - levelGap / 2
    const parts = [`M ${f(trunkX)} ${f(p.y + p.h)} V ${f(busY)}`]
    // The bus, turning down at its ends into the outermost drops.
    const x0 = Math.min(trunkX, ...drops.map((d) => d.x))
    const x1 = Math.max(trunkX, ...drops.map((d) => d.x))
    const bus = x1 - x0 > 0.5
    const r = Math.min(R, (x1 - x0) / 2)
    if (bus) {
      parts.push(`M ${f(x0)} ${f(busY + r)} Q ${f(x0)} ${f(busY)} ${f(x0 + r)} ${f(busY)} H ${f(x1 - r)} Q ${f(x1)} ${f(busY)} ${f(x1)} ${f(busY + r)}`)
    }
    for (const d of drops) {
      const from = bus && (d.x === x0 || d.x === x1) ? busY + r : busY
      if (!d.ticks) { parts.push(`M ${f(d.x)} ${f(from)} V ${f(d.top)}`); continue }
      // A stack's spine: down to its last card's tick, each tick curving off it into its card.
      const last = d.ticks[d.ticks.length - 1].y
      parts.push(`M ${f(d.x)} ${f(from)} V ${f(last - R)}`)
      for (const tick of d.ticks) {
        const tr = Math.min(R, tick.to - d.x)
        parts.push(`M ${f(d.x)} ${f(tick.y - tr)} Q ${f(d.x)} ${f(tick.y)} ${f(d.x + tr)} ${f(tick.y)} H ${f(tick.to)}`)
      }
    }
    out.push({ id: parent, d: parts.join(' ') })
  }
  return out
}
