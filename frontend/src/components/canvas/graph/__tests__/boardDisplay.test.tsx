/**
 * The board's Display menu, and the preferences the board now honours (R4.2). On the board alone
 * the menu also offers density, entity icons, line weight, line motion, lineage colours, arrows and
 * frosted cards — the Business view what it shows — with a Reset that puts back what it shows. The
 * cards follow the type badge and icon switches; frosted cards are translucent, never blurred; the
 * toolbar's Lineage switch hides and shows the board's lineage. The other canvases' menu is as it
 * was.
 */
import 'fake-indexeddb/auto'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { LineageEdge } from '@/store/canvas'
import { DEFAULT_LINEAGE_DIRECTION_COLORS } from '@/lib/lineageDirectionColors'
import { usePersonaStore } from '@/store/persona'
import { usePreferencesStore } from '@/store/preferences'
import { CanvasDisplayMenu } from '../../context-view/header/DisplayMenu'
import { chevronOf, mount, nodeEl, resetBoard, settled } from './boardEditKit'

/** What the board's Display menu shows, and so what its Reset puts back. */
const KEYS = [
  'canvasDensity', 'showCanvasEntityIcons', 'showCanvasEntityIds', 'showCanvasTypeBadge', 'showMinimap', 'showGrid',
  'boardLineMode', 'lineWeight', 'lineageMotion', 'lineageDirectionColors', 'frostedCards', 'showEdgeDirection',
  'showMemoryUsage',
] as const
type Shown = Pick<ReturnType<typeof usePreferencesStore.getState>, (typeof KEYS)[number]>
const shown = (): Shown => {
  const s = usePreferencesStore.getState()
  return Object.fromEntries(KEYS.map((k) => [k, s[k]])) as Shown
}
const DEFAULTS: Shown = {
  canvasDensity: 'spacious', showCanvasEntityIcons: true, showCanvasEntityIds: true, showCanvasTypeBadge: true,
  showMinimap: true, showGrid: true, boardLineMode: 'auto', lineWeight: 'regular', lineageMotion: 'focus',
  lineageDirectionColors: DEFAULT_LINEAGE_DIRECTION_COLORS, frostedCards: false, showEdgeDirection: true,
  showMemoryUsage: false,
}

/** A flow between two of the top level, loaded as itself. */
const FLOW = { id: 'e:d0>d1', source: 'd:0', target: 'd:1', data: { edgeType: 'FLOWS_TO' } } as LineageEdge
/** A small estate, so a table's card is six levels down, with a section on the way: two systems of
 *  two applications (a level with one child merges into the tab above it), two tables of three
 *  columns. */
const SMALL = { systems: 2, applications: 2, containers: 1, nested: 1, tables: 2, columns: 3, hugeEvery: 1_000_000 }
const TABLE = 'd:0/s:0/a:0/c:0/n:0/t:0'

/** An entity's own element on the board: its card, its island or its section. */
const viewOf = (id: string) => nodeEl(id)?.querySelector<HTMLElement>(`[data-entity-id="${CSS.escape(id)}"]`) ?? null
const metaOf = (id: string) => viewOf(id)?.querySelector<HTMLElement>('.gx-meta') ?? null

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

/** The Graph board's menu (`board`), or the other canvases' (without it), opened. */
function openMenu(board = true) {
  render(
    <CanvasDisplayMenu
      zoom={{ onZoomIn: vi.fn(), onZoomOut: vi.fn(), onFit: vi.fn() }}
      mapAndGrid
      lines={{ mode: 'auto', onMode: vi.fn() }}
      board={board}
    />,
  )
  fireEvent.click(screen.getByRole('button', { name: 'Display' }))
  return screen.getByRole('dialog', { name: 'Display' })
}
const persona = (mode: 'business' | 'technical') => usePersonaStore.setState({ mode })

let before: Shown
const mode = usePersonaStore.getState().mode
beforeEach(() => { vi.useRealTimers(); localStorage.clear(); before = shown(); usePreferencesStore.setState(DEFAULTS) })
afterEach(() => {
  usePreferencesStore.setState(before)
  usePersonaStore.setState({ mode })
  resetBoard()
})

describe('the board’s Display menu', () => {
  it('offers the board’s own settings — in the Technical view, all of them', () => {
    persona('technical')
    const menu = openMenu()
    expect(within(menu).getByRole('radiogroup', { name: 'Canvas density' })).toBeInTheDocument()
    expect(within(menu).getByRole('switch', { name: /show entity icons/i })).toBeInTheDocument()
    expect(within(menu).getByRole('switch', { name: /show entity ids/i })).toBeInTheDocument()
    expect(within(menu).getByRole('switch', { name: /show entity type badge/i })).toBeInTheDocument()
    expect(within(menu).getByRole('radiogroup', { name: 'Line weight' })).toBeInTheDocument()
    expect(within(menu).getByRole('radiogroup', { name: 'Line motion' })).toBeInTheDocument()
    expect(within(menu).getByRole('radiogroup', { name: 'Lineage colours' })).toBeInTheDocument()
    expect(within(menu).getByRole('switch', { name: /frosted cards/i })).toBeInTheDocument()
    expect(within(menu).getByRole('switch', { name: /arrow markers/i })).toBeInTheDocument()
    expect(within(menu).getByRole('switch', { name: /show memory usage/i })).toBeInTheDocument()
    expect(within(menu).getByRole('switch', { name: /count changes inside cards/i })).toBeInTheDocument()
    // What the board has none of is not offered.
    expect(within(menu).queryByText('Off-screen partners')).toBeNull()
    expect(within(menu).queryByText(/tree lines/i)).toBeNull()
  })

  it('the Business view: density, icons, line weight and lineage colours — not motion, frosted cards, arrows, IDs or memory', () => {
    persona('business')
    const menu = openMenu()
    expect(within(menu).getByRole('radiogroup', { name: 'Canvas density' })).toBeInTheDocument()
    expect(within(menu).getByRole('switch', { name: /show entity icons/i })).toBeInTheDocument()
    expect(within(menu).getByRole('radiogroup', { name: 'Line weight' })).toBeInTheDocument()
    expect(within(menu).getByRole('radiogroup', { name: 'Lineage colours' })).toBeInTheDocument()
    expect(within(menu).getByRole('switch', { name: /count changes inside cards/i })).toBeInTheDocument()
    expect(within(menu).queryByRole('radiogroup', { name: 'Line motion' })).toBeNull()
    expect(within(menu).queryByRole('switch', { name: /frosted cards/i })).toBeNull()
    expect(within(menu).queryByRole('switch', { name: /arrow markers/i })).toBeNull()
    expect(within(menu).queryByRole('switch', { name: /show entity ids/i })).toBeNull()
    expect(within(menu).queryByRole('switch', { name: /show memory usage/i })).toBeNull()
    // …unless it is on: then this view offers the way to turn it off, as the Context View does.
    act(() => { usePreferencesStore.setState({ showMemoryUsage: true }) })
    expect(within(menu).getByRole('switch', { name: /show memory usage/i })).toBeInTheDocument()
  })

  it('the other canvases’ menu is as it was', () => {
    persona('technical')
    const menu = openMenu(false)
    expect(within(menu).getByRole('switch', { name: /show minimap/i })).toBeInTheDocument()
    expect(within(menu).queryByRole('radiogroup', { name: 'Canvas density' })).toBeNull()
    expect(within(menu).queryByRole('switch', { name: /show entity icons/i })).toBeNull()
    expect(within(menu).queryByRole('radiogroup', { name: 'Line weight' })).toBeNull()
    expect(within(menu).queryByRole('switch', { name: /arrow markers/i })).toBeNull()
    expect(within(menu).queryByRole('switch', { name: /show memory usage/i })).toBeNull()
    expect(within(menu).queryByRole('switch', { name: /count changes inside/i })).toBeNull()
    expect(within(menu).queryByRole('button', { name: /reset/i })).toBeNull()
  })

  it('each switch changes its preference: icons, density, arrows', () => {
    persona('technical')
    const menu = openMenu()
    fireEvent.click(within(menu).getByRole('switch', { name: /show entity icons/i }))
    expect(usePreferencesStore.getState().showCanvasEntityIcons).toBe(false)
    fireEvent.click(within(within(menu).getByRole('radiogroup', { name: 'Canvas density' })).getByRole('radio', { name: /compact/i }))
    expect(usePreferencesStore.getState().canvasDensity).toBe('compact')
    fireEvent.click(within(menu).getByRole('switch', { name: /arrow markers/i }))
    expect(usePreferencesStore.getState().showEdgeDirection).toBe(false)
  })

  it('counting changes inside is a person’s switch, as on the Context View: Reset leaves it alone', () => {
    persona('technical')
    const was = usePreferencesStore.getState().showChangesInside
    act(() => { usePreferencesStore.setState({ showChangesInside: true }) })
    const menu = openMenu()
    fireEvent.click(within(menu).getByRole('switch', { name: /count changes inside cards/i }))
    expect(usePreferencesStore.getState().showChangesInside).toBe(false)
    // Off, it gives no reason to offer Reset, and Reset doesn't put it back.
    expect(within(menu).queryByRole('button', { name: /reset/i })).toBeNull()
    act(() => { usePreferencesStore.getState().resetBoardDisplaySettings() })
    expect(usePreferencesStore.getState().showChangesInside).toBe(false)
    act(() => { usePreferencesStore.setState({ showChangesInside: was }) })
  })

  it('Reset puts back what the menu shows, and is offered only when something differs', async () => {
    persona('business')
    const menu = openMenu()
    expect(within(menu).queryByRole('button', { name: /reset/i })).toBeNull()
    // IDs are the Technical view's: hidden there, they are no reason for this view to offer Reset.
    act(() => { usePreferencesStore.setState({ showCanvasEntityIds: false, frostedCards: true }) })
    expect(within(menu).queryByRole('button', { name: /reset/i })).toBeNull()
    act(() => { persona('technical') })
    await waitFor(() => expect(within(menu).getByRole('button', { name: /reset/i })).toBeInTheDocument())
    act(() => {
      usePreferencesStore.setState({
        canvasDensity: 'compact', showCanvasEntityIcons: false, showCanvasTypeBadge: false, showMinimap: false,
        showGrid: false, boardLineMode: 'raw', lineWeight: 'thick', lineageMotion: 'off',
        lineageDirectionColors: { in: '#ff0000', out: '#00ff00' }, showEdgeDirection: false, showMemoryUsage: true,
      })
    })
    fireEvent.click(within(menu).getByRole('button', { name: /reset/i }))
    expect(shown()).toEqual(DEFAULTS)
    await waitFor(() => expect(within(menu).queryByRole('button', { name: /reset/i })).toBeNull())
  })
})

describe('the board follows the Display menu', () => {
  it('without the type badge, a card’s type line keeps its dot but not the word, and an island says how much it holds without it', async () => {
    await mount({ draft: false })
    expect(metaOf('d:0')!.textContent).toContain('Domain')
    await act(async () => { usePreferencesStore.setState({ showCanvasTypeBadge: false }) })
    await waitFor(() => expect(metaOf('d:0')!.textContent).not.toContain('Domain'))
    expect(metaOf('d:0')!.firstElementChild!.className).toContain('rounded-full')
    // Opened, d:0 is an island: how much it holds, named by what it holds.
    await act(async () => { fireEvent.click(chevronOf('d:0')) })
    await settled()
    await waitFor(() => expect(viewOf('d:0')!.classList.contains('gx-island')).toBe(true))
    expect(metaOf('d:0')!.textContent).toBe('8 systems')
    await act(async () => { usePreferencesStore.setState({ showCanvasTypeBadge: true }) })
    await waitFor(() => expect(metaOf('d:0')!.textContent).toBe('Domain · 8 systems'))
  }, 20000)

  it('without entity icons, no glyph on cards, islands, sections or a table’s column rows', async () => {
    await mount({ draft: false, more: SMALL })
    await openDown(TABLE)
    await waitFor(() => expect(document.querySelectorAll('.gx-row-glyph').length).toBeGreaterThan(0), { timeout: 8000 })
    const glyphs = () => document.querySelectorAll('[data-entity-id] .gx-icon').length
    expect(document.querySelector('.gx-section')).not.toBeNull()
    expect(glyphs()).toBeGreaterThan(0)
    await act(async () => { usePreferencesStore.setState({ showCanvasEntityIcons: false }) })
    await waitFor(() => expect(glyphs()).toBe(0))
    expect(document.querySelectorAll('.gx-row-glyph')).toHaveLength(0)
    // The names stay.
    expect(viewOf(TABLE)!.querySelector('.gx-name')!.textContent).toBeTruthy()
  }, 30000)

  it('frosted cards: the board’s body carries the reader’s choice, and the board never blurs its cards', async () => {
    await mount({ draft: false })
    const body = document.querySelector<HTMLElement>('[data-canvas-body]')!
    expect(body.hasAttribute('data-frosted-cards')).toBe(false)
    await act(async () => { usePreferencesStore.setState({ frostedCards: true }) })
    await waitFor(() => expect(body.hasAttribute('data-frosted-cards')).toBe(true))
    expect(body.querySelector('.gx-board')).not.toBeNull()
    // jsdom applies no stylesheet: the rule itself. Every board card is also an `.nx-row-card`,
    // which the Context View's frosted rule would blur.
    const css = readFileSync(resolve(__dirname, '../board.css'), 'utf8')
    const rule = css.match(/\[data-frosted-cards\] \.gx-board \.gx-card \{([^}]*)\}/)
    expect(rule?.[1]).toMatch(/(^|[^-])backdrop-filter: none/)
  }, 20000)

  it('the toolbar’s Lineage switch hides the board’s lineage, and shows it again', async () => {
    await mount({ draft: false, edges: [FLOW] })
    const lineage = () => document.querySelector('[data-line-kind="lineage"]')
    await waitFor(() => expect(lineage()).not.toBeNull(), { timeout: 8000 })
    const toggle = document.querySelector<HTMLButtonElement>('[data-tour="canvas-lineage-toggle"]')!
    await act(async () => { fireEvent.click(toggle) })
    await waitFor(() => expect(lineage()).toBeNull())
    await act(async () => { fireEvent.click(toggle) })
    await waitFor(() => expect(lineage()).not.toBeNull())
  }, 20000)
})
