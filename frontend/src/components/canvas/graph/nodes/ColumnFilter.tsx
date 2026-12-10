/**
 * Filter columns, on a table's card: the box that takes the name's place while the reader types,
 * and the chip the type line carries once it is closed with a filter set. The rows narrow a moment
 * after the last key; Enter or a click elsewhere keeps the filter, Esc or × clears it. The board's
 * keys stay out of the box.
 */
import { useEffect, useRef, useState } from 'react'
import { ListFilter, X } from 'lucide-react'
import { SETTLE_MS, useColumnFilters } from '../state/columnFilters'
import { useCardTab } from '../state/boardCursor'

export function ColumnFilterBox({ id, name }: { id: string; name: string }) {
  const tab = useCardTab()
  const filters = useColumnFilters()
  const [value, setValue] = useState(() => filters.get(id)?.query ?? '')
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const input = useRef<HTMLInputElement>(null)
  useEffect(() => () => clearTimeout(timer.current), [])
  // Focused without scrolling: the board's own container would scroll the input into view.
  useEffect(() => { input.current?.focus({ preventScroll: true }) }, [])
  const settle = (query: string) => {
    clearTimeout(timer.current)
    filters.set(id, query)
  }
  /** Closes the box, keeping the filter as given (blank: none). Once only: a box closed by Esc or
   *  Enter is not closed again by the blur that follows. */
  const close = (query: string) => {
    if (filters.editing() !== id) return
    settle(query)
    filters.edit(null)
  }
  return (
    <span className="gx-text nodrag nopan flex items-center gap-1.5 min-w-0 flex-1 h-8 pl-2 pr-1 rounded-lg border border-accent-lineage/45 bg-canvas-elevated shadow-[0_0_0_3px_rgb(var(--nx-lineage-in-rgb)/0.08)]">
      <ListFilter className="w-3.5 h-3.5 flex-shrink-0 text-ink-muted" aria-hidden />
      <input tabIndex={tab}
        ref={input}
        value={value}
        placeholder="Filter columns…"
        aria-label={`Column filter for ${name}`}
        className="min-w-0 flex-1 bg-transparent text-[12.5px] leading-[16px] text-ink placeholder:text-ink-muted/70 outline-none"
        onChange={(e) => {
          const next = e.target.value
          setValue(next)
          clearTimeout(timer.current)
          timer.current = setTimeout(() => filters.set(id, next), SETTLE_MS)
        }}
        onKeyDown={(e) => {
          e.stopPropagation()
          if (e.key === 'Escape') { e.preventDefault(); close('') }
          else if (e.key === 'Enter') { e.preventDefault(); close(value) }
        }}
        onBlur={() => close(value)}
        onClick={(e) => e.stopPropagation()}
        onDoubleClick={(e) => e.stopPropagation()}
      />
      {value && (
        <button
          type="button" tabIndex={tab}
          className="flex-shrink-0 w-5 h-5 rounded flex items-center justify-center text-ink-muted hover:text-ink hover:bg-black/[0.06] dark:hover:bg-white/[0.08]"
          aria-label="Clear the filter"
          title="Clear"
          // The box keeps the focus: clearing is not leaving it.
          onMouseDown={(e) => e.preventDefault()}
          onClick={(e) => { e.stopPropagation(); setValue(''); settle('') }}
        >
          <X className="w-3 h-3" />
        </button>
      )}
    </span>
  )
}

/** What a table's rows are narrowed to: a click opens the box again, × clears it. */
export function ColumnFilterChip({ id, query }: { id: string; query: string }) {
  const tab = useCardTab()
  const filters = useColumnFilters()
  return (
    <span className="gx-filter-chip nodrag nopan inline-flex items-center gap-0.5 min-w-0 max-w-[120px] h-[16px] pl-1.5 pr-0.5 rounded-full bg-accent-lineage/10 text-accent-lineage text-[10.5px] font-medium flex-shrink-0">
      <button
        type="button" tabIndex={tab}
        className="inline-flex items-center gap-1 min-w-0"
        title={`Columns filtered by “${query}” — change`}
        aria-label={`Columns filtered by ${query} — change the filter`}
        onClick={(e) => { e.stopPropagation(); filters.edit(id) }}
      >
        <ListFilter className="w-2.5 h-2.5 flex-shrink-0" aria-hidden />
        <span className="truncate">{query}</span>
      </button>
      <button
        type="button" tabIndex={tab}
        className="flex-shrink-0 w-3.5 h-3.5 rounded-full flex items-center justify-center hover:bg-accent-lineage/15"
        aria-label="Clear the column filter"
        title="Clear the filter"
        onClick={(e) => { e.stopPropagation(); filters.set(id, '') }}
      >
        <X className="w-2.5 h-2.5" />
      </button>
    </span>
  )
}
