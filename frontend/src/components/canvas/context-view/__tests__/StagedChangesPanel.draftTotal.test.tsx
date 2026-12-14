/**
 * Review & Save on a large draft: its total is known at once, its breakdown by type only once the
 * server has counted it (up to a minute at 500,000 changes, or never if that count fails). With
 * nothing new staged, the panel shows what the draft holds by its total and offers to publish it —
 * instead of "Nothing pending" while the breakdown is being counted.
 */
import { act, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('@/features/versioning/hooks/useVersioning', () => ({
  useChangeSummary: () => ({ data: undefined, isLoading: true, isFetching: true }),
  useDataSourceDraftsPolicy: () => ({ data: undefined }),
  useDraftChangedTotal: () => ({ total: 515_800, isFetching: false }),
  usePublishBranch: () => ({ mutate: vi.fn(), isPending: false }),
  useOpenMergeRequest: () => ({ mutate: vi.fn(), isPending: false }),
  useLivePrForBranch: () => ({ livePr: undefined, pending: false }),
  useBranchViewChanges: () => ({ data: undefined, isLoading: false }),
}))
vi.mock('@/features/versioning/hooks/useActiveDraftAccess', () => ({
  useActiveDraftAccess: () => ({ draft: null, canWrite: true, canManage: true, canPublish: true }),
}))
vi.mock('@/features/versioning/components/ChangeList', () => ({
  ChangeList: () => <div>the draft’s change list</div>,
}))

import { StagedChangesPanel } from '../StagedChangesPanel'
import { useStagedChangesStore } from '@/store/stagedChangesStore'
import { useBranchStore } from '@/store/branchStore'

function openPanel(draftTotal?: number) {
  render(
    <MemoryRouter>
      <StagedChangesPanel onConfirm={async () => true} wsId="ws1" graphId="g1" dataSourceId="ds1" viewId="v1"
        draftTotal={draftTotal} />
    </MemoryRouter>,
  )
  act(() => useStagedChangesStore.getState().openReviewPanel())
}

beforeEach(() => {
  useStagedChangesStore.setState({
    changes: [], past: [], redoStack: [], isReviewPanelOpen: false, reviewIntent: null, applyStatus: 'idle', lastApplyResult: null,
  } as never)
  // The breakdown by type is still being counted: no change set yet.
  useBranchStore.setState({ currentBranchId: 'br1', activeChangeSet: null } as never)
})

describe('Review & Save — a draft known by its total', () => {
  it('shows what the draft holds by its total, its list, and offers to publish it', () => {
    openPanel(515_800)
    expect(screen.getByText('Nothing new to save — here’s what this draft already holds.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Already saved on this draft/ })).toHaveTextContent('515,800 changes')
    expect(screen.getByText('the draft’s change list')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Publish this draft…/ })).toBeInTheDocument()
  })

  it('with nothing on the draft, says nothing is pending and offers no publish', () => {
    openPanel(0)
    expect(screen.getByText(/Nothing pending/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Publish this draft…/ })).not.toBeInTheDocument()
  })
})
