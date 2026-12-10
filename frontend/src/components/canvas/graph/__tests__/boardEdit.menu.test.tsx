/**
 * Editing on the board, R3.2 — its menus and keys: a card's menu edits only where the board takes
 * edits (a draft, no trace); the empty board's menu makes an entity there or selects all; a line's
 * menu always shows what it stands for, and a line that is one relationship can go; F2 and Rename
 * edit the name in place; ⌘D and Duplicate… stage a copy beside the original, with Undo, never
 * asking the server about what the draft made; Delete from data marks the entity removed, with
 * Undo; Move to another parent… moves the card into its new parent; and a selection gets its bar.
 */
import 'fake-indexeddb/auto'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { nameOf } from '@/harness/graphFixtures'
import { useCanvasStore, type LineageEdge } from '@/store/canvas'
import { usePersonaStore } from '@/store/persona'
import { useHierarchyBuilderStore } from '@/components/canvas/create/hierarchyBuilderStore'
import { useNotificationStore } from '@/components/ui/notifications'
import {
  askedAboutStaged, changeOf, mount, nodeEl, openDomain, press, resetBoard, settled, stageSystem, staged,
} from './boardEditKit'

beforeEach(() => {
  vi.useRealTimers()
  localStorage.clear()
  useNotificationStore.setState({ notifications: [] } as never)
})
afterEach(resetBoard)

/** Right-click: a card, a line, the empty board. */
const menuOn = (el: Element) => act(async () => { fireEvent.contextMenu(el) })
const item = (label: string | RegExp) => screen.queryByText(label)
const choose = async (label: string) => {
  const el = await screen.findByText(label)
  await act(async () => { fireEvent.click(el) })
}
/** A line on the board, by its two ends. */
const lineEl = (source: string, target: string) =>
  document.querySelector<SVGGElement>(`[data-line-id="${CSS.escape(`${source}>${target}`)}"]`)
const hitOf = (line: Element) => line.querySelector('.gx-line__hit')!
/** Whether `child` sits in `parent` in what the canvas holds (jsdom measures every node alike, so
 *  where a card is drawn is read from the data, not from its box). */
const parentOn = (parent: string, child: string) =>
  useCanvasStore.getState().edges.some((e) => e.source === parent && e.target === child && e.type === 'containment')
/** The notice a change left, by how it starts. */
const noticeStarting = (text: string) =>
  useNotificationStore.getState().notifications.find((n) => String(n.message).startsWith(text))
const creates = () => staged().filter((c) => c.type === 'create_entity')
/** The Business view: selecting the copy does not open its details. (The entity drawer's lineage
 *  section reads an entity's closure from the server, on every canvas — a staged one's too.) */
const browsing = () => usePersonaStore.setState({ mode: 'business' })
/** A relationship of its own between two top-level domains, the other way to the estate's flows:
 *  no roll-up stands for it, so its line is that one relationship. */
const ownFlow: LineageEdge = { id: 'flow-d2-d0', source: 'd:2', target: 'd:0', type: 'lineage', data: { edgeType: 'FLOWS_TO' } } as LineageEdge

describe('editing on the board, from its menus and keys', () => {
  it('offers no edits on Published: a card’s menu reads, the empty board’s only selects', async () => {
    await mount({ draft: false })
    await settled()
    await menuOn(nodeEl('d:0')!)
    expect(await screen.findByText('View details')).toBeInTheDocument()
    for (const label of ['Rename', 'Add Child Entity', 'Duplicate…', 'Link to…', 'Move to another parent…', 'Delete from data']) {
      expect(item(label)).toBeNull()
    }
    await press('Escape')
    await menuOn(document.querySelector('.react-flow__pane')!)
    expect(await screen.findByText('Select All')).toBeInTheDocument()
    expect(item('Create Entity Here')).toBeNull()
  }, 20000)

  it('offers no edits in a trace: the trace’s own actions only', async () => {
    await mount({ draft: true })
    await settled()
    await act(async () => { useCanvasStore.getState().selectNode('d:0') })
    await press('t')
    await waitFor(() => expect(document.querySelector('[data-trace-role="focus"]')).not.toBeNull(), { timeout: 8000 })
    await menuOn(document.querySelector('[data-trace-role="focus"]')!.closest('.react-flow__node')!)
    expect(await screen.findByText('View details')).toBeInTheDocument()
    for (const label of ['Rename', 'Add Child Entity', 'Duplicate…', 'Link to…', 'Move to another parent…', 'Delete from data']) {
      expect(item(label)).toBeNull()
    }
  }, 30000)

  it('the empty board’s menu makes an entity there — inside what the board is focused on — or selects all', async () => {
    await mount({ draft: true })
    await settled()
    await menuOn(document.querySelector('.react-flow__pane')!)
    await choose('Create Entity Here')
    expect(await screen.findByText('Add entities')).toBeInTheDocument()
    expect(useHierarchyBuilderStore.getState().isOpen).toBe(true)
    await act(async () => { useHierarchyBuilderStore.getState().close() })

    // Focused inside a domain: what is made goes in it.
    await menuOn(nodeEl('d:0')!)
    await choose('Focus inside')
    await waitFor(() => expect(nodeEl('d:1')).toBeNull())
    await settled()
    await menuOn(document.querySelector('.react-flow__pane')!)
    await choose(`Add inside ${nameOf('d:0')}`)
    await waitFor(() => expect(useHierarchyBuilderStore.getState().isOpen).toBe(true))
    expect(useHierarchyBuilderStore.getState().parentUrn).toBe('d:0')

    await act(async () => { useHierarchyBuilderStore.getState().close() })
    await menuOn(document.querySelector('.react-flow__pane')!)
    await choose('Select All')
    expect(useCanvasStore.getState().selectedNodeIds.length).toBeGreaterThan(0)
  }, 30000)

  it('a line’s menu: one relationship can go or turn round; a roll-up only shows what it stands for', async () => {
    await mount({ draft: true })
    await act(async () => { useCanvasStore.getState().addEdges([ownFlow]) })
    await settled()
    const own = await waitFor(() => { const l = lineEl('d:2', 'd:0'); expect(l).not.toBeNull(); return l! })
    const rolled = await waitFor(() => { const l = lineEl('d:0', 'd:1'); expect(l).not.toBeNull(); return l! }, { timeout: 5000 })

    await menuOn(hitOf(rolled))
    expect(await screen.findByText('Edit Edge')).toBeInTheDocument()
    expect(item('Delete Edge')).toBeNull()
    expect(item('Reverse Direction')).toBeNull()
    await choose('Edit Edge')
    await waitFor(() => expect(useCanvasStore.getState().drawerEdge).toBeTruthy())

    await menuOn(hitOf(own))
    expect(await screen.findByText('Reverse Direction')).toBeInTheDocument()
    await choose('Delete Edge')
    expect(staged().map((c) => c.type)).toEqual(['delete_edge'])
    await waitFor(() => expect(lineEl('d:2', 'd:0')).toBeNull())
  }, 30000)

  it('F2 and Rename edit the name in place: staged, and the card says the new name', async () => {
    await mount({ draft: true })
    await settled()
    const rename = async (to: string) => {
      const input = await screen.findByPlaceholderText('Enter name...')
      // Typed once the box has the focus: opening it puts the name it starts from back, over anything typed sooner.
      await waitFor(() => expect(input).toHaveFocus())
      await act(async () => {
        fireEvent.change(input, { target: { value: to } })
        fireEvent.keyDown(input, { key: 'Enter' })
      })
    }

    await act(async () => { useCanvasStore.getState().selectNode('d:1') })
    await press('F2')
    await rename('Treasury')
    await waitFor(() => expect(nodeEl('d:1')!.textContent).toContain('Treasury'))
    expect(staged().map((c) => c.type)).toEqual(['rename_entity'])
    await waitFor(() => expect(changeOf('d:1')).toBe('modified:staged'))

    await menuOn(nodeEl('d:2')!)
    await choose('Rename')
    await rename('Billing & Risk')
    await waitFor(() => expect(nodeEl('d:2')!.textContent).toContain('Billing & Risk'))
    expect(staged().map((c) => c.type)).toEqual(['rename_entity', 'rename_entity'])
  }, 30000)

  it('a card renamed past its container’s window stays drawn, beside it', async () => {
    // 14 systems: the domain's window draws the first 12 by name, from Billing.
    await mount({ draft: true, more: { systems: 14 } })
    await openDomain('d:0')
    const billing = 'd:0/s:3'
    expect(nameOf(billing)).toBe('Billing')
    expect(nodeEl(billing)).not.toBeNull()
    await act(async () => { useCanvasStore.getState().selectNode(billing) })
    await press('F2')
    const input = await screen.findByPlaceholderText('Enter name...')
    // Typed once the box has the focus: opening it puts the name it starts from back, over anything typed sooner.
    await waitFor(() => expect(input).toHaveFocus())
    await act(async () => {
      fireEvent.change(input, { target: { value: 'Zeta Settlements' } })
      fireEvent.keyDown(input, { key: 'Enter' })
    })
    // Its new name sorts it last, past the window: it is drawn all the same, and marked.
    await waitFor(() => expect(nodeEl(billing)?.textContent).toContain('Zeta Settlements'))
    await waitFor(() => expect(changeOf(billing)).toBe('modified:staged'))
  }, 30000)

  it('⌘D draws the copy beside the original, and the notice’s Undo takes it back', async () => {
    await mount({ draft: true })
    browsing()
    await openDomain('d:0')
    const urn = await stageSystem('d:0')
    await waitFor(() => expect(nodeEl(urn)).not.toBeNull())
    await act(async () => { useCanvasStore.getState().selectNode(urn) })
    await press('d', { metaKey: true })

    await waitFor(() => expect(creates()).toHaveLength(2))
    const copy = creates()[1].targetUrn!
    // Beside the original: in its parent, and drawn there.
    expect(creates()[1].after).toMatchObject({ parentUrn: 'd:0' })
    await waitFor(() => expect(nodeEl(copy)).not.toBeNull())
    expect(parentOn('d:0', copy)).toBe(true)
    expect(useCanvasStore.getState().selectedNodeIds).toEqual([copy])

    const notice = await waitFor(() => { const n = noticeStarting('Duplicated'); expect(n).toBeTruthy(); return n! })
    await act(async () => { notice.action!.onClick() })
    await waitFor(() => expect(nodeEl(copy)).toBeNull())
    expect(creates().map((c) => c.targetUrn)).toEqual([urn])
    expect(askedAboutStaged()).toBe(false)
  }, 30000)

  it('Duplicate… of what the draft made counts and stages the copy without asking the server about it', async () => {
    await mount({ draft: true })
    browsing()
    await openDomain('d:0')
    const urn = await stageSystem('d:0')
    await waitFor(() => expect(nodeEl(urn)).not.toBeNull())
    await menuOn(nodeEl(urn)!)
    await choose('Duplicate…')
    const dialog = await screen.findByRole('dialog')
    const go = await waitFor(() => {
      const b = [...dialog.querySelectorAll('button')].find((el) => el.textContent?.trim().startsWith('Duplicate'))
      expect(b).toBeTruthy()
      expect(b).not.toBeDisabled()
      return b!
    })
    await act(async () => { fireEvent.click(go) })
    await waitFor(() => expect(creates()).toHaveLength(2))
    await waitFor(() => expect(nodeEl(creates()[1].targetUrn!)).not.toBeNull())
    expect(noticeStarting('Duplicated')).toBeTruthy()
    expect(askedAboutStaged()).toBe(false)
  }, 30000)

  it('Delete from data marks the entity removed; the notice’s Undo takes it back', async () => {
    await mount({ draft: true })
    await settled()
    await menuOn(nodeEl('d:1')!)
    await choose('Delete from data')
    expect(staged().map((c) => c.type)).toEqual(['delete_entity'])
    await waitFor(() => expect(changeOf('d:1')).toBe('removed:staged'))

    const notice = noticeStarting(`“${nameOf('d:1')}”`) ?? useNotificationStore.getState().notifications.at(-1)
    expect(notice?.action?.label).toBe('Undo')
    await act(async () => { notice!.action!.onClick() })
    expect(staged()).toHaveLength(0)
    await waitFor(() => expect(changeOf('d:1')).toBeNull())
  }, 30000)

  it('Move to another parent… moves the card into its new, open parent', async () => {
    await mount({ draft: true })
    await openDomain('d:0')
    await openDomain('d:1')
    const urn = 'd:0/s:1'

    await menuOn(nodeEl(urn)!)
    await choose('Move to another parent…')
    const option = await waitFor(() => {
      const o = screen.getAllByRole('option').find((el) => el.textContent?.includes(nameOf('d:1')))
      expect(o).toBeTruthy()
      return o!
    })
    await act(async () => { fireEvent.mouseDown(option) })
    expect(staged().map((c) => c.type)).toEqual(['move_entity'])
    // In its new parent, and drawn there.
    expect(parentOn('d:1', urn)).toBe(true)
    await waitFor(() => expect(nodeEl(urn)).not.toBeNull())
  }, 30000)

  it('a selection gets its bar: Compare & edit for two; Details for one where a click does not open them', async () => {
    await mount({ draft: true })
    await settled()
    await act(async () => {
      useCanvasStore.getState().selectNode('d:0')
      useCanvasStore.getState().selectNode('d:1', true)
    })
    // The card's menu offers the same, for the selection it is part of.
    await menuOn(nodeEl('d:1')!)
    expect(await screen.findByText('Compare & edit 2…')).toBeInTheDocument()
    await press('Escape')
    await choose('Compare & edit 2')
    expect(useCanvasStore.getState().drawerNodeIds).toEqual(['d:0', 'd:1'])

    // The Business view browses: a click picks an entity out, and Details opens it.
    await act(async () => {
      useCanvasStore.getState().forceCloseDrawer()
      useCanvasStore.getState().clearSelection()
      usePersonaStore.setState({ mode: 'business' })
    })
    await act(async () => { useCanvasStore.getState().selectNode('d:2') })
    await choose('Details')
    expect(useCanvasStore.getState().drawerNodeId).toBe('d:2')
  }, 30000)
})
