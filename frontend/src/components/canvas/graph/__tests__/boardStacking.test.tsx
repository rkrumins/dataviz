/**
 * The board's layers (R7.3). React Flow stacks a node at least one above what holds it, so an open
 * frame stacks at its depth or above. Every other layer — the tree's structure lines, the lineage
 * lines, cards, a pointed card and the overview — stacks above the deepest frame the board draws
 * (R7.2 opens none 64 levels or more below the focus): no line runs under a deep frame, and no card
 * sinks into one.
 */
import { useEffect } from 'react'
import { render } from '@testing-library/react'
import { ReactFlowProvider, useStoreApi } from '@xyflow/react'
import { describe, expect, it } from 'vitest'

import type { LineageEdge, LineageNode } from '@/store/canvas'
import { GraphBoard } from '../GraphBoard'
import { layoutNested } from '../layout/board'
import { boardTokens } from '../layout/tokens'
import type { LineLayerProps } from '../lines/LineLayer'
import type { BoardLine } from '../model/lines'
import { DEPTH_MAX } from '../model/types'
import { newFlowCache, toFlowNodes, Z, type BoardNode } from '../toFlow'
import { contains, node, tree, type Estate } from './fixtures'

/** c0 ⊃ c1 ⊃ … ⊃ c{levels}, each level also holding a table, so every open level is a frame. */
function deepChain(levels: number): Estate {
  const nodes: LineageNode[] = []
  const edges: LineageEdge[] = []
  for (let i = 0; i <= levels; i++) {
    nodes.push(node(`c${i}`, 'container', `c${i}`, i < levels ? 2 : 1))
    if (i === levels) break
    nodes.push(node(`t${i}`, 'table', `t${i}`, 0))
    edges.push(contains(`c${i}`, `c${i + 1}`), contains(`c${i}`, `t${i}`))
  }
  return { nodes, edges }
}

const line: BoardLine = {
  id: 't0>t39', source: { node: 't0', slot: '' }, target: { node: 't39', slot: '' }, sourceEntity: 't0', targetEntity: 't39',
  weight: 1, types: ['FLOWS_TO'], members: [], rollup: false, partial: false, kind: 'lineage',
}
const lines: LineLayerProps = {
  shown: [line], fan: null, look: () => ({ color: '#888', dash: 'none' }), weight: 'regular', showDirection: true, moveAtRest: false,
}

/** React Flow's store, to read the stacking it gave each node. */
const flow: { store?: ReturnType<typeof useStoreApi> } = {}
function Grab() {
  const store = useStoreApi()
  useEffect(() => { flow.store = store }, [store])
  return null
}

describe("the board's layers", () => {
  it('stack the structure lines, lineage lines, cards and the overview above the deepest frame drawn', () => {
    expect(DEPTH_MAX).toBeLessThan(Z.structure)
    expect(Z.structure).toBeLessThan(Z.line)
    expect(Z.line).toBeLessThan(Z.label)
    expect(Z.label).toBeLessThan(Z.lineEmphasis)
    expect(Z.lineEmphasis).toBeLessThan(Z.card)
    // A pointed card rises one above the cards, and stays under the overview.
    expect(Z.card + 1).toBeLessThan(Z.map)
  })

  it('draws a 40-deep chain with every frame under the lines and every card over them', () => {
    const levels = 40
    const est = deepChain(levels)
    const vt = tree(est, { expanded: new Set(Array.from({ length: levels }, (_, i) => `c${i}`)) })
    const layout = layoutNested({ tree: vt, tokens: boardTokens('comfortable'), direction: 'LR' })
    const nodes = toFlowNodes(vt, layout, 'nested', 'LR', newFlowCache())
    const frames = new Set(nodes.filter((n) => n.data.kind === 'entity' && n.data.entity.display === 'frame').map((n) => n.id))
    expect(frames.size).toBe(levels)
    // As plain nodes: only how React Flow stacks them is read.
    const plain = nodes.map((n) => ({ ...n, type: 'default', data: { label: n.id } }) as unknown as BoardNode)
    render(
      <ReactFlowProvider>
        <div style={{ width: 800, height: 600 }}>
          <GraphBoard nodes={plain} lines={lines} cull={false}><Grab /></GraphBoard>
        </div>
      </ReactFlowProvider>,
    )
    const z = (id: string) => flow.store!.getState().nodeLookup.get(id)!.internals.z
    expect(z(`c${levels - 1}`)).toBe(levels - 1)
    for (const n of nodes) {
      if (frames.has(n.id)) expect(z(n.id), n.id).toBeLessThan(Z.structure)
      else expect(z(n.id), n.id).toBeGreaterThanOrEqual(Z.card)
    }
    expect(Number(document.querySelector<SVGElement>('svg.gx-lines')!.style.zIndex)).toBe(Z.line)
    // A pointed card rises to this (board.css), above every frame, its own included.
    expect(document.querySelector<HTMLElement>('[data-testid="graph-board"]')!.style.getPropertyValue('--gx-z-hover')).toBe(String(Z.card + 1))
  })
})
