/**
 * ImportTray — the imports running on the server, wherever the person is in the app.
 *
 * An import takes minutes and runs on the server whether or not its dialog stays open. Once the
 * dialog closes — or the person goes on working, changes page, or reloads — the import shows here,
 * bottom right above the exports: every import queued or running in the workspace that the person
 * may see, by graph and then by draft, with who started it and how far it has got. One the person
 * started stays once it ends, saying how (a toast says so too), with Review changes, until
 * dismissed. Clicking an import opens the Import dialog on it: how it is getting on, or how it
 * ended. It minimises to a pill with the overall progress, and opens again when another starts.
 *
 * Page chrome, not an overlay, like the export tray: it sits above it (and so above the canvas dock,
 * a trace and the assistant's bubble), and publishes its height
 * (`--import-tray-height`) so the notification stack starts above both. Mounted once, by AppLayout,
 * and only there does it follow the active workspace's imports.
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { AnimatePresence, motion } from 'framer-motion'
import { AlertTriangle, CheckCircle2, ChevronDown, ChevronUp, UploadCloud, X } from 'lucide-react'
import { cn } from '@/lib/utils'
import { useAppNotifications } from '@/components/ui/notifications'
import { remember, remembered, resumeNote, type ImportSummary } from '@/services/importExportApiService'
import { useAuthStore } from '@/store/auth'
import { useBranchStore } from '@/store/branchStore'
import { useWorkspacesStore } from '@/store/workspaces'
import { useVersioningPanelStore } from '@/store/versioningPanelStore'
import {
  dismissImport, importProgress, onImportEnded, showImport, startedByMe, useBackgroundImports, useFollowImports,
  type BackgroundImport, type FinishedImport,
} from './backgroundImports'
import { ProgressRing } from './ExportProgress'
import { ImportDialog } from './ImportDialog'
import { rereadImportedDraft } from './rereadImportedDraft'
import { failureText } from './useImportRun'

/** When the tray was minimised: it stays a pill until an import newer than that starts. */
const MINIMISED = 'import-tray:minimised-at'
const GAP_PX = 12

type TrayImport = BackgroundImport | FinishedImport
const isFinished = (row: TrayImport): row is FinishedImport => 'endedAt' in row

export function ImportTray() {
  const wsId = useWorkspacesStore((s) => s.activeWorkspaceId)
  useFollowImports(wsId)
  const running = useBackgroundImports((s) => s.running)
  const finished = useBackgroundImports((s) => s.finished)
  const shown = useBackgroundImports((s) => s.shown)
  const showing = useBackgroundImports((s) => s.showing)
  // Finished ones are the signed-in person's own: another who signed in here since sees none.
  const userId = useAuthStore((s) => s.user?.id ?? null)
  const items = useMemo(
    () => [...running, ...finished.filter((f) => f.startedBy === userId)].filter((r) => !shown.includes(r.jobId)),
    [running, finished, shown, userId],
  )
  const [minimisedAt, setMinimisedAt] = useState<number | null>(() => Number(remembered(MINIMISED)) || null)
  const ref = useRef<HTMLDivElement>(null)
  useTrayReservation(ref)
  const openDraft = useOpenImportedDraft()
  useEndNotices(openDraft)

  const newest = Math.max(0, ...items.map((r) => Date.parse(r.createdAt ?? '') || 0))
  const minimised = minimisedAt != null && newest <= minimisedAt
  const minimise = (on: boolean) => {
    const at = on ? Date.now() : null
    setMinimisedAt(at)
    remember(MINIMISED, at ? String(at) : null)
  }
  const working = items.filter((r) => !isFinished(r))
  const known = working.map((r) => importProgress(r).pct).filter((p): p is number => p != null)
  const overall = known.length && known.length === working.length
    ? Math.floor(known.reduce((a, b) => a + b, 0) / known.length) : null

  return (
    <>
      <div ref={ref} className="fixed right-6 z-40 flex flex-col items-end pointer-events-none"
        style={{ bottom: 'calc(1.5rem + var(--canvas-dock-height, 0px) + var(--canvas-trace-height, 0px) + var(--assistant-launcher-height, 0px) + var(--export-tray-height, 0px))' }}>
        <AnimatePresence mode="wait" initial={false}>
          {items.length > 0 && (minimised ? (
            <motion.button key="pill" type="button" onClick={() => minimise(false)}
              initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: 8 }}
              aria-label={working.length ? `Show imports, ${working.length} running` : 'Show imports'}
              className="pointer-events-auto flex items-center gap-2.5 pl-1.5 pr-3.5 py-1.5 rounded-full bg-canvas-elevated border border-glass-border shadow-xl shadow-black/15 hover:shadow-2xl transition-shadow">
              <span className="relative w-8 h-8 flex-shrink-0">
                <span className="absolute inset-[3px] rounded-full bg-gradient-to-br from-indigo-500 to-violet-600 text-white flex items-center justify-center">
                  <UploadCloud className="w-3.5 h-3.5" />
                </span>
                {working.length > 0 && <ProgressRing pct={overall} />}
              </span>
              <span className="text-xs font-semibold text-ink tabular-nums">
                {working.length ? `Importing${overall != null ? ` · ${overall}%` : '…'}` : 'Imports'}
              </span>
              <ChevronUp className="w-3.5 h-3.5 text-ink-muted" />
            </motion.button>
          ) : (
            <motion.section key="panel" aria-label="Imports"
              initial={{ opacity: 0, y: 12, scale: 0.98 }} animate={{ opacity: 1, y: 0, scale: 1 }}
              exit={{ opacity: 0, y: 8, scale: 0.98 }} transition={{ type: 'spring', damping: 24, stiffness: 300 }}
              className="pointer-events-auto w-[22rem] max-w-[calc(100vw-3rem)] rounded-2xl overflow-hidden bg-canvas-elevated border border-glass-border shadow-2xl shadow-black/20">
              <header className="flex items-center gap-3 px-4 py-3 border-b border-glass-border bg-gradient-to-r from-indigo-500/[0.06] via-violet-500/[0.04] to-transparent">
                <span className="w-8 h-8 rounded-xl bg-gradient-to-br from-indigo-500 to-violet-600 flex items-center justify-center text-white shadow-md shadow-indigo-500/25 flex-shrink-0">
                  <UploadCloud className="w-4 h-4" />
                </span>
                <div className="min-w-0 flex-1">
                  <h2 className="text-sm font-semibold text-ink">Imports</h2>
                  <p className="text-[11px] text-ink-muted">
                    {working.length ? `${working.length} running on the server` : 'Recent imports'}
                  </p>
                </div>
                <button type="button" onClick={() => minimise(true)} aria-label="Minimise imports"
                  className="p-1.5 rounded-lg text-ink-muted hover:text-ink hover:bg-black/5 dark:hover:bg-white/5 transition-colors">
                  <ChevronDown className="w-4 h-4" />
                </button>
              </header>
              <div className="max-h-[min(24rem,50vh)] overflow-y-auto">
                {byGraph(items).map(([key, rows]) => (
                  <GraphGroup key={key} rows={rows} onReview={openDraft} />
                ))}
              </div>
            </motion.section>
          ))}
        </AnimatePresence>
      </div>
      {showing && <TrayDialog key={showing.jobId} row={showing} onReview={openDraft} />}
    </>
  )
}

/** The imports by graph, each graph's by draft, in the order they started. */
function byGraph(rows: TrayImport[]): [string, TrayImport[]][] {
  const groups = new Map<string, TrayImport[]>()
  for (const r of rows) {
    const key = `${r.wsId}:${r.graphId}`
    groups.set(key, [...(groups.get(key) ?? []), r])
  }
  return [...groups].map(([key, list]) => [key, list.sort((a, b) =>
    (a.branchName ?? '').localeCompare(b.branchName ?? '') || (a.createdAt ?? '').localeCompare(b.createdAt ?? ''))])
}

function GraphGroup({ rows, onReview }: { rows: TrayImport[]; onReview: (row: TrayImport) => void }) {
  const { wsId, dataSourceId } = rows[0]
  const label = useWorkspacesStore((s) => s.workspaces.find((w) => w.id === wsId)?.dataSources
    ?.find((d) => d.id === dataSourceId)?.label)
  return (
    <section aria-label={label ?? 'Graph'}>
      <h3 className="px-4 pt-2.5 pb-1 text-[10px] font-semibold uppercase tracking-wider text-ink-muted">{label ?? 'Graph'}</h3>
      <ul className="divide-y divide-glass-border">
        <AnimatePresence initial={false}>
          {rows.map((r) => <TrayItem key={r.jobId} row={r} onReview={onReview} />)}
        </AnimatePresence>
      </ul>
    </section>
  )
}

function TrayItem({ row, onReview }: { row: TrayImport; onReview: (row: TrayImport) => void }) {
  const done = isFinished(row)
  const failed = done && row.status !== 'completed'
  const changes = done ? changeCount(row) : 0
  const progress = done ? null : importProgress(row)
  const note = done ? null : resumeNote(row)
  const who = startedByMe(row) ? 'you' : row.startedByName ?? 'someone else'
  return (
    <motion.li layout initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0 }}
      className="group relative px-4 py-3">
      <button type="button" onClick={() => showImport(row)}
        aria-label={`${row.branchName || 'Draft'}: ${done ? (failed ? 'failed' : 'finished') : progress!.label}. Show the import`}
        className="w-full text-left flex items-start gap-3 rounded-lg -m-1 p-1 hover:bg-black/[0.03] dark:hover:bg-white/[0.04] transition-colors">
        <span className={cn('mt-0.5 w-7 h-7 rounded-lg flex items-center justify-center flex-shrink-0',
          failed ? 'bg-rose-50 dark:bg-rose-950/30 text-rose-500'
            : done ? 'bg-emerald-50 dark:bg-emerald-950/30 text-emerald-500'
              : 'relative bg-indigo-50 dark:bg-indigo-950/30 text-indigo-500')}>
          {failed ? <AlertTriangle className="w-3.5 h-3.5" /> : done ? <CheckCircle2 className="w-3.5 h-3.5" />
            : <><UploadCloud className="w-3.5 h-3.5" /><ProgressRing pct={progress!.pct} thin /></>}
        </span>
        <span className="min-w-0 flex-1 pr-5">
          <span className="block text-xs font-semibold text-ink truncate">{row.branchName || 'Draft'}</span>
          <span className="block text-[11px] text-ink-muted truncate">Started by {who}</span>
          <span className={cn('block text-[11px] mt-0.5', failed ? 'text-rose-600 dark:text-rose-400 line-clamp-2' : 'text-ink truncate')}>
            {failed ? failureText(row) : done ? endedText(row, changes) : progress!.label}
          </span>
          {note && <span className="block text-[11px] text-amber-600 dark:text-amber-400 mt-0.5">{note}</span>}
          {progress?.pct != null && (
            <span className="mt-1.5 block h-1 rounded-full bg-black/5 dark:bg-white/5 overflow-hidden">
              <span role="progressbar" aria-valuenow={progress.pct} aria-valuemin={0} aria-valuemax={100}
                className="block h-full rounded-full bg-gradient-to-r from-indigo-400 to-indigo-600 transition-[width]"
                style={{ width: `${progress.pct}%` }} />
            </span>
          )}
        </span>
      </button>
      {done && (
        <>
          <button type="button" onClick={() => dismissImport(row.jobId)} aria-label="Dismiss"
            className="absolute right-3 top-3 p-1 rounded-md text-ink-muted hover:text-ink hover:bg-black/5 dark:hover:bg-white/5 transition-colors">
            <X className="w-3.5 h-3.5" />
          </button>
          {!failed && changes > 0 && row.branchId && (
            <button type="button" onClick={() => onReview(row)}
              className="ml-10 mt-2 px-2.5 py-1 rounded-lg text-[11px] font-semibold text-indigo-600 dark:text-indigo-400 hover:bg-indigo-50 dark:hover:bg-indigo-950/30 transition-colors">
              Review changes
            </button>
          )}
        </>
      )}
    </motion.li>
  )
}

const changeCount = (row: FinishedImport) => {
  const s = row.summary as ImportSummary | null | undefined
  return s ? s.new + s.updated + s.deleted : 0
}

/** "1,204 new, 30 updated" — what a finished import changed, or that it changed nothing. */
function endedText(row: FinishedImport, changes: number): string {
  const s = row.summary as ImportSummary | null | undefined
  if (!s || !changes) return 'Finished: nothing changed'
  const did = ([['new', s.new], ['updated', s.updated], ['deleted', s.deleted]] as const)
    .filter(([, n]) => n > 0).map(([k, n]) => `${n.toLocaleString()} ${k}`)
  return `Finished: ${did.join(', ')}`
}

/** The draft an import wrote into, with its Changes open: read again when the canvas is on it,
 *  else its view opened on it through its link, else its data source's drafts. Through the link on
 *  the view the person is on too: the canvas's link and its draft move together, where switching
 *  the draft alone left the link naming the draft it left, and the canvas went back to that one. */
function useOpenImportedDraft(): (row: TrayImport) => void {
  const navigate = useNavigate()
  // Where the person is when they ask, not when the toast that asks was raised.
  const { pathname } = useLocation()
  const here = useRef(pathname)
  useEffect(() => { here.current = pathname }, [pathname])
  return useCallback((row: TrayImport) => {
    if (!row.branchId) return
    if (row.viewId) {
      useVersioningPanelStore.getState().openPanel('changes')
      if (here.current === `/views/${row.viewId}` && useBranchStore.getState().currentBranchId === row.branchId) {
        rereadImportedDraft()
      } else {
        navigate(`/views/${encodeURIComponent(row.viewId)}?branch=${encodeURIComponent(row.branchId)}`)
      }
    } else if (row.dataSourceId) {
      navigate(`/workspaces/${encodeURIComponent(row.wsId)}?ds=${encodeURIComponent(row.dataSourceId)}&dstab=versioning`)
    }
  }, [navigate])
}

/** A toast as an import the person started ends: how, with the way on to its changes. */
function useEndNotices(openDraft: (row: TrayImport) => void) {
  const { notify } = useAppNotifications()
  useEffect(() => onImportEnded((f) => {
    const what = f.branchName ? `The import into ${f.branchName}` : 'Your import'
    if (f.status !== 'completed') {
      notify('error', `${what} failed`, undefined, 12_000, failureText(f))
      return
    }
    const changes = changeCount(f)
    notify('success', `${what} finished`,
      changes && f.branchId ? { label: 'Review changes', onClick: () => openDraft(f) } : undefined,
      12_000, changes ? endedText(f, changes).replace('Finished: ', '') : 'Nothing changed.')
  }), [notify, openDraft])
}

/** The Import dialog on an import the tray or the canvas's chip asked to show. */
function TrayDialog({ row, onReview }: { row: BackgroundImport; onReview: (row: TrayImport) => void }) {
  // An import that ended well while shown here: the canvas reads it again as this closes.
  const imported = useRef(false)
  const close = () => {
    showImport(null)
    if (imported.current) rereadImportedDraft()
  }
  return (
    <ImportDialog wsId={row.wsId} graphId={row.graphId} branchId={row.branchId ?? undefined}
      viewId={row.viewId ?? undefined} jobId={row.jobId}
      onClose={close}
      onImported={() => { imported.current = true }}
      onReviewChanges={() => {
        showImport(null)
        onReview(row)
      }}
    />
  )
}

/** The tray's height, for the notification stack to start above it; none while it is empty. */
function useTrayReservation(ref: React.RefObject<HTMLDivElement | null>) {
  useLayoutEffect(() => {
    const el = ref.current
    if (!el) return
    const root = document.documentElement
    const publish = () => {
      if (el.offsetHeight) root.style.setProperty('--import-tray-height', `${el.offsetHeight + GAP_PX}px`)
      else root.style.removeProperty('--import-tray-height')
    }
    publish()
    const ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(publish) : null
    ro?.observe(el)
    return () => {
      ro?.disconnect()
      root.style.removeProperty('--import-tray-height')
    }
  }, [ref])
}
