/**
 * The Technical view's extras on the board, R4.5: a table's columns show their identifiers, as the
 * Context View's rows do — on a line below the name, which makes each row taller by it, or beside
 * the name at minimal density — and a card's hover tools offer the rest of its menu (More), as the
 * Graph canvas's toolbar does. The Business view has neither.
 */
import 'fake-indexeddb/auto'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { usePersonaStore } from '@/store/persona'
import { usePreferencesStore } from '@/store/preferences'
import { boardTokens } from '../layout/tokens'
import { chevronOf, mount, nodeEl, resetBoard, settled } from './boardEditKit'

/** One of each down to two tables of three columns. */
const SMALL = { systems: 2, applications: 1, containers: 1, nested: 1, tables: 2, columns: 3, hugeEvery: 1_000_000 }
const TABLE = 'd:0/s:0/a:0/c:0/n:0/t:0'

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
const rows = () => [...nodeEl(TABLE)!.querySelectorAll<HTMLElement>('[data-row-id]')]
/** What each row shows as its column's identifier (null: none). */
const ids = () => rows().map((row) => row.querySelector('.gx-row-id')?.textContent ?? null)
/** Each row's own identifier — its URN, the harness's identifier property. */
const own = () => rows().map((row) => row.dataset.rowId)
const heights = () => rows().map((row) => row.style.height)
const persona = (mode: 'business' | 'technical') => act(async () => { usePersonaStore.setState({ mode }) })
const density = () => usePreferencesStore.getState().canvasDensity

/** Its hover tools, the pointer on it. */
const pointAt = (id: string) => act(async () => { fireEvent.pointerOver(nodeEl(id)!.querySelector(`[data-entity-id="${CSS.escape(id)}"]`)!) })
const moreOf = (id: string) => within(nodeEl(id)!).queryByRole('button', { name: /^More for / })

beforeEach(() => {
  vi.useRealTimers()
  localStorage.clear()
  document.documentElement.classList.add('reduce-motion')
})
afterEach(() => {
  document.documentElement.classList.remove('reduce-motion')
  usePreferencesStore.setState({ canvasDensity: 'spacious', showCanvasEntityIds: true })
  resetBoard()
})

describe('the Technical view’s extras', () => {
  it('shows each column’s identifier below its name, its row taller by that line — and not in the Business view', async () => {
    await mount({ draft: false, more: SMALL })
    await openDown(TABLE)
    await waitFor(() => expect(rows()).toHaveLength(3))
    expect(own().every((id) => id?.startsWith(`${TABLE}/col:`))).toBe(true)
    const plain = boardTokens(density())
    const tall = boardTokens(density(), { idLine: true })
    expect(tall.rowH).toBeGreaterThan(plain.rowH)
    await waitFor(() => expect(ids()).toEqual(own()))
    expect(heights()).toEqual(Array(3).fill(`${tall.rowH}px`))
    expect(rows()[0].querySelector('.gx-row-id')!.getAttribute('title')).toBe(`urn: ${own()[0]}`)

    await persona('business')
    await waitFor(() => expect(ids()).toEqual([null, null, null]))
    expect(heights()).toEqual(Array(3).fill(`${plain.rowH}px`))

    // Technical again, with the identifiers turned off: none, and rows as tall as ever.
    await persona('technical')
    await waitFor(() => expect(ids()).toEqual(own()))
    await act(async () => { usePreferencesStore.setState({ showCanvasEntityIds: false }) })
    await waitFor(() => expect(ids()).toEqual([null, null, null]))
    expect(heights()).toEqual(Array(3).fill(`${plain.rowH}px`))
  }, 40000)

  it('sets it beside the name at minimal density, where a row keeps to one line', async () => {
    usePreferencesStore.setState({ canvasDensity: 'minimal' })
    await mount({ draft: false, more: SMALL })
    await openDown(TABLE)
    await waitFor(() => expect(ids()).toEqual(own()))
    expect(heights()).toEqual(Array(3).fill(`${boardTokens('minimal').rowH}px`))
  }, 40000)

  it('offers More in a card’s hover tools, which opens its menu — in the Technical view only', async () => {
    await mount({ draft: false, more: SMALL })
    await pointAt('d:0')
    const more = await waitFor(() => {
      const button = moreOf('d:0')
      expect(button).not.toBeNull()
      return button!
    })
    await act(async () => { fireEvent.click(more) })
    expect(await screen.findByText('Open the next level inside')).toBeTruthy()
    expect(screen.getByText('Open every level inside')).toBeTruthy()
    await act(async () => { fireEvent.keyDown(document, { key: 'Escape' }) })

    // A table's card offers it too.
    await openDown(TABLE)
    await pointAt(TABLE)
    await waitFor(() => expect(moreOf(TABLE)).not.toBeNull())

    await persona('business')
    await pointAt('d:1')
    // Its other tools are drawn; More is not.
    await waitFor(() => expect(within(nodeEl('d:1')!).queryByRole('button', { name: /^Details of / })).not.toBeNull())
    expect(moreOf('d:1')).toBeNull()
  }, 40000)
})
