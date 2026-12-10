/**
 * Editing on the board, R3.3 — the grip: an entity dragged by it moves inside another, a change to
 * the data staged in the draft. The chip under the pointer says what a drop there would do, or why
 * not; a refused target, Esc and a trace begun mid-drag stage nothing; the click a drop makes
 * leaves the selection as it was; and the grip is offered only where the board takes edits.
 */
import 'fake-indexeddb/auto'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { nameOf } from '@/harness/graphFixtures'
import { useCanvasStore } from '@/store/canvas'
import { normalizeEdgeType } from '@/store/schema'
import { useNotificationStore } from '@/components/ui/notifications'
import { mount, nodeEl, openDomain, press, resetBoard, settled, staged } from './boardEditKit'

/** What lies under the pointer, topmost first: jsdom lays nothing out, so each test says. */
let under: Element[] = []
const doc = document as unknown as { elementsFromPoint?: (x: number, y: number) => Element[] }

beforeEach(() => {
  vi.useRealTimers()
  localStorage.clear()
  useNotificationStore.setState({ notifications: [] } as never)
  under = []
  doc.elementsFromPoint = () => under
})
afterEach(() => {
  delete doc.elementsFromPoint
  resetBoard()
})

const pane = () => document.querySelector('.react-flow__pane')!
/** The pointer over a board node (its view, its wrapper, then the board under it). */
const over = (id: string) => {
  const node = nodeEl(id)!
  under = [node.querySelector('[data-entity-id]') ?? node, node, pane()]
}
const overPane = () => { under = [pane()] }
/** Whether `child` sits in `parent` in what the canvas holds: as loaded, or as the draft moved it. */
const parentOn = (parent: string, child: string) => useCanvasStore.getState().edges.some((e) =>
  e.source === parent && e.target === child && (e.type === 'containment' || normalizeEdgeType(e).toUpperCase() === 'CONTAINS'))
const gripOf = (id: string) => nodeEl(id)?.querySelector<HTMLElement>('[aria-label$="to another parent"]') ?? null
const chip = () => document.querySelector<HTMLElement>('[data-drop-hint]')
const board = () => document.querySelector<HTMLElement>('.gx-board')!
/** A card's hover tools are drawn (its Details tool stands for them). */
const toolsOn = (id: string) => !!nodeEl(id)?.querySelector('[aria-label^="Details of"]')

/** The board holds still — pages landed, lineage asked, nothing gliding (cards gliding under a
 *  still pointer light nothing until they stop). Waited for outside `act`, which holds back every
 *  render until it ends: a board still settling could never get there inside it. */
const still = () => waitFor(async () => {
  expect(await (window as unknown as { __gxSettled: () => Promise<boolean> }).__gxSettled()).toBe(true)
}, { timeout: 25_000 })
/** Point at a card, the board holding still: its hover tools show. */
async function pointAt(id: string) {
  await still()
  await act(async () => { fireEvent.pointerOver(nodeEl(id)!.querySelector('[data-entity-id]')!) })
}
/** Take an entity by its grip. */
async function take(id: string) {
  await pointAt(id)
  const grip = await waitFor(() => { const g = gripOf(id); expect(g).not.toBeNull(); return g! })
  await act(async () => { fireEvent.pointerDown(grip, { button: 0, pointerId: 1, clientX: 100, clientY: 100 }) })
}
/** Move the pointer there, and let a frame pass (what lies under it is read once a frame). */
async function moveTo(x: number, y: number) {
  await act(async () => { fireEvent.pointerMove(window, { pointerId: 1, buttons: 1, clientX: x, clientY: y }) })
  await act(async () => { await new Promise((done) => requestAnimationFrame(() => done(null))) })
}
const release = () => act(async () => { fireEvent.pointerUp(window, { pointerId: 1, clientX: 300, clientY: 300 }) })

describe('the grip: move an entity inside another', () => {
  it('says what a drop would do, and the drop moves the card into its new, open parent', async () => {
    await mount({ draft: true })
    await openDomain('d:0')
    await openDomain('d:1')
    const urn = 'd:0/s:1'

    await take(urn)
    over('d:1')
    await moveTo(300, 300)
    expect(chip()?.getAttribute('data-drop-hint')).toBe('data')
    expect(chip()?.textContent).toContain(`Move inside ${nameOf('d:1')}`)
    expect(chip()?.textContent).toContain('changes the data')
    expect(nodeEl('d:1')!.getAttribute('data-gx-drop')).toBe('data')
    expect(board().getAttribute('data-gx-gesture')).toBe('grip')
    // While it is held, what the pointer passes over lights nothing.
    await pointAt('d:2')
    expect(toolsOn('d:2')).toBe(false)

    await release()
    expect(staged().map((c) => c.type)).toEqual(['move_entity'])
    expect(parentOn('d:1', urn)).toBe(true)
    await waitFor(() => expect(nodeEl(urn)).not.toBeNull())
    // Put down: no chip, no ring, no gesture.
    expect(chip()).toBeNull()
    expect(document.querySelector('[data-gx-drop]')).toBeNull()
    expect(board().hasAttribute('data-gx-gesture')).toBe(false)
  }, 30000)

  it('says why where it cannot go, and a drop there stages nothing', async () => {
    await mount({ draft: true })
    await openDomain('d:0')
    await openDomain('d:1')

    await take('d:0/s:1')
    // A system holds no systems; a system can't stand at the top.
    over('d:1/s:0')
    await moveTo(300, 300)
    expect(chip()?.getAttribute('data-drop-hint')).toBe('blocked')
    expect(chip()?.textContent).toMatch(/can.t hold/)
    overPane()
    await moveTo(320, 320)
    expect(chip()?.getAttribute('data-drop-hint')).toBe('blocked')
    expect(chip()?.textContent).toMatch(/needs a parent/)
    expect(board().getAttribute('data-gx-drop')).toBe('blocked')

    await release()
    expect(staged()).toHaveLength(0)
    expect(parentOn('d:0', 'd:0/s:1')).toBe(true)
  }, 30000)

  it('Esc puts it down, and does nothing else: the selection stays', async () => {
    await mount({ draft: true })
    await openDomain('d:0')
    await openDomain('d:1')
    await act(async () => { useCanvasStore.getState().selectNode('d:2') })

    await take('d:0/s:1')
    over('d:1')
    await moveTo(300, 300)
    expect(chip()).not.toBeNull()
    await press('Escape')
    expect(chip()).toBeNull()
    expect(board().hasAttribute('data-gx-gesture')).toBe(false)
    expect(useCanvasStore.getState().selectedNodeIds).toEqual(['d:2'])

    await release()
    expect(staged()).toHaveLength(0)
  }, 30000)

  it('the click a drop makes selects nothing and clears nothing', async () => {
    await mount({ draft: true })
    await openDomain('d:0')
    await openDomain('d:1')
    await act(async () => { useCanvasStore.getState().selectNode('d:2') })

    await take('d:0/s:1')
    over('d:1')
    await moveTo(300, 300)
    // The release, and the click the browser makes of it — on the empty board, which clears the
    // selection when clicked.
    await act(async () => {
      fireEvent.pointerUp(window, { pointerId: 1, clientX: 300, clientY: 300 })
      fireEvent.click(pane())
    })
    expect(staged().map((c) => c.type)).toEqual(['move_entity'])
    expect(useCanvasStore.getState().selectedNodeIds).toContain('d:2')
  }, 30000)

  it('a trace begun mid-drag puts it down: nothing is staged', async () => {
    await mount({ draft: true })
    await openDomain('d:0')
    await openDomain('d:1')
    await act(async () => { useCanvasStore.getState().selectNode('d:2') })

    await take('d:0/s:1')
    over('d:1')
    await moveTo(300, 300)
    expect(chip()?.getAttribute('data-drop-hint')).toBe('data')
    await press('t')
    await waitFor(() => expect(chip()).toBeNull())
    await release()
    expect(staged()).toHaveLength(0)
  }, 30000)

  it('from the keyboard: Enter on its grip asks where to move it — a pointer’s click on it asks nothing', async () => {
    await mount({ draft: true })
    await openDomain('d:0')
    const id = 'd:0/s:1'
    await pointAt(id)
    const grip = await waitFor(() => { const g = gripOf(id); expect(g).not.toBeNull(); return g! })
    // A pointer's click on it ends a press (a drag that went nowhere): nothing to ask.
    await act(async () => { fireEvent.click(grip, { detail: 1 }) })
    expect(screen.queryByRole('dialog', { name: /to another parent/ })).toBeNull()
    // Enter or Space on it: a click no pointer made.
    await act(async () => { fireEvent.click(grip, { detail: 0 }) })
    expect(await screen.findByRole('dialog', { name: `Move ${nameOf(id)} to another parent` })).toBeInTheDocument()
    expect(staged()).toHaveLength(0)
  }, 30000)

  it('is not offered on Published', async () => {
    await mount({ draft: false })
    await settled()
    await pointAt('d:0')
    expect(toolsOn('d:0')).toBe(true)
    expect(gripOf('d:0')).toBeNull()
  }, 30000)

  it('in a draft: a grip of its own (the card still drags to arrange the view), and none on a deleted entity', async () => {
    await mount({ draft: true })
    await settled()
    await pointAt('d:0')
    const grip = await waitFor(() => { const g = gripOf('d:0'); expect(g).not.toBeNull(); return g! })
    // The grip is its own gesture; the card itself still drags to arrange the view.
    expect(grip.classList.contains('nodrag')).toBe(true)
    expect(grip.classList.contains('nopan')).toBe(true)
    expect(nodeEl('d:0')!.classList.contains('draggable')).toBe(true)

    await act(async () => { useCanvasStore.getState().selectNode('d:1') })
    await press('Delete')
    await waitFor(() => expect(staged().map((c) => c.type)).toEqual(['delete_entity']))
    await pointAt('d:1')
    expect(toolsOn('d:1')).toBe(true)
    expect(gripOf('d:1')).toBeNull()
  }, 30000)
})
