/**
 * BootstrapProgress — the states a user actually sees while (and after) their graph is
 * copied into version history: live phases, a pause over duplicate identifiers that a
 * manager decides, the integrity report that makes enabling an act of evidence rather
 * than faith, and a failure that says plainly that nothing was changed.
 */
import { fireEvent, render, screen, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const retryMutate = vi.fn()
const abandonMutate = vi.fn()
const decideMutate = vi.fn()
const decideReviewMutate = vi.fn()
const openPanel = vi.fn()
const notify = vi.fn()

vi.mock('../../hooks/useVersioning', () => ({
  useRetryBootstrap: () => ({ mutate: retryMutate, isPending: false }),
  useAbandonBootstrap: () => ({ mutate: abandonMutate, isPending: false }),
  useDecideBootstrapDuplicates: () => ({ mutate: decideMutate, isPending: false }),
  useDecideBootstrapReview: () => ({ mutate: decideReviewMutate, isPending: false }),
  useBootstrapReview: () => ({ data: { pages: [{ items: [], next: null }] }, isLoading: false, hasNextPage: false }),
  useSaveBootstrapReviewChoice: () => ({ mutate: vi.fn(), isPending: false, isError: false }),
}))
vi.mock('@/components/ui/notifications', () => ({ useAppNotifications: () => ({ notify }) }))
vi.mock('@/store/versioningPanelStore', () => ({
  useVersioningPanelStore: (sel: (s: unknown) => unknown) => sel({ openPanel }),
}))

import { BootstrapDecisionError, type BootstrapJob } from '@/services/versioningApiService'
import { usePersonaStore } from '@/store/persona'
import { BootstrapProgress } from '../BootstrapProgress'

const base: BootstrapJob = {
  jobId: 'vjob_1',
  graphId: 'g1',
  status: 'running',
  phase: 'nodes',
  processed: 6_400_000,
  total: 9_800_000,
  percent: 47,
  report: null,
}

const DUPLICATES: NonNullable<BootstrapJob['duplicates']> = {
  identifiers: 2,
  extraCopies: 3,
  sameType: 1,
  crossType: 1,
  rule: 'latest_last_synced_at_then_lowest_id',
  fingerprint: 'fp_1',
  detectedAt: '2026-10-08T10:00:00Z',
  sample: [
    { urn: 'urn:li:dataset:orders', label: 'Dataset', internalId: 7, lastSyncedAt: '2026-10-01T09:00:00Z', kept: true },
    { urn: 'urn:li:dataset:orders', label: 'Dataset', internalId: 3, lastSyncedAt: '2026-09-01T09:00:00Z', kept: false },
    { urn: 'urn:li:dataset:users', label: 'Table', internalId: 11, lastSyncedAt: null, kept: true },
  ],
  decision: null,
  sharedWith: [],
  sharedWithOtherWorkspaces: 0,
}

const render_ = (job: Partial<BootstrapJob>) =>
  render(<BootstrapProgress job={{ ...base, ...job } as BootstrapJob} wsId="ws1" dataSourceId="ds1" />)

beforeEach(() => vi.clearAllMocks())

describe('while the copy is running', () => {
  it('names the phase, counts the items, and shows determinate progress', () => {
    render_({})
    expect(screen.getByText('Reading the graph')).toBeInTheDocument()
    expect(screen.getByText(/6,400,000 of 9,800,000 items copied/)).toBeInTheDocument()
    expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '47')
  })

  it('says it is queued before the worker picks it up', () => {
    render_({ status: 'pending', phase: null, processed: 0, total: 0, percent: 0 })
    expect(screen.getByText(/queued/)).toBeInTheDocument()
    expect(screen.getByText(/how big this graph is/)).toBeInTheDocument()
  })

  // ── time remaining: a big graph can run the better part of an hour, and a bare
  //    percentage leaves someone unable to decide whether to wait or come back later.
  //    But a confidently WRONG estimate is worse than none, so it must refuse to guess.

  it('estimates the time left from the throughput actually observed', () => {
    // 6.4M of 9.8M in 10 minutes => ~5.3 min for the remaining 3.4M.
    const startedAt = new Date(Date.now() - 10 * 60_000).toISOString()
    render_({ startedAt })
    expect(screen.getByText(/about 5 minutes left/)).toBeInTheDocument()
  })

  it('says nothing while the counter is frozen — checking and writing cannot be timed', () => {
    const startedAt = new Date(Date.now() - 10 * 60_000).toISOString()
    render_({ startedAt, phase: 'validate' })
    expect(screen.queryByText(/left/)).not.toBeInTheDocument()
  })

  it('says nothing in the first seconds, when it would only be guessing', () => {
    render_({ startedAt: new Date(Date.now() - 3_000).toISOString() })
    expect(screen.queryByText(/left/)).not.toBeInTheDocument()
  })
})

describe('when the copy lands', () => {
  const done: Partial<BootstrapJob> = {
    status: 'completed',
    phase: null,
    percent: 100,
    report: {
      checks: [
        { key: 'nodes_seen', ok: true, detail: 'scanned 6 of 6 items', blocking: true },
        { key: 'types_preserved', ok: true, detail: '2 relationship type(s) preserved', blocking: true },
      ],
      source: { nodes: 6, edges: 3 },
      stored: { nodes: 6, edges: 3 },
      labels: { Table: 6 },
      edgeTypes: { FLOWS_TO: 3 },
      sampleChecked: 6,
      sampleMismatched: [],
      mergedDuplicateConnections: 0,
      merkle: 'inline',
    },
  }

  it('shows the integrity report and states zero data loss', () => {
    render_(done)
    expect(screen.getByText('Everything checked out')).toBeInTheDocument()
    expect(screen.getByText('scanned 6 of 6 items')).toBeInTheDocument()
    expect(screen.getByText('2 relationship type(s) preserved')).toBeInTheDocument()
    expect(screen.getByText(/Zero data loss/)).toBeInTheDocument()
  })

  it('offers a way into the new history', () => {
    render_(done)
    fireEvent.click(screen.getByRole('button', { name: /View history/ }))
    expect(openPanel).toHaveBeenCalledWith('history')
  })

  it('discloses merged duplicates and a deferred fingerprint honestly', () => {
    render_({
      ...done,
      report: { ...done.report!, mergedDuplicateConnections: 4, merkle: 'deferred' },
    })
    expect(screen.getByText(/4 copies of a connection said exactly what another/)).toBeInTheDocument()
    expect(screen.getByText(/fingerprint is deferred/)).toBeInTheDocument()
  })

  it('discloses the duplicate items collapsed, as decided', () => {
    render_({ ...done, collapsed: { nodes: 3, byLabel: { Dataset: 3 }, selfLoops: 0 } })
    expect(screen.getByText(/3 duplicate item\(s\) were collapsed/)).toBeInTheDocument()
  })
})

describe('when the copy fails', () => {
  const failed: Partial<BootstrapJob> = {
    status: 'failed',
    error: 'The source graph changed while we were copying it, so the copy can\'t be trusted.',
  }

  it('leads with the reassurance that nothing changed, in plain language', () => {
    render_(failed)
    expect(screen.getByText('We stopped before changing anything')).toBeInTheDocument()
    expect(screen.getByText(/source graph changed while we were copying/)).toBeInTheDocument()
    expect(screen.getByText(/untouched and still reads exactly as it did/)).toBeInTheDocument()
  })

  it('resumes on one click — the safe action costs nothing', () => {
    render_(failed)
    fireEvent.click(screen.getByRole('button', { name: /Resume/ }))
    expect(retryMutate).toHaveBeenCalledWith(expect.objectContaining({ mode: 'resume' }), expect.anything())
  })

  // ── the two destructive actions sit right next to Resume. A single stray click on
  //    "Start over" would throw away everything already copied — on a large graph, an hour
  //    of work — when Resume would have finished it. They must ask, and say what it costs.

  it('will not start over on one click, and says what starting over would cost', () => {
    render_(failed)
    fireEvent.click(screen.getByRole('button', { name: /Start over/ }))
    expect(retryMutate).not.toHaveBeenCalled()

    expect(screen.getByText(/throws away the/)).toBeInTheDocument()
    expect(screen.getByText('6,400,000 items')).toBeInTheDocument()   // the count it would lose
    expect(screen.getByText(/Resuming keeps them/)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Yes, start over/ }))
    expect(retryMutate).toHaveBeenCalledWith(expect.objectContaining({ mode: 'restart' }), expect.anything())
  })

  it('carries the reason given for giving up', () => {
    render_(failed)
    fireEvent.click(screen.getByRole('button', { name: /Give up/ }))
    fireEvent.click(screen.getByRole('button', { name: 'Turned on by mistake' }))
    fireEvent.click(screen.getByRole('button', { name: /Yes, remove it/ }))
    expect(abandonMutate).toHaveBeenCalledWith({ reason: 'Turned on by mistake' }, expect.anything())
  })

  it('will not give up on one click, and promises the data source is untouched', () => {
    render_(failed)
    fireEvent.click(screen.getByRole('button', { name: /Give up/ }))
    expect(abandonMutate).not.toHaveBeenCalled()
    expect(screen.getByText(/Your data source is not touched/)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Yes, remove it/ }))
    expect(abandonMutate).toHaveBeenCalled()
  })

  it('lets the user back out of a destructive action', () => {
    render_(failed)
    fireEvent.click(screen.getByRole('button', { name: /Start over/ }))
    fireEvent.click(screen.getByRole('button', { name: /^Cancel$/ }))
    expect(retryMutate).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: /Resume/ })).toBeInTheDocument()
  })

  it('hides the recovery actions from users who cannot manage the source', () => {
    render(
      <BootstrapProgress
        job={{ ...base, ...failed } as BootstrapJob}
        wsId="ws1" dataSourceId="ds1" canManage={false}
      />,
    )
    expect(screen.queryByRole('button', { name: /Resume/ })).not.toBeInTheDocument()
  })

  // ── the failure says what can fix it, and only that is offered: resuming an integrity failure
  //    would only fail the same way again, and an internal one is a bug no button fixes.

  it('offers only Start over when resuming cannot help, and says why', () => {
    render_({ ...failed, failure: { code: 'integrity', action: 'restart', phase: 'validate' } })
    expect(screen.queryByRole('button', { name: /Resume/ })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Start over/ }))
    expect(screen.getByText(/would only fail the same way again/)).toBeInTheDocument()
    expect(screen.queryByText(/Resuming keeps them/)).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Yes, start over/ }))
    expect(retryMutate).toHaveBeenCalledWith(expect.objectContaining({ mode: 'restart' }), expect.anything())
  })

  it('offers Resume when the failure can be resumed', () => {
    render_({ ...failed, failure: { code: 'infrastructure', action: 'resume', phase: 'edges' } })
    expect(screen.getByRole('button', { name: /Resume/ })).toBeInTheDocument()
  })

  it('offers no retry for a failure no retry can fix — only Give up', () => {
    render_({ ...failed, failure: { code: 'internal', action: null, phase: 'heads' } })
    expect(screen.queryByRole('button', { name: /Resume/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Start over/ })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Give up/ })).toBeInTheDocument()
  })

  it('stops promising an untouched source once a collapse was decided', () => {
    render_({ ...failed, duplicates: { ...DUPLICATES, decision: {
      policy: 'collapse', fingerprint: 'fp_1', decidedBy: 'u1', decidedAt: '2026-10-08T10:00:00Z' } } })
    expect(screen.queryByText(/untouched/)).not.toBeInTheDocument()
    expect(screen.getByText(/may already have been removed/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Give up/ }))
    expect(screen.queryByText(/Your data source is not touched/)).not.toBeInTheDocument()
    expect(screen.getByText(/already removed from your data source are\s+not put back/)).toBeInTheDocument()
  })

  it('stops promising an untouched source once its items were given a urn', () => {
    // A source keyed by `id` had `urn` stamped from it before the copy; giving up leaves the stamps.
    render_({ ...failed, identityStamped: { property: 'id', stamped: 2 } })
    expect(screen.queryByText(/untouched/)).not.toBeInTheDocument()
    expect(screen.getByText(/given a urn from their id, which they keep/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Give up/ }))
    expect(screen.queryByText(/Your data source is not touched/)).not.toBeInTheDocument()
    expect(screen.getByText(/keep the urn they were given from their id/)).toBeInTheDocument()
  })

  it('still promises an untouched source when nothing needed a urn', () => {
    render_({ ...failed, identityStamped: { property: 'urn', stamped: 0 } })
    fireEvent.click(screen.getByRole('button', { name: /Give up/ }))
    expect(screen.getByText(/Your data source is not touched/)).toBeInTheDocument()
  })

  it('remembers that copies left the source after a restart forgot the list', () => {
    // A restart re-reads the source — whose duplicates the collapse already removed — so there is
    // no list or decision left; `sourceCollapse` is what still says copies are gone.
    render_({ ...failed, duplicates: null, sourceCollapse: { moved: 3, deleted: 2 } })
    fireEvent.click(screen.getByRole('button', { name: /Give up/ }))
    expect(screen.queryByText(/Your data source is not touched/)).not.toBeInTheDocument()
    expect(screen.getByText(/already removed from your data source are\s+not put back/)).toBeInTheDocument()
  })

  it('keeps the technical details one click away', () => {
    render_(failed)
    expect(screen.queryByText(/job vjob_1/)).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Technical details/ }))
    expect(screen.getByText(/job vjob_1/)).toBeInTheDocument()
  })
})

// ── paused before copying anything: the source uses some identifiers more than once, and
//    version history keeps one item per identifier. Collapsing removes data from the
//    customer's own graph, so it is a manager's informed decision — never ours.

describe('when the source has duplicate identifiers', () => {
  const paused: Partial<BootstrapJob> = {
    status: 'needs_decision', phase: 'awaiting_decision', processed: 0, total: 0, percent: 0,
    duplicates: DUPLICATES,
  }

  it('says what collides, split by type, and that nothing has been copied', () => {
    render_(paused)
    expect(screen.getByText('Some identifiers are used more than once')).toBeInTheDocument()
    expect(screen.getByText(/2 identifier\(s\) each belong to more than one item/)).toBeInTheDocument()
    expect(screen.getByText(/1 where\s+the copies share a type, 1 where they don't/)).toBeInTheDocument()
    expect(screen.getByText(/3 extra copies in all/)).toBeInTheDocument()
    expect(screen.getByText('Nothing has been copied yet.')).toBeInTheDocument()
    expect(screen.queryByRole('progressbar')).not.toBeInTheDocument()
  })

  it('shows a sample with the copy that would be kept marked, and the whole list as CSV', () => {
    render_(paused)
    const rows = screen.getAllByRole('listitem')
    expect(rows).toHaveLength(3)
    expect(rows[0]).toHaveTextContent('urn:li:dataset:orders')
    expect(rows[0]).toHaveTextContent('kept')
    expect(rows[1]).not.toHaveTextContent('kept')
    expect(screen.getByText(/Showing 3 of 5 copies/)).toBeInTheDocument()
    const csv = screen.getByRole('link', { name: /Download full list \(CSV\)/ })
    expect(csv).toHaveAttribute('href', '/api/v1/ws1/graph/bootstrap/duplicates?dataSourceId=ds1&format=csv')
  })

  it('will not collapse on one click, and says exactly what collapsing does', () => {
    render_(paused)
    fireEvent.click(screen.getByRole('button', { name: /Collapse 3 duplicates and continue/ }))
    expect(decideMutate).not.toHaveBeenCalled()

    expect(screen.getByText(/latest lastSyncedAt\), then the one with the lowest internal id/)).toBeInTheDocument()
    expect(screen.getByText(/move to the kept copy/)).toBeInTheDocument()
    expect(screen.getByText('those copies are removed from the source graph')).toBeInTheDocument()
    expect(screen.getByText(/Rollups are rebuilt/)).toBeInTheDocument()
    expect(screen.getByText(/Giving up later won't restore them/)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Yes, collapse and continue/ }))
    expect(decideMutate).toHaveBeenCalledWith({ fingerprint: 'fp_1', reason: undefined }, expect.anything())
  })

  it('carries the reason given for collapsing', () => {
    render_(paused)
    fireEvent.click(screen.getByRole('button', { name: /Collapse 3 duplicates and continue/ }))
    fireEvent.click(screen.getByRole('button', { name: 'Source loaded twice' }))
    fireEvent.click(screen.getByRole('button', { name: /Yes, collapse and continue/ }))
    expect(decideMutate).toHaveBeenCalledWith({ fingerprint: 'fp_1', reason: 'Source loaded twice' }, expect.anything())
  })

  it('asks for a fresh look when the list changed before the decision landed', () => {
    decideMutate.mockImplementationOnce((_fp, opts) => opts.onError(new BootstrapDecisionError('stale_decision')))
    render_(paused)
    fireEvent.click(screen.getByRole('button', { name: /Collapse 3 duplicates/ }))
    fireEvent.click(screen.getByRole('button', { name: /Yes, collapse and continue/ }))
    expect(screen.getByRole('alert')).toHaveTextContent(/The list changed — review it again/)
    expect(notify).not.toHaveBeenCalledWith('error', expect.anything())
  })

  it('warns that collapsing changes the graph for every data source that reads it', () => {
    render_({ ...paused, duplicates: { ...DUPLICATES, sharedWith: [{ dataSourceId: 'ds2', name: 'Finance DWH' }] } })
    expect(screen.getByText('Finance DWH')).toBeInTheDocument()
    expect(screen.getByText(/Collapsing removes the extra copies for it too/)).toBeInTheDocument()
  })

  it('counts the readers in other workspaces without naming them', () => {
    render_({ ...paused, duplicates: { ...DUPLICATES, sharedWithOtherWorkspaces: 2 } })
    expect(screen.getByText('2 data sources in other workspaces')).toBeInTheDocument()
    expect(screen.getByText(/Collapsing removes the extra copies for them too/)).toBeInTheDocument()
  })

  it('re-checks the source at once — nothing has been copied, so there is nothing to lose', () => {
    render_(paused)
    fireEvent.click(screen.getByRole('button', { name: /Re-check source/ }))
    expect(retryMutate).toHaveBeenCalledWith(expect.objectContaining({ mode: 'restart' }), expect.anything())
  })

  it('will not give up on one click', () => {
    render_(paused)
    fireEvent.click(screen.getByRole('button', { name: /Give up/ }))
    expect(abandonMutate).not.toHaveBeenCalled()
    expect(screen.getByText(/Your data source is not touched/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Yes, remove it/ }))
    expect(abandonMutate).toHaveBeenCalled()
  })

  it('tells someone who cannot decide that it waits for a manager', () => {
    render(
      <BootstrapProgress
        job={{ ...base, ...paused } as BootstrapJob}
        wsId="ws1" dataSourceId="ds1" canManage={false}
      />,
    )
    expect(screen.getByText(/Waiting for a workspace manager/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Collapse/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Give up/ })).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: /Download full list/ })).toBeInTheDocument()
  })
})

describe('copying a view package into a new data source', () => {
  const seed: Partial<BootstrapJob> = { origin: 'package' }

  it('tells the package’s own steps, building the new graph after history is written', () => {
    render_({ ...seed, phase: 'project' as BootstrapJob['phase'], processed: 50, total: 100, percent: 82 })
    for (const step of ['Copying the package', 'Checking every item', 'Writing history', 'Building the graph', 'Finishing up']) {
      expect(screen.getByText(step)).toBeInTheDocument()
    }
    expect(screen.queryByText('Reading the graph')).not.toBeInTheDocument()
    expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '82')
    // Earlier steps are done, the build is under way.
    expect(screen.getByText('Building the graph').querySelector('svg')).toHaveClass('animate-spin')
  })

  it('reads the package before it counts anything', () => {
    render_({ ...seed, status: 'pending', phase: 'reset', processed: 0, total: 0, percent: 0 })
    expect(screen.getByText(/Checking the package…/)).toBeInTheDocument()
    expect(screen.getByText('Copying the package').querySelector('svg')).toHaveClass('animate-spin')
  })

  it('offers only Give up when the target already holds data, and says why', () => {
    render_({
      ...seed, status: 'failed', phase: 'counting', error: 'target_not_empty',
      failure: { code: 'target_not_empty' as never, action: null, phase: 'counting' },
    })
    expect(screen.getByText(/already holds data on that connection, so nothing was copied into it/)).toBeInTheDocument()
    expect(screen.getByText('Nothing outside the new data source was touched.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Resume/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Start over/ })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Give up/ })).toBeInTheDocument()
  })

  it('offers no Resume once the package’s upload is gone, even if the job says it could', () => {
    render_({ ...seed, status: 'failed', failure: { code: 'payload_missing' as never, action: 'resume' } })
    expect(screen.getByText(/upload is no longer kept/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Resume/ })).not.toBeInTheDocument()
  })

  it('says giving up removes the new data source, and tells whoever asked', () => {
    const onAbandoned = vi.fn()
    abandonMutate.mockImplementationOnce((_: unknown, opts: { onSuccess: () => void }) => opts.onSuccess())
    render(
      <BootstrapProgress job={{ ...base, ...seed, status: 'failed', error: 'Broken' } as BootstrapJob}
        wsId="ws1" dataSourceId="ds1" onAbandoned={onAbandoned} />,
    )
    fireEvent.click(screen.getByRole('button', { name: /Give up/ }))
    expect(screen.getByText(/removes the new data source/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Yes, remove it/ }))
    expect(notify).toHaveBeenCalledWith('success', 'Cancelled — the new data source was removed.')
    expect(onAbandoned).toHaveBeenCalled()
  })

  // The report as a package seed writes it: its checks (the non-blocking ones may have failed), and
  // what the copy holds and where the package was exported.
  const seedReport = (checks: Array<{ key: string; ok: boolean; detail: string; blocking: boolean }>) => ({
    checks, source: { nodes: 120, edges: 80 }, stored: { nodes: 118, edges: 80 }, labels: {}, edgeTypes: {},
    merkle: 'inline',
    package: { nodes: 118, edges: 80, sourceEnvironment: 'dev', lines: { nodes: 120, edges: 80 } },
  }) as unknown as BootstrapJob['report']
  const read = { key: 'lines_seen', ok: true, detail: 'read 120 items and 80 connections', blocking: true }

  it('reports what the copy holds, and that nothing was lost', () => {
    render_({ ...seed, status: 'completed', phase: null, percent: 100, report: seedReport([read]) })
    expect(screen.getByText(/The new data source holds the package’s data/)).toBeInTheDocument()
    expect(screen.getByText('read 120 items and 80 connections')).toBeInTheDocument()
    expect(screen.getByText(/every item and connection in the package is in the new data source/)).toBeInTheDocument()
    expect(screen.getByText('Copied from the package, exported from dev: 118 items and 80 connections.')).toBeInTheDocument()
  })

  it('says the rollups a package carried are rebuilt, not copied', () => {
    const report = seedReport([read, {
      key: 'derived_rebuilt', ok: true, blocking: false,
      detail: "40 rollup connection(s) aren't copied: they're rebuilt from the connections stored",
    }]) as unknown as { package: Record<string, unknown> }
    report.package.derivedSkipped = 40
    render_({ ...seed, status: 'completed', phase: null, percent: 100, report: report as unknown as BootstrapJob['report'] })
    expect(screen.getByText(/40 rollup connection\(s\) aren't copied/)).toBeInTheDocument()
    expect(screen.getByText(/but for its 40 rollup connections: they are rebuilt from the others, not copied/)).toBeInTheDocument()
  })

  it('shows the identifiers it shared, folded into one, as a warning — and claims no zero loss', () => {
    render_({
      ...seed, status: 'completed', phase: null, percent: 100,
      collapsed: { nodes: 2, byLabel: { Dataset: 2 }, selfLoops: 0 },
      report: seedReport([read, {
        key: 'shared_identifiers_collapsed', ok: false, blocking: false,
        detail: '2 item(s) shared a type and identifier with another and were merged into 1 (kept: lowest entityId (no copy carried lastSyncedAt))',
      }, { key: 'unkeyed_items', ok: true, detail: '0 item(s) have no identifier', blocking: false }]),
    })
    expect(screen.getByText(/2 item\(s\) shared a type and identifier with another/)).toBeInTheDocument()
    expect(screen.queryByText(/Zero data loss/)).not.toBeInTheDocument()
    expect(screen.getByText(/Not all of the package is in the new data source/)).toBeInTheDocument()
    expect(screen.queryByText(/as decided/)).not.toBeInTheDocument()
  })

  it('still claims zero loss when only a warning that loses nothing failed', () => {
    render_({
      ...seed, status: 'completed', phase: null, percent: 100,
      report: seedReport([read, {
        key: 'ontology_coverage', ok: false, blocking: false,
        detail: 'the semantic layer declares all but 3 of the package’s types',
      }]),
    })
    expect(screen.getByText(/declares all but 3/)).toBeInTheDocument()
    expect(screen.getByText(/every item and connection in the package is in the new data source/)).toBeInTheDocument()
  })
})


// ── after the copy: what it couldn't keep exactly as the source has it ─────────────────────────
const REVIEW: NonNullable<BootstrapJob['review']> = {
  fingerprint: 'rv_1',
  copies: {
    connections: 2, versions: 4, copies: 5,
    sample: [{ entityId: 'urn:a|CALLS|urn:b', edgeType: 'CALLS', source: 'urn:a', target: 'urn:b', versions: 2, copies: 3 }],
  },
  values: {
    count: 2, items: 1, byProblem: { nan: 1, nul: 1 },
    sample: [{ entityId: 'urn:v', seq: 0, entityKind: 'node', name: 'Orders', property: 'score', problem: 'nan', storedAs: 'NaN' }],
  },
  decision: null,
}

describe('when the copy holds what history cannot keep exactly as it is', () => {
  const paused = { status: 'needs_decision' as const, phase: 'awaiting_decision' as const, awaiting: 'review' as const,
    review: REVIEW, duplicates: null }

  it('says why, shows what is held, and offers the lists to download', () => {
    render_(paused)
    expect(screen.getByText(/can’t be kept exactly as it is/)).toBeInTheDocument()
    expect(screen.getByText(/2 connections are in the source more than once/)).toBeInTheDocument()
    expect(screen.getByText(/keeps one connection per source, type and target/)).toBeInTheDocument()
    expect(screen.getByText(/2 values can’t be stored as they are/)).toBeInTheDocument()
    expect(screen.getByText(/1 not a number \(NaN\), 1 text with NUL characters/)).toBeInTheDocument()
    expect(screen.getByText('Orders')).toBeInTheDocument()
    expect(screen.getByText(/Download every version/).closest('a')).toHaveAttribute(
      'href', '/api/v1/ws1/graph/bootstrap/review?dataSourceId=ds1&kind=copies&format=csv')
    expect(screen.getByText(/Download every value/).closest('a')).toHaveAttribute(
      'href', '/api/v1/ws1/graph/bootstrap/review?dataSourceId=ds1&kind=values&format=csv')
    expect(screen.getByText(/the source graph is not changed/)).toBeInTheDocument()
  })

  it('names a held connection by its ends and readable type, keeping the id on hover', async () => {
    render_({ ...paused, review: { ...REVIEW,
      copies: { ...REVIEW.copies, sample: [
        { ...REVIEW.copies.sample[0], sourceName: 'Orders', sourceType: 'Table', targetName: 'Revenue', targetType: 'Table' },
        { entityId: 'urn:c|FEEDS|urn:d', edgeType: 'FEEDS', source: 'urn:c', target: 'urn:d', versions: 2, copies: 2 },
      ] },
      values: { ...REVIEW.values, sample: [{ entityId: 'e1', seq: 0, entityKind: 'edge', edgeType: 'DATA_FLOWS_TO',
        source: 'urn:a', target: 'urn:b', sourceName: 'Orders', targetName: 'Revenue', property: 'note',
        problem: 'nul', storedAs: 'x' }] } } })
    const held = screen.getByRole('region', { name: 'Connections held more than once' })
    const [named, unnamed] = within(held).getAllByRole('listitem')
    expect(named).toHaveTextContent('Orders')
    expect(named).toHaveTextContent('Calls')
    expect(named).not.toHaveTextContent('urn:a')
    fireEvent.mouseEnter(within(named).getByText('Orders').parentElement!)
    expect(await screen.findByRole('tooltip')).toHaveTextContent('urn:a')
    expect(unnamed).toHaveTextContent('urn:c')                       // no item for its ends: the ids
    const value = within(screen.getByRole('region', { name: "Values that can't be stored as they are" }))
      .getAllByRole('listitem')[0]
    expect(within(value).getByText('Orders')).toBeInTheDocument()
    expect(within(value).getByText('Data flows to')).toBeInTheDocument()   // the chip, as the rows above
    expect(within(value).getByText('Revenue')).toBeInTheDocument()
  })

  it('names an end with no item by the readable end of its id for a business reader, the id on hover', async () => {
    usePersonaStore.setState({ mode: 'business' })
    render_({ ...paused, review: { ...REVIEW, copies: { ...REVIEW.copies, sample: [
      { entityId: 'urn:li:dataset:users|CALLS|urn:li:dataset:events', edgeType: 'CALLS',
        source: 'urn:li:dataset:users', target: 'urn:li:dataset:events', versions: 2, copies: 2 },
    ] } } })
    const held = screen.getByRole('region', { name: 'Connections held more than once' })
    const [row] = within(held).getAllByRole('listitem')
    expect(row).toHaveTextContent('users')
    expect(row).not.toHaveTextContent('urn:li:dataset:users')
    fireEvent.mouseEnter(within(row).getByText('users').parentElement!)
    expect(await screen.findByRole('tooltip')).toHaveTextContent('urn:li:dataset:users')
  })

  it('continues only once every kind held is decided, then asks, and sends the list it was shown', () => {
    render_(paused)
    const steps = screen.getByRole('list', { name: 'Review steps' })
    expect(within(steps).getAllByRole('listitem').map((li) => li.textContent)).toEqual([
      '1Connections held more than once', '2Values to store as text', '3Continue'])
    const go = screen.getByRole('button', { name: /Continue with these choices/ })
    expect(go).toBeDisabled()
    fireEvent.click(screen.getByLabelText(/Merge the copies/))
    expect(within(steps).getByText(/Connections held more than once/)).toHaveTextContent('(decided)')
    expect(within(steps).getAllByRole('listitem')[1]).toHaveAttribute('aria-current', 'step')
    expect(go).toBeDisabled()
    fireEvent.change(screen.getByLabelText('Property to leave out'), { target: { value: 'ts' } })
    fireEvent.click(screen.getByRole('button', { name: 'Leave this property out' }))
    fireEvent.click(screen.getByLabelText(/Store them as text/))
    expect(go).toBeEnabled()
    fireEvent.click(go)
    expect(screen.getByText(/2 connection\(s\) are copied merged/)).toBeInTheDocument()
    expect(screen.getByText(/without ts/)).toBeInTheDocument()
    expect(decideReviewMutate).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Yes, continue' }))
    expect(decideReviewMutate).toHaveBeenCalledWith(
      { fingerprint: 'rv_1', copies: { rule: 'merge', excludeProperties: ['ts'] }, values: 'as_text', reason: undefined },
      expect.anything())
  })

  it('says the list changed when the decision is refused for it', () => {
    decideReviewMutate.mockImplementation((_body, { onError }) =>
      onError(new BootstrapDecisionError('stale_decision')))
    render_({ ...paused, review: { ...REVIEW, values: { ...REVIEW.values, count: 0 } } })
    fireEvent.click(screen.getByLabelText(/Keep the first copy of each/))
    fireEvent.click(screen.getByRole('button', { name: /Continue with these choices/ }))
    fireEvent.click(screen.getByRole('button', { name: 'Yes, continue' }))
    expect(screen.getByRole('alert')).toHaveTextContent(/changed — review it again/)
  })

  it('re-checks the source or gives up, asking first', () => {
    render_(paused)
    fireEvent.click(screen.getByRole('button', { name: /Re-check source/ }))
    fireEvent.click(screen.getByRole('button', { name: 'Yes, start over' }))
    expect(retryMutate).toHaveBeenCalledWith({ mode: 'restart', reason: undefined }, expect.anything())
  })

  it('opens the connections one by one', () => {
    render_(paused)
    fireEvent.click(screen.getByRole('button', { name: /Review the connections one by one/ }))
    expect(screen.getByRole('dialog', { name: 'Connections held more than once' })).toBeInTheDocument()
  })

  it('tells someone who cannot decide that a manager will', () => {
    render(<BootstrapProgress job={{ ...base, ...paused } as BootstrapJob} wsId="ws1" dataSourceId="ds1" canManage={false} />)
    expect(screen.getByText(/Waiting for a workspace manager/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Continue/ })).toBeNull()
  })

  it('does not show the duplicates decision while it waits on the review', () => {
    render_({ ...paused, duplicates: DUPLICATES })
    expect(screen.queryByText('Some identifiers are used more than once')).toBeNull()
  })
})

describe('a failed copy says which checks failed, in words', () => {
  it('lists every blocking check that did not hold', () => {
    render_({
      status: 'failed', phase: 'validate', error: 'The source graph changed while we were copying it.',
      failure: { code: 'integrity', action: 'restart' },
      report: {
        checks: [
          { key: 'edge_sample_matches', ok: false, blocking: true, detail: '3 of 4 re-checked connections match exactly' },
          { key: 'nodes_seen', ok: true, blocking: true, detail: 'scanned 4 of 4 items' },
        ],
        source: { nodes: 4, edges: 4 }, stored: { nodes: 4, edges: 4 }, labels: {}, edgeTypes: {},
        sampleChecked: 4, sampleMismatched: [], mergedDuplicateConnections: 0, merkle: 'pending',
      },
    })
    expect(screen.getByRole('list', { name: 'Checks that failed' })).toHaveTextContent(
      '3 of 4 re-checked connections match exactly')
    expect(screen.queryByText('scanned 4 of 4 items')).toBeNull()
  })
})
