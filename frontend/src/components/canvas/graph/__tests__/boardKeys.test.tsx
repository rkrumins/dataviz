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
const zoom = () => screen.getByRole('button', { name: 'Zoom to 100%' }).textContent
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
})
