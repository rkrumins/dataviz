/**
 * The structure navigator on its own. Its list follows the board a beat behind (deferred), so the
 * board's store can move on before the list does: while a draft's graph is read afresh, the store
 * empties and fills again. Each row is named and coloured from what its list was built from, so
 * in that beat no row shows its URN, or its type's fallback look, in place of its own.
 */
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { containmentIndexOf, nodeIndexOf } from '@/lib/storeIndex'
import { generateColorFromType } from '@/lib/type-visuals'
import { useCanvasStore } from '@/store/canvas'
import { installJsdomLayout } from '@/test/canvasHarness'
import { BoardActionsContext, type BoardActions } from '../boardContext'
import { StructurePanel, type FoundHit, type StructurePanelProps } from '../navigator/StructurePanel'
import { CAN_CONTAIN, contains, node, tree, type Estate } from './fixtures'

const FINANCE = 'urn:li:domain:finance'
const SALES = 'urn:li:domain:sales'
const PAYMENTS = 'urn:li:system:payments'

const est: Estate = {
  nodes: [node(FINANCE, 'domain', 'Finance', 1), node(SALES, 'domain', 'Sales', 0), node(PAYMENTS, 'system', 'Payments Hub', 0)],
  edges: [contains(FINANCE, PAYMENTS)],
}

function props(of: Estate = est): StructurePanelProps {
  const expanded = new Set([FINANCE])
  return {
    width: 300,
    onWidth: vi.fn(),
    onClose: vi.fn(),
    input: {
      nodes: of.nodes,
      nodeIndex: nodeIndexOf(of.nodes),
      containment: containmentIndexOf(of.edges, ['CONTAINS']),
      expanded,
      scope: [],
      visible: tree(of, { expanded }),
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

  // A handler kept across renders that was made in one keeps that render's input alive — and the
  // handlers kept in that render, back to the first: the leak the churn found, 50 MB in 300 steps.
  it('keeps one key handler for its life, which acts on the latest rows', () => {
    const view = render(<StructurePanel {...props()} />)
    const list = screen.getByRole('tree')
    const before = reactProps(list).onKeyDown
    // A page lands: new arrays, new indexes, a new entity at the end.
    const grown: Estate = { nodes: [...est.nodes, node('urn:li:domain:zeta', 'domain', 'Zeta', 0)], edges: est.edges }
    view.rerender(<StructurePanel {...props(grown)} />)
    expect(reactProps(list).onKeyDown).toBe(before)
    act(() => { fireEvent.keyDown(list, { key: 'End' }) })
    expect(list).toHaveAttribute('aria-activedescendant', 'gx-nav-urn:li:domain:zeta')
  })

  it('lists an entity two open containers hold once, and in the other a row saying where — a way to it', () => {
    // Payments Hub is Finance's first, and Sales holds it too.
    const shared: Estate = {
      nodes: est.nodes.map((n) => (n.id === SALES ? node(SALES, 'domain', 'Sales', 1) : n)),
      edges: [...est.edges, contains(SALES, PAYMENTS)],
    }
    const expanded = new Set([FINANCE, SALES])
    const base = props(shared)
    useCanvasStore.setState({ selectedNodeIds: [] })
    const errors = vi.spyOn(console, 'error').mockImplementation(() => {})
    render(<StructurePanel {...base} input={{ ...base.input, expanded, visible: tree(shared, { expanded }) }} />)
    const keyWarnings = errors.mock.calls.filter((c) => c.some((a) => String(a).includes('same key')))
    errors.mockRestore()
    expect(keyWarnings).toEqual([])
    const rows = screen.getAllByRole('treeitem')
    expect(rows.map((r) => r.getAttribute('data-row'))).toEqual([FINANCE, PAYMENTS, SALES, `alias:${SALES}:${PAYMENTS}`])
    expect(rows[3]).toHaveAccessibleName('Payments Hub, listed under Finance')
    // The keys reach it, and Enter goes to the entity's own row (and selects it on the board).
    const list = screen.getByRole('tree')
    act(() => { fireEvent.keyDown(list, { key: 'End' }) })
    expect(list).toHaveAttribute('aria-activedescendant', `gx-nav-alias:${SALES}:${PAYMENTS}`)
    act(() => { fireEvent.keyDown(list, { key: 'Enter' }) })
    expect(list).toHaveAttribute('aria-activedescendant', `gx-nav-${PAYMENTS}`)
    expect(useCanvasStore.getState().selectedNodeIds).toEqual([PAYMENTS])
    // A click as well.
    act(() => { useCanvasStore.setState({ selectedNodeIds: [] }) })
    fireEvent.click(rows[3])
    expect(useCanvasStore.getState().selectedNodeIds).toEqual([PAYMENTS])
  })

  it('types into the search it was last given', () => {
    const first = vi.fn()
    const second = vi.fn()
    const search = (onQuery: (text: string) => void) => ({ query: '', onQuery, found: [], total: null, running: false, onGo: vi.fn(), onWarm: vi.fn() })
    const view = render(<StructurePanel {...props()} search={search(first)} />)
    view.rerender(<StructurePanel {...props()} search={search(second)} />)
    fireEvent.change(screen.getByRole('searchbox', { name: 'Find in what’s loaded' }), { target: { value: 'pay' } })
    expect(first).not.toHaveBeenCalled()
    expect(second).toHaveBeenCalledWith('pay')
  })

  it('reaches what it found elsewhere with the keys: landing on one warms its way, Enter goes there', () => {
    const trades: FoundHit = {
      urn: 'urn:li:table:trades', name: 'Trades', entityType: 'table',
      path: [{ urn: SALES, displayName: 'Sales', entityType: 'domain' }, { urn: 'urn:li:system:crm', displayName: 'CRM', entityType: 'system' }],
    }
    const onGo = vi.fn()
    const onWarm = vi.fn()
    const search = (found: FoundHit[]) => ({ query: 'a', onQuery: vi.fn(), found, total: 4, running: false, onGo, onWarm })
    const view = render(<StructurePanel {...props()} search={search([trades])} />)
    const list = screen.getByRole('tree')
    const id = `gx-nav-found:${trades.urn}`
    act(() => { fireEvent.keyDown(list, { key: 'End' }) })
    expect(list).toHaveAttribute('aria-activedescendant', id)
    const item = document.getElementById(id)!
    expect(item).toHaveAttribute('role', 'treeitem')
    expect(item).toHaveAccessibleName('Trades, found elsewhere in the graph, in Sales › CRM')
    expect(onWarm).toHaveBeenCalledWith(trades)
    // Up to what is loaded, and back.
    act(() => { fireEvent.keyDown(list, { key: 'ArrowUp' }) })
    expect(list).toHaveAttribute('aria-activedescendant', `gx-nav-${SALES}`)
    act(() => { fireEvent.keyDown(list, { key: 'ArrowDown' }) })
    expect(list).toHaveAttribute('aria-activedescendant', id)
    // The board's keys that act on the selection have nothing to act on here: nothing past the list
    // hears them.
    const heard = vi.fn()
    window.addEventListener('keydown', heard)
    act(() => { fireEvent.keyDown(list, { key: 't' }) })
    window.removeEventListener('keydown', heard)
    expect(heard).not.toHaveBeenCalled()
    act(() => { fireEvent.keyDown(list, { key: 'Enter' }) })
    expect(onGo).toHaveBeenCalledWith(trades)
    // Loaded, it is listed with the rest — and the keys are on its row.
    const loaded: Estate = { nodes: [...est.nodes, node(trades.urn, 'table', 'Trades', 0)], edges: est.edges }
    view.rerender(<StructurePanel {...props(loaded)} search={search([])} />)
    expect(list).toHaveAttribute('aria-activedescendant', `gx-nav-${trades.urn}`)
  })
})

/** The props React holds on a drawn element: what its handlers are now. */
function reactProps(el: Element): Record<string, unknown> {
  const key = Object.keys(el).find((k) => k.startsWith('__reactProps$'))!
  return (el as unknown as Record<string, Record<string, unknown>>)[key]
}

describe('a row too deep to open there', () => {
  it('focuses inside it, from its chevron or a double click', () => {
    const deep: Estate = {
      nodes: [node(FINANCE, 'domain', 'Finance', 1), node(PAYMENTS, 'system', 'Payments Hub', 3)],
      edges: [contains(FINANCE, PAYMENTS)],
    }
    const actions: BoardActions = {
      toggle: vi.fn(), showMore: vi.fn(), openDetails: vi.fn(), retry: vi.fn(), prefetch: vi.fn(), focusInside: vi.fn(),
      reach: vi.fn(), openMenu: vi.fn(), reveal: vi.fn(), unfold: vi.fn(), searchInside: vi.fn(), showMatches: vi.fn(),
      filterColumns: vi.fn(), trace: vi.fn(), grip: vi.fn(), connect: vi.fn(),
    }
    const base = props(deep)
    render(
      <BoardActionsContext.Provider value={actions}>
        <StructurePanel {...base} input={{ ...base.input, expanded: new Set([FINANCE, PAYMENTS]), depthMax: 1 }} />
      </BoardActionsContext.Provider>,
    )
    const row = screen.getAllByRole('treeitem').find((r) => r.dataset.row === PAYMENTS)!
    expect(row.getAttribute('aria-expanded')).toBe('false')
    fireEvent.click(row.querySelector('.gx-nav-chevron')!)
    fireEvent.doubleClick(row)
    expect(vi.mocked(actions.focusInside).mock.calls).toEqual([[PAYMENTS], [PAYMENTS]])
    expect(actions.toggle).not.toHaveBeenCalled()
  })
})
