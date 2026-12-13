/**
 * CanvasVersioningBar on a draft past the tree's cap (the slim diff says how many it changes,
 * `tooLarge`; an older server refuses it with the same number):
 *   • its counts come from the change list's summary, shown as soon as it answers — never held up by
 *     the index the rings come from; until then it shows the total, and offers to publish it;
 *   • its rings come from the index, or — an index too large to list — from what the draft did to
 *     the nodes the canvas has loaded, asked again as the draft moves on, which says nothing of the
 *     new entities not loaded ("+N new" is not shown);
 *   • an overview under the bar says what the changes are — new / edited / removed, entities and
 *     relationships, the largest types — each opening the Changes list narrowed to it; while they
 *     are counted it says so, a count that failed says so, and Try again asks for the counts (and
 *     for the rings' index if that failed too); its reader can hide it.
 */
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { DiffTooLargeError, type ChangeListIndex } from '@/services/versioningApiService'
import { useCanvasStore } from '@/store/canvas'
import { useChangeNavigatorStore } from '@/store/changeNavigatorStore'
import type { ChangeSet } from '../../model/changeModel'

type Q = { data?: unknown; error?: unknown; isLoading?: boolean; isError?: boolean; isSuccess?: boolean; refetch?: () => void }
let summaryQ: Q
let indexQ: Q
let diffQ: Q
const panelProps = vi.fn()
const commitProps = vi.fn()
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
  useDiffVsMain: () => diffQ,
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
vi.mock('../CommitDialog', () => ({ CommitDialog: (p: unknown) => { commitProps(p); return null } }))
vi.mock('../PublishReceiptBanner', () => ({ PublishReceiptBanner: () => null }))
vi.mock('../DigestChip', () => ({ DigestChip: () => null }))
vi.mock('../DigestSheet', () => ({ DigestSheet: () => null }))
vi.mock('../ViewVersioningPanel', () => ({ ViewVersioningPanel: (p: unknown) => { panelProps(p); return null } }))
vi.mock('../ForkStrip', () => ({ ForkStrip: () => null }))
vi.mock('../ChangesPanel', () => ({
  ChangeCountChips: ({ changeSet }: { changeSet: ChangeSet }) =>
    <span data-testid="counts">{`${changeSet.counts.added}/${changeSet.counts.modified}/${changeSet.counts.removed}`}</span>,
}))

import { CanvasVersioningBar } from '../CanvasVersioningBar'

const counts = { added: 500_000, modified: 3, removed: 2 }
const summary = {
  counts, total: 500_005,
  entityCounts: { added: 400_000, modified: 3, removed: 2 }, edgeCounts: { added: 100_000, modified: 0, removed: 0 },
  impact: { Table: 300_000, Column: 90_000, Schema: 8_000, View: 1_500, Dashboard: 500, Other: 5 },
}
const truncated: ChangeListIndex = { origin: { branchId: 'br_1' }, entries: [], total: 500_005, truncated: true }
const lastRings = () => setActiveChangeSet.mock.calls.at(-1)?.[0] as ChangeSet

const lastPanel = () => panelProps.mock.calls.at(-1)?.[0] as { initialTab: string; changesFilter: unknown }
const overview = () => screen.getByRole('region', { name: 'What this draft changes' })
const bar = () => render(<CanvasVersioningBar workspaceId="ws1" dataSourceId="ds1" />)

beforeEach(() => {
  setActiveChangeSet.mockClear()
  visibleArgs.mockClear()
  panelProps.mockClear()
  commitProps.mockClear()
  useCanvasStore.setState({ createdRootsNotLoaded: 0 })
  localStorage.removeItem('nx-draft-overview-hidden')
  useChangeNavigatorStore.setState({ active: false, source: null, index: 0, canReveal: false })
  diffQ = { data: { added: [], removed: [], modified: [], tooLarge: { changed: 500_005, limit: 20_000 } },
    error: null, isLoading: false, isError: false }
  summaryQ = { data: summary, isLoading: false, isError: false, isSuccess: true, refetch: vi.fn() }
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

  it('shows the total and offers to publish it while the counts are made', () => {
    summaryQ = { data: undefined, isLoading: true, isError: false, refetch: vi.fn() }
    bar()
    expect(screen.getByText('500,005 changes')).toBeInTheDocument()
    expect(within(overview()).getByRole('status')).toHaveTextContent('500,005 changes · counting them by type… large drafts take a minute')
    fireEvent.click(screen.getByRole('button', { name: 'Publish' }))
    expect(commitProps).toHaveBeenLastCalledWith(expect.objectContaining({ changedTotal: 500_005 }))
  })

  it('takes the total from an older server’s refusal', () => {
    diffQ = { data: undefined, error: new DiffTooLargeError(500_000, 20_000), isLoading: false, isError: true }
    summaryQ = { data: undefined, isLoading: true, isError: false, refetch: vi.fn() }
    bar()
    expect(screen.getByText('500,000 changes')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Publish' })).toBeInTheDocument()
  })

  it('says what the changes are, each line opening the list narrowed to it', () => {
    bar()
    const card = within(overview())
    expect(card.getByText('Too many changes to draw at once')).toBeInTheDocument()
    expect(card.getByText('The canvas draws what’s in view; every change is in the list.')).toBeInTheDocument()
    expect(card.getByText('500,005 changes')).toBeInTheDocument()
    // The largest four types, then how many more.
    expect(card.getByText('· 2 more types')).toBeInTheDocument()
    expect(card.queryByText('Dashboard', { exact: false })).not.toBeInTheDocument()

    fireEvent.click(card.getByRole('button', { name: 'Show the 300,000 changed Tables' }))
    expect(lastPanel()).toMatchObject({ initialTab: 'changes', changesFilter: { kind: 'node', type: 'Table' } })
    fireEvent.click(card.getByRole('button', { name: 'Show the 100,000 changed relationships' }))
    expect(lastPanel().changesFilter).toEqual({ kind: 'edge' })
    fireEvent.click(card.getByRole('button', { name: 'Show the 2 removed entities' }))
    expect(lastPanel().changesFilter).toEqual({ kind: 'node', statuses: ['removed'] })
    fireEvent.click(card.getByRole('button', { name: 'Show the 500,000 additions' }))
    expect(lastPanel().changesFilter).toEqual({ statuses: ['added'] })
    fireEvent.click(card.getByRole('button', { name: 'Open the list' }))
    expect(lastPanel().changesFilter).toBeNull()
  })

  it('says when it could not count, and Try again asks for the counts and the failed index', () => {
    summaryQ = { data: undefined, isLoading: false, isError: true, refetch: vi.fn() }
    indexQ = { data: undefined, isLoading: false, isError: true, refetch: vi.fn() }
    bar()
    const card = within(overview())
    expect(card.getByText(/Couldn’t break these 500,005 changes down by type/)).toBeInTheDocument()
    fireEvent.click(card.getByRole('button', { name: 'Try again' }))
    expect(summaryQ.refetch).toHaveBeenCalled()
    expect(indexQ.refetch).toHaveBeenCalled()
  })

  it('can be hidden', () => {
    bar()
    fireEvent.click(within(overview()).getByRole('button', { name: 'Hide this overview' }))
    expect(screen.queryByRole('region', { name: 'What this draft changes' })).not.toBeInTheDocument()
    expect(screen.getByTestId('counts')).toBeInTheDocument()
  })

  it('stays hidden for this draft when the canvas opens again, until shown from the bar', () => {
    const first = bar()
    fireEvent.click(within(overview()).getByRole('button', { name: 'Hide this overview' }))
    first.unmount()
    bar()
    expect(screen.queryByRole('region', { name: 'What this draft changes' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Show the overview' }))
    expect(overview()).toBeInTheDocument()
    expect(JSON.parse(localStorage.getItem('nx-draft-overview-hidden') ?? '[]')).toEqual([])
  })

  it('steps through the draft’s changes on a canvas that can show each one', () => {
    act(() => { useChangeNavigatorStore.setState({ canReveal: true }) })
    bar()
    fireEvent.click(within(overview()).getByRole('button', { name: /Step through/ }))
    const nav = useChangeNavigatorStore.getState()
    expect(nav.active).toBe(true)
    expect(nav.scope).toBe('saved')
  })

  it('offers no step-through where the canvas can’t show each change', () => {
    bar()
    expect(within(overview()).queryByRole('button', { name: /Step through/ })).not.toBeInTheDocument()
  })

  it('counts no new entities it did not load when it asks about the loaded ones alone', () => {
    act(() => { useCanvasStore.setState({ createdRootsNotLoaded: 7 }) })
    const { unmount } = bar()
    expect(screen.queryByRole('button', { name: '+7 new' })).not.toBeInTheDocument()
    unmount()
    // An index that lists the draft does count them.
    indexQ = { data: { origin: { branchId: 'br_1' }, entries: [['n1', 'n', 'a', 'Table']], total: 1, truncated: false },
      isLoading: false, isError: false, refetch: vi.fn() }
    bar()
    expect(screen.getByRole('button', { name: '+7 new' })).toBeInTheDocument()
  })
})
