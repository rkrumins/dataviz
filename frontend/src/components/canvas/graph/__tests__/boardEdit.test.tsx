/**
 * Editing on the board, R3.1 — safe with drafts: on Published nothing edits (no builder, nothing
 * staged); in a draft N opens the builder in the board's rail; what a draft makes is drawn inside
 * its parent at once and never asked of the server (it doesn't know it yet); a trace locks edits
 * from the press of T; the command palette is on the board and takes one Esc; the draft's changes
 * wear their marks; and a save gives the new entities their real ids everywhere the board keeps
 * them — the card, the selection, the drawer, what is open — and asks for lineage again.
 */
import 'fake-indexeddb/auto'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { useCanvasStore } from '@/store/canvas'
import { revealNodeOnCanvas } from '@/store/canvasReveal'
import { useStagedChangesStore } from '@/store/stagedChangesStore'
import { useHierarchyBuilderStore } from '@/components/canvas/create/hierarchyBuilderStore'
import type { ExplorerStore } from '../state/explorerStore'
import {
  REAL, askedAboutStaged, board, changeOf, chevronOf, mount, nodeEl, openDomain, press, report, resetBoard,
  saves, settled, stageSystem, staged,
} from './boardEditKit'

const made = vi.hoisted(() => ({ explorers: [] as unknown[] }))
vi.mock('../state/explorerStore', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../state/explorerStore')>()
  return {
    ...actual,
    createExplorerStore: (...args: Parameters<typeof actual.createExplorerStore>) => {
      const store = actual.createExplorerStore(...args)
      made.explorers.push(store)
      return store
    },
  }
})
/** The explorer store the board on screen reads. */
const explorerOf = () => made.explorers.at(-1) as ExplorerStore

beforeEach(() => { vi.useRealTimers(); localStorage.clear() })
afterEach(resetBoard)

describe('editing on the board', () => {
  it('on Published, N, ⌘D and Delete do nothing: no builder, nothing staged', async () => {
    await mount({ draft: false })
    await act(async () => { useCanvasStore.getState().selectNode('d:0') })
    await press('n')
    await press('d', { metaKey: true })
    await press('Delete')
    expect(useHierarchyBuilderStore.getState().isOpen).toBe(false)
    expect(screen.queryByText('Add entities')).toBeNull()
    expect(staged()).toHaveLength(0)
    expect(nodeEl('d:0')).not.toBeNull()
  }, 20000)

  it('in a draft, N opens the builder in the board’s rail', async () => {
    await mount({ draft: true })
    await press('n')
    expect(await screen.findByText('Add entities')).toBeInTheDocument()
    expect(useHierarchyBuilderStore.getState().isOpen).toBe(true)
  }, 20000)

  it('steps the builder aside in a trace: the first Esc leaves the trace, and the builder is back', async () => {
    await mount({ draft: true })
    await settled()
    await press('n')
    expect(await screen.findByText('Add entities')).toBeInTheDocument()
    await act(async () => { useCanvasStore.getState().selectNode('d:0') })
    await press('t')
    await waitFor(() => expect(document.querySelector('[data-trace-role]')).not.toBeNull(), { timeout: 8000 })
    expect(screen.queryByText('Add entities')).toBeNull()
    await press('Escape')
    await waitFor(() => expect(document.querySelector('[data-trace-role]')).toBeNull())
    expect(await screen.findByText('Add entities')).toBeInTheDocument()
  }, 30000)

  it('draws what a draft made inside its open parent at once — and never asks the server about it', async () => {
    await mount({ draft: true })
    await openDomain('d:0')
    const urn = await stageSystem('d:0')
    await waitFor(() => expect(nodeEl(urn)).not.toBeNull())
    expect(changeOf(urn)).toBe('added:staged')

    // Opened: nothing to load — no skeletons, no page asked.
    const pages = report.childPages
    await act(async () => { fireEvent.click(chevronOf(urn)) })
    await waitFor(() => expect(chevronOf(urn)).toHaveAttribute('aria-expanded', 'true'))
    await settled()
    expect(document.querySelector('.react-flow__node .gx-skeleton')).toBeNull()
    expect(report.childPages).toBe(pages)

    // Gone to, opened a level below, warmed — still nothing asked of it.
    await act(async () => { revealNodeOnCanvas(urn) })
    await act(async () => { fireEvent.pointerEnter(chevronOf(urn)) })
    await new Promise((r) => setTimeout(r, 400))
    await settled()
    expect(askedAboutStaged()).toBe(false)
  }, 30000)

  it('restores a board holding what a draft made without asking about it', async () => {
    const first = await mount({ draft: true })
    await openDomain('d:0')
    const urn = await stageSystem('d:0')
    await waitFor(() => expect(nodeEl(urn)).not.toBeNull())
    await act(async () => { fireEvent.click(chevronOf(urn)) })
    await waitFor(() => expect(chevronOf(urn)).toHaveAttribute('aria-expanded', 'true'))
    // Leave (its arrangement is kept in this browser), and open the view again.
    first.unmount()
    report.trace!.length = 0
    render(board())
    await waitFor(() => expect(nodeEl(urn)).not.toBeNull())
    await waitFor(() => expect(chevronOf(urn)).toHaveAttribute('aria-expanded', 'true'))
    await settled()
    expect(askedAboutStaged()).toBe(false)
  }, 30000)

  it('locks edits from the press of T: a Delete in the same moment stages nothing', async () => {
    await mount({ draft: true })
    await settled()
    await act(async () => { useCanvasStore.getState().selectNode('d:0') })
    await act(async () => {
      fireEvent.keyDown(document.body, { key: 't' })
      fireEvent.keyDown(document.body, { key: 'Delete' })
    })
    expect(staged()).toHaveLength(0)
  }, 20000)

  it('opens the command palette on the board; Esc closes it first, and the next one leaves the trace', async () => {
    await mount({ draft: true })
    await settled()
    await act(async () => { useCanvasStore.getState().selectNode('d:0') })
    await press('t')
    await waitFor(() => expect(document.querySelector('[data-trace-role]')).not.toBeNull(), { timeout: 8000 })
    await press('p', { metaKey: true, shiftKey: true })
    expect(await screen.findByPlaceholderText(/Type a command or search/)).toBeInTheDocument()
    await press('Escape')
    await waitFor(() => expect(screen.queryByPlaceholderText(/Type a command or search/)).toBeNull())
    expect(document.querySelector('[data-trace-role]')).not.toBeNull()
    await press('Escape')
    await waitFor(() => expect(document.querySelector('[data-trace-role]')).toBeNull())
  }, 30000)

  it('marks the draft’s changes: new, deleted with what it holds, and "changed inside" on a closed container', async () => {
    await mount({ draft: true })
    await openDomain('d:0')
    const urn = await stageSystem('d:0')
    await waitFor(() => expect(changeOf(urn)).toBe('added:staged'))

    // Deleted from the data: marked removed, and so is what it holds.
    await act(async () => { fireEvent.click(chevronOf('d:0/s:1')) })
    await waitFor(() => expect(nodeEl('d:0/s:1/a:0')).not.toBeNull())
    await settled()
    await act(async () => { useCanvasStore.getState().selectNode('d:0/s:1') })
    await press('Delete')
    expect(staged().map((c) => c.type)).toEqual(['create_entity', 'delete_entity'])
    await waitFor(() => expect(nodeEl('d:0/s:1')!.querySelector('[data-gx-change]')).toHaveAttribute('data-gx-change', 'removed:staged'))
    await act(async () => { useCanvasStore.getState().updateNodes(new Map([['d:0/s:1/a:0', { isPending: 'delete' as const }]])) })
    await waitFor(() => expect(changeOf('d:0/s:1/a:0')).toBe('removed:staged'))

    // Closed, the domain says it holds changes; open, it doesn't (they are drawn).
    expect(nodeEl('d:0')!.querySelector('.gx-changed-inside')).toBeNull()
    await act(async () => { fireEvent.click(chevronOf('d:0')) })
    await waitFor(() => expect(nodeEl('d:0')!.querySelector('.gx-changed-inside')).not.toBeNull())
    expect(nodeEl('d:1')!.querySelector('.gx-changed-inside')).toBeNull()
  }, 30000)

  it('saves through Review & Save: the new entity takes its real id on the card, the selection, the drawer and what is open, and lineage is asked again', async () => {
    // The server's answer names the new entity by its temp urn: known once it is staged.
    const assigned: Record<string, string> = {}
    await mount({ draft: true, assigned })
    await openDomain('d:0')
    const urn = await stageSystem('d:0')
    assigned[urn] = REAL
    await waitFor(() => expect(nodeEl(urn)).not.toBeNull())
    await act(async () => { fireEvent.click(chevronOf(urn)) })
    await waitFor(() => expect(chevronOf(urn)).toHaveAttribute('aria-expanded', 'true'))
    await act(async () => {
      useCanvasStore.getState().selectNode(urn)
      useCanvasStore.getState().openNodeDrawer(urn)
    })
    await settled()
    const asks = report.rollupAsks

    await act(async () => { useStagedChangesStore.getState().openReviewPanel() })
    const save = await screen.findByRole('button', { name: /Save 1 change/ })
    await act(async () => { fireEvent.click(save) })
    await waitFor(() => expect(staged()).toHaveLength(0))
    expect(saves).toHaveLength(1)
    expect(saves[0].ops.some((op) => op.op === 'create' && op.kind === 'node')).toBe(true)

    await waitFor(() => expect(nodeEl(REAL)).not.toBeNull())
    expect(nodeEl(urn)).toBeNull()
    const canvas = useCanvasStore.getState()
    expect(canvas.selectedNodeIds).toEqual([REAL])
    expect(canvas.drawerNodeId).toBe(REAL)
    const explorer = explorerOf().getState()
    expect(explorer.expanded.has(REAL)).toBe(true)
    expect([...explorer.expanded].some((id) => id.startsWith('urn:staged:'))).toBe(false)
    await waitFor(() => expect(report.rollupAsks).toBeGreaterThan(asks), { timeout: 5000 })
  }, 30000)
})
