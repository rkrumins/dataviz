/**
 * DataSourceVersioningTab — the data source's versioning hub shows where its versioned graph lives
 * (ProjectionHealthCard) once version control is on, with Rebuild and Check sync for managers only.
 * It counts only drafts still in play, and a failed lookup is an error, not "version control is off".
 * It reads the open and publishing drafts; merged and abandoned ones only once its Archived tab opens.
 * With version control off, Enable is offered only for a data source whose graph can be copied into
 * version history (FalkorDB): the server refuses the rest with 422 `provider_unsupported`.
 * Its Merge requests section reads the data source's open PRs, the inbox's read, so an older open PR
 * is not hidden behind newer merged or closed ones.
 * Its Forks section lists the graph's forks, those in the trash included, with Delete and Restore for
 * managers; a fork whose purge is queued can no longer be restored. Each live fork shows its label,
 * who made it and when, and how far it is from this graph (and when an update is recommended); it
 * opens its own data source, and offers Update from parent (publishers) and Propose to parent. A
 * manager forks the graph from the section's header. With forks turned off the section says so, and
 * offers neither Fork, Update from parent nor Propose to parent; forks stay readable, and go to the
 * trash and back. On a fork's own tab, the fork strip sits at the top.
 * Its header says when editing is paused, and someone who both publishes and manages pauses or
 * resumes it, naming the revision they saw.
 * Its Settings section summarises the graph's settings and opens all of them in the graph's
 * settings drawer (GraphSettingsSummary has its own spec); it replaces the separate drafts-and-
 * reviews and imports blocks, which are no longer on the tab.
 * Its header says what changed since you last looked (DigestChip), which opens the list of it
 * (DigestSheet), with no comparison here: there is no canvas. A watcher's notification opens the tab
 * with the list showing (`whatsnew=1`), and closing it takes that off the address.
 * Its recent history says, of each published revision, the draft it came from when its message
 * doesn't already, and what that draft says of itself (a promotion's origin), a note its two lines
 * cut off opening in full.
 * The data hooks are stubbed; the cards themselves have their own specs.
 */
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { describe, it, expect, vi, beforeEach } from 'vitest'

let canManage = true
let canPublish = true
let forksOn = true
let resolved: Record<string, unknown> | undefined
let resolveError: Error | null
let branches: Array<Record<string, unknown>>
let archived: Array<Record<string, unknown>>
const useBranches = vi.fn((_ws?: string, gid?: string | null, _view?: string | null, status?: string[]) =>
  ({ data: !gid ? undefined : status ? archived : branches, isLoading: false }))
let providerType: string | undefined
let openPrs: Array<Record<string, unknown>>
let forks: Array<Record<string, unknown>>
const refetch = vi.fn()
const refetchForks = vi.fn()
const deleteFork = vi.fn()
const restoreFork = vi.fn()
const useDataSourcePullRequests = vi.fn((..._args: unknown[]) => ({ data: openPrs, isLoading: false }))
const freezeMutate = vi.fn()
let freezeError: Error | null
let commitLog: { commits: Array<Record<string, unknown>>; userNames?: Record<string, string>; apiKeyNames?: Record<string, string> }

vi.mock('@/store/auth', () => ({
  usePermission: (p: string) => (p.endsWith(':publish') ? canPublish : canManage),
}))
vi.mock('@/store/features', () => ({ useFeature: (key: string) => (key === 'forksEnabled' ? forksOn : true) }))
vi.mock('../ForkDialog', () => ({
  ForkDialog: ({ open, graphId }: { open: boolean; graphId: string }) =>
    open ? <div data-testid="fork-dialog" data-graph={graphId} /> : null,
}))
vi.mock('../UpdateFromParentButton', () => ({
  UpdateFromParentButton: ({ forkGraphId }: { forkGraphId: string }) =>
    <button data-fork={forkGraphId}>Update from parent</button>,
}))
vi.mock('../ProposeToParentButton', () => ({
  ProposeToParentButton: ({ forkGraphId, parentDataSourceId, behind }: {
    forkGraphId: string; parentDataSourceId: string; behind: number
  }) => <button data-fork={forkGraphId} data-parent={parentDataSourceId} data-behind={behind}>Propose to parent</button>,
}))
vi.mock('../ForkStrip', () => ({
  ForkStrip: ({ dataSourceId, variant }: { dataSourceId: string; variant: string }) =>
    <div data-testid="fork-strip" data-source={dataSourceId} data-variant={variant} />,
}))
vi.mock('@/hooks/useDataSourceProviderMap', () => ({
  useDataSourceProviderMap: () => ({
    resolve: () => (providerType ? { providerType } : undefined),
  }),
}))
vi.mock('../../hooks/useVersioning', () => ({
  useResolveGraph: () => ({
    data: resolved, isLoading: false, isError: !!resolveError, error: resolveError, refetch,
  }),
  useBranches: (...args: [string, string | null, string | null, string[]]) => useBranches(...args),
  useCommitLog: () => ({ data: commitLog }),
  useDataSourcePullRequests: (...args: unknown[]) => useDataSourcePullRequests(...args),
  useForks: () => ({ data: forks, refetch: refetchForks }),
  useSetGraphFrozen: () => ({ mutate: freezeMutate, isPending: false, error: freezeError }),
}))
vi.mock('@/services/versioningApiService', async (importOriginal) => ({
  ...await importOriginal<typeof import('@/services/versioningApiService')>(),
  deleteFork: (...args: unknown[]) => deleteFork(...args),
  restoreFork: (...args: unknown[]) => restoreFork(...args),
}))
vi.mock('../../model/useBootstrapWatch', () => ({
  useBootstrapWatch: () => ({ showReport: false, showProgress: false, job: null, dismissReport: () => {} }),
}))
vi.mock('../EnableVersioningFlow', () => ({ EnableVersioningFlow: () => null }))
vi.mock('../BootstrapProgress', () => ({ BootstrapProgress: () => null }))
vi.mock('@/features/reviews/components/PrListRow', () => ({
  PrListRow: ({ pr }: { pr: { title: string } }) => <div>{pr.title}</div>,
}))
vi.mock('@/features/reviews/components/PrDetailDrawer', () => ({ PrDetailDrawer: () => null }))
vi.mock('../GraphSettingsSummary', () => ({
  GraphSettingsSummary: ({ wsId, graphId, label }: { wsId: string; graphId: string; label?: string }) =>
    <div data-testid="settings-summary" data-ws={wsId} data-graph={graphId} data-label={label ?? ''} />,
}))
vi.mock('../DigestChip', () => ({
  DigestChip: ({ graphId, onOpen }: { graphId: string; onOpen: () => void }) =>
    <button type="button" data-graph={graphId} onClick={onOpen}>3 new versions since your last visit</button>,
}))
vi.mock('../DigestSheet', () => ({
  DigestSheet: ({ open, graphId, mainBranchId, onOpenChange, onCompare }: {
    open: boolean; graphId: string; mainBranchId: string | null
    onOpenChange: (open: boolean) => void; onCompare?: unknown
  }) => open ? (
    <div role="dialog" aria-label="Since your last visit" data-graph={graphId} data-main={mainBranchId ?? ''}
      data-compare={String(!!onCompare)}>
      <button type="button" onClick={() => onOpenChange(false)}>Close</button>
    </div>
  ) : null,
}))
vi.mock('../ProjectionHealthCard', () => ({
  ProjectionHealthCard: ({ graphId, showActions, dataSourceId }: {
    graphId: string; showActions?: boolean; dataSourceId?: string
  }) =>
    <div data-testid="projection-health-card" data-graph={graphId} data-actions={String(!!showActions)}
      data-source={dataSourceId ?? ''} />,
}))

import { DataSourceVersioningTab } from '../DataSourceVersioningTab'
import { PullRequestExistsError } from '@/services/versioningApiService'

function Where() {
  const loc = useLocation()
  return <span data-testid="where">{loc.pathname}{loc.search}</span>
}

const renderTab = (dataSourceId = 'ds1') =>
  render(
    <MemoryRouter initialEntries={['/workspaces/ws1?ds=ds1&dstab=versioning']}>
      <DataSourceVersioningTab wsId="ws1" dataSourceId={dataSourceId} label="Sales" />
      <Where />
    </MemoryRouter>,
  )

beforeEach(() => {
  canManage = true
  canPublish = true
  forksOn = true
  resolved = { graphId: 'g1', mainBranchId: 'b_main', mainHeadCommitSeq: 5, kind: 'bootstrap' }
  resolveError = null
  branches = []
  archived = []
  useBranches.mockClear()
  providerType = undefined
  openPrs = []
  forks = []
  refetch.mockReset()
  refetchForks.mockReset()
  deleteFork.mockReset().mockResolvedValue(undefined)
  restoreFork.mockReset().mockResolvedValue(undefined)
  useDataSourcePullRequests.mockClear()
  freezeMutate.mockReset()
  freezeError = null
  commitLog = { commits: [] }
})

describe('DataSourceVersioningTab — projection health', () => {
  it('shows a manager where the graph lives, with Rebuild and Check sync', () => {
    renderTab()
    const card = screen.getByTestId('projection-health-card')
    expect(card).toHaveAttribute('data-graph', 'g1')
    expect(card).toHaveAttribute('data-actions', 'true')
  })

  it('shows everyone else the same card read-only', () => {
    canManage = false
    renderTab()
    expect(screen.getByTestId('projection-health-card')).toHaveAttribute('data-actions', 'false')
  })

  it('lets a publisher bring changes made outside version control into history', () => {
    renderTab()
    expect(screen.getByTestId('projection-health-card')).toHaveAttribute('data-source', 'ds1')
    cleanup()
    canPublish = false
    renderTab()
    expect(screen.getByTestId('projection-health-card')).toHaveAttribute('data-source', '')
  })

  it('shows no card while version control is off', () => {
    resolved = undefined
    renderTab()
    expect(screen.getByText('Version control is off')).toBeInTheDocument()
    expect(screen.queryByTestId('projection-health-card')).not.toBeInTheDocument()
  })
})

describe('DataSourceVersioningTab — status header', () => {
  const branch = (id: string, kind: string, status: string) =>
    ({ branchId: id, kind, status, createdAt: '', updatedAt: '' })

  it('counts open and publishing drafts, not merged or abandoned ones', () => {
    branches = [
      branch('b_main', 'main', 'open'),
      branch('d1', 'draft', 'open'),
      branch('d2', 'draft', 'publishing'),
      branch('d3', 'draft', 'merged'),
      branch('d4', 'draft', 'abandoned'),
    ]
    renderTab()
    expect(screen.getByText(/main at commit #5 · 2 open drafts/)).toBeInTheDocument()
  })
})

describe('DataSourceVersioningTab — paused editing', () => {
  it('says editing is paused, and a publisher resumes it at the revision they saw', () => {
    resolved = { ...resolved, lifecycleState: 'frozen', lifecycleRev: 1 }
    renderTab()
    expect(screen.getByText('Editing is paused')).toBeInTheDocument()
    expect(screen.queryByText('Version control is on')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Resume editing' }))
    expect(freezeMutate).toHaveBeenCalledWith({ graphId: 'g1', frozen: false, expectedRev: 1 })
  })

  it('lets a publisher pause a live graph', () => {
    renderTab()
    expect(screen.getByText('Version control is on')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Pause editing' }))
    expect(freezeMutate).toHaveBeenCalledWith({ graphId: 'g1', frozen: true, expectedRev: 0 })
  })

  it('lets the graph\'s Playground maker pause it without publish: the server says so on main', () => {
    canPublish = false
    branches = [{ branchId: 'b_main', kind: 'main', status: 'open', createdAt: '', updatedAt: '',
      access: { canRead: true, canWrite: false, canManage: false, canPublish: true } }]
    renderTab()
    fireEvent.click(screen.getByRole('button', { name: 'Pause editing' }))
    expect(freezeMutate).toHaveBeenCalledWith({ graphId: 'g1', frozen: true, expectedRev: 0 })
  })

  it('shows a manager who cannot publish that editing is paused, with no button', () => {
    canPublish = false
    resolved = { ...resolved, lifecycleState: 'frozen', lifecycleRev: 1 }
    renderTab()
    expect(screen.getByText('Editing is paused')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /editing/i })).toBeNull()
  })

  it('says why a pause was refused', () => {
    freezeError = new Error('the lifecycle has changed since you loaded it; reload and try again')
    renderTab()
    expect(screen.getByRole('alert')).toHaveTextContent('the lifecycle has changed since you loaded it')
  })
})

describe('DataSourceVersioningTab — branches', () => {
  const branch = (id: string, name: string, status: string) =>
    ({ branchId: id, kind: 'draft', name, status, createdAt: '', updatedAt: '' })

  it('reads only the drafts in play, and the archived ones only when that tab opens', () => {
    branches = [branch('d1', 'Live work', 'open')]
    archived = [branch('d3', 'Shipped', 'merged')]
    renderTab()
    expect(useBranches.mock.calls.every(([, gid, , status]) => !status || !gid)).toBe(true)
    expect(screen.getByText('Live work')).toBeInTheDocument()
    expect(screen.queryByText('Shipped')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Archived' }))
    expect(useBranches).toHaveBeenLastCalledWith('ws1', 'g1', undefined, ['merged', 'abandoned'])
    expect(screen.getByText('Shipped')).toBeInTheDocument()
    expect(screen.queryByText('Live work')).not.toBeInTheDocument()
  })
})

describe('DataSourceVersioningTab — merge requests', () => {
  it('lists the data source\'s open PRs from the open read, not the latest page of every status', () => {
    openPrs = [{ prId: 'pr_old', status: 'mergeable', title: 'Old fix', createdAt: '2025-01-01T00:00:00Z' }]
    renderTab()
    expect(screen.getByText('Old fix')).toBeInTheDocument()
    expect(screen.queryByText('No open merge requests.')).not.toBeInTheDocument()
    expect(useDataSourcePullRequests).toHaveBeenCalledWith('ws1', 'ds1', 'open', true)
  })
})

describe('DataSourceVersioningTab — resolve errors', () => {
  it('shows a failed lookup as an error with Retry, not as "version control is off"', () => {
    resolved = undefined
    resolveError = new Error('Internal Server Error')
    renderTab()
    expect(screen.getByRole('alert')).toHaveTextContent('Could not check version control')
    expect(screen.queryByText('Version control is off')).not.toBeInTheDocument()
    expect(screen.queryByText('Enable version control')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /retry/i }))
    expect(refetch).toHaveBeenCalled()
  })

  it('still offers Enable when the lookup says there is no versioned graph (404)', () => {
    resolved = undefined
    resolveError = new Error('no versioned graph for data source')
    renderTab()
    expect(screen.getByText('Version control is off')).toBeInTheDocument()
    expect(screen.getByText('Enable version control')).toBeInTheDocument()
  })
})

describe('DataSourceVersioningTab — Enable', () => {
  beforeEach(() => { resolved = undefined })

  it('is offered for a FalkorDB data source', () => {
    providerType = 'falkordb'
    renderTab()
    expect(screen.getByRole('button', { name: /enable version control/i })).toBeTruthy()
  })

  it('is offered when the provider is unknown to this viewer', () => {
    renderTab()
    expect(screen.getByRole('button', { name: /enable version control/i })).toBeTruthy()
  })

  it('is not offered for a provider whose graph cannot be copied', () => {
    providerType = 'neo4j'
    renderTab()
    expect(screen.queryByRole('button', { name: /enable version control/i })).toBeNull()
    expect(screen.getByText(/only FalkorDB data sources can be versioned/i)).toBeTruthy()
  })
})

describe('DataSourceVersioningTab — forks', () => {
  const fork = (id: string, extra: Record<string, unknown> = {}) => ({
    graphId: id, workspaceId: 'ws1', kind: 'fork', forkParentGraphId: 'g1', forkBaseCommitSeq: 3,
    mainHeadCommitSeq: 4, createdBy: 'u1', createdAt: '2026-10-01T00:00:00Z', purging: false,
    userNames: { u1: 'Ada', u2: 'Bo' }, dataSourceId: `dsfork_${id}`, label: `Sales · ${id}`,
    ahead: 4, behind: 2, updateRecommended: false, readsFrom: 'overlay', countsCapped: false, ...extra,
  })
  const trashed = (id: string, extra: Record<string, unknown> = {}) => fork(id, {
    deletedAt: '2026-10-10T00:00:00Z', deletedBy: 'u2', purgeAfter: '2026-11-09T00:00:00Z',
    ahead: null, behind: null, updateRecommended: null, readsFrom: null, countsCapped: null, ...extra,
  })
  const rowOf = (label: string) => screen.getByText(label).closest('[data-fork-row]') as HTMLElement

  it('shows a manager live and trashed forks, and moves a live one to the trash on confirm', async () => {
    forks = [fork('f1'), trashed('f2')]
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    renderTab()
    expect(screen.getByText('Forks')).toBeInTheDocument()
    expect(screen.getByText('Sales · f1')).toBeInTheDocument()
    expect(screen.getByText(/Deleted by Bo · restorable until/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }))
    expect(window.confirm).toHaveBeenCalled()
    await waitFor(() => expect(refetchForks).toHaveBeenCalled())
    expect(deleteFork).toHaveBeenCalledWith('ws1', 'f1')
  })

  it('shows each fork by its label, who made it and when, and how far it is from this graph', () => {
    forks = [fork('f1')]
    renderTab()
    const row = rowOf('Sales · f1')
    expect(within(row).getByText(/by Ada/)).toBeInTheDocument()
    expect(within(row).getByText('4 ahead · 2 behind')).toBeInTheDocument()
    expect(within(row).queryByText('f1')).toBeNull()
  })

  it('marks a count that stopped at the ceiling', () => {
    forks = [fork('f1', { ahead: 3, behind: 200000, countsCapped: true })]
    renderTab()
    expect(screen.getByText('3 ahead · 200,000+ behind')).toBeInTheDocument()
  })

  it('says when an update from parent is recommended, and why', () => {
    forks = [fork('f1', { updateRecommended: true }), fork('f2', { updateRecommended: true, readsFrom: 'postgres' })]
    renderTab()
    expect(within(rowOf('Sales · f1')).getByText(/Update recommended: its parent has changed a lot/)).toBeInTheDocument()
    expect(within(rowOf('Sales · f2')).getByText(/Update recommended: it is too far from its parent to read quickly/)).toBeInTheDocument()
  })

  it('opens a fork’s own data source, on its version control', () => {
    forks = [fork('f1')]
    renderTab()
    fireEvent.click(within(rowOf('Sales · f1')).getByRole('button', { name: 'Open' }))
    expect(screen.getByTestId('where')).toHaveTextContent('/workspaces/ws1?ds=dsfork_f1&dstab=versioning')
  })

  it('offers Update from parent to a publisher, and Propose to parent with how far behind it is', () => {
    forks = [fork('f1'), trashed('f2')]
    renderTab()
    const row = rowOf('Sales · f1')
    expect(within(row).getByRole('button', { name: 'Update from parent' })).toHaveAttribute('data-fork', 'f1')
    expect(within(row).getByRole('button', { name: 'Propose to parent' })).toHaveAttribute('data-behind', '2')
    expect(within(row).getByRole('button', { name: 'Propose to parent' })).toHaveAttribute('data-parent', 'ds1')
    // A fork in the trash takes nothing and proposes nothing.
    expect(screen.getAllByRole('button', { name: 'Update from parent' })).toHaveLength(1)
    expect(screen.getAllByRole('button', { name: 'Open' })).toHaveLength(1)
    cleanup()
    canPublish = false
    renderTab()
    expect(screen.queryByRole('button', { name: 'Update from parent' })).toBeNull()
    expect(screen.getByRole('button', { name: 'Propose to parent' })).toBeInTheDocument()
  })

  it('offers Update from parent where the server says the reader may advance that fork', () => {
    canPublish = false                                  // e.g. the fork's Playground maker
    forks = [fork('f1', { canPublish: true }), fork('f2', { canPublish: false })]
    renderTab()
    expect(within(rowOf('Sales · f1')).getByRole('button', { name: 'Update from parent' })).toBeInTheDocument()
    expect(within(rowOf('Sales · f2')).queryByRole('button', { name: 'Update from parent' })).toBeNull()
  })

  it('lets a manager fork the graph, from the section’s header', () => {
    renderTab()
    expect(screen.getByText('No forks yet.', { exact: false })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Fork' }))
    expect(screen.getByTestId('fork-dialog')).toHaveAttribute('data-graph', 'g1')
  })

  it('says forks are turned off, and offers no Fork, Update from parent or Propose to parent', () => {
    forksOn = false
    forks = [fork('f1', { updateRecommended: true }), trashed('f2')]
    renderTab()
    expect(screen.getByText(/Forks are turned off for this deployment/)).toBeInTheDocument()
    expect(screen.getByText(/Admin → Features/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Fork' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Update from parent' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Propose to parent' })).toBeNull()
    expect(screen.queryByText(/Update recommended/)).toBeNull()
    // Reading a fork, and the trash, keep working.
    expect(within(rowOf('Sales · f1')).getByText('4 ahead · 2 behind')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Open' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Delete' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Restore' })).toBeInTheDocument()
  })

  it('puts the fork strip at the top of a fork’s own tab', () => {
    renderTab('dsfork_1')
    expect(screen.getByTestId('fork-strip')).toHaveAttribute('data-source', 'dsfork_1')
    expect(screen.getByTestId('fork-strip')).toHaveAttribute('data-variant', 'tab')
  })

  it('deletes nothing when the manager cancels', () => {
    forks = [fork('f1')]
    vi.spyOn(window, 'confirm').mockReturnValue(false)
    renderTab()
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }))
    expect(deleteFork).not.toHaveBeenCalled()
  })

  it('restores a trashed fork, and offers nothing for one whose purge is queued', async () => {
    forks = [trashed('f2'), trashed('f3', { purging: true })]
    renderTab()
    expect(screen.getByText('Being deleted')).toBeInTheDocument()
    expect(screen.getAllByRole('button', { name: 'Restore' })).toHaveLength(1)
    fireEvent.click(screen.getByRole('button', { name: 'Restore' }))
    await waitFor(() => expect(refetchForks).toHaveBeenCalled())
    expect(restoreFork).toHaveBeenCalledWith('ws1', 'f2')
  })

  it('shows everyone else the forks without Delete or Restore', () => {
    canManage = false
    forks = [fork('f1'), trashed('f2')]
    renderTab()
    expect(screen.getByText(/by Ada/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Delete' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Restore' })).toBeNull()
  })

  it('has no Forks section when the graph has no forks and nobody here can fork it', () => {
    forksOn = false
    renderTab()
    expect(screen.queryByText('Forks')).toBeNull()
    cleanup()
    forksOn = true
    canManage = false
    renderTab()
    expect(screen.queryByText('Forks')).toBeNull()
  })

  it('says why a delete was refused, in the row', async () => {
    forks = [fork('f1')]
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    deleteFork.mockRejectedValue(new PullRequestExistsError({ prId: 'pr1', message: 'branch b already has an open pull request' }))
    renderTab()
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }))
    expect(await screen.findByText('Close its open pull request first.')).toBeInTheDocument()
    expect(refetchForks).not.toHaveBeenCalled()
  })
})

describe('DataSourceVersioningTab — settings', () => {
  it('summarises the graph’s settings, for its drawer named after the data source', () => {
    renderTab()
    const summary = screen.getByTestId('settings-summary')
    expect(summary).toHaveAttribute('data-graph', 'g1')
    expect(summary).toHaveAttribute('data-ws', 'ws1')
    expect(summary).toHaveAttribute('data-label', 'Sales')
  })

  it('shows it to everyone: the drawer says who may change what', () => {
    canManage = false
    canPublish = false
    renderTab()
    expect(screen.getByTestId('settings-summary')).toBeInTheDocument()
  })

  it('has no separate drafts-and-reviews or imports blocks any more', () => {
    renderTab()
    expect(screen.queryByText('Drafts and reviews')).toBeNull()
    expect(screen.queryByText('Imports')).toBeNull()
    expect(screen.queryByLabelText('Drafts may be')).toBeNull()
    expect(screen.queryByLabelText('Match existing items by')).toBeNull()
  })

  it('has no summary while version control is off', () => {
    resolved = undefined
    renderTab()
    expect(screen.queryByTestId('settings-summary')).toBeNull()
  })
})

describe('DataSourceVersioningTab — recent history', () => {
  it('counts each commit’s changes and says which automation made them', () => {
    commitLog = {
      commits: [
        { commit_id: 'c2', commit_seq: 2, kind: 'edit', message: 'nightly sync', actor: 'svc_bot',
          actor_kind: 'service', api_key_id: 'apk_1', automation: true, created_at: '2026-11-09T09:00:00Z',
          stats: { create: 2, update: 1, delete: 0 } },
        { commit_id: 'c1', commit_seq: 1, kind: 'squash_publish', message: 'Rename Sales', actor: 'usr_a',
          actor_kind: 'human', automation: false, created_at: '2026-11-08T09:00:00Z',
          stats: { create: 0, update: 1, delete: 0 } },
      ],
      userNames: { svc_bot: 'Snowflake sync', usr_a: 'Ana Lee' },
      apiKeyNames: { apk_1: 'Nightly loader' },
    }
    renderTab()
    expect(screen.getByText('3 changes')).toBeInTheDocument()
    expect(screen.getByText('1 change')).toBeInTheDocument()
    expect(screen.getByText('Service account')).toBeInTheDocument()
    expect(screen.getByText('Nightly loader')).toBeInTheDocument()
    expect(screen.getAllByText('Service account')).toHaveLength(1)   // a person by hand: no chip
  })

  it('says which draft a published revision came from, and where a promotion’s data came from', () => {
    const note = 'Promoted from dev: Finance lineage v7. Package finance-lineage.zip. Exported by Ana Lee on '
      + '2026-12-01. Carries 3 removals made there.'
    commitLog = {
      commits: [
        { commit_id: 'c3', commit_seq: 3, kind: 'squash_publish', message: 'Publish draft', actor: 'usr_a',
          created_at: '2026-11-10T09:00:00Z', source_draft_name: 'Promote: Finance lineage v7 from dev',
          source_draft_note: note },
        { commit_id: 'c2', commit_seq: 2, kind: 'squash_publish', message: 'Rename Sales', actor: 'usr_a',
          created_at: '2026-11-09T09:00:00Z', source_draft_name: 'Rename Sales', source_draft_note: null },
      ],
      userNames: { usr_a: 'Ana Lee' },
    }
    renderTab()
    expect(screen.getByText('From draft “Promote: Finance lineage v7 from dev”')).toBeInTheDocument()
    expect(screen.getByText(note)).toHaveClass('line-clamp-2')
    // Its two lines hold it at this width: nothing more to show.
    expect(screen.queryByRole('button', { name: 'Show all' })).not.toBeInTheDocument()
    // A draft named as its message says nothing more.
    expect(screen.queryByText('From draft “Rename Sales”')).not.toBeInTheDocument()
  })

  it('opens a draft’s note in full only when its two lines cut it off', () => {
    const note = 'Promoted from dev: Finance lineage v7. Package finance-lineage.zip. Carries 3 removals made there.'
    commitLog = {
      commits: [{ commit_id: 'c3', commit_seq: 3, kind: 'squash_publish', message: 'Publish draft', actor: 'usr_a',
        created_at: '2026-11-10T09:00:00Z', source_draft_name: 'Promote: Finance lineage v7 from dev',
        source_draft_note: note }],
    }
    // A narrow panel: the note runs past its two lines, and the observer says so on first look.
    const Stub = globalThis.ResizeObserver
    globalThis.ResizeObserver = class {
      constructor(private seen: () => void) {}
      observe() { this.seen() }
      unobserve() {}
      disconnect() {}
    } as unknown as typeof ResizeObserver
    const tall = vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockReturnValue(48)
    const shown = vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(32)
    try {
      renderTab()
    } finally {
      globalThis.ResizeObserver = Stub
      tall.mockRestore()
      shown.mockRestore()
    }
    fireEvent.click(screen.getByRole('button', { name: 'Show all' }))
    expect(screen.getByText(note)).not.toHaveClass('line-clamp-2')
    expect(screen.getByRole('button', { name: 'Show less' })).toHaveAttribute('aria-expanded', 'true')
  })
})


describe('DataSourceVersioningTab — what changed since you last looked', () => {
  it('opens from the chip in its header, with no comparison here', () => {
    renderTab()
    expect(screen.queryByRole('dialog', { name: 'Since your last visit' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '3 new versions since your last visit' }))
    const sheet = screen.getByRole('dialog', { name: 'Since your last visit' })
    expect(sheet).toHaveAttribute('data-graph', 'g1')
    expect(sheet).toHaveAttribute('data-main', 'b_main')
    expect(sheet).toHaveAttribute('data-compare', 'false')
  })

  it('a watcher’s notification opens it, and closing it takes that off the address', () => {
    render(
      <MemoryRouter initialEntries={['/workspaces/ws1?ds=ds1&dstab=versioning&whatsnew=1']}>
        <DataSourceVersioningTab wsId="ws1" dataSourceId="ds1" label="Sales" />
        <Where />
      </MemoryRouter>,
    )
    expect(screen.getByRole('dialog', { name: 'Since your last visit' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Close' }))
    expect(screen.queryByRole('dialog', { name: 'Since your last visit' })).not.toBeInTheDocument()
    expect(screen.getByTestId('where')).toHaveTextContent('/workspaces/ws1?ds=ds1&dstab=versioning')
    expect(screen.getByTestId('where').textContent).not.toContain('whatsnew')
  })
})
