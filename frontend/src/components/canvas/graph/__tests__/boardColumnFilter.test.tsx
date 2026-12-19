/**
 * Filter columns, R4.5: a table's rows narrowed by name on its card. The box takes the name's place
 * (from the card's hover tools or its menu); the rows narrow a moment after the last key; the
 * columns that match and no page brought are asked of the server and drawn while they match; the
 * footer counts the matches; and with none, a row says so. Esc or × clears it. Lines from the
 * columns it leaves out land on the footer, as for any column the card does not list.
 */
import 'fake-indexeddb/auto'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { useCanvasStore } from '@/store/canvas'
import { useExplorerTopLevelFeed } from '@/store/graphExplorer'
import { moreTileId } from '../model/types'
import { calls, chevronOf, mount, nodeEl, press, resetBoard, settled } from './boardEditKit'

/** One of each down to two tables of 150 columns: a table's first page brings 100 of them. */
const WIDE = { systems: 2, applications: 1, containers: 1, nested: 1, tables: 2, columns: 150, hugeEvery: 1_000_000 }
/** Three columns a table: its first page brings them all. */
const SMALL = { ...WIDE, columns: 3 }
const TABLE = 'd:0/s:0/a:0/c:0/n:0/t:0'
const col = (i: number) => `${TABLE}/col:${i}`
/** Where risk_band falls among a table's columns (the 24th name, then every 25th: risk_band_1…). */
const RISK = [23, 48, 73, 98, 123, 148].map(col)

/** Open each container down to `urn`, from the top. */
async function openDown(urn: string) {
  const parts = urn.split('/')
  for (let i = 1; i <= parts.length; i++) {
    const id = parts.slice(0, i).join('/')
    await waitFor(() => expect(nodeEl(id)?.querySelector('.gx-chevron')).toBeTruthy(), { timeout: 8000 })
    await act(async () => { fireEvent.click(chevronOf(id)) })
    await settled()
  }
}
const rowsOf = (id: string) => [...nodeEl(id)!.querySelectorAll('[data-row-id]')].map((el) => el.getAttribute('data-row-id'))
const box = () => screen.queryByRole('textbox', { name: /^Column filter for/ }) as HTMLInputElement | null
const chip = () => nodeEl(TABLE)?.querySelector<HTMLElement>('.gx-filter-chip') ?? null
const count = () => nodeEl(TABLE)?.querySelector('.gx-match-count')?.textContent ?? null
const noMatch = () => nodeEl(TABLE)?.querySelector('.gx-no-match')?.textContent ?? null
/** The board's asks of the server for a table's columns by name. */
const asks = () => calls.filter((c) => c.method === 'getChildrenWithEdges' && c.args.includes('"searchQuery"'))
const type = (text: string) => act(async () => { fireEvent.change(box()!, { target: { value: text } }) })
const pause = (ms: number) => act(async () => { await new Promise((r) => setTimeout(r, ms)) })

/** Its hover tools, the pointer on it: Filter columns. */
async function filterFromTools(id: string) {
  await act(async () => { fireEvent.pointerOver(nodeEl(id)!.querySelector(`[data-entity-id="${CSS.escape(id)}"]`)!) })
  const tool = await screen.findByRole('button', { name: /^Filter columns of/ })
  await act(async () => { fireEvent.click(tool) })
  await waitFor(() => expect(box()).not.toBeNull())
}

beforeEach(() => {
  vi.useRealTimers()
  localStorage.clear()
  document.documentElement.classList.add('reduce-motion')
})
afterEach(() => {
  document.documentElement.classList.remove('reduce-motion')
  resetBoard()
})

describe('Filter columns', () => {
  it('narrows a table’s rows as the reader types, and draws the matches no page brought', async () => {
    await mount({ draft: false, more: WIDE })
    await openDown(TABLE)
    await waitFor(() => expect(rowsOf(TABLE)).toHaveLength(12))
    await filterFromTools(TABLE)
    expect(document.activeElement).toBe(box())
    await type('risk')
    // Four on the first page, then the two the server found past it — six, in name order.
    await waitFor(() => expect(rowsOf(TABLE)).toEqual(RISK), { timeout: 5000 })
    expect(count()).toContain('6 of 150 match')
    expect(asks()).toHaveLength(1)
    expect(asks()[0].args).toContain('"searchQuery":"risk"')
    // Enter keeps the filter: the box closes, the type line carries it.
    await act(async () => { fireEvent.keyDown(box()!, { key: 'Enter' }) })
    expect(box()).toBeNull()
    expect(chip()?.textContent).toContain('risk')
    expect(rowsOf(TABLE)).toEqual(RISK)
    // Nothing more to ask while the filter stands.
    await pause(400)
    expect(asks()).toHaveLength(1)
  }, 40000)

  it('says when no column matches — and Esc clears the filter, leaving the board’s selection', async () => {
    await mount({ draft: false, more: WIDE })
    await openDown(TABLE)
    await act(async () => { useCanvasStore.getState().selectNode(TABLE) })
    await filterFromTools(TABLE)
    await type('zzz')
    // The server found none: none at all.
    await waitFor(() => expect(noMatch()).toBe('No columns match'), { timeout: 5000 })
    expect(rowsOf(TABLE)).toEqual([])
    expect(count()).toContain('0 of 150 match')
    await act(async () => { fireEvent.keyDown(box()!, { key: 'Escape' }) })
    expect(box()).toBeNull()
    await waitFor(() => expect(rowsOf(TABLE)).toHaveLength(12))
    expect(chip()).toBeNull()
    expect(noMatch()).toBeNull()
    expect(nodeEl(TABLE)!.textContent).toContain('138 more columns')
    expect(useCanvasStore.getState().selectedNodeIds).toEqual([TABLE])
  }, 40000)

  it('asks nothing of the server when every column is loaded, keeps the filter on a click away, and × clears it', async () => {
    await mount({ draft: false, more: SMALL })
    await openDown(TABLE)
    await waitFor(() => expect(rowsOf(TABLE)).toHaveLength(3))
    // From its menu, this time.
    await act(async () => { fireEvent.contextMenu(nodeEl(TABLE)!.querySelector(`[data-entity-id="${CSS.escape(TABLE)}"]`)!) })
    await act(async () => { fireEvent.click(screen.getByText('Filter columns…')) })
    await waitFor(() => expect(box()).not.toBeNull())
    await type('created')
    await waitFor(() => expect(rowsOf(TABLE)).toEqual([col(1)]))
    expect(count()).toContain('1 of 3 match')
    expect(count()).not.toContain('+')
    await pause(400)
    expect(asks()).toHaveLength(0)
    // A click elsewhere keeps it.
    await act(async () => { fireEvent.blur(box()!) })
    expect(box()).toBeNull()
    expect(chip()?.textContent).toContain('created')
    // The chip reopens the box on it; its × clears it.
    await act(async () => { fireEvent.click(chip()!.querySelector('button[aria-label^="Columns filtered by"]')!) })
    await waitFor(() => expect(box()?.value).toBe('created'))
    await act(async () => { fireEvent.keyDown(box()!, { key: 'Enter' }) })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Clear the column filter' })) })
    await waitFor(() => expect(rowsOf(TABLE)).toHaveLength(3))
    expect(chip()).toBeNull()
  }, 40000)

  it('lands the lines of the columns it leaves out on the table’s footer', async () => {
    await mount({ draft: false, more: WIDE })
    await openDown(TABLE)
    // "amount" is listed, and its lineage leaves from its row.
    const fromRow = () => document.querySelector(`[data-line-id^="${TABLE}#row:${col(3)}>"]`)
    await waitFor(() => expect(fromRow()).not.toBeNull(), { timeout: 8000 })
    await filterFromTools(TABLE)
    await type('risk')
    await waitFor(() => expect(rowsOf(TABLE)).toEqual(RISK), { timeout: 5000 })
    await waitFor(() => expect(fromRow()).toBeNull())
    expect(document.querySelector(`[data-line-id^="${TABLE}#more>"]`)).not.toBeNull()
  }, 40000)

  it('narrows its table and nothing else: the top of the board still counts what it has not loaded', async () => {
    await mount({ draft: false, more: SMALL })
    // The top level holds more than its first page brought: 140 more than the three drawn.
    await act(async () => { useExplorerTopLevelFeed.setState({ hasMore: true, total: 143 }) })
    const topTile = () => nodeEl(moreTileId(null))?.querySelector('.gx-more')?.textContent ?? null
    await waitFor(() => expect(topTile()).toContain('140'))
    await openDown(TABLE)
    await filterFromTools(TABLE)
    await type('created')
    await waitFor(() => expect(rowsOf(TABLE)).toEqual([col(1)]))
    expect(topTile()).toContain('140')
  }, 40000)

  it('offers nothing in a trace: no tool, and a filter set before it narrows the board, not the trace', async () => {
    await mount({ draft: false, more: SMALL })
    await openDown(TABLE)
    await filterFromTools(TABLE)
    await type('created')
    await act(async () => { fireEvent.keyDown(box()!, { key: 'Enter' }) })
    await waitFor(() => expect(rowsOf(TABLE)).toEqual([col(1)]))
    await act(async () => { useCanvasStore.getState().selectNode(TABLE) })
    await press('t')
    await waitFor(() => expect(document.querySelector('[data-trace-role="focus"]')).not.toBeNull(), { timeout: 8000 })
    await act(async () => { fireEvent.pointerOver(document.querySelector('[data-trace-role="focus"]')!) })
    expect(screen.queryByRole('button', { name: /^Filter columns of/ })).toBeNull()
    expect(chip()).toBeNull()
  }, 40000)
})
