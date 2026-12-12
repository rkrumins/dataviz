/**
 * CanvasVersioningBar on a draft past the tree's cap (the slim diff refused):
 *   • its counts come from the change list's summary, shown as soon as it answers — never held up by
 *     the index the rings come from;
 *   • its rings come from the index, or — an index too large to list — from what the draft did to
 *     the nodes the canvas has loaded, asked again as the draft moves on;
 *   • while it counts it says a large draft takes a minute; a count that failed says so, and Try
 *     again asks for the counts (and for the rings' index if that failed too).
 */
import { fireEvent, render, screen } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { DiffTooLargeError, type ChangeListIndex } from '@/services/versioningApiService'
import type { ChangeSet } from '../../model/changeModel'

type Q = { data?: unknown; isLoading?: boolean; isError?: boolean; refetch?: () => void }
let summaryQ: Q
let indexQ: Q
let visible: ChangeListIndex | null
const visibleArgs = vi.fn()

vi.mock('@/components/ui/notifications', () => ({ useAppNotifications: () => ({ notify: vi.fn() }) }))
vi.mock('@/store/auth', () => ({
  usePermission: () => true,
  useAuthStore: (sel: (s: unknown) => unknown) => sel({ user: { id: 'ana' } }),
}))
vi.mock('@/hooks/useDataSourceProviderMap', () => ({ useDataSourceProviderMap: () => ({ resolve: () => undefined }) }))
vi.mock('@/store/schema', () => ({ useActiveView: () => ({ id: 'v1', name: 'View' }) }))
const setActiveChangeSet = vi.fn()
const branchState: Record<string, unknown> = {
  committedDiffHidden: false, setCommittedDiffHidden: vi.fn(), setActiveChangeSet, switchToMain: vi.fn(),
  openRevision: vi.fn(), setHighlight: vi.fn(), viewId: null, activeChangeSet: null,
}
vi.mock('@/store/branchStore', () => ({
  useBranchStore: (sel: (s: unknown) => unknown) => sel(branchState),
  useEffectiveBranchId: () => 'br_1',
  useEffectiveRevision: () => null,
  useRevisionHighlight: () => null,
}))
vi.mock('../../hooks/useRevisionDeepLink', () => ({ useRevisionDeepLink: () => {} }))
vi.mock('@/store/stagedChangesStore', () => ({ useStagedChangeCount: () => 0 }))
vi.mock('../../hooks/useVersioning', () => ({
  useResolveGraph: () => ({ data: { graphId: 'g1', mainHeadCommitSeq: 5, kind: 'bootstrap' }, isLoading: false }),
  useBranches: () => ({ data: [{ branchId: 'br_1', kind: 'draft', status: 'open', name: 'Import', owner: 'ana' }], isFetching: false }),
  useBranchFreshness: () => ({ data: { behind: false, status: 'open', headCommitSeq: 42 }, error: null }),
  useBranch: () => ({ data: undefined }),
  useRefreshDraftFromOthers: () => vi.fn(),
  useDiffVsMain: () => ({ data: undefined, error: new DiffTooLargeError(500_000, 20_000), isLoading: false, isError: true }),
  useChangeIndex: (_ws: string, _g: string, origin: unknown) => (origin ? indexQ : { data: undefined }),
  useChangeSummary: (_ws: string, _g: string, origin: unknown) => (origin ? summaryQ : { data: undefined }),
  useBranchViewChanges: () => ({ data: undefined }),
  useAbandonDraft: () => ({ mutate: vi.fn(), isPending: false }),
}))
vi.mock('../../hooks/useVisibleChangeStatuses', () => ({
  useVisibleChangeStatuses: (...args: unknown[]) => { visibleArgs(...args); return visible },
}))
vi.mock('../../hooks/useActiveBranchGuard', () => ({ useActiveBranchGuard: () => {} }))
vi.mock('../../model/useBootstrapWatch', () => ({
  useBootstrapWatch: () => ({ showReport: false, showProgress: false, job: null, dismissReport: () => {} }),
}))
vi.mock('../AggregationSyncChip', () => ({ AggregationSyncChip: () => null }))
vi.mock('../BootstrapProgress', () => ({ BootstrapProgress: () => null }))
vi.mock('../EnableVersioningFlow', () => ({ EnableVersioningFlow: () => null }))
vi.mock('../BranchSwitcher', () => ({ BranchSwitcher: () => null }))
vi.mock('../PullBeforeMergeBanner', () => ({ PullBeforeMergeBanner: () => null }))
vi.mock('../ReadRouteChip', () => ({ ReadRouteChip: () => null }))
vi.mock('../RefreshingBadge', () => ({ RefreshingBadge: () => null }))
vi.mock('../CommitDialog', () => ({ CommitDialog: () => null }))
vi.mock('../PublishReceiptBanner', () => ({ PublishReceiptBanner: () => null }))
vi.mock('../DigestChip', () => ({ DigestChip: () => null }))
vi.mock('../DigestSheet', () => ({ DigestSheet: () => null }))
vi.mock('../ViewVersioningPanel', () => ({ ViewVersioningPanel: () => null }))
vi.mock('../ForkStrip', () => ({ ForkStrip: () => null }))
vi.mock('../ChangesPanel', () => ({
  ChangeCountChips: ({ changeSet }: { changeSet: ChangeSet }) =>
    <span data-testid="counts">{`${changeSet.counts.added}/${changeSet.counts.modified}/${changeSet.counts.removed}`}</span>,
}))

import { CanvasVersioningBar } from '../CanvasVersioningBar'

const counts = { added: 500_000, modified: 3, removed: 2 }
const summary = { counts }
const truncated: ChangeListIndex = { origin: { branchId: 'br_1' }, entries: [], total: 500_005, truncated: true }
const lastRings = () => setActiveChangeSet.mock.calls.at(-1)?.[0] as ChangeSet

beforeEach(() => {
  setActiveChangeSet.mockClear()
  visibleArgs.mockClear()
  summaryQ = { data: summary, isLoading: false, isError: false, refetch: vi.fn() }
  indexQ = { data: truncated, isLoading: false, isError: false, refetch: vi.fn() }
  visible = { origin: { branchId: 'br_1' }, entries: [['n7', 'n', 'a', 'Table', 'urn:t:7']], total: 1, truncated: true }
})

describe('CanvasVersioningBar on a draft too large for the tree', () => {
  it('counts from the summary and rings the loaded nodes the draft changed', () => {
    render(<CanvasVersioningBar workspaceId="ws1" dataSourceId="ds1" />)
    expect(screen.getByTestId('counts')).toHaveTextContent('500000/3/2')
    expect(lastRings().counts).toEqual(counts)
    expect([...lastRings().byEntityId.keys()]).toEqual(['urn:t:7'])
    // Wanted once the index says it is too large to list, and asked again as the draft moves on.
    expect(visibleArgs).toHaveBeenLastCalledWith('ws1', 'g1', 'br_1', { enabled: true, version: 42 })
  })

  it('shows the counts while the rings’ index is still on its way', () => {
    indexQ = { data: undefined, isLoading: true, isError: false, refetch: vi.fn() }
    render(<CanvasVersioningBar workspaceId="ws1" dataSourceId="ds1" />)
    expect(screen.getByTestId('counts')).toHaveTextContent('500000/3/2')
    expect(lastRings().changes).toEqual([])
    expect(visibleArgs).toHaveBeenLastCalledWith('ws1', 'g1', 'br_1', { enabled: false, version: 42 })
  })

  it('rings from the index when it lists the draft, counting its entries', () => {
    indexQ = { data: { origin: { branchId: 'br_1' }, entries: [['n1', 'n', 'm', 'Table']], total: 1, truncated: false },
      isLoading: false, isError: false, refetch: vi.fn() }
    render(<CanvasVersioningBar workspaceId="ws1" dataSourceId="ds1" />)
    expect(lastRings().counts).toEqual({ added: 0, modified: 1, removed: 0 })
    expect([...lastRings().byEntityId.keys()]).toEqual(['n1'])
  })

  it('says a large draft takes a minute while it counts', () => {
    summaryQ = { data: undefined, isLoading: true, isError: false, refetch: vi.fn() }
    render(<CanvasVersioningBar workspaceId="ws1" dataSourceId="ds1" />)
    expect(screen.getByText('Counting changes… large drafts take a minute')).toBeInTheDocument()
  })

  it('says when it could not count, and Try again asks for the counts and the failed index', () => {
    summaryQ = { data: undefined, isLoading: false, isError: true, refetch: vi.fn() }
    indexQ = { data: undefined, isLoading: false, isError: true, refetch: vi.fn() }
    render(<CanvasVersioningBar workspaceId="ws1" dataSourceId="ds1" />)
    fireEvent.click(screen.getByRole('button', { name: /Couldn’t count the changes/ }))
    expect(summaryQ.refetch).toHaveBeenCalled()
    expect(indexQ.refetch).toHaveBeenCalled()
  })
})
