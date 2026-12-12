/**
 * ImportTray pins:
 *   - every import running in the workspace shows wherever the person is, by graph and by draft,
 *     with who started it and how far it has got (rows, percent, its turn in the queue, a server
 *     that stopped answering);
 *   - one the person started that ends stays, saying what it changed, with Review changes (which
 *     opens its draft on its view, its Changes open), and a toast says so too; dismissed, it goes;
 *     one that failed says why;
 *   - clicking an import opens the Import dialog on it, and the tray then leaves it to the dialog;
 *   - minimised, it is a pill with the overall progress;
 *   - it reserves its height for the notification stack, and gives it back when it goes.
 */
import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Job, RunningImport } from '@/services/importExportApiService'

vi.mock('@/services/importExportApiService', async (importOriginal) => ({
  ...await importOriginal<typeof import('@/services/importExportApiService')>(),
  listRunningImports: vi.fn(),
  getImport: vi.fn(),
  getImportSettings: vi.fn(),
  getImportPreview: vi.fn(),
}))
vi.mock('../rereadImportedDraft', () => ({ rereadImportedDraft: vi.fn() }))

import { getImport, getImportPreview, getImportSettings, listRunningImports } from '@/services/importExportApiService'
import { useNotificationStore } from '@/components/ui/notifications'
import { useBranchDeepLink } from '@/features/versioning/hooks/useBranchDeepLink'
import { useAuthStore } from '@/store/auth'
import { useBranchStore } from '@/store/branchStore'
import { useVersioningPanelStore } from '@/store/versioningPanelStore'
import { useWorkspacesStore } from '@/store/workspaces'
import { refreshImports, useBackgroundImports } from '../backgroundImports'
import { ImportTray } from '../ImportTray'
import { rereadImportedDraft } from '../rereadImportedDraft'

const row = (extra: Partial<RunningImport> = {}): RunningImport => ({
  jobId: 'j1', jobType: 'ingest', status: 'running', graphId: 'g1', branchId: 'br1', branchName: 'Import',
  viewId: 'v1', dataSourceId: 'ds1', startedBy: 'u1', startedByName: 'Ada', phase: 'nodes',
  progress: 40, processed: 4000, total: 10000, createdAt: '2026-12-10T10:00:00Z', ...extra,
})
const ended = (extra: Partial<Job> = {}): Job => ({
  jobId: 'j1', jobType: 'ingest', status: 'completed', graphId: 'g1', branchId: 'br1',
  summary: { new: 1204, updated: 30, deleted: 0, unchanged: 0, invalid: 0 }, ...extra,
})

const tray = () => screen.getByRole('region', { name: 'Imports' })
const list = vi.mocked(listRunningImports)

function Where() {
  const at = useLocation()
  return <p data-testid="where">{at.pathname}{at.search}</p>
}
function show(path = '/home') {
  return render(<MemoryRouter initialEntries={[path]}><ImportTray /><Where /></MemoryRouter>)
}

// The canvas's link to its draft, kept as the branch switcher keeps it, and mounted again with the
// canvas as a draft is read again. Its switches are capped, so a run of a flip-flop ends.
const switches: string[] = []
const draft = (branchId: string) => ({ branchId, kind: 'draft', status: 'open' }) as never
function DraftLink() {
  const current = useBranchStore((s) => s.currentBranchId)
  const scope = useBranchStore((s) => s.viewId)
  useBranchDeepLink({
    enabled: true, branches: [draft('br_a'), draft('br1')], currentBranchId: current,
    scopeViewId: scope, activeViewId: 'v1',
    switchToDraft: (id, view) => {
      switches.push(id)
      if (switches.length < 6) useBranchStore.getState().switchToDraft(id, view)
    },
  })
  return null
}
function Canvas() {
  const epoch = useBranchStore((s) => s.draftEpoch)
  return <DraftLink key={epoch} />
}

beforeEach(() => {
  useAuthStore.setState({ user: { id: 'u1' } as ReturnType<typeof useAuthStore.getState>['user'] })
  useWorkspacesStore.setState({
    activeWorkspaceId: 'ws1',
    workspaces: [{ id: 'ws1', dataSources: [{ id: 'ds1', label: 'Finance DWH' }, { id: 'ds2', label: 'Sales' }] }] as never,
  })
  useBranchStore.getState().reset()
  useVersioningPanelStore.getState().clearRequest()
  useBackgroundImports.setState({ running: [], finished: [], shown: [], showing: null })
  useNotificationStore.setState({ notifications: [] })
  list.mockReset().mockResolvedValue([])
  vi.mocked(getImport).mockReset().mockResolvedValue(ended())
  vi.mocked(getImportSettings).mockReset().mockResolvedValue(null as never)
  vi.mocked(getImportPreview).mockReset().mockResolvedValue({ sample: [] } as never)
  localStorage.clear()
})

afterEach(() => {
  document.documentElement.style.removeProperty('--import-tray-height')
})

describe('ImportTray', () => {
  it('shows every import running in the workspace, by graph and draft, with who started it and how far it has got', async () => {
    list.mockResolvedValue([
      row(),
      row({ jobId: 'j2', branchId: 'br2', branchName: 'Q3 refresh', startedBy: 'u2', startedByName: 'Grace',
        status: 'pending', phase: 'queued', queuedAhead: 1, progress: 0 }),
      row({ jobId: 'j3', graphId: 'g2', dataSourceId: 'ds2', branchId: 'br3', branchName: 'Backfill',
        startedBy: 'u3', startedByName: null, stale: true }),
    ])
    show()

    const finance = await within(await screen.findByRole('region', { name: 'Imports' })).findByRole('region', { name: 'Finance DWH' })
    expect(list).toHaveBeenCalledWith('ws1')
    expect(within(tray()).getByText('3 running on the server')).toBeInTheDocument()
    const [mine, grace] = within(finance).getAllByRole('listitem')
    expect(mine).toHaveTextContent('Import')
    expect(mine).toHaveTextContent('Started by you')
    expect(mine).toHaveTextContent('Applying the changes… 4,000 of 10,000 rows')
    expect(within(mine).getByRole('progressbar')).toHaveAttribute('aria-valuenow', '40')
    expect(grace).toHaveTextContent('Q3 refresh')
    expect(grace).toHaveTextContent('Started by Grace')
    expect(grace).toHaveTextContent('Waiting to start…')
    const sales = within(tray()).getByRole('region', { name: 'Sales' })
    expect(sales).toHaveTextContent('Backfill')
    expect(sales).toHaveTextContent('Started by someone else')
    expect(sales).toHaveTextContent('The server running it stopped answering.')
  })

  it('keeps an import the person started once it ends, with Review changes and a toast; dismissed, it goes', async () => {
    list.mockResolvedValueOnce([row()]).mockResolvedValue([])
    const user = userEvent.setup()
    show()
    await within(await screen.findByRole('region', { name: 'Imports' })).findByText(/Applying the changes/)
    act(() => refreshImports())           // the next read: it has ended

    expect(await within(tray()).findByText('Finished: 1,204 new, 30 updated')).toBeInTheDocument()
    expect(useNotificationStore.getState().notifications).toEqual([expect.objectContaining({
      type: 'success', message: 'The import into Import finished', detail: '1,204 new, 30 updated',
      action: expect.objectContaining({ label: 'Review changes' }),
    })])

    await user.click(within(tray()).getByRole('button', { name: 'Review changes' }))
    expect(screen.getByTestId('where')).toHaveTextContent('/views/v1?branch=br1')
    expect(useVersioningPanelStore.getState().requestedTab).toBe('changes')

    await user.click(within(tray()).getByRole('button', { name: 'Dismiss' }))
    await waitFor(() => expect(screen.queryByRole('region', { name: 'Imports' })).not.toBeInTheDocument())
  })

  it.each([
    ['Published', '/views/v1', null],
    ['another draft', '/views/v1?branch=br_a', 'br_a'],
    ['the draft itself', '/views/v1?branch=br1', 'br1'],
  ])('takes the canvas from %s to the draft when Review changes is asked on its own view, and stays', async (_, path, from) => {
    // Regression (from another draft): the canvas, read again, mounted with its link still naming
    // the draft it was on, and the link and the store then undid each other about once a second.
    list.mockResolvedValueOnce([row()]).mockResolvedValue([])
    vi.mocked(rereadImportedDraft).mockImplementation(() => useBranchStore.getState().bumpDraftEpoch())
    useBranchStore.setState({ viewId: 'v1', currentBranchId: from, originatingViewId: from && 'v1' })
    switches.length = 0
    const user = userEvent.setup()
    render(<MemoryRouter initialEntries={[path]}><ImportTray /><Canvas /><Where /></MemoryRouter>)
    await within(await screen.findByRole('region', { name: 'Imports' })).findByText(/Applying the changes/)
    act(() => refreshImports())           // the next read: it has ended

    await user.click(await within(tray()).findByRole('button', { name: 'Review changes' }))
    await waitFor(() => expect(screen.getByTestId('where')).toHaveTextContent('/views/v1?branch=br1'))
    expect(useBranchStore.getState().currentBranchId).toBe('br1')
    expect(switches.filter((id) => id !== 'br1')).toEqual([])   // never back to the draft it left
    expect(useVersioningPanelStore.getState().requestedTab).toBe('changes')
  })

  it('says why an import the person started failed', async () => {
    list.mockResolvedValueOnce([row()]).mockResolvedValue([])
    vi.mocked(getImport).mockResolvedValue(ended({ status: 'failed', errorMessage: 'The file is not valid NDJSON.' }))
    show()
    await within(await screen.findByRole('region', { name: 'Imports' })).findByText(/Applying the changes/)
    act(() => refreshImports())           // the next read: it has ended

    expect(await within(tray()).findByText('The file is not valid NDJSON.')).toBeInTheDocument()
    expect(within(tray()).queryByRole('button', { name: 'Review changes' })).not.toBeInTheDocument()
    expect(useNotificationStore.getState().notifications).toEqual([expect.objectContaining({
      type: 'error', message: 'The import into Import failed', detail: 'The file is not valid NDJSON.' })])
  })

  it('opens the Import dialog on an import clicked, and leaves the import to it', async () => {
    list.mockResolvedValue([row()])
    vi.mocked(getImport).mockResolvedValue({ ...row(), processed: 5000, progress: 50 } as Job)
    const user = userEvent.setup()
    show()
    await user.click(await within(await screen.findByRole('region', { name: 'Imports' }))
      .findByRole('button', { name: /^Import: Applying the changes/ }))

    expect(await screen.findByText('Applying the changes… 5,000 of 10,000 rows')).toBeInTheDocument()
    expect(screen.getByText(/You can close this/)).toBeInTheDocument()
    await waitFor(() => expect(screen.queryByRole('region', { name: 'Imports' })).not.toBeInTheDocument())

    await user.click(screen.getAllByRole('button', { name: 'Close' })[0])
    expect(await within(await screen.findByRole('region', { name: 'Imports' })).findByText(/Applying the changes/)).toBeInTheDocument()
  })

  it('minimises to a pill with the overall progress', async () => {
    list.mockResolvedValue([row(), row({ jobId: 'j2', branchId: 'br2', progress: 60, processed: 6000 })])
    const user = userEvent.setup()
    show()
    await within(await screen.findByRole('region', { name: 'Imports' })).findAllByText(/Applying the changes/)
    await user.click(within(tray()).getByRole('button', { name: 'Minimise imports' }))

    expect(await screen.findByRole('button', { name: 'Show imports, 2 running' })).toHaveTextContent('Importing · 50%')
  })

  it('reserves its height for the notification stack, and gives it back when it goes', async () => {
    const height = vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(180)
    try {
      list.mockResolvedValue([row()])
      const { unmount } = show()
      await within(await screen.findByRole('region', { name: 'Imports' })).findByText(/Applying the changes/)
      expect(document.documentElement.style.getPropertyValue('--import-tray-height')).toBe('192px')
      unmount()
      expect(document.documentElement.style.getPropertyValue('--import-tray-height')).toBe('')
    } finally {
      height.mockRestore()
    }
  })
})
