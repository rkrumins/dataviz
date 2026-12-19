/**
 * A loop tile (R7.4): where a containment loop closes — an entity met again inside what it holds —
 * a tile names that entity and says it holds what the tile is in; a click goes to it. An alias, by
 * contrast, says where its entity is shown.
 */
import { act, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { NodeProps } from '@xyflow/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { useCanvasStore, type LineageNode } from '@/store/canvas'
import { BoardActionsContext, type BoardActions } from '../boardContext'
import { AliasCard } from '../nodes/BoardTiles'
import type { BoardNode } from '../toFlow'

const entity = (id: string, label: string) =>
  ({ id, type: 'generic', position: { x: 0, y: 0 }, data: { urn: id, label, type: 'container' } }) as unknown as LineageNode

function tile(data: { of: string; owner: string | null; loop?: true }) {
  const actions: BoardActions = {
    toggle: vi.fn(), showMore: vi.fn(), openDetails: vi.fn(), retry: vi.fn(), prefetch: vi.fn(), focusInside: vi.fn(),
    reach: vi.fn(), openMenu: vi.fn(), reveal: vi.fn(), unfold: vi.fn(), searchInside: vi.fn(), showMatches: vi.fn(),
    filterColumns: vi.fn(), trace: vi.fn(), grip: vi.fn(), connect: vi.fn(),
  }
  render(
    <BoardActionsContext.Provider value={actions}>
      <AliasCard {...({ id: `alias:b:${data.of}`, data: { kind: 'alias', ...data } } as unknown as NodeProps<BoardNode>)} />
    </BoardActionsContext.Provider>,
  )
  return actions
}

describe('a loop tile', () => {
  afterEach(() => { act(() => { useCanvasStore.setState({ nodes: [], edges: [] }) }) })

  it('names the entity met again, says it holds this, and goes to it', async () => {
    act(() => { useCanvasStore.setState({ nodes: [entity('a', 'Payments'), entity('b', 'Ledger'), entity('r', 'Finance')] }) })
    const actions = tile({ of: 'a', owner: 'r', loop: true })
    const button = screen.getByRole('button', { name: 'Payments holds this — go to it' })
    expect(button).toHaveTextContent('Holds this')
    expect(button).not.toHaveTextContent('Shown')
    expect(button).toHaveAttribute('data-alias-loop')
    await userEvent.setup().click(button)
    expect(actions.reveal).toHaveBeenCalledWith('a')
  })

  it('unlike an alias, which says where its entity is shown', () => {
    act(() => { useCanvasStore.setState({ nodes: [entity('a', 'Payments'), entity('r', 'Finance')] }) })
    tile({ of: 'a', owner: 'r' })
    const button = screen.getByRole('button', { name: 'Payments, shown in Finance — go there' })
    expect(button).toHaveTextContent('Shown in Finance')
    expect(button).not.toHaveAttribute('data-alias-loop')
  })
})
