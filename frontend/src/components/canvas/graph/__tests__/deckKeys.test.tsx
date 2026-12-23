/**
 * A deck's list from the keyboard (R8.2, H2): the list, or its find box once it has one, holds the
 * focus and names the card the keys are on; ↑ ↓ Home End move, Enter shows that card in its row,
 * → or Shift+Enter shows it and opens it. A row holds no control of its own: its count opens it
 * for the pointer, and its name says the count.
 */
import { act, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { NodeProps } from '@xyflow/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { useCanvasStore, type LineageNode } from '@/store/canvas'
import { expectNoAxe } from '@/test/axe'
import { BoardActionsContext, type BoardActions } from '../boardContext'
import { DeckTile } from '../nodes/DeckTile'
import type { BoardNode } from '../toFlow'

const entity = (id: string, label: string, childCount = 3) =>
  ({ id, type: 'generic', position: { x: 0, y: 0 }, data: { urn: id, label, type: 'system', childCount } }) as unknown as LineageNode

const noop = () => {}
function deck(folded: string[], unfold: BoardActions['unfold']) {
  const actions = { toggle: noop, showMore: noop, openDetails: noop, retry: noop, prefetch: noop, focusInside: noop, reach: noop, openMenu: noop, reveal: noop, unfold, searchInside: noop, showMatches: noop, filterColumns: noop, trace: noop, grip: noop, connect: noop } as BoardActions
  act(() => { useCanvasStore.setState({ nodes: [entity('p', 'Payments'), ...folded.map((id, i) => entity(id, i === 1 ? 'Ledger' : `System ${i}`))] }) })
  render(
    <BoardActionsContext.Provider value={actions}>
      <DeckTile {...({ id: 'deck:p', data: { kind: 'deck', parentId: 'p', folded, hidden: 0, capped: false } } as unknown as NodeProps<BoardNode>)} />
    </BoardActionsContext.Provider>,
  )
}

/** The option the keys are on, by what its row stands for. */
const active = (holder: HTMLElement) => document.getElementById(holder.getAttribute('aria-activedescendant') ?? '')?.getAttribute('data-deck-row') ?? null

afterEach(() => { useCanvasStore.setState({ nodes: [], edges: [] }) })

describe('a deck’s list from the keyboard', () => {
  it('moves through a short list from the list itself: Enter shows a card in its row, → opens it too', async () => {
    const unfold = vi.fn()
    deck(['s:0', 's:1', 's:2'], unfold)
    const user = userEvent.setup()
    await act(async () => { screen.getByRole('button', { name: /more/ }).focus() })
    await user.keyboard('{Enter}')
    const list = await screen.findByRole('listbox', { name: /More systems/ })
    expect(list).toHaveFocus()
    expect(list).toHaveAccessibleDescription(/Enter shows it in its row/)
    expect(active(list)).toBe('s:0')
    await user.keyboard('{ArrowDown}')
    expect(active(list)).toBe('s:1')
    expect(document.getElementById(list.getAttribute('aria-activedescendant')!)).toHaveAttribute('aria-selected', 'true')
    await user.keyboard('{End}')
    expect(active(list)).toBe('s:2')
    await user.keyboard('{Home}')
    await user.keyboard('{Enter}')
    expect(unfold).toHaveBeenLastCalledWith('s:0', false)
    // Open again: → shows the card and opens it.
    await act(async () => { screen.getByRole('button', { name: /more/ }).focus() })
    await user.keyboard('{Enter}')
    await screen.findByRole('listbox', { name: /More systems/ })
    await user.keyboard('{ArrowDown}{ArrowRight}')
    expect(unfold).toHaveBeenLastCalledWith('s:1', true)
  })

  it('moves through a long list from its find box, as it finds: Shift+Enter opens the card', async () => {
    const unfold = vi.fn()
    deck(Array.from({ length: 10 }, (_, i) => `s:${i}`), unfold)
    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: /more/ }))
    const find = await screen.findByRole('combobox', { name: /Find in these/ })
    expect(find).toHaveFocus()
    const list = screen.getByRole('listbox', { name: /More systems/ })
    expect(find).toHaveAttribute('aria-controls', list.id)
    expect(active(find)).toBe('s:0')
    await user.keyboard('{ArrowDown}{ArrowDown}')
    expect(active(find)).toBe('s:2')
    await user.type(find, 'ledg')
    expect(active(find)).toBe('s:1')
    await user.keyboard('{Shift>}{Enter}{/Shift}')
    expect(unfold).toHaveBeenLastCalledWith('s:1', true)
  })

  it('holds no control inside a row — its count is the pointer’s, and its name says it — and gives axe nothing to find', async () => {
    const unfold = vi.fn()
    deck(['s:0', 's:1'], unfold)
    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: /more/ }))
    const list = await screen.findByRole('listbox', { name: /More systems/ })
    expect(list.querySelectorAll('button, [tabindex]')).toHaveLength(0)
    expect(screen.getByRole('option', { name: 'Ledger, 3 inside' })).toBeInTheDocument()
    await user.click(screen.getByTitle('Show and open Ledger'))
    expect(unfold).toHaveBeenLastCalledWith('s:1', true)
    await user.click(screen.getByRole('button', { name: /more/ }))
    await screen.findByRole('dialog', { name: /2 more systems/ })
    await expectNoAxe(document.body)
  })
})
