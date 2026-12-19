/**
 * The board from a keyboard and a screen reader. First, what an automated check (axe) finds on
 * each of its surfaces: nothing. jsdom can't judge colour contrast; the browser fixtures run that
 * rule.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'

import { changeOf, chevronOf, mount, nodeEl, press, resetBoard, settled, stageSystem } from './boardEditKit'
import { expectNoAxe } from '@/test/axe'
import { useCanvasStore } from '@/store/canvas'
import { revealNodeOnCanvas } from '@/store/canvasReveal'
import { nameOf } from '@/harness/graphFixtures'
import { stageNodeEdit } from '@/features/versioning/model/stageNodeEdit'
import { descIdOf, nameIdOf } from '../a11y/ids'
import { describeCard, describeRow } from '../nodes/describeCard'
import { layoutNested } from '../layout/board'
import { boardTokens } from '../layout/tokens'
import { newFlowCache, toFlowNodes } from '../toFlow'
import { chain, node as estateNode, tree } from './fixtures'

beforeEach(() => { vi.useRealTimers(); localStorage.clear() })
afterEach(() => resetBoard())

/** Until the board has settled: nothing on its way, no glide, its lineage in. */
const still = () => waitFor(async () => {
  expect(await (window as unknown as { __gxSettled: () => Promise<boolean> }).__gxSettled()).toBe(true)
}, { timeout: 15_000 })

/** Open each, in turn, once its first child is drawn. */
async function open(...ids: string[]) {
  for (const id of ids) {
    await waitFor(() => expect(nodeEl(id)).not.toBeNull())
    await act(async () => { fireEvent.click(chevronOf(id)) })
    await waitFor(() => expect(document.querySelector(`.react-flow__node[data-id^="${CSS.escape(`${id}/`)}"]`)).not.toBeNull())
    await settled()
  }
}

describe('what axe finds on the board', () => {
  it('in Islands with three levels open, and in a card’s menu', async () => {
    await mount({ draft: true })
    await expectNoAxe(document.body)
    await open('d:0', 'd:0/s:0', 'd:0/s:0/a:0')
    await expectNoAxe(document.body)
    await act(async () => { fireEvent.contextMenu(nodeEl('d:0/s:0/a:0')!) })
    await waitFor(() => expect(document.querySelector('[data-canvas-context-menu]')).not.toBeNull())
    await expectNoAxe(document.body)
  })

  it('in Flow and in Tree', async () => {
    await mount({ draft: false })
    await open('d:0', 'd:0/s:0')
    for (const arrangement of ['Flow', 'Tree']) {
      await act(async () => { fireEvent.click(screen.getByRole('radio', { name: arrangement })) })
      await settled()
      await expectNoAxe(document.body)
    }
  })

  it('in a trace, with its dock', async () => {
    await mount({ draft: false })
    await open('d:0')
    await act(async () => { useCanvasStore.getState().selectNode('d:0/s:0') })
    await press('t')
    await waitFor(() => expect(document.querySelector('[data-trace-role="focus"]')).not.toBeNull(), { timeout: 8000 })
    await settled()
    await expectNoAxe(document.body)
  })
})

describe('names and roles', () => {
  /** The node a card is drawn in, as a screen reader meets it: by its role and its name. */
  const groupNamed = (name: string, description?: RegExp) => screen.getByRole('group', { name, ...(description ? { description } : {}) })

  it('names the board, and each card by its name, described by what it is and how it stands', async () => {
    await mount({ draft: false })
    expect(screen.getByRole('application', { name: 'Graph board' })).toBeInTheDocument()
    await open('d:0')
    const finance = groupNamed(nameOf('d:0'), /^Domain, open, 8 systems$/)
    expect(finance).toBe(nodeEl('d:0'))
    expect(finance).toHaveAttribute('aria-roledescription', 'container')
    const system = groupNamed(nameOf('d:0/s:1'), /^System, closed, 6 applications/)
    expect(system).toBe(nodeEl('d:0/s:1'))
    // Selected, it says so.
    await act(async () => { useCanvasStore.getState().selectNode('d:0/s:1') })
    await waitFor(() => expect(groupNamed(nameOf('d:0/s:1'), /, selected/)).toBe(nodeEl('d:0/s:1')))
  })

  it('names each pill with the count it shows, so speaking what it shows reaches it', async () => {
    await mount({ draft: false })
    expect(screen.getByRole('button', { name: `Open ${nameOf('d:0')}, 8 systems` })).toBe(chevronOf('d:0'))
    await open('d:0', 'd:0/s:0')
    expect(screen.getByRole('button', { name: `Close ${nameOf('d:0')}, 8 systems` })).toBe(chevronOf('d:0'))
    const pills = [...document.querySelectorAll<HTMLElement>('.gx-chevron')].filter((p) => p.querySelector('.gx-pill-count'))
    expect(pills.length).toBeGreaterThan(8)
    for (const pill of pills) expect(pill.getAttribute('aria-label')).toContain(pill.querySelector('.gx-pill-count')!.textContent)
  })

  it('reads a rename as soon as it is staged', async () => {
    await mount({ draft: true })
    await open('d:0')
    const node = useCanvasStore.getState().nodes.find((n) => n.id === 'd:0/s:1')!
    await act(async () => { stageNodeEdit('d:0/s:1', node.data, { ...node.data, label: 'Ledger, renamed' }) })
    await waitFor(() => expect(groupNamed('Ledger, renamed', /edited in this draft, not saved yet/)).toBe(nodeEl('d:0/s:1')))
  })

  it('names a "+N more" tile by its button, and hides what draws nothing', async () => {
    await mount({ draft: false })
    await open('d:0', 'd:0/s:0', 'd:0/s:0/a:0', 'd:0/s:0/a:0/c:0', 'd:0/s:0/a:0/c:0/n:0')
    const tile = document.querySelector<HTMLElement>('[data-tile-id^="more:"]')!.closest('.react-flow__node')!
    expect(tile.getAttribute('aria-labelledby')).toBe(nameIdOf(tile.getAttribute('data-id')!))
    expect(tile).not.toHaveAttribute('aria-roledescription')
    // Named by what it shows, so saying what it shows reaches it.
    expect(screen.getByRole('group', { name: /^\+28 more [a-z]+, Show more$/ })).toBe(tile)
    // A table opens to its columns: a container, named and described as any card.
    const table = document.querySelector('.react-flow__node[data-id^="d:0/s:0/a:0/c:0/n:0/t:"]')!.getAttribute('data-id')!
    await act(async () => { fireEvent.click(chevronOf(table)) })
    await waitFor(() => expect(groupNamed(nameOf(table), /^Table, open, 25 columns/)).toBe(nodeEl(table)))
  })

  it('hides a pass-through and a skeleton, which draw nothing to name, and makes neither a tab stop', () => {
    // c0 holds only c1, an open frame: c0 draws nothing of its own (c1's island names it).
    const est = chain(4)
    const vt = tree(est, { expanded: new Set(['c0', 'c1', 'c2']) })
    const nodes = toFlowNodes(vt, layoutNested({ tree: vt, tokens: boardTokens('comfortable'), direction: 'LR' }), 'nested', 'LR', newFlowCache())
    const through = nodes.find((n) => n.id === 'c0')!
    expect(through.data.kind === 'entity' && through.data.entity.passThrough).toBe(true)
    expect(through.focusable).toBe(false)
    expect(through.domAttributes).toEqual({ 'aria-hidden': true })
    expect(nodes.find((n) => n.id === 'c1')!.domAttributes).toMatchObject({ 'aria-roledescription': 'container', 'aria-labelledby': nameIdOf('c1') })
    // A container opening, its first page on the way: skeletons stand in for it.
    const loading = { nodes: [estateNode('p', 'container', 'p', 3)], edges: [] }
    const vt2 = tree(loading, { expanded: new Set(['p']), loading: new Set(['p']), pagerHasMore: () => true })
    const skeletons = toFlowNodes(vt2, layoutNested({ tree: vt2, tokens: boardTokens('comfortable'), direction: 'LR' }), 'nested', 'LR', newFlowCache()).filter((n) => n.data.kind === 'skeleton')
    expect(skeletons.length).toBeGreaterThan(0)
    for (const s of skeletons) expect([s.focusable, s.domAttributes]).toEqual([false, { 'aria-hidden': true }])
  })

  it('makes ids an id list can hold, from any id, never two alike', () => {
    const ids = ['urn:li:dataset:(urn:li:dataPlatform:hive,db.t,PROD)', 'a b', 'a.b', 'a.2e.b', 'a_b', 'a-b', 'x/y#z', 'ünï', '😀']
    const made = ids.map(nameIdOf)
    for (const id of made) expect(id).toMatch(/^gx-a-n-[A-Za-z0-9_.-]+$/)
    expect(new Set(made).size).toBe(ids.length)
    expect(nameIdOf('a')).not.toBe(descIdOf('a'))
  })
})

describe('describeCard', () => {
  const base = { type: 'System', container: true, open: false, count: 6, noun: 'applications' }
  it('says what it is, how it stands, and what flows through it', () => {
    expect(describeCard(base)).toBe('System, closed, 6 applications')
    expect(describeCard({ ...base, open: true, count: null })).toBe('System, open')
    expect(describeCard({ ...base, count: 0 })).toBe('System, closed, nothing inside')
    expect(describeCard({ ...base, failed: true })).toBe('System, closed, couldn’t load what’s inside')
    expect(describeCard({ type: 'Column', container: false, open: false, count: null, noun: 'items', selected: true, match: true }))
      .toBe('Column, selected, matches the search')
    expect(describeCard({ ...base, matchesInside: 1, trace: 'up', change: 'added:staged' }))
      .toBe('System, closed, 6 applications, 1 match inside, upstream in the trace, new in this draft, not saved yet')
    expect(describeCard({ ...base, changedInside: true, flows: { in: 3, out: 2 } })).toBe('System, closed, 6 applications, changed inside, 3 flows in, 2 out')
    // The server's count of what it holds, saved on the draft: beside a staged edit's "changed inside".
    expect(describeCard({ ...base, savedInside: 1203 })).toBe('System, closed, 6 applications, 1,203 saved changes inside')
    expect(describeCard({ ...base, changedInside: true, savedInside: 1 }))
      .toBe('System, closed, 6 applications, changed inside, 1 saved change inside')
    expect(describeCard({ ...base, flows: { in: 0, out: 1 } })).toBe('System, closed, 6 applications, 1 flow out')
    expect(describeCard({ ...base, flows: { in: 0, out: 0 } })).toBe('System, closed, 6 applications')
  })

  it('reads a column row as it shows: its name, the identifier under it, its type — then how it stands', () => {
    expect(describeRow({ name: 'id', dataType: 'bigint' })).toBe('id, bigint')
    expect(describeRow({ name: 'id', id: 'urn:col:orders.id', dataType: 'bigint', personal: true, trace: 'focus' }))
      .toBe('id, urn:col:orders.id, bigint, personal data, the trace’s focus')
  })
})

/** The board's cards and tiles in the tab order. */
const stops = () => [...document.querySelectorAll<HTMLElement>('.react-flow__node[tabindex="0"]')].map((n) => n.dataset.id)
const focused = () => (document.activeElement as HTMLElement | null)?.closest<HTMLElement>('.react-flow__node')?.dataset.id ?? null
const selection = () => useCanvasStore.getState().selectedNodeIds
/** A key pressed where focus is, as the reader presses it. */
const key = (k: string, mods: { ctrlKey?: boolean; metaKey?: boolean; shiftKey?: boolean; repeat?: boolean } = {}) =>
  act(async () => { fireEvent.keyDown(document.activeElement ?? document.body, { key: k, ...mods }) })
const keyUp = (k: string) => act(async () => { fireEvent.keyUp(document.activeElement ?? document.body, { key: k }) })
const focusOn = (id: string) => act(async () => { nodeEl(id)!.focus() })

describe('one tab stop, and the keys', () => {
  it('puts one card of the board in the tab order, and its controls alone with it', async () => {
    await mount({ draft: false })
    await open('d:0')
    expect(stops()).toEqual(['d:0'])
    expect(chevronOf('d:0').tabIndex).toBe(0)
    expect(chevronOf('d:1').tabIndex).toBe(-1)
    expect(nodeEl('d:1')!.tabIndex).toBe(-1)
  })

  it('steps through the board in reading order, selecting each card it lands on — or none, with Ctrl', async () => {
    await mount({ draft: false })
    await open('d:0')
    await focusOn('d:0')
    await key('ArrowDown')
    const first = focused()!
    expect(first.startsWith('d:0/')).toBe(true)
    expect(selection()).toEqual([first])
    expect(stops()).toEqual([first])
    await key('ArrowUp')
    expect(focused()).toBe('d:0')
    expect(selection()).toEqual(['d:0'])
    await key('ArrowDown', { ctrlKey: true })
    expect(focused()).toBe(first)
    expect(selection()).toEqual(['d:0'])
  })

  it('selects where a held key stops, when it is let go', async () => {
    await mount({ draft: false })
    await open('d:0')
    await focusOn('d:0')
    await key('ArrowDown')
    await key('ArrowDown', { repeat: true })
    await key('ArrowDown', { repeat: true })
    const stopped = focused()!
    expect(selection()).not.toEqual([stopped])
    await keyUp('ArrowDown')
    expect(selection()).toEqual([stopped])
  })

  it('opens a container with →, steps into it, out of it with ←, and closes it', async () => {
    await mount({ draft: false })
    await focusOn('d:0')
    await key('ArrowRight')
    await waitFor(() => expect(document.querySelector('.react-flow__node[data-id^="d:0/"]')).not.toBeNull())
    await settled()
    expect(focused()).toBe('d:0')
    expect(chevronOf('d:0').getAttribute('aria-expanded')).toBe('true')
    await key('ArrowRight')
    const inside = focused()!
    expect(inside.startsWith('d:0/')).toBe(true)
    await key('ArrowLeft')
    expect(focused()).toBe('d:0')
    await key('ArrowLeft')
    await waitFor(() => expect(chevronOf('d:0').getAttribute('aria-expanded')).toBe('false'))
    expect(focused()).toBe('d:0')
  })

  it('goes to the last card with End, bringing it on screen first, and to the first with Home', async () => {
    await mount({ draft: false })
    await open('d:0', 'd:0/s:0')
    // At 100%, the board runs past the view.
    await press('3', { metaKey: true })
    await waitFor(() => expect(document.querySelector<HTMLElement>('.react-flow__viewport')!.style.transform).toContain('scale(1)'))
    const camera = () => document.querySelector<HTMLElement>('.react-flow__viewport')!.style.transform
    await focusOn('d:0')
    const before = camera()
    await key('End')
    await waitFor(() => expect(camera()).not.toBe(before))
    await waitFor(() => expect(focused()).not.toBe('d:0'))
    const last = focused()!
    expect(stops()).toEqual([last])
    // The first card the board reads (Islands shelves its closed cards above the open one).
    await key('Home')
    await waitFor(() => expect(focused()).not.toBe(last))
    const first = focused()!
    await key('ArrowUp')
    expect(focused()).toBe(first)
    expect(selection()).toEqual([first])
  })

  it('acts on the focused card: F2 renames it, Delete deletes it, T traces it', async () => {
    await mount({ draft: true })
    await open('d:0')
    await focusOn('d:0/s:1')
    expect(selection()).toEqual([])
    await key('F2')
    const input = await screen.findByPlaceholderText('Enter name...')
    expect(selection()).toEqual(['d:0/s:1'])
    // Typed once the box has the focus: opening it puts the name it starts from back, over anything typed sooner.
    await waitFor(() => expect(input).toHaveFocus())
    await act(async () => {
      fireEvent.change(input, { target: { value: 'Ledger, by key' } })
      fireEvent.keyDown(input, { key: 'Enter' })
    })
    await waitFor(() => expect(nodeEl('d:0/s:1')!.textContent).toContain('Ledger, by key'))
    await focusOn('d:0/s:2')
    await key('Delete')
    await waitFor(() => expect(changeOf('d:0/s:2')).toBe('removed:staged'))
    await focusOn('d:0/s:3')
    await key('t')
    // The trace is of it: what it marks as its focus is it, or (opened, in a trace's Flow) what it holds.
    await waitFor(() => expect(document.querySelector('[data-trace-role="focus"]')).not.toBeNull(), { timeout: 8000 })
    const traced = [...document.querySelectorAll('[data-trace-role="focus"]')].map((el) => el.closest<HTMLElement>('.react-flow__node')!.dataset.id!)
    expect(traced.every((id) => id === 'd:0/s:3' || id.startsWith('d:0/s:3/'))).toBe(true)
  })

  it('moves along twenty cards without laying out or drawing the board again', async () => {
    await mount({ draft: false })
    await open('d:0', 'd:0/s:0')
    await focusOn('d:0')
    // The lineage the opens ask for may re-sort what they opened when it lands: that layout isn't the keys'.
    await still()
    const gx = (window as unknown as { __gxProbe: { reset: () => void; read: () => { timings: Record<string, unknown> } } }).__gxProbe
    gx.reset()
    for (let i = 0; i < 20; i++) await key('ArrowDown', { ctrlKey: true })
    expect(focused()).not.toBe('d:0')
    const { timings } = gx.read()
    expect(timings['board.toFlow']).toBeUndefined()
    expect(timings['board.layout']).toBeUndefined()
  })
})

describe('what the board says', () => {
  const region = () => document.querySelector<HTMLElement>('[data-gx-status]')
  const said = (text: string) => waitFor(() => expect(region()?.textContent).toBe(text))

  it('says what opening, closing and showing more did, and the arrangement', async () => {
    // 14 systems: the domain's window draws 12, and its tile shows the rest.
    await mount({ draft: false, more: { systems: 14 } })
    expect(region()).toHaveAttribute('role', 'status')
    const finance = nameOf('d:0')
    await act(async () => { fireEvent.click(chevronOf('d:0')) })
    await said(`${finance} opened, 14 inside`)
    await waitFor(() => expect(nodeEl('more:d:0')).not.toBeNull())
    await settled()
    await act(async () => { fireEvent.click(nodeEl('more:d:0')!.querySelector<HTMLElement>('button.gx-more')!) })
    await said(`Showing 14 of 14 in ${finance}`)
    await act(async () => { fireEvent.click(chevronOf('d:0')) })
    await said(`${finance} closed`)
    await act(async () => { fireEvent.click(screen.getByRole('radio', { name: 'Flow' })) })
    await said('Arranged as Flow')
  })

  it('says where a go-to landed, and where focusing inside and backing out leave the board', async () => {
    await mount({ draft: false })
    await act(async () => { revealNodeOnCanvas('d:2/s:1') })
    await said(`Now at ${nameOf('d:2/s:1')}, in ${nameOf('d:2')}`)
    await act(async () => { fireEvent.contextMenu(nodeEl('d:1')!) })
    await act(async () => { fireEvent.click(screen.getByText('Focus inside')) })
    await said(`Now inside ${nameOf('d:1')}`)
    await act(async () => { fireEvent.click(screen.getByTitle('Back out to the whole graph')) })
    await said('Now at the top level')
  })

  it('says a selection of several, and a trace begun and left — from the one region throughout', async () => {
    await mount({ draft: false })
    const el = region()
    await act(async () => { useCanvasStore.getState().setSelection(['d:0', 'd:1', 'd:2']) })
    await said('3 selected')
    await press('t')
    await said('Tracing 3 entities')
    await waitFor(() => expect(document.querySelector('[data-trace-role="focus"]')).not.toBeNull(), { timeout: 8000 })
    expect(region()).toBe(el)
    await press('Escape')
    await said('Left the trace')
    // The selection the trace gave back is the reader's own: not said again.
    await act(() => new Promise((r) => setTimeout(r, 300)))
    expect(region()?.textContent).toBe('Left the trace')
    expect(region()).toBe(el)
    await act(async () => { useCanvasStore.getState().setSelection([]) })
    await said('Nothing selected')
  })
})

describe('a card’s tools, on keyboard focus', () => {
  const tools = (id: string) => nodeEl(id)?.querySelector<HTMLElement>('.gx-actions') ?? null
  const handle = (id: string) => nodeEl(id)?.querySelector<HTMLElement>('[data-connect-handle]') ?? null
  /** Focus a card as the keyboard does — a key, then focus — or as a click does. */
  const byKeys = async (id: string) => {
    await act(async () => { fireEvent.keyDown(document.body, { key: 'Tab' }) })
    await focusOn(id)
  }
  const byPointer = async (id: string) => {
    await act(async () => { fireEvent.mouseDown(document.body) })
    await focusOn(id)
  }

  it('shows a card’s tools and its link handle while it holds keyboard focus, and moves them with it', async () => {
    await mount({ draft: true })
    expect(tools('d:0')).toBeNull()
    await byKeys('d:0')
    expect(tools('d:0')).not.toBeNull()
    expect(handle('d:0')).not.toBeNull()
    await key('ArrowDown')
    const next = focused()!
    expect(next).not.toBe('d:0')
    expect(tools('d:0')).toBeNull()
    expect(handle('d:0')).toBeNull()
    expect(tools(next)).not.toBeNull()
    // Tab on into its tools: they stay, and so does focus.
    const trace = tools(next)!.querySelector<HTMLElement>('[aria-label^="Trace"]')!
    expect(trace.tabIndex).toBe(0)
    await act(async () => {
      fireEvent.keyDown(document.activeElement!, { key: 'Tab' })
      trace.focus()
    })
    expect(tools(next)).not.toBeNull()
    expect(document.activeElement).toBe(trace)
  })

  it('shows none for a card a click focused, nor once focus has left the board', async () => {
    await mount({ draft: true })
    await byPointer('d:0')
    expect(focused()).toBe('d:0')
    expect(tools('d:0')).toBeNull()
    await byKeys('d:1')
    expect(tools('d:1')).not.toBeNull()
    await act(async () => { (document.activeElement as HTMLElement).blur() })
    expect(tools('d:1')).toBeNull()
  })

  it('shows an open container’s link handle in its header while it holds keyboard focus', async () => {
    await mount({ draft: true })
    await open('d:0')
    expect(handle('d:0')).toBeNull()
    await byKeys('d:0')
    expect(handle('d:0')).not.toBeNull()
  })
})

describe('a card’s menu from the keyboard', () => {
  const menu = () => document.querySelector<HTMLElement>('[data-canvas-context-menu]')
  const items = () => [...menu()!.querySelectorAll<HTMLElement>('[role="menuitem"], [role="menuitemcheckbox"]')]
  const labels = () => items().map((el) => el.textContent ?? '')
  /** The menu's own listeners start a tick after it opens. */
  const tick = () => act(() => new Promise((r) => setTimeout(r, 0)))

  it('opens on Shift+F10 at the card, takes focus to its first item, moves with the arrows, and gives focus back on Esc', async () => {
    await mount({ draft: false })
    await focusOn('d:0')
    await key('F10', { shiftKey: true })
    await waitFor(() => expect(menu()).not.toBeNull())
    const list = menu()!.querySelector('[role="menu"]')
    expect(list).not.toBeNull()
    expect(list!.getAttribute('aria-labelledby')).toBeTruthy()
    await waitFor(() => expect(document.activeElement).toBe(items()[0]))
    await key('ArrowDown')
    expect(document.activeElement).toBe(items()[1])
    await key('End')
    expect(document.activeElement).toBe(items()[items().length - 1])
    await key('ArrowDown')
    expect(document.activeElement).toBe(items()[0])
    await key('ArrowUp')
    expect(document.activeElement).toBe(items()[items().length - 1])
    await key('Home')
    expect(document.activeElement).toBe(items()[0])
    expect(menu()!.querySelectorAll('[role="separator"]').length).toBeGreaterThan(0)
    await tick()
    await key('Escape')
    await waitFor(() => expect(menu()).toBeNull())
    await waitFor(() => expect(document.activeElement).toBe(nodeEl('d:0')))
  })

  it('opens on the menu key too, and the contextmenu event that follows it moves nothing', async () => {
    await mount({ draft: false })
    await focusOn('d:1')
    await key('ContextMenu')
    await waitFor(() => expect(menu()).not.toBeNull())
    await waitFor(() => expect(document.activeElement).toBe(items()[0]))
    const at = { left: menu()!.style.left, top: menu()!.style.top }
    await act(async () => { fireEvent.contextMenu(nodeEl('d:1')!, { clientX: 300, clientY: 300 }) })
    expect({ left: menu()!.style.left, top: menu()!.style.top }).toEqual(at)
    expect(document.activeElement).toBe(items()[0])
  })

  it('holds every tool the card shows when pointed at', async () => {
    await mount({ draft: true })
    await focusOn('d:0')
    await key('F10', { shiftKey: true })
    await waitFor(() => expect(menu()).not.toBeNull())
    for (const label of ['View & Edit', 'Focus inside', 'Search inside', 'Trace Lineage', 'Move to another parent…', 'Link to…']) {
      expect(labels().some((l) => l.startsWith(label)), label).toBe(true)
    }
    // Search inside does what its tool does: the search box, scoped to the card.
    await act(async () => { fireEvent.click(items().find((el) => el.textContent?.startsWith('Search inside'))!) })
    await waitFor(() => expect(screen.getByText(/^inside /i)).toBeInTheDocument())
  })

  it('gives each menu button its menu, and focus back to it', async () => {
    await mount({ draft: false })
    await open('d:0')
    const button = nodeEl('d:0')!.querySelector<HTMLElement>('[aria-haspopup="menu"]')
    expect(button).not.toBeNull()
    expect(button!.hasAttribute('data-canvas-menu-trigger')).toBe(true)
    await act(async () => { button!.focus() })
    await act(async () => { fireEvent.click(button!) })
    await waitFor(() => expect(menu()).not.toBeNull())
    await waitFor(() => expect(document.activeElement).toBe(items()[0]))
    await tick()
    await key('Escape')
    await waitFor(() => expect(menu()).toBeNull())
    await waitFor(() => expect(document.activeElement).toBe(button))
  })
})

describe('focus kept after an action', () => {
  it('gives focus back to the card once Move to another parent… or Link to…, asked from its keys, closes', async () => {
    await mount({ draft: true })
    await open('d:0')
    const id = 'd:0/s:1'
    /** The card focused from the keys: its tools show, and Tab reaches them. */
    const keyed = async () => {
      await act(async () => { fireEvent.keyDown(document.body, { key: 'Tab' }) })
      await focusOn(id)
    }
    const tool = (selector: string) => waitFor(() => {
      const el = nodeEl(id)!.querySelector<HTMLElement>(selector)
      expect(el).not.toBeNull()
      return el!
    })
    // Enter on its grip: the dialog takes focus, and the card's tools go with the card's focus.
    await keyed()
    const grip = await tool('[aria-label$="to another parent"]')
    await act(async () => { grip.focus() })
    await act(async () => { fireEvent.click(grip, { detail: 0 }) })
    const dialog = await screen.findByRole('dialog', { name: `Move ${nameOf(id)} to another parent` })
    await waitFor(() => expect(dialog.contains(document.activeElement)).toBe(true))
    await act(async () => { fireEvent.keyDown(document.activeElement!, { key: 'Escape' }) })
    await waitFor(() => expect(screen.queryByRole('dialog', { name: /to another parent/ })).toBeNull())
    await waitFor(() => expect(document.activeElement).toBe(nodeEl(id)))
    // Enter on its link handle: Link to…, whose Esc gives focus back to the card too.
    await keyed()
    const handle = await tool('button[data-connect-handle]')
    await act(async () => { handle.focus() })
    await act(async () => { fireEvent.click(handle, { detail: 0 }) })
    const find = await screen.findByPlaceholderText('Search entities…')
    await waitFor(() => expect(find).toHaveFocus())
    await act(async () => { fireEvent.keyDown(find, { key: 'Escape' }) })
    await waitFor(() => expect(screen.queryByPlaceholderText('Search entities…')).toBeNull())
    await waitFor(() => expect(document.activeElement).toBe(nodeEl(id)))
  }, 30000)

  it('gives an opened or closed card’s focus to its pill as drawn anew, in Islands and in Tree', async () => {
    await mount({ draft: false })
    const user = userEvent.setup()
    for (const arrangement of ['Islands', 'Tree']) {
      if (arrangement === 'Tree') await user.click(screen.getByRole('radio', { name: 'Tree' }))
      await settled()
      await user.click(chevronOf('d:1'))
      await waitFor(() => expect(chevronOf('d:1').getAttribute('aria-expanded')).toBe('true'))
      await settled()
      await waitFor(() => expect(document.activeElement).toBe(chevronOf('d:1')))
      await user.click(chevronOf('d:1'))
      await waitFor(() => expect(chevronOf('d:1').getAttribute('aria-expanded')).toBe('false'))
      await settled()
      await waitFor(() => expect(document.activeElement).toBe(chevronOf('d:1')))
    }
  })

  it('gives an opened card’s focus to the first of its cards in Flow, which draws them in its place', async () => {
    await mount({ draft: false })
    const user = userEvent.setup()
    await user.click(screen.getByRole('radio', { name: 'Flow' }))
    await settled()
    await user.click(chevronOf('d:1'))
    await waitFor(() => expect(nodeEl('d:1')).toBeNull())
    await waitFor(() => expect(focused()?.startsWith('d:1/')).toBe(true))
  })

  it('gives focus back to the card once it is renamed, from F2 or from its menu', async () => {
    await mount({ draft: true })
    await open('d:0')
    const rename = async (to: string) => {
      const input = await screen.findByPlaceholderText('Enter name...')
      await waitFor(() => expect(input).toHaveFocus())
      await act(async () => {
        fireEvent.change(input, { target: { value: to } })
        fireEvent.keyDown(input, { key: 'Enter' })
      })
      await waitFor(() => expect(nodeEl('d:0/s:1')!.textContent).toContain(to))
    }
    await focusOn('d:0/s:1')
    await key('F2')
    await rename('Ledger, by key')
    await waitFor(() => expect(focused()).toBe('d:0/s:1'))
    // From the menu: the item is gone once the box is open, so focus goes to the card renamed.
    await focusOn('d:0/s:1')
    await key('F10', { shiftKey: true })
    await act(async () => { fireEvent.click(await screen.findByRole('menuitem', { name: /^Rename/ })) })
    await rename('Ledger, from the menu')
    await waitFor(() => expect(focused()).toBe('d:0/s:1'))
  })

  it('gives focus to the container just left, backing out', async () => {
    await mount({ draft: false })
    const user = userEvent.setup()
    await act(async () => { fireEvent.contextMenu(nodeEl('d:1')!) })
    await user.click(screen.getByText('Focus inside'))
    await waitFor(() => expect(nodeEl('d:1')).toBeNull())
    await settled()
    await user.click(screen.getByTitle('Back out to the whole graph'))
    await waitFor(() => expect(focused()).toBe('d:1'))
  })

  it('goes with an alias tile to the card it stands for, focus and all', async () => {
    await mount({ draft: false, more: { shared: 1 } })
    await open('d:0', 'd:0/s:0', 'd:0/s:1')
    const tile = await waitFor(() => {
      // The board's tile (the navigator lists one too, which keeps its own focus).
      const t = document.querySelector<HTMLElement>('.react-flow__node .gx-alias')
      expect(t).not.toBeNull()
      return t!
    })
    const of = tile.getAttribute('data-alias-of')!
    await userEvent.setup().click(tile)
    await waitFor(() => expect(focused()).toBe(of), { timeout: 5000 })
  })

  it('goes with an overview block to what it stands for, focus and all', async () => {
    await mount({ draft: false })
    const user = userEvent.setup()
    // Far enough out that the board reads as a map.
    for (let i = 0; i < 40 && !document.querySelector('[data-map-block]'); i++) {
      await user.click(screen.getByRole('button', { name: 'Zoom out' }))
      await act(() => new Promise((r) => setTimeout(r, 120)))
    }
    const block = document.querySelector<HTMLElement>('[data-map-block="d:2"]')!
    await user.click(block)
    await waitFor(() => expect(focused()).toBe('d:2'))
  })

  it('gives focus to what was traced once the trace is drawn, and back to the card it was on after', async () => {
    await mount({ draft: false })
    await open('d:0')
    await focusOn('d:0/s:1')
    await act(async () => { useCanvasStore.getState().selectNode('d:0/s:1') })
    // Focus on the page (the reader clicked away), then T.
    await act(async () => { (document.activeElement as HTMLElement).blur() })
    await press('t')
    await waitFor(() => expect(document.querySelector('[data-trace-role="focus"]')).not.toBeNull(), { timeout: 8000 })
    // Its card — or, opened in the trace (Flow draws it as its cards), the first of them.
    await waitFor(() => expect(focused() === 'd:0/s:1' || focused()?.startsWith('d:0/s:1/')).toBe(true))
    // Elsewhere in the trace, then out through the dock.
    const traced = focused()
    await key('ArrowDown', { ctrlKey: true })
    expect(focused()).not.toBe(traced)
    await userEvent.setup().click(screen.getByRole('button', { name: 'Exit trace' }))
    await waitFor(() => expect(document.querySelector('[data-trace-role]')).toBeNull())
    await waitFor(() => expect(focused()).toBe('d:0/s:1'))
  })

  it('gives focus to the card picked from a deck', async () => {
    await mount({ draft: false })
    const user = userEvent.setup()
    await user.click(screen.getByRole('radio', { name: 'Tree' }))
    await user.click(chevronOf('d:0'))
    await waitFor(() => expect(nodeEl('deck:d:0')).not.toBeNull())
    await still()
    await user.click(nodeEl('deck:d:0')!.querySelector('.gx-deck')!)
    const list = await screen.findByRole('listbox', { name: /More systems/ })
    const row = list.querySelector<HTMLElement>('[role="option"]')!
    const pick = row.getAttribute('data-deck-row')!
    await user.click(row)
    await waitFor(() => expect(focused()).toBe(pick))
  }, 25_000)

  it('gives focus to the next card when the one it was on goes', async () => {
    await mount({ draft: true })
    await open('d:0')
    const made = await stageSystem('d:0', 'Ledger Two')
    await waitFor(() => expect(nodeEl(made)).not.toBeNull())
    await focusOn(made)
    await key('Delete')
    await waitFor(() => expect(nodeEl(made)).toBeNull())
    await waitFor(() => expect(focused()?.startsWith('d:0')).toBe(true))
  })

  it('pulls no focus back to the board once the reader took it off', async () => {
    await mount({ draft: false })
    await open('d:0')
    await focusOn('d:0/s:1')
    // Off the board, to the page.
    await act(async () => { screen.getByRole('button', { name: 'Zoom in' }).focus() })
    await act(async () => { (document.activeElement as HTMLElement).blur() })
    // The card it had been on goes: its container closes.
    await act(async () => { fireEvent.click(chevronOf('d:0')) })
    await waitFor(() => expect(nodeEl('d:0/s:1')).toBeNull())
    await settled()
    expect(document.activeElement).toBe(document.body)
  })
})

describe('a table’s columns', () => {
  /** Open the way down to a table, then the table: its columns are drawn as its rows. */
  async function openTable(): Promise<{ table: string; rows: string[] }> {
    await open('d:0', 'd:0/s:0', 'd:0/s:0/a:0', 'd:0/s:0/a:0/c:0', 'd:0/s:0/a:0/c:0/n:0')
    const table = document.querySelector('.react-flow__node[data-id^="d:0/s:0/a:0/c:0/n:0/t:"]')!.getAttribute('data-id')!
    await act(async () => { fireEvent.click(chevronOf(table)) })
    await waitFor(() => expect(nodeEl(table)!.querySelectorAll('[data-row-id]').length).toBeGreaterThan(3))
    await settled()
    const rows = [...nodeEl(table)!.querySelectorAll<HTMLElement>('[data-row-id]')].map((r) => r.dataset.rowId!)
    return { table, rows }
  }
  const listOf = (table: string) => within(nodeEl(table)!).getByRole('listbox')
  /** The column the list stands on: its active option. */
  const activeIn = (list: HTMLElement) => document.getElementById(list.getAttribute('aria-activedescendant') ?? '')?.dataset.rowId
  const escapeRe = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')

  it('lists them as the options of a list named for them, each selected as the board selects it — no control inside one', async () => {
    await mount({ draft: true })
    const { table, rows } = await openTable()
    const list = screen.getByRole('listbox', { name: `Columns of ${nameOf(table)}` })
    expect(list).toBe(nodeEl(table)!.querySelector('.gx-rows-list'))
    expect(list).toHaveAttribute('aria-multiselectable', 'true')
    const options = within(list).getAllByRole('option')
    expect(options.map((o) => o.dataset.rowId)).toEqual(rows)
    // Each is named by its column's name, then its data type.
    expect(within(list).getByRole('option', { name: new RegExp(`^${escapeRe(nameOf(rows[0]))}, \\S`) })).toBe(options[0])
    expect(options.every((o) => o.getAttribute('aria-selected') === 'false')).toBe(true)
    await act(async () => { useCanvasStore.getState().selectNode(rows[1]) })
    expect(options[1]).toHaveAttribute('aria-selected', 'true')
    expect(options[0]).toHaveAttribute('aria-selected', 'false')
    // A column under the pointer shows its link handle: for the pointer alone, as an option may hold no
    // control (C, or the menu's Link to…, link from the keyboard). Pointed at once the board holds
    // still: the selection opened its details, and the board's hover waits while cards glide.
    await waitFor(async () => {
      expect(await (window as unknown as { __gxSettled: () => Promise<boolean> }).__gxSettled()).toBe(true)
    }, { timeout: 25_000 })
    await act(async () => { fireEvent.pointerOver(options[2]) })
    const handle = await waitFor(() => { const h = options[2].querySelector<HTMLElement>('[data-connect-handle]'); expect(h).not.toBeNull(); return h! }, { timeout: 5000 })
    expect(handle.tagName).not.toBe('BUTTON')
    expect(handle.tabIndex).toBe(-1)
    // The board alone: the column selected opened its details, whose inline editors are the details
    // drawer's own (shared with every canvas).
    await expectNoAxe(document.querySelector('[data-testid="graph-board"]')!)
  }, 30000)

  it('from the table, → goes into its columns: the arrows move and select (Ctrl: move alone), Space adds, ← goes back', async () => {
    await mount({ draft: false })
    const { table, rows } = await openTable()
    await focusOn(table)
    await key('ArrowRight')
    const list = listOf(table)
    expect(document.activeElement).toBe(list)
    expect(activeIn(list)).toBe(rows[0])
    expect(selection()).toEqual([rows[0]])
    await key('ArrowDown')
    expect(activeIn(list)).toBe(rows[1])
    expect(selection()).toEqual([rows[1]])
    await key('ArrowDown', { ctrlKey: true })
    expect(activeIn(list)).toBe(rows[2])
    expect(selection()).toEqual([rows[1]])
    await key(' ')
    expect(selection()).toEqual([rows[1], rows[2]])
    await key('End')
    expect(activeIn(list)).toBe(rows[rows.length - 1])
    expect(selection()).toEqual([rows[rows.length - 1]])
    await key('Home')
    expect(activeIn(list)).toBe(rows[0])
    expect(selection()).toEqual([rows[0]])
    // Held, the selection waits for the key's release.
    await key('ArrowDown', { repeat: true })
    expect(activeIn(list)).toBe(rows[1])
    expect(selection()).toEqual([rows[0]])
    await keyUp('ArrowDown')
    expect(selection()).toEqual([rows[1]])
    await key('ArrowLeft')
    expect(document.activeElement).toBe(nodeEl(table))
    // In again, it stands where the selection is.
    await key('ArrowRight')
    expect(document.activeElement).toBe(list)
    expect(activeIn(list)).toBe(rows[1])
  }, 30000)

  it('puts them in the tab order with the table alone; Tab from the table goes on into them', async () => {
    await mount({ draft: false })
    const { table } = await openTable()
    expect(listOf(table).tabIndex).toBe(-1)
    await act(async () => { useCanvasStore.getState().selectNode(table) })
    await waitFor(() => expect(listOf(table).tabIndex).toBe(0))
  }, 30000)

  it('a key that acts on what is selected acts on the column the list stands on: F2 renames it in place', async () => {
    await mount({ draft: true })
    const { table, rows } = await openTable()
    await focusOn(table)
    await key('ArrowRight')
    await key('ArrowDown', { ctrlKey: true })
    expect(selection()).toEqual([rows[0]])
    await key('F2')
    expect(selection()).toEqual([rows[1]])
    const input = await screen.findByPlaceholderText('Enter name...')
    await waitFor(() => expect(input).toHaveFocus())
    await act(async () => {
      fireEvent.change(input, { target: { value: 'Named from its list' } })
      fireEvent.keyDown(input, { key: 'Enter' })
    })
    await waitFor(() => expect(nodeEl(table)!.querySelector(`[data-row-id="${CSS.escape(rows[1])}"]`)!.textContent).toContain('Named from its list'))
    await waitFor(() => expect(listOf(table)).toHaveFocus())
  }, 30000)
})
