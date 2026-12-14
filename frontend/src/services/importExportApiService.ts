/**
 * Import/Export API Service — the bulk CRUD surface for a data source's graph.
 *
 * Backend-driven by design (so the same flow is scriptable/automatable): the browser uploads a
 * file in parts to `…/graphs/{gid}/imports/uploads` (resumable, up to 10 GB; a script can instead
 * send the whole file as the body of `POST …/imports`), the server opens/appends a **draft**,
 * resolves + applies the rows onto it, and the changes become reviewable through the existing
 * draft diff/publish endpoints.
 * Export is symmetric: ask what an export would hold (the plan), then download it, a
 * re-importable artifact (a backup). The server's workers prepare a data source with version
 * control's export (up to 50 GB), and its download resumes; one without streams as it is read.
 *
 * Talks to the workspace-scoped versioning router, mirroring `versioningApiService`
 * (cookie + CSRF session via `fetchWithTimeout`, camelCase wire types).
 */
import { authFetch } from './apiClient'
import { fetchWithTimeout } from './fetchWithTimeout'
import { httpStatusOf } from './graphRequestFailure'
import { jobPollDelayMs } from '@/config/polling'
import { extractErrorMessageFromText } from '@/lib/errorMessage'

const base = (wsId: string) => `/api/v1/${wsId}/versioning`

export type ReconcileMode = 'upsert' | 'replace'
export type ImportFormat = 'ndjson' | 'csv' | 'tsv' | 'json' | 'xlsx'
export type JobStatus = 'pending' | 'running' | 'completed' | 'failed' | 'cancelled'

export interface ImportSummary {
  new: number
  updated: number
  unchanged: number
  deleted: number
  invalid: number
  auto_fixed?: number
  /** A replace: the replace guard's verdict — what it would delete and made, and the limits. */
  replaceGuard?: ReplaceGuardVerdict | null
  /** A failed job: why (`code`), what to do about it (`action`), the step it stopped in
   *  (`phase`: `nodes`, `edges`, `replace`, …) and, for `too_many_rows`, the most rows one import
   *  may carry (`limit`). */
  failure?: { code: string; action?: string | null; reason?: string; phase?: string | null; limit?: number } | null
  /** The rows the import refused: how many for each reason, and the first ones, with why. */
  refused?: RefusedRows | null
  /** A replace: the edges its node deletes took with them (an edge never outlives its ends). */
  edgesCascaded?: number
  /** Containment rows that moved their child under the parent they give (among `updated`), and
   *  the child's links to another parent those moves removed. */
  moved?: number
  linksRemoved?: number
  /** Copies of the relationships the rows matched (the same ends and type) that no row names: an
   *  add/update leaves them, a replace deletes them (among `deleted`). */
  parallelCopies?: number
  /** Containment rows held back until the rest of the file was in (alone they closed a loop or
   *  gave a second parent), and those that applied then; the rest were refused. */
  heldBack?: number
  landedOnRetry?: number
  /** An import that publishes itself (`autoPublish`): how its publish went. */
  publish?: ImportPublish | null
}

/** How an import's own publish went (`summary.publish`): `queued` while its publish job runs, then
 *  `published` (`commitId` and `revisionId`: the commit it landed as), `unchanged` (main held its
 *  changes already: `commitId` and `revisionId` are main's head, which holds them) or `skipped`
 *  (`reason`: why the draft waits for review). */
export interface ImportPublish {
  state: 'queued' | 'published' | 'unchanged' | 'skipped'
  /** The publish job, once one is queued. */
  jobId?: string
  commitId?: string | null
  revisionId?: number | null
  /** Why it was skipped, as the publish route would have refused it: `type`, `message`, … */
  reason?: string | { type?: string; message?: string; [k: string]: unknown } | null
  /** The refused rows it was published without (within `maxRefusedRows`). */
  refusedRows?: number
  /** How many times its draft pulled main to publish, when main moved while the file was imported. */
  pulls?: number
}

/** An import's report of the rows it refused (`summary.refused`). */
export interface RefusedRows {
  total: number
  /** How many for each reason: `no_key`, `invalid_type`, … */
  byCode: Record<string, number>
  /** The first rows refused, each with why. */
  rows: RefusedRow[]
  /** What to do about each reason it counts. */
  fixes?: Record<string, string>
  /** How many of them were node rows, and how many edge rows. */
  byKind?: Record<string, number>
  /** What one change of the import's would fix: `by_urn`, rows `identifier=prop.<name>,urn` would
   *  find by their urn (without the property, or whose urn is an item's that has none yet). */
  hints?: Record<string, number>
}

/** A row an import refused: where it is in the file, and why. */
export interface RefusedRow {
  /** The file's records counted from 0, whatever its format. */
  rowIndex: number
  kind: string
  label: string
  code: string
  reason: string
  /** Where it is, as its file shows it: a line (NDJSON, CSV, TSV), a sheet's row (Excel), an
   *  item of the array (JSON). */
  at?: RowAt | null
}

/** Where a row is in its file: lines and sheet rows count from 1, as editors and spreadsheets do;
 *  a JSON array's items from 0. */
export interface RowAt {
  line?: number
  sheet?: string
  row?: number
  item?: number
}

/** "line 12", "Edges row 7", "item 3" — or the row's place in the file, from 0. */
export function whereText(r: Pick<RefusedRow, 'rowIndex' | 'at'>): string {
  const at = r.at
  if (at?.sheet && at.row) return `${at.sheet} row ${at.row}`
  if (at?.line) return `line ${at.line}`
  if (at?.item != null) return `item ${at.item}`
  return `#${r.rowIndex}`
}

/** Where an import setting came from: the graph's own, its workspace's, or the platform's; `fork`:
 *  a fork matches by Entity ID where its parent's default is a property, which a fork can't match
 *  by yet. */
export type ImportSettingSource = 'data_source' | 'workspace' | 'platform' | 'fork'

/** The replace guard's verdict on a replace import, before it deletes anything. */
export interface ReplaceGuardVerdict {
  state: 'off' | 'passed' | 'overridden' | 'blocked'
  live: number
  deletes: number
  creates: number
  limits: { minLive: number; deleteFraction: number; createFraction: number }
  sources: Record<'minLive' | 'deleteFraction' | 'createFraction', ImportSettingSource>
  /** The refused rows that matched no entity, counted in `creates` as a row nothing found is. */
  refusedUnmatched?: number
  /** `keyed`: it deletes only what holds its property (`replaceScope=keyed`); absent, anything the
   *  file leaves out. */
  scope?: 'keyed'
}

export interface ExportSummary {
  nodes: number
  edges: number
  bytes: number
  /** While it runs: the passes over the records so far (a spreadsheet reads them all once for its
   *  columns, then again to write them); `nodes` and `edges` count the current pass. */
  passes?: number
}

export interface Job {
  jobId: string
  jobType: 'ingest' | 'export'
  status: JobStatus
  graphId: string
  branchId?: string | null
  reconcileMode?: ReconcileMode | null
  importFormat?: string | null
  summary?: ImportSummary | ExportSummary | null
  errorMessage?: string | null
  createdAt?: string
  completedAt?: string | null
  /** Queued for the server's import/export workers: how many jobs are ahead of it; else absent. */
  queuedAhead?: number | null
  /** A finished export: whether its file is still kept to download (it is for a day). */
  kept?: boolean
  /** The step it is on: `queued` while it waits, then an import's `parse`, `nodes`, `edges` and
   *  (an import that replaces) `replace`; null between them. */
  phase?: string | null
  /** Percent done (an export says how far it has got in its `summary` instead). */
  progress?: number | null
  /** An import's rows applied so far, of all it has (while parsing, `total` is the rows read). */
  processed?: number | null
  total?: number | null
  /** Each time a server takes the job up is one attempt: past the first, it resumed where an
   *  earlier one stopped. */
  attempt?: number | null
  /** Running, but its server stopped answering: another one is about to take it over. */
  stale?: boolean
  /** An import: what its rows found their entities by (`entity_id`, `urn`, `prop.<name>`, or
   *  `prop.<name>,urn`: a row without the property, or whose value no entity holds yet, by its urn). */
  identifier?: string | null
  /** A replace sent to delete past the replace guard's limits. */
  allowMassDelete?: boolean
}

/** "2 jobs ahead of it" for a job waiting its turn on the server's workers; null when it isn't. */
export function queuePosition(job: Job | null | undefined): string | null {
  const ahead = job?.queuedAhead
  if (ahead == null) return null
  if (ahead === 0) return 'It starts next.'
  return `${ahead} ${ahead === 1 ? 'job is' : 'jobs are'} ahead of it.`
}

/** "Applying the changes… 4,000 of 10,000 rows" for a running import, and a view package's export
 *  by its steps (the records written so far come from its `summary`); null when there is nothing
 *  to tell (not running, between steps, or another export: it tells its progress in its `summary`). */
export function jobProgressText(job: Job | null | undefined): string | null {
  if (job?.status !== 'running') return null
  const processed = (job.processed ?? 0).toLocaleString()
  const total = job.total ?? 0
  switch (job.phase) {
    case 'parse': return `Reading the file… ${total.toLocaleString()} rows so far`
    case 'nodes':
    case 'edges': return total ? `Applying the changes… ${processed} of ${total.toLocaleString()} rows` : 'Applying the changes…'
    case 'replace': return 'Removing what the file no longer holds…'
    case 'changes': return 'Preparing the list of changes…'
    case 'bundle': return 'Packing the views…'
    case 'data': {
      const written = job.summary as ExportSummary | null
      return written?.nodes || written?.edges
        ? `Writing the data… ${written.nodes.toLocaleString()} entities and ${written.edges.toLocaleString()} relationships so far`
        : 'Writing the data…'
    }
    default: return null
  }
}

/** Why a job takes longer than it might: its server stopped answering (it is `stale` until another
 *  takes it over), or one did and the job resumed where it left off (`attempt` past the first).
 *  Null for a job on its first run, and for one that ended. */
export function resumeNote(job: Job | null | undefined): string | null {
  if (!job || TERMINAL.includes(job.status)) return null
  if (job.stale) return 'The server running it stopped answering. Another one carries on from where it got to.'
  const attempt = job.attempt ?? 0
  // A queued job has not been taken up again yet: any attempt was an earlier run.
  if (job.status === 'pending') return attempt >= 1 ? 'It resumes where it left off.' : null
  return attempt > 1 ? `Resumed where it left off (attempt ${attempt}).` : null
}

export interface CreateImportResult {
  jobId: string
  branchId: string
  sourceUri: string
  status: JobStatus
}

export interface ImportPreviewRow {
  rowIndex: number
  kind: 'node' | 'edge'
  op?: string | null
  status?: string | null
  matchedEntityId?: string | null
  label?: string
  reasons?: string[]
  /** A refused row's reason, as a code (`no_key`, `end_not_found`, …). */
  code?: string | null
  /** A refused row: what to do about it. */
  fix?: string | null
  /** Where it is in its file. */
  at?: RowAt | null
  /** An applied relationship, named by its ends as the import left them (absent where it couldn't be). */
  edgeType?: string | null
  sourceName?: string | null
  sourceType?: string | null
  targetName?: string | null
  targetType?: string | null
}

/** One thing an import would remove, as its dry run names it: an entity by its name and type, a
 *  relationship by its ends. */
export interface ForecastRemoval {
  kind: 'node' | 'edge'
  entityId: string
  urn?: string | null
  name?: string | null
  entityType?: string | null
  edgeType?: string | null
  source?: string | null
  target?: string | null
  sourceName?: string | null
  sourceType?: string | null
  targetName?: string | null
  targetType?: string | null
}

/** What an import would do, from its dry run against the target as published: nothing written. */
export interface ImportForecast {
  summary: {
    new: number
    updated: number
    unchanged: number
    deleted: number
    invalid: number
    skipped?: number
  }
  /** The first rows that change something, or are refused (`op: 'invalid'`). */
  rows?: ImportPreviewRow[]
  /** The first of what it removes. */
  removals?: ForecastRemoval[]
  removalsTruncated?: boolean
  /** What goes with what it removes: a removed entity's relationships, and what it contains. */
  removedWith?: { nodes: number; edges: number }
  /** Its updates exported in another environment that share no earlier version with the target:
   *  nothing to merge from, so the file's values replace what's there. */
  unshared?: number
  /** More rows than a dry run reads: its import, into a draft, is its preview. */
  tooLarge?: boolean
}

/** The dry run of importing `file` (up to 8 MiB) into the graph: what it would add, update,
 *  remove and refuse, against what is published. 413 past the size; 422 for a file it can't
 *  read or one past the rows a dry run reads. */
export function validateImport(
  wsId: string,
  graphId: string,
  file: Blob,
  opts: { format: ImportFormat; reconcileMode?: ReconcileMode; replaceScope?: 'all' | 'keyed'; viewId?: string; identifier?: string; signal?: AbortSignal },
): Promise<ImportForecast> {
  const q = new URLSearchParams({ format: opts.format })
  if (opts.reconcileMode) q.set('reconcileMode', opts.reconcileMode)
  if (opts.replaceScope) q.set('replaceScope', opts.replaceScope)
  if (opts.viewId) q.set('viewId', opts.viewId)
  if (opts.identifier) q.set('identifier', opts.identifier)
  return authFetch<ImportForecast>(`${base(wsId)}/graphs/${graphId}/imports/validate?${q}`, {
    method: 'POST', body: file, signal: opts.signal, timeoutMs: 120_000,
  })
}

export interface ImportPreview {
  job: Job
  summary?: ImportSummary | null
  sample: ImportPreviewRow[]
  /** Where the next page starts (a rowIndex), or null after the last. */
  nextAfter?: number | null
  previewDownloadUrl?: string | null
  rejectedDownloadUrl?: string | null
}

export interface CreateImportOptions {
  format?: ImportFormat
  reconcileMode?: ReconcileMode
  /** Stack onto an existing working draft (repeat imports, like successive manual edits). */
  branchId?: string
  viewId?: string
  idempotencyKey?: string
  /** What the rows find their entities by: `entity_id`, `urn`, `prop.<name>` or `prop.<name>,urn`
   *  (the property, else the urn); the graph's when left out. */
  identifier?: string
  /** A replace: delete what the file leaves out even past the replace guard's limits. */
  allowMassDelete?: boolean
  /** How many refused rows the import may go on without: a count, a share (`0.5%`), or `-1`
   *  (any). Left out, the platform's (none, by default). */
  maxRefusedRows?: string
  /** A replace by a property: `keyed` deletes only the items that hold it (and edges between two
   *  of them) the file leaves out; `all`, the default, anything it leaves out. */
  replaceScope?: 'all' | 'keyed'
  /** Publish the draft the import opens once it has finished (not with `branchId`): it needs
   *  publish, or the Playground graph's maker. */
  autoPublish?: boolean
}

/** The statuses a job ends in. */
export const TERMINAL: JobStatus[] = ['completed', 'failed', 'cancelled']

/** Infer the import format from a file name; defaults to ndjson. */
export function inferFormat(fileName: string): ImportFormat {
  const ext = fileName.toLowerCase().split('.').pop() || ''
  if (ext === 'xlsx' || ext === 'xlsm') return 'xlsx'
  if (ext === 'csv') return 'csv'
  if (ext === 'tsv') return 'tsv'
  if (ext === 'json') return 'json'
  return 'ndjson'
}

// ── Resumable upload ─────────────────────────────────────────────────────────
// A large file goes up in parts, each its own request, several at once; a part that fails is sent
// again, and an upload interrupted by a dropped connection or a reload resumes where it stopped.

/** The most one import can be: a file read a row at a time (NDJSON, CSV, TSV) up to 10 GiB, a JSON
 *  array or Excel workbook (read whole) up to 100 MB. The server holds the same limits. */
export const MAX_IMPORT_BYTES = 10 * 1024 ** 3
export const MAX_WHOLE_FILE_IMPORT_BYTES = 100 * 1024 ** 2

export function importLimit(format: ImportFormat): number {
  return format === 'json' || format === 'xlsx' ? MAX_WHOLE_FILE_IMPORT_BYTES : MAX_IMPORT_BYTES
}

/** A file on its way up in parts, as the server describes it: how it is split, and what it has. */
export interface PartsUpload {
  uploadId: string
  size: number
  partBytes: number
  parts: number
  /** The parts that arrived whole: what a resumed upload doesn't send again. */
  received: number[]
  /** Where each part goes straight to the server's object store, when it hands such URLs out;
   *  otherwise every part goes through the server. */
  partUrls?: string[]
}

/** An import's file on its way up in parts. */
export interface ImportUpload extends PartsUpload {
  fileName: string
  format: string
  jobId?: string | null
}

const PART_CONCURRENCY = 3
const PART_ATTEMPTS = 5

const uploadsUrl = (wsId: string, graphId: string) => `${base(wsId)}/graphs/${graphId}/imports/uploads`

function createImportUpload(wsId: string, graphId: string, file: File, format: ImportFormat): Promise<ImportUpload> {
  return authFetch<ImportUpload>(uploadsUrl(wsId, graphId), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ fileName: file.name, size: file.size, format }),
  })
}

/** A part a presigned URL couldn't take: the browser couldn't send it there at all (`status` null —
 *  this site's Content-Security-Policy or the bucket's CORS block it before it leaves, as a bare
 *  TypeError every time; or the connection dropped), or the bucket refused it (403: the URL's
 *  signature expired, with the temporary credentials that made it). */
class DirectPartError extends Error {
  constructor(message: string, readonly status: number | null) {
    super(message)
  }
}

/** What a refusal says. An object store answers in XML (`<Error><Code>…</Code><Message>…`). */
function refusalText(text: string, fallback: string): string {
  const stored = /<Message>([^<]*)<\/Message>/.exec(text)?.[1]
  return stored ? `The file store refused part of the file: ${stored}` : extractErrorMessageFromText(text, fallback)
}

/** Send one part, retrying a dropped connection or a server error with backoff; a refusal (4xx,
 *  but for a timeout or a busy server) is final. `direct`: the URL is the object store's own
 *  (presigned), so it gets a bare request: no session cookies or CSRF token leave this site, and
 *  with no custom header the bucket's CORS needs to allow only the PUT itself. One that can't be
 *  sent there, or is refused for its signature, is a `DirectPartError`: it goes another way. */
async function putPart(url: string, blob: Blob, signal?: AbortSignal, direct = false): Promise<void> {
  for (let attempt = 1; ; attempt++) {
    // Cancelled between two parts: a request made now would never hear of it.
    if (signal?.aborted) throw signal.reason ?? new DOMException('Aborted', 'AbortError')
    let res: Response | null = null
    try {
      if (direct) {
        const timeout = new AbortController()
        const abort = () => timeout.abort()
        const timer = setTimeout(abort, 120_000)
        signal?.addEventListener('abort', abort)
        try {
          res = await fetch(url, { method: 'PUT', body: blob, credentials: 'omit', signal: timeout.signal })
        } finally {
          clearTimeout(timer)
          signal?.removeEventListener('abort', abort)
        }
      } else {
        res = await fetchWithTimeout(url, { method: 'PUT', body: blob, signal, timeoutMs: 120_000 })
      }
    } catch (err) {
      if (signal?.aborted) throw err
      if (direct) throw new DirectPartError(err instanceof Error ? err.message : String(err), null)
      if (attempt >= PART_ATTEMPTS) throw err
    }
    if (res?.ok) return
    if (direct && res?.status === 403) throw new DirectPartError(refusalText(await res.text(), res.statusText), 403)
    if (res && res.status < 500 && res.status !== 408 && res.status !== 429) {
      throw new Error(refusalText(await res.text(), res.statusText))
    }
    if (attempt >= PART_ATTEMPTS) throw new Error("Part of the file couldn't be sent. Try again: it resumes where it stopped.")
    await new Promise((r) => setTimeout(r, 1000 * 2 ** (attempt - 1)))
  }
}

/** A value this browser keeps for a later visit (localStorage); null when there is none, or no
 *  storage to keep it in. */
export function remembered(key: string): string | null {
  try { return localStorage.getItem(key) } catch { return null }
}

/** Keep `value` under `key` for a later visit; null forgets it. */
export function remember(key: string, value: string | null): void {
  try {
    if (value) localStorage.setItem(key, value)
    else localStorage.removeItem(key)
  } catch { /* private mode: nothing is picked up again after a reload */ }
}

/**
 * Send ``file`` up in parts, several at once, each retried, resuming an upload of it where it
 * stopped. ``key`` names the file as this browser remembers its upload (by name, size and
 * modification time, so the same file chosen again after a failure or a reload is found again);
 * ``find`` reads the remembered upload as the server holds it now (null, or a refusal, when it
 * can't be resumed: ``create`` starts another). ``partUrl`` says where part n goes through the
 * server, unless the upload names its own ``partUrls``. ``onProgress`` hears the bytes the server
 * holds so far. Returns the upload with every part sent; it stays remembered until the caller
 * forgets it (``remember(key, null)``), once done with it.
 *
 * The upload's own ``partUrls`` are used while they work. A URL the bucket refuses (403) was
 * signed with credentials that have since expired: the upload is read again (``find``) for fresh
 * ones, and the part sent again, once. A part that can't be sent to its URL at all (this site's
 * security policy or the bucket's CORS don't allow it) — or still is refused — goes through the
 * server instead, and so does every part after it: a misconfigured bucket slows an upload down,
 * never breaks it.
 */
export async function sendInParts<U extends PartsUpload>(file: File, opts: {
  key: string
  find: (uploadId: string) => Promise<U | null>
  create: () => Promise<U>
  partUrl: (uploadId: string, n: number) => string
  onProgress?: (sent: number, total: number) => void
  signal?: AbortSignal
}): Promise<U> {
  const earlier = remembered(opts.key)
  const found = earlier ? await opts.find(earlier).catch(() => null) : null
  const upload = found ?? await opts.create()
  remember(opts.key, upload.uploadId)

  const bytesOf = (n: number) => Math.min(upload.size, (n + 1) * upload.partBytes) - n * upload.partBytes
  const arrived = new Set(upload.received)
  let sent = [...arrived].reduce((sum, n) => sum + bytesOf(n), 0)
  opts.onProgress?.(sent, upload.size)
  const todo = Array.from({ length: upload.parts }, (_, n) => n).filter((n) => !arrived.has(n))
  let urls = upload.partUrls?.length ? upload.partUrls : null
  let renewing: Promise<void> | null = null
  /** Freshly signed URLs for the upload, read once however many parts asked (null: none). */
  const renew = (stale: string[]) => {
    if (urls !== stale) return Promise.resolve()             // renewed already, by another part
    renewing ??= opts.find(upload.uploadId)
      .then((u) => { urls = u?.partUrls?.length ? u.partUrls : null }, () => { urls = null })
      .finally(() => { renewing = null })
    return renewing
  }
  const sendPart = async (n: number, blob: Blob) => {
    for (let renewed = false; urls; renewed = true) {
      const using = urls
      try {
        return await putPart(using[n], blob, opts.signal, true)
      } catch (err) {
        if (!(err instanceof DirectPartError)) throw err
        if (err.status !== 403 || renewed) {
          urls = null
          break
        }
        await renew(using)
      }
    }
    await putPart(opts.partUrl(upload.uploadId, n), blob, opts.signal)
  }
  const sender = async () => {
    for (let n = todo.shift(); n !== undefined; n = todo.shift()) {
      const start = n * upload.partBytes
      await sendPart(n, file.slice(start, start + bytesOf(n)))
      sent += bytesOf(n)
      opts.onProgress?.(sent, upload.size)
    }
  }
  await Promise.all(Array.from({ length: PART_CONCURRENCY }, sender))
  return upload
}

/**
 * Send ``file`` (NDJSON) to the graph's resumable uploads, resuming one this browser remembers under
 * ``key`` — what a draft save too large for one request travels as (``saveGraphChangesInParts``).
 * The upload is the caller's to forget (``remember(key, null)``) once it is done with.
 */
export function sendNdjsonInParts(wsId: string, graphId: string, file: File, opts: {
  key: string
  onProgress?: (sent: number, total: number) => void
  signal?: AbortSignal
}): Promise<ImportUpload> {
  return sendInParts(file, {
    key: opts.key,
    find: (id) => authFetch<ImportUpload>(`${uploadsUrl(wsId, graphId)}/${id}`),
    create: () => createImportUpload(wsId, graphId, file, 'ndjson'),
    partUrl: (id, n) => `${uploadsUrl(wsId, graphId)}/${id}/parts/${n}`,
    onProgress: opts.onProgress,
    signal: opts.signal,
  })
}

/**
 * Import ``file`` through a resumable upload (``sendInParts``), then start the import from its
 * parts. The same file chosen again after a failure or a reload resumes the upload where it
 * stopped. ``onProgress`` hears the bytes the server holds so far.
 */
export async function importInParts(
  wsId: string,
  graphId: string,
  file: File,
  opts: CreateImportOptions & { onProgress?: (sent: number, total: number) => void; signal?: AbortSignal } = {},
): Promise<CreateImportResult> {
  const format = opts.format ?? 'ndjson'
  const key = `import-upload:${wsId}:${graphId}:${file.name}:${file.size}:${file.lastModified}:${format}`
  const upload = await sendInParts(file, {
    key,
    // One whose import is still under way (its answer was lost) is picked up: /complete answers
    // with that import, so nothing is sent again. One whose import has finished is done with: this
    // is a new import.
    find: async (id) => {
      const found = await authFetch<ImportUpload>(`${uploadsUrl(wsId, graphId)}/${id}`)
      if (!found.jobId) return found
      const job = await getImport(wsId, graphId, found.jobId).catch(() => null)
      return job?.status === 'pending' || job?.status === 'running' ? found : null
    },
    create: () => createImportUpload(wsId, graphId, file, format),
    partUrl: (id, n) => `${uploadsUrl(wsId, graphId)}/${id}/parts/${n}`,
    onProgress: opts.onProgress,
    signal: opts.signal,
  })

  const params = new URLSearchParams({ reconcileMode: opts.reconcileMode ?? 'upsert' })
  if (opts.branchId) params.set('branchId', opts.branchId)
  if (opts.viewId) params.set('viewId', opts.viewId)
  if (opts.identifier) params.set('identifier', opts.identifier)
  if (opts.allowMassDelete) params.set('allowMassDelete', 'true')
  if (opts.maxRefusedRows) params.set('maxRefusedRows', opts.maxRefusedRows)
  if (opts.replaceScope === 'keyed') params.set('replaceScope', 'keyed')
  if (opts.autoPublish) params.set('autoPublish', 'true')
  const created = await authFetch<CreateImportResult>(
    `${uploadsUrl(wsId, graphId)}/${upload.uploadId}/complete?${params.toString()}`, { method: 'POST' })
  remember(key, null)
  return created
}

export interface ImportSettingsValues {
  /** What an import's rows find their entities by when it names nothing else. */
  identifier: string
  /** The replace guard judges a scope of at least this many entities… */
  replaceMinLive: number
  /** …and refuses a replace that deletes at least this share of it… */
  replaceDeleteFraction: number
  /** …and creates at least this share as many again. */
  replaceCreateFraction: number
  /** A replace whose first rows find fewer than this share of entities stops there. */
  replaceMinMatchFraction: number
}

/** A property the graph's imports match by, and how far its index is caught up. */
export interface MatchingProperty {
  name: string
  status: 'building' | 'ready'
  seq: number
  current: boolean
  createdAt: string
}

/** What a graph's imports run under: its own settings over the platform's. */
export interface ImportSettings {
  dataSourceId: string | null
  overrides: { [K in keyof ImportSettingsValues]: ImportSettingsValues[K] | null }
  platform: ImportSettingsValues
  effective: ImportSettingsValues & { sources: Record<keyof ImportSettingsValues, ImportSettingSource> }
  /** The platform's switch: off, no replace is refused. */
  replaceGuard: boolean
  /** A fork's are its parent's: set them there. */
  followsParent: boolean
  matchingProperties: MatchingProperty[]
  maxMatchingProperties: number
}

export function getImportSettings(wsId: string, graphId: string): Promise<ImportSettings> {
  return authFetch<ImportSettings>(`${base(wsId)}/graphs/${graphId}/import-settings`)
}

export function getImport(wsId: string, graphId: string, jobId: string): Promise<Job> {
  return authFetch<Job>(`${base(wsId)}/graphs/${graphId}/imports/${jobId}`)
}

export function getImportPreview(wsId: string, graphId: string, jobId: string): Promise<ImportPreview> {
  return authFetch<ImportPreview>(`${base(wsId)}/graphs/${graphId}/imports/${jobId}/preview`)
}

/** A page of the rows an import refused, in file order, each with why and what to do: the rows
 *  after `after` (a rowIndex), or the first page. */
export async function getRefusedRows(wsId: string, graphId: string, jobId: string,
  after?: number | null): Promise<{ rows: RefusedRow[]; nextAfter: number | null }> {
  const q = new URLSearchParams({ refused: 'true' })
  if (after != null) q.set('after', String(after))
  const page = await authFetch<ImportPreview>(`${base(wsId)}/graphs/${graphId}/imports/${jobId}/preview?${q}`)
  return {
    rows: page.sample.map((r) => ({ rowIndex: r.rowIndex, kind: r.kind, label: r.label ?? '',
      code: r.code ?? 'invalid_row', reason: r.reasons?.[0] ?? '', at: r.at ?? null })),
    nextAfter: page.nextAfter ?? null,
  }
}

/** Refused rows as CSV, to fix in a spreadsheet: where each is, what it is, why, and what to do. */
export function refusedRowsCsv(rows: RefusedRow[], fixes: Record<string, string> = {}): string {
  const cell = (v: string | number) => {
    const text = String(v)
    return /[",\n\r]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text
  }
  const lines = [['where', 'rowIndex', 'kind', 'label', 'code', 'reason', 'fix'].join(',')]
  for (const r of rows) {
    lines.push([whereText(r), r.rowIndex, r.kind, r.label, r.code, r.reason, fixes[r.code] ?? '']
      .map(cell).join(','))
  }
  return lines.join('\n') + '\n'
}

export function listImports(wsId: string, graphId: string): Promise<Job[]> {
  return authFetch<Job[]>(`${base(wsId)}/graphs/${graphId}/imports`)
}

/** An import queued or running, as the workspace's list of them says. */
export interface RunningImport extends Job {
  dataSourceId?: string | null
  branchName?: string | null
  branchOwner?: string | null
  /** The view to open its draft in: the draft's own, else the one the import was scoped to. */
  viewId?: string | null
  /** Who started it (else its draft's owner), and their name. */
  startedBy?: string | null
  startedByName?: string | null
}

/** The imports queued or running in a workspace, oldest first — into one graph, or one draft, when
 *  given — with how far each has got and who started it. */
export function listRunningImports(wsId: string, scope: { graphId?: string; branchId?: string } = {}): Promise<RunningImport[]> {
  const q = new URLSearchParams()
  if (scope.graphId) q.set('graphId', scope.graphId)
  if (scope.branchId) q.set('branchId', scope.branchId)
  const qs = q.toString()
  return authFetch<RunningImport[]>(`${base(wsId)}/imports${qs ? `?${qs}` : ''}`)
}

export function getExport(wsId: string, graphId: string, jobId: string): Promise<Job> {
  return authFetch<Job>(`${base(wsId)}/graphs/${graphId}/exports/${jobId}`)
}

/** Direct download URL for a completed export (browser sends the session cookie). */
export function downloadExportUrl(wsId: string, graphId: string, jobId: string): string {
  return `${base(wsId)}/graphs/${graphId}/exports/${jobId}/download`
}

/** URL for a prepopulated starter template (columns + a few real/example rows). */
export function templateDownloadUrl(wsId: string, graphId: string, format: ImportFormat = 'csv'): string {
  return `${base(wsId)}/graphs/${graphId}/imports/template?format=${format}`
}

/** Trigger a browser download with an explicit filename (so the extension is always correct —
 *  the browser otherwise falls back to the URL segment, which has no extension). */
export function triggerBrowserDownload(url: string, filename: string): void {
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  a.rel = 'noopener'
  document.body.appendChild(a)
  a.click()
  a.remove()
}

/** Detect a file's import format. An unambiguous extension wins; otherwise (none after a download,
 *  or an unknown one) the CONTENT decides: a "PK" zip signature is a workbook, and the first
 *  non-whitespace character tells a JSON array (`[`) from json-lines (`{`) — never a JSON.parse of
 *  the first line, which a single-line array longer than the read truncates. Else tsv when the
 *  first line has a tab and no comma, otherwise csv. */
export async function detectFormat(file: File): Promise<ImportFormat> {
  const ext = file.name.toLowerCase().split('.').pop() || ''
  if (ext === 'json') return 'json'
  if (ext === 'ndjson' || ext === 'jsonl') return 'ndjson'
  if (ext === 'csv') return 'csv'
  if (ext === 'tsv' || ext === 'tab') return 'tsv'
  if (ext === 'xlsx' || ext === 'xlsm') return 'xlsx'
  try {
    const sig = new Uint8Array(await file.slice(0, 4).arrayBuffer())
    if (sig[0] === 0x50 && sig[1] === 0x4b) return 'xlsx'   // "PK" → an Excel workbook
    const head = (await file.slice(0, 8192).text()).replace(/^\uFEFF/, '')
    const first = head.trimStart()[0]
    if (first === '[') return 'json'
    if (first === '{') return 'ndjson'
    const firstLine = (head.split(/\r?\n/).find((l) => l.trim().length > 0) || '').trim()
    return firstLine.includes('\t') && !firstLine.includes(',') ? 'tsv' : 'csv'
  } catch { /* unreadable — fall back to the name */ }
  return inferFormat(file.name)
}

/** What an export would hold, asked before downloading it (`/exports/plan`, `/graph/export/plan`). */
export interface ExportPlan {
  format: ImportFormat
  /** `null` when too many to count quickly. */
  nodes: number | null
  edges: number | null
  /** Counted exactly; otherwise an estimate (or unknown). */
  exact: boolean
  /** `true` when there is nothing to export; `null` when that isn't known yet. */
  empty: boolean | null
  /** Why this format can't hold the export (an Excel sheet stops at 1,048,575 rows), if it can't. */
  formatLimit: string | null
  /** A view-scoped export: how many entities the view places, how many were found, how many it
   *  holds with their contents (`found` and `entities` are null when they take too long to find).
   *  `placements: 0` means the view places none, so the whole data source is exported. */
  view?: { viewId: string; placements: number; found: number | null; entities: number | null } | null
}

/** Which data an export reads. A version-controlled data source exports from its versioned graph
 *  (`graphId`): published, a draft (`branchId`), Published as it was at a past revision
 *  (`asOfSeq`), one view's entities (`viewId`), or chosen entities (`ids`: entity ids, URNs, or
 *  `gv:<entity id>` as the canvas names them), with everything inside them when `withChildren`;
 *  and only entities of some types (`types`, entity type ids), with the relationships whose ends
 *  both are. One without version control (`graphId` null) exports its whole live graph, a cold
 *  copy. */
export interface ExportTarget {
  wsId: string
  dataSourceId: string
  graphId: string | null
  viewId?: string
  branchId?: string
  asOfSeq?: number
  ids?: string[]
  withChildren?: boolean
  types?: string[]
}

function exportQuery(target: ExportTarget, format: ImportFormat, extra: Record<string, string | undefined> = {}): string {
  const q = new URLSearchParams({ format })
  if (!target.graphId) q.set('dataSourceId', target.dataSourceId)
  if (target.graphId && target.viewId) q.set('viewId', target.viewId)
  if (target.graphId && target.branchId) q.set('branchId', target.branchId)
  else if (target.graphId && target.asOfSeq != null) q.set('asOfSeq', String(target.asOfSeq))
  if (target.graphId && target.ids?.length && target.withChildren) q.set('withChildren', 'true')
  if (target.graphId && target.types?.length) q.set('types', target.types.join(','))
  for (const [k, v] of Object.entries(extra)) if (v) q.set(k, v)
  return q.toString()
}

/** The chosen entities travel in the body: there can be more than a URL holds. */
function selectionBody(target: ExportTarget): RequestInit {
  return target.graphId && target.ids?.length
    ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ids: target.ids }) }
    : {}
}

function exportBase(target: ExportTarget): string {
  return target.graphId
    ? `${base(target.wsId)}/graphs/${target.graphId}/exports`
    : `/api/v1/${target.wsId}/graph/export`
}

export function planExport(target: ExportTarget, format: ImportFormat): Promise<ExportPlan> {
  const body = selectionBody(target)
  return authFetch<ExportPlan>(`${exportBase(target)}/plan?${exportQuery(target, format)}`,
    body.body ? { method: 'POST', ...body } : undefined)
}

export interface CreateExportResult {
  jobId: string
  resultUri: string
  status: JobStatus
}

/** What an export file carries beyond its records: empty property columns to fill (`props`), its
 *  name, and (`withPath`) each entity's parent and path, informational columns an import ignores
 *  (`lib/ancestryColumns`). */
export interface ExportFileOptions {
  props?: string[]
  filename?: string
  withPath?: boolean
}

function fileQuery(opts: ExportFileOptions): Record<string, string | undefined> {
  return {
    props: opts.props?.length ? opts.props.join(',') : undefined,
    filename: opts.filename,
    withPath: opts.withPath ? 'true' : undefined,
  }
}

/** Have the server prepare an export of a data source with version control: its workers write
 *  the file, then `downloadExportUrl` downloads it, a download the browser can resume. Follow it
 *  with `getExport`. Sent again with the same `idempotencyKey`, it answers with the job the first
 *  one started rather than start another. */
export function createExport(
  target: ExportTarget, format: ImportFormat, opts: ExportFileOptions = {}, idempotencyKey?: string,
): Promise<CreateExportResult> {
  return authFetch<CreateExportResult>(
    `${exportBase(target)}?${exportQuery(target, format, { ...fileQuery(opts), idempotencyKey })}`,
    { method: 'POST', ...selectionBody(target) })
}

/** Stop an export that hasn't ended: its creator may, or a manager. Answers with its job, wherever
 *  it ended (one that finished just before is left finished). */
export function cancelExport(wsId: string, graphId: string, jobId: string): Promise<Job> {
  return authFetch<Job>(`${base(wsId)}/graphs/${graphId}/exports/${jobId}/cancel`, { method: 'POST' })
}

/** The streamed download itself: a plain GET the browser saves as it arrives (the session cookie
 *  authenticates it), so a file of any size never passes through this page's memory. */
export function exportStreamUrl(
  target: ExportTarget, format: ImportFormat, opts: ExportFileOptions = {},
): string {
  return `${exportBase(target)}/stream?${exportQuery(target, format, fileQuery(opts))}`
}

/** A failed poll worth asking again: all but a refusal. A dropped connection, a client timeout and
 *  a web pod restarting (502/503) are asked again, as is an error that carries no status at all.
 *  Final at once: a session that ended (the fetch layer already tried to renew it) and a refusal
 *  whose status the error carries (`authFetch`'s and the services' own errors do): a 4xx, but for
 *  a timeout or a busy server. */
function isTransientPollError(err: unknown): boolean {
  if (err instanceof Error && err.message === 'Session expired') return false
  const status = httpStatusOf(err)
  return status == null || status >= 500 || status === 408 || status === 429
}

/** Resolves once the hidden tab is shown, or the signal aborts. */
export function whileHidden(signal?: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    const check = () => {
      if (document.hidden && !signal?.aborted) return
      document.removeEventListener('visibilitychange', check)
      signal?.removeEventListener('abort', check)
      resolve()
    }
    document.addEventListener('visibilitychange', check)
    signal?.addEventListener('abort', check)
  })
}

/** Resolves after `ms`, or as soon as the signal aborts. */
function pause(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    const done = () => {
      clearTimeout(timer)
      signal?.removeEventListener('abort', done)
      resolve()
    }
    const timer = setTimeout(done, ms)
    signal?.addEventListener('abort', done)
  })
}

/**
 * Poll a job until it ends (or the signal aborts, which rejects with an `AbortError`), every
 * `jobPollDelayMs`: often while it may still be a short job, then less. Read-only and cheap for
 * the server, but every open dialog does it, so it also stops asking while the tab is hidden and
 * asks at once when it is shown again.
 *
 * A failed poll doesn't stop the job, which runs on the server's workers whatever this sees: a
 * transient failure (see `isTransientPollError`) is asked again until the job has gone unanswered
 * for `patienceMs` (counted while the tab is shown), and only then is it this poll's error.
 *
 * `until` says when what is followed is done, for one that isn't a job (a package upload being
 * checked); a job is done once it ended.
 */
export async function pollJob<J extends { status: string }>(
  fetcher: () => Promise<J>,
  opts: {
    onTick?: (job: J) => void
    signal?: AbortSignal
    patienceMs?: number
    until?: (job: J) => boolean
  } = {},
): Promise<J> {
  const { signal, patienceMs = 120_000, until = (job: J) => TERMINAL.includes(job.status as JobStatus) } = opts
  const aborted = () => new DOMException('aborted', 'AbortError')
  let answeredAt = Date.now()
  for (let tick = 0; ; tick++) {
    if (typeof document !== 'undefined' && document.hidden) {
      await whileHidden(signal)
      answeredAt = Date.now()          // a hidden tab wasn't asking: its silence isn't the job's
    }
    if (signal?.aborted) throw aborted()
    let job: J | null = null
    try {
      job = await fetcher()
      answeredAt = Date.now()
    } catch (err) {
      if (signal?.aborted) throw aborted()
      if (!isTransientPollError(err) || Date.now() - answeredAt >= patienceMs) throw err
    }
    if (signal?.aborted) throw aborted()
    if (job) {
      opts.onTick?.(job)
      if (until(job)) return job
    }
    await pause(jobPollDelayMs(tick), signal)
  }
}
