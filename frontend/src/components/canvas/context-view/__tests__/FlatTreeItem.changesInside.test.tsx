/**
 * On a draft, a row the reader has not opened says how many saved changes it holds, at any depth —
 * counted by the server, so changes in children not yet loaded count too. Its tip gives the split;
 * a click steps through those changes on the canvas, or, where the draft is too large to list them,
 * opens the row. Nothing shows on an open row, or where nothing is counted.
 */
import { fireEvent, render, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({ getChangeEntries: vi.fn(() => new Promise(() => {})) }))
vi.mock('@/services/versioningApiService', async (orig) => ({
  ...(await orig<typeof import('@/services/versioningApiService')>()),
  ...api,
}))

import {
  ViewRowSearchContext,
  ViewSearchSessionContext,
} from '@/components/canvas/search/session/ViewSearchSessionContext'
import type { ViewSearchSession } from '@/components/canvas/search/session/useViewSearchSessionController'
import { useBranchStore } from '@/store/branchStore'
import { useChangeNavigatorStore } from '@/store/changeNavigatorStore'
import { useSchemaStore } from '@/store/schema'
import { useStagedChangesStore } from '@/store/stagedChangesStore'
import { useChangesInsideStore, type InsideCounts } from '@/features/versioning/hooks/useChangesInside'
import { installJsdomLayout } from '@/test/canvasHarness'
import { stubSession } from '@/test/stubSearchSession'
import type { ViewLayerConfig } from '@/types/schema'

import { LayerColumn } from '../LayerColumn'
import type { HierarchyNode } from '../types'

const layer: ViewLayerConfig = { id: 'L1', name: 'Data', entityTypes: [], order: 0, color: '#4488ff' }

function node(id: string, children: HierarchyNode[] = []): HierarchyNode {
  return {
    id, urn: `urn:${id}`, typeId: 'dataset', name: id, data: { label: id, urn: `urn:${id}` },
    children, depth: 0, entityTypeOption: 'dataset', tags: [],
  }
}

const onToggle = vi.fn()

function renderColumn(nodes: HierarchyNode[], expanded: string[] = []) {
  installJsdomLayout()
  const session = stubSession({})
  render(
    <ViewSearchSessionContext.Provider value={session as ViewSearchSession}>
      <ViewRowSearchContext.Provider value={session.rowSearch}>
        <LayerColumn
          layer={layer} schema={null} selectedNodeId={null} expandedNodes={new Set(expanded)} searchResults={new Set()}
          onSelect={vi.fn()} onSelectRange={vi.fn()} onToggle={onToggle} onContextMenu={vi.fn()} onDoubleClick={vi.fn()}
          traceFocusId={null} traceNodes={new Set()} traceContextSet={new Set()} onRevealSearchHit={vi.fn()}
          overscan={200} nodes={nodes} isTracing={false}
        />
      </ViewRowSearchContext.Provider>
    </ViewSearchSessionContext.Provider>,
  )
}

const counted = (byName: Record<string, InsideCounts>, steppable = true) =>
  useChangesInsideStore.setState({ scope: 'ws|g|b', byName: new Map(Object.entries(byName)), steppable })
const row = (id: string) => document.getElementById(`layer-node-${id}`) as HTMLElement
const badge = () => screen.queryByRole('button', { name: /saved in orders/ })

beforeEach(() => {
  onToggle.mockReset()
  api.getChangeEntries.mockClear()
  useStagedChangesStore.setState({ changes: [], redoStack: [] })
  useSchemaStore.setState({ schema: { containmentEdgeTypes: ['CONTAINS'], entityTypes: [] } } as never)
  useBranchStore.setState({
    committedDiffHidden: false, activeChangeSet: null, workspaceId: 'ws', graphId: 'g', currentBranchId: 'b',
  } as never)
  useChangeNavigatorStore.setState({ active: false, source: null, index: 0, narrowed: false })
  useChangesInsideStore.setState({ scope: null, byName: new Map(), steppable: false })
})

describe('a folded row that holds saved changes', () => {
  it('says how many, in short, and marks the row', () => {
    counted({ 'urn:orders': [210_000, 100_000, 5_800] })
    renderColumn([node('orders', [node('col')]), node('plain', [node('x')])])
    expect(badge()).toHaveAccessibleName(/^315,800 changes saved in orders\. Click to step through them on the canvas\.$/)
    expect(badge()).toHaveTextContent('315.8K')
    expect(row('orders').className).toContain('border-l-emerald-500')
    expect(row('plain').className).not.toContain('border-l-emerald-500')
  })

  it('gives the split in a tip, not a title', async () => {
    counted({ 'urn:orders': [2, 1, 0] })
    renderColumn([node('orders', [node('col')])])
    expect(badge()).not.toHaveAttribute('title')
    fireEvent.mouseEnter(badge()!.parentElement!)
    fireEvent.focus(badge()!)
    expect(await screen.findByText('2 new')).toBeInTheDocument()
    expect(screen.getByText('1 edited')).toBeInTheDocument()
    expect(screen.queryByText(/removed/)).not.toBeInTheDocument()
  })

  it('steps through what it holds on the canvas — and only that', () => {
    counted({ 'urn:orders': [3, 0, 0] })
    renderColumn([node('orders', [node('col')])])
    fireEvent.click(badge()!)
    const nav = useChangeNavigatorStore.getState()
    expect(nav.active).toBe(true)
    expect(nav.narrowed).toBe(true)
    expect(api.getChangeEntries).toHaveBeenCalledWith(
      'ws', 'g', { branchId: 'b' }, expect.objectContaining({ under: 'urn:orders' }), { offset: 0 }, expect.any(Number))
    expect(onToggle).not.toHaveBeenCalled()
  })

  it('opens the row instead, when the draft is too large to list its changes', () => {
    counted({ 'urn:orders': [400_000, 0, 0] }, false)
    renderColumn([node('orders', [node('col')])])
    expect(badge()).toHaveAccessibleName(/Open it to follow where they are/)
    fireEvent.click(badge()!)
    expect(onToggle).toHaveBeenCalledWith('orders')
    expect(useChangeNavigatorStore.getState().active).toBe(false)
  })

  it('says nothing once opened: its children say it themselves', () => {
    counted({ 'urn:orders': [3, 0, 0] })
    renderColumn([node('orders', [node('col')])], ['orders'])
    expect(badge()).not.toBeInTheDocument()
  })

  it('says nothing where nothing is counted', () => {
    renderColumn([node('orders', [node('col')])])
    expect(badge()).not.toBeInTheDocument()
  })
})
