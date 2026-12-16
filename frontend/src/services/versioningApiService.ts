/**
 * Versioning API Service — the graph store's branch/commit/diff/merge surface.
 *
 * Mirrors `viewApiService` (camelCase wire, cookie+CSRF session), but talks to the
 * workspace-scoped versioning router at `/api/v1/{wsId}/versioning/...`. Reads of a
 * draft's *graph* (nodes/edges/trace) still go through the normal `/graph` endpoints
 * with `?branchId=` (see `RemoteGraphProvider`); this service owns the lifecycle —
 * resolve a data source to its graph, open/list drafts, stage + commit edits, diff a
 * draft against main, and the publish / merge-request path.
 *
 * Conflict-aware by design: `stageChanges`/`commitDraft`/`publish`/`merge` can return
 * `409 merge_conflict` (main moved) or `422 ontology_violation`; both surface as typed
 * errors so the UI can route to a resolution flow instead of a generic notification.
 */
import type { ViewDefinitionDiff } from '@/services/viewVersionsApiService'
import type { GraphEdge, GraphNode } from '@/providers/GraphDataProvider'
import type { Predicate, SearchCatalogProperty } from '@/types/search'
import { fetchWithTimeout } from './fetchWithTimeout'
import { remember, sendNdjsonInParts } from './importExportApiService'
import { pollJob } from './importExportApiService'
import { useHealthStore } from '@/store/health'
import { readJsonLossless } from '@/lib/losslessJson'
import { withReason, type ActivityOpts } from './activityReason'

// ============================================
// Wire types (match the backend `_ApiModel` aliases — camelCase)
// ============================================

export interface DraftRef {
  branchId: string
  headCommitId?: string | null
  baseCommitSeq?: number | null
  /** The view the draft was opened from (branch-level attribution; null for
   *  drafts that predate view tracking until their owner next edits from a view). */
  originatingViewId?: string | null
}

export interface ResolveResponse {
  graphId: string
  mainBranchId: string
  mainHeadCommitSeq: number
  myDraft?: DraftRef | null
  /** Graph provenance — "blank" for self-serve blank models, else the seed kind. */
  kind?: string
  /** The in-flight (or failed) "enable version control" job — present only while the
   *  graph is still at genesis, so a reload lands back on live progress. */
  bootstrap?: BootstrapJob | null
  /** 'frozen' while editing is paused: every save, publish and import is refused. */
  lifecycleState?: 'live' | 'frozen'
  /** Names the state a pause or resume expects to change (`setGraphFrozen`). */
  lifecycleRev?: number
}

export interface GraphLifecycle {
  graphId: string
  state: 'live' | 'frozen'
  rev: number
}

/** Result of provisioning a blank lineage model (data source + genesis graph). */
export interface BlankGraphResult {
  dataSourceId: string
  graphId: string
  mainBranchId: string
  graphName: string
  label: string
}

export type BranchKind = 'main' | 'draft' | 'fork'

/** Public: everyone who reads the data source reads it, and everyone who changes it writes it.
 *  Private: its owner, its members and the people on its review only. */
export type DraftLevel = 'public' | 'private'

/** What the caller may do with a branch, as the server decided it: render this, never work it out. */
export interface BranchAccess {
  canRead: boolean
  canWrite: boolean
  canManage: boolean
  /** May publish it straight to the live version: the publish permission on the workspace, or — in
   *  the Playground — having made its graph. Absent from servers that predate it: the permission decides. */
  canPublish?: boolean
}

export interface Branch {
  branchId: string
  kind: BranchKind
  name?: string | null
  description?: string | null
  owner?: string | null
  isShared?: boolean
  status: string
  baseCommitSeq?: number | null
  headCommitId?: string | null
  originatingViewId?: string | null
  createdBy?: string | null
  createdAt: string
  updatedAt: string
  /** owner/createdBy id → resolved display name; unresolvable ids are absent. */
  userNames?: Record<string, string>
  /** The caller's role on the draft (the branch list sets it); null when they hold none. */
  myRole?: 'owner' | DraftRole | null
  /** Who reads and writes it; `main` is public. */
  visibility?: DraftLevel
  /** What the caller may do with it (the list and the branch read set it). */
  access?: BranchAccess | null
  /** The branch read only: who committed to it, most commits first. */
  contributors?: string[] | null
  /** A closed draft whose changes draft retention removed: since when. Its record still reads;
   *  a read of its changes is a 410 (`draft_pruned`). */
  prunedAt?: string | null
}

export interface Graph {
  graphId: string
  workspaceId: string
  tenantId?: string | null
  kind: string
  baseOntologyId?: string | null
  forkParentGraphId?: string | null
  forkBaseCommitSeq?: number | null
  mainHeadCommitSeq: number
  createdBy?: string | null
  createdAt: string
  /** createdBy id → resolved display name; unresolvable ids are absent. */
  userNames?: Record<string, string>
}

/** One of a graph's forks, live or in the trash (`deletedAt` set). `purging`: its purge is queued,
 *  so it can no longer be restored; `purgeAfter`: the end of its undo window.
 *
 *  A live one says how far it is from this graph (null on one in the trash): `ahead`, the entities
 *  it changed since its last merged review (or its fork point); `behind`, those this graph changed
 *  that it has not taken in; `updateRecommended`, what Update from parent would fix (far behind, or
 *  its reads past the ceiling, `readsFrom: 'postgres'`); `countsCapped`, a count stopped at the
 *  ceiling: it is at least that. */
export interface ForkSummary extends Graph {
  /** The fork's own data source (`dsfork_…`), and that data source's label. */
  dataSourceId?: string | null
  label?: string | null
  deletedAt?: string | null
  deletedBy?: string | null
  purging: boolean
  purgeAfter?: string | null
  ahead?: number | null
  behind?: number | null
  updateRecommended?: boolean | null
  readsFrom?: 'overlay' | 'postgres' | null
  countsCapped?: boolean | null
  /** A live one: whether the reader may advance its main (Update from parent) — the publish
   *  permission, or in the Playground having made it. Absent from servers that predate it. */
  canPublish?: boolean | null
}

/** A fork just made: its graph, its own data source and its `main`. */
export interface ForkCreated {
  graphId: string
  dataSourceId: string
  mainBranchId: string
  forkBaseCommitSeq: number
}

/** What an Update from parent did: its `sync_parent` commit (null when there was nothing to take),
 *  the parent's head the fork reads from now on, and the rows it wrote. */
export interface UpdateFromParentResult {
  commitId: string | null
  parentSeq: number
  wrote: number
  upToDate: boolean
}

/** One normalized op for the staging buffer — `entityKind`/`entityId` mirror the wire. */
export interface StageOp {
  op: 'create' | 'update' | 'delete'
  entityKind: 'node' | 'edge'
  entityId?: string
  payload?: Record<string, unknown> | null
  ref?: string
  changeReason?: string
}

export interface StageResponse {
  /** ref-or-entityId → assigned entityId (creates get a minted id). */
  assigned: Record<string, string>
  count: number
}

export interface CheckpointResponse {
  commitId?: string | null
  stagedChanges: boolean
}

export interface CommitResponse {
  commitId: string
}

export interface Watermark {
  committed: number
  projected: number
  fresh: boolean
  /** The version reads of published show: `committed` while fresh; while the graph is updated
   *  (catching up or rebuilding), the version it last finished, served complete until the new one
   *  is in; null when published is read from Postgres (nothing written yet, or out of FalkorDB). */
  served?: number | null
  status?: string   // idle | projecting | rebuilding | evicted | reseeding (an operator reset; a reseed is queued) — only projecting/rebuilding = actively catching up
  /** Seq the projection is catching up TO (0 when no projection state exists). */
  target?: number
  /** Why the last projection pass stopped — `idle && !fresh && lastError` = it FAILED
   *  (not merely pending); the Data health UI surfaces this as a terminal state. */
  lastError?: string | null
  lastProjectedAt?: string | null
  /** Live full-rebuild progress (items applied / total); null unless a full seed is running. */
  progressDone?: number | null
  progressTotal?: number | null
  /** Where the projection lives: its FalkorDB key and the provider hosting it (null = the
   *  default instance). `owned` = the platform minted the key; false = the customer's own graph. */
  projectionKey?: string | null
  providerId?: string | null
  providerName?: string | null
  owned?: boolean
  /** Fencing epoch and the poll's backoff: failed passes in a row and when it may retry. */
  epoch?: number
  failedAttempts?: number
  nextRetryAt?: string | null
  /** Why the last liveness check lowered the watermark (the key lost what it held), else null. */
  livenessError?: string | null
  /** Which store serves reads, by the server's own routing rule: published from FalkorDB while its
   *  key holds a version of it (`served`), else Postgres; a draft is always an overlay on whatever
   *  serves it. */
  readRoute?: { main: 'falkordb' | 'postgres'; drafts: 'overlay' }
  /** A fork's: the root graph whose store its reads go through, and whose watermark this is. */
  readsThrough?: string | null
  /** A fork's: `overlay` (its changes laid over that store) or `postgres`, when it is too far from
   *  its parent to lay over and its own reads in Postgres serve it (`readRoute.main` says so too). */
  readsFrom?: 'overlay' | 'postgres' | null
  /** What the customer's own graph holds that history doesn't (another writer kept writing to it),
   *  kept, not deleted; null when there is none. Brought in with {@link bringIntoHistory}. */
  externalDrift?: ExternalDrift | null
  /** Entities a projection pass could not write, even one at a time after its retries: held so
   *  the rest published, and retried every few minutes. Null when there are none. */
  quarantine?: ProjectionQuarantine | null
  /** Residency (doc 17): the class a system administrator set (null on a fork, which has none),
   *  and whether the key is in FalkorDB — a fork's root's, for a fork — `rehydrating`: being
   *  loaded, `waiting_capacity`: its master has no room for it yet. */
  residency?: 'always' | 'standard' | 'coldline' | null
  /** Null for a graph with no key; `rehydrating` too while a key is written from nothing. */
  residencyState?: 'resident' | 'evicted' | 'rehydrating' | 'waiting_capacity' | null
  evictedReason?: string | null
  lastReadAt?: string | null
  sizeBytes?: number | null
  rehydratingSince?: string | null
  /** What readers of main get while a newer version lands, the mode in force (latest | in_place |
   *  beside); the mode chosen, where it was chosen, and why the one in force differs (switch when
   *  ready updates in place while New-version builds are off, or on a connected graph). A fork's
   *  are its root's. */
  readMode?: 'latest' | 'in_place' | 'beside'
  readModeDeclared?: 'latest' | 'in_place' | 'beside'
  readModeSource?: 'graph' | 'workspace' | 'platform' | 'env' | 'default'
  readModeWhy?: { code: string; text: string; fix?: Record<string, unknown> | null }[]
  /** The version rows of a window written a page at a time, still in flight; null when none is. */
  windowRows?: number | null
  /** A new version built beside the serving key (read mode `beside`), while one is; null when
   *  none is. The serving key keeps serving `served` whole meanwhile. */
  candidate?: BuildState | null
  /** How far the update in flight is and the time it has left; null while none is. */
  progress?: GraphUpdateProgress | null
}

/**
 * How far a graph's update in flight is, as the server last heard from the projector: its phase
 * (`updating` a version into the copy readers read, `building` one beside it, `switching` readers
 * to it once caught up, `loading` a copy back into memory, `seeding` a first copy); the rows done
 * of its total, where the phase counts them (null where it doesn't, e.g. a copy); their rate,
 * smoothed, and the time left derived from them (null while the rate is too young to trust, or
 * rows have stopped landing); and the version it writes (`targetVersion`, as readers know it).
 */
export interface GraphUpdateProgress {
  phase: 'updating' | 'building' | 'switching' | 'loading' | 'seeding'
  done: number | null
  total: number | null
  unit: string
  ratePerSec: number | null
  etaSecs: number | null
  startedAt: string | null
  updatedAt: string | null
  targetSeq: number | null
  targetVersion: number | null
}

/** A new version of a graph built beside the key that serves it. */
export interface BuildState {
  id?: string | null
  /** queued (waiting for room), copying, seeding (written from Postgres instead of copied),
   *  catching_up or switching. */
  step: 'queued' | 'copying' | 'seeding' | 'catching_up' | 'switching'
  /** Why it was asked for: window (a large change), rebuild (a rebuild of the key) or move (a move
   *  to another key or provider, `target`). */
  reason?: 'window' | 'rebuild' | 'move' | null
  /** copy (the serving key copied), reseed (written from Postgres on the node with most room) or
   *  bulk (main's head loaded in bulk from Postgres: a reload of a large change or a rebuild, made
   *  whatever the graph's read mode). */
  mode?: string | null
  /** A move's: the key and provider it goes to. */
  target?: { providerId?: string | null; key?: string | null } | null
  /** Who asked for the rebuild it makes: operator, or drift or failures (the projector on its
   *  own); null when it makes none. A move asked or rebuilt during a rebuild makes one. */
  rebuild?: 'operator' | 'drift' | 'failures' | null
  /** The version the build's key holds whole; null until written. */
  seq?: number | null
  attempts?: number
  error?: string | null
  waiting?: string | null
  since?: string | null
  rows?: number | null
  /** How far a seed from Postgres has written, while it does. */
  progress?: { done?: number; total?: number } | null
}

/** Changes in a graph that version history doesn't hold. `via`: `verify` counted them on the last
 *  publish (`nodes`, `edges`), `notification` — the writer said so; a property edit has no count. */
export interface ExternalDrift {
  at?: string | null
  nodes?: number | null
  edges?: number | null
  via?: 'verify' | 'notification'
}

/** What a graph's projection holds back: how many entities, and the oldest 20 with why. */
export interface ProjectionQuarantine {
  count: number
  entities: {
    statement: string
    entityKind: 'node' | 'edge'
    entityKey: string
    error?: string | null
    attempts: number
    firstAt: string
    lastAt: string
  }[]
}

/** Result of kicking a full rebuild of the fast read layer. `alreadyRunning` ⇒ a
 *  projection/rebuild was already in flight, so this was a no-op. `beside` ⇒ it is built in a new
 *  copy while readers keep the version they have, then switched to (read mode beside);
 *  `watermark.candidate` follows it. */
export interface RebuildResponse {
  started: boolean
  alreadyRunning: boolean
  beside?: boolean
  watermark: Watermark
}

/** One node drifted between the source of truth and the fast read layer — enough to name it. */
export interface DriftNodeSample {
  entityId: string
  urn?: string | null
  displayName?: string | null
}

/** One field whose cached value diverged from the source of truth (deep check only). */
export interface DriftMismatch {
  entityId: string
  field: string
  pg?: unknown
  falkor?: unknown
}

/**
 * Drift report: the fast read layer compared against the source of truth. `inSync` ⇒ they match.
 * `skippedReason` (set) ⇒ the check couldn't run (`no projection target`, `projection in flight`,
 * or why the graph stops it, such as a type it spells two ways) and the counts are meaningless. Sample lists are bounded; `truncated` ⇒ more drift exists than is listed.
 */
export interface DriftReport {
  graphId: string
  falkorGraphName?: string | null
  committedSeq: number
  projectedSeq: number
  status: string
  fresh: boolean
  pgNodes: number
  pgEdges: number
  falkorNodes: number
  falkorEdges: number
  missingNodes: DriftNodeSample[]
  extraNodes: DriftNodeSample[]
  missingEdges: string[]
  extraEdges: string[]
  mismatched: DriftMismatch[]
  truncated: boolean
  inSync: boolean
  checkedAt: string
  durationMs: number
  skippedReason?: string | null
  /** Health of the derived lineage summaries (`:AGGREGATED`) — "missing"/"untrusted" means
   *  "Rebuild fast read layer" hands them to the aggregation job to re-derive. */
  rollups?: { status: 'ok' | 'missing' | 'untrusted'; aggregated: number; stubs: number } | null
}

export interface StateResponse {
  nodes: Record<string, Record<string, unknown>>
  edges: Record<string, Record<string, unknown>>
  watermark?: Watermark | null
}

/** Raw id-keyed diff (`GET /diff`). Prefer `DiffVsMainResponse` for the overlay. */
export interface DiffResponse {
  added: string[]
  removed: string[]
  modified: Record<string, Record<string, unknown>>
}

/** One changed entity with whole-payload before/after — drives the canvas overlay. */
export interface DiffEntry {
  entityId: string
  kind: 'node' | 'edge'
  /** A node's urn — what the canvas names it by, which an entity id need not be (an import's). */
  urn?: string
  /** An edge's ends by urn; its payload names them by entity id. */
  sourceUrn?: string
  targetUrn?: string
  before?: Record<string, unknown> | null
  after?: Record<string, unknown> | null
}

export interface DiffVsMainResponse {
  added: DiffEntry[]
  removed: DiffEntry[]
  modified: DiffEntry[]
  /** The slim diff (`payloads=changes`) of a draft past the tree's cap: how many entities and
   *  relationships it changes, the lists empty — its change list lists them. */
  tooLarge?: { changed: number; limit: number } | null
}

/** One row of the hierarchical diff. `kind`: a `container` (expandable, nests changed
 *  descendants), a `bucket` (type/edgeType grouping of parent-less changes), or a `leaf`
 *  (a single change with whole-payload before/after). `childTotal > 0` ⇒ expandable. */
export interface DiffTreeNode {
  key: string
  kind: 'container' | 'bucket' | 'leaf'
  entityKind?: 'node' | 'edge'   // 'edge' = a relationship change (source → target); else an entity
  label: string
  entityType?: string | null
  status?: 'added' | 'modified' | 'removed' | 'unchanged' | null
  counts: { added: number; modified: number; removed: number }
  childTotal: number
  deleted: boolean
  before?: Record<string, unknown> | null
  after?: Record<string, unknown> | null
  /** A relationship's: each end's name and entity type, and where each sits, top down. */
  sourceName?: string | null
  targetName?: string | null
  sourceType?: string | null
  targetType?: string | null
  sourcePath?: string[] | null
  targetPath?: string[] | null
}

/** Top of the hierarchical diff: capped top-level groups + global counts (== the flat
 *  diff's) + an entityType impact rollup for the summary header. */
export interface DiffSummaryResponse {
  groups: DiffTreeNode[]
  groupTotal: number
  counts: { added: number; modified: number; removed: number }
  /** Split of `counts`: entities (nodes) vs relationships (non-containment edges). */
  entityCounts?: { added: number; modified: number; removed: number }
  edgeCounts?: { added: number; modified: number; removed: number }
  impact: Record<string, number>
  /** A draft with more changes than the tree lists: counts only, no groups. */
  tooLarge?: { changed: number; limit: number }
  /** A fork's review past the cap: the window of the fork's main its changes are listed from. */
  list?: { graphId: string; fromSeq: number; toSeq: number }
}

export interface DiffChildrenResponse {
  entries: DiffTreeNode[]
  total: number
}

/** Active-PR counts for a view's canvas indicator. */
export interface ViewPrCounts {
  fromView: number
  onDataSource: number
}

/** Who made a history entry: a person by hand, or automation (a service account, the platform, or
 *  anyone's API key — a script acting as them). */
export type CommitOrigin = 'people' | 'automation'

/** How a commit was made, as every commit log entry says (doc 19 §3.6). */
export interface CommitProvenance {
  actor_kind?: 'human' | 'service' | 'system'
  /** The API key it came through, when it did. */
  api_key_id?: string | null
  /** The request it came from. */
  correlation_id?: string | null
  automation?: boolean
  change_reason?: string | null
}

export interface CommitLogResponse {
  commits: Array<Record<string, unknown>>
  /** actor/contributor id → resolved display name, covering every commit in this response. */
  userNames?: Record<string, string>
  /** API key id → its name, for every key a commit in this response came through. */
  apiKeyNames?: Record<string, string>
  /** More commits lie past this page. */
  hasMore?: boolean
  /** One branch's log: the oldest `commit_seq` on this page, to pass back as `before`. */
  nextBefore?: number | null
}

/** What one revision changed: a field (`[name]`) or a property (`['properties', name]`). */
export interface RevisionChange {
  path: string[]
  kind: 'added' | 'removed' | 'changed'
  before: unknown
  after: unknown
}

/** One revision of an entity, as the paged history returns it. */
export interface EntityRevision {
  id: string
  commit_id: string
  commit_seq: number
  branch_id: string
  op: 'create' | 'update' | 'delete'
  content_hash: string
  prev_content_hash?: string | null
  actor?: string | null
  change_reason?: string | null
  created_at: string
  commit_kind?: string | null
  commit_message?: string | null
  /** A published revision's draft: its name, and what it says of itself (a promotion's origin). */
  source_draft_name?: string | null
  source_draft_note?: string | null
  /** Against the value it was made from; `null` when that value is no longer on record. */
  changes: RevisionChange[] | null
  /** The draft's own revision (not yet published). */
  on_draft: boolean
  /** Published after the draft being viewed branched — the draft does not have it. */
  after_branch_point: boolean
  payload?: Record<string, unknown> | null
}

export interface EntityHistoryResponse {
  entityId: string
  kind?: 'node' | 'edge' | null
  versions: EntityRevision[]
  /** version actor id → resolved display name, covering every version in this response. */
  userNames?: Record<string, string>
  hasMore: boolean
  /** Pass back as `before` for the next (older) page. */
  nextBefore?: string | null
}

export type HistoryScope = 'all' | 'draft' | 'published'

/** One event in an entity's life, as the summary reports it. */
export interface EntityEvent {
  at: string
  actor?: string | null
  op: 'create' | 'update' | 'delete'
  commitId: string
  inDraft: boolean
}

/** An entity as a reader returns it now, with the token its next edit echoes. */
export type EntityView =
  | { kind: 'node'; version: string; node: GraphNode; deleted?: undefined }
  | { kind: 'edge'; version: string; edge: GraphEdge; deleted?: undefined }
  | { kind: 'node' | 'edge'; version: null; deleted: true }

export interface EntitySummary {
  entityId: string
  kind: 'node' | 'edge'
  exists: boolean
  version?: string | null
  /** A fork's entity it never changed — its parent's. */
  inherited: boolean
  created?: EntityEvent | null
  updated?: EntityEvent | null
  revisions: { published: number; draft: number }
  /** Viewing a draft: main changed this entity after the draft branched. */
  changedOnMainSinceBranch: boolean
  baseCommitSeq?: number | null
  /** With `includeValue`: the entity as the line has it, and its token. */
  value?: EntityView | null
  userNames?: Record<string, string>
}

export interface MergePreviewResponse {
  clean: boolean
  conflicts: Array<Record<string, unknown>>
  changes: Record<string, number>
}

/** Result of pulling latest main into a draft (`POST .../rebase`). `clean: false` ⇒
 *  `conflicts` need resolving, then resubmit with `resolutions`. */
/** What a pull brought in from Published — the upstream commits it folded into the draft, and their
 *  NET effect on state.
 *
 *  `branchId` + `fromSeq`/`toSeq` fully identify the window (commit_seq is PER-BRANCH, so the seqs
 *  are meaningless without the branch they belong to), which makes this self-describing: a caller can
 *  fetch the diff with nothing but this object. That matters — the main branch id otherwise lives only
 *  in `branchStore`, which the canvas populates, and a reviewer pulling from the Reviews inbox has no
 *  canvas mounted. */
export interface IncomingChanges {
  branchId: string | null
  commitIds: string[]
  commitCount: number
  contributors: string[]
  stats: { create: number; update: number; delete: number }
  fromSeq: number
  toSeq: number
}

export interface RebaseResponse {
  clean: boolean
  conflicts: Array<Record<string, unknown>>
  /** On conflict: the draft's own value of each conflicting entity, to resolve from. */
  seeds?: Record<string, Record<string, unknown> | null>
  /** How YOUR OWN edits had to be rewritten to sit on the new base — usually nothing. */
  changes?: Record<string, number>
  /** What actually arrived from Published. Distinct from `changes`; conflating the two is why a
   *  pull could never say what it had pulled. */
  incoming?: IncomingChanges | null
  baseCommitSeq?: number | null
  alreadyUpToDate?: boolean
}

export interface PullRequest {
  prId: string
  /** Where the review lives — set on the cross-workspace Review Center's rows. */
  workspaceId?: string
  workspaceName?: string
  graphId: string
  sourceBranchId: string
  sourceBranchOwner?: string | null   // owner of the source draft (only on the single-PR read)
  sourceBranchName?: string | null
  /** What the source draft says of itself (a promotion's origin among them). */
  sourceBranchNote?: string | null
  /** The source draft's head now: Approve sends it back, so the approval is of what was reviewed. */
  headCommitId?: string | null
  originatingViewId?: string | null   // the view the source draft belongs to — for "back to view" nav
  targetGraphId: string
  targetBranch: string
  baseCommitSeq?: number | null
  behind?: boolean | null         // draft MR: base lags main head
  behindBy?: number | null
  /** Of those commits, how many people made. Only they make a pull a must before merging:
   *  automation that touched none of the draft's entities is merged past. */
  behindByPeople?: number | null
  pullRequired?: boolean | null
  status: string
  title?: string | null
  description?: string | null
  conflicts?: Array<Record<string, unknown>> | null
  resultingCommitId?: string | null
  /** The single-PR read only: a merged draft review's commit on main, by seq. Its change list is
   *  main between `resultingCommitSeq - 1` and it, whether or not its draft's changes were removed. */
  resultingCommitSeq?: number | null
  reviewers?: string[] | null
  approvedBy?: string[] | null
  /** Reviewers whose approval went stale (the draft changed since): they must approve again. */
  staleApprovedBy?: string[] | null
  approvalStatus?: string | null
  /** A reviewer sent it back for changes, while that holds: it merges once the draft changes, or
   *  once they withdraw it. */
  changesRequested?: { by: string; at: string; reason?: string | null; headCommitId?: string | null } | null
  checksStatus?: Record<string, unknown> | null
  actor?: string | null          // who raised it
  createdAt: string              // when raised
  updatedAt: string
  mergedAt?: string | null       // when + who merged
  mergedBy?: string | null
  /** HOW it merged: 'review' (through this PR) or 'direct_publish' (a manager published the source
   *  branch straight to Published, which lands the same changes and so resolves this PR). */
  mergedVia?: 'review' | 'review_partial' | 'direct_publish' | null
  closedAt?: string | null       // when + who closed
  closedBy?: string | null
  /** every actor id this PR references (actor/reviewers/approvedBy/mergedBy/closedBy/
   *  sourceBranchOwner) → resolved display name; unresolvable ids are absent. */
  userNames?: Record<string, string>
  /** Every group id it names (a reviewer that is a group) → its name. */
  groupNames?: Record<string, string>
  /** The single-PR read only: what the reader may do with it, and why not. */
  viewerCan?: ReviewViewerCan | null
  /** The single-PR read: where its review stands — approvals, each reviewer, changes asked for,
   *  open threads, and the reader's own part in it. Absent from servers that predate it. */
  review?: ReviewState | null
  /** The review inbox's rows only: something someone else did on it is unread to the reader. */
  unread?: boolean
  /** The review inbox's rows only: when anything last happened on it. */
  lastActivityAt?: string
  /** The review inbox's rows only: the data source it merges into. */
  targetDataSourceId?: string
}

/** Where a review stands, as the server counts it. */
export interface ReviewState {
  /** How many approvals it needs; 0: everyone asked must approve. */
  requiredApprovals: number
  approvals: { required: number; have: number; satisfied: boolean }
  reviewers: ReviewerState[]
  /** Changes asked for, each with whether it still holds (the draft has not changed since). */
  changeRequests: Array<{ by: string; at: string; reason?: string | null; holds: boolean }>
  /** Open threads, and whether they hold the merge until resolved. */
  threads: { open: number; holdMerge: boolean }
  /** Each person's latest review, and whether it is of the draft as it is now. */
  reviews?: Array<{ by: string; verdict: ReviewVerdict; at: string; current: boolean }>
  /** The reader's own part. */
  you?: {
    requested: boolean
    needsReview: boolean
    /** It changed since they last reviewed it. */
    updatedSinceReviewed: boolean
    verdict?: 'approve' | 'request_changes' | 'comment' | null
    reviewedAt?: string | null
  }
}

/** One reviewer asked, and where they stand: approved (an earlier version, when it changed since),
 *  asked for changes, commented, or not yet. */
export interface ReviewerState {
  type: 'user' | 'group'
  id: string
  /** A group's name. */
  name?: string | null
  state: 'approved' | 'approved_earlier' | 'changes_requested' | 'commented' | 'waiting'
  /** Who answered: for a group, the member whose review answers for it. */
  by?: string | null
  at?: string | null
  requestedAt: string
}

/** Whether a review's reader may approve it and merge it, decided as the server decides; a reason
 *  code where they may not: `merged`, `closed`, `person_required`, `manage_required`,
 *  `publish_required`, `self_review`, `self_merge`. What it still waits for (approvals, a pull of
 *  latest) is on the review itself. */
export interface ReviewViewerCan {
  approve: boolean
  merge: boolean
  approveReason: string | null
  mergeReason: string | null
  /** Whether the reader may take part in its discussion (a person may; a key may not). */
  comment?: boolean
  commentReason?: string | null
  /** Whether the reader may remove what others wrote (they manage the data source). */
  moderate?: boolean
  /** Whether the reader may accept and reject its changes one by one (whoever may approve it, on
   *  a draft's review), and why not: `fork_review` or an approve refusal. */
  decide?: boolean
  decideReason?: string | null
  /** Whether the reader may ask for changes, and why not. */
  requestChanges?: boolean
  requestChangesReason?: string | null
  /** Whether the reader may change who reviews it. */
  editReviewers?: boolean
  /** Whether the reader may withdraw the changes they asked for. */
  withdraw?: boolean
}

/** A review decided change by change, refused: `decision_conflict` (it would reverse a decision
 *  on a change it takes with it — `overrides`), `review_incomplete` (what is accepted `needs`
 *  more), `changes_rejected`, `nothing_accepted`, `partial_merge_unsupported` (`reason`). */
export type ReviewDecisionRefusal =
  | 'decision_conflict' | 'review_incomplete' | 'changes_rejected' | 'nothing_accepted' | 'partial_merge_unsupported'
const REVIEW_DECISION_REFUSALS = new Set<string>([
  'decision_conflict', 'review_incomplete', 'changes_rejected', 'nothing_accepted', 'partial_merge_unsupported',
])
export class ReviewDecisionError extends Error {
  type: ReviewDecisionRefusal
  detail: Record<string, unknown>
  constructor(type: ReviewDecisionRefusal, message: string, detail: Record<string, unknown>) {
    super(message)
    this.name = 'ReviewDecisionError'
    this.type = type
    this.detail = detail
  }
}

/** Map of entityId → resolved payload (or `null` to delete) for conflict resolution. */
export type ResolutionMap = Record<string, Record<string, unknown> | null>

// ============================================
// Typed domain errors (conflict-aware paths)
// ============================================

export class MergeConflictError extends Error {
  conflicts: Array<Record<string, unknown>>
  /** A draft save's conflicts: each conflicting entity as it is now — what an edit rebases onto. */
  current: Record<string, EntityView>
  /** A review's merge: each conflicting entity's own value on the draft — a resolution's base. */
  seeds: Record<string, Record<string, unknown> | undefined>
  constructor(
    conflicts: Array<Record<string, unknown>>,
    current: Record<string, EntityView> = {},
    seeds: Record<string, Record<string, unknown> | undefined> = {},
  ) {
    super(Object.keys(current).length > 0
      ? `Someone else changed ${conflicts.length === 1 ? 'a field' : 'fields'} you edited.`
      : 'Main has moved — there are conflicting changes to resolve.')
    this.name = 'MergeConflictError'
    this.conflicts = conflicts
    this.current = current
    this.seeds = seeds
  }
}

/** A save refused because it would leave the graph inconsistent (a relationship whose end was
 *  removed, …) or because the draft kept moving under it. Nothing was saved. */
export class IntegrityError extends Error {
  constructor(message?: string) {
    super(message || 'The draft changed while saving — nothing was saved. Try again.')
    this.name = 'IntegrityError'
  }
}

export class OntologyViolationError extends Error {
  violations: Array<Record<string, unknown>>
  constructor(violations: Array<Record<string, unknown>>) {
    const reasons = violations.map((v) => v?.reason).filter(Boolean).slice(0, 2) as string[]
    super(
      reasons.length
        ? `These changes violate the active ontology. ${reasons.join(' ')}`
        : 'These changes violate the active ontology.',
    )
    this.name = 'OntologyViolationError'
    this.violations = violations
  }
}

/** One value a field must hold uniquely, shared on publish: the type, the field, the value, and
 *  the entities holding it. */
export interface UniqueViolation {
  type: string
  field: string
  value: unknown
  entities: string[]
}

/** "sap_id 'X' is used by 3 Table entities" — one shared value, as the publish refusal names it. */
export function describeUniqueViolation(v: UniqueViolation): string {
  return `${v.field} '${String(v.value)}' is used by ${v.entities.length} ${v.type} entities`
}

/** A publish refused because values that must be unique (a field the ontology marks so) are shared.
 *  Nothing was published. `total`: how many such values there are — `violations` may list fewer. */
export class UniqueViolationError extends Error {
  violations: UniqueViolation[]
  total: number
  constructor(violations: UniqueViolation[], total?: number) {
    const n = total ?? violations.length
    super(`${n === 1 ? 'A value that must be unique is' : `${n} values that must be unique are`} used more than once. `
      + violations.slice(0, 2).map(describeUniqueViolation).join('; '))
    this.name = 'UniqueViolationError'
    this.violations = violations
    this.total = n
  }
}

/** One property value a publish refused by its entity or relationship type's fields: not of the
 *  field's type (`field_type`), not one of its allowed values (`field_not_allowed`), or a required
 *  field left without one (`field_required`). `entity_id` is the server's; `urn` and `name` as the
 *  entity carries them — a relationship (`kind` `edge`) has neither, and names its ends instead
 *  (`source`, `target`, their entity ids); `reason` says it in a sentence. */
export interface FieldViolation {
  entity_id: string
  kind: 'node' | 'edge'
  type: string
  name?: string | null
  urn?: string | null
  source?: string
  target?: string
  rule: 'field_type' | 'field_not_allowed' | 'field_required'
  field: string
  fieldName?: string
  value: unknown
  reason: string
}

/** How many values a publish refused for one field of one entity type — or, `entityKind` `edge`,
 *  one relationship type — by one rule, and which: `ids`, as a bulk property job names them (an
 *  entity as `gv:<id>`, a relationship by its own id; the first 20,000), all of them when
 *  `idsComplete`. `entityKind` is absent from an older server's: an entity type's. */
export interface FieldViolationCount {
  entityKind?: 'node' | 'edge'
  entityType: string
  field: string
  fieldName?: string
  rule: FieldViolation['rule']
  count: number
  ids?: string[]
  idsComplete?: boolean
}

/** A publish refused because property values break the fields their entity or relationship types
 *  define. Nothing was published. `total`: how many there are — `violations` may list fewer;
 *  `byField`: how many per type, field and rule, the most first. */
export class FieldViolationError extends Error {
  violations: FieldViolation[]
  total: number
  byField: FieldViolationCount[]
  constructor(violations: FieldViolation[], total?: number, byField?: FieldViolationCount[]) {
    const n = total ?? violations.length
    super(`${n === 1 ? 'A value breaks' : `${n} values break`} the fields their types define. `
      + violations.slice(0, 2).map((v) => `${v.name || v.urn || v.entity_id}: ${v.reason}`).join('; '))
    this.name = 'FieldViolationError'
    this.violations = violations
    this.total = n
    this.byField = byField ?? []
  }
}

/** A fork's review merges only up to date with its parent: the parent has changed since the fork
 *  last took its changes, so it updates from its parent first. `behind`: the entities the parent
 *  changed that the fork has not taken in; `graphId`: the fork. Not a draft's NotUpToDateError: a
 *  fork has no "pull latest". */
export class ForkNotUpToDateError extends Error {
  behind?: number
  graphId?: string
  constructor(detail: { behind?: number; graphId?: string; message?: string }) {
    super(detail.message || 'The parent has changed since this fork last took its changes: update from parent first.')
    this.name = 'ForkNotUpToDateError'
    this.behind = detail.behind
    this.graphId = detail.graphId
  }
}

/** Update from parent found what both the fork and its parent changed, differently — field by field,
 *  and what the two together would break of the fork's hierarchy (`kind: 'structure'`). Nothing was
 *  written: settle them and update again with `resolutions`. `seeds`: the fork's own value of each
 *  entity, to resolve from; `total`: how many there were, when a job kept only the first ones. */
export class ForkUpdateConflictsError extends Error {
  conflicts: Array<Record<string, unknown>>
  seeds: Record<string, Record<string, unknown> | null>
  total?: number
  constructor(detail: {
    conflicts?: Array<Record<string, unknown>>
    seeds?: Record<string, Record<string, unknown> | null>
    total?: number
    message?: string
  }) {
    super(detail.message || 'The fork and its parent both changed some of the same things.')
    this.name = 'ForkUpdateConflictsError'
    this.conflicts = detail.conflicts ?? []
    this.seeds = detail.seeds ?? {}
    this.total = detail.total
  }
}

/** A draft is behind main and must pull the latest changes before it can be merged. */
/** Why a draft must pull before it lands: someone changed Published (`people`), automation changed
 *  what the draft changes (`overlap`), or the draft is too large to land behind (`size`). */
export type PullReason = 'people' | 'overlap' | 'size'

export class NotUpToDateError extends Error {
  branchId?: string
  behindBy?: number
  reason?: PullReason
  constructor(detail: { branchId?: string; behindBy?: number; message?: string; reason?: string }) {
    super(detail.message || 'This draft is out of date — pull the latest changes before merging.')
    this.name = 'NotUpToDateError'
    this.branchId = detail.branchId
    this.behindBy = detail.behindBy
    this.reason = (['people', 'overlap', 'size'] as const).find((r) => r === detail.reason)
  }
}

/** This branch already has an open review, and a branch may have only one — its new changes are
 *  already part of that review. Carries `prId` so the caller can route the user TO it rather than
 *  dead-ending them. (The UI normally prevents this; this is the race backstop.) */
export class PullRequestExistsError extends Error {
  prId: string
  branchId?: string
  prTitle?: string | null
  constructor(detail: { prId: string; branchId?: string; title?: string | null; message?: string }) {
    super(detail.message || 'This branch is already in review.')
    this.name = 'PullRequestExistsError'
    this.prId = detail.prId
    this.branchId = detail.branchId
    this.prTitle = detail.title ?? null
  }
}

/** The server would not delete or restore a fork. The message says what to do instead. */
export class ForkRefusedError extends Error {
  readonly type: string
  constructor(detail: { type: string; reason?: string; limit?: number; message?: string }) {
    super(detail.type === 'live_forks'
      ? 'Forks were made from this fork. Delete its forks first.'
      : detail.type === 'not_a_fork'
      ? 'This graph belongs to a data source and goes with its data source.'
      : detail.type === 'fork_limit'
      ? `This graph already has ${detail.limit} forks. Delete one first.`
      : detail.reason === 'purging'
      ? 'This fork is being deleted and can no longer be restored.'
      : detail.reason === 'parent_deleted'
      ? 'The graph it was forked from is in the trash. Restore that first.'
      : detail.message || 'This fork cannot be restored.')
    this.name = 'ForkRefusedError'
    this.type = detail.type
  }
}

/** The draft closed under the save — published, being published, or discarded — so it takes no
 *  more changes. Nothing was written; the staged edits can be copied to a new draft. */
export class BranchClosedError extends Error {
  status?: string
  branchId?: string
  constructor(detail: { status?: string; branchId?: string }) {
    super(detail.status === 'merged'
      ? 'This draft has been published, so it can’t take more changes.'
      : detail.status === 'publishing'
      ? 'This draft is being published, so it can’t take more changes.'
      : 'This draft was discarded, so it can’t take more changes.')
    this.name = 'BranchClosedError'
    this.status = detail.status
    this.branchId = detail.branchId
  }
}

/** The draft is someone else's private draft: only its owner saves to it. Nothing was written; the
 *  staged edits can be copied to a new draft of the caller's own. */
export class NotDraftOwnerError extends Error {
  owner?: string
  branchId?: string
  constructor(detail: { owner?: string; branchId?: string }) {
    super('This draft belongs to someone else, so only they can save to it.')
    this.name = 'NotDraftOwnerError'
    this.owner = detail.owner
    this.branchId = detail.branchId
  }
}

/** A shared draft's owner or members refused the caller: the change needs `required` (`editor` to
 *  change the draft, `maintainer` to manage it) and the caller holds less. Nothing was written. */
export class DraftRoleRequiredError extends Error {
  required?: string
  branchId?: string
  constructor(detail: { required?: string; branchId?: string }) {
    super(detail.required === 'maintainer'
      ? 'Only the owner or a maintainer of this shared draft can do that.'
      : 'Only the owner and editors of this shared draft can change it.')
    this.name = 'DraftRoleRequiredError'
    this.required = detail.required
    this.branchId = detail.branchId
  }
}

/** An approval named the draft head the reviewer saw, and the draft has moved on since: what they
 *  approved is not what would merge. `headCommitId` is the head now. Nothing was approved. */
export class HeadMovedError extends Error {
  headCommitId?: string | null
  constructor(detail: { headCommitId?: string | null }) {
    super('This draft changed since you loaded it. Review the latest changes, then approve again.')
    this.name = 'HeadMovedError'
    this.headCommitId = detail.headCommitId
  }
}

/** A draft's level or members could not change: what `actors` staged, who would lose it, clashes
 *  with the draft and could not be saved first. Nothing about the draft's access changed. */
export class StagedChangesUnsavedError extends Error {
  actors: string[]
  constructor(detail: { actors?: string[]; message?: string }) {
    super(detail.message ?? 'Someone’s unsaved edits clash with the draft and could not be saved first.')
    this.name = 'StagedChangesUnsavedError'
    this.actors = detail.actors ?? []
  }
}

/** The data source publishes drafts through a review that someone else merges: a draft can't be
 *  published directly. Nothing was published. */
export class ReviewRequiredError extends Error {
  branchId?: string
  constructor(detail: { branchId?: string; message?: string }) {
    super(detail.message ?? 'This data source publishes drafts through a review. Open a review instead.')
    this.name = 'ReviewRequiredError'
    this.branchId = detail.branchId
  }
}

/** The save named Published itself; edits reach it only through a draft. */
export class MainWriteForbiddenError extends Error {
  constructor() {
    super('Published can’t be changed directly — open a draft to save these changes.')
    this.name = 'MainWriteForbiddenError'
  }
}

/** Editing is paused on the graph: nothing was written, and no draft opens until a publisher resumes
 *  it. The message is the server's, which says who can. */
export class GraphNotWritableError extends Error {
  constructor(message?: string) {
    super(message ?? 'Editing is paused on this graph.')
    this.name = 'GraphNotWritableError'
  }
}

// ============================================
// Fetch helper — JSON + structured domain errors
// ============================================

async function vfetch<T>(url: string, init?: RequestInit & { timeoutMs?: number }): Promise<T> {
  const res = await vfetchResponse(url, init)
  if (res.status === 204) return undefined as T
  return readJsonLossless<T>(res)
}

/** {@link vfetch} up to a successful response, for callers that read its headers too. */
async function vfetchResponse(url: string, init?: RequestInit & { timeoutMs?: number }): Promise<Response> {
  let res: Response
  try {
    res = await fetchWithTimeout(url, init)
  } catch (err) {
    useHealthStore.getState().reportFailure(err)
    throw err
  }
  if (!res.ok) {
    const text = await res.text()
    let body: any = null
    try {
      body = JSON.parse(text)
    } catch {
      /* non-JSON error body */
    }
    throw versioningError(res.status, body?.detail, text || res.statusText)
  }
  return res
}

/** A refusal's `detail`: a message, or an object whose `type` names the refusal. */
type RefusalDetail = string | {
  type?: string
  message?: string
  conflicts?: Array<Record<string, unknown>>
  /** A merge conflict's entities as they are now, by id. */
  current?: Record<string, unknown>
  violations?: Array<Record<string, unknown>>
  branchId?: string
  /** A closed draft's status (`branch_closed`). */
  status?: string
  /** The job already running (`job_active`). */
  jobId?: string
  /** Which refusal an `access_denied` is, e.g. `not_draft_owner`. */
  code?: string
  owner?: string
  /** The role a `not_owner_or_member` refusal needs. */
  required?: string
  behindBy?: number
  prId?: string
  title?: string | null
  suggestion?: string | null
  /** Why a fork cannot be restored (`fork_not_restorable`), or why a fork's review cannot merge
   *  (`not_up_to_date`: `parent_moved`). */
  reason?: string
  /** The fork cap (`fork_limit`). */
  limit?: number
  /** A fork behind its parent: the entities the parent changed that it has not taken in, and the
   *  fork (`not_up_to_date`, `parent_moved`). */
  behind?: number
  graphId?: string
  /** An Update from parent's conflicts: the fork's own value of each entity, and how many there
   *  were when a job kept only the first ones (`fork_update_conflicts`). */
  seeds?: Record<string, Record<string, unknown> | null>
  total?: number
  /** A field refusal's counts per entity type, field and rule (`field_violation`). */
  byField?: FieldViolationCount[]
  /** The draft's head now (`head_moved`). */
  headCommitId?: string | null
  /** Whose staged edits could not be saved first (`staged_changes_unsaved`). */
  actors?: string[]
  /** How many entities a change too large to read whole here changes (`too_large_for_tree`). */
  changed?: number
  /** Where a fork's review lists those changes a page at a time (`too_large_for_tree`). */
  list?: { graphId: string; fromSeq: number; toSeq: number }
} | null | undefined

/** A change too large to read whole here (409 `too_large_for_tree`): a tree's children, or a
 *  review's itemised diff, past `GRAPHVER_DIFF_TREE_MAX_CHANGES`. List it with a change list. */
export class DiffTooLargeError extends Error {
  readonly status = 409
  constructor(
    readonly changed: number,
    readonly limit: number,
    message?: string,
    /** A fork's review: the window of the fork's main its changes are listed from. */
    readonly listing?: { graphId: string; fromSeq: number; toSeq: number },
  ) {
    super(message ?? `${changed} changes — more than ${limit} are listed a page at a time`)
    this.name = 'DiffTooLargeError'
  }
}

/** Another job is already running on the draft (409 `job_active`) — an import, or another bulk
 *  property change: `jobId` names it, to follow. */
export class JobActiveError extends Error {
  readonly status = 409
  constructor(readonly jobId: string, message?: string) {
    super(message ?? 'Another change is still being applied to this draft.')
    this.name = 'JobActiveError'
  }
}

/** Why the server won't make a bulk property change as asked (422): `reserved_key`, `same_key`,
 *  `too_many_ids`, `visible_scope` or `unique_field`. */
export class PropertyJobRefusedError extends Error {
  readonly status = 422
  constructor(readonly code: string, message: string) {
    super(message)
    this.name = 'PropertyJobRefusedError'
  }
}

const PROPERTY_JOB_REFUSALS = new Set(['reserved_key', 'same_key', 'too_many_ids', 'visible_scope', 'unique_field'])

/** Why a bulk property change can't be undone: `job_published` or `already_undone` (409; `jobId`
 *  names the undo that did it), `nothing_to_undo` or `undo_of_undo` (422). Another change running on
 *  the draft is a {@link JobActiveError}. */
export class PropertyJobUndoRefusedError extends Error {
  constructor(readonly status: number, readonly code: string, message: string, readonly jobId?: string) {
    super(message)
    this.name = 'PropertyJobUndoRefusedError'
  }
}

const UNDO_REFUSALS = new Set(['job_published', 'already_undone', 'nothing_to_undo', 'undo_of_undo'])

/** The error a versioning API refusal (`status`, `detail`) raises — the same whether it came back
 *  from the request or from a job the request queued (a large draft's publish). */
function versioningError(status: number, detail: RefusalDetail, fallback: string): Error {
  const d = typeof detail === 'object' && detail ? detail : undefined
  if (status === 409 && d?.type === 'merge_conflict') {
    return new MergeConflictError(d.conflicts ?? [], (d.current ?? {}) as Record<string, EntityView>,
      (d.seeds ?? {}) as Record<string, Record<string, unknown> | undefined>)
  }
  if (status === 409 && d?.type === 'integrity') {
    return new IntegrityError(d.message)
  }
  if (status === 422 && d?.type === 'ontology_violation') {
    return new OntologyViolationError(d.violations ?? [])
  }
  if (status === 409 && d?.type === 'unique_violation') {
    return new UniqueViolationError((d.violations ?? []) as unknown as UniqueViolation[], d.total)
  }
  if (status === 409 && d?.type === 'field_violation') {
    return new FieldViolationError((d.violations ?? []) as unknown as FieldViolation[], d.total, d.byField)
  }
  if (status === 409 && d?.type === 'not_up_to_date' && d.reason === 'parent_moved') {
    return new ForkNotUpToDateError(d)
  }
  if (status === 409 && d?.type === 'not_up_to_date') {
    return new NotUpToDateError(d)
  }
  if (status === 409 && d?.type === 'fork_update_conflicts') {
    return new ForkUpdateConflictsError(d)
  }
  if (status === 409 && d?.type === 'branch_closed') {
    return new BranchClosedError(d)
  }
  if (status === 403 && d?.type === 'access_denied' && d.code === 'not_draft_owner') {
    return new NotDraftOwnerError(d)
  }
  if (status === 403 && d?.type === 'access_denied' && d.code === 'not_owner_or_member') {
    return new DraftRoleRequiredError(d)
  }
  if (status === 409 && d?.type === 'head_moved') {
    return new HeadMovedError(d)
  }
  if (status === 409 && d?.type === 'main_write_forbidden') {
    return new MainWriteForbiddenError()
  }
  if (status === 409 && d?.type === 'staged_changes_unsaved') {
    return new StagedChangesUnsavedError(d)
  }
  if (status === 409 && d?.type === 'review_required') {
    return new ReviewRequiredError(d)
  }
  if (status === 409 && d?.type === 'too_large_for_tree') {
    return new DiffTooLargeError(d.changed ?? 0, d.limit ?? 0, d.message, d.list)
  }
  if (status === 409 && d?.type === 'graph_not_writable') {
    return new GraphNotWritableError(d.message)
  }
  if (status === 409 && d?.type === 'job_active' && d.jobId) {
    return new JobActiveError(d.jobId, d.message)
  }
  if (status === 422 && d?.code && PROPERTY_JOB_REFUSALS.has(d.code)) {
    return new PropertyJobRefusedError(d.code, d.message ?? fallback)
  }
  if ((status === 409 || status === 422) && d?.code && UNDO_REFUSALS.has(d.code)) {
    return new PropertyJobUndoRefusedError(status, d.code, d.message ?? fallback, d.jobId)
  }
  if (status === 409 && d?.type === 'pull_request_exists') {
    return new PullRequestExistsError(d as { prId: string })
  }
  if (status === 409 && (d?.type === 'live_forks' || d?.type === 'not_a_fork'
    || d?.type === 'fork_limit' || d?.type === 'fork_not_restorable')) {
    return new ForkRefusedError({ ...d, type: d.type })
  }
  if (status === 422 && d?.type === 'graph_name_unavailable') {
    return new GraphNameUnavailableError(
      d.message ?? 'That graph name is already taken on this connection.',
      d.suggestion ?? null,
    )
  }
  if (status === 409 && (d?.type === 'stale_decision' || d?.type === 'not_awaiting_decision')) {
    return new BootstrapDecisionError(d.type, d.message)
  }
  if ((status === 409 || status === 422) && d?.type && REVIEW_DECISION_REFUSALS.has(d.type)) {
    return new ReviewDecisionError(d.type as ReviewDecisionRefusal, d.message ?? fallback, d as Record<string, unknown>)
  }
  if (status === 401) return new Error('Session expired')
  if (status === 413) {
    // Nothing was written: the request was larger than the server takes in one go.
    return Object.assign(new Error('This is too large to send in one go — nothing was saved. Save part of it, then the rest.'), { status })
  }
  const msg =
    typeof detail === 'string'
      ? detail
      : d?.message
      ? d.message
      : d
      ? JSON.stringify(d)
      : fallback
  // The status rides along: a 4xx is an answer (the request was not applied), a 5xx may not be;
  // and the refusal's type, which says which (a change list still being prepared, or one that
  // couldn't be).
  return Object.assign(new Error(msg), { status, type: d?.type })
}

const base = (wsId: string) => `/api/v1/${wsId}/versioning`
const jsonBody = (data: unknown): RequestInit => ({ method: 'POST', body: JSON.stringify(data) })

// ============================================
// Resolve / graph lifecycle
// ============================================

/** Boot lookup: resolve a data source to its versioned graph + the caller's open draft
 *  (read-only — does NOT open one). Pass `viewId` to scope the draft lookup to that Context
 *  View (branch-per-view) — omitted, the backend falls back to its legacy most-recent-draft
 *  behavior. */
export function resolveGraph(
  wsId: string, dataSourceId: string, viewId?: string | null,
): Promise<ResolveResponse> {
  const q = new URLSearchParams({ dataSourceId })
  if (viewId) q.set('viewId', viewId)
  return vfetch<ResolveResponse>(`${base(wsId)}/resolve?${q}`)
}

/**
 * Provision a blank lineage model: a manual data source + genesis versioned graph
 * bound to `providerId` and the published ontology `ontologyId`, in one call. The
 * 422 `provider_unsupported` / `ontology_not_published` details surface as the
 * thrown error's message (via `vfetch`), so the wizard can show them inline.
 */
export function provisionBlankGraph(
  wsId: string,
  req: { name: string; description?: string; providerId: string; ontologyId: string;
         graphName?: string },
): Promise<BlankGraphResult> {
  return vfetch<BlankGraphResult>(`${base(wsId)}/blank-graphs`, jsonBody(req))
}

export interface GraphNameCheck {
  available: boolean
  normalized: string
  reason?: string | null
  /** A free name when this one is taken ("data_lineage" → "data_lineage_2"). */
  suggestion?: string | null
}

/**
 * The physical graph name was taken by the time we tried to provision.
 *
 * Worth its own type: the graph name IS the FalkorDB key the model writes into,
 * so the server refuses rather than reusing it (a projection seed would wipe
 * whatever lives there). Retrying the same name can therefore only fail again —
 * the caller needs `suggestion` to offer a way forward.
 */
export class GraphNameUnavailableError extends Error {
  readonly suggestion: string | null
  constructor(message: string, suggestion: string | null) {
    super(message)
    this.name = 'GraphNameUnavailableError'
    this.suggestion = suggestion
  }
}

/** Live availability check for a blank model's physical graph name — the same
 *  rules the provisioning endpoint enforces authoritatively (slug shape,
 *  reserved prefixes, per-provider uniqueness, live key check). */
export function checkBlankGraphName(
  wsId: string, providerId: string, graphName: string,
): Promise<GraphNameCheck> {
  const q = new URLSearchParams({ providerId, graphName })
  return vfetch<GraphNameCheck>(`${base(wsId)}/blank-graphs/name-check?${q}`)
}

/** Resolve and open a draft if the caller has none (requires `:manage`). */
export function resolveAndOpenDraft(
  wsId: string,
  data: { dataSourceId: string; originatingViewId?: string },
): Promise<ResolveResponse> {
  return vfetch<ResolveResponse>(`${base(wsId)}/resolve`, jsonBody(data))
}

export function getGraph(wsId: string, graphId: string): Promise<Graph> {
  return vfetch<Graph>(`${base(wsId)}/graphs/${graphId}`)
}

/** Pause (or resume) editing of a graph; needs publish and manage. `expectedRev` is the
 *  `lifecycleRev` the caller saw: 409 version_conflict if it has moved on. */
export function setGraphFrozen(
  wsId: string, graphId: string, frozen: boolean, expectedRev: number,
): Promise<GraphLifecycle> {
  return vfetch<GraphLifecycle>(
    `${base(wsId)}/graphs/${graphId}/lifecycle/${frozen ? 'freeze' : 'unfreeze'}`, jsonBody({ expectedRev }))
}

export interface BootstrapResult {
  jobId?: string
  graphId?: string
  status?: BootstrapJobStatus
  alreadyEnabled?: boolean
}

/** `needs_decision`: paused before copying anything, because the source uses some identifiers
 *  more than once (see {@link BootstrapDuplicates}); it waits for a manager to decide. */
export type BootstrapJobStatus = 'pending' | 'running' | 'needs_decision' | 'completed' | 'failed' | 'cancelled'
export type BootstrapPhase =
  | 'reset' | 'counting' | 'awaiting_decision' | 'nodes' | 'edges' | 'connections' | 'resolve'
  | 'validate' | 'heads' | 'merkle' | 'finalize' | 'backfill'

/** One integrity check from the job's report — rendered verbatim in the report card. */
export interface BootstrapCheck {
  key: string
  ok: boolean
  detail: string
  blocking: boolean
}

export interface BootstrapReport {
  checks: BootstrapCheck[]
  source: { nodes: number; edges: number }
  stored: { nodes: number; edges: number }
  labels: Record<string, number>
  edgeTypes: Record<string, number>
  sampleChecked: number
  sampleMismatched: Array<Record<string, unknown>>
  /** Copies of a connection that said the same thing as another: one kept, nothing lost. */
  mergedDuplicateConnections: number
  /** Connections re-read from the source and compared, every property. */
  edgeSampleChecked?: number
  edgeSampleMismatched?: Array<Record<string, unknown>>
  /** Connections held for review, copied as it decided (a version kept, or the versions merged). */
  resolvedConnections?: number
  /** Connections that shared an id with an item or another connection, given one of their own. */
  reidentifiedConnections?: number
  /** Values history can't hold as they were (NaN, ±Infinity, NUL), stored as text as decided. */
  valuesStoredAsText?: number
  /** Entities with no urn, which the copy left out — only on a job from before an enable stopped
   *  on them instead. */
  skippedWithoutIdentifier?: { nodes: number; edges: number }
  merkle: 'inline' | 'deferred' | 'pending'
}

export interface BootstrapJob {
  jobId: string
  graphId: string
  status: BootstrapJobStatus
  phase: BootstrapPhase | null
  processed: number
  total: number
  percent: number
  startedAt?: string | null
  updatedAt?: string | null
  error?: string | null
  report?: BootstrapReport | null
  /** What it copies from: the data source's graph, or (a seed) a view package. */
  origin?: 'graph' | 'package'
  /** Waiting its turn: how many enablement jobs are ahead of it; else null. */
  queuedAhead?: number | null
  /** Each time a server takes the job up is one attempt: past the first, it resumed where an
   *  earlier one stopped. */
  attempt?: number
  /** Running, but its server stopped answering: another one is about to take it over. */
  stale?: boolean
  /** A failed job: why, and what can be done about it. */
  failure?: JobFailure | null
  /** What a paused job (`needs_decision`) waits on: the identifiers the pre-flight found more than
   *  once (`duplicates`), or what the copy couldn't keep exactly as the source has it (`review`). */
  awaiting?: 'duplicates' | 'review' | null
  /** What the copy held for review — kept as the record once decided; null if nothing was held. */
  review?: BootstrapReview | null
  /** Identifiers the source uses more than once, found before anything is copied; null if none. */
  duplicates?: BootstrapDuplicates | null
  /** What the copy turned away: duplicates that appeared after the check, and connections whose
   *  ends are missing. */
  rejected?: {
    duplicateUrns: number
    danglingEdges: number
    /** Items or connections whose properties the copy did not all keep (a fault in the copy). */
    unaccountedProperties?: number
    samples: Array<Record<string, unknown>>
  } | null
  /** What collapsing the duplicates removed: the extra copies (by type), and the connections that
   *  only joined two copies of one item. */
  collapsed?: { nodes: number; byLabel: Record<string, number>; selfLoops: number } | null
  /** Connections whose id was already an item's, so they were given a new one. */
  rekeyedEdges?: number
  /** Set once duplicate copies may have been removed from the source graph — kept through a
   *  restart, since nothing puts them back. */
  sourceCollapse?: { moved: number; deleted: number } | null
  /** The source's identity property, and how many properties (`urn`, `urnSource`, and a name from
   *  a custom name property) were stamped from it onto its items before the copy: they stay there
   *  whatever happens to the enable. */
  identityStamped?: { property: string; stamped: number } | null
}

/** Why a job failed, and what can be done: an `integrity` failure (the copy didn't match its source)
 *  only fails the same way again unless it is restarted; an `infrastructure` one resumes where it
 *  stopped; an `internal` one is a bug, which no action fixes. */
export interface JobFailure {
  code: 'integrity' | 'infrastructure' | 'internal'
  action: 'restart' | 'resume' | null
  phase?: string | null
  reason?: string | null
}

/** One copy of a duplicated identifier. `internalId` is the source graph's own id for the item
 *  (the tie-break); `kept` marks the copy that collapsing keeps. */
export interface BootstrapDuplicateCopy {
  urn: string
  label: string | null
  internalId: number
  lastSyncedAt: string | null
  kept: boolean
}

/** The duplicate identifiers the pre-flight found. Collapsing keeps one copy of each (`rule`: the
 *  latest `lastSyncedAt`, then the lowest internal id). `fingerprint` names exactly this list: a
 *  decision carries it, so it can only ever apply to the list the manager was shown. */
export interface BootstrapDuplicates {
  identifiers: number
  extraCopies: number
  /** Of `identifiers`: those whose copies all share one type, and those whose copies differ. */
  sameType: number
  crossType: number
  rule: string
  fingerprint: string
  detectedAt: string
  /** At most 20 copies; the whole list is {@link getBootstrapDuplicates}, or the CSV. */
  sample: BootstrapDuplicateCopy[]
  decision: { policy: 'collapse'; fingerprint: string; decidedBy: string; decidedAt: string } | null
  /** Other data sources reading the same physical graph: collapsing changes it for them too.
   *  Named only within this workspace; those in other workspaces are only counted. */
  sharedWith: Array<{ dataSourceId: string; name: string }>
  sharedWithOtherWorkspaces: number
}

/** How a connection held for review is copied: its first version as it is, one version chosen, or
 *  its versions merged — every property any of them holds, a value picked where they disagree. */
export type BootstrapReviewRule = 'keep_first' | 'keep' | 'merge'

/** In a merge's `values`, the connection's own confidence (not one of its properties). */
export const CONFIDENCE_PICK = '@confidence'

/** A person's choice for one connection held for review, over the review's rule. */
export interface BootstrapReviewChoice {
  rule: BootstrapReviewRule
  /** `keep`: the version kept. */
  keep?: number
  /** `merge`: versions left out of it. */
  excludeCopies?: number[]
  /** `merge`: per property (or {@link CONFIDENCE_PICK}), the version whose value it takes. */
  values?: Record<string, number>
  /** Properties left out of what the rule gives. */
  excludeProperties?: string[]
}

/** One version of a connection the source holds more than once: what `count` copies of it say. */
export interface BootstrapReviewVersion {
  seq: number
  count: number
  ids: string[]
  confidence: number | null
  properties: Record<string, unknown>
}

/** A connection the source holds more than once with different properties. */
export interface BootstrapReviewConnection {
  entityId: string
  edgeType: string | null
  source: string | null
  target: string | null
  /** Each end's name and type, as the copy wrote it; absent where it holds no item for the end. */
  sourceName?: string | null
  sourceType?: string | null
  targetName?: string | null
  targetType?: string | null
  versions: BootstrapReviewVersion[]
  /** The properties its versions disagree on ({@link CONFIDENCE_PICK} for its confidence). */
  clashing: string[]
  choice: BootstrapReviewChoice | null
}

/** A value history can't hold as it is, stored as text: what it was, and as what. */
export interface BootstrapReviewValue {
  entityId: string
  seq: number
  entityKind: 'node' | 'edge'
  name?: string | null
  entityType?: string | null
  edgeType?: string | null
  source?: string | null
  target?: string | null
  /** Each end's name and type, as the copy wrote it; absent where it holds no item for the end. */
  sourceName?: string | null
  sourceType?: string | null
  targetName?: string | null
  targetType?: string | null
  property: string
  problem: 'nan' | 'infinity' | 'nul' | 'unsupported'
  storedAs: string
}

/** What the copy couldn't keep exactly as the source has it, held before anything goes live:
 *  connections the source holds more than once with different properties (`copies`), values
 *  history can't hold as they are (`values`). `fingerprint` names exactly this list. */
export interface BootstrapReview {
  fingerprint: string
  copies: {
    connections: number
    versions: number
    copies: number
    sample: Array<{ entityId: string; edgeType: string | null; source: string | null;
      target: string | null; sourceName?: string | null; sourceType?: string | null;
      targetName?: string | null; targetType?: string | null; versions: number; copies: number }>
  }
  values: {
    count: number
    items: number
    byProblem: Partial<Record<BootstrapReviewValue['problem'], number>>
    sample: BootstrapReviewValue[]
  }
  decision: {
    copies?: { rule: 'keep_first' | 'merge'; excludeProperties: string[] }
    values?: 'as_text'
    fingerprint: string
    decidedBy: string
    decidedAt: string
  } | null
}

/** A row of the whole duplicate list: `copy` is its rank among its identifier's copies (1 = kept). */
export interface BootstrapDuplicateRow {
  urn: string
  copy: number
  kept: boolean
  label: string | null
  internalId: number
  lastSyncedAt: string | null
}

/** The server would not take a duplicates decision: the list changed since it was shown
 *  (`stale_decision` — review it again), or the job is no longer waiting for one
 *  (`not_awaiting_decision` — someone else decided, or it was restarted). */
export class BootstrapDecisionError extends Error {
  readonly type: 'stale_decision' | 'not_awaiting_decision'
  constructor(type: 'stale_decision' | 'not_awaiting_decision', message?: string) {
    super(message || (type === 'stale_decision'
      ? 'The list of duplicates changed — review it again.'
      : 'This copy is no longer waiting for a decision.'))
    this.name = 'BootstrapDecisionError'
    this.type = type
  }
}

/**
 * "Enable version control" — copy the data source's whole graph into the versioned
 * store. Returns **202 + a jobId**: the copy runs on the versioning worker in
 * resumable windows (a large graph can't be paged into one request), so callers poll
 * {@link getBootstrapStatus}. An already-versioned source returns `alreadyEnabled`.
 */
export function bootstrapGraph(wsId: string, dataSourceId: string, opts?: ActivityOpts): Promise<BootstrapResult> {
  return vfetch<BootstrapResult>(
    `/api/v1/${wsId}/graph/bootstrap?dataSourceId=${encodeURIComponent(dataSourceId)}`,
    withReason({ method: 'POST' }, opts?.reason),
  )
}

/** Live progress of the enablement job (404 → never started). */
export function getBootstrapStatus(wsId: string, dataSourceId: string): Promise<BootstrapJob> {
  return vfetch<BootstrapJob>(
    `/api/v1/${wsId}/graph/bootstrap/status?dataSourceId=${encodeURIComponent(dataSourceId)}`,
  )
}

/** `resume` continues from the last completed window; `restart` re-reads the source. */
export function retryBootstrap(
  wsId: string, dataSourceId: string, mode: 'resume' | 'restart' = 'resume', opts?: ActivityOpts,
): Promise<{ jobId: string; status: BootstrapJobStatus }> {
  return vfetch(
    `/api/v1/${wsId}/graph/bootstrap/retry?dataSourceId=${encodeURIComponent(dataSourceId)}&mode=${mode}`,
    withReason({ method: 'POST' }, opts?.reason),
  )
}

/** What a re-sync committed: `commit_id` null when there was nothing new. */
export interface ResyncResult {
  commit_id: string | null
  applied: number
}

/** Bring what the data source's graph holds and history doesn't into history, as one commit on main
 *  read from the graph itself (`POST /graph/resync`), and clear its {@link ExternalDrift} flag.
 *  Nothing is deleted from history. 409 while the graph doesn't hold all of main yet (catching up,
 *  being rebuilt or moved), on a copy the platform owns, which nothing else writes to, and when the
 *  graph spells a type two ways. */
export function bringIntoHistory(wsId: string, dataSourceId: string, opts?: ActivityOpts): Promise<ResyncResult> {
  return vfetch<ResyncResult>(
    `/api/v1/${wsId}/graph/resync?dataSourceId=${encodeURIComponent(dataSourceId)}`,
    withReason({ method: 'POST' }, opts?.reason),
  )
}

/** Give up: everything the job imported is removed and the source reads as before. */
export function abandonBootstrap(
  wsId: string, dataSourceId: string, opts?: ActivityOpts,
): Promise<{ jobId: string; status: BootstrapJobStatus }> {
  return vfetch(
    `/api/v1/${wsId}/graph/bootstrap/abandon?dataSourceId=${encodeURIComponent(dataSourceId)}`,
    withReason({ method: 'POST' }, opts?.reason),
  )
}

/** A page (≤500 rows) of the whole duplicate list; pass `next` back as `after` (404 → none found). */
export function getBootstrapDuplicates(
  wsId: string, dataSourceId: string, opts: { after?: string | null; limit?: number } = {},
): Promise<{ items: BootstrapDuplicateRow[]; next: string | null }> {
  const q = new URLSearchParams({ dataSourceId })
  if (opts.after) q.set('after', opts.after)
  if (opts.limit) q.set('limit', String(opts.limit))
  return vfetch(`/api/v1/${wsId}/graph/bootstrap/duplicates?${q}`)
}

/** The whole duplicate list as a CSV download (the browser sends the session cookie). */
export function bootstrapDuplicatesCsvUrl(wsId: string, dataSourceId: string): string {
  return `/api/v1/${wsId}/graph/bootstrap/duplicates?${new URLSearchParams({ dataSourceId, format: 'csv' })}`
}

/** Collapse the duplicates and let the copy carry on. `fingerprint` is the list's as it was shown:
 *  if the source has changed since, the server refuses ({@link BootstrapDecisionError}) rather than
 *  apply the decision to a list nobody reviewed. Repeating a recorded decision is harmless. */
export function decideBootstrapDuplicates(
  wsId: string, dataSourceId: string, { fingerprint }: { fingerprint: string }, opts?: ActivityOpts,
): Promise<BootstrapJob> {
  return vfetch<BootstrapJob>(
    `/api/v1/${wsId}/graph/bootstrap/decision?dataSourceId=${encodeURIComponent(dataSourceId)}`,
    withReason(jsonBody({ action: 'collapse', fingerprint }), opts?.reason),
  )
}

/** A page of what the copy held for review — connections (`copies`) or values (`values`) — in id
 *  order; pass `next` back as `after`. `q` narrows to what holds the text. 404 → nothing held. */
export function getBootstrapReview<K extends 'copies' | 'values'>(
  wsId: string, dataSourceId: string,
  opts: { kind: K; after?: string | null; limit?: number; q?: string },
): Promise<{
  items: K extends 'copies' ? BootstrapReviewConnection[] : BootstrapReviewValue[]
  next: string | null
}> {
  const q = new URLSearchParams({ dataSourceId, kind: opts.kind })
  if (opts.after) q.set('after', opts.after)
  if (opts.limit) q.set('limit', String(opts.limit))
  if (opts.q?.trim()) q.set('q', opts.q.trim())
  return vfetch(`/api/v1/${wsId}/graph/bootstrap/review?${q}`)
}

/** Everything held for review of `kind`, as a CSV download (the browser sends the session cookie). */
export function bootstrapReviewCsvUrl(wsId: string, dataSourceId: string, kind: 'copies' | 'values'): string {
  return `/api/v1/${wsId}/graph/bootstrap/review?${new URLSearchParams({ dataSourceId, kind, format: 'csv' })}`
}

/** Save how one held connection is copied (null clears it, back to the review's rule), while the
 *  copy waits on the review. */
export function saveBootstrapReviewChoice(
  wsId: string, dataSourceId: string, entityId: string, choice: BootstrapReviewChoice | null,
): Promise<{ entityId: string; choice: BootstrapReviewChoice | null }> {
  return vfetch(
    `/api/v1/${wsId}/graph/bootstrap/review/choice?dataSourceId=${encodeURIComponent(dataSourceId)}`,
    { method: 'PUT', body: JSON.stringify({ entityId, choice }) },
  )
}

/** Decide the review and let the copy carry on: `copies` is the rule for every held connection
 *  without a choice of its own, `values` stores the values as text. Every kind held must be
 *  decided. `fingerprint` is the review's as it was shown ({@link BootstrapDecisionError} when it
 *  changed). Repeating a recorded decision is harmless. */
export function decideBootstrapReview(
  wsId: string, dataSourceId: string,
  body: { fingerprint: string; copies?: { rule: 'keep_first' | 'merge'; excludeProperties: string[] }; values?: 'as_text' },
  opts?: ActivityOpts,
): Promise<BootstrapJob> {
  return vfetch<BootstrapJob>(
    `/api/v1/${wsId}/graph/bootstrap/review/decision?dataSourceId=${encodeURIComponent(dataSourceId)}`,
    withReason(jsonBody(body), opts?.reason),
  )
}

// ============================================
// Branches / drafts
// ============================================

export type BranchStatusFilter = 'open' | 'publishing' | 'merged' | 'abandoned' | 'all'

/** Whose drafts a list keeps: everyone's the caller may read, their own, those shared with them
 *  (as a member), or the public ones. */
export type BranchScope = 'all' | 'mine' | 'shared' | 'public'

/** Branches on a graph, `main` first, then drafts newest first. Graph-wide (every view — the
 *  Data-Source rollup) by DEFAULT; pass `viewId` to get only that Context View's own branches
 *  (branch-per-view). `status` keeps those statuses; without it the server keeps open and
 *  publishing drafts. The backend also scopes a non-manager to the drafts they may read, so the
 *  switcher lists what the user owns or was invited to — not everyone's private drafts. Reads
 *  every page (`X-Next-Cursor`). */
export async function listBranches(
  wsId: string, graphId: string,
  opts: { viewId?: string | null; status?: BranchStatusFilter[]; scope?: BranchScope; visibility?: DraftLevel } = {},
): Promise<Branch[]> {
  const out: Branch[] = []
  let cursor: string | null = null
  do {
    const q = new URLSearchParams({ limit: '500' })
    if (opts.viewId) q.set('viewId', opts.viewId)
    for (const st of opts.status ?? []) q.append('status', st)
    if (opts.scope) q.set('scope', opts.scope)
    if (opts.visibility) q.set('visibility', opts.visibility)
    if (cursor) q.set('cursor', cursor)
    const res = await vfetchResponse(`${base(wsId)}/graphs/${graphId}/branches?${q}`)
    out.push(...await readJsonLossless<Branch[]>(res))
    cursor = res.headers.get('X-Next-Cursor')
  } while (cursor)
  return out
}

/** Open a draft at `visibility`; left out, its data source's policy decides (409 when the policy
 *  rules the level out). */
export function openDraft(
  wsId: string,
  graphId: string,
  data: { name?: string; originatingViewId?: string; shared?: boolean; visibility?: DraftLevel } = {},
): Promise<{ branchId: string }> {
  return vfetch<{ branchId: string }>(`${base(wsId)}/graphs/${graphId}/branches`, jsonBody(data))
}

/** One branch as the list shows it, with who committed to it. 404 for a draft the caller may not read. */
export function getBranch(wsId: string, graphId: string, branchId: string): Promise<Branch> {
  return vfetch<Branch>(`${base(wsId)}/graphs/${graphId}/branches/${branchId}`)
}

/** Make a draft public or private (its owner or a maintainer). Made private, the writers it loses
 *  have what they staged saved first under their names; {@link StagedChangesUnsavedError} when
 *  some of it clashes with the draft (the level stays). */
export function setDraftLevel(
  wsId: string, graphId: string, branchId: string, visibility: DraftLevel,
): Promise<Branch> {
  return vfetch<Branch>(`${base(wsId)}/graphs/${graphId}/branches/${branchId}/visibility`, jsonBody({ visibility }))
}

export interface DraftLevelImpact {
  visibility: DraftLevel
  /** Who the change takes write access from and has edits staged: saved under their names first. */
  saved: Array<{ actor: string; changes: number }>
  userNames?: Record<string, string>
}

/** What making the draft `visibility` would do, before doing it. */
export function getDraftLevelImpact(
  wsId: string, graphId: string, branchId: string, visibility: DraftLevel,
): Promise<DraftLevelImpact> {
  return vfetch<DraftLevelImpact>(
    `${base(wsId)}/graphs/${graphId}/branches/${branchId}/visibility-impact?visibility=${visibility}`)
}

/** Hand a draft to `to`: its owner, at any time; a workspace admin, once its owner left. The previous
 *  owner stays on as a maintainer unless `keepPrevious` is false. */
export function transferDraft(
  wsId: string, graphId: string, branchId: string, data: { to: string; keepPrevious?: boolean },
): Promise<Branch> {
  return vfetch<Branch>(`${base(wsId)}/graphs/${graphId}/branches/${branchId}/transfer`, jsonBody(data))
}

/** An open draft whose owner left the workspace, as an admin sees it: never what it holds. */
export interface OwnerLeftDraft {
  graphId: string
  branchId: string
  dataSourceId?: string | null
  name?: string | null
  owner: string
  visibility: DraftLevel
  status: string
  updatedAt: string
  userNames?: Record<string, string>
}

/** The workspace's open drafts whose owner left, latest changed first (workspace admins). */
export function listDraftsWhoseOwnerLeft(wsId: string): Promise<OwnerLeftDraft[]> {
  return vfetch<OwnerLeftDraft[]>(`${base(wsId)}/drafts/owner-left`)
}

// ============================================
// Drafts and reviews policy
// ============================================

export type DraftLevels = 'any' | 'public_only' | 'private_only'

/** One level's own settings: null where it sets nothing (the next level's hold). */
export interface DraftsPolicySettings {
  defaultVisibility: DraftLevel | null
  levels: DraftLevels | null
  selfApproval: boolean | null
  selfMerge: boolean | null
  /** How many approvals a review needs: 0, everyone asked; N, any N that still stand. */
  requiredApprovals: number | null
  /** Whether open threads hold a review's merge until they are resolved. */
  threadsHold: boolean | null
}

/** What holds, with the level each field came from (`data_source`, `workspace` or `default`). */
export interface EffectiveDraftsPolicy {
  defaultVisibility: DraftLevel
  levels: DraftLevels
  selfApproval: boolean
  selfMerge: boolean
  requiredApprovals: number
  threadsHold: boolean
  sources: Partial<Record<keyof DraftsPolicySettings, 'data_source' | 'workspace' | 'default'>>
}

export interface DataSourceDraftsPolicy {
  overrides: DraftsPolicySettings
  workspace: DraftsPolicySettings
  effective: EffectiveDraftsPolicy
}

export function getDataSourceDraftsPolicy(wsId: string, dataSourceId: string): Promise<DataSourceDraftsPolicy> {
  return vfetch<DataSourceDraftsPolicy>(`${base(wsId)}/data-sources/${encodeURIComponent(dataSourceId)}/drafts-policy`)
}

/** Pull the latest main into a draft ("update branch"). Returns `{clean, conflicts, ...}`; on
 *  `clean: false` resolve the conflicts and resubmit with `resolutions`. */
export function rebaseDraft(
  wsId: string,
  graphId: string,
  branchId: string,
  data: { resolutions?: ResolutionMap } = {},
): Promise<RebaseResponse> {
  return vfetch<RebaseResponse>(
    `${base(wsId)}/graphs/${graphId}/branches/${branchId}/rebase`,
    jsonBody(data),
  )
}

/** Projection freshness for `main` — cheap (no state materialised); drives the "refreshing…" badge. */
export function getWatermark(wsId: string, graphId: string): Promise<Watermark> {
  return vfetch<Watermark>(`${base(wsId)}/graphs/${graphId}/watermark`)
}

export interface BranchFreshness {
  behind: boolean
  behindBy: number
  /** Of those commits, how many people made. Only they make pulling a must before publishing:
   *  automation that touched none of the draft's entities is published past. */
  behindByPeople?: number
  pullRequired?: boolean
  /** Why it must pull (null: it publishes as it is, even behind). */
  pullReason?: PullReason | null
  mainHeadCommitSeq: number
  baseCommitSeq: number
  /** The draft's own status — how a client learns it was published or discarded. */
  status: string
  /** The draft's own latest commit: sent back as `sinceSeq` on the next poll. */
  headCommitSeq?: number
  visibility?: DraftLevel | null
  /** What the caller may do with it now — a write lost to a change of level shows here. */
  access?: BranchAccess | null
  /** With `sinceSeq`: what others committed to it since, and who (most commits first). */
  savedSince?: { commits: number; changes: number; by: string[]; capped: boolean } | null
  userNames?: Record<string, string>
  /** Where the canvas reads the draft from: laid over published, or past the cutoff, Postgres. */
  readsFrom?: 'overlay' | 'postgres' | null
}

/** Live "is this draft behind main?" — O(1), safe to poll while editing so a branch owner learns a
 *  teammate published RIGHT AWAY (not at merge). With `sinceSeq` (the `headCommitSeq` of the last
 *  poll), also what others saved into it since. 404 once the caller may no longer read it. */
export function getBranchFreshness(
  wsId: string, graphId: string, branchId: string, sinceSeq?: number | null,
): Promise<BranchFreshness> {
  const q = sinceSeq != null ? `?sinceSeq=${sinceSeq}` : ''
  return vfetch<BranchFreshness>(`${base(wsId)}/graphs/${graphId}/branches/${branchId}/freshness${q}`)
}

/** A graph's direct forks, newest first, those in the trash included. */
export function listForks(wsId: string, graphId: string): Promise<ForkSummary[]> {
  return vfetch<ForkSummary[]>(`${base(wsId)}/graphs/${graphId}/forks`)
}

/** Fork a graph: a graph of its own and a data source labelled "<this one's label> · <name>" (left
 *  blank, the server names it). 409 {@link ForkRefusedError} at the fork cap,
 *  {@link GraphNotWritableError} while editing is paused; 403 `feature_disabled` while forks are off. */
export function createFork(wsId: string, graphId: string, data: { name?: string } = {}): Promise<ForkCreated> {
  const name = data.name?.trim()
  return vfetch<ForkCreated>(`${base(wsId)}/graphs/${graphId}/forks`, jsonBody(name ? { name } : {}))
}

/** Move a fork to the trash, restorable until its purge is queued. 409 {@link ForkRefusedError}
 *  while it has forks of its own, or {@link PullRequestExistsError} while its PR is open. */
export function deleteFork(wsId: string, graphId: string, opts?: ActivityOpts): Promise<void> {
  return vfetch<void>(`${base(wsId)}/graphs/${graphId}`, withReason({ method: 'DELETE' }, opts?.reason))
}

/** Bring a trashed fork back; a live one is left as it is. 409 {@link ForkRefusedError} once its
 *  purge is queued, while its parent is in the trash, or at the parent's fork cap. */
export function restoreFork(wsId: string, graphId: string, opts?: ActivityOpts): Promise<void> {
  return vfetch<void>(`${base(wsId)}/graphs/${graphId}/restore`, withReason({ method: 'POST' }, opts?.reason))
}

/** Rebuild the fast read layer from the source of truth (full background replay). 409 when the graph
 *  has no fast-read-layer target. Idempotent — a rebuild already in flight returns `started:false`. */
export function rebuildProjection(wsId: string, graphId: string): Promise<RebuildResponse> {
  return vfetch<RebuildResponse>(`${base(wsId)}/graphs/${graphId}/projection/rebuild`, jsonBody({}))
}

/** Compare the fast read layer against the source of truth and report any drift. `deep` also
 *  field-compares every cached node (slower). 409 when a reconcile is already running for the graph. */
export function reconcileProjection(
  wsId: string,
  graphId: string,
  opts: { deep?: boolean } = {},
): Promise<DriftReport> {
  // Deep reconcile is a request-scoped full-graph scan — match the
  // backend's 120s versioning tier so the FE's 30s default doesn't
  // abort a legitimately long-running drift report first.
  return vfetch<DriftReport>(`${base(wsId)}/graphs/${graphId}/projection/reconcile`, {
    ...jsonBody({ deep: !!opts.deep }),
    timeoutMs: 120_000,
  })
}

export function abandonDraft(wsId: string, graphId: string, branchId: string): Promise<Branch> {
  return vfetch<Branch>(`${base(wsId)}/graphs/${graphId}/branches/${branchId}/abandon`, jsonBody({}))
}

/** Edit a draft's name / description. PATCH: omitted fields are untouched; pass `''` to clear one.
 *  Its level changes through {@link setDraftLevel}. */
export function updateBranch(
  wsId: string,
  graphId: string,
  branchId: string,
  data: { name?: string; description?: string },
): Promise<Branch> {
  return vfetch<Branch>(`${base(wsId)}/graphs/${graphId}/branches/${branchId}`, {
    method: 'PATCH',
    body: JSON.stringify(data),
  })
}

export type DraftRole = 'viewer' | 'editor' | 'maintainer'

export interface BranchMember {
  subjectType: 'user' | 'group'
  subjectId: string
  role: DraftRole
  /** The user's or group's display name; null when it no longer resolves. */
  name?: string | null
}

export interface BranchMembersResponse {
  /** Empty for a private draft. */
  members: BranchMember[]
  /** The caller's own role on the draft; null when they hold none. */
  myRole: 'owner' | DraftRole | null
}

export function listBranchMembers(wsId: string, graphId: string, branchId: string): Promise<BranchMembersResponse> {
  return vfetch<BranchMembersResponse>(`${base(wsId)}/graphs/${graphId}/branches/${branchId}/members`)
}

/** Add a member, or change an existing member's role. The first member makes a private draft shared. */
export function addBranchMember(
  wsId: string,
  graphId: string,
  branchId: string,
  data: { subjectType: 'user' | 'group'; subjectId: string; role: DraftRole },
): Promise<BranchMember> {
  return vfetch<BranchMember>(`${base(wsId)}/graphs/${graphId}/branches/${branchId}/members`, jsonBody(data))
}

export function removeBranchMember(
  wsId: string, graphId: string, branchId: string, subjectType: 'user' | 'group', subjectId: string,
): Promise<{ removed: boolean }> {
  return vfetch<{ removed: boolean }>(
    `${base(wsId)}/graphs/${graphId}/branches/${branchId}/members/${subjectType}/${encodeURIComponent(subjectId)}`,
    { method: 'DELETE' },
  )
}

// ============================================
// Draft edits — stage + commit (one logical "save")
// ============================================

export function stageChanges(
  wsId: string,
  graphId: string,
  branchId: string,
  ops: StageOp[],
): Promise<StageResponse> {
  return vfetch<StageResponse>(
    `${base(wsId)}/graphs/${graphId}/branches/${branchId}/changes`,
    jsonBody({ ops }),
  )
}

export function commitDraft(
  wsId: string,
  graphId: string,
  branchId: string,
  data: { message?: string; resolutions?: ResolutionMap } = {},
): Promise<CheckpointResponse> {
  return vfetch<CheckpointResponse>(
    `${base(wsId)}/graphs/${graphId}/branches/${branchId}/commit`,
    jsonBody(data),
  )
}

/** One typed canvas edit for the atomic `/graph/changes` save. `update` payloads are
 *  partial — the server merges them onto current state. */
export interface GraphChangeOp {
  /** `move` (node only): `payload = { parentEntityId | null, edgeType }` — the server replaces
   *  whatever parent link the node has; `ref` names the client's pending link. */
  op: 'create' | 'update' | 'delete' | 'move'
  kind: 'node' | 'edge'
  id?: string
  ref?: string
  payload?: Record<string, unknown> | null
  /** `update` only: property names to REMOVE. An update merges `payload.properties` key by key,
   *  so a property left out is kept — naming it here is the only way to delete one. */
  unsetProperties?: string[]
  /** Optimistic-concurrency token: the `version` (content hash) the entity was read at. On an
   *  update the server 3-way merges against it so a concurrent same-field edit conflicts instead
   *  of silently overwriting. Omit ⇒ plain patch (no OCC). */
  baseVersion?: string
}

export interface GraphChangesResult {
  commitId?: string | null
  assigned: Record<string, string>
  /** Every entity the save addressed, as it is now — refresh copies and tokens from these. */
  entities?: Record<string, EntityView>
  /** The save touched more entities than it answers for; re-read the rest. */
  entitiesTruncated?: boolean
  /** The version token of EVERY entity the save wrote — past the `entities` cap too — keyed as
   *  `entities` is: a node by the name the save sent (its urn), an edge by the id it was written
   *  under (`edge:X` for an edge the canvas calls `X`). */
  versions?: Record<string, string | null>
}

/**
 * The unified draft-save path: apply a batch of canvas edits to a draft as ONE atomic,
 * server-merged commit (create/update/delete, nodes + edges). On the *graph* route
 * because it edits graph entities; `update` ops send only changed fields.
 * `idempotencyKey`: a retry sent with the first attempt's key gets that attempt's result back
 * instead of applying the batch twice.
 */
export function applyGraphChanges(
  wsId: string,
  dataSourceId: string,
  branchId: string,
  ops: GraphChangeOp[],
  message?: string,
  idempotencyKey?: string,
): Promise<GraphChangesResult> {
  const qs = `dataSourceId=${encodeURIComponent(dataSourceId)}&branchId=${encodeURIComponent(branchId)}`
  return vfetch<GraphChangesResult>(`/api/v1/${wsId}/graph/changes?${qs}`, {
    method: 'POST',
    body: JSON.stringify({ ops, message }),
    headers: idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : undefined,
    // Outlasts the 120s /graph tier, so the server's answer always lands.
    timeoutMs: 150_000,
  })
}

/** Past this many ops a save goes in parts (``saveGraphChangesInParts``): one request of them would
 *  outlast the request timeout, or the request size limit. */
export const SAVE_IN_PARTS_ABOVE = 20_000

/** How far a save sent in parts has got. */
export type SaveProgress =
  | { phase: 'preparing' }
  | { phase: 'uploading'; sent: number; total: number }
  | { phase: 'saving' }

interface SaveJob {
  jobId: string
  status: 'pending' | 'running' | 'completed' | 'failed' | 'cancelled'
  phase?: string | null
  error?: { status: number; detail: RefusalDetail } | null
  result?: GraphChangesResult | null
}

/**
 * ``applyGraphChanges`` for a batch too large for one request: its ops go up as NDJSON in parts
 * (resumable — the same key picks the upload up after a failure or a reload), then the server writes
 * them as ONE commit in a job, followed here until it ends. Same answer, same refusals (typed as a
 * one-request save's), and the same Idempotency-Key: a save tried in one request first lands once.
 */
export async function saveGraphChangesInParts(
  wsId: string,
  graphId: string,
  branchId: string,
  ops: GraphChangeOp[],
  message: string | undefined,
  idempotencyKey: string,
  onProgress?: (p: SaveProgress) => void,
): Promise<GraphChangesResult> {
  onProgress?.({ phase: 'preparing' })
  const file = new File(ops.map((op) => `${JSON.stringify(op)}\n`), 'save.ndjson',
    { type: 'application/x-ndjson', lastModified: 0 })
  const uploadKey = `save-upload:${idempotencyKey}`
  const upload = await sendNdjsonInParts(wsId, graphId, file, {
    key: uploadKey, onProgress: (sent, total) => onProgress?.({ phase: 'uploading', sent, total }),
  })
  onProgress?.({ phase: 'saving' })
  let job = await vfetch<SaveJob>(`${base(wsId)}/graphs/${graphId}/branches/${branchId}/saves`, {
    method: 'POST',
    body: JSON.stringify({ uploadId: upload.uploadId, message }),
    headers: { 'Idempotency-Key': idempotencyKey },
  })
  // Followed until it ends; a poll that fails (a blip) is asked again, a few times.
  for (let delay = 500, misses = 0; job.status === 'pending' || job.status === 'running';) {
    await new Promise((r) => setTimeout(r, delay))
    try {
      job = await vfetch<SaveJob>(`${base(wsId)}/graphs/${graphId}/save-jobs/${job.jobId}`)
      delay = Math.min(delay * 1.5, 3000)
      misses = 0
    } catch (e) {
      if (++misses >= 5) throw e
    }
  }
  remember(uploadKey, null)
  if (job.status === 'completed' && job.result) return job.result
  throw versioningError(job.error?.status ?? 500, job.error?.detail ?? 'The save did not finish. Save again.',
    'The save did not finish. Save again.')
}

// ============================================
// Bulk property changes — one operation on every entity a target reaches, applied to a draft by a
// job on the server (a window of entities per commit), followed here until it ends.
// ============================================

export type PropertyOpKind = 'set' | 'fillEmpty' | 'remove' | 'rename' | 'copy'
  | 'replace' | 'normalize' | 'mapValues' | 'convert'

/** A kind a value is stored as, as the property catalog names it. */
export type ValueKind = 'Integer' | 'Float' | 'String' | 'Boolean'

/** One value a merge turns into another — each with the kind it is stored as (JSON writes the
 *  decimal 1.0 as 1, so the kind says which one is meant). */
export interface ValueMapping {
  from: unknown
  fromKind?: ValueKind
  to: unknown
  toKind?: ValueKind
}

export interface PropertyJobOp {
  /** `undo`: it puts back what another change (`sourceJobId`, named `sourceLabel`) wrote. */
  kind: PropertyOpKind | 'undo'
  key: string
  /** The new name — rename and copy. */
  to?: string
  /** The value — set and fill. */
  value?: unknown
  /** Where an entity already holds `to`: leave it (`skip`) or replace its value. */
  onConflict?: 'skip' | 'overwrite'
  /** Replace: the text to find (in any case unless `matchCase`; the whole value with `wholeValue`). */
  find?: string
  replaceWith?: string
  matchCase?: boolean
  wholeValue?: boolean
  /** Normalize: trim, collapse runs of spaces, one case; in lists, each value once. */
  trim?: boolean
  collapseSpaces?: boolean
  case?: 'lower' | 'upper' | 'title' | null
  dedupeList?: boolean
  /** Merge values: each value named becomes its `to` (at most 1,000). */
  map?: ValueMapping[]
  /** Convert: the kind every value is stored as; one that won't convert is left (`skip`) or removed. */
  toKind?: ValueKind
  onFail?: 'skip' | 'remove'
  /** Undo: the change it undoes, and what that one did. */
  sourceJobId?: string
  sourceLabel?: string
}

/** Which entities: named ones, or every entity criteria match — in the view, or the whole data source.
 *  Relationships: named ones (`edgeIds`: an edge's own id, or `source|TYPE|target`), or every one a
 *  Connections search (an `edges` predicate) matches. */
export type PropertyJobTarget =
  | { ids: string[] }
  | { edgeIds: string[] }
  | { viewId: string; predicate: Predicate; scopeMode: 'view' | 'data_source' }

export interface PropertyJobSummary {
  changed: number
  unchanged: number
  /** Not in the draft. */
  missing: number
  deletedInDraft: number
  /** A rename or copy onto a name an entity already held, left alone. */
  conflicts: number
  /** A convert's values that weren't of the kind asked for — left as they were, or removed. */
  unconvertible: number
  /** A search target's matches the draft has changed so the search no longer matches them, left alone. */
  noLongerMatches?: number
  /** An undo's entities changed again since the change it undoes, left as they are. */
  changedSince?: number
  /** Every target not written as asked — by reason: `missing`, `deleted_in_draft`, `conflict`,
   *  `unconvertible`, `no_longer_matches`, `changed_since` and `write_refused` (the write gate turned
   *  it away). Its rows download as a CSV. */
  refused: { count: number; byReason: Record<string, number>; examples: Array<Record<string, unknown>> }
  commits: number
  firstCommitId?: string | null
  lastCommitId?: string | null
  cancelled?: boolean
  /** The publish that took what it changed to Published (and lists it in its audit). */
  publishedCommitId?: string | null
  /** Reviews merged in part that took some of what it changed to Published. */
  landedCommitIds?: string[]
  /** A search target: whether its matches were checked again on the draft's values; `note` says why
   *  not, and why the entities new or changed in the draft weren't searched there when they weren't. */
  recheck?: { exact: boolean; note: string | null }
  /** The undo that put back what it wrote. */
  undoneBy?: string | null
}

export interface PropertyJob {
  jobId: string
  status: 'pending' | 'running' | 'completed' | 'failed' | 'cancelled'
  phase?: string | null
  /** 0–1. */
  progress?: number | null
  processed?: number | null
  total?: number | null
  error?: string | { code?: string; message?: string } | null
  summary?: Partial<PropertyJobSummary> | null
  op?: PropertyJobOp
  /** What it was started on: named ones (how many), or a search's matches. */
  target?: { kind: 'ids'; count?: number } | { kind: 'predicate'; scopeMode?: string } | null
  /** `edge`: it edits relationships. */
  entityKind?: 'node' | 'edge'
  branchId?: string
  createdAt?: string
}

export interface PropertyNameBudget {
  registered: number | null
  nativeBudget: number | null
  ceiling: number
  isNew: boolean | null
  /** `raw`: past the native budget, kept as raw JSON (not searchable by value). */
  verdict: 'ok' | 'raw' | 'refused'
}

export interface PropertyJobPreview {
  refusal: { code: string; message: string } | null
  nameBudget: PropertyNameBudget | null
  activeJobId: string | null
  /** Exact, read from the draft — for a target of named entities only: what they hold, how many
   *  the change would change, how many hold a value a convert can't convert, and `derived`: the
   *  roll-ups among named relationships, which are never edited. */
  counts: {
    matched: number; haveKey: number; haveTo: number | null; missing: number
    wouldChange?: number; unconvertible?: number | null; derived?: number
  } | null
  /** What it would leave that publishing the draft refuses (the entity types' fields) — said,
   *  never a refusal: the change applies all the same. */
  warnings?: PropertyJobWarning[]
}

/** One thing a bulk change would leave that a publish refuses, per entity type defining the key. */
export interface PropertyJobWarning {
  code: 'field_type' | 'field_not_allowed' | 'field_required' | 'field_checked'
  entityType: string
  field: string
  message: string
}

const propertyJobs = (wsId: string, graphId: string) => `${base(wsId)}/graphs/${graphId}/property-jobs`

/** What applying `op` to `target` on the draft would meet, before it is applied. */
export function previewPropertyJob(
  wsId: string, graphId: string, branchId: string, op: PropertyJobOp, target: PropertyJobTarget, signal?: AbortSignal,
): Promise<PropertyJobPreview> {
  return vfetch<PropertyJobPreview>(`${base(wsId)}/graphs/${graphId}/branches/${branchId}/property-jobs/preview`, {
    method: 'POST', body: JSON.stringify({ op, target }), signal,
  })
}

/** One entity a change reaches, before and after it, as the job would write it. A value is left out
 *  (`undefined`) where the key holds none. */
export interface PropertyJobSampleRow {
  /** Its entity id — or, for an id that names nothing in the draft, that id. */
  id: string
  urn?: string | null
  /** An entity's name; a relationship's ends, by their names. */
  name: string
  /** Its entity type, or a relationship's type; null for one not in the draft. */
  type: string | null
  /** What its key holds now. */
  before?: unknown
  /** A rename or a copy: what the new key holds now. */
  to?: unknown
  /** What the key the change writes holds after it — the new key, for a rename or a copy. */
  after?: unknown
  outcome: 'change' | 'unchanged' | 'skip'
  /** Why it is left as it is: the new key held already, a value that won't convert, a search's
   *  match the draft changed out of it, not in the draft, or a roll-up. */
  reason?: 'conflict' | 'unconvertible' | 'no_longer_matches' | 'missing' | 'derived'
}

/** A few of the entities a change reaches — its first ids, or a search's first page — and whether
 *  it reaches more. */
export interface PropertyJobSample {
  rows: PropertyJobSampleRow[]
  truncated: boolean
}

/** A few of the entities applying `op` to `target` on the draft reaches, each before and after it,
 *  nothing written. Asked apart from the preview, so the check never waits on it. */
export function previewPropertyJobSample(
  wsId: string, graphId: string, branchId: string, op: PropertyJobOp, target: PropertyJobTarget, signal?: AbortSignal,
): Promise<PropertyJobSample> {
  return vfetch<PropertyJobSample>(`${base(wsId)}/graphs/${graphId}/branches/${branchId}/property-jobs/preview/sample`, {
    method: 'POST', body: JSON.stringify({ op, target }), signal,
  })
}

/** The values a property holds on the relationships a change reaches, read on the draft — what a
 *  clean-up previews for relationships, which no catalog counts: its first 400 named ones, or a
 *  Connections search's first page of them. */
export interface PropertyJobValues {
  /** As a catalog lists a property — by relationship type — or null when none of them holds it. */
  property: SearchCatalogProperty | null
  /** How many relationships were read (never a roll-up). */
  read: number
  /** It reaches more than were read. */
  truncated: boolean
}

/** The values `key` holds on the relationships `target` names or matches, read on the draft. */
export function previewPropertyJobValues(
  wsId: string, graphId: string, branchId: string, key: string, target: PropertyJobTarget, signal?: AbortSignal,
): Promise<PropertyJobValues> {
  return vfetch<PropertyJobValues>(`${base(wsId)}/graphs/${graphId}/branches/${branchId}/property-jobs/preview/values`, {
    method: 'POST', body: JSON.stringify({ key, target }), signal,
  })
}

/** Start applying `op` to `target` on the draft. The same key answers with the same job, so a
 *  retried request never applies it twice. */
export function createPropertyJob(
  wsId: string, graphId: string, branchId: string, op: PropertyJobOp, target: PropertyJobTarget,
  idempotencyKey: string, message?: string,
): Promise<PropertyJob> {
  return vfetch<PropertyJob>(`${base(wsId)}/graphs/${graphId}/branches/${branchId}/property-jobs`, {
    method: 'POST', body: JSON.stringify({ op, target, ...(message ? { message } : {}) }),
    headers: { 'Idempotency-Key': idempotencyKey },
  })
}

export function getPropertyJob(wsId: string, graphId: string, jobId: string, signal?: AbortSignal): Promise<PropertyJob> {
  return vfetch<PropertyJob>(`${propertyJobs(wsId, graphId)}/${jobId}`, { signal })
}

/** Stop it at its next window. What it already applied stays on the draft. */
export function cancelPropertyJob(wsId: string, graphId: string, jobId: string): Promise<PropertyJob> {
  return vfetch<PropertyJob>(`${propertyJobs(wsId, graphId)}/${jobId}/cancel`, { method: 'POST' })
}

/** Undo a change that has ended: what it wrote is put back on the draft by another change, returned
 *  to follow. The same key answers with the same undo. Refused as a {@link JobActiveError}, a
 *  {@link BranchClosedError} or a {@link PropertyJobUndoRefusedError}. */
export function undoPropertyJob(wsId: string, graphId: string, jobId: string, idempotencyKey: string): Promise<PropertyJob> {
  return vfetch<PropertyJob>(`${propertyJobs(wsId, graphId)}/${jobId}/undo`, {
    method: 'POST', headers: { 'Idempotency-Key': idempotencyKey },
  })
}

/** The entities it could not change, and why — a CSV to download. */
export const refusedPropertyJobUrl = (wsId: string, graphId: string, jobId: string) =>
  `${propertyJobs(wsId, graphId)}/${jobId}/refused?format=csv`

/** A relationship to read: its id — and, for one the canvas names by another id, its ends and type. */
export interface EdgeReadRef { id: string; source?: string; target?: string; edgeType?: string }

/** A relationship as the line being read has it, with the token an edit of it is sent with. */
export interface EdgeRecord {
  /** The ref's id, as asked. */
  id: string
  /** The versioned entity id — what an edit addresses. */
  entityId: string
  version: string | null
  edgeType: string
  sourceEntityId: string
  targetEntityId: string
  confidence?: number | null
  properties: Record<string, unknown>
}

export interface EdgeReadResult {
  edges: EdgeRecord[]
  /** Refs whose relationship this draft deleted. */
  deleted: string[]
  /** Refs that name no relationship here. */
  missing: string[]
}

/** The most relationships one read names. */
export const EDGE_READ_MAX = 1000

/** Several relationships at once, as main — or the open draft — has them (`POST …/edges/read`). */
export function readEdges(
  wsId: string, graphId: string, branchId: string | null | undefined, refs: EdgeReadRef[], signal?: AbortSignal,
): Promise<EdgeReadResult> {
  const qs = branchId ? `?branchId=${encodeURIComponent(branchId)}` : ''
  return vfetch<EdgeReadResult>(`${base(wsId)}/graphs/${graphId}/edges/read${qs}`, {
    method: 'POST', body: JSON.stringify({ refs }), signal,
  })
}

/** Follow a job until it ends — through blips, and paused while the tab is hidden. */
export function followPropertyJob(
  wsId: string, graphId: string, jobId: string, onTick: (job: PropertyJob) => void, signal?: AbortSignal,
): Promise<PropertyJob> {
  return pollJob(() => getPropertyJob(wsId, graphId, jobId, signal), { onTick, signal })
}

/**
 * Stage a batch of ops and fold them into one commit — the staged-changes "Save".
 * Returns the `assigned` temp-id→real-id map (from staging) and the new commit id.
 */
export async function saveDraft(
  wsId: string,
  graphId: string,
  branchId: string,
  ops: StageOp[],
  message?: string,
): Promise<{ assigned: Record<string, string>; commitId?: string | null }> {
  const staged = await stageChanges(wsId, graphId, branchId, ops)
  const committed = await commitDraft(wsId, graphId, branchId, { message })
  return { assigned: staged.assigned, commitId: committed.commitId }
}

// ============================================
// Reads / audit
// ============================================

export function getBranchState(
  wsId: string,
  graphId: string,
  branchId: string,
  asOfSeq?: number,
): Promise<StateResponse> {
  const qs = asOfSeq != null ? `?asOfSeq=${asOfSeq}` : ''
  return vfetch<StateResponse>(`${base(wsId)}/graphs/${graphId}/branches/${branchId}/state${qs}`)
}

export function getCommitState(wsId: string, graphId: string, commitId: string): Promise<StateResponse> {
  return vfetch<StateResponse>(`${base(wsId)}/graphs/${graphId}/commits/${commitId}/state`)
}

export function getCommitLog(
  wsId: string,
  graphId: string,
  params: {
    branchId?: string; originatingViewId?: string; publishedOnly?: boolean
    limit?: number; offset?: number
    /** Only commits older than this `commit_seq` — the previous page's `nextBefore`. */
    before?: number
    /** Only people's commits, or only automation's. */
    origin?: CommitOrigin | null
  } = {},
): Promise<CommitLogResponse> {
  const sp = new URLSearchParams()
  if (params.branchId) sp.set('branchId', params.branchId)
  if (params.origin) sp.set('origin', params.origin)
  if (params.originatingViewId) sp.set('originatingViewId', params.originatingViewId)
  if (params.publishedOnly) sp.set('publishedOnly', 'true')
  if (params.limit != null) sp.set('limit', String(params.limit))
  if (params.offset != null) sp.set('offset', String(params.offset))
  if (params.before != null) sp.set('before', String(params.before))
  const qs = sp.toString()
  return vfetch<CommitLogResponse>(`${base(wsId)}/graphs/${graphId}/commits${qs ? `?${qs}` : ''}`)
}

/** The raw draft commits squashed into a publish/merge commit — the "merged N commits"
 *  drill-down. Empty for a non-squash commit. */
export function getSquashedCommits(
  wsId: string,
  graphId: string,
  commitId: string,
  params: { limit?: number; offset?: number } = {},
): Promise<CommitLogResponse> {
  const sp = new URLSearchParams()
  if (params.limit != null) sp.set('limit', String(params.limit))
  if (params.offset != null) sp.set('offset', String(params.offset))
  const qs = sp.toString()
  return vfetch<CommitLogResponse>(
    `${base(wsId)}/graphs/${graphId}/commits/${commitId}/squashed${qs ? `?${qs}` : ''}`,
  )
}

/** One page of an entity's revisions, newest first: `main`'s and the viewed draft's own. */
export function getEntityHistoryPage(
  wsId: string,
  graphId: string,
  entityId: string,
  params: { branchId?: string | null; scope?: HistoryScope; limit?: number; before?: string | null; kind?: 'node' | 'edge' } = {},
): Promise<EntityHistoryResponse> {
  const sp = new URLSearchParams()
  if (params.branchId) sp.set('branchId', params.branchId)
  if (params.scope && params.scope !== 'all') sp.set('scope', params.scope)
  if (params.limit != null) sp.set('limit', String(params.limit))
  if (params.before) sp.set('before', params.before)
  if (params.kind) sp.set('kind', params.kind)
  const qs = sp.toString()
  return vfetch<EntityHistoryResponse>(
    `${base(wsId)}/graphs/${graphId}/entities/${encodeURIComponent(entityId)}/history${qs ? `?${qs}` : ''}`,
  )
}

/** One revision of an entity, with the entity as that revision left it. */
export interface EntityRevisionValue {
  id: string
  commit_id: string
  commit_seq: number
  branch_id: string
  op: 'create' | 'update' | 'delete'
  actor?: string | null
  change_reason?: string | null
  created_at: string
  commit_kind?: string | null
  commit_message?: string | null
  on_draft: boolean
  /** The entity as it was (a deletion's: `deleted`). */
  value?: EntityView | null
  /** A deletion's: the entity just before it was deleted, when on record. */
  last_value?: EntityView | null
  userNames?: Record<string, string>
}

/** One revision of an entity — a history row, by its `id` — with the entity as it left it. */
export function getEntityRevision(
  wsId: string,
  graphId: string,
  entityId: string,
  versionId: string,
  params: { branchId?: string | null; kind?: 'node' | 'edge' } = {},
): Promise<EntityRevisionValue> {
  const sp = new URLSearchParams()
  if (params.branchId) sp.set('branchId', params.branchId)
  if (params.kind) sp.set('kind', params.kind)
  const qs = sp.toString()
  return vfetch<EntityRevisionValue>(
    `${base(wsId)}/graphs/${graphId}/entities/${encodeURIComponent(entityId)}/revisions/${encodeURIComponent(versionId)}${qs ? `?${qs}` : ''}`,
  )
}

/** Who created an entity and who last changed it, as the line being read has it. */
export function getEntitySummary(
  wsId: string,
  graphId: string,
  entityId: string,
  params: { branchId?: string | null; kind?: 'node' | 'edge'; includeValue?: boolean } = {},
): Promise<EntitySummary> {
  const sp = new URLSearchParams()
  if (params.branchId) sp.set('branchId', params.branchId)
  if (params.kind) sp.set('kind', params.kind)
  if (params.includeValue) sp.set('include', 'value')
  const qs = sp.toString()
  return vfetch<EntitySummary>(
    `${base(wsId)}/graphs/${graphId}/entities/${encodeURIComponent(entityId)}/summary${qs ? `?${qs}` : ''}`,
  )
}

export function getDiff(
  wsId: string,
  graphId: string,
  branchId: string,
  fromSeq: number,
  toSeq: number,
): Promise<DiffResponse> {
  return vfetch<DiffResponse>(
    `${base(wsId)}/graphs/${graphId}/branches/${branchId}/diff?fromSeq=${fromSeq}&toSeq=${toSeq}`,
  )
}

/** UI-shaped diff of a draft vs its base (whole payloads + before/after). */
/** `slim`: a modified entity by id and kind alone, without its before/after payloads — enough to
 *  count a draft's changes and ring its nodes, at any draft size. */
export function getDiffVsMain(
  wsId: string, graphId: string, branchId: string, { slim = false }: { slim?: boolean } = {},
): Promise<DiffVsMainResponse> {
  const q = slim ? '?payloads=changes' : ''
  return vfetch<DiffVsMainResponse>(`${base(wsId)}/graphs/${graphId}/branches/${branchId}/diff-vs-main${q}`)
}

// ============================================
// Hierarchical (containment-tree) diff — lazy, capped, business-friendly
// ============================================

/** What a draft changes in views, beside its graph changes. They go live when the draft does. */
export interface BranchViewChange {
  viewId: string
  workspaceId: string
  name: string
  /** `create`: a view that exists only in the draft (an import waiting to go live); `update`: an
   *  import staged for a view here; `layout`: layer edits made in the draft. */
  change: 'create' | 'update' | 'layout'
  origin: { environment?: string | null; version?: number | null; name?: string | null } | null
  matchRate: number | null
  stagedBy?: string | null
  stagedByName?: string | null
  stagedAt?: string | null
  /** create: its headline counts, and who it goes live for. */
  stats?: { layers?: number; assignments?: number }
  goesLiveAs?: 'private' | 'workspace'
  /** update / layout: what it changes. */
  diff?: ViewDefinitionDiff
}

export interface BranchViewChanges {
  branchId: string
  views: BranchViewChange[]
  /** Changes to views the caller can't read: counted, never shown. */
  hidden: number
}

export function getBranchViewChanges(wsId: string, graphId: string, branchId: string): Promise<BranchViewChanges> {
  return vfetch<BranchViewChanges>(`${base(wsId)}/graphs/${graphId}/branches/${branchId}/view-changes`)
}

/** Top-level groups of a draft's changes as a containment tree (canvas Changes panel). */
export function getBranchDiffSummary(
  wsId: string, graphId: string, branchId: string, limit?: number,
): Promise<DiffSummaryResponse> {
  const qs = limit != null ? `?limit=${limit}` : ''
  return vfetch<DiffSummaryResponse>(
    `${base(wsId)}/graphs/${graphId}/branches/${branchId}/diff-vs-main/summary${qs}`,
  )
}

/** One group's direct children in a draft's hierarchical diff (lazy-load step). */
export function getBranchDiffChildren(
  wsId: string, graphId: string, branchId: string, containerKey: string,
  params: { limit?: number; offset?: number } = {},
): Promise<DiffChildrenResponse> {
  const sp = new URLSearchParams({ containerKey })
  if (params.limit != null) sp.set('limit', String(params.limit))
  if (params.offset != null) sp.set('offset', String(params.offset))
  return vfetch<DiffChildrenResponse>(
    `${base(wsId)}/graphs/${graphId}/branches/${branchId}/diff-vs-main/children?${sp}`,
  )
}

/** Top-level groups of one commit's changes as a containment tree (History drill-down). */
export function getCommitDiffSummary(
  wsId: string, graphId: string, commitId: string, limit?: number,
): Promise<DiffSummaryResponse> {
  const qs = limit != null ? `?limit=${limit}` : ''
  return vfetch<DiffSummaryResponse>(
    `${base(wsId)}/graphs/${graphId}/commits/${encodeURIComponent(commitId)}/diff/summary${qs}`,
  )
}

/** One group's direct children in a commit's hierarchical diff (lazy-load step). */
export function getCommitDiffChildren(
  wsId: string, graphId: string, commitId: string, containerKey: string,
  params: { limit?: number; offset?: number } = {},
): Promise<DiffChildrenResponse> {
  const sp = new URLSearchParams({ containerKey })
  if (params.limit != null) sp.set('limit', String(params.limit))
  if (params.offset != null) sp.set('offset', String(params.offset))
  return vfetch<DiffChildrenResponse>(
    `${base(wsId)}/graphs/${graphId}/commits/${encodeURIComponent(commitId)}/diff/children?${sp}`,
  )
}

// ============================================
// Change lists — a draft's changes, or main's between two revisions, at any size
// ============================================

/** Whose changes a change list is of: a draft (against main where it branched off), or main between
 *  two revisions — `fromSeq` not included, `toSeq` included, so one revision K is `K-1 → K`. */
export type ChangeListOrigin = { branchId: string } | { fromSeq: number; toSeq: number }

/** `node` an entity, `edge` a relationship, `structure` a containment link (what is inside what). */
export type ChangeListKind = 'node' | 'edge' | 'structure'
export type ChangeListStatus = 'added' | 'modified' | 'removed'

export interface ChangeListCounts { added: number; modified: number; removed: number }

export interface ChangeListTypeCount extends ChangeListCounts {
  kind: ChangeListKind
  type: string | null
}

/** A revision at one end of a window of main. */
export interface ChangeWindowEnd {
  seq: number
  commitId: string
  kind: string
  message?: string | null
  actor?: string | null
  createdAt?: string | null
}

/** The revisions a window of main spans, and who made them. */
export interface ChangeWindow {
  commitCount: number
  contributors: string[]
  contributorCount: number
  firstAt?: string | null
  lastAt?: string | null
  from?: ChangeWindowEnd | null
  to?: ChangeWindowEnd | null
}

export interface ChangeListSummary {
  origin: Record<string, unknown>
  counts: ChangeListCounts
  /** `null` for a window too large to list, counted from what its revisions recorded. */
  entityCounts?: ChangeListCounts | null
  edgeCounts?: ChangeListCounts | null
  structureCounts?: ChangeListCounts | null
  /** Changed entities by type. */
  impact: Record<string, number>
  byType: ChangeListTypeCount[]
  total: number
  /** How many the list holds: `total`, or 0 when it is too large to list. */
  listed: number
  /** An upper bound: a window too large to list, over more than one revision. */
  approximate: boolean
  tooLarge?: { changed: number; limit: number } | null
  window?: ChangeWindow | null
  userNames?: Record<string, string>
}

/** One row of a change list — what its version row says, no payload. */
export interface ChangeListRow {
  entityId: string
  kind: 'node' | 'edge'
  status: ChangeListStatus
  type?: string | null
  structural: boolean
  displayName?: string | null
  qualifiedName?: string | null
  urn?: string | null
  sourceEntityId?: string | null
  targetEntityId?: string | null
  sourceName?: string | null
  targetName?: string | null
  sourceType?: string | null
  targetType?: string | null
  /** Asked for with `summary`: what it changed — counts, and its first few fields with their values. */
  fields?: ChangeFieldSummary | null
  /** Asked for with `paths`: its containers' names, top down. */
  path?: string[] | null
  /** Asked for with `paths`, on a relationship: where each of its ends sits, top down. */
  sourcePath?: string[] | null
  targetPath?: string[] | null
}

/** A change's fields at a glance, as the server summarizes them (`change_csv.field_summary`). */
export interface ChangeFieldSummary {
  changed: number
  added: number
  removed: number
  total: number
  top: Array<{
    label: string
    folder?: string | null
    kind: 'added' | 'changed' | 'removed'
    before?: unknown
    after?: unknown
    /** A value was cut short to travel with the row. */
    clipped?: boolean
  }>
}

export interface ChangeListPage {
  entries: ChangeListRow[]
  /** `null` while a draft too large to list is searched by text: counted only by going through it. */
  total: number | null
  offset: number
  limit: number
  hasMore: boolean
  tooLarge?: { changed: number; limit: number } | null
  /** A draft too large to list pages in the order it was saved (`saved`): the next page follows
   *  `cursor`, not an offset. */
  cursor?: string | null
  order?: 'saved' | null
}

/** Where a change list page starts: an offset, or a draft too large to list's `cursor`. */
export type ChangeListPageParam = { offset: number } | { cursor: string }

/** One entity before and after, for the row a person opened. */
export interface ChangeListEntry {
  entityId: string
  kind: 'node' | 'edge'
  status: ChangeListStatus | 'unchanged'
  before?: Record<string, unknown> | null
  after?: Record<string, unknown> | null
}

/** `[entityId, 'n', status, type]` for a node, `[entityId, 'e', status, type, source, target]` for
 *  an edge; status `a` / `m` / `r`. The canvas names a node by its urn, which an imported node's id
 *  is not: where they differ, a node's urn follows its type, and an edge's ends' urns its ends. */
export type ChangeIndexEntry =
  | [string, 'n', 'a' | 'm' | 'r', string | null, string?]
  | [string, 'e', 'a' | 'm' | 'r', string | null, string | null, string | null, (string | null)?, (string | null)?]

export interface ChangeListIndex {
  origin: Record<string, unknown>
  entries: ChangeIndexEntry[]
  total: number
  /** Too large to list: no entries. */
  truncated: boolean
}

export interface ChangeListFilter {
  kind?: ChangeListKind
  statuses?: ChangeListStatus[]
  type?: string
  q?: string
  /** Only the changes beneath this container (as the canvas names it), in the Changes tree's
   *  order — for a draft whose changes are listed ({@link ChangesInside.steppable}). */
  under?: string
}

function changeOriginParams(origin: ChangeListOrigin): URLSearchParams {
  return 'branchId' in origin
    ? new URLSearchParams({ branchId: origin.branchId })
    : new URLSearchParams({ fromSeq: String(origin.fromSeq), toSeq: String(origin.toSeq) })
}

/** A change list's counts by kind, status and type — the same index its pages come from. */
export function getChangeSummary(
  wsId: string, graphId: string, origin: ChangeListOrigin,
): Promise<ChangeListSummary> {
  return vfetch<ChangeListSummary>(`${base(wsId)}/graphs/${graphId}/diff/summary?${changeOriginParams(origin)}`)
}

/** Where a change list downloads as CSV — streamed by the server, with the list's filters, in its
 *  order: one row per change, or (`properties`) one per changed field and property. */
export function changeListExportUrl(
  wsId: string, graphId: string, origin: ChangeListOrigin, filter: ChangeListFilter = {},
  detail: 'changes' | 'properties' = 'changes',
): string {
  const sp = changeOriginParams(origin)
  if (filter.kind) sp.set('kind', filter.kind)
  if (filter.statuses?.length) sp.set('status', filter.statuses.join(','))
  if (filter.type) sp.set('type', filter.type)
  if (filter.q?.trim()) sp.set('q', filter.q.trim())
  sp.set('detail', detail)
  return `${base(wsId)}/graphs/${graphId}/diff/export.csv?${sp}`
}

/** A page of a change list in its fixed order (entities, relationships, structure; by type, then name).
 *  `summary`: each row says what it changed; `paths`: where it sits. */
export function getChangeEntries(
  wsId: string, graphId: string, origin: ChangeListOrigin, filter: ChangeListFilter = {},
  page: ChangeListPageParam = { offset: 0 }, limit = 100, summary = false, paths = false,
): Promise<ChangeListPage> {
  const sp = changeOriginParams(origin)
  if (filter.kind) sp.set('kind', filter.kind)
  if (filter.statuses?.length) sp.set('status', filter.statuses.join(','))
  if (filter.type) sp.set('type', filter.type)
  if (filter.under) sp.set('under', filter.under)
  if (filter.q?.trim()) sp.set('q', filter.q.trim())
  if ('cursor' in page) sp.set('cursor', page.cursor)
  else sp.set('offset', String(page.offset))
  sp.set('limit', String(limit))
  if (summary) sp.set('summary', 'true')
  if (paths) sp.set('paths', 'true')
  return vfetch<ChangeListPage>(`${base(wsId)}/graphs/${graphId}/diff/entries?${sp}`)
}

/** What sits directly in a container of a change list laid out top-down: a change, or a container
 *  no change touched — with how many changes are under it. */
export interface ChangeTreeItem {
  id: string
  inside: { added: number; modified: number; removed: number }
  hasChildren: boolean
  /** It changed: its row (in a review, with its decision). */
  change?: ChangeListRow | ReviewChangeRow
  /** It did not: what it is called. */
  name?: string
  type?: string | null
}

export interface ChangeTreeLevel {
  items: ChangeTreeItem[]
  total: number
  offset: number
  limit: number
  hasMore: boolean
  /** The containers down to this one, named. */
  path: Array<{ id: string; name: string }>
}

/** One level of a change list top-down (the top when `parent` is null), most-changed first. */
export function getChangeTreeLevel(
  wsId: string, graphId: string, origin: ChangeListOrigin, parent: string | null,
  offset = 0, limit = 100, summary = false,
): Promise<ChangeTreeLevel> {
  const sp = changeOriginParams(origin)
  if (parent) sp.set('parent', parent)
  sp.set('offset', String(offset))
  sp.set('limit', String(limit))
  if (summary) sp.set('summary', 'true')
  return vfetch<ChangeTreeLevel>(`${base(wsId)}/graphs/${graphId}/diff/tree?${sp}`)
}

/** Where a change sits: its containers from the top down, and where each (and it) sits among its
 *  container's children (`at`) — what revealing it in the tree opens. */
export interface ChangeTreePath {
  entityId: string
  at: number | null
  path: Array<{ id: string; name: string; at: number | null }>
}

export function getChangeTreePath(
  wsId: string, graphId: string, origin: ChangeListOrigin, entityId: string,
): Promise<ChangeTreePath> {
  const sp = changeOriginParams(origin)
  sp.set('entityId', entityId)
  return vfetch(`${base(wsId)}/graphs/${graphId}/diff/tree/path?${sp}`)
}

/** One entity's value before and after, for the same origin as its list. */
export function getChangeEntry(
  wsId: string, graphId: string, origin: ChangeListOrigin, entityId: string,
): Promise<ChangeListEntry> {
  return vfetch<ChangeListEntry>(
    `${base(wsId)}/graphs/${graphId}/diff/entries/${encodeURIComponent(entityId)}?${changeOriginParams(origin)}`,
  )
}

/** Every change of an origin as a short array — what the canvas marks entities by. */
export function getChangeIndex(
  wsId: string, graphId: string, origin: ChangeListOrigin,
): Promise<ChangeListIndex> {
  return vfetch<ChangeListIndex>(`${base(wsId)}/graphs/${graphId}/diff/index?${changeOriginParams(origin)}`)
}

/** What a draft did to the nodes named (a urn, or `gv:<id>`; up to {@link CHANGE_STATUSES_MAX}), in
 *  the index's entries — for a draft whose index is `truncated`; a node it left alone has none. */
export function getChangeStatuses(
  wsId: string, graphId: string, branchId: string, urns: string[],
): Promise<ChangeListIndex> {
  return vfetch<ChangeListIndex>(`${base(wsId)}/graphs/${graphId}/diff/statuses`, jsonBody({ branchId, urns }))
}

/** The most nodes one {@link getChangeStatuses} names. */
export const CHANGE_STATUSES_MAX = 2000

/** How many of a draft's changes sit beneath each container named, at any depth. */
export interface ChangesInside {
  /** By the canvas's name for each container: `[added, modified, removed]`. Only those with any. */
  inside: Record<string, [number, number, number]>
  /** Whether the changes beneath one can be listed (`under`): false past the list's cap. */
  steppable: boolean
}

/** How many of a draft's changes sit beneath each of the containers named (a urn, or `gv:<id>`;
 *  up to {@link CHANGE_STATUSES_MAX}) — what a canvas says of a row it has not opened. 503 while
 *  the counts are being made. */
export function getChangesInside(
  wsId: string, graphId: string, branchId: string, urns: string[],
): Promise<ChangesInside> {
  return vfetch<ChangesInside>(`${base(wsId)}/graphs/${graphId}/diff/inside`, jsonBody({ branchId, urns }))
}

// ============================================
// Revisions — the published graph as it was, by revision and by month
// ============================================

/** One revision of Published, and what opening the graph as it was then takes. */
export interface RevisionInfo {
  /** Its commit, as the commit log lists it. */
  commit: Record<string, unknown>
  userNames?: Record<string, string>
  headSeq: number
  /** Entities Published changed since, counted no further than past `limit`. */
  changedSince: number
  limit: number
  /** Whether the canvas can read the graph as it was then — and if not, why. */
  openable: boolean
  reason?: 'too_far' | 'fork' | null
}

/** Revision `seq` of Published, and what opening it takes — asked before anything is drawn. */
export function getRevision(wsId: string, graphId: string, seq: number): Promise<RevisionInfo> {
  return vfetch<RevisionInfo>(`${base(wsId)}/graphs/${graphId}/revisions/${seq}`)
}

export interface HistoryDay { day: string; count: number; firstSeq: number; lastSeq: number }

export interface HistoryMonth {
  /** `YYYY-MM`, in the time zone asked for. */
  month: string
  count: number
  firstSeq: number
  /** The graph as it was at the end of the month. */
  lastSeq: number
  lastAt?: string | null
  days: HistoryDay[]
}

export interface HistoryMonths { headSeq: number; tz: string; months: HistoryMonth[] }

/** Published's revisions by month and day in the reader's time zone, oldest first; with
 *  `originatingViewId`, what that view's history lists. */
export function getHistoryMonths(
  wsId: string, graphId: string, opts: { tz?: string; originatingViewId?: string | null } = {},
): Promise<HistoryMonths> {
  const sp = new URLSearchParams()
  if (opts.tz) sp.set('tz', opts.tz)
  if (opts.originatingViewId) sp.set('originatingViewId', opts.originatingViewId)
  const qs = sp.toString()
  return vfetch<HistoryMonths>(`${base(wsId)}/graphs/${graphId}/history/months${qs ? `?${qs}` : ''}`)
}

// ============================================
// What changed since you last looked, and watching
// ============================================

/** A person a digest names: `id` null is the platform's own; `name` null, not in the directory. */
export interface DigestPerson { id: string | null; name: string | null }

/** What a version recorded of itself. */
export interface DigestCounts { added: number; changed: number; removed: number }

export interface DigestVersion {
  seq: number
  /** Its commit. */
  version: string
  kind: string
  at: string
  author: DigestPerson
  message: string | null
  /** Null where the version recorded none: shown as "—", never 0. */
  counts: DigestCounts | null
}

export interface DigestReview { id: string; title: string | null; url: string; author: DigestPerson; at: string }

interface DigestWatchedChange {
  entityId: string
  change: 'added' | 'changed' | 'removed'
  /** Its last change in the window. */
  seq: number
  at: string
}

/** An end of a watched relationship: `name` null where it was never named. */
export interface DigestEnd { entityId: string; name: string | null }

/** Something you watch that changed: an entity, by its urn; or a relationship, by its id (it has
 *  no urn), with its type and its ends — a removed one as it was. */
export type DigestWatched =
  | (DigestWatchedChange & { kind: 'node'; urn: string; name: string | null })
  | (DigestWatchedChange & { kind: 'edge'; edgeType: string | null; source: DigestEnd; target: DigestEnd })

export interface GraphDigest {
  /** The reader's seen marker, or null: then `window` is the last 7 days. */
  since: { seq: number; at: string } | null
  window: 'since_seen' | 'last_7_days'
  head: { seq: number; version: string | null }
  /** Newest first, at most 50 (`truncated` past them). */
  versions: DigestVersion[]
  /** How many versions the window holds; null when the 7-day window is truncated. */
  total: number | null
  truncated: boolean
  authors: Array<DigestPerson & { versions: number }>
  reviewsWaiting: DigestReview[]
  reviewsMore: boolean
  watchedChanged: DigestWatched[]
}

/** What changed in the graph since the reader last looked. */
export function getGraphDigest(wsId: string, graphId: string): Promise<GraphDigest> {
  return vfetch<GraphDigest>(`${base(wsId)}/graphs/${graphId}/digest`)
}

/** "I've seen up to version `seq`": the marker only moves forward. Answers the marker after. */
export function markDigestSeen(wsId: string, graphId: string, seq: number): Promise<{ seq: number; at: string }> {
  return vfetch(`${base(wsId)}/graphs/${graphId}/digest/seen`, jsonBody({ seq }))
}

export interface GraphWatching {
  graph: boolean
  entities: Array<{ urn: string; since: string }>
  /** Relationships, by id. */
  edges: Array<{ id: string; since: string }>
  /** Entities and relationships, in all. */
  entitiesMax: number
}

export function getGraphWatch(wsId: string, graphId: string): Promise<GraphWatching> {
  return vfetch<GraphWatching>(`${base(wsId)}/graphs/${graphId}/watch`)
}

/** Watch the graph, or the entity `entityUrn` names; a publish that changes it tells you. */
export function watchGraph(wsId: string, graphId: string, entityUrn?: string): Promise<GraphWatching> {
  return vfetch<GraphWatching>(`${base(wsId)}/graphs/${graphId}/watch`, {
    method: 'PUT', body: JSON.stringify(entityUrn ? { entityUrn } : {}),
  })
}

export function unwatchGraph(wsId: string, graphId: string, entityUrn?: string): Promise<GraphWatching> {
  const qs = entityUrn ? `?entityUrn=${encodeURIComponent(entityUrn)}` : ''
  return vfetch<GraphWatching>(`${base(wsId)}/graphs/${graphId}/watch${qs}`, { method: 'DELETE' })
}

/** Watch a relationship, by its id (it has no urn); a publish that changes it tells you. */
export function watchEdge(wsId: string, graphId: string, edgeId: string): Promise<GraphWatching> {
  return vfetch<GraphWatching>(`${base(wsId)}/graphs/${graphId}/watch`, {
    method: 'PUT', body: JSON.stringify({ edgeId }),
  })
}

export function unwatchEdge(wsId: string, graphId: string, edgeId: string): Promise<GraphWatching> {
  return vfetch<GraphWatching>(`${base(wsId)}/graphs/${graphId}/watch?edgeId=${encodeURIComponent(edgeId)}`, {
    method: 'DELETE',
  })
}

/** Top-level groups of a PR's Files Changed as a containment tree. */
export function getMergeRequestDiffSummary(
  wsId: string, prId: string, limit?: number,
): Promise<DiffSummaryResponse> {
  const qs = limit != null ? `?limit=${limit}` : ''
  return vfetch<DiffSummaryResponse>(`${base(wsId)}/merge-requests/${prId}/diff/summary${qs}`)
}

/** One group's direct children in a PR's hierarchical diff (lazy-load step). */
export function getMergeRequestDiffChildren(
  wsId: string, prId: string, containerKey: string,
  params: { limit?: number; offset?: number } = {},
): Promise<DiffChildrenResponse> {
  const sp = new URLSearchParams({ containerKey })
  if (params.limit != null) sp.set('limit', String(params.limit))
  if (params.offset != null) sp.set('offset', String(params.offset))
  return vfetch<DiffChildrenResponse>(`${base(wsId)}/merge-requests/${prId}/diff/children?${sp}`)
}

/** What deleting a node would remove on a draft: its containment subtree (nodes) + every
 *  incident edge. Read-only, on-demand — powers the pre-commit cascade preview. */
export interface DeleteImpact {
  nodes: Array<Record<string, unknown>>
  edges: Array<Record<string, unknown>>
  /** True totals (the `nodes`/`edges` lists are capped for the UI). */
  nodeTotal: number
  edgeTotal: number
}

export function getDeleteImpact(
  wsId: string,
  dataSourceId: string,
  branchId: string,
  urn: string,
): Promise<DeleteImpact> {
  const qs = `dataSourceId=${encodeURIComponent(dataSourceId)}&branchId=${encodeURIComponent(branchId)}`
  return vfetch<DeleteImpact>(`/api/v1/${wsId}/graph/nodes/${encodeURIComponent(urn)}/delete-impact?${qs}`)
}

// ============================================
// Publish / merge-request path
// ============================================

export function mergePreview(wsId: string, graphId: string, branchId: string): Promise<MergePreviewResponse> {
  return vfetch<MergePreviewResponse>(`${base(wsId)}/graphs/${graphId}/branches/${branchId}/merge-preview`)
}

/** Direct publish of a draft → main (the `:manage` shortcut). */
export async function publishBranch(
  wsId: string,
  graphId: string,
  branchId: string,
  data: { message: string; resolutions?: ResolutionMap },
): Promise<PublishResult> {
  return followPublish(wsId, await vfetch<PublishResult | QueuedPublish>(
    `${base(wsId)}/graphs/${graphId}/branches/${branchId}/publish`, jsonBody(data)))
}

/** A draft too large to publish inside the request is published by a job (202): its id, and the
 *  graph whose publish jobs to ask about it. */
interface QueuedPublish {
  jobId: string
  graphId: string
}

interface PublishJob {
  jobId: string
  status: 'pending' | 'running' | 'completed' | 'failed' | 'cancelled'
  commitId: string | null
  revisionId?: number | null
  /** Once completed, what it did to main (see `PublishResult`). */
  outcome?: PublishOutcome | null
  /** The refusal a publish inside the request would have given. */
  error: { status: number; detail: RefusalDetail } | null
}

/** What a publish or review merge did to main: `published` as a new commit, or `unchanged` —
 *  main held its changes already, so nothing was committed. */
export type PublishOutcome = 'published' | 'unchanged'

/** A publish's (or review merge's) answer. `commitId` is the commit of main that holds it: the one
 *  it landed as, or, when `unchanged` (nothing was committed), main's head — not one this made.
 *  `revisionId` is that commit's revision. Null only from a server that answered a blank commit. */
export interface PublishResult {
  commitId: string | null
  revisionId?: number | null
  outcome: PublishOutcome
}

/** An answer as `PublishResult` says it; one from a server that didn't say its outcome, read from
 *  its commit (none, or a blank one, committed nothing). Such an older server answered a publish
 *  that changed nothing with its draft's own head, not on main, whenever the draft had one: this
 *  reads that as published. */
function asResult(a: { commitId?: string | null; revisionId?: number | null; outcome?: PublishOutcome | null }): PublishResult {
  const commitId = a.commitId || null
  return { commitId, revisionId: a.revisionId ?? null, outcome: a.outcome ?? (commitId ? 'published' : 'unchanged') }
}

/** How long a queued publish may go unanswered before the publish gives up (tests shorten it). */
export const PUBLISH_JOB_POLL = { patienceMs: 120_000 }

/** What a publish (or review merge) did — at once, or once the job it queued is done: a commit,
 *  or `unchanged` (main held its changes already, at its head), which is a success too. A refused
 *  job raises the error the request would have raised. Followed like every job (`pollJob`): a
 *  failed poll (a network blip, a web pod restarting) doesn't stop the job, so it is asked again
 *  until it goes unanswered too long. */
async function followPublish(wsId: string, answer: PublishResult | QueuedPublish): Promise<PublishResult> {
  if (!('jobId' in answer)) return asResult(answer)
  const job = await pollJob(
    () => vfetch<PublishJob>(`${base(wsId)}/graphs/${answer.graphId}/publish-jobs/${answer.jobId}`),
    { patienceMs: PUBLISH_JOB_POLL.patienceMs },
  )
  if (job.status === 'completed') return asResult(job)
  throw versioningError(job.error?.status ?? 500, job.error?.detail, 'Publishing failed')
}

// ============================================
// Rollback: revert one commit / restore to a point in time
// ============================================

/** Undo ONE published commit as a new `revert` commit (keeps later work).
 *  409 `MergeConflictError` when later commits touched the same entities. */
export function revertCommit(
  wsId: string,
  graphId: string,
  commitId: string,
  message?: string,
): Promise<CommitResponse> {
  return vfetch<CommitResponse>(
    `${base(wsId)}/graphs/${graphId}/commits/${commitId}/revert`,
    jsonBody(message ? { message } : {}),
  )
}

/** Reset main to its state at `commitId` as ONE new `restore` commit —
 *  rolls back everything after it. Never conflicts; history is kept. */
export function restoreCommit(
  wsId: string,
  graphId: string,
  commitId: string,
  message?: string,
): Promise<CommitResponse> {
  return vfetch<CommitResponse>(
    `${base(wsId)}/graphs/${graphId}/commits/${commitId}/restore`,
    jsonBody(message ? { message } : {}),
  )
}

/** Impact a restore would have — powers the confirm dialog. Very large restores are
 *  priced coarsely (`approximate`) rather than dragging millions of payloads through a
 *  synchronous request just to render a dialog. */
export interface RestorePreview {
  commitsUndone: number
  nodes: { create: number; update: number; delete: number }
  edges: { create: number; update: number; delete: number }
  approximate?: boolean
  touchedEstimate?: number
}

export function getRestorePreview(
  wsId: string,
  graphId: string,
  commitId: string,
): Promise<RestorePreview> {
  return vfetch<RestorePreview>(
    `${base(wsId)}/graphs/${graphId}/commits/${commitId}/restore-preview`,
  )
}

export function openMergeRequest(
  wsId: string,
  graphId: string,
  branchId: string,
  /** `reviewerGroups`: groups asked to review it (`listReviewerGroups`); any member answers for one. */
  data: { title?: string; description?: string; reviewers?: string[]; reviewerGroups?: string[] } = {},
): Promise<{ prId: string }> {
  return vfetch<{ prId: string }>(
    `${base(wsId)}/graphs/${graphId}/branches/${branchId}/merge-requests`,
    jsonBody(data),
  )
}

/** Someone who can be asked to review: a workspace member who can approve — the caller too, where
 *  the policy lets whoever opens a review approve it. */
export interface ReviewerCandidate {
  userId: string
  displayName?: string | null
  email?: string | null
}

/** Who could approve a review of `dataSourceId`'s drafts (else under the workspace's policy). */
export function listReviewerCandidates(wsId: string, dataSourceId?: string | null): Promise<ReviewerCandidate[]> {
  const q = dataSourceId ? `?dataSourceId=${encodeURIComponent(dataSourceId)}` : ''
  return vfetch<ReviewerCandidate[]>(`${base(wsId)}/reviewers${q}`)
}

// ============================================
// A review's discussion
// ============================================

/** One comment of a review's discussion. A deleted one keeps its place, with no body. */
export interface ReviewComment {
  id: string
  /** The thread's first comment — itself, for a first comment. */
  threadId: string
  /** The change it is on; none for a comment on the review as a whole. */
  entityId: string | null
  /** The field or property of that change ("Description", "Technical/Owner"). */
  path: string | null
  body: string
  /** People mentioned (ids), each told. */
  mentions: string[]
  author: string
  createdAt: string
  editedAt: string | null
  deleted: boolean
  resolvedAt: string | null
  resolvedBy: string | null
}

/** A thread: its first comment, its replies in order, and whether its change was edited since. */
export interface ReviewThread extends ReviewComment {
  replies: ReviewComment[]
  outdated: boolean
}

export interface ReviewThreadPage {
  threads: ReviewThread[]
  total: number
  offset: number
  limit: number
  hasMore: boolean
  /** Authors and people mentioned, by name. */
  userNames: Record<string, string>
}

export interface ReviewCommentCounts {
  /** Threads per change with any: open, and in all. */
  entities: Record<string, { open: number; total: number }>
  general: { open: number; total: number }
  open: number
}

export interface ReviewThreadFilter {
  entityId?: string
  general?: boolean
  threadId?: string
  state?: 'open' | 'resolved' | 'all'
}

// ============================================
// A draft's review decided change by change
// ============================================

export type DecisionVerdict = 'accepted' | 'rejected'
export type DecisionState = 'undecided' | 'accepted' | 'rejected' | 'stale'

/** A change's decision: who decided what, why (a rejection), what it came with, and whether the
 *  change was edited since (`stale`: it no longer holds). */
export interface ReviewDecision {
  verdict: DecisionVerdict
  reason: string | null
  actor: string
  decidedAt: string
  /** The change it was decided with (accepting a new edge accepts the new entity it joins). */
  impliedBy: string | null
  stale: boolean
}

export interface ReviewChangeRow extends ChangeListRow {
  decision: ReviewDecision | null
}

export interface ReviewChangePage extends Omit<ChangeListPage, 'entries'> {
  entries: ReviewChangeRow[]
}

export interface ReviewDecisionSummary {
  total: number
  accepted: number
  rejected: number
  stale: number
  undecided: number
  /** Changes what is accepted needs that are not accepted: Merge accepted waits for them. */
  missing: number
  missingIds: string[]
  headCommitId: string | null
}

export interface DecisionOutcome {
  decided: number
  /** What was decided with them (up to 200), and how many in all. */
  implied: Array<{ entityId: string; impliedBy: string }>
  impliedCount: number
  /** Decisions it reverses (or would): changes it takes with it that were decided otherwise. */
  overrides: Array<{ entityId: string; verdict: DecisionVerdict; impliedBy: string | null }>
  overrideCount: number
  dryRun: boolean
}

export type DecisionFilter = ChangeListFilter & { decision?: DecisionState }

/** A page of a draft review's changes, each with its decision. */
export function listReviewChanges(
  wsId: string, prId: string, filter: DecisionFilter = {}, offset = 0, limit = 100, summary = false, paths = false,
): Promise<ReviewChangePage> {
  const sp = new URLSearchParams()
  if (filter.decision) sp.set('decision', filter.decision)
  if (filter.kind) sp.set('kind', filter.kind)
  if (filter.statuses?.length) sp.set('status', filter.statuses.join(','))
  if (filter.type) sp.set('type', filter.type)
  if (filter.q?.trim()) sp.set('q', filter.q.trim())
  sp.set('offset', String(offset))
  sp.set('limit', String(limit))
  if (summary) sp.set('summary', 'true')
  if (paths) sp.set('paths', 'true')
  return vfetch<ReviewChangePage>(`${base(wsId)}/merge-requests/${encodeURIComponent(prId)}/changes?${sp}`)
}

/** A draft review's changes top-down (as {@link getChangeTreeLevel}), each with its decision. */
export function getReviewChangeTreeLevel(
  wsId: string, prId: string, parent: string | null, offset = 0, limit = 100, summary = false,
): Promise<ChangeTreeLevel> {
  const sp = new URLSearchParams()
  if (parent) sp.set('parent', parent)
  sp.set('offset', String(offset))
  sp.set('limit', String(limit))
  if (summary) sp.set('summary', 'true')
  return vfetch<ChangeTreeLevel>(`${base(wsId)}/merge-requests/${encodeURIComponent(prId)}/tree?${sp}`)
}

export function getReviewDecisionSummary(wsId: string, prId: string): Promise<ReviewDecisionSummary> {
  return vfetch<ReviewDecisionSummary>(`${base(wsId)}/merge-requests/${encodeURIComponent(prId)}/decisions/summary`)
}

/** Accept or reject changes — by id, or every change a filter lists — or clear them (`verdict`
 *  null). What they need is decided with them; `dryRun` says what would be. */
export function decideReviewChanges(wsId: string, prId: string, body: {
  verdict: DecisionVerdict | null
  entityIds?: string[]
  filter?: DecisionFilter
  reason?: string | null
  expectedHeadCommitId?: string | null
  dryRun?: boolean
  force?: boolean
}): Promise<DecisionOutcome> {
  return vfetch<DecisionOutcome>(`${base(wsId)}/merge-requests/${encodeURIComponent(prId)}/decisions`,
    { method: 'PUT', body: JSON.stringify(body) })
}

const commentsBase = (wsId: string, prId: string) => `${base(wsId)}/merge-requests/${encodeURIComponent(prId)}/comments`

/** A page of a review's threads, newest first. */
export function listReviewThreads(
  wsId: string, prId: string, filter: ReviewThreadFilter, offset = 0, limit = 20,
): Promise<ReviewThreadPage> {
  const sp = new URLSearchParams({ offset: String(offset), limit: String(limit), state: filter.state ?? 'all' })
  if (filter.threadId) sp.set('threadId', filter.threadId)
  else if (filter.entityId) sp.set('entityId', filter.entityId)
  else if (filter.general) sp.set('general', 'true')
  return vfetch<ReviewThreadPage>(`${commentsBase(wsId, prId)}?${sp}`)
}

/** Threads per change, and on the review — what a change list badges. */
export function getReviewCommentCounts(wsId: string, prId: string): Promise<ReviewCommentCounts> {
  return vfetch<ReviewCommentCounts>(`${commentsBase(wsId, prId)}/counts`)
}

/** Who can be mentioned in a review's discussion. */
export function listReviewCommentPeople(wsId: string, prId: string): Promise<ReviewerCandidate[]> {
  return vfetch<ReviewerCandidate[]>(`${commentsBase(wsId, prId)}/people`)
}

/** A new thread (on a change, a field of it, or the review) or, with `threadId`, a reply. */
export function postReviewComment(wsId: string, prId: string, data: {
  body: string; entityId?: string | null; path?: string | null; threadId?: string | null; mentions?: string[]
}): Promise<ReviewThread & { userNames: Record<string, string> }> {
  return vfetch(commentsBase(wsId, prId), jsonBody(data))
}

export function editReviewComment(wsId: string, prId: string, commentId: string, body: string): Promise<ReviewComment> {
  return vfetch(`${commentsBase(wsId, prId)}/${encodeURIComponent(commentId)}`, { method: 'PATCH', body: JSON.stringify({ body }) })
}

export function deleteReviewComment(wsId: string, prId: string, commentId: string): Promise<void> {
  return vfetch(`${commentsBase(wsId, prId)}/${encodeURIComponent(commentId)}`, { method: 'DELETE' })
}

export function setReviewThreadResolved(wsId: string, prId: string, threadId: string, resolved: boolean): Promise<ReviewComment> {
  return vfetch(`${commentsBase(wsId, prId)}/${encodeURIComponent(threadId)}/${resolved ? 'resolve' : 'reopen'}`, jsonBody({}))
}

export function listMergeRequests(wsId: string, graphId: string): Promise<PullRequest[]> {
  return vfetch<PullRequest[]>(`${base(wsId)}/graphs/${graphId}/merge-requests`)
}

export function getMergeRequest(wsId: string, prId: string): Promise<PullRequest> {
  return vfetch<PullRequest>(`${base(wsId)}/merge-requests/${prId}`)
}

export function previewMergeRequest(wsId: string, prId: string): Promise<MergePreviewResponse> {
  return vfetch<MergePreviewResponse>(`${base(wsId)}/merge-requests/${prId}/preview`)
}

/** Approve a merge request at `expectedHeadCommitId`, the draft head the reviewer saw
 *  ({@link HeadMovedError} when the draft has moved on since). */
export function approveMergeRequest(
  wsId: string, prId: string, expectedHeadCommitId?: string | null,
): Promise<PullRequest> {
  return vfetch<PullRequest>(`${base(wsId)}/merge-requests/${prId}/approve`, jsonBody({ expectedHeadCommitId }))
}

export function closeMergeRequest(wsId: string, prId: string): Promise<PullRequest> {
  return vfetch<PullRequest>(`${base(wsId)}/merge-requests/${prId}/close`, jsonBody({}))
}

export function withdrawChangesRequest(wsId: string, prId: string): Promise<PullRequest> {
  return vfetch<PullRequest>(`${base(wsId)}/merge-requests/${encodeURIComponent(prId)}/request-changes`, { method: 'DELETE' })
}

// ── A review given, who reviews, and what happened ──────────────────────────

/** A reviewer's verdict: approve, ask for changes, or comment (feedback, with a summary). */
export type ReviewVerdict = 'approve' | 'request_changes' | 'comment'

/** Give your review: a verdict and a summary, of the head the reviewer saw ({@link HeadMovedError}
 *  when the draft has moved on since). It replaces their earlier verdict. Refused 403 with the
 *  `viewerCan` reason, 422 `summary_required` for a comment with no summary. */
export function submitReview(
  wsId: string, prId: string, body: { verdict: ReviewVerdict; body?: string | null; expectedHeadCommitId?: string | null },
): Promise<PullRequest> {
  return vfetch<PullRequest>(`${base(wsId)}/merge-requests/${encodeURIComponent(prId)}/reviews`, jsonBody(body))
}

/** Who reviews it: each list given replaces its kind (one left out is untouched). Those newly asked
 *  are told. 422 `unknown_group` for a group that may not review here. */
export function setReviewers(wsId: string, prId: string, body: { users?: string[]; groups?: string[] }): Promise<PullRequest> {
  return vfetch<PullRequest>(`${base(wsId)}/merge-requests/${encodeURIComponent(prId)}/reviewers`, {
    method: 'PUT', body: JSON.stringify(body),
  })
}

/** Ask people and groups already asked to review it again: it is back in their queue, and they are told. */
export function reRequestReviewers(wsId: string, prId: string, body: { users: string[]; groups: string[] }): Promise<PullRequest> {
  return vfetch<PullRequest>(`${base(wsId)}/merge-requests/${encodeURIComponent(prId)}/reviewers/re-request`, jsonBody(body))
}

/** A group that may be asked to review here, and how many people are in it. */
export interface ReviewerGroup {
  groupId: string
  name: string
  description?: string | null
  memberCount: number
}

/** The groups that may be asked to review in this workspace. */
export function listReviewerGroups(wsId: string): Promise<ReviewerGroup[]> {
  return vfetch<ReviewerGroup[]>(`${base(wsId)}/reviewer-groups`)
}

/** One thing that happened on a review: opened; who was asked (`subjects`), asked again, no longer
 *  asked; a review given (`verdict`, `body` its summary, `tally` what the reviewer did, `groups` the
 *  groups an approval answers for); a verdict taken back (`withdrew`); merged; closed. */
export interface ReviewEvent {
  kind: 'opened' | 'requested' | 'unrequested' | 're_requested' | 'reviewed' | 'withdrew' | 'merged' | 'closed'
  actor?: string | null
  at?: string | null
  verdict?: ReviewVerdict | null
  body?: string | null
  headCommitId?: string | null
  subjects: Array<{ type: 'user' | 'group'; id: string }>
  groups: string[]
  tally?: { accepted: number; rejected: number; threads: number } | null
}

export interface ReviewEvents {
  events: ReviewEvent[]
  userNames: Record<string, string>
  groupNames: Record<string, string>
}

/** A review's history, oldest first, with the names of the people and groups in it. */
export function listReviewEvents(wsId: string, prId: string): Promise<ReviewEvents> {
  return vfetch<ReviewEvents>(`${base(wsId)}/merge-requests/${encodeURIComponent(prId)}/events`)
}

/** What discarding a draft's saved changes did (or, `dryRun`, would do): how many it puts back,
 *  and which of them came with the ones chosen (what holds them together). */
export interface RestoreOutcome {
  restored: number
  chosen: number
  implied: Array<{ entityId: string; impliedBy: string }>
  impliedCount: number
  dryRun: boolean
  commitId: string | null
  headCommitId?: string | null
}

/** Discard saved changes from a draft — by id, or every change a filter lists — as one restore
 *  commit that puts each back where the draft began. */
export function restoreDraftChanges(wsId: string, graphId: string, branchId: string, body: {
  entityIds?: string[]
  filter?: ChangeListFilter
  expectedHeadCommitId?: string | null
  dryRun?: boolean
}): Promise<RestoreOutcome> {
  const { filter, ...rest } = body
  return vfetch<RestoreOutcome>(`${base(wsId)}/graphs/${graphId}/branches/${encodeURIComponent(branchId)}/restore`, jsonBody({
    ...rest,
    ...(filter ? { filter: { kind: filter.kind, statuses: filter.statuses ?? [], type: filter.type, q: filter.q?.trim() || undefined } } : {}),
  }))
}

/** Discard what a draft's review rejected from the draft — its author taking the review's answer. */
export function discardRejectedChanges(wsId: string, prId: string): Promise<RestoreOutcome> {
  return vfetch<RestoreOutcome>(`${base(wsId)}/merge-requests/${encodeURIComponent(prId)}/discard-rejected`, jsonBody({}))
}

export async function mergeMergeRequest(
  wsId: string,
  prId: string,
  /** `mode: 'accepted'`: a draft's review merges only its accepted changes; the draft keeps the rest
   *  — less what it rejected, with `discardRejected`. */
  data: { message: string; resolutions?: ResolutionMap; mode?: 'all' | 'accepted'; discardRejected?: boolean },
): Promise<PublishResult> {
  return followPublish(wsId, await vfetch<PublishResult | QueuedPublish>(
    `${base(wsId)}/merge-requests/${prId}/merge`, jsonBody(data)))
}

// ============================================
// Forks — Update from parent, and the review into the parent
// ============================================

interface UpdateJob {
  jobId: string
  status: 'pending' | 'running' | 'completed' | 'failed' | 'cancelled'
  commitId: string | null
  parentSeq?: number | null
  wrote?: number | null
  upToDate?: boolean | null
  /** The refusal the update inside the request would have given (its conflicts). */
  error: { status: number; detail: RefusalDetail } | null
}

/** Take the parent's changes into the fork (`forkGraphId`). A large update runs as a job (202),
 *  followed to its end as a publish job is. {@link ForkUpdateConflictsError} for what both changed:
 *  settle it and call again with `resolutions`, for those only. */
export async function updateFromParent(
  wsId: string, forkGraphId: string, data: { resolutions?: ResolutionMap } = {},
): Promise<UpdateFromParentResult> {
  const answer = await vfetch<UpdateFromParentResult | QueuedPublish>(
    `${base(wsId)}/graphs/${forkGraphId}/update-from-parent`, jsonBody(data))
  if (!('jobId' in answer)) return answer
  const job = await pollJob(
    () => vfetch<UpdateJob>(`${base(wsId)}/graphs/${answer.graphId}/update-jobs/${answer.jobId}`),
    { patienceMs: PUBLISH_JOB_POLL.patienceMs },
  )
  if (job.status === 'completed') {
    return { commitId: job.commitId, parentSeq: job.parentSeq ?? 0, wrote: job.wrote ?? 0, upToDate: !!job.upToDate }
  }
  throw versioningError(job.error?.status ?? 500, job.error?.detail, 'The update failed')
}

/** Propose a fork's changes to its parent: a review from the fork's `main` into the parent's
 *  (anyone who can read the fork may). 409 {@link PullRequestExistsError} while it has one open. */
export function openForkPullRequest(
  wsId: string,
  forkGraphId: string,
  data: { title?: string; description?: string; reviewers?: string[] } = {},
): Promise<{ prId: string }> {
  return vfetch<{ prId: string }>(`${base(wsId)}/graphs/${forkGraphId}/pulls`, jsonBody(data))
}

/** Itemised "Files Changed" for a PR (draft MR or fork PR — the endpoint dispatches
 *  internally), in the same shape as a branch's diff-vs-main so it renders through the
 *  unified ChangesPanel. Counts match {@link previewMergeRequest}. */
export function getMergeRequestDiff(wsId: string, prId: string): Promise<DiffVsMainResponse> {
  return vfetch<DiffVsMainResponse>(`${base(wsId)}/merge-requests/${prId}/diff`)
}

// ============================================
// The review inbox — a workspace's reviews in the queues the reader works by
// ============================================

/** `needs_review`: asked of the reader (or a group of theirs) and not reviewed as it is now; the
 *  reader's own — `waiting`, `sent_back`, `ready`; `open`: every live review they may see; `done`:
 *  merged or closed. */
export type ReviewInboxQueue = 'needs_review' | 'waiting' | 'sent_back' | 'ready' | 'open' | 'done'

/** Each queue's count, and how many in it are unread (`done`'s unread is always 0). `capped`: more
 *  than 1,000 live reviews, the oldest left out. */
export interface ReviewInboxCounts {
  counts: Record<ReviewInboxQueue, number>
  unread: Record<ReviewInboxQueue, number>
  capped: boolean
}

/** A page of one queue, with every queue's counts (filtered as the page is). */
export interface ReviewInboxPage extends ReviewInboxCounts {
  queue: ReviewInboxQueue
  items: PullRequest[]
  total: number
}

export interface ReviewInboxParams {
  queue?: ReviewInboxQueue
  /** Searches the title, the description and the id. */
  q?: string
  dataSourceId?: string | null
  author?: string | null
  sort?: 'activity' | 'created'
  limit?: number
  offset?: number
}

export function getReviewInbox(wsId: string, params: ReviewInboxParams = {}): Promise<ReviewInboxPage> {
  const sp = new URLSearchParams()
  if (params.queue) sp.set('queue', params.queue)
  if (params.q?.trim()) sp.set('q', params.q.trim())
  if (params.dataSourceId) sp.set('dataSourceId', params.dataSourceId)
  if (params.author) sp.set('author', params.author)
  if (params.sort) sp.set('sort', params.sort)
  if (params.limit != null) sp.set('limit', String(params.limit))
  if (params.offset != null) sp.set('offset', String(params.offset))
  const qs = sp.toString()
  return vfetch<ReviewInboxPage>(`${base(wsId)}/review-inbox${qs ? `?${qs}` : ''}`)
}

/** Each queue's count and unread count, no rows: what the Reviews badge shows. */
export function getReviewInboxCounts(wsId: string): Promise<ReviewInboxCounts> {
  return vfetch<ReviewInboxCounts>(`${base(wsId)}/review-inbox/counts`)
}

/** Across workspaces: the counts, and each workspace's own (the Review Center's picker badges). */
export interface ReviewCenterCounts extends ReviewInboxCounts {
  byWorkspace: Record<string, ReviewInboxCounts>
}
export interface ReviewCenterPage extends ReviewInboxPage {
  byWorkspace: Record<string, ReviewInboxCounts>
}

function centerUrl(path: '' | '/counts', sp: URLSearchParams, workspaceIds?: string[]) {
  for (const id of workspaceIds ?? []) sp.append('workspaceId', id)
  const qs = sp.toString()
  return `/api/v1/review-inbox${path}${qs ? `?${qs}` : ''}`
}

/** The reader's reviews across every workspace they can read — or those named — in one queue,
 *  each row carrying its workspace. Same queues, search and order as one workspace's inbox. */
export function getReviewCenter(params: Omit<ReviewInboxParams, 'dataSourceId'> & { workspaceIds?: string[] } = {}): Promise<ReviewCenterPage> {
  const sp = new URLSearchParams()
  if (params.queue) sp.set('queue', params.queue)
  if (params.q?.trim()) sp.set('q', params.q.trim())
  if (params.author) sp.set('author', params.author)
  if (params.sort) sp.set('sort', params.sort)
  if (params.limit != null) sp.set('limit', String(params.limit))
  if (params.offset != null) sp.set('offset', String(params.offset))
  return vfetch<ReviewCenterPage>(centerUrl('', sp, params.workspaceIds))
}

export function getReviewCenterCounts(workspaceIds?: string[]): Promise<ReviewCenterCounts> {
  return vfetch<ReviewCenterCounts>(centerUrl('/counts', new URLSearchParams(), workspaceIds))
}

/** The reader looked at a review: it stops being unread, and their notifications of it are read. */
export function markReviewSeen(wsId: string, prId: string): Promise<void> {
  return vfetch<void>(`${base(wsId)}/merge-requests/${encodeURIComponent(prId)}/seen`, jsonBody({}))
}

// ============================================
// View- / data-source-scoped PR access (the canvas review layer)
// ============================================

/** PRs raised from a view (matched via the source branch's originating view). */
export function listViewPullRequests(
  wsId: string, viewId: string,
  params: { status?: string; limit?: number; offset?: number } = {},
): Promise<PullRequest[]> {
  const sp = new URLSearchParams()
  if (params.status) sp.set('status', params.status)
  if (params.limit != null) sp.set('limit', String(params.limit))
  if (params.offset != null) sp.set('offset', String(params.offset))
  const qs = sp.toString()
  return vfetch<PullRequest[]>(
    `${base(wsId)}/views/${encodeURIComponent(viewId)}/pull-requests${qs ? `?${qs}` : ''}`,
  )
}

/** All PRs against a data source (every view on it). */
export function listDataSourcePullRequests(
  wsId: string, dataSourceId: string,
  params: { status?: string; limit?: number; offset?: number } = {},
): Promise<PullRequest[]> {
  const sp = new URLSearchParams()
  if (params.status) sp.set('status', params.status)
  if (params.limit != null) sp.set('limit', String(params.limit))
  if (params.offset != null) sp.set('offset', String(params.offset))
  const qs = sp.toString()
  return vfetch<PullRequest[]>(
    `${base(wsId)}/data-sources/${encodeURIComponent(dataSourceId)}/pull-requests${qs ? `?${qs}` : ''}`,
  )
}

/** Active-PR counts for a view's indicator (from-this-view + on-its-data-source). */
export function getViewPrCounts(wsId: string, viewId: string): Promise<ViewPrCounts> {
  return vfetch<ViewPrCounts>(`${base(wsId)}/views/${encodeURIComponent(viewId)}/pull-requests/count`)
}

/** Edit a PR's title/description (review metadata). PATCH: omitted fields are untouched. */
export function updateMergeRequest(
  wsId: string,
  prId: string,
  data: { title?: string; description?: string },
): Promise<PullRequest> {
  return vfetch<PullRequest>(`${base(wsId)}/merge-requests/${prId}`, {
    method: 'PATCH',
    body: JSON.stringify(data),
  })
}
