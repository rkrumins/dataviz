/**
 * The Graph board's menu, read as a menu (`menuRole`): a menu named by its header, whose items are
 * menu items — a switch on an item's row a checkbox item, a divider a separator — that ↑, ↓, Home
 * and End move through, round from either end; a disabled item still takes focus, so what it says of
 * why is read, and does nothing. Without it, every other canvas's menu keeps its plain buttons.
 */
import { act, fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { CanvasContextMenu, type ContextMenuAction } from '../CanvasContextMenu'

function actions() {
  const open = vi.fn()
  const off = vi.fn()
  const flip = vi.fn()
  const list: ContextMenuAction[] = [
    { id: 'open', label: 'Open', icon: 'ChevronsDown', dividerAfter: true, onClick: open },
    { id: 'off', label: 'Move here', icon: 'Move', disabled: true, hint: 'Nothing to move it into', onClick: off },
    { id: 'show', label: 'Show changes', icon: 'Eye', toggle: { label: 'Only mine', checked: true, onChange: flip }, onClick: vi.fn() },
  ]
  return { list, open, off, flip }
}

function show(menuRole: boolean, list: ContextMenuAction[]) {
  return render(
    <CanvasContextMenu
      isOpen
      position={{ x: 10, y: 10 }}
      target={{ type: 'node', id: 'n1' }}
      onClose={vi.fn()}
      customActions={list}
      menuRole={menuRole}
    />,
  )
}

describe('CanvasContextMenu — read as a menu (menuRole)', () => {
  it('is a menu named by its header, of menu items, a checkbox item and a separator', () => {
    const { list, flip } = actions()
    show(true, list)
    const menu = screen.getByRole('menu')
    expect(menu).toHaveAccessibleName('Node Actions')
    expect(screen.getAllByRole('menuitem').map((el) => el.textContent)).toEqual([
      expect.stringContaining('Open'),
      expect.stringContaining('Move here'),
      expect.stringContaining('Show changes'),
    ])
    const box = screen.getByRole('menuitemcheckbox', { name: 'Only mine' })
    expect(box).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(box)
    expect(flip).toHaveBeenCalledWith(false)
    expect(menu.querySelectorAll('[role="separator"]')).toHaveLength(1)
    // Its rows stand aside: the menu owns its items.
    for (const item of screen.getAllByRole('menuitem')) expect(item.parentElement).toHaveAttribute('role', 'none')
  })

  it('keeps a disabled item in reach, saying why, and doing nothing', () => {
    const { list, off } = actions()
    show(true, list)
    const item = screen.getByRole('menuitem', { name: /Move here/ })
    expect(item).not.toBeDisabled()
    expect(item).toHaveAttribute('aria-disabled', 'true')
    expect(item).toHaveTextContent('Nothing to move it into')
    fireEvent.click(item)
    expect(off).not.toHaveBeenCalled()
  })

  it('moves with ↑, ↓, Home and End, round from either end', () => {
    const { list } = actions()
    show(true, list)
    const items = [...screen.getAllByRole('menuitem'), screen.getByRole('menuitemcheckbox')]
    const order = [...document.querySelectorAll<HTMLElement>('[role="menuitem"], [role="menuitemcheckbox"]')]
    expect(order).toHaveLength(items.length)
    act(() => order[0].focus())
    const key = (k: string) => fireEvent.keyDown(document.activeElement!, { key: k })
    key('ArrowDown')
    expect(document.activeElement).toBe(order[1])
    key('End')
    expect(document.activeElement).toBe(order[order.length - 1])
    key('ArrowDown')
    expect(document.activeElement).toBe(order[0])
    key('ArrowUp')
    expect(document.activeElement).toBe(order[order.length - 1])
    key('Home')
    expect(document.activeElement).toBe(order[0])
  })

  it('leaves every other canvas’s menu as it was: buttons, a switch, a disabled button', () => {
    const { list, open } = actions()
    show(false, list)
    expect(screen.queryByRole('menu')).toBeNull()
    expect(screen.queryAllByRole('menuitem')).toHaveLength(0)
    expect(screen.getByRole('switch', { name: 'Only mine' })).toHaveAttribute('aria-checked', 'true')
    expect(screen.getByRole('button', { name: /Move here/ })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: /^Open/ }))
    expect(open).toHaveBeenCalled()
    const first = screen.getByRole('button', { name: /^Open/ })
    act(() => first.focus())
    fireEvent.keyDown(first, { key: 'ArrowDown' })
    expect(document.activeElement).toBe(first)
  })
})
