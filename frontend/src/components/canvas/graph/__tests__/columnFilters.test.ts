/**
 * Filter columns' store: one filter per table, the box open on one table at a time, and the
 * server's answer kept only for the filter it answered.
 */
import { describe, expect, it, vi } from 'vitest'

import { ColumnFilters } from '../state/columnFilters'

describe('the column filters of a board', () => {
  it('keeps a table’s filter as typed, trimmed; a blank one is no filter', () => {
    const filters = new ColumnFilters()
    filters.set('t', '  customer ')
    expect(filters.get('t')).toEqual({ query: 'customer' })
    filters.set('t', '   ')
    expect(filters.get('t')).toBeUndefined()
    expect(filters.all().size).toBe(0)
  })

  it('tells its readers of each change, and of nothing that changes nothing', () => {
    const filters = new ColumnFilters()
    const heard = vi.fn()
    const stop = filters.subscribe(heard)
    const before = filters.all()
    filters.set('t', 'customer')
    expect(heard).toHaveBeenCalledTimes(1)
    expect(filters.all()).not.toBe(before)
    const after = filters.all()
    filters.set('t', 'customer ')
    filters.set('u', '')
    filters.edit(null)
    expect(heard).toHaveBeenCalledTimes(1)
    expect(filters.all()).toBe(after)
    stop()
    filters.set('t', 'id')
    expect(heard).toHaveBeenCalledTimes(1)
  })

  it('opens the box on one table at a time', () => {
    const filters = new ColumnFilters()
    filters.edit('t')
    expect(filters.editing()).toBe('t')
    filters.edit('u')
    expect(filters.editing()).toBe('u')
    filters.edit(null)
    expect(filters.editing()).toBeNull()
  })

  it('keeps the server’s answer for the filter it answered — and drops one the reader typed past', () => {
    const filters = new ColumnFilters()
    filters.set('t', 'cust')
    filters.set('t', 'customer')
    // The answer to "cust" arrives late: the filter is "customer" now.
    filters.found('t', 'cust', ['t.c1'], false)
    expect(filters.get('t')).toEqual({ query: 'customer' })
    filters.found('t', 'customer', ['t.c4', 't.c5'], true)
    expect(filters.get('t')?.found).toEqual({ urns: new Set(['t.c4', 't.c5']), more: true })
    // Cleared meanwhile: nothing to answer.
    filters.set('t', '')
    filters.found('t', 'customer', ['t.c4'], false)
    expect(filters.get('t')).toBeUndefined()
  })

  it('asks afresh once the filter changes: a new filter carries no answer', () => {
    const filters = new ColumnFilters()
    filters.set('t', 'customer')
    filters.found('t', 'customer', ['t.c4'], false)
    filters.set('t', 'customer_id')
    expect(filters.get('t')).toEqual({ query: 'customer_id' })
  })
})
