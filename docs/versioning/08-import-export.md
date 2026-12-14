# 08 — Import / Export

> **Audience & scope.** Engineers building or operating bulk data flows into and out of a versioned
> graph, and architects assessing how bulk CRUD stays safe at scale. Covers the import/export
> vertical end to end: the draft-based thesis, the parse→resolve→apply pipeline, identity &
> idempotency, reconcile modes, the tabular column model, format adapters, view-scoped export, the
> object store, and the honest limits. See [`README.md`](README.md) for the glossary and
> [03 — Branching, Commits & Merge](03-branching-commits-merge.md) for the draft/`apply_ops`
> primitives this builds on.

**TL;DR.** Bulk import/export is deliberately **not** a separate write path — it is *the manual
draft flow at scale*. Every import opens (or appends to) the user's working **draft** branch; a
worker parses the file, resolves each row against the draft's composed state, and applies the
changes via the same `apply_ops` the canvas uses. The result is **reviewed and published through the
normal draft diff/PR workflow** — the import/export service never writes `main` itself. Export is
symmetric: it reads a branch's state a page at a time and streams it out as a downloadable,
re-importable file (a backup), lossless enough that an unchanged round-trip resolves to **zero
changes**.

---

## 1. The thesis: bulk = the manual flow at scale

The design goal was that loading 50,000 rows should be **governed exactly like editing one node**:
isolated on a draft, validated against the ontology, previewed, reviewed, and published — never a
privileged side-door that mutates the shared graph directly.

> **Decision.** An import **opens/append s a draft and applies rows via `apply_ops(branch_id=draft)`**,
> then hands off to the existing review/publish/PR flow. `ImportExportService` *never writes `main`*
> (`import_export/service.py:6-7`; `import_worker.py:1-14`). Consequences: repeated imports **stack on
> one draft** like successive manual edits; a bad import is discarded by abandoning the draft; every
> imported change shows up in the same Changes panel and diff as hand edits; and the import worker
> reuses the engine's ontology gate, edge integrity, cascade-delete, and 3-way merge for free.

The vertical is **independent of the aggregation/ingestion worker** — it copies that stateless
worker *pattern* (a `graphver.jobs` row with traceability metadata, resumable phases) but imports
none of it and drives the versioning service instead (`import_worker.py:1-6`).

```mermaid
graph LR
    subgraph Client
      F["File (csv/tsv/ndjson/json/xlsx)"]
    end
    subgraph Import["Import (async job on a DRAFT)"]
      EP["POST /imports/uploads<br/>(16 MiB parts, resumable)<br/>or POST /imports (raw body)"]
      OS[("Object store<br/>ws/ds/graph/job/source.ext")]
      P["parse → normalize<br/>→ import_rows (cursor)"]
      R["resolve_rows<br/>match + field-diff + ontology gate"]
      A["apply_ops(branch=draft)<br/>in IMPORT_COMMIT_WINDOW windows"]
    end
    subgraph Review["Existing draft workflow"]
      D["draft-vs-main diff<br/>+ Changes panel"]
      PUB["Publish / MR / PR"]
    end

    F --> EP --> OS --> P --> R --> A --> D --> PUB

```

> **Invariant.** Imported changes are **committed on the draft, not staged** — the worker calls
> `apply_ops`, which writes version rows and a commit. So the review handoff is the **Changes**
> (committed diff) surface, not the unsaved staged-changes panel. See
> [07 — Frontend Integration](07-frontend-integration.md).

---

## 2. Job model & dispatch

A job is a row in `graphver.jobs` (`job_type ∈ ingest | export`) carrying full traceability —
workspace, data source, provider, graph, the draft `branch_id`, `reconcile_mode`, `import_format`,
`scope_view_id`, `field_scope` (export options / import field allow-list), `source_uri`/`result_uri`
artifact keys, `as_of_seq`, and a `summary` JSON tally (see the `JobORM` definition in
[02 — Data Model](02-data-model.md)). Staging rows live in the plain (non-partitioned) `import_rows`
table, keyed by `job_id` + `row_index`.

**Create.** `ImportExportService.create_import_job` (`service.py:61-106`) opens a fresh `"Import"`
draft via `open_draft` when no `branch_id` is supplied, or **stacks onto an existing draft** when one
is (`service.py:86-88`). It inserts the `JobORM` row and mints a self-describing `source_uri`
(`{ws}/{ds}/{graph}/{job}/source.<fmt>`) for the caller to stream the upload into
(`service.py:102-105`).

**Dispatch.** The endpoint stores the job's inputs (it streams the upload into the object store),
then queues the job with `ImportExportService.start_import` / `start_export` / `start_publish`
(`service.py`): the job stays `pending`, in phase `queued`, and the endpoint reports `pending`. A
job is queued only once its inputs are stored, so no worker takes one whose upload is still
arriving. **The web tier never runs a job.** `GRAPHVER_TRANSFER_INPROCESS` is gone (a process that
still finds it set logs a WARNING); jobs run on the versioning worker's **transfer lane** (§2a), so
a large import or export never shares a web pod's CPU, memory or event loop with requests, and
neither a web restart nor gunicorn's 120 s worker timeout touches it.

**Claim.** Each transfer-lane process runs `GRAPHVER_TRANSFER_SLOTS` (2) jobs at a time, plus one
slot kept for `package_inspect` jobs so an inspection never waits behind a long import. A slot
claims through `job_lease.claim`: one transaction, `FOR UPDATE … SKIP LOCKED`, so a job goes to one
worker however many pods poll. Inspections go first and publishes (a draft's, or its review's
merge) next, since someone is waiting on each. Then comes the oldest job of a workspace running
fewer than `GRAPHVER_JOBS_PER_WORKSPACE` (2), so one tenant queueing fifty imports does not hold
every slot, and within it of a person running fewer than `GRAPHVER_JOBS_PER_USER` (1), so one
person's ten large imports do not hold the workspace's share while a colleague's export waits. A
job is the person's who asked for it (an export, a publish), or, for an import, its draft owner's.
Both shares are soft: with nobody else waiting, those jobs still run. Every claim adds one to the
job's `retry_count`, its **epoch**, so (job id, epoch) names exactly one owner.

**Lease and fencing.** While a job runs, a heartbeat thread in its process (`LeaseKeeper`) touches
its `updated_at` every `GRAPHVER_INGEST_HEARTBEAT_SECS` (30 s), off the event loop, so a busy
window cannot starve it. Every write a job makes to its own row (a checkpoint, the finish, a
failure) is conditional on (id, epoch, `running`), and a checkpoint commits in the same
transaction as the work it records. A job silent for `GRAPHVER_INGEST_STALE_SECS` (120 s), because
its pod was killed or ran out of memory, is **taken over** by the next claim. If the old owner was
only slow, its next checkpoint is refused, that window rolls back, and its finish does nothing. A
job taken over more than `max_retries` (3) times fails instead ("The worker running this job
stopped 4 times…"), so it can't take a fifth worker down with it.

**Resume.** A job that is taken over or handed back carries on according to its type:

- **Import** resumes from its cursor (`last_cursor`): `parse:<n>` (n rows staged), `node:<row>` /
  `edge:<row>` (windows applied up to that staged row), `replace` (the replace's deletes, run
  again whole), `held:<row>` (the retry of the rows held back, §3g, up to that row). It redoes at
  most one window, `IMPORT_COMMIT_WINDOW` (10,000) rows (`import_worker.py`).
- **Export** starts over and writes to a key of its own attempt (`…/export-e<epoch>.<ext>`), so an
  old owner still writing cannot interleave with it; the finish points `result_uri` at the file of
  the attempt that finished (`export_worker.py`).
- **Publish** is safe to run again: a draft an earlier attempt already merged is not published
  twice, and only what follows a publish runs again (`run_publish`). A publish turned away because
  the graph is busy (a refusal its hook marks `retryable`, such as **503 `lock_busy`** while
  another publish, revert or repair holds main) is asked again, after 1 s doubling to
  `GRAPHVER_BOOTSTRAP_RETRY_MAX_DELAY_SECS` (30), for up to `GRAPHVER_BOOTSTRAP_RETRY_BUDGET_SECS`
  (600) and with its lease checked between tries (`_publish_once`), rather than failing and handing
  the draft back: several imports into one graph publish one after another.
- An import staged by a worker from before leases (rows in `import_rows` but no cursor) fails with
  "The job stopped before it finished… Start it again." instead: nothing records how far it got.

**Stop.** A stopping worker (a rollout, a scale-down) takes no more jobs and gives its running
ones `GRAPHVER_DRAIN_SECS` (40) to hand themselves back at a window boundary, `pending` again with
the cursor kept; then it cancels the rest and hands them back too. The manifests allow 60 s for
this (`terminationGracePeriodSeconds`; compose `stop_grace_period`), and the next worker resumes
them.

**Status.** `get_job` is read-only. For a queued job it reports `queuedAhead`, the jobs queued
before it in the same slot, and the dialogs say "Waiting to start… 2 jobs are ahead of it." For
every job it reports `phase`, `progress`, `processed`/`total`, `attempt` (the epoch) and `stale`:
running, but silent past `GRAPHVER_INGEST_STALE_SECS`, so its worker died and another will take it
over. A silent job is no longer reported failed. The transfer lane's `JobReaper` runs every minute
and fails what nothing will run: a job queued past `GRAPHVER_TRANSFER_QUEUE_TIMEOUT_SECS` (6 hours)
while no job of the lane was claimed or beat in that time (meaning no transfer lane is running; a
job waiting behind busy workers waits its turn), and a job whose upload never finished (pending
with no phase for an hour). An export job also takes one of its pod's export turns
(`GRAPH_EXPORT_CONCURRENCY`, 2), so raise the two together.

`_run_safe` wraps every run. An exception other than losing the lease marks the job `failed` with
an `error_message`, through the same fenced write, so the failure is durable on the job row and a
superseded worker's failure changes nothing.

The service is wired as a singleton (`get_import_export_service`, `versioning.py:1964-1972`) with two
injected resolvers so the worker stays decoupled from the management DB: a **scope resolver**
(view-scope for scoped export/replace) and an **ontology resolver** (live valid types for the
per-row gate). An import reads the ontology as it reads the node identity: a fault is waited out
(`Lease.retry_transient`), then fails the job, resumably, rather than run it without the gate. The
import template and record schema go without it instead, saying less.

### 2a. Where the jobs run: the worker lanes

`python -m backend.app.services.versioning` runs the lanes `GRAPHVER_WORKER_LANES` names
(comma-separated; all three by default, and an unknown name stops it from starting):

| Lane | Runs | Helm and k8s base | Compose |
|---|---|---|---|
| `projection` | FalkorDB projection, idle-draft sweep, the object-store and staged-row sweeps, cache eviction | `versioning-worker`, 1 replica | `versioning-worker` |
| `transfer` | import, export and publish jobs (2 slots), the `package_inspect` slot, `JobReaper` | `versioning-transfer`, HPA 2–8 at 70 % CPU, scale-down after 15 quiet minutes | `versioning-jobs` (`transfer,bootstrap`) |
| `bootstrap` | "Enable version control" jobs (2 slots; at most `GRAPHVER_BOOTSTRAP_PER_PROVIDER`, 2, at once per FalkorDB provider fleet-wide), purges, the undo-window reaper | `versioning-bootstrap`, 2 replicas | `versioning-jobs` |

Every lane pod carries the label `synodic.io/lane`, mounts a 12Gi `emptyDir` as `TMPDIR` for its
spool files, and gets 60 s to stop. Each process sizes its versioned-store pool for its lanes
(`config.lane_pool_size`) unless `GRAPHVER_POOL_SIZE` is set. The lanes must resolve the same object
store and database as the web tier, because the web tier stores an upload and a lane reads it back:

- **Helm:** every lane reads the ConfigMap and Secret viz-service reads; `config.objectStore` sets
  `OBJECT_STORE_*` for both.
- **k8s base:** set `OBJECT_STORE_*` in `common-config`, which both tiers read, never in
  `viz-config` alone.
- **Compose:** the two services share one environment block.

> **Deploy the lanes, or nothing runs.** A deployment without the transfer lane queues imports,
> exports and publishes that never start, and has no `JobReaper` to time them out. System status
> reports the oldest claimable job per lane (`bootstrapJobs.lanes`), so a missing lane shows up
> there as a backlog that only grows. In development, `SYNODIC_ROLE=dev` with
> `GRAPHVER_PROJECTION_INPROCESS=1` runs the lanes inside the API process; on any other role that
> setting is ignored. The quickstart (`docker-compose.quickstart.yml`, SQLite) runs no
> versioning worker, so versioning, and with it these jobs, is not part of the quickstart.

> **Upgrading from the single worker.** Roll it over in one release. Apply the migrations, scale the
> old `versioning-worker` to 0 (on Helm, roll the web tier first, so nothing still runs jobs
> in-process), then start the three lanes. Jobs the old workers left running are taken over once
> they go silent. An import that had already staged rows fails with "Start it again".

---

## 3. The import pipeline (parse → resolve → apply)

`ImportWorker.run` (`import_worker.py:100-116`) executes three phases, all parameters read from the
`JobORM` row.

### 3a. Parse

`_parse` streams the file through the format adapter's `parse`, calls `normalize(raw, kind)` per
record, and stages the rows in `import_rows`, each with its payload beside it in
`import_row_payloads`, 2,000 at a time (`_PARSE_BATCH`, one statement for both tables):
**the whole file is never buffered** (except the formats read whole; see §7). The file is one object,
or a resumable upload's parts read in order as one stream (`uploads.open_source`, §3d). Records whose
`kind` is neither `node` nor `edge` are skipped, never fatal. A JSON array or an Excel workbook larger
than `IMPORT_WHOLE_FILE_MAX_BYTES` (100 MB) is refused, whatever the file was declared as.

> **Upgrading and rolling back.** `import_rows.raw` stays NULL for every row staged this way, and a
> row staged already resolved (§3f) has no payload at all, so its readers take NULL as `{}`. A
> worker from a release before `20261206_1000_gv_import_payloads` can't read these rows: don't run
> one beside this release while imports run. To go back to it, stop this release's versioning
> workers, then downgrade to `20261205_1000_gv_heads_identity`, which copies the payloads back into
> `raw` ([Migrations](/docs/migrations#the-heads-identity-and-the-staged-import-rows)).

Before parsing a non-xlsx file, `_reject_binary` sniffs the first chunk for a ZIP (`PK\x03\x04`) or
OLE (`\xd0\xcf\x11\xe0`) magic and fails fast with a friendly *"this is an Excel workbook — Save As
CSV"* message — a very common mistake that would otherwise parse into garbage rows. xlsx is exempt
(it *is* a PK zip and its adapter reads it natively).

### 3b. Resolve, a window at a time

`_resolve_and_build` works through the staged rows in windows of `IMPORT_COMMIT_WINDOW` (10,000):
**every node window first, then every edge window**, so an edge finds a node any row of the file
creates, even a later one. A window looks up **only what its own rows name** in the draft's composed
state (`snapshot.py`, the export's reader): nodes by `entity_id`, `urn` and `qualifiedName`, the
live edges between its endpoints, and those entities' current payloads. The windows before it are
already applied, so it sees them too. Nothing loads the whole graph or the whole file, so memory
stays flat: 200,000 rows into a draft of a 200,000-node graph peak at about 490 MB, where the
whole-state importer (~4.4 KB per entity) reached 1.4 GB.

**Each lookup costs what its window names, not what the graph's history holds.** The draft's state,
and main's at the draft's base, are read from their branch's `entity_heads` by primary key, then the
version rows by id; only an entity changed after the seq a layer is pinned at is probed in the log,
one backward index probe each (`VersionLayer.lookup`). Nodes are found by urn and `qualifiedName`,
and an edge row by the exact pair of ends it names (`edges_by_pairs`, one probe per pair), through
the heads' identity indexes ([02 · Data model](02-data-model.md), `entity_heads`). These lookups
used to read every version ever written of each id, urn or source, on every branch, and every
round trip (export, edit every row, import, publish) adds two versions of each entity it changes,
so each import of a graph took longer than the one before. A layer pinned behind its branch's head
(main moved on since the draft's base) corrects what the heads say by what the branch changed since
(`Snapshot._correction`); past `GRAPHVER_HEADS_CORRECTION_MAX` (50,000) changed entities, and on a
graph whose heads are not yet backfilled, its keys are sought in the log as before.

Each window goes through `resolve_rows` (`resolve.py`) — a **pure, deterministic** function (the id
minter is injected) that returns `(ops, resolutions)`:

- **What a row may name its entity by** is the import's **`identifier`** (`?identifier=` on
  `POST …/imports`, `…/imports/uploads/{id}/complete` and `…/imports/validate`; kept on the job as
  `jobs.identity_strategy`, and so by a resumed job; `identifier.py`). Unnamed, it is the graph's
  default, [Match rows by](/guide/versioned-graph-settings#imports-identifier) as it resolves for the graph (see [Import
  settings](#import-settings)). Whichever it is, an entity's id never changes: the identifier only says how a row finds
  it.

  | `identifier` | A node row finds its entity by | An edge's end, by |
  |---|---|---|
  | `entity_id` (default) | its `entity_id` (this graph's) → its pointers → a field its type matches imports by → `qualifiedName` (a row with no urn) | `source_entity_id` → `sourceUrn` and `source.<identifier>` → `source.<key>` → `sourceQualifiedName` |
  | `urn` | its `entity_id` (this graph's) → its `urn`; nothing else | `source_entity_id` → `sourceUrn` |
  | `prop.<name>` | its `entity_id` (this graph's) → its value of the property `<name>`, such as `prop.external_id`; nothing else | `source_entity_id` → `source.<name>`; without it, a `source_entity_id` that names no node of the graph or the file, read as the value (an edges-only file names its ends so) |
  | `prop.<name>,urn` | as `prop.<name>`; a row without the property → its urn, as `urn` finds it (its own urn, the id derived from it, a second name this job gave it; a new node takes the id its urn derives); a row whose value no node holds yet → its urn too, and the node takes the value, so the next import finds it by it. Its urn naming another node than its value refuses it (`two_entities`); a value several nodes hold is settled by its urn when the urn's node is one of them | `source_entity_id` → `source.<name>` (or `source_entity_id` read as the value, as `prop.<name>` reads it), else (no value, or one no node holds) `sourceUrn` |

  Any other `entity_id` is the file's own: it links the file's rows (an edge to a node) and nothing
  more. A 422 (`invalid_identifier`) says what a request may name. `prop.<the data source's
  identifier property>` is `urn`, which that property holds.
- **A matching property's index** (`keys.py`; `graphver.entity_keys`, `graphver.key_index`) finds
  rows by `prop.<name>`, as Dataverse's alternate keys and Salesforce's external ids do:
  - **Built** by the first import that names the property, from main's live nodes a page at a time,
    before its first window: minutes at a million nodes. Every later import reads only main's
    version log since the index's watermark first, so a node made or edited on the canvas is found
    by its value, never made again. No write path changes.
  - **One value, one node.** A value two live nodes hold refuses the rows naming it
    (`duplicate_value`, naming them), and never guesses. A row matched by its `entity_id` whose
    value is another node's is refused (`two_entities`).
  - **A changed value is a new key**: a row with the old value creates a node. To keep the node, send
    its `entity_id` with the new value once. By `prop.<name>,urn`, a row whose value no node holds
    yet, with a urn a node has, finds that node by its urn instead: the node keeps its id and takes
    the value, so the next import finds it by the value.
  - **A deleted node keeps its last value**, so a row naming it again brings it back under its id.
  - A new node's id is `urn:uuid:` v5 of the identity scope, the property and its value
    (`key_pointer_id`), or a v7 when a live node holds that id; it keeps the value, and its row's
    urn. A urn a live node holds, or a node an earlier row of the file makes, refuses the row
    (`two_entities`, naming that node): one urn is never two nodes', and to change that node's
    value its row sends its `entity_id`.
  - What main's index says is read through the draft: a node the draft changed is read from the
    draft, and one the draft's view doesn't hold isn't matched. A node main changed after the
    draft's base — read from main's version log since the base, as many as main's changes — is
    read as the draft sees it, main at its base: one main deleted since is still the draft's, and
    one main gave another value keeps its old one. A dry run against main reads main's index alone.
  - At most [Matching properties per graph](/guide/versioned-graph-settings#imports-maxmatchingproperties) a graph
    (`too_many_matching_properties`). Not on
    a fork yet (`matching_property_on_fork`): its main is its parent's and its own, and a property
    default it takes from its parent is `entity_id` there, all but `prop.<identifier>`, which is
    `urn` ([Import settings](#import-settings)).
    A dry run never builds an index: by a property no import has matched by yet, it answers
    `409 identifier_not_indexed`.
- **Nodes** match an existing entity by that order (`_named`). A row's **pointers** are its `urn`
  and its value of the data source's identifier property (`prop.<identifier>`), each also in
  canonical form when it is a `urn:uuid:` (`pointers`). A pointer finds the node that carries it as
  its urn, the node an earlier import derived its id from it (`pointer_id`), or, for an identifier
  value given beside a different urn, the node a row of this job gave it to. Two pointers that name
  two entities refuse the row, and so does a value several live entities carry.
  No match ⇒ a **new node, its id the server's to decide**:
  1. the deleted node its pointer names, brought back;
  2. else a free `urn:uuid:` the row brings as its urn, or (by `entity_id`) as its `entity_id`, kept
     as its id — an export's, from another environment, so an entity keeps one id everywhere;
  3. else `urn:uuid:` v5 of the graph's identity scope (the data source at the root of its fork
     lineage, `identity_scope`) and its first pointer, which a re-import derives again;
  4. else, a row a later import still finds (by a `qualifiedName`, or a field its type matches
     imports by), a new `urn:uuid:` (a UUIDv7).

  A row that names nothing a later import could find it by — only the file's own `entity_id`, or
  only a unique field's value — is **refused** (`no_key`), rather than created again by every
  import (and deleted by every replace). The new node **keeps the urn its row gives**; one that gives
  none, or gives a `urn:uuid:` another entity holds (an id is never a second entity's urn), has its
  id as its urn. Its identifier property holds the urn, bound at the write
  ([18 · Identity](18-identity.md)). A matched row never writes over the node's own urn or
  identifier. The row joins the window's indexes, and — once its window commits — the job's, by
  the file's `entity_id` it came with and any second name, whether it matched or made its node, so a
  later window's rows and edges (and those of the same file imported again) find it.
- **Edges** resolve each endpoint as the table says (`_resolve_endpoint`) and key on the
  `(source_eid, target_eid, edge_type)` triple — the same keying `sync_ingest` uses: one edge per
  triple, and a containment row places its child (§3g). A new edge whose row gives a `urn:uuid:`
  entity_id no entity of the branch holds, live or deleted (`indexes["edge_taken"]`, read by
  `identities_taken`), keeps it, as a node keeps its own — so an edge exported from one
  environment has the same id in the next. Any other new edge's id is `urn:uuid:` v5 of the
  identity scope, its ends' ids and its type (`edge_pointer_id`), so the same edge sent again, from
  any file or draft, is the same edge.
- **Team keys and unique fields** are flags on an entity type's fields in the ontology ("Match
  imports by this", "Must be unique"). The worker reads the values the file uses once a run and
  finds their holders in one pass over the draft's live nodes of those types (`KeyIndex`), so memory
  follows the file. A create carrying a unique field's value a live node already holds is matched
  to it when the field is also a match key, else quarantined; an update that would take another's is
  quarantined too. Publish checks unique fields again (`409 unique_violation`).

The lookups by `qualifiedName`, and replace's check of which entities some row matched, use two
indexes (migration `20260927_1000_import_indexes`).

> **Invariant — partial acceptance.** An unresolvable or ontology-invalid row is **quarantined**
> (`resolved_op = "invalid"` + a human reason), never aborting the batch. The tally lands on
> `job.summary`, and the reasons and a stable **`code`** on the `import_rows` row; the preview and
> the dry run return both.
>
> | `code` | The row was refused because |
> |---|---|
> | `no_key` | it names nothing a later import could find it by again |
> | `two_entities` | the keys it gives name two different entities |
> | `duplicate_value` | a value it is matched by, or must keep unique, is held by another entity |
> | `named_already` | an earlier row of the file names the same entity, and says otherwise |
> | `changed_since_export` | its entity changed since the file was exported, in the same field |
> | `invalid_type` / `missing_type` | its type isn't one the ontology defines / a new one has none |
> | `end_not_found` | an end of the edge names no node |
> | `end_refused` | an end of the edge is a node whose own row was refused (fixing that row fixes the edge) |
> | `edge_moved` | its ends or type differ from the edge its `entity_id` names |
> | `placed_already` | an earlier row of the file puts the same child in another place (§3g) |
> | `write_refused` | the graph's write gate refused it (a containment loop or a second parent: still, once the rest of the file was in, §3g) |
> | `invalid_row` | the record can't be read as a node or an edge |
>
> `already_gone` marks a delete of what the graph doesn't hold, named by a key the identifier
> reads: it changes nothing and is not refused. A delete row that names nothing the identifier
> reads (by `prop.<name>` alone, one with only a urn) is `no_key`: what it would delete can't be
> told. `resolve.FIXES` says what to do about each code (and about `not_node_or_edge`, a record
> that is neither): the report, the preview and a held import's message carry it.
>
> **The report.** Each window adds its refusals to `job.summary.refused` in the transaction that
> checkpoints it (`import_worker.tally_refused`): how many for each code (`byCode`) and of each
> kind (`byKind`), the first 20 rows, the fixes, and `hints`. `hints.by_urn` counts the node rows,
> refused by a property alone, that `prop.<name>,urn` would find by their urn: `no_key` rows with a
> urn, and `two_entities` rows whose urn is a node's that holds no value yet. A held replace's
> message names that fix (`refused_digest`). A resumed import counts every row once, and nothing
> reads the job's rows again to report them. Where a row is in its file comes from its reader
> (`formats.AT`, asked for by
> `_record_pages`): a line for NDJSON and for where a CSV/TSV record starts, a sheet and row for
> Excel, an item for a JSON array. `_normalize_page` takes it off the record before it is read as
> data and keeps it on the staged row as `_at`, which no payload reads.
>
> **Hold or go on.** A replace with refused rows deletes nothing, and an `autoPublish` import with
> them leaves its draft for review, unless the job's `maxRefusedRows` (`import_worker.refused_budget`;
> the request's, else [Refused rows allowed](/guide/versioned-graph-settings#imports-maxrefusedrows) as it resolves for the
> graph, kept on `jobs.import_settings`) allows them: a
> count, a share of the file's rows, or `-1`. Within it, a replace deletes what no row matched or
> names: a refused row keeps every live entity it names by any key it carries (a refused delete row
> keeps nothing so), and an edge row its ends (`import_mentions`, §6). The publish goes ahead,
> noting `refusedRows`.

### 3c. Apply

Each window's ops are applied to the draft before the next window is resolved, via
`apply_ops(graph_id, ops, actor, branch_id=draft, message="import")`. Each window is one `edit` commit
on the draft, with the message `import` — so a huge import becomes a sequence of ordinary commits, and the engine's
referential-integrity, edge-integrity, cascade-delete, and ontology gates all apply. The resolutions
are recorded on `import_rows` (`_persist_resolutions`, one upsert per 5,000 rows), and `job.summary`
tallies `{new, updated, unchanged, deleted, invalid}` (and `held`, while rows wait for the retry),
with what the edge rows did to the graph's structure (§3g). A commit's versions and entity heads are
written in bulk too (`_write_deltas`: an `unnest()` INSERT per 5,000 versions, and one upsert per
5,000 heads that keeps the per-entity compare-and-swap, `_CAS_HEADS`), so an import writes about
2,300–2,800 rows a second on the scale harness's 4-CPU machine, at 200,000 rows or 1,000,000
([09](09-scale-limits-and-roadmap.md) §2).

**Plans that hold whatever the statistics say.** A window's statements carry their batch as arrays.
Postgres plans a prepared statement for its values only five times, then may keep a generic plan
that takes every array for 10 elements; and the statistics a job starts with take its staged rows,
and its new draft's heads, for a handful. So each statement reads its batch and no more under any
plan:
- the resolutions and the heads' compare-and-swap are upserts on the primary key
  (`INSERT … SELECT FROM unnest() ON CONFLICT … DO UPDATE`), driven by the batch: each row finds
  its own in the executor, and no plan joins the batch to the job's or the draft's rows. As an
  `UPDATE … FROM unnest()`, the generic plan rescanned the batch for each row it named, and the
  resolutions took 180 s of a 100k import, against 2.5 s now;
- a batch's payloads and edge pairs are read with one key probe each (`LATERAL … OFFSET 0`);
- the first earlier row of each entity a window names (`_earlier`) is planned for its ids at each
  run (`force_custom_plan`);
- `import_rows` is analyzed once a job's rows are staged, before its first window
  (`_analyze_staged`), so those plans see the job as it is.

`test_batch_statements_bounded.py` runs each statement under its generic plan, and with nested
loops off, and bounds the rows it handles.

The versioning worker's hourly sweep (`GRAPHVER_DRAFT_SWEEP_SECS`) deletes the staged rows of
imports that ended more than `IMPORT_STAGING_GC_DAYS` (3; `1` keeps them a day) ago, a batch at a
time — completed, failed or cancelled alike — so they go within the hour after they are due. Until then a large import's rows take their
space in Postgres: about 2.5 times the file's size, since each row's payload is a JSONB value too
small for Postgres to compress. Measured with `bench_versioning` (a full update of 100k nodes and
100k edges, a 106 MB file): 163 MB of `import_row_payloads`, 102 MB of `import_rows` and its
indexes, 348 MB of versions and heads on the draft, and 2.2 GB of WAL for the import, 440 MB of it
for the staged rows. Deleted staged rows leave space that autovacuum reuses; the tables don't give
it back to the disk.

### 3d. Resumable uploads

A file of up to `IMPORT_MAX_BYTES` (10 GiB; NDJSON, CSV and TSV, which are read a row at a time)
arrives in parts (`import_export/uploads.py`), so a dropped connection costs a part, not the file.
A part is bytes, not rows: the parts are read back in order as one stream, so a row split across
two parts is whole again when it is parsed.

1. `POST …/imports/uploads` `{fileName, size, format, partBytes?}` → `{uploadId, partBytes, parts,
   expiresAt}`: 16 MiB parts, or the `partBytes` a client asks for, to send parts of its own size
   (5 MiB to 100 MiB). A file too large for its format is refused here (413), before any of it is
   sent. Or the body is the file itself, sent as anything but JSON (`?fileName&format&partBytes`),
   with a `Content-Length` or streamed without one (`create_from_body`): it is written as the
   upload's parts as it arrives, one chunk held at a time, and the record last, with the size that
   arrived, so a body that breaks off leaves no upload, only parts nothing names, which the
   store's sweep takes. A JSON body is read no further than a description can be (64 KB).
2. `PUT …/imports/uploads/{uploadId}/parts/{n}`, the part as the body: several at once, in any order.
   Each is its own write-once object in the store (a bucket mount never appends or renames), and
   must hold exactly its share of the file (422 otherwise, saying how the file is split; a
   `Content-Length` of another size is refused before any of the body is read or stored). Or the
   body runs on from part n through later parts — up to the whole file, sent to part 0 — and is
   cut into its parts as it arrives (§3e). Sending a part again replaces it — until the upload is
   completed (409): what is imported is what was there then. Which parts arrived is looked up
   eight at a time, so `received` and completing an upload of thousands of parts answer in
   seconds, not minutes.
3. `GET …/imports/uploads/{uploadId}` → `received`: what a resumed upload doesn't send again.

   Every body a file's bytes come in on — `POST …/imports`, the upload's start, a part — may say
   what it hashes to (`Content-Digest`, RFC 9530, `sha-256` or `sha-512`). It is hashed as it
   arrives (`uploads.checked`), and one that doesn't match is refused (422) once it is in: an
   upload's parts are dropped, the last included (each part's key is noted before it is written),
   an upload started with it is never written, and an import's job is failed unqueued. A form
   (`multipart/form-data`) is refused on all three (415): its own lines would be read as the
   file's.
4. `POST …/imports/uploads/{uploadId}/complete?reconcileMode&identifier&branchId&viewId&autoPublish&allowMassDelete&maxRefusedRows&replaceScope`
   → 202, the import job (409 while a part is missing). It reads the parts in order as one file. An
   upload is imported once: its job's idempotency key is `upload:{uploadId}`, so asking again —
   after a lost answer, or two completions at once — answers with the same job, and a job whose
   completion broke off before it was queued is taken back (`reclaim_import`) and queued then.

The Import dialog sends three parts at a time, retries a part the server failed on (not one it
refused), shows how much is up, and resumes: the same file chosen again (name, size and modification
time) after a failure or a reload sends only the missing parts. An upload is its owner's only, and
its parts are swept with every other artifact after `OBJECT_STORE_TTL_HOURS` (24), so it has a day
to finish (`expiresAt`). `POST …/imports` takes the file as one request body, up to the same
`IMPORT_MAX_BYTES` (100 MB for JSON and Excel), but resumes nothing (§3e). A line — or a quoted CSV record — longer than
`formats.MAX_RECORD_BYTES` (16 MiB) fails the import with the line's number: a file with CR-only line
endings, or a quote left open, would otherwise be read whole into the worker's memory.

An import that names a view (`viewId`) places the entities it creates in that view's layout — a
write to the view — so the view must be in the workspace, not deleted, and editable by the caller
(`_check_import_view`): with an API key, one with **Views: read & write**. The placements go into
**the import's draft's copy of the view** (its layout overlay, made from Published when the draft
has none — `_write_view_import_assignments` → `view_repo.update_overlay_layout`): a curated view
shows the new roots on the draft at once, and publishing promotes them with the draft's other
layout edits. Published is never written before review. In an open view (`entityScope: 'all'`), an
`upsert` import pins only a root that neither the root's own `layerAssignment` stamp nor a layer's
rule places (`compute_import_root_assignments(spec=…)` → `suggest_placement`): the canvas shows the
rest already, and each pin is an entry in the layout every open of the draft reads. A `replace`
import pins every root, since a view's pins are the scope its next replace deletes in (and its
export takes). A view package's data for an update
(`/packages/{uploadId}/data` with `viewId`) is such an import too, and the view staged into the
same draft after it (`importing.stage_update`, the file's design) keeps the placements an import
made there (`assignedBy: 'import'`) that the file does not place itself, on a layer it has. A new
view's package places what the file's own layout names: roots its data adds beside it go unplaced.

### 3e. Large files: one body of gigabytes, without taking the services down

A client may send its whole file — gigabytes — as one request. Three ways in, which all end in the
same stored file and the same import:

| How | A dropped connection | Use it for |
|---|---|---|
| A resumable upload, a part per request, several at once | costs that part | The default: the dialog, the reference connector, any link that drops |
| A resumable upload, a run of parts in one request, up to the whole file to part 0 | keeps the parts it brought whole: send the rest from the first one missing | A client that sends one file as one body |
| `POST …/imports`, the file as the body | fails the import there and then; the same `idempotencyKey` starts it again, from the first byte | Scripts, and files that arrive in minutes |

**A run of parts** (`uploads.put_part`). The body is the file's bytes from part n's start. `_Body`
hands the store the next part's bytes as they arrive, holding one chunk; each part is stored as its
own object when it is whole, then the next begins, so the layout is the one a part-per-request
upload makes, and `received`, completing and the import read it the same way. The body must end
where a part does, or at the end of the file. A `Content-Length` that says otherwise is refused
(422) before any of the body is read. A body that turns out to end anywhere else, or runs past the
file, is refused once that shows, and *none* of its parts is kept: a body that is wrong as a whole —
split at another size, or wrapped in a form — must not leave parts behind that pass for the file's.
One cut off (the client went away, stopped sending, or the pod was rolled) keeps the parts it
brought whole, because each is exactly the bytes at its offset.

**Nothing holds a whole body, and nothing waits on it.** Every layer on the two routes a file comes
in on (`…/imports` and `…/imports/uploads/{id}/parts/{n}`; `main._IMPORT_BODY_PATHS`) passes the
body on as it arrives:

| Layer | What it does with an import's body | Set in |
|---|---|---|
| GKE load balancer | Allows the whole request `timeoutSec` (3600 s): a 4 GiB file in one request needs 9.5 Mbit/s | `deploy/k8s/base/services/frontend/backendconfig.yaml` |
| Helm ingress (ingress-nginx) | `proxy-body-size: 10g`, `proxy-request-buffering: off`; gives up on a body that stalls 60 s | `deploy/helm/dataviz/values.yaml` |
| Frontend nginx | `client_max_body_size 10g`, `proxy_request_buffering off`: never written to the pod's disk; `client_body_timeout` 60 s between reads. Every other `/api/` route stays at 100 MB | `frontend/nginx.conf` |
| Body-size cap | `IMPORT_MAX_BYTES` (10 GiB) by `Content-Length`; a JSON or Excel file sent whole, 100 MB. A chunked body is counted by its route: `uploads.within_limit` on `…/imports` (413 once past), the upload's own layout on a run | `main._BodySizeLimitMiddleware` |
| Timeout | The versioning tier (`HTTP_TIMEOUT_VERSIONING_SECS`, 120 s) as a stall bound: every piece of the body moves the deadline on, so only a body that stops arriving for 120 s is cut off; the work after its last piece has the tier's 120 s | `main._TimeoutMiddleware._renewing` |
| Admission | `IMPORT_UPLOAD_CONCURRENCY` (8) bodies per API process. One beyond waits up to 30 s for a slot, then is answered `429` with `Retry-After: 15` before any of its body is read. The dialog and the connector both retry a 429 | `versioning._IMPORT_BODIES` |
| Database connections | None held while a body arrives. The parts route runs no query on the request's session; `…/imports` commits its checks (they only read) before it reads the body | `versioning._store_and_start` |
| Memory | One chunk per body (a socket read), plus the store's buffer: 8 MiB for the database store, one 16 MiB part for S3, none for a volume | §9 |

Measured, in one process with a store on local disk and no network between — the server's own
cost, not a link's: a 4 GiB NDJSON file (10.1M records) sent whole to part 0 is stored as its 257
parts in about 20 s with the process's memory up 1–2 MiB, and every record parses back equal to the
original; cut off 2.5 GiB in, it keeps parts 0–159 and completes from part 160; sent whole to
`…/imports`, chunked, it is stored in 12 s with no growth in memory; a 4 GiB CSV (50.6M rows with
quoted multi-line cells) sent whole parses back row for row. Through `frontend/nginx.conf`, a
4 GiB body (with a `Content-Length`, and chunked) reached the app whole, with nothing written to
nginx's temp directory and its worker at 4 MB.

**Tuning.**
- **Part size.** 16 MiB is what a dropped connection costs. A fast, steady link can ask for up to
  100 MiB (`partBytes`): fewer requests and objects. A run of parts is a client's way to send more
  per request without giving up resuming.
- **`IMPORT_UPLOAD_CONCURRENCY`.** Size it to what the object store can write, not to the number of
  uploaders: the fleet takes up to this × API processes (4 a pod) at once. Raise it for S3; keep it
  low with the database store.
- **The store.** For multi-gigabyte imports use S3 or a shared volume (§9), not the database. A
  gigabyte of NDJSON stored there took 248 MB of rows (Postgres compresses each 1 MiB chunk) and
  296 MB of WAL — a file that doesn't compress, a gigabyte of each — written into the instance
  every user's requests read from, on top of the import's staged rows (§3c).
- **Full snapshots.** A file sent again whole, changing little, is best reconciled in memory
  (§3f, Admin → Features): it stages and logs about what changed. The transfer workers' memory
  limit is 8 GiB for it.
- **Retention.** Three settings bound what an import leaves in Postgres, all swept hourly, so each
  goes within the hour after it is due: the uploaded file, `OBJECT_STORE_TTL_HOURS` (24) after it
  arrived; a failed import's file and every ended import's staged rows (3.4–7× the file, more for
  shorter rows),
  `IMPORT_STAGING_GC_DAYS` (3) after the import ended; and the sweep's own cadence,
  `GRAPHVER_DRAFT_SWEEP_SECS` (3600). Setting `IMPORT_STAGING_GC_DAYS` from 3 to `1` cuts the staged
  rows a steady stream of imports holds at once to a third; what it costs is a shorter window to retry a failed
  import without uploading its file again, and to read a finished one's row preview (the draft's
  changes stay). With the Helm chart: `config.objectStore.stagingGcDays`.
- **`IMPORT_MAX_BYTES`.** Raising it means raising the frontend nginx's `client_max_body_size` and
  the ingress's `proxy-body-size` with it, on these routes.
- **Rollouts.** A pod stops after `GUNICORN_GRACEFUL_TIMEOUT` (30 s): a body still arriving is cut
  off. A run keeps its whole parts and resumes; a `POST …/imports` is failed and sent again.

An `idempotencyKey` makes `POST …/imports` and `POST …/exports` safe to send again. The route stores
it as its sender's (`<user id>:<key>`), and `ix_jobs_idem_active` keeps one job per key on a graph,
finished or not: the same key from the same caller answers with the job it started (`_job_for_key`),
and a key that started the other kind of job is `409 idempotency_key_reused`. An import still
storing its file (pending, with no phase) is answered as it is, and nothing of the second request
is stored. An import whose request broke off before its file was stored is failed there and then,
keyed or not (`_abandon_unqueued`), so its draft takes the next import at once; the same key sent
again takes it back (`reclaim_import`) under the rules a new import meets — the graph still in the
workspace and writable, the draft open and still the caller's to edit, no other import running on
it, the view it places into still editable — then stores this request's file and starts it. An
export never queued is started. Two requests racing with one key both get the winner's job; the
loser's draft never exists (it is opened in the job's transaction, which the refused insert rolls
back).

### 3f. Reconciling in memory

A file sent again whole — a full snapshot, a few percent of it changed — was staged row by row
(§3a), every row then rewritten with its resolution, only for nearly all of them to change nothing:
the import wrote several times the file into Postgres to find its delta. With **Admin → Features →
Reconcile imports in memory** (`importInMemoryReconcile`, off by default), an import compares its
rows with the graph in memory first, a batch at a time, and writes about what changed.

**What it does** (`import_worker._stage_pass`). The file is read twice — node rows, then edge rows
once the node windows are in, so edges are compared with the nodes as they then stand. Each batch
of `IMPORT_COMMIT_WINDOW` rows is resolved in memory exactly as its window would resolve it
(`resolve_rows`, with the same lookups). A row whose resolution is *unchanged* is staged as a slim
row: already resolved, with the entity it matched (a replace's absence check, and a later row
naming the entity again, read it) and only the links a node leaves for later rows — usually `{}`.
Every other row — new, updated, deleted, invalid — is staged whole and resolved by its window as
before. Tallies, the preview (which lists the rows that change something), a replace's deletes,
and the draft are the same either way.

**When a row may be decided early.** Only when nothing it names was named by a row before it in the
file (`_Seen`: file ids, urn and identifier-value pointers, qualified names, matched entities, the
child a containment row places): a second row for an entity, or a name a new node takes, or a row
placing a child an earlier row moved, changes what a later row resolves to, and only its window
sees that. `_Seen` is a Bloom filter — a false positive only sends a row the usual way.

**When it applies.** To a job that starts with the switch on, into a draft that holds nodes (a first
load into an empty graph is all new), whose types match imports by no team key (those match across
the whole file, which only the windows can see). The job keeps the way it started, whatever the
switch says later: its cursor says so (`mparse:<n>`, `mnode:<row>`, `eparse:<n>`, then `edge:<row>`).
A pass resumed by another worker decides nothing more — what it would need to know of the rows
before is gone with the run — and stages the rest whole. A pass whose first 20,000 rows are mostly
not unchanged (under 10%) stops deciding, and stages the rest whole.

**What it costs.** Memory on the transfer worker: about 12 bits per name the file holds, for its
`_Seen` (about 250 MB for a 4 GB file; a pass at a time), beside one batch — the transfer workers'
limit is 8 GiB (`deploy/k8s/base/services/versioning-worker/transfer.yaml`, Helm
`versioningWorker.transfer.resources`). The file is read twice. Comparing every row with the graph
is still the import's main cost: what changes is what it writes.

**Measured** (`bench_versioning`'s 100k nodes and 100k edges, published; the same file sent again
as a replace with 1% of nodes renamed and 0.1% of edges left out, one local Postgres 16):

| | Switch off | Switch on |
|---|---|---|
| Import | 72–76 s | 42–47 s |
| `import_rows` staged | 330 MB | 60–62 MB |
| WAL | 513–553 MB | 206 MB (more when a checkpoint falls inside it: full-page images) |
| Tallies and the draft | 1,000 updated, 100 deleted, 198,900 unchanged | the same |

`tests/integration/test_import_in_memory.py` imports the same files both ways — a snapshot sent
again, rows naming an entity twice either way round, a new node taking an existing node's qualified
name, an edge whose end the file deletes, edges before their nodes, a view-scoped replace, a worker
dying in either pass — and requires the same draft, tallies, progress and row resolutions.

### 3g. How an import matches edges

An edge row needs its type and its two ends, nothing more: a file of rows like
`{"kind": "edge", "edgeType": "CONTAINS", "source_entity_id": "…", "target_entity_id": "…"}`,
containment and lineage alike, is matched and reconciled whether or not its rows or the graph's
edges carry properties or ids. The ends are found as the identifier table says (§3b): the file's
own node ids, a live node's id, the matching property's values, `source.<name>`, or the urn.

**One edge per (source, target, type).** A row matches the live edge of its ends and type (the type
compared case-insensitively, as the write gate compares it) and never makes a second one. Of the
parallel copies a graph may hold (an external graph enabled for version control keeps the
relationships its source held twice), it matches the lowest id, the same every run
(`Snapshot.edge_ids_by_pairs`); a row carrying an edge's own id (an export's) matches that edge. An
edge's properties never decide a match. A row's properties update those it gives and no others, so
a row without any leaves the matched edge's as they are, in add/update and replace alike: a replace
deletes what the file leaves out, never the properties of an edge it keeps. A lineage edge whose
ends changed is a new edge: a replace deletes the old one, an add/update keeps it.

**A containment row places its child.** Each of the ontology's containment types has a direction
(`containment_directions`: `CONTAINS` points parent → child and `BELONGS_TO` child → parent, unless
the type's `direction` says otherwise), and the write gate allows one parent per child and no loop.
A row of one puts its child in its parent, by its type, and nowhere else. `resolve_rows` reads the
window's children's live links (`Snapshot.containment_links`, one indexed read a side) and where the
file's earlier windows placed them (`_earlier`):

- the child there already, by that type, and nowhere else: matched — unchanged, or updated with the
  properties the row gives;
- the child elsewhere, there and elsewhere too (two links an enable kept), or there by another
  containment type: **moved**, with the `move` op the canvas's "Move to" makes — the link the row
  names is kept, or made with what the row gives, and the child's other containment links go. A move
  the ontology forbids is refused with its reason, and the child stays where it was;
- the child placed elsewhere by an earlier row of the file: refused, naming that row
  (`placed_already`). The same row twice is one placement.

**Rows that wait for the rest of the file.** The gate judges each window as it lands, and a
restructure can pass through a loop on its way: the row putting `s1` in `t1` before the row that
takes `t1` out of `s1`, or, in a replace that inverts two levels, a link that closes the loop and
that the file leaves out. A containment row the gate refuses for a loop or a second parent is
**held back** (`_quarantine`: `import_rows.status = held`, its ends kept in its mentions) and
resolved again once every other row is in: an add/update's after its edge windows, a replace's
after its deletes. The cursor `held:<row>` lets a stopped job resume in that retry. A row the gate
refuses again is refused (`write_refused`, the gate's reason naming the loop). Before it deletes, a
replace refuses at once the held rows whose loop the file closes itself (`_refuse_own_loops`: a
climb from the row's parent through the links the file's rows matched, one read a level), so its
refused-rows budget (§3b) counts them while nothing is deleted yet; one whose loop only the
replace's deletes break waits for the retry.

| The file and the graph | The import |
|---|---|
| The same file again (either mode) | writes nothing |
| Bare edge rows; the graph's edges with or without properties and ids | matched by ends and type; their properties kept |
| A child under another parent than the graph's | moved; the next run writes nothing |
| The same parent, by another containment type | one link, of the file's type |
| A child holding two links | the one the file names kept, the other removed |
| Two rows placing one child in two places | the later refused (`placed_already`), naming the earlier |
| A restructure that passes through a loop | lands on the retry |
| A loop the whole file makes | refused, naming the loop; a replace deletes nothing |
| `BELONGS_TO` (child → parent) | judged by its direction |
| Parallel lineage copies | the lowest id every run; a replace keeps only it |
| An edges-only file, its ends given as the property's values in `source_entity_id` | found |
| A move the ontology forbids | refused with its reason; the child stays |

Not changed: a file that deletes a container (`_op=delete`) and places its children elsewhere loses
the children with it, since node rows run before edge rows.

**What the summary counts**, each only when it isn't 0: `moved`, the containment rows that moved
their child (among `updated`), and `linksRemoved`, the other links those moves removed;
`parallelCopies`, the copies of matched edges that no row names (an add/update leaves them, a
replace deletes them, among `deleted`); `heldBack`, the rows held back, and `landedOnRetry`, those
the retry applied (the rest are refused). A dry run counts the first three; it doesn't run the gate.

`tests/integration/test_import_edge_structure.py` runs each case on an external FalkorDB graph
enabled for version control, as add/update and replace imports by `prop.Internal/my_identifier`
and by `urn`, with bare edge rows, the graph's relationships with ids and properties or with
nothing, and ends given as file ids, values and `source.<name>`. It requires each outcome, that the
same file again writes nothing, and that after a publish FalkorDB holds what history holds.

---

## 4. Identity & idempotency (a round-trip is a no-op)

The single most important correctness property: **re-importing an unchanged export changes nothing.**
Two mechanisms deliver it.

- **Stable identity, not fragile keys.** Matching prefers the stable `entity_id`, then the row's
  pointers (`urn`, identifier value), then a team's key, then `qualifiedName` — `qualifiedName` is a
  *field*, not an identity, so a rename doesn't fork the entity. A matched node keeps its own urn.
  Since a new node's id is derived from its pointer, re-importing the same file — or an export,
  whose rows carry the nodes' own ids — updates the nodes it created instead of adding them again.
  A row that points by nothing but the file's own `entity_id` is refused (`no_key`) rather than
  created again. (Glossary: `entity_id` in [`README.md`](README.md).)
- **Type-tolerant, field-level diff.** `_changed_fields` / `_changed_props` (`resolve.py:41-84`)
  compare each provided field against the current stored value with `_scalar_eq`
  (`resolve.py:31-38`), which treats `5 == "5"` and `True == "True"` — essential because CSV
  stringifies everything. `tags` compare as an unordered set. If nothing genuinely changed, the row
  resolves to **`unchanged`** and emits **no op**; an update carries **only the changed fields** (a
  PATCH), never a full-payload replace.

> **Decision — sparse edits scale.** Because matching is by identity and updates are field-level
> patches, a minimal file changes only the rows and columns it contains: absent columns leave fields
> untouched, absent rows leave entities untouched. You can update one property on 1 of 10,000
> entities by importing a one-row, one-column file — this is what makes "edit in Excel, re-import"
> viable at scale.

### 4a. Offline edits are reconciled, never silently lost

A file edited offline — an export opened in Excel, a script's output — can be stale by the time it
is imported, and can ask for things an import won't do. Each such row is reconciled, or refused
with its reason; none is applied or dropped in silence.

- **A stale row applies only its own edits.** An export writes each row's `baseVersion`: the content
  hash of the version it was exported at. When the entity has changed since and the graph holds
  that version, the row is compared with it field by field (`_rebase` in `resolve.py`):
  - a cell still at its exported value isn't an edit, so the current value stands;
  - a cell only the file changed applies;
  - one both sides changed alike is a no-op;
  - one both changed differently refuses the row: *"changed since you exported it: owner — export
    again, or clear baseVersion to overwrite"*.

  Tags merge as a set. A stale `_op=delete` is refused. A row with no `baseVersion` (a script's)
  sets what it carries, as before; so does one whose version the graph doesn't hold (another
  graph's export).
- **An import never re-keys a node.** A matched row whose `urn` or identifier value names nothing
  gets a note, *"urn '…' isn't stored: an import never changes a node's urn"*, and its other edits
  apply. One that names another entity refuses the row (`two_entities`).
- **An exported edge keeps its ends.** An edge row whose `entity_id` is a live edge, but whose ends
  or type resolve to another triple, is refused rather than added as a second edge. To re-point an
  edge, delete its row and add a new one. A row whose ends match updates that edge, even beside a
  parallel one.
- **One row per entity.** A second row that names an entity an earlier row of the file named, in
  this window or an earlier one (`import_rows.matched_entity_id`), is refused when it says
  otherwise (*"row 3 of this file already names this node"*). It is `unchanged` when it says the
  same.

---

## 5. The tabular column model (each property is its own column)

Import/export uses **one shared flat schema across every format** (`rowmodel.py:1-19`):

| Group | Columns |
|-------|---------|
| **Locked identity** | `entity_id`, `urn`, `baseVersion` (= content hash / OCC token) — greyed/locked, do not edit |
| **Node core** | `entityType`, `displayName`, `qualifiedName`, `description`, `sourceSystem`, `layerAssignment`, `tags` |
| **Edge core** | `edgeType`, `sourceQualifiedName`, `targetQualifiedName`, `source_entity_id`, `target_entity_id`, `confidence` |
| **Properties** | one dynamic **`prop.<name>`** column per property + a `properties_json` **overflow** column |
| **Op** | `_op` — blank/`upsert` (default), `delete`, or `ensure` (create if the target has none, else leave it exactly as it is: a view package's containers above its entities) |
| **Prior versions** | `priorVersions` — the item's versions (content hashes) that arrived where it was exported, newest first: those its 20 newest published imports made (`squash_publish` commits of `ingest` drafts, `Snapshot.import_points` / `arrived_versions`: one read per export, one indexed read per page, none where nothing was imported), and a package's at the View's earlier packages. Written by NDJSON, JSON, Excel (a hidden column) and view packages, not CSV or TSV; an import reads the first 50. A target that holds one, not the `baseVersion`, and changed the item since merges from the newest it holds, keeping its own changes; a field both changed is refused (`changed_since_export`). A dry run counts the updates that share none (`unshared`) |
| **Informational** | `parentUrn`, `parentName`, `parentType`, `path`, `pathUrns` — where a node sits, written only by an export asked `withPath` (after the node core, only when present); **ignored on import** |

> **Decision — where a node sits travels with it when asked, read by nothing.** Every file of
> entities (a data export in each format, a view package's data, a view file's manifest, a member
> set, a search's matches, the trace and the Lens walk) can carry the same five columns
> (`backend/common/ancestry_columns.py`, `frontend/src/lib/ancestryColumns.ts`), so a spreadsheet
> reader sees each row's container and path as the canvas nests it. **Opt-in**: a data export, a
> search's export, a view file and a view package write them only when asked (`withPath`, default
> false), so an integration reading those files sees no new columns; the UI's switch is off until
> the person turns it on, then remembered for their next export (one preference for all of them,
> `exportWithPath`). A member set's download has always carried them and still does unless asked
> `withPath=false` (its own remembered switch, `traceExportWithPath`, on by default); the trace
> dock's own CSV and JSON always do. They are informational:
> `rowmodel.INFORMATIONAL_COLUMNS` is never read by `normalize`, the record contract declares them
> (so the published schema accepts an exported file and the dry run's `unknownColumns` never lists
> them), and the browser's simple files never make them properties nor offer them as an identifier column
> (`ownData.propertyColumns`, `identifierCheck`, case- and underscore-insensitive, in a file with
> the export markers `parentUrn`/`pathUrns`; someone's own `path` column stays theirs). A file with
> them imports exactly as the same file without them — every format, dry run and applied, an edge
> file carrying them too (`tests/integration/test_import_ancestry_matrix.py`,
> `tests/test_export_placement.py`, `fileRows.test.ts`). Containment edges stay the only thing that
> places a node.

> **Decision — properties are tabular, not a JSON blob.** Every property is its **own `prop.<name>`
> column** (`column_order`, `export_worker.py:51-80`) — like a spreadsheet — so 10–50 properties are
> 10–50 editable columns, not one bulky JSON cell. `properties_json` is demoted to a pure overflow
> column, emitted only for genuinely nested/complex values (`rowmodel.py:121-129`). Export columns
> are the **union** of properties entities actually have **plus** any the ontology defines for the
> present types (`schema_props`) **plus** any the user asked to add — so a defined-but-empty property
> is still a fillable column.

**`normalize`** (`rowmodel.py:83-118`) turns a flat record into a normalized row: **empty cells are
dropped** (a blank means "leave unchanged" — PATCH semantics, `rowmodel.py:90-107`); `tags`/
`confidence` are coerced; and an **unexpected `_op` value** is flagged `invalid` with a
column-shift hint rather than silently swallowed as an upsert (`rowmodel.py:89-98`) — the fix for
the classic "a property value slid into the `_op` slot and my edit vanished" bug.

**Deleting a property** is explicit (an empty cell never deletes). A token in a node's or an edge's
own field (`description`, `edgeType`, `tags`, …) refuses the row (`invalid_row`, naming the field):
those fields are replaced, never removed, and the token would be stored as text. A `\N` / `\NULL` token in a
`prop.<name>` cell, or a `null` in `properties_json`, becomes the **`PROP_DELETE` sentinel**
(`"__nx_prop_delete__"`, `rowmodel.py:60-80`) which flows through the update patch to
`service._patch_payload`, removing the key. The sentinel uses a plain ASCII marker (not a NUL byte,
which Postgres JSONB rejects) and is stripped from `create` payloads, where it is meaningless
(`resolve.py:55-65`).

---

## 6. Reconcile modes: upsert vs replace

| Mode | Absent-entity behavior | Default? |
|------|------------------------|----------|
| **`upsert`** | Never deletes on absence — only creates/updates the rows in the file. | Yes (safe) |
| **`replace`** | The file is the **authoritative snapshot for its scope**: every existing in-scope entity that no file row matched or names (with `replaceScope=keyed`, only what holds the property) is **deleted**. | Opt-in |

Replace deletes are computed after the file's rows are applied (`_delete_absent`): every entity in
scope that no row matched (`import_rows.matched_entity_id`) and no row mentions (`import_mentions`)
is deleted, edges first, then nodes (`apply_ops` cascades containment/incident edges). Each batch of
deletes is one transaction with the job's checkpoint, so a pass that stops partway finds only what
is left when it runs again. Derived deletes aren't file rows, so they're counted separately into
`summary["deleted"]`, and the edges a batch's node deletes take with them into
`summary["edgesCascaded"]` (after the edge pass, those reaching outside the scope; counted from the
snapshot before the delete, `Snapshot.incident_edges`).

**How what the file left out is found.** A replace of the whole graph into a draft of the graph's
own main (no view, not `keyed`, not a fork) reads it from the entity heads (`_left_out`), in
batches of `IMPORT_COMMIT_WINDOW` (10,000):

1. Main's live heads that the draft holds no head for, and that no row matched or names. One
   statement per kind, read through a cursor, merges the heads' primary key with the job's rows and
   mentions in entity-id order, so each is read once.
2. What main changed since the draft's base, as the base held it (the heads' correction,
   `Snapshot._correction`), checked the same way.
3. The draft's own live heads, checked the same way.

Each batch is checked live as the draft reads it (`Snapshot.lookup_live`), so the replace deletes
exactly what walking the draft would, and nothing holds the whole list. The guard counts from the
heads too (below).

Otherwise the draft is walked a page at a time (`_scope_pages`), and each page's ids are checked
against the job's rows and mentions (`_unmatched`). That covers a view's replace, a keyed one, a
fork's, and a draft whose main changed more entities since its base than the correction holds
(`GRAPHVER_HEADS_CORRECTION_MAX`, 50,000). With the heads' reads off
(`GRAPHVER_HEADS_INDEX_READS=false`), every replace walks. Walking costs a read of every live
entity in scope, twice: once for the guard and once for the deletes. [09](09-scale-limits-and-roadmap.md)
§2 has both at 1M + 1M.

**What the file names is kept.** A resolution carries ``mentions``: the live entities the row names
besides what it matched — what a refused row names by any key it carries (its entity_id, its urn
through the urn lookup, its value of the identifier's property, an edge row's own id and ends), and
an edge row's resolved ends. A refused delete row carries none: it meant to delete what it names.
Each window writes those no row of the job matched into `import_mentions(job_id, entity_id)`
(`_persist_mentions`), in its transaction, so a file that lists
every node it links writes none; the in-memory path writes the decided rows' with them. The
absence check (`_unmatched`) excludes both. So a refused row sent on with `maxRefusedRows` never makes
the replace delete what it was about, and an edge row never loses its ends. The table is transient
by job and deleted with `import_rows` and `import_row_payloads` (the staged-rows sweep, a restart,
a graph purge).

**`replaceScope=keyed`.** With a property identifier, `_scope_pages` filters each page of the
scope to what holds the property, as the draft holds it: a node that does (the draft's own values,
then main's index, `keys.holders_among`), and an edge whose two ends both do. Nodes made in the app
or by another source are left alone, with their edges; an edge from one to a deleted keyed node goes
with that node. The guard measures that scope (`replaceGuard.scope: "keyed"`). By `urn` or
`entity_id`, every node holds its key, so `keyed` is `all`.

> **Invariant — scoped replace can't nuke the data source.** For a **view-scoped** replace, only the
> view's own entities are walked: the same rule as export scope (`stream.view_entities`), each
> placement plus its containment descendants (when the placement inherits children), edges in scope
> only when both endpoints are. No scope ⇒ whole graph. Because the review dialog always passes the active `viewId`, a replace from a view is
> view-scoped by default. Whole-DS replace is still available and is guarded by a prominent
> "N entities will be deleted" callout before publish.

Replace is always **reviewed on the draft before publish** — the delete-on-absence set is visible in
the diff, so a mistaken scope is caught before it touches `main`.

**The replace guard.** A file whose rows name their entities by another key than the import's
`identifier` matches nothing, so a replace of it would delete its scope and make it again, every id
and its history with it. Before it deletes anything, a replace counts what it would delete and what
its draft makes (`_guard_replace`), measured against the main its draft reads (a fork's with its
parent's), so a file imported again into the draft an earlier run made it in is judged on what the
draft would publish. A whole graph's replace into a draft of its own main counts from the heads, in
one snapshot of them (`_count_by_heads`): main's live heads corrected by what main changed since
the base, and the draft's own over them. Any other walks its scope. A whole graph's scope is every
entity main holds. A view's is those of the
view's entities main holds, and its draft makes every entity the draft holds that main doesn't: a
file naming the view's entities by another key makes them again outside the view, where its
placements don't reach, so it is refused like a whole graph's, and so is the same file sent again
into its draft. In a scope of at least the job's `minLive` entities, one that would delete at least
`deleteFraction` of them **and** create at least `createFraction` as many is refused ([Guard graphs
of at least](/guide/versioned-graph-settings#imports-guardminlive), [Stop a replace that deletes](/guide/versioned-graph-settings#imports-guarddeleteshare),
[And makes again](/guide/versioned-graph-settings#imports-guardcreateshare)). A scope that really shrank creates
little, and a file that really dropped rows deletes little, so neither is refused.

- **Refused:** nothing is deleted, and the file's rows stay on the draft for review. The job fails
  with `summary.failure = {code: "mass_delete_blocked", action: "allow_mass_delete"}`, and
  `summary.replaceGuard` holds `{state, live, deletes, creates, limits, sources}`: what it would have
  done, the limits in force, and whose each one is (`data_source` or `platform`). The message says
  what to check (the identifier) and how to proceed; the import dialog offers **Replace anyway**,
  which imports the file again into the same draft with `allowMassDelete=true`. A view's replace
  places what it made in the draft's copy of the view first, as a completed one does
  (`summary.viewAssignments`): the run again into that draft makes nothing, and finds what the
  first made in the view's scope, so once published the view shows it.
- **Overridden:** `allowMassDelete=true` on the import (anyone who may run it) deletes all the same;
  the job keeps the allowance (`jobs.allow_mass_delete`, `allowMassDelete` on the job), its
  `replaceGuard.state` is `overridden`, and the worker logs it. It never stops early (below).
- **Earlier, fail fast:** a whole graph's replace whose first node window (full, or all of a
  smaller file's node rows) finds an entity for fewer than the job's `minMatchFraction`
  ([Stop early below a match share of](/guide/versioned-graph-settings#imports-minmatchshare)) of the rows
  decided so far, in a graph whose main (a fork's with its parent's) holds at least `minLive`,
  stops there (`identifier_matched_nothing`, action `identifier`), naming its identifier, rather
  than read the rest of the file first. A small file is checked too: the guard measures what a file
  makes against its whole scope, so a few hundred rows by the wrong key would pass it and delete a
  large graph. Nothing is deleted; the rows read so far are on the draft. One sent with
  `allowMassDelete=true` reads the whole file, as the guard would let it through.
- **Refused rows count as unmatched.** The guard adds the job's refused rows that matched nothing
  (`_refused_unmatched`, `replaceGuard.refusedUnmatched`) to what it made: a file whose rows can't be
  matched is refused whatever `maxRefusedRows` let through, rather than delete its scope while making
  nothing. A held replace (`rows_refused`) records the phase its rows were refused in (`nodes` when
  any node row was, from `summary.refused.byKind`), and its message names the one change that would
  fix most of them (`hints.by_urn`: rows `prop.<name>,urn` would find by their urn — without the
  property, or whose urn is a node's that has none yet).

The guard and its limits are versioned-graph settings, set for the platform, a workspace or a graph
(below); the environment (or Helm `config.imports`) gives their defaults. With [Replace
guard](/guide/versioned-graph-settings#imports-replaceguard) off, nothing is refused; a minimum match share of 0 turns off the
early stop.

### Import settings

A graph's imports run under the import settings in force for it, each resolved on its own, graph →
workspace → platform (`services/import_settings.py`, from the settings store): [Match rows
by](/guide/versioned-graph-settings#imports-identifier), the [Replace guard](/guide/versioned-graph-settings#imports-replaceguard) and its limits, [Refused
rows allowed](/guide/versioned-graph-settings#imports-maxrefusedrows) and, for the platform alone, [Matching properties per
graph](/guide/versioned-graph-settings#imports-maxmatchingproperties). What each means, its default and when to change it are
in [Imports](/guide/versioned-graph-settings#imports). A fork follows its root's. The old route names them by API field:

| API field | Setting |
|---|---|
| `identifier` | [Match rows by](/guide/versioned-graph-settings#imports-identifier) |
| `replaceMinLive` | [Guard graphs of at least](/guide/versioned-graph-settings#imports-guardminlive) |
| `replaceDeleteFraction` | [Stop a replace that deletes](/guide/versioned-graph-settings#imports-guarddeleteshare) |
| `replaceCreateFraction` | [And makes again](/guide/versioned-graph-settings#imports-guardcreateshare) |
| `replaceMinMatchFraction` | [Stop early below a match share of](/guide/versioned-graph-settings#imports-minmatchshare) |

- **Read:** `GET …/graphs/{gid}/import-settings` (deprecated; anyone who reads the graph, an API key
  too) answers `overrides` (the graph's own; null where it sets none), `platform`, `effective` (what
  holds, with `sources`: `data_source`, `workspace`, `platform`, or `fork`, below), `replaceGuard`
  (the guard in force for the graph), `followsParent`, and `matchingProperties` — each property its
  imports match by, with its index's `status` (`building`, `ready`), the main commit it describes
  (`seq`) and whether that is main's head (`current`) — out of `maxMatchingProperties`.
- **Set:** through the graph's settings (`PATCH …/graphs/{gid}/settings`), or the deprecated `PUT`
  of the same path (workspace admins), field by field; `"inherit"` goes back to the workspace's or
  the platform's, and a field left out stays. Each deprecated answer carries `Deprecation: true` and
  a `Link` to the graph's settings route. A real change is recorded once in the activity log
  (`workspace.versioning.import_settings_updated`, with what it was and became). An identifier
  follows the request grammar (422 `invalid_identifier`); a fraction is between 0 and 1. A fork's
  settings are its parent's (409 `fork_settings_follow_parent`): set there, they follow to its
  forks. But a fork can't match by a property yet, so where its parent's default identifier (or
  the platform's) is a `prop.<name>`, a fork's imports match by `entity_id`: its
  `effective.identifier` says so, from `fork`, and so does an import's `identifierSource`. An
  import that names the property is refused there (`matching_property_on_fork`). Neither holds for
  `prop.<identifier>`, the data source's identifier property (as `node_identity` resolves it: the
  data source's, its provider's, its workspace's or the platform's): it is `urn`, on a fork too,
  whether it is the default or the import names it.
- **Kept on the job.** An import resolves them once, when it is made — its identifier (the
  request's, else the one in force for the graph), the guard and its limits, the refused rows it
  allows and the properties it may match by — and keeps them (`jobs.import_settings`:
  `{identifierSource, replaceGuard, replaceLimits: {minLive, deleteFraction, createFraction,
  minMatchFraction, sources}, maxRefusedRows, maxMatchingProperties, replaceScope?}`,
  `importSettings` on the job; `replaceScope` only when `keyed`), so a resumed job runs under what
  it started with, and a change made meanwhile applies from the next import. A dry run says where
  its identifier came from (`identifierSource`).
- **In the app:** the data source's Versioning tab shows what imports match by and whether the
  replace guard is on, in its **Settings** card; **Open settings** opens the graph's settings, where
  they are set under **Imports**, and a workspace's are set on its **Versioned graphs** tab. The import
  dialog's **Match existing items by** starts at the graph's default, marked, and says when a
  property no import has matched by yet is indexed first. On a fork whose parent's default is a
  property other than its identifier property, both say its imports match by Entity ID. With
  **A property**, both offer **Rows without it: find them by their urn** (`prop.<name>,urn`). The
  dialog's replace adds **Delete only items that have this property** (`replaceScope=keyed`). A
  failed import by the property alone whose refused rows the urn would find (`hints.by_urn`)
  offers **Find them by their urn**, which imports the file again into its draft by
  `prop.<name>,urn`; a replace held for its rows offers **Import the rest anyway**
  (`maxRefusedRows=-1`).

---

## 7. Format adapters

A `FormatAdapter` (`formats.py:21-28`) converts one file format ↔ raw column-dict records; the
pipeline, staging, reconcile, and diff never change when a format is added. The registry
(`formats.py:152-158`, resolved by `get_adapter`, `:161-166` — unknown format ⇒ `ValueError` ⇒ HTTP
422) ships five:

| Format | Adapter | Streaming? | Notes |
|--------|---------|-----------|-------|
| `ndjson` | `NdjsonAdapter` | ✅ | One JSON object per line — the canonical large-scale format |
| `csv` / `tsv` | `DelimitedAdapter` | ✅ | Quote-aware via stdlib `csv`; cells must not contain raw newlines (nested values go in `properties_json`) |
| `json` | `JsonAdapter` | Export ✅, import ❌ (read whole) | A single `[{…}]` array — human-scale only for import; the client caps the file at 100 MiB |
| `xlsx` | `XlsxAdapter` (lazy) | Export ✅, import ❌ (read whole) | A real workbook; needs `openpyxl`, registered lazily so a missing lib never breaks the others. Export writes rows into the zip as they come, in flat memory |

**Encoding robustness.** `decode_bytes` (`formats.py:31-42`) strips a UTF-8 BOM (Excel "CSV UTF-8")
and falls back UTF-8 → cp1252 so Windows/Excel exports never crash the import; `_lines`
(`formats.py:58-69`) reassembles lines across byte-chunk boundaries and tolerates CRLF. Content-based
detection on the client (`detectFormat`, `importExportApiService.ts:181-197`) sniffs the first bytes
(PK → xlsx) rather than trusting a possibly-missing extension.

**The xlsx workbook** (`xlsx_adapter.py`) is the strategic fix for flat-CSV column-shift fragility:
separate **Nodes** and **Edges** sheets (kind comes from the *sheet*, not a column, so a stray value
can't shift into `_op`, `:34-40`), greyed **locked identity** columns (`_LOCKED`, `:17, 116-117`),
an `_op` dropdown data-validation (`:124-128`), and an **Instructions** sheet (`:139-161`). Adding a
property is typing under a new `prop.<name>` header — nothing shifts.

An import reads a workbook's bytes whole (a zip is read from its end; capped at
`IMPORT_WHOLE_FILE_MAX_BYTES`), then its rows 2,000 at a time, each page read in a worker thread
(`XlsxAdapter.parse_pages`): the sheet is never held as records, and the job's event loop (its lease
renewals, the other jobs on the worker) never waits on openpyxl. openpyxl's cost per cell remains:
200,000 rows parse in about 27 s, where NDJSON takes about 3 s and CSV about 5 s.

---

## 8. Export

An export reads a **snapshot** (`import_export/snapshot.py`): the branch's state as a stack of
layers — `main` at a commit (a fork's `main` sits on its parent's at the fork point), then a draft
at a commit or as it stands now (its `entity_heads`). A layer at a commit never changes, so it is
read by one query, streamed a page at a time. Paged by keyset instead, each page was planned on its
own: without statistics for the partitioned table, Postgres expected 200 winners and sorted every
remaining version row for every page, about 500 entities a second on a 2M-node graph. The query is
read through a cursor declared in SQL, which Postgres plans to start fast. Through the wire
protocol's cursor it was planned for its whole result, so a layer at an earlier commit (a past
revision, a draft behind main, a fork's parent) sorted every version row before its first page.
A draft's current state is keyset-paged on `entity_id`. Each page drops the entities a higher layer decides,
found with one indexed point lookup per layer, so every live entity comes out once, a page at a
time, with no map of the whole state in memory. `main` is pinned to its head commit when the export
starts, so a long export is one consistent snapshot. `import_export/stream.py` turns each page into
records (off the event loop), reading the next page and its edges' ends meanwhile, and hands them
to the format's `write_pages`; spreadsheets take a first pass that keeps only the records' keys, for
their columns. A package of 2M nodes and 2M edges exports in about three minutes. Postgres
integration test:
`tests/integration/test_export_stream.py` (identical records to `materialize_state` for main,
as-of, draft, draft as-of and fork, many pages each).

Three ways out, one pipeline:

- **`GET /exports/plan`, then `POST /exports`** — what the Export dialog does for a data source with
  version control. The plan says what the export would hold (counts, emptiness, whether Excel can
  hold it), within `GRAPH_EXPORT_PLAN_BUDGET_SECS` (5 s) whatever the graph: a published `main`
  is counted from its head pointers, anything else (a draft, a fork, a past revision, a view, a
  selection) page by page, and finding a view's entities and counting share the budget, the read
  under way included. What isn't known by then comes back `null` (unknown), never waited for: a
  plan that waited outlasted the gateway in front of the app on a large graph, and was a 504. Then
  the job (`ExportWorker.run`, queued for the workers as §2 describes) writes the
  file to the `result_uri` artifact, up to `GRAPH_EXPORT_MAX_BYTES` (50 GiB). While it runs, it
  records its progress in `summary` at most every 5 s, as each page of records comes and each chunk
  of the file goes, so a spreadsheet's column pass reports too: this pass's `nodes` and `edges`, the
  `passes` so far (a spreadsheet reads everything once for its columns, then again to write it), and
  the `bytes` written; the finished `{nodes, edges, bytes}` replaces it. Then
  **`GET /exports/{job}/download`** serves the file as a download that resumes: `Content-Length`,
  `Accept-Ranges: bytes`, a strong `ETag` and `Last-Modified`, and the part a `Range` asks for (206;
  an `If-Range` naming another file gets all of it, a range past the end 416). Nothing compresses it
  on the way (gzip would hide its size and move the ranges), and it is exempt from the request
  deadline and from nginx's buffering, like the streams: a download that takes hours at the
  client's pace ties up only a file read on the web pod.
- **`GET /exports/stream`** — the same records, streamed as they are read: nothing is stored, and
  any pod serves it. For scripts; a download that breaks off starts again.
- **`GET /{ws}/graph/export/plan · /stream`** (`import_export/live.py`) — a data source **without**
  version control: the provider's `scan_nodes`/`scan_edges` (FalkorDB: internal-id windows, each
  one `NodeByIdSeek`) into the same rows, with no entity ids, so a re-import matches by URN.

Reading an export job (the list, its status, its download) checks again what creating it checked
(`_check_export_access`): an export of a draft is for that draft's readers, and one of a view for
the view's readers. Any other is a 404, as for a job that doesn't exist, and is left out of the list.

**Cancelling.** `POST /exports/{job}/cancel` stops an export that hasn't ended. After the same read
check, it is its creator's to stop (the job records who started it) or a data-source manager's;
anyone else gets 403. `ImportExportService.cancel_export` sets the job `cancelled`, with
`cancelledBy` in its summary, in one transaction holding the row's lock. A queued export is then
never claimed. A running one's worker finds its row no longer running at its next fenced write (a
progress checkpoint, every few seconds, in either pass) and stops; the store's `put_stream` removes
the part of the file written so far. One cancelled just as its file was finished deletes that file
instead of naming it the result. An export that has already ended is left as it is; the answer is
the job, wherever it ended.

All three take turns (`stream.Slots`). An export keeps about one CPU core busy, so a pod streams
`GRAPH_EXPORT_CONCURRENCY` (2) at once, whichever of its worker processes serve them. A turn is an
exclusive `flock` on one of that many files in the temp directory, which the kernel drops when its
holder exits. Another export waits for a turn, before its response starts, for up to
`GRAPH_EXPORT_SLOT_WAIT_SECS` (15 minutes); then a download gets 429 with `Retry-After`, and a job
fails.

- **Branch vs published.** A `branch_id` (a working draft) exports the draft's **composed state**
  (main + committed + staged draft changes); omitting it defaults to **published `main`**. A draft
  must be readable by the caller. This is what lets a user export their in-progress branch, edit it
  in Excel, and re-import onto the same branch.
- **As-of.** `as_of_seq` gives a point-in-time snapshot: `main` and the draft read at that commit.
- **View-scoped export.** When a `viewId` is given, `stream.view_entities` restricts to the view's
  entity set. The **authoritative source is the view's reference-layout placements** — the explicit
  physical-entity → logical-layer assignments — read by `_view_export_scope` (`versioning.py`): the
  placed entities (entries with a real `layerId`) plus their containment descendants (when
  `inheritsChildren`, the default). A placement key is the entity's URN, or `gv:<entity id>` for a
  node without one, as the canvas writes it. Edges are kept only when **both** endpoints are in
  scope. A view that places nothing exports the whole data source (the plan says so).
- **Row-scoped export.** `stream.Selection` keeps only an explicit `entity_id`/`urn` set and/or
  entity-type set (intersection), composing after view scope. With `withChildren`, the set grows
  by everything inside its entities (`stream.with_children`): ids, URNs or `gv:<entity id>`
  resolved as placement keys are, then `Snapshot.containment_descendants` down the ontology's
  containment types, each in its own direction (`_live_containment_map`: a type whose edges point
  child → parent is walked from the target). The job resolves the containment when it is created
  and walks it on its own pinned snapshot; the plan walks it within its budget, and one that
  takes longer leaves the counts unknown, as a large view does. The ids may come in a JSON body
  (`{"ids": [...]}`) on `POST …/exports` and `POST …/exports/plan`, unioned with the query's, so a
  canvas selection is never too long for a URL.
- **Add-property columns.** `props` emits extra empty `prop.<name>` columns to fill (`:219-222`).
- **Where each node sits.** `withPath=true` adds the five informational columns. A versioned
  export reads them up its own pinned snapshot (`stream.Placer`, `Snapshot.containment_ancestors`:
  a level at a time, fork-aware, a draft's chains the draft's, inside `pinned_reads` when the draft
  is read as it stands), the containers named from their versions (`gv:<entity id>` for one
  without a URN); the ontology's containment is captured into the job's `options` (`withPath`)
  when it is created, as `withChildren`'s is. A live export reads `provider.get_ancestor_chains`
  (`live.placer`). Either way one chain read per thousand nodes, on the pass that writes the file
  only: the spreadsheets' column pass adds the columns without reading a chain. NDJSON and JSON
  keep lists; CSV, TSV and Excel cells read `A / B` and `a; b`; the Edges sheet stays clean. A view
  package's data carries them when the package is asked `withPath`. The ExportDialog asks for it
  only while its switch is on (off until the person turns it on, then remembered).

**The options plumbing is consistent end to end** (verified against the current tree): the
`create_export` endpoint declares `props`/`ids`/`types` and passes
`extra_props`/`select_ids`/`select_types` (`versioning.py:2095-2116`) → `create_export_job` packs
them into an `options` dict stored in `field_scope` (`service.py:208-221`) → `run_export` passes
`options=` to `ExportWorker` (`service.py:239`) → the worker reads `options.get("props"/"ids"/"types")`
(`export_worker.py:191-196`).

> **What the UI sends.** The **ExportDialog** sends `format`, `viewId`, `branchId`, `asOfSeq`,
> `props` and `withPath` (its "Include where each entity sits" switch: off until the person turns it on, then remembered for their next export); opened on a canvas selection (the selection bar's **Export…**, or **Export with
> children…** on an entity's context menu), it sends the selected ids in the body with
> `withChildren=true` instead of `viewId`, so the file holds them and everything inside them, to
> edit offline and import back. An export of the data source or a view also sends `types`, the
> entity types picked under "Only these types" (none picked: every type). Each export it starts
> carries an `idempotencyKey`: tried again after it failed to start, the same one, so a start whose
> answer was lost doesn't start a second export (§3e); once one has started, the next gets a new key.

**Lossless round-trip.** `denormalize_node`/`denormalize_edge`
(`rowmodel.py:132-168`) spill scalar props to `prop.*` and nested to `properties_json`, mirroring the
projector's native-vs-`propertiesRaw` split, so an unchanged export re-imports to a zero diff. A
whole-data-source export is therefore a faithful **backup**; the identity columns let a re-import
restore or clone the graph. A value has its own `prop.<name>` column only when a flat cell gives it
back exactly (`rowmodel._cell_gives_back`): a blank, a padded string, a `\N`/`\NULL` token, text that
reads as a JSON list, a control character, or a padded name travel in `properties_json` instead, so
they re-import as they were into a new graph too. CSV/TSV carry numbers and booleans as text (an
import into the same graph compares them type-tolerantly; NDJSON, JSON and Excel keep the type), and
no flat file carries a null-valued property (blank means unchanged, null means remove).

---

## 9. Object store & artifacts

All import/export blobs (uploaded source, export result, preview/rejected reports, view packages and
their uploads) are stored under a self-describing `{workspace}/{data_source}/{graph}/{job}/{name}`
key (`storage_key`, `object_store.py:48-50`), attributable to their origin at a glance. Everything
streams at a 1 MiB chunk size, so a 5M-row file is never buffered whole.

**The store is the management database** (`DatabaseObjectStore`, `object_store.py:231-367`; the
default, `OBJECT_STORE_BACKEND=database`). Production runs several API pods with no shared volume,
so an artifact written to one pod's disk was missing on the others: an export download, or a view
package's data import (`/packages/inspect` keeps the upload, `/packages/{uploadId}/data` reads it
back), failed whenever the load balancer sent the next request to another pod. The database is the
one place every pod shares:

- `object_store_objects` has a row per key naming a blob; `object_store_chunks` holds the blob's
  bytes in 1 MiB chunks, in order. A put coalesces whatever sizes arrive into 1 MiB chunks and
  commits every few of them, so a multi-GB artifact never sits in one transaction. Only after the
  last chunk does a single transaction point the key at the new blob and drop the blob it replaced,
  so a reader gets the previous version, whole, until then. A put that fails deletes what it wrote.
- A read fetches one chunk per short query, from any byte offset (`open_stream(start=…)`).
- The versioning worker's hourly sweep deletes objects older than `OBJECT_STORE_TTL_HOURS`
  (default 24), and chunks no object names once they are an hour old (a put that died mid-way).
  An input a job may still read is kept: a pending or running job's, and a failed one's for
  `IMPORT_STAGING_GC_DAYS`, to resume it or queue it again.

**Or files on a mount.** `OBJECT_STORE_BACKEND=local` keeps the files under `IMPORT_STORE_ROOT`
instead (`LocalFsObjectStore`), which keeps multi-GB files out of the database. Point it at a
directory that every viz-service pod and every versioning lane pod mounts (§2a). The Helm chart and
the k8s base mount none, so add the volume to both tiers:

- a shared volume: a `ReadWriteMany` PersistentVolumeClaim (NFS, Amazon EFS, Filestore);
- a bucket through its FUSE driver: S3 through Mountpoint for Amazon S3 (with `--allow-delete` and
  `--allow-overwrite`), GCS through Cloud Storage FUSE;
- for a single-process development run (`SYNODIC_ROLE=dev`, lanes in-process), the process's own
  disk (the default, `/tmp/synodic-import-store`). No separate worker can read it, compose's
  `versioning-jobs` included.

A file is written once, front to back, and never appended to or renamed, which is all a bucket
mount supports. A write that fails, or whose upload fails when the file closes, deletes what it
wrote, so a reader never takes half a file for the whole one. A path-escape guard rejects keys that
resolve outside the root, and the same sweep deletes files by age.

**Which store.** The database is right for artifacts of up to about 1 GB each. Above that (a large
export, a view package with a big graph, or a multi-GB import's upload), use `local` on a shared
mount or `s3` (below), which keep multi-GB blobs out of Postgres. Every shipped config defaults to
`database`, and in-cluster Postgres volumes are 10–20 Gi, so size them for gigabyte imports: what an
import writes into the graph is far larger than its file ([Building a Connector → Large
files](/docs/connector-guide#9-large-files)).

### Optional S3/GCS object store

`OBJECT_STORE_BACKEND=s3` keeps the artifacts in an S3-compatible bucket (`S3ObjectStore`,
`storage/s3_store.py`): Amazon S3, MinIO, or Google Cloud Storage through its XML API. It is **off by
default and nothing depends on it**. The default image doesn't carry its client: install
`backend/requirements-s3.txt` (boto3) in the image of every tier that reads the store, which means
viz-service and every versioning lane (§2a). `get_object_store` refuses a configuration without a
bucket or without boto3, and says which is missing — on first use, not at startup: a misconfigured
pod starts healthy, and every import, export and package route answers 500 until it is fixed.
Unknown backends (`gcs` included: GCS goes through `s3`) still raise `NotImplementedError`. On Helm,
the chart renders only `OBJECT_STORE_BACKEND` and `OBJECT_STORE_TTL_HOURS`, and no shipped image
carries boto3: an `s3` deployment needs images built with `requirements-s3.txt` and the
`OBJECT_STORE_S3_*` variables added by a post-renderer (or a chart of your own).

| Variable | Default | |
|---|---|---|
| `OBJECT_STORE_S3_BUCKET` | none (required) | |
| `OBJECT_STORE_S3_PREFIX` | `synodic-import-store` | Every key goes under it. The hourly sweep deletes whatever under it is older than `OBJECT_STORE_TTL_HOURS`, so nothing else may write there. Empty (or `/`) means the default: never the bucket's root. |
| `OBJECT_STORE_S3_ENDPOINT_URL` | Amazon S3 | e.g. `http://minio:9000`, `https://storage.googleapis.com` |
| `OBJECT_STORE_S3_REGION` | boto3's | `auto` for GCS. With `PRESIGN=1` on Amazon S3, the bucket's own region: browsers can't follow S3's region redirect as boto3 does, so a URL signed for another region fails (`AuthorizationQueryParametersError`). |
| `OBJECT_STORE_S3_ADDRESSING` | `auto` | `path` for MinIO, or `virtual` |
| `OBJECT_STORE_S3_PRESIGN` | off | `1`: presigned URLs for browsers (below) |

Credentials come from boto3's own chain: `AWS_ACCESS_KEY_ID`/`AWS_SECRET_ACCESS_KEY`, or an IAM role
(IRSA, an instance profile). It keeps the same `ObjectStore` contract as the other stores
(`tests/test_object_store.py` runs one contract against all three):

- Every bucket call runs in a worker thread, and so does signing a URL in a request (signing may
  first refresh temporary credentials), so the event loop doesn't wait on the bucket. The client is
  built once per process and configuration; with role credentials that first build resolves them
  (an STS or instance-metadata call). Requests use s3v4 signing, 5 standard retries, and checksums
  only where an operation requires one (botocore's default CRC32 checksums are refused by GCS).
- A put of up to 16 MiB is one PutObject (a package part sent through the API is exactly that). A
  larger one is a multipart upload in parts of just over 16 MiB, visible only once complete. The
  chunks are held as they arrive and joined once per part, so a put holds about two parts' worth for
  an instant, then one while the part is sent. A put that fails, or is cancelled, aborts its
  multipart upload, also when cancelled while the upload was being created. One cancelled during its
  last call (the PutObject, or completing the multipart upload) may still land, because that call
  carries on in its thread; an export writes a key per attempt, so a late landing never replaces a
  newer attempt's file. Give the bucket an `AbortIncompleteMultipartUpload` lifecycle rule (1 day)
  for the uploads of a process that was killed before it could abort them.
- A read is one ranged GET (`open_stream(start=…)`), stat is a HeadObject, and a delete is one
  DeleteObject per object (GCS has no multi-object delete). Listings use ListObjects (v1), which both
  APIs serve.
- The sweep and the package-upload prune (`prune_older_than`) list the prefix and delete by
  `LastModified`. Like the other stores, they keep the inputs of jobs that may still read them
  (`jobs_input_prefixes`).

**GCS.** Create an HMAC key for a Google Cloud service account with Storage Object Admin on the bucket (Cloud
Storage → Settings → Interoperability) and set it as `AWS_ACCESS_KEY_ID`/`AWS_SECRET_ACCESS_KEY`,
with `OBJECT_STORE_S3_ENDPOINT_URL=https://storage.googleapis.com` and `OBJECT_STORE_S3_REGION=auto`.

**Presigned URLs** (`OBJECT_STORE_S3_PRESIGN=1`): the bytes move between the browser and the bucket
without passing through an API worker.

- **Package uploads.** While a package upload is `uploading`, `POST /packages/uploads` and
  `GET /packages/uploads/{id}` carry `partUrls`: one presigned PUT per part, signed for that part's
  exact length. The wizard sends each part there as a bare request (no cookies, no CSRF header). A
  part that lands counts in `received` (a HeadObject per part) like one sent through
  `PUT …/parts/{n}`, and completing the upload works as before. A completed upload hands out no
  URLs. A part changed later through an old URL fails its import's checksum; it is never imported
  as something else.
- **How long a URL works.** A part URL is signed for a day and a download for an hour, but no URL
  outlives the credentials that signed it. A role's temporary credentials (IRSA, an instance
  profile, STS) last an hour by default and are renewed shortly before they run out, so a URL may
  stop working about 15 minutes after it was signed. When the bucket refuses a part (403), the
  wizard reads the upload again for freshly signed URLs and sends the part again.
- **Downloads.** A finished export's or package's download (`…/exports/{id}/download`) answers
  `307` with a presigned GET, which carries the file's name. Ranges and resumes go to the bucket.
- The endpoint must be one browsers can reach, not an in-cluster name such as `http://minio:9000`.
  The bucket's CORS must allow this site's origin to `PUT`; no custom header is sent, so no
  `AllowedHeaders` is needed. The redirected download is a navigation and needs no CORS. For S3,
  `aws s3api put-bucket-cors --bucket B --cors-configuration file://cors.json` with:

  ```json
  {"CORSRules": [{"AllowedOrigins": ["https://synodic.example.com"], "AllowedMethods": ["PUT"], "MaxAgeSeconds": 3600}]}
  ```

  For GCS, `gcloud storage buckets update gs://B --cors-file=cors.json` with
  `[{"origin": ["https://synodic.example.com"], "method": ["PUT"], "maxAgeSeconds": 3600}]`. MinIO
  allows every origin by default.
- This site's Content-Security-Policy (`connect-src`) must let the browser reach the bucket too: add
  the bucket's exact origin as the URLs name it to `CSP_CONNECT_SRC` (compose) or
  `frontend.cspConnectSrc` (Helm). That is `https://B.s3.REGION.amazonaws.com` with virtual-host
  addressing, or the endpoint itself with path addressing (`https://storage.googleapis.com`). Only
  `https://` origins are accepted there, so presigning needs an HTTPS endpoint.
- A part the browser can't send to its URL at all (no CSP entry or CORS rule for it) goes through
  `PUT …/parts/{n}` instead, and so does every part after it: a misconfigured bucket slows an upload
  down rather than breaking it.

**Locally.** Set `MINIO_ROOT_USER` and `MINIO_ROOT_PASSWORD` (8+ characters) in `.env`; MinIO has
no default login here. `docker compose --profile s3 up -d minio minio-init` then starts MinIO on
`localhost:9000` with the bucket `synodic`. The compose images don't carry boto3, so run the backend outside them to
use it: `pip install -r backend/requirements-s3.txt`, then set `OBJECT_STORE_BACKEND=s3`,
`OBJECT_STORE_S3_BUCKET=synodic`, `OBJECT_STORE_S3_ENDPOINT_URL=http://localhost:9000`,
`OBJECT_STORE_S3_ADDRESSING=path`, and `AWS_ACCESS_KEY_ID`/`AWS_SECRET_ACCESS_KEY` to that user and password. The opt-in
tests run against it: `OBJECT_STORE_S3_TEST_ENDPOINT=http://localhost:9000 python -m pytest -q
tests/integration/test_s3_store_minio.py tests/test_object_store.py`.

---

## 10. Preview, templates & the dialogs

- **Preview.** `get_preview` (`service.py:124-145`) returns the job summary plus a bounded sample of
  **changed** rows only (`status != "unchanged"`, capped at `PREVIEW_SAMPLE_LIMIT` = 200) with a
  human label per row — a real "T0 · updated / orders · new / row 13 · invalid: <reason>" preview,
  not noise. The **full field-level diff is the draft-vs-main diff** served by the existing
  versioning endpoints ([06 — API Reference](06-api-reference.md)).
- **Starter template.** `GET /imports/template?format=` (declared *before* `/imports/{job_id}` so
  the literal path wins) is built from the data source's ontology by the record contract
  (`import_export/contract.py`, `build_template`):
  - every column a file can carry: each type's properties, the identifier property, and the
    fields an edge's ends are found by;
  - a worked row of each entity type, and an edge of each relationship type between example nodes
    of types it may join, pointing at them by example urns;
  - an Excel template's Columns sheet, saying what each column means.

  It never carries a real entity, so importing it as it is changes nothing that exists; to edit
  real data, export it. With no ontology it holds worked examples. CSV and TSV carry a BOM, and the
  media type fits the format.
- **The record contract.** `contract.py` declares the format's columns as Pydantic models.
  - `GET /imports/schema` serves their JSON Schema, narrowed to the data source. The generic one
    is committed as `backend/common/schema/import-record.v1.json`, and
    `tests/test_import_record_schema.py` fails when it drifts.
  - `POST /imports/validate` is a dry run of a file of up to one window: parse, normalize and
    resolve exactly as a window is, writing nothing.
  - [Building a Connector](../CONNECTOR_GUIDE.md) is the guide for a team that sends files.
- **The dialogs** (`frontend/src/features/import-export/{ImportDialog,ExportDialog}.tsx`, client
  service `importExportApiService.ts`): the ImportDialog drag-drops a file, content-detects its
  format, offers upsert/replace (replace warns, and when view-scoped notes only the view's entities
  can be deleted), uploads, polls the job (`pollJob`, `:215-228`), and shows a
  New/Updated/Deleted/Needs-fixing summary, notes on what the edge rows did to the structure (moves,
  duplicate relationships, rows that waited; §3g), and a changed-row preview with a "Review changes" handoff to
  the draft's Changes panel. The ExportDialog offers format, branch-vs-published (when on a draft),
  view-vs-whole-DS (when in a view), and "add property columns"; it asks for the plan, then for a
  data source with version control has the server prepare the file (`createExport`, then `getExport`
  polled: its place in the queue, then its progress) and downloads it once ready
  (`downloadExportUrl`), named `.<format>` (`triggerBrowserDownload`). A data source without
  version control streams (`exportStreamUrl`). See [07 — Frontend Integration](07-frontend-integration.md).
- **Exports in the background** (`features/import-export/backgroundExports.ts`, `ExportTray.tsx`,
  `ExportProgress.tsx`). An export the server prepares — a data source's, or a view package's — is
  followed app-wide, not by the dialog that started it. Closed, the dialog hands it to the export
  tray, bottom right on every page, and opened again it shows it once more. Both show it with one
  component: its steps, what it has written, elapsed time and time left. Its file downloads by
  itself the moment it is ready, wherever the person is, and the tray says so up front. An export
  can be cancelled from either, asked once more first. Each export is kept in the browser under a
  key of its own, for the person who started it, for the day its file is kept. A reload picks it up
  again, and other tabs hear of it through the `storage` event. Every tab follows it (a hidden tab
  waits until it is shown); the first to see it finish downloads it, in a Web Lock, and marks it
  downloaded for the others.
- **Imports in the background** (`features/import-export/backgroundImports.ts`, `ImportTray.tsx`,
  `ImportingChip.tsx`). An import runs on the server whether or not its dialog stays open, so the
  dialog may close once the file is up (while it uploads it stays: the upload runs in the browser).
  - **The server's list is the source.** Each tab reads `GET /imports` for the workspace it shows
    (the active one, and an open view's own): every 5 s while an import runs, every minute while
    none does, and not while the tab is hidden. So a running import shows after a reload, in every
    tab and on another device, for whoever may see its draft, not only for who started it.
  - **The imports tray**, bottom right above the exports, lists them by graph, then by draft: who
    started each and how far it has got. Clicking one opens the Import dialog on it. One the person
    started stays once it ends, saying what it changed or why it failed, with Review changes (its
    draft on its view, its Changes open) until dismissed, and a toast says so too.
  - **On the canvas**, the versioning bar says when an import is writing into the graph it shows:
    "Importing into this draft… 42%" on that draft, with how many more run into the graph's other
    drafts; on Published, how many run into the graph. When one into the canvas's own draft ends,
    the canvas reads the draft again.
  - **Opened again**, the Import dialog shows the import running into its draft instead of the form
    (a draft takes one import at a time); on Published, it lists the imports running into the graph
    to follow, above the form.
  - **Notices.** Whoever started an import is told in their Inbox when it completed a minute or more
    after it was asked for (`import_completed`) or failed (`import_failed`). The transfer lane's
    notices sweep (`job_notices.py`, every minute) finds them through `ix_jobs_ingest_unnotified`.
    Imports started by a service account, and imports a purge cancelled, tell nobody.

---

## 11. Limitations & open items (candid)

- **A delete of what isn't there is done already.** A file whose `_op=delete` rows already
  applied — or name something that was never there — finds nothing to delete: the row is
  `unchanged`, with the note "nothing to delete", and the dry run counts such rows in a hint. So a
  delta sent again is safe, and publishes itself; a mistyped name in a delete row only gets that
  note. That holds for a row named by a key the identifier reads: one that names nothing it reads
  is refused (`no_key`).
- **A taken-over export starts over.** An import resumes from its last window and a publish runs
  again safely, but an export rewrites its file from the start under a new key (§2). A job whose
  worker keeps dying fails once it has been taken over more than 3 times.
- **JSON and xlsx imports are read whole** (a JSON array and a zip aren't line-streamable), so they
  stay at 100 MB; NDJSON, CSV and TSV go to 10 GB (§3d). Every format *writes* streaming.
- **A file sent whole to `POST …/imports` resumes nothing**: a dropped connection starts it over.
  Sent whole to an upload's part 0 instead, it keeps every whole part (§3e).
- **A run of parts is stored a part at a time**: on S3 a part is sent to the bucket before the next
  is read, so one request moves at the slower of the client's link and the bucket's.
- **Nothing checks an upload's bytes beyond their count**: no checksum is taken. TLS carries them
  intact; a client resuming an upload must send the same file (the connector keys it by sha256).
- **A 10 GB import takes hours**: about 2,300–2,800 rows a second (a 10 GB NDJSON file holds ~40M
  rows). It runs on the transfer lane; `get_job` reports its phase and the rows processed.
- **A large import's staged rows take their space in Postgres** until they are swept (§3c).
- **A 50 GB export takes hours to prepare**: one job writes about 10 MB a second as NDJSON, 3.5 as
  CSV (which reads everything twice), on one worker. Nothing splits an export across workers yet;
  its file is swept a day after it is written.
- **Exports download uncompressed**, so that their size is known and a download resumes: a 50 GB
  CSV is 50 GB on the wire.
- **The S3/GCS store is optional and off by default** (§9): boto3 isn't in the default image.
  Presigned URLs serve package uploads and stored downloads, but not yet a data source's own import
  uploads (`…/imports/uploads`), whose parts still go through the API.
- **An import that publishes itself (`autoPublish`) pulls main when main moved under it**:
  when its publish is queued (`_publish_own_draft`), a draft behind main is brought up to date
  (`rebase_draft`, the field-level three-way merge) and queued once it pulls clean; when the queued
  job runs and finds main moved again, the job pulls the draft it holds and publishes it again
  itself (`_pull_and_publish`), so the job a client follows ends published or refused with the
  reason. Up to three pulls; a same-field conflict waits for review (`conflicts`, on the job's
  error and `summary.publish.reason`). A draft past `SQUASH_PAGED_ABOVE` (200,000) changes pulls
  reading only its entities main changed too, and what they meet at an edge (`_pull_paged`). A worker that stops
  between an import's finish and its publish job leaves `summary.publish` missing: publish the
  draft then. When its publish job ends, the job writes the import's note in the same transaction
  as its own fenced finish (`Lease.finish(then=…)`, `_note_publish_ended`): `published` with
  `commitId` and `revisionId`, `unchanged` (main held the draft's changes already: nothing
  committed, `commitId` and `revisionId` main's head), or `skipped` with the refusal as `reason`,
  keeping `jobId`, `pulls` and `refusedRows`. An import that changed nothing notes `unchanged`
  with main's head as `commitId` and `revisionId`. Every publish and merge answer, inside
  the request or as a job, says `outcome` the same way (`publish_outcome`): a squash that changes
  nothing writes no commit and answers `""` inside the service (`_merged_unchanged`), never the
  draft's own head. A custom draft `name` exists on
  `create_import_job` but no route exposes it (the draft is named "Import").
- **`INLINE_IMPORT_MAX` (5,000) two-tier threshold** exists in config as the intended
  "stage small imports client-side, run large ones async" split, but the endpoint currently always
  dispatches the async worker.

---

## Related chapters

- [03 — Branching, Commits & Merge](03-branching-commits-merge.md) — `apply_ops`, drafts, cascade
  delete, `_patch_payload` (where `PROP_DELETE` lands), and the 3-way merge imports inherit.
- [05 — Ontology Governance](05-ontology-governance.md) — the commit-boundary gate the per-row
  ontology check complements.
- [06 — API Reference](06-api-reference.md) — the import/export REST routes, auth, and the
  draft-vs-main diff that is the full import preview.
- [07 — Frontend Integration](07-frontend-integration.md) — the Import/Export dialogs and the
  committed-changes review handoff.
- [09 — Scale, Limits & Roadmap](09-scale-limits-and-roadmap.md) — the async-dispatcher, streaming,
  and retention roadmap.
- [Export, edit offline, import back](../IMPORT_EXPORT_API.md) — the round trip a script makes, once per identifier, with every request and answer.
