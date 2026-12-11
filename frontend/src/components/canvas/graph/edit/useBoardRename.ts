/**
 * Rename on the board — F2, or the card's menu: the name edited in place, over the name itself. In
 * the Business view it is the business label where the entity has one, as the card shows it (and as
 * the Context View renames). An entity not in view is gone to first, and the box opens once the
 * camera has come to rest there.
 */
import { useCallback } from 'react'

import type { LineageNode } from '@/store/canvas'
import { usePersonaMode } from '@/store/persona'

export interface BoardRenameDeps {
  /** The board may change the graph now. */
  canWrite: () => boolean
  entityOf: (id: string) => LineageNode | undefined
  /** Goes to the entity on the board (opening its way there). */
  reveal: (id: string) => Promise<unknown>
  /** The shared inline edit (`useCanvasInteractions`), whose save stages the rename. */
  startInlineEdit: (id: string, value: string, position: { x: number; y: number }, field: 'label' | 'businessLabel') => void
}

/** What holds an entity's name on the board: a column's row, an island's or a section's title, else
 *  its card. */
export function nameElementOf(id: string): HTMLElement | null {
  const esc = CSS.escape(id)
  const row = document.querySelector<HTMLElement>(`.gx-board [data-row-id="${esc}"]`)
  if (row) return row
  const view = document.querySelector<HTMLElement>(`.gx-board [data-entity-id="${esc}"]`)
  return view?.querySelector<HTMLElement>('.gx-island__title, .gx-section__title') ?? view
}

const inside = (r: DOMRect, b: DOMRect) =>
  r.width > 0 && r.left >= b.left && r.right <= b.right && r.top >= b.top && r.bottom <= b.bottom

const nextFrame = () => new Promise<void>((resolve) => requestAnimationFrame(() => resolve()))

/** Where the element is once it stops moving (a camera glide), within `maxMs`. */
async function restingRect(find: () => HTMLElement | null, maxMs = 1000): Promise<DOMRect | null> {
  const start = performance.now()
  let last: DOMRect | null = null
  while (performance.now() - start < maxMs) {
    await nextFrame()
    const rect = find()?.getBoundingClientRect() ?? null
    if (rect && last && rect.x === last.x && rect.y === last.y && rect.width === last.width) return rect
    last = rect
  }
  return last
}

export function useBoardRename({ canWrite, entityOf, reveal, startInlineEdit }: BoardRenameDeps) {
  const persona = usePersonaMode()
  return useCallback(async (id: string) => {
    if (!canWrite() || !entityOf(id)) return
    const board = document.querySelector<HTMLElement>('.gx-board')?.getBoundingClientRect()
    const shown = nameElementOf(id)?.getBoundingClientRect()
    if (!board || !shown || !inside(shown, board)) await reveal(id)
    const rect = await restingRect(() => nameElementOf(id))
    // Read again: the way there can end in a trace, or the entity be gone.
    const node = entityOf(id)
    if (!rect || !node || !canWrite()) return
    const business = persona === 'business' ? String(node.data?.businessLabel ?? '').trim() : ''
    startInlineEdit(
      id,
      business ? String(node.data.businessLabel) : String(node.data?.label || id),
      { x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 },
      business ? 'businessLabel' : 'label',
    )
  }, [canWrite, entityOf, reveal, startInlineEdit, persona])
}
