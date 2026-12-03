/**
 * useCanvasKeyboard — shortcut reallocation (B9 / C8).
 *
 * `/` focuses the view search box, ⌘⇧F toggles the results panel, and the
 * canvas action palette moves off ⌘K (now app-wide only, see
 * layout/CommandPalette.tsx) onto ⌘⇧P. Plain `f` still opens the Lineage
 * Lens — the new ⌘⇧F binding must not shadow it.
 */
import { renderHook } from '@testing-library/react'
import { createEvent, fireEvent } from '@testing-library/react'
import { describe, it, expect, vi } from 'vitest'

import { useCanvasKeyboard } from '../useCanvasKeyboard'

function setup(overrides: Partial<Parameters<typeof useCanvasKeyboard>[0]['handlers']> = {}) {
  const handlers = {
    onFocusSearch: vi.fn(),
    onToggleSearchPanel: vi.fn(),
    onFocusLens: vi.fn(),
    onCommandPalette: vi.fn(),
    ...overrides,
  }
  renderHook(() => useCanvasKeyboard({ enabled: true, handlers }))
  return handlers
}

describe('useCanvasKeyboard — search shortcuts', () => {
  it('/ focuses the view search box', () => {
    const handlers = setup()

    fireEvent.keyDown(document.body, { key: '/' })

    expect(handlers.onFocusSearch).toHaveBeenCalledTimes(1)
  })

  it('/ typed into an input does not fire onFocusSearch', () => {
    const handlers = setup()
    const input = document.createElement('input')
    document.body.appendChild(input)

    fireEvent.keyDown(input, { key: '/' })

    expect(handlers.onFocusSearch).not.toHaveBeenCalled()
    document.body.removeChild(input)
  })

  it('Cmd/Ctrl+Shift+F toggles the search results panel', () => {
    const handlers = setup()

    fireEvent.keyDown(document.body, { key: 'f', metaKey: true, shiftKey: true })

    expect(handlers.onToggleSearchPanel).toHaveBeenCalledTimes(1)
  })

  it('plain f still opens the Lineage Lens', () => {
    const handlers = setup()

    fireEvent.keyDown(document.body, { key: 'f' })

    expect(handlers.onFocusLens).toHaveBeenCalledTimes(1)
    expect(handlers.onToggleSearchPanel).not.toHaveBeenCalled()
  })
})

describe('useCanvasKeyboard — command palette reallocation (C8)', () => {
  it('Cmd/Ctrl+K no longer opens the canvas action palette', () => {
    const handlers = setup()

    fireEvent.keyDown(document.body, { key: 'k', metaKey: true })

    expect(handlers.onCommandPalette).not.toHaveBeenCalled()
  })

  it('Cmd/Ctrl+Shift+P opens the canvas action palette', () => {
    const handlers = setup()

    fireEvent.keyDown(document.body, { key: 'p', metaKey: true, shiftKey: true })

    expect(handlers.onCommandPalette).toHaveBeenCalledTimes(1)
  })
})

describe('keys typed inside a keyboard scope (a drawer)', () => {
  it('never reach the canvas shortcuts', () => {
    const onDelete = vi.fn()
    const onTrace = vi.fn()
    renderHook(() => useCanvasKeyboard({ enabled: true, handlers: { onDelete, onTrace } }))
    const drawer = document.createElement('aside')
    drawer.setAttribute('data-keyboard-scope', 'drawer')
    const button = document.createElement('button')
    drawer.appendChild(button)
    document.body.appendChild(drawer)
    button.dispatchEvent(new KeyboardEvent('keydown', { key: 'Backspace', bubbles: true }))
    button.dispatchEvent(new KeyboardEvent('keydown', { key: 't', bubbles: true }))
    expect(onDelete).not.toHaveBeenCalled()
    expect(onTrace).not.toHaveBeenCalled()
    document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'Backspace', bubbles: true }))
    expect(onDelete).toHaveBeenCalledTimes(1)
    drawer.remove()
  })
})

describe('useCanvasKeyboard — F2 renames', () => {
  it('F2 calls onRename, and takes the key', () => {
    const handlers = setup({ onRename: vi.fn() })
    const event = createEvent.keyDown(document.body, { key: 'F2' })
    fireEvent(document.body, event)
    expect(handlers.onRename).toHaveBeenCalledTimes(1)
    expect(event.defaultPrevented).toBe(true)
  })

  it('with no handler, F2 is left to the page', () => {
    setup()
    const event = createEvent.keyDown(document.body, { key: 'F2' })
    fireEvent(document.body, event)
    expect(event.defaultPrevented).toBe(false)
  })
})

describe('useCanvasKeyboard — ? lists the canvas’s keys', () => {
  /** What the app's Help hears: it listens on the window, as AppLayout does. */
  function helpListener() {
    const heard = vi.fn()
    window.addEventListener('keydown', heard)
    return { heard, done: () => window.removeEventListener('keydown', heard) }
  }

  it('? calls onShowShortcuts, and the app’s Help never hears it', () => {
    const handlers = setup({ onShowShortcuts: vi.fn() })
    const help = helpListener()
    const event = createEvent.keyDown(document.body, { key: '?', shiftKey: true })
    fireEvent(document.body, event)
    help.done()
    expect(handlers.onShowShortcuts).toHaveBeenCalledTimes(1)
    expect(event.defaultPrevented).toBe(true)
    expect(help.heard).not.toHaveBeenCalled()
  })

  it('with no handler, ? is left to the app’s Help', () => {
    setup()
    const help = helpListener()
    const event = createEvent.keyDown(document.body, { key: '?', shiftKey: true })
    fireEvent(document.body, event)
    help.done()
    expect(event.defaultPrevented).toBe(false)
    expect(help.heard).toHaveBeenCalledTimes(1)
  })

  it('a modal open over the canvas keeps ?', () => {
    const handlers = setup({ onShowShortcuts: vi.fn() })
    const modal = document.createElement('div')
    modal.setAttribute('aria-modal', 'true')
    document.body.appendChild(modal)
    const help = helpListener()
    fireEvent.keyDown(document.body, { key: '?', shiftKey: true })
    help.done()
    modal.remove()
    expect(handlers.onShowShortcuts).not.toHaveBeenCalled()
    expect(help.heard).toHaveBeenCalledTimes(1)
  })

  it('? typed into a field stays a question mark', () => {
    const handlers = setup({ onShowShortcuts: vi.fn() })
    const input = document.createElement('input')
    document.body.appendChild(input)
    const event = createEvent.keyDown(input, { key: '?', shiftKey: true })
    fireEvent(input, event)
    input.remove()
    expect(handlers.onShowShortcuts).not.toHaveBeenCalled()
    expect(event.defaultPrevented).toBe(false)
  })
})
