/**
 * The board from the keyboard: the keys a focused card or tile answers, and focus followed.
 *
 * Only a key pressed on a card's own element (or on the board, while it holds the tab stop) is
 * taken: a card's buttons, a filter's input and an editor keep theirs.
 *  - ↑ ↓ step through the board in reading order (`readingOrder`), Home and End to its first and
 *    last; each step selects what it lands on, as a click would — with Ctrl or ⌘ held it moves
 *    without selecting. A key held down selects where it stops (on its release): each selection
 *    would swap the details.
 *  - → opens a closed container (a card too deep to open here: focus inside it), or steps into an
 *    open one; ← closes an open container, or steps out to what holds it. In Flow, where no open
 *    container is drawn, ← closes the one the card is drawn out of.
 *  - Space adds the card to the selection, or takes it off. Enter or Space on a tile presses it.
 *  - Shift+F10, or the menu key, opens the card's menu at the card (the menu takes focus, and gives
 *    it back when it closes); the contextmenu event the browser sends after either is swallowed.
 *  - Enter, F2, F and C act on the one entity selected, Delete, Backspace and T on every one: the
 *    focused card is selected first (alone, unless the selection already holds it, for the keys
 *    that act on all of it), then the key goes on to the canvas's keys (useCanvasKeyboard).
 * A card that isn't on screen is brought there by the camera's least move first.
 */
import { useRef } from 'react'
import type { FocusEvent, KeyboardEvent, MouseEvent } from 'react'
import { useCanvasStore } from '@/store/canvas'
import { useStableHandlers } from '../useStableCallback'
import type { BoardCursor } from '../state/boardCursor'
import type { VisibleItem } from '../model/types'
import type { ReadingOrder } from './readingOrder'
import { nameIdOf } from './ids'
import { byKeyboard } from './modality'

export interface BoardKeysOptions {
  cursor: BoardCursor
  /** The board's reading order as drawn now. */
  order: () => ReadingOrder
  /** What the board draws as `id` (a deck or an edge chip: nothing). */
  item: (id: string) => VisibleItem | undefined
  /** Flow (or a trace, drawn in Flow): no open container is drawn. */
  flow: () => boolean
  /** Open a closed container or close an open one (a card too deep to open here: focus inside). */
  toggle: (id: string) => void
  /** The camera's least move that shows `id`; nothing when it is in view. */
  reach: (id: string) => void
  /** Space: `id` joins the selection, or leaves it. */
  pick: (id: string) => void
  /** Shift+F10, or the menu key: the card's menu, opened at its element. */
  menu: (id: string, el: HTMLElement) => void
}

export interface BoardKeys {
  onKeyDown: (e: KeyboardEvent<HTMLElement>) => void
  onKeyUp: (e: KeyboardEvent<HTMLElement>) => void
  onFocus: (e: FocusEvent<HTMLElement>) => void
  onBlur: (e: FocusEvent<HTMLElement>) => void
  onContextMenuCapture: (e: MouseEvent<HTMLElement>) => void
}

/** How long after Shift+F10 or the menu key the browser's own contextmenu event is taken as theirs. */
const MENU_ECHO_MS = 600

/** Keys that act on the one entity selected: the focused card becomes the selection. */
const ON_ONE = new Set(['Enter', 'F2', 'f', 'c'])
/** Keys that act on every entity selected: the focused card joins them only if it isn't one. */
const ON_ALL = new Set(['Delete', 'Backspace', 't'])

/** `id` becomes the selection, alone. */
export function selectOnly(id: string) {
  const s = useCanvasStore.getState()
  if (s.selectedNodeIds.length === 1 && s.selectedNodeIds[0] === id) return
  s.selectNode(id)
}

/** The key acts on what is selected (once it goes on to the canvas's keys). */
export const actsOnSelection = (key: string) => ON_ONE.has(key) || ON_ALL.has(key)

/** A key that acts on what is selected, pressed where the keys are on `id` (a card, or the
 *  navigator's row): `id` is selected first — alone, unless the key acts on every entity selected
 *  and the selection holds it already. */
export function selectForKey(key: string, id: string) {
  if (ON_ONE.has(key)) selectOnly(id)
  else if (ON_ALL.has(key) && !useCanvasStore.getState().selectedNodeIds.includes(id)) selectOnly(id)
}

export function useBoardKeys(o: BoardKeysOptions): BoardKeys {
  // A key held down: the card it stopped on, selected when it is let go.
  const pending = useRef<string | null>(null)
  // Until when a contextmenu event is the echo of a key that opened the menu already.
  const echoUntil = useRef(0)
  return useStableHandlers<BoardKeys>({
    onKeyDown: (e) => {
      const target = e.target as HTMLElement
      const card = target.classList.contains('react-flow__node') ? target : null
      const pane = !card && target.classList.contains('react-flow')
      if ((!card && !pane) || e.altKey) return
      const at = card?.dataset.id ?? o.cursor.active
      if (!at) return
      const mod = e.ctrlKey || e.metaKey
      const item = o.item(at)
      const entity = item?.kind === 'entity'
      const take = () => { e.preventDefault(); e.stopPropagation() }
      const move = (to: string) => {
        o.cursor.focus(to)
        o.reach(to)
        if (mod || o.item(to)?.kind !== 'entity') { pending.current = null; return }
        if (e.repeat) pending.current = to
        else { pending.current = null; selectOnly(to) }
      }
      switch (e.key) {
        case 'ArrowDown':
        case 'ArrowUp':
        case 'Home':
        case 'End': {
          if (e.shiftKey) return
          take()
          const { ids, at: index } = o.order()
          if (ids.length === 0) return
          const i = index.get(at)
          const down = e.key === 'ArrowDown'
          const to = e.key === 'Home' ? ids[0]
            : e.key === 'End' ? ids[ids.length - 1]
            : i == null ? (down ? ids[0] : ids[ids.length - 1])
            : ids[i + (down ? 1 : -1)]
          if (to && to !== at) move(to)
          return
        }
        case 'ArrowRight': {
          if (mod || e.shiftKey || pane) return
          take()
          if (item?.kind !== 'entity' || !item.isContainer) return
          if (!item.expanded || item.tooDeep) {
            if (!e.repeat) o.toggle(at)
            return
          }
          if (item.display === 'rows') {
            // A table: into its columns' list (nodes/RowsList.tsx), on the one selected — else where
            // the list last stood — which is selected, as a step in is.
            const list = card?.querySelector<HTMLElement>('[role="listbox"][data-gx-part="rows"]')
            if (!list) return
            const selected = useCanvasStore.getState().selectedNodeIds
            const to = item.rows.find((id) => selected.includes(id))
              ?? document.getElementById(list.getAttribute('aria-activedescendant') ?? '')?.dataset.rowId
            if (to) selectOnly(to)
            list.focus({ preventScroll: true })
            return
          }
          const ord = o.order()
          const i = ord.at.get(at)
          const first = i == null ? undefined : ord.ids[i + 1]
          if (first && ord.parentOf.get(first) === at) move(first)
          return
        }
        case 'ArrowLeft': {
          if (mod || e.shiftKey || pane) return
          take()
          if (o.flow()) {
            // Flow draws no open container: ← closes the one this card is drawn out of, which is
            // drawn again as a card, and takes focus.
            const holder = item?.parentId
            if (!holder || o.item(holder)?.kind !== 'entity' || e.repeat) return
            o.toggle(holder)
            move(holder)
            return
          }
          if (item?.kind === 'entity' && item.isContainer && item.expanded) {
            if (!e.repeat) o.toggle(at)
            return
          }
          const up = o.order().parentOf.get(at)
          if (up) move(up)
          return
        }
        case 'F10':
        case 'ContextMenu': {
          if ((e.key === 'F10' && !e.shiftKey) || mod || pane || !entity || !card) return
          take()
          echoUntil.current = performance.now() + MENU_ECHO_MS
          o.menu(at, card)
          return
        }
        case ' ':
        case 'Enter': {
          if (mod || pane) return
          if (!entity) {
            // A tile: its button.
            take()
            document.getElementById(nameIdOf(at))?.click()
            return
          }
          if (e.key === ' ') {
            take()
            o.pick(at)
            return
          }
          break
        }
      }
      if (pane || !entity || mod) return
      selectForKey(e.key, at)
    },
    onKeyUp: () => {
      const to = pending.current
      if (!to) return
      pending.current = null
      if (o.cursor.active === to) selectOnly(to)
    },
    onFocus: (e) => {
      const target = e.target as HTMLElement
      const card = target.closest<HTMLElement>('.react-flow__node')
      if (card?.dataset.id && e.currentTarget.contains(card)) {
        o.cursor.setActive(card.dataset.id)
        o.cursor.setKeyed(byKeyboard() ? card.dataset.id : null)
        return
      }
      if (!target.classList.contains('react-flow')) return
      o.cursor.setKeyed(null)
      // Tabbed into the board while the card it stops on isn't drawn: the camera brings it, and
      // focus goes on to it. (Focus the board took for a card a pan culled, or after giving up on
      // one, stays where it is.)
      const active = o.cursor.active
      if (byKeyboard() && active && !o.cursor.holding && !o.cursor.want) {
        o.cursor.focus(active)
        o.reach(active)
      }
    },
    onBlur: (e) => {
      const to = e.relatedTarget as Node | null
      if (!to || !e.currentTarget.contains(to)) o.cursor.setKeyed(null)
    },
    onContextMenuCapture: (e) => {
      if (performance.now() > echoUntil.current) return
      echoUntil.current = 0
      e.preventDefault()
      e.stopPropagation()
    },
  })
}
