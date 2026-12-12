/**
 * ImportingChip pins:
 *   - on a draft an import is writing into, it says how far that import has got, and how many more
 *     are running into the graph's other drafts; clicking it opens that import;
 *   - on Published, it says how many are running into the graph, and lists them to open one;
 *   - it follows the canvas's own workspace, and says nothing of another graph's imports, or when
 *     none runs.
 */
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { RunningImport } from '@/services/importExportApiService'

vi.mock('@/services/importExportApiService', async (importOriginal) => ({
  ...await importOriginal<typeof import('@/services/importExportApiService')>(),
  listRunningImports: vi.fn(),
}))

import { listRunningImports } from '@/services/importExportApiService'
import { useAuthStore } from '@/store/auth'
import { useBackgroundImports } from '../backgroundImports'
import { ImportingChip } from '../ImportingChip'

const row = (extra: Partial<RunningImport> = {}): RunningImport => ({
  jobId: 'j1', jobType: 'ingest', status: 'running', graphId: 'g1', branchId: 'br1', branchName: 'Import',
  startedBy: 'u1', startedByName: 'Ada', phase: 'nodes', progress: 42, processed: 4200, total: 10000, ...extra,
})
const list = vi.mocked(listRunningImports)

beforeEach(() => {
  useAuthStore.setState({ user: { id: 'u1' } as ReturnType<typeof useAuthStore.getState>['user'] })
  useBackgroundImports.setState({ running: [], finished: [], shown: [], showing: null })
  list.mockReset().mockResolvedValue([
    row(),
    row({ jobId: 'j2', branchId: 'br2', branchName: 'Q3 refresh', startedBy: 'u2', startedByName: 'Grace', progress: 10 }),
    row({ jobId: 'j3', graphId: 'g_other', branchId: 'br3' }),
  ])
})

describe('ImportingChip', () => {
  it('on a draft an import is writing into, says how far it has got and how many more run into the graph', async () => {
    render(<ImportingChip workspaceId="ws_canvas" graphId="g1" branchId="br1" />)

    const chip = await screen.findByRole('button', { name: /Importing into this draft… 42%/ })
    expect(list).toHaveBeenCalledWith('ws_canvas')
    expect(chip).toHaveTextContent('+1 more into this graph')
    await userEvent.click(chip)
    await userEvent.click(screen.getByRole('menuitem', { name: /This draft/ }))
    expect(useBackgroundImports.getState().showing).toMatchObject({ jobId: 'j1', wsId: 'ws_canvas' })
  })

  it('on Published, says how many run into the graph, and lists them to open one', async () => {
    render(<ImportingChip workspaceId="ws_canvas" graphId="g1" branchId={null} />)

    await userEvent.click(await screen.findByRole('button', { name: /2 imports are running into this graph/ }))
    const items = screen.getAllByRole('menuitem')
    expect(items.map((i) => i.textContent)).toEqual([
      'ImportApplying the changes… 4,200 of 10,000 rows · started by you',
      'Q3 refreshApplying the changes… 4,200 of 10,000 rows · started by Grace',
    ])
    await userEvent.click(items[1])
    expect(useBackgroundImports.getState().showing).toMatchObject({ jobId: 'j2' })
    expect(screen.queryByRole('menu')).not.toBeInTheDocument()
  })

  it('opens the one import running at once, without a list', async () => {
    list.mockResolvedValue([row()])
    render(<ImportingChip workspaceId="ws_canvas" graphId="g1" branchId={null} />)

    await userEvent.click(await screen.findByRole('button', { name: /An import is running into this graph/ }))
    expect(screen.queryByRole('menu')).not.toBeInTheDocument()
    expect(useBackgroundImports.getState().showing).toMatchObject({ jobId: 'j1' })
  })

  it('says nothing while no import runs into the graph', async () => {
    list.mockResolvedValue([row({ graphId: 'g_other' })])
    const { container } = render(<ImportingChip workspaceId="ws_canvas" graphId="g1" branchId="br1" />)

    await vi.waitFor(() => expect(useBackgroundImports.getState().running).toHaveLength(1))
    expect(container).toBeEmptyDOMElement()
  })
})
