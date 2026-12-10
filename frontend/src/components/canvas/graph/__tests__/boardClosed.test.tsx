/**
 * What the board holds closed costs nothing while closed (R5.5): a deck reads the store's names only
 * while its list is open, and the command palette and the link popover are mounted only while open —
 * closed, each read the whole store on every landing.
 */
import 'fake-indexeddb/auto'
import { Profiler } from 'react'
import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { NodeProps } from '@xyflow/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { useCanvasStore, type LineageNode } from '@/store/canvas'
import { useCreateLinkStore } from '../../edge-create/createLinkStore'
import { DeckTile } from '../nodes/DeckTile'
import type { BoardNode } from '../toFlow'
import { mount, openDomain, press, resetBoard, settled } from './boardEditKit'

// The palette and the popover as stand-ins that count their renders.
const renders = vi.hoisted(() => ({ palette: 0, link: 0 }))
vi.mock('../../CommandPalette', () => ({
  CommandPalette: () => {
    renders.palette += 1
    return null
  },
}))
vi.mock('../../edge-create/CreateLinkPopover', () => ({
  CreateLinkPopover: () => {
    renders.link += 1
    return null
  },
}))

const entity = (id: string, label: string) =>
  ({ id, type: 'generic', position: { x: 0, y: 0 }, data: { urn: id, label, type: 'system' } }) as unknown as LineageNode

describe('a deck', () => {
  afterEach(() => {
    useCanvasStore.setState({ nodes: [], edges: [] })
  })

  it('renders on no landing while its list is closed, and finds by name once open', async () => {
    const folded = Array.from({ length: 10 }, (_, i) => `s:${i}`)
    const nodes = [entity('p', 'Payments'), ...folded.map((id, i) => entity(id, i === 7 ? 'Ledger' : `System ${i}`))]
    act(() => { useCanvasStore.setState({ nodes }) })
    let count = 0
    render(
      <Profiler id="deck" onRender={() => { count += 1 }}>
        <DeckTile {...({ id: 'deck:p', data: { kind: 'deck', parentId: 'p', folded, hidden: 0, capped: false } } as unknown as NodeProps<BoardNode>)} />
      </Profiler>,
    )
    const before = count
    // A page lands elsewhere: a new array, the deck's own cards as they were.
    act(() => { useCanvasStore.setState({ nodes: [...nodes, entity('x', 'Elsewhere')] }) })
    expect(count).toBe(before)
    // Open, its list finds them by name.
    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: /more/ }))
    await user.type(await screen.findByRole('combobox', { name: /Find in these/ }), 'ledg')
    const list = screen.getByRole('listbox')
    await waitFor(() => expect(within(list).getAllByRole('option').map((o) => o.getAttribute('data-deck-row'))).toEqual(['s:7']))
  })
})

describe('closed on the board', () => {
  afterEach(() => {
    act(() => { useCreateLinkStore.getState().close() })
    resetBoard()
  })

  it('mounts neither the command palette nor the link popover until each opens', async () => {
    renders.palette = 0
    renders.link = 0
    await mount({ draft: true })
    await openDomain('d:0')
    await settled()
    expect(renders).toEqual({ palette: 0, link: 0 })
    await press('p', { metaKey: true, shiftKey: true })
    await waitFor(() => expect(renders.palette).toBeGreaterThan(0))
    act(() => { useCreateLinkStore.setState({ isOpen: true, sourceUrn: 'd:0', anchor: { x: 10, y: 10 } }) })
    await waitFor(() => expect(renders.link).toBeGreaterThan(0))
  }, 30000)
})
