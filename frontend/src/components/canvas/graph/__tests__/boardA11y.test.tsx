/**
 * The board from a keyboard and a screen reader. First, what an automated check (axe) finds on
 * each of its surfaces: nothing, but for the findings listed as still to fix, each with the change
 * that takes it away. jsdom can't judge colour contrast; the browser fixtures run that rule.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'

import { chevronOf, mount, nodeEl, press, resetBoard, settled } from './boardEditKit'
import { expectNoAxe, type KnownFinding } from '@/test/axe'
import { useCanvasStore } from '@/store/canvas'
import { nameOf } from '@/harness/graphFixtures'
import { stageNodeEdit } from '@/features/versioning/model/stageNodeEdit'
import { descIdOf, nameIdOf } from '../a11y/ids'
import { describeCard } from '../nodes/describeCard'
import { layoutNested } from '../layout/board'
import { boardTokens } from '../layout/tokens'
import { newFlowCache, toFlowNodes } from '../toFlow'
import { chain, node as estateNode, tree } from './fixtures'

/** Still to fix. */
const KNOWN: KnownFinding[] = [
  { rule: 'aria-valid-attr-value', where: '[role="tab"]', why: 'the navigator’s tabs name panels it never draws (R8.2, the navigator)' },
]

beforeEach(() => { vi.useRealTimers(); localStorage.clear() })
afterEach(() => resetBoard())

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
    await expectNoAxe(document.body, KNOWN)
    await open('d:0', 'd:0/s:0', 'd:0/s:0/a:0')
    await expectNoAxe(document.body, KNOWN)
    await act(async () => { fireEvent.contextMenu(nodeEl('d:0/s:0/a:0')!) })
    await waitFor(() => expect(document.querySelector('[data-canvas-context-menu]')).not.toBeNull())
    await expectNoAxe(document.body, KNOWN)
  })

  it('in Flow and in Tree', async () => {
    await mount({ draft: false })
    await open('d:0', 'd:0/s:0')
    for (const arrangement of ['Flow', 'Tree']) {
      await act(async () => { fireEvent.click(screen.getByRole('radio', { name: arrangement })) })
      await settled()
      await expectNoAxe(document.body, KNOWN)
    }
  })

  it('in a trace, with its dock', async () => {
    await mount({ draft: false })
    await open('d:0')
    await act(async () => { useCanvasStore.getState().selectNode('d:0/s:0') })
    await press('t')
    await waitFor(() => expect(document.querySelector('[data-trace-role="focus"]')).not.toBeNull(), { timeout: 8000 })
    await settled()
    // The navigator gives way to the trace, and with it the one finding still known.
    await expectNoAxe(document.body, [])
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
    expect(screen.getByRole('group', { name: /^Show more \(28 not shown\)$/ })).toBe(tile)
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
    expect(describeCard({ ...base, flows: { in: 0, out: 1 } })).toBe('System, closed, 6 applications, 1 flow out')
    expect(describeCard({ ...base, flows: { in: 0, out: 0 } })).toBe('System, closed, 6 applications')
  })
})
