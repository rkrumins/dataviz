/**
 * React Query hooks for the versioning surface — queries + lifecycle mutations,
 * with the invalidation fan-out that keeps the BranchSwitcher, diff overlay, and
 * history in sync after a save / publish / merge.
 */
import { useCallback } from 'react'
import { keepPreviousData, useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import * as api from '@/services/versioningApiService'
import type { BranchStatusFilter, ChangeListFilter, ChangeListOrigin, DraftLevel, DraftRole, PullRequest, ResolutionMap, ReviewInboxCounts, ReviewInboxPage, ReviewInboxParams, StageOp, Watermark } from '@/services/versioningApiService'
import { INBOX_QUERY_KEY } from '@/hooks/useInbox'
import { workspaceService } from '@/services/workspaceService'
import { SYNC_STATUS_KEY } from '@/features/sync-status/useSyncStatus'
import { invalidateAggregatedEdges } from '@/hooks/useAggregatedLineage'
import { releaseProviderCaches } from '@/providers/providerPool'
import { useBranchStore } from '@/store/branchStore'
import { findLivePrForBranch, isTerminalPr } from '../model/prStatus'
import { recordEvent } from '@/services/telemetryService'
import { jobPollDelayMs } from '@/config/polling'

export const VERSIONING_KEYS = {
  all: ['versioning'] as const,
  // `viewId` is appended only when given, so callers not yet threaded a view (data-source-level
  // consumers) keep the exact same cache key as before — no unintended cache-key churn/refetch.
  resolve: (ws?: string, ds?: string | null, viewId?: string | null) =>
    viewId
      ? ([...VERSIONING_KEYS.all, 'resolve', ws, ds, viewId] as const)
      : ([...VERSIONING_KEYS.all, 'resolve', ws, ds] as const),
  // `viewId` and `status` are appended only when given, so graph-wide callers keep their existing
  // cache key, and invalidating the graph's key still reaches every list.
  branches: (ws?: string, gid?: string | null, viewId?: string | null, status?: BranchStatusFilter[]) =>
    [...VERSIONING_KEYS.all, 'branches', ws, gid, ...(viewId ? [viewId] : []), ...(status ? [{ status }] : [])] as const,
  branchState: (ws?: string, gid?: string | null, bid?: string | null) =>
    [...VERSIONING_KEYS.all, 'state', ws, gid, bid] as const,
  branchMembers: (ws?: string, gid?: string | null, bid?: string | null) =>
    [...VERSIONING_KEYS.all, 'branchMembers', ws, gid, bid] as const,
  branchFreshness: (ws?: string, gid?: string | null, bid?: string | null) =>
    [...VERSIONING_KEYS.all, 'branchFreshness', ws, gid, bid] as const,
  diffVsMain: (ws?: string, gid?: string | null, bid?: string | null) =>
    [...VERSIONING_KEYS.all, 'diffVsMain', ws, gid, bid] as const,
  commitLog: (ws?: string, gid?: string | null, bid?: string | null) =>
    [...VERSIONING_KEYS.all, 'commits', ws, gid, bid ?? 'all'] as const,
  // Under 'entity' so one invalidation of an entity's key prefix covers its summary and history.
  entityHistory: (ws?: string, gid?: string | null, eid?: string | null, bid?: string | null, scope?: string, kind?: string) =>
    [...VERSIONING_KEYS.all, 'entity', ws, gid, eid, 'history', bid ?? 'main', scope ?? 'all', kind ?? 'any'] as const,
  entityRevision: (ws?: string, gid?: string | null, eid?: string | null, vid?: string | null, bid?: string | null) =>
    [...VERSIONING_KEYS.all, 'entity', ws, gid, eid, 'revision', vid, bid ?? 'main'] as const,
  entitySummary: (ws?: string, gid?: string | null, eid?: string | null, bid?: string | null, withValue?: boolean) =>
    [...VERSIONING_KEYS.all, 'entity', ws, gid, eid, 'summary', bid ?? 'main', withValue ? 'value' : 'meta'] as const,
  mergeRequests: (ws?: string, gid?: string | null) =>
    [...VERSIONING_KEYS.all, 'mrs', ws, gid] as const,
  forks: (ws?: string, gid?: string | null) =>
    [...VERSIONING_KEYS.all, 'forks', ws, gid] as const,
  // The workspace's data sources, forks' included — which the workspace's own lists leave out.
  forkSources: (ws?: string | null) =>
    [...VERSIONING_KEYS.all, 'forkSources', ws] as const,
  mergeRequest: (ws?: string, prId?: string | null) =>
    [...VERSIONING_KEYS.all, 'mr', ws, prId] as const,
  // Under the review's own key, so whatever refreshes the review refreshes its history too.
  reviewEvents: (ws?: string, prId?: string | null) =>
    [...VERSIONING_KEYS.mergeRequest(ws, prId), 'events'] as const,
  prDiff: (ws?: string, prId?: string | null) =>
    [...VERSIONING_KEYS.all, 'prDiff', ws, prId] as const,
  prPreview: (ws?: string, prId?: string | null) =>
    [...VERSIONING_KEYS.all, 'prPreview', ws, prId] as const,
  prDiffSummary: (ws?: string, prId?: string | null) =>
    [...VERSIONING_KEYS.all, 'prDiffSummary', ws, prId] as const,
  branchDiffSummary: (ws?: string, gid?: string | null, bid?: string | null) =>
    [...VERSIONING_KEYS.all, 'branchDiffSummary', ws, gid, bid] as const,
  branchViewChanges: (ws?: string, gid?: string | null, bid?: string | null) =>
    [...VERSIONING_KEYS.all, 'branchViewChanges', ws, gid, bid] as const,
  commitDiffSummary: (ws?: string, gid?: string | null, cid?: string | null) =>
    [...VERSIONING_KEYS.all, 'commitDiffSummary', ws, gid, cid] as const,
  // A change list (/graphs/{gid}/diff/*). A draft's sits under its `diffVsMain` key, so every save,
  // pull and refresh that invalidates the draft's diff invalidates its lists too; main between two
  // revisions never changes.
  changeList: (ws?: string, gid?: string | null, origin?: ChangeListOrigin | null) =>
    origin && 'branchId' in origin
      ? ([...VERSIONING_KEYS.diffVsMain(ws, gid, origin.branchId), 'changes'] as const)
      : ([...VERSIONING_KEYS.all, 'changes', ws, gid,
          origin ? `${origin.fromSeq}-${origin.toSeq}` : 'none'] as const),
  viewPrs: (ws?: string, viewId?: string | null, status?: string | null) =>
    [...VERSIONING_KEYS.all, 'viewPrs', ws, viewId, status ?? 'all'] as const,
  dataSourcePrs: (ws?: string, dsId?: string | null, status?: string | null) =>
    [...VERSIONING_KEYS.all, 'dataSourcePrs', ws, dsId, status ?? 'all'] as const,
  viewPrCounts: (ws?: string, viewId?: string | null) =>
    [...VERSIONING_KEYS.all, 'viewPrCounts', ws, viewId] as const,
  // A queue's pages and the counts alone, under one prefix, so whatever changes a review refreshes both.
  reviewInbox: (ws?: string, params?: ReviewInboxParams) =>
    [...VERSIONING_KEYS.all, 'reviewInbox', ws, params ?? {}] as const,
  reviewInboxCounts: (ws?: string | null) =>
    [...VERSIONING_KEYS.all, 'reviewInbox', ws, 'counts'] as const,
  viewCommitLog: (ws?: string, gid?: string | null, viewId?: string | null, graphWide?: boolean, limit?: number) =>
    [...VERSIONING_KEYS.all, 'viewCommits', ws, gid, viewId, !!graphWide, limit ?? 'default'] as const,
  // Under 'viewCommits', so every publish, merge, revert and restore that refreshes the history
  // refreshes these too: a timeline's pages, the history calendar, and what opening a revision takes
  // (how far behind the head it is moves with the head).
  historyPages: (ws?: string, gid?: string | null, scope?: string) =>
    [...VERSIONING_KEYS.all, 'viewCommits', ws, gid, 'pages', scope ?? 'graph'] as const,
  historyMonths: (ws?: string, gid?: string | null, tz?: string, viewId?: string | null) =>
    [...VERSIONING_KEYS.all, 'viewCommits', ws, gid, 'months', tz ?? 'UTC', viewId ?? null] as const,
  revision: (ws?: string, gid?: string | null, seq?: number | null) =>
    [...VERSIONING_KEYS.all, 'viewCommits', ws, gid, 'revision', seq ?? null] as const,
  squashedCommits: (ws?: string, gid?: string | null, cid?: string | null) =>
    [...VERSIONING_KEYS.all, 'squashed', ws, gid, cid] as const,
  projectionWatermark: (ws?: string, gid?: string | null) =>
    [...VERSIONING_KEYS.all, 'watermark', ws, gid] as const,
  restorePreview: (ws?: string, gid?: string | null, cid?: string | null) =>
    [...VERSIONING_KEYS.all, 'restorePreview', ws, gid, cid] as const,
  bootstrap: (ws?: string, ds?: string | null) =>
    [...VERSIONING_KEYS.all, 'bootstrap', ws, ds] as const,
}

// ── Queries ────────────────────────────────────────────────────────────────

/** Resolve a data source → its graph + the caller's open draft. The switcher's spine. Pass
 *  `viewId` (the active Context View) to scope the draft lookup to that view (branch-per-view). */
export function useResolveGraph(wsId?: string, dataSourceId?: string | null, viewId?: string | null) {
  return useQuery({
    queryKey: VERSIONING_KEYS.resolve(wsId, dataSourceId, viewId),
    queryFn: () => api.resolveGraph(wsId!, dataSourceId!, viewId),
    enabled: !!wsId && !!dataSourceId,
    // 5 min: a data source's versioned-graph existence changes rarely, but
    // ≥8 components mount this hook during canvas load — a 30s window let a
    // burst of identical 404s re-fire on every remount/invalidation. Long
    // staleTime collapses them to one lookup per scope per 5 min.
    staleTime: 300_000,
    gcTime: 300_000,
    // Don't retry terminal cases only: a 404 (no versioned graph for this data
    // source) or an explicit provider-down code. R-M1: do NOT match the bare
    // words "unavailable"/"timed out" — those also catch a 503 "Service
    // Unavailable" from a rolling deploy / restarting pod, which IS retryable.
    retry: (n, e) =>
      !/404|not found|provider_(unavailable|loading)/i.test(
        String((e as Error)?.message),
      ) && n < 2,
  })
}

/** Branches on a graph. Omit `viewId` for the graph-wide (Data-Source) list; pass the active
 *  Context View's id to list only THAT view's branches (branch-per-view — what the switcher shows).
 *  Omit `status` for the open and publishing drafts. */
export function useBranches(
  wsId?: string, graphId?: string | null, viewId?: string | null, status?: BranchStatusFilter[],
) {
  return useQuery({
    queryKey: VERSIONING_KEYS.branches(wsId, graphId, viewId, status),
    queryFn: () => api.listBranches(wsId!, graphId!, { viewId, status }),
    enabled: !!wsId && !!graphId,
    staleTime: 15_000,
  })
}

export function useBranchState(wsId?: string, graphId?: string | null, branchId?: string | null) {
  return useQuery({
    queryKey: VERSIONING_KEYS.branchState(wsId, graphId, branchId),
    queryFn: () => api.getBranchState(wsId!, graphId!, branchId!),
    enabled: !!wsId && !!graphId && !!branchId,
    staleTime: 10_000,
  })
}

/** A draft's members and the caller's own role on it. */
export function useBranchMembers(wsId?: string, graphId?: string | null, branchId?: string | null) {
  return useQuery({
    queryKey: VERSIONING_KEYS.branchMembers(wsId, graphId, branchId),
    queryFn: () => api.listBranchMembers(wsId!, graphId!, branchId!),
    enabled: !!wsId && !!graphId && !!branchId,
  })
}

/** What making a draft `visibility` would do — whose staged edits are saved first. Asked only
 *  while a change of level is being confirmed (`visibility` set). */
export function useDraftLevelImpact(
  wsId?: string, graphId?: string | null, branchId?: string | null, visibility?: DraftLevel | null,
) {
  return useQuery({
    queryKey: [...VERSIONING_KEYS.all, 'levelImpact', wsId, graphId, branchId, visibility] as const,
    queryFn: () => api.getDraftLevelImpact(wsId!, graphId!, branchId!, visibility!),
    enabled: !!wsId && !!graphId && !!branchId && !!visibility,
    staleTime: 0,
  })
}

/** The drafts and reviews policy a data source works under. */
export function useDataSourceDraftsPolicy(wsId?: string, dataSourceId?: string | null) {
  return useQuery({
    queryKey: [...VERSIONING_KEYS.all, 'draftsPolicy', wsId, dataSourceId] as const,
    queryFn: () => api.getDataSourceDraftsPolicy(wsId!, dataSourceId!),
    enabled: !!wsId && !!dataSourceId,
    staleTime: 60_000,
  })
}

/** The workspace's open drafts whose owner left, for a workspace admin to hand on. No `wsId` for
 *  anyone else: the server would refuse them. */
export function useDraftsWhoseOwnerLeft(wsId?: string | null) {
  return useQuery({
    queryKey: [...VERSIONING_KEYS.all, 'ownerLeft', wsId] as const,
    queryFn: () => api.listDraftsWhoseOwnerLeft(wsId!),
    enabled: !!wsId,
  })
}

/** When main last advanced here (publish / merge / rollback), per graph. Right after that the
 *  projection has not started yet — the watermark reads idle-and-behind for a moment — and the
 *  status-gated poll below would stop on exactly that reading and never see it catch up. So for a
 *  short window after main moves, behind-and-idle keeps polling too. */
const mainAdvancedAt = new Map<string, number>()
const CATCH_UP_WINDOW_MS = 60_000

/** Since when this client has seen each graph being loaded into memory, or waiting for room there
 *  (residency), for the poll's back-off: `{status, at}`. */
const outSeen = new Map<string, { status: string; at: number }>()
const OUT_BACKOFF_AFTER_MS = 180_000

function outSince(key: string, status: string | undefined, now: number): number | undefined {
  if (status !== 'rehydrating' && status !== 'waiting_capacity') {
    outSeen.delete(key)
    return undefined
  }
  const seen = outSeen.get(key)
  if (seen?.status === status) return seen.at
  outSeen.set(key, { status, at: now })
  return now
}
function expectCatchUp(wsId?: string, graphId?: string | null) {
  if (wsId && graphId) mainAdvancedAt.set(`${wsId}:${graphId}`, Date.now())
}

/** How often to re-read the watermark (false = stop): while forced; while catching up,
 *  rebuilding, waiting for an operator's reseed or being loaded into memory (and slowly while it
 *  waits for room there); and, for a short window after main advanced, while merely behind — until the
 *  projection has had its chance to start. A recorded failure ends that window early, but keeps a
 *  slow poll while behind: the projector retries after its backoff, and only a fresh read shows
 *  the route back on FalkorDB. While a new version is built beside the key that serves (a rebuild
 *  or a move, which leave the graph in sync until they switch), at least every 15 s. */
export function watermarkPollInterval(
  d: Pick<Watermark, 'fresh' | 'status' | 'lastError' | 'candidate'> | undefined, force: boolean,
  advancedAt: number | undefined, now: number, outSince?: number,
): number | false {
  if (force) return 3_000
  const every = behindPollInterval(d, advancedAt, now, outSince)
  return d?.candidate && (every === false || every > 15_000) ? 15_000 : every
}

function behindPollInterval(
  d: Pick<Watermark, 'fresh' | 'status' | 'lastError'> | undefined, advancedAt: number | undefined, now: number,
  outSince?: number,
): number | false {
  if (!d || d.fresh !== false) return false
  // A load or a wait for room can go on for long: after a few minutes, once a minute.
  if ((d.status === 'rehydrating' || d.status === 'waiting_capacity') && outSince !== undefined
    && now - outSince >= OUT_BACKOFF_AFTER_MS) return 60_000
  const active = d.status === 'projecting' || d.status === 'rebuilding' || d.status === 'reseeding'
    || d.status === 'rehydrating'
  if (d.status === 'waiting_capacity') return 15_000
  const justAdvanced = advancedAt !== undefined && now - advancedAt < CATCH_UP_WINDOW_MS
  if (active || (justAdvanced && !d.lastError)) return 3_000
  return d.lastError ? 30_000 : false
}

/** Poll a graph's projection freshness; drives the "refreshing…" badge. Polls every 3s ONLY while a
 *  projection is actively catching up (status projecting/rebuilding), then stops. A graph that is
 *  merely behind-and-idle (no FalkorDB worker running) is not polled — otherwise it would poll
 *  forever; one whose last pass failed is re-read every 30s, so the retry landing is seen. A merge/publish invalidates this query, so a freshly-started projection is picked up.
 *  `opts.force` keeps the poll alive REGARDLESS of status — the Data health rebuild flow needs to
 *  observe the terminal transition (idle + lastError = failed), which the status-gated poll would
 *  stop one tick short of. */
export function useProjectionWatermark(
  wsId?: string, graphId?: string | null, opts?: { force?: boolean },
) {
  const force = opts?.force ?? false
  return useQuery({
    queryKey: VERSIONING_KEYS.projectionWatermark(wsId, graphId),
    queryFn: () => api.getWatermark(wsId!, graphId!),
    enabled: !!wsId && !!graphId,
    refetchInterval: (q) => {
      const now = Date.now()
      return watermarkPollInterval(q.state.data, force, mainAdvancedAt.get(`${wsId}:${graphId}`), now,
        outSince(`${wsId}:${graphId}`, q.state.data?.status, now))
    },
    staleTime: 2_000,
    refetchOnWindowFocus: false,
  })
}

/** Live "is this draft behind main?" — the "notified right away" signal. Isolated by design: its OWN
 *  query key (never shared), a CONSTANT poll interval (not a function that can thrash), and it only
 *  runs while a draft is open (`enabled` on branchId). Structurally cannot cause a render loop. */
/** Per draft: the head its reader last caught up with — others' saves since are news
 *  (`savedSince`) — and when the draft or main last moved. One reader per tab, so module-level. */
const caughtUpTo = new Map<string, number>()
const lastMoved = new Map<string, { at: number; seen: string }>()

/** The reader caught up with a draft at `headCommitSeq` (they refreshed it). */
export function markDraftCaughtUp(branchId: string, headCommitSeq: number) {
  caughtUpTo.set(branchId, headCommitSeq)
}

/** Every 10 s while the draft or main is moving; every 60 s once both were still for two minutes. */
export function freshnessPollInterval(lastMovedAt: number, now: number = Date.now()): number {
  return now - lastMovedAt > 120_000 ? 60_000 : 10_000
}

/** The draft poll: is main ahead of it, is it still open, what may its reader do with it, and what
 *  did others save into it since the reader last caught up (the first poll learns the head). Polls
 *  faster while things move; a hidden tab doesn't poll (react-query's default). */
export function useBranchFreshness(wsId?: string, graphId?: string | null, branchId?: string | null) {
  return useQuery({
    queryKey: VERSIONING_KEYS.branchFreshness(wsId, graphId, branchId),
    queryFn: async () => {
      const f = await api.getBranchFreshness(wsId!, graphId!, branchId!, caughtUpTo.get(branchId!) ?? null)
      if (!caughtUpTo.has(branchId!) && f.headCommitSeq != null) caughtUpTo.set(branchId!, f.headCommitSeq)
      const seen = `${f.headCommitSeq}:${f.mainHeadCommitSeq}:${f.status}`
      if (lastMoved.get(branchId!)?.seen !== seen) lastMoved.set(branchId!, { at: Date.now(), seen })
      return f
    },
    enabled: !!wsId && !!graphId && !!branchId,
    refetchInterval: () => freshnessPollInterval(lastMoved.get(branchId ?? '')?.at ?? Date.now()),
    refetchOnWindowFocus: true,
    staleTime: 5_000,
  })
}

/** Show what others saved into a draft: its reader is caught up with `headCommitSeq`, and the canvas
 *  and the draft's own views reload, as after a pull. */
export function useRefreshDraftFromOthers(wsId?: string, graphId?: string | null) {
  const qc = useQueryClient()
  const bumpDraftEpoch = useBranchStore((s) => s.bumpDraftEpoch)
  return useCallback((branchId: string, headCommitSeq: number) => {
    markDraftCaughtUp(branchId, headCommitSeq)
    qc.invalidateQueries({ queryKey: VERSIONING_KEYS.branchState(wsId, graphId, branchId) })
    qc.invalidateQueries({ queryKey: VERSIONING_KEYS.diffVsMain(wsId, graphId, branchId) })
    qc.invalidateQueries({ queryKey: VERSIONING_KEYS.commitLog(wsId, graphId, branchId) })
    qc.invalidateQueries({ queryKey: [...VERSIONING_KEYS.all, 'branch', wsId, graphId, branchId] })
    qc.invalidateQueries({ queryKey: VERSIONING_KEYS.branchFreshness(wsId, graphId, branchId) })
    // What the providers cached was read before the others' saves: drop it, then re-key the draft's
    // reads (and remount the canvas) — main did not move, the draft did.
    releaseProviderCaches()
    bumpDraftEpoch()
    invalidateAggregatedEdges()
  }, [qc, bumpDraftEpoch, wsId, graphId])
}

/** One branch as the lists show it, with who committed to it (`contributors`). */
export function useBranch(wsId?: string, graphId?: string | null, branchId?: string | null) {
  return useQuery({
    queryKey: [...VERSIONING_KEYS.all, 'branch', wsId, graphId, branchId] as const,
    queryFn: () => api.getBranch(wsId!, graphId!, branchId!),
    enabled: !!wsId && !!graphId && !!branchId,
    staleTime: 30_000,
  })
}

export function useDiffVsMain(
  wsId?: string, graphId?: string | null, branchId?: string | null, { slim = false }: { slim?: boolean } = {},
) {
  const key = VERSIONING_KEYS.diffVsMain(wsId, graphId, branchId)
  return useQuery({
    queryKey: slim ? [...key, 'slim'] : key,
    queryFn: () => api.getDiffVsMain(wsId!, graphId!, branchId!, { slim }),
    enabled: !!wsId && !!graphId && !!branchId,
    staleTime: 10_000,
    // A draft past the tree's cap says so at once (409 too_large_for_tree): its readers move to
    // its change list (`/diff/index`, `/diff/summary`), and asking again changes nothing.
    retry: (n, err) => !(err instanceof api.DiffTooLargeError) && n < 1,
  })
}

/** How many entities and relationships a draft changes, from the slim diff the draft bar reads (one
 *  query, shared): its count past the tree's cap — one indexed count, at once at any size — else its
 *  entries. Whether there is anything to publish, before or without its counts by kind and status. */
export function useDraftChangedTotal(wsId?: string, graphId?: string | null, branchId?: string | null) {
  const q = useDiffVsMain(wsId, graphId, branchId, { slim: true })
  const d = q.data
  const total = d ? (d.tooLarge?.changed ?? d.added.length + d.removed.length + d.modified.length)
    : q.error instanceof api.DiffTooLargeError ? q.error.changed : undefined
  return { total, isFetching: q.isFetching }
}

export function useCommitLog(wsId?: string, graphId?: string | null, branchId?: string | null) {
  return useQuery({
    queryKey: VERSIONING_KEYS.commitLog(wsId, graphId, branchId),
    queryFn: () => api.getCommitLog(wsId!, graphId!, branchId ? { branchId } : {}),
    enabled: !!wsId && !!graphId,
    staleTime: 15_000,
  })
}

/** Revisions fetched per page. */
export const ENTITY_HISTORY_PAGE = 25

/** An entity's revisions, newest first, a page at a time — `main`'s and the viewed draft's own
 *  (`branchId`), narrowed by `scope`. `enabled: false` until the history is actually shown. */
export function useEntityHistoryPages(
  wsId: string | undefined,
  graphId: string | null | undefined,
  entityId: string | null | undefined,
  opts: { branchId?: string | null; scope?: api.HistoryScope; kind?: 'node' | 'edge'; enabled?: boolean } = {},
) {
  const { branchId, scope = 'all', kind, enabled = true } = opts
  return useInfiniteQuery({
    queryKey: VERSIONING_KEYS.entityHistory(wsId, graphId, entityId, branchId, scope, kind),
    queryFn: ({ pageParam }) => api.getEntityHistoryPage(wsId!, graphId!, entityId!, {
      branchId, scope, kind, limit: ENTITY_HISTORY_PAGE, before: pageParam,
    }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => (last.hasMore ? last.nextBefore ?? null : null),
    enabled: enabled && !!wsId && !!graphId && !!entityId,
    staleTime: 30_000,
  })
}

/** One revision of an entity with the entity as it left it — read when asked for (a revision's
 *  "As it was"), and kept: a revision does not change. */
export function useEntityRevision(
  wsId: string | undefined,
  graphId: string | null | undefined,
  entityId: string | null | undefined,
  versionId: string | null | undefined,
  opts: { branchId?: string | null; kind?: 'node' | 'edge'; enabled?: boolean } = {},
) {
  const { branchId, kind, enabled = true } = opts
  return useQuery({
    queryKey: VERSIONING_KEYS.entityRevision(wsId, graphId, entityId, versionId, branchId),
    queryFn: () => api.getEntityRevision(wsId!, graphId!, entityId!, versionId!, { branchId, kind }),
    enabled: enabled && !!wsId && !!graphId && !!entityId && !!versionId,
    staleTime: Infinity,
  })
}

/** Who created an entity and who last changed it on the line being read, its revision counts
 *  and (`includeValue`) its current value and token — a few index lookups, never the whole
 *  history. */
export function useEntitySummary(
  wsId: string | undefined,
  graphId: string | null | undefined,
  entityId: string | null | undefined,
  opts: { branchId?: string | null; kind?: 'node' | 'edge'; includeValue?: boolean } = {},
) {
  const { branchId, kind, includeValue = false } = opts
  return useQuery({
    queryKey: VERSIONING_KEYS.entitySummary(wsId, graphId, entityId, branchId, includeValue),
    queryFn: () => api.getEntitySummary(wsId!, graphId!, entityId!, { branchId, kind, includeValue }),
    enabled: !!wsId && !!graphId && !!entityId,
    staleTime: 15_000,
  })
}

export function useMergeRequests(wsId?: string, graphId?: string | null) {
  return useQuery({
    queryKey: VERSIONING_KEYS.mergeRequests(wsId, graphId),
    queryFn: () => api.listMergeRequests(wsId!, graphId!),
    enabled: !!wsId && !!graphId,
    staleTime: 15_000,
  })
}

/** A graph's forks, those in the trash included. Not retried: an old backend answers 404. */
export function useForks(wsId?: string, graphId?: string | null) {
  return useQuery({
    queryKey: VERSIONING_KEYS.forks(wsId, graphId),
    queryFn: () => api.listForks(wsId!, graphId!),
    enabled: !!wsId && !!graphId,
    staleTime: 15_000,
    retry: false,
  })
}

/** Every data source in the workspace, forks' included: what a fork's screens read its `forkOf`,
 *  and its parent's label, from. Read only when `enabled`. */
export function useDataSourcesWithForks(wsId?: string | null, enabled = true) {
  return useQuery({
    queryKey: VERSIONING_KEYS.forkSources(wsId),
    queryFn: () => workspaceService.listDataSources(wsId!, { includeForks: true }),
    enabled: enabled && !!wsId,
    staleTime: 60_000,
  })
}

/** The open review for `branchId`, if there is one — at most one can exist (the backend enforces
 *  "one live PR per source branch"). This is what lets a surface ask "is this branch already in
 *  review?" instead of blindly offering to raise another PR. `pending` matters: until the list has
 *  loaded we don't yet know, and callers must not act as though the answer is "no". */
export function useLivePrForBranch(wsId?: string, graphId?: string | null, branchId?: string | null) {
  const q = useMergeRequests(wsId, graphId)
  return {
    livePr: findLivePrForBranch(q.data, branchId),
    pending: q.isPending,
  }
}

/** One PR's detail (works for draft MRs and fork PRs — the endpoint dispatches).
 *
 *  Polled while LIVE only. A PR is a collaborative surface: someone else can merge and move `main`
 *  while this drawer sits open, which flips the server's `behind` flag — the very thing that gates
 *  the Merge button. Without a poll the reviewer sits on a stale PR and gets a surprise 409. A
 *  terminal (merged/closed) PR is immutable, so polling it is pure waste — hence the condition, the
 *  same shape `useProjectionWatermark` uses. */
export function useMergeRequest(wsId?: string, prId?: string | null) {
  return useQuery({
    queryKey: VERSIONING_KEYS.mergeRequest(wsId, prId),
    queryFn: () => api.getMergeRequest(wsId!, prId!),
    enabled: !!wsId && !!prId,
    staleTime: 10_000,
    refetchInterval: (q) => (isTerminalPr(q.state.data?.status) ? false : 20_000),
    refetchOnWindowFocus: true,
  })
}

/** A PR's itemised Files Changed (for the unified ChangesPanel). */
export function usePullRequestDiff(wsId?: string, prId?: string | null) {
  return useQuery({
    queryKey: VERSIONING_KEYS.prDiff(wsId, prId),
    queryFn: () => api.getMergeRequestDiff(wsId!, prId!),
    enabled: !!wsId && !!prId,
    staleTime: 15_000,
    // A review too large to diff in a request says so at once; asking again changes nothing.
    retry: (n, err) => !(err instanceof api.DiffTooLargeError) && n < 1,
  })
}

/** Pre-merge dry-run: clean flag + conflict set + change counts. */
export function usePreviewMergeRequest(wsId?: string, prId?: string | null) {
  return useQuery({
    queryKey: VERSIONING_KEYS.prPreview(wsId, prId),
    queryFn: () => api.previewMergeRequest(wsId!, prId!),
    enabled: !!wsId && !!prId,
    staleTime: 15_000,
  })
}

// ── Hierarchical diff + view review layer ────────────────────────────────────

/** Top-level groups of a PR's hierarchical Files Changed (children load lazily). */
export function usePrDiffSummary(wsId?: string, prId?: string | null, limit?: number) {
  return useQuery({
    // The limit is part of the answer: an inbox row's count (1 group) is not the drawer's tree.
    queryKey: [...VERSIONING_KEYS.prDiffSummary(wsId, prId), limit ?? null],
    queryFn: ({ signal }) => changeListTry(signal, () => api.getMergeRequestDiffSummary(wsId!, prId!, limit)),
    enabled: !!wsId && !!prId,
    staleTime: 15_000,
    ...CHANGE_LIST_RETRY,
  })
}

/** Top-level groups of a draft's hierarchical diff (the canvas Changes panel). */
export function useBranchDiffSummary(
  wsId?: string, graphId?: string | null, branchId?: string | null, limit?: number,
) {
  return useQuery({
    queryKey: VERSIONING_KEYS.branchDiffSummary(wsId, graphId, branchId),
    queryFn: ({ signal }) => changeListTry(signal, () => api.getBranchDiffSummary(wsId!, graphId!, branchId!, limit)),
    enabled: !!wsId && !!graphId && !!branchId,
    staleTime: 10_000,
    ...CHANGE_LIST_RETRY,
  })
}

/** What a draft changes in views: views it creates (imports waiting to go live), imports staged
 *  for views here, and layer edits. A draft with only these is still worth publishing. */
export function useBranchViewChanges(wsId?: string, graphId?: string | null, branchId?: string | null) {
  return useQuery({
    queryKey: VERSIONING_KEYS.branchViewChanges(wsId, graphId, branchId),
    queryFn: () => api.getBranchViewChanges(wsId!, graphId!, branchId!),
    enabled: !!wsId && !!graphId && !!branchId,
    staleTime: 10_000,
  })
}

/** One commit's hierarchical diff — the History tab drill-down (gated on an expanded commit). */
export function useCommitDiffSummary(wsId?: string, graphId?: string | null, commitId?: string | null) {
  return useQuery({
    queryKey: VERSIONING_KEYS.commitDiffSummary(wsId, graphId, commitId),
    queryFn: () => api.getCommitDiffSummary(wsId!, graphId!, commitId!),
    enabled: !!wsId && !!graphId && !!commitId,
    staleTime: 60_000,   // a commit is immutable
    ...CHANGE_LIST_RETRY,
  })
}

// ── Change lists: a draft's changes, or main's between two revisions, at any size ──────────────

/** A draft's lists move with it; main between two revisions is fixed for good. */
export const changeListStale = (origin?: ChangeListOrigin | null) =>
  origin && !('branchId' in origin) ? Infinity : 10_000

/** Rows a change list page holds. */
export const CHANGE_LIST_PAGE = 100

/** How long a change list the server is still preparing is asked for again, from a fetch's first
 *  try, before it shows as failed — with a Try again, which is a new fetch with a budget of its own. */
export const CHANGE_LIST_RETRY_BUDGET_MS = 180_000

// When each fetch of a change list began, by the abort signal React Query hands all of its tries.
const fetchBegan = new WeakMap<AbortSignal, number>()

/** One try of a change-list fetch: what it throws says when the fetch began, so
 *  {@link changeListRetry} keeps to its budget however long each try took. */
export async function changeListTry<T>(signal: AbortSignal, call: () => Promise<T>): Promise<T> {
  if (!fetchBegan.has(signal)) fetchBegan.set(signal, Date.now())
  try {
    return await call()
  } catch (err) {
    if (err && typeof err === 'object') (err as { fetchBegan?: number }).fetchBegan = fetchBegan.get(signal)
    throw err
  }
}

/** A change list the server is still preparing answers busy (503) or outlasts the request (504),
 *  or the connection drops ("Failed to fetch") — and the server goes on building it, then keeps
 *  it for every reader. So it is asked again rather than shown as failed: for
 *  {@link CHANGE_LIST_RETRY_BUDGET_MS} from the fetch's first try where the try said when that was
 *  ({@link changeListTry}), else up to 24 times. One the server couldn't build
 *  (`change_list_failed`) is shown as failed at once: asked again, it would fail the same way.
 *  Anything else is asked once more, as every query is. */
export function changeListRetry(failureCount: number, error: unknown): boolean {
  if ((error as { type?: string } | null)?.type === 'change_list_failed') return false
  const status = (error as { status?: number } | null)?.status
  const preparing = status === 503 || status === 504 || error instanceof TypeError
  if (!preparing) return failureCount < 1
  const began = (error as { fetchBegan?: number }).fetchBegan
  return began != null ? Date.now() - began < CHANGE_LIST_RETRY_BUDGET_MS : failureCount < 24
}

export const changeListRetryDelay = (attempt: number) => Math.min(8_000, 1_000 * 2 ** attempt)

/** How the change-list queries retry (:func:`changeListRetry`). */
export const CHANGE_LIST_RETRY = { retry: changeListRetry, retryDelay: changeListRetryDelay } as const

/** A change list's counts by kind, status and type (the same index its pages come from). */
export function useChangeSummary(wsId?: string, graphId?: string | null, origin?: ChangeListOrigin | null) {
  return useQuery({
    queryKey: [...VERSIONING_KEYS.changeList(wsId, graphId, origin), 'summary'],
    queryFn: ({ signal }) => changeListTry(signal, () => api.getChangeSummary(wsId!, graphId!, origin!)),
    enabled: !!wsId && !!graphId && !!origin,
    staleTime: changeListStale(origin),
    ...CHANGE_LIST_RETRY,
  })
}

/** A change list a page at a time, narrowed by `filter`; `fetchNextPage` follows the server's offset,
 *  or — a draft too large to list, in the order it was saved — its cursor.
 *  `summary`: each row says what it changed; `paths`: where it sits. */
export function useChangeEntries(
  wsId: string | undefined, graphId: string | null | undefined, origin: ChangeListOrigin | null | undefined,
  filter: ChangeListFilter = {},
  { enabled = true, summary = false, paths = false }: { enabled?: boolean; summary?: boolean; paths?: boolean } = {},
) {
  return useInfiniteQuery({
    queryKey: [...VERSIONING_KEYS.changeList(wsId, graphId, origin), 'entries', filter.kind ?? 'all',
      (filter.statuses ?? []).join(','), filter.type ?? '', (filter.q ?? '').trim(), summary ? 'summary' : 'plain',
      paths ? 'paths' : 'flat'],
    queryFn: ({ pageParam, signal }) => changeListTry(signal,
      () => api.getChangeEntries(wsId!, graphId!, origin!, filter, pageParam, CHANGE_LIST_PAGE, summary, paths)),
    initialPageParam: { offset: 0 } as api.ChangeListPageParam,
    getNextPageParam: (last): api.ChangeListPageParam | undefined => (!last.hasMore ? undefined
      : last.order === 'saved' && last.cursor ? { cursor: last.cursor } : { offset: last.offset + last.entries.length }),
    enabled: enabled && !!wsId && !!graphId && !!origin,
    staleTime: changeListStale(origin),
    ...CHANGE_LIST_RETRY,
  })
}

/** One entity before and after, fetched when its row is opened. */
export function useChangeEntry(
  wsId?: string, graphId?: string | null, origin?: ChangeListOrigin | null, entityId?: string | null,
) {
  return useQuery({
    queryKey: [...VERSIONING_KEYS.changeList(wsId, graphId, origin), 'entry', entityId],
    queryFn: () => api.getChangeEntry(wsId!, graphId!, origin!, entityId!),
    enabled: !!wsId && !!graphId && !!origin && !!entityId,
    staleTime: changeListStale(origin),
  })
}

/** Every change of an origin, compact — what the canvas marks entities by. */
export function useChangeIndex(wsId?: string, graphId?: string | null, origin?: ChangeListOrigin | null) {
  return useQuery({
    queryKey: [...VERSIONING_KEYS.changeList(wsId, graphId, origin), 'index'],
    queryFn: ({ signal }) => changeListTry(signal, () => api.getChangeIndex(wsId!, graphId!, origin!)),
    enabled: !!wsId && !!graphId && !!origin,
    staleTime: changeListStale(origin),
    ...CHANGE_LIST_RETRY,
  })
}

/** PRs raised from a view. */
export function useViewPullRequests(wsId?: string, viewId?: string | null, status?: string) {
  return useQuery({
    queryKey: VERSIONING_KEYS.viewPrs(wsId, viewId, status),
    queryFn: () => api.listViewPullRequests(wsId!, viewId!, status ? { status } : {}),
    enabled: !!wsId && !!viewId,
    staleTime: 15_000,
  })
}

/** The endpoint's largest page. */
const DS_PRS_PAGE = 500

/** Every open PR (status=open) on a data source, page by page until a short page: an open PR
 *  awaiting review must not fall off the end of one page. */
async function listAllOpenDataSourcePrs(wsId: string, dataSourceId: string): Promise<PullRequest[]> {
  const all: PullRequest[] = []
  for (let offset = 0; ; offset += DS_PRS_PAGE) {
    const page = await api.listDataSourcePullRequests(wsId, dataSourceId, { status: 'open', limit: DS_PRS_PAGE, offset })
    all.push(...page)
    if (page.length < DS_PRS_PAGE) return all
  }
}

/** All PRs against a data source (gated — only fetched when the user opts into the wider view).
 *  `status='open'` reads every open PR, not just the first page. */
export function useDataSourcePullRequests(
  wsId?: string, dataSourceId?: string | null, status?: string, enabled = true,
) {
  return useQuery({
    queryKey: VERSIONING_KEYS.dataSourcePrs(wsId, dataSourceId, status),
    queryFn: () => status === 'open'
      ? listAllOpenDataSourcePrs(wsId!, dataSourceId!)
      : api.listDataSourcePullRequests(wsId!, dataSourceId!, status ? { status } : {}),
    enabled: !!wsId && !!dataSourceId && enabled,
    staleTime: 15_000,
    // A 404 is terminal (the data source has no versioned graph).
    retry: (n, e) => !/404|not found/i.test(String((e as Error)?.message)) && n < 1,
  })
}

/** Reviews the review inbox reads per page. */
export const REVIEW_INBOX_PAGE = 25

/** One queue of the review inbox, page by page ("Load more"), searched and filtered on the server.
 *  While another queue or filter loads, the last one stays on screen. */
/** The Review Center's scope when it spans every workspace the reader can read. */
const ALL_WORKSPACES = '*'

/** One workspace's inbox — or, with `wsId` null, the reader's reviews across every workspace
 *  they can read (the Review Center). `undefined` waits for the workspace to be known. */
export function useReviewInbox(wsId: string | null | undefined, params: Omit<ReviewInboxParams, 'limit' | 'offset'>) {
  return useInfiniteQuery<ReviewInboxPage>({
    queryKey: VERSIONING_KEYS.reviewInbox(wsId ?? ALL_WORKSPACES, params),
    queryFn: ({ pageParam }) => {
      const page = { ...params, limit: REVIEW_INBOX_PAGE, offset: pageParam as number }
      return wsId === null ? api.getReviewCenter(page) : api.getReviewInbox(wsId!, page)
    },
    initialPageParam: 0,
    getNextPageParam: (last, pages) => {
      const loaded = pages.reduce((n, p) => n + p.items.length, 0)
      return last.items.length > 0 && loaded < last.total ? loaded : undefined
    },
    enabled: wsId !== undefined && wsId !== '' && !!params.queue,
    placeholderData: keepPreviousData,
    staleTime: 15_000,
    refetchOnWindowFocus: true,
  })
}

/** Counts across every workspace the reader can read, with each workspace's own — the sidebar's
 *  Reviews badge and the Review Center's workspace picker. Read again every minute. */
export function useReviewCenterCounts(enabled = true) {
  return useQuery({
    queryKey: VERSIONING_KEYS.reviewInboxCounts(ALL_WORKSPACES),
    queryFn: () => api.getReviewCenterCounts(),
    enabled,
    staleTime: 15_000,
    refetchInterval: 60_000,
    refetchOnWindowFocus: true,
  })
}

/** Each review-inbox queue's count and unread count — the Reviews badge — read again every minute. */
export function useReviewInboxCounts(wsId?: string | null, enabled = true) {
  return useQuery<ReviewInboxCounts>({
    queryKey: VERSIONING_KEYS.reviewInboxCounts(wsId ?? undefined),
    queryFn: () => api.getReviewInboxCounts(wsId!),
    enabled: !!wsId && enabled,
    staleTime: 15_000,
    refetchInterval: 60_000,
    refetchOnWindowFocus: true,
  })
}

/** The reader looked at a review: the inbox, its counts and the bell are read again. */
export function useMarkReviewSeen(wsId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (prId: string) => api.markReviewSeen(wsId, prId),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: [...VERSIONING_KEYS.all, 'reviewInbox'] })
      qc.invalidateQueries({ queryKey: INBOX_QUERY_KEY })
    },
  })
}

/** Active-PR counts for a view's canvas indicator. */
export function useViewPrCounts(wsId?: string, viewId?: string | null) {
  return useQuery({
    queryKey: VERSIONING_KEYS.viewPrCounts(wsId, viewId),
    queryFn: () => api.getViewPrCounts(wsId!, viewId!),
    enabled: !!wsId && !!viewId,
    staleTime: 20_000,
  })
}

/** A view's change history. "This view" (default) shows the view's PUBLISHED timeline
 *  (its squash-publishes + shared graph-level events) — equal to the whole-graph log for a
 *  single-view source, with each squash drillable via {@link useSquashedCommits}. Graph-wide
 *  shows the full `main` log. */
export function useViewCommitLog(
  wsId?: string, graphId?: string | null,
  opts: { viewId?: string | null; graphWide?: boolean; limit?: number } = {},
) {
  const { viewId, graphWide, limit } = opts
  return useQuery({
    queryKey: VERSIONING_KEYS.viewCommitLog(wsId, graphId, viewId, graphWide, limit),
    queryFn: () =>
      api.getCommitLog(wsId!, graphId!,
        graphWide || !viewId
          ? { limit }
          : { originatingViewId: viewId, publishedOnly: true, limit }),
    enabled: !!wsId && !!graphId && (graphWide || !!viewId),
    staleTime: 15_000,
  })
}

/** Revisions fetched per page of a history timeline. */
export const HISTORY_PAGE = 50

/** Whose history a timeline lists: a draft's own commits, a view's published timeline, or the
 *  whole graph's. */
export type HistoryScope =
  | { kind: 'draft'; branchId: string }
  | { kind: 'view'; viewId: string }
  | { kind: 'graph' }

/** A history timeline, newest first, a page at a time. Paged by `before` (the oldest revision
 *  already listed), so a walk neither skips nor repeats one while new revisions land. */
export function useHistoryPages(
  wsId: string | undefined, graphId: string | null | undefined, scope: HistoryScope, enabled = true,
  origin: api.CommitOrigin | null = null,
) {
  const scopeKey = (scope.kind === 'draft' ? `draft:${scope.branchId}`
    : scope.kind === 'view' ? `view:${scope.viewId}` : 'graph') + (origin ? `:${origin}` : '')
  return useInfiniteQuery({
    queryKey: VERSIONING_KEYS.historyPages(wsId, graphId, scopeKey),
    queryFn: ({ pageParam }) => api.getCommitLog(wsId!, graphId!, {
      ...(scope.kind === 'draft' ? { branchId: scope.branchId }
        : scope.kind === 'view' ? { originatingViewId: scope.viewId, publishedOnly: true } : {}),
      ...(origin ? { origin } : {}),
      limit: HISTORY_PAGE,
      ...(pageParam != null ? { before: pageParam } : {}),
    }),
    initialPageParam: null as number | null,
    getNextPageParam: (last) => (last.hasMore && last.nextBefore != null ? last.nextBefore : undefined),
    enabled: enabled && !!wsId && !!graphId,
    staleTime: 15_000,
  })
}

/** The reader's time zone, which the history calendar counts days and months in. */
export function readerTimeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'
  } catch {
    return 'UTC'
  }
}

/** Published's revisions by month and day, in the reader's time zone — the month picker's heat. */
export function useHistoryMonths(
  wsId: string | undefined, graphId: string | null | undefined, viewId?: string | null, enabled = true,
) {
  const tz = readerTimeZone()
  return useQuery({
    queryKey: VERSIONING_KEYS.historyMonths(wsId, graphId, tz, viewId),
    queryFn: () => api.getHistoryMonths(wsId!, graphId!, { tz, originatingViewId: viewId }),
    enabled: enabled && !!wsId && !!graphId,
    staleTime: 60_000,
  })
}

/** One revision of Published and what opening it takes: asked before the canvas reads it. */
export function useRevision(wsId: string | undefined, graphId: string | null | undefined, seq: number | null) {
  return useQuery({
    queryKey: VERSIONING_KEYS.revision(wsId, graphId, seq),
    queryFn: () => api.getRevision(wsId!, graphId!, seq!),
    enabled: !!wsId && !!graphId && seq != null,
    staleTime: 30_000,
    // A revision that isn't one is an answer, not an outage.
    retry: (n, err) => n < 1 && (err as { status?: number })?.status !== 404,
  })
}

/** The raw draft commits squashed into a publish/merge commit — lazily loaded when the user
 *  expands a "merged N commits" row. Immutable once published, so cache it long. */
export function useSquashedCommits(
  wsId?: string, graphId?: string | null, commitId?: string | null, enabled = true,
) {
  return useQuery({
    queryKey: VERSIONING_KEYS.squashedCommits(wsId, graphId, commitId),
    queryFn: () => api.getSquashedCommits(wsId!, graphId!, commitId!, { limit: 100 }),
    enabled: !!wsId && !!graphId && !!commitId && enabled,
    staleTime: 5 * 60_000,
  })
}

// ── Mutations ────────────────────────────────────────────────────────────────

/** Enable version control for a data source (create-or-seed its versioned graph). */
/** Start the enablement job (202 + jobId). The status poll below takes over from here. */
export function useBootstrapGraph(wsId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ dataSourceId, reason }: { dataSourceId: string; reason?: string }) =>
      api.bootstrapGraph(wsId, dataSourceId, { reason }),
    onSuccess: (_res, { dataSourceId }) => {
      qc.invalidateQueries({ queryKey: VERSIONING_KEYS.bootstrap(wsId, dataSourceId) })
      qc.invalidateQueries({ queryKey: VERSIONING_KEYS.resolve(wsId, dataSourceId) })
      qc.invalidateQueries({ queryKey: VERSIONING_KEYS.all })
    },
  })
}

/** Live progress of the enablement job. Polls ONLY while a job is actually running —
 *  a completed/failed/absent job settles to no network at all (the storm-safe pattern
 *  the projection watermark uses) — and less often the longer it runs (`jobPollDelayMs`):
 *  a copy takes minutes to hours. A job paused for a decision (`needs_decision`) is not
 *  polled either: it can wait for days, nothing moves until someone decides, and deciding
 *  refetches it. `seed` renders instantly from /resolve on reload. */
export function useBootstrapStatus(
  wsId?: string, dataSourceId?: string | null,
  opts: { enabled?: boolean; seed?: api.BootstrapJob | null } = {},
) {
  const enabled = (opts.enabled ?? true) && !!wsId && !!dataSourceId
  return useQuery({
    queryKey: VERSIONING_KEYS.bootstrap(wsId, dataSourceId),
    queryFn: () => api.getBootstrapStatus(wsId!, dataSourceId!),
    enabled,
    initialData: opts.seed ?? undefined,
    retry: false,                          // 404 = never started; don't hammer
    refetchInterval: (q) => {
      const s = (q.state.data as api.BootstrapJob | undefined)?.status
      return s === 'pending' || s === 'running' ? jobPollDelayMs(q.state.dataUpdateCount) : false
    },
    refetchIntervalInBackground: false,    // a hidden tab doesn't poll
  })
}

/** Resume a failed copy (or start it over) / give up and restore the data source. */
export function useRetryBootstrap(wsId: string, dataSourceId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ mode = 'resume', reason }: { mode?: 'resume' | 'restart'; reason?: string } = {}) =>
      api.retryBootstrap(wsId, dataSourceId, mode, { reason }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: VERSIONING_KEYS.bootstrap(wsId, dataSourceId) })
    },
  })
}

/** Collapse the duplicates a paused copy found (pass the list's `fingerprint`), so it carries on.
 *  Refetched on a refusal too: a refusal means the list changed or the job moved on, and the user
 *  must see what it is now, not decide again on what it was. */
export function useDecideBootstrapDuplicates(wsId: string, dataSourceId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ fingerprint, reason }: { fingerprint: string; reason?: string }) =>
      api.decideBootstrapDuplicates(wsId, dataSourceId, { fingerprint }, { reason }),
    onSettled: () => {
      qc.invalidateQueries({ queryKey: VERSIONING_KEYS.bootstrap(wsId, dataSourceId) })
    },
  })
}

/** A page at a time of what a paused copy held for review — `copies` (connections the source holds
 *  more than once) or `values` — narrowed by `q`. */
export function useBootstrapReview<K extends 'copies' | 'values'>(
  wsId: string, dataSourceId: string, kind: K, q = '', opts: { enabled?: boolean } = {},
) {
  return useInfiniteQuery({
    queryKey: [...VERSIONING_KEYS.bootstrap(wsId, dataSourceId), 'review', kind, q.trim()],
    queryFn: ({ pageParam }) => api.getBootstrapReview(wsId, dataSourceId, {
      kind, after: pageParam, limit: 50, q }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next,
    enabled: opts.enabled ?? true,
  })
}

/** Save how one held connection is copied (null: back to the review's rule). */
export function useSaveBootstrapReviewChoice(wsId: string, dataSourceId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ entityId, choice }: { entityId: string; choice: api.BootstrapReviewChoice | null }) =>
      api.saveBootstrapReviewChoice(wsId, dataSourceId, entityId, choice),
    onSettled: () => {
      qc.invalidateQueries({ queryKey: [...VERSIONING_KEYS.bootstrap(wsId, dataSourceId), 'review'] })
    },
  })
}

/** Decide a paused copy's review (pass the review's `fingerprint`), so it carries on. Refetched on a
 *  refusal too, as a duplicates decision is: the user must see what the copy holds now. */
export function useDecideBootstrapReview(wsId: string, dataSourceId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ reason, ...body }: Parameters<typeof api.decideBootstrapReview>[2] & { reason?: string }) =>
      api.decideBootstrapReview(wsId, dataSourceId, body, { reason }),
    onSettled: () => {
      qc.invalidateQueries({ queryKey: VERSIONING_KEYS.bootstrap(wsId, dataSourceId) })
    },
  })
}

export function useAbandonBootstrap(wsId: string, dataSourceId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (vars?: { reason?: string }) => api.abandonBootstrap(wsId, dataSourceId, { reason: vars?.reason }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: VERSIONING_KEYS.bootstrap(wsId, dataSourceId) })
      qc.invalidateQueries({ queryKey: VERSIONING_KEYS.all })
    },
  })
}

/** Pause or resume editing of a graph. Refetched on a refusal too, so a stale revision is replaced. */
export function useSetGraphFrozen(wsId?: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ graphId, frozen, expectedRev }: { graphId: string; frozen: boolean; expectedRev: number }) =>
      api.setGraphFrozen(wsId!, graphId, frozen, expectedRev),
    onSettled: () => qc.invalidateQueries({ queryKey: VERSIONING_KEYS.all }),
  })
}

export function useOpenDraft(wsId: string, graphId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (v: { name?: string; originatingViewId?: string; shared?: boolean; visibility?: DraftLevel } = {}) =>
      api.openDraft(wsId, graphId, v),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: VERSIONING_KEYS.branches(wsId, graphId) })
      qc.invalidateQueries({ queryKey: VERSIONING_KEYS.resolve(wsId) })
    },
  })
}

export function useAbandonDraft(wsId: string, graphId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (branchId: string) => api.abandonDraft(wsId, graphId, branchId),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: VERSIONING_KEYS.branches(wsId, graphId) })
      qc.invalidateQueries({ queryKey: VERSIONING_KEYS.resolve(wsId) })
    },
  })
}

/** Edit a draft's name / description. Refreshes the branch list + resolve. */
export function useUpdateBranch(wsId: string, graphId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (v: { branchId: string; name?: string; description?: string }) =>
      api.updateBranch(wsId, graphId, v.branchId, { name: v.name, description: v.description }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: VERSIONING_KEYS.branches(wsId, graphId) })
      qc.invalidateQueries({ queryKey: VERSIONING_KEYS.resolve(wsId) })
    },
  })
}

/** Make a draft public or private. Refreshes who it lists, its members and its level everywhere. */
export function useSetDraftLevel(wsId: string, graphId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (v: { branchId: string; visibility: DraftLevel }) =>
      api.setDraftLevel(wsId, graphId, v.branchId, v.visibility),
    onSuccess: (_d, v) => invalidateBranchMembers(qc, wsId, graphId, v.branchId),
  })
}

/** Hand a draft to someone else. Refreshes its owner and members everywhere. */
export function useTransferDraft(wsId: string, graphId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (v: { branchId: string; to: string; keepPrevious: boolean }) =>
      api.transferDraft(wsId, graphId, v.branchId, { to: v.to, keepPrevious: v.keepPrevious }),
    onSuccess: (_d, v) => invalidateBranchMembers(qc, wsId, graphId, v.branchId),
  })
}

/** Add a draft member or change their role. Refreshes the members, and the branch list + resolve too,
 *  since the first member makes a private draft shared. */
export function useAddBranchMember(wsId: string, graphId: string, branchId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (v: { subjectType: 'user' | 'group'; subjectId: string; role: DraftRole }) =>
      api.addBranchMember(wsId, graphId, branchId, v),
    onSuccess: () => invalidateBranchMembers(qc, wsId, graphId, branchId),
  })
}

export function useRemoveBranchMember(wsId: string, graphId: string, branchId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (v: { subjectType: 'user' | 'group'; subjectId: string }) =>
      api.removeBranchMember(wsId, graphId, branchId, v.subjectType, v.subjectId),
    onSuccess: () => invalidateBranchMembers(qc, wsId, graphId, branchId),
  })
}

function invalidateBranchMembers(qc: ReturnType<typeof useQueryClient>, wsId: string, graphId: string, branchId: string) {
  qc.invalidateQueries({ queryKey: VERSIONING_KEYS.branchMembers(wsId, graphId, branchId) })
  qc.invalidateQueries({ queryKey: VERSIONING_KEYS.branches(wsId, graphId) })
  qc.invalidateQueries({ queryKey: VERSIONING_KEYS.resolve(wsId) })
}

/** Pull the latest main into a draft ("update branch"). Returns the RebaseResponse so the caller can
 *  open the conflict resolver when `clean === false`; on a clean pull it refreshes the draft views. */
export function usePullLatestDraft(wsId: string, graphId: string) {
  const qc = useQueryClient()
  const bumpMainEpoch = useBranchStore((s) => s.bumpMainEpoch)
  return useMutation({
    mutationFn: (v: { branchId: string; resolutions?: ResolutionMap }) =>
      api.rebaseDraft(wsId, graphId, v.branchId, { resolutions: v.resolutions }),
    onSuccess: (res, v) => {
      if (!res.clean) return
      qc.invalidateQueries({ queryKey: VERSIONING_KEYS.branches(wsId, graphId) })
      qc.invalidateQueries({ queryKey: VERSIONING_KEYS.branchState(wsId, graphId, v.branchId) })
      qc.invalidateQueries({ queryKey: VERSIONING_KEYS.diffVsMain(wsId, graphId, v.branchId) })
      qc.invalidateQueries({ queryKey: VERSIONING_KEYS.resolve(wsId) })
      // The draft's base advanced — any MR/PR for it is no longer "behind"; refresh PR detail + lists
      // so the merge gate clears.
      qc.invalidateQueries({ queryKey: VERSIONING_KEYS.mergeRequests(wsId, graphId) })
      qc.invalidateQueries({ queryKey: [...VERSIONING_KEYS.all, 'mr'] })
      qc.invalidateQueries({ queryKey: [...VERSIONING_KEYS.all, 'viewPrs'] })
      qc.invalidateQueries({ queryKey: [...VERSIONING_KEYS.all, 'dataSourcePrs'] })
      // Main's changes are now in the draft — refetch the canvas as publish does, so they show
      // without a manual refresh.
      if (!res.alreadyUpToDate) {
        bumpMainEpoch()
        invalidateAggregatedEdges()
      }
    },
  })
}

/** Stage + commit a batch of ops as one draft commit (the "Save" path). */
export function useSaveDraft(wsId: string, graphId: string, branchId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (v: { ops: StageOp[]; message?: string }) =>
      api.saveDraft(wsId, graphId, branchId, v.ops, v.message),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: VERSIONING_KEYS.branchState(wsId, graphId, branchId) })
      qc.invalidateQueries({ queryKey: VERSIONING_KEYS.diffVsMain(wsId, graphId, branchId) })
      qc.invalidateQueries({ queryKey: VERSIONING_KEYS.commitLog(wsId, graphId, branchId) })
    },
  })
}

/** Every cache that describes a PR's *status*. The view/data-source lists and the indicator counts
 *  are keyed by view/ds — often unknown at the call site — so they go by prefix. Shared by the PR
 *  review actions and by publish (which now resolves the branch's open PR server-side, so the PR
 *  lists are stale the moment it succeeds). */
function invalidatePrScopes(qc: ReturnType<typeof useQueryClient>, wsId: string, graphId?: string | null) {
  if (graphId) qc.invalidateQueries({ queryKey: VERSIONING_KEYS.mergeRequests(wsId, graphId) })
  qc.invalidateQueries({ queryKey: [...VERSIONING_KEYS.all, 'mr'] })
  qc.invalidateQueries({ queryKey: [...VERSIONING_KEYS.all, 'viewPrs'] })
  qc.invalidateQueries({ queryKey: [...VERSIONING_KEYS.all, 'dataSourcePrs'] })
  qc.invalidateQueries({ queryKey: [...VERSIONING_KEYS.all, 'viewPrCounts'] })
  qc.invalidateQueries({ queryKey: [...VERSIONING_KEYS.all, 'reviewInbox'] })
}

export function usePublishBranch(wsId: string, graphId: string) {
  const qc = useQueryClient()
  const bumpMainEpoch = useBranchStore((s) => s.bumpMainEpoch)
  return useMutation({
    mutationFn: (v: { branchId: string; message: string; resolutions?: ResolutionMap }) =>
      api.publishBranch(wsId, graphId, v.branchId, { message: v.message, resolutions: v.resolutions }),
    onSuccess: (res) => {
      // Version control is a headline feature with no usage signal until now:
      // Analytics could see branches exist, never that anyone shipped one. A publish that changed
      // nothing (`unchanged`: main held its changes already) shipped nothing.
      if (res.outcome === 'published') recordEvent('version.published')
      qc.invalidateQueries({ queryKey: VERSIONING_KEYS.branches(wsId, graphId) })
      // Refresh ALL commit-log scopes by prefix — the new squash commit must show in History's
      // "This view" / "Whole graph" (viewCommits) and per-branch (commits) lists without a reload.
      qc.invalidateQueries({ queryKey: [...VERSIONING_KEYS.all, 'commits'] })
      qc.invalidateQueries({ queryKey: [...VERSIONING_KEYS.all, 'viewCommits'] })
      qc.invalidateQueries({ queryKey: VERSIONING_KEYS.resolve(wsId) })
      // Publishing a branch RESOLVES any open review on it (the squash lands exactly what that
      // review proposed). Without this the PR lists kept rendering it as open and actionable.
      invalidatePrScopes(qc, wsId, graphId)
      // main@head moved — re-read projection freshness so the "refreshing…" badge can show while
      // the FalkorDB cache catches up, and force live graph reads to refetch.
      expectCatchUp(wsId, graphId)
      qc.invalidateQueries({ queryKey: SYNC_STATUS_KEY })   // the header's sync chip
      qc.invalidateQueries({ queryKey: VERSIONING_KEYS.projectionWatermark(wsId, graphId) })
      bumpMainEpoch()
      // Rollups changed with main. Refetch now, and once more after the post-commit
      // projection nudge has had time to land (an immediate fetch can hit the stale
      // window and cache an empty result for the TTL).
      invalidateAggregatedEdges()
      setTimeout(invalidateAggregatedEdges, 4000)
    },
  })
}

/** Main advanced by a rollback commit — the same cache fan-out as a publish. */
function invalidateAfterMainAdvance(
  qc: ReturnType<typeof useQueryClient>,
  wsId: string,
  graphId: string,
  bumpMainEpoch: () => void,
) {
  qc.invalidateQueries({ queryKey: VERSIONING_KEYS.branches(wsId, graphId) })
  qc.invalidateQueries({ queryKey: [...VERSIONING_KEYS.all, 'commits'] })
  qc.invalidateQueries({ queryKey: [...VERSIONING_KEYS.all, 'viewCommits'] })
  qc.invalidateQueries({ queryKey: [...VERSIONING_KEYS.all, 'restorePreview'] })
  qc.invalidateQueries({ queryKey: VERSIONING_KEYS.resolve(wsId) })
  expectCatchUp(wsId, graphId)
  qc.invalidateQueries({ queryKey: SYNC_STATUS_KEY })   // the header's sync chip
  qc.invalidateQueries({ queryKey: VERSIONING_KEYS.projectionWatermark(wsId, graphId) })
  bumpMainEpoch()
  invalidateAggregatedEdges()
  setTimeout(invalidateAggregatedEdges, 4000)
}

/** Undo ONE published commit (new `revert` revision; keeps later work).
 *  Surfaces `MergeConflictError` when later commits touched the same entities. */
export function useRevertCommit(wsId: string, graphId: string) {
  const qc = useQueryClient()
  const bumpMainEpoch = useBranchStore((s) => s.bumpMainEpoch)
  return useMutation({
    mutationFn: (v: { commitId: string; message?: string }) =>
      api.revertCommit(wsId, graphId, v.commitId, v.message),
    onSuccess: () => invalidateAfterMainAdvance(qc, wsId, graphId, bumpMainEpoch),
  })
}

/** Reset main to its state at a commit (new `restore` revision; rolls back everything after). */
export function useRestoreCommit(wsId: string, graphId: string) {
  const qc = useQueryClient()
  const bumpMainEpoch = useBranchStore((s) => s.bumpMainEpoch)
  return useMutation({
    mutationFn: (v: { commitId: string; message?: string }) =>
      api.restoreCommit(wsId, graphId, v.commitId, v.message),
    onSuccess: () => invalidateAfterMainAdvance(qc, wsId, graphId, bumpMainEpoch),
  })
}

/** Exact impact of restoring to a commit — fetched while the confirm dialog is open. */
export function useRestorePreview(
  wsId?: string, graphId?: string | null, commitId?: string | null, enabled = true,
) {
  return useQuery({
    queryKey: VERSIONING_KEYS.restorePreview(wsId, graphId, commitId),
    queryFn: () => api.getRestorePreview(wsId!, graphId!, commitId!),
    enabled: enabled && !!wsId && !!graphId && !!commitId,
    staleTime: 15_000,
  })
}

/** Rebuild the fast read layer from the source of truth. Re-reads projection freshness on success so
 *  the (auto-polling) watermark drives the inline "Rebuilding… → Up to date" progress. */
export function useRebuildProjection(wsId: string, graphId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: () => api.rebuildProjection(wsId, graphId),
    onSuccess: (res) => {
      // Seed the watermark cache with the response's watermark BEFORE invalidating: on an instant
      // rebuild the refetch can come back already-fresh, so without this the progress effect never
      // observes the 'rebuilding' state and hangs at "Rebuilding…". Seeding guarantees one
      // 'rebuilding' observation; the (auto-polling) refetch then drives it to "Up to date".
      qc.setQueryData(VERSIONING_KEYS.projectionWatermark(wsId, graphId), res.watermark)
      qc.invalidateQueries({ queryKey: VERSIONING_KEYS.projectionWatermark(wsId, graphId) })
    },
  })
}

/** Bring what the data source's graph holds and history doesn't into history: a new commit on main,
 *  so everything main-advancing refreshes, the flag on the watermark with it. */
export function useBringIntoHistory(wsId: string, graphId: string) {
  const qc = useQueryClient()
  const bumpMainEpoch = useBranchStore((s) => s.bumpMainEpoch)
  return useMutation({
    mutationFn: (dataSourceId: string) => api.bringIntoHistory(wsId, dataSourceId),
    onSuccess: () => invalidateAfterMainAdvance(qc, wsId, graphId, bumpMainEpoch),
  })
}

/** Check the fast read layer against the source of truth (user-triggered). Returns the DriftReport;
 *  a 409 (a check already running) surfaces as a plain error for the caller to notify. */
export function useReconcileProjection(wsId: string, graphId: string) {
  return useMutation({
    mutationFn: (v: { deep?: boolean } = {}) => api.reconcileProjection(wsId, graphId, v),
  })
}

export function useOpenMergeRequest(wsId: string, graphId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (v: { branchId: string; title?: string; description?: string; reviewers?: string[]; reviewerGroups?: string[] }) =>
      api.openMergeRequest(wsId, graphId, v.branchId, {
        title: v.title, description: v.description, reviewers: v.reviewers, reviewerGroups: v.reviewerGroups,
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: VERSIONING_KEYS.mergeRequests(wsId, graphId) })
      qc.invalidateQueries({ queryKey: [...VERSIONING_KEYS.all, 'viewPrs'] })
      qc.invalidateQueries({ queryKey: [...VERSIONING_KEYS.all, 'dataSourcePrs'] })
      qc.invalidateQueries({ queryKey: [...VERSIONING_KEYS.all, 'viewPrCounts'] })
    },
  })
}

/** Fork a graph. The new fork shows in the graph's Forks list, and among the data sources a fork's
 *  screens read. */
export function useCreateFork(wsId: string, graphId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (v: { name?: string }) => api.createFork(wsId, graphId, v),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: VERSIONING_KEYS.forks(wsId, graphId) })
      qc.invalidateQueries({ queryKey: VERSIONING_KEYS.forkSources(wsId) })
    },
  })
}

/** Take the parent's changes into a fork. Throws {@link api.ForkUpdateConflictsError} for what both
 *  changed (the caller resolves, then updates again with `resolutions`). Its distance on its
 *  parent's Forks list is read again; an update that took changes in moved the fork's `main`, so
 *  its history, its drafts (behind now), its review's approvals and its canvas are read again too,
 *  as after a pull. */
export function useUpdateFromParent(wsId: string, forkGraphId: string) {
  const qc = useQueryClient()
  const bumpMainEpoch = useBranchStore((s) => s.bumpMainEpoch)
  return useMutation({
    mutationFn: (v: { resolutions?: ResolutionMap } = {}) => api.updateFromParent(wsId, forkGraphId, v),
    onSuccess: (res) => {
      qc.invalidateQueries({ queryKey: [...VERSIONING_KEYS.all, 'forks'] })
      if (res.upToDate) return
      qc.invalidateQueries({ queryKey: VERSIONING_KEYS.branches(wsId, forkGraphId) })
      qc.invalidateQueries({ queryKey: [...VERSIONING_KEYS.all, 'commits'] })
      qc.invalidateQueries({ queryKey: [...VERSIONING_KEYS.all, 'viewCommits'] })
      qc.invalidateQueries({ queryKey: VERSIONING_KEYS.resolve(wsId) })
      invalidatePrScopes(qc, wsId)
      bumpMainEpoch()
      invalidateAggregatedEdges()
    },
  })
}

/** Propose a fork's changes to its parent as a review: every list of reviews is read again. */
export function useOpenForkPullRequest(wsId: string, forkGraphId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (v: { title?: string; description?: string; reviewers?: string[] }) =>
      api.openForkPullRequest(wsId, forkGraphId, v),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: [...VERSIONING_KEYS.all, 'mrs'] })
      invalidatePrScopes(qc, wsId)
    },
  })
}

// PR review actions — keyed by prId; pass graphId so the right list refreshes (the inbox
// aggregates PRs from many graphs). All refresh the PR detail + its graph's MR list.
function useInvalidatePr(wsId: string) {
  const qc = useQueryClient()
  return (prId: string, graphId: string) => {
    qc.invalidateQueries({ queryKey: VERSIONING_KEYS.mergeRequest(wsId, prId) })
    invalidatePrScopes(qc, wsId, graphId)
  }
}

export function useApproveMergeRequest(wsId: string) {
  const invalidate = useInvalidatePr(wsId)
  return useMutation({
    mutationFn: (v: { prId: string; graphId: string; expectedHeadCommitId?: string | null }) =>
      api.approveMergeRequest(wsId, v.prId, v.expectedHeadCommitId),
    onSuccess: (_r, v) => invalidate(v.prId, v.graphId),
  })
}

export function useCloseMergeRequest(wsId: string) {
  const invalidate = useInvalidatePr(wsId)
  return useMutation({
    mutationFn: (v: { prId: string; graphId: string }) => api.closeMergeRequest(wsId, v.prId),
    onSuccess: (_r, v) => invalidate(v.prId, v.graphId),
  })
}

export function useWithdrawChangesRequest(wsId: string) {
  const invalidate = useInvalidatePr(wsId)
  return useMutation({
    mutationFn: (v: { prId: string; graphId: string }) => api.withdrawChangesRequest(wsId, v.prId),
    onSuccess: (_r, v) => invalidate(v.prId, v.graphId),
  })
}

// A review given, who reviews it, and what happened on it.

/** Give your review — a verdict and a summary, of the head the reviewer saw. */
export function useSubmitReview(wsId: string) {
  const invalidate = useInvalidatePr(wsId)
  return useMutation({
    mutationFn: (v: { prId: string; graphId: string; verdict: api.ReviewVerdict; body?: string | null; expectedHeadCommitId?: string | null }) =>
      api.submitReview(wsId, v.prId, { verdict: v.verdict, body: v.body, expectedHeadCommitId: v.expectedHeadCommitId }),
    onSuccess: (_r, v) => invalidate(v.prId, v.graphId),
  })
}

/** Who reviews it: each list given replaces its kind. */
export function useSetReviewers(wsId: string) {
  const invalidate = useInvalidatePr(wsId)
  return useMutation({
    mutationFn: (v: { prId: string; graphId: string; users?: string[]; groups?: string[] }) =>
      api.setReviewers(wsId, v.prId, { users: v.users, groups: v.groups }),
    onSuccess: (_r, v) => invalidate(v.prId, v.graphId),
  })
}

/** Ask people and groups already asked to review it again. */
export function useReRequestReviewers(wsId: string) {
  const invalidate = useInvalidatePr(wsId)
  return useMutation({
    mutationFn: (v: { prId: string; graphId: string; users?: string[]; groups?: string[] }) =>
      api.reRequestReviewers(wsId, v.prId, { users: v.users ?? [], groups: v.groups ?? [] }),
    onSuccess: (_r, v) => invalidate(v.prId, v.graphId),
  })
}

/** What happened on a review, oldest first. */
export function useReviewEvents(wsId?: string, prId?: string | null) {
  return useQuery({
    queryKey: VERSIONING_KEYS.reviewEvents(wsId, prId),
    queryFn: () => api.listReviewEvents(wsId!, prId!),
    enabled: !!wsId && !!prId,
    staleTime: 10_000,
  })
}

/** Discard saved changes from a draft (one restore commit); its change lists and canvas read again.
 *  `dryRun` asks what it would take, changing nothing. */
export function useRestoreDraftChanges(wsId: string, graphId: string, branchId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (body: Parameters<typeof api.restoreDraftChanges>[3]) => api.restoreDraftChanges(wsId, graphId, branchId, body),
    onSuccess: (out) => {
      if (out.dryRun || !out.commitId) return
      // The draft against main — its change lists, its canvas tints — and the draft itself.
      void qc.invalidateQueries({ queryKey: VERSIONING_KEYS.diffVsMain(wsId, graphId, branchId) })
      void qc.invalidateQueries({ queryKey: VERSIONING_KEYS.branches(wsId, graphId) })
      void qc.invalidateQueries({ queryKey: [...VERSIONING_KEYS.all, 'commits'] })
      void qc.invalidateQueries({ queryKey: ['reviewDecisions', wsId] })
    },
  })
}

/** Discard what a draft's review rejected from the draft — its author taking the review's answer. */
export function useDiscardRejected(wsId: string) {
  const qc = useQueryClient()
  const invalidate = useInvalidatePr(wsId)
  return useMutation({
    mutationFn: (v: { prId: string; graphId: string; branchId: string }) => api.discardRejectedChanges(wsId, v.prId),
    onSuccess: (_r, v) => {
      invalidate(v.prId, v.graphId)
      void qc.invalidateQueries({ queryKey: VERSIONING_KEYS.diffVsMain(wsId, v.graphId, v.branchId) })
      void qc.invalidateQueries({ queryKey: ['reviewDecisions', wsId, v.prId] })
    },
  })
}

/** Edit a PR's title/description in place. */
export function useUpdateMergeRequest(wsId: string) {
  const invalidate = useInvalidatePr(wsId)
  return useMutation({
    mutationFn: (v: { prId: string; graphId: string; title?: string; description?: string }) =>
      api.updateMergeRequest(wsId, v.prId, { title: v.title, description: v.description }),
    onSuccess: (_r, v) => invalidate(v.prId, v.graphId),
  })
}

/** Merge a PR. Throws {@link api.MergeConflictError} on conflicts (caller resolves +
 *  re-merges with `resolutions`) and a plain error on `approval_required`. */
export function useMergeMergeRequest(wsId: string) {
  const qc = useQueryClient()
  const invalidate = useInvalidatePr(wsId)
  const bumpMainEpoch = useBranchStore((s) => s.bumpMainEpoch)
  return useMutation({
    mutationFn: (v: {
      prId: string; graphId: string; message: string; resolutions?: ResolutionMap; mode?: 'all' | 'accepted'; discardRejected?: boolean
    }) => api.mergeMergeRequest(wsId, v.prId, {
      message: v.message, resolutions: v.resolutions, mode: v.mode, ...(v.discardRejected ? { discardRejected: true } : {}),
    }),
    onSuccess: (_r, v) => {
      invalidate(v.prId, v.graphId)
      qc.invalidateQueries({ queryKey: VERSIONING_KEYS.prDiff(wsId, v.prId) })
      // Refresh ALL commit-log scopes by prefix — the merged squash commit must show in History's
      // "This view" / "Whole graph" (viewCommits) and per-branch (commits) lists without a reload.
      qc.invalidateQueries({ queryKey: [...VERSIONING_KEYS.all, 'commits'] })
      qc.invalidateQueries({ queryKey: [...VERSIONING_KEYS.all, 'viewCommits'] })
      qc.invalidateQueries({ queryKey: VERSIONING_KEYS.branches(wsId, v.graphId) })
      // `resolve` carries mainHeadCommitSeq — the number EVERY other draft's "behind" check is
      // measured against. It has a 5-minute staleTime, so omitting it here meant that after a merge
      // no other draft showed as behind for up to five minutes: they looked mergeable and then 409'd.
      qc.invalidateQueries({ queryKey: VERSIONING_KEYS.resolve(wsId) })
      // main@head moved — re-read projection freshness so the "refreshing…" badge can show if lagging.
      expectCatchUp(wsId, v.graphId)
      qc.invalidateQueries({ queryKey: SYNC_STATUS_KEY })   // the header's sync chip
      qc.invalidateQueries({ queryKey: VERSIONING_KEYS.projectionWatermark(wsId, v.graphId) })
      bumpMainEpoch()   // main@head moved
      // Rollups changed with main (see usePublishBranch): refetch now + after the projection nudge.
      invalidateAggregatedEdges()
      setTimeout(invalidateAggregatedEdges, 4000)
    },
  })
}
