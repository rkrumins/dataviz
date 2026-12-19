/**
 * Chrome that holds up deep down (R7.6). An island whose chain merges many levels names its first
 * and last and folds the rest into "…", which names them when pointed at — so its own name keeps
 * its room. The navigator indents eight levels at most: a row deeper than that stands where the
 * ninth would, names its level, and draws the rails of the first eight.
 */
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { ReactFlowProvider, type NodeProps } from '@xyflow/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { containmentIndexOf, nodeIndexOf } from '@/lib/storeIndex'
import { useCanvasStore, type LineageEdge, type LineageNode } from '@/store/canvas'
import { installJsdomLayout } from '@/test/canvasHarness'
import { BoardActionsContext, type BoardActions } from '../boardContext'
import { layoutNested } from '../layout/board'
import { boardTokens } from '../layout/tokens'
import { StructurePanel } from '../navigator/StructurePanel'
import { EntityNode } from '../nodes/EntityNode'
import { newFlowCache, toFlowNodes, type BoardNode } from '../toFlow'
import { CAN_CONTAIN, contains, node, tree, type Estate } from './fixtures'

const actions = (): BoardActions => ({
  toggle: vi.fn(), showMore: vi.fn(), openDetails: vi.fn(), retry: vi.fn(), prefetch: vi.fn(), focusInside: vi.fn(),
  reach: vi.fn(), openMenu: vi.fn(), reveal: vi.fn(), unfold: vi.fn(), searchInside: vi.fn(), showMatches: vi.fn(),
  filterColumns: vi.fn(), trace: vi.fn(), grip: vi.fn(), connect: vi.fn(),
})

/** c0 ⊃ c1 ⊃ … ⊃ c{levels}; the last holds `inside` closed containers, so open it draws as a frame. */
function chain(levels: number, inside = 0): Estate {
  const nodes: LineageNode[] = []
  const edges: LineageEdge[] = []
  for (let i = 0; i <= levels; i++) {
    nodes.push(node(`c${i}`, 'container', `Level ${i}`, i < levels ? 1 : inside))
    if (i < levels) edges.push(contains(`c${i}`, `c${i + 1}`))
  }
  for (let x = 0; x < inside; x++) {
    nodes.push(node(`x${x}`, 'container', `Inside ${x}`, 2))
    edges.push(contains(`c${levels}`, `x${x}`))
  }
  return { nodes, edges }
}
const opened = (levels: number) => new Set(Array.from({ length: levels + 1 }, (_, i) => `c${i}`))

beforeEach(() => installJsdomLayout())
afterEach(() => {
  cleanup()
  act(() => { useCanvasStore.setState({ nodes: [], edges: [] }) })
})

describe('an island that merges a long chain', () => {
  it('names its first and last levels, folds the rest into "…", and keeps its own name', () => {
    const est = chain(12, 2)
    act(() => { useCanvasStore.setState({ nodes: est.nodes, edges: est.edges }) })
    const vt = tree(est, { expanded: opened(12) })
    const island = vt.items.get('c12')
    expect(island?.kind === 'entity' && island.chain).toEqual(Array.from({ length: 12 }, (_, i) => `c${i}`))
    const layout = layoutNested({ tree: vt, tokens: boardTokens('comfortable'), direction: 'LR' })
    const data = toFlowNodes(vt, layout, 'nested', 'LR', newFlowCache()).find((n) => n.id === 'c12')!.data
    render(
      <ReactFlowProvider>
        <BoardActionsContext.Provider value={actions()}>
          <EntityNode {...({ id: 'c12', data } as unknown as NodeProps<BoardNode>)} />
        </BoardActionsContext.Provider>
      </ReactFlowProvider>,
    )
    const steps = [...document.querySelectorAll<HTMLElement>('.gx-names > button.gx-step')]
    expect(steps.map((s) => s.title)).toEqual(['Level 0', 'Level 11'])
    const folded = document.querySelector<HTMLElement>('.gx-step--folded')!
    expect(folded).toHaveTextContent('10 more levels')
    fireEvent.pointerEnter(folded)
    expect(folded.title).toBe(Array.from({ length: 10 }, (_, i) => `Level ${i + 1}`).join(' › '))
    expect(document.querySelector('.gx-names > .gx-name')).toHaveTextContent('Level 12')
  })

  it('names every level of a short chain', () => {
    const est = chain(3, 2)
    act(() => { useCanvasStore.setState({ nodes: est.nodes, edges: est.edges }) })
    const vt = tree(est, { expanded: opened(3) })
    const layout = layoutNested({ tree: vt, tokens: boardTokens('comfortable'), direction: 'LR' })
    const data = toFlowNodes(vt, layout, 'nested', 'LR', newFlowCache()).find((n) => n.id === 'c3')!.data
    render(
      <ReactFlowProvider>
        <BoardActionsContext.Provider value={actions()}>
          <EntityNode {...({ id: 'c3', data } as unknown as NodeProps<BoardNode>)} />
        </BoardActionsContext.Provider>
      </ReactFlowProvider>,
    )
    expect([...document.querySelectorAll<HTMLElement>('.gx-names > button.gx-step')].map((s) => s.title)).toEqual(['Level 0', 'Level 1', 'Level 2'])
    expect(document.querySelector('.gx-step--folded')).toBeNull()
  })
})

describe('the navigator, thirty levels down', () => {
  it('indents eight levels at most, names the level past them, and draws eight rails', () => {
    const est = chain(30)
    const expanded = opened(29)
    render(
      <BoardActionsContext.Provider value={actions()}>
        <StructurePanel
          width={300} onWidth={vi.fn()} onClose={vi.fn()}
          input={{
            nodes: est.nodes, nodeIndex: nodeIndexOf(est.nodes), containment: containmentIndexOf(est.edges, ['CONTAINS']),
            expanded, scope: [], visible: tree(est, { expanded }), canContain: (t) => CAN_CONTAIN[t] ?? [], pagerHasMore: () => false,
          }}
          loading={new Set()} failed={new Set()} selectedIds={[]} onLoadMore={vi.fn()} onOpenLevel={vi.fn()}
        />
      </BoardActionsContext.Provider>,
    )
    const row = (id: string) => screen.getAllByRole('treeitem').find((r) => r.dataset.row === id)!
    // Six levels in, as before; from the eighth down every row stands where the ninth level would.
    expect(row('c6').style.paddingLeft).toBe(`${6 + 6 * 14}px`)
    expect(row('c6').querySelector('.gx-nav-level')).toBeNull()
    for (const id of ['c8', 'c30']) expect(row(id).style.paddingLeft).toBe(`${6 + 8 * 14}px`)
    expect(row('c8').querySelector('.gx-nav-level')).toHaveTextContent('L9')
    expect(row('c30').querySelector('.gx-nav-level')).toHaveTextContent('L31')
    expect(row('c30').querySelectorAll('.gx-nav-rail')).toHaveLength(8)
    expect(row('c6').querySelectorAll('.gx-nav-rail')).toHaveLength(6)
  })
})
