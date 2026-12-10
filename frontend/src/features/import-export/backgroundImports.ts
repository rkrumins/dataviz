/**
 * Imports running on the server, followed app-wide.
 *
 * An import runs on the server's workers for minutes, whether or not its dialog stays open. So
 * whoever started one is free to close the dialog, change page or reload, and whoever else can see
 * the draft it writes into should know it is being written: the imports tray (`ImportTray`) lists
 * every import queued or running that the person may see, by graph and draft, and the canvas's bar
 * says when one is writing into the graph it shows (`ImportingChip`).
 *
 * The server's list (`listRunningImports`) is the one source, so this holds after a reload, in
 * every tab and on another device. Each workspace followed (`useFollowImports`: the tray follows
 * the active one, a canvas its own) is read every 5 s while an import runs in it, every minute
 * otherwise, and not while the tab is hidden; `refreshImports` reads them at once. An import that
 * leaves the list is read once more, to see how it ended:
 *   - one into the draft the canvas is on has the canvas read the draft again;
 *   - one the person started stays in the tray as finished, until dismissed, and the tray says how
 *     it ended (`onImportEnded`).
 * An import a dialog shows is the dialog's: the tray leaves it out (`useShownImport`), and an end
 * the dialog saw (`importTold`) is told there alone.
 */
import { useEffect } from 'react'
import { create } from 'zustand'
import {
  getImport, jobProgressText, listRunningImports, queuePosition, TERMINAL, whileHidden, type Job, type RunningImport,
} from '@/services/importExportApiService'
import { useAuthStore } from '@/store/auth'
import { useBranchStore } from '@/store/branchStore'
import { rereadImportedDraft } from './rereadImportedDraft'

/** An import as the tray holds it: with the workspace it runs in. */
export interface BackgroundImport extends RunningImport {
  wsId: string
}

/** An import the person started, seen to end while followed here. */
export interface FinishedImport extends BackgroundImport {
  /** When it was seen to end, here. */
  endedAt: number
}

interface BackgroundImportsState {
  /** The followed workspaces' imports queued or running, oldest first in each, as last read. */
  running: BackgroundImport[]
  /** Newest first. */
  finished: FinishedImport[]
  /** Those an open dialog shows: the tray leaves them to it. */
  shown: string[]
  /** The import the tray's dialog is asked to show (from the tray, or the canvas's chip). */
  showing: BackgroundImport | null
}

export const useBackgroundImports = create<BackgroundImportsState>(() => ({
  running: [], finished: [], shown: [], showing: null,
}))

/** How often the list is read while an import runs, and while none does. */
export const BUSY_MS = 5_000
export const IDLE_MS = 60_000

const currentUser = () => useAuthStore.getState().user?.id ?? null

/** Whether ``row`` was started by the person signed in. */
export function startedByMe(row: Pick<RunningImport, 'startedBy'>): boolean {
  const user = currentUser()
  return !!user && row.startedBy === user
}

/** How far an import has got, in words, and the percent of its rows applied once it applies them. */
export function importProgress(job: Job): { label: string; pct: number | null } {
  if (queuePosition(job)) return { label: 'Waiting to start…', pct: null }
  if (job.status !== 'running') return { label: 'Starting…', pct: null }
  const applying = job.phase === 'nodes' || job.phase === 'edges'
  return {
    label: jobProgressText(job) ?? 'Reconciling changes…',
    pct: applying && job.progress != null ? Math.min(99, Math.max(0, Math.round(job.progress))) : null,
  }
}

// ── Following ────────────────────────────────────────────────────────────────

/** The workspaces followed, and by how many. */
const followed = new Map<string, number>()
let loop: AbortController | null = null
/** Ends the wait for the next read. */
let wake: (() => void) | null = null
/** Asked for a read while one was under way: the next one starts at once. */
let asked = false
/** Imports whose end a dialog showed: nothing more is said of them here. */
const told = new Set<string>()
const listeners = new Set<(f: FinishedImport) => void>()

function nap(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    const done = () => {
      clearTimeout(timer)
      signal.removeEventListener('abort', done)
      if (wake === done) wake = null
      resolve()
    }
    const timer = setTimeout(done, ms)
    signal.addEventListener('abort', done)
    wake = done
  })
}

function run(): void {
  if (loop) return
  const ctl = new AbortController()
  loop = ctl
  void (async () => {
    while (!ctl.signal.aborted) {
      if (typeof document !== 'undefined' && document.hidden) await whileHidden(ctl.signal)
      if (ctl.signal.aborted) return
      asked = false
      await Promise.all([...followed.keys()].map(async (wsId) => {
        try {
          const rows = await listRunningImports(wsId)
          if (!ctl.signal.aborted && followed.has(wsId)) seen(wsId, rows)
        } catch { /* read again at the next turn */ }
      }))
      if (ctl.signal.aborted) return
      if (!asked) await nap(useBackgroundImports.getState().running.length ? BUSY_MS : IDLE_MS, ctl.signal)
    }
  })()
}

/** The list as just read for ``wsId``: those gone from it have ended (or are no longer visible). */
function seen(wsId: string, rows: RunningImport[]): void {
  const before = useBackgroundImports.getState().running.filter((r) => r.wsId === wsId)
  useBackgroundImports.setState((s) => ({
    running: [...s.running.filter((r) => r.wsId !== wsId), ...rows.map((r) => ({ ...r, wsId }))],
  }))
  const still = new Set(rows.map((r) => r.jobId))
  for (const gone of before) if (!still.has(gone.jobId)) void settle(gone)
}

/** How an import that left the list ended, for the canvas on its draft and for whoever started it. */
async function settle(row: BackgroundImport): Promise<void> {
  if (told.delete(row.jobId)) return
  const onCanvas = () => !!row.branchId && useBranchStore.getState().currentBranchId === row.branchId
  const mine = startedByMe(row)
  if (!mine && !onCanvas()) return
  let job: Job
  try {
    job = await getImport(row.wsId, row.graphId, row.jobId)
  } catch {
    return                                       // its draft went, or it is no longer the person's to see
  }
  if (!TERMINAL.includes(job.status)) return     // still running: the list will hold it again
  if (told.delete(row.jobId) || useBackgroundImports.getState().shown.includes(row.jobId)) return
  if (onCanvas()) rereadImportedDraft()
  if (!mine) return
  const f: FinishedImport = { ...row, ...job, endedAt: Date.now() }
  useBackgroundImports.setState((s) => ({ finished: [f, ...s.finished.filter((x) => x.jobId !== f.jobId)] }))
  for (const fn of listeners) fn(f)
}

/** Follow the imports running in ``wsId`` until the returned stop is called. */
export function followImports(wsId: string): () => void {
  const fresh = !followed.has(wsId)
  followed.set(wsId, (followed.get(wsId) ?? 0) + 1)
  if (!loop) run()                                 // its first read includes this workspace
  else if (fresh) refreshImports()
  return () => {
    const n = (followed.get(wsId) ?? 1) - 1
    if (n > 0) {
      followed.set(wsId, n)
      return
    }
    followed.delete(wsId)
    useBackgroundImports.setState((s) => ({ running: s.running.filter((r) => r.wsId !== wsId) }))
    if (!followed.size) {
      loop?.abort()
      loop = null
    }
  }
}

export function useFollowImports(wsId: string | null | undefined): void {
  useEffect(() => (wsId ? followImports(wsId) : undefined), [wsId])
}

/** Read the followed workspaces' imports now, not at the next turn: one was just started. */
export function refreshImports(): void {
  asked = true
  wake?.()
}

/** Called with each import the person started as it is seen to end here. Returns the unsubscribe. */
export function onImportEnded(fn: (f: FinishedImport) => void): () => void {
  listeners.add(fn)
  return () => { listeners.delete(fn) }
}

// ── What the app calls ───────────────────────────────────────────────────────

/** A dialog showed how import ``jobId`` ended: the tray says nothing more of it. */
export function importTold(jobId: string): void {
  if (useBackgroundImports.getState().running.some((r) => r.jobId === jobId)) told.add(jobId)
}

export function dismissImport(jobId: string): void {
  useBackgroundImports.setState((s) => ({ finished: s.finished.filter((f) => f.jobId !== jobId) }))
}

/** Open the tray's Import dialog on ``row``: how it is getting on, or how it ended. */
export function showImport(row: BackgroundImport | null): void {
  useBackgroundImports.setState({ showing: row })
}

/** While a dialog shows import ``jobId``, the tray leaves it out. */
export function useShownImport(jobId: string | null | undefined): void {
  useEffect(() => {
    if (!jobId) return
    useBackgroundImports.setState((s) => ({ shown: [...s.shown, jobId] }))
    return () => {
      useBackgroundImports.setState((s) => {
        const i = s.shown.indexOf(jobId)
        return i < 0 ? s : { shown: [...s.shown.slice(0, i), ...s.shown.slice(i + 1)] }
      })
    }
  }, [jobId])
}
