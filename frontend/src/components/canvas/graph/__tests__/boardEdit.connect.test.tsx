/**
 * Editing on the board, R3.4 — drawing links, linking a selection, and changing properties in bulk.
 * A drag from a card's link handle onto another card links them at once when one relationship
 * fits (with Undo), and asks which when several do; C turns the Connect tool on, or arms it from
 * the one entity selected; a selection carried onto a card, and the selection bar's Link…, link
 * several at once; the tool row's Properties opens the Property Manager, and the search panel
 * offers its bulk edits. None of it on Published or in a trace — and a trace begun mid-connection
 * ends it.
 */
import 'fake-indexeddb/auto'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { childrenOf, nameOf } from '@/harness/graphFixtures'
import { useCanvasStore } from '@/store/canvas'
import { useSchemaStore } from '@/store/schema'
import { useNotificationStore } from '@/components/ui/notifications'
import { chevronOf, mount, nodeEl, openDomain, press, resetBoard, settled, shape, staged } from './boardEditKit'

/** The search results panel, as the board renders it: its props, to read which edits it offers. */
const searchPanel = vi.hoisted(() => ({ props: null as Record<string, unknown> | null }))
vi.mock('@/components/canvas/search/SearchMapPanel', () => ({
  SearchMapPanel: (props: Record<string, unknown>) => { searchPanel.props = props; return null },
}))

/** What lies under the pointer, topmost first: jsdom lays nothing out, so each test says. */
let under: Element[] = []
const doc = document as unknown as { elementFromPoint?: (x: number, y: number) => Element | null }

beforeEach(() => {
  vi.useRealTimers()
  localStorage.clear()
  useNotificationStore.setState({ notifications: [] } as never)
  searchPanel.props = null
  under = []
  doc.elementFromPoint = () => under[0] ?? null
})
afterEach(() => {
  delete doc.elementFromPoint
  resetBoard()
})

/** Relationships the ontology declares between systems, beside its containment. */
function declare(...ids: string[]) {
  const schema = useSchemaStore.getState().schema!
  useSchemaStore.setState({
    schema: {
      ...schema,
      relationshipTypes: [
        ...schema.relationshipTypes,
        ...ids.map((id) => ({
          id, name: id.charAt(0) + id.slice(1).toLowerCase(), sourceTypes: ['system'], targetTypes: ['system'],
          visual: { strokeColor: '#64748b', strokeWidth: 1, strokeStyle: 'solid', animated: false, curveType: 'bezier' },
        })),
      ],
    } as never,
  })
}

const board = () => document.querySelector<HTMLElement>('.gx-board')!
/** An entity's own element, as a link drawn onto it finds it. */
const cardOf = (id: string) => document.getElementById(`layer-node-${id}`)!
const handleOf = (id: string) => nodeEl(id)?.querySelector<HTMLElement>('[data-connect-handle]') ?? null
const pill = () => document.querySelector<HTMLElement>('[data-connect-ui]')
const notices = () => useNotificationStore.getState().notifications
const linkButton = () => screen.queryByRole('button', { name: /^Link…$/ })

/** The board holds still. Waited for outside `act`, which holds back every render until it ends: a
 *  board still settling could never get there inside it. */
const still = () => waitFor(async () => {
  expect(await (window as unknown as { __gxSettled: () => Promise<boolean> }).__gxSettled()).toBe(true)
}, { timeout: 25_000 })
/** Point at a card, the board holding still: its hover tools show. */
async function pointAt(id: string) {
  await still()
  await act(async () => { fireEvent.pointerOver(nodeEl(id)!.querySelector('[data-entity-id]')!) })
}
/** Press a card's link handle. */
async function pressHandle(id: string) {
  await pointAt(id)
  const handle = await waitFor(() => { const h = handleOf(id); expect(h).not.toBeNull(); return h! })
  await act(async () => { fireEvent.pointerDown(handle, { button: 0, pointerId: 1, clientX: 100, clientY: 100 }) })
}
/** A tick: the connection binds its click and key listeners once the press that armed it is over. */
const tick = () => act(async () => { await new Promise((done) => setTimeout(done, 0)) })
async function dragTo(id: string) {
  under = [cardOf(id)]
  await act(async () => { fireEvent.pointerMove(window, { pointerId: 1, clientX: 300, clientY: 300 }) })
}
const drop = () => act(async () => { fireEvent.pointerUp(window, { pointerId: 1, clientX: 300, clientY: 300 }) })
async function select(...ids: string[]) {
  await act(async () => { useCanvasStore.getState().setSelection(ids) })
}

describe('drawing a link from a card', () => {
  it('links two cards at once when one relationship fits — says which, and Undo takes it back', async () => {
    await mount({ draft: true })
    declare('FEEDS')
    await openDomain('d:0')
    await openDomain('d:1')
    const [from, to] = ['d:0/s:0', 'd:1/s:0']

    await pressHandle(from)
    expect(board().getAttribute('data-gx-gesture')).toBe('connect')
    await dragTo(to)
    // The card under the pointer wears what a drop there would do.
    expect(document.querySelector('style[data-bulk-link-marks]')?.textContent).toContain(CSS.escape(`layer-node-${to}`))
    await drop()

    expect(staged().map((c) => c.type)).toEqual(['create_edge'])
    const linked = notices().find((n) => n.message.startsWith('Linked'))
    expect(linked?.message).toBe(`Linked ${nameOf(from)} → ${nameOf(to)} · Feeds`)
    expect(board().hasAttribute('data-gx-gesture')).toBe(false)
    await act(async () => { linked!.action!.onClick() })
    expect(staged()).toHaveLength(0)
  }, 30000)

  it('asks which relationship when several fit, and stages the one chosen', async () => {
    await mount({ draft: true })
    declare('FEEDS', 'USES')
    await openDomain('d:0')
    await openDomain('d:1')

    // A click on the handle arms it: the next click on a card is the target.
    await pressHandle('d:0/s:0')
    await act(async () => { fireEvent.pointerUp(window, { pointerId: 1, clientX: 100, clientY: 100 }) })
    await tick()
    expect(pill()?.textContent).toContain(nameOf('d:0/s:0'))
    await act(async () => { fireEvent.click(cardOf('d:1/s:0')) })

    const uses = await screen.findByRole('button', { name: /Uses/ })
    expect(staged()).toHaveLength(0)
    await act(async () => { fireEvent.click(uses) })
    expect(staged().map((c) => c.type)).toEqual(['create_edge'])
    expect(JSON.stringify(staged()[0])).toContain('USES')
    expect(pill()).toBeNull()
  }, 30000)

  it('from the keyboard: Enter on a card’s link handle opens Link to… from it — a pointer’s click arms it as before', async () => {
    await mount({ draft: true })
    await openDomain('d:0')
    const id = 'd:0/s:0'
    await pointAt(id)
    const handle = await waitFor(() => { const h = handleOf(id); expect(h).not.toBeNull(); return h! })
    expect(handle.tagName).toBe('BUTTON')
    await act(async () => { fireEvent.click(handle, { detail: 1 }) })
    expect(screen.queryByPlaceholderText('Search entities…')).toBeNull()
    await act(async () => { fireEvent.click(handle, { detail: 0 }) })
    expect(await screen.findByRole('heading', { name: /^Link / })).toBeInTheDocument()
    expect(screen.getByPlaceholderText('Search entities…')).toBeInTheDocument()
    expect(staged()).toHaveLength(0)
  }, 30000)

  it('C turns the Connect tool on and off — and with one entity selected, arms from it', async () => {
    await mount({ draft: true })
    declare('FEEDS')
    await openDomain('d:0')

    await press('c')
    await tick()
    expect(pill()).not.toBeNull()
    expect(board().getAttribute('data-gx-gesture')).toBe('connect')
    await press('Escape')
    expect(pill()).toBeNull()
    expect(board().hasAttribute('data-gx-gesture')).toBe(false)

    await select('d:0/s:1')
    await press('c')
    await tick()
    expect(pill()?.textContent).toContain(nameOf('d:0/s:1'))
    await press('Escape')
    expect(pill()).toBeNull()
    expect(staged()).toHaveLength(0)
  }, 30000)

  it('gives every drawn entity and column one id a link can find, with every level open', async () => {
    await mount({ draft: true })
    let at = 'd:0'
    // Down to a table, whose columns are rows in its card.
    for (let depth = 0; depth < 5; depth++) {
      await act(async () => { fireEvent.click(chevronOf(at)) })
      const first = childrenOf(at, shape)[0]
      await waitFor(() => expect(nodeEl(first)).not.toBeNull())
      await settled()
      at = first
    }
    await act(async () => { fireEvent.click(chevronOf(at)) })
    await waitFor(() => expect(document.querySelector('[data-row-id]')).not.toBeNull())
    await settled()

    const ids = [...document.querySelectorAll('[id^="layer-node-"]')].map((el) => el.id)
    expect(new Set(ids).size).toBe(ids.length)
    for (const row of document.querySelectorAll<HTMLElement>('[data-row-id]')) {
      expect(row.id).toBe(`layer-node-${row.dataset.rowId}`)
    }
    for (const node of document.querySelectorAll<HTMLElement>('.react-flow__node [data-entity-id]')) {
      expect(document.getElementById(`layer-node-${node.dataset.entityId}`)).not.toBeNull()
    }
  }, 30000)
})

describe('linking several at once', () => {
  it('a selection carried onto a card opens the bulk card; the selection bar links from its panel', async () => {
    await mount({ draft: true })
    declare('FEEDS')
    await openDomain('d:0')
    await openDomain('d:1')
    await select('d:0/s:0', 'd:0/s:1')

    await pressHandle('d:0/s:0')
    await dragTo('d:1/s:0')
    await drop()
    expect(await screen.findByRole('dialog', { name: 'Link 2 to 1' })).toBeInTheDocument()
    await act(async () => { fireEvent.click(screen.getByRole('dialog', { name: 'Link 2 to 1' }).querySelector('[aria-label="Close"]')!) })

    // The bar's Link… opens the panel, which takes the bar's place while open.
    await act(async () => { fireEvent.click(linkButton()!) })
    const panel = await screen.findByRole('dialog', { name: 'Link 2 selected entities' })
    expect(linkButton()).toBeNull()
    await act(async () => { fireEvent.keyDown(panel, { key: 'Escape' }) })
    await waitFor(() => expect(linkButton()).not.toBeNull())
    expect(staged()).toHaveLength(0)
  }, 30000)
})

describe('properties in bulk', () => {
  it('the tool row opens the Property Manager; the search panel offers its edits, which open the change', async () => {
    await mount({ draft: true })
    await act(async () => { fireEvent.click(document.querySelector('[data-toolbar-item="properties"]')!) })
    expect(await screen.findByText('Property Manager')).toBeInTheDocument()

    await waitFor(() => expect(searchPanel.props).not.toBeNull())
    expect(typeof searchPanel.props!.onEditMatches).toBe('function')
    expect(typeof searchPanel.props!.onEditPicked).toBe('function')
    expect(typeof searchPanel.props!.onEditPickedEdges).toBe('function')
    await act(async () => { (searchPanel.props!.onEditPicked as (urns: string[]) => void)(['d:0', 'd:1']) })
    expect(await screen.findByRole('dialog', { name: /change|propert/i })).toBeInTheDocument()
  }, 30000)
})

describe('only where the board takes edits', () => {
  it('on Published: no handle, C does nothing, no Link…, no bulk edits from the search', async () => {
    await mount({ draft: false })
    declare('FEEDS')
    await openDomain('d:0')

    await pointAt('d:0/s:0')
    expect(nodeEl('d:0/s:0')!.querySelector('[aria-label^="Details of"]')).not.toBeNull()
    expect(handleOf('d:0/s:0')).toBeNull()
    await press('c')
    await tick()
    expect(pill()).toBeNull()
    await select('d:0/s:0', 'd:0/s:1')
    expect(screen.getByRole('button', { name: /Compare/ })).toBeInTheDocument()
    expect(linkButton()).toBeNull()
    expect(searchPanel.props!.onEditMatches).toBeUndefined()
    expect(searchPanel.props!.onEditPicked).toBeUndefined()
  }, 30000)

  it('in a trace: no handle and no C; a trace begun mid-connection ends it', async () => {
    await mount({ draft: true })
    declare('FEEDS')
    await openDomain('d:0')

    // Armed from one entity, then T: the trace takes the board, and the connection is put down.
    await select('d:0/s:1')
    await press('c')
    await tick()
    expect(pill()).not.toBeNull()
    await press('t')
    await waitFor(() => expect(pill()).toBeNull())
    expect(board().hasAttribute('data-gx-gesture')).toBe(false)

    const focus = await waitFor(() => {
      const el = document.querySelector<HTMLElement>('[data-trace-role="focus"]')
      expect(el).not.toBeNull()
      return el!
    }, { timeout: 8000 })
    // (Not `still()`: the browse lineage it waits for is paused while a trace holds the board.)
    await settled()
    await act(async () => { fireEvent.pointerOver(focus) })
    // Pointed at — its trace tools show — and no handle among them.
    await waitFor(() => expect(focus.querySelector('[aria-label^="Details of"]')).not.toBeNull())
    expect(focus.closest('.react-flow__node')!.querySelector('[data-connect-handle]')).toBeNull()
    await press('c')
    await tick()
    expect(pill()).toBeNull()
    expect(searchPanel.props?.onEditPicked).toBeUndefined()
    expect(staged()).toHaveLength(0)
  }, 30000)
})
