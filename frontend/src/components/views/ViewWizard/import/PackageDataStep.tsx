/**
 * The Data step of importing a view with its data: the package's graph data goes into a new draft
 * of the target data source, before the view is checked against it.
 *
 * Before it starts, it says what it will do there — the import's dry run against what is
 * published: what it adds, updates and removes, each removal by name. It starts when the person
 * says so (it opens a draft and writes into it), then follows the import job (the rows read, then
 * those applied) and shows what it did: new, updated, removed, unchanged, and anything it couldn't
 * apply. A package's data adds and updates; it removes only what its source deleted since an
 * earlier package of its view, and only when asked — never what exists only here, nor what was
 * changed here since. Nothing is live until the draft is published, and the draft is named for
 * where the data came from ("Promote: Sales v12 from dev"). The job reads the package where it was
 * uploaded, so another target takes it into a draft of its own, until the upload expires (a day
 * after it was sent): then the file is chosen again.
 */
import { useEffect, useState, type ReactNode } from 'react'
import {
  AlertTriangle, ArrowRight, CheckCircle2, DatabaseZap, Equal, FileUp, GitPullRequestDraft, Loader2, Lock,
  Minus, Pencil, Plus, RefreshCw,
} from 'lucide-react'
import { cn } from '@/lib/utils'
import { queuePosition, resumeNote, type ImportPreviewRow, type Job } from '@/services/importExportApiService'
import { previewPackageData } from '@/services/viewTransferApiService'
import { pluralize } from '@/features/view-transfer/format'
import { Switch } from '@/components/ui/Switch'
import { sameDataTarget, useImportSession, type ExistingDataTarget } from './importSession'
import { useDraftStaging } from './useDraftStaging'
import { PreviewRowLabel } from '@/features/import-export/PreviewRowLabel'
import { ImportForecast, Tile } from '@/features/import-export/ImportForecast'
import type { ForecastState } from '@/features/import-export/forecast'

/** Past this many things removed (with what goes with them), the person confirms first. */
export const CONFIRM_REMOVALS_AT = 25

/** The import's dry run for this target, asked again when the target or the removals choice
 *  changes, while `enabled`. */
function useDataForecast(uploadId: string | undefined, target: ExistingDataTarget, carry: boolean, enabled: boolean) {
  const [asked, setAsked] = useState(0)
  const { workspaceId, dataSourceId, viewId } = target
  // Each answer is kept with the question it answers: a newer question reads as loading.
  const question = JSON.stringify([uploadId, workspaceId, dataSourceId, viewId ?? null, carry, asked])
  const [answer, setAnswer] = useState<{ question: string; state: ForecastState } | null>(null)
  useEffect(() => {
    if (!enabled || !uploadId) return
    let live = true
    previewPackageData(uploadId, { workspaceId, dataSourceId, viewId, carryRemovals: carry })
      .then((result) => { if (live) setAnswer({ question, state: { status: 'ready', result } }) })
      .catch((err) => {
        if (live) {
          setAnswer({ question, state: { status: 'error', message: err instanceof Error ? err.message : 'The check failed.' } })
        }
      })
    return () => { live = false }
  }, [question, uploadId, workspaceId, dataSourceId, viewId, carry, enabled])
  const state: ForecastState = answer?.question === question ? answer.state : { status: 'loading' }
  return { state, retry: () => setAsked(n => n + 1) }
}

/** "Read 12,000 rows · applied 4,000 of 12,000" for the data's import job, as far as it has got. */
function dataProgress(job: Job | null | undefined): string | null {
  if (job?.status !== 'running' || !job.total) return null
  const read = `Read ${job.total.toLocaleString()} rows`
  return job.phase === 'nodes' || job.phase === 'edges'
    ? `${read} · applied ${(job.processed ?? 0).toLocaleString()} of ${job.total.toLocaleString()}`
    : read
}

export function PackageDataStep({ target, targetLabel, onChooseFileAgain }: {
  target: ExistingDataTarget
  targetLabel: string
  /** Back to the File step, the file set aside: its upload expired, and a fresh one is needed. */
  onChooseFileAgain: () => void
}) {
  const session = useImportSession()!
  const staging = useDraftStaging(target.workspaceId, target.dataSourceId)
  const { data, pkg, view } = session
  const info = pkg?.info
  const nodes = info?.data?.nodes ?? null
  const edges = info?.data?.edges ?? null
  // Named for where it came from, as the server names one asked for without a name.
  const from = session.inspect?.bundle?.generator?.environment || null
  const viewName = view?.metadata.name ?? 'view'
  const draftName = from ? `Promote: ${viewName}${view?.version ? ` v${view.version}` : ''} from ${from}` : `Import: ${viewName}`
  const removals = info?.data?.removals ?? null
  const removable = removals ? removals.nodes + removals.edges : 0
  const [carry, setCarry] = useState(false)
  // A confirmation holds for the removals it was given for: another count asks again.
  const [confirmedFor, setConfirmedFor] = useState<string | null>(null)
  // What's shown is only ever about this target: a try elsewhere (the person went back and chose
  // another) doesn't count here.
  const mine = data.target && sameDataTarget(data.target, target) ? data : null
  const queued = queuePosition(mine?.job)
  const progress = dataProgress(mine?.job)
  const resumed = resumeNote(mine?.job)
  const waiting = !mine?.preview && !mine?.running && !mine?.expired && !mine?.error
  const forecast = useDataForecast(pkg?.uploadId, target, carry && removable > 0, waiting && staging.allowed)
  const ready = forecast.state.status === 'ready' ? forecast.state.result : null
  const removing = ready && !ready.tooLarge
    ? ready.summary.deleted + (ready.removedWith?.nodes ?? 0) + (ready.removedWith?.edges ?? 0)
    : 0
  const mustConfirm = carry && removing >= CONFIRM_REMOVALS_AT
  const confirmed = confirmedFor === `${removing}`
  const start = () => void session.startData({ ...target, draftName, carryRemovals: carry && removable > 0 })

  const heading = (
    <div>
      <h3 className="text-xl font-bold text-ink">Bring in the data</h3>
      <p className="text-sm text-ink-muted mt-0.5">
        The package’s data goes into a new draft of {targetLabel}. The view follows it there, and nothing is live until the draft is published.
      </p>
    </div>
  )

  if (!mine && !staging.checking && (!staging.versioned || !staging.allowed)) {
    return (
      <div className="space-y-5">
        {heading}
        <Notice tone="slate" icon={<Lock className="w-5 h-5" />}
          title={staging.versioned ? 'You can’t open drafts on this data source' : 'This data source isn’t under version control'}>
          <p>
            {staging.versioned
              ? 'Bringing data into a draft of it needs permission to manage it. Ask a workspace admin, or go back and choose another data source.'
              : 'A package’s data can only arrive through a draft, so it needs a data source under version control. Go back and choose another, or import just the view from the File step.'}
          </p>
        </Notice>
      </div>
    )
  }

  return (
    <div className="space-y-5">
      {heading}

      <div className="rounded-2xl border border-glass-border bg-canvas-elevated overflow-hidden">
        <div className="flex items-center gap-3 px-4 py-3">
          <span className="w-9 h-9 rounded-xl bg-violet-500/10 text-violet-500 flex items-center justify-center shrink-0">
            <DatabaseZap className="w-4.5 h-4.5" />
          </span>
          <div className="min-w-0 flex-1">
            <p className="text-sm font-semibold text-ink">
              {nodes !== null && edges !== null
                ? `${pluralize(nodes, 'entity', 'entities')} and ${pluralize(edges, 'relationship')}`
                : 'The package’s data'}
            </p>
            <p className="text-[11px] text-ink-muted">
              {info?.scope === 'source' ? 'The whole data source it was exported from' : 'The entities of the view'}
              {info?.data?.version === 'draft' ? ', as it was in a draft there' : ', as published there'}
            </p>
          </div>
          <ArrowRight className="w-4 h-4 text-ink-muted shrink-0" />
          <div className="min-w-0 text-right">
            <p className="inline-flex items-center gap-1.5 text-xs font-semibold text-ink">
              <GitPullRequestDraft className="w-3.5 h-3.5 text-indigo-500" />
              <span className="truncate max-w-[16rem]" title={mine?.started?.draftName ?? draftName}>{mine?.started?.draftName ?? draftName}</span>
            </p>
            <p className="text-[11px] text-ink-muted truncate max-w-[18rem]">A new draft of {targetLabel}</p>
          </div>
        </div>
      </div>

      {mine?.preview ? (
        <DataImported />
      ) : mine?.running ? (
        <div className="py-10 flex flex-col items-center gap-4 text-center">
          <div className="relative w-16 h-16">
            <div className="absolute inset-0 rounded-full bg-violet-500/10 animate-ping" />
            <div className="relative w-16 h-16 rounded-full bg-violet-50 dark:bg-violet-950/40 flex items-center justify-center">
              <Loader2 className="w-7 h-7 text-violet-500 animate-spin" />
            </div>
          </div>
          <p className="text-sm font-semibold text-ink">
            {!mine.started ? 'Opening the draft…' : mine.job?.status === 'running' ? 'Bringing in the data…' : 'Waiting to start…'}
          </p>
          {queued && <p className="text-[11px] text-ink-muted -mt-2">{queued}</p>}
          {progress && <p className="text-[11px] font-medium text-ink-secondary tabular-nums -mt-2">{progress}</p>}
          {resumed && <p className="text-[11px] text-ink-muted -mt-2">{resumed}</p>}
          <p className="text-[11px] text-ink-muted max-w-sm">
            Each entity is matched to what’s already here: new ones are added, changed ones updated. You can keep this open; it runs on the server.
          </p>
        </div>
      ) : mine?.expired ? (
        <Notice tone="amber" icon={<AlertTriangle className="w-5 h-5" />} title="The package’s upload has expired">
          <p>
            The server keeps an uploaded package for a day, and this one has run out of time. Choose the file again: it goes
            up afresh, and its data comes in from there.
            {mine.started ? ` What already arrived stays in “${mine.started.draftName}”.` : ''}
          </p>
          <ActionButton icon={<FileUp className="w-4 h-4" />} onClick={onChooseFileAgain}>Choose the file again</ActionButton>
        </Notice>
      ) : mine?.error ? (
        <Notice tone="rose" icon={<AlertTriangle className="w-5 h-5" />} title="The data couldn’t be brought in">
          <p>{mine.error}</p>
          {mine.started && (
            <p>
              It runs again into the same draft, “{mine.started.draftName}”, so nothing that did arrive is brought in twice. The draft is yours either way: abandon it from its data source if nothing in it is needed.
            </p>
          )}
          <ActionButton icon={<RefreshCw className="w-4 h-4" />} onClick={start}>Try again</ActionButton>
        </Notice>
      ) : (
        <div className="rounded-2xl border border-glass-border bg-canvas-elevated p-5 space-y-4">
          <div>
            <p className="text-sm font-semibold text-ink">What it will do in {targetLabel}</p>
            <p className="text-[11px] text-ink-muted mt-0.5">
              Checked against what is published there now. Nothing is written until you bring it in, and nothing is live until the draft is published.
            </p>
          </div>
          {removable > 0 && (
            <div className={cn('flex items-start gap-3 rounded-xl border px-4 py-3 transition-colors',
              carry ? 'border-rose-200 dark:border-rose-900/60 bg-rose-50/40 dark:bg-rose-950/15' : 'border-glass-border')}>
              <div className="min-w-0 flex-1">
                <label htmlFor="carry-removals" className="text-xs font-semibold text-ink cursor-pointer">
                  Also remove what was deleted in {from ?? 'its source'}
                </label>
                <p id="carry-removals-help" className="text-[11px] text-ink-muted mt-0.5 leading-relaxed">
                  {removals!.nodes > 0 && pluralize(removals!.nodes, 'entity', 'entities')}
                  {removals!.nodes > 0 && removals!.edges > 0 && ' and '}
                  {removals!.edges > 0 && pluralize(removals!.edges, 'relationship')}
                  {' '}the view held when it was last packaged {removable === 1 ? 'was' : 'were'} deleted there since. Only
                  those are removed here: anything that exists only here, or was changed here since, stays.
                </p>
              </div>
              <Switch id="carry-removals" size="sm" checked={carry} onChange={setCarry} aria-describedby="carry-removals-help" />
            </div>
          )}
          <ImportForecast state={forecast.state} where={targetLabel} onRetry={forecast.retry} />
          {mustConfirm && (
            <label className="flex items-start gap-2.5 rounded-xl border border-rose-200 dark:border-rose-900/60 bg-rose-50/50 dark:bg-rose-950/20 px-4 py-3 cursor-pointer">
              <input type="checkbox" checked={confirmed} onChange={(e) => setConfirmedFor(e.target.checked ? `${removing}` : null)}
                className="mt-0.5 rounded border-rose-300 text-rose-600 focus:ring-rose-500" />
              <span className="text-[11px] text-rose-800 dark:text-rose-200 leading-relaxed">
                <span className="font-semibold">Remove {removing.toLocaleString()} things in the draft.</span> I’ve checked what it
                removes; the draft’s review still shows each one before anything is published.
              </span>
            </label>
          )}
          <div className="flex items-center justify-between gap-4 pt-1">
            <p className="text-[11px] text-ink-muted max-w-md leading-relaxed">
              {carry && removable > 0
                ? `It adds and updates, and removes what was deleted in ${from ?? 'its source'}.`
                : 'It only adds and updates: nothing here is removed.'}
              {data.started && !mine
                ? ` It already went into “${data.started.draftName}”, where you chose before: that draft is yours to abandon if nothing in it is needed.`
                : ''}
            </p>
            <button type="button" onClick={start} disabled={mustConfirm && !confirmed}
              className="inline-flex items-center gap-2 px-5 py-2.5 rounded-xl text-sm font-semibold bg-violet-500 text-white hover:bg-violet-600 shadow-sm shadow-violet-500/20 shrink-0 disabled:opacity-40 disabled:cursor-not-allowed">
              <DatabaseZap className="w-4 h-4" /> Bring the data into a draft
            </button>
          </div>
        </div>
      )}
    </div>
  )
}

/** What the data import did, as the canvas's own import shows it. */
function DataImported() {
  const session = useImportSession()!
  const { preview, started } = session.data
  const s = preview?.summary ?? null
  const changes = s ? s.new + s.updated + s.deleted : 0
  const rows = (preview?.sample ?? []).slice(0, 8)
  return (
    <div className="space-y-4">
      <div className="flex items-start gap-3">
        <span className="w-10 h-10 rounded-xl bg-emerald-50 dark:bg-emerald-950/30 text-emerald-500 flex items-center justify-center shrink-0">
          <CheckCircle2 className="w-5 h-5" />
        </span>
        <div>
          <p className="text-sm font-bold text-ink">
            {s && changes === 0 ? 'The data here already matches the package' : 'The data is in the draft'}
          </p>
          <p className="text-[11px] text-ink-muted mt-0.5">
            {s && changes === 0
              ? 'Nothing needed changing. The view is checked against it next.'
              : `In “${started?.draftName}”, and nowhere else yet. Next, the view is checked against it.`}
          </p>
        </div>
      </div>
      {s && (
        <div className={cn('grid gap-3', s.deleted > 0 ? 'grid-cols-5' : 'grid-cols-4')}>
          <Tile n={s.new} label="New" icon={<Plus className="w-4 h-4" />} tone="emerald" />
          <Tile n={s.updated} label="Updated" icon={<Pencil className="w-4 h-4" />} tone="blue" />
          {s.deleted > 0 && <Tile n={s.deleted} label="Removed" icon={<Minus className="w-4 h-4" />} tone="rose" />}
          <Tile n={s.unchanged} label="Unchanged" icon={<Equal className="w-4 h-4" />} tone="slate" />
          <Tile n={s.invalid} label="Needs fixing" icon={<AlertTriangle className="w-4 h-4" />} tone="amber" />
        </div>
      )}
      {s && s.invalid > 0 && (
        <p className="flex items-start gap-2 rounded-xl bg-amber-500/[0.07] border border-amber-500/20 px-3 py-2 text-[11px] text-amber-800 dark:text-amber-200">
          <AlertTriangle className="w-3.5 h-3.5 mt-px shrink-0" />
          {pluralize(s.invalid, 'row')} couldn’t be applied; the draft’s import lists why. The view is checked against what did arrive.
        </p>
      )}
      {rows.length > 0 && (
        <div className="rounded-xl border border-glass-border overflow-hidden">
          <p className="px-4 py-2 border-b border-glass-border text-xs font-semibold text-ink bg-black/[0.02] dark:bg-white/[0.02]">A sample of what changed</p>
          <ul className="divide-y divide-glass-border">
            {rows.map(r => <PreviewRow key={r.rowIndex} row={r} />)}
          </ul>
        </div>
      )}
    </div>
  )
}

const ROW_STATUS: Record<string, { label: string; cls: string }> = {
  new: { label: 'New', cls: 'text-emerald-600 dark:text-emerald-400' },
  updated: { label: 'Updated', cls: 'text-blue-600 dark:text-blue-400' },
  deleted: { label: 'Removed', cls: 'text-rose-600 dark:text-rose-400' },
  unchanged: { label: 'Unchanged', cls: 'text-ink-muted' },
  invalid: { label: 'Skipped', cls: 'text-amber-600 dark:text-amber-400' },
}

function PreviewRow({ row }: { row: ImportPreviewRow }) {
  const status = ROW_STATUS[row.status ?? ''] ?? { label: row.status ?? '', cls: 'text-ink-muted' }
  return (
    <li className="flex items-start gap-3 px-4 py-2">
      <div className="min-w-0 flex-1">
        <div className="flex items-baseline gap-2">
          <PreviewRowLabel row={row} />
          <span className="text-[10px] uppercase tracking-wide text-ink-muted shrink-0">{row.kind === 'edge' ? 'relationship' : 'entity'}</span>
        </div>
        {row.status === 'invalid' && row.reasons?.[0] && (
          <p className="text-[11px] text-amber-600 dark:text-amber-400 mt-0.5">{row.reasons[0]}</p>
        )}
      </div>
      <span className={cn('text-[10px] font-semibold uppercase tracking-wide shrink-0 mt-0.5', status.cls)}>{status.label}</span>
    </li>
  )
}

function Notice({ tone, icon, title, children }: {
  tone: 'amber' | 'rose' | 'slate'
  icon: ReactNode
  title: string
  children: ReactNode
}) {
  const cls = {
    amber: 'border-amber-200 dark:border-amber-900 bg-amber-50/50 dark:bg-amber-950/20 text-amber-500',
    rose: 'border-rose-200 dark:border-rose-900 bg-rose-50/50 dark:bg-rose-950/20 text-rose-500',
    slate: 'border-glass-border bg-black/[0.02] dark:bg-white/[0.02] text-ink-muted',
  }[tone]
  return (
    <div className={cn('flex items-start gap-3 rounded-2xl border px-4 py-4', cls)}>
      <span className="mt-0.5 shrink-0">{icon}</span>
      <div className="min-w-0 space-y-2 text-xs text-ink-secondary leading-relaxed">
        <p className="text-sm font-semibold text-ink">{title}</p>
        {children}
      </div>
    </div>
  )
}

function ActionButton({ icon, onClick, children }: { icon: ReactNode; onClick: () => void; children: ReactNode }) {
  return (
    <button type="button" onClick={onClick}
      className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl text-sm font-semibold bg-indigo-500 text-white hover:bg-indigo-600">
      {icon} {children}
    </button>
  )
}
