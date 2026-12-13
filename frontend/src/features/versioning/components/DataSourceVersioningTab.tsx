/**
 * DataSourceVersioningTab — the data-source-level versioning hub (a tab in
 * DataSourceDetailPanel). Shows whether version control is on, lets a manager enable
 * it, and surfaces the branch list, the graph's forks + recent commit history, and a summary of the
 * graph's settings (read mode, residency class, imports, drafts) that opens all of them in the
 * graph's settings drawer, and what changed since you last looked (`DigestSheet`), which a watcher's
 * notification opens here (`?whatsnew=1`). Read-only overview apart from forking the graph, a fork's own actions
 * (Update from parent, Propose to parent, the trash and back), pausing editing and the settings
 * drawer; the editing loop lives on the canvas.
 */
import { useEffect, useRef, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { GitBranch, GitCommitHorizontal, History, Loader2, Sparkles, GitMerge, User, GitPullRequestArrow, ChevronRight, RefreshCw, GitFork, Trash2, RotateCcw, Pause, Play, ArrowUpRight } from 'lucide-react'
import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/Button'
import { DateTime } from '@/components/ui/DateTime'
import { usePermission } from '@/store/auth'
import { useFeature } from '@/store/features'
import { useDataSourceProviderMap } from '@/hooks/useDataSourceProviderMap'
import {
  useBranches, useCommitLog, useDataSourcePullRequests, useForks, useResolveGraph, useSetGraphFrozen,
} from '../hooks/useVersioning'
import { useMayPublish } from '../hooks/useMayPublish'
import { useBootstrapWatch } from '../model/useBootstrapWatch'
import { deleteFork, restoreFork, PullRequestExistsError, type Branch, type BranchStatusFilter, type ForkSummary } from '@/services/versioningApiService'
import { PrListRow } from '@/features/reviews/components/PrListRow'
import { PrDetailDrawer } from '@/features/reviews/components/PrDetailDrawer'
import { BootstrapProgress } from './BootstrapProgress'
import { DigestChip } from './DigestChip'
import { DigestSheet } from './DigestSheet'
import { EnableVersioningFlow } from './EnableVersioningFlow'
import { ForkDialog } from './ForkDialog'
import { ForkDistance, ForksOffNote, UpdateRecommendedHint } from './ForkStatusBits'
import { ForkStrip } from './ForkStrip'
import { GraphSettingsSummary } from './GraphSettingsSummary'
import { ProjectionHealthCard } from './ProjectionHealthCard'
import { ProposeToParentButton } from './ProposeToParentButton'
import { UpdateFromParentButton } from './UpdateFromParentButton'
import { kindMeta } from '../model/commitKind'
import { actorName, ownerName } from '../model/branchVocab'
import { CommitProvenance } from './CommitProvenance'

// A missing actor (e.g. a genesis/import commit) is "system" — distinct from an actor id
// that failed to resolve to a name (which falls back to 'Unknown' via ownerName).
const actorLabel = (a: unknown, userNames?: Record<string, string>) =>
  actorName(typeof a === 'string' ? a : null, userNames)

function timeAgo(iso?: string): string {
  if (!iso) return ''
  const s = Math.floor((Date.now() - new Date(iso).getTime()) / 1000)
  if (Number.isNaN(s)) return ''
  if (s < 60) return `${s}s ago`
  if (s < 3600) return `${Math.floor(s / 60)}m ago`
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`
  return `${Math.floor(s / 86400)}d ago`
}

// The resolve 404 ("no versioned graph for data source") is the only failure that means version
// control is off; anything else (a 5xx, a timeout, a refused request) says nothing either way.
const NOT_VERSIONED = /404|not found|no versioned graph/i

const ARCHIVED: BranchStatusFilter[] = ['merged', 'abandoned']

export function DataSourceVersioningTab({ wsId, dataSourceId, itemCount, label }: {
  wsId: string
  dataSourceId: string
  /** Best-known size of the source graph (nodes + edges): how long enabling may take. */
  itemCount?: number | null
  /** The data source's name, for its graph's settings drawer. */
  label?: string
}) {
  const canManage = usePermission('workspace:datasource:manage', wsId)
  const canPublish = usePermission('workspace:datasource:publish', wsId)
  // Off, a fork is read-only: it lists, reads, and goes to the trash and back; nothing is forked.
  const forksOn = useFeature('forksEnabled')
  const [forking, setForking] = useState(false)
  const resolve = useResolveGraph(wsId, dataSourceId)
  const graphId = resolve.data?.graphId ?? null
  // Pausing editing advances main's lifecycle: publish, or in the Playground having made the graph.
  const mayPublish = useMayPublish(wsId, graphId)
  const frozen = resolve.data?.lifecycleState === 'frozen'
  const freeze = useSetGraphFrozen(wsId)
  // The drafts in play; merged and abandoned ones are read only once the Archived tab opens.
  const [showArchived, setShowArchived] = useState(false)
  const branchesQ = useBranches(wsId, graphId)
  const archivedQ = useBranches(wsId, showArchived ? graphId : null, undefined, ARCHIVED)
  const commitsQ = useCommitLog(wsId, graphId, resolve.data?.mainBranchId ?? null)
  // The data source's open PRs (the inbox's read), so newer merged or closed PRs can't push an
  // older one awaiting review off the page.
  const mrsQ = useDataSourcePullRequests(wsId, dataSourceId, 'open', !!graphId)
  const forksQ = useForks(wsId, graphId)
  const [openPrId, setOpenPrId] = useState<string | null>(null)
  const [showEnable, setShowEnable] = useState(false)
  // What changed since you last looked. A watcher's notification opens it (`whatsnew=1`); closing it
  // takes that off the address, so a reload or Back doesn't open it again.
  const [searchParams, setSearchParams] = useSearchParams()
  const whatsNew = searchParams.get('whatsnew') === '1'
  const [digestOpen, setDigestOpen] = useState(false)
  const openDigest = (open: boolean) => {
    setDigestOpen(open)
    if (!open && whatsNew) {
      setSearchParams((prev) => {
        const next = new URLSearchParams(prev)
        next.delete('whatsnew')
        return next
      }, { replace: true })
    }
  }
  // Only a FalkorDB graph can be copied into version history (the server refuses the rest). A
  // provider this viewer cannot see reads 'unknown' and is left to the server to judge.
  const providerType = useDataSourceProviderMap().resolve(dataSourceId)?.providerType
  const copyable = !providerType || providerType === 'unknown' || providerType === 'falkordb'
  // Same hook as the canvas strip → the two surfaces can never disagree.
  const boot = useBootstrapWatch(wsId, dataSourceId, {
    headSeq: resolve.data?.mainHeadCommitSeq ?? 0,
    seed: resolve.data?.bootstrap ?? undefined,
  })

  if (resolve.isLoading) {
    return (
      <div className="flex items-center gap-2 text-sm text-ink-muted py-10 justify-center">
        <Loader2 className="w-4 h-4 animate-spin" /> Checking version control…
      </div>
    )
  }

  if (!resolve.data && resolve.isError && !NOT_VERSIONED.test(String(resolve.error?.message))) {
    return (
      <div className="rounded-xl border border-glass-border px-4 py-6 text-center" role="alert">
        <p className="text-sm text-ink">Could not check version control.</p>
        <p className="text-[11px] text-ink-muted mt-1">{resolve.error?.message}</p>
        <button type="button" onClick={() => { void resolve.refetch() }}
          className="mt-3 inline-flex items-center gap-1 text-xs font-semibold text-accent-lineage hover:underline">
          <RefreshCw className="w-3 h-3" /> Retry
        </button>
      </div>
    )
  }

  // Not enabled — or a graph that exists but was never seeded (genesis only). Both
  // need the seed step; treating "exists but empty" as not-enabled self-heals a
  // bootstrap that failed partway. Blank models are excluded: genesis-only by design
  // (hand-built, never provider-seeded), so they get the normal versioning view.
  // The copy just landed — show the integrity report before handing over to the normal
  // versioning view (see useBootstrapWatch: the receipt belongs to whoever ran it).
  if (boot.showReport && boot.job) {
    return (
      <BootstrapProgress
        job={boot.job}
        wsId={wsId}
        dataSourceId={dataSourceId}
        variant="card"
        canManage={canManage}
        onDismiss={boot.dismissReport}
      />
    )
  }

  const needsSeed = !graphId ||
    (resolve.data?.kind !== 'blank' && (resolve.data?.mainHeadCommitSeq ?? 0) <= 1)
  if (needsSeed) {
    // A copy in flight (or one that stopped) replaces the CTA with live progress.
    if (boot.showProgress && boot.job) {
      return (
        <BootstrapProgress
          job={boot.job}
          wsId={wsId}
          dataSourceId={dataSourceId}
          variant="card"
          canManage={canManage}
        />
      )
    }
    return (
      <>
        <div className="rounded-2xl border border-glass-border bg-gradient-to-br from-accent-lineage/[0.06] to-transparent p-6 text-center">
          <span className="inline-flex items-center justify-center w-12 h-12 rounded-2xl bg-accent-lineage/10 border border-accent-lineage/20 mb-3">
            <GitBranch className="w-6 h-6 text-accent-lineage" />
          </span>
          <h4 className="text-base font-semibold text-ink">Version control is off</h4>
          <p className="text-sm text-ink-muted mt-1 max-w-md mx-auto">
            Enable it to edit this data source safely in drafts, review every change against the published
            graph, and publish with a full, auditable history.
          </p>
          {!copyable ? (
            <p className="mt-4 text-xs text-ink-muted/70">Only FalkorDB data sources can be versioned for now.</p>
          ) : canManage ? (
            <button
              onClick={() => setShowEnable(true)}
              className="mt-4 inline-flex items-center gap-2 px-4 py-2 rounded-xl text-sm font-semibold text-white bg-gradient-to-r from-indigo-500 to-violet-600 hover:from-indigo-600 hover:to-violet-700 shadow-sm shadow-indigo-500/20 transition-all hover:scale-[1.02] active:scale-[0.98]"
            >
              <Sparkles className="w-4 h-4" />
              Enable version control
            </button>
          ) : (
            <p className="mt-4 text-xs text-ink-muted/70">Ask a workspace manager to enable it.</p>
          )}
        </div>
        <EnableVersioningFlow
          open={showEnable}
          onClose={() => setShowEnable(false)}
          wsId={wsId}
          dataSourceId={dataSourceId}
          itemCount={itemCount}
        />
      </>
    )
  }

  const branches = branchesQ.data ?? []
  const drafts = branches.filter((b) => b.kind !== 'main' && (b.status === 'open' || b.status === 'publishing'))
  const commits = (commitsQ.data?.commits ?? []) as Array<Record<string, unknown>>
  const forks = forksQ.data ?? []

  return (
    <div className="space-y-6">
      {/* A fork's own tab: what it was forked from, how far it is from it, and its two actions */}
      <ForkStrip wsId={wsId} dataSourceId={dataSourceId} variant="tab" />

      {/* Status header */}
      <div className={cn('flex flex-wrap items-center gap-3 rounded-xl border px-4 py-3',
        frozen ? 'border-amber-500/30 bg-amber-500/[0.06]' : 'border-emerald-500/20 bg-emerald-500/5')}>
        <span className={cn('flex shrink-0 items-center justify-center w-8 h-8 rounded-lg border',
          frozen ? 'bg-amber-500/10 border-amber-500/20' : 'bg-emerald-500/10 border-emerald-500/20')}>
          {frozen ? <Pause className="w-4 h-4 text-amber-500" /> : <GitBranch className="w-4 h-4 text-emerald-500" />}
        </span>
        <div className="min-w-[12rem] flex-1">
          <p className="text-sm font-medium text-ink">{frozen ? 'Editing is paused' : 'Version control is on'}</p>
          <p className="text-[11px] text-ink-muted">
            {frozen
              ? 'Drafts can’t be saved, published or imported until a publisher resumes editing. Viewing is unaffected.'
              : <>main at commit #{resolve.data?.mainHeadCommitSeq ?? 0} · {drafts.length} open draft{drafts.length === 1 ? '' : 's'}</>}
          </p>
          {freeze.error && <p className="mt-1 text-[11px] text-red-600 dark:text-red-400" role="alert">{freeze.error.message}</p>}
        </div>
        {graphId && <DigestChip workspaceId={wsId} graphId={graphId} onOpen={() => openDigest(true)} />}
        {canManage && mayPublish && graphId && (
          <Button size="sm" variant="secondary" leftIcon={frozen ? Play : Pause} loading={freeze.isPending}
            onClick={() => freeze.mutate({ graphId, frozen: !frozen, expectedRev: resolve.data?.lifecycleRev ?? 0 })}>
            {frozen ? 'Resume editing' : 'Pause editing'}
          </Button>
        )}
      </div>

      {/* Where the graph lives; Rebuild and Check sync for managers, Bring into history for publishers */}
      {graphId && (
        <ProjectionHealthCard wsId={wsId} graphId={graphId} showActions={canManage}
          dataSourceId={canPublish ? dataSourceId : undefined} />
      )}

      {/* Branches */}
      <section>
        <div className="flex items-center justify-between gap-2 mb-2">
          <h4 className="flex items-center gap-1.5 text-[11px] font-semibold text-ink-muted uppercase tracking-wider">
            <GitMerge className="w-3.5 h-3.5" /> Branches
          </h4>
          <div className="inline-flex rounded-lg border border-glass-border overflow-hidden text-[11px]">
            {([false, true] as const).map((archived) => (
              <button
                key={String(archived)}
                onClick={() => setShowArchived(archived)}
                className={cn(
                  'px-2 py-0.5 font-medium first:border-0 border-l border-glass-border',
                  showArchived === archived ? 'bg-accent-lineage/15 text-accent-lineage' : 'text-ink-muted hover:bg-canvas-overlay',
                )}
              >
                {archived ? 'Archived' : 'Active'}
              </button>
            ))}
          </div>
        </div>
        <div className="space-y-1.5">
          {(showArchived ? archivedQ.data ?? [] : branches).map((b) => (
            <BranchRow key={b.branchId} branch={b} />
          ))}
          {(showArchived ? archivedQ : branchesQ).isLoading && <RowSkeleton />}
        </div>
      </section>

      {/* Forks — when there are any, or someone here can fork the graph; a failed read (or an older
          server's 404) lists none */}
      {(forks.length > 0 || (canManage && forksOn)) && (
        <section>
          <div className="flex items-center justify-between gap-2 mb-2">
            <h4 className="flex items-center gap-1.5 text-[11px] font-semibold text-ink-muted uppercase tracking-wider">
              <GitFork className="w-3.5 h-3.5" /> Forks
            </h4>
            {canManage && forksOn && graphId && (
              <Button size="sm" variant="secondary" leftIcon={GitFork} onClick={() => setForking(true)}>Fork</Button>
            )}
          </div>
          {!forksOn && <ForksOffNote className="mb-2 px-1" />}
          {forks.length === 0 ? (
            <p className="text-xs text-ink-muted px-1 py-2">
              No forks yet. A fork is a copy of this graph to work in; it proposes its changes back as a review.
            </p>
          ) : (
            <div className="space-y-1.5">
              {forks.map((f) => (
                <ForkRow key={f.graphId} wsId={wsId} fork={f} parentDataSourceId={dataSourceId}
                  canManage={canManage} canPublish={canPublish} forksOn={forksOn}
                  onChanged={() => { void forksQ.refetch() }} />
              ))}
            </div>
          )}
        </section>
      )}
      {graphId && <ForkDialog wsId={wsId} graphId={graphId} open={forking} onClose={() => setForking(false)} />}
      {graphId && (
        <DigestSheet wsId={wsId} graphId={graphId} mainBranchId={resolve.data?.mainBranchId ?? null}
          open={digestOpen || whatsNew} onOpenChange={openDigest} />
      )}

      {/* Merge requests */}
      <section>
        <div className="flex items-center justify-between gap-2 mb-2">
          <h4 className="flex items-center gap-1.5 text-[11px] font-semibold text-ink-muted uppercase tracking-wider">
            <GitPullRequestArrow className="w-3.5 h-3.5" /> Merge requests
          </h4>
          <Link to={`/workspaces/${wsId}/reviews`} className="inline-flex items-center gap-0.5 text-[11px] text-accent-lineage hover:underline">
            View all <ChevronRight className="w-3 h-3" />
          </Link>
        </div>
        {(() => {
          const active = mrsQ.data ?? []
          if (mrsQ.isLoading) return <RowSkeleton />
          if (active.length === 0) return <p className="text-xs text-ink-muted px-1 py-2">No open merge requests.</p>
          return (
            <div className="space-y-1.5">
              {active.slice(0, 4).map((pr) => (
                <PrListRow key={pr.prId} wsId={wsId} pr={pr} onOpen={() => setOpenPrId(pr.prId)} />
              ))}
            </div>
          )
        })()}
      </section>

      {/* Settings — the few an owner looks at first, each with where it came from; all of them, and
          changing them (workspace admins), in the graph's settings drawer */}
      {graphId && <GraphSettingsSummary wsId={wsId} graphId={graphId} label={label} />}

      {/* History */}
      <section>
        <h4 className="flex items-center gap-1.5 text-[11px] font-semibold text-ink-muted uppercase tracking-wider mb-2">
          <History className="w-3.5 h-3.5" /> Recent history (main)
        </h4>
        {commits.length === 0 ? (
          <p className="text-xs text-ink-muted px-1 py-3">No commits yet.</p>
        ) : (
          <ol className="relative ml-1.5 border-l border-glass-border space-y-3 pl-4">
            {commits.slice(0, 12).map((c, i) => {
              const stats = (c.stats ?? {}) as Record<string, number>
              const total = (stats.create ?? 0) + (stats.update ?? 0) + (stats.delete ?? 0)
              const kind = kindMeta(c.kind)
              // A published revision's draft, when it says more than the message already does:
              // its name, and its note (a promotion's says where its data came from).
              const draftName = (c.source_draft_name as string | null | undefined)?.trim() || null
              const draftNote = (c.source_draft_note as string | null | undefined)?.trim() || null
              const fromDraft = draftName && draftName !== c.message ? draftName : null
              return (
                <li key={(c.commit_id as string) ?? i} className="relative">
                  <span className="absolute -left-[1.36rem] top-0.5 w-2.5 h-2.5 rounded-full bg-accent-lineage ring-2 ring-canvas-elevated" />
                  <p className="text-sm text-ink leading-tight flex items-center gap-1.5 min-w-0">
                    <span className="truncate">
                      {(c.message as string) || `${c.kind ?? 'commit'} #${c.commit_seq ?? ''}`}
                    </span>
                    <span className={cn('shrink-0 text-[9px] font-semibold uppercase tracking-wide px-1.5 py-0.5 rounded', kind.cls)}>
                      {kind.label}
                    </span>
                  </p>
                  <p className="text-[11px] text-ink-muted flex flex-wrap items-center gap-x-2 gap-y-0.5 mt-0.5">
                    <span className="inline-flex items-center gap-1">
                      <User className="w-3 h-3 shrink-0" />
                      {actorLabel(c.actor, commitsQ.data?.userNames)}
                    </span>
                    <CommitProvenance commit={c} apiKeyNames={commitsQ.data?.apiKeyNames} />
                    <span>·</span>
                    <span>{timeAgo(c.created_at as string)}</span>
                    {total > 0 && (
                      <>
                        <span>·</span>
                        <span className="tabular-nums">{total} change{total === 1 ? '' : 's'}</span>
                      </>
                    )}
                  </p>
                  {(fromDraft || draftNote) && <FromDraft name={fromDraft} note={draftNote} />}
                </li>
              )
            })}
          </ol>
        )}
      </section>

      {openPrId && <PrDetailDrawer wsId={wsId} prId={openPrId} onClose={() => setOpenPrId(null)} />}
    </div>
  )
}

function BranchRow({ branch }: { branch: Branch }) {
  const isMain = branch.kind === 'main'
  return (
    <div className="flex items-center gap-2.5 rounded-lg border border-glass-border bg-canvas-elevated/40 px-3 py-2">
      {isMain ? (
        <GitCommitHorizontal className="w-4 h-4 text-ink-muted shrink-0" />
      ) : (
        <GitBranch className="w-4 h-4 text-amber-500 shrink-0" />
      )}
      <div className="flex-1 min-w-0">
        <p className="text-sm text-ink truncate">{isMain ? 'main' : branch.name || 'Untitled draft'}</p>
        <p className="text-[11px] text-ink-muted truncate">
          {isMain
            ? 'The published graph'
            : [
                branch.owner ? `by ${ownerName(branch.owner, branch.userNames)}` : null,
                branch.originatingViewId ? 'from a view' : null,
              ]
                .filter(Boolean)
                .join(' · ') || 'draft'}
        </p>
      </div>
      <span
        className={cn(
          'text-[10px] font-medium px-1.5 py-0.5 rounded uppercase tracking-wide shrink-0',
          branch.status === 'open' ? 'bg-amber-500/10 text-amber-500' : 'bg-ink/5 text-ink-muted',
        )}
      >
        {isMain ? 'published' : branch.status}
      </span>
    </div>
  )
}

/** A live fork, or one in the trash until its undo window ends. Managers delete a live fork and
 *  restore a trashed one; once its purge is queued it can no longer come back. A live one opens its
 *  own data source, takes this graph's changes (publishers) and proposes its own back — the last two
 *  only while forks are on. */
function ForkRow({ wsId, fork, parentDataSourceId, canManage, canPublish, forksOn, onChanged }: {
  wsId: string
  fork: ForkSummary
  /** The data source it was forked from: this tab's. */
  parentDataSourceId: string
  canManage: boolean
  canPublish: boolean
  forksOn: boolean
  onChanged: () => void
}) {
  const navigate = useNavigate()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const trashed = !!fork.deletedAt

  const act = async (call: () => Promise<void>) => {
    setBusy(true)
    setError(null)
    try {
      await call()
      onChanged()
    } catch (e) {
      setError(e instanceof PullRequestExistsError ? 'Close its open pull request first.' : (e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  const remove = () => {
    if (!window.confirm('Move this fork to the trash? It can be restored for 30 days.')) return
    void act(() => deleteFork(wsId, fork.graphId))
  }

  return (
    <div className="rounded-lg border border-glass-border bg-canvas-elevated/40 px-3 py-2" data-fork-row>
      <div className="flex items-center gap-2.5">
        <GitFork className={cn('w-4 h-4 shrink-0', trashed ? 'text-ink-muted' : 'text-indigo-500')} />
        <div className="flex-1 min-w-0">
          {/* Its data source's label; a fork that has none yet (the reaper gives it one) by its graph. */}
          <p className={cn('text-sm truncate', !fork.label && 'font-mono', trashed ? 'text-ink-muted' : 'text-ink')}>
            {fork.label || fork.graphId}
          </p>
          <p className="text-[11px] text-ink-muted truncate">
            {!trashed
              ? <>by {actorLabel(fork.createdBy, fork.userNames)} · <DateTime at={fork.createdAt} />{fork.ahead != null && fork.behind != null && <> · <ForkDistance fork={fork} /></>}</>
              : fork.purging
              ? 'Being deleted'
              : <>Deleted by {actorLabel(fork.deletedBy, fork.userNames)} · restorable until <DateTime at={fork.purgeAfter} variant="calendar" /></>}
          </p>
        </div>
        {canManage && !trashed && (
          <Button size="sm" variant="ghost" leftIcon={Trash2} loading={busy} onClick={remove}>Delete</Button>
        )}
        {canManage && trashed && !fork.purging && (
          <Button size="sm" variant="secondary" leftIcon={RotateCcw} loading={busy}
            onClick={() => { void act(() => restoreFork(wsId, fork.graphId)) }}>
            Restore
          </Button>
        )}
      </div>
      {!trashed && forksOn && <UpdateRecommendedHint fork={fork} className="mt-1.5" />}
      {!trashed && (
        <div className="mt-2 flex flex-wrap items-center gap-1.5">
          {fork.dataSourceId && (
            <Button size="sm" variant="ghost" leftIcon={ArrowUpRight}
              onClick={() => navigate(`/workspaces/${wsId}?ds=${encodeURIComponent(fork.dataSourceId!)}&dstab=versioning`)}>
              Open
            </Button>
          )}
          {forksOn && (fork.canPublish ?? canPublish) && <UpdateFromParentButton wsId={wsId} forkGraphId={fork.graphId} />}
          {forksOn && (
            <ProposeToParentButton wsId={wsId} forkGraphId={fork.graphId} parentDataSourceId={parentDataSourceId}
              behind={fork.behind ?? 0} />
          )}
        </div>
      )}
      {error && <p className="mt-1.5 text-[11px] text-red-600 dark:text-red-400" role="alert">{error}</p>}
    </div>
  )
}

function RowSkeleton() {
  return <div className="h-10 rounded-lg bg-canvas-overlay/40 animate-pulse" />
}

/** Where a published revision came from: its draft's name (when the message doesn't already say
 *  it) and what that draft says of itself, a promotion's origin among them. A note cut off at its
 *  two lines, at the width it has, opens in full. */
function FromDraft({ name, note }: { name: string | null; note: string | null }) {
  const [open, setOpen] = useState(false)
  const [clipped, setClipped] = useState(false)
  const noteRef = useRef<HTMLParagraphElement>(null)
  useEffect(() => {
    const el = noteRef.current
    if (!el || open) return
    const watch = new ResizeObserver(() => setClipped(el.scrollHeight > el.clientHeight + 1))
    watch.observe(el)
    return () => watch.disconnect()
  }, [note, open])
  return (
    <div className="mt-1.5 flex items-start gap-1.5 min-w-0 rounded-lg bg-black/[0.025] dark:bg-white/[0.03] px-2 py-1.5">
      <GitBranch className="w-3 h-3 mt-0.5 shrink-0 text-ink-muted" aria-hidden />
      <div className="min-w-0 flex-1 text-[11px] leading-snug">
        {name && <p className="truncate font-medium text-ink-secondary" title={`From draft “${name}”`}>From draft “{name}”</p>}
        {note && <p ref={noteRef} className={cn('text-ink-muted break-words', !open && 'line-clamp-2')}>{note}</p>}
        {(open || clipped) && (
          <button type="button" onClick={() => setOpen(o => !o)} aria-expanded={open}
            className="mt-0.5 text-[11px] font-medium text-accent-lineage hover:underline">
            {open ? 'Show less' : 'Show all'}
          </button>
        )}
      </div>
    </div>
  )
}
