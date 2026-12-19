/**
 * Filter columns: a table's rows narrowed by name, on its card. For this board only, while it is
 * open — never saved. What the reader types settles a moment after the last key; then the table's
 * matching columns no page has brought yet are asked of the server (the board's own ask), and
 * drawn while they match.
 *
 * Kept outside the node data (the `BoardPorts` pattern): opening the box or typing in it re-renders
 * one card, and a settled filter lays the board out once.
 */
import { createContext, useContext, useSyncExternalStore } from 'react'

/** The filter settles this long after the last key. */
export const SETTLE_MS = 250
/** The server is asked this long after the filter settles: 300 ms after the last key, as the Lens. */
export const ASK_MS = 50
/** The most matching columns asked of the server for one table. */
export const FOUND_MAX = 100

export interface ColumnFilter {
  /** What the rows are narrowed to, as typed; matched case-insensitively. */
  query: string
  /** The server's answer to it: the matching columns, and whether more match than it sent.
   *  Absent: not asked yet, or nothing to ask (every column is loaded). */
  found?: { urns: ReadonlySet<string>; more: boolean }
}

export class ColumnFilters {
  private filters: ReadonlyMap<string, ColumnFilter> = new Map()
  private editingId: string | null = null
  private readonly listeners = new Set<() => void>()

  subscribe = (listener: () => void) => {
    this.listeners.add(listener)
    return () => { this.listeners.delete(listener) }
  }
  /** Every table's filter: a new map each time one changes, the same one otherwise. */
  all = (): ReadonlyMap<string, ColumnFilter> => this.filters
  get = (id: string): ColumnFilter | undefined => this.filters.get(id)
  /** The table whose filter box is open (one at a time). */
  editing = (): string | null => this.editingId

  edit(id: string | null) {
    if (this.editingId === id) return
    this.editingId = id
    this.emit()
  }

  /** Narrow a table's rows to this (blank: no filter). */
  set(id: string, query: string) {
    const q = query.trim()
    if ((this.filters.get(id)?.query ?? '') === q) return
    const next = new Map(this.filters)
    if (q) next.set(id, { query: q })
    else next.delete(id)
    this.filters = next
    this.emit()
  }

  /** The server's answer for a table's filter — dropped when the filter changed meanwhile. */
  found(id: string, query: string, urns: readonly string[], more: boolean) {
    const current = this.filters.get(id)
    if (!current || current.query !== query) return
    const next = new Map(this.filters)
    next.set(id, { query, found: { urns: new Set(urns), more } })
    this.filters = next
    this.emit()
  }

  private emit() {
    for (const l of this.listeners) l()
  }
}

export const ColumnFiltersContext = createContext<ColumnFilters | null>(null)

const NONE = new ColumnFilters()

/** The board's column filters (a board's own; none outside a board). */
export const useColumnFilters = (): ColumnFilters => useContext(ColumnFiltersContext) ?? NONE

/** A table's filter, if it has one. */
export function useColumnFilter(id: string): ColumnFilter | undefined {
  const store = useColumnFilters()
  return useSyncExternalStore(store.subscribe, () => store.get(id), () => undefined)
}

/** Whether a table's filter box is open. */
export function useEditingColumns(id: string): boolean {
  const store = useColumnFilters()
  return useSyncExternalStore(store.subscribe, () => store.editing() === id, () => false)
}
