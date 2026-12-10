/**
 * backgroundImports pins:
 *   - a followed workspace's imports are read from the server at once, then every 5 s while one
 *     runs and every minute while none does; not while the tab is hidden; at once on asking;
 *   - an import the person started that leaves the list is read once more: it stays as finished,
 *     and is told to whoever listens; the canvas on its draft reads it again;
 *   - someone else's import that ends is let go of without a word, but the canvas on its draft
 *     still reads it again;
 *   - an import a dialog shows, or whose end a dialog saw, is the dialog's: nothing more is done;
 *   - an import gone from the list but still running (past the list's limit) is not taken as ended;
 *   - a workspace no longer followed is let go of, and with none followed nothing is read;
 *   - how far an import has got, in words and percent.
 */
import { renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Job, RunningImport } from '@/services/importExportApiService'

vi.mock('@/services/importExportApiService', async (importOriginal) => ({
  ...await importOriginal<typeof import('@/services/importExportApiService')>(),
  listRunningImports: vi.fn(),
  getImport: vi.fn(),
}))
vi.mock('../rereadImportedDraft', () => ({ rereadImportedDraft: vi.fn() }))

import { getImport, listRunningImports } from '@/services/importExportApiService'
import { useAuthStore } from '@/store/auth'
import { useBranchStore } from '@/store/branchStore'
import { rereadImportedDraft } from '../rereadImportedDraft'
import {
  BUSY_MS, IDLE_MS, dismissImport, followImports, importProgress, importTold, onImportEnded, refreshImports,
  useBackgroundImports, useShownImport,
} from '../backgroundImports'

const row = (extra: Partial<RunningImport> = {}): RunningImport => ({
  jobId: 'j1', jobType: 'ingest', status: 'running', graphId: 'g1', branchId: 'br1', branchName: 'Import',
  viewId: 'v1', dataSourceId: 'ds1', startedBy: 'u1', startedByName: 'Ada', phase: 'nodes',
  progress: 40, processed: 4000, total: 10000, createdAt: '2026-12-10T10:00:00Z', ...extra,
})
const ended = (extra: Partial<Job> = {}): Job => ({
  jobId: 'j1', jobType: 'ingest', status: 'completed', graphId: 'g1', branchId: 'br1',
  summary: { new: 3, updated: 1, deleted: 0, unchanged: 0, invalid: 0 }, ...extra,
})
const signIn = (id: string | null) =>
  useAuthStore.setState({ user: id ? ({ id } as ReturnType<typeof useAuthStore.getState>['user']) : null })
const state = () => useBackgroundImports.getState()
const list = vi.mocked(listRunningImports)

let stops: (() => void)[] = []
const follow = (wsId: string) => { const stop = followImports(wsId); stops.push(stop); return stop }
let hidden = false

beforeEach(() => {
  vi.useFakeTimers()
  hidden = false
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden })
  signIn('u1')
  useBranchStore.getState().reset()
  useBackgroundImports.setState({ running: [], finished: [], shown: [], showing: null })
  list.mockReset().mockResolvedValue([])
  vi.mocked(getImport).mockReset().mockResolvedValue(ended())
  vi.mocked(rereadImportedDraft).mockReset()
})

afterEach(() => {
  for (const stop of stops) stop()
  stops = []
  vi.useRealTimers()
})

/** The list holds ``rows`` at the first read, and nothing after. */
const endsAfterFirstRead = (...rows: RunningImport[]) => list.mockResolvedValueOnce(rows).mockResolvedValue([])

describe('backgroundImports', () => {
  it('reads at once, then every 5 s while an import runs and every minute while none does', async () => {
    list.mockResolvedValue([row()])
    follow('ws1')
    await vi.advanceTimersByTimeAsync(0)
    expect(list).toHaveBeenCalledTimes(1)
    expect(list).toHaveBeenCalledWith('ws1')
    expect(state().running).toEqual([{ ...row(), wsId: 'ws1' }])

    await vi.advanceTimersByTimeAsync(BUSY_MS)
    expect(list).toHaveBeenCalledTimes(2)
    list.mockResolvedValue([])
    await vi.advanceTimersByTimeAsync(BUSY_MS)
    expect(list).toHaveBeenCalledTimes(3)
    expect(state().running).toEqual([])
    await vi.advanceTimersByTimeAsync(IDLE_MS - 1)
    expect(list).toHaveBeenCalledTimes(3)
    await vi.advanceTimersByTimeAsync(1)
    expect(list).toHaveBeenCalledTimes(4)
  })

  it('reads at once when asked, and nothing while the tab is hidden', async () => {
    follow('ws1')
    await vi.advanceTimersByTimeAsync(0)
    refreshImports()
    await vi.advanceTimersByTimeAsync(0)
    expect(list).toHaveBeenCalledTimes(2)

    hidden = true
    await vi.advanceTimersByTimeAsync(IDLE_MS * 3)
    expect(list).toHaveBeenCalledTimes(2)
    hidden = false
    document.dispatchEvent(new Event('visibilitychange'))
    await vi.advanceTimersByTimeAsync(0)
    expect(list).toHaveBeenCalledTimes(3)
  })

  it('keeps an import the person started as finished once it ends, says so, and rereads the canvas on its draft', async () => {
    useBranchStore.getState().switchToDraft('br1', 'v1')
    endsAfterFirstRead(row())
    const heard = vi.fn()
    stops.push(onImportEnded(heard))
    follow('ws1')
    await vi.advanceTimersByTimeAsync(0)
    await vi.advanceTimersByTimeAsync(BUSY_MS)

    expect(getImport).toHaveBeenCalledWith('ws1', 'g1', 'j1')
    expect(state().finished).toEqual([expect.objectContaining({
      jobId: 'j1', wsId: 'ws1', status: 'completed', branchName: 'Import', endedAt: expect.any(Number) })])
    expect(heard).toHaveBeenCalledWith(expect.objectContaining({ jobId: 'j1', status: 'completed' }))
    expect(rereadImportedDraft).toHaveBeenCalledTimes(1)

    dismissImport('j1')
    expect(state().finished).toEqual([])
  })

  it("lets go of someone else's import without a word, but the canvas on its draft still reads it again", async () => {
    endsAfterFirstRead(row({ startedBy: 'u2' }), row({ jobId: 'j2', branchId: 'br2', startedBy: 'u2' }))
    useBranchStore.getState().switchToDraft('br2', 'v1')
    const heard = vi.fn()
    stops.push(onImportEnded(heard))
    follow('ws1')
    await vi.advanceTimersByTimeAsync(0)
    await vi.advanceTimersByTimeAsync(BUSY_MS)

    expect(getImport).toHaveBeenCalledTimes(1)          // j2's: the canvas is on its draft
    expect(getImport).toHaveBeenCalledWith('ws1', 'g1', 'j2')
    expect(rereadImportedDraft).toHaveBeenCalledTimes(1)
    expect(state().finished).toEqual([])
    expect(heard).not.toHaveBeenCalled()
  })

  it('leaves an import a dialog shows, or whose end a dialog saw, to the dialog', async () => {
    useBranchStore.getState().switchToDraft('br1', 'v1')
    endsAfterFirstRead(row(), row({ jobId: 'j2' }))
    const shown = renderHook(() => useShownImport('j1'))
    follow('ws1')
    await vi.advanceTimersByTimeAsync(0)
    importTold('j2')
    await vi.advanceTimersByTimeAsync(BUSY_MS)

    expect(getImport).toHaveBeenCalledTimes(1)          // j1's, to find it ended; j2's end was told
    expect(state().finished).toEqual([])
    expect(rereadImportedDraft).not.toHaveBeenCalled()
    shown.unmount()
    expect(state().shown).toEqual([])
  })

  it('does not take an import still running for ended when it is missing from the list', async () => {
    endsAfterFirstRead(row())
    vi.mocked(getImport).mockResolvedValue(ended({ status: 'running' }))
    follow('ws1')
    await vi.advanceTimersByTimeAsync(0)
    await vi.advanceTimersByTimeAsync(BUSY_MS)

    expect(getImport).toHaveBeenCalledTimes(1)
    expect(state().finished).toEqual([])
  })

  it('follows several workspaces, lets go of one no longer followed, and reads nothing with none followed', async () => {
    list.mockImplementation(async (wsId) => [row({ jobId: `j-${wsId}` })])
    const stop1 = follow('ws1')
    await vi.advanceTimersByTimeAsync(0)
    const stop2 = follow('ws2')
    await vi.advanceTimersByTimeAsync(0)
    expect(state().running.map((r) => [r.wsId, r.jobId])).toEqual([['ws1', 'j-ws1'], ['ws2', 'j-ws2']])

    stop2()
    expect(state().running.map((r) => r.wsId)).toEqual(['ws1'])
    stop1()
    const reads = list.mock.calls.length
    await vi.advanceTimersByTimeAsync(IDLE_MS * 2)
    expect(list).toHaveBeenCalledTimes(reads)
    expect(state().running).toEqual([])
  })

  it('says how far an import has got', () => {
    expect(importProgress(row())).toEqual({ label: 'Applying the changes… 4,000 of 10,000 rows', pct: 40 })
    expect(importProgress(row({ phase: 'parse', progress: 0 }))).toEqual({ label: 'Reading the file… 10,000 rows so far', pct: null })
    expect(importProgress(row({ status: 'pending', queuedAhead: 2 }))).toEqual({ label: 'Waiting to start…', pct: null })
    expect(importProgress(row({ status: 'pending', phase: null }))).toEqual({ label: 'Starting…', pct: null })
  })
})
