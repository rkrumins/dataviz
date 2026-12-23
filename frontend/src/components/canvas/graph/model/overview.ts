/**
 * The board seen from far away: a few blocks to read it by. Islands: each entity at the top of the
 * board (its island, or its card). Tree: each depth's lane. Flow: each column, and the grid of the
 * cards no lineage links. Each block says how much is in it — the entities drawn inside it — and
 * the relationships inside it, into it and out of it (the lines drawn: what the legend hides is not
 * counted). Pure.
 */
import type { BoardLayout, Box } from '../layout/board'
import type { BoardLine } from './lines'
import type { Arrangement, VisibleTree } from './types'

export interface OverviewBlock {
  id: string
  box: Box
  /** The entity it stands for (Islands); else what it is named ("Systems", "Sources"). */
  entity?: string
  title?: string
  /** Entities drawn inside it. */
  entities: number
  /** Relationships with both ends inside it, and those crossing its edge in and out (in flows). */
  inside: number
  in: number
  out: number
}

export interface OverviewInput {
  arrangement: Arrangement
  tree: VisibleTree
  layout: BoardLayout & { columns?: readonly { x: number; w: number }[]; grid?: { x: number; y: number; w: number } }
  lines: readonly BoardLine[]
  /** A Tree lane's name ("Systems"); a Flow column's ("Sources"), by its place among them (-1: the
   *  grid of the unlinked). */
  laneTitle?: (depth: number) => string
  columnTitle?: (index: number, columns: number) => string
}

const union = (boxes: readonly Box[]): Box => {
  const x = Math.min(...boxes.map((b) => b.x))
  const y = Math.min(...boxes.map((b) => b.y))
  return { x, y, w: Math.max(...boxes.map((b) => b.x + b.w)) - x, h: Math.max(...boxes.map((b) => b.y + b.h)) - y }
}

export function overviewBlocks({ arrangement, tree, layout, lines, laneTitle, columnTitle }: OverviewInput): OverviewBlock[] {
  // Each drawn node → its block.
  const blockOf = new Map<string, string>()
  const members = new Map<string, string[]>()
  const join = (block: string, id: string) => {
    blockOf.set(id, block)
    const list = members.get(block)
    if (list) list.push(id)
    else members.set(block, [id])
  }
  const blocks: OverviewBlock[] = []
  const blank = (id: string, box: Box, named: Partial<OverviewBlock>): OverviewBlock => ({ id, box, entities: 0, inside: 0, in: 0, out: 0, ...named })

  if (arrangement === 'nested') {
    const below = (id: string, block: string) => {
      join(block, id)
      for (const kid of tree.children.get(id) ?? []) below(kid, block)
    }
    for (const root of tree.roots) {
      const box = layout.absolute.get(root)
      if (!box || tree.items.get(root)?.kind !== 'entity') continue
      below(root, root)
      blocks.push(blank(root, box, { entity: root }))
    }
  } else if (arrangement === 'tree') {
    for (const lane of layout.lanes ?? []) {
      const id = `lane:${lane.depth}`
      const inLane = [...layout.absolute].filter(([, b]) => b.y >= lane.y - 0.5 && b.y < lane.y + lane.h + 0.5)
      if (inLane.length === 0) continue
      for (const [node] of inLane) join(id, node)
      const span = union(inLane.map(([, b]) => b))
      blocks.push(blank(id, { x: span.x, y: lane.y, w: span.w, h: lane.h }, { title: laneTitle?.(lane.depth) }))
    }
  } else {
    const columns = layout.columns ?? []
    columns.forEach((c, i) => {
      const id = `column:${i}`
      const inColumn = [...layout.absolute].filter(([, b]) => b.x === c.x && (!layout.grid || b.y < layout.grid.y))
      if (inColumn.length === 0) return
      for (const [node] of inColumn) join(id, node)
      blocks.push(blank(id, union(inColumn.map(([, b]) => b)), { title: columnTitle?.(i, columns.length) }))
    })
    if (layout.grid) {
      const inGrid = [...layout.absolute].filter(([, b]) => b.y >= layout.grid!.y)
      if (inGrid.length > 0) {
        for (const [node] of inGrid) join('grid', node)
        blocks.push(blank('grid', union(inGrid.map(([, b]) => b)), { title: columnTitle?.(-1, columns.length) }))
      }
    }
  }

  const byId = new Map(blocks.map((b) => [b.id, b]))
  for (const [block, ids] of members) {
    const b = byId.get(block)
    if (b) b.entities = ids.filter((id) => tree.items.get(id)?.kind === 'entity').length
  }
  for (const l of lines) {
    const s = blockOf.get(l.source.node)
    const t = blockOf.get(l.target.node)
    if (s && s === t) byId.get(s)!.inside += l.weight
    else {
      if (s) byId.get(s)!.out += l.weight
      if (t) byId.get(t)!.in += l.weight
    }
  }
  return blocks
}

/** A label's footprint on screen (it keeps its size whatever the zoom), and its inset in its block. */
export const LABEL = { w: 176, h: 26, inset: 8 }

/** Which blocks carry their label at this zoom, as a map's labels are placed: the biggest block
 *  first, each label clear of the ones placed before it; a block too small on screen carries none
 *  (it still says what it is when pointed at). */
export function placeLabels(blocks: readonly OverviewBlock[], zoom: number): Set<string> {
  const placed: Box[] = []
  const out = new Set<string>()
  for (const b of [...blocks].sort((a, c) => c.box.w * c.box.h - a.box.w * a.box.h)) {
    // Too small to see — but a level's band may be thin: its label reaches past it, as a map's does.
    if (b.box.w * zoom < 24 || b.box.h * zoom < 4) continue
    const r = { x: b.box.x * zoom + LABEL.inset, y: b.box.y * zoom + LABEL.inset, w: LABEL.w, h: LABEL.h }
    if (placed.some((p) => r.x < p.x + p.w && p.x < r.x + r.w && r.y < p.y + p.h && p.y < r.y + r.h)) continue
    placed.push(r)
    out.add(b.id)
  }
  return out
}
