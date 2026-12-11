/**
 * A trace on the board: one lane, each chain under its highest walked ancestor; a card's count and
 * its "+N more" only ever about its children on the lineage; the top and every container windowed,
 * and past the drawing budget the deepest close first — never what holds a traced entity; each card
 * in the column of the nearest hop inside it, by the Lens's rule; the trace's wires drawn where
 * their ends are, merged per pair, keeping their objects when they come out the same.
 */
import { describe, expect, it } from 'vitest'
import type { LensWalkModel, LensWalkNode } from '@/components/canvas/context-view/lens/closure-adapter'
import { buildTraceView, type TraceCard, type TraceView } from '@/hooks/lib/traceViewModel'
import { cfoEstate, coarseCellsEstate, tableEstate } from '@/test/fixtures/traceEstates'
import { FlowMemory, layoutFlow } from '../layout/flow'
import { boardTokens } from '../layout/tokens'
import { moreTileId } from '../model/types'
import { buildVisibleTree } from '../model/visibleModel'
import { nextWindow } from '../state/explorerStore'
import {
  cardHops, TRACE_LAYER_ID, TRACE_LAYERS, TRACE_PLACEMENT, traceFrame, traceFrameLines,
  type TraceFrameOptions, type TraceSides,
} from '../trace/traceBoard'

const BOTH: TraceSides = { showUpstream: true, showDownstream: true, depthUp: 25, depthDown: 25 }

/** The trace's view as the board asks for it: one lane, nothing the view places. */
function traced(model: LensWalkModel, focus: string, open: readonly string[], sides: TraceSides = BOTH): TraceView {
  return buildTraceView({
    model, focusUrn: focus, layers: TRACE_LAYERS, assignments: {}, viewIsCurated: false,
    traceExpansion: new Set(open), ...sides, placement: TRACE_PLACEMENT,
  })
}

function board(view: TraceView, open: readonly string[], seeds: readonly string[], over: Partial<TraceFrameOptions> = {}) {
  const frame = traceFrame(view, { expanded: new Set(open), windows: {}, seeds, drawMax: 4_000, canContain: () => [], ...over })
  const tree = buildVisibleTree(frame.input)
  const projection = traceFrameLines(view, tree, frame.parentOf)
  const line = (id: string) => projection.lines.find((l) => l.id === id)
  return { frame, tree, projection, line }
}

// ── Estates ────────────────────────────────────────────────────────────

const wn = (urn: string, type: string, childCount = 0): LensWalkNode => ({
  id: urn, type: 'default', position: { x: 0, y: 0 },
  data: { urn, label: urn, type, childCount }, urn, displayName: urn, entityType: type,
}) as unknown as LensWalkNode
const raw = (s: string, t: string) => ({ id: `r:${s}>${t}`, sourceUrn: s, targetUrn: t, edgeType: 'TRANSFORMS', kind: 'raw' as const, weight: null })
const has = (p: string, c: string) => ({ sourceUrn: p, targetUrn: c })

function walked(focusUrn: string, nodes: LensWalkNode[], containmentEdges: ReturnType<typeof has>[], lineageEdges: ReturnType<typeof raw>[], down: string[] = [], up: string[] = []): LensWalkModel {
  return {
    focusUrn, nodes, containmentEdges, lineageEdges,
    upstreamUrns: new Set(up), downstreamUrns: new Set(down),
    frontierUp: [], frontierDown: [], truncated: false, truncationReason: null, seedTruncated: false, seedCursor: null,
  }
}

const pad = (n: number, width: number) => String(n).padStart(width, '0')

/** The focus column `f` (table `ft` in `FOCUS`) feeding one column in each of `tables` tables of
 *  each of `roots` roots — or `columns` columns of each table. */
function wide(roots: number, tables: number, columns = 1): LensWalkModel {
  const nodes = [wn('FOCUS', 'container', 1), wn('ft', 'dataset', 1), wn('f', 'schemaField')]
  const containment = [has('FOCUS', 'ft'), has('ft', 'f')]
  const lineage: ReturnType<typeof raw>[] = []
  const down: string[] = []
  for (let r = 0; r < roots; r++) {
    const root = `r${pad(r, 3)}`
    nodes.push(wn(root, 'container', tables))
    for (let t = 0; t < tables; t++) {
      const table = `${root}.t${pad(t, 2)}`
      nodes.push(wn(table, 'dataset', columns))
      containment.push(has(root, table))
      for (let c = 0; c < columns; c++) {
        const col = `${table}.c${pad(c, 2)}`
        nodes.push(wn(col, 'schemaField'))
        containment.push(has(table, col))
        lineage.push(raw('f', col))
        down.push(col)
      }
    }
  }
  return walked('f', nodes, containment, lineage, down)
}

// ── The frame ──────────────────────────────────────────────────────────

describe('the trace’s frame', () => {
  it('is one lane, each chain under its highest walked ancestor — nothing outside it', () => {
    const v = traced(cfoEstate().model, 'cfo', [])
    expect(v.lanes.map((l) => l.layerId)).toEqual([TRACE_LAYER_ID])
    expect(v.lanes[0].roots.map((r) => r.id)).toEqual(['snowflake', 'tableau'])
    expect(v.outsideView).toBe(0)
  })

  it('counts a card’s children on the lineage, so its "+N more" is never about the rest', () => {
    const open = ['snowflake', 'REPORTING', 'rpt']
    const v = traced(cfoEstate().model, 'cfo', open)
    const b = board(v, open, ['cfo'])
    // rpt holds two columns; one carries lineage here.
    expect(v.lanes[0].cards.get('rpt')!.childCount).toBe(2)
    expect(b.tree.items.get('rpt')).toMatchObject({ display: 'rows', rows: ['rpt.gross'], hiddenChildren: 0, childCount: 1 })
    expect(b.tree.items.has(moreTileId('rpt'))).toBe(false)
  })

  it('windows a container’s children on the lineage, and Show more widens the trace’s own window', () => {
    const open = ['FOCUS', 'ft', 'r000', 'r000.t00']
    const v = traced(wide(1, 1, 30), 'f', open)
    const table = 'r000.t00'
    const narrow = board(v, open, ['f'])
    expect(narrow.tree.items.get(table)).toMatchObject({ display: 'rows', hiddenChildren: 18 })
    // The flows into the columns past the window land on its footer, as one line.
    expect(narrow.line(`ft#row:f>${table}#more`)).toMatchObject({ weight: 18, partial: true })
    expect(narrow.line(`ft#row:f>${table}#row:${table}.c00`)).toMatchObject({ weight: 1, partial: false })

    const wider = board(v, open, ['f'], { windows: { [table]: nextWindow(undefined, 'rows', 30) } })
    expect(wider.tree.items.get(table)).toMatchObject({ hiddenChildren: 0 })
    expect(wider.line(`ft#row:f>${table}#more`)).toBeUndefined()
  })

  it('draws the roots nearest the focus at the top, the rest behind its "+N more"', () => {
    const v = traced(wide(250, 1), 'f', [])
    const b = board(v, [], ['f'])
    expect(b.tree.roots).toHaveLength(201)
    expect(b.tree.roots[0]).toBe('FOCUS')
    expect(b.tree.items.get(moreTileId(null))).toMatchObject({ kind: 'more', hidden: 51 })
    expect(b.tree.items.has('r249')).toBe(false)
    // Their flows meet the tile.
    expect(b.line(`FOCUS>${moreTileId(null)}`)).toMatchObject({ weight: 51, partial: true })
    expect(b.line('FOCUS>r000')).toMatchObject({ weight: 1 })
  })

  it('always draws what was traced: each window on the way to a seed opens as far as it', () => {
    const open = ['FOCUS', 'ft', 'r000', 'r000.t25']
    const v = traced(wide(1, 30, 30), 'f', open)
    // A second seed, the 21st column of the 26th table: past both windows.
    const seed = 'r000.t25.c20'
    const b = board(v, open, ['f', seed])
    expect(b.frame.input.windows).toMatchObject({ r000: 26, 'r000.t25': 21 })
    expect(b.tree.items.get('r000')).toMatchObject({ hiddenChildren: 4 })
    expect(b.tree.items.get('r000.t25')).toMatchObject({ display: 'rows', hiddenChildren: 9 })
    expect(b.tree.items.get(seed)).toMatchObject({ kind: 'row' })
    // A window the reader widened further stays as wide.
    const wider = board(v, open, ['f', seed], { windows: { 'r000.t25': 30 } })
    expect(wider.frame.input.windows['r000.t25']).toBe(30)
  })

  it('reports its roots in the order its top draws them: nearest the focus first, then what its "+N more" holds', () => {
    const v = traced(wide(250, 1), 'f', [])
    const b = board(v, [], ['f'])
    expect(b.frame.roots).toHaveLength(251)
    expect(b.frame.roots.slice(0, 200)).toEqual(b.tree.roots.filter((id) => id !== moreTileId(null)))
    expect(b.frame.roots.slice(200)).toEqual(Array.from({ length: 51 }, (_, i) => `r${pad(199 + i, 3)}`))
  })

  it('closes the deepest open containers past the drawing budget, nearest kept longest — never what holds a seed', () => {
    const open = ['FOCUS', 'ft', ...Array.from({ length: 10 }, (_, r) => `r${pad(r, 3)}`)]
    const v = traced(wide(10, 10), 'f', open)
    const b = board(v, open, ['f'], { drawMax: 40 })
    expect(b.frame.closed).toBe(8)
    expect([...b.frame.input.expanded].sort()).toEqual(['FOCUS', 'ft', 'r000', 'r001'])
    expect(b.tree.items.size).toBeLessThanOrEqual(40)

    const tight = board(v, open, ['f'], { drawMax: 5 })
    expect([...tight.frame.input.expanded].sort()).toEqual(['FOCUS', 'ft'])
    expect(tight.frame.closed).toBe(10)
    expect(tight.tree.items.has('f')).toBe(true)
  })

  it('ends where containment runs in a circle', () => {
    const card = (id: string, parentId: string | null, hop: number): TraceCard => ({
      id, urn: id, label: id, type: 'container', parentId, depth: parentId ? 1 : 0, childCount: 1, onLineage: 1,
      expanded: true, hop, hopUp: null, hopDown: hop, role: 'down', data: { urn: id, label: id, type: 'container' },
    })
    const a = card('A', null, 1)
    const view: TraceView = {
      lanes: [{ layerId: TRACE_LAYER_ID, roots: [a], cards: new Map([['A', a], ['B', card('B', 'A', 2)]]), childrenOf: new Map([['A', ['B']], ['B', ['A']]]) }],
      visible: new Set(['A', 'B']), wires: [], outsideView: 0, counts: { up: 0, down: 2 },
    }
    const b = board(view, ['A', 'B'], [])
    expect(b.tree.items.get('B')?.parentId).toBe('A')
    expect(cardHops(view, b.tree, BOTH).get('A')).toBe(1)
  })
})

// ── Hops ───────────────────────────────────────────────────────────────

describe('the column each card stands in', () => {
  it('is the nearest hop inside it: what holds the focus 0, upstream negative, downstream positive', () => {
    const { model } = tableEstate()
    const closed = traced(model, 'orders', [])
    expect(Object.fromEntries(cardHops(closed, board(closed, [], ['orders']).tree, BOTH))).toEqual({ FIN: -1, MART: 1, RAW: 0 })

    const all = ['RAW', 'orders', 'MART', 'sales', 'FIN', 'ledger']
    const open = traced(model, 'orders', all)
    expect(Object.fromEntries(cardHops(open, board(open, all, ['orders']).tree, BOTH)))
      .toEqual({ FIN: -1, ledger: -1, RAW: 0, orders: 0, MART: 1, sales: 1 })
  })

  it('counts only the sides the trace shows, within their depth', () => {
    const { model } = tableEstate()
    const up = traced(model, 'orders', [], { ...BOTH, showDownstream: false })
    expect(Object.fromEntries(cardHops(up, board(up, [], ['orders']).tree, { ...BOTH, showDownstream: false }))).toEqual({ FIN: -1, RAW: 0 })

    // A circle f → a → x → b → c → f, each column in a table of its own: x is two hops down, three up.
    const ring = ['a', 'x', 'b', 'c']
    const nodes = [wn('FOCUS', 'container', 1), wn('f', 'schemaField')]
    const containment = [has('FOCUS', 'f')]
    for (const col of ring) {
      nodes.push(wn(col.toUpperCase(), 'dataset', 1), wn(col, 'schemaField'))
      containment.push(has(col.toUpperCase(), col))
    }
    const path = ['f', ...ring, 'f']
    const circle = walked('f', nodes, containment, path.slice(1).map((t, i) => raw(path[i], t)), ring, ring)
    const deep = traced(circle, 'f', [])
    expect(Object.fromEntries(cardHops(deep, board(deep, [], ['f']).tree, BOTH))).toEqual({ FOCUS: 0, A: 1, X: 2, B: -2, C: -1 })
    // Downstream one hop deep, x lies past it: it stands where the trace reaches it, upstream.
    const near = { ...BOTH, depthDown: 1 }
    const shallow = traced(circle, 'f', [], near)
    expect(Object.fromEntries(cardHops(shallow, board(shallow, [], ['f']).tree, near))).toEqual({ FOCUS: 0, A: 1, X: -3, B: -2, C: -1 })
  })

  it('puts a partner as far upstream as downstream on the downstream side — upstream when downstream is off', () => {
    // f → x → f: one hop either way.
    const loop = walked('f', [wn('FOCUS', 'container', 1), wn('f', 'schemaField'), wn('X', 'container', 1), wn('x', 'schemaField')],
      [has('FOCUS', 'f'), has('X', 'x')], [raw('f', 'x'), raw('x', 'f')], ['x'], ['x'])
    // X opens as a rows card: it stands at its rows' nearest hop.
    const both = traced(loop, 'f', ['X'])
    const b = board(both, ['X'], ['f'])
    expect(b.tree.items.get('X')).toMatchObject({ display: 'rows', rows: ['x'] })
    expect(cardHops(both, b.tree, BOTH).get('X')).toBe(1)
    const upOnly = { ...BOTH, showDownstream: false }
    const up = traced(loop, 'f', ['X'], upOnly)
    expect(cardHops(up, board(up, ['X'], ['f']).tree, upOnly).get('X')).toBe(-1)
  })

  it('stands a "+N more" at the nearest hop among the cards it stands for', () => {
    // P's first twelve tables are one hop from f; its thirteenth, past the window, two (through x).
    const nodes = [wn('FOCUS', 'container', 2), wn('f', 'schemaField'), wn('x', 'schemaField'), wn('P', 'container', 13)]
    const containment = [has('FOCUS', 'f'), has('FOCUS', 'x')]
    const lineage = [raw('f', 'x')]
    for (let t = 0; t < 13; t++) {
      const table = `P.t${pad(t, 2)}`
      nodes.push(wn(table, 'dataset', 1), wn(`${table}.c`, 'schemaField'))
      containment.push(has('P', table), has(table, `${table}.c`))
      lineage.push(t < 12 ? raw('f', `${table}.c`) : raw('x', `${table}.c`))
    }
    const v = traced(walked('f', nodes, containment, lineage, ['x', ...Array.from({ length: 13 }, (_, t) => `P.t${pad(t, 2)}.c`)]), 'f', ['P'])
    const b = board(v, ['P'], ['f'])
    const hops = cardHops(v, b.tree, BOTH)
    expect(hops.get('P.t00')).toBe(1)
    expect(b.tree.items.has('P.t12')).toBe(false)
    expect(hops.get(moreTileId('P'))).toBe(2)
  })
})

describe('the trace in Flow', () => {
  it('stands each card in its hop’s column: upstream left of the focus, downstream right', () => {
    const all = ['RAW', 'orders', 'MART', 'sales', 'FIN', 'ledger']
    const v = traced(tableEstate().model, 'orders', all)
    const b = board(v, all, ['orders'])
    const hops = cardHops(v, b.tree, BOTH)
    const memory = new FlowMemory()
    const layout = layoutFlow({ tree: b.tree, tokens: boardTokens('comfortable', { pathLine: true }), edges: [], memory, settled: true, columnOf: (id) => hops.get(id) ?? 0 })
    const x = (id: string) => layout.absolute.get(id)!.x
    expect(x('ledger')).toBeLessThan(x('orders'))
    expect(x('orders')).toBeLessThan(x('sales'))
    expect(layout.columns.map((c) => c.hop)).toEqual([-1, 0, 1])
    expect(memory.size).toBe(0)
  })
})

// ── Lines ──────────────────────────────────────────────────────────────

describe('the trace’s lines', () => {
  it('draws each wire between the rows and cards its ends are drawn on', () => {
    const all = ['RAW', 'orders', 'MART', 'sales', 'FIN', 'ledger']
    const b = board(traced(tableEstate().model, 'orders', all), all, ['orders'])
    expect(b.projection.lines.map((l) => l.id)).toEqual([
      'ledger#row:ledger.amt>orders#row:orders.amt',
      'orders#row:orders.amt>sales#row:sales.amt',
      'orders#row:orders.id>sales#row:sales.id',
    ])
    expect(b.projection.lines.every((l) => l.weight === 1 && !l.rollup && !l.partial && l.kind === 'lineage')).toBe(true)
    expect(b.line('ledger#row:ledger.amt>orders#row:orders.amt')).toMatchObject({ sourceEntity: 'ledger.amt', targetEntity: 'orders.amt' })
  })

  it('meets a closed partner at its card', () => {
    const open = ['RAW', 'orders']
    const b = board(traced(tableEstate().model, 'orders', open), open, ['orders'])
    expect(b.projection.lines.map((l) => l.id)).toEqual([
      'FIN>orders#row:orders.amt',
      'orders#row:orders.amt>MART',
      'orders#row:orders.id>MART',
    ])
  })

  it('takes a wire to a root the top leaves out to the top’s "+N more"', () => {
    const open = ['RAW', 'orders']
    const b = board(traced(tableEstate().model, 'orders', open), open, ['orders'], { top: 2 })
    expect(b.tree.items.has('MART')).toBe(false)
    expect(b.line(`orders#row:orders.id>${moreTileId(null)}`)).toMatchObject({ weight: 1, partial: true })
    expect(b.line('FIN>orders#row:orders.amt')).toBeDefined()
  })

  it('draws a summary — a roll-up the raw rows have not replaced — as a roll-up', () => {
    const { model } = coarseCellsEstate()
    const open = ['dept', 'ledger_db', 'orders_db']
    const b = board(traced(model, 'orders', open), open, ['orders'])
    // Both databases hold only tables, so they open as rows cards.
    expect(b.line('orders_db#row:orders>ledger_db#row:journal')).toMatchObject({ weight: 30, rollup: true })
    expect(b.line('orders_db#row:orders>ledger_db#row:balances')).toMatchObject({ weight: 10, rollup: true })
  })

  it('keeps what comes out the same: the projection whole, else each line that did', () => {
    const { model } = tableEstate()
    const all = ['RAW', 'orders', 'MART', 'sales', 'FIN', 'ledger']
    const v = traced(model, 'orders', all)
    const b = board(v, all, ['orders'])
    expect(traceFrameLines(v, b.tree, b.frame.parentOf, b.projection)).toBe(b.projection)

    const fewer = all.filter((id) => id !== 'sales')
    const v2 = traced(model, 'orders', fewer)
    const b2 = board(v2, fewer, ['orders'])
    const next = traceFrameLines(v2, b2.tree, b2.frame.parentOf, b.projection)
    expect(next).not.toBe(b.projection)
    const kept = 'ledger#row:ledger.amt>orders#row:orders.amt'
    expect(next.lines.find((l) => l.id === kept)).toBe(b.line(kept))
    expect(next.lines.map((l) => l.id)).toContain('orders#row:orders.id>sales')
  })
})

describe('a card on the trace’s board', () => {
  it('is the same node object while it holds as many on the lineage', () => {
    const open = ['RAW', 'orders']
    const v = traced(tableEstate().model, 'orders', open)
    const a = traceFrame(v, { expanded: new Set(open), windows: {}, seeds: ['orders'], drawMax: 4_000, canContain: () => [] })
    const b = traceFrame(v, { expanded: new Set(), windows: {}, seeds: ['orders'], drawMax: 4_000, canContain: () => [] })
    expect(b.input.nodeIndex.get('orders')).toBe(a.input.nodeIndex.get('orders'))
    expect(a.input.nodeIndex.get('orders')!.data.childCount).toBe(2)
  })
})

describe('a trace of very many', () => {
  it('takes a lane of 200,000 roots, its top drawing the nearest 200 and the rest behind its "+N more"', () => {
    const cards = new Map<string, TraceCard>()
    const roots: TraceCard[] = []
    for (let i = 0; i < 200_000; i++) {
      const id = `r${pad(i, 6)}`
      const hop = 1 + (i % 5)
      const card: TraceCard = {
        id, urn: id, label: id, type: 'table', parentId: null, depth: 0, childCount: 0, onLineage: 0,
        expanded: false, hop, hopUp: null, hopDown: hop, role: 'down', data: {},
      }
      cards.set(id, card)
      roots.push(card)
    }
    const view: TraceView = {
      lanes: [{ layerId: TRACE_LAYER_ID, roots, cards, childrenOf: new Map() }],
      visible: new Set(cards.keys()), wires: [], outsideView: 0, counts: { up: 0, down: roots.length },
    }
    const frame = traceFrame(view, { expanded: new Set(), windows: {}, seeds: [], drawMax: 4_000, canContain: () => [] })
    expect(frame.roots).toHaveLength(200_000)
    expect(frame.input.topMore).toEqual({ hidden: 199_800 })
    const tree = buildVisibleTree(frame.input)
    expect(tree.roots).toHaveLength(201)
    expect(tree.roots.at(-1)).toBe(moreTileId(null))
    // Nearest the focus first: every one drawn is a hop away.
    expect(tree.roots.slice(0, -1).every((id) => cards.get(id)!.hop === 1)).toBe(true)
  })
})
