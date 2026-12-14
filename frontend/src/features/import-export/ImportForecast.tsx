/**
 * What an import will do, before it runs: the server's dry run against the target as published —
 * one plain sentence, its counts, how many entities share no earlier version with the file (their
 * values are set, not merged), what it would remove (each entity by name, each relationship by its
 * ends) and the rows that need fixing. A reader who wants IDs (Technical view, Show entity IDs)
 * gets each removal's, with a copy button. Shared by the view package's Data step and the Import
 * dialog.
 */
import type { ReactNode } from 'react'
import {
  AlertTriangle, CheckCircle2, Equal, Eye, GitMerge, Loader2, Minus, Pencil, Plus, RefreshCw,
} from 'lucide-react'
import { cn } from '@/lib/utils'
import { formatUrnLabel } from '@/lib/urnLabels'
import { useEntityColorSet } from '@/hooks/useEntityVisual'
import { useShowEntityIds } from '@/hooks/useShowEntityIds'
import { CopyableId, EntityTypeTag } from '@/components/panels/shell/EntityRef'
import { ConnectionEnds } from '@/features/versioning/components/ConnectionEnds'
import type { ForecastRemoval } from '@/services/importExportApiService'
import { forecastSentence, type ForecastState } from './forecast'

export type { ForecastState }

const n = (count: number) => count.toLocaleString()

/** The whole forecast, in each of its states. `where` names the target as the sentence reads it;
 *  `onRetry` asks again after an error. */
export function ImportForecast({ state, where, onRetry, className }: {
  state: ForecastState
  where: string
  onRetry?: () => void
  className?: string
}) {
  if (state.status === 'loading') {
    return (
      <div className={cn('space-y-3', className)} aria-busy="true" aria-label="Working out what the import will do">
        <p className="flex items-center gap-2 text-xs text-ink-muted">
          <Loader2 className="w-3.5 h-3.5 animate-spin" /> Working out what it will do…
        </p>
        <div className="grid grid-cols-5 gap-2">
          {Array.from({ length: 5 }, (_, i) => (
            <div key={i} className="h-[74px] rounded-xl border border-glass-border bg-black/[0.03] dark:bg-white/[0.03] animate-pulse" />
          ))}
        </div>
      </div>
    )
  }
  if (state.status === 'error') {
    return (
      <div role="alert" className={cn('flex items-start gap-3 rounded-xl border border-rose-200 dark:border-rose-900 bg-rose-50/50 dark:bg-rose-950/20 px-4 py-3', className)}>
        <AlertTriangle className="w-4 h-4 mt-0.5 shrink-0 text-rose-500" />
        <div className="min-w-0 flex-1 space-y-1">
          <p className="text-xs font-semibold text-ink">Couldn’t work out what it will do</p>
          <p className="text-[11px] text-ink-secondary">{state.message} You can still go ahead: it lands in a draft you review before anything is published.</p>
        </div>
        {onRetry && (
          <button type="button" onClick={onRetry}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold text-rose-700 dark:text-rose-300 hover:bg-rose-100/70 dark:hover:bg-rose-900/30 shrink-0">
            <RefreshCw className="w-3.5 h-3.5" /> Try again
          </button>
        )}
      </div>
    )
  }
  const f = state.result
  if (f.tooLarge) {
    return (
      <div className={cn('flex items-start gap-3 rounded-xl border border-glass-border bg-black/[0.02] dark:bg-white/[0.02] px-4 py-3', className)}>
        <Eye className="w-4 h-4 mt-0.5 shrink-0 text-ink-muted" />
        <p className="text-[11px] text-ink-secondary leading-relaxed">
          <span className="font-semibold text-ink">Too large to preview here.</span> It goes into a draft, and the
          draft’s review shows everything it did before anything is published.
        </p>
      </div>
    )
  }
  const s = f.summary
  const went = (f.removedWith?.nodes ?? 0) + (f.removedWith?.edges ?? 0)
  const refused = (f.rows ?? []).filter(r => r.op === 'invalid').slice(0, 5)
  const removals = f.removals ?? []
  return (
    <div className={cn('space-y-3', className)}>
      <p className="flex items-start gap-2 text-sm text-ink">
        <CheckCircle2 className="w-4 h-4 mt-0.5 shrink-0 text-indigo-500" />
        <span>{forecastSentence(f, where)}</span>
      </p>
      <div className="grid grid-cols-5 gap-2">
        <Tile n={s.new} label="New" icon={<Plus className="w-4 h-4" />} tone="emerald" />
        <Tile n={s.updated} label="Updated" icon={<Pencil className="w-4 h-4" />} tone="blue" />
        <Tile n={s.deleted} label="Removed" icon={<Minus className="w-4 h-4" />} tone="rose" />
        <Tile n={s.unchanged} label="Unchanged" icon={<Equal className="w-4 h-4" />} tone="slate" />
        <Tile n={s.invalid} label="Needs fixing" icon={<AlertTriangle className="w-4 h-4" />} tone="amber" />
      </div>
      {(f.unshared ?? 0) > 0 && (
        <div className="flex items-start gap-3 rounded-xl border border-glass-border bg-black/[0.02] dark:bg-white/[0.02] px-4 py-3">
          <GitMerge className="w-4 h-4 mt-0.5 shrink-0 text-ink-muted" />
          <p className="text-[11px] text-ink-secondary leading-relaxed">
            <span className="font-semibold text-ink">
              {f.unshared === 1 ? '1 entity shares' : `${n(f.unshared!)} entities share`} no earlier version with this file
            </span>
            , so the file’s values replace what’s here for {f.unshared === 1 ? 'it' : 'them'}. Check {f.unshared === 1 ? 'it' : 'them'} in
            the draft before you publish.
          </p>
        </div>
      )}
      {removals.length > 0 && (
        <div className="rounded-xl border border-rose-200/80 dark:border-rose-900/60 overflow-hidden">
          <p className="px-4 py-2 border-b border-rose-200/80 dark:border-rose-900/60 bg-rose-50/60 dark:bg-rose-950/20 text-xs font-semibold text-rose-800 dark:text-rose-200">
            What it removes
            {went > 0 && (
              <span className="font-normal text-rose-700/80 dark:text-rose-300/80">
                {' '}· with them go {[
                  (f.removedWith?.edges ?? 0) > 0 && `${n(f.removedWith!.edges)} ${f.removedWith!.edges === 1 ? 'relationship' : 'relationships'}`,
                  (f.removedWith?.nodes ?? 0) > 0 && `${n(f.removedWith!.nodes)} ${f.removedWith!.nodes === 1 ? 'entity' : 'entities'} inside them`,
                ].filter(Boolean).join(' and ')}
              </span>
            )}
          </p>
          <ul className="divide-y divide-glass-border max-h-56 overflow-y-auto">
            {removals.map(r => <RemovalRow key={`${r.kind}:${r.entityId}`} r={r} />)}
          </ul>
          {f.removalsTruncated && (
            <p className="px-4 py-1.5 border-t border-glass-border text-[11px] text-ink-muted">
              And {n(s.deleted - removals.length)} more: the draft’s review lists them all.
            </p>
          )}
        </div>
      )}
      {refused.length > 0 && (
        <div className="rounded-xl border border-amber-200/80 dark:border-amber-900/60 overflow-hidden">
          <p className="px-4 py-2 border-b border-amber-200/80 dark:border-amber-900/60 bg-amber-50/60 dark:bg-amber-950/20 text-xs font-semibold text-amber-800 dark:text-amber-200">
            Needs fixing: these rows won’t apply
          </p>
          <ul className="divide-y divide-glass-border">
            {refused.map(r => (
              <li key={r.rowIndex} className="px-4 py-2">
                <p className="text-xs font-medium text-ink truncate">{r.label || `Row ${r.rowIndex + 1}`}</p>
                {r.reasons?.[0] && (
                  <p className="text-[11px] text-amber-700 dark:text-amber-300 mt-0.5">
                    {r.reasons[0].charAt(0).toUpperCase() + r.reasons[0].slice(1)}
                  </p>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  )
}

function RemovalRow({ r }: { r: ForecastRemoval }) {
  const wantsIds = useShowEntityIds()
  if (r.kind === 'edge') {
    return (
      <li className="flex items-center gap-1.5 px-4 py-2 text-xs min-w-0">
        <ConnectionEnds c={r} grow ids />
      </li>
    )
  }
  return (
    <li className="px-4 py-2 min-w-0">
      <div className="flex items-center gap-2 min-w-0">
        <TypeDot type={r.entityType} />
        <span className="truncate text-xs font-medium text-ink" title={r.name || r.urn || r.entityId}>{r.name || (r.urn ? formatUrnLabel(r.urn) : r.entityId)}</span>
        {r.entityType && <EntityTypeTag typeId={r.entityType} />}
      </div>
      {wantsIds && <CopyableId id={r.entityId} className="pl-3.5" />}
    </li>
  )
}

function TypeDot({ type }: { type?: string | null }) {
  const color = useEntityColorSet(type ?? '').hex
  return <span className="w-1.5 h-1.5 rounded-full shrink-0" style={{ backgroundColor: color }} aria-hidden />
}

/** A count, its icon and label, in its tone; dimmed at zero. */
export function Tile({ n: count, label, icon, tone }: {
  n: number
  label: string
  icon: ReactNode
  tone: 'emerald' | 'blue' | 'slate' | 'amber' | 'rose'
}) {
  const tones = {
    emerald: 'text-emerald-500 bg-emerald-50/60 dark:bg-emerald-950/20',
    blue: 'text-blue-500 bg-blue-50/60 dark:bg-blue-950/20',
    slate: 'text-ink-muted bg-black/[0.02] dark:bg-white/[0.02]',
    amber: 'text-amber-500 bg-amber-50/60 dark:bg-amber-950/20',
    rose: 'text-rose-500 bg-rose-50/60 dark:bg-rose-950/20',
  }
  const muted = count === 0
  return (
    <div className={cn('rounded-xl border border-glass-border p-3.5 flex flex-col gap-1', muted ? 'opacity-50' : tones[tone])}>
      <span className={muted ? 'text-ink-muted' : ''}>{icon}</span>
      <span className={cn('text-xl font-bold tabular-nums', muted ? 'text-ink-muted' : 'text-ink')}>{count.toLocaleString()}</span>
      <span className="text-[10px] font-medium uppercase tracking-wide text-ink-muted">{label}</span>
    </div>
  )
}
