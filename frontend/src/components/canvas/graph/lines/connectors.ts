/**
 * The tree's structure lines: one path per open card, from what the tree layout says hangs from
 * it (`TreeSegment`s) and where the boxes are now — so the lines follow cards as they glide.
 *
 * From the card's bottom a trunk drops to a bus just above its children's lane; from the bus a line
 * drops to each open child's top, and to the head of each stack's spine, which runs down beside
 * the stacked cards with a tick into each (near a card's top, clear of the lineage knob at its
 * middle). Corners are rounded. Pure.
 *
 * Where the reader is lights one route over them: from the top of the board down each open card's
 * trunk, along its bus, to the next card on the way — and into the card itself (`pathConnector`) —
 * and the lines of everything that hangs below it (`subtreeParents`).
 */
import { STACK_INSET, type Box, type TreeSegment } from '../layout/board'
import { roundedPath, type Point } from './geometry'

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
  /** An open child: the card it drops to. */
  id?: string
  /** A stack column's ticks: the height of each, the card's left edge it runs to, and that card. */
  ticks?: { y: number; to: number; id: string }[]
}

type Segments = ReadonlyMap<string | null, readonly TreeSegment[]>

/** Where a parent's line drops: to each open child's top, and down each stack column's spine. */
function dropsOf(segs: readonly TreeSegment[], boxOf: (id: string) => Box | undefined): Drop[] {
  const drops: Drop[] = []
  for (const seg of segs) {
    if (seg.kind === 'branch') {
      const b = boxOf(seg.id)
      if (b) drops.push({ x: b.x + b.w / 2, top: b.y, id: seg.id })
      continue
    }
    for (const column of seg.columns) {
      const ticks = column.flatMap((id) => {
        const b = boxOf(id)
        return b ? [{ b, id }] : []
      })
      if (ticks.length === 0) continue
      drops.push({
        x: ticks[0].b.x - STACK_INSET + SPINE_X,
        top: ticks[0].b.y,
        ticks: ticks.map(({ b, id }) => ({ y: b.y + TICK_Y, to: b.x, id })),
      })
    }
  }
  return drops
}

/** The height of a parent's bus: half a level's gap above the highest thing it drops to. */
const busYOf = (drops: readonly Drop[], levelGap: number) => Math.min(...drops.map((d) => d.top)) - levelGap / 2

export function treeConnectors(segments: Segments, boxOf: (id: string) => Box | undefined, levelGap: number): Connector[] {
  const out: Connector[] = []
  for (const [parent, segs] of segments) {
    if (parent == null || segs.length === 0) continue
    const p = boxOf(parent)
    if (!p) continue
    const drops = dropsOf(segs, boxOf)
    if (drops.length === 0) continue
    const trunkX = p.x + p.w / 2
    const busY = busYOf(drops, levelGap)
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

/** The route down to where the reader is: for each open card on its path (outermost first, the
 *  last entry where the reader is), its trunk, its bus as far as the next card on the way, and the
 *  drop — or the spine and the tick — into that card. Null when no step of it is drawn. */
export function pathConnector(segments: Segments, boxOf: (id: string) => Box | undefined, levelGap: number, path: readonly string[]): string | null {
  const parts: string[] = []
  for (let i = 0; i + 1 < path.length; i++) {
    const segs = segments.get(path[i])
    const p = segs && boxOf(path[i])
    if (!segs || !p) continue
    const drops = dropsOf(segs, boxOf)
    const next = path[i + 1]
    const drop = drops.find((d) => d.id === next || d.ticks?.some((t) => t.id === next))
    if (!drop) continue
    const trunkX = p.x + p.w / 2
    const busY = busYOf(drops, levelGap)
    const points: Point[] = [{ x: trunkX, y: p.y + p.h }, { x: trunkX, y: busY }, { x: drop.x, y: busY }]
    const tick = drop.ticks?.find((t) => t.id === next)
    if (tick) points.push({ x: drop.x, y: tick.y }, { x: tick.to, y: tick.y })
    else points.push({ x: drop.x, y: drop.top })
    parts.push(roundedPath(points, R))
  }
  return parts.length > 0 ? parts.join(' ') : null
}

/** The open cards whose lines hang below `root`, it among them: what lights with it. */
export function subtreeParents(segments: Segments, root: string): Set<string> {
  const out = new Set<string>()
  const visit = (id: string) => {
    const segs = segments.get(id)
    if (!segs || out.has(id)) return
    out.add(id)
    for (const seg of segs) {
      if (seg.kind === 'branch') visit(seg.id)
      else for (const column of seg.columns) for (const kid of column) visit(kid)
    }
  }
  visit(root)
  return out
}
