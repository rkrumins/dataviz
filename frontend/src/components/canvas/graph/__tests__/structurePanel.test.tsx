/**
 * The structure navigator on its own. Its list follows the board a beat behind (deferred), so the
 * board's store can move on before the list does: while a draft's graph is read afresh, the store
 * empties and fills again. Each row is named and coloured from what its list was built from, so
 * in that beat no row shows its URN, or its type's fallback look, in place of its own.
 */
import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { containmentIndexOf, nodeIndexOf } from '@/lib/storeIndex'
import { generateColorFromType } from '@/lib/type-visuals'
import { useCanvasStore } from '@/store/canvas'
import { installJsdomLayout } from '@/test/canvasHarness'
import { StructurePanel, type StructurePanelProps } from '../navigator/StructurePanel'
import { CAN_CONTAIN, contains, node, tree, type Estate } from './fixtures'

const FINANCE = 'urn:li:domain:finance'
const SALES = 'urn:li:domain:sales'
const PAYMENTS = 'urn:li:system:payments'

const est: Estate = {
  nodes: [node(FINANCE, 'domain', 'Finance', 1), node(SALES, 'domain', 'Sales', 0), node(PAYMENTS, 'system', 'Payments Hub', 0)],
  edges: [contains(FINANCE, PAYMENTS)],
}

function props(): StructurePanelProps {
  const expanded = new Set([FINANCE])
  return {
    width: 300,
    onWidth: vi.fn(),
    onClose: vi.fn(),
    input: {
      nodes: est.nodes,
      nodeIndex: nodeIndexOf(est.nodes),
      containment: containmentIndexOf(est.edges, ['CONTAINS']),
      expanded,
      scope: [],
      visible: tree(est, { expanded }),
      canContain: (t) => CAN_CONTAIN[t] ?? [],
      pagerHasMore: () => false,
    },
    loading: new Set(),
    failed: new Set(),
    selectedIds: [],
    onLoadMore: vi.fn(),
    onOpenLevel: vi.fn(),
  }
}

/** A colour as the browser holds it, whatever form it was written in. */
function held(color: string): string {
  const probe = document.createElement('span')
  probe.style.color = color
  return probe.style.color
}

beforeEach(() => installJsdomLayout())
afterEach(cleanup)

describe('StructurePanel', () => {
  it('names and colours each row from what it was listed from, once the store has moved on', () => {
    // The store is empty — a draft's graph being read afresh — while the list shows the last of it.
    useCanvasStore.setState({ nodes: [], edges: [] })
    render(<StructurePanel {...props()} />)
    const rows = screen.getAllByRole('treeitem')
    expect(rows.map((r) => r.getAttribute('data-row'))).toEqual([FINANCE, PAYMENTS, SALES])
    expect(rows.map((r) => r.querySelector('.gx-nav-name')!.textContent)).toEqual(['Finance', 'Payments Hub', 'Sales'])
    expect(rows[1]).toHaveAttribute('title', 'Payments Hub')
    // Its type's look, not the look of no type.
    expect(generateColorFromType('domain')).not.toBe(generateColorFromType(''))
    const glyph = rows[0].querySelector('.gx-nav-name')!.previousElementSibling!.querySelector('svg') as SVGElement
    expect(glyph.style.color).toBe(held(generateColorFromType('domain')))
  })
})
