/**
 * A table's columns as a screen reader and the keyboard meet them: a list of options, each selected
 * as the board selects it (`aria-selected`, on its row). Focus stays on the list, and the column it
 * stands on is its active option (`aria-activedescendant`): a column takes no focus of its own, so
 * the board's one tab stop and what keeps focus on the board (a11y/BoardTabStop.tsx) deal with the
 * card alone.
 *
 * → on the table goes in (a11y/useBoardKeys.ts), and Tab from it. ↑ ↓ Home End move and select the
 * column moved to — with Ctrl or ⌘ they move alone, and held, the selection waits for the key's
 * release, as between cards. Space adds the column to the selection or takes it out; ← goes back to
 * the table. A key that acts on what is selected (Enter, F2, F, C, T, Delete) selects the column
 * first and goes on to the board's keys, as from a card (`selectForKey`).
 */
import { useRef, useState, type FocusEvent, type KeyboardEvent, type PointerEvent, type ReactNode } from 'react'
import { useCanvasStore } from '@/store/canvas'
import { selectForKey, selectOnly } from '../a11y/useBoardKeys'
import { rowElementId } from '../a11y/ids'

export function RowsList({ rows, label, tab, row, children }: {
  /** Its columns drawn, in order. */
  rows: readonly string[]
  /** Its name ("Columns of orders"). */
  label: string
  /** In the tab order with its card alone (CardTabContext). */
  tab: 0 | -1
  /** Draws a column; `active`: the one the list stands on. */
  row: (id: string, index: number, active: boolean) => ReactNode
  /** What it shows in place of columns: loading, nothing inside, no match. */
  children?: ReactNode
}) {
  const [at, setAt] = useState<string | null>(null)
  // A key held down: the column it stopped on, selected when it is let go.
  const pending = useRef<string | null>(null)
  const active = at != null && rows.includes(at) ? at : rows[0] ?? null
  if (!active) return <div className="gx-rows-list">{children}</div>

  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.altKey) return
    const take = () => { e.preventDefault(); e.stopPropagation() }
    const mod = e.ctrlKey || e.metaKey
    switch (e.key) {
      case 'ArrowDown':
      case 'ArrowUp':
      case 'Home':
      case 'End': {
        if (e.shiftKey) return
        take()
        const i = rows.indexOf(active)
        const to = rows[e.key === 'Home' ? 0
          : e.key === 'End' ? rows.length - 1
          : Math.max(0, Math.min(rows.length - 1, i + (e.key === 'ArrowDown' ? 1 : -1)))]
        if (to === active) return
        setAt(to)
        if (mod) { pending.current = null; return }
        if (e.repeat) pending.current = to
        else { pending.current = null; selectOnly(to) }
        return
      }
      case 'ArrowLeft':
        if (mod || e.shiftKey) return
        take()
        e.currentTarget.closest<HTMLElement>('.react-flow__node')?.focus({ preventScroll: true })
        return
      case 'ArrowRight':
        // A column holds nothing the board draws.
        if (mod || e.shiftKey) return
        take()
        return
      case ' ':
        if (mod) return
        take()
        useCanvasStore.getState().selectNode(active, true)
        return
      default:
        if (!mod) selectForKey(e.key, active)
    }
  }
  const onKeyUp = () => {
    const to = pending.current
    if (!to) return
    pending.current = null
    selectOnly(to)
  }
  // In from the table: it stands on a column selected, if any — else where it last stood.
  const onFocus = (e: FocusEvent<HTMLDivElement>) => {
    if (e.target !== e.currentTarget) return
    const selected = useCanvasStore.getState().selectedNodeIds
    const on = rows.find((id) => selected.includes(id))
    if (on) setAt(on)
  }
  // A column pressed: the list stands on it (the press gives the list focus).
  const onPointerDown = (e: PointerEvent<HTMLDivElement>) => {
    const id = (e.target as HTMLElement).closest<HTMLElement>('[data-row-id]')?.dataset.rowId
    if (id && rows.includes(id)) setAt(id)
  }
  return (
    <div
      className="gx-rows-list"
      role="listbox"
      aria-label={label}
      aria-multiselectable
      aria-activedescendant={rowElementId(active)}
      tabIndex={tab}
      data-gx-part="rows"
      onKeyDown={onKeyDown}
      onKeyUp={onKeyUp}
      onFocus={onFocus}
      onPointerDown={onPointerDown}
    >
      {rows.map((id, i) => row(id, i, id === active))}
      {children}
    </div>
  )
}
