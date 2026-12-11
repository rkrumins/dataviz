/**
 * The board's keys, R4.4 — ⌘0 fits the board as its zoom pill does, and ⌘1–3 zoom to 50%, 75% and
 * 100%; Esc closes the drawer, then puts the search away (a dialog open over the board keeps its
 * own Esc); ⌘I opens and folds the trace's dock; `?` lists the board's keys in place of the app's
 * Help, and while the list is open the board's keys are off — its Esc closes the list, nothing else.
 */
import 'fake-indexeddb/auto'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { useCanvasStore } from '@/store/canvas'
import { useHelpPanelStore } from '@/store/helpPanel'
import { useSearchStore } from '@/store/searchStore'
import { mount, press, resetBoard, settled } from './boardEditKit'

/** What the zoom pill says: the camera's zoom. */
const zoom = () => screen.getByRole('button', { name: /zoom to 100%$/ }).textContent
const shortcuts = () => screen.queryByRole('dialog', { name: 'Keyboard shortcuts' })
const drawerOpen = () => !!useCanvasStore.getState().drawerNodeId

beforeEach(() => {
  localStorage.clear()
  // The camera moves at once.
  document.documentElement.classList.add('reduce-motion')
  useHelpPanelStore.setState({ open: false })
})
afterEach(() => {
  document.documentElement.classList.remove('reduce-motion')
  useSearchStore.getState().clear()
  resetBoard()
})

describe('⌘0 and ⌘1–3', () => {
  it('zoom to 50%, 75% and 100% — and ⌘0 frames the board as the zoom pill’s Fit does', async () => {
    await mount({ draft: false })
    await settled()
    // The board frames itself first (a fit, on the frame after its cards are drawn).
    await waitFor(() => expect(zoom()).not.toBe('100%'))
    await press('2', { metaKey: true })
    await waitFor(() => expect(zoom()).toBe('75%'))
    await press('1', { metaKey: true })
    await waitFor(() => expect(zoom()).toBe('50%'))
    await press('3', { metaKey: true })
    await waitFor(() => expect(zoom()).toBe('100%'))
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Fit the board' })) })
    await waitFor(() => expect(zoom()).not.toBe('100%'))
    const fitted = zoom()
    await press('3', { metaKey: true })
    await waitFor(() => expect(zoom()).toBe('100%'))
    await press('0', { metaKey: true })
    await waitFor(() => expect(zoom()).toBe(fitted))
  }, 20000)

  it('names the zoom pill’s percentage with what it shows, so saying it reaches it', async () => {
    await mount({ draft: false })
    await settled()
    // The board frames itself first (a fit, on the frame after its cards are drawn).
    await waitFor(() => expect(zoom()).not.toBe('100%'))
    await press('2', { metaKey: true })
    await waitFor(() => expect(screen.getByRole('button', { name: '75% — zoom to 100%' })).toHaveTextContent('75%'))
  })
})

describe('Esc', () => {
  it('closes the drawer and lets go of what it showed — after a dialog open over the board has had it', async () => {
    await mount({ draft: false })
    await settled()
    await act(async () => {
      useCanvasStore.getState().selectNode('d:0')
      useCanvasStore.getState().openNodeDrawer('d:0')
    })
    expect(drawerOpen()).toBe(true)
    const dialog = document.createElement('div')
    dialog.setAttribute('role', 'dialog')
    document.body.appendChild(dialog)
    await press('Escape')
    expect(drawerOpen()).toBe(true)
    dialog.remove()
    await press('Escape')
    await waitFor(() => expect(drawerOpen()).toBe(false))
    expect(useCanvasStore.getState().selectedNodeIds).toEqual([])
  }, 15000)

  it('lets go of the selection, then puts the search away', async () => {
    await mount({ draft: false })
    await settled()
    await act(async () => {
      useSearchStore.getState().addMatches(['d:1'])
      useCanvasStore.getState().selectNode('d:0')
    })
    await press('Escape')
    expect(useCanvasStore.getState().selectedNodeIds).toEqual([])
    expect(useSearchStore.getState().matchUrnSet.size).toBe(1)
    await press('Escape')
    await waitFor(() => expect(useSearchStore.getState().matchUrnSet.size).toBe(0))
  }, 15000)
})

describe('⌘I', () => {
  it('opens and folds the trace’s dock', async () => {
    await mount({ draft: false })
    await settled()
    await act(async () => { useCanvasStore.getState().selectNode('d:0') })
    await press('t')
    await screen.findByRole('region', { name: 'Trace dock' }, { timeout: 8000 })
    const resize = () => screen.queryByRole('separator', { name: 'Resize trace dock' })
    expect(resize()).toBeNull()
    await press('i', { metaKey: true })
    await waitFor(() => expect(resize()).not.toBeNull())
    await press('i', { metaKey: true })
    await waitFor(() => expect(resize()).toBeNull())
  }, 30000)
})

describe('? — the board’s keys', () => {
  it('lists them in place of the app’s Help — without the edit keys on Published', async () => {
    await mount({ draft: false })
    const heard = vi.fn()
    window.addEventListener('keydown', heard)
    await press('?', { shiftKey: true })
    window.removeEventListener('keydown', heard)
    const dialog = await screen.findByRole('dialog', { name: 'Keyboard shortcuts' })
    expect(within(dialog).getByText('Fit the board')).toBeInTheDocument()
    expect(within(dialog).getByText('Trace what is selected')).toBeInTheDocument()
    expect(within(dialog).queryByText('New entity')).toBeNull()
    // The app's Help (it listens on the window) never heard the key.
    expect(heard).not.toHaveBeenCalled()
  })

  it('lists the edit keys too where the board takes edits', async () => {
    await mount({ draft: true })
    await press('?', { shiftKey: true })
    const dialog = await screen.findByRole('dialog', { name: 'Keyboard shortcuts' })
    expect(within(dialog).getByText('New entity')).toBeInTheDocument()
    expect(within(dialog).getByText('Rename the one selected')).toBeInTheDocument()
  })

  it('lists the keys on a card: moving, opening, selecting, its menu, a deck', async () => {
    await mount({ draft: false })
    await press('?', { shiftKey: true })
    const dialog = await screen.findByRole('dialog', { name: 'Keyboard shortcuts' })
    for (const label of ['To the board, then a card’s tools', 'The card before or after', 'The first or the last card', 'Open a card, or step inside it',
      'Close a card, or step out of it', 'Add it to the selection, or take it out', 'The card’s menu', 'Pick from a deck']) {
      expect(within(dialog).getByText(label)).toBeInTheDocument()
    }
    expect(within(dialog).getByText('A table’s columns too')).toBeInTheDocument()
    expect(within(dialog).queryByText('Move it to another parent')).toBeNull()
  })

  it('lists, in a draft, the keys on a card’s grip and link handle', async () => {
    await mount({ draft: true })
    await press('?', { shiftKey: true })
    const dialog = await screen.findByRole('dialog', { name: 'Keyboard shortcuts' })
    expect(within(dialog).getByText('Move it to another parent')).toBeInTheDocument()
    expect(within(dialog).getByText('Link it to…')).toBeInTheDocument()
  })

  it('while the list is open, Esc closes it and nothing else', async () => {
    await mount({ draft: false })
    await settled()
    await act(async () => {
      useCanvasStore.getState().selectNode('d:0')
      useCanvasStore.getState().openNodeDrawer('d:0')
    })
    await press('?', { shiftKey: true })
    await screen.findByRole('dialog', { name: 'Keyboard shortcuts' })
    await press('Escape')
    await waitFor(() => expect(shortcuts()).toBeNull())
    expect(drawerOpen()).toBe(true)
    expect(useCanvasStore.getState().selectedNodeIds).toEqual(['d:0'])
  }, 15000)

  it('opens from the keyboard button beside the zoom, and leads to the app’s Help', async () => {
    await mount({ draft: false })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Keyboard shortcuts' })) })
    const dialog = await screen.findByRole('dialog', { name: 'Keyboard shortcuts' })
    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: 'Open Help' })) })
    expect(useHelpPanelStore.getState().open).toBe(true)
    await waitFor(() => expect(shortcuts()).toBeNull())
  })

  it('leads to this canvas’s guide page, in a tab of its own so the board stays as it is', async () => {
    await mount({ draft: false })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Keyboard shortcuts' })) })
    const dialog = await screen.findByRole('dialog', { name: 'Keyboard shortcuts' })
    const guide = within(dialog).getByRole('link', { name: /Guide to this canvas/ })
    expect(guide).toHaveAttribute('href', '/guide/graph-board')
    expect(guide).toHaveAttribute('target', '_blank')
  })
})

describe('the board’s keys from the navigator', () => {
  const navTree = () => screen.getByRole('tree', { name: 'Everything loaded' })
  /** A key pressed in the navigator's list, where its keys are. */
  const navKey = (key: string, mods: { shiftKey?: boolean; metaKey?: boolean } = {}) =>
    act(async () => { fireEvent.keyDown(navTree(), { key, ...mods }) })
  /** The row the list's keys are on. */
  const onRow = () => navTree().getAttribute('aria-activedescendant')?.replace(/^gx-nav-/, '') ?? null
  const selection = () => useCanvasStore.getState().selectedNodeIds

  /** Focus in the list, on its second row — something other than what the board has selected. */
  async function intoTheList() {
    await act(async () => { navTree().focus() })
    await navKey('Home')
    await navKey('ArrowDown')
    const row = onRow()!
    expect(row).toBeTruthy()
    return row
  }

  it('T traces the row the keys are on — not what was selected before', async () => {
    await mount({ draft: false })
    await settled()
    await act(async () => { useCanvasStore.getState().selectNode('d:0') })
    const row = await intoTheList()
    expect(row).not.toBe('d:0')
    await navKey('t')
    expect(selection()).toEqual([row])
    await waitFor(() => expect(document.querySelector('[data-trace-role="focus"]')).not.toBeNull(), { timeout: 8000 })
    const traced = [...document.querySelectorAll('[data-trace-role="focus"]')].map((el) => el.closest<HTMLElement>('.react-flow__node')!.dataset.id!)
    expect(traced.every((id) => id === row || id.startsWith(`${row}/`))).toBe(true)
  }, 20000)

  it('F2 renames the row the keys are on, and the list has the focus again once it is named', async () => {
    await mount({ draft: true })
    await settled()
    const row = await intoTheList()
    await navKey('F2')
    expect(selection()).toEqual([row])
    const input = await screen.findByPlaceholderText('Enter name...')
    await waitFor(() => expect(input).toHaveFocus())
    await act(async () => {
      fireEvent.change(input, { target: { value: 'Named from the list' } })
      fireEvent.keyDown(input, { key: 'Enter' })
    })
    await waitFor(() => expect(document.querySelector(`.react-flow__node[data-id="${CSS.escape(row)}"]`)!.textContent).toContain('Named from the list'))
    await waitFor(() => expect(navTree()).toHaveFocus())
  }, 20000)

  it('? lists the board’s keys, and Esc reaches the board', async () => {
    await mount({ draft: false })
    await settled()
    await intoTheList()
    const heard = vi.fn()
    window.addEventListener('keydown', heard)
    await navKey('?', { shiftKey: true })
    window.removeEventListener('keydown', heard)
    await screen.findByRole('dialog', { name: 'Keyboard shortcuts' })
    expect(heard).not.toHaveBeenCalled()
    await press('Escape')
    await waitFor(() => expect(shortcuts()).toBeNull())
    // Esc in the list goes on to the board: it lets go of the selection.
    await act(async () => { useCanvasStore.getState().selectNode('d:1') })
    await act(async () => { navTree().focus() })
    await navKey('Escape')
    expect(selection()).toEqual([])
  }, 15000)

  it('keeps the keys its list takes: they reach nothing past it', async () => {
    await mount({ draft: false })
    await settled()
    await intoTheList()
    const heard = vi.fn()
    window.addEventListener('keydown', heard)
    for (const key of ['ArrowDown', 'ArrowUp', 'Home', 'End', ' ', 'Enter']) await navKey(key)
    window.removeEventListener('keydown', heard)
    expect(heard).not.toHaveBeenCalled()
  })
})
