/**
 * BranchManager — a premium slide-over for overseeing every draft in plain language.
 *
 * Opened from the BranchSwitcher ("Manage all drafts"). Lists open drafts with status, level, owner
 * and last activity — all of them, or the user's own, those shared with them or the public ones —
 * and exposes the full lifecycle per draft: Open, Get latest updates, Publish,
 * Settings, Archive. A draft being published stays listed, badged; the Archived tab lists the
 * published and archived drafts, read-only. All wording comes from `branchVocab` (presentational only — no API/URL change).
 * Reuses the existing mutations and the CommitDialog/BranchSettingsModal/PullLatestButton so the
 * behaviour matches the rest of the app.
 */
import { useMemo, useState } from 'react'
import { createPortal } from 'react-dom'
import { motion, AnimatePresence } from 'framer-motion'
import {
  X, Search, Plus, GitBranch, Loader2, Settings2, Archive, Rocket,
  ArrowRight, Eye, Inbox, Layers,
} from 'lucide-react'
import { cn } from '@/lib/utils'
import { Backdrop } from '@/components/ui/Backdrop'
import { Layer } from '@/components/ui/layer'
import { HoverTip } from '@/components/ui/HoverTip'
import { timeAgo } from '@/lib/timeAgo'
import { useAppNotifications } from '@/components/ui/notifications'
import { useAuthStore } from '@/store/auth'
import type { Branch, BranchStatusFilter, DraftLevel } from '@/services/versioningApiService'
import { Segmented } from '@/components/ui/Segmented'
import {
  useBranches, useDataSourceDraftsPolicy, useOpenDraft, useAbandonDraft,
} from '../hooks/useVersioning'
import { BRANCH_VOCAB, canManageDraft, canWriteDraft, draftStatus, ownerName } from '../model/branchVocab'
import { draftGroupOf, groupDrafts, type DraftGroupKey } from '../model/draftGroups'
import { DraftLevelChip } from './DraftLevelChip'
import { DraftLevelPicker } from './DraftLevelPicker'
import { DraftStatusPill, OwnerAvatar, PublishingBadge } from './BranchStatusBits'
import { PullLatestButton } from './PullLatestButton'
import { BranchSettingsModal } from './BranchSettingsModal'
import { PublishDraftDialog } from './PublishDraftDialog'
import { MOTION } from '@/lib/motion'

type SortKey = 'recent' | 'name'
type Tab = 'active' | 'archived'

const ARCHIVED: BranchStatusFilter[] = ['merged', 'abandoned']

export function BranchManager({
  wsId,
  graphId,
  viewId,
  dataSourceId,
  mainHead,
  currentBranchId,
  canManage,
  switchToDraft,
  onClose,
}: {
  wsId: string
  graphId: string
  viewId: string | null
  /** For the levels its drafts policy allows, in a draft's settings. */
  dataSourceId?: string | null
  mainHead: number
  currentBranchId: string | null
  canManage: boolean
  switchToDraft: (branchId: string, originatingViewId?: string | null) => void
  onClose: () => void
}) {
  const { notify } = useAppNotifications()
  const me = useAuthStore((s) => s.user?.id)
  const hasView = !!viewId
  // Branch-per-view: default to THIS view's own drafts. "Show all data-source drafts" is an
  // explicit, secondary toggle (default OFF) for the data-source-wide rollup — mirrors the
  // "this view / whole data source" pattern in ViewPrList/ViewHistoryTimeline.
  const [allDataSource, setAllDataSource] = useState(false)
  const [tab, setTab] = useState<Tab>('active')
  const branchesQ = useBranches(
    wsId, graphId, hasView && !allDataSource ? viewId : undefined, tab === 'archived' ? ARCHIVED : undefined,
  )
  const openDraft = useOpenDraft(wsId, graphId)
  const policyQ = useDataSourceDraftsPolicy(wsId, dataSourceId)

  const [query, setQuery] = useState('')
  const [whose, setWhose] = useState<'all' | DraftGroupKey>('all')
  // The level asked for; null: the data source's policy decides (shown as its default).
  const [newLevel, setNewLevel] = useState<DraftLevel | null>(null)
  const [sort, setSort] = useState<SortKey>('recent')
  const [creating, setCreating] = useState(false)
  const [newName, setNewName] = useState('')
  const [settingsBranch, setSettingsBranch] = useState<Branch | null>(null)
  const [publishBranch, setPublishBranch] = useState<Branch | null>(null)
  const [archiveBranch, setArchiveBranch] = useState<Branch | null>(null)

  // The server sends open + publishing drafts, or on the Archived tab merged + abandoned ones.
  const listed = useMemo(() => (branchesQ.data ?? []).filter((b) => b.kind !== 'main'), [branchesQ.data])
  const drafts = useMemo(() => {
    const all = whose === 'all' ? listed : listed.filter((b) => draftGroupOf(b, me) === whose)
    const q = query.trim().toLowerCase()
    const filtered = q
      ? all.filter((b) =>
          [b.name, b.description, ownerName(b.owner, b.userNames)].some((v) => (v ?? '').toLowerCase().includes(q)),
        )
      : all
    return [...filtered].sort((a, b) =>
      sort === 'name'
        ? (a.name || BRANCH_VOCAB.untitled).localeCompare(b.name || BRANCH_VOCAB.untitled)
        : (b.updatedAt || '').localeCompare(a.updatedAt || ''),
    )
  }, [listed, query, sort, whose, me])

  const totalOpen = listed.length
  const groupCounts = useMemo(
    () => Object.fromEntries(groupDrafts(listed, me).map((g) => [g.key, g.drafts.length])) as Partial<Record<DraftGroupKey, number>>,
    [listed, me])

  const handleCreate = () => {
    openDraft.mutate(
      { name: newName.trim() || undefined, originatingViewId: viewId ?? undefined, visibility: newLevel ?? undefined },
      {
        onSuccess: (r) => {
          switchToDraft(r.branchId, viewId)
          notify('success', `Draft "${newName.trim() || 'Untitled'}" created — the published version stays as it is until you publish.`)
          setNewName('')
          setNewLevel(null)
          setCreating(false)
          onClose()
        },
        onError: (e) => notify('error', (e as Error).message),
      },
    )
  }

  return createPortal(
    // What opens from the panel (the conflict resolver after a pull) stacks above its z-[71].
    <Layer value={71}>
      <Backdrop open={true} onClick={onClose} zClassName="z-[70]" className="bg-black/40 backdrop-blur-[2px]" />
      <div className="fixed inset-0 z-[71] flex justify-end pointer-events-none">
        <AnimatePresence>
        <motion.aside
          className="pointer-events-auto relative h-full w-full max-w-md bg-canvas border-l border-glass-border shadow-2xl flex flex-col"
          initial={{ x: 32, opacity: 0.6 }} animate={{ x: 0, opacity: 1 }} exit={{ x: 32, opacity: 0 }}
          transition={MOTION.modalSpring}
          onClick={(e) => e.stopPropagation()}
        >
          {/* Header */}
          <div className="flex items-start justify-between gap-3 px-5 pt-5 pb-4 border-b border-glass-border/60">
            <div className="flex items-center gap-2.5 min-w-0">
              <span className="flex items-center justify-center w-9 h-9 rounded-xl bg-gradient-to-br from-indigo-500/15 to-violet-500/15 border border-indigo-500/20 shrink-0">
                <GitBranch className="w-4.5 h-4.5 text-indigo-500 dark:text-indigo-400" />
              </span>
              <div className="min-w-0">
                <h2 className="text-[15px] font-semibold text-ink tracking-tight">{BRANCH_VOCAB.manageAll}</h2>
                <p className="text-[11px] text-ink-muted">
                  {tab === 'archived'
                    ? 'Published and archived drafts'
                    : totalOpen === 0 ? 'No drafts yet' : `${totalOpen} ${totalOpen === 1 ? BRANCH_VOCAB.draft.toLowerCase() : BRANCH_VOCAB.draftPlural.toLowerCase()} · nothing reaches ${BRANCH_VOCAB.published} until it’s published`}
                </p>
              </div>
            </div>
            <button onClick={onClose} className="p-1.5 rounded-lg text-ink-muted hover:text-ink hover:bg-black/[0.04] dark:hover:bg-white/[0.06] transition-colors">
              <X className="w-4 h-4" />
            </button>
          </div>

          {/* Toolbar */}
          <div className="px-5 py-3 flex items-center gap-2 border-b border-glass-border/40">
            <div className="shrink-0 inline-flex rounded-lg border border-glass-border overflow-hidden text-[11px]">
              {(['active', 'archived'] as const).map((t) => (
                <button
                  key={t}
                  onClick={() => setTab(t)}
                  className={cn(
                    'px-2.5 py-1.5 font-medium first:border-0 border-l border-glass-border',
                    tab === t ? 'bg-accent-lineage/15 text-accent-lineage' : 'text-ink-muted hover:bg-canvas-overlay',
                  )}
                >
                  {t === 'active' ? 'Active' : 'Archived'}
                </button>
              ))}
            </div>
            <div className="relative flex-1 min-w-0">
              <Search className="absolute left-2.5 top-1/2 -translate-y-1/2 w-3.5 h-3.5 text-ink-muted/70" />
              <input
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Search drafts…"
                className="w-full pl-8 pr-3 py-1.5 rounded-lg bg-canvas-elevated border border-glass-border text-[13px] text-ink placeholder:text-ink-muted/60 focus:outline-none focus:border-accent-lineage/50"
              />
            </div>
            <select
              value={sort}
              onChange={(e) => setSort(e.target.value as SortKey)}
              aria-label="Sort drafts"
              className="shrink-0 px-2 py-1.5 rounded-lg bg-canvas-elevated border border-glass-border text-[12px] text-ink-muted focus:outline-none focus:border-accent-lineage/50 cursor-pointer"
            >
              <option value="recent">Recent</option>
              <option value="name">Name</option>
            </select>
          </div>

          <div className="px-5 py-2 border-b border-glass-border/40">
            <Segmented
              label="Whose drafts"
              value={whose}
              onChange={setWhose}
              options={[
                { value: 'all', label: 'All', count: totalOpen },
                { value: 'mine', label: 'Yours', count: groupCounts.mine ?? 0 },
                { value: 'shared', label: 'Shared with you', count: groupCounts.shared ?? 0 },
                { value: 'public', label: 'Public', count: groupCounts.public ?? 0 },
              ]}
            />
          </div>

          {hasView && (
            <div className="px-5 py-2 border-b border-glass-border/40">
              <div className="inline-flex rounded-lg border border-glass-border overflow-hidden text-[11px]">
                <button
                  onClick={() => setAllDataSource(false)}
                  className={cn(
                    'px-2.5 py-1 font-medium inline-flex items-center gap-1',
                    !allDataSource ? 'bg-accent-lineage/15 text-accent-lineage' : 'text-ink-muted hover:bg-canvas-overlay',
                  )}
                >
                  <Eye className="w-3 h-3" /> This view
                </button>
                <HoverTip
                  className="inline-flex"
                  label="Show every draft on this data source, across all views"
                >
                <button
                  onClick={() => setAllDataSource(true)}
                  className={cn(
                    'px-2.5 py-1 font-medium border-l border-glass-border inline-flex items-center gap-1',
                    allDataSource ? 'bg-accent-lineage/15 text-accent-lineage' : 'text-ink-muted hover:bg-canvas-overlay',
                  )}
                >
                  <Layers className="w-3 h-3" /> All data source drafts
                </button>
                </HoverTip>
              </div>
            </div>
          )}

          {/* List */}
          <div className="flex-1 overflow-y-auto custom-scrollbar px-3 py-3 space-y-2">
            {branchesQ.isLoading ? (
              <SkeletonRows />
            ) : drafts.length === 0 ? (
              <EmptyState
                hasAny={totalOpen > 0} archived={tab === 'archived'} canManage={canManage}
                onCreate={() => setCreating(true)}
              />
            ) : (
              drafts.map((b) => (
                <DraftCard
                  key={b.branchId}
                  branch={b}
                  wsId={wsId}
                  graphId={graphId}
                  mainHead={mainHead}
                  isCurrent={b.branchId === currentBranchId}
                  canManage={canManage}
                  onOpen={() => { switchToDraft(b.branchId, b.originatingViewId ?? null); onClose() }}
                  onSettings={() => setSettingsBranch(b)}
                  onPublish={() => setPublishBranch(b)}
                  onArchive={() => setArchiveBranch(b)}
                />
              ))
            )}
          </div>

          {/* Footer: create */}
          {canManage && (
            <div className="border-t border-glass-border/60 p-3">
              {creating ? (
                <div className="space-y-2">
                <DraftLevelPicker
                  value={newLevel ?? policyQ.data?.effective.defaultVisibility ?? 'public'}
                  onChange={setNewLevel} levels={policyQ.data?.effective.levels}
                />
                <div className="flex items-center gap-2">
                  <input
                    autoFocus
                    value={newName}
                    onChange={(e) => setNewName(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') handleCreate()
                      if (e.key === 'Escape') { setCreating(false); setNewName(''); setNewLevel(null) }
                    }}
                    placeholder="Name your draft (optional)"
                    className="flex-1 min-w-0 px-3 py-2 rounded-lg bg-canvas-elevated border border-glass-border text-sm text-ink placeholder:text-ink-muted/60 focus:outline-none focus:border-accent-lineage/50"
                  />
                  <button
                    onClick={handleCreate}
                    disabled={openDraft.isPending}
                    className="shrink-0 inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg text-sm font-semibold text-white bg-gradient-to-r from-indigo-500 to-violet-600 hover:from-indigo-600 hover:to-violet-700 shadow-sm disabled:opacity-50"
                  >
                    {openDraft.isPending ? <Loader2 className="w-4 h-4 animate-spin" /> : 'Create'}
                  </button>
                </div>
                </div>
              ) : (
                <button
                  onClick={() => setCreating(true)}
                  className="w-full inline-flex items-center justify-center gap-2 px-4 py-2.5 rounded-xl text-sm font-semibold text-white bg-gradient-to-r from-indigo-500 to-violet-600 hover:from-indigo-600 hover:to-violet-700 shadow-sm shadow-indigo-500/20 transition-all hover:scale-[1.01] active:scale-[0.99]"
                >
                  <Plus className="w-4 h-4" /> {BRANCH_VOCAB.newDraft}
                </button>
              )}
            </div>
          )}
        </motion.aside>
        </AnimatePresence>
      </div>

      {/* Per-draft sub-flows — each owns its own portal/animation, kept outside the drawer's presence. */}
      {settingsBranch && (
        <BranchSettingsModal
          wsId={wsId} graphId={graphId} viewId={viewId} dataSourceId={dataSourceId}
          branch={settingsBranch}
          onClose={() => setSettingsBranch(null)}
        />
      )}
      {publishBranch && (
        <PublishDraftDialog
          wsId={wsId} graphId={graphId} branchId={publishBranch.branchId} dataSourceId={dataSourceId}
          onClose={() => setPublishBranch(null)}
          canPublishDraft={canManageDraft(publishBranch, me)}
          canPublish={publishBranch.access?.canPublish}
        />
      )}
      {archiveBranch && (
        <ArchiveConfirm
          wsId={wsId} graphId={graphId} branch={archiveBranch}
          isCurrent={archiveBranch.branchId === currentBranchId}
          onClose={() => setArchiveBranch(null)}
        />
      )}
    </Layer>,
    document.body,
  )
}

function DraftCard({
  branch, wsId, graphId, mainHead, isCurrent, canManage,
  onOpen, onSettings, onPublish, onArchive,
}: {
  branch: Branch
  wsId: string
  graphId: string
  mainHead: number
  isCurrent: boolean
  canManage: boolean
  onOpen: () => void
  onSettings: () => void
  onPublish: () => void
  onArchive: () => void
}) {
  const status = draftStatus(branch.baseCommitSeq, mainHead)
  // Someone else's draft opens to look at; what would change it is offered to writers only, and
  // renaming or archiving it to its owner or a maintainer.
  const me = useAuthStore((s) => s.user?.id)
  const canWrite = canWriteDraft(branch, me)
  const canManageIt = canManageDraft(branch, me)
  const live = branch.status === 'open'
  const closed = branch.status === 'merged' || branch.status === 'abandoned'
  return (
    <div
      className={cn(
        'group rounded-xl border bg-canvas-elevated/60 p-3 transition-colors',
        isCurrent ? 'border-accent-lineage/50 ring-1 ring-accent-lineage/25 bg-accent-lineage/[0.04]'
          : 'border-glass-border hover:border-glass-border/80 hover:bg-canvas-elevated',
      )}
    >
      <div className="flex items-start gap-3">
        <OwnerAvatar owner={branch.owner} userNames={branch.userNames} size="md" className="mt-0.5" />
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2">
            <h3 className="text-sm font-semibold text-ink truncate">{branch.name || BRANCH_VOCAB.untitled}</h3>
            <DraftLevelChip level={branch.visibility} />
            {isCurrent && (
              <span className="shrink-0 text-[9px] font-bold uppercase tracking-wide text-accent-lineage bg-accent-lineage/10 px-1.5 py-0.5 rounded">Open now</span>
            )}
            {branch.status === 'publishing' && <PublishingBadge />}
          </div>
          {branch.description ? (
            <p className="text-[12px] text-ink-muted line-clamp-2 mt-0.5">{branch.description}</p>
          ) : (
            <p className="text-[12px] text-ink-muted/60 italic mt-0.5">No description</p>
          )}
          <div className="flex items-center flex-wrap gap-x-2 gap-y-1 mt-2">
            {closed ? (
              <span className="text-[10px] font-semibold text-ink-muted">
                {branch.status === 'merged' ? BRANCH_VOCAB.published : 'Archived'}
              </span>
            ) : (
              <DraftStatusPill status={status} />
            )}
            <span className="text-[11px] text-ink-muted">{ownerName(branch.owner, branch.userNames)}</span>
            <span className="text-ink-muted/40">·</span>
            <span className="text-[11px] text-ink-muted">edited {timeAgo(branch.updatedAt)}</span>
          </div>
        </div>
      </div>

      {/* Actions — none on a published or archived draft; a publishing one only opens and renames */}
      {!closed && (
      <div className="flex items-center gap-1 mt-2.5 pt-2.5 border-t border-glass-border/40">
        <button
          onClick={onOpen}
          disabled={isCurrent}
          className={cn(
            'inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-[12px] font-semibold transition-colors',
            isCurrent ? 'text-ink-muted/60 cursor-default'
              : 'text-accent-lineage hover:bg-accent-lineage/10',
          )}
        >
          {isCurrent ? <><Eye className="w-3.5 h-3.5" /> Viewing</>
            : canWrite ? <><ArrowRight className="w-3.5 h-3.5" /> Open</> : <><Eye className="w-3.5 h-3.5" /> View</>}
        </button>

        {canWrite && live && (
          <PullLatestButton
            variant="manager" wsId={wsId} graphId={graphId}
            branchId={branch.branchId} behind={status.behind}
          />
        )}

        <div className="flex-1" />

        {canManage && canWrite && live && (
          <HoverTip
            className="inline-flex"
            label={`Send this draft to the ${BRANCH_VOCAB.published.toLowerCase()} version everyone sees`}
          >
            <button
              onClick={onPublish}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-[12px] font-medium text-ink-muted hover:text-indigo-500 hover:bg-indigo-500/10 transition-colors"
            >
              <Rocket className="w-3.5 h-3.5" /> {BRANCH_VOCAB.publish}
            </button>
          </HoverTip>
        )}
        {canManageIt && (
        <HoverTip className="inline-flex" label="Rename this draft, describe it, or copy a link to it">
          <button
            onClick={onSettings}
            aria-label="Draft settings"
            className="p-1.5 rounded-lg text-ink-muted/80 hover:text-ink hover:bg-canvas-base transition-colors"
          >
            <Settings2 className="w-3.5 h-3.5" />
          </button>
        </HoverTip>
        )}
        {canManage && canManageIt && live && (
          <HoverTip
            className="inline-flex"
            label={`${BRANCH_VOCAB.archive} this draft`}
            detail="It leaves the list; nothing published changes"
          >
            <button
              onClick={onArchive}
              aria-label={`${BRANCH_VOCAB.archive} this draft`}
              className="p-1.5 rounded-lg text-ink-muted/80 hover:text-rose-500 hover:bg-rose-500/10 transition-colors"
            >
              <Archive className="w-3.5 h-3.5" />
            </button>
          </HoverTip>
        )}
      </div>
      )}
    </div>
  )
}

function ArchiveConfirm({
  wsId, graphId, branch, isCurrent, onClose,
}: {
  wsId: string
  graphId: string
  branch: Branch
  isCurrent: boolean
  onClose: () => void
}) {
  const { notify } = useAppNotifications()
  const abandon = useAbandonDraft(wsId, graphId)
  const run = () => {
    abandon.mutate(branch.branchId, {
      onSuccess: () => { notify('success', `Draft "${branch.name || 'Untitled'}" archived.`); onClose() },
      onError: (e) => notify('error', (e as Error).message),
    })
  }
  return createPortal(
    <>
      <Backdrop open={true} onClick={onClose} zClassName="z-[110]" className="bg-black/50" />
      <div className="fixed inset-0 z-[110] flex items-center justify-center p-4 pointer-events-none">
      <motion.div
        className="pointer-events-auto w-full max-w-sm rounded-2xl bg-canvas border border-glass-border shadow-2xl overflow-hidden"
        initial={{ scale: 0.96, y: 8 }} animate={{ scale: 1, y: 0 }} exit={{ scale: 0.96, y: 8 }}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="px-5 py-4 flex items-start gap-3">
          <span className="flex items-center justify-center w-9 h-9 rounded-xl bg-rose-500/10 shrink-0">
            <Archive className="w-4.5 h-4.5 text-rose-500" />
          </span>
          <div className="min-w-0">
            <h3 className="text-sm font-semibold text-ink">{BRANCH_VOCAB.archive} this draft?</h3>
            <p className="text-[12px] text-ink-muted mt-1">
              <span className="font-medium text-ink">{branch.name || 'Untitled draft'}</span> will be hidden and can no
              longer be edited or published. Its history is kept for the record; its changes are removed after
              the retention period an administrator sets (30 days unless changed).
              {isCurrent && ' You’ll be moved back to the Published version.'}
            </p>
          </div>
        </div>
        <div className="px-5 py-3.5 border-t border-glass-border/60 flex items-center justify-end gap-2">
          <button onClick={onClose} className="px-3 py-1.5 rounded-lg text-sm font-medium text-ink-muted hover:text-ink hover:bg-black/[0.04] dark:hover:bg-white/[0.06]">
            Cancel
          </button>
          <button
            onClick={run}
            disabled={abandon.isPending}
            className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg text-sm font-semibold text-white bg-rose-500 hover:bg-rose-600 shadow-sm disabled:opacity-50"
          >
            {abandon.isPending && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
            {BRANCH_VOCAB.archive} draft
          </button>
        </div>
      </motion.div>
      </div>
    </>,
    document.body,
  )
}

function EmptyState({ hasAny, archived, canManage, onCreate }: {
  hasAny: boolean; archived: boolean; canManage: boolean; onCreate: () => void
}) {
  if (archived && !hasAny) {
    return <p className="text-center text-[12px] text-ink-muted px-6 py-12">No published or archived drafts yet.</p>
  }
  return (
    <div className="flex flex-col items-center justify-center text-center px-6 py-12">
      <span className="flex items-center justify-center w-12 h-12 rounded-2xl bg-canvas-elevated border border-glass-border mb-3">
        <Inbox className="w-5 h-5 text-ink-muted/70" />
      </span>
      <p className="text-sm font-semibold text-ink">{hasAny ? 'No matching drafts' : 'No drafts yet'}</p>
      <p className="text-[12px] text-ink-muted mt-1 max-w-[16rem]">
        {hasAny
          ? 'Try a different search.'
          : 'Create a draft to edit safely. The published version stays as it is until you publish.'}
      </p>
      {!hasAny && canManage && (
        <button
          onClick={onCreate}
          className="mt-4 inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg text-sm font-semibold text-white bg-gradient-to-r from-indigo-500 to-violet-600 hover:from-indigo-600 hover:to-violet-700 shadow-sm"
        >
          <Plus className="w-4 h-4" /> {BRANCH_VOCAB.newDraft}
        </button>
      )}
    </div>
  )
}

function SkeletonRows() {
  return (
    <>
      {[0, 1, 2].map((i) => (
        <div key={i} className="rounded-xl border border-glass-border bg-canvas-elevated/40 p-3 animate-pulse">
          <div className="flex items-start gap-3">
            <div className="w-8 h-8 rounded-full bg-ink-muted/10" />
            <div className="flex-1 space-y-2">
              <div className="h-3 w-1/2 rounded bg-ink-muted/10" />
              <div className="h-2.5 w-3/4 rounded bg-ink-muted/10" />
              <div className="h-2.5 w-1/3 rounded bg-ink-muted/10" />
            </div>
          </div>
        </div>
      ))}
    </>
  )
}
