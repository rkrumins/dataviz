/**
 * The board at scale, as properties over random estates and boards (gen.ts). Whatever is loaded,
 * open, focused or pinned:
 * - nothing overlaps, in any arrangement, and React Flow is handed each node where the layout put it;
 * - the model draws each entity once, within its budget and its depth cap;
 * - the store's order changes nothing;
 * - opening a card moves only what holds it (Islands);
 * - the navigator lists each row once, and every step of the focus.
 *
 * `GX_PROP_RUNS` sets the runs (20 on a pull request); `GX_PROP_SEED` replays a failed one.
 */
import fc from 'fast-check'
import { describe, expect, it } from 'vitest'
import { layoutBoard, newLayoutCache, type BoardLayout, type LayoutOptions } from '../../layout/board'
import { FlowMemory, flowItems, layoutFlow } from '../../layout/flow'
import { geometryCheck, type GeoNode } from '../../layout/geometryCheck'
import { boardTokens } from '../../layout/tokens'
import { DEPTH_MAX, moreTileId, type Arrangement, type VisibleItem, type VisibleTree } from '../../model/types'
import { buildVisibleTree } from '../../model/visibleModel'
import { navigatorRows } from '../../navigator/navigatorRows'
import { Z, newFlowCache, toFlowNodes, type BoardNode } from '../../toFlow'
import { boardShapes, buildBoard, buildEstate, estatesAndBoards, modelInput, oneParentShapes, PROP, reordered, shapes, timeoutFor, type Board } from './gen'

const ARRANGEMENTS: readonly Arrangement[] = ['nested', 'tree', 'flow']

function layoutOf(vt: VisibleTree, board: Board, arrangement: Arrangement, cache?: LayoutOptions['cache']): BoardLayout {
  if (arrangement === 'flow') {
    const tokens = boardTokens(board.density, { idLine: board.idLine, pathLine: true })
    return layoutFlow({ tree: vt, tokens, edges: board.flowEdges(flowItems(vt).items), memory: new FlowMemory(), settled: true })
  }
  const tokens = boardTokens(board.density, { idLine: board.idLine, pathLine: false })
  return layoutBoard(arrangement, {
    tree: vt, tokens, direction: board.direction, siblingEdges: board.siblingEdges, pins: board.pins,
    scopeRootId: board.scope.at(-1) ?? null, featured: board.featured, cache,
  })
}

/** What React Flow is handed, checked as the harness checks the live board (`__gxCheck`): each node
 *  where the layout put it, stacked as React Flow stacks it — a child at least one above what holds
 *  it — no two overlapping, every child inside what holds it, every open frame under the lines. */
function drawnProblems(vt: VisibleTree, layout: BoardLayout, arrangement: Arrangement, board: Board) {
  const nested = arrangement === 'nested'
  const nodes = toFlowNodes(vt, layout, arrangement, board.direction, newFlowCache())
  const byId = new Map(nodes.map((n) => [n.id, n]))
  const placed = new Map<string, { x: number; y: number; z: number }>()
  const place = (n: BoardNode): { x: number; y: number; z: number } => {
    const known = placed.get(n.id)
    if (known) return known
    const own = n.zIndex ?? 0
    const parent = n.parentId ? byId.get(n.parentId) : undefined
    const p = parent && place(parent)
    const at = p
      ? { x: p.x + n.position.x, y: p.y + n.position.y, z: p.z >= own ? p.z + 1 : own }
      : { x: n.position.x, y: n.position.y, z: own }
    placed.set(n.id, at)
    return at
  }
  const geo: GeoNode[] = nodes.map((n) => {
    const { x, y, z } = place(n)
    const frame = nested && n.data.kind === 'entity' && n.data.entity.display === 'frame'
    return { id: n.id, parent: nested ? n.parentId ?? null : null, x, y, w: n.width ?? 0, h: n.height ?? 0, z, frame }
  })
  return geometryCheck(geo, { nested, expected: layout.absolute, layers: { frames: Z.structure, cards: Z.card } }).problems
}

/** What the model draws, held to its rules. */
function modelProblems(vt: VisibleTree, board: Board): string[] {
  const problems: string[] = []
  const scopeRoot = board.scope.at(-1) ?? null
  const depthMax = board.depthMax ?? DEPTH_MAX
  const roots = new Set(vt.roots)
  if (scopeRoot != null && vt.items.has(scopeRoot)) problems.push(`the focus ${scopeRoot} is drawn`)
  for (const id of [...vt.roots, ...[...vt.children.values()].flat()]) if (!vt.items.has(id)) problems.push(`${id} is listed, not drawn`)
  for (const item of vt.items.values()) {
    const parent = item.parentId != null ? vt.items.get(item.parentId) : undefined
    if (item.kind !== 'row') {
      const listed = item.parentId == null ? roots.has(item.id) : vt.children.get(item.parentId)?.includes(item.id)
      if (!listed) problems.push(`${item.id} is drawn but not listed where it sits`)
    }
    if (item.parentId != null && !parent) problems.push(`${item.id} sits in ${item.parentId}, which is not drawn`)
    if (item.depth !== (parent ? parent.depth + 1 : 0)) problems.push(`${item.id} at depth ${item.depth} in ${item.parentId}`)
    if (item.kind === 'entity') {
      if (item.expanded && item.depth >= depthMax) problems.push(`${item.id} open at depth ${item.depth}, cap ${depthMax}`)
      if (item.tooDeep && item.depth < depthMax) problems.push(`${item.id} too deep at depth ${item.depth}, cap ${depthMax}`)
    }
    if (item.kind === 'alias') {
      const real = vt.items.get(item.of)
      if (item.loop) {
        const above: string[] = []
        for (let p: VisibleItem | undefined = parent; p; p = p.parentId != null ? vt.items.get(p.parentId) : undefined) above.push(p.id)
        if (item.of !== scopeRoot && !above.includes(item.of)) problems.push(`loop tile ${item.id}: ${item.of} is neither above it nor the focus`)
      } else if (!real || (real.kind !== 'entity' && real.kind !== 'row') || real.parentId !== item.owner) {
        // Drawn in its owner: a card, or a row of the table that owns it.
        problems.push(`alias ${item.id}: ${item.of} is not drawn in ${item.owner}`)
      }
    }
  }
  if (board.drawMax != null && vt.budget) {
    const drawn = [...vt.items.values()].filter((i) => i.kind !== 'row')
    const keptIds = new Set([...board.kept.values()].flatMap((set) => [...set]))
    const kept = drawn.filter((i) => keptIds.has(i.id) || (i.kind === 'alias' && keptIds.has(i.of))).length
    // A container opened with no room left draws its tile all the same.
    const tilesPast = [...vt.budget.grants].filter(([id, g]) => g.got === 0 && vt.items.has(moreTileId(id))).length
    if (drawn.length > board.drawMax + tilesPast + kept) problems.push(`${drawn.length} drawn, room ${board.drawMax} + ${tilesPast} tiles + ${kept} kept`)
  }
  return problems
}

/** Every entity drawn: as a card, or as a row of a table. */
const entityIds = (vt: VisibleTree) => [...vt.items.values()].filter((i) => i.kind === 'entity' || i.kind === 'row').map((i) => i.id).sort()

describe('the board at scale', () => {
  it('nothing overlaps, in any arrangement, and the model keeps its rules', () => {
    fc.assert(fc.property(estatesAndBoards, ([s, b]) => {
      const est = buildEstate(s)
      const board = buildBoard(est, b)
      const vt = buildVisibleTree(modelInput(est, board))
      expect(modelProblems(vt, board)).toEqual([])
      for (const arrangement of ARRANGEMENTS) {
        expect({ arrangement, problems: drawnProblems(vt, layoutOf(vt, board, arrangement), arrangement, board) })
          .toEqual({ arrangement, problems: [] })
      }
    }), PROP)
  }, timeoutFor(1500))

  it('the store’s order changes nothing: with one parent each the same board; else the same entities', () => {
    fc.assert(fc.property(fc.oneof(oneParentShapes, shapes), boardShapes, (s, b) => {
      const est = buildEstate(s)
      const other = reordered(est, s.seed)
      const board = buildBoard(est, b)
      if (est.oneParent) {
        const one = buildVisibleTree(modelInput(est, board))
        const two = buildVisibleTree(modelInput(other, board))
        expect([...two.items.keys()]).toEqual([...one.items.keys()])
        expect(two).toEqual(one)
        for (const arrangement of ARRANGEMENTS) {
          expect([...layoutOf(two, board, arrangement).absolute]).toEqual([...layoutOf(one, board, arrangement).absolute])
        }
      } else {
        // Which parent draws a shared child follows the store's order — a card in one, a row of a
        // table in another; what is drawn does not, so long as nothing is cut by the budget or the
        // depth cap, which the drawing parent's place sets.
        const free = { ...board, drawMax: undefined, depthMax: undefined }
        expect(entityIds(buildVisibleTree(modelInput(other, free)))).toEqual(entityIds(buildVisibleTree(modelInput(est, free))))
      }
    }), PROP)
  }, timeoutFor(1500))

  it('Islands: opening a closed card arranges again only it, what it holds, what holds it, and the top', () => {
    fc.assert(fc.property(oneParentShapes, boardShapes, fc.nat(), (s, b, pick) => {
      const est = buildEstate(s)
      const board = buildBoard(est, b)
      const before = buildVisibleTree(modelInput(est, board))
      const closed = [...before.items.values()].filter((i) => i.kind === 'entity' && i.isContainer && !i.expanded)
      if (closed.length === 0) return
      const x = closed[pick % closed.length].id
      const cache = newLayoutCache()
      layoutOf(before, board, 'nested', cache)
      const was = new Map(cache)
      const after = buildVisibleTree(modelInput(est, { ...board, expanded: new Set([...board.expanded, x]) }))
      layoutOf(after, board, 'nested', cache)
      // What it holds (opened before, it opens again with it), and what holds it.
      const may = new Set(['__top__'])
      const under = (id: string) => { may.add(id); for (const k of after.children.get(id) ?? []) under(k) }
      under(x)
      for (let p = after.items.get(x)?.parentId; p != null; p = after.items.get(p)?.parentId) may.add(p)
      const moved = [...cache].filter(([id, entry]) => was.get(id) !== entry && !may.has(id)).map(([id]) => id)
      expect({ opened: x, moved }).toEqual({ opened: x, moved: [] })
    }), PROP)
  }, timeoutFor(1000))

  it('the navigator lists each row once, and every loaded step of the focus', () => {
    fc.assert(fc.property(estatesAndBoards, ([s, b]) => {
      const est = buildEstate(s)
      const board = buildBoard(est, b)
      const input = modelInput(est, board)
      const nav = navigatorRows({
        nodes: est.nodes, nodeIndex: input.nodeIndex, containment: input.containment, expanded: board.expanded,
        scope: board.scope, visible: buildVisibleTree(input), canContain: input.canContain,
        pagerHasMore: input.pagerHasMore, nameOf: (id) => id, depthMax: board.depthMax,
      })
      const seen = new Set<string>()
      expect(nav.rows.filter((r) => seen.has(r.id) || !seen.add(r.id)).map((r) => r.id)).toEqual([])
      const unlisted = board.scope.filter((step) => input.nodeIndex.has(step) && !nav.rows.some((r) => r.kind === 'entity' && r.id === step))
      expect(unlisted).toEqual([])
    }), PROP)
  }, timeoutFor(1000))
})

